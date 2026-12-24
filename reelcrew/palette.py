"""Colour palette extraction for a reelcrew scene.

``palette scene.html`` lists every colour the scene actually uses --
background first, then element colours ranked by how long they are on
screen -- with each colour's roles (background/text/shape), element
count, opacity-weighted screen seconds, relative luminance, and WCAG
contrast ratio against the background, so low-contrast text is easy
to spot before rendering. Output is plain text, JSON, or CSS custom
properties (``--reelcrew-1`` ... plus ``--reelcrew-background``).
Fully transparent elements contribute nothing and are counted as
skipped. No ffmpeg, no network.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .scene import Scene

__all__ = ["PaletteError", "PaletteEntry", "PaletteResult",
           "build_palette", "format_palette", "export_palette",
           "contrast_ratio", "relative_luminance", "FORMATS"]

FORMATS = ("text", "json", "css")


class PaletteError(ValueError):
    """Raised when a palette cannot be built or written."""


def _hex(rgb: tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % rgb


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    def channel(value: int) -> float:
        c = value / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(v) for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a: tuple[int, int, int],
                   b: tuple[int, int, int]) -> float:
    la, lb = relative_luminance(a), relative_luminance(b)
    lighter, darker = max(la, lb), min(la, lb)
    return (lighter + 0.05) / (darker + 0.05)


@dataclass
class PaletteEntry:
    color: tuple[int, int, int]
    roles: list[str] = field(default_factory=list)
    elements: int = 0
    screen_seconds: float = 0.0

    @property
    def hex(self) -> str:
        return _hex(self.color)

    def to_dict(self, background: tuple[int, int, int]) -> dict:
        return {
            "color": self.hex,
            "rgb": list(self.color),
            "roles": list(self.roles),
            "elements": self.elements,
            "screen_seconds": round(self.screen_seconds, 3),
            "luminance": round(relative_luminance(self.color), 4),
            "contrast_vs_background": round(
                contrast_ratio(self.color, background), 2),
        }


@dataclass
class PaletteResult:
    background: tuple[int, int, int]
    entries: list[PaletteEntry]
    skipped_invisible: int = 0
    format: str = "text"
    output: str | None = None
    content: str = ""
    size_bytes: int = 0

    @property
    def low_contrast_text(self) -> list[PaletteEntry]:
        """Text colours under the WCAG AA 4.5:1 line vs background."""
        return [e for e in self.entries if "text" in e.roles
                and e.color != self.background
                and contrast_ratio(e.color, self.background) < 4.5]

    def to_dict(self) -> dict:
        return {
            "ok": True,
            "format": self.format,
            "output": self.output,
            "background": _hex(self.background),
            "colors": [e.to_dict(self.background) for e in self.entries],
            "skipped_invisible": self.skipped_invisible,
            "low_contrast_text": [e.hex for e in self.low_contrast_text],
            "size_bytes": self.size_bytes,
        }


def build_palette(scene: Scene) -> PaletteResult:
    entries: dict[tuple[int, int, int], PaletteEntry] = {}

    def entry(color: tuple[int, int, int]) -> PaletteEntry:
        if color not in entries:
            entries[color] = PaletteEntry(color=color)
        return entries[color]

    background = entry(scene.background)
    background.roles.append("background")
    background.screen_seconds += scene.duration

    skipped = 0
    for element in scene.elements:
        if element.opacity <= 0:
            skipped += 1
            continue
        item = entry(element.color)
        role = "text" if element.kind == "text" else "shape"
        if role not in item.roles:
            item.roles.append(role)
        item.elements += 1
        item.screen_seconds += (element.end - element.start) * element.opacity

    ordered = sorted(
        entries.values(),
        key=lambda e: (e.color != scene.background,
                       -e.screen_seconds, e.hex))
    return PaletteResult(background=scene.background, entries=ordered,
                         skipped_invisible=skipped)


def format_palette(result: PaletteResult, format: str = "text") -> str:
    if format not in FORMATS:
        raise PaletteError(
            f"unknown palette format {format!r} (use {', '.join(FORMATS)})")
    if format == "json":
        payload = result.to_dict()
        payload.pop("output", None)
        payload.pop("size_bytes", None)
        payload["format"] = "json"
        return json.dumps(payload, indent=2) + "\n"
    if format == "css":
        lines = [":root {"]
        for index, item in enumerate(result.entries, 1):
            name = ("background" if item.color == result.background
                    else str(index))
            lines.append(f"  --reelcrew-{name}: {item.hex};"
                         f" /* {', '.join(item.roles)} */")
        lines.append("}")
        return "\n".join(lines) + "\n"
    lines = [f"palette: {len(result.entries)} colour(s), "
             f"background {_hex(result.background)}"]
    for item in result.entries:
        ratio = contrast_ratio(item.color, result.background)
        warn = ("  LOW CONTRAST TEXT (<4.5:1)"
                if item in result.low_contrast_text else "")
        lines.append(
            f"{item.hex}  {','.join(item.roles):<16} "
            f"{item.elements} element(s)  "
            f"{item.screen_seconds:.2f}s on screen  "
            f"contrast {ratio:.2f}:1{warn}")
    if result.skipped_invisible:
        lines.append(f"({result.skipped_invisible} fully transparent "
                     f"element(s) skipped)")
    return "\n".join(lines) + "\n"


def export_palette(scene: Scene, output: str | None = None,
                   format: str = "text") -> PaletteResult:
    if format not in FORMATS:
        raise PaletteError(
            f"unknown palette format {format!r} (use {', '.join(FORMATS)})")
    result = build_palette(scene)
    result.format = format
    result.content = format_palette(result, format)
    result.size_bytes = len(result.content.encode("utf-8"))
    if output is None:
        return result
    path = Path(output)
    if path.parent and not path.parent.exists():
        raise PaletteError(f"output directory does not exist: {path.parent}")
    fd, tmp = tempfile.mkstemp(dir=str(path.parent or "."),
                               prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(result.content)
        os.replace(tmp, path)
    except OSError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise PaletteError(f"could not write {output}: {exc}") from exc
    result.output = str(path)
    return result
