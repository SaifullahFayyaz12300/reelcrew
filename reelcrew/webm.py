"""WebM export for one scene (standard library + ffmpeg).

MP4 (H.264/AAC) is the universal film file; WebM (VP9, with Opus
audio when a track is given) is the open web-native one -- it
plays directly in browsers with no plugin and typically comes out
smaller than the MP4 at the same quality, which makes it the
natural file for embedding a scene in a page.  Unlike the looping
image previews (GIF/WebP/APNG/AVIF/SVG) a WebM is a film: it can
carry the scene's audio track and burned-in captions, exactly as
the MP4 render does, and it keeps the scene's own frame rate and
size by default instead of preview caps.

Frames come from the same rasterizer as the MP4 render
(:func:`reelcrew.render.render_frame`), sampled by time at the
export's frame rate -- ``fps`` is a cap, never above the scene's
own rate, so no frames are invented.  ``width`` rescales keeping
the aspect ratio and may upscale; both output dimensions are
rounded down to even numbers because VP9 in ``yuv420p`` (the pixel
format browsers expect) requires them.  ``start``/``duration``
trim a window out of the scene.  ``crf`` (0-63, default 31) is
the constant-quality target: lower is sharper and larger;
``lossless`` encodes every pixel exactly instead.  ``speed`` is
libvpx's ``cpu-used`` (0-8, default 4): higher is faster and a
little larger.  An optional audio track is fitted to the exported
window (trimmed, padded with silence or looped, volume and fades
applied -- see :mod:`reelcrew.audio`) and encoded as Opus at
``audio_bitrate`` kbit/s; without one the WebM is silent.

Everything is validated before any output is touched, and the
encode goes to a temporary file in the output folder that is
moved into place only on success, so a failed export never leaves
a partial WebM behind and never clobbers a previous one.
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .audio import AudioTrack, audio_filter, audio_input_args, validate_audio
from .captions import CaptionTrack, draw_captions, validate_captions
from .render import render_frame
from .scene import Scene

__all__ = ["WebmError", "WebmPlan", "WebmResult", "webm_plan",
           "build_webm_command", "export_webm",
           "DEFAULT_CRF", "DEFAULT_SPEED", "DEFAULT_AUDIO_BITRATE"]

MIN_WIDTH = 16
MAX_WIDTH = 3840
# Past 60 fps a film gains nothing and only grows; 60 is the ceiling.
MAX_FPS = 60.0
DEFAULT_CRF = 31
MIN_CRF = 0               # with -lossless, exact pixels
MAX_CRF = 63              # libvpx constant-quality range
DEFAULT_SPEED = 4
MIN_SPEED = 0             # slowest, smallest
MAX_SPEED = 8             # fastest (libvpx cpu-used, good deadline)
DEFAULT_AUDIO_BITRATE = 128   # kbit/s, Opus
MIN_AUDIO_BITRATE = 32
MAX_AUDIO_BITRATE = 320
# Guard against accidental enormous encodes (12.5 minutes at 24 fps);
# trim or lower the fps instead.
MAX_FRAMES = 18000


class WebmError(ValueError):
    """Raised when WebM options are invalid or encoding fails."""


@dataclass
class WebmPlan:
    """A validated WebM export: every number the encode will use."""

    width: int            # output width in pixels (even, yuv420p)
    height: int           # output height (even, aspect ratio kept)
    fps: float            # effective fps (capped, never above scene)
    frames: int
    start: float          # trim window start, seconds into the scene
    duration: float       # trim window length, seconds
    crf: int              # 0..63, lower is sharper
    lossless: bool
    speed: int            # libvpx cpu-used 0..8, higher is faster
    audio_bitrate: int    # Opus kbit/s (only used with audio)
    audio: AudioTrack | None = None
    captions: CaptionTrack | None = None

    @property
    def webm_duration(self) -> float:
        """Seconds the finished film plays for (frames / fps)."""
        return self.frames / self.fps

    def frame_time(self, index: int) -> float:
        """Scene time sampled by film frame ``index``."""
        return self.start + index / self.fps


@dataclass
class WebmResult:
    output: Path
    width: int
    height: int
    fps: float
    frames: int
    duration: float       # seconds the film plays for
    start: float
    crf: int
    lossless: bool
    speed: int
    size_bytes: int
    audio: AudioTrack | None = None
    audio_bitrate: int = DEFAULT_AUDIO_BITRATE
    captions: CaptionTrack | None = None

    def to_dict(self) -> dict:
        return {
            "ok": True,
            "output": str(self.output),
            "format": "webm",
            "codec": "vp9",
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "frames": self.frames,
            "duration": self.duration,
            "start": self.start,
            "crf": self.crf,
            "lossless": self.lossless,
            "speed": self.speed,
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
            "audio_bitrate": (self.audio_bitrate
                              if self.audio is not None else None),
            "captions": (len(self.captions.cues)
                         if self.captions is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WebmError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise WebmError(f"{name} must be a finite number, got {value}")
    return value


def _check_int(name: str, value, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise WebmError(f"{name} must be a whole number, got {value!r}")
    if not lo <= value <= hi:
        raise WebmError(f"{name} must be {lo}..{hi}, got {value}")
    return value


def _even(value: float) -> int:
    """Largest even integer not above ``value``, at least 2.

    yuv420p needs even sizes; rounding down never upscales past
    the size that was asked for.
    """
    return max(2, int(value) // 2 * 2)


def webm_plan(scene: Scene, fps: float | None = None,
              width: int | None = None, crf: int | None = None,
              lossless: bool = False, speed: int = DEFAULT_SPEED,
              start: float = 0.0, duration: float | None = None,
              audio: AudioTrack | None = None,
              audio_bitrate: int = DEFAULT_AUDIO_BITRATE,
              captions: CaptionTrack | None = None) -> WebmPlan:
    """Validate WebM options against ``scene``; pure, writes nothing.

    ``fps`` is a cap: the effective rate is the smaller of the cap
    (default: the scene's own fps, film-exact) and the scene's own
    fps.  ``width`` defaults to the scene width; an explicit width
    may upscale.  Both output dimensions are rounded down to even.
    ``crf`` defaults to :data:`DEFAULT_CRF`; ``lossless`` forces
    exact pixels and cannot be combined with an explicit ``crf``.
    ``duration`` defaults to the rest of the scene from ``start``.
    ``audio``, when given, is validated against the exported
    window's length; ``captions`` against the whole scene (a cue
    past the scene end is an error, as in the MP4 render).
    """
    if scene.width <= 0 or scene.height <= 0:
        raise WebmError(
            f"scene size must be positive, got {scene.width}x{scene.height}")
    if not scene.fps > 0:
        raise WebmError(f"scene fps must be > 0, got {scene.fps}")
    if not scene.duration > 0:
        raise WebmError(f"scene duration must be > 0, got {scene.duration}")

    if fps is None:
        effective_fps = float(scene.fps)
    else:
        fps = _check_number("fps", fps)
        if not 0 < fps <= MAX_FPS:
            raise WebmError(f"fps must be more than 0 and at most "
                            f"{MAX_FPS:g}, got {fps:g}")
        effective_fps = min(fps, float(scene.fps))

    if width is None:
        requested_width = scene.width
    else:
        requested_width = _check_int("width", width, MIN_WIDTH, MAX_WIDTH)
    out_width = _even(requested_width)
    out_height = _even(scene.height * requested_width / scene.width)

    if not isinstance(lossless, bool):
        raise WebmError(
            f"lossless must be True or False, got {lossless!r}")
    if lossless and crf is not None:
        raise WebmError(
            "lossless already fixes the quality; drop crf or drop "
            "lossless")
    if lossless:
        effective_crf = 0
    elif crf is None:
        effective_crf = DEFAULT_CRF
    else:
        effective_crf = _check_int("crf", crf, MIN_CRF, MAX_CRF)
    speed = _check_int("speed", speed, MIN_SPEED, MAX_SPEED)
    audio_bitrate = _check_int("audio_bitrate", audio_bitrate,
                               MIN_AUDIO_BITRATE, MAX_AUDIO_BITRATE)

    start = _check_number("start", start)
    if start < 0:
        raise WebmError(f"start must be 0 or more, got {start:g}")
    if start >= scene.duration:
        raise WebmError(f"start ({start:g}s) is at or past the end of "
                        f"the scene ({scene.duration:g}s)")
    if duration is None:
        duration = scene.duration - start
    else:
        duration = _check_number("duration", duration)
        if duration <= 0:
            raise WebmError(f"duration must be more than 0, "
                            f"got {duration:g}")
        if start + duration > scene.duration + 1e-9:
            raise WebmError(
                f"start + duration ({start:g}s + {duration:g}s) runs "
                f"past the end of the scene ({scene.duration:g}s); "
                f"at most {scene.duration - start:g}s is available")
        duration = min(duration, scene.duration - start)

    frames = max(1, math.floor(duration * effective_fps + 0.5))
    if frames > MAX_FRAMES:
        raise WebmError(
            f"this WebM would have {frames} frames "
            f"(limit {MAX_FRAMES}); trim it with start/duration or "
            f"lower the fps")

    if audio is not None:
        validate_audio(audio, frames / effective_fps)
    if captions is not None:
        validate_captions(captions, scene.frame_count / scene.fps,
                          width=scene.width, height=scene.height,
                          fps=scene.fps)

    return WebmPlan(width=out_width, height=out_height,
                    fps=effective_fps, frames=frames, start=start,
                    duration=duration, crf=effective_crf,
                    lossless=lossless, speed=speed,
                    audio_bitrate=audio_bitrate, audio=audio,
                    captions=captions)


def _fmt(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def build_webm_command(ffmpeg: str, scene: Scene, plan: WebmPlan,
                       output: str | Path) -> list[str]:
    """The exact ffmpeg command for a WebM encode (pure, testable).

    Scene-sized RGB frames arrive on stdin at the plan's fps and are
    scaled (lanczos) to the plan size; ``libvpx-vp9`` encodes at
    constant quality (``-crf`` with ``-b:v 0``, without which libvpx
    would treat the CRF as a bitrate cap instead) at the plan's
    ``-cpu-used`` speed, ``yuv420p`` for browser playback, plus
    ``-lossless 1`` when asked.  With audio the track is input 1,
    fitted to the film length and encoded as Opus; without it the
    WebM is silent (``-an``).
    """
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{scene.width}x{scene.height}", "-r", _fmt(plan.fps),
        "-i", "-",
    ]
    if plan.audio is None:
        cmd += ["-an"]
    else:
        cmd += audio_input_args(plan.audio)
        cmd += ["-map", "0:v:0", "-map", "1:a:0",
                "-af", audio_filter(plan.audio, plan.webm_duration)]
    cmd += [
        "-vf", f"scale={plan.width}:{plan.height}:flags=lanczos",
        "-c:v", "libvpx-vp9",
        "-crf", str(plan.crf), "-b:v", "0",
        "-deadline", "good", "-cpu-used", str(plan.speed),
        "-row-mt", "1",
        "-pix_fmt", "yuv420p",
    ]
    if plan.lossless:
        cmd += ["-lossless", "1"]
    if plan.audio is not None:
        cmd += ["-c:a", "libopus", "-b:a", f"{plan.audio_bitrate}k",
                "-ac", "2", "-ar", "48000",
                "-t", _fmt(plan.webm_duration)]
    cmd += ["-f", "webm", str(output)]
    return cmd


def export_webm(scene: Scene, output: str | Path,
                fps: float | None = None, width: int | None = None,
                crf: int | None = None, lossless: bool = False,
                speed: int = DEFAULT_SPEED,
                start: float = 0.0, duration: float | None = None,
                audio: AudioTrack | None = None,
                audio_bitrate: int = DEFAULT_AUDIO_BITRATE,
                captions: CaptionTrack | None = None) -> WebmResult:
    """Export ``scene`` as a WebM film at ``output`` (``.webm``).

    Options are validated (see :func:`webm_plan`) and ffmpeg is
    located before any output is touched; the encode itself writes
    a temporary file beside the target and moves it into place only
    when ffmpeg succeeds, so failures leave no partial WebM and
    keep any previous file intact.
    """
    plan = webm_plan(scene, fps=fps, width=width, crf=crf,
                     lossless=lossless, speed=speed, start=start,
                     duration=duration, audio=audio,
                     audio_bitrate=audio_bitrate, captions=captions)
    out = Path(output)
    if out.suffix.lower() != ".webm":
        raise WebmError(
            f"WebM output must end in .webm, got {out.name!r}")
    if out.is_dir():
        raise WebmError(f"output path is a directory: {out}")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise WebmError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg with "
            "the libvpx-vp9 encoder (and libopus for audio) to "
            "encode WebM")
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=out.name + ".",
                                        suffix=".tmp.webm", dir=parent)
        os.close(fd)
    except OSError as exc:
        raise WebmError(f"cannot create output folder {parent}: {exc}") \
            from exc
    tmp = Path(tmp_name)
    try:
        cmd = build_webm_command(ffmpeg, scene, plan, tmp)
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
            raise WebmError(f"ffmpeg pipe failed: {exc}") from exc
        stderr = (proc.stderr.read().decode("utf-8", "replace")
                  if proc.stderr else "")
        if proc.stderr:
            proc.stderr.close()
        if proc.wait() != 0:
            raise WebmError(
                f"ffmpeg failed: {stderr.strip() or 'unknown error'}")
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise WebmError(f"ffmpeg produced no output at {out}")
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return WebmResult(output=out, width=plan.width, height=plan.height,
                      fps=plan.fps, frames=plan.frames,
                      duration=plan.webm_duration, start=plan.start,
                      crf=plan.crf, lossless=plan.lossless,
                      speed=plan.speed,
                      size_bytes=out.stat().st_size, audio=plan.audio,
                      audio_bitrate=plan.audio_bitrate,
                      captions=plan.captions)
