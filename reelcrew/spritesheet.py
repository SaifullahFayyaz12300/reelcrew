"""Sprite-sheet atlas export for one scene (standard library only).

``frames`` hands over many PNG files; a sprite sheet is the opposite
shape -- every sampled frame tiled into ONE PNG atlas, plus a JSON
sidecar recording each frame's rectangle (x, y, width, height) and
scene time.  That is the format game engines, web animation, and
thumbnail-strip UIs consume: one image to load, one small map to
slice it with.

Frames come from the same rasterizer as the MP4 render, sampled and
validated exactly like the frame-sequence export (fps cap never
above the scene's own rate, trim window, per-frame width keeping
aspect, optional caption burn-in).  ``columns`` fixes the grid
width; by default the grid is as square as the frame count allows.
``padding`` inserts transparent-look gaps (filled with the scene
background colour, since the atlas is RGB) between tiles to stop
texture bleeding when a GPU samples neighbouring frames.

Both outputs land atomically: the PNG and its ``.json`` sidecar are
written to temporary files beside their targets and moved into
place only on success, so a failed export never leaves a half atlas
or clobbers a previous one.  The atlas pixel count is capped so a
long scene at full size fails with a clear message instead of
allocating gigabytes; trim, lower the fps, or shrink the width.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .captions import CaptionTrack, draw_captions
from .frames import FramesError, frames_plan
from .render import render_frame
from .scene import Scene
from .still import scale_frame
from .storyboard import StoryboardError, encode_png

__all__ = ["SpritesheetError", "SpritesheetPlan", "SpritesheetResult",
           "spritesheet_plan", "export_spritesheet", "MAX_ATLAS_PIXELS",
           "MAX_COLUMNS", "MAX_PADDING"]

MAX_COLUMNS = 64
MAX_PADDING = 64
# ~64 megapixels of RGB is ~192 MB in memory; past that, trim/shrink.
MAX_ATLAS_PIXELS = 67_108_864


class SpritesheetError(ValueError):
    """Raised when sprite-sheet options are invalid or writing fails."""


@dataclass
class SpritesheetPlan:
    frame_width: int
    frame_height: int
    fps: float
    frames: int
    start: float
    duration: float
    columns: int
    rows: int
    padding: int
    captions: CaptionTrack | None = None

    @property
    def atlas_width(self) -> int:
        return self.columns * self.frame_width + (self.columns + 1) * self.padding

    @property
    def atlas_height(self) -> int:
        return self.rows * self.frame_height + (self.rows + 1) * self.padding

    def frame_rect(self, index: int) -> tuple[int, int, int, int]:
        col, row = index % self.columns, index // self.columns
        x = self.padding + col * (self.frame_width + self.padding)
        y = self.padding + row * (self.frame_height + self.padding)
        return x, y, self.frame_width, self.frame_height

    def frame_time(self, index: int) -> float:
        return self.start + index / self.fps


@dataclass
class SpritesheetResult:
    output: Path
    atlas_json: Path
    atlas_width: int
    atlas_height: int
    frame_width: int
    frame_height: int
    fps: float
    frames: int
    columns: int
    rows: int
    padding: int
    duration: float
    start: float
    size_bytes: int
    captions: CaptionTrack | None = None

    def to_dict(self) -> dict:
        return {
            "ok": True,
            "output": str(self.output),
            "atlas_json": str(self.atlas_json),
            "atlas_width": self.atlas_width,
            "atlas_height": self.atlas_height,
            "frame_width": self.frame_width,
            "frame_height": self.frame_height,
            "fps": self.fps,
            "frames": self.frames,
            "columns": self.columns,
            "rows": self.rows,
            "padding": self.padding,
            "duration": self.duration,
            "start": self.start,
            "size_bytes": self.size_bytes,
            "captions": (len(self.captions.cues)
                         if self.captions is not None else None),
        }


def _check_int(name: str, value, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SpritesheetError(f"{name} must be a whole number, got {value!r}")
    if not lo <= value <= hi:
        raise SpritesheetError(f"{name} must be {lo}..{hi}, got {value}")
    return value


def spritesheet_plan(scene: Scene, fps: float | None = None,
                     width: int | None = None, start: float = 0.0,
                     duration: float | None = None,
                     columns: int | None = None, padding: int = 0,
                     captions: CaptionTrack | None = None
                     ) -> SpritesheetPlan:
    """Validate sprite-sheet options against ``scene``; pure."""
    try:
        base = frames_plan(scene, fps=fps, width=width, start=start,
                           duration=duration, captions=captions)
    except FramesError as exc:
        raise SpritesheetError(str(exc)) from exc
    padding = _check_int("padding", padding, 0, MAX_PADDING)
    if columns is None:
        # As square as possible, favouring wider-than-tall atlases.
        columns = max(1, math.ceil(math.sqrt(base.frames)))
    columns = _check_int("columns", columns, 1, MAX_COLUMNS)
    columns = min(columns, base.frames)
    rows = math.ceil(base.frames / columns)
    plan = SpritesheetPlan(
        frame_width=base.width, frame_height=base.height, fps=base.fps,
        frames=base.frames, start=base.start,
        duration=base.sequence_duration, columns=columns, rows=rows,
        padding=padding, captions=captions)
    if plan.atlas_width * plan.atlas_height > MAX_ATLAS_PIXELS:
        raise SpritesheetError(
            f"atlas would be {plan.atlas_width}x{plan.atlas_height} "
            f"({base.frames} frames of {base.width}x{base.height}), "
            f"which is too large; trim with start/duration, lower "
            f"the fps, or use a smaller width")
    return plan


def _atlas_bytes(scene: Scene, plan: SpritesheetPlan) -> bytes:
    bg = bytes(scene.background)
    atlas = bytearray(bg * (plan.atlas_width * plan.atlas_height))
    stride = plan.atlas_width * 3
    for index in range(plan.frames):
        t = plan.frame_time(index)
        pixels = render_frame(scene, t)
        if plan.captions is not None:
            frame_index = min(int(t * scene.fps), scene.frame_count - 1)
            pixels = draw_captions(pixels, scene.width, scene.height,
                                   plan.captions, frame_index, scene.fps)
        pixels = scale_frame(pixels, scene.width, scene.height,
                             plan.frame_width, plan.frame_height)
        x, y, w, h = plan.frame_rect(index)
        row_bytes = w * 3
        for row in range(h):
            dst = (y + row) * stride + x * 3
            atlas[dst:dst + row_bytes] = \
                pixels[row * row_bytes:(row + 1) * row_bytes]
    try:
        return encode_png(plan.atlas_width, plan.atlas_height, bytes(atlas))
    except StoryboardError as exc:
        raise SpritesheetError(str(exc)) from exc


def _sidecar(plan: SpritesheetPlan, image_name: str) -> bytes:
    data = {
        "format": "reelcrew sprite sheet",
        "image": image_name,
        "atlas_width": plan.atlas_width,
        "atlas_height": plan.atlas_height,
        "frame_width": plan.frame_width,
        "frame_height": plan.frame_height,
        "fps": plan.fps,
        "frames": plan.frames,
        "columns": plan.columns,
        "rows": plan.rows,
        "padding": plan.padding,
        "start": plan.start,
        "duration": plan.duration,
        "captions_burned_in": plan.captions is not None,
        "frame_rects": [
            {"index": i, "time": round(plan.frame_time(i), 6),
             "x": plan.frame_rect(i)[0], "y": plan.frame_rect(i)[1],
             "width": plan.frame_width, "height": plan.frame_height}
            for i in range(plan.frames)
        ],
    }
    return (json.dumps(data, indent=2) + "\n").encode("utf-8")


def _write_atomic(path: Path, data: bytes) -> None:
    parent = path.parent if str(path.parent) else Path(".")
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=path.name + ".",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def export_spritesheet(scene: Scene, output: str | Path,
                       fps: float | None = None,
                       width: int | None = None, start: float = 0.0,
                       duration: float | None = None,
                       columns: int | None = None, padding: int = 0,
                       captions: CaptionTrack | None = None
                       ) -> SpritesheetResult:
    """Export ``scene`` as one PNG atlas + JSON sidecar at ``output``.

    The sidecar sits beside the PNG with the same stem
    (``atlas.png`` -> ``atlas.json``).  Options are validated before
    any output is touched; both files land atomically.
    """
    plan = spritesheet_plan(scene, fps=fps, width=width, start=start,
                            duration=duration, columns=columns,
                            padding=padding, captions=captions)
    out = Path(output)
    if out.suffix.lower() != ".png":
        raise SpritesheetError(
            f"sprite sheet output must end in .png, got {out}")
    if out.is_dir():
        raise SpritesheetError(f"output path is a directory: {out}")
    sidecar = out.with_suffix(".json")
    png = _atlas_bytes(scene, plan)
    try:
        _write_atomic(out, png)
        _write_atomic(sidecar, _sidecar(plan, out.name))
    except OSError as exc:
        raise SpritesheetError(f"cannot write sprite sheet: {exc}") from exc
    return SpritesheetResult(
        output=out, atlas_json=sidecar, atlas_width=plan.atlas_width,
        atlas_height=plan.atlas_height, frame_width=plan.frame_width,
        frame_height=plan.frame_height, fps=plan.fps,
        frames=plan.frames, columns=plan.columns, rows=plan.rows,
        padding=plan.padding, duration=plan.duration, start=plan.start,
        size_bytes=len(png), captions=plan.captions)
