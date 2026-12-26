"""Hosted PhotoCTL verbs: the argparse definitions the CLI checks before the socket.

The Capability Host parses the same argv again and is the authority on
every rule that needs more than one flag (a radius needs a centre, one
folder selector at a time). This module only holds what argparse can
check by itself: names, choices, and numeric ranges.
"""

from __future__ import annotations

import argparse
import re
from collections.abc import Sequence
from typing import NoReturn

from .exit_codes import exit_code_for

SUBTYPE_CHOICES = (
    "screenshot",
    "live",
    "hdr",
    "panorama",
    "depth",
    "slo-mo",
    "timelapse",
    "cinematic",
    "raw",
    "spatial",
)
DEFAULT_LIMIT = 25
MAX_LIMIT = 500
#: `--offset` pages inside the first MAX_LIMIT matches, so it stops one short.
#: `--cursor` has no such ceiling: each page can hold MAX_LIMIT rows and the
#: pages go on to the end of the library.
MAX_OFFSET = MAX_LIMIT - 1
#: `albums` and `folders` stop after at most this many rows, and `albums
#: --offset` skips at most this many.
MAX_CATALOG_ROWS = 10_000
DEFAULT_IMAGE_WIDTH = 2048
#: `lookup` answers at most this many ids in one call.
MAX_LOOKUP_IDS = 50
#: `duplicates` returns at most this many groups in one call.
MAX_DUPLICATE_GROUPS = 200

# argparse says "invalid choice" for a bad enum value as well as for an
# unknown verb, and names the argument it was reading. Read that name so
# the two do not collapse into one code.
INVALID_CHOICE = re.compile(r"^argument ([^:]+): invalid choice: (.+?) \(choose from")

# argparse reads any token starting with "-" as another option unless it
# parses as a plain negative number. A southern latitude does not: it is
# "-33.8,151.2". So `--near -33.8,151.2` failed with "expected one
# argument" for every place south of the equator. Rewriting the pair to
# the `--flag=value` spelling is local to our own parse; the argv sent to
# the host keeps the two-token form the host expects.
NEGATIVE_VALUE_FLAGS = frozenset(
    {
        "--near",
        "--radius",
        "--radius-km",
        "--limit",
        "--offset",
        "--days",
        "--image-width",
    }
)


def normalize_negative_values(tokens: Sequence[str]) -> list[str]:
    """Return `tokens` with negative values attached to their own flag."""
    items = list(tokens)
    normalized: list[str] = []
    index = 0
    while index < len(items):
        token = items[index]
        if token == "--":
            normalized.extend(items[index:])
            break
        if token in NEGATIVE_VALUE_FLAGS and index + 1 < len(items):
            value = items[index + 1]
            if value.startswith("-") and value != "-":
                normalized.append(f"{token}={value}")
                index += 2
                continue
        normalized.append(token)
        index += 1
    return normalized


class PhotoCTLCommandError(Exception):
    """A command line argparse refused, with the code and exit status to report."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code_for(code)


class JSONArgumentParser(argparse.ArgumentParser):
    def _subcommand_names(self) -> set[str]:
        """Return what argparse calls this parser's own subcommand slot."""

        names: set[str] = set()
        for action in self._actions:
            if not isinstance(action, argparse._SubParsersAction):
                continue
            for name in (action.metavar, action.dest):
                if name and name != argparse.SUPPRESS:
                    names.add(str(name))
        return names

    def error(self, message: str) -> NoReturn:
        """Report a refused command line as a code and a sentence.

        argparse says "invalid choice" for an unknown command as well as
        for a bad `--type` or `--sort` value. Only the subcommand slot
        (`COMMAND`, or `ACTION` under `mcp`) means the command was unknown;
        a wrong value anywhere else is `invalid_argument`.
        """

        lowered = message.lower()
        code = "invalid_argument"
        choice = INVALID_CHOICE.match(message)
        if choice is not None and choice.group(1) in self._subcommand_names():
            code = "unknown_command"
            # argparse lists every command here, which buries the one word that matters.
            message = f"Unknown {choice.group(1).lower()} {choice.group(2)}. Run `{self.prog} --help` to list them."
        elif "required" in lowered and "invalid choice" not in lowered:
            code = "missing_argument"
        raise PhotoCTLCommandError(code, message)


def _catalog_limit_type(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected 1...10000") from error
    if parsed < 1 or parsed > MAX_CATALOG_ROWS:
        raise argparse.ArgumentTypeError("expected 1...10000")
    return parsed


def _catalog_offset_type(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected 0...10000") from error
    if parsed < 0 or parsed > MAX_CATALOG_ROWS:
        raise argparse.ArgumentTypeError("expected 0...10000")
    return parsed


def _offset_type(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"expected 0...{MAX_OFFSET}") from error
    if parsed < 0 or parsed > MAX_OFFSET:
        raise argparse.ArgumentTypeError(f"expected 0...{MAX_OFFSET}")
    return parsed


def _limit_type(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected 1...500") from error
    if parsed < 1 or parsed > MAX_LIMIT:
        raise argparse.ArgumentTypeError("expected 1...500")
    return parsed


def _image_width_type(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"expected 1...{DEFAULT_IMAGE_WIDTH}") from error
    if parsed < 1 or parsed > DEFAULT_IMAGE_WIDTH:
        raise argparse.ArgumentTypeError(f"expected 1...{DEFAULT_IMAGE_WIDTH}")
    return parsed


def _duplicate_limit_type(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"expected 1...{MAX_DUPLICATE_GROUPS}") from error
    if parsed < 1 or parsed > MAX_DUPLICATE_GROUPS:
        raise argparse.ArgumentTypeError(f"expected 1...{MAX_DUPLICATE_GROUPS}")
    return parsed


def _group_offset_type(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected 0...1000000") from error
    if parsed < 0 or parsed > 1_000_000:
        raise argparse.ArgumentTypeError("expected 0...1000000")
    return parsed


def _near_type(value: str) -> str:
    parts = [part.strip() for part in value.split(",")]
    if len(parts) != 2:
        raise argparse.ArgumentTypeError("expected LAT,LON")
    try:
        lat = float(parts[0])
        lon = float(parts[1])
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected LAT,LON") from error
    if not -90 <= lat <= 90 or not -180 <= lon <= 180:
        raise argparse.ArgumentTypeError("expected LAT,LON")
    return f"{lat},{lon}"


#: One line per hosted command, for `photoctl --help` and the command's own help.
HOSTED_HELP = {
    "recent": "List the newest assets, with filters",
    "search": "Find assets by name, album, caption, keyword, id, place, or content",
    "favorites": "List favorited assets",
    "albums": "List user, smart, and shared albums",
    "folders": "List album folders, or the contents of one",
    "show": "One asset's row and the albums it is in",
    "info": "One asset's full record: files, location, caption, keywords",
    "lookup": "Full records for up to 50 assets, in the order given",
    "resources": "The files behind one asset; writes nothing",
    "duplicates": "Groups of assets that are the same file imported more than once",
    "selection": "The items selected in the Photos app right now (needs the Automation grant)",
    "stats": "Library counts",
}

ASSET_ID_HELP = "Numeric id, localIdentifier, or cloudIdentifier"
ALBUM_HELP = "Only assets in the album with this title"
ALBUM_ID_HELP = "Only assets in this album, by numeric id or Photos identifier"
DATE = "DATE"
DATE_FORM = "YYYY-MM-DD, or a date with a time"
#: Why a list can stop early, under the commands that can.
SCAN_NOTE = """\
With {filters}, one call reads at most
2,000 assets, newest first. A notice on stderr says when a list stopped
there; --cursor start pages through the rest.

"""
LIST_SCAN_NOTE = SCAN_NOTE.format(filters="--subtype, --local, or --in-cloud")
SEARCH_SCAN_NOTE = SCAN_NOTE.format(
    filters="search text, --near, --keyword,\n--subtype, --local, or --in-cloud"
)


def _add_output_flags(parser: argparse.ArgumentParser, *, previews: bool, icloud: str | None = None) -> None:
    """`--json`, and the preview flags where the command draws a preview.

    The host accepts the preview flags on every command, so the commands
    that draw nothing keep taking them. Their help leaves them out.
    """

    def shown(text: str) -> str:
        return text if previews else argparse.SUPPRESS

    parser.add_argument("--json", action="store_true", help="JSON on stdout; errors are JSON on stderr")
    parser.add_argument("--no-color", action="store_true", dest="no_color", help=argparse.SUPPRESS)
    parser.add_argument("--images", action="store_true", help=shown("Draw the first result in the terminal (not with --json)"))
    parser.add_argument(
        "--image-width",
        type=_image_width_type,
        dest="image_width",
        default=DEFAULT_IMAGE_WIDTH,
        metavar="PIXELS",
        help=shown(f"Longest side of the preview (1-{DEFAULT_IMAGE_WIDTH}, default {DEFAULT_IMAGE_WIDTH})"),
    )
    parser.add_argument(
        "--image-mode",
        dest="image_mode",
        metavar="MODE",
        help=shown("kitty, iterm2, halfblock, or none (default: detected)"),
    )
    parser.add_argument(
        "--icloud",
        action="store_true",
        help=icloud or shown("Allow downloading from iCloud for the preview"),
    )


def _add_asset_filters(parser: argparse.ArgumentParser, *, dates: bool, favorite_flags: bool = True) -> None:
    """The shared filters. `favorites` lists favorites already, so it takes no favorite flags."""

    parser.add_argument(
        "--type",
        choices=("photo", "image", "video", "audio", "all"),
        default="all",
        metavar="TYPE",
        help="photo, video, audio, or all (default)",
    )
    if favorite_flags:
        favorite = parser.add_mutually_exclusive_group()
        favorite.add_argument("--favorite", "--favorites", action="store_true", help="Only favorites")
        favorite.add_argument("--no-favorite", "--no-favorites", action="store_true", dest="no_favorite", help="Only non-favorites")
    parser.add_argument("--hidden", action="store_true", help="Only hidden assets (left out otherwise)")
    availability = parser.add_mutually_exclusive_group()
    availability.add_argument("--in-cloud", action="store_true", dest="in_cloud", help="Only assets stored in iCloud (they can be on this Mac too)")
    availability.add_argument("--local", action="store_true", help="Only assets that can be shown without a download")
    parser.add_argument("--subtype", choices=SUBTYPE_CHOICES, metavar="KIND", help=", ".join(SUBTYPE_CHOICES))
    parser.add_argument(
        "--sort",
        choices=("date", "modified", "added"),
        default="date",
        metavar="ORDER",
        help="Newest first by date taken (default), modified (last changed in Photos), "
        "or added (joined the library; macOS 26)",
    )
    parser.add_argument("--limit", type=_limit_type, default=DEFAULT_LIMIT, metavar="N", help=f"Rows to return (1-{MAX_LIMIT}, default {DEFAULT_LIMIT})")
    parser.add_argument(
        "--offset",
        type=_offset_type,
        default=0,
        metavar="N",
        help=f"Skip the first N matches (0-{MAX_OFFSET}). Reaches the first {MAX_LIMIT} matches only; use --cursor to go further.",
    )
    parser.add_argument(
        "--cursor",
        metavar="CURSOR",
        help="start for a first page, then each page's nextCursor. Output becomes "
        "{items, count, nextCursor, coverage} and pages reach the end of the library.",
    )
    if dates:
        parser.add_argument("--since", metavar=DATE, help=f"Taken at or after {DATE_FORM}")
        parser.add_argument("--until", metavar=DATE, help=f"Taken at or before {DATE_FORM}")
        parser.add_argument("--days", type=int, metavar="N", help="Taken in the last N days (1-3650)")
        parser.add_argument("--added-since", dest="added_since", metavar=DATE, help="Added to the library at or after YYYY-MM-DD (macOS 26)")
        parser.add_argument("--added-until", dest="added_until", metavar=DATE, help="Added to the library at or before YYYY-MM-DD (macOS 26)")


def add_hosted_subparsers(subparsers: argparse._SubParsersAction) -> None:
    """Register the commands that run in the Capability Host, in help order."""

    def command(name: str, *, previews: bool, icloud: str | None = None, epilog: str | None = None) -> argparse.ArgumentParser:
        parser = subparsers.add_parser(
            name,
            help=HOSTED_HELP[name],
            description=HOSTED_HELP[name] + ".",
            epilog=epilog,
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        _add_output_flags(parser, previews=previews, icloud=icloud)
        return parser

    recent = command(
        "recent",
        previews=True,
        epilog=LIST_SCAN_NOTE + "examples:\n  photoctl recent --days 7 --type video\n  photoctl recent --subtype screenshot --cursor start --json",
    )
    _add_asset_filters(recent, dates=True)

    search = command(
        "search",
        previews=True,
        icloud="Allow downloading from iCloud, for the preview and for Vision",
        epilog=SEARCH_SCAN_NOTE + (
            "examples:\n"
            "  photoctl search IMG_1234\n"
            "  photoctl search --album Holiday --since 2026-01-01\n"
            "  photoctl search --near 41.9,12.5 --radius-km 5\n"
            "  photoctl search --subtype screenshot --text-in-image invoice --cursor start"
        ),
    )
    search.add_argument("query", nargs="?", help="Filename, album title, caption, keyword, or an asset id")
    search.add_argument("--near", type=_near_type, metavar="LAT,LON", help="Only assets taken near this point")
    search.add_argument("--radius-km", "--radius", type=float, dest="radius_km", metavar="KM", help="Distance from --near (default 1, from 0.001 to 1000)")
    album = search.add_mutually_exclusive_group()
    album.add_argument("--album", metavar="TITLE", help=ALBUM_HELP)
    album.add_argument("--album-id", dest="album_id", metavar="ID", help=ALBUM_ID_HELP)
    search.add_argument("--keyword", metavar="WORD", help="An exact keyword from Photos (macOS 27)")
    search.add_argument(
        "--text-in-image",
        dest="text_in_image",
        metavar="TEXT",
        help="Text Vision reads in the image, on this Mac. Slow: at most 100 images a page, so use --cursor.",
    )
    search.add_argument("--label", metavar="NAME", help="A label Vision gives the image, for example dog or beach. Same limit.")
    _add_asset_filters(search, dates=True)

    favorites = command("favorites", previews=True, epilog=LIST_SCAN_NOTE.rstrip())
    _add_asset_filters(favorites, dates=False, favorite_flags=False)

    albums = command("albums", previews=False)
    albums.add_argument("--kind", choices=("user", "smart", "shared", "all"), default="all", metavar="KIND", help="user, smart, shared, or all (default)")
    # An older spelling of --kind.
    albums.add_argument("--type", choices=("user", "smart", "shared", "all"), dest="album_type", help=argparse.SUPPRESS)
    albums.add_argument("--limit", type=_catalog_limit_type, metavar="N", help="Stop after N albums (1-10000, default: all)")
    albums.add_argument("--offset", type=_catalog_offset_type, default=0, metavar="N", help="Skip the first N albums (0-10000)")

    folders = command("folders", previews=False, epilog="examples:\n  photoctl folders\n  photoctl folders Travel")
    folders.add_argument("folder", nargs="?", help="List this folder's contents: a numeric id or a title")
    folders.add_argument("--id", dest="folder_id", metavar="ID", help="The folder, by numeric id or Photos identifier")
    folders.add_argument("--name", dest="folder_name", metavar="TITLE", help="The folder, by title")
    folders.add_argument("--limit", type=_catalog_limit_type, metavar="N", help="Stop after N entries (1-10000, default: all)")

    for name in ("show", "info", "resources"):
        command(name, previews=True).add_argument("id", help=ASSET_ID_HELP)

    lookup = command("lookup", previews=False)
    lookup.add_argument("ids", nargs="+", metavar="id", help=f"Up to {MAX_LOOKUP_IDS} ids: numeric, localIdentifier, or cloudIdentifier")

    duplicates = command(
        "duplicates",
        previews=False,
        icloud="With --verify, download originals that are only in iCloud",
    )
    duplicates.add_argument("--type", choices=("photo", "image", "video", "audio", "all"), default="all", metavar="TYPE", help="photo, video, audio, or all (default)")
    duplicates.add_argument("--since", metavar=DATE, help=f"Taken at or after {DATE_FORM}")
    duplicates.add_argument("--until", metavar=DATE, help=f"Taken at or before {DATE_FORM}")
    duplicates.add_argument("--days", type=int, metavar="N", help="Taken in the last N days (1-3650)")
    duplicate_album = duplicates.add_mutually_exclusive_group()
    duplicate_album.add_argument("--album", metavar="TITLE", help=ALBUM_HELP)
    duplicate_album.add_argument("--album-id", dest="album_id", metavar="ID", help=ALBUM_ID_HELP)
    duplicates.add_argument("--verify", action="store_true", help="Hash the originals to confirm byte-identical copies")
    duplicates.add_argument("--limit", type=_duplicate_limit_type, default=25, metavar="N", help=f"Groups per call (1-{MAX_DUPLICATE_GROUPS}, default 25)")
    duplicates.add_argument("--offset", type=_group_offset_type, default=0, metavar="N", help="Skip the first N groups")

    command("selection", previews=True)
    command("stats", previews=False)
