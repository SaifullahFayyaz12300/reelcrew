# reelcrew

HTML scenes in, finished video out.

![Rendered by reelcrew](assets/proof.gif)

Video made by code, not by an AI generator. You write a scene as HTML, reelcrew renders it frame by frame and gives you a real film file. Same input, same output, every time.

## What it does

- Join scenes into one film, with crossfades
- Burn captions, add music and voice tracks
- Measure and fix loudness for YouTube and socials, export per-window peak/RMS data, crest-factor/dynamic-range, stereo balance/phase, DC offset/drift, clipping/near-clipping, frequency-spectrum (band energy, centroid, dominant frequency) zero-crossing (crossing rate, implied frequency, longest gap) amplitude-envelope (loudest window, attack/decay, dynamic range), fundamental-pitch (median/mean/min/max Hz, voiced share, confidence, nearest note) tempo (estimated BPM, beat interval, onset count, confidence) and musical-key (estimated tonic/mode, confidence, runner-up, pitch-class shares) reports
- Export MP4, WebM, ProRes MOV, GIF, WebP and stills
- Check scenes for mistakes before you render

## Try it

```bash
python3 -m reelcrew check examples/hello.html
python3 -m reelcrew storyboard examples/hello.html -o sheet.png
```

Full command reference: [docs/full-reference.md](docs/full-reference.md) · MIT licence
