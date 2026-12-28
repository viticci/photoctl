"""`photoctl edit`: the switch, the command line, and the MCP tools."""

from __future__ import annotations

import base64
import json
import re

import pytest

from photoctl.cli import main
from photoctl.edit import AREA_KINDS, CROP_NAMES, SLIDERS, editing_on, parse_aspect, set_editing
from photoctl.mcp.catalog import TOOLS, available_tools
from photoctl.mcp.edit import edit_result
from photoctl.mcp.jsonrpc import JsonRpcError
from photoctl.mcp.schema import validate_arguments
from photoctl.paths import support_dir
from tests.fakes import FakeCapabilityHost

LAYERS = [{"name": "sky", "areas": [{"kind": "sky"}], "settings": {"exposure": -0.5}}]
JPEG = b"\xff\xd8\xff\xe0not a real picture"


@pytest.fixture
def host(monkeypatch):
    def answer(request):
        saved = request["action"] in {"apply", "undo", "revert"}
        reply = {
            "status": "ok", "protocolVersion": request["protocolVersion"], "id": 42, "localIdentifier": "A/L0/001",
            "action": request["action"], "edit": "photoctl", "settings": request.get("settings", {}),
            "layers": [{"name": "sky", "amount": 100, "settings": {"exposure": -0.5}}],
            "earlierVersions": 0, "saved": saved,
        }
        if request["action"] == "preview":
            reply["previewBase64"] = base64.b64encode(JPEG).decode()
            reply["draft"] = "1a2b"
            if "highlight" in request:
                reply["coverage"] = 0.25
                reply["layers"][0]["areas"] = [{"kind": "sky"}]
        return {**reply, **fake.reply}

    with FakeCapabilityHost(answer) as fake:
        fake.reply = {}
        fake.install(monkeypatch)
        yield fake


def test_the_sliders_match_the_host(repo_root):
    source = (repo_root / "native/Sources/PhotoCTLCore/Editing.swift").read_text()
    ranges = {
        name: (float(low), float(high))
        for name, low, high in re.findall(r'"(\w+)": (-?[\d.]+)\.\.\.(\d+)', source)
    }
    assert {item.name: (item.low, item.high) for item in SLIDERS} == {
        name: value for name, value in ranges.items() if name not in CROP_NAMES
    }
    assert set(CROP_NAMES) <= set(ranges)


def test_the_area_kinds_match_the_host(repo_root):
    source = (repo_root / "native/Sources/PhotoCTLCore/EditLayers.swift").read_text()
    cases = re.findall(r"^        case ([\w, ]+)$", source.split("var isFound")[0], re.MULTILINE)
    assert {name for line in cases for name in line.split(", ")} == set(AREA_KINDS)


def test_editing_is_off_until_turned_on(capsys):
    assert not editing_on()
    assert main(["edit", "on", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"editing": True}
    assert main(["edit", "on"]) == 0
    assert editing_on()
    assert main(["edit", "off"]) == 0
    assert not editing_on()


def test_a_symlink_does_not_turn_editing_on(tmp_path):
    (tmp_path / "file").touch()
    (support_dir() / "editing-enabled").symlink_to(tmp_path / "file")
    assert not editing_on()


def test_apply_sends_only_the_sliders_given(host):
    assert main(["edit", "apply", "42", "--warmth", "-5", "--crop", "4:5", "--crop-scale", "0.9", "--crop-center", "0.5,0.4", "--json"]) == 0
    request = host.requests[-1]
    assert request["operation"] == "edit"
    assert request["action"] == "apply"
    assert request["allowNetwork"] is False
    assert request["settings"] == {"warmth": -5, "cropAspect": 0.8, "cropScale": 0.9, "cropX": 0.5, "cropY": 0.4}


def test_preview_writes_the_jpeg(host, tmp_path):
    out = tmp_path / "new" / "42.jpeg"
    assert main(["edit", "preview", "42", "--exposure", "0.5", "--out", str(out)]) == 0
    assert out.read_bytes() == JPEG


def test_layers_come_from_the_command_line_or_a_file(host, tmp_path, capsys):
    out = str(tmp_path / "42.jpeg")
    file = tmp_path / "layers.json"
    file.write_text(json.dumps(LAYERS))
    for given in (json.dumps(LAYERS), json.dumps(LAYERS[0]), f"@{file}"):
        assert main(["edit", "preview", "42", "--layers", given, "--out", out, "--highlight", "sky", "--uncropped"]) == 0
        request = host.requests[-1]
        assert request["layers"] == LAYERS
        assert request["highlight"] == "sky"
        assert request["uncropped"] is True
    printed = capsys.readouterr().out
    assert "layer sky\texposure -0.5" in printed
    assert "25.0% of the photo" in printed
    assert "draft\t1a2b" in printed
    assert main(["edit", "apply", "42", "--draft", "1a2b"]) == 0
    assert host.requests[-1]["draft"] == "1a2b"
    assert "layers" not in host.requests[-1]


@pytest.mark.parametrize(
    "argv",
    [
        ["edit", "apply"],
        ["edit", "apply", "42", "--layers", "sky"],
        ["edit", "apply", "42", "--layers", "[1]"],
        ["edit", "apply", "42", "--layers", "@/no/such/file"],
        ["edit", "apply", "42", "--draft", "1a", "--fresh"],
        ["edit", "apply", "42", "--draft", "1a", "--highlight", "sky"],
        ["edit", "undo", "42", "--draft", "1a"],
        ["edit", "preview", "42"],
        ["edit", "on", "42"],
        ["edit", "undo", "42", "--warmth", "5"],
        ["edit", "apply", "42", "--out", "x.jpeg"],
        ["edit", "apply", "42", "--crop", "1,2"],
        ["edit", "apply", "42", "--crop-to", "0,0,1"],
        ["edit", "apply", "42", "--crop-to", "0,0,1,2"],
        ["edit", "apply", "42", "--neutral", "x,y"],
        ["edit", "undo", "42", "--neutral", "0.5,0.5"],
        ["edit", "apply", "42", "--crop", "4:5", "--compare"],
        ["edit", "preview", "42", "--out", "x.jpeg", "--compare", "--zoom", "0.5,0.5"],
        ["edit", "apply", "42", "--warmth", "5", "--zoom", "0.5,0.5"],
    ],
)
def test_a_wrong_command_line_never_reaches_the_host(argv, host):
    assert main(argv) == 2
    assert host.requests == []


def test_the_command_line_takes_a_crop_box_and_a_neutral_point(host, capsys):
    host.reply = {"croppedSize": [900, 1200], "kept": 0.2}
    assert main(["edit", "apply", "42", "--crop", "3:4", "--crop-to", "0.1,0.2,0.3,0.4", "--neutral", "0.5,0.6"]) == 0
    request = host.requests[-1]
    assert (request["cropTo"], request["neutral"]) == ([0.1, 0.2, 0.3, 0.4], [0.5, 0.6])
    assert "too small to print" in capsys.readouterr().out


def test_an_agent_points_at_something_white(host):
    schema = next(tool.input_schema for tool in TOOLS if tool.name == "photoctl_edit_preview")
    edit_result("preview", validate_arguments(schema, {"asset_id": "42", "settings": {"neutral": [0.5, 0.6], "exposure": 0.2}}))
    assert host.requests[-1]["neutral"] == [0.5, 0.6]
    assert host.requests[-1]["settings"] == {"exposure": 0.2}


def test_a_crop_is_a_shape():
    assert [parse_aspect(text) for text in ("original", "1:1", "4:5", "16:10")] == [0, 1, 0.8, 1.6]
    for wrong in ("", "4", "4:0", "a:b", "1:20", "1:2:3", "nan:1", "square"):
        with pytest.raises(ValueError):
            parse_aspect(wrong)


def test_an_agent_says_what_a_crop_must_hold_and_reads_what_it_keeps(host):
    host.reply = {"croppedSize": [2268, 4032], "kept": 0.5625, "cropBox": [0.1, 0, 0.56, 1]}
    schema = next(tool.input_schema for tool in TOOLS if tool.name == "photoctl_edit_preview")
    settings = {"cropAspect": "9:16", "cropTo": [0.2, 0.1, 0.4, 0.8]}
    result = edit_result("preview", validate_arguments(schema, {"asset_id": "42", "settings": settings, "compare": True}))["result"]
    assert host.requests[-1]["settings"] == {"cropAspect": 0.5625}
    assert host.requests[-1]["cropTo"] == [0.2, 0.1, 0.4, 0.8]
    assert host.requests[-1]["compare"] is True
    assert result["settings"] == {"cropAspect": "9:16"}
    # Nothing talks an agent out of a large crop, as long as it prints.
    assert result["cropped"] == {"size": "2268x4032", "keeps": 0.56, "box": [0.1, 0, 0.56, 1]}
    host.reply = {"croppedSize": [1200, 1500], "kept": 0.1, "cropCutsArea": True, "settings": {"cropScale": 0.3, "exposure": 1}}
    result = edit_result("preview", {"asset_id": "42", "settings": {"cropTo": [0, 0.4, 1, 0.2]}})["result"]
    assert "cannot hold" in result["cropped"]["note"] and "too small to print" in result["cropped"]["note"]
    assert result["settings"] == {"exposure": 1}
    # The bottom fifth cannot go while the photo keeps its shape.
    host.reply = {}
    result = edit_result("preview", {"asset_id": "42", "settings": {"cropTo": [0, 0, 1, 0.8]}})["result"]
    assert result["cropped"].keys() == {"note"} and "another cropAspect" in result["cropped"]["note"]
    assert "cropped" not in edit_result("preview", {"asset_id": "42", "settings": {"cropTo": [0, 0, 1, 1]}})["result"]
    sent = len(host.requests)
    wrong = edit_result("preview", {"asset_id": "42", "settings": {"cropAspect": "square"}})
    assert wrong["succeeded"] is False and "WIDTH:HEIGHT" in wrong["result"]["message"]
    assert len(host.requests) == sent


def test_the_edit_tools_are_listed_only_while_editing_is_on():
    edits = {tool.name for tool in TOOLS if tool.editing}
    assert edits == {"photoctl_edit_preview", "photoctl_edit_apply", "photoctl_edit_undo", "photoctl_mark"}
    assert not edits & {tool.name for tool in available_tools()}
    set_editing(True)
    assert edits <= {tool.name for tool in available_tools()}


def test_the_preview_tool_returns_an_image(host):
    envelope = edit_result("preview", {"asset_id": "42", "settings": {"shadows": 20}})
    assert envelope["succeeded"]
    assert envelope["result"] == {
        "draft": "1a2b", "settings": {"shadows": 20}, "layers": [{"name": "sky", "settings": {"exposure": -0.5}}]
    }
    assert base64.b64decode(envelope["_content"][0]["data"]) == JPEG
    assert host.requests[-1]["settings"] == {"shadows": 20}


def test_only_edit_preview_takes_zoom(capsys):
    """The commands that list photos offered it, and the host then refused it."""
    for command in (["show", "42"], ["search", "dog"], ["recent"]):
        assert main([*command, "--images", "--zoom", "0.5,0.5"]) == 2
        assert "--zoom" in capsys.readouterr().err


def test_the_tools_download_only_when_told_to(host):
    for action, arguments in (("preview", {}), ("apply", {"draft": "1a2b"}), ("undo", {})):
        edit_result(action, {"asset_id": "42", **arguments})
        edit_result(action, {"asset_id": "42", "icloud": True, **arguments})
        assert [bool(request.get("allowNetwork")) for request in host.requests[-2:]] == [False, True]


def test_the_preview_tool_can_zoom(host):
    edit_result("preview", {"asset_id": "42", "zoomX": 0.25, "zoomY": 0.75})
    assert host.requests[-1]["zoom"] == [0.25, 0.75]
    edit_result("preview", {"asset_id": "42"})
    assert "zoom" not in host.requests[-1]


def test_the_preview_tool_takes_layers_and_returns_a_draft(host):
    schema = next(tool.input_schema for tool in TOOLS if tool.name == "photoctl_edit_preview")
    arguments = validate_arguments(schema, {"asset_id": "42", "layers": LAYERS, "highlight": "sky"})
    envelope = edit_result("preview", arguments)
    assert host.requests[-1]["layers"] == LAYERS
    # Only the layer that was asked about, not every setting again.
    assert envelope["result"] == {"draft": "1a2b", "coverage": 0.25, "areas": [{"kind": "sky"}]}


def test_a_first_preview_lists_the_ready_layers(host, tmp_path, capsys):
    ready = [
        {"name": "sky", "areas": [{"kind": "sky"}], "coverage": 0.48, "middle": [0.5, 0.2]},
        {"name": "person 1", "areas": [{"kind": "person"}], "coverage": 0.16, "middle": [0.2, 0.7]},
        {"name": "hair", "areas": [{"kind": "hair"}], "coverage": 0.004, "middle": [0.5, 0.5]},
        {"name": "background", "areas": [{"kind": "subject", "invert": True}], "coverage": 0.8},
    ]
    host.reply = {"ready": ready, "layers": []}
    result = edit_result("preview", {"asset_id": "42"})["result"]
    assert result == {
        "draft": "1a2b",
        "readyLayers": {"sky": "48% top", "person 1": "16% bottom left", "hair": "under 1% center", "background": "80%"},
    }
    assert main(["edit", "preview", "42", "--out", str(tmp_path / "42.jpeg")]) == 0
    assert "ready layer sky\t48% top" in capsys.readouterr().out
    schema = next(tool.input_schema for tool in TOOLS if tool.name == "photoctl_edit_preview")
    validate_arguments(schema, {"asset_id": "42", "draft": "1a2b", "layers": [{"name": "sky", "settings": {"exposure": -0.3}}]})


def test_a_preview_says_which_skin_looks_wrong_and_what_to_add(host):
    host.reply = {"layers": [], "skin": [
        {"name": "face 2", "at": [0.7, 0.5], "looks": "pink", "add": {"warmth": 8, "tint": -12}},
        {"at": [0.1, 0.9], "looks": "red, in colored light"},
    ]}
    assert edit_result("preview", {"asset_id": "42"})["result"]["skin"] == {
        "face 2": "pink; add tint -12, warmth +8", "face at bottom left": "red, in colored light",
    }
    host.reply = {"layers": []}
    assert "skin" not in edit_result("preview", {"asset_id": "42"})["result"]


def test_a_preview_says_what_a_new_layer_covers_and_how_many_faces_it_shows(host, tmp_path, capsys):
    layer = {"name": "blinds", "settings": {"exposure": -0.3}, "amount": 100}
    host.reply = {"layers": [{**layer, "coverage": 0.004}, {**layer, "name": "sky"}], "facesShown": "4 of 6 faces enlarged"}
    result = edit_result("preview", {"asset_id": "42", "draft": "1a2b"})["result"]
    assert result["layers"][0]["covers"] == "under 1%" and "covers" not in result["layers"][1]
    assert result["faces"] == "4 of 6 faces enlarged"
    assert main(["edit", "preview", "42", "--out", str(tmp_path / "42.jpeg")]) == 0
    out = capsys.readouterr().out
    assert "covers under 1%" in out and "4 of 6 faces enlarged" in out


def test_a_first_preview_says_how_to_level_the_photo(host, tmp_path, capsys):
    host.reply = {"levelBy": -1.4, "ready": [], "layers": []}
    assert edit_result("preview", {"asset_id": "42"})["result"]["tilted"] == "straighten -1.4 looks level"
    assert main(["edit", "preview", "42", "--out", str(tmp_path / "42.jpeg")]) == 0
    assert "--straighten -1.4 looks level" in capsys.readouterr().out
    host.reply = {"layers": []}
    assert "tilted" not in edit_result("preview", {"asset_id": "42"})["result"]


def test_a_preview_says_where_the_edit_burnt_out(host):
    host.reply = {"burntOut": 0.004, "burntOutAt": [0.3, 0.8], "layers": []}
    assert edit_result("preview", {"asset_id": "42"})["result"]["burntOut"] == "under 1% bottom left"
    host.reply = {"layers": []}
    assert "burntOut" not in edit_result("preview", {"asset_id": "42"})["result"]


def test_the_apply_tool_takes_the_draft_that_was_seen(host):
    schema = next(tool.input_schema for tool in TOOLS if tool.name == "photoctl_edit_apply")
    assert edit_result("apply", validate_arguments(schema, {"asset_id": "42", "draft": "1a2b"}))["result"] == {"saved": True}
    assert host.requests[-1]["draft"] == "1a2b"
    for arguments in ({"asset_id": "42"}, {"asset_id": "42", "draft": "1a2b", "settings": {"exposure": 1}}):
        with pytest.raises(JsonRpcError):
            validate_arguments(schema, arguments)


@pytest.mark.parametrize(
    ("arguments", "draft"),
    [
        # A first look starts at what is saved.
        ({}, None),
        ({"width": 1024}, None),
        ({"fresh": True, "settings": {"shadows": 5}}, None),
        ({"settings": {"shadows": 5}}, "latest"),
        ({"highlight": "sky"}, "latest"),
        ({"zoomX": 0.5}, "latest"),
        ({"draft": "1a2b", "settings": {"shadows": 5}}, "1a2b"),
    ],
)
def test_a_preview_goes_on_from_the_last_one(arguments, draft, host):
    edit_result("preview", {"asset_id": "42", **arguments})
    assert host.requests[-1].get("draft") == draft


def test_a_fresh_look_names_the_draft_it_leaves_behind(host, capsys, tmp_path):
    """An agent that looked again lost its layers with the next change, and was not told."""
    assert "note" not in edit_result("preview", {"asset_id": "42"})["result"]
    host.reply = {"unsavedDraft": "3c4d"}
    answer = edit_result("preview", {"asset_id": "42"})["result"]
    assert answer["draft"] == "1a2b" and "3c4d" in answer["note"]
    assert main(["edit", "preview", "42", "--out", str(tmp_path / "a.jpg")]) == 0
    assert "draft 3c4d" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("layer", "message"),
    [
        ({}, "layers[0].name"),
        ({"name": "a", "area": []}, "layers[0].area"),
        ({"name": "a", "areas": [{"kind": "moon"}]}, "layers[0].areas[0].kind"),
        ({"name": "a", "areas": [{"kind": "object", "points": [[0.5]]}]}, "layers[0].areas[0].points[0]"),
        ({"name": "a", "settings": {"straighten": 1}}, "layers[0].settings.straighten"),
        ({"name": "a", "settings": {"exposure": 9}}, "layers[0].settings.exposure"),
        ({"name": "a", "settings": [1]}, "layers[0].settings"),
    ],
)
def test_a_wrong_layer_is_named(layer, message):
    schema = next(tool.input_schema for tool in TOOLS if tool.name == "photoctl_edit_preview")
    with pytest.raises(JsonRpcError) as error:
        validate_arguments(schema, {"asset_id": "42", "layers": [layer]})
    assert message in str(error.value)


def test_the_preview_tool_names_every_slider_and_crop_value():
    """The text explains the settings, so nothing may be missing from it."""
    text = next(tool for tool in TOOLS if tool.name == "photoctl_edit_preview").descriptor()["inputSchema"]["properties"]["settings"]
    for name in (*(slider.name for slider in SLIDERS), "cropAspect", "cropTo", "neutral"):
        assert name in text["description"]


def test_undo_can_go_back_to_the_original(host):
    edit_result("undo", {"asset_id": "42"})
    edit_result("undo", {"asset_id": "42", "original": True})
    assert [request["action"] for request in host.requests] == ["undo", "revert"]
    assert "settings" not in host.requests[-1]


def test_a_refusal_reaches_the_agent(monkeypatch):
    refusal = {"status": "error", "protocolVersion": 2, "code": "edited_elsewhere", "message": "no"}
    with FakeCapabilityHost(lambda _request: refusal) as fake:
        fake.install(monkeypatch)
        envelope = edit_result("apply", {"asset_id": "42", "settings": {"exposure": 1}})
    assert envelope["succeeded"] is False
    assert envelope["result"]["code"] == "edited_elsewhere"
