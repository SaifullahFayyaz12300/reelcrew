"""Frame-sequence export for one scene (standard library only).

GIF, WebP and APNG previews play the scene; sometimes the frames
themselves are the deliverable -- handing a shot to another editor,
feeding a frame-by-frame tool, or inspecting exactly what the film
contains.  ``frames`` exports the scene as a numbered PNG sequence
(``frame_000001.png``, ``frame_000002.png``, ...), either packed
into one ``.zip`` archive or written into a folder, with a
``manifest.json`` alongside the frames recording the size, frame
rate, trim window and each frame's scene time, so the sequence
stays self-describing after it leaves reelcrew.

Frames come from the same rasterizer as the MP4 render
(:func:`reelcrew.render.render_frame`), sampled by time at the
export's frame rate.  Unlike the previews, the default rate is the
scene's own fps -- a frame sequence is usually wanted frame-exact
-- but ``fps`` may cap it lower (never above the scene's own rate:
no invented frames).  ``start``/``duration`` trim a window out of
the scene, ``width`` rescales keeping the aspect ratio (area-
averaged when shrinking, nearest-neighbour when enlarging, exactly
like the still export), and SRT captions can be burned in exactly
as the MP4 does.  PNG is lossless, so every exported frame is the
frame the film really contains; no ffmpeg is needed.

The archive is deterministic: entries carry a fixed timestamp, so
exporting the same scene with the same options twice produces the
same zip bytes.  Everything is validated before any output is
touched, and the result lands atomically -- a temporary file (or
folder) beside the target, moved into place only on success -- so
a failed export never leaves a partial sequence behind and never
clobbers a previous one.  A folder target must not already contain
files: an existing non-empty folder is refused rather than merged
into, so stale frames from an earlier, longer export can never
silently survive into a new sequence.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .captions import CaptionTrack, draw_captions, validate_captions
from .render import render_frame
from .scene import Scene
from .still import scale_frame
from .storyboard import StoryboardError, encode_png

__all__ = ["FramesError", "FramesPlan", "FramesResult", "frames_plan",
           "frame_name", "export_frames", "MAX_FRAMES", "MANIFEST_NAME"]

MIN_WIDTH = 16
MAX_WIDTH = 3840
# Per-frame pixel guard, same as the still export (3840x2160 is
# about 8.3 megapixels); a sequence multiplies it by the frame count.
_MAX_PIXELS = 16_777_216
# Frame delays past 60 fps gain nothing for a sequence either.
MAX_FPS = 60.0
# Guard against accidental enormous sequences (about 7 minutes at
# 24 fps, or 10000 PNG files); trim or lower the fps instead.
MAX_FRAMES = 10000
MANIFEST_NAME = "manifest.json"
# Fixed zip entry timestamp: same scene + same options = same bytes.
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
# A prefix becomes part of every file name, so keep it to characters
# that are safe on every filesystem and in every shell.
_PREFIX_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class FramesError(ValueError):
    """Raised when frame-sequence options are invalid or writing fails."""


@dataclass
class FramesPlan:
    """A validated frame sequence: every number the export will use."""

    width: int            # output width in pixels
    height: int           # output height (scene aspect ratio kept)
    fps: float            # effective fps (capped, never above scene)
    frames: int
    start: float          # trim window start, seconds into the scene
    duration: float       # trim window length, seconds
    prefix: str = "frame"
    captions: CaptionTrack | None = None

    @property
    def sequence_duration(self) -> float:
        """Seconds the sequence plays for (frames / fps)."""
        return self.frames / self.fps

    @property
    def pad(self) -> int:
        """Zero-padding width: at least 6, more if the count needs it."""
        return max(6, len(str(self.frames)))

    def frame_time(self, index: int) -> float:
        """Scene time sampled by sequence frame ``index`` (0-based)."""
        return self.start + index / self.fps

    def name(self, index: int) -> str:
        """File name of sequence frame ``index`` (0-based, 1-numbered)."""
        return frame_name(self.prefix, index, self.pad)


@dataclass
class FramesResult:
    output: Path
    container: str        # "zip" or "directory"
    width: int
    height: int
    fps: float
    frames: int
    duration: float       # seconds the sequence plays for
    start: float
    prefix: str
    first_frame: str      # file name of the first frame
    last_frame: str       # file name of the last frame
    size_bytes: int       # zip size, or total bytes of folder contents
    captions: CaptionTrack | None = None

    def to_dict(self) -> dict:
        return {
            "ok": True,
            "output": str(self.output),
            "container": self.container,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "frames": self.frames,
            "duration": self.duration,
            "start": self.start,
            "prefix": self.prefix,
            "first_frame": self.first_frame,
            "last_frame": self.last_frame,
            "manifest": MANIFEST_NAME,
            "size_bytes": self.size_bytes,
            "captions": (len(self.captions.cues)
                         if self.captions is not None else None),
        }


def frame_name(prefix: str, index: int, pad: int = 6) -> str:
    """``frame_name("frame", 0)`` -> ``"frame_000001.png"``."""
    return f"{prefix}_{index + 1:0{pad}d}.png"


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FramesError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise FramesError(f"{name} must be a finite number, got {value}")
    return value


def _check_int(name: str, value, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise FramesError(f"{name} must be a whole number, got {value!r}")
    if not lo <= value <= hi:
        raise FramesError(f"{name} must be {lo}..{hi}, got {value}")
    return value


def frames_plan(scene: Scene, fps: float | None = None,
                width: int | None = None, start: float = 0.0,
                duration: float | None = None, prefix: str = "frame",
                captions: CaptionTrack | None = None) -> FramesPlan:
    """Validate frame-sequence options against ``scene``; pure.

    ``fps`` is a cap: the effective rate is the smaller of the cap
    (default: the scene's own fps, so the sequence is frame-exact)
    and the scene's own fps.  ``width`` defaults to the scene width;
    an explicit width may upscale.  ``duration`` defaults to the
    rest of the scene from ``start``.  ``captions``, when given, are
    validated against the whole scene (a cue past the scene end is
    an error, as in the MP4 render).
    """
    if scene.width <= 0 or scene.height <= 0:
        raise FramesError(
            f"scene size must be positive, got {scene.width}x{scene.height}")
    if not scene.fps > 0:
        raise FramesError(f"scene fps must be > 0, got {scene.fps}")
    if not scene.duration > 0:
        raise FramesError(
            f"scene duration must be > 0, got {scene.duration}")

    if fps is None:
        effective_fps = float(scene.fps)
    else:
        fps = _check_number("fps", fps)
        if not 0 < fps <= MAX_FPS:
            raise FramesError(f"fps must be more than 0 and at most "
                              f"{MAX_FPS:g}, got {fps:g}")
        effective_fps = min(fps, float(scene.fps))

    if width is None:
        out_width = scene.width
    else:
        out_width = _check_int("width", width, MIN_WIDTH, MAX_WIDTH)
    out_height = max(1, round(scene.height * out_width / scene.width))
    if out_width * out_height > _MAX_PIXELS:
        raise FramesError(
            f"each frame would be {out_width}x{out_height}, which is "
            f"too large; use a smaller width")

    if not isinstance(prefix, str) or not _PREFIX_RE.match(prefix):
        raise FramesError(
            f"prefix must start with a letter or digit and contain "
            f"only letters, digits, '.', '_' or '-', got {prefix!r}")
    if prefix == MANIFEST_NAME[:-len(".json")]:
        raise FramesError(
            f"prefix {prefix!r} would collide with {MANIFEST_NAME}; "
            f"choose another prefix")

    start = _check_number("start", start)
    if start < 0:
        raise FramesError(f"start must be 0 or more, got {start:g}")
    if start >= scene.duration:
        raise FramesError(f"start ({start:g}s) is at or past the end of "
                          f"the scene ({scene.duration:g}s)")
    if duration is None:
        duration = scene.duration - start
    else:
        duration = _check_number("duration", duration)
        if duration <= 0:
            raise FramesError(f"duration must be more than 0, "
                              f"got {duration:g}")
        if start + duration > scene.duration + 1e-9:
            raise FramesError(
                f"start + duration ({start:g}s + {duration:g}s) runs "
                f"past the end of the scene ({scene.duration:g}s); "
                f"at most {scene.duration - start:g}s is available")
        duration = min(duration, scene.duration - start)

    frames = max(1, math.floor(duration * effective_fps + 0.5))
    if frames > MAX_FRAMES:
        raise FramesError(
            f"this sequence would have {frames} frames "
            f"(limit {MAX_FRAMES}); trim it with start/duration or "
            f"lower the fps")

    if captions is not None:
        validate_captions(captions, scene.frame_count / scene.fps,
                          width=scene.width, height=scene.height,
                          fps=scene.fps)

    return FramesPlan(width=out_width, height=out_height,
                      fps=effective_fps, frames=frames, start=start,
                      duration=duration, prefix=prefix,
                      captions=captions)


def _manifest(plan: FramesPlan) -> bytes:
    """The manifest.json bytes describing the sequence."""
    data = {
        "format": "reelcrew frame sequence",
        "width": plan.width,
        "height": plan.height,
        "fps": plan.fps,
        "frames": plan.frames,
        "start": plan.start,
        "duration": plan.sequence_duration,
        "prefix": plan.prefix,
        "captions_burned_in": plan.captions is not None,
        "frame_files": [
            {"file": plan.name(i), "index": i,
             "time": round(plan.frame_time(i), 6)}
            for i in range(plan.frames)
        ],
    }
    return (json.dumps(data, indent=2) + "\n").encode("utf-8")


def _frame_png(scene: Scene, plan: FramesPlan, index: int) -> bytes:
    """Render sequence frame ``index`` as PNG bytes at the plan size."""
    t = plan.frame_time(index)
    pixels = render_frame(scene, t)
    if plan.captions is not None:
        frame_index = min(int(t * scene.fps), scene.frame_count - 1)
        pixels = draw_captions(pixels, scene.width, scene.height,
                               plan.captions, frame_index, scene.fps)
    pixels = scale_frame(pixels, scene.width, scene.height,
                         plan.width, plan.height)
    try:
        return encode_png(plan.width, plan.height, pixels)
    except StoryboardError as exc:  # only an internal size mismatch
        raise FramesError(str(exc)) from exc


def _is_zip_target(out: Path) -> bool:
    return out.suffix.lower() == ".zip"


def export_frames(scene: Scene, output: str | Path,
                  fps: float | None = None, width: int | None = None,
                  start: float = 0.0, duration: float | None = None,
                  prefix: str = "frame",
                  captions: CaptionTrack | None = None) -> FramesResult:
    """Export ``scene`` as a numbered PNG sequence at ``output``.

    An output ending in ``.zip`` is one archive holding the frames
    and ``manifest.json``; any other output is a folder the frames
    are written into (created if needed, refused if it already
    contains files).  Options are validated (see
    :func:`frames_plan`) before any output is touched, and the
    result lands via a temporary file/folder moved into place only
    on success, so failures leave no partial sequence and keep any
    previous export intact.
    """
    plan = frames_plan(scene, fps=fps, width=width, start=start,
                       duration=duration, prefix=prefix,
                       captions=captions)
    out = Path(output)
    if _is_zip_target(out):
        size = _export_zip(scene, plan, out)
        container = "zip"
    else:
        size = _export_directory(scene, plan, out)
        container = "directory"
    return FramesResult(output=out, container=container,
                        width=plan.width, height=plan.height,
                        fps=plan.fps, frames=plan.frames,
                        duration=plan.sequence_duration,
                        start=plan.start, prefix=plan.prefix,
                        first_frame=plan.name(0),
                        last_frame=plan.name(plan.frames - 1),
                        size_bytes=size, captions=plan.captions)


def _export_zip(scene: Scene, plan: FramesPlan, out: Path) -> int:
    if out.is_dir():
        raise FramesError(f"output path is a directory: {out}")
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=out.name + ".",
                                        suffix=".tmp.zip", dir=parent)
        os.close(fd)
    except OSError as exc:
        raise FramesError(
            f"cannot create output folder {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as archive:
            for i in range(plan.frames):
                info = zipfile.ZipInfo(plan.name(i), _ZIP_DATE)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                archive.writestr(info, _frame_png(scene, plan, i))
            info = zipfile.ZipInfo(MANIFEST_NAME, _ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, _manifest(plan))
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise FramesError(f"export produced no output at {out}")
        os.replace(tmp, out)
    except FramesError:
        tmp.unlink(missing_ok=True)
        raise
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise FramesError(f"cannot write frame sequence to {out}: {exc}") \
            from exc
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return out.stat().st_size


def _export_directory(scene: Scene, plan: FramesPlan, out: Path) -> int:
    if out.exists() and not out.is_dir():
        raise FramesError(
            f"output path exists and is not a folder: {out} "
            f"(use a .zip output for a single archive file)")
    if out.is_dir() and any(out.iterdir()):
        raise FramesError(
            f"output folder {out} already contains files; refusing "
            f"to merge a new sequence into it (empty it, choose "
            f"another folder, or use a .zip output)")
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        tmp_name = tempfile.mkdtemp(prefix=out.name + ".",
                                    suffix=".tmp", dir=parent)
    except OSError as exc:
        raise FramesError(
            f"cannot create output folder {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    total = 0
    try:
        for i in range(plan.frames):
            data = _frame_png(scene, plan, i)
            (tmp / plan.name(i)).write_bytes(data)
            total += len(data)
        manifest = _manifest(plan)
        (tmp / MANIFEST_NAME).write_bytes(manifest)
        total += len(manifest)
        if out.is_dir():
            out.rmdir()  # known empty (checked above)
        os.replace(tmp, out)
    except FramesError:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    except OSError as exc:
        shutil.rmtree(tmp, ignore_errors=True)
        raise FramesError(f"cannot write frame sequence to {out}: {exc}") \
            from exc
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return total
