"""Beat timing and traveller handoff helpers.

Two small, universal planning tools for films cut or animated to
music, and for objects (a "traveller": a product, a character, a
shape) that pass from one scene into the next.

Beat-to-frame math
------------------
A beat grid is defined by a tempo (``bpm``), an ``offset`` (seconds
from the film's start to beat 0 -- music rarely starts exactly on
frame 0) and the film's ``fps``.  The one rule that matters: every
beat's frame is rounded **once, from its absolute time**::

    frame = round((offset + beat * 60 / bpm) * fps)

Never round the frames-per-beat interval and accumulate it: at
100 BPM and 24 fps a beat is 14.4 frames, so accumulating a rounded
14-frame step puts beat 10 four frames early, and the error keeps
growing.  Rounding each absolute time keeps every landing within
half a frame of the true beat, however long the film runs.

Settle-frame budgeting
----------------------
A hero landing (the moment a moving element arrives on a beat) reads
best when the motion has already finished and the frame sits still
for a short "settle" before the beat hits.  :func:`settle_frames`
converts a settle duration to whole frames (rounding up, so the
settle is never shorter than asked), and :func:`plan_beats` /
:func:`hero_landing` report, per landing, the frame by which motion
must end and whether that budget actually fits.

Traveller handoffs
------------------
When a traveller leaves one scene and arrives in the next, the values
that describe it -- position, scale, rotation, speed, opacity, any
numbers the film cares about -- must match on both sides of the join,
or the object visibly jumps.  :func:`validate_handoffs` compares each
join's exit values against its arrival values within a tolerance and
reports every mismatch or missing value.  Timelines can declare the
same values per scene (``"exit"`` / ``"arrival"`` in the timeline
JSON); see :mod:`reelcrew.timeline`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

__all__ = ["BeatError", "BeatLanding", "Handoff", "HandoffIssue",
           "HandoffReport", "HeroLanding", "beat_frame", "beat_plan",
           "beat_time", "frame_for_time", "hero_landing", "parse_handoff",
           "plan_beats",
           "settle_frames", "validate_handoffs"]

_MAX_BPM = 1000.0
_MAX_DURATION = 36000.0


class BeatError(ValueError):
    """Raised when beat or handoff inputs are invalid."""


def _number(value, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BeatError(f"{where} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise BeatError(f"{where} must be a finite number, got {value!r}")
    return number


def _check_bpm(bpm) -> float:
    bpm = _number(bpm, "bpm")
    if not 0 < bpm <= _MAX_BPM:
        raise BeatError(f"bpm must be > 0 and <= {_MAX_BPM:g}, got {bpm}")
    return bpm


def _check_fps(fps) -> float:
    fps = _number(fps, "fps")
    if not 0 < fps <= 240:
        raise BeatError(f"fps must be > 0 and <= 240, got {fps}")
    return fps


def _check_offset(offset) -> float:
    offset = _number(offset, "offset")
    if offset < 0:
        raise BeatError(f"offset must be >= 0 seconds, got {offset}")
    return offset


def beat_time(beat, bpm, offset: float = 0.0) -> float:
    """Absolute time in seconds of ``beat`` (0-based, may be fractional).

    Fractional beats address subdivisions: beat 2.5 is the offbeat
    halfway between beats 2 and 3.
    """
    beat = _number(beat, "beat")
    if beat < 0:
        raise BeatError(f"beat must be >= 0, got {beat}")
    return _check_offset(offset) + beat * 60.0 / _check_bpm(bpm)


def frame_for_time(t, fps) -> int:
    """Frame index nearest to time ``t`` seconds, rounded once.

    Half-frames round up (away from zero), never banker's rounding,
    so the result is the same on every platform and easy to reason
    about: frame ``n`` covers times ``(n - 0.5) / fps`` up to but not
    including ``(n + 0.5) / fps``.
    """
    t = _number(t, "time")
    if t < 0:
        raise BeatError(f"time must be >= 0 seconds, got {t}")
    return int(math.floor(t * _check_fps(fps) + 0.5))


def beat_frame(beat, bpm, fps, offset: float = 0.0) -> int:
    """Frame on which ``beat`` lands, rounded once from absolute time."""
    return frame_for_time(beat_time(beat, bpm, offset), fps)


def settle_frames(settle_seconds, fps) -> int:
    """Whole frames needed for a landing to settle for that long.

    Rounds up, so the still hold before the beat is never shorter
    than requested.  A settle of 0 needs 0 frames (motion may end
    exactly on the beat frame).
    """
    settle_seconds = _number(settle_seconds, "settle")
    if settle_seconds < 0:
        raise BeatError(f"settle must be >= 0 seconds, got {settle_seconds}")
    fps = _check_fps(fps)
    # The tiny epsilon keeps exact products (0.25s at 24fps = 6.0)
    # from rounding up to 7 through floating-point noise.
    return int(math.ceil(settle_seconds * fps - 1e-9))


@dataclass
class BeatLanding:
    """One beat placed on the film's frame grid.

    ``frame`` is where the beat lands; ``frame_time`` is that frame's
    own timestamp and ``error_ms`` how far it sits from the true beat
    (always within half a frame).  ``motion_end_frame`` is the last
    frame by which a landing's motion must finish so the requested
    settle fits before the beat; ``settle_fits`` is False when that
    frame falls before the film starts or before the previous beat's
    landing, i.e. the settle would swallow the previous beat.
    """

    beat: float
    time: float
    frame: int
    frame_time: float
    error_ms: float
    settle_frames: int
    motion_end_frame: int
    settle_fits: bool

    def to_dict(self) -> dict:
        return {
            "beat": self.beat, "time": self.time, "frame": self.frame,
            "frame_time": self.frame_time, "error_ms": self.error_ms,
            "settle_frames": self.settle_frames,
            "motion_end_frame": self.motion_end_frame,
            "settle_fits": self.settle_fits,
        }


def plan_beats(duration, bpm, fps, offset: float = 0.0,
               settle: float = 0.0, every: float = 1.0,
               first_beat: float = 0.0) -> list[BeatLanding]:
    """Plan every beat landing inside a film of ``duration`` seconds.

    Beats run from ``first_beat`` in steps of ``every`` (1 = every
    beat, 0.5 = eighth notes, 4 = one landing per bar of four) while
    the beat's absolute time is within the duration.  Each landing is
    rounded once from its absolute time -- see the module docstring.
    ``settle`` is the still hold, in seconds, budgeted before each
    landing.
    """
    duration = _number(duration, "duration")
    if not 0 < duration <= _MAX_DURATION:
        raise BeatError(
            f"duration must be > 0 and <= {_MAX_DURATION:g} seconds, "
            f"got {duration}")
    bpm = _check_bpm(bpm)
    fps = _check_fps(fps)
    offset = _check_offset(offset)
    every = _number(every, "every")
    if every <= 0:
        raise BeatError(f"every must be > 0 beats, got {every}")
    first_beat = _number(first_beat, "first_beat")
    if first_beat < 0:
        raise BeatError(f"first_beat must be >= 0, got {first_beat}")
    settle_count = settle_frames(settle, fps)

    landings: list[BeatLanding] = []
    index = 0
    while True:
        # Beat number from the step count, time from the beat number:
        # nothing is accumulated frame by frame.
        beat = first_beat + index * every
        time = offset + beat * 60.0 / bpm
        if time > duration:
            break
        frame = frame_for_time(time, fps)
        motion_end = frame - settle_count
        previous_frame = landings[-1].frame if landings else 0
        landings.append(BeatLanding(
            beat=beat, time=time, frame=frame, frame_time=frame / fps,
            error_ms=(frame / fps - time) * 1000.0,
            settle_frames=settle_count, motion_end_frame=motion_end,
            settle_fits=motion_end >= previous_frame))
        index += 1
    return landings


# Friendly alias: a beat plan for a duration.
beat_plan = plan_beats


@dataclass
class HeroLanding:
    """Budget for one hero landing on a chosen beat.

    ``arrival_frame`` is the beat's frame; motion must finish by
    ``motion_end_frame`` for the settle to fit.  ``feasible`` is False
    when that deadline falls before ``earliest_frame`` (for example
    the previous scene's end), and ``shortfall_frames`` says by how
    much -- move the landing to a later beat or shorten the settle.
    """

    beat: float
    time: float
    arrival_frame: int
    settle_frames: int
    motion_end_frame: int
    earliest_frame: int
    feasible: bool
    shortfall_frames: int

    def to_dict(self) -> dict:
        return {
            "beat": self.beat, "time": self.time,
            "arrival_frame": self.arrival_frame,
            "settle_frames": self.settle_frames,
            "motion_end_frame": self.motion_end_frame,
            "earliest_frame": self.earliest_frame,
            "feasible": self.feasible,
            "shortfall_frames": self.shortfall_frames,
        }


def hero_landing(beat, bpm, fps, offset: float = 0.0,
                 settle: float = 0.0,
                 earliest_frame: int = 0) -> HeroLanding:
    """Plan one hero landing: arrival frame plus its settle budget."""
    if isinstance(earliest_frame, bool) or not isinstance(earliest_frame, int):
        raise BeatError(
            f"earliest_frame must be a whole frame number, "
            f"got {earliest_frame!r}")
    if earliest_frame < 0:
        raise BeatError(f"earliest_frame must be >= 0, got {earliest_frame}")
    time = beat_time(beat, bpm, offset)
    arrival = frame_for_time(time, fps)
    settle_count = settle_frames(settle, fps)
    motion_end = arrival - settle_count
    shortfall = max(0, earliest_frame - motion_end)
    return HeroLanding(
        beat=float(beat), time=time, arrival_frame=arrival,
        settle_frames=settle_count, motion_end_frame=motion_end,
        earliest_frame=earliest_frame, feasible=shortfall == 0,
        shortfall_frames=shortfall)


@dataclass
class Handoff:
    """One traveller join: exit values vs arrival values.

    ``exit`` describes the traveller as it leaves the outgoing scene,
    ``arrival`` as it enters the incoming one.  Keys are the film's
    own names (``x``, ``y``, ``scale``, ``rotation``, ``speed``,
    ``opacity``...); every value must be a finite number.
    """

    name: str
    exit: dict = field(default_factory=dict)
    arrival: dict = field(default_factory=dict)


@dataclass
class HandoffIssue:
    """One problem at one join: a mismatch or a one-sided value."""

    handoff: str
    key: str
    kind: str  # "mismatch", "missing-exit" or "missing-arrival"
    exit_value: float | None
    arrival_value: float | None
    difference: float | None

    def __str__(self) -> str:
        if self.kind == "mismatch":
            return (f"{self.handoff}: {self.key} exits at "
                    f"{self.exit_value:g} but arrives at "
                    f"{self.arrival_value:g} "
                    f"(difference {self.difference:g})")
        if self.kind == "missing-arrival":
            return (f"{self.handoff}: {self.key} exits at "
                    f"{self.exit_value:g} but has no arrival value")
        return (f"{self.handoff}: {self.key} arrives at "
                f"{self.arrival_value:g} but has no exit value")

    def to_dict(self) -> dict:
        return {
            "handoff": self.handoff, "key": self.key, "kind": self.kind,
            "exit": self.exit_value, "arrival": self.arrival_value,
            "difference": self.difference,
        }


@dataclass
class HandoffReport:
    """Result of validating a list of handoffs."""

    handoffs: int
    tolerance: float
    issues: list[HandoffIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues

    def to_dict(self) -> dict:
        return {
            "handoffs": self.handoffs, "tolerance": self.tolerance,
            "ok": self.ok,
            "issues": [issue.to_dict() for issue in self.issues],
        }


def _state(value, where: str) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise BeatError(
            f"{where} must be an object of numbers like "
            f'{{"x": 320, "scale": 1}}, got {type(value).__name__}')
    state = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not key.strip():
            raise BeatError(f"{where}: keys must be non-empty names, "
                            f"got {key!r}")
        state[key] = _number(raw, f"{where} {key!r}")
    return state


def parse_handoff(data, index: int = 0) -> Handoff:
    """Validate one handoff given as a :class:`Handoff` or plain dict.

    Dict form: ``{"name": "scene 1 -> scene 2", "exit": {...},
    "arrival": {...}}``; ``name`` defaults to ``handoff N``.
    """
    if isinstance(data, Handoff):
        name, exit_, arrival = data.name, data.exit, data.arrival
    elif isinstance(data, dict):
        unknown = sorted(set(data) - {"name", "exit", "arrival"})
        if unknown:
            raise BeatError(
                f"handoff {index + 1}: unknown key(s) "
                f"{', '.join(unknown)} (allowed: arrival, exit, name)")
        name = data.get("name", f"handoff {index + 1}")
        exit_, arrival = data.get("exit"), data.get("arrival")
    else:
        raise BeatError(
            f"handoff {index + 1} must be an object like "
            f'{{"exit": {{...}}, "arrival": {{...}}}}, '
            f"got {type(data).__name__}")
    if not isinstance(name, str) or not name.strip():
        raise BeatError(f"handoff {index + 1}: name must be a non-empty "
                        f"string, got {name!r}")
    return Handoff(name=name,
                   exit=_state(exit_, f"{name} exit"),
                   arrival=_state(arrival, f"{name} arrival"))


def validate_handoffs(handoffs, tolerance: float = 1e-6) -> HandoffReport:
    """Check that every join's exit values match its arrival values.

    A value present on only one side is reported (the traveller would
    jump or vanish); a value on both sides must agree within
    ``tolerance`` (absolute difference).  Returns a report rather
    than raising, so all problems surface at once; malformed input
    (non-numeric values, unknown keys) raises :class:`BeatError`.
    """
    tolerance = _number(tolerance, "tolerance")
    if tolerance < 0:
        raise BeatError(f"tolerance must be >= 0, got {tolerance}")
    if isinstance(handoffs, (dict, Handoff)):
        handoffs = [handoffs]
    parsed = [parse_handoff(item, index)
              for index, item in enumerate(handoffs)]
    issues: list[HandoffIssue] = []
    for handoff in parsed:
        for key in sorted(set(handoff.exit) | set(handoff.arrival)):
            if key not in handoff.arrival:
                issues.append(HandoffIssue(
                    handoff.name, key, "missing-arrival",
                    handoff.exit[key], None, None))
            elif key not in handoff.exit:
                issues.append(HandoffIssue(
                    handoff.name, key, "missing-exit",
                    None, handoff.arrival[key], None))
            else:
                difference = abs(handoff.exit[key] - handoff.arrival[key])
                if difference > tolerance:
                    issues.append(HandoffIssue(
                        handoff.name, key, "mismatch",
                        handoff.exit[key], handoff.arrival[key],
                        difference))
    return HandoffReport(handoffs=len(parsed), tolerance=tolerance,
                         issues=issues)
