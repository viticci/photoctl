"""The MCP server: framing, protocol eras, tool contracts, results.

MCP is how Claude, Codex and Grok Build reach PhotoCTL. It is the surface an
agent actually drives, and it had no tests. These exercise the real
dispatcher end to end, against the fake Capability Host where a command
has to reach the library, so a change that breaks an agent fails here
rather than inside someone's editor.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import socket
import threading
import urllib.request

import pytest

from fakes import FakeCapabilityHost, ok_run
from photoctl.mcp import jsonrpc, protocol
from photoctl.commands import MAX_OFFSET
from photoctl.mcp.catalog import TOOLS, TOOLS_BY_NAME
from photoctl.mcp.executor import Executor, _force_json
from photoctl.mcp.jsonrpc import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    UNSUPPORTED_PROTOCOL_VERSION,
    JsonRpcError,
)
from photoctl.mcp.protocol import (
    CLIENT_CAPABILITIES_META,
    LATEST_LEGACY_VERSION,
    MODERN_VERSION,
    PROTOCOL_VERSION_META,
    SERVER_INFO_META,
)
from photoctl.mcp.lean import AGENT_ICLOUD, CLI_ICLOUD, result_text
from photoctl.mcp.results import envelope
from photoctl.mcp.schema import validate_arguments
from photoctl.mcp.server import Dispatcher
from photoctl.mcp.skills import SKILLS_DIR
from photoctl.mcp.transport_stdio import serve_stdio


class StubExecutor:
    """Stands in for the CLI and remembers what each tool asked for."""

    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    def call_tool(self, spec, arguments, cancel=None):
        self.calls.append((spec.name, dict(arguments)))
        if self.error is not None:
            raise self.error
        if self.payload is not None:
            return self.payload
        return envelope(
            tool=spec.name, exit_code=0, stdout="[]", stderr="", duration_seconds=0.001
        )


def request(method, params=None, request_id=1):
    message = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


def modern(method, params=None, request_id=1, version=MODERN_VERSION):
    params = dict(params or {})
    params["_meta"] = {
        PROTOCOL_VERSION_META: version,
        CLIENT_CAPABILITIES_META: {},
    }
    return request(method, params, request_id)


@pytest.fixture
def dispatcher():
    return Dispatcher(executor=StubExecutor())


# --- JSON-RPC framing -----------------------------------------------------


def test_a_message_is_encoded_without_padding():
    assert jsonrpc.encode({"a": 1, "b": [2]}) == '{"a":1,"b":[2]}'


def test_a_message_that_is_not_json_is_a_parse_error():
    with pytest.raises(JsonRpcError) as caught:
        jsonrpc.parse_line("{not json")
    assert caught.value.code == PARSE_ERROR


@pytest.mark.parametrize(
    "message",
    [
        [],
        "a string",
        {"jsonrpc": "1.0", "method": "ping"},
        {"jsonrpc": "2.0"},
        {"jsonrpc": "2.0", "method": ""},
        {"jsonrpc": "2.0", "method": 7},
        {"jsonrpc": "2.0", "method": "ping", "params": []},
    ],
)
def test_a_malformed_request_is_rejected(message):
    with pytest.raises(JsonRpcError) as caught:
        jsonrpc.validate_request(message)
    assert caught.value.code == INVALID_REQUEST


def test_a_message_without_an_id_is_a_notification():
    assert jsonrpc.is_notification({"jsonrpc": "2.0", "method": "x"})
    assert not jsonrpc.is_notification({"jsonrpc": "2.0", "method": "x", "id": 0})


def test_an_error_response_carries_its_data():
    response = jsonrpc.error_response(4, INVALID_PARAMS, data={"why": "no"})
    assert response == {
        "jsonrpc": "2.0",
        "id": 4,
        "error": {"code": INVALID_PARAMS, "message": "Invalid params", "data": {"why": "no"}},
    }


# --- protocol eras --------------------------------------------------------


def test_a_request_with_protocol_meta_is_modern():
    context = protocol.context_for_message(
        modern("tools/list"), legacy_version=None, legacy_capabilities={}
    )
    assert context.is_modern
    assert context.version == MODERN_VERSION


def test_a_modern_request_must_carry_client_capabilities():
    message = request("tools/list", {"_meta": {PROTOCOL_VERSION_META: MODERN_VERSION}})
    with pytest.raises(JsonRpcError) as caught:
        protocol.context_for_message(message, legacy_version=None, legacy_capabilities={})
    assert caught.value.code == INVALID_PARAMS


def test_an_unknown_modern_version_is_refused_with_the_supported_one():
    with pytest.raises(JsonRpcError) as caught:
        protocol.context_for_message(
            modern("tools/list", version="1999-01-01"),
            legacy_version=None,
            legacy_capabilities={},
        )
    assert caught.value.code == UNSUPPORTED_PROTOCOL_VERSION
    assert caught.value.data == {"supported": [MODERN_VERSION], "requested": "1999-01-01"}


def test_discover_without_protocol_meta_does_not_exist():
    with pytest.raises(JsonRpcError) as caught:
        protocol.context_for_message(
            request("server/discover"), legacy_version=None, legacy_capabilities={}
        )
    assert caught.value.code == METHOD_NOT_FOUND


@pytest.mark.parametrize("version", protocol.LEGACY_VERSIONS)
def test_every_published_legacy_version_is_accepted(version):
    context = protocol.context_for_message(
        request("initialize", {"protocolVersion": version}),
        legacy_version=None,
        legacy_capabilities={},
    )
    assert context.version == version
    assert not context.is_modern


def test_an_unknown_legacy_version_falls_back_to_the_newest():
    context = protocol.context_for_message(
        request("initialize", {"protocolVersion": "1999-01-01"}),
        legacy_version=None,
        legacy_capabilities={},
    )
    assert context.version == LATEST_LEGACY_VERSION


def test_a_legacy_result_is_returned_unchanged():
    context = protocol.ProtocolContext("legacy", LATEST_LEGACY_VERSION, "tools/list")
    assert protocol.wrap_result({"tools": []}, context) == {"tools": []}


def test_a_modern_result_carries_server_info():
    context = protocol.ProtocolContext("modern", MODERN_VERSION, "ping")
    wrapped = protocol.wrap_result({}, context)
    assert wrapped["resultType"] == "complete"
    assert wrapped["_meta"][SERVER_INFO_META]["name"]
    assert "ttlMs" not in wrapped


def test_a_modern_listing_is_cacheable():
    context = protocol.ProtocolContext("modern", MODERN_VERSION, "tools/list")
    wrapped = protocol.wrap_result({"tools": []}, context)
    assert wrapped["ttlMs"] == protocol.LIST_TTL_MS
    assert wrapped["cacheScope"] == "public"


# --- the dispatcher -------------------------------------------------------


def test_initialize_answers_with_the_server_identity(dispatcher):
    result = dispatcher.handle(request("initialize", {"protocolVersion": "2025-06-18"}))["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert result["serverInfo"]["name"]
    assert "read-only" in result["instructions"]
    assert dispatcher.legacy_version == "2025-06-18"


def test_initialize_is_not_a_modern_method(dispatcher):
    error = dispatcher.handle(modern("initialize"))["error"]
    assert error["code"] == METHOD_NOT_FOUND


def test_discover_answers_a_modern_client(dispatcher):
    result = dispatcher.handle(modern("server/discover"))["result"]
    assert result["supportedVersions"] == [MODERN_VERSION]
    assert result["resultType"] == "complete"


def test_ping_answers_in_both_protocol_modes(dispatcher):
    assert dispatcher.handle(request("ping"))["result"] == {}
    assert dispatcher.handle(modern("ping"))["result"]["resultType"] == "complete"


def test_the_server_icon_is_sent_once_per_connection_not_per_result(dispatcher):
    legacy = dispatcher.handle(request("initialize", {"protocolVersion": "2025-11-25"}))["result"]["serverInfo"]
    discovered = dispatcher.handle(modern("server/discover"))["result"]["_meta"][SERVER_INFO_META]
    assert legacy == discovered
    prefix, _, data = legacy["icons"][0]["src"].partition(",")
    assert prefix == "data:image/png;base64"
    assert base64.b64decode(data).startswith(b"\x89PNG")
    listed = dispatcher.handle(modern("tools/list"))["result"]["_meta"][SERVER_INFO_META]
    assert listed["websiteUrl"] == legacy["websiteUrl"]
    assert "icons" not in listed


@pytest.mark.parametrize("version", ["2025-06-18", "2025-03-26", "2024-11-05"])
def test_older_clients_are_not_sent_fields_their_version_lacks(dispatcher, version):
    """The TypeScript SDK 1.18 refused the connection over `icons`."""

    info = dispatcher.handle(request("initialize", {"protocolVersion": version}))["result"]["serverInfo"]
    assert set(info) == {"name", "title", "version"}


def test_a_notification_is_never_answered(dispatcher):
    assert dispatcher.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_a_malformed_notification_is_never_answered(dispatcher):
    assert dispatcher.handle({"jsonrpc": "1.0", "method": "x"}) is None


def test_a_malformed_request_gets_an_error(dispatcher):
    assert dispatcher.handle({"jsonrpc": "1.0", "id": 3})["error"]["code"] == INVALID_REQUEST


def test_an_unknown_method_is_not_found(dispatcher):
    assert dispatcher.handle(request("teleport"))["error"]["code"] == METHOD_NOT_FOUND


@pytest.mark.parametrize("method", sorted(protocol.TASK_METHODS))
def test_task_methods_are_declined(dispatcher, method):
    assert dispatcher.handle(request(method))["error"]["code"] == METHOD_NOT_FOUND


@pytest.mark.parametrize(
    "method,key,name",
    [
        ("resources/list", "resources", "uri"),
        ("prompts/list", "prompts", "name"),
        ("resources/templates/list", "resourceTemplates", "uriTemplate"),
    ],
)
def test_the_listings_name_what_they_offer(dispatcher, method, key, name):
    listed = dispatcher.handle(request(method))["result"][key]
    assert listed
    assert all(item[name] and item.get("description") for item in listed)


def test_an_executor_failure_becomes_an_internal_error():
    dispatcher = Dispatcher(executor=StubExecutor(error=RuntimeError("boom")))
    error = dispatcher.handle(request("tools/call", {"name": "photoctl_stats"}))["error"]
    assert error["code"] == INTERNAL_ERROR
    assert "boom" not in error["message"]
    assert "photoctl_doctor" in error["message"]


# --- the tool catalogue ---------------------------------------------------


def test_every_tool_no_other_covers_is_listed(dispatcher):
    listed = dispatcher.handle(request("tools/list"))["result"]["tools"]
    assert [tool["name"] for tool in listed] == [tool.name for tool in TOOLS if tool.listed]


def test_a_tool_another_one_covers_still_works(dispatcher):
    assert "result" in dispatcher.handle(request("tools/call", {"name": "photoctl_stats"}))


def test_the_listing_leaves_out_what_the_server_checks_anyway():
    spec = TOOLS_BY_NAME["photoctl_search"]
    shown = spec.descriptor()["inputSchema"]["properties"]
    assert shown["limit"] == {"type": "integer", "description": "Rows per page, 1-500. Default 25."}
    assert "offset" not in shown
    assert validate_arguments(spec.input_schema, {"offset": 3}) == {"offset": 3}
    with pytest.raises(JsonRpcError):
        validate_arguments(spec.input_schema, {"limit": 501})


def test_the_listing_stays_small():
    """An agent reads all of this in every conversation, used or not."""
    listing = json.dumps([spec.descriptor() for spec in TOOLS if spec.listed])
    assert len(listing) < 16_000


@pytest.mark.parametrize("spec", TOOLS, ids=lambda spec: spec.name)
def test_every_tool_declares_whether_it_writes(spec):
    """Only export writes, and only new files: nothing is destructive."""
    descriptor = spec.descriptor()
    assert descriptor["annotations"]["readOnlyHint"] is (spec.name != "photoctl_export")
    assert descriptor["annotations"]["destructiveHint"] is False
    assert descriptor["description"].strip()


@pytest.mark.parametrize("spec", TOOLS, ids=lambda spec: spec.name)
def test_every_tool_schema_closes_the_door_on_unknown_arguments(spec):
    assert spec.input_schema["additionalProperties"] is False


def test_a_tool_call_needs_a_name(dispatcher):
    assert dispatcher.handle(request("tools/call", {}))["error"]["code"] == INVALID_PARAMS


def test_an_unknown_tool_lists_the_real_ones(dispatcher):
    error = dispatcher.handle(request("tools/call", {"name": "photoctl_delete"}))["error"]
    assert error["code"] == INVALID_PARAMS
    assert error["data"]["availableTools"] == list(TOOLS_BY_NAME)


def test_a_tool_call_answers_once(dispatcher):
    result = dispatcher.handle(request("tools/call", {"name": "photoctl_stats"}))["result"]
    assert result["isError"] is False
    assert "structuredContent" not in result
    assert [block["type"] for block in result["content"]] == ["text"]


def test_a_failing_tool_call_is_flagged_as_an_error():
    failed = envelope(tool="photoctl_stats", exit_code=1, stdout="", stderr="no", duration_seconds=0.0)
    dispatcher = Dispatcher(executor=StubExecutor(payload=failed))
    result = dispatcher.handle(request("tools/call", {"name": "photoctl_stats"}))["result"]
    assert result["isError"] is True


def test_tool_arguments_reach_the_executor(dispatcher):
    dispatcher.handle(
        request("tools/call", {"name": "photoctl_recent", "arguments": {"limit": 5}})
    )
    assert dispatcher.executor.calls == [("photoctl_recent", {"limit": 5})]


# --- batches --------------------------------------------------------------


@pytest.mark.parametrize("version", sorted(protocol.BATCH_LEGACY_VERSIONS))
def test_a_batch_is_allowed_for_the_eras_that_had_them(dispatcher, version):
    dispatcher.handle(request("initialize", {"protocolVersion": version}))
    assert dispatcher.batch_allowed([request("ping")])


def test_a_batch_is_refused_for_a_newer_era(dispatcher):
    dispatcher.handle(request("initialize", {"protocolVersion": "2025-11-25"}))
    assert not dispatcher.batch_allowed([request("ping")])


def test_a_batch_that_opens_with_an_old_initialize_is_allowed(dispatcher):
    batch = [request("initialize", {"protocolVersion": "2024-11-05"})]
    assert dispatcher.batch_allowed(batch)


# --- argument validation --------------------------------------------------


def test_missing_arguments_become_an_empty_object():
    assert validate_arguments({"properties": {}}, None) == {}


def test_arguments_must_be_an_object():
    with pytest.raises(JsonRpcError) as caught:
        validate_arguments({"properties": {}}, ["a"])
    assert caught.value.code == INVALID_PARAMS


def test_an_unknown_argument_names_what_is_allowed():
    schema = {"properties": {"limit": {"type": "integer"}}}
    with pytest.raises(JsonRpcError) as caught:
        validate_arguments(schema, {"limitt": 1})
    assert "limitt" in str(caught.value)
    assert "limit" in str(caught.value)


def test_a_required_argument_is_required():
    schema = {"properties": {"id": {"type": "string"}}, "required": ["id"]}
    with pytest.raises(JsonRpcError) as caught:
        validate_arguments(schema, {})
    assert "id" in str(caught.value)


def test_a_string_argument_rejects_a_nul_byte():
    schema = {"properties": {"q": {"type": "string"}}}
    with pytest.raises(JsonRpcError):
        validate_arguments(schema, {"q": "a\x00b"})


def test_a_numeric_id_works_where_a_string_is_expected():
    """Rows give `id` as a number, and clients pass it back as one."""
    schema = {"properties": {"id": {"type": "string"}, "ids": {"type": "array", "items": {"type": "string"}}}}
    assert validate_arguments(schema, {"id": 6252, "ids": [6252, "A/L0/001"]}) == {"id": "6252", "ids": ["6252", "A/L0/001"]}
    with pytest.raises(JsonRpcError):
        validate_arguments(schema, {"id": True})


def test_a_string_argument_respects_its_length():
    schema = {"properties": {"q": {"type": "string", "maxLength": 3}}}
    assert validate_arguments(schema, {"q": "abc"}) == {"q": "abc"}
    with pytest.raises(JsonRpcError):
        validate_arguments(schema, {"q": "abcd"})


def test_a_string_argument_respects_its_enum():
    schema = {"properties": {"kind": {"type": "string", "enum": ["user", "smart"]}}}
    assert validate_arguments(schema, {"kind": "smart"}) == {"kind": "smart"}
    with pytest.raises(JsonRpcError):
        validate_arguments(schema, {"kind": "shared"})


@pytest.mark.parametrize("value,expected", [(5, 5), (5.0, 5), ("5", 5), (" -5 ", -5)])
def test_an_integer_argument_accepts_what_a_client_actually_sends(value, expected):
    """Clients send numbers as strings often enough to matter."""
    schema = {"properties": {"limit": {"type": "integer"}}}
    assert validate_arguments(schema, {"limit": value}) == {"limit": expected}


@pytest.mark.parametrize("value", [True, 5.5, "five", None, []])
def test_an_integer_argument_refuses_everything_else(value):
    schema = {"properties": {"limit": {"type": "integer"}}}
    with pytest.raises(JsonRpcError):
        validate_arguments(schema, {"limit": value})


def test_an_integer_argument_respects_its_bounds():
    schema = {"properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 500}}}
    assert validate_arguments(schema, {"limit": 500}) == {"limit": 500}
    with pytest.raises(JsonRpcError):
        validate_arguments(schema, {"limit": 501})
    with pytest.raises(JsonRpcError):
        validate_arguments(schema, {"limit": 0})


@pytest.mark.parametrize(
    "value,expected",
    [(True, True), ("yes", True), ("ON", True), (False, False), ("off", False), ("0", False)],
)
def test_a_boolean_argument_accepts_the_usual_spellings(value, expected):
    schema = {"properties": {"favorites": {"type": "boolean"}}}
    assert validate_arguments(schema, {"favorites": value}) == {"favorites": expected}


@pytest.mark.parametrize("value", ["maybe", 2, None])
def test_a_boolean_argument_refuses_everything_else(value):
    schema = {"properties": {"favorites": {"type": "boolean"}}}
    with pytest.raises(JsonRpcError):
        validate_arguments(schema, {"favorites": value})


def test_a_number_argument_refuses_a_boolean():
    schema = {"properties": {"radius": {"type": "number", "minimum": 0.001}}}
    assert validate_arguments(schema, {"radius": 2.5}) == {"radius": 2.5}
    with pytest.raises(JsonRpcError):
        validate_arguments(schema, {"radius": True})


def test_an_array_argument_validates_every_item():
    schema = {"properties": {"args": {"type": "array", "items": {"type": "string"}, "maxItems": 2}}}
    assert validate_arguments(schema, {"args": ["a", "b"]}) == {"args": ["a", "b"]}
    with pytest.raises(JsonRpcError):
        validate_arguments(schema, {"args": ["a", None]})
    with pytest.raises(JsonRpcError):
        validate_arguments(schema, {"args": ["a", "b", "c"]})
    with pytest.raises(JsonRpcError):
        validate_arguments(schema, {"args": "a"})


# --- the result envelope --------------------------------------------------


def test_json_output_becomes_structured_result():
    result = envelope(tool="t", exit_code=0, stdout='{"a":1}', stderr="", duration_seconds=0.5)
    assert result["result"] == {"a": 1}
    assert result["stdout"] == ""
    assert result["succeeded"] is True
    assert result["truncated"] is False


def test_a_bare_array_is_wrapped_for_structured_content():
    """A result is an object, and photoctl lists arrays."""
    result = envelope(tool="t", exit_code=0, stdout="[1,2,3]", stderr="", duration_seconds=0.0)
    assert result["result"] == {"items": [1, 2, 3], "count": 3}


def test_output_that_is_not_json_stays_text():
    result = envelope(tool="t", exit_code=0, stdout="plain text", stderr="", duration_seconds=0.0)
    assert result["result"] == {}
    assert result["stdout"] == "plain text"


def asset_rows(count: int, *, pad: int = 200) -> list[dict]:
    """Rows shaped like the ones `recent --json` prints, at a real size."""

    return [
        {"id": index, "filename": f"IMG_{index:05d}.JPG", "localIdentifier": "x" * 20, "caption": "x" * pad}
        for index in range(count)
    ]


def oversized(rows, *, tool="photoctl_recent", offset=0):
    return envelope(
        tool=tool,
        exit_code=0,
        stdout=json.dumps(rows),
        stderr="",
        duration_seconds=0.0,
        offset=offset,
    )


def test_an_oversized_row_set_keeps_whole_rows_and_counts_the_rest():
    """A list that does not fit must still arrive as rows.

    It used to arrive as `result: {}` with `succeeded: true`, the data
    surviving only as a JSON string cut mid-object. `tools/call` has no
    cursor in any MCP version, so the payload itself has to carry the
    window and say how to move it.
    """
    rows = asset_rows(400)
    result = oversized(rows)["result"]
    assert result["truncated"] is True
    assert 0 < result["returned"] < 400
    assert result["count"] == 400
    assert result["items"] == rows[: result["returned"]]
    assert all(set(row) == {"id", "filename", "localIdentifier", "caption"} for row in result["items"])


def test_a_cut_row_set_stays_inside_the_byte_limit():
    result = oversized(asset_rows(400))["result"]
    assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) <= 48_000


def test_a_cut_row_set_is_not_smuggled_into_stdout_as_broken_json():
    payload = oversized(asset_rows(400))
    assert payload["stdout"] == ""
    assert payload["truncated"] is True


def test_a_cut_row_set_names_the_offset_that_fetches_the_next_rows():
    result = oversized(asset_rows(400), offset=0)["result"]
    assert result["nextOffset"] == result["returned"]
    assert f"offset {result['returned']}" in result["note"]


def test_the_next_offset_counts_on_from_where_this_call_started():
    result = oversized(asset_rows(400), offset=40)["result"]
    assert result["nextOffset"] == 40 + result["returned"]


def test_no_offset_is_offered_past_the_last_page_the_cli_accepts():
    """`--offset` stops at 499, so an offset beyond it would only fail."""
    result = oversized(asset_rows(400), offset=MAX_OFFSET)["result"]
    assert "nextOffset" not in result
    assert "narrow the query" in result["note"]


def test_a_verb_that_cannot_page_says_so_instead_of_offering_an_offset():
    result = oversized(asset_rows(400), tool="photoctl_albums", offset=None)["result"]
    assert result["truncated"] is True
    assert "nextOffset" not in result


def test_an_oversized_album_list_is_cut_under_its_own_key():
    """`albums` prints an object, not a bare array, and it can be long too."""
    albums = [{"id": index, "title": "t" * 200} for index in range(400)]
    payload = envelope(
        tool="photoctl_albums",
        exit_code=0,
        stdout=json.dumps({"albums": albums, "count": len(albums)}),
        stderr="",
        duration_seconds=0.0,
    )
    result = payload["result"]
    assert result["truncated"] is True
    assert 0 < result["returned"] < 400
    assert result["albums"] == albums[: result["returned"]]
    assert "400 rows were read" in result["note"]


def test_a_payload_with_more_than_one_list_is_returned_whole():
    """`folders` carries two lists; cutting either loses rows nobody counts."""
    payload = {
        "folders": [{"id": index, "title": "f" * 200} for index in range(200)],
        "albums": [{"id": index, "title": "a" * 200} for index in range(200)],
    }
    result = envelope(
        tool="photoctl_folders",
        exit_code=0,
        stdout=json.dumps(payload),
        stderr="",
        duration_seconds=0.0,
    )
    assert result["result"] == payload
    assert result["truncated"] is False
    assert result["stdout"] == ""


def test_an_oversized_single_record_is_returned_whole():
    """A record is not a row set. Whole beats shredded, and marked beats silent."""
    record = {"id": 26, "notes": "n" * 60_000}
    result = envelope(
        tool="photoctl_info", exit_code=0, stdout=json.dumps(record), stderr="", duration_seconds=0.0
    )
    assert result["result"] == record
    assert result["stdout"] == ""


def test_an_oversized_stderr_is_clipped_and_flagged():
    result = envelope(tool="t", exit_code=1, stdout="", stderr="e" * 20_000, duration_seconds=0.0)
    assert result["truncated"] is True
    assert len(result["stderr"].encode("utf-8")) <= 16_000


def test_a_nonzero_exit_did_not_succeed():
    result = envelope(tool="t", exit_code=2, stdout="", stderr="no", duration_seconds=0.0)
    assert result["succeeded"] is False
    assert result["exitCode"] == 2


# --- what an agent is sent ------------------------------------------------

ROW = {
    "id": 7, "localIdentifier": "A/L0/001", "cloudIdentifier": "A:001:x", "originalFilename": "IMG_7.DNG",
    "creationDate": "2026-09-25T10:00:00+02:00", "addedDate": "2026-09-26T10:00:00+02:00", "mediaType": "photo",
    "mediaSubtypes": ["raw"], "favorite": False, "locallyAvailable": False, "pixelWidth": 8064, "pixelHeight": 6048,
    "sourceType": "userLibrary", "caption": None, "keywords": [],
}
BRIEF = {
    "id": 7, "originalFilename": "IMG_7.DNG", "creationDate": "2026-09-25T10:00:00+02:00", "mediaSubtypes": ["raw"],
    "locallyAvailable": False,
}


def sent(tool, value, arguments=None, *, exit_code=0, stderr=""):
    stdout = value if isinstance(value, str) else json.dumps(value)
    return json.loads(result_text(envelope(tool=tool, exit_code=exit_code, stdout=stdout, stderr=stderr, duration_seconds=0.0), arguments))


def test_a_list_keeps_what_tells_its_rows_apart():
    page = {"items": [ROW], "count": 1, "nextCursor": "c", "coverage": {"stoppedBy": "limit", "complete": False}}
    assert sent("photoctl_search", page) == {"items": [BRIEF], "count": 1, "nextCursor": "c"}


def test_only_what_an_agent_is_sent_has_to_fit(executor, monkeypatch):
    """Rows were cut by the size they had before the fields nobody reads were left out."""
    rows = [{**ROW, "id": index} for index in range(300)]
    monkeypatch.setattr(Executor, "_invoke", lambda self, argv, cancel: (0, json.dumps(rows), ""))
    assert len(json.dumps(rows)) > 100_000
    payload = executor.call_tool(TOOLS_BY_NAME["photoctl_search"], {"offset": 1, "limit": 300})
    assert payload["truncated"] is False
    text = result_text(payload, {})
    assert len(json.loads(text)["items"]) == 300 and len(text) < 48_000


def test_a_match_keeps_the_size_that_tells_a_resized_copy():
    row = sent("photoctl_match", {"items": [{"match": "possible", "asset": ROW}]})["items"][0]["asset"]
    assert (row["pixelWidth"], row["pixelHeight"]) == (8064, 6048)


def test_a_list_sorted_by_one_date_and_filtered_by_another_keeps_both():
    row = {**ROW, "modificationDate": "2026-09-27T10:00:00+02:00"}
    brief = sent("photoctl_search", {"items": [row]}, {"sort": "modified", "added_since": "2026-09-01"})["items"][0]
    assert {"modificationDate", "addedDate"} <= set(brief)


def test_an_agent_learns_how_unread_images_can_be_read(repo_root):
    """The host's advice is a flag an agent cannot pass."""
    assert CLI_ICLOUD in (repo_root / "native/Sources/PhotoCTLCore/Browse.swift").read_text()
    coverage = {"stoppedBy": "end", "complete": True, "unreadable": 3, "note": f"3 image(s) are unknown. {CLI_ICLOUD}"}
    note = sent("photoctl_search", {"items": [], "coverage": coverage})["coverage"]["note"]
    assert note == f"3 image(s) are unknown. {AGENT_ICLOUD}"
    notice = json.dumps({"status": "notice", "code": "images_unreadable", "message": CLI_ICLOUD})
    assert sent("photoctl_search", {"items": []}, stderr=notice)["notice"]["message"] == AGENT_ICLOUD


def test_a_list_keeps_the_date_it_is_sorted_or_filtered_by():
    for arguments in ({"sort": "added"}, {"added_since": "2026-09-01"}):
        assert sent("photoctl_search", {"items": [ROW]}, arguments)["items"][0]["addedDate"] == ROW["addedDate"]


def test_a_page_that_is_not_the_whole_answer_says_so():
    coverage = {"stoppedBy": "scanBudget", "complete": False, "scanned": 100, "unreadable": 3}
    assert sent("photoctl_search", {"items": [], "coverage": coverage})["coverage"] == coverage


def test_a_lookup_keeps_the_whole_record():
    record = sent("photoctl_lookup", {"items": [{"input": "7", "asset": ROW}]})["items"][0]["asset"]
    assert record == {**BRIEF, "addedDate": ROW["addedDate"], "pixelWidth": 8064, "pixelHeight": 6048}


def test_a_row_without_a_number_keeps_its_identifier():
    row = {key: value for key, value in ROW.items() if key != "id"}
    assert sent("photoctl_search", {"items": [row]})["items"][0]["localIdentifier"] == "A/L0/001"


def test_albums_keep_their_dates_as_days():
    album = {"id": 3, "localIdentifier": "B", "title": "Japan", "type": "user", "subtype": "regular", "assetCount": 9,
             "startDate": "2026-01-02T10:00:00+13:00", "endDate": None}
    assert sent("photoctl_albums", {"albums": [album]})["albums"] == [
        {"id": 3, "title": "Japan", "assetCount": 9, "startDate": "2026-01-02"}
    ]


def test_run_answers_what_the_command_printed():
    assert sent("photoctl_run", [ROW]) == {"items": [ROW], "count": 1}


def test_doctor_names_only_what_is_wrong():
    report = {"ok": False, "checks": [{"name": "a", "status": "ok"}, {"name": "b", "status": "fail", "fix": "do"}], "mcp": {"x": 1}}
    # A failed check makes the command exit 1.
    for exit_code in (0, 1):
        assert sent("photoctl_doctor", report, exit_code=exit_code) == {"ok": False, "checks": [report["checks"][1]]}


def test_a_failure_gives_its_code_and_message_and_a_notice_is_kept():
    problem = json.dumps({"status": "error", "code": "not_found", "message": "no such photo"})
    assert sent("photoctl_lookup", "", exit_code=1, stderr=problem) == {"code": "not_found", "message": "no such photo"}
    assert sent("photoctl_lookup", "", exit_code=1, stderr="plain words") == {"message": "plain words"}
    assert sent("photoctl_search", {"items": []}, stderr="partly read") == {"items": [], "notice": "partly read"}


# --- the executor ---------------------------------------------------------


def test_json_and_no_color_are_added_once():
    assert _force_json(["albums"]) == ["albums", "--json", "--no-color"]
    assert _force_json(["albums", "--json", "--no-color"]) == ["albums", "--json", "--no-color"]


def test_an_existing_format_flag_is_not_doubled():
    assert _force_json(["albums", "--format=json"]) == ["albums", "--format=json", "--no-color"]


def test_the_output_flags_go_in_front_of_the_search_text():
    """Appended after `--` they would be read as two more words to search for."""

    assert _force_json(["search", "--", "--hidden"]) == [
        "search",
        "--json",
        "--no-color",
        "--",
        "--hidden",
    ]


@pytest.fixture
def executor():
    made = Executor()
    yield made
    made.close()


@pytest.mark.parametrize("verb", ["delete", "favorite", "export", "add-to-album"])
def test_the_run_tool_refuses_a_write_verb_before_anything_happens(executor, verb):
    with pytest.raises(JsonRpcError) as caught:
        executor.call_tool(TOOLS_BY_NAME["photoctl_run"], {"args": [verb, "1"]})
    assert caught.value.code == INVALID_PARAMS


def test_the_run_tool_accepts_a_read_verb(executor, monkeypatch):
    seen: list[list[str]] = []
    monkeypatch.setattr(
        Executor, "_invoke", lambda self, argv, cancel: (seen.append(argv), (0, "[]", ""))[1]
    )
    payload = executor.call_tool(TOOLS_BY_NAME["photoctl_run"], {"args": ["albums"]})
    assert payload["tool"] == "photoctl_run"
    assert seen[0][0] == "albums"
    assert "--json" in seen[0]


def test_a_crashing_command_is_reported_not_raised(executor, monkeypatch):
    monkeypatch.setattr(Executor, "_invoke", lambda self, argv, cancel: (1, "", "traceback here"))
    payload = executor.run(["albums"], tool="photoctl_albums")
    assert payload["succeeded"] is False
    assert payload["stderr"] == "traceback here"


def test_a_command_that_raises_inside_the_cli_is_caught(executor, monkeypatch):
    from photoctl import cli

    monkeypatch.setattr(cli, "main", lambda argv: (_ for _ in ()).throw(RuntimeError("inner")))
    payload = executor.run(["albums"], tool="photoctl_albums")
    assert payload["succeeded"] is False
    assert "inner" not in payload["stderr"]
    assert "Traceback" not in payload["stderr"]
    assert "photoctl doctor" in payload["stderr"]


# --- MCP and the CLI must agree -------------------------------------------


def test_a_tool_result_is_exactly_what_the_cli_prints(monkeypatch, capsys):
    """The golden test: an agent and a person must see the same library.

    A tool answer that drifts from `photoctl <verb> --json` would make the
    MCP surface quietly wrong, and nothing else in the suite would notice.
    """
    rows = [
        {"id": 1, "title": "TOTK", "type": "user"},
        {"id": 2, "title": "Home", "type": "user"},
    ]
    with FakeCapabilityHost(lambda _request: ok_run(json.dumps(rows))) as fake:
        fake.install(monkeypatch)
        from photoctl.cli import main as cli_main

        assert cli_main(["--json", "--no-color", "albums"]) in (0, None)
        printed = json.loads(capsys.readouterr().out)
        assert printed == rows, "the fixture must actually reach the client"

        executor = Executor()
        try:
            payload = executor.call_tool(TOOLS_BY_NAME["photoctl_albums"], {})
        finally:
            executor.close()

    assert payload["succeeded"] is True
    assert payload["result"] == {"items": printed, "count": len(printed)}


def tool_call(name, arguments, handler, monkeypatch):
    """Drive one MCP tool the whole way to a Capability Host and back."""

    with FakeCapabilityHost(handler) as fake:
        fake.install(monkeypatch)
        executor = Executor()
        try:
            payload = executor.call_tool(TOOLS_BY_NAME[name], arguments)
        finally:
            executor.close()
        return payload, list(fake.requests)


def test_a_five_hundred_row_recent_call_reaches_the_agent_as_rows(monkeypatch):
    """The whole of finding 4, end to end, at the size that broke it.

    An agent that asks for 500 rows used to be told `succeeded: true`
    and handed nothing. Every row it does get has to be a whole row.
    """
    rows = asset_rows(500, pad=120)
    payload, _ = tool_call(
        "photoctl_recent", {"limit": 499, "offset": 1}, lambda _request: ok_run(json.dumps(rows)), monkeypatch
    )
    result = payload["result"]
    assert payload["succeeded"] is True
    assert result["items"], "an agent asking for 500 rows must not be handed an empty result"
    assert result["count"] == 500
    assert result["items"] == rows[: result["returned"]]
    assert result["nextOffset"] == 1 + result["returned"]


def test_search_text_that_looks_like_a_flag_reaches_the_host_as_text(monkeypatch):
    """Finding 14: `{"query": "--hidden"}` became the --hidden filter."""

    payload, requests = tool_call(
        "photoctl_search", {"query": "--hidden"}, lambda _request: ok_run("[]"), monkeypatch
    )
    assert payload["succeeded"] is True
    argv = requests[-1]["argv"]
    assert argv[-2:] == ["--", "--hidden"]
    assert "--hidden" not in argv[: argv.index("--")]


def test_a_host_failure_reaches_the_agent_as_a_failed_tool_result(monkeypatch):
    with FakeCapabilityHost(
        lambda _request: {"status": "error", "code": "authorization_denied", "message": "no"}
    ) as fake:
        fake.install(monkeypatch)
        executor = Executor()
        try:
            payload = executor.call_tool(TOOLS_BY_NAME["photoctl_stats"], {})
        finally:
            executor.close()
    assert payload["succeeded"] is False
    assert "authorization_denied" in payload["stderr"]


# --- the stdio transport --------------------------------------------------


def serve(lines: list[str], dispatcher=None) -> list:
    """Feed newline-delimited JSON-RPC in, collect what comes out."""
    out = io.StringIO()
    serve_stdio(
        dispatcher or Dispatcher(executor=StubExecutor()),
        stdin=io.StringIO("".join(f"{line}\n" for line in lines)),
        stdout=out,
        max_workers=2,
    )
    return [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]


def test_a_request_gets_one_line_back():
    responses = serve([json.dumps(request("ping", request_id=7))])
    assert responses == [{"jsonrpc": "2.0", "id": 7, "result": {}}]


def test_blank_lines_are_ignored():
    assert serve(["", "   ", json.dumps(request("ping"))]) != []


def test_an_unparseable_line_answers_a_parse_error():
    assert serve(["{oops"])[0]["error"]["code"] == PARSE_ERROR


@pytest.mark.parametrize("payload", ["7", '"a string"', "null"])
def test_a_non_object_message_is_an_invalid_request(payload):
    assert serve([payload])[0]["error"]["code"] == INVALID_REQUEST


def test_an_empty_batch_is_an_invalid_request():
    dispatcher = Dispatcher(executor=StubExecutor())
    dispatcher.handle(request("initialize", {"protocolVersion": "2024-11-05"}))
    assert serve(["[]"], dispatcher)[0]["error"]["code"] == INVALID_REQUEST


def test_a_batch_is_refused_when_the_era_does_not_allow_it():
    assert serve([json.dumps([request("ping")])])[0]["error"]["code"] == INVALID_REQUEST


def test_a_batch_answers_every_request_in_one_line():
    batch = [request("ping", request_id=1), request("ping", request_id=2)]
    lines = [json.dumps(request("initialize", {"protocolVersion": "2024-11-05"})), json.dumps(batch)]
    responses = serve(lines)
    assert sorted(item["id"] for item in responses[1]) == [1, 2]


def test_several_requests_all_come_back():
    lines = [json.dumps(request("ping", request_id=index)) for index in range(6)]
    assert sorted(item["id"] for item in serve(lines)) == list(range(6))


def test_a_notification_produces_no_line():
    assert serve([json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})]) == []


# --- streamable HTTP ------------------------------------------------------


def _raw_exchange(request: bytes) -> str:
    """Send one raw request to a live endpoint and return everything it said.

    The request must end the conversation (a refusal, or `Connection:
    close`): the reply is read until the server hangs up, because the
    headers and the body can arrive as two reads.
    """

    from photoctl.mcp.http_transport import MCPHTTPServer

    server = MCPHTTPServer(("127.0.0.1", 0), token="secret", executor=object())
    # The default poll makes every shutdown() wait half a second.
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        with socket.create_connection(server.server_address[:2], timeout=5) as client:
            client.sendall(request)
            chunks = []
            while chunk := client.recv(4096):
                chunks.append(chunk)
        return b"".join(chunks).decode("latin-1")
    finally:
        server.shutdown()
        server.server_close()


def test_a_negative_content_length_is_refused_before_the_body_is_read():
    """`Content-Length: -1` used to mean "read until the peer hangs up".

    Even an authenticated caller must not make the endpoint read without a bound.
    """

    reply = _raw_exchange(b"POST / HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer secret\r\nContent-Length: -1\r\n\r\n{}")
    assert reply.startswith("HTTP/1.1 400")
    assert "Invalid Content-Length" in reply


def test_a_token_with_a_non_ascii_character_is_refused_not_dropped():
    """`compare_digest` raises on a non-ASCII str. The header arrived as one,
    and the endpoint hung up with a traceback instead of answering 401."""

    reply = _raw_exchange(
        b"POST / HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer caf\xc3\xa9\r\n"
        b"Content-Length: 2\r\nConnection: close\r\n\r\n{}"
    )
    assert reply.startswith("HTTP/1.1 401")
    assert "Authentication required" in reply


def test_unauthorized_request_is_rejected_without_waiting_for_its_body():
    reply = _raw_exchange(b"POST / HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 999999\r\n\r\n")
    assert reply.startswith("HTTP/1.1 401")


def test_ambiguous_http_body_lengths_are_refused():
    reply = _raw_exchange(b"POST / HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer secret\r\nContent-Length: 2\r\nContent-Length: 4\r\n\r\n{}")
    assert reply.startswith("HTTP/1.1 400")


def test_null_browser_origin_cannot_use_a_valid_token():
    reply = _raw_exchange(b"POST / HTTP/1.1\r\nHost: 127.0.0.1\r\nOrigin: null\r\nAuthorization: Bearer secret\r\nContent-Length: 2\r\n\r\n{}")
    assert reply.startswith("HTTP/1.1 403")


def test_a_request_through_tailscale_funnel_is_refused_even_with_the_token():
    """Funnel turned on for port 443 later, for another service, put the
    endpoint on the internet with only the token in the way."""
    reply = _raw_exchange(
        b"POST / HTTP/1.1\r\nHost: 127.0.0.1\r\nTailscale-Funnel-Request: ?1\r\n"
        b"Authorization: Bearer secret\r\nContent-Length: 2\r\n\r\n{}"
    )
    assert reply.startswith("HTTP/1.1 403")
    assert "Funnel" in reply


@pytest.mark.parametrize("request_line, host, status", [
    (b"GET /health", b"127.0.0.1", "200"),
    (b"GET /anything/health", b"127.0.0.1", "401"),
    (b"GET /health", b"evil.example", "403"),
])
def test_health_answers_one_path_and_only_to_this_endpoint(request_line, host, status):
    reply = _raw_exchange(request_line + b" HTTP/1.1\r\nHost: " + host + b"\r\nConnection: close\r\n\r\n")
    assert reply.startswith(f"HTTP/1.1 {status}")


def test_connections_past_the_cap_are_closed_not_queued(monkeypatch):
    from photoctl.mcp import http_transport

    monkeypatch.setattr(http_transport, "MAX_CONNECTIONS", 1)
    server = http_transport.MCPHTTPServer(("127.0.0.1", 0), token="secret", executor=object())
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        with socket.create_connection(server.server_address[:2], timeout=5) as idle:
            idle.sendall(b"GET /health HTTP/1.1\r\n")  # never finishes: holds the one slot
            with socket.create_connection(server.server_address[:2], timeout=5) as second:
                second.sendall(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                try:
                    answer = second.recv(4096)
                except ConnectionResetError:  # closed with its request unread
                    answer = b""
                assert answer == b""
    finally:
        server.shutdown()
        server.server_close()


def test_a_line_nested_too_deep_is_a_parse_error_not_a_crash(monkeypatch):
    """One such line killed the stdio server with a RecursionError.

    How deep is too deep depends on the Python version, and some parse any
    depth, so the parser's failure is raised here instead of provoked.
    """

    def too_deep(line):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(jsonrpc.json, "loads", too_deep)
    with pytest.raises(JsonRpcError) as caught:
        jsonrpc.parse_line("[" * 100_000 + "]" * 100_000)
    assert caught.value.code == PARSE_ERROR


def test_an_album_list_that_does_not_fit_says_how_to_get_the_rest(monkeypatch):
    """Past about 180 albums the rest could not be reached: a smaller
    limit returned the same first rows."""

    albums = [{"id": index, "title": "t" * 300} for index in range(400)]

    def handler(request):
        argv = request["argv"]
        start = int(argv[argv.index("--offset") + 1]) if "--offset" in argv else 0
        rest = albums[start:]
        return ok_run(json.dumps({"albums": rest, "count": len(rest)}))

    payload, _ = tool_call("photoctl_albums", {}, handler, monkeypatch)
    first = payload["result"]
    assert first["truncated"] is True
    assert first["nextOffset"] == first["returned"]
    assert f"offset {first['nextOffset']}" in first["note"]

    payload, requests = tool_call("photoctl_albums", {"offset": first["nextOffset"]}, handler, monkeypatch)
    assert "--offset" in requests[-1]["argv"]
    assert payload["result"]["albums"][0]["id"] == first["nextOffset"]


def test_a_userinfo_loopback_is_not_a_loopback_host():
    from photoctl.mcp.http_transport import LOOPBACK_HOSTS, host_of

    assert host_of("http://[::1]@example.com") not in LOOPBACK_HOSTS
    assert host_of("http://localhost@example.com") == "example.com"
    assert host_of("http://[::1]:7364") == "::1"
    assert host_of("localhost:7364") == "localhost"
    assert host_of("Mac.Tailnet.ts.net") == "mac.tailnet.ts.net"


def test_prompt_arguments_that_are_not_an_object_are_refused(dispatcher):
    reply = dispatcher.handle(request("prompts/get", {"name": "recent-imports", "arguments": []}))
    assert reply["error"]["code"] == INVALID_PARAMS


# --- skills (io.modelcontextprotocol/skills) ------------------------------

SKILL_URI = "skill://photos/SKILL.md"
SKILL_FILE = SKILLS_DIR / "photos" / "SKILL.md"


def test_discover_offers_the_extensions_and_initialize_does_not(dispatcher):
    modern_capabilities = dispatcher.handle(modern("server/discover"))["result"]["capabilities"]
    legacy = dispatcher.handle(request("initialize", {"protocolVersion": "2025-06-18"}))["result"]
    assert modern_capabilities["extensions"] == {
        protocol.SKILLS_EXTENSION: {},
        protocol.TASKS_EXTENSION: {},
        # stdio has no web address, so files go in the request.
        "io.modelcontextprotocol/files": {"maxInlineBytes": 48 * 1024 * 1024},
    }
    assert "resources" in modern_capabilities
    assert "extensions" not in legacy["capabilities"]


def test_the_photos_skill_is_listed_with_the_bytes_it_serves(dispatcher):
    raw = SKILL_FILE.read_bytes()
    listing = dispatcher.handle(modern("skills/list"))["result"]
    assert listing["skills"] == [
        {
            "uri": SKILL_URI,
            "frontmatter": {
                "name": "photos",
                "description": raw.decode().split("description: ", 1)[1].split("\n", 1)[0],
            },
            "resources": [{"uri": SKILL_URI, "digest": "sha256:" + hashlib.sha256(raw).hexdigest(), "size": len(raw)}],
        }
    ]
    assert (listing["ttlMs"], listing["cacheScope"]) == (protocol.LIST_TTL_MS, "public")
    got = dispatcher.handle(modern("skills/get", {"uri": SKILL_URI}))["result"]
    assert got["skill"] == listing["skills"][0]
    assert got["cacheScope"] == "public"


def test_reading_the_skill_returns_its_exact_bytes(dispatcher):
    result = dispatcher.handle(modern("resources/read", {"uri": SKILL_URI}))["result"]
    [item] = result["contents"]
    assert (item["uri"], item["mimeType"]) == (SKILL_URI, "text/markdown")
    assert item["text"].encode("utf-8") == SKILL_FILE.read_bytes()
    assert (result["ttlMs"], result["cacheScope"]) == (protocol.LIST_TTL_MS, "public")


@pytest.mark.parametrize("method", ["skills/get", "resources/read"])
def test_an_unserved_skill_uri_is_invalid_params(dispatcher, method):
    error = dispatcher.handle(modern(method, {"uri": "skill://nope/SKILL.md"}))["error"]
    assert error["code"] == INVALID_PARAMS
    assert error["message"] == "No skill is served at skill://nope/SKILL.md"


def test_a_legacy_session_gets_no_skills(dispatcher):
    dispatcher.handle(request("initialize", {"protocolVersion": "2025-06-18"}))
    assert dispatcher.handle(request("skills/list"))["error"]["code"] == METHOD_NOT_FOUND
    assert dispatcher.handle(request("skills/get", {"uri": SKILL_URI}))["error"]["code"] == METHOD_NOT_FOUND
    # Legacy resource errors keep the code they had before 2026-07-28.
    assert dispatcher.handle(request("resources/read", {"uri": SKILL_URI}))["error"]["code"] == -32002


def test_the_skill_is_served_over_stdio():
    [reply] = serve([json.dumps(modern("skills/list", request_id=3))])
    assert reply["result"]["skills"][0]["uri"] == SKILL_URI


def test_the_skill_is_served_over_http_with_the_headers_a_client_sends():
    """`skills/*` carry no Mcp-Name; a modern `resources/read` names its URI."""

    from photoctl.mcp.http_transport import MCPHTTPServer

    server = MCPHTTPServer(("127.0.0.1", 0), token="secret", executor=StubExecutor())
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()

    def post(message, **headers):
        headers = {
            "Authorization": "Bearer secret",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": MODERN_VERSION,
            "Mcp-Method": message["method"],
            **headers,
        }
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        sent = urllib.request.Request(url, data=json.dumps(message).encode(), headers=headers, method="POST")
        with urllib.request.urlopen(sent, timeout=5) as response:
            return json.loads(response.read())

    try:
        listed = post(modern("skills/list"))["result"]["skills"]
        got = post(modern("skills/get", {"uri": SKILL_URI}))["result"]["skill"]
        read = post(modern("resources/read", {"uri": SKILL_URI}), **{"Mcp-Name": SKILL_URI})["result"]
    finally:
        server.shutdown()
        server.server_close()
    assert listed == [got]
    assert read["contents"][0]["text"].encode("utf-8") == SKILL_FILE.read_bytes()
