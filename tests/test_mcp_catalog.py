"""The MCP tool catalog: the names, the argv each tool builds, and the
promise that every argument a schema advertises is one the CLI accepts.
"""

from __future__ import annotations

import json
import os

import pytest

from photoctl import preferences
from photoctl.cli import build_parser, main
from photoctl.commands import normalize_negative_values
from photoctl.mcp.lean import result_text
from photoctl.mcp.catalog import MCP_TOOL_NAMES, TOOLS, TOOLS_BY_NAME, argv_for
from photoctl.mcp.executor import _force_json


@pytest.fixture(autouse=True)
def tmp_is_an_export_folder():
    """The sample arguments export into /tmp; each test has its own config."""
    preferences.set_export_folders(["/tmp"])


EXPECTED_TOOLS = (
    "photoctl_doctor",
    "photoctl_capabilities",
    "photoctl_albums",
    "photoctl_folders",
    "photoctl_show",
    "photoctl_recent",
    "photoctl_search",
    "photoctl_info",
    "photoctl_lookup",
    "photoctl_preview",
    "photoctl_resources",
    "photoctl_favorites",
    "photoctl_selection",
    "photoctl_duplicates",
    "photoctl_export",
    "photoctl_match",
    "photoctl_stats",
    "photoctl_run",
)


def test_catalog_names_are_stable():
    assert MCP_TOOL_NAMES == EXPECTED_TOOLS
    assert [tool.name for tool in TOOLS] == list(EXPECTED_TOOLS)
    assert set(TOOLS_BY_NAME) == set(EXPECTED_TOOLS)


def test_photoctl_run_allowlist_and_forced_json():
    assert argv_for("photoctl_run", {"args": ["stats"]}) == ["stats"]
    assert argv_for("photoctl_run", {"args": ["doctor", "--for-agent"]}) == ["doctor", "--for-agent"]
    forced = _force_json(["albums", "--kind", "user"])
    assert "--json" in forced
    assert "--no-color" in forced
    assert forced[0] == "albums"


def test_dedicated_tools_emit_json_ready_argv():
    assert argv_for("photoctl_doctor", {}) == ["doctor", "--for-agent"]
    assert argv_for("photoctl_show", {"asset_id": "42"}) == ["show", "--", "42"]
    assert argv_for("photoctl_recent", {"since": "2026-09-17", "until": "2026-09-17", "limit": 20, "offset": 5}) == [
        "recent",
        "--limit",
        "20",
        "--offset",
        "5",
        "--since",
        "2026-09-17",
        "--until",
        "2026-09-17",
    ]
    assert argv_for("photoctl_folders", {"name": "Travel", "limit": 7}) == ["folders", "--name=Travel", "--limit", "7"]
    assert argv_for("photoctl_resources", {"asset_id": "42"}) == ["resources", "--", "42"]


# --- a schema may only advertise what the CLI accepts ---------------------

#: One valid value per advertised argument, so a failure is about the
#: flag existing rather than about the value being wrong.
SAMPLE = {
    "type": "photo",
    "limit": 5,
    "offset": 1,
    "since": "2020-01-01",
    "until": "2020-12-31",
    "days": 7,
    "album": "Holiday",
    "album_id": "42",
    "favorites": True,
    "near": "41.9,12.5",
    "radius": 2.5,
    "query": "beach",
    "kind": "user",
    "asset_id": "42",
    "folder": "Travel",
    "id": "4081",
    "name": "Travel",
    "subtype": "screenshot",
    "sort": "added",
    "cursor": "start",
    "added_since": "2026-09-19",
    "added_until": "2026-09-26",
    "keyword": "travel",
    "text_in_image": "invoice",
    "label": "dog",
    "unedited": True,
    "icloud": True,
    "asset_ids": ["42", "43"],
    "width": 512,
    "destination": "/tmp/photoctl-out",
    "resources": ["original", "live"],
    "verify": True,
    # The server stores the file and passes its path on.
    "file": "/tmp/photo.jpg",
    "full": True,
}

ADVERTISED = [
    (spec.name, name)
    for spec in TOOLS
    if spec.name != "photoctl_run" and spec.argv is not None
    for name in spec.input_schema["properties"]
]


@pytest.mark.parametrize("tool,argument", ADVERTISED, ids=lambda item: str(item))
def test_every_advertised_argument_is_one_the_cli_accepts(tool, argument):
    """A property with no flag behind it is not a nicety, it is a trap.

    `photoctl_recent` advertised album, album_id, near and radius, and
    `photoctl_favorites` those plus the date bounds. Every one of them
    came back `exit 2, unrecognized arguments` from the verb the tool
    runs. An agent reads the schema and believes it.
    """
    spec = TOOLS_BY_NAME[tool]
    arguments = {name: SAMPLE[name] for name in spec.input_schema.get("required", [])}
    arguments[argument] = SAMPLE[argument]
    argv = spec.argv(arguments)
    build_parser().parse_args(normalize_negative_values(["--json", *argv]))


@pytest.mark.parametrize("argument", ["album", "album_id", "near", "radius"])
def test_recent_does_not_advertise_a_search_only_filter(argument):
    assert argument not in TOOLS_BY_NAME["photoctl_recent"].input_schema["properties"]


@pytest.mark.parametrize(
    "argument", ["album", "album_id", "near", "radius", "since", "until", "days"]
)
def test_favorites_does_not_advertise_a_filter_its_parser_has_never_had(argument):
    assert argument not in TOOLS_BY_NAME["photoctl_favorites"].input_schema["properties"]


def test_search_still_advertises_the_filters_it_really_has():
    properties = TOOLS_BY_NAME["photoctl_search"].input_schema["properties"]
    for argument in ("query", "album", "album_id", "near", "radius", "since", "until", "days"):
        assert argument in properties


# --- search text is text --------------------------------------------------


def test_search_text_comes_last_so_the_flags_stay_flags():
    assert argv_for("photoctl_search", {"query": "beach", "limit": 5, "since": "2020-01-01"}) == [
        "search",
        "--limit",
        "5",
        "--cursor",
        "start",
        "--since",
        "2020-01-01",
        "--",
        "beach",
    ]


def test_a_search_without_text_sends_no_separator():
    assert argv_for("photoctl_search", {"limit": 5}) == ["search", "--limit", "5", "--cursor", "start"]


@pytest.mark.parametrize("text", ["--hidden", "-1", "--limit", "--", "--json"])
def test_text_that_spells_a_flag_is_still_text(text):
    argv = argv_for("photoctl_search", {"query": text})
    assert argv == ["search", "--cursor", "start", "--", text]
    build_parser().parse_args(normalize_negative_values(["--json", *argv]))


# --- paging ----------------------------------------------------------------


@pytest.mark.parametrize("tool", ["photoctl_recent", "photoctl_search", "photoctl_favorites"])
def test_a_list_tool_reads_by_cursor_unless_asked_for_an_offset(tool):
    """Every answer then says whether more is left and how to get it."""
    assert argv_for(tool, {})[-2:] == ["--cursor", "start"]
    assert "--cursor" in argv_for(tool, {"cursor": "abc.def"})
    assert argv_for(tool, {"cursor": "abc.def"})[-1] == "abc.def"
    with_offset = argv_for(tool, {"offset": 3})
    assert "--cursor" not in with_offset
    assert with_offset[-2:] == ["--offset", "3"]


def test_lookup_sends_its_ids_after_a_separator():
    assert argv_for("photoctl_lookup", {"asset_ids": ["42", "-7"]}) == ["lookup", "--", "42", "-7"]


def test_a_zero_offset_keeps_the_cursor():
    """Clients fill in `offset: 0`; it must not end the walk silently."""
    assert argv_for("photoctl_recent", {"offset": 0})[-2:] == ["--cursor", "start"]
    assert argv_for("photoctl_recent", {"offset": 0, "cursor": "eyJ.x"})[-2:] == ["--cursor", "eyJ.x"]
    with pytest.raises(ValueError, match="not both"):
        argv_for("photoctl_recent", {"offset": 3, "cursor": "eyJ.x"})


@pytest.mark.parametrize(
    "tool,arguments",
    [
        ("photoctl_search", {"album": "-Archive"}),
        ("photoctl_search", {"keyword": "-draft"}),
        ("photoctl_search", {"text_in_image": "--force"}),
        ("photoctl_search", {"label": "-x"}),
        ("photoctl_folders", {"folder": "-Old"}),
        ("photoctl_folders", {"name": "-Old"}),
        ("photoctl_show", {"asset_id": "--help"}),
        ("photoctl_duplicates", {"album": "-Archive"}),
    ],
)
def test_a_value_that_starts_with_a_dash_stays_a_value(tool, arguments):
    argv = argv_for(tool, arguments)
    parsed = build_parser().parse_args(normalize_negative_values(["--json", *argv]))
    values = {str(value) for value in vars(parsed).values()}
    assert set(arguments.values()) <= values


def test_export_needs_an_absolute_folder():
    assert argv_for("photoctl_export", {"asset_id": "42", "destination": "/tmp/x"}) == [
        "export",
        f"--out={os.path.realpath('/tmp/x')}",
        "--icloud",
        "--",
        "42",
    ]
    with pytest.raises(ValueError, match="absolute"):
        argv_for("photoctl_export", {"asset_id": "42", "destination": "Desktop"})


def test_export_accepts_the_default_folder_as_the_docs_write_it(monkeypatch):
    monkeypatch.setattr(preferences, "export_folders", lambda: ["~/Pictures/PhotoCTL"])
    argv = argv_for("photoctl_export", {"asset_id": "42", "destination": "~/Pictures/PhotoCTL"})
    assert argv[1] == f"--out={os.path.realpath(os.path.expanduser('~/Pictures/PhotoCTL'))}"


def test_export_stays_inside_the_folders_the_user_allowed(tmp_path):
    """An AI app, or anyone with the remote token, chose any folder this
    Mac's user can write to: a synced folder, a public one, home itself."""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    (tmp_path / "elsewhere").mkdir()
    (allowed / "link").symlink_to(tmp_path / "elsewhere")
    preferences.set_export_folders([str(allowed)])
    inside = argv_for("photoctl_export", {"asset_id": "42", "destination": str(allowed / "new/sub")})
    assert inside[1] == f"--out={os.path.realpath(allowed / 'new/sub')}"
    for destination in (tmp_path / "elsewhere", allowed / "../elsewhere", allowed / "link/x", "/Users"):
        with pytest.raises(ValueError, match="outside the folders"):
            argv_for("photoctl_export", {"asset_id": "42", "destination": str(destination)})


def test_export_folders_are_changed_by_the_user_not_by_a_tool(tmp_path, capsys):
    target = tmp_path / "Exports"
    assert main(["mcp", "export-folders", "add", str(target), "--json"]) == 0
    assert os.path.realpath(target) in json.loads(capsys.readouterr().out)["folders"]
    assert main(["mcp", "export-folders", "remove", "/tmp", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["folders"] == [os.path.realpath(target)]
    with pytest.raises(ValueError, match="refuses"):
        argv_for("photoctl_run", {"args": ["mcp", "export-folders", "add", "/"]})


def test_raw_is_the_default_subtype_only_when_the_user_says_so(capsys):
    def subtype(**arguments):
        argv = argv_for("photoctl_search", arguments)
        return argv[argv.index("--subtype") + 1] if "--subtype" in argv else None

    def told():
        return TOOLS_BY_NAME["photoctl_search"].descriptor()["inputSchema"]["properties"]["subtype"].get("default")

    assert subtype() is told() is None
    assert main(["mcp", "raw-default", "on"]) == 0
    assert "RAW" in capsys.readouterr().out
    assert subtype() == subtype(type="photo") == told() == "raw"
    page = {"tool": "photoctl_search", "succeeded": True, "result": {"items": []}, "stderr": "", "stdout": ""}
    assert "set by the user" in json.loads(result_text(page, {}))["filter"]
    # An app that fills in the default it was shown is told as well.
    assert "set by the user" in json.loads(result_text(page, {"subtype": "raw"}))["filter"]
    assert "filter" not in json.loads(result_text(page, {"subtype": "any"}))
    assert subtype(subtype="screenshot") == "screenshot"
    assert subtype(subtype="any") is subtype(type="video") is None
    with pytest.raises(ValueError, match="refuses"):
        argv_for("photoctl_run", {"args": ["mcp", "raw-default", "off"]})
    assert main(["mcp", "raw-default", "off", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["rawDefault"] is False
    assert subtype() is None
    assert "filter" not in json.loads(result_text(page, {}))


def test_any_subtype_is_no_filter_in_every_list():
    for tool in ("photoctl_search", "photoctl_recent", "photoctl_favorites"):
        assert "--subtype" not in argv_for(tool, {"subtype": "any"})


def test_only_the_user_lets_a_search_download_what_nobody_named(capsys):
    def downloads(**arguments):
        return "--icloud" in argv_for("photoctl_search", arguments)

    assert not downloads(text_in_image="invoice") and not downloads(label="dog")
    assert downloads(label="dog", icloud=True)
    with pytest.raises(ValueError, match="refuses"):
        argv_for("photoctl_run", {"args": ["mcp", "icloud-default", "on"]})
    assert main(["mcp", "icloud-default", "on"]) == 0
    assert "downloads images from iCloud" in capsys.readouterr().out
    assert downloads(text_in_image="invoice") and downloads(label="dog")
    assert not downloads(label="dog", icloud=False)
    assert not downloads(query="beach")  # reads no image
    assert main(["mcp", "icloud-default", "off", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["icloudDefault"] is False
    assert not downloads(label="dog")


def test_icloud_still_works_and_is_not_shown():
    for tool in ("photoctl_search", "photoctl_preview", "photoctl_export"):
        spec = TOOLS_BY_NAME[tool]
        assert "icloud" in spec.input_schema["properties"]
        assert "icloud" not in spec.descriptor()["inputSchema"]["properties"]
    export = {"asset_id": "42", "destination": "/tmp"}
    assert "--icloud" in argv_for("photoctl_export", export)
    assert "--icloud" not in argv_for("photoctl_export", {**export, "icloud": False})


def test_favorites_false_means_only_the_rest():
    """`favorites: false` was dropped, so favorites came back anyway."""

    for tool in ("photoctl_recent", "photoctl_search"):
        argv = argv_for(tool, {"favorites": False})
        assert "--no-favorite" in argv and "--favorites" not in argv
    # `favorites` lists favorites; the host refuses --no-favorite there.
    assert "favorites" not in TOOLS_BY_NAME["photoctl_favorites"].input_schema["properties"]


def test_the_run_tool_schema_states_its_real_limits():
    from photoctl.capability_policy import MAX_HOSTED_ARGS

    schema = TOOLS_BY_NAME["photoctl_run"].input_schema
    assert schema["required"] == ["args"]
    # The server adds --json, so this many items still fit the host's cap.
    assert schema["properties"]["args"]["maxItems"] == MAX_HOSTED_ARGS - 1
