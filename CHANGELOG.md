# Changelog

## 0.3.0 — 2026-12-21

- Multi-scene timelines: `python3 -m reelcrew timeline timeline.json
  -o film.mp4` joins HTML scenes listed in a JSON timeline file into
  one MP4. Scene paths resolve relative to the timeline file. Each
  entry is a path string or an object with `file`, an optional
  `duration` override (the scene's animation is time-scaled to fit),
  and an optional `crossfade` into the next scene; a top-level
  `crossfade` sets the default for every join and a top-level `fps`
  the output frame rate (default: first scene's fps). A bare JSON
  list is shorthand for `{"scenes": [...]}`. Total runtime is the
  scene durations minus the crossfade overlaps. Everything is
  validated before any output is written -- missing timeline/scene
  files, invalid JSON, empty scene list, unknown keys, non-positive
  or non-numeric durations, negative crossfades, a crossfade as long
  as a neighbouring scene, a middle scene too short for its two
  fades, a crossfade on the last scene, bad fps, and mismatched
  scene sizes -- with plain errors naming the offending scene. The
  ffmpeg encoding pipe is now shared (`encode_frames`) between
  single-scene and timeline rendering. Python API: `load_timeline()`,
  `parse_timeline()`, `render_timeline()`, `blend_frames()`,
  `Timeline`, `TimelineEntry`, `TimelineResult`, `TimelineError`
  exported from the package.
- Tests for crossfade blending, total-duration/start/frame math,
  duration-override time scaling, relative-path resolution, fps
  handling, the full validation matrix (including that a failed CLI
  run writes no output), and end-to-end MP4 rendering of two scenes
  with a crossfade.
- Beat and handoff helpers (`reelcrew/beats.py`): beat-to-frame math
  that rounds once from each beat's absolute time
  (`offset + beat * 60 / bpm`), so landings never drift the way an
  accumulated rounded frames-per-beat step does; settle-frame
  budgeting (frames a landing must sit still before the beat, rounded
  up, with fit/shortfall reporting per landing and for one hero
  landing); and traveller handoff validation comparing a join's exit
  values against its arrival values within a tolerance, reporting
  mismatches and one-sided values. New CLI:
  `python3 -m reelcrew beats --bpm N --duration S [--fps 24]
  [--offset S] [--settle S] [--every N] [--json]`. Timelines declare
  handoffs per scene (`"exit"` / `"arrival"` number objects, top-level
  `"handoff_tolerance"`); declared joins are validated before any
  output is written and a mismatch fails naming the join and both
  values. Python API: `plan_beats()` / `beat_plan()`, `beat_time()`,
  `beat_frame()`, `frame_for_time()`, `settle_frames()`,
  `hero_landing()`, `validate_handoffs()`, `parse_handoff()`,
  `BeatLanding`, `HeroLanding`, `Handoff`, `HandoffIssue`,
  `HandoffReport`, `BeatError` exported from the package, plus
  `Timeline.handoffs()` / `Timeline.handoff_report()`.
- Tests for absolute-time rounding (including the 100 BPM drift case),
  half-frame rounding, offsets, subdivisions, settle budgeting and
  hero-landing shortfalls, handoff matching/mismatch/tolerance/
  one-sided values, timeline handoff integration, and the `beats`
  CLI in text and JSON modes.

## 0.2.0 — 2026-12-21

- Storyboard contact-sheet export:
  `python3 -m reelcrew storyboard scene.html -o sheet.png
  [--frames 6] [--columns 3] [--thumb-width 320]` samples frames evenly
  across the scene (segment midpoints, so never the opening instant or
  the exact end), shrinks them to thumbnails (nearest-neighbour, aspect
  kept, never upscaled), and tiles them into one PNG grid with a frame
  number + timestamp label on a dark bar under each thumbnail. The PNG
  writer is a small standard-library encoder (`zlib`/`struct`), so a
  storyboard needs no ffmpeg and no image library. Invalid options fail
  with a plain error before any file is written. Python API:
  `storyboard()`, `sample_times()`, `StoryboardResult`,
  `StoryboardError` exported from the package.
- Tests for sampling times, grid math, PNG signature/dimensions/pixels,
  label rendering, invalid options, and the CLI end to end on
  `examples/hello.html`.

## 0.1.0 — Phase 1: engine core

- HTML scene format: one `<section class="scene">` canvas with timed
  `rect` / `circle` / `text` elements in `data-*` attributes, motion with
  easing, opacity and fades, and plain validation errors.
- Renderer: standard-library rasterizer (including a tiny built-in bitmap
  font) piping RGB frames to ffmpeg/libx264 for MP4 output.
- CLI: `python3 -m reelcrew render scene.html -o out.mp4` and
  `python3 -m reelcrew inspect scene.html`.
- QC: `python3 -m reelcrew check scene.html [--json] [--strict]`
  validates a scene and reports likely mistakes before rendering --
  errors (empty scene, fully off-canvas elements, opacity 0, characters
  the built-in font cannot draw, windows containing no frame instant)
  and warnings (blank timeline gaps, static holds over 5s with no
  motion or fade, duplicated overlapping text, faint or
  background-coloured elements, over-long fades, text wider than the
  canvas). Exit codes: 0 = no errors, 1 = errors found (warnings too
  under `--strict`), 2 = command-line usage error; an unparseable scene
  is reported as a single `invalid-scene` error, in JSON too.
- `examples/hello.html` animated example scene.
- Unit tests for parsing, validation, timeline visibility, frame drawing,
  the QC checks and their exit codes, and end-to-end MP4 rendering.
