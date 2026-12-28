"""Stereo balance / phase for one scene (stdlib + ffmpeg).

The loudness, peaks and crest commands describe how loud a
scene's fitted soundtrack is; this command describes where it
sits between the speakers and whether the two channels agree
with each other.  The exact track that sits under the film --
trimmed, padded with silence (or looped), volume-adjusted and
faded to the scene (or to a ``start``/``duration`` trim
window) -- is measured overall and in fixed windows (default
0.5 s, ``--window``; the last window may be short):

- left and right sample peak and RMS, linear and dBFS;
- the balance between them: right-minus-left RMS in dB
  (positive leans right) and a pan position in -1..+1
  (-1 hard left, 0 centred, +1 hard right);
- the phase correlation between the channels: the Pearson
  correlation of the two sample streams (means removed, so a
  DC offset cannot fake agreement).  +1 is the same signal in
  both channels, 0 is unrelated content, -1 is one channel
  polarity-inverted -- the classic wiring/phase fault that
  collapses on a phone speaker;
- mid/side RMS -- mid is ``(L + R) / 2``, side ``(L - R) / 2``
  -- and the stereo width between them (side-minus-mid dB):
  dual mono has no side at all, wide content sits near or
  above 0 dB;
- the mono fold-down: RMS of ``(L + R) / 2``, its loss in dB
  against the pooled stereo power, and the share of energy
  that survives folding to mono (1 for identical channels,
  about 0.5 for unrelated equal channels, 0 for inverted
  ones) -- what a mono speaker or a platform mixdown keeps;
- whether the channels are sample-identical (dual mono) or
  exact polarity opposites, and a plain phase verdict.

Windows tile the trim window from its start, in scene
seconds; the result also names the most left-leaning, most
right-leaning and lowest-correlation windows and counts the
silent and negative-correlation ones, so a passage that
flips out of phase or drifts to one side is findable.
Undefined numbers are ``None`` (JSON ``null``, an empty CSV
field) rather than made-up values: balance dB when either
channel is silent (the pan position still says hard left or
right), correlation when either channel is constant or
silent, width/mono-loss dB when the side or the fold-down is
exact silence.  With ``--channels 1`` there is no second
channel to compare, so every stereo number is ``None`` and
the verdict says mono.  With no audio track the fitted track
is the exact-length silence placeholder the soundtrack
export would write, so every number reports honest zeros
instead of an error.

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

__all__ = ["StereoError", "StereoPlan", "StereoScope",
           "StereoWindow", "StereoResult", "stereo_plan",
           "build_stereo_command", "stereo_pcm", "measure_stereo",
           "format_stereo_report", "format_stereo_csv",
           "infer_stereo_format", "SAMPLE_RATES",
           "REPORT_FORMATS", "DEFAULT_SAMPLE_RATE",
           "DEFAULT_WINDOW", "MAX_WINDOWS"]

DEFAULT_SAMPLE_RATE = 48000
REPORT_FORMATS = ("json", "csv", "txt")
DEFAULT_WINDOW = 0.5          # balance/correlation window, seconds
# A window so small it would produce more windows than this is
# refused (it could only come from a typo); widen the window.
MAX_WINDOWS = 1000000


class StereoError(ValueError):
    """Raised when stereo options are invalid or decoding fails."""


def _dbfs(linear: float | None) -> float | None:
    """dBFS of a linear level; None for silence / no channel."""
    if linear is None or linear <= 0:
        return None
    return 20.0 * math.log10(linear)


@dataclass(frozen=True)
class StereoScope:
    """Balance/phase numbers for one stretch of audio."""

    frames: int                   # samples per channel measured
    channels: int                 # 1 (mono) or 2 (stereo)
    left_peak: float
    right_peak: float | None      # None in mono
    left_rms: float
    right_rms: float | None       # None in mono
    correlation: float | None     # Pearson L/R, -1..+1
    mid_rms: float | None         # (L+R)/2 RMS; None in mono
    side_rms: float | None        # (L-R)/2 RMS; None in mono
    channels_identical: bool      # L == R sample for sample
    channels_opposite: bool       # L == -R sample for sample

    @property
    def left_peak_dbfs(self) -> float | None:
        return _dbfs(self.left_peak)

    @property
    def right_peak_dbfs(self) -> float | None:
        return _dbfs(self.right_peak)

    @property
    def left_rms_dbfs(self) -> float | None:
        return _dbfs(self.left_rms)

    @property
    def right_rms_dbfs(self) -> float | None:
        return _dbfs(self.right_rms)

    @property
    def balance_db(self) -> float | None:
        """Right-minus-left RMS in dB; None if a channel is silent."""
        left, right = self.left_rms_dbfs, self.right_rms_dbfs
        if left is None or right is None:
            return None
        return right - left

    @property
    def pan_position(self) -> float | None:
        """-1 hard left .. +1 hard right; None if both silent/mono."""
        if self.right_rms is None:
            return None
        total = self.left_rms + self.right_rms
        if total <= 0:
            return None
        return (self.right_rms - self.left_rms) / total

    @property
    def mid_rms_dbfs(self) -> float | None:
        return _dbfs(self.mid_rms)

    @property
    def side_rms_dbfs(self) -> float | None:
        return _dbfs(self.side_rms)

    @property
    def width_db(self) -> float | None:
        """Side-minus-mid RMS in dB; None if either is silence."""
        mid, side = self.mid_rms_dbfs, self.side_rms_dbfs
        if mid is None or side is None:
            return None
        return side - mid

    @property
    def width_ratio(self) -> float | None:
        """Side/mid RMS ratio; None when the mid is silence."""
        if not self.mid_rms:
            return None
        return self.side_rms / self.mid_rms

    @property
    def mono_rms(self) -> float:
        """RMS of the mono fold-down (the mid; left in mono)."""
        return self.left_rms if self.mid_rms is None else self.mid_rms

    @property
    def mono_rms_dbfs(self) -> float | None:
        return _dbfs(self.mono_rms)

    @property
    def pooled_rms(self) -> float:
        """RMS with every channel pooled (the stereo power)."""
        if self.right_rms is None:
            return self.left_rms
        return math.sqrt((self.left_rms ** 2
                          + self.right_rms ** 2) / 2.0)

    @property
    def mono_loss_db(self) -> float | None:
        """Fold-down minus pooled RMS in dB; None if it cancels."""
        mono, pooled = self.mono_rms_dbfs, _dbfs(self.pooled_rms)
        if mono is None or pooled is None or self.channels == 1:
            return None
        return mono - pooled

    @property
    def mono_energy_fraction(self) -> float | None:
        """Share of pooled energy surviving the mono fold-down."""
        if self.channels == 1 or self.pooled_rms <= 0:
            return None
        return (self.mono_rms / self.pooled_rms) ** 2

    @property
    def silent(self) -> bool:
        return self.left_peak == 0.0 and not self.right_peak

    @property
    def phase_verdict(self) -> str:
        """The plain-words reading of the correlation."""
        if self.channels == 1:
            return "mono (no second channel to compare)"
        if self.silent:
            return "silence"
        if self.channels_identical:
            return "dual mono (channels identical)"
        if self.channels_opposite:
            return "out of phase (channels polarity-inverted)"
        if self.correlation is None:
            return "undefined (a channel is constant or silent)"
        if self.correlation < 0:
            return "negative correlation (phase problems)"
        if self.correlation < 0.3:
            return "wide / largely unrelated channels"
        if self.correlation < 0.9:
            return "healthy stereo"
        return "near-mono (channels almost identical)"

    def to_dict(self) -> dict:
        return {
            "frames": self.frames,
            "channels": self.channels,
            "left_peak": self.left_peak,
            "left_peak_dbfs": self.left_peak_dbfs,
            "right_peak": self.right_peak,
            "right_peak_dbfs": self.right_peak_dbfs,
            "left_rms": self.left_rms,
            "left_rms_dbfs": self.left_rms_dbfs,
            "right_rms": self.right_rms,
            "right_rms_dbfs": self.right_rms_dbfs,
            "balance_db": self.balance_db,
            "pan_position": self.pan_position,
            "correlation": self.correlation,
            "mid_rms": self.mid_rms,
            "mid_rms_dbfs": self.mid_rms_dbfs,
            "side_rms": self.side_rms,
            "side_rms_dbfs": self.side_rms_dbfs,
            "width_db": self.width_db,
            "width_ratio": self.width_ratio,
            "mono_rms": self.mono_rms,
            "mono_rms_dbfs": self.mono_rms_dbfs,
            "pooled_rms": self.pooled_rms,
            "mono_loss_db": self.mono_loss_db,
            "mono_energy_fraction": self.mono_energy_fraction,
            "channels_identical": self.channels_identical,
            "channels_opposite": self.channels_opposite,
            "silent": self.silent,
            "phase_verdict": self.phase_verdict,
        }


@dataclass(frozen=True)
class StereoWindow:
    """One window's balance/phase numbers, in scene seconds."""

    index: int
    start: float                  # scene seconds
    end: float
    duration: float
    scope: StereoScope

    def to_dict(self) -> dict:
        data = {"index": self.index, "start": self.start,
                "end": self.end, "duration": self.duration}
        data.update(self.scope.to_dict())
        return data


@dataclass
class StereoPlan:
    """A validated stereo scan: every number it uses."""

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
class StereoResult:
    output: Path | None           # report file, if one was written
    report_format: str | None     # "json" / "csv" / "txt" / None
    duration: float               # scanned seconds (frames / rate)
    start: float                  # trim window start, scene seconds
    sample_rate: int
    channels: int
    frames: int                   # samples per channel scanned
    window: float                 # requested window, seconds
    window_frames: int            # samples per full window
    overall: StereoScope
    windows: tuple[StereoWindow, ...]
    size_bytes: int | None = None  # report file size, if written
    audio: AudioTrack | None = None

    @property
    def window_count(self) -> int:
        return len(self.windows)

    @property
    def silent(self) -> bool:
        return self.overall.silent

    @property
    def balance_db(self) -> float | None:
        return self.overall.balance_db

    @property
    def correlation(self) -> float | None:
        return self.overall.correlation

    @property
    def silent_windows(self) -> int:
        return sum(1 for w in self.windows if w.scope.silent)

    @property
    def negative_correlation_windows(self) -> int:
        return sum(1 for w in self.windows
                   if w.scope.correlation is not None
                   and w.scope.correlation < 0)

    def _extreme_window(self, key, reverse=False) -> int | None:
        """Index of the window with the extreme defined ``key``."""
        best = None
        for window in self.windows:
            value = key(window.scope)
            if value is None:
                continue
            if best is None or (value > best[1]) == reverse \
                    and value != best[1]:
                best = (window.index, value)
        return best[0] if best is not None else None

    @property
    def most_left_window(self) -> int | None:
        return self._extreme_window(lambda s: s.pan_position)

    @property
    def most_right_window(self) -> int | None:
        return self._extreme_window(lambda s: s.pan_position,
                                    reverse=True)

    @property
    def lowest_correlation_window(self) -> int | None:
        return self._extreme_window(lambda s: s.correlation)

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
            "windows": [w.to_dict() for w in self.windows],
            "silent": self.silent,
            "silent_windows": self.silent_windows,
            "negative_correlation_windows":
                self.negative_correlation_windows,
            "most_left_window": self.most_left_window,
            "most_right_window": self.most_right_window,
            "lowest_correlation_window":
                self.lowest_correlation_window,
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StereoError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise StereoError(f"{name} must be a finite number, got {value}")
    return value


def _check_channels(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or value not in (1, 2):
        raise StereoError(
            f"channels must be 1 (mono) or 2 (stereo), got {value!r}")
    return value


def _check_window(value) -> float:
    value = _check_number("window", value)
    if value <= 0:
        raise StereoError(f"window must be more than 0, got {value:g}")
    return value


def infer_stereo_format(output: str | Path) -> str:
    """Report format implied by an output path (.json/.csv/.txt)."""
    suffix = Path(output).suffix.lower().lstrip(".")
    if suffix not in REPORT_FORMATS:
        raise StereoError(
            f"stereo report output must end in .json, .csv or .txt, "
            f"got {Path(output).name!r}")
    return suffix


def stereo_plan(scene: Scene, start: float = 0.0,
                duration: float | None = None,
                audio: AudioTrack | None = None,
                channels: int = 2,
                sample_rate: int = DEFAULT_SAMPLE_RATE,
                window: float = DEFAULT_WINDOW) -> StereoPlan:
    """Validate stereo options against ``scene``; pure, writes nothing.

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
        raise StereoError(str(exc)) from exc
    plan = StereoPlan(start=fitted.start, duration=fitted.duration,
                      channels=fitted.channels,
                      sample_rate=fitted.sample_rate, window=window,
                      audio=fitted.audio)
    if plan.duration / window > MAX_WINDOWS:
        raise StereoError(
            f"a {window:g}s window over {plan.duration:g}s would "
            f"produce more than {MAX_WINDOWS} windows; "
            f"widen --window")
    return plan


def build_stereo_command(ffmpeg: str, plan: StereoPlan) -> list[str]:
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
    """Running totals for one scope (overall or one window)."""

    def __init__(self, channels: int):
        self.channels = channels
        self.frames = 0
        self._sum = [0.0, 0.0]
        self._sumsq = [0.0, 0.0]
        self._peaks = [0.0, 0.0]
        self._sum_lr = 0.0
        self._mid_sumsq = 0.0
        self._side_sumsq = 0.0
        self._max_diff = 0.0      # largest |L - R|
        self._max_sum = 0.0       # largest |L + R|

    def add(self, left: float, right: float) -> None:
        self.frames += 1
        for channel, value in enumerate((left, right)):
            self._sum[channel] += value
            self._sumsq[channel] += value * value
            if abs(value) > self._peaks[channel]:
                self._peaks[channel] = abs(value)
        if self.channels == 2:
            self._sum_lr += left * right
            mid = (left + right) / 2.0
            side = (left - right) / 2.0
            self._mid_sumsq += mid * mid
            self._side_sumsq += side * side
            self._max_diff = max(self._max_diff, abs(left - right))
            self._max_sum = max(self._max_sum, abs(left + right))

    def finish(self) -> StereoScope:
        count = self.frames
        stereo = self.channels == 2
        correlation = None
        if stereo and count:
            cov = self._sum_lr - self._sum[0] * self._sum[1] / count
            var_left = self._sumsq[0] - self._sum[0] ** 2 / count
            var_right = self._sumsq[1] - self._sum[1] ** 2 / count
            if var_left > 0 and var_right > 0:
                correlation = cov / math.sqrt(var_left * var_right)
                correlation = max(-1.0, min(1.0, correlation))
        return StereoScope(
            frames=count, channels=self.channels,
            left_peak=self._peaks[0],
            right_peak=self._peaks[1] if stereo else None,
            left_rms=(math.sqrt(self._sumsq[0] / count)
                      if count else 0.0),
            right_rms=(math.sqrt(self._sumsq[1] / count)
                       if stereo and count else None),
            correlation=correlation,
            mid_rms=(math.sqrt(self._mid_sumsq / count)
                     if stereo and count else None),
            side_rms=(math.sqrt(self._side_sumsq / count)
                      if stereo and count else None),
            channels_identical=bool(
                stereo and self._peaks[0] > 0
                and self._max_diff == 0.0),
            channels_opposite=bool(
                stereo and self._peaks[0] > 0
                and self._max_sum == 0.0))


class _Scanner:
    """Streaming stereo scan over interleaved floats.

    Fed chunk by chunk (a whole buffer is one chunk); keeps
    only the overall and open-window running totals plus the
    finished windows.  Windows close every ``window_frames``
    frames; a trailing partial window is kept, honestly short.
    """

    def __init__(self, channels: int, sample_rate: int,
                 window: float = DEFAULT_WINDOW):
        self.channels = channels
        self.sample_rate = sample_rate
        self.window = window
        self.window_frames = max(1, round(window * sample_rate))
        self.frames = 0
        self._start = 0.0
        self.windows: list[StereoWindow] = []
        self._overall = _Accumulator(channels)
        self._open = _Accumulator(channels)

    def feed(self, samples) -> None:
        channels = self.channels
        for base in range(0, len(samples) - channels + 1, channels):
            left = samples[base]
            right = samples[base + 1] if channels == 2 else 0.0
            self._overall.add(left, right)
            self._open.add(left, right)
            self.frames += 1
            if self._open.frames == self.window_frames:
                self._close()

    def _close(self) -> None:
        index = len(self.windows)
        first = index * self.window_frames
        self.windows.append(StereoWindow(
            index=index,
            start=self._start + first / self.sample_rate,
            end=self._start
            + (first + self._open.frames) / self.sample_rate,
            duration=self._open.frames / self.sample_rate,
            scope=self._open.finish()))
        self._open = _Accumulator(self.channels)

    def finish(self, start: float) -> StereoResult:
        if self.frames == 0:
            raise StereoError("no audio samples were decoded")
        self._start = start
        # Window starts were stamped against the trim offset;
        # rebuild them now it is known (feed() runs before it).
        windows = []
        first = 0
        for window in self.windows:
            windows.append(StereoWindow(
                index=window.index,
                start=start + first / self.sample_rate,
                end=start + (first + window.scope.frames)
                / self.sample_rate,
                duration=window.duration, scope=window.scope))
            first += window.scope.frames
        self.windows = windows
        if self._open.frames:
            self._close()
        return StereoResult(
            output=None, report_format=None,
            duration=self.frames / self.sample_rate, start=start,
            sample_rate=self.sample_rate, channels=self.channels,
            frames=self.frames, window=self.window,
            window_frames=self.window_frames,
            overall=self._overall.finish(),
            windows=tuple(self.windows))


def stereo_pcm(data: bytes, channels: int, sample_rate: int,
               start: float = 0.0,
               window: float = DEFAULT_WINDOW) -> StereoResult:
    """Scan interleaved f32le samples directly (pure, no ffmpeg).

    ``data`` is raw little-endian float samples as the decode
    command writes them; trailing partial samples are ignored.
    ``start`` is the trim window's offset in scene seconds,
    carried into the result and its windows.  The result's
    ``output``/``audio`` are None -- this is the scan core
    :func:`measure_stereo` streams into.
    """
    channels = _check_channels(channels)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) \
            or not 1000 <= sample_rate <= 192000:
        raise StereoError(
            f"sample-rate must be 1000..192000, got {sample_rate!r}")
    window = _check_window(window)
    start = _check_number("start", start)
    if start < 0:
        raise StereoError(f"start must be 0 or more, got {start:g}")
    samples = array("f")
    usable = len(data) - (len(data) % (4 * channels))
    samples.frombytes(data[:usable])
    if os.sys.byteorder == "big":  # pragma: no cover - f32le input
        samples.byteswap()
    scanner = _Scanner(channels, sample_rate, window)
    scanner._start = start
    scanner.feed(samples)
    return scanner.finish(start)


def _db_text(value: float | None) -> str:
    return "-inf" if value is None else f"{value:.2f}"


def _num_text(value: float | None, places: int = 3) -> str:
    return "n/a" if value is None else f"{value:+.{places}f}"


def format_stereo_report(result: StereoResult) -> str:
    """The human-readable report (the .txt report file's content)."""
    overall = result.overall
    lines = [
        "reelcrew stereo report",
        f"window: {result.start:g}s + {result.duration:.3f}s, "
        f"{result.channels} channel(s), {result.sample_rate} Hz, "
        f"{result.frames} frames, {result.window_count} "
        f"window(s) of {result.window:g}s",
        f"audio: {result.audio.path if result.audio else 'silence'}",
        f"left: peak {_db_text(overall.left_peak_dbfs)} dBFS, "
        f"rms {_db_text(overall.left_rms_dbfs)} dBFS",
    ]
    if result.channels == 2:
        lines.append(
            f"right: peak {_db_text(overall.right_peak_dbfs)} dBFS, "
            f"rms {_db_text(overall.right_rms_dbfs)} dBFS")
        lines.append(
            f"balance: {_num_text(overall.balance_db, 2)} dB "
            f"(right minus left), pan position "
            f"{_num_text(overall.pan_position)} "
            f"(-1 left, +1 right)")
        lines.append(
            f"phase correlation: {_num_text(overall.correlation)} "
            f"-- {overall.phase_verdict}")
        lines.append(
            f"mid rms {_db_text(overall.mid_rms_dbfs)} dBFS, "
            f"side rms {_db_text(overall.side_rms_dbfs)} dBFS, "
            f"width {_num_text(overall.width_db, 2)} dB "
            f"(side minus mid)")
        energy = overall.mono_energy_fraction
        lines.append(
            f"mono fold-down: rms "
            f"{_db_text(overall.mono_rms_dbfs)} dBFS, loss "
            f"{_num_text(overall.mono_loss_db, 2)} dB, energy kept "
            + ("n/a" if energy is None else f"{energy * 100:.1f}%"))
        lines.append(
            f"windows: {result.silent_windows} silent, "
            f"{result.negative_correlation_windows} with negative "
            f"correlation, most left "
            f"{result.most_left_window}, most right "
            f"{result.most_right_window}, lowest correlation "
            f"{result.lowest_correlation_window}")
    else:
        lines.append(f"phase: {overall.phase_verdict}")
    if result.silent:
        lines.append("the whole window is digital silence")
    return "\n".join(lines) + "\n"


def format_stereo_csv(result: StereoResult) -> str:
    """The per-window data as CSV (the .csv report's content).

    One row per window; undefined numbers (a silent channel's
    balance, a constant channel's correlation, a cancelled
    fold-down's loss) are empty fields.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["index", "start", "end", "duration", "frames",
                     "left_peak", "left_rms", "left_rms_dbfs",
                     "right_peak", "right_rms", "right_rms_dbfs",
                     "balance_db", "pan_position", "correlation",
                     "mid_rms_dbfs", "side_rms_dbfs", "width_db",
                     "mono_rms_dbfs", "mono_loss_db",
                     "mono_energy_fraction", "channels_identical",
                     "channels_opposite", "silent", "phase_verdict"])

    def field(value):
        return "" if value is None else f"{value:.6f}"

    for window in result.windows:
        scope = window.scope
        writer.writerow([
            window.index, f"{window.start:.6f}",
            f"{window.end:.6f}", f"{window.duration:.6f}",
            scope.frames, f"{scope.left_peak:.6f}",
            f"{scope.left_rms:.6f}", field(scope.left_rms_dbfs),
            field(scope.right_peak), field(scope.right_rms),
            field(scope.right_rms_dbfs), field(scope.balance_db),
            field(scope.pan_position), field(scope.correlation),
            field(scope.mid_rms_dbfs), field(scope.side_rms_dbfs),
            field(scope.width_db), field(scope.mono_rms_dbfs),
            field(scope.mono_loss_db),
            field(scope.mono_energy_fraction),
            str(scope.channels_identical).lower(),
            str(scope.channels_opposite).lower(),
            str(scope.silent).lower(), scope.phase_verdict])
    return buffer.getvalue()


def measure_stereo(scene: Scene, output: str | Path | None = None,
                   start: float = 0.0, duration: float | None = None,
                   audio: AudioTrack | None = None,
                   channels: int = 2,
                   sample_rate: int = DEFAULT_SAMPLE_RATE,
                   window: float = DEFAULT_WINDOW) -> StereoResult:
    """Measure stereo balance/phase in ``scene``'s fitted soundtrack.

    Options are validated (see :func:`stereo_plan`) and ffmpeg
    is located before any output is touched.  With ``output``
    the report is also written there -- ``.json`` for the full
    machine-readable data, ``.csv`` for one row per window,
    ``.txt`` for the human summary -- via a temporary file
    moved into place only when decoding, scanning and writing
    succeed, so failures leave no partial report and keep any
    previous file intact.
    """
    out = Path(output) if output is not None else None
    report_format = infer_stereo_format(out) if out is not None else None
    plan = stereo_plan(scene, start=start, duration=duration,
                       audio=audio, channels=channels,
                       sample_rate=sample_rate, window=window)
    if out is not None and out.is_dir():
        raise StereoError(f"output path is a directory: {out}")
    if (out is not None and plan.audio is not None
            and Path(plan.audio.path).resolve() == out.resolve()):
        raise StereoError(
            "output would overwrite the source audio file; "
            "choose a different -o path")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise StereoError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "decode audio for stereo measurement")
    scanner = _Scanner(plan.channels, plan.sample_rate, plan.window)
    scanner._start = plan.start
    proc = subprocess.Popen(build_stereo_command(ffmpeg, plan),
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
        raise StereoError(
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
        content = format_stereo_csv(result)
    else:
        content = format_stereo_report(result)
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        raise StereoError(
            f"cannot write output in {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    result.size_bytes = out.stat().st_size
    return result
