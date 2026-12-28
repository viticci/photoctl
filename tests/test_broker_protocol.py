"""The socket between the client and the signed host is the trust boundary.

These tests run against a real Unix socket with the installer's ownership
and permission bits, so framing, size limits, deadlines and the refusal
rules are exercised rather than mocked away.
"""

from __future__ import annotations

import json
import struct
import threading
import time

import pytest

from photoctl import PROTOCOL_VERSION
from photoctl.broker import (
    HostTimeout,
    HostUnavailable,
    HostUnhealthy,
    HostedBrokerError,
    _request,
    permission_status,
    ping,
    request_permission,
    request_preview,
    restart_host,
    run,
    run_hosted,
    status,
)
from photoctl.capability_policy import CapabilityPolicyError, validate_hosted_argv

from fakes import HANG_UP, FakeCapabilityHost, ok_run

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64


@pytest.fixture
def host(monkeypatch):
    """A running fake Capability Host the broker will talk to."""
    with FakeCapabilityHost() as fake:
        fake.install(monkeypatch)
        yield fake


# --- the four operations --------------------------------------------------


def test_ping_round_trips(host):
    assert ping(timeout=5)["status"] == "ok"
    assert host.requests[0] == {"protocolVersion": PROTOCOL_VERSION, "operation": "ping"}


def test_ping_rejects_a_host_on_another_protocol(monkeypatch):
    with FakeCapabilityHost(lambda _r: {"status": "ok", "protocolVersion": 99}) as fake:
        fake.install(monkeypatch)
        with pytest.raises(HostUnhealthy):
            ping(timeout=5)


def test_ping_rejects_a_host_that_does_not_say_ok(monkeypatch):
    with FakeCapabilityHost(
        lambda _r: {"status": "degraded", "protocolVersion": PROTOCOL_VERSION}
    ) as fake:
        fake.install(monkeypatch)
        with pytest.raises(HostUnhealthy):
            ping(timeout=5)


def test_status_reports_a_healthy_host(host):
    report = status(timeout=5)
    assert report["available"] is True
    assert report["ready"] is True
    assert report["permissions"] == {"photos": "authorized"}
    assert report["expectedProtocolVersion"] == PROTOCOL_VERSION


def test_status_never_raises_when_the_host_is_missing():
    report = status(timeout=1)
    assert report["available"] is False
    assert report["error"]


def test_status_flags_a_protocol_mismatch_without_raising(monkeypatch):
    with FakeCapabilityHost(lambda _r: {"status": "ok", "protocolVersion": 7}) as fake:
        fake.install(monkeypatch)
        report = status(timeout=5)
    assert report["error"] == "Capability Host protocol mismatch"
    assert report["protocolVersion"] == 7


def test_permission_status_returns_the_permissions_map(host):
    assert permission_status(timeout=5) == {"photos": "authorized"}


def test_permission_status_rejects_a_malformed_answer(monkeypatch):
    with FakeCapabilityHost(lambda _r: {"status": "ok", "permissions": "yes"}) as fake:
        fake.install(monkeypatch)
        with pytest.raises(HostUnhealthy):
            permission_status(timeout=5)


def test_request_permission_refuses_a_permission_it_does_not_know(host):
    assert request_permission("photos", timeout=5) == {"photos": "authorized"}
    with pytest.raises(CapabilityPolicyError):
        request_permission("contacts", timeout=5)


# --- framing --------------------------------------------------------------


def test_a_zero_length_reply_is_rejected(monkeypatch):
    with FakeCapabilityHost(lambda _r: struct.pack("!I", 0)) as fake:
        fake.install(monkeypatch)
        with pytest.raises(HostUnhealthy):
            ping(timeout=5)


def test_an_absurdly_long_reply_is_rejected_before_reading_it(monkeypatch):
    with FakeCapabilityHost(lambda _r: struct.pack("!I", 4_000_000_000)) as fake:
        fake.install(monkeypatch)
        with pytest.raises(HostUnhealthy):
            ping(timeout=5)


def test_a_truncated_body_is_not_treated_as_a_valid_answer(monkeypatch):
    with FakeCapabilityHost(lambda _r: struct.pack("!I", 4096) + b"{}") as fake:
        fake.install(monkeypatch)
        with pytest.raises((HostUnavailable, HostTimeout)):
            ping(timeout=2)


def test_a_non_json_body_is_rejected(monkeypatch):
    with FakeCapabilityHost(lambda _r: struct.pack("!I", 5) + b"notjs") as fake:
        fake.install(monkeypatch)
        with pytest.raises(HostUnhealthy):
            ping(timeout=5)


def test_a_json_array_is_not_a_valid_frame(monkeypatch):
    body = b"[1,2,3]"
    with FakeCapabilityHost(lambda _r: struct.pack("!I", len(body)) + body) as fake:
        fake.install(monkeypatch)
        with pytest.raises(HostUnhealthy):
            ping(timeout=5)


def test_a_host_that_hangs_up_without_answering_is_unavailable(monkeypatch):
    with FakeCapabilityHost(lambda _r: HANG_UP) as fake:
        fake.install(monkeypatch)
        with pytest.raises(HostUnavailable):
            ping(timeout=5)


def test_a_host_that_never_answers_times_out(monkeypatch):
    released = threading.Event()

    def stall(_request):
        released.wait(10)
        return {"status": "ok", "protocolVersion": PROTOCOL_VERSION}

    with FakeCapabilityHost(stall) as fake:
        fake.install(monkeypatch)
        started = time.monotonic()
        with pytest.raises(HostTimeout):
            ping(timeout=0.4)
        assert time.monotonic() - started < 2.5
        released.set()


# --- socket security ------------------------------------------------------


def test_a_world_readable_socket_is_refused(monkeypatch):
    with FakeCapabilityHost(socket_mode=0o666) as fake:
        fake.install(monkeypatch)
        with pytest.raises(HostUnhealthy):
            ping(timeout=5)


def test_a_socket_in_a_shared_directory_is_refused(monkeypatch):
    with FakeCapabilityHost(parent_mode=0o755) as fake:
        fake.install(monkeypatch)
        with pytest.raises(HostUnavailable):
            ping(timeout=5)


def test_a_missing_socket_means_unavailable_not_unhealthy():
    with pytest.raises(HostUnavailable):
        ping(timeout=1)


def test_a_request_with_an_unexpected_field_never_reaches_the_socket(host):
    with pytest.raises(HostUnhealthy):
        _request(
            {"protocolVersion": PROTOCOL_VERSION, "operation": "ping", "extra": 1},
            timeout=5,
        )
    assert host.requests == []


def test_an_unknown_operation_is_refused_locally(host):
    with pytest.raises(CapabilityPolicyError):
        _request({"protocolVersion": PROTOCOL_VERSION, "operation": "wipe"}, timeout=5)
    assert host.requests == []


# --- argv policy ----------------------------------------------------------


def test_hosted_argv_rejects_an_empty_list():
    with pytest.raises(CapabilityPolicyError):
        validate_hosted_argv([])


def test_hosted_argv_rejects_more_than_one_hundred_and_twenty_eight_items():
    with pytest.raises(CapabilityPolicyError):
        validate_hosted_argv(["recent"] + ["--json"] * 128)


def test_hosted_argv_rejects_a_nul_byte():
    with pytest.raises(CapabilityPolicyError):
        validate_hosted_argv(["recent", "--album", "holiday\x00rm"])


def test_hosted_argv_rejects_a_payload_over_forty_eight_kibibytes():
    with pytest.raises(CapabilityPolicyError):
        validate_hosted_argv(["search", "x" * 50_000])


def test_hosted_argv_rejects_a_flag_only_list():
    with pytest.raises(CapabilityPolicyError):
        validate_hosted_argv(["--json", "--limit", "5"])


def test_hosted_argv_accepts_a_real_command():
    assert validate_hosted_argv(["recent", "--json"]) == ["recent", "--json"]


# --- run ------------------------------------------------------------------


def test_run_writes_host_stdout_and_returns_its_exit_code(monkeypatch, capsys):
    with FakeCapabilityHost(lambda _r: ok_run('{"ok":true}')) as fake:
        fake.install(monkeypatch)
        assert run(["recent"], timeout=5, json_mode=True) == 0
    assert '{"ok":true}' in capsys.readouterr().out


def test_run_asks_for_json_when_the_caller_wants_json(monkeypatch):
    with FakeCapabilityHost() as fake:
        fake.install(monkeypatch)
        run(["recent"], timeout=5, json_mode=True)
        assert fake.requests[0]["argv"] == ["recent", "--json"]


def test_run_does_not_duplicate_an_existing_json_flag(monkeypatch):
    with FakeCapabilityHost() as fake:
        fake.install(monkeypatch)
        run(["recent", "--json"], timeout=5, json_mode=True)
        assert fake.requests[0]["argv"].count("--json") == 1


def test_run_sends_a_deadline_the_host_can_honour(monkeypatch):
    with FakeCapabilityHost() as fake:
        fake.install(monkeypatch)
        before = time.time()
        run(["recent"], timeout=30, json_mode=True)
        deadline = fake.requests[0]["deadlineEpoch"]
    assert before + 25 < deadline < before + 35


def test_run_turns_a_host_error_into_one_json_line_on_stderr(monkeypatch, capsys):
    error = {"status": "error", "code": "not_found", "message": "Asset 9 was not found."}
    with FakeCapabilityHost(lambda _r: error) as fake:
        fake.install(monkeypatch)
        assert run(["show", "9"], timeout=5, json_mode=True) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["code"] == "not_found"


# --- one class of mistake, one exit code ---------------------------------
#
# A hosted verb is parsed twice: here, and again inside the signed host.
# The host refuses a malformed argv before it dispatches, and that refusal
# arrives as `status: "error"`. Returning a flat 1 for that branch is what
# made `photoctl show -1` exit 1 while `photoctl show 26 26` exited 2.


@pytest.mark.parametrize(
    ("argv", "code", "message"),
    [
        (["show", "-1"], "invalid_argument", "Unexpected argument -1."),
        (
            ["folders", "--id", "4081", "--name", "X"],
            "invalid_argument",
            "Invalid folder: use one folder selector.",
        ),
        (["recent", "--days", "0"], "invalid_argument", "Invalid days: expected 1...3650."),
        (
            ["search", "--radius-km", "5"],
            "invalid_argument",
            "Invalid radius-km: --radius-km requires --near.",
        ),
        (["show"], "missing_argument", "Missing id."),
    ],
)
def test_a_usage_error_the_host_caught_still_exits_two(argv, code, message, monkeypatch, capsys):
    refusal = {"status": "error", "code": code, "message": message}
    with FakeCapabilityHost(lambda _r: refusal) as fake:
        fake.install(monkeypatch)
        assert run(argv, timeout=5, json_mode=True) == 2
    assert json.loads(capsys.readouterr().err)["code"] == code


@pytest.mark.parametrize(
    "code",
    [
        "not_found",
        "read_only",
        "ambiguous_album",
        "capability_host_unhealthy",
        "deadline_exceeded",
    ],
)
def test_a_runtime_failure_the_host_caught_still_exits_one(code, monkeypatch, capsys):
    refusal = {"status": "error", "code": code, "message": "no"}
    with FakeCapabilityHost(lambda _r: refusal) as fake:
        fake.install(monkeypatch)
        assert run(["recent"], timeout=5, json_mode=True) == 1
    assert json.loads(capsys.readouterr().err)["code"] == code


def test_an_argv_the_client_refuses_exits_two(host, capsys):
    """The 48 KiB and 128-argument bounds are usage errors too."""

    assert run(["search", "x" * 49 * 1024], timeout=5, json_mode=True) == 2
    assert json.loads(capsys.readouterr().err)["code"] == "invalid_argument"
    assert host.requests == []


def test_run_refuses_a_protocol_mismatch(monkeypatch, capsys):
    with FakeCapabilityHost(lambda _r: {"status": "ok", "protocolVersion": 42}) as fake:
        fake.install(monkeypatch)
        assert run(["recent"], timeout=5, json_mode=True) == 1
    assert json.loads(capsys.readouterr().err)["code"] == "protocol_mismatch"


@pytest.mark.parametrize("verb", ["delete", "favorite", "import", "edit", "create-album"])
def test_run_refuses_a_write_verb_before_opening_the_socket(verb, host, capsys):
    """Exit 1, not 2: `read_only` is the product promise, not a malformed argument."""

    assert run([verb], timeout=5, json_mode=True) == 1
    assert json.loads(capsys.readouterr().err)["code"] == "read_only"
    assert host.requests == []


@pytest.mark.parametrize("command", ["doctor", "onboard", "mcp", "splash"])
def test_run_refuses_a_local_command(command, host, capsys):
    # `invalid_argument` is a usage code, so it exits 2 wherever it is
    # raised. See photoctl/exit_codes.py.
    assert run([command], timeout=5, json_mode=True) == 2
    assert json.loads(capsys.readouterr().err)["code"] == "invalid_argument"
    assert host.requests == []


def test_run_reports_an_unreachable_host_as_a_stable_code(capsys):
    assert run(["recent"], timeout=1, json_mode=True) == 1
    assert json.loads(capsys.readouterr().err)["code"] == "capability_host_unavailable"


# --- run_hosted -----------------------------------------------------------


def test_run_hosted_returns_parsed_json(monkeypatch):
    with FakeCapabilityHost(lambda _r: ok_run('[{"id": 1}]')) as fake:
        fake.install(monkeypatch)
        assert run_hosted(["recent"], timeout=5) == [{"id": 1}]


def test_run_hosted_rejects_output_that_is_not_json(monkeypatch):
    with FakeCapabilityHost(lambda _r: ok_run("not json at all")) as fake:
        fake.install(monkeypatch)
        with pytest.raises(HostedBrokerError) as caught:
            run_hosted(["recent"], timeout=5)
    assert caught.value.code == "capability_host_unhealthy"


def test_run_hosted_surfaces_the_host_error_code(monkeypatch):
    error = {"status": "error", "code": "ambiguous", "message": "two albums match"}
    with FakeCapabilityHost(lambda _r: error) as fake:
        fake.install(monkeypatch)
        with pytest.raises(HostedBrokerError) as caught:
            run_hosted(["search", "--album", "trip"], timeout=5)
    assert caught.value.code == "ambiguous"


# --- previews -------------------------------------------------------------


def test_request_preview_returns_the_jpeg_bytes(monkeypatch):
    with FakeCapabilityHost(lambda _r: ok_run("{}", preview=JPEG)) as fake:
        fake.install(monkeypatch)
        assert request_preview("1", timeout=5) == JPEG


def test_request_preview_asks_the_host_for_an_image(monkeypatch):
    with FakeCapabilityHost(lambda _r: ok_run("{}", preview=JPEG)) as fake:
        fake.install(monkeypatch)
        request_preview("12", width=640, icloud=True, timeout=5)
        argv = fake.requests[0]["argv"]
    assert argv[0] == "show" and argv[-2:] == ["--", "12"]
    assert "--images" in argv
    assert argv[argv.index("--image-width") + 1] == "640"
    assert "--icloud" in argv


def test_request_preview_can_zoom(monkeypatch):
    with FakeCapabilityHost(lambda _request: ok_run("{}", preview=JPEG)) as host:
        host.install(monkeypatch)
        request_preview("12", zoom="0.5,0.3", timeout=5)
    argv = host.requests[-1]["argv"]
    assert argv[argv.index("--zoom") + 1] == "0.5,0.3"


def test_request_preview_says_so_when_photos_returns_nothing(monkeypatch):
    with FakeCapabilityHost(lambda _r: ok_run("{}")) as fake:
        fake.install(monkeypatch)
        with pytest.raises(HostedBrokerError) as caught:
            request_preview("1", timeout=5)
    assert caught.value.code == "preview_unavailable"


def test_request_preview_passes_on_the_hosts_reason(monkeypatch):
    """The host used to drop the reason, so a timeout with --icloud given
    still told the user to use --icloud."""
    reason = {"code": "preview_unavailable", "message": "Preview timed out after 89s."}
    with FakeCapabilityHost(lambda _r: ok_run("{}", preview_error=reason)) as fake:
        fake.install(monkeypatch)
        with pytest.raises(HostedBrokerError) as caught:
            request_preview("1", icloud=True, timeout=5)
    assert caught.value.code == "preview_unavailable"
    assert caught.value.message == "Preview timed out after 89s."


def test_a_listing_with_images_says_why_there_is_no_picture(monkeypatch, capsys):
    reason = {"code": "preview_unavailable", "message": "Photos did not return a still for this video."}
    with FakeCapabilityHost(lambda _r: ok_run("1\tvideo\n", preview_error=reason)) as fake:
        fake.install(monkeypatch)
        assert run(["show", "1", "--images"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "1\tvideo\n"
    assert "No preview: Photos did not return a still for this video." in captured.err


def test_request_preview_keeps_the_hosts_own_error_code(monkeypatch):
    failure = ok_run("", exit_code=1, stderr='{"code": "not_found", "message": "gone"}')
    with FakeCapabilityHost(lambda _r: failure) as fake:
        fake.install(monkeypatch)
        with pytest.raises(HostedBrokerError) as caught:
            request_preview("404", timeout=5)
    assert caught.value.code == "not_found"


# --- process helpers ------------------------------------------------------


def test_restart_host_reports_the_launchctl_result(monkeypatch):
    class Completed:
        returncode = 0
        stderr = ""

    monkeypatch.setattr("photoctl.broker.subprocess.run", lambda *a, **k: Completed())
    payload = restart_host()
    assert payload["status"] == "restarted"
    assert payload["label"] == "net.macstories.photoctl.capability-host"


def test_restart_host_reports_failure_rather_than_raising(monkeypatch):
    class Failed:
        returncode = 3
        stderr = "no such process"

    monkeypatch.setattr("photoctl.broker.subprocess.run", lambda *a, **k: Failed())
    payload = restart_host()
    assert payload["status"] == "error"
    assert payload["exitCode"] == 3
    assert payload["stderr"] == "no such process"


def test_every_host_failure_keeps_its_documented_code():
    assert HostUnavailable().code == "capability_host_unavailable"
    assert HostTimeout().code == "capability_host_timeout"
    assert HostUnhealthy().code == "capability_host_unhealthy"
