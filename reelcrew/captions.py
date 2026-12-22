"""SRT caption burn-in: timed text drawn over the rendered frames.

Captions come from a standard SubRip (``.srt``) file -- numbered cues
with ``HH:MM:SS,mmm --> HH:MM:SS,mmm`` timing lines and one or more
text lines each.  They are burned into the picture during rendering
(not muxed as a subtitle stream), so the MP4 shows them in every
player: white text, centred, on a translucent dark bar, wrapped to
the canvas width, at the bottom of the frame by default (``top`` and
``center`` are the other positions).

Timing is exact to the frame.  Cue times are kept as integer
milliseconds, and a cue is visible on frame ``i`` exactly when
``start <= i / fps < end`` -- computed with integer arithmetic
(``ceil(ms * fps / 1000)``) so a cue starting on a frame boundary
appears on that frame, never one early or late from float rounding.

Everything is validated before any output is written: the file must
exist and parse, cues must be in order and non-overlapping, end after
they start, and finish by the end of the film; size/position/margin
must be sane; and every word must fit the canvas at the chosen size
(long lines wrap, a single over-wide word is an error, not a clip).
Failures are plain errors naming the cue or option.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

from .font import GLYPH_H, GLYPH_W, TRACKING, glyph, text_width

__all__ = ["CaptionCue", "CaptionError", "CaptionTrack", "POSITIONS",
           "draw_captions", "load_captions", "make_caption_track",
           "parse_captions", "parse_srt", "validate_captions",
           "wrap_caption_lines"]

POSITIONS = ("bottom", "top", "center")
_MIN_SIZE, _MAX_SIZE = 7, 200
_BACKGROUND_ALPHA = 0.65
# HH:MM:SS,mmm --> HH:MM:SS,mmm, with any trailing positioning junk
# some tools append after the end time ignored.  A dot is accepted in
# place of the comma, and hours may exceed 99 in long films.
_TIMING = re.compile(
    r"^(\d+):([0-5]\d):([0-5]\d)[,.](\d{3})\s*-->\s*"
    r"(\d+):([0-5]\d):([0-5]\d)[,.](\d{3})(?:\s+.*)?$")
_TAG = re.compile(r"<[^>]+>|\{\\[^}]*\}")


class CaptionError(ValueError):
    """Raised when a caption file or its options are invalid."""


def _ms(hours, minutes, seconds, millis) -> int:
    return ((int(hours) * 60 + int(minutes)) * 60
            + int(seconds)) * 1000 + int(millis)


@dataclass(frozen=True)
class CaptionCue:
    """One timed caption: integer-millisecond window plus text lines."""

    start_ms: int
    end_ms: int
    lines: tuple[str, ...]
    index: int = 0

    @property
    def start(self) -> float:
        return self.start_ms / 1000

    @property
    def end(self) -> float:
        return self.end_ms / 1000

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def frame_range(self, fps: int) -> tuple[int, int]:
        """``[first, last_exclusive)`` frames this cue is visible on.

        Frame ``i`` shows at ``i / fps`` seconds, so the first frame
        at or after the start is ``ceil(start_ms * fps / 1000)`` --
        integer math, exact on frame boundaries.
        """
        def ceil_frame(ms: int) -> int:
            return -(-ms * fps // 1000)
        return ceil_frame(self.start_ms), ceil_frame(self.end_ms)

    def visible_on_frame(self, frame: int, fps: int) -> bool:
        first, last = self.frame_range(fps)
        return first <= frame < last

    def to_dict(self) -> dict:
        return {"index": self.index, "start": self.start,
                "end": self.end, "text": self.text}


@dataclass(frozen=True)
class CaptionTrack:
    """Parsed cues plus how they should sit on the picture.

    ``size`` is the approximate cap height in pixels (``None`` =
    automatic, about a eighteenth of the frame height); the bitmap
    font scales in whole steps, so the drawn height is the nearest
    multiple of 7.  ``margin`` is pixels from the frame edge for
    ``bottom``/``top`` (``None`` = automatic, about 5% of height).
    """

    cues: tuple[CaptionCue, ...]
    path: Path | None = None
    size: float | None = None
    position: str = "bottom"
    margin: float | None = None

    def __post_init__(self):
        if self.path is not None:
            object.__setattr__(self, "path", Path(self.path))
        object.__setattr__(self, "cues", tuple(self.cues))

    def cue_at_frame(self, frame: int, fps: int) -> CaptionCue | None:
        for cue in self.cues:
            if cue.visible_on_frame(frame, fps):
                return cue
        return None

    def cue_at_time(self, t: float, fps: int) -> CaptionCue | None:
        """The cue on the frame shown at time ``t`` seconds."""
        return self.cue_at_frame(math.floor(t * fps), fps)

    def scale_for(self, height: int) -> int:
        """Bitmap-font scale for a canvas ``height`` pixels tall."""
        size = self.size if self.size is not None else height / 18
        return max(1, round(size / GLYPH_H))

    def margin_for(self, height: int) -> int:
        if self.margin is not None:
            return round(self.margin)
        return max(4, round(height * 0.05))

    def to_dict(self) -> dict:
        return {"file": str(self.path) if self.path else None,
                "cues": len(self.cues), "size": self.size,
                "position": self.position, "margin": self.margin}


def parse_srt(text: str) -> tuple[CaptionCue, ...]:
    """Parse SubRip ``text`` into cues (pure, unit-testable).

    Accepts a BOM, CRLF line endings, cues with or without their
    sequence number, and inline markup (``<i>``-style tags and
    ``{\\...}`` overrides), which is stripped -- the built-in font
    has one style.  Raises :class:`CaptionError` naming the cue on
    bad timing, empty text, or out-of-order/overlapping cues.
    """
    if not isinstance(text, str):
        raise CaptionError(
            f"captions must be SRT text, got {type(text).__name__}")
    blocks = re.split(r"\n[ \t]*\n", text.lstrip("\ufeff")
                      .replace("\r\n", "\n").replace("\r", "\n"))
    cues: list[CaptionCue] = []
    for block in blocks:
        lines = [line.strip() for line in block.split("\n")]
        lines = [line for line in lines if line]
        if not lines:
            continue
        where = f"caption cue {len(cues) + 1}"
        if lines[0].isdigit():  # sequence number; timing follows
            lines = lines[1:]
            if not lines:
                raise CaptionError(
                    f"{where}: sequence number with no timing line")
        match = _TIMING.match(lines[0])
        if not match:
            raise CaptionError(
                f"{where}: expected a timing line like "
                f"'00:00:01,000 --> 00:00:02,500', got {lines[0]!r}")
        start_ms = _ms(*match.groups()[:4])
        end_ms = _ms(*match.groups()[4:])
        if end_ms <= start_ms:
            raise CaptionError(
                f"{where}: end ({end_ms / 1000:g}s) must be after "
                f"start ({start_ms / 1000:g}s)")
        text_lines = []
        for line in lines[1:]:
            cleaned = " ".join(_TAG.sub("", line).split())
            if cleaned:
                text_lines.append(cleaned)
        if not text_lines:
            raise CaptionError(f"{where}: no caption text")
        if cues and start_ms < cues[-1].end_ms:
            raise CaptionError(
                f"{where} starts at {start_ms / 1000:g}s before the "
                f"previous cue ends ({cues[-1].end_ms / 1000:g}s); "
                "cues must be in order and not overlap")
        cues.append(CaptionCue(start_ms, end_ms, tuple(text_lines),
                               index=len(cues) + 1))
    if not cues:
        raise CaptionError("no caption cues found; is this an .srt file?")
    return tuple(cues)


def load_captions(path: str | Path, size=None, position="bottom",
                   margin=None) -> CaptionTrack:
    """Read and parse the SRT file at ``path`` into a track."""
    p = Path(path)
    if not p.is_file():
        raise CaptionError(f"caption file not found: {p}")
    if p.stat().st_size == 0:
        raise CaptionError(f"caption file is empty: {p}")
    try:
        # utf-8-sig swallows a BOM; latin-1 fallback keeps old SRT
        # files readable (unsupported characters draw as '?').
        text = p.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        text = p.read_text(encoding="latin-1")
    except OSError as exc:
        raise CaptionError(f"cannot read caption file {p}: {exc}") from exc
    try:
        cues = parse_srt(text)
    except CaptionError as exc:
        raise CaptionError(f"{p.name}: {exc}") from exc
    return CaptionTrack(cues=cues, path=p, size=size,
                        position=position, margin=margin)


def _number(value, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CaptionError(f"{where} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise CaptionError(f"{where} must be a finite number, got {value!r}")
    return number


def validate_captions(track: CaptionTrack, duration: float,
                      width: int | None = None,
                      height: int | None = None,
                      fps: int | None = None) -> CaptionTrack:
    """Check ``track`` against a film; returns it unchanged.

    ``duration`` is the film length in seconds: every cue must end
    by then, so captions timed for a longer cut fail loudly instead
    of silently vanishing.  With ``width``/``height`` the wrapped
    text is also checked to fit the canvas at the chosen size, and
    with ``fps`` each cue must land on at least one frame.
    """
    if not isinstance(track, CaptionTrack):
        raise CaptionError(
            f"captions must be a CaptionTrack, got {type(track).__name__}")
    duration = _number(duration, "film duration")
    if duration <= 0:
        raise CaptionError(f"film duration must be > 0, got {duration}")
    if not track.cues:
        raise CaptionError("captions have no cues")
    if track.position not in POSITIONS:
        raise CaptionError(
            f"caption position must be one of {', '.join(POSITIONS)}, "
            f"got {track.position!r}")
    if track.size is not None:
        size = _number(track.size, "caption size")
        if not _MIN_SIZE <= size <= _MAX_SIZE:
            raise CaptionError(
                f"caption size must be {_MIN_SIZE}..{_MAX_SIZE} pixels, "
                f"got {size:g}")
    if track.margin is not None:
        margin = _number(track.margin, "caption margin")
        if margin < 0:
            raise CaptionError(
                f"caption margin must be >= 0 pixels, got {margin:g}")
        if height is not None and margin >= height / 2:
            raise CaptionError(
                f"caption margin ({margin:g}px) is at least half the "
                f"frame height ({height}px); the caption would sit "
                "past the middle")
    for cue in track.cues:
        if cue.end_ms > round(duration * 1000):
            raise CaptionError(
                f"caption cue {cue.index} ends at {cue.end:g}s, past "
                f"the end of the film ({duration:g}s); retime the "
                "captions or lengthen the film")
        if fps is not None:
            first, last = cue.frame_range(fps)
            if last <= first:
                raise CaptionError(
                    f"caption cue {cue.index} ({cue.start:g}s.."
                    f"{cue.end:g}s) falls between frames at {fps} fps "
                    "and would never appear; lengthen it")
    if width is not None and height is not None:
        scale = track.scale_for(height)
        max_text = width - 2 * track.margin_for(height) - 4 * scale
        if max_text <= 0:
            raise CaptionError(
                f"caption margin/size leaves no room for text on a "
                f"{width}x{height} frame")
        line_h = (GLYPH_H + 2) * scale
        for cue in track.cues:
            wrapped = wrap_caption_lines(cue.lines, max_text, scale)
            if len(wrapped) * line_h > height:
                raise CaptionError(
                    f"caption cue {cue.index} wraps to {len(wrapped)} "
                    f"lines, taller than the {height}px frame at this "
                    "size; use a smaller --caption-size")
    return track


def make_caption_track(path=None, size=None, position=None,
                       margin=None) -> CaptionTrack | None:
    """Build a track from CLI-style options (``None`` = not given).

    Returns ``None`` when no captions were requested at all.  Giving
    a modifier (size/position/margin) without a file is an error, so
    a typo never silently renders without captions.  The file is
    parsed here, so a bad SRT fails before any rendering starts.
    """
    if path is None:
        given = [name for name, value in
                 (("--caption-size", size),
                  ("--caption-position", position),
                  ("--caption-margin", margin)) if value is not None]
        if given:
            raise CaptionError(
                f"{', '.join(given)} given without --captions; "
                "add --captions PATH or drop the option")
        return None
    return load_captions(path, size=size,
                         position=position or "bottom", margin=margin)


_CAPTION_KEYS = {"file", "path", "size", "position", "margin"}


def parse_captions(data, base_dir: str | Path = ".") -> CaptionTrack:
    """Validate a timeline JSON ``"captions"`` object into a track.

    ``file`` (alias ``path``) resolves relative to ``base_dir`` (the
    timeline file's folder), like scene and audio paths.  Film-length
    and canvas checks happen in :func:`validate_captions` once the
    timeline is known.
    """
    if not isinstance(data, dict):
        raise CaptionError(
            'timeline "captions" must be an object like '
            '{"file": "subs.srt", "size": 28, "position": "bottom"}, '
            f"got {type(data).__name__}")
    unknown = sorted(set(data) - _CAPTION_KEYS)
    if unknown:
        raise CaptionError(
            f'timeline "captions": unknown key(s) {", ".join(unknown)} '
            f"(allowed: {', '.join(sorted(_CAPTION_KEYS))})")
    name = data.get("file", data.get("path"))
    if not isinstance(name, str) or not name.strip():
        raise CaptionError(
            'timeline "captions": missing required "file" '
            "(the .srt path)")
    size = data.get("size")
    if size is not None:
        size = _number(size, 'timeline "captions" size')
    margin = data.get("margin")
    if margin is not None:
        margin = _number(margin, 'timeline "captions" margin')
    position = data.get("position", "bottom")
    if not isinstance(position, str):
        raise CaptionError(
            f'timeline "captions" position must be a string, '
            f"got {position!r}")
    track = load_captions(Path(base_dir) / name, size=size,
                          position=position, margin=margin)
    # Option checks now (against a dummy long film); the film-length
    # and canvas checks run again with the real timeline.
    validate_captions(track, duration=track.cues[-1].end)
    return track


def wrap_caption_lines(lines, max_width: int, scale: int) -> list[str]:
    """Word-wrap caption ``lines`` to ``max_width`` pixels.

    Explicit line breaks are kept; a line longer than the canvas
    wraps at word boundaries.  A single word wider than
    ``max_width`` is an error naming the word -- clipping it would
    silently eat caption text.
    """
    wrapped: list[str] = []
    space_w = text_width(" ", scale) + TRACKING * scale
    for line in lines:
        current = ""
        for word in line.split():
            if text_width(word, scale) > max_width:
                raise CaptionError(
                    f"caption word {word!r} is wider than the frame "
                    f"at this size; use a smaller --caption-size")
            if not current:
                current = word
            elif text_width(current, scale) + space_w \
                    + text_width(word, scale) <= max_width:
                current += " " + word
            else:
                wrapped.append(current)
                current = word
        if current:
            wrapped.append(current)
    return wrapped


def draw_captions(frame: bytes, width: int, height: int,
                  track: CaptionTrack, frame_index: int,
                  fps: int) -> bytes:
    """Return ``frame`` (RGB24) with the cue for this frame burned in.

    Pure: the input frame is not modified, and a frame with no cue
    comes back unchanged.  The caption is white centred text on a
    translucent dark bar sized to the wrapped text.
    """
    cue = track.cue_at_frame(frame_index, fps)
    if cue is None:
        return frame
    scale = track.scale_for(height)
    margin = track.margin_for(height)
    pad_x, pad_y = 2 * scale, scale
    max_text = width - 2 * margin - 2 * pad_x
    lines = wrap_caption_lines(cue.lines, max_text, scale)
    line_h = (GLYPH_H + 2) * scale
    text_h = len(lines) * line_h - 2 * scale
    bar_w = max(text_width(line, scale) for line in lines) + 2 * pad_x
    bar_h = text_h + 2 * pad_y
    bar_x = (width - bar_w) // 2
    if track.position == "top":
        bar_y = margin
    elif track.position == "center":
        bar_y = (height - bar_h) // 2
    else:  # bottom
        bar_y = height - margin - bar_h
    out = bytearray(frame)
    # Translucent dark bar behind the text.
    inv = 1.0 - _BACKGROUND_ALPHA
    for yy in range(max(0, bar_y), min(height, bar_y + bar_h)):
        base = (yy * width + max(0, bar_x)) * 3
        for xx in range(max(0, bar_x), min(width, bar_x + bar_w)):
            idx = base + (xx - max(0, bar_x)) * 3
            out[idx] = int(out[idx] * inv)
            out[idx + 1] = int(out[idx + 1] * inv)
            out[idx + 2] = int(out[idx + 2] * inv)
    # White text, each wrapped line centred in the bar.
    for row, line in enumerate(lines):
        cursor = (width - text_width(line, scale)) // 2
        top = bar_y + pad_y + row * line_h
        for char in line:
            for gy, glyph_row in enumerate(glyph(char)):
                for gx, pixel in enumerate(glyph_row):
                    if pixel != "#":
                        continue
                    for sy in range(scale):
                        yy = top + gy * scale + sy
                        if not 0 <= yy < height:
                            continue
                        for sx in range(scale):
                            xx = cursor + gx * scale + sx
                            if 0 <= xx < width:
                                idx = (yy * width + xx) * 3
                                out[idx:idx + 3] = b"\xff\xff\xff"
            cursor += (GLYPH_W + TRACKING) * scale
    return bytes(out)
