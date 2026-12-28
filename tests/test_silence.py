import contextlib
import io
import json
import math
import shutil
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from reelcrew import (DEFAULT_MIN_DURATION, DEFAULT_THRESHOLD_DB,
                      SILENCE_REPORT_FORMATS, SILENCE_SAMPLE_RATES,
                      __version__)
from reelcrew.audio import AudioError, AudioTrack
from reelcrew.cli import main
from reelcrew.scene import parse_scene
from reelcrew.silence import (REPORT_FORMATS, SAMPLE_RATES, SilenceError,
                              build_silence_command, detect_pcm,
                              detect_silence, format_silence_report,
                              infer_report_format, silence_plan)

SCENE = ('<section class="scene" data-width="160" data-height="90" '
         'data-fps="10" data-duration="2" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="2" '
         'data-x="0" data-y="35" data-w="40" data-h="20" '
         'data-color="#f2c14e"></div></section>')

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"
FFMPEG = shutil.which("ffmpeg")
RATE = 16000


def write_wav(path, seconds=1.0, rate=8000, amplitude=8000, channels=1):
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


def pcm_sine(amplitude=0.5, seconds=1.0, rate=RATE, channels=2,
             freq=1000):
    frames = []
    for i in range(int(seconds * rate)):
        value = amplitude * math.sin(2 * math.pi * freq * i / rate)
        frames.append(struct.pack("<f", value) * channels)
    return b"".join(frames)


def pcm_silence(seconds=1.0, rate=RATE, channels=2):
    return b"\x00" * (4 * channels * int(seconds * rate))


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults(self):
        plan = silence_plan(self.scene)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.channels, 2)
        self.assertEqual(plan.sample_rate, 48000)
        self.assertEqual(plan.threshold_db, -50.0)
        self.assertEqual(plan.min_duration, 0.5)
        self.assertIsNone(plan.audio)
        self.assertEqual(plan.samples, 96000)
        self.assertEqual(plan.min_frames, 24000)

    def test_trim_window(self):
        plan = silence_plan(self.scene, start=0.5, duration=1.0)
        self.assertEqual((plan.start, plan.duration), (0.5, 1.0))
        self.assertEqual(silence_plan(self.scene, start=1.5).duration,
                         0.5)
        # A minimum longer than the window is allowed: it just
        # means no range can qualify.
        plan = silence_plan(self.scene, min_duration=10.0)
        self.assertEqual(plan.min_duration, 10.0)

    def test_validation(self):
        bad = [dict(channels=3), dict(channels=True),
               dict(sample_rate=12345), dict(sample_rate="48000"),
               dict(threshold_db=1), dict(threshold_db=-121),
               dict(threshold_db="quiet"), dict(min_duration=0),
               dict(min_duration=-1), dict(min_duration="half"),
               dict(min_duration=float("inf")), dict(start=-1),
               dict(start=2), dict(duration=0),
               dict(start=1.5, duration=1.0),
               dict(start=float("nan"))]
        for kwargs in bad:
            with self.assertRaises(SilenceError, msg=str(kwargs)):
                silence_plan(self.scene, **kwargs)
        with self.assertRaises(SilenceError):
            silence_plan("not a scene")

    def test_audio_validated_against_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav")
            plan = silence_plan(self.scene, duration=1.0,
                                audio=AudioTrack(tone, fade_out=1.0))
            self.assertIsNotNone(plan.audio)
            with self.assertRaises(AudioError):
                silence_plan(self.scene, duration=0.5,
                             audio=AudioTrack(tone, fade_out=1.0))

    def test_infer_report_format(self):
        self.assertEqual(infer_report_format("r.json"), "json")
        self.assertEqual(infer_report_format("r.TXT"), "txt")
        for name in ("r.wav", "r", "r.md"):
            with self.assertRaises(SilenceError):
                infer_report_format(name)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silence_command(self):
        cmd = build_silence_command(
            "ffmpeg", silence_plan(self.scene, sample_rate=RATE))
        self.assertIn("anullsrc=channel_layout=stereo"
                      f":sample_rate={RATE}", cmd)
        self.assertEqual(cmd[-5:], ["-t", "2", "-f", "f32le", "-"])

    def test_fitted_audio_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav")
            plan = silence_plan(
                self.scene, duration=1.0, channels=1,
                audio=AudioTrack(tone, volume=0.5, loop=True))
            cmd = build_silence_command("ffmpeg", plan)
            self.assertIn("-stream_loop", cmd)
            self.assertIn(str(tone), cmd)
            joined = " ".join(cmd)
            self.assertIn("volume=0.5", joined)
            self.assertIn("apad=whole_dur=1", joined)


class DetectPcmTests(unittest.TestCase):
    def test_ranges_total_and_percent(self):
        data = (pcm_silence(0.5) + pcm_sine(seconds=0.5)
                + pcm_silence(0.75) + pcm_sine(seconds=0.25))
        result = detect_pcm(data, 2, RATE)
        self.assertEqual(result.range_count, 2)
        first, second = result.ranges
        self.assertAlmostEqual(first.start, 0.0, delta=0.01)
        self.assertAlmostEqual(first.end, 0.5, delta=0.01)
        self.assertAlmostEqual(first.duration, 0.5, delta=0.01)
        self.assertAlmostEqual(second.start, 1.0, delta=0.01)
        self.assertAlmostEqual(second.end, 1.75, delta=0.01)
        self.assertAlmostEqual(second.duration, 0.75, delta=0.01)
        self.assertAlmostEqual(result.total_silence_seconds, 1.25,
                               delta=0.01)
        self.assertAlmostEqual(result.silence_percent, 62.5, delta=0.5)
        self.assertAlmostEqual(result.longest_silence_seconds, 0.75,
                               delta=0.01)
        self.assertFalse(result.silent)
        json.dumps(result.to_dict())

    def test_short_gaps_and_min_duration(self):
        data = (pcm_sine(seconds=0.5) + pcm_silence(0.2)
                + pcm_sine(seconds=0.5) + pcm_silence(0.8))
        # The 0.2s gap is under the 0.5s default minimum.
        result = detect_pcm(data, 2, RATE)
        self.assertEqual(result.range_count, 1)
        self.assertAlmostEqual(result.total_silence_seconds, 0.8,
                               delta=0.01)
        # A smaller minimum keeps both ranges.
        result = detect_pcm(data, 2, RATE, min_duration=0.1)
        self.assertEqual(result.range_count, 2)
        self.assertAlmostEqual(result.total_silence_seconds, 1.0,
                               delta=0.01)
        # A minimum longer than every run keeps none.
        result = detect_pcm(data, 2, RATE, min_duration=2.0)
        self.assertEqual(result.ranges, ())
        self.assertEqual(result.total_silence_seconds, 0.0)
        self.assertEqual(result.silence_percent, 0.0)
        self.assertEqual(result.longest_silence_seconds, 0.0)

    def test_silence_everywhere(self):
        result = detect_pcm(pcm_silence(2.0), 2, RATE)
        self.assertTrue(result.silent)
        self.assertEqual(result.range_count, 1)
        self.assertEqual(
            (result.ranges[0].start, result.ranges[0].end,
             result.ranges[0].duration), (0.0, 2.0, 2.0))
        self.assertEqual(result.silence_percent, 100.0)
        # Shorter than the minimum: silent, but no range.
        short = detect_pcm(pcm_silence(0.25), 2, RATE)
        self.assertTrue(short.silent)
        self.assertEqual(short.ranges, ())
        self.assertEqual(short.silence_percent, 0.0)

    def test_no_silence(self):
        result = detect_pcm(pcm_sine(seconds=2.0), 2, RATE)
        self.assertFalse(result.silent)
        self.assertEqual(result.ranges, ())
        self.assertEqual(result.total_silence_seconds, 0.0)
        self.assertEqual(result.silence_percent, 0.0)

    def test_threshold_is_configurable(self):
        data = pcm_sine(0.01, seconds=1.0)  # peak -40 dBFS
        self.assertEqual(detect_pcm(data, 2, RATE).ranges, ())
        quiet = detect_pcm(data, 2, RATE, threshold_db=-30)
        self.assertTrue(quiet.silent)
        self.assertEqual(quiet.range_count, 1)
        self.assertAlmostEqual(quiet.ranges[0].duration, 1.0,
                               delta=0.01)

    def test_one_loud_channel_breaks_silence(self):
        frames = []
        for i in range(RATE):
            value = 0.5 * math.sin(2 * math.pi * 1000 * i / RATE)
            frames.append(struct.pack("<ff", 0.0, value))
        result = detect_pcm(b"".join(frames), 2, RATE)
        self.assertEqual(result.ranges, ())

    def test_start_offsets_ranges_into_scene_seconds(self):
        data = pcm_sine(seconds=0.5) + pcm_silence(0.5)
        result = detect_pcm(data, 2, RATE, start=10.0)
        self.assertEqual(result.start, 10.0)
        self.assertAlmostEqual(result.ranges[0].start, 10.5,
                               delta=0.01)
        self.assertAlmostEqual(result.ranges[0].end, 11.0, delta=0.01)

    def test_partial_trailing_sample_ignored(self):
        result = detect_pcm(pcm_silence(1.0) + b"\x00\x00", 2, RATE)
        self.assertEqual(result.frames, RATE)

    def test_validation(self):
        with self.assertRaises(SilenceError):
            detect_pcm(b"", 2, RATE)
        with self.assertRaises(SilenceError):
            detect_pcm(pcm_silence(), 3, RATE)
        with self.assertRaises(SilenceError):
            detect_pcm(pcm_silence(), 2, 10)
        with self.assertRaises(SilenceError):
            detect_pcm(pcm_silence(), 2, RATE, threshold_db=5)
        with self.assertRaises(SilenceError):
            detect_pcm(pcm_silence(), 2, RATE, min_duration=0)
        with self.assertRaises(SilenceError):
            detect_pcm(pcm_silence(), 2, RATE, start=-1)

    def test_text_report(self):
        data = pcm_sine(seconds=0.5) + pcm_silence(0.5)
        text = format_silence_report(detect_pcm(data, 2, RATE))
        self.assertIn("silent ranges: 1", text)
        self.assertIn("1. 0.500s to 1.000s (0.500s)", text)
        empty = format_silence_report(
            detect_pcm(pcm_sine(seconds=1.0), 2, RATE))
        self.assertIn("silent ranges: 0", empty)


@unittest.skipUnless(FFMPEG, "ffmpeg required")
class DetectTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_audio_is_one_whole_window_range(self):
        result = detect_silence(self.scene, sample_rate=RATE)
        self.assertTrue(result.silent)
        self.assertIsNone(result.output)
        self.assertEqual(result.duration, 2.0)
        self.assertEqual(result.range_count, 1)
        self.assertEqual(
            (result.ranges[0].start, result.ranges[0].end), (0.0, 2.0))
        self.assertEqual(result.silence_percent, 100.0)
        self.assertIsNone(result.to_dict()["audio"])

    def test_fitted_audio_padding_is_a_range(self):
        tone = write_wav(self.dir / "tone.wav", seconds=1.0,
                         amplitude=16384)
        result = detect_silence(self.scene, sample_rate=RATE,
                                channels=1, audio=AudioTrack(tone))
        self.assertFalse(result.silent)
        self.assertEqual(result.range_count, 1)
        self.assertAlmostEqual(result.ranges[0].start, 1.0, delta=0.05)
        self.assertAlmostEqual(result.ranges[0].end, 2.0, delta=0.05)
        self.assertAlmostEqual(result.silence_percent, 50.0, delta=2.0)

    def test_looped_audio_has_no_silence(self):
        tone = write_wav(self.dir / "tone.wav", seconds=0.5,
                         amplitude=16384)
        result = detect_silence(
            self.scene, sample_rate=RATE, channels=1,
            audio=AudioTrack(tone, loop=True))
        self.assertEqual(result.ranges, ())
        self.assertEqual(result.silence_percent, 0.0)

    def test_trim_window_ranges_in_scene_seconds(self):
        result = detect_silence(self.scene, start=1.0, duration=1.0,
                                sample_rate=RATE)
        self.assertEqual(result.start, 1.0)
        self.assertEqual(result.duration, 1.0)
        self.assertEqual(
            (result.ranges[0].start, result.ranges[0].end), (1.0, 2.0))

    def test_json_and_txt_report_files(self):
        tone = write_wav(self.dir / "tone.wav")
        out = self.dir / "report.json"
        result = detect_silence(self.scene, out, sample_rate=RATE,
                                audio=AudioTrack(tone))
        self.assertEqual(result.report_format, "json")
        self.assertEqual(result.size_bytes, out.stat().st_size)
        data = json.loads(out.read_text())
        self.assertTrue(data["ok"])
        self.assertEqual(data["output"], str(out))
        self.assertEqual(data["range_count"], len(data["ranges"]))
        self.assertEqual(set(data["ranges"][0]),
                         {"start", "end", "duration"})
        txt = self.dir / "report.txt"
        detect_silence(self.scene, txt, sample_rate=RATE,
                       audio=AudioTrack(tone))
        self.assertIn("silent ranges:", txt.read_text())

    def test_extension_and_overwrite_refusals(self):
        with self.assertRaises(SilenceError):
            detect_silence(self.scene, self.dir / "report.wav")
        tone = write_wav(self.dir / "tone.wav")
        source = self.dir / "source.json"
        source.write_bytes(tone.read_bytes())
        with self.assertRaises(SilenceError):
            detect_silence(self.scene, source,
                           audio=AudioTrack(source))
        folder = self.dir / "folder.json"
        folder.mkdir()
        with self.assertRaises(SilenceError):
            detect_silence(self.scene, folder)

    def test_failure_keeps_previous_report(self):
        out = self.dir / "report.json"
        out.write_text("previous")
        broken = self.dir / "broken.wav"
        broken.write_bytes(b"not audio at all" * 10)
        with self.assertRaises(SilenceError):
            detect_silence(self.scene, out, audio=AudioTrack(broken))
        self.assertEqual(out.read_text(), "previous")
        leftovers = [p.name for p in self.dir.iterdir()
                     if ".tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_creates_parent_folders(self):
        out = self.dir / "deep" / "nested" / "report.txt"
        detect_silence(self.scene, out, sample_rate=RATE)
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
        code, stdout, _ = self.run_cli(
            ["silence", str(self.scene), "--audio", str(tone),
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        self.assertIn("silent ranges: 1", stdout)
        self.assertIn("1.000s to 2.000s", stdout)
        report = self.dir / "report.json"
        code, stdout, _ = self.run_cli(
            ["silence", str(self.scene), "-o", str(report),
             "--json", "--sample-rate", str(RATE),
             "--threshold", "-45", "--min-duration", "0.25"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["silent"])
        self.assertEqual(data["threshold_dbfs"], -45.0)
        self.assertEqual(data["min_duration"], 0.25)
        self.assertEqual(data["ranges"],
                         [{"start": 0.0, "end": 2.0, "duration": 2.0}])
        self.assertTrue(report.is_file())

    def test_cli_aliases(self):
        code, stdout, _ = self.run_cli(
            ["silence", str(self.scene), "--json",
             "--sample-rate", str(RATE),
             "--silence-threshold", "-40",
             "--minimum-duration", "3"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["ranges"], [])
        self.assertTrue(data["silent"])

    def test_cli_errors_are_json_with_json_flag(self):
        code, stdout, _ = self.run_cli(
            ["silence", str(self.scene), "-o",
             str(self.dir / "report.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, _, stderr = self.run_cli(
            ["silence", str(self.scene), "--audio-volume", "0.5"])
        self.assertEqual(code, 1)
        self.assertIn("without --audio", stderr)
        code, _, stderr = self.run_cli(
            ["silence", str(self.scene), "--min-duration", "0"])
        self.assertEqual(code, 1)
        self.assertIn("min-duration", stderr)

    def test_cli_refuses_scene_overwrite(self):
        code, _, stderr = self.run_cli(
            ["silence", str(self.scene), "-o", str(self.scene)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)
        self.assertEqual(self.scene.read_text(), SCENE)

    def test_cli_hello_example(self):
        code, stdout, _ = self.run_cli(
            ["silence", str(HELLO), "--json",
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["duration"], 3.0)
        self.assertTrue(data["silent"])
        self.assertEqual(data["silence_percent"], 100.0)


class MetaTests(unittest.TestCase):
    def test_version_and_exports(self):
        self.assertEqual(__version__, "0.26.0")
        self.assertEqual(REPORT_FORMATS, ("json", "txt"))
        self.assertEqual(SILENCE_REPORT_FORMATS, REPORT_FORMATS)
        self.assertEqual(SILENCE_SAMPLE_RATES, SAMPLE_RATES)
        self.assertIn(48000, SAMPLE_RATES)
        self.assertEqual(DEFAULT_THRESHOLD_DB, -50.0)
        self.assertEqual(DEFAULT_MIN_DURATION, 0.5)


if __name__ == "__main__":
    unittest.main()
