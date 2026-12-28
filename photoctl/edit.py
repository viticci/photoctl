"""Edit one photo in place: the sliders, layers, the on/off switch, and the host request.

An edit is drawn from the original and saved beside it, as Photos' own
editing extensions do. The original stays, and Revert to Original in Photos
removes the edit. The host refuses everything here until the user runs
`photoctl edit on`.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import stat
import time
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from .broker import HOST_UNHEALTHY_CODE, PROTOCOL_VERSION, HostedBrokerError, CapabilityHostError, _request
from .paths import ensure_private_dir, support_dir


@dataclass(frozen=True)
class Slider:
    name: str
    flag: str
    low: float
    high: float
    help: str


#: PhotoCTLCore.EditSettings.ranges holds the same names and numbers; a test
#: keeps them equal. The crop is a shape and a place, so it is apart.
SLIDERS = (
    Slider("exposure", "--exposure", -3, 3, "Exposure in stops"),
    Slider("brightness", "--brightness", -100, 100, "Midtones, leaving black and white where they are"),
    Slider("contrast", "--contrast", -100, 100, "Contrast"),
    Slider("highlights", "--highlights", -100, 0, "Bring back bright areas; only darkens them"),
    Slider("shadows", "--shadows", -100, 100, "Lift (positive) or deepen dark areas"),
    Slider("blackPoint", "--black-point", 0, 100, "Deepen the blacks"),
    Slider("warmth", "--warmth", -100, 100, "Warmer (positive) or cooler. 5 to 15 is a visible change"),
    Slider("tint", "--tint", -100, 100, "More magenta (positive) or green"),
    Slider("saturation", "--saturation", -100, 100, "Every color; -100 is black and white"),
    Slider("vibrance", "--vibrance", -100, 100, "Muted colors more than strong ones"),
    Slider("clarity", "--clarity", 0, 100, "Local contrast"),
    Slider("sharpness", "--sharpness", 0, 100, "Fine detail"),
    Slider("noiseReduction", "--noise-reduction", 0, 100, "Smooth grain"),
    Slider("straighten", "--straighten", -45, 45, "Degrees clockwise; trims the corners"),
)
CROP_NAMES = ("cropAspect", "cropScale", "cropX", "cropY")

#: What a layer can cover. PhotoCTLCore.EditArea.Kind holds the same names; a
#: test keeps them equal.
AREA_KINDS = (
    "linear", "oval", "polygon", "brush", "color", "brightness", "object", "subject", "person",
    "face", "eyes", "lips", "sky", "skin", "hair", "teeth", "glasses", "depth",
)

ACTIONS = ("on", "off", "status", "preview", "apply", "undo", "revert")
DEFAULT_TIMEOUT = 300
SWITCH_FILE = "editing-enabled"


def editing_on() -> bool:
    try:
        info = (support_dir() / SWITCH_FILE).lstat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()


def set_editing(on: bool) -> None:
    path = ensure_private_dir(support_dir()) / SWITCH_FILE
    if not on:
        path.unlink(missing_ok=True)
    elif not editing_on():
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))


def parse_aspect(text: str) -> float:
    """`4:5` as the host takes it: width over height, and 0 for the photo's own shape."""

    if text == "original":
        return 0
    try:
        width, height = (float(part) for part in text.split(":"))
        aspect = width / height
    except (ValueError, ZeroDivisionError):
        aspect = 0
    if not 0.1 <= aspect <= 10:
        raise ValueError("expected original, or WIDTH:HEIGHT such as 1:1, 4:5, or 16:9")
    return aspect


def _aspect_text(value: float) -> str:
    shape = Fraction(value).limit_denominator(100)
    return f"{shape.numerator}:{shape.denominator}"


def parse_layers(text: str) -> list[dict[str, Any]]:
    """The layers as JSON, or `@FILE` holding it. The host checks what is in them."""

    if text.startswith("@"):
        text = Path(text[1:]).expanduser().read_text(encoding="utf-8")
    layers = json.loads(text)
    if isinstance(layers, dict):
        layers = [layers]
    if not isinstance(layers, list) or not all(isinstance(layer, dict) for layer in layers):
        raise ValueError("expected a JSON list of layers")
    return layers


def request_edit(
    token: str,
    action: str,
    *,
    settings: dict[str, float] | None = None,
    layers: list[dict[str, Any]] | None = None,
    draft: str | None = None,
    fresh: bool = False,
    width: int | None = None,
    zoom: str | None = None,
    highlight: str | None = None,
    uncropped: bool = False,
    compare: bool = False,
    crop_to: list[float] | None = None,
    neutral: list[float] | None = None,
    icloud: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[dict[str, Any], bytes]:
    """The host's answer, and the JPEG when it drew a preview."""

    payload: dict[str, Any] = {
        "protocolVersion": PROTOCOL_VERSION,
        "operation": "edit",
        "asset": str(token),
        "action": action,
        "allowNetwork": bool(icloud),
        "deadlineEpoch": time.time() + timeout,
    }
    if action in {"preview", "apply"}:
        payload["settings"] = settings or {}
        payload["fresh"] = bool(fresh)
        if layers:
            payload["layers"] = layers
        if draft:
            payload["draft"] = draft
        if crop_to:
            payload["cropTo"] = [float(part) for part in crop_to]
        if neutral:
            payload["neutral"] = [float(part) for part in neutral]
    if highlight:
        payload["highlight"] = highlight
    if uncropped:
        payload["uncropped"] = True
    if compare:
        payload["compare"] = True
    if width is not None:
        payload["width"] = width
    if zoom is not None:
        payload["zoom"] = [float(part) for part in zoom.split(",")]
    try:
        response = _request(payload, timeout=timeout)
    except CapabilityHostError as exc:
        raise HostedBrokerError(exc.code, str(exc)) from exc
    if response.get("status") != "ok":
        raise HostedBrokerError(
            str(response.get("code") or HOST_UNHEALTHY_CODE),
            str(response.get("message") or "Capability Host error"),
        )
    encoded = response.pop("previewBase64", None)
    try:
        image = base64.b64decode(encoded) if encoded else b""
    except (ValueError, binascii.Error) as exc:
        raise HostedBrokerError(HOST_UNHEALTHY_CODE, "Capability Host returned an unreadable preview.") from exc
    if action == "preview" and not image:
        raise HostedBrokerError(HOST_UNHEALTHY_CODE, "Capability Host did not return a preview.")
    keep = ("id", "localIdentifier", "action", "edit", "settings", "layers", "earlierVersions", "saved")
    result = {key: response.get(key) for key in keep}
    result.update({key: response[key] for key in ("draft", "unsavedDraft", "coverage", "croppedSize", "kept", "cropBox", "cropCutsArea", "ready", "burntOut", "burntOutAt", "skin", "levelBy", "facesShown") if response.get(key) is not None})
    if crop_to and list(crop_to) != [0, 0, 1, 1] and not uncropped and "croppedSize" not in result:
        result["cropKeepsAll"] = True
    if "cropAspect" in (result["settings"] or {}):
        result["settings"]["cropAspect"] = _aspect_text(result["settings"]["cropAspect"])
    return result, image


#: What a full page of a book takes on its longest side, at 300 dots an inch.
PAGE_PIXELS = 3000


def crop_notes(payload: dict[str, Any]) -> list[str]:
    """What to know about a crop, when there is anything."""

    notes = []
    if payload.get("cropCutsArea"):
        notes.append("this shape cannot hold all of that area")
    if payload.get("cropKeepsAll"):
        notes.append("nothing cut: in this shape only the whole photo holds that area, so give another cropAspect or a smaller area")
    if max(payload.get("croppedSize") or [PAGE_PIXELS]) < PAGE_PIXELS:
        notes.append(f"under {PAGE_PIXELS} pixels: too small to print on a full page")
    return notes


def ready_layers(payload: dict[str, Any]) -> dict[str, str]:
    """The layers this photo offers by name, each with how much it covers and where."""

    return {layer["name"]: share(layer["coverage"], layer.get("middle")) for layer in payload.get("ready") or []}


def burnt_out(payload: dict[str, Any]) -> str | None:
    """How much of the picture the edit burnt out, and where most of it is."""

    return share(payload["burntOut"], payload.get("burntOutAt")) if payload.get("burntOut") else None


def off_skin(payload: dict[str, Any]) -> dict[str, str]:
    """The faces whose skin does not look natural, and what to add to make it so."""

    found = {}
    for note in payload.get("skin") or []:
        add = ", ".join(f"{name} {value:+g}" for name, value in sorted((note.get("add") or {}).items()))
        name = note.get("name") or f"face at {_place(note['at'])}"
        found.setdefault(name, note["looks"] + (f"; add {add}" if add else ""))
    return found


def share(coverage: float, middle: list[float] | None) -> str:
    share = f"{coverage:.0%}" if coverage >= 0.01 else "under 1%"
    if not middle:
        return share
    return f"{share} {_place(middle)}"


def _place(middle: list[float]) -> str:
    x, y = middle
    place = [low if value < 0.4 else high if value > 0.6 else "" for value, low, high in ((y, "top", "bottom"), (x, "left", "right"))]
    return " ".join(filter(None, place)) or "center"


def human_lines(payload: dict[str, Any]) -> list[str]:
    owner = {"none": "no edit", "photoctl": "edited by PhotoCTL", "other": "edited in Photos or another app"}
    lines = [f"{payload['id']}\t{owner.get(str(payload['edit']), payload['edit'])}"]
    lines += [f"  {name}\t{value if isinstance(value, str) else format(value, 'g')}" for name, value in sorted((payload.get("settings") or {}).items())]
    for layer in payload.get("layers") or []:
        changes = [f"{name} {value:g}" for name, value in sorted(layer["settings"].items())]
        if layer["amount"] != 100:
            changes.append(f"at {layer['amount']:g}%")
        if layer.get("coverage") is not None:
            changes.append(f"covers {share(layer['coverage'], None)}")
        lines.append(f"  layer {layer['name']}\t{', '.join(changes) or 'no change yet'}")
    if payload.get("coverage") is not None:
        lines.append(f"  covers\t{payload['coverage']:.1%} of the photo")
    if payload.get("croppedSize"):
        width, height = payload["croppedSize"]
        lines.append(f"  size\t{width}x{height}, {payload['kept']:.0%} of the photo")
    lines += [f"  crop\t{note}" for note in crop_notes(payload)]
    if burnt := burnt_out(payload):
        lines.append(f"  burnt out\t{burnt}")
    if payload.get("facesShown"):
        lines.append(f"  faces\t{payload['facesShown']}")
    if "levelBy" in payload:
        lines.append(f"  tilted\t--straighten {payload['levelBy']:g} looks level")
    lines += [f"  skin of {name}\t{words}" for name, words in off_skin(payload).items()]
    lines += [f"  ready layer {name}\t{words}" for name, words in ready_layers(payload).items()]
    if payload.get("draft"):
        lines.append(f"  draft\t{payload['draft']}")
    if payload.get("unsavedDraft"):
        lines.append(f"  not saved\tdraft {payload['unsavedDraft']}; go on from it with --draft")
    if payload.get("earlierVersions"):
        lines.append(f"  earlier versions\t{payload['earlierVersions']}")
    return lines


def failure_json(error: HostedBrokerError) -> str:
    return json.dumps({"status": "error", "code": error.code, "message": error.message}, sort_keys=True)
