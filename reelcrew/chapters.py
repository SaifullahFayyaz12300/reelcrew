"""Chapter export: a scene's timed text as chapter markers.

Subtitle export (:mod:`reelcrew.subtitles`) turns every timed
``text`` element into cues; this module turns the same elements
into the coarser structure a viewer navigates by: one chapter per
title card, starting when that text appears.  Three formats:

- ``text`` -- one ``MM:SS Title`` line per chapter (``H:MM:SS``
  past an hour), the shape video platforms read from a
  description to build their chapter list.
- ``json`` -- the same chapters machine-readably, with exact
  millisecond starts/ends alongside the text timestamp.
- ``ffmetadata`` -- an ffmpeg metadata file (``;FFMETADATA1``
  with ``[CHAPTER]`` blocks) that muxes real chapter markers
  into an MP4/MKV: ``ffmpeg -i film.mp4 -i chapters.ffmeta
  -map_metadata 1 -codec copy out.mp4``.

Derivation rules, kept predictable: visible text elements
(``data-opacity="0"`` is skipped, as in subtitle export) are
candidates, titled by their first non-empty line with whitespace
normalised.  Candidates are ordered by start time; several
starting in the same millisecond collapse to the largest text
(the heading, not the caption under it; document order breaks
ties).  A candidate repeating the previous chapter's title, or
starting less than ``min_gap`` seconds after the previous kept
chapter, is dropped and counted -- ``--min-gap 10`` matches the
minimum chapter length common platforms enforce.  The first
chapter is pinned to the scene start (plus ``start_offset``)
even if its title card fades in a moment later, so the list
covers the whole scene and a platform description starts at
``00:00`` as required; every chapter ends where the next begins,
the last at the scene end.  ``start_offset`` shifts every marker
later, for a scene placed inside a longer film.

Times are integer milliseconds throughout, rounded half-up from
the scene's seconds.  The text format floors to whole seconds
(a marker never points past the moment its title appears);
JSON and ffmetadata keep the exact milliseconds.

Everything is validated before any output is touched, and a file
export writes a temporary file beside the target that is moved
into place only on success, so a failed export never leaves a
partial file behind and never clobbers a previous one.  With no
output path the chapter text is returned for printing to stdout.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .scene import Scene

__all__ = ["Chapter", "ChapterError", "ChapterResult", "FORMATS",
           "build_chapters", "export_chapters", "format_chapters",
           "format_timestamp", "infer_chapter_format",
           "MAX_MIN_GAP", "MAX_START_OFFSET"]

FORMATS = ("text", "json", "ffmetadata")
# Sanity ceilings, in seconds: a scene runs at most 600s, so a
# larger minimum gap can only ever leave one chapter; the offset
# ceiling is a day, past any real film this scene could sit in.
MAX_MIN_GAP = 600.0
MAX_START_OFFSET = 86400.0
# Output extensions that name a format outright.  ".txt" is the
# text format by default but may hold ffmetadata when --format
# says so (that is how ffmpeg examples usually name it).
_EXTENSIONS = {"txt": "text", "json": "json",
               "ffmeta": "ffmetadata", "ffmetadata": "ffmetadata"}


class ChapterError(ValueError):
    """Raised when chapter options are invalid or export fails."""


@dataclass(frozen=True)
class Chapter:
    """One chapter: integer-millisecond window plus its title."""

    start_ms: int
    end_ms: int
    title: str
    index: int = 1

    @property
    def start(self) -> float:
        return self.start_ms / 1000

    @property
    def end(self) -> float:
        return self.end_ms / 1000

    @property
    def timestamp(self) -> str:
        return format_timestamp(self.start_ms)

    def to_dict(self) -> dict:
        return {"index": self.index, "start": self.start,
                "end": self.end, "start_ms": self.start_ms,
                "end_ms": self.end_ms, "timestamp": self.timestamp,
                "title": self.title}


@dataclass
class ChapterResult:
    """A finished chapter export (``output`` None = stdout text)."""

    output: Path | None
    format: str                       # "text", "json" or "ffmetadata"
    chapters: tuple[Chapter, ...]
    content: str                      # the exact exported text
    duration: float                   # scene duration, seconds
    start_offset: float = 0.0
    min_gap: float = 0.0
    text_elements: int = 0            # visible text elements seen
    skipped_invisible: int = 0        # opacity-0 text skipped
    skipped_duplicate: int = 0        # same-title/same-instant drops
    skipped_too_close: int = 0        # inside --min-gap drops
    size_bytes: int | None = None     # None when nothing was written

    def to_dict(self) -> dict:
        return {
            "ok": True,
            "output": str(self.output) if self.output else None,
            "format": self.format,
            "chapters": len(self.chapters),
            "duration": self.duration,
            "start_offset": self.start_offset,
            "min_gap": self.min_gap,
            "text_elements": self.text_elements,
            "skipped_invisible": self.skipped_invisible,
            "skipped_duplicate": self.skipped_duplicate,
            "skipped_too_close": self.skipped_too_close,
            "size_bytes": self.size_bytes,
            "chapter_list": [c.to_dict() for c in self.chapters],
        }


def format_timestamp(ms: int) -> str:
    """Millisecond instant as ``MM:SS`` (``H:MM:SS`` past an hour).

    Floors to whole seconds: a chapter marker must not point past
    the moment its title appears.
    """
    total = max(0, int(ms)) // 1000
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def _check_seconds(name: str, value, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ChapterError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise ChapterError(f"{name} must be a finite number, got {value}")
    if not 0 <= value <= maximum:
        raise ChapterError(
            f"{name} must be 0..{maximum:g} seconds, got {value:g}")
    return value


def _to_ms(seconds: float) -> int:
    """Seconds to integer milliseconds, rounded half-up."""
    return math.floor(seconds * 1000 + 0.5)


def _title(text: str) -> str:
    """First non-empty line of ``text``, whitespace normalised."""
    for raw in text.splitlines():
        line = " ".join(raw.split())
        if line:
            return line
    return ""


def build_chapters(scene: Scene, min_gap: float = 0.0,
                   start_offset: float = 0.0) -> tuple[Chapter, ...]:
    """Build chapters from ``scene``'s timed text (pure).

    Validates the options and writes nothing.  Raises
    :class:`ChapterError` when the scene has no visible text or
    an option is out of range.  See the module docstring for the
    derivation rules.
    """
    chapters, _stats = _build(scene, min_gap, start_offset)
    return chapters


def _build(scene, min_gap, start_offset):
    if not isinstance(scene, Scene):
        raise ChapterError(
            f"scene must be a Scene, got {type(scene).__name__}")
    if not scene.duration > 0:
        raise ChapterError(
            f"scene duration must be > 0, got {scene.duration}")
    min_gap_ms = _to_ms(_check_seconds("min_gap", min_gap, MAX_MIN_GAP))
    offset_ms = _to_ms(_check_seconds("start_offset", start_offset,
                                      MAX_START_OFFSET))
    duration_ms = max(1, _to_ms(scene.duration))

    # Candidates: (start_ms, -size, document order, title).  The
    # negative size makes the largest heading win a shared start.
    candidates = []
    skipped_invisible = 0
    for order, element in enumerate(scene.elements):
        if element.kind != "text":
            continue
        if element.opacity <= 0:
            skipped_invisible += 1
            continue
        title = _title(element.text)
        if not title:
            continue
        start_ms = min(max(0, _to_ms(element.start)), duration_ms - 1)
        candidates.append((start_ms, -element.size, order, title))
    if not candidates:
        raise ChapterError(
            "scene has no visible text elements to derive chapters "
            "from; add a data-kind=\"text\" element (fully "
            "transparent text is skipped)")
    candidates.sort()

    kept: list[list] = []             # [start_ms, title]
    skipped_duplicate = 0
    skipped_too_close = 0
    for start_ms, _neg_size, _order, title in candidates:
        if kept and start_ms == kept[-1][0]:
            # Same instant as the kept chapter: the sort already
            # put the largest heading first, so this is a caption
            # under it, not a new chapter.
            skipped_duplicate += 1
            continue
        if kept and title == kept[-1][1]:
            skipped_duplicate += 1
            continue
        if kept and start_ms - kept[-1][0] < min_gap_ms:
            skipped_too_close += 1
            continue
        kept.append([start_ms, title])

    # Pin the first chapter to the scene start so the list covers
    # the whole scene (and a description list begins at 00:00);
    # ends are the next start, the last the scene end.  The
    # offset shifts the whole list into a longer film.
    kept[0][0] = 0
    chapters = []
    for index, (start_ms, title) in enumerate(kept, start=1):
        end_ms = (kept[index][0] if index < len(kept)
                  else duration_ms)
        chapters.append(Chapter(start_ms + offset_ms,
                                end_ms + offset_ms, title,
                                index=index))
    stats = {"text_elements": len(candidates),
             "skipped_invisible": skipped_invisible,
             "skipped_duplicate": skipped_duplicate,
             "skipped_too_close": skipped_too_close}
    return tuple(chapters), stats


def _escape_ffmetadata(title: str) -> str:
    """Escape a title for ffmetadata (``\\``, ``=``, ``;``, ``#``)."""
    out = []
    for char in title:
        if char in "\\=;#":
            out.append("\\")
        out.append(char)
    return "".join(out)


def format_chapters(chapters, format: str, duration: float | None = None,
                    start_offset: float = 0.0) -> str:
    """Render ``chapters`` as text, JSON or ffmetadata (pure).

    ``duration``/``start_offset`` only annotate the JSON form;
    the chapters themselves already carry absolute times.
    """
    if format not in FORMATS:
        raise ChapterError(
            f"chapter format must be one of {', '.join(FORMATS)}, "
            f"got {format!r}")
    chapters = tuple(chapters)
    if not chapters:
        raise ChapterError("no chapters to format")
    if format == "text":
        return "".join(f"{c.timestamp} {c.title}\n" for c in chapters)
    if format == "json":
        payload = {
            "duration": duration,
            "start_offset": start_offset,
            "chapters": [c.to_dict() for c in chapters],
        }
        return json.dumps(payload, indent=2) + "\n"
    blocks = [";FFMETADATA1"]
    for chapter in chapters:
        blocks.append("\n".join([
            "[CHAPTER]",
            "TIMEBASE=1/1000",
            f"START={chapter.start_ms}",
            f"END={chapter.end_ms}",
            f"title={_escape_ffmetadata(chapter.title)}",
        ]))
    return "\n\n".join(blocks) + "\n"


def infer_chapter_format(output, format: str | None = None) -> str:
    """Resolve the chapter format from ``format`` and/or extension.

    An explicit format must agree with a ``.json``/``.ffmeta``
    extension (a mislabelled file helps nobody); ``.txt`` is text
    by default but may hold ffmetadata when ``--format`` says so,
    and any other extension needs an explicit format.  Without
    either, stdout gets the text form.
    """
    if format is not None and format not in FORMATS:
        raise ChapterError(
            f"chapter format must be one of {', '.join(FORMATS)}, "
            f"got {format!r}")
    if output is None:
        return format or "text"
    suffix = Path(output).suffix.lower().lstrip(".")
    known = _EXTENSIONS.get(suffix)
    if known is not None:
        if format is not None and format != known:
            if not (suffix == "txt" and format == "ffmetadata"):
                raise ChapterError(
                    f"--format {format} does not match the output "
                    f"extension .{suffix}; rename the output or drop "
                    "--format")
        return format or known
    if format is not None:
        return format
    raise ChapterError(
        f"cannot tell the chapter format from output "
        f"{Path(output).name!r}; use a .txt, .json or .ffmeta "
        "extension or pass --format text|json|ffmetadata")


def export_chapters(scene: Scene, output: str | Path | None = None,
                    format: str | None = None,
                    min_gap: float = 0.0,
                    start_offset: float = 0.0) -> ChapterResult:
    """Export ``scene``'s chapters as text, JSON or ffmetadata.

    ``format`` is ``"text"``, ``"json"`` or ``"ffmetadata"``; when
    omitted it is inferred from the output extension, or text when
    ``output`` is None and the content is returned for stdout
    instead of written.  Options are validated and the chapters
    built before any output is touched; a file export writes a
    temporary file beside the target and moves it into place only
    on success, so failures leave no partial file and keep any
    previous one intact.
    """
    resolved = infer_chapter_format(output, format)
    chapters, stats = _build(scene, min_gap, start_offset)
    content = format_chapters(chapters, resolved,
                              duration=scene.duration,
                              start_offset=float(start_offset))
    result = ChapterResult(
        output=None, format=resolved, chapters=chapters,
        content=content, duration=scene.duration,
        start_offset=float(start_offset), min_gap=float(min_gap),
        **stats)
    if output is None:
        return result
    out = Path(output)
    if out.is_dir():
        raise ChapterError(f"output path is a directory: {out}")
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
        raise ChapterError(f"cannot write chapters to {out}: {exc}") \
            from exc
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    result.output = out
    result.size_bytes = out.stat().st_size
    return result
