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

from reelcrew import (ZEROCROSS_RATE_BANDS, ZEROCROSS_REPORT_FORMATS,
                      ZEROCROSS_SAMPLE_RATES, __version__)
from reelcrew.audio import AudioError, AudioTrack
from reelcrew.cli import main
from reelcrew.scene import parse_scene
from reelcrew.zerocross import (RATE_BANDS, REPORT_FORMATS,
                                SAMPLE_RATES, ZerocrossError,
                                build_zerocross_command,
                                format_zerocross_csv,
                                format_zerocross_report,
                                infer_zerocross_format,
                                measure_zerocross, rate_band,
                                zerocross_pcm, zerocross_plan,
                                zerocross_verdict)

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


def tone(freq, amp=0.5, frames=48000, rate=48000):
    return [amp * math.sin(2 * math.pi * freq * i / rate)
            for i in range(frames)]


def pcm_stereo(left, right):
    return b"".join(struct.pack("<ff", l, r)
                    for l, r in zip(left, right))


def pcm_mono(values):
    return b"".join(struct.pack("<f", v) for v in values)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults(self):
        plan = zerocross_plan(self.scene)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.channels, 2)
        self.assertEqual(plan.sample_rate, 48000)
        self.assertIsNone(plan.audio)
        self.assertEqual(plan.samples, 96000)

    def test_trim_window(self):
        plan = zerocross_plan(self.scene, start=0.5, duration=1.0)
        self.assertEqual((plan.start, plan.duration), (0.5, 1.0))
        self.assertEqual(plan.samples, 48000)
        self.assertEqual(zerocross_plan(self.scene, start=1.5).duration,
                         0.5)

    def test_validation(self):
        bad = [dict(channels=3), dict(channels=True),
               dict(sample_rate=12345), dict(sample_rate="48000"),
               dict(start=-1), dict(start=2), dict(duration=0),
               dict(start=1.5, duration=1.0),
               dict(start=float("nan"))]
        for kwargs in bad:
            with self.assertRaises(ZerocrossError, msg=str(kwargs)):
                zerocross_plan(self.scene, **kwargs)
        with self.assertRaises(ZerocrossError):
            zerocross_plan("not a scene")

    def test_audio_validated_against_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "tone.wav", [0] * 8000)
            plan = zerocross_plan(self.scene, duration=1.0,
                                  audio=AudioTrack(wav, fade_out=1.0))
            self.assertIsNotNone(plan.audio)
            with self.assertRaises(AudioError):
                zerocross_plan(self.scene, duration=0.5,
                               audio=AudioTrack(wav, fade_out=1.0))

    def test_infer_zerocross_format(self):
        self.assertEqual(infer_zerocross_format("r.json"), "json")
        self.assertEqual(infer_zerocross_format("r.CSV"), "csv")
        self.assertEqual(infer_zerocross_format("r.txt"), "txt")
        for name in ("r.wav", "r", "r.md"):
            with self.assertRaises(ZerocrossError):
                infer_zerocross_format(name)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silence_command(self):
        cmd = build_zerocross_command(
            "ffmpeg", zerocross_plan(self.scene, sample_rate=RATE))
        self.assertIn("anullsrc=channel_layout=stereo"
                      f":sample_rate={RATE}", cmd)
        self.assertEqual(cmd[-5:], ["-t", "2", "-f", "f32le", "-"])

    def test_fitted_audio_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "tone.wav", [0] * 8000)
            plan = zerocross_plan(
                self.scene, duration=1.0, channels=1,
                audio=AudioTrack(wav, volume=0.5, loop=True))
            cmd = build_zerocross_command("ffmpeg", plan)
            self.assertIn("-stream_loop", cmd)
            self.assertIn(str(wav), cmd)
            joined = " ".join(cmd)
            self.assertIn("volume=0.5", joined)
            self.assertIn("apad=whole_dur=1", joined)


class ZerocrossPcmTests(unittest.TestCase):
    def test_known_tones_implied_frequency(self):
        # A pure tone crosses twice per cycle.  One second of
        # a sine starting at phase 0 holds freq-1/2 cycles'
        # worth of interior crossings (the crossings at the
        # very start/end are the boundary, not counted), so
        # the implied frequency lands within half a hertz.
        for freq, band in [(100, "bass"), (440, "low-mid"),
                           (1000, "low-mid"), (6000, "high")]:
            result = zerocross_pcm(pcm_mono(tone(freq)), 1, 48000)
            overall = result.overall
            self.assertEqual(overall.crossings, 2 * freq - 1,
                             msg=str(freq))
            self.assertEqual(overall.falling, freq)
            self.assertEqual(overall.rising, freq - 1)
            self.assertAlmostEqual(overall.crossings_per_second,
                                   2 * freq - 1, places=6)
            self.assertAlmostEqual(overall.implied_frequency_hz,
                                   freq - 0.5, places=6)
            self.assertEqual(overall.implied_band, band)
            self.assertAlmostEqual(overall.mean_interval_seconds,
                                   1.0 / (2 * freq), delta=1e-6)
            self.assertAlmostEqual(overall.min_interval_seconds,
                                   1.0 / (2 * freq), delta=1e-6)
            self.assertAlmostEqual(overall.max_interval_seconds,
                                   1.0 / (2 * freq), delta=1e-6)
            self.assertAlmostEqual(overall.longest_gap_seconds,
                                   1.0 / (2 * freq), delta=1e-6)
            self.assertAlmostEqual(overall.first_crossing,
                                   1.0 / (2 * freq), delta=1e-6)
            self.assertAlmostEqual(overall.last_crossing,
                                   1.0 - 1.0 / (2 * freq), delta=1e-6)
            self.assertEqual(result.verdict, f"{band}-rate")
            json.dumps(result.to_dict())

    def test_stereo_pooled_rate_is_per_channel_average(self):
        # 440 Hz left, 220 Hz right, one second: pooled
        # crossings sum, but the pooled rate divides by
        # channel-seconds -- the average of the channels'
        # rates, never double either one.
        result = zerocross_pcm(pcm_stereo(tone(440), tone(220)),
                               2, 48000)
        overall = result.overall
        left, right = result.channel_results
        self.assertEqual((left.crossings, right.crossings), (879, 439))
        self.assertEqual(overall.crossings, 1318)
        self.assertEqual(overall.samples, 96000)
        self.assertAlmostEqual(overall.crossings_per_second, 659.0,
                               places=6)
        self.assertAlmostEqual(overall.implied_frequency_hz, 329.5,
                               places=6)
        self.assertAlmostEqual(
            overall.crossings_per_second,
            (left.crossings_per_second
             + right.crossings_per_second) / 2, places=9)
        # Pooled intervals combine the channels' own; the
        # longest gap is the quieter-rate channel's.
        self.assertAlmostEqual(overall.mean_interval_seconds,
                               (878 / 880 + 438 / 440) / 1316,
                               delta=1e-9)
        self.assertAlmostEqual(overall.longest_gap_seconds,
                               right.longest_gap_seconds, places=12)
        self.assertAlmostEqual(overall.min_interval_seconds,
                               left.min_interval_seconds, places=12)
        self.assertAlmostEqual(overall.max_interval_seconds,
                               right.max_interval_seconds, places=12)
        self.assertIsNone(overall.channel)

    def test_identical_stereo_pools_to_same_rate(self):
        result = zerocross_pcm(pcm_stereo(tone(440), tone(440)),
                               2, 48000)
        self.assertEqual(result.overall.crossings, 2 * 879)
        self.assertAlmostEqual(result.overall.crossings_per_second,
                               879.0, places=6)
        self.assertAlmostEqual(result.overall.implied_frequency_hz,
                               439.5, places=6)

    def test_exact_zeros_never_cross_on_their_own(self):
        # Touching zero and returning to the same sign is not
        # a crossing; passing through a zero run to the other
        # sign is exactly one, interpolated between the
        # bracketing nonzero samples.
        values = [0.5, 0.0, 0.5, -0.5, 0.0, 0.0, 0.5]
        overall = zerocross_pcm(pcm_mono(values), 1, 1000).overall
        self.assertEqual(overall.crossings, 2)
        self.assertEqual((overall.rising, overall.falling), (1, 1))
        self.assertAlmostEqual(overall.first_crossing, 0.0025)
        self.assertAlmostEqual(overall.last_crossing, 0.0045)
        self.assertAlmostEqual(overall.mean_interval_seconds, 0.002)
        # Trailing stretch 4.5ms..7ms is the longest gap.
        self.assertAlmostEqual(overall.longest_gap_seconds, 0.0025)
        self.assertAlmostEqual(overall.longest_gap_start, 0.0045)
        self.assertAlmostEqual(overall.longest_gap_end, 0.007)

    def test_interpolation_between_unequal_samples(self):
        # +0.75 to -0.25 crosses three quarters of the way.
        overall = zerocross_pcm(pcm_mono([0.75, -0.25]), 1, 1000).overall
        self.assertEqual(overall.crossings, 1)
        self.assertAlmostEqual(overall.first_crossing, 0.00075)
        self.assertIsNone(overall.mean_interval_seconds)
        self.assertAlmostEqual(overall.longest_gap_seconds, 0.00125)
        self.assertAlmostEqual(overall.longest_gap_start, 0.00075)
        self.assertAlmostEqual(overall.longest_gap_end, 0.002)

    def test_silence_and_dc_are_honest(self):
        silent = zerocross_pcm(b"\x00" * 8000, 2, 48000)
        overall = silent.overall
        self.assertTrue(silent.silent)
        self.assertEqual(silent.verdict, "silence")
        self.assertEqual(overall.crossings, 0)
        self.assertEqual(overall.crossings_per_second, 0.0)
        self.assertIsNone(overall.implied_frequency_hz)
        self.assertIsNone(overall.implied_band)
        self.assertIsNone(overall.mean_interval_seconds)
        self.assertIsNone(overall.first_crossing)
        # No crossings: the whole window is the longest gap.
        self.assertAlmostEqual(overall.longest_gap_seconds,
                               silent.duration)
        self.assertEqual((overall.longest_gap_start,
                          overall.longest_gap_end),
                         (0.0, silent.duration))
        dc = zerocross_pcm(pcm_mono([0.5] * 48000), 1, 48000)
        self.assertFalse(dc.silent)
        self.assertEqual(dc.verdict, "no crossings")
        self.assertEqual(dc.overall.crossings, 0)
        self.assertIsNone(dc.implied_frequency_hz)
        self.assertEqual(dc.overall.longest_gap_seconds, 1.0)
        self.assertAlmostEqual(dc.overall.rms, 0.5)
        self.assertEqual(zerocross_verdict(0, 0.0, None), "silence")
        self.assertEqual(zerocross_verdict(0, 0.5, None),
                         "no crossings")
        self.assertEqual(zerocross_verdict(880, 0.5, 440.0),
                         "low-mid-rate")

    def test_one_crossing_and_alternating(self):
        one = zerocross_pcm(
            pcm_mono([0.5] * 50 + [-0.5] * 50), 1, 1000).overall
        self.assertEqual((one.crossings, one.falling), (1, 1))
        self.assertAlmostEqual(one.first_crossing, 0.0495)
        self.assertIsNone(one.mean_interval_seconds)
        self.assertAlmostEqual(one.implied_frequency_hz, 5.0)
        self.assertEqual(one.verdict, "sub-rate")
        alternating = zerocross_pcm(
            pcm_mono([0.5, -0.5] * 50), 1, 1000).overall
        self.assertEqual(alternating.crossings, 99)
        self.assertAlmostEqual(alternating.mean_interval_seconds,
                               0.001)
        # The trailing edge stretch beats every interval.
        self.assertAlmostEqual(alternating.longest_gap_seconds,
                               0.0015)

    def test_held_stretch_is_the_longest_gap(self):
        # A tone, a held positive stretch, then the tone
        # again: the held stretch must show as the longest
        # gap and stretch the max interval, while the mean
        # interval stays near the tone's.
        values = tone(440, frames=4800) + [0.5] * 24000 \
            + tone(440, frames=4800)
        overall = zerocross_pcm(pcm_mono(values), 1, 48000).overall
        self.assertGreater(overall.longest_gap_seconds, 0.49)
        self.assertLess(overall.longest_gap_seconds, 0.51)
        self.assertGreater(overall.max_interval_seconds, 0.49)
        self.assertLess(overall.mean_interval_seconds, 0.01)

    def test_rms_and_peak(self):
        overall = zerocross_pcm(pcm_mono(tone(440, amp=0.5)),
                                1, 48000).overall
        self.assertAlmostEqual(overall.rms, 0.5 / math.sqrt(2),
                               delta=0.01)
        self.assertAlmostEqual(overall.peak, 0.5, delta=0.01)

    def test_rate_band_edges(self):
        self.assertEqual(rate_band(0.0), "sub")
        self.assertEqual(rate_band(59.9), "sub")
        self.assertEqual(rate_band(60.0), "bass")
        self.assertEqual(rate_band(250.0), "low-mid")
        self.assertEqual(rate_band(1000.0), "mid")
        self.assertEqual(rate_band(4000.0), "high")
        self.assertEqual(rate_band(10000.0), "air")
        self.assertEqual(rate_band(24000.0), "air")

    def test_partial_sample_and_start(self):
        result = zerocross_pcm(pcm_mono(tone(440)) + b"\x00\x00",
                               1, 48000, start=10.0)
        self.assertEqual(result.frames, 48000)
        self.assertEqual(result.start, 10.0)
        self.assertEqual(result.duration, 1.0)

    def test_validation(self):
        with self.assertRaises(ZerocrossError):
            zerocross_pcm(b"", 2, 48000)
        with self.assertRaises(ZerocrossError):
            zerocross_pcm(b"\x00\x00", 2, 48000)
        with self.assertRaises(ZerocrossError):
            zerocross_pcm(b"\x00" * 8000, 3, 48000)
        with self.assertRaises(ZerocrossError):
            zerocross_pcm(b"\x00" * 8000, 2, 10)
        with self.assertRaises(ZerocrossError):
            zerocross_pcm(b"\x00" * 8000, 2, 48000, start=-1)

    def test_text_report_and_csv(self):
        result = zerocross_pcm(pcm_stereo(tone(440), tone(220)),
                               2, 48000)
        text = format_zerocross_report(result)
        self.assertIn("pooled: 1318 crossings", text)
        self.assertIn("659.0/s", text)
        self.assertIn("implied 329.5 Hz (low-mid)", text)
        self.assertIn("channel 1:", text)
        self.assertIn("verdict: low-mid-rate", text)
        rows = list(csv.reader(io.StringIO(
            format_zerocross_csv(result))))
        self.assertEqual(rows[0][:3], ["scope", "channel", "samples"])
        # Pooled + 2 channels, one row per scope.
        self.assertEqual(len(rows), 4)
        pooled = rows[1]
        self.assertEqual(pooled[0], "pooled")
        self.assertAlmostEqual(
            float(pooled[rows[0].index("crossings_per_second")]),
            659.0, places=6)
        silent = zerocross_pcm(b"\x00" * 8192, 1, 48000)
        rows = list(csv.reader(io.StringIO(
            format_zerocross_csv(silent))))
        self.assertEqual(
            rows[1][rows[0].index("implied_frequency_hz")], "")
        self.assertIn("digital silence",
                      format_zerocross_report(silent))
        dc = zerocross_pcm(pcm_mono([0.5] * 100), 1, 1000)
        self.assertIn("never crosses zero",
                      format_zerocross_report(dc))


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
        result = measure_zerocross(self.scene, sample_rate=RATE)
        self.assertTrue(result.silent)
        self.assertIsNone(result.output)
        self.assertEqual(result.duration, 2.0)
        self.assertEqual(result.verdict, "silence")
        self.assertEqual(result.crossings, 0)
        self.assertIsNone(result.to_dict()["audio"])
        self.assertIsNone(result.implied_frequency_hz)
        self.assertEqual(result.overall.longest_gap_seconds, 2.0)

    def test_fitted_audio_known_tone(self):
        wav = self.tone_wav()  # 440 Hz for 1s, padded to 2s
        # Scanned at the file's own rate: resampling an
        # abruptly-ended tone rings past its end and would
        # honestly add crossings of its own.
        result = measure_zerocross(self.scene, sample_rate=8000,
                                   channels=1, audio=AudioTrack(wav))
        # 879 crossings in the tone second, none in the
        # padded silence; the rate halves over the window.
        self.assertEqual(result.crossings, 879)
        self.assertAlmostEqual(result.crossings_per_second, 439.5,
                               delta=1.0)
        self.assertAlmostEqual(result.implied_frequency_hz, 219.75,
                               delta=1.0)
        self.assertGreater(result.overall.longest_gap_seconds, 0.99)

    def test_stereo_channels_differ(self):
        frames = 48000
        left = [round(16384 * math.sin(2 * math.pi * 440 * i / 48000))
                for i in range(frames)]
        right = [round(16384 * math.sin(2 * math.pi * 220 * i / 48000))
                 for i in range(frames)]
        wav = write_stereo_wav(self.dir / "mix.wav", left, right)
        result = measure_zerocross(self.scene, duration=1.0,
                                   audio=AudioTrack(wav))
        self.assertEqual(result.crossings, 1318)
        self.assertAlmostEqual(result.implied_frequency_hz, 329.5,
                               delta=1.0)
        self.assertEqual(result.verdict, "low-mid-rate")

    def test_missing_audio_file_is_an_error(self):
        with self.assertRaises(AudioError):
            measure_zerocross(
                self.scene, sample_rate=RATE,
                audio=AudioTrack(self.dir / "missing.wav"))

    def test_looped_audio_keeps_its_rate(self):
        wav = self.tone_wav()
        result = measure_zerocross(
            self.scene, sample_rate=RATE, channels=1,
            audio=AudioTrack(wav, loop=True))
        self.assertAlmostEqual(result.implied_frequency_hz, 439.5,
                               delta=2.0)

    def test_trim_window(self):
        result = measure_zerocross(self.scene, start=1.0, duration=1.0,
                                   sample_rate=RATE)
        self.assertEqual(result.start, 1.0)
        self.assertEqual(result.duration, 1.0)
        self.assertEqual(result.frames, RATE)

    def test_json_csv_and_txt_report_files(self):
        wav = self.tone_wav()
        out = self.dir / "zerocross.json"
        result = measure_zerocross(self.scene, out, sample_rate=8000,
                                   channels=1, audio=AudioTrack(wav))
        self.assertEqual(result.report_format, "json")
        self.assertEqual(result.size_bytes, out.stat().st_size)
        data = json.loads(out.read_text())
        self.assertTrue(data["ok"])
        self.assertEqual(data["output"], str(out))
        self.assertEqual(data["crossings"], 879)
        self.assertIn("longest_gap_seconds", data["overall"])
        csv_out = self.dir / "zerocross.csv"
        result = measure_zerocross(self.scene, csv_out,
                                   sample_rate=8000, channels=1,
                                   audio=AudioTrack(wav))
        self.assertEqual(result.report_format, "csv")
        rows = list(csv.reader(io.StringIO(csv_out.read_text())))
        self.assertEqual(len(rows), 3)  # header, pooled, channel 1
        txt = self.dir / "zerocross.txt"
        measure_zerocross(self.scene, txt, sample_rate=8000,
                          channels=1, audio=AudioTrack(wav))
        self.assertIn("crossings", txt.read_text())

    def test_extension_and_overwrite_refusals(self):
        with self.assertRaises(ZerocrossError):
            measure_zerocross(self.scene, self.dir / "zerocross.wav")
        wav = self.tone_wav()
        source = self.dir / "source.json"
        source.write_bytes(wav.read_bytes())
        with self.assertRaises(ZerocrossError):
            measure_zerocross(self.scene, source,
                              audio=AudioTrack(source))
        folder = self.dir / "folder.csv"
        folder.mkdir()
        with self.assertRaises(ZerocrossError):
            measure_zerocross(self.scene, folder)

    def test_failure_keeps_previous_report(self):
        out = self.dir / "zerocross.json"
        out.write_text("previous")
        broken = self.dir / "broken.wav"
        broken.write_bytes(b"not audio at all" * 10)
        with self.assertRaises(ZerocrossError):
            measure_zerocross(self.scene, out,
                              audio=AudioTrack(broken))
        self.assertEqual(out.read_text(), "previous")
        leftovers = [p.name for p in self.dir.iterdir()
                     if ".tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_creates_parent_folders(self):
        out = self.dir / "deep" / "nested" / "zerocross.csv"
        measure_zerocross(self.scene, out, sample_rate=RATE)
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
            ["zerocross", str(self.scene), "--audio", str(wav),
             "--channels", "1", "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        self.assertIn("pooled:", stdout)
        self.assertIn("crossings", stdout)
        self.assertIn("verdict: low-mid-rate", stdout)
        report = self.dir / "zerocross.csv"
        code, stdout, _ = self.run_cli(
            ["zerocross", str(self.scene), "-o", str(report),
             "--json", "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["silent"])
        self.assertEqual(data["verdict"], "silence")
        self.assertEqual(data["crossings"], 0)
        self.assertTrue(report.is_file())

    def test_cli_errors_are_json_with_json_flag(self):
        code, stdout, _ = self.run_cli(
            ["zerocross", str(self.scene), "-o",
             str(self.dir / "zerocross.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, stdout, _ = self.run_cli(
            ["zerocross", str(self.scene), "--audio",
             str(self.dir / "missing.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, _, stderr = self.run_cli(
            ["zerocross", str(self.scene), "--audio-volume", "0.5"])
        self.assertEqual(code, 1)
        self.assertIn("without --audio", stderr)
        code, _, stderr = self.run_cli(
            ["zerocross", str(self.scene), "--channels", "3"])
        self.assertEqual(code, 1)
        self.assertIn("channels", stderr)

    def test_cli_refuses_scene_overwrite(self):
        code, _, stderr = self.run_cli(
            ["zerocross", str(self.scene), "-o", str(self.scene)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)
        self.assertEqual(self.scene.read_text(), SCENE)

    def test_cli_hello_example(self):
        code, stdout, _ = self.run_cli(
            ["zerocross", str(HELLO), "--json",
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["duration"], 3.0)
        self.assertTrue(data["silent"])
        self.assertIsNone(data["implied_frequency_hz"])


class MetaTests(unittest.TestCase):
    def test_version_and_exports(self):
        self.assertEqual(__version__, "0.31.0")
        self.assertEqual(REPORT_FORMATS, ("json", "csv", "txt"))
        self.assertEqual(ZEROCROSS_REPORT_FORMATS, REPORT_FORMATS)
        self.assertEqual(ZEROCROSS_SAMPLE_RATES, SAMPLE_RATES)
        self.assertIn(48000, SAMPLE_RATES)
        self.assertEqual(ZEROCROSS_RATE_BANDS, RATE_BANDS)
        self.assertEqual([b[0] for b in RATE_BANDS],
                         ["sub", "bass", "low-mid", "mid", "high",
                          "air"])


if __name__ == "__main__":
    unittest.main()
