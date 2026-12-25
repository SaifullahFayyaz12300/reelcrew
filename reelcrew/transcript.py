"""Transcript export: a scene's timed text as a readable document.

Subtitle export (:mod:`reelcrew.subtitles`) reshapes a scene's timed
``text`` elements into non-overlapping cues for a player, and chapter
export (:mod:`reelcrew.chapters`) collapses them to one marker per
title card.  This module keeps every element, in the order it appears,
as a document a person reads, searches, quotes, or pastes into show
notes -- the accessibility/transcript companion to the film itself.
Three formats:

- ``text`` -- one ``[MM:SS]``-prefixed paragraph per element
  (``[H:MM:SS]`` past an hour), blank lines between, continuation
  lines indented under the first.  This is the stdout default.
- ``markdown`` -- a ``#`` heading plus a list of the same entries,
  timestamps bold, ready for a README, release notes, or a page.
- ``json`` -- the same entries machine-readably, with exact
  millisecond starts/ends alongside the text timestamp.

Derivation rules, kept faithful rather than clever: visible text
elements (``data-opacity="0"`` is skipped, as in subtitle and chapter
export) each become one entry, ordered by start time with document
order breaking ties.  Overlapping elements stay separate entries --
unlike subtitles they are not stacked into shared cues -- and a line
repeated later in the scene is kept again, because a transcript
records what was shown, not a deduplicated summary.  Whitespace
inside an element is normalised and explicit line breaks are kept.
Times are integer milliseconds throughout, rounded half-up from the
scene's seconds and clamped inside the scene; the text timestamps
floor to whole seconds, so a marker never points past the moment its
text appears, while JSON keeps the exact milliseconds.

``timestamps=False`` (CLI ``--no-timestamps``) drops the ``[MM:SS]``
markers from the text and markdown forms for a clean reading copy,
and omits the ``timestamp`` field from JSON entries (the exact
millisecond times always stay).  An optional ``title`` heads the
document: a plain first line in text, the ``#`` heading in markdown
(default ``Transcript``), and a ``title`` field in JSON.

Everything is validated before any output is touched, and a file
export writes a temporary file beside the target that is moved into
place only on success, so a failed export never leaves a partial
file behind and never clobbers a previous one.  With no output path
the transcript text is returned for printing to stdout.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .chapters import format_timestamp
from .scene import Scene

__all__ = ["TranscriptEntry", "TranscriptError", "TranscriptResult",
           "FORMATS", "build_transcript", "export_transcript",
           "format_transcript", "infer_transcript_format",
           "MAX_TITLE_LENGTH"]

FORMATS = ("text", "markdown", "json")
# A heading, not a paragraph: past this the title stops being one.
MAX_TITLE_LENGTH = 200
# Output extensions that name a format outright.
_EXTENSIONS = {"txt": "text", "md": "markdown",
               "markdown": "markdown", "json": "json"}


class TranscriptError(ValueError):
    """Raised when transcript options are invalid or export fails."""


@dataclass(frozen=True)
class TranscriptEntry:
    """One transcript entry: millisecond window plus text lines."""

    start_ms: int
    end_ms: int
    lines: tuple[str, ...]
    index: int = 1

    @property
    def start(self) -> float:
        return self.start_ms / 1000

    @property
    def end(self) -> float:
        return self.end_ms / 1000

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def timestamp(self) -> str:
        return format_timestamp(self.start_ms)

    def to_dict(self, timestamps: bool = True) -> dict:
        entry = {"index": self.index, "start": self.start,
                 "end": self.end, "start_ms": self.start_ms,
                 "end_ms": self.end_ms}
        if timestamps:
            entry["timestamp"] = self.timestamp
        entry["text"] = self.text
        entry["lines"] = list(self.lines)
        return entry


@dataclass
class TranscriptResult:
    """A finished transcript export (``output`` None = stdout text)."""

    output: Path | None
    format: str                       # "text", "markdown" or "json"
    entries: tuple[TranscriptEntry, ...]
    content: str                      # the exact exported text
    duration: float                   # scene duration, seconds
    timestamps: bool = True
    title: str | None = None
    text_elements: int = 0            # visible text elements used
    skipped_invisible: int = 0        # opacity-0 text skipped
    size_bytes: int | None = None     # None when nothing was written

    @property
    def words(self) -> int:
        return sum(len(entry.text.split()) for entry in self.entries)

    def to_dict(self) -> dict:
        return {
            "ok": True,
            "output": str(self.output) if self.output else None,
            "format": self.format,
            "entries": len(self.entries),
            "duration": self.duration,
            "timestamps": self.timestamps,
            "title": self.title,
            "words": self.words,
            "text_elements": self.text_elements,
            "skipped_invisible": self.skipped_invisible,
            "size_bytes": self.size_bytes,
            "entry_list": [e.to_dict(self.timestamps)
                           for e in self.entries],
        }


def _to_ms(seconds: float) -> int:
    """Seconds to integer milliseconds, rounded half-up."""
    return math.floor(seconds * 1000 + 0.5)


def _text_lines(text: str) -> tuple[str, ...]:
    """Normalise one element's text into transcript lines.

    Explicit line breaks are kept; runs of whitespace inside a line
    collapse to one space (scene markup is indented for humans, not
    for readers), and empty lines drop out.
    """
    lines = []
    for raw in text.splitlines():
        line = " ".join(raw.split())
        if line:
            lines.append(line)
    return tuple(lines)


def _check_title(title) -> str | None:
    if title is None:
        return None
    if not isinstance(title, str):
        raise TranscriptError(
            f"title must be a string, got {title!r}")
    title = " ".join(title.split())
    if not title:
        raise TranscriptError("title must not be empty")
    if len(title) > MAX_TITLE_LENGTH:
        raise TranscriptError(
            f"title must be at most {MAX_TITLE_LENGTH} characters, "
            f"got {len(title)}")
    return title


def _check_timestamps(timestamps) -> bool:
    if not isinstance(timestamps, bool):
        raise TranscriptError(
            f"timestamps must be True or False, got {timestamps!r}")
    return timestamps


def build_transcript(scene: Scene) -> tuple[TranscriptEntry, ...]:
    """Build transcript entries from ``scene``'s timed text (pure).

    Validates the scene and writes nothing.  Raises
    :class:`TranscriptError` when the scene has no visible text.
    See the module docstring for the derivation rules.
    """
    entries, _stats = _build(scene)
    return entries


def _build(scene):
    if not isinstance(scene, Scene):
        raise TranscriptError(
            f"scene must be a Scene, got {type(scene).__name__}")
    if not scene.duration > 0:
        raise TranscriptError(
            f"scene duration must be > 0, got {scene.duration}")
    duration_ms = max(1, _to_ms(scene.duration))

    # Candidates keep document order for the tie-break; the sort
    # below is stable, so equal starts stay in document order.
    candidates = []
    skipped_invisible = 0
    for element in scene.elements:
        if element.kind != "text":
            continue
        if element.opacity <= 0:
            skipped_invisible += 1
            continue
        lines = _text_lines(element.text)
        if not lines:
            continue
        start_ms = min(max(0, _to_ms(element.start)), duration_ms - 1)
        end_ms = min(max(_to_ms(element.end), start_ms + 1),
                     duration_ms)
        if end_ms <= start_ms:        # start rounded onto the very end
            start_ms = duration_ms - 1
            end_ms = duration_ms
        candidates.append((start_ms, end_ms, lines))
    if not candidates:
        raise TranscriptError(
            "scene has no visible text elements to transcribe; add "
            "a data-kind=\"text\" element (fully transparent text "
            "is skipped)")
    candidates.sort(key=lambda candidate: candidate[0])

    entries = tuple(
        TranscriptEntry(start_ms, end_ms, lines, index=number)
        for number, (start_ms, end_ms, lines)
        in enumerate(candidates, start=1))
    stats = {"text_elements": len(candidates),
             "skipped_invisible": skipped_invisible}
    return entries, stats


def _escape_markdown(line: str) -> str:
    """Escape a line-leading ``#``/``>`` so text stays text.

    Only the first character can turn a transcript line into a
    heading or blockquote; the rest is written literally, as a
    transcript should quote the scene, not reinterpret it.
    """
    if line[:1] in ("#", ">"):
        return "\\" + line
    return line


def format_transcript(entries, format: str,
                      duration: float | None = None,
                      timestamps: bool = True,
                      title: str | None = None) -> str:
    """Render ``entries`` as text, markdown or JSON (pure).

    ``duration`` only annotates the JSON form; the entries
    themselves already carry absolute times.
    """
    if format not in FORMATS:
        raise TranscriptError(
            f"transcript format must be one of {', '.join(FORMATS)}, "
            f"got {format!r}")
    timestamps = _check_timestamps(timestamps)
    title = _check_title(title)
    entries = tuple(entries)
    if not entries:
        raise TranscriptError("no transcript entries to format")
    if format == "json":
        payload = {
            "title": title,
            "duration": duration,
            "timestamps": timestamps,
            "entries": [e.to_dict(timestamps) for e in entries],
        }
        return json.dumps(payload, indent=2) + "\n"
    if format == "markdown":
        blocks = [f"# {title or 'Transcript'}"]
        for entry in entries:
            lines = [_escape_markdown(line) for line in entry.lines]
            marker = f"**[{entry.timestamp}]** " if timestamps else ""
            block = [f"- {marker}{lines[0]}"]
            block.extend(f"  {line}" for line in lines[1:])
            blocks.append("\n".join(block))
        return "\n\n".join(blocks) + "\n"
    blocks = []
    if title:
        blocks.append(title)
    for entry in entries:
        if timestamps:
            prefix = f"[{entry.timestamp}] "
            indent = " " * len(prefix)
            block = [prefix + entry.lines[0]]
            block.extend(indent + line for line in entry.lines[1:])
        else:
            block = list(entry.lines)
        blocks.append("\n".join(block))
    return "\n\n".join(blocks) + "\n"


def infer_transcript_format(output, format: str | None = None) -> str:
    """Resolve the transcript format from ``format`` and/or extension.

    An explicit format must agree with a ``.txt``/``.md``/``.json``
    extension (a mislabelled file helps nobody); any other extension
    needs an explicit format.  Without either, stdout gets the text
    form.
    """
    if format is not None and format not in FORMATS:
        raise TranscriptError(
            f"transcript format must be one of {', '.join(FORMATS)}, "
            f"got {format!r}")
    if output is None:
        return format or "text"
    suffix = Path(output).suffix.lower().lstrip(".")
    known = _EXTENSIONS.get(suffix)
    if known is not None:
        if format is not None and format != known:
            raise TranscriptError(
                f"--format {format} does not match the output "
                f"extension .{suffix}; rename the output or drop "
                "--format")
        return format or known
    if format is not None:
        return format
    raise TranscriptError(
        f"cannot tell the transcript format from output "
        f"{Path(output).name!r}; use a .txt, .md or .json "
        "extension or pass --format text|markdown|json")


def export_transcript(scene: Scene, output: str | Path | None = None,
                      format: str | None = None,
                      timestamps: bool = True,
                      title: str | None = None) -> TranscriptResult:
    """Export ``scene``'s timed text as a readable transcript.

    ``format`` is ``"text"``, ``"markdown"`` or ``"json"``; when
    omitted it is inferred from the output extension, or text when
    ``output`` is None and the content is returned for stdout
    instead of written.  Options are validated and the entries built
    before any output is touched; a file export writes a temporary
    file beside the target and moves it into place only on success,
    so failures leave no partial file and keep any previous one
    intact.
    """
    resolved = infer_transcript_format(output, format)
    timestamps = _check_timestamps(timestamps)
    title = _check_title(title)
    entries, stats = _build(scene)
    content = format_transcript(entries, resolved,
                                duration=scene.duration,
                                timestamps=timestamps, title=title)
    result = TranscriptResult(
        output=None, format=resolved, entries=entries,
        content=content, duration=scene.duration,
        timestamps=timestamps, title=title, **stats)
    if output is None:
        return result
    out = Path(output)
    if out.is_dir():
        raise TranscriptError(f"output path is a directory: {out}")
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
        raise TranscriptError(
            f"cannot write transcript to {out}: {exc}") from exc
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    result.output = out
    result.size_bytes = out.stat().st_size
    return result
