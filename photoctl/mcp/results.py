"""Tool result envelopes.

MCP has no paging for `tools/call`. Cursors exist for the list
operations only (`tools/list`, `resources/list`, `prompts/list`,
`resources/templates/list`), and the draft's `resultType` is
`complete` or `input_required` — there is no partial tool result. A
result that does not fit therefore has to say so inside its own
payload: whole rows the caller can still parse, the count it did not
get, and the argument that fetches the rest.

Never hand back a clipped JSON string as the only copy of the data.
"""

from __future__ import annotations

import json
from typing import Any

from ..commands import MAX_OFFSET
from ..jsonutil import RESULT_BYTE_LIMIT, STDERR_BYTE_LIMIT, clip, parse_json, wrap_list


def envelope(
    *,
    tool: str,
    exit_code: int,
    stdout: str,
    stderr: str,
    duration_seconds: float,
    offset: int | None = None,
    max_offset: int = MAX_OFFSET,
) -> dict[str, Any]:
    """Build one tool result.

    `offset` is the row this call started at, for the verbs that page
    with `--offset`, and `max_offset` the largest offset that verb takes.
    Pass None for a verb that cannot page; the result then says the rows
    were dropped without offering an offset that would not work.
    """

    result: Any = {}
    text = ""
    truncated = False
    parsed = parse_json(stdout)
    if parsed is None:
        text, truncated = clip(stdout, RESULT_BYTE_LIMIT)
    else:
        result, truncated = _structured(wrap_list(parsed), offset=offset, max_offset=max_offset)
    stderr, stderr_truncated = clip(stderr, STDERR_BYTE_LIMIT)
    return {
        "tool": tool,
        "exitCode": int(exit_code),
        "succeeded": exit_code == 0,
        "result": result,
        "stdout": text,
        "stderr": stderr,
        "durationSeconds": round(duration_seconds, 6),
        "truncated": truncated or stderr_truncated,
    }


def explain_cut_selection(result: Any, *, tool: str) -> None:
    """Say how to get the rest when a selection read without a cursor stopped early."""

    if not isinstance(result, dict) or result.get("truncated") is not True or "coverage" in result:
        return
    read = len(result.get("items") or []) + len(result.get("notInLibrary") or [])
    how = (
        'Call again with cursor "start", then pass each nextCursor back as cursor'
        if tool == "photoctl_selection"
        else "Run it again with --cursor start, then pass each nextCursor back as --cursor"
    )
    result["note"] = (
        f"Incomplete: this holds {read} of {result.get('selected')} selected items. "
        f"{how}, to read all of them."
    )


def text_content(structured: dict[str, Any]) -> str:
    return json.dumps(structured, ensure_ascii=False, separators=(",", ":"))


def _structured(parsed: Any, *, offset: int | None, max_offset: int) -> tuple[Any, bool]:
    """Return the result payload and whether rows were dropped from it."""

    if _encoded_length(parsed) <= RESULT_BYTE_LIMIT:
        return parsed, False
    key = _row_key(parsed)
    if key is None:
        # Nothing here is a row set, so there is no honest place to cut.
        # A whole oversized record beats a shredded one.
        return parsed, False
    return _window(parsed, key, offset=offset, max_offset=max_offset), True


def _row_key(parsed: Any) -> str | None:
    """The one member holding rows, when exactly one member does.

    A bare asset array arrives wrapped as `items`. `albums` carries its
    rows in `albums`. `folders` carries two lists at once, so trimming
    either would lose rows nobody could account for: it is left whole.
    """

    if not isinstance(parsed, dict):
        return None
    # A selection page has `notInLibrary` beside its rows. Only its pages are
    # shortened; the answer without a cursor stays whole.
    if "coverage" in parsed and "notInLibrary" in parsed and isinstance(parsed.get("items"), list):
        return "items"
    lists = [name for name, value in parsed.items() if isinstance(value, list)]
    return lists[0] if len(lists) == 1 else None


def _window(parsed: dict[str, Any], key: str, *, offset: int | None, max_offset: int) -> dict[str, Any]:
    """Keep the whole rows that fit and say what was left behind."""

    rows: list[Any] = parsed[key]
    window = dict(parsed)
    # A cursor points past every row the page read. With rows cut from it
    # the cursor would skip them, so it goes, and the note says to ask for
    # fewer rows instead.
    window.pop("nextCursor", None)
    if isinstance(window.get("coverage"), dict):
        window["coverage"] = {**window["coverage"], "complete": False}
    kept = _rows_that_fit(rows, RESULT_BYTE_LIMIT - _encoded_length(_shell(parsed, key)))
    while True:
        window[key] = rows[:kept]
        window["returned"] = kept
        window["truncated"] = True
        window["note"] = _note(len(rows), kept, offset=offset, max_offset=max_offset)
        if kept == 0 or _encoded_length(window) <= RESULT_BYTE_LIMIT:
            break
        kept -= 1
    following = _next_offset(offset, kept, max_offset)
    if following is not None:
        window["nextOffset"] = following
    return window


def _shell(parsed: dict[str, Any], key: str) -> dict[str, Any]:
    """The payload with no rows in it, plus room for what truncation adds."""

    empty = dict(parsed)
    empty[key] = []
    empty["returned"] = 0
    empty["truncated"] = True
    empty["nextOffset"] = 0
    empty["note"] = "x" * _NOTE_RESERVE
    return empty


def _rows_that_fit(rows: list[Any], budget: int) -> int:
    used = 0
    for index, row in enumerate(rows):
        used += _encoded_length(row) + 1  # the separating comma
        if used > budget:
            return index
    return len(rows)


def _note(total: int, kept: int, *, offset: int | None, max_offset: int) -> str:
    dropped = total - kept
    note = f"{total} rows were read and {kept} fit in one MCP result; {dropped} are not here."
    following = _next_offset(offset, kept, max_offset)
    if following is not None:
        return f"{note} Call again with offset {following} for the next rows."
    return f"{note} Ask for fewer rows, or narrow the query."


def _next_offset(offset: int | None, kept: int, max_offset: int) -> int | None:
    if offset is None or kept == 0:
        return None
    following = offset + kept
    return following if following <= max_offset else None


def _encoded_length(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


#: Worst-case size of the sentence `_note` writes, reserved before rows.
_NOTE_RESERVE = 160
