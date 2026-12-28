"""Dedicated PhotoCTL MCP tools plus photoctl_run."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from ..capability_policy import MAX_HOSTED_ARGS, CapabilityPolicyError, validate_mcp_run_argv
from ..commands import (
    MAX_CATALOG_ROWS,
    MAX_DUPLICATE_GROUPS,
    MAX_LIMIT,
    MAX_LOOKUP_IDS,
    MAX_OFFSET,
    SUBTYPE_CHOICES,
)
from ..edit import AREA_KINDS, SLIDERS, editing_on
from ..mark import ALBUMS, MAX_MARK_PHOTOS
from .files import FILE_INPUT_SCHEMA
from .preview import DEFAULT_WIDTH
from .schema import TOOL_OUTPUT_SCHEMA, array_prop, boolean_prop, integer_prop, object_schema, string_prop

DATE_FORMS = "YYYY-MM-DD, YYYY-MM-DD HH:MM, or ISO-8601"
ASSET_ID = string_prop("id from a result.", max_length=512)
#: What a slider's name and range do not say.
SLIDER_HINTS = {
    "exposure": "stops", "shadows": "positive lifts", "warmth": "10 is visible", "tint": "positive is magenta",
    "straighten": "degrees clockwise",
}

ArgvBuilder = Callable[[dict[str, Any]], list[str]]
#: A tool that is not one CLI call. It returns the result envelope, and may
#: add content blocks under `_content` (an image, for `photoctl_preview`).
Handler = Callable[[dict[str, Any]], dict[str, Any]]


#: The argument that takes a path or a file the app sends.
FILE_ARGUMENT = "file"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    argv: ArgvBuilder | None = None
    #: False for export, which writes files, and for the edits that are saved.
    read_only: bool = True
    #: True where a call can take something away: an edit, or a photo from an album.
    #: Export never replaces a file, and a saved edit keeps the ones before it.
    destructive: bool = False
    handler: Handler | None = None
    #: Listed and callable only while the user has editing turned on.
    editing: bool = False

    def descriptor(self, *, files: bool = False) -> dict[str, Any]:
        """The tool as `tools/list` shows it. Only an app that can send files
        is shown that form; any other would have its model type out base64."""

        schema = self.input_schema
        if not files and FILE_ARGUMENT in schema["properties"]:
            path_only = schema["properties"][FILE_ARGUMENT]["anyOf"][0]
            schema = {**schema, "properties": {**schema["properties"], FILE_ARGUMENT: path_only}}
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": schema,
            "outputSchema": TOOL_OUTPUT_SCHEMA,
            "annotations": {
                "title": self.title,
                "readOnlyHint": self.read_only,
                "destructiveHint": self.destructive,
                "idempotentHint": self.read_only,
                "openWorldHint": False,
            },
        }


def _opt(argv: list[str], flag: str, value: Any) -> None:
    if value not in (None, ""):
        argv.extend([flag, str(value)])


def _text(argv: list[str], flag: str, value: Any) -> None:
    """A free-text value, attached to its flag: `--album=-Archive`. Sent
    as two words, a value that starts with a dash reads as another flag."""
    if value not in (None, ""):
        argv.append(f"{flag}={value}")


def _literal(*parts: str) -> ArgvBuilder:
    return lambda _arguments: list(parts)


def _base_flags(argv: list[str], arguments: dict[str, Any]) -> None:
    """The filters and paging every asset verb accepts.

    Without an offset a tool reads by cursor, so every answer says whether
    more is left and how to get it. An offset keeps the old paging inside
    the first 500 matches.
    """

    _opt(argv, "--type", arguments.get("type"))
    _opt(argv, "--subtype", arguments.get("subtype"))
    _opt(argv, "--sort", arguments.get("sort"))
    _opt(argv, "--limit", arguments.get("limit"))
    cursor = arguments.get("cursor")
    offset = arguments.get("offset") or 0
    if cursor and offset:
        raise ValueError("pass cursor or offset, not both")
    if offset:
        _opt(argv, "--offset", offset)
    else:
        # Clients fill in `offset: 0` as a default. Reading that as "the old
        # paging" dropped the cursor and ended the walk without a nextCursor.
        _opt(argv, "--cursor", cursor or "start")
    # `photoctl_favorites` has no `favorites` argument; its schema refuses one.
    if arguments.get("favorites") is True:
        argv.append("--favorites")
    elif arguments.get("favorites") is False:
        argv.append("--no-favorite")


def _date_flags(argv: list[str], arguments: dict[str, Any]) -> None:
    """`recent` and `search` only. `favorites` has no date parser."""

    _opt(argv, "--since", arguments.get("since"))
    _opt(argv, "--until", arguments.get("until"))
    _opt(argv, "--days", arguments.get("days"))
    _opt(argv, "--added-since", arguments.get("added_since"))
    _opt(argv, "--added-until", arguments.get("added_until"))


def _album_and_geo_flags(argv: list[str], arguments: dict[str, Any]) -> None:
    """`search` only. No other verb has an album or a location filter."""

    _text(argv, "--album", arguments.get("album"))
    _text(argv, "--album-id", arguments.get("album_id"))
    _opt(argv, "--near", arguments.get("near"))
    _opt(argv, "--radius", arguments.get("radius"))


def _content_flags(argv: list[str], arguments: dict[str, Any]) -> None:
    """`search` only: keywords from Photos, and what Vision reads."""

    _text(argv, "--keyword", arguments.get("keyword"))
    _text(argv, "--text-in-image", arguments.get("text_in_image"))
    _text(argv, "--label", arguments.get("label"))
    if arguments.get("icloud") is True:
        argv.append("--icloud")


def _query_schema(
    *,
    include_dates: bool = False,
    include_album_and_geo: bool = False,
    include_query: bool = False,
    include_favorites: bool = True,
) -> dict[str, Any]:
    """Advertise exactly the filters this verb's parser accepts.

    A property the CLI has no flag for is not a nicety an agent can
    ignore: it is an argument the tool will take and then fail on.
    """

    properties: dict[str, Any] = {
        "type": string_prop("Media type filter.", enum=["photo", "image", "video", "audio", "all"]),
        "subtype": string_prop("Photo or video kind.", enum=list(SUBTYPE_CHOICES)),
        "sort": string_prop(
            "Newest first by: date (taken), modified (last changed in Photos), or added (joined the library; macOS 26).",
            enum=["date", "modified", "added"],
        ),
        "limit": integer_prop("Rows per page (1-500).", minimum=1, maximum=MAX_LIMIT),
        "cursor": string_prop(
            "The nextCursor a previous page returned. Omit for the first page. Pages go on to the end "
            "of the library; repeat the same filters, changing only limit.",
            max_length=40_000,
        ),
        "offset": integer_prop(
            "Old paging: skip the first N matches (0-499), never past the first 500. Prefer cursor.",
            minimum=0,
            maximum=MAX_OFFSET,
        ),
    }
    if include_favorites:
        properties["favorites"] = boolean_prop(
            "true: only favorites. false: only assets that are not favorites. Does not change favorite state."
        )
    if include_dates:
        properties["since"] = string_prop(f"Taken at or after {DATE_FORMS}.", max_length=32)
        properties["until"] = string_prop(f"Taken at or before {DATE_FORMS}.", max_length=32)
        properties["days"] = integer_prop("Taken in the last N days. Not with since or until.", minimum=1, maximum=3650)
        properties["added_since"] = string_prop("Added to the library at or after YYYY-MM-DD (macOS 26).", max_length=32)
        properties["added_until"] = string_prop("Added to the library at or before YYYY-MM-DD (macOS 26).", max_length=32)
    if include_album_and_geo:
        properties["album"] = string_prop("Album title.", max_length=512)
        properties["album_id"] = string_prop("Album numeric id or Photos identifier.", max_length=512)
        properties["near"] = string_prop("Latitude,longitude center for a location filter.", max_length=64)
        properties["radius"] = {
            "type": "number",
            "description": "Search radius in kilometers. Needs near.",
            "minimum": 0.001,
            "maximum": 1000,
        }
        properties["keyword"] = string_prop("An exact keyword from Photos (macOS 27).", max_length=512)
        properties["text_in_image"] = string_prop(
            "Text Vision must read in the image, computed on this Mac. Slow: at most 100 images a page. "
            "Images not on this Mac count as unreadable, not as misses, unless icloud is true.",
            max_length=512,
        )
        properties["label"] = string_prop(
            "A label Vision's classifier must give the image, for example dog, beach, or document.",
            max_length=128,
        )
        properties["icloud"] = boolean_prop("Let Vision download originals that are only in iCloud. Ask the user first.")
    if include_query:
        properties["query"] = string_prop(
            "Album title, filename, caption, keyword, or identifier text. Sent after `--`, so text "
            "that starts with a dash stays text.",
            max_length=512,
        )
    return object_schema(properties)


def _albums_argv(arguments: dict[str, Any]) -> list[str]:
    argv = ["albums"]
    _opt(argv, "--kind", arguments.get("kind"))
    _opt(argv, "--limit", arguments.get("limit"))
    if arguments.get("offset"):
        _opt(argv, "--offset", arguments["offset"])
    return argv


def _folders_argv(arguments: dict[str, Any]) -> list[str]:
    argv = ["folders"]
    _text(argv, "--id", arguments.get("id"))
    _text(argv, "--name", arguments.get("name"))
    _opt(argv, "--limit", arguments.get("limit"))
    if arguments.get("folder"):
        argv.extend(["--", str(arguments["folder"])])
    return argv


def _recent_argv(arguments: dict[str, Any]) -> list[str]:
    argv = ["recent"]
    _base_flags(argv, arguments)
    _date_flags(argv, arguments)
    return argv


def _search_argv(arguments: dict[str, Any]) -> list[str]:
    argv = ["search"]
    _base_flags(argv, arguments)
    _date_flags(argv, arguments)
    _album_and_geo_flags(argv, arguments)
    _content_flags(argv, arguments)
    query = arguments.get("query")
    if query not in (None, ""):
        # After `--` the parser stops reading flags, so a search for
        # `--hidden` searches for that text instead of turning into one.
        argv.extend(["--", str(query)])
    return argv


def _favorites_argv(arguments: dict[str, Any]) -> list[str]:
    argv = ["favorites"]
    _base_flags(argv, arguments)
    return argv


def _show_argv(arguments: dict[str, Any]) -> list[str]:
    # After `--`, an id that starts with a dash is still an id.
    return ["show", "--", str(arguments["asset_id"])]


def _info_argv(arguments: dict[str, Any]) -> list[str]:
    return ["info", "--", str(arguments["asset_id"])]


def _resources_argv(arguments: dict[str, Any]) -> list[str]:
    return ["resources", "--", str(arguments["asset_id"])]


def _lookup_argv(arguments: dict[str, Any]) -> list[str]:
    # After `--`, an identifier that starts with a dash is still an id.
    return ["lookup", "--", *[str(item) for item in arguments.get("asset_ids") or []]]


def _duplicates_argv(arguments: dict[str, Any]) -> list[str]:
    argv = ["duplicates"]
    _opt(argv, "--type", arguments.get("type"))
    _opt(argv, "--since", arguments.get("since"))
    _opt(argv, "--until", arguments.get("until"))
    _opt(argv, "--days", arguments.get("days"))
    _text(argv, "--album", arguments.get("album"))
    _text(argv, "--album-id", arguments.get("album_id"))
    _opt(argv, "--limit", arguments.get("limit"))
    _opt(argv, "--offset", arguments.get("offset"))
    if arguments.get("verify") is True:
        argv.append("--verify")
    if arguments.get("icloud") is True:
        argv.append("--icloud")
    return argv


def _export_argv(arguments: dict[str, Any]) -> list[str]:
    from .. import preferences
    from ..export import mcp_destination

    # The checked folder is the one the CLI gets, symlinks already resolved.
    destination = mcp_destination(str(arguments["destination"]), preferences.export_folders())
    argv = ["export", f"--out={destination}"]
    for role in arguments.get("resources") or []:
        argv.extend(["--resource", str(role)])
    if arguments.get("icloud") is True:
        argv.append("--icloud")
    return [*argv, "--", str(arguments["asset_id"])]


def _match_argv(arguments: dict[str, Any]) -> list[str]:
    argv = ["match"]
    _text(argv, "--name", arguments.get("_name"))
    if arguments.get("icloud") is True:
        argv.append("--icloud")
    if arguments.get("full") is True:
        argv.append("--full")
    return [*argv, "--", str(arguments[FILE_ARGUMENT])]


def _run_argv(arguments: dict[str, Any]) -> list[str]:
    args = arguments.get("args") or []
    if not isinstance(args, list):
        return []
    return [str(item) for item in args]


def _edit_handler(action: str) -> Handler:
    def handler(arguments: dict[str, Any]) -> dict[str, Any]:
        from .edit import edit_result

        return edit_result(action, arguments)

    return handler


def _mark_handler(arguments: dict[str, Any]) -> dict[str, Any]:
    from .edit import mark_result

    return mark_result(arguments)


def _preview_handler(arguments: dict[str, Any]) -> dict[str, Any]:
    from .preview import preview_result

    return preview_result(arguments)


def _view_props() -> dict[str, Any]:
    """How much of a picture to show, and how large."""

    return {
        "width": integer_prop(
            f"Longest side in pixels, 64-2048. Default {DEFAULT_WIDTH}.",
            minimum=64,
            maximum=2048,
        ),
        "zoomX": {
            "type": "number",
            "description": "With zoomY, 0-1 from the top left of the picture as shown, after any crop: show the part around this point at full resolution.",
            "minimum": 0,
            "maximum": 1,
        },
        "zoomY": {"type": "number", "minimum": 0, "maximum": 1},
    }


def _range(low: float, high: float) -> dict[str, Any]:
    return {"type": "number", "minimum": low, "maximum": high}


def _numbers(count: int) -> dict[str, Any]:
    return {"type": "array", "items": {"type": "number"}, "minItems": count, "maxItems": count}


def _slider_help() -> str:
    """The sliders in one text: each range once, and help where a name needs it."""

    groups: dict[tuple[float, float], list[str]] = {}
    for slider in SLIDERS:
        hint = SLIDER_HINTS.get(slider.name)
        groups.setdefault((slider.low, slider.high), []).append(f"{slider.name} ({hint})" if hint else slider.name)
    return "; ".join(f"{low:g} to {high:g}: {', '.join(names)}" for (low, high), names in groups.items())


def _area_schema() -> dict[str, Any]:
    """One part of a photo. One flat object, so that an agent sees every field at once."""

    points = {"type": "array", "items": _numbers(2)}
    return object_schema(
        {
            "kind": string_prop(
                "Found: object (points on it, exclude for points off it, or a box around it), eyes, lips. "
                "Drawn: linear (two points: full effect at the first, fading to none at the second), "
                "oval (box, angle), polygon (points), brush (points, size as a fraction of the longest side). By pixel: color (points to sample, "
                "tolerance 1-100), brightness (from, to, 0-1). Portraits: teeth, glasses, depth (from 0 far, "
                "to 1 near). The rest are what readyLayers use.",
                enum=list(AREA_KINDS),
            ),
            "points": points,
            "exclude": points,
            "box": _numbers(4) | {"description": "x, y, width, height"},
            "angle": _range(-360, 360),
            "size": _range(0.001, 1),
            "from": _range(0, 1),
            "to": _range(0, 1),
            "tolerance": _range(1, 100),
            "feather": _range(0, 100) | {"description": "Edge softness, 0-100."},
            "invert": boolean_prop("Everything but this."),
            "combine": string_prop("With the areas before it. Default add.", enum=["add", "subtract", "intersect"]),
        },
        required=["kind"],
    )


def _layer_schema() -> dict[str, Any]:
    sliders = {slider.name: _range(slider.low, slider.high) for slider in SLIDERS if slider.name != "straighten"}
    return object_schema(
        {
            "name": string_prop("One of readyLayers, or a new name with areas. The same name changes that layer later.", max_length=60),
            "areas": {"type": "array", "items": _area_schema(), "minItems": 1, "description": "Only for what readyLayers lack."},
            "settings": object_schema(sliders) | {"description": "The sliders above, except straighten and crop."},
            "amount": _range(0, 100) | {"description": "Strength, 0-100. 100 is full."},
            "remove": boolean_prop(),
        },
        required=["name"],
    )


def _settings_schema(description: str) -> dict[str, Any]:
    sliders = {slider.name: _range(slider.low, slider.high) for slider in SLIDERS}
    places = {"cropAspect": string_prop(max_length=20), "cropTo": _numbers(4), "neutral": _numbers(2)}
    return object_schema({**sliders, **places}) | {"description": description}


def _edit_schema() -> dict[str, Any]:
    return object_schema(
        {
            "asset_id": ASSET_ID,
            "settings": _settings_schema(
                f"For the whole photo. {_slider_help()}. neutral: [x, y] on something white or gray, sets warmth and tint. "
                "Crop: cropTo, the [x, y, width, height] that must stay in, gives the smallest crop around it; cropAspect "
                "is its shape (original, 1:1, 4:5, 5:4, 3:4, 4:3, "
                "2:3, 3:2, 9:16, or 16:9; another only if the user asks; a tall photo can take a wide crop, and a "
                "wide one a tall crop). Positions are fractions of the uncropped photo from its top left. "
                "0 clears a slider, original with cropTo [0,0,1,1] the crop."
            ),
            "layers": array_prop(
                "Edits of parts of the photo, drawn in order, with positions as in settings. Send only the layers and fields that change.",
                items=_layer_schema(),
            ),
            "draft": string_prop("Go back to an earlier preview instead of the last.", max_length=20),
            "fresh": boolean_prop("Start from the original, not from PhotoCTL's saved edit."),
            "highlight": string_prop("Name of a layer or a ready layer: show in red what it covers.", max_length=60),
            "uncropped": boolean_prop("Show the uncropped photo, to read positions."),
            "compare": boolean_prop("Show the original and the edit in one picture, with small faces of both enlarged."),
            **_view_props(),
            "icloud": boolean_prop("Allow downloading the original from iCloud. Ask the user first."),
        },
        required=["asset_id"],
    )


TOOLS: list[ToolSpec] = [
    ToolSpec(
        name="photoctl_doctor",
        title="Check PhotoCTL",
        description="Report PhotoCTL installation, Capability Host, and Photos authorization without changing the library.",
        input_schema=object_schema({}),
        argv=_literal("doctor", "--for-agent"),
    ),
    ToolSpec(
        name="photoctl_capabilities",
        title="Get PhotoCTL Capabilities",
        description="Report read-only Photos features, which metadata this Mac can read, command scope, and host protocol.",
        input_schema=object_schema({}),
        argv=_literal("capabilities"),
    ),
    ToolSpec(
        name="photoctl_albums",
        title="List Photo Albums",
        description=(
            "List user, smart, or shared albums with numeric id, identifier, title, and estimated count. "
            "When the list does not fit one result, it says so and gives nextOffset; pass it back as offset."
        ),
        input_schema=object_schema(
            {
                "kind": string_prop("Album kind.", enum=["user", "smart", "shared", "all"]),
                "limit": integer_prop("Optional cap. Default is all albums.", minimum=1, maximum=MAX_CATALOG_ROWS),
                "offset": integer_prop(
                    "Skip the first N albums (0-10000). Use the nextOffset a cut result gives.",
                    minimum=0,
                    maximum=MAX_CATALOG_ROWS,
                ),
            }
        ),
        argv=_albums_argv,
    ),
    ToolSpec(
        name="photoctl_folders",
        title="List Album Folders",
        description="List Photos album folders, or the children of one folder by id/name.",
        input_schema=object_schema(
            {
                "folder": string_prop("Folder numeric id or title.", max_length=512),
                "id": string_prop("Folder numeric id or Photos identifier.", max_length=512),
                "name": string_prop("Folder title.", max_length=512),
                "limit": integer_prop("Optional cap. Default is all children.", minimum=1, maximum=10000),
            }
        ),
        argv=_folders_argv,
    ),
    ToolSpec(
        name="photoctl_show",
        title="Show Asset",
        description="Show one asset by numeric id or Photos identifier, plus albums that contain it.",
        input_schema=object_schema(
            {"asset_id": string_prop("Numeric PhotoCTL id or Photos identifier.", max_length=512)},
            required=["asset_id"],
        ),
        argv=_show_argv,
    ),
    ToolSpec(
        name="photoctl_recent",
        title="List Recent Assets",
        description=(
            "List assets newest first, one page at a time. Filters: type, subtype, dates taken or "
            "added, favorites. Each page has nextCursor while more is left and coverage saying how far "
            "it read; pass nextCursor back as cursor. Use photoctl_search for album, location, text, "
            "keywords, or image content."
        ),
        input_schema=_query_schema(include_dates=True),
        argv=_recent_argv,
    ),
    ToolSpec(
        name="photoctl_search",
        title="Search Assets",
        description=(
            "Search by album title, filename, caption, keyword, or identifier, and filter by album, "
            "location, keyword, text Vision reads in the image, or a Vision label. Paged with cursor "
            "like photoctl_recent. Text in images and labels are computed on this Mac, not Photos' index."
        ),
        input_schema=_query_schema(include_dates=True, include_album_and_geo=True, include_query=True),
        argv=_search_argv,
    ),
    ToolSpec(
        name="photoctl_info",
        title="Show Asset Info",
        description="Full read-only record for one asset: dates taken and added, location, albums, files, caption, keywords, rating.",
        input_schema=object_schema(
            {"asset_id": string_prop("Numeric PhotoCTL id or Photos identifier.", max_length=512)},
            required=["asset_id"],
        ),
        argv=_info_argv,
    ),
    ToolSpec(
        name="photoctl_lookup",
        title="Look Up Several Assets",
        description=(
            f"Full records for up to {MAX_LOOKUP_IDS} assets in one call, one result per input in the "
            "order given: found, not_found, or duplicate (an earlier input named the same asset)."
        ),
        input_schema=object_schema(
            {
                "asset_ids": array_prop(
                    "Numeric PhotoCTL ids or Photos identifiers.",
                    items={"type": "string", "maxLength": 512},
                    min_items=1,
                    max_items=MAX_LOOKUP_IDS,
                )
            },
            required=["asset_ids"],
        ),
        argv=_lookup_argv,
    ),
    ToolSpec(
        name="photoctl_preview",
        title="Preview Asset Image",
        description=(
            "Return a JPEG preview of one asset as an image you can see, plus its size and source. "
            "A video gives its poster frame. A derived preview, not the original file: use "
            "photoctl_export for originals. Without icloud, an asset only in iCloud reports why no "
            "image came back instead of downloading."
        ),
        input_schema=object_schema(
            {
                "asset_id": string_prop("Numeric PhotoCTL id or Photos identifier.", max_length=512),
                "width": integer_prop("Longest side in pixels (64-2048, default 1024).", minimum=64, maximum=2048),
                "icloud": boolean_prop("Download the image from iCloud when it is not on this Mac. Ask the user first."),
            },
            required=["asset_id"],
        ),
        handler=_preview_handler,
    ),
    ToolSpec(
        name="photoctl_resources",
        title="Inspect Asset Resources",
        description="Read-only resource metadata for one asset. Does not write files.",
        input_schema=object_schema(
            {
                "asset_id": string_prop("Numeric PhotoCTL id or Photos identifier.", max_length=512),
            },
            required=["asset_id"],
        ),
        argv=_resources_argv,
    ),
    ToolSpec(
        name="photoctl_favorites",
        title="List Favorite Assets",
        description="List favorited assets, paged with cursor. Filters: type, subtype. Does not change favorite state. Use photoctl_search for dates, album, or location.",
        input_schema=_query_schema(include_favorites=False),
        argv=_favorites_argv,
    ),
    ToolSpec(
        name="photoctl_selection",
        title="Read Photos Selection",
        description=(
            "The items selected in the Photos app right now. Needs Photos open and the Automation "
            "grant; errors say which is missing. Items from a library other than the one PhotoCTL "
            "reads are listed in notInLibrary, never guessed."
        ),
        input_schema=object_schema({}),
        argv=_literal("selection"),
    ),
    ToolSpec(
        name="photoctl_duplicates",
        title="Find Duplicate Assets",
        description=(
            "Groups of assets that are the same file imported more than once. exact: byte-identical "
            "originals (needs verify). unverified: same capture time, type, and dimensions, and the same "
            "original size or a size that could not be read. Resized copies and burst siblings are never grouped."
        ),
        input_schema=object_schema(
            {
                "type": string_prop("Media type filter.", enum=["photo", "image", "video", "audio", "all"]),
                "since": string_prop(f"Taken at or after {DATE_FORMS}.", max_length=32),
                "until": string_prop(f"Taken at or before {DATE_FORMS}.", max_length=32),
                "days": integer_prop("Taken in the last N days. Not with since or until.", minimum=1, maximum=3650),
                "album": string_prop("Album title.", max_length=512),
                "album_id": string_prop("Album numeric id or Photos identifier.", max_length=512),
                "verify": boolean_prop("Hash the originals to confirm exact copies. Reads files."),
                "icloud": boolean_prop("With verify, download originals that are only in iCloud. Ask the user first."),
                "limit": integer_prop(f"Groups per call (1-{MAX_DUPLICATE_GROUPS}).", minimum=1, maximum=MAX_DUPLICATE_GROUPS),
                "offset": integer_prop("Skip the first N groups; use nextOffset.", minimum=0, maximum=1_000_000),
            }
        ),
        argv=_duplicates_argv,
    ),
    ToolSpec(
        name="photoctl_export",
        title="Export Asset Files",
        description=(
            "Copy an asset's files into a folder on this Mac: original (default), edited, live "
            "(Live Photo video), raw (RAW companion), or all. Reports each file's path, bytes, and "
            "SHA-256. Never replaces an existing file and never changes the Photos library. Without "
            "icloud, a file only in iCloud is reported unavailable instead of downloaded. The "
            "destination must be inside a folder the user allowed. ~/Pictures/PhotoCTL is allowed "
            "unless the user changed the list."
        ),
        input_schema=object_schema(
            {
                "asset_id": string_prop("Numeric PhotoCTL id or Photos identifier.", max_length=512),
                "destination": string_prop(
                    "Required. Absolute path of the folder to write into, inside an allowed export "
                    "folder such as ~/Pictures/PhotoCTL. Missing subfolders are created.",
                    max_length=1024,
                ),
                "resources": array_prop(
                    "Which files. Default original.",
                    items={"type": "string", "enum": ["original", "edited", "live", "raw", "all"]},
                    max_items=5,
                ),
                "icloud": boolean_prop("Download files that are only in iCloud. Ask the user first."),
            },
            required=["asset_id", "destination"],
        ),
        argv=_export_argv,
        read_only=False,
    ),
    ToolSpec(
        name="photoctl_edit_preview",
        title="Preview a Photo Edit",
        description=(
            "Draw an edit of a photo from its original, RAW included, and see it. Nothing is saved. Call it first "
            "with only asset_id: it starts from PhotoCTL's saved edit, and readyLayers names the parts of this photo you "
            "can edit at once, such as sky, person, subject, or background. Every further call goes on from the last "
            "preview, so send only what changes. Small faces are drawn larger below the photo."
        ),
        input_schema=_edit_schema(),
        handler=_edit_handler("preview"),
        editing=True,
    ),
    ToolSpec(
        name="photoctl_edit_apply",
        title="Save a Photo Edit",
        description=(
            "Save the draft of a preview on the photo in the library. It can be undone. "
            "Refuses a photo edited in Photos or another app."
        ),
        input_schema=object_schema(
            {
                "asset_id": ASSET_ID,
                "draft": string_prop("From the preview to save.", max_length=20),
                "icloud": boolean_prop("Allow downloading the original from iCloud. Ask the user first."),
            },
            required=["asset_id", "draft"],
        ),
        handler=_edit_handler("apply"),
        read_only=False,
        editing=True,
    ),
    ToolSpec(
        name="photoctl_edit_undo",
        title="Undo a Photo Edit",
        description="Go back one PhotoCTL edit. There is no redo.",
        input_schema=object_schema(
            {
                "asset_id": ASSET_ID,
                "original": boolean_prop("Go back to the original."),
                "icloud": boolean_prop("Allow downloading the original from iCloud. Ask the user first."),
            },
            required=["asset_id"],
        ),
        handler=_edit_handler("undo"),
        read_only=False,
        destructive=True,
        editing=True,
    ),
    ToolSpec(
        name="photoctl_mark",
        title="Collect Photos in an Album",
        description=(
            "Put photos in one of three albums the user goes through. Needs no confirmation: it deletes nothing, and undo "
            "takes them out. To Delete: another photo is better; leaves favorites alone. Best Photos: the few worth printing. To Retouch: good, but for something "
            "only a retouching app can remove. photoctl_search with album lists one."
        ),
        input_schema=object_schema(
            {
                "album": string_prop(enum=list(ALBUMS.values())),
                "asset_ids": array_prop(
                    "ids from results.",
                    items={"type": "string", "maxLength": 512},
                    min_items=1,
                    max_items=MAX_MARK_PHOTOS,
                ),
                "undo": boolean_prop("Take them out of the album."),
            },
            required=["album", "asset_ids"],
        ),
        handler=_mark_handler,
        read_only=False,
        destructive=True,
        editing=True,
    ),
    ToolSpec(
        name="photoctl_match",
        title="Match a File to the Library",
        description=(
            "Say whether a photo or video file is already in the library, and which asset it is. exact: "
            "an asset has these very bytes. possible: only its capture date, size, or name agrees; "
            "reason and detail say which. complete: false means a copy could still exist; the notes say "
            "what was not checked. Reads the file, never imports it."
        ),
        input_schema=object_schema(
            {
                FILE_ARGUMENT: {
                    "description": "The photo or video to look for.",
                    "anyOf": [
                        string_prop("Absolute path of the file on the Mac that runs PhotoCTL.", max_length=4096),
                        FILE_INPUT_SCHEMA,
                    ],
                },
                "icloud": boolean_prop(
                    "Download same-size originals that are only in iCloud, to compare them. Ask the user first."
                ),
                "full": boolean_prop(
                    "Look for the file's name in the whole library instead of up to 2,000 assets. Takes "
                    "minutes on a large library. Use it when a first call says names were only partly checked."
                ),
            },
            required=[FILE_ARGUMENT],
        ),
        argv=_match_argv,
    ),
    ToolSpec(
        name="photoctl_stats",
        title="Photos Library Counts",
        description="Read-only counts for images, videos, favorites, user/smart/shared albums.",
        input_schema=object_schema({}),
        argv=_literal("stats"),
    ),
    ToolSpec(
        name="photoctl_run",
        title="Run PhotoCTL Command",
        description=(
            "Run a read-only photoctl command with exact argv items (no shell), for CLI flags the "
            "other tools do not have, such as --hidden, --in-cloud, or --local. --json is added. "
            "Library writes, setup, export, match, and preview are refused; the last three have "
            "their own tools."
        ),
        input_schema=object_schema(
            {
                "args": array_prop(
                    "Exact photoctl argv items, for example [\"recent\", \"--hidden\"].",
                    # The host takes 128 items, and the server adds --json.
                    max_items=MAX_HOSTED_ARGS - 1,
                )
            },
            required=["args"],
        ),
        argv=_run_argv,
    ),
]

TOOLS_BY_NAME = {tool.name: tool for tool in TOOLS}
MCP_TOOL_NAMES = tuple(tool.name for tool in TOOLS)


def available_tools() -> list[ToolSpec]:
    """The tools that can be called now: the edit tools only while editing is on."""

    on = editing_on()
    return [tool for tool in TOOLS if on or not tool.editing]


def argv_for(name: str, arguments: dict[str, Any]) -> list[str]:
    spec = TOOLS_BY_NAME[name]
    if spec.argv is None:
        raise ValueError(f"{name} uses a handler, not a CLI command")
    argv = spec.argv(arguments)
    if name == "photoctl_run":
        try:
            return validate_mcp_run_argv(argv)
        except CapabilityPolicyError as exc:
            raise ValueError(str(exc)) from exc
    return argv

