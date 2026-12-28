"""Small config helpers under ~/.config/photoctl/."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .paths import config_dir, ensure_private_dir


def path() -> Path:
    return ensure_private_dir(config_dir()) / "config.json"


def load() -> dict[str, Any]:
    target = path()
    if not target.is_file():
        return {}
    try:
        value = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def save(data: dict[str, Any]) -> Path:
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return target


#: Where MCP exports may write until the user names other folders.
DEFAULT_EXPORT_FOLDER = "~/Pictures/PhotoCTL"


def export_folders() -> list[str]:
    """The folders `photoctl_export` may write into, subfolders included.

    Without a saved list, the default folder. A saved empty list turns MCP
    export off.
    """

    value = load().get("mcpExportFolders")
    if not isinstance(value, list):
        return [DEFAULT_EXPORT_FOLDER]
    return [str(item) for item in value if isinstance(item, str) and item]


def set_export_folders(folders: list[str]) -> None:
    data = load()
    data["mcpExportFolders"] = folders
    save(data)


def raw_by_default() -> bool:
    """Whether `photoctl_search` looks for RAW photos when no subtype is given."""

    return load().get("mcpRawDefault") is True


def set_raw_by_default(on: bool) -> None:
    data = load()
    data["mcpRawDefault"] = on
    save(data)


def icloud_by_default() -> bool:
    """Whether a `photoctl_search` of what images show downloads those only in iCloud."""

    return load().get("mcpICloudDefault") is True


def set_icloud_by_default(on: bool) -> None:
    data = load()
    data["mcpICloudDefault"] = on
    save(data)


def mcp_installed_clients() -> list[str]:
    value = load().get("mcpClients")
    if not isinstance(value, list):
        return []
    return [str(item) for item in value]


def add_mcp_client(client_id: str) -> None:
    data = load()
    clients = mcp_installed_clients()
    if client_id not in clients:
        clients.append(client_id)
    data["mcpClients"] = clients
    save(data)


def remove_mcp_client(client_id: str) -> None:
    data = load()
    data["mcpClients"] = [item for item in mcp_installed_clients() if item != client_id]
    save(data)
