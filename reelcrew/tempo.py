"""Tempo measurement for one scene (stdlib + ffmpeg).

The beats command plans cuts from a tempo you give it;
this command estimates the tempo of the music itself.
The exact track that sits under the film -- trimmed,
padded with silence (or looped), volume-adjusted and
faded to the scene (or to a ``start``/``duration`` trim
window) -- is cut into fixed windows (default 0.01 s,
``--window``; the last may be short) and an onset-energy
envelope is built per channel and on the pooled scope,
which for tempo is the mono mix (the average of the
channels frame by frame, so two channels in opposite
phase honestly cancel, as a mono fold-down would).

Each window contributes its RMS level; the onset flux is
how much that level jumps from the previous window, with
jumps under 5% of the loudest window's level gated to
zero, so the small RMS ripple of a steady tone and the
jitter of a noise bed do not fake onsets.  The first
window has no predecessor, so it contributes no onset.
The flux is lightly smoothed (a five-window moving
average, so a beat period that falls between windows
still aligns) and autocorrelated over the lags matching
``--min-bpm``..``--max-bpm`` (default 40..240 BPM).  The
shortest lag whose autocorrelation reaches 90% of the
best lag's is the beat period -- a true period and its
double correlate almost equally, and the shorter reading
is the tempo, not half of it -- with parabolic
interpolation for a sub-window period.  Confidence is
that lag's autocorrelation over the zero-lag value
(0..1): near 1 for a metronome, low for irregular or
beatless audio.  A tempo is reported only when the
overall RMS reaches -50 dBFS and confidence reaches
0.3, so silence, a steady tone, DC and noise report no
tempo instead of an invented one; strong offbeats can
still read at double the felt tempo, which narrowing
``--max-bpm`` settles.

Per channel and pooled (mono mix) it reports the window
count, the onset count (local flux peaks at least a
quarter as strong as the strongest), the sample peak and
overall RMS, and the estimated tempo in BPM, the beat
interval in seconds, how many beats the scanned length
holds at that tempo, and the confidence.  With no tempo
found the BPM, beat interval and beat count are ``None``
(JSON ``null``, an empty CSV field), never made up; the
confidence still shows the best correlation found when
there was one to measure, and is ``None`` for silence, a
track under the level floor, a flux with no onsets, or a
scan too short to hold the searched periods.  The plain
verdict names the pooled reading: ``silence`` for digital
silence, ``no-tempo`` when nothing is reported,
``uncertain-tempo`` under 0.6 confidence, else
``steady-tempo``.

Decoding is the only ffmpeg step, shared with the
loudness command so the fitting can never drift: the
fitted track is decoded to raw float samples and scanned
in a streaming pass here, keeping only the open window's
energy and the finished windows' RMS levels per scope (a
window so small it would produce more than
``MAX_WINDOWS`` windows is refused, as in the peaks
command; a window too wide to hold two hops per beat at
the fastest searched tempo is refused too -- narrow
``--window`` or lower ``--max-bpm``).  Everything is
validated before any output is touched, and an optional
report file (``.json``, ``.csv`` or ``.txt``) lands via a
temporary file moved into place only on success, so a
failed scan never leaves a partial report behind and
never clobbers a previous one (or the source audio
file).  With no audio track the fitted track is the
exact-length silence placeholder the soundtrack export
would write, so every number reports honest zeros
instead of an error; a missing ``--audio`` file is an
error (``AudioError`` for a missing file, ``TempoError``
for an undecodable one), as in the sibling commands.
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
from operator import mul
from pathlib import Path

from .audio import AudioTrack
from .loudness import (SAMPLE_RATES, LoudnessError, LoudnessPlan,
                       build_loudness_command, loudness_plan)
from .scene import Scene

__all__ = ["TempoError", "TempoPlan", "ChannelTempo",
           "TempoResult", "tempo_plan", "build_tempo_command",
           "tempo_pcm", "measure_tempo", "format_tempo_report",
           "format_tempo_csv", "infer_tempo_format",
           "tempo_verdict",
           "SAMPLE_RATES", "REPORT_FORMATS",
           "DEFAULT_SAMPLE_RATE", "DEFAULT_WINDOW", "MAX_WINDOWS",
           "DEFAULT_MIN_BPM", "DEFAULT_MAX_BPM",
           "MIN_CONFIDENCE", "STEADY_CONFIDENCE",
           "ONSET_THRESHOLD_DBFS", "ONSET_GATE_FRACTION"]

DEFAULT_SAMPLE_RATE = 48000
DEFAULT_WINDOW = 0.01
REPORT_FORMATS = ("json", "csv", "txt")
# Guard against accidental enormous scans (a microsecond
# window over an hour); widen the window instead.
MAX_WINDOWS = 1000000
DEFAULT_MIN_BPM = 40.0      # slowest tempo searched, BPM
DEFAULT_MAX_BPM = 240.0     # fastest tempo searched, BPM
MIN_CONFIDENCE = 0.3        # autocorrelation to report a tempo
STEADY_CONFIDENCE = 0.6     # at/above this the verdict is steady
ONSET_THRESHOLD_DBFS = -50.0  # overall RMS below this: no tempo
ONSET_GATE_FRACTION = 0.05  # flux under this share of peak: zero


class TempoError(ValueError):
    """Raised when tempo options are invalid or decoding fails."""


def _dbfs(linear: float) -> float | None:
    """dBFS of a linear level; None for digital silence."""
    return 20.0 * math.log10(linear) if linear > 0 else None


def tempo_verdict(peak: float, bpm: float | None,
                  confidence: float | None) -> str:
    """The plain-words reading of one scope's tempo estimate."""
    if peak == 0.0:
        return "silence"
    if bpm is None or confidence is None:
        return "no-tempo"
    if confidence < STEADY_CONFIDENCE:
        return "uncertain-tempo"
    return "steady-tempo"


@dataclass(frozen=True)
class ChannelTempo:
    """Tempo numbers for one channel (or pooled).

    ``channel`` is 1-based, or None for the pooled scope
    (the mono mix of every channel).  ``bpm``,
    ``beat_interval_seconds`` and ``estimated_beats`` are
    None when no tempo is reported, never made up;
    ``confidence`` is the best autocorrelation found, or
    None when there was nothing to correlate.
    """

    channel: int | None
    samples: int                  # samples measured in this scope
    windows: int                  # onset windows measured
    onsets: int                   # strong local flux peaks
    peak: float                   # largest |sample|
    rms: float                    # RMS over every sample
    bpm: float | None
    beat_interval_seconds: float | None
    estimated_beats: float | None  # beats in the scanned length
    confidence: float | None      # autocorrelation at the beat, 0..1

    @property
    def peak_dbfs(self) -> float | None:
        return _dbfs(self.peak)

    @property
    def rms_dbfs(self) -> float | None:
        return _dbfs(self.rms)

    @property
    def silent(self) -> bool:
        return self.peak == 0.0

    @property
    def verdict(self) -> str:
        return tempo_verdict(self.peak, self.bpm, self.confidence)

    def to_dict(self) -> dict:
        return {
            "channel": self.channel,
            "samples": self.samples,
            "windows": self.windows,
            "onsets": self.onsets,
            "peak": self.peak,
            "peak_dbfs": self.peak_dbfs,
            "rms": self.rms,
            "rms_dbfs": self.rms_dbfs,
            "bpm": self.bpm,
            "beat_interval_seconds": self.beat_interval_seconds,
            "estimated_beats": self.estimated_beats,
            "confidence": self.confidence,
            "silent": self.silent,
            "verdict": self.verdict,
        }


@dataclass
class TempoPlan:
    """A validated tempo scan: every number it uses."""

    start: float                  # trim window start, seconds
    duration: float               # trim window length, seconds
    channels: int                 # 1 (mono) or 2 (stereo)
    sample_rate: int
    window: float = DEFAULT_WINDOW
    min_bpm: float = DEFAULT_MIN_BPM
    max_bpm: float = DEFAULT_MAX_BPM
    audio: AudioTrack | None = None

    @property
    def samples(self) -> int:
        """Samples per channel the decode should produce."""
        return max(1, round(self.duration * self.sample_rate))

    @property
    def window_frames(self) -> int:
        """Samples per channel in a full onset window."""
        return max(1, round(self.window * self.sample_rate))

    @property
    def window_count(self) -> int:
        """Windows the scan will produce (last may be short)."""
        return -(-self.samples // self.window_frames)


@dataclass
class TempoResult:
    output: Path | None           # report file, if one was written
    report_format: str | None     # "json" / "csv" / "txt" / None
    duration: float               # scanned seconds (frames / rate)
    start: float                  # trim window start, scene seconds
    sample_rate: int
    channels: int
    frames: int                   # samples per channel scanned
    window: float                 # requested window, seconds
    window_frames: int            # samples per full window
    min_bpm: float                # slowest tempo searched
    max_bpm: float                # fastest tempo searched
    overall: ChannelTempo         # mono mix of every channel
    channel_results: tuple[ChannelTempo, ...]
    size_bytes: int | None = None  # report file size, if written
    audio: AudioTrack | None = None

    @property
    def silent(self) -> bool:
        return self.overall.silent

    @property
    def verdict(self) -> str:
        return self.overall.verdict

    @property
    def bpm(self) -> float | None:
        return self.overall.bpm

    @property
    def beat_interval_seconds(self) -> float | None:
        return self.overall.beat_interval_seconds

    @property
    def estimated_beats(self) -> float | None:
        return self.overall.estimated_beats

    @property
    def confidence(self) -> float | None:
        return self.overall.confidence

    @property
    def onsets(self) -> int:
        return self.overall.onsets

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
            "min_bpm": self.min_bpm,
            "max_bpm": self.max_bpm,
            "overall": self.overall.to_dict(),
            "channel_results": [c.to_dict()
                                for c in self.channel_results],
            "silent": self.silent,
            "verdict": self.verdict,
            "bpm": self.bpm,
            "beat_interval_seconds": self.beat_interval_seconds,
            "estimated_beats": self.estimated_beats,
            "confidence": self.confidence,
            "onsets": self.onsets,
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TempoError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise TempoError(
            f"{name} must be a finite number, got {value}")
    return value


def _check_window(value) -> float:
    value = _check_number("window", value)
    if value <= 0:
        raise TempoError(
            f"window must be more than 0, got {value:g}")
    return value


def _check_channels(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or value not in (1, 2):
        raise TempoError(
            f"channels must be 1 (mono) or 2 (stereo), got {value!r}")
    return value


def _check_bpm_range(min_bpm, max_bpm,
                     window: float | None = None,
                     ) -> tuple[float, float]:
    low = _check_number("min-bpm", min_bpm)
    high = _check_number("max-bpm", max_bpm)
    if low < 20.0:
        raise TempoError(
            f"min-bpm must be 20 or more, got {low:g}")
    if high <= low:
        raise TempoError(
            f"max-bpm must be more than min-bpm, "
            f"got {high:g} and {low:g}")
    if high > 400.0:
        raise TempoError(
            f"max-bpm must be 400 or less, got {high:g}")
    if window is not None and window * high > 30.0:
        raise TempoError(
            f"a {window:g}s window holds fewer than two hops "
            f"per beat at {high:g} BPM; narrow --window or "
            f"lower --max-bpm")
    return low, high


def infer_tempo_format(output: str | Path) -> str:
    """Report format implied by an output path (.json/.csv/.txt)."""
    suffix = Path(output).suffix.lower().lstrip(".")
    if suffix not in REPORT_FORMATS:
        raise TempoError(
            f"tempo report output must end in .json, .csv or "
            f".txt, got {Path(output).name!r}")
    return suffix


def tempo_plan(scene: Scene, start: float = 0.0,
               duration: float | None = None,
               audio: AudioTrack | None = None,
               channels: int = 2,
               sample_rate: int = DEFAULT_SAMPLE_RATE,
               window: float = DEFAULT_WINDOW,
               min_bpm: float = DEFAULT_MIN_BPM,
               max_bpm: float = DEFAULT_MAX_BPM,
               ) -> TempoPlan:
    """Validate tempo options against ``scene``; pure.

    ``duration`` defaults to the rest of the scene from
    ``start``.  ``audio``, when given, is validated against
    the scanned window's length (fades must fit it, as in
    the film exports); without it the scan is of the silence
    placeholder of exactly the window's length.  ``window``
    may exceed the scanned length -- then there is one onset
    window and honestly no tempo -- but it must hold two
    hops per beat at ``max_bpm``, and a window so small it
    would produce more than ``MAX_WINDOWS`` windows is
    refused.
    """
    window = _check_window(window)
    try:
        fitted = loudness_plan(
            scene, start=start, duration=duration, audio=audio,
            channels=channels, sample_rate=sample_rate)
    except LoudnessError as exc:
        # Same validation, this command's error type.
        raise TempoError(str(exc)) from exc
    low, high = _check_bpm_range(min_bpm, max_bpm, window=window)
    plan = TempoPlan(start=fitted.start, duration=fitted.duration,
                     channels=fitted.channels,
                     sample_rate=fitted.sample_rate, window=window,
                     min_bpm=low, max_bpm=high,
                     audio=fitted.audio)
    if plan.duration / window > MAX_WINDOWS:
        raise TempoError(
            f"a {window:g}s window over {plan.duration:g}s would "
            f"produce more than {MAX_WINDOWS} windows; "
            f"widen --window")
    return plan


def build_tempo_command(ffmpeg: str, plan: TempoPlan) -> list[str]:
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


def _onset_flux(envelope: list[float]) -> list[float]:
    """Gated positive RMS jumps; the first window has none."""
    if not envelope:
        return []
    gate = ONSET_GATE_FRACTION * max(envelope)
    flux = [0.0]
    for index in range(1, len(envelope)):
        jump = envelope[index] - envelope[index - 1] - gate
        flux.append(jump if jump > 0.0 else 0.0)
    return flux


def _count_onsets(flux: list[float]) -> int:
    """Local flux peaks at least a quarter of the strongest."""
    if not flux:
        return 0
    strongest = max(flux)
    if strongest <= 0.0:
        return 0
    threshold = 0.25 * strongest
    onsets = 0
    for index, value in enumerate(flux):
        if value < threshold:
            continue
        before = flux[index - 1] if index else 0.0
        after = flux[index + 1] if index + 1 < len(flux) else 0.0
        if value > before and value >= after:
            onsets += 1
    return onsets


def _estimate_tempo(envelope: list[float], window: float,
                    min_bpm: float, max_bpm: float,
                    ) -> tuple[float | None, float | None]:
    """One scope's (BPM or None, confidence or None).

    ``envelope`` is the per-window RMS series.  Confidence
    is None when there is no flux to correlate or the scan
    is too short for the searched lags; a measured
    confidence under ``MIN_CONFIDENCE`` still shows, with
    no BPM beside it.
    """
    flux = _onset_flux(envelope)
    count = len(flux)
    if count == 0 or max(flux) <= 0.0:
        return None, None
    # Five-window moving average: a beat period falling
    # between windows still aligns at its nearest lag.
    smoothed = []
    for index in range(count):
        low = max(0, index - 2)
        high = min(count, index + 3)
        smoothed.append(sum(flux[low:high]) / (high - low))
    mean = sum(smoothed) / count
    series = [value - mean for value in smoothed]
    zero_lag = sum(map(mul, series, series))
    if zero_lag <= 0.0:
        return None, None
    min_lag = max(2, math.ceil(60.0 / max_bpm / window))
    max_lag = min(count // 2, math.floor(60.0 / min_bpm / window))
    if max_lag <= min_lag:
        return None, None  # too short for the searched periods
    correlation = {}
    for lag in range(min_lag - 1, max_lag + 2):
        if 0 < lag < count:
            correlation[lag] = (sum(map(mul, series, series[lag:]))
                                / zero_lag)
    best = max(correlation[lag]
               for lag in range(min_lag, max_lag + 1))
    # The shortest near-best local peak is the beat: its
    # double correlates almost as well, and half the tempo
    # is not the tempo.  (Strong offbeats can still read
    # double; --max-bpm is the user's lever there.)
    chosen = None
    for lag in range(min_lag, max_lag + 1):
        if correlation[lag] >= 0.9 * best \
                and correlation[lag] >= correlation.get(lag - 1, -1.0) \
                and correlation[lag] >= correlation.get(lag + 1, -1.0):
            chosen = lag
            break
    if chosen is None:
        chosen = max(range(min_lag, max_lag + 1),
                     key=lambda lag: correlation[lag])
    confidence = min(1.0, max(0.0, correlation[chosen]))
    if confidence < MIN_CONFIDENCE:
        return None, confidence
    # Parabolic interpolation for a sub-window period.
    shift = 0.0
    if chosen - 1 in correlation and chosen + 1 in correlation:
        left = correlation[chosen - 1]
        centre = correlation[chosen]
        right = correlation[chosen + 1]
        denominator = left - 2.0 * centre + right
        if denominator != 0.0:
            shift = 0.5 * (left - right) / denominator
            shift = min(1.0, max(-1.0, shift))
    bpm = 60.0 / ((chosen + shift) * window)
    bpm = min(max_bpm, max(min_bpm, bpm))
    return bpm, confidence


class _Scanner:
    """Streaming tempo scan over interleaved floats.

    Fed chunk by chunk (a whole buffer is one chunk); keeps
    the open window's energy per channel and for the mono
    mix plus each finished window's RMS level per scope, so
    the tempo estimate never needs the samples again.
    """

    def __init__(self, channels: int, sample_rate: int,
                 window: float, min_bpm: float, max_bpm: float):
        self.channels = channels
        self.sample_rate = sample_rate
        self.window = window
        self.min_bpm = min_bpm
        self.max_bpm = max_bpm
        self.window_frames = max(1, round(window * sample_rate))
        self.frames = 0
        self._open_frames = 0
        self._open_sumsq = [0.0] * channels
        self._open_mix_sumsq = 0.0
        self._sumsq = [0.0] * channels
        self._peaks = [0.0] * channels
        self._mix_sumsq = 0.0
        self._mix_peak = 0.0
        # Finished windows' RMS levels per scope.
        self._channel_envelopes: list[list[float]] = \
            [[] for _ in range(channels)]
        self._pooled_envelope: list[float] = []

    def feed(self, samples) -> None:
        channels = self.channels
        for base in range(0, len(samples) - channels + 1, channels):
            mix = 0.0
            for channel in range(channels):
                value = samples[base + channel]
                mix += value
                magnitude = abs(value)
                if magnitude > self._peaks[channel]:
                    self._peaks[channel] = magnitude
                self._sumsq[channel] += value * value
                self._open_sumsq[channel] += value * value
            mix /= channels
            self._mix_sumsq += mix * mix
            self._open_mix_sumsq += mix * mix
            magnitude = abs(mix)
            if magnitude > self._mix_peak:
                self._mix_peak = magnitude
            self.frames += 1
            self._open_frames += 1
            if self._open_frames == self.window_frames:
                self._close()

    def _close(self) -> None:
        if self._open_frames == 0:
            return
        for channel in range(self.channels):
            self._channel_envelopes[channel].append(math.sqrt(
                self._open_sumsq[channel] / self._open_frames))
        self._pooled_envelope.append(math.sqrt(
            self._open_mix_sumsq / self._open_frames))
        self._open_frames = 0
        self._open_sumsq = [0.0] * self.channels
        self._open_mix_sumsq = 0.0

    def _scope(self, channel: int | None, envelope: list[float],
               sum_squares: float, peak: float) -> ChannelTempo:
        rms = (math.sqrt(sum_squares / self.frames)
               if self.frames else 0.0)
        onsets = _count_onsets(_onset_flux(envelope))
        if rms < 10.0 ** (ONSET_THRESHOLD_DBFS / 20.0):
            # Under the level floor: no tempo, however
            # regular the (inaudible) onsets look.
            bpm = confidence = None
        else:
            bpm, confidence = _estimate_tempo(
                envelope, self.window, self.min_bpm, self.max_bpm)
        interval = 60.0 / bpm if bpm is not None else None
        beats = (self.frames / self.sample_rate / interval
                 if interval is not None else None)
        return ChannelTempo(
            channel=channel, samples=self.frames,
            windows=len(envelope), onsets=onsets, peak=peak,
            rms=rms, bpm=bpm, beat_interval_seconds=interval,
            estimated_beats=beats, confidence=confidence)

    def finish(self, start: float) -> TempoResult:
        self._close()  # the trailing short window, if any
        if self.frames == 0:
            raise TempoError("no audio samples were decoded")
        if len(self._pooled_envelope) > MAX_WINDOWS:
            raise TempoError(
                f"more than {MAX_WINDOWS} tempo windows; "
                f"widen --window")
        channel_results = tuple(
            self._scope(index + 1, self._channel_envelopes[index],
                        self._sumsq[index], self._peaks[index])
            for index in range(self.channels))
        overall = self._scope(None, self._pooled_envelope,
                              self._mix_sumsq, self._mix_peak)
        return TempoResult(
            output=None, report_format=None,
            duration=self.frames / self.sample_rate, start=start,
            sample_rate=self.sample_rate, channels=self.channels,
            frames=self.frames, window=self.window,
            window_frames=self.window_frames,
            min_bpm=self.min_bpm, max_bpm=self.max_bpm,
            overall=overall, channel_results=channel_results)


def tempo_pcm(data: bytes, channels: int, sample_rate: int,
              start: float = 0.0, window: float = DEFAULT_WINDOW,
              min_bpm: float = DEFAULT_MIN_BPM,
              max_bpm: float = DEFAULT_MAX_BPM,
              ) -> TempoResult:
    """Scan interleaved f32le samples directly (pure, no ffmpeg).

    ``data`` is raw little-endian float samples as the decode
    command writes them; trailing partial samples are
    ignored.  ``start`` is the trim window's offset in scene
    seconds, carried into the result.  The result's
    ``output``/``audio`` are None -- this is the scan core
    :func:`measure_tempo` streams into.  Empty input (no
    complete frame) is an error, never a fake zero reading.
    """
    channels = _check_channels(channels)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) \
            or not 1000 <= sample_rate <= 192000:
        raise TempoError(
            f"sample-rate must be 1000..192000, got {sample_rate!r}")
    start = _check_number("start", start)
    if start < 0:
        raise TempoError(f"start must be 0 or more, got {start:g}")
    window = _check_window(window)
    low, high = _check_bpm_range(min_bpm, max_bpm, window=window)
    samples = array("f")
    usable = len(data) - (len(data) % (4 * channels))
    samples.frombytes(data[:usable])
    if os.sys.byteorder == "big":  # pragma: no cover - f32le input
        samples.byteswap()
    scanner = _Scanner(channels, sample_rate, window, low, high)
    scanner.feed(samples)
    return scanner.finish(start)


def _scope_line(label: str, scope: ChannelTempo) -> str:
    if scope.bpm is None:
        reading = "no tempo found"
        if scope.confidence is not None:
            reading += f" (best confidence {scope.confidence:.2f})"
    else:
        reading = (f"{scope.bpm:.1f} BPM, beat every "
                   f"{scope.beat_interval_seconds:.3f}s, "
                   f"about {scope.estimated_beats:.1f} beats, "
                   f"confidence {scope.confidence:.2f}")
    return (f"{label}: {reading}, {scope.onsets} onsets in "
            f"{scope.windows} windows, rms {scope.rms:.4f}, "
            f"peak {scope.peak:.4f}")


def format_tempo_report(result: TempoResult) -> str:
    """The human-readable report (the .txt report file's content)."""
    lines = [
        "reelcrew tempo report",
        f"window: {result.start:g}s + {result.duration:.3f}s, "
        f"{result.channels} channel(s), {result.sample_rate} Hz, "
        f"{result.frames} frames, onset window "
        f"{result.window:g}s ({result.window_frames} frames), "
        f"searching {result.min_bpm:g}..{result.max_bpm:g} BPM",
        f"audio: {result.audio.path if result.audio else 'silence'}",
        _scope_line("pooled (mono mix)", result.overall),
    ]
    for scope in result.channel_results:
        lines.append(_scope_line(f"channel {scope.channel}", scope))
    lines.append(f"verdict: {result.verdict}")
    if result.silent:
        lines.append("the whole window is digital silence")
    elif result.bpm is None:
        lines.append("no steady tempo: beatless, irregular or "
                     "outside the searched range")
    return "\n".join(lines) + "\n"


def format_tempo_csv(result: TempoResult) -> str:
    """The per-scope data as CSV (the .csv report's content).

    One row per scope (pooled mono mix first, then each
    channel); undefined values (no tempo found) are empty
    fields.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["scope", "channel", "samples", "windows",
                     "onsets", "peak", "peak_dbfs", "rms",
                     "rms_dbfs", "bpm", "beat_interval_seconds",
                     "estimated_beats", "confidence", "verdict"])
    scopes = [("pooled", result.overall)]
    scopes += [(f"channel {scope.channel}", scope)
               for scope in result.channel_results]
    for label, scope in scopes:
        def number(value):
            return "" if value is None else f"{value:.6f}"

        writer.writerow([
            label, "" if scope.channel is None else scope.channel,
            scope.samples, scope.windows, scope.onsets,
            f"{scope.peak:.6f}", number(scope.peak_dbfs),
            f"{scope.rms:.6f}", number(scope.rms_dbfs),
            number(scope.bpm), number(scope.beat_interval_seconds),
            number(scope.estimated_beats),
            number(scope.confidence), scope.verdict])
    return buffer.getvalue()


def measure_tempo(scene: Scene, output: str | Path | None = None,
                  start: float = 0.0, duration: float | None = None,
                  audio: AudioTrack | None = None,
                  channels: int = 2,
                  sample_rate: int = DEFAULT_SAMPLE_RATE,
                  window: float = DEFAULT_WINDOW,
                  min_bpm: float = DEFAULT_MIN_BPM,
                  max_bpm: float = DEFAULT_MAX_BPM,
                  ) -> TempoResult:
    """Measure the estimated tempo of ``scene``'s soundtrack.

    Options are validated (see :func:`tempo_plan`) and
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
    :class:`TempoError`.
    """
    out = Path(output) if output is not None else None
    report_format = (infer_tempo_format(out)
                     if out is not None else None)
    plan = tempo_plan(scene, start=start, duration=duration,
                      audio=audio, channels=channels,
                      sample_rate=sample_rate, window=window,
                      min_bpm=min_bpm, max_bpm=max_bpm)
    if out is not None and out.is_dir():
        raise TempoError(f"output path is a directory: {out}")
    if (out is not None and plan.audio is not None
            and Path(plan.audio.path).resolve() == out.resolve()):
        raise TempoError(
            "output would overwrite the source audio file; "
            "choose a different -o path")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise TempoError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "decode audio for tempo measurement")
    scanner = _Scanner(plan.channels, plan.sample_rate, plan.window,
                       plan.min_bpm, plan.max_bpm)
    proc = subprocess.Popen(build_tempo_command(ffmpeg, plan),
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
        raise TempoError(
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
        content = format_tempo_csv(result)
    else:
        content = format_tempo_report(result)
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        raise TempoError(
            f"cannot write output in {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    result.size_bytes = out.stat().st_size
    return result
