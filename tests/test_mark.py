"""`photoctl mark`: photos collected in one of three albums for the user."""

from __future__ import annotations

import json
import re

import pytest

from photoctl.cli import main
from photoctl.mark import ALBUMS, MAX_MARK_PHOTOS
from photoctl.mcp.catalog import TOOLS_BY_NAME
from photoctl.mcp.edit import mark_result
from tests.fakes import FakeCapabilityHost


@pytest.fixture
def host(monkeypatch):
    def answer(request):
        ids = [int(item) for item in request["assets"]]
        return {
            "status": "ok", "protocolVersion": request["protocolVersion"], "album": ALBUMS[request["mark"]], "undone": request["undo"],
            "ids": [item for item in ids if item != 7], "favorites": [item for item in ids if item == 7], "count": 5, **fake.reply,
        }

    with FakeCapabilityHost(answer) as fake:
        fake.reply = {}
        fake.install(monkeypatch)
        yield fake


def test_the_albums_match_the_host(repo_root):
    source = (repo_root / "native/Sources/PhotoCTLCore/Marking.swift").read_text()
    assert dict(re.findall(r'case \.(\w+): "(.+)"', source)) == ALBUMS
    assert int(re.search(r"maxPhotos = (\d+)", source)[1]) == MAX_MARK_PHOTOS


def test_mark_says_what_went_in_and_that_nothing_was_deleted(host, capsys):
    assert main(["mark", "delete", "42", "7"]) == 0
    assert host.requests[-1]["mark"] == "delete"
    assert host.requests[-1]["assets"] == ["42", "7"]
    assert host.requests[-1]["undo"] is False
    out = capsys.readouterr().out
    assert "42\tin To Delete" in out
    assert "7\tleft alone: a favorite" in out
    assert "Nothing was deleted" in out
    assert main(["mark", "delete", "42", "--undo", "--json"]) == 0
    assert host.requests[-1]["undo"] is True
    assert json.loads(capsys.readouterr().out)["undone"] is True


def test_only_the_three_albums_can_be_filled(host, capsys):
    assert main(["mark", "best", "42"]) == 0
    out = capsys.readouterr().out
    assert "42\tin Best Photos" in out and "deleted" not in out
    assert main(["mark", "Holiday", "42"]) == 2
    assert len(host.requests) == 1
    listed = TOOLS_BY_NAME["photoctl_mark"].input_schema["properties"]["album"]
    assert listed["enum"] == ["To Delete", "Best Photos", "To Retouch"]


def test_too_many_photos_never_reach_the_host(host, capsys):
    assert main(["mark", "best", *["42"] * (MAX_MARK_PHOTOS + 1)]) == 2
    assert not host.requests


def test_an_agent_hears_which_favorites_stayed(host):
    result = mark_result({"album": "To Delete", "asset_ids": ["42", "7"]})["result"]
    assert result == {"marked": [42], "albumCount": 5, "favoritesLeftAlone": [7]}
    assert mark_result({"album": "To Retouch", "asset_ids": ["42"], "undo": True})["result"] == {"removed": [42], "albumCount": 5}
    assert host.requests[-1]["mark"] == "retouch"


def test_marking_waits_for_the_switch(host):
    host.reply = {"status": "error", "code": "editing_off", "message": "Editing is off."}
    failed = mark_result({"album": "To Delete", "asset_ids": ["42"]})
    assert failed["result"]["code"] == "editing_off"
    assert "marked" not in failed["result"]
