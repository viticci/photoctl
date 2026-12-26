"""Guided first-run setup: host, Photos grant, AI apps, optional Tailscale."""

from __future__ import annotations

import shlex
import shutil
import sys
import subprocess
import time
from typing import Any

from . import HOST_UNAVAILABLE_FIX
from .broker import CapabilityHostError, permission_status, request_permission, status as host_status
from .doctor import build as doctor_build, run_doctor
from .jsonutil import emit_json
from .paths import cli_path, host_executable_path


def _interactive() -> bool:
    return bool(sys.stdin.isatty() and sys.stdout.isatty())


def _prompt(message: str, *, default_yes: bool) -> bool:
    if not _interactive():
        return False
    try:
        answer = input(message).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    if answer == "":
        return default_yes
    return answer in {"y", "yes"}


def _command() -> str:
    """How to type photoctl in this window: by name, or its full path when the
    folder isn't in PATH, as on a new Mac."""
    return "photoctl" if shutil.which("photoctl") else shlex.quote(str(cli_path()))


def _guidance(photos: str) -> str:
    settings = (
        "Open System Settings → Privacy & Security → Photos and allow "
        "PhotoCTL Capability Host. Do not grant Photos to Terminal, Python, "
        "Codex, Claude, or Hermes."
    )
    if photos == "notDetermined":
        return "Photos access has not been requested for PhotoCTL Capability Host."
    if photos == "limited":
        return f"Photos access is limited. {settings} Then run `{_command()} permissions restart-host`."
    if photos in {"denied", "restricted"}:
        return f"Photos access is {photos}. {settings} Then run `{_command()} permissions restart-host`."
    return ""


def _offer_selection(*, json_mode: bool) -> dict[str, Any]:
    """Ask once about the optional Photos selection permission during setup."""
    if json_mode or not _interactive():
        return {"status": "optional", "command": "photoctl permissions automation"}
    try:
        permissions = permission_status()
    except CapabilityHostError:
        return {"status": "unavailable", "command": "photoctl permissions automation"}
    if permissions.get("automation") == "granted":
        return {"status": "granted"}
    print("\nPhotoCTL can also read the items you select in Photos.")
    if not _prompt("Enable selection access? This opens Photos. [Y/n] ", default_yes=True):
        return {"status": "skipped"}
    try:
        subprocess.run(["/usr/bin/open", "-a", "Photos"], capture_output=True, timeout=10, check=True)
        for _ in range(20):
            if permission_status().get("automation") != "photosNotRunning":
                break
            time.sleep(0.25)
        result = request_permission("automation")
    except (OSError, subprocess.SubprocessError, CapabilityHostError):
        print(f"Selection access is not ready. Open Photos and run `{_command()} permissions automation`.")
        return {"status": "unavailable"}
    state = result.get("automation", "unknown")
    print(f"Selection access: {state}.")
    return {"status": state}


def _connect_apps(*, json_mode: bool, yes: bool) -> dict[str, Any]:
    from .mcp.installers import (
        CLIENT_LABELS, TURNED_OFF_NOTE, claude_code_plugin, configured_ids, detected_ids, install_client, turned_off,
    )

    detected = detected_ids()
    installed = set(configured_ids())
    mcp: dict[str, Any] = {
        "title": "Connect your AI apps",
        "detected": detected,
        "clients": [],
        "guidance": "Do not grant Photos to the AI app. PhotoCTL Capability Host already holds it.",
    }
    if json_mode and not yes:
        mcp["status"] = "plan"
        mcp["clients"] = [
            {"id": item, "name": CLIENT_LABELS.get(item, item), "already": item in installed}
            for item in detected
        ]
        return mcp
    if not detected:
        mcp["status"] = "none"
        mcp["message"] = (
            "No supported AI app was detected (Claude Code, Claude Desktop, "
            f"Codex, Grok Build, Antigravity). Run `{_command()} mcp install` later."
        )
        if not json_mode:
            print()
            print("Connect your AI apps")
            print(f"  {mcp['message']}")
        return mcp
    if not json_mode:
        print()
        print("Connect your AI apps")
        for item in detected:
            off = item in installed and turned_off(item)
            mark = " (already connected, but turned off)" if off else " (already connected)" if item in installed else ""
            print(f"  {CLIENT_LABELS.get(item, item)}{mark}")
            if off:
                print(f"    {TURNED_OFF_NOTE}")
    results: list[dict[str, Any]] = []
    for item in detected:
        name = CLIENT_LABELS.get(item, item)
        if item == "claude-code" and claude_code_plugin():
            result = install_client(item)
            results.append(result)
            if not json_mode:
                print(f"  {name}: {result.get('error') or result.get('note')}")
            continue
        if item in installed:
            results.append({"client": item, "ok": True, "skipped": True, "note": "already connected"})
            continue
        proceed = yes or (
            not json_mode
            and _prompt(f"Connect PhotoCTL to {name}? [Y/n] ", default_yes=True)
        )
        if not proceed:
            results.append({"client": item, "ok": True, "skipped": True})
            if not json_mode:
                print(f"  Skipped {name}. Later: {_command()} mcp install --client {item}")
            continue
        result = install_client(item)
        results.append(result)
        if not json_mode:
            print(f"  {name}: {'connected' if result.get('ok') else result.get('error') or 'failed'}")
            if result.get("note"):
                print(f"    {result['note']}")
    mcp["status"] = "updated" if any(item.get("ok") and not item.get("skipped") for item in results) else "skipped"
    mcp["clients"] = results
    return mcp


def _offer_tailscale(*, json_mode: bool) -> dict[str, Any]:
    from .mcp import tailscale
    from .mcp.installers import install_client

    view = tailscale.overview()
    payload: dict[str, Any] = {"title": "Your other devices (Tailscale)", **view}
    if json_mode:
        payload["status"] = "plan"
        payload["state"] = tailscale.state_text(view)
        return payload
    if not view.get("installed"):
        payload["status"] = "unavailable"
        return payload
    if view.get("configured"):
        payload["status"] = "already"
        payload["state"] = tailscale.state_text(view)
        print()
        print("Your other devices (Tailscale)")
        print(f"  {payload['state']}")
        return payload
    print()
    print("Your other devices (Tailscale)")
    print(f"  {tailscale.state_text(view)}")
    if view.get("ready") and view.get("https"):
        print("  Tailscale is on this Mac. PhotoCTL can serve the same tools")
        print("  to your other tailnet devices over HTTPS with a private token.")
    if not view.get("ready") or not view.get("https"):
        payload["status"] = "needs_tailscale"
        print(f"  Later: {_command()} mcp install --client tailscale")
        return payload
    proceed = _prompt("  Serve PhotoCTL to your other devices? [y/N] ", default_yes=False)
    if not proceed:
        payload["status"] = "skipped"
        print(f"  Skipped. Later: {_command()} mcp install --client tailscale")
        return payload
    result = install_client("tailscale")
    payload["install"] = {k: v for k, v in result.items() if k != "token"}
    payload["status"] = "updated" if result.get("ok") else "failed"
    payload.update(tailscale.overview())
    payload["state"] = tailscale.state_text(payload)
    print(f"  {'serving' if result.get('ok') else result.get('error') or 'failed'}")
    if result.get("url"):
        print(f"  {result['url']}")
        print(f"  Reprint remote commands: {_command()} mcp config --format tailscale")
    return payload


def run_onboard(*, json_mode: bool, no_mcp: bool = False, no_tailscale: bool = False, yes: bool = False) -> int:
    result: dict[str, Any] = {"installed": host_executable_path().is_file(), "steps": []}
    if not result["installed"]:
        message = "PhotoCTL Capability Host is not installed. Open Install PhotoCTL.app from the PhotoCTL disk image."
        result["ok"] = False
        result["error"] = message
        result["steps"].append({"name": "install", "ok": False, "detail": message})
        if json_mode:
            emit_json(result)
        else:
            print(message)
            print(f"Then {HOST_UNAVAILABLE_FIX}.")
        return 1

    host = host_status()
    # launchctl returns before the host has opened its socket. Give a loaded
    # service time to answer so a fresh install reaches the Photos prompt.
    deadline = time.monotonic() + 5
    while (
        not host.get("available")
        and host.get("launchAgent", {}).get("loaded")
        and not host.get("launchAgent", {}).get("crashLoop")
        and time.monotonic() < deadline
    ):
        time.sleep(0.1)
        host = host_status(timeout=1)
    permissions = host.get("permissions") if isinstance(host.get("permissions"), dict) else {}
    photos = permissions.get("photos") if isinstance(permissions.get("photos"), str) else "unknown"
    if not host.get("available"):
        message = host.get("error") or "PhotoCTL Capability Host is not ready."
        result["steps"].append({"name": "host", "ok": False, "detail": message})
        result["ok"] = False
        result["error"] = message
        if json_mode:
            emit_json({**result, "doctor": doctor_build(for_agent=True)})
        else:
            print(message)
            print(f"Then {HOST_UNAVAILABLE_FIX}.")
        return 1

    if photos == "notDetermined" and (not json_mode or yes):
        if not json_mode:
            print("Allow PhotoCTL Capability Host to read your library when macOS asks.", flush=True)
        try:
            photos_map = request_permission("photos")
            photos = str(photos_map.get("photos") or "unknown")
            result["steps"].append({"name": "requestPermission", "ok": True, "photos": photos})
        except CapabilityHostError as exc:
            result["steps"].append({"name": "requestPermission", "ok": False, "detail": str(exc)})
            result["ok"] = False
            if json_mode:
                emit_json({**result, "doctor": doctor_build(for_agent=True)})
            else:
                print(str(exc))
            return 1
    elif photos in {"denied", "restricted", "limited"}:
        guidance = _guidance(photos)
        result["steps"].append({"name": "photos", "ok": photos == "limited", "photos": photos, "guidance": guidance})
        if not json_mode:
            print(guidance)

    doctor_payload = doctor_build(for_agent=True)
    result["doctor"] = doctor_payload
    result["photos"] = photos
    result["ok"] = bool(doctor_payload.get("ok"))
    if not result["ok"] and (not json_mode or yes):
        result["mcp"] = {"status": "skipped"}
        result["tailscale"] = {"status": "skipped"}
        if json_mode:
            emit_json(result)
        else:
            run_doctor(json_mode=False, for_agent=True)
        return 1
    if result["ok"]:
        result["selection"] = _offer_selection(json_mode=json_mode)

    if not no_mcp:
        result["mcp"] = _connect_apps(json_mode=json_mode, yes=yes)
        if not no_tailscale:
            result["tailscale"] = _offer_tailscale(json_mode=json_mode)
        else:
            result["tailscale"] = {"status": "skipped"}
    else:
        result["mcp"] = {"status": "skipped"}
        result["tailscale"] = {"status": "skipped"}

    if any(item.get("ok") is False for item in result["mcp"].get("clients", [])) or result["tailscale"].get("status") == "failed":
        result["ok"] = False
    if json_mode:
        emit_json(result)
        return 0 if result["ok"] else 1

    if result["ok"]:
        connected = any(
            item.get("ok") and (not item.get("skipped") or item.get("note") == "already connected")
            for item in result["mcp"].get("clients", [])
        )
        if connected:
            print("\nPhotoCTL is ready. Start a new session in your connected AI app.")
        elif shutil.which("photoctl"):
            print("\nPhotoCTL is ready. Try: photoctl recent")
        else:
            # The installer knows whether a new window will find the command,
            # and prints what to type next.
            print("\nPhotoCTL is ready.")
    else:
        run_doctor(json_mode=False, for_agent=True)
    return 0 if result["ok"] else 1
