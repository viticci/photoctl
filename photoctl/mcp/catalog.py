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
from .files import FILE_INPUT_SCHEMA
from .schema import TOOL_OUTPUT_SCHEMA, array_prop, boolean_prop, integer_prop, object_schema, string_prop

DATE_FORMS = "YYYY-MM-DD, YYYY-MM-DD HH:MM, or ISO-8601"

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
                # Export creates new files and never replaces one.
                "destructiveHint": False,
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


#: About as many asset rows as fit in one MCP result. The CLI's 500 would
#: make the host read every page twice.
SELECTION_PAGE = 75


def _selection_argv(arguments: dict[str, Any]) -> list[str]:
    """Without cursor or limit, the one answer this tool has always given."""
    argv = ["selection"]
    cursor, limit = arguments.get("cursor"), arguments.get("limit")
    if cursor or limit:
        _opt(argv, "--limit", limit or SELECTION_PAGE)
        _opt(argv, "--cursor", cursor or "start")
    return argv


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


def _preview_handler(arguments: dict[str, Any]) -> dict[str, Any]:
    from .preview import preview_result

    return preview_result(arguments)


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
            "reads are listed in notInLibrary, never guessed. Without arguments it returns at most "
            f"{MAX_LIMIT} items; truncated: true means there are more. Pass cursor \"start\" to read "
            "them all in pages, then pass each nextCursor back as cursor until coverage.complete is "
            "true. stale_cursor means the selection changed: start again."
        ),
        input_schema=object_schema(
            {
                "limit": integer_prop(
                    f"Selected items per page (1-{MAX_LIMIT}, default {SELECTION_PAGE}). "
                    "Without cursor, reads the first page.",
                    minimum=1,
                    maximum=MAX_LIMIT,
                ),
                "cursor": string_prop(
                    "start for the first page, then the nextCursor a previous page returned. "
                    "Pages go on to the end of the selection.",
                    max_length=40_000,
                ),
            }
        ),
        argv=_selection_argv,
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

