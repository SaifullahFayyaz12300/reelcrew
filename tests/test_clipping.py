import contextlib
import csv
import io
import json
import math
import shutil
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from reelcrew import (CLIPPING_DEFAULT_WINDOW, CLIPPING_MAX_WINDOWS,
                      CLIPPING_REPORT_FORMATS, CLIPPING_SAMPLE_RATES,
                      DEFAULT_CLIP_THRESHOLD, DEFAULT_NEAR_THRESHOLD,
                      __version__)
from reelcrew.audio import AudioError, AudioTrack
from reelcrew.cli import main
from reelcrew.clipping import (DEFAULT_WINDOW, MAX_WINDOWS,
                               REPORT_FORMATS, SAMPLE_RATES,
                               ClippingError, build_clipping_command,
                               clipping_pcm, clipping_plan,
                               clipping_verdict, format_clipping_csv,
                               format_clipping_report,
                               infer_clipping_format, measure_clipping)
from reelcrew.scene import parse_scene

SCENE = ('<section class="scene" data-width="160" data-height="90" '
         'data-fps="10" data-duration="2" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="2" '
         'data-x="0" data-y="35" data-w="40" data-h="20" '
         'data-color="#f2c14e"></div></section>')

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"
FFMPEG = shutil.which("ffmpeg")
RATE = 16000


def write_wav(path, samples, rate=8000):
    """A small real mono WAV from int16 sample values."""
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"".join(struct.pack("<h", s)
                                 for s in samples))
    return path


def pcm_stereo(left, right):
    return b"".join(struct.pack("<ff", l, r)
                    for l, r in zip(left, right))


def pcm_mono(values):
    return b"".join(struct.pack("<f", v) for v in values)


def known_pair():
    """1000 stereo frames at 1000 Hz with hand-counted clipping.

    Left:  frames 100-109 at +1.0 (one 10-sample run), frame
    200 at -0.9995 (isolated clip), frames 300-302 at 0.995
    and frame 400 at 0.99 (near), frame 500 at 0.989 (clean).
    Right: frames 105-114 at -1.0 (one 10-sample run overlapping
    the left run), frame 300 at 0.999 (isolated clip), frames
    600-601 at -0.995 (near).  Everything else 0.5 / -0.25.
    """
    left = [0.5] * 1000
    right = [-0.25] * 1000
    for i in range(100, 110):
        left[i] = 1.0
    left[200] = -0.9995
    for i in range(300, 303):
        left[i] = 0.995
    left[400] = 0.99
    left[500] = 0.989
    for i in range(105, 115):
        right[i] = -1.0
    right[300] = 0.999
    right[600] = right[601] = -0.995
    return pcm_stereo(left, right)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults(self):
        plan = clipping_plan(self.scene)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.channels, 2)
        self.assertEqual(plan.sample_rate, 48000)
        self.assertEqual(plan.window, 0.5)
        self.assertEqual(plan.clip_threshold, 0.999)
        self.assertEqual(plan.near_threshold, 0.99)
        self.assertIsNone(plan.audio)
        self.assertEqual(plan.samples, 96000)
        self.assertEqual(plan.window_frames, 24000)
        self.assertEqual(plan.window_count, 4)

    def test_trim_window_and_thresholds(self):
        plan = clipping_plan(self.scene, start=0.5, duration=1.0,
                             window=0.25, clip_threshold=0.98,
                             near_threshold=0.9)
        self.assertEqual((plan.start, plan.duration), (0.5, 1.0))
        self.assertEqual(plan.window_count, 4)
        self.assertEqual(plan.clip_threshold, 0.98)
        self.assertEqual(clipping_plan(self.scene, start=1.5).duration,
                         0.5)

    def test_validation(self):
        bad = [dict(channels=3), dict(channels=True),
               dict(sample_rate=12345), dict(sample_rate="48000"),
               dict(window=0), dict(window=-0.1),
               dict(window="half"), dict(window=float("inf")),
               dict(window=1e-9), dict(start=-1), dict(start=2),
               dict(duration=0), dict(start=1.5, duration=1.0),
               dict(start=float("nan")),
               dict(clip_threshold=0.99, near_threshold=0.99),
               dict(clip_threshold=0.98, near_threshold=0.99),
               dict(clip_threshold=1.01),
               dict(clip_threshold=float("inf")),
               dict(near_threshold=0), dict(near_threshold=-0.5),
               dict(near_threshold="high")]
        for kwargs in bad:
            with self.assertRaises(ClippingError, msg=str(kwargs)):
                clipping_plan(self.scene, **kwargs)
        with self.assertRaises(ClippingError):
            clipping_plan("not a scene")

    def test_audio_validated_against_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav", [0] * 8000)
            plan = clipping_plan(self.scene, duration=1.0,
                                 audio=AudioTrack(tone, fade_out=1.0))
            self.assertIsNotNone(plan.audio)
            with self.assertRaises(AudioError):
                clipping_plan(self.scene, duration=0.5,
                              audio=AudioTrack(tone, fade_out=1.0))

    def test_infer_clipping_format(self):
        self.assertEqual(infer_clipping_format("r.json"), "json")
        self.assertEqual(infer_clipping_format("r.CSV"), "csv")
        self.assertEqual(infer_clipping_format("r.txt"), "txt")
        for name in ("r.wav", "r", "r.md"):
            with self.assertRaises(ClippingError):
                infer_clipping_format(name)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silence_command(self):
        cmd = build_clipping_command(
            "ffmpeg", clipping_plan(self.scene, sample_rate=RATE))
        self.assertIn("anullsrc=channel_layout=stereo"
                      f":sample_rate={RATE}", cmd)
        self.assertEqual(cmd[-5:], ["-t", "2", "-f", "f32le", "-"])

    def test_fitted_audio_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav", [0] * 8000)
            plan = clipping_plan(
                self.scene, duration=1.0, channels=1,
                audio=AudioTrack(tone, volume=0.5, loop=True))
            cmd = build_clipping_command("ffmpeg", plan)
            self.assertIn("-stream_loop", cmd)
            self.assertIn(str(tone), cmd)
            joined = " ".join(cmd)
            self.assertIn("volume=0.5", joined)
            self.assertIn("apad=whole_dur=1", joined)


class ClippingPcmTests(unittest.TestCase):
    def test_known_counts_per_channel_and_pooled(self):
        result = clipping_pcm(known_pair(), 2, 1000, window=0.25)
        left, right = result.channel_results
        self.assertEqual((left.samples, left.clipped,
                          left.near_clipped, left.at_or_near),
                         (1000, 11, 4, 15))
        self.assertEqual((right.clipped, right.near_clipped,
                          right.at_or_near), (11, 2, 13))
        self.assertAlmostEqual(left.clipped_percent, 1.1)
        self.assertAlmostEqual(left.near_clipped_percent, 0.4)
        self.assertEqual((left.clipped_positive,
                          left.clipped_negative), (10, 1))
        self.assertEqual((right.clipped_positive,
                          right.clipped_negative), (1, 10))
        overall = result.overall
        self.assertIsNone(overall.channel)
        self.assertEqual((overall.samples, overall.clipped,
                          overall.near_clipped, overall.at_or_near),
                         (2000, 22, 6, 28))
        self.assertAlmostEqual(overall.clipped_percent, 1.1)
        self.assertAlmostEqual(overall.near_clipped_percent, 0.3)
        self.assertAlmostEqual(overall.at_or_near_percent, 1.4)
        self.assertEqual(result.verdict, "clipped")
        self.assertEqual(result.worst_channel, 1)
        json.dumps(result.to_dict())

    def test_runs_longest_and_first_last_times(self):
        result = clipping_pcm(known_pair(), 2, 1000, start=10.0)
        left, right = result.channel_results
        self.assertEqual((left.runs, left.longest_run), (2, 10))
        self.assertAlmostEqual(left.longest_run_ms, 10.0)
        self.assertAlmostEqual(left.longest_run_start, 10.100)
        self.assertAlmostEqual(left.first_clipped_time, 10.100)
        self.assertAlmostEqual(left.last_clipped_time, 10.200)
        self.assertAlmostEqual(left.first_near_time, 10.300)
        self.assertAlmostEqual(left.last_near_time, 10.400)
        self.assertEqual((right.runs, right.longest_run), (2, 10))
        self.assertAlmostEqual(right.longest_run_start, 10.105)
        self.assertAlmostEqual(right.last_clipped_time, 10.300)
        # Pooled runs are frame runs: 100-114 (the overlapping
        # channel runs merge), 200, and 300.
        overall = result.overall
        self.assertEqual((overall.runs, overall.longest_run), (3, 15))
        self.assertAlmostEqual(overall.longest_run_ms, 15.0)
        self.assertAlmostEqual(overall.longest_run_start, 10.100)
        self.assertAlmostEqual(overall.first_clipped_time, 10.100)
        self.assertAlmostEqual(overall.last_clipped_time, 10.300)
        self.assertAlmostEqual(overall.first_near_time, 10.300)
        self.assertAlmostEqual(overall.last_near_time, 10.601)

    def test_peak_headroom_and_extremes(self):
        result = clipping_pcm(known_pair(), 2, 1000)
        left, right = result.channel_results
        self.assertAlmostEqual(left.peak, 1.0, delta=1e-6)
        self.assertAlmostEqual(left.peak_dbfs, 0.0, delta=1e-6)
        self.assertAlmostEqual(left.headroom_db, 0.0, delta=1e-6)
        self.assertAlmostEqual(left.min_sample, -0.9995, delta=1e-6)
        self.assertAlmostEqual(left.max_sample, 1.0, delta=1e-6)
        self.assertAlmostEqual(right.min_sample, -1.0, delta=1e-6)
        self.assertEqual(result.overall.over_full_scale, 0)

    def test_over_full_scale_samples(self):
        values = [0.5] * 100
        values[10] = 1.2
        values[11] = -1.1
        result = clipping_pcm(pcm_mono(values), 1, 1000)
        overall = result.overall
        self.assertEqual(overall.clipped, 2)
        self.assertEqual(overall.over_full_scale, 2)
        self.assertAlmostEqual(overall.peak, 1.2, delta=1e-6)
        self.assertAlmostEqual(overall.headroom_db,
                               -20 * math.log10(1.2), delta=1e-4)
        self.assertLess(overall.headroom_db, 0)
        self.assertEqual(overall.runs, 1)
        self.assertEqual(overall.longest_run, 2)

    def test_threshold_boundaries(self):
        # 0.999 clips, 0.99 is near, just under each drops a band.
        values = [0.999, -0.999, 0.998, 0.99, -0.99, 0.989]
        result = clipping_pcm(pcm_mono(values), 1, 1000)
        self.assertEqual(result.overall.clipped, 2)
        self.assertEqual(result.overall.near_clipped, 3)

    def test_custom_thresholds(self):
        values = [0.95, 0.92, 0.85, 0.5]
        result = clipping_pcm(pcm_mono(values), 1, 1000,
                              clip_threshold=0.94,
                              near_threshold=0.9)
        self.assertEqual(result.overall.clipped, 1)
        self.assertEqual(result.overall.near_clipped, 1)
        self.assertEqual(result.clip_threshold, 0.94)
        data = result.to_dict()
        self.assertAlmostEqual(data["clip_threshold_dbfs"],
                               20 * math.log10(0.94))

    def test_clean_near_and_silence_verdicts(self):
        clean = clipping_pcm(pcm_mono([0.5, -0.98] * 500), 1, 1000)
        self.assertEqual(clean.verdict, "clean")
        self.assertEqual(clean.overall.clipped, 0)
        self.assertIsNone(clean.overall.first_clipped_time)
        self.assertEqual(clean.overall.runs, 0)
        self.assertEqual(clean.overall.longest_run, 0)
        self.assertIsNone(clean.overall.longest_run_start)
        near = clipping_pcm(pcm_mono([0.995] + [0.5] * 999), 1, 1000)
        self.assertIn("near clipping", near.verdict)
        self.assertEqual(near.overall.near_clipped, 1)
        silent = clipping_pcm(b"\x00" * 8000, 2, 1000)
        self.assertTrue(silent.silent)
        self.assertEqual(silent.verdict, "silence")
        self.assertIsNone(silent.overall.peak_dbfs)
        self.assertIsNone(silent.overall.headroom_db)
        self.assertEqual(clipping_verdict(0, 0, 0.0), "silence")
        self.assertEqual(clipping_verdict(0, 0, 0.5), "clean")
        self.assertIn("near", clipping_verdict(0, 1, 0.995))
        self.assertEqual(clipping_verdict(1, 5, 1.0), "clipped")

    def test_windows_find_the_passage(self):
        result = clipping_pcm(known_pair(), 2, 1000, window=0.25)
        self.assertEqual(result.window_count, 4)
        first, second, third, fourth = result.windows
        self.assertEqual((first.channel_clipped,
                          first.channel_near_clipped),
                         ((11, 10), (0, 0)))
        self.assertEqual((first.clipped, first.frames_with_clipping),
                         (21, 16))
        self.assertEqual((second.channel_clipped,
                          second.channel_near_clipped),
                         ((0, 1), (4, 0)))
        self.assertEqual(third.channel_near_clipped, (0, 2))
        self.assertEqual(fourth.verdict, "clean")
        self.assertEqual(result.clipped_windows, 2)
        self.assertEqual(result.near_windows, 1)
        self.assertEqual(result.worst_window, 0)
        self.assertEqual([w.start for w in result.windows],
                         [0.0, 0.25, 0.5, 0.75])

    def test_run_spanning_a_window_boundary_is_one_run(self):
        values = [0.5] * 2000
        for i in range(990, 1010):
            values[i] = 1.0
        result = clipping_pcm(pcm_mono(values), 1, 1000, window=0.5)
        self.assertEqual(result.overall.runs, 1)
        self.assertEqual(result.overall.longest_run, 20)
        self.assertAlmostEqual(result.overall.longest_run_ms, 20.0)
        self.assertEqual([w.clipped for w in result.windows],
                         [0, 10, 10, 0])

    def test_mono_and_short_last_window(self):
        result = clipping_pcm(pcm_mono([1.0] * 1250), 1, 1000,
                              window=0.5)
        self.assertEqual(result.channels, 1)
        self.assertEqual(result.window_count, 3)
        self.assertAlmostEqual(result.windows[-1].duration, 0.25)
        self.assertEqual(result.overall.clipped, 1250)
        self.assertAlmostEqual(result.overall.clipped_percent, 100.0)
        self.assertEqual(result.overall.runs, 1)
        self.assertEqual(result.worst_channel, 1)

    def test_start_offset_and_partial_sample(self):
        result = clipping_pcm(known_pair() + b"\x00\x00", 2, 1000,
                              start=10.0)
        self.assertEqual(result.start, 10.0)
        self.assertEqual(result.frames, 1000)
        self.assertEqual(result.windows[0].start, 10.0)

    def test_validation(self):
        with self.assertRaises(ClippingError):
            clipping_pcm(b"", 2, 1000)
        with self.assertRaises(ClippingError):
            clipping_pcm(b"\x00\x00", 2, 1000)
        with self.assertRaises(ClippingError):
            clipping_pcm(b"\x00" * 8000, 3, 1000)
        with self.assertRaises(ClippingError):
            clipping_pcm(b"\x00" * 8000, 2, 10)
        with self.assertRaises(ClippingError):
            clipping_pcm(b"\x00" * 8000, 2, 1000, window=0)
        with self.assertRaises(ClippingError):
            clipping_pcm(b"\x00" * 8000, 2, 1000, start=-1)
        with self.assertRaises(ClippingError):
            clipping_pcm(b"\x00" * 8000, 2, 1000, window=1e-9)
        with self.assertRaises(ClippingError):
            clipping_pcm(b"\x00" * 8000, 2, 1000,
                         clip_threshold=0.9, near_threshold=0.95)

    def test_text_report_and_csv(self):
        result = clipping_pcm(known_pair(), 2, 1000, window=0.25)
        text = format_clipping_report(result)
        self.assertIn("pooled: peak 0.00 dBFS", text)
        self.assertIn("clipped 22 (1.1000%)", text)
        self.assertIn("channel 1:", text)
        self.assertIn("verdict: clipped", text)
        rows = list(csv.reader(io.StringIO(
            format_clipping_csv(result))))
        self.assertEqual(rows[0][:5], ["index", "start", "end",
                                       "duration", "frames"])
        self.assertIn("clipped_ch1", rows[0])
        self.assertIn("frames_with_clipping", rows[0])
        self.assertEqual(len(rows), 1 + result.window_count)
        self.assertEqual(rows[1][rows[0].index("clipped")], "21")
        silent = clipping_pcm(b"\x00" * 4000, 1, 1000)
        rows = list(csv.reader(io.StringIO(
            format_clipping_csv(silent))))
        self.assertEqual(rows[1][rows[0].index("peak_dbfs")], "")
        self.assertIn("digital silence",
                      format_clipping_report(silent))


@unittest.skipUnless(FFMPEG, "ffmpeg required")
class MeasureTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def clipped_wav(self, name="clip.wav"):
        # 0.1 s pinned at +full scale, then 0.9 s at half scale.
        return write_wav(self.dir / name,
                         [32767] * 800 + [16384] * 7200)

    def test_no_audio_is_honest_silence(self):
        result = measure_clipping(self.scene, sample_rate=RATE)
        self.assertTrue(result.silent)
        self.assertIsNone(result.output)
        self.assertEqual(result.duration, 2.0)
        self.assertEqual(result.overall.clipped, 0)
        self.assertEqual(result.verdict, "silence")
        self.assertIsNone(result.to_dict()["audio"])
        self.assertEqual(result.window_count, 4)

    def test_fitted_audio_with_known_clipping(self):
        tone = self.clipped_wav()
        result = measure_clipping(self.scene, sample_rate=RATE,
                                  channels=1, audio=AudioTrack(tone))
        self.assertEqual(result.verdict, "clipped")
        self.assertGreater(result.overall.clipped, 0)
        # Resampling the flat top's edge can overshoot past 1.0.
        self.assertGreaterEqual(result.overall.peak, 0.999)
        self.assertAlmostEqual(
            result.overall.first_clipped_time, 0.0, delta=0.01)
        # The 0.1 s flat top is one long run, not many.
        self.assertGreater(result.overall.longest_run_ms, 50.0)
        # The padded second half of the scene never clips.
        self.assertEqual(result.windows[-1].clipped, 0)

    def test_volume_boost_can_create_clipping(self):
        tone = write_wav(self.dir / "half.wav", [16384] * 8000)
        clean = measure_clipping(self.scene, sample_rate=RATE,
                                 channels=1, audio=AudioTrack(tone))
        self.assertEqual(clean.verdict, "clean")
        boosted = measure_clipping(
            self.scene, sample_rate=RATE, channels=1,
            audio=AudioTrack(tone, volume=2.0))
        self.assertEqual(boosted.verdict, "clipped")
        self.assertGreater(boosted.overall.clipped, 0)

    def test_missing_audio_file_is_an_error(self):
        with self.assertRaises(AudioError):
            measure_clipping(
                self.scene, sample_rate=RATE,
                audio=AudioTrack(self.dir / "missing.wav"))

    def test_looped_audio_clips_in_every_loop(self):
        tone = self.clipped_wav()
        result = measure_clipping(
            self.scene, sample_rate=RATE, channels=1,
            audio=AudioTrack(tone, loop=True))
        # Second loop starts at 1.0s: its flat top clips again.
        self.assertGreater(result.windows[2].clipped, 0)

    def test_trim_window(self):
        result = measure_clipping(self.scene, start=1.0, duration=1.0,
                                  sample_rate=RATE)
        self.assertEqual(result.start, 1.0)
        self.assertEqual(result.duration, 1.0)
        self.assertEqual(result.frames, RATE)
        self.assertEqual(result.windows[0].start, 1.0)

    def test_json_csv_and_txt_report_files(self):
        tone = self.clipped_wav()
        out = self.dir / "clipping.json"
        result = measure_clipping(self.scene, out, sample_rate=RATE,
                                  channels=1, audio=AudioTrack(tone))
        self.assertEqual(result.report_format, "json")
        self.assertEqual(result.size_bytes, out.stat().st_size)
        data = json.loads(out.read_text())
        self.assertTrue(data["ok"])
        self.assertEqual(data["output"], str(out))
        self.assertIn("clipped", data["overall"])
        self.assertIn("longest_run_ms", data["channel_results"][0])
        self.assertEqual(data["verdict"], "clipped")
        self.assertEqual(len(data["windows"]), data["window_count"])
        csv_out = self.dir / "clipping.csv"
        result = measure_clipping(self.scene, csv_out,
                                  sample_rate=RATE, channels=1,
                                  audio=AudioTrack(tone))
        self.assertEqual(result.report_format, "csv")
        rows = list(csv.reader(io.StringIO(csv_out.read_text())))
        self.assertEqual(len(rows), 1 + result.window_count)
        txt = self.dir / "clipping.txt"
        measure_clipping(self.scene, txt, sample_rate=RATE,
                         channels=1, audio=AudioTrack(tone))
        self.assertIn("verdict: clipped", txt.read_text())

    def test_extension_and_overwrite_refusals(self):
        with self.assertRaises(ClippingError):
            measure_clipping(self.scene, self.dir / "clipping.wav")
        tone = self.clipped_wav()
        source = self.dir / "source.json"
        source.write_bytes(tone.read_bytes())
        with self.assertRaises(ClippingError):
            measure_clipping(self.scene, source,
                             audio=AudioTrack(source))
        folder = self.dir / "folder.csv"
        folder.mkdir()
        with self.assertRaises(ClippingError):
            measure_clipping(self.scene, folder)

    def test_failure_keeps_previous_report(self):
        out = self.dir / "clipping.json"
        out.write_text("previous")
        broken = self.dir / "broken.wav"
        broken.write_bytes(b"not audio at all" * 10)
        with self.assertRaises(ClippingError):
            measure_clipping(self.scene, out,
                             audio=AudioTrack(broken))
        self.assertEqual(out.read_text(), "previous")
        leftovers = [p.name for p in self.dir.iterdir()
                     if ".tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_creates_parent_folders(self):
        out = self.dir / "deep" / "nested" / "clipping.csv"
        measure_clipping(self.scene, out, sample_rate=RATE)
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
        tone = write_wav(self.dir / "clip.wav",
                         [32767] * 800 + [16384] * 15200)
        code, stdout, _ = self.run_cli(
            ["clipping", str(self.scene), "--audio", str(tone),
             "--channels", "1", "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        self.assertIn("pooled: peak", stdout)
        self.assertIn("verdict: clipped", stdout)
        report = self.dir / "clipping.csv"
        code, stdout, _ = self.run_cli(
            ["clipping", str(self.scene), "-o", str(report),
             "--json", "--sample-rate", str(RATE),
             "--window", "1"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["silent"])
        self.assertEqual(data["verdict"], "silence")
        self.assertEqual(data["window_count"], 2)
        self.assertTrue(report.is_file())

    def test_cli_threshold_flags(self):
        tone = write_wav(self.dir / "loud.wav", [30000] * 16000)
        code, stdout, _ = self.run_cli(
            ["clipping", str(self.scene), "--audio", str(tone),
             "--channels", "1", "--sample-rate", str(RATE),
             "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout)["verdict"], "clean")
        code, stdout, _ = self.run_cli(
            ["clipping", str(self.scene), "--audio", str(tone),
             "--channels", "1", "--sample-rate", str(RATE),
             "--clip-threshold", "0.9", "--near-threshold", "0.85",
             "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout)["verdict"], "clipped")

    def test_cli_errors_are_json_with_json_flag(self):
        code, stdout, _ = self.run_cli(
            ["clipping", str(self.scene), "-o",
             str(self.dir / "clipping.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, stdout, _ = self.run_cli(
            ["clipping", str(self.scene), "--audio",
             str(self.dir / "missing.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, _, stderr = self.run_cli(
            ["clipping", str(self.scene), "--audio-volume", "0.5"])
        self.assertEqual(code, 1)
        self.assertIn("without --audio", stderr)
        code, _, stderr = self.run_cli(
            ["clipping", str(self.scene), "--window", "0"])
        self.assertEqual(code, 1)
        self.assertIn("window", stderr)
        code, _, stderr = self.run_cli(
            ["clipping", str(self.scene), "--channels", "3"])
        self.assertEqual(code, 1)
        self.assertIn("channels", stderr)
        code, _, stderr = self.run_cli(
            ["clipping", str(self.scene),
             "--clip-threshold", "0.9", "--near-threshold", "0.95"])
        self.assertEqual(code, 1)
        self.assertIn("threshold", stderr)

    def test_cli_refuses_scene_overwrite(self):
        code, _, stderr = self.run_cli(
            ["clipping", str(self.scene), "-o", str(self.scene)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)
        self.assertEqual(self.scene.read_text(), SCENE)

    def test_cli_hello_example(self):
        code, stdout, _ = self.run_cli(
            ["clipping", str(HELLO), "--json",
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["duration"], 3.0)
        self.assertTrue(data["silent"])
        self.assertEqual(data["window_count"], 6)


class MetaTests(unittest.TestCase):
    def test_version_and_exports(self):
        self.assertEqual(__version__, "0.31.0")
        self.assertEqual(REPORT_FORMATS, ("json", "csv", "txt"))
        self.assertEqual(CLIPPING_REPORT_FORMATS, REPORT_FORMATS)
        self.assertEqual(CLIPPING_SAMPLE_RATES, SAMPLE_RATES)
        self.assertIn(48000, SAMPLE_RATES)
        self.assertEqual(DEFAULT_WINDOW, 0.5)
        self.assertEqual(CLIPPING_DEFAULT_WINDOW, DEFAULT_WINDOW)
        self.assertEqual(CLIPPING_MAX_WINDOWS, MAX_WINDOWS)
        self.assertEqual(DEFAULT_CLIP_THRESHOLD, 0.999)
        self.assertEqual(DEFAULT_NEAR_THRESHOLD, 0.99)


if __name__ == "__main__":
    unittest.main()
