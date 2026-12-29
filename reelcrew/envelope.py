"""Amplitude-envelope measurement for one scene (stdlib + ffmpeg).

The peaks command exports every window's level and the
crest command summarises level percentiles; this command
reads the *shape* of a fitted soundtrack's loudness over
time -- its amplitude envelope.  The exact track that sits
under the film -- trimmed, padded with silence (or looped),
volume-adjusted and faded to the scene (or to a
``start``/``duration`` trim window) -- is cut into fixed
windows (default 0.01 s, ``--window``; the last may be
short) and each window's peak and RMS are measured per
channel and pooled across channels (a pooled window's RMS
is over every channel's samples in it, its peak the largest
sample in any channel, as in the peaks command).

Per channel and pooled it reports the window count, the
sample peak and overall RMS, the mean, median, smallest and
largest window RMS, the loudest window (largest window
RMS; the first such window on a tie) with its index, start
and end times and its peak, and the envelope's attack and
decay character.  Attack is read against the loudest
window's RMS: ``time_to_90_percent`` is the start of the
first window reaching at least 90% of it, and
``attack_seconds`` is the classic 10%-to-90% rise -- from
the start of the first window reaching 10% to that 90%
window, so a signal that starts loud attacks in 0 s however
long the window is.  Decay is the fall after the peak:
``decay_time`` is the start of the first window *after* the
loudest one whose RMS is at most 10% of the loudest, and
``decay_seconds`` measures it from the loudest window's
start; a signal that never falls that far (or whose
loudest window is the last) reports both as ``None`` (JSON
``null``, an empty CSV field), never made up.  Also
reported: the dynamic envelope range -- the largest window
RMS over the smallest *non-silent* window RMS, in dB, so
digital-silence windows never make the range infinite --
and how many windows (and what percentage) sit below
-40 dBFS window RMS, silence included.  The plain verdict
names the pooled dynamic range: ``silence`` for digital
silence, then ``steady`` (under 3 dB), ``gentle`` (under
12 dB), ``dynamic`` (under 30 dB) and ``wide-dynamic``.

Decoding is the only ffmpeg step, shared with the loudness
command so the fitting can never drift: the fitted track is
decoded to raw float samples and scanned in a streaming
pass here, keeping only the open window's totals and the
finished windows' RMS/peak per channel (the median needs
them; a window so small it would produce more than
``MAX_WINDOWS`` windows is refused, as in the peaks
command).  Everything is validated before any output is
touched, and an optional report file (``.json``, ``.csv``
or ``.txt``) lands via a temporary file moved into place
only on success, so a failed scan never leaves a partial
report behind and never clobbers a previous one (or the
source audio file).  With no audio track the fitted track
is the exact-length silence placeholder the soundtrack
export would write, so every number reports honest zeros
instead of an error; a missing ``--audio`` file is an error
(``AudioError`` for a missing file, ``EnvelopeError`` for
an undecodable one), as in the sibling commands.
"""

from __future__ import annotations

import csv
import io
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
from .loudness import (SAMPLE_RATES, LoudnessError, LoudnessPlan,
                       build_loudness_command, loudness_plan)
from .scene import Scene

__all__ = ["EnvelopeError", "EnvelopePlan", "ChannelEnvelope",
           "EnvelopeResult", "envelope_plan",
           "build_envelope_command", "envelope_pcm",
           "measure_envelope", "format_envelope_report",
           "format_envelope_csv", "infer_envelope_format",
           "envelope_verdict",
           "SAMPLE_RATES", "REPORT_FORMATS",
           "DEFAULT_SAMPLE_RATE", "DEFAULT_WINDOW", "MAX_WINDOWS",
           "ATTACK_FRACTION", "DECAY_FRACTION",
           "QUIET_THRESHOLD_DBFS"]

DEFAULT_SAMPLE_RATE = 48000
DEFAULT_WINDOW = 0.01
REPORT_FORMATS = ("json", "csv", "txt")
# Guard against accidental enormous scans (a microsecond
# window over an hour); widen the window instead.
MAX_WINDOWS = 1000000
ATTACK_FRACTION = 0.9         # attack reaches this share of peak RMS
DECAY_FRACTION = 0.1          # decay falls to this share of peak RMS
QUIET_THRESHOLD_DBFS = -40.0  # window RMS below this counts as quiet


class EnvelopeError(ValueError):
    """Raised when envelope options are invalid or decoding fails."""


def _dbfs(linear: float) -> float | None:
    """dBFS of a linear level; None for digital silence."""
    return 20.0 * math.log10(linear) if linear > 0 else None


def envelope_verdict(peak: float,
                     dynamic_range_db: float | None) -> str:
    """The plain-words reading of one scope's envelope range."""
    if peak == 0.0 or dynamic_range_db is None:
        return "silence"
    if dynamic_range_db < 3.0:
        return "steady"
    if dynamic_range_db < 12.0:
        return "gentle"
    if dynamic_range_db < 30.0:
        return "dynamic"
    return "wide-dynamic"


@dataclass(frozen=True)
class ChannelEnvelope:
    """Amplitude-envelope numbers for one channel (or pooled).

    ``channel`` is 1-based, or None for the pooled scope
    (whose windows pool every channel's samples).  Window
    times are window-relative seconds (the trim window's
    start is carried on the result, not added here, as in
    the zerocross command).  ``loudest_window_*`` names the
    window with the largest RMS (first on a tie);
    ``time_to_90_percent`` / ``attack_seconds`` read the
    rise to it and ``decay_time`` / ``decay_seconds`` the
    fall after it (see the module docstring for the exact
    definitions).  ``dynamic_range_db`` is the largest over
    the smallest non-silent window RMS.  Undefined numbers
    (silence, or a decay that never happens) are None,
    never made up.
    """

    channel: int | None
    samples: int                  # samples measured in this scope
    windows: int                  # envelope windows measured
    peak: float                   # largest |sample|
    rms: float                    # RMS over every sample
    mean_window_rms: float
    median_window_rms: float
    min_window_rms: float
    min_non_silent_window_rms: float | None
    max_window_rms: float
    dynamic_range_db: float | None
    loudest_window_index: int
    loudest_window_start: float   # window-relative seconds
    loudest_window_end: float
    loudest_window_rms: float     # == max_window_rms
    loudest_window_peak: float
    time_to_10_percent: float | None
    time_to_90_percent: float | None
    attack_seconds: float | None  # 10% window start -> 90% start
    decay_time: float | None      # first <=10% window after peak
    decay_seconds: float | None   # loudest start -> decay_time
    quiet_windows: int            # window RMS below -40 dBFS
    quiet_window_percent: float

    @property
    def peak_dbfs(self) -> float | None:
        return _dbfs(self.peak)

    @property
    def rms_dbfs(self) -> float | None:
        return _dbfs(self.rms)

    @property
    def mean_window_rms_dbfs(self) -> float | None:
        return _dbfs(self.mean_window_rms)

    @property
    def median_window_rms_dbfs(self) -> float | None:
        return _dbfs(self.median_window_rms)

    @property
    def max_window_rms_dbfs(self) -> float | None:
        return _dbfs(self.max_window_rms)

    @property
    def min_non_silent_window_rms_dbfs(self) -> float | None:
        if self.min_non_silent_window_rms is None:
            return None
        return _dbfs(self.min_non_silent_window_rms)

    @property
    def silent(self) -> bool:
        return self.peak == 0.0

    @property
    def verdict(self) -> str:
        return envelope_verdict(self.peak, self.dynamic_range_db)

    def to_dict(self) -> dict:
        return {
            "channel": self.channel,
            "samples": self.samples,
            "windows": self.windows,
            "peak": self.peak,
            "peak_dbfs": self.peak_dbfs,
            "rms": self.rms,
            "rms_dbfs": self.rms_dbfs,
            "mean_window_rms": self.mean_window_rms,
            "mean_window_rms_dbfs": self.mean_window_rms_dbfs,
            "median_window_rms": self.median_window_rms,
            "median_window_rms_dbfs": self.median_window_rms_dbfs,
            "min_window_rms": self.min_window_rms,
            "min_non_silent_window_rms":
                self.min_non_silent_window_rms,
            "min_non_silent_window_rms_dbfs":
                self.min_non_silent_window_rms_dbfs,
            "max_window_rms": self.max_window_rms,
            "max_window_rms_dbfs": self.max_window_rms_dbfs,
            "dynamic_range_db": self.dynamic_range_db,
            "loudest_window_index": self.loudest_window_index,
            "loudest_window_start": self.loudest_window_start,
            "loudest_window_end": self.loudest_window_end,
            "loudest_window_rms": self.loudest_window_rms,
            "loudest_window_peak": self.loudest_window_peak,
            "time_to_10_percent": self.time_to_10_percent,
            "time_to_90_percent": self.time_to_90_percent,
            "attack_seconds": self.attack_seconds,
            "decay_time": self.decay_time,
            "decay_seconds": self.decay_seconds,
            "quiet_windows": self.quiet_windows,
            "quiet_window_percent": self.quiet_window_percent,
            "silent": self.silent,
            "verdict": self.verdict,
        }


@dataclass
class EnvelopePlan:
    """A validated envelope scan: every number it uses."""

    start: float                  # trim window start, seconds
    duration: float               # trim window length, seconds
    channels: int                 # 1 (mono) or 2 (stereo)
    sample_rate: int
    window: float = DEFAULT_WINDOW
    audio: AudioTrack | None = None

    @property
    def samples(self) -> int:
        """Samples per channel the decode should produce."""
        return max(1, round(self.duration * self.sample_rate))

    @property
    def window_frames(self) -> int:
        """Samples per channel in a full envelope window."""
        return max(1, round(self.window * self.sample_rate))

    @property
    def window_count(self) -> int:
        """Windows the scan will produce (last may be short)."""
        return -(-self.samples // self.window_frames)


@dataclass
class EnvelopeResult:
    output: Path | None           # report file, if one was written
    report_format: str | None     # "json" / "csv" / "txt" / None
    duration: float               # scanned seconds (frames / rate)
    start: float                  # trim window start, scene seconds
    sample_rate: int
    channels: int
    frames: int                   # samples per channel scanned
    window: float                 # requested window, seconds
    window_frames: int            # samples per full window
    overall: ChannelEnvelope      # every channel pooled
    channel_results: tuple[ChannelEnvelope, ...]
    size_bytes: int | None = None  # report file size, if written
    audio: AudioTrack | None = None

    @property
    def silent(self) -> bool:
        return self.overall.silent

    @property
    def verdict(self) -> str:
        return self.overall.verdict

    @property
    def loudest_window_start(self) -> float:
        return self.overall.loudest_window_start

    @property
    def attack_seconds(self) -> float | None:
        return self.overall.attack_seconds

    @property
    def decay_seconds(self) -> float | None:
        return self.overall.decay_seconds

    @property
    def dynamic_range_db(self) -> float | None:
        return self.overall.dynamic_range_db

    @property
    def quiet_window_percent(self) -> float:
        return self.overall.quiet_window_percent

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
            "window": self.window,
            "window_frames": self.window_frames,
            "overall": self.overall.to_dict(),
            "channel_results": [c.to_dict()
                                for c in self.channel_results],
            "silent": self.silent,
            "verdict": self.verdict,
            "loudest_window_start": self.loudest_window_start,
            "attack_seconds": self.attack_seconds,
            "decay_seconds": self.decay_seconds,
            "dynamic_range_db": self.dynamic_range_db,
            "quiet_window_percent": self.quiet_window_percent,
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EnvelopeError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise EnvelopeError(
            f"{name} must be a finite number, got {value}")
    return value


def _check_window(value) -> float:
    value = _check_number("window", value)
    if value <= 0:
        raise EnvelopeError(
            f"window must be more than 0, got {value:g}")
    return value


def _check_channels(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or value not in (1, 2):
        raise EnvelopeError(
            f"channels must be 1 (mono) or 2 (stereo), got {value!r}")
    return value


def infer_envelope_format(output: str | Path) -> str:
    """Report format implied by an output path (.json/.csv/.txt)."""
    suffix = Path(output).suffix.lower().lstrip(".")
    if suffix not in REPORT_FORMATS:
        raise EnvelopeError(
            f"envelope report output must end in .json, .csv or "
            f".txt, got {Path(output).name!r}")
    return suffix


def envelope_plan(scene: Scene, start: float = 0.0,
                  duration: float | None = None,
                  audio: AudioTrack | None = None,
                  channels: int = 2,
                  sample_rate: int = DEFAULT_SAMPLE_RATE,
                  window: float = DEFAULT_WINDOW) -> EnvelopePlan:
    """Validate envelope options against ``scene``; pure.

    ``duration`` defaults to the rest of the scene from
    ``start``.  ``audio``, when given, is validated against
    the scanned window's length (fades must fit it, as in
    the film exports); without it the scan is of the silence
    placeholder of exactly the window's length.  ``window``
    may exceed the scanned length -- then there is one
    envelope window, honestly short -- but a window so small
    it would produce more than ``MAX_WINDOWS`` windows is
    refused.
    """
    window = _check_window(window)
    try:
        fitted = loudness_plan(
            scene, start=start, duration=duration, audio=audio,
            channels=channels, sample_rate=sample_rate)
    except LoudnessError as exc:
        # Same validation, this command's error type.
        raise EnvelopeError(str(exc)) from exc
    plan = EnvelopePlan(start=fitted.start, duration=fitted.duration,
                        channels=fitted.channels,
                        sample_rate=fitted.sample_rate, window=window,
                        audio=fitted.audio)
    if plan.duration / window > MAX_WINDOWS:
        raise EnvelopeError(
            f"a {window:g}s window over {plan.duration:g}s would "
            f"produce more than {MAX_WINDOWS} windows; "
            f"widen --window")
    return plan


def build_envelope_command(ffmpeg: str,
                           plan: EnvelopePlan) -> list[str]:
    """The exact ffmpeg decode command for a plan (pure).

    The fitted track (or ``anullsrc`` silence with no track)
    is decoded to raw little-endian float samples on stdout
    at the plan's rate and channel count, cut to exactly the
    window's length -- the loudness command's decode, shared
    so both commands always scan the track as exported.
    """
    return build_loudness_command(ffmpeg, LoudnessPlan(
        start=plan.start, duration=plan.duration,
        channels=plan.channels, sample_rate=plan.sample_rate,
        audio=plan.audio))


class _Scanner:
    """Streaming envelope scan over interleaved floats.

    Fed chunk by chunk (a whole buffer is one chunk); keeps
    the open window's totals plus each finished window's
    RMS and peak per channel and pooled, so the median and
    the attack/decay reading never need the samples again.
    """

    def __init__(self, channels: int, sample_rate: int,
                 window: float):
        self.channels = channels
        self.sample_rate = sample_rate
        self.window = window
        self.window_frames = max(1, round(window * sample_rate))
        self.frames = 0
        self._win_frames = 0
        self._win_sumsq = [0.0] * channels
        self._win_peaks = [0.0] * channels
        self._sumsq = [0.0] * channels
        self._peaks = [0.0] * channels
        # Finished windows: (rms list, peak list) per channel,
        # plus the pooled scope's own lists.
        self._window_rms: list[list[float]] = \
            [[] for _ in range(channels)]
        self._window_peaks: list[list[float]] = \
            [[] for _ in range(channels)]
        self._pooled_rms: list[float] = []
        self._pooled_peaks: list[float] = []

    def feed(self, samples) -> None:
        channels = self.channels
        for base in range(0, len(samples) - channels + 1, channels):
            for channel in range(channels):
                value = samples[base + channel]
                magnitude = abs(value)
                if magnitude > self._win_peaks[channel]:
                    self._win_peaks[channel] = magnitude
                if magnitude > self._peaks[channel]:
                    self._peaks[channel] = magnitude
                square = value * value
                self._win_sumsq[channel] += square
                self._sumsq[channel] += square
            self._win_frames += 1
            self.frames += 1
            if self._win_frames == self.window_frames:
                self._close()

    def _close(self) -> None:
        frames = self._win_frames
        if frames == 0:
            return
        for channel in range(self.channels):
            self._window_rms[channel].append(
                math.sqrt(self._win_sumsq[channel] / frames))
            self._window_peaks[channel].append(
                self._win_peaks[channel])
        self._pooled_rms.append(math.sqrt(
            sum(self._win_sumsq) / (frames * self.channels)))
        self._pooled_peaks.append(max(self._win_peaks))
        self._win_frames = 0
        self._win_sumsq = [0.0] * self.channels
        self._win_peaks = [0.0] * self.channels

    def _scope(self, channel: int | None, window_rms: list[float],
               window_peaks: list[float], samples: int,
               sum_squares: float, peak: float) -> ChannelEnvelope:
        rate = self.sample_rate
        windows = len(window_rms)
        loudest = max(range(windows), key=lambda i: window_rms[i])
        max_rms = window_rms[loudest]
        ordered = sorted(window_rms)
        middle = windows // 2
        median = (ordered[middle] if windows % 2
                  else (ordered[middle - 1] + ordered[middle]) / 2.0)
        non_silent = [rms for rms in window_rms if rms > 0.0]
        min_non_silent = min(non_silent) if non_silent else None
        dynamic = (20.0 * math.log10(max_rms / min_non_silent)
                   if min_non_silent else None)

        def window_start(index: int) -> float:
            return index * self.window_frames / rate

        time_10 = time_90 = attack = None
        decay_time = decay = None
        if max_rms > 0.0:
            low = DECAY_FRACTION * max_rms
            high = ATTACK_FRACTION * max_rms
            for index, rms in enumerate(window_rms):
                if time_10 is None and rms >= low:
                    time_10 = window_start(index)
                if rms >= high:
                    time_90 = window_start(index)
                    break
            # time_10 is always set: the loudest window itself
            # reaches both thresholds.
            attack = time_90 - time_10
            for index in range(loudest + 1, windows):
                if window_rms[index] <= low:
                    decay_time = window_start(index)
                    decay = decay_time - window_start(loudest)
                    break
        quiet_level = 10.0 ** (QUIET_THRESHOLD_DBFS / 20.0)
        quiet = sum(1 for rms in window_rms if rms < quiet_level)
        loudest_end = min(self.frames / rate,
                          window_start(loudest)
                          + self.window_frames / rate)
        return ChannelEnvelope(
            channel=channel, samples=samples, windows=windows,
            peak=peak,
            rms=math.sqrt(sum_squares / samples) if samples else 0.0,
            mean_window_rms=sum(window_rms) / windows,
            median_window_rms=median,
            min_window_rms=ordered[0],
            min_non_silent_window_rms=min_non_silent,
            max_window_rms=max_rms,
            dynamic_range_db=dynamic,
            loudest_window_index=loudest,
            loudest_window_start=window_start(loudest),
            loudest_window_end=loudest_end,
            loudest_window_rms=max_rms,
            loudest_window_peak=window_peaks[loudest],
            time_to_10_percent=time_10,
            time_to_90_percent=time_90,
            attack_seconds=attack,
            decay_time=decay_time,
            decay_seconds=decay,
            quiet_windows=quiet,
            quiet_window_percent=100.0 * quiet / windows)

    def finish(self, start: float) -> EnvelopeResult:
        self._close()  # the trailing short window, if any
        if self.frames == 0:
            raise EnvelopeError("no audio samples were decoded")
        if len(self._pooled_rms) > MAX_WINDOWS:
            raise EnvelopeError(
                f"more than {MAX_WINDOWS} envelope windows; "
                f"widen --window")
        channel_results = tuple(
            self._scope(index + 1, self._window_rms[index],
                        self._window_peaks[index], self.frames,
                        self._sumsq[index], self._peaks[index])
            for index in range(self.channels))
        overall = self._scope(
            None, self._pooled_rms, self._pooled_peaks,
            self.frames * self.channels, sum(self._sumsq),
            max(self._peaks))
        return EnvelopeResult(
            output=None, report_format=None,
            duration=self.frames / self.sample_rate, start=start,
            sample_rate=self.sample_rate, channels=self.channels,
            frames=self.frames, window=self.window,
            window_frames=self.window_frames, overall=overall,
            channel_results=channel_results)


def envelope_pcm(data: bytes, channels: int, sample_rate: int,
                 start: float = 0.0,
                 window: float = DEFAULT_WINDOW) -> EnvelopeResult:
    """Scan interleaved f32le samples directly (pure, no ffmpeg).

    ``data`` is raw little-endian float samples as the decode
    command writes them; trailing partial samples are
    ignored.  ``start`` is the trim window's offset in scene
    seconds, carried into the result.  The result's
    ``output``/``audio`` are None -- this is the scan core
    :func:`measure_envelope` streams into.  Empty input (no
    complete frame) is an error, never a fake zero reading.
    """
    channels = _check_channels(channels)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) \
            or not 1000 <= sample_rate <= 192000:
        raise EnvelopeError(
            f"sample-rate must be 1000..192000, got {sample_rate!r}")
    start = _check_number("start", start)
    if start < 0:
        raise EnvelopeError(f"start must be 0 or more, got {start:g}")
    window = _check_window(window)
    samples = array("f")
    usable = len(data) - (len(data) % (4 * channels))
    samples.frombytes(data[:usable])
    if os.sys.byteorder == "big":  # pragma: no cover - f32le input
        samples.byteswap()
    scanner = _Scanner(channels, sample_rate, window)
    scanner.feed(samples)
    return scanner.finish(start)


def _seconds_text(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 1000.0:.1f} ms"


def _db_text(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f} dB"


def _scope_line(label: str, scope: ChannelEnvelope) -> str:
    return (f"{label}: {scope.windows} windows, loudest "
            f"#{scope.loudest_window_index} at "
            f"{scope.loudest_window_start:.3f}s (rms "
            f"{scope.loudest_window_rms:.4f}, peak "
            f"{scope.loudest_window_peak:.4f}), attack "
            f"{_seconds_text(scope.attack_seconds)} (90% at "
            f"{_seconds_text(scope.time_to_90_percent)}), decay "
            f"{_seconds_text(scope.decay_seconds)}, dynamic range "
            f"{_db_text(scope.dynamic_range_db)}, mean window rms "
            f"{scope.mean_window_rms:.4f}, median "
            f"{scope.median_window_rms:.4f}, quiet "
            f"{scope.quiet_window_percent:.1f}%, rms "
            f"{scope.rms:.4f}, peak {scope.peak:.4f}")


def format_envelope_report(result: EnvelopeResult) -> str:
    """The human-readable report (the .txt report file's content)."""
    lines = [
        "reelcrew envelope report",
        f"window: {result.start:g}s + {result.duration:.3f}s, "
        f"{result.channels} channel(s), {result.sample_rate} Hz, "
        f"{result.frames} frames, envelope window "
        f"{result.window:g}s ({result.window_frames} frames)",
        f"audio: {result.audio.path if result.audio else 'silence'}",
        _scope_line("pooled", result.overall),
    ]
    for scope in result.channel_results:
        lines.append(_scope_line(f"channel {scope.channel}", scope))
    lines.append(f"verdict: {result.verdict}")
    if result.silent:
        lines.append("the whole window is digital silence")
    elif result.decay_seconds is None:
        lines.append("the envelope never falls to 10% of its "
                     "loudest window after the peak")
    return "\n".join(lines) + "\n"


def format_envelope_csv(result: EnvelopeResult) -> str:
    """The per-scope data as CSV (the .csv report's content).

    One row per scope (pooled first, then each channel);
    undefined values (silence, no decay) are empty fields.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["scope", "channel", "samples", "windows",
                     "peak", "peak_dbfs", "rms", "rms_dbfs",
                     "mean_window_rms", "mean_window_rms_dbfs",
                     "median_window_rms", "median_window_rms_dbfs",
                     "min_window_rms", "min_non_silent_window_rms",
                     "max_window_rms", "max_window_rms_dbfs",
                     "dynamic_range_db", "loudest_window_index",
                     "loudest_window_start", "loudest_window_end",
                     "loudest_window_rms", "loudest_window_peak",
                     "time_to_10_percent", "time_to_90_percent",
                     "attack_seconds", "decay_time",
                     "decay_seconds", "quiet_windows",
                     "quiet_window_percent", "verdict"])
    scopes = [("pooled", result.overall)]
    scopes += [(f"channel {scope.channel}", scope)
               for scope in result.channel_results]
    for label, scope in scopes:
        def number(value):
            return "" if value is None else f"{value:.6f}"

        writer.writerow([
            label, "" if scope.channel is None else scope.channel,
            scope.samples, scope.windows,
            f"{scope.peak:.6f}", number(scope.peak_dbfs),
            f"{scope.rms:.6f}", number(scope.rms_dbfs),
            f"{scope.mean_window_rms:.6f}",
            number(scope.mean_window_rms_dbfs),
            f"{scope.median_window_rms:.6f}",
            number(scope.median_window_rms_dbfs),
            f"{scope.min_window_rms:.6f}",
            number(scope.min_non_silent_window_rms),
            f"{scope.max_window_rms:.6f}",
            number(scope.max_window_rms_dbfs),
            number(scope.dynamic_range_db),
            scope.loudest_window_index,
            f"{scope.loudest_window_start:.6f}",
            f"{scope.loudest_window_end:.6f}",
            f"{scope.loudest_window_rms:.6f}",
            f"{scope.loudest_window_peak:.6f}",
            number(scope.time_to_10_percent),
            number(scope.time_to_90_percent),
            number(scope.attack_seconds),
            number(scope.decay_time),
            number(scope.decay_seconds),
            scope.quiet_windows,
            f"{scope.quiet_window_percent:.6f}",
            scope.verdict])
    return buffer.getvalue()


def measure_envelope(scene: Scene, output: str | Path | None = None,
                     start: float = 0.0, duration: float | None = None,
                     audio: AudioTrack | None = None,
                     channels: int = 2,
                     sample_rate: int = DEFAULT_SAMPLE_RATE,
                     window: float = DEFAULT_WINDOW,
                     ) -> EnvelopeResult:
    """Measure the amplitude envelope of ``scene``'s soundtrack.

    Options are validated (see :func:`envelope_plan`) and
    ffmpeg is located before any output is touched.  With
    ``output`` the report is also written there -- ``.json``
    for the full machine-readable data, ``.csv`` for one row
    per scope, ``.txt`` for the human summary -- via a
    temporary file moved into place only when decoding,
    scanning and writing succeed, so failures leave no
    partial report and keep any previous file intact.  With
    no ``audio`` the exact-length silence placeholder is
    measured (honest zeros); a missing audio file raises
    ``AudioError`` and an undecodable one
    :class:`EnvelopeError`.
    """
    out = Path(output) if output is not None else None
    report_format = (infer_envelope_format(out)
                     if out is not None else None)
    plan = envelope_plan(scene, start=start, duration=duration,
                         audio=audio, channels=channels,
                         sample_rate=sample_rate, window=window)
    if out is not None and out.is_dir():
        raise EnvelopeError(f"output path is a directory: {out}")
    if (out is not None and plan.audio is not None
            and Path(plan.audio.path).resolve() == out.resolve()):
        raise EnvelopeError(
            "output would overwrite the source audio file; "
            "choose a different -o path")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise EnvelopeError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "decode audio for envelope measurement")
    scanner = _Scanner(plan.channels, plan.sample_rate, plan.window)
    proc = subprocess.Popen(build_envelope_command(ffmpeg, plan),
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
        raise EnvelopeError(
            f"ffmpeg failed: {message.strip() or 'unknown error'}")
    result = scanner.finish(plan.start)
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
    elif report_format == "csv":
        content = format_envelope_csv(result)
    else:
        content = format_envelope_report(result)
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        raise EnvelopeError(
            f"cannot write output in {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    result.size_bytes = out.stat().st_size
    return result
