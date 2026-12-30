"""Fundamental-pitch measurement for one scene (stdlib + ffmpeg).

The spectrum command reads where a fitted soundtrack's
energy sits in frequency and the zerocross command implies
a rough frequency from sign changes; this command measures
the *fundamental pitch* -- the repeating period a listener
hears as a note -- by autocorrelation.  The exact track
that sits under the film -- trimmed, padded with silence
(or looped), volume-adjusted and faded to the scene (or to
a ``start``/``duration`` trim window) -- is cut into fixed
windows (default 0.05 s, ``--window``; the last may be
short) and each window is pitch-tracked per channel and on
the pooled scope, which for pitch is the mono mix (the
average of the channels frame by frame, so two channels in
opposite phase honestly cancel, as a mono fold-down
would).

In each window the mean is removed (so a DC offset cannot
fake a period), the window is block-averaged down towards
about 12 kHz (the pitch range never needs the full scan
rate, and the averaging is a crude anti-alias filter), and
the normalised autocorrelation is searched over the lags
matching ``--min-frequency``..``--max-frequency`` (default
50..1000 Hz), read as a YIN-style cumulative-mean
normalised difference function: the first lag whose
difference dips under 0.1, descended to its local minimum,
is the period, so a low tone is neither read at the
shortest lag nor an octave low at a multiple of its
period.  Parabolic interpolation around the winning lag
gives a sub-sample period.  A window is *voiced* -- counted as
having a pitch -- only when its RMS reaches -50 dBFS and
the overlap-normalised autocorrelation at the winning lag
(the window's confidence, 0..1) reaches 0.5, so silence,
DC and noise report no pitch instead of an invented one.

Per channel and pooled (mono mix) it reports the window
count, how many windows are voiced and what percentage,
the sample peak and overall RMS, and over the voiced
windows the median, mean, smallest and largest pitch in
Hz, the pitch range in semitones, and the mean, median,
smallest and largest confidence.  The headline note is the
nearest equal-tempered note to the median pitch (A4 =
440 Hz), with its MIDI number and how many cents the
median sits from it.  With no voiced window every pitch
number is ``None`` (JSON ``null``, an empty CSV field),
never made up.  The plain verdict names the pooled
reading: ``silence`` for digital silence, ``unvoiced``
when nothing is voiced, then by voiced share and spread
``sparse-pitch``, ``intermittent-pitch``, ``varying-pitch``
or ``steady-pitch``.

Decoding is the only ffmpeg step, shared with the loudness
command so the fitting can never drift: the fitted track
is decoded to raw float samples and scanned in a streaming
pass here, keeping only the open window's samples and the
finished windows' pitch/confidence per scope (a window so
small it would produce more than ``MAX_WINDOWS`` windows
is refused, as in the peaks command; a window too short
to hold two periods of the lowest pitch is refused too --
widen ``--window`` or raise ``--min-frequency``).
Everything is validated before any output is touched, and
an optional report file (``.json``, ``.csv`` or ``.txt``)
lands via a temporary file moved into place only on
success, so a failed scan never leaves a partial report
behind and never clobbers a previous one (or the source
audio file).  With no audio track the fitted track is the
exact-length silence placeholder the soundtrack export
would write, so every number reports honest zeros instead
of an error; a missing ``--audio`` file is an error
(``AudioError`` for a missing file, ``PitchError`` for an
undecodable one), as in the sibling commands.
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

__all__ = ["PitchError", "PitchPlan", "ChannelPitch",
           "PitchResult", "pitch_plan", "build_pitch_command",
           "pitch_pcm", "measure_pitch", "format_pitch_report",
           "format_pitch_csv", "infer_pitch_format",
           "pitch_verdict", "note_for_frequency",
           "SAMPLE_RATES", "REPORT_FORMATS",
           "DEFAULT_SAMPLE_RATE", "DEFAULT_WINDOW", "MAX_WINDOWS",
           "DEFAULT_MIN_FREQUENCY", "DEFAULT_MAX_FREQUENCY",
           "MIN_CONFIDENCE", "VOICED_THRESHOLD_DBFS",
           "NOTE_NAMES"]

DEFAULT_SAMPLE_RATE = 48000
DEFAULT_WINDOW = 0.05
REPORT_FORMATS = ("json", "csv", "txt")
# Guard against accidental enormous scans (a microsecond
# window over an hour); widen the window instead.
MAX_WINDOWS = 1000000
DEFAULT_MIN_FREQUENCY = 50.0    # lowest fundamental searched, Hz
DEFAULT_MAX_FREQUENCY = 1000.0  # highest fundamental searched, Hz
MIN_CONFIDENCE = 0.5            # normalised autocorrelation to voice
VOICED_THRESHOLD_DBFS = -50.0   # window RMS below this is unvoiced
NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G",
              "G#", "A", "A#", "B")


class PitchError(ValueError):
    """Raised when pitch options are invalid or decoding fails."""


def _dbfs(linear: float) -> float | None:
    """dBFS of a linear level; None for digital silence."""
    return 20.0 * math.log10(linear) if linear > 0 else None


def note_for_frequency(frequency: float) -> tuple[str, int, float]:
    """Nearest equal-tempered note to ``frequency`` Hz.

    Returns ``(name, midi, cents)``: the note name with its
    octave (``"A4"`` for 440 Hz), the MIDI note number, and
    how many cents the frequency sits from that note
    (positive is sharp).  A4 = 440 Hz = MIDI 69.
    """
    if isinstance(frequency, bool) \
            or not isinstance(frequency, (int, float)) \
            or not math.isfinite(frequency) or frequency <= 0:
        raise PitchError(
            f"frequency must be a positive number, got {frequency!r}")
    exact = 69.0 + 12.0 * math.log2(frequency / 440.0)
    midi = round(exact)
    name = f"{NOTE_NAMES[midi % 12]}{midi // 12 - 1}"
    return name, midi, 100.0 * (exact - midi)


def pitch_verdict(peak: float, voiced_percent: float,
                  pitch_range_semitones: float | None) -> str:
    """The plain-words reading of one scope's pitch track."""
    if peak == 0.0:
        return "silence"
    if voiced_percent == 0.0 or pitch_range_semitones is None:
        return "unvoiced"
    if voiced_percent < 25.0:
        return "sparse-pitch"
    if voiced_percent < 75.0:
        return "intermittent-pitch"
    if pitch_range_semitones <= 1.0:
        return "steady-pitch"
    return "varying-pitch"


@dataclass(frozen=True)
class ChannelPitch:
    """Fundamental-pitch numbers for one channel (or pooled).

    ``channel`` is 1-based, or None for the pooled scope
    (the mono mix of every channel).  Pitch and confidence
    statistics are over the voiced windows only; with no
    voiced window they are None, never made up.  ``note`` /
    ``midi_note`` / ``cents_from_note`` name the nearest
    equal-tempered note to the median pitch.
    """

    channel: int | None
    samples: int                  # samples measured in this scope
    windows: int                  # pitch windows measured
    voiced_windows: int
    voiced_window_percent: float
    peak: float                   # largest |sample|
    rms: float                    # RMS over every sample
    median_pitch_hz: float | None
    mean_pitch_hz: float | None
    min_pitch_hz: float | None
    max_pitch_hz: float | None
    pitch_range_semitones: float | None
    confidence: float | None      # mean voiced confidence, 0..1
    median_confidence: float | None
    min_confidence: float | None
    max_confidence: float | None
    note: str | None              # nearest note to the median
    midi_note: int | None
    cents_from_note: float | None

    @property
    def unvoiced_windows(self) -> int:
        return self.windows - self.voiced_windows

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
        return pitch_verdict(self.peak, self.voiced_window_percent,
                             self.pitch_range_semitones)

    def to_dict(self) -> dict:
        return {
            "channel": self.channel,
            "samples": self.samples,
            "windows": self.windows,
            "voiced_windows": self.voiced_windows,
            "unvoiced_windows": self.unvoiced_windows,
            "voiced_window_percent": self.voiced_window_percent,
            "peak": self.peak,
            "peak_dbfs": self.peak_dbfs,
            "rms": self.rms,
            "rms_dbfs": self.rms_dbfs,
            "median_pitch_hz": self.median_pitch_hz,
            "mean_pitch_hz": self.mean_pitch_hz,
            "min_pitch_hz": self.min_pitch_hz,
            "max_pitch_hz": self.max_pitch_hz,
            "pitch_range_semitones": self.pitch_range_semitones,
            "confidence": self.confidence,
            "median_confidence": self.median_confidence,
            "min_confidence": self.min_confidence,
            "max_confidence": self.max_confidence,
            "note": self.note,
            "midi_note": self.midi_note,
            "cents_from_note": self.cents_from_note,
            "silent": self.silent,
            "verdict": self.verdict,
        }


@dataclass
class PitchPlan:
    """A validated pitch scan: every number it uses."""

    start: float                  # trim window start, seconds
    duration: float               # trim window length, seconds
    channels: int                 # 1 (mono) or 2 (stereo)
    sample_rate: int
    window: float = DEFAULT_WINDOW
    min_frequency: float = DEFAULT_MIN_FREQUENCY
    max_frequency: float = DEFAULT_MAX_FREQUENCY
    audio: AudioTrack | None = None

    @property
    def samples(self) -> int:
        """Samples per channel the decode should produce."""
        return max(1, round(self.duration * self.sample_rate))

    @property
    def window_frames(self) -> int:
        """Samples per channel in a full pitch window."""
        return max(1, round(self.window * self.sample_rate))

    @property
    def window_count(self) -> int:
        """Windows the scan will produce (last may be short)."""
        return -(-self.samples // self.window_frames)


@dataclass
class PitchResult:
    output: Path | None           # report file, if one was written
    report_format: str | None     # "json" / "csv" / "txt" / None
    duration: float               # scanned seconds (frames / rate)
    start: float                  # trim window start, scene seconds
    sample_rate: int
    channels: int
    frames: int                   # samples per channel scanned
    window: float                 # requested window, seconds
    window_frames: int            # samples per full window
    min_frequency: float          # lowest fundamental searched
    max_frequency: float          # highest fundamental searched
    overall: ChannelPitch         # mono mix of every channel
    channel_results: tuple[ChannelPitch, ...]
    size_bytes: int | None = None  # report file size, if written
    audio: AudioTrack | None = None

    @property
    def silent(self) -> bool:
        return self.overall.silent

    @property
    def verdict(self) -> str:
        return self.overall.verdict

    @property
    def median_pitch_hz(self) -> float | None:
        return self.overall.median_pitch_hz

    @property
    def mean_pitch_hz(self) -> float | None:
        return self.overall.mean_pitch_hz

    @property
    def min_pitch_hz(self) -> float | None:
        return self.overall.min_pitch_hz

    @property
    def max_pitch_hz(self) -> float | None:
        return self.overall.max_pitch_hz

    @property
    def voiced_window_percent(self) -> float:
        return self.overall.voiced_window_percent

    @property
    def confidence(self) -> float | None:
        return self.overall.confidence

    @property
    def note(self) -> str | None:
        return self.overall.note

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
            "min_frequency": self.min_frequency,
            "max_frequency": self.max_frequency,
            "overall": self.overall.to_dict(),
            "channel_results": [c.to_dict()
                                for c in self.channel_results],
            "silent": self.silent,
            "verdict": self.verdict,
            "median_pitch_hz": self.median_pitch_hz,
            "mean_pitch_hz": self.mean_pitch_hz,
            "min_pitch_hz": self.min_pitch_hz,
            "max_pitch_hz": self.max_pitch_hz,
            "voiced_window_percent": self.voiced_window_percent,
            "confidence": self.confidence,
            "note": self.note,
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PitchError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise PitchError(
            f"{name} must be a finite number, got {value}")
    return value


def _check_window(value) -> float:
    value = _check_number("window", value)
    if value <= 0:
        raise PitchError(
            f"window must be more than 0, got {value:g}")
    return value


def _check_channels(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or value not in (1, 2):
        raise PitchError(
            f"channels must be 1 (mono) or 2 (stereo), got {value!r}")
    return value


def _check_frequencies(min_frequency, max_frequency,
                       sample_rate: int | None = None,
                       window: float | None = None,
                       ) -> tuple[float, float]:
    low = _check_number("min-frequency", min_frequency)
    high = _check_number("max-frequency", max_frequency)
    if low < 20.0:
        raise PitchError(
            f"min-frequency must be 20 Hz or more, got {low:g}")
    if high <= low:
        raise PitchError(
            f"max-frequency must be more than min-frequency, "
            f"got {high:g} and {low:g}")
    if high > 5000.0:
        raise PitchError(
            f"max-frequency must be 5000 Hz or less, got {high:g}")
    if sample_rate is not None and high > sample_rate / 4.0:
        raise PitchError(
            f"max-frequency {high:g} Hz is too high for a "
            f"{sample_rate} Hz scan; lower --max-frequency or "
            f"raise --sample-rate")
    if window is not None and window * low < 2.0:
        raise PitchError(
            f"a {window:g}s window holds fewer than two periods "
            f"of {low:g} Hz; widen --window or raise "
            f"--min-frequency")
    return low, high


def infer_pitch_format(output: str | Path) -> str:
    """Report format implied by an output path (.json/.csv/.txt)."""
    suffix = Path(output).suffix.lower().lstrip(".")
    if suffix not in REPORT_FORMATS:
        raise PitchError(
            f"pitch report output must end in .json, .csv or "
            f".txt, got {Path(output).name!r}")
    return suffix


def pitch_plan(scene: Scene, start: float = 0.0,
               duration: float | None = None,
               audio: AudioTrack | None = None,
               channels: int = 2,
               sample_rate: int = DEFAULT_SAMPLE_RATE,
               window: float = DEFAULT_WINDOW,
               min_frequency: float = DEFAULT_MIN_FREQUENCY,
               max_frequency: float = DEFAULT_MAX_FREQUENCY,
               ) -> PitchPlan:
    """Validate pitch options against ``scene``; pure.

    ``duration`` defaults to the rest of the scene from
    ``start``.  ``audio``, when given, is validated against
    the scanned window's length (fades must fit it, as in
    the film exports); without it the scan is of the silence
    placeholder of exactly the window's length.  ``window``
    may exceed the scanned length -- then there is one pitch
    window, honestly short -- but it must hold two periods
    of ``min_frequency``, and a window so small it would
    produce more than ``MAX_WINDOWS`` windows is refused.
    """
    window = _check_window(window)
    try:
        fitted = loudness_plan(
            scene, start=start, duration=duration, audio=audio,
            channels=channels, sample_rate=sample_rate)
    except LoudnessError as exc:
        # Same validation, this command's error type.
        raise PitchError(str(exc)) from exc
    low, high = _check_frequencies(
        min_frequency, max_frequency,
        sample_rate=fitted.sample_rate, window=window)
    plan = PitchPlan(start=fitted.start, duration=fitted.duration,
                     channels=fitted.channels,
                     sample_rate=fitted.sample_rate, window=window,
                     min_frequency=low, max_frequency=high,
                     audio=fitted.audio)
    if plan.duration / window > MAX_WINDOWS:
        raise PitchError(
            f"a {window:g}s window over {plan.duration:g}s would "
            f"produce more than {MAX_WINDOWS} windows; "
            f"widen --window")
    return plan


def build_pitch_command(ffmpeg: str, plan: PitchPlan) -> list[str]:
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


def _window_pitch(values: list[float], sample_rate: int,
                  min_frequency: float,
                  max_frequency: float,
                  ) -> tuple[float, float] | None:
    """One window's (pitch Hz, confidence), or None if unvoiced.

    ``values`` is one scope's samples for the window (a
    channel, or the mono mix).  Silence, a DC level and
    noise are unvoiced; see the module docstring for the
    exact autocorrelation reading.
    """
    frames = len(values)
    if frames == 0:
        return None
    rms = math.sqrt(sum(map(mul, values, values)) / frames)
    if rms < 10.0 ** (VOICED_THRESHOLD_DBFS / 20.0):
        return None
    # Block-average down towards ~12 kHz: the searched pitch
    # range needs no more, and averaging low-passes first.
    factor = max(1, int(sample_rate
                        // max(12000.0, 4.0 * max_frequency)))
    if factor > 1:
        usable = frames - (frames % factor)
        series = [sum(values[i:i + factor]) / factor
                  for i in range(0, usable, factor)]
        rate = sample_rate / factor
    else:
        series = list(values)
        rate = float(sample_rate)
    count = len(series)
    mean = sum(series) / count
    series = [value - mean for value in series]
    energy = sum(map(mul, series, series))
    if energy <= 0.0:
        return None  # a constant (DC) window has no period
    min_lag = max(1, int(rate / max_frequency))
    max_lag = min(count // 2, int(rate / min_frequency))
    if max_lag <= min_lag:
        return None  # too short to hold the searched periods
    # YIN-style difference function, cumulative-mean
    # normalised: d(lag) is the energy of x[i] - x[i+lag],
    # read against the mean of every shorter lag's d, so a
    # true period dips towards 0 while short lags (where a
    # plain autocorrelation is still near its zero-lag peak,
    # fatally for low pitches) stay near 1.  Prefix sums of
    # squares give each lag's head/tail energies in O(1).
    prefix = [0.0]
    for value in series:
        prefix.append(prefix[-1] + value * value)
    normalised = [1.0] * (max_lag + 2)
    cumulative = 0.0
    for lag in range(1, max_lag + 1):
        head_energy = prefix[count - lag]
        tail_energy = prefix[count] - prefix[lag]
        cross = sum(map(mul, series, series[lag:]))
        difference = max(0.0, head_energy + tail_energy
                         - 2.0 * cross)
        cumulative += difference
        normalised[lag] = (difference * lag / cumulative
                           if cumulative > 0.0 else 1.0)
    # The first dip under the threshold, descended to its
    # local minimum, is the period -- its multiples dip too,
    # but later, so the tone is not reported an octave low.
    # With no dip under the threshold the deepest lag in
    # range wins and the confidence gate below decides
    # whether the window is voiced at all.
    best_lag = None
    for lag in range(min_lag, max_lag + 1):
        if normalised[lag] < 0.1:
            best_lag = lag
            while best_lag < max_lag and \
                    normalised[best_lag + 1] < normalised[best_lag]:
                best_lag += 1
            break
    if best_lag is None:
        best_lag = min(range(min_lag, max_lag + 1),
                       key=lambda lag: normalised[lag])
    # Confidence is the overlap-normalised correlation at the
    # winning lag: 1 for an exactly repeating window,
    # however long the period is against the window.
    head = series[:count - best_lag]
    tail = series[best_lag:]
    overlap = math.sqrt(sum(map(mul, head, head))
                        * sum(map(mul, tail, tail)))
    if overlap <= 0.0:
        return None
    confidence = min(1.0, max(0.0, sum(map(mul, head, tail))
                              / overlap))
    if confidence < MIN_CONFIDENCE:
        return None
    # Parabolic interpolation for a sub-sample period.
    shift = 0.0
    if min_lag < best_lag < max_lag:
        left, centre, right = (normalised[best_lag - 1],
                               normalised[best_lag],
                               normalised[best_lag + 1])
        denominator = left - 2.0 * centre + right
        if denominator != 0.0:
            shift = 0.5 * (left - right) / denominator
            shift = min(1.0, max(-1.0, shift))
    return rate / (best_lag + shift), confidence


class _Scanner:
    """Streaming pitch scan over interleaved floats.

    Fed chunk by chunk (a whole buffer is one chunk); keeps
    the open window's samples per channel (the pooled scope
    mixes them at window close) plus each finished window's
    pitch and confidence per scope, so the statistics never
    need the samples again.
    """

    def __init__(self, channels: int, sample_rate: int,
                 window: float, min_frequency: float,
                 max_frequency: float):
        self.channels = channels
        self.sample_rate = sample_rate
        self.window = window
        self.min_frequency = min_frequency
        self.max_frequency = max_frequency
        self.window_frames = max(1, round(window * sample_rate))
        self.frames = 0
        self._open: list[list[float]] = [[] for _ in range(channels)]
        self._sumsq = [0.0] * channels
        self._peaks = [0.0] * channels
        self._mix_sumsq = 0.0
        self._mix_peak = 0.0
        # Finished windows per scope: (pitch, confidence) or
        # None for an unvoiced window.
        self._channel_windows: list[list[tuple[float, float] | None]] \
            = [[] for _ in range(channels)]
        self._pooled_windows: list[tuple[float, float] | None] = []

    def feed(self, samples) -> None:
        channels = self.channels
        for base in range(0, len(samples) - channels + 1, channels):
            for channel in range(channels):
                value = samples[base + channel]
                self._open[channel].append(value)
                magnitude = abs(value)
                if magnitude > self._peaks[channel]:
                    self._peaks[channel] = magnitude
                self._sumsq[channel] += value * value
            self.frames += 1
            if len(self._open[0]) == self.window_frames:
                self._close()

    def _close(self) -> None:
        frames = len(self._open[0])
        if frames == 0:
            return
        for channel in range(self.channels):
            self._channel_windows[channel].append(_window_pitch(
                self._open[channel], self.sample_rate,
                self.min_frequency, self.max_frequency))
        if self.channels == 1:
            mix = self._open[0]
        else:
            mix = [(self._open[0][i] + self._open[1][i]) / 2.0
                   for i in range(frames)]
        for value in mix:
            self._mix_sumsq += value * value
            magnitude = abs(value)
            if magnitude > self._mix_peak:
                self._mix_peak = magnitude
        self._pooled_windows.append(_window_pitch(
            mix, self.sample_rate, self.min_frequency,
            self.max_frequency))
        self._open = [[] for _ in range(self.channels)]

    @staticmethod
    def _median(ordered: list[float]) -> float:
        middle = len(ordered) // 2
        if len(ordered) % 2:
            return ordered[middle]
        return (ordered[middle - 1] + ordered[middle]) / 2.0

    def _scope(self, channel: int | None,
               windows: list[tuple[float, float] | None],
               samples: int, sum_squares: float,
               peak: float) -> ChannelPitch:
        voiced = [entry for entry in windows if entry is not None]
        pitches = sorted(entry[0] for entry in voiced)
        confidences = sorted(entry[1] for entry in voiced)
        if pitches:
            median = self._median(pitches)
            note, midi, cents = note_for_frequency(median)
            statistics = {
                "median_pitch_hz": median,
                "mean_pitch_hz": sum(pitches) / len(pitches),
                "min_pitch_hz": pitches[0],
                "max_pitch_hz": pitches[-1],
                "pitch_range_semitones":
                    12.0 * math.log2(pitches[-1] / pitches[0]),
                "confidence": sum(confidences) / len(confidences),
                "median_confidence": self._median(confidences),
                "min_confidence": confidences[0],
                "max_confidence": confidences[-1],
                "note": note, "midi_note": midi,
                "cents_from_note": cents,
            }
        else:
            statistics = {
                "median_pitch_hz": None, "mean_pitch_hz": None,
                "min_pitch_hz": None, "max_pitch_hz": None,
                "pitch_range_semitones": None, "confidence": None,
                "median_confidence": None, "min_confidence": None,
                "max_confidence": None, "note": None,
                "midi_note": None, "cents_from_note": None,
            }
        return ChannelPitch(
            channel=channel, samples=samples, windows=len(windows),
            voiced_windows=len(voiced),
            voiced_window_percent=(100.0 * len(voiced) / len(windows)
                                   if windows else 0.0),
            peak=peak,
            rms=math.sqrt(sum_squares / samples) if samples else 0.0,
            **statistics)

    def finish(self, start: float) -> PitchResult:
        self._close()  # the trailing short window, if any
        if self.frames == 0:
            raise PitchError("no audio samples were decoded")
        if len(self._pooled_windows) > MAX_WINDOWS:
            raise PitchError(
                f"more than {MAX_WINDOWS} pitch windows; "
                f"widen --window")
        channel_results = tuple(
            self._scope(index + 1, self._channel_windows[index],
                        self.frames, self._sumsq[index],
                        self._peaks[index])
            for index in range(self.channels))
        overall = self._scope(None, self._pooled_windows,
                              self.frames, self._mix_sumsq,
                              self._mix_peak)
        return PitchResult(
            output=None, report_format=None,
            duration=self.frames / self.sample_rate, start=start,
            sample_rate=self.sample_rate, channels=self.channels,
            frames=self.frames, window=self.window,
            window_frames=self.window_frames,
            min_frequency=self.min_frequency,
            max_frequency=self.max_frequency, overall=overall,
            channel_results=channel_results)


def pitch_pcm(data: bytes, channels: int, sample_rate: int,
              start: float = 0.0, window: float = DEFAULT_WINDOW,
              min_frequency: float = DEFAULT_MIN_FREQUENCY,
              max_frequency: float = DEFAULT_MAX_FREQUENCY,
              ) -> PitchResult:
    """Scan interleaved f32le samples directly (pure, no ffmpeg).

    ``data`` is raw little-endian float samples as the decode
    command writes them; trailing partial samples are
    ignored.  ``start`` is the trim window's offset in scene
    seconds, carried into the result.  The result's
    ``output``/``audio`` are None -- this is the scan core
    :func:`measure_pitch` streams into.  Empty input (no
    complete frame) is an error, never a fake zero reading.
    """
    channels = _check_channels(channels)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) \
            or not 1000 <= sample_rate <= 192000:
        raise PitchError(
            f"sample-rate must be 1000..192000, got {sample_rate!r}")
    start = _check_number("start", start)
    if start < 0:
        raise PitchError(f"start must be 0 or more, got {start:g}")
    window = _check_window(window)
    low, high = _check_frequencies(min_frequency, max_frequency,
                                   sample_rate=sample_rate,
                                   window=window)
    samples = array("f")
    usable = len(data) - (len(data) % (4 * channels))
    samples.frombytes(data[:usable])
    if os.sys.byteorder == "big":  # pragma: no cover - f32le input
        samples.byteswap()
    scanner = _Scanner(channels, sample_rate, window, low, high)
    scanner.feed(samples)
    return scanner.finish(start)


def _hz_text(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f} Hz"


def _scope_line(label: str, scope: ChannelPitch) -> str:
    if scope.median_pitch_hz is None:
        reading = "no voiced pitch"
    else:
        reading = (f"median {_hz_text(scope.median_pitch_hz)} "
                   f"({scope.note}, {scope.cents_from_note:+.0f} "
                   f"cents), mean {_hz_text(scope.mean_pitch_hz)}, "
                   f"range {_hz_text(scope.min_pitch_hz)}.."
                   f"{_hz_text(scope.max_pitch_hz)}, confidence "
                   f"{scope.confidence:.2f}")
    return (f"{label}: {reading}, voiced "
            f"{scope.voiced_windows}/{scope.windows} windows "
            f"({scope.voiced_window_percent:.1f}%), rms "
            f"{scope.rms:.4f}, peak {scope.peak:.4f}")


def format_pitch_report(result: PitchResult) -> str:
    """The human-readable report (the .txt report file's content)."""
    lines = [
        "reelcrew pitch report",
        f"window: {result.start:g}s + {result.duration:.3f}s, "
        f"{result.channels} channel(s), {result.sample_rate} Hz, "
        f"{result.frames} frames, pitch window "
        f"{result.window:g}s ({result.window_frames} frames), "
        f"searching {result.min_frequency:g}.."
        f"{result.max_frequency:g} Hz",
        f"audio: {result.audio.path if result.audio else 'silence'}",
        _scope_line("pooled (mono mix)", result.overall),
    ]
    for scope in result.channel_results:
        lines.append(_scope_line(f"channel {scope.channel}", scope))
    lines.append(f"verdict: {result.verdict}")
    if result.silent:
        lines.append("the whole window is digital silence")
    elif result.median_pitch_hz is None:
        lines.append("no window is voiced: silence, noise or a "
                     "pitch outside the searched range")
    return "\n".join(lines) + "\n"


def format_pitch_csv(result: PitchResult) -> str:
    """The per-scope data as CSV (the .csv report's content).

    One row per scope (pooled mono mix first, then each
    channel); undefined values (no voiced window) are empty
    fields.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["scope", "channel", "samples", "windows",
                     "voiced_windows", "unvoiced_windows",
                     "voiced_window_percent", "peak", "peak_dbfs",
                     "rms", "rms_dbfs", "median_pitch_hz",
                     "mean_pitch_hz", "min_pitch_hz",
                     "max_pitch_hz", "pitch_range_semitones",
                     "confidence", "median_confidence",
                     "min_confidence", "max_confidence", "note",
                     "midi_note", "cents_from_note", "verdict"])
    scopes = [("pooled", result.overall)]
    scopes += [(f"channel {scope.channel}", scope)
               for scope in result.channel_results]
    for label, scope in scopes:
        def number(value):
            return "" if value is None else f"{value:.6f}"

        writer.writerow([
            label, "" if scope.channel is None else scope.channel,
            scope.samples, scope.windows, scope.voiced_windows,
            scope.unvoiced_windows,
            f"{scope.voiced_window_percent:.6f}",
            f"{scope.peak:.6f}", number(scope.peak_dbfs),
            f"{scope.rms:.6f}", number(scope.rms_dbfs),
            number(scope.median_pitch_hz),
            number(scope.mean_pitch_hz),
            number(scope.min_pitch_hz),
            number(scope.max_pitch_hz),
            number(scope.pitch_range_semitones),
            number(scope.confidence),
            number(scope.median_confidence),
            number(scope.min_confidence),
            number(scope.max_confidence),
            "" if scope.note is None else scope.note,
            "" if scope.midi_note is None else scope.midi_note,
            number(scope.cents_from_note),
            scope.verdict])
    return buffer.getvalue()


def measure_pitch(scene: Scene, output: str | Path | None = None,
                  start: float = 0.0, duration: float | None = None,
                  audio: AudioTrack | None = None,
                  channels: int = 2,
                  sample_rate: int = DEFAULT_SAMPLE_RATE,
                  window: float = DEFAULT_WINDOW,
                  min_frequency: float = DEFAULT_MIN_FREQUENCY,
                  max_frequency: float = DEFAULT_MAX_FREQUENCY,
                  ) -> PitchResult:
    """Measure the fundamental pitch of ``scene``'s soundtrack.

    Options are validated (see :func:`pitch_plan`) and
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
    :class:`PitchError`.
    """
    out = Path(output) if output is not None else None
    report_format = (infer_pitch_format(out)
                     if out is not None else None)
    plan = pitch_plan(scene, start=start, duration=duration,
                      audio=audio, channels=channels,
                      sample_rate=sample_rate, window=window,
                      min_frequency=min_frequency,
                      max_frequency=max_frequency)
    if out is not None and out.is_dir():
        raise PitchError(f"output path is a directory: {out}")
    if (out is not None and plan.audio is not None
            and Path(plan.audio.path).resolve() == out.resolve()):
        raise PitchError(
            "output would overwrite the source audio file; "
            "choose a different -o path")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise PitchError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "decode audio for pitch measurement")
    scanner = _Scanner(plan.channels, plan.sample_rate, plan.window,
                       plan.min_frequency, plan.max_frequency)
    proc = subprocess.Popen(build_pitch_command(ffmpeg, plan),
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
        raise PitchError(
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
        content = format_pitch_csv(result)
    else:
        content = format_pitch_report(result)
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        raise PitchError(
            f"cannot write output in {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    result.size_bytes = out.stat().st_size
    return result
