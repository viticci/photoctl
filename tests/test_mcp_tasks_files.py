"""Long calls as tasks, files in and out, and cancellation, over MCP."""

from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import threading
import time

import pytest

from fakes import FakeCapabilityHost, ok_run
from photoctl import preferences
from photoctl.broker import RequestCancelled
from photoctl.mcp.executor import Executor
from photoctl.mcp.files import FILES_EXTENSION, MAX_FILE_BYTES, base64url
from photoctl.mcp.http_transport import MCPHTTPServer
from photoctl.mcp.jsonrpc import HEADER_MISMATCH, INVALID_PARAMS, METHOD_NOT_FOUND, MISSING_CLIENT_CAPABILITY
from photoctl.mcp.protocol import (
    CLIENT_CAPABILITIES_META,
    MODERN_VERSION,
    PROTOCOL_VERSION_META,
    TASKS_EXTENSION,
)
from photoctl.mcp.results import envelope
from photoctl.mcp.server import Dispatcher
from photoctl.mcp.transport_stdio import serve_stdio
from photoctl.mcp.uploads import uploads_dir

FILES = {FILES_EXTENSION: {"upload": {}, "download": {}}}
TASKS = {TASKS_EXTENSION: {}}


class GatedExecutor:
    """A tool that runs until released or cancelled, and keeps what it read."""

    def __init__(self, payload=None):
        self.started = threading.Event()
        self.release = threading.Event()
        self.arguments: dict = {}
        self.read: bytes | None = None
        self.payload = payload or []

    def call_tool(self, spec, arguments, cancel=None):
        self.arguments = dict(arguments)
        self.started.set()
        if "_name" in arguments:
            with open(arguments["file"], "rb") as handle:
                self.read = handle.read()
        while not self.release.wait(0.01):
            if cancel.is_set():
                raise RequestCancelled
        return envelope(
            tool=spec.name, exit_code=0, stdout=json.dumps(self.payload), stderr="", duration_seconds=0.001
        )


def message(method, params=None, extensions=None, request_id=1):
    meta = {PROTOCOL_VERSION_META: MODERN_VERSION, CLIENT_CAPABILITIES_META: {"extensions": extensions or {}}}
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": {**(params or {}), "_meta": meta}}


def call(name, arguments=None, extensions=None, **params):
    return message("tools/call", {"name": name, "arguments": arguments or {}, **params}, extensions)


def wait_for(dispatcher, task_id, status):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        detail = dispatcher.handle(message("tasks/get", {"taskId": task_id}, TASKS))["result"]
        if detail["status"] == status:
            return detail
        time.sleep(0.01)
    raise AssertionError(f"still {detail['status']}")


@pytest.fixture
def slow():
    dispatcher = Dispatcher(executor=GatedExecutor())
    dispatcher.task_after = 0.02
    yield dispatcher
    dispatcher.executor.release.set()


# --- tasks ----------------------------------------------------------------


def test_a_long_call_becomes_a_task_and_keeps_its_result(slow):
    task = slow.handle(call("photoctl_stats", extensions=TASKS))["result"]
    assert (task["resultType"], task["status"]) == ("task", "working")
    assert {"taskId", "createdAt", "lastUpdatedAt", "ttlMs", "pollIntervalMs"} <= set(task)
    slow.executor.release.set()
    detail = wait_for(slow, task["taskId"], "completed")
    assert detail["resultType"] == "complete"
    assert detail["result"]["content"][0]["type"] == "text"


def test_a_short_call_and_an_app_without_tasks_get_the_result_itself(slow):
    slow.executor.release.set()
    assert "content" in slow.handle(call("photoctl_stats", extensions=TASKS))["result"]
    slow.executor.release.clear()
    threading.Timer(0.1, slow.executor.release.set).start()
    assert "content" in slow.handle(call("photoctl_stats"))["result"]


def test_cancelling_a_task_stops_the_call(slow):
    task_id = slow.handle(call("photoctl_stats", extensions=TASKS))["result"]["taskId"]
    answer = slow.handle(message("tasks/cancel", {"taskId": task_id}, TASKS))["result"]
    assert "taskId" not in answer
    assert "result" not in wait_for(slow, task_id, "cancelled")


def test_task_errors_say_what_was_wrong(slow):
    unknown = slow.handle(message("tasks/get", {"taskId": "nope"}, TASKS))["error"]
    undeclared = slow.handle(message("tasks/get", {"taskId": "nope"}))["error"]
    listing = slow.handle(message("tasks/list", {}, TASKS))["error"]
    assert (unknown["code"], undeclared["code"], listing["code"]) == (
        INVALID_PARAMS, MISSING_CLIENT_CAPABILITY, METHOD_NOT_FOUND,
    )
    assert undeclared["data"]["requiredCapabilities"] == {"extensions": TASKS}


def test_stdio_cancellation_stops_the_call_and_sends_no_answer():
    """serve_stdio must read the cancel while the call is still running."""

    executor = GatedExecutor()
    lines = [
        json.dumps(call("photoctl_stats")),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}}),
        json.dumps(message("tools/list", request_id=2)),
    ]

    class Client:
        """Sends the cancel only once the call is running, as a person would."""

        def readline(self):
            if len(lines) == 2:
                executor.started.wait(5)
            return lines.pop(0) + "\n" if lines else ""

    out = io.StringIO()
    runner = threading.Thread(
        target=serve_stdio,
        args=(Dispatcher(executor=executor),), kwargs={"stdin": Client(), "stdout": out}, daemon=True,
    )
    runner.start()
    runner.join(5)
    executor.release.set()
    assert not runner.is_alive()
    assert [json.loads(line)["id"] for line in out.getvalue().splitlines()] == [2]


def test_a_call_cancelled_while_it_waits_for_a_worker_never_runs():
    """The fifth call waits for one of four workers. Its cancel was lost, and
    an export then ran after the user had stopped it."""

    dispatcher = Dispatcher(executor=GatedExecutor())
    waiting = call("photoctl_stats")
    dispatcher.announce(waiting)
    dispatcher.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}})
    assert dispatcher.handle(waiting) is None
    assert not dispatcher.executor.started.is_set()
    dispatcher.executor.release.set()
    assert "result" in dispatcher.handle(waiting), "the id can be used again"


def test_cancelling_closes_the_host_connection(monkeypatch):
    """The host stops when its caller hangs up, so the socket must close."""

    started, hung = threading.Event(), threading.Event()

    def handler(request):
        started.set()
        hung.wait(5)
        return ok_run("{}")

    cancel = threading.Event()
    executor = Executor()
    from photoctl.mcp.catalog import TOOLS_BY_NAME

    with FakeCapabilityHost(handler) as host:
        host.install(monkeypatch)
        threading.Thread(target=lambda: (started.wait(5), cancel.set()), daemon=True).start()
        began = time.monotonic()
        with pytest.raises(RequestCancelled):
            executor.call_tool(TOOLS_BY_NAME["photoctl_stats"], {}, cancel)
        took = time.monotonic() - began
        hung.set()
    executor.close()
    assert took < 3


# --- files in the request -------------------------------------------------

PHOTO = b"not really a photo"


def file_input(content=PHOTO, **changes):
    value = {
        "id": "f1", "name": "IMG_1.JPG", "mimeType": "image/jpeg", "size": len(content),
        "digest": {"algorithm": "sha-256", "value": base64url(hashlib.sha256(content).digest())},
        **changes,
    }
    return {key: item for key, item in value.items() if item is not None}


def inline(content=PHOTO, **changes):
    return file_input(content, data=base64.b64encode(content).decode(), **changes)


@pytest.fixture
def ready():
    dispatcher = Dispatcher(executor=GatedExecutor())
    dispatcher.executor.release.set()
    return dispatcher


def test_a_file_in_the_request_reaches_the_tool_and_is_deleted(ready):
    result = ready.handle(call("photoctl_match", {"file": inline(name="../../IMG_1.JPG")}))["result"]
    assert result["isError"] is False
    assert ready.executor.read == PHOTO
    assert ready.executor.arguments["_name"] == "IMG_1.JPG"
    assert list(uploads_dir().iterdir()) == []


@pytest.mark.parametrize(
    "file",
    [
        inline(size=3),
        inline(digest={"algorithm": "sha-256", "value": "wrong"}),
        {**inline(), "data": "***"},
        file_input(),  # no data, and stdio has no upload address
        inline(b""),
        file_input(size=MAX_FILE_BYTES + 1),
    ],
)
def test_a_file_that_does_not_add_up_is_a_tool_error(ready, file):
    result = ready.handle(call("photoctl_match", {"file": file}, FILES))["result"]
    assert result["isError"] is True
    assert ready.executor.arguments == {}, "the tool must not run"


def test_only_an_app_that_sends_files_sees_the_file_form(ready):
    def schema(extensions):
        tools = ready.handle(message("tools/list", extensions=extensions))["result"]["tools"]
        return next(tool for tool in tools if tool["name"] == "photoctl_match")["inputSchema"]["properties"]["file"]

    assert "x-mcp-file" in json.dumps(schema(FILES))
    assert "x-mcp-file" not in json.dumps(schema({}))


# --- over HTTP ------------------------------------------------------------


class Endpoint:
    def __init__(self):
        self.executor = GatedExecutor()
        self.executor.release.set()
        self.server = MCPHTTPServer(("127.0.0.1", 0), token="secret", executor=self.executor)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def send(self, verb, path, body=None, headers=None, token="secret"):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        sent = {"Authorization": f"Bearer {token}", **(headers or {})}
        try:
            connection.request(verb, path, body=body, headers={k: v for k, v in sent.items() if v is not None})
            response = connection.getresponse()
            return response.status, response.read(), response.headers
        finally:
            connection.close()

    def post(self, body, **headers):
        params = body["params"]
        name = params.get("name") or params.get("taskId") or params.get("uri")
        headers = {
            "MCP-Protocol-Version": MODERN_VERSION, "Mcp-Method": body["method"], "Mcp-Name": name, **headers,
        }
        status, raw, _ = self.send("POST", "/", json.dumps(body), headers)
        return status, json.loads(raw)


@pytest.fixture
def endpoint():
    made = Endpoint()
    yield made
    made.server.shutdown()
    made.server.server_close()


def ask_to_upload(endpoint, file=None):
    body = call("photoctl_match", {"file": file or file_input()}, FILES)
    result = endpoint.post(body)[1]["result"]
    return body, result, result["_meta"][FILES_EXTENSION]["uploads"][0]


def test_an_upload_round_trip(endpoint):
    body, asked, target = ask_to_upload(endpoint)
    assert asked["resultType"] == "input_required"
    assert (target["fileId"], target["method"], target["credentials"]) == ("f1", "PUT", "include")
    body["params"]["requestState"] = asked["requestState"]

    # Too early: a tool error, and the same state still works afterwards.
    assert endpoint.post(body)[1]["result"]["isError"] is True
    assert endpoint.send("PUT", target["path"], PHOTO, token="wrong")[0] == 401
    assert endpoint.send("PUT", target["path"], b"short")[0] == 400
    assert endpoint.send("PUT", target["path"], PHOTO)[0] == 201
    assert endpoint.send("PUT", target["path"], PHOTO)[0] == 409

    result = endpoint.post(body)[1]["result"]
    assert result["isError"] is False
    assert endpoint.executor.read == PHOTO
    assert list(uploads_dir().iterdir()) == []
    assert endpoint.post(body)[1]["error"]["code"] == INVALID_PARAMS, "a state works once"


def test_a_state_belongs_to_one_call_and_its_bytes(endpoint):
    body, asked, target = ask_to_upload(endpoint)
    assert endpoint.send("PUT", target["path"], PHOTO[::-1])[0] == 201
    body["params"]["requestState"] = asked["requestState"]
    assert "SHA-256" in json.dumps(endpoint.post(body)[1]["result"])

    other = call("photoctl_match", {"file": file_input(), "icloud": True}, FILES, requestState=asked["requestState"])
    forged = call("photoctl_match", {"file": file_input()}, FILES, requestState=asked["requestState"][:-2] + "xx")
    elsewhere = call("photoctl_stats", {}, FILES, requestState=asked["requestState"])
    for wrong in (other, forged, elsewhere):
        assert endpoint.post(wrong)[1]["error"]["code"] == INVALID_PARAMS


def test_an_app_that_cannot_upload_is_told_what_is_missing(endpoint):
    status, reply = endpoint.post(call("photoctl_match", {"file": file_input()}))
    assert (status, reply["error"]["code"]) == (400, MISSING_CLIENT_CAPABILITY)


def test_another_device_cannot_probe_paths_outside_the_export_folders(endpoint, tmp_path):
    allowed = tmp_path / "exports"
    allowed.mkdir()
    preferences.set_export_folders([str(allowed)])
    (allowed / "in.jpg").write_bytes(PHOTO)
    (allowed / "out.jpg").symlink_to("/etc/hosts")
    assert "result" in endpoint.post(call("photoctl_match", {"file": str(allowed / "in.jpg")}))[1]
    for path in ("/etc/hosts", str(allowed / "out.jpg"), f"{allowed}/../secret.jpg", "in.jpg"):
        assert endpoint.post(call("photoctl_match", {"file": path}))[1]["error"]["code"] == INVALID_PARAMS


def test_an_export_offers_its_files_until_they_change(endpoint, tmp_path):
    exported = tmp_path / "IMG_1.HEIC"
    exported.write_bytes(PHOTO)
    sha = hashlib.sha256(PHOTO).hexdigest()
    endpoint.executor.payload = {"items": [{"status": "exported", "path": str(exported), "sha256": sha}]}
    preferences.set_export_folders([str(tmp_path)])
    arguments = {"asset_id": "42", "destination": str(tmp_path)}

    result = endpoint.post(call("photoctl_export", arguments, FILES))[1]["result"]
    [offer] = result["_meta"][FILES_EXTENSION]["downloads"]
    assert (offer["name"], offer["mimeType"], offer["size"]) == ("IMG_1.HEIC", "image/heic", len(PHOTO))
    status, body, headers = endpoint.send("GET", offer["path"])
    assert (status, body, headers["Content-Type"]) == (200, PHOTO, "image/heic")
    assert endpoint.send("GET", offer["path"], token="wrong")[0] == 401
    exported.unlink()
    exported.write_bytes(b"someone else's")
    assert endpoint.send("GET", offer["path"])[0] == 404

    unasked = endpoint.post(call("photoctl_export", arguments))[1]["result"]
    assert FILES_EXTENSION not in unasked.get("_meta", {}), "an app that did not ask for downloads gets none"


def test_a_call_must_repeat_its_name_in_the_header(endpoint):
    for headers in ({"Mcp-Name": None}, {"Mcp-Name": "photoctl_search"}):
        status, reply = endpoint.post(call("photoctl_stats"), **headers)
        assert (status, reply["error"]["code"]) == (400, HEADER_MISMATCH)


def test_spaces_around_a_header_value_do_not_count(endpoint):
    assert endpoint.post(call("photoctl_stats"), **{"Mcp-Name": "  photoctl_stats  "})[0] == 200


def test_an_upload_nobody_came_back_for_is_deleted(endpoint, monkeypatch):
    from photoctl.mcp import uploads

    _, _, target = ask_to_upload(endpoint)
    assert endpoint.send("PUT", target["path"], PHOTO)[0] == 201
    left_behind = uploads_dir() / "from-a-stopped-server"
    left_behind.write_bytes(PHOTO)
    later = time.time() + 6 * 60 * 60
    monkeypatch.setattr(uploads.time, "time", lambda: later)
    endpoint.server._next_sweep = 0  # what the endpoint does every ten minutes
    deadline = time.monotonic() + 5
    while list(uploads_dir().iterdir()) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert list(uploads_dir().iterdir()) == []


def test_closing_waits_for_a_task_to_delete_its_file(slow):
    slow.handle(call("photoctl_match", {"file": inline()}, TASKS))
    assert len(list(uploads_dir().iterdir())) == 1
    slow.close()
    assert list(uploads_dir().iterdir()) == []
