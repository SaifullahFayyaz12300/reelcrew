"""Single-frame still (poster / thumbnail) export, standard library only.

A storyboard shows the whole scene at a glance and a GIF plays it, but
publishing a film also needs one chosen frame: the poster, thumbnail or
social preview.  ``frame`` exports exactly that as a PNG, from the same
rasterizer as the MP4 render, so the still is a frame the film really
contains -- never a re-render at an instant between frames.

The frame is chosen one of three ways (at most one may be given):

- ``frame=N``: frame ``N`` itself, ``0`` .. ``frame_count - 1``;
- ``at=SECONDS``: the frame containing that instant (the film only
  exists at frame instants ``i / fps``, so the still snaps to the
  containing frame rather than inventing an in-between picture);
- ``fraction=F``: the frame containing ``F`` of the duration,
  ``0 <= F < 1`` -- handy for "halfway through" without arithmetic.

With no selector the middle frame is used: a poster from the opening
instant is often blank, and the exact end has already left.  Optional
SRT captions are burned in exactly as in the MP4 (drawn at scene size
before any scaling), and ``width`` rescales keeping the aspect ratio --
area-averaged when shrinking, so thin lines fade instead of vanishing,
nearest-neighbour when enlarging, so flat colours and the bitmap font
stay crisp.  No ffmpeg is needed; the PNG encoder is shared with the
storyboard.
"""

from __future__ import annotations

import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .captions import CaptionTrack, draw_captions, validate_captions
from .render import render_frame
from .scene import Scene
from .storyboard import StoryboardError, encode_png

__all__ = ["StillError", "StillPlan", "StillResult", "still_plan",
           "scale_frame", "still_png", "export_still"]

MIN_WIDTH = 16
MAX_WIDTH = 3840
# Guard against accidental multi-hundred-megapixel posters (a tall
# scene scaled to a wide poster).  3840x2160 is about 8.3 megapixels.
_MAX_PIXELS = 16_777_216


class StillError(ValueError):
    """Raised when still options are invalid or writing fails."""


@dataclass
class StillPlan:
    """A validated still: which frame, at what instant, at what size."""

    frame_index: int
    time: float           # frame instant, seconds (frame_index / fps)
    width: int            # output width in pixels
    height: int           # output height in pixels (aspect kept)


@dataclass
class StillResult:
    output: Path
    width: int
    height: int
    frame_index: int
    time: float
    size_bytes: int
    captions: CaptionTrack | None = None


def _number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StillError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise StillError(f"{name} must be finite, got {value}")
    return value


def still_plan(scene: Scene, at=None, frame=None, fraction=None,
               width=None) -> StillPlan:
    """Validate the selectors and size; return the exact frame to export.

    Pure: nothing is rendered or written, so every bad option fails
    before any file is touched.
    """
    if scene.width <= 0 or scene.height <= 0:
        raise StillError(
            f"scene size must be positive, got {scene.width}x{scene.height}")
    if not scene.fps > 0:
        raise StillError(f"scene fps must be > 0, got {scene.fps}")
    if not scene.duration > 0 or not math.isfinite(scene.duration):
        raise StillError(
            f"scene duration must be > 0, got {scene.duration}")
    given = [name for name, value in (("--at", at), ("--frame", frame),
                                      ("--fraction", fraction))
             if value is not None]
    if len(given) > 1:
        raise StillError(
            f"give only one of --at, --frame and --fraction, "
            f"got {', '.join(given)}")
    frames = scene.frame_count
    if frame is not None:
        if isinstance(frame, bool) or not isinstance(frame, int):
            raise StillError(
                f"--frame must be a whole number, got {frame!r}")
        if not 0 <= frame < frames:
            raise StillError(
                f"--frame must be 0..{frames - 1} for this scene "
                f"({frames} frames), got {frame}")
        index = frame
    elif at is not None:
        at = _number("--at", at)
        if not 0 <= at < scene.duration:
            raise StillError(
                f"--at must be 0 <= seconds < {scene.duration:g} "
                f"(the scene duration; the exact end has no frame), "
                f"got {at:g}")
        # The containing frame; the epsilon keeps an instant written
        # exactly on a boundary (1/24 s) on that frame despite binary
        # floating-point, matching the caption boundary rule.
        index = min(frames - 1, math.floor(at * scene.fps + 1e-9))
    elif fraction is not None:
        fraction = _number("--fraction", fraction)
        if not 0 <= fraction < 1:
            raise StillError(
                f"--fraction must be 0 <= F < 1 (1 is the exact end, "
                f"which has no frame), got {fraction:g}")
        index = min(frames - 1,
                    math.floor(fraction * scene.duration * scene.fps
                               + 1e-9))
    else:
        index = frames // 2
    if width is None:
        out_w = scene.width
    else:
        if isinstance(width, bool) or not isinstance(width, int):
            raise StillError(
                f"--width must be a whole number, got {width!r}")
        if not MIN_WIDTH <= width <= MAX_WIDTH:
            raise StillError(
                f"--width must be {MIN_WIDTH}..{MAX_WIDTH}, got {width}")
        out_w = width
    out_h = max(1, round(scene.height * out_w / scene.width))
    if out_w * out_h > _MAX_PIXELS:
        raise StillError(
            f"still would be {out_w}x{out_h}, which is too large; "
            f"use a smaller --width")
    return StillPlan(index, index / scene.fps, out_w, out_h)


def _spans(src: int, dst: int) -> list[list[tuple[int, float]]]:
    """Per output pixel, the source pixels it covers and their weights.

    Shrinking: an output pixel covers a box of source pixels, weighted
    by overlap (area averaging).  Enlarging: the box is smaller than
    one source pixel, so the single covered pixel takes all the
    weight -- nearest neighbour, no invented in-between colours.
    """
    spans = []
    for d in range(dst):
        lo = d * src / dst
        hi = (d + 1) * src / dst
        if hi - lo <= 1.0:
            spans.append([(min(src - 1, int((lo + hi) / 2)), 1.0)])
            continue
        covered = []
        s = int(lo)
        while s < hi and s < src:
            overlap = min(hi, s + 1) - max(lo, s)
            if overlap > 0:
                covered.append((s, overlap / (hi - lo)))
            s += 1
        spans.append(covered)
    return spans


def scale_frame(frame: bytes, src_width: int, src_height: int,
                dst_width: int, dst_height: int) -> bytes:
    """Rescale one RGB24 frame (area-average down, nearest up)."""
    for name, value in (("src_width", src_width), ("src_height", src_height),
                        ("dst_width", dst_width), ("dst_height", dst_height)):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise StillError(f"{name} must be a positive whole number, "
                             f"got {value!r}")
    expected = src_width * src_height * 3
    if len(frame) != expected:
        raise StillError(
            f"frame data is {len(frame)} bytes, expected {expected} "
            f"for {src_width}x{src_height} RGB")
    if (dst_width, dst_height) == (src_width, src_height):
        return bytes(frame)
    x_spans = _spans(src_width, dst_width)
    y_spans = _spans(src_height, dst_height)
    out = bytearray(dst_width * dst_height * 3)
    for dy, y_covered in enumerate(y_spans):
        for dx, x_covered in enumerate(x_spans):
            r = g = b = 0.0
            for sy, wy in y_covered:
                row = sy * src_width * 3
                for sx, wx in x_covered:
                    weight = wx * wy
                    i = row + sx * 3
                    r += frame[i] * weight
                    g += frame[i + 1] * weight
                    b += frame[i + 2] * weight
            o = (dy * dst_width + dx) * 3
            out[o] = min(255, int(r + 0.5))
            out[o + 1] = min(255, int(g + 0.5))
            out[o + 2] = min(255, int(b + 0.5))
    return bytes(out)


def still_png(scene: Scene, at=None, frame=None, fraction=None,
              width=None,
              captions: CaptionTrack | None = None
              ) -> tuple[bytes, StillPlan]:
    """Render the chosen frame in memory: (PNG bytes, plan).

    Captions, when given, are validated against the whole film and
    burned in at scene size before scaling, exactly as the MP4 render
    draws them on that frame.
    """
    plan = still_plan(scene, at=at, frame=frame, fraction=fraction,
                      width=width)
    if captions is not None:
        validate_captions(captions, scene.frame_count / scene.fps,
                          width=scene.width, height=scene.height,
                          fps=scene.fps)
    pixels = render_frame(scene, plan.time)
    if captions is not None:
        pixels = draw_captions(pixels, scene.width, scene.height,
                               captions, plan.frame_index, scene.fps)
    pixels = scale_frame(pixels, scene.width, scene.height,
                         plan.width, plan.height)
    try:
        png = encode_png(plan.width, plan.height, pixels)
    except StoryboardError as exc:  # only an internal size mismatch
        raise StillError(str(exc)) from exc
    return png, plan


def export_still(scene: Scene, output: str | Path, at=None, frame=None,
                 fraction=None, width=None,
                 captions: CaptionTrack | None = None) -> StillResult:
    """Write the chosen frame of ``scene`` to ``output`` (PNG).

    Everything is validated and rendered before the output is touched,
    and the PNG lands via a temporary file moved into place, so a
    failed export never leaves a partial file or clobbers a previous
    still.
    """
    png, plan = still_png(scene, at=at, frame=frame, fraction=fraction,
                          width=width, captions=captions)
    out = Path(output)
    if out.is_dir():
        raise StillError(f"output path is a directory: {out}")
    tmp: Path | None = None
    try:
        if out.parent and not out.parent.exists():
            out.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=".tmp",
            dir=str(out.parent) if str(out.parent) else ".")
        tmp = Path(tmp_name)
        with os.fdopen(fd, "wb") as handle:
            handle.write(png)
        os.replace(tmp, out)
        tmp = None
    except OSError as exc:
        raise StillError(f"cannot write still to {out}: {exc}") from exc
    finally:
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass
    return StillResult(out, plan.width, plan.height, plan.frame_index,
                       plan.time, len(png), captions=captions)
