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

from reelcrew import (DEFAULT_TARGET_LUFS,
                      DEFAULT_TRUE_PEAK_CEILING_DB, NORMALIZE_FORMATS,
                      NORMALIZE_SAMPLE_RATES, __version__)
from reelcrew.audio import AudioError, AudioTrack
from reelcrew.cli import main
from reelcrew.loudness import measure_loudness
from reelcrew.normalize import (FORMATS, SAMPLE_RATES, NormalizeError,
                                build_normalize_command,
                                export_normalized, gain_for_target,
                                normalize_plan)
from reelcrew.scene import parse_scene

SCENE = ('<section class="scene" data-width="160" data-height="90" '
         'data-fps="10" data-duration="2" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="2" '
         'data-x="0" data-y="35" data-w="40" data-h="20" '
         'data-color="#f2c14e"></div></section>')

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"
FFMPEG = shutil.which("ffmpeg")
RATE = 16000


def write_wav(path, seconds=2.0, rate=8000, amplitude=2000,
              channels=1):
    """A small real WAV file (quiet sine tone) for audio tests."""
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


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults(self):
        plan = normalize_plan(self.scene)
        self.assertEqual(plan.format, "wav")
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.sample_rate, 48000)
        self.assertEqual(plan.channels, 2)
        self.assertEqual(plan.bit_depth, 16)
        self.assertIsNone(plan.bitrate)
        self.assertEqual(plan.target_lufs, -14.0)
        self.assertEqual(plan.true_peak_ceiling_db, -1.0)
        self.assertIsNone(plan.audio)
        self.assertEqual(plan.samples, 96000)
        self.assertEqual(plan.codec, "pcm_s16le")

    def test_format_specific_defaults(self):
        plan = normalize_plan(self.scene, format="mp3")
        self.assertEqual(plan.bitrate, 192)
        self.assertIsNone(plan.bit_depth)
        self.assertEqual(plan.codec, "libmp3lame")
        plan = normalize_plan(self.scene, format="flac", bit_depth=24,
                              target_lufs=-16,
                              true_peak_ceiling_db=-2)
        self.assertEqual(plan.bit_depth, 24)
        self.assertEqual(plan.target_lufs, -16.0)
        self.assertEqual(plan.true_peak_ceiling_db, -2.0)

    def test_trim_window(self):
        plan = normalize_plan(self.scene, start=0.5, duration=1.0)
        self.assertEqual((plan.start, plan.duration), (0.5, 1.0))
        plan = normalize_plan(self.scene, start=1.5)
        self.assertEqual(plan.duration, 0.5)

    def test_validation(self):
        bad = [dict(format="ogg"), dict(format=None),
               dict(channels=3), dict(channels=0),
               dict(channels=True), dict(sample_rate=12345),
               dict(sample_rate=11025), dict(sample_rate="48000"),
               dict(bit_depth=8), dict(bitrate=192),
               dict(format="mp3", bit_depth=16),
               dict(format="mp3", bitrate=16),
               dict(format="mp3", sample_rate=96000),
               dict(title="  "), dict(start=-1), dict(start=2),
               dict(duration=0), dict(duration=-1),
               dict(start=1.5, duration=1.0),
               dict(start=float("nan")), dict(duration=float("inf")),
               dict(target_lufs=1), dict(target_lufs=-71),
               dict(target_lufs="loud"), dict(target_lufs=True),
               dict(target_lufs=float("nan")),
               dict(true_peak_ceiling_db=0.5),
               dict(true_peak_ceiling_db=-21),
               dict(true_peak_ceiling_db="high"),
               dict(true_peak_ceiling_db=float("inf"))]
        for kwargs in bad:
            with self.assertRaises(NormalizeError, msg=str(kwargs)):
                normalize_plan(self.scene, **kwargs)
        with self.assertRaises(NormalizeError):
            normalize_plan("not a scene")

    def test_target_and_ceiling_edges_are_allowed(self):
        plan = normalize_plan(self.scene, target_lufs=0,
                              true_peak_ceiling_db=0)
        self.assertEqual(plan.target_lufs, 0.0)
        plan = normalize_plan(self.scene, target_lufs=-70,
                              true_peak_ceiling_db=-20)
        self.assertEqual(plan.true_peak_ceiling_db, -20.0)

    def test_audio_validated_against_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav")
            plan = normalize_plan(self.scene, duration=1.0,
                                  audio=AudioTrack(tone, fade_out=1.0))
            self.assertIsNotNone(plan.audio)
            with self.assertRaises(AudioError):
                normalize_plan(self.scene, duration=0.5,
                               audio=AudioTrack(tone, fade_out=1.0))


class GainTests(unittest.TestCase):
    def test_uncapped_gain_hits_target(self):
        gain, capped = gain_for_target(-28.0, -20.0, -14.0, -1.0)
        self.assertEqual(gain, 14.0)
        self.assertFalse(capped)

    def test_quieter_target_turns_down(self):
        gain, capped = gain_for_target(-10.0, -3.0, -16.0, -1.0)
        self.assertEqual(gain, -6.0)
        self.assertFalse(capped)

    def test_ceiling_caps_the_gain(self):
        # Wants +14 dB, peaks allow only +5 dB to the ceiling.
        gain, capped = gain_for_target(-28.0, -6.0, -14.0, -1.0)
        self.assertEqual(gain, 5.0)
        self.assertTrue(capped)

    def test_peaks_already_over_ceiling_are_pulled_down(self):
        # Peaks over the ceiling and the target wants it
        # louder: the ceiling wins, gain is negative.
        gain, capped = gain_for_target(-20.0, -0.5, -14.0, -1.0)
        self.assertEqual(gain, -0.5)
        self.assertTrue(capped)
        # Even a turn-down to the target is deepened when it
        # would still leave peaks over the ceiling.
        gain, capped = gain_for_target(-13.0, 0.5, -14.0, -1.0)
        self.assertEqual(gain, -1.5)
        self.assertTrue(capped)
        # But turning down past the ceiling for the target's
        # sake is the target speaking, not a cap.
        gain, capped = gain_for_target(-10.0, -0.5, -14.0, -1.0)
        self.assertEqual(gain, -4.0)
        self.assertFalse(capped)

    def test_exactly_at_ceiling_is_not_capped(self):
        gain, capped = gain_for_target(-20.0, -7.0, -14.0, -1.0)
        self.assertEqual(gain, 6.0)
        self.assertFalse(capped)

    def test_silence_gets_no_gain(self):
        self.assertEqual(gain_for_target(None, None, -14.0, -1.0),
                         (0.0, False))

    def test_no_peak_means_no_cap(self):
        gain, capped = gain_for_target(-28.0, None, -14.0, -1.0)
        self.assertEqual((gain, capped), (14.0, False))

    def test_validation(self):
        for args in [(-28.0, -6.0, 1.0, -1.0),
                     (-28.0, -6.0, -14.0, 1.0),
                     ("loud", -6.0, -14.0, -1.0),
                     (-28.0, "peak", -14.0, -1.0),
                     (float("nan"), -6.0, -14.0, -1.0)]:
            with self.assertRaises(NormalizeError, msg=str(args)):
                gain_for_target(*args)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silence_command(self):
        plan = normalize_plan(self.scene, sample_rate=RATE)
        cmd = build_normalize_command("ffmpeg", plan, 0.0, "out.wav")
        self.assertIn("anullsrc=channel_layout=stereo"
                      f":sample_rate={RATE}", cmd)
        self.assertIn("volume=0dB", cmd)
        self.assertEqual(cmd[-5:], ["-t", "2", "-f", "wav", "out.wav"])

    def test_fitted_audio_command_applies_gain_after_fitting(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav")
            plan = normalize_plan(
                self.scene, duration=1.0, channels=1,
                audio=AudioTrack(tone, volume=0.5, loop=True))
            cmd = build_normalize_command("ffmpeg", plan, -3.25,
                                          "out.wav")
            self.assertIn("-stream_loop", cmd)
            self.assertIn(str(tone), cmd)
            joined = " ".join(cmd)
            self.assertIn("volume=0.5", joined)
            # The normalize gain comes after the fitted volume.
            self.assertLess(joined.index("volume=0.5"),
                            joined.index("volume=-3.25dB"))

    def test_flac_and_mp3_command_bits(self):
        plan = normalize_plan(self.scene, format="flac", bit_depth=24,
                              title="Main Theme")
        cmd = build_normalize_command("ffmpeg", plan, 2.0, "out.flac")
        self.assertIn("flac", cmd)
        self.assertIn("s32", cmd)
        self.assertIn("title=Main Theme", cmd)
        plan = normalize_plan(self.scene, format="mp3", bitrate=128)
        cmd = build_normalize_command("ffmpeg", plan, 2.0, "out.mp3")
        self.assertIn("libmp3lame", cmd)
        self.assertIn("128k", cmd)

    def test_bad_gain_rejected(self):
        plan = normalize_plan(self.scene)
        with self.assertRaises(NormalizeError):
            build_normalize_command("ffmpeg", plan, "loud", "out.wav")


@unittest.skipUnless(FFMPEG, "ffmpeg required")
class ExportTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def remeasure(self, path):
        return measure_loudness(self.scene, sample_rate=RATE,
                                audio=AudioTrack(path))

    def test_quiet_track_lands_on_target(self):
        tone = write_wav(self.dir / "tone.wav", amplitude=2000)
        out = self.dir / "out.wav"
        result = export_normalized(self.scene, out,
                                   audio=AudioTrack(tone),
                                   sample_rate=RATE)
        self.assertTrue(out.is_file())
        self.assertEqual(result.format, "wav")
        self.assertEqual(result.target_lufs, -14.0)
        self.assertLess(result.measured_lufs_before, -20.0)
        self.assertAlmostEqual(result.estimated_lufs_after, -14.0,
                               delta=0.01)
        self.assertGreater(result.applied_gain_db, 0.0)
        self.assertFalse(result.gain_capped)
        self.assertFalse(result.silent)
        self.assertEqual(result.size_bytes, out.stat().st_size)
        # The encoded file itself measures at the target.
        again = self.remeasure(out)
        self.assertAlmostEqual(again.integrated_lufs, -14.0,
                               delta=0.5)
        self.assertLessEqual(again.true_peak_dbfs, -0.9)

    def test_ceiling_caps_a_peaky_track(self):
        tone = write_wav(self.dir / "tone.wav", amplitude=16384)
        out = self.dir / "out.wav"
        result = export_normalized(self.scene, out,
                                   audio=AudioTrack(tone),
                                   sample_rate=RATE, target_lufs=0.0)
        self.assertTrue(result.gain_capped)
        self.assertAlmostEqual(
            result.estimated_true_peak_after_dbfs, -1.0, delta=0.01)
        self.assertLess(result.estimated_lufs_after, 0.0)
        again = self.remeasure(out)
        self.assertLessEqual(again.true_peak_dbfs, -0.8)
        self.assertAlmostEqual(again.integrated_lufs,
                               result.estimated_lufs_after, delta=0.5)

    def test_custom_target_and_ceiling(self):
        tone = write_wav(self.dir / "tone.wav", amplitude=2000)
        result = export_normalized(self.scene, self.dir / "out.wav",
                                   audio=AudioTrack(tone),
                                   sample_rate=RATE, target_lufs=-23.0,
                                   true_peak_ceiling_db=-3.0)
        self.assertAlmostEqual(result.estimated_lufs_after, -23.0,
                               delta=0.01)
        self.assertLessEqual(result.estimated_true_peak_after_dbfs,
                             -3.0)

    def test_silence_placeholder_unchanged(self):
        out = self.dir / "silence.wav"
        result = export_normalized(self.scene, out, sample_rate=RATE)
        self.assertTrue(result.silent)
        self.assertEqual(result.applied_gain_db, 0.0)
        self.assertFalse(result.gain_capped)
        self.assertIsNone(result.measured_lufs_before)
        self.assertIsNone(result.estimated_lufs_after)
        self.assertIsNone(result.to_dict()["audio"])
        again = self.remeasure(out)
        self.assertTrue(again.silent)
        self.assertEqual(again.duration, 2.0)

    def test_flac_and_mp3_exports(self):
        tone = write_wav(self.dir / "tone.wav", amplitude=2000)
        flac = export_normalized(self.scene, self.dir / "out.flac",
                                 audio=AudioTrack(tone),
                                 sample_rate=RATE, bit_depth=24)
        self.assertEqual(flac.codec, "flac")
        self.assertGreater(flac.size_bytes, 0)
        mp3 = export_normalized(self.scene, self.dir / "out.mp3",
                                audio=AudioTrack(tone),
                                sample_rate=RATE, bitrate=128)
        self.assertEqual(mp3.codec, "libmp3lame")
        self.assertEqual(mp3.bitrate, 128)
        self.assertGreater(mp3.size_bytes, 0)

    def test_trim_window_and_fades(self):
        tone = write_wav(self.dir / "tone.wav", amplitude=2000)
        result = export_normalized(
            self.scene, self.dir / "out.wav", start=0.5,
            duration=1.0, sample_rate=RATE,
            audio=AudioTrack(tone, fade_in=0.1, fade_out=0.1))
        self.assertEqual((result.start, result.duration), (0.5, 1.0))
        self.assertAlmostEqual(result.estimated_lufs_after, -14.0,
                               delta=0.01)

    def test_extension_and_overwrite_refusals(self):
        with self.assertRaises(NormalizeError):
            export_normalized(self.scene, self.dir / "out.ogg")
        tone = write_wav(self.dir / "tone.wav")
        with self.assertRaises(NormalizeError):
            export_normalized(self.scene, self.dir / "out.wav",
                              format="mp3", audio=AudioTrack(tone))
        # The output may not be the source audio file itself.
        with self.assertRaises(NormalizeError):
            export_normalized(self.scene, tone,
                              audio=AudioTrack(tone))
        folder = self.dir / "folder.wav"
        folder.mkdir()
        with self.assertRaises(NormalizeError):
            export_normalized(self.scene, folder)

    def test_failure_keeps_previous_output(self):
        out = self.dir / "out.wav"
        out.write_bytes(b"previous")
        broken = self.dir / "broken.wav"
        broken.write_bytes(b"not audio at all" * 10)
        with self.assertRaises(NormalizeError):
            export_normalized(self.scene, out, sample_rate=RATE,
                              audio=AudioTrack(broken))
        self.assertEqual(out.read_bytes(), b"previous")
        leftovers = [p.name for p in self.dir.iterdir()
                     if ".tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_creates_parent_folders(self):
        out = self.dir / "deep" / "nested" / "out.wav"
        export_normalized(self.scene, out, sample_rate=RATE)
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
        tone = write_wav(self.dir / "tone.wav", amplitude=2000)
        out = self.dir / "out.wav"
        code, stdout, _ = self.run_cli(
            ["normalize", str(self.scene), "-o", str(out),
             "--audio", str(tone), "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        self.assertIn("normalized soundtrack", stdout)
        self.assertIn("capped no", stdout)
        self.assertTrue(out.is_file())
        code, stdout, _ = self.run_cli(
            ["normalize", str(self.scene), "-o", str(out),
             "--audio", str(tone), "--sample-rate", str(RATE),
             "--target", "-16", "--ceiling", "-2", "--json"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["target_lufs"], -16.0)
        self.assertEqual(data["true_peak_ceiling_db"], -2.0)
        self.assertAlmostEqual(data["estimated_lufs_after"], -16.0,
                               delta=0.01)
        self.assertFalse(data["gain_capped"])
        self.assertIsNotNone(data["measured_lufs_before"])

    def test_cli_capped_and_silence(self):
        tone = write_wav(self.dir / "tone.wav", amplitude=16384)
        code, stdout, _ = self.run_cli(
            ["normalize", str(self.scene), "-o",
             str(self.dir / "cap.wav"), "--audio", str(tone),
             "--sample-rate", str(RATE), "--target", "0"])
        self.assertEqual(code, 0)
        self.assertIn("capped yes", stdout)
        code, stdout, _ = self.run_cli(
            ["normalize", str(self.scene), "-o",
             str(self.dir / "sil.wav"), "--sample-rate", str(RATE),
             "--json"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["silent"])
        self.assertIsNone(data["measured_lufs_before"])
        self.assertEqual(data["applied_gain_db"], 0.0)

    def test_cli_errors_are_json_with_json_flag(self):
        code, stdout, _ = self.run_cli(
            ["normalize", str(self.scene), "-o",
             str(self.dir / "out.ogg"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, _, stderr = self.run_cli(
            ["normalize", str(self.scene), "-o",
             str(self.dir / "out.wav"), "--audio-volume", "0.5"])
        self.assertEqual(code, 1)
        self.assertIn("without --audio", stderr)
        code, _, stderr = self.run_cli(
            ["normalize", str(self.scene), "-o",
             str(self.dir / "out.wav"), "--target", "3"])
        self.assertEqual(code, 1)
        self.assertIn("target", stderr)
        code, _, stderr = self.run_cli(
            ["normalize", str(self.scene), "-o",
             str(self.dir / "out.wav"),
             "--true-peak-ceiling", "1"])
        self.assertEqual(code, 1)
        self.assertIn("true-peak-ceiling", stderr)

    def test_cli_refuses_scene_and_source_overwrite(self):
        code, _, stderr = self.run_cli(
            ["normalize", str(self.scene), "-o", str(self.scene)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)
        self.assertEqual(self.scene.read_text(), SCENE)
        tone = write_wav(self.dir / "tone.wav")
        before = tone.read_bytes()
        code, _, stderr = self.run_cli(
            ["normalize", str(self.scene), "-o", str(tone),
             "--audio", str(tone)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the source audio", stderr)
        self.assertEqual(tone.read_bytes(), before)

    def test_cli_hello_example(self):
        out = self.dir / "hello.wav"
        code, stdout, _ = self.run_cli(
            ["normalize", str(HELLO), "-o", str(out), "--json",
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["duration"], 3.0)
        self.assertTrue(data["silent"])
        self.assertTrue(out.is_file())


class MetaTests(unittest.TestCase):
    def test_version_and_exports(self):
        self.assertEqual(__version__, "0.24.0")
        self.assertEqual(FORMATS, ("wav", "flac", "mp3"))
        self.assertEqual(NORMALIZE_FORMATS, FORMATS)
        self.assertEqual(NORMALIZE_SAMPLE_RATES, SAMPLE_RATES)
        self.assertIn(48000, SAMPLE_RATES)
        self.assertEqual(DEFAULT_TARGET_LUFS, -14.0)
        self.assertEqual(DEFAULT_TRUE_PEAK_CEILING_DB, -1.0)


if __name__ == "__main__":
    unittest.main()
