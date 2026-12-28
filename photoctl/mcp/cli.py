"""The ``photoctl mcp`` command group."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from ..jsonutil import emit_error, emit_json
from . import HTTP_DEFAULT_PORT, SERVER_NAME, SERVER_TITLE

# The tool catalog is imported where it is used. Every `photoctl` command
# builds this parser, and loading the catalog cost each of them about 5 ms.


CLIENT_NAMES = ("claude-code", "claude-desktop", "codex", "grok-build", "antigravity", "tailscale")
#: Grok Build was called Cursor until late 2026. The old name keeps working.
CLIENT_ALIASES = {"cursor": "grok-build"}
CLIENTS_HELP = "claude-code, claude-desktop, codex, grok-build, antigravity, or tailscale (default: every app detected)"
NO_ENDPOINT = "No Tailscale endpoint yet. Run `photoctl mcp install tailscale` to create one."
#: Copies stdin to the clipboard and marks it concealed, the nspasteboard.org
#: type clipboard managers skip instead of recording. Universal Clipboard
#: stays on: it is how the token reaches the other Mac.
COPY_SECRET_SCRIPT = """
ObjC.import("AppKit");
const data = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
const text = $.NSString.alloc.initWithDataEncoding(data, $.NSUTF8StringEncoding);
const board = $.NSPasteboard.generalPasteboard;
board.clearContents;
board.setStringForType(text, "public.utf8-plain-text");
board.setStringForType("", "org.nspasteboard.ConcealedType");
"""


def register_mcp_command(sub: argparse._SubParsersAction) -> argparse.ArgumentParser:
    summary = "Connect PhotoCTL to AI apps, or run the MCP server"
    parser = sub.add_parser(
        "mcp",
        help=summary,
        description=summary + ".\nWith no action, shows status.",
        epilog=(
            "examples:\n"
            "  photoctl mcp install                  connect every AI app detected\n"
            "  photoctl mcp install tailscale        share with your other devices\n"
            "  photoctl mcp status"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    # Bare `photoctl mcp --json` is `mcp status --json`.
    parser.add_argument("--json", action="store_true", help="JSON on stdout")
    parser.add_argument("--no-color", action="store_true", help=argparse.SUPPRESS)
    actions = parser.add_subparsers(dest="mcp_action", metavar="ACTION", title="actions")

    def action(name: str, summary: str, **kwargs: object) -> argparse.ArgumentParser:
        added = actions.add_parser(
            name,
            help=summary,
            description=summary + ".",
            formatter_class=argparse.RawDescriptionHelpFormatter,
            **kwargs,
        )
        added.add_argument("--json", action="store_true", help="JSON on stdout")
        added.add_argument("--no-color", action="store_true", help=argparse.SUPPRESS)
        return added

    install = action("install", "Connect PhotoCTL to AI apps")
    install.add_argument("clients_pos", nargs="*", metavar="CLIENT", help=CLIENTS_HELP)
    install.add_argument("--client", dest="clients_flag", action="append", metavar="CLIENT", help="Same as CLIENT")
    # `--yes` never did anything here. It stays accepted so old scripts keep working.
    install.add_argument("--yes", action="store_true", help=argparse.SUPPRESS)
    install.add_argument("--dry-run", dest="dry_run", action="store_true", help="Report what would change without changing it")
    install.add_argument("--port", type=int, metavar="PORT", help=f"Loopback port for tailscale (default {HTTP_DEFAULT_PORT})")
    install.add_argument("--https-port", dest="https_port", type=int, metavar="PORT",
                         help="Port your other devices use for tailscale (default 443, or the one in use)")

    uninstall = action("uninstall", "Disconnect PhotoCTL from AI apps", aliases=["remove"])
    uninstall.add_argument("clients_pos", nargs="*", metavar="CLIENT", help=CLIENTS_HELP)
    uninstall.add_argument("--client", dest="clients_flag", action="append", metavar="CLIENT", help="Same as CLIENT")
    uninstall.add_argument("--yes", action="store_true", help=argparse.SUPPRESS)
    uninstall.add_argument("--dry-run", dest="dry_run", action="store_true", help="Report what would change without changing it")

    action("status", "Show which AI apps are connected, and the Tailscale endpoint")

    config = action("config", "Print the configuration to paste into an AI app")
    # `--for tailscale` is `--format tailscale`; no other value changes the output.
    config.add_argument("--for", dest="for_client", default="generic", help=argparse.SUPPRESS)
    config.add_argument(
        "--format",
        dest="snippet_format",
        default="json",
        choices=("json", "toml", "tailscale"),
        help="json (default), toml for Codex, or tailscale for another device",
    )

    token = action("token", "Check the Tailscale endpoint's token; never prints it")
    token.add_argument("--rotate", action="store_true", help="Replace the token and restart the endpoint")
    token.add_argument("--copy", action="store_true", help="Copy the token to the clipboard")

    folders = action(
        "export-folders",
        "List, add, or remove the folders photoctl_export may write into",
        epilog=(
            "AI apps can export into these folders and their subfolders, and nowhere else.\n"
            "The list starts with ~/Pictures/PhotoCTL. Removing every folder turns\n"
            "photoctl_export off. The photoctl export command is yours to run and has\n"
            "no such limit.\n\n"
            "example:\n"
            "  photoctl mcp export-folders add ~/Desktop/export"
        ),
    )
    folders.add_argument("folders_action", nargs="?", default="list", choices=("list", "add", "remove"),
                         metavar="ACTION", help="list (default), add, or remove")
    folders.add_argument("folder", nargs="?", metavar="FOLDER", help="The folder to add or remove")

    raw = action("raw-default", "Whether photoctl_search looks for RAW photos when no subtype is given")
    raw.add_argument("state", nargs="?", choices=("on", "off"), help="on or off (default); without it, show which")

    icloud = action("icloud-default", "Whether a search of what images show downloads those that are only in iCloud")
    icloud.add_argument("state", nargs="?", choices=("on", "off"), help="on or off (default); without it, show which")

    action("tools", "List the MCP tools")
    action("doctor", "Show the launcher, the tools, and the connections")

    serve = action("serve", "Run the MCP server on stdin and stdout; AI apps start this")
    serve.add_argument("--http", action="store_true", help=f"Serve HTTP on 127.0.0.1:{HTTP_DEFAULT_PORT} instead (the Tailscale endpoint)")
    serve.add_argument("--isolate", action="store_true", help="Run each tool call in its own process")
    return parser


def dispatch(args: argparse.Namespace, *, json_mode: bool = False) -> int:
    """Run one `photoctl mcp` action. `json_mode` carries a `--json` given
    before `mcp`, which the action's own parser cannot see."""

    from .credentials import CredentialError
    try:
        return _dispatch(args, json_mode=json_mode or bool(getattr(args, "json", False)))
    except CredentialError as exc:
        # The endpoint's config or Keychain item could not be used.
        emit_error(code="credential_error", message=str(exc))
        return 1


def _named_clients(args: argparse.Namespace) -> list[str]:
    """The apps named on the command line, each once and under its current name."""

    names = [*(getattr(args, "clients_flag", None) or []), *(getattr(args, "clients_pos", None) or [])]
    return list(dict.fromkeys(CLIENT_ALIASES.get(name, name) for name in names))


def _unknown_client(clients: list[str]) -> int | None:
    """Refuse a client name PhotoCTL does not know, before anything changes."""

    unknown = next((client for client in clients if client not in CLIENT_NAMES), None)
    if unknown is None:
        return None
    emit_error(
        code="invalid_argument",
        message=f"Unknown client {unknown}. Use claude-code, claude-desktop, codex, grok-build, antigravity, or tailscale.",
    )
    return 2


def _dispatch(args: argparse.Namespace, *, json_mode: bool) -> int:
    action = getattr(args, "mcp_action", None) or "status"
    if action == "serve":
        return run_serve(args)
    if action == "install":
        return run_install(args, json_mode)
    if action in {"uninstall", "remove"}:
        return run_uninstall(args, json_mode)
    if action == "status":
        return run_status(json_mode)
    if action == "config":
        return run_config(args, json_mode)
    if action == "doctor":
        return run_mcp_doctor(json_mode)
    if action == "token":
        return run_token(args, json_mode)
    if action == "tools":
        return run_tools(json_mode)
    if action == "export-folders":
        return run_export_folders(args, json_mode)
    if action == "raw-default":
        return run_raw_default(args, json_mode)
    if action == "icloud-default":
        return run_icloud_default(args, json_mode)
    print("Unknown mcp action. Use serve, install, uninstall, status, config, doctor, token, export-folders, raw-default, icloud-default, or tools.", file=sys.stderr)
    return 2


def run_serve(args: argparse.Namespace) -> int:
    from .executor import Executor
    from .server import Dispatcher
    from .transport_stdio import serve_stdio

    if getattr(args, "http", False):
        from .http_transport import ensure_http_config, serve_http

        config = ensure_http_config()
        return serve_http(config)
    executor = Executor(isolate=bool(getattr(args, "isolate", False)))
    dispatcher = Dispatcher(executor=executor)
    try:
        return serve_stdio(dispatcher)
    finally:
        executor.close()


def run_install(args: argparse.Namespace, json_mode: bool) -> int:
    from .installers import install_client, install_detected

    clients = _named_clients(args)
    refused = _unknown_client(clients)
    if refused is not None:
        return refused
    dry_run = bool(getattr(args, "dry_run", False))
    port, https_port = getattr(args, "port", None), getattr(args, "https_port", None)
    if https_port is not None:
        problem = None
        if not 1 <= https_port <= 65535:
            problem = "argument --https-port: expected 1...65535"
        elif "tailscale" not in clients:
            problem = f"--https-port is for tailscale. Run: photoctl mcp install tailscale --https-port {https_port}"
        if problem:
            emit_error(code="invalid_argument", message=problem)
            return 2
    if not clients:
        payload = install_detected(dry_run=dry_run)
    else:
        results = [install_client(client, dry_run=dry_run, port=port, https_port=https_port) for client in clients]
        payload = {"ok": all(item.get("ok") for item in results), "clients": results}
    if json_mode:
        emit_json(payload)
    else:
        for item in payload.get("clients") or []:
            name = item.get("client") or item.get("name") or SERVER_NAME
            done = "would connect" if item.get("dryRun") else "connected"
            print(f"{name}: {done if item.get('ok') else item.get('error') or 'failed'}")
            if item.get("note"):
                print(f"  {item['note']}")
            if item.get("snippets"):
                _print_remote(item["snippets"])
        if not payload.get("clients"):
            print(payload.get("note") or "No supported AI app was found.")
    return 0 if payload.get("ok") else 1


def run_uninstall(args: argparse.Namespace, json_mode: bool) -> int:
    from .installers import detected_ids, uninstall_client

    clients = _named_clients(args)
    refused = _unknown_client(clients)
    if refused is not None:
        return refused
    payload: dict[str, Any] = {"ok": True, "clients": []}
    if not clients:
        clients = detected_ids()
        if not clients:
            payload["note"] = (
                "No supported AI app was found, so nothing was changed. To disconnect one anyway, "
                "name it: photoctl mcp uninstall claude-code (or claude-desktop, codex, grok-build, antigravity, tailscale)."
            )
    results = [uninstall_client(client, dry_run=bool(getattr(args, "dry_run", False))) for client in clients]
    payload.update(ok=all(item.get("ok") for item in results), clients=results)
    if json_mode:
        emit_json(payload)
    else:
        for item in results:
            if item.get("plugin"):
                # The plugin is Claude Code's to remove, so nothing was disconnected.
                done = "left to its plugin"
            elif item.get("dryRun"):
                done = "would disconnect"
            elif item.get("changed") is False:
                done = "not connected"
            else:
                done = "disconnected"
            print(f"{item.get('client')}: {done if item.get('ok') else item.get('error') or 'failed'}")
            if item.get("note"):
                print(f"  {item['note']}")
        if payload.get("note"):
            print(payload["note"])
    return 0 if payload["ok"] else 1


def run_status(json_mode: bool) -> int:
    from .installers import status

    payload = status()
    if json_mode:
        emit_json(payload)
    else:
        print(f"{payload['title']} ({payload['server']})")
        print("Command:", " ".join(payload["command"]))
        _print_connections(payload)
    return 0


def _print_connections(payload: dict[str, Any]) -> None:
    from . import tailscale as tailscale_mod
    from .installers import CLIENT_LABELS, TURNED_OFF_NOTE

    for client in payload["clients"]:
        if client["configured"]:
            state = f"connected ({client['plugin']} plugin)" if client.get("plugin") else "connected"
            if client.get("disabled"):
                state = "connected, but turned off"
        else:
            state = "not connected" if client["detected"] else "not installed"
        print(f"  {CLIENT_LABELS[client['id']] + ':':16}{state}")
        if client.get("duplicate"):
            print("    Also connected directly, which is a duplicate. Run: photoctl mcp install --client claude-code")
        if client.get("disabled"):
            print(f"    {TURNED_OFF_NOTE}")
    print(f"  {'Tailscale:':16}{tailscale_mod.state_text(payload.get('tailscale') or {})}")


def run_config(args: argparse.Namespace, json_mode: bool) -> int:
    from .http_transport import load_http_config
    from .installers import config_snippet
    from . import tailscale as tailscale_mod

    fmt = getattr(args, "snippet_format", "json")
    client = getattr(args, "for_client", "generic")
    if fmt == "tailscale" or client == "tailscale":
        config = load_http_config()
        if not config:
            emit_error(code="credential_error", message=NO_ENDPOINT)
            return 1
        payload: dict[str, Any] = {"format": "tailscale", **tailscale_mod.remote_snippets(config)}
    else:
        payload = config_snippet(client=client, fmt=fmt)
    if json_mode:
        emit_json(payload)
    else:
        if payload.get("format") == "tailscale":
            _print_remote(payload)
        else:
            print(payload.get("text") or "")
    return 0


def run_mcp_doctor(json_mode: bool) -> int:
    from .catalog import MCP_TOOL_NAMES
    from .installers import status

    payload = status()
    payload["ok"] = True
    if json_mode:
        emit_json(payload)
    else:
        print(f"{SERVER_TITLE} MCP")
        print("Tools:", ", ".join(MCP_TOOL_NAMES))
        print("Launcher:", payload.get("launcher"))
        print("Connections:")
        _print_connections(payload)
    return 0


def _print_remote(snippets: dict[str, Any]) -> None:
    print("On this Mac: photoctl mcp token --copy")
    print("On the other Mac, save the token when prompted:")
    print(snippets.get("keychain") or "")
    print("Claude Code:")
    print(snippets.get("claude-code") or "")
    print("Codex (~/.codex/config.toml):")
    print(snippets.get("codex") or "")


def run_token(args: argparse.Namespace, json_mode: bool) -> int:
    import subprocess
    from .credentials import CredentialError
    from .http_transport import (
        ensure_http_config,
        http_agent_status,
        load_http_config,
        restart_http_agent,
        rotate_http_token,
    )

    rotating = bool(getattr(args, "rotate", False))
    copying = bool(getattr(args, "copy", False))
    # Checking or copying never creates an endpoint; only `--rotate` and
    # `mcp install tailscale` make a token.
    if not rotating and load_http_config() is None:
        if copying:
            raise CredentialError(NO_ENDPOINT)
        if json_mode:
            emit_json({"ok": True, "configured": False, "note": NO_ENDPOINT})
        else:
            print(NO_ENDPOINT)
        return 0
    config = rotate_http_token() if rotating else ensure_http_config()
    payload: dict[str, Any] = {"ok": True, "configured": True, "storage": "keychain", "port": config.get("port")}
    if rotating:
        running = http_agent_status()["loaded"]
        payload["endpointRestarted"] = restart_http_agent() if running else False
        payload["ok"] = payload["endpointRestarted"] or not running
        if not payload["ok"]:
            payload["error"] = (
                "The token was rotated, but the endpoint could not be restarted, so it still accepts the old "
                "token. Run `photoctl mcp install --client tailscale` to restart it."
            )
    if copying and payload["ok"]:
        try:
            # The token goes in on stdin, never as an argument.
            result = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", COPY_SECRET_SCRIPT],
                                    input=config["token"], text=True,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            # TimeoutExpired can contain subprocess input. Never surface it.
            raise CredentialError("Could not copy the token to the clipboard.") from None
        if result.returncode:
            raise CredentialError("Could not copy the token to the clipboard.")
        payload["copied"] = True
    if json_mode:
        emit_json(payload)
    elif payload.get("error"):
        print(payload["error"], file=sys.stderr)
    elif copying:
        print("Token copied. Paste it into the other Mac's Keychain prompt, then clear the clipboard.")
    else:
        print("Token stored in Keychain. Use `photoctl mcp token --copy` to connect another device.")
    return 0 if payload["ok"] else 1


def run_export_folders(args: argparse.Namespace, json_mode: bool) -> int:
    """Show or change where `photoctl_export` may write.

    MCP callers cannot run this (`photoctl_run` refuses `mcp`), so an AI
    app cannot widen its own reach; the user runs it in Terminal.
    """

    import os

    from .. import preferences

    def full(folder: str) -> str:
        return os.path.realpath(os.path.expanduser(folder))

    verb = getattr(args, "folders_action", "list") or "list"
    folder = getattr(args, "folder", None)
    if verb != "list":
        if not folder:
            emit_error(code="invalid_argument", message=f"Name the folder to {verb}.")
            return 2
        target = full(folder)
        current = [full(item) for item in preferences.export_folders()]
        if verb == "add" and target not in current:
            current.append(target)
        elif verb == "remove":
            if target not in current:
                emit_error(code="invalid_argument", message=f"{target} is not in the list. Nothing was changed.")
                return 2
            current = [item for item in current if item != target]
        preferences.set_export_folders(current)
    folders = [full(item) for item in preferences.export_folders()]
    if json_mode:
        emit_json({"ok": True, "folders": folders})
    elif folders:
        print("photoctl_export may write into these folders and their subfolders:")
        for item in folders:
            print(f"  {item}")
    else:
        print("photoctl_export is off: no folder is allowed. Add one with `photoctl mcp export-folders add <folder>`.")
    return 0


def run_raw_default(args: argparse.Namespace, json_mode: bool) -> int:
    from .. import preferences

    if args.state:
        preferences.set_raw_by_default(args.state == "on")
    on = preferences.raw_by_default()
    if json_mode:
        emit_json({"ok": True, "rawDefault": on})
    else:
        print("photoctl_search looks for RAW photos unless a call names another subtype." if on else "photoctl_search looks for every kind of photo.")
    return 0


def run_icloud_default(args: argparse.Namespace, json_mode: bool) -> int:
    from .. import preferences

    if args.state:
        preferences.set_icloud_by_default(args.state == "on")
    on = preferences.icloud_by_default()
    if json_mode:
        emit_json({"ok": True, "icloudDefault": on})
    else:
        print(
            "photoctl_search downloads images from iCloud to read what they show, up to 100 a page."
            if on
            else "photoctl_search reads what images show only from what is on this Mac."
        )
    return 0


def run_tools(json_mode: bool) -> int:
    from . import catalog

    tools = [tool for tool in catalog.TOOLS if tool.listed]
    if json_mode:
        emit_json({"server": SERVER_NAME, "title": SERVER_TITLE, "tools": [tool.descriptor() for tool in tools]})
    else:
        for tool in tools:
            print(f"{tool.name}\t{tool.title}")
    return 0
