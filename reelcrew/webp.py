"""Animated WebP export for one scene (standard library + ffmpeg).

An animated WebP is the modern shareable preview: it plays inline in
browsers, READMEs and chat like a GIF, but with true colour instead
of a 256-colour palette and typically a much smaller file, so this
engine exports one directly from a scene instead of asking for a
separate conversion step after rendering an MP4.

Frames come from the same rasterizer as the MP4 render
(:func:`reelcrew.render.render_frame`), sampled by time at the
export's frame rate, optionally with SRT captions burned in exactly
as the MP4 does, and are piped to ffmpeg as raw RGB for the
``libwebp_anim`` encoder.  ``quality`` (0-100, default 80) trades
file size against fidelity; ``lossless=True`` keeps every pixel
exact (quality then controls compression effort only, per libwebp;
the preset is not passed in lossless mode, because libwebp presets
reset the lossless flag and would silently make it lossy).
``preset`` picks libwebp's content tuning -- ``drawing`` (the
default) suits flat shapes and text, ``photo`` suits photographic
material, ``text`` small sharp lettering.

Because WebP compresses far better than GIF, the defaults are less
stingy: the frame rate is capped at 24 fps and the width at 960px
(aspect ratio kept) unless asked otherwise.  The frame rate never
exceeds the scene's own fps -- no invented frames -- and an explicit
width may upscale, up to a sanity limit.  ``start``/``duration`` trim
a window out of the scene, ``loop`` is the animation loop count
(0 = loop forever, the default).

Everything is validated before any output is touched, and the encode
goes to a temporary file in the output folder that is moved into
place only on success, so a failed export never leaves a partial
WebP behind and never clobbers a previous one.
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .captions import CaptionTrack, draw_captions, validate_captions
from .render import render_frame
from .scene import Scene

__all__ = ["WebpError", "WebpPlan", "WebpResult", "webp_plan",
           "build_webp_command", "export_webp",
           "DEFAULT_FPS_CAP", "DEFAULT_WIDTH_CAP", "DEFAULT_QUALITY",
           "PRESETS"]

# Preview defaults: WebP is small enough to afford more than a GIF.
DEFAULT_FPS_CAP = 24.0
DEFAULT_WIDTH_CAP = 960
MIN_WIDTH = 16
MAX_WIDTH = 1920
# WebP frame durations are whole milliseconds, but past 60 fps a
# preview gains nothing and only grows; 60 is the honest ceiling.
MAX_FPS = 60.0
DEFAULT_QUALITY = 80
MIN_QUALITY = 0
MAX_QUALITY = 100
MAX_LOOP = 65535          # the ANIM loop count is a 16-bit field
# Guard against accidental multi-gigabyte previews (2.5 minutes at
# the default 24 fps); trim or lower the fps instead.
MAX_FRAMES = 3600
PRESETS = ("none", "default", "picture", "photo", "drawing",
           "icon", "text")
DEFAULT_PRESET = "drawing"


class WebpError(ValueError):
    """Raised when WebP options are invalid or encoding fails."""


@dataclass
class WebpPlan:
    """A validated WebP export: every number the encode will use."""

    width: int            # output width in pixels
    height: int           # output height (scene aspect ratio kept)
    fps: float            # effective fps (capped, never above scene)
    frames: int
    start: float          # trim window start, seconds into the scene
    duration: float       # trim window length, seconds
    loop: int             # 0 = loop forever
    quality: int          # 0..100
    lossless: bool
    preset: str
    captions: CaptionTrack | None = None

    @property
    def webp_duration(self) -> float:
        """Seconds the finished animation plays for (frames / fps)."""
        return self.frames / self.fps

    def frame_time(self, index: int) -> float:
        """Scene time sampled by animation frame ``index``."""
        return self.start + index / self.fps


@dataclass
class WebpResult:
    output: Path
    width: int
    height: int
    fps: float
    frames: int
    duration: float       # seconds the animation plays for
    start: float
    loop: int
    quality: int
    lossless: bool
    preset: str
    size_bytes: int
    captions: CaptionTrack | None = None


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WebpError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise WebpError(f"{name} must be a finite number, got {value}")
    return value


def _check_int(name: str, value, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise WebpError(f"{name} must be a whole number, got {value!r}")
    if not lo <= value <= hi:
        raise WebpError(f"{name} must be {lo}..{hi}, got {value}")
    return value


def webp_plan(scene: Scene, fps: float | None = None,
              width: int | None = None, loop: int = 0,
              quality: int = DEFAULT_QUALITY, lossless: bool = False,
              preset: str = DEFAULT_PRESET,
              start: float = 0.0, duration: float | None = None,
              captions: CaptionTrack | None = None) -> WebpPlan:
    """Validate WebP options against ``scene``; pure, writes nothing.

    ``fps`` is a cap: the effective rate is the smaller of the cap
    (default :data:`DEFAULT_FPS_CAP`) and the scene's own fps.
    ``width`` defaults to the scene width capped at
    :data:`DEFAULT_WIDTH_CAP`; an explicit width may upscale.
    ``duration`` defaults to the rest of the scene from ``start``.
    ``captions``, when given, are validated against the whole scene
    (a cue past the scene end is an error, as in the MP4 render).
    """
    if scene.width <= 0 or scene.height <= 0:
        raise WebpError(
            f"scene size must be positive, got {scene.width}x{scene.height}")
    if not scene.fps > 0:
        raise WebpError(f"scene fps must be > 0, got {scene.fps}")
    if not scene.duration > 0:
        raise WebpError(f"scene duration must be > 0, got {scene.duration}")

    if fps is None:
        effective_fps = min(float(scene.fps), DEFAULT_FPS_CAP)
    else:
        fps = _check_number("fps", fps)
        if not 0 < fps <= MAX_FPS:
            raise WebpError(f"fps must be more than 0 and at most "
                            f"{MAX_FPS:g}, got {fps:g}")
        effective_fps = min(fps, float(scene.fps))

    if width is None:
        out_width = min(scene.width, DEFAULT_WIDTH_CAP)
    else:
        out_width = _check_int("width", width, MIN_WIDTH, MAX_WIDTH)
    out_height = max(1, round(scene.height * out_width / scene.width))

    loop = _check_int("loop", loop, 0, MAX_LOOP)
    quality = _check_int("quality", quality, MIN_QUALITY, MAX_QUALITY)
    if not isinstance(lossless, bool):
        raise WebpError(f"lossless must be True or False, got {lossless!r}")
    if preset not in PRESETS:
        raise WebpError(f"preset must be one of {', '.join(PRESETS)}, "
                        f"got {preset!r}")

    start = _check_number("start", start)
    if start < 0:
        raise WebpError(f"start must be 0 or more, got {start:g}")
    if start >= scene.duration:
        raise WebpError(f"start ({start:g}s) is at or past the end of "
                        f"the scene ({scene.duration:g}s)")
    if duration is None:
        duration = scene.duration - start
    else:
        duration = _check_number("duration", duration)
        if duration <= 0:
            raise WebpError(f"duration must be more than 0, "
                            f"got {duration:g}")
        if start + duration > scene.duration + 1e-9:
            raise WebpError(
                f"start + duration ({start:g}s + {duration:g}s) runs "
                f"past the end of the scene ({scene.duration:g}s); "
                f"at most {scene.duration - start:g}s is available")
        duration = min(duration, scene.duration - start)

    frames = max(1, math.floor(duration * effective_fps + 0.5))
    if frames > MAX_FRAMES:
        raise WebpError(
            f"this WebP would have {frames} frames (limit {MAX_FRAMES}); "
            f"trim it with start/duration or lower the fps")

    if captions is not None:
        validate_captions(captions, scene.frame_count / scene.fps,
                          width=scene.width, height=scene.height,
                          fps=scene.fps)

    return WebpPlan(width=out_width, height=out_height,
                    fps=effective_fps, frames=frames, start=start,
                    duration=duration, loop=loop, quality=quality,
                    lossless=lossless, preset=preset,
                    captions=captions)


def _fmt_fps(fps: float) -> str:
    return f"{fps:.6f}".rstrip("0").rstrip(".")


def build_webp_command(ffmpeg: str, scene: Scene, plan: WebpPlan,
                       output: str | Path) -> list[str]:
    """The exact ffmpeg command for a WebP encode (pure, testable).

    Scene-sized RGB frames arrive on stdin at the plan's fps and are
    scaled (lanczos) to the plan size; ``libwebp_anim`` encodes the
    animation and ``-loop`` is the WebP muxer's loop count
    (0 = forever).
    """
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{scene.width}x{scene.height}", "-r", _fmt_fps(plan.fps),
        "-i", "-",
        "-vf", f"scale={plan.width}:{plan.height}:flags=lanczos",
        "-c:v", "libwebp_anim",
        "-quality", str(plan.quality),
        "-lossless", "1" if plan.lossless else "0",
    ]
    if not plan.lossless:
        # A libwebp preset resets lossless to 0, so passing one here
        # would silently turn a lossless export lossy.
        cmd += ["-preset", plan.preset]
    cmd += ["-loop", str(plan.loop), "-f", "webp", str(output)]
    return cmd


def export_webp(scene: Scene, output: str | Path,
                fps: float | None = None, width: int | None = None,
                loop: int = 0, quality: int = DEFAULT_QUALITY,
                lossless: bool = False, preset: str = DEFAULT_PRESET,
                start: float = 0.0, duration: float | None = None,
                captions: CaptionTrack | None = None) -> WebpResult:
    """Export ``scene`` as an animated WebP at ``output``.

    Options are validated (see :func:`webp_plan`) and ffmpeg is
    located before any output is touched; the encode itself writes a
    temporary file beside the target and moves it into place only
    when ffmpeg succeeds, so failures leave no partial WebP and keep
    any previous file intact.
    """
    plan = webp_plan(scene, fps=fps, width=width, loop=loop,
                     quality=quality, lossless=lossless, preset=preset,
                     start=start, duration=duration, captions=captions)
    out = Path(output)
    if out.is_dir():
        raise WebpError(f"output path is a directory: {out}")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise WebpError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "encode WebP")
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=out.name + ".",
                                        suffix=".tmp.webp", dir=parent)
        os.close(fd)
    except OSError as exc:
        raise WebpError(f"cannot create output folder {parent}: {exc}") \
            from exc
    tmp = Path(tmp_name)
    try:
        cmd = build_webp_command(ffmpeg, scene, plan, tmp)
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE)
        try:
            assert proc.stdin is not None
            for i in range(plan.frames):
                t = plan.frame_time(i)
                frame = render_frame(scene, t)
                if plan.captions is not None:
                    index = min(int(t * scene.fps),
                                scene.frame_count - 1)
                    frame = draw_captions(frame, scene.width,
                                          scene.height, plan.captions,
                                          index, scene.fps)
                proc.stdin.write(frame)
            proc.stdin.close()
        except (BrokenPipeError, OSError) as exc:
            proc.kill()
            proc.wait()
            raise WebpError(f"ffmpeg pipe failed: {exc}") from exc
        stderr = (proc.stderr.read().decode("utf-8", "replace")
                  if proc.stderr else "")
        if proc.stderr:
            proc.stderr.close()
        if proc.wait() != 0:
            raise WebpError(
                f"ffmpeg failed: {stderr.strip() or 'unknown error'}")
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise WebpError(f"ffmpeg produced no output at {out}")
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return WebpResult(output=out, width=plan.width, height=plan.height,
                      fps=plan.fps, frames=plan.frames,
                      duration=plan.webp_duration, start=plan.start,
                      loop=plan.loop, quality=plan.quality,
                      lossless=plan.lossless, preset=plan.preset,
                      size_bytes=out.stat().st_size,
                      captions=plan.captions)
