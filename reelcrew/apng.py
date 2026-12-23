"""Animated PNG (APNG) export for one scene (stdlib + ffmpeg).

An APNG is the lossless inline preview: it plays in browsers and
chat like a GIF, but every frame is a true-colour PNG -- no
256-colour palette, no lossy artefacts -- and viewers that do not
animate it still show the first frame as an ordinary PNG.  The
trade-off is size: each frame is PNG-compressed, so files grow much
faster than WebP, which is why the defaults here are GIF-sized
(frame rate capped at 15 fps, width at 640px, aspect ratio kept)
rather than WebP-sized.  ``compression`` (0-9, default 6) is the
zlib effort per frame: higher is smaller and slower, and never
changes a pixel -- APNG is always lossless.

Frames come from the same rasterizer as the MP4 render
(:func:`reelcrew.render.render_frame`), sampled by time at the
export's frame rate, optionally with SRT captions burned in exactly
as the MP4 does, and are piped to ffmpeg as raw RGB for its ``apng``
encoder.  The frame rate never exceeds the scene's own fps -- no
invented frames -- and an explicit width may upscale, up to a sanity
limit.  ``start``/``duration`` trim a window out of the scene.

``loop`` keeps the same meaning as the GIF and WebP exports: 0 loops
forever (the default) and N loops N more times after the first
play.  APNG itself stores a *play* count (the ``acTL`` chunk's
``num_plays``: 0 = forever, 1 = play once, N = play N times), so a
loop of N >= 1 is written as N + 1 plays; the largest loop is
therefore 65534, one under the 16-bit play-count ceiling.

Everything is validated before any output is touched, and the encode
goes to a temporary file in the output folder that is moved into
place only on success, so a failed export never leaves a partial
APNG behind and never clobbers a previous one.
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

__all__ = ["ApngError", "ApngPlan", "ApngResult", "apng_plan",
           "build_apng_command", "export_apng",
           "DEFAULT_FPS_CAP", "DEFAULT_WIDTH_CAP",
           "DEFAULT_COMPRESSION"]

# Preview defaults: lossless PNG frames are big, so cap like a GIF.
DEFAULT_FPS_CAP = 15.0
DEFAULT_WIDTH_CAP = 640
MIN_WIDTH = 16
MAX_WIDTH = 1920
# Frame delays are exact rationals in APNG, but past 60 fps a
# preview gains nothing and only grows; 60 is the honest ceiling.
MAX_FPS = 60.0
DEFAULT_COMPRESSION = 6
MIN_COMPRESSION = 0
MAX_COMPRESSION = 9       # zlib effort levels
# num_plays is a 16-bit field and loop N is stored as N + 1 plays.
MAX_LOOP = 65534
# Guard against accidental multi-gigabyte previews (4 minutes at
# the default 15 fps); trim or lower the fps instead.
MAX_FRAMES = 3600


class ApngError(ValueError):
    """Raised when APNG options are invalid or encoding fails."""


@dataclass
class ApngPlan:
    """A validated APNG export: every number the encode will use."""

    width: int            # output width in pixels
    height: int           # output height (scene aspect ratio kept)
    fps: float            # effective fps (capped, never above scene)
    frames: int
    start: float          # trim window start, seconds into the scene
    duration: float       # trim window length, seconds
    loop: int             # 0 = loop forever; N = N extra plays
    compression: int      # zlib effort 0..9 (lossless either way)
    captions: CaptionTrack | None = None

    @property
    def plays(self) -> int:
        """The acTL play count: 0 = forever, else first play + loops."""
        return 0 if self.loop == 0 else self.loop + 1

    @property
    def apng_duration(self) -> float:
        """Seconds the finished animation plays for (frames / fps)."""
        return self.frames / self.fps

    def frame_time(self, index: int) -> float:
        """Scene time sampled by animation frame ``index``."""
        return self.start + index / self.fps


@dataclass
class ApngResult:
    output: Path
    width: int
    height: int
    fps: float
    frames: int
    duration: float       # seconds the animation plays for
    start: float
    loop: int
    plays: int            # acTL play count actually written
    compression: int
    size_bytes: int
    captions: CaptionTrack | None = None


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ApngError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise ApngError(f"{name} must be a finite number, got {value}")
    return value


def _check_int(name: str, value, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApngError(f"{name} must be a whole number, got {value!r}")
    if not lo <= value <= hi:
        raise ApngError(f"{name} must be {lo}..{hi}, got {value}")
    return value


def apng_plan(scene: Scene, fps: float | None = None,
              width: int | None = None, loop: int = 0,
              compression: int = DEFAULT_COMPRESSION,
              start: float = 0.0, duration: float | None = None,
              captions: CaptionTrack | None = None) -> ApngPlan:
    """Validate APNG options against ``scene``; pure, writes nothing.

    ``fps`` is a cap: the effective rate is the smaller of the cap
    (default :data:`DEFAULT_FPS_CAP`) and the scene's own fps.
    ``width`` defaults to the scene width capped at
    :data:`DEFAULT_WIDTH_CAP`; an explicit width may upscale.
    ``duration`` defaults to the rest of the scene from ``start``.
    ``captions``, when given, are validated against the whole scene
    (a cue past the scene end is an error, as in the MP4 render).
    """
    if scene.width <= 0 or scene.height <= 0:
        raise ApngError(
            f"scene size must be positive, got {scene.width}x{scene.height}")
    if not scene.fps > 0:
        raise ApngError(f"scene fps must be > 0, got {scene.fps}")
    if not scene.duration > 0:
        raise ApngError(f"scene duration must be > 0, got {scene.duration}")

    if fps is None:
        effective_fps = min(float(scene.fps), DEFAULT_FPS_CAP)
    else:
        fps = _check_number("fps", fps)
        if not 0 < fps <= MAX_FPS:
            raise ApngError(f"fps must be more than 0 and at most "
                            f"{MAX_FPS:g}, got {fps:g}")
        effective_fps = min(fps, float(scene.fps))

    if width is None:
        out_width = min(scene.width, DEFAULT_WIDTH_CAP)
    else:
        out_width = _check_int("width", width, MIN_WIDTH, MAX_WIDTH)
    out_height = max(1, round(scene.height * out_width / scene.width))

    loop = _check_int("loop", loop, 0, MAX_LOOP)
    compression = _check_int("compression", compression,
                             MIN_COMPRESSION, MAX_COMPRESSION)

    start = _check_number("start", start)
    if start < 0:
        raise ApngError(f"start must be 0 or more, got {start:g}")
    if start >= scene.duration:
        raise ApngError(f"start ({start:g}s) is at or past the end of "
                        f"the scene ({scene.duration:g}s)")
    if duration is None:
        duration = scene.duration - start
    else:
        duration = _check_number("duration", duration)
        if duration <= 0:
            raise ApngError(f"duration must be more than 0, "
                            f"got {duration:g}")
        if start + duration > scene.duration + 1e-9:
            raise ApngError(
                f"start + duration ({start:g}s + {duration:g}s) runs "
                f"past the end of the scene ({scene.duration:g}s); "
                f"at most {scene.duration - start:g}s is available")
        duration = min(duration, scene.duration - start)

    frames = max(1, math.floor(duration * effective_fps + 0.5))
    if frames > MAX_FRAMES:
        raise ApngError(
            f"this APNG would have {frames} frames (limit {MAX_FRAMES}); "
            f"trim it with start/duration or lower the fps")

    if captions is not None:
        validate_captions(captions, scene.frame_count / scene.fps,
                          width=scene.width, height=scene.height,
                          fps=scene.fps)

    return ApngPlan(width=out_width, height=out_height,
                    fps=effective_fps, frames=frames, start=start,
                    duration=duration, loop=loop,
                    compression=compression, captions=captions)


def _fmt_fps(fps: float) -> str:
    return f"{fps:.6f}".rstrip("0").rstrip(".")


def build_apng_command(ffmpeg: str, scene: Scene, plan: ApngPlan,
                       output: str | Path) -> list[str]:
    """The exact ffmpeg command for an APNG encode (pure, testable).

    Scene-sized RGB frames arrive on stdin at the plan's fps and are
    scaled (lanczos) to the plan size; ffmpeg's ``apng`` encoder
    writes the animation and the muxer's ``-plays`` is the acTL play
    count (0 = forever, N + 1 for a loop of N; see :attr:`ApngPlan.plays`).
    """
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{scene.width}x{scene.height}", "-r", _fmt_fps(plan.fps),
        "-i", "-",
        "-vf", f"scale={plan.width}:{plan.height}:flags=lanczos",
        "-c:v", "apng",
        "-compression_level", str(plan.compression),
        "-plays", str(plan.plays),
        "-f", "apng", str(output),
    ]


def export_apng(scene: Scene, output: str | Path,
                fps: float | None = None, width: int | None = None,
                loop: int = 0,
                compression: int = DEFAULT_COMPRESSION,
                start: float = 0.0, duration: float | None = None,
                captions: CaptionTrack | None = None) -> ApngResult:
    """Export ``scene`` as an animated PNG at ``output``.

    Options are validated (see :func:`apng_plan`) and ffmpeg is
    located before any output is touched; the encode itself writes a
    temporary file beside the target and moves it into place only
    when ffmpeg succeeds, so failures leave no partial APNG and keep
    any previous file intact.
    """
    plan = apng_plan(scene, fps=fps, width=width, loop=loop,
                     compression=compression, start=start,
                     duration=duration, captions=captions)
    out = Path(output)
    if out.is_dir():
        raise ApngError(f"output path is a directory: {out}")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ApngError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "encode APNG")
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=out.name + ".",
                                        suffix=".tmp.apng", dir=parent)
        os.close(fd)
    except OSError as exc:
        raise ApngError(f"cannot create output folder {parent}: {exc}") \
            from exc
    tmp = Path(tmp_name)
    try:
        cmd = build_apng_command(ffmpeg, scene, plan, tmp)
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
            raise ApngError(f"ffmpeg pipe failed: {exc}") from exc
        stderr = (proc.stderr.read().decode("utf-8", "replace")
                  if proc.stderr else "")
        if proc.stderr:
            proc.stderr.close()
        if proc.wait() != 0:
            raise ApngError(
                f"ffmpeg failed: {stderr.strip() or 'unknown error'}")
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise ApngError(f"ffmpeg produced no output at {out}")
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return ApngResult(output=out, width=plan.width, height=plan.height,
                      fps=plan.fps, frames=plan.frames,
                      duration=plan.apng_duration, start=plan.start,
                      loop=plan.loop, plays=plan.plays,
                      compression=plan.compression,
                      size_bytes=out.stat().st_size,
                      captions=plan.captions)
