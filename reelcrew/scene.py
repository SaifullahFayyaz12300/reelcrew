"""Scene parsing and validation for reelcrew.

A scene is a small, original HTML format: one ``<section class="scene">``
element describes the canvas, and its child elements describe timed shapes
and text.  Everything the renderer needs lives in ``data-*`` attributes, so
a scene file is readable, diffable, and needs no JavaScript to render.

Example::

    <section class="scene" data-width="640" data-height="360" data-fps="24"
             data-duration="3" data-background="#10131a">
      <div data-kind="rect" data-start="0" data-end="3"
           data-x="40" data-y="260" data-w="560" data-h="8"
           data-color="#f2c14e"></div>
      <h1 data-kind="text" data-start="0.2" data-end="3"
          data-x="320" data-y="140" data-size="56" data-align="center"
          data-color="#ffffff">HELLO</h1>
    </section>

Element kinds: ``rect`` (data-w/data-h), ``circle`` (data-r, x/y is the
centre) and ``text`` (inner text or data-text, data-size is the approximate
cap height in pixels, data-align left|center|right anchors at data-x).

Optional per-element attributes: ``data-x2``/``data-y2`` (end position for
linear motion), ``data-easing`` (linear|ease-in|ease-out|ease-in-out),
``data-opacity`` (0-1) and ``data-fade`` (fade in/out length in seconds).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

__all__ = ["Scene", "Element", "SceneError", "parse_scene", "load_scene",
           "parse_color"]

KINDS = ("rect", "circle", "text")
EASINGS = ("linear", "ease-in", "ease-out", "ease-in-out")
ALIGNS = ("left", "center", "right")

_NAMED = {
    "black": (0, 0, 0), "white": (255, 255, 255), "red": (220, 40, 40),
    "green": (40, 180, 80), "blue": (50, 110, 230), "yellow": (240, 200, 60),
    "orange": (240, 130, 40), "grey": (140, 140, 140), "gray": (140, 140, 140),
}
_HEX = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


class SceneError(ValueError):
    """Raised when a scene file is missing or has invalid values."""


def parse_color(value: str, where: str = "color") -> tuple[int, int, int]:
    text = (value or "").strip().lower()
    if text in _NAMED:
        return _NAMED[text]
    if not _HEX.match(text):
        raise SceneError(
            f"{where}: {value!r} is not a colour (use #rgb, #rrggbb or a "
            f"basic name like white/black/red)")
    digits = text[1:]
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    return tuple(int(digits[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


@dataclass
class Element:
    kind: str
    start: float
    end: float
    x: float
    y: float
    color: tuple[int, int, int] = (255, 255, 255)
    w: float = 0.0
    h: float = 0.0
    r: float = 0.0
    text: str = ""
    size: float = 32.0
    align: str = "left"
    x2: float | None = None
    y2: float | None = None
    easing: str = "linear"
    opacity: float = 1.0
    fade: float = 0.0

    def visible_at(self, t: float) -> bool:
        return self.start <= t < self.end

    def progress_at(self, t: float) -> float:
        """Eased 0..1 progress through the element's own time window."""
        span = self.end - self.start
        p = 0.0 if span <= 0 else min(1.0, max(0.0, (t - self.start) / span))
        if self.easing == "ease-in":
            return p * p
        if self.easing == "ease-out":
            return 1.0 - (1.0 - p) ** 2
        if self.easing == "ease-in-out":
            return p * p * (3.0 - 2.0 * p)
        return p

    def position_at(self, t: float) -> tuple[float, float]:
        p = self.progress_at(t)
        x = self.x if self.x2 is None else self.x + (self.x2 - self.x) * p
        y = self.y if self.y2 is None else self.y + (self.y2 - self.y) * p
        return x, y

    def opacity_at(self, t: float) -> float:
        alpha = self.opacity
        if self.fade > 0:
            alpha *= min(1.0, max(0.0, (t - self.start) / self.fade))
            alpha *= min(1.0, max(0.0, (self.end - t) / self.fade))
        return alpha


@dataclass
class Scene:
    width: int
    height: int
    fps: int
    duration: float
    background: tuple[int, int, int] = (0, 0, 0)
    elements: list[Element] = field(default_factory=list)

    @property
    def frame_count(self) -> int:
        return max(1, round(self.duration * self.fps))

    def elements_at(self, t: float) -> list[Element]:
        return [e for e in self.elements if e.visible_at(t)]

    def summary(self) -> dict:
        return {
            "width": self.width, "height": self.height, "fps": self.fps,
            "duration": self.duration, "frames": self.frame_count,
            "background": "#%02x%02x%02x" % self.background,
            "elements": [
                {"kind": e.kind, "start": e.start, "end": e.end,
                 **({"text": e.text} if e.kind == "text" else {})}
                for e in self.elements],
        }


def _num(attrs: dict, name: str, where: str, default=None) -> float:
    raw = attrs.get(name)
    if raw is None or raw == "":
        if default is not None:
            return float(default)
        raise SceneError(f"{where}: missing required {name}")
    try:
        return float(raw)
    except ValueError:
        raise SceneError(f"{where}: {name}={raw!r} is not a number") from None


class _Parser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.scene_attrs: dict | None = None
        self.raw_elements: list[tuple[dict, str]] = []
        self._depth = 0
        self._open: list[tuple[str, dict, list[str]]] = []

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        classes = (attr.get("class") or "").split()
        if self.scene_attrs is None:
            if tag == "section" and "scene" in classes:
                self.scene_attrs = attr
                self._depth = 1
            return
        if self._depth >= 1:
            self._depth += 1
            if "data-kind" in attr:
                self._open.append((tag, attr, []))

    def handle_endtag(self, tag):
        if self.scene_attrs is None or self._depth == 0:
            return
        # Close the innermost tracked element, if any is open at this level.
        if self._open and self._open[-1][0] == tag:
            _, attr, chunks = self._open.pop()
            self.raw_elements.append((attr, "".join(chunks).strip()))
        self._depth -= 1

    def handle_data(self, data):
        if self._open:
            self._open[-1][2].append(data)


def _element(attrs: dict, inner_text: str, index: int, duration: float) -> Element:
    where = f"element {index + 1}"
    kind = (attrs.get("data-kind") or "").strip().lower()
    if kind not in KINDS:
        raise SceneError(
            f"{where}: data-kind={kind!r} is not one of {', '.join(KINDS)}")
    start = _num(attrs, "data-start", where, default=0.0)
    end = _num(attrs, "data-end", where, default=duration)
    if start < 0:
        raise SceneError(f"{where}: data-start must be >= 0, got {start}")
    if end <= start:
        raise SceneError(
            f"{where}: data-end ({end}) must be after data-start ({start})")
    if end > duration + 1e-9:
        raise SceneError(
            f"{where}: data-end ({end}) is past the scene duration ({duration})")
    easing = (attrs.get("data-easing") or "linear").strip().lower()
    if easing not in EASINGS:
        raise SceneError(
            f"{where}: data-easing={easing!r} is not one of {', '.join(EASINGS)}")
    align = (attrs.get("data-align") or "left").strip().lower()
    if align not in ALIGNS:
        raise SceneError(
            f"{where}: data-align={align!r} is not one of {', '.join(ALIGNS)}")
    opacity = _num(attrs, "data-opacity", where, default=1.0)
    if not 0.0 <= opacity <= 1.0:
        raise SceneError(f"{where}: data-opacity must be 0..1, got {opacity}")
    fade = _num(attrs, "data-fade", where, default=0.0)
    if fade < 0:
        raise SceneError(f"{where}: data-fade must be >= 0, got {fade}")

    el = Element(
        kind=kind, start=start, end=end,
        x=_num(attrs, "data-x", where, default=0.0),
        y=_num(attrs, "data-y", where, default=0.0),
        color=parse_color(attrs.get("data-color") or "#ffffff", where),
        easing=easing, align=align, opacity=opacity, fade=fade,
        x2=_num(attrs, "data-x2", where) if "data-x2" in attrs else None,
        y2=_num(attrs, "data-y2", where) if "data-y2" in attrs else None,
    )
    if kind == "rect":
        el.w = _num(attrs, "data-w", where)
        el.h = _num(attrs, "data-h", where)
        if el.w <= 0 or el.h <= 0:
            raise SceneError(f"{where}: data-w and data-h must be > 0")
    elif kind == "circle":
        el.r = _num(attrs, "data-r", where)
        if el.r <= 0:
            raise SceneError(f"{where}: data-r must be > 0")
    else:  # text
        el.text = (attrs.get("data-text") or inner_text).strip()
        if not el.text:
            raise SceneError(f"{where}: text element has no text")
        el.size = _num(attrs, "data-size", where, default=32.0)
        if el.size <= 0:
            raise SceneError(f"{where}: data-size must be > 0")
    return el


def parse_scene(html_text: str) -> Scene:
    parser = _Parser()
    parser.feed(html_text)
    parser.close()
    # Elements left open by malformed HTML still count, in document order
    # as far as possible.
    for _tag, attr, chunks in parser._open:
        parser.raw_elements.append((attr, "".join(chunks).strip()))
    if parser.scene_attrs is None:
        raise SceneError(
            'no <section class="scene"> found in the scene file')
    attrs = parser.scene_attrs
    width = int(_num(attrs, "data-width", "scene"))
    height = int(_num(attrs, "data-height", "scene"))
    fps = int(_num(attrs, "data-fps", "scene", default=24))
    duration = _num(attrs, "data-duration", "scene")
    for name, value, lo, hi in (("data-width", width, 16, 3840),
                                ("data-height", height, 16, 2160),
                                ("data-fps", fps, 1, 60)):
        if not lo <= value <= hi:
            raise SceneError(f"scene: {name} must be {lo}..{hi}, got {value}")
    if width % 2 or height % 2:
        raise SceneError(
            "scene: data-width and data-height must be even (H.264 "
            f"yuv420p), got {width}x{height}")
    if not 0 < duration <= 600:
        raise SceneError(f"scene: data-duration must be 0..600, got {duration}")
    scene = Scene(
        width=width, height=height, fps=fps, duration=duration,
        background=parse_color(attrs.get("data-background") or "#000000",
                               "scene background"))
    scene.elements = [
        _element(a, text, i, duration)
        for i, (a, text) in enumerate(parser.raw_elements)]
    return scene


def load_scene(path: str | Path) -> Scene:
    p = Path(path)
    if not p.is_file():
        raise SceneError(f"scene file not found: {p}")
    return parse_scene(p.read_text(encoding="utf-8"))
