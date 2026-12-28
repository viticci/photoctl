"""The shipped surface must agree with itself.

PhotoCTL states the same facts in several places: the Python package, the
Swift package, the app bundle's Info.plist, the LaunchAgent plist, the
installer, and the docs. When one moves and the others do not, the host
and the client disagree at runtime and the failure is confusing. These
tests make that drift a test failure instead.
"""

from __future__ import annotations

import os
import json
import plistlib
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from photoctl import (
    BUNDLE_IDENTIFIER,
    HOST_APP_NAME,
    HOST_EXECUTABLE_NAME,
    LAUNCH_AGENT_LABEL,
    PROTOCOL_VERSION,
    SCOPE,
    VERSION,
)

SHELL_SCRIPTS = (
    "install.sh",
    "uninstall.sh",
    "scripts/build_capability_host.sh",
    "scripts/dev_host.sh",
    "scripts/download_release.sh",
    "scripts/notarize_distribution.sh",
)
PLISTS = (
    "native/Sources/PhotoCTLCapabilityHost/Info.plist",
    "launchagent/net.macstories.photoctl.capability-host.plist",
)


def swift_constants(repo_root) -> dict[str, str]:
    source = (repo_root / "native/Sources/PhotoCTLCore/Version.swift").read_text()
    found = dict(re.findall(r'static let (\w+) = "([^"]*)"', source))
    found.update(re.findall(r"static let (\w+) = (\d+)", source))
    return found


def host_plist(repo_root) -> dict:
    return plistlib.loads((repo_root / PLISTS[0]).read_bytes())


def agent_plist(repo_root) -> dict:
    return plistlib.loads((repo_root / PLISTS[1]).read_bytes())


def pyproject(repo_root) -> dict:
    return tomllib.loads((repo_root / "pyproject.toml").read_text())


# --- one version ----------------------------------------------------------


def test_the_package_and_the_project_metadata_agree(repo_root):
    assert pyproject(repo_root)["project"]["version"] == VERSION


def test_the_lockfile_pins_the_same_version(repo_root):
    lock = (repo_root / "uv.lock").read_text()
    match = re.search(r'name = "photoctl"\nversion = "([^"]+)"', lock)
    assert match is not None, "photoctl is missing from uv.lock"
    assert match.group(1) == VERSION


def test_the_app_bundle_carries_the_same_version(repo_root):
    assert host_plist(repo_root)["CFBundleShortVersionString"] == VERSION


def test_the_claude_plugin_tracks_the_release_and_starts_the_installed_launcher(repo_root, tmp_path):
    root = repo_root / "plugins/claude-code"
    manifest = json.loads((root / ".claude-plugin/plugin.json").read_text())
    assert manifest["version"] == VERSION
    mcp = json.loads((root / ".mcp.json").read_text())["mcpServers"]["photoctl"]
    launcher = tmp_path / "a quoted ' path" / "photoctl"
    launcher.parent.mkdir()
    launcher.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    launcher.chmod(0o755)
    result = subprocess.run([mcp["command"], *mcp["args"]], check=True, capture_output=True, text=True,
                            env={**os.environ, "PHOTOCTL_MCP_LAUNCHER": str(launcher)})
    assert result.stdout.splitlines() == ["mcp", "serve"]

    # The plugin can update before the app does, so it also starts an older install.
    home, on_path = tmp_path / "home", tmp_path / "on path"
    for folder in (on_path, home / "bin", home / ".local/bin"):
        folder.mkdir(parents=True)
        (folder / "photoctl").write_text(f'#!/bin/sh\necho "{folder.name} of {folder.parent.name} $@"\n')
        (folder / "photoctl").chmod(0o755)
    env = {"HOME": str(home), "PATH": f"{on_path}:/usr/bin:/bin"}
    for expected in ("bin of .local", "bin of home", f"on path of {tmp_path.name}"):
        result = subprocess.run([mcp["command"], *mcp["args"]], capture_output=True, text=True, env=env)
        assert result.stdout == f"{expected} mcp serve\n"
        (on_path if "on path" in expected else home / ("bin" if "home" in expected else ".local/bin")).joinpath("photoctl").unlink()
    result = subprocess.run([mcp["command"], *mcp["args"]], capture_output=True, text=True, env=env)
    assert result.returncode == 127 and "PhotoCTL is not installed" in result.stderr


# --- one identity ---------------------------------------------------------


def test_the_bundle_identifier_is_stated_once_and_copied_everywhere(repo_root):
    constants = swift_constants(repo_root)
    assert constants["bundleIdentifier"] == BUNDLE_IDENTIFIER
    assert host_plist(repo_root)["CFBundleIdentifier"] == BUNDLE_IDENTIFIER
    assert agent_plist(repo_root)["Label"] == BUNDLE_IDENTIFIER


def test_the_launch_agent_label_matches_the_package(repo_root):
    assert agent_plist(repo_root)["Label"] == LAUNCH_AGENT_LABEL


def test_the_executable_name_matches_the_bundle(repo_root):
    plist = host_plist(repo_root)
    assert plist["CFBundleExecutable"] == HOST_EXECUTABLE_NAME
    assert plist["CFBundleName"] == HOST_EXECUTABLE_NAME


def test_the_installer_publishes_the_name_the_package_expects(repo_root):
    installer = (repo_root / "install.sh").read_text()
    assert f'APP_NAME="{HOST_APP_NAME}"' in installer
    assert f'AGENT_LABEL="{LAUNCH_AGENT_LABEL}"' in installer


def _stable_python(repo_root) -> str:
    """The code install.sh runs to pick the interpreter the launcher execs."""
    installer = (repo_root / "install.sh").read_text()
    found = re.search(r"^STABLE_PYTHON='(.*?)'$", installer, re.S | re.M)
    assert found, "install.sh no longer names the launcher's Python in STABLE_PYTHON"
    return found.group(1)


def _chosen_by(interpreter, repo_root) -> str:
    completed = subprocess.run(
        [str(interpreter), "-c", _stable_python(repo_root)],
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


def test_the_launcher_python_is_the_link_not_the_versioned_file(repo_root, tmp_path):
    """A resolved path names one Python version, and Homebrew deletes that
    version when it upgrades. The launcher keeps the path the interpreter
    gives for itself: the link it was run by, or for Homebrew's framework
    build, its /opt/homebrew/opt link."""
    link = tmp_path / "bin" / "python3"
    link.parent.mkdir()
    link.symlink_to(os.path.realpath(sys.executable))
    own = subprocess.run(
        [str(link), "-c", "import sys; print(sys.executable)"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if own == os.path.realpath(own):
        pytest.skip("this interpreter names its resolved file, so no link is at stake")
    assert _chosen_by(link, repo_root) == own


def test_the_launcher_python_is_outside_a_virtualenv(repo_root, tmp_path):
    """An install run from inside a virtualenv must not tie the command to it."""
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    chosen = _chosen_by(venv / "bin" / "python", repo_root)
    assert not chosen.startswith(str(venv))
    assert os.access(chosen, os.X_OK)


# --- one protocol ---------------------------------------------------------


def test_the_client_and_the_host_speak_the_same_protocol_version(repo_root):
    assert int(swift_constants(repo_root)["protocolVersion"]) == PROTOCOL_VERSION


def test_the_capability_scope_is_stated_identically(repo_root):
    assert swift_constants(repo_root)["scope"] == SCOPE
    assert SCOPE == "photos-read"


# --- the read-only promise ------------------------------------------------


#: The library changes PhotoCTL makes, each allowed in one file.
PHOTOKIT_WRITES = {
    "performChanges": {"LivePhotoLibrary+Edit.swift", "LivePhotoLibrary+Mark.swift"},
    "PHAssetChangeRequest": {"LivePhotoLibrary+Edit.swift"},
    "PHAssetCollectionChangeRequest": {"LivePhotoLibrary+Mark.swift"},
    "PHCollectionListChangeRequest": set(),
    "PHAssetCreationRequest": set(),
    "deleteAssets": set(),
    "deleteAssetCollections": set(),
    r"creationRequestForAsset\b": set(),
    "isFavorite = !": set(),
    "isFavorite = true": set(),
    "isHidden = true": set(),
}


def test_a_photokit_write_is_an_edit_or_an_album_and_never_a_delete(repo_root):
    """The product promise is that no original is ever changed or removed.

    The host also links Objective-C (`PhotoCTLObjC`), which could call
    PhotoKit just as well, so those sources are read too.
    """
    sources = repo_root / "native/Sources"
    paths = [path for pattern in ("*.swift", "*.m", "*.h") for path in sources.rglob(pattern)]
    assert any(path.suffix == ".m" for path in paths)
    offenders = [
        f"{path.name}: {needle}"
        for path in paths
        for needle, allowed in PHOTOKIT_WRITES.items()
        if path.name not in allowed and re.search(needle, path.read_text())
    ]
    assert offenders == []


def test_the_python_client_never_imports_photokit(repo_root):
    """Only the signed host may link the Photos framework.

    Read the real import statements rather than grepping, so a module that
    merely mentions PhotoKit in a comment is not a false alarm.
    """
    import ast

    forbidden = {"Photos", "PhotoKit", "objc", "AppKit", "Quartz", "CoreServices"}
    offenders = []
    for path in sorted((repo_root / "photoctl").rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                if name.split(".")[0] in forbidden:
                    offenders.append(f"{path.name}:{node.lineno} imports {name}")
    assert offenders == []


# --- the app bundle -------------------------------------------------------


def test_the_host_is_a_background_app_with_no_dock_icon(repo_root):
    assert host_plist(repo_root)["LSUIElement"] is True


def test_the_host_suppresses_the_limited_library_picker(repo_root):
    assert host_plist(repo_root)["PHPhotoLibraryPreventAutomaticLimitedAccessAlert"] is True


def test_the_minimum_system_version_matches_the_readme(repo_root):
    assert host_plist(repo_root)["LSMinimumSystemVersion"] == "14.0"
    assert "macOS 14 or later" in (repo_root / "README.md").read_text()


# --- the LaunchAgent ------------------------------------------------------


def test_the_agent_restarts_and_starts_at_login(repo_root):
    plist = agent_plist(repo_root)
    assert plist["RunAtLoad"] is True
    assert plist["KeepAlive"] is True
    assert plist["LimitLoadToSessionType"] == "Aqua"


def test_the_agents_run_at_the_priority_of_a_waiting_caller(repo_root):
    """`Background` put the host below all other work: `recent --limit 500`
    took 28 to 57 seconds on a busy Mac, and 1 second from a normal process."""
    from photoctl.mcp.http_transport import http_agent_plist

    assert agent_plist(repo_root)["ProcessType"] == "Interactive"
    assert http_agent_plist(Path("/x/photoctl"))["ProcessType"] == "Interactive"


def test_restarting_the_endpoint_rewrites_its_agent_as_this_version_defines_it(tmp_path, monkeypatch):
    """An upgrade restarts the endpoint. A plain restart kept the plist an
    older version wrote, so a changed definition never reached it."""
    from photoctl.mcp import http_transport

    monkeypatch.setenv("PHOTOCTL_LAUNCH_AGENT_DIR", str(tmp_path))
    monkeypatch.setattr(http_transport, "http_agent_log_path", lambda: tmp_path / "logs/mcp-http.log")
    started: list[Path] = []
    monkeypatch.setattr(http_transport.launch_agents, "bootstrap", lambda label, plist: started.append(plist))
    assert http_transport.restart_http_agent() is False  # nothing installed: nothing to restart

    plist = http_transport.http_agent_plist_path()
    old = {**http_transport.http_agent_plist(Path("/custom/bin/photoctl")), "ProcessType": "Background"}
    plist.write_bytes(plistlib.dumps(old))
    assert http_transport.restart_http_agent() is True
    written = plistlib.loads(plist.read_bytes())
    assert written == http_transport.http_agent_plist(Path("/custom/bin/photoctl"))
    assert started == [plist]


def test_the_agent_creates_owner_only_files(repo_root):
    """Umask 63 is 0o077: nothing the host creates is group or world readable."""
    assert agent_plist(repo_root)["Umask"] == 0o077


def test_the_agent_keeps_no_logs_of_its_own(repo_root):
    plist = agent_plist(repo_root)
    assert plist["StandardOutPath"] == "/dev/null"
    assert plist["StandardErrorPath"] == "/dev/null"


def test_the_agent_template_has_exactly_the_placeholders_the_installer_fills(repo_root):
    arguments = agent_plist(repo_root)["ProgramArguments"]
    assert arguments[0] == "__PHOTOCTL_CAPABILITY_HOST__"
    assert arguments[1] == "--run-capability-host"
    assert arguments[2] == "--socket"
    assert arguments[3] == "__PHOTOCTL_CAPABILITY_HOST_SOCKET__"
    installer = (repo_root / "install.sh").read_text()
    for placeholder in ("__PHOTOCTL_CAPABILITY_HOST__", "__PHOTOCTL_CAPABILITY_HOST_SOCKET__"):
        assert placeholder in installer


# --- shipped scripts ------------------------------------------------------


@pytest.mark.parametrize("name", SHELL_SCRIPTS)
def test_every_shell_script_parses(repo_root, name):
    result = subprocess.run(
        ["/bin/sh", "-n", str(repo_root / name)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("name", SHELL_SCRIPTS)
def test_every_shell_script_fails_fast(repo_root, name):
    text = (repo_root / name).read_text()
    assert text.startswith("#!/bin/bash")
    assert "set -euo pipefail" in text


@pytest.mark.parametrize("name", SHELL_SCRIPTS)
def test_every_shell_script_is_executable(repo_root, name):
    assert (repo_root / name).stat().st_mode & 0o111


# --- checkout hygiene -----------------------------------------------------


def test_git_tracks_no_build_output(repo_root):
    tracked = subprocess.run(
        ["/usr/bin/git", "ls-files"], cwd=repo_root, capture_output=True, text=True
    ).stdout.split()
    for path in tracked:
        assert not path.startswith(".build/")
        assert not path.startswith("native/.build/")
        assert not path.startswith(".bench/")
        assert not path.startswith(".preview-show/")
        assert not path.endswith(".pyc")


# --- packaging ------------------------------------------------------------


def test_the_package_declares_no_runtime_dependencies(repo_root):
    """A CLI that must work on a bare Mac cannot need PyPI at run time."""
    assert pyproject(repo_root)["project"].get("dependencies", []) == []


def test_the_python_floor_matches_the_installer(repo_root):
    assert pyproject(repo_root)["project"]["requires-python"] == ">=3.13"
    assert "(3, 13)" in (repo_root / "install.sh").read_text()


# --- changelog ------------------------------------------------------------


def test_the_changelog_has_a_section_for_the_current_version(repo_root):
    changelog = (repo_root / "CHANGELOG.md").read_text()
    assert re.search(rf"^## {re.escape(VERSION)}\b", changelog, re.M)


# --- the isolated uninstall -----------------------------------------------


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS signature verification")
def test_prebuilt_rejects_unsigned_payload_before_executing_it(repo_root, tmp_path):
    app = tmp_path / "Untrusted.app"
    runtime = app / "Contents/Resources/Python/bin/python3.13"
    runtime.parent.mkdir(parents=True)
    marker = tmp_path / "untrusted-code-executed"
    runtime.write_text(f'#!/bin/sh\ntouch "{marker}"\n', encoding="utf-8")
    runtime.chmod(0o755)
    prefix = tmp_path / "prefix"
    env = dict(os.environ, PREFIX=str(prefix), PHOTOCTL_SKIP_LAUNCHSERVICES="1")
    completed = subprocess.run(
        ["/bin/bash", str(repo_root / "install.sh"), "--prebuilt", str(app)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert completed.returncode != 0
    assert not marker.exists()
    assert not prefix.exists()


def test_an_isolated_uninstall_never_stops_the_live_host(repo_root, tmp_path, monkeypatch):
    """A temp-prefix uninstall must leave the real LaunchAgent running.

    The agent labels are per user, not per prefix. Before this guard,
    `PREFIX=/tmp/... ./uninstall.sh` booted out the live Capability Host.
    """
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    marker = tmp_path / "launchctl-was-called"
    launchctl = fake_bin / "launchctl"
    launchctl.write_text(
        f'#!/bin/sh\necho "$@" >> "{marker}"\nexit 0\n', encoding="utf-8"
    )
    launchctl.chmod(0o755)

    prefix = tmp_path / "prefix"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin" / "photoctl").write_text("# from photoctl.cli import main; raise SystemExit(main())\n", encoding="utf-8")

    env = dict(os.environ)
    env["PATH"] = f"{fake_bin}:{env['PATH']}"
    env["PREFIX"] = str(prefix)
    env["PHOTOCTL_SKIP_LAUNCHSERVICES"] = "1"
    env["PHOTOCTL_CONFIG_DIR"] = str(tmp_path / "config")
    env["PHOTOCTL_SUPPORT_DIR"] = str(tmp_path / "support")
    completed = subprocess.run(
        ["/bin/bash", str(repo_root / "uninstall.sh"), "--keep-config"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert not marker.exists(), marker.read_text()
    assert not (prefix / "bin" / "photoctl").exists()


def test_the_license_notices_match_the_bundled_python(repo_root):
    pinned = json.loads((repo_root / "scripts/python-runtime.json").read_text())["version"]
    assert f"Python {pinned}" in (repo_root / "THIRD_PARTY_NOTICES.txt").read_text()
    assert "THIRD_PARTY_NOTICES.txt" in (repo_root / "scripts/build_distribution.py").read_text()
