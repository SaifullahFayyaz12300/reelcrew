"""Crest factor / dynamic range for one scene (stdlib + ffmpeg).

The loudness command sums a scene's fitted soundtrack up for a
platform target and the peaks command exports its level over
time; this command describes the *shape* of its levels: how far
the peaks stand above the body of the track, and where the body
actually sits.  The exact track that sits under the film --
trimmed, padded with silence (or looped), volume-adjusted and
faded to the scene (or to a ``start``/``duration`` trim
window) -- is measured overall and per channel:

- sample peak and RMS, linear and dBFS, and the crest factor
  between them (peak dBFS minus RMS dBFS): a squashed,
  heavily limited bed sits near a few dB, an open recording
  with real transients far higher;
- percentile levels of the sample magnitudes (default p10,
  p25, p50, p75, p90, p95, p99, p99.9): p50 is the median
  sample magnitude, p95 the level only the loudest twentieth
  of samples pass -- the distribution behind the two summary
  numbers, so a track that is quiet with one huge hit reads
  differently from one that is loud throughout;
- a dynamic-range estimate: p95 minus p10, in dB, of the
  RMS level of fixed windows (default 0.1 s, ``--window``) --
  how far the loud passages stand above the quiet ones over
  time, which sample magnitudes alone cannot say (a steady
  tone's samples still cross zero).  Only full windows count,
  except a scan shorter than one window, which is its own
  single window;
- headroom under full scale, the exact-zero (digital silence)
  share of samples, samples at/over full scale, mean absolute
  level and DC offset.

Percentiles come from streaming histograms of magnitudes in
0.01 dB bins, so even an hour-long window never buffers the
whole track and a reported percentile is within a bin width
(0.01 dB) of the exact order statistic; p100 is the exact
peak.  Magnitudes under -120 dBFS (below any 16-bit noise
floor) group at that floor.  dBFS values are
``20 * log10(linear)`` and are ``None`` (JSON ``null``, an
empty CSV field) for digital silence rather than a made-up
floor, and the dynamic-range estimate is ``None`` when the
p10 window RMS itself is silence (the range down to nothing
is not a finite number worth inventing).
With no audio track the fitted track is the exact-length
silence placeholder the soundtrack export would write, so
every number reports honest zeros instead of an error.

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
from dataclasses import dataclass
from pathlib import Path

from .audio import AudioTrack
from .loudness import (SAMPLE_RATES, LoudnessError, LoudnessPlan,
                       build_loudness_command, loudness_plan)
from .scene import Scene

__all__ = ["CrestError", "CrestPlan", "PercentileLevel",
           "ChannelCrest", "CrestResult", "crest_plan",
           "build_crest_command", "crest_pcm", "measure_crest",
           "format_crest_report", "format_crest_csv",
           "infer_crest_format", "parse_percentiles",
           "SAMPLE_RATES", "REPORT_FORMATS",
           "DEFAULT_PERCENTILES", "DEFAULT_SAMPLE_RATE",
           "MAX_PERCENTILES", "DEFAULT_WINDOW"]

DEFAULT_SAMPLE_RATE = 48000
DEFAULT_PERCENTILES = (10.0, 25.0, 50.0, 75.0, 90.0, 95.0,
                       99.0, 99.9)
REPORT_FORMATS = ("json", "csv", "txt")
MAX_PERCENTILES = 32
DEFAULT_WINDOW = 0.1          # RMS window for dynamic range
# Histogram of magnitudes: 0.01 dB bins from -120 dBFS to
# +60 dBFS (float samples can sit over full scale); exact
# zeros and anything under the floor are counted apart.
_BIN_DB = 0.01
_BIN_MIN_DB = -120.0
_BIN_COUNT = 18000


class CrestError(ValueError):
    """Raised when crest options are invalid or decoding fails."""


def _dbfs(linear: float) -> float | None:
    """dBFS of a linear level; None for digital silence."""
    return 20.0 * math.log10(linear) if linear > 0 else None


@dataclass(frozen=True)
class PercentileLevel:
    """One percentile of the sample-magnitude distribution."""

    percentile: float             # e.g. 95.0 for p95
    level: float                  # linear sample magnitude
    dbfs: float | None            # None when the level is zero

    def to_dict(self) -> dict:
        return {"percentile": self.percentile,
                "level": self.level, "dbfs": self.dbfs}


@dataclass(frozen=True)
class ChannelCrest:
    """Level-shape numbers for one channel (or all pooled)."""

    channel: int | None           # 1-based; None = overall pooled
    samples: int                  # samples measured in this scope
    peak: float                   # largest |sample|
    rms: float                    # root mean square
    mean_abs: float               # mean |sample|
    dc_offset: float              # mean signed sample
    percentiles: tuple[PercentileLevel, ...]
    dynamic_range_db: float | None  # window-RMS p95-p10; None if
    #                               the p10 window is silence
    window_count: int             # full RMS windows measured
    window_rms_p10_dbfs: float | None
    window_rms_p95_dbfs: float | None
    zero_samples: int             # samples exactly zero
    clipped_samples: int          # samples at/over full scale

    @property
    def peak_dbfs(self) -> float | None:
        return _dbfs(self.peak)

    @property
    def rms_dbfs(self) -> float | None:
        return _dbfs(self.rms)

    @property
    def crest_factor_db(self) -> float | None:
        """Peak minus RMS in dB; None for digital silence."""
        if self.peak <= 0 or self.rms <= 0:
            return None
        return _dbfs(self.peak) - _dbfs(self.rms)

    @property
    def headroom_db(self) -> float | None:
        """dB under full scale the peak sits; None for silence."""
        peak_db = self.peak_dbfs
        return None if peak_db is None else -peak_db

    @property
    def zero_fraction(self) -> float:
        return self.zero_samples / self.samples if self.samples else 0.0

    @property
    def clipped_fraction(self) -> float:
        return (self.clipped_samples / self.samples
                if self.samples else 0.0)

    @property
    def silent(self) -> bool:
        return self.peak == 0.0

    def percentile(self, value: float) -> PercentileLevel | None:
        """The requested percentile entry, if it was measured."""
        for entry in self.percentiles:
            if entry.percentile == value:
                return entry
        return None

    def to_dict(self) -> dict:
        return {
            "channel": self.channel,
            "samples": self.samples,
            "peak": self.peak,
            "peak_dbfs": self.peak_dbfs,
            "rms": self.rms,
            "rms_dbfs": self.rms_dbfs,
            "crest_factor_db": self.crest_factor_db,
            "headroom_db": self.headroom_db,
            "mean_abs": self.mean_abs,
            "dc_offset": self.dc_offset,
            "percentiles": [p.to_dict() for p in self.percentiles],
            "dynamic_range_db": self.dynamic_range_db,
            "window_count": self.window_count,
            "window_rms_p10_dbfs": self.window_rms_p10_dbfs,
            "window_rms_p95_dbfs": self.window_rms_p95_dbfs,
            "zero_samples": self.zero_samples,
            "zero_fraction": self.zero_fraction,
            "clipped_samples": self.clipped_samples,
            "clipped_fraction": self.clipped_fraction,
            "silent": self.silent,
        }


@dataclass
class CrestPlan:
    """A validated crest scan: every number it uses."""

    start: float                  # trim window start, seconds
    duration: float               # trim window length, seconds
    channels: int                 # 1 (mono) or 2 (stereo)
    sample_rate: int
    percentiles: tuple[float, ...] = DEFAULT_PERCENTILES
    window: float = DEFAULT_WINDOW
    audio: AudioTrack | None = None

    @property
    def window_frames(self) -> int:
        """Samples per channel in a full RMS window."""
        return max(1, round(self.window * self.sample_rate))

    @property
    def samples(self) -> int:
        """Samples per channel the decode should produce."""
        return max(1, round(self.duration * self.sample_rate))


@dataclass
class CrestResult:
    output: Path | None           # report file, if one was written
    report_format: str | None     # "json" / "csv" / "txt" / None
    duration: float               # scanned seconds (frames / rate)
    start: float                  # trim window start, scene seconds
    sample_rate: int
    channels: int
    frames: int                   # samples per channel scanned
    percentiles: tuple[float, ...]
    window: float                 # RMS window, seconds
    overall: ChannelCrest         # every channel pooled
    channel_results: tuple[ChannelCrest, ...]
    size_bytes: int | None = None  # report file size, if written
    audio: AudioTrack | None = None

    @property
    def silent(self) -> bool:
        return self.overall.silent

    @property
    def crest_factor_db(self) -> float | None:
        return self.overall.crest_factor_db

    @property
    def dynamic_range_db(self) -> float | None:
        return self.overall.dynamic_range_db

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
            "percentiles": list(self.percentiles),
            "window": self.window,
            "overall": self.overall.to_dict(),
            "channel_results": [c.to_dict()
                                for c in self.channel_results],
            "silent": self.silent,
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CrestError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise CrestError(f"{name} must be a finite number, got {value}")
    return value


def _check_channels(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or value not in (1, 2):
        raise CrestError(
            f"channels must be 1 (mono) or 2 (stereo), got {value!r}")
    return value


def _check_percentiles(value) -> tuple[float, ...]:
    """Validate percentiles: sorted, de-duplicated, each in (0, 100]."""
    if isinstance(value, (str, bytes)) or value is None:
        raise CrestError(
            f"percentiles must be a sequence of numbers, got {value!r}")
    try:
        items = list(value)
    except TypeError:
        raise CrestError(
            f"percentiles must be a sequence of numbers, "
            f"got {value!r}") from None
    if not items:
        raise CrestError("percentiles must not be empty")
    if len(items) > MAX_PERCENTILES:
        raise CrestError(
            f"at most {MAX_PERCENTILES} percentiles, got {len(items)}")
    checked = []
    for item in items:
        item = _check_number("percentile", item)
        if not 0 < item <= 100:
            raise CrestError(
                f"percentile must be more than 0 and at most 100, "
                f"got {item:g}")
        checked.append(item)
    return tuple(sorted(set(checked)))


def parse_percentiles(text: str) -> tuple[float, ...]:
    """Parse a CLI percentile list like ``"50,95,99.9"`` (pure)."""
    if not isinstance(text, str) or not text.strip():
        raise CrestError(
            f"percentiles must look like '50,95,99', got {text!r}")
    values = []
    for part in text.split(","):
        part = part.strip()
        try:
            values.append(float(part))
        except ValueError:
            raise CrestError(
                f"percentile must be a number, got {part!r}") from None
    return _check_percentiles(values)


def infer_crest_format(output: str | Path) -> str:
    """Report format implied by an output path (.json/.csv/.txt)."""
    suffix = Path(output).suffix.lower().lstrip(".")
    if suffix not in REPORT_FORMATS:
        raise CrestError(
            f"crest report output must end in .json, .csv or .txt, "
            f"got {Path(output).name!r}")
    return suffix


def crest_plan(scene: Scene, start: float = 0.0,
               duration: float | None = None,
               audio: AudioTrack | None = None,
               channels: int = 2,
               sample_rate: int = DEFAULT_SAMPLE_RATE,
               percentiles=DEFAULT_PERCENTILES,
               window: float = DEFAULT_WINDOW) -> CrestPlan:
    """Validate crest options against ``scene``; pure, writes nothing.

    ``duration`` defaults to the rest of the scene from
    ``start``.  ``audio``, when given, is validated against the
    scanned window's length (fades must fit it, as in the film
    exports); without it the scan is of the silence placeholder
    of exactly the window's length.  ``percentiles`` are sorted
    and de-duplicated; each must be in (0, 100].
    """
    percentiles = _check_percentiles(percentiles)
    window = _check_number("window", window)
    if window <= 0:
        raise CrestError(f"window must be more than 0, got {window:g}")
    try:
        fitted = loudness_plan(
            scene, start=start, duration=duration, audio=audio,
            channels=channels, sample_rate=sample_rate)
    except LoudnessError as exc:
        # Same validation, this command's error type.
        raise CrestError(str(exc)) from exc
    return CrestPlan(start=fitted.start, duration=fitted.duration,
                     channels=fitted.channels,
                     sample_rate=fitted.sample_rate,
                     percentiles=percentiles, window=window,
                     audio=fitted.audio)


def build_crest_command(ffmpeg: str, plan: CrestPlan) -> list[str]:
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


class _Histogram:
    """Magnitude histogram in 0.01 dB bins, zeros counted apart."""

    def __init__(self):
        self.count = 0
        self.peak = 0.0
        self._zeros = 0
        self._under_floor = 0     # nonzero, under the histogram
        self._bins = [0] * _BIN_COUNT

    def add(self, magnitude: float) -> None:
        self.count += 1
        if magnitude > self.peak:
            self.peak = magnitude
        if magnitude == 0.0:
            self._zeros += 1
            return
        db = 20.0 * math.log10(magnitude)
        index = int((db - _BIN_MIN_DB) / _BIN_DB)
        if index < 0:
            self._under_floor += 1
        elif index >= _BIN_COUNT:
            self._bins[_BIN_COUNT - 1] += 1
        else:
            self._bins[index] += 1

    def percentile_db(self, percentile: float) -> float | None:
        """dBFS at ``percentile`` of magnitudes; None if zero."""
        if self.count == 0:
            return None
        if percentile >= 100:
            return _dbfs(self.peak)
        # Smallest level at least ``percentile``% of values sit
        # at or under, interpolated inside its 0.01 dB bin.
        rank = percentile / 100.0 * self.count
        if rank <= self._zeros:
            return None
        cumulative = self._zeros
        if rank <= cumulative + self._under_floor:
            return _BIN_MIN_DB
        cumulative += self._under_floor
        for index, count in enumerate(self._bins):
            if not count:
                continue
            if rank <= cumulative + count:
                fraction = (rank - cumulative) / count
                return (_BIN_MIN_DB + index * _BIN_DB
                        + fraction * _BIN_DB)
            cumulative += count
        return _dbfs(self.peak)  # pragma: no cover - rank <= count


class _Scope:
    """Running totals + histograms for one scope.

    Sample magnitudes feed one histogram (the percentiles);
    each full window's RMS feeds another (the dynamic range).
    """

    def __init__(self):
        self.samples = 0
        self.peak = 0.0
        self._sumsq = 0.0
        self._sum = 0.0
        self._sum_abs = 0.0
        self.zero_samples = 0
        self.clipped_samples = 0
        self._magnitudes = _Histogram()
        self._window_rms = _Histogram()
        self._window_sumsq = 0.0
        self._window_samples = 0

    def add(self, value: float) -> None:
        magnitude = abs(value)
        self.samples += 1
        if magnitude > self.peak:
            self.peak = magnitude
        self._sumsq += value * value
        self._sum += value
        self._sum_abs += magnitude
        if magnitude == 0.0:
            self.zero_samples += 1
        if magnitude >= 1.0:
            self.clipped_samples += 1
        self._magnitudes.add(magnitude)
        self._window_sumsq += value * value
        self._window_samples += 1

    def close_window(self) -> None:
        """Bank the open window's RMS; resets the window totals."""
        if self._window_samples == 0:
            return
        self._window_rms.add(
            math.sqrt(self._window_sumsq / self._window_samples))
        self._window_sumsq = 0.0
        self._window_samples = 0

    def finish(self, channel: int | None,
               percentiles: tuple[float, ...]) -> ChannelCrest:
        if self._window_rms.count == 0:
            # Shorter than one full window: the partial window
            # is the only window there is.
            self.close_window()
        entries = []
        for percentile in percentiles:
            if percentile >= 100:
                level = self.peak
            else:
                db = self._magnitudes.percentile_db(percentile)
                level = 0.0 if db is None else 10.0 ** (db / 20.0)
            entries.append(PercentileLevel(
                percentile=percentile, level=level,
                dbfs=_dbfs(level)))
        p10 = self._window_rms.percentile_db(10.0)
        p95 = self._window_rms.percentile_db(95.0)
        dynamic = (None if p10 is None or p95 is None
                   else p95 - p10)
        count = self.samples
        return ChannelCrest(
            channel=channel, samples=count, peak=self.peak,
            rms=math.sqrt(self._sumsq / count) if count else 0.0,
            mean_abs=self._sum_abs / count if count else 0.0,
            dc_offset=self._sum / count if count else 0.0,
            percentiles=tuple(entries), dynamic_range_db=dynamic,
            window_count=self._window_rms.count,
            window_rms_p10_dbfs=p10, window_rms_p95_dbfs=p95,
            zero_samples=self.zero_samples,
            clipped_samples=self.clipped_samples)


class _Scanner:
    """Streaming crest scan over interleaved floats.

    Fed chunk by chunk (a whole buffer is one chunk); keeps
    only running totals and the magnitude histograms.  A
    window closes every ``window_frames`` frames; a trailing
    partial window counts only when no full window closed.
    """

    def __init__(self, channels: int, sample_rate: int,
                 percentiles: tuple[float, ...],
                 window: float = DEFAULT_WINDOW):
        self.channels = channels
        self.sample_rate = sample_rate
        self.percentiles = percentiles
        self.window = window
        self.window_frames = max(1, round(window * sample_rate))
        self.frames = 0
        self._window_frames = 0
        self._overall = _Scope()
        self._per_channel = [_Scope() for _ in range(channels)]

    def feed(self, samples) -> None:
        channels = self.channels
        for base in range(0, len(samples) - channels + 1, channels):
            for channel in range(channels):
                value = samples[base + channel]
                self._per_channel[channel].add(value)
                self._overall.add(value)
            self.frames += 1
            self._window_frames += 1
            if self._window_frames == self.window_frames:
                self._window_frames = 0
                self._overall.close_window()
                for scope in self._per_channel:
                    scope.close_window()

    def finish(self, start: float) -> CrestResult:
        if self.frames == 0:
            raise CrestError("no audio samples were decoded")
        return CrestResult(
            output=None, report_format=None,
            duration=self.frames / self.sample_rate, start=start,
            sample_rate=self.sample_rate, channels=self.channels,
            frames=self.frames, percentiles=self.percentiles,
            window=self.window,
            overall=self._overall.finish(None, self.percentiles),
            channel_results=tuple(
                scope.finish(index + 1, self.percentiles)
                for index, scope in enumerate(self._per_channel)))


def crest_pcm(data: bytes, channels: int, sample_rate: int,
              percentiles=DEFAULT_PERCENTILES,
              start: float = 0.0,
              window: float = DEFAULT_WINDOW) -> CrestResult:
    """Scan interleaved f32le samples directly (pure, no ffmpeg).

    ``data`` is raw little-endian float samples as the decode
    command writes them; trailing partial samples are ignored.
    ``start`` is the trim window's offset in scene seconds,
    carried into the result.  The result's ``output``/``audio``
    are None -- this is the scan core :func:`measure_crest`
    streams into.
    """
    channels = _check_channels(channels)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) \
            or not 1000 <= sample_rate <= 192000:
        raise CrestError(
            f"sample-rate must be 1000..192000, got {sample_rate!r}")
    percentiles = _check_percentiles(percentiles)
    window = _check_number("window", window)
    if window <= 0:
        raise CrestError(f"window must be more than 0, got {window:g}")
    start = _check_number("start", start)
    if start < 0:
        raise CrestError(f"start must be 0 or more, got {start:g}")
    samples = array("f")
    usable = len(data) - (len(data) % (4 * channels))
    samples.frombytes(data[:usable])
    if os.sys.byteorder == "big":  # pragma: no cover - f32le input
        samples.byteswap()
    scanner = _Scanner(channels, sample_rate, percentiles, window)
    scanner.feed(samples)
    return scanner.finish(start)


def _db_text(value: float | None) -> str:
    return "-inf" if value is None else f"{value:.2f}"


def _scope_lines(label: str, scope: ChannelCrest) -> list[str]:
    lines = [
        f"{label}: peak {scope.peak:.6f} "
        f"({_db_text(scope.peak_dbfs)} dBFS), rms {scope.rms:.6f} "
        f"({_db_text(scope.rms_dbfs)} dBFS), crest factor "
        + (f"{scope.crest_factor_db:.2f} dB"
           if scope.crest_factor_db is not None else "n/a")
        + f", dynamic range (window RMS p95-p10) "
        + (f"{scope.dynamic_range_db:.2f} dB"
           if scope.dynamic_range_db is not None else "n/a"),
    ]
    levels = ", ".join(
        f"p{p.percentile:g} {_db_text(p.dbfs)} dBFS"
        for p in scope.percentiles)
    lines.append(f"{label} percentiles: {levels}")
    return lines


def format_crest_report(result: CrestResult) -> str:
    """The human-readable report (the .txt report file's content)."""
    lines = [
        "reelcrew crest report",
        f"window: {result.start:g}s + {result.duration:.3f}s, "
        f"{result.channels} channel(s), {result.sample_rate} Hz, "
        f"{result.frames} frames",
        f"audio: {result.audio.path if result.audio else 'silence'}",
    ]
    lines += _scope_lines("overall", result.overall)
    for scope in result.channel_results:
        lines += _scope_lines(f"channel {scope.channel}", scope)
    overall = result.overall
    lines.append(
        f"headroom: {_db_text(overall.headroom_db)} dB, "
        f"digital silence: {overall.zero_fraction * 100:.2f}% of "
        f"samples, at/over full scale: {overall.clipped_samples} "
        f"sample(s)")
    if result.silent:
        lines.append("the whole window is digital silence")
    return "\n".join(lines) + "\n"


def format_crest_csv(result: CrestResult) -> str:
    """The percentile data as CSV (the .csv report's content).

    One row per scope (overall, then each channel) per
    percentile, with the scope's summary numbers repeated;
    dBFS fields are empty for digital silence.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["scope", "channel", "percentile", "level",
                     "dbfs", "peak", "peak_dbfs", "rms", "rms_dbfs",
                     "crest_factor_db", "dynamic_range_db",
                     "window_count", "window_rms_p10_dbfs",
                     "window_rms_p95_dbfs",
                     "headroom_db", "zero_fraction",
                     "clipped_samples"])
    scopes = [("overall", result.overall)]
    scopes += [(f"channel {c.channel}", c)
               for c in result.channel_results]
    for label, scope in scopes:
        for entry in scope.percentiles:
            def field(value):
                return "" if value is None else f"{value:.3f}"
            writer.writerow([
                label,
                "" if scope.channel is None else scope.channel,
                f"{entry.percentile:g}", f"{entry.level:.6f}",
                field(entry.dbfs), f"{scope.peak:.6f}",
                field(scope.peak_dbfs), f"{scope.rms:.6f}",
                field(scope.rms_dbfs), field(scope.crest_factor_db),
                field(scope.dynamic_range_db), scope.window_count,
                field(scope.window_rms_p10_dbfs),
                field(scope.window_rms_p95_dbfs),
                field(scope.headroom_db),
                f"{scope.zero_fraction:.6f}",
                scope.clipped_samples])
    return buffer.getvalue()


def measure_crest(scene: Scene, output: str | Path | None = None,
                  start: float = 0.0, duration: float | None = None,
                  audio: AudioTrack | None = None,
                  channels: int = 2,
                  sample_rate: int = DEFAULT_SAMPLE_RATE,
                  percentiles=DEFAULT_PERCENTILES,
                  window: float = DEFAULT_WINDOW) -> CrestResult:
    """Measure crest/dynamic range in ``scene``'s fitted soundtrack.

    Options are validated (see :func:`crest_plan`) and ffmpeg
    is located before any output is touched.  With ``output``
    the report is also written there -- ``.json`` for the full
    machine-readable data, ``.csv`` for one row per scope and
    percentile, ``.txt`` for the human summary -- via a
    temporary file moved into place only when decoding,
    scanning and writing succeed, so failures leave no partial
    report and keep any previous file intact.
    """
    out = Path(output) if output is not None else None
    report_format = infer_crest_format(out) if out is not None else None
    plan = crest_plan(scene, start=start, duration=duration,
                      audio=audio, channels=channels,
                      sample_rate=sample_rate,
                      percentiles=percentiles, window=window)
    if out is not None and out.is_dir():
        raise CrestError(f"output path is a directory: {out}")
    if (out is not None and plan.audio is not None
            and Path(plan.audio.path).resolve() == out.resolve()):
        raise CrestError(
            "output would overwrite the source audio file; "
            "choose a different -o path")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise CrestError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "decode audio for crest measurement")
    scanner = _Scanner(plan.channels, plan.sample_rate,
                       plan.percentiles, plan.window)
    proc = subprocess.Popen(build_crest_command(ffmpeg, plan),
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
        raise CrestError(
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
        content = format_crest_csv(result)
    else:
        content = format_crest_report(result)
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        raise CrestError(
            f"cannot write output in {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    result.size_bytes = out.stat().st_size
    return result
