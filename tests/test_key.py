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

from reelcrew import (KEY_CLEAR_CONFIDENCE, KEY_CLEAR_MARGIN,
                      KEY_DEFAULT_FFT_SIZE,
                      KEY_LEVEL_THRESHOLD_DBFS,
                      KEY_MAJOR_PROFILE, KEY_MAX_DOMINANT_SHARE,
                      KEY_MAX_FFT_SIZE, KEY_MAX_FREQUENCY,
                      KEY_MIN_CONFIDENCE, KEY_MIN_DOMINANT_SHARE,
                      KEY_MIN_FFT_SIZE, KEY_MIN_FREQUENCY,
                      KEY_MIN_MARGIN, KEY_MIN_PITCH_CLASSES,
                      KEY_MINOR_PROFILE, KEY_NOTE_NAMES,
                      KEY_REPORT_FORMATS, KEY_SAMPLE_RATES,
                      KEY_SIGNIFICANT_SHARE, __version__)
from reelcrew.audio import AudioError, AudioTrack
from reelcrew.cli import main
from reelcrew.key import (CLEAR_CONFIDENCE, CLEAR_MARGIN,
                          DEFAULT_FFT_SIZE,
                          LEVEL_THRESHOLD_DBFS, MAJOR_PROFILE,
                          MAX_DOMINANT_SHARE, MAX_FFT_SIZE,
                          MAX_FREQUENCY, MIN_CONFIDENCE,
                          MIN_DOMINANT_SHARE, MIN_FFT_SIZE,
                          MIN_FREQUENCY, MIN_MARGIN,
                          MIN_PITCH_CLASSES, MINOR_PROFILE,
                          NOTE_NAMES, REPORT_FORMATS, SAMPLE_RATES,
                          SIGNIFICANT_SHARE, MusicalKeyError,
                          build_key_command, format_key_csv,
                          format_key_report, infer_key_format,
                          key_pcm, key_plan, key_verdict,
                          measure_key)
from reelcrew.scene import parse_scene

SCENE = ('<section class="scene" data-width="160" data-height="90" '
         'data-fps="10" data-duration="2" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="2" '
         'data-x="0" data-y="35" data-w="40" data-h="20" '
         'data-color="#f2c14e"></div></section>')

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"
FFMPEG = shutil.which("ffmpeg")
RATE = 16000

# Chord progressions as (root MIDI note, intervals): a major
# I-IV-V-I and a minor i-iv-V-i around a tonic.
C_MAJOR = [(60, (0, 4, 7)), (65, (0, 4, 7)), (67, (0, 4, 7)),
           (60, (0, 4, 7))]
A_MINOR = [(57, (0, 3, 7)), (62, (0, 3, 7)), (64, (0, 4, 7)),
           (57, (0, 3, 7))]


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


def frequency(midi):
    return 440.0 * 2.0 ** ((midi - 69) / 12.0)


def progression(chords, rate=RATE, each=0.5, amp=0.25,
                harmonics=1, bass=0.0):
    """A chord progression: equal sine-tone chords in a row."""
    samples = []
    for root, intervals in chords:
        notes = [(root + step, amp) for step in intervals]
        if bass:
            notes.append((root - 12, amp * bass))
        for index in range(int(rate * each)):
            value = 0.0
            for midi, level in notes:
                for harmonic in range(1, harmonics + 1):
                    value += (level / harmonic * math.sin(
                        2 * math.pi * frequency(midi) * harmonic
                        * index / rate))
            samples.append(value)
    return samples


def major_progression(tonic):
    return [(tonic, (0, 4, 7)), (tonic + 5, (0, 4, 7)),
            (tonic + 7, (0, 4, 7)), (tonic, (0, 4, 7))]


def minor_progression(tonic):
    return [(tonic, (0, 3, 7)), (tonic + 5, (0, 3, 7)),
            (tonic + 7, (0, 4, 7)), (tonic, (0, 3, 7))]


def progression_int16(chords, rate=8000, each=0.5):
    return [round(26000 * value) for value in
            progression(chords, rate=rate, each=each)]


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults(self):
        plan = key_plan(self.scene)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.channels, 2)
        self.assertEqual(plan.sample_rate, 48000)
        self.assertEqual(plan.fft_size, 8192)
        self.assertIsNone(plan.audio)
        self.assertEqual(plan.samples, 96000)
        self.assertEqual(plan.window_count, 12)
        self.assertAlmostEqual(plan.frequency_resolution,
                               48000 / 8192)
        self.assertEqual(plan.nyquist, 24000.0)

    def test_trim_window(self):
        plan = key_plan(self.scene, start=0.5, duration=1.0,
                        fft_size=4096)
        self.assertEqual((plan.start, plan.duration), (0.5, 1.0))
        self.assertEqual(plan.samples, 48000)
        self.assertEqual(plan.window_count, 12)
        self.assertEqual(key_plan(self.scene, start=1.5).duration,
                         0.5)

    def test_validation(self):
        bad = [dict(channels=3), dict(channels=True),
               dict(sample_rate=12345), dict(sample_rate="48000"),
               dict(start=-1), dict(start=2), dict(duration=0),
               dict(start=1.5, duration=1.0),
               dict(start=float("nan")), dict(fft_size=0),
               dict(fft_size=1000), dict(fft_size=512),
               dict(fft_size=131072), dict(fft_size="8192"),
               dict(fft_size=True), dict(fft_size=8192.0)]
        for kwargs in bad:
            with self.assertRaises(MusicalKeyError,
                                   msg=str(kwargs)):
                key_plan(self.scene, **kwargs)
        with self.assertRaises(MusicalKeyError):
            key_plan("not a scene")

    def test_audio_validated_against_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "chords.wav", [0] * 8000)
            plan = key_plan(self.scene, duration=1.0,
                            audio=AudioTrack(wav, fade_out=1.0))
            self.assertIsNotNone(plan.audio)
            with self.assertRaises(AudioError):
                key_plan(self.scene, duration=0.5,
                         audio=AudioTrack(wav, fade_out=1.0))

    def test_infer_key_format(self):
        self.assertEqual(infer_key_format("r.json"), "json")
        self.assertEqual(infer_key_format("r.CSV"), "csv")
        self.assertEqual(infer_key_format("r.txt"), "txt")
        for name in ("r.wav", "r", "r.md"):
            with self.assertRaises(MusicalKeyError):
                infer_key_format(name)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silence_command(self):
        cmd = build_key_command(
            "ffmpeg", key_plan(self.scene, sample_rate=RATE))
        self.assertIn("anullsrc=channel_layout=stereo"
                      f":sample_rate={RATE}", cmd)
        self.assertEqual(cmd[-5:], ["-t", "2", "-f", "f32le", "-"])

    def test_fitted_audio_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "chords.wav", [0] * 8000)
            plan = key_plan(
                self.scene, duration=1.0, channels=1,
                audio=AudioTrack(wav, volume=0.5, loop=True))
            cmd = build_key_command("ffmpeg", plan)
            self.assertIn("-stream_loop", cmd)
            self.assertIn(str(wav), cmd)
            joined = " ".join(cmd)
            self.assertIn("volume=0.5", joined)
            self.assertIn("apad=whole_dur=1", joined)


class KeyPcmTests(unittest.TestCase):
    def scan(self, values, rate=RATE, **kwargs):
        return key_pcm(pcm_mono(values), 1, rate, **kwargs)

    def test_known_major_keys(self):
        for tonic, name in ((60, "C major"), (67, "G major"),
                            (66, "F# major"), (70, "A# major"),
                            (62, "D major")):
            result = self.scan(progression(
                major_progression(tonic)))
            self.assertEqual(result.key, name, msg=name)
            self.assertEqual(result.mode, "major", msg=name)
            self.assertGreater(result.confidence, 0.85, msg=name)
            self.assertEqual(result.verdict, "clear-key", msg=name)

    def test_known_minor_keys(self):
        for tonic, name in ((57, "A minor"), (62, "D minor"),
                            (64, "E minor"), (59, "B minor")):
            result = self.scan(progression(
                minor_progression(tonic)))
            self.assertEqual(result.key, name, msg=name)
            self.assertEqual(result.mode, "minor", msg=name)
            self.assertGreater(result.confidence, 0.8, msg=name)
            self.assertEqual(result.verdict, "clear-key", msg=name)

    def test_relative_major_and_minor_are_told_apart(self):
        # Same pitch classes, different tonic emphasis.
        self.assertEqual(self.scan(progression(C_MAJOR)).key,
                         "C major")
        self.assertEqual(self.scan(progression(A_MINOR)).key,
                         "A minor")

    def test_c_major_statistics(self):
        result = self.scan(progression(C_MAJOR))
        overall = result.overall
        self.assertEqual(overall.tonic, "C")
        self.assertEqual(overall.channel, None)
        self.assertEqual(overall.samples, 32000)
        self.assertEqual(overall.windows, 4)
        self.assertEqual(result.windows, 4)
        self.assertEqual(overall.pitch_classes, 7)
        self.assertIn(overall.dominant_pitch_class, ("C", "G"))
        self.assertAlmostEqual(sum(overall.chroma), 1.0, places=6)
        self.assertEqual(len(overall.chroma), 12)
        chroma = overall.chroma_dict()
        self.assertEqual(list(chroma), list(NOTE_NAMES))
        self.assertGreater(chroma["C"], 0.15)
        self.assertLess(chroma["C#"], 0.02)
        self.assertIsNotNone(overall.runner_up)
        self.assertAlmostEqual(
            overall.confidence - overall.runner_up_confidence,
            overall.margin, places=9)
        self.assertGreater(overall.peak, 0.5)
        self.assertGreater(overall.rms, 0.0)
        self.assertEqual(result.min_frequency, 50.0)
        self.assertEqual(result.max_frequency, 5000.0)
        self.assertAlmostEqual(result.frequency_resolution,
                               RATE / 8192)

    def test_harmonic_rich_and_bass_weighted_chords(self):
        rich = self.scan(progression(C_MAJOR, harmonics=4,
                                     amp=0.18))
        self.assertEqual(rich.key, "C major")
        self.assertEqual(rich.verdict, "clear-key")
        bass = self.scan(progression(A_MINOR, bass=1.2))
        self.assertEqual(bass.key, "A minor")

    def test_scale_melodies(self):
        c_scale = [(60 + step, (0,))
                   for step in (0, 2, 4, 5, 7, 9, 11, 12)]
        result = self.scan(progression(c_scale, each=0.25,
                                       amp=0.5))
        self.assertEqual(result.key, "C major")
        a_scale = [(57 + step, (0,))
                   for step in (0, 2, 3, 5, 7, 8, 10, 12)]
        result = self.scan(progression(a_scale, each=0.25,
                                       amp=0.5))
        self.assertEqual(result.key, "A minor")

    def test_single_triad_is_uncertain_not_clear(self):
        result = self.scan(progression([(60, (0, 4, 7))],
                                       each=2.0))
        self.assertEqual(result.key, "C major")
        self.assertEqual(result.overall.pitch_classes, 3)
        self.assertEqual(result.verdict, "uncertain-key")

    def test_no_key_honesty(self):
        silence = self.scan([0.0] * RATE)
        self.assertTrue(silence.silent)
        self.assertEqual(silence.verdict, "silence")
        self.assertIsNone(silence.key)
        self.assertIsNone(silence.tonic)
        self.assertIsNone(silence.mode)
        self.assertIsNone(silence.confidence)
        self.assertIsNone(silence.runner_up)
        self.assertIsNone(silence.margin)
        self.assertEqual(silence.overall.chroma, (0.0,) * 12)
        self.assertEqual(silence.overall.pitch_classes, 0)
        self.assertIsNone(silence.overall.dominant_pitch_class)
        # A steady single tone is a note, not a key.
        tone = self.scan([0.5 * math.sin(2 * math.pi * 440 * i / RATE)
                          for i in range(RATE * 2)])
        self.assertFalse(tone.silent)
        self.assertEqual(tone.verdict, "no-key")
        self.assertIsNone(tone.key)
        self.assertEqual(tone.overall.dominant_pitch_class, "A")
        self.assertGreater(tone.overall.dominant_share, 0.9)
        # Even with harmonics filling in a triad's classes.
        rich_tone = self.scan(progression([(69, (0,))], each=2.0,
                                          harmonics=6, amp=0.4))
        self.assertIsNone(rich_tone.key)
        self.assertGreater(rich_tone.overall.dominant_share,
                           MAX_DOMINANT_SHARE)
        # A bare power chord leaves major/minor undecided.
        power = self.scan(progression([(57, (0, 7))], each=2.0))
        self.assertIsNone(power.key)
        self.assertEqual(power.overall.pitch_classes, 2)
        # Noise has a flat chroma: no key, weak confidence shown.
        rng = random.Random(1)
        noise = self.scan([rng.uniform(-0.5, 0.5)
                           for _ in range(RATE * 4)])
        self.assertEqual(noise.verdict, "no-key")
        self.assertIsNone(noise.key)
        self.assertIsNotNone(noise.confidence)
        self.assertLess(noise.confidence, MIN_CONFIDENCE)
        # DC sits below the chroma band.
        dc = self.scan([0.5] * RATE)
        self.assertEqual(dc.verdict, "no-key")
        self.assertIsNone(dc.key)
        # A real progression under the -50 dBFS level floor.
        quiet = self.scan(progression(C_MAJOR, amp=0.001))
        self.assertIsNone(quiet.key)
        self.assertIsNone(quiet.confidence)
        self.assertEqual(quiet.verdict, "no-key")
        # Every pitch class equally: a chromatic wash.
        chromatic = self.scan(progression(
            [(60 + step, (0,)) for step in range(12)],
            each=0.25, amp=0.5))
        self.assertIsNone(chromatic.key)
        self.assertEqual(chromatic.verdict, "no-key")

    def test_stereo_channels_differ_and_mix_pools(self):
        result = key_pcm(
            pcm_stereo(progression(C_MAJOR),
                       progression(A_MINOR)), 2, RATE)
        first, second = result.channel_results
        self.assertEqual(first.key, "C major")
        self.assertEqual(second.key, "A minor")
        self.assertEqual(first.channel, 1)
        self.assertIsNone(result.overall.channel)
        self.assertEqual(result.overall.samples, 32000)
        # One silent channel: the mix still carries the key.
        mixed = key_pcm(
            pcm_stereo(progression(C_MAJOR), [0.0] * 32000),
            2, RATE)
        self.assertEqual(mixed.key, "C major")
        self.assertTrue(mixed.channel_results[1].silent)

    def test_opposite_phase_cancels_in_the_mix(self):
        left = progression(C_MAJOR)
        result = key_pcm(pcm_stereo(left, [-v for v in left]),
                         2, RATE)
        self.assertTrue(result.silent)
        self.assertIsNone(result.key)
        for scope in result.channel_results:
            self.assertEqual(scope.key, "C major")

    def test_fft_sizes(self):
        for fft_size in (1024, 4096, 16384, 65536):
            result = self.scan(progression(C_MAJOR),
                               fft_size=fft_size)
            self.assertEqual(result.key, "C major",
                             msg=str(fft_size))
            self.assertEqual(result.fft_size, fft_size)
        # An FFT window wider than the scan is one window.
        whole = self.scan(progression(C_MAJOR), fft_size=65536)
        self.assertEqual(whole.windows, 1)

    def test_partial_last_window_and_start(self):
        data = pcm_mono(progression(C_MAJOR, each=0.51)) + b"\x00\x00"
        result = key_pcm(data, 1, RATE, start=1.5)
        self.assertEqual(result.start, 1.5)
        self.assertEqual(result.frames, int(RATE * 0.51) * 4)
        self.assertEqual(result.key, "C major")

    def test_low_sample_rate_caps_chroma_band(self):
        result = self.scan(progression(C_MAJOR, rate=8000), rate=8000)
        self.assertEqual(result.key, "C major")
        self.assertEqual(result.max_frequency, 4000.0)

    def test_validation(self):
        good = pcm_mono(progression(C_MAJOR, each=0.25))
        for kwargs in (dict(channels=3), dict(sample_rate=10),
                       dict(start=-1), dict(fft_size=1000),
                       dict(fft_size=512), dict(fft_size="8192")):
            args = dict(channels=1, sample_rate=RATE)
            args.update(kwargs)
            with self.assertRaises(MusicalKeyError,
                                   msg=str(kwargs)):
                key_pcm(good, **args)
        with self.assertRaises(MusicalKeyError):
            key_pcm(b"", 1, RATE)
        with self.assertRaises(MusicalKeyError):
            key_pcm(b"\x00\x00", 1, RATE)

    def test_verdict_bands(self):
        self.assertEqual(key_verdict(0.0, None, None, None),
                         "silence")
        self.assertEqual(key_verdict(0.5, None, None, None),
                         "no-key")
        self.assertEqual(key_verdict(0.5, None, 0.2, None),
                         "no-key")
        self.assertEqual(key_verdict(0.5, "C major", 0.84, 0.2),
                         "uncertain-key")
        self.assertEqual(key_verdict(0.5, "C major", 0.95, 0.07),
                         "uncertain-key")
        self.assertEqual(key_verdict(0.5, "C major", 0.85, 0.08),
                         "clear-key")
        self.assertEqual(key_verdict(0.5, "C major", 0.95, 0.2),
                         "clear-key")

    def test_text_report_and_csv(self):
        result = self.scan(progression(C_MAJOR))
        text = format_key_report(result)
        self.assertIn("pooled (mono mix):", text)
        self.assertIn("C major", text)
        self.assertIn("runner-up", text)
        self.assertIn("verdict: clear-key", text)
        rows = list(csv.reader(io.StringIO(
            format_key_csv(result))))
        self.assertEqual(len(rows), 3)  # header, pooled, channel 1
        header = rows[0]
        self.assertIn("key", header)
        self.assertIn("chroma_C", header)
        self.assertIn("chroma_C_sharp", header)
        self.assertEqual(rows[1][header.index("key")], "C major")
        self.assertAlmostEqual(
            float(rows[1][header.index("chroma_C")]),
            result.chroma["C"], places=6)
        silent = self.scan([0.0] * RATE)
        rows = list(csv.reader(io.StringIO(
            format_key_csv(silent))))
        header = rows[0]
        self.assertEqual(rows[1][header.index("key")], "")
        self.assertEqual(rows[1][header.index("confidence")], "")
        self.assertIn("digital silence",
                      format_key_report(silent))
        data = result.to_dict()
        self.assertTrue(data["ok"])
        self.assertEqual(data["key"], "C major")
        self.assertEqual(data["chroma"]["C"], result.chroma["C"])
        self.assertIsNone(data["audio"])


@unittest.skipUnless(FFMPEG, "ffmpeg required")
class MeasureTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def chords_wav(self, name="chords.wav", chords=C_MAJOR,
                   rate=8000, each=0.5):
        return write_wav(
            self.dir / name,
            progression_int16(chords, rate=rate, each=each),
            rate=rate)

    def test_no_audio_is_honest_silence(self):
        result = measure_key(self.scene, sample_rate=RATE)
        self.assertTrue(result.silent)
        self.assertIsNone(result.output)
        self.assertEqual(result.duration, 2.0)
        self.assertEqual(result.verdict, "silence")
        self.assertIsNone(result.to_dict()["audio"])
        self.assertIsNone(result.key)
        self.assertIsNone(result.confidence)
        self.assertEqual(result.windows, 4)

    def test_fitted_audio_chords(self):
        wav = self.chords_wav()  # C major for the whole 2s scene
        result = measure_key(self.scene, sample_rate=8000,
                             channels=1, audio=AudioTrack(wav))
        self.assertEqual(result.key, "C major")
        self.assertEqual(result.verdict, "clear-key")

    def test_fitted_audio_chords_then_padding(self):
        # 1s of A minor chords, then 1s of fitted silence.
        wav = self.chords_wav(chords=A_MINOR, each=0.25)
        result = measure_key(self.scene, sample_rate=8000,
                             channels=1, audio=AudioTrack(wav))
        self.assertEqual(result.key, "A minor")

    def test_stereo_channels_differ(self):
        left = progression_int16(C_MAJOR, rate=RATE)
        right = [0] * len(left)
        wav = write_stereo_wav(self.dir / "mix.wav", left, right,
                               rate=RATE)
        result = measure_key(self.scene, sample_rate=RATE,
                             audio=AudioTrack(wav))
        first, second = result.channel_results
        self.assertEqual(first.key, "C major")
        self.assertTrue(second.silent)
        self.assertEqual(result.key, "C major")

    def test_missing_audio_file_is_an_error(self):
        with self.assertRaises(AudioError):
            measure_key(
                self.scene, sample_rate=RATE,
                audio=AudioTrack(self.dir / "missing.wav"))

    def test_looped_audio_keeps_the_key(self):
        wav = self.chords_wav(each=0.25)  # 1s, looped to fill 2s
        result = measure_key(
            self.scene, sample_rate=RATE, channels=1,
            audio=AudioTrack(wav, loop=True))
        self.assertEqual(result.key, "C major")
        self.assertEqual(result.verdict, "clear-key")

    def test_trim_window(self):
        result = measure_key(self.scene, start=1.0, duration=1.0,
                             sample_rate=RATE, fft_size=4096)
        self.assertEqual(result.start, 1.0)
        self.assertEqual(result.duration, 1.0)
        self.assertEqual(result.frames, RATE)
        self.assertEqual(result.windows, 4)

    def test_json_csv_and_txt_report_files(self):
        wav = self.chords_wav()
        out = self.dir / "key.json"
        result = measure_key(self.scene, out, sample_rate=8000,
                             channels=1, audio=AudioTrack(wav))
        self.assertEqual(result.report_format, "json")
        self.assertEqual(result.size_bytes, out.stat().st_size)
        data = json.loads(out.read_text())
        self.assertTrue(data["ok"])
        self.assertEqual(data["output"], str(out))
        self.assertIn("chroma", data["overall"])
        self.assertEqual(data["key"], "C major")
        csv_out = self.dir / "key.csv"
        result = measure_key(self.scene, csv_out,
                             sample_rate=8000, channels=1,
                             audio=AudioTrack(wav))
        self.assertEqual(result.report_format, "csv")
        rows = list(csv.reader(io.StringIO(csv_out.read_text())))
        self.assertEqual(len(rows), 3)  # header, pooled, channel 1
        txt = self.dir / "key.txt"
        measure_key(self.scene, txt, sample_rate=8000,
                    channels=1, audio=AudioTrack(wav))
        self.assertIn("C major", txt.read_text())

    def test_extension_and_overwrite_refusals(self):
        with self.assertRaises(MusicalKeyError):
            measure_key(self.scene, self.dir / "key.wav")
        wav = self.chords_wav()
        source = self.dir / "source.json"
        source.write_bytes(wav.read_bytes())
        with self.assertRaises(MusicalKeyError):
            measure_key(self.scene, source,
                        audio=AudioTrack(source))
        folder = self.dir / "folder.csv"
        folder.mkdir()
        with self.assertRaises(MusicalKeyError):
            measure_key(self.scene, folder)

    def test_failure_keeps_previous_report(self):
        out = self.dir / "key.json"
        out.write_text("previous")
        broken = self.dir / "broken.wav"
        broken.write_bytes(b"not audio at all" * 10)
        with self.assertRaises(MusicalKeyError):
            measure_key(self.scene, out,
                        audio=AudioTrack(broken))
        self.assertEqual(out.read_text(), "previous")
        leftovers = [p.name for p in self.dir.iterdir()
                     if ".tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_creates_parent_folders(self):
        out = self.dir / "deep" / "nested" / "key.csv"
        measure_key(self.scene, out, sample_rate=RATE)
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
        wav = write_wav(self.dir / "chords.wav",
                        progression_int16(C_MAJOR))
        code, stdout, _ = self.run_cli(
            ["key", str(self.scene), "--audio", str(wav),
             "--channels", "1", "--sample-rate", "8000"])
        self.assertEqual(code, 0)
        self.assertIn("pooled (mono mix):", stdout)
        self.assertIn("C major", stdout)
        self.assertIn("verdict:", stdout)
        report = self.dir / "key.csv"
        code, stdout, _ = self.run_cli(
            ["key", str(self.scene), "-o", str(report),
             "--json", "--sample-rate", str(RATE),
             "--fft-size", "4096"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["silent"])
        self.assertEqual(data["verdict"], "silence")
        self.assertEqual(data["fft_size"], 4096)
        self.assertIsNone(data["key"])
        self.assertTrue(report.is_file())

    def test_cli_errors_are_json_with_json_flag(self):
        code, stdout, _ = self.run_cli(
            ["key", str(self.scene), "-o",
             str(self.dir / "key.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, stdout, _ = self.run_cli(
            ["key", str(self.scene), "--audio",
             str(self.dir / "missing.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, _, stderr = self.run_cli(
            ["key", str(self.scene), "--audio-volume", "0.5"])
        self.assertEqual(code, 1)
        self.assertIn("without --audio", stderr)
        code, _, stderr = self.run_cli(
            ["key", str(self.scene), "--channels", "3"])
        self.assertEqual(code, 1)
        self.assertIn("channels", stderr)
        code, _, stderr = self.run_cli(
            ["key", str(self.scene), "--fft-size", "1000"])
        self.assertEqual(code, 1)
        self.assertIn("fft-size", stderr)

    def test_cli_refuses_scene_overwrite(self):
        code, _, stderr = self.run_cli(
            ["key", str(self.scene), "-o", str(self.scene)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)
        self.assertEqual(self.scene.read_text(), SCENE)

    def test_cli_hello_example(self):
        code, stdout, _ = self.run_cli(
            ["key", str(HELLO), "--json",
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["duration"], 3.0)
        self.assertTrue(data["silent"])
        self.assertIsNone(data["key"])


class MetaTests(unittest.TestCase):
    def test_version_and_exports(self):
        self.assertEqual(__version__, "0.35.0")
        self.assertEqual(REPORT_FORMATS, ("json", "csv", "txt"))
        self.assertEqual(KEY_REPORT_FORMATS, REPORT_FORMATS)
        self.assertEqual(KEY_SAMPLE_RATES, SAMPLE_RATES)
        self.assertIn(48000, SAMPLE_RATES)
        self.assertEqual(DEFAULT_FFT_SIZE, 8192)
        self.assertEqual(KEY_DEFAULT_FFT_SIZE, DEFAULT_FFT_SIZE)
        self.assertEqual(MIN_FFT_SIZE, 1024)
        self.assertEqual(KEY_MIN_FFT_SIZE, MIN_FFT_SIZE)
        self.assertEqual(MAX_FFT_SIZE, 65536)
        self.assertEqual(KEY_MAX_FFT_SIZE, MAX_FFT_SIZE)
        self.assertEqual(MIN_FREQUENCY, 50.0)
        self.assertEqual(KEY_MIN_FREQUENCY, MIN_FREQUENCY)
        self.assertEqual(MAX_FREQUENCY, 5000.0)
        self.assertEqual(KEY_MAX_FREQUENCY, MAX_FREQUENCY)
        self.assertEqual(NOTE_NAMES[0], "C")
        self.assertEqual(KEY_NOTE_NAMES, NOTE_NAMES)
        self.assertEqual(len(MAJOR_PROFILE), 12)
        self.assertEqual(KEY_MAJOR_PROFILE, MAJOR_PROFILE)
        self.assertEqual(len(MINOR_PROFILE), 12)
        self.assertEqual(KEY_MINOR_PROFILE, MINOR_PROFILE)
        self.assertEqual(MIN_CONFIDENCE, 0.6)
        self.assertEqual(KEY_MIN_CONFIDENCE, MIN_CONFIDENCE)
        self.assertEqual(CLEAR_CONFIDENCE, 0.85)
        self.assertEqual(KEY_CLEAR_CONFIDENCE, CLEAR_CONFIDENCE)
        self.assertEqual(CLEAR_MARGIN, 0.08)
        self.assertEqual(KEY_CLEAR_MARGIN, CLEAR_MARGIN)
        self.assertEqual(MIN_MARGIN, 0.02)
        self.assertEqual(KEY_MIN_MARGIN, MIN_MARGIN)
        self.assertEqual(LEVEL_THRESHOLD_DBFS, -50.0)
        self.assertEqual(KEY_LEVEL_THRESHOLD_DBFS,
                         LEVEL_THRESHOLD_DBFS)
        self.assertEqual(SIGNIFICANT_SHARE, 0.05)
        self.assertEqual(KEY_SIGNIFICANT_SHARE, SIGNIFICANT_SHARE)
        self.assertEqual(MIN_PITCH_CLASSES, 3)
        self.assertEqual(KEY_MIN_PITCH_CLASSES, MIN_PITCH_CLASSES)
        self.assertEqual(MIN_DOMINANT_SHARE, 0.10)
        self.assertEqual(KEY_MIN_DOMINANT_SHARE,
                         MIN_DOMINANT_SHARE)
        self.assertEqual(MAX_DOMINANT_SHARE, 0.5)
        self.assertEqual(KEY_MAX_DOMINANT_SHARE,
                         MAX_DOMINANT_SHARE)


if __name__ == "__main__":
    unittest.main()
