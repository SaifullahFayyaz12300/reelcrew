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

from reelcrew import (STEREO_DEFAULT_WINDOW, STEREO_MAX_WINDOWS,
                      STEREO_REPORT_FORMATS, STEREO_SAMPLE_RATES,
                      __version__)
from reelcrew.audio import AudioError, AudioTrack
from reelcrew.cli import main
from reelcrew.scene import parse_scene
from reelcrew.stereo import (DEFAULT_WINDOW, MAX_WINDOWS,
                             REPORT_FORMATS, SAMPLE_RATES,
                             StereoError, build_stereo_command,
                             format_stereo_csv,
                             format_stereo_report,
                             infer_stereo_format, measure_stereo,
                             stereo_pcm, stereo_plan)

SCENE = ('<section class="scene" data-width="160" data-height="90" '
         'data-fps="10" data-duration="2" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="2" '
         'data-x="0" data-y="35" data-w="40" data-h="20" '
         'data-color="#f2c14e"></div></section>')

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"
FFMPEG = shutil.which("ffmpeg")
RATE = 16000


def write_wav(path, seconds=1.0, rate=8000, amplitude=8000, channels=1,
              right_amplitude=None):
    """A small real WAV file (sine tone) for audio tests."""
    frames = b""
    for i in range(int(seconds * rate)):
        sample = int(amplitude * math.sin(2 * math.pi * 440 * i / rate))
        if channels == 2:
            right = int((amplitude if right_amplitude is None
                         else right_amplitude)
                        * math.sin(2 * math.pi * 440 * i / rate))
            frames += struct.pack("<hh", sample, right)
        else:
            frames += struct.pack("<h", sample) * channels
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(frames)
    return path


def pcm_pair(left_amp=0.5, right_amp=0.5, seconds=1.0, rate=RATE,
             freq=997, right_sign=1, right_freq=None):
    frames = []
    for i in range(int(seconds * rate)):
        left = left_amp * math.sin(2 * math.pi * freq * i / rate)
        right = right_sign * right_amp * math.sin(
            2 * math.pi * (right_freq or freq) * i / rate)
        frames.append(struct.pack("<ff", left, right))
    return b"".join(frames)


def pcm_silence(seconds=1.0, rate=RATE, channels=2):
    return b"\x00" * (4 * channels * int(seconds * rate))


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults(self):
        plan = stereo_plan(self.scene)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.channels, 2)
        self.assertEqual(plan.sample_rate, 48000)
        self.assertEqual(plan.window, 0.5)
        self.assertIsNone(plan.audio)
        self.assertEqual(plan.samples, 96000)
        self.assertEqual(plan.window_frames, 24000)
        self.assertEqual(plan.window_count, 4)

    def test_trim_and_window(self):
        plan = stereo_plan(self.scene, start=0.5, duration=1.0,
                           window=0.25)
        self.assertEqual((plan.start, plan.duration), (0.5, 1.0))
        self.assertEqual(plan.window_count, 4)
        self.assertEqual(stereo_plan(self.scene, start=1.5).duration,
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
            with self.assertRaises(StereoError, msg=str(kwargs)):
                stereo_plan(self.scene, **kwargs)
        with self.assertRaises(StereoError):
            stereo_plan("not a scene")

    def test_audio_validated_against_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav")
            plan = stereo_plan(self.scene, duration=1.0,
                               audio=AudioTrack(tone, fade_out=1.0))
            self.assertIsNotNone(plan.audio)
            with self.assertRaises(AudioError):
                stereo_plan(self.scene, duration=0.5,
                            audio=AudioTrack(tone, fade_out=1.0))

    def test_infer_stereo_format(self):
        self.assertEqual(infer_stereo_format("r.json"), "json")
        self.assertEqual(infer_stereo_format("r.CSV"), "csv")
        self.assertEqual(infer_stereo_format("r.txt"), "txt")
        for name in ("r.wav", "r", "r.md"):
            with self.assertRaises(StereoError):
                infer_stereo_format(name)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silence_command(self):
        cmd = build_stereo_command(
            "ffmpeg", stereo_plan(self.scene, sample_rate=RATE))
        self.assertIn("anullsrc=channel_layout=stereo"
                      f":sample_rate={RATE}", cmd)
        self.assertEqual(cmd[-5:], ["-t", "2", "-f", "f32le", "-"])

    def test_fitted_audio_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav")
            plan = stereo_plan(
                self.scene, duration=1.0, channels=1,
                audio=AudioTrack(tone, volume=0.5, loop=True))
            cmd = build_stereo_command("ffmpeg", plan)
            self.assertIn("-stream_loop", cmd)
            self.assertIn(str(tone), cmd)
            joined = " ".join(cmd)
            self.assertIn("volume=0.5", joined)
            self.assertIn("apad=whole_dur=1", joined)


class StereoPcmTests(unittest.TestCase):
    def test_identical_channels_are_dual_mono(self):
        result = stereo_pcm(pcm_pair(0.5, 0.5), 2, RATE)
        overall = result.overall
        self.assertAlmostEqual(overall.correlation, 1.0, places=6)
        self.assertAlmostEqual(overall.balance_db, 0.0, places=6)
        self.assertAlmostEqual(overall.pan_position, 0.0, places=6)
        self.assertTrue(overall.channels_identical)
        self.assertFalse(overall.channels_opposite)
        self.assertEqual(overall.side_rms, 0.0)
        self.assertIsNone(overall.width_db)
        self.assertAlmostEqual(overall.width_ratio, 0.0, places=6)
        # Fold-down keeps everything.
        self.assertAlmostEqual(overall.mono_loss_db, 0.0, places=6)
        self.assertAlmostEqual(overall.mono_energy_fraction, 1.0,
                               places=6)
        self.assertIn("dual mono", overall.phase_verdict)
        json.dumps(result.to_dict())

    def test_quieter_right_channel_balance(self):
        # Right at half the left amplitude: -6.02 dB, pan -1/3.
        result = stereo_pcm(pcm_pair(0.5, 0.25), 2, RATE)
        overall = result.overall
        self.assertAlmostEqual(overall.balance_db, -6.0206,
                               delta=0.01)
        self.assertAlmostEqual(overall.pan_position, -1 / 3,
                               delta=0.01)
        self.assertAlmostEqual(overall.correlation, 1.0, places=6)
        self.assertAlmostEqual(overall.width_ratio, 1 / 3,
                               delta=0.01)
        self.assertAlmostEqual(overall.width_db, -9.5424,
                               delta=0.01)
        self.assertAlmostEqual(overall.mono_energy_fraction, 0.9,
                               delta=0.01)
        self.assertAlmostEqual(result.balance_db, -6.0206,
                               delta=0.01)
        self.assertAlmostEqual(result.correlation, 1.0, places=6)

    def test_inverted_channels_cancel_in_mono(self):
        result = stereo_pcm(pcm_pair(0.5, 0.5, right_sign=-1),
                            2, RATE)
        overall = result.overall
        self.assertAlmostEqual(overall.correlation, -1.0, places=6)
        self.assertTrue(overall.channels_opposite)
        self.assertEqual(overall.mid_rms, 0.0)
        self.assertEqual(overall.mono_rms, 0.0)
        self.assertIsNone(overall.mono_loss_db)
        self.assertEqual(overall.mono_energy_fraction, 0.0)
        self.assertIsNone(overall.width_ratio)
        self.assertIn("out of phase", overall.phase_verdict)
        self.assertEqual(result.negative_correlation_windows,
                         result.window_count)

    def test_unrelated_channels_near_zero_correlation(self):
        # Different frequencies over a whole second: correlation
        # near zero, fold-down keeps about half the energy.
        result = stereo_pcm(
            pcm_pair(0.5, 0.5, freq=997, right_freq=1499), 2, RATE)
        overall = result.overall
        self.assertAlmostEqual(overall.correlation, 0.0, delta=0.05)
        self.assertAlmostEqual(overall.mono_energy_fraction, 0.5,
                               delta=0.05)
        self.assertAlmostEqual(overall.width_db, 0.0, delta=0.5)

    def test_one_silent_channel(self):
        result = stereo_pcm(pcm_pair(0.5, 0.0), 2, RATE)
        overall = result.overall
        self.assertIsNone(overall.balance_db)
        self.assertAlmostEqual(overall.pan_position, -1.0, places=6)
        self.assertIsNone(overall.correlation)
        self.assertFalse(overall.silent)
        # Mid and side are both half the left channel.
        self.assertAlmostEqual(overall.width_db, 0.0, delta=0.01)
        self.assertAlmostEqual(overall.mono_energy_fraction, 0.5,
                               delta=0.01)
        right = stereo_pcm(pcm_pair(0.0, 0.5), 2, RATE).overall
        self.assertAlmostEqual(right.pan_position, 1.0, places=6)

    def test_silence_everywhere(self):
        result = stereo_pcm(pcm_silence(2.0), 2, RATE)
        overall = result.overall
        self.assertTrue(result.silent)
        self.assertIsNone(overall.balance_db)
        self.assertIsNone(overall.pan_position)
        self.assertIsNone(overall.correlation)
        self.assertIsNone(overall.mono_energy_fraction)
        self.assertFalse(overall.channels_identical)
        self.assertEqual(overall.phase_verdict, "silence")
        self.assertEqual(result.silent_windows, result.window_count)
        self.assertIsNone(result.most_left_window)
        self.assertIsNone(result.lowest_correlation_window)

    def test_mono_has_no_stereo_numbers(self):
        data = b"".join(
            struct.pack("<f", 0.5 * math.sin(
                2 * math.pi * 997 * i / RATE))
            for i in range(RATE))
        result = stereo_pcm(data, 1, RATE)
        overall = result.overall
        self.assertIsNone(overall.right_rms)
        self.assertIsNone(overall.balance_db)
        self.assertIsNone(overall.pan_position)
        self.assertIsNone(overall.correlation)
        self.assertIsNone(overall.mid_rms)
        self.assertIsNone(overall.mono_loss_db)
        self.assertAlmostEqual(overall.mono_rms, overall.left_rms)
        self.assertIn("mono", overall.phase_verdict)

    def test_dc_offset_does_not_fake_correlation(self):
        # Same DC on both, opposite tones: Pearson removes the
        # means, so correlation still reads -1.
        frames = []
        for i in range(RATE):
            tone = 0.25 * math.sin(2 * math.pi * 997 * i / RATE)
            frames.append(struct.pack("<ff", 0.5 + tone, 0.5 - tone))
        result = stereo_pcm(b"".join(frames), 2, RATE)
        self.assertAlmostEqual(result.overall.correlation, -1.0,
                               places=6)

    def test_constant_channel_correlation_undefined(self):
        frames = []
        for i in range(RATE):
            tone = 0.5 * math.sin(2 * math.pi * 997 * i / RATE)
            frames.append(struct.pack("<ff", 0.25, tone))
        result = stereo_pcm(b"".join(frames), 2, RATE)
        self.assertIsNone(result.overall.correlation)
        self.assertIn("undefined", result.overall.phase_verdict)

    def test_windows_tile_and_extremes(self):
        # 1s left-heavy, 1s right-heavy, 1s inverted.
        data = (pcm_pair(0.5, 0.125) + pcm_pair(0.125, 0.5)
                + pcm_pair(0.5, 0.5, right_sign=-1))
        result = stereo_pcm(data, 2, RATE, start=10.0, window=1.0)
        self.assertEqual(result.window_count, 3)
        self.assertEqual([w.start for w in result.windows],
                         [10.0, 11.0, 12.0])
        self.assertEqual(result.windows[-1].end, 13.0)
        self.assertEqual(result.most_left_window, 0)
        self.assertEqual(result.most_right_window, 1)
        self.assertEqual(result.lowest_correlation_window, 2)
        self.assertEqual(result.negative_correlation_windows, 1)
        self.assertEqual(result.silent_windows, 0)

    def test_short_last_window_kept(self):
        result = stereo_pcm(pcm_pair(seconds=1.25), 2, RATE,
                            window=0.5)
        self.assertEqual(result.window_count, 3)
        self.assertAlmostEqual(result.windows[-1].duration, 0.25)
        self.assertAlmostEqual(result.duration, 1.25)

    def test_start_offset_and_partial_sample(self):
        result = stereo_pcm(pcm_pair(seconds=1.0) + b"\x00\x00",
                            2, RATE, start=10.0)
        self.assertEqual(result.start, 10.0)
        self.assertEqual(result.frames, RATE)
        self.assertEqual(result.windows[0].start, 10.0)

    def test_validation(self):
        with self.assertRaises(StereoError):
            stereo_pcm(b"", 2, RATE)
        with self.assertRaises(StereoError):
            stereo_pcm(pcm_silence(), 3, RATE)
        with self.assertRaises(StereoError):
            stereo_pcm(pcm_silence(), 2, 10)
        with self.assertRaises(StereoError):
            stereo_pcm(pcm_silence(), 2, RATE, window=0)
        with self.assertRaises(StereoError):
            stereo_pcm(pcm_silence(), 2, RATE, start=-1)

    def test_text_report_and_csv(self):
        result = stereo_pcm(pcm_pair(0.5, 0.25), 2, RATE)
        text = format_stereo_report(result)
        self.assertIn("balance: -6.02 dB", text)
        self.assertIn("phase correlation: +1.000", text)
        self.assertIn("mono fold-down", text)
        rows = list(csv.reader(io.StringIO(format_stereo_csv(result))))
        self.assertEqual(rows[0][:5], ["index", "start", "end",
                                       "duration", "frames"])
        self.assertEqual(len(rows), 1 + result.window_count)
        silent = stereo_pcm(pcm_silence(channels=1), 1, RATE)
        rows = list(csv.reader(io.StringIO(format_stereo_csv(silent))))
        # Mono/silence leaves the undefined fields empty.
        header = rows[0]
        self.assertEqual(rows[1][header.index("balance_db")], "")
        self.assertEqual(rows[1][header.index("correlation")], "")
        self.assertIn("digital silence",
                      format_stereo_report(silent))
        self.assertIn("mono", format_stereo_report(silent))


@unittest.skipUnless(FFMPEG, "ffmpeg required")
class MeasureTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_audio_is_honest_silence(self):
        result = measure_stereo(self.scene, sample_rate=RATE)
        self.assertTrue(result.silent)
        self.assertIsNone(result.output)
        self.assertEqual(result.duration, 2.0)
        self.assertIsNone(result.balance_db)
        self.assertIsNone(result.correlation)
        self.assertIsNone(result.to_dict()["audio"])
        self.assertEqual(result.window_count, 4)

    def test_fitted_stereo_audio_balance(self):
        # Right channel at half amplitude in the source file.
        tone = write_wav(self.dir / "tone.wav", seconds=2.0,
                         amplitude=16384, channels=2,
                         right_amplitude=8192)
        result = measure_stereo(self.scene, sample_rate=RATE,
                                audio=AudioTrack(tone))
        self.assertFalse(result.silent)
        self.assertAlmostEqual(result.balance_db, -6.02, delta=0.2)
        self.assertAlmostEqual(result.correlation, 1.0, delta=0.01)
        self.assertAlmostEqual(result.overall.pan_position, -1 / 3,
                               delta=0.02)

    def test_mono_source_duplicated_is_dual_mono(self):
        tone = write_wav(self.dir / "tone.wav", seconds=2.0,
                         amplitude=16384)
        result = measure_stereo(self.scene, sample_rate=RATE,
                                audio=AudioTrack(tone))
        self.assertTrue(result.overall.channels_identical)
        self.assertAlmostEqual(result.balance_db, 0.0, delta=0.01)

    def test_padded_tail_windows_silent(self):
        tone = write_wav(self.dir / "tone.wav", seconds=0.5,
                         amplitude=16384)
        result = measure_stereo(self.scene, sample_rate=RATE,
                                audio=AudioTrack(tone))
        self.assertGreaterEqual(result.silent_windows, 2)
        self.assertFalse(result.silent)

    def test_looped_audio_fills_the_window(self):
        tone = write_wav(self.dir / "tone.wav", seconds=0.5,
                         amplitude=16384)
        result = measure_stereo(
            self.scene, sample_rate=RATE,
            audio=AudioTrack(tone, loop=True))
        self.assertEqual(result.silent_windows, 0)

    def test_trim_window(self):
        result = measure_stereo(self.scene, start=1.0, duration=1.0,
                                sample_rate=RATE)
        self.assertEqual(result.start, 1.0)
        self.assertEqual(result.duration, 1.0)
        self.assertEqual(result.frames, RATE)
        self.assertEqual(result.windows[0].start, 1.0)

    def test_json_csv_and_txt_report_files(self):
        tone = write_wav(self.dir / "tone.wav")
        out = self.dir / "stereo.json"
        result = measure_stereo(self.scene, out, sample_rate=RATE,
                                audio=AudioTrack(tone))
        self.assertEqual(result.report_format, "json")
        self.assertEqual(result.size_bytes, out.stat().st_size)
        data = json.loads(out.read_text())
        self.assertTrue(data["ok"])
        self.assertEqual(data["output"], str(out))
        self.assertIn("correlation", data["overall"])
        self.assertIn("balance_db", data["overall"])
        self.assertEqual(len(data["windows"]), data["window_count"])
        csv_out = self.dir / "stereo.csv"
        result = measure_stereo(self.scene, csv_out,
                                sample_rate=RATE,
                                audio=AudioTrack(tone))
        self.assertEqual(result.report_format, "csv")
        rows = list(csv.reader(io.StringIO(csv_out.read_text())))
        self.assertEqual(len(rows), 1 + result.window_count)
        txt = self.dir / "stereo.txt"
        measure_stereo(self.scene, txt, sample_rate=RATE,
                       audio=AudioTrack(tone))
        self.assertIn("phase correlation", txt.read_text())

    def test_extension_and_overwrite_refusals(self):
        with self.assertRaises(StereoError):
            measure_stereo(self.scene, self.dir / "stereo.wav")
        tone = write_wav(self.dir / "tone.wav")
        source = self.dir / "source.json"
        source.write_bytes(tone.read_bytes())
        with self.assertRaises(StereoError):
            measure_stereo(self.scene, source,
                           audio=AudioTrack(source))
        folder = self.dir / "folder.csv"
        folder.mkdir()
        with self.assertRaises(StereoError):
            measure_stereo(self.scene, folder)

    def test_failure_keeps_previous_report(self):
        out = self.dir / "stereo.json"
        out.write_text("previous")
        broken = self.dir / "broken.wav"
        broken.write_bytes(b"not audio at all" * 10)
        with self.assertRaises(StereoError):
            measure_stereo(self.scene, out, audio=AudioTrack(broken))
        self.assertEqual(out.read_text(), "previous")
        leftovers = [p.name for p in self.dir.iterdir()
                     if ".tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_creates_parent_folders(self):
        out = self.dir / "deep" / "nested" / "stereo.csv"
        measure_stereo(self.scene, out, sample_rate=RATE)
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
                         amplitude=16384, channels=2,
                         right_amplitude=8192)
        code, stdout, _ = self.run_cli(
            ["stereo", str(self.scene), "--audio", str(tone),
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        self.assertIn("balance:", stdout)
        self.assertIn("phase correlation", stdout)
        report = self.dir / "stereo.csv"
        code, stdout, _ = self.run_cli(
            ["stereo", str(self.scene), "-o", str(report),
             "--json", "--sample-rate", str(RATE),
             "--window", "1"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["silent"])
        self.assertIsNone(data["overall"]["correlation"])
        self.assertEqual(data["window_count"], 2)
        self.assertTrue(report.is_file())

    def test_cli_errors_are_json_with_json_flag(self):
        code, stdout, _ = self.run_cli(
            ["stereo", str(self.scene), "-o",
             str(self.dir / "stereo.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, _, stderr = self.run_cli(
            ["stereo", str(self.scene), "--audio-volume", "0.5"])
        self.assertEqual(code, 1)
        self.assertIn("without --audio", stderr)
        code, _, stderr = self.run_cli(
            ["stereo", str(self.scene), "--window", "0"])
        self.assertEqual(code, 1)
        self.assertIn("window", stderr)
        code, _, stderr = self.run_cli(
            ["stereo", str(self.scene), "--channels", "3"])
        self.assertEqual(code, 1)
        self.assertIn("channels", stderr)

    def test_cli_refuses_scene_overwrite(self):
        code, _, stderr = self.run_cli(
            ["stereo", str(self.scene), "-o", str(self.scene)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)
        self.assertEqual(self.scene.read_text(), SCENE)

    def test_cli_hello_example(self):
        code, stdout, _ = self.run_cli(
            ["stereo", str(HELLO), "--json",
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["duration"], 3.0)
        self.assertTrue(data["silent"])
        self.assertEqual(data["window_count"], 6)


class MetaTests(unittest.TestCase):
    def test_version_and_exports(self):
        self.assertEqual(__version__, "0.30.0")
        self.assertEqual(REPORT_FORMATS, ("json", "csv", "txt"))
        self.assertEqual(STEREO_REPORT_FORMATS, REPORT_FORMATS)
        self.assertEqual(STEREO_SAMPLE_RATES, SAMPLE_RATES)
        self.assertIn(48000, SAMPLE_RATES)
        self.assertEqual(DEFAULT_WINDOW, 0.5)
        self.assertEqual(STEREO_DEFAULT_WINDOW, DEFAULT_WINDOW)
        self.assertEqual(STEREO_MAX_WINDOWS, MAX_WINDOWS)


if __name__ == "__main__":
    unittest.main()
