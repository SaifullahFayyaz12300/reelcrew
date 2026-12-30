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

from reelcrew import (TEMPO_DEFAULT_MAX_BPM, TEMPO_DEFAULT_MIN_BPM,
                      TEMPO_DEFAULT_WINDOW, TEMPO_MAX_WINDOWS,
                      TEMPO_MIN_CONFIDENCE,
                      TEMPO_ONSET_GATE_FRACTION,
                      TEMPO_ONSET_THRESHOLD_DBFS,
                      TEMPO_REPORT_FORMATS, TEMPO_SAMPLE_RATES,
                      TEMPO_STEADY_CONFIDENCE, __version__)
from reelcrew.audio import AudioError, AudioTrack
from reelcrew.cli import main
from reelcrew.scene import parse_scene
from reelcrew.tempo import (DEFAULT_MAX_BPM, DEFAULT_MIN_BPM,
                            DEFAULT_WINDOW, MAX_WINDOWS,
                            MIN_CONFIDENCE, ONSET_GATE_FRACTION,
                            ONSET_THRESHOLD_DBFS, REPORT_FORMATS,
                            SAMPLE_RATES, STEADY_CONFIDENCE,
                            TempoError, build_tempo_command,
                            format_tempo_csv, format_tempo_report,
                            infer_tempo_format, measure_tempo,
                            tempo_pcm, tempo_plan, tempo_verdict)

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


def clicks(bpm, rate=48000, seconds=8.0, amp=0.8, offbeat=0.0,
           times=None):
    """A click track: short decaying bursts on every beat."""
    samples = [0.0] * int(rate * seconds)
    if times is None:
        times = []
        moment = 0.0
        while moment < seconds:
            times.append(moment)
            moment += 60.0 / bpm
    for moment in times:
        beats = [(moment, amp)]
        if offbeat:
            beats.append((moment + 30.0 / bpm, offbeat))
        for start_time, level in beats:
            start = int(start_time * rate)
            for i in range(int(0.03 * rate)):
                if start + i < len(samples):
                    samples[start + i] += (
                        level * math.exp(-i / (rate * 0.008))
                        * math.sin(2 * math.pi * 2000 * i / rate))
    return samples


def click_int16(bpm, rate=8000, seconds=2.0, amp=26000):
    return [round(amp * value)
            for value in clicks(bpm, rate=rate, seconds=seconds)]


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults(self):
        plan = tempo_plan(self.scene)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.channels, 2)
        self.assertEqual(plan.sample_rate, 48000)
        self.assertEqual(plan.window, 0.01)
        self.assertEqual(plan.min_bpm, 40.0)
        self.assertEqual(plan.max_bpm, 240.0)
        self.assertIsNone(plan.audio)
        self.assertEqual(plan.samples, 96000)
        self.assertEqual(plan.window_frames, 480)
        self.assertEqual(plan.window_count, 200)

    def test_trim_window(self):
        plan = tempo_plan(self.scene, start=0.5, duration=1.0,
                          window=0.02)
        self.assertEqual((plan.start, plan.duration), (0.5, 1.0))
        self.assertEqual(plan.samples, 48000)
        self.assertEqual(plan.window_count, 50)
        self.assertEqual(tempo_plan(self.scene, start=1.5).duration,
                         0.5)

    def test_validation(self):
        bad = [dict(channels=3), dict(channels=True),
               dict(sample_rate=12345), dict(sample_rate="48000"),
               dict(start=-1), dict(start=2), dict(duration=0),
               dict(start=1.5, duration=1.0),
               dict(start=float("nan")), dict(window=0),
               dict(window=-0.1), dict(window=float("inf")),
               dict(window="0.01"), dict(window=1e-9),
               # Fewer than two hops per beat at 240 BPM.
               dict(window=0.2),
               dict(min_bpm=10), dict(min_bpm="40"),
               dict(min_bpm=120, max_bpm=120),
               dict(min_bpm=180, max_bpm=120),
               dict(max_bpm=500),
               dict(max_bpm=float("nan"))]
        for kwargs in bad:
            with self.assertRaises(TempoError, msg=str(kwargs)):
                tempo_plan(self.scene, **kwargs)
        with self.assertRaises(TempoError):
            tempo_plan("not a scene")

    def test_million_window_refusal(self):
        long_scene = parse_scene(SCENE.replace(
            'data-duration="2"', 'data-duration="600"').replace(
            'data-end="2"', 'data-end="600"'))
        with self.assertRaises(TempoError):
            tempo_plan(long_scene, window=0.0005)

    def test_audio_validated_against_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "clicks.wav", [0] * 8000)
            plan = tempo_plan(self.scene, duration=1.0,
                              audio=AudioTrack(wav, fade_out=1.0))
            self.assertIsNotNone(plan.audio)
            with self.assertRaises(AudioError):
                tempo_plan(self.scene, duration=0.5,
                           audio=AudioTrack(wav, fade_out=1.0))

    def test_infer_tempo_format(self):
        self.assertEqual(infer_tempo_format("r.json"), "json")
        self.assertEqual(infer_tempo_format("r.CSV"), "csv")
        self.assertEqual(infer_tempo_format("r.txt"), "txt")
        for name in ("r.wav", "r", "r.md"):
            with self.assertRaises(TempoError):
                infer_tempo_format(name)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silence_command(self):
        cmd = build_tempo_command(
            "ffmpeg", tempo_plan(self.scene, sample_rate=RATE))
        self.assertIn("anullsrc=channel_layout=stereo"
                      f":sample_rate={RATE}", cmd)
        self.assertEqual(cmd[-5:], ["-t", "2", "-f", "f32le", "-"])

    def test_fitted_audio_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "clicks.wav", [0] * 8000)
            plan = tempo_plan(
                self.scene, duration=1.0, channels=1,
                audio=AudioTrack(wav, volume=0.5, loop=True))
            cmd = build_tempo_command("ffmpeg", plan)
            self.assertIn("-stream_loop", cmd)
            self.assertIn(str(wav), cmd)
            joined = " ".join(cmd)
            self.assertIn("volume=0.5", joined)
            self.assertIn("apad=whole_dur=1", joined)


class TempoPcmTests(unittest.TestCase):
    def scan(self, values, rate=48000, **kwargs):
        return tempo_pcm(pcm_mono(values), 1, rate, **kwargs)

    def test_known_click_tracks_across_the_range(self):
        # 45 BPM must not be read at half tempo from the
        # double lag; 90/128/174 have periods between windows.
        for bpm in (45.0, 60.0, 90.0, 120.0, 128.0, 174.0, 200.0):
            result = self.scan(clicks(bpm))
            self.assertAlmostEqual(result.bpm, bpm,
                                   delta=bpm * 0.02, msg=str(bpm))
            self.assertGreater(result.confidence, 0.6,
                               msg=str(bpm))
            self.assertEqual(result.verdict, "steady-tempo",
                             msg=str(bpm))
            self.assertEqual(result.overall.windows, 800)

    def test_120_statistics(self):
        result = self.scan(clicks(120.0))
        overall = result.overall
        self.assertAlmostEqual(overall.beat_interval_seconds, 0.5,
                               delta=0.01)
        self.assertAlmostEqual(overall.estimated_beats, 16.0,
                               delta=0.5)
        # 16 clicks; the first window contributes no onset.
        self.assertEqual(overall.onsets, 15)
        self.assertGreater(overall.peak, 0.7)
        self.assertGreater(overall.rms, 0.0)
        self.assertEqual(overall.channel, None)
        self.assertEqual(overall.samples, 384000)

    def test_weaker_offbeats_keep_the_beat(self):
        result = self.scan(clicks(120.0, offbeat=0.3))
        self.assertAlmostEqual(result.bpm, 120.0, delta=2.4)
        self.assertEqual(result.verdict, "steady-tempo")

    def test_amplitude_modulated_pulses(self):
        # A 440 Hz tone pulsing twice a second is 120 BPM.
        values = [0.5 * (0.5 + 0.5 * math.sin(
            2 * math.pi * 2 * i / 48000))
            * math.sin(2 * math.pi * 440 * i / 48000)
            for i in range(48000 * 8)]
        result = self.scan(values)
        self.assertAlmostEqual(result.bpm, 120.0, delta=2.4)
        self.assertEqual(result.verdict, "steady-tempo")

    def test_jittered_beats_are_uncertain(self):
        rng = random.Random(7)
        times = [i * 0.5 + rng.uniform(-0.06, 0.06)
                 for i in range(16)]
        result = self.scan(clicks(120.0, times=times))
        self.assertIsNotNone(result.bpm)
        self.assertEqual(result.verdict, "uncertain-tempo")

    def test_no_tempo_honesty(self):
        silence = self.scan([0.0] * 48000)
        self.assertTrue(silence.silent)
        self.assertEqual(silence.verdict, "silence")
        self.assertIsNone(silence.bpm)
        self.assertIsNone(silence.beat_interval_seconds)
        self.assertIsNone(silence.confidence)
        self.assertEqual(silence.onsets, 0)
        # A steady tone has no onsets, however loud.
        tone = self.scan([0.5 * math.sin(2 * math.pi * 440 * i / 48000)
                          for i in range(48000 * 4)])
        self.assertFalse(tone.silent)
        self.assertEqual(tone.verdict, "no-tempo")
        self.assertIsNone(tone.bpm)
        self.assertIsNone(tone.confidence)
        self.assertEqual(tone.onsets, 0)
        dc = self.scan([0.5] * 48000)
        self.assertEqual(dc.verdict, "no-tempo")
        self.assertIsNone(dc.bpm)
        rng = random.Random(1)
        noise = self.scan([rng.uniform(-0.5, 0.5)
                           for _ in range(48000 * 4)])
        self.assertEqual(noise.verdict, "no-tempo")
        self.assertIsNone(noise.bpm)
        # The weak best correlation still shows, honestly.
        self.assertIsNotNone(noise.confidence)
        self.assertLess(noise.confidence, MIN_CONFIDENCE)
        # Real clicks under the -50 dBFS level floor.
        quiet = self.scan(clicks(120.0, amp=0.001))
        self.assertIsNone(quiet.bpm)
        self.assertIsNone(quiet.confidence)
        self.assertEqual(quiet.verdict, "no-tempo")
        # Irregular clicks have no steady period.
        irregular = self.scan(clicks(
            120.0, times=[0, 0.7, 1.9, 2.3, 3.8, 4.1, 5.5, 6.9]))
        self.assertIsNone(irregular.bpm)
        self.assertEqual(irregular.verdict, "no-tempo")
        # Too short to hold the searched periods.
        short = self.scan(clicks(120.0, seconds=0.4))
        self.assertIsNone(short.bpm)
        self.assertEqual(short.verdict, "no-tempo")

    def test_stereo_channels_differ_and_mix_pools(self):
        result = tempo_pcm(
            pcm_stereo(clicks(120.0), clicks(60.0)), 2, 48000)
        first, second = result.channel_results
        self.assertAlmostEqual(first.bpm, 120.0, delta=2.4)
        self.assertAlmostEqual(second.bpm, 60.0, delta=1.2)
        self.assertEqual(first.channel, 1)
        self.assertIsNone(result.overall.channel)
        self.assertEqual(result.overall.samples, 384000)
        # One silent channel: the mix still carries the beat.
        mixed = tempo_pcm(
            pcm_stereo(clicks(120.0), [0.0] * 384000), 2, 48000)
        self.assertAlmostEqual(mixed.bpm, 120.0, delta=2.4)
        self.assertTrue(mixed.channel_results[1].silent)

    def test_opposite_phase_cancels_in_the_mix(self):
        left = clicks(120.0)
        result = tempo_pcm(pcm_stereo(left, [-v for v in left]),
                           2, 48000)
        self.assertTrue(result.silent)
        self.assertIsNone(result.bpm)
        for scope in result.channel_results:
            self.assertAlmostEqual(scope.bpm, 120.0, delta=2.4)

    def test_custom_bpm_range(self):
        result = self.scan(clicks(120.0), min_bpm=100,
                           max_bpm=140)
        self.assertAlmostEqual(result.bpm, 120.0, delta=2.4)
        self.assertEqual(result.min_bpm, 100.0)
        self.assertEqual(result.max_bpm, 140.0)
        # Narrowing the top settles a double-tempo reading:
        # strong offbeats read 240 wide-open, 120 capped.
        doubled = clicks(120.0, offbeat=0.7)
        self.assertAlmostEqual(self.scan(doubled).bpm, 240.0,
                               delta=4.8)
        capped = self.scan(doubled, max_bpm=180)
        self.assertAlmostEqual(capped.bpm, 120.0, delta=2.4)

    def test_partial_last_and_oversized_windows(self):
        result = self.scan(clicks(120.0, seconds=8.02))
        self.assertEqual(result.overall.windows, 802)
        self.assertAlmostEqual(result.bpm, 120.0, delta=2.4)
        whole = self.scan(clicks(120.0, seconds=2.0), window=1.0,
                          min_bpm=20, max_bpm=30)
        self.assertEqual(whole.overall.windows, 2)
        self.assertIsNone(whole.bpm)
        self.assertEqual(whole.verdict, "no-tempo")

    def test_partial_sample_and_start(self):
        data = pcm_mono(clicks(120.0, seconds=4.0)) + b"\x00\x00"
        result = tempo_pcm(data, 1, 48000, start=1.5)
        self.assertEqual(result.start, 1.5)
        self.assertEqual(result.frames, 192000)
        self.assertAlmostEqual(result.bpm, 120.0, delta=2.4)

    def test_validation(self):
        good = pcm_mono(clicks(120.0, seconds=1.0))
        for kwargs in (dict(channels=3), dict(sample_rate=10),
                       dict(start=-1), dict(window=0),
                       dict(window=0.2), dict(min_bpm=10),
                       dict(max_bpm=500),
                       dict(min_bpm=200, max_bpm=100)):
            args = dict(channels=1, sample_rate=48000)
            args.update(kwargs)
            with self.assertRaises(TempoError, msg=str(kwargs)):
                tempo_pcm(good, **args)
        with self.assertRaises(TempoError):
            tempo_pcm(b"", 1, 48000)
        with self.assertRaises(TempoError):
            tempo_pcm(b"\x00\x00", 1, 48000)

    def test_verdict_bands(self):
        self.assertEqual(tempo_verdict(0.0, None, None), "silence")
        self.assertEqual(tempo_verdict(0.5, None, None), "no-tempo")
        self.assertEqual(tempo_verdict(0.5, None, 0.2), "no-tempo")
        self.assertEqual(tempo_verdict(0.5, 120.0, 0.59),
                         "uncertain-tempo")
        self.assertEqual(tempo_verdict(0.5, 120.0, 0.6),
                         "steady-tempo")
        self.assertEqual(tempo_verdict(0.5, 120.0, 0.95),
                         "steady-tempo")

    def test_text_report_and_csv(self):
        result = self.scan(clicks(120.0))
        text = format_tempo_report(result)
        self.assertIn("pooled (mono mix):", text)
        self.assertIn("120.0 BPM", text)
        self.assertIn("verdict: steady-tempo", text)
        rows = list(csv.reader(io.StringIO(
            format_tempo_csv(result))))
        self.assertEqual(len(rows), 3)  # header, pooled, channel 1
        header = rows[0]
        self.assertIn("bpm", header)
        self.assertIn("beat_interval_seconds", header)
        self.assertAlmostEqual(
            float(rows[1][header.index("bpm")]), 120.0, delta=2.4)
        silent = self.scan([0.0] * 48000)
        rows = list(csv.reader(io.StringIO(
            format_tempo_csv(silent))))
        header = rows[0]
        self.assertEqual(rows[1][header.index("bpm")], "")
        self.assertEqual(rows[1][header.index("confidence")], "")
        self.assertIn("digital silence",
                      format_tempo_report(silent))
        data = result.to_dict()
        self.assertTrue(data["ok"])
        self.assertAlmostEqual(data["bpm"], 120.0, delta=2.4)
        self.assertIsNone(data["audio"])


@unittest.skipUnless(FFMPEG, "ffmpeg required")
class MeasureTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def clicks_wav(self, name="clicks.wav", bpm=120, rate=8000,
                   seconds=2.0):
        return write_wav(self.dir / name,
                         click_int16(bpm, rate=rate, seconds=seconds),
                         rate=rate)

    def test_no_audio_is_honest_silence(self):
        result = measure_tempo(self.scene, sample_rate=RATE)
        self.assertTrue(result.silent)
        self.assertIsNone(result.output)
        self.assertEqual(result.duration, 2.0)
        self.assertEqual(result.verdict, "silence")
        self.assertIsNone(result.to_dict()["audio"])
        self.assertIsNone(result.bpm)
        self.assertIsNone(result.confidence)
        self.assertEqual(result.onsets, 0)
        self.assertEqual(result.overall.windows, 200)

    def test_fitted_audio_clicks(self):
        wav = self.clicks_wav()  # 120 BPM for the whole 2s scene
        result = measure_tempo(self.scene, sample_rate=8000,
                               channels=1, audio=AudioTrack(wav))
        self.assertEqual(result.overall.windows, 200)
        self.assertAlmostEqual(result.bpm, 120.0, delta=2.4)
        self.assertAlmostEqual(result.beat_interval_seconds, 0.5,
                               delta=0.01)
        self.assertEqual(result.verdict, "steady-tempo")

    def test_fitted_audio_clicks_then_padding(self):
        # 1s of 240 BPM clicks, then 1s of fitted silence.
        wav = self.clicks_wav(bpm=240, seconds=1.0)
        result = measure_tempo(self.scene, sample_rate=8000,
                               channels=1, audio=AudioTrack(wav))
        self.assertAlmostEqual(result.bpm, 240.0, delta=4.8)
        self.assertEqual(result.onsets, 3)

    def test_stereo_channels_differ(self):
        frames = 48000 * 4
        left = [round(26000 * v)
                for v in clicks(120.0, seconds=4.0)]
        right = [0] * frames
        wav = write_stereo_wav(self.dir / "mix.wav", left, right)
        long_scene = parse_scene(SCENE.replace(
            'data-duration="2"', 'data-duration="4"').replace(
            'data-end="2"', 'data-end="4"'))
        result = measure_tempo(long_scene, audio=AudioTrack(wav))
        first, second = result.channel_results
        self.assertAlmostEqual(first.bpm, 120.0, delta=2.4)
        self.assertTrue(second.silent)
        self.assertAlmostEqual(result.bpm, 120.0, delta=2.4)

    def test_missing_audio_file_is_an_error(self):
        with self.assertRaises(AudioError):
            measure_tempo(
                self.scene, sample_rate=RATE,
                audio=AudioTrack(self.dir / "missing.wav"))

    def test_looped_audio_keeps_the_beat(self):
        wav = self.clicks_wav(seconds=1.0)
        result = measure_tempo(
            self.scene, sample_rate=RATE, channels=1,
            audio=AudioTrack(wav, loop=True))
        self.assertAlmostEqual(result.bpm, 120.0, delta=2.4)
        self.assertEqual(result.verdict, "steady-tempo")

    def test_trim_window(self):
        result = measure_tempo(self.scene, start=1.0, duration=1.0,
                               sample_rate=RATE, window=0.02)
        self.assertEqual(result.start, 1.0)
        self.assertEqual(result.duration, 1.0)
        self.assertEqual(result.frames, RATE)
        self.assertEqual(result.overall.windows, 50)

    def test_json_csv_and_txt_report_files(self):
        wav = self.clicks_wav()
        out = self.dir / "tempo.json"
        result = measure_tempo(self.scene, out, sample_rate=8000,
                               channels=1, audio=AudioTrack(wav))
        self.assertEqual(result.report_format, "json")
        self.assertEqual(result.size_bytes, out.stat().st_size)
        data = json.loads(out.read_text())
        self.assertTrue(data["ok"])
        self.assertEqual(data["output"], str(out))
        self.assertIn("bpm", data["overall"])
        self.assertAlmostEqual(data["bpm"], 120.0, delta=2.4)
        csv_out = self.dir / "tempo.csv"
        result = measure_tempo(self.scene, csv_out,
                               sample_rate=8000, channels=1,
                               audio=AudioTrack(wav))
        self.assertEqual(result.report_format, "csv")
        rows = list(csv.reader(io.StringIO(csv_out.read_text())))
        self.assertEqual(len(rows), 3)  # header, pooled, channel 1
        txt = self.dir / "tempo.txt"
        measure_tempo(self.scene, txt, sample_rate=8000,
                      channels=1, audio=AudioTrack(wav))
        self.assertIn("BPM", txt.read_text())

    def test_extension_and_overwrite_refusals(self):
        with self.assertRaises(TempoError):
            measure_tempo(self.scene, self.dir / "tempo.wav")
        wav = self.clicks_wav()
        source = self.dir / "source.json"
        source.write_bytes(wav.read_bytes())
        with self.assertRaises(TempoError):
            measure_tempo(self.scene, source,
                          audio=AudioTrack(source))
        folder = self.dir / "folder.csv"
        folder.mkdir()
        with self.assertRaises(TempoError):
            measure_tempo(self.scene, folder)

    def test_failure_keeps_previous_report(self):
        out = self.dir / "tempo.json"
        out.write_text("previous")
        broken = self.dir / "broken.wav"
        broken.write_bytes(b"not audio at all" * 10)
        with self.assertRaises(TempoError):
            measure_tempo(self.scene, out,
                          audio=AudioTrack(broken))
        self.assertEqual(out.read_text(), "previous")
        leftovers = [p.name for p in self.dir.iterdir()
                     if ".tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_creates_parent_folders(self):
        out = self.dir / "deep" / "nested" / "tempo.csv"
        measure_tempo(self.scene, out, sample_rate=RATE)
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
        wav = write_wav(self.dir / "clicks.wav", click_int16(120))
        code, stdout, _ = self.run_cli(
            ["tempo", str(self.scene), "--audio", str(wav),
             "--channels", "1", "--sample-rate", "8000"])
        self.assertEqual(code, 0)
        self.assertIn("pooled (mono mix):", stdout)
        self.assertIn("BPM", stdout)
        self.assertIn("verdict:", stdout)
        report = self.dir / "tempo.csv"
        code, stdout, _ = self.run_cli(
            ["tempo", str(self.scene), "-o", str(report),
             "--json", "--sample-rate", str(RATE),
             "--window", "0.02"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["silent"])
        self.assertEqual(data["verdict"], "silence")
        self.assertEqual(data["window"], 0.02)
        self.assertIsNone(data["bpm"])
        self.assertTrue(report.is_file())

    def test_cli_errors_are_json_with_json_flag(self):
        code, stdout, _ = self.run_cli(
            ["tempo", str(self.scene), "-o",
             str(self.dir / "tempo.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, stdout, _ = self.run_cli(
            ["tempo", str(self.scene), "--audio",
             str(self.dir / "missing.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, _, stderr = self.run_cli(
            ["tempo", str(self.scene), "--audio-volume", "0.5"])
        self.assertEqual(code, 1)
        self.assertIn("without --audio", stderr)
        code, _, stderr = self.run_cli(
            ["tempo", str(self.scene), "--channels", "3"])
        self.assertEqual(code, 1)
        self.assertIn("channels", stderr)
        code, _, stderr = self.run_cli(
            ["tempo", str(self.scene), "--window", "0.2"])
        self.assertEqual(code, 1)
        self.assertIn("window", stderr)
        code, _, stderr = self.run_cli(
            ["tempo", str(self.scene), "--min-bpm", "180",
             "--max-bpm", "120"])
        self.assertEqual(code, 1)
        self.assertIn("max-bpm", stderr)

    def test_cli_refuses_scene_overwrite(self):
        code, _, stderr = self.run_cli(
            ["tempo", str(self.scene), "-o", str(self.scene)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)
        self.assertEqual(self.scene.read_text(), SCENE)

    def test_cli_hello_example(self):
        code, stdout, _ = self.run_cli(
            ["tempo", str(HELLO), "--json",
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["duration"], 3.0)
        self.assertTrue(data["silent"])
        self.assertIsNone(data["bpm"])


class MetaTests(unittest.TestCase):
    def test_version_and_exports(self):
        self.assertEqual(__version__, "0.34.0")
        self.assertEqual(REPORT_FORMATS, ("json", "csv", "txt"))
        self.assertEqual(TEMPO_REPORT_FORMATS, REPORT_FORMATS)
        self.assertEqual(TEMPO_SAMPLE_RATES, SAMPLE_RATES)
        self.assertIn(48000, SAMPLE_RATES)
        self.assertEqual(DEFAULT_WINDOW, 0.01)
        self.assertEqual(TEMPO_DEFAULT_WINDOW, DEFAULT_WINDOW)
        self.assertEqual(TEMPO_MAX_WINDOWS, MAX_WINDOWS)
        self.assertEqual(DEFAULT_MIN_BPM, 40.0)
        self.assertEqual(TEMPO_DEFAULT_MIN_BPM, DEFAULT_MIN_BPM)
        self.assertEqual(DEFAULT_MAX_BPM, 240.0)
        self.assertEqual(TEMPO_DEFAULT_MAX_BPM, DEFAULT_MAX_BPM)
        self.assertEqual(MIN_CONFIDENCE, 0.3)
        self.assertEqual(TEMPO_MIN_CONFIDENCE, MIN_CONFIDENCE)
        self.assertEqual(STEADY_CONFIDENCE, 0.6)
        self.assertEqual(TEMPO_STEADY_CONFIDENCE, STEADY_CONFIDENCE)
        self.assertEqual(ONSET_THRESHOLD_DBFS, -50.0)
        self.assertEqual(TEMPO_ONSET_THRESHOLD_DBFS,
                         ONSET_THRESHOLD_DBFS)
        self.assertEqual(ONSET_GATE_FRACTION, 0.05)
        self.assertEqual(TEMPO_ONSET_GATE_FRACTION,
                         ONSET_GATE_FRACTION)


if __name__ == "__main__":
    unittest.main()
