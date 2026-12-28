"""Unix-socket client for PhotoCTL Capability Host.

Framing matches PhotoCTLCore: 4-byte big-endian length + JSON object.
The Python process never holds Photos TCC.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from . import (
    BUNDLE_IDENTIFIER,
    HOST_UNAVAILABLE_FIX,
    PROTOCOL_VERSION,
    SCOPE,
)
from .capability_policy import (
    HOST_PERMISSIONS,
    CapabilityPolicyError,
    command_scope_payload,
    request_schema,
    validate_hosted_argv,
)
from .exit_codes import exit_code_for
from .jsonutil import emit_error, parse_json
from .paths import (
    host_app_path,
    host_executable_path,
    socket_metadata,
    socket_path,
)

MAX_REQUEST_BYTES = 12 * 1024 * 1024
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
HOST_UNAVAILABLE_CODE = "capability_host_unavailable"
HOST_UNHEALTHY_CODE = "capability_host_unhealthy"
HOST_TIMEOUT_CODE = "capability_host_timeout"
#: PhotoKit waits without an error when the library is not there, so a timeout
#: is all PhotoCTL sees.
LIBRARY_NOT_FOUND_HINT = (
    "If it keeps timing out, open Photos to check that your library loads. "
    "If the library is on an external drive, connect the drive first."
)
PROTOCOL_MISMATCH_MESSAGE = (
    f"Capability Host protocol mismatch. Reinstall PhotoCTL, then {HOST_UNAVAILABLE_FIX}."
)


class CapabilityHostError(RuntimeError):
    def __init__(self, message: str, *, code: str = HOST_UNHEALTHY_CODE):
        super().__init__(message)
        self.code = code


class HostUnavailable(CapabilityHostError):
    def __init__(self, message: str | None = None):
        super().__init__(
            message or f"PhotoCTL Capability Host is unavailable. {HOST_UNAVAILABLE_FIX} and follow its fix.",
            code=HOST_UNAVAILABLE_CODE,
        )


class HostUnhealthy(CapabilityHostError):
    def __init__(self, message: str | None = None):
        super().__init__(
            message or "PhotoCTL Capability Host is unhealthy.",
            code=HOST_UNHEALTHY_CODE,
        )


class HostTimeout(CapabilityHostError):
    def __init__(self, message: str | None = None):
        super().__init__(
            message
            or (
                "PhotoCTL Capability Host timed out. It is installed and likely "
                "busy or stalled; Photos authorization is unchanged. If a "
                "request is stuck, the host restarts itself about 15 seconds after "
                "that request's time limit. Retry then, or "
                "`photoctl permissions restart-host` if it stays stalled. "
                f"{LIBRARY_NOT_FOUND_HINT} Do not reinstall."
            ),
            code=HOST_TIMEOUT_CODE,
        )


class RequestCancelled(BaseException):
    """The caller no longer wants the answer.

    Not an `Exception`, like `KeyboardInterrupt`: no handler may turn it into
    an ordinary failure and carry on with the next step.
    """


_waiting = threading.local()


@contextmanager
def cancelled_by(event: threading.Event) -> Iterator[None]:
    """Stop this thread's host requests once `event` is set.

    Stopping closes the socket. The host notices, drops the work, and is free
    for the next request.
    """

    _waiting.event = event
    try:
        yield
    finally:
        _waiting.event = None


def _check_cancelled() -> None:
    event = getattr(_waiting, "event", None)
    if event is not None and event.is_set():
        raise RequestCancelled


class HostedBrokerError(Exception):
    def __init__(self, code: str, message: str, *, extra: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra or {}


def _json_bytes(payload: dict[str, Any], *, limit: int) -> bytes:
    data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(data) > limit:
        raise HostUnhealthy("IPC payload exceeds its size limit")
    return data


def _send_frame(
    connection: socket.socket,
    payload: dict[str, Any],
    *,
    limit: int,
    descriptor: int | None = None,
) -> None:
    body = _json_bytes(payload, limit=limit)
    frame = struct.pack("!I", len(body)) + body
    if descriptor is None:
        connection.sendall(frame)
        return
    # The descriptor rides with the first bytes (SCM_RIGHTS); the host reads
    # it with the frame header. The rest of a large frame follows plainly.
    sent = socket.send_fds(connection, [frame], [descriptor])
    if sent < len(frame):
        connection.sendall(frame[sent:])


def _recv_exact(connection: socket.socket, size: int, *, deadline: float) -> bytes:
    chunks = bytearray()
    cancellable = getattr(_waiting, "event", None) is not None
    while len(chunks) < size:
        _check_cancelled()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("IPC receive deadline expired")
        connection.settimeout(min(remaining, 0.2) if cancellable else remaining)
        try:
            chunk = connection.recv(size - len(chunks))
        except TimeoutError:
            continue
        if not chunk:
            raise EOFError("peer closed the capability connection")
        chunks.extend(chunk)
    return bytes(chunks)


def _recv_response(connection: socket.socket, *, deadline: float) -> dict[str, Any]:
    header = _recv_exact(connection, 4, deadline=deadline)
    (length,) = struct.unpack("!I", header)
    if length <= 0 or length > MAX_RESPONSE_BYTES:
        raise HostUnhealthy("Capability Host returned an invalid IPC frame.")
    try:
        payload = json.loads(_recv_exact(connection, length, deadline=deadline))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HostUnhealthy("Capability Host returned an invalid IPC frame.") from exc
    if not isinstance(payload, dict):
        raise HostUnhealthy("Capability Host returned an invalid IPC frame.")
    return payload


def _request(
    payload: dict[str, Any],
    *,
    timeout: float,
    descriptor: int | None = None,
) -> dict[str, Any]:
    extra = set(payload) - set(request_schema(str(payload.get("operation") or "")))
    if extra:
        raise HostUnhealthy(f"broker request fields are invalid: {sorted(extra)}")
    _check_cancelled()
    metadata = socket_metadata()
    if metadata.get("secure") is not True:
        if metadata.get("exists"):
            raise HostUnhealthy(metadata.get("error") or "Capability Host socket is unsafe")
        raise HostUnavailable()
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    deadline = time.monotonic() + timeout
    try:
        connection.settimeout(max(0.001, deadline - time.monotonic()))
        connection.connect(str(socket_path()))
        _send_frame(connection, payload, limit=MAX_REQUEST_BYTES, descriptor=descriptor)
        return _recv_response(connection, deadline=deadline)
    except TimeoutError as exc:
        # A busy host still accepts the connection; the wait then runs out.
        raise HostTimeout() from exc
    except (OSError, EOFError) as exc:
        # Nothing is listening (a stale socket file after SIGTERM refuses
        # the connection), or the host hung up.
        raise HostUnavailable() from exc
    finally:
        connection.close()


def ping(*, timeout: float = 10) -> dict[str, Any]:
    response = _request(
        {"protocolVersion": PROTOCOL_VERSION, "operation": "ping"},
        timeout=timeout,
    )
    if response.get("status") != "ok" or response.get("protocolVersion") != PROTOCOL_VERSION:
        raise HostUnhealthy("Capability Host returned an invalid ping response")
    return response


def _app_status() -> dict[str, Any]:
    app = host_app_path()
    executable = host_executable_path()
    identifier = None
    plist = app / "Contents" / "Info.plist"
    if plist.is_file():
        try:
            import plistlib

            value = plistlib.loads(plist.read_bytes()).get("CFBundleIdentifier")
            identifier = value if isinstance(value, str) else None
        except (OSError, ValueError, plistlib.InvalidFileException):
            identifier = None
    installed = executable.is_file() and os.access(executable, os.X_OK)
    return {
        "path": str(app),
        "installed": installed,
        "executable": str(executable),
        "bundleIdentifier": identifier or BUNDLE_IDENTIFIER,
    }


def _launch_agent_status() -> dict[str, Any]:
    from .launch_agents import inspect as inspect_launch_agent

    return inspect_launch_agent()


def _base_status() -> dict[str, Any]:
    app = _app_status()
    return {
        "status": "error",
        "installed": app["installed"],
        "available": False,
        "ready": False,
        "fullReady": False,
        "protocolVersion": None,
        "expectedProtocolVersion": PROTOCOL_VERSION,
        "scope": SCOPE,
        "supportsStdin": False,
        "supportsTTYStdin": False,
        "supportsWorkingDirectory": False,
        "socket": socket_metadata(),
        "launchAgent": _launch_agent_status(),
        "app": app,
        "permissions": None,
        "library": None,
        "commandScope": command_scope_payload(),
        "error": None,
        "errorCode": None,
    }


def status(*, timeout: float = 10) -> dict[str, Any]:
    result = _base_status()
    if result["socket"].get("secure") is not True:
        result["error"] = result["socket"].get("error") or "Capability Host is not running"
        return result
    try:
        response = _request(
            {"protocolVersion": PROTOCOL_VERSION, "operation": "status"},
            timeout=timeout,
        )
    except CapabilityHostError as exc:
        result["error"] = str(exc)
        result["errorCode"] = exc.code
        return result
    if response.get("protocolVersion") != PROTOCOL_VERSION:
        result["error"] = "Capability Host protocol mismatch"
        result["protocolVersion"] = response.get("protocolVersion")
        return result
    for key in (
        "status",
        "ready",
        "fullReady",
        "protocolVersion",
        "scope",
        "permissions",
        "library",
        "commandScope",
        "metadata",
        "error",
    ):
        if key in response:
            result[key] = response[key]
    result["available"] = True
    result["installed"] = True
    if isinstance(response.get("app"), dict):
        merged = dict(result["app"])
        merged.update(response["app"])
        result["app"] = merged
    return result


def permission_status(*, timeout: float = 10) -> dict[str, Any]:
    response = _request(
        {"protocolVersion": PROTOCOL_VERSION, "operation": "permissionStatus"},
        timeout=timeout,
    )
    if response.get("status") != "ok" or not isinstance(response.get("permissions"), dict):
        raise HostUnhealthy(str(response.get("message") or "invalid permission status"))
    return response["permissions"]


def request_permission(kind: str = "photos", *, timeout: float = 120) -> dict[str, Any]:
    """Ask the host to request `photos` or `automation` (Apple Events to
    Photos, for `selection`).

    This is the only path to the Automation prompt. The Photos prompt can
    also appear on an ordinary library read while Photos access has never
    been requested, as on a first read after installing; the host then
    waits up to 90 seconds for an answer.
    """
    if kind not in HOST_PERMISSIONS:
        raise CapabilityPolicyError("expected photos or automation")
    response = _request(
        {
            "protocolVersion": PROTOCOL_VERSION,
            "operation": "requestPermission",
            "permission": kind,
        },
        timeout=timeout,
    )
    if response.get("status") != "ok" or not isinstance(response.get("permissions"), dict):
        raise HostUnhealthy(str(response.get("message") or "permission request failed"))
    return response["permissions"]


def _decode_b64(value: Any) -> bytes:
    if not isinstance(value, str) or not value:
        return b""
    try:
        return base64.b64decode(value)
    except (ValueError, TypeError):
        return b""


def _write_stream(stream: Any, payload: bytes) -> None:
    if not payload:
        return
    buffer = getattr(stream, "buffer", None)
    if buffer is not None:
        buffer.write(payload)
        buffer.flush()
        return
    stream.write(payload.decode("utf-8", errors="replace"))
    stream.flush()


def _json_argv(argv: list[str]) -> list[str]:
    """Add the output flag before `--`, preserving literal IDs and search text."""
    separator = argv.index("--") if "--" in argv else len(argv)
    if "--json" in argv[:separator] or "--format=json" in argv[:separator]:
        return argv
    return [*argv[:separator], "--json", *argv[separator:]]


def _run_request(argv: list[str], *, timeout: float) -> dict[str, Any]:
    """Send one hosted command and return the host's response frame."""
    return _request(
        {
            "protocolVersion": PROTOCOL_VERSION,
            "operation": "run",
            "argv": argv,
            "deadlineEpoch": time.time() + timeout,
        },
        timeout=timeout,
    )


def run(argv: list[str], *, timeout: float = 180, json_mode: bool = False) -> int:
    try:
        hosted = validate_hosted_argv(argv)
    except CapabilityPolicyError as exc:
        code = "read_only" if str(exc).startswith("read_only:") else "invalid_argument"
        emit_error(code=code, message=str(exc))
        return exit_code_for(code)
    if json_mode:
        hosted = _json_argv(hosted)
    try:
        response = _run_request(hosted, timeout=timeout)
    except CapabilityHostError as exc:
        emit_error(code=exc.code, message=str(exc))
        return 1

    if response.get("status") == "error":
        # The host refuses a malformed argv before it dispatches, so this
        # branch carries usage errors as well as host failures. Returning
        # a flat 1 was what made `photoctl show -1` exit 1 while
        # `photoctl show 26 26` exited 2.
        code = str(response.get("code") or HOST_UNHEALTHY_CODE)
        emit_error(
            code=code,
            message=str(response.get("message") or "Capability Host error"),
        )
        return exit_code_for(code)
    if response.get("protocolVersion") != PROTOCOL_VERSION:
        emit_error(code="protocol_mismatch", message=PROTOCOL_MISMATCH_MESSAGE)
        return 1

    stdout = _decode_b64(response.get("stdoutBase64"))
    stderr = _decode_b64(response.get("stderrBase64"))
    _write_stream(sys.stdout, stdout)
    if response.get("stderrRelayed") is not True:
        _write_stream(sys.stderr, stderr)
    _maybe_draw_preview(response, json_mode=json_mode, argv=hosted)
    try:
        return int(response.get("exitCode") or 0)
    except (TypeError, ValueError):
        return 1


def _maybe_draw_preview(response: dict[str, Any], *, json_mode: bool, argv: list[str]) -> None:
    if json_mode:
        return
    preview = _decode_b64(response.get("previewBase64"))
    if not preview:
        # `--images` asked for a picture; say why there is none rather than
        # printing the rows as if nothing had been asked.
        message = _preview_error(response).get("message")
        if message:
            sys.stderr.write(f"No preview: {message}\n")
            sys.stderr.flush()
        return
    from .images import maybe_render_preview

    def say_why(reason: str) -> None:
        sys.stderr.write(f"No preview: {reason}\n")
        sys.stderr.flush()

    # Words after `--` are the caller's own text, not flags.
    options = argv[: argv.index("--")] if "--" in argv else argv
    mode = None
    for index, item in enumerate(options):
        if item == "--image-mode" and index + 1 < len(options):
            mode = options[index + 1]
        elif item.startswith("--image-mode="):
            mode = item.partition("=")[2]
    rendered = maybe_render_preview(
        preview,
        json_output=False,
        images="--images" in options,
        mode=mode,
        on_error=say_why,
    )
    if not rendered:
        return
    sys.stdout.write(rendered)
    if not rendered.endswith("\n"):
        sys.stdout.write("\n")
    sys.stdout.flush()


def request_preview(
    token: str | list[str],
    *,
    width: int = 2048,
    zoom: str | None = None,
    icloud: bool = False,
    timeout: float = 90,
) -> bytes:
    """Ask the host for a derived JPEG preview. Does not change Photos.

    Several ids come back in one picture, four to a row, each labelled.
    """

    return request_sheet(token, width=width, zoom=zoom, icloud=icloud, timeout=timeout)[0]


def request_sheet(
    token: str | list[str], *, width: int, zoom: str | None = None, icloud: bool = False, timeout: float = 90
) -> tuple[bytes, dict[str, Any]]:
    """The preview and what the host says about it: `similar`, the ids that look
    like one scene, a group each, and `notes`, by id, why a photo is missing or
    what to know about how it is shown."""

    tokens = [token] if isinstance(token, str) else [str(item) for item in token]
    argv = ["show" if isinstance(token, str) else "lookup", "--images", "--image-width", str(width)]
    if zoom is not None:
        argv += ["--zoom", zoom]
    if icloud:
        argv.append("--icloud")
    # After `--`, an id that starts with a dash is still an id.
    argv += ["--", *tokens]
    try:
        response = _run_request(validate_hosted_argv(argv), timeout=timeout)
    except CapabilityPolicyError as exc:
        raise HostedBrokerError("invalid_argument", str(exc)) from exc
    except CapabilityHostError as exc:
        raise HostedBrokerError(exc.code, str(exc)) from exc
    if response.get("status") == "error":
        raise HostedBrokerError(
            str(response.get("code") or HOST_UNHEALTHY_CODE),
            str(response.get("message") or "Capability Host error"),
        )
    if response.get("protocolVersion") != PROTOCOL_VERSION:
        raise HostedBrokerError("protocol_mismatch", PROTOCOL_MISMATCH_MESSAGE)
    stderr = _decode_b64(response.get("stderrBase64")).decode("utf-8", errors="replace").strip()
    if int(response.get("exitCode") or 0) != 0:
        parsed = parse_json(stderr)
        if isinstance(parsed, dict) and parsed.get("code"):
            raise HostedBrokerError(str(parsed["code"]), str(parsed.get("message") or stderr))
        raise HostedBrokerError(
            HOST_UNHEALTHY_CODE,
            stderr or "Capability Host did not return a preview.",
        )
    preview = _decode_b64(response.get("previewBase64"))
    if not preview:
        # The host says why. Without that, every failure read "use --icloud",
        # including a timeout with --icloud already given.
        failure = _preview_error(response)
        raise HostedBrokerError(
            failure.get("code") or "preview_unavailable",
            failure.get("message")
            or "Photos did not return a preview. Use --icloud if the original is only in iCloud.",
        )
    about = {"similar": response.get("previewSimilar"), "notes": response.get("previewNotes")}
    return preview, {name: value for name, value in about.items() if value}


def request_export(
    token: str,
    resource: str,
    descriptor: int,
    *,
    allow_network: bool = False,
    timeout: float = 600,
) -> dict[str, Any]:
    """Have the host stream one resource of one asset into `descriptor`.

    `descriptor` is an empty file this process created and opened for
    writing. It travels over the socket, so the host writes into that file
    and nowhere else, and needs no access to its folder. Writing a new file
    does not change the Photos library.
    """

    payload = {
        "protocolVersion": PROTOCOL_VERSION,
        "operation": "export",
        "asset": str(token),
        "resource": resource,
        "allowNetwork": bool(allow_network),
        "deadlineEpoch": time.time() + timeout,
    }
    try:
        response = _request(payload, timeout=timeout, descriptor=descriptor)
    except CapabilityHostError as exc:
        raise HostedBrokerError(exc.code, str(exc)) from exc
    if response.get("status") == "error":
        raise HostedBrokerError(
            str(response.get("code") or HOST_UNHEALTHY_CODE),
            str(response.get("message") or "Capability Host error"),
        )
    if response.get("protocolVersion") != PROTOCOL_VERSION:
        raise HostedBrokerError("protocol_mismatch", PROTOCOL_MISMATCH_MESSAGE)
    return response


def _preview_error(response: dict[str, Any]) -> dict[str, str]:
    """The host's reason a requested preview was not made, if it sent one."""
    failure = response.get("previewError")
    if not isinstance(failure, dict):
        return {}
    return {key: str(failure[key]) for key in ("code", "message") if failure.get(key)}


def run_hosted(argv: list[str], *, timeout: float = 180) -> Any:
    """Return decoded hosted JSON for the hosted-command helper."""

    try:
        response = _run_request(_json_argv(validate_hosted_argv(argv)), timeout=timeout)
    except CapabilityPolicyError as exc:
        code = "read_only" if str(exc).startswith("read_only:") else "invalid_argument"
        raise HostedBrokerError(code, str(exc)) from exc
    except CapabilityHostError as exc:
        raise HostedBrokerError(exc.code, str(exc)) from exc
    if response.get("status") == "error":
        raise HostedBrokerError(
            str(response.get("code") or HOST_UNHEALTHY_CODE),
            str(response.get("message") or "Capability Host error"),
        )
    try:
        exit_code = int(response.get("exitCode") or 0)
    except (TypeError, ValueError):
        exit_code = 1
    if exit_code != 0:
        # The command ran and failed: its error object is on stderr. Calling
        # that "did not return JSON" turned every `not_found` into a sick host.
        stderr = _decode_b64(response.get("stderrBase64")).decode("utf-8", errors="replace").strip()
        failure = parse_json(stderr)
        if isinstance(failure, dict) and failure.get("code"):
            raise HostedBrokerError(str(failure["code"]), str(failure.get("message") or stderr))
        raise HostedBrokerError(HOST_UNHEALTHY_CODE, stderr or "Capability Host command failed.")
    stdout = _decode_b64(response.get("stdoutBase64")).decode("utf-8", errors="replace")
    parsed = parse_json(stdout)
    if parsed is None:
        raise HostedBrokerError(
            HOST_UNHEALTHY_CODE,
            "Capability Host did not return JSON.",
        )
    return parsed


def restart_host() -> dict[str, Any]:
    from . import LAUNCH_AGENT_LABEL

    label = f"gui/{os.getuid()}/{LAUNCH_AGENT_LABEL}"
    process = subprocess.run(
        ["/bin/launchctl", "kickstart", "-k", label],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    return {
        "status": "restarted" if process.returncode == 0 else "error",
        "label": LAUNCH_AGENT_LABEL,
        "exitCode": process.returncode,
        "stderr": (process.stderr or "").strip(),
    }
