"""Musical-key measurement for one scene (stdlib + ffmpeg).

The pitch command measures the note a soundtrack is
sounding; this command estimates the key the music is in.
The exact track that sits under the film -- trimmed,
padded with silence (or looped), volume-adjusted and
faded to the scene (or to a ``start``/``duration`` trim
window) -- is cut into fixed FFT windows (default 8192
samples, ``--fft-size``; the last may be short and is
zero-padded) and a chromagram is built per channel and
on the pooled scope, which for key is the mono mix (the
average of the channels frame by frame, so two channels
in opposite phase honestly cancel, as a mono fold-down
would).

Each window is Hann-windowed and turned into a magnitude
spectrum by a radix-2 FFT.  Every bin between 50 and
5000 Hz -- below that is rumble and DC, above it mostly
harmonic fizz -- adds its magnitude to the pitch class
(C, C#, ..., B) its frequency falls in, folding every
octave onto the same twelve classes.  The summed chroma
is normalised to shares of the whole, then correlated
(Pearson) against a major and a minor key profile for
each of the twelve tonics -- 24 candidate keys.  The
profiles weight the tonic most, then the dominant, the
mediant and the other scale degrees, with out-of-key
classes low; the best-fitting candidate is the estimated
key and its correlation, 0..1, is the confidence.  The
runner-up candidate and the margin over it are reported
too, so a relative major/minor pair that fits almost
equally well reads as uncertain instead of certain.
Tonic names use sharp spelling (C# major, never Db).

A key is reported only when the reading is honest: the
overall RMS must reach -50 dBFS, the best correlation
must reach 0.6, at least three pitch classes must hold
a real share (5% each) of the chroma, no single class
may hold more than half of it, the strongest class must
stand clear of a flat chroma, and the winner must beat
the runner-up by a real margin.  So silence, DC, noise
(a flat chroma), a steady single tone or drone (one
class swamping the rest), a bare power chord (two
classes, major and minor undecided) and a chromatic
wash report no key instead of an invented one.  With no
key found the key, tonic, mode, runner-up and margin are
``None`` (JSON ``null``, an empty CSV field), never made
up; the confidence still shows the best correlation
found when there was one to measure, and is ``None``
for silence, a track under the level floor, or a chroma
with no energy in range.  The plain verdict names the
pooled reading: ``silence`` for digital silence,
``no-key`` when nothing is reported, ``uncertain-key``
under 0.85 confidence or a margin under 0.08, else
``clear-key``.  A key estimate is a summary of the whole
scanned window: music that modulates, or a long intro in
another key, reads as whichever key dominates the scan,
so trim with ``--start``/``--duration`` to ask about one
section at a time.

Decoding is the only ffmpeg step, shared with the
loudness command so the fitting can never drift: the
fitted track is decoded to raw float samples and scanned
in a streaming pass here, keeping only the open FFT
window per scope and each scope's summed chroma.
Everything is validated before any output is touched,
and an optional report file (``.json``, ``.csv`` or
``.txt``) lands via a temporary file moved into place
only on success, so a failed scan never leaves a partial
report behind and never clobbers a previous one (or the
source audio file).  With no audio track the fitted
track is the exact-length silence placeholder the
soundtrack export would write, so every number reports
honest zeros instead of an error; a missing ``--audio``
file is an error (``AudioError`` for a missing file,
``MusicalKeyError`` for an undecodable one), as in the
sibling commands.  The error type is not called
``KeyError``: that name is Python's own.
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

__all__ = ["MusicalKeyError", "KeyPlan", "ChannelKey",
           "KeyResult", "key_plan", "build_key_command",
           "key_pcm", "measure_key", "format_key_report",
           "format_key_csv", "infer_key_format",
           "key_verdict",
           "SAMPLE_RATES", "REPORT_FORMATS",
           "DEFAULT_SAMPLE_RATE", "DEFAULT_FFT_SIZE",
           "MIN_FFT_SIZE", "MAX_FFT_SIZE",
           "MIN_FREQUENCY", "MAX_FREQUENCY",
           "NOTE_NAMES", "MAJOR_PROFILE", "MINOR_PROFILE",
           "MIN_CONFIDENCE", "CLEAR_CONFIDENCE", "CLEAR_MARGIN",
           "MIN_MARGIN", "LEVEL_THRESHOLD_DBFS",
           "SIGNIFICANT_SHARE", "MIN_PITCH_CLASSES",
           "MIN_DOMINANT_SHARE", "MAX_DOMINANT_SHARE"]

DEFAULT_SAMPLE_RATE = 48000
REPORT_FORMATS = ("json", "csv", "txt")
DEFAULT_FFT_SIZE = 8192
# Power-of-two FFT sizes only (radix-2); the floor keeps
# the bins narrow enough to tell neighbouring pitch
# classes apart in the bass, the cap refuses a typo.
MIN_FFT_SIZE = 1024
MAX_FFT_SIZE = 65536
# Chroma band: below 50 Hz is rumble/DC, above 5000 Hz is
# mostly harmonics and fizz rather than pitch classes.
MIN_FREQUENCY = 50.0
MAX_FREQUENCY = 5000.0
NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G",
              "G#", "A", "A#", "B")
# Key profiles by semitones above the tonic: the tonic
# weighs most, then the dominant and the mediant, the
# remaining scale degrees less, out-of-key classes least.
MAJOR_PROFILE = (1.00, 0.18, 0.48, 0.20, 0.66, 0.52,
                 0.20, 0.82, 0.20, 0.56, 0.20, 0.50)
MINOR_PROFILE = (1.00, 0.18, 0.44, 0.66, 0.20, 0.54,
                 0.20, 0.80, 0.56, 0.20, 0.48, 0.22)
MIN_CONFIDENCE = 0.6        # profile correlation to report a key
CLEAR_CONFIDENCE = 0.85     # at/above this (and margin) it is clear
CLEAR_MARGIN = 0.08         # winner's lead for a clear verdict
MIN_MARGIN = 0.02           # under this two keys fit equally: no key
LEVEL_THRESHOLD_DBFS = -50.0  # overall RMS below this: no key
SIGNIFICANT_SHARE = 0.05    # a pitch class holding a real share
MIN_PITCH_CLASSES = 3       # fewer than this cannot name a key
MIN_DOMINANT_SHARE = 0.10   # strongest class vs a flat chroma
MAX_DOMINANT_SHARE = 0.5    # one class over half: a drone, not a key


class MusicalKeyError(ValueError):
    """Raised when key options are invalid or decoding fails."""


def _dbfs(linear: float) -> float | None:
    """dBFS of a linear level; None for digital silence."""
    return 20.0 * math.log10(linear) if linear > 0 else None


def key_verdict(peak: float, key: str | None,
                confidence: float | None,
                margin: float | None) -> str:
    """The plain-words reading of one scope's key estimate."""
    if peak == 0.0:
        return "silence"
    if key is None or confidence is None or margin is None:
        return "no-key"
    if confidence < CLEAR_CONFIDENCE or margin < CLEAR_MARGIN:
        return "uncertain-key"
    return "clear-key"


@dataclass(frozen=True)
class ChannelKey:
    """Musical-key numbers for one channel (or pooled).

    ``channel`` is 1-based, or None for the pooled scope
    (the mono mix of every channel).  ``key`` (``"C
    major"``), ``tonic``, ``mode``, ``runner_up`` and
    ``margin`` are None when no key is reported, never
    made up; ``confidence`` is the best profile
    correlation found, or None when there was nothing to
    correlate.  ``chroma`` is the twelve pitch-class
    shares (C first), summing to 1 when any in-band energy
    was measured and all zero for silence.
    """

    channel: int | None
    samples: int                  # samples measured in this scope
    windows: int                  # FFT windows measured
    peak: float                   # largest |sample|
    rms: float                    # RMS over every sample
    key: str | None
    tonic: str | None             # "C", "F#", ... or None
    mode: str | None              # "major" / "minor" / None
    confidence: float | None      # best profile correlation, 0..1
    runner_up: str | None         # second-best candidate key
    runner_up_confidence: float | None
    margin: float | None          # confidence over the runner-up
    chroma: tuple[float, ...]     # 12 pitch-class shares, C first
    pitch_classes: int            # classes holding a real share
    dominant_pitch_class: str | None  # strongest class, if any
    dominant_share: float         # its share of the chroma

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
        return key_verdict(self.peak, self.key, self.confidence,
                           self.margin)

    def chroma_dict(self) -> dict:
        return {name: share for name, share
                in zip(NOTE_NAMES, self.chroma)}

    def to_dict(self) -> dict:
        return {
            "channel": self.channel,
            "samples": self.samples,
            "windows": self.windows,
            "peak": self.peak,
            "peak_dbfs": self.peak_dbfs,
            "rms": self.rms,
            "rms_dbfs": self.rms_dbfs,
            "key": self.key,
            "tonic": self.tonic,
            "mode": self.mode,
            "confidence": self.confidence,
            "runner_up": self.runner_up,
            "runner_up_confidence": self.runner_up_confidence,
            "margin": self.margin,
            "chroma": self.chroma_dict(),
            "pitch_classes": self.pitch_classes,
            "dominant_pitch_class": self.dominant_pitch_class,
            "dominant_share": self.dominant_share,
            "silent": self.silent,
            "verdict": self.verdict,
        }


@dataclass
class KeyPlan:
    """A validated key scan: every number it uses."""

    start: float                  # trim window start, seconds
    duration: float               # trim window length, seconds
    channels: int                 # 1 (mono) or 2 (stereo)
    sample_rate: int
    fft_size: int = DEFAULT_FFT_SIZE
    audio: AudioTrack | None = None

    @property
    def samples(self) -> int:
        """Samples per channel the decode should produce."""
        return max(1, round(self.duration * self.sample_rate))

    @property
    def window_count(self) -> int:
        """FFT windows the scan will produce (last may be short)."""
        return -(-self.samples // self.fft_size)

    @property
    def frequency_resolution(self) -> float:
        """Hz per FFT bin."""
        return self.sample_rate / self.fft_size

    @property
    def nyquist(self) -> float:
        return self.sample_rate / 2.0


@dataclass
class KeyResult:
    output: Path | None           # report file, if one was written
    report_format: str | None     # "json" / "csv" / "txt" / None
    duration: float               # scanned seconds (frames / rate)
    start: float                  # trim window start, scene seconds
    sample_rate: int
    channels: int
    frames: int                   # samples per channel scanned
    fft_size: int                 # samples per FFT window
    windows: int                  # FFT windows per scope scanned
    min_frequency: float          # chroma band low edge, Hz
    max_frequency: float          # chroma band high edge, Hz
    overall: ChannelKey           # mono mix of every channel
    channel_results: tuple[ChannelKey, ...]
    size_bytes: int | None = None  # report file size, if written
    audio: AudioTrack | None = None

    @property
    def frequency_resolution(self) -> float:
        return self.sample_rate / self.fft_size

    @property
    def silent(self) -> bool:
        return self.overall.silent

    @property
    def verdict(self) -> str:
        return self.overall.verdict

    @property
    def key(self) -> str | None:
        return self.overall.key

    @property
    def tonic(self) -> str | None:
        return self.overall.tonic

    @property
    def mode(self) -> str | None:
        return self.overall.mode

    @property
    def confidence(self) -> float | None:
        return self.overall.confidence

    @property
    def runner_up(self) -> str | None:
        return self.overall.runner_up

    @property
    def margin(self) -> float | None:
        return self.overall.margin

    @property
    def chroma(self) -> dict:
        return self.overall.chroma_dict()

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
            "fft_size": self.fft_size,
            "windows": self.windows,
            "frequency_resolution": self.frequency_resolution,
            "min_frequency": self.min_frequency,
            "max_frequency": self.max_frequency,
            "overall": self.overall.to_dict(),
            "channel_results": [c.to_dict()
                                for c in self.channel_results],
            "silent": self.silent,
            "verdict": self.verdict,
            "key": self.key,
            "tonic": self.tonic,
            "mode": self.mode,
            "confidence": self.confidence,
            "runner_up": self.runner_up,
            "margin": self.margin,
            "chroma": self.chroma,
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MusicalKeyError(
            f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise MusicalKeyError(
            f"{name} must be a finite number, got {value}")
    return value


def _check_channels(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or value not in (1, 2):
        raise MusicalKeyError(
            f"channels must be 1 (mono) or 2 (stereo), got {value!r}")
    return value


def _check_fft_size(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or value < MIN_FFT_SIZE or value > MAX_FFT_SIZE \
            or value & (value - 1):
        raise MusicalKeyError(
            f"fft-size must be a power of two between "
            f"{MIN_FFT_SIZE} and {MAX_FFT_SIZE}, got {value!r}")
    return value


def infer_key_format(output: str | Path) -> str:
    """Report format implied by an output path (.json/.csv/.txt)."""
    suffix = Path(output).suffix.lower().lstrip(".")
    if suffix not in REPORT_FORMATS:
        raise MusicalKeyError(
            f"key report output must end in .json, .csv or "
            f".txt, got {Path(output).name!r}")
    return suffix


def key_plan(scene: Scene, start: float = 0.0,
             duration: float | None = None,
             audio: AudioTrack | None = None,
             channels: int = 2,
             sample_rate: int = DEFAULT_SAMPLE_RATE,
             fft_size: int = DEFAULT_FFT_SIZE,
             ) -> KeyPlan:
    """Validate key options against ``scene``; pure.

    ``duration`` defaults to the rest of the scene from
    ``start``.  ``audio``, when given, is validated against
    the scanned window's length (fades must fit it, as in
    the film exports); without it the scan is of the silence
    placeholder of exactly the window's length.  ``fft_size``
    must be a power of two between ``MIN_FFT_SIZE`` and
    ``MAX_FFT_SIZE``; it may exceed the scanned length --
    then there is one short, zero-padded window, honestly
    reported in the window count.
    """
    fft_size = _check_fft_size(fft_size)
    try:
        fitted = loudness_plan(
            scene, start=start, duration=duration, audio=audio,
            channels=channels, sample_rate=sample_rate)
    except LoudnessError as exc:
        # Same validation, this command's error type.
        raise MusicalKeyError(str(exc)) from exc
    return KeyPlan(start=fitted.start, duration=fitted.duration,
                   channels=fitted.channels,
                   sample_rate=fitted.sample_rate,
                   fft_size=fft_size, audio=fitted.audio)


def build_key_command(ffmpeg: str, plan: KeyPlan) -> list[str]:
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


def _fft(values: list[complex]) -> list[complex]:
    """Iterative radix-2 FFT (len must be a power of two)."""
    size = len(values)
    # Bit-reversal permutation, in place on a copy.
    result = list(values)
    j = 0
    for i in range(1, size):
        bit = size >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j |= bit
        if i < j:
            result[i], result[j] = result[j], result[i]
    length = 2
    while length <= size:
        angle = -2.0 * math.pi / length
        step = complex(math.cos(angle), math.sin(angle))
        half = length // 2
        for base in range(0, size, length):
            twiddle = 1.0 + 0.0j
            for offset in range(half):
                even = result[base + offset]
                odd = result[base + offset + half] * twiddle
                result[base + offset] = even + odd
                result[base + offset + half] = even - odd
                twiddle *= step
        length <<= 1
    return result


def _correlation(chroma: tuple[float, ...],
                 profile: tuple[float, ...]) -> float:
    """Pearson correlation of a chroma against a key profile."""
    mean_chroma = sum(chroma) / 12.0
    mean_profile = sum(profile) / 12.0
    numerator = 0.0
    chroma_sq = 0.0
    profile_sq = 0.0
    for share, weight in zip(chroma, profile):
        share -= mean_chroma
        weight -= mean_profile
        numerator += share * weight
        chroma_sq += share * share
        profile_sq += weight * weight
    if chroma_sq <= 0.0 or profile_sq <= 0.0:
        return 0.0
    return numerator / math.sqrt(chroma_sq * profile_sq)


def _estimate_key(chroma: tuple[float, ...]):
    """One scope's key reading from its chroma shares.

    Returns ``(key, tonic, mode, confidence, runner_up,
    runner_up_confidence, margin)``.  The key fields are
    None when a honesty gate refuses the reading (see the
    module docstring); the confidence still shows the best
    correlation found, and is None only for a chroma with
    no in-band energy at all.
    """
    if sum(chroma) <= 0.0:
        return None, None, None, None, None, None, None
    candidates = []
    for tonic in range(12):
        for mode, profile in (("major", MAJOR_PROFILE),
                              ("minor", MINOR_PROFILE)):
            rotated = tuple(profile[(index - tonic) % 12]
                            for index in range(12))
            candidates.append((_correlation(chroma, rotated),
                               tonic, mode))
    candidates.sort(reverse=True)
    best, tonic, mode = candidates[0]
    second, second_tonic, second_mode = candidates[1]
    confidence = min(1.0, max(0.0, best))
    margin = best - second
    pitch_classes = sum(1 for share in chroma
                        if share >= SIGNIFICANT_SHARE)
    dominant_share = max(chroma)
    if (confidence < MIN_CONFIDENCE
            or pitch_classes < MIN_PITCH_CLASSES
            or dominant_share < MIN_DOMINANT_SHARE
            or dominant_share > MAX_DOMINANT_SHARE
            or margin < MIN_MARGIN):
        return None, None, None, confidence, None, None, None
    return (f"{NOTE_NAMES[tonic]} {mode}", NOTE_NAMES[tonic],
            mode, confidence,
            f"{NOTE_NAMES[second_tonic]} {second_mode}",
            min(1.0, max(0.0, second)), margin)


class _Scanner:
    """Streaming key scan over interleaved floats.

    Fed chunk by chunk (a whole buffer is one chunk); keeps
    one open FFT window per channel and for the mono mix,
    each scope's summed chroma, and time-domain RMS/peak
    totals.  A short final window is Hann-windowed over its
    actual length and zero-padded to the FFT size.
    """

    def __init__(self, channels: int, sample_rate: int,
                 fft_size: int = DEFAULT_FFT_SIZE):
        self.channels = channels
        self.sample_rate = sample_rate
        self.fft_size = fft_size
        self.frames = 0
        self.windows = 0
        # One buffer/chroma per channel, plus the mono mix.
        self._buffers: list[list[float]] = \
            [[] for _ in range(channels + 1)]
        self._chroma = [[0.0] * 12 for _ in range(channels + 1)]
        self._sum_squares = [0.0] * (channels + 1)
        self._peak = [0.0] * (channels + 1)
        # In-band bins and the pitch class each falls in.
        resolution = sample_rate / fft_size
        self._bins = []
        for bin_index in range(fft_size // 2 + 1):
            frequency = bin_index * resolution
            if MIN_FREQUENCY <= frequency <= MAX_FREQUENCY:
                midi = round(69.0 + 12.0 * math.log2(
                    frequency / 440.0))
                self._bins.append((bin_index, midi % 12))

    def feed(self, samples) -> None:
        channels = self.channels
        for base in range(0, len(samples) - channels + 1, channels):
            mix = 0.0
            for channel in range(channels):
                value = samples[base + channel]
                mix += value
                self._buffers[channel].append(value)
                self._sum_squares[channel] += value * value
                if abs(value) > self._peak[channel]:
                    self._peak[channel] = abs(value)
            mix /= channels
            self._buffers[channels].append(mix)
            self._sum_squares[channels] += mix * mix
            if abs(mix) > self._peak[channels]:
                self._peak[channels] = abs(mix)
            self.frames += 1
            if len(self._buffers[0]) == self.fft_size:
                self._window()

    def _window(self) -> None:
        size = self.fft_size
        for scope in range(self.channels + 1):
            segment = self._buffers[scope]
            length = len(segment)
            if length and any(segment):
                if length == 1:
                    windowed = [complex(segment[0], 0.0)]
                else:
                    # Periodic Hann over the actual length.
                    windowed = [
                        complex(value * (0.5 - 0.5 * math.cos(
                            2.0 * math.pi * index / length)), 0.0)
                        for index, value in enumerate(segment)]
                windowed.extend([0.0j] * (size - length))
                spectrum = _fft(windowed)
                chroma = self._chroma[scope]
                for bin_index, pitch_class in self._bins:
                    value = spectrum[bin_index]
                    chroma[pitch_class] += math.hypot(
                        value.real, value.imag)
            self._buffers[scope] = []
        self.windows += 1

    def _scope(self, channel: int | None, scope: int) -> ChannelKey:
        rms = (math.sqrt(self._sum_squares[scope] / self.frames)
               if self.frames else 0.0)
        total = sum(self._chroma[scope])
        if total > 0.0:
            chroma = tuple(value / total
                           for value in self._chroma[scope])
        else:
            chroma = (0.0,) * 12
        pitch_classes = sum(1 for share in chroma
                            if share >= SIGNIFICANT_SHARE)
        dominant_share = max(chroma)
        dominant = (NOTE_NAMES[chroma.index(dominant_share)]
                    if total > 0.0 else None)
        if rms < 10.0 ** (LEVEL_THRESHOLD_DBFS / 20.0):
            # Under the level floor: no key, however
            # musical the (inaudible) chroma looks.
            key = tonic = mode = None
            confidence = runner_up = None
            runner_up_confidence = margin = None
        else:
            (key, tonic, mode, confidence, runner_up,
             runner_up_confidence, margin) = _estimate_key(chroma)
        return ChannelKey(
            channel=channel, samples=self.frames,
            windows=self.windows, peak=self._peak[scope],
            rms=rms, key=key, tonic=tonic, mode=mode,
            confidence=confidence, runner_up=runner_up,
            runner_up_confidence=runner_up_confidence,
            margin=margin, chroma=chroma,
            pitch_classes=pitch_classes,
            dominant_pitch_class=dominant,
            dominant_share=dominant_share)

    def finish(self, start: float) -> KeyResult:
        if self.frames == 0:
            raise MusicalKeyError("no audio samples were decoded")
        if self._buffers[0]:
            self._window()  # the trailing short window, if any
        channel_results = tuple(
            self._scope(index + 1, index)
            for index in range(self.channels))
        overall = self._scope(None, self.channels)
        return KeyResult(
            output=None, report_format=None,
            duration=self.frames / self.sample_rate, start=start,
            sample_rate=self.sample_rate, channels=self.channels,
            frames=self.frames, fft_size=self.fft_size,
            windows=self.windows,
            min_frequency=MIN_FREQUENCY,
            max_frequency=min(MAX_FREQUENCY,
                              self.sample_rate / 2.0),
            overall=overall, channel_results=channel_results)


def key_pcm(data: bytes, channels: int, sample_rate: int,
            start: float = 0.0, fft_size: int = DEFAULT_FFT_SIZE,
            ) -> KeyResult:
    """Scan interleaved f32le samples directly (pure, no ffmpeg).

    ``data`` is raw little-endian float samples as the decode
    command writes them; trailing partial samples are
    ignored.  ``start`` is the trim window's offset in scene
    seconds, carried into the result.  The result's
    ``output``/``audio`` are None -- this is the scan core
    :func:`measure_key` streams into.  Empty input (no
    complete frame) is an error, never a fake zero reading.
    """
    channels = _check_channels(channels)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) \
            or not 1000 <= sample_rate <= 192000:
        raise MusicalKeyError(
            f"sample-rate must be 1000..192000, got {sample_rate!r}")
    start = _check_number("start", start)
    if start < 0:
        raise MusicalKeyError(
            f"start must be 0 or more, got {start:g}")
    fft_size = _check_fft_size(fft_size)
    samples = array("f")
    usable = len(data) - (len(data) % (4 * channels))
    samples.frombytes(data[:usable])
    if os.sys.byteorder == "big":  # pragma: no cover - f32le input
        samples.byteswap()
    scanner = _Scanner(channels, sample_rate, fft_size)
    scanner.feed(samples)
    return scanner.finish(start)


def _scope_line(label: str, scope: ChannelKey) -> str:
    if scope.key is None:
        reading = "no key found"
        if scope.confidence is not None:
            reading += f" (best confidence {scope.confidence:.2f})"
    else:
        reading = (f"{scope.key}, confidence "
                   f"{scope.confidence:.2f}, runner-up "
                   f"{scope.runner_up} "
                   f"({scope.runner_up_confidence:.2f}), "
                   f"margin {scope.margin:.2f}")
    strongest = (f", strongest {scope.dominant_pitch_class} "
                 f"({100.0 * scope.dominant_share:.1f}%)"
                 if scope.dominant_pitch_class is not None else "")
    return (f"{label}: {reading}, {scope.pitch_classes} pitch "
            f"classes{strongest} in {scope.windows} windows, "
            f"rms {scope.rms:.4f}, peak {scope.peak:.4f}")


def format_key_report(result: KeyResult) -> str:
    """The human-readable report (the .txt report file's content)."""
    lines = [
        "reelcrew key report",
        f"window: {result.start:g}s + {result.duration:.3f}s, "
        f"{result.channels} channel(s), {result.sample_rate} Hz, "
        f"{result.frames} frames, FFT window {result.fft_size} "
        f"samples ({result.frequency_resolution:.2f} Hz a bin), "
        f"chroma {result.min_frequency:g}.."
        f"{result.max_frequency:g} Hz",
        f"audio: {result.audio.path if result.audio else 'silence'}",
        _scope_line("pooled (mono mix)", result.overall),
    ]
    for scope in result.channel_results:
        lines.append(_scope_line(f"channel {scope.channel}", scope))
    lines.append(f"verdict: {result.verdict}")
    if result.silent:
        lines.append("the whole window is digital silence")
    elif result.key is None:
        lines.append("no clear key: silent, noise-like, a single "
                     "steady note, or two keys fitting equally")
    return "\n".join(lines) + "\n"


def format_key_csv(result: KeyResult) -> str:
    """The per-scope data as CSV (the .csv report's content).

    One row per scope (pooled mono mix first, then each
    channel), with the twelve chroma shares as their own
    columns; undefined values (no key found) are empty
    fields.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        ["scope", "channel", "samples", "windows", "peak",
         "peak_dbfs", "rms", "rms_dbfs", "key", "tonic", "mode",
         "confidence", "runner_up", "runner_up_confidence",
         "margin", "pitch_classes", "dominant_pitch_class",
         "dominant_share"]
        + ["chroma_" + name.replace("#", "_sharp")
           for name in NOTE_NAMES]
        + ["verdict"])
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
            scope.key or "", scope.tonic or "", scope.mode or "",
            number(scope.confidence), scope.runner_up or "",
            number(scope.runner_up_confidence),
            number(scope.margin), scope.pitch_classes,
            scope.dominant_pitch_class or "",
            f"{scope.dominant_share:.6f}"]
            + [f"{share:.6f}" for share in scope.chroma]
            + [scope.verdict])
    return buffer.getvalue()


def measure_key(scene: Scene, output: str | Path | None = None,
                start: float = 0.0, duration: float | None = None,
                audio: AudioTrack | None = None,
                channels: int = 2,
                sample_rate: int = DEFAULT_SAMPLE_RATE,
                fft_size: int = DEFAULT_FFT_SIZE,
                ) -> KeyResult:
    """Measure the estimated musical key of ``scene``'s soundtrack.

    Options are validated (see :func:`key_plan`) and ffmpeg
    is located before any output is touched.  With
    ``output`` the report is also written there -- ``.json``
    for the full machine-readable data, ``.csv`` for one row
    per scope, ``.txt`` for the human summary -- via a
    temporary file moved into place only when decoding,
    scanning and writing succeed, so failures leave no
    partial report and keep any previous file intact.  With
    no ``audio`` the exact-length silence placeholder is
    measured (honest zeros); a missing audio file raises
    ``AudioError`` and an undecodable one
    :class:`MusicalKeyError`.
    """
    out = Path(output) if output is not None else None
    report_format = (infer_key_format(out)
                     if out is not None else None)
    plan = key_plan(scene, start=start, duration=duration,
                    audio=audio, channels=channels,
                    sample_rate=sample_rate, fft_size=fft_size)
    if out is not None and out.is_dir():
        raise MusicalKeyError(f"output path is a directory: {out}")
    if (out is not None and plan.audio is not None
            and Path(plan.audio.path).resolve() == out.resolve()):
        raise MusicalKeyError(
            "output would overwrite the source audio file; "
            "choose a different -o path")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise MusicalKeyError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "decode audio for key measurement")
    scanner = _Scanner(plan.channels, plan.sample_rate,
                       plan.fft_size)
    proc = subprocess.Popen(build_key_command(ffmpeg, plan),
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
        raise MusicalKeyError(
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
        content = format_key_csv(result)
    else:
        content = format_key_report(result)
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        raise MusicalKeyError(
            f"cannot write output in {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    result.size_bytes = out.stat().st_size
    return result
