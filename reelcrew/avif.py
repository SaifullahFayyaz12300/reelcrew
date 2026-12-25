"""Animated AVIF export for one scene (standard library + ffmpeg).

An animated AVIF is the smallest inline preview this engine can
make: AV1 compression in an image container, so it plays in modern
browsers like a GIF or WebP but typically far smaller than either
at the same quality, with true colour instead of a 256-colour
palette.  The trade-off is encode time -- AV1 is slow to encode --
so ``speed`` (libaom's ``cpu-used``, 0-8, default 6) is exposed:
higher is faster and a little larger, lower squeezes harder.
``crf`` (0-63, default 32) is the constant-quality target: lower
is sharper and larger, and 0 is lossless.

Frames come from the same rasterizer as the MP4 render
(:func:`reelcrew.render.render_frame`), sampled by time at the
export's frame rate, optionally with SRT captions burned in exactly
as the MP4 does, and are piped to ffmpeg as raw RGB for the
``libaom-av1`` encoder and the AVIF muxer.  Colour is kept at full
chroma resolution (``yuv444p``): scenes are flat shapes and text,
where chroma subsampling would smear coloured edges, and 4:4:4 also
keeps odd output sizes legal.  Because AVIF compresses so well,
the defaults match WebP's: frame rate capped at 24 fps, width at
960px (aspect ratio kept).  The frame rate never exceeds the
scene's own fps -- no invented frames -- and an explicit width may
upscale, up to a sanity limit.  ``start``/``duration`` trim a
window out of the scene, ``loop`` is the animation loop count
(0 = loop forever, the default; N loops N more times after the
first play, as in the other preview exports).

Everything is validated before any output is touched, and the
encode goes to a temporary file in the output folder that is moved
into place only on success, so a failed export never leaves a
partial AVIF behind and never clobbers a previous one.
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

__all__ = ["AvifError", "AvifPlan", "AvifResult", "avif_plan",
           "build_avif_command", "export_avif",
           "DEFAULT_FPS_CAP", "DEFAULT_WIDTH_CAP",
           "DEFAULT_CRF", "DEFAULT_SPEED"]

# Preview defaults: AVIF is small enough to afford WebP-sized caps.
DEFAULT_FPS_CAP = 24.0
DEFAULT_WIDTH_CAP = 960
MIN_WIDTH = 16
MAX_WIDTH = 1920
# AVIF frame times are exact, but past 60 fps a preview gains
# nothing and only grows; 60 is the honest ceiling.
MAX_FPS = 60.0
DEFAULT_CRF = 32
MIN_CRF = 0               # lossless
MAX_CRF = 63              # libaom constant-quality range
DEFAULT_SPEED = 6
MIN_SPEED = 0             # slowest, smallest
MAX_SPEED = 8             # fastest (libaom cpu-used range)
MAX_LOOP = 65535          # same ceiling as the other previews
# Guard against accidental multi-gigabyte previews (2.5 minutes at
# the default 24 fps); trim or lower the fps instead.
MAX_FRAMES = 3600


class AvifError(ValueError):
    """Raised when AVIF options are invalid or encoding fails."""


@dataclass
class AvifPlan:
    """A validated AVIF export: every number the encode will use."""

    width: int            # output width in pixels
    height: int           # output height (scene aspect ratio kept)
    fps: float            # effective fps (capped, never above scene)
    frames: int
    start: float          # trim window start, seconds into the scene
    duration: float       # trim window length, seconds
    loop: int             # 0 = loop forever; N = N extra plays
    crf: int              # 0..63, lower is sharper, 0 is lossless
    speed: int            # libaom cpu-used 0..8, higher is faster
    captions: CaptionTrack | None = None

    @property
    def avif_duration(self) -> float:
        """Seconds the finished animation plays for (frames / fps)."""
        return self.frames / self.fps

    def frame_time(self, index: int) -> float:
        """Scene time sampled by animation frame ``index``."""
        return self.start + index / self.fps


@dataclass
class AvifResult:
    output: Path
    width: int
    height: int
    fps: float
    frames: int
    duration: float       # seconds the animation plays for
    start: float
    loop: int
    crf: int
    speed: int
    size_bytes: int
    captions: CaptionTrack | None = None

    def to_dict(self) -> dict:
        return {
            "ok": True,
            "output": str(self.output),
            "format": "avif",
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "frames": self.frames,
            "duration": self.duration,
            "start": self.start,
            "loop": self.loop,
            "crf": self.crf,
            "speed": self.speed,
            "size_bytes": self.size_bytes,
            "captions": (len(self.captions.cues)
                         if self.captions is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AvifError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise AvifError(f"{name} must be a finite number, got {value}")
    return value


def _check_int(name: str, value, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AvifError(f"{name} must be a whole number, got {value!r}")
    if not lo <= value <= hi:
        raise AvifError(f"{name} must be {lo}..{hi}, got {value}")
    return value


def avif_plan(scene: Scene, fps: float | None = None,
              width: int | None = None, loop: int = 0,
              crf: int = DEFAULT_CRF, speed: int = DEFAULT_SPEED,
              start: float = 0.0, duration: float | None = None,
              captions: CaptionTrack | None = None) -> AvifPlan:
    """Validate AVIF options against ``scene``; pure, writes nothing.

    ``fps`` is a cap: the effective rate is the smaller of the cap
    (default :data:`DEFAULT_FPS_CAP`) and the scene's own fps.
    ``width`` defaults to the scene width capped at
    :data:`DEFAULT_WIDTH_CAP`; an explicit width may upscale.
    ``duration`` defaults to the rest of the scene from ``start``.
    ``captions``, when given, are validated against the whole scene
    (a cue past the scene end is an error, as in the MP4 render).
    """
    if scene.width <= 0 or scene.height <= 0:
        raise AvifError(
            f"scene size must be positive, got {scene.width}x{scene.height}")
    if not scene.fps > 0:
        raise AvifError(f"scene fps must be > 0, got {scene.fps}")
    if not scene.duration > 0:
        raise AvifError(f"scene duration must be > 0, got {scene.duration}")

    if fps is None:
        effective_fps = min(float(scene.fps), DEFAULT_FPS_CAP)
    else:
        fps = _check_number("fps", fps)
        if not 0 < fps <= MAX_FPS:
            raise AvifError(f"fps must be more than 0 and at most "
                            f"{MAX_FPS:g}, got {fps:g}")
        effective_fps = min(fps, float(scene.fps))

    if width is None:
        out_width = min(scene.width, DEFAULT_WIDTH_CAP)
    else:
        out_width = _check_int("width", width, MIN_WIDTH, MAX_WIDTH)
    out_height = max(1, round(scene.height * out_width / scene.width))

    loop = _check_int("loop", loop, 0, MAX_LOOP)
    crf = _check_int("crf", crf, MIN_CRF, MAX_CRF)
    speed = _check_int("speed", speed, MIN_SPEED, MAX_SPEED)

    start = _check_number("start", start)
    if start < 0:
        raise AvifError(f"start must be 0 or more, got {start:g}")
    if start >= scene.duration:
        raise AvifError(f"start ({start:g}s) is at or past the end of "
                        f"the scene ({scene.duration:g}s)")
    if duration is None:
        duration = scene.duration - start
    else:
        duration = _check_number("duration", duration)
        if duration <= 0:
            raise AvifError(f"duration must be more than 0, "
                            f"got {duration:g}")
        if start + duration > scene.duration + 1e-9:
            raise AvifError(
                f"start + duration ({start:g}s + {duration:g}s) runs "
                f"past the end of the scene ({scene.duration:g}s); "
                f"at most {scene.duration - start:g}s is available")
        duration = min(duration, scene.duration - start)

    frames = max(1, math.floor(duration * effective_fps + 0.5))
    if frames > MAX_FRAMES:
        raise AvifError(
            f"this AVIF would have {frames} frames (limit {MAX_FRAMES}); "
            f"trim it with start/duration or lower the fps")

    if captions is not None:
        validate_captions(captions, scene.frame_count / scene.fps,
                          width=scene.width, height=scene.height,
                          fps=scene.fps)

    return AvifPlan(width=out_width, height=out_height,
                    fps=effective_fps, frames=frames, start=start,
                    duration=duration, loop=loop, crf=crf,
                    speed=speed, captions=captions)


def _fmt_fps(fps: float) -> str:
    return f"{fps:.6f}".rstrip("0").rstrip(".")


def build_avif_command(ffmpeg: str, scene: Scene, plan: AvifPlan,
                       output: str | Path) -> list[str]:
    """The exact ffmpeg command for an AVIF encode (pure, testable).

    Scene-sized RGB frames arrive on stdin at the plan's fps and are
    scaled (lanczos) to the plan size; ``libaom-av1`` encodes at
    constant quality (``-crf`` with ``-b:v 0``, without which libaom
    would treat the CRF as a bitrate cap instead) at the plan's
    ``-cpu-used`` speed, full-chroma ``yuv444p`` so flat colour and
    text edges stay crisp, and the AVIF muxer's ``-loop`` is the
    animation loop count (0 = forever).
    """
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{scene.width}x{scene.height}", "-r", _fmt_fps(plan.fps),
        "-i", "-",
        "-vf", f"scale={plan.width}:{plan.height}:flags=lanczos",
        "-c:v", "libaom-av1",
        "-crf", str(plan.crf), "-b:v", "0",
        "-cpu-used", str(plan.speed),
        "-row-mt", "1",
        "-pix_fmt", "yuv444p",
        "-loop", str(plan.loop),
        "-f", "avif", str(output),
    ]


def export_avif(scene: Scene, output: str | Path,
                fps: float | None = None, width: int | None = None,
                loop: int = 0, crf: int = DEFAULT_CRF,
                speed: int = DEFAULT_SPEED,
                start: float = 0.0, duration: float | None = None,
                captions: CaptionTrack | None = None) -> AvifResult:
    """Export ``scene`` as an animated AVIF at ``output``.

    Options are validated (see :func:`avif_plan`) and ffmpeg is
    located before any output is touched; the encode itself writes a
    temporary file beside the target and moves it into place only
    when ffmpeg succeeds, so failures leave no partial AVIF and keep
    any previous file intact.
    """
    plan = avif_plan(scene, fps=fps, width=width, loop=loop, crf=crf,
                     speed=speed, start=start, duration=duration,
                     captions=captions)
    out = Path(output)
    if out.is_dir():
        raise AvifError(f"output path is a directory: {out}")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise AvifError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg with "
            "the libaom-av1 encoder to encode AVIF")
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=out.name + ".",
                                        suffix=".tmp.avif", dir=parent)
        os.close(fd)
    except OSError as exc:
        raise AvifError(f"cannot create output folder {parent}: {exc}") \
            from exc
    tmp = Path(tmp_name)
    try:
        cmd = build_avif_command(ffmpeg, scene, plan, tmp)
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
            raise AvifError(f"ffmpeg pipe failed: {exc}") from exc
        stderr = (proc.stderr.read().decode("utf-8", "replace")
                  if proc.stderr else "")
        if proc.stderr:
            proc.stderr.close()
        if proc.wait() != 0:
            raise AvifError(
                f"ffmpeg failed: {stderr.strip() or 'unknown error'}")
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise AvifError(f"ffmpeg produced no output at {out}")
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return AvifResult(output=out, width=plan.width, height=plan.height,
                      fps=plan.fps, frames=plan.frames,
                      duration=plan.avif_duration, start=plan.start,
                      loop=plan.loop, crf=plan.crf, speed=plan.speed,
                      size_bytes=out.stat().st_size,
                      captions=plan.captions)
