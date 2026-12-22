"""Multi-scene timelines: join HTML scenes into one MP4.

A timeline is a small JSON file listing scene files in play order.
Scene paths are resolved relative to the timeline file's own folder
(not the current working directory), so a timeline and its scenes can
be moved together.  Example::

    {
      "crossfade": 0.5,
      "scenes": [
        {"file": "intro.html", "duration": 2},
        {"file": "main.html"},
        "outro.html"
      ]
    }

Each entry is either a scene path string or an object with:

- ``file`` (required; ``path`` is accepted as an alias): scene file.
- ``duration`` (optional): seconds this scene plays on the timeline.
  The scene's own animation is time-scaled proportionally to fit, so
  a 3s scene given ``"duration": 6`` plays at half speed and still
  shows its whole animation.  Default: the scene's own duration.
- ``crossfade`` (optional): seconds spent crossfading from this scene
  into the next one, overriding the top-level ``crossfade`` default
  (itself optional, default 0 = hard cut).  During a crossfade the
  outgoing scene's tail and the incoming scene's head play at the
  same time and are blended, so the total runtime is the sum of the
  scene durations minus the sum of the crossfades.

Top level may also set ``fps`` (default: the first scene's fps; scenes
with a different fps are sampled by time, so they still join cleanly).
A bare JSON list of entries is accepted as shorthand for
``{"scenes": [...]}`` with no crossfade.

Traveller handoffs: when an object passes from one scene into the
next, an entry may declare ``"exit"`` values (the traveller as it
leaves that scene) and the next entry matching ``"arrival"`` values
-- plain numbers under the film's own names, e.g.
``{"file": "a.html", "exit": {"x": 620, "scale": 1}}`` followed by
``{"file": "b.html", "arrival": {"x": 620, "scale": 1}}``.  Every
declared join is checked before rendering: a value missing on one
side, or differing by more than the top-level ``handoff_tolerance``
(default 1e-6), fails with an error naming the join and the value, so
the traveller cannot visibly jump at the cut.  Joins where neither
scene declares values are not checked.

An optional top-level ``"captions"`` object declares SRT captions
burned into the whole film -- ``{"file": "subs.srt", "size": 28,
"position": "bottom"}`` -- resolved relative to the timeline file,
timed against the total runtime, drawn over crossfades (captions do
not fade with the scenes); the CLI ``--captions`` options override it.

An optional top-level ``"audio"`` object declares one audio track
for the whole film -- ``{"file": "music.mp3", "volume": 0.8,
"fade_in": 0.5, "fade_out": 1, "loop": false}`` -- resolved relative
to the timeline file like scene paths, trimmed/padded (or looped) to
the total duration; the CLI ``--audio`` options override it.

All scenes must share the same width and height.  Everything is
validated -- files exist, durations and crossfades are sane, sizes
match -- before any output file is written, and failures are plain
errors naming the offending scene.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

from .audio import AudioError, AudioTrack, parse_audio, validate_audio
from .beats import BeatError, Handoff, HandoffReport, validate_handoffs
from .captions import (CaptionError, CaptionTrack, draw_captions,
                       parse_captions, validate_captions)
from .render import encode_frames, render_frame
from .scene import Scene, SceneError, load_scene

__all__ = ["Timeline", "TimelineEntry", "TimelineError", "TimelineResult",
           "blend_frames", "load_timeline", "parse_timeline",
           "render_timeline"]

_TOP_KEYS = {"scenes", "crossfade", "fps", "handoff_tolerance", "audio",
             "captions"}
_ENTRY_KEYS = {"file", "path", "duration", "crossfade", "exit", "arrival"}
_MAX_DURATION = 600.0


class TimelineError(ValueError):
    """Raised when a timeline file is missing or has invalid values."""


@dataclass
class TimelineEntry:
    """One scene placed on the timeline.

    ``duration`` is how long it plays (after any override);
    ``crossfade`` is the fade into the *next* scene (0 on the last).
    ``exit_state`` / ``arrival_state`` are the declared traveller
    handoff values (``None`` when the scene declares none).
    """

    path: Path
    scene: Scene
    duration: float
    crossfade: float = 0.0
    exit_state: dict | None = None
    arrival_state: dict | None = None


@dataclass
class TimelineResult:
    output: Path
    frames: int
    width: int
    height: int
    fps: int
    duration: float
    scenes: int
    audio: AudioTrack | None = None
    captions: CaptionTrack | None = None


@dataclass
class Timeline:
    entries: list[TimelineEntry]
    fps: int
    handoff_tolerance: float = 1e-6
    audio: AudioTrack | None = None
    captions: CaptionTrack | None = None

    @property
    def width(self) -> int:
        return self.entries[0].scene.width

    @property
    def height(self) -> int:
        return self.entries[0].scene.height

    @property
    def total_duration(self) -> float:
        """Sum of scene durations minus the crossfade overlaps."""
        return (sum(e.duration for e in self.entries)
                - sum(e.crossfade for e in self.entries))

    @property
    def frame_count(self) -> int:
        return max(1, round(self.total_duration * self.fps))

    def starts(self) -> list[float]:
        """Timeline time at which each scene starts playing."""
        starts, t = [], 0.0
        for entry in self.entries:
            starts.append(t)
            t += entry.duration - entry.crossfade
        return starts

    def frame_at(self, t: float) -> bytes:
        """One RGB24 frame at timeline time ``t`` seconds (pure).

        ``t`` is clamped into the timeline, so asking for the exact
        end returns the last visible instant rather than a blank.
        """
        total = self.total_duration
        t = min(max(t, 0.0), total - 1e-9) if total > 0 else 0.0
        active = []
        for entry, start in zip(self.entries, self.starts()):
            if start <= t < start + entry.duration:
                # Time-scale the scene's own animation into its slot.
                local = (t - start) / entry.duration * entry.scene.duration
                active.append((entry, start, render_frame(entry.scene, local)))
        if not active:  # pragma: no cover - starts/durations tile fully
            raise TimelineError(f"no scene is playing at {t}s")
        if len(active) == 1:
            return active[0][2]
        # Two scenes overlap only inside a crossfade: blend the
        # outgoing tail into the incoming head.
        (prev, _prev_start, prev_frame), (_nxt, next_start, next_frame) = \
            active[0], active[1]
        alpha = (t - next_start) / prev.crossfade if prev.crossfade else 1.0
        return blend_frames(prev_frame, next_frame, alpha)

    def handoffs(self) -> list[Handoff]:
        """Declared traveller joins between neighbouring scenes.

        A join appears when either side declares values: the outgoing
        scene's ``exit`` against the incoming scene's ``arrival``.
        Joins where neither scene declares anything are skipped.
        """
        joins = []
        for index, (prev, nxt) in enumerate(
                zip(self.entries, self.entries[1:]), start=1):
            if prev.exit_state is None and nxt.arrival_state is None:
                continue
            joins.append(Handoff(
                name=f"scene {index} -> scene {index + 1}",
                exit=dict(prev.exit_state or {}),
                arrival=dict(nxt.arrival_state or {})))
        return joins

    def handoff_report(self) -> HandoffReport:
        """Validate the declared handoffs within the tolerance."""
        return validate_handoffs(self.handoffs(),
                                 tolerance=self.handoff_tolerance)

    def summary(self) -> dict:
        return {
            "scenes": [
                {"file": str(e.path), "duration": e.duration,
                 "crossfade": e.crossfade}
                for e in self.entries],
            "width": self.width, "height": self.height, "fps": self.fps,
            "duration": self.total_duration, "frames": self.frame_count,
            "handoffs": self.handoff_report().to_dict(),
            "audio": self.audio.to_dict() if self.audio else None,
            "captions": (self.captions.to_dict()
                         if self.captions else None),
        }


def blend_frames(first: bytes, second: bytes, alpha: float) -> bytes:
    """Blend two equal-size RGB24 frames; ``alpha`` 0 = first, 1 = second."""
    if len(first) != len(second):
        raise TimelineError(
            f"cannot blend frames of different sizes "
            f"({len(first)} vs {len(second)} bytes)")
    alpha = min(1.0, max(0.0, alpha))
    if alpha <= 0.0:
        return bytes(first)
    if alpha >= 1.0:
        return bytes(second)
    inv = 1.0 - alpha
    return bytes(round(a * inv + b * alpha) for a, b in zip(first, second))


def _number(value, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TimelineError(f"{where} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise TimelineError(f"{where} must be a finite number, got {value!r}")
    return number


def _check_keys(obj: dict, allowed: set, where: str) -> None:
    unknown = sorted(set(obj) - allowed)
    if unknown:
        raise TimelineError(
            f"{where}: unknown key(s) {', '.join(unknown)} "
            f"(allowed: {', '.join(sorted(allowed))})")


def parse_timeline(data, base_dir: str | Path = ".") -> Timeline:
    """Validate parsed JSON ``data`` and load its scenes.

    Scene paths are resolved relative to ``base_dir`` (the timeline
    file's folder when called through :func:`load_timeline`).
    """
    base = Path(base_dir)
    if isinstance(data, list):
        data = {"scenes": data}
    if not isinstance(data, dict):
        raise TimelineError(
            'timeline must be a JSON object like {"scenes": [...]} '
            f"or a list of scenes, got {type(data).__name__}")
    _check_keys(data, _TOP_KEYS, "timeline")

    raw_scenes = data.get("scenes")
    if raw_scenes is None:
        raise TimelineError('timeline: missing required "scenes" list')
    if not isinstance(raw_scenes, list):
        raise TimelineError(
            f'timeline: "scenes" must be a list, got '
            f"{type(raw_scenes).__name__}")
    if not raw_scenes:
        raise TimelineError('timeline: "scenes" is empty; add at least '
                            "one scene file")

    default_crossfade = 0.0
    if "crossfade" in data:
        default_crossfade = _number(data["crossfade"], "timeline crossfade")
        if default_crossfade < 0:
            raise TimelineError(
                f"timeline crossfade must be >= 0, got {default_crossfade}")

    fps = None
    if "fps" in data:
        raw_fps = _number(data["fps"], "timeline fps")
        if raw_fps != int(raw_fps) or not 1 <= raw_fps <= 60:
            raise TimelineError(
                f"timeline fps must be a whole number 1..60, got {data['fps']!r}")
        fps = int(raw_fps)

    handoff_tolerance = 1e-6
    if "handoff_tolerance" in data:
        handoff_tolerance = _number(data["handoff_tolerance"],
                                    "timeline handoff_tolerance")
        if handoff_tolerance < 0:
            raise TimelineError(
                f"timeline handoff_tolerance must be >= 0, "
                f"got {handoff_tolerance}")

    entries: list[TimelineEntry] = []
    for index, raw in enumerate(raw_scenes):
        where = f"scene {index + 1}"
        if isinstance(raw, str):
            raw = {"file": raw}
        if not isinstance(raw, dict):
            raise TimelineError(
                f'{where}: entry must be a scene path string or an '
                f'object like {{"file": "scene.html"}}, got '
                f"{type(raw).__name__}")
        _check_keys(raw, _ENTRY_KEYS, where)
        name = raw.get("file", raw.get("path"))
        if not isinstance(name, str) or not name.strip():
            raise TimelineError(
                f'{where}: missing required "file" (the scene .html path)')
        path = base / name
        if not path.is_file():
            raise TimelineError(f"{where}: scene file not found: {path}")
        try:
            scene = load_scene(path)
        except SceneError as exc:
            raise TimelineError(f"{where} ({name}): {exc}") from exc

        duration = scene.duration
        if "duration" in raw:
            duration = _number(raw["duration"], f"{where} duration")
            if not 0 < duration <= _MAX_DURATION:
                raise TimelineError(
                    f"{where} duration must be > 0 and <= "
                    f"{_MAX_DURATION:g} seconds, got {duration}")

        is_last = index == len(raw_scenes) - 1
        if "crossfade" in raw:
            crossfade = _number(raw["crossfade"], f"{where} crossfade")
            if crossfade < 0:
                raise TimelineError(
                    f"{where} crossfade must be >= 0, got {crossfade}")
            if is_last and crossfade > 0:
                raise TimelineError(
                    f"{where} is the last scene, so its crossfade "
                    f"({crossfade}s) has no next scene to fade into")
        else:
            crossfade = 0.0 if is_last else default_crossfade

        states = {}
        for side in ("exit", "arrival"):
            if side not in raw:
                states[side] = None
                continue
            if not isinstance(raw[side], dict) or not raw[side]:
                raise TimelineError(
                    f'{where}: "{side}" must be a non-empty object of '
                    f'numbers like {{"x": 620, "scale": 1}}')
            state = {}
            for key, value in raw[side].items():
                if not isinstance(key, str) or not key.strip():
                    raise TimelineError(
                        f'{where}: "{side}" keys must be non-empty '
                        f"names, got {key!r}")
                state[key] = _number(value, f'{where} "{side}" {key!r}')
            states[side] = state
        entries.append(TimelineEntry(path, scene, duration, crossfade,
                                     exit_state=states["exit"],
                                     arrival_state=states["arrival"]))

    first = entries[0].scene
    for index, entry in enumerate(entries[1:], start=2):
        if (entry.scene.width, entry.scene.height) != (first.width,
                                                        first.height):
            raise TimelineError(
                f"scene {index} ({entry.path.name}) is "
                f"{entry.scene.width}x{entry.scene.height} but scene 1 "
                f"({entries[0].path.name}) is {first.width}x{first.height}; "
                "all scenes in a timeline must be the same size")

    for index, entry in enumerate(entries[:-1]):
        nxt = entries[index + 1]
        if entry.crossfade >= min(entry.duration, nxt.duration):
            raise TimelineError(
                f"crossfade after scene {index + 1} ({entry.crossfade}s) "
                f"must be shorter than both neighbouring scenes "
                f"({entry.duration}s and {nxt.duration}s)")
    for index in range(1, len(entries) - 1):
        fade_in = entries[index - 1].crossfade
        fade_out = entries[index].crossfade
        if fade_in + fade_out > entries[index].duration:
            raise TimelineError(
                f"scene {index + 1} ({entries[index].duration}s) is too "
                f"short for its crossfades in ({fade_in}s) and out "
                f"({fade_out}s); three scenes would overlap at once")

    captions = None
    if "captions" in data:
        try:
            captions = parse_captions(data["captions"], base_dir=base)
        except CaptionError as exc:
            raise TimelineError(str(exc)) from exc
    audio = None
    if "audio" in data:
        try:
            audio = parse_audio(data["audio"], base_dir=base)
        except AudioError as exc:
            raise TimelineError(str(exc)) from exc
    timeline = Timeline(entries=entries, fps=fps or first.fps,
                        handoff_tolerance=handoff_tolerance, audio=audio,
                        captions=captions)
    if captions is not None:
        try:
            validate_captions(captions,
                              timeline.frame_count / timeline.fps,
                              width=timeline.width,
                              height=timeline.height, fps=timeline.fps)
        except CaptionError as exc:
            raise TimelineError(str(exc)) from exc
    if audio is not None:
        try:
            validate_audio(audio, timeline.frame_count / timeline.fps)
        except AudioError as exc:
            raise TimelineError(str(exc)) from exc
    try:
        report = timeline.handoff_report()
    except BeatError as exc:  # pragma: no cover - states pre-validated
        raise TimelineError(str(exc)) from exc
    if not report.ok:
        problems = "; ".join(str(issue) for issue in report.issues)
        raise TimelineError(
            f"traveller handoff mismatch (tolerance "
            f"{handoff_tolerance:g}): {problems}")
    return timeline


def load_timeline(path: str | Path) -> Timeline:
    """Read, validate and load the timeline JSON file at ``path``."""
    p = Path(path)
    if not p.is_file():
        raise TimelineError(f"timeline file not found: {p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise TimelineError(
            f"{p} is not valid JSON: {exc.msg} "
            f"(line {exc.lineno}, column {exc.colno})") from exc
    except UnicodeDecodeError as exc:
        raise TimelineError(f"{p} is not valid UTF-8 text: {exc}") from exc
    return parse_timeline(data, base_dir=p.parent)


def render_timeline(source: Timeline | str | Path,
                    output: str | Path,
                    audio: AudioTrack | None = None,
                    captions: CaptionTrack | None = None) -> TimelineResult:
    """Render a timeline (object or JSON path) to one MP4.

    Validation happens while loading, before the output is touched.
    ``audio`` / ``captions`` override any declared in the timeline
    JSON; with neither, the timeline's own are used.  The audio
    track is trimmed/padded/looped to the film's total duration
    (scene durations minus crossfade overlaps), and captions are
    burned in against that same total, drawn over crossfades.
    """
    timeline = source if isinstance(source, Timeline) else load_timeline(source)
    track = audio if audio is not None else timeline.audio
    if track is not None:
        validate_audio(track, timeline.frame_count / timeline.fps)
    subs = captions if captions is not None else timeline.captions
    if subs is not None:
        validate_captions(subs, timeline.frame_count / timeline.fps,
                          width=timeline.width, height=timeline.height,
                          fps=timeline.fps)

    def frame_at(i: int) -> bytes:
        frame = timeline.frame_at(i / timeline.fps)
        if subs is not None:
            frame = draw_captions(frame, timeline.width,
                                  timeline.height, subs, i,
                                  timeline.fps)
        return frame

    result = encode_frames(
        timeline.width, timeline.height, timeline.fps,
        timeline.frame_count, frame_at,
        output, duration=timeline.total_duration, audio=track)
    return TimelineResult(result.output, result.frames, result.width,
                          result.height, result.fps, result.duration,
                          scenes=len(timeline.entries), audio=track,
                          captions=subs)
