"""Install and runtime paths for PhotoCTL."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from . import HOST_APP_NAME, HOST_EXECUTABLE_NAME, LAUNCH_AGENT_LABEL


def home() -> Path:
    return Path.home()


def support_dir() -> Path:
    override = os.environ.get("PHOTOCTL_SUPPORT_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return home() / "Library" / "Application Support" / "PhotoCTL"


def id_index_path() -> Path:
    return support_dir() / "id-index.json"


def id_index_generation_path() -> Path:
    return support_dir() / "id-index.generation"


def socket_path() -> Path:
    override = os.environ.get("PHOTOCTL_CAPABILITY_HOST_SOCKET", "").strip()
    if override:
        return Path(override).expanduser()
    return support_dir() / "capability-host.sock"


def host_app_path() -> Path:
    override = os.environ.get("PHOTOCTL_CAPABILITY_HOST_APP", "").strip()
    if override:
        return Path(override).expanduser()
    prefix = os.environ.get("PREFIX", "").strip()
    base = Path(prefix).expanduser() if prefix else home()
    app_dir = os.environ.get("PHOTOCTL_APP_DIR", "").strip()
    if app_dir:
        return Path(app_dir).expanduser() / HOST_APP_NAME
    return base / "Applications" / HOST_APP_NAME


def host_executable_path() -> Path:
    return host_app_path() / "Contents" / "MacOS" / HOST_EXECUTABLE_NAME


def launch_agent_path() -> Path:
    override = os.environ.get("PHOTOCTL_LAUNCH_AGENT_DIR", "").strip()
    base = Path(override).expanduser() if override else home() / "Library" / "LaunchAgents"
    return base / f"{LAUNCH_AGENT_LABEL}.plist"


def bin_dir() -> Path:
    override = os.environ.get("PHOTOCTL_BIN_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    prefix = os.environ.get("PREFIX", "").strip()
    if prefix:
        return Path(prefix).expanduser() / "bin"
    # install.sh writes this when somebody chose another folder.
    try:
        recorded = (support_dir() / "commands-folder").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        recorded = ""
    if recorded.startswith("/"):
        return Path(recorded)
    # An upgrade that can't write to ~/.local/bin leaves the commands in ~/bin.
    current, older = home() / ".local" / "bin", home() / "bin"
    return older if not (current / "photoctl").exists() and (older / "photoctl").exists() else current


def cli_path() -> Path:
    return bin_dir() / "photoctl"


def config_dir() -> Path:
    override = os.environ.get("PHOTOCTL_CONFIG_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else home() / ".config"
    return base / "photoctl"


def ensure_private_dir(path: Path, mode: int = 0o700) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(mode)
    except OSError:
        pass
    return path


def socket_metadata(path: Path | None = None) -> dict:
    target = path or socket_path()
    parent = target.parent
    result = {
        "path": str(target),
        "exists": False,
        "secure": False,
        "error": None,
    }
    try:
        parent_meta = parent.lstat()
        if not stat.S_ISDIR(parent_meta.st_mode):
            result["error"] = "socket parent is not a directory"
            return result
        if parent_meta.st_uid != os.getuid() or stat.S_IMODE(parent_meta.st_mode) != 0o700:
            result["error"] = "socket parent must be an owner-only directory"
            return result
        if not target.exists() and not target.is_symlink():
            result["error"] = "Capability Host is not running"
            return result
        meta = target.lstat()
        result["exists"] = True
        if not stat.S_ISSOCK(meta.st_mode):
            result["error"] = "capability-host.sock is not a Unix socket"
            return result
        if meta.st_uid != os.getuid() or stat.S_IMODE(meta.st_mode) != 0o600:
            result["error"] = "socket must be an owner-only Unix socket"
            return result
        result["secure"] = True
    except OSError as exc:
        result["error"] = str(exc)
    return result
