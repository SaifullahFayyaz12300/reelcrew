"""Shot-list export: every timed element as a production table.

Subtitle, chapter and transcript export (:mod:`reelcrew.subtitles`,
:mod:`reelcrew.chapters`, :mod:`reelcrew.transcript`) all read only
a scene's ``text`` elements.  A shot list is the production view of
the whole scene: one row per timed element -- text, rect and circle
alike -- saying what is on screen, from when, to when, and for how
long.  It is the table a producer, editor or reviewer checks a
scene against without rendering it.  Three formats, all with the
same columns (``index``, ``start``, ``end``, ``duration``,
``label``):

- ``csv`` -- for a spreadsheet or a production tracker.  This is
  the stdout default.  Times are seconds to three decimals.
- ``markdown`` -- a ``# Shot list`` heading plus the same table,
  ready for a README, a review note, or a pull-request comment.
- ``json`` -- the same rows machine-readably, with exact
  millisecond times and the element ``kind`` alongside each label.

Derivation rules, kept faithful rather than clever: every visible
element (``data-opacity="0"`` is skipped and counted, as in the
other exports) becomes one row, ordered by start time with
document order breaking ties, so overlapping elements stay separate
rows.  The label is the element's own text for a ``text`` element
(whitespace normalised, explicit line breaks joined with `` / ``),
and a compact shape description otherwise -- ``rect 560x8 #2b3245
at (40,292)``, ``circle r=46 #f2c14e at (320,330) -> (320,150)``
(the arrow appears when the element moves).  ``--kind
text|rect|circle`` keeps only one kind, and ``--min-duration``
drops rows shorter than that many seconds; both kinds of drop are
counted in the summary.  Times are integer milliseconds
throughout, rounded half-up from the scene's seconds and clamped
inside the scene, so ``duration`` always equals ``end - start``.

Everything is validated before any output is touched, and a file
export writes a temporary file beside the target that is moved into
place only on success, so a failed export never leaves a partial
file behind and never clobbers a previous one.  With no output path
the shot-list text is returned for printing to stdout.
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .scene import KINDS, Scene

__all__ = ["Shot", "ShotlistError", "ShotlistResult", "FORMATS",
           "build_shotlist", "export_shotlist", "format_shotlist",
           "infer_shotlist_format", "MAX_MIN_DURATION"]

FORMATS = ("csv", "markdown", "json")
COLUMNS = ("index", "start", "end", "duration", "label")
# A scene runs at most 600s, so a larger minimum duration can only
# ever filter every row out.
MAX_MIN_DURATION = 600.0
# Output extensions that name a format outright.
_EXTENSIONS = {"csv": "csv", "md": "markdown",
               "markdown": "markdown", "json": "json"}


class ShotlistError(ValueError):
    """Raised when shot-list options are invalid or export fails."""


@dataclass(frozen=True)
class Shot:
    """One shot-list row: millisecond window, kind and label."""

    start_ms: int
    end_ms: int
    kind: str
    label: str
    index: int = 1

    @property
    def start(self) -> float:
        return self.start_ms / 1000

    @property
    def end(self) -> float:
        return self.end_ms / 1000

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms

    @property
    def duration(self) -> float:
        return self.duration_ms / 1000

    def to_dict(self) -> dict:
        return {"index": self.index, "start": self.start,
                "end": self.end, "duration": self.duration,
                "start_ms": self.start_ms, "end_ms": self.end_ms,
                "duration_ms": self.duration_ms,
                "kind": self.kind, "label": self.label}


@dataclass
class ShotlistResult:
    """A finished shot-list export (``output`` None = stdout text)."""

    output: Path | None
    format: str                       # "csv", "markdown" or "json"
    shots: tuple[Shot, ...]
    content: str                      # the exact exported text
    duration: float                   # scene duration, seconds
    min_duration: float = 0.0
    kind: str | None = None           # kind filter, None = all kinds
    elements: int = 0                 # timed elements in the scene
    skipped_invisible: int = 0        # opacity-0 elements skipped
    skipped_kind: int = 0             # dropped by the kind filter
    skipped_short: int = 0            # dropped by --min-duration
    size_bytes: int | None = None     # None when nothing was written

    def to_dict(self) -> dict:
        return {
            "ok": True,
            "output": str(self.output) if self.output else None,
            "format": self.format,
            "shots": len(self.shots),
            "duration": self.duration,
            "min_duration": self.min_duration,
            "kind": self.kind,
            "elements": self.elements,
            "skipped_invisible": self.skipped_invisible,
            "skipped_kind": self.skipped_kind,
            "skipped_short": self.skipped_short,
            "size_bytes": self.size_bytes,
            "shot_list": [s.to_dict() for s in self.shots],
        }


def _to_ms(seconds: float) -> int:
    """Seconds to integer milliseconds, rounded half-up."""
    return math.floor(seconds * 1000 + 0.5)


def _check_min_duration(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ShotlistError(
            f"min_duration must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise ShotlistError(
            f"min_duration must be a finite number, got {value}")
    if not 0 <= value <= MAX_MIN_DURATION:
        raise ShotlistError(
            f"min_duration must be 0..{MAX_MIN_DURATION:g} seconds, "
            f"got {value:g}")
    return value


def _check_kind(kind) -> str | None:
    if kind is not None and kind not in KINDS:
        raise ShotlistError(
            f"kind must be one of {', '.join(KINDS)}, got {kind!r}")
    return kind


def _num(value: float) -> str:
    return f"{value:g}"


def _label(element) -> str:
    """The row label: the text itself, or a shape description."""
    if element.kind == "text":
        lines = [" ".join(raw.split())
                 for raw in element.text.splitlines()]
        return " / ".join(line for line in lines if line)
    colour = "#%02x%02x%02x" % element.color
    if element.kind == "rect":
        shape = f"rect {_num(element.w)}x{_num(element.h)}"
    else:  # circle
        shape = f"circle r={_num(element.r)}"
    label = (f"{shape} {colour} "
             f"at ({_num(element.x)},{_num(element.y)})")
    end_x = element.x if element.x2 is None else element.x2
    end_y = element.y if element.y2 is None else element.y2
    if (end_x, end_y) != (element.x, element.y):
        label += f" -> ({_num(end_x)},{_num(end_y)})"
    return label


def build_shotlist(scene: Scene, min_duration: float = 0.0,
                   kind: str | None = None) -> tuple[Shot, ...]:
    """Build shot-list rows from ``scene``'s timed elements (pure).

    Validates the options and writes nothing.  Raises
    :class:`ShotlistError` when no row survives or an option is out
    of range.  See the module docstring for the derivation rules.
    """
    shots, _stats = _build(scene, min_duration, kind)
    return shots


def _build(scene, min_duration, kind):
    if not isinstance(scene, Scene):
        raise ShotlistError(
            f"scene must be a Scene, got {type(scene).__name__}")
    if not scene.duration > 0:
        raise ShotlistError(
            f"scene duration must be > 0, got {scene.duration}")
    min_duration_ms = _to_ms(_check_min_duration(min_duration))
    kind = _check_kind(kind)
    duration_ms = max(1, _to_ms(scene.duration))

    # Candidates keep document order for the tie-break; the sort
    # below is stable, so equal starts stay in document order.
    candidates = []
    skipped_invisible = skipped_kind = skipped_short = 0
    for element in scene.elements:
        if element.opacity <= 0:
            skipped_invisible += 1
            continue
        if kind is not None and element.kind != kind:
            skipped_kind += 1
            continue
        start_ms = min(max(0, _to_ms(element.start)), duration_ms - 1)
        end_ms = min(max(_to_ms(element.end), start_ms + 1),
                     duration_ms)
        if end_ms <= start_ms:        # start rounded onto the very end
            start_ms = duration_ms - 1
            end_ms = duration_ms
        if end_ms - start_ms < min_duration_ms:
            skipped_short += 1
            continue
        candidates.append((start_ms, end_ms, element.kind,
                           _label(element)))
    if not candidates:
        raise ShotlistError(
            "scene has no timed elements for a shot list"
            + (f" of kind {kind!r}" if kind else "")
            + (f" lasting at least {float(min_duration):g}s"
               if min_duration_ms else "")
            + "; add a data-kind element (fully transparent "
              "elements are skipped)")
    candidates.sort(key=lambda candidate: candidate[0])

    shots = tuple(
        Shot(start_ms, end_ms, shot_kind, label, index=number)
        for number, (start_ms, end_ms, shot_kind, label)
        in enumerate(candidates, start=1))
    stats = {"elements": len(scene.elements),
             "skipped_invisible": skipped_invisible,
             "skipped_kind": skipped_kind,
             "skipped_short": skipped_short}
    return shots, stats


def _seconds(ms: int) -> str:
    """Millisecond instant as seconds to three decimals."""
    return f"{ms / 1000:.3f}"


def _escape_markdown(label: str) -> str:
    """Escape ``|``/``\\`` so a label cannot break the table row."""
    return label.replace("\\", "\\\\").replace("|", "\\|")


def format_shotlist(shots, format: str,
                    duration: float | None = None,
                    min_duration: float = 0.0,
                    kind: str | None = None) -> str:
    """Render ``shots`` as CSV, Markdown or JSON (pure).

    ``duration``/``min_duration``/``kind`` only annotate the JSON
    form; the shots themselves already carry absolute times.
    """
    if format not in FORMATS:
        raise ShotlistError(
            f"shot list format must be one of {', '.join(FORMATS)}, "
            f"got {format!r}")
    shots = tuple(shots)
    if not shots:
        raise ShotlistError("no shots to format")
    if format == "json":
        payload = {
            "duration": duration,
            "min_duration": float(min_duration),
            "kind": kind,
            "shots": [s.to_dict() for s in shots],
        }
        return json.dumps(payload, indent=2) + "\n"
    rows = [[str(s.index), _seconds(s.start_ms), _seconds(s.end_ms),
             _seconds(s.duration_ms), s.label] for s in shots]
    if format == "markdown":
        lines = ["# Shot list", "",
                 "| " + " | ".join(COLUMNS) + " |",
                 "| ---: | ---: | ---: | ---: | --- |"]
        for row in rows:
            row = row[:-1] + [_escape_markdown(row[-1])]
            lines.append("| " + " | ".join(row) + " |")
        return "\n".join(lines) + "\n"
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(COLUMNS)
    writer.writerows(rows)
    return buffer.getvalue()


def infer_shotlist_format(output, format: str | None = None) -> str:
    """Resolve the shot-list format from ``format`` and/or extension.

    An explicit format must agree with a ``.csv``/``.md``/``.json``
    extension (a mislabelled file helps nobody); any other extension
    needs an explicit format.  Without either, stdout gets CSV.
    """
    if format is not None and format not in FORMATS:
        raise ShotlistError(
            f"shot list format must be one of {', '.join(FORMATS)}, "
            f"got {format!r}")
    if output is None:
        return format or "csv"
    suffix = Path(output).suffix.lower().lstrip(".")
    known = _EXTENSIONS.get(suffix)
    if known is not None:
        if format is not None and format != known:
            raise ShotlistError(
                f"--format {format} does not match the output "
                f"extension .{suffix}; rename the output or drop "
                "--format")
        return format or known
    if format is not None:
        return format
    raise ShotlistError(
        f"cannot tell the shot list format from output "
        f"{Path(output).name!r}; use a .csv, .md or .json "
        "extension or pass --format csv|markdown|json")


def export_shotlist(scene: Scene, output: str | Path | None = None,
                    format: str | None = None,
                    min_duration: float = 0.0,
                    kind: str | None = None) -> ShotlistResult:
    """Export ``scene``'s timed elements as a shot list.

    ``format`` is ``"csv"``, ``"markdown"`` or ``"json"``; when
    omitted it is inferred from the output extension, or CSV when
    ``output`` is None and the content is returned for stdout
    instead of written.  Options are validated and the rows built
    before any output is touched; a file export writes a temporary
    file beside the target and moves it into place only on success,
    so failures leave no partial file and keep any previous one
    intact.
    """
    resolved = infer_shotlist_format(output, format)
    shots, stats = _build(scene, min_duration, kind)
    content = format_shotlist(shots, resolved,
                              duration=scene.duration,
                              min_duration=float(min_duration),
                              kind=kind)
    result = ShotlistResult(
        output=None, format=resolved, shots=shots, content=content,
        duration=scene.duration,
        min_duration=float(min_duration), kind=kind, **stats)
    if output is None:
        return result
    out = Path(output)
    if out.is_dir():
        raise ShotlistError(f"output path is a directory: {out}")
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
        raise ShotlistError(
            f"cannot write shot list to {out}: {exc}") from exc
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    result.output = out
    result.size_bytes = out.stat().st_size
    return result
