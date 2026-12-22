"""Animated GIF export for one scene (standard library + ffmpeg).

A GIF is the shareable preview of a film: it plays inline in READMEs,
issues and chat with no player and no click, which is why this engine
exports one directly from a scene instead of asking for a separate
conversion step after rendering an MP4.

Frames come from the same rasterizer as the MP4 render
(:func:`reelcrew.render.render_frame`), sampled by time at the GIF's
frame rate, and are piped to ffmpeg as raw RGB.  Encoding uses a
two-branch palette filter in a single pass -- one branch builds an
optimal palette of at most ``colors`` entries from the actual frames
(``palettegen``, weighted towards what changes between frames), the
other maps every frame onto that palette with the chosen dither
(``paletteuse``) -- so flat scene colours stay exact instead of being
forced into a generic web palette.

GIFs grow fast, so the defaults are preview-sized: the frame rate is
capped at 15 fps and the width at 640px (aspect ratio kept) unless
asked otherwise.  The frame rate never exceeds the scene's own fps --
no invented frames -- and an explicit width may upscale, up to a
sanity limit.  ``start``/``duration`` trim a window out of the scene,
``loop`` is the NETSCAPE loop count (0 = loop forever, the default).

Everything is validated before any output is touched, and the encode
goes to a temporary file in the output folder that is moved into
place only on success, so a failed export never leaves a partial GIF
behind and never clobbers a previous one.
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .render import render_frame
from .scene import Scene

__all__ = ["GifError", "GifPlan", "GifResult", "gif_plan",
           "build_gif_command", "export_gif",
           "DEFAULT_FPS_CAP", "DEFAULT_WIDTH_CAP", "DITHERS"]

# Preview-sized defaults: a GIF is a preview, not the master.
DEFAULT_FPS_CAP = 15.0
DEFAULT_WIDTH_CAP = 640
MIN_WIDTH = 16
MAX_WIDTH = 1920
# GIF frame delays are hundredths of a second, and delays under 2cs
# are clamped by most viewers, so 50 fps is the honest ceiling.
MAX_FPS = 50.0
MIN_COLORS = 2
MAX_COLORS = 256          # one GIF palette holds at most 256 colours
MAX_LOOP = 65535          # the loop count is a 16-bit field
# Guard against accidental multi-gigabyte previews (4 minutes at the
# default 15 fps); trim or lower the fps instead.
MAX_FRAMES = 3600
DITHERS = ("none", "bayer", "floyd_steinberg", "sierra2_4a")


class GifError(ValueError):
    """Raised when GIF options are invalid or encoding fails."""


@dataclass
class GifPlan:
    """A validated GIF export: every number the encode will use."""

    width: int            # output width in pixels
    height: int           # output height (scene aspect ratio kept)
    fps: float            # effective fps (capped, never above scene)
    frames: int
    start: float          # trim window start, seconds into the scene
    duration: float       # trim window length, seconds
    loop: int             # 0 = loop forever
    colors: int           # palette size cap, 2..256
    dither: str

    @property
    def gif_duration(self) -> float:
        """Seconds the finished GIF plays for (frames / fps)."""
        return self.frames / self.fps

    def frame_time(self, index: int) -> float:
        """Scene time sampled by GIF frame ``index``."""
        return self.start + index / self.fps


@dataclass
class GifResult:
    output: Path
    width: int
    height: int
    fps: float
    frames: int
    duration: float       # seconds the GIF plays for
    start: float
    loop: int
    colors: int
    dither: str
    size_bytes: int


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise GifError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise GifError(f"{name} must be a finite number, got {value}")
    return value


def _check_int(name: str, value, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise GifError(f"{name} must be a whole number, got {value!r}")
    if not lo <= value <= hi:
        raise GifError(f"{name} must be {lo}..{hi}, got {value}")
    return value


def gif_plan(scene: Scene, fps: float | None = None,
             width: int | None = None, loop: int = 0,
             colors: int = MAX_COLORS, dither: str = "sierra2_4a",
             start: float = 0.0,
             duration: float | None = None) -> GifPlan:
    """Validate GIF options against ``scene``; pure, writes nothing.

    ``fps`` is a cap: the effective rate is the smaller of the cap
    (default :data:`DEFAULT_FPS_CAP`) and the scene's own fps.
    ``width`` defaults to the scene width capped at
    :data:`DEFAULT_WIDTH_CAP`; an explicit width may upscale.
    ``duration`` defaults to the rest of the scene from ``start``.
    """
    if scene.width <= 0 or scene.height <= 0:
        raise GifError(
            f"scene size must be positive, got {scene.width}x{scene.height}")
    if not scene.fps > 0:
        raise GifError(f"scene fps must be > 0, got {scene.fps}")
    if not scene.duration > 0:
        raise GifError(f"scene duration must be > 0, got {scene.duration}")

    if fps is None:
        effective_fps = min(float(scene.fps), DEFAULT_FPS_CAP)
    else:
        fps = _check_number("fps", fps)
        if not 0 < fps <= MAX_FPS:
            raise GifError(f"fps must be more than 0 and at most "
                           f"{MAX_FPS:g}, got {fps:g}")
        effective_fps = min(fps, float(scene.fps))

    if width is None:
        out_width = min(scene.width, DEFAULT_WIDTH_CAP)
    else:
        out_width = _check_int("width", width, MIN_WIDTH, MAX_WIDTH)
    out_height = max(1, round(scene.height * out_width / scene.width))

    loop = _check_int("loop", loop, 0, MAX_LOOP)
    colors = _check_int("colors", colors, MIN_COLORS, MAX_COLORS)
    if dither not in DITHERS:
        raise GifError(f"dither must be one of {', '.join(DITHERS)}, "
                       f"got {dither!r}")

    start = _check_number("start", start)
    if start < 0:
        raise GifError(f"start must be 0 or more, got {start:g}")
    if start >= scene.duration:
        raise GifError(f"start ({start:g}s) is at or past the end of "
                       f"the scene ({scene.duration:g}s)")
    if duration is None:
        duration = scene.duration - start
    else:
        duration = _check_number("duration", duration)
        if duration <= 0:
            raise GifError(f"duration must be more than 0, "
                           f"got {duration:g}")
        if start + duration > scene.duration + 1e-9:
            raise GifError(
                f"start + duration ({start:g}s + {duration:g}s) runs "
                f"past the end of the scene ({scene.duration:g}s); "
                f"at most {scene.duration - start:g}s is available")
        duration = min(duration, scene.duration - start)

    frames = max(1, math.floor(duration * effective_fps + 0.5))
    if frames > MAX_FRAMES:
        raise GifError(
            f"this GIF would have {frames} frames (limit {MAX_FRAMES}); "
            f"trim it with start/duration or lower the fps")

    return GifPlan(width=out_width, height=out_height,
                   fps=effective_fps, frames=frames, start=start,
                   duration=duration, loop=loop, colors=colors,
                   dither=dither)


def _fmt_fps(fps: float) -> str:
    return f"{fps:.6f}".rstrip("0").rstrip(".")


def build_gif_command(ffmpeg: str, scene: Scene, plan: GifPlan,
                      output: str | Path) -> list[str]:
    """The exact ffmpeg command for a GIF encode (pure, testable).

    Scene-sized RGB frames arrive on stdin at the plan's fps; the
    filter scales (lanczos) to the plan size, then splits: one branch
    generates the palette, the other applies it.  ``-loop`` is the
    GIF muxer's loop count (0 = forever).
    """
    filt = (f"scale={plan.width}:{plan.height}:flags=lanczos,"
            f"split[a][b];"
            f"[a]palettegen=max_colors={plan.colors}:stats_mode=diff[p];"
            f"[b][p]paletteuse=dither={plan.dither}")
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{scene.width}x{scene.height}", "-r", _fmt_fps(plan.fps),
        "-i", "-",
        "-filter_complex", filt,
        "-loop", str(plan.loop),
        "-f", "gif", str(output),
    ]


def export_gif(scene: Scene, output: str | Path,
               fps: float | None = None, width: int | None = None,
               loop: int = 0, colors: int = MAX_COLORS,
               dither: str = "sierra2_4a", start: float = 0.0,
               duration: float | None = None) -> GifResult:
    """Export ``scene`` as an animated GIF at ``output``.

    Options are validated (see :func:`gif_plan`) and ffmpeg is
    located before any output is touched; the encode itself writes a
    temporary file beside the target and moves it into place only
    when ffmpeg succeeds, so failures leave no partial GIF and keep
    any previous file intact.
    """
    plan = gif_plan(scene, fps=fps, width=width, loop=loop,
                    colors=colors, dither=dither, start=start,
                    duration=duration)
    out = Path(output)
    if out.is_dir():
        raise GifError(f"output path is a directory: {out}")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise GifError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "encode GIF")
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=out.name + ".",
                                        suffix=".tmp.gif", dir=parent)
        os.close(fd)
    except OSError as exc:
        raise GifError(f"cannot create output folder {parent}: {exc}") \
            from exc
    tmp = Path(tmp_name)
    try:
        cmd = build_gif_command(ffmpeg, scene, plan, tmp)
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE)
        try:
            assert proc.stdin is not None
            for i in range(plan.frames):
                proc.stdin.write(render_frame(scene, plan.frame_time(i)))
            proc.stdin.close()
        except (BrokenPipeError, OSError) as exc:
            proc.kill()
            proc.wait()
            raise GifError(f"ffmpeg pipe failed: {exc}") from exc
        stderr = (proc.stderr.read().decode("utf-8", "replace")
                  if proc.stderr else "")
        if proc.stderr:
            proc.stderr.close()
        if proc.wait() != 0:
            raise GifError(
                f"ffmpeg failed: {stderr.strip() or 'unknown error'}")
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise GifError(f"ffmpeg produced no output at {out}")
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return GifResult(output=out, width=plan.width, height=plan.height,
                     fps=plan.fps, frames=plan.frames,
                     duration=plan.gif_duration, start=plan.start,
                     loop=plan.loop, colors=plan.colors,
                     dither=plan.dither,
                     size_bytes=out.stat().st_size)
