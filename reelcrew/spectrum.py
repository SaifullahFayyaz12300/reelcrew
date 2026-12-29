"""Spectrum / frequency-band energy for one scene (stdlib + ffmpeg).

The loudness, peaks, crest, stereo, offset and clipping
commands say how loud a scene's fitted soundtrack is, where
it sits, and whether it runs out of room; this command says
where its energy lives in frequency.  A mix can hit every
loudness target and still be mud (all low-mid), thin (no
bass under the voice), or harsh (too much high/air) -- the
band shares, the spectral centroid and the dominant
frequency are the numbers that tell those apart.  The exact
track that sits under the film -- trimmed, padded with
silence (or looped), volume-adjusted and faded to the scene
(or to a ``start``/``duration`` trim window) -- is measured
per channel and pooled across channels.

The fitted track is cut into non-overlapping segments of
``fft_size`` samples (default 4096; the last segment may be
short and is zero-padded to the FFT size), each segment is
Hann-windowed over its actual length, and a pure-Python
radix-2 FFT turns it into a power spectrum.  Segment power
spectra are summed (one-sided: interior bins doubled to
account for the negative frequencies, DC and Nyquist not),
so longer/louder passages weigh in proportion to their
energy and every sample is counted exactly once.  The
pooled scope sums the channels' power spectra, so a louder
channel dominates the pooled reading in proportion to its
energy -- it is never a plain average of the channels'
shares.

Energy is reported in six bands that together cover
0 Hz to Nyquist with no gaps, so the shares always sum to
100% of a non-silent scope:

- **sub** 0-60 Hz (rumble, DC and near-DC live here);
- **bass** 60-250 Hz;
- **low-mid** 250-1000 Hz;
- **mid** 1000-4000 Hz;
- **high** 4000-10000 Hz;
- **air** 10000 Hz to Nyquist.

A band edge above Nyquist (a low ``--sample-rate``) clips
to Nyquist, and a band entirely above Nyquist honestly
reports zero energy.  Per channel and pooled it reports
each band's energy, share of the total (fraction and
percent) and level relative to the total in dB, the
power-weighted spectral centroid (the energy's centre of
gravity in Hz), the spectral bandwidth around it, the 85%
rolloff frequency (the frequency below which 85% of the
energy sits), the dominant frequency (the strongest FFT
bin, DC included, so a constant offset reads as 0 Hz --
see the offset command for that problem) with its band and
share, plus the time-domain RMS and sample peak.  The
plain verdict names the pooled dominant band (for example
``bass-dominant``); digital silence verdicts as
``silence``, with centroid/dominant/rolloff ``None`` (JSON
``null``, an empty CSV field) rather than made-up numbers,
and every share an honest zero.

Decoding is the only ffmpeg step, shared with the loudness
command so the fitting can never drift: the fitted track is
decoded to raw float samples and scanned in a streaming
pass here, buffering at most one segment per channel.
Everything is validated before any output is touched, and
an optional report file (``.json``, ``.csv`` or ``.txt``)
lands via a temporary file moved into place only on
success, so a failed scan never leaves a partial report
behind and never clobbers a previous one (or the source
audio file).  With no audio track the fitted track is the
exact-length silence placeholder the soundtrack export
would write, so every number reports honest zeros instead
of an error; a missing ``--audio`` file is an error
(``AudioError`` for a missing file, ``SpectrumError`` for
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

__all__ = ["SpectrumError", "SpectrumPlan", "BandEnergy",
           "ChannelSpectrum", "SpectrumResult", "spectrum_plan",
           "build_spectrum_command", "spectrum_pcm",
           "measure_spectrum", "format_spectrum_report",
           "format_spectrum_csv", "infer_spectrum_format",
           "spectrum_verdict", "band_for_frequency",
           "SAMPLE_RATES", "REPORT_FORMATS",
           "DEFAULT_SAMPLE_RATE", "DEFAULT_FFT_SIZE",
           "MIN_FFT_SIZE", "MAX_FFT_SIZE", "BANDS",
           "ROLLOFF_FRACTION"]

DEFAULT_SAMPLE_RATE = 48000
REPORT_FORMATS = ("json", "csv", "txt")
DEFAULT_FFT_SIZE = 4096
# Power-of-two FFT sizes only (radix-2); the range keeps the
# frequency resolution useful (256 at 48 kHz is 187.5 Hz a
# bin) without letting a typo demand a huge transform.
MIN_FFT_SIZE = 256
MAX_FFT_SIZE = 65536
# (name, low Hz, high Hz or None for Nyquist); contiguous,
# covering 0..Nyquist with no gaps (see module docstring).
BANDS = (("sub", 0.0, 60.0),
         ("bass", 60.0, 250.0),
         ("low-mid", 250.0, 1000.0),
         ("mid", 1000.0, 4000.0),
         ("high", 4000.0, 10000.0),
         ("air", 10000.0, None))
ROLLOFF_FRACTION = 0.85


class SpectrumError(ValueError):
    """Raised when spectrum options are invalid or decoding fails."""


def band_for_frequency(frequency: float) -> str:
    """The band a frequency in Hz falls in (edges go up a band)."""
    for name, _low, high in BANDS:
        if high is None or frequency < high:
            return name
    return BANDS[-1][0]  # pragma: no cover - air has no top


def spectrum_verdict(dominant_band: str | None,
                     total_energy: float) -> str:
    """The plain-words reading of one scope's spectrum."""
    if total_energy <= 0 or dominant_band is None:
        return "silence"
    return f"{dominant_band}-dominant"


@dataclass(frozen=True)
class BandEnergy:
    """One frequency band's share of one scope's energy.

    ``low_hz``/``high_hz`` are the band edges clipped to
    Nyquist (a band entirely above Nyquist has both at
    Nyquist and zero energy).  ``share`` is the fraction of
    the scope's total energy, 0..1.
    """

    name: str
    low_hz: float
    high_hz: float
    energy: float
    share: float

    @property
    def share_percent(self) -> float:
        return 100.0 * self.share

    @property
    def level_db(self) -> float | None:
        """dB relative to the scope's total; None for no energy."""
        if self.share <= 0:
            return None
        return 10.0 * math.log10(self.share)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "low_hz": self.low_hz,
            "high_hz": self.high_hz,
            "energy": self.energy,
            "share": self.share,
            "share_percent": self.share_percent,
            "level_db": self.level_db,
        }


@dataclass(frozen=True)
class ChannelSpectrum:
    """Spectrum numbers for one channel (or every channel pooled).

    ``channel`` is 1-based, or None for the pooled scope
    (whose power spectrum sums the channels').  ``energy``
    values are summed one-sided power-spectrum energy in
    arbitrary units -- only their ratios (shares, centroid,
    dominant) are meaningful.  ``centroid_hz``,
    ``bandwidth_hz``, ``rolloff_hz`` and
    ``dominant_frequency_hz`` are None for silence.
    """

    channel: int | None
    samples: int                  # samples measured in this scope
    rms: float                    # time-domain RMS
    peak: float                   # largest |sample|
    total_energy: float
    bands: tuple[BandEnergy, ...]
    centroid_hz: float | None
    bandwidth_hz: float | None
    rolloff_hz: float | None      # 85% energy rolloff
    dominant_frequency_hz: float | None
    dominant_band: str | None
    dominant_share: float         # fraction in the dominant bin

    @property
    def dominant_share_percent(self) -> float:
        return 100.0 * self.dominant_share

    @property
    def silent(self) -> bool:
        return self.total_energy <= 0

    @property
    def verdict(self) -> str:
        return spectrum_verdict(self.dominant_band, self.total_energy)

    def band(self, name: str) -> BandEnergy:
        """The named band's numbers (KeyError if unknown)."""
        for band in self.bands:
            if band.name == name:
                return band
        raise KeyError(name)

    def to_dict(self) -> dict:
        return {
            "channel": self.channel,
            "samples": self.samples,
            "rms": self.rms,
            "peak": self.peak,
            "total_energy": self.total_energy,
            "bands": [b.to_dict() for b in self.bands],
            "centroid_hz": self.centroid_hz,
            "bandwidth_hz": self.bandwidth_hz,
            "rolloff_hz": self.rolloff_hz,
            "dominant_frequency_hz": self.dominant_frequency_hz,
            "dominant_band": self.dominant_band,
            "dominant_share": self.dominant_share,
            "dominant_share_percent": self.dominant_share_percent,
            "silent": self.silent,
            "verdict": self.verdict,
        }


@dataclass
class SpectrumPlan:
    """A validated spectrum scan: every number it uses."""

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
    def segment_count(self) -> int:
        """FFT segments per channel (the last may be short)."""
        return -(-self.samples // self.fft_size)

    @property
    def frequency_resolution(self) -> float:
        """Hz per FFT bin."""
        return self.sample_rate / self.fft_size

    @property
    def nyquist(self) -> float:
        return self.sample_rate / 2.0


@dataclass
class SpectrumResult:
    output: Path | None           # report file, if one was written
    report_format: str | None     # "json" / "csv" / "txt" / None
    duration: float               # scanned seconds (frames / rate)
    start: float                  # trim window start, scene seconds
    sample_rate: int
    channels: int
    frames: int                   # samples per channel scanned
    fft_size: int
    segments: int                 # FFT segments per channel scanned
    overall: ChannelSpectrum      # every channel pooled
    channel_results: tuple[ChannelSpectrum, ...]
    size_bytes: int | None = None  # report file size, if written
    audio: AudioTrack | None = None

    @property
    def frequency_resolution(self) -> float:
        return self.sample_rate / self.fft_size

    @property
    def nyquist(self) -> float:
        return self.sample_rate / 2.0

    @property
    def silent(self) -> bool:
        return self.overall.silent

    @property
    def verdict(self) -> str:
        return self.overall.verdict

    @property
    def dominant_band(self) -> str | None:
        return self.overall.dominant_band

    @property
    def dominant_frequency_hz(self) -> float | None:
        return self.overall.dominant_frequency_hz

    @property
    def centroid_hz(self) -> float | None:
        return self.overall.centroid_hz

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
            "segments": self.segments,
            "frequency_resolution": self.frequency_resolution,
            "nyquist": self.nyquist,
            "bands": [{"name": name,
                       "low_hz": min(low, self.nyquist),
                       "high_hz": (self.nyquist if high is None
                                   else min(high, self.nyquist))}
                      for name, low, high in BANDS],
            "overall": self.overall.to_dict(),
            "channel_results": [c.to_dict()
                                for c in self.channel_results],
            "silent": self.silent,
            "verdict": self.verdict,
            "dominant_band": self.dominant_band,
            "dominant_frequency_hz": self.dominant_frequency_hz,
            "centroid_hz": self.centroid_hz,
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SpectrumError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise SpectrumError(
            f"{name} must be a finite number, got {value}")
    return value


def _check_channels(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or value not in (1, 2):
        raise SpectrumError(
            f"channels must be 1 (mono) or 2 (stereo), got {value!r}")
    return value


def _check_fft_size(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or value < MIN_FFT_SIZE or value > MAX_FFT_SIZE \
            or value & (value - 1):
        raise SpectrumError(
            f"fft-size must be a power of two between "
            f"{MIN_FFT_SIZE} and {MAX_FFT_SIZE}, got {value!r}")
    return value


def infer_spectrum_format(output: str | Path) -> str:
    """Report format implied by an output path (.json/.csv/.txt)."""
    suffix = Path(output).suffix.lower().lstrip(".")
    if suffix not in REPORT_FORMATS:
        raise SpectrumError(
            f"spectrum report output must end in .json, .csv or "
            f".txt, got {Path(output).name!r}")
    return suffix


def spectrum_plan(scene: Scene, start: float = 0.0,
                  duration: float | None = None,
                  audio: AudioTrack | None = None,
                  channels: int = 2,
                  sample_rate: int = DEFAULT_SAMPLE_RATE,
                  fft_size: int = DEFAULT_FFT_SIZE,
                  ) -> SpectrumPlan:
    """Validate spectrum options against ``scene``; pure.

    ``duration`` defaults to the rest of the scene from
    ``start``.  ``audio``, when given, is validated against
    the scanned window's length (fades must fit it, as in
    the film exports); without it the scan is of the silence
    placeholder of exactly the window's length.
    ``fft_size`` must be a power of two between
    ``MIN_FFT_SIZE`` and ``MAX_FFT_SIZE``; it may exceed the
    scanned length -- then there is one short, zero-padded
    segment, honestly reported in the segment count.
    """
    fft_size = _check_fft_size(fft_size)
    try:
        fitted = loudness_plan(
            scene, start=start, duration=duration, audio=audio,
            channels=channels, sample_rate=sample_rate)
    except LoudnessError as exc:
        # Same validation, this command's error type.
        raise SpectrumError(str(exc)) from exc
    return SpectrumPlan(start=fitted.start, duration=fitted.duration,
                        channels=fitted.channels,
                        sample_rate=fitted.sample_rate,
                        fft_size=fft_size, audio=fitted.audio)


def build_spectrum_command(ffmpeg: str, plan: SpectrumPlan) -> list[str]:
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


class _Scanner:
    """Streaming spectrum scan over interleaved floats.

    Fed chunk by chunk (a whole buffer is one chunk); keeps
    one segment buffer per channel, each channel's summed
    one-sided power spectrum, and time-domain RMS/peak
    totals.  A short final segment is Hann-windowed over
    its actual length and zero-padded to the FFT size.
    """

    def __init__(self, channels: int, sample_rate: int,
                 fft_size: int = DEFAULT_FFT_SIZE):
        self.channels = channels
        self.sample_rate = sample_rate
        self.fft_size = fft_size
        self.frames = 0
        self.segments = 0
        self._buffers: list[list[float]] = [[] for _ in range(channels)]
        self._power = [[0.0] * (fft_size // 2 + 1)
                       for _ in range(channels)]
        self._sum_squares = [0.0] * channels
        self._peak = [0.0] * channels

    def feed(self, samples) -> None:
        channels = self.channels
        for base in range(0, len(samples) - channels + 1, channels):
            for channel in range(channels):
                value = samples[base + channel]
                self._buffers[channel].append(value)
                self._sum_squares[channel] += value * value
                if abs(value) > self._peak[channel]:
                    self._peak[channel] = abs(value)
            self.frames += 1
            if len(self._buffers[0]) == self.fft_size:
                self._segment()

    def _segment(self) -> None:
        size = self.fft_size
        for channel in range(self.channels):
            segment = self._buffers[channel]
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
                power = self._power[channel]
                for bin_index in range(size // 2 + 1):
                    value = spectrum[bin_index]
                    energy = (value.real * value.real
                              + value.imag * value.imag)
                    if 0 < bin_index < size // 2:
                        energy *= 2.0  # negative frequencies
                    power[bin_index] += energy
            self._buffers[channel] = []
        self.segments += 1

    def _scope(self, channel: int | None, power: list[float],
               samples: int, sum_squares: float,
               peak: float) -> ChannelSpectrum:
        resolution = self.sample_rate / self.fft_size
        nyquist = self.sample_rate / 2.0
        total = sum(power)
        edges = [(name, min(low, nyquist),
                  nyquist if high is None else min(high, nyquist))
                 for name, low, high in BANDS]
        energies = [0.0] * len(BANDS)
        bin_bands = [0] * len(power)
        if total > 0:
            # Each bin lands in exactly one band: the band
            # whose clipped edges contain it (an edge bin
            # goes up a band), with the Nyquist bin in the
            # highest band that is not clipped empty.
            last_live = max(index for index, (_name, low, top)
                            in enumerate(edges) if low < top)
            for bin_index, value in enumerate(power):
                frequency = bin_index * resolution
                for index, (_name, low, top) in enumerate(edges):
                    if low <= frequency < top:
                        energies[index] += value
                        bin_bands[bin_index] = index
                        break
                else:
                    energies[last_live] += value
                    bin_bands[bin_index] = last_live
        bands = [BandEnergy(
            name=name, low_hz=low, high_hz=top,
            energy=energies[index],
            share=energies[index] / total if total > 0 else 0.0)
            for index, (name, low, top) in enumerate(edges)]
        if total > 0:
            centroid = sum(index * resolution * value
                           for index, value in enumerate(power)) / total
            variance = sum(
                value * (index * resolution - centroid) ** 2
                for index, value in enumerate(power)) / total
            bandwidth = math.sqrt(max(0.0, variance))
            threshold = ROLLOFF_FRACTION * total
            running = 0.0
            rolloff = nyquist
            for index, value in enumerate(power):
                running += value
                if running >= threshold:
                    rolloff = index * resolution
                    break
            dominant_bin = max(range(len(power)),
                               key=lambda index: power[index])
            dominant_frequency = dominant_bin * resolution
            dominant_band = edges[bin_bands[dominant_bin]][0]
            dominant_share = power[dominant_bin] / total
        else:
            centroid = bandwidth = rolloff = None
            dominant_frequency = dominant_band = None
            dominant_share = 0.0
        return ChannelSpectrum(
            channel=channel, samples=samples,
            rms=math.sqrt(sum_squares / samples) if samples else 0.0,
            peak=peak, total_energy=total, bands=tuple(bands),
            centroid_hz=centroid, bandwidth_hz=bandwidth,
            rolloff_hz=rolloff,
            dominant_frequency_hz=dominant_frequency,
            dominant_band=dominant_band,
            dominant_share=dominant_share)

    def finish(self, start: float) -> SpectrumResult:
        if self.frames == 0:
            raise SpectrumError("no audio samples were decoded")
        if self._buffers[0]:
            self._segment()
        channel_results = tuple(
            self._scope(index + 1, self._power[index], self.frames,
                        self._sum_squares[index], self._peak[index])
            for index in range(self.channels))
        pooled_power = [sum(values) for values in zip(*self._power)]
        overall = self._scope(
            None, pooled_power, self.frames * self.channels,
            sum(self._sum_squares), max(self._peak))
        return SpectrumResult(
            output=None, report_format=None,
            duration=self.frames / self.sample_rate, start=start,
            sample_rate=self.sample_rate, channels=self.channels,
            frames=self.frames, fft_size=self.fft_size,
            segments=self.segments, overall=overall,
            channel_results=channel_results)


def spectrum_pcm(data: bytes, channels: int, sample_rate: int,
                 start: float = 0.0,
                 fft_size: int = DEFAULT_FFT_SIZE,
                 ) -> SpectrumResult:
    """Scan interleaved f32le samples directly (pure, no ffmpeg).

    ``data`` is raw little-endian float samples as the decode
    command writes them; trailing partial samples are
    ignored.  ``start`` is the trim window's offset in scene
    seconds, carried into the result.  The result's
    ``output``/``audio`` are None -- this is the scan core
    :func:`measure_spectrum` streams into.  Empty input (no
    complete frame) is an error, never a fake zero reading.
    """
    channels = _check_channels(channels)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) \
            or not 1000 <= sample_rate <= 192000:
        raise SpectrumError(
            f"sample-rate must be 1000..192000, got {sample_rate!r}")
    fft_size = _check_fft_size(fft_size)
    start = _check_number("start", start)
    if start < 0:
        raise SpectrumError(f"start must be 0 or more, got {start:g}")
    samples = array("f")
    usable = len(data) - (len(data) % (4 * channels))
    samples.frombytes(data[:usable])
    if os.sys.byteorder == "big":  # pragma: no cover - f32le input
        samples.byteswap()
    scanner = _Scanner(channels, sample_rate, fft_size)
    scanner.feed(samples)
    return scanner.finish(start)


def _hz_text(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f} Hz"


def _scope_line(label: str, scope: ChannelSpectrum) -> str:
    bands = ", ".join(
        f"{band.name} {band.share_percent:.1f}%"
        for band in scope.bands)
    line = (f"{label}: {bands}; centroid "
            f"{_hz_text(scope.centroid_hz)}, dominant "
            f"{_hz_text(scope.dominant_frequency_hz)}")
    if scope.dominant_band is not None:
        line += (f" ({scope.dominant_band}, "
                 f"{scope.dominant_share_percent:.1f}% of energy)")
    line += (f", 85% rolloff {_hz_text(scope.rolloff_hz)}, "
             f"rms {scope.rms:.4f}, peak {scope.peak:.4f}")
    return line


def format_spectrum_report(result: SpectrumResult) -> str:
    """The human-readable report (the .txt report file's content)."""
    lines = [
        "reelcrew spectrum report",
        f"window: {result.start:g}s + {result.duration:.3f}s, "
        f"{result.channels} channel(s), {result.sample_rate} Hz, "
        f"{result.frames} frames, FFT {result.fft_size} "
        f"({result.segments} segment(s), "
        f"{result.frequency_resolution:g} Hz/bin, "
        f"Nyquist {result.nyquist:g} Hz)",
        "bands: " + ", ".join(
            f"{band.name} {band.low_hz:g}-{band.high_hz:g} Hz"
            for band in result.overall.bands),
        f"audio: {result.audio.path if result.audio else 'silence'}",
        _scope_line("pooled", result.overall),
    ]
    for scope in result.channel_results:
        lines.append(_scope_line(f"channel {scope.channel}", scope))
    lines.append(f"verdict: {result.verdict}")
    if result.silent:
        lines.append("the whole window is digital silence")
    return "\n".join(lines) + "\n"


def format_spectrum_csv(result: SpectrumResult) -> str:
    """The per-band data as CSV (the .csv report's content).

    One row per band per scope (pooled first, then each
    channel), with the scope's centroid/dominant/rolloff
    repeated on its rows; undefined values (silence) are
    empty fields.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["scope", "channel", "band", "low_hz", "high_hz",
                     "energy", "share", "share_percent", "level_db",
                     "centroid_hz", "bandwidth_hz", "rolloff_hz",
                     "dominant_frequency_hz", "dominant_band",
                     "rms", "peak", "verdict"])
    scopes = [("pooled", result.overall)]
    scopes += [(f"channel {scope.channel}", scope)
               for scope in result.channel_results]
    for label, scope in scopes:
        for band in scope.bands:
            def number(value):
                return "" if value is None else f"{value:.6f}"

            writer.writerow([
                label,
                "" if scope.channel is None else scope.channel,
                band.name, f"{band.low_hz:.6f}",
                f"{band.high_hz:.6f}", f"{band.energy:.6f}",
                f"{band.share:.6f}", f"{band.share_percent:.6f}",
                number(band.level_db), number(scope.centroid_hz),
                number(scope.bandwidth_hz), number(scope.rolloff_hz),
                number(scope.dominant_frequency_hz),
                scope.dominant_band or "", f"{scope.rms:.6f}",
                f"{scope.peak:.6f}", scope.verdict])
    return buffer.getvalue()


def measure_spectrum(scene: Scene, output: str | Path | None = None,
                     start: float = 0.0, duration: float | None = None,
                     audio: AudioTrack | None = None,
                     channels: int = 2,
                     sample_rate: int = DEFAULT_SAMPLE_RATE,
                     fft_size: int = DEFAULT_FFT_SIZE,
                     ) -> SpectrumResult:
    """Measure the spectrum of ``scene``'s fitted soundtrack.

    Options are validated (see :func:`spectrum_plan`) and
    ffmpeg is located before any output is touched.  With
    ``output`` the report is also written there -- ``.json``
    for the full machine-readable data, ``.csv`` for one row
    per band per scope, ``.txt`` for the human summary --
    via a temporary file moved into place only when
    decoding, scanning and writing succeed, so failures
    leave no partial report and keep any previous file
    intact.  With no ``audio`` the exact-length silence
    placeholder is measured (honest zeros); a missing audio
    file raises ``AudioError`` and an undecodable one
    :class:`SpectrumError`.
    """
    out = Path(output) if output is not None else None
    report_format = (infer_spectrum_format(out)
                     if out is not None else None)
    plan = spectrum_plan(scene, start=start, duration=duration,
                         audio=audio, channels=channels,
                         sample_rate=sample_rate, fft_size=fft_size)
    if out is not None and out.is_dir():
        raise SpectrumError(f"output path is a directory: {out}")
    if (out is not None and plan.audio is not None
            and Path(plan.audio.path).resolve() == out.resolve()):
        raise SpectrumError(
            "output would overwrite the source audio file; "
            "choose a different -o path")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SpectrumError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "decode audio for spectrum measurement")
    scanner = _Scanner(plan.channels, plan.sample_rate, plan.fft_size)
    proc = subprocess.Popen(build_spectrum_command(ffmpeg, plan),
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
        raise SpectrumError(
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
        content = format_spectrum_csv(result)
    else:
        content = format_spectrum_report(result)
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        raise SpectrumError(
            f"cannot write output in {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    result.size_bytes = out.stat().st_size
    return result
