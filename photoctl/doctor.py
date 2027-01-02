"""photoctl doctor — installation, host, and Photos authorization."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import HOST_UNAVAILABLE_FIX, PROTOCOL_VERSION, VERSION
from .broker import HOST_TIMEOUT_CODE, LIBRARY_NOT_FOUND_HINT, CapabilityHostError, status as host_status
from .capability_policy import command_scope_payload
from .jsonutil import emit_json
from .paths import host_app_path, host_executable_path, id_index_generation_path, id_index_path

# The Capability Host refuses an id index it cannot decode, so doctor reads
# the file the same way the host does. These mirror `IDIndexRecord` in
# native/Sources/PhotoCTLCore/IDIndex.swift; keep the two in step.
ID_INDEX_MAPS: dict[str, type] = {"byLocalIdentifier": int, "byNumericId": str}
#: Keys the host reads only when present. Present with the wrong type,
#: they fail every hosted read just like a damaged required key.
ID_INDEX_OPTIONAL_MAPS: dict[str, type] = {"cloudToLocal": str}
ID_INDEX_MAX_NEXT_ID = 1_000_000_000

PHOTOS_STATES = frozenset(
    {
        "authorized",
        "limited",
        "denied",
        "restricted",
        "notDetermined",
        "unknown",
    }
)


def _photos_status(host: dict[str, Any]) -> str:
    permissions = host.get("permissions") if isinstance(host.get("permissions"), dict) else {}
    raw = permissions.get("photos")
    if isinstance(raw, str) and raw in PHOTOS_STATES:
        return raw
    library = host.get("library") if isinstance(host.get("library"), dict) else {}
    authorization = library.get("authorization")
    if isinstance(authorization, str) and authorization in PHOTOS_STATES:
        return authorization
    return "unknown"


def _library(host: dict[str, Any], photos: str) -> dict[str, Any]:
    library = host.get("library") if isinstance(host.get("library"), dict) else {}
    limited = library.get("limited")
    if limited is None:
        limited = photos == "limited"
    access_level = library.get("accessLevel") or "readWrite"
    cloud = library.get("cloudIdentifierAvailable")
    if cloud is None:
        cloud = False
    opened = library.get("opened")
    payload = {
        "accessLevel": access_level,
        "limited": bool(limited),
        "cloudIdentifierAvailable": bool(cloud),
        "authorization": photos,
        "opened": opened if isinstance(opened, bool) else None,
    }
    probe_error = library.get("probeError")
    if probe_error:
        payload["probeError"] = probe_error
    return payload


def _add(
    checks: list[dict[str, Any]],
    name: str,
    status: str,
    detail: str,
    fix: str | None = None,
) -> None:
    item: dict[str, Any] = {"name": name, "status": status, "detail": detail}
    if fix:
        item["fix"] = fix
    checks.append(item)


def build(*, for_agent: bool = False) -> dict[str, Any]:
    host = host_status()
    photos = _photos_status(host)
    library = _library(host, photos)
    installed = bool(host.get("installed") or host_executable_path().is_file())
    available = bool(host.get("available"))
    protocol = host.get("protocolVersion")
    error_code = host.get("errorCode")
    timed_out = error_code == HOST_TIMEOUT_CODE
    photos_ok = photos in {"authorized", "limited"}
    limited = photos == "limited"
    opened = library.get("opened")
    full_ready = bool(host.get("fullReady")) and photos_ok and opened is not False
    host_ready = bool(host.get("ready")) and photos_ok and opened is not False
    launch_agent = host.get("launchAgent") if isinstance(host.get("launchAgent"), dict) else {}
    agent_state = str(launch_agent.get("state") or "")
    id_index = _id_index_status()

    route = "capabilityHost" if (available or installed) else "unavailable"
    effective_ready = full_ready

    checks: list[dict[str, Any]] = []
    _add(checks, "macos", "ok", "darwin")
    _add(
        checks,
        "capability_host_installed",
        "ok" if installed else "fail",
        str(host_app_path()) if installed else "host app not found",
        None if installed else "Open Install PhotoCTL.app, or run ./install.sh --bootstrap from a checkout.",
    )
    if available:
        socket_detail = "secure"
        socket_fix = None
        socket_status = "ok"
    elif timed_out:
        socket_detail = str(host.get("error") or "Capability Host timed out (busy or stalled)")
        socket_fix = (
            "The host is installed and Photos authorization is unchanged. "
            "Retry the command, or `photoctl permissions restart-host` if it stays stalled. "
            f"{LIBRARY_NOT_FOUND_HINT} "
            "Do not reinstall (re-signing can reset TCC). Do not grant Photos to Terminal."
        )
        socket_status = "fail"
    elif installed:
        socket_detail = str(host.get("error") or "Capability Host is not answering")
        socket_fix = (
            "PhotoCTL Capability Host is installed but not answering. "
            f"Run `photoctl permissions restart-host`, then {HOST_UNAVAILABLE_FIX}."
        )
        socket_status = "fail"
    else:
        socket_detail = str(host.get("error") or "Capability Host is not running")
        socket_fix = f"Open Install PhotoCTL.app, then {HOST_UNAVAILABLE_FIX}."
        socket_status = "fail"
    _add(checks, "capability_host_socket", socket_status, socket_detail, socket_fix)
    if available:
        protocol_ok = protocol == PROTOCOL_VERSION
        _add(
            checks,
            "capability_host_protocol",
            "ok" if protocol_ok else "fail",
            f"protocol {protocol}/{PROTOCOL_VERSION}",
            None if protocol_ok else f"Reinstall PhotoCTL so the host protocol is {PROTOCOL_VERSION}.",
        )
    else:
        _add(
            checks,
            "capability_host_protocol",
            "warn",
            "not checked (host timed out)" if timed_out else "not checked (host not answering)",
        )
    if timed_out:
        photos_status_name = "warn"
        photos_detail = "not checked (host timed out)"
        photos_fix = (
            "Host is busy or stalled; Photos grant is unchanged. Retry. "
            "Do not grant Photos to Terminal, Python, or the agent. Do not reinstall."
        )
    elif not available:
        photos_status_name = "fail"
        photos_detail = "unavailable (host not answering)" if installed else "unknown"
        photos_fix = (
            "Do not grant Photos to Terminal, Python, or the agent. "
            f"Restart the host with `photoctl permissions restart-host`, then {HOST_UNAVAILABLE_FIX}."
            if installed
            else f"Install the Capability Host with Install PhotoCTL.app, then {HOST_UNAVAILABLE_FIX}."
        )
    else:
        photos_status_name = "ok" if photos == "authorized" else ("warn" if limited else "fail")
        photos_detail = f"{photos}{(' (limited library)' if limited else '')}"
        photos_fix = None
        if photos == "notDetermined":
            photos_fix = "Run `photoctl onboard` or `photoctl permissions photos` so PhotoCTL Capability Host can request Photos access."
        elif photos in {"denied", "restricted", "unknown"} or limited:
            photos_fix = (
                "Grant Photos access to PhotoCTL Capability Host in System Settings → Privacy & Security → Photos. "
                "Do not grant Photos to Terminal, Python, or the agent. Then `photoctl permissions restart-host`."
            )
    _add(
        checks,
        "photos_authorization",
        photos_status_name,
        photos_detail,
        photos_fix if photos_status_name != "ok" else None,
    )
    if available and photos_ok:
        if opened is True:
            _add(checks, "photos_library", "ok", "opened")
        elif opened is False:
            _add(
                checks,
                "photos_library",
                "fail",
                str(library.get("probeError") or "status did not open the library"),
                "The host answered but could not fetch from Photos. "
                "Photos grant is unchanged. Retry or `photoctl permissions restart-host`. "
                "Do not grant Photos to Terminal. Do not reinstall.",
            )
        else:
            _add(
                checks,
                "photos_library",
                "warn",
                "status omitted library.opened",
                "Reinstall PhotoCTL so status probes the library. Do not grant Photos to Terminal.",
            )
    _add(
        checks,
        "effective_access",
        "ok" if effective_ready else "fail",
        f"route={route}; ready={'yes' if effective_ready else 'no'}",
        None
        if effective_ready
        else (
            "PhotoCTL Capability Host timed out or is busy. Retry, or "
            "`photoctl permissions restart-host` if it stays stalled. "
            "Do not reinstall. Do not grant Photos to Terminal."
            if timed_out
            else (
                f"PhotoCTL Capability Host is installed but not answering. "
                f"Run `photoctl permissions restart-host`, then {HOST_UNAVAILABLE_FIX}."
                if installed and not available
                else photos_fix
                if available and photos_fix
                else f"Run `photoctl onboard`, then {HOST_UNAVAILABLE_FIX}."
            )
        ),
    )
    launch_status = "ok"
    launch_detail = agent_state or ("loaded" if launch_agent.get("loaded") else "not loaded")
    launch_fix = None
    if launch_agent.get("stopped"):
        launch_status = "fail"
        launch_detail = f"SIGSTOP / stopped (pid {launch_agent.get('pid')})"
        launch_fix = "The host process is paused (SIGSTOP). Send SIGCONT (`kill -CONT <pid>`) or `photoctl permissions restart-host`."
    elif launch_agent.get("crashLoop"):
        launch_status = "fail"
        launch_detail = (
            f"crash-loop runs={launch_agent.get('runs')} "
            f"lastSignal={launch_agent.get('lastTerminatingSignalName') or launch_agent.get('lastTerminatingSignal')}"
        )
        launch_fix = (
            "The Capability Host keeps crashing. Run `photoctl permissions restart-host`. If it crashes again, "
            "install PhotoCTL again with Install PhotoCTL.app. Do not grant Photos to Terminal."
        )
    elif launch_agent.get("recentCrash"):
        launch_status = "warn"
        signal = launch_agent.get("lastTerminatingSignalName") or launch_agent.get("lastTerminatingSignal")
        launch_detail = (
            f"recent {signal} (now {agent_state or 'running'} "
            f"pid={launch_agent.get('pid')} runs={launch_agent.get('runs')})"
        )
        launch_fix = (
            "KeepAlive already restarted the host. Inspect the last terminating signal. "
            "Do not grant Photos to Terminal. Do not reinstall unless the binary is missing or unsigned."
        )
    elif not launch_agent.get("loaded") and installed:
        launch_status = "warn"
        launch_detail = "LaunchAgent installed but not loaded"
        launch_fix = "Run `photoctl permissions restart-host`."
    elif agent_state == "running":
        launch_status = "ok"
        launch_detail = f"running pid={launch_agent.get('pid')} runs={launch_agent.get('runs')}"
    _add(checks, "capability_host_launchd", launch_status, launch_detail, launch_fix)
    _add(
        checks,
        "id_index",
        id_index["status"],
        id_index["detail"],
        id_index.get("fix"),
    )
    mcp = _mcp_status()
    tail = mcp.get("tailscale") or {}
    from .mcp.tailscale import state_text as tailscale_state_text

    if mcp.get("error"):
        _add(checks, "mcp_configuration", "warn", str(mcp["error"]), "Run photoctl mcp status and repair the reported configuration error.")
    for client in mcp.get("clients", []):
        if client.get("duplicate"):
            _add(checks, "mcp_duplicate", "warn", f"{client['id']} has both the PhotoCTL plugin and a user connection.",
                 "Run `photoctl mcp install --client claude-code`, then start a new session.")
    if tail.get("error"):
        _add(
            checks,
            "mcp_tailscale",
            "warn",
            str(tail["error"]),
            "Run `photoctl mcp install --client tailscale` to set the endpoint up again. Do not reinstall the Capability Host.",
        )
    elif tail.get("configured") and not tail.get("active"):
        _add(
            checks,
            "mcp_tailscale",
            "warn",
            tailscale_state_text(tail),
            "Run `photoctl mcp install --client tailscale` to repair the loopback service and Serve mount. Do not reinstall the Capability Host.",
        )
    elif tail.get("active"):
        _add(checks, "mcp_tailscale", "ok", tailscale_state_text(tail))
    elif tail.get("installed"):
        _add(checks, "mcp_tailscale", "ok", tailscale_state_text(tail))

    failures = sum(1 for check in checks if check["status"] == "fail")
    warnings = sum(1 for check in checks if check["status"] == "warn")
    app = host.get("app") if isinstance(host.get("app"), dict) else {}
    capability_host = {
        "available": available,
        "installed": installed,
        "ready": host_ready,
        "fullReady": full_ready,
        "protocolVersion": protocol,
        "expectedProtocolVersion": PROTOCOL_VERSION,
        "app": {
            "path": app.get("path") or str(host_app_path()),
            "bundleIdentifier": app.get("bundleIdentifier"),
            "installed": installed,
        },
        "permissions": {"photos": photos},
        "library": library,
        "commandScope": host.get("commandScope") or command_scope_payload(),
        "socket": host.get("socket"),
        "launchAgent": launch_agent,
        "error": host.get("error"),
        "errorCode": error_code,
        "scope": host.get("scope"),
        "idIndex": {
            "path": id_index["path"],
            "exists": id_index["exists"],
            "readable": id_index["readable"],
            "generation": id_index.get("generation"),
        },
    }
    result: dict[str, Any] = {
        "ok": failures == 0,
        "warnings": warnings,
        "failures": failures,
        "version": VERSION,
        "access": {"effective": {"route": route, "ready": effective_ready}},
        "capabilityHost": capability_host,
        "library": library,
        "commandScope": command_scope_payload(),
        "checks": checks,
        "mcp": mcp,
    }
    if for_agent:
        result["agent_note"] = _agent_note(checks)
    return result


def _strip_doctor_loop(text: str) -> str:
    """An agent reading this already ran doctor, so do not send it back at once."""

    return " ".join(text.replace(f", then {HOST_UNAVAILABLE_FIX}", ", then check again").split())


def _agent_note(checks: list[dict[str, Any]]) -> str:
    fails = [check for check in checks if check["status"] == "fail"]
    warns = [check for check in checks if check["status"] == "warn"]
    parts: list[str] = []
    if fails:
        first = fails[0]
        parts.append(f"{first['name']}: {first.get('fix') or first['detail']}")
        if len(fails) > 1:
            parts.append(f"{len(fails) - 1} more fail(s) in checks[].fix.")
        else:
            parts.append("Follow checks[].fix.")
    elif warns:
        first = warns[0]
        parts.append(f"{first['name']}: {first.get('fix') or first['detail']}")
        parts.append("Follow checks[].fix.")
    else:
        parts.append("Use access.effective as the authoritative readiness result.")
    parts.append(
        "Direct caller Photos access stays blocked; never grant Photos to "
        "Terminal, Python, Codex, Claude, or Hermes."
    )
    return _strip_doctor_loop(" ".join(parts))


def _mcp_status() -> dict[str, Any]:
    try:
        from .mcp.installers import status as mcp_status

        return mcp_status()
    except Exception as exc:  # noqa: BLE001 — doctor must still return
        return {"ok": False, "error": str(exc), "clients": [], "tailscale": {}}


def _id_index_problem(path: Path) -> str | None:
    """Say why the Capability Host cannot read this id index, or None.

    Doctor is the command an agent is told to run when a hosted read fails,
    and a damaged index is the failure that blocks every hosted read. Checking
    that the file exists proves nothing, so this parses it the way the host
    does: valid JSON, an object, the three required keys with the right value
    types, the optional `cloudToLocal` and `generation` when they are there,
    and a `nextId` the host can still hand out and increment.
    """
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return f"could not be read: {exc.strerror or exc}"
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, ValueError) as exc:
        return f"is not valid JSON: {exc}"
    if not isinstance(value, dict):
        return "does not hold a JSON object"
    for key, member in {**ID_INDEX_MAPS, **ID_INDEX_OPTIONAL_MAPS}.items():
        optional = key in ID_INDEX_OPTIONAL_MAPS
        if key not in value:
            if optional:
                continue
            return f"is missing {key}"
        entries = value[key]
        if entries is None and optional:
            continue
        if not isinstance(entries, dict):
            return f"has a {key} that is not a JSON object"
        if not all(
            isinstance(name, str) and isinstance(item, member) and not isinstance(item, bool)
            for name, item in entries.items()
        ):
            return f"has entries in {key} the host cannot decode"
    generation = value.get("generation")
    if generation is not None and (not isinstance(generation, int) or isinstance(generation, bool)):
        return "has a generation that is not a whole number"
    if "nextId" not in value:
        return "is missing nextId"
    next_id = value["nextId"]
    if not isinstance(next_id, int) or isinstance(next_id, bool):
        return "has a nextId that is not a whole number"
    if next_id < 1 or next_id > ID_INDEX_MAX_NEXT_ID:
        return f"has nextId {next_id}, outside 1...{ID_INDEX_MAX_NEXT_ID}"
    local = value["byLocalIdentifier"]
    numeric = value["byNumericId"]
    if len(local) != len(numeric) or any(
        not name or identifier <= 0 or identifier >= next_id or numeric.get(str(identifier)) != name
        for name, identifier in local.items()
    ):
        return "contains conflicting numeric ID mappings"
    return None


def _id_index_status() -> dict[str, Any]:
    path = id_index_path()
    generation_path = id_index_generation_path()
    generation = None
    if generation_path.is_file():
        try:
            generation = int(generation_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            generation = None
    if not path.is_file() and not generation_path.exists():
        # The host writes both files with the first id, so this is a new install.
        return {
            "status": "ok",
            "path": str(path),
            "exists": False,
            "readable": False,
            "generation": None,
            "detail": "created on the first read",
            "fix": None,
        }
    if not path.is_file():
        return {
            "status": "warn",
            "path": str(path),
            "exists": False,
            "readable": False,
            "generation": generation,
            "detail": "id-index.json is missing; numeric ids will rematerialize from 1 on the next hosted read",
            "fix": (
                "Deleting id-index.json reassigns 1, 2, 3 to different Photos objects. "
                "Do not delete it if you have stored numeric ids."
            ),
        }
    problem = _id_index_problem(path)
    if problem is not None:
        return {
            "status": "fail",
            "path": str(path),
            "exists": True,
            "readable": False,
            "generation": generation,
            "detail": f"{path} {problem}",
            "fix": (
                f"Every hosted read fails until {path.name} is repaired. Restore it from a "
                "backup, or move it aside and let PhotoCTL rebuild it on the next read. "
                "Rebuilding assigns new numeric ids, so 1, 2, 3 will name different photos "
                "than the ones you have stored."
            ),
        }
    detail = f"present next to {path.name}"
    if generation is not None:
        detail = f"generation {generation}"
        if generation > 1:
            detail += " (index was recreated; ids 1, 2, 3 may now name different objects)"
    return {
        "status": "warn" if (generation or 1) > 1 else "ok",
        "path": str(path),
        "exists": True,
        "readable": True,
        "generation": generation,
        "detail": detail,
        "fix": (
            "Numeric PhotoCTL ids were remapped after an index wipe. Relist with albums/recent/search."
            if (generation or 1) > 1
            else None
        ),
    }


#: Metadata public PhotoKit does not publish. Photos keeps it in its own
#: database, which PhotoCTL does not open: reading it would need Full Disk
#: Access for the host and a reader for a private, changing schema.
DATABASE_ONLY = {
    "people": "Named people and faces",
    "photosRecognizedText": "The text Photos itself found in images",
    "photosSceneLabels": "Photos' own scene and object labels",
    "aestheticScores": "Photos' quality and aesthetic scores",
    "duplicateFingerprints": "Photos' own duplicate fingerprints",
}
DATABASE_REASON = (
    "Public PhotoKit does not publish this. It lives in the Photos library database, which "
    "PhotoCTL does not open: that would need Full Disk Access for the Capability Host."
)


def _metadata(host: dict[str, Any], can_read: bool) -> dict[str, Any]:
    """Each field, whether this Mac can read it, and from where."""

    probed = host.get("metadata") if isinstance(host.get("metadata"), dict) else {}

    def photokit(key: str, minimum: str) -> dict[str, Any]:
        available = can_read and probed.get(key) is True
        reason = None
        if not can_read:
            reason = "library read required"
        elif not available:
            reason = f"needs macOS {minimum} or later"
        return {"available": available, "backend": "photokit", "minimumMacOS": minimum, "reason": reason}

    fields: dict[str, Any] = {
        "addedDate": photokit("addedDate", "26"),
        "caption": photokit("extendedMetadata", "27"),
        "keywords": photokit("extendedMetadata", "27"),
        "rating": photokit("rating", "27"),
    }
    fields["addedDate"]["sortable"] = probed.get("addedDateSort") is True
    fields["addedDate"]["filterable"] = probed.get("addedDateFilter") is True
    vision_note = (
        "Computed from the image on this Mac by Vision when a search asks; not Photos' index. "
        "At most 100 images a page; originals only in iCloud need --icloud."
    )
    for key in ("recognizedText", "imageLabels"):
        fields[key] = {
            "available": can_read,
            "backend": "vision",
            "reason": None if can_read else "library read required",
            "note": vision_note,
        }
    for key, label in DATABASE_ONLY.items():
        fields[key] = {"available": False, "backend": None, "reason": f"{label}: {DATABASE_REASON}"}
    return fields


def capabilities() -> dict[str, Any]:
    try:
        host = host_status()
    except CapabilityHostError:
        host = {}
    photos = _photos_status(host)
    can_read = photos in {"authorized", "limited"}
    permissions = host.get("permissions") if isinstance(host.get("permissions"), dict) else {}
    automation = permissions.get("automation") if isinstance(permissions.get("automation"), str) else "unknown"
    read = {"available": can_read, "reason": None if can_read else "library read required"}
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "accessLevel": "read",
        # The Photos library is never written. `export` writes new files
        # outside it; see features.export.
        "writes": False,
        "commands": command_scope_payload(),
        "permissions": {"photos": photos, "automation": automation},
        "features": {
            "libraryRead": {
                "available": can_read,
                "reason": None if can_read else "Photos authorization is not granted to PhotoCTL Capability Host",
            },
            "limitedLibrary": {"available": photos == "limited", "reason": None},
            "resourceInspection": dict(read),
            "locationMetadata": dict(read),
            "cursorPaging": {**read, "note": "recent, search and favorites page to the end of the library with --cursor, and selection to the end of the selection."},
            "lookup": {**read, "note": "Up to 50 assets per call."},
            "preview": {**read, "note": "A derived JPEG, as a file (preview) or an MCP image (photoctl_preview)."},
            "export": {
                **read,
                "note": "Writes new files into a folder you name; AI apps only into folders allowed with "
                "`photoctl mcp export-folders`. Never replaces a file; never changes the library.",
            },
            "match": {**read, "note": "Says whether a file is already in the library. Reads the file; imports nothing."},
            "duplicates": {**read, "note": "exact needs --verify, which reads the originals."},
            "selection": {
                "available": can_read and automation == "granted",
                "reason": None
                if automation == "granted"
                else "Needs Photos open and the Automation grant: run `photoctl permissions automation`.",
                "note": "Up to 500 items per call. --cursor start pages through all of them.",
            },
            "alternateLibraries": {
                "available": False,
                "reason": "PhotoKit reads the System Photo Library only. PhotoCTL does not read other libraries.",
            },
            "capabilityHost": {
                "available": bool(host.get("available")),
                "reason": host.get("error"),
            },
        },
        "metadata": _metadata(host, can_read),
    }


def run_doctor(*, json_mode: bool, for_agent: bool) -> int:
    payload = build(for_agent=for_agent)
    if json_mode:
        emit_json(payload)
    else:
        access = payload["access"]["effective"]
        host = payload["capabilityHost"]
        print("PhotoCTL doctor")
        print(f"Effective access: {access['route']} ready={access['ready']}")
        print(
            f"Capability Host fullReady={host.get('fullReady')} "
            f"protocol {host.get('protocolVersion') or '?'}/{PROTOCOL_VERSION}"
        )
        library = payload["library"]
        print(
            f"Photos: {library.get('authorization')}"
            f"{' (limited)' if library.get('limited') else ''}"
        )
        print()
        for check in payload["checks"]:
            print(f"[{check['status']}] {check['name']}: {check['detail']}")
            if check.get("fix") and check["status"] != "ok":
                print(f"  fix: {check['fix']}")
        if for_agent:
            print()
            print(payload["agent_note"])
    return 0 if payload["ok"] else 1


def run_capabilities(*, json_mode: bool) -> int:
    payload = capabilities()
    if json_mode:
        emit_json(payload)
    else:
        permissions = payload["permissions"]
        print(f"Photos: {permissions['photos']}   Automation: {permissions['automation']}   Library writes: never")
        for title, entries in (("Features", payload["features"]), ("Metadata", payload["metadata"])):
            print(f"\n{title}")
            for name, entry in entries.items():
                # Five fields share one long reason. Say it once, below.
                why = (entry.get("reason") or entry.get("note") or "").replace(f": {DATABASE_REASON}", " *")
                print(f"  {'yes' if entry['available'] else 'no ':3}  {name:22}{why}".rstrip())
        print(f"\n* {DATABASE_REASON}")
    return 0
