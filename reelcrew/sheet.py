"""Contact-sheet export with exact frame sampling (stdlib only).

``storyboard`` is the quick glance: evenly spaced segment midpoints,
nearest-neighbour thumbnails, always labelled.  ``sheet`` is the
reviewer's version of the same idea, built for checking specific
moments and for sheets that will be shared or compared:

- every tile is a frame the film really contains -- sampled instants
  snap to the containing frame (``index / fps``), exactly as the
  single-frame still export does, never an in-between picture;
- tiles are chosen either evenly (``count`` segment midpoints snapped
  to distinct frames) or explicitly (``times=[...]``, the CLI's
  ``--at 0.5,1.5,2.5``), so a known beat, cut or caption cue can be
  inspected side by side;
- tiles are area-averaged when shrinking (thin lines fade instead of
  vanishing) and nearest-neighbour when enlarging, reusing the still
  export's scaler, and an explicit tile ``width`` may upscale;
- optional SRT captions are burned into each tile exactly as the MP4
  draws them on that frame, so caption timing can be reviewed on one
  sheet;
- time labels (``F12 1.20S`` -- frame index and instant) sit on a dark
  bar under each tile and can be turned off for a clean grid;
- ``gap`` and the sheet ``background`` colour are configurable, and
  the column count defaults to a near-square grid.

Everything is validated before any output is touched, and the PNG
lands via a temporary file moved into place, so a failed export never
leaves a partial sheet or clobbers a previous one.  No ffmpeg and no
new dependencies: the PNG encoder is shared with the storyboard.
"""

from __future__ import annotations

import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .captions import CaptionTrack, draw_captions, validate_captions
from .font import GLYPH_H, GLYPH_W, TRACKING, glyph, text_width
from .render import render_frame
from .scene import Scene, SceneError, parse_color
from .still import StillError, scale_frame
from .storyboard import StoryboardError, encode_png

__all__ = ["SheetError", "SheetPlan", "SheetResult", "sheet_plan",
           "sheet_png", "export_sheet", "parse_sheet_times",
           "DEFAULT_COUNT", "LABEL_H"]

DEFAULT_COUNT = 9
MAX_COUNT = 120
MAX_COLUMNS = 12
MIN_TILE_WIDTH = 48
MAX_TILE_WIDTH = 1920
MAX_GAP = 64
LABEL_H = 22
# Guard against accidental multi-hundred-megapixel sheets.
_MAX_SHEET_PIXELS = 64_000_000
_LABEL_BG = (10, 11, 14)
_LABEL_INK = (235, 238, 245)
DEFAULT_BACKGROUND = "#181a20"


class SheetError(ValueError):
    """Raised when sheet options are invalid or writing fails."""


@dataclass
class SheetPlan:
    """A validated sheet: which frames, in what grid, at what size."""

    frame_indices: tuple[int, ...]
    times: tuple[float, ...]   # frame instants, seconds (index / fps)
    columns: int
    rows: int
    tile_width: int
    tile_height: int           # aspect kept
    width: int                 # whole sheet width in pixels
    height: int                # whole sheet height in pixels
    gap: int
    labels: bool
    background: tuple[int, int, int]

    @property
    def count(self) -> int:
        return len(self.frame_indices)


@dataclass
class SheetResult:
    output: Path
    width: int
    height: int
    count: int
    columns: int
    rows: int
    tile_width: int
    tile_height: int
    frame_indices: tuple[int, ...]
    times: tuple[float, ...]
    size_bytes: int
    labels: bool = True
    captions: CaptionTrack | None = None


def _check_int(name: str, value, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SheetError(f"{name} must be a whole number, got {value!r}")
    if not lo <= value <= hi:
        raise SheetError(f"{name} must be {lo}..{hi}, got {value}")
    return value


def parse_sheet_times(text) -> tuple[float, ...]:
    """Parse the CLI's ``--at 0.5,1.5,2.5`` list into seconds.

    Whitespace around entries is fine; empty entries, non-numbers and
    non-finite values are plain errors.  Range checking against the
    scene happens in :func:`sheet_plan`.
    """
    if not isinstance(text, str) or not text.strip():
        raise SheetError(
            f"--at must be a comma-separated list of seconds, "
            f"got {text!r}")
    times = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            raise SheetError(
                f"--at has an empty entry in {text!r}; give seconds "
                f"separated by commas, e.g. --at 0.5,1.5,2.5")
        try:
            value = float(part)
        except ValueError:
            raise SheetError(
                f"--at entry {part!r} is not a number of seconds") \
                from None
        if not math.isfinite(value):
            raise SheetError(f"--at entry {part!r} must be finite")
        times.append(value)
    return tuple(times)


def _frame_indices(scene: Scene, count, times) -> tuple[int, ...]:
    frames = scene.frame_count
    if count is not None and times is not None:
        raise SheetError(
            "give only one of --count and --at, not both")
    if times is not None:
        if isinstance(times, (str, bytes)) or not hasattr(times, "__iter__"):
            raise SheetError(
                f"times must be a list of seconds, got {times!r}; "
                f"use parse_sheet_times() for the --at text form")
        times = list(times)
        if not 1 <= len(times) <= MAX_COUNT:
            raise SheetError(
                f"--at must name 1..{MAX_COUNT} instants, "
                f"got {len(times)}")
        indices = []
        for value in times:
            if isinstance(value, bool) \
                    or not isinstance(value, (int, float)):
                raise SheetError(
                    f"--at entries must be numbers, got {value!r}")
            value = float(value)
            if not math.isfinite(value):
                raise SheetError(f"--at entry must be finite, got {value}")
            if not 0 <= value < scene.duration:
                raise SheetError(
                    f"--at must be 0 <= seconds < {scene.duration:g} "
                    f"(the scene duration; the exact end has no frame), "
                    f"got {value:g}")
            # Containing frame; epsilon keeps boundary instants on
            # their frame, matching the still/caption rule.
            indices.append(min(frames - 1,
                               math.floor(value * scene.fps + 1e-9)))
        if len(set(indices)) != len(indices):
            dupes = sorted({i for i in indices if indices.count(i) > 1})
            raise SheetError(
                "--at instants snap to the same frame(s) "
                + ", ".join(f"F{i}" for i in dupes)
                + "; each tile must be a different frame")
        return tuple(indices)
    count = DEFAULT_COUNT if count is None else _check_int(
        "--count", count, 1, MAX_COUNT)
    if count > frames:
        raise SheetError(
            f"--count {count} is more than this scene's {frames} "
            f"frame(s); each tile must be a different frame")
    # Segment midpoints snapped down to frames: distinct whenever
    # count <= frames, and never the opening instant's segment edge
    # or the exact end.
    return tuple(math.floor((i + 0.5) * frames / count)
                 for i in range(count))


def sheet_plan(scene: Scene, count=None, times=None, columns=None,
               width=None, gap: int = 8, labels: bool = True,
               background: str = DEFAULT_BACKGROUND) -> SheetPlan:
    """Validate sheet options against ``scene``; pure, writes nothing.

    ``count`` evenly spaced tiles (default 9) or explicit ``times``;
    ``columns`` defaults to a near-square grid; ``width`` is the tile
    width in pixels (default: 320, or the scene width when smaller;
    an explicit width may upscale).
    """
    if scene.width <= 0 or scene.height <= 0:
        raise SheetError(
            f"scene size must be positive, got {scene.width}x{scene.height}")
    if not scene.fps > 0:
        raise SheetError(f"scene fps must be > 0, got {scene.fps}")
    if not scene.duration > 0 or not math.isfinite(scene.duration):
        raise SheetError(
            f"scene duration must be > 0, got {scene.duration}")
    if not isinstance(labels, bool):
        raise SheetError(f"labels must be True or False, got {labels!r}")
    gap = _check_int("--gap", gap, 0, MAX_GAP)
    try:
        bg = parse_color(background, where="--background")
    except SceneError as exc:
        raise SheetError(str(exc)) from exc

    indices = _frame_indices(scene, count, times)
    n = len(indices)
    if columns is None:
        columns = min(MAX_COLUMNS, math.ceil(math.sqrt(n)))
    columns = _check_int("--cols", columns, 1, MAX_COLUMNS)
    if columns > n:
        raise SheetError(
            f"--cols ({columns}) cannot be more than the tile "
            f"count ({n})")
    if width is None:
        tile_w = min(320, scene.width)
    else:
        tile_w = _check_int("--width", width,
                            MIN_TILE_WIDTH, MAX_TILE_WIDTH)
    tile_h = max(1, round(scene.height * tile_w / scene.width))
    rows = -(-n // columns)
    label_h = LABEL_H if labels else 0
    sheet_w = gap * 2 + columns * tile_w + (columns - 1) * gap
    sheet_h = gap * 2 + rows * (tile_h + label_h) + (rows - 1) * gap
    if sheet_w * sheet_h > _MAX_SHEET_PIXELS:
        raise SheetError(
            f"sheet would be {sheet_w}x{sheet_h}, which is too large; "
            f"use fewer tiles or a smaller --width")
    return SheetPlan(
        frame_indices=indices,
        times=tuple(i / scene.fps for i in indices),
        columns=columns, rows=rows,
        tile_width=tile_w, tile_height=tile_h,
        width=sheet_w, height=sheet_h,
        gap=gap, labels=labels, background=bg)


def _label(frame_index: int, t: float, tile_w: int) -> tuple[str, int]:
    """``F<frame> <time>`` text and font scale that fit the label bar."""
    if t < 10:
        text = f"F{frame_index} {t:.2f}S"
    elif t < 100:
        text = f"F{frame_index} {t:.1f}S"
    else:
        text = f"F{frame_index} {t:.0f}S"
    for scale in (2, 1):
        if text_width(text, scale) <= tile_w - 8:
            return text, scale
    return f"{t:.1f}S", 1


def _draw_label(sheet: bytearray, sheet_w: int, cell_x: int,
                label_y: int, tile_w: int, frame_index: int,
                t: float) -> None:
    text, scale = _label(frame_index, t, tile_w)
    x = cell_x + max(0, (tile_w - text_width(text, scale)) // 2)
    y = label_y + max(0, (LABEL_H - GLYPH_H * scale) // 2)
    cursor = x
    for char in text:
        for gy, row in enumerate(glyph(char)):
            for gx, pixel in enumerate(row):
                if pixel != "#":
                    continue
                for sy in range(scale):
                    yy = y + gy * scale + sy
                    for sx in range(scale):
                        xx = cursor + gx * scale + sx
                        if cell_x <= xx < cell_x + tile_w:
                            idx = (yy * sheet_w + xx) * 3
                            sheet[idx:idx + 3] = bytes(_LABEL_INK)
        cursor += (GLYPH_W + TRACKING) * scale


def sheet_png(scene: Scene, count=None, times=None, columns=None,
              width=None, gap: int = 8, labels: bool = True,
              background: str = DEFAULT_BACKGROUND,
              captions: CaptionTrack | None = None
              ) -> tuple[bytes, SheetPlan]:
    """Render the contact sheet in memory: (PNG bytes, plan).

    Captions, when given, are validated against the whole film and
    burned into each tile at scene size before scaling, exactly as
    the MP4 draws them on that frame.
    """
    plan = sheet_plan(scene, count=count, times=times, columns=columns,
                      width=width, gap=gap, labels=labels,
                      background=background)
    if captions is not None:
        validate_captions(captions, scene.frame_count / scene.fps,
                          width=scene.width, height=scene.height,
                          fps=scene.fps)
    sheet = bytearray(bytes(plan.background) * (plan.width * plan.height))
    label_bar = bytes(_LABEL_BG) * plan.tile_width
    label_h = LABEL_H if plan.labels else 0
    for i, (index, t) in enumerate(zip(plan.frame_indices, plan.times)):
        col, row = i % plan.columns, i // plan.columns
        cell_x = plan.gap + col * (plan.tile_width + plan.gap)
        cell_y = plan.gap + row * (plan.tile_height + label_h + plan.gap)
        pixels = render_frame(scene, t)
        if captions is not None:
            pixels = draw_captions(pixels, scene.width, scene.height,
                                   captions, index, scene.fps)
        try:
            tile = scale_frame(pixels, scene.width, scene.height,
                               plan.tile_width, plan.tile_height)
        except StillError as exc:  # only an internal size mismatch
            raise SheetError(str(exc)) from exc
        stride = plan.tile_width * 3
        for dy in range(plan.tile_height):
            dst = ((cell_y + dy) * plan.width + cell_x) * 3
            sheet[dst:dst + stride] = tile[dy * stride:(dy + 1) * stride]
        if plan.labels:
            label_y = cell_y + plan.tile_height
            for dy in range(LABEL_H):
                dst = ((label_y + dy) * plan.width + cell_x) * 3
                sheet[dst:dst + len(label_bar)] = label_bar
            _draw_label(sheet, plan.width, cell_x, label_y,
                        plan.tile_width, index, t)
    try:
        png = encode_png(plan.width, plan.height, bytes(sheet))
    except StoryboardError as exc:  # only an internal size mismatch
        raise SheetError(str(exc)) from exc
    return png, plan


def export_sheet(scene: Scene, output: str | Path, count=None,
                 times=None, columns=None, width=None, gap: int = 8,
                 labels: bool = True,
                 background: str = DEFAULT_BACKGROUND,
                 captions: CaptionTrack | None = None) -> SheetResult:
    """Write a contact sheet for ``scene`` to ``output`` (PNG).

    Everything is validated and rendered before the output is
    touched, and the PNG lands via a temporary file moved into
    place, so a failed export never leaves a partial file or
    clobbers a previous sheet.
    """
    out = Path(output)
    if out.is_dir():
        raise SheetError(f"output path is a directory: {out}")
    png, plan = sheet_png(scene, count=count, times=times,
                          columns=columns, width=width, gap=gap,
                          labels=labels, background=background,
                          captions=captions)
    tmp: Path | None = None
    try:
        parent = out.parent if str(out.parent) else Path(".")
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=".tmp", dir=str(parent))
        tmp = Path(tmp_name)
        with os.fdopen(fd, "wb") as handle:
            handle.write(png)
        os.replace(tmp, out)
        tmp = None
    except OSError as exc:
        raise SheetError(f"cannot write sheet to {out}: {exc}") from exc
    finally:
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass
    return SheetResult(
        output=out, width=plan.width, height=plan.height,
        count=plan.count, columns=plan.columns, rows=plan.rows,
        tile_width=plan.tile_width, tile_height=plan.tile_height,
        frame_indices=plan.frame_indices, times=plan.times,
        size_bytes=len(png), labels=plan.labels, captions=captions)
