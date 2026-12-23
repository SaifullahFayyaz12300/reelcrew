"""Batch rendering: many scenes to many MP4s from one JSON manifest.

Rendering a set of films one command at a time is fine for one film
and tedious for twenty -- and worse, a typo in film nineteen is only
found after eighteen renders.  A batch manifest lists every job up
front, everything is validated before any rendering starts, and the
outputs land only when every job has rendered, so a failed batch
never leaves a half-updated set of films behind.

Manifest format (paths resolve relative to the manifest file's own
folder, like timeline scene paths, so a project folder moves as a
whole; absolute paths are accepted too)::

    {
      "defaults": {"fps": 24, "width": 640},
      "jobs": [
        {"name": "intro", "scene": "intro.html",
         "output": "out/intro.mp4"},
        {"scene": "main.html", "output": "out/main.mp4",
         "duration": 4,
         "audio": {"file": "music.mp3", "volume": 0.8,
                   "fade_out": 1},
         "captions": {"file": "subs.srt", "position": "bottom"}}
      ]
    }

A bare JSON list of jobs is shorthand for ``{"jobs": [...]}`` with
no defaults.  Each job is an object with:

- ``scene`` (required): the scene ``.html`` file.
- ``output`` (required): the ``.mp4`` to write.  Two jobs may not
  write the same output, and an output may not overwrite any input
  (a scene, audio or caption file, or the manifest itself).
- ``name`` (optional): a short label used in reports; names must be
  unique when given.
- ``fps`` (optional, whole number 1..60): output frame rate.  The
  scene is sampled by time at the new rate, so no frames are
  invented or dropped beyond the resampling itself.  Default: the
  scene's own fps.
- ``width`` (optional, even, 16..3840): output width in pixels,
  aspect ratio kept (the height is rounded to an even number, as
  H.264 yuv420p requires).  Shrinking area-averages and enlarging
  is nearest-neighbour, exactly like the still export.  Default:
  the scene's own width.
- ``duration`` (optional, seconds, at most 600): how long the film
  plays; the scene's animation is time-scaled proportionally to
  fit, as in a timeline, so the whole scene still shows.  Default:
  the scene's own duration.
- ``audio`` (optional): a path string, or an object like a
  timeline's (``file``, ``volume`` 0..2, ``fade_in``, ``fade_out``,
  ``loop``), fitted to this job's film length.
- ``captions`` (optional): a path string, or an object like a
  timeline's (``file``, ``size``, ``position``, ``margin``), burned
  in against this job's film length and output size.

``defaults`` may set any of ``fps`` / ``width`` / ``duration`` /
``audio`` / ``captions`` for every job; a job's own value wins.
``audio`` and ``captions`` objects merge key by key (a default
volume plus a per-job file works), and ``"audio": null`` /
``"captions": null`` in a job turns a default track off for that
job.  At most 256 jobs per manifest.

Validation covers every job before anything renders -- missing or
unparseable scenes, missing audio/caption files, bad options,
captions timed past the film, audio fades longer than the film, a
non-``.mp4`` output, duplicate outputs or names, an output that
would overwrite an input, unknown keys -- and all problems found
are reported together, each naming its job, so one fix-and-rerun
cycle can clear the whole list.  Rendering then writes each film to
a temporary file beside its output and moves them all into place
only after every job succeeds: a render failure leaves every
previous output untouched and no temporary files behind.  (The one
exception is a failure while moving finished films into place,
which reports which earlier jobs were already written.)
"""

from __future__ import annotations

import json
import math
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .audio import AudioError, AudioTrack, validate_audio
from .captions import (CaptionError, CaptionTrack, draw_captions,
                       load_captions, validate_captions)
from .render import RenderError, encode_frames, render_frame
from .scene import Scene, SceneError, load_scene
from .still import StillError, scale_frame

__all__ = ["Batch", "BatchError", "BatchJob", "BatchJobResult",
           "BatchResult", "load_batch", "parse_batch", "render_batch"]

_TOP_KEYS = {"jobs", "defaults"}
_JOB_KEYS = {"name", "scene", "output", "fps", "width", "duration",
             "audio", "captions"}
_OPTION_KEYS = {"fps", "width", "duration", "audio", "captions"}
_AUDIO_KEYS = {"file", "path", "volume", "fade_in", "fade_out", "loop"}
_CAPTION_KEYS = {"file", "path", "size", "position", "margin"}
_MAX_JOBS = 256
_MAX_DURATION = 600.0
_MIN_WIDTH, _MAX_WIDTH = 16, 3840
_MAX_HEIGHT = 2160


class BatchError(ValueError):
    """Raised when a batch manifest or a batch render is invalid."""


@dataclass
class BatchJob:
    """One validated job: scene loaded, options resolved to numbers.

    ``fps`` / ``width`` / ``height`` / ``duration`` are the effective
    output values after defaults and overrides; ``frames`` is the
    exact frame count that will be encoded.
    """

    index: int                    # 1-based position in the manifest
    scene_path: Path
    scene: Scene
    output: Path
    fps: int
    width: int
    height: int
    duration: float
    frames: int
    name: str | None = None
    audio: AudioTrack | None = None
    captions: CaptionTrack | None = None

    @property
    def label(self) -> str:
        return (f'job {self.index} ("{self.name}")' if self.name
                else f"job {self.index}")

    @property
    def film_duration(self) -> float:
        """Encoded length in seconds: ``frames / fps``."""
        return self.frames / self.fps

    def to_dict(self) -> dict:
        return {
            "index": self.index, "name": self.name,
            "scene": str(self.scene_path), "output": str(self.output),
            "width": self.width, "height": self.height,
            "fps": self.fps, "frames": self.frames,
            "duration": self.duration,
            "audio": self.audio.to_dict() if self.audio else None,
            "captions": (self.captions.to_dict()
                         if self.captions else None),
        }


@dataclass
class Batch:
    """A validated manifest: jobs ready to render, nothing written."""

    jobs: list[BatchJob]
    base_dir: Path = Path(".")
    path: Path | None = None      # manifest file, when loaded from one

    @property
    def total_frames(self) -> int:
        return sum(job.frames for job in self.jobs)

    @property
    def total_duration(self) -> float:
        return sum(job.duration for job in self.jobs)

    def summary(self) -> dict:
        return {
            "manifest": str(self.path) if self.path else None,
            "jobs": [job.to_dict() for job in self.jobs],
            "totals": {"jobs": len(self.jobs),
                       "frames": self.total_frames,
                       "duration": self.total_duration},
        }


@dataclass
class BatchJobResult:
    """What happened to one job: ``planned`` (dry run) or ``written``."""

    index: int
    name: str | None
    scene: Path
    output: Path
    width: int
    height: int
    fps: int
    frames: int
    duration: float
    status: str                   # "planned" or "written"
    size_bytes: int | None = None  # None on a dry run
    audio: AudioTrack | None = None
    captions: CaptionTrack | None = None

    @property
    def label(self) -> str:
        return (f'job {self.index} ("{self.name}")' if self.name
                else f"job {self.index}")

    def to_dict(self) -> dict:
        return {
            "index": self.index, "name": self.name,
            "scene": str(self.scene), "output": str(self.output),
            "width": self.width, "height": self.height,
            "fps": self.fps, "frames": self.frames,
            "duration": self.duration, "status": self.status,
            "size_bytes": self.size_bytes,
            "audio": self.audio.to_dict() if self.audio else None,
            "captions": (self.captions.to_dict()
                         if self.captions else None),
        }


@dataclass
class BatchResult:
    """The outcome of a batch run (or dry run), job by job."""

    jobs: list[BatchJobResult]
    dry_run: bool = False
    manifest: Path | None = None

    @property
    def total_frames(self) -> int:
        return sum(job.frames for job in self.jobs)

    @property
    def total_duration(self) -> float:
        return sum(job.duration for job in self.jobs)

    @property
    def total_size_bytes(self) -> int | None:
        if any(job.size_bytes is None for job in self.jobs):
            return None
        return sum(job.size_bytes for job in self.jobs)

    def to_dict(self) -> dict:
        return {
            "ok": True, "dry_run": self.dry_run,
            "manifest": str(self.manifest) if self.manifest else None,
            "jobs": [job.to_dict() for job in self.jobs],
            "totals": {"jobs": len(self.jobs),
                       "frames": self.total_frames,
                       "duration": self.total_duration,
                       "size_bytes": self.total_size_bytes},
        }


def _number(value, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BatchError(f"{where} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise BatchError(f"{where} must be a finite number, got {value!r}")
    return number


def _check_keys(obj: dict, allowed: set, where: str) -> None:
    unknown = sorted(set(obj) - allowed)
    if unknown:
        raise BatchError(
            f"{where}: unknown key(s) {', '.join(unknown)} "
            f"(allowed: {', '.join(sorted(allowed))})")


def _path_string(value, where: str, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BatchError(f'{where}: missing required "{what}" path')
    return value


def _parse_audio(value, base: Path, where: str) -> AudioTrack | None:
    """A job ``audio`` value (string / object / null) into a track.

    File and range checks run now; the fades-versus-film-length
    check runs once the job's effective duration is known.
    """
    if value is None:
        return None
    if isinstance(value, str):
        value = {"file": value}
    if not isinstance(value, dict):
        raise BatchError(
            f'{where}: "audio" must be a path string or an object '
            f'like {{"file": "music.mp3", "volume": 0.8}}, got '
            f"{type(value).__name__}")
    _check_keys(value, _AUDIO_KEYS, f'{where} "audio"')
    name = _path_string(value.get("file", value.get("path")),
                        f'{where} "audio"', "file")
    loop = value.get("loop", False)
    if not isinstance(loop, bool):
        raise BatchError(
            f'{where} "audio" loop must be true or false, got {loop!r}')
    track = AudioTrack(
        path=base / name,
        volume=_number(value.get("volume", 1.0),
                       f'{where} "audio" volume'),
        fade_in=_number(value.get("fade_in", 0.0),
                        f'{where} "audio" fade_in'),
        fade_out=_number(value.get("fade_out", 0.0),
                         f'{where} "audio" fade_out'),
        loop=loop)
    try:
        validate_audio(track,
                       duration=max(track.fade_in + track.fade_out, 1.0))
    except AudioError as exc:
        raise BatchError(f"{where}: {exc}") from exc
    return track


def _parse_captions(value, base: Path,
                    where: str) -> CaptionTrack | None:
    """A job ``captions`` value (string / object / null) into a track.

    The SRT is parsed and its options checked now; timing against
    the job's film length and output size is checked once those are
    known.
    """
    if value is None:
        return None
    if isinstance(value, str):
        value = {"file": value}
    if not isinstance(value, dict):
        raise BatchError(
            f'{where}: "captions" must be a path string or an object '
            f'like {{"file": "subs.srt", "position": "bottom"}}, got '
            f"{type(value).__name__}")
    _check_keys(value, _CAPTION_KEYS, f'{where} "captions"')
    name = _path_string(value.get("file", value.get("path")),
                        f'{where} "captions"', "file")
    size = value.get("size")
    if size is not None:
        size = _number(size, f'{where} "captions" size')
    margin = value.get("margin")
    if margin is not None:
        margin = _number(margin, f'{where} "captions" margin')
    position = value.get("position", "bottom")
    if not isinstance(position, str):
        raise BatchError(
            f'{where} "captions" position must be a string, '
            f"got {position!r}")
    try:
        track = load_captions(base / name, size=size,
                              position=position, margin=margin)
        validate_captions(track, duration=track.cues[-1].end)
    except CaptionError as exc:
        raise BatchError(f"{where}: {exc}") from exc
    return track


def _merged_options(defaults: dict, raw_job: dict) -> dict:
    """Defaults under a job's own options.

    ``audio`` / ``captions`` objects merge key by key; any other
    job value (including ``null`` for audio/captions, which turns a
    default track off) replaces the default outright.
    """
    options = dict(defaults)
    for key in _OPTION_KEYS:
        if key not in raw_job:
            continue
        value = raw_job[key]
        if (key in ("audio", "captions")
                and isinstance(options.get(key), dict)
                and isinstance(value, dict)):
            options[key] = {**options[key], **value}
        else:
            options[key] = value
    return options


def parse_batch(data, base_dir: str | Path = ".",
                manifest_path: str | Path | None = None) -> Batch:
    """Validate parsed JSON ``data`` and load every job's scene.

    Paths resolve relative to ``base_dir`` (the manifest file's
    folder when called through :func:`load_batch`).  Every job is
    checked even when others fail; all problems are raised together
    in one :class:`BatchError`, one line per problem.
    """
    base = Path(base_dir)
    if isinstance(data, list):
        data = {"jobs": data}
    if not isinstance(data, dict):
        raise BatchError(
            'batch manifest must be a JSON object like '
            '{"jobs": [...]} or a list of jobs, got '
            f"{type(data).__name__}")
    _check_keys(data, _TOP_KEYS, "batch manifest")

    defaults = data.get("defaults", {})
    if not isinstance(defaults, dict):
        raise BatchError(
            f'batch manifest: "defaults" must be an object like '
            f'{{"fps": 24, "width": 640}}, got '
            f"{type(defaults).__name__}")
    _check_keys(defaults, _OPTION_KEYS, 'batch manifest "defaults"')

    raw_jobs = data.get("jobs")
    if raw_jobs is None:
        raise BatchError('batch manifest: missing required "jobs" list')
    if not isinstance(raw_jobs, list):
        raise BatchError(
            f'batch manifest: "jobs" must be a list, got '
            f"{type(raw_jobs).__name__}")
    if not raw_jobs:
        raise BatchError('batch manifest: "jobs" is empty; add at '
                         "least one job")
    if len(raw_jobs) > _MAX_JOBS:
        raise BatchError(
            f'batch manifest: "jobs" has {len(raw_jobs)} jobs; at '
            f"most {_MAX_JOBS} per manifest (split it into several)")

    manifest_resolved = (Path(manifest_path).resolve()
                         if manifest_path is not None else None)
    errors: list[str] = []
    jobs: list[BatchJob] = []
    seen_outputs: dict[Path, str] = {}
    seen_names: dict[str, str] = {}
    all_inputs: list[tuple[Path, str, str]] = []   # resolved, job, what
    all_outputs: list[tuple[Path, Path, str]] = []  # resolved, path, job

    for index, raw in enumerate(raw_jobs, start=1):
        where = f"job {index}"
        if not isinstance(raw, dict):
            errors.append(
                f'{where}: entry must be an object like '
                f'{{"scene": "a.html", "output": "a.mp4"}}, got '
                f"{type(raw).__name__}")
            continue
        job_errors: list[str] = []

        name = raw.get("name")
        if name is not None:
            if not isinstance(name, str) or not name.strip():
                job_errors.append(
                    f'{where}: "name" must be a non-empty string, '
                    f"got {name!r}")
                name = None
            else:
                name = name.strip()
                where = f'job {index} ("{name}")'
                if name in seen_names:
                    job_errors.append(
                        f"{where}: duplicate job name {name!r} "
                        f"(already used by {seen_names[name]})")
                else:
                    seen_names[name] = where

        try:
            _check_keys(raw, _JOB_KEYS, where)
        except BatchError as exc:
            job_errors.append(str(exc))

        # Scene: must exist and parse.
        scene = None
        scene_path = None
        try:
            scene_name = _path_string(raw.get("scene"), where, "scene")
            scene_path = base / scene_name
            if not scene_path.is_file():
                raise BatchError(
                    f"{where}: scene file not found: {scene_path}")
            try:
                scene = load_scene(scene_path)
            except SceneError as exc:
                raise BatchError(
                    f"{where} ({scene_name}): {exc}") from exc
        except BatchError as exc:
            job_errors.append(str(exc))

        # Output: .mp4, not a directory, parent creatable, unique,
        # and never overwriting an input.
        output = None
        output_resolved = None
        try:
            output_name = _path_string(raw.get("output"), where,
                                       "output")
            output = base / output_name
            if output.suffix.lower() != ".mp4":
                raise BatchError(
                    f"{where}: output must end in .mp4, "
                    f"got {output_name!r}")
            if output.is_dir():
                raise BatchError(
                    f"{where}: output path is a directory: {output}")
            ancestor = output.parent
            while not ancestor.exists() and ancestor != ancestor.parent:
                ancestor = ancestor.parent
            if ancestor.exists() and not ancestor.is_dir():
                raise BatchError(
                    f"{where}: output folder {output.parent} is "
                    f"under {ancestor}, which is not a folder")
            output_resolved = output.resolve()
            if output_resolved in seen_outputs:
                raise BatchError(
                    f"{where}: output {output} is already written "
                    f"by {seen_outputs[output_resolved]}; each job "
                    "needs its own output")
            seen_outputs[output_resolved] = where
            if manifest_resolved is not None \
                    and output_resolved == manifest_resolved:
                raise BatchError(
                    f"{where}: output {output} would overwrite the "
                    "batch manifest itself")
            all_outputs.append((output_resolved, output, where))
        except BatchError as exc:
            job_errors.append(str(exc))
        if scene_path is not None:
            all_inputs.append((scene_path.resolve(), where,
                               "scene file"))

        options = _merged_options(defaults, raw)

        fps = None
        if "fps" in options:
            try:
                raw_fps = _number(options["fps"], f"{where} fps")
                if raw_fps != int(raw_fps) or not 1 <= raw_fps <= 60:
                    raise BatchError(
                        f"{where} fps must be a whole number 1..60, "
                        f"got {options['fps']!r}")
                fps = int(raw_fps)
            except BatchError as exc:
                job_errors.append(str(exc))
        elif scene is not None:
            fps = scene.fps

        duration = None
        if "duration" in options:
            try:
                duration = _number(options["duration"],
                                   f"{where} duration")
                if not 0 < duration <= _MAX_DURATION:
                    raise BatchError(
                        f"{where} duration must be > 0 and <= "
                        f"{_MAX_DURATION:g} seconds, got {duration}")
            except BatchError as exc:
                job_errors.append(str(exc))
                duration = None
        elif scene is not None:
            duration = scene.duration

        width = height = None
        if "width" in options:
            try:
                raw_width = _number(options["width"], f"{where} width")
                if raw_width != int(raw_width) \
                        or not _MIN_WIDTH <= raw_width <= _MAX_WIDTH \
                        or int(raw_width) % 2:
                    raise BatchError(
                        f"{where} width must be an even whole number "
                        f"{_MIN_WIDTH}..{_MAX_WIDTH} (H.264 yuv420p), "
                        f"got {options['width']!r}")
                width = int(raw_width)
                if scene is not None:
                    # Aspect kept; height rounded to even for yuv420p.
                    height = max(2, round(
                        scene.height * width / scene.width / 2) * 2)
                    if height > _MAX_HEIGHT:
                        raise BatchError(
                            f"{where}: width {width} on a "
                            f"{scene.width}x{scene.height} scene gives "
                            f"a {width}x{height} film, taller than "
                            f"{_MAX_HEIGHT}px; use a smaller width")
            except BatchError as exc:
                job_errors.append(str(exc))
                width = height = None
        elif scene is not None:
            width, height = scene.width, scene.height

        audio = captions = None
        if "audio" in options:
            try:
                audio = _parse_audio(options["audio"], base, where)
            except BatchError as exc:
                job_errors.append(str(exc))
        if "captions" in options:
            try:
                captions = _parse_captions(options["captions"], base,
                                           where)
            except BatchError as exc:
                job_errors.append(str(exc))

        # Record this job's inputs; outputs are checked against
        # every job's inputs after the loop (an output may not
        # overwrite any scene/audio/caption file, its own included).
        for track, what in ((audio, "audio file"),
                            (captions, "caption file")):
            if track is not None and track.path is not None:
                all_inputs.append((track.path.resolve(), where, what))

        frames = None
        if fps is not None and duration is not None:
            frames = max(1, round(duration * fps))
            film_duration = frames / fps
            if audio is not None:
                try:
                    validate_audio(audio, film_duration)
                except AudioError as exc:
                    job_errors.append(f"{where}: {exc}")
            if captions is not None and width is not None:
                try:
                    validate_captions(captions, film_duration,
                                      width=width, height=height,
                                      fps=fps)
                except CaptionError as exc:
                    job_errors.append(f"{where}: {exc}")

        errors.extend(job_errors)
        if job_errors:
            continue
        # No errors for this job means every value resolved.
        assert scene is not None and scene_path is not None
        assert output is not None and fps is not None
        assert duration is not None and width is not None
        assert height is not None and frames is not None
        jobs.append(BatchJob(
            index=index, scene_path=scene_path, scene=scene,
            output=output, fps=fps, width=width, height=height,
            duration=duration, frames=frames, name=name,
            audio=audio, captions=captions))

    for resolved, output, where in all_outputs:
        for input_resolved, input_where, what in all_inputs:
            if resolved == input_resolved:
                errors.append(
                    f"{where}: output {output} would overwrite the "
                    f"{what} of {input_where}")
    if errors:
        raise BatchError("\n".join(f"- {error}" for error in errors))
    return Batch(jobs=jobs, base_dir=base,
                 path=Path(manifest_path)
                 if manifest_path is not None else None)


def load_batch(path: str | Path) -> Batch:
    """Read, validate and load the batch manifest JSON at ``path``."""
    p = Path(path)
    if not p.is_file():
        raise BatchError(f"batch manifest not found: {p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise BatchError(
            f"{p} is not valid JSON: {exc.msg} "
            f"(line {exc.lineno}, column {exc.colno})") from exc
    except UnicodeDecodeError as exc:
        raise BatchError(f"{p} is not valid UTF-8 text: {exc}") from exc
    except OSError as exc:
        raise BatchError(f"cannot read batch manifest {p}: {exc}") \
            from exc
    return parse_batch(data, base_dir=p.parent, manifest_path=p)


def _preflight(batch: Batch) -> None:
    """Re-check a batch right before rendering (or a dry run).

    A batch loaded a moment ago was validated while parsing, but a
    hand-built :class:`Batch`, or files deleted since loading, must
    still fail before anything is written -- never halfway through.
    """
    if not batch.jobs:
        raise BatchError("batch has no jobs; add at least one job")
    seen: dict[Path, str] = {}
    for job in batch.jobs:
        if not isinstance(job.fps, int) or isinstance(job.fps, bool) \
                or not 1 <= job.fps <= 60:
            raise BatchError(
                f"{job.label}: fps must be a whole number 1..60, "
                f"got {job.fps!r}")
        if not isinstance(job.duration, (int, float)) \
                or not math.isfinite(job.duration) \
                or not 0 < job.duration <= _MAX_DURATION:
            raise BatchError(
                f"{job.label}: duration must be > 0 and <= "
                f"{_MAX_DURATION:g} seconds, got {job.duration!r}")
        if job.width % 2 or job.height % 2 \
                or not _MIN_WIDTH <= job.width <= _MAX_WIDTH \
                or not 2 <= job.height <= _MAX_HEIGHT:
            raise BatchError(
                f"{job.label}: output size must be even and within "
                f"{_MAX_WIDTH}x{_MAX_HEIGHT}, got "
                f"{job.width}x{job.height}")
        if job.frames < 1:
            raise BatchError(
                f"{job.label}: frames must be >= 1, got {job.frames}")
        if job.output.suffix.lower() != ".mp4":
            raise BatchError(
                f"{job.label}: output must end in .mp4, "
                f"got {str(job.output)!r}")
        if job.output.is_dir():
            raise BatchError(
                f"{job.label}: output path is a directory: "
                f"{job.output}")
        resolved = job.output.resolve()
        if resolved in seen:
            raise BatchError(
                f"{job.label}: output {job.output} is already "
                f"written by {seen[resolved]}; each job needs its "
                "own output")
        seen[resolved] = job.label
        try:
            if job.audio is not None:
                validate_audio(job.audio, job.film_duration)
            if job.captions is not None:
                validate_captions(job.captions, job.film_duration,
                                  width=job.width, height=job.height,
                                  fps=job.fps)
        except (AudioError, CaptionError) as exc:
            raise BatchError(f"{job.label}: {exc}") from exc


def _job_frame_at(job: BatchJob):
    """The frame function for one job (time-scaled, scaled, captioned)."""
    scene = job.scene

    def frame_at(i: int) -> bytes:
        # Sample the scene by time: frame i sits at i/fps of the
        # film, which is that fraction through the scene's own
        # animation (so a duration override time-scales, and an fps
        # override resamples, exactly like a timeline).
        scene_t = (i / job.fps) / job.duration * scene.duration
        frame = render_frame(scene, scene_t)
        if (job.width, job.height) != (scene.width, scene.height):
            frame = scale_frame(frame, scene.width, scene.height,
                                job.width, job.height)
        if job.captions is not None:
            # Burned in at output size, so caption text stays the
            # size the manifest asked for on the delivered film.
            frame = draw_captions(frame, job.width, job.height,
                                  job.captions, i, job.fps)
        return frame

    return frame_at


def _result_for(job: BatchJob, status: str,
                size_bytes: int | None) -> BatchJobResult:
    return BatchJobResult(
        index=job.index, name=job.name, scene=job.scene_path,
        output=job.output, width=job.width, height=job.height,
        fps=job.fps, frames=job.frames, duration=job.duration,
        status=status, size_bytes=size_bytes, audio=job.audio,
        captions=job.captions)


def render_batch(source: Batch | str | Path,
                 dry_run: bool = False) -> BatchResult:
    """Render every job in a batch (object or manifest path) to MP4.

    Everything is validated before any rendering starts.  With
    ``dry_run`` the validated plan is returned and nothing is
    written -- no outputs, no folders, and ffmpeg is not needed.
    Otherwise each film is encoded to a temporary file beside its
    output and all of them are moved into place only after every
    job succeeds, so a failure leaves every previous output
    untouched and no temporary files behind.
    """
    batch = source if isinstance(source, Batch) else load_batch(source)
    _preflight(batch)
    if dry_run:
        return BatchResult(
            jobs=[_result_for(job, "planned", None)
                  for job in batch.jobs],
            dry_run=True, manifest=batch.path)
    if not shutil.which("ffmpeg"):
        raise BatchError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "encode MP4 (a --dry-run plan needs no ffmpeg)")

    temps: list[tuple[BatchJob, Path]] = []
    created_dirs: list[Path] = []
    try:
        for job in batch.jobs:
            parent = job.output.parent
            missing = []
            ancestor = parent
            while not ancestor.exists() \
                    and ancestor != ancestor.parent:
                missing.append(ancestor)
                ancestor = ancestor.parent
            try:
                if missing:
                    parent.mkdir(parents=True, exist_ok=True)
                    created_dirs.extend(missing)
                fd, tmp_name = tempfile.mkstemp(
                    prefix=f".{job.output.name}.", suffix=".mp4",
                    dir=str(parent))
                os.close(fd)
            except OSError as exc:
                raise BatchError(
                    f"{job.label}: cannot create output folder "
                    f"{parent}: {exc}") from exc
            tmp = Path(tmp_name)
            temps.append((job, tmp))
            try:
                encode_frames(job.width, job.height, job.fps,
                              job.frames, _job_frame_at(job), tmp,
                              duration=job.duration, audio=job.audio)
            except (RenderError, StillError, AudioError,
                    CaptionError) as exc:
                raise BatchError(f"{job.label}: {exc}") from exc
    except BaseException:
        for _job, tmp in temps:
            try:
                tmp.unlink()
            except OSError:
                pass
        # Folders created for a failed batch go away again when
        # they are still empty, so a failure leaves no trace.
        for folder in sorted(created_dirs,
                             key=lambda p: len(p.parts), reverse=True):
            try:
                folder.rmdir()
            except OSError:
                pass
        raise

    results = []
    written: list[str] = []
    for position, (job, tmp) in enumerate(temps):
        try:
            size = tmp.stat().st_size
            os.replace(tmp, job.output)
        except OSError as exc:
            for _job, leftover in temps[position:]:
                try:
                    leftover.unlink()
                except OSError:
                    pass
            note = (f" (already written: {', '.join(written)})"
                    if written else "")
            raise BatchError(
                f"{job.label}: cannot move finished film into "
                f"place at {job.output}: {exc}{note}") from exc
        written.append(str(job.output))
        results.append(_result_for(job, "written", size))
    return BatchResult(jobs=results, dry_run=False,
                       manifest=batch.path)
