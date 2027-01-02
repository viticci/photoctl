"""The MCP surface added with the image, paging, and discovery work:
photoctl_preview returns a real image, a cursor page that does not fit is
asked for again rather than cut, and resources and prompts answer.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import struct

import pytest

from fakes import FakeCapabilityHost, ok_run
from photoctl import PROTOCOL_VERSION
from photoctl.mcp.discovery import RESOURCE_NOT_FOUND, get_prompt
from photoctl.mcp.executor import Executor
from photoctl.mcp.jsonrpc import INVALID_PARAMS, JsonRpcError
from photoctl.mcp.preview import jpeg_size
from photoctl.mcp.protocol import CLIENT_CAPABILITIES_META, MODERN_VERSION, PROTOCOL_VERSION_META
from photoctl.mcp.server import Dispatcher


def jpeg(width: int, height: int) -> bytes:
    """The smallest byte string `jpeg_size` reads: SOI, an APP0, a SOF0."""
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + b"\x00" * 9
    sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 17, 8, height, width, 3) + b"\x00" * 9
    return b"\xff\xd8" + app0 + sof0 + b"\xff\xd9"


ASSET = {
    "id": 42,
    "localIdentifier": "L/L0/001",
    "mediaType": "photo",
    "pixelWidth": 4032,
    "pixelHeight": 3024,
    "locallyAvailable": True,
}


def preview_host(*, preview: bytes = b"", preview_error=None, media_type="photo"):
    def handler(request):
        argv = request.get("argv") or []
        if "--images" in argv:
            return ok_run("", preview=preview, preview_error=preview_error)
        # The real host treats everything after `--` as an asset argument.
        separator = argv.index("--") if "--" in argv else len(argv)
        assert "--json" in argv[:separator]
        assert argv[separator + 1:] == ["42"]
        return ok_run(json.dumps({"asset": {**ASSET, "mediaType": media_type}, "albums": []}))

    return handler


def call(dispatcher: Dispatcher, name: str, arguments: dict) -> dict:
    reply = dispatcher.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    )
    return reply["result"] if "result" in reply else reply


def rpc(dispatcher: Dispatcher, method: str, params: dict | None = None) -> dict:
    return dispatcher.handle({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})


@pytest.fixture
def live_dispatcher():
    executor = Executor()
    yield Dispatcher(executor=executor)
    executor.close()


# --- photoctl_preview ---------------------------------------------------------


def test_jpeg_size_reads_the_frame_header():
    assert jpeg_size(jpeg(1024, 768)) == (1024, 768)
    assert jpeg_size(b"not a jpeg") is None


def test_a_preview_is_a_real_image_block_with_its_facts_beside_it(monkeypatch, live_dispatcher):
    image = jpeg(1024, 768)
    with FakeCapabilityHost(preview_host(preview=image)) as fake:
        fake.install(monkeypatch)
        result = call(live_dispatcher, "photoctl_preview", {"asset_id": "42", "width": 1024})
    block, text = result["content"]
    assert block == {"type": "image", "data": base64.b64encode(image).decode(), "mimeType": "image/jpeg"}
    # The JSON beside it never carries the image a second time.
    assert base64.b64encode(image).decode() not in text["text"]
    assert result["isError"] is False
    facts = result["structuredContent"]["result"]
    assert (facts["width"], facts["height"], facts["mimeType"]) == (1024, 768, "image/jpeg")
    assert facts["source"]["id"] == 42
    assert facts["kind"] == "image"
    assert "_content" not in result["structuredContent"]


def test_a_video_preview_says_it_is_a_frame(monkeypatch, live_dispatcher):
    with FakeCapabilityHost(preview_host(preview=jpeg(640, 360), media_type="video")) as fake:
        fake.install(monkeypatch)
        result = call(live_dispatcher, "photoctl_preview", {"asset_id": "42"})
    assert result["structuredContent"]["result"]["kind"] == "videoFrame"


def test_an_asset_only_in_icloud_says_why_and_how_instead_of_downloading(monkeypatch, live_dispatcher):
    reason = {"code": "preview_unavailable", "message": "The original is in iCloud, not on this Mac. Use --icloud to download it."}
    with FakeCapabilityHost(preview_host(preview_error=reason)) as fake:
        fake.install(monkeypatch)
        result = call(live_dispatcher, "photoctl_preview", {"asset_id": "42"})
        asked = [request["argv"] for request in fake.requests]
    assert result["isError"] is True
    assert [block["type"] for block in result["content"]] == ["text"]
    facts = result["structuredContent"]["result"]
    assert facts["available"] is False
    assert facts["retryWith"] == {"icloud": True}
    assert "Ask the user" in facts["note"]
    assert all("--icloud" not in argv for argv in asked)


# --- a cursor page that does not fit ------------------------------------------------


def test_an_oversized_cursor_page_is_asked_for_again_not_cut(monkeypatch, live_dispatcher):
    """Cutting rows off a page would leave its cursor pointing past them."""
    from photoctl.cli import build_parser

    parser = build_parser()

    def row(index):
        return {"id": index, "localIdentifier": "x" * 400, "creationDate": "2026-09-25T10:00:00+02:00"}

    def handler(request):
        limit = parser.parse_args(request["argv"]).limit
        page = {
            "items": [row(index) for index in range(limit)],
            "count": limit,
            "nextCursor": f"after-{limit}",
            "coverage": {"scanned": limit, "stoppedBy": "limit", "complete": False},
        }
        return ok_run(json.dumps(page))

    with FakeCapabilityHost(handler) as fake:
        fake.install(monkeypatch)
        result = call(live_dispatcher, "photoctl_recent", {"limit": 500})
        limits = [parser.parse_args(request["argv"]).limit for request in fake.requests]
    page = result["structuredContent"]["result"]
    assert limits[0] == 500
    assert len(limits) == 2 and limits[1] < 500
    assert page["nextCursor"] == f"after-{limits[1]}"
    assert len(page["items"]) == limits[1]
    assert "truncated" not in page


def test_a_shorter_page_that_is_still_too_big_is_asked_for_again(monkeypatch, live_dispatcher):
    """A read that reaches the end has no cursor. The shorter page has one, and can be too big with it."""
    from photoctl.cli import build_parser

    parser = build_parser()
    total = 173
    size = 0

    def handler(request):
        limit = parser.parse_args(request["argv"]).limit
        page = {"items": [{"id": index, "name": "x" * size} for index in range(min(limit, total))]}
        page["count"] = len(page["items"])
        page["coverage"] = {"complete": limit >= total}
        if limit < total:
            page["nextCursor"] = f"{'c' * 240}-{limit}"
        return ok_run(json.dumps(page))

    with FakeCapabilityHost(handler) as fake:
        fake.install(monkeypatch)
        for size in range(500, 600, 4):
            page = call(live_dispatcher, "photoctl_search", {"limit": 500})["structuredContent"]["result"]
            assert "truncated" not in page, f"cut with rows of {size} characters"
            assert page["nextCursor"].endswith(f"-{len(page['items'])}")


def test_a_host_that_ignores_the_limit_is_not_asked_forever(monkeypatch, live_dispatcher):
    """One worker runs every tool, so a loop that never ends blocks them all."""
    asked = []

    def handler(request):
        asked.append(request["argv"])
        assert len(asked) < 5, "still asking"
        return ok_run(json.dumps({"items": [{"id": index, "name": "x" * 500} for index in range(200)],
                                  "nextCursor": "after-200", "coverage": {"complete": False}}))

    with FakeCapabilityHost(handler) as fake:
        fake.install(monkeypatch)
        payload = call(live_dispatcher, "photoctl_search", {"limit": 500})["structuredContent"]
    # The cut page is still marked as cut, and carries no cursor that skips rows.
    assert payload["truncated"] and "nextCursor" not in payload["result"]


@pytest.mark.parametrize("limits", [["--limit", "100", "--limit", "500"],
                                    ["--limit=100", "--limit=500"]])
def test_repeated_limits_do_not_defeat_cursor_page_recovery(monkeypatch, live_dispatcher, limits):
    def handler(request):
        from photoctl.cli import build_parser

        limit = build_parser().parse_args(request["argv"]).limit
        return ok_run(json.dumps({
            "items": [{"id": index, "name": "x" * 400} for index in range(limit)],
            "count": limit,
            "nextCursor": f"after-{limit}",
            "coverage": {"complete": False},
        }))

    with FakeCapabilityHost(handler) as fake:
        fake.install(monkeypatch)
        result = call(live_dispatcher, "photoctl_run", {
            "args": ["recent", "--cursor", "start", *limits],
        })
    payload = result["structuredContent"]
    page = payload["result"]
    assert not payload["truncated"]
    assert page["nextCursor"] == f"after-{len(page['items'])}"


# --- selection ----------------------------------------------------------------------


def selection_host(total):
    """A host whose selection holds `total` items, paged the way the real one pages."""

    def handler(request):
        argv = request["argv"]
        flags = dict(zip(argv, argv[1:]))
        cursor = flags.get("--cursor")
        start = 0 if cursor in (None, "start") else int(cursor)
        end = min(total, start + int(flags.get("--limit", 500)))
        answer = {
            "items": [{"id": index, "name": "x" * 500} for index in range(start, end)],
            "count": end - start,
            "selected": total,
            "notInLibrary": [],
            "truncated": end < total,
        }
        if cursor is not None:
            answer["coverage"] = {"scanned": end - start, "complete": end == total}
            if end < total:
                answer["nextCursor"] = str(end)
        return ok_run(json.dumps(answer))

    return handler


def test_a_cut_selection_says_how_to_get_the_rest(monkeypatch, live_dispatcher):
    with FakeCapabilityHost(selection_host(1400)) as fake:
        fake.install(monkeypatch)
        plain = call(live_dispatcher, "photoctl_selection", {})["structuredContent"]["result"]
        run = call(live_dispatcher, "photoctl_run", {"args": ["selection"]})["structuredContent"]["result"]
    # The rows stay whole, as they always did.
    assert len(plain["items"]) == 500 and plain["truncated"] is True
    assert "500 of 1400" in plain["note"] and 'cursor "start"' in plain["note"]
    assert "--cursor start" in run["note"]

    with FakeCapabilityHost(selection_host(200)) as fake:
        fake.install(monkeypatch)
        whole = call(live_dispatcher, "photoctl_selection", {})["structuredContent"]["result"]
    assert len(whole["items"]) == 200 and "note" not in whole


def test_selection_pages_reach_every_item_once(monkeypatch, live_dispatcher):
    seen, arguments = [], {"cursor": "start", "limit": 500}
    with FakeCapabilityHost(selection_host(1400)) as fake:
        fake.install(monkeypatch)
        while arguments:
            payload = call(live_dispatcher, "photoctl_selection", arguments)["structuredContent"]
            page = payload["result"]
            assert not payload["truncated"]
            seen += [row["id"] for row in page["items"]]
            assert page["coverage"]["complete"] is ("nextCursor" not in page)
            arguments = {"cursor": page["nextCursor"]} if "nextCursor" in page else None
    assert seen == list(range(1400))


def test_a_cut_final_page_does_not_claim_complete_coverage():
    from photoctl.mcp.results import envelope

    payload = envelope(tool="photoctl_recent", exit_code=0, stderr="", duration_seconds=0,
                       stdout=json.dumps({"items": [{"name": "x" * 50_000}],
                                          "coverage": {"complete": True}}))
    assert payload["truncated"]
    assert payload["result"]["coverage"]["complete"] is False


# --- resources and prompts -------------------------------------------------------


def test_the_guide_is_readable_without_the_host(live_dispatcher):
    contents = rpc(live_dispatcher, "resources/read", {"uri": "photoctl://guide"})["result"]["contents"]
    assert contents[0]["mimeType"] == "text/markdown"
    assert "nextCursor" in contents[0]["text"]


def test_an_asset_resource_is_its_info_record(monkeypatch, live_dispatcher):
    detail = {**ASSET, "albums": [], "resources": [], "unsupported": []}
    with FakeCapabilityHost(lambda request: ok_run(json.dumps(detail))) as fake:
        fake.install(monkeypatch)
        contents = rpc(live_dispatcher, "resources/read", {"uri": "photoctl://asset/42"})["result"]["contents"]
        argv = fake.requests[-1]["argv"]
        assert argv[0] == "info" and "42" in argv
    assert json.loads(contents[0]["text"])["id"] == 42


def test_an_asset_preview_resource_is_a_blob(monkeypatch, live_dispatcher):
    image = jpeg(800, 600)
    with FakeCapabilityHost(preview_host(preview=image)) as fake:
        fake.install(monkeypatch)
        contents = rpc(live_dispatcher, "resources/read", {"uri": "photoctl://asset/42/preview"})["result"]["contents"]
    assert contents[0]["mimeType"] == "image/jpeg"
    assert base64.b64decode(contents[0]["blob"]) == image


def test_a_missing_asset_is_a_missing_resource(monkeypatch, live_dispatcher):
    error = {"status": "error", "code": "not_found", "message": "Unknown numeric id 9."}
    with FakeCapabilityHost(lambda request: ok_run("", exit_code=1, stderr=json.dumps(error))) as fake:
        fake.install(monkeypatch)
        reply = rpc(live_dispatcher, "resources/read", {"uri": "photoctl://asset/9"})
    assert reply["error"]["code"] == RESOURCE_NOT_FOUND


def test_an_unknown_resource_is_missing(live_dispatcher):
    assert rpc(live_dispatcher, "resources/read", {"uri": "photoctl://nope"})["error"]["code"] == RESOURCE_NOT_FOUND


def test_a_modern_read_uses_the_2026_not_found_code_and_is_not_cached(live_dispatcher):
    """2026-07-28 moved "not found" to -32602 and made a read cacheable."""
    meta = {PROTOCOL_VERSION_META: MODERN_VERSION, CLIENT_CAPABILITIES_META: {}}
    missing = rpc(live_dispatcher, "resources/read", {"uri": "photoctl://nope", "_meta": meta})
    assert missing["error"]["code"] == INVALID_PARAMS
    assert missing["error"]["message"] == "Resource not found: photoctl://nope"
    guide = rpc(live_dispatcher, "resources/read", {"uri": "photoctl://guide", "_meta": meta})["result"]
    assert (guide["ttlMs"], guide["cacheScope"]) == (0, "private")


def test_a_preview_uri_without_an_id_is_missing_without_asking_the_host(monkeypatch, live_dispatcher):
    with FakeCapabilityHost(lambda request: pytest.fail("the host must not be asked")) as fake:
        fake.install(monkeypatch)
        reply = rpc(live_dispatcher, "resources/read", {"uri": "photoctl://asset//preview"})
        assert fake.requests == []
    assert reply["error"]["code"] == RESOURCE_NOT_FOUND
    assert reply["error"]["message"] == "Resource not found: photoctl://asset//preview"


def test_the_recent_imports_prompt_names_a_real_date():
    prompt = get_prompt("recent-imports", {"days": "7"}, today=dt.date(2026, 9, 26))
    text = prompt["messages"][0]["content"]["text"]
    assert '"2026-09-19"' in text
    assert "sort \"added\"" in text


@pytest.mark.parametrize(
    "name,arguments",
    [
        ("find-text-in-screenshots", {}),
        ("recent-imports", {"days": "a week"}),
        # `days: 0` read as "7", and "²" passed isdigit, then int() raised.
        ("recent-imports", {"days": 0}),
        ("recent-imports", {"days": "²"}),
        ("nope", {}),
    ],
)
def test_a_prompt_with_bad_arguments_is_refused(name, arguments):
    with pytest.raises(JsonRpcError) as caught:
        get_prompt(name, arguments)
    assert caught.value.code == INVALID_PARAMS


def test_prompts_get_answers_through_the_dispatcher(live_dispatcher):
    reply = rpc(live_dispatcher, "prompts/get", {"name": "find-text-in-screenshots", "arguments": {"text": "invoice"}})
    message = reply["result"]["messages"][0]
    assert message["role"] == "user"
    assert "text_in_image" in message["content"]["text"]


def test_the_server_says_it_has_resources_and_prompts(live_dispatcher):
    reply = rpc(
        live_dispatcher,
        "initialize",
        {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
    )
    capabilities = reply["result"]["capabilities"]
    assert {"tools", "resources", "prompts"} <= set(capabilities)


# --- capabilities ----------------------------------------------------------------------


def test_capabilities_separate_unknown_here_from_not_public(monkeypatch):
    from photoctl import doctor

    monkeypatch.setattr(
        doctor,
        "host_status",
        lambda: {
            "available": True,
            "protocolVersion": PROTOCOL_VERSION,
            "permissions": {"photos": "authorized", "automation": "notDetermined"},
            "metadata": {"addedDate": True, "addedDateSort": True, "addedDateFilter": True, "extendedMetadata": False, "rating": False},
        },
    )
    payload = doctor.capabilities()
    metadata = payload["metadata"]
    assert metadata["addedDate"]["available"] is True
    assert metadata["addedDate"]["sortable"] is True
    assert metadata["keywords"] == {"available": False, "backend": "photokit", "minimumMacOS": "27", "reason": "needs macOS 27 or later"}
    assert metadata["recognizedText"]["backend"] == "vision"
    assert metadata["people"]["available"] is False
    assert "Full Disk Access" in metadata["people"]["reason"]
    assert payload["features"]["selection"]["available"] is False
    assert "permissions automation" in payload["features"]["selection"]["reason"]
    assert payload["writes"] is False


def test_a_missing_asset_is_not_found_not_a_sick_host(monkeypatch, live_dispatcher):
    error = {"status": "error", "code": "not_found", "message": "Unknown numeric id 999."}
    with FakeCapabilityHost(lambda request: ok_run("", exit_code=1, stderr=json.dumps(error))) as fake:
        fake.install(monkeypatch)
        result = call(live_dispatcher, "photoctl_preview", {"asset_id": "999"})
        reply = rpc(live_dispatcher, "resources/read", {"uri": "photoctl://asset/999/preview"})
    assert result["structuredContent"]["result"]["code"] == "not_found"
    assert reply["error"]["code"] == RESOURCE_NOT_FOUND


def test_a_host_that_is_down_is_not_a_bad_request(live_dispatcher):
    """conftest points the socket at nothing, so the host is unavailable."""
    reply = rpc(live_dispatcher, "resources/read", {"uri": "photoctl://asset/1"})
    assert reply["error"]["code"] == -32603
    assert reply["error"]["data"]["code"] == "capability_host_unavailable"
