"""Collect photos for the user in one of three albums: to delete, the best, and to retouch.

Nothing is deleted here. The user opens the album in Photos and decides. Like
an edit, this waits for `photoctl edit on`.
"""

from __future__ import annotations

import time
from typing import Any

from .broker import HOST_UNHEALTHY_CODE, PROTOCOL_VERSION, CapabilityHostError, HostedBrokerError, _request

#: PhotoCTLCore.MarkAlbum holds the same names, titles, and number; a test keeps them equal.
ALBUMS = {"delete": "To Delete", "best": "Best Photos", "retouch": "To Retouch"}
MAX_MARK_PHOTOS = 100
DEFAULT_TIMEOUT = 120


def request_mark(mark: str, tokens: list[str], *, undo: bool = False, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    payload = {
        "protocolVersion": PROTOCOL_VERSION,
        "operation": "mark",
        "mark": mark,
        "assets": [str(token) for token in tokens],
        "undo": undo,
        "deadlineEpoch": time.time() + timeout,
    }
    try:
        response = _request(payload, timeout=timeout)
    except CapabilityHostError as exc:
        raise HostedBrokerError(exc.code, str(exc)) from exc
    if response.get("status") != "ok":
        raise HostedBrokerError(
            str(response.get("code") or HOST_UNHEALTHY_CODE),
            str(response.get("message") or "Capability Host error"),
        )
    return {key: response.get(key) for key in ("album", "ids", "favorites", "undone", "count")}


def human_lines(payload: dict[str, Any]) -> list[str]:
    word = "taken out of" if payload["undone"] else "in"
    lines = [f"{item}\t{word} {payload['album']}" for item in payload["ids"]]
    lines += [f"{item}\tleft alone: a favorite" for item in payload["favorites"]]
    return [*lines, f"{payload['album']} holds {payload['count']}.{' Nothing was deleted.' if payload['album'] == ALBUMS['delete'] else ''}"]
