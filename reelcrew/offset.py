"""DC offset / drift for one scene (stdlib + ffmpeg).

The loudness, peaks, crest and stereo commands describe how
loud a scene's fitted soundtrack is and where it sits; this
command describes whether it sits on zero.  A DC offset -- a
non-zero mean sample value, from a faulty interface, a
one-sided edit, or a badly rendered synth -- wastes headroom
on one side, makes fades and cuts click, and fools meters
and normalizers.  The exact track that sits under the film
-- trimmed, padded with silence (or looped),
volume-adjusted and faded to the scene (or to a
``start``/``duration`` trim window) -- is measured overall,
per channel, pooled across channels, and in fixed windows
(default 0.5 s, ``--window``; the last window may be short):

- the mean (the DC offset itself), signed linear and as
  dBFS of its magnitude, per channel and pooled.  The pooled
  mean can hide opposite offsets cancelling between
  channels, so the verdict always reads the worst channel,
  never the pooled mean alone;
- sample peak and RMS before DC removal, and after removing
  each channel's own mean (the correction an editor's
  DC-removal / high-pass step would make): the peak after
  removal comes from the signed extremes, the RMS after from
  the variance, so both are exact, not estimates.  The
  headroom the offset costs is the difference in dB;
- the share of the track's power that is DC
  (``mean**2 / rms**2``) and the offset level against the
  RMS level, so a small offset on a quiet track still reads
  honestly;
- per window, each channel's mean and the pooled mean, the
  drift of each channel's window mean away from its overall
  mean, and the worst-drift and worst-offset windows -- an
  offset that wanders (a slowly shifting baseline, a
  one-sided passage) is findable even when the overall mean
  looks clean;
- a plain verdict from the worst channel's offset magnitude:
  under -60 dBFS negligible, under -40 dBFS small, under
  -20 dBFS noticeable (remove it before mastering), at or
  over -20 dBFS severe.  Digital silence verdicts as
  silence, not as a clean bill of health.

dBFS values are ``20 * log10(linear)`` and are ``None``
(JSON ``null``, an empty CSV field) for an exact zero rather
than a made-up floor.  With no audio track the fitted track
is the exact-length silence placeholder the soundtrack
export would write, so every number reports honest zeros
instead of an error; a missing ``--audio`` file is an error (``AudioError`` for a missing
file, ``OffsetError`` for an undecodable one), as in the
sibling commands.

Decoding is the only ffmpeg step, shared with the loudness
command so the fitting can never drift: the fitted track is
decoded to raw float samples and scanned in a streaming pass
here.  Everything is validated before any output is touched,
and an optional report file (``.json``, ``.csv`` or ``.txt``)
lands via a temporary file moved into place only on success,
so a failed scan never leaves a partial report behind and
never clobbers a previous one (or the source audio file).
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
from dataclasses import dataclass, field
from pathlib import Path

from .audio import AudioTrack
from .loudness import (SAMPLE_RATES, LoudnessError, LoudnessPlan,
                       build_loudness_command, loudness_plan)
from .scene import Scene

__all__ = ["OffsetError", "OffsetPlan", "ChannelOffset",
           "OffsetWindow", "OffsetResult", "offset_plan",
           "build_offset_command", "offset_pcm", "measure_offset",
           "format_offset_report", "format_offset_csv",
           "infer_offset_format", "offset_verdict", "SAMPLE_RATES",
           "REPORT_FORMATS", "DEFAULT_SAMPLE_RATE",
           "DEFAULT_WINDOW", "MAX_WINDOWS",
           "NEGLIGIBLE_DBFS", "SMALL_DBFS", "NOTICEABLE_DBFS"]

DEFAULT_SAMPLE_RATE = 48000
REPORT_FORMATS = ("json", "csv", "txt")
DEFAULT_WINDOW = 0.5          # drift window, seconds
# A window so small it would produce more windows than this is
# refused (it could only come from a typo); widen the window.
MAX_WINDOWS = 1000000
# Verdict thresholds on |mean| in dBFS (see module docstring).
NEGLIGIBLE_DBFS = -60.0
SMALL_DBFS = -40.0
NOTICEABLE_DBFS = -20.0


class OffsetError(ValueError):
    """Raised when offset options are invalid or decoding fails."""


def _dbfs(linear: float | None) -> float | None:
    """dBFS of a linear level; None for exact zero / no value."""
    if linear is None or linear <= 0:
        return None
    return 20.0 * math.log10(linear)


def offset_verdict(mean: float, peak: float) -> str:
    """The plain-words reading of one offset magnitude."""
    if peak == 0.0:
        return "silence"
    level = _dbfs(abs(mean))
    if level is None or level < NEGLIGIBLE_DBFS:
        return "negligible DC offset"
    if level < SMALL_DBFS:
        return "small DC offset"
    if level < NOTICEABLE_DBFS:
        return "noticeable DC offset (remove before mastering)"
    return "severe DC offset (remove before mastering)"


@dataclass(frozen=True)
class ChannelOffset:
    """DC numbers for one channel (or every channel pooled).

    ``channel`` is 1-based, or None for the pooled scope.  The
    pooled ``mean`` averages every sample of every channel;
    its after-removal numbers remove each channel's own mean
    (the real correction), so opposite offsets cannot cancel
    their way to a clean pooled reading.
    """

    channel: int | None
    samples: int                  # samples measured in this scope
    mean: float                   # signed DC offset
    peak_before: float            # largest |sample|, as fitted
    rms_before: float
    peak_after: float             # largest |sample - channel mean|
    rms_after: float              # RMS with the mean removed
    min_sample: float             # most negative sample
    max_sample: float             # most positive sample
    # Exact DC power share when pooled (per-channel means, so
    # cancellation cannot hide it); computed for one channel.
    _dc_energy_fraction: float | None = field(
        default=None, repr=False, compare=False)

    @property
    def mean_dbfs(self) -> float | None:
        """dBFS of the offset magnitude; None for exact zero."""
        return _dbfs(abs(self.mean))

    @property
    def mean_percent_fs(self) -> float:
        """The offset as a signed percentage of full scale."""
        return self.mean * 100.0

    @property
    def peak_before_dbfs(self) -> float | None:
        return _dbfs(self.peak_before)

    @property
    def rms_before_dbfs(self) -> float | None:
        return _dbfs(self.rms_before)

    @property
    def peak_after_dbfs(self) -> float | None:
        return _dbfs(self.peak_after)

    @property
    def rms_after_dbfs(self) -> float | None:
        return _dbfs(self.rms_after)

    @property
    def peak_reduction_db(self) -> float | None:
        """Headroom DC removal returns; None if either is zero."""
        before, after = self.peak_before_dbfs, self.peak_after_dbfs
        if before is None or after is None:
            return None
        return before - after

    @property
    def rms_reduction_db(self) -> float | None:
        before, after = self.rms_before_dbfs, self.rms_after_dbfs
        if before is None or after is None:
            return None
        return before - after

    @property
    def dc_energy_fraction(self) -> float | None:
        """Share of power that is DC; None for digital silence."""
        if self.rms_before <= 0:
            return None
        if self._dc_energy_fraction is not None:
            return self._dc_energy_fraction
        return (self.mean / self.rms_before) ** 2

    @property
    def offset_to_rms_db(self) -> float | None:
        """Offset level against RMS level; None if either zero."""
        mean, rms = self.mean_dbfs, self.rms_before_dbfs
        if mean is None or rms is None:
            return None
        return mean - rms

    @property
    def silent(self) -> bool:
        return self.peak_before == 0.0

    @property
    def verdict(self) -> str:
        return offset_verdict(self.mean, self.peak_before)

    def to_dict(self) -> dict:
        return {
            "channel": self.channel,
            "samples": self.samples,
            "mean": self.mean,
            "mean_dbfs": self.mean_dbfs,
            "mean_percent_fs": self.mean_percent_fs,
            "peak_before": self.peak_before,
            "peak_before_dbfs": self.peak_before_dbfs,
            "rms_before": self.rms_before,
            "rms_before_dbfs": self.rms_before_dbfs,
            "peak_after": self.peak_after,
            "peak_after_dbfs": self.peak_after_dbfs,
            "rms_after": self.rms_after,
            "rms_after_dbfs": self.rms_after_dbfs,
            "peak_reduction_db": self.peak_reduction_db,
            "rms_reduction_db": self.rms_reduction_db,
            "min_sample": self.min_sample,
            "max_sample": self.max_sample,
            "dc_energy_fraction": self.dc_energy_fraction,
            "offset_to_rms_db": self.offset_to_rms_db,
            "silent": self.silent,
            "verdict": self.verdict,
        }


@dataclass(frozen=True)
class OffsetWindow:
    """One window's means and drift, in scene seconds.

    ``drift`` is the largest distance between a channel's
    window mean and that channel's overall mean, in linear
    terms; ``worst_channel`` is the 1-based channel with the
    largest |window mean|.
    """

    index: int
    start: float                  # scene seconds
    end: float
    duration: float
    frames: int                   # samples per channel in it
    channel_means: tuple[float, ...]
    pooled_mean: float
    worst_channel: int            # 1-based, largest |mean|
    drift: float                  # max |window - overall| mean

    @property
    def worst_abs_mean(self) -> float:
        return abs(self.channel_means[self.worst_channel - 1])

    @property
    def worst_mean_dbfs(self) -> float | None:
        return _dbfs(self.worst_abs_mean)

    @property
    def pooled_mean_dbfs(self) -> float | None:
        return _dbfs(abs(self.pooled_mean))

    @property
    def drift_dbfs(self) -> float | None:
        return _dbfs(self.drift)

    def to_dict(self) -> dict:
        return {
            "index": self.index, "start": self.start,
            "end": self.end, "duration": self.duration,
            "frames": self.frames,
            "channel_means": list(self.channel_means),
            "channel_mean_dbfs": [_dbfs(abs(m))
                                   for m in self.channel_means],
            "pooled_mean": self.pooled_mean,
            "pooled_mean_dbfs": self.pooled_mean_dbfs,
            "worst_channel": self.worst_channel,
            "worst_abs_mean": self.worst_abs_mean,
            "worst_mean_dbfs": self.worst_mean_dbfs,
            "drift": self.drift,
            "drift_dbfs": self.drift_dbfs,
        }


@dataclass
class OffsetPlan:
    """A validated offset scan: every number it uses."""

    start: float                  # trim window start, seconds
    duration: float               # trim window length, seconds
    channels: int                 # 1 (mono) or 2 (stereo)
    sample_rate: int
    window: float = DEFAULT_WINDOW
    audio: AudioTrack | None = None

    @property
    def window_frames(self) -> int:
        """Samples per channel in a full window."""
        return max(1, round(self.window * self.sample_rate))

    @property
    def samples(self) -> int:
        """Samples per channel the decode should produce."""
        return max(1, round(self.duration * self.sample_rate))

    @property
    def window_count(self) -> int:
        return -(-self.samples // self.window_frames)


@dataclass
class OffsetResult:
    output: Path | None           # report file, if one was written
    report_format: str | None     # "json" / "csv" / "txt" / None
    duration: float               # scanned seconds (frames / rate)
    start: float                  # trim window start, scene seconds
    sample_rate: int
    channels: int
    frames: int                   # samples per channel scanned
    window: float                 # requested window, seconds
    window_frames: int            # samples per full window
    overall: ChannelOffset        # every channel pooled
    channel_results: tuple[ChannelOffset, ...]
    windows: tuple[OffsetWindow, ...]
    size_bytes: int | None = None  # report file size, if written
    audio: AudioTrack | None = None

    @property
    def window_count(self) -> int:
        return len(self.windows)

    @property
    def silent(self) -> bool:
        return self.overall.silent

    @property
    def worst_channel(self) -> int:
        """1-based channel with the largest |overall mean|."""
        return max(self.channel_results,
                   key=lambda c: abs(c.mean)).channel

    @property
    def max_abs_mean(self) -> float:
        return max(abs(c.mean) for c in self.channel_results)

    @property
    def max_abs_mean_dbfs(self) -> float | None:
        return _dbfs(self.max_abs_mean)

    @property
    def verdict(self) -> str:
        """Verdict of the worst channel (never the pooled mean)."""
        worst = self.channel_results[self.worst_channel - 1]
        return worst.verdict

    @property
    def worst_drift_window(self) -> int:
        return max(self.windows, key=lambda w: w.drift).index

    @property
    def worst_offset_window(self) -> int:
        return max(self.windows,
                   key=lambda w: w.worst_abs_mean).index

    @property
    def noticeable_windows(self) -> int:
        """Windows whose worst channel mean reaches -40 dBFS."""
        floor = 10.0 ** (SMALL_DBFS / 20.0)
        return sum(1 for w in self.windows
                   if w.worst_abs_mean >= floor)

    @property
    def severe_windows(self) -> int:
        """Windows whose worst channel mean reaches -20 dBFS."""
        floor = 10.0 ** (NOTICEABLE_DBFS / 20.0)
        return sum(1 for w in self.windows
                   if w.worst_abs_mean >= floor)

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
            "window_count": self.window_count,
            "overall": self.overall.to_dict(),
            "channel_results": [c.to_dict()
                                for c in self.channel_results],
            "windows": [w.to_dict() for w in self.windows],
            "silent": self.silent,
            "worst_channel": self.worst_channel,
            "max_abs_mean": self.max_abs_mean,
            "max_abs_mean_dbfs": self.max_abs_mean_dbfs,
            "verdict": self.verdict,
            "worst_drift_window": self.worst_drift_window,
            "worst_offset_window": self.worst_offset_window,
            "noticeable_windows": self.noticeable_windows,
            "severe_windows": self.severe_windows,
            "thresholds_dbfs": {
                "negligible_below": NEGLIGIBLE_DBFS,
                "small_below": SMALL_DBFS,
                "noticeable_below": NOTICEABLE_DBFS,
            },
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise OffsetError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise OffsetError(f"{name} must be a finite number, got {value}")
    return value


def _check_channels(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or value not in (1, 2):
        raise OffsetError(
            f"channels must be 1 (mono) or 2 (stereo), got {value!r}")
    return value


def _check_window(value) -> float:
    value = _check_number("window", value)
    if value <= 0:
        raise OffsetError(f"window must be more than 0, got {value:g}")
    return value


def infer_offset_format(output: str | Path) -> str:
    """Report format implied by an output path (.json/.csv/.txt)."""
    suffix = Path(output).suffix.lower().lstrip(".")
    if suffix not in REPORT_FORMATS:
        raise OffsetError(
            f"offset report output must end in .json, .csv or .txt, "
            f"got {Path(output).name!r}")
    return suffix


def offset_plan(scene: Scene, start: float = 0.0,
                duration: float | None = None,
                audio: AudioTrack | None = None,
                channels: int = 2,
                sample_rate: int = DEFAULT_SAMPLE_RATE,
                window: float = DEFAULT_WINDOW) -> OffsetPlan:
    """Validate offset options against ``scene``; pure, writes nothing.

    ``duration`` defaults to the rest of the scene from
    ``start``.  ``audio``, when given, is validated against the
    scanned window's length (fades must fit it, as in the film
    exports); without it the scan is of the silence placeholder
    of exactly the window's length.  ``window`` may exceed the
    scanned length -- then there is one window, honestly short
    -- but a window so small it would produce more than
    ``MAX_WINDOWS`` windows is refused.
    """
    window = _check_window(window)
    try:
        fitted = loudness_plan(
            scene, start=start, duration=duration, audio=audio,
            channels=channels, sample_rate=sample_rate)
    except LoudnessError as exc:
        # Same validation, this command's error type.
        raise OffsetError(str(exc)) from exc
    plan = OffsetPlan(start=fitted.start, duration=fitted.duration,
                      channels=fitted.channels,
                      sample_rate=fitted.sample_rate, window=window,
                      audio=fitted.audio)
    if plan.duration / window > MAX_WINDOWS:
        raise OffsetError(
            f"a {window:g}s window over {plan.duration:g}s would "
            f"produce more than {MAX_WINDOWS} windows; "
            f"widen --window")
    return plan


def build_offset_command(ffmpeg: str, plan: OffsetPlan) -> list[str]:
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
        audio=plan.audio))


class _Accumulator:
    """Running totals for one channel's overall scope."""

    def __init__(self):
        self.samples = 0
        self._sum = 0.0
        self._sumsq = 0.0
        self.min_sample = math.inf
        self.max_sample = -math.inf

    def add(self, value: float) -> None:
        self.samples += 1
        self._sum += value
        self._sumsq += value * value
        if value < self.min_sample:
            self.min_sample = value
        if value > self.max_sample:
            self.max_sample = value

    def finish(self, channel: int | None) -> ChannelOffset:
        count = self.samples
        mean = self._sum / count if count else 0.0
        rms_before = math.sqrt(self._sumsq / count) if count else 0.0
        # Variance is exact: E[x^2] - mean^2 (clamped for the
        # constant-signal case, where rounding could go negative).
        variance = max(0.0, rms_before ** 2 - mean ** 2)
        if variance <= rms_before ** 2 * 1e-12:
            # Constant signal: the residue is float rounding
            # (below f32 precision), not real AC energy.
            variance = 0.0
        low = self.min_sample if count else 0.0
        high = self.max_sample if count else 0.0
        return ChannelOffset(
            channel=channel, samples=count, mean=mean,
            peak_before=max(abs(low), abs(high)),
            rms_before=rms_before,
            peak_after=max(abs(high - mean), abs(low - mean)),
            rms_after=math.sqrt(variance),
            min_sample=low, max_sample=high)


def _pooled(channels: list[ChannelOffset]) -> ChannelOffset:
    """Pool per-channel scopes (equal frame counts per channel).

    The pooled mean averages all samples; after-removal peak
    is the largest per-channel after-removal peak and
    after-removal RMS pools the per-channel variances, because
    the correction removes each channel's own mean.
    """
    count = sum(c.samples for c in channels)
    mean = (sum(c.mean * c.samples for c in channels) / count
            if count else 0.0)
    rms_before = math.sqrt(
        sum(c.rms_before ** 2 * c.samples for c in channels) / count
    ) if count else 0.0
    rms_after = math.sqrt(
        sum(c.rms_after ** 2 * c.samples for c in channels) / count
    ) if count else 0.0
    pooled = ChannelOffset(
        channel=None, samples=count, mean=mean,
        peak_before=max(c.peak_before for c in channels),
        rms_before=rms_before,
        peak_after=max(c.peak_after for c in channels),
        rms_after=rms_after,
        min_sample=min(c.min_sample for c in channels),
        max_sample=max(c.max_sample for c in channels),
        _dc_energy_fraction=(
            sum(c.mean ** 2 * c.samples for c in channels)
            / sum(c.rms_before ** 2 * c.samples for c in channels)
            if count and rms_before > 0 else None))
    return pooled


class _Scanner:
    """Streaming offset scan over interleaved floats.

    Fed chunk by chunk (a whole buffer is one chunk); keeps
    only the per-channel overall totals, the open window's
    per-channel sums, and the finished windows' means.  Drift
    is stamped at ``finish`` once the overall means are known.
    """

    def __init__(self, channels: int, sample_rate: int,
                 window: float = DEFAULT_WINDOW):
        self.channels = channels
        self.sample_rate = sample_rate
        self.window = window
        self.window_frames = max(1, round(window * sample_rate))
        self.frames = 0
        self._overall = [_Accumulator() for _ in range(channels)]
        self._win_sums = [0.0] * channels
        self._win_frames = 0
        self._raw_windows: list[tuple[int, tuple[float, ...]]] = []

    def feed(self, samples) -> None:
        channels = self.channels
        for base in range(0, len(samples) - channels + 1, channels):
            for channel in range(channels):
                value = samples[base + channel]
                self._overall[channel].add(value)
                self._win_sums[channel] += value
            self.frames += 1
            self._win_frames += 1
            if self._win_frames == self.window_frames:
                self._close()

    def _close(self) -> None:
        if self._win_frames == 0:
            return
        means = tuple(total / self._win_frames
                      for total in self._win_sums)
        self._raw_windows.append((self._win_frames, means))
        self._win_sums = [0.0] * self.channels
        self._win_frames = 0

    def finish(self, start: float) -> OffsetResult:
        self._close()
        if self.frames == 0:
            raise OffsetError("no audio samples were decoded")
        channel_results = tuple(
            acc.finish(index + 1)
            for index, acc in enumerate(self._overall))
        windows = []
        first = 0
        for index, (frames, means) in enumerate(self._raw_windows):
            drift = max(abs(means[ch] - channel_results[ch].mean)
                        for ch in range(self.channels))
            worst = max(range(self.channels),
                        key=lambda ch: abs(means[ch]))
            windows.append(OffsetWindow(
                index=index,
                start=start + first / self.sample_rate,
                end=start + (first + frames) / self.sample_rate,
                duration=frames / self.sample_rate, frames=frames,
                channel_means=means,
                pooled_mean=sum(means) / self.channels,
                worst_channel=worst + 1, drift=drift))
            first += frames
        return OffsetResult(
            output=None, report_format=None,
            duration=self.frames / self.sample_rate, start=start,
            sample_rate=self.sample_rate, channels=self.channels,
            frames=self.frames, window=self.window,
            window_frames=self.window_frames,
            overall=_pooled(list(channel_results)),
            channel_results=channel_results,
            windows=tuple(windows))


def offset_pcm(data: bytes, channels: int, sample_rate: int,
               start: float = 0.0,
               window: float = DEFAULT_WINDOW) -> OffsetResult:
    """Scan interleaved f32le samples directly (pure, no ffmpeg).

    ``data`` is raw little-endian float samples as the decode
    command writes them; trailing partial samples are ignored.
    ``start`` is the trim window's offset in scene seconds,
    carried into the result and its windows.  The result's
    ``output``/``audio`` are None -- this is the scan core
    :func:`measure_offset` streams into.  Empty input (no
    complete frame) is an error, never a fake zero reading.
    """
    channels = _check_channels(channels)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) \
            or not 1000 <= sample_rate <= 192000:
        raise OffsetError(
            f"sample-rate must be 1000..192000, got {sample_rate!r}")
    window = _check_window(window)
    start = _check_number("start", start)
    if start < 0:
        raise OffsetError(f"start must be 0 or more, got {start:g}")
    samples = array("f")
    usable = len(data) - (len(data) % (4 * channels))
    samples.frombytes(data[:usable])
    if os.sys.byteorder == "big":  # pragma: no cover - f32le input
        samples.byteswap()
    if len(samples) // channels / sample_rate / window > MAX_WINDOWS:
        raise OffsetError(
            f"a {window:g}s window over "
            f"{len(samples) // channels / sample_rate:g}s would "
            f"produce more than {MAX_WINDOWS} windows; "
            f"widen --window")
    scanner = _Scanner(channels, sample_rate, window)
    scanner.feed(samples)
    return scanner.finish(start)


def _db_text(value: float | None) -> str:
    return "-inf" if value is None else f"{value:.2f}"


def _scope_line(label: str, scope: ChannelOffset) -> str:
    return (
        f"{label}: mean {scope.mean:+.6f} "
        f"({_db_text(scope.mean_dbfs)} dBFS, "
        f"{scope.mean_percent_fs:+.2f}% of full scale), "
        f"peak {_db_text(scope.peak_before_dbfs)} -> "
        f"{_db_text(scope.peak_after_dbfs)} dBFS after removal, "
        f"rms {_db_text(scope.rms_before_dbfs)} -> "
        f"{_db_text(scope.rms_after_dbfs)} dBFS")


def format_offset_report(result: OffsetResult) -> str:
    """The human-readable report (the .txt report file's content)."""
    lines = [
        "reelcrew offset report",
        f"window: {result.start:g}s + {result.duration:.3f}s, "
        f"{result.channels} channel(s), {result.sample_rate} Hz, "
        f"{result.frames} frames, {result.window_count} "
        f"window(s) of {result.window:g}s",
        f"audio: {result.audio.path if result.audio else 'silence'}",
        _scope_line("pooled", result.overall),
    ]
    for scope in result.channel_results:
        lines.append(_scope_line(f"channel {scope.channel}", scope))
    worst = result.windows[result.worst_drift_window]
    lines.append(
        f"verdict: {result.verdict} (worst channel "
        f"{result.worst_channel}, |mean| "
        f"{result.max_abs_mean:.6f}, "
        f"{_db_text(result.max_abs_mean_dbfs)} dBFS)")
    lines.append(
        f"worst drift window: {worst.index} "
        f"({worst.start:.3f}s to {worst.end:.3f}s, drift "
        f"{worst.drift:.6f}, {_db_text(worst.drift_dbfs)} dBFS); "
        f"worst offset window: {result.worst_offset_window}; "
        f"{result.noticeable_windows} window(s) at/over "
        f"{SMALL_DBFS:g} dBFS, {result.severe_windows} at/over "
        f"{NOTICEABLE_DBFS:g} dBFS")
    if result.silent:
        lines.append("the whole window is digital silence")
    return "\n".join(lines) + "\n"


def format_offset_csv(result: OffsetResult) -> str:
    """The per-window data as CSV (the .csv report's content).

    One row per window; undefined dBFS values (an exact-zero
    mean or drift) are empty fields.  Per-channel mean columns
    follow the channel count.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    header = ["index", "start", "end", "duration", "frames"]
    for channel in range(1, result.channels + 1):
        header += [f"mean_ch{channel}", f"mean_ch{channel}_dbfs"]
    header += ["pooled_mean", "pooled_mean_dbfs", "worst_channel",
               "worst_abs_mean", "worst_mean_dbfs",
               "drift", "drift_dbfs"]
    writer.writerow(header)

    def field(value):
        return "" if value is None else f"{value:.6f}"

    for window in result.windows:
        row = [window.index, f"{window.start:.6f}",
               f"{window.end:.6f}", f"{window.duration:.6f}",
               window.frames]
        for mean in window.channel_means:
            row += [f"{mean:.6f}", field(_dbfs(abs(mean)))]
        row += [f"{window.pooled_mean:.6f}",
                field(window.pooled_mean_dbfs),
                window.worst_channel,
                f"{window.worst_abs_mean:.6f}",
                field(window.worst_mean_dbfs),
                f"{window.drift:.6f}", field(window.drift_dbfs)]
        writer.writerow(row)
    return buffer.getvalue()


def measure_offset(scene: Scene, output: str | Path | None = None,
                   start: float = 0.0, duration: float | None = None,
                   audio: AudioTrack | None = None,
                   channels: int = 2,
                   sample_rate: int = DEFAULT_SAMPLE_RATE,
                   window: float = DEFAULT_WINDOW) -> OffsetResult:
    """Measure DC offset/drift in ``scene``'s fitted soundtrack.

    Options are validated (see :func:`offset_plan`) and ffmpeg
    is located before any output is touched.  With ``output``
    the report is also written there -- ``.json`` for the full
    machine-readable data, ``.csv`` for one row per window,
    ``.txt`` for the human summary -- via a temporary file
    moved into place only when decoding, scanning and writing
    succeed, so failures leave no partial report and keep any
    previous file intact.  With no ``audio`` the exact-length
    silence placeholder is measured (honest zeros); a missing
    audio file raises ``AudioError`` and an undecodable one
    :class:`OffsetError`.
    """
    out = Path(output) if output is not None else None
    report_format = infer_offset_format(out) if out is not None else None
    plan = offset_plan(scene, start=start, duration=duration,
                       audio=audio, channels=channels,
                       sample_rate=sample_rate, window=window)
    if out is not None and out.is_dir():
        raise OffsetError(f"output path is a directory: {out}")
    if (out is not None and plan.audio is not None
            and Path(plan.audio.path).resolve() == out.resolve()):
        raise OffsetError(
            "output would overwrite the source audio file; "
            "choose a different -o path")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise OffsetError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "decode audio for offset measurement")
    scanner = _Scanner(plan.channels, plan.sample_rate, plan.window)
    proc = subprocess.Popen(build_offset_command(ffmpeg, plan),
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
        raise OffsetError(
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
        content = format_offset_csv(result)
    else:
        content = format_offset_report(result)
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        raise OffsetError(
            f"cannot write output in {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    result.size_bytes = out.stat().st_size
    return result
