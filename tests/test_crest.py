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

from reelcrew import (CREST_DEFAULT_WINDOW, CREST_MAX_PERCENTILES,
                      CREST_REPORT_FORMATS, CREST_SAMPLE_RATES,
                      DEFAULT_PERCENTILES, __version__)
from reelcrew.audio import AudioError, AudioTrack
from reelcrew.cli import main
from reelcrew.crest import (DEFAULT_WINDOW, MAX_PERCENTILES,
                            REPORT_FORMATS, SAMPLE_RATES, CrestError,
                            build_crest_command, crest_pcm,
                            crest_plan, format_crest_csv,
                            format_crest_report, infer_crest_format,
                            measure_crest, parse_percentiles)
from reelcrew.scene import parse_scene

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
             freq=997):
    frames = []
    for i in range(int(seconds * rate)):
        value = amplitude * math.sin(2 * math.pi * freq * i / rate)
        frames.append(struct.pack("<f", value) * channels)
    return b"".join(frames)


def pcm_constant(value=0.5, seconds=1.0, rate=RATE, channels=2):
    return struct.pack("<f", value) * (channels * int(seconds * rate))


def pcm_silence(seconds=1.0, rate=RATE, channels=2):
    return b"\x00" * (4 * channels * int(seconds * rate))


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults(self):
        plan = crest_plan(self.scene)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.channels, 2)
        self.assertEqual(plan.sample_rate, 48000)
        self.assertEqual(plan.percentiles, DEFAULT_PERCENTILES)
        self.assertEqual(plan.window, 0.1)
        self.assertIsNone(plan.audio)
        self.assertEqual(plan.samples, 96000)
        self.assertEqual(plan.window_frames, 4800)

    def test_trim_and_percentile_sorting(self):
        plan = crest_plan(self.scene, start=0.5, duration=1.0,
                          percentiles=[95, 50, 95, 99.9], window=0.25)
        self.assertEqual((plan.start, plan.duration), (0.5, 1.0))
        self.assertEqual(plan.percentiles, (50.0, 95.0, 99.9))
        self.assertEqual(plan.window, 0.25)
        self.assertEqual(crest_plan(self.scene, start=1.5).duration,
                         0.5)

    def test_validation(self):
        bad = [dict(channels=3), dict(channels=True),
               dict(sample_rate=12345), dict(sample_rate="48000"),
               dict(window=0), dict(window=-0.1),
               dict(window="tenth"), dict(window=float("inf")),
               dict(start=-1), dict(start=2), dict(duration=0),
               dict(start=1.5, duration=1.0),
               dict(start=float("nan")),
               dict(percentiles=[]), dict(percentiles=[0]),
               dict(percentiles=[100.1]), dict(percentiles=[-5]),
               dict(percentiles=["50"]), dict(percentiles=[True]),
               dict(percentiles=[float("nan")]),
               dict(percentiles="50,95"), dict(percentiles=None),
               dict(percentiles=list(range(1, 40)))]
        for kwargs in bad:
            with self.assertRaises(CrestError, msg=str(kwargs)):
                crest_plan(self.scene, **kwargs)
        with self.assertRaises(CrestError):
            crest_plan("not a scene")

    def test_parse_percentiles(self):
        self.assertEqual(parse_percentiles("50,95,99.9"),
                         (50.0, 95.0, 99.9))
        self.assertEqual(parse_percentiles(" 95 , 50 "), (50.0, 95.0))
        self.assertEqual(parse_percentiles("100"), (100.0,))
        for text in ("", "  ", "abc", "50,,95", "0", "101", None):
            with self.assertRaises(CrestError, msg=repr(text)):
                parse_percentiles(text)

    def test_audio_validated_against_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav")
            plan = crest_plan(self.scene, duration=1.0,
                              audio=AudioTrack(tone, fade_out=1.0))
            self.assertIsNotNone(plan.audio)
            with self.assertRaises(AudioError):
                crest_plan(self.scene, duration=0.5,
                           audio=AudioTrack(tone, fade_out=1.0))

    def test_infer_crest_format(self):
        self.assertEqual(infer_crest_format("r.json"), "json")
        self.assertEqual(infer_crest_format("r.CSV"), "csv")
        self.assertEqual(infer_crest_format("r.txt"), "txt")
        for name in ("r.wav", "r", "r.md"):
            with self.assertRaises(CrestError):
                infer_crest_format(name)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silence_command(self):
        cmd = build_crest_command(
            "ffmpeg", crest_plan(self.scene, sample_rate=RATE))
        self.assertIn("anullsrc=channel_layout=stereo"
                      f":sample_rate={RATE}", cmd)
        self.assertEqual(cmd[-5:], ["-t", "2", "-f", "f32le", "-"])

    def test_fitted_audio_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav")
            plan = crest_plan(
                self.scene, duration=1.0, channels=1,
                audio=AudioTrack(tone, volume=0.5, loop=True))
            cmd = build_crest_command("ffmpeg", plan)
            self.assertIn("-stream_loop", cmd)
            self.assertIn(str(tone), cmd)
            joined = " ".join(cmd)
            self.assertIn("volume=0.5", joined)
            self.assertIn("apad=whole_dur=1", joined)


class CrestPcmTests(unittest.TestCase):
    def test_sine_crest_factor(self):
        result = crest_pcm(pcm_sine(0.5), 2, RATE)
        overall = result.overall
        self.assertAlmostEqual(overall.peak, 0.5, delta=0.01)
        self.assertAlmostEqual(overall.rms, 0.5 / math.sqrt(2),
                               delta=0.01)
        # A sine's crest factor is 3.01 dB by definition.
        self.assertAlmostEqual(overall.crest_factor_db, 3.01,
                               delta=0.05)
        self.assertAlmostEqual(overall.headroom_db, 6.02, delta=0.05)
        self.assertFalse(result.silent)
        json.dumps(result.to_dict())

    def test_constant_signal_has_zero_crest_and_range(self):
        result = crest_pcm(pcm_constant(0.5), 2, RATE)
        overall = result.overall
        self.assertAlmostEqual(overall.crest_factor_db, 0.0,
                               delta=0.01)
        self.assertAlmostEqual(overall.dynamic_range_db, 0.0,
                               delta=0.02)
        for entry in overall.percentiles:
            self.assertAlmostEqual(entry.dbfs, -6.0206, delta=0.02)
        self.assertEqual(overall.window_count, 10)
        self.assertAlmostEqual(overall.dc_offset, 0.5, places=6)
        self.assertAlmostEqual(overall.mean_abs, 0.5, places=6)

    def test_percentile_distribution_two_levels(self):
        # 90% of samples at 0.1, 10% at 1.0 (mono).
        data = (struct.pack("<f", 0.1) * 9000
                + struct.pack("<f", 1.0) * 1000)
        result = crest_pcm(data, 1, RATE,
                           percentiles=[50, 90, 95, 100])
        overall = result.overall
        self.assertAlmostEqual(overall.percentile(50).dbfs, -20.0,
                               delta=0.02)
        self.assertAlmostEqual(overall.percentile(95).dbfs, 0.0,
                               delta=0.02)
        # p100 is the exact peak, not a histogram bin.
        self.assertEqual(overall.percentile(100).level, 1.0)
        self.assertEqual(overall.clipped_samples, 1000)
        self.assertAlmostEqual(overall.clipped_fraction, 0.1)
        self.assertAlmostEqual(
            overall.rms, math.sqrt(0.9 * 0.01 + 0.1), places=6)

    def test_dynamic_range_quiet_then_loud(self):
        data = (pcm_constant(0.01, seconds=1.0, channels=1)
                + pcm_constant(0.5, seconds=1.0, channels=1))
        result = crest_pcm(data, 1, RATE)
        overall = result.overall
        self.assertEqual(overall.window_count, 20)
        self.assertAlmostEqual(overall.window_rms_p10_dbfs, -40.0,
                               delta=0.02)
        self.assertAlmostEqual(overall.window_rms_p95_dbfs, -6.0206,
                               delta=0.02)
        self.assertAlmostEqual(overall.dynamic_range_db, 33.98,
                               delta=0.05)

    def test_dynamic_range_window_size_and_partial_tail(self):
        data = (pcm_constant(0.01, seconds=1.0, channels=1)
                + pcm_constant(0.5, seconds=1.0, channels=1)
                + pcm_constant(0.5, seconds=0.05, channels=1))
        result = crest_pcm(data, 1, RATE, window=0.5)
        # Four full 0.5s windows; the 0.05s tail does not count.
        self.assertEqual(result.overall.window_count, 4)
        self.assertAlmostEqual(result.overall.dynamic_range_db,
                               33.98, delta=0.05)
        # Shorter than one window: the partial window is used.
        short = crest_pcm(pcm_constant(0.5, seconds=0.05,
                                       channels=1), 1, RATE)
        self.assertEqual(short.overall.window_count, 1)
        self.assertAlmostEqual(short.overall.dynamic_range_db, 0.0,
                               delta=0.02)

    def test_silence_everywhere(self):
        result = crest_pcm(pcm_silence(2.0), 2, RATE)
        overall = result.overall
        self.assertTrue(result.silent)
        self.assertEqual(overall.peak, 0.0)
        self.assertEqual(overall.rms, 0.0)
        self.assertIsNone(overall.peak_dbfs)
        self.assertIsNone(overall.crest_factor_db)
        self.assertIsNone(overall.headroom_db)
        self.assertIsNone(overall.dynamic_range_db)
        self.assertEqual(overall.zero_fraction, 1.0)
        for entry in overall.percentiles:
            self.assertEqual(entry.level, 0.0)
            self.assertIsNone(entry.dbfs)

    def test_half_silence_percentiles_and_range(self):
        data = pcm_silence(1.0, channels=1) + pcm_constant(
            0.5, seconds=1.0, channels=1)
        result = crest_pcm(data, 1, RATE)
        overall = result.overall
        self.assertAlmostEqual(overall.zero_fraction, 0.5)
        # Half the samples are zero, so p50 is still silence...
        self.assertEqual(overall.percentile(50).level, 0.0)
        self.assertIsNone(overall.percentile(50).dbfs)
        # ...while p95 sits in the loud half.
        self.assertAlmostEqual(overall.percentile(95).dbfs, -6.0206,
                               delta=0.02)
        # The p10 window is silent: no finite dynamic range.
        self.assertIsNone(overall.dynamic_range_db)
        self.assertIsNone(overall.window_rms_p10_dbfs)

    def test_mono_and_one_silent_channel(self):
        mono = crest_pcm(pcm_constant(0.5, channels=1), 1, RATE)
        self.assertEqual(len(mono.channel_results), 1)
        self.assertEqual(mono.channel_results[0].channel, 1)
        self.assertIsNone(mono.overall.channel)
        frames = []
        for i in range(RATE):
            value = 0.5 * math.sin(2 * math.pi * 997 * i / RATE)
            frames.append(struct.pack("<ff", 0.0, value))
        result = crest_pcm(b"".join(frames), 2, RATE)
        left, right = result.channel_results
        self.assertTrue(left.silent)
        self.assertIsNone(left.crest_factor_db)
        self.assertAlmostEqual(right.crest_factor_db, 3.01,
                               delta=0.05)
        # Overall RMS pools both channels, so overall crest sits
        # 3.01 dB above the loud channel's own.
        self.assertAlmostEqual(result.overall.crest_factor_db,
                               6.02, delta=0.05)
        self.assertEqual(result.overall.samples, 2 * RATE)
        self.assertEqual(left.samples, RATE)

    def test_over_full_scale_and_dc(self):
        result = crest_pcm(pcm_constant(2.0, channels=1), 1, RATE)
        overall = result.overall
        self.assertEqual(overall.peak, 2.0)
        self.assertAlmostEqual(overall.peak_dbfs, 6.0206, delta=0.01)
        self.assertAlmostEqual(overall.headroom_db, -6.0206,
                               delta=0.01)
        self.assertEqual(overall.clipped_fraction, 1.0)
        self.assertAlmostEqual(overall.percentile(50).dbfs, 6.0206,
                               delta=0.02)

    def test_start_offset_carried(self):
        result = crest_pcm(pcm_constant(seconds=1.0), 2, RATE,
                           start=10.0)
        self.assertEqual(result.start, 10.0)
        self.assertEqual(result.duration, 1.0)
        self.assertEqual(result.frames, RATE)

    def test_partial_trailing_sample_ignored(self):
        result = crest_pcm(pcm_silence(1.0) + b"\x00\x00", 2, RATE)
        self.assertEqual(result.frames, RATE)

    def test_validation(self):
        with self.assertRaises(CrestError):
            crest_pcm(b"", 2, RATE)
        with self.assertRaises(CrestError):
            crest_pcm(pcm_silence(), 3, RATE)
        with self.assertRaises(CrestError):
            crest_pcm(pcm_silence(), 2, 10)
        with self.assertRaises(CrestError):
            crest_pcm(pcm_silence(), 2, RATE, percentiles=[0])
        with self.assertRaises(CrestError):
            crest_pcm(pcm_silence(), 2, RATE, window=0)
        with self.assertRaises(CrestError):
            crest_pcm(pcm_silence(), 2, RATE, start=-1)

    def test_text_report_and_csv(self):
        data = (pcm_constant(0.01, seconds=1.0, channels=1)
                + pcm_constant(0.5, seconds=1.0, channels=1))
        result = crest_pcm(data, 1, RATE)
        text = format_crest_report(result)
        self.assertIn("crest factor 3.01 dB", text)
        self.assertIn("dynamic range (window RMS p95-p10) 33.99 dB",
                      text)
        self.assertIn("overall percentiles: p10 -40.01 dBFS", text)
        rows = list(csv.reader(io.StringIO(format_crest_csv(result))))
        self.assertEqual(rows[0][:5], ["scope", "channel",
                                       "percentile", "level", "dbfs"])
        # Overall + one channel, eight percentiles each.
        self.assertEqual(len(rows), 1 + 2 * len(DEFAULT_PERCENTILES))
        self.assertEqual(rows[1][0], "overall")
        self.assertEqual(rows[1][1], "")
        self.assertEqual(rows[1 + len(DEFAULT_PERCENTILES)][0],
                         "channel 1")
        silent = crest_pcm(pcm_silence(channels=1), 1, RATE)
        rows = list(csv.reader(io.StringIO(format_crest_csv(silent))))
        # Digital silence leaves the dBFS fields empty.
        self.assertEqual(rows[1][4], "")
        self.assertIn("digital silence",
                      format_crest_report(silent))


@unittest.skipUnless(FFMPEG, "ffmpeg required")
class MeasureTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_audio_is_honest_silence(self):
        result = measure_crest(self.scene, sample_rate=RATE)
        self.assertTrue(result.silent)
        self.assertIsNone(result.output)
        self.assertEqual(result.duration, 2.0)
        self.assertIsNone(result.crest_factor_db)
        self.assertIsNone(result.dynamic_range_db)
        self.assertIsNone(result.to_dict()["audio"])

    def test_fitted_audio_tone(self):
        tone = write_wav(self.dir / "tone.wav", seconds=2.0,
                         amplitude=16384)
        result = measure_crest(self.scene, sample_rate=RATE,
                               channels=1, audio=AudioTrack(tone))
        self.assertFalse(result.silent)
        self.assertAlmostEqual(result.overall.peak, 0.5, delta=0.02)
        self.assertAlmostEqual(result.crest_factor_db, 3.01,
                               delta=0.2)
        self.assertAlmostEqual(result.dynamic_range_db, 0.0,
                               delta=0.5)
        self.assertAlmostEqual(result.overall.percentile(95).dbfs,
                               -6.02, delta=0.2)

    def test_padded_tail_widens_dynamic_range(self):
        tone = write_wav(self.dir / "tone.wav", seconds=0.5,
                         amplitude=16384)
        result = measure_crest(self.scene, sample_rate=RATE,
                               channels=1, audio=AudioTrack(tone))
        # Three quarters of the windows are padded silence, so
        # the p10 window is silent and the range is honestly n/a,
        # while the zero share shows the padding.
        self.assertIsNone(result.dynamic_range_db)
        self.assertGreater(result.overall.zero_fraction, 0.5)

    def test_looped_audio_fills_the_window(self):
        tone = write_wav(self.dir / "tone.wav", seconds=0.5,
                         amplitude=16384)
        result = measure_crest(
            self.scene, sample_rate=RATE, channels=1,
            audio=AudioTrack(tone, loop=True))
        self.assertLess(result.overall.zero_fraction, 0.05)
        self.assertAlmostEqual(result.crest_factor_db, 3.01,
                               delta=0.2)

    def test_trim_window(self):
        result = measure_crest(self.scene, start=1.0, duration=1.0,
                               sample_rate=RATE)
        self.assertEqual(result.start, 1.0)
        self.assertEqual(result.duration, 1.0)
        self.assertEqual(result.frames, RATE)

    def test_json_csv_and_txt_report_files(self):
        tone = write_wav(self.dir / "tone.wav")
        out = self.dir / "crest.json"
        result = measure_crest(self.scene, out, sample_rate=RATE,
                               audio=AudioTrack(tone))
        self.assertEqual(result.report_format, "json")
        self.assertEqual(result.size_bytes, out.stat().st_size)
        data = json.loads(out.read_text())
        self.assertTrue(data["ok"])
        self.assertEqual(data["output"], str(out))
        self.assertEqual(data["percentiles"],
                         list(DEFAULT_PERCENTILES))
        self.assertIn("crest_factor_db", data["overall"])
        self.assertEqual(len(data["channel_results"]), 2)
        self.assertEqual(
            set(data["overall"]["percentiles"][0]),
            {"percentile", "level", "dbfs"})
        csv_out = self.dir / "crest.csv"
        result = measure_crest(self.scene, csv_out,
                               sample_rate=RATE,
                               audio=AudioTrack(tone))
        self.assertEqual(result.report_format, "csv")
        rows = list(csv.reader(io.StringIO(csv_out.read_text())))
        self.assertEqual(len(rows),
                         1 + 3 * len(DEFAULT_PERCENTILES))
        txt = self.dir / "crest.txt"
        measure_crest(self.scene, txt, sample_rate=RATE,
                      audio=AudioTrack(tone))
        self.assertIn("crest factor", txt.read_text())

    def test_extension_and_overwrite_refusals(self):
        with self.assertRaises(CrestError):
            measure_crest(self.scene, self.dir / "crest.wav")
        tone = write_wav(self.dir / "tone.wav")
        source = self.dir / "source.json"
        source.write_bytes(tone.read_bytes())
        with self.assertRaises(CrestError):
            measure_crest(self.scene, source,
                          audio=AudioTrack(source))
        folder = self.dir / "folder.csv"
        folder.mkdir()
        with self.assertRaises(CrestError):
            measure_crest(self.scene, folder)

    def test_failure_keeps_previous_report(self):
        out = self.dir / "crest.json"
        out.write_text("previous")
        broken = self.dir / "broken.wav"
        broken.write_bytes(b"not audio at all" * 10)
        with self.assertRaises(CrestError):
            measure_crest(self.scene, out, audio=AudioTrack(broken))
        self.assertEqual(out.read_text(), "previous")
        leftovers = [p.name for p in self.dir.iterdir()
                     if ".tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_creates_parent_folders(self):
        out = self.dir / "deep" / "nested" / "crest.csv"
        measure_crest(self.scene, out, sample_rate=RATE)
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
        tone = write_wav(self.dir / "tone.wav", seconds=2.0,
                         amplitude=16384)
        code, stdout, _ = self.run_cli(
            ["crest", str(self.scene), "--audio", str(tone),
             "--sample-rate", str(RATE), "--channels", "1"])
        self.assertEqual(code, 0)
        self.assertIn("crest factor", stdout)
        self.assertIn("dynamic range", stdout)
        report = self.dir / "crest.csv"
        code, stdout, _ = self.run_cli(
            ["crest", str(self.scene), "-o", str(report),
             "--json", "--sample-rate", str(RATE),
             "--percentiles", "50,95"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["silent"])
        self.assertEqual(data["percentiles"], [50.0, 95.0])
        self.assertIsNone(data["overall"]["crest_factor_db"])
        self.assertTrue(report.is_file())

    def test_cli_errors_are_json_with_json_flag(self):
        code, stdout, _ = self.run_cli(
            ["crest", str(self.scene), "-o",
             str(self.dir / "crest.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, _, stderr = self.run_cli(
            ["crest", str(self.scene), "--audio-volume", "0.5"])
        self.assertEqual(code, 1)
        self.assertIn("without --audio", stderr)
        code, _, stderr = self.run_cli(
            ["crest", str(self.scene), "--percentiles", "0,50"])
        self.assertEqual(code, 1)
        self.assertIn("percentile", stderr)
        code, _, stderr = self.run_cli(
            ["crest", str(self.scene), "--window", "0"])
        self.assertEqual(code, 1)
        self.assertIn("window", stderr)

    def test_cli_refuses_scene_overwrite(self):
        code, _, stderr = self.run_cli(
            ["crest", str(self.scene), "-o", str(self.scene)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)
        self.assertEqual(self.scene.read_text(), SCENE)

    def test_cli_hello_example(self):
        code, stdout, _ = self.run_cli(
            ["crest", str(HELLO), "--json",
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["duration"], 3.0)
        self.assertTrue(data["silent"])
        self.assertEqual(data["overall"]["window_count"], 30)


class MetaTests(unittest.TestCase):
    def test_version_and_exports(self):
        self.assertEqual(__version__, "0.31.0")
        self.assertEqual(REPORT_FORMATS, ("json", "csv", "txt"))
        self.assertEqual(CREST_REPORT_FORMATS, REPORT_FORMATS)
        self.assertEqual(CREST_SAMPLE_RATES, SAMPLE_RATES)
        self.assertIn(48000, SAMPLE_RATES)
        self.assertEqual(DEFAULT_PERCENTILES,
                         (10.0, 25.0, 50.0, 75.0, 90.0, 95.0,
                          99.0, 99.9))
        self.assertEqual(DEFAULT_WINDOW, 0.1)
        self.assertEqual(CREST_DEFAULT_WINDOW, DEFAULT_WINDOW)
        self.assertEqual(CREST_MAX_PERCENTILES, MAX_PERCENTILES)


if __name__ == "__main__":
    unittest.main()
