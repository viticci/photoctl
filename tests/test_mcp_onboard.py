from __future__ import annotations

from photoctl import PROTOCOL_VERSION
import json

from photoctl.cli import main
from photoctl.mcp import tailscale
from photoctl.mcp.installers import PRIMARY_CLIENTS


def test_onboard_json_is_plan_only(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("PHOTOCTL_SUPPORT_DIR", str(tmp_path / "support"))
    monkeypatch.setenv("PHOTOCTL_APP_DIR", str(tmp_path / "Applications"))
    monkeypatch.setenv("PHOTOCTL_CONFIG_DIR", str(tmp_path / "config"))
    host_bin = tmp_path / "Applications" / "PhotoCTL Capability Host.app" / "Contents" / "MacOS" / "PhotoCTL Capability Host"
    host_bin.parent.mkdir(parents=True)
    host_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    host_bin.chmod(0o755)

    monkeypatch.setattr(
        "photoctl.onboard.host_status",
        lambda: {
            "available": True,
            "ready": True,
            "fullReady": True,
            "protocolVersion": PROTOCOL_VERSION,
            "permissions": {"photos": "authorized"},
            "library": {"authorization": "authorized", "limited": False},
        },
    )
    monkeypatch.setattr(
        "photoctl.onboard.doctor_build",
        lambda for_agent=True: {"ok": True, "access": {"effective": {"ready": True, "route": "capabilityHost"}}},
    )
    monkeypatch.setattr("photoctl.onboard.detected_ids", lambda: ["claude-code", "grok-build"], raising=False)
    monkeypatch.setattr("photoctl.mcp.installers.detected_ids", lambda: ["claude-code", "grok-build"])
    monkeypatch.setattr("photoctl.mcp.installers.configured_ids", lambda: ["grok-build"])
    monkeypatch.setattr(
        "photoctl.mcp.tailscale.overview",
        lambda: {
            "installed": True,
            "ready": True,
            "https": True,
            "configured": False,
            "url": None,
        },
    )

    def fail_install(*_args, **_kwargs):
        raise AssertionError("onboard --json must not install")

    monkeypatch.setattr("photoctl.mcp.installers.install_client", fail_install)
    assert main(["onboard", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mcp"]["status"] == "plan"
    assert payload["mcp"]["detected"] == ["claude-code", "grok-build"]
    assert {item["id"]: item["already"] for item in payload["mcp"]["clients"]} == {"claude-code": False, "grok-build": True}
    assert payload["tailscale"]["status"] == "plan"
    assert payload["tailscale"]["configured"] is False


def test_onboard_no_mcp_skips_apps_and_tailscale(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("PHOTOCTL_SUPPORT_DIR", str(tmp_path / "support"))
    monkeypatch.setenv("PHOTOCTL_APP_DIR", str(tmp_path / "Applications"))
    host_bin = tmp_path / "Applications" / "PhotoCTL Capability Host.app" / "Contents" / "MacOS" / "PhotoCTL Capability Host"
    host_bin.parent.mkdir(parents=True)
    host_bin.write_text("x", encoding="utf-8")
    host_bin.chmod(0o755)
    monkeypatch.setattr(
        "photoctl.onboard.host_status",
        lambda: {
            "available": True,
            "ready": True,
            "fullReady": True,
            "protocolVersion": PROTOCOL_VERSION,
            "permissions": {"photos": "authorized"},
            "library": {"authorization": "authorized", "limited": False},
        },
    )
    monkeypatch.setattr("photoctl.onboard.doctor_build", lambda for_agent=True: {"ok": True})
    monkeypatch.setattr("photoctl.onboard.run_doctor", lambda json_mode, for_agent: 0)
    assert main(["onboard", "--json", "--no-mcp"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mcp"]["status"] == "skipped"
    assert payload["tailscale"]["status"] == "skipped"


def test_onboard_waits_for_starting_host_before_requesting_photos(monkeypatch, capsys, tmp_path):
    from photoctl import onboard

    binary = tmp_path / "host"
    binary.touch()
    monkeypatch.setattr(onboard, "host_executable_path", lambda: binary)
    states = iter([
        {"available": False, "launchAgent": {"loaded": True}, "permissions": None},
        {"available": True, "permissions": {"photos": "notDetermined"}},
    ])
    monkeypatch.setattr(onboard, "host_status", lambda **kwargs: next(states))
    monkeypatch.setattr(onboard.time, "sleep", lambda _: None)
    requests = []

    def grant(kind):
        requests.append(kind)
        return {"photos": "authorized"}

    monkeypatch.setattr(onboard, "request_permission", grant)
    monkeypatch.setattr(onboard, "doctor_build", lambda **kwargs: {"ok": True})
    assert main(["onboard", "--yes", "--json", "--no-mcp"]) == 0
    assert requests == ["photos"]
    assert json.loads(capsys.readouterr().out)["photos"] == "authorized"


def test_onboard_unavailable_host_stops_before_permission_request(monkeypatch, capsys, tmp_path):
    from photoctl import onboard

    binary = tmp_path / "host"
    binary.touch()
    monkeypatch.setattr(onboard, "host_executable_path", lambda: binary)
    monkeypatch.setattr(onboard, "host_status", lambda: {
        "available": False, "launchAgent": {"loaded": False}, "error": "host stopped"})
    monkeypatch.setattr(onboard, "doctor_build", lambda **kwargs: {"ok": False})

    def forbidden(*args, **kwargs):
        raise AssertionError("Setup must stop when the host cannot answer")

    monkeypatch.setattr(onboard, "request_permission", forbidden)
    monkeypatch.setattr(onboard, "_connect_apps", forbidden)
    assert main(["onboard", "--yes", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "host stopped"


def test_onboard_denied_photos_stops_before_ai_connections(monkeypatch, capsys, tmp_path):
    from photoctl import onboard

    binary = tmp_path / "host"
    binary.touch()
    monkeypatch.setattr(onboard, "host_executable_path", lambda: binary)
    monkeypatch.setattr(onboard, "host_status", lambda: {
        "available": True, "permissions": {"photos": "denied"}})
    monkeypatch.setattr(onboard, "doctor_build", lambda **kwargs: {"ok": False})

    def forbidden(*args, **kwargs):
        raise AssertionError("Finish Photos access before connecting AI apps")

    monkeypatch.setattr(onboard, "_connect_apps", forbidden)
    assert main(["onboard", "--yes", "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["mcp"]["status"] == "skipped"
    assert payload["tailscale"]["status"] == "skipped"


def test_setup_prints_commands_that_work_when_photoctl_is_not_in_path(monkeypatch, capsys, tmp_path):
    from photoctl import onboard

    binary = tmp_path / "host"
    binary.touch()
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("PHOTOCTL_BIN_DIR", str(tmp_path / "my bin"))
    monkeypatch.setattr(onboard, "host_executable_path", lambda: binary)
    monkeypatch.setattr(onboard, "host_status", lambda: {"available": True, "permissions": {"photos": "authorized"}})
    monkeypatch.setattr(onboard, "doctor_build", lambda **kwargs: {"ok": True})
    monkeypatch.setattr("photoctl.mcp.installers.detected_ids", lambda: ["codex"])
    monkeypatch.setattr("photoctl.mcp.installers.configured_ids", lambda: [])
    assert main(["onboard", "--no-tailscale"]) == 0
    output = capsys.readouterr().out
    assert f"Later: '{tmp_path}/my bin/photoctl' mcp install --client codex\n" in output
    assert output.endswith("PhotoCTL is ready.\n")


def test_mcp_install_accepts_positional_tailscale(monkeypatch, capsys):
    monkeypatch.setattr(
        "photoctl.mcp.installers.install_client",
        lambda client, dry_run=False, port=None: {"client": client, "ok": True, "port": port},
    )
    assert main(["mcp", "install", "tailscale", "--json", "--port", "7364"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["clients"][0]["client"] == "tailscale"


def test_tailscale_state_text():
    assert tailscale.state_text({"installed": False}) == "Tailscale not installed"
    assert "not connected" in tailscale.state_text({"installed": True, "ready": False, "configured": False})
    assert "serving at" in tailscale.state_text(
        {"installed": True, "configured": True, "active": True, "url": "https://mac.ts.net/photoctl"}
    )
    broken = tailscale.state_text(
        {
            "installed": True,
            "configured": True,
            "active": False,
            "agentRunning": False,
            "served": False,
            "healthy": False,
        }
    )
    assert "not serving" in broken
    assert "photoctl mcp install --client tailscale" in broken


def test_doctor_warns_when_tailscale_configured_but_down(monkeypatch):
    from photoctl import doctor

    monkeypatch.setattr(
        doctor,
        "host_status",
        lambda: {
            "installed": True,
            "available": True,
            "ready": True,
            "fullReady": True,
            "protocolVersion": PROTOCOL_VERSION,
            "error": None,
            "app": {"path": "/tmp/PhotoCTL Capability Host.app", "bundleIdentifier": "net.macstories.photoctl.capability-host"},
            "socket": {"exists": True, "secure": True, "path": "/tmp/sock", "error": None},
            "launchAgent": {"installed": True, "loaded": True, "state": "running", "pid": 1},
            "permissions": {"photos": "authorized"},
            "library": {"authorization": "authorized", "limited": False, "accessLevel": "readWrite"},
        },
    )
    monkeypatch.setattr(
        doctor,
        "_mcp_status",
        lambda: {
            "clients": [{"id": item, "detected": True, "configured": True} for item in PRIMARY_CLIENTS],
            "tailscale": {
                "installed": True,
                "configured": True,
                "active": False,
                "agentRunning": False,
                "served": False,
                "healthy": False,
                "url": "https://mac.ts.net/photoctl",
            },
        },
    )
    payload = doctor.build(for_agent=True)
    check = next(item for item in payload["checks"] if item["name"] == "mcp_tailscale")
    assert check["status"] == "warn"
    assert "Reinstall" not in (check.get("fix") or "")
    assert "Capability Host" in (check.get("fix") or "")
    assert payload["mcp"]["tailscale"]["configured"] is True


def test_json_plan_does_not_request_photos(monkeypatch, capsys, tmp_path):
    from photoctl import onboard

    binary = tmp_path / "host"
    binary.touch()
    monkeypatch.setattr(onboard, "host_executable_path", lambda: binary)
    monkeypatch.setattr(onboard, "host_status", lambda: {
        "available": True, "permissions": {"photos": "notDetermined"}})
    monkeypatch.setattr(onboard, "doctor_build", lambda **kwargs: {"ok": False})

    def forbidden(*args):
        raise AssertionError("A JSON plan must not open the Photos permission prompt")

    monkeypatch.setattr(onboard, "request_permission", forbidden)
    assert main(["onboard", "--json", "--no-mcp"]) == 1
    assert json.loads(capsys.readouterr().out)["photos"] == "notDetermined"
