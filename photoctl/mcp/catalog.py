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
    MAX_SHEET_PHOTOS,
    MAX_OFFSET,
    SUBTYPE_CHOICES,
)
from .files import FILE_INPUT_SCHEMA
from .preview import DEFAULT_WIDTH
from .schema import array_prop, boolean_prop, integer_prop, object_schema, shown, string_prop

DATE_FORMS = "YYYY-MM-DD, YYYY-MM-DD HH:MM, or ISO-8601"
ASSET_ID = string_prop("id from a result.", max_length=512)
MEDIA_TYPES = ["photo", "image", "video", "audio", "all"]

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
    #: False for the one tool that writes files outside Photos (export).
    read_only: bool = True
    handler: Handler | None = None
    #: False for a tool that another one covers. It still works when called.
    listed: bool = True

    def descriptor(self, *, files: bool = False) -> dict[str, Any]:
        """The tool as `tools/list` shows it. Only an app that can send files
        is shown that form; any other would have its model type out base64."""

        schema = self.input_schema
        if not files and FILE_ARGUMENT in schema["properties"]:
            path_only = schema["properties"][FILE_ARGUMENT]["anyOf"][0]
            schema = {**schema, "properties": {**schema["properties"], FILE_ARGUMENT: path_only}}
        if self.name == "photoctl_search":
            from .. import preferences

            if preferences.raw_by_default():
                properties = schema["properties"]
                subtype = {**properties["subtype"], "default": "raw", "description": RAW_NOTE}
                schema = {**schema, "properties": {**properties, "subtype": subtype}}
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": shown(schema),
            "annotations": {
                "title": self.title,
                "readOnlyHint": self.read_only,
                # Export never replaces a file.
                "destructiveHint": False,
                "idempotentHint": self.read_only,
                "openWorldHint": False,
            },
        }


#: Not shown, because a call seldom needs it. Prompts written for older
#: versions send it, and false still means no download.
_ICLOUD = boolean_prop("Whether to download from iCloud.") | {"deprecated": True}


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
    subtype = arguments.get("subtype")
    _opt(argv, "--subtype", None if subtype == "any" else subtype)
    if arguments.get("unedited") is True:
        argv.append("--unedited")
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
    if arguments.get("text_in_image") or arguments.get("label"):
        # Only these read the image, 100 a page, and nobody named those photos.
        from .. import preferences

        icloud = arguments.get("icloud")
        if preferences.icloud_by_default() if icloud is None else icloud:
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
        "type": string_prop("photo covers every still image, screenshots too.", enum=MEDIA_TYPES),
        "subtype": string_prop(enum=[*SUBTYPE_CHOICES, "any"]),
        "unedited": boolean_prop("Only photos nobody has edited."),
        "sort": string_prop(
            "Newest first by date taken (default), date modified, or date added.", enum=["date", "modified", "added"]
        ),
        "limit": integer_prop("Rows per page, 1-500. Default 25.", minimum=1, maximum=MAX_LIMIT),
        "cursor": string_prop("nextCursor of the last page. Repeat the same filters.", max_length=40_000),
        # Paging before cursors: never past the first 500 matches.
        "offset": integer_prop("Skip the first N matches.", minimum=0, maximum=MAX_OFFSET) | {"deprecated": True},
    }
    if include_favorites:
        properties["favorites"] = boolean_prop("true: only favorites. false: only the rest.")
    if include_dates:
        properties["since"] = string_prop(f"Taken at or after {DATE_FORMS}.", max_length=32)
        properties["until"] = string_prop("Taken at or before. A date includes that day.", max_length=32)
        properties["days"] = integer_prop("Taken in the last N days.", minimum=1, maximum=3650)
        properties["added_since"] = string_prop("Added to the library since YYYY-MM-DD.", max_length=32)
        properties["added_until"] = string_prop("Added until YYYY-MM-DD.", max_length=32)
    if include_album_and_geo:
        properties["album"] = string_prop("Album title.", max_length=512)
        properties["album_id"] = string_prop(max_length=512)
        properties["near"] = string_prop("latitude,longitude", max_length=64)
        properties["radius"] = {"type": "number", "description": "Kilometers around near.", "minimum": 0.001, "maximum": 1000}
        properties["keyword"] = string_prop("An exact Photos keyword.", max_length=512)
        properties["text_in_image"] = string_prop("Text to read in the image. Slow: 100 images a page.", max_length=512)
        properties["label"] = string_prop("What the image shows, such as dog, beach, or document. As slow.", max_length=128)
        properties["icloud"] = _ICLOUD
    if include_query:
        properties["query"] = string_prop("Text in a filename, caption, keyword, or album title.", max_length=512)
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


#: What an agent is told wherever the user's own default narrows a search.
RAW_NOTE = "Filtered for RAW only, as set by the user. Only override with their specific permission."


def raw_applies(arguments: dict[str, Any]) -> bool:
    """Whether the user's default narrows a search. An app that fills in the
    default it was shown gets the same answer as one that leaves it out."""

    from .. import preferences

    return arguments.get("subtype") in {None, "", "raw"} and arguments.get("type") not in {"video", "audio"} and preferences.raw_by_default()


def _search_argv(arguments: dict[str, Any]) -> list[str]:
    if raw_applies(arguments):
        arguments = {**arguments, "subtype": "raw"}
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
    # Wherever Photos keeps the file, the caller asked for it.
    icloud = [] if arguments.get("icloud") is False else ["--icloud"]
    return [*argv, *icloud, "--", str(arguments["asset_id"])]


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


TOOLS: list[ToolSpec] = [
    ToolSpec(
        name="photoctl_doctor",
        title="Check PhotoCTL",
        description="Check the installation and Photos access. Use it when a tool reports a problem, and follow its fix.",
        input_schema=object_schema({}),
        argv=_literal("doctor", "--for-agent"),
    ),
    ToolSpec(
        name="photoctl_capabilities",
        title="Get PhotoCTL Capabilities",
        description="Report read-only Photos features, which metadata this Mac can read, command scope, and host protocol.",
        input_schema=object_schema({}),
        argv=_literal("capabilities"),
        listed=False,
    ),
    ToolSpec(
        name="photoctl_albums",
        title="List Photo Albums",
        description="List albums. A list that does not fit gives nextOffset.",
        input_schema=object_schema(
            {
                "kind": string_prop(enum=["user", "smart", "shared", "all"]),
                "limit": integer_prop("Default is all.", minimum=1, maximum=MAX_CATALOG_ROWS),
                "offset": integer_prop("nextOffset of the last result.", minimum=0, maximum=MAX_CATALOG_ROWS),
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
        listed=False,
    ),
    ToolSpec(
        name="photoctl_show",
        title="Show Asset",
        description="Show one asset by numeric id or Photos identifier, plus albums that contain it.",
        input_schema=object_schema(
            {"asset_id": ASSET_ID},
            required=["asset_id"],
        ),
        argv=_show_argv,
        listed=False,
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
        listed=False,
    ),
    ToolSpec(
        name="photoctl_search",
        title="Search Assets",
        description=(
            "List photos and videos, newest first, with any filters. No filters lists the most recent. nextCursor "
            "means there is more. The defaults are the user's choice: do not widen them unless the user asks."
        ),
        input_schema=_query_schema(include_dates=True, include_album_and_geo=True, include_query=True),
        argv=_search_argv,
    ),
    ToolSpec(
        name="photoctl_info",
        title="Show Asset Info",
        description="Full read-only record for one asset: dates taken and added, location, albums, files, caption, keywords, rating.",
        input_schema=object_schema(
            {"asset_id": ASSET_ID},
            required=["asset_id"],
        ),
        argv=_info_argv,
        listed=False,
    ),
    ToolSpec(
        name="photoctl_lookup",
        title="Look Up Several Assets",
        description=(
            f"Full records of up to {MAX_LOOKUP_IDS} photos: location, albums, files, sizes, caption, keywords, "
            "rating."
        ),
        input_schema=object_schema(
            {
                "asset_ids": array_prop(
                    "ids from results.",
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
        description="See a photo or a frame of a video, or many at once in one picture to choose between them.",
        input_schema=object_schema(
            {
                "asset_id": ASSET_ID,
                "asset_ids": array_prop(
                    f"Instead of asset_id: up to {MAX_SHEET_PHOTOS}, in one picture with the id under each. similar groups those of one scene. Two to four are drawn large, with small faces enlarged below, to compare.",
                    items={"type": "string", "maxLength": 512},
                    min_items=1,
                    max_items=MAX_SHEET_PHOTOS,
                ),
                **_view_props(),
                "icloud": _ICLOUD,
            },
        ),
        handler=_preview_handler,
    ),
    ToolSpec(
        name="photoctl_resources",
        title="Inspect Asset Resources",
        description="Read-only resource metadata for one asset. Does not write files.",
        input_schema=object_schema(
            {
                "asset_id": ASSET_ID,
            },
            required=["asset_id"],
        ),
        argv=_resources_argv,
        listed=False,
    ),
    ToolSpec(
        name="photoctl_favorites",
        title="List Favorite Assets",
        description="List favorited assets, paged with cursor. Filters: type, subtype. Does not change favorite state. Use photoctl_search for dates, album, or location.",
        input_schema=_query_schema(include_favorites=False),
        argv=_favorites_argv,
        listed=False,
    ),
    ToolSpec(
        name="photoctl_selection",
        title="Read Photos Selection",
        description="The items selected in the Photos app now.",
        input_schema=object_schema({}),
        argv=_literal("selection"),
    ),
    ToolSpec(
        name="photoctl_duplicates",
        title="Find Duplicate Assets",
        description=(
            "Groups of the same file imported more than once. exact (needs verify): identical bytes. unverified: "
            "same time, type, and dimensions."
        ),
        input_schema=object_schema(
            {
                "type": string_prop(enum=MEDIA_TYPES),
                "since": string_prop(f"Taken at or after {DATE_FORMS}.", max_length=32),
                "until": string_prop("Taken at or before. A date includes that day.", max_length=32),
                "days": integer_prop("Taken in the last N days.", minimum=1, maximum=3650),
                "album": string_prop("Album title.", max_length=512),
                "album_id": string_prop(max_length=512),
                "verify": boolean_prop("Compare the originals' bytes. Slow."),
                "icloud": boolean_prop("With verify, allow downloads from iCloud. Ask the user first."),
                "limit": integer_prop(f"Groups per call, 1-{MAX_DUPLICATE_GROUPS}.", minimum=1, maximum=MAX_DUPLICATE_GROUPS),
                "offset": integer_prop("nextOffset of the last result.", minimum=0, maximum=1_000_000),
            }
        ),
        argv=_duplicates_argv,
    ),
    ToolSpec(
        name="photoctl_export",
        title="Export Asset Files",
        description="Copy a photo's files into a folder on this Mac. Never replaces a file.",
        input_schema=object_schema(
            {
                "asset_id": ASSET_ID,
                "destination": string_prop(
                    "Absolute path of a folder inside one the user allowed, such as ~/Pictures/PhotoCTL.", max_length=1024
                ),
                "resources": array_prop(
                    "live: the video of a Live Photo. raw: the RAW beside a JPEG. Default original.",
                    items={"type": "string", "enum": ["original", "edited", "live", "raw", "all"]},
                    max_items=5,
                ),
                "icloud": _ICLOUD,
            },
            required=["asset_id", "destination"],
        ),
        argv=_export_argv,
        read_only=False,
    ),
    ToolSpec(
        name="photoctl_match",
        title="Match a File to the Library",
        description=(
            "Say whether a photo or video file is already in the library. exact: identical bytes. possible: only "
            "its date, size, or name agrees. complete: false means a copy could still exist."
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
                    "Allow downloads of same-size originals from iCloud. Ask the user first."
                ),
                "full": boolean_prop("Look for its name in the whole library. Takes minutes."),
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
        listed=False,
    ),
    ToolSpec(
        name="photoctl_run",
        title="Run PhotoCTL Command",
        description=(
            "Any other read-only photoctl command, with every field: folders, stats, capabilities, resources ID, "
            "or a list with --hidden, --local, or --in-cloud."
        ),
        input_schema=object_schema(
            {
                "args": array_prop(
                    'Exact arguments, such as ["recent", "--hidden"].',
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

