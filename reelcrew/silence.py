"""Silent-range detection for one scene (standard library + ffmpeg).

The loudness command says how much of a scene's fitted
soundtrack is silent; this command says *where*: every silent
range in the exact track that sits under the film -- trimmed,
padded with silence (or looped), volume-adjusted and faded to
the scene (or to a ``start``/``duration`` trim window) -- so a
creator can find dead air, a padded tail, a gap between voice
takes, or a fade that drops under the floor too early, and
trim or fill exactly those seconds.

A frame is silent when every channel's sample sits under the
threshold (default -50 dBFS); a silent range is a maximal run
of silent frames at least ``min_duration`` long (default
0.5 s, so the zero crossings and brief dips of real audio
never count).  Ranges are reported in scene seconds (the trim
window's ``start`` offset included), each with start, end and
duration, plus the range count, the total silent seconds and
their share of the window, and the longest range.  A range
shorter than ``min_duration`` is not reported and does not
count toward the total, so the total is exactly the sum of
the reported ranges.

With no audio track the fitted track is the exact-length
silence placeholder the soundtrack export would write, so the
whole window reports as one silent range (when it meets
``min_duration``) instead of an error; a track with no range
that long reports an empty list and honest zeros.

Decoding is the only ffmpeg step, shared with the loudness
command so the fitting can never drift: the fitted track is
decoded to raw float samples and scanned in a streaming pass
here, keeping only the open run and the finished ranges, so
even an hour-long window never buffers the whole track.
Everything is validated before any output is touched, and an
optional report file (``.json`` or ``.txt``) lands via a
temporary file moved into place only on success, so a failed
scan never leaves a partial report behind and never clobbers
a previous one (or the source audio file).
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
from array import array
from dataclasses import dataclass
from pathlib import Path

from .audio import AudioTrack
from .loudness import (REPORT_FORMATS, SAMPLE_RATES, LoudnessError,
                       LoudnessPlan, build_loudness_command,
                       loudness_plan)
from .scene import Scene

__all__ = ["SilenceError", "SilencePlan", "SilenceRange",
           "SilenceResult", "silence_plan", "build_silence_command",
           "detect_pcm", "detect_silence", "format_silence_report",
           "infer_report_format", "SAMPLE_RATES", "REPORT_FORMATS",
           "DEFAULT_THRESHOLD_DB", "DEFAULT_MIN_DURATION",
           "DEFAULT_SAMPLE_RATE"]

DEFAULT_SAMPLE_RATE = 48000
DEFAULT_THRESHOLD_DB = -50.0
DEFAULT_MIN_DURATION = 0.5


class SilenceError(ValueError):
    """Raised when silence options are invalid or decoding fails."""


@dataclass(frozen=True)
class SilenceRange:
    """One silent range, in scene seconds."""

    start: float
    end: float
    duration: float

    def to_dict(self) -> dict:
        return {"start": self.start, "end": self.end,
                "duration": self.duration}


@dataclass
class SilencePlan:
    """A validated silence scan: every number it uses."""

    start: float                  # trim window start, seconds
    duration: float               # trim window length, seconds
    channels: int                 # 1 (mono) or 2 (stereo)
    sample_rate: int
    threshold_db: float = DEFAULT_THRESHOLD_DB
    min_duration: float = DEFAULT_MIN_DURATION
    audio: AudioTrack | None = None

    @property
    def samples(self) -> int:
        """Samples per channel the decode should produce."""
        return max(1, round(self.duration * self.sample_rate))

    @property
    def min_frames(self) -> int:
        """Silent frames a run needs to count as a range."""
        return max(1, round(self.min_duration * self.sample_rate))


@dataclass
class SilenceResult:
    output: Path | None           # report file, if one was written
    report_format: str | None     # "json" / "txt" / None
    duration: float               # scanned seconds (frames / rate)
    start: float                  # trim window start, scene seconds
    sample_rate: int
    channels: int
    frames: int                   # samples per channel scanned
    threshold_db: float
    min_duration: float
    ranges: tuple[SilenceRange, ...]
    total_silence_seconds: float
    silence_percent: float
    longest_silence_seconds: float
    silent: bool                  # every frame under the threshold
    size_bytes: int | None = None  # report file size, if written
    audio: AudioTrack | None = None

    @property
    def range_count(self) -> int:
        return len(self.ranges)

    def to_dict(self) -> dict:
        return {
            "ok": True,
            "output": (str(self.output)
                       if self.output is not None else None),
            "report_format": self.report_format,
            "duration": self.duration,
            "start": self.start,
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "frames": self.frames,
            "threshold_dbfs": self.threshold_db,
            "min_duration": self.min_duration,
            "range_count": self.range_count,
            "ranges": [r.to_dict() for r in self.ranges],
            "total_silence_seconds": self.total_silence_seconds,
            "silence_percent": self.silence_percent,
            "longest_silence_seconds": self.longest_silence_seconds,
            "silent": self.silent,
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SilenceError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise SilenceError(f"{name} must be a finite number, got {value}")
    return value


def _check_threshold(value) -> float:
    value = _check_number("threshold", value)
    if not -120.0 <= value <= 0.0:
        raise SilenceError(
            f"threshold must be -120..0 dBFS, got {value:g}")
    return value


def _check_min_duration(value) -> float:
    value = _check_number("min-duration", value)
    if value <= 0:
        raise SilenceError(
            f"min-duration must be more than 0, got {value:g}")
    return value


def _check_channels(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or value not in (1, 2):
        raise SilenceError(
            f"channels must be 1 (mono) or 2 (stereo), got {value!r}")
    return value


def infer_report_format(output: str | Path) -> str:
    """Report format implied by an output path (.json or .txt)."""
    suffix = Path(output).suffix.lower().lstrip(".")
    if suffix not in REPORT_FORMATS:
        raise SilenceError(
            f"silence report output must end in .json or .txt, "
            f"got {Path(output).name!r}")
    return suffix


def silence_plan(scene: Scene, start: float = 0.0,
                 duration: float | None = None,
                 audio: AudioTrack | None = None,
                 channels: int = 2,
                 sample_rate: int = DEFAULT_SAMPLE_RATE,
                 threshold_db: float = DEFAULT_THRESHOLD_DB,
                 min_duration: float = DEFAULT_MIN_DURATION
                 ) -> SilencePlan:
    """Validate silence options against ``scene``; pure, writes nothing.

    ``duration`` defaults to the rest of the scene from
    ``start``.  ``audio``, when given, is validated against the
    scanned window's length (fades must fit it, as in the film
    exports); without it the scan is of the silence placeholder
    of exactly the window's length.  ``min_duration`` may exceed
    the window -- then no range can qualify and the result is
    honestly empty rather than an error.
    """
    threshold_db = _check_threshold(threshold_db)
    min_duration = _check_min_duration(min_duration)
    try:
        fitted = loudness_plan(
            scene, start=start, duration=duration, audio=audio,
            channels=channels, sample_rate=sample_rate,
            silence_threshold_db=threshold_db)
    except LoudnessError as exc:
        # Same validation, this command's error type -- and its
        # option name for the threshold.
        raise SilenceError(
            str(exc).replace("silence-threshold", "threshold")
        ) from exc
    return SilencePlan(start=fitted.start, duration=fitted.duration,
                       channels=fitted.channels,
                       sample_rate=fitted.sample_rate,
                       threshold_db=threshold_db,
                       min_duration=min_duration, audio=fitted.audio)


def build_silence_command(ffmpeg: str, plan: SilencePlan) -> list[str]:
    """The exact ffmpeg decode command for a plan (pure).

    The fitted track (or ``anullsrc`` silence with no track) is
    decoded to raw little-endian float samples on stdout at the
    plan's rate and channel count, cut to exactly the window's
    length -- the loudness command's decode, shared so both
    commands always scan the track as exported.
    """
    return build_loudness_command(ffmpeg, LoudnessPlan(
        start=plan.start, duration=plan.duration,
        channels=plan.channels, sample_rate=plan.sample_rate,
        silence_threshold_db=plan.threshold_db, audio=plan.audio))


class _Scanner:
    """Streaming silent-range scan over interleaved float samples.

    Fed chunk by chunk (a whole buffer is one chunk); keeps
    only the open silent run and the finished ranges.
    """

    def __init__(self, channels: int, sample_rate: int,
                 threshold_db: float, min_frames: int):
        self.channels = channels
        self.sample_rate = sample_rate
        self.level = 10.0 ** (threshold_db / 20.0)
        self.min_frames = min_frames
        self.frames = 0
        self._run_start: int | None = None
        self.ranges: list[tuple[int, int]] = []  # (start, end) frames
        self.peak = 0.0

    def feed(self, samples) -> None:
        channels = self.channels
        level = self.level
        for base in range(0, len(samples) - channels + 1, channels):
            frame_peak = 0.0
            for channel in range(channels):
                magnitude = abs(samples[base + channel])
                if magnitude > frame_peak:
                    frame_peak = magnitude
            if frame_peak > self.peak:
                self.peak = frame_peak
            if frame_peak < level:
                if self._run_start is None:
                    self._run_start = self.frames
            elif self._run_start is not None:
                self._close(self.frames)
            self.frames += 1

    def _close(self, end_frame: int) -> None:
        start = self._run_start
        self._run_start = None
        if start is not None and end_frame - start >= self.min_frames:
            self.ranges.append((start, end_frame))

    def finish(self, start: float, threshold_db: float,
               min_duration: float) -> SilenceResult:
        if self.frames == 0:
            raise SilenceError("no audio samples were decoded")
        if self._run_start is not None:
            self._close(self.frames)
        rate = self.sample_rate
        ranges = tuple(
            SilenceRange(start=start + first / rate,
                         end=start + last / rate,
                         duration=(last - first) / rate)
            for first, last in self.ranges)
        total = sum(r.duration for r in ranges)
        duration = self.frames / rate
        return SilenceResult(
            output=None, report_format=None, duration=duration,
            start=start, sample_rate=rate, channels=self.channels,
            frames=self.frames, threshold_db=threshold_db,
            min_duration=min_duration, ranges=ranges,
            total_silence_seconds=total,
            silence_percent=100.0 * total / duration,
            longest_silence_seconds=max(
                (r.duration for r in ranges), default=0.0),
            silent=self.peak < self.level)


def detect_pcm(data: bytes, channels: int, sample_rate: int,
               threshold_db: float = DEFAULT_THRESHOLD_DB,
               min_duration: float = DEFAULT_MIN_DURATION,
               start: float = 0.0) -> SilenceResult:
    """Scan interleaved f32le samples directly (pure, no ffmpeg).

    ``data`` is raw little-endian float samples as the decode
    command writes them; trailing partial samples are ignored.
    ``start`` offsets the reported ranges into scene seconds.
    The result's ``output``/``audio`` are None -- this is the
    scan core :func:`detect_silence` streams into.
    """
    channels = _check_channels(channels)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) \
            or not 1000 <= sample_rate <= 192000:
        raise SilenceError(
            f"sample-rate must be 1000..192000, got {sample_rate!r}")
    threshold_db = _check_threshold(threshold_db)
    min_duration = _check_min_duration(min_duration)
    start = _check_number("start", start)
    if start < 0:
        raise SilenceError(f"start must be 0 or more, got {start:g}")
    samples = array("f")
    usable = len(data) - (len(data) % (4 * channels))
    samples.frombytes(data[:usable])
    if os.sys.byteorder == "big":  # pragma: no cover - f32le input
        samples.byteswap()
    scanner = _Scanner(channels, sample_rate, threshold_db,
                       max(1, round(min_duration * sample_rate)))
    scanner.feed(samples)
    return scanner.finish(start, threshold_db, min_duration)


def format_silence_report(result: SilenceResult) -> str:
    """The human-readable report (the .txt report file's content)."""
    lines = [
        "reelcrew silence report",
        f"window: {result.start:g}s + {result.duration:.3f}s, "
        f"{result.channels} channel(s), {result.sample_rate} Hz, "
        f"{result.frames} frames",
        f"audio: {result.audio.path if result.audio else 'silence'}",
        f"threshold: under {result.threshold_db:g} dBFS, "
        f"minimum range {result.min_duration:g}s",
        f"silent ranges: {result.range_count}, total "
        f"{result.total_silence_seconds:.3f}s "
        f"({result.silence_percent:.1f}% of the window), longest "
        f"{result.longest_silence_seconds:.3f}s",
    ]
    if result.silent and not result.ranges:
        lines.append("the whole window is under the threshold, "
                      "but shorter than the minimum range")
    for index, silent in enumerate(result.ranges, 1):
        lines.append(
            f"{index}. {silent.start:.3f}s to {silent.end:.3f}s "
            f"({silent.duration:.3f}s)")
    return "\n".join(lines) + "\n"


def detect_silence(scene: Scene, output: str | Path | None = None,
                   start: float = 0.0, duration: float | None = None,
                   audio: AudioTrack | None = None,
                   channels: int = 2,
                   sample_rate: int = DEFAULT_SAMPLE_RATE,
                   threshold_db: float = DEFAULT_THRESHOLD_DB,
                   min_duration: float = DEFAULT_MIN_DURATION
                   ) -> SilenceResult:
    """Detect silent ranges in ``scene``'s fitted soundtrack.

    Options are validated (see :func:`silence_plan`) and ffmpeg
    is located before any output is touched.  With ``output``
    the report is also written there -- ``.json`` for the
    machine-readable summary, ``.txt`` for the human report --
    via a temporary file moved into place only when decoding,
    scanning and writing succeed, so failures leave no partial
    report and keep any previous file intact.
    """
    out = Path(output) if output is not None else None
    report_format = infer_report_format(out) if out is not None else None
    plan = silence_plan(scene, start=start, duration=duration,
                        audio=audio, channels=channels,
                        sample_rate=sample_rate,
                        threshold_db=threshold_db,
                        min_duration=min_duration)
    if out is not None and out.is_dir():
        raise SilenceError(f"output path is a directory: {out}")
    if (out is not None and plan.audio is not None
            and Path(plan.audio.path).resolve() == out.resolve()):
        raise SilenceError(
            "output would overwrite the source audio file; "
            "choose a different -o path")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SilenceError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "decode audio for silence detection")
    scanner = _Scanner(plan.channels, plan.sample_rate,
                       plan.threshold_db, plan.min_frames)
    proc = subprocess.Popen(build_silence_command(ffmpeg, plan),
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    frame_bytes = 4 * plan.channels
    leftover = b""
    try:
        while True:
            chunk = proc.stdout.read(65536)
            if not chunk:
                break
            chunk = leftover + chunk
            usable = len(chunk) - (len(chunk) % frame_bytes)
            leftover = chunk[usable:]
            samples = array("f")
            samples.frombytes(chunk[:usable])
            if os.sys.byteorder == "big":  # pragma: no cover
                samples.byteswap()
            scanner.feed(samples)
        stderr = proc.stderr.read()
        proc.wait()
    except BaseException:
        proc.kill()
        raise
    finally:
        proc.stdout.close()
        proc.stderr.close()
    if proc.returncode != 0:
        message = stderr.decode("utf-8", "replace")
        raise SilenceError(
            f"ffmpeg failed: {message.strip() or 'unknown error'}")
    result = scanner.finish(plan.start, plan.threshold_db,
                            plan.min_duration)
    result.audio = plan.audio
    if out is None:
        return result
    result.output = out
    result.report_format = report_format
    if report_format == "json":
        # size_bytes is the report's own size; it is null inside
        # the file (unknowable before writing) and set on the
        # returned result once the file lands.
        content = json.dumps(result.to_dict(), indent=2) + "\n"
    else:
        content = format_silence_report(result)
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        raise SilenceError(
            f"cannot write output in {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    result.size_bytes = out.stat().st_size
    return result
