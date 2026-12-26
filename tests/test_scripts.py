"""Unit tests for the maintainer scripts in `scripts/`.

`bench.py` measures command latency, `installed_smoke.py` verifies an
install without ever asking for a Photos grant, and `feature_matrix.py`
is the full-coverage run against a real library. They gate a release, so
they are tested against a fake photoctl binary or an injected runner,
never against the maintainer's library.
"""

from __future__ import annotations

from photoctl import PROTOCOL_VERSION
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _load(name: str) -> types.ModuleType:
    """Import a script by path, because `scripts/` is not a package."""
    path = SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"photoctl_script_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # `@dataclass` resolves annotations through `sys.modules`, so the module
    # has to be registered before its body runs.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


bench = _load("bench")
installed_smoke = _load("installed_smoke")
feature_matrix = _load("feature_matrix")


def _write_program(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def fake_binary(tmp_path):
    """Build a stand-in photoctl that prints what the test asked for."""

    def make(stdout="{}", *, exit_code=0, stderr="", sleep=0.0, name="photoctl"):
        body = (
            "import sys, time\n"
            f"time.sleep({sleep!r})\n"
            f"sys.stderr.write({stderr!r})\n"
            f"sys.stdout.write({stdout!r})\n"
            f"raise SystemExit({exit_code!r})\n"
        )
        return _write_program(tmp_path / "fakebin" / name, body)

    return make


# --- bench.resolve_binary -------------------------------------------------


def test_an_explicit_binary_wins_over_the_environment(monkeypatch):
    monkeypatch.setenv("PHOTOCTL_BIN", "/env/photoctl")
    assert bench.resolve_binary("/explicit/photoctl") == "/explicit/photoctl"


def test_the_environment_is_used_when_no_binary_is_passed(monkeypatch):
    monkeypatch.setenv("PHOTOCTL_BIN", "/env/photoctl")
    assert bench.resolve_binary(None) == "/env/photoctl"


def test_the_home_install_is_the_next_choice(monkeypatch, tmp_path):
    monkeypatch.delenv("PHOTOCTL_BIN", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    for folder in ("bin", ".local/bin"):  # Before 1.2.0, then after.
        installed = _write_program(tmp_path / folder / "photoctl", "pass\n")
        assert bench.resolve_binary(None) == str(installed)


def test_a_photoctl_on_the_path_is_the_last_choice(monkeypatch, tmp_path):
    monkeypatch.delenv("PHOTOCTL_BIN", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    monkeypatch.setattr(bench.shutil, "which", lambda name: f"/usr/local/bin/{name}")
    assert bench.resolve_binary(None) == "/usr/local/bin/photoctl"


def test_a_missing_photoctl_stops_the_benchmark(monkeypatch, tmp_path):
    monkeypatch.delenv("PHOTOCTL_BIN", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    monkeypatch.setattr(bench.shutil, "which", lambda name: None)
    with pytest.raises(SystemExit):
        bench.resolve_binary(None)


# --- bench.run_case -------------------------------------------------------


def test_every_repetition_is_sampled(fake_binary):
    result = bench.run_case(str(fake_binary("[]")), ["albums"], 4)
    assert len(result.samples) == 4
    assert result.ok
    assert result.returncode == 0
    assert result.stdout_bytes == 2


def test_a_failing_command_stops_after_the_first_repetition(fake_binary):
    binary = fake_binary("", exit_code=1, stderr="host is not running")
    result = bench.run_case(str(binary), ["albums"], 5)
    assert len(result.samples) == 1
    assert not result.ok
    assert result.error == "host is not running"


def test_a_failing_command_falls_back_to_stdout_for_its_message(fake_binary):
    binary = fake_binary("detail on stdout", exit_code=2)
    assert bench.run_case(str(binary), ["albums"], 2).error == "detail on stdout"


def test_a_case_that_runs_past_the_timeout_is_recorded_not_raised(
    fake_binary, monkeypatch
):
    monkeypatch.setattr(bench, "CASE_TIMEOUT", 0.2)
    result = bench.run_case(str(fake_binary("{}", sleep=3.0)), ["search"], 3)
    assert result.samples == []
    assert result.error is not None
    assert "timeout" in result.error


# --- bench.Result ---------------------------------------------------------


def test_a_result_without_samples_reports_no_numbers():
    result = bench.Result(group="g", label="l", argv=["x"])
    assert result.summary()["median"] is None
    assert result.quantile(0.9) != result.quantile(0.9)  # nan


def test_quantiles_come_from_the_sorted_samples():
    result = bench.Result(group="g", label="l", argv=["x"], samples=[5.0, 1.0, 3.0])
    assert result.quantile(0.0) == 1.0
    assert result.quantile(1.0) == 5.0
    assert result.summary()["median"] == 3.0


def test_a_timed_out_case_is_never_ok():
    result = bench.Result(group="g", label="l", argv=["x"], samples=[1.0])
    result.returncode = 0
    assert result.ok
    result.error = "timeout after 120s"
    assert not result.ok


# --- bench.library_profile ------------------------------------------------


def test_the_library_profile_is_the_stats_payload(fake_binary):
    binary = fake_binary(json.dumps({"photos": 3, "videos": 1}))
    assert bench.library_profile(str(binary)) == {"photos": 3, "videos": 1}


def test_a_failing_stats_becomes_an_error_field(fake_binary):
    binary = fake_binary("", exit_code=1, stderr="no permission")
    assert bench.library_profile(str(binary)) == {"error": "no permission"}


def test_stats_that_is_not_json_becomes_an_error_field(fake_binary):
    binary = fake_binary("not json at all")
    assert bench.library_profile(str(binary)) == {"error": "stats did not return JSON"}


# --- bench.format_table ---------------------------------------------------


def test_the_table_groups_cases_and_shows_the_failure_reason():
    good = bench.Result(group="client", label="version", argv=[], samples=[0.1])
    good.returncode = 0
    bad = bench.Result(group="search", label="search filename hit", argv=[])
    bad.error = "timeout after 120s"
    table = bench.format_table([good, bad])
    assert "[client]" in table
    assert "[search]" in table
    assert "version" in table
    assert "timeout after 120s" in table


def test_a_case_with_no_samples_leaves_its_columns_blank():
    bad = bench.Result(group="search", label="search", argv=[])
    bad.error = "timeout after 120s"
    line = [row for row in bench.format_table([bad]).splitlines() if "timeout" in row][0]
    assert "nan" not in line


# --- bench.main -----------------------------------------------------------


def test_main_writes_a_report_and_runs_only_the_matching_cases(
    fake_binary, tmp_path, capsys
):
    binary = fake_binary(json.dumps({"photos": 1}))
    report = tmp_path / "report.json"
    code = bench.main(
        ["--bin", str(binary), "--reps", "2", "--only", "version", "--json", str(report)]
    )
    assert code == 0
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["binary"] == str(binary)
    assert payload["reps"] == 2
    assert payload["cold"] is False
    assert payload["library"] == {"photos": 1}
    assert [case["label"] for case in payload["cases"]] == ["version"]
    assert payload["cases"][0]["reps"] == 2


def test_main_reports_a_failure_with_a_nonzero_exit(fake_binary, tmp_path):
    binary = fake_binary("", exit_code=1, stderr="host down")
    assert bench.main(["--bin", str(binary), "--reps", "1", "--only", "version"]) == 1


def test_a_filter_that_matches_nothing_stops_the_benchmark(fake_binary):
    with pytest.raises(SystemExit):
        bench.main(["--bin", str(fake_binary()), "--only", "no-such-case"])


def test_a_benchmark_whose_every_case_is_skipped_says_so(fake_binary, capsys):
    """A library with no album skipped the only case, then crashed on an empty table."""
    with pytest.raises(SystemExit, match="every case was skipped"):
        bench.main(["--bin", str(fake_binary("[]")), "--reps", "1", "--only", "search --album"])
    assert "search --album: skipped (this library has no album)" in capsys.readouterr().err


def test_cold_mode_restarts_the_host_once_per_group(fake_binary, monkeypatch):
    restarts: list[str] = []
    monkeypatch.setattr(bench, "restart_host", lambda binary: restarts.append(binary))
    binary = fake_binary(json.dumps({}))
    bench.main(["--bin", str(binary), "--reps", "1", "--cold", "--only", "recent"])
    assert restarts == [str(binary)]


def test_warm_mode_never_restarts_the_host(fake_binary, monkeypatch):
    restarts: list[str] = []
    monkeypatch.setattr(bench, "restart_host", lambda binary: restarts.append(binary))
    bench.main(["--bin", str(fake_binary()), "--reps", "1", "--only", "version"])
    assert restarts == []


def test_every_benchmark_case_is_read_only():
    from photoctl.capability_policy import WRITE_VERBS

    for _group, label, argv in bench.CASES:
        assert argv[0] not in WRITE_VERBS, label


def test_no_two_benchmark_cases_share_a_label():
    labels = [case[1] for case in bench.CASES]
    assert len(labels) == len(set(labels))


# --- installed_smoke ------------------------------------------------------


DOCTOR_PAYLOAD = {
    "ok": True,
    "access": {"effective": {}},
    "capabilityHost": {
        "available": True,
        "installed": True,
        "ready": True,
        "fullReady": True,
        "protocolVersion": PROTOCOL_VERSION,
        "app": {"path": "/x", "bundleIdentifier": "net.macstories.photoctl.host"},
        "permissions": {"photos": "authorized"},
    },
    "library": {"accessLevel": "full", "limited": False, "cloudIdentifierAvailable": True},
    "commandScope": {"hosted": ["albums"], "local": ["doctor"]},
}


@pytest.fixture
def staged_install(monkeypatch, tmp_path):
    """Lay out a believable install under the isolated prefix."""

    def stage(doctor=DOCTOR_PAYLOAD, *, cli_body=None):
        from photoctl import paths

        body = cli_body or (
            "import sys, json\n"
            f"sys.stdout.write(json.dumps({doctor!r}))\n"
        )
        _write_program(paths.cli_path(), body)
        exe = paths.host_executable_path()
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_text("binary", encoding="utf-8")
        agent = paths.launch_agent_path()
        agent.parent.mkdir(parents=True, exist_ok=True)
        agent.write_text("<plist/>", encoding="utf-8")
        return paths

    return stage


def _check(payload, name):
    return next(check for check in payload["checks"] if check["name"] == name)


def test_a_complete_install_passes_every_check(staged_install):
    staged_install()
    payload = installed_smoke.run()
    assert payload["ok"], [c for c in payload["checks"] if c["status"] == "fail"]
    assert payload["failures"] == 0


def test_an_empty_prefix_fails_the_layout_checks(monkeypatch):
    payload = installed_smoke.run()
    assert not payload["ok"]
    for name in ("cli", "host_app", "launch_agent"):
        assert _check(payload, name)["status"] == "fail"


def test_a_world_readable_support_directory_is_rejected(staged_install, monkeypatch):
    staged_install()
    from photoctl import paths

    paths.support_dir().chmod(0o755)
    try:
        assert _check(installed_smoke.run(), "support_dir")["status"] == "fail"
    finally:
        paths.support_dir().chmod(0o700)


def test_a_missing_support_directory_is_rejected(staged_install, monkeypatch, tmp_path):
    staged_install()
    monkeypatch.setenv("PHOTOCTL_SUPPORT_DIR", str(tmp_path / "gone"))
    assert _check(installed_smoke.run(), "support_dir")["status"] == "fail"


@pytest.mark.parametrize(
    "missing", ["ok", "access", "capabilityHost", "library", "commandScope"]
)
def test_a_doctor_payload_missing_a_top_level_key_is_rejected(staged_install, missing):
    payload = {key: value for key, value in DOCTOR_PAYLOAD.items() if key != missing}
    staged_install(payload)
    assert _check(installed_smoke.run(), "doctor_shape")["status"] == "fail"


@pytest.mark.parametrize(
    "missing", ["available", "installed", "ready", "fullReady", "protocolVersion"]
)
def test_a_doctor_payload_missing_a_host_field_is_rejected(staged_install, missing):
    payload = json.loads(json.dumps(DOCTOR_PAYLOAD))
    payload["capabilityHost"].pop(missing)
    staged_install(payload)
    assert _check(installed_smoke.run(), "doctor_shape")["status"] == "fail"


def test_a_doctor_payload_missing_a_library_field_is_rejected(staged_install):
    payload = json.loads(json.dumps(DOCTOR_PAYLOAD))
    payload["library"].pop("cloudIdentifierAvailable")
    staged_install(payload)
    assert _check(installed_smoke.run(), "doctor_shape")["status"] == "fail"


def test_a_doctor_that_prints_nothing_is_rejected(staged_install):
    staged_install(cli_body="pass\n")
    assert _check(installed_smoke.run(), "doctor_shape")["status"] == "fail"


def test_main_prints_json_and_exits_zero_on_a_good_install(
    staged_install, monkeypatch, capsys
):
    staged_install()
    monkeypatch.setattr(sys, "argv", ["installed_smoke.py", "--json"])
    assert installed_smoke.main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True


def test_main_exits_nonzero_and_prints_lines_when_a_check_fails(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["installed_smoke.py"])
    assert installed_smoke.main() == 1
    out = capsys.readouterr().out
    assert "[fail]" in out


# --- feature_matrix -------------------------------------------------------


MATRIX_ROWS = [
    {
        "id": 26,
        "localIdentifier": "AAAA/L0/001",
        "cloudIdentifier": "cloud-26",
        "mediaType": "photo",
        "locallyAvailable": False,
    },
    {
        "id": 30,
        "localIdentifier": "BBBB/L0/001",
        "cloudIdentifier": "cloud-30",
        "mediaType": "photo",
        "locallyAvailable": True,
    },
    {
        "id": 31,
        "localIdentifier": "CCCC/L0/001",
        "cloudIdentifier": "cloud-31",
        "mediaType": "video",
        "locallyAvailable": True,
    },
]


@pytest.fixture
def matrix_binary(tmp_path):
    """A photoctl that answers the discovery probes from a given library."""

    def make(rows=MATRIX_ROWS, albums=({"title": "Holiday"},)):
        body = (
            "import json, sys\n"
            f"rows = {rows!r}\n"
            f"albums = {list(albums)!r}\n"
            "argv = sys.argv[1:]\n"
            "if argv[0] == 'recent':\n"
            "    if '--local' in argv:\n"
            "        rows = [row for row in rows if row['locallyAvailable']]\n"
            "    if '--type' in argv:\n"
            "        kind = argv[argv.index('--type') + 1]\n"
            "        rows = [row for row in rows if row['mediaType'] == kind]\n"
            "    limit = int(argv[argv.index('--limit') + 1])\n"
            "    sys.stdout.write(json.dumps(rows[:limit]))\n"
            "elif argv[0] == 'albums':\n"
            "    sys.stdout.write(json.dumps({'albums': albums}))\n"
            "elif argv[0] == 'folders':\n"
            "    sys.stdout.write(json.dumps({'folders': [{'title': 'Trips'}]}))\n"
            "else:\n"
            "    raise SystemExit(1)\n"
        )
        return _write_program(tmp_path / "matrixbin" / "photoctl", body)

    return make


def test_preview_aims_at_a_locally_available_asset(matrix_binary):
    """The newest asset is often a sync that Photos has not downloaded yet."""
    targets = feature_matrix.discover(str(matrix_binary()))
    assert targets.asset_id == "26"
    assert targets.preview_id == "30"


def test_the_icloud_only_asset_is_kept_for_the_refusal_case(matrix_binary):
    assert feature_matrix.discover(str(matrix_binary())).cloud_only_id == "26"


def test_a_fully_downloaded_library_has_nothing_to_refuse(matrix_binary):
    rows = [dict(row, locallyAvailable=True) for row in MATRIX_ROWS]
    targets = feature_matrix.discover(str(matrix_binary(rows)))
    assert targets.cloud_only_id is None
    assert targets.preview_id == "26"


def test_the_video_preview_aims_at_a_video_on_this_mac(matrix_binary):
    assert feature_matrix.discover(str(matrix_binary())).video_preview_id == "31"


def test_a_library_without_a_local_video_has_no_video_preview(matrix_binary):
    rows = [row for row in MATRIX_ROWS if row["mediaType"] == "photo"]
    assert feature_matrix.discover(str(matrix_binary(rows))).video_preview_id is None


def test_the_album_cases_aim_at_a_title_no_other_album_carries(matrix_binary):
    """`--album` refuses a shared title, and 500 rows must hold the album."""
    albums = [
        {"id": 1, "title": "WhatsApp", "assetCount": 40},
        {"id": 2, "title": "Huge", "assetCount": 5000},
        {"id": 3, "title": "WhatsApp", "assetCount": 900},
        {"id": 4, "title": "Trip", "assetCount": 12},
        {"id": 5, "title": "Pair", "assetCount": 3},
        {"id": 6, "title": "Pair", "assetCount": 2},
    ]
    targets = feature_matrix.discover(str(matrix_binary(albums=albums)))
    assert targets.album_title == "Trip"
    # The shared title with the most assets gives the merge check most to do.
    assert targets.shared_album_title == "WhatsApp"
    assert targets.shared_album_ids == ("1", "3")


def test_an_album_listing_without_counts_still_names_an_album(matrix_binary):
    targets = feature_matrix.discover(str(matrix_binary()))
    assert targets.album_title == "Holiday"
    assert targets.shared_album_title is None
    assert targets.shared_album_ids == ()


def _dated(ident, created=None, modified=None):
    return {"id": ident, "creationDate": created, "modificationDate": modified}


def test_rows_newest_first_pass_the_order_check():
    rows = [
        _dated(1, "2026-09-20T10:00:00Z"),
        _dated(2, "2026-09-20T10:00:00Z"),
        _dated(3, "2025-01-01T08:00:00+01:00"),
        _dated(4),
    ]
    assert feature_matrix.newest_first(rows, "creationDate") is None


def test_a_row_newer_than_the_one_before_fails_the_order_check():
    rows = [_dated(1, "2025-01-01T00:00:00Z"), _dated(2, "2026-01-01T00:00:00Z")]
    assert "row 1" in feature_matrix.newest_first(rows, "creationDate")


def test_a_dated_row_after_an_undated_one_fails_the_order_check():
    rows = [_dated(1), _dated(2, "2026-01-01T00:00:00Z")]
    assert "undated" in feature_matrix.newest_first(rows, "creationDate")


def test_the_order_check_reads_the_date_it_is_asked_for():
    rows = [
        _dated(1, "2020-01-01T00:00:00Z", "2026-02-01T00:00:00Z"),
        _dated(2, "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
    ]
    assert feature_matrix.newest_first(rows, "modificationDate") is None
    assert feature_matrix.newest_first(rows, "creationDate") is not None


def test_a_newer_asset_of_another_album_missing_from_the_page_is_reported():
    """The bug: the first album filled the page with its older photos."""
    page = [_dated(1, "2020-05-02T00:00:00Z"), _dated(2, "2020-05-01T00:00:00Z")]
    albums = [
        _dated(1, "2020-05-02T00:00:00Z"),
        _dated(2, "2020-05-01T00:00:00Z"),
        _dated(9, "2026-08-01T00:00:00Z"),
        _dated(9, "2026-08-01T00:00:00Z"),
    ]
    assert feature_matrix.merge_misses(page, albums) == [9]


def test_an_older_album_asset_is_allowed_off_a_full_page():
    page = [_dated(9, "2026-08-01T00:00:00Z"), _dated(1, "2020-05-02T00:00:00Z")]
    albums = [_dated(1, "2020-05-02T00:00:00Z"), _dated(2, "2020-05-01T00:00:00Z")]
    assert feature_matrix.merge_misses(page, albums) == []


def test_an_empty_page_misses_every_dated_album_asset():
    albums = [_dated(1, "2020-05-02T00:00:00Z"), _dated(2)]
    assert feature_matrix.merge_misses([], albums) == [1]


def _launcher(tmp_path, *, isolated: bool) -> Path:
    """A launcher over a stand-in install, with or without `-P`."""
    install = tmp_path / "install"
    package = install / "photoctl"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "__main__.py").write_text("print('photoctl 9.9.9')\n", encoding="utf-8")
    flag = "-P " if isolated else ""
    launcher = tmp_path / "bin" / "photoctl"
    launcher.parent.mkdir(parents=True)
    launcher.write_text(
        f'#!/bin/sh\nPYTHONPATH="{install}" exec "{sys.executable}" {flag}-m photoctl "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    return launcher


def test_a_launcher_that_ignores_the_current_directory_passes(tmp_path):
    outcome = feature_matrix.launcher_case(str(_launcher(tmp_path, isolated=True)), 30.0)
    assert outcome.passed, outcome.detail
    assert "9.9.9" in outcome.detail


def test_a_launcher_that_runs_the_current_directory_fails(tmp_path):
    outcome = feature_matrix.launcher_case(str(_launcher(tmp_path, isolated=False)), 30.0)
    assert not outcome.passed
    assert "current directory" in outcome.detail


def test_a_refusal_must_say_how_to_get_past_it(fake_binary):
    """The right code with a bare PhotoKit error number is still a failure."""
    case = feature_matrix.Case(
        "preview",
        "preview refuses an iCloud-only original",
        ["preview", "9"],
        expect_exit=1,
        error_code="preview_unavailable",
        message_contains=("--icloud",),
    )
    bare = json.dumps(
        {
            "code": "preview_unavailable",
            "message": "The operation couldn't be completed. (PHPhotosErrorDomain error 3164.)",
        }
    )
    outcome = feature_matrix.run_case(str(fake_binary("", exit_code=1, stderr=bare)), case, 10.0)
    assert not outcome.passed
    assert "--icloud" in outcome.detail
    named = json.dumps(
        {
            "code": "preview_unavailable",
            "message": "The original is in iCloud, not on this Mac. Use --icloud to download it.",
        }
    )
    assert feature_matrix.run_case(
        str(fake_binary("", exit_code=1, stderr=named, name="named")), case, 10.0
    ).passed


def test_a_library_with_no_local_data_fails_the_preview_case_out_loud(matrix_binary):
    """A case that could not run must say so, never report green."""
    rows = [dict(row, locallyAvailable=False) for row in MATRIX_ROWS]
    binary = str(matrix_binary(rows))
    targets = feature_matrix.discover(binary)
    assert targets.preview_id is None
    outcome = feature_matrix.preview_case(binary, targets.preview_id, 5.0)
    assert not outcome.passed
    assert "locally available" in outcome.detail


@pytest.mark.parametrize(
    ("album", "passed", "detail"),
    [
        (None, False, "did not answer"),
        ([], True, "skipped"),
        ([{"id": 2}], False, "1 of them missing"),
        ([{"id": 1}], True, "1 in the album"),
    ],
)
def test_an_album_read_that_fails_is_not_an_empty_album(monkeypatch, album, passed, detail):
    """A failed `--album` read used to pass as "skipped: the album is empty"."""
    monkeypatch.setattr(
        feature_matrix, "probe", lambda _binary, argv, timeout: album if "--album" in argv else [{"id": 1}]
    )
    outcome = feature_matrix.agreement_cases("photoctl", "Holiday", "1", None, None, 5.0)[0]
    assert (outcome.passed, detail in outcome.detail) == (passed, True), outcome.detail


def test_a_matrix_filter_that_matches_nothing_is_an_error(matrix_binary, capsys):
    """A misspelled `--only` ran nothing, printed 0/0 and exited 0."""
    binary = str(matrix_binary())
    with pytest.raises(SystemExit, match="no-such-case"):
        feature_matrix.main(["--bin", binary, "--only", "no-such-case"])
    assert "features passed" not in capsys.readouterr().out


def test_a_matrix_filter_that_matches_one_case_runs_it(monkeypatch, capsys):
    monkeypatch.setattr(feature_matrix, "launcher_case", lambda _binary, _timeout: feature_matrix.Outcome(
        feature_matrix.Case("install", "launcher", ["version"]), True, "", 0.0))
    monkeypatch.setattr(feature_matrix, "discover", lambda _binary: feature_matrix.Targets("1", "Holiday"))
    assert feature_matrix.main(["--bin", "photoctl", "--only", "launcher ignores the current directory"]) == 0
    assert "1/1 features passed" in capsys.readouterr().out


def test_every_matrix_case_that_expects_success_is_read_only():
    """The matrix runs against a real library, so it must never write to it."""
    from photoctl.capability_policy import WRITE_VERBS

    for case in feature_matrix.cases("1", "Holiday", "Trips", "A/L0/001", "cloud-1"):
        if case.expect_exit == 0 and case.argv:
            assert case.argv[0] not in WRITE_VERBS, case.name


def test_no_two_matrix_cases_share_a_name():
    """`--only` picks cases by name, so a shared name runs both or neither."""
    names = [case.name for case in feature_matrix.cases("1", "Holiday", "Trips", "A/L0/001", "cloud-1")]
    assert len(names) == len(set(names))
