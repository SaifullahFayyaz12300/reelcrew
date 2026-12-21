"""Storyboard contact-sheet export (standard library only).

Samples frames evenly across a scene, shrinks each one to a thumbnail,
and tiles them into a single PNG grid with a timestamp label under every
thumbnail.  A contact sheet lets a human (or a reviewing agent) judge a
whole scene at a glance -- pacing, blank gaps, text timing -- without
rendering or scrubbing a video first.

Sampling uses segment midpoints: the duration is split into ``frames``
equal segments and one frame is taken from the middle of each, so the
first sample is never the (often empty) opening instant and the last is
never the exact end, where every element has already left.

The PNG writer is a small original encoder built on ``zlib``/``struct``;
no image library and no ffmpeg are needed for a storyboard.
"""

from __future__ import annotations

import binascii
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

from .font import GLYPH_H, GLYPH_W, TRACKING, glyph, text_width
from .render import render_frame
from .scene import Scene

__all__ = ["StoryboardError", "StoryboardResult", "sample_times",
           "sheet_layout", "encode_png", "storyboard_png", "storyboard"]

# Layout constants (pixels).  A dark sheet with a darker label bar under
# each thumbnail keeps labels readable over any scene colours.
GAP = 8
LABEL_H = 22
_SHEET_BG = (24, 26, 32)
_LABEL_BG = (10, 11, 14)
_LABEL_INK = (235, 238, 245)

MAX_FRAMES = 120
MAX_COLUMNS = 12
MIN_THUMB_WIDTH = 48
MAX_THUMB_WIDTH = 1920
# Guard against accidental multi-hundred-megapixel sheets.
_MAX_SHEET_PIXELS = 64_000_000


class StoryboardError(ValueError):
    """Raised when storyboard options are invalid or writing fails."""


@dataclass
class StoryboardResult:
    output: Path
    width: int            # sheet width in pixels
    height: int           # sheet height in pixels
    frames: int
    columns: int
    rows: int
    thumb_width: int      # effective width (never upscales the scene)
    thumb_height: int
    times: tuple[float, ...]  # sampled instants, seconds


def _check_int(name: str, value, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise StoryboardError(f"{name} must be a whole number, got {value!r}")
    if not lo <= value <= hi:
        raise StoryboardError(f"{name} must be {lo}..{hi}, got {value}")
    return value


def _validate(scene: Scene, frames, columns, thumb_width):
    frames = _check_int("frames", frames, 1, MAX_FRAMES)
    columns = _check_int("columns", columns, 1, MAX_COLUMNS)
    if columns > frames:
        raise StoryboardError(
            f"columns ({columns}) cannot be more than frames ({frames})")
    thumb_width = _check_int("thumb-width", thumb_width,
                             MIN_THUMB_WIDTH, MAX_THUMB_WIDTH)
    if scene.width <= 0 or scene.height <= 0:
        raise StoryboardError(
            f"scene size must be positive, got {scene.width}x{scene.height}")
    if not scene.duration > 0:
        raise StoryboardError(
            f"scene duration must be > 0, got {scene.duration}")
    return frames, columns, thumb_width


def sample_times(duration: float, frames: int) -> list[float]:
    """Midpoint of each of ``frames`` equal segments of ``duration``.

    >>> sample_times(3.0, 6)
    [0.25, 0.75, 1.25, 1.75, 2.25, 2.75]
    """
    frames = _check_int("frames", frames, 1, MAX_FRAMES)
    if not duration > 0:
        raise StoryboardError(f"duration must be > 0, got {duration}")
    return [(i + 0.5) * duration / frames for i in range(frames)]


def sheet_layout(scene: Scene, frames: int = 6, columns: int = 3,
                 thumb_width: int = 320) -> tuple[int, int, int, int, int]:
    """Grid math: (sheet_w, sheet_h, thumb_w, thumb_h, rows).

    Thumbnails keep the scene's aspect ratio and are never upscaled past
    the scene's own width, so a small scene yields a smaller sheet rather
    than a blurry one.
    """
    frames, columns, thumb_width = _validate(scene, frames, columns,
                                              thumb_width)
    thumb_w = min(thumb_width, scene.width)
    thumb_h = max(1, round(scene.height * thumb_w / scene.width))
    rows = -(-frames // columns)  # ceil
    sheet_w = GAP * 2 + columns * thumb_w + (columns - 1) * GAP
    sheet_h = GAP * 2 + rows * (thumb_h + LABEL_H) + (rows - 1) * GAP
    if sheet_w * sheet_h > _MAX_SHEET_PIXELS:
        raise StoryboardError(
            f"storyboard sheet would be {sheet_w}x{sheet_h}, which is too "
            f"large; use fewer frames, fewer columns or a smaller "
            f"thumb-width")
    return sheet_w, sheet_h, thumb_w, thumb_h, rows


def encode_png(width: int, height: int, rgb: bytes) -> bytes:
    """Encode RGB24 pixels as a PNG (8-bit truecolour, no interlace)."""
    if width <= 0 or height <= 0:
        raise StoryboardError(
            f"PNG size must be positive, got {width}x{height}")
    expected = width * height * 3
    if len(rgb) != expected:
        raise StoryboardError(
            f"PNG pixel data is {len(rgb)} bytes, expected {expected} "
            f"for {width}x{height} RGB")
    stride = width * 3
    raw = b"".join(b"\x00" + rgb[y * stride:(y + 1) * stride]
                   for y in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", binascii.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


def _downscale(frame: bytes, scene: Scene, thumb_w: int,
               thumb_h: int) -> list[bytes]:
    """Nearest-neighbour shrink of one RGB24 frame, row by row."""
    x_offsets = [(x * scene.width // thumb_w) * 3 for x in range(thumb_w)]
    rows = []
    for y in range(thumb_h):
        src = (y * scene.height // thumb_h) * scene.width * 3
        row = bytearray(thumb_w * 3)
        for dx, off in enumerate(x_offsets):
            row[dx * 3:dx * 3 + 3] = frame[src + off:src + off + 3]
        rows.append(bytes(row))
    return rows


def _label(index: int, t: float, thumb_w: int) -> tuple[str, int]:
    """Timestamp text and font scale that fit the label bar."""
    if t < 10:
        text = f"{index + 1}  {t:.2f}S"
    elif t < 100:
        text = f"{index + 1}  {t:.1f}S"
    else:
        text = f"{index + 1}  {t:.0f}S"
    for scale in (2, 1):
        if text_width(text, scale) <= thumb_w - 8:
            return text, scale
    short = f"{t:.1f}S"
    return short, 1


def _draw_label(sheet: bytearray, sheet_w: int, sheet_h: int,
                cell_x: int, label_y: int, thumb_w: int,
                index: int, t: float) -> None:
    text, scale = _label(index, t, thumb_w)
    x = cell_x + max(0, (thumb_w - text_width(text, scale)) // 2)
    y = label_y + max(0, (LABEL_H - GLYPH_H * scale) // 2)
    cursor = x
    for char in text:
        for gy, row in enumerate(glyph(char)):
            for gx, pixel in enumerate(row):
                if pixel != "#":
                    continue
                for sy in range(scale):
                    yy = y + gy * scale + sy
                    if not 0 <= yy < sheet_h:
                        continue
                    for sx in range(scale):
                        xx = cursor + gx * scale + sx
                        if cell_x <= xx < cell_x + thumb_w:
                            idx = (yy * sheet_w + xx) * 3
                            sheet[idx:idx + 3] = bytes(_LABEL_INK)
        cursor += (GLYPH_W + TRACKING) * scale


def storyboard_png(scene: Scene, frames: int = 6, columns: int = 3,
                   thumb_width: int = 320) -> tuple[bytes, tuple[float, ...]]:
    """Render the contact sheet in memory: (PNG bytes, sampled times)."""
    sheet_w, sheet_h, thumb_w, thumb_h, _rows = sheet_layout(
        scene, frames, columns, thumb_width)
    times = sample_times(scene.duration, frames)
    sheet = bytearray(bytes(_SHEET_BG) * (sheet_w * sheet_h))
    label_bar = bytes(_LABEL_BG) * thumb_w
    for i, t in enumerate(times):
        col, row = i % columns, i // columns
        cell_x = GAP + col * (thumb_w + GAP)
        cell_y = GAP + row * (thumb_h + LABEL_H + GAP)
        thumb_rows = _downscale(render_frame(scene, t), scene,
                                thumb_w, thumb_h)
        for dy, pixels in enumerate(thumb_rows):
            idx = ((cell_y + dy) * sheet_w + cell_x) * 3
            sheet[idx:idx + len(pixels)] = pixels
        label_y = cell_y + thumb_h
        for dy in range(LABEL_H):
            idx = ((label_y + dy) * sheet_w + cell_x) * 3
            sheet[idx:idx + len(label_bar)] = label_bar
        _draw_label(sheet, sheet_w, sheet_h, cell_x, label_y, thumb_w, i, t)
    return encode_png(sheet_w, sheet_h, bytes(sheet)), tuple(times)


def storyboard(scene: Scene, output: str | Path, frames: int = 6,
               columns: int = 3, thumb_width: int = 320) -> StoryboardResult:
    """Write a storyboard contact sheet for ``scene`` to ``output`` (PNG)."""
    sheet_w, sheet_h, thumb_w, thumb_h, rows = sheet_layout(
        scene, frames, columns, thumb_width)
    png, times = storyboard_png(scene, frames, columns, thumb_width)
    out = Path(output)
    try:
        if out.parent and not out.parent.exists():
            out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(png)
    except OSError as exc:
        raise StoryboardError(f"cannot write storyboard to {out}: {exc}") \
            from exc
    return StoryboardResult(out, sheet_w, sheet_h, frames, columns, rows,
                            thumb_w, thumb_h, times)
