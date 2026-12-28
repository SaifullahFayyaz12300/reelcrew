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

from reelcrew import (OFFSET_DEFAULT_WINDOW, OFFSET_MAX_WINDOWS,
                      OFFSET_NEGLIGIBLE_DBFS,
                      OFFSET_NOTICEABLE_DBFS,
                      OFFSET_REPORT_FORMATS, OFFSET_SAMPLE_RATES,
                      OFFSET_SMALL_DBFS, __version__)
from reelcrew.audio import AudioError, AudioTrack
from reelcrew.cli import main
from reelcrew.offset import (DEFAULT_WINDOW, MAX_WINDOWS,
                             NEGLIGIBLE_DBFS, NOTICEABLE_DBFS,
                             REPORT_FORMATS, SAMPLE_RATES,
                             SMALL_DBFS, OffsetError,
                             build_offset_command,
                             format_offset_csv,
                             format_offset_report,
                             infer_offset_format, measure_offset,
                             offset_pcm, offset_plan,
                             offset_verdict)
from reelcrew.scene import parse_scene

SCENE = ('<section class="scene" data-width="160" data-height="90" '
         'data-fps="10" data-duration="2" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="2" '
         'data-x="0" data-y="35" data-w="40" data-h="20" '
         'data-color="#f2c14e"></div></section>')

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"
FFMPEG = shutil.which("ffmpeg")
RATE = 16000


def write_wav(path, seconds=1.0, rate=8000, amplitude=8192,
              channels=1, dc=0, right_dc=None):
    """A small real WAV file (sine tone plus a DC shift)."""
    frames = b""
    for i in range(int(seconds * rate)):
        tone = int(amplitude * math.sin(2 * math.pi * 440 * i / rate))
        if channels == 2:
            right = tone + (dc if right_dc is None else right_dc)
            frames += struct.pack("<hh", tone + dc, right)
        else:
            frames += struct.pack("<h", tone + dc) * channels
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(frames)
    return path


def pcm_pair(left_dc=0.0, right_dc=0.0, amp=0.25, seconds=1.0,
             rate=RATE, freq=997):
    frames = []
    for i in range(int(seconds * rate)):
        tone = amp * math.sin(2 * math.pi * freq * i / rate)
        frames.append(struct.pack("<ff", left_dc + tone,
                                  right_dc + tone))
    return b"".join(frames)


def pcm_constant(left, right=None, seconds=1.0, rate=RATE):
    if right is None:
        return struct.pack("<f", left) * int(seconds * rate)
    return struct.pack("<ff", left, right) * int(seconds * rate)


def pcm_silence(seconds=1.0, rate=RATE, channels=2):
    return b"\x00" * (4 * channels * int(seconds * rate))


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults(self):
        plan = offset_plan(self.scene)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.channels, 2)
        self.assertEqual(plan.sample_rate, 48000)
        self.assertEqual(plan.window, 0.5)
        self.assertIsNone(plan.audio)
        self.assertEqual(plan.samples, 96000)
        self.assertEqual(plan.window_frames, 24000)
        self.assertEqual(plan.window_count, 4)

    def test_trim_and_window(self):
        plan = offset_plan(self.scene, start=0.5, duration=1.0,
                           window=0.25)
        self.assertEqual((plan.start, plan.duration), (0.5, 1.0))
        self.assertEqual(plan.window_count, 4)
        self.assertEqual(offset_plan(self.scene, start=1.5).duration,
                         0.5)

    def test_validation(self):
        bad = [dict(channels=3), dict(channels=True),
               dict(sample_rate=12345), dict(sample_rate="48000"),
               dict(window=0), dict(window=-0.1),
               dict(window="half"), dict(window=float("inf")),
               dict(window=1e-9), dict(start=-1), dict(start=2),
               dict(duration=0), dict(start=1.5, duration=1.0),
               dict(start=float("nan"))]
        for kwargs in bad:
            with self.assertRaises(OffsetError, msg=str(kwargs)):
                offset_plan(self.scene, **kwargs)
        with self.assertRaises(OffsetError):
            offset_plan("not a scene")

    def test_audio_validated_against_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav")
            plan = offset_plan(self.scene, duration=1.0,
                               audio=AudioTrack(tone, fade_out=1.0))
            self.assertIsNotNone(plan.audio)
            with self.assertRaises(AudioError):
                offset_plan(self.scene, duration=0.5,
                            audio=AudioTrack(tone, fade_out=1.0))

    def test_infer_offset_format(self):
        self.assertEqual(infer_offset_format("r.json"), "json")
        self.assertEqual(infer_offset_format("r.CSV"), "csv")
        self.assertEqual(infer_offset_format("r.txt"), "txt")
        for name in ("r.wav", "r", "r.md"):
            with self.assertRaises(OffsetError):
                infer_offset_format(name)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silence_command(self):
        cmd = build_offset_command(
            "ffmpeg", offset_plan(self.scene, sample_rate=RATE))
        self.assertIn("anullsrc=channel_layout=stereo"
                      f":sample_rate={RATE}", cmd)
        self.assertEqual(cmd[-5:], ["-t", "2", "-f", "f32le", "-"])

    def test_fitted_audio_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav")
            plan = offset_plan(
                self.scene, duration=1.0, channels=1,
                audio=AudioTrack(tone, volume=0.5, loop=True))
            cmd = build_offset_command("ffmpeg", plan)
            self.assertIn("-stream_loop", cmd)
            self.assertIn(str(tone), cmd)
            joined = " ".join(cmd)
            self.assertIn("volume=0.5", joined)
            self.assertIn("apad=whole_dur=1", joined)


class OffsetPcmTests(unittest.TestCase):
    def test_known_dc_per_channel_and_pooled(self):
        # Left +0.10 DC, right -0.05 DC, both over a 0.25 sine.
        result = offset_pcm(pcm_pair(0.10, -0.05), 2, RATE)
        left, right = result.channel_results
        self.assertAlmostEqual(left.mean, 0.10, delta=0.001)
        self.assertAlmostEqual(right.mean, -0.05, delta=0.001)
        self.assertAlmostEqual(left.mean_dbfs, -20.0, delta=0.1)
        self.assertAlmostEqual(right.mean_dbfs, -26.02, delta=0.1)
        self.assertAlmostEqual(left.mean_percent_fs, 10.0, delta=0.1)
        # Pooled mean averages the channels; it must not be the
        # verdict (the worst channel is).
        self.assertAlmostEqual(result.overall.mean, 0.025,
                               delta=0.001)
        self.assertEqual(result.worst_channel, 1)
        self.assertAlmostEqual(result.max_abs_mean, 0.10,
                               delta=0.001)
        json.dumps(result.to_dict())

    def test_peak_and_rms_before_vs_after_removal(self):
        result = offset_pcm(pcm_pair(0.10, -0.05), 2, RATE)
        left, right = result.channel_results
        # Sine RMS 0.25/sqrt(2); DC adds in quadrature.
        self.assertAlmostEqual(left.rms_after, 0.25 / math.sqrt(2),
                               delta=0.001)
        self.assertAlmostEqual(
            left.rms_before,
            math.sqrt(0.25 ** 2 / 2 + 0.10 ** 2), delta=0.001)
        self.assertAlmostEqual(left.peak_before, 0.35, delta=0.001)
        self.assertAlmostEqual(left.peak_after, 0.25, delta=0.001)
        self.assertAlmostEqual(right.peak_before, 0.30, delta=0.001)
        self.assertAlmostEqual(right.peak_after, 0.25, delta=0.001)
        self.assertAlmostEqual(left.min_sample, -0.15, delta=0.001)
        self.assertAlmostEqual(left.max_sample, 0.35, delta=0.001)
        # Headroom returned by removal, and DC power share.
        self.assertAlmostEqual(
            left.peak_reduction_db,
            20 * math.log10(0.35 / 0.25), delta=0.05)
        self.assertGreater(left.rms_reduction_db, 0)
        self.assertAlmostEqual(
            left.dc_energy_fraction,
            0.10 ** 2 / (0.25 ** 2 / 2 + 0.10 ** 2), delta=0.01)
        self.assertAlmostEqual(
            result.overall.dc_energy_fraction,
            (0.10 ** 2 + 0.05 ** 2)
            / (2 * 0.25 ** 2 / 2 + 0.10 ** 2 + 0.05 ** 2),
            delta=0.01)
        self.assertAlmostEqual(result.overall.peak_after, 0.25,
                               delta=0.001)

    def test_opposite_offsets_do_not_cancel_the_verdict(self):
        # Pooled mean is zero, but each channel is offset.
        result = offset_pcm(pcm_pair(0.08, -0.08), 2, RATE)
        self.assertAlmostEqual(result.overall.mean, 0.0, delta=0.001)
        self.assertAlmostEqual(result.max_abs_mean, 0.08,
                               delta=0.001)
        self.assertIn("noticeable", result.verdict)
        self.assertGreater(result.overall.dc_energy_fraction, 0.1)

    def test_clean_tone_is_negligible(self):
        result = offset_pcm(pcm_pair(0.0, 0.0), 2, RATE)
        self.assertLess(result.max_abs_mean, 0.001)
        self.assertIn("negligible", result.verdict)
        self.assertAlmostEqual(result.overall.peak_before,
                               result.overall.peak_after, delta=0.001)

    def test_verdict_thresholds(self):
        self.assertIn("silence", offset_verdict(0.0, 0.0))
        self.assertIn("negligible", offset_verdict(0.0005, 0.5))
        self.assertIn("small", offset_verdict(0.005, 0.5))
        self.assertIn("noticeable", offset_verdict(0.05, 0.5))
        self.assertIn("severe", offset_verdict(0.2, 0.5))
        # Boundaries belong to the worse band.
        self.assertIn("small",
                      offset_verdict(10 ** (-60 / 20), 0.5))
        self.assertIn("noticeable",
                      offset_verdict(10 ** (-40 / 20), 0.5))
        self.assertIn("severe",
                      offset_verdict(10 ** (-20 / 20), 0.5))

    def test_constant_signal_is_all_dc(self):
        result = offset_pcm(pcm_constant(0.3, -0.3), 2, RATE)
        left = result.channel_results[0]
        self.assertAlmostEqual(left.mean, 0.3, delta=1e-6)
        self.assertAlmostEqual(left.rms_before, 0.3, delta=1e-6)
        self.assertAlmostEqual(left.rms_after, 0.0, delta=1e-6)
        self.assertAlmostEqual(left.peak_after, 0.0, delta=1e-6)
        self.assertIsNone(left.rms_after_dbfs)
        self.assertIsNone(left.peak_reduction_db)
        self.assertAlmostEqual(left.dc_energy_fraction, 1.0,
                               delta=1e-6)
        self.assertIn("severe", result.verdict)

    def test_silence_everywhere(self):
        result = offset_pcm(pcm_silence(2.0), 2, RATE)
        self.assertTrue(result.silent)
        self.assertEqual(result.overall.mean, 0.0)
        self.assertIsNone(result.overall.mean_dbfs)
        self.assertIsNone(result.overall.dc_energy_fraction)
        self.assertEqual(result.verdict, "silence")
        self.assertEqual(result.noticeable_windows, 0)
        self.assertEqual(result.severe_windows, 0)
        self.assertIsNone(result.windows[0].drift_dbfs)

    def test_mono(self):
        data = b"".join(
            struct.pack("<f", 0.04 + 0.25 * math.sin(
                2 * math.pi * 997 * i / RATE))
            for i in range(RATE))
        result = offset_pcm(data, 1, RATE)
        self.assertEqual(result.channels, 1)
        self.assertEqual(len(result.channel_results), 1)
        self.assertAlmostEqual(result.overall.mean, 0.04,
                               delta=0.001)
        self.assertEqual(result.worst_channel, 1)
        self.assertEqual(len(result.windows[0].channel_means), 1)

    def test_window_drift_finds_the_wandering_baseline(self):
        # 1s clean, 1s at +0.12 DC, 1s clean again.
        data = (pcm_pair(0.0, 0.0) + pcm_pair(0.12, 0.12)
                + pcm_pair(0.0, 0.0))
        result = offset_pcm(data, 2, RATE, start=10.0, window=1.0)
        self.assertEqual(result.window_count, 3)
        self.assertEqual([w.start for w in result.windows],
                         [10.0, 11.0, 12.0])
        self.assertEqual(result.windows[-1].end, 13.0)
        self.assertAlmostEqual(result.overall.mean, 0.04,
                               delta=0.001)
        self.assertEqual(result.worst_drift_window, 1)
        self.assertEqual(result.worst_offset_window, 1)
        self.assertAlmostEqual(result.windows[1].drift, 0.08,
                               delta=0.001)
        self.assertAlmostEqual(result.windows[1].pooled_mean, 0.12,
                               delta=0.001)
        self.assertEqual(result.severe_windows, 1)
        self.assertEqual(result.noticeable_windows, 1)

    def test_short_last_window_kept(self):
        result = offset_pcm(pcm_pair(0.05, 0.05, seconds=1.25),
                            2, RATE, window=0.5)
        self.assertEqual(result.window_count, 3)
        self.assertAlmostEqual(result.windows[-1].duration, 0.25)
        self.assertAlmostEqual(result.duration, 1.25)

    def test_start_offset_and_partial_sample(self):
        result = offset_pcm(pcm_pair(seconds=1.0) + b"\x00\x00",
                            2, RATE, start=10.0)
        self.assertEqual(result.start, 10.0)
        self.assertEqual(result.frames, RATE)
        self.assertEqual(result.windows[0].start, 10.0)

    def test_validation(self):
        with self.assertRaises(OffsetError):
            offset_pcm(b"", 2, RATE)
        with self.assertRaises(OffsetError):
            offset_pcm(b"\x00\x00", 2, RATE)
        with self.assertRaises(OffsetError):
            offset_pcm(pcm_silence(), 3, RATE)
        with self.assertRaises(OffsetError):
            offset_pcm(pcm_silence(), 2, 10)
        with self.assertRaises(OffsetError):
            offset_pcm(pcm_silence(), 2, RATE, window=0)
        with self.assertRaises(OffsetError):
            offset_pcm(pcm_silence(), 2, RATE, start=-1)
        with self.assertRaises(OffsetError):
            offset_pcm(pcm_silence(), 2, RATE, window=1e-9)

    def test_text_report_and_csv(self):
        result = offset_pcm(pcm_pair(0.10, -0.05), 2, RATE)
        text = format_offset_report(result)
        self.assertIn("pooled: mean +0.025", text)
        self.assertIn("channel 1: mean +0.100", text)
        self.assertIn("channel 2: mean -0.050", text)
        self.assertIn("verdict:", text)
        self.assertIn("worst drift window:", text)
        rows = list(csv.reader(io.StringIO(format_offset_csv(result))))
        self.assertEqual(rows[0][:5], ["index", "start", "end",
                                       "duration", "frames"])
        self.assertIn("mean_ch1", rows[0])
        self.assertIn("drift_dbfs", rows[0])
        self.assertEqual(len(rows), 1 + result.window_count)
        silent = offset_pcm(pcm_silence(channels=1), 1, RATE)
        rows = list(csv.reader(io.StringIO(format_offset_csv(silent))))
        header = rows[0]
        self.assertEqual(rows[1][header.index("mean_ch1_dbfs")], "")
        self.assertEqual(rows[1][header.index("drift_dbfs")], "")
        self.assertIn("digital silence",
                      format_offset_report(silent))


@unittest.skipUnless(FFMPEG, "ffmpeg required")
class MeasureTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_audio_is_honest_silence(self):
        result = measure_offset(self.scene, sample_rate=RATE)
        self.assertTrue(result.silent)
        self.assertIsNone(result.output)
        self.assertEqual(result.duration, 2.0)
        self.assertEqual(result.overall.mean, 0.0)
        self.assertEqual(result.verdict, "silence")
        self.assertIsNone(result.to_dict()["audio"])
        self.assertEqual(result.window_count, 4)

    def test_fitted_audio_with_known_dc(self):
        # 3277/32768 ~= 0.10 DC left, -1638/32768 ~= -0.05 right.
        tone = write_wav(self.dir / "tone.wav", seconds=2.0,
                         channels=2, dc=3277, right_dc=-1638)
        result = measure_offset(self.scene, sample_rate=RATE,
                                audio=AudioTrack(tone))
        left, right = result.channel_results
        self.assertAlmostEqual(left.mean, 0.10, delta=0.005)
        self.assertAlmostEqual(right.mean, -0.05, delta=0.005)
        self.assertAlmostEqual(result.overall.mean, 0.025,
                               delta=0.005)
        self.assertLess(left.peak_after, left.peak_before)
        self.assertLess(left.rms_after, left.rms_before)

    def test_missing_audio_file_is_an_error(self):
        with self.assertRaises(AudioError):
            measure_offset(
                self.scene, sample_rate=RATE,
                audio=AudioTrack(self.dir / "missing.wav"))

    def test_padded_tail_dilutes_the_mean(self):
        # 0.5s of DC audio padded to the 2s scene: mean quarters,
        # and the padded windows read zero.
        tone = write_wav(self.dir / "tone.wav", seconds=0.5, dc=3277)
        result = measure_offset(self.scene, sample_rate=RATE,
                                channels=1, audio=AudioTrack(tone))
        self.assertAlmostEqual(result.overall.mean, 0.025,
                               delta=0.005)
        self.assertAlmostEqual(result.windows[-1].pooled_mean, 0.0,
                               delta=0.001)
        self.assertEqual(result.worst_offset_window, 0)

    def test_looped_audio_fills_the_window(self):
        tone = write_wav(self.dir / "tone.wav", seconds=0.5, dc=3277)
        result = measure_offset(
            self.scene, sample_rate=RATE, channels=1,
            audio=AudioTrack(tone, loop=True))
        self.assertAlmostEqual(result.overall.mean, 0.10,
                               delta=0.005)

    def test_trim_window(self):
        result = measure_offset(self.scene, start=1.0, duration=1.0,
                                sample_rate=RATE)
        self.assertEqual(result.start, 1.0)
        self.assertEqual(result.duration, 1.0)
        self.assertEqual(result.frames, RATE)
        self.assertEqual(result.windows[0].start, 1.0)

    def test_json_csv_and_txt_report_files(self):
        tone = write_wav(self.dir / "tone.wav", dc=3277)
        out = self.dir / "offset.json"
        result = measure_offset(self.scene, out, sample_rate=RATE,
                                audio=AudioTrack(tone))
        self.assertEqual(result.report_format, "json")
        self.assertEqual(result.size_bytes, out.stat().st_size)
        data = json.loads(out.read_text())
        self.assertTrue(data["ok"])
        self.assertEqual(data["output"], str(out))
        self.assertIn("mean", data["overall"])
        self.assertIn("peak_after", data["channel_results"][0])
        self.assertIn("verdict", data)
        self.assertEqual(len(data["windows"]), data["window_count"])
        csv_out = self.dir / "offset.csv"
        result = measure_offset(self.scene, csv_out,
                                sample_rate=RATE,
                                audio=AudioTrack(tone))
        self.assertEqual(result.report_format, "csv")
        rows = list(csv.reader(io.StringIO(csv_out.read_text())))
        self.assertEqual(len(rows), 1 + result.window_count)
        txt = self.dir / "offset.txt"
        measure_offset(self.scene, txt, sample_rate=RATE,
                       audio=AudioTrack(tone))
        self.assertIn("verdict:", txt.read_text())

    def test_extension_and_overwrite_refusals(self):
        with self.assertRaises(OffsetError):
            measure_offset(self.scene, self.dir / "offset.wav")
        tone = write_wav(self.dir / "tone.wav")
        source = self.dir / "source.json"
        source.write_bytes(tone.read_bytes())
        with self.assertRaises(OffsetError):
            measure_offset(self.scene, source,
                           audio=AudioTrack(source))
        folder = self.dir / "folder.csv"
        folder.mkdir()
        with self.assertRaises(OffsetError):
            measure_offset(self.scene, folder)

    def test_failure_keeps_previous_report(self):
        out = self.dir / "offset.json"
        out.write_text("previous")
        broken = self.dir / "broken.wav"
        broken.write_bytes(b"not audio at all" * 10)
        with self.assertRaises(OffsetError):
            measure_offset(self.scene, out, audio=AudioTrack(broken))
        self.assertEqual(out.read_text(), "previous")
        leftovers = [p.name for p in self.dir.iterdir()
                     if ".tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_creates_parent_folders(self):
        out = self.dir / "deep" / "nested" / "offset.csv"
        measure_offset(self.scene, out, sample_rate=RATE)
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
                         channels=2, dc=3277, right_dc=-1638)
        code, stdout, _ = self.run_cli(
            ["offset", str(self.scene), "--audio", str(tone),
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        self.assertIn("pooled: mean", stdout)
        self.assertIn("verdict:", stdout)
        report = self.dir / "offset.csv"
        code, stdout, _ = self.run_cli(
            ["offset", str(self.scene), "-o", str(report),
             "--json", "--sample-rate", str(RATE),
             "--window", "1"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["silent"])
        self.assertEqual(data["verdict"], "silence")
        self.assertEqual(data["window_count"], 2)
        self.assertTrue(report.is_file())

    def test_cli_errors_are_json_with_json_flag(self):
        code, stdout, _ = self.run_cli(
            ["offset", str(self.scene), "-o",
             str(self.dir / "offset.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, stdout, _ = self.run_cli(
            ["offset", str(self.scene), "--audio",
             str(self.dir / "missing.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, _, stderr = self.run_cli(
            ["offset", str(self.scene), "--audio-volume", "0.5"])
        self.assertEqual(code, 1)
        self.assertIn("without --audio", stderr)
        code, _, stderr = self.run_cli(
            ["offset", str(self.scene), "--window", "0"])
        self.assertEqual(code, 1)
        self.assertIn("window", stderr)
        code, _, stderr = self.run_cli(
            ["offset", str(self.scene), "--channels", "3"])
        self.assertEqual(code, 1)
        self.assertIn("channels", stderr)

    def test_cli_refuses_scene_overwrite(self):
        code, _, stderr = self.run_cli(
            ["offset", str(self.scene), "-o", str(self.scene)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)
        self.assertEqual(self.scene.read_text(), SCENE)

    def test_cli_hello_example(self):
        code, stdout, _ = self.run_cli(
            ["offset", str(HELLO), "--json",
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["duration"], 3.0)
        self.assertTrue(data["silent"])
        self.assertEqual(data["window_count"], 6)


class MetaTests(unittest.TestCase):
    def test_version_and_exports(self):
        self.assertEqual(__version__, "0.28.0")
        self.assertEqual(REPORT_FORMATS, ("json", "csv", "txt"))
        self.assertEqual(OFFSET_REPORT_FORMATS, REPORT_FORMATS)
        self.assertEqual(OFFSET_SAMPLE_RATES, SAMPLE_RATES)
        self.assertIn(48000, SAMPLE_RATES)
        self.assertEqual(DEFAULT_WINDOW, 0.5)
        self.assertEqual(OFFSET_DEFAULT_WINDOW, DEFAULT_WINDOW)
        self.assertEqual(OFFSET_MAX_WINDOWS, MAX_WINDOWS)
        self.assertEqual(OFFSET_NEGLIGIBLE_DBFS, NEGLIGIBLE_DBFS)
        self.assertEqual(OFFSET_SMALL_DBFS, SMALL_DBFS)
        self.assertEqual(OFFSET_NOTICEABLE_DBFS, NOTICEABLE_DBFS)
        self.assertEqual(
            (NEGLIGIBLE_DBFS, SMALL_DBFS, NOTICEABLE_DBFS),
            (-60.0, -40.0, -20.0))


if __name__ == "__main__":
    unittest.main()
