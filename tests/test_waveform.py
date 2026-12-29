import contextlib
import io
import json
import math
import shutil
import struct
import tempfile
import unittest
import wave
import zlib
from pathlib import Path

from reelcrew import __version__
from reelcrew.audio import AudioError, AudioTrack
from reelcrew.cli import main
from reelcrew.scene import parse_scene
from reelcrew.waveform import (MARKERS, STYLES, WaveformError,
                               build_waveform_command, draw_waveform,
                               export_waveform, peaks_from_pcm,
                               waveform_plan)

# 160x90, 10 fps, 2 seconds; two timed texts (chapter/caption
# material) plus a rect.
SCENE = ('<section class="scene" data-width="160" data-height="90" '
         'data-fps="10" data-duration="2" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="2" '
         'data-x="0" data-y="35" data-w="40" data-h="20" '
         'data-color="#f2c14e"></div>'
         '<h1 data-kind="text" data-start="0.2" data-end="2" '
         'data-x="80" data-y="20" data-size="20" data-align="center" '
         'data-color="#ffffff">OPENING</h1>'
         '<p data-kind="text" data-start="1.0" data-end="2" '
         'data-x="80" data-y="70" data-size="12" data-align="center" '
         'data-color="#9fb2c8">SECOND PART</p></section>')

PLAIN = ('<section class="scene" data-width="160" data-height="90" '
         'data-fps="10" data-duration="2" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="2" '
         'data-x="0" data-y="35" data-w="40" data-h="20" '
         'data-color="#f2c14e"></div></section>')

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"
FFMPEG = shutil.which("ffmpeg")


def write_wav(path, seconds=1.0, rate=8000, amplitude=8000,
              channels=1):
    """A small real WAV file (sine tone) for audio tests."""
    frames = b""
    for i in range(int(seconds * rate)):
        sample = int(amplitude * math.sin(2 * math.pi * 440 * i / rate))
        frames += struct.pack("<h", sample) * channels
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(frames)
    return path


def png_pixels(data):
    """(width, height, rows of RGB bytes) decoded from our PNGs."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, width, height, idat = 8, None, None, b""
    while pos < len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        tag = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        if tag == b"IHDR":
            width, height = struct.unpack(">II", chunk[:8])
        elif tag == b"IDAT":
            idat += chunk
        pos += 12 + length
    raw = zlib.decompress(idat)
    stride = width * 3 + 1
    rows = [raw[y * stride + 1:(y + 1) * stride] for y in range(height)]
    return width, height, rows


def pixel(rows, x, y):
    return tuple(rows[y][x * 3:x * 3 + 3])


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults(self):
        plan = waveform_plan(self.scene)
        self.assertEqual((plan.width, plan.height), (1200, 240))
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.channels, 1)
        self.assertEqual(plan.style, "bars")
        self.assertEqual(plan.markers, "both")
        self.assertTrue(plan.labels)
        self.assertTrue(plan.rms)
        self.assertFalse(plan.normalize)
        self.assertIsNone(plan.audio)
        self.assertEqual(plan.background, (0x10, 0x13, 0x1a))
        self.assertEqual(plan.color, (0x4e, 0xc9, 0xf2))
        self.assertEqual(plan.marker_color, (0xf2, 0xc1, 0x4e))

    def test_markers_from_timed_text(self):
        plan = waveform_plan(self.scene)
        kinds = [(m.kind, m.time) for m in plan.marker_list]
        # First chapter pinned to 0; captions at cue starts.
        self.assertIn(("chapter", 0.0), kinds)
        self.assertIn(("chapter", 1.0), kinds)
        self.assertIn(("caption", 0.2), kinds)
        titles = [m.label for m in plan.marker_list
                  if m.kind == "chapter"]
        self.assertEqual(titles, ["OPENING", "SECOND PART"])

    def test_marker_modes(self):
        for mode, expected in (("none", set()),
                               ("chapters", {"chapter"}),
                               ("captions", {"caption"}),
                               ("both", {"chapter", "caption"})):
            plan = waveform_plan(self.scene, markers=mode)
            self.assertEqual({m.kind for m in plan.marker_list},
                             expected, mode)

    def test_no_text_scene_has_no_markers_not_an_error(self):
        plan = waveform_plan(parse_scene(PLAIN))
        self.assertEqual(plan.marker_list, ())

    def test_trim_window_filters_markers(self):
        plan = waveform_plan(self.scene, start=0.5, duration=1.0)
        self.assertEqual((plan.start, plan.duration), (0.5, 1.0))
        times = [m.time for m in plan.marker_list]
        self.assertTrue(all(0.5 <= t < 1.5 for t in times))
        self.assertNotIn(0.0, times)
        self.assertIn(1.0, times)

    def test_analysis_rate_bounds(self):
        # 1200 columns over 2s wants 9600 Hz.
        self.assertEqual(waveform_plan(self.scene).analysis_rate, 9600)
        # A long scene floors at 1000 Hz (bounded buffer).
        long_scene = parse_scene(SCENE.replace('data-duration="2"',
                                               'data-duration="600"'))
        self.assertEqual(waveform_plan(long_scene).analysis_rate, 1000)
        # A very short, very wide picture caps at 48000 Hz.
        plan = waveform_plan(self.scene, width=8000, duration=0.1)
        self.assertEqual(plan.analysis_rate, 48000)
        self.assertEqual(plan.samples, 4800)

    def test_validation(self):
        bad = [
            dict(width=63), dict(width=8001), dict(width=1200.5),
            dict(width=True), dict(height=31), dict(height=2001),
            dict(channels=0), dict(channels=3), dict(channels="2"),
            dict(style="dots"), dict(markers="all"),
            dict(background="not-a-colour"), dict(color="#12345"),
            dict(marker_color=7), dict(labels="yes"), dict(rms=1),
            dict(normalize=None), dict(start=-0.1), dict(start=2.0),
            dict(start=float("nan")), dict(duration=0),
            dict(duration=-1), dict(start=1.5, duration=1.0),
            dict(duration=float("inf")),
        ]
        for kwargs in bad:
            with self.assertRaises(WaveformError, msg=str(kwargs)):
                waveform_plan(self.scene, **kwargs)

    def test_colour_forms(self):
        plan = waveform_plan(self.scene, background="#000",
                             color="white", marker_color="#FF0000")
        self.assertEqual(plan.background, (0, 0, 0))
        self.assertEqual(plan.color, (255, 255, 255))
        self.assertEqual(plan.marker_color, (255, 0, 0))

    def test_audio_validated_against_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav")
            track = AudioTrack(tone, fade_in=1.5, fade_out=1.0)
            with self.assertRaises(AudioError):
                waveform_plan(self.scene, audio=track)
            ok = AudioTrack(tone, fade_in=0.5, fade_out=0.5)
            plan = waveform_plan(self.scene, audio=ok, duration=1.0)
            self.assertIs(plan.audio, ok)
            with self.assertRaises(AudioError):
                waveform_plan(self.scene,
                              audio=AudioTrack(Path(tmp) / "no.wav"))


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silence_command(self):
        cmd = build_waveform_command("ffmpeg", waveform_plan(self.scene))
        joined = " ".join(cmd)
        self.assertIn("anullsrc=channel_layout=mono", joined)
        self.assertIn("-f f32le -", joined)
        self.assertIn("-t 2", joined)
        self.assertIn("-ac 1", joined)

    def test_fitted_audio_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav")
            track = AudioTrack(tone, volume=0.5, fade_out=0.5,
                               loop=True)
            plan = waveform_plan(self.scene, audio=track, channels=2)
            cmd = build_waveform_command("ffmpeg", plan)
            joined = " ".join(cmd)
            self.assertIn("-stream_loop -1", joined)
            self.assertIn("atrim=0:2", joined)
            self.assertIn("apad=whole_dur=2", joined)
            self.assertIn("volume=0.5", joined)
            self.assertIn("afade=t=out:st=1.5:d=0.5", joined)
            self.assertIn("-ac 2", joined)
            self.assertNotIn("anullsrc", joined)


class PeakTests(unittest.TestCase):
    def test_peaks_min_max_rms(self):
        data = struct.pack("<4f", 0.5, -0.25, 1.0, 0.0)
        lanes = peaks_from_pcm(data, channels=1, columns=2)
        self.assertEqual(len(lanes), 1)
        (lo, hi, rms), (lo2, hi2, rms2) = lanes[0]
        self.assertEqual((lo, hi), (-0.25, 0.5))
        self.assertAlmostEqual(rms, math.sqrt((0.25 + 0.0625) / 2))
        self.assertEqual((lo2, hi2), (0.0, 1.0))
        self.assertAlmostEqual(rms2, math.sqrt(0.5))

    def test_peaks_stereo_deinterleave(self):
        data = struct.pack("<4f", 0.5, -0.25, 0.5, -0.5)
        lanes = peaks_from_pcm(data, channels=2, columns=1)
        self.assertEqual(lanes[0][0][:2], (0.5, 0.5))
        self.assertEqual(lanes[1][0][:2], (-0.5, -0.25))

    def test_peaks_more_columns_than_samples_and_partial(self):
        data = struct.pack("<1f", 0.5) + b"\x00\x00"
        lanes = peaks_from_pcm(data, channels=1, columns=4)
        self.assertEqual(len(lanes[0]), 4)
        self.assertTrue(all(lo == hi == 0.0
                            for lo, hi, _ in lanes[0][:3]))
        self.assertEqual(lanes[0][3][:2], (0.5, 0.5))
        self.assertEqual(peaks_from_pcm(b"", 1, 3)[0],
                         ((0.0, 0.0, 0.0),) * 3)

    def test_peaks_validation(self):
        with self.assertRaises(WaveformError):
            peaks_from_pcm(b"", 3, 10)
        with self.assertRaises(WaveformError):
            peaks_from_pcm(b"", 1, 0)


class DrawTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_draw_silence_is_flat_with_markers(self):
        plan = waveform_plan(self.scene, width=200, height=100)
        png = draw_waveform(plan, peaks_from_pcm(b"", 1, 200))
        width, height, rows = png_pixels(png)
        self.assertEqual((width, height), (200, 100))
        # Chapter marker at t=0 is the first column, marker colour.
        self.assertEqual(pixel(rows, 0, 50), plan.marker_color)
        # Away from markers the wave is only the centre line:
        # background above and below it.
        self.assertEqual(pixel(rows, 60, 30), plan.background)
        self.assertEqual(pixel(rows, 60, 80), plan.background)
        self.assertNotEqual(pixel(rows, 60, 50), plan.background)

    def test_draw_bars_and_envelope_differ(self):
        # One-sided signal: bars hug the top half, envelope is
        # symmetric.
        data = struct.pack("<200f", *([0.8] * 200))
        peaks = peaks_from_pcm(data, 1, 200)
        bars = waveform_plan(self.scene, width=200, height=100,
                             markers="none", labels=False, rms=False)
        env = waveform_plan(self.scene, width=200, height=100,
                            markers="none", labels=False, rms=False,
                            style="envelope")
        _, _, bar_rows = png_pixels(draw_waveform(bars, peaks))
        _, _, env_rows = png_pixels(draw_waveform(env, peaks))
        # Bars for a constant +0.8 signal are a thin line above
        # centre; the envelope fills symmetrically around it.
        self.assertEqual(pixel(bar_rows, 100, 90), bars.background)
        self.assertEqual(pixel(env_rows, 100, 80), env.color)
        self.assertEqual(pixel(bar_rows, 100, 80), bars.background)
        self.assertEqual(pixel(bar_rows, 100, 14), bars.color)

    def test_draw_normalize_stretches_quiet_signal(self):
        data = struct.pack("<400f", *([0.1, -0.1] * 200))
        peaks = peaks_from_pcm(data, 1, 200)
        plain = waveform_plan(self.scene, width=200, height=100,
                              markers="none", labels=False, rms=False)
        loud = waveform_plan(self.scene, width=200, height=100,
                             markers="none", labels=False, rms=False,
                             normalize=True)
        _, _, plain_rows = png_pixels(draw_waveform(plain, peaks))
        _, _, loud_rows = png_pixels(draw_waveform(loud, peaks))
        self.assertEqual(pixel(plain_rows, 100, 10), plain.background)
        self.assertEqual(pixel(loud_rows, 100, 10), loud.color)

    def test_draw_rejects_wrong_peaks(self):
        plan = waveform_plan(self.scene, width=200, height=100)
        with self.assertRaises(WaveformError):
            draw_waveform(plan, peaks_from_pcm(b"", 1, 100))
        with self.assertRaises(WaveformError):
            draw_waveform(plan, peaks_from_pcm(b"", 2, 200))


@unittest.skipUnless(FFMPEG, "ffmpeg required")
class ExportTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_silence_placeholder(self):
        out = self.dir / "wave.png"
        result = export_waveform(self.scene, out, width=400,
                                 height=120)
        self.assertTrue(out.is_file())
        self.assertEqual((result.width, result.height), (400, 120))
        self.assertTrue(result.silent)
        self.assertEqual(result.peak, 0.0)
        self.assertEqual(result.rms_level, 0.0)
        self.assertEqual(result.duration, 2.0)
        width, height, _ = png_pixels(out.read_bytes())
        self.assertEqual((width, height), (400, 120))
        data = result.to_dict()
        self.assertTrue(data["ok"])
        self.assertIsNone(data["audio"])
        self.assertEqual(data["color"], "#4ec9f2")
        self.assertTrue(data["marker_list"])

    def test_fitted_audio_peak_and_padding(self):
        # 1s tone at ~0.24 amplitude under a 2s scene: peak
        # matches, and the padded second half is flat.
        tone = write_wav(self.dir / "tone.wav", seconds=1.0,
                         amplitude=8000)
        out = self.dir / "wave.png"
        result = export_waveform(self.scene, out, width=400,
                                 height=120,
                                 audio=AudioTrack(tone))
        self.assertFalse(result.silent)
        self.assertAlmostEqual(result.peak, 8000 / 32768, delta=0.01)
        self.assertGreater(result.rms_level, 0)
        _, _, rows = png_pixels(out.read_bytes())
        plan_bg = (0x10, 0x13, 0x1a)
        # Column 350 is in the padded half: background off-centre.
        self.assertEqual(pixel(rows, 350, 20), plan_bg)
        self.assertNotEqual(pixel(rows, 50, 60), plan_bg)

    def test_loop_and_volume_and_fade(self):
        tone = write_wav(self.dir / "tone.wav", seconds=0.5,
                         amplitude=16000)
        plain = export_waveform(
            self.scene, self.dir / "a.png", width=200, height=80,
            audio=AudioTrack(tone, volume=0.5))
        self.assertAlmostEqual(plain.peak, 0.5 * 16000 / 32768,
                               delta=0.02)
        looped = export_waveform(
            self.scene, self.dir / "b.png", width=200, height=80,
            audio=AudioTrack(tone, loop=True, fade_out=2.0))
        # Looping fills the scene, but the full-length fade-out
        # still lands at the end: peak near the start only.
        self.assertAlmostEqual(looped.peak, 16000 / 32768, delta=0.02)
        _, _, rows = png_pixels((self.dir / "b.png").read_bytes())
        self.assertEqual(pixel(rows, 195, 15), (0x10, 0x13, 0x1a))

    def test_stereo_lanes(self):
        tone = write_wav(self.dir / "tone.wav", seconds=1.0,
                         channels=2)
        result = export_waveform(self.scene, self.dir / "s.png",
                                 width=200, height=120, channels=2,
                                 audio=AudioTrack(tone))
        self.assertEqual(result.channels, 2)
        self.assertFalse(result.silent)

    def test_extension_and_overwrite_refusals(self):
        with self.assertRaises(WaveformError):
            export_waveform(self.scene, self.dir / "wave.jpg")
        tone = write_wav(self.dir / "tone.wav")
        with self.assertRaises(WaveformError):
            export_waveform(self.scene, tone, audio=AudioTrack(tone))
        with self.assertRaises(WaveformError):
            export_waveform(self.scene, self.dir)  # no .png suffix
        folder = self.dir / "folder.png"
        folder.mkdir()
        with self.assertRaises(WaveformError):
            export_waveform(self.scene, folder)

    def test_failure_keeps_previous_file(self):
        out = self.dir / "wave.png"
        out.write_bytes(b"previous")
        broken = self.dir / "broken.wav"
        broken.write_bytes(b"not audio at all" * 10)
        with self.assertRaises(WaveformError):
            export_waveform(self.scene, out,
                            audio=AudioTrack(broken))
        self.assertEqual(out.read_bytes(), b"previous")
        leftovers = [p.name for p in self.dir.iterdir()
                     if ".tmp." in p.name]
        self.assertEqual(leftovers, [])

    def test_creates_parent_folders(self):
        out = self.dir / "deep" / "nested" / "wave.png"
        export_waveform(self.scene, out, width=200, height=80)
        self.assertTrue(out.is_file())


@unittest.skipUnless(FFMPEG, "ffmpeg required")
class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.scene = self.dir / "scene.html"
        self.scene.write_text(SCENE)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_cli_text_and_json(self):
        tone = write_wav(self.dir / "tone.wav")
        out = self.dir / "wave.png"
        code, stdout, _ = self.run_cli(
            ["waveform", str(self.scene), "-o", str(out),
             "--audio", str(tone), "--width", "400"])
        self.assertEqual(code, 0)
        self.assertIn("400x240 PNG waveform", stdout)
        self.assertIn("chapter", stdout)
        code, stdout, _ = self.run_cli(
            ["waveform", str(self.scene), "-o", str(out),
             "--json", "--markers", "none", "--no-labels",
             "--style", "envelope", "--normalize"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["silent"])
        self.assertEqual(data["marker_list"], [])
        self.assertEqual(data["style"], "envelope")

    def test_cli_errors_are_json_with_json_flag(self):
        code, stdout, _ = self.run_cli(
            ["waveform", str(self.scene), "-o",
             str(self.dir / "wave.jpg"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        # Audio modifiers without --audio are refused.
        code, _, stderr = self.run_cli(
            ["waveform", str(self.scene), "-o",
             str(self.dir / "wave.png"), "--audio-volume", "0.5"])
        self.assertEqual(code, 1)
        self.assertIn("without --audio", stderr)

    def test_cli_refuses_scene_overwrite(self):
        code, _, stderr = self.run_cli(
            ["waveform", str(self.scene), "-o", str(self.scene)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)
        self.assertEqual(self.scene.read_text(), SCENE)

    def test_cli_hello_example(self):
        out = self.dir / "hello.png"
        code, stdout, _ = self.run_cli(
            ["waveform", str(HELLO), "-o", str(out), "--json"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["duration"], 3.0)
        titles = [m["label"] for m in data["marker_list"]
                  if m["kind"] == "chapter"]
        self.assertEqual(titles, ["HELLO REELCREW",
                                  "HTML SCENE TO MP4"])


class MetaTests(unittest.TestCase):
    def test_version_and_exports(self):
        self.assertEqual(__version__, "0.31.0")
        self.assertEqual(STYLES, ("bars", "envelope"))
        self.assertEqual(MARKERS,
                         ("none", "captions", "chapters", "both"))


if __name__ == "__main__":
    unittest.main()
