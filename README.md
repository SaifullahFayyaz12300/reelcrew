# reelcrew

Code-driven video, built in the open one phase at a time.

**Phase 1 engine (this release, 0.2.0):** a small engine core that turns
an HTML scene file into an MP4, checks it for likely mistakes, and
exports a storyboard contact sheet. Python standard library only, plus
`ffmpeg` for H.264 encoding. No installs, no account, no network.

```sh
python3 -m reelcrew check examples/hello.html
python3 -m reelcrew inspect examples/hello.html
python3 -m reelcrew storyboard examples/hello.html -o sheet.png
python3 -m reelcrew render examples/hello.html -o hello.mp4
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

## Honest Phase 1 limits

- Text uses a tiny built-in 5x7 bitmap font (uppercase, digits, basic
  punctuation) so output is identical on any machine; real font support
  comes later.
- Shapes are flat rects and circles. No images, audio, gradients, or CSS.
- The HTML is a scene description, not a browser: only the attributes
  above are read; other markup is ignored.
- MP4 rendering requires `ffmpeg` with libx264 on PATH; `check`,
  `inspect` and `storyboard` need only Python.

## Roadmap (in order, one step at a time)

1. **Engine** — this phase: HTML scene -> MP4, then richer scenes (images,
   audio tracks, real fonts, transitions).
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
