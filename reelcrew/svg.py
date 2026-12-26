"""Animated SVG export: a scene as one scalable vector file.

The raster previews (GIF, WebP, APNG, AVIF) bake a scene into
pixels at one size.  An SVG keeps the scene as shapes and text, so
it stays sharp at any size, weighs almost nothing next to a raster
preview, and plays inline in a browser or a README with no
JavaScript and no ffmpeg: each element carries SMIL animations for
its opacity (its timed window and fades) and its motion.

Fidelity rules, kept faithful to the rasterizer:

- Elements draw in document order over the scene background
  (``--transparent`` omits the background rect, for compositing
  over a page).  Fully transparent elements (``data-opacity="0"``)
  are skipped and counted, as in the other exports.
- Opacity follows the element window exactly: invisible before
  ``data-start`` and from ``data-end`` on, ``data-opacity`` inside,
  with linear ``data-fade`` ramps at both ends (sampled finely
  when the two ramps overlap and the product curve bends).  The
  hard cuts at the window edges are 1ms ramps, invisible in
  practice and legal SMIL (keyTimes must strictly increase).
- Motion is a translate from the start position to
  ``data-x2``/``data-y2`` with the scene easing reproduced exactly
  as a SMIL spline: the quadratic ease-in/ease-out and the
  smoothstep ease-in-out are all cubic Beziers with control
  x-coordinates 1/3 and 2/3, so no sampling is needed.
- ``loop`` matches the other previews: 0 (the default) loops
  forever, N loops N more times after the first play and then
  freezes on the final frame.  ``--at SECONDS`` instead exports a
  static snapshot of one instant (elements visible then, at their
  positions and opacities then), a vector poster.
- Text is real SVG text (system sans-serif, bold) anchored like
  the rasterizer (left/center/right at ``data-x``, top at
  ``data-y``) and stretched with ``textLength`` to the bitmap
  renderer's exact width, so layout matches the MP4 even though
  the letterforms are the viewer's font.  Explicit line breaks
  become stacked lines.  If SMIL is unsupported the file still
  shows the first frame (the base opacity/position of every
  element), never a blank page.

Everything is validated before any output is touched, and a file
export writes a temporary file beside the target that is moved
into place only on success, so a failed export never leaves a
partial file behind and never clobbers a previous one.  With no
output path the SVG text is returned for printing to stdout.
"""

from __future__ import annotations

import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape

from .font import GLYPH_H, text_width
from .scene import Scene

__all__ = ["SvgError", "SvgPlan", "SvgResult", "svg_plan",
           "build_svg", "export_svg",
           "MIN_WIDTH", "MAX_WIDTH", "MAX_LOOP", "MAX_TITLE"]

MIN_WIDTH = 16
MAX_WIDTH = 3840          # scene width ceiling; may upscale
MAX_LOOP = 65535          # same ceiling as the other previews
MAX_TITLE = 200
DEFAULT_TITLE = "reelcrew scene"
# Hard opacity cuts become ramps this long (seconds).
_CUT = 0.001
# Sample count across an element whose fade ramps overlap.
_FADE_SAMPLES = 16
# Exact SMIL splines for the scene easings (see module docstring).
_SPLINES = {
    "linear": "0 0 1 1",
    "ease-in": "0.333333 0 0.666667 0.333333",
    "ease-out": "0.333333 0.666667 0.666667 1",
    "ease-in-out": "0.333333 0 0.666667 1",
}
_ANCHORS = {"left": "start", "center": "middle", "right": "end"}


class SvgError(ValueError):
    """Raised when SVG options are invalid or export fails."""


@dataclass(frozen=True)
class SvgPlan:
    """Validated SVG export settings (see :func:`svg_plan`)."""

    width: int                # output width in px (viewBox is native)
    height: int               # output height, aspect ratio kept
    duration: float           # scene duration, seconds
    loop: int = 0             # 0 = forever; N = N extra plays
    at: float | None = None   # static snapshot instant, or None
    transparent: bool = False
    title: str = DEFAULT_TITLE
    elements: int = 0         # timed elements in the scene
    skipped_invisible: int = 0

    @property
    def animated(self) -> bool:
        return self.at is None

    def to_dict(self) -> dict:
        return {"width": self.width, "height": self.height,
                "duration": self.duration, "loop": self.loop,
                "at": self.at, "animated": self.animated,
                "transparent": self.transparent, "title": self.title,
                "elements": self.elements,
                "skipped_invisible": self.skipped_invisible}


@dataclass
class SvgResult:
    """A finished SVG export (``output`` None = stdout text)."""

    output: Path | None
    content: str              # the exact exported SVG text
    width: int
    height: int
    duration: float
    loop: int = 0
    at: float | None = None
    transparent: bool = False
    title: str = DEFAULT_TITLE
    elements: int = 0
    skipped_invisible: int = 0
    size_bytes: int | None = None   # None when nothing was written

    @property
    def animated(self) -> bool:
        return self.at is None

    def to_dict(self) -> dict:
        return {"ok": True,
                "output": str(self.output) if self.output else None,
                "format": "svg", "width": self.width,
                "height": self.height, "duration": self.duration,
                "loop": self.loop, "at": self.at,
                "animated": self.animated,
                "transparent": self.transparent, "title": self.title,
                "elements": self.elements,
                "skipped_invisible": self.skipped_invisible,
                "size_bytes": self.size_bytes}


def _check_int(name: str, value, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SvgError(f"{name} must be an integer, got {value!r}")
    if not lo <= value <= hi:
        raise SvgError(f"{name} must be {lo}..{hi}, got {value}")
    return value


def svg_plan(scene: Scene, width: int | None = None, loop: int = 0,
             at: float | None = None, transparent: bool = False,
             title: str | None = None) -> SvgPlan:
    """Validate SVG options against ``scene`` (pure, writes nothing)."""
    if not isinstance(scene, Scene):
        raise SvgError(
            f"scene must be a Scene, got {type(scene).__name__}")
    if not scene.duration > 0:
        raise SvgError(
            f"scene duration must be > 0, got {scene.duration}")
    if width is None:
        out_width, out_height = scene.width, scene.height
    else:
        out_width = _check_int("width", width, MIN_WIDTH, MAX_WIDTH)
        out_height = max(1, round(out_width * scene.height
                                  / scene.width))
    loop = _check_int("loop", loop, 0, MAX_LOOP)
    if at is not None:
        if isinstance(at, bool) or not isinstance(at, (int, float)):
            raise SvgError(f"at must be a number, got {at!r}")
        at = float(at)
        if not math.isfinite(at) or not 0 <= at < scene.duration:
            raise SvgError(
                f"at must be 0 <= seconds < {scene.duration:g} "
                f"(the scene duration), got {at:g}")
        if loop:
            raise SvgError(
                "loop does not apply to a static --at snapshot; "
                "drop --loop or drop --at")
    if not isinstance(transparent, bool):
        raise SvgError(
            f"transparent must be True or False, got {transparent!r}")
    if title is None:
        title = DEFAULT_TITLE
    if not isinstance(title, str):
        raise SvgError(f"title must be text, got {title!r}")
    title = " ".join(title.split())
    if not title:
        raise SvgError("title must not be empty")
    if len(title) > MAX_TITLE:
        raise SvgError(
            f"title must be at most {MAX_TITLE} characters, "
            f"got {len(title)}")
    skipped = sum(1 for e in scene.elements if e.opacity <= 0)
    return SvgPlan(width=out_width, height=out_height,
                   duration=scene.duration, loop=loop, at=at,
                   transparent=transparent, title=title,
                   elements=len(scene.elements),
                   skipped_invisible=skipped)


def _num(value: float) -> str:
    """Compact number: at most 4 decimals, no trailing zeros."""
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _colour(rgb) -> str:
    return "#%02x%02x%02x" % rgb


def _clean(text: str) -> str:
    """Drop characters XML 1.0 cannot carry (keep tab/newline)."""
    return "".join(c for c in text
                   if c in "\t\n" or ord(c) >= 0x20 and ord(c) != 0x7F)


def _shape(element, x: float, y: float) -> str:
    fill = _colour(element.color)
    if element.kind == "rect":
        return (f'<rect x="{_num(x)}" y="{_num(y)}" '
                f'width="{_num(element.w)}" '
                f'height="{_num(element.h)}" fill="{fill}"/>')
    if element.kind == "circle":
        return (f'<circle cx="{_num(x)}" cy="{_num(y)}" '
                f'r="{_num(element.r)}" fill="{fill}"/>')
    # text: real SVG text, bitmap-renderer width via textLength
    scale = max(1, round(element.size / GLYPH_H))
    anchor = _ANCHORS[element.align]
    lines = _clean(element.text).split("\n")
    tspans = []
    for i, line in enumerate(lines):
        dy = "0" if i == 0 else _num(element.size * 1.2)
        length = text_width(line, scale)
        length_attr = (f' textLength="{length}" '
                       f'lengthAdjust="spacingAndGlyphs"'
                       if length else "")
        tspans.append(
            f'<tspan x="{_num(x)}" dy="{dy}"{length_attr}>'
            f'{_xml_escape(line)}</tspan>')
    return (f'<text x="{_num(x)}" y="{_num(y)}" fill="{fill}" '
            f'font-family="sans-serif" font-weight="bold" '
            f'font-size="{_num(element.size)}" '
            f'text-anchor="{anchor}" dominant-baseline="hanging">'
            + "".join(tspans) + "</text>")


def _opacity_points(element, duration: float):
    """(time, opacity) breakpoints over the whole scene timeline."""
    start, end, fade = element.start, element.end, element.fade
    span = end - start
    cut = min(_CUT, span / 4)
    points = [(0.0, element.opacity_at(0.0) if start == 0 else 0.0)]
    if start > 0:
        points.append((max(0.0, start - cut), 0.0))
        points.append((start, element.opacity_at(start)))
    if fade > 0 and fade * 2 > span:
        # Overlapping ramps: the product curve bends, so sample it.
        for i in range(1, _FADE_SAMPLES):
            t = start + span * i / _FADE_SAMPLES
            points.append((t, element.opacity_at(t)))
    elif fade > 0:
        points.append((start + fade, element.opacity))
        points.append((end - fade, element.opacity))
    if end < duration:
        points.append((end, element.opacity_at(end)
                       if fade == 0 else 0.0))
        points.append((min(duration, end + cut), 0.0))
    points.append((duration, element.opacity_at(duration)
                   if end >= duration else 0.0))
    # Strictly increasing times only (SMIL keyTimes rule); a later
    # point at the same instant wins.
    cleaned = []
    for t, value in points:
        t = min(max(t, 0.0), duration)
        if cleaned and t <= cleaned[-1][0] + 1e-9:
            if t >= cleaned[-1][0] - 1e-9 and cleaned[-1][0] > 0:
                cleaned[-1] = (cleaned[-1][0], value)
            continue
        cleaned.append((t, value))
    if cleaned[-1][0] < duration:
        cleaned.append((duration, cleaned[-1][1]))
    return cleaned


def _animations(element, plan: SvgPlan) -> str:
    """SMIL opacity + motion animations for one element."""
    duration = plan.duration
    repeat = ("indefinite" if plan.loop == 0
              else str(plan.loop + 1))
    fill = "" if plan.loop == 0 else ' fill="freeze"'
    points = _opacity_points(element, duration)
    values = ";".join(_num(v) for _t, v in points)
    key_times = ";".join(_num(t / duration) for t, _v in points)
    parts = [f'<animate attributeName="opacity" values="{values}" '
             f'keyTimes="{key_times}" calcMode="linear" '
             f'dur="{_num(duration)}s" repeatCount="{repeat}"{fill}/>']
    dx = (element.x if element.x2 is None else element.x2) - element.x
    dy = (element.y if element.y2 is None else element.y2) - element.y
    if dx or dy:
        start_frac = element.start / duration
        end_frac = element.end / duration
        stops = [(0.0, 0.0, 0.0, None)]
        if start_frac > 0:
            stops.append((start_frac, 0.0, 0.0, "linear"))
        stops.append((end_frac, dx, dy, element.easing))
        if end_frac < 1:
            stops.append((1.0, dx, dy, "linear"))
        m_values = ";".join(f"{_num(x)} {_num(y)}"
                            for _f, x, y, _e in stops)
        m_times = ";".join(_num(f) for f, _x, _y, _e in stops)
        splines = ";".join(_SPLINES[e] for _f, _x, _y, e in stops[1:])
        parts.append(
            f'<animateTransform attributeName="transform" '
            f'type="translate" values="{m_values}" '
            f'keyTimes="{m_times}" calcMode="spline" '
            f'keySplines="{splines}" dur="{_num(duration)}s" '
            f'repeatCount="{repeat}"{fill}/>')
    return "".join(parts)


def build_svg(scene: Scene, width: int | None = None, loop: int = 0,
              at: float | None = None, transparent: bool = False,
              title: str | None = None) -> str:
    """Render ``scene`` as SVG text (pure, writes nothing)."""
    plan = svg_plan(scene, width=width, loop=loop, at=at,
                    transparent=transparent, title=title)
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'viewBox="0 0 {scene.width} {scene.height}" '
        f'width="{plan.width}" height="{plan.height}" role="img" '
        f'aria-label="{_xml_escape(plan.title, {chr(34): "&quot;"})}">',
        f"<title>{_xml_escape(plan.title)}</title>",
    ]
    if not plan.transparent:
        lines.append(
            f'<rect x="0" y="0" width="{scene.width}" '
            f'height="{scene.height}" '
            f'fill="{_colour(scene.background)}"/>')
    for element in scene.elements:
        if element.opacity <= 0:
            continue
        if plan.at is not None:
            if not element.visible_at(plan.at):
                continue
            alpha = element.opacity_at(plan.at)
            if alpha <= 0:
                continue
            x, y = element.position_at(plan.at)
            lines.append(
                f'<g opacity="{_num(alpha)}">'
                f'{_shape(element, x, y)}</g>')
        else:
            # Base opacity is the first frame, so a viewer without
            # SMIL still shows the scene's opening, not a blank.
            base = (element.opacity_at(0.0)
                    if element.start == 0 else 0.0)
            lines.append(
                f'<g opacity="{_num(base)}">'
                f'{_shape(element, element.x, element.y)}'
                f'{_animations(element, plan)}</g>')
    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def export_svg(scene: Scene, output: str | Path | None = None,
               width: int | None = None, loop: int = 0,
               at: float | None = None, transparent: bool = False,
               title: str | None = None) -> SvgResult:
    """Export ``scene`` as an animated (or static ``at``) SVG.

    Options are validated and the SVG built before any output is
    touched; a file export (which must end in ``.svg``) writes a
    temporary file beside the target and moves it into place only
    on success.  With ``output`` None the SVG text is returned in
    the result for printing to stdout.
    """
    plan = svg_plan(scene, width=width, loop=loop, at=at,
                    transparent=transparent, title=title)
    if output is not None and Path(output).suffix.lower() != ".svg":
        raise SvgError(
            f"SVG output must end in .svg, got {Path(output).name!r}")
    content = build_svg(scene, width=width, loop=loop, at=at,
                        transparent=transparent, title=title)
    result = SvgResult(
        output=None, content=content, width=plan.width,
        height=plan.height, duration=plan.duration, loop=plan.loop,
        at=plan.at, transparent=plan.transparent, title=plan.title,
        elements=plan.elements,
        skipped_invisible=plan.skipped_invisible)
    if output is None:
        return result
    out = Path(output)
    if out.is_dir():
        raise SvgError(f"output path is a directory: {out}")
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
        raise SvgError(f"cannot write SVG to {out}: {exc}") from exc
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    result.output = out
    result.size_bytes = out.stat().st_size
    return result
