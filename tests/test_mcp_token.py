"""`photoctl mcp token --rotate` has to shut the old token out at once.

The Tailscale endpoint is a LaunchAgent that reads its token when it
starts. Rotating only rewrote the file, so the running endpoint kept
accepting the old token, and refusing the new one, until the next login.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from photoctl.cli import main
from photoctl.mcp import http_transport
from photoctl.mcp import credentials, tailscale


@pytest.fixture
def endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv("PHOTOCTL_CONFIG_DIR", str(tmp_path / "config"))
    state = {"loaded": True, "restart_works": True, "restarts": 0}

    def fake_status():
        return {"loaded": state["loaded"], "running": state["loaded"]}

    def fake_restart():
        state["restarts"] += 1
        return state["restart_works"]

    monkeypatch.setattr(http_transport, "http_agent_status", fake_status)
    monkeypatch.setattr(http_transport, "restart_http_agent", fake_restart)
    return state


def _token(capsys, *argv):
    code = main(["mcp", "token", *argv, "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_rotating_restarts_a_running_endpoint(endpoint, capsys):
    _token(capsys)
    before = http_transport.ensure_http_config()["token"]
    code, after = _token(capsys, "--rotate")
    assert code == 0
    assert http_transport.ensure_http_config()["token"] != before
    assert "token" not in after
    assert after["storage"] == "keychain"
    assert after["endpointRestarted"] is True
    assert after["ok"] is True
    assert endpoint["restarts"] == 1


def test_a_failed_restart_says_the_old_token_still_works(endpoint, capsys):
    endpoint["restart_works"] = False
    code, payload = _token(capsys, "--rotate")
    assert code == 1
    assert payload["ok"] is False
    assert payload["endpointRestarted"] is False
    assert "still accepts the old token" in payload["error"]


def test_a_failed_restart_is_on_stderr_in_text_mode(endpoint, capsys):
    endpoint["restart_works"] = False
    assert main(["mcp", "token", "--rotate"]) == 1
    captured = capsys.readouterr()
    assert captured.out.strip() == ""
    assert "still accepts the old token" in captured.err


def test_rotating_with_no_endpoint_running_restarts_nothing(endpoint, capsys):
    endpoint["loaded"] = False
    code, payload = _token(capsys, "--rotate")
    assert code == 0
    assert payload["ok"] is True
    assert payload["endpointRestarted"] is False
    assert endpoint["restarts"] == 0


def test_inspecting_the_token_restarts_nothing(endpoint, capsys):
    # `mcp token` no longer creates an endpoint, so there has to be one to inspect.
    http_transport.ensure_http_config()
    code, payload = _token(capsys)
    assert payload["configured"] is True
    assert code == 0
    assert "endpointRestarted" not in payload
    assert endpoint["restarts"] == 0


def test_old_file_is_migrated_only_after_keychain_accepts_it(tmp_path, monkeypatch):
    path = tmp_path / "mcp-http.json"
    original = json.dumps({"token": "legacy-private-token", "port": 7364})
    path.write_text(original)
    real_write = credentials.write

    def locked(*args):
        raise credentials.CredentialError("Keychain locked")

    monkeypatch.setattr(credentials, "write", locked)
    with pytest.raises(credentials.CredentialError):
        http_transport.ensure_http_config(path=path)
    assert path.read_text() == original
    monkeypatch.setattr(credentials, "write", real_write)
    migrated = http_transport.ensure_http_config(path=path)
    assert migrated["token"] == "legacy-private-token"
    assert credentials.read(path) == migrated["token"]
    assert "legacy-private-token" not in path.read_text()
    assert json.loads(path.read_text())["tokenStorage"] == "keychain"
    assert path.stat().st_mode & 0o777 == 0o600


def test_missing_keychain_item_does_not_silently_rotate(tmp_path):
    path = tmp_path / "mcp-http.json"
    path.write_text(json.dumps({"tokenStorage": "keychain", "port": 7364}))
    with pytest.raises(credentials.CredentialError, match="missing from Keychain"):
        http_transport.ensure_http_config(path=path)


def test_config_and_commands_never_include_the_token(endpoint, capsys, monkeypatch):
    config = http_transport.ensure_http_config()
    token = config["token"]
    config["tailscale"] = {"hostname": "mac.tailnet.ts.net"}
    http_transport.save_http_config(config)
    for argv in (["mcp", "token"], ["mcp", "token", "--json"],
                 ["mcp", "config", "--format", "tailscale"],
                 ["mcp", "config", "--format", "tailscale", "--json"]):
        assert main(argv) == 0
        output = capsys.readouterr()
        assert token not in output.out + output.err
    assert token not in json.dumps(tailscale.remote_snippets(config))
    seen = []

    def copy(argv, **kwargs):
        seen.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", copy)
    assert main(["mcp", "token", "--copy", "--json"]) == 0
    assert token not in capsys.readouterr().out
    assert seen[0][0][:3] == ["/usr/bin/osascript", "-l", "JavaScript"]
    assert token not in seen[0][0]
    assert seen[0][1]["input"] == token
    # Out of clipboard history.
    assert "org.nspasteboard.ConcealedType" in seen[0][0][-1]


def test_public_funnel_is_rejected_before_install(monkeypatch):
    monkeypatch.setattr(tailscale, "_run", lambda *a, **k: subprocess.CompletedProcess(
        [], 0, json.dumps({"AllowFunnel": {"mac.ts.net:443": True}})))
    with pytest.raises(tailscale.TailnetError, match="publicly"):
        tailscale.require_private_serve()


def test_status_reports_funnel_turned_on_after_setup(monkeypatch):
    serve = {"AllowFunnel": {"mac.ts.net:443": True},
             "Web": {"mac.ts.net:443": {"Handlers": {"/photoctl": {"Proxy": "http://127.0.0.1:7364"}}}}}
    monkeypatch.setattr(tailscale, "tailscale_status", lambda: {"installed": True, "ready": True, "dnsName": "mac.ts.net", "https": True})
    monkeypatch.setattr(tailscale, "load_http_config", lambda: {"port": 7364, "tailscale": {"hostname": "mac.ts.net"}})
    monkeypatch.setattr(tailscale, "http_agent_status", lambda: {"running": True})
    monkeypatch.setattr(tailscale, "http_health", lambda config: {"ok": True})
    monkeypatch.setattr(tailscale, "_run", lambda *a, **k: subprocess.CompletedProcess([], 0, json.dumps(serve)))
    view = tailscale.overview()
    assert view["active"] is False
    assert "publicly" in tailscale.state_text(view)


@pytest.mark.parametrize("port", [0, -1, 65536, True])
def test_invalid_ports_never_create_credentials(port, isolated_keychain):
    with pytest.raises(credentials.CredentialError):
        http_transport.ensure_http_config(port=port)
    assert not isolated_keychain


def test_parallel_setup_uses_one_credential(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    path = tmp_path / "mcp-http.json"
    with ThreadPoolExecutor(max_workers=8) as pool:
        tokens = list(pool.map(lambda _: http_transport.ensure_http_config(path=path)["token"], range(24)))
    assert len(set(tokens)) == 1
    assert credentials.read(path) == tokens[0]


def test_the_endpoint_service_reads_the_settings_folder_it_was_set_up_with(endpoint, tmp_path):
    """launchd starts it without the user's environment. It read the default
    folder, made its own token, and refused the one the user had copied."""

    from pathlib import Path

    environment = http_transport.http_agent_plist(Path("/x/photoctl"))["EnvironmentVariables"]
    assert environment["PHOTOCTL_CONFIG_DIR"] == str(tmp_path / "config")


def test_health_rejects_an_unrelated_service(monkeypatch):
    import io

    monkeypatch.setattr(http_transport.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b'{"ok":true}'))
    assert http_transport.http_health({})["ok"] is False


def test_failed_route_removal_is_not_success(monkeypatch):
    monkeypatch.setattr(tailscale, "_run", lambda *a, **k: subprocess.CompletedProcess([], 1))
    with pytest.raises(tailscale.TailnetError, match="Could not remove"):
        tailscale.withdraw_path(path="/photoctl")


@pytest.mark.parametrize("answers_first", [False, True])
def test_no_answer_from_tailscale_is_not_a_disconnect(endpoint, monkeypatch, capsys, answers_first):
    """With Tailscale quit, `uninstall` said "disconnected" and forgot the
    route. The same when it stops answering right after the withdrawal."""

    config = http_transport.ensure_http_config(port=7364)
    config["tailscale"] = {"hostname": "mac.tailnet.ts.net", "path": "/photoctl"}
    http_transport.save_http_config({key: value for key, value in config.items() if key != "token"})
    mounted = {"Web": {"mac:443": {"Handlers": {"/photoctl": {"Proxy": "http://127.0.0.1:7364"}}}}}
    replies = [json.dumps(mounted)] if answers_first else []

    def run(arguments, *, timeout):
        if "off" in arguments:
            return subprocess.CompletedProcess(arguments, 0, "", "")
        return subprocess.CompletedProcess(arguments, 0, replies.pop(), "") if replies else None

    monkeypatch.setattr(tailscale, "tailscale_path", lambda: "/usr/local/bin/tailscale")
    monkeypatch.setattr(tailscale, "_run", run)
    monkeypatch.setattr(tailscale, "remove_http_agent", lambda: pytest.fail("the service was stopped"))
    assert main(["mcp", "uninstall", "tailscale"]) == 1
    output = capsys.readouterr().out
    assert "disconnected" not in output
    assert "photoctl mcp uninstall tailscale" in output
    if not answers_first:  # With the app deleted, "Open Tailscale" is a dead end.
        assert f"delete {http_transport.http_config_path()}" in output
    assert http_transport.load_http_config()["tailscale"]["hostname"] == "mac.tailnet.ts.net"


def test_checking_the_token_never_creates_one(endpoint, capsys, isolated_keychain):
    """`mcp token` is a check. It used to write a config and a Keychain item."""

    code, payload = _token(capsys)
    assert code == 0
    assert payload["configured"] is False
    assert "photoctl mcp install tailscale" in payload["note"]
    assert http_transport.load_http_config() is None
    assert not isolated_keychain

    assert main(["mcp", "token", "--copy", "--json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)
    assert error["code"] == "credential_error"
    assert "photoctl mcp install tailscale" in error["message"]
    assert not isolated_keychain


def test_an_unreadable_endpoint_config_is_an_error_object_on_stderr(endpoint, capsys):
    path = http_transport.http_config_path()
    path.write_text("{ not json")
    assert main(["mcp", "token", "--json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["code"] == "credential_error"


def test_remote_config_without_an_endpoint_is_an_error_object(endpoint, capsys):
    """It used to print one plain line on stderr, even with `--json`."""

    assert main(["mcp", "config", "--format", "tailscale", "--json", "--no-color"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)
    assert error["code"] == "credential_error"
    assert "photoctl mcp install tailscale" in error["message"]


def _fake_tailnet(monkeypatch, mounted):
    """Tailscale, its Serve mount, and the endpoint service, all in memory."""

    served = []

    def run(arguments, *, timeout):
        if arguments[:2] == ["serve", "--bg"]:
            served.append(arguments[-1])
            mounted[0] = arguments[-1]
        return subprocess.CompletedProcess(arguments, 0, "{}", "")

    monkeypatch.setattr(tailscale, "tailscale_status", lambda: {
        "installed": True, "ready": True, "dnsName": "mac.tailnet.ts.net", "https": True, "ips": []})
    monkeypatch.setattr(tailscale, "tailscale_path", lambda: "/usr/local/bin/tailscale")
    monkeypatch.setattr(tailscale, "require_private_serve", lambda: None)
    monkeypatch.setattr(tailscale, "mount_target", lambda path: mounted[0])
    monkeypatch.setattr(tailscale, "_run", run)
    monkeypatch.setattr(tailscale, "install_http_agent", lambda launcher: {"ok": True})
    monkeypatch.setattr(tailscale, "http_health", lambda config: {"ok": True})
    return served


def test_a_new_port_moves_photoctls_own_mount(endpoint, monkeypatch, tmp_path):
    """The service moved to the new port, then the mount refused to follow."""

    config = http_transport.ensure_http_config(port=7364)
    config["tailscale"] = {"hostname": "mac.tailnet.ts.net", "path": "/photoctl"}
    http_transport.save_http_config(config)
    mounted = ["http://127.0.0.1:7364"]
    served = _fake_tailnet(monkeypatch, mounted)

    result = tailscale.install(tmp_path / "photoctl", port=7400)

    assert result["ok"] is True, result.get("error")
    assert served == ["http://127.0.0.1:7400"]

    mounted[0] = "http://127.0.0.1:9999"
    refused = tailscale.install(tmp_path / "photoctl", port=7401)
    assert refused["ok"] is False
    assert "already serves http://127.0.0.1:9999" in refused["error"]


def test_a_failed_port_change_keeps_the_old_port_and_can_be_retried(endpoint, monkeypatch, tmp_path):
    """The new port was saved first, so a retry took PhotoCTL's own old mount
    for someone else's, and `uninstall` left it behind."""

    config = http_transport.ensure_http_config(port=7364)
    config["tailscale"] = {"hostname": "mac.tailnet.ts.net", "path": "/photoctl"}
    http_transport.save_http_config({key: value for key, value in config.items() if key != "token"})
    mounted = ["http://127.0.0.1:7364"]
    _fake_tailnet(monkeypatch, mounted)
    answering = tailscale._run
    monkeypatch.setattr(tailscale, "_run", lambda arguments, *, timeout: None)

    assert tailscale.install(tmp_path / "photoctl", port=7400)["ok"] is False
    assert http_transport.load_http_config()["port"] == 7364

    monkeypatch.setattr(tailscale, "_run", answering)
    assert tailscale.install(tmp_path / "photoctl", port=7400)["ok"] is True
    assert mounted == ["http://127.0.0.1:7400"]


def test_a_mount_with_a_trailing_slash_is_still_photoctls(endpoint, monkeypatch):
    config = http_transport.ensure_http_config(port=7364)
    config["tailscale"] = {"hostname": "mac.tailnet.ts.net", "path": "/photoctl"}
    http_transport.save_http_config(config)
    monkeypatch.setattr(tailscale, "tailscale_path", lambda: "/usr/local/bin/tailscale")
    monkeypatch.setattr(tailscale, "_serve_status", lambda: {
        "Web": {"mac:443": {"Handlers": {"/photoctl": {"Proxy": "http://127.0.0.1:7364/"}}}}})
    withdrawn = []
    monkeypatch.setattr(tailscale, "withdraw_path", lambda *, path: withdrawn.append(path))
    monkeypatch.setattr(tailscale, "remove_http_agent", lambda: {"removed": False})

    assert tailscale.remove()["changed"] is True
    assert withdrawn == ["/photoctl"]
    assert "//health" not in tailscale.remote_snippets({"port": 7364})["curl"]


def test_a_folder_this_account_cannot_open_is_skipped(tmp_path, monkeypatch):
    """`mcp status` crashed on a Mac whose /usr/local/bin only root can open."""

    closed = tmp_path / "closed"
    closed.mkdir()
    working = tmp_path / "tailscale"
    working.touch()
    monkeypatch.delenv("PHOTOCTL_TAILSCALE_PATH", raising=False)
    monkeypatch.setattr(tailscale.shutil, "which", lambda name: None)
    monkeypatch.setattr(tailscale, "TAILSCALE_PATHS", (closed / "tailscale", working))
    closed.chmod(0)
    try:
        assert tailscale.tailscale_path() == working
    finally:
        closed.chmod(0o700)
