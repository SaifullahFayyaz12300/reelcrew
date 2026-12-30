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

from reelcrew import (LOUDNESS_REPORT_FORMATS, LOUDNESS_SAMPLE_RATES,
                      __version__)
from reelcrew.audio import AudioError, AudioTrack
from reelcrew.cli import main
from reelcrew.loudness import (REPORT_FORMATS, SAMPLE_RATES,
                               LoudnessError, build_loudness_command,
                               format_loudness_report,
                               infer_report_format, loudness_plan,
                               measure_loudness, measure_pcm)
from reelcrew.scene import parse_scene

SCENE = ('<section class="scene" data-width="160" data-height="90" '
         'data-fps="10" data-duration="2" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="2" '
         'data-x="0" data-y="35" data-w="40" data-h="20" '
         'data-color="#f2c14e"></div></section>')

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"
FFMPEG = shutil.which("ffmpeg")
RATE = 16000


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


def pcm_sine(amplitude=0.5, seconds=2.0, rate=RATE, channels=2,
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
        plan = loudness_plan(self.scene)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.channels, 2)
        self.assertEqual(plan.sample_rate, 48000)
        self.assertEqual(plan.silence_threshold_db, -60.0)
        self.assertIsNone(plan.target_lufs)
        self.assertIsNone(plan.audio)
        self.assertEqual(plan.samples, 96000)

    def test_trim_window(self):
        plan = loudness_plan(self.scene, start=0.5, duration=1.0)
        self.assertEqual((plan.start, plan.duration), (0.5, 1.0))
        plan = loudness_plan(self.scene, start=1.5)
        self.assertEqual(plan.duration, 0.5)

    def test_validation(self):
        bad = [dict(channels=3), dict(channels=0),
               dict(channels=True), dict(sample_rate=12345),
               dict(sample_rate="48000"),
               dict(silence_threshold_db=1),
               dict(silence_threshold_db=-121),
               dict(target_lufs=1), dict(target_lufs=-71),
               dict(target_lufs="loud"), dict(start=-1),
               dict(start=2), dict(start=3), dict(duration=0),
               dict(duration=-1), dict(start=1.5, duration=1.0),
               dict(start=float("nan")), dict(duration=float("inf"))]
        for kwargs in bad:
            with self.assertRaises(LoudnessError, msg=str(kwargs)):
                loudness_plan(self.scene, **kwargs)
        with self.assertRaises(LoudnessError):
            loudness_plan("not a scene")

    def test_audio_validated_against_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav")
            plan = loudness_plan(self.scene, duration=1.0,
                                 audio=AudioTrack(tone, fade_out=1.0))
            self.assertIsNotNone(plan.audio)
            with self.assertRaises(AudioError):
                loudness_plan(self.scene, duration=0.5,
                              audio=AudioTrack(tone, fade_out=1.0))

    def test_infer_report_format(self):
        self.assertEqual(infer_report_format("r.json"), "json")
        self.assertEqual(infer_report_format("r.TXT"), "txt")
        for name in ("r.wav", "r", "r.md"):
            with self.assertRaises(LoudnessError):
                infer_report_format(name)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silence_command(self):
        cmd = build_loudness_command(
            "ffmpeg", loudness_plan(self.scene, sample_rate=RATE))
        self.assertIn("anullsrc=channel_layout=stereo"
                      f":sample_rate={RATE}", cmd)
        self.assertEqual(cmd[-5:], ["-t", "2", "-f", "f32le", "-"])
        self.assertIn("f32le", cmd)
        self.assertIn(str(RATE), cmd)

    def test_fitted_audio_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav")
            plan = loudness_plan(
                self.scene, duration=1.0, channels=1,
                audio=AudioTrack(tone, volume=0.5, loop=True))
            cmd = build_loudness_command("ffmpeg", plan)
            self.assertIn("-stream_loop", cmd)
            self.assertIn(str(tone), cmd)
            joined = " ".join(cmd)
            self.assertIn("volume=0.5", joined)
            self.assertIn("apad=whole_dur=1", joined)


class MeasurePcmTests(unittest.TestCase):
    def test_full_scale_stereo_sine_is_about_zero_lufs(self):
        result = measure_pcm(pcm_sine(1.0), 2, RATE)
        self.assertAlmostEqual(result.integrated_lufs, 0.0, delta=0.5)
        self.assertAlmostEqual(result.momentary_max_lufs, 0.0,
                               delta=0.5)
        self.assertAlmostEqual(result.short_term_max_lufs, 0.0,
                               delta=0.5)
        self.assertAlmostEqual(result.peak_dbfs, 0.0, delta=0.01)
        self.assertAlmostEqual(result.rms_dbfs, -3.01, delta=0.05)
        self.assertAlmostEqual(result.crest_factor_db, 3.01,
                               delta=0.05)
        self.assertEqual(result.frames, 2 * RATE)
        self.assertEqual(result.duration, 2.0)
        self.assertFalse(result.silent)

    def test_quieter_and_mono_levels(self):
        quiet = measure_pcm(pcm_sine(0.1), 2, RATE)
        self.assertAlmostEqual(quiet.integrated_lufs, -20.0, delta=0.5)
        self.assertAlmostEqual(quiet.peak_dbfs, -20.0, delta=0.05)
        mono = measure_pcm(pcm_sine(1.0, channels=1), 1, RATE)
        # One channel instead of two: about 3 LU lower.
        self.assertAlmostEqual(mono.integrated_lufs, -3.0, delta=0.5)
        self.assertEqual([c.name for c in mono.channel_stats],
                         ["mono"])

    def test_silence_reports_none_not_a_fake_floor(self):
        result = measure_pcm(pcm_silence(2.0), 2, RATE,
                             target_lufs=-16)
        self.assertTrue(result.silent)
        self.assertIsNone(result.integrated_lufs)
        self.assertIsNone(result.momentary_max_lufs)
        self.assertIsNone(result.rms_dbfs)
        self.assertIsNone(result.peak_dbfs)
        self.assertIsNone(result.true_peak_dbfs)
        self.assertIsNone(result.crest_factor_db)
        self.assertIsNone(result.gain_to_target_db)
        self.assertEqual(result.silence_percent, 100.0)
        self.assertEqual(result.longest_silence_seconds, 2.0)
        self.assertEqual(result.leading_silence_seconds, 2.0)
        self.assertEqual(result.trailing_silence_seconds, 2.0)
        data = result.to_dict()
        self.assertIsNone(data["integrated_lufs"])
        json.dumps(data)  # must stay JSON-serialisable

    def test_padded_tail_silence_and_gating(self):
        data = pcm_sine(0.5, seconds=1.0) + pcm_silence(1.0)
        result = measure_pcm(data, 2, RATE)
        self.assertAlmostEqual(result.silence_percent, 50.0, delta=0.1)
        self.assertAlmostEqual(result.trailing_silence_seconds, 1.0,
                               delta=0.01)
        self.assertEqual(result.leading_silence_seconds, 0.0)
        # Gating keeps the silent half from dragging integrated
        # loudness far under the loud half's -6 LUFS.
        self.assertGreater(result.integrated_lufs, -8.0)
        self.assertAlmostEqual(result.momentary_max_lufs, -6.0,
                               delta=0.5)

    def test_leading_silence_and_short_gaps(self):
        data = pcm_silence(0.5) + pcm_sine(0.5, seconds=1.5)
        result = measure_pcm(data, 2, RATE)
        self.assertAlmostEqual(result.leading_silence_seconds, 0.5,
                               delta=0.01)
        self.assertAlmostEqual(result.silence_percent, 25.0, delta=0.1)
        # A 20 ms gap is under the 50 ms run minimum: not silence.
        gapped = (pcm_sine(0.5, seconds=1.0) + pcm_silence(0.02)
                  + pcm_sine(0.5, seconds=0.98))
        result = measure_pcm(gapped, 2, RATE)
        self.assertEqual(result.silence_percent, 0.0)
        self.assertEqual(result.longest_silence_seconds, 0.0)

    def test_zero_crossings_are_not_silence(self):
        result = measure_pcm(pcm_sine(0.5), 2, RATE)
        self.assertEqual(result.silence_percent, 0.0)

    def test_silence_threshold_is_configurable(self):
        data = pcm_sine(0.01, seconds=1.0)  # peak -40 dBFS
        self.assertEqual(
            measure_pcm(data, 2, RATE).silence_percent, 0.0)
        loud_threshold = measure_pcm(data, 2, RATE,
                                     silence_threshold_db=-30)
        self.assertEqual(loud_threshold.silence_percent, 100.0)

    def test_clipping_and_dc_offset(self):
        constant = struct.pack("<f", 1.0) * (2 * RATE)
        result = measure_pcm(constant, 2, RATE)
        self.assertEqual(result.clipped_samples, 2 * RATE)
        self.assertEqual(result.clipped_percent, 100.0)
        self.assertAlmostEqual(result.rms, 1.0)
        self.assertAlmostEqual(result.crest_factor_db, 0.0, delta=0.01)
        for channel in result.channel_stats:
            self.assertAlmostEqual(channel.dc_offset, 1.0)
        offset = measure_pcm(struct.pack("<f", 0.25) * RATE, 1, RATE)
        self.assertAlmostEqual(offset.channel_stats[0].dc_offset, 0.25)
        self.assertAlmostEqual(offset.rms, 0.25)
        self.assertEqual(offset.clipped_samples, 0)

    def test_per_channel_stats(self):
        frames = []
        for i in range(RATE):
            left = 0.5 * math.sin(2 * math.pi * 1000 * i / RATE)
            right = 0.25 * math.sin(2 * math.pi * 1000 * i / RATE)
            frames.append(struct.pack("<ff", left, right))
        result = measure_pcm(b"".join(frames), 2, RATE)
        left, right = result.channel_stats
        self.assertEqual((left.name, right.name), ("left", "right"))
        self.assertAlmostEqual(left.peak, 0.5, delta=0.01)
        self.assertAlmostEqual(right.peak, 0.25, delta=0.01)
        self.assertAlmostEqual(left.rms_dbfs - right.rms_dbfs, 6.02,
                               delta=0.05)

    def test_true_peak_can_exceed_sample_peak(self):
        # Alternating plateaus: interpolation between the middle
        # samples overshoots both of them.
        samples = [-0.9, 0.9, 0.9, -0.9] * (RATE // 4)
        data = b"".join(struct.pack("<f", s) for s in samples)
        result = measure_pcm(data, 1, RATE)
        self.assertAlmostEqual(result.peak, 0.9, delta=0.001)
        self.assertGreater(result.true_peak, result.peak)
        self.assertGreaterEqual(result.true_peak_dbfs,
                                result.peak_dbfs)

    def test_target_gain_and_projected_peak(self):
        result = measure_pcm(pcm_sine(0.1), 2, RATE, target_lufs=-16)
        self.assertAlmostEqual(result.gain_to_target_db, 4.0, delta=0.5)
        self.assertAlmostEqual(result.projected_true_peak_dbfs, -16.0,
                               delta=0.5)
        no_target = measure_pcm(pcm_sine(0.1), 2, RATE)
        self.assertIsNone(no_target.gain_to_target_db)
        self.assertIsNone(no_target.projected_true_peak_dbfs)

    def test_relative_gate_ignores_quiet_tail(self):
        data = pcm_sine(0.5, seconds=1.0) + pcm_sine(0.001,
                                                     seconds=1.0)
        result = measure_pcm(data, 2, RATE)
        self.assertGreater(result.integrated_lufs, -7.5)

    def test_partial_trailing_sample_ignored(self):
        result = measure_pcm(pcm_sine(0.5, seconds=1.0) + b"\x00\x00",
                             2, RATE)
        self.assertEqual(result.frames, RATE)

    def test_validation(self):
        with self.assertRaises(LoudnessError):
            measure_pcm(b"", 2, RATE)
        with self.assertRaises(LoudnessError):
            measure_pcm(pcm_sine(), 3, RATE)
        with self.assertRaises(LoudnessError):
            measure_pcm(pcm_sine(), 2, 10)
        with self.assertRaises(LoudnessError):
            measure_pcm(pcm_sine(), 2, RATE, silence_threshold_db=5)
        with self.assertRaises(LoudnessError):
            measure_pcm(pcm_sine(), 2, RATE, target_lufs=5)

    def test_text_report(self):
        result = measure_pcm(pcm_sine(0.5), 2, RATE, target_lufs=-14)
        text = format_loudness_report(result)
        self.assertIn("integrated loudness: -6.0 LUFS", text)
        self.assertIn("true peak (est):", text)
        self.assertIn("left:", text)
        self.assertIn("target -14 LUFS: gain", text)
        silent = format_loudness_report(
            measure_pcm(pcm_silence(1.0), 2, RATE))
        self.assertIn("-inf LUFS (silent)", silent)


@unittest.skipUnless(FFMPEG, "ffmpeg required")
class MeasureTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_silence_placeholder_no_report_file(self):
        result = measure_loudness(self.scene, sample_rate=RATE)
        self.assertTrue(result.silent)
        self.assertIsNone(result.output)
        self.assertIsNone(result.integrated_lufs)
        self.assertEqual(result.duration, 2.0)
        self.assertEqual(result.frames, 2 * RATE)
        self.assertEqual(result.silence_percent, 100.0)
        self.assertIsNone(result.to_dict()["audio"])

    def test_fitted_audio_padding_shows_as_silence(self):
        tone = write_wav(self.dir / "tone.wav", seconds=1.0,
                         amplitude=16384)
        result = measure_loudness(self.scene, sample_rate=RATE,
                                  channels=1, audio=AudioTrack(tone))
        self.assertFalse(result.silent)
        self.assertAlmostEqual(result.peak, 0.5, delta=0.02)
        self.assertAlmostEqual(result.silence_percent, 50.0, delta=2.0)
        self.assertAlmostEqual(result.trailing_silence_seconds, 1.0,
                               delta=0.05)
        self.assertIsNotNone(result.integrated_lufs)

    def test_volume_and_loop(self):
        tone = write_wav(self.dir / "tone.wav", seconds=0.5,
                         amplitude=16384)
        quiet = measure_loudness(
            self.scene, sample_rate=RATE, channels=1,
            audio=AudioTrack(tone, volume=0.5))
        self.assertAlmostEqual(quiet.peak, 0.25, delta=0.02)
        looped = measure_loudness(
            self.scene, sample_rate=RATE, channels=1,
            audio=AudioTrack(tone, loop=True))
        self.assertEqual(looped.silence_percent, 0.0)
        self.assertGreater(looped.integrated_lufs,
                           quiet.integrated_lufs)

    def test_trim_window(self):
        tone = write_wav(self.dir / "tone.wav", seconds=1.0)
        result = measure_loudness(self.scene, start=1.0,
                                  sample_rate=RATE,
                                  audio=AudioTrack(tone))
        # The tone ended at 1s; the second half is padded silence
        # (audio is fitted to the window, so this measures the
        # window's own fitting -- tone from its start).
        self.assertEqual(result.start, 1.0)
        self.assertEqual(result.duration, 1.0)
        self.assertFalse(result.silent)

    def test_json_and_txt_report_files(self):
        tone = write_wav(self.dir / "tone.wav")
        out = self.dir / "report.json"
        result = measure_loudness(self.scene, out, sample_rate=RATE,
                                  audio=AudioTrack(tone),
                                  target_lufs=-16)
        self.assertEqual(result.report_format, "json")
        self.assertEqual(result.size_bytes, out.stat().st_size)
        data = json.loads(out.read_text())
        self.assertTrue(data["ok"])
        self.assertEqual(data["output"], str(out))
        self.assertIsNotNone(data["integrated_lufs"])
        self.assertEqual(len(data["channel_stats"]), 2)
        txt = self.dir / "report.txt"
        measure_loudness(self.scene, txt, sample_rate=RATE,
                         audio=AudioTrack(tone))
        self.assertIn("integrated loudness:", txt.read_text())

    def test_extension_and_overwrite_refusals(self):
        with self.assertRaises(LoudnessError):
            measure_loudness(self.scene, self.dir / "report.wav")
        tone = write_wav(self.dir / "tone.wav")
        # A .json path that is the source audio file itself.
        source = self.dir / "source.json"
        source.write_bytes(tone.read_bytes())
        with self.assertRaises(LoudnessError):
            measure_loudness(self.scene, source,
                             audio=AudioTrack(source))
        folder = self.dir / "folder.json"
        folder.mkdir()
        with self.assertRaises(LoudnessError):
            measure_loudness(self.scene, folder)

    def test_failure_keeps_previous_report(self):
        out = self.dir / "report.json"
        out.write_text("previous")
        broken = self.dir / "broken.wav"
        broken.write_bytes(b"not audio at all" * 10)
        with self.assertRaises(LoudnessError):
            measure_loudness(self.scene, out,
                             audio=AudioTrack(broken))
        self.assertEqual(out.read_text(), "previous")
        leftovers = [p.name for p in self.dir.iterdir()
                     if ".tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_creates_parent_folders(self):
        out = self.dir / "deep" / "nested" / "report.txt"
        measure_loudness(self.scene, out, sample_rate=RATE)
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
            ["loudness", str(self.scene), "--audio", str(tone),
             "--sample-rate", str(RATE), "--target", "-16"])
        self.assertEqual(code, 0)
        self.assertIn("integrated loudness:", stdout)
        self.assertIn("target -16 LUFS: gain", stdout)
        report = self.dir / "report.json"
        code, stdout, _ = self.run_cli(
            ["loudness", str(self.scene), "-o", str(report),
             "--json", "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["silent"])
        self.assertIsNone(data["integrated_lufs"])
        self.assertTrue(report.is_file())

    def test_cli_errors_are_json_with_json_flag(self):
        code, stdout, _ = self.run_cli(
            ["loudness", str(self.scene), "-o",
             str(self.dir / "report.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, _, stderr = self.run_cli(
            ["loudness", str(self.scene), "--audio-volume", "0.5"])
        self.assertEqual(code, 1)
        self.assertIn("without --audio", stderr)
        code, _, stderr = self.run_cli(
            ["loudness", str(self.scene), "--channels", "3"])
        self.assertEqual(code, 1)
        self.assertIn("channels", stderr)

    def test_cli_refuses_scene_overwrite(self):
        code, _, stderr = self.run_cli(
            ["loudness", str(self.scene), "-o", str(self.scene)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)
        self.assertEqual(self.scene.read_text(), SCENE)

    def test_cli_hello_example(self):
        code, stdout, _ = self.run_cli(
            ["loudness", str(HELLO), "--json",
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["duration"], 3.0)
        self.assertTrue(data["silent"])


class MetaTests(unittest.TestCase):
    def test_version_and_exports(self):
        self.assertEqual(__version__, "0.35.0")
        self.assertEqual(REPORT_FORMATS, ("json", "txt"))
        self.assertEqual(LOUDNESS_REPORT_FORMATS, REPORT_FORMATS)
        self.assertEqual(LOUDNESS_SAMPLE_RATES, SAMPLE_RATES)
        self.assertIn(48000, SAMPLE_RATES)


if __name__ == "__main__":
    unittest.main()
