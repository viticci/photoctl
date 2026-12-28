"""Transport-agnostic MCP dispatcher."""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from ..broker import RequestCancelled
from .catalog import FILE_ARGUMENT, ToolSpec, available_tools
from .discovery import PROMPTS, RESOURCE_NOT_FOUND, RESOURCE_TEMPLATES, RESOURCES, get_prompt, read_resource
from .executor import Executor
from .files import FILES_EXTENSION, FileInputError, decode_inline, parse_file_input
from .jsonrpc import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    MISSING_CLIENT_CAPABILITY,
    JsonRpcError,
    error_response,
    is_notification,
    result_response,
    validate_request,
)
from .protocol import (
    BATCH_LEGACY_VERSIONS,
    SERVER_INFO_META,
    SERVER_INSTRUCTIONS,
    STDIO,
    TASK_METHODS,
    TASKS_EXTENSION,
    ProtocolContext,
    Transport,
    connection_server_info,
    context_for_message,
    server_capabilities,
    wrap_result,
)
from .results import envelope, text_content
from .schema import validate_arguments
from .skills import SKILL_SCHEME, read_skill_file, skill_get, skills_list
from .tasks import INTERNAL_MESSAGE, TASK_AFTER_SECONDS, Call, TaskStore
from .uploads import FileTransfers

_DEBUG = os.environ.get("PHOTOCTL_MCP_DEBUG", "").strip().lower() in {"1", "true", "yes", "on"}


def debug(message: str) -> None:
    if _DEBUG:
        sys.stderr.write(f"[photoctl mcp] {message}\n")
        sys.stderr.flush()


class Dispatcher:
    """Answers MCP messages for one client, or for the stateless HTTP endpoint."""

    def __init__(
        self,
        *,
        executor: Executor | None = None,
        transport: Transport = STDIO,
        transfers: FileTransfers | None = None,
    ):
        self.executor = executor or Executor()
        self.transport = transport
        self._transfers = transfers
        self.tasks = TaskStore()
        self.task_after = TASK_AFTER_SECONDS
        self.legacy_version: str | None = None
        self.legacy_capabilities: dict[str, Any] = {}
        self._running: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    @property
    def transfers(self) -> FileTransfers:
        # Made on first use: most stdio servers never see a file.
        with self._lock:
            if self._transfers is None:
                self._transfers = FileTransfers()
            return self._transfers

    def announce(self, message: Any) -> None:
        """Note a tool call that waits for a worker, so it can be cancelled
        before it starts."""

        if isinstance(message, dict) and message.get("method") == "tools/call" and "id" in message:
            with self._lock:
                self._running.setdefault(repr(message["id"]), threading.Event())

    def close(self) -> None:
        """The client is gone: stop its tasks. Calls still waiting finish."""

        self.tasks.close()

    def handle(self, message: Any) -> dict[str, Any] | None:
        try:
            request = validate_request(message)
        except JsonRpcError as exc:
            if isinstance(message, dict) and is_notification(message):
                return None
            return error_response(exc.request_id, exc.code, str(exc), data=exc.data)
        request_id = request.get("id")
        method = request["method"]
        notification = is_notification(request)
        try:
            context = context_for_message(
                request, legacy_version=self.legacy_version, legacy_capabilities=self.legacy_capabilities
            )
            if notification:
                debug(f"notification {method}")
                if method == "notifications/cancelled":
                    self._cancel(request.get("params"))
                return None
            debug(f"request {request_id} {method}")
            result = self._dispatch(method, request, context)
        except RequestCancelled:
            return None
        except JsonRpcError as exc:
            if notification:
                return None
            return error_response(request_id, exc.code, str(exc), data=exc.data)
        except Exception as exc:  # noqa: BLE001
            # The message can name local paths, and a remote caller reads it.
            debug(f"internal error: {exc!r}")
            return error_response(request_id, INTERNAL_ERROR, INTERNAL_MESSAGE)
        finally:
            if not notification:
                with self._lock:
                    self._running.pop(repr(request_id), None)
        return result_response(request_id, wrap_result(result, context))

    def _cancel(self, params: Any) -> None:
        """Stop one running tool call. Over HTTP this does nothing: the
        endpoint is shared, and two clients can use the same request id."""

        request_id = params.get("requestId") if isinstance(params, dict) else None
        with self._lock:
            event = self._running.get(repr(request_id))
        if event is not None:
            event.set()

    def batch_allowed(self, messages: list[Any]) -> bool:
        if self.legacy_version in BATCH_LEGACY_VERSIONS:
            return True
        for item in messages:
            if isinstance(item, dict) and item.get("method") == "initialize":
                params = item.get("params") if isinstance(item.get("params"), dict) else {}
                return params.get("protocolVersion") in BATCH_LEGACY_VERSIONS
        return False

    def _dispatch(self, method: str, request: dict[str, Any], context: ProtocolContext) -> dict[str, Any]:
        params = request.get("params") if isinstance(request.get("params"), dict) else {}
        if method == "initialize":
            if context.is_modern:
                raise JsonRpcError(
                    METHOD_NOT_FOUND,
                    "initialize is a legacy method; use per-request _meta with server/discover.",
                    data={"supported": [context.version]},
                )
            self.legacy_version = context.version
            self.legacy_capabilities = context.client_capabilities
            return {
                "protocolVersion": context.version,
                "capabilities": server_capabilities(context, self.transport),
                "serverInfo": connection_server_info(context.version),
                "instructions": SERVER_INSTRUCTIONS,
            }
        if method == "server/discover":
            return {
                "supportedVersions": [context.version],
                "capabilities": server_capabilities(context, self.transport),
                "instructions": SERVER_INSTRUCTIONS,
                "_meta": {SERVER_INFO_META: connection_server_info(context.version)},
            }
        if method == "ping":
            return {}  # 2026-07-28 has no ping, but some clients still send it.
        if method == "tools/list":
            return {"tools": [spec.descriptor(files=context.files is not None) for spec in available_tools()]}
        if method == "tools/call":
            return self._tools_call(params, request.get("id"), context)
        if context.is_modern and method in TASK_METHODS:
            return self._task(method, params, context)
        if method == "resources/list":
            return {"resources": RESOURCES}
        if method == "resources/templates/list":
            return {"resourceTemplates": RESOURCE_TEMPLATES}
        if method == "resources/read":
            uri = params.get("uri")
            if not isinstance(uri, str) or not uri:
                raise JsonRpcError(INVALID_PARAMS, "resources/read requires uri")
            if context.is_modern and uri.startswith(SKILL_SCHEME):
                return read_skill_file(uri)
            try:
                return read_resource(uri, self.executor)
            except JsonRpcError as exc:
                # 2026-07-28 moved "resource not found" from -32002 to -32602.
                if context.is_modern and exc.code == RESOURCE_NOT_FOUND:
                    raise JsonRpcError(INVALID_PARAMS, str(exc), data=exc.data) from exc
                raise
        if context.is_modern and method == "skills/list":
            return skills_list()
        if context.is_modern and method == "skills/get":
            return skill_get(params.get("uri"))
        if method == "prompts/list":
            return {"prompts": PROMPTS}
        if method == "prompts/get":
            name = params.get("name")
            if not isinstance(name, str) or not name:
                raise JsonRpcError(INVALID_PARAMS, "prompts/get requires name")
            arguments = params.get("arguments")
            if arguments is not None and not isinstance(arguments, dict):
                raise JsonRpcError(INVALID_PARAMS, "prompts/get arguments must be an object")
            return get_prompt(name, arguments)
        raise JsonRpcError(METHOD_NOT_FOUND, f"Method not found: {method}")

    def _tools_call(self, params: dict[str, Any], request_id: Any, context: ProtocolContext) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise JsonRpcError(INVALID_PARAMS, "tools/call requires name")
        tools = {tool.name: tool for tool in available_tools()}
        spec = tools.get(name)
        if spec is None:
            raise JsonRpcError(INVALID_PARAMS, f"Unknown tool: {name}", data={"availableTools": list(tools)})
        arguments = validate_arguments(spec.input_schema, params.get("arguments"))
        cancel = threading.Event()
        if not self.transport.remote:
            with self._lock:
                cancel = self._running.setdefault(repr(request_id), cancel)
        if cancel.is_set():
            raise RequestCancelled
        staged: Path | None = None
        if isinstance(arguments.get(FILE_ARGUMENT), dict):
            try:
                received = self._receive_file(spec, arguments, params.get("requestState"), context)
            except FileInputError as exc:
                return _refused(spec.name, str(exc))
            if isinstance(received, dict):
                return received  # The app uploads the file, then calls again.
            staged, file_name = received
            arguments = {**arguments, FILE_ARGUMENT: str(staged), "_name": file_name}
        elif "requestState" in params:
            raise JsonRpcError(INVALID_PARAMS, "requestState belongs to a different tool call")
        elif self.transport.remote and FILE_ARGUMENT in arguments:
            arguments = {**arguments, FILE_ARGUMENT: _remote_path(arguments[FILE_ARGUMENT])}

        downloads = self.transport.transfers and "download" in (context.files or {})

        def work() -> dict[str, Any]:
            try:
                payload = dict(self.executor.call_tool(spec, arguments, cancel))
            finally:
                if staged is not None:
                    staged.unlink(missing_ok=True)
            return self._result(payload, downloads)

        return self._run(spec, work, cancel, context)

    def _run(
        self, spec: ToolSpec, work: Callable[[], dict[str, Any]], cancel: threading.Event, context: ProtocolContext
    ) -> dict[str, Any]:
        """The call's result, or a task when the app supports tasks and the
        call is still running after a few seconds."""

        if not context.tasks:
            return work()
        call = Call(spec.title, work, cancel)
        if not call.wait(self.task_after) and self.tasks.add(call):
            return {"resultType": "task", **call.fields()}
        call.wait()
        return call.outcome()

    def _result(self, payload: dict[str, Any], downloads: bool) -> dict[str, Any]:
        # An image rides as its own content block, never as base64 inside
        # the JSON text a client may read aloud or log.
        extra = payload.pop("_content", [])
        result: dict[str, Any] = {
            "content": [*extra, {"type": "text", "text": text_content(payload)}],
            "structuredContent": payload,
            "isError": not payload["succeeded"],
        }
        if downloads and payload["tool"] == "photoctl_export" and isinstance(payload["result"], dict):
            offers = [
                self.transfers.offer_download(Path(item["path"]), item["sha256"])
                for item in payload["result"].get("items") or []
                if item.get("status") == "exported"
            ]
            if any(offers):
                result["_meta"] = {FILES_EXTENSION: {"downloads": [offer for offer in offers if offer]}}
        return result

    def _receive_file(
        self, spec: ToolSpec, arguments: dict[str, Any], request_state: Any, context: ProtocolContext
    ) -> dict[str, Any] | tuple[Path, str]:
        """The app's file on disk and its name, or the request to upload it."""

        file = parse_file_input(arguments[FILE_ARGUMENT])
        limit = self.transport.max_inline_bytes
        if file.data is not None:
            if request_state is not None:
                raise JsonRpcError(INVALID_PARAMS, "requestState belongs to a different tool call")
            if file.size > limit:
                raise FileInputError(f"The file is {file.size} bytes; this connection takes {limit} in a request.")
            return self.transfers.keep_inline(decode_inline(file)), file.name
        if not self.transport.transfers:
            raise FileInputError(
                f"The file came without data. Over this connection, send up to {limit} bytes of data in the "
                "request, or pass the file's path."
            )
        if request_state is not None:
            return self.transfers.take_upload(request_state, spec.name, arguments, file), file.name
        if "upload" not in (context.files or {}):
            raise _needs({FILES_EXTENSION: {"upload": {}}})
        return self.transfers.request_upload(spec.name, arguments, file)

    def _task(self, method: str, params: dict[str, Any], context: ProtocolContext) -> dict[str, Any]:
        if not context.tasks:
            raise _needs({TASKS_EXTENSION: {}})
        call = self.tasks.get(params.get("taskId"))
        if method == "tasks/get":
            return call.detail()
        if method == "tasks/cancel":
            call.cancel.set()
        # tasks/update answers a task's question, and these never ask one.
        return {}


def _needs(extensions: dict[str, Any]) -> JsonRpcError:
    return JsonRpcError(MISSING_CLIENT_CAPABILITY, data={"requiredCapabilities": {"extensions": extensions}})


def _refused(tool: str, message: str) -> dict[str, Any]:
    """A tool error for a file that cannot be used. The tool did not run."""

    error = json.dumps({"status": "error", "code": "invalid_argument", "message": message})
    payload = envelope(tool=tool, exit_code=2, stdout="", stderr=error, duration_seconds=0)
    return {"content": [{"type": "text", "text": text_content(payload)}], "structuredContent": payload, "isError": True}


def _remote_path(path: str) -> str:
    """A path another device may name: only inside the allowed export folders.

    Anywhere else, the answer would tell whoever holds the token which files
    exist on this Mac, their sizes, and their hashes.
    """

    from .. import preferences
    from ..export import allowed_folder

    resolved = os.path.realpath(os.path.expanduser(path))
    if not path.startswith(("/", "~")) or allowed_folder(resolved, preferences.export_folders()) is None:
        raise JsonRpcError(
            INVALID_PARAMS,
            "From another device, file must be an uploaded file or a path inside an allowed export folder.",
        )
    return resolved


def batch_error() -> dict[str, Any]:
    return error_response(None, INVALID_REQUEST, "JSON-RPC batches are not accepted for this protocol version")
