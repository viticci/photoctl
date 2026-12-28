"""PhotoCTL command-line entry: local commands plus hosted dispatch."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
from pathlib import Path
from typing import Sequence

from . import VERSION
from .broker import restart_host, run as broker_run
from .capability_policy import HOSTED_COMMANDS, LOCAL_COMMANDS, WRITE_VERBS
from .commands import (
    ASSET_ID_HELP,
    DEFAULT_IMAGE_WIDTH,
    JSONArgumentParser,
    PhotoCTLCommandError,
    ZOOM_HELP,
    add_hosted_subparsers,
    normalize_negative_values,
    zoom_type,
)
from .doctor import run_capabilities, run_doctor
from .exit_codes import exit_code_for
from .jsonutil import emit_error, emit_json
from .onboard import run_onboard

EXAMPLES = """\
examples:
  photoctl onboard                      first-time setup
  photoctl recent --days 7
  photoctl search IMG_1234
  photoctl info 42
  photoctl export 42 --out ~/Desktop/export
  photoctl help search                  every flag for one command

Agents: add --json to every command. When one fails, run
`photoctl doctor --for-agent --json` and follow its fix."""


def build_parser() -> argparse.ArgumentParser:
    parser = JSONArgumentParser(
        prog="photoctl",
        description="Read Apple Photos from the terminal. It never changes an original.",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument("--json", action="store_true", help="JSON on stdout; errors are JSON on stderr")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI color")
    parser.add_argument("--images", action="store_true", help="Draw the first result in the terminal (not with --json)")
    parser.add_argument("--version", "-V", action="store_true", help="Print version and exit")
    sub = parser.add_subparsers(dest="cmd", metavar="COMMAND", title="commands", parser_class=JSONArgumentParser)

    def local(name: str, summary: str, **kwargs: object) -> argparse.ArgumentParser:
        return sub.add_parser(
            name,
            help=summary,
            description=summary + ".",
            formatter_class=argparse.RawDescriptionHelpFormatter,
            **kwargs,
        )

    # Help lists commands in this order: reading, files, setup, the rest.
    add_hosted_subparsers(sub)

    preview = local(
        "preview",
        "Save a JPEG preview of one asset",
        epilog="example:\n  photoctl preview 42 --out ~/Desktop/42.jpeg --image-width 1024",
    )
    preview.add_argument("id", help=ASSET_ID_HELP)
    preview.add_argument("--out", required=True, dest="out", metavar="FILE", help="Where to write the JPEG; an existing file is replaced")
    preview.add_argument("--icloud", action="store_true", help="Allow downloading from iCloud")
    preview.add_argument(
        "--image-width",
        dest="image_width",
        type=int,
        default=DEFAULT_IMAGE_WIDTH,
        metavar="PIXELS",
        help=f"Longest side of the preview (1-{DEFAULT_IMAGE_WIDTH}, default {DEFAULT_IMAGE_WIDTH})",
    )
    _output_flags(preview)

    export = local(
        "export",
        "Copy an asset's original, edited, Live Photo, or RAW files into a folder",
        epilog="examples:\n  photoctl export 42 --out ~/Desktop/export\n  photoctl export 42 --out ~/Desktop/export --resource edited,live --icloud",
    )
    export.add_argument("id", help=ASSET_ID_HELP)
    export.add_argument("--out", required=True, dest="out", metavar="FOLDER", help="Destination folder, created if missing. Existing files are never replaced.")
    export.add_argument(
        "--resource",
        action="append",
        dest="resources",
        metavar="ROLE",
        help="original (default), edited, live, raw, or all. Repeat or comma-separate.",
    )
    export.add_argument("--icloud", action="store_true", help="Allow downloading files that are only in iCloud")
    export.add_argument(
        "--timeout",
        type=int,
        default=None,
        metavar="SECONDS",
        help="How long to wait for each file (10-3600, default 600)",
    )
    _output_flags(export)

    mark = local(
        "mark",
        "Collect photos in an album: to delete, the best, or to retouch",
        epilog=(
            "Off until you run `photoctl edit on`. The photos go into the album To Delete, Best Photos,\n"
            "or To Retouch, and no other. Nothing is deleted. `delete` leaves favorites alone.\n\n"
            "examples:\n"
            "  photoctl mark best 42 43\n"
            "  photoctl mark delete 44\n"
            "  photoctl mark delete 44 --undo        take it out again"
        ),
    )
    from .mark import ALBUMS

    mark.add_argument("album", choices=ALBUMS, help="; ".join(f"{name}: the album {title}" for name, title in ALBUMS.items()))
    mark.add_argument("ids", nargs="+", metavar="ID", help=ASSET_ID_HELP)
    mark.add_argument("--undo", action="store_true", help="Take the photos out of the album")
    _output_flags(mark)

    from .edit import ACTIONS, SLIDERS

    edit = local(
        "edit",
        "Edit one photo in place, keeping its original",
        epilog=(
            "Off until you run `photoctl edit on`. Settings land on top of PhotoCTL's last edit of\n"
            "the photo; 0 clears one. A photo edited in Photos or another app is never overwritten.\n\n"
            "examples:\n"
            "  photoctl edit on\n"
            "  photoctl edit preview 42 --exposure 0.3 --shadows 20 --out ~/Desktop/42.jpeg\n"
            "  photoctl edit apply 42 --exposure 0.3 --shadows 20\n"
            "  photoctl edit undo 42                 back one edit\n"
            "  photoctl edit revert 42               back to the original"
        ),
    )
    edit.add_argument(
        "action",
        choices=ACTIONS,
        help="on, off, or status; with an id: status, preview, apply, undo, or revert",
    )
    edit.add_argument("id", nargs="?", help=ASSET_ID_HELP)
    for slider in SLIDERS:
        edit.add_argument(
            slider.flag,
            dest=f"slider_{slider.name}",
            type=float,
            metavar="N",
            help=f"{slider.help} ({slider.low:g} to {slider.high:g})",
        )
    edit.add_argument("--crop", metavar="SHAPE", help="Shape to crop to, WIDTH:HEIGHT such as 1:1, 4:5, or 16:9; original keeps the photo's own")
    edit.add_argument("--crop-to", dest="crop_to", metavar="X,Y,W,H", help="What the crop has to hold: a box in fractions of the uncropped photo from its top left; works out the size and place")
    edit.add_argument("--crop-scale", dest="crop_scale", type=float, metavar="N", help="Size of the crop, 0.05-1 of the largest that fits (default 1)")
    edit.add_argument("--crop-center", dest="crop_center", type=zoom_type, metavar="X,Y", help="Middle of the crop, 0-1 from the top left (default 0.5,0.5)")
    edit.add_argument("--neutral", metavar="X,Y", help="A point on something white or gray, 0-1 from the top left of the uncropped photo; works out warmth and tint")
    edit.add_argument(
        "--layers",
        metavar="JSON",
        help="Edits of parts of the photo, as a JSON list or @FILE; docs/commands.md shows the fields",
    )
    edit.add_argument("--draft", metavar="ID", help="Go on from what this preview drew")
    edit.add_argument("--fresh", action="store_true", help="Start from the original, not from PhotoCTL's last edit")
    edit.add_argument("--out", dest="out", metavar="FILE", help="With preview: where to write the JPEG; an existing file is replaced")
    edit.add_argument("--image-width", dest="image_width", type=int, metavar="PIXELS", help="With preview: longest side (64-2048, default 1024)")
    edit.add_argument("--zoom", type=zoom_type, metavar="X,Y", help=f"With preview: {ZOOM_HELP[0].lower()}{ZOOM_HELP[1:]}")
    edit.add_argument("--highlight", metavar="LAYER", help="With preview: show in red what a layer covers")
    edit.add_argument("--uncropped", action="store_true", help="With preview: leave out straighten and crop")
    edit.add_argument("--compare", action="store_true", help="With preview: show the original and the edit in one picture")
    edit.add_argument("--icloud", action="store_true", help="Allow downloading the original from iCloud")
    _output_flags(edit)

    match = local(
        "match",
        "Check whether a photo or video file is already in the library",
        epilog="example:\n  photoctl match ~/Downloads/IMG_1234.HEIC",
    )
    match.add_argument("file", metavar="FILE", help="The file to look for; it is read, never imported")
    match.add_argument("--icloud", action="store_true", help="Allow downloading same-size originals from iCloud to compare them")
    match.add_argument(
        "--full",
        action="store_true",
        help="Look for the file's name in the whole library, not only the first 2,000 assets. "
        "Can take minutes; matters for a file with no capture date",
    )
    # The MCP server passes an uploaded file's own name here.
    match.add_argument("--name", help=argparse.SUPPRESS)
    _output_flags(match)

    onboard = local("onboard", "Guided setup: Photos access, AI apps, optional selection access and Tailscale")
    onboard.add_argument("--no-mcp", action="store_true", help="Skip connecting AI apps and Tailscale")
    onboard.add_argument("--no-tailscale", action="store_true", help="Skip the Tailscale step")
    onboard.add_argument("--yes", action="store_true", help="Connect detected AI apps without asking (never enables Tailscale)")
    _output_flags(onboard)

    doctor = local("doctor", "Check the installation, the host, and Photos access")
    doctor.add_argument("--for-agent", action="store_true", help="Add agent_note: the one next step for an agent")
    _output_flags(doctor)

    capabilities = local("capabilities", "What this Mac can read, and what each feature needs")
    _output_flags(capabilities)

    permissions = local("permissions", "Photos and Automation access for the host; restart the host")
    permissions.add_argument(
        "action",
        nargs="?",
        default="status",
        choices=("status", "photos", "automation", "restart-host"),
        help="status (default), photos (ask for the library), automation (ask for the Photos selection), or restart-host",
    )
    _output_flags(permissions)

    from .mcp.cli import register_mcp_command

    register_mcp_command(sub)

    completion = local("completion", "Print shell completion for zsh, bash, or fish")
    completion.add_argument(
        "shell",
        nargs="?",
        default="zsh",
        choices=("zsh", "bash", "fish"),
        help="zsh (default), bash, or fish",
    )
    _output_flags(completion)

    help_cmd = local("help", "Show help for a command")
    help_cmd.add_argument(
        "topic",
        nargs="*",
        metavar="COMMAND",
        help="The command to explain, and optionally its action: help mcp install",
    )
    # Accepted so `--json` can go on every command; help is always text.
    _output_flags(help_cmd)

    _output_flags(local("version", "Print the version"))
    _output_flags(local("splash", "Show the banner"))

    return parser


def _plain_help(parser: argparse.ArgumentParser) -> None:
    """Turn off the color argparse adds to help from Python 3.14 on."""

    parser.color = False
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for nested in action.choices.values():
                _plain_help(nested)


def _output_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="JSON on stdout; errors are JSON on stderr")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI color")


#: Flags the client answers itself, so the host never sees them.
_CLIENT_ONLY_FLAGS = frozenset({"--version", "-V", "--help", "-h", "--no-color"})
#: Flags that mean the same thing however often they are given.
_REPEATABLE_FLAGS = frozenset({"--images", "--icloud", "--json"})


def _hosted_argv(command: str, raw: Sequence[str]) -> list[str]:
    """The argv the host gets: the command first, then the words as typed.

    Runs after argparse accepted `raw`, so the only words in front of the
    command are top-level flags, and no flag's value can be one of the
    names filtered here. Everything from the command's own `--` on is the
    caller's text and is forwarded untouched.
    """

    items = list(raw)
    at = items.index(command)
    rest = items[at + 1 :]
    cut = rest.index("--") if "--" in rest else len(rest)
    argv = [command]
    for item in [*items[:at], *rest[:cut]]:
        if item in _CLIENT_ONLY_FLAGS or item == "--":
            continue
        if item in _REPEATABLE_FLAGS and item in argv:
            continue
        argv.append(item)
    return argv + rest[cut:]


def _print_version(*, json_mode: bool) -> int:
    if json_mode:
        emit_json({"name": "photoctl", "version": VERSION})
    else:
        print(f"photoctl {VERSION}")
    return 0


def _print_splash(*, json_mode: bool = False, no_color: bool = False) -> int:
    from .splash import color_enabled, render_splash, render_splash_json, splash_width

    width = splash_width()
    if json_mode:
        print(render_splash_json(width=width, version=VERSION))
        return 0
    color = (not no_color) and color_enabled()
    print(render_splash(color=color, width=width, version=VERSION))
    return 0


def _preview(args: argparse.Namespace, *, json_mode: bool) -> int:
    from .broker import HostedBrokerError, request_preview

    # `--image-width 0` used to read as "not given": `0 or 2048` is 2048,
    # so a zero width silently produced a full-width preview instead of
    # the refusal 2049 gets.
    raw_width = getattr(args, "image_width", DEFAULT_IMAGE_WIDTH)
    width = DEFAULT_IMAGE_WIDTH if raw_width is None else int(raw_width)
    if width < 1 or width > DEFAULT_IMAGE_WIDTH:
        emit_error(
            code="invalid_argument",
            message=f"Invalid image-width: expected 1...{DEFAULT_IMAGE_WIDTH}.",
        )
        return 2
    dest = _path(args.out)
    if os.path.isdir(dest):
        emit_error(code="invalid_argument", message="--out must be a file path, not a directory.")
        return 2
    try:
        data = request_preview(
            str(args.id),
            width=width,
            icloud=bool(getattr(args, "icloud", False)),
        )
    except HostedBrokerError as error:
        emit_error(code=error.code, message=error.message)
        return exit_code_for(error.code)
    # Create the directory only once the bytes exist. Asking first left
    # `/tmp/t/deep/` behind every time `preview` was aimed at an id the
    # library does not have.
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        _replace_file(dest, data)
    except OSError as error:
        emit_error(code="preview_unavailable", message=str(error))
        return 1
    payload = {
        "id": str(args.id),
        "path": str(dest.resolve()),
        "bytes": dest.stat().st_size,
        "contentType": "image/jpeg",
    }
    if json_mode:
        emit_json(payload)
    else:
        print(payload["path"])
    return 0


def _replace_file(dest, data: bytes) -> None:
    """Write `data` beside `dest`, then rename it over `dest` in one step.

    A failed write leaves the old file whole, and a symlink at `dest` is
    replaced by the new file instead of being written through.
    """

    import contextlib
    import tempfile

    fd, temporary = tempfile.mkstemp(prefix=f".{dest.name}.", dir=dest.parent)
    try:
        # mkstemp makes the file 0600, and it stays that way: a preview is a
        # private photo, not something other accounts on the Mac should read.
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temporary, dest)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def _exit_on_hangup() -> None:
    """Let an export remove its partial file when the Terminal window closes
    or `kill` ends it. Python would otherwise stop at once, cleanup included."""

    def leave(number: int, _frame: object) -> None:
        # A shell can send the same signal twice; the second must not stop the cleanup.
        signal.signal(number, signal.SIG_IGN)
        raise SystemExit(128 + number)

    # The MCP server exports from a worker thread, where Python takes no handlers.
    if threading.current_thread() is threading.main_thread():
        for number in (signal.SIGHUP, signal.SIGTERM):
            if signal.getsignal(number) == signal.SIG_DFL:  # `nohup` ignores SIGHUP; keep that
                signal.signal(number, leave)


def _export(args: argparse.Namespace, *, json_mode: bool) -> int:
    from .export import (
        DEFAULT_TIMEOUT,
        MAX_TIMEOUT,
        ExportArgumentError,
        export_asset,
        human_lines,
        parse_roles,
    )

    timeout = DEFAULT_TIMEOUT if args.timeout is None else int(args.timeout)
    if timeout < 10 or timeout > MAX_TIMEOUT:
        emit_error(code="invalid_argument", message=f"Invalid timeout: expected 10...{MAX_TIMEOUT}.")
        return 2
    _exit_on_hangup()
    try:
        roles, optional = parse_roles(args.resources)
        payload = export_asset(
            str(args.id),
            _path(args.out).absolute(),
            roles,
            optional=optional,
            allow_network=bool(args.icloud),
            timeout=timeout,
        )
    except ExportArgumentError as error:
        emit_error(code="invalid_argument", message=str(error))
        return 2
    if json_mode:
        emit_json(payload)
    else:
        print("\n".join(human_lines(payload)))
    failures = [item for item in payload["items"] if item["status"] in {"failed", "unavailable"}]
    if not failures:
        return 0
    # stdout already says what happened to every file. The error names the
    # first failure so a script can branch on one code.
    first = failures[0]
    emit_error(
        code=str(first.get("code") or "export_failed"),
        message=f"{len(failures)} of {len(payload['items'])} file(s) were not exported. {first.get('message', '')}".strip(),
    )
    return exit_code_for(str(first.get("code") or "export_failed"))


def _edit(args: argparse.Namespace, *, json_mode: bool) -> int:
    from .broker import HostedBrokerError
    from .edit import SLIDERS, editing_on, human_lines, parse_aspect, parse_layers, request_edit, set_editing

    def wrong(message: str) -> int:
        emit_error(code="invalid_argument", message=message)
        return 2

    action = args.action
    settings = {
        slider.name: value for slider in SLIDERS if (value := getattr(args, f"slider_{slider.name}")) is not None
    }
    if args.crop is not None:
        try:
            settings["cropAspect"] = parse_aspect(args.crop)
        except ValueError as error:
            return wrong(f"Invalid crop: {error}.")
    if args.crop_scale is not None:
        settings["cropScale"] = args.crop_scale
    if args.crop_center is not None:
        settings["cropX"], settings["cropY"] = (float(part) for part in args.crop_center.split(","))
    places = {}
    for name, text, count in (("crop-to", args.crop_to, 4), ("neutral", args.neutral, 2)):
        if text is not None:
            try:
                places[name] = [float(part) for part in text.split(",")]
            except ValueError:
                places[name] = []
            if len(places[name]) != count or not all(0 <= value <= 1 for value in places[name]):
                return wrong(f"Invalid {name}: expected {count} numbers from 0 to 1, separated by commas.")
    layers = None
    if args.layers is not None:
        try:
            layers = parse_layers(args.layers)
        except (OSError, ValueError) as error:
            return wrong(f"Invalid layers: {error}.")
    if action not in {"preview", "apply"} and (settings or places or layers or args.draft or args.fresh):
        return wrong(f"`edit {action}` takes no settings.")
    if args.draft and args.fresh:
        return wrong("--draft and --fresh exclude each other.")
    view = args.out or args.image_width is not None or args.zoom or args.highlight or args.uncropped or args.compare
    if action != "preview" and view:
        return wrong("--out, --image-width, --zoom, --highlight, --uncropped, and --compare go with `edit preview`.")
    if args.compare and (args.zoom or args.highlight):
        return wrong("--compare shows the whole photo, so it goes without --zoom and --highlight.")

    if action in {"on", "off"} or (action == "status" and args.id is None):
        if args.id is not None:
            return wrong(f"`edit {action}` takes no id.")
        if action != "status":
            try:
                set_editing(action == "on")
            except OSError as error:
                emit_error(code="edit_failed", message=str(error))
                return 1
        if json_mode:
            emit_json({"editing": editing_on()})
        else:
            print(f"Editing is {'on' if editing_on() else 'off'}")
        return 0
    if args.id is None:
        return wrong(f"`edit {action}` needs an asset id.")
    if action == "preview" and not args.out:
        return wrong("`edit preview` needs --out FILE.")
    try:
        payload, image = request_edit(
            args.id,
            action,
            settings=settings,
            layers=layers,
            draft=args.draft,
            fresh=args.fresh,
            width=args.image_width,
            zoom=args.zoom,
            highlight=args.highlight,
            uncropped=args.uncropped,
            compare=args.compare,
            crop_to=places.get("crop-to"),
            neutral=places.get("neutral"),
            icloud=args.icloud,
        )
    except HostedBrokerError as error:
        emit_error(code=error.code, message=error.message)
        return exit_code_for(error.code)
    if action == "preview":
        dest = _path(args.out)
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            _replace_file(dest, image)
        except OSError as error:
            emit_error(code="preview_unavailable", message=str(error))
            return 1
        payload = {**payload, "path": str(dest.resolve()), "bytes": len(image), "contentType": "image/jpeg"}
    if json_mode:
        emit_json(payload)
    else:
        print("\n".join([*human_lines(payload), *([payload["path"]] if "path" in payload else [])]))
    return 0


def _path(value: object) -> Path:
    """`~` and `~user` expanded. A file can also be called `~image.jpg`."""

    path = Path(str(value))
    try:
        return path.expanduser()
    except RuntimeError:
        return path


def _mark(args: argparse.Namespace, *, json_mode: bool) -> int:
    from .broker import HostedBrokerError
    from .mark import MAX_MARK_PHOTOS, human_lines, request_mark

    if len(args.ids) > MAX_MARK_PHOTOS:
        emit_error(code="invalid_argument", message=f"Give at most {MAX_MARK_PHOTOS} ids.")
        return 2
    try:
        payload = request_mark(args.album, args.ids, undo=args.undo)
    except HostedBrokerError as error:
        emit_error(code=error.code, message=error.message)
        return exit_code_for(error.code)
    if json_mode:
        emit_json(payload)
    else:
        print("\n".join(human_lines(payload)))
    return 0


def _match(args: argparse.Namespace, *, json_mode: bool) -> int:
    from .broker import HostedBrokerError
    from .match import MatchInputError, human_lines, match_file

    try:
        payload = match_file(
            _path(args.file), name=args.name, allow_network=bool(args.icloud), full=bool(args.full)
        )
    except MatchInputError as error:
        emit_error(code="invalid_argument", message=str(error))
        return 2
    except HostedBrokerError as error:
        emit_error(code=error.code, message=error.message)
        return exit_code_for(error.code)
    if json_mode:
        emit_json(payload)
    else:
        print("\n".join(human_lines(payload)))
    return 0


def _failure_code(exc: Exception) -> str:
    """The code the failure carries, or `capability_host_unavailable`."""
    code = getattr(exc, "code", None)
    return code if isinstance(code, str) and code else "capability_host_unavailable"


def _permissions(action: str, *, json_mode: bool) -> int:
    from .broker import permission_status, request_permission

    if action == "restart-host":
        payload = restart_host()
        restarted = payload.get("status") == "restarted"
        if json_mode:
            emit_json(payload)
        elif restarted:
            print("PhotoCTL Capability Host: restarted")
        else:
            reason = payload.get("stderr") or f"launchctl exited {payload.get('exitCode')}"
            print(f"PhotoCTL Capability Host: not restarted ({reason})")
        return 0 if restarted else 1
    if action == "automation":
        try:
            payload = request_permission("automation")
        except Exception as exc:
            emit_error(code=_failure_code(exc), message=str(exc))
            return 1
        state = payload.get("automation")
        if json_mode:
            emit_json(payload)
        else:
            print(f"Automation (Photos selection): {state}")
            if state == "photosNotRunning":
                print("Open Photos first: macOS asks about Automation only while Photos is running.")
            elif state == "denied":
                print(
                    "Allow it in System Settings → Privacy & Security → Automation → "
                    "PhotoCTL Capability Host → Photos."
                )
        return 0 if state == "granted" else 1
    if action == "photos":
        try:
            payload = request_permission("photos")
        except Exception as exc:
            # The broker already decided what went wrong (timeout, bad frame,
            # unhealthy host). Calling all of it "unavailable" threw away the
            # one diagnosis this command exists to report.
            emit_error(code=_failure_code(exc), message=str(exc))
            return 1
        if json_mode:
            emit_json(payload)
        else:
            print(f"Photos authorization: {payload.get('photos')}")
            if payload.get("photos") in {"denied", "restricted", "limited"}:
                print(
                    "Grant Photos to PhotoCTL Capability Host in System Settings → "
                    "Privacy & Security → Photos. Do not grant Photos to Terminal or Python."
                )
        photos = payload.get("photos")
        return 0 if photos in {"authorized", "limited"} else 1
    try:
        payload = permission_status()
    except Exception as exc:
        emit_error(code=_failure_code(exc), message=str(exc))
        return 1
    if json_mode:
        emit_json(payload)
    else:
        labels = {"photos": "Photos authorization", "automation": "Automation (Photos selection)"}
        for key, value in payload.items():
            print(f"{labels.get(key, key)}: {value}")
    photos = payload.get("photos")
    return 0 if photos in {"authorized", "limited"} else 1


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command. Ctrl-C, or a reader that goes away early, ends it quietly.

    `photoctl recent --json | head -1` closes the pipe while output is still
    being written. Python's own recipe applies: point stdout at devnull, so
    the flush at exit cannot fail a second time, and exit 1 without a
    traceback.

    Ctrl-C ends the process by the signal itself. The shell reports 130, and
    a script's loop around photoctl stops too, which a plain exit 130 does not do.
    """

    try:
        code = _main(argv)
        sys.stdout.flush()
        return code
    except BrokenPipeError:
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except (AttributeError, OSError, ValueError):
            pass
        return 1
    except KeyboardInterrupt:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGINT)
        return 130


def _main(argv: Sequence[str] | None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and (raw[0] in {"--version", "-V"} or raw == ["version"]):
        return _print_version(json_mode="--json" in raw)
    parser = build_parser()
    if "--no-color" in raw or "NO_COLOR" in os.environ or os.environ.get("CLICOLOR") == "0":
        _plain_help(parser)
    if not raw or raw in (["--help"], ["-h"]):
        _print_splash()
        parser.print_help()
        return 0

    command_token = next((item for item in raw if not item.startswith("-")), None)
    if command_token in WRITE_VERBS:
        emit_error(
            code="read_only",
            message="PhotoCTL does not add, delete, or organize photos in the library.",
        )
        return 1

    try:
        args = parser.parse_args(normalize_negative_values(raw))
    except PhotoCTLCommandError as error:
        emit_error(code=error.code, message=error.message)
        return error.exit_code
    except SystemExit as exc:
        code = exc.code
        if code in (0, None):
            return 0
        try:
            return int(code)
        except (TypeError, ValueError):
            return 2

    options = raw[:raw.index("--")] if "--" in raw else raw
    json_mode = bool(getattr(args, "json", False) or "--json" in options)
    # A command's own `--no-color` default would hide one given before it.
    no_color = "--no-color" in options
    command = getattr(args, "cmd", None)
    if getattr(args, "version", False) and not command:
        return _print_version(json_mode=json_mode)
    if command is None or command == "splash":
        return _print_splash(json_mode=json_mode, no_color=no_color)
    if command in HOSTED_COMMANDS:
        return broker_run(_hosted_argv(command, raw), json_mode=json_mode)

    if command == "help":
        topic = list(getattr(args, "topic", None) or [])
        if topic:
            try:
                # `help mcp install` is `mcp install --help`.
                parser.parse_args([*topic, "--help"])
            except PhotoCTLCommandError as error:
                # `help bogus` used to end in a traceback.
                emit_error(code=error.code, message=error.message)
                return error.exit_code
            except SystemExit as exc:
                return 0 if exc.code in (0, None) else 2
            return 0
        if not json_mode:
            _print_splash(no_color=no_color)
        parser.print_help()
        return 0
    if command == "version":
        return _print_version(json_mode=json_mode)
    if command == "doctor":
        return run_doctor(json_mode=json_mode, for_agent=bool(getattr(args, "for_agent", False)))
    if command == "capabilities":
        return run_capabilities(json_mode=json_mode)
    if command == "onboard":
        return run_onboard(
            json_mode=json_mode,
            no_mcp=bool(getattr(args, "no_mcp", False)),
            no_tailscale=bool(getattr(args, "no_tailscale", False)),
            yes=bool(getattr(args, "yes", False)),
        )
    if command == "permissions":
        return _permissions(getattr(args, "action", "status"), json_mode=json_mode)
    if command == "preview":
        return _preview(args, json_mode=json_mode)
    if command == "export":
        return _export(args, json_mode=json_mode)
    if command == "edit":
        return _edit(args, json_mode=json_mode)
    if command == "mark":
        return _mark(args, json_mode=json_mode)
    if command == "match":
        return _match(args, json_mode=json_mode)
    if command == "mcp":
        from .mcp.cli import dispatch as mcp_dispatch

        # An action's own `--json` default would hide one given before `mcp`.
        return mcp_dispatch(args, json_mode=json_mode)
    if command == "completion":
        if json_mode:
            emit_json({"shell": getattr(args, "shell", "zsh"), "commands": sorted(LOCAL_COMMANDS | HOSTED_COMMANDS)})
            return 0
        from .completion import render

        print(render(args.shell, parser))
        return 0

    emit_error(code="unknown_command", message=f"Unknown command {command}.")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
