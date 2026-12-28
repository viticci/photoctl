from __future__ import annotations

from photoctl import VERSION
import json

import pytest

from photoctl import cli
from photoctl.cli import main


def test_version_json(capsys):
    assert main(["version", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["name"] == "photoctl"
    assert payload["version"] == VERSION


def test_write_verbs_are_refused(capsys):
    for verb in ("delete", "favorite", "import", "edit", "create-album"):
        capsys.readouterr()
        assert main([verb]) == 1
        error = json.loads(capsys.readouterr().err)
        assert error["code"] == "read_only"
        assert error["status"] == "error"


def test_capabilities_json_is_read_only(capsys):
    assert main(["capabilities", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["writes"] is False
    assert payload["accessLevel"] == "read"
    assert "albums" in payload["commands"]["hosted"]
    assert "doctor" in payload["commands"]["local"]


def test_doctor_json_without_host(capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("PHOTOCTL_SUPPORT_DIR", str(tmp_path / "support"))
    monkeypatch.setenv("PHOTOCTL_APP_DIR", str(tmp_path / "Applications"))
    monkeypatch.delenv("PHOTOCTL_CAPABILITY_HOST_SOCKET", raising=False)
    code = main(["doctor", "--for-agent", "--json"])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["access"]["effective"]["ready"] is False
    assert "agent_note" in payload
    assert "photoctl doctor --for-agent" not in payload["agent_note"]
    assert "checks[].fix" in payload["agent_note"]
    assert code == 1


def test_help_exits_zero(capsys):
    assert main(["albums", "--help"]) == 0
    help_text = capsys.readouterr().out
    assert "--kind" in help_text
    assert "usage:" in help_text.lower() or "albums" in help_text


def test_help_for_a_known_topic_prints_its_usage(capsys):
    assert main(["help", "recent"]) == 0
    assert "--limit" in capsys.readouterr().out


def test_help_for_an_unknown_topic_is_a_json_error(capsys):
    # `photoctl help bogus` ended in a Python traceback.
    assert main(["help", "bogus"]) == 2
    captured = capsys.readouterr()
    error = json.loads(captured.err)
    assert error["code"] == "unknown_command"
    assert "Traceback" not in captured.err


def test_unknown_command_json_error(capsys):
    assert main(["not-a-command", "--json"]) == 2
    error = json.loads(capsys.readouterr().err)
    assert error["status"] == "error"
    assert error["code"] == "unknown_command"


def test_preview_writes_jpeg(tmp_path, monkeypatch, capsys):
    dest = tmp_path / "out.jpg"
    jpeg = b"\xff\xd8\xff" + b"preview"

    def fake_preview(token, *, width=2048, zoom=None, icloud=False, timeout=90):
        assert token == "42"
        assert width == 1280
        assert icloud is True
        return jpeg

    monkeypatch.setattr("photoctl.broker.request_preview", fake_preview)
    assert main(["preview", "42", "--out", str(dest), "--image-width", "1280", "--icloud", "--json"]) == 0
    assert dest.read_bytes() == jpeg
    assert dest.stat().st_mode & 0o777 == 0o600  # a private photo, readable only by its owner
    payload = json.loads(capsys.readouterr().out)
    assert payload["bytes"] == len(jpeg)
    assert payload["path"].endswith("out.jpg")


def test_preview_of_several_ids_is_one_picture(tmp_path, monkeypatch, capsys):
    dest = tmp_path / "sheet.jpg"
    asked = []
    about = {"notes": {"43": "not found"}}
    monkeypatch.setattr("photoctl.broker.request_sheet", lambda ids, **_k: asked.append(ids) or (b"\xff\xd8\xff", about))
    assert main(["preview", "42", "43", "--out", str(dest), "--json"]) == 0
    assert asked == [["42", "43"]]
    payload = json.loads(capsys.readouterr().out)
    assert payload["ids"] == ["42", "43"] and payload["notes"] == about["notes"]
    assert main(["preview", "42", "43", "--out", str(dest)]) == 0
    assert "43: not found" in capsys.readouterr().err
    assert main(["preview", "42", "43", "--out", str(dest), "--zoom", "0.5,0.5", "--json"]) == 2
    assert main(["preview", *map(str, range(25)), "--out", str(dest), "--json"]) == 2
    assert len(asked) == 2


def test_preview_creates_a_missing_parent_directory(tmp_path, monkeypatch, capsys):
    dest = tmp_path / "new" / "deeper" / "out.jpg"
    monkeypatch.setattr(
        "photoctl.broker.request_preview",
        lambda token, *, width=2048, zoom=None, icloud=False, timeout=90: b"\xff\xd8\xffbytes",
    )
    assert main(["preview", "42", "--out", str(dest), "--json"]) == 0
    assert dest.is_file()
    assert json.loads(capsys.readouterr().out)["bytes"] == 8


def test_a_failed_preview_leaves_no_directory_behind(tmp_path, monkeypatch, capsys):
    """`mkdir` used to run before the host was asked, so a missing asset
    still left the whole path on disk."""

    from photoctl.broker import HostedBrokerError

    def refuse(token, *, width=2048, zoom=None, icloud=False, timeout=90):
        raise HostedBrokerError("not_found", "Unknown numeric id 999999999.")

    monkeypatch.setattr("photoctl.broker.request_preview", refuse)
    dest = tmp_path / "t" / "deep" / "bad.jpeg"
    assert main(["preview", "999999999", "--out", str(dest), "--json"]) == 1
    assert json.loads(capsys.readouterr().err)["code"] == "not_found"
    assert not dest.parent.exists()
    assert not (tmp_path / "t").exists()


def test_a_refused_preview_id_exits_two(tmp_path, monkeypatch, capsys):
    from photoctl.broker import HostedBrokerError

    def refuse(token, *, width=2048, zoom=None, icloud=False, timeout=90):
        raise HostedBrokerError("invalid_argument", "hosted argv exceeds 48 KiB")

    monkeypatch.setattr("photoctl.broker.request_preview", refuse)
    dest = tmp_path / "out.jpg"
    assert main(["preview", "x" * 10, "--out", str(dest), "--json"]) == 2
    assert json.loads(capsys.readouterr().err)["code"] == "invalid_argument"


@pytest.mark.parametrize("value", ["0", "-1", "2049", "99999"])
def test_an_out_of_range_preview_width_is_refused(value, tmp_path, monkeypatch, capsys):
    """`0 or 2048` read a zero width as "not given" and silently wrote a
    full-width preview, byte for byte the same as the default."""

    monkeypatch.setattr(
        "photoctl.broker.request_preview",
        lambda *a, **k: pytest.fail("the host must not be asked"),
    )
    dest = tmp_path / "out.jpg"
    assert main(["preview", "42", "--out", str(dest), "--image-width", value, "--json"]) == 2
    assert json.loads(capsys.readouterr().err)["code"] == "invalid_argument"
    assert not dest.exists()


@pytest.mark.parametrize("value", ["1", "512", "2048"])
def test_every_width_inside_the_range_reaches_the_host(value, tmp_path, monkeypatch):
    asked: list[int] = []

    def record(token, *, width=2048, zoom=None, icloud=False, timeout=90):
        asked.append(width)
        return b"\xff\xd8\xffbytes"

    monkeypatch.setattr("photoctl.broker.request_preview", record)
    out = str(tmp_path / "out.jpg")
    assert main(["preview", "42", "--out", out, "--image-width", value, "--json"]) == 0
    assert asked == [int(value)]


# --- a bad flag value is not an unknown command ---------------------------


@pytest.mark.parametrize(
    ("argv", "flag"),
    [
        (["recent", "--type", "bogus"], "--type"),
        (["recent", "--sort", "bogus"], "--sort"),
        (["recent", "--subtype", "sepia"], "--subtype"),
        (["search", "--subtype", "sepia"], "--subtype"),
        (["favorites", "--type", "bogus"], "--type"),
        (["albums", "--kind", "bogus"], "--kind"),
        (["albums", "--type", "bogus"], "--type"),
        (["permissions", "bogus"], "action"),
        (["completion", "bogus"], "shell"),
    ],
)
def test_a_bad_flag_value_is_an_invalid_argument(argv, flag, capsys):
    """argparse says "invalid choice" for an out-of-range value as well as
    for an unknown verb; only the verb is `unknown_command`."""

    assert main([*argv, "--json"]) == 2
    error = json.loads(capsys.readouterr().err)
    assert error["code"] == "invalid_argument"
    assert flag in error["message"]


# --- `photoctl permissions` reports the diagnosis it was handed -----------
#
# The command exists to explain why the host is not answering. It used to
# relabel every failure "capability_host_unavailable", including the ones the
# broker had already identified.


def _raise(error):
    def fail(*args, **kwargs):
        raise error

    return fail


def test_permissions_keeps_the_timeout_code(monkeypatch, capsys):
    from photoctl import broker

    monkeypatch.setattr(broker, "permission_status", _raise(broker.HostTimeout()))
    assert main(["permissions", "--json"]) == 1
    error = json.loads(capsys.readouterr().err)
    assert error["code"] == "capability_host_timeout"
    assert "timed out" in error["message"]


def test_permissions_keeps_the_unhealthy_code(monkeypatch, capsys):
    from photoctl import broker

    monkeypatch.setattr(
        broker,
        "request_permission",
        _raise(broker.HostUnhealthy("Capability Host returned an invalid IPC frame.")),
    )
    assert main(["permissions", "photos", "--json"]) == 1
    error = json.loads(capsys.readouterr().err)
    assert error["code"] == "capability_host_unhealthy"
    assert "invalid IPC frame" in error["message"]


def test_permissions_falls_back_to_unavailable(monkeypatch, capsys):
    from photoctl import broker

    monkeypatch.setattr(broker, "permission_status", _raise(OSError("socket gone")))
    assert main(["permissions", "--json"]) == 1
    assert json.loads(capsys.readouterr().err)["code"] == "capability_host_unavailable"
# --- what the client hands the host --------------------------------------


def hosted(argv, monkeypatch):
    """Run the real CLI and return the argv it sends across the socket."""

    seen: list[list[str]] = []
    monkeypatch.setattr(cli, "broker_run", lambda argv, json_mode: seen.append(argv) or 0)
    assert main(argv) == 0
    return seen[0]


@pytest.mark.parametrize("text", ["--hidden", "--limit", "--json", "-1"])
def test_search_text_after_a_separator_is_forwarded_as_text(text, monkeypatch):
    """The client used to read the user's own text as its own flags.

    `--limit` is the sharp one: it would have eaten whatever came next.
    """
    assert hosted(["--json", "search", "--limit", "5", "--", text], monkeypatch) == [
        "search",
        "--json",
        "--limit",
        "5",
        "--",
        text,
    ]


def test_a_separator_ends_the_flags_and_nothing_before_it_changes(monkeypatch):
    assert hosted(["--json", "search", "--since", "2020-01-01", "--", "beach"], monkeypatch) == [
        "search",
        "--json",
        "--since",
        "2020-01-01",
        "--",
        "beach",
    ]


def test_literal_json_search_does_not_change_output_mode(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "broker_run", lambda argv, **kwargs: calls.append((argv, kwargs)) or 0)
    assert main(["search", "--", "--json"]) == 0
    assert calls == [(["search", "--", "--json"], {"json_mode": False})]


def test_the_duplicates_offset_error_names_both_limits(capsys):
    """1000001 was refused with "expected 0 or more"."""
    for value in ("1000001", "-1", "many"):
        assert main(["duplicates", "--offset", value, "--json"]) == 2
        assert "expected 0...1000000" in json.loads(capsys.readouterr().err)["message"]


def test_schema_rejects_empty_required_arrays_and_nonfinite_numbers():
    from photoctl.mcp.schema import validate_arguments, object_schema
    from photoctl.mcp.jsonrpc import JsonRpcError

    with pytest.raises(JsonRpcError):
        validate_arguments(object_schema({"ids": {"type": "array", "minItems": 1}}), {"ids": []})
    with pytest.raises(JsonRpcError):
        validate_arguments(object_schema({"radius": {"type": "number"}}), {"radius": float("nan")})


def test_json_reaches_mcp_wherever_it_is_given(monkeypatch, tmp_path, capsys):
    """`--json` before `mcp` printed text, and `mcp --json` and `help --json`
    were refused outright."""

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PHOTOCTL_TAILSCALE_PATH", str(tmp_path / "no-tailscale"))
    assert main(["--json", "mcp", "tools"]) == 0
    assert "photoctl_search" in [tool["name"] for tool in json.loads(capsys.readouterr().out)["tools"]]
    assert main(["mcp", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["server"] == "photoctl"
    assert main(["help", "search", "--json"]) == 0
    assert "--limit" in capsys.readouterr().out


def test_help_explains_a_sub_action(capsys):
    """`help mcp install` exited 2: `help` took one word."""

    assert main(["help", "mcp", "install"]) == 0
    assert "--dry-run" in capsys.readouterr().out
    assert main(["help", "permissions", "status"]) == 0
    assert "restart-host" in capsys.readouterr().out


def test_a_closed_pipe_ends_quietly(repo_root):
    """`photoctl ... | head -1` ended with a BrokenPipeError traceback."""

    import os
    import subprocess
    import sys

    read_end, write_end = os.pipe()
    os.close(read_end)  # the reader is gone before the first write
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "photoctl", "completion", "zsh"],
            cwd=repo_root,
            stdout=write_end,
            stderr=subprocess.PIPE,
            text=True,
            timeout=60,
            check=False,
        )
    finally:
        os.close(write_end)
    assert completed.stderr == ""
    assert completed.returncode == 1


def test_preview_replaces_a_symlink_instead_of_writing_through_it(tmp_path, monkeypatch, capsys):
    kept = tmp_path / "kept.jpg"
    kept.write_bytes(b"keep me")
    dest = tmp_path / "out.jpg"
    dest.symlink_to(kept)
    monkeypatch.setattr("photoctl.broker.request_preview", lambda *a, **k: b"\xff\xd8\xffnew")

    assert main(["preview", "42", "--out", str(dest), "--json"]) == 0

    assert kept.read_bytes() == b"keep me"
    assert not dest.is_symlink()
    assert dest.read_bytes() == b"\xff\xd8\xffnew"
    assert not [path for path in tmp_path.iterdir() if path.name.startswith(".out.jpg.")]


def test_bash_completes_commands_then_flags_then_files(capsys, tmp_path):
    """Runs the script in bash: each position offers what that command takes."""

    import subprocess

    assert main(["completion", "bash"]) == 0
    script = capsys.readouterr().out + """
complete_for() { COMP_WORDS=("$@"); COMP_CWORD=$(($# - 1)); COMPREPLY=(); _photoctl; echo "${COMPREPLY[*]}"; }
complete_for photoctl exp
complete_for photoctl export 42 --res
complete_for photoctl mcp inst
complete_for photoctl mcp install --dry
complete_for photoctl permissions restart
complete_for photoctl match /Users
"""
    ran = subprocess.run(["/bin/bash", "-c", script], capture_output=True, text=True, check=True)
    assert ran.stdout.splitlines() == ["export", "--resource", "install", "--dry-run", "restart-host", ""]


@pytest.mark.parametrize("shell", ["zsh", "fish"])
def test_completion_covers_every_command_and_alias(shell, capsys):
    from photoctl.capability_policy import HOSTED_COMMANDS, LOCAL_COMMANDS

    assert main(["completion", shell]) == 0
    script = capsys.readouterr().out
    for word in [*LOCAL_COMMANDS, *HOSTED_COMMANDS, "pctl", "photos", "export-folders"]:
        assert word in script


def test_no_color_also_covers_help(capsys, monkeypatch):
    """Python 3.14 colors argparse help on its own, whatever our flag says."""

    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.delenv("NO_COLOR", raising=False)
    assert main(["recent", "--help", "--no-color"]) == 0
    assert "\x1b" not in capsys.readouterr().out


@pytest.mark.parametrize("argv", [["--no-color", "splash"], ["splash", "--no-color"], ["--no-color", "help"]])
def test_no_color_works_before_and_after_the_command(argv, capsys, monkeypatch):
    monkeypatch.setattr("photoctl.splash.color_enabled", lambda **_: True)
    assert main(argv) == 0
    assert "\x1b" not in capsys.readouterr().out


def test_favorites_does_not_offer_the_favorite_flags(capsys):
    """The host refuses `favorites --no-favorite`, so its help must not offer it."""

    assert main(["favorites", "--help"]) == 0
    help_text = capsys.readouterr().out
    assert "--no-favorite" not in help_text
    assert "--favorite " not in help_text


def test_permissions_prints_text_without_json(monkeypatch, capsys):
    from photoctl import broker

    monkeypatch.setattr(broker, "permission_status", lambda: {"photos": "authorized", "automation": "granted"})
    assert main(["permissions"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Photos authorization: authorized",
        "Automation (Photos selection): granted",
    ]
    assert main(["permissions", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"photos": "authorized", "automation": "granted"}

    monkeypatch.setattr(cli, "restart_host", lambda: {"status": "error", "exitCode": 3, "stderr": "no such service"})
    assert main(["permissions", "restart-host"]) == 1
    assert capsys.readouterr().out == "PhotoCTL Capability Host: not restarted (no such service)\n"
