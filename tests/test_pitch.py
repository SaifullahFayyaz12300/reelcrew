import contextlib
import csv
import io
import json
import math
import random
import shutil
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from reelcrew import (PITCH_DEFAULT_MAX_FREQUENCY,
                      PITCH_DEFAULT_MIN_FREQUENCY,
                      PITCH_DEFAULT_WINDOW, PITCH_MAX_WINDOWS,
                      PITCH_MIN_CONFIDENCE, PITCH_NOTE_NAMES,
                      PITCH_REPORT_FORMATS, PITCH_SAMPLE_RATES,
                      PITCH_VOICED_THRESHOLD_DBFS, __version__)
from reelcrew.audio import AudioError, AudioTrack
from reelcrew.cli import main
from reelcrew.pitch import (DEFAULT_MAX_FREQUENCY,
                            DEFAULT_MIN_FREQUENCY, DEFAULT_WINDOW,
                            MAX_WINDOWS, MIN_CONFIDENCE, NOTE_NAMES,
                            REPORT_FORMATS, SAMPLE_RATES,
                            VOICED_THRESHOLD_DBFS, PitchError,
                            build_pitch_command,
                            format_pitch_csv, format_pitch_report,
                            infer_pitch_format, measure_pitch,
                            note_for_frequency, pitch_pcm,
                            pitch_plan, pitch_verdict)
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


def write_stereo_wav(path, left, right, rate=48000):
    """A small real stereo WAV from int16 sample values."""
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"".join(struct.pack("<hh", l, r)
                                 for l, r in zip(left, right)))
    return path


def pcm_stereo(left, right):
    return b"".join(struct.pack("<ff", l, r)
                    for l, r in zip(left, right))


def pcm_mono(values):
    return b"".join(struct.pack("<f", v) for v in values)


def tone(freq, rate=48000, seconds=1.0, amp=0.5):
    return [amp * math.sin(2 * math.pi * freq * i / rate)
            for i in range(int(rate * seconds))]


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults(self):
        plan = pitch_plan(self.scene)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.channels, 2)
        self.assertEqual(plan.sample_rate, 48000)
        self.assertEqual(plan.window, 0.05)
        self.assertEqual(plan.min_frequency, 50.0)
        self.assertEqual(plan.max_frequency, 1000.0)
        self.assertIsNone(plan.audio)
        self.assertEqual(plan.samples, 96000)
        self.assertEqual(plan.window_frames, 2400)
        self.assertEqual(plan.window_count, 40)

    def test_trim_window(self):
        plan = pitch_plan(self.scene, start=0.5, duration=1.0,
                          window=0.25)
        self.assertEqual((plan.start, plan.duration), (0.5, 1.0))
        self.assertEqual(plan.samples, 48000)
        self.assertEqual(plan.window_count, 4)
        self.assertEqual(pitch_plan(self.scene, start=1.5).duration,
                         0.5)

    def test_validation(self):
        bad = [dict(channels=3), dict(channels=True),
               dict(sample_rate=12345), dict(sample_rate="48000"),
               dict(start=-1), dict(start=2), dict(duration=0),
               dict(start=1.5, duration=1.0),
               dict(start=float("nan")), dict(window=0),
               dict(window=-0.1), dict(window=float("inf")),
               dict(window="0.05"), dict(window=1e-9),
               # Too short to hold two periods of 50 Hz.
               dict(window=0.01),
               dict(min_frequency=10), dict(min_frequency="50"),
               dict(min_frequency=500, max_frequency=500),
               dict(min_frequency=600, max_frequency=500),
               dict(max_frequency=6000),
               dict(max_frequency=float("nan")),
               # Too high for an 8000 Hz scan.
               dict(sample_rate=8000, max_frequency=3000)]
        for kwargs in bad:
            with self.assertRaises(PitchError, msg=str(kwargs)):
                pitch_plan(self.scene, **kwargs)
        with self.assertRaises(PitchError):
            pitch_plan("not a scene")

    def test_million_window_refusal(self):
        long_scene = parse_scene(SCENE.replace(
            'data-duration="2"', 'data-duration="600"').replace(
            'data-end="2"', 'data-end="600"'))
        with self.assertRaises(PitchError):
            pitch_plan(long_scene, window=0.0005,
                       min_frequency=4000, max_frequency=5000)

    def test_audio_validated_against_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "tone.wav", [0] * 8000)
            plan = pitch_plan(self.scene, duration=1.0,
                              audio=AudioTrack(wav, fade_out=1.0))
            self.assertIsNotNone(plan.audio)
            with self.assertRaises(AudioError):
                pitch_plan(self.scene, duration=0.5,
                           audio=AudioTrack(wav, fade_out=1.0))

    def test_infer_pitch_format(self):
        self.assertEqual(infer_pitch_format("r.json"), "json")
        self.assertEqual(infer_pitch_format("r.CSV"), "csv")
        self.assertEqual(infer_pitch_format("r.txt"), "txt")
        for name in ("r.wav", "r", "r.md"):
            with self.assertRaises(PitchError):
                infer_pitch_format(name)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silence_command(self):
        cmd = build_pitch_command(
            "ffmpeg", pitch_plan(self.scene, sample_rate=RATE))
        self.assertIn("anullsrc=channel_layout=stereo"
                      f":sample_rate={RATE}", cmd)
        self.assertEqual(cmd[-5:], ["-t", "2", "-f", "f32le", "-"])

    def test_fitted_audio_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "tone.wav", [0] * 8000)
            plan = pitch_plan(
                self.scene, duration=1.0, channels=1,
                audio=AudioTrack(wav, volume=0.5, loop=True))
            cmd = build_pitch_command("ffmpeg", plan)
            self.assertIn("-stream_loop", cmd)
            self.assertIn(str(wav), cmd)
            joined = " ".join(cmd)
            self.assertIn("volume=0.5", joined)
            self.assertIn("apad=whole_dur=1", joined)


class PitchPcmTests(unittest.TestCase):
    def scan(self, values, rate=48000, **kwargs):
        return pitch_pcm(pcm_mono(values), 1, rate, **kwargs)

    def test_known_tones_across_the_range(self):
        # Low tones must not be read at the shortest lag or
        # an octave off; every tone names its nearest note.
        cases = [(55.0, "A1"), (82.41, "E2"), (110.0, "A2"),
                 (220.0, "A3"), (261.63, "C4"), (440.0, "A4"),
                 (880.0, "A5")]
        for freq, note in cases:
            result = self.scan(tone(freq))
            self.assertAlmostEqual(result.median_pitch_hz, freq,
                                   delta=freq * 0.01, msg=str(freq))
            self.assertEqual(result.note, note, msg=str(freq))
            self.assertEqual(result.voiced_window_percent, 100.0)
            self.assertGreater(result.confidence, 0.9)
            self.assertEqual(result.verdict, "steady-pitch")
            self.assertEqual(result.overall.windows, 20)

    def test_440_statistics(self):
        result = self.scan(tone(440.0))
        overall = result.overall
        self.assertAlmostEqual(overall.mean_pitch_hz, 440.0,
                               delta=4.4)
        self.assertLessEqual(overall.min_pitch_hz,
                             overall.median_pitch_hz)
        self.assertLessEqual(overall.median_pitch_hz,
                             overall.max_pitch_hz)
        self.assertLess(overall.pitch_range_semitones, 0.1)
        self.assertEqual(overall.midi_note, 69)
        self.assertAlmostEqual(overall.cents_from_note, 0.0,
                               delta=5.0)
        self.assertAlmostEqual(overall.peak, 0.5, delta=0.01)
        self.assertAlmostEqual(overall.rms, 0.5 / math.sqrt(2),
                               delta=0.01)
        self.assertEqual(overall.voiced_windows, 20)
        self.assertEqual(overall.unvoiced_windows, 0)
        self.assertLessEqual(overall.min_confidence,
                             overall.median_confidence)
        self.assertLessEqual(overall.median_confidence,
                             overall.max_confidence)

    def test_harmonic_rich_tones_keep_the_fundamental(self):
        saw = [0.4 * (2 * ((110 * i / 48000) % 1) - 1)
               for i in range(48000)]
        self.assertAlmostEqual(self.scan(saw).median_pitch_hz,
                               110.0, delta=2.0)
        square = [0.4 if (110 * i / 48000) % 1 < 0.5 else -0.4
                  for i in range(48000)]
        self.assertAlmostEqual(self.scan(square).median_pitch_hz,
                               110.0, delta=2.0)
        # A strong second harmonic does not halve the period.
        rich = [a + b for a, b in zip(tone(220.0),
                                      tone(440.0, amp=0.4))]
        self.assertAlmostEqual(self.scan(rich).median_pitch_hz,
                               220.0, delta=3.0)

    def test_two_notes_min_max_median(self):
        result = self.scan(tone(440.0, seconds=0.5)
                           + tone(880.0, seconds=0.5))
        self.assertAlmostEqual(result.min_pitch_hz, 440.0,
                               delta=5.0)
        self.assertAlmostEqual(result.max_pitch_hz, 880.0,
                               delta=9.0)
        self.assertAlmostEqual(result.overall.pitch_range_semitones,
                               12.0, delta=0.2)
        self.assertEqual(result.voiced_window_percent, 100.0)
        self.assertEqual(result.verdict, "varying-pitch")

    def test_tone_then_silence_voiced_share(self):
        result = self.scan(tone(440.0, seconds=0.5)
                           + [0.0] * 24000)
        self.assertEqual(result.voiced_window_percent, 50.0)
        self.assertAlmostEqual(result.median_pitch_hz, 440.0,
                               delta=5.0)
        self.assertEqual(result.verdict, "intermittent-pitch")
        sparse = self.scan(tone(440.0, seconds=0.1)
                           + [0.0] * 43200)
        self.assertEqual(sparse.voiced_window_percent, 10.0)
        self.assertEqual(sparse.verdict, "sparse-pitch")

    def test_silence_dc_noise_and_quiet_are_unvoiced(self):
        silence = self.scan([0.0] * 48000)
        self.assertTrue(silence.silent)
        self.assertEqual(silence.verdict, "silence")
        self.assertIsNone(silence.median_pitch_hz)
        self.assertIsNone(silence.confidence)
        self.assertIsNone(silence.note)
        self.assertEqual(silence.voiced_window_percent, 0.0)
        dc = self.scan([0.5] * 48000)
        self.assertFalse(dc.silent)
        self.assertEqual(dc.verdict, "unvoiced")
        self.assertIsNone(dc.median_pitch_hz)
        rng = random.Random(1)
        noise = self.scan([rng.uniform(-0.5, 0.5)
                           for _ in range(48000)])
        self.assertEqual(noise.verdict, "unvoiced")
        self.assertIsNone(noise.median_pitch_hz)
        # A real tone under the -50 dBFS voicing floor.
        quiet = self.scan(tone(440.0, amp=0.001))
        self.assertIsNone(quiet.median_pitch_hz)
        self.assertEqual(quiet.verdict, "unvoiced")

    def test_stereo_channels_differ_and_mix_pools(self):
        result = pitch_pcm(pcm_stereo(tone(440.0), tone(220.0)),
                           2, 48000)
        first, second = result.channel_results
        self.assertAlmostEqual(first.median_pitch_hz, 440.0,
                               delta=5.0)
        self.assertAlmostEqual(second.median_pitch_hz, 220.0,
                               delta=3.0)
        self.assertEqual(first.channel, 1)
        self.assertIsNone(result.overall.channel)
        self.assertEqual(result.overall.samples, 48000)
        # One silent channel: the mix still carries the tone.
        mixed = pitch_pcm(pcm_stereo(tone(440.0), [0.0] * 48000),
                          2, 48000)
        self.assertAlmostEqual(mixed.median_pitch_hz, 440.0,
                               delta=5.0)
        self.assertTrue(mixed.channel_results[1].silent)

    def test_opposite_phase_cancels_in_the_mix(self):
        left = tone(440.0)
        result = pitch_pcm(pcm_stereo(left, [-v for v in left]),
                           2, 48000)
        self.assertTrue(result.silent)
        self.assertIsNone(result.median_pitch_hz)
        for scope in result.channel_results:
            self.assertAlmostEqual(scope.median_pitch_hz, 440.0,
                                   delta=5.0)

    def test_custom_frequency_range(self):
        # A narrower range still finds the tone inside it.
        result = self.scan(tone(440.0), min_frequency=200,
                           max_frequency=600)
        self.assertAlmostEqual(result.median_pitch_hz, 440.0,
                               delta=5.0)
        self.assertEqual(result.min_frequency, 200.0)
        self.assertEqual(result.max_frequency, 600.0)

    def test_partial_last_and_oversized_windows(self):
        result = self.scan(tone(440.0, seconds=1.02))
        self.assertEqual(result.overall.windows, 21)
        self.assertAlmostEqual(result.median_pitch_hz, 440.0,
                               delta=5.0)
        whole = self.scan(tone(440.0), window=2.0)
        self.assertEqual(whole.overall.windows, 1)
        self.assertAlmostEqual(whole.median_pitch_hz, 440.0,
                               delta=5.0)

    def test_partial_sample_and_start(self):
        data = pcm_mono(tone(440.0, seconds=0.5)) + b"\x00\x00"
        result = pitch_pcm(data, 1, 48000, start=1.5)
        self.assertEqual(result.start, 1.5)
        self.assertEqual(result.frames, 24000)
        self.assertAlmostEqual(result.median_pitch_hz, 440.0,
                               delta=5.0)

    def test_validation(self):
        good = pcm_mono(tone(440.0, seconds=0.1))
        for kwargs in (dict(channels=3), dict(sample_rate=10),
                       dict(start=-1), dict(window=0),
                       dict(window=0.01),
                       dict(min_frequency=10),
                       dict(max_frequency=10)):
            args = dict(channels=1, sample_rate=48000)
            args.update(kwargs)
            with self.assertRaises(PitchError, msg=str(kwargs)):
                pitch_pcm(good, **args)
        with self.assertRaises(PitchError):
            pitch_pcm(b"", 1, 48000)
        with self.assertRaises(PitchError):
            pitch_pcm(b"\x00\x00", 1, 48000)

    def test_note_for_frequency(self):
        self.assertEqual(note_for_frequency(440.0), ("A4", 69, 0.0))
        name, midi, cents = note_for_frequency(261.63)
        self.assertEqual((name, midi), ("C4", 60))
        self.assertAlmostEqual(cents, 0.0, delta=1.0)
        name, midi, cents = note_for_frequency(452.0)
        self.assertEqual((name, midi), ("A4", 69))
        self.assertGreater(cents, 40.0)  # sharp of A4
        self.assertEqual(note_for_frequency(466.16)[:2],
                         ("A#4", 70))
        for bad in (0, -440, float("nan"), "440", True):
            with self.assertRaises(PitchError):
                note_for_frequency(bad)

    def test_verdict_bands(self):
        self.assertEqual(pitch_verdict(0.0, 0.0, None), "silence")
        self.assertEqual(pitch_verdict(0.5, 0.0, None), "unvoiced")
        self.assertEqual(pitch_verdict(0.5, 10.0, 0.0),
                         "sparse-pitch")
        self.assertEqual(pitch_verdict(0.5, 50.0, 0.0),
                         "intermittent-pitch")
        self.assertEqual(pitch_verdict(0.5, 100.0, 1.0),
                         "steady-pitch")
        self.assertEqual(pitch_verdict(0.5, 100.0, 1.1),
                         "varying-pitch")

    def test_text_report_and_csv(self):
        result = self.scan(tone(440.0))
        text = format_pitch_report(result)
        self.assertIn("pooled (mono mix):", text)
        self.assertIn("A4", text)
        self.assertIn("verdict: steady-pitch", text)
        rows = list(csv.reader(io.StringIO(
            format_pitch_csv(result))))
        self.assertEqual(len(rows), 3)  # header, pooled, channel 1
        header = rows[0]
        self.assertIn("median_pitch_hz", header)
        self.assertIn("voiced_window_percent", header)
        self.assertEqual(rows[1][header.index("note")], "A4")
        self.assertAlmostEqual(
            float(rows[1][header.index("median_pitch_hz")]),
            440.0, delta=5.0)
        silent = self.scan([0.0] * 48000)
        rows = list(csv.reader(io.StringIO(
            format_pitch_csv(silent))))
        header = rows[0]
        self.assertEqual(rows[1][header.index("median_pitch_hz")],
                         "")
        self.assertEqual(rows[1][header.index("note")], "")
        self.assertIn("digital silence",
                      format_pitch_report(silent))
        data = result.to_dict()
        self.assertTrue(data["ok"])
        self.assertEqual(data["note"], "A4")
        self.assertIsNone(data["audio"])


@unittest.skipUnless(FFMPEG, "ffmpeg required")
class MeasureTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def tone_wav(self, name="tone.wav", freq=440, rate=8000,
                 frames=8000, amp=16384):
        return write_wav(self.dir / name, [
            round(amp * math.sin(2 * math.pi * freq * i / rate))
            for i in range(frames)], rate=rate)

    def test_no_audio_is_honest_silence(self):
        result = measure_pitch(self.scene, sample_rate=RATE)
        self.assertTrue(result.silent)
        self.assertIsNone(result.output)
        self.assertEqual(result.duration, 2.0)
        self.assertEqual(result.verdict, "silence")
        self.assertIsNone(result.to_dict()["audio"])
        self.assertIsNone(result.median_pitch_hz)
        self.assertIsNone(result.confidence)
        self.assertEqual(result.voiced_window_percent, 0.0)
        self.assertEqual(result.overall.windows, 40)

    def test_fitted_audio_tone_then_padding(self):
        wav = self.tone_wav()  # 440 Hz for 1s, padded to 2s
        result = measure_pitch(self.scene, sample_rate=8000,
                               channels=1, audio=AudioTrack(wav))
        self.assertEqual(result.overall.windows, 40)
        self.assertAlmostEqual(result.median_pitch_hz, 440.0,
                               delta=5.0)
        self.assertEqual(result.note, "A4")
        self.assertAlmostEqual(result.voiced_window_percent, 50.0,
                               delta=5.0)
        self.assertEqual(result.verdict, "intermittent-pitch")

    def test_stereo_channels_differ(self):
        frames = 48000
        left = [round(16384 * math.sin(2 * math.pi * 440 * i / 48000))
                for i in range(frames)]
        right = [0] * frames
        wav = write_stereo_wav(self.dir / "mix.wav", left, right)
        result = measure_pitch(self.scene, duration=1.0,
                               audio=AudioTrack(wav))
        first, second = result.channel_results
        self.assertAlmostEqual(first.median_pitch_hz, 440.0,
                               delta=5.0)
        self.assertTrue(second.silent)
        self.assertAlmostEqual(result.median_pitch_hz, 440.0,
                               delta=5.0)

    def test_missing_audio_file_is_an_error(self):
        with self.assertRaises(AudioError):
            measure_pitch(
                self.scene, sample_rate=RATE,
                audio=AudioTrack(self.dir / "missing.wav"))

    def test_looped_audio_stays_voiced(self):
        wav = self.tone_wav()
        result = measure_pitch(
            self.scene, sample_rate=RATE, channels=1,
            audio=AudioTrack(wav, loop=True))
        self.assertEqual(result.voiced_window_percent, 100.0)
        self.assertAlmostEqual(result.median_pitch_hz, 440.0,
                               delta=5.0)

    def test_trim_window(self):
        result = measure_pitch(self.scene, start=1.0, duration=1.0,
                               sample_rate=RATE, window=0.1)
        self.assertEqual(result.start, 1.0)
        self.assertEqual(result.duration, 1.0)
        self.assertEqual(result.frames, RATE)
        self.assertEqual(result.overall.windows, 10)

    def test_json_csv_and_txt_report_files(self):
        wav = self.tone_wav()
        out = self.dir / "pitch.json"
        result = measure_pitch(self.scene, out, sample_rate=8000,
                               channels=1, audio=AudioTrack(wav))
        self.assertEqual(result.report_format, "json")
        self.assertEqual(result.size_bytes, out.stat().st_size)
        data = json.loads(out.read_text())
        self.assertTrue(data["ok"])
        self.assertEqual(data["output"], str(out))
        self.assertIn("median_pitch_hz", data["overall"])
        self.assertEqual(data["note"], "A4")
        csv_out = self.dir / "pitch.csv"
        result = measure_pitch(self.scene, csv_out,
                               sample_rate=8000, channels=1,
                               audio=AudioTrack(wav))
        self.assertEqual(result.report_format, "csv")
        rows = list(csv.reader(io.StringIO(csv_out.read_text())))
        self.assertEqual(len(rows), 3)  # header, pooled, channel 1
        txt = self.dir / "pitch.txt"
        measure_pitch(self.scene, txt, sample_rate=8000,
                      channels=1, audio=AudioTrack(wav))
        self.assertIn("A4", txt.read_text())

    def test_extension_and_overwrite_refusals(self):
        with self.assertRaises(PitchError):
            measure_pitch(self.scene, self.dir / "pitch.wav")
        wav = self.tone_wav()
        source = self.dir / "source.json"
        source.write_bytes(wav.read_bytes())
        with self.assertRaises(PitchError):
            measure_pitch(self.scene, source,
                          audio=AudioTrack(source))
        folder = self.dir / "folder.csv"
        folder.mkdir()
        with self.assertRaises(PitchError):
            measure_pitch(self.scene, folder)

    def test_failure_keeps_previous_report(self):
        out = self.dir / "pitch.json"
        out.write_text("previous")
        broken = self.dir / "broken.wav"
        broken.write_bytes(b"not audio at all" * 10)
        with self.assertRaises(PitchError):
            measure_pitch(self.scene, out,
                          audio=AudioTrack(broken))
        self.assertEqual(out.read_text(), "previous")
        leftovers = [p.name for p in self.dir.iterdir()
                     if ".tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_creates_parent_folders(self):
        out = self.dir / "deep" / "nested" / "pitch.csv"
        measure_pitch(self.scene, out, sample_rate=RATE)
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
        wav = write_wav(self.dir / "tone.wav", [
            round(16384 * math.sin(2 * math.pi * 440 * i / 8000))
            for i in range(16000)])
        code, stdout, _ = self.run_cli(
            ["pitch", str(self.scene), "--audio", str(wav),
             "--channels", "1", "--sample-rate", "8000"])
        self.assertEqual(code, 0)
        self.assertIn("pooled (mono mix):", stdout)
        self.assertIn("A4", stdout)
        self.assertIn("verdict:", stdout)
        report = self.dir / "pitch.csv"
        code, stdout, _ = self.run_cli(
            ["pitch", str(self.scene), "-o", str(report),
             "--json", "--sample-rate", str(RATE),
             "--window", "0.1"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["silent"])
        self.assertEqual(data["verdict"], "silence")
        self.assertEqual(data["window"], 0.1)
        self.assertIsNone(data["median_pitch_hz"])
        self.assertTrue(report.is_file())

    def test_cli_errors_are_json_with_json_flag(self):
        code, stdout, _ = self.run_cli(
            ["pitch", str(self.scene), "-o",
             str(self.dir / "pitch.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, stdout, _ = self.run_cli(
            ["pitch", str(self.scene), "--audio",
             str(self.dir / "missing.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, _, stderr = self.run_cli(
            ["pitch", str(self.scene), "--audio-volume", "0.5"])
        self.assertEqual(code, 1)
        self.assertIn("without --audio", stderr)
        code, _, stderr = self.run_cli(
            ["pitch", str(self.scene), "--channels", "3"])
        self.assertEqual(code, 1)
        self.assertIn("channels", stderr)
        code, _, stderr = self.run_cli(
            ["pitch", str(self.scene), "--window", "0.01"])
        self.assertEqual(code, 1)
        self.assertIn("window", stderr)
        code, _, stderr = self.run_cli(
            ["pitch", str(self.scene), "--min-frequency", "600",
             "--max-frequency", "500"])
        self.assertEqual(code, 1)
        self.assertIn("max-frequency", stderr)

    def test_cli_refuses_scene_overwrite(self):
        code, _, stderr = self.run_cli(
            ["pitch", str(self.scene), "-o", str(self.scene)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)
        self.assertEqual(self.scene.read_text(), SCENE)

    def test_cli_hello_example(self):
        code, stdout, _ = self.run_cli(
            ["pitch", str(HELLO), "--json",
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["duration"], 3.0)
        self.assertTrue(data["silent"])
        self.assertIsNone(data["median_pitch_hz"])


class MetaTests(unittest.TestCase):
    def test_version_and_exports(self):
        self.assertEqual(__version__, "0.35.0")
        self.assertEqual(REPORT_FORMATS, ("json", "csv", "txt"))
        self.assertEqual(PITCH_REPORT_FORMATS, REPORT_FORMATS)
        self.assertEqual(PITCH_SAMPLE_RATES, SAMPLE_RATES)
        self.assertIn(48000, SAMPLE_RATES)
        self.assertEqual(DEFAULT_WINDOW, 0.05)
        self.assertEqual(PITCH_DEFAULT_WINDOW, DEFAULT_WINDOW)
        self.assertEqual(PITCH_MAX_WINDOWS, MAX_WINDOWS)
        self.assertEqual(DEFAULT_MIN_FREQUENCY, 50.0)
        self.assertEqual(PITCH_DEFAULT_MIN_FREQUENCY,
                         DEFAULT_MIN_FREQUENCY)
        self.assertEqual(DEFAULT_MAX_FREQUENCY, 1000.0)
        self.assertEqual(PITCH_DEFAULT_MAX_FREQUENCY,
                         DEFAULT_MAX_FREQUENCY)
        self.assertEqual(MIN_CONFIDENCE, 0.5)
        self.assertEqual(PITCH_MIN_CONFIDENCE, MIN_CONFIDENCE)
        self.assertEqual(VOICED_THRESHOLD_DBFS, -50.0)
        self.assertEqual(PITCH_VOICED_THRESHOLD_DBFS,
                         VOICED_THRESHOLD_DBFS)
        self.assertEqual(PITCH_NOTE_NAMES, NOTE_NAMES)
        self.assertEqual(len(NOTE_NAMES), 12)


if __name__ == "__main__":
    unittest.main()
