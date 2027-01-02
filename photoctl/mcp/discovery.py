"""MCP resources and prompts: what an agent can read or start from
without knowing the tools yet.

Resources are small and built from the same tools: the capability report,
a short guide, and templates for one asset's record and its preview.
Prompts are three starting points for the questions PhotoCTL answers
best. Nothing here installs anything or changes a setting.
"""

from __future__ import annotations

import datetime as _dt
import json
from typing import Any
from urllib.parse import unquote

from ..exit_codes import USAGE_EXIT_CODE, exit_code_for
from .catalog import TOOLS_BY_NAME
from .jsonrpc import INTERNAL_ERROR, INVALID_PARAMS, JsonRpcError

#: MCP's code for a resource that does not exist.
RESOURCE_NOT_FOUND = -32002

ASSET_PREFIX = "photoctl://asset/"

GUIDE = """\
# PhotoCTL for agents

PhotoCTL reads the Apple Photos library on this Mac. It never changes the
library. `photoctl_export` is the one tool that writes, and it writes new
files inside the folders the user allowed (`~/Pictures/PhotoCTL` unless they
changed the list). It never replaces a file.

- Rows carry a numeric `id`. Pass it to photoctl_show, photoctl_info,
  photoctl_lookup (several at once), photoctl_preview (see the image), and
  photoctl_export (copy the files).
- photoctl_recent, photoctl_search and photoctl_favorites answer one page
  at a time. While `nextCursor` is present there is more: pass it back as
  `cursor` with the same filters. `coverage.complete` is true only at the
  end. A page is never the whole library unless it says so.
- photoctl_selection returns at most 500 selected items. When `truncated`
  is true, call it with `cursor: "start"` and follow `nextCursor` the same
  way. `stale_cursor` means the selection changed: start again.
- Search text matches filenames, album titles, captions and keywords.
  `text_in_image` and `label` are read by Vision on this Mac, at most 100
  images a page. `coverage.unreadable` counts images that were not read:
  they are unknown, not misses.
- `sort: added` and `added_since` use the date an asset joined the library
  (macOS 26). Fields a Mac cannot read are listed in `unsupported`.
- photoctl_duplicates groups the same file imported twice. Only `exact`
  groups (with `verify: true`) are byte-identical.
- photoctl_match takes a photo or video file and says whether the library
  already has it. Only `exact` means the same bytes; `complete: false`
  means a copy could still exist.
- iCloud downloads happen only when a tool is called with `icloud: true`.
- If the Capability Host is unavailable, call photoctl_doctor and follow
  its fix. Never grant Photos to Terminal, Python, or the AI app.
"""

RESOURCES = [
    {
        "uri": "photoctl://capabilities",
        "name": "capabilities",
        "title": "PhotoCTL capabilities",
        "description": "What this Mac's PhotoCTL can read: features, metadata fields, and the permissions each needs.",
        "mimeType": "application/json",
    },
    {
        "uri": "photoctl://guide",
        "name": "guide",
        "title": "PhotoCTL agent guide",
        "description": "How to page, what search matches, and what the tools never do.",
        "mimeType": "text/markdown",
    },
]

RESOURCE_TEMPLATES = [
    {
        "uriTemplate": "photoctl://asset/{id}",
        "name": "asset",
        "title": "Asset record",
        "description": "The full record for one asset. Prefer the numeric id; percent-encode a Photos identifier.",
        "mimeType": "application/json",
    },
    {
        "uriTemplate": "photoctl://asset/{id}/preview",
        "name": "asset-preview",
        "title": "Asset preview",
        "description": "A 1024-pixel JPEG preview of one asset, from what is on this Mac. Not the original file.",
        "mimeType": "image/jpeg",
    },
]

PROMPTS = [
    {
        "name": "find-text-in-screenshots",
        "title": "Find text in screenshots",
        "description": "Find screenshots whose image contains some text, reading them with Vision.",
        "arguments": [{"name": "text", "description": "The text to look for, for example invoice.", "required": True}],
    },
    {
        "name": "recent-imports",
        "title": "What was added recently",
        "description": "List what joined the library in the last few days, newest first.",
        "arguments": [{"name": "days", "description": "How many days back. Default 7.", "required": False}],
    },
    {
        "name": "find-duplicates",
        "title": "Find duplicate photos",
        "description": "Find files imported more than once, and confirm which are exact copies.",
        "arguments": [],
    },
]


def read_resource(uri: str, executor: Any) -> dict[str, Any]:
    if uri == "photoctl://guide":
        return _text(uri, "text/markdown", GUIDE)
    if uri == "photoctl://capabilities":
        payload = executor.call_tool(TOOLS_BY_NAME["photoctl_capabilities"], {})
        return _text(uri, "application/json", json.dumps(payload.get("result"), ensure_ascii=False))
    if uri.startswith(ASSET_PREFIX):
        rest = uri[len(ASSET_PREFIX) :]
        token = unquote(rest[: -len("/preview")] if rest.endswith("/preview") else rest)
        if token and rest.endswith("/preview"):
            payload = executor.call_tool(TOOLS_BY_NAME["photoctl_preview"], {"asset_id": token})
            image = next((block for block in payload.get("_content", []) if block.get("type") == "image"), None)
            if image is None:
                _raise_for(payload, uri)
            return {"contents": [{"uri": uri, "mimeType": image["mimeType"], "blob": image["data"]}]}
        if token:
            payload = executor.call_tool(TOOLS_BY_NAME["photoctl_info"], {"asset_id": token})
            if not payload.get("succeeded"):
                _raise_for(payload, uri)
            return _text(uri, "application/json", json.dumps(payload.get("result"), ensure_ascii=False))
    raise JsonRpcError(RESOURCE_NOT_FOUND, f"Resource not found: {uri}", data={"uri": uri})


def get_prompt(name: str, arguments: dict[str, Any] | None, *, today: _dt.date | None = None) -> dict[str, Any]:
    arguments = arguments or {}
    if name == "find-text-in-screenshots":
        text = str(arguments.get("text") or "").strip()
        if not text:
            raise JsonRpcError(INVALID_PARAMS, "find-text-in-screenshots needs text")
        body = (
            f"Find screenshots in my Photos library whose image contains the text {json.dumps(text)}. "
            f'Call photoctl_search with subtype "screenshot" and text_in_image {json.dumps(text)}. '
            "Each page reads at most 100 images; call again with its nextCursor until coverage.complete "
            "is true or you have enough matches. Report coverage.unreadable honestly: those images were "
            "not read. Do not pass icloud: true unless I agree to downloads. Show me the best matches "
            "with photoctl_preview."
        )
    elif name == "recent-imports":
        value = arguments.get("days")
        # Only a missing or empty value means the default: `days: 0` is a
        # mistake, not "7". `isdigit` also accepts digits like "²", which
        # `int` then refuses, so the digits must be ASCII.
        raw = "7" if value is None or value == "" else str(value).strip()
        if isinstance(value, bool) or not (raw.isascii() and raw.isdigit()) or not 1 <= int(raw) <= 3650:
            raise JsonRpcError(INVALID_PARAMS, "days must be a whole number from 1 to 3650")
        since = (today or _dt.date.today()) - _dt.timedelta(days=int(raw))
        body = (
            f"List what was added to my Photos library since {since.isoformat()}. Call photoctl_recent "
            f'with sort "added" and added_since "{since.isoformat()}", and follow nextCursor to the end. '
            "Summarize by day and by type (photos, videos, screenshots), and preview a few highlights "
            "with photoctl_preview."
        )
    elif name == "find-duplicates":
        body = (
            "Find photos and videos in my library that are the same file imported more than once. Call "
            "photoctl_duplicates, then again with verify: true for the groups worth confirming. Only "
            "exact groups are byte-identical; say which groups are unverified and why. PhotoCTL cannot "
            "delete anything: list which copy you would keep in each group and why."
        )
    else:
        raise JsonRpcError(INVALID_PARAMS, f"Unknown prompt: {name}", data={"prompts": [p["name"] for p in PROMPTS]})
    description = next(prompt["description"] for prompt in PROMPTS if prompt["name"] == name)
    return {"description": description, "messages": [{"role": "user", "content": {"type": "text", "text": body}}]}


def _text(uri: str, mime_type: str, text: str) -> dict[str, Any]:
    return {"contents": [{"uri": uri, "mimeType": mime_type, "text": text}]}


def _raise_for(payload: dict[str, Any], uri: str) -> None:
    result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    stderr = payload.get("stderr") or ""
    code = result.get("code")
    message = result.get("message")
    if not code:
        try:
            error = json.loads(stderr)
            code, message = error.get("code"), error.get("message")
        except (ValueError, AttributeError):
            pass
    if code == "not_found":
        raise JsonRpcError(RESOURCE_NOT_FOUND, message or f"Resource not found: {uri}", data={"uri": uri})
    # A malformed id is the caller's mistake; a host that is down, busy, or
    # denied is not, and must not read as a bad request.
    error = INVALID_PARAMS if exit_code_for(code) == USAGE_EXIT_CODE else INTERNAL_ERROR
    raise JsonRpcError(error, message or f"Could not read {uri}", data={"uri": uri, "code": code})
