"""Writing and reading MCP client configs without losing anyone else's servers.

Claude Desktop, Grok Build and Antigravity keep every MCP server in one JSON file.
PhotoCTL adds its own entry to that file, so a mistake here costs the user every
other server they had configured.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tomllib
from pathlib import Path

import pytest

from photoctl import preferences
from photoctl.mcp import installers


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("HOME", str(path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    return path


def _grok_build_config(home):
    config = home / ".cursor" / "mcp.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    return config


def test_a_config_that_does_not_parse_is_left_alone(home):
    # One trailing comma made the whole file read as empty, and the merge
    # wrote back a file holding PhotoCTL and nothing else.
    config = _grok_build_config(home)
    original = '{\n  "mcpServers": {\n    "notesctl": {"command": "/x/notesctl"},\n  }\n}\n'
    config.write_text(original, encoding="utf-8")

    result = installers.install_client("grok-build")

    assert result["ok"] is False
    assert "not valid JSON" in result["error"]
    assert "note" not in result
    assert config.read_text(encoding="utf-8") == original
    assert "grok-build" not in preferences.mcp_installed_clients()


@pytest.mark.parametrize("text", ["[]", '"x"', '{"mcpServers": []}'])
def test_a_config_of_the_wrong_shape_is_left_alone(home, text):
    config = _grok_build_config(home)
    config.write_text(text, encoding="utf-8")

    result = installers.install_client("grok-build")

    assert result["ok"] is False
    assert config.read_text(encoding="utf-8") == text


def test_a_merge_keeps_every_other_server_and_the_file_mode(home):
    config = _grok_build_config(home)
    config.write_text(
        json.dumps({"mcpServers": {"notesctl": {"command": "/x"}}, "other": {"café": 1}}),
        encoding="utf-8",
    )
    os.chmod(config, 0o640)

    result = installers.install_client("grok-build")

    assert result["ok"] is True
    data = json.loads(config.read_text(encoding="utf-8"))
    assert data["mcpServers"]["notesctl"] == {"command": "/x"}
    assert "photoctl" in data["mcpServers"]
    assert data["other"] == {"café": 1}
    assert stat.S_IMODE(config.stat().st_mode) == 0o640
    # The write went through a temporary file that is gone again.
    assert [path.name for path in config.parent.iterdir()] == ["mcp.json"]


def test_uninstall_leaves_an_unreadable_config_and_the_record_alone(home):
    config = _grok_build_config(home)
    config.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    assert installers.install_client("grok-build")["ok"] is True
    broken = config.read_text(encoding="utf-8").replace("}", "},", 1)
    config.write_text(broken, encoding="utf-8")

    result = installers.uninstall_client("grok-build")

    assert result["ok"] is False
    assert config.read_text(encoding="utf-8") == broken
    assert "grok-build" in preferences.mcp_installed_clients()


def test_status_reads_each_clients_own_config(home, monkeypatch):
    # Every detected app used to read as configured, whether or not
    # PhotoCTL had ever been added to it.
    monkeypatch.setattr(installers, "which", lambda name: f"/usr/local/bin/{name}")
    monkeypatch.setattr(installers.tailscale, "overview", lambda: {})
    (home / ".cursor").mkdir()
    (home / "Library" / "Application Support" / "Claude").mkdir(parents=True)

    clients = {client["id"]: client for client in installers.status()["clients"]}
    assert list(clients) == ["claude-code", "codex", "claude-desktop", "grok-build", "antigravity"]
    assert all(client["detected"] for client in clients.values())
    assert not any(client["configured"] for client in clients.values())

    # Each client's own tool writes its own file; `claude mcp add --scope
    # local` nests the server under a project.
    (home / ".claude.json").write_text(
        json.dumps({"projects": {"/tmp/p": {"mcpServers": {"photoctl": {"command": "x"}}}}}),
        encoding="utf-8",
    )
    (home / ".codex").mkdir()
    (home / ".codex" / "config.toml").write_text(
        '[mcp_servers.photoctl]\ncommand = "x"\n', encoding="utf-8"
    )
    (home / ".cursor" / "mcp.json").write_text(
        json.dumps({"mcpServers": {"photoctl": {"command": "x"}}}), encoding="utf-8"
    )

    clients = {client["id"]: client for client in installers.status()["clients"]}
    assert clients["claude-code"]["configured"] is True
    assert clients["codex"]["configured"] is True
    assert clients["grok-build"]["configured"] is True
    assert clients["claude-desktop"]["configured"] is False


def test_codex_is_found_in_the_folder_codex_home_names(home, monkeypatch):
    """`codex mcp add` writes there, so status said "not connected" and uninstall left the entry."""
    monkeypatch.setenv("CODEX_HOME", str(home / "work"))
    (home / "work").mkdir()
    (home / "work" / "config.toml").write_text("[mcp_servers.photoctl]\n", encoding="utf-8")
    assert "codex" in installers.configured_ids()


def test_a_commented_out_codex_table_is_not_a_configuration(home):
    (home / ".codex").mkdir()
    (home / ".codex" / "config.toml").write_text(
        '# [mcp_servers.photoctl]\n[mcp_servers.photoctl-old]\ncommand = "x"\n',
        encoding="utf-8",
    )
    assert "codex" not in installers.configured_ids()


@pytest.mark.parametrize("header", ['[mcp_servers."photoctl"]', "[mcp_servers.'photoctl']", "[ mcp_servers . photoctl ]"])
def test_every_valid_spelling_of_the_codex_table_is_a_connection(home, monkeypatch, header):
    """Codex reads these too, but uninstall said there was no connection to remove."""
    (home / ".codex").mkdir()
    (home / ".codex" / "config.toml").write_text(f'{header}\ncommand = "x"\n', encoding="utf-8")
    ran = []
    monkeypatch.setattr(installers, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(installers, "_run", lambda argv: ran.append(argv) or subprocess.CompletedProcess(argv, 0, "", ""))
    assert "codex" in installers.configured_ids()
    assert installers.uninstall_client("codex") == {"client": "codex", "ok": True}
    assert ran == [["/bin/codex", "mcp", "remove", "photoctl"]]


def test_a_codex_file_python_cannot_parse_still_shows_its_connection(home):
    """Codex may accept TOML newer than this Python does, so the table's own line still counts."""
    (home / ".codex").mkdir()
    config = home / ".codex" / "config.toml"
    config.write_text('broken = \n[mcp_servers.photoctl]\ncommand = "x"\n', encoding="utf-8")
    assert "codex" in installers.configured_ids()
    config.write_text('broken = \n# [mcp_servers.photoctl]\n', encoding="utf-8")
    assert "codex" not in installers.configured_ids()


@pytest.mark.parametrize("folder", ['Jean "JJ"', "back\\new", "📷", "Attività", "del\x7f"])
def test_the_toml_snippet_reads_back_as_the_same_command(monkeypatch, folder):
    launcher = Path("/Users/x") / folder / "photoctl"
    monkeypatch.setattr(installers.launcher_mod, "launcher_path", lambda: launcher)
    snippet = tomllib.loads(installers.config_snippet(fmt="toml")["text"])
    assert snippet == {"mcp_servers": {"photoctl": {"command": str(launcher), "args": ["mcp", "serve"]}}}


def _plugin_settings(home, *, enabled=True):
    settings = home / '.claude' / 'settings.json'
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({'enabledPlugins': {'photoctl@photoctl': enabled}}))


def test_plugin_connection_removes_only_the_duplicate_user_server(home, monkeypatch):
    _plugin_settings(home)
    config = home / '.claude.json'
    original = {'mcpServers': {'photoctl': {'command': '/x/photoctl'}, 'other': {}},
                'projects': {'/work': {'mcpServers': {'photoctl': {'command': '/project/photoctl'}}}}}
    config.write_text(json.dumps(original))
    calls = []
    monkeypatch.setattr(installers, 'which', lambda _: '/bin/claude')

    def run(argv):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, '', '')

    monkeypatch.setattr(installers, '_run', run)
    plan = installers.install_client('claude-code', dry_run=True)
    assert plan['wouldRemoveDuplicate'] and not calls
    result = installers.install_client('claude-code')
    assert result['ok'] and result['removedDuplicate']
    assert calls == [['/bin/claude', 'mcp', 'remove', '--scope', 'user', 'photoctl']]
    assert json.loads(config.read_text()) == original


def test_enabled_plugin_counts_as_configured_without_adding_a_server(home, monkeypatch):
    _plugin_settings(home)
    monkeypatch.setattr(installers, 'which', lambda _: '/bin/claude')
    monkeypatch.setattr(installers.tailscale, 'overview', lambda: {})
    monkeypatch.setattr(installers, '_run', lambda _: pytest.fail('No second server should be added'))
    result = installers.install_client('claude-code')
    assert result['ok'] and result['plugin'] == 'photoctl@photoctl'
    client = installers.status()['clients'][0]
    assert client['configured'] and client['plugin'] == 'photoctl@photoctl'
    assert not client['duplicate']
    assert 'claude plugin uninstall' in installers.uninstall_client('claude-code')['note']


def test_disabled_plugin_does_not_hide_a_missing_connection(home, monkeypatch):
    _plugin_settings(home, enabled=False)
    monkeypatch.setattr(installers, 'which', lambda _: '/bin/claude')
    calls = []
    monkeypatch.setattr(installers, '_run', lambda argv: (
        calls.append(argv) or subprocess.CompletedProcess(argv, 0, '', '')))
    assert 'claude-code' not in installers.configured_ids()
    assert installers.install_client('claude-code')['ok']
    assert calls[0][1:3] == ['mcp', 'add']


def test_failed_duplicate_removal_does_not_report_success(home, monkeypatch):
    _plugin_settings(home)
    (home / '.claude.json').write_text('{"mcpServers":{"photoctl":{}}}')
    monkeypatch.setattr(installers, 'which', lambda _: '/bin/claude')
    monkeypatch.setattr(installers, '_run', lambda argv: subprocess.CompletedProcess(argv, 1, '', 'failed'))
    result = installers.install_client('claude-code')
    assert not result['ok'] and not result['removedDuplicate']
    assert result['error'] == 'failed'


# --- the 1.0 release review -------------------------------------------------


def test_uninstall_leaves_an_app_photoctl_was_never_added_to(home, monkeypatch, capsys):
    """`claude mcp remove` fails when there is nothing to remove, and the
    failure printed as "claude-code: None", exit 1."""

    from photoctl.cli import main

    monkeypatch.setattr(installers, 'which', lambda name: f'/bin/{name}')
    monkeypatch.setattr(installers, '_run', lambda argv: pytest.fail('nothing to remove, so no CLI call'))
    result = installers.uninstall_client('claude-code')
    assert result['ok'] is True and result['changed'] is False

    (home / '.claude.json').write_text('{"mcpServers":{"photoctl":{}}}')
    monkeypatch.setattr(installers, '_run', lambda argv: subprocess.CompletedProcess(argv, 1, '', ' Permission denied \n'))
    assert main(['mcp', 'uninstall', 'claude-code']) == 1
    output = capsys.readouterr().out
    assert output.splitlines()[0] == 'claude-code: Permission denied'
    assert 'None' not in output


def test_with_no_app_detected_install_and_uninstall_change_nothing(home, monkeypatch, capsys):
    """Every supported app used to be configured, and called connected."""

    from photoctl.cli import main

    monkeypatch.setattr(installers, 'which', lambda name: None)
    monkeypatch.setattr(installers, '_run', lambda argv: pytest.fail('no app CLI should run'))
    assert main(['mcp', 'install']) == 0
    assert 'No supported AI app was found' in capsys.readouterr().out
    assert main(['mcp', 'uninstall', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['clients'] == []
    assert not (home / '.cursor').exists()
    assert not (home / '.gemini').exists()
    assert not (home / 'Library').exists()


@pytest.mark.parametrize('client, command', [('codex', 'codex mcp'), ('claude-code', 'claude mcp')])
def test_a_missing_app_command_is_a_failure_that_names_the_command(home, monkeypatch, capsys, client, command):
    """It said "connected", or "disconnected" with the entry still there, and
    "run the printed command" with no command printed."""

    from photoctl.cli import main

    monkeypatch.setattr(installers, 'which', lambda name: None)
    assert main(['mcp', 'install', client]) == 1
    output = capsys.readouterr().out
    assert ': connected' not in output and f'{command} add' in output
    assert main(['mcp', 'install', client, '--dry-run']) == 0

    (home / '.claude.json').write_text('{"mcpServers":{"photoctl":{}}}')
    (home / '.codex').mkdir()
    (home / '.codex/config.toml').write_text('[mcp_servers.photoctl]\n')
    capsys.readouterr()
    assert main(['mcp', 'uninstall', client]) == 1
    output = capsys.readouterr().out
    assert 'disconnected' not in output and f'{command} remove' in output
    assert main(['mcp', 'uninstall', client, '--dry-run']) == 0


def test_an_unknown_client_is_a_usage_error_before_anything_changes(home, monkeypatch, capsys):
    from photoctl.cli import main

    monkeypatch.setattr(installers, 'which', lambda name: None)
    assert main(['mcp', 'install', 'grok-build', 'bogusclient']) == 2
    captured = capsys.readouterr()
    assert captured.out == ''
    error = json.loads(captured.err)
    assert error['code'] == 'invalid_argument' and 'bogusclient' in error['message']
    assert not (home / '.cursor').exists()


def test_the_old_name_still_connects_grok_build(home, capsys):
    from photoctl.cli import main

    _grok_build_config(home)
    assert main(['mcp', 'install', 'cursor', 'grok-build', '--json']) == 0
    assert [item['client'] for item in json.loads(capsys.readouterr().out)['clients']] == ['grok-build']
    assert installers.configured_ids() == ['grok-build']
    assert main(['mcp', 'uninstall', '--client', 'cursor']) == 0
    assert installers.configured_ids() == []


def test_an_app_cli_that_hangs_is_a_failed_result(monkeypatch):
    def hang(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs.get('timeout'))

    monkeypatch.setattr(installers.subprocess, 'run', hang)
    result = installers._run(['/bin/claude', 'mcp', 'add'])
    assert result.returncode != 0
    assert 'did not answer' in result.stderr


def test_a_symlinked_config_stays_a_link(home, tmp_path):
    """A dotfiles repo's link was replaced by a plain file, and the repo
    copy never got the entry."""

    dotfiles = tmp_path / 'dotfiles' / 'mcp.json'
    dotfiles.parent.mkdir()
    dotfiles.write_text(json.dumps({'mcpServers': {'notesctl': {'command': '/x'}}}))
    link = _grok_build_config(home)
    link.symlink_to(dotfiles)

    assert installers.install_client('grok-build')['ok'] is True

    assert link.is_symlink()
    assert set(json.loads(dotfiles.read_text())['mcpServers']) == {'notesctl', 'photoctl'}


def test_an_empty_claude_config_dir_means_the_default(home, monkeypatch):
    _plugin_settings(home)
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', '')
    assert installers.claude_code_plugin() == 'photoctl@photoctl'


# --- Antigravity -----------------------------------------------------------------


def _antigravity_config(home, entry=None):
    config = home / ".gemini" / "config" / "mcp_config.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    if entry is not None:
        config.write_text(json.dumps({"mcpServers": {"other": {"command": "/x"}, "photoctl": entry}}), encoding="utf-8")
    return config


def test_antigravity_is_found_by_its_command_or_its_own_folders(home, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: None)
    # Gemini CLI keeps its settings in ~/.gemini too.
    (home / ".gemini").mkdir()
    assert installers.detected_ids() == []
    for folder in ("antigravity", "antigravity-cli"):
        (home / ".gemini" / folder).mkdir()
        assert installers.detected_ids() == ["antigravity"]
        (home / ".gemini" / folder).rmdir()
    monkeypatch.setattr(installers, "which", lambda name: "/x/agy" if name == "agy" else None)
    assert installers.detected_ids() == ["antigravity"]


def test_antigravity_connects_and_disconnects_through_its_shared_file(home, capsys):
    from photoctl.cli import main

    config = home / ".gemini" / "config" / "mcp_config.json"
    assert main(["mcp", "install", "antigravity", "--dry-run"]) == 0
    assert not config.exists()
    _antigravity_config(home).touch()  # Antigravity can leave the file empty.
    assert main(["mcp", "install", "antigravity"]) == 0
    entry = json.loads(config.read_text())["mcpServers"]["photoctl"]
    assert entry["args"] == ["mcp", "serve"] and os.path.isabs(entry["command"]) and set(entry) == {"command", "args"}
    assert installers.configured_ids() == ["antigravity"]
    assert installers.install_client("antigravity")["changed"] is False

    _antigravity_config(home, entry)
    assert main(["mcp", "uninstall", "antigravity"]) == 0
    assert json.loads(config.read_text())["mcpServers"] == {"other": {"command": "/x"}}
    assert installers.configured_ids() == [] and preferences.mcp_installed_clients() == []
    assert "Traceback" not in capsys.readouterr().err


def test_antigravity_keeps_the_switches_a_person_set_and_nothing_else(home):
    """Antigravity saves its switches inside the entry. Dropping them would
    turn tools the person had turned off back on; keeping a remote address or
    its token would leave an entry with two ways to start."""
    switches = {"disabled": False, "enabledTools": ["photoctl_search"], "disabledTools": ["photoctl_export"],
                "tools": {"photoctl_search": {"eager": True}}, "timeoutSeconds": 600}
    config = _antigravity_config(home, {"serverUrl": "https://mac.example.ts.net/photoctl", "command": "/old",
                                        "headers": {"Authorization": "Bearer x"}, "env": {"A": "1"}, **switches})
    assert installers.install_client("antigravity")["ok"] is True
    servers = json.loads(config.read_text())["mcpServers"]
    launcher = str(installers.launcher_mod.launcher_path())
    assert servers == {"other": {"command": "/x"}, "photoctl": {"command": launcher, "args": ["mcp", "serve"], **switches}}


@pytest.mark.parametrize("text", ["{ not json", "[]", '{"mcpServers": []}'])
def test_an_antigravity_file_photoctl_cannot_read_is_left_alone(home, text):
    config = _antigravity_config(home)
    config.write_text(text, encoding="utf-8")
    assert installers.install_client("antigravity")["ok"] is False
    assert config.read_text() == text and preferences.mcp_installed_clients() == []


def test_photoctl_turned_off_in_antigravity_stays_off_and_every_command_says_so(home, monkeypatch, capsys):
    """Status called it connected, although Antigravity offered none of the tools."""
    from photoctl.cli import main
    from photoctl.onboard import _connect_apps

    monkeypatch.setattr(installers, "which", lambda name: None)
    monkeypatch.setattr(installers.tailscale, "overview", lambda: {})
    (home / ".gemini" / "antigravity").mkdir(parents=True)
    config = _antigravity_config(home, {"command": "/old", "disabled": True})
    assert main(["mcp", "install", "antigravity"]) == 0
    assert "PhotoCTL is turned off in Antigravity" in capsys.readouterr().out
    assert json.loads(config.read_text())["mcpServers"]["photoctl"]["disabled"] is True
    for action in ("status", "doctor"):
        assert main(["mcp", action]) == 0
        assert "Antigravity:    connected, but turned off\n" in capsys.readouterr().out
    assert installers.status()["clients"][-1]["disabled"] is True
    _connect_apps(json_mode=False, yes=False)
    assert "Antigravity (already connected, but turned off)\n" in capsys.readouterr().out
