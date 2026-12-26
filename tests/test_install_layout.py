"""Where the commands go, and how an install from before 1.2.0 moves there.

Every install and uninstall here runs the real script with a throwaway HOME and
nothing else set, as the disk image does. Signing and services are doubles.
"""

import json
import os
from pathlib import Path
import plistlib
import shlex
import signal
import subprocess
import sys

import pytest

from photoctl import paths
from test_install_upgrade import executable, in_terminal, new_terminal_window, staged_checkout

SUPPORT = "Library/Application Support/PhotoCTL"
AGENTS = "Library/LaunchAgents"
HOST_AGENT = f"{AGENTS}/net.macstories.photoctl.capability-host.plist"
HTTP_AGENT = f"{AGENTS}/net.macstories.photoctl.mcp-http.plist"
APP = "PhotoCTL Capability Host.app"
MARKER = ".photoctl-capability-host-signing-identity"
IDENTITY = "Developer ID Application: The Last Install (ABCDE12345)"
OTHER_TOOL = "#!/bin/sh\necho another tool\n"
#: The path the installer writes into the command: not a virtualenv's.
PYTHON = getattr(sys, "_base_executable", "") or sys.executable
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


class Mac:
    """A throwaway home, with doubles for the tools that reach the real Mac."""

    def __init__(self, repo_root: Path, tmp_path: Path):
        self.repo, self.tmp, self.home = repo_root, tmp_path, tmp_path / "home"
        self.home.mkdir()
        self.fakebin, self.log = tmp_path / "fakebin", tmp_path / "calls.log"
        executable(self.fakebin / "codesign", f'#!/bin/sh\necho "codesign $*" >> "{self.log}"\n')
        executable(self.fakebin / "launchctl", f'#!/bin/sh\necho "launchctl $*" >> "{self.log}"\n[ "$1" != print ]\n')
        executable(self.fakebin / "security", f'#!/bin/sh\necho \'  1) 0123 "{IDENTITY}"\'\n')
        self.source: Path | None = None

    def env(self, path: str = "", **more: str) -> dict[str, str]:
        return {"HOME": str(self.home), "SHELL": "/bin/zsh", "PHOTOCTL_PYTHON": sys.executable,
                "PATH": f"{self.fakebin}:{path + ':' if path else ''}{SYSTEM_PATH}", **more}

    def installer(self, failure: str | None = None) -> list[str]:
        if self.source is None:
            self.source = staged_checkout(self.repo, self.tmp, failure)
            (self.source / "photoctl/cli.py").write_text("def main():\n    print('new')\n    return 0\n")
        return ["/bin/bash", str(self.source / "install.sh"), "--from-source"]

    def install(self, *options: str, path: str = "", **more: str) -> subprocess.CompletedProcess:
        return subprocess.run([*self.installer(), *options], env=self.env(path, **more),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)

    def uninstall(self, *options: str, path: str = "", **more: str) -> subprocess.CompletedProcess:
        return subprocess.run(["/bin/bash", str(self.repo / "uninstall.sh"), *options], env=self.env(path, **more),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)

    def older_install(self, folder: str = "bin", app_folder: str = "Applications") -> None:
        """What 1.0.0 to 1.1.1 left behind, with the service for other devices on."""
        library = self.home / SUPPORT / "python"
        client = library / "photoctl"
        client.mkdir(parents=True)
        (client / "__init__.py").write_text("")
        (client / "cli.py").write_text("def main():\n    print('old')\n    return 0\n")
        code = f"import sys; sys.path.insert(0, {str(library)!r}); from photoctl.cli import main; raise SystemExit(main())"
        commands = self.home / folder
        executable(commands / "photoctl", f'#!/bin/sh\nexec {shlex.quote(PYTHON)} -B -I -S -c {shlex.quote(code)} "$@"\n')
        for name in ("pctl", "photos"):
            (commands / name).symlink_to("photoctl")
        (commands / MARKER).write_text(IDENTITY + "\n")
        (commands / ".photoctl-capability-host-app").write_text("an app path\n")
        (self.home / SUPPORT / "id-index.json").write_text('{"keep": "numeric IDs"}')
        config = self.home / ".config/photoctl/config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"keep": "export folders"}')
        app = self.home / app_folder / APP
        (app / "Contents").mkdir(parents=True)
        (self.home / AGENTS).mkdir(parents=True)
        (self.home / HOST_AGENT).write_bytes(plistlib.dumps({
            "ProgramArguments": [f"{app}/Contents/MacOS/PhotoCTL Capability Host", "--run-capability-host"],
            "EnvironmentVariables": {"PHOTOCTL_SUPPORT_DIR": str(self.home / SUPPORT)}}))
        (self.home / HTTP_AGENT).write_bytes(plistlib.dumps(self.service(commands / "photoctl")))

    @staticmethod
    def service(command: Path) -> dict:
        return {"Label": "net.macstories.photoctl.mcp-http", "KeepAlive": True,
                "ProgramArguments": [str(command), "mcp", "serve", "--http"]}

    def tree(self) -> dict[str, tuple]:
        """Every path in the home, so "nothing changed" means nothing at all.

        Compiled Python counts without its bytes, which differ from run to run.
        """
        found = {}
        for path in sorted(self.home.rglob("*")):
            name = str(path.relative_to(self.home))
            if path.is_symlink():
                found[name] = ("link", os.readlink(path))
            else:
                found[name] = ("folder",) if path.is_dir() else (
                    path.stat().st_mode, b"" if path.suffix == ".pyc" else path.read_bytes())
        return found

    def commands(self, folder: str) -> dict[str, str]:
        """What is in a folder: a link's target, or what the command prints."""
        found = {}
        for path in sorted((self.home / folder).iterdir()):
            found[path.name] = os.readlink(path) if path.is_symlink() else self.run(path)
        return found

    def run(self, command: Path) -> str:
        return subprocess.run([str(command)], capture_output=True, text=True, timeout=30).stdout.strip()


@pytest.fixture
def mac(repo_root, tmp_path) -> Mac:
    return Mac(repo_root, tmp_path)


def ok(result: subprocess.CompletedProcess) -> str:
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


NEW = {"pctl": "photoctl", "photoctl": "new", "photos": "photoctl"}


def test_a_new_install_puts_only_the_commands_in_local_bin(mac):
    ok(mac.install())
    assert mac.commands(".local/bin") == NEW
    assert not (mac.home / "bin").exists()
    assert (mac.home / SUPPORT / MARKER).exists() is False  # No identity was chosen: an ad hoc build.
    ok(mac.uninstall())
    assert list((mac.home / ".local/bin").iterdir()) == []
    assert not (mac.home / SUPPORT).exists()


def test_an_upgrade_moves_the_commands_and_keeps_everything_that_used_them(mac):
    mac.older_install()
    executable(mac.home / "bin/mail", OTHER_TOOL)
    before = mac.tree()
    output = ok(mac.install(path=f"{mac.home}/bin"))
    main = str(mac.home / ".local/bin/photoctl")
    assert mac.commands(".local/bin") == NEW
    assert mac.commands("bin") == {"mail": "another tool", "pctl": main, "photoctl": main, "photos": main}
    assert mac.run(mac.home / "bin/photoctl") == mac.run(mac.home / "bin/pctl") == "new"
    assert "anything that uses the old path still works" in output
    # The next source build has to be signed as the last one was, or Photos access is lost.
    assert f"--sign {IDENTITY}" in mac.log.read_text()
    assert (mac.home / SUPPORT / MARKER).read_text() == IDENTITY + "\n"
    assert plistlib.loads((mac.home / HTTP_AGENT).read_bytes()) == mac.service(Path(main))
    after = mac.tree()
    for name in (f"{SUPPORT}/id-index.json", ".config/photoctl/config.json"):
        assert after[name] == before[name]
    ok(mac.install(path=f"{mac.home}/bin"))
    assert mac.tree() == after


def test_a_short_name_that_belongs_to_another_tool_stays(mac):
    """On Federico's laptop ~/.local/bin/pctl is PocketCTL's, and ~/bin/pctl is ours."""
    mac.older_install()
    theirs = mac.home / ".local/bin/pctl"
    executable(theirs, OTHER_TOOL)
    assert f"{theirs} belongs to something else" in ok(mac.install())
    assert mac.commands(".local/bin") == {**NEW, "pctl": "another tool"}
    assert mac.run(mac.home / "bin/pctl") == "new"
    ok(mac.uninstall())
    assert mac.commands(".local/bin") == {"pctl": "another tool"}
    assert mac.commands("bin") == {}


@pytest.mark.parametrize("older", [True, False])
def test_another_tools_photoctl_stops_the_install_before_it_changes_anything(mac, older):
    if older:
        mac.older_install()
    executable(mac.home / ".local/bin/photoctl", OTHER_TOOL)
    before = mac.tree()
    result = mac.install()
    assert result.returncode == 1
    assert "/.local/bin/photoctl belongs to something else, so nothing was changed." in result.stderr
    assert mac.tree() == before
    ok(mac.uninstall())
    assert mac.commands(".local/bin") == {"photoctl": "another tool"}


def test_a_photoctl_in_the_old_folder_that_is_not_ours_stays(mac):
    executable(mac.home / "bin/photoctl", OTHER_TOOL)
    ok(mac.install())
    assert mac.commands(".local/bin") == NEW
    assert mac.commands("bin") == {"photoctl": "another tool"}


@pytest.mark.parametrize("link, target", [
    (".local/bin/photoctl", "{home}/bin/photoctl"),
    (".local/bin/photoctl", "../../bin/photoctl"),
    (".local/bin/pctl", "{home}/bin/pctl"),
])
def test_a_link_somebody_made_to_the_old_command_becomes_the_command(mac, link, target):
    mac.older_install()
    (mac.home / ".local/bin").mkdir(parents=True)
    (mac.home / link).symlink_to(target.format(home=mac.home))
    ok(mac.install())
    assert mac.commands(".local/bin") == NEW
    assert mac.run(mac.home / "bin/photoctl") == "new"


@pytest.mark.parametrize("link, target", [("bin", ".local/bin"), (".local/bin", "../bin")])
def test_two_names_for_one_folder_need_no_links(mac, link, target):
    (mac.home / ".local").mkdir()
    (mac.home / ("bin" if link != "bin" else ".local/bin")).mkdir()
    (mac.home / link).symlink_to(target)
    mac.older_install()
    ok(mac.install())
    assert mac.commands("bin") == NEW
    assert plistlib.loads((mac.home / HTTP_AGENT).read_bytes())["ProgramArguments"][0] == f"{mac.home}/.local/bin/photoctl"
    ok(mac.uninstall())
    assert mac.commands("bin") == {}


def install_with_a_locked(mac: Mac, folder: str) -> subprocess.CompletedProcess:
    (mac.home / folder).mkdir(parents=True, exist_ok=True)
    (mac.home / folder).chmod(0o555)
    try:
        return mac.install()
    finally:
        (mac.home / folder).chmod(0o755)


@pytest.mark.parametrize("folder", [".local", ".local/bin"])
def test_the_commands_stay_in_bin_while_local_bin_cannot_be_written(mac, folder):
    mac.older_install()
    output = ok(install_with_a_locked(mac, folder))
    assert f"PhotoCTL's commands stay in {mac.home}/bin, because {mac.home}/.local/bin can't be written." in output
    assert mac.commands("bin") == NEW
    assert plistlib.loads((mac.home / HTTP_AGENT).read_bytes()) == mac.service(mac.home / "bin/photoctl")
    ok(mac.install())
    assert mac.commands(".local/bin") == NEW


def test_a_new_install_stops_when_local_bin_cannot_be_written(mac):
    (mac.home / ".local/bin").mkdir(parents=True)
    before = mac.tree()
    result = install_with_a_locked(mac, ".local/bin")
    assert result.returncode == 1 and "Nothing was changed: PhotoCTL's commands go in" in result.stderr
    assert mac.tree() == before


@pytest.mark.parametrize("still_works", [True, False])
def test_an_old_folder_that_cannot_be_written_keeps_a_command_that_works(mac, still_works):
    """The old launcher works as it is unless it starts another Python."""
    mac.older_install()
    old = mac.home / "bin/photoctl"
    if not still_works:
        old.write_text(old.read_text().replace(PYTHON, "/another/python3"))
    before = mac.tree()
    result = install_with_a_locked(mac, "bin")
    if still_works:
        assert "They still work." in ok(result)
        assert mac.run(old) == "new"
        assert mac.commands(".local/bin") == NEW
        assert (mac.home / SUPPORT / MARKER).read_text() == IDENTITY + "\n"
    else:
        assert result.returncode == 1 and "would stop working" in result.stderr
        assert mac.tree() == before | {name: ("folder",) for name in (".local", ".local/bin")}


@pytest.mark.parametrize("variable, value, folder", [
    ("PHOTOCTL_BIN_DIR", "tools", "tools"), ("PHOTOCTL_BIN_DIR", "bin", "bin"), ("PREFIX", "", "bin"), ("PREFIX", "root", "root/bin"),
])
def test_a_location_somebody_names_means_what_it_did(mac, variable, value, folder):
    ok(mac.install(**{variable: str(mac.home / value)}))
    assert mac.commands(folder) == NEW
    assert not (mac.home / ".local").exists()
    # A later upgrade names nothing, and stays there.
    path = f"{mac.home}/{folder}" if value == "root" else ""
    ok(mac.install(path=path))
    assert mac.commands(folder) == NEW
    assert not (mac.home / ".local").exists()
    if value == "root":
        assert (mac.home / "root/Applications" / APP).exists() and not (mac.home / "Applications").exists()
    ok(mac.uninstall(path=path))
    assert mac.commands(folder) == {}
    assert not list(mac.home.rglob(APP)) and not list(mac.home.rglob("PhotoCTL"))


@pytest.mark.parametrize("named", [False, True])
def test_an_install_with_its_own_prefix_and_app_folder_keeps_one_host_app(mac, named):
    prefix, app = mac.home / "root", mac.home / "Shared/Apps" / APP
    ok(mac.install(PREFIX=str(prefix), PHOTOCTL_APP_DIR=str(app.parent)))
    again = {"path": f"{prefix}/bin", **({"PREFIX": str(prefix)} if named else {})}
    ok(mac.install(**again))
    assert list(mac.home.rglob(APP)) == [app]
    agent = plistlib.loads((prefix / HOST_AGENT).read_bytes())
    assert agent["ProgramArguments"][0] == f"{app}/Contents/MacOS/PhotoCTL Capability Host"
    ok(mac.uninstall(**again))
    assert not list(mac.home.rglob(APP)) and mac.commands("root/bin") == {}


def test_the_command_uses_the_support_folder_it_was_installed_with(mac):
    mac.installer()
    for name in ("__init__.py", "paths.py"):
        (mac.source / "photoctl" / name).write_text((mac.repo / "photoctl" / name).read_text())
    (mac.source / "photoctl/cli.py").write_text(
        "from photoctl import paths\ndef main():\n    print(paths.support_dir())\n    return 0\n")

    def used(command: Path, **more: str) -> str:
        return ok(subprocess.run([str(command)], env=mac.env(**more), capture_output=True, text=True, timeout=30)).strip()

    ok(mac.install(PREFIX=str(mac.home / "root")))
    custom = mac.home / "root/bin/photoctl"
    assert used(custom) == str(mac.home / "root" / SUPPORT)
    assert used(custom, PHOTOCTL_SUPPORT_DIR="/named by hand") == "/named by hand"
    # An ordinary install's command names no folder, so it follows HOME.
    ok(mac.install())
    ordinary = mac.home / ".local/bin/photoctl"
    assert used(ordinary) == str(mac.home / SUPPORT)
    assert "PHOTOCTL_SUPPORT_DIR" not in ordinary.read_text()


@pytest.mark.parametrize("found_by", ["PATH", "a link in ~/bin"])
def test_an_upgrade_stays_in_a_custom_folder_from_an_older_version(mac, found_by):
    mac.older_install("my tools", "Shared/Apps")
    if found_by != "PATH":
        (mac.home / "bin").mkdir()
        (mac.home / "bin/photoctl").symlink_to(mac.home / "my tools/photoctl")
    ok(mac.install(path=f"{mac.home}/my tools" if found_by == "PATH" else ""))
    assert mac.commands("my tools") == NEW
    assert not (mac.home / ".local").exists() and not (mac.home / "Applications").exists()
    assert (mac.home / "Shared/Apps" / APP / "Contents/MacOS").exists()
    assert (mac.home / SUPPORT / MARKER).read_text() == IDENTITY + "\n"


def test_only_the_app_folder_named_still_moves_the_commands(mac):
    mac.older_install()
    ok(mac.install(PHOTOCTL_APP_DIR=str(mac.home / "Shared")))
    assert mac.commands(".local/bin") == NEW
    assert f"--sign {IDENTITY}" in mac.log.read_text()


@pytest.mark.parametrize("failure", ["host", "ctrl-c", "TERM", "service"])
def test_an_upgrade_that_stops_half_way_puts_the_old_layout_back(mac, failure):
    mac.older_install()
    (mac.home / ".local/bin").mkdir(parents=True)
    before = mac.tree()
    if failure == "service":  # Neither the new host nor the old one starts.
        executable(mac.fakebin / "launchctl", f'#!/bin/sh\necho "launchctl $*" >> "{mac.log}"\n'
                   '[ "$1" != print ] && [ "$1" != bootstrap ]\n')
    command = mac.installer({"host": "host", "service": None}.get(failure, "hangup"))
    if failure == "ctrl-c":
        assert in_terminal(command, mac.env(), "WAITING", "\x03")[0] == 130
    else:
        process = subprocess.Popen(command, env=mac.env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, start_new_session=True)
        if failure == "TERM":
            assert any("WAITING" in line for line in process.stdout)
            os.killpg(process.pid, signal.SIGTERM)
        process.communicate(timeout=60)
        assert process.returncode == (143 if failure == "TERM" else 1), failure
    assert mac.tree() == before
    assert mac.run(mac.home / "bin/photoctl") == "old"
    assert mac.log.read_text().count("launchctl bootstrap") == 2  # The new host, then the old one again.


def test_an_older_version_can_come_back_and_be_upgraded_again(mac):
    """Going back writes real commands and a newer marker into ~/bin again."""
    mac.older_install()
    older = {name: (mac.home / "bin" / name).read_bytes() for name in ("photoctl", MARKER)}
    ok(mac.install())
    for name in ("photoctl", "pctl", "photos"):
        (mac.home / "bin" / name).unlink()
    executable(mac.home / "bin/photoctl", older["photoctl"].decode())
    (mac.home / "bin/pctl").symlink_to("photoctl")
    (mac.home / "bin" / MARKER).write_bytes(older[MARKER])
    (mac.home / SUPPORT / MARKER).write_text("The identity from before\n")
    os.utime(mac.home / SUPPORT / MARKER, (0, 0))
    ok(mac.install())
    main = f"{mac.home}/.local/bin/photoctl"
    assert mac.commands("bin") == {"pctl": main, "photoctl": main}
    assert (mac.home / SUPPORT / MARKER).read_text() == IDENTITY + "\n"


def test_uninstall_after_an_upgrade_leaves_only_what_is_not_ours(mac):
    mac.older_install()
    executable(mac.home / "bin/mail", OTHER_TOOL)
    line = '# Added by PhotoCTL (install.sh --add-to-path)\nexport PATH="$PATH:$HOME/{}"\n'
    (mac.home / ".zprofile").write_text(line.format("bin") + line.format(".local/bin"))
    ok(mac.install())
    preview = ok(mac.uninstall("--dry-run"))
    for name in (".local/bin/photoctl", "bin/photoctl", "bin/pctl", f"{SUPPORT}/{MARKER}"):
        assert f"would remove {mac.home}/{name}\n" in preview
    ok(mac.uninstall("--keep-config"))
    assert mac.commands("bin") == {"mail": "another tool"}
    assert mac.commands(".local/bin") == {}
    # MailCTL still needs the first line.
    assert (mac.home / ".zprofile").read_text() == line.format("bin")
    assert sorted(path.name for path in (mac.home / SUPPORT).iterdir()) == ["id-index.json"]
    assert (mac.home / ".config/photoctl/config.json").exists()


@pytest.mark.parametrize("folder", ["bin", ".local/bin"])
def test_uninstall_changes_nothing_while_a_commands_folder_cannot_be_written(mac, folder):
    mac.older_install()
    ok(mac.install())
    before, calls = mac.tree(), mac.log.read_text()
    (mac.home / folder).chmod(0o555)
    try:
        result = mac.uninstall()
        assert result.returncode == 1 and f"Nothing was removed: you can't write to {mac.home / folder}." in result.stderr
        assert mac.tree() == before and mac.log.read_text() == calls
    finally:
        (mac.home / folder).chmod(0o755)
    ok(mac.uninstall())
    assert mac.commands("bin") == mac.commands(".local/bin") == {} and not list(mac.home.rglob(APP))


def test_uninstall_removes_an_install_from_before_the_move(mac):
    mac.older_install()
    ok(mac.uninstall())
    assert mac.commands("bin") == {}
    assert [path.name for path in (mac.home / SUPPORT).iterdir()] == ["id-index.json"]


def test_setup_adds_local_bin_only_when_the_command_does_not_work_yet(mac):
    command = [*mac.installer(), "--bootstrap"]
    question = "Terminal's PATH? [Y/n] "
    status, output = in_terminal(command, mac.env(), question, "\n")
    assert status == 0 and output.endswith("Open a new Terminal window, then type: photoctl recent\n")
    assert 'export PATH="$PATH:$HOME/.local/bin"\n' in (mac.home / ".zprofile").read_text()
    assert new_terminal_window(mac.home, "photoctl") == "new\n"


@pytest.mark.parametrize("known_by", ["PATH", "profile"])
def test_setup_does_not_ask_when_the_old_folder_already_works(mac, known_by):
    mac.older_install()
    profile = 'export PATH="$PATH:$HOME/bin"\n'
    (mac.home / ".zprofile").write_text(profile)
    env = mac.env(f"{mac.home}/bin" if known_by == "PATH" else "")
    status, output = in_terminal([*mac.installer(), "--bootstrap"], env, "[Y/n] ", "")
    assert status == 0 and "[Y/n]" not in output
    assert (mac.home / ".zprofile").read_text() == profile
    assert new_terminal_window(mac.home, "photoctl") == "new\n"


def test_both_scripts_look_for_the_install_the_same_way(repo_root):
    first, second = ((repo_root / name).read_text().split("# >>> Where")[1].split("# <<< Where")[0]
                     for name in ("install.sh", "uninstall.sh"))
    assert first == second


def test_the_command_knows_its_own_folder(monkeypatch, tmp_path, isolated_support_dir):
    monkeypatch.delenv("PHOTOCTL_BIN_DIR")
    monkeypatch.delenv("PREFIX")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert paths.cli_path() == tmp_path / ".local/bin/photoctl"
    executable(tmp_path / "bin/photoctl", "")  # An upgrade that could not move it.
    assert paths.cli_path() == tmp_path / "bin/photoctl"
    (isolated_support_dir / "commands-folder").write_text("/opt/my tools\n")
    assert paths.cli_path() == Path("/opt/my tools/photoctl")


def test_an_ai_app_that_names_the_old_path_stays_connected(monkeypatch, tmp_path):
    """An upgrade never edits an app's settings, so both paths are one connection."""
    from photoctl.mcp import installers

    monkeypatch.setenv("HOME", str(tmp_path))
    config = tmp_path / ".cursor/mcp.json"
    config.parent.mkdir()
    for folder in ("bin", ".local/bin"):
        config.write_text(json.dumps({"mcpServers": {"photoctl": {"command": f"{tmp_path}/{folder}/photoctl", "args": ["mcp", "serve"]}}}))
        assert "grok-build" in installers.configured_ids()
        assert installers.uninstall_client("grok-build", dry_run=False)["ok"]
        assert "grok-build" not in installers.configured_ids()
