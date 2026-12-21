"""Scene quality checks (``python3 -m reelcrew check scene.html``).

Parsing (see :mod:`reelcrew.scene`) rejects scenes that cannot render at
all.  This module catches the next layer: scenes that render fine but
almost certainly are not what their author meant -- a blank gap in the
timeline, an element parked entirely off-canvas, text the built-in font
cannot draw (it would come out as ``?``), an element with opacity 0, a
long static hold with no motion or fade, the same text drawn twice on top
of itself, and similar.

Every finding is an :class:`Issue` with a severity:

- ``error`` -- the rendered video will be wrong (invisible, off-canvas,
  unsupported characters, never on screen for a single frame, ...).
- ``warning`` -- probably a mistake, but sometimes intentional (a blank
  beat, a long static hold, duplicated text, ...).

Exit-code contract (implemented by the CLI): ``0`` when there are no
errors (warnings alone still pass), ``1`` when there is at least one
error -- or, with ``--strict``, at least one warning.  An unparseable
scene file is reported as a single ``invalid-scene`` error, so ``check``
never needs a separate error path.  (Command-line usage errors keep
argparse's usual exit code ``2``.)
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .font import GLYPH_H, GLYPHS, text_width
from .scene import Element, Scene

__all__ = ["Issue", "CheckReport", "check_scene", "STATIC_HOLD_SECONDS",
           "GAP_SECONDS"]

#: A motionless, unfaded element held longer than this earns a warning.
STATIC_HOLD_SECONDS = 5.0
#: Timeline gaps shorter than this are treated as intentional cuts.
GAP_SECONDS = 0.05
#: Below this opacity an element is effectively invisible.
FAINT_OPACITY = 0.05

# A bounding box: (left, top, right, bottom), right/bottom exclusive-ish.
Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class Issue:
    severity: str            # "error" | "warning"
    code: str                # stable machine-readable id, e.g. "off-canvas"
    message: str             # plain-language explanation with the numbers
    element: int | None = None   # 1-based element index, or None (scene)

    def to_dict(self) -> dict:
        return {"severity": self.severity, "code": self.code,
                "element": self.element, "message": self.message}

    def __str__(self) -> str:
        where = f"element {self.element}: " if self.element else ""
        return f"{self.severity} [{self.code}] {where}{self.message}"


@dataclass
class CheckReport:
    issues: list[Issue] = field(default_factory=list)
    scene: Scene | None = None

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def ok(self) -> bool:
        """True when nothing is an error (warnings may still exist)."""
        return not self.errors

    def exit_code(self, strict: bool = False) -> int:
        if self.errors or (strict and self.warnings):
            return 1
        return 0

    def to_dict(self, strict: bool = False) -> dict:
        return {
            "ok": self.exit_code(strict) == 0,
            "strict": strict,
            "errors": len(self.errors),
            "warnings": len(self.warnings),
            "issues": [i.to_dict() for i in self.issues],
            "scene": self.scene.summary() if self.scene else None,
        }


def _box_at(el: Element, x: float, y: float) -> Box:
    if el.kind == "rect":
        return (x, y, x + el.w, y + el.h)
    if el.kind == "circle":
        return (x - el.r, y - el.r, x + el.r, y + el.r)
    # text: same geometry the rasterizer uses (see render._text)
    scale = max(1, round(el.size / GLYPH_H))
    width = text_width(el.text, scale)
    if el.align == "center":
        x -= width / 2
    elif el.align == "right":
        x -= width
    return (x, y, x + width, y + GLYPH_H * scale)


def _swept_box(el: Element) -> Box:
    """Union of the element's box at both ends of its motion.

    Motion is a straight line between the two positions (easing only
    changes the speed along it), so the swept area is the union of the
    start and end boxes.
    """
    start = _box_at(el, el.x, el.y)
    end = _box_at(el, el.x if el.x2 is None else el.x2,
                  el.y if el.y2 is None else el.y2)
    return (min(start[0], end[0]), min(start[1], end[1]),
            max(start[2], end[2]), max(start[3], end[3]))


def _intersects(box: Box, scene: Scene) -> bool:
    return (box[2] > 0 and box[0] < scene.width
            and box[3] > 0 and box[1] < scene.height)


def _overlaps(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _fmt(seconds: float) -> str:
    return f"{seconds:g}s"


def check_scene(scene: Scene) -> CheckReport:
    """Run every QC check over a parsed scene; never raises for content."""
    report = CheckReport(scene=scene)
    add = report.issues.append

    if not scene.elements:
        add(Issue("error", "empty-scene",
                  "the scene has no elements; it would render as a blank "
                  f"{_fmt(scene.duration)} of background"))
        return report

    boxes = [_swept_box(el) for el in scene.elements]
    on_canvas = [_intersects(box, scene) for box in boxes]

    for index, el in enumerate(scene.elements):
        n = index + 1
        span = el.end - el.start

        if not on_canvas[index]:
            left, top, right, bottom = boxes[index]
            add(Issue("error", "off-canvas",
                      f"{el.kind} is entirely outside the "
                      f"{scene.width}x{scene.height} canvas for its whole "
                      f"window (spans x {left:g}..{right:g}, "
                      f"y {top:g}..{bottom:g}); it will never be seen", n))

        if el.opacity == 0:
            add(Issue("error", "invisible-opacity",
                      f"{el.kind} has data-opacity=\"0\", so it is on the "
                      f"timeline ({_fmt(el.start)}..{_fmt(el.end)}) but "
                      "never visible", n))
        elif el.opacity < FAINT_OPACITY:
            add(Issue("warning", "faint-opacity",
                      f"{el.kind} has data-opacity=\"{el.opacity:g}\", "
                      "which is effectively invisible", n))

        if el.color == scene.background and el.opacity > 0:
            add(Issue("warning", "same-as-background",
                      f"{el.kind} colour matches the scene background "
                      f"({'#%02x%02x%02x' % scene.background}); it is only "
                      "visible where it crosses another element", n))

        # A frame is drawn at t = i/fps; if no such instant falls inside
        # [start, end) the element is skipped by every frame.
        first_frame = math.ceil(el.start * scene.fps - 1e-9)
        if first_frame / scene.fps >= el.end - 1e-9:
            add(Issue("error", "never-rendered",
                      f"{el.kind} window {_fmt(el.start)}..{_fmt(el.end)} "
                      f"contains no frame instant at {scene.fps} fps, so "
                      "it never appears; widen the window or move it onto "
                      "a frame boundary", n))

        if el.fade > 0 and 2 * el.fade > span:
            peak = el.opacity * (span / (2 * el.fade)) ** 2
            add(Issue("warning", "fade-too-long",
                      f"data-fade=\"{el.fade:g}\" on a {_fmt(span)} window "
                      "means fade-in and fade-out overlap; opacity peaks "
                      f"at only {peak:.0%} instead of {el.opacity:.0%}", n))

        moves = ((el.x2 is not None and el.x2 != el.x)
                 or (el.y2 is not None and el.y2 != el.y))
        if span > STATIC_HOLD_SECONDS and not moves and el.fade == 0:
            add(Issue("warning", "static-hold",
                      f"{el.kind} is held completely still for "
                      f"{_fmt(span)} ({_fmt(el.start)}..{_fmt(el.end)}) "
                      "with no motion (data-x2/data-y2) and no fade "
                      "(data-fade); long static holds usually read as a "
                      "frozen video", n))

        if el.kind == "text":
            unsupported = sorted({c for c in el.text
                                  if c.upper() not in GLYPHS})
            if unsupported:
                shown = ", ".join(repr(c) for c in unsupported)
                add(Issue("error", "unsupported-characters",
                          f"text {el.text!r} uses character(s) {shown} "
                          "that the built-in font cannot draw; they would "
                          "render as '?' (supported: A-Z, 0-9, space and "
                          "basic punctuation . , ! ? : ; ' \" - _ / ( ) "
                          "+ & % * = > <)", n))
            width = boxes[index][2] - boxes[index][0]
            if width > scene.width:
                add(Issue("warning", "text-overflow",
                          f"text {el.text!r} is about {width:g}px wide at "
                          f"data-size=\"{el.size:g}\", wider than the "
                          f"{scene.width}px canvas; the ends will be "
                          "clipped", n))

    # Identical text drawn over itself at the same time (a classic
    # copy-paste slip): same words (the font is uppercase-only), overlapping
    # windows, overlapping swept boxes.
    texts = [(i, el) for i, el in enumerate(scene.elements)
             if el.kind == "text"]
    for pos, (i, a) in enumerate(texts):
        for j, b in texts[pos + 1:]:
            if a.text.upper() != b.text.upper():
                continue
            if a.start >= b.end or b.start >= a.end:
                continue
            if _overlaps(boxes[i], boxes[j]):
                add(Issue("warning", "duplicate-text-overlap",
                          f"elements {i + 1} and {j + 1} both draw the "
                          f"text {a.text!r} in overlapping places at "
                          f"overlapping times ({_fmt(max(a.start, b.start))}"
                          f"..{_fmt(min(a.end, b.end))}); one of them is "
                          "probably a copy-paste leftover", j + 1))

    # Blank timeline gaps: merge the windows of elements that can actually
    # be seen (some opacity, at least partly on canvas) and report any
    # stretch of the scene they leave uncovered.
    intervals = sorted(
        (el.start, el.end) for i, el in enumerate(scene.elements)
        if el.opacity > 0 and on_canvas[i])
    cursor = 0.0
    for start, end in intervals:
        if start - cursor > GAP_SECONDS:
            add(Issue("warning", "empty-gap",
                      f"nothing is visible from {_fmt(cursor)} to "
                      f"{_fmt(start)} ({_fmt(start - cursor)} of blank "
                      "background)"))
        cursor = max(cursor, end)
    if scene.duration - cursor > GAP_SECONDS:
        add(Issue("warning", "empty-gap",
                  f"nothing is visible from {_fmt(cursor)} to "
                  f"{_fmt(scene.duration)} "
                  f"({_fmt(scene.duration - cursor)} of blank background)"))

    # Errors first, then warnings; element order within each severity.
    report.issues.sort(key=lambda i: (i.severity != "error",
                                      i.element or 0, i.code))
    return report
