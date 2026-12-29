"""Clipping / near-clipping for one scene (stdlib + ffmpeg).

The loudness, peaks, crest, stereo and offset commands say
how loud a scene's fitted soundtrack is, where it sits, and
whether it sits on zero; this command says whether it ever
runs out of room.  A sample at (or effectively at) full
scale is a sample whose top may have been cut off -- harsh
distortion on loud passages, and a master no platform
encoder will treat kindly.  The exact track that sits under
the film -- trimmed, padded with silence (or looped),
volume-adjusted and faded to the scene (or to a
``start``/``duration`` trim window) -- is measured per
channel, pooled across channels, and in fixed windows
(default 0.5 s, ``--window``; the last window may be short).

Two thresholds, both on the sample magnitude ``|sample|``
and both adjustable:

- **clipped** (default ``>= 0.999`` of full scale, about
  -0.009 dBFS): at full scale for any practical purpose.
  Integer audio tops out at 32767/32768 = 0.99997, so a
  hard-clipped 16-bit sample lands here, while honest
  peaks that merely come close do not;
- **near-clipped** (default ``0.99 <= |sample| < 0.999``,
  about -0.087 dBFS up to the clip threshold): not cut
  off, but with so little headroom that resampling,
  encoding, or a platform's loudness pass can push it
  over.  The two bands are disjoint; ``at_or_near`` counts
  their union (``>= 0.99`` by default).

Per channel and pooled it reports the clipped, near-clipped
and at-or-near counts and their percentages, split by sign
for clipped samples (a one-sided clip points at a DC
offset), samples strictly over full scale (``> 1.0``,
possible in float after a volume boost), the sample peak
and headroom, and the signed extremes.  Clipped *runs* --
maximal stretches of consecutive clipped samples in one
channel -- are counted, with the longest run (samples and
milliseconds, and when it starts) and the first and last
clipped sample times, in scene seconds; one isolated
clipped sample and a 50 ms flat top are different problems
and the run numbers tell them apart.  The pooled scope
counts samples across every channel, and its runs are
*frame* runs: consecutive frames in which at least one
channel is clipped, so a stereo flat top is one pooled
run, not two.  Per window it reports each channel's
clipped and near-clipped counts, the pooled counts, the
frames with any clipping, and the window peak, so the
offending passage is findable.

The plain verdict reads the worst evidence, never an
average: any clipped sample verdicts ``clipped``, else any
near-clipped sample verdicts ``near clipping``, else
``clean``; digital silence verdicts as ``silence``, not as
a clean bill of health.

dBFS values are ``20 * log10(linear)`` and are ``None``
(JSON ``null``, an empty CSV field) for an exact zero
rather than a made-up floor.  With no audio track the
fitted track is the exact-length silence placeholder the
soundtrack export would write, so every number reports
honest zeros instead of an error; a missing ``--audio``
file is an error (``AudioError`` for a missing file,
``ClippingError`` for an undecodable one), as in the
sibling commands.

Decoding is the only ffmpeg step, shared with the loudness
command so the fitting can never drift: the fitted track is
decoded to raw float samples and scanned in a streaming
pass here.  Everything is validated before any output is
touched, and an optional report file (``.json``, ``.csv``
or ``.txt``) lands via a temporary file moved into place
only on success, so a failed scan never leaves a partial
report behind and never clobbers a previous one (or the
source audio file).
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

__all__ = ["ClippingError", "ClippingPlan", "ChannelClipping",
           "ClippingWindow", "ClippingResult", "clipping_plan",
           "build_clipping_command", "clipping_pcm",
           "measure_clipping", "format_clipping_report",
           "format_clipping_csv", "infer_clipping_format",
           "clipping_verdict", "SAMPLE_RATES", "REPORT_FORMATS",
           "DEFAULT_SAMPLE_RATE", "DEFAULT_WINDOW", "MAX_WINDOWS",
           "DEFAULT_CLIP_THRESHOLD", "DEFAULT_NEAR_THRESHOLD"]

DEFAULT_SAMPLE_RATE = 48000
REPORT_FORMATS = ("json", "csv", "txt")
DEFAULT_WINDOW = 0.5          # reporting window, seconds
# A window so small it would produce more windows than this is
# refused (it could only come from a typo); widen the window.
MAX_WINDOWS = 1000000
# Thresholds on |sample| (see module docstring): at/over the
# clip threshold is clipped; at/over the near threshold but
# under the clip threshold is near-clipped.
DEFAULT_CLIP_THRESHOLD = 0.999
DEFAULT_NEAR_THRESHOLD = 0.99


class ClippingError(ValueError):
    """Raised when clipping options are invalid or decoding fails."""


def _dbfs(linear: float | None) -> float | None:
    """dBFS of a linear level; None for exact zero / no value."""
    if linear is None or linear <= 0:
        return None
    return 20.0 * math.log10(linear)


def clipping_verdict(clipped: int, near_clipped: int,
                     peak: float) -> str:
    """The plain-words reading of one scope's counts."""
    if peak == 0.0:
        return "silence"
    if clipped > 0:
        return "clipped"
    if near_clipped > 0:
        return "near clipping (little headroom)"
    return "clean"


@dataclass(frozen=True)
class ChannelClipping:
    """Clipping numbers for one channel (or every channel pooled).

    ``channel`` is 1-based, or None for the pooled scope.
    Pooled counts sum the channels' samples; pooled runs are
    frame runs (consecutive frames with any channel clipped),
    while a channel's runs are its own consecutive clipped
    samples.  ``first_clipped_time`` / ``last_clipped_time``
    and ``longest_run_start`` are scene seconds (the trim
    start included), or None when nothing clipped.
    """

    channel: int | None
    samples: int                  # samples measured in this scope
    clipped: int                  # |sample| >= clip threshold
    near_clipped: int             # near <= |sample| < clip
    clipped_positive: int
    clipped_negative: int
    over_full_scale: int          # |sample| > 1.0
    peak: float                   # largest |sample|
    min_sample: float             # most negative sample
    max_sample: float             # most positive sample
    runs: int                     # clipped runs (see docstring)
    longest_run: int              # samples (frames when pooled)
    longest_run_ms: float
    longest_run_start: float | None
    first_clipped_time: float | None
    last_clipped_time: float | None
    first_near_time: float | None
    last_near_time: float | None

    @property
    def at_or_near(self) -> int:
        """Samples at/over the near threshold (both bands)."""
        return self.clipped + self.near_clipped

    def _percent(self, count: int) -> float:
        return 100.0 * count / self.samples if self.samples else 0.0

    @property
    def clipped_percent(self) -> float:
        return self._percent(self.clipped)

    @property
    def near_clipped_percent(self) -> float:
        return self._percent(self.near_clipped)

    @property
    def at_or_near_percent(self) -> float:
        return self._percent(self.at_or_near)

    @property
    def peak_dbfs(self) -> float | None:
        return _dbfs(self.peak)

    @property
    def headroom_db(self) -> float | None:
        """dB below full scale the peak sits; None for silence.

        Negative when the peak is over full scale.
        """
        peak = self.peak_dbfs
        return None if peak is None else -peak

    @property
    def silent(self) -> bool:
        return self.peak == 0.0

    @property
    def verdict(self) -> str:
        return clipping_verdict(self.clipped, self.near_clipped,
                                self.peak)

    def to_dict(self) -> dict:
        return {
            "channel": self.channel,
            "samples": self.samples,
            "clipped": self.clipped,
            "clipped_percent": self.clipped_percent,
            "near_clipped": self.near_clipped,
            "near_clipped_percent": self.near_clipped_percent,
            "at_or_near": self.at_or_near,
            "at_or_near_percent": self.at_or_near_percent,
            "clipped_positive": self.clipped_positive,
            "clipped_negative": self.clipped_negative,
            "over_full_scale": self.over_full_scale,
            "peak": self.peak,
            "peak_dbfs": self.peak_dbfs,
            "headroom_db": self.headroom_db,
            "min_sample": self.min_sample,
            "max_sample": self.max_sample,
            "runs": self.runs,
            "longest_run": self.longest_run,
            "longest_run_ms": self.longest_run_ms,
            "longest_run_start": self.longest_run_start,
            "first_clipped_time": self.first_clipped_time,
            "last_clipped_time": self.last_clipped_time,
            "first_near_time": self.first_near_time,
            "last_near_time": self.last_near_time,
            "silent": self.silent,
            "verdict": self.verdict,
        }


@dataclass(frozen=True)
class ClippingWindow:
    """One window's clipping counts, in scene seconds."""

    index: int
    start: float                  # scene seconds
    end: float
    duration: float
    frames: int                   # samples per channel in it
    channel_clipped: tuple[int, ...]
    channel_near_clipped: tuple[int, ...]
    clipped: int                  # pooled clipped samples
    near_clipped: int             # pooled near-clipped samples
    frames_with_clipping: int     # frames any channel clipped
    peak: float

    @property
    def at_or_near(self) -> int:
        return self.clipped + self.near_clipped

    @property
    def peak_dbfs(self) -> float | None:
        return _dbfs(self.peak)

    @property
    def verdict(self) -> str:
        return clipping_verdict(self.clipped, self.near_clipped,
                                self.peak)

    def to_dict(self) -> dict:
        return {
            "index": self.index, "start": self.start,
            "end": self.end, "duration": self.duration,
            "frames": self.frames,
            "channel_clipped": list(self.channel_clipped),
            "channel_near_clipped":
                list(self.channel_near_clipped),
            "clipped": self.clipped,
            "near_clipped": self.near_clipped,
            "at_or_near": self.at_or_near,
            "frames_with_clipping": self.frames_with_clipping,
            "peak": self.peak,
            "peak_dbfs": self.peak_dbfs,
            "verdict": self.verdict,
        }


@dataclass
class ClippingPlan:
    """A validated clipping scan: every number it uses."""

    start: float                  # trim window start, seconds
    duration: float               # trim window length, seconds
    channels: int                 # 1 (mono) or 2 (stereo)
    sample_rate: int
    window: float = DEFAULT_WINDOW
    clip_threshold: float = DEFAULT_CLIP_THRESHOLD
    near_threshold: float = DEFAULT_NEAR_THRESHOLD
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
class ClippingResult:
    output: Path | None           # report file, if one was written
    report_format: str | None     # "json" / "csv" / "txt" / None
    duration: float               # scanned seconds (frames / rate)
    start: float                  # trim window start, scene seconds
    sample_rate: int
    channels: int
    frames: int                   # samples per channel scanned
    window: float                 # requested window, seconds
    window_frames: int            # samples per full window
    clip_threshold: float
    near_threshold: float
    overall: ChannelClipping      # every channel pooled
    channel_results: tuple[ChannelClipping, ...]
    windows: tuple[ClippingWindow, ...]
    size_bytes: int | None = None  # report file size, if written
    audio: AudioTrack | None = None

    @property
    def window_count(self) -> int:
        return len(self.windows)

    @property
    def silent(self) -> bool:
        return self.overall.silent

    @property
    def verdict(self) -> str:
        return self.overall.verdict

    @property
    def worst_channel(self) -> int:
        """1-based channel with the most clipped samples.

        Ties break on near-clipped samples, then on peak, so
        the named channel is always the worst evidence.
        """
        return max(self.channel_results,
                   key=lambda c: (c.clipped, c.near_clipped,
                                  c.peak)).channel

    @property
    def clipped_windows(self) -> int:
        return sum(1 for w in self.windows if w.clipped > 0)

    @property
    def near_windows(self) -> int:
        """Windows with near-clipping but no clipping."""
        return sum(1 for w in self.windows
                   if w.clipped == 0 and w.near_clipped > 0)

    @property
    def worst_window(self) -> int:
        """Window with the most clipped samples (then peak)."""
        return max(self.windows,
                   key=lambda w: (w.clipped, w.near_clipped,
                                  w.peak)).index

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
            "clip_threshold": self.clip_threshold,
            "clip_threshold_dbfs": _dbfs(self.clip_threshold),
            "near_threshold": self.near_threshold,
            "near_threshold_dbfs": _dbfs(self.near_threshold),
            "overall": self.overall.to_dict(),
            "channel_results": [c.to_dict()
                                for c in self.channel_results],
            "windows": [w.to_dict() for w in self.windows],
            "silent": self.silent,
            "verdict": self.verdict,
            "worst_channel": self.worst_channel,
            "clipped_windows": self.clipped_windows,
            "near_windows": self.near_windows,
            "worst_window": self.worst_window,
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ClippingError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise ClippingError(
            f"{name} must be a finite number, got {value}")
    return value


def _check_channels(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or value not in (1, 2):
        raise ClippingError(
            f"channels must be 1 (mono) or 2 (stereo), got {value!r}")
    return value


def _check_window(value) -> float:
    value = _check_number("window", value)
    if value <= 0:
        raise ClippingError(f"window must be more than 0, got {value:g}")
    return value


def _check_thresholds(clip_threshold, near_threshold):
    clip = _check_number("clip-threshold", clip_threshold)
    near = _check_number("near-threshold", near_threshold)
    if not 0 < near < clip:
        raise ClippingError(
            f"thresholds must satisfy 0 < near-threshold < "
            f"clip-threshold, got near {near:g}, clip {clip:g}")
    if clip > 1.0:
        raise ClippingError(
            f"clip-threshold must be 1.0 or less (full scale), "
            f"got {clip:g}")
    return clip, near


def infer_clipping_format(output: str | Path) -> str:
    """Report format implied by an output path (.json/.csv/.txt)."""
    suffix = Path(output).suffix.lower().lstrip(".")
    if suffix not in REPORT_FORMATS:
        raise ClippingError(
            f"clipping report output must end in .json, .csv or "
            f".txt, got {Path(output).name!r}")
    return suffix


def clipping_plan(scene: Scene, start: float = 0.0,
                  duration: float | None = None,
                  audio: AudioTrack | None = None,
                  channels: int = 2,
                  sample_rate: int = DEFAULT_SAMPLE_RATE,
                  window: float = DEFAULT_WINDOW,
                  clip_threshold: float = DEFAULT_CLIP_THRESHOLD,
                  near_threshold: float = DEFAULT_NEAR_THRESHOLD,
                  ) -> ClippingPlan:
    """Validate clipping options against ``scene``; pure.

    ``duration`` defaults to the rest of the scene from
    ``start``.  ``audio``, when given, is validated against
    the scanned window's length (fades must fit it, as in
    the film exports); without it the scan is of the silence
    placeholder of exactly the window's length.  ``window``
    may exceed the scanned length -- then there is one
    window, honestly short -- but a window so small it would
    produce more than ``MAX_WINDOWS`` windows is refused, as
    are thresholds that do not satisfy
    ``0 < near < clip <= 1``.
    """
    window = _check_window(window)
    clip, near = _check_thresholds(clip_threshold, near_threshold)
    try:
        fitted = loudness_plan(
            scene, start=start, duration=duration, audio=audio,
            channels=channels, sample_rate=sample_rate)
    except LoudnessError as exc:
        # Same validation, this command's error type.
        raise ClippingError(str(exc)) from exc
    plan = ClippingPlan(start=fitted.start, duration=fitted.duration,
                        channels=fitted.channels,
                        sample_rate=fitted.sample_rate, window=window,
                        clip_threshold=clip, near_threshold=near,
                        audio=fitted.audio)
    if plan.duration / window > MAX_WINDOWS:
        raise ClippingError(
            f"a {window:g}s window over {plan.duration:g}s would "
            f"produce more than {MAX_WINDOWS} windows; "
            f"widen --window")
    return plan


def build_clipping_command(ffmpeg: str, plan: ClippingPlan) -> list[str]:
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


class _Scope:
    """Running totals for one channel (or the pooled frames).

    For a channel, ``add`` sees every sample; for the pooled
    scope it sees one synthetic frame value per frame -- the
    largest-magnitude channel sample, signed -- only for run
    tracking, while counts are summed from the channels at
    ``finish`` time by the scanner.  Run state lives here so
    a run spanning a decode chunk boundary is one run.
    """

    def __init__(self, clip: float, near: float):
        self.clip = clip
        self.near = near
        self.samples = 0
        self.clipped = 0
        self.near_clipped = 0
        self.clipped_positive = 0
        self.clipped_negative = 0
        self.over_full_scale = 0
        self.min_sample = math.inf
        self.max_sample = -math.inf
        self.runs = 0
        self.longest_run = 0
        self.longest_run_start_frame: int | None = None
        self._run = 0
        self._run_start = 0
        self.first_clipped_frame: int | None = None
        self.last_clipped_frame: int | None = None
        self.first_near_frame: int | None = None
        self.last_near_frame: int | None = None

    def add(self, value: float, frame: int) -> None:
        self.samples += 1
        if value < self.min_sample:
            self.min_sample = value
        if value > self.max_sample:
            self.max_sample = value
        magnitude = abs(value)
        if magnitude > 1.0:
            self.over_full_scale += 1
        if magnitude >= self.clip:
            self.clipped += 1
            if value >= 0:
                self.clipped_positive += 1
            else:
                self.clipped_negative += 1
            if self.first_clipped_frame is None:
                self.first_clipped_frame = frame
            self.last_clipped_frame = frame
            if self._run == 0:
                self.runs += 1
                self._run_start = frame
            self._run += 1
            if self._run > self.longest_run:
                self.longest_run = self._run
                self.longest_run_start_frame = self._run_start
        else:
            self._run = 0
            if magnitude >= self.near:
                self.near_clipped += 1
                if self.first_near_frame is None:
                    self.first_near_frame = frame
                self.last_near_frame = frame

    def finish(self, channel: int | None, start: float,
               sample_rate: int,
               pooled: list["ChannelClipping"] | None = None,
               ) -> ChannelClipping:
        def when(frame):
            return (None if frame is None
                    else start + frame / sample_rate)

        if pooled is None:
            samples, clipped = self.samples, self.clipped
            near = self.near_clipped
            positive, negative = (self.clipped_positive,
                                  self.clipped_negative)
            over = self.over_full_scale
            low = self.min_sample if self.samples else 0.0
            high = self.max_sample if self.samples else 0.0
            first_near = when(self.first_near_frame)
            last_near = when(self.last_near_frame)
        else:
            # Counts/extremes sum the channels; run and clipped
            # times come from this scope's frame tracking.
            samples = sum(c.samples for c in pooled)
            clipped = sum(c.clipped for c in pooled)
            near = sum(c.near_clipped for c in pooled)
            positive = sum(c.clipped_positive for c in pooled)
            negative = sum(c.clipped_negative for c in pooled)
            over = sum(c.over_full_scale for c in pooled)
            low = min(c.min_sample for c in pooled)
            high = max(c.max_sample for c in pooled)
            near_times = [c.first_near_time for c in pooled
                          if c.first_near_time is not None]
            first_near = min(near_times) if near_times else None
            near_times = [c.last_near_time for c in pooled
                          if c.last_near_time is not None]
            last_near = max(near_times) if near_times else None
        return ChannelClipping(
            channel=channel, samples=samples, clipped=clipped,
            near_clipped=near, clipped_positive=positive,
            clipped_negative=negative, over_full_scale=over,
            peak=max(abs(low), abs(high)),
            min_sample=low, max_sample=high, runs=self.runs,
            longest_run=self.longest_run,
            longest_run_ms=1000.0 * self.longest_run / sample_rate,
            longest_run_start=when(self.longest_run_start_frame),
            first_clipped_time=when(self.first_clipped_frame),
            last_clipped_time=when(self.last_clipped_frame),
            first_near_time=first_near, last_near_time=last_near)


class _Scanner:
    """Streaming clipping scan over interleaved floats.

    Fed chunk by chunk (a whole buffer is one chunk); keeps
    only the per-channel totals, the pooled frame-run state,
    the open window's counts, and the finished windows.
    """

    def __init__(self, channels: int, sample_rate: int,
                 window: float = DEFAULT_WINDOW,
                 clip_threshold: float = DEFAULT_CLIP_THRESHOLD,
                 near_threshold: float = DEFAULT_NEAR_THRESHOLD):
        self.channels = channels
        self.sample_rate = sample_rate
        self.window = window
        self.clip_threshold = clip_threshold
        self.near_threshold = near_threshold
        self.window_frames = max(1, round(window * sample_rate))
        self.frames = 0
        self._scopes = [_Scope(clip_threshold, near_threshold)
                        for _ in range(channels)]
        self._pooled = _Scope(clip_threshold, near_threshold)
        self._reset_window()
        self._raw_windows: list[tuple] = []

    def _reset_window(self) -> None:
        self._win_frames = 0
        self._win_clipped = [0] * self.channels
        self._win_near = [0] * self.channels
        self._win_frames_clipped = 0
        self._win_peak = 0.0

    def feed(self, samples) -> None:
        channels = self.channels
        clip, near = self.clip_threshold, self.near_threshold
        for base in range(0, len(samples) - channels + 1, channels):
            frame_peak_value = 0.0
            any_clipped = False
            for channel in range(channels):
                value = samples[base + channel]
                self._scopes[channel].add(value, self.frames)
                magnitude = abs(value)
                if magnitude > abs(frame_peak_value):
                    frame_peak_value = value
                if magnitude >= clip:
                    self._win_clipped[channel] += 1
                    any_clipped = True
                elif magnitude >= near:
                    self._win_near[channel] += 1
            # One synthetic value per frame drives pooled runs:
            # clipped exactly when some channel is clipped.
            self._pooled.add(frame_peak_value, self.frames)
            if any_clipped:
                self._win_frames_clipped += 1
            if abs(frame_peak_value) > self._win_peak:
                self._win_peak = abs(frame_peak_value)
            self.frames += 1
            self._win_frames += 1
            if self._win_frames == self.window_frames:
                self._close()

    def _close(self) -> None:
        if self._win_frames == 0:
            return
        self._raw_windows.append((
            self._win_frames, tuple(self._win_clipped),
            tuple(self._win_near), self._win_frames_clipped,
            self._win_peak))
        self._reset_window()

    def finish(self, start: float) -> ClippingResult:
        self._close()
        if self.frames == 0:
            raise ClippingError("no audio samples were decoded")
        channel_results = tuple(
            scope.finish(index + 1, start, self.sample_rate)
            for index, scope in enumerate(self._scopes))
        windows = []
        first = 0
        for index, (frames, clipped, near, frames_clipped,
                    peak) in enumerate(self._raw_windows):
            windows.append(ClippingWindow(
                index=index,
                start=start + first / self.sample_rate,
                end=start + (first + frames) / self.sample_rate,
                duration=frames / self.sample_rate, frames=frames,
                channel_clipped=clipped, channel_near_clipped=near,
                clipped=sum(clipped), near_clipped=sum(near),
                frames_with_clipping=frames_clipped, peak=peak))
            first += frames
        return ClippingResult(
            output=None, report_format=None,
            duration=self.frames / self.sample_rate, start=start,
            sample_rate=self.sample_rate, channels=self.channels,
            frames=self.frames, window=self.window,
            window_frames=self.window_frames,
            clip_threshold=self.clip_threshold,
            near_threshold=self.near_threshold,
            overall=self._pooled.finish(
                None, start, self.sample_rate,
                pooled=list(channel_results)),
            channel_results=channel_results,
            windows=tuple(windows))


def clipping_pcm(data: bytes, channels: int, sample_rate: int,
                 start: float = 0.0,
                 window: float = DEFAULT_WINDOW,
                 clip_threshold: float = DEFAULT_CLIP_THRESHOLD,
                 near_threshold: float = DEFAULT_NEAR_THRESHOLD,
                 ) -> ClippingResult:
    """Scan interleaved f32le samples directly (pure, no ffmpeg).

    ``data`` is raw little-endian float samples as the decode
    command writes them; trailing partial samples are
    ignored.  ``start`` is the trim window's offset in scene
    seconds, carried into the result, its windows, and every
    reported time.  The result's ``output``/``audio`` are
    None -- this is the scan core :func:`measure_clipping`
    streams into.  Empty input (no complete frame) is an
    error, never a fake zero reading.
    """
    channels = _check_channels(channels)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) \
            or not 1000 <= sample_rate <= 192000:
        raise ClippingError(
            f"sample-rate must be 1000..192000, got {sample_rate!r}")
    window = _check_window(window)
    clip, near = _check_thresholds(clip_threshold, near_threshold)
    start = _check_number("start", start)
    if start < 0:
        raise ClippingError(f"start must be 0 or more, got {start:g}")
    samples = array("f")
    usable = len(data) - (len(data) % (4 * channels))
    samples.frombytes(data[:usable])
    if os.sys.byteorder == "big":  # pragma: no cover - f32le input
        samples.byteswap()
    if len(samples) // channels / sample_rate / window > MAX_WINDOWS:
        raise ClippingError(
            f"a {window:g}s window over "
            f"{len(samples) // channels / sample_rate:g}s would "
            f"produce more than {MAX_WINDOWS} windows; "
            f"widen --window")
    scanner = _Scanner(channels, sample_rate, window, clip, near)
    scanner.feed(samples)
    return scanner.finish(start)


def _db_text(value: float | None) -> str:
    return "-inf" if value is None else f"{value:.2f}"


def _scope_line(label: str, scope: ChannelClipping) -> str:
    line = (
        f"{label}: peak {_db_text(scope.peak_dbfs)} dBFS "
        f"(headroom {_db_text(scope.headroom_db)} dB), "
        f"clipped {scope.clipped} ({scope.clipped_percent:.4f}%), "
        f"near {scope.near_clipped} "
        f"({scope.near_clipped_percent:.4f}%), "
        f"runs {scope.runs}, longest {scope.longest_run} "
        f"sample(s) ({scope.longest_run_ms:.3f} ms)")
    if scope.first_clipped_time is not None:
        line += (f", first clip {scope.first_clipped_time:.3f}s, "
                 f"last clip {scope.last_clipped_time:.3f}s")
    return line


def format_clipping_report(result: ClippingResult) -> str:
    """The human-readable report (the .txt report file's content)."""
    lines = [
        "reelcrew clipping report",
        f"window: {result.start:g}s + {result.duration:.3f}s, "
        f"{result.channels} channel(s), {result.sample_rate} Hz, "
        f"{result.frames} frames, {result.window_count} "
        f"window(s) of {result.window:g}s",
        f"thresholds: clipped |sample| >= {result.clip_threshold:g}, "
        f"near {result.near_threshold:g} <= |sample| < "
        f"{result.clip_threshold:g}",
        f"audio: {result.audio.path if result.audio else 'silence'}",
        _scope_line("pooled", result.overall),
    ]
    for scope in result.channel_results:
        lines.append(_scope_line(f"channel {scope.channel}", scope))
    lines.append(
        f"verdict: {result.verdict} (worst channel "
        f"{result.worst_channel}; {result.clipped_windows} "
        f"window(s) clipped, {result.near_windows} near only, "
        f"worst window {result.worst_window})")
    if result.silent:
        lines.append("the whole window is digital silence")
    return "\n".join(lines) + "\n"


def format_clipping_csv(result: ClippingResult) -> str:
    """The per-window data as CSV (the .csv report's content).

    One row per window; an undefined peak dBFS (a silent
    window) is an empty field.  Per-channel count columns
    follow the channel count.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    header = ["index", "start", "end", "duration", "frames"]
    for channel in range(1, result.channels + 1):
        header += [f"clipped_ch{channel}", f"near_ch{channel}"]
    header += ["clipped", "near_clipped", "at_or_near",
               "frames_with_clipping", "peak", "peak_dbfs",
               "verdict"]
    writer.writerow(header)
    for window in result.windows:
        row = [window.index, f"{window.start:.6f}",
               f"{window.end:.6f}", f"{window.duration:.6f}",
               window.frames]
        for channel in range(result.channels):
            row += [window.channel_clipped[channel],
                    window.channel_near_clipped[channel]]
        row += [window.clipped, window.near_clipped,
                window.at_or_near, window.frames_with_clipping,
                f"{window.peak:.6f}",
                "" if window.peak_dbfs is None
                else f"{window.peak_dbfs:.6f}",
                window.verdict]
        writer.writerow(row)
    return buffer.getvalue()


def measure_clipping(scene: Scene, output: str | Path | None = None,
                     start: float = 0.0, duration: float | None = None,
                     audio: AudioTrack | None = None,
                     channels: int = 2,
                     sample_rate: int = DEFAULT_SAMPLE_RATE,
                     window: float = DEFAULT_WINDOW,
                     clip_threshold: float = DEFAULT_CLIP_THRESHOLD,
                     near_threshold: float = DEFAULT_NEAR_THRESHOLD,
                     ) -> ClippingResult:
    """Measure clipping in ``scene``'s fitted soundtrack.

    Options are validated (see :func:`clipping_plan`) and
    ffmpeg is located before any output is touched.  With
    ``output`` the report is also written there -- ``.json``
    for the full machine-readable data, ``.csv`` for one row
    per window, ``.txt`` for the human summary -- via a
    temporary file moved into place only when decoding,
    scanning and writing succeed, so failures leave no
    partial report and keep any previous file intact.  With
    no ``audio`` the exact-length silence placeholder is
    measured (honest zeros); a missing audio file raises
    ``AudioError`` and an undecodable one
    :class:`ClippingError`.
    """
    out = Path(output) if output is not None else None
    report_format = (infer_clipping_format(out)
                     if out is not None else None)
    plan = clipping_plan(scene, start=start, duration=duration,
                         audio=audio, channels=channels,
                         sample_rate=sample_rate, window=window,
                         clip_threshold=clip_threshold,
                         near_threshold=near_threshold)
    if out is not None and out.is_dir():
        raise ClippingError(f"output path is a directory: {out}")
    if (out is not None and plan.audio is not None
            and Path(plan.audio.path).resolve() == out.resolve()):
        raise ClippingError(
            "output would overwrite the source audio file; "
            "choose a different -o path")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ClippingError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "decode audio for clipping measurement")
    scanner = _Scanner(plan.channels, plan.sample_rate, plan.window,
                       plan.clip_threshold, plan.near_threshold)
    proc = subprocess.Popen(build_clipping_command(ffmpeg, plan),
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
        raise ClippingError(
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
        content = format_clipping_csv(result)
    else:
        content = format_clipping_report(result)
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        raise ClippingError(
            f"cannot write output in {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    result.size_bytes = out.stat().st_size
    return result
