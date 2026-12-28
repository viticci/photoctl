"""`photoctl_preview`: an asset's preview as an MCP image block.

The Capability Host already renders a derived JPEG for `--images`. This
returns it to a vision-capable client as a real image, with the size it was
drawn at. It is never the original file. The host uses the copy on this Mac when
it is good enough for the size asked for, and fetches a better one when not.
"""

from __future__ import annotations

import base64
import json
import struct
import time
from typing import Any

from ..broker import HostedBrokerError, request_preview, request_sheet, run_hosted
from ..commands import SHEET_COLUMNS
from ..exit_codes import exit_code_for

#: Claude reads a picture in squares of 28 pixels, one token each: 27 by 21 for
#: a photo at this size, about half of what 1024 pixels cost.
DEFAULT_WIDTH = 756
#: Several photos in one picture: 40 squares across, so 10 for each photo.
SHEET_WIDTH = 1120
#: A few are there to be compared: as large as one photo alone, or as fits.
COMPARE_WIDTHS = {1: DEFAULT_WIDTH, 2: 2 * DEFAULT_WIDTH, 3: 2048, 4: 2048}
MIME_TYPE = "image/jpeg"


def jpeg_size(data: bytes) -> tuple[int, int] | None:
    """Width and height from a JPEG's start-of-frame marker, or None."""

    if not data.startswith(b"\xff\xd8"):
        return None
    index = 2
    while index + 9 < len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        # SOF0-SOF15, except DHT (C4), JPG (C8) and DAC (CC), carry the size.
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[index + 5 : index + 9])
            return width, height
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        (length,) = struct.unpack(">H", data[index + 2 : index + 4])
        index += 2 + length
    return None


def zoom_of(arguments: dict[str, Any]) -> str | None:
    """The two zoom numbers as the CLI spells them. One alone centers the other."""

    x, y = arguments.get("zoomX"), arguments.get("zoomY")
    if x is None and y is None:
        return None
    return f"{0.5 if x is None else float(x)},{0.5 if y is None else float(y)}"


def preview_result(arguments: dict[str, Any]) -> dict[str, Any]:
    if (arguments.get("asset_id") is None) == (not arguments.get("asset_ids")):
        error = HostedBrokerError("invalid_argument", "Give asset_id for one photo, or asset_ids for several.")
        return _failure(error, time.perf_counter(), {"available": False})
    if arguments.get("asset_ids"):
        return sheet_result(arguments)
    token = str(arguments["asset_id"])
    width = int(arguments.get("width") or DEFAULT_WIDTH)
    zoom = zoom_of(arguments)
    started = time.perf_counter()
    try:
        asset = run_hosted(["show", "--", token])["asset"]
    except HostedBrokerError as error:
        return _failure(error, started, {"available": False})
    try:
        data = request_preview(token, width=width, zoom=zoom, icloud=arguments.get("icloud") is not False)
    except HostedBrokerError as error:
        return _failure(error, started, {"available": False})
    size = jpeg_size(data)
    result = {"id": asset.get("id"), "width": size[0] if size else None, "height": size[1] if size else None}
    if zoom is not None:
        result["zoomed"] = True
    if asset.get("mediaType") == "video":
        result["kind"] = "videoFrame"
    elif asset.get("hasAdjustments"):
        result["edited"] = True
    envelope = result_envelope("photoctl_preview", 0, result, "", started)
    envelope["_content"] = [
        {"type": "image", "data": base64.b64encode(data).decode("ascii"), "mimeType": MIME_TYPE}
    ]
    return envelope


def sheet_result(arguments: dict[str, Any]) -> dict[str, Any]:
    """Several photos in one picture, and which id is where in it."""

    started = time.perf_counter()
    ids = [str(item) for item in arguments["asset_ids"]]
    try:
        if zoom_of(arguments) is not None:
            raise HostedBrokerError("invalid_argument", "zoomX and zoomY need a single asset_id.")
        # Asked for less, faces came back too small to compare.
        width = max(int(arguments.get("width") or 0), COMPARE_WIDTHS.get(len(ids), 0)) or SHEET_WIDTH
        data, about = request_sheet(ids, width=width, icloud=arguments.get("icloud") is not False)
    except HostedBrokerError as error:
        return _failure(error, started, {"available": False})
    rows = [ids[start : start + SHEET_COLUMNS] for start in range(0, len(ids), SHEET_COLUMNS)]
    result = {"rows": rows, **about}
    envelope = result_envelope("photoctl_preview", 0, result, "", started)
    envelope["_content"] = [
        {"type": "image", "data": base64.b64encode(data).decode("ascii"), "mimeType": MIME_TYPE}
    ]
    return envelope


def _failure(error: HostedBrokerError, started: float, result: dict[str, Any]) -> dict[str, Any]:
    stderr = json.dumps({"status": "error", "code": error.code, "message": error.message}, sort_keys=True)
    result = {**result, "code": error.code, "message": error.message}
    return result_envelope("photoctl_preview", exit_code_for(error.code), result, stderr, started)


def result_envelope(tool: str, exit_code: int, result: dict[str, Any], stderr: str, started: float) -> dict[str, Any]:
    return {
        "tool": tool,
        "exitCode": exit_code,
        "succeeded": exit_code == 0,
        "result": result,
        "stdout": "",
        "stderr": stderr,
        "durationSeconds": round(time.perf_counter() - started, 6),
        "truncated": False,
    }
