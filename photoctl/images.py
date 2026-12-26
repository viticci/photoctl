"""Optional terminal photo rendering for PhotoCTL.

This is original PhotoCTL code. It reimplements the MusicCTL / PocketCTL /
RemCTL human-TTY image UX (Kitty, iTerm2 OSC 1337, truecolor half-block)
without importing those packages. There is no sixel path.

Preview failures are decorative: :func:`render_artwork_or_none` and
:func:`maybe_render_preview` turn decoder or protocol errors into warnings
instead of failing an otherwise successful Photos read.

``--json`` / ``json_output=True`` never downloads, decodes, or emits image
sequences. Call :func:`maybe_render_preview` from command leaves so the JSON
path cannot reach a renderer.
"""

from __future__ import annotations

import base64
import io
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import warnings
from collections.abc import Callable, Mapping
from enum import StrEnum
from pathlib import Path

IMAGE_MODES = ("kitty", "iterm2", "halfblock", "none")
IMAGE_MAX_BYTES = 5 * 1024 * 1024
IMAGE_MAX_PIXELS = 40_000_000
IMAGE_MAX_DIMENSION = 8_192
IMAGE_MIN_WIDTH = 1
IMAGE_MAX_WIDTH = 80
IMAGE_MAX_HEIGHT_CELLS = 80
IMAGE_DEFAULT_WIDTH = 32
_KITTY_CHUNK = 4096
_SIPS_TIMEOUT = 30

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off", "none"})


class ImageError(RuntimeError):
    """An expected preview decode or rendering failure."""


class ImageMode(StrEnum):
    """Terminal image protocols supported by PhotoCTL."""

    KITTY = "kitty"
    ITERM2 = "iterm2"
    HALFBLOCK = "halfblock"
    NONE = "none"


class _BMPError(ValueError):
    """Unreadable BMP produced by the sips fallback."""


def _environ(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if environ is None else environ


def _flag(value: str | None) -> bool | None:
    if value is None:
        return None
    folded = value.strip().casefold()
    if not folded:
        return None
    if folded in _TRUTHY:
        return True
    if folded in _FALSY:
        return False
    return None


def _stdout_is_tty() -> bool:
    try:
        return bool(sys.stdout.isatty())
    except (AttributeError, OSError):
        return False


def supports_kitty_graphics(*, environ: Mapping[str, str] | None = None) -> bool:
    """Return whether the environment identifies a Kitty-protocol terminal."""
    env = _environ(environ)
    term_program = env.get("TERM_PROGRAM", "").casefold()
    return (
        term_program in {"ghostty", "kitty", "wezterm"}
        or bool(env.get("KITTY_WINDOW_ID"))
        or bool(env.get("KONSOLE_VERSION"))
    )


def supports_iterm2_images(*, environ: Mapping[str, str] | None = None) -> bool:
    """Return whether the environment identifies an OSC 1337 terminal."""
    env = _environ(environ)
    if env.get("TERM_PROGRAM", "").casefold() == "iterm.app":
        return True
    return env.get("LC_TERMINAL", "").casefold() in {"iterm2", "blink"}


def supports_truecolor(*, environ: Mapping[str, str] | None = None) -> bool:
    """Return whether the environment explicitly advertises 24-bit color."""
    env = _environ(environ)
    colorterm = env.get("COLORTERM", "").casefold()
    if colorterm in {"truecolor", "24bit"}:
        return True
    term = env.get("TERM", "").casefold()
    return any(marker in term for marker in ("truecolor", "24bit", "direct"))


def detect_image_mode(*, environ: Mapping[str, str] | None = None) -> str:
    """Select the best renderer: env override, then Kitty, iTerm2, half-block, none.

    ``PHOTOCTL_IMAGE_MODE`` must be one of kitty, iterm2, halfblock, or none.
    There is no sixel mode. ``NO_COLOR`` suppresses the half-block fallback
    unless the mode was requested explicitly.
    """
    env = _environ(environ)
    override = env.get("PHOTOCTL_IMAGE_MODE", "").strip().casefold()
    if override in IMAGE_MODES:
        return override
    if supports_kitty_graphics(environ=env):
        return ImageMode.KITTY
    if supports_iterm2_images(environ=env):
        return ImageMode.ITERM2
    if supports_truecolor(environ=env):
        if "NO_COLOR" in env:
            return ImageMode.NONE
        return ImageMode.HALFBLOCK
    return ImageMode.NONE


def should_render_images(
    *,
    json_output: bool = False,
    images: bool = False,
    output_is_tty: bool | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Return whether decorative image sequences are safe for this output.

    Gates: not ``--json``, ``TERM`` is not dumb, stdout is a TTY, and
    ``--images`` was given. ``PHOTOCTL_IMAGES_FORCE`` (tests) skips the TTY
    and dumb-terminal checks but never overrides JSON.
    """
    if json_output:
        return False
    env = _environ(environ)
    forced = _flag(env.get("PHOTOCTL_IMAGES_FORCE")) is True
    if forced:
        return True
    if env.get("TERM", "").casefold() == "dumb":
        return False
    if not images:
        return False
    if output_is_tty is not None:
        return bool(output_is_tty)
    return _stdout_is_tty()


def resolve_image_width(
    width: int | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Return a cell width in 1–80, from the argument or ``PHOTOCTL_IMAGE_WIDTH``."""
    if width is not None:
        return _validated_width(width)
    env = _environ(environ)
    raw = env.get("PHOTOCTL_IMAGE_WIDTH", "").strip()
    if raw:
        try:
            return _validated_width(int(raw))
        except (TypeError, ValueError) as exc:
            raise ImageError("PHOTOCTL_IMAGE_WIDTH must be an integer 1–80.") from exc
    return IMAGE_DEFAULT_WIDTH


def _validated_width(width: object) -> int:
    if isinstance(width, bool) or not isinstance(width, int):
        raise ImageError("Preview width must be an integer.")
    if not IMAGE_MIN_WIDTH <= width <= IMAGE_MAX_WIDTH:
        raise ImageError(
            f"Preview width must be between {IMAGE_MIN_WIDTH} and {IMAGE_MAX_WIDTH}."
        )
    return width


def _reject_oversize(image_bytes: bytes) -> None:
    if not image_bytes:
        raise ImageError("Preview response was empty.")
    if len(image_bytes) > IMAGE_MAX_BYTES:
        raise ImageError(f"Preview exceeds the {IMAGE_MAX_BYTES // (1024 * 1024)} MiB limit.")


def _reject_dimensions(width: int, height: int) -> None:
    if width < 1 or height < 1:
        raise ImageError("Preview has invalid dimensions.")
    if width > IMAGE_MAX_DIMENSION or height > IMAGE_MAX_DIMENSION:
        raise ImageError(
            f"Preview dimensions {width}x{height} exceed the "
            f"{IMAGE_MAX_DIMENSION}-pixel limit."
        )
    if width * height > IMAGE_MAX_PIXELS:
        raise ImageError(
            f"Preview dimensions {width}x{height} exceed the "
            f"{IMAGE_MAX_PIXELS:,}-pixel limit."
        )


def _suffix_for(image_bytes: bytes) -> str:
    if image_bytes.startswith(_PNG_MAGIC):
        return ".png"
    if image_bytes.startswith(_JPEG_MAGIC):
        return ".jpg"
    return ".img"


def _sips(*args: str) -> bool:
    if not shutil.which("sips"):
        return False
    try:
        result = subprocess.run(
            ["sips", *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_SIPS_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _sips_probe(path: Path) -> tuple[int, int]:
    if not shutil.which("sips"):
        raise ImageError("Preview could not be decoded: Pillow and sips are unavailable.")
    try:
        result = subprocess.run(
            ["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_SIPS_TIMEOUT,
            check=False,
            text=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ImageError(f"Preview could not be decoded: {exc}") from exc
    if result.returncode != 0:
        raise ImageError("Preview could not be decoded: sips rejected the file.")
    width_match = re.search(r"pixelWidth:\s*(\d+)", result.stdout)
    height_match = re.search(r"pixelHeight:\s*(\d+)", result.stdout)
    if not width_match or not height_match:
        raise ImageError("Preview could not be decoded: sips reported no dimensions.")
    return int(width_match.group(1)), int(height_match.group(1))


def _load_bmp(path: Path) -> tuple[int, int, list[list[tuple[int, int, int]]]]:
    """Read 24-bit BI_RGB and 32-bit BI_RGB / BI_BITFIELDS BMP files."""
    data = path.read_bytes()
    if len(data) < 54 or data[:2] != b"BM":
        raise _BMPError("not a BMP file")
    data_off = struct.unpack_from("<I", data, 10)[0]
    dib_size = struct.unpack_from("<I", data, 14)[0]
    if dib_size < 40:
        raise _BMPError(f"unsupported DIB header size {dib_size}")
    width, raw_height, planes, bpp, compression = struct.unpack_from("<iiHHI", data, 18)
    if planes != 1:
        raise _BMPError("bad plane count")
    top_down = raw_height < 0
    height = -raw_height if top_down else raw_height
    if width <= 0 or height <= 0:
        raise _BMPError("bad dimensions")
    if bpp == 24 and compression == 0:
        pixel_size = 3
    elif bpp == 32 and compression in {0, 3}:
        if compression == 3 and dib_size >= 52:
            red_mask, green_mask, blue_mask = struct.unpack_from("<III", data, 14 + 40)
            if (red_mask, green_mask, blue_mask) != (0x00FF0000, 0x0000FF00, 0x000000FF):
                raise _BMPError("non-standard 32-bit masks")
        pixel_size = 4
    else:
        raise _BMPError(f"unsupported bpp={bpp} compression={compression}")
    stride = ((width * pixel_size + 3) // 4) * 4
    if len(data) < data_off + stride * height:
        raise _BMPError("truncated pixel data")
    rows: list[list[tuple[int, int, int]]] = []
    for y in range(height):
        source_y = y if top_down else (height - 1 - y)
        base = data_off + source_y * stride
        row: list[tuple[int, int, int]] = []
        if pixel_size == 3:
            for x in range(width):
                blue, green, red = data[base + x * 3 : base + x * 3 + 3]
                row.append((red, green, blue))
        else:
            for x in range(width):
                blue, green, red, alpha = data[base + x * 4 : base + x * 4 + 4]
                row.append((red * alpha // 255, green * alpha // 255, blue * alpha // 255))
        rows.append(row)
    return width, height, rows


def _pillow_image(image_bytes: bytes):  # type: ignore[no-untyped-def]
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(image_bytes)) as source:
                _reject_dimensions(*source.size)
                source.load()
                return ImageOps.exif_transpose(source).copy()
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        ValueError,
    ) as exc:
        raise ImageError(f"Preview could not be decoded: {exc}") from exc


def _pixel_data(image) -> list[tuple[int, ...]]:  # type: ignore[no-untyped-def]
    flattened = getattr(image, "get_flattened_data", None)
    if callable(flattened):
        return list(flattened())
    return list(image.getdata())


def _png_bytes_via_pillow(image_bytes: bytes) -> bytes:
    image = _pillow_image(image_bytes)
    output = io.BytesIO()
    try:
        image.save(output, format="PNG")
    except (OSError, ValueError) as exc:
        raise ImageError(f"Preview could not be encoded: {exc}") from exc
    return output.getvalue()


def _png_bytes_via_sips(image_bytes: bytes) -> bytes:
    with tempfile.TemporaryDirectory(prefix="photoctl-img-") as tmp:
        source = Path(tmp) / f"in{_suffix_for(image_bytes)}"
        png_path = Path(tmp) / "out.png"
        source.write_bytes(image_bytes)
        _reject_dimensions(*_sips_probe(source))
        if not _sips("-s", "format", "png", str(source), "--out", str(png_path)):
            raise ImageError("Preview could not be encoded: sips PNG conversion failed.")
        if not png_path.is_file():
            raise ImageError("Preview could not be encoded: sips produced no PNG.")
        encoded = png_path.read_bytes()
    if not encoded.startswith(_PNG_MAGIC):
        raise ImageError("Preview could not be encoded: sips produced a non-PNG file.")
    return encoded


def _png_bytes(image_bytes: bytes) -> bytes:
    _reject_oversize(image_bytes)
    try:
        return _png_bytes_via_pillow(image_bytes)
    except ImportError:
        return _png_bytes_via_sips(image_bytes)
    except ImageError:
        if shutil.which("sips"):
            try:
                return _png_bytes_via_sips(image_bytes)
            except ImageError:
                pass
        raise


def render_kitty(image_bytes: bytes, *, width: int = IMAGE_DEFAULT_WIDTH) -> str:
    """Render a PNG with Kitty's chunked graphics protocol.

    First chunk: ``a=T,f=100,t=d,c={width},q=2,m={more}``. ``q=2`` is required
    so Ghostty / Kitty / WezTerm do not write a protocol reply into the TTY.
    """
    width = _validated_width(width)
    payload = base64.b64encode(_png_bytes(image_bytes)).decode("ascii")
    chunks = [payload[index : index + _KITTY_CHUNK] for index in range(0, len(payload), _KITTY_CHUNK)]
    parts: list[str] = []
    for index, chunk in enumerate(chunks):
        more = int(index < len(chunks) - 1)
        if index == 0:
            parts.append(f"\x1b_Ga=T,f=100,t=d,c={width},q=2,m={more};{chunk}\x1b\\")
        else:
            parts.append(f"\x1b_Gm={more};{chunk}\x1b\\")
    return "".join(parts)


def render_iterm2(image_bytes: bytes, *, width: int = IMAGE_DEFAULT_WIDTH) -> str:
    """Render a PNG with iTerm2's OSC 1337 inline-image protocol."""
    width = _validated_width(width)
    png = _png_bytes(image_bytes)
    payload = base64.b64encode(png).decode("ascii")
    return (
        f"\x1b]1337;File=inline=1;size={len(png)};width={width};preserveAspectRatio=1:{payload}\a"
    )


def _rgb_via_pillow(image_bytes: bytes, width: int) -> tuple[int, int, list[list[tuple[int, int, int]]]]:
    from PIL import Image

    image = _pillow_image(image_bytes)
    if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
        image = Image.alpha_composite(background, rgba).convert("RGB")
    else:
        image = image.convert("RGB")
    source_width, source_height = image.size
    height_cells = max(1, round(width * source_height / source_width / 2))
    height_cells = min(height_cells, IMAGE_MAX_HEIGHT_CELLS)
    try:
        image = image.resize((width, height_cells * 2), Image.Resampling.LANCZOS)
    except (OSError, ValueError) as exc:
        raise ImageError(f"Preview could not be resized: {exc}") from exc
    data = _pixel_data(image)
    rows = [data[y * width : (y + 1) * width] for y in range(image.height)]
    return width, image.height, rows


def _rgb_via_sips(image_bytes: bytes, width: int) -> tuple[int, int, list[list[tuple[int, int, int]]]]:
    with tempfile.TemporaryDirectory(prefix="photoctl-img-") as tmp:
        source = Path(tmp) / f"in{_suffix_for(image_bytes)}"
        bmp_path = Path(tmp) / "out.bmp"
        source.write_bytes(image_bytes)
        source_width, source_height = _sips_probe(source)
        _reject_dimensions(source_width, source_height)
        height_px = max(1, round(width * source_height / source_width))
        height_px = min(height_px, IMAGE_MAX_HEIGHT_CELLS * 2)
        if height_px % 2:
            height_px += 1
        if not _sips(
            "-z",
            str(height_px),
            str(width),
            "-s",
            "format",
            "bmp",
            str(source),
            "--out",
            str(bmp_path),
        ):
            raise ImageError("Preview could not be decoded: sips BMP conversion failed.")
        if not bmp_path.is_file():
            raise ImageError("Preview could not be decoded: sips produced no BMP.")
        try:
            return _load_bmp(bmp_path)
        except (_BMPError, OSError, ValueError) as exc:
            raise ImageError(f"Preview could not be decoded: {exc}") from exc


def _rgb_rows(image_bytes: bytes, width: int) -> tuple[int, int, list[list[tuple[int, int, int]]]]:
    _reject_oversize(image_bytes)
    try:
        return _rgb_via_pillow(image_bytes, width)
    except ImportError:
        return _rgb_via_sips(image_bytes, width)
    except ImageError:
        if shutil.which("sips"):
            try:
                return _rgb_via_sips(image_bytes, width)
            except ImageError:
                pass
        raise


def render_halfblock(
    image_bytes: bytes,
    *,
    width: int = IMAGE_DEFAULT_WIDTH,
    dither: bool = False,
) -> str:
    """Render two vertical pixels per cell with ANSI truecolor and ``▀``.

    Pillow is preferred. When Pillow is missing or cannot decode the bytes,
    macOS ``sips`` converts the preview to BMP and a small stdlib parser
    supplies the pixels.
    """
    width = _validated_width(width)
    if dither:
        try:
            from PIL import Image

            image = _pillow_image(image_bytes)
            image = image.convert("RGB")
            source_width, source_height = image.size
            height_cells = max(1, round(width * source_height / source_width / 2))
            height_cells = min(height_cells, IMAGE_MAX_HEIGHT_CELLS)
            image = image.resize((width, height_cells * 2), Image.Resampling.LANCZOS)
            image = image.quantize(colors=256, dither=Image.Dither.FLOYDSTEINBERG).convert("RGB")
            data = _pixel_data(image)
            rows = [data[y * width : (y + 1) * width] for y in range(image.height)]
            pixel_width, pixel_height = width, image.height
        except ImportError as exc:
            raise ImageError("Half-block dithering requires Pillow.") from exc
    else:
        pixel_width, pixel_height, rows = _rgb_rows(image_bytes, width)

    lines: list[str] = []
    for y in range(0, pixel_height, 2):
        top = rows[y]
        bottom = rows[y + 1] if y + 1 < pixel_height else [(0, 0, 0)] * pixel_width
        cells: list[str] = []
        for x in range(pixel_width):
            tr, tg, tb = top[x][:3]
            br, bg, bb = bottom[x][:3]
            cells.append(f"\x1b[38;2;{tr};{tg};{tb}m\x1b[48;2;{br};{bg};{bb}m▀")
        cells.append("\x1b[0m")
        lines.append("".join(cells))
    return "\n".join(lines)


def _coerce_mode(
    mode: ImageMode | str | None,
    *,
    environ: Mapping[str, str] | None,
) -> ImageMode:
    if mode is None:
        return ImageMode(detect_image_mode(environ=environ))
    try:
        return ImageMode(mode)
    except ValueError as exc:
        choices = ", ".join(IMAGE_MODES)
        raise ImageError(f"Unknown image mode {mode!r}; expected one of: {choices}.") from exc


def render_artwork(
    image_bytes: bytes,
    *,
    width: int = IMAGE_DEFAULT_WIDTH,
    mode: ImageMode | str | None = None,
    dither: bool = False,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Render preview bytes with an explicit mode or the best detected protocol.

    No compatible terminal returns an empty string. Invalid modes and unsafe
    images raise :class:`ImageError`.
    """
    selected = _coerce_mode(mode, environ=environ)
    if selected is ImageMode.NONE:
        return ""
    if selected is ImageMode.KITTY:
        return render_kitty(image_bytes, width=width)
    if selected is ImageMode.ITERM2:
        return render_iterm2(image_bytes, width=width)
    return render_halfblock(image_bytes, width=width, dither=dither)


def render_preview(
    jpeg_bytes: bytes,
    width: int | None = None,
    *,
    mode: ImageMode | str | None = None,
    dither: bool = False,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Render JPEG (or other image) preview bytes for a human TTY."""
    return render_artwork(
        jpeg_bytes,
        width=resolve_image_width(width, environ=environ),
        mode=mode,
        dither=dither,
        environ=environ,
    )


def render_artwork_or_none(
    image_bytes: bytes,
    *,
    width: int | None = None,
    mode: ImageMode | str | None = None,
    dither: bool = False,
    environ: Mapping[str, str] | None = None,
    on_error: Callable[[str], None] | None = None,
) -> str | None:
    """Render decorative preview bytes without allowing failures to abort a command."""
    try:
        output = render_preview(
            image_bytes,
            width,
            mode=mode,
            dither=dither,
            environ=environ,
        )
    except ImageError as exc:
        if on_error is not None:
            on_error(str(exc))
        return None
    return output or None


def maybe_render_preview(
    jpeg_bytes: bytes,
    *,
    json_output: bool,
    images: bool = False,
    width: int | None = None,
    mode: ImageMode | str | None = None,
    dither: bool = False,
    environ: Mapping[str, str] | None = None,
    output_is_tty: bool | None = None,
    on_error: Callable[[str], None] | None = None,
) -> str | None:
    """Render a preview only when image sequences are allowed.

    The JSON path returns ``None`` before any decode or protocol work.
    """
    if not should_render_images(
        json_output=json_output,
        images=images,
        output_is_tty=output_is_tty,
        environ=environ,
    ):
        return None
    return render_artwork_or_none(
        jpeg_bytes,
        width=width,
        mode=mode,
        dither=dither,
        environ=environ,
        on_error=on_error,
    )
