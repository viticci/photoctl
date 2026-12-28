"""`photoctl_preview`: an asset's preview as an MCP image block.

The Capability Host already renders a derived JPEG for `--images`. This
returns it to a vision-capable client as a real image, with the facts an
agent needs beside it: the size it was drawn at, the asset it came from,
and whether it is a photo or a video's poster frame. It is never the
original file, and it never reaches iCloud unless the caller allows it.
"""

from __future__ import annotations

import base64
import json
import struct
import time
from typing import Any

from ..broker import HostedBrokerError, request_preview, run_hosted
from ..exit_codes import exit_code_for

DEFAULT_WIDTH = 1024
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
    token = str(arguments["asset_id"])
    width = int(arguments.get("width") or DEFAULT_WIDTH)
    icloud = bool(arguments.get("icloud"))
    started = time.perf_counter()
    try:
        asset = run_hosted(["show", "--", token])["asset"]
    except HostedBrokerError as error:
        return _failure(error, started, {"available": False})
    source = {
        "id": asset.get("id"),
        "localIdentifier": asset.get("localIdentifier"),
        "mediaType": asset.get("mediaType"),
        "pixelWidth": asset.get("pixelWidth"),
        "pixelHeight": asset.get("pixelHeight"),
        "locallyAvailable": asset.get("locallyAvailable"),
    }
    try:
        data = request_preview(token, width=width, icloud=icloud)
    except HostedBrokerError as error:
        # Say why there is no image, and what would change that. An asset
        # only in iCloud is not an error in the asset: it is a choice the
        # caller has not made yet.
        result: dict[str, Any] = {"available": False, "source": source, "icloud": icloud}
        if not icloud and "iCloud" in error.message:
            result["retryWith"] = {"icloud": True}
            # Without this, an agent read `retryWith` as an instruction and
            # downloaded the image on its own.
            result["note"] = "Retrying with icloud downloads from iCloud. Ask the user before you do."
        return _failure(error, started, result)
    size = jpeg_size(data)
    result = {
        "available": True,
        "kind": "videoFrame" if asset.get("mediaType") == "video" else "image",
        "mimeType": MIME_TYPE,
        "width": size[0] if size else None,
        "height": size[1] if size else None,
        "bytes": len(data),
        "requestedWidth": width,
        "icloud": icloud,
        "source": source,
        "note": "A derived JPEG preview, not the original file. Use photoctl_export for originals.",
    }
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
