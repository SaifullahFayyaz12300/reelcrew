"""Loudness measurement for one scene (standard library + ffmpeg).

The soundtrack export gets the fitted audio track *out* of a
scene and the waveform export draws it; this command measures
it: how loud the exact track that sits under the film actually
is -- trimmed, padded with silence (or looped),
volume-adjusted and faded to the scene (or to a
``start``/``duration`` trim window of it) -- so a creator can
check a mix against a platform target before uploading, spot a
clipping or near-silent bed, and see how much gain a target
would need (and whether that gain would push the peaks over).

Reported, overall and per channel where it makes sense:

- integrated loudness in LUFS, K-weighted with absolute and
  relative gating in the spirit of ITU-R BS.1770 (400 ms
  blocks, 75% overlap, -70 LUFS absolute gate, -10 LU relative
  gate).  It is an approximation -- channel weights are 1.0
  for mono/left/right and there is no surround weighting --
  but it tracks a broadcast meter closely for mono/stereo.
- momentary (400 ms) and short-term (3 s) maximum loudness.
- RMS and sample peak, linear and dBFS, plus a true-peak
  estimate from 4x cubic interpolation between samples (the
  peaks a codec or DAC can reconstruct above the sample peak).
- crest factor (peak minus RMS, in dB), DC offset per channel.
- silence: percentage of the window in silent runs (at least
  50 ms under a threshold, default -60 dBFS, so zero crossings
  of a loud tone never count), the longest silent run, and
  leading/trailing silence -- the padded tail of a short
  track shows up here.
- clipped samples (at/over 0.999 full scale), count and %.
- with ``target_lufs``: the gain that would hit the target
  and the true peak that gain would produce.

With no audio track the measurement is of the exact-length
silence placeholder the soundtrack export would write, so a
silent scene reports honestly silent numbers (loudness and
dBFS values are ``None``/null, never a fake floor) instead of
an error.

Decoding is the only ffmpeg step: the fitted track is decoded
to raw float samples and measured in a streaming pass here --
K-weighting filters, block energies and peak interpolation
are pure Python, and only 100 ms block energies are kept, so
even an hour-long window never buffers the whole track.
Everything is validated before any output is touched, and an
optional report file (``.json`` or ``.txt``) lands via a
temporary file moved into place only on success, so a failed
measurement never leaves a partial report behind and never
clobbers a previous one (or the source audio file).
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

from .audio import AudioTrack, audio_filter, audio_input_args, validate_audio
from .scene import Scene

__all__ = ["LoudnessError", "LoudnessPlan", "LoudnessResult",
           "ChannelStats", "loudness_plan", "build_loudness_command",
           "measure_pcm", "measure_loudness",
           "format_loudness_report", "infer_report_format",
           "SAMPLE_RATES", "DEFAULT_SAMPLE_RATE",
           "DEFAULT_SILENCE_THRESHOLD_DB", "REPORT_FORMATS"]

SAMPLE_RATES = (8000, 16000, 22050, 32000, 44100, 48000,
                88200, 96000, 176400, 192000)
DEFAULT_SAMPLE_RATE = 48000
DEFAULT_SILENCE_THRESHOLD_DB = -60.0
REPORT_FORMATS = ("json", "txt")
# Guard against accidental enormous measurements (one hour), as
# in the soundtrack/waveform exports; trim the window instead.
MAX_DURATION = 3600.0
# A sample this close to full scale counts as clipped.
_CLIP_LEVEL = 0.999
# BS.1770 gating constants.
_ABSOLUTE_GATE_LUFS = -70.0
_RELATIVE_GATE_LU = -10.0
_LOUDNESS_OFFSET = -0.691


class LoudnessError(ValueError):
    """Raised when loudness options are invalid or decoding fails."""


@dataclass(frozen=True)
class ChannelStats:
    """Measured numbers for one channel (mono, left or right)."""

    name: str
    rms: float                    # linear, 1.0 = full scale
    rms_dbfs: float | None        # None when digital silence
    peak: float
    peak_dbfs: float | None
    true_peak: float              # 4x-interpolated estimate
    true_peak_dbfs: float | None
    dc_offset: float
    clipped_samples: int

    def to_dict(self) -> dict:
        return {"name": self.name, "rms": self.rms,
                "rms_dbfs": self.rms_dbfs, "peak": self.peak,
                "peak_dbfs": self.peak_dbfs,
                "true_peak": self.true_peak,
                "true_peak_dbfs": self.true_peak_dbfs,
                "dc_offset": self.dc_offset,
                "clipped_samples": self.clipped_samples}


@dataclass
class LoudnessPlan:
    """A validated loudness measurement: every number it uses."""

    start: float                  # trim window start, seconds
    duration: float               # trim window length, seconds
    channels: int                 # 1 (mono) or 2 (stereo)
    sample_rate: int
    silence_threshold_db: float = DEFAULT_SILENCE_THRESHOLD_DB
    target_lufs: float | None = None
    audio: AudioTrack | None = None

    @property
    def samples(self) -> int:
        """Samples per channel the decode should produce."""
        return max(1, round(self.duration * self.sample_rate))


@dataclass
class LoudnessResult:
    output: Path | None           # report file, if one was written
    report_format: str | None     # "json" / "txt" / None
    duration: float               # measured seconds (frames / rate)
    start: float
    sample_rate: int
    channels: int
    frames: int                   # samples per channel measured
    integrated_lufs: float | None
    momentary_max_lufs: float | None
    short_term_max_lufs: float | None
    rms: float
    rms_dbfs: float | None
    peak: float
    peak_dbfs: float | None
    true_peak: float
    true_peak_dbfs: float | None
    crest_factor_db: float | None
    silence_threshold_db: float
    silence_percent: float
    longest_silence_seconds: float
    leading_silence_seconds: float
    trailing_silence_seconds: float
    clipped_samples: int
    clipped_percent: float
    silent: bool
    channel_stats: tuple[ChannelStats, ...]
    target_lufs: float | None = None
    gain_to_target_db: float | None = None
    projected_true_peak_dbfs: float | None = None
    size_bytes: int | None = None  # report file size, if written
    audio: AudioTrack | None = None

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
            "integrated_lufs": self.integrated_lufs,
            "momentary_max_lufs": self.momentary_max_lufs,
            "short_term_max_lufs": self.short_term_max_lufs,
            "rms": self.rms,
            "rms_dbfs": self.rms_dbfs,
            "peak": self.peak,
            "peak_dbfs": self.peak_dbfs,
            "true_peak": self.true_peak,
            "true_peak_dbfs": self.true_peak_dbfs,
            "crest_factor_db": self.crest_factor_db,
            "silence_threshold_dbfs": self.silence_threshold_db,
            "silence_percent": self.silence_percent,
            "longest_silence_seconds": self.longest_silence_seconds,
            "leading_silence_seconds": self.leading_silence_seconds,
            "trailing_silence_seconds": self.trailing_silence_seconds,
            "clipped_samples": self.clipped_samples,
            "clipped_percent": self.clipped_percent,
            "silent": self.silent,
            "target_lufs": self.target_lufs,
            "gain_to_target_db": self.gain_to_target_db,
            "projected_true_peak_dbfs":
                self.projected_true_peak_dbfs,
            "channel_stats": [c.to_dict() for c in self.channel_stats],
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LoudnessError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise LoudnessError(f"{name} must be a finite number, got {value}")
    return value


def _check_channels(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or value not in (1, 2):
        raise LoudnessError(
            f"channels must be 1 (mono) or 2 (stereo), got {value!r}")
    return value


def _check_threshold(value) -> float:
    value = _check_number("silence-threshold", value)
    if not -120.0 <= value <= 0.0:
        raise LoudnessError(
            f"silence-threshold must be -120..0 dBFS, got {value:g}")
    return value


def _check_target(value) -> float | None:
    if value is None:
        return None
    value = _check_number("target", value)
    if not -70.0 <= value <= 0.0:
        raise LoudnessError(
            f"target must be -70..0 LUFS, got {value:g}")
    return value


def infer_report_format(output: str | Path) -> str:
    """Report format implied by an output path (.json or .txt)."""
    suffix = Path(output).suffix.lower().lstrip(".")
    if suffix not in REPORT_FORMATS:
        raise LoudnessError(
            f"loudness report output must end in .json or .txt, "
            f"got {Path(output).name!r}")
    return suffix


def loudness_plan(scene: Scene, start: float = 0.0,
                  duration: float | None = None,
                  audio: AudioTrack | None = None,
                  channels: int = 2,
                  sample_rate: int = DEFAULT_SAMPLE_RATE,
                  silence_threshold_db: float =
                  DEFAULT_SILENCE_THRESHOLD_DB,
                  target_lufs: float | None = None) -> LoudnessPlan:
    """Validate loudness options against ``scene``; pure, writes nothing.

    ``duration`` defaults to the rest of the scene from
    ``start``.  ``audio``, when given, is validated against the
    measured window's length (fades must fit it, as in the film
    exports); without it the measurement is of the silence
    placeholder of exactly the window's length.
    """
    if not isinstance(scene, Scene):
        raise LoudnessError(
            f"scene must be a Scene, got {type(scene).__name__}")
    if not scene.duration > 0:
        raise LoudnessError(
            f"scene duration must be > 0, got {scene.duration}")

    channels = _check_channels(channels)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) \
            or sample_rate not in SAMPLE_RATES:
        raise LoudnessError(
            f"sample-rate must be one of "
            f"{', '.join(str(r) for r in SAMPLE_RATES)}, "
            f"got {sample_rate!r}")
    silence_threshold_db = _check_threshold(silence_threshold_db)
    target_lufs = _check_target(target_lufs)

    start = _check_number("start", start)
    if start < 0:
        raise LoudnessError(f"start must be 0 or more, got {start:g}")
    if start >= scene.duration:
        raise LoudnessError(
            f"start ({start:g}s) is at or past the end of the "
            f"scene ({scene.duration:g}s)")
    if duration is None:
        duration = scene.duration - start
    else:
        duration = _check_number("duration", duration)
        if duration <= 0:
            raise LoudnessError(
                f"duration must be more than 0, got {duration:g}")
        if start + duration > scene.duration + 1e-9:
            raise LoudnessError(
                f"start + duration ({start:g}s + {duration:g}s) runs "
                f"past the end of the scene ({scene.duration:g}s); "
                f"at most {scene.duration - start:g}s is available")
        duration = min(duration, scene.duration - start)
    if duration > MAX_DURATION:
        raise LoudnessError(
            f"this loudness window would span {duration:g}s (limit "
            f"{MAX_DURATION:g}s); trim it with start/duration")

    if audio is not None:
        validate_audio(audio, duration)

    return LoudnessPlan(start=start, duration=duration,
                        channels=channels, sample_rate=sample_rate,
                        silence_threshold_db=silence_threshold_db,
                        target_lufs=target_lufs, audio=audio)


def _fmt(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def build_loudness_command(ffmpeg: str, plan: LoudnessPlan) -> list[str]:
    """The exact ffmpeg decode command for a plan (pure).

    The fitted track (or ``anullsrc`` silence with no track) is
    decoded to raw little-endian float samples on stdout at the
    plan's rate and channel count, cut to exactly the window's
    length -- the same fitting the soundtrack export encodes,
    so the numbers describe the track as exported.  Float
    samples keep volume-above-1 peaks visible instead of
    clipping them in the decode.
    """
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error"]
    if plan.audio is None:
        layout = "mono" if plan.channels == 1 else "stereo"
        cmd += ["-f", "lavfi", "-i",
                f"anullsrc=channel_layout={layout}"
                f":sample_rate={plan.sample_rate}"]
    else:
        cmd += audio_input_args(plan.audio)
        cmd += ["-vn", "-af", audio_filter(plan.audio, plan.duration)]
    cmd += ["-ac", str(plan.channels), "-ar", str(plan.sample_rate),
            "-t", _fmt(plan.duration), "-f", "f32le", "-"]
    return cmd


def _dbfs(linear: float) -> float | None:
    """dBFS of a linear level; None for digital silence."""
    return 20.0 * math.log10(linear) if linear > 0 else None


def _k_weighting(sample_rate: int):
    """BS.1770 K-weighting biquads (shelf, then high-pass).

    Coefficients are computed for the sample rate from the
    published filter parameters, so any rate measures the same
    way; each stage is ((b0, b1, b2), (a1, a2)) with a0 = 1.
    """
    # Stage 1: high-frequency shelf.
    f0, gain_db, q = 1681.974450955533, 3.999843853973347, \
        0.7071752369554196
    k = math.tan(math.pi * f0 / sample_rate)
    vh = 10.0 ** (gain_db / 20.0)
    vb = vh ** 0.4996667741545416
    a0 = 1.0 + k / q + k * k
    shelf = (((vh + vb * k / q + k * k) / a0,
              2.0 * (k * k - vh) / a0,
              (vh - vb * k / q + k * k) / a0),
             (2.0 * (k * k - 1.0) / a0,
              (1.0 - k / q + k * k) / a0))
    # Stage 2: high-pass (revised low-frequency weighting).
    f0, q = 38.13547087602444, 0.5003270373238773
    k = math.tan(math.pi * f0 / sample_rate)
    a0 = 1.0 + k / q + k * k
    highpass = ((1.0, -2.0, 1.0),
                (2.0 * (k * k - 1.0) / a0,
                 (1.0 - k / q + k * k) / a0))
    return shelf, highpass


class _Analyzer:
    """Streaming measurement over interleaved float samples.

    Fed chunk by chunk (a whole buffer is one chunk); keeps
    only per-channel running totals, filter state, the last few
    samples per channel for true-peak interpolation, and one
    K-weighted energy sum per 100 ms segment for gating.
    """

    def __init__(self, channels: int, sample_rate: int,
                 silence_threshold_db: float):
        self.channels = channels
        self.sample_rate = sample_rate
        self.silence_level = 10.0 ** (silence_threshold_db / 20.0)
        self.segment_frames = max(1, round(sample_rate * 0.1))
        self.frames = 0
        self.sum_sq = [0.0] * channels
        self.sum = [0.0] * channels
        self.peak = [0.0] * channels
        self.true_peak = [0.0] * channels
        self.clipped = [0] * channels
        self.history = [[0.0, 0.0, 0.0] for _ in range(channels)]
        self.seen = [0] * channels
        shelf, highpass = _k_weighting(sample_rate)
        self.filters = (shelf, highpass)
        # Per channel, per stage: [x1, x2, y1, y2].
        self.state = [[[0.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 0.0]]
                      for _ in range(channels)]
        self.segments: list[tuple[float, int]] = []
        self._seg_energy = 0.0
        self._seg_frames = 0
        self.silent_frames = 0
        self._run = 0
        self.longest_run = 0
        self.leading_run = 0
        self._still_leading = True
        # Only runs this long count as silence (50 ms), so the
        # zero crossings of a loud tone are not "silence".
        self.min_silence_run = max(1, round(sample_rate * 0.05))

    def feed(self, samples) -> None:
        channels = self.channels
        (sb, sa), (hb, ha) = self.filters
        silence_level = self.silence_level
        for base in range(0, len(samples) - channels + 1, channels):
            frame_peak = 0.0
            for channel in range(channels):
                value = samples[base + channel]
                magnitude = abs(value)
                if magnitude > frame_peak:
                    frame_peak = magnitude
                self.sum_sq[channel] += value * value
                self.sum[channel] += value
                if magnitude > self.peak[channel]:
                    self.peak[channel] = magnitude
                if magnitude >= _CLIP_LEVEL:
                    self.clipped[channel] += 1
                # True-peak estimate: Catmull-Rom cubic through
                # the last three samples and this one, sampled
                # at the quarter points between the middle two.
                hist = self.history[channel]
                if self.seen[channel] >= 3:
                    p0, p1, p2 = hist
                    p3 = value
                    for t in (0.25, 0.5, 0.75):
                        t2 = t * t
                        t3 = t2 * t
                        interp = 0.5 * (
                            2.0 * p1 + (-p0 + p2) * t
                            + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2
                            + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * t3)
                        if abs(interp) > self.true_peak[channel]:
                            self.true_peak[channel] = abs(interp)
                hist[0], hist[1], hist[2] = hist[1], hist[2], value
                self.seen[channel] += 1
                if magnitude > self.true_peak[channel]:
                    self.true_peak[channel] = magnitude
                # K-weighting: shelf, then high-pass.
                state = self.state[channel]
                x1, x2, y1, y2 = state[0]
                y = sb[0] * value + sb[1] * x1 + sb[2] * x2 \
                    - sa[0] * y1 - sa[1] * y2
                state[0] = [value, x1, y, y1]
                x1, x2, y1, y2 = state[1]
                weighted = hb[0] * y + hb[1] * x1 + hb[2] * x2 \
                    - ha[0] * y1 - ha[1] * y2
                state[1] = [y, x1, weighted, y1]
                self._seg_energy += weighted * weighted
            self.frames += 1
            self._seg_frames += 1
            if self._seg_frames >= self.segment_frames:
                self.segments.append((self._seg_energy,
                                      self._seg_frames))
                self._seg_energy = 0.0
                self._seg_frames = 0
            if frame_peak < silence_level:
                self._run += 1
            else:
                self._close_run()
                self._still_leading = False

    def _close_run(self, final: bool = False) -> None:
        """Bank the open silent run if it is long enough to count.

        A run covering the whole measurement counts however
        short it is, so a tiny silent window still reports
        100% silence.
        """
        run = self._run
        self._run = 0
        if not run:
            return
        if run < self.min_silence_run and not (
                final and self._still_leading):
            return
        self.silent_frames += run
        if run > self.longest_run:
            self.longest_run = run
        if self._still_leading:
            self.leading_run = run

    def _window_loudness(self, span: int) -> list[float]:
        """Loudness of every ``span``-segment window (100 ms hop)."""
        segments = list(self.segments)
        if self._seg_frames:
            segments.append((self._seg_energy, self._seg_frames))
        if not segments:
            return []
        windows = []
        if len(segments) <= span:
            windows = [segments]
        else:
            windows = [segments[i:i + span]
                       for i in range(len(segments) - span + 1)]
        levels = []
        for window in windows:
            energy = sum(e for e, _ in window)
            frames = sum(n for _, n in window)
            if energy > 0 and frames > 0:
                levels.append(_LOUDNESS_OFFSET
                              + 10.0 * math.log10(energy / frames))
        return levels

    def finish(self, start: float, silence_threshold_db: float,
               target_lufs: float | None) -> LoudnessResult:
        if self.frames == 0:
            raise LoudnessError("no audio samples were decoded")
        names = ("mono",) if self.channels == 1 else ("left", "right")
        stats = []
        for channel in range(self.channels):
            rms = math.sqrt(self.sum_sq[channel] / self.frames)
            stats.append(ChannelStats(
                name=names[channel], rms=rms, rms_dbfs=_dbfs(rms),
                peak=self.peak[channel],
                peak_dbfs=_dbfs(self.peak[channel]),
                true_peak=self.true_peak[channel],
                true_peak_dbfs=_dbfs(self.true_peak[channel]),
                dc_offset=self.sum[channel] / self.frames,
                clipped_samples=self.clipped[channel]))
        total_samples = self.frames * self.channels
        rms = math.sqrt(sum(self.sum_sq) / total_samples)
        peak = max(self.peak)
        true_peak = max(self.true_peak)
        clipped = sum(self.clipped)

        # Integrated loudness: 400 ms blocks, absolute gate,
        # then relative gate 10 LU under the gated average.
        blocks = self._window_loudness(4)
        gated = [b for b in blocks if b > _ABSOLUTE_GATE_LUFS]
        integrated = None
        if gated:
            def combine(levels):
                mean = sum(10.0 ** ((level - _LOUDNESS_OFFSET) / 10.0)
                           for level in levels) / len(levels)
                return _LOUDNESS_OFFSET + 10.0 * math.log10(mean)
            relative = combine(gated) + _RELATIVE_GATE_LU
            kept = [b for b in gated if b > relative]
            integrated = combine(kept or gated)
        momentary = max(blocks) if blocks else None
        short_term_levels = self._window_loudness(30)
        short_term = max(short_term_levels) if short_term_levels else None

        gain = projected = None
        if target_lufs is not None and integrated is not None:
            gain = target_lufs - integrated
            if _dbfs(true_peak) is not None:
                projected = _dbfs(true_peak) + gain
        trailing = self._run if (
            self._run >= self.min_silence_run
            or self._still_leading) else 0
        self._close_run(final=True)
        return LoudnessResult(
            output=None, report_format=None,
            duration=self.frames / self.sample_rate, start=start,
            sample_rate=self.sample_rate, channels=self.channels,
            frames=self.frames, integrated_lufs=integrated,
            momentary_max_lufs=momentary,
            short_term_max_lufs=short_term,
            rms=rms, rms_dbfs=_dbfs(rms), peak=peak,
            peak_dbfs=_dbfs(peak), true_peak=true_peak,
            true_peak_dbfs=_dbfs(true_peak),
            crest_factor_db=(_dbfs(peak) - _dbfs(rms)
                             if peak > 0 and rms > 0 else None),
            silence_threshold_db=silence_threshold_db,
            silence_percent=100.0 * self.silent_frames / self.frames,
            longest_silence_seconds=self.longest_run / self.sample_rate,
            leading_silence_seconds=self.leading_run / self.sample_rate,
            trailing_silence_seconds=trailing / self.sample_rate,
            clipped_samples=clipped,
            clipped_percent=100.0 * clipped / total_samples,
            silent=peak == 0.0, channel_stats=tuple(stats),
            target_lufs=target_lufs, gain_to_target_db=gain,
            projected_true_peak_dbfs=projected)


def measure_pcm(data: bytes, channels: int, sample_rate: int,
                silence_threshold_db: float =
                DEFAULT_SILENCE_THRESHOLD_DB,
                target_lufs: float | None = None,
                start: float = 0.0) -> LoudnessResult:
    """Measure interleaved f32le samples directly (pure, no ffmpeg).

    ``data`` is raw little-endian float samples as the decode
    command writes them; trailing partial samples are ignored.
    The result's ``output``/``audio`` are None -- this is the
    measurement core :func:`measure_loudness` streams into.
    """
    channels = _check_channels(channels)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) \
            or not 1000 <= sample_rate <= 192000:
        raise LoudnessError(
            f"sample-rate must be 1000..192000, got {sample_rate!r}")
    silence_threshold_db = _check_threshold(silence_threshold_db)
    target_lufs = _check_target(target_lufs)
    samples = array("f")
    usable = len(data) - (len(data) % (4 * channels))
    samples.frombytes(data[:usable])
    if os.sys.byteorder == "big":  # pragma: no cover - f32le input
        samples.byteswap()
    analyzer = _Analyzer(channels, sample_rate, silence_threshold_db)
    analyzer.feed(samples)
    return analyzer.finish(start, silence_threshold_db, target_lufs)


def _show(value: float | None, unit: str, places: int = 1) -> str:
    if value is None:
        return f"-inf {unit} (silent)"
    return f"{value:.{places}f} {unit}"


def format_loudness_report(result: LoudnessResult) -> str:
    """The human-readable report (the .txt report file's content)."""
    lines = [
        "reelcrew loudness report",
        f"window: {result.start:g}s + {result.duration:.3f}s, "
        f"{result.channels} channel(s), {result.sample_rate} Hz, "
        f"{result.frames} frames",
        f"audio: {result.audio.path if result.audio else 'silence'}",
        f"integrated loudness: "
        f"{_show(result.integrated_lufs, 'LUFS')} (approx, gated)",
        f"momentary max: {_show(result.momentary_max_lufs, 'LUFS')}",
        f"short-term max: {_show(result.short_term_max_lufs, 'LUFS')}",
        f"RMS: {_show(result.rms_dbfs, 'dBFS', 2)}",
        f"sample peak: {_show(result.peak_dbfs, 'dBFS', 2)}",
        f"true peak (est): {_show(result.true_peak_dbfs, 'dBTP', 2)}",
        f"crest factor: "
        + (f"{result.crest_factor_db:.2f} dB"
           if result.crest_factor_db is not None else "n/a"),
        f"silence (under {result.silence_threshold_db:g} dBFS): "
        f"{result.silence_percent:.1f}%, longest "
        f"{result.longest_silence_seconds:.3f}s, leading "
        f"{result.leading_silence_seconds:.3f}s, trailing "
        f"{result.trailing_silence_seconds:.3f}s",
        f"clipped samples: {result.clipped_samples} "
        f"({result.clipped_percent:.3f}%)",
    ]
    for channel in result.channel_stats:
        lines.append(
            f"{channel.name}: RMS {_show(channel.rms_dbfs, 'dBFS', 2)}, "
            f"peak {_show(channel.peak_dbfs, 'dBFS', 2)}, "
            f"true peak {_show(channel.true_peak_dbfs, 'dBTP', 2)}, "
            f"DC offset {channel.dc_offset:+.5f}, "
            f"clipped {channel.clipped_samples}")
    if result.target_lufs is not None:
        if result.gain_to_target_db is None:
            lines.append(
                f"target {result.target_lufs:g} LUFS: no gain can "
                f"reach it from silence")
        else:
            lines.append(
                f"target {result.target_lufs:g} LUFS: gain "
                f"{result.gain_to_target_db:+.2f} dB, projected true "
                f"peak {_show(result.projected_true_peak_dbfs, 'dBTP', 2)}")
    return "\n".join(lines) + "\n"


def measure_loudness(scene: Scene, output: str | Path | None = None,
                     start: float = 0.0, duration: float | None = None,
                     audio: AudioTrack | None = None,
                     channels: int = 2,
                     sample_rate: int = DEFAULT_SAMPLE_RATE,
                     silence_threshold_db: float =
                     DEFAULT_SILENCE_THRESHOLD_DB,
                     target_lufs: float | None = None) -> LoudnessResult:
    """Measure ``scene``'s fitted soundtrack loudness.

    Options are validated (see :func:`loudness_plan`) and
    ffmpeg is located before any output is touched.  With
    ``output`` the report is also written there -- ``.json``
    for the machine-readable summary, ``.txt`` for the human
    report -- via a temporary file moved into place only when
    decoding, measuring and writing succeed, so failures leave
    no partial report and keep any previous file intact.
    """
    out = Path(output) if output is not None else None
    report_format = infer_report_format(out) if out is not None else None
    plan = loudness_plan(scene, start=start, duration=duration,
                         audio=audio, channels=channels,
                         sample_rate=sample_rate,
                         silence_threshold_db=silence_threshold_db,
                         target_lufs=target_lufs)
    if out is not None and out.is_dir():
        raise LoudnessError(f"output path is a directory: {out}")
    if (out is not None and plan.audio is not None
            and Path(plan.audio.path).resolve() == out.resolve()):
        raise LoudnessError(
            "output would overwrite the source audio file; "
            "choose a different -o path")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise LoudnessError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "decode audio for loudness measurement")
    analyzer = _Analyzer(plan.channels, plan.sample_rate,
                         plan.silence_threshold_db)
    proc = subprocess.Popen(build_loudness_command(ffmpeg, plan),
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
            analyzer.feed(samples)
        stderr = proc.stderr.read()
        proc.wait()
    except BaseException:
        proc.kill()
        raise
    if proc.returncode != 0:
        message = stderr.decode("utf-8", "replace")
        raise LoudnessError(
            f"ffmpeg failed: {message.strip() or 'unknown error'}")
    result = analyzer.finish(plan.start, plan.silence_threshold_db,
                             plan.target_lufs)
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
        content = format_loudness_report(result)
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        raise LoudnessError(
            f"cannot write output in {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    result.size_bytes = out.stat().st_size
    return result
