"""Run photoctl commands for MCP tools."""

from __future__ import annotations

import contextlib
import io
import os
import signal
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any

from ..broker import RequestCancelled, cancelled_by
from ..commands import MAX_CATALOG_ROWS, MAX_OFFSET
from .catalog import ToolSpec, argv_for
from .jsonrpc import INVALID_PARAMS, JsonRpcError
from .lean import lean
from .results import envelope


#: The verbs whose rows page with --offset, and the largest offset each
#: accepts, so a cut result can say where to resume.
OFFSET_LIMITS = {
    "recent": MAX_OFFSET,
    "search": MAX_OFFSET,
    "favorites": MAX_OFFSET,
    "albums": MAX_CATALOG_ROWS,
}


def _verb(argv: list[str]) -> str | None:
    scanned = argv[: argv.index("--")] if "--" in argv else argv
    return next((item for item in scanned if not item.startswith("-")), None)


def _row_offset(argv: list[str]) -> int | None:
    """The row this call starts at, or None when the verb cannot page.

    Everything after `--` is search text, never a flag, so the scan
    stops there.
    """

    scanned = argv[: argv.index("--")] if "--" in argv else argv
    if _verb(argv) not in OFFSET_LIMITS or "--cursor" in scanned:
        return None
    for index, item in enumerate(scanned):
        raw = None
        if item == "--offset" and index + 1 < len(scanned):
            raw = scanned[index + 1]
        elif item.startswith("--offset="):
            raw = item.partition("=")[2]
        if raw is not None:
            try:
                return int(raw)
            except ValueError:
                return None
    return 0


def _is_cursor_page(result: Any) -> bool:
    return isinstance(result, dict) and "coverage" in result and isinstance(result.get("items"), list)


def _with_limit(argv: list[str], limit: int) -> list[str]:
    """`argv` asking for `limit` rows, the flag kept in front of any `--`."""

    cut = argv.index("--") if "--" in argv else len(argv)
    # Both parsers use the last value, including repeated --limit= forms.
    return [*argv[:cut], "--limit", str(limit), *argv[cut:]]


def _force_json(argv: list[str]) -> list[str]:
    """Add the output flags, in front of any `--`.

    Past the separator a flag is the caller's search text, so appending
    there would hand the parser two words it has to reject.
    """

    cut = argv.index("--") if "--" in argv else len(argv)
    forced = list(argv[:cut])
    text = list(argv[cut:])
    if "--json" not in forced and "--format=json" not in forced:
        forced.append("--json")
    if "--no-color" not in forced:
        forced.append("--no-color")
    return forced + text


class Executor:
    def __init__(self, *, isolate: bool = False):
        self.isolate = isolate
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="photoctl-mcp")

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    def call_tool(
        self, spec: ToolSpec, arguments: dict[str, Any], cancel: threading.Event | None = None
    ) -> dict[str, Any]:
        if spec.handler is not None:
            return self._work(cancel, spec.handler, arguments)
        try:
            argv = argv_for(spec.name, arguments)
        except ValueError as exc:
            raise JsonRpcError(INVALID_PARAMS, str(exc)) from exc
        return self.run(argv, tool=spec.name, arguments=arguments, cancel=cancel)

    def _work(self, cancel: threading.Event | None, function: Callable[..., Any], *arguments: Any) -> Any:
        """Run `function` on the one worker and wait for it.

        One worker for every tool, so the single-flight host sees one request
        at a time from this server. A cancelled call leaves the queue, or stops
        at its next host request. Raises RequestCancelled.
        """

        event = cancel or threading.Event()

        def work() -> Any:
            with cancelled_by(event):
                return function(*arguments)

        future = self._pool.submit(work)
        while cancel is not None and not wait([future], timeout=0.2).done:
            if cancel.is_set() and future.cancel():
                raise RequestCancelled
        return future.result()

    def run(
        self,
        argv: list[str],
        *,
        tool: str = "photoctl_run",
        arguments: dict[str, Any] | None = None,
        cancel: threading.Event | None = None,
    ) -> dict[str, Any]:
        def sent(value: Any) -> Any:
            return lean(value, tool, arguments or {})

        argv = _force_json(argv)
        started = time.perf_counter()
        exit_code, stdout, stderr = self._work(cancel, self._invoke, argv, cancel)
        payload = envelope(
            tool=tool,
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_seconds=time.perf_counter() - started,
            offset=_row_offset(argv),
            max_offset=OFFSET_LIMITS.get(_verb(argv) or "", MAX_OFFSET),
            sent=sent,
        )
        asked: int | None = None
        while payload["truncated"] and _is_cursor_page(payload["result"]) and payload["result"].get("returned"):
            # A cursor page too big for one result cannot be cut here: the
            # cursor it carries points past every row it read, and only the
            # host knows where a shorter page ends. Ask for as many rows as
            # fit, and hand back that page and its own cursor. A read that
            # reached the end had no cursor to leave room for, so that page
            # can be too big as well. Each turn asks for fewer rows; a host
            # that ignored the last limit is not asked again.
            fits = int(payload["result"]["returned"])
            if asked is not None and fits >= asked:
                break
            asked = fits
            shorter = _with_limit(argv, asked)
            exit_code, stdout, stderr = self._work(cancel, self._invoke, shorter, cancel)
            payload = envelope(
                tool=tool,
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                duration_seconds=time.perf_counter() - started,
                offset=None,
                sent=sent,
            )
            if _is_cursor_page(payload["result"]) and payload["result"].get("nextCursor") and not payload["truncated"]:
                payload["result"]["note"] = f"One result holds {asked} of these rows. nextCursor has the rest."
        return payload

    def _invoke(self, argv: list[str], cancel: threading.Event | None = None) -> tuple[int, str, str]:
        if self.isolate:
            process = subprocess.Popen(
                [sys.executable, "-B", "-I", "-S", "-c",
                 "import sys; sys.path.insert(0, " + repr(str(Path(__file__).resolve().parents[2])) +
                 "); from photoctl.cli import main; raise SystemExit(main())",
                 "--json", "--no-color", *argv],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            while True:
                try:
                    output, errors = process.communicate(timeout=0.2)
                    return process.returncode, output, errors
                except subprocess.TimeoutExpired:
                    if cancel is not None and cancel.is_set():
                        # As Ctrl-C does: the command removes its partial files.
                        process.send_signal(signal.SIGINT)
                        with contextlib.suppress(subprocess.TimeoutExpired):
                            process.communicate(timeout=5)
                        process.kill()
                        raise RequestCancelled from None

        from photoctl.cli import main as cli_main

        stdout = io.StringIO()
        stderr = io.StringIO()
        exit_code = 0
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                exit_code = int(cli_main(["--json", "--no-color", *argv]) or 0)
            except SystemExit as exc:
                if isinstance(exc.code, int):
                    exit_code = exc.code
                elif exc.code is not None:
                    exit_code = 1
                    stderr.write(str(exc.code))
            except Exception:  # noqa: BLE001
                # The traceback names local paths, and a remote caller reads
                # stderr. It goes to the server's own log only when debugging.
                exit_code = 1
                stderr.write("photoctl hit an internal error. Run `photoctl doctor --for-agent --json`.\n")
                if os.environ.get("PHOTOCTL_MCP_DEBUG"):
                    sys.__stderr__.write(traceback.format_exc())
        return exit_code, stdout.getvalue(), stderr.getvalue()
