# Changelog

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
