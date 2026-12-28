"""Exercise the real install and uninstall scripts with isolated service doubles."""

import os
from pathlib import Path
import pty
import select
import shutil
import signal
import subprocess
import sys
import time

import pytest


def executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


def launcher(body: str) -> str:
    """A stand-in for `photoctl` that the installer still knows as its own."""
    return f"#!/bin/sh\n{body}\n# from photoctl.cli import main; raise SystemExit(main())\n"


#: What the doubled health step does: pass, fail, or lose its Terminal window.
HOST_STEPS = {None: "pass", "endpoint": "pass", "host": "raise RuntimeError(chr(72))",
              "hangup": "import time; print('WAITING', flush=True); time.sleep(20)"}
HOST_STEPS["ctrl-c"] = HOST_STEPS["hangup"]


def staged_checkout(repo_root: Path, tmp_path: Path, failure: str | None = None) -> Path:
    """A checkout whose build and health steps are doubles; install.sh is the real one."""
    source = tmp_path / "source"
    source.mkdir()
    # Never register a fixture app with macOS; all launchctl calls below go to
    # the test double. The rest is the shipped install script, including rollback.
    script = (repo_root / "install.sh").read_text().replace(
        'LSREGISTER="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"',
        'LSREGISTER="/usr/bin/true"',
    # The icon compiler can be silent for half a minute on a busy Mac, longer than
    # in_terminal waits. CI's own install step runs the real one.
    ).replace("xcrun actool", "/usr/bin/true actool")
    (source / "install.sh").write_text(script)
    for name in ("native/Package.swift", "native/Sources/PhotoCTLCapabilityHost/Info.plist",
                 "native/Sources/PhotoCTLCapabilityHost/Host.entitlements",
                 "launchagent/net.macstories.photoctl.capability-host.plist"):
        destination = source / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(repo_root / name, destination)
    shutil.copytree(repo_root / "assets/PhotoCTL.icon", source / "assets/PhotoCTL.icon")
    product = source / "host"
    executable(product, "#!/bin/sh\nexit 0\n")
    executable(source / "scripts/build_capability_host.sh", f'#!/bin/sh\nprintf "%s\\n" "{product}"\n')
    client = source / "photoctl"
    client.mkdir()
    (client / "__init__.py").write_text('GENERATION = "new"\n')
    (client / "install_health.py").write_text(
        f'def wait_for_host():\n    {HOST_STEPS[failure]}\n'
        f'def reload_endpoint():\n    {"raise RuntimeError(chr(69))" if failure == "endpoint" else "pass"}\n'
    )
    return source


def run_in_a_window_that_closes(command: list[str], prefix: Path) -> None:
    """Run the installer in a real terminal and close it during the host wait.

    Another process owns the terminal, as `login` does in Terminal. macOS cuts
    the installer off from it when that process exits, which a pipe never shows.
    """
    owner = "import subprocess, sys; subprocess.run(sys.argv[1:])"
    pid, window = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, "-c", owner, *command])
    output = b""
    while b"WAITING" not in output:
        chunk = os.read(window, 4096)
        assert chunk, output.decode()
        output += chunk
    os.close(window)
    os.waitpid(pid, 0)
    # Removing the stage folders is the installer's last step.
    deadline = time.monotonic() + 10
    while list(prefix.rglob(".photoctl-*stage.*")) and time.monotonic() < deadline:
        time.sleep(0.05)


def in_terminal(command: list[str], env: dict[str, str], prompt: str, keys: str) -> tuple[int, str]:
    """Run a command in a real terminal and press keys at a prompt, so Ctrl-C
    reaches every process in the window. Returns the exit status and output."""
    pid, window = pty.fork()
    if pid == 0:
        # A test run in the background ignores Ctrl-C, and would pass that on.
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        os.execve(command[0], command, env)
    output = b""
    while select.select([window], [], [], 30)[0]:
        try:
            chunk = os.read(window, 4096)
        except OSError:
            break
        if not chunk:
            break
        output += chunk
        if keys and prompt.encode() in output:
            os.write(window, keys.encode())
            keys = ""
    os.close(window)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), output.decode().replace("\r\n", "\n")


@pytest.mark.parametrize("failure", ["host", "hangup", "ctrl-c", "endpoint", None])
def test_upgrade_commits_only_after_host_health_and_preserves_user_state(
    repo_root, tmp_path, monkeypatch, failure,
):
    source = staged_checkout(repo_root, tmp_path, failure)
    client = source / "photoctl"
    assert client.is_dir()
    prefix = tmp_path / "prefix"
    binary = prefix / "bin/photoctl"
    executable(binary, launcher("echo old"))
    old_app = prefix / "Applications/PhotoCTL Capability Host.app"
    old_app.mkdir(parents=True)
    (old_app / "old-generation").write_text("old")
    support = Path(os.environ["PHOTOCTL_SUPPORT_DIR"])
    old_client = support / "python/photoctl"
    old_client.mkdir(parents=True)
    (old_client / "__init__.py").write_text('GENERATION = "old"\n')
    index = support / "id-index.json"
    index.write_text('{"preserve":"numeric IDs"}')
    config = Path(os.environ["PHOTOCTL_CONFIG_DIR"])
    config.mkdir(parents=True)
    prefs = config / "config.json"
    prefs.write_text('{"preserve":"preferences"}')
    agent = prefix / "Library/LaunchAgents/net.macstories.photoctl.capability-host.plist"
    agent.parent.mkdir(parents=True)
    agent.write_text("old agent")
    fakebin = tmp_path / "fakebin"
    log = tmp_path / "launchctl.log"
    executable(fakebin / "codesign", "#!/bin/sh\nexit 0\n")
    # `print` fails once a job is gone, which is what the installer waits for.
    # A shell can pass on a second HUP, which lands during the rollback.
    second = f'[ "$1" = bootout ] && grep -q bootstrap "{log}" && kill -HUP $PPID\n' if failure == "hangup" else ""
    executable(fakebin / "launchctl", f'#!/bin/sh\n{second}printf "%s\\n" "$*" >> "{log}"\n[ "$1" != print ]\n')
    monkeypatch.setenv("PATH", str(fakebin) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("PHOTOCTL_CODESIGN_IDENTITY", "-")
    monkeypatch.setenv("PHOTOCTL_PYTHON", sys.executable)
    monkeypatch.delenv("PHOTOCTL_SKIP_LAUNCHSERVICES", raising=False)
    command = ["/bin/bash", str(source / "install.sh"), "--from-source"]
    if failure == "hangup":
        run_in_a_window_that_closes(command, prefix)
    elif failure == "ctrl-c":
        assert in_terminal(command, dict(os.environ), "WAITING", "\x03")[0] == 130
    else:
        result = subprocess.run(command, capture_output=True, text=True, timeout=30)
        assert (result.returncode != 0) == bool(failure), result.stdout + result.stderr
        assert "Traceback" not in result.stderr
    assert index.read_text() == '{"preserve":"numeric IDs"}'
    assert prefs.read_text() == '{"preserve":"preferences"}'
    # Closing the window left the new version, a stopped host, and backups that
    # blocked every later install.
    if failure in ("host", "hangup", "ctrl-c"):
        assert binary.read_text() == launcher("echo old")
        assert (old_app / "old-generation").read_text() == "old"
        assert (old_client / "__init__.py").read_text() == 'GENERATION = "old"\n'
        assert agent.read_text() == "old agent"
        assert log.read_text().count("bootstrap ") == 2  # New attempt, then restored host.
        if failure == "host":
            assert "PhotoCTL was not installed. H\nThe previous version is back.\n" in result.stderr
    else:
        assert (old_client / "__init__.py").read_text() == 'GENERATION = "new"\n'
        # The launcher never writes bytecode, so the installer has to.
        assert list((old_client / "__pycache__").glob("__init__.*.pyc"))
        assert not (old_app / "old-generation").exists()
        assert log.read_text().count("bootstrap ") == 1
        if failure:
            assert "PhotoCTL is installed, but its remote endpoint did not reload" in result.stderr
    assert not list(tmp_path.rglob("*.photoctl-transaction-backup"))


def test_a_closed_window_keeps_the_disk_image_until_the_installer_is_done(repo_root, tmp_path):
    """The download was cleaned up while the installer still ran from the
    image. It could not be ejected, so it stayed mounted."""
    log = tmp_path / "order.log"
    installer = tmp_path / "image/PhotoCTL Capability Host.app/Contents/Resources/Distribution/install.sh"
    executable(installer, f'kill -HUP $PPID\nsleep 1\necho "installer done" >> "{log}"\nexit 129\n')
    fakebin = tmp_path / "fakebin"
    for tool in ("curl", "codesign", "spctl"):
        executable(fakebin / tool, "#!/bin/sh\nexit 0\n")
    executable(fakebin / "hdiutil", f'#!/bin/sh\n[ "$1" = attach ] && exec cp -R "{tmp_path}/image/" "$6"\necho "$1" >> "{log}"\n')
    script = (repo_root / "scripts/download_release.sh").read_text()
    for tool in ("/usr/bin/curl", "/usr/bin/codesign", "/usr/sbin/spctl", "/usr/bin/hdiutil"):
        script = script.replace(tool, f'"{fakebin}/{Path(tool).name}"')
    result = subprocess.run(["/bin/bash", "-c", script], capture_output=True, text=True, timeout=30,
                            env=os.environ | {"TMPDIR": str(tmp_path)})
    assert log.read_text().splitlines() == ["installer done", "detach"], result.stderr
    assert result.returncode != 0


@pytest.mark.parametrize("arguments", [[], ["--from-source"]])
def test_a_folder_at_the_launcher_path_is_refused_and_kept(repo_root, tmp_path, monkeypatch, arguments):
    """A checkout cloned into ~/bin sits where the launcher goes. Installing
    deleted it. With no option, the refusal has to come before the download."""
    source = staged_checkout(repo_root, tmp_path)
    work = tmp_path / "prefix/bin/photoctl/notes.txt"
    work.parent.mkdir(parents=True)
    work.write_text("uncommitted work")
    fakebin = tmp_path / "fakebin"
    executable(fakebin / "codesign", "#!/bin/sh\nexit 0\n")
    executable(fakebin / "launchctl", '#!/bin/sh\n[ "$1" != print ]\n')
    monkeypatch.setenv("PATH", str(fakebin) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("PHOTOCTL_CODESIGN_IDENTITY", "-")
    monkeypatch.setenv("PHOTOCTL_PYTHON", sys.executable)
    result = subprocess.run(["bash", str(source / "install.sh"), *arguments],
                            capture_output=True, text=True, timeout=30)
    assert work.exists(), "the installer deleted the folder"
    assert result.returncode != 0
    assert "is a folder" in result.stderr


def fake_signing_tools(tmp_path: Path, monkeypatch) -> Path:
    """Stand-in signing tools for a source install. Returns the log of codesign calls."""

    fakebin = tmp_path / "fakebin"
    signed = tmp_path / "codesign.log"
    executable(fakebin / "codesign", f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{signed}"\n')
    executable(fakebin / "launchctl", '#!/bin/sh\n[ "$1" != print ]\n')
    # A keychain with no identities at all.
    executable(fakebin / "security", '#!/bin/sh\necho "     0 valid identities found"\n')
    monkeypatch.setenv("PATH", str(fakebin) + os.pathsep + os.environ["PATH"])
    monkeypatch.delenv("PHOTOCTL_CODESIGN_IDENTITY", raising=False)
    monkeypatch.setenv("PHOTOCTL_PYTHON", sys.executable)
    return signed


def test_a_signing_marker_this_mac_cannot_use_is_ignored(repo_root, tmp_path, monkeypatch):
    """A release install records the publisher's Developer ID in the marker.

    A contributor's next `--from-source` build read it back and failed in
    codesign, after compiling the whole host. Nobody else holds that key.
    """
    source = staged_checkout(repo_root, tmp_path)
    prefix = tmp_path / "prefix"
    marker = prefix / "bin/.photoctl-capability-host-signing-identity"
    marker.parent.mkdir(parents=True)
    marker.write_text("Developer ID Application: Someone Else (ABCDE12345)\n")
    signed = fake_signing_tools(tmp_path, monkeypatch)
    monkeypatch.delenv("PHOTOCTL_SKIP_LAUNCHSERVICES", raising=False)
    result = subprocess.run(["bash", str(source / "install.sh"), "--from-source"],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Someone Else" not in signed.read_text()
    assert "--sign -" in signed.read_text()


def test_a_source_build_is_signed_with_the_hardened_runtime(repo_root, tmp_path, monkeypatch):
    """Without it, DYLD_INSERT_LIBRARIES loads any code into the host, and
    that code runs with the host's Photos grant, writes included."""
    source = staged_checkout(repo_root, tmp_path)
    signed = fake_signing_tools(tmp_path, monkeypatch)
    result = subprocess.run(["bash", str(source / "install.sh"), "--from-source"],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    sign = next(line for line in signed.read_text().splitlines() if line.startswith("--force"))
    assert "--options runtime" in sign
    assert "Host.entitlements" in sign


def uninstall(repo_root: Path, tmp_path: Path, *arguments: str, **environment: str) -> subprocess.CompletedProcess:
    """Run the real uninstall.sh against a throwaway home and prefix."""
    fakebin = tmp_path / "fakebin"
    for tool in ("launchctl", "security"):
        executable(fakebin / tool, "#!/bin/sh\nexit 0\n")
    env = {
        "PATH": str(fakebin) + os.pathsep + os.environ["PATH"],
        "HOME": str(tmp_path / "home"),
        "PREFIX": str(tmp_path / "prefix"),
        **environment,
    }
    return subprocess.run(["/bin/bash", str(repo_root / "uninstall.sh"), *arguments],
                          capture_output=True, text=True, env=env, timeout=30)


def test_uninstall_turns_editing_off(repo_root, tmp_path):
    """A reinstall found the switch still there, and started with editing on."""
    switch = tmp_path / "prefix/Library/Application Support/PhotoCTL/editing-enabled"
    switch.parent.mkdir(parents=True)
    switch.touch()
    result = uninstall(repo_root, tmp_path)
    assert result.returncode == 0, result.stderr
    assert not switch.exists()


def test_an_isolated_uninstall_leaves_the_real_config_directory_alone(repo_root, tmp_path):
    """The config directory follows $HOME, not PREFIX.

    `PREFIX=/tmp/x PHOTOCTL_SKIP_LAUNCHSERVICES=1 ./uninstall.sh` is the
    documented way to try an uninstall. It deleted the real preferences.
    """
    real = tmp_path / "home/.config/photoctl/config.json"
    real.parent.mkdir(parents=True)
    real.write_text("{}")
    (tmp_path / "prefix/bin").mkdir(parents=True)
    result = uninstall(repo_root, tmp_path, PHOTOCTL_SKIP_LAUNCHSERVICES="1")
    assert result.returncode == 0, result.stderr
    assert real.exists()

    chosen = tmp_path / "elsewhere/photoctl"
    chosen.mkdir(parents=True)
    result = uninstall(repo_root, tmp_path, PHOTOCTL_SKIP_LAUNCHSERVICES="1", PHOTOCTL_CONFIG_DIR=str(chosen))
    assert result.returncode == 0, result.stderr
    assert not chosen.exists()


def test_uninstall_shows_why_remote_access_could_not_be_removed(repo_root, tmp_path):
    client = tmp_path / "prefix/bin/photoctl"
    executable(client, launcher('[ "$1" = --version ] && exit 0\necho "tailscale: the serve mount is locked"\nexit 1'))
    result = uninstall(repo_root, tmp_path)
    assert result.returncode == 1
    assert "the serve mount is locked" in result.stderr
    assert "Nothing was uninstalled" in result.stderr
    assert client.exists()


def test_uninstall_keeps_a_folder_at_the_launcher_path(repo_root, tmp_path):
    """The installer refuses a checkout cloned into ~/bin. Running the
    uninstaller from that checkout then deleted it."""
    work = tmp_path / "prefix/bin/photoctl/notes.txt"
    work.parent.mkdir(parents=True)
    work.write_text("uncommitted work")
    result = uninstall(repo_root, tmp_path)
    assert result.returncode == 0, result.stderr
    assert work.exists(), "the uninstaller deleted the folder"
    assert result.stderr == ""  # It tried to run the folder, then said photoctl was broken.


@pytest.mark.parametrize("name", ["install.sh", "uninstall.sh"])
def test_a_release_with_an_old_install_script_is_not_notarized(repo_root, tmp_path, name):
    """The 1.0.0 fixes to these scripts reach a download only in a new build."""
    packaged = tmp_path / "build/PhotoCTL Capability Host.app/Contents/Resources/Distribution"
    packaged.mkdir(parents=True)
    for script in ("install.sh", "uninstall.sh"):
        shutil.copy2(repo_root / script, packaged / script)
    with (packaged / name).open("a") as handle:
        handle.write("# an older copy\n")
    result = subprocess.run(["bash", str(repo_root / "scripts/notarize_distribution.sh"), str(tmp_path / "build"), "--asc"],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 1
    assert f"{name} in this build is not the one in the repository" in result.stderr


def test_uninstall_finishes_when_the_command_itself_cannot_run(repo_root, tmp_path):
    """A launcher whose Python is gone can never withdraw the mount, so
    refusing to go on left no way to uninstall."""
    client = tmp_path / "prefix/bin/photoctl"
    executable(client, launcher('exec /nonexistent/python3 "$@"'))
    result = uninstall(repo_root, tmp_path)
    assert result.returncode == 0, result.stderr
    assert "tailscale serve --https=443 --set-path=/photoctl off" in result.stderr
    assert not client.exists()
    executable(client, launcher('exec /nonexistent/python3 "$@"'))
    settings = tmp_path / "home/.config/photoctl/mcp-http.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text('{"tailscale": {"httpsPort": 8443}}')
    assert "--https=8443 " in uninstall(repo_root, tmp_path).stderr


ZSH_LINE = 'export PATH="$PATH:$HOME/bin"'
MARKER = "# Added by PhotoCTL (install.sh --add-to-path)"


def guided_install(source: Path, home: Path, tmp_path: Path, *options: str, answer: str = "",
                   shell: str = "/bin/zsh", **environment: str) -> str:
    """Install into home/bin from a real terminal, answer the PATH question, and return the output."""
    fakebin = tmp_path / "fakebin"
    executable(fakebin / "codesign", "#!/bin/sh\nexit 0\n")
    env = {"HOME": str(home), "SHELL": shell, "PATH": f"{fakebin}:/usr/bin:/bin:/usr/sbin:/sbin",
           "PREFIX": str(tmp_path / "prefix"), "PHOTOCTL_BIN_DIR": str(home / "bin"),
           "PHOTOCTL_SKIP_LAUNCHSERVICES": "1", "PHOTOCTL_CODESIGN_IDENTITY": "-",
           "PHOTOCTL_PYTHON": sys.executable, **environment}
    status, output = in_terminal(["/bin/bash", str(source / "install.sh"), "--from-source", *options], env,
                                 "Terminal's PATH? [Y/n] ", answer)
    assert status == 0, output
    return output


def new_terminal_window(home: Path, command: str, shell: str = "/bin/zsh") -> str:
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
    return subprocess.run([shell, "-l", "-c", command], capture_output=True, text=True, env=env, timeout=30).stdout


def test_guided_setup_adds_the_command_to_terminal(repo_root, tmp_path):
    """A new Mac's Terminal doesn't search ~/bin, so setup ended with
    "Try: photoctl recent" and that said "command not found"."""
    source, home = staged_checkout(repo_root, tmp_path), tmp_path / "home"
    executable(home / "bin/mail", "#!/bin/sh\n")  # MailCTL's, in the same folder.
    # Oh My Zsh ships the first line commented out; the last line has no newline.
    before = '# export PATH=$HOME/bin:$HOME/.local/bin:$PATH\nexport PATH="$PATH" # add $HOME/bin later'
    (home / ".zprofile").write_text(before)

    output = guided_install(source, home, tmp_path, "--bootstrap", answer="\n")
    assert output.endswith("Open a new Terminal window, then type: photoctl recent\n")
    assert (home / ".zprofile").read_text() == f"{before}\n{MARKER}\n{ZSH_LINE}\n"
    assert new_terminal_window(home, "whence -p photoctl mail") == f"{home}/bin/photoctl\n/usr/bin/mail\n"

    again = guided_install(source, home, tmp_path, "--bootstrap", "--add-to-path")
    assert "Add photoctl to Terminal's PATH?" not in again
    assert (home / ".zprofile").read_text().count(ZSH_LINE) == 1


@pytest.mark.parametrize("line", ["export PATH=~/bin:$PATH", "path+=(${HOME}/bin)", 'export PATH="$HOME/bin:$PATH"'])
def test_a_line_that_already_adds_the_folder_counts(repo_root, tmp_path, line):
    source, home = staged_checkout(repo_root, tmp_path), tmp_path / "home"
    home.mkdir()
    (home / ".zprofile").write_text(line + "\n")
    output = guided_install(source, home, tmp_path, "--bootstrap")
    assert output.endswith("Open a new Terminal window, then type: photoctl recent\n")
    assert (home / ".zprofile").read_text() == line + "\n"


@pytest.mark.parametrize("on_ctrl_c, status, command", [
    ("print()", 0, "recent"),  # A question: setup takes it as "no".
    ("signal.signal(signal.SIGINT, signal.SIG_DFL); os.kill(os.getpid(), signal.SIGINT)", 130, "onboard"),  # Elsewhere: setup stops.
])
def test_ctrl_c_during_setup_still_ends_with_a_command_to_type(repo_root, tmp_path, on_ctrl_c, status, command):
    """The installer got the same Ctrl-C as setup, and exited without saying
    how to use what it had just installed."""
    source, home = staged_checkout(repo_root, tmp_path), tmp_path / "home"
    home.mkdir()
    (source / "photoctl/cli.py").write_text(
        "import os, signal\ndef main():\n    try: input('Connect? [Y/n] ')\n"
        f"    except KeyboardInterrupt: {on_ctrl_c}\n    return 0\n")
    fakebin = tmp_path / "fakebin"
    executable(fakebin / "codesign", "#!/bin/sh\nexit 0\n")
    executable(fakebin / "launchctl", '#!/bin/sh\n[ "$1" != print ]\n')
    env = {"HOME": str(home), "SHELL": "/bin/zsh", "PATH": f"{fakebin}:/usr/bin:/bin:/usr/sbin:/sbin",
           "PREFIX": str(tmp_path / "prefix"), "PHOTOCTL_CODESIGN_IDENTITY": "-", "PHOTOCTL_PYTHON": sys.executable}
    got, output = in_terminal(["/bin/bash", str(source / "install.sh"), "--from-source", "--bootstrap", "--add-to-path"],
                              env, "Connect? [Y/n] ", "\x03")
    assert got == status
    assert output.endswith(f"Open a new Terminal window, then type: photoctl {command}\n")
    assert "Traceback" not in output


@pytest.mark.parametrize("options, answer", [(["--bootstrap"], "n\n"), (["--bootstrap"], "\x03"), ([], "")])
def test_the_profile_is_left_alone_without_a_yes(repo_root, tmp_path, options, answer):
    source, home = staged_checkout(repo_root, tmp_path), tmp_path / "home"
    home.mkdir()
    output = guided_install(source, home, tmp_path, *options, answer=answer)
    assert not (home / ".zprofile").exists()
    assert f"  {ZSH_LINE}\n" in output
    if options:
        assert f"\n  {home}/bin/photoctl recent\n" in output


def test_bash_keeps_reading_an_existing_profile(repo_root, tmp_path):
    """Bash reads only its first profile, so a new .bash_profile would switch off .profile."""
    source, home = staged_checkout(repo_root, tmp_path), tmp_path / "home"
    home.mkdir()
    (home / ".profile").write_text("export MINE=kept\n")
    guided_install(source, home, tmp_path, "--add-to-path", shell="/bin/bash")
    assert not (home / ".bash_profile").exists()
    assert new_terminal_window(home, "echo $MINE; type -p photoctl", "/bin/bash") == f"kept\n{home}/bin/photoctl\n"


def test_fish_gets_its_own_file_and_uninstall_keeps_lines_added_to_it(repo_root, tmp_path):
    source, home = staged_checkout(repo_root, tmp_path), tmp_path / "home"
    home.mkdir()
    settings = {"XDG_CONFIG_HOME": str(home / "settings")}
    guided_install(source, home, tmp_path, "--add-to-path", shell="/opt/homebrew/bin/fish", **settings)
    config = home / "settings/fish/conf.d/photoctl.fish"
    # Without --path, fish puts ~/bin first, and MailCTL's `mail` replaces the Mac's.
    assert config.read_text() == f'{MARKER}\nfish_add_path --path --append "$HOME/bin"\n'

    config.write_text(config.read_text() + "set -gx EDITOR nano\n")
    options = {"PHOTOCTL_BIN_DIR": str(home / "bin"), "PHOTOCTL_SKIP_LAUNCHSERVICES": "1", **settings}
    assert uninstall(repo_root, tmp_path, **options).returncode == 0
    assert config.read_text() == "set -gx EDITOR nano\n"


@pytest.mark.parametrize("linked", [False, True])
def test_uninstall_keeps_the_path_line_while_another_tool_needs_it(repo_root, tmp_path, linked):
    """`linked`: ~/bin is itself a link, as in a dotfiles folder. It read as empty."""
    home = tmp_path / "home"
    if linked:
        (tmp_path / "dotfiles/bin").mkdir(parents=True)
        home.mkdir()
        (home / "bin").symlink_to(tmp_path / "dotfiles/bin")
    executable(home / "bin/photoctl", launcher(":"))
    executable(home / "bin/remctl", "#!/bin/sh\n")
    profile = home / ".zprofile"
    lines = f"export EDITOR=nano\n{MARKER}\n{ZSH_LINE}\nexport PAGER=less\n"
    profile.write_text(lines)
    options = {"PHOTOCTL_BIN_DIR": str(home / "bin"), "PHOTOCTL_SKIP_LAUNCHSERVICES": "1"}

    assert uninstall(repo_root, tmp_path, **options).returncode == 0
    assert not (home / "bin/photoctl").exists()
    assert profile.read_text() == lines

    (home / "bin/remctl").unlink()
    executable(home / "bin/photoctl", launcher(":"))
    preview = uninstall(repo_root, tmp_path, "--dry-run", **options)
    assert "would remove PhotoCTL's PATH line" in preview.stdout
    assert profile.read_text() == lines
    # The shell reads this folder now; the line is where the install put it.
    assert uninstall(repo_root, tmp_path, ZDOTDIR=str(home / "zsh"), **options).returncode == 0
    assert profile.read_text() == "export EDITOR=nano\nexport PAGER=less\n"
