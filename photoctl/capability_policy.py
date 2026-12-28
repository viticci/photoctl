"""LOCAL vs HOSTED command policy for the signed PhotoCTL Capability Host.

The Python client never imports PhotoKit. Hosted verbs cross the Unix socket
as a bounded argv frame. This module is data-first so CLI, broker, doctor,
MCP, and tests classify commands the same way.
"""

from __future__ import annotations

from collections.abc import Iterable

LOCAL_COMMANDS = frozenset(
    {
        "splash",
        "help",
        "version",
        "doctor",
        "capabilities",
        "onboard",
        "permissions",
        "preview",
        "edit",
        "export",
        "mark",
        "match",
        "mcp",
        "completion",
    }
)

HOSTED_COMMANDS = frozenset(
    {
        "albums",
        "folders",
        "show",
        "recent",
        "search",
        "info",
        "resources",
        "favorites",
        "stats",
        "lookup",
        "duplicates",
        "selection",
    }
)

WRITE_VERBS = frozenset(
    {
        "add",
        "add-to-album",
        "create-album",
        "delete",
        "favorite",
        "import",
        "remove",
        "trash",
        "unfavorite",
        "write",
    }
)

#: What `photoctl_run` accepts. Everything else is refused: writes, setup
#: commands, and `edit`, `export`, `mark`, `match`, and `preview`, which have their own typed
#: tools.
MCP_RUN_ALLOWLIST = frozenset(
    {
        "albums",
        "folders",
        "show",
        "recent",
        "search",
        "info",
        "resources",
        "favorites",
        "stats",
        "lookup",
        "duplicates",
        "selection",
        "doctor",
        "capabilities",
    }
)

_REQUEST_SCHEMAS = {
    "ping": frozenset({"protocolVersion", "operation"}),
    "status": frozenset({"protocolVersion", "operation"}),
    "permissionStatus": frozenset({"protocolVersion", "operation"}),
    "requestPermission": frozenset({"protocolVersion", "operation", "permission"}),
    "run": frozenset({"protocolVersion", "operation", "argv", "deadlineEpoch"}),
    "export": frozenset(
        {"protocolVersion", "operation", "asset", "resource", "allowNetwork", "deadlineEpoch"}
    ),
    "mark": frozenset({"protocolVersion", "operation", "mark", "assets", "undo", "deadlineEpoch"}),
    "edit": frozenset(
        {
            "protocolVersion", "operation", "asset", "action", "settings", "layers", "draft", "fresh", "zoom",
            "highlight", "uncropped", "compare", "cropTo", "neutral", "width", "allowNetwork", "deadlineEpoch",
        }
    ),
}

#: The permissions `photoctl permissions` may ask the host to request.
HOST_PERMISSIONS = frozenset({"photos", "automation"})

#: The most argv items one hosted command may carry. The host checks the same number.
MAX_HOSTED_ARGS = 128


class CapabilityPolicyError(ValueError):
    """The requested command is outside the fixed host policy."""


def command_scope_payload() -> dict[str, list[str]]:
    return {
        "local": sorted(LOCAL_COMMANDS),
        "hosted": sorted(HOSTED_COMMANDS),
    }


def request_schema(operation: str) -> frozenset[str]:
    try:
        return _REQUEST_SCHEMAS[operation]
    except KeyError as exc:
        raise CapabilityPolicyError(f"unknown broker operation: {operation!r}") from exc


def validate_hosted_argv(argv: Iterable[str]) -> list[str]:
    values = list(argv)
    if not values or len(values) > MAX_HOSTED_ARGS:
        raise CapabilityPolicyError(f"hosted argv must contain between 1 and {MAX_HOSTED_ARGS} arguments")
    if any(not isinstance(value, str) or "\x00" in value for value in values):
        raise CapabilityPolicyError("hosted argv contains a non-string or NUL byte")
    if sum(len(value.encode("utf-8")) for value in values) > 48 * 1024:
        raise CapabilityPolicyError("hosted argv exceeds 48 KiB")
    command = next((item for item in values if not item.startswith("-")), None)
    if command is None:
        raise CapabilityPolicyError("hosted argv is missing a command")
    if command in WRITE_VERBS:
        raise CapabilityPolicyError(f"read_only:{command}")
    if command not in HOSTED_COMMANDS:
        raise CapabilityPolicyError(f"command {command!r} must run in the client")
    return values


def validate_mcp_run_argv(argv: Iterable[str]) -> list[str]:
    values = [str(item) for item in argv]
    command = next((item for item in values if not item.startswith("-")), None)
    if command is None:
        raise CapabilityPolicyError("photoctl_run needs at least one command argument")
    if command not in MCP_RUN_ALLOWLIST:
        raise CapabilityPolicyError(f"photoctl_run refuses `photoctl {command}`")
    return values
