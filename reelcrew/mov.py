"""ProRes MOV export for one scene (standard library + ffmpeg).

MP4 (H.264) is the delivery film and WebM (VP9) the web film;
a ProRes MOV is the *editing* film -- the high-bitrate,
frame-exact intermediate editors (DaVinci Resolve, Premiere Pro,
Final Cut, CapCut desktop) cut with, because every frame is
stored on its own (intra-frame), so scrubbing, trimming and
re-encoding cost no quality the way a delivery codec does.
Hand a scene to an editor as ProRes and it drops onto a timeline
ready to cut, grade and mix, then export delivery files from
there.  Like the MP4 and WebM it is a film, not a looping
preview: it keeps the scene's own frame rate and size by
default, and it can carry the scene's audio track and burned-in
captions exactly as the MP4 render does.

``profile`` picks the ProRes flavour (default ``hq``):
``proxy`` and ``lt`` are the small offline-editing profiles,
``standard`` the everyday one, ``hq`` the high-quality master
most timelines want, and ``4444`` / ``4444xq`` keep full
4:4:4 chroma (no colour subsampling, so coloured text edges
stay exact) at the largest sizes.  The 4:2:2 profiles encode
as 10-bit ``yuv422p10le`` and the 4444 profiles as 10-bit
``yuv444p10le``; both need even output dimensions, so width and
height are rounded down to even numbers, aspect ratio kept.
Audio, when given, is fitted to the exported window (trimmed,
padded with silence or looped, volume and fades applied -- see
:mod:`reelcrew.audio`) and stored as uncompressed PCM, the
audio editors expect inside a ProRes MOV; without a track the
MOV is silent.

Frames come from the same rasterizer as the MP4 render
(:func:`reelcrew.render.render_frame`), sampled by time at the
export's frame rate -- ``fps`` is a cap, never above the scene's
own rate, so no frames are invented.  ``width`` rescales keeping
the aspect ratio and may upscale.  ``start``/``duration`` trim a
window out of the scene.

Everything is validated before any output is touched, and the
encode goes to a temporary file in the output folder that is
moved into place only on success, so a failed export never
leaves a partial MOV behind and never clobbers a previous one.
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

__all__ = ["MovError", "MovPlan", "MovResult", "mov_plan",
           "build_mov_command", "export_mov",
           "PROFILES", "DEFAULT_PROFILE"]

MIN_WIDTH = 16
MAX_WIDTH = 3840
# Past 60 fps a film gains nothing and only grows; 60 is the ceiling.
MAX_FPS = 60.0
# ProRes profile name -> ffmpeg prores_ks profile number.
# proxy/lt/standard/hq are 4:2:2; 4444/4444xq are 4:4:4.
PROFILES = {
    "proxy": 0,
    "lt": 1,
    "standard": 2,
    "hq": 3,
    "4444": 4,
    "4444xq": 5,
}
DEFAULT_PROFILE = "hq"
# Guard against accidental enormous encodes (12.5 minutes at 24 fps);
# ProRes files are large, so trim or lower the fps instead.
MAX_FRAMES = 18000


class MovError(ValueError):
    """Raised when MOV options are invalid or encoding fails."""


@dataclass
class MovPlan:
    """A validated MOV export: every number the encode will use."""

    width: int            # output width in pixels (even, 4:2:2-safe)
    height: int           # output height (even, aspect ratio kept)
    fps: float            # effective fps (capped, never above scene)
    frames: int
    start: float          # trim window start, seconds into the scene
    duration: float       # trim window length, seconds
    profile: str          # ProRes profile name, a key of PROFILES
    audio: AudioTrack | None = None
    captions: CaptionTrack | None = None

    @property
    def mov_duration(self) -> float:
        """Seconds the finished film plays for (frames / fps)."""
        return self.frames / self.fps

    @property
    def pixel_format(self) -> str:
        """10-bit pixel format for the profile's chroma sampling."""
        if self.profile in ("4444", "4444xq"):
            return "yuv444p10le"
        return "yuv422p10le"

    def frame_time(self, index: int) -> float:
        """Scene time sampled by film frame ``index``."""
        return self.start + index / self.fps


@dataclass
class MovResult:
    output: Path
    width: int
    height: int
    fps: float
    frames: int
    duration: float       # seconds the film plays for
    start: float
    profile: str
    size_bytes: int
    audio: AudioTrack | None = None
    captions: CaptionTrack | None = None

    def to_dict(self) -> dict:
        return {
            "ok": True,
            "output": str(self.output),
            "format": "mov",
            "codec": "prores",
            "profile": self.profile,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "frames": self.frames,
            "duration": self.duration,
            "start": self.start,
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
            "captions": (len(self.captions.cues)
                         if self.captions is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MovError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise MovError(f"{name} must be a finite number, got {value}")
    return value


def _check_int(name: str, value, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise MovError(f"{name} must be a whole number, got {value!r}")
    if not lo <= value <= hi:
        raise MovError(f"{name} must be {lo}..{hi}, got {value}")
    return value


def _even(value: float) -> int:
    """Largest even integer not above ``value``, at least 2.

    4:2:2 chroma needs even sizes; rounding down never upscales
    past the size that was asked for.
    """
    return max(2, int(value) // 2 * 2)


def mov_plan(scene: Scene, fps: float | None = None,
             width: int | None = None,
             profile: str = DEFAULT_PROFILE,
             start: float = 0.0, duration: float | None = None,
             audio: AudioTrack | None = None,
             captions: CaptionTrack | None = None) -> MovPlan:
    """Validate MOV options against ``scene``; pure, writes nothing.

    ``fps`` is a cap: the effective rate is the smaller of the cap
    (default: the scene's own fps, film-exact) and the scene's own
    fps.  ``width`` defaults to the scene width; an explicit width
    may upscale.  Both output dimensions are rounded down to even.
    ``profile`` is a ProRes profile name (see :data:`PROFILES`,
    default :data:`DEFAULT_PROFILE`).  ``duration`` defaults to
    the rest of the scene from ``start``.  ``audio``, when given,
    is validated against the exported window's length; ``captions``
    against the whole scene (a cue past the scene end is an error,
    as in the MP4 render).
    """
    if scene.width <= 0 or scene.height <= 0:
        raise MovError(
            f"scene size must be positive, got {scene.width}x{scene.height}")
    if not scene.fps > 0:
        raise MovError(f"scene fps must be > 0, got {scene.fps}")
    if not scene.duration > 0:
        raise MovError(f"scene duration must be > 0, got {scene.duration}")

    if fps is None:
        effective_fps = float(scene.fps)
    else:
        fps = _check_number("fps", fps)
        if not 0 < fps <= MAX_FPS:
            raise MovError(f"fps must be more than 0 and at most "
                           f"{MAX_FPS:g}, got {fps:g}")
        effective_fps = min(fps, float(scene.fps))

    if width is None:
        requested_width = scene.width
    else:
        requested_width = _check_int("width", width, MIN_WIDTH, MAX_WIDTH)
    out_width = _even(requested_width)
    out_height = _even(scene.height * requested_width / scene.width)

    if not isinstance(profile, str) or profile not in PROFILES:
        raise MovError(
            f"profile must be one of {', '.join(PROFILES)}, "
            f"got {profile!r}")

    start = _check_number("start", start)
    if start < 0:
        raise MovError(f"start must be 0 or more, got {start:g}")
    if start >= scene.duration:
        raise MovError(f"start ({start:g}s) is at or past the end of "
                       f"the scene ({scene.duration:g}s)")
    if duration is None:
        duration = scene.duration - start
    else:
        duration = _check_number("duration", duration)
        if duration <= 0:
            raise MovError(f"duration must be more than 0, "
                           f"got {duration:g}")
        if start + duration > scene.duration + 1e-9:
            raise MovError(
                f"start + duration ({start:g}s + {duration:g}s) runs "
                f"past the end of the scene ({scene.duration:g}s); "
                f"at most {scene.duration - start:g}s is available")
        duration = min(duration, scene.duration - start)

    frames = max(1, math.floor(duration * effective_fps + 0.5))
    if frames > MAX_FRAMES:
        raise MovError(
            f"this MOV would have {frames} frames "
            f"(limit {MAX_FRAMES}); trim it with start/duration or "
            f"lower the fps")

    if audio is not None:
        validate_audio(audio, frames / effective_fps)
    if captions is not None:
        validate_captions(captions, scene.frame_count / scene.fps,
                          width=scene.width, height=scene.height,
                          fps=scene.fps)

    return MovPlan(width=out_width, height=out_height,
                   fps=effective_fps, frames=frames, start=start,
                   duration=duration, profile=profile,
                   audio=audio, captions=captions)


def _fmt(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def build_mov_command(ffmpeg: str, scene: Scene, plan: MovPlan,
                      output: str | Path) -> list[str]:
    """The exact ffmpeg command for a ProRes MOV encode (pure).

    Scene-sized RGB frames arrive on stdin at the plan's fps and
    are scaled (lanczos) to the plan size; ``prores_ks`` encodes
    the plan's profile at 10-bit in the profile's pixel format,
    tagged with the ``apl0`` vendor ID editors recognise as
    genuine ProRes.  With audio the track is input 1, fitted to
    the film length and stored as uncompressed PCM (``pcm_s16le``,
    stereo, 48 kHz -- the timeline standard); without it the MOV
    is silent (``-an``).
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
                "-af", audio_filter(plan.audio, plan.mov_duration)]
    cmd += [
        "-vf", f"scale={plan.width}:{plan.height}:flags=lanczos",
        "-c:v", "prores_ks",
        "-profile:v", str(PROFILES[plan.profile]),
        "-vendor", "apl0",
        "-pix_fmt", plan.pixel_format,
    ]
    if plan.audio is not None:
        cmd += ["-c:a", "pcm_s16le",
                "-ac", "2", "-ar", "48000",
                "-t", _fmt(plan.mov_duration)]
    cmd += ["-f", "mov", str(output)]
    return cmd


def export_mov(scene: Scene, output: str | Path,
               fps: float | None = None, width: int | None = None,
               profile: str = DEFAULT_PROFILE,
               start: float = 0.0, duration: float | None = None,
               audio: AudioTrack | None = None,
               captions: CaptionTrack | None = None) -> MovResult:
    """Export ``scene`` as a ProRes MOV at ``output`` (``.mov``).

    Options are validated (see :func:`mov_plan`) and ffmpeg is
    located before any output is touched; the encode itself writes
    a temporary file beside the target and moves it into place only
    when ffmpeg succeeds, so failures leave no partial MOV and
    keep any previous file intact.
    """
    plan = mov_plan(scene, fps=fps, width=width, profile=profile,
                    start=start, duration=duration, audio=audio,
                    captions=captions)
    out = Path(output)
    if out.suffix.lower() != ".mov":
        raise MovError(
            f"MOV output must end in .mov, got {out.name!r}")
    if out.is_dir():
        raise MovError(f"output path is a directory: {out}")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise MovError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg with "
            "the prores_ks encoder to encode ProRes MOV")
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=out.name + ".",
                                        suffix=".tmp.mov", dir=parent)
        os.close(fd)
    except OSError as exc:
        raise MovError(f"cannot create output folder {parent}: {exc}") \
            from exc
    tmp = Path(tmp_name)
    try:
        cmd = build_mov_command(ffmpeg, scene, plan, tmp)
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
            raise MovError(f"ffmpeg pipe failed: {exc}") from exc
        stderr = (proc.stderr.read().decode("utf-8", "replace")
                  if proc.stderr else "")
        if proc.stderr:
            proc.stderr.close()
        if proc.wait() != 0:
            raise MovError(
                f"ffmpeg failed: {stderr.strip() or 'unknown error'}")
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise MovError(f"ffmpeg produced no output at {out}")
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return MovResult(output=out, width=plan.width, height=plan.height,
                     fps=plan.fps, frames=plan.frames,
                     duration=plan.mov_duration, start=plan.start,
                     profile=plan.profile,
                     size_bytes=out.stat().st_size, audio=plan.audio,
                     captions=plan.captions)
