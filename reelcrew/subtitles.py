"""Subtitle export: a scene's timed text as SRT or WebVTT.

The burn-in captions in :mod:`reelcrew.captions` go one way -- an
existing ``.srt`` file drawn into the picture.  This module goes the
other way: the scene's own timed ``text`` elements become a standard
subtitle file (SubRip ``.srt`` or WebVTT ``.vtt``) that players,
platforms and translators can use as a separate, selectable track,
instead of text baked into the pixels.

Cues never overlap, because neither format (nor reelcrew's own SRT
parser) allows it.  When several text elements are on screen at once
the timeline is split at every start/end boundary and each interval
becomes one cue whose lines are the active texts in document order,
so a title that stays up while a subtitle joins it exports as::

    1
    00:00:00,300 --> 00:00:01,200
    HELLO REELCREW

    2
    00:00:01,200 --> 00:00:03,000
    HELLO REELCREW
    HTML SCENE TO MP4

Consecutive cues with identical text merge when the silence between
them is at most ``merge_gap`` seconds (the default ``0`` merges only
overlapping/touching repeats, so a held line does not flicker off
and back on).  ``min_gap`` trims a cue's end so at least that much
silence separates it from the next cue, and ``min_duration`` extends
short cues where there is room -- never past the next cue (keeping
``min_gap``) and never past the end of the scene.  Times are integer
milliseconds throughout, rounded half-up from the scene's seconds,
and every cue lasts at least 1ms.

Fully transparent text (``data-opacity="0"``) is skipped -- it is not
on screen, so it does not belong in the subtitles -- and exact
duplicate lines within one cue collapse to one.  Whitespace inside a
text element is normalised (explicit line breaks are kept), and
WebVTT output escapes ``&``, ``<`` and ``>`` as the format requires;
SRT text is written literally, as SRT players expect.

Everything is validated before any output is touched, and a file
export writes a temporary file beside the target that is moved into
place only on success, so a failed export never leaves a partial
subtitle file behind and never clobbers a previous one.  With no
output path the subtitle text is returned for printing to stdout.
"""

from __future__ import annotations

import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .captions import CaptionCue
from .scene import Scene

__all__ = ["SubtitleError", "SubtitleResult", "FORMATS",
           "build_subtitle_cues", "export_subtitles",
           "format_subtitles", "infer_subtitle_format",
           "MAX_MERGE_GAP", "MAX_MIN_DURATION", "MAX_MIN_GAP"]

FORMATS = ("srt", "vtt")
# Sanity ceilings, in seconds: past these the options stop being
# subtitle tuning and start rewriting the film's timing.
MAX_MERGE_GAP = 10.0
MAX_MIN_DURATION = 30.0
MAX_MIN_GAP = 10.0


class SubtitleError(ValueError):
    """Raised when subtitle options are invalid or export fails."""


@dataclass
class SubtitleResult:
    """A finished subtitle export (``output`` None = stdout text)."""

    output: Path | None
    format: str                       # "srt" or "vtt"
    cues: tuple[CaptionCue, ...]
    content: str                      # the exact subtitle text
    text_elements: int                # visible text elements used
    skipped_invisible: int = 0        # opacity-0 text elements skipped
    size_bytes: int | None = None     # None when nothing was written

    def to_dict(self) -> dict:
        return {
            "ok": True,
            "output": str(self.output) if self.output else None,
            "format": self.format,
            "cues": len(self.cues),
            "text_elements": self.text_elements,
            "skipped_invisible": self.skipped_invisible,
            "size_bytes": self.size_bytes,
            "cue_list": [cue.to_dict() for cue in self.cues],
        }


def _check_seconds(name: str, value, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SubtitleError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise SubtitleError(f"{name} must be a finite number, got {value}")
    if not 0 <= value <= maximum:
        raise SubtitleError(
            f"{name} must be 0..{maximum:g} seconds, got {value:g}")
    return value


def _to_ms(seconds: float) -> int:
    """Seconds to integer milliseconds, rounded half-up."""
    return math.floor(seconds * 1000 + 0.5)


def _text_lines(text: str) -> tuple[str, ...]:
    """Normalise one element's text into subtitle lines.

    Explicit line breaks are kept; runs of whitespace inside a line
    collapse to one space (scene markup is indented for humans, not
    for viewers), and empty lines drop out.
    """
    lines = []
    for raw in text.splitlines():
        line = " ".join(raw.split())
        if line:
            lines.append(line)
    return tuple(lines)


def _visible_text(scene: Scene):
    """(entries, skipped): timed text as (start_ms, end_ms, lines).

    Entries keep document order.  Times are integer milliseconds
    clamped inside the scene, each at least 1ms long, so a text
    element shorter than the millisecond grid still exports.
    """
    duration_ms = max(1, _to_ms(scene.duration))
    entries = []
    skipped = 0
    for element in scene.elements:
        if element.kind != "text":
            continue
        if element.opacity <= 0:
            skipped += 1
            continue
        lines = _text_lines(element.text)
        if not lines:
            continue
        start_ms = min(max(0, _to_ms(element.start)), duration_ms - 1)
        end_ms = min(max(_to_ms(element.end), start_ms + 1), duration_ms)
        if end_ms <= start_ms:        # start rounded onto the very end
            start_ms = duration_ms - 1
            end_ms = duration_ms
        entries.append((start_ms, end_ms, lines))
    return entries, skipped, duration_ms


def build_subtitle_cues(scene: Scene, merge_gap: float = 0.0,
                        min_duration: float = 0.0,
                        min_gap: float = 0.0) -> tuple[CaptionCue, ...]:
    """Build non-overlapping cues from ``scene``'s timed text.

    Pure: validates the options and writes nothing.  Raises
    :class:`SubtitleError` when the scene has no visible text, an
    option is out of range, or ``min_gap`` cannot be honoured
    without erasing a cue.
    """
    cues, _used, _skipped = _build_cues(scene, merge_gap, min_duration,
                                        min_gap)
    return cues


def _build_cues(scene, merge_gap, min_duration, min_gap):
    if not isinstance(scene, Scene):
        raise SubtitleError(
            f"scene must be a Scene, got {type(scene).__name__}")
    if not scene.duration > 0:
        raise SubtitleError(
            f"scene duration must be > 0, got {scene.duration}")
    merge_gap_ms = _to_ms(_check_seconds("merge_gap", merge_gap,
                                         MAX_MERGE_GAP))
    min_duration_ms = _to_ms(_check_seconds("min_duration", min_duration,
                                            MAX_MIN_DURATION))
    min_gap_ms = _to_ms(_check_seconds("min_gap", min_gap, MAX_MIN_GAP))

    entries, skipped, duration_ms = _visible_text(scene)
    if not entries:
        raise SubtitleError(
            "scene has no visible text elements to export as "
            "subtitles; add a data-kind=\"text\" element (fully "
            "transparent text is skipped)")

    # Split the timeline at every boundary: each interval between
    # neighbouring boundaries has a fixed set of active texts.
    boundaries = sorted({point for start, end, _ in entries
                         for point in (start, end)})
    raw: list[list] = []              # [start_ms, end_ms, lines]
    for start_ms, end_ms in zip(boundaries, boundaries[1:]):
        lines: list[str] = []
        for el_start, el_end, el_lines in entries:
            if el_start <= start_ms and el_end >= end_ms:
                for line in el_lines:
                    if line not in lines:   # duplicate line: keep one
                        lines.append(line)
        if lines:
            raw.append([start_ms, end_ms, tuple(lines)])

    # Merge consecutive identical cues across a short silence.
    merged: list[list] = []
    for cue in raw:
        if (merged and merged[-1][2] == cue[2]
                and cue[0] - merged[-1][1] <= merge_gap_ms):
            merged[-1][1] = cue[1]
        else:
            merged.append(list(cue))

    # Honour the minimum gap by trimming the earlier cue's end.
    if min_gap_ms:
        for previous, following in zip(merged, merged[1:]):
            if following[0] - previous[1] < min_gap_ms:
                previous[1] = following[0] - min_gap_ms
                if previous[1] <= previous[0]:
                    raise SubtitleError(
                        f"min_gap of {min_gap_ms / 1000:g}s cannot fit "
                        f"before the cue at {following[0] / 1000:g}s "
                        "without erasing the previous cue; use a "
                        "smaller --min-gap")

    # Extend short cues where there is room: up to the next cue
    # (keeping min_gap) or the end of the scene, whichever is first.
    if min_duration_ms:
        for index, cue in enumerate(merged):
            wanted = cue[0] + min_duration_ms
            if cue[1] >= wanted:
                continue
            limit = duration_ms
            if index + 1 < len(merged):
                limit = min(limit, merged[index + 1][0] - min_gap_ms)
            cue[1] = max(cue[1], min(wanted, limit))

    cues = tuple(CaptionCue(start_ms, end_ms, lines, index=number)
                 for number, (start_ms, end_ms, lines)
                 in enumerate(merged, start=1))
    return cues, len(entries), skipped


def _timestamp(ms: int, separator: str) -> str:
    hours, rest = divmod(ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    return (f"{hours:02d}:{minutes:02d}:{seconds:02d}"
            f"{separator}{millis:03d}")


def format_subtitles(cues, format: str) -> str:
    """Render ``cues`` as SRT or WebVTT text (pure).

    SRT cues are numbered with comma-millisecond timestamps; WebVTT
    starts with the ``WEBVTT`` header, uses dot milliseconds, and
    escapes ``&``/``<``/``>`` in the text as the format requires.
    """
    if format not in FORMATS:
        raise SubtitleError(
            f"subtitle format must be one of {', '.join(FORMATS)}, "
            f"got {format!r}")
    cues = tuple(cues)
    if not cues:
        raise SubtitleError("no subtitle cues to format")
    blocks = []
    if format == "vtt":
        blocks.append("WEBVTT")
    for cue in cues:
        if format == "srt":
            timing = (f"{_timestamp(cue.start_ms, ',')} --> "
                      f"{_timestamp(cue.end_ms, ',')}")
            blocks.append("\n".join([str(cue.index), timing,
                                     *cue.lines]))
        else:
            timing = (f"{_timestamp(cue.start_ms, '.')} --> "
                      f"{_timestamp(cue.end_ms, '.')}")
            escaped = [line.replace("&", "&amp;")
                           .replace("<", "&lt;").replace(">", "&gt;")
                       for line in cue.lines]
            blocks.append("\n".join([timing, *escaped]))
    return "\n\n".join(blocks) + "\n"


def infer_subtitle_format(output, format: str | None = None) -> str:
    """Resolve the subtitle format from ``format`` and/or extension.

    An explicit format must agree with a ``.srt``/``.vtt`` extension
    (a mislabelled file helps nobody); with any other extension, or
    no output path, the explicit format is used as given.  Without
    an explicit format the extension decides, defaulting to SRT for
    stdout (no output path).
    """
    if format is not None and format not in FORMATS:
        raise SubtitleError(
            f"subtitle format must be one of {', '.join(FORMATS)}, "
            f"got {format!r}")
    if output is None:
        return format or "srt"
    suffix = Path(output).suffix.lower().lstrip(".")
    if suffix in FORMATS:
        if format is not None and format != suffix:
            raise SubtitleError(
                f"--format {format} does not match the output "
                f"extension .{suffix}; rename the output or drop "
                "--format")
        return suffix
    if format is not None:
        return format
    raise SubtitleError(
        f"cannot tell the subtitle format from output "
        f"{Path(output).name!r}; use a .srt or .vtt extension or "
        "pass --format srt|vtt")


def export_subtitles(scene: Scene, output: str | Path | None = None,
                     format: str | None = None,
                     merge_gap: float = 0.0,
                     min_duration: float = 0.0,
                     min_gap: float = 0.0) -> SubtitleResult:
    """Export ``scene``'s timed text as SRT/WebVTT subtitles.

    ``format`` is ``"srt"`` or ``"vtt"``; when omitted it is inferred
    from the output extension (``.srt``/``.vtt``), or SRT when
    ``output`` is None and the text is returned for stdout instead
    of written.  Options are validated and the cues built before any
    output is touched; a file export writes a temporary file beside
    the target and moves it into place only on success, so failures
    leave no partial file and keep any previous one intact.
    """
    resolved = infer_subtitle_format(output, format)
    cues, used, skipped = _build_cues(scene, merge_gap, min_duration,
                                      min_gap)
    content = format_subtitles(cues, resolved)
    if output is None:
        return SubtitleResult(output=None, format=resolved, cues=cues,
                              content=content, text_elements=used,
                              skipped_invisible=skipped)
    out = Path(output)
    if out.is_dir():
        raise SubtitleError(f"output path is a directory: {out}")
    parent = out.parent if str(out.parent) else Path(".")
    tmp = None
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=out.name + ".",
                                        suffix=".tmp", dir=parent)
        tmp = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(tmp, out)
        tmp = None
    except OSError as exc:
        raise SubtitleError(f"cannot write subtitles to {out}: {exc}") \
            from exc
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return SubtitleResult(output=out, format=resolved, cues=cues,
                          content=content, text_elements=used,
                          skipped_invisible=skipped,
                          size_bytes=out.stat().st_size)
