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

from reelcrew import (ENVELOPE_DEFAULT_WINDOW,
                      ENVELOPE_MAX_WINDOWS,
                      ENVELOPE_QUIET_THRESHOLD_DBFS,
                      ENVELOPE_REPORT_FORMATS,
                      ENVELOPE_SAMPLE_RATES, __version__)
from reelcrew.audio import AudioError, AudioTrack
from reelcrew.cli import main
from reelcrew.envelope import (DEFAULT_WINDOW, MAX_WINDOWS,
                               QUIET_THRESHOLD_DBFS, REPORT_FORMATS,
                               SAMPLE_RATES, EnvelopeError,
                               build_envelope_command,
                               envelope_pcm, envelope_plan,
                               envelope_verdict,
                               format_envelope_csv,
                               format_envelope_report,
                               infer_envelope_format,
                               measure_envelope)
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


def windowed(amps, frames=100):
    """Constant level per window: window RMS == |amp| exactly."""
    values = []
    for amp in amps:
        values.extend([amp] * frames)
    return values


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults(self):
        plan = envelope_plan(self.scene)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.channels, 2)
        self.assertEqual(plan.sample_rate, 48000)
        self.assertEqual(plan.window, 0.01)
        self.assertIsNone(plan.audio)
        self.assertEqual(plan.samples, 96000)
        self.assertEqual(plan.window_frames, 480)
        self.assertEqual(plan.window_count, 200)

    def test_trim_window(self):
        plan = envelope_plan(self.scene, start=0.5, duration=1.0,
                             window=0.25)
        self.assertEqual((plan.start, plan.duration), (0.5, 1.0))
        self.assertEqual(plan.samples, 48000)
        self.assertEqual(plan.window_count, 4)
        self.assertEqual(envelope_plan(self.scene, start=1.5).duration,
                         0.5)

    def test_validation(self):
        bad = [dict(channels=3), dict(channels=True),
               dict(sample_rate=12345), dict(sample_rate="48000"),
               dict(start=-1), dict(start=2), dict(duration=0),
               dict(start=1.5, duration=1.0),
               dict(start=float("nan")), dict(window=0),
               dict(window=-0.1), dict(window=float("inf")),
               dict(window="0.01"), dict(window=1e-9)]
        for kwargs in bad:
            with self.assertRaises(EnvelopeError, msg=str(kwargs)):
                envelope_plan(self.scene, **kwargs)
        with self.assertRaises(EnvelopeError):
            envelope_plan("not a scene")

    def test_audio_validated_against_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "tone.wav", [0] * 8000)
            plan = envelope_plan(self.scene, duration=1.0,
                                 audio=AudioTrack(wav, fade_out=1.0))
            self.assertIsNotNone(plan.audio)
            with self.assertRaises(AudioError):
                envelope_plan(self.scene, duration=0.5,
                              audio=AudioTrack(wav, fade_out=1.0))

    def test_infer_envelope_format(self):
        self.assertEqual(infer_envelope_format("r.json"), "json")
        self.assertEqual(infer_envelope_format("r.CSV"), "csv")
        self.assertEqual(infer_envelope_format("r.txt"), "txt")
        for name in ("r.wav", "r", "r.md"):
            with self.assertRaises(EnvelopeError):
                infer_envelope_format(name)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silence_command(self):
        cmd = build_envelope_command(
            "ffmpeg", envelope_plan(self.scene, sample_rate=RATE))
        self.assertIn("anullsrc=channel_layout=stereo"
                      f":sample_rate={RATE}", cmd)
        self.assertEqual(cmd[-5:], ["-t", "2", "-f", "f32le", "-"])

    def test_fitted_audio_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "tone.wav", [0] * 8000)
            plan = envelope_plan(
                self.scene, duration=1.0, channels=1,
                audio=AudioTrack(wav, volume=0.5, loop=True))
            cmd = build_envelope_command("ffmpeg", plan)
            self.assertIn("-stream_loop", cmd)
            self.assertIn(str(wav), cmd)
            joined = " ".join(cmd)
            self.assertIn("volume=0.5", joined)
            self.assertIn("apad=whole_dur=1", joined)


class EnvelopePcmTests(unittest.TestCase):
    # Rate 1000 with a 0.1s window is 100 frames per window,
    # and a constant level per window makes each window's
    # RMS exactly that level, so every number is known.
    def scan(self, amps, **kwargs):
        kwargs.setdefault("window", 0.1)
        return envelope_pcm(pcm_mono(windowed(amps)), 1, 1000,
                            **kwargs)

    def test_ramp_up_then_fall(self):
        amps = [0.0, 0.1, 0.2, 0.4, 0.6, 0.8, 0.95, 1.0, 0.5, 0.05]
        result = self.scan(amps)
        overall = result.overall
        self.assertEqual(overall.windows, 10)
        self.assertEqual(overall.samples, 1000)
        self.assertEqual(result.window_frames, 100)
        self.assertEqual(result.duration, 1.0)
        self.assertAlmostEqual(overall.peak, 1.0)
        self.assertAlmostEqual(overall.rms, math.sqrt(0.3365),
                               places=6)
        self.assertAlmostEqual(overall.mean_window_rms, 0.46,
                               places=6)
        self.assertAlmostEqual(overall.median_window_rms, 0.45,
                               places=6)
        self.assertEqual(overall.min_window_rms, 0.0)
        self.assertAlmostEqual(overall.min_non_silent_window_rms,
                               0.05, places=6)
        self.assertAlmostEqual(overall.max_window_rms, 1.0)
        # 1.0 over the quietest non-silent window (0.05).
        self.assertAlmostEqual(overall.dynamic_range_db,
                               20 * math.log10(20.0), places=5)
        self.assertEqual(overall.loudest_window_index, 7)
        self.assertAlmostEqual(overall.loudest_window_start, 0.7)
        self.assertAlmostEqual(overall.loudest_window_end, 0.8)
        self.assertAlmostEqual(overall.loudest_window_rms, 1.0)
        self.assertAlmostEqual(overall.loudest_window_peak, 1.0)
        # 10% of peak RMS first reached by window 1, 90% by
        # window 6: a 0.5s attack, 90% reached at 0.6s.
        self.assertAlmostEqual(overall.time_to_10_percent, 0.1)
        self.assertAlmostEqual(overall.time_to_90_percent, 0.6)
        self.assertAlmostEqual(overall.attack_seconds, 0.5)
        # After the loudest window, 0.5 is still above 10%;
        # the 0.05 window at 0.9s is the decay point.
        self.assertAlmostEqual(overall.decay_time, 0.9)
        self.assertAlmostEqual(overall.decay_seconds, 0.2)
        # Only the silent window is below -40 dBFS.
        self.assertEqual(overall.quiet_windows, 1)
        self.assertAlmostEqual(overall.quiet_window_percent, 10.0)
        self.assertEqual(result.verdict, "dynamic")
        self.assertAlmostEqual(result.attack_seconds, 0.5)
        self.assertAlmostEqual(result.decay_seconds, 0.2)
        json.dumps(result.to_dict())

    def test_decaying_exponential(self):
        # Halving every window from 0.8: the classic
        # percussive shape -- instant attack, steady decay.
        amps = [0.8 * 0.5 ** i for i in range(10)]
        overall = self.scan(amps).overall
        self.assertEqual(overall.loudest_window_index, 0)
        self.assertEqual(overall.loudest_window_start, 0.0)
        self.assertAlmostEqual(overall.max_window_rms, 0.8,
                               places=6)
        self.assertEqual(overall.time_to_10_percent, 0.0)
        self.assertEqual(overall.time_to_90_percent, 0.0)
        self.assertEqual(overall.attack_seconds, 0.0)
        # 10% of 0.8 is 0.08; windows run 0.8, 0.4, 0.2, 0.1,
        # then 0.05 at 0.4s -- the decay point.
        self.assertAlmostEqual(overall.decay_time, 0.4)
        self.assertAlmostEqual(overall.decay_seconds, 0.4)
        # Quietest non-silent window is 0.8 / 512.
        self.assertAlmostEqual(overall.min_non_silent_window_rms,
                               0.8 / 512, places=7)
        self.assertAlmostEqual(overall.dynamic_range_db,
                               20 * math.log10(512.0), places=4)
        self.assertEqual(overall.verdict, "wide-dynamic")
        # Below -40 dBFS (0.01): 0.00625, 0.003125, 0.0015625.
        self.assertEqual(overall.quiet_windows, 3)
        self.assertAlmostEqual(overall.quiet_window_percent, 30.0)
        self.assertAlmostEqual(
            overall.mean_window_rms,
            sum(amps) / 10, places=6)
        self.assertAlmostEqual(
            overall.median_window_rms,
            (amps[4] + amps[5]) / 2, places=6)

    def test_constant_level_is_steady_and_never_decays(self):
        overall = self.scan([0.5] * 10).overall
        self.assertAlmostEqual(overall.mean_window_rms, 0.5)
        self.assertAlmostEqual(overall.median_window_rms, 0.5)
        self.assertAlmostEqual(overall.dynamic_range_db, 0.0)
        self.assertEqual(overall.verdict, "steady")
        # First window wins the loudest tie; attack is 0 and
        # the level never falls to 10%, so decay is None.
        self.assertEqual(overall.loudest_window_index, 0)
        self.assertEqual(overall.attack_seconds, 0.0)
        self.assertIsNone(overall.decay_time)
        self.assertIsNone(overall.decay_seconds)
        self.assertEqual(overall.quiet_windows, 0)
        self.assertAlmostEqual(overall.rms, 0.5)
        self.assertAlmostEqual(overall.peak_dbfs,
                               20 * math.log10(0.5), places=5)

    def test_constant_tone(self):
        # A steady sine's window RMS sits at amp / sqrt(2)
        # in every 10ms window (4.4 cycles each at 440 Hz,
        # so allow the small phase wobble).
        values = [0.5 * math.sin(2 * math.pi * 440 * i / 48000)
                  for i in range(48000)]
        overall = envelope_pcm(pcm_mono(values), 1, 48000).overall
        self.assertEqual(overall.windows, 100)
        self.assertAlmostEqual(overall.mean_window_rms,
                               0.5 / math.sqrt(2), delta=0.01)
        self.assertAlmostEqual(overall.median_window_rms,
                               0.5 / math.sqrt(2), delta=0.01)
        self.assertLess(overall.dynamic_range_db, 3.0)
        self.assertEqual(overall.verdict, "steady")
        self.assertEqual(overall.quiet_windows, 0)
        self.assertIsNone(overall.decay_seconds)

    def test_silence_is_honest(self):
        result = envelope_pcm(b"\x00" * 8000, 2, 48000)
        overall = result.overall
        self.assertTrue(result.silent)
        self.assertEqual(result.verdict, "silence")
        self.assertEqual(overall.windows, 3)  # ceil(1000 / 480)
        self.assertEqual(overall.peak, 0.0)
        self.assertEqual(overall.mean_window_rms, 0.0)
        self.assertEqual(overall.median_window_rms, 0.0)
        self.assertIsNone(overall.min_non_silent_window_rms)
        self.assertIsNone(overall.dynamic_range_db)
        self.assertIsNone(overall.time_to_10_percent)
        self.assertIsNone(overall.time_to_90_percent)
        self.assertIsNone(overall.attack_seconds)
        self.assertIsNone(overall.decay_seconds)
        self.assertIsNone(overall.peak_dbfs)
        self.assertEqual(overall.loudest_window_index, 0)
        self.assertEqual(overall.quiet_windows, overall.windows)
        self.assertEqual(overall.quiet_window_percent, 100.0)
        self.assertEqual(envelope_verdict(0.0, None), "silence")
        self.assertEqual(envelope_verdict(0.5, 2.9), "steady")
        self.assertEqual(envelope_verdict(0.5, 3.0), "gentle")
        self.assertEqual(envelope_verdict(0.5, 12.0), "dynamic")
        self.assertEqual(envelope_verdict(0.5, 30.0),
                         "wide-dynamic")

    def test_stereo_pooled_windows_pool_samples(self):
        # Left loud then silent, right silent then loud: each
        # pooled window holds one loud and one silent channel,
        # so its RMS is 1/sqrt(2) and the pooled envelope is
        # flat while each channel is half quiet.
        left = windowed([1.0, 0.0])
        right = windowed([0.0, 1.0])
        result = envelope_pcm(pcm_stereo(left, right), 2, 1000,
                              window=0.1)
        overall = result.overall
        self.assertIsNone(overall.channel)
        self.assertEqual(overall.samples, 400)
        self.assertAlmostEqual(overall.max_window_rms,
                               1 / math.sqrt(2), places=6)
        self.assertAlmostEqual(overall.dynamic_range_db, 0.0)
        self.assertEqual(overall.loudest_window_index, 0)
        self.assertEqual(overall.quiet_windows, 0)
        self.assertAlmostEqual(overall.rms, 1 / math.sqrt(2),
                               places=6)
        first, second = result.channel_results
        self.assertEqual(first.loudest_window_index, 0)
        self.assertEqual(second.loudest_window_index, 1)
        self.assertAlmostEqual(second.time_to_90_percent, 0.1)
        self.assertEqual(second.attack_seconds, 0.0)
        for channel in (first, second):
            self.assertEqual(channel.quiet_windows, 1)
            self.assertAlmostEqual(channel.quiet_window_percent,
                                   50.0)
            # The silent window is excluded from the range:
            # one non-silent window, so the range is 0 dB.
            self.assertAlmostEqual(channel.dynamic_range_db, 0.0)
            self.assertAlmostEqual(
                channel.min_non_silent_window_rms, 1.0)

    def test_quiet_threshold(self):
        # -40 dBFS is 0.01: 0.011 is above it, 0.009 below.
        overall = self.scan([0.011, 0.009, 0.02, 0.0]).overall
        self.assertEqual(overall.quiet_windows, 2)
        self.assertAlmostEqual(overall.quiet_window_percent, 50.0)

    def test_partial_last_window_and_oversized_window(self):
        values = [0.2] * 200 + [0.4] * 50
        overall = envelope_pcm(pcm_mono(values), 1, 1000,
                               window=0.1).overall
        self.assertEqual(overall.windows, 3)
        self.assertEqual(overall.loudest_window_index, 2)
        self.assertAlmostEqual(overall.loudest_window_start, 0.2)
        # The short last window ends at the scan's end.
        self.assertAlmostEqual(overall.loudest_window_end, 0.25)
        self.assertAlmostEqual(overall.loudest_window_rms, 0.4,
                               places=6)
        one = envelope_pcm(pcm_mono([0.3] * 50), 1, 1000,
                           window=1.0).overall
        self.assertEqual(one.windows, 1)
        self.assertAlmostEqual(one.loudest_window_end, 0.05)
        self.assertAlmostEqual(one.dynamic_range_db, 0.0)
        self.assertEqual(one.attack_seconds, 0.0)
        self.assertIsNone(one.decay_seconds)

    def test_loudest_at_end_never_decays(self):
        overall = self.scan([0.1, 0.5, 1.0]).overall
        self.assertEqual(overall.loudest_window_index, 2)
        self.assertIsNone(overall.decay_time)
        self.assertIsNone(overall.decay_seconds)
        self.assertAlmostEqual(overall.time_to_90_percent, 0.2)
        self.assertAlmostEqual(overall.attack_seconds, 0.2)

    def test_partial_sample_and_start(self):
        result = envelope_pcm(pcm_mono(windowed([0.5] * 10))
                              + b"\x00\x00", 1, 1000, start=10.0,
                              window=0.1)
        self.assertEqual(result.frames, 1000)
        self.assertEqual(result.start, 10.0)
        self.assertEqual(result.duration, 1.0)

    def test_validation(self):
        with self.assertRaises(EnvelopeError):
            envelope_pcm(b"", 2, 48000)
        with self.assertRaises(EnvelopeError):
            envelope_pcm(b"\x00\x00", 2, 48000)
        with self.assertRaises(EnvelopeError):
            envelope_pcm(b"\x00" * 8000, 3, 48000)
        with self.assertRaises(EnvelopeError):
            envelope_pcm(b"\x00" * 8000, 2, 10)
        with self.assertRaises(EnvelopeError):
            envelope_pcm(b"\x00" * 8000, 2, 48000, start=-1)
        with self.assertRaises(EnvelopeError):
            envelope_pcm(b"\x00" * 8000, 2, 48000, window=0)

    def test_text_report_and_csv(self):
        amps = [0.0, 0.1, 0.2, 0.4, 0.6, 0.8, 0.95, 1.0, 0.5, 0.05]
        result = self.scan(amps)
        text = format_envelope_report(result)
        self.assertIn("pooled: 10 windows, loudest #7 at 0.700s",
                      text)
        self.assertIn("attack 500.0 ms (90% at 600.0 ms)", text)
        self.assertIn("decay 200.0 ms", text)
        self.assertIn("channel 1:", text)
        self.assertIn("verdict: dynamic", text)
        rows = list(csv.reader(io.StringIO(
            format_envelope_csv(result))))
        self.assertEqual(rows[0][:3], ["scope", "channel", "samples"])
        # Pooled + 1 channel, one row per scope.
        self.assertEqual(len(rows), 3)
        pooled = rows[1]
        self.assertEqual(pooled[0], "pooled")
        self.assertAlmostEqual(
            float(pooled[rows[0].index("attack_seconds")]), 0.5,
            places=6)
        self.assertAlmostEqual(
            float(pooled[rows[0].index("quiet_window_percent")]),
            10.0, places=6)
        silent = envelope_pcm(b"\x00" * 8192, 1, 48000)
        rows = list(csv.reader(io.StringIO(
            format_envelope_csv(silent))))
        self.assertEqual(
            rows[1][rows[0].index("dynamic_range_db")], "")
        self.assertEqual(rows[1][rows[0].index("decay_seconds")],
                         "")
        self.assertIn("digital silence",
                      format_envelope_report(silent))
        steady = self.scan([0.5] * 4)
        self.assertIn("never falls to 10%",
                      format_envelope_report(steady))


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
        result = measure_envelope(self.scene, sample_rate=RATE)
        self.assertTrue(result.silent)
        self.assertIsNone(result.output)
        self.assertEqual(result.duration, 2.0)
        self.assertEqual(result.verdict, "silence")
        self.assertIsNone(result.to_dict()["audio"])
        self.assertIsNone(result.attack_seconds)
        self.assertIsNone(result.dynamic_range_db)
        self.assertEqual(result.quiet_window_percent, 100.0)
        self.assertEqual(result.overall.windows, 200)

    def test_fitted_audio_tone_then_padding(self):
        wav = self.tone_wav()  # 440 Hz for 1s, padded to 2s
        # Scanned at the file's own rate, as in the zerocross
        # tests, so resampling cannot ring past the tone.
        result = measure_envelope(self.scene, sample_rate=8000,
                                  channels=1, audio=AudioTrack(wav))
        self.assertEqual(result.overall.windows, 200)
        # The loudest window is inside the tone second, the
        # envelope decays into the padded silence at ~1s, and
        # about half the windows are quiet.
        self.assertLess(result.loudest_window_start, 1.0)
        self.assertAlmostEqual(result.overall.decay_time, 1.0,
                               delta=0.05)
        self.assertAlmostEqual(result.quiet_window_percent, 50.0,
                               delta=2.0)
        self.assertAlmostEqual(result.overall.max_window_rms,
                               0.5 / math.sqrt(2), delta=0.02)
        self.assertEqual(result.attack_seconds, 0.0)

    def test_stereo_channels_differ(self):
        frames = 48000
        left = [round(16384 * math.sin(2 * math.pi * 440 * i / 48000))
                for i in range(frames)]
        right = [0] * frames
        wav = write_stereo_wav(self.dir / "mix.wav", left, right)
        result = measure_envelope(self.scene, duration=1.0,
                                  audio=AudioTrack(wav))
        first, second = result.channel_results
        self.assertFalse(first.silent)
        self.assertTrue(second.silent)
        self.assertEqual(second.verdict, "silence")
        # Pooled RMS halves the power: 0.5/sqrt(2) per window
        # in the left channel pools to 0.5/2.
        self.assertAlmostEqual(result.overall.max_window_rms, 0.25,
                               delta=0.02)

    def test_missing_audio_file_is_an_error(self):
        with self.assertRaises(AudioError):
            measure_envelope(
                self.scene, sample_rate=RATE,
                audio=AudioTrack(self.dir / "missing.wav"))

    def test_looped_audio_stays_loud(self):
        wav = self.tone_wav()
        result = measure_envelope(
            self.scene, sample_rate=RATE, channels=1,
            audio=AudioTrack(wav, loop=True))
        self.assertEqual(result.quiet_window_percent, 0.0)
        self.assertIsNone(result.decay_seconds)

    def test_trim_window(self):
        result = measure_envelope(self.scene, start=1.0, duration=1.0,
                                  sample_rate=RATE, window=0.1)
        self.assertEqual(result.start, 1.0)
        self.assertEqual(result.duration, 1.0)
        self.assertEqual(result.frames, RATE)
        self.assertEqual(result.overall.windows, 10)

    def test_json_csv_and_txt_report_files(self):
        wav = self.tone_wav()
        out = self.dir / "envelope.json"
        result = measure_envelope(self.scene, out, sample_rate=8000,
                                  channels=1, audio=AudioTrack(wav))
        self.assertEqual(result.report_format, "json")
        self.assertEqual(result.size_bytes, out.stat().st_size)
        data = json.loads(out.read_text())
        self.assertTrue(data["ok"])
        self.assertEqual(data["output"], str(out))
        self.assertIn("loudest_window_start", data["overall"])
        self.assertIn("attack_seconds", data)
        csv_out = self.dir / "envelope.csv"
        result = measure_envelope(self.scene, csv_out,
                                  sample_rate=8000, channels=1,
                                  audio=AudioTrack(wav))
        self.assertEqual(result.report_format, "csv")
        rows = list(csv.reader(io.StringIO(csv_out.read_text())))
        self.assertEqual(len(rows), 3)  # header, pooled, channel 1
        txt = self.dir / "envelope.txt"
        measure_envelope(self.scene, txt, sample_rate=8000,
                         channels=1, audio=AudioTrack(wav))
        self.assertIn("loudest", txt.read_text())

    def test_extension_and_overwrite_refusals(self):
        with self.assertRaises(EnvelopeError):
            measure_envelope(self.scene, self.dir / "envelope.wav")
        wav = self.tone_wav()
        source = self.dir / "source.json"
        source.write_bytes(wav.read_bytes())
        with self.assertRaises(EnvelopeError):
            measure_envelope(self.scene, source,
                             audio=AudioTrack(source))
        folder = self.dir / "folder.csv"
        folder.mkdir()
        with self.assertRaises(EnvelopeError):
            measure_envelope(self.scene, folder)

    def test_failure_keeps_previous_report(self):
        out = self.dir / "envelope.json"
        out.write_text("previous")
        broken = self.dir / "broken.wav"
        broken.write_bytes(b"not audio at all" * 10)
        with self.assertRaises(EnvelopeError):
            measure_envelope(self.scene, out,
                             audio=AudioTrack(broken))
        self.assertEqual(out.read_text(), "previous")
        leftovers = [p.name for p in self.dir.iterdir()
                     if ".tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_creates_parent_folders(self):
        out = self.dir / "deep" / "nested" / "envelope.csv"
        measure_envelope(self.scene, out, sample_rate=RATE)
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
            ["envelope", str(self.scene), "--audio", str(wav),
             "--channels", "1", "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        self.assertIn("pooled:", stdout)
        self.assertIn("loudest", stdout)
        self.assertIn("verdict:", stdout)
        report = self.dir / "envelope.csv"
        code, stdout, _ = self.run_cli(
            ["envelope", str(self.scene), "-o", str(report),
             "--json", "--sample-rate", str(RATE),
             "--window", "0.05"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["silent"])
        self.assertEqual(data["verdict"], "silence")
        self.assertEqual(data["window"], 0.05)
        self.assertIsNone(data["attack_seconds"])
        self.assertTrue(report.is_file())

    def test_cli_errors_are_json_with_json_flag(self):
        code, stdout, _ = self.run_cli(
            ["envelope", str(self.scene), "-o",
             str(self.dir / "envelope.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, stdout, _ = self.run_cli(
            ["envelope", str(self.scene), "--audio",
             str(self.dir / "missing.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, _, stderr = self.run_cli(
            ["envelope", str(self.scene), "--audio-volume", "0.5"])
        self.assertEqual(code, 1)
        self.assertIn("without --audio", stderr)
        code, _, stderr = self.run_cli(
            ["envelope", str(self.scene), "--channels", "3"])
        self.assertEqual(code, 1)
        self.assertIn("channels", stderr)
        code, _, stderr = self.run_cli(
            ["envelope", str(self.scene), "--window", "0"])
        self.assertEqual(code, 1)
        self.assertIn("window", stderr)

    def test_cli_refuses_scene_overwrite(self):
        code, _, stderr = self.run_cli(
            ["envelope", str(self.scene), "-o", str(self.scene)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)
        self.assertEqual(self.scene.read_text(), SCENE)

    def test_cli_hello_example(self):
        code, stdout, _ = self.run_cli(
            ["envelope", str(HELLO), "--json",
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["duration"], 3.0)
        self.assertTrue(data["silent"])
        self.assertIsNone(data["dynamic_range_db"])


class MetaTests(unittest.TestCase):
    def test_version_and_exports(self):
        self.assertEqual(__version__, "0.32.0")
        self.assertEqual(REPORT_FORMATS, ("json", "csv", "txt"))
        self.assertEqual(ENVELOPE_REPORT_FORMATS, REPORT_FORMATS)
        self.assertEqual(ENVELOPE_SAMPLE_RATES, SAMPLE_RATES)
        self.assertIn(48000, SAMPLE_RATES)
        self.assertEqual(DEFAULT_WINDOW, 0.01)
        self.assertEqual(ENVELOPE_DEFAULT_WINDOW, DEFAULT_WINDOW)
        self.assertEqual(ENVELOPE_MAX_WINDOWS, MAX_WINDOWS)
        self.assertEqual(QUIET_THRESHOLD_DBFS, -40.0)
        self.assertEqual(ENVELOPE_QUIET_THRESHOLD_DBFS,
                         QUIET_THRESHOLD_DBFS)


if __name__ == "__main__":
    unittest.main()
