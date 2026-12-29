"""Zero-crossing measurement for one scene (stdlib + ffmpeg).

The spectrum command says where a fitted soundtrack's
energy lives in frequency; this command says how often the
waveform itself crosses zero -- the classic zero-crossing
rate.  It is a cheap, honest companion reading: a pure tone
crosses twice per cycle, so the crossing rate implies a
frequency (half the crossings per second) without any FFT;
noise and hiss cross far more often than the voice or music
under them, a DC-offset or one-sided signal may never cross
at all, and a long stretch with no crossing is a held note,
a rumble, or a gap the other reports do not name.  The
exact track that sits under the film -- trimmed, padded
with silence (or looped), volume-adjusted and faded to the
scene (or to a ``start``/``duration`` trim window) -- is
measured per channel and pooled across channels.

A crossing is a change of sign between nonzero samples.
Exact-zero samples are neither positive nor negative, so
they never create a crossing on their own: a signal that
touches zero and returns to the same sign has not crossed,
while one that passes through a run of zeros to the other
sign has crossed exactly once.  Each crossing's position is
linearly interpolated between the bracketing nonzero
samples, so intervals are measured to a fraction of a
sample rather than rounded to whole samples.  Crossings
are split by direction: rising (negative to positive) and
falling (positive to negative), which for any real signal
differ by at most one per channel.

Per channel and pooled it reports the crossing count (and
the rising/falling split), crossings per second, the
implied frequency (half the crossing rate -- exact for a
pure tone, a roughness/noisiness reading for anything
else, never a pitch claim) with its rate band (the
spectrum command's band edges, so the two readings can be
compared), the mean, shortest and longest interval between
consecutive crossings, the first and last crossing times
(window-relative seconds), the longest gap without a
crossing -- leading and trailing stretches included, so a
scope with no crossings at all honestly reports the whole
window as its longest gap -- plus the RMS and sample peak
that tell digital silence apart from a loud one-sided
signal.  The pooled scope sums the channels' crossings and
divides by the channel-seconds scanned, so its rate is the
per-channel average rate (identical stereo channels pool to
the same rate each one reads, never double); pooled
intervals combine the channels' own intervals (a crossing
in one channel never pairs with one in the other), and the
pooled longest gap is the longest single-channel gap.  The
plain verdict names the pooled rate band (for example
``low-mid-rate``); digital silence verdicts as ``silence``
and a non-silent scope that never crosses as
``no crossings``, with the implied frequency and interval
numbers ``None`` (JSON ``null``, an empty CSV field) rather
than made-up numbers.

Decoding is the only ffmpeg step, shared with the loudness
command so the fitting can never drift: the fitted track is
decoded to raw float samples and scanned in a streaming
pass here, keeping only running totals per channel.
Everything is validated before any output is touched, and
an optional report file (``.json``, ``.csv`` or ``.txt``)
lands via a temporary file moved into place only on
success, so a failed scan never leaves a partial report
behind and never clobbers a previous one (or the source
audio file).  With no audio track the fitted track is the
exact-length silence placeholder the soundtrack export
would write, so every number reports honest zeros instead
of an error; a missing ``--audio`` file is an error
(``AudioError`` for a missing file, ``ZerocrossError`` for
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

__all__ = ["ZerocrossError", "ZerocrossPlan", "ChannelZerocross",
           "ZerocrossResult", "zerocross_plan",
           "build_zerocross_command", "zerocross_pcm",
           "measure_zerocross", "format_zerocross_report",
           "format_zerocross_csv", "infer_zerocross_format",
           "zerocross_verdict", "rate_band",
           "SAMPLE_RATES", "REPORT_FORMATS",
           "DEFAULT_SAMPLE_RATE", "RATE_BANDS"]

DEFAULT_SAMPLE_RATE = 48000
REPORT_FORMATS = ("json", "csv", "txt")
# (name, low Hz, high Hz or None for no top); the spectrum
# command's band edges, so an implied frequency and a
# spectral dominant frequency land in comparable bands.
RATE_BANDS = (("sub", 0.0, 60.0),
              ("bass", 60.0, 250.0),
              ("low-mid", 250.0, 1000.0),
              ("mid", 1000.0, 4000.0),
              ("high", 4000.0, 10000.0),
              ("air", 10000.0, None))


class ZerocrossError(ValueError):
    """Raised when zerocross options are invalid or decoding fails."""


def rate_band(frequency: float) -> str:
    """The rate band an implied frequency in Hz falls in.

    Band edges go up a band, as in the spectrum command.
    """
    for name, _low, high in RATE_BANDS:
        if high is None or frequency < high:
            return name
    return RATE_BANDS[-1][0]  # pragma: no cover - air has no top


def zerocross_verdict(crossings: int, peak: float,
                      implied_frequency_hz: float | None) -> str:
    """The plain-words reading of one scope's crossings."""
    if peak == 0.0:
        return "silence"
    if crossings == 0 or implied_frequency_hz is None:
        return "no crossings"
    return f"{rate_band(implied_frequency_hz)}-rate"


@dataclass(frozen=True)
class ChannelZerocross:
    """Zero-crossing numbers for one channel (or pooled).

    ``channel`` is 1-based, or None for the pooled scope.
    ``samples`` is the samples measured in this scope (the
    pooled scope counts every channel's), and
    ``crossings_per_second`` divides by the channel-seconds
    scanned, so the pooled rate is the per-channel average.
    ``implied_frequency_hz`` is half the crossing rate;
    ``mean_interval_seconds`` / ``min_interval_seconds`` /
    ``max_interval_seconds`` cover gaps between consecutive
    crossings within a channel, while
    ``longest_gap_seconds`` also counts the leading and
    trailing stretches, so it is the whole window when
    nothing crosses.  Times are window-relative seconds.
    Undefined numbers (no crossings, or fewer than two for
    intervals) are None, never made up.
    """

    channel: int | None
    samples: int                  # samples measured in this scope
    crossings: int
    rising: int                   # negative -> positive
    falling: int                  # positive -> negative
    crossings_per_second: float
    implied_frequency_hz: float | None
    mean_interval_seconds: float | None
    min_interval_seconds: float | None
    max_interval_seconds: float | None
    longest_gap_seconds: float
    longest_gap_start: float      # window-relative seconds
    longest_gap_end: float
    first_crossing: float | None  # window-relative seconds
    last_crossing: float | None
    rms: float
    peak: float                   # largest |sample|

    @property
    def implied_band(self) -> str | None:
        if self.implied_frequency_hz is None:
            return None
        return rate_band(self.implied_frequency_hz)

    @property
    def silent(self) -> bool:
        return self.peak == 0.0

    @property
    def verdict(self) -> str:
        return zerocross_verdict(self.crossings, self.peak,
                                 self.implied_frequency_hz)

    def to_dict(self) -> dict:
        return {
            "channel": self.channel,
            "samples": self.samples,
            "crossings": self.crossings,
            "rising": self.rising,
            "falling": self.falling,
            "crossings_per_second": self.crossings_per_second,
            "implied_frequency_hz": self.implied_frequency_hz,
            "implied_band": self.implied_band,
            "mean_interval_seconds": self.mean_interval_seconds,
            "min_interval_seconds": self.min_interval_seconds,
            "max_interval_seconds": self.max_interval_seconds,
            "longest_gap_seconds": self.longest_gap_seconds,
            "longest_gap_start": self.longest_gap_start,
            "longest_gap_end": self.longest_gap_end,
            "first_crossing": self.first_crossing,
            "last_crossing": self.last_crossing,
            "rms": self.rms,
            "peak": self.peak,
            "silent": self.silent,
            "verdict": self.verdict,
        }


@dataclass
class ZerocrossPlan:
    """A validated zerocross scan: every number it uses."""

    start: float                  # trim window start, seconds
    duration: float               # trim window length, seconds
    channels: int                 # 1 (mono) or 2 (stereo)
    sample_rate: int
    audio: AudioTrack | None = None

    @property
    def samples(self) -> int:
        """Samples per channel the decode should produce."""
        return max(1, round(self.duration * self.sample_rate))


@dataclass
class ZerocrossResult:
    output: Path | None           # report file, if one was written
    report_format: str | None     # "json" / "csv" / "txt" / None
    duration: float               # scanned seconds (frames / rate)
    start: float                  # trim window start, scene seconds
    sample_rate: int
    channels: int
    frames: int                   # samples per channel scanned
    overall: ChannelZerocross     # every channel pooled
    channel_results: tuple[ChannelZerocross, ...]
    size_bytes: int | None = None  # report file size, if written
    audio: AudioTrack | None = None

    @property
    def silent(self) -> bool:
        return self.overall.silent

    @property
    def verdict(self) -> str:
        return self.overall.verdict

    @property
    def crossings(self) -> int:
        return self.overall.crossings

    @property
    def crossings_per_second(self) -> float:
        return self.overall.crossings_per_second

    @property
    def implied_frequency_hz(self) -> float | None:
        return self.overall.implied_frequency_hz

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
            "overall": self.overall.to_dict(),
            "channel_results": [c.to_dict()
                                for c in self.channel_results],
            "silent": self.silent,
            "verdict": self.verdict,
            "crossings": self.crossings,
            "crossings_per_second": self.crossings_per_second,
            "implied_frequency_hz": self.implied_frequency_hz,
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ZerocrossError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise ZerocrossError(
            f"{name} must be a finite number, got {value}")
    return value


def _check_channels(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or value not in (1, 2):
        raise ZerocrossError(
            f"channels must be 1 (mono) or 2 (stereo), got {value!r}")
    return value


def infer_zerocross_format(output: str | Path) -> str:
    """Report format implied by an output path (.json/.csv/.txt)."""
    suffix = Path(output).suffix.lower().lstrip(".")
    if suffix not in REPORT_FORMATS:
        raise ZerocrossError(
            f"zerocross report output must end in .json, .csv or "
            f".txt, got {Path(output).name!r}")
    return suffix


def zerocross_plan(scene: Scene, start: float = 0.0,
                   duration: float | None = None,
                   audio: AudioTrack | None = None,
                   channels: int = 2,
                   sample_rate: int = DEFAULT_SAMPLE_RATE,
                   ) -> ZerocrossPlan:
    """Validate zerocross options against ``scene``; pure.

    ``duration`` defaults to the rest of the scene from
    ``start``.  ``audio``, when given, is validated against
    the scanned window's length (fades must fit it, as in
    the film exports); without it the scan is of the silence
    placeholder of exactly the window's length.
    """
    try:
        fitted = loudness_plan(
            scene, start=start, duration=duration, audio=audio,
            channels=channels, sample_rate=sample_rate)
    except LoudnessError as exc:
        # Same validation, this command's error type.
        raise ZerocrossError(str(exc)) from exc
    return ZerocrossPlan(start=fitted.start, duration=fitted.duration,
                         channels=fitted.channels,
                         sample_rate=fitted.sample_rate,
                         audio=fitted.audio)


def build_zerocross_command(ffmpeg: str,
                            plan: ZerocrossPlan) -> list[str]:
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


@dataclass
class _ChannelStats:
    """Running totals for one channel; pooled scopes sum these."""

    crossings: int = 0
    rising: int = 0
    falling: int = 0
    interval_count: int = 0
    interval_sum: float = 0.0     # seconds between crossings
    interval_min: float | None = None
    interval_max: float | None = None
    first: float | None = None    # crossing times, seconds
    last: float | None = None
    longest_gap: float = 0.0      # incl. leading/trailing
    gap_start: float = 0.0
    gap_end: float = 0.0
    sum_squares: float = 0.0
    peak: float = 0.0


class _Scanner:
    """Streaming zero-crossing scan over interleaved floats.

    Fed chunk by chunk (a whole buffer is one chunk); keeps
    only the last nonzero sample per channel and running
    totals, so long windows never buffer the track.
    """

    def __init__(self, channels: int, sample_rate: int):
        self.channels = channels
        self.sample_rate = sample_rate
        self.frames = 0
        self._stats = [_ChannelStats() for _ in range(channels)]
        # (frame index, value) of each channel's last nonzero
        # sample; zeros in between are skipped over, so a
        # sign change across a zero run counts once.
        self._last_nonzero: list[tuple[int, float] | None] = \
            [None] * channels

    def feed(self, samples) -> None:
        channels = self.channels
        for base in range(0, len(samples) - channels + 1, channels):
            for channel in range(channels):
                value = samples[base + channel]
                stats = self._stats[channel]
                stats.sum_squares += value * value
                if abs(value) > stats.peak:
                    stats.peak = abs(value)
                if value == 0.0:
                    continue
                previous = self._last_nonzero[channel]
                if previous is not None \
                        and (previous[1] < 0) != (value < 0):
                    self._crossing(channel, previous, value)
                self._last_nonzero[channel] = (self.frames, value)
            self.frames += 1

    def _crossing(self, channel: int, previous: tuple[int, float],
                  value: float) -> None:
        stats = self._stats[channel]
        prev_frame, prev_value = previous
        # Linear interpolation between the bracketing nonzero
        # samples: the fraction of the way from the previous
        # sample to this one where the line hits zero.
        span = self.frames - prev_frame
        fraction = abs(prev_value) / (abs(prev_value) + abs(value))
        position = (prev_frame + span * fraction) / self.sample_rate
        stats.crossings += 1
        if value > 0:
            stats.rising += 1
        else:
            stats.falling += 1
        if stats.first is None:
            stats.first = position
            # The leading stretch, window start to here.
            self._gap(stats, 0.0, position)
        else:
            interval = position - stats.last
            stats.interval_count += 1
            stats.interval_sum += interval
            if stats.interval_min is None \
                    or interval < stats.interval_min:
                stats.interval_min = interval
            if stats.interval_max is None \
                    or interval > stats.interval_max:
                stats.interval_max = interval
            self._gap(stats, stats.last, position)
        stats.last = position

    @staticmethod
    def _gap(stats: _ChannelStats, start: float, end: float) -> None:
        if end - start > stats.longest_gap:
            stats.longest_gap = end - start
            stats.gap_start = start
            stats.gap_end = end

    def _scope(self, channel: int | None,
               stats_list: list[_ChannelStats]) -> ChannelZerocross:
        duration = self.frames / self.sample_rate
        samples = self.frames * len(stats_list)
        crossings = sum(s.crossings for s in stats_list)
        # Channel-seconds scanned: the pooled rate is the
        # per-channel average, never doubled by stereo.
        scope_seconds = duration * len(stats_list)
        rate = crossings / scope_seconds if scope_seconds else 0.0
        interval_count = sum(s.interval_count for s in stats_list)
        interval_sum = sum(s.interval_sum for s in stats_list)
        mins = [s.interval_min for s in stats_list
                if s.interval_min is not None]
        maxs = [s.interval_max for s in stats_list
                if s.interval_max is not None]
        firsts = [s.first for s in stats_list if s.first is not None]
        lasts = [s.last for s in stats_list if s.last is not None]
        # The pooled longest gap is the longest single
        # channel's gap, with that channel's start/end.
        longest = max(stats_list, key=lambda s: s.longest_gap)
        sum_squares = sum(s.sum_squares for s in stats_list)
        return ChannelZerocross(
            channel=channel, samples=samples,
            crossings=crossings,
            rising=sum(s.rising for s in stats_list),
            falling=sum(s.falling for s in stats_list),
            crossings_per_second=rate,
            implied_frequency_hz=rate / 2.0 if crossings else None,
            mean_interval_seconds=(interval_sum / interval_count
                                   if interval_count else None),
            min_interval_seconds=min(mins) if mins else None,
            max_interval_seconds=max(maxs) if maxs else None,
            longest_gap_seconds=longest.longest_gap,
            longest_gap_start=longest.gap_start,
            longest_gap_end=longest.gap_end,
            first_crossing=min(firsts) if firsts else None,
            last_crossing=max(lasts) if lasts else None,
            rms=math.sqrt(sum_squares / samples) if samples else 0.0,
            peak=max(s.peak for s in stats_list))

    def finish(self, start: float) -> ZerocrossResult:
        if self.frames == 0:
            raise ZerocrossError("no audio samples were decoded")
        duration = self.frames / self.sample_rate
        for stats in self._stats:
            # The trailing stretch (the whole window when
            # nothing ever crossed).
            self._gap(stats, stats.last if stats.last is not None
                      else 0.0, duration)
        channel_results = tuple(
            self._scope(index + 1, [self._stats[index]])
            for index in range(self.channels))
        overall = self._scope(None, self._stats)
        return ZerocrossResult(
            output=None, report_format=None, duration=duration,
            start=start, sample_rate=self.sample_rate,
            channels=self.channels, frames=self.frames,
            overall=overall, channel_results=channel_results)


def zerocross_pcm(data: bytes, channels: int, sample_rate: int,
                  start: float = 0.0) -> ZerocrossResult:
    """Scan interleaved f32le samples directly (pure, no ffmpeg).

    ``data`` is raw little-endian float samples as the decode
    command writes them; trailing partial samples are
    ignored.  ``start`` is the trim window's offset in scene
    seconds, carried into the result.  The result's
    ``output``/``audio`` are None -- this is the scan core
    :func:`measure_zerocross` streams into.  Empty input (no
    complete frame) is an error, never a fake zero reading.
    """
    channels = _check_channels(channels)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) \
            or not 1000 <= sample_rate <= 192000:
        raise ZerocrossError(
            f"sample-rate must be 1000..192000, got {sample_rate!r}")
    start = _check_number("start", start)
    if start < 0:
        raise ZerocrossError(f"start must be 0 or more, got {start:g}")
    samples = array("f")
    usable = len(data) - (len(data) % (4 * channels))
    samples.frombytes(data[:usable])
    if os.sys.byteorder == "big":  # pragma: no cover - f32le input
        samples.byteswap()
    scanner = _Scanner(channels, sample_rate)
    scanner.feed(samples)
    return scanner.finish(start)


def _seconds_text(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 1000.0:.3f} ms"


def _scope_line(label: str, scope: ChannelZerocross) -> str:
    implied = ("n/a" if scope.implied_frequency_hz is None
               else f"{scope.implied_frequency_hz:.1f} Hz "
                    f"({scope.implied_band})")
    return (f"{label}: {scope.crossings} crossings "
            f"({scope.rising} rising, {scope.falling} falling), "
            f"{scope.crossings_per_second:.1f}/s, implied "
            f"{implied}, mean interval "
            f"{_seconds_text(scope.mean_interval_seconds)}, "
            f"longest gap {scope.longest_gap_seconds:.3f}s "
            f"({scope.longest_gap_start:.3f}s-"
            f"{scope.longest_gap_end:.3f}s), rms {scope.rms:.4f}, "
            f"peak {scope.peak:.4f}")


def format_zerocross_report(result: ZerocrossResult) -> str:
    """The human-readable report (the .txt report file's content)."""
    lines = [
        "reelcrew zerocross report",
        f"window: {result.start:g}s + {result.duration:.3f}s, "
        f"{result.channels} channel(s), {result.sample_rate} Hz, "
        f"{result.frames} frames",
        f"audio: {result.audio.path if result.audio else 'silence'}",
        _scope_line("pooled", result.overall),
    ]
    for scope in result.channel_results:
        lines.append(_scope_line(f"channel {scope.channel}", scope))
    lines.append(f"verdict: {result.verdict}")
    if result.silent:
        lines.append("the whole window is digital silence")
    elif result.crossings == 0:
        lines.append("the signal never crosses zero "
                     "(one-sided or DC offset)")
    return "\n".join(lines) + "\n"


def format_zerocross_csv(result: ZerocrossResult) -> str:
    """The per-scope data as CSV (the .csv report's content).

    One row per scope (pooled first, then each channel);
    undefined values (no crossings) are empty fields.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["scope", "channel", "samples", "crossings",
                     "rising", "falling", "crossings_per_second",
                     "implied_frequency_hz", "implied_band",
                     "mean_interval_seconds",
                     "min_interval_seconds",
                     "max_interval_seconds",
                     "longest_gap_seconds", "longest_gap_start",
                     "longest_gap_end", "first_crossing",
                     "last_crossing", "rms", "peak", "verdict"])
    scopes = [("pooled", result.overall)]
    scopes += [(f"channel {scope.channel}", scope)
               for scope in result.channel_results]
    for label, scope in scopes:
        def number(value):
            return "" if value is None else f"{value:.6f}"

        writer.writerow([
            label, "" if scope.channel is None else scope.channel,
            scope.samples, scope.crossings, scope.rising,
            scope.falling, f"{scope.crossings_per_second:.6f}",
            number(scope.implied_frequency_hz),
            scope.implied_band or "",
            number(scope.mean_interval_seconds),
            number(scope.min_interval_seconds),
            number(scope.max_interval_seconds),
            f"{scope.longest_gap_seconds:.6f}",
            f"{scope.longest_gap_start:.6f}",
            f"{scope.longest_gap_end:.6f}",
            number(scope.first_crossing),
            number(scope.last_crossing),
            f"{scope.rms:.6f}", f"{scope.peak:.6f}",
            scope.verdict])
    return buffer.getvalue()


def measure_zerocross(scene: Scene, output: str | Path | None = None,
                      start: float = 0.0, duration: float | None = None,
                      audio: AudioTrack | None = None,
                      channels: int = 2,
                      sample_rate: int = DEFAULT_SAMPLE_RATE,
                      ) -> ZerocrossResult:
    """Measure zero crossings of ``scene``'s fitted soundtrack.

    Options are validated (see :func:`zerocross_plan`) and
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
    :class:`ZerocrossError`.
    """
    out = Path(output) if output is not None else None
    report_format = (infer_zerocross_format(out)
                     if out is not None else None)
    plan = zerocross_plan(scene, start=start, duration=duration,
                          audio=audio, channels=channels,
                          sample_rate=sample_rate)
    if out is not None and out.is_dir():
        raise ZerocrossError(f"output path is a directory: {out}")
    if (out is not None and plan.audio is not None
            and Path(plan.audio.path).resolve() == out.resolve()):
        raise ZerocrossError(
            "output would overwrite the source audio file; "
            "choose a different -o path")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ZerocrossError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "decode audio for zerocross measurement")
    scanner = _Scanner(plan.channels, plan.sample_rate)
    proc = subprocess.Popen(build_zerocross_command(ffmpeg, plan),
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
        raise ZerocrossError(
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
        content = format_zerocross_csv(result)
    else:
        content = format_zerocross_report(result)
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        raise ZerocrossError(
            f"cannot write output in {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    result.size_bytes = out.stat().st_size
    return result
