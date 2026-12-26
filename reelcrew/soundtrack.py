"""Soundtrack export for one scene (standard library + ffmpeg).

Every film export can mux one audio track into the picture, but
until now there was no way to get that fitted track back *out* on
its own: the exact music/voice bed an editor, a podcast cut, a
loudness check or a separate upload needs, already trimmed,
padded with silence (or looped), volume-adjusted and faded to
the scene's length exactly as it sits under the film.  This
export writes that soundtrack alone, sample-exact to the scene
(or to a ``start``/``duration`` trim window of it).

Three formats, picked by the output extension (or ``--format``,
which must agree with it): ``wav`` (uncompressed PCM, the
editing/mastering standard), ``flac`` (lossless, roughly half
the size) and ``mp3`` (small lossy file for sharing/preview).
``bit_depth`` is 16 (default) or 24 for WAV/FLAC; ``bitrate``
is 32-320 kbit/s (default 192) for MP3; giving one to the wrong
format is an error, never silently ignored.  ``sample_rate``
defaults to 48000 (the video standard) and ``channels`` to
stereo (2); mono (1) suits a voice track.  An optional ``title``
is stored as container metadata.

With no audio track the export is digital silence of exactly
the scene's length -- a sync placeholder an editor can lay
under the picture and replace, frame-aligned from sample zero.

Everything is validated before any output is touched, and the
encode goes to a temporary file in the output folder that is
moved into place only on success, so a failed export never
leaves a partial soundtrack behind and never clobbers a
previous one (or the source audio file).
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
from .scene import Scene

__all__ = ["SoundtrackError", "SoundtrackPlan", "SoundtrackResult",
           "soundtrack_plan", "build_soundtrack_command",
           "export_soundtrack", "infer_soundtrack_format",
           "FORMATS", "SAMPLE_RATES", "DEFAULT_SAMPLE_RATE"]

FORMATS = ("wav", "flac", "mp3")
SAMPLE_RATES = (8000, 11025, 16000, 22050, 32000, 44100, 48000,
                88200, 96000, 176400, 192000)
DEFAULT_SAMPLE_RATE = 48000
# MP3 cannot store sample rates above 48 kHz.
MP3_MAX_SAMPLE_RATE = 48000
BIT_DEPTHS = (16, 24)
DEFAULT_BIT_DEPTH = 16
MIN_BITRATE = 32
MAX_BITRATE = 320
DEFAULT_BITRATE = 192
# Guard against accidental enormous exports (one hour); trim the
# window instead.  A scene soundtrack longer than this is a
# mistake, not a film.
MAX_DURATION = 3600.0


class SoundtrackError(ValueError):
    """Raised when soundtrack options are invalid or encoding fails."""


@dataclass
class SoundtrackPlan:
    """A validated soundtrack export: every number the encode uses."""

    format: str           # one of FORMATS
    start: float          # trim window start, seconds into the scene
    duration: float       # trim window length, seconds
    sample_rate: int
    channels: int         # 1 (mono) or 2 (stereo)
    bit_depth: int | None = None   # WAV/FLAC only
    bitrate: int | None = None     # MP3 only, kbit/s
    title: str | None = None
    audio: AudioTrack | None = None

    @property
    def samples(self) -> int:
        """Samples per channel in the finished soundtrack."""
        return max(1, round(self.duration * self.sample_rate))

    @property
    def codec(self) -> str:
        """ffmpeg encoder name for the plan's format/depth."""
        if self.format == "wav":
            return f"pcm_s{self.bit_depth}le"
        if self.format == "flac":
            return "flac"
        return "libmp3lame"


@dataclass
class SoundtrackResult:
    output: Path
    format: str
    codec: str
    duration: float       # seconds the soundtrack plays for
    start: float
    sample_rate: int
    channels: int
    bit_depth: int | None
    bitrate: int | None
    title: str | None
    size_bytes: int
    audio: AudioTrack | None = None

    def to_dict(self) -> dict:
        return {
            "ok": True,
            "output": str(self.output),
            "format": self.format,
            "codec": self.codec,
            "duration": self.duration,
            "start": self.start,
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "bit_depth": self.bit_depth,
            "bitrate": self.bitrate,
            "title": self.title,
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SoundtrackError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise SoundtrackError(f"{name} must be a finite number, got {value}")
    return value


def _check_int(name: str, value) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SoundtrackError(f"{name} must be a whole number, got {value!r}")
    return value


def infer_soundtrack_format(output: str | Path) -> str:
    """Format implied by an output path's extension (.wav/.flac/.mp3)."""
    suffix = Path(output).suffix.lower().lstrip(".")
    if suffix not in FORMATS:
        raise SoundtrackError(
            f"soundtrack output must end in .wav, .flac or .mp3, "
            f"got {Path(output).name!r}")
    return suffix


def soundtrack_plan(scene: Scene, format: str = "wav",
                    start: float = 0.0, duration: float | None = None,
                    audio: AudioTrack | None = None,
                    sample_rate: int = DEFAULT_SAMPLE_RATE,
                    channels: int = 2,
                    bit_depth: int | None = None,
                    bitrate: int | None = None,
                    title: str | None = None) -> SoundtrackPlan:
    """Validate soundtrack options against ``scene``; pure, writes nothing.

    ``format`` is one of :data:`FORMATS`.  ``duration`` defaults
    to the rest of the scene from ``start``.  ``audio``, when
    given, is validated against the exported window's length
    (fades must fit it, as in the film exports); without it the
    soundtrack is silence of exactly the window's length.
    ``bit_depth`` (16/24) belongs to WAV/FLAC and ``bitrate``
    (32-320 kbit/s) to MP3 -- each defaults sensibly for its
    format and is an error for the other.
    """
    if not scene.duration > 0:
        raise SoundtrackError(
            f"scene duration must be > 0, got {scene.duration}")

    if not isinstance(format, str) or format not in FORMATS:
        raise SoundtrackError(
            f"format must be one of {', '.join(FORMATS)}, got {format!r}")

    sample_rate = _check_int("sample-rate", sample_rate)
    if sample_rate not in SAMPLE_RATES:
        raise SoundtrackError(
            f"sample-rate must be one of "
            f"{', '.join(str(r) for r in SAMPLE_RATES)}, got {sample_rate}")
    if format == "mp3" and sample_rate > MP3_MAX_SAMPLE_RATE:
        raise SoundtrackError(
            f"MP3 sample-rate must be at most {MP3_MAX_SAMPLE_RATE}, "
            f"got {sample_rate}; use wav or flac for higher rates")

    channels = _check_int("channels", channels)
    if channels not in (1, 2):
        raise SoundtrackError(
            f"channels must be 1 (mono) or 2 (stereo), got {channels}")

    if format == "mp3":
        if bit_depth is not None:
            raise SoundtrackError(
                "bit-depth applies to wav/flac only; MP3 uses "
                "--bitrate instead")
        if bitrate is None:
            bitrate = DEFAULT_BITRATE
        bitrate = _check_int("bitrate", bitrate)
        if not MIN_BITRATE <= bitrate <= MAX_BITRATE:
            raise SoundtrackError(
                f"bitrate must be {MIN_BITRATE}..{MAX_BITRATE} "
                f"kbit/s, got {bitrate}")
    else:
        if bitrate is not None:
            raise SoundtrackError(
                "bitrate applies to mp3 only; wav/flac are "
                "lossless and use --bit-depth instead")
        if bit_depth is None:
            bit_depth = DEFAULT_BIT_DEPTH
        bit_depth = _check_int("bit-depth", bit_depth)
        if bit_depth not in BIT_DEPTHS:
            raise SoundtrackError(
                f"bit-depth must be 16 or 24, got {bit_depth}")

    if title is not None:
        if not isinstance(title, str) or not title.strip():
            raise SoundtrackError(
                f"title must be non-empty text, got {title!r}")
        title = title.strip()

    start = _check_number("start", start)
    if start < 0:
        raise SoundtrackError(f"start must be 0 or more, got {start:g}")
    if start >= scene.duration:
        raise SoundtrackError(
            f"start ({start:g}s) is at or past the end of the "
            f"scene ({scene.duration:g}s)")
    if duration is None:
        duration = scene.duration - start
    else:
        duration = _check_number("duration", duration)
        if duration <= 0:
            raise SoundtrackError(
                f"duration must be more than 0, got {duration:g}")
        if start + duration > scene.duration + 1e-9:
            raise SoundtrackError(
                f"start + duration ({start:g}s + {duration:g}s) runs "
                f"past the end of the scene ({scene.duration:g}s); "
                f"at most {scene.duration - start:g}s is available")
        duration = min(duration, scene.duration - start)
    if duration > MAX_DURATION:
        raise SoundtrackError(
            f"this soundtrack would be {duration:g}s (limit "
            f"{MAX_DURATION:g}s); trim it with start/duration")

    if audio is not None:
        validate_audio(audio, duration)

    return SoundtrackPlan(format=format, start=start, duration=duration,
                          sample_rate=sample_rate, channels=channels,
                          bit_depth=bit_depth, bitrate=bitrate,
                          title=title, audio=audio)


def _fmt(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def build_soundtrack_command(ffmpeg: str, plan: SoundtrackPlan,
                             output: str | Path) -> list[str]:
    """The exact ffmpeg command for a soundtrack encode (pure).

    With a track, the track is the only input (looping is an
    input option, as in the film exports), fitted to the window
    by the shared audio filter -- trimmed, padded with silence
    or looped, volume and fades applied -- then resampled to
    the plan's rate/channels.  Without one, ffmpeg's ``anullsrc``
    generates silence.  Either way ``-t`` cuts the result to
    exactly the window's length, so the soundtrack always spans
    the scene it belongs to, never longer.
    """
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    if plan.audio is None:
        layout = "mono" if plan.channels == 1 else "stereo"
        cmd += ["-f", "lavfi", "-i",
                f"anullsrc=channel_layout={layout}"
                f":sample_rate={plan.sample_rate}"]
    else:
        cmd += audio_input_args(plan.audio)
        cmd += ["-vn", "-af", audio_filter(plan.audio, plan.duration)]
    cmd += ["-ac", str(plan.channels), "-ar", str(plan.sample_rate),
            "-c:a", plan.codec]
    if plan.format == "flac":
        # FLAC stores 24-bit samples in 32-bit words; name the
        # real depth so players/editors report it correctly.
        cmd += ["-sample_fmt", "s16" if plan.bit_depth == 16 else "s32",
                "-bits_per_raw_sample", str(plan.bit_depth)]
    if plan.format == "mp3":
        cmd += ["-b:a", f"{plan.bitrate}k"]
    if plan.title is not None:
        cmd += ["-metadata", f"title={plan.title}"]
    cmd += ["-t", _fmt(plan.duration), "-f", plan.format, str(output)]
    return cmd


def export_soundtrack(scene: Scene, output: str | Path,
                      format: str | None = None,
                      start: float = 0.0, duration: float | None = None,
                      audio: AudioTrack | None = None,
                      sample_rate: int = DEFAULT_SAMPLE_RATE,
                      channels: int = 2,
                      bit_depth: int | None = None,
                      bitrate: int | None = None,
                      title: str | None = None) -> SoundtrackResult:
    """Export ``scene``'s fitted soundtrack at ``output``.

    The format comes from the output extension (``.wav`` /
    ``.flac`` / ``.mp3``); an explicit ``format`` must agree
    with it, so a file never lies about what it contains.
    Options are validated (see :func:`soundtrack_plan`) and
    ffmpeg is located before any output is touched; the encode
    writes a temporary file beside the target and moves it into
    place only when ffmpeg succeeds, so failures leave no
    partial soundtrack and keep any previous file intact.
    """
    out = Path(output)
    inferred = infer_soundtrack_format(out)
    if format is not None and format != inferred:
        raise SoundtrackError(
            f"format {format!r} does not match the output "
            f"extension .{inferred}; rename the output or drop "
            f"--format")
    plan = soundtrack_plan(scene, format=inferred, start=start,
                           duration=duration, audio=audio,
                           sample_rate=sample_rate, channels=channels,
                           bit_depth=bit_depth, bitrate=bitrate,
                           title=title)
    if out.is_dir():
        raise SoundtrackError(f"output path is a directory: {out}")
    if (plan.audio is not None
            and Path(plan.audio.path).resolve() == out.resolve()):
        raise SoundtrackError(
            "output would overwrite the source audio file; "
            "choose a different -o path")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SoundtrackError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "encode a soundtrack")
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=f".tmp.{plan.format}",
            dir=parent)
        os.close(fd)
    except OSError as exc:
        raise SoundtrackError(
            f"cannot create output folder {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        cmd = build_soundtrack_command(ffmpeg, plan, tmp)
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE)
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", "replace")
            raise SoundtrackError(
                f"ffmpeg failed: {stderr.strip() or 'unknown error'}")
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise SoundtrackError(
                f"ffmpeg produced no output at {out}")
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return SoundtrackResult(
        output=out, format=plan.format, codec=plan.codec,
        duration=plan.duration, start=plan.start,
        sample_rate=plan.sample_rate, channels=plan.channels,
        bit_depth=plan.bit_depth, bitrate=plan.bitrate,
        title=plan.title, size_bytes=out.stat().st_size,
        audio=plan.audio)
