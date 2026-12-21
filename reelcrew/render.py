"""Frame rasterizer and ffmpeg MP4 encoder (standard library + ffmpeg)."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .font import GLYPH_H, GLYPH_W, TRACKING, glyph, text_width
from .scene import Element, Scene


class RenderError(RuntimeError):
    pass


@dataclass
class RenderResult:
    output: Path
    frames: int
    width: int
    height: int
    fps: int
    duration: float


def _blend(frame: bytearray, idx: int, color, alpha: float) -> None:
    if alpha >= 1.0:
        frame[idx:idx + 3] = bytes(color)
    elif alpha > 0.0:
        inv = 1.0 - alpha
        frame[idx] = int(frame[idx] * inv + color[0] * alpha)
        frame[idx + 1] = int(frame[idx + 1] * inv + color[1] * alpha)
        frame[idx + 2] = int(frame[idx + 2] * inv + color[2] * alpha)


def _rect(frame, scene, el, x, y, alpha):
    x0, y0 = max(0, round(x)), max(0, round(y))
    x1 = min(scene.width, round(x + el.w))
    y1 = min(scene.height, round(y + el.h))
    if x1 <= x0 or y1 <= y0:
        return
    row = bytes(el.color) * (x1 - x0)
    for yy in range(y0, y1):
        idx = (yy * scene.width + x0) * 3
        if alpha >= 1.0:
            frame[idx:idx + len(row)] = row
        else:
            for xx in range(x0, x1):
                _blend(frame, (yy * scene.width + xx) * 3, el.color, alpha)


def _circle(frame, scene, el, x, y, alpha):
    r = el.r
    x0, x1 = max(0, int(x - r)), min(scene.width - 1, int(x + r))
    y0, y1 = max(0, int(y - r)), min(scene.height - 1, int(y + r))
    for yy in range(y0, y1 + 1):
        dy = yy + 0.5 - y
        for xx in range(x0, x1 + 1):
            dx = xx + 0.5 - x
            if dx * dx + dy * dy <= r * r:
                _blend(frame, (yy * scene.width + xx) * 3, el.color, alpha)


def _text(frame, scene, el, x, y, alpha):
    scale = max(1, round(el.size / GLYPH_H))
    width = text_width(el.text, scale)
    if el.align == "center":
        x -= width / 2
    elif el.align == "right":
        x -= width
    cursor = round(x)
    top = round(y)
    for char in el.text:
        rows = glyph(char)
        for gy, row in enumerate(rows):
            for gx, pixel in enumerate(row):
                if pixel != "#":
                    continue
                for sy in range(scale):
                    yy = top + gy * scale + sy
                    if not 0 <= yy < scene.height:
                        continue
                    for sx in range(scale):
                        xx = cursor + gx * scale + sx
                        if 0 <= xx < scene.width:
                            _blend(frame, (yy * scene.width + xx) * 3,
                                   el.color, alpha)
        cursor += (GLYPH_W + TRACKING) * scale


_DRAW = {"rect": _rect, "circle": _circle, "text": _text}


def render_frame(scene: Scene, t: float) -> bytes:
    """One RGB24 frame at time ``t`` seconds (pure, unit-testable)."""
    frame = bytearray(bytes(scene.background) * (scene.width * scene.height))
    for el in scene.elements_at(t):
        alpha = el.opacity_at(t)
        if alpha <= 0:
            continue
        x, y = el.position_at(t)
        _DRAW[el.kind](frame, scene, el, x, y, alpha)
    return bytes(frame)


def encode_frames(width: int, height: int, fps: int, frame_count: int,
                  frame_at, output: str | Path,
                  duration: float | None = None) -> RenderResult:
    """Encode ``frame_count`` RGB24 frames from ``frame_at(i)`` to MP4.

    Shared by single-scene rendering and multi-scene timelines so both
    go through the exact same ffmpeg pipe.  ``duration`` only sets the
    reported length; it defaults to ``frame_count / fps``.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RenderError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to encode MP4")
    out = Path(output)
    if out.is_dir():
        raise RenderError(f"output path is a directory: {out}")
    if out.parent and not out.parent.exists():
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RenderError(
                f"cannot create output folder {out.parent}: {exc}") from exc
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{width}x{height}", "-r", str(fps),
        "-i", "-", "-an",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-movflags", "+faststart", str(out),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        assert proc.stdin is not None
        for i in range(frame_count):
            proc.stdin.write(frame_at(i))
        proc.stdin.close()
    except (BrokenPipeError, OSError) as exc:
        proc.kill()
        raise RenderError(f"ffmpeg pipe failed: {exc}") from exc
    stderr = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
    if proc.stderr:
        proc.stderr.close()
    if proc.wait() != 0:
        raise RenderError(f"ffmpeg failed: {stderr.strip() or 'unknown error'}")
    if not out.is_file() or out.stat().st_size == 0:
        raise RenderError(f"ffmpeg produced no output at {out}")
    return RenderResult(out, frame_count, width, height, fps,
                        frame_count / fps if duration is None else duration)


def render(scene: Scene, output: str | Path) -> RenderResult:
    return encode_frames(
        scene.width, scene.height, scene.fps, scene.frame_count,
        lambda i: render_frame(scene, i / scene.fps),
        output, duration=scene.duration)
