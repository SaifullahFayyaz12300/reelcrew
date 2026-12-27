"""Waveform export for one scene (standard library + ffmpeg).

The soundtrack export gets the fitted audio track *out* of a
scene; this export draws it: a PNG picture of that exact track
-- trimmed, padded with silence (or looped), volume-adjusted
and faded to the scene (or to a ``start``/``duration`` trim
window of it), exactly as it sits under the film -- for a
README, a review note, a loudness sanity check, or spotting
where the voice/music actually lands against the picture.

Each pixel column shows the minimum/maximum sample range that
falls in it (``style="bars"``, the editor view) or a symmetric
peak envelope (``style="envelope"``), with an optional RMS
overlay in a paler shade of the wave colour so loud-but-thin
and loud-and-full passages read differently.  The scale is
absolute by default -- full height is digital full scale, so a
quiet track *looks* quiet and a clipping one (volume above 1)
flattens at the edges -- or ``normalize=True`` stretches the
loudest sample to full height.  ``channels=1`` (the default)
draws one mono mixdown lane; ``channels=2`` draws left and
right lanes.  With no audio track the picture is the silence
placeholder the soundtrack export would write: a flat centre
line of exactly the scene's length.

Markers tie the picture back to the scene's timed text:
``markers="both"`` (the default) draws chapter markers
(full-height lines with their titles, derived exactly as the
chapters export derives them) and caption markers (shorter
lines at each subtitle cue's start, derived as the captions
export derives them); ``"chapters"``, ``"captions"`` and
``"none"`` narrow that.  A scene with no timed text simply
draws no markers -- a waveform is still a waveform.  Time
labels (window start/middle/end) sit under the wave unless
``labels=False``.

Decoding is the only ffmpeg step: the fitted track is decoded
to raw float samples at an analysis rate chosen for the
picture width (plenty of samples per column, never a huge
buffer for a long scene), peaks are computed here, and the PNG
is drawn with the shared storyboard encoder -- no new
dependencies.  Everything is validated before any output is
touched, and the PNG lands via a temporary file moved into
place only on success, so a failed export never leaves a
partial picture behind and never clobbers a previous one (or
the source audio file).
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
from array import array
from dataclasses import dataclass
from pathlib import Path

from .audio import AudioTrack, audio_filter, audio_input_args, validate_audio
from .chapters import ChapterError, build_chapters
from .font import GLYPH_H, GLYPH_W, TRACKING, glyph, text_width
from .scene import Scene, SceneError, parse_color
from .storyboard import encode_png
from .subtitles import SubtitleError, build_subtitle_cues

__all__ = ["WaveformError", "WaveformPlan", "WaveformResult",
           "WaveformMarker", "waveform_plan", "build_waveform_command",
           "peaks_from_pcm", "draw_waveform", "export_waveform",
           "STYLES", "MARKERS", "DEFAULT_WIDTH", "DEFAULT_HEIGHT"]

STYLES = ("bars", "envelope")
MARKERS = ("none", "captions", "chapters", "both")
DEFAULT_WIDTH = 1200
DEFAULT_HEIGHT = 240
MIN_WIDTH, MAX_WIDTH = 64, 8000
MIN_HEIGHT, MAX_HEIGHT = 32, 2000
DEFAULT_BACKGROUND = "#10131a"
DEFAULT_COLOR = "#4ec9f2"
DEFAULT_MARKER_COLOR = "#f2c14e"
# Guard against accidental enormous exports (one hour), as in
# the soundtrack export; trim the window instead.
MAX_DURATION = 3600.0
# Analysis decoding: aim for this many samples per pixel column
# (peaks stay honest), but never decode faster than CD-ish rates
# for a short scene or slower than 1 kHz for a long one, so the
# sample buffer stays a few megabytes at most.
_SAMPLES_PER_COLUMN = 16
_MIN_ANALYSIS_RATE = 1000
_MAX_ANALYSIS_RATE = 48000
_LABEL_BAND = GLYPH_H + 5        # reserved strip for a label row
_LANE_GAP = 8                    # pixels between stereo lanes


class WaveformError(ValueError):
    """Raised when waveform options are invalid or decoding fails."""


@dataclass(frozen=True)
class WaveformMarker:
    """One marker line: scene time, kind and (chapter) title."""

    kind: str            # "chapter" or "caption"
    time: float          # seconds into the scene
    label: str = ""      # chapter title; caption text for captions

    def to_dict(self) -> dict:
        return {"kind": self.kind, "time": self.time,
                "label": self.label}


@dataclass
class WaveformPlan:
    """A validated waveform export: every number the draw uses."""

    width: int
    height: int
    start: float                 # trim window start, seconds
    duration: float              # trim window length, seconds
    channels: int                # 1 (mono lane) or 2 (stereo lanes)
    style: str                   # one of STYLES
    background: tuple[int, int, int]
    color: tuple[int, int, int]
    marker_color: tuple[int, int, int]
    markers: str                 # one of MARKERS
    marker_list: tuple[WaveformMarker, ...]
    labels: bool = True
    rms: bool = True
    normalize: bool = False
    audio: AudioTrack | None = None

    @property
    def analysis_rate(self) -> int:
        """Decode rate: enough samples per column, bounded buffer."""
        wanted = math.ceil(self.width * _SAMPLES_PER_COLUMN
                           / self.duration)
        return max(_MIN_ANALYSIS_RATE,
                   min(_MAX_ANALYSIS_RATE, wanted))

    @property
    def samples(self) -> int:
        """Samples per channel the decode should produce."""
        return max(1, round(self.duration * self.analysis_rate))


@dataclass
class WaveformResult:
    output: Path
    width: int
    height: int
    duration: float              # seconds the picture spans
    start: float
    channels: int
    style: str
    markers: str
    marker_list: tuple[WaveformMarker, ...]
    peak: float                  # loudest sample, 1.0 = full scale
    rms_level: float             # overall RMS, 1.0 = full scale
    silent: bool
    size_bytes: int
    background: tuple[int, int, int]
    color: tuple[int, int, int]
    marker_color: tuple[int, int, int]
    labels: bool = True
    rms: bool = True
    normalize: bool = False
    audio: AudioTrack | None = None

    def to_dict(self) -> dict:
        return {
            "ok": True,
            "output": str(self.output),
            "width": self.width,
            "height": self.height,
            "duration": self.duration,
            "start": self.start,
            "channels": self.channels,
            "style": self.style,
            "markers": self.markers,
            "marker_list": [m.to_dict() for m in self.marker_list],
            "peak": self.peak,
            "rms": self.rms_level,
            "silent": self.silent,
            "labels": self.labels,
            "rms_overlay": self.rms,
            "normalize": self.normalize,
            "background": "#%02x%02x%02x" % self.background,
            "color": "#%02x%02x%02x" % self.color,
            "marker_color": "#%02x%02x%02x" % self.marker_color,
            "size_bytes": self.size_bytes,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WaveformError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise WaveformError(f"{name} must be a finite number, got {value}")
    return value


def _check_int(name: str, value, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise WaveformError(f"{name} must be a whole number, got {value!r}")
    if not lo <= value <= hi:
        raise WaveformError(f"{name} must be {lo}..{hi}, got {value}")
    return value


def _check_bool(name: str, value) -> bool:
    if not isinstance(value, bool):
        raise WaveformError(f"{name} must be true or false, got {value!r}")
    return value


def _check_color(name: str, value) -> tuple[int, int, int]:
    if not isinstance(value, str):
        raise WaveformError(
            f"{name} must be a colour like #4ec9f2, got {value!r}")
    try:
        return parse_color(value, where=name)
    except SceneError as exc:
        raise WaveformError(str(exc)) from exc


def _markers_for(scene: Scene, markers: str, start: float,
                 duration: float) -> tuple[WaveformMarker, ...]:
    """Chapter/caption markers inside the window, time-ordered.

    Derived with the chapters/captions exports' own builders so
    the picture can never disagree with those files.  A scene
    with no visible timed text yields no markers (those builders
    raise for that; here it is not an error).
    """
    found: list[WaveformMarker] = []
    end = start + duration
    if markers in ("chapters", "both"):
        try:
            chapters = build_chapters(scene)
        except ChapterError:
            chapters = ()
        found += [WaveformMarker("chapter", c.start, c.title)
                  for c in chapters if start <= c.start < end]
    if markers in ("captions", "both"):
        try:
            cues = build_subtitle_cues(scene)
        except SubtitleError:
            cues = ()
        found += [WaveformMarker("caption", cue.start, cue.text)
                  for cue in cues if start <= cue.start < end]
    # Chapters before captions at a shared instant, so the
    # full-height line and its title win the pixel column.
    found.sort(key=lambda m: (m.time, m.kind != "chapter"))
    return tuple(found)


def waveform_plan(scene: Scene, width: int = DEFAULT_WIDTH,
                  height: int = DEFAULT_HEIGHT,
                  start: float = 0.0, duration: float | None = None,
                  audio: AudioTrack | None = None,
                  channels: int = 1, style: str = "bars",
                  background: str = DEFAULT_BACKGROUND,
                  color: str = DEFAULT_COLOR,
                  marker_color: str = DEFAULT_MARKER_COLOR,
                  markers: str = "both", labels: bool = True,
                  rms: bool = True,
                  normalize: bool = False) -> WaveformPlan:
    """Validate waveform options against ``scene``; pure, writes nothing.

    ``duration`` defaults to the rest of the scene from
    ``start``.  ``audio``, when given, is validated against the
    exported window's length (fades must fit it, as in the film
    exports); without it the waveform is the silence placeholder
    of exactly the window's length.  Colours are ``#rgb`` /
    ``#rrggbb`` / basic names, as everywhere in reelcrew.
    """
    if not isinstance(scene, Scene):
        raise WaveformError(
            f"scene must be a Scene, got {type(scene).__name__}")
    if not scene.duration > 0:
        raise WaveformError(
            f"scene duration must be > 0, got {scene.duration}")

    width = _check_int("width", width, MIN_WIDTH, MAX_WIDTH)
    height = _check_int("height", height, MIN_HEIGHT, MAX_HEIGHT)
    channels = _check_int("channels", channels, 1, 2)
    if not isinstance(style, str) or style not in STYLES:
        raise WaveformError(
            f"style must be one of {', '.join(STYLES)}, got {style!r}")
    if not isinstance(markers, str) or markers not in MARKERS:
        raise WaveformError(
            f"markers must be one of {', '.join(MARKERS)}, "
            f"got {markers!r}")
    background_rgb = _check_color("--background", background)
    color_rgb = _check_color("--color", color)
    marker_rgb = _check_color("--marker-color", marker_color)
    labels = _check_bool("labels", labels)
    rms = _check_bool("rms", rms)
    normalize = _check_bool("normalize", normalize)

    start = _check_number("start", start)
    if start < 0:
        raise WaveformError(f"start must be 0 or more, got {start:g}")
    if start >= scene.duration:
        raise WaveformError(
            f"start ({start:g}s) is at or past the end of the "
            f"scene ({scene.duration:g}s)")
    if duration is None:
        duration = scene.duration - start
    else:
        duration = _check_number("duration", duration)
        if duration <= 0:
            raise WaveformError(
                f"duration must be more than 0, got {duration:g}")
        if start + duration > scene.duration + 1e-9:
            raise WaveformError(
                f"start + duration ({start:g}s + {duration:g}s) runs "
                f"past the end of the scene ({scene.duration:g}s); "
                f"at most {scene.duration - start:g}s is available")
        duration = min(duration, scene.duration - start)
    if duration > MAX_DURATION:
        raise WaveformError(
            f"this waveform would span {duration:g}s (limit "
            f"{MAX_DURATION:g}s); trim it with start/duration")

    if audio is not None:
        validate_audio(audio, duration)

    return WaveformPlan(
        width=width, height=height, start=start, duration=duration,
        channels=channels, style=style, background=background_rgb,
        color=color_rgb, marker_color=marker_rgb, markers=markers,
        marker_list=_markers_for(scene, markers, start, duration),
        labels=labels, rms=rms, normalize=normalize, audio=audio)


def _fmt(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def build_waveform_command(ffmpeg: str, plan: WaveformPlan) -> list[str]:
    """The exact ffmpeg decode command for a plan (pure).

    The fitted track (or ``anullsrc`` silence with no track) is
    decoded to raw little-endian float samples on stdout at the
    plan's analysis rate and channel count, cut to exactly the
    window's length -- the same fitting the soundtrack export
    encodes, so the picture shows the track as exported.
    Float samples keep volume-above-1 peaks visible instead of
    clipping them in the decode.
    """
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error"]
    if plan.audio is None:
        layout = "mono" if plan.channels == 1 else "stereo"
        cmd += ["-f", "lavfi", "-i",
                f"anullsrc=channel_layout={layout}"
                f":sample_rate={plan.analysis_rate}"]
    else:
        cmd += audio_input_args(plan.audio)
        cmd += ["-vn", "-af", audio_filter(plan.audio, plan.duration)]
    cmd += ["-ac", str(plan.channels), "-ar", str(plan.analysis_rate),
            "-t", _fmt(plan.duration), "-f", "f32le", "-"]
    return cmd


def peaks_from_pcm(data: bytes, channels: int,
                   columns: int) -> tuple[tuple[tuple[float, float, float], ...], ...]:
    """Per-channel, per-column (min, max, rms) from f32le samples.

    ``data`` is interleaved little-endian float samples as the
    decode command writes them.  Column ``x`` covers the sample
    range ``[x*n/columns, (x+1)*n/columns)`` of each channel;
    a column with no samples (more columns than samples) is
    flat zero.  Trailing partial samples are ignored.  Pure.
    """
    if channels not in (1, 2):
        raise WaveformError(f"channels must be 1 or 2, got {channels!r}")
    if isinstance(columns, bool) or not isinstance(columns, int) \
            or columns <= 0:
        raise WaveformError(
            f"columns must be a positive whole number, got {columns!r}")
    samples = array("f")
    usable = len(data) - (len(data) % (4 * channels))
    samples.frombytes(data[:usable])
    if os.sys.byteorder == "big":  # pragma: no cover - f32le input
        samples.byteswap()
    frames = len(samples) // channels
    lanes = []
    for channel in range(channels):
        lane = []
        for x in range(columns):
            lo = x * frames // columns
            hi = (x + 1) * frames // columns
            if hi <= lo:
                lane.append((0.0, 0.0, 0.0))
                continue
            low = high = samples[lo * channels + channel]
            squares = 0.0
            for i in range(lo, hi):
                value = samples[i * channels + channel]
                if value < low:
                    low = value
                if value > high:
                    high = value
                squares += value * value
            lane.append((low, high, math.sqrt(squares / (hi - lo))))
        lanes.append(tuple(lane))
    return tuple(lanes)


def _blend(fg: tuple[int, int, int], bg: tuple[int, int, int],
           alpha: float) -> tuple[int, int, int]:
    return tuple(round(f * alpha + b * (1 - alpha))
                 for f, b in zip(fg, bg))  # type: ignore[return-value]


def _draw_text(pixels: bytearray, width: int, height: int, x: int,
               y: int, text: str, ink: tuple[int, int, int]) -> None:
    cursor = x
    for char in text:
        if cursor + GLYPH_W > width:
            return
        for row, line in enumerate(glyph(char)):
            py = y + row
            if not 0 <= py < height:
                continue
            for col, cell in enumerate(line):
                if cell == "#":
                    idx = (py * width + cursor + col) * 3
                    pixels[idx:idx + 3] = bytes(ink)
        cursor += GLYPH_W + TRACKING


def _time_label(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:g}S"
    minutes, rest = divmod(int(round(seconds)), 60)
    return f"{minutes}:{rest:02d}"


def draw_waveform(plan: WaveformPlan, peaks) -> bytes:
    """Draw a plan's peaks as PNG bytes (pure; no ffmpeg, no files).

    ``peaks`` is :func:`peaks_from_pcm` output for the plan's
    channels and width.  Chapter markers are full-height lines
    in the marker colour with titles along the top; caption
    markers rise from the bottom in a paler marker shade.
    """
    if len(peaks) != plan.channels or any(
            len(lane) != plan.width for lane in peaks):
        raise WaveformError(
            f"peaks must be {plan.channels} lane(s) of "
            f"{plan.width} columns")
    width, height = plan.width, plan.height
    bg, color, marker = plan.background, plan.color, plan.marker_color
    pixels = bytearray(bytes(bg) * (width * height))

    def put(x: int, y: int, ink) -> None:
        if 0 <= x < width and 0 <= y < height:
            idx = (y * width + x) * 3
            pixels[idx:idx + 3] = bytes(ink)

    def vline(x: int, y0: int, y1: int, ink) -> None:
        for y in range(max(0, y0), min(height, y1 + 1)):
            put(x, y, ink)

    chapters = [m for m in plan.marker_list if m.kind == "chapter"]
    top = _LABEL_BAND if (plan.labels and chapters) else 4
    bottom = height - (_LABEL_BAND if plan.labels else 4)
    if bottom - top < 8:  # very short picture: labels give way
        top, bottom = 2, height - 2
    wave_h = bottom - top
    lane_h = (wave_h - _LANE_GAP * (plan.channels - 1)) // plan.channels

    peak = max((max(abs(lo), abs(hi)) for lane in peaks
                for lo, hi, _ in lane), default=0.0)
    scale = 1.0 / peak if (plan.normalize and peak > 0) else 1.0
    grid = _blend(color, bg, 0.18)
    centre = _blend(color, bg, 0.45)
    rms_ink = _blend(color, bg, 0.55)

    for lane_index, lane in enumerate(peaks):
        lane_top = top + lane_index * (lane_h + _LANE_GAP)
        mid = lane_top + lane_h // 2
        half = max(1, lane_h // 2 - 1)
        for frac in (0.5, 1.0):  # quarter/full-scale grid lines
            offset = round(half * frac)
            for x in range(width):
                put(x, mid - offset, grid)
                put(x, mid + offset, grid)
        for x, (lo, hi, rms) in enumerate(lane):
            if plan.style == "envelope":
                extent = min(1.0, max(abs(lo), abs(hi)) * scale)
                y0 = mid - round(extent * half)
                y1 = mid + round(extent * half)
            else:
                y0 = mid - round(min(1.0, max(-1.0, hi * scale)) * half)
                y1 = mid - round(min(1.0, max(-1.0, lo * scale)) * half)
            vline(x, y0, y1, color)
            if plan.rms and rms > 0:
                extent = round(min(1.0, rms * scale) * half)
                vline(x, mid - extent, mid + extent, rms_ink)
        for x in range(width):  # centre line over flat/silent spans
            if pixels[(mid * width + x) * 3:(mid * width + x) * 3 + 3] \
                    == bytes(bg):
                put(x, mid, centre)

    def marker_x(time: float) -> int:
        frac = (time - plan.start) / plan.duration
        return min(width - 1, max(0, round(frac * (width - 1))))

    caption_ink = _blend(marker, bg, 0.55)
    for mark in plan.marker_list:
        if mark.kind == "caption":
            vline(marker_x(mark.time), bottom - max(6, wave_h // 4),
                  bottom - 1, caption_ink)
    for mark in chapters:
        vline(marker_x(mark.time), top, bottom - 1, marker)
    if plan.labels and chapters and top >= _LABEL_BAND:
        for i, mark in enumerate(chapters):
            x = marker_x(mark.time) + 3
            limit = (marker_x(chapters[i + 1].time) - 2
                     if i + 1 < len(chapters) else width)
            title = mark.label.upper()
            while title and x + text_width(title, 1) > limit:
                title = title[:-1]
            if title:
                _draw_text(pixels, width, height, x, 3, title, marker)
    if plan.labels and bottom <= height - _LABEL_BAND:
        ink = _blend(color, bg, 0.75)
        y = height - GLYPH_H - 3
        left = _time_label(plan.start)
        _draw_text(pixels, width, height, 2, y, left, ink)
        right = _time_label(plan.start + plan.duration)
        _draw_text(pixels, width, height,
                   width - 2 - text_width(right, 1), y, right, ink)
        if width >= 360:
            middle = _time_label(plan.start + plan.duration / 2)
            _draw_text(pixels, width, height,
                       (width - text_width(middle, 1)) // 2, y,
                       middle, ink)
    return encode_png(width, height, bytes(pixels))


def export_waveform(scene: Scene, output: str | Path,
                    width: int = DEFAULT_WIDTH,
                    height: int = DEFAULT_HEIGHT,
                    start: float = 0.0, duration: float | None = None,
                    audio: AudioTrack | None = None,
                    channels: int = 1, style: str = "bars",
                    background: str = DEFAULT_BACKGROUND,
                    color: str = DEFAULT_COLOR,
                    marker_color: str = DEFAULT_MARKER_COLOR,
                    markers: str = "both", labels: bool = True,
                    rms: bool = True,
                    normalize: bool = False) -> WaveformResult:
    """Export ``scene``'s fitted soundtrack waveform PNG at ``output``.

    Options are validated (see :func:`waveform_plan`) and
    ffmpeg is located before any output is touched; the PNG
    writes a temporary file beside the target and moves it
    into place only when decoding and drawing succeed, so
    failures leave no partial picture and keep any previous
    file intact.  The output must end in ``.png``.
    """
    out = Path(output)
    if out.suffix.lower() != ".png":
        raise WaveformError(
            f"waveform output must end in .png, got {out.name!r}")
    plan = waveform_plan(scene, width=width, height=height, start=start,
                         duration=duration, audio=audio,
                         channels=channels, style=style,
                         background=background, color=color,
                         marker_color=marker_color, markers=markers,
                         labels=labels, rms=rms, normalize=normalize)
    if out.is_dir():
        raise WaveformError(f"output path is a directory: {out}")
    if (plan.audio is not None
            and Path(plan.audio.path).resolve() == out.resolve()):
        raise WaveformError(
            "output would overwrite the source audio file; "
            "choose a different -o path")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise WaveformError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "decode audio for a waveform")
    proc = subprocess.run(build_waveform_command(ffmpeg, plan),
                          stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE)
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", "replace")
        raise WaveformError(
            f"ffmpeg failed: {stderr.strip() or 'unknown error'}")
    peaks = peaks_from_pcm(proc.stdout, plan.channels, plan.width)
    peak = max((max(abs(lo), abs(hi)) for lane in peaks
                for lo, hi, _ in lane), default=0.0)
    # Overall RMS from the column RMS values, weighted evenly;
    # columns cover near-equal sample counts, so this matches a
    # whole-file RMS to well under a percent.
    rms_level = math.sqrt(
        sum(r * r for lane in peaks for _, _, r in lane)
        / max(1, plan.channels * plan.width))
    png = draw_waveform(plan, peaks)
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=".tmp.png", dir=parent)
        with os.fdopen(fd, "wb") as handle:
            handle.write(png)
    except OSError as exc:
        raise WaveformError(
            f"cannot write output in {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return WaveformResult(
        output=out, width=plan.width, height=plan.height,
        duration=plan.duration, start=plan.start,
        channels=plan.channels, style=plan.style, markers=plan.markers,
        marker_list=plan.marker_list, peak=peak, rms_level=rms_level,
        silent=peak == 0.0, size_bytes=out.stat().st_size,
        background=plan.background, color=plan.color,
        marker_color=plan.marker_color, labels=plan.labels,
        rms=plan.rms, normalize=plan.normalize, audio=plan.audio)
