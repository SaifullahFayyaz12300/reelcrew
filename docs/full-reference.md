# reelcrew

Code-driven video, built in the open one phase at a time.

![Studio crew making a film — rendered by reelcrew](assets/proof.gif)

*Proof film rendered by this engine: the Studio Chat crew at work.*

HTML scenes in, finished video out — captions, audio, loudness and exports.

```sh
python3 -m reelcrew check examples/hello.html
python3 -m reelcrew inspect examples/hello.html
python3 -m reelcrew storyboard examples/hello.html -o sheet.png
python3 -m reelcrew sheet examples/hello.html -o sheet.png --count 9 --cols 3
python3 -m reelcrew sheet examples/hello.html -o sheet.png --at 0.5,1.5,2.5 --width 240
python3 -m reelcrew frame examples/hello.html -o poster.png
python3 -m reelcrew frame examples/hello.html -o poster.png --fraction 0.5 --width 1280
python3 -m reelcrew gif examples/hello.html -o hello.gif
python3 -m reelcrew gif examples/hello.html -o hello.gif --width 480 --fps 12 --colors 128
python3 -m reelcrew webp examples/hello.html -o hello.webp
python3 -m reelcrew webp examples/hello.html -o hello.webp --lossless --captions subs.srt
python3 -m reelcrew apng examples/hello.html -o hello.apng
python3 -m reelcrew apng examples/hello.html -o hello.apng --width 480 --fps 12 --compression 9
python3 -m reelcrew avif examples/hello.html -o hello.avif
python3 -m reelcrew avif examples/hello.html -o hello.avif --width 480 --fps 12 --crf 24 --json
python3 -m reelcrew webm examples/hello.html -o hello.webm
python3 -m reelcrew webm examples/hello.html -o hello.webm --audio music.mp3 --crf 24 --json
python3 -m reelcrew mov examples/hello.html -o hello.mov
python3 -m reelcrew mov examples/hello.html -o hello.mov --profile 4444 --audio music.mp3 --json
python3 -m reelcrew soundtrack examples/hello.html -o hello.wav --audio music.mp3 --audio-fade-out 1
python3 -m reelcrew soundtrack examples/hello.html -o hello.flac --bit-depth 24 --json
python3 -m reelcrew waveform examples/hello.html -o hello-wave.png --audio music.mp3
python3 -m reelcrew waveform examples/hello.html -o hello-wave.png --channels 2 --normalize --json
python3 -m reelcrew loudness examples/hello.html --audio music.mp3 --target -16
python3 -m reelcrew loudness examples/hello.html -o loudness.json --audio music.mp3 --json
python3 -m reelcrew normalize examples/hello.html -o hello-norm.wav --audio music.mp3
python3 -m reelcrew normalize examples/hello.html -o hello-norm.mp3 --audio music.mp3 --target -16 --true-peak-ceiling -2 --json
python3 -m reelcrew silence examples/hello.html --audio music.mp3
python3 -m reelcrew silence examples/hello.html -o silence.json --audio voice.wav --threshold -45 --min-duration 0.25 --json
python3 -m reelcrew peaks examples/hello.html --audio music.mp3
python3 -m reelcrew peaks examples/hello.html -o peaks.csv --audio voice.wav --window 0.05 --json
python3 -m reelcrew crest examples/hello.html --audio music.mp3
python3 -m reelcrew crest examples/hello.html -o crest.csv --audio voice.wav --percentiles 50,95,99 --json
python3 -m reelcrew stereo examples/hello.html --audio music.mp3
python3 -m reelcrew stereo examples/hello.html -o stereo.csv --audio voice.wav --window 1 --json
python3 -m reelcrew offset examples/hello.html --audio music.mp3
python3 -m reelcrew offset examples/hello.html -o offset.csv --audio voice.wav --window 1 --json
python3 -m reelcrew clipping examples/hello.html --audio music.mp3
python3 -m reelcrew clipping examples/hello.html -o clipping.csv --audio voice.wav --window 1 --json
python3 -m reelcrew spectrum examples/hello.html --audio music.mp3
python3 -m reelcrew spectrum examples/hello.html -o spectrum.csv --audio voice.wav --fft-size 8192 --json
python3 -m reelcrew zerocross examples/hello.html --audio music.mp3
python3 -m reelcrew zerocross examples/hello.html -o zerocross.csv --audio voice.wav --channels 1 --json
python3 -m reelcrew envelope examples/hello.html --audio music.mp3
python3 -m reelcrew envelope examples/hello.html -o envelope.csv --audio voice.wav --window 0.05 --json
python3 -m reelcrew pitch examples/hello.html --audio music.mp3
python3 -m reelcrew pitch examples/hello.html -o pitch.csv --audio voice.wav --window 0.1 --json
python3 -m reelcrew tempo examples/hello.html --audio music.mp3
python3 -m reelcrew tempo examples/hello.html -o tempo.csv --audio music.mp3 --max-bpm 180 --json
python3 -m reelcrew key examples/hello.html --audio music.mp3
python3 -m reelcrew key examples/hello.html -o key.csv --audio music.mp3 --json
python3 -m reelcrew svg examples/hello.html -o hello.svg
python3 -m reelcrew svg examples/hello.html -o poster.svg --at 1.5 --transparent
python3 -m reelcrew frames examples/hello.html -o frames.zip
python3 -m reelcrew frames examples/hello.html -o frames --fps 12 --width 480 --json
python3 -m reelcrew spritesheet examples/hello.html -o atlas.png --fps 12 --width 320
python3 -m reelcrew render examples/hello.html -o hello.mp4
python3 -m reelcrew render examples/hello.html -o hello.mp4 --audio music.mp3 --audio-volume 0.8 --audio-fade-out 1
python3 -m reelcrew timeline timeline.json -o film.mp4 --audio music.mp3 --audio-loop
python3 -m reelcrew render examples/hello.html -o hello.mp4 --captions subs.srt
python3 -m reelcrew timeline timeline.json -o film.mp4 --captions subs.srt --caption-size 28
python3 -m reelcrew captions examples/hello.html -o hello.srt
python3 -m reelcrew captions examples/hello.html -o hello.vtt
python3 -m reelcrew captions examples/hello.html --format vtt
python3 -m reelcrew palette examples/hello.html
python3 -m reelcrew palette examples/hello.html --format css -o palette.css
python3 -m reelcrew chapters examples/hello.html
python3 -m reelcrew chapters examples/hello.html -o chapters.ffmeta --min-gap 10
python3 -m reelcrew transcript examples/hello.html
python3 -m reelcrew transcript examples/hello.html -o transcript.md --title Hello
python3 -m reelcrew shotlist examples/hello.html
python3 -m reelcrew shotlist examples/hello.html -o shots.csv --kind text
python3 -m reelcrew beats --bpm 120 --duration 30 --fps 24 --settle 0.25
python3 -m reelcrew batch batch.json --dry-run
python3 -m reelcrew batch batch.json --json
```

## Scene format

One `<section class="scene">` describes the canvas; child elements are
timed shapes and text. Everything lives in `data-*` attributes, so scenes
are readable and diffable, and rendering needs no JavaScript.

```html
<section class="scene" data-width="640" data-height="360" data-fps="24"
         data-duration="3" data-background="#10131a">
  <div data-kind="circle" data-start="0" data-end="3"
       data-x="320" data-y="330" data-y2="150" data-r="46"
       data-easing="ease-out" data-color="#f2c14e"></div>
  <h1 data-kind="text" data-start="0.3" data-end="3" data-fade="0.4"
      data-x="320" data-y="52" data-size="42" data-align="center"
      data-color="#ffffff">HELLO REELCREW</h1>
</section>
```

- Canvas: `data-width`, `data-height` (both even), `data-fps`,
  `data-duration` (seconds), `data-background` (`#rgb` / `#rrggbb`).
- Kinds: `rect` (`data-w`, `data-h`), `circle` (`data-r`, x/y is the
  centre), `text` (inner text, `data-size`, `data-align` left/center/right).
- Timing: `data-start` / `data-end` in seconds; an element is visible for
  `start <= t < end`.
- Motion: `data-x2` / `data-y2` end position, `data-easing`
  linear/ease-in/ease-out/ease-in-out.
- Look: `data-color`, `data-opacity` (0-1), `data-fade` (fade in/out
  seconds).

Invalid scenes fail with a plain error naming the element and attribute,
before any rendering starts.

## Quality check

`python3 -m reelcrew check scene.html` goes one step further than
parsing: it flags scenes that would render, but probably not as intended.
Add `--json` for a machine-readable report, `--strict` to fail on
warnings too.

- **Errors** (the video would be wrong): an empty scene; an element
  entirely off-canvas for its whole window (motion counts -- sweeping
  into view is fine); `data-opacity="0"`; text using characters the
  built-in font cannot draw (they would render as `?`); an element whose
  time window contains no frame instant at the scene's fps, so it never
  appears.
- **Warnings** (probably a mistake, sometimes intentional): blank gaps in
  the timeline where nothing is visible; a static hold longer than 5s
  with no motion and no fade; the same text drawn over itself at the
  same time; near-invisible opacity; an element coloured exactly like
  the background; a fade so long the element never reaches full opacity;
  text wider than the canvas.

Exit codes: `0` = no errors (warnings alone still pass), `1` = errors
found (or warnings, with `--strict`), `2` = command-line usage error.
A scene that does not parse is reported as a single `invalid-scene`
error, so `--json` always prints the same report shape.

## Storyboard contact sheet

`python3 -m reelcrew storyboard scene.html -o sheet.png` samples frames
evenly across the scene and tiles them into one PNG grid, each thumbnail
labelled with its frame number and timestamp on a dark bar. It is the
fast way to judge a whole scene at a glance -- pacing, blank gaps, text
timing -- before rendering or scrubbing a video. No `ffmpeg` needed: the
PNG is written by a small standard-library encoder.

- Sampling takes the midpoint of each equal segment of the duration, so
  the first frame is never the (often empty) opening instant and the
  last is never the exact end, where everything has already left.
- Options: `--frames 6` (1-120), `--columns 3` (1-12, no more than the
  frame count), `--thumb-width 320` (48-1920; thumbnails keep the scene's
  aspect ratio and never upscale past the scene's own width).
- Invalid options fail with a plain error and exit code `1`, before any
  file is written.

## Contact sheet of chosen moments

`python3 -m reelcrew sheet scene.html -o sheet.png` is the reviewer's
contact sheet: a PNG grid of exact frames -- every tile is a frame the
film really contains, snapped to the frame grid like the still export,
never an in-between picture -- for checking specific beats, cuts or
caption cues side by side. No `ffmpeg` needed.

```sh
python3 -m reelcrew sheet scene.html -o sheet.png
python3 -m reelcrew sheet scene.html -o sheet.png --count 12 --cols 4 --width 240
python3 -m reelcrew sheet scene.html -o sheet.png --at 0.5,1.5,2.5 --captions subs.srt
python3 -m reelcrew sheet scene.html -o sheet.png --at 0,2.9 --no-labels --gap 0
```

- Pick the tiles one way: `--count N` (default 9, 1-120, no more than
  the scene's frame count) samples evenly -- segment midpoints snapped
  to distinct frames -- or `--at SECONDS,...` names explicit instants,
  each snapped to its containing frame; instants landing on the same
  frame, or at/past the exact end (which has no frame), are errors.
  Tiles keep the order given.
- `--cols N` (1-12, no more than the tile count) sets the grid;
  the default is near-square. `--width PX` (48-1920) is the tile width,
  aspect ratio kept (default 320, or the scene width when smaller; an
  explicit width may upscale). Shrinking area-averages like the still
  export, so thin lines fade instead of vanishing; enlarging is
  nearest-neighbour, so flat colours stay crisp.
- Each tile is labelled `F<frame> <time>S` on a dark bar;
  `--no-labels` gives a clean grid. `--gap PX` (0-64, default 8) sets
  the margin/gutter and `--background COLOUR` the sheet colour behind
  the tiles (default `#181a20`).
- `--captions subs.srt` (with the usual `--caption-size`,
  `--caption-position`, `--caption-margin`) burns each frame's cue
  into its tile exactly as the MP4 does, so caption timing can be
  reviewed on one sheet.
- Everything is validated before any output is written, and the PNG
  lands via a temporary file moved into place, so a failed export
  never clobbers a previous sheet. Python API: `export_sheet()`,
  `sheet_plan()`, `sheet_png()`, `parse_sheet_times()`, `SheetPlan`,
  `SheetResult`, `SheetError`.

## Single-frame still (poster / thumbnail)

`python3 -m reelcrew frame scene.html -o poster.png` exports one
chosen frame as a PNG -- the poster, thumbnail or social preview a
published film needs. It comes from the same rasterizer as the MP4
render, so the still is a frame the film really contains, never a
re-render at an instant between frames. No `ffmpeg` needed.

```sh
python3 -m reelcrew frame scene.html -o poster.png
python3 -m reelcrew frame scene.html -o poster.png --at 1.5
python3 -m reelcrew frame scene.html -o poster.png --frame 36 --width 1280
python3 -m reelcrew frame scene.html -o poster.png --fraction 0.5 --captions subs.srt
```

- Pick the frame one way (at most one selector): `--frame N` is frame
  `N` itself (`0` is the first); `--at SECONDS` is the frame
  containing that instant, snapped to the frame grid; `--fraction F`
  (`0 <= F < 1`) is the frame at that fraction of the duration, so
  `0.5` is halfway without arithmetic. With no selector the middle
  frame is used -- the opening instant is often blank and the exact
  end has already left, so `--at` at the duration and `--fraction 1`
  are errors, not blank posters.
- `--width PX` (16-3840) rescales keeping the aspect ratio; the
  default is the scene's own width. Shrinking area-averages, so thin
  lines fade instead of vanishing; enlarging is nearest-neighbour, so
  flat colours and the bitmap font stay crisp.
- `--captions subs.srt` (with the usual `--caption-size`,
  `--caption-position`, `--caption-margin`) burns the cue for that
  frame in exactly as the MP4 does, drawn at scene size before any
  scaling -- a poster that matches the film, captions included.
- Everything is validated before any output is written -- a frame
  past the end, an instant outside the scene, two selectors, a bad
  width, or captions timed past the film -- with a plain error and no
  partial file; the PNG lands via a temporary file moved into place,
  so a failed export never clobbers a previous still. Python API:
  `export_still()`, `still_plan()`, `still_png()`, `scale_frame()`,
  `StillPlan`, `StillResult`, `StillError`.

## Animated GIF export

`python3 -m reelcrew gif scene.html -o preview.gif` exports one scene
as an animated GIF -- the preview that plays inline in READMEs,
issues and chat with no player and no click. Frames come from the
same rasterizer as the MP4 render, and the palette is built from the
actual frames (ffmpeg `palettegen`/`paletteuse` in one pass), so flat
scene colours stay exact instead of being forced into a generic web
palette.

```sh
python3 -m reelcrew gif scene.html -o preview.gif
python3 -m reelcrew gif scene.html -o preview.gif --width 480 --fps 12 --colors 128 --loop 0
python3 -m reelcrew gif scene.html -o clip.gif --start 1.5 --duration 2 --dither none
```

- Defaults are preview-sized, because GIFs grow fast: `--fps` is a
  cap (default 15, never above the scene's own fps -- no invented
  frames) and `--width` defaults to the scene width capped at 640px,
  aspect ratio kept. An explicit width (16-1920) may upscale.
- `--loop N` is the GIF loop count: `0` (the default) loops forever.
  `--colors N` caps the palette at 2-256 colours (fewer colours make
  a smaller file); `--dither` is `sierra2_4a` (the default), `bayer`,
  `floyd_steinberg`, or `none` (best for flat colours).
- `--start SECONDS` / `--duration SECONDS` trim a window out of the
  scene; the window must fit inside the scene.
- Everything is validated before any output is written -- bad fps,
  width, loop, colours, dither, or a trim window running past the
  scene end, or a GIF over 3600 frames -- with a plain error and no
  partial file. The encode goes to a temporary file moved into place
  only on success, so a failed export never clobbers a previous GIF.
  Python API: `export_gif()`, `gif_plan()`, `build_gif_command()`,
  `GifPlan`, `GifResult`, `GifError`.

## Animated WebP export

`python3 -m reelcrew webp scene.html -o preview.webp` exports one
scene as an animated WebP -- the modern inline preview: it plays in
browsers, READMEs and chat like a GIF, but with true colour instead
of a 256-colour palette and typically a much smaller file. Frames
come from the same rasterizer as the MP4 render, encoded with
ffmpeg's `libwebp_anim`.

```sh
python3 -m reelcrew webp scene.html -o preview.webp
python3 -m reelcrew webp scene.html -o preview.webp --width 480 --fps 12 --quality 90
python3 -m reelcrew webp scene.html -o clip.webp --lossless --start 1.5 --duration 2
python3 -m reelcrew webp scene.html -o clip.webp --captions subs.srt
```

- Defaults are preview-sized but less stingy than GIF, because WebP
  compresses far better: `--fps` is a cap (default 24, never above
  the scene's own fps -- no invented frames) and `--width` defaults
  to the scene width capped at 960px, aspect ratio kept. An explicit
  width (16-1920) may upscale.
- `--quality N` is 0-100 (default 80; higher is sharper and larger).
  `--lossless` keeps every pixel exact -- quality then sets
  compression effort only, and the preset is not passed, because
  libwebp presets reset the lossless flag and would silently make
  the export lossy. `--preset` picks libwebp's content tuning:
  `drawing` (default, flat shapes and text), `photo`, `picture`,
  `icon`, `text`, `default` or `none`.
- `--loop N` is the animation loop count: `0` (the default) loops
  forever. `--start SECONDS` / `--duration SECONDS` trim a window
  out of the scene; the window must fit inside the scene.
- `--captions subs.srt` (plus the usual caption options) burns each
  frame's cue into the animation exactly as the MP4 does; captions
  timed past the scene end are an error.
- Everything is validated before any output is written -- bad fps,
  width, loop, quality, preset, or a trim window running past the
  scene end, or a WebP over 3600 frames -- with a plain error and no
  partial file. The encode goes to a temporary file moved into place
  only on success, so a failed export never clobbers a previous
  WebP. Python API: `export_webp()`, `webp_plan()`,
  `build_webp_command()`, `WebpPlan`, `WebpResult`, `WebpError`.

## Animated PNG (APNG) export

`python3 -m reelcrew apng scene.html -o preview.apng` exports one
scene as an animated PNG -- the lossless inline preview: it plays in
browsers and chat like a GIF, but every frame is a true-colour PNG,
so there is no 256-colour palette and no lossy artefacts, and a
viewer that does not animate it still shows the first frame as an
ordinary PNG. Frames come from the same rasterizer as the MP4
render, encoded with ffmpeg's `apng` encoder.

```sh
python3 -m reelcrew apng scene.html -o preview.apng
python3 -m reelcrew apng scene.html -o preview.apng --width 480 --fps 12 --compression 9
python3 -m reelcrew apng scene.html -o clip.apng --start 1.5 --duration 2 --loop 3
python3 -m reelcrew apng scene.html -o clip.apng --captions subs.srt
```

- Defaults are GIF-sized, because lossless PNG frames grow fast:
  `--fps` is a cap (default 15, never above the scene's own fps --
  no invented frames) and `--width` defaults to the scene width
  capped at 640px, aspect ratio kept. An explicit width (16-1920)
  may upscale.
- `--compression N` is the zlib effort per frame, 0-9 (default 6):
  higher is smaller and slower and never changes a pixel -- APNG is
  always lossless.
- `--loop N` means the same as in the GIF and WebP exports: `0`
  (the default) loops forever and `N` loops N more times after the
  first play (written as N + 1 in APNG's play-count field, so the
  largest loop is 65534). `--start SECONDS` / `--duration SECONDS`
  trim a window out of the scene; the window must fit inside the
  scene.
- `--captions subs.srt` (plus the usual caption options) burns each
  frame's cue into the animation exactly as the MP4 does; captions
  timed past the scene end are an error.
- Everything is validated before any output is written -- bad fps,
  width, loop, compression, or a trim window running past the scene
  end, or an APNG over 3600 frames -- with a plain error and no
  partial file. The encode goes to a temporary file moved into place
  only on success, so a failed export never clobbers a previous
  APNG. Python API: `export_apng()`, `apng_plan()`,
  `build_apng_command()`, `ApngPlan`, `ApngResult`, `ApngError`.

## Animated AVIF export

`python3 -m reelcrew avif scene.html -o preview.avif` exports one
scene as an animated AVIF -- AV1 compression in an image container,
so it plays in modern browsers like a GIF or WebP but typically far
smaller than either at the same quality, with true colour instead
of a 256-colour palette. The trade-off is encode time: AV1 is slow
to encode, which is why `--speed` exists. Frames come from the
same rasterizer as the MP4 render, encoded with ffmpeg's
`libaom-av1` at full-chroma 4:4:4, so flat colour and text edges
stay crisp (and odd output sizes stay legal).

```sh
python3 -m reelcrew avif scene.html -o preview.avif
python3 -m reelcrew avif scene.html -o preview.avif --width 480 --fps 12 --crf 24
python3 -m reelcrew avif scene.html -o clip.avif --start 1.5 --duration 2 --loop 3
python3 -m reelcrew avif scene.html -o clip.avif --captions subs.srt --json
```

- Defaults match WebP's, because AVIF compresses so well: `--fps`
  is a cap (default 24, never above the scene's own fps -- no
  invented frames) and `--width` defaults to the scene width
  capped at 960px, aspect ratio kept. An explicit width (16-1920)
  may upscale.
- `--crf N` is the constant-quality target, 0-63 (default 32):
  lower is sharper and larger, and 0 is lossless. `--speed N` is
  the encode speed, 0-8 (default 6): higher is faster and a little
  larger, lower squeezes harder and is much slower.
- `--loop N` means the same as in the other preview exports: `0`
  (the default) loops forever and `N` loops N more times after the
  first play. `--start SECONDS` / `--duration SECONDS` trim a
  window out of the scene; the window must fit inside the scene.
- `--captions subs.srt` (plus the usual caption options) burns each
  frame's cue into the animation exactly as the MP4 does; captions
  timed past the scene end are an error. `--json` prints the export
  summary (or the error) as JSON.
- Everything is validated before any output is written -- bad fps,
  width, loop, crf, speed, or a trim window running past the scene
  end, or an AVIF over 3600 frames -- with a plain error and no
  partial file. The encode goes to a temporary file moved into
  place only on success, so a failed export never clobbers a
  previous AVIF, and the scene file itself is never overwritten.
  Python API: `export_avif()`, `avif_plan()`,
  `build_avif_command()`, `AvifPlan`, `AvifResult`, `AvifError`.

## WebM film export

`python3 -m reelcrew webm scene.html -o film.webm` exports one
scene as a WebM film -- VP9 video in the open web-native
container, so it plays directly in browsers and typically comes
out smaller than the MP4 at the same quality, which makes it the
natural file for embedding a scene in a page. Unlike the looping
image previews it is a film: it keeps the scene's own frame rate
and size by default, and it can carry an audio track (encoded as
Opus) and burned-in captions, exactly as the MP4 render does.
Frames come from the same rasterizer as the MP4, encoded with
ffmpeg's `libvpx-vp9` at `yuv420p`, the pixel format browsers
expect.

```sh
python3 -m reelcrew webm scene.html -o film.webm
python3 -m reelcrew webm scene.html -o film.webm --width 960 --fps 24 --crf 24
python3 -m reelcrew webm scene.html -o clip.webm --start 1.5 --duration 2 --lossless
python3 -m reelcrew webm scene.html -o film.webm --audio music.mp3 --captions subs.srt --json
```

- `--fps` is a cap (default: the scene's own fps, never above it
  -- no invented frames) and `--width` defaults to the scene
  width, aspect ratio kept; an explicit width (16-3840) may
  upscale. Both output dimensions are rounded down to even
  numbers, which `yuv420p` requires. `--start SECONDS` /
  `--duration SECONDS` trim a window out of the scene; the window
  must fit inside the scene.
- `--crf N` is the constant-quality target, 0-63 (default 31):
  lower is sharper and larger. `--lossless` encodes every pixel
  exactly instead (it cannot be combined with `--crf`).
  `--speed N` is the encode speed, 0-8 (default 4): higher is
  faster and a little larger.
- `--audio music.mp3` (plus the usual `--audio-volume`,
  `--audio-fade-in/out` and `--audio-loop` options) muxes one
  track into the film as Opus at `--audio-bitrate` kbit/s
  (32-320, default 128), trimmed, padded with silence or looped
  to the exported window exactly as in the MP4; without it the
  WebM is silent. `--captions subs.srt` burns each frame's cue
  into the picture; captions timed past the scene end are an
  error. `--json` prints the export summary (or the error) as
  JSON.
- Everything is validated before any output is written -- bad
  fps, width, crf, speed or audio bitrate, a trim window running
  past the scene end, or a WebM over 18000 frames -- with a plain
  error and no partial file. The encode goes to a temporary file
  moved into place only on success, so a failed export never
  clobbers a previous WebM, and the scene file itself is never
  overwritten. Python API: `export_webm()`, `webm_plan()`,
  `build_webm_command()`, `WebmPlan`, `WebmResult`, `WebmError`.

## ProRes MOV editing export

`python3 -m reelcrew mov scene.html -o film.mov` exports one
scene as a ProRes MOV -- the frame-exact editing intermediate
DaVinci Resolve, Premiere Pro, Final Cut and CapCut desktop cut
with. Every frame is stored on its own (intra-frame), so the
file scrubs, trims and re-encodes on a timeline without the
quality loss a delivery codec (MP4/WebM) would cost; export
delivery files from the editor afterwards. Like the MP4 and
WebM it is a film, not a looping preview: it keeps the scene's
own frame rate and size by default, and it can carry an audio
track (stored as uncompressed PCM, the timeline standard) and
burned-in captions, exactly as the MP4 render does. Frames come
from the same rasterizer as the MP4, encoded with ffmpeg's
`prores_ks` at 10-bit.

```sh
python3 -m reelcrew mov scene.html -o film.mov
python3 -m reelcrew mov scene.html -o film.mov --profile lt --width 960 --fps 24
python3 -m reelcrew mov scene.html -o clip.mov --start 1.5 --duration 2 --profile 4444
python3 -m reelcrew mov scene.html -o film.mov --audio music.mp3 --captions subs.srt --json
```

- `--profile NAME` picks the ProRes flavour (default `hq`, the
  high-quality master most timelines want): `proxy` and `lt`
  are the small offline-editing profiles, `standard` the
  everyday one, and `4444` / `4444xq` keep full 4:4:4 chroma
  (no colour subsampling, so coloured text edges stay exact)
  at the largest sizes. The 4:2:2 profiles encode as 10-bit
  `yuv422p10le`, the 4444 profiles as 10-bit `yuv444p10le`.
- `--fps` is a cap (default: the scene's own fps, never above
  it -- no invented frames) and `--width` defaults to the scene
  width, aspect ratio kept; an explicit width (16-3840) may
  upscale. Both output dimensions are rounded down to even
  numbers, which 4:2:2 chroma requires. `--start SECONDS` /
  `--duration SECONDS` trim a window out of the scene; the
  window must fit inside the scene.
- `--audio music.mp3` (plus the usual `--audio-volume`,
  `--audio-fade-in/out` and `--audio-loop` options) muxes one
  track into the film as PCM (stereo, 48 kHz), trimmed, padded
  with silence or looped to the exported window exactly as in
  the MP4; without it the MOV is silent. `--captions subs.srt`
  burns each frame's cue into the picture; captions timed past
  the scene end are an error. `--json` prints the export
  summary (or the error) as JSON.
- Everything is validated before any output is written -- bad
  fps, width or profile, a trim window running past the scene
  end, or a MOV over 18000 frames -- with a plain error and no
  partial file. The encode goes to a temporary file moved into
  place only on success, so a failed export never clobbers a
  previous MOV, and the scene file itself is never overwritten.
  Python API: `export_mov()`, `mov_plan()`,
  `build_mov_command()`, `MovPlan`, `MovResult`, `MovError`,
  `MOV_PROFILES`.

## Soundtrack export

`python3 -m reelcrew soundtrack scene.html -o film.wav --audio
music.mp3` exports the scene's fitted soundtrack on its own --
the exact music/voice bed as it sits under the film, already
trimmed, padded with silence (or looped), volume-adjusted and
faded to the scene's length, for an editor, a podcast cut, a
loudness check or a separate upload. With no `--audio` it
exports digital silence of exactly the scene's length: a sync
placeholder an editor can lay under the picture and replace,
aligned from sample zero.

```sh
python3 -m reelcrew soundtrack scene.html -o film.wav --audio music.mp3
python3 -m reelcrew soundtrack scene.html -o film.flac --audio music.mp3 --bit-depth 24 --title "Main Theme"
python3 -m reelcrew soundtrack scene.html -o film.mp3 --audio voice.wav --channels 1 --bitrate 128
python3 -m reelcrew soundtrack scene.html -o silence.wav
```

- The format comes from the output extension: `.wav`
  (uncompressed PCM, the editing/mastering standard), `.flac`
  (lossless, roughly half the size) or `.mp3` (small lossy file
  for sharing). `--format` may name it explicitly but must
  agree with the extension, so a file never lies about what it
  contains.
- `--bit-depth 16|24` (default 16) belongs to WAV/FLAC and
  `--bitrate KBPS` (32-320, default 192) to MP3; giving one to
  the wrong format is an error, never silently ignored.
  `--sample-rate HZ` defaults to 48000, the video standard
  (8000-192000 from the usual rates; MP3 at most 48000), and
  `--channels 1|2` defaults to stereo -- mono suits a voice
  track. `--title TEXT` is stored as file metadata.
- `--audio music.mp3` takes the usual `--audio-volume`,
  `--audio-fade-in/out` and `--audio-loop` options, fitted to
  the exported window exactly as in the MP4; `--start SECONDS`
  / `--duration SECONDS` trim a window out of the scene, and
  the soundtrack spans that window sample-exactly. `--json`
  prints the export summary (or the error) as JSON.
- Everything is validated before any output is written -- bad
  format, sample rate, channels, depth/bitrate combination, a
  trim window running past the scene end, fades longer than
  the window, or a soundtrack over an hour -- with a plain
  error and no partial file. The encode goes to a temporary
  file moved into place only on success, so a failed export
  never clobbers a previous soundtrack, the source audio file,
  or the scene file itself. Python API: `export_soundtrack()`,
  `soundtrack_plan()`, `build_soundtrack_command()`,
  `infer_soundtrack_format()`, `SoundtrackPlan`,
  `SoundtrackResult`, `SoundtrackError`, `SOUNDTRACK_FORMATS`,
  `SOUNDTRACK_SAMPLE_RATES`.


## Waveform export

`python3 -m reelcrew waveform scene.html -o film-wave.png --audio
music.mp3` draws the scene's fitted soundtrack as a PNG -- the
exact track as it sits under the film (trimmed, padded with
silence or looped, volume-adjusted and faded to the scene, or
to a `--start`/`--duration` trim window), for a README, a
review note, or spotting where the voice/music lands against
the picture. With no `--audio` it draws the silence placeholder:
a flat centre line of exactly the scene's length.

```sh
python3 -m reelcrew waveform scene.html -o film-wave.png --audio music.mp3
python3 -m reelcrew waveform scene.html -o film-wave.png --audio voice.wav --channels 2 --normalize
python3 -m reelcrew waveform scene.html -o film-wave.png --audio music.mp3 --style envelope --markers chapters
python3 -m reelcrew waveform silence.html -o silence-wave.png --width 800 --height 160
```

- `--width PX` (64-8000, default 1200) and `--height PX`
  (32-2000, default 240) size the picture; each pixel column
  shows the min/max sample range that falls in it
  (`--style bars`, the default) or a symmetric peak outline
  (`--style envelope`), with a paler RMS overlay unless
  `--no-rms`. `--channels 1` (default) draws one mono mixdown
  lane, `--channels 2` left/right lanes.
- The scale is absolute by default -- full height is digital
  full scale, so a quiet track looks quiet and a clipping one
  (volume above 1) flattens at the edges; `--normalize`
  stretches the loudest sample to full height instead.
  `--background`, `--color` and `--marker-color` take `#rgb` /
  `#rrggbb` / basic colour names.
- `--markers both` (default) draws chapter markers
  (full-height lines with titles, derived exactly as the
  chapters export derives them) and caption markers (shorter
  lines at each subtitle cue's start); `chapters`, `captions`
  and `none` narrow that, and a scene with no timed text
  simply draws none. Time labels sit under the wave unless
  `--no-labels`.
- `--audio music.mp3` takes the usual `--audio-volume`,
  `--audio-fade-in/out` and `--audio-loop` options, fitted to
  the exported window exactly as in the MP4 and the soundtrack
  export. `--json` prints the export summary (peak, RMS,
  silence, marker list) or the error as JSON.
- Everything is validated before any output is written -- bad
  size, channels, style, markers or colour, a trim window
  running past the scene end, fades longer than the window, or
  a waveform over an hour -- with a plain error and no partial
  file. The PNG lands via a temporary file moved into place
  only on success, so a failed export never clobbers a
  previous waveform, the source audio file, or the scene file
  itself. Python API: `export_waveform()`, `waveform_plan()`,
  `build_waveform_command()`, `peaks_from_pcm()`,
  `draw_waveform()`, `WaveformPlan`, `WaveformResult`,
  `WaveformMarker`, `WaveformError`, `WAVEFORM_STYLES`,
  `WAVEFORM_MARKERS`.

## Loudness measurement

`python3 -m reelcrew loudness scene.html --audio music.mp3`
measures the scene's fitted soundtrack -- the exact track as
it sits under the film (trimmed, padded with silence or
looped, volume-adjusted and faded to the scene, or to a
`--start`/`--duration` trim window) -- so a mix can be checked
against a platform target before uploading. With no `--audio`
it measures the exact-length silence placeholder and reports
honestly silent numbers (loudness/dBFS values are null in
JSON, never a fake floor).

```sh
python3 -m reelcrew loudness scene.html --audio music.mp3 --target -16
python3 -m reelcrew loudness scene.html -o loudness.json --audio music.mp3 --json
python3 -m reelcrew loudness scene.html -o loudness.txt --audio voice.wav --channels 1
python3 -m reelcrew loudness scene.html --audio music.mp3 --start 10 --duration 30
```

- Integrated loudness in LUFS is K-weighted with absolute
  (-70 LUFS) and relative (-10 LU) gating over 400 ms blocks
  in the spirit of ITU-R BS.1770 -- an approximation (mono/
  left/right weights of 1.0, no surround weighting) that
  tracks a broadcast meter closely for mono/stereo.
  Momentary (400 ms) and short-term (3 s) maxima come with it.
- RMS and sample peak (linear and dBFS), a true-peak estimate
  from 4x cubic interpolation between samples, crest factor,
  and per-channel RMS/peak/true-peak/DC-offset/clipped counts.
  Silence is the share of the window in runs of at least
  50 ms under `--silence-threshold DBFS` (default -60, so a
  loud tone's zero crossings never count), with longest,
  leading and trailing silent runs -- the padded tail of a
  short track shows up there. Clipped samples (at/over 0.999
  full scale) are counted overall and per channel.
- `--target LUFS` (-70..0) adds the gain that would hit the
  target and the true peak that gain would produce, so a
  too-quiet mix and a would-clip fix are both visible.
  `--channels 1|2` defaults to stereo and `--sample-rate HZ`
  to 48000. The report prints as text, as JSON with `--json`,
  and/or to a `-o` report file (`.json` or `.txt`).
- Everything is validated before any output is written -- bad
  channels, sample rate, threshold, target, a trim window
  running past the scene end, fades longer than the window,
  or a window over an hour -- with a plain error and no
  partial file. Decoding is the only ffmpeg step; measuring
  is a streaming pure-Python pass that keeps only 100 ms block
  energies, so long windows never buffer the whole track.
  The report lands via a temporary file moved into place only
  on success, so a failed measurement never clobbers a
  previous report, the source audio file, or the scene file
  itself. Python API: `measure_loudness()`, `measure_pcm()`,
  `loudness_plan()`, `build_loudness_command()`,
  `format_loudness_report()`, `infer_report_format()`,
  `LoudnessPlan`, `LoudnessResult`, `ChannelStats`,
  `LoudnessError`, `LOUDNESS_REPORT_FORMATS`,
  `LOUDNESS_SAMPLE_RATES`.


## Loudness-normalized soundtrack export

`python3 -m reelcrew normalize scene.html -o film.wav --audio
music.mp3` exports the scene's fitted soundtrack -- the exact
track as it sits under the film (trimmed, padded with silence
or looped, volume-adjusted and faded to the scene, or to a
`--start`/`--duration` trim window) -- loudness-normalized to
a target integrated loudness, so the file lands at a
platform level without a separate mastering step. With no
`--audio` it exports the exact-length silence placeholder
unchanged: no gain can normalize silence, so the gain is
0 dB and the loudness numbers are null, never a fake floor.

```sh
python3 -m reelcrew normalize scene.html -o film.wav --audio music.mp3
python3 -m reelcrew normalize scene.html -o film.mp3 --audio music.mp3 --target -16 --true-peak-ceiling -2
python3 -m reelcrew normalize scene.html -o voice.flac --audio voice.wav --channels 1 --bit-depth 24 --json
python3 -m reelcrew normalize scene.html -o silence.wav
```

- `--target LUFS` (-70..0, default -14, the level most
  streaming/video platforms aim for) is measured on the
  fitted track exactly as the loudness command measures it
  (K-weighted, gated, approximate LUFS), and one constant
  gain -- target minus measured -- is applied after the
  fitting, so fades keep their shape.
- `--true-peak-ceiling DBTP` (alias `--ceiling`, -20..0,
  default -1) caps that gain so the estimated true peak
  after it never exceeds the ceiling: a quiet-but-peaky
  track is lifted only as far as its peaks allow, and peaks
  already over the ceiling are pulled down to it. The
  summary says whether the ceiling capped the gain
  (`capped yes/no`, `gain_capped` in JSON), with the
  measured loudness before, the estimated loudness after
  (measured plus gain; a lossy MP3 encode can nudge peaks
  slightly), the applied gain in dB, and the true peak
  before/after estimate.
- The format comes from the output extension -- `.wav`,
  `.flac` or `.mp3`, as in the soundtrack export, with the
  same `--format` (must agree with the extension),
  `--bit-depth 16|24` (WAV/FLAC), `--bitrate KBPS` (32-320,
  MP3), `--channels 1|2` (default stereo), `--title TEXT`
  metadata and `--json` summary/error options.
  `--sample-rate HZ` defaults to 48000 and takes the
  loudness command's rates, since the track is measured at
  the rate it is exported at.
- Everything is validated before any output is written --
  bad format, target, ceiling, sample rate, channels,
  depth/bitrate combination, a trim window running past the
  scene end, or fades longer than the window -- with a
  plain error and no partial file. The encode goes to a
  temporary file moved into place only on success, so a
  failed export never clobbers a previous file, the source
  audio file, or the scene file itself. Python API:
  `export_normalized()`, `normalize_plan()`,
  `build_normalize_command()`, `gain_for_target()`,
  `NormalizePlan`, `NormalizeResult`, `NormalizeError`,
  `NORMALIZE_FORMATS`, `NORMALIZE_SAMPLE_RATES`,
  `DEFAULT_TARGET_LUFS`, `DEFAULT_TRUE_PEAK_CEILING_DB`.


## Silent-range detection

`python3 -m reelcrew silence scene.html --audio music.mp3`
finds every silent range in the scene's fitted soundtrack --
the exact track as it sits under the film (trimmed, padded
with silence or looped, volume-adjusted and faded to the
scene, or to a `--start`/`--duration` trim window) -- so dead
air, a padded tail, a gap between voice takes, or a fade that
drops under the floor too early can be located and trimmed or
filled. With no `--audio` it scans the exact-length silence
placeholder and reports the whole window as one range.

```sh
python3 -m reelcrew silence scene.html --audio music.mp3
python3 -m reelcrew silence scene.html -o silence.json --audio voice.wav --threshold -45 --min-duration 0.25 --json
python3 -m reelcrew silence scene.html -o silence.txt --audio voice.wav --channels 1
python3 -m reelcrew silence scene.html --audio music.mp3 --start 10 --duration 30
```

- A frame is silent when every channel sits under
  `--threshold DBFS` (alias `--silence-threshold`, -120..0,
  default -50); a range is a maximal silent run at least
  `--min-duration SECONDS` long (alias `--minimum-duration`,
  default 0.5, so a loud tone's zero crossings and brief dips
  never count). Ranges are reported in scene seconds -- the
  trim window's start offset included -- each with start, end
  and duration, plus the range count, total silent seconds,
  their percentage of the window, and the longest range.
  Runs under the minimum are neither reported nor counted, so
  the total is exactly the sum of the reported ranges; a
  minimum longer than the window simply finds nothing.
- `--channels 1|2` defaults to stereo and `--sample-rate HZ`
  to 48000, as in the loudness command, whose decode is
  shared so both commands always scan the track as exported.
  The report prints as text, as JSON with `--json`, and/or to
  a `-o` report file (`.json` or `.txt`).
- Everything is validated before any output is written -- bad
  channels, sample rate, threshold, minimum, a trim window
  running past the scene end, fades longer than the window,
  or a window over an hour -- with a plain error and no
  partial file. Decoding is the only ffmpeg step; scanning is
  a streaming pure-Python pass that keeps only the open run
  and the finished ranges, so long windows never buffer the
  whole track. The report lands via a temporary file moved
  into place only on success, so a failed scan never clobbers
  a previous report, the source audio file, or the scene file
  itself. Python API: `detect_silence()`, `detect_pcm()`,
  `silence_plan()`, `build_silence_command()`,
  `format_silence_report()`, `infer_report_format()`,
  `SilencePlan`, `SilenceRange`, `SilenceResult`,
  `SilenceError`, `SILENCE_REPORT_FORMATS`,
  `SILENCE_SAMPLE_RATES`, `DEFAULT_THRESHOLD_DB`,
  `DEFAULT_MIN_DURATION`.



## Per-window peak/RMS levels

`python3 -m reelcrew peaks scene.html --audio music.mp3`
exports the numbers behind the waveform picture: a scene's
fitted soundtrack -- the exact track as it sits under the
film (trimmed, padded with silence or looped, volume-adjusted
and faded to the scene, or to a `--start`/`--duration` trim
window) -- cut into fixed windows, each with its peak and RMS
level, overall and per channel, in linear terms and dBFS, so
an editor, a caption-timing script, a ducking pass or a
spreadsheet can find the loud hit, the quiet passage, or the
moment a fade lands. With no `--audio` it scans the
exact-length silence placeholder and every window reports
honest zeros.

```sh
python3 -m reelcrew peaks scene.html --audio music.mp3
python3 -m reelcrew peaks scene.html -o peaks.csv --audio voice.wav --window 0.05 --json
python3 -m reelcrew peaks scene.html -o peaks.json --audio voice.wav --channels 1
python3 -m reelcrew peaks scene.html --audio music.mp3 --start 10 --duration 30
```

- `--window SECONDS` (default 0.1) sets the slice length;
  windows tile the trim window from its start in scene
  seconds -- the trim window's start offset included -- and
  the last window is shorter when the length does not divide
  evenly. A window longer than the scan is one short window;
  one so small it would produce over a million windows is
  refused. Each window reports index, start, end, duration
  and frame count, peak (largest sample magnitude) and RMS,
  overall and per channel; the overall RMS pools every
  channel, so a stereo window with one silent channel says
  so per channel while the overall level reflects both.
  dBFS is `20 * log10(linear)` and is `null` in JSON (an
  empty field in CSV) for digital silence, never a made-up
  floor. The result also carries the whole window's peak and
  RMS, the loudest window's index, and whether the track is
  silent throughout.
- `--channels 1|2` defaults to stereo and `--sample-rate HZ`
  to 48000, as in the loudness command, whose decode is
  shared so both commands always scan the track as exported.
  The summary prints as text, the full data as JSON with
  `--json`, and/or to a `-o` report file: `.json` for the
  full data, `.csv` for one row per window, `.txt` for the
  human summary.
- Everything is validated before any output is written -- bad
  channels, sample rate, window, a trim window running past
  the scene end, fades longer than the window, or a window
  over an hour -- with a plain error and no partial file.
  Decoding is the only ffmpeg step; scanning is a streaming
  pure-Python pass that keeps only the open window's running
  totals and the finished windows, so long windows never
  buffer the whole track. The report lands via a temporary
  file moved into place only on success, so a failed scan
  never clobbers a previous report, the source audio file,
  or the scene file itself. Python API: `measure_peaks()`,
  `peaks_pcm()`, `peaks_plan()`, `build_peaks_command()`,
  `format_peaks_report()`, `format_peaks_csv()`,
  `infer_peaks_format()`, `PeaksPlan`, `WindowLevel`,
  `PeaksResult`, `PeaksError`, `PEAKS_REPORT_FORMATS`,
  `PEAKS_SAMPLE_RATES`, `DEFAULT_WINDOW`, `PEAKS_MAX_WINDOWS`.

## Crest factor and dynamic range

`python3 -m reelcrew crest scene.html --audio music.mp3`
describes the shape of a scene's fitted soundtrack -- the
exact track as it sits under the film (trimmed, padded with
silence or looped, volume-adjusted and faded to the scene, or
to a `--start`/`--duration` trim window) -- overall and per
channel, so a squashed, heavily limited bed and an open
recording with real transients read differently at a glance.
With no `--audio` it scans the exact-length silence
placeholder and every number reports honest zeros.

```sh
python3 -m reelcrew crest scene.html --audio music.mp3
python3 -m reelcrew crest scene.html -o crest.csv --audio voice.wav --percentiles 50,95,99 --json
python3 -m reelcrew crest scene.html -o crest.json --audio voice.wav --channels 1
python3 -m reelcrew crest scene.html --audio music.mp3 --start 10 --duration 30 --window 0.25
```

- Each scope (overall pooled, then each channel) reports
  sample peak and RMS, linear and dBFS, the crest factor
  between them (peak dBFS minus RMS dBFS; a sine reads
  3.01 dB, a constant signal 0), percentile levels of the
  sample magnitudes, headroom under full scale, the
  exact-zero share of samples, samples at/over full scale,
  mean absolute level and DC offset. `--percentiles LIST`
  picks the percentiles (default `10,25,50,75,90,95,99,99.9`;
  each over 0 and at most 100, sorted and de-duplicated;
  p100 is the exact peak). Percentiles come from streaming
  0.01 dB magnitude histograms, so a reported level is within
  a bin width of the exact order statistic and magnitudes
  under -120 dBFS group at that floor. dBFS is
  `20 * log10(linear)` and is `null` in JSON (an empty field
  in CSV) for digital silence, never a made-up floor.
- The dynamic-range estimate is p95 minus p10, in dB, of the
  RMS level of fixed `--window SECONDS` windows (default
  0.1): how far the loud passages stand above the quiet ones
  over time, which sample magnitudes alone cannot say (a
  steady tone's samples still cross zero). Only full windows
  count, except a scan shorter than one window, which is its
  own single window; the estimate is `null` when the p10
  window is silence, and the p10/p95 window RMS levels and
  window count are reported beside it.
- `--channels 1|2` defaults to stereo and `--sample-rate HZ`
  to 48000, as in the loudness command, whose decode is
  shared so both commands always scan the track as exported.
  The summary prints as text, the full data as JSON with
  `--json`, and/or to a `-o` report file: `.json` for the
  full data, `.csv` for one row per scope and percentile,
  `.txt` for the human summary.
- Everything is validated before any output is written -- bad
  channels, sample rate, percentiles, window, a trim window
  running past the scene end, fades longer than the window,
  or a window over an hour -- with a plain error and no
  partial file. Decoding is the only ffmpeg step; scanning is
  a streaming pure-Python pass that keeps only running totals
  and the histograms, so long windows never buffer the whole
  track. The report lands via a temporary file moved into
  place only on success, so a failed scan never clobbers a
  previous report, the source audio file, or the scene file
  itself. Python API: `measure_crest()`, `crest_pcm()`,
  `crest_plan()`, `build_crest_command()`,
  `format_crest_report()`, `format_crest_csv()`,
  `infer_crest_format()`, `parse_percentiles()`, `CrestPlan`,
  `ChannelCrest`, `PercentileLevel`, `CrestResult`,
  `CrestError`, `CREST_REPORT_FORMATS`, `CREST_SAMPLE_RATES`,
  `DEFAULT_PERCENTILES`, `CREST_DEFAULT_WINDOW`,
  `CREST_MAX_PERCENTILES`.

## Stereo balance and phase

`python3 -m reelcrew stereo scene.html --audio music.mp3`
measures where a scene's fitted soundtrack sits between the
speakers and whether the two channels agree with each other --
the exact track as it sits under the film (trimmed, padded
with silence or looped, volume-adjusted and faded to the
scene, or to a `--start`/`--duration` trim window) -- overall
and in fixed windows, so a track leaning to one side, a
polarity-inverted channel, or a passage that flips out of
phase is findable. With no `--audio` it scans the exact-length
silence placeholder and every number reports honest zeros.

```sh
python3 -m reelcrew stereo scene.html --audio music.mp3
python3 -m reelcrew stereo scene.html -o stereo.csv --audio voice.wav --window 1 --json
python3 -m reelcrew stereo scene.html -o stereo.json --audio voice.wav --channels 1
python3 -m reelcrew stereo scene.html --audio music.mp3 --start 10 --duration 30 --window 0.25
```

- Each scope (the whole scan, then each `--window SECONDS`
  slice, default 0.5, last window short when the length does
  not divide evenly, windows in scene seconds) reports
  left/right sample peak and RMS, linear and dBFS
  (`20 * log10(linear)`), the balance between them --
  right-minus-left RMS in dB, positive leaning right, and a
  pan position in -1..+1 -- and the phase correlation
  between the channels: the Pearson correlation of the two
  sample streams, means removed so a DC offset cannot fake
  agreement. +1 is the same signal in both channels, 0 is
  unrelated content, -1 is one channel polarity-inverted.
- Mid/side RMS -- mid `(L + R) / 2`, side `(L - R) / 2` --
  and the stereo width between them (side-minus-mid dB and
  the side/mid ratio): dual mono has no side at all, wide
  content sits near or above 0 dB. The mono fold-down (the
  mid) reports its RMS, its loss in dB against the pooled
  stereo power, and the share of energy that survives
  folding to mono -- 1 for identical channels, about 0.5 for
  unrelated equal channels, 0 for inverted ones -- which is
  what a mono speaker or a platform mixdown keeps. Whether
  the channels are sample-identical or exact polarity
  opposites, and a plain phase verdict, are reported beside
  the numbers, and the result names the most left-leaning,
  most right-leaning and lowest-correlation windows and
  counts the silent and negative-correlation ones.
- Undefined numbers are `null` in JSON (an empty field in
  CSV), never a made-up value: balance dB when either
  channel is silent (the pan position still says hard left
  or right), correlation when a channel is constant or
  silent, width and mono-loss dB when the side or the
  fold-down is exact silence, and every stereo number under
  `--channels 1`, where there is no second channel to
  compare.
- `--channels 1|2` defaults to stereo and `--sample-rate HZ`
  to 48000, as in the loudness command, whose decode is
  shared so both commands always scan the track as exported.
  The summary prints as text, the full data as JSON with
  `--json`, and/or to a `-o` report file: `.json` for the
  full data, `.csv` for one row per window, `.txt` for the
  human summary.
- Everything is validated before any output is written -- bad
  channels, sample rate, window, a trim window running past
  the scene end, fades longer than the window, or a window
  so small it would produce over a million windows -- with a
  plain error and no partial file. Decoding is the only
  ffmpeg step; scanning is a streaming pure-Python pass that
  keeps only running totals and the finished windows, so
  long windows never buffer the whole track. The report
  lands via a temporary file moved into place only on
  success, so a failed scan never clobbers a previous
  report, the source audio file, or the scene file itself.
  Python API: `measure_stereo()`, `stereo_pcm()`,
  `stereo_plan()`, `build_stereo_command()`,
  `format_stereo_report()`, `format_stereo_csv()`,
  `infer_stereo_format()`, `StereoPlan`, `StereoScope`,
  `StereoWindow`, `StereoResult`, `StereoError`,
  `STEREO_REPORT_FORMATS`, `STEREO_SAMPLE_RATES`,
  `STEREO_DEFAULT_WINDOW`, `STEREO_MAX_WINDOWS`.

## DC offset and drift

`python3 -m reelcrew offset scene.html --audio music.mp3`
measures whether a scene's fitted soundtrack sits on zero --
the exact track as it sits under the film (trimmed, padded
with silence or looped, volume-adjusted and faded to the
scene, or to a `--start`/`--duration` trim window). A DC
offset (a non-zero mean sample value, from a faulty
interface, a one-sided edit, or a badly rendered synth)
wastes headroom on one side, makes fades and cuts click, and
fools meters and normalizers. With no `--audio` it scans the
exact-length silence placeholder and every number reports
honest zeros; a missing `--audio` file is an error, as is an
undecodable one.

```sh
python3 -m reelcrew offset scene.html --audio music.mp3
python3 -m reelcrew offset scene.html -o offset.csv --audio voice.wav --window 1 --json
python3 -m reelcrew offset scene.html -o offset.json --audio voice.wav --channels 1
python3 -m reelcrew offset scene.html --audio music.mp3 --start 10 --duration 30 --window 0.25
```

- Per channel and pooled across channels: the signed mean
  (the offset itself), linear, as dBFS of its magnitude
  (`20 * log10(|mean|)`), and as a percentage of full scale;
  sample peak and RMS before DC removal and after removing
  each channel's own mean (the correction an editor's
  DC-removal step would make -- the after peak from the
  signed extremes, the after RMS from the variance, both
  exact), with the headroom removal returns in dB; the share
  of the track's power that is DC (`mean**2 / rms**2`,
  pooled from the per-channel means so opposite offsets
  cannot cancel their way to a clean reading); and the
  signed sample extremes. The pooled mean averages every
  sample and can hide opposite channel offsets, so the
  verdict always reads the worst channel.
- The plain verdict follows the worst channel's offset
  magnitude: under -60 dBFS negligible, under -40 dBFS
  small, under -20 dBFS noticeable (remove before
  mastering), at or over -20 dBFS severe; digital silence
  verdicts as silence. Fixed `--window SECONDS` slices
  (default 0.5, last window short, windows in scene seconds)
  report each channel's mean, the pooled mean, and the drift
  of each channel's window mean from its overall mean; the
  result names the worst-drift and worst-offset windows and
  counts the windows at/over -40 and -20 dBFS, so a baseline
  that wanders is findable even when the overall mean looks
  clean.
- Undefined dBFS values are `null` in JSON (an empty field
  in CSV), never a made-up floor: an exact-zero mean, drift,
  or after-removal level (a constant signal is all DC).
  `--channels 1|2` defaults to stereo and `--sample-rate HZ`
  to 48000, as in the loudness command, whose decode is
  shared so both commands always scan the track as exported.
  The summary prints as text, the full data as JSON with
  `--json`, and/or to a `-o` report file: `.json` for the
  full data, `.csv` for one row per window, `.txt` for the
  human summary.
- Everything is validated before any output is written --
  bad channels, sample rate, window, a trim window running
  past the scene end, fades longer than the window, or a
  window so small it would produce over a million windows --
  with a plain error and no partial file. Decoding is the
  only ffmpeg step; scanning is a streaming pure-Python pass
  that keeps only running totals and the finished windows,
  so long windows never buffer the whole track. The report
  lands via a temporary file moved into place only on
  success, so a failed scan never clobbers a previous
  report, the source audio file, or the scene file itself.
  Python API: `measure_offset()`, `offset_pcm()`,
  `offset_plan()`, `build_offset_command()`,
  `format_offset_report()`, `format_offset_csv()`,
  `infer_offset_format()`, `offset_verdict()`, `OffsetPlan`,
  `ChannelOffset`, `OffsetWindow`, `OffsetResult`,
  `OffsetError`, `OFFSET_REPORT_FORMATS`,
  `OFFSET_SAMPLE_RATES`, `OFFSET_DEFAULT_WINDOW`,
  `OFFSET_MAX_WINDOWS`, `OFFSET_NEGLIGIBLE_DBFS`,
  `OFFSET_SMALL_DBFS`, `OFFSET_NOTICEABLE_DBFS`.

## Clipping and near-clipping

`python3 -m reelcrew clipping scene.html --audio music.mp3`
measures whether a scene's fitted soundtrack ever runs out
of room -- the exact track as it sits under the film
(trimmed, padded with silence or looped, volume-adjusted
and faded to the scene, or to a `--start`/`--duration` trim
window). A sample at full scale is a sample whose top may
have been cut off: harsh distortion on loud passages, and a
master no platform encoder will treat kindly. With no
`--audio` it scans the exact-length silence placeholder and
every number reports honest zeros; a missing `--audio` file
is an error, as is an undecodable one.

```sh
python3 -m reelcrew clipping scene.html --audio music.mp3
python3 -m reelcrew clipping scene.html -o clipping.csv --audio voice.wav --window 1 --json
python3 -m reelcrew clipping scene.html -o clipping.json --audio voice.wav --channels 1
python3 -m reelcrew clipping scene.html --audio music.mp3 --start 10 --duration 30 --clip-threshold 0.98 --near-threshold 0.95
```

- Two thresholds on the sample magnitude, both adjustable:
  **clipped** is `|sample| >= --clip-threshold` (default
  0.999 of full scale, about -0.009 dBFS -- integer audio
  tops out at 32767/32768, so a hard-clipped sample lands
  here while an honest close peak does not), and
  **near-clipped** is `--near-threshold <= |sample| <
  --clip-threshold` (default 0.99, about -0.087 dBFS: not
  cut off, but resampling, encoding, or a platform loudness
  pass can push it over). The bands are disjoint;
  `at_or_near` counts their union. Thresholds must satisfy
  `0 < near < clip <= 1`.
- Per channel and pooled across channels: clipped,
  near-clipped and at-or-near counts and percentages, the
  clipped split by sign (a one-sided clip points at a DC
  offset), samples strictly over full scale (`> 1.0`,
  possible in float after a volume boost), the sample peak
  with headroom in dB, and the signed extremes. Clipped
  *runs* -- maximal stretches of consecutive clipped
  samples -- are counted with the longest run (samples,
  milliseconds, and when it starts) and the first and last
  clipped and near-clipped times in scene seconds, because
  one isolated clipped sample and a 50 ms flat top are
  different problems. Pooled runs are frame runs
  (consecutive frames with any channel clipped), so a
  stereo flat top is one pooled run, not two.
- The plain verdict reads the worst evidence, never an
  average: any clipped sample verdicts `clipped`, else any
  near-clipped sample `near clipping (little headroom)`,
  else `clean`; digital silence verdicts as `silence`.
  Fixed `--window SECONDS` slices (default 0.5, last window
  short, windows in scene seconds) report each channel's
  clipped and near-clipped counts, the pooled counts, the
  frames with any clipping, and the window peak; the result
  names the worst channel and window and counts the clipped
  and near-only windows, so the offending passage is
  findable.
- Undefined dBFS values are `null` in JSON (an empty field
  in CSV), never a made-up floor: a silent peak or headroom.
  `--channels 1|2` defaults to stereo and `--sample-rate HZ`
  to 48000, as in the loudness command, whose decode is
  shared so both commands always scan the track as exported.
  The summary prints as text, the full data as JSON with
  `--json`, and/or to a `-o` report file: `.json` for the
  full data, `.csv` for one row per window, `.txt` for the
  human summary.
- Everything is validated before any output is written --
  bad channels, sample rate, window, thresholds, a trim
  window running past the scene end, fades longer than the
  window, or a window so small it would produce over a
  million windows -- with a plain error and no partial file.
  Decoding is the only ffmpeg step; scanning is a streaming
  pure-Python pass that keeps only running totals and the
  finished windows, so long windows never buffer the whole
  track. The report lands via a temporary file moved into
  place only on success, so a failed scan never clobbers a
  previous report, the source audio file, or the scene file
  itself. Python API: `measure_clipping()`,
  `clipping_pcm()`, `clipping_plan()`,
  `build_clipping_command()`, `format_clipping_report()`,
  `format_clipping_csv()`, `infer_clipping_format()`,
  `clipping_verdict()`, `ClippingPlan`, `ChannelClipping`,
  `ClippingWindow`, `ClippingResult`, `ClippingError`,
  `CLIPPING_REPORT_FORMATS`, `CLIPPING_SAMPLE_RATES`,
  `CLIPPING_DEFAULT_WINDOW`, `CLIPPING_MAX_WINDOWS`,
  `DEFAULT_CLIP_THRESHOLD`, `DEFAULT_NEAR_THRESHOLD`.

## Spectrum and frequency-band energy

`python3 -m reelcrew spectrum scene.html --audio music.mp3`
measures where a scene's fitted soundtrack's energy lives
in frequency -- the exact track as it sits under the film
(trimmed, padded with silence or looped, volume-adjusted
and faded to the scene, or to a `--start`/`--duration` trim
window). A mix can hit every loudness target and still be
mud, thin, or harsh; the band shares, spectral centroid and
dominant frequency tell those apart. With no `--audio` it
scans the exact-length silence placeholder and every number
reports honest zeros; a missing `--audio` file is an error,
as is an undecodable one.

```sh
python3 -m reelcrew spectrum scene.html --audio music.mp3
python3 -m reelcrew spectrum scene.html -o spectrum.csv --audio voice.wav --fft-size 8192 --json
python3 -m reelcrew spectrum scene.html -o spectrum.json --audio voice.wav --channels 1
python3 -m reelcrew spectrum scene.html --audio music.mp3 --start 10 --duration 30 --fft-size 2048
```

- The fitted track is cut into non-overlapping segments of
  `--fft-size` samples (a power of two, 256-65536, default
  4096; the last segment may be short and is zero-padded),
  each Hann-windowed over its actual length and turned into
  a power spectrum by a pure-Python radix-2 FFT. Segment
  power spectra are summed one-sided (interior bins
  doubled for the negative frequencies, DC and Nyquist
  not), so every sample counts exactly once and louder
  passages weigh in proportion to their energy.
- Six bands cover 0 Hz to Nyquist with no gaps: **sub**
  0-60 Hz, **bass** 60-250, **low-mid** 250-1000, **mid**
  1000-4000, **high** 4000-10000, **air** 10000-Nyquist.
  Edges above Nyquist (a low `--sample-rate`) clip to it,
  and a band entirely above Nyquist reports honest zero.
  Per channel and pooled across channels, each band reports
  its energy, share of the total (fraction and percent) and
  level relative to the total in dB; the shares sum to
  100%. The pooled scope sums the channels' power spectra,
  so a louder channel dominates in proportion to its
  energy -- never a plain average of the channels' shares.
- Also per channel and pooled: the power-weighted spectral
  centroid (the energy's centre of gravity in Hz), the
  spectral bandwidth around it, the 85% rolloff frequency
  (below which 85% of the energy sits), the dominant
  frequency (the strongest FFT bin, DC included, so a
  constant offset reads as 0 Hz) with its band and share of
  the energy, and the time-domain RMS and sample peak. The
  plain verdict names the pooled dominant band (for example
  `bass-dominant`); digital silence verdicts as `silence`,
  with centroid, bandwidth, rolloff and dominant `null` in
  JSON (an empty field in CSV), never made up.
- `--channels 1|2` defaults to stereo and `--sample-rate HZ`
  to 48000, as in the loudness command, whose decode is
  shared so both commands always scan the track as
  exported. The summary prints as text, the full data as
  JSON with `--json`, and/or to a `-o` report file: `.json`
  for the full data, `.csv` for one row per band per scope
  (pooled, then each channel), `.txt` for the human summary.
- Everything is validated before any output is written --
  bad channels, sample rate, FFT size, a trim window
  running past the scene end, or fades longer than the
  window -- with a plain error and no partial file.
  Decoding is the only ffmpeg step; scanning is a streaming
  pure-Python pass buffering at most one segment per
  channel, so long windows never buffer the whole track.
  The report lands via a temporary file moved into place
  only on success, so a failed scan never clobbers a
  previous report, the source audio file, or the scene file
  itself. Python API: `measure_spectrum()`,
  `spectrum_pcm()`, `spectrum_plan()`,
  `build_spectrum_command()`, `format_spectrum_report()`,
  `format_spectrum_csv()`, `infer_spectrum_format()`,
  `spectrum_verdict()`, `band_for_frequency()`,
  `SpectrumPlan`, `BandEnergy`, `ChannelSpectrum`,
  `SpectrumResult`, `SpectrumError`,
  `SPECTRUM_REPORT_FORMATS`, `SPECTRUM_SAMPLE_RATES`,
  `SPECTRUM_BANDS`, `SPECTRUM_DEFAULT_FFT_SIZE`,
  `SPECTRUM_MIN_FFT_SIZE`, `SPECTRUM_MAX_FFT_SIZE`,
  `SPECTRUM_ROLLOFF_FRACTION`.

## Zero crossings

`python3 -m reelcrew zerocross scene.html --audio music.mp3`
measures how often a scene's fitted soundtrack's waveform
crosses zero -- the exact track as it sits under the film
(trimmed, padded with silence or looped, volume-adjusted
and faded to the scene, or to a `--start`/`--duration` trim
window). A pure tone crosses twice per cycle, so the
crossing rate implies a frequency without any FFT; noise
and hiss cross far more often than the voice or music under
them, a DC-offset or one-sided signal may never cross, and
a long stretch with no crossing is a held note, a rumble,
or a gap. With no `--audio` it scans the exact-length
silence placeholder and every number reports honest zeros;
a missing `--audio` file is an error, as is an undecodable
one.

```sh
python3 -m reelcrew zerocross scene.html --audio music.mp3
python3 -m reelcrew zerocross scene.html -o zerocross.csv --audio voice.wav --channels 1 --json
python3 -m reelcrew zerocross scene.html -o zerocross.json --audio voice.wav --sample-rate 44100
python3 -m reelcrew zerocross scene.html --audio music.mp3 --start 10 --duration 30
```

- A crossing is a change of sign between nonzero samples.
  Exact-zero samples are neither positive nor negative, so
  touching zero and returning to the same sign is not a
  crossing, while passing through a run of zeros to the
  other sign is exactly one. Each crossing's position is
  linearly interpolated between the bracketing nonzero
  samples, so intervals are measured to a fraction of a
  sample. Crossings are split by direction: rising
  (negative to positive) and falling (positive to
  negative).
- Per channel and pooled across channels it reports the
  crossing count and rising/falling split, crossings per
  second, the implied frequency (half the crossing rate --
  exact for a pure tone, a roughness reading for anything
  else, never a pitch claim) with its rate band (the
  spectrum command's sub/bass/low-mid/mid/high/air edges),
  the mean, shortest and longest interval between
  consecutive crossings, the first and last crossing times,
  the longest gap without a crossing (leading and trailing
  stretches included, so a scope that never crosses
  reports the whole window), and the RMS and sample peak.
  The pooled scope sums the channels' crossings and divides
  by the channel-seconds scanned, so its rate is the
  per-channel average (identical stereo pools to the same
  rate, never double); pooled intervals combine the
  channels' own intervals and the pooled longest gap is
  the longest single-channel gap. The plain verdict names
  the pooled rate band (for example `low-mid-rate`);
  digital silence verdicts as `silence` and a non-silent
  signal that never crosses as `no crossings`, with the
  implied frequency and interval numbers `null` in JSON
  (an empty field in CSV), never made up.
- `--channels 1|2` defaults to stereo and `--sample-rate HZ`
  to 48000, as in the loudness command, whose decode is
  shared so both commands always scan the track as
  exported. The summary prints as text, the full data as
  JSON with `--json`, and/or to a `-o` report file: `.json`
  for the full data, `.csv` for one row per scope (pooled,
  then each channel), `.txt` for the human summary.
- Everything is validated before any output is written --
  bad channels, sample rate, a trim window running past
  the scene end, or fades longer than the window -- with a
  plain error and no partial file. Decoding is the only
  ffmpeg step; scanning is a streaming pure-Python pass
  keeping only running totals per channel, so long windows
  never buffer the whole track. The report lands via a
  temporary file moved into place only on success, so a
  failed scan never clobbers a previous report, the source
  audio file, or the scene file itself. Python API:
  `measure_zerocross()`, `zerocross_pcm()`,
  `zerocross_plan()`, `build_zerocross_command()`,
  `format_zerocross_report()`, `format_zerocross_csv()`,
  `infer_zerocross_format()`, `zerocross_verdict()`,
  `rate_band()`, `ZerocrossPlan`, `ChannelZerocross`,
  `ZerocrossResult`, `ZerocrossError`,
  `ZEROCROSS_REPORT_FORMATS`, `ZEROCROSS_SAMPLE_RATES`,
  `ZEROCROSS_RATE_BANDS`.

## Amplitude envelope

`python3 -m reelcrew envelope scene.html --audio music.mp3`
measures the shape of a scene's fitted soundtrack's
loudness over time -- the exact track as it sits under the
film (trimmed, padded with silence or looped,
volume-adjusted and faded to the scene, or to a
`--start`/`--duration` trim window). With no `--audio` it
scans the exact-length silence placeholder and every
number reports honest zeros; a missing `--audio` file is
an error, as is an undecodable one.

```sh
python3 -m reelcrew envelope scene.html --audio music.mp3
python3 -m reelcrew envelope scene.html -o envelope.csv --audio voice.wav --window 0.05 --json
python3 -m reelcrew envelope scene.html -o envelope.json --audio voice.wav --channels 1
python3 -m reelcrew envelope scene.html --audio music.mp3 --start 10 --duration 30
```

- The fitted track is cut into fixed windows (`--window`
  seconds, default 0.01; the last window may be short, and
  a window so small it would produce more than a million
  windows is refused). Each window's peak and RMS are
  measured per channel and pooled across channels (a pooled
  window's RMS is over every channel's samples in it, its
  peak the largest sample in any channel).
- Per channel and pooled it reports the window count, the
  sample peak and overall RMS, the mean, median, smallest
  and largest window RMS, and the loudest window (largest
  window RMS, first on a tie) with its index, start/end
  times and peak. Attack is read against the loudest
  window's RMS: the start of the first window reaching at
  least 90% of it, and the classic 10%-to-90% rise time
  from the first window reaching 10%, so a signal that
  starts loud attacks in 0 s. Decay is the fall after the
  peak: the first window after the loudest whose RMS is at
  most 10% of it, timed from the loudest window's start; a
  signal that never falls that far reports decay as `null`
  in JSON (an empty field in CSV), never made up. Also
  reported: the dynamic envelope range (largest over
  smallest non-silent window RMS, in dB, so silence
  windows never make it infinite) and how many windows,
  and what percentage, sit below -40 dBFS window RMS,
  silence included. The plain verdict names the pooled
  dynamic range: `silence`, then `steady` (under 3 dB),
  `gentle` (under 12 dB), `dynamic` (under 30 dB) and
  `wide-dynamic`.
- `--channels 1|2` defaults to stereo and `--sample-rate HZ`
  to 48000, as in the loudness command, whose decode is
  shared so both commands always scan the track as
  exported. The summary prints as text, the full data as
  JSON with `--json`, and/or to a `-o` report file: `.json`
  for the full data, `.csv` for one row per scope (pooled,
  then each channel), `.txt` for the human summary.
- Everything is validated before any output is written --
  bad window, channels, sample rate, a trim window running
  past the scene end, or fades longer than the window --
  with a plain error and no partial file. Decoding is the
  only ffmpeg step; scanning is a streaming pure-Python
  pass keeping only the open window's totals and the
  finished windows' RMS/peak. The report lands via a
  temporary file moved into place only on success, so a
  failed scan never clobbers a previous report, the source
  audio file, or the scene file itself. Python API:
  `measure_envelope()`, `envelope_pcm()`,
  `envelope_plan()`, `build_envelope_command()`,
  `format_envelope_report()`, `format_envelope_csv()`,
  `infer_envelope_format()`, `envelope_verdict()`,
  `EnvelopePlan`, `ChannelEnvelope`, `EnvelopeResult`,
  `EnvelopeError`, `ENVELOPE_REPORT_FORMATS`,
  `ENVELOPE_SAMPLE_RATES`, `ENVELOPE_DEFAULT_WINDOW`,
  `ENVELOPE_MAX_WINDOWS`, `ENVELOPE_ATTACK_FRACTION`,
  `ENVELOPE_DECAY_FRACTION`,
  `ENVELOPE_QUIET_THRESHOLD_DBFS`.

## Fundamental pitch

`python3 -m reelcrew pitch scene.html --audio music.mp3`
measures the fundamental pitch of a scene's fitted
soundtrack by autocorrelation -- the repeating period a
listener hears as a note -- on the exact track as it sits
under the film (trimmed, padded with silence or looped,
volume-adjusted and faded to the scene, or to a
`--start`/`--duration` trim window). With no `--audio` it
scans the exact-length silence placeholder and every
number reports honest zeros; a missing `--audio` file is
an error, as is an undecodable one.

```sh
python3 -m reelcrew pitch scene.html --audio music.mp3
python3 -m reelcrew pitch scene.html -o pitch.csv --audio voice.wav --window 0.1 --json
python3 -m reelcrew pitch scene.html -o pitch.json --audio voice.wav --channels 1 --max-frequency 500
python3 -m reelcrew pitch scene.html --audio music.mp3 --start 10 --duration 30
```

- The fitted track is cut into fixed windows (`--window`
  seconds, default 0.05; the last window may be short, a
  window so small it would produce more than a million
  windows is refused, and a window too short to hold two
  periods of the lowest searched pitch is refused too).
  Each window is pitch-tracked per channel and on the
  pooled scope, which for pitch is the mono mix (the
  channels averaged frame by frame, so opposite-phase
  channels honestly cancel, as a mono fold-down would).
- In each window the mean is removed (a DC offset cannot
  fake a period), the window is block-averaged down
  towards about 12 kHz, and the autocorrelation is read as
  a YIN-style cumulative-mean normalised difference over
  the lags matching `--min-frequency`..`--max-frequency`
  (default 50..1000 Hz): the first difference dip under
  0.1, descended to its local minimum, is the period, so
  a low tone is neither read at the shortest lag nor an
  octave low. Parabolic interpolation gives a sub-sample
  period. A window is voiced only when its RMS reaches
  -50 dBFS and its confidence (the overlap-normalised
  autocorrelation at the winning lag, 0..1) reaches 0.5,
  so silence, DC and noise report no pitch.
- Per channel and pooled it reports the window count, how
  many windows are voiced and what percentage, the sample
  peak and overall RMS, and over the voiced windows the
  median, mean, smallest and largest pitch in Hz, the
  pitch range in semitones, and the mean, median,
  smallest and largest confidence. The headline note is
  the nearest equal-tempered note to the median pitch
  (A4 = 440 Hz) with its MIDI number and cents offset.
  With no voiced window every pitch number is `null` in
  JSON (an empty field in CSV), never made up. The plain
  verdict names the pooled reading: `silence`, `unvoiced`,
  then `sparse-pitch` (under 25% voiced),
  `intermittent-pitch` (under 75%), and for a mostly
  voiced track `steady-pitch` (range within a semitone)
  or `varying-pitch`.
- `--channels 1|2` defaults to stereo and `--sample-rate HZ`
  to 48000, as in the loudness command, whose decode is
  shared so both commands always scan the track as
  exported. The summary prints as text, the full data as
  JSON with `--json`, and/or to a `-o` report file: `.json`
  for the full data, `.csv` for one row per scope (pooled,
  then each channel), `.txt` for the human summary.
- Everything is validated before any output is written --
  bad window, frequency range, channels, sample rate, a
  trim window running past the scene end, or fades longer
  than the window -- with a plain error and no partial
  file. Decoding is the only ffmpeg step; scanning is a
  streaming pure-Python pass keeping only the open
  window's samples and the finished windows'
  pitch/confidence. The report lands via a temporary file
  moved into place only on success, so a failed scan never
  clobbers a previous report, the source audio file, or
  the scene file itself. Python API: `measure_pitch()`,
  `pitch_pcm()`, `pitch_plan()`, `build_pitch_command()`,
  `format_pitch_report()`, `format_pitch_csv()`,
  `infer_pitch_format()`, `pitch_verdict()`,
  `note_for_frequency()`, `PitchPlan`, `ChannelPitch`,
  `PitchResult`, `PitchError`, `PITCH_REPORT_FORMATS`,
  `PITCH_SAMPLE_RATES`, `PITCH_DEFAULT_WINDOW`,
  `PITCH_MAX_WINDOWS`, `PITCH_DEFAULT_MIN_FREQUENCY`,
  `PITCH_DEFAULT_MAX_FREQUENCY`, `PITCH_MIN_CONFIDENCE`,
  `PITCH_VOICED_THRESHOLD_DBFS`, `PITCH_NOTE_NAMES`.

## Tempo

`python3 -m reelcrew tempo scene.html --audio music.mp3`
measures the estimated tempo of a scene's fitted
soundtrack from its onset-energy envelope, on the exact
track as it sits under the film (trimmed, padded with
silence or looped, volume-adjusted and faded to the
scene, or to a `--start`/`--duration` trim window). With
no `--audio` it scans the exact-length silence
placeholder and every number reports honest zeros; a
missing `--audio` file is an error, as is an undecodable
one. The `beats` command plans cuts from a tempo you give
it; this one estimates the tempo of the music itself.

```sh
python3 -m reelcrew tempo scene.html --audio music.mp3
python3 -m reelcrew tempo scene.html -o tempo.csv --audio music.mp3 --max-bpm 180 --json
python3 -m reelcrew tempo scene.html -o tempo.json --audio music.mp3 --channels 1 --min-bpm 60
python3 -m reelcrew tempo scene.html --audio music.mp3 --start 10 --duration 30
```

- The fitted track is cut into fixed windows (`--window`
  seconds, default 0.01; the last window may be short, a
  window so small it would produce more than a million
  windows is refused, and a window too wide to hold two
  hops per beat at the fastest searched tempo is refused
  too). Each window contributes its RMS level per channel
  and on the pooled scope, which for tempo is the mono
  mix (the channels averaged frame by frame, so
  opposite-phase channels honestly cancel, as a mono
  fold-down would).
- The onset flux is how much the RMS level jumps from the
  previous window, with jumps under 5% of the loudest
  window's level gated to zero, so the small RMS ripple
  of a steady tone and the jitter of a noise bed do not
  fake onsets; the first window has no predecessor and
  contributes no onset. The flux is lightly smoothed (a
  five-window moving average) and autocorrelated over the
  lags matching `--min-bpm`..`--max-bpm` (default
  40..240 BPM): the shortest lag reaching 90% of the best
  correlation is the beat period -- a true period and its
  double correlate almost equally, and half the tempo is
  not the tempo -- with parabolic interpolation for a
  sub-window period. Strong offbeats can still read at
  double the felt tempo; narrowing `--max-bpm` settles
  that.
- Per channel and pooled it reports the window count, the
  onset count (local flux peaks at least a quarter as
  strong as the strongest), the sample peak and overall
  RMS, and the estimated tempo in BPM, the beat interval
  in seconds, how many beats the scanned length holds at
  that tempo, and the confidence (the autocorrelation at
  the beat lag, 0..1). A tempo is reported only when the
  overall RMS reaches -50 dBFS and confidence reaches
  0.3, so silence, a steady tone, DC and noise report no
  tempo: the BPM, beat interval and beat count are `null`
  in JSON (an empty field in CSV), never made up, while
  the confidence still shows the best correlation found
  when there was one to measure. The plain verdict names
  the pooled reading: `silence`, `no-tempo`, then
  `uncertain-tempo` (confidence under 0.6) or
  `steady-tempo`.
- `--channels 1|2` defaults to stereo and `--sample-rate HZ`
  to 48000, as in the loudness command, whose decode is
  shared so both commands always scan the track as
  exported. The summary prints as text, the full data as
  JSON with `--json`, and/or to a `-o` report file: `.json`
  for the full data, `.csv` for one row per scope (pooled,
  then each channel), `.txt` for the human summary.
- Everything is validated before any output is written --
  bad window, BPM range, channels, sample rate, a trim
  window running past the scene end, or fades longer than
  the window -- with a plain error and no partial file.
  Decoding is the only ffmpeg step; scanning is a streaming
  pure-Python pass keeping only the open window's energy
  and the finished windows' RMS levels. The report lands
  via a temporary file moved into place only on success, so
  a failed scan never clobbers a previous report, the
  source audio file, or the scene file itself. Python API:
  `measure_tempo()`, `tempo_pcm()`, `tempo_plan()`,
  `build_tempo_command()`, `format_tempo_report()`,
  `format_tempo_csv()`, `infer_tempo_format()`,
  `tempo_verdict()`, `TempoPlan`, `ChannelTempo`,
  `TempoResult`, `TempoError`, `TEMPO_REPORT_FORMATS`,
  `TEMPO_SAMPLE_RATES`, `TEMPO_DEFAULT_WINDOW`,
  `TEMPO_MAX_WINDOWS`, `TEMPO_DEFAULT_MIN_BPM`,
  `TEMPO_DEFAULT_MAX_BPM`, `TEMPO_MIN_CONFIDENCE`,
  `TEMPO_STEADY_CONFIDENCE`, `TEMPO_ONSET_THRESHOLD_DBFS`,
  `TEMPO_ONSET_GATE_FRACTION`.

## Musical key

`python3 -m reelcrew key scene.html --audio music.mp3`
measures the estimated musical key of a scene's fitted
soundtrack from its chromagram, on the exact track as it
sits under the film (trimmed, padded with silence or
looped, volume-adjusted and faded to the scene, or to a
`--start`/`--duration` trim window). With no `--audio`
it scans the exact-length silence placeholder and every
number reports honest zeros; a missing `--audio` file is
an error, as is an undecodable one. The `pitch` command
measures the note being sounded; this one estimates the
key the music is in.

```sh
python3 -m reelcrew key scene.html --audio music.mp3
python3 -m reelcrew key scene.html -o key.csv --audio music.mp3 --json
python3 -m reelcrew key scene.html -o key.json --audio music.mp3 --channels 1 --fft-size 16384
python3 -m reelcrew key scene.html --audio music.mp3 --start 10 --duration 30
```

- The fitted track is cut into fixed FFT windows
  (`--fft-size` samples, default 8192, a power of two
  from 1024 to 65536; the last window may be short and is
  zero-padded). Each window is Hann-windowed and
  transformed, and every bin between 50 and 5000 Hz --
  below that is rumble and DC, above it mostly harmonic
  fizz -- adds its magnitude to the pitch class (C, C#,
  ..., B) its frequency falls in, folding every octave
  onto twelve classes, per channel and on the pooled
  scope, which for key is the mono mix (the channels
  averaged frame by frame, so opposite-phase channels
  honestly cancel, as a mono fold-down would).
- The summed chroma, normalised to shares of the whole,
  is correlated against a major and a minor key profile
  for each tonic -- 24 candidate keys, the profiles
  weighting the tonic most, then the dominant, the
  mediant and the other scale degrees, with out-of-key
  classes low. The best fit is the estimated key and its
  correlation (0..1) is the confidence; the runner-up
  candidate and the margin over it are reported too, so
  a relative major/minor pair fitting almost equally
  well reads as uncertain instead of certain. Tonic
  names use sharp spelling (C# major, never Db).
- A key is reported only when the overall RMS reaches
  -50 dBFS, the best correlation reaches 0.6, at least
  three pitch classes hold a real share (5% each) of the
  chroma, no single class holds more than half of it,
  the strongest class stands clear of a flat chroma, and
  the winner beats the runner-up by a real margin, so
  silence, DC, noise, a steady single tone or drone, a
  bare power chord and a chromatic wash report no key:
  the key, tonic, mode, runner-up and margin are `null`
  in JSON (an empty field in CSV), never made up, while
  the confidence still shows the best correlation found
  when there was one to measure. Per channel and pooled
  it also reports the window count, the sample peak and
  overall RMS, the twelve pitch-class shares, how many
  classes hold a real share, and the strongest class
  with its share. The plain verdict names the pooled
  reading: `silence`, `no-key`, then `uncertain-key`
  (confidence under 0.85 or a margin under 0.08) or
  `clear-key`.
- A key estimate summarises the whole scanned window:
  music that modulates, or a long intro in another key,
  reads as whichever key dominates the scan, so trim
  with `--start`/`--duration` to ask about one section
  at a time.
- `--channels 1|2` defaults to stereo and `--sample-rate
  HZ` to 48000, as in the loudness command, whose decode
  is shared so both commands always scan the track as
  exported. The summary prints as text, the full data as
  JSON with `--json`, and/or to a `-o` report file:
  `.json` for the full data, `.csv` for one row per scope
  (pooled, then each channel) with the chroma shares as
  their own columns, `.txt` for the human summary.
- Everything is validated before any output is written --
  bad FFT size, channels, sample rate, a trim window
  running past the scene end, or fades longer than the
  window -- with a plain error and no partial file.
  Decoding is the only ffmpeg step; scanning is a
  streaming pure-Python pass keeping only the open FFT
  window per scope and each scope's summed chroma. The
  report lands via a temporary file moved into place
  only on success, so a failed scan never clobbers a
  previous report, the source audio file, or the scene
  file itself. Python API: `measure_key()`, `key_pcm()`,
  `key_plan()`, `build_key_command()`,
  `format_key_report()`, `format_key_csv()`,
  `infer_key_format()`, `key_verdict()`, `KeyPlan`,
  `ChannelKey`, `KeyResult`, `MusicalKeyError`,
  `KEY_REPORT_FORMATS`, `KEY_SAMPLE_RATES`,
  `KEY_DEFAULT_FFT_SIZE`, `KEY_MIN_FFT_SIZE`,
  `KEY_MAX_FFT_SIZE`, `KEY_MIN_FREQUENCY`,
  `KEY_MAX_FREQUENCY`, `KEY_NOTE_NAMES`,
  `KEY_MAJOR_PROFILE`, `KEY_MINOR_PROFILE`,
  `KEY_MIN_CONFIDENCE`, `KEY_CLEAR_CONFIDENCE`,
  `KEY_CLEAR_MARGIN`, `KEY_MIN_MARGIN`,
  `KEY_LEVEL_THRESHOLD_DBFS`, `KEY_SIGNIFICANT_SHARE`,
  `KEY_MIN_PITCH_CLASSES`, `KEY_MIN_DOMINANT_SHARE`,
  `KEY_MAX_DOMINANT_SHARE`.

## Animated SVG export

`python3 -m reelcrew svg scene.html -o preview.svg` exports one
scene as an animated SVG -- the scene kept as shapes and real text
instead of pixels, so it stays sharp at any size, weighs almost
nothing next to a raster preview, and plays inline in a browser
or a README with no JavaScript and no ffmpeg. Each element
carries SMIL animations for its timed window, its fades, and its
motion (the scene easings reproduced exactly as SMIL splines, no
sampling). Text uses the viewer's sans-serif, anchored like the
rasterizer and stretched to the bitmap renderer's exact width,
so layout matches the MP4. A viewer without SMIL still shows the
first frame, never a blank page.

```sh
python3 -m reelcrew svg scene.html -o preview.svg
python3 -m reelcrew svg scene.html -o preview.svg --width 1280 --loop 3
python3 -m reelcrew svg scene.html -o poster.svg --at 1.5 --transparent
python3 -m reelcrew svg scene.html --title "My scene" > preview.svg
```

- `--width PX` sets the displayed width (16-3840, aspect ratio
  kept, may upscale); the `viewBox` stays at the scene's native
  size, so the file scales cleanly either way. `--loop N` matches
  the other previews: `0` (the default) loops forever and `N`
  loops N more times after the first play, then freezes on the
  final frame.
- `--at SECONDS` exports a static snapshot of one instant
  instead of an animation -- a vector poster, elements at their
  positions and opacities then (`--loop` does not apply).
  `--transparent` omits the background rect for compositing over
  a page, and `--title TEXT` sets the accessible title (default
  `reelcrew scene`). Without `-o` the SVG prints to stdout;
  `--json` prints the export summary (or the error) as JSON and
  needs `-o`.
- Everything is validated before any output is written -- bad
  width, loop, `--at` outside the scene, or a non-`.svg` output
  -- with a plain error and no partial file. The write goes to a
  temporary file moved into place only on success, so a failed
  export never clobbers a previous SVG, and the scene file
  itself is never overwritten. Python API: `export_svg()`,
  `build_svg()`, `svg_plan()`, `SvgPlan`, `SvgResult`,
  `SvgError`.

## Frame-sequence export

`python3 -m reelcrew frames scene.html -o frames.zip` exports one
scene as a numbered PNG sequence -- `frame_000001.png`,
`frame_000002.png`, ... -- for handing a shot to another editor,
feeding a frame-by-frame tool, or inspecting exactly what the film
contains. An output ending in `.zip` is one archive; any other
output is a folder the frames are written into. Either way a
`manifest.json` travels with the frames, recording the size, frame
rate, trim window and each frame's scene time, so the sequence
stays self-describing after it leaves reelcrew. PNG is lossless,
so every frame is a frame the film really contains.

```sh
python3 -m reelcrew frames scene.html -o frames.zip
python3 -m reelcrew frames scene.html -o frames --fps 12 --width 480
python3 -m reelcrew frames scene.html -o clip.zip --start 1.5 --duration 2 --prefix shot
python3 -m reelcrew frames scene.html -o frames.zip --captions subs.srt --json
```

- Defaults are frame-exact, unlike the previews: `--fps` defaults
  to the scene's own frame rate and `--width` to the scene width.
  `--fps` is a cap (never above the scene's own fps -- no invented
  frames); an explicit width (16-3840) keeps the aspect ratio and
  may upscale, area-averaged when shrinking and nearest-neighbour
  when enlarging, exactly like the still export.
- `--start SECONDS` / `--duration SECONDS` trim a window out of the
  scene; the window must fit inside it. `--prefix NAME` renames the
  frames (`shot_000001.png`, ...); numbering is 1-based and
  zero-padded to at least six digits. `--captions subs.srt` (plus
  the usual caption options) burns each frame's cue in exactly as
  the MP4 does; captions timed past the scene end are an error.
  `--json` prints the export summary (or the error) as JSON.
- The zip is deterministic -- fixed entry timestamps, so the same
  scene with the same options produces the same archive bytes.
  Everything is validated before any output is written -- bad fps,
  width, prefix or trim window, a sequence over 10000 frames, or
  an output that would overwrite the scene -- with a plain error
  and no partial sequence. The result lands via a temporary
  file/folder moved into place only on success, so a failed export
  never clobbers a previous one, and a folder target that already
  contains files is refused rather than merged into, so stale
  frames can never survive into a new sequence. No `ffmpeg`
  needed. Python API: `export_frames()`, `frames_plan()`,
  `frame_name()`, `FramesPlan`, `FramesResult`, `FramesError`.

## Sprite-sheet atlas export

`python3 -m reelcrew spritesheet scene.html -o atlas.png` tiles the
sampled frames into ONE PNG atlas and writes `atlas.json` beside it
mapping each frame's rectangle (x, y, width, height) and scene time
-- the shape game engines, web animation, and thumbnail strips
consume. Sampling matches the frame-sequence export (scene fps by
default, `--fps` caps never above it, `--width` per frame keeping
aspect, `--start`/`--duration` trim, `--captions` burn-in);
`--columns` fixes the grid (default near-square) and `--padding PX`
adds background-filled gaps between tiles to stop texture bleeding.
The atlas is capped at about 64 megapixels with a plain error
instead of a giant allocation. Both files land atomically, the
output must end in `.png`, overwriting the scene is refused, and
`--json` prints the summary (or the error). No ffmpeg needed.

## Multi-scene timelines

`python3 -m reelcrew timeline timeline.json -o film.mp4` joins several
scenes into one MP4. The timeline is a small JSON file; scene paths are
resolved relative to the timeline file's own folder (not where you run
the command), so a project folder can be moved as a whole.

```json
{
  "crossfade": 0.5,
  "scenes": [
    {"file": "intro.html", "duration": 2},
    {"file": "main.html"},
    "outro.html"
  ]
}
```

- Each entry is a scene path string, or an object with `file` plus
  optional `duration` and `crossfade`.
- `duration` overrides how long the scene plays; its animation is
  time-scaled proportionally to fit, so the whole scene still shows
  (a 3s scene at `"duration": 6` plays at half speed). Default: the
  scene's own duration.
- `crossfade` is the seconds spent fading from that scene into the
  next; the top-level value is the default for every join and a
  per-scene value overrides it (0 = hard cut, the default). During a
  crossfade the outgoing tail and incoming head play together and
  blend, so the total runtime is the scene durations summed minus the
  crossfades.
- All scenes must be the same width and height. An optional top-level
  `fps` sets the output frame rate (default: the first scene's fps;
  scenes with a different fps are sampled by time).
- A bare JSON list of entries works as shorthand for
  `{"scenes": [...]}` with hard cuts.
- Everything is validated before any output is written -- missing
  files, an empty scene list, bad durations, a crossfade as long as a
  neighbouring scene, mismatched sizes -- with a plain error naming
  the offending scene. Python API: `load_timeline()`,
  `parse_timeline()`, `render_timeline()`, `blend_frames()`,
  `Timeline`, `TimelineEntry`, `TimelineResult`, `TimelineError`.

### Traveller handoffs

When an object (a product, a character, a shape) passes from one scene
into the next, declare the values that describe it on both sides of the
join, and reelcrew checks they match before rendering:

```json
{
  "handoff_tolerance": 0.5,
  "scenes": [
    {"file": "intro.html", "exit": {"x": 620, "y": 180, "scale": 1}},
    {"file": "main.html", "arrival": {"x": 620, "y": 180, "scale": 1}}
  ]
}
```

- `exit` is the traveller as it leaves a scene, `arrival` as it enters
  the next; keys are your own names (`x`, `rotation`, `speed`,
  `opacity`...) and values must be numbers.
- A value missing on one side, or differing by more than
  `handoff_tolerance` (default `0.000001`), fails with an error naming
  the join and both values -- the traveller cannot visibly jump at the
  cut. Joins where neither scene declares values are not checked.
- Python API: `validate_handoffs()`, `Handoff`, `HandoffReport`, plus
  `Timeline.handoffs()` / `Timeline.handoff_report()`.

## Batch rendering

`python3 -m reelcrew batch batch.json` renders many scenes to many
MP4s from one JSON manifest -- a whole set of films in one run,
instead of one command per film. Paths resolve relative to the
manifest file's own folder (like timeline paths), so a project
folder can be moved as a whole.

```json
{
  "defaults": {"fps": 24, "width": 640},
  "jobs": [
    {"name": "intro", "scene": "intro.html", "output": "out/intro.mp4"},
    {"scene": "main.html", "output": "out/main.mp4", "duration": 4,
     "audio": {"file": "music.mp3", "volume": 0.8, "fade_out": 1},
     "captions": {"file": "subs.srt", "position": "bottom"}}
  ]
}
```

- Each job needs `scene` and `output` (which must end in `.mp4`);
  `name` is an optional unique label for reports. A bare JSON list
  of jobs works as shorthand for `{"jobs": [...]}`. At most 256
  jobs per manifest.
- Per-job options: `fps` (whole number 1-60; the scene is sampled
  by time at the new rate), `width` (even, 16-3840; aspect ratio
  kept, height rounded to even, area-averaged shrinking and
  nearest-neighbour enlarging like the still export), and
  `duration` (seconds; the scene's animation is time-scaled to
  fit, as in a timeline). Defaults are the scene's own fps, width
  and duration.
- `audio` and `captions` take the same options as `render` /
  `timeline`, as a path string or an object, fitted to that job's
  film length (captions are burned in at the output size).
- `defaults` may set `fps` / `width` / `duration` / `audio` /
  `captions` for every job; a job's own value wins. `audio` and
  `captions` objects merge key by key (a default volume plus a
  per-job file works), and `"audio": null` / `"captions": null`
  turns a default track off for one job.
- **Every job is validated before any rendering starts** -- missing
  or unparseable scenes, missing audio/caption files, bad options,
  captions timed past the film, audio fades longer than the film,
  duplicate outputs or names, an output that would overwrite any
  input file or the manifest itself, unknown keys -- and all
  problems found are reported together, each naming its job, so
  one fix-and-rerun cycle can clear the whole list. Exit code `1`
  means nothing was written.
- Rendering is all-or-nothing: each film is encoded to a temporary
  file beside its output, and all of them are moved into place
  only after every job succeeds, so a failed batch leaves every
  previous output untouched and no temporary files behind.
- `--dry-run` validates every job and prints the plan (scene,
  output, size, fps, frames, duration per job) while writing
  nothing -- no outputs, no folders, and no ffmpeg needed.
  `--json` prints the summary machine-readably (per-job status
  `planned` or `written`, sizes, and totals), and with `--json` an
  error is printed as JSON too (`{"ok": false, ...}`), still with
  exit code `1`. Python API: `load_batch()`, `parse_batch()`,
  `render_batch(source, dry_run=False)`, `Batch`, `BatchJob`,
  `BatchResult`, `BatchJobResult`, `BatchError`.

## Audio tracks

Both `render` and `timeline` take one audio track -- music or voice --
muxed into the MP4 as AAC:

```sh
python3 -m reelcrew render scene.html -o film.mp4 --audio music.mp3 \
    --audio-volume 0.8 --audio-fade-in 0.5 --audio-fade-out 1
python3 -m reelcrew timeline timeline.json -o film.mp4 \
    --audio music.mp3 --audio-loop
```

- The track is fitted to the film exactly: longer audio is trimmed,
  shorter audio is padded with silence, and `--audio-loop` repeats it
  until the film ends instead of padding. For a timeline the length
  is the total runtime (scene durations minus crossfade overlaps).
- `--audio-volume` is 0-2 (1 = unchanged, the default).
  `--audio-fade-in` / `--audio-fade-out` are seconds; the fade-out is
  anchored to the end of the film, so it lands correctly even when
  the source file is shorter than the film.
- A timeline JSON may declare the track instead, with the file
  resolved relative to the timeline file like scene paths; the CLI
  options override it:

  ```json
  {"scenes": ["intro.html", "main.html"],
   "audio": {"file": "music.mp3", "volume": 0.8,
             "fade_in": 0.5, "fade_out": 1, "loop": false}}
  ```

- Everything is validated before any output is written -- missing or
  empty audio file, volume outside 0-2, negative fades, fades together
  longer than the film, or an `--audio-*` modifier without `--audio`
  -- with a plain error and no partial MP4. Without `--audio` the
  output is silent, exactly as before. Python API: `AudioTrack`,
  `validate_audio()`, `make_audio_track()`, `parse_audio()`,
  `audio_filter()`, `audio_input_args()`, `AudioError`, plus
  `render(scene, out, audio=track)` and
  `render_timeline(source, out, audio=track)`.

## Captions (SRT burn-in)

Both `render` and `timeline` can burn captions from a standard
SubRip (`.srt`) file into the picture -- white text, centred, on a
translucent dark bar, so they show in every player:

```sh
python3 -m reelcrew render scene.html -o film.mp4 --captions subs.srt
python3 -m reelcrew timeline timeline.json -o film.mp4 \
    --captions subs.srt --caption-size 28 --caption-position bottom
```

- Timing is exact to the frame: cue times are kept as integer
  milliseconds and a cue is visible on frame `i` exactly when
  `start <= i / fps < end`, so a cue starting on a frame boundary
  appears on that frame, never one early or late. For timelines the
  cues are timed against the total runtime and drawn over
  crossfades (captions do not fade with the scenes).
- `--caption-size` is the text height in pixels (default:
  automatic, about 1/18 of the frame height). `--caption-position`
  is `bottom` (the default), `top`, or `center`;
  `--caption-margin` sets the distance from the frame edge in
  pixels. Long lines wrap to the canvas width; explicit line
  breaks in the SRT are kept.
- A timeline JSON may declare the captions instead, with the file
  resolved relative to the timeline file like scene paths; the CLI
  options override it:

  ```json
  {"scenes": ["intro.html", "main.html"],
   "captions": {"file": "subs.srt", "size": 28, "position": "bottom"}}
  ```

- Everything is validated before any output is written -- missing
  or unparseable SRT, cues out of order or overlapping, a cue
  ending past the end of the film or falling between frames, a
  word wider than the frame at the chosen size, bad
  size/position/margin, or a `--caption-*` modifier without
  `--captions` -- with a plain error naming the cue and no partial
  MP4. Inline SRT markup (`<i>`, `{\an8}`) is stripped; the
  built-in font has one style. Python API: `CaptionTrack`,
  `CaptionCue`, `parse_srt()`, `load_captions()`,
  `make_caption_track()`, `parse_captions()`,
  `validate_captions()`, `wrap_caption_lines()`, `draw_captions()`,
  `CaptionError`, plus `captions=` parameters on `render()` /
  `render_timeline()`.

## Subtitle export (SRT / WebVTT)

`python3 -m reelcrew captions scene.html -o subs.srt` turns the
scene's own timed `text` elements into a standard subtitle file --
the reverse of the burn-in above -- so the words can travel as a
separate, selectable track for players, platforms and translators
instead of living only as pixels. `-o subs.vtt` writes WebVTT; the
format comes from the extension, or from `--format srt|vtt` (which
must agree with a `.srt`/`.vtt` extension, and may name the format
for any other extension). With no `-o` the subtitles print to
stdout (SRT unless `--format` says otherwise), ready to pipe.

```sh
python3 -m reelcrew captions scene.html -o subs.srt
python3 -m reelcrew captions scene.html -o subs.vtt --min-duration 1.2 --min-gap 0.08
python3 -m reelcrew captions scene.html --format vtt > subs.vtt
python3 -m reelcrew captions scene.html -o subs.srt --json
```

- Cues never overlap (neither format allows it): when several text
  elements are on screen at once, the timeline splits at every
  start/end boundary and each interval becomes one cue whose lines
  are the active texts in document order -- a title that stays up
  while a subtitle joins it exports as the title alone, then title
  over subtitle. Exact duplicate lines in one cue collapse to one,
  whitespace is normalised (explicit line breaks are kept), and
  fully transparent text (`data-opacity="0"`) is skipped, since it
  is not on screen. Times are integer milliseconds, rounded
  half-up, and every cue lasts at least 1ms.
- `--merge-gap SECONDS` merges identical consecutive cues separated
  by at most that much silence (default `0`: only touching or
  overlapping repeats merge, so a held line does not flicker).
  `--min-gap SECONDS` trims cue ends so at least that much silence
  separates consecutive cues. `--min-duration SECONDS` extends
  short cues where there is room -- never past the next cue
  (keeping `--min-gap`) and never past the end of the scene.
- WebVTT output carries the `WEBVTT` header, dot-millisecond
  timestamps, and `&`/`<`/`>` escaped as the format requires; SRT
  is numbered cues with comma milliseconds and literal text, and
  round-trips through the burn-in parser above. `--json` prints
  the export summary (or the error) as JSON and needs `-o`, since
  stdout is where the subtitles themselves go.
- Everything is validated before any output is written -- a scene
  with no visible text, a format/extension mismatch, an unknown
  extension without `--format`, out-of-range options, a
  `--min-gap` that would erase a cue, or an output that would
  overwrite the scene -- with a plain error and no partial file.
  The export goes to a temporary file moved into place only on
  success, so a failed export never clobbers a previous subtitle
  file. No `ffmpeg` needed. Python API: `export_subtitles()`,
  `build_subtitle_cues()`, `format_subtitles()`,
  `infer_subtitle_format()`, `SubtitleResult`, `SubtitleError`,
  `SUBTITLE_FORMATS`.


## Chapter export

`python3 -m reelcrew chapters scene.html` derives chapter markers
from the scene's timed `text` elements -- one chapter per title
card, starting when that text appears -- for the places viewers
actually navigate: a platform description, a JSON sidecar, or real
chapter markers muxed into the film. With no `-o` the chapters
print to stdout as `MM:SS Title` lines (`H:MM:SS` past an hour),
the shape platforms read from a description; `-o chapters.json`
writes JSON with exact millisecond starts/ends, and
`-o chapters.ffmeta` writes an ffmpeg metadata file to mux in
with `ffmpeg -i film.mp4 -i chapters.ffmeta -map_metadata 1
-codec copy out.mp4`. `--format text|json|ffmetadata` names the
format outright (it must agree with a `.json`/`.ffmeta`
extension; `.txt` is text unless `--format ffmetadata` says so).

```sh
python3 -m reelcrew chapters scene.html
python3 -m reelcrew chapters scene.html -o chapters.txt --min-gap 10
python3 -m reelcrew chapters scene.html -o chapters.ffmeta --start-offset 90
python3 -m reelcrew chapters scene.html -o chapters.json --json
```

- Candidates are the visible text elements (`data-opacity="0"` is
  skipped), titled by their first non-empty line, ordered by start
  time. Several starting in the same millisecond collapse to the
  largest text -- the heading, not the caption under it -- and a
  candidate repeating the previous chapter's title is dropped;
  both are counted in the `--json` summary.
- The first chapter is pinned to the scene start even if its
  title card fades in a moment later, so the list covers the
  whole scene and a description list begins at `00:00` as
  platforms require. Each chapter ends where the next begins, the
  last at the scene end. The text form floors to whole seconds (a
  marker never points past its title's appearance); JSON and
  ffmetadata keep exact milliseconds, and ffmetadata titles escape
  `\`, `=`, `;` and `#` as the format requires.
- `--min-gap SECONDS` drops chapters starting less than that
  after the previous kept chapter (`10` matches the minimum
  chapter length common platforms enforce). `--start-offset
  SECONDS` shifts every marker later, for a scene placed inside a
  longer film. `--json` prints the export summary (or the error)
  as JSON and needs `-o`, since stdout is where the chapters
  themselves go.
- Everything is validated before any output is written -- a scene
  with no visible text, a format/extension mismatch, an unknown
  extension without `--format`, out-of-range options, or an
  output that would overwrite the scene -- with a plain error and
  no partial file. The export goes to a temporary file moved into
  place only on success, so a failed export never clobbers a
  previous chapter file. No `ffmpeg` needed to export. Python
  API: `export_chapters()`, `build_chapters()`,
  `format_chapters()`, `format_timestamp()`,
  `infer_chapter_format()`, `Chapter`, `ChapterResult`,
  `ChapterError`, `CHAPTER_FORMATS`.

## Transcript export

`python3 -m reelcrew transcript scene.html` turns the scene's timed
`text` elements into a document a person reads, searches, or quotes
-- the accessibility/transcript companion to the film, distinct from
the player-facing subtitles and the navigation chapters above.
Every visible text element becomes one entry in appearance order:
overlapping elements stay separate entries (they are not stacked
into shared cues) and a line repeated later is kept again, because a
transcript records what was shown. With no `-o` the transcript prints
to stdout as `[MM:SS]`-prefixed paragraphs (`[H:MM:SS]` past an
hour, floored to whole seconds); `-o transcript.md` writes Markdown
(a `#` heading plus bold-timestamp list entries) and
`-o transcript.json` writes JSON with exact millisecond starts/ends.
`--format text|markdown|json` names the format outright (it must
agree with a `.txt`/`.md`/`.json` extension).

```sh
python3 -m reelcrew transcript scene.html
python3 -m reelcrew transcript scene.html -o transcript.md --title "My Film"
python3 -m reelcrew transcript scene.html --no-timestamps > reading.txt
python3 -m reelcrew transcript scene.html -o transcript.json --json
```

- Whitespace inside an element is normalised, explicit line breaks
  are kept (continuation lines indent under the timestamp), and
  fully transparent text (`data-opacity="0"`) is skipped and
  counted. Times are integer milliseconds, rounded half-up and
  clamped inside the scene.
- `--no-timestamps` drops the `[MM:SS]` markers for a clean reading
  copy (JSON keeps the exact millisecond times and omits only the
  `timestamp` field). `--title TEXT` heads the document: a plain
  first line in text, the `#` heading in Markdown (default
  `Transcript`), a `title` field in JSON. `--json` prints the export
  summary (entries, words, skipped count) or the error as JSON and
  needs `-o`, since stdout is where the transcript itself goes.
- Everything is validated before any output is written -- a scene
  with no visible text, a format/extension mismatch, an unknown
  extension without `--format`, an empty or over-long title, or an
  output that would overwrite the scene -- with a plain error and
  no partial file. The export goes to a temporary file moved into
  place only on success, so a failed export never clobbers a
  previous transcript. No `ffmpeg` needed. Python API:
  `export_transcript()`, `build_transcript()`,
  `format_transcript()`, `infer_transcript_format()`,
  `TranscriptEntry`, `TranscriptResult`, `TranscriptError`,
  `TRANSCRIPT_FORMATS`.

## Shot list export

`python3 -m reelcrew shotlist scene.html` lists every timed element
of the scene -- text, rect and circle alike, unlike the
text-only subtitles, chapters and transcript above -- as the
production table a producer, editor or reviewer checks a scene
against without rendering it. One row per visible element, in
start order (document order breaks ties, overlaps stay separate
rows), with columns `index`, `start`, `end`, `duration` and
`label`: the element's own text for a text element, or a compact
shape description otherwise (`rect 560x8 #2b3245 at (40,292)`,
`circle r=46 #f2c14e at (320,330) -> (320,150)`, the arrow when
the element moves). With no `-o` the shot list prints to stdout
as CSV (times in seconds to three decimals); `-o shots.md` writes
a Markdown table under a `# Shot list` heading and `-o shots.json`
writes JSON with exact millisecond times and each element's kind.
`--format csv|markdown|json` names the format outright (it must
agree with a `.csv`/`.md`/`.json` extension).

```sh
python3 -m reelcrew shotlist scene.html
python3 -m reelcrew shotlist scene.html -o shots.csv
python3 -m reelcrew shotlist scene.html --kind text --min-duration 1
python3 -m reelcrew shotlist scene.html -o shots.json --json
```

- `--kind text|rect|circle` keeps only one kind of element and
  `--min-duration SECONDS` drops rows shorter than that; fully
  transparent elements (`data-opacity="0"`) are always skipped.
  Every drop is counted in the summary. Text labels are
  whitespace-normalised with explicit line breaks joined by
  ` / `; times are integer milliseconds, rounded half-up and
  clamped inside the scene, so `duration` always equals
  `end - start`.
- `--json` prints the export summary (shots, elements, skipped
  counts) or the error as JSON and needs `-o`, since stdout is
  where the shot list itself goes.
- Everything is validated before any output is written -- a scene
  with no rows left, a format/extension mismatch, an unknown
  extension without `--format`, an out-of-range option, or an
  output that would overwrite the scene -- with a plain error and
  no partial file. The export goes to a temporary file moved into
  place only on success, so a failed export never clobbers a
  previous shot list. No `ffmpeg` needed. Python API:
  `export_shotlist()`, `build_shotlist()`, `format_shotlist()`,
  `infer_shotlist_format()`, `Shot`, `ShotlistResult`,
  `ShotlistError`, `SHOTLIST_FORMATS`.

## Beat planning

`python3 -m reelcrew captions examples/hello.html -o hello.srt
python3 -m reelcrew captions examples/hello.html -o hello.vtt
python3 -m reelcrew captions examples/hello.html --format vtt
python3 -m reelcrew palette examples/hello.html
python3 -m reelcrew palette examples/hello.html --format css -o palette.css
python3 -m reelcrew beats --bpm 120 --duration 30 --fps 24` plans
where each musical beat lands on the film's frame grid:

- Every beat's frame is rounded **once, from its absolute time**
  (`offset + beat * 60 / bpm`). Rounding the frames-per-beat interval
  and accumulating it drifts -- at 100 BPM and 24 fps a beat is 14.4
  frames, so accumulating a rounded 14-frame step lands beat 10 four
  frames early. Absolute rounding keeps every landing within half a
  frame of the true beat, however long the film runs.
- `--offset` is the seconds from the film's start to beat 0 (music
  rarely starts exactly on frame 0). `--every 0.5` plans eighth notes,
  `--every 4` one landing per bar of four.
- `--settle 0.25` budgets a still hold before each landing: motion
  must finish by the reported frame so the frame sits settled for that
  long before the beat hits. Landings whose settle cannot fit (before
  the film starts, or swallowing the previous beat) are flagged.
- `--json` prints the plan machine-readably. Python API:
  `plan_beats()` / `beat_plan()`, `beat_time()`, `beat_frame()`,
  `frame_for_time()`, `settle_frames()`, and `hero_landing()` for one
  chosen landing's budget (arrival frame, motion-end deadline, and any
  shortfall against the earliest frame motion may end).

## Honest Phase 1 limits

- Text uses a tiny built-in 5x7 bitmap font (uppercase, digits, basic
  punctuation) so output is identical on any machine; real font support
  comes later.
- Shapes are flat rects and circles. No images, gradients, or CSS.
  Audio is one track per film (no mixing of several tracks yet).
  Burned-in captions use the same bitmap font, so unsupported
  characters draw as `?`; subtitle export writes the scene's text
  as SRT/WebVTT files, but no subtitle stream is muxed into the
  MP4 yet.
- The HTML is a scene description, not a browser: only the attributes
  above are read; other markup is ignored.
- MP4 rendering (`render`, `timeline` and `batch`) requires
  `ffmpeg` with libx264 on PATH, and `gif`/`webp`/`apng`/`avif`/`webm`/`mov`/`soundtrack`/`waveform`/`loudness`/`normalize`/`silence`/`peaks`/`crest`/`stereo`/`offset`/`clipping`/`spectrum`/`zerocross`/`envelope`/`pitch`/`tempo`
  require `ffmpeg` (WebP also needs its libwebp encoder, AVIF its
  libaom-av1 encoder, WebM its libvpx-vp9 encoder and libopus
  for audio, MOV its prores_ks encoder, soundtrack/normalize MP3 its
  libmp3lame encoder);
  `check`, `inspect`, `storyboard`, `sheet`, `frame`, `frames`,
  `captions`, `chapters`, `transcript`, `shotlist`, `svg`, `beats` and `batch --dry-run` need only Python. Batch jobs render one after
  another (no parallel rendering yet). Timeline joins are crossfades or hard cuts only -- no
  wipes, slides or other transition effects yet. Beat planning is
  arithmetic on the tempo you give it; it does not listen to audio or
  detect beats.

## Roadmap (in order, one step at a time)

1. **Engine** — this phase: HTML scene -> MP4 and multi-scene timelines
   with crossfades and audio tracks, then richer scenes (images, real
   fonts, more transition types).
2. **Agent crew** — named specialist agents that plan and build scenes
   through gated documents: a plan is written and approved before work,
   and a judge checks the result before it ships.
3. **Local + cloud models** — Ollama for local models and bring-your-own-key
   cloud models in one mixed crew, with a cost meter. The boss checks your
   GPU/VRAM and *suggests* models and settings that fit (Fast / Balanced /
   Best); you decide, and nothing is ever auto-downloaded. Keys stay in
   your browser/local machine only; the code stays open.
4. **Real app control** — drive editors people already use, one at a time:
   CapCut and DaVinci Resolve first, then After Effects and Premiere Pro,
   with a specialist agent per app and judge QC on the export.
5. **Assistant entry points** — start and steer jobs from WhatsApp/Telegram.
6. **Computer-use voice steering** — last, because it is the riskiest:
   watch the screen live, steer by voice, with safety pauses before
   anything is sent or deleted.

Companion projects by the same author: a filmmaking skills library
(methods the crew follows) and a skillpack tool (installs and shares
those skills).

## Development

```sh
python3 -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](LICENSE).
