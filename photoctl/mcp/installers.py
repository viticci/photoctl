"""Install and uninstall PhotoCTL MCP clients. Does not write agent skill dirs."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import tomllib
from pathlib import Path
from typing import Any

from .. import preferences
from . import SERVER_NAME, SERVER_TITLE
from .catalog import MCP_TOOL_NAMES
from . import launcher as launcher_mod
from . import tailscale

PRIMARY_CLIENTS = ("claude-code", "codex", "claude-desktop", "grok-build", "antigravity")
CLIENT_LABELS = {
    "claude-code": "Claude Code",
    "codex": "Codex",
    "claude-desktop": "Claude Desktop",
    "grok-build": "Grok Build",
    "antigravity": "Antigravity",
    "tailscale": "Your other devices (Tailscale)",
}


def which(name: str) -> str | None:
    return shutil.which(name)


def _claude_desktop_config() -> Path:
    return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"


def _grok_build_config() -> Path:
    """Grok Build was called Cursor, and still keeps its settings in Cursor's folder."""

    return Path.home() / ".cursor" / "mcp.json"


def _antigravity_config() -> Path:
    """The one file the Antigravity app and its `agy` command both read.

    The Gemini app for Mac reads it too, but its sandbox stops PhotoCTL from
    starting, so this entry does not connect Gemini. docs/mcp.md has the steps.
    """

    return Path.home() / ".gemini" / "config" / "mcp_config.json"


def _run(argv: list[str], *, timeout: float = 30) -> subprocess.CompletedProcess[str]:
    """Run an AI app's CLI. One that hangs or cannot start is a failed result, not a traceback."""

    name = Path(argv[0]).name
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 1, "", f"The {name} CLI did not answer within {timeout:g} seconds.")
    except OSError as exc:
        return subprocess.CompletedProcess(argv, 1, "", f"The {name} CLI did not answer: {exc}")


def detected_ids() -> list[str]:
    found: list[str] = []
    if which("claude"):
        found.append("claude-code")
    if which("codex"):
        found.append("codex")
    desktop = _claude_desktop_config()
    if desktop.parent.is_dir():
        found.append("claude-desktop")
    if _grok_build_config().parent.is_dir():
        found.append("grok-build")
    # Not ~/.gemini itself: Gemini CLI has that folder too.
    gemini = Path.home() / ".gemini"
    if which("agy") or (gemini / "antigravity").is_dir() or (gemini / "antigravity-cli").is_dir():
        found.append("antigravity")
    return found


def _read_config(path: Path) -> dict[str, Any]:
    """A client's JSON config, or {} when there is none yet.

    Raises ValueError when the file is there but is not a JSON object.
    Reading such a file as empty and writing the merge back is what wiped
    every other server from a Grok Build config that had one trailing comma.
    """

    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    try:
        loaded = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{path} is not valid JSON ({exc}). PhotoCTL left it unchanged.") from exc
    if not isinstance(loaded, dict):
        raise ValueError(f"{path} does not hold a JSON object. PhotoCTL left it unchanged.")
    return loaded


def _write_config(path: Path, data: dict[str, Any]) -> None:
    """Replace `path` in one step, keeping its permissions.

    A write cut short leaves the old file in place, never half of a new one.
    A symlinked config (a dotfiles repo) is written at the file it points
    to, so the link stays a link.
    """

    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def _merge_json(path: Path, server: dict[str, Any], *, remove: bool = False) -> dict[str, Any]:
    try:
        data = _read_config(path)
    except (OSError, ValueError) as exc:
        return {"ok": False, "path": str(path), "changed": False, "error": str(exc)}
    servers = data.get("mcpServers")
    if servers is None:
        servers = {}
        data["mcpServers"] = servers
    elif not isinstance(servers, dict):
        return {
            "ok": False,
            "path": str(path),
            "changed": False,
            "error": f"mcpServers in {path} is not an object. PhotoCTL left the file unchanged.",
        }
    changed = False
    if remove:
        if SERVER_NAME in servers:
            servers.pop(SERVER_NAME, None)
            changed = True
    else:
        if servers.get(SERVER_NAME) != server:
            servers[SERVER_NAME] = server
            changed = True
    if changed:
        _write_config(path, data)
    return {"ok": True, "path": str(path), "changed": changed}


def _json_config_has_server(path: Path) -> bool:
    try:
        servers = _read_config(path).get("mcpServers")
    except (OSError, ValueError):
        return False
    return isinstance(servers, dict) and SERVER_NAME in servers


#: What Antigravity itself saves in a server's entry. The rest of the entry
#: says how to start or reach the server, which is for PhotoCTL to write.
ANTIGRAVITY_SETTINGS = ("disabled", "enabledTools", "disabledTools", "tools", "timeoutSeconds")
TURNED_OFF_NOTE = (
    "PhotoCTL is turned off in Antigravity. Turn it on in Antigravity's MCP settings, "
    f"or run `agy mcp enable {SERVER_NAME}`."
)


def _antigravity_settings() -> dict[str, Any]:
    """The settings Antigravity saved for PhotoCTL. {} when the file cannot be read."""

    try:
        servers = _read_config(_antigravity_config()).get("mcpServers")
    except (OSError, ValueError):
        return {}
    current = servers.get(SERVER_NAME) if isinstance(servers, dict) else None
    if not isinstance(current, dict):
        return {}
    return {key: current[key] for key in ANTIGRAVITY_SETTINGS if key in current}


def turned_off(client: str) -> bool:
    """Connected, but switched off in the app. Only Antigravity records that where PhotoCTL looks."""

    return client == "antigravity" and _antigravity_settings().get("disabled") is True


def _claude_code_config() -> Path:
    directory = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(directory).expanduser() / ".claude.json" if directory else Path.home() / ".claude.json"


def claude_code_plugin() -> str | None:
    """An enabled user plugin already supplies PhotoCTL's MCP connection."""
    # An empty CLAUDE_CONFIG_DIR means the default, as it does for ~/.claude.json.
    directory = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
    try:
        plugins = _read_config(directory / "settings.json").get("enabledPlugins", {})
    except (OSError, ValueError):
        return None
    if isinstance(plugins, dict):
        return next((name for name, enabled in plugins.items()
                     if name.startswith("photoctl@") and enabled is True), None)
    return None


def _claude_code_has_server(*, user_only: bool = False) -> bool:
    """`claude mcp add --scope user` writes ~/.claude.json; a local scope nests under a project."""

    try:
        data = _read_config(_claude_code_config())
    except (OSError, ValueError):
        return False
    servers = data.get("mcpServers")
    if isinstance(servers, dict) and SERVER_NAME in servers:
        return True
    if user_only:
        return False
    projects = data.get("projects")
    if isinstance(projects, dict):
        for project in projects.values():
            nested = project.get("mcpServers") if isinstance(project, dict) else None
            if isinstance(nested, dict) and SERVER_NAME in nested:
                return True
    return False


def _codex_has_server() -> bool:
    directory = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        text = (directory / "config.toml").read_text(encoding="utf-8")
    except OSError:
        return False
    try:
        servers = tomllib.loads(text).get("mcp_servers")
    except tomllib.TOMLDecodeError:
        # Codex can read newer TOML than this Python can, so look for the table's own line.
        pattern = r"^\s*\[mcp_servers\." + re.escape(SERVER_NAME) + r"\]"
        return re.search(pattern, text, re.MULTILINE) is not None
    return isinstance(servers, dict) and SERVER_NAME in servers


def configured_ids() -> list[str]:
    """The clients whose own config names this server, read from the files.

    `mcp status` used to call every detected app configured, so an app with
    PhotoCTL never added to it still read as connected.
    """

    found: list[str] = []
    if claude_code_plugin() or _claude_code_has_server():
        found.append("claude-code")
    if _codex_has_server():
        found.append("codex")
    if _json_config_has_server(_claude_desktop_config()):
        found.append("claude-desktop")
    if _json_config_has_server(_grok_build_config()):
        found.append("grok-build")
    if _json_config_has_server(_antigravity_config()):
        found.append("antigravity")
    return found


def _missing_command(entry: dict[str, Any], name: str, argv: list[str], dry_run: bool) -> dict[str, Any]:
    """An app named by the user whose own command is needed and not found."""

    message = f"The {name} command was not found, so nothing was changed. Once it works in Terminal, run: {shlex.join(argv)}"
    if dry_run:
        return {**entry, "ok": True, "dryRun": True, "note": message}
    return {**entry, "ok": False, "error": message}


def install_client(client: str, *, dry_run: bool = False, port: int | None = None) -> dict[str, Any]:
    launcher = launcher_mod.launcher_path()
    entry: dict[str, Any] = {"client": client, "command": str(launcher), "ok": False}
    if client == "tailscale":
        if dry_run:
            return {**entry, "ok": True, "dryRun": True, "strategy": "tailscale"}
        return tailscale.install(launcher, port=port)
    if client == "claude-code":
        plugin = claude_code_plugin()
        if plugin:
            duplicate = _claude_code_has_server(user_only=True)
            entry.update(ok=True, plugin=plugin, removedDuplicate=False,
                         note=f"The {plugin} plugin supplies the connection. No second server was added.")
            if dry_run:
                return {**entry, "dryRun": True, "wouldRemoveDuplicate": duplicate}
            if duplicate:
                claude = which("claude")
                if not claude:
                    return {**entry, "ok": False, "error": "The claude CLI is required to remove the duplicate user connection."}
                removed = _run([claude, *launcher_mod.claude_remove_argv()[1:]])
                if removed.returncode:
                    return {**entry, "ok": False, "error": (removed.stderr or removed.stdout).strip() or "Could not remove the duplicate user connection."}
                entry.update(removedDuplicate=True, note=f"Kept {plugin} and removed the duplicate user connection. Start a new Claude Code session.")
            preferences.add_mcp_client(client)
            return entry
        argv = launcher_mod.claude_add_argv(launcher)
        entry["printCommand"] = shlex.join(argv)
        claude = which("claude")
        if not claude:
            return _missing_command(entry, "claude", argv, dry_run)
        argv[0] = claude
        if dry_run:
            return {**entry, "ok": True, "dryRun": True}
        result = _run(argv)
        combined = (result.stdout or "") + (result.stderr or "")
        if result.returncode != 0 and "already exists" in combined.lower():
            _run([claude, *launcher_mod.claude_remove_argv()[1:]])
            result = _run(argv)
            combined = (result.stdout or "") + (result.stderr or "")
        entry["ok"] = result.returncode == 0
        entry["detail"] = combined.strip()
        if entry["ok"]:
            preferences.add_mcp_client(client)
        else:
            entry["error"] = combined.strip() or "claude mcp add failed"
        return entry
    if client == "codex":
        argv = launcher_mod.codex_add_argv(launcher)
        entry["printCommand"] = shlex.join(argv)
        codex = which("codex")
        if not codex:
            return _missing_command(entry, "codex", argv, dry_run)
        argv[0] = codex
        if dry_run:
            return {**entry, "ok": True, "dryRun": True}
        result = _run(argv)
        entry["ok"] = result.returncode == 0
        entry["detail"] = ((result.stdout or "") + (result.stderr or "")).strip()
        if entry["ok"]:
            preferences.add_mcp_client(client)
        else:
            entry["error"] = entry["detail"] or "codex mcp add failed"
        return entry
    if client == "claude-desktop":
        path = _claude_desktop_config()
        server = launcher_mod.claude_desktop_entry(launcher)
        if dry_run:
            return {**entry, "ok": True, "dryRun": True, "path": str(path)}
        merged = _merge_json(path, server)
        entry.update(merged)
        if merged["ok"]:
            entry["note"] = "Restart Claude Desktop (and Cowork) so it reloads MCP servers."
            preferences.add_mcp_client(client)
        return entry
    if client == "grok-build":
        path = _grok_build_config()
        server = {"command": str(launcher), "args": ["mcp", "serve"]}
        if dry_run:
            return {**entry, "ok": True, "dryRun": True, "path": str(path)}
        merged = _merge_json(path, server)
        entry.update(merged)
        if merged["ok"]:
            entry["note"] = "Grok Build loads the change by itself. If PhotoCTL is missing, restart the app."
            preferences.add_mcp_client(client)
        return entry
    if client == "antigravity":
        path = _antigravity_config()
        if dry_run:
            return {**entry, "ok": True, "dryRun": True, "path": str(path)}
        # A file these cannot be read from is refused by the merge, unchanged.
        settings = _antigravity_settings()
        merged = _merge_json(path, {"command": str(launcher), "args": ["mcp", "serve"], **settings})
        entry.update(merged)
        if merged["ok"]:
            entry["note"] = (TURNED_OFF_NOTE if settings.get("disabled") is True
                             else "Restart Antigravity, or start a new `agy` session, to load the tools.")
            preferences.add_mcp_client(client)
        return entry
    return {**entry, "error": f"unknown client {client}"}


def uninstall_client(client: str, *, dry_run: bool = False) -> dict[str, Any]:
    if client == "tailscale":
        return tailscale.remove() if not dry_run else {"client": client, "ok": True, "dryRun": True}
    if client == "claude-code":
        plugin = claude_code_plugin()
        if plugin and not _claude_code_has_server(user_only=True):
            return {"client": client, "ok": True, "plugin": plugin,
                    "note": f"The plugin still connects PhotoCTL. To disconnect it, run: claude plugin uninstall {plugin}"}
        # `claude mcp remove` fails when there is nothing to remove, so an
        # app PhotoCTL was never added to is left alone.
        if not _claude_code_has_server(user_only=True):
            return {"client": client, "ok": True, "changed": False,
                    "note": "Claude Code has no user-level PhotoCTL connection, so nothing was removed."}
        claude = which("claude")
        if not claude:
            return _missing_command({"client": client}, "claude", launcher_mod.claude_remove_argv(), dry_run)
        if dry_run:
            return {"client": client, "ok": True, "dryRun": True}
        result = _run([claude, *launcher_mod.claude_remove_argv()[1:]])
        entry: dict[str, Any] = {"client": client, "ok": result.returncode == 0}
        if result.returncode == 0:
            preferences.remove_mcp_client(client)
        else:
            entry["error"] = _cli_error(result, "claude mcp remove failed")
        if plugin:
            entry["note"] = f"The plugin still connects PhotoCTL. To disconnect it, run: claude plugin uninstall {plugin}"
        return entry
    if client == "codex":
        if not _codex_has_server():
            return {"client": client, "ok": True, "changed": False,
                    "note": "Codex has no PhotoCTL connection, so nothing was removed."}
        codex = which("codex")
        if not codex:
            return _missing_command({"client": client}, "codex", ["codex", "mcp", "remove", SERVER_NAME], dry_run)
        if dry_run:
            return {"client": client, "ok": True, "dryRun": True}
        result = _run([codex, "mcp", "remove", SERVER_NAME])
        if result.returncode == 0:
            preferences.remove_mcp_client(client)
            return {"client": client, "ok": True}
        return {"client": client, "ok": False, "error": _cli_error(result, "codex mcp remove failed")}
    if client == "claude-desktop":
        path = _claude_desktop_config()
        if dry_run:
            return {"client": client, "ok": True, "dryRun": True}
        merged = _merge_json(path, {}, remove=True)
        if merged["ok"]:
            preferences.remove_mcp_client(client)
        return {"client": client, **merged}
    if client in {"grok-build", "antigravity"}:
        path = _grok_build_config() if client == "grok-build" else _antigravity_config()
        if dry_run:
            return {"client": client, "ok": True, "dryRun": True}
        merged = _merge_json(path, {}, remove=True)
        if merged["ok"]:
            preferences.remove_mcp_client(client)
        return {"client": client, **merged}
    return {"client": client, "ok": False, "error": f"unknown client {client}"}


def _cli_error(result: subprocess.CompletedProcess[str], fallback: str) -> str:
    """What an app's CLI said when it failed, trimmed."""

    return (result.stderr or "").strip() or (result.stdout or "").strip() or fallback


def install_detected(*, dry_run: bool) -> dict[str, Any]:
    """Connect every supported app found on this Mac. With none found, change nothing."""

    clients = detected_ids()
    results = [install_client(client, dry_run=dry_run) for client in clients]
    note = "Skill-loader directories were not written."
    if not clients:
        note = (
            "No supported AI app was found, so nothing was changed. To connect one anyway, "
            "name it: photoctl mcp install claude-code (or claude-desktop, codex, grok-build, antigravity)."
        )
    return {
        "ok": all(item.get("ok") for item in results),
        "clients": results,
        "note": note,
        "tools": list(MCP_TOOL_NAMES),
    }


def status() -> dict[str, Any]:
    launcher = str(launcher_mod.launcher_path())
    detected = detected_ids()
    configured = configured_ids()
    clients = [
        {"id": client_id, "detected": client_id in detected, "configured": client_id in configured}
        for client_id in PRIMARY_CLIENTS
    ]
    for entry in clients:
        if entry["configured"] and turned_off(entry["id"]):
            entry["disabled"] = True
    plugin = claude_code_plugin()
    if plugin:
        clients[0].update(plugin=plugin, duplicate=_claude_code_has_server(user_only=True))
    return {
        "server": SERVER_NAME,
        "title": SERVER_TITLE,
        "command": launcher_mod.serve_argv(),
        "launcher": launcher,
        "tools": list(MCP_TOOL_NAMES),
        "clients": clients,
        "tailscale": tailscale.overview(),
    }


def _toml_string(value: str) -> str:
    """`value` as a TOML string. TOML refuses JSON's surrogate escapes, so emoji stay as they are."""

    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def config_snippet(*, client: str = "generic", fmt: str = "json") -> dict[str, Any]:
    launcher = launcher_mod.launcher_path()
    if fmt == "tailscale" or client == "tailscale":
        from .http_transport import load_http_config

        config = load_http_config()
        if not config:
            return {"error": "No Tailscale endpoint yet. Run `photoctl mcp install --client tailscale`."}
        return {"format": "tailscale", **tailscale.remote_snippets(config)}
    entry = {SERVER_NAME: {"command": str(launcher), "args": ["mcp", "serve"]}}
    if fmt == "toml":
        text = f'[mcp_servers.{SERVER_NAME}]\ncommand = {_toml_string(str(launcher))}\nargs = ["mcp", "serve"]\n'
        return {"format": "toml", "text": text, "entry": entry}
    return {
        "format": "json",
        "text": json.dumps({"mcpServers": entry}, indent=2),
        "entry": {"mcpServers": entry},
    }
