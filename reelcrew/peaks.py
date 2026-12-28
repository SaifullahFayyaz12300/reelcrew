"""Per-window peak/RMS levels for one scene (stdlib + ffmpeg).

The waveform command draws a scene's fitted soundtrack as a
picture and the loudness command sums it up in a few numbers;
this command exports the numbers behind the picture: the
exact track that sits under the film -- trimmed, padded with
silence (or looped), volume-adjusted and faded to the scene
(or to a ``start``/``duration`` trim window) -- cut into
fixed windows (default 0.1 s), each with its peak and RMS
level, overall and per channel, in linear terms and dBFS.
That is the data an editor, a caption-timing script, a
ducking pass or a spreadsheet needs to find the loud hit, the
quiet passage, or the moment a fade actually lands, without
scraping a PNG.

Windows tile the trim window from its start, in scene
seconds (the trim window's ``start`` offset included); the
last window is shorter when the window length does not
divide the track.  A window's peak is the largest sample
magnitude in it (per channel, and overall across channels);
its RMS is the root mean square over every sample in it
(per channel over that channel's samples, overall over all
channels pooled), so a stereo window with one silent channel
reports that channel honestly at zero while the overall RMS
reflects both.  dBFS values are ``20 * log10(linear)`` and
are ``None`` (JSON ``null``, an empty CSV field) for digital
silence rather than a made-up floor.  The result also
carries the whole window's peak and RMS, the loudest
window's index, and whether the track is silent throughout.
With no audio track the fitted track is the exact-length
silence placeholder the soundtrack export would write, so
every window reports honest zeros instead of an error.

Decoding is the only ffmpeg step, shared with the loudness
command so the fitting can never drift: the fitted track is
decoded to raw float samples and scanned in a streaming pass
here, keeping only the open window's running totals and the
finished windows, so even an hour-long window never buffers
the whole track.  Everything is validated before any output
is touched, and an optional report file (``.json``, ``.csv``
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

__all__ = ["PeaksError", "PeaksPlan", "WindowLevel", "PeaksResult",
           "peaks_plan", "build_peaks_command", "peaks_pcm",
           "measure_peaks", "format_peaks_report",
           "format_peaks_csv", "infer_peaks_format",
           "SAMPLE_RATES", "REPORT_FORMATS", "DEFAULT_WINDOW",
           "DEFAULT_SAMPLE_RATE", "MAX_WINDOWS"]

DEFAULT_SAMPLE_RATE = 48000
DEFAULT_WINDOW = 0.1
REPORT_FORMATS = ("json", "csv", "txt")
# Guard against accidental enormous exports (a microsecond
# window over an hour); widen the window instead.
MAX_WINDOWS = 1000000


class PeaksError(ValueError):
    """Raised when peaks options are invalid or decoding fails."""


def _dbfs(linear: float) -> float | None:
    """dBFS of a linear level; None for digital silence."""
    return 20.0 * math.log10(linear) if linear > 0 else None


@dataclass(frozen=True)
class WindowLevel:
    """One window's levels, in scene seconds."""

    index: int
    start: float
    end: float
    duration: float
    frames: int                   # samples per channel in it
    peak: float                   # largest |sample|, all channels
    rms: float                    # RMS over all samples pooled
    channel_peaks: tuple[float, ...]
    channel_rms: tuple[float, ...]

    @property
    def peak_dbfs(self) -> float | None:
        return _dbfs(self.peak)

    @property
    def rms_dbfs(self) -> float | None:
        return _dbfs(self.rms)

    def to_dict(self) -> dict:
        return {"index": self.index, "start": self.start,
                "end": self.end, "duration": self.duration,
                "frames": self.frames, "peak": self.peak,
                "peak_dbfs": self.peak_dbfs, "rms": self.rms,
                "rms_dbfs": self.rms_dbfs,
                "channel_peaks": list(self.channel_peaks),
                "channel_rms": list(self.channel_rms)}


@dataclass
class PeaksPlan:
    """A validated peaks scan: every number it uses."""

    start: float                  # trim window start, seconds
    duration: float               # trim window length, seconds
    channels: int                 # 1 (mono) or 2 (stereo)
    sample_rate: int
    window: float = DEFAULT_WINDOW
    audio: AudioTrack | None = None

    @property
    def samples(self) -> int:
        """Samples per channel the decode should produce."""
        return max(1, round(self.duration * self.sample_rate))

    @property
    def window_frames(self) -> int:
        """Samples per channel in a full window."""
        return max(1, round(self.window * self.sample_rate))

    @property
    def window_count(self) -> int:
        """Windows the scan will produce (last may be short)."""
        return -(-self.samples // self.window_frames)


@dataclass
class PeaksResult:
    output: Path | None           # report file, if one was written
    report_format: str | None     # "json" / "csv" / "txt" / None
    duration: float               # scanned seconds (frames / rate)
    start: float                  # trim window start, scene seconds
    sample_rate: int
    channels: int
    frames: int                   # samples per channel scanned
    window: float                 # requested window, seconds
    window_frames: int            # samples per full window
    windows: tuple[WindowLevel, ...]
    peak: float                   # largest |sample| overall
    rms: float                    # RMS over every sample pooled
    loudest_window: int           # index of the highest-peak window
    silent: bool                  # every sample exactly zero
    size_bytes: int | None = None  # report file size, if written
    audio: AudioTrack | None = None

    @property
    def window_count(self) -> int:
        return len(self.windows)

    @property
    def peak_dbfs(self) -> float | None:
        return _dbfs(self.peak)

    @property
    def rms_dbfs(self) -> float | None:
        return _dbfs(self.rms)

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
            "windows": [w.to_dict() for w in self.windows],
            "peak": self.peak,
            "peak_dbfs": self.peak_dbfs,
            "rms": self.rms,
            "rms_dbfs": self.rms_dbfs,
            "loudest_window": self.loudest_window,
            "silent": self.silent,
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PeaksError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise PeaksError(f"{name} must be a finite number, got {value}")
    return value


def _check_window(value) -> float:
    value = _check_number("window", value)
    if value <= 0:
        raise PeaksError(f"window must be more than 0, got {value:g}")
    return value


def _check_channels(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or value not in (1, 2):
        raise PeaksError(
            f"channels must be 1 (mono) or 2 (stereo), got {value!r}")
    return value


def infer_peaks_format(output: str | Path) -> str:
    """Report format implied by an output path (.json/.csv/.txt)."""
    suffix = Path(output).suffix.lower().lstrip(".")
    if suffix not in REPORT_FORMATS:
        raise PeaksError(
            f"peaks report output must end in .json, .csv or .txt, "
            f"got {Path(output).name!r}")
    return suffix


def peaks_plan(scene: Scene, start: float = 0.0,
               duration: float | None = None,
               audio: AudioTrack | None = None,
               channels: int = 2,
               sample_rate: int = DEFAULT_SAMPLE_RATE,
               window: float = DEFAULT_WINDOW) -> PeaksPlan:
    """Validate peaks options against ``scene``; pure, writes nothing.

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
        raise PeaksError(str(exc)) from exc
    plan = PeaksPlan(start=fitted.start, duration=fitted.duration,
                     channels=fitted.channels,
                     sample_rate=fitted.sample_rate, window=window,
                     audio=fitted.audio)
    if plan.duration / window > MAX_WINDOWS:
        raise PeaksError(
            f"a {window:g}s window over {plan.duration:g}s would "
            f"produce more than {MAX_WINDOWS} windows; "
            f"widen --window")
    return plan


def build_peaks_command(ffmpeg: str, plan: PeaksPlan) -> list[str]:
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


class _Scanner:
    """Streaming per-window level scan over interleaved floats.

    Fed chunk by chunk (a whole buffer is one chunk); keeps
    only the open window's running totals and finished windows.
    """

    def __init__(self, channels: int, sample_rate: int,
                 window_frames: int):
        self.channels = channels
        self.sample_rate = sample_rate
        self.window_frames = window_frames
        self.frames = 0
        self.windows: list[WindowLevel] = []
        self.peak = 0.0
        self._sumsq = 0.0
        self._reset_window()

    def _reset_window(self) -> None:
        self._win_frames = 0
        self._win_peaks = [0.0] * self.channels
        self._win_sumsq = [0.0] * self.channels

    def feed(self, samples) -> None:
        channels = self.channels
        for base in range(0, len(samples) - channels + 1, channels):
            for channel in range(channels):
                value = samples[base + channel]
                magnitude = abs(value)
                if magnitude > self._win_peaks[channel]:
                    self._win_peaks[channel] = magnitude
                self._win_sumsq[channel] += value * value
            self._win_frames += 1
            self.frames += 1
            if self._win_frames == self.window_frames:
                self._close()

    def _close(self) -> None:
        frames = self._win_frames
        if frames == 0:
            return
        rate = self.sample_rate
        first = self.frames - frames
        channel_rms = tuple(
            math.sqrt(sumsq / frames) for sumsq in self._win_sumsq)
        peak = max(self._win_peaks)
        rms = math.sqrt(sum(self._win_sumsq)
                        / (frames * self.channels))
        if peak > self.peak:
            self.peak = peak
        self._sumsq += sum(self._win_sumsq)
        self.windows.append(WindowLevel(
            index=len(self.windows), start=first / rate,
            end=self.frames / rate, duration=frames / rate,
            frames=frames, peak=peak, rms=rms,
            channel_peaks=tuple(self._win_peaks),
            channel_rms=channel_rms))
        self._reset_window()

    def finish(self, start: float, window: float) -> PeaksResult:
        self._close()
        if self.frames == 0:
            raise PeaksError("no audio samples were decoded")
        windows = tuple(
            WindowLevel(index=w.index, start=start + w.start,
                        end=start + w.end, duration=w.duration,
                        frames=w.frames, peak=w.peak, rms=w.rms,
                        channel_peaks=w.channel_peaks,
                        channel_rms=w.channel_rms)
            for w in self.windows)
        loudest = max(windows, key=lambda w: w.peak).index
        return PeaksResult(
            output=None, report_format=None,
            duration=self.frames / self.sample_rate, start=start,
            sample_rate=self.sample_rate, channels=self.channels,
            frames=self.frames, window=window,
            window_frames=self.window_frames, windows=windows,
            peak=self.peak,
            rms=math.sqrt(self._sumsq
                          / (self.frames * self.channels)),
            loudest_window=loudest, silent=self.peak == 0.0)


def peaks_pcm(data: bytes, channels: int, sample_rate: int,
              window: float = DEFAULT_WINDOW,
              start: float = 0.0) -> PeaksResult:
    """Scan interleaved f32le samples directly (pure, no ffmpeg).

    ``data`` is raw little-endian float samples as the decode
    command writes them; trailing partial samples are ignored.
    ``start`` offsets the reported windows into scene seconds.
    The result's ``output``/``audio`` are None -- this is the
    scan core :func:`measure_peaks` streams into.
    """
    channels = _check_channels(channels)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) \
            or not 1000 <= sample_rate <= 192000:
        raise PeaksError(
            f"sample-rate must be 1000..192000, got {sample_rate!r}")
    window = _check_window(window)
    start = _check_number("start", start)
    if start < 0:
        raise PeaksError(f"start must be 0 or more, got {start:g}")
    samples = array("f")
    usable = len(data) - (len(data) % (4 * channels))
    samples.frombytes(data[:usable])
    if os.sys.byteorder == "big":  # pragma: no cover - f32le input
        samples.byteswap()
    window_frames = max(1, round(window * sample_rate))
    frames = len(samples) // channels
    if frames / sample_rate / window > MAX_WINDOWS:
        raise PeaksError(
            f"a {window:g}s window over {frames / sample_rate:g}s "
            f"would produce more than {MAX_WINDOWS} windows; "
            f"widen --window")
    scanner = _Scanner(channels, sample_rate, window_frames)
    scanner.feed(samples)
    return scanner.finish(start, window)


def _db_text(value: float | None) -> str:
    return "-inf" if value is None else f"{value:.2f}"


def format_peaks_report(result: PeaksResult) -> str:
    """The human-readable report (the .txt report file's content).

    A summary, not every window: the per-window data itself is
    the JSON/CSV export.
    """
    loudest = result.windows[result.loudest_window]
    lines = [
        "reelcrew peaks report",
        f"window: {result.start:g}s + {result.duration:.3f}s, "
        f"{result.channels} channel(s), {result.sample_rate} Hz, "
        f"{result.frames} frames",
        f"audio: {result.audio.path if result.audio else 'silence'}",
        f"windows: {result.window_count} of {result.window:g}s "
        f"({result.window_frames} frames each, last may be short)",
        f"peak: {result.peak:.6f} "
        f"({_db_text(result.peak_dbfs)} dBFS), rms: "
        f"{result.rms:.6f} ({_db_text(result.rms_dbfs)} dBFS)",
        f"loudest window: {loudest.index} "
        f"({loudest.start:.3f}s to {loudest.end:.3f}s, peak "
        f"{loudest.peak:.6f}, {_db_text(loudest.peak_dbfs)} dBFS)",
    ]
    if result.silent:
        lines.append("the whole window is digital silence")
    return "\n".join(lines) + "\n"


def format_peaks_csv(result: PeaksResult) -> str:
    """The per-window data as CSV (the .csv report's content).

    One row per window; dBFS fields are empty for digital
    silence.  Per-channel columns follow the channel count.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    header = ["index", "start", "end", "duration", "frames",
              "peak", "peak_dbfs", "rms", "rms_dbfs"]
    for channel in range(1, result.channels + 1):
        header += [f"peak_ch{channel}", f"rms_ch{channel}"]
    writer.writerow(header)
    for w in result.windows:
        row = [w.index, f"{w.start:.6f}", f"{w.end:.6f}",
               f"{w.duration:.6f}", w.frames, f"{w.peak:.6f}",
               "" if w.peak_dbfs is None else f"{w.peak_dbfs:.3f}",
               f"{w.rms:.6f}",
               "" if w.rms_dbfs is None else f"{w.rms_dbfs:.3f}"]
        for peak, rms in zip(w.channel_peaks, w.channel_rms):
            row += [f"{peak:.6f}", f"{rms:.6f}"]
        writer.writerow(row)
    return buffer.getvalue()


def measure_peaks(scene: Scene, output: str | Path | None = None,
                  start: float = 0.0, duration: float | None = None,
                  audio: AudioTrack | None = None,
                  channels: int = 2,
                  sample_rate: int = DEFAULT_SAMPLE_RATE,
                  window: float = DEFAULT_WINDOW) -> PeaksResult:
    """Measure per-window levels in ``scene``'s fitted soundtrack.

    Options are validated (see :func:`peaks_plan`) and ffmpeg
    is located before any output is touched.  With ``output``
    the report is also written there -- ``.json`` for the full
    machine-readable data, ``.csv`` for one row per window,
    ``.txt`` for the human summary -- via a temporary file
    moved into place only when decoding, scanning and writing
    succeed, so failures leave no partial report and keep any
    previous file intact.
    """
    out = Path(output) if output is not None else None
    report_format = infer_peaks_format(out) if out is not None else None
    plan = peaks_plan(scene, start=start, duration=duration,
                      audio=audio, channels=channels,
                      sample_rate=sample_rate, window=window)
    if out is not None and out.is_dir():
        raise PeaksError(f"output path is a directory: {out}")
    if (out is not None and plan.audio is not None
            and Path(plan.audio.path).resolve() == out.resolve()):
        raise PeaksError(
            "output would overwrite the source audio file; "
            "choose a different -o path")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise PeaksError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "decode audio for peaks measurement")
    scanner = _Scanner(plan.channels, plan.sample_rate,
                       plan.window_frames)
    proc = subprocess.Popen(build_peaks_command(ffmpeg, plan),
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
        raise PeaksError(
            f"ffmpeg failed: {message.strip() or 'unknown error'}")
    result = scanner.finish(plan.start, plan.window)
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
        content = format_peaks_csv(result)
    else:
        content = format_peaks_report(result)
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        raise PeaksError(
            f"cannot write output in {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    result.size_bytes = out.stat().st_size
    return result
