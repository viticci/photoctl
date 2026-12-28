"""The tools that need editing on: preview, save, and undo an edit, and collect photos in albums."""

from __future__ import annotations

import base64
import json
import time
from typing import Any

from ..broker import HostedBrokerError
from ..edit import CROP_NAMES, burnt_out, crop_notes, failure_json, off_skin, parse_aspect, ready_layers, request_edit, share
from ..exit_codes import USAGE_EXIT_CODE, exit_code_for
from ..mark import ALBUMS, request_mark
from .preview import DEFAULT_WIDTH, MIME_TYPE, result_envelope, zoom_of


def edit_result(action: str, arguments: dict[str, Any]) -> dict[str, Any]:
    tool = f"photoctl_edit_{action}"
    if action == "undo" and arguments.get("original"):
        action = "revert"
    started = time.perf_counter()
    settings = dict(arguments.get("settings") or {})
    crop_to, neutral = settings.pop("cropTo", None), settings.pop("neutral", None)
    draft = arguments.get("draft")
    if action == "preview" and not draft and not arguments.get("fresh") and set(arguments) - {"asset_id", "width", "icloud"}:
        # Whatever is asked next is about the last preview. Only a first look,
        # with nothing but the id, starts at what is saved.
        draft = "latest"
    if "cropAspect" in settings:
        try:
            settings["cropAspect"] = parse_aspect(settings["cropAspect"])
        except ValueError as error:
            result = {"saved": False, "code": "invalid_argument", "message": f"cropAspect: {error}."}
            return result_envelope(tool, USAGE_EXIT_CODE, result, json.dumps({"status": "error", **result}), started)
    try:
        result, image = request_edit(
            str(arguments["asset_id"]),
            action,
            settings={name: float(value) for name, value in settings.items()},
            layers=arguments.get("layers"),
            draft=draft,
            fresh=bool(arguments.get("fresh")),
            width=int(arguments.get("width") or DEFAULT_WIDTH) if action == "preview" else None,
            zoom=zoom_of(arguments) if action == "preview" else None,
            highlight=arguments.get("highlight"),
            uncropped=bool(arguments.get("uncropped")),
            compare=bool(arguments.get("compare")),
            crop_to=crop_to,
            neutral=neutral,
            icloud=bool(arguments.get("icloud")),
        )
    except HostedBrokerError as error:
        result = {"saved": False, "code": error.code, "message": error.message}
        return result_envelope(tool, exit_code_for(error.code), result, failure_json(error), started)
    envelope = result_envelope(tool, 0, _answer(action, result), "", started)
    if not image:
        return envelope
    envelope["_content"] = [
        {"type": "image", "data": base64.b64encode(image).decode("ascii"), "mimeType": MIME_TYPE}
    ]
    return envelope


def mark_result(arguments: dict[str, Any]) -> dict[str, Any]:
    tool = "photoctl_mark"
    started = time.perf_counter()
    undo = bool(arguments.get("undo"))
    names = {title: name for name, title in ALBUMS.items()}
    try:
        result = request_mark(names[arguments["album"]], arguments["asset_ids"], undo=undo)
    except HostedBrokerError as error:
        return result_envelope(tool, exit_code_for(error.code), {"code": error.code, "message": error.message}, failure_json(error), started)
    answer = {"removed" if undo else "marked": result["ids"], "albumCount": result["count"]}
    if result["favorites"]:
        answer["favoritesLeftAlone"] = result["favorites"]
    return result_envelope(tool, 0, answer, "", started)


def _answer(action: str, result: dict[str, Any]) -> dict[str, Any]:
    """What the caller does not know yet: where the edit stands now, by name."""

    if action == "apply":
        return {"saved": result["saved"]}
    answer = {"draft": result.get("draft")}
    if unsaved := result.get("unsavedDraft"):
        answer["note"] = f"This is the photo as it is saved. Your last preview, draft {unsaved}, is not saved: pass it to go on from it."
    if "ready" in result:
        answer["readyLayers"] = ready_layers(result)
    if result.get("facesShown"):
        answer["faces"] = result["facesShown"]
    if "levelBy" in result:
        answer["tilted"] = f"straighten {result['levelBy']:+g} looks level"
    if "coverage" in result:
        # The question was what one layer covers.
        areas = [layer["areas"] for layer in result["layers"] or [] if layer.get("areas")]
        return {**answer, "coverage": round(result["coverage"], 3), **({"areas": areas[0]} if areas else {})}
    if "croppedSize" in result:
        width, height = result["croppedSize"]
        answer["cropped"] = {"size": f"{width}x{height}", "keeps": round(result["kept"], 2), "box": result.get("cropBox")}
    if notes := crop_notes(result):
        answer.setdefault("cropped", {})["note"] = "; ".join(notes)
    if burnt := burnt_out(result):
        answer["burntOut"] = burnt
    if skin := off_skin(result):
        answer["skin"] = skin
    if action != "preview":
        # Undo and revert: what is left, not "saved", which reads as an edit.
        answer = {"undone": result["saved"], "edit": result["edit"], "earlierVersions": result["earlierVersions"]}
    # The size and place of a crop are in its box, which is also how to change them.
    settings = {name: value for name, value in (result["settings"] or {}).items() if name not in CROP_NAMES[1:]}
    if settings or action != "preview":
        answer["settings"] = settings
    layers = [
        {"name": layer["name"], "settings": layer["settings"], **({} if layer["amount"] == 100 else {"amount": layer["amount"]}),
         **({"covers": share(layer["coverage"], None)} if layer.get("coverage") is not None else {}),
         **({"areas": layer["areas"]} if layer.get("areas") else {})}
        for layer in result["layers"] or []
    ]
    return {**answer, "layers": layers} if layers else answer
