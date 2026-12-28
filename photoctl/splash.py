"""PhotoCTL's bloom splash — the Photos flower, drawn in block elements.

Apple's Photos icon is an eight-petal pinwheel: eight saturated wedges sweeping
clockwise from orange at twelve o'clock, around a bright white hub. PhotoCTL
reads that library, so it wears that mark. The bloom here is redrawn from the
icon's own sampled hues at terminal resolution, in solid block elements that
hold their shape in any terminal font.

PHOTOCTL is eight letters and the bloom has eight petals, so the wordmark takes
one petal hue per letter in wheel order: P orange, H yellow, O green, T
emerald, O blue, C violet, T pink, L red.

Colour is per cell, not per row. The glyph carries the silhouette and a
parallel key string carries the hue, so the mark still reads with colour off.

Width contract
    ≥68  bloom + wordmark
    46–67 compact bloom + title
    <46  ``PhotoCTL`` + version only
    hard cap 80 columns

``NO_COLOR``, a non-TTY, or ``TERM=dumb`` drop CSI.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import textwrap
from collections.abc import Mapping, Sequence
from typing import TextIO

type RGB = tuple[int, int, int]
type Segment = tuple[str, RGB | None]
type CommandPair = tuple[str, str]

# Sampled from /System/Applications/Photos.app AppIcon at radii 0.38, 0.48 and
# 0.56, clockwise from twelve o'clock. Stable across all three radii.
ORANGE: RGB = (255, 134, 0)  # 12:00
YELLOW: RGB = (255, 197, 0)  # 1:30
GREEN: RGB = (126, 203, 0)  # 3:00
EMERALD: RGB = (0, 200, 109)  # 4:30
BLUE: RGB = (0, 152, 235)  # 6:00
VIOLET: RGB = (139, 118, 213)  # 7:30
PINK: RGB = (255, 92, 161)  # 9:00
RED: RGB = (255, 77, 83)  # 10:30

PETALS: tuple[RGB, ...] = (ORANGE, YELLOW, GREEN, EMERALD, BLUE, VIOLET, PINK, RED)

HUB: RGB = (250, 247, 245)
MUTED: RGB = (142, 149, 158)
RAIL: RGB = (92, 99, 110)

TAGLINE = "Apple Photos, from the terminal."
FULL_SPLASH_MIN_WIDTH = 68
COMPACT_SPLASH_MIN_WIDTH = 46
MAX_PANEL_WIDTH = 80
MIN_BOX_WIDTH = 12

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CSI_OR_OSC = re.compile(r"\x1b[@-_][0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")

# How far a pale cell is lifted toward white. The icon's petals wash out into
# the hub rather than meeting it at an edge; one tint step is enough to read.
_TINT = 0.46


def _tint(color: RGB, amount: float = _TINT) -> RGB:
    return (
        round(color[0] + (255 - color[0]) * amount),
        round(color[1] + (255 - color[1]) * amount),
        round(color[2] + (255 - color[2]) * amount),
    )


# Uppercase is a full petal hue, lowercase the same hue tinted toward the hub,
# ``w`` the hub itself, and a space is transparent.
_PETAL_KEYS: dict[str, RGB] = {
    "O": ORANGE,
    "Y": YELLOW,
    "G": GREEN,
    "E": EMERALD,
    "B": BLUE,
    "V": VIOLET,
    "P": PINK,
    "R": RED,
}

KEY_COLORS: dict[str, RGB] = {
    **_PETAL_KEYS,
    **{key.lower(): _tint(color) for key, color in _PETAL_KEYS.items()},
    "w": HUB,
}

# The bloom: nineteen cells wide, nine rows tall. Half blocks round the top and
# bottom of each flank so the silhouette reads as a flower and not a slab.
BLOOM = (
    "       ▄███▄       ",
    "  ▄█████████████▄  ",
    "  ███████████████  ",
    " ▄███████████████▄ ",
    "███████████████████",
    " ▀███████████████▀ ",
    "  ███████████████  ",
    "  ▀█████████████▀  ",
    "       ▀███▀       ",
)

BLOOM_KEYS = (
    "       OOOOO       ",
    "  RRRRROOOOOYYYYY  ",
    "  RRRRRROOOYYYYYY  ",
    " PPRRRRROOOYYYYYGG ",
    "PPPPPPPpwwwgGGGGGGG",
    " PPPPPVVvbeEEGGGGG ",
    "  VVVVVVBBBEEEEEE  ",
    "  VVVVVBBBBBEEEEE  ",
    "       BBBBB       ",
)

# The same bloom at two rows, for terminals too narrow for the full mark. Eight
# cells, one per petal, in wheel order.
COMPACT_BLOOM = (
    " ▄██▄ ",
    " ▀██▀ ",
)

COMPACT_BLOOM_KEYS = (
    " ROYG ",
    " PVBE ",
)

# Original 3-line PHOTOCTL - cut corners, not FIGlet ANSI Shadow.
# Row three is always a half block, so every letter ends on the same
# baseline. A full block there made P, H and T hang half a cell lower
# than O, C and L.
_LETTERS: dict[str, tuple[str, str, str]] = {
    "P": ("█▀▀█", "█▀▀▀", "▀   "),
    "H": ("█  █", "█▀▀█", "▀  ▀"),
    "O": ("█▀▀█", "█  █", "▀▀▀▀"),
    "T": ("▀▀█▀▀", "  █  ", "  ▀  "),
    "C": ("█▀▀▀", "█   ", "▀▀▀▀"),
    "L": ("█   ", "█   ", "▀▀▀▀"),
}

# One petal hue per letter, in the same clockwise order as the bloom.
_LETTER_KEYS = ("O", "Y", "G", "E", "B", "V", "P", "R")

# Where the text block starts inside the nine bloom rows: three wordmark rows,
# a blank, then the version line, centred against the mark.
_WORDMARK_TOP = 2

COMMANDS: tuple[CommandPair, ...] = (
    ("photoctl recent", "Browse recent assets."),
    ("photoctl search", "Find photos and videos."),
    ("photoctl show", "Inspect one asset."),
    ("photoctl albums", "List albums."),
    ("photoctl export", "Copy originals and edits to a folder."),
    ("photoctl match", "Is this file already in Photos?"),
    ("photoctl onboard", "Set up Photos access and AI apps."),
    ("photoctl mcp install", "Connect your AI apps."),
    ("photoctl doctor --for-agent", "Agent-ready health report."),
)


def _wordmark(
    letters: Mapping[str, tuple[str, str, str]],
) -> tuple[tuple[str, str, str], tuple[str, str, str]]:
    """Return the three wordmark rows and their parallel colour-key rows."""
    rows = ["", "", ""]
    keys = ["", "", ""]
    for index, glyph in enumerate("PHOTOCTL"):
        gap = "" if index == 0 else " "
        key = _LETTER_KEYS[index]
        for row, piece in enumerate(letters[glyph]):
            rows[row] += gap + piece
            keys[row] += gap + key * len(piece)
    return (rows[0], rows[1], rows[2]), (keys[0], keys[1], keys[2])


WORDMARK, WORDMARK_KEYS = _wordmark(_LETTERS)


def _stream_is_tty(stream: TextIO) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, OSError):
        return False


def _output_stream(stream: TextIO | None) -> TextIO:
    return sys.stdout if stream is None else stream


def color_enabled(
    *,
    stream: TextIO | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Return whether decorative ANSI color is safe for ``stream``."""
    env = os.environ if environ is None else environ
    target = _output_stream(stream)
    return (
        "NO_COLOR" not in env
        and env.get("CLICOLOR") != "0"
        and env.get("TERM", "").casefold() != "dumb"
        and _stream_is_tty(target)
    )


def _paint(value: str, color: RGB | None, enabled: bool) -> str:
    if not enabled or color is None or not value:
        return value
    return f"\x1b[38;2;{color[0]};{color[1]};{color[2]}m{value}\x1b[0m"


def _segments_width(segments: Sequence[Segment]) -> int:
    return sum(len(value) for value, _color in segments)


def _clip(value: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(value) <= width:
        return value
    if width == 1:
        return "…"
    return value[: width - 1] + "…"


def _plain_lines(value: str, *, width: int) -> list[str]:
    return textwrap.wrap(
        value,
        width=max(width, 1),
        break_long_words=True,
        break_on_hyphens=False,
    ) or [""]


def _keyed_segments(text: str, keys: str) -> list[Segment]:
    """Colour ``text`` cell by cell from ``keys``, merging equal neighbours.

    A blank cell in ``text`` is never painted, so an all-space run collapses
    into one uncoloured segment instead of a CSI pair per column.
    """
    padded = keys.ljust(len(text))
    segments: list[Segment] = []
    for char, key in zip(text, padded, strict=False):
        color = None if char == " " else KEY_COLORS.get(key)
        if segments and segments[-1][1] == color:
            segments[-1] = (segments[-1][0] + char, color)
        else:
            segments.append((char, color))
    return segments


def _box(
    lines: Sequence[Sequence[Segment]],
    *,
    width: int,
    color: bool,
    align: str = "left",
) -> str:
    """Draw a strict-width panel with plain rails on all four sides."""
    width = max(width, 1)
    if width < MIN_BOX_WIDTH:
        return "\n".join(
            _paint(_clip("".join(value for value, _color in line), width), None, color)
            for line in lines
        )

    inner = width - 2
    content_width = max(inner - 2, 0)
    rendered = [_paint("╭" + "─" * inner + "╮", RAIL, color)]
    for original in lines:
        segments = list(original)
        current = _segments_width(segments)
        if current > content_width:
            plain = "".join(value for value, _segment_color in segments)
            segments = [(_clip(plain, content_width), None)]
            current = _segments_width(segments)
        remaining = max(content_width - current, 0)
        left = remaining // 2 if align == "center" else 0
        right = remaining - left
        rail = "│"
        rendered.append(
            _paint(rail, RAIL, color)
            + " "
            + " " * left
            + "".join(_paint(value, segment_color, color) for value, segment_color in segments)
            + " " * right
            + " "
            + _paint(rail, RAIL, color)
        )
    rendered.append(_paint("╰" + "─" * inner + "╯", RAIL, color))
    return "\n".join(rendered)


def _full_lines(*, version: str) -> list[str]:
    """Bloom on the left, wordmark and version centred against it.

    The tagline is its own full-width line under the block, so it is free to
    wrap and to centre on the panel rather than on the wordmark column.
    """
    mark_width = max(map(len, BLOOM))
    right: dict[int, str] = {_WORDMARK_TOP + row: piece for row, piece in enumerate(WORDMARK)}
    right[_WORDMARK_TOP + len(WORDMARK) + 1] = f"PhotoCTL  v{version}"
    rows: list[str] = []
    for index, left in enumerate(BLOOM):
        text = right.get(index, "")
        gap = "  " if text else ""
        rows.append(f"{left:<{mark_width}}{gap}{text}")
    block = max(len(row) for row in rows)
    rows = [f"{row:<{block}}" for row in rows]
    rows.append(TAGLINE)
    return rows


def _compact_lines(*, version: str) -> list[str]:
    return [
        f"{COMPACT_BLOOM[0]}  PhotoCTL  v{version}",
        COMPACT_BLOOM[1],
    ]


def _text_identity(version: str, *, width: int, color: bool) -> str:
    title = f"PhotoCTL v{version}"
    line = _clip(title, width)
    if not color:
        return line
    if line.startswith("PhotoCTL"):
        suffix = line[len("PhotoCTL") :]
        return _paint("Photo", ORANGE, True) + _paint("CTL", BLUE, True) + _paint(suffix, MUTED, True)
    return _paint(line, ORANGE, True)


def _title_or_word_segments(text: str) -> list[Segment]:
    if not text:
        return []
    stripped = text.lstrip()
    pad = text[: len(text) - len(stripped)]
    segments: list[Segment] = [(pad, None)] if pad else []
    if "█" in stripped:
        segments.append((stripped, ORANGE))
        return segments
    if stripped.startswith("PhotoCTL"):
        rest = stripped[len("PhotoCTL") :]
        segments.extend([("Photo", ORANGE), ("CTL", BLUE), (rest, MUTED)])
        return segments
    segments.append((stripped, MUTED))
    return segments


def _right_segments(text: str) -> list[Segment]:
    """Colour whatever sits to the right of the mark.

    A wordmark row is swept one petal hue per letter; anything else is a title
    or a caption and falls through to the text rules.
    """
    if not text:
        return []
    stripped = text.lstrip()
    pad = text[: len(text) - len(stripped)]
    for row, piece in enumerate(WORDMARK):
        if piece and stripped.startswith(piece):
            segments: list[Segment] = [(pad, None)] if pad else []
            segments.extend(_keyed_segments(piece, WORDMARK_KEYS[row]))
            tail = stripped[len(piece) :]
            if tail:
                segments.append((tail, None))
            return segments
    return _title_or_word_segments(text)


def _identity_segments(lines: Sequence[str]) -> list[list[Segment]]:
    mark_width = max(map(len, BLOOM))
    compact_width = max(map(len, COMPACT_BLOOM))
    rendered: list[list[Segment]] = []
    for index, line in enumerate(lines):
        if index < len(BLOOM) and line.startswith(BLOOM[index]):
            rendered.append(
                [
                    *_keyed_segments(line[:mark_width], BLOOM_KEYS[index]),
                    *_right_segments(line[mark_width:]),
                ]
            )
            continue
        if index < len(COMPACT_BLOOM) and line.startswith(COMPACT_BLOOM[index]):
            rendered.append(
                [
                    *_keyed_segments(line[:compact_width], COMPACT_BLOOM_KEYS[index]),
                    *_right_segments(line[compact_width:]),
                ]
            )
            continue
        rendered.append(_title_or_word_segments(line) or [(line, MUTED)])
    return rendered


def _command_lines(commands: Sequence[CommandPair], *, width: int, paired: bool) -> list[list[Segment]]:
    if not commands:
        return []
    width = max(width, 1)
    name_span = max(len(name) for name, _summary in commands)
    if paired and width >= name_span * 2 + 28:
        midpoint = (len(commands) + 1) // 2
        left, right = commands[:midpoint], commands[midpoint:]
        cell = max((width - 3) // 2, 1)
        name_width = min(name_span, 22)
        rows: list[list[Segment]] = []
        for index in range(max(len(left), len(right))):
            segments: list[Segment] = []
            for column, extra in ((left, False), (right, True)):
                if extra:
                    segments.append(("   ", None))
                if index < len(column):
                    name, summary = column[index]
                    desc = _clip(summary, max(cell - name_width - 1, 1))
                    plain = f"{name:<{name_width}} {desc}"
                    pad = " " * max(cell - len(plain), 0) if extra is False else ""
                    segments.extend(
                        [
                            (f"{name:<{name_width}}", YELLOW),
                            (" " + desc + pad, None),
                        ]
                    )
                elif extra is False:
                    segments.append((" " * cell, None))
            rows.append(segments)
        return rows

    name_width = min(max(len(name) for name, _summary in commands), width)
    rendered: list[list[Segment]] = []
    for name, summary in commands:
        if width >= name_width + 6:
            summary_width = width - name_width - 2
            wrapped = _plain_lines(summary, width=summary_width)
            rendered.append(
                [(f"{_clip(name, name_width):<{name_width}}", YELLOW), ("  " + wrapped[0], None)]
            )
            rendered.extend([(" " * (name_width + 2) + line, None)] for line in wrapped[1:])
        else:
            rendered.append([(_clip(name, width), YELLOW)])
            rendered.extend(
                [("  " + line, None)] for line in _plain_lines(summary, width=max(width - 2, 1))
            )
    return rendered


def _sanitize_version(version: str) -> str:
    cleaned = "".join(ch for ch in version if ch.isprintable() and ch not in "\x1b\x07")
    return cleaned.strip() or "0.0.0"


def render_splash(*, color: bool, width: int, version: str) -> str:
    """Render the launch / help identity and command pairs."""
    terminal_width = max(int(width), 1)
    panel_width = min(terminal_width, MAX_PANEL_WIDTH)
    safe_version = _sanitize_version(version)
    if terminal_width < COMPACT_SPLASH_MIN_WIDTH:
        return _text_identity(safe_version, width=terminal_width, color=color)

    if panel_width < FULL_SPLASH_MIN_WIDTH:
        identity = _compact_lines(version=safe_version)
    else:
        identity = _full_lines(version=safe_version)
    wrapped: list[str] = []
    wrap_width = max(panel_width - 4, 1)
    for line in identity:
        if line == TAGLINE:
            wrapped.extend(_plain_lines(TAGLINE, width=wrap_width))
        else:
            wrapped.append(line)
    identity = wrapped

    hero = _box(
        _identity_segments(identity),
        width=panel_width,
        color=color,
        align="center" if panel_width >= FULL_SPLASH_MIN_WIDTH else "left",
    )

    content_width = max(panel_width - 4, 1)
    command_body: list[list[Segment]] = [[("Commands", ORANGE)]]
    command_body.extend(_command_lines(COMMANDS, width=content_width, paired=False))
    command_body.extend(
        [(line, MUTED)]
        for line in _plain_lines("photoctl help COMMAND shows every flag for one command.", width=content_width)
    )
    commands = _box(command_body, width=panel_width, color=color)

    parts = [hero]
    if panel_width < FULL_SPLASH_MIN_WIDTH:
        parts.append(_paint(TAGLINE, MUTED, color) if color else TAGLINE)
    parts.append(commands)
    return "\n".join(parts)


def render_splash_json(*, width: int, version: str) -> str:
    """Return ``{"rendered": "..."}`` with no CSI, for ``photoctl splash --json``."""
    rendered = render_splash(color=False, width=width, version=version)
    if "\x1b" in rendered or _CSI_OR_OSC.search(rendered):
        rendered = _ANSI.sub("", rendered)
    return json.dumps({"rendered": rendered}, ensure_ascii=False)


def splash_width(width: int | None = None) -> int:
    """Resolve a terminal width, defaulting to the current TTY size."""
    if width is not None:
        return max(int(width), 1)
    return max(shutil.get_terminal_size((80, 24)).columns, 1)
