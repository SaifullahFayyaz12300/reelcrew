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

from reelcrew import (SPECTRUM_BANDS, SPECTRUM_DEFAULT_FFT_SIZE,
                      SPECTRUM_MAX_FFT_SIZE, SPECTRUM_MIN_FFT_SIZE,
                      SPECTRUM_REPORT_FORMATS,
                      SPECTRUM_ROLLOFF_FRACTION, SPECTRUM_SAMPLE_RATES,
                      __version__)
from reelcrew.audio import AudioError, AudioTrack
from reelcrew.cli import main
from reelcrew.scene import parse_scene
from reelcrew.spectrum import (BANDS, DEFAULT_FFT_SIZE, MAX_FFT_SIZE,
                               MIN_FFT_SIZE, REPORT_FORMATS,
                               ROLLOFF_FRACTION, SAMPLE_RATES,
                               SpectrumError, band_for_frequency,
                               build_spectrum_command,
                               format_spectrum_csv,
                               format_spectrum_report,
                               infer_spectrum_format, measure_spectrum,
                               spectrum_pcm, spectrum_plan,
                               spectrum_verdict)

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


def tone(freq, amp=0.5, frames=4096, rate=48000):
    return [amp * math.sin(2 * math.pi * freq * i / rate)
            for i in range(frames)]


def mix(*parts, frames=48000, rate=48000):
    """Sum (freq, amp) sine parts into one sample list."""
    return [sum(amp * math.sin(2 * math.pi * freq * i / rate)
                for freq, amp in parts) for i in range(frames)]


def pcm_stereo(left, right):
    return b"".join(struct.pack("<ff", l, r)
                    for l, r in zip(left, right))


def pcm_mono(values):
    return b"".join(struct.pack("<f", v) for v in values)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults(self):
        plan = spectrum_plan(self.scene)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.channels, 2)
        self.assertEqual(plan.sample_rate, 48000)
        self.assertEqual(plan.fft_size, 4096)
        self.assertIsNone(plan.audio)
        self.assertEqual(plan.samples, 96000)
        self.assertEqual(plan.segment_count, 24)
        self.assertAlmostEqual(plan.frequency_resolution, 11.71875)
        self.assertEqual(plan.nyquist, 24000.0)

    def test_trim_window_and_fft_size(self):
        plan = spectrum_plan(self.scene, start=0.5, duration=1.0,
                             fft_size=1024)
        self.assertEqual((plan.start, plan.duration), (0.5, 1.0))
        self.assertEqual(plan.segment_count, 47)
        self.assertEqual(spectrum_plan(self.scene, start=1.5).duration,
                         0.5)

    def test_validation(self):
        bad = [dict(channels=3), dict(channels=True),
               dict(sample_rate=12345), dict(sample_rate="48000"),
               dict(fft_size=1000), dict(fft_size=128),
               dict(fft_size=131072), dict(fft_size=4096.0),
               dict(fft_size=True), dict(fft_size="4096"),
               dict(start=-1), dict(start=2), dict(duration=0),
               dict(start=1.5, duration=1.0),
               dict(start=float("nan"))]
        for kwargs in bad:
            with self.assertRaises(SpectrumError, msg=str(kwargs)):
                spectrum_plan(self.scene, **kwargs)
        with self.assertRaises(SpectrumError):
            spectrum_plan("not a scene")

    def test_audio_validated_against_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "tone.wav", [0] * 8000)
            plan = spectrum_plan(self.scene, duration=1.0,
                                 audio=AudioTrack(wav, fade_out=1.0))
            self.assertIsNotNone(plan.audio)
            with self.assertRaises(AudioError):
                spectrum_plan(self.scene, duration=0.5,
                              audio=AudioTrack(wav, fade_out=1.0))

    def test_infer_spectrum_format(self):
        self.assertEqual(infer_spectrum_format("r.json"), "json")
        self.assertEqual(infer_spectrum_format("r.CSV"), "csv")
        self.assertEqual(infer_spectrum_format("r.txt"), "txt")
        for name in ("r.wav", "r", "r.md"):
            with self.assertRaises(SpectrumError):
                infer_spectrum_format(name)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silence_command(self):
        cmd = build_spectrum_command(
            "ffmpeg", spectrum_plan(self.scene, sample_rate=RATE))
        self.assertIn("anullsrc=channel_layout=stereo"
                      f":sample_rate={RATE}", cmd)
        self.assertEqual(cmd[-5:], ["-t", "2", "-f", "f32le", "-"])

    def test_fitted_audio_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "tone.wav", [0] * 8000)
            plan = spectrum_plan(
                self.scene, duration=1.0, channels=1,
                audio=AudioTrack(wav, volume=0.5, loop=True))
            cmd = build_spectrum_command("ffmpeg", plan)
            self.assertIn("-stream_loop", cmd)
            self.assertIn(str(wav), cmd)
            joined = " ".join(cmd)
            self.assertIn("volume=0.5", joined)
            self.assertIn("apad=whole_dur=1", joined)


class SpectrumPcmTests(unittest.TestCase):
    def test_each_band_tone_lands_in_its_band(self):
        # Bin-aligned tones (resolution 48000/4096 = 11.71875
        # Hz) well inside each band: essentially all the
        # energy must land in that band, the dominant bin is
        # the tone itself, and the centroid sits on it.
        cases = [(46.875, "sub"), (140.625, "bass"),
                 (468.75, "low-mid"), (1875.0, "mid"),
                 (5625.0, "high"), (14062.5, "air")]
        for freq, band in cases:
            result = spectrum_pcm(pcm_mono(tone(freq)), 1, 48000)
            overall = result.overall
            self.assertEqual(overall.dominant_frequency_hz, freq,
                             msg=band)
            self.assertEqual(overall.dominant_band, band)
            self.assertGreater(overall.band(band).share_percent, 99.0,
                               msg=band)
            self.assertAlmostEqual(overall.centroid_hz, freq,
                                   delta=1.0, msg=band)
            self.assertAlmostEqual(
                sum(b.share for b in overall.bands), 1.0, places=9)
            self.assertEqual(result.verdict, f"{band}-dominant")
            json.dumps(result.to_dict())

    def test_known_mix_shares_centroid_and_dominant(self):
        # Energy goes as amplitude squared: 0.6^2 bass vs
        # 0.3^2 mid and 0.3^2 high across the channels is
        # 80/10/10 pooled; centroids are the energy-weighted
        # mean frequencies.
        left = mix((120, 0.6), (2000, 0.3))
        right = mix((120, 0.6), (8000, 0.3))
        result = spectrum_pcm(pcm_stereo(left, right), 2, 48000)
        overall = result.overall
        self.assertAlmostEqual(overall.band("bass").share_percent,
                               80.0, delta=0.5)
        self.assertAlmostEqual(overall.band("mid").share_percent,
                               10.0, delta=0.5)
        self.assertAlmostEqual(overall.band("high").share_percent,
                               10.0, delta=0.5)
        self.assertAlmostEqual(overall.centroid_hz, 1096.0, delta=5.0)
        # 120 Hz is not bin-aligned; the nearest bin is
        # 10 * 11.71875 = 117.1875 Hz.
        self.assertEqual(overall.dominant_frequency_hz, 117.1875)
        self.assertEqual(overall.dominant_band, "bass")
        self.assertEqual(result.verdict, "bass-dominant")
        chan_left, chan_right = result.channel_results
        self.assertAlmostEqual(chan_left.centroid_hz, 496.0, delta=5.0)
        self.assertAlmostEqual(chan_right.centroid_hz, 1696.0,
                               delta=5.0)
        self.assertAlmostEqual(chan_left.band("mid").share_percent,
                               20.0, delta=0.5)
        self.assertAlmostEqual(chan_right.band("high").share_percent,
                               20.0, delta=0.5)
        self.assertIsNone(overall.channel)
        self.assertEqual(overall.samples, 96000)
        self.assertEqual(result.segments, 12)

    def test_equal_tones_split_energy(self):
        values = mix((140.625, 0.4), (1875.0, 0.4), frames=4096)
        overall = spectrum_pcm(pcm_mono(values), 1, 48000).overall
        self.assertAlmostEqual(overall.band("bass").share_percent,
                               50.0, delta=1.0)
        self.assertAlmostEqual(overall.band("mid").share_percent,
                               50.0, delta=1.0)
        self.assertAlmostEqual(overall.centroid_hz,
                               (140.625 + 1875.0) / 2, delta=5.0)
        self.assertAlmostEqual(overall.band("bass").level_db,
                               10 * math.log10(0.5), delta=0.1)
        # 85% of the energy is only reached in the mid tone.
        self.assertGreater(overall.rolloff_hz, 1000.0)
        self.assertLess(overall.rolloff_hz, 2500.0)
        self.assertGreater(overall.bandwidth_hz, 500.0)

    def test_pooled_is_energy_weighted_not_averaged(self):
        # A loud bass channel and a quiet air channel: pooled
        # shares follow energy (0.8^2 vs 0.2^2 = 94/6), not
        # the 50/50 average of the channels' shares.
        left = tone(140.625, amp=0.8, frames=8192)
        right = tone(14062.5, amp=0.2, frames=8192)
        result = spectrum_pcm(pcm_stereo(left, right), 2, 48000)
        self.assertAlmostEqual(
            result.overall.band("bass").share_percent, 94.1, delta=1.0)
        self.assertAlmostEqual(
            result.channel_results[1].band("air").share_percent,
            100.0, delta=1.0)

    def test_silence_is_honest_zeros(self):
        result = spectrum_pcm(b"\x00" * 16384, 2, 48000)
        overall = result.overall
        self.assertTrue(result.silent)
        self.assertEqual(result.verdict, "silence")
        self.assertIsNone(overall.centroid_hz)
        self.assertIsNone(overall.bandwidth_hz)
        self.assertIsNone(overall.rolloff_hz)
        self.assertIsNone(overall.dominant_frequency_hz)
        self.assertIsNone(overall.dominant_band)
        self.assertEqual(overall.dominant_share, 0.0)
        self.assertTrue(all(b.share == 0.0 and b.level_db is None
                            for b in overall.bands))
        self.assertEqual(spectrum_verdict(None, 0.0), "silence")
        self.assertEqual(spectrum_verdict("bass", 1.0),
                         "bass-dominant")

    def test_dc_and_nyquist(self):
        dc = spectrum_pcm(pcm_mono([0.5] * 4096), 1, 48000).overall
        self.assertEqual(dc.dominant_frequency_hz, 0.0)
        self.assertEqual(dc.dominant_band, "sub")
        self.assertGreater(dc.band("sub").share_percent, 99.0)
        nyquist = spectrum_pcm(
            pcm_mono([0.5, -0.5] * 2048), 1, 48000).overall
        self.assertEqual(nyquist.dominant_frequency_hz, 24000.0)
        self.assertEqual(nyquist.dominant_band, "air")
        self.assertGreater(nyquist.band("air").share_percent, 99.0)

    def test_low_sample_rate_clips_bands(self):
        # At 8000 Hz, Nyquist is 4000: high/air are clipped
        # empty and every share still sums to 100%.
        values = tone(1875.0, frames=4096, rate=8000)
        result = spectrum_pcm(pcm_mono(values), 1, 8000)
        overall = result.overall
        self.assertEqual(overall.band("high").share, 0.0)
        self.assertEqual(overall.band("air").share, 0.0)
        self.assertEqual(overall.band("air").low_hz, 4000.0)
        self.assertEqual(overall.band("air").high_hz, 4000.0)
        self.assertAlmostEqual(
            sum(b.share for b in overall.bands), 1.0, places=9)
        self.assertGreater(overall.band("mid").share_percent, 90.0)

    def test_short_signal_and_partial_sample(self):
        # Shorter than one FFT segment: one zero-padded
        # segment, still finds the tone's band.
        result = spectrum_pcm(pcm_mono(tone(468.75, frames=1000)),
                              1, 48000)
        self.assertEqual(result.segments, 1)
        self.assertEqual(result.frames, 1000)
        self.assertEqual(result.overall.dominant_band, "low-mid")
        padded = spectrum_pcm(pcm_mono(tone(468.75)) + b"\x00\x00",
                              1, 48000, start=10.0)
        self.assertEqual(padded.frames, 4096)
        self.assertEqual(padded.start, 10.0)

    def test_rms_and_peak(self):
        overall = spectrum_pcm(
            pcm_mono(tone(468.75, amp=0.5)), 1, 48000).overall
        self.assertAlmostEqual(overall.rms, 0.5 / math.sqrt(2),
                               delta=0.01)
        self.assertAlmostEqual(overall.peak, 0.5, delta=0.01)

    def test_band_for_frequency_edges(self):
        self.assertEqual(band_for_frequency(0.0), "sub")
        self.assertEqual(band_for_frequency(59.9), "sub")
        self.assertEqual(band_for_frequency(60.0), "bass")
        self.assertEqual(band_for_frequency(250.0), "low-mid")
        self.assertEqual(band_for_frequency(1000.0), "mid")
        self.assertEqual(band_for_frequency(4000.0), "high")
        self.assertEqual(band_for_frequency(10000.0), "air")
        self.assertEqual(band_for_frequency(24000.0), "air")

    def test_validation(self):
        with self.assertRaises(SpectrumError):
            spectrum_pcm(b"", 2, 48000)
        with self.assertRaises(SpectrumError):
            spectrum_pcm(b"\x00\x00", 2, 48000)
        with self.assertRaises(SpectrumError):
            spectrum_pcm(b"\x00" * 8000, 3, 48000)
        with self.assertRaises(SpectrumError):
            spectrum_pcm(b"\x00" * 8000, 2, 10)
        with self.assertRaises(SpectrumError):
            spectrum_pcm(b"\x00" * 8000, 2, 48000, fft_size=1000)
        with self.assertRaises(SpectrumError):
            spectrum_pcm(b"\x00" * 8000, 2, 48000, start=-1)

    def test_text_report_and_csv(self):
        left = mix((120, 0.6), (2000, 0.3))
        right = mix((120, 0.6), (8000, 0.3))
        result = spectrum_pcm(pcm_stereo(left, right), 2, 48000)
        text = format_spectrum_report(result)
        self.assertIn("pooled: sub", text)
        self.assertIn("bass 80.0%", text)
        self.assertIn("centroid 1096.0 Hz", text)
        self.assertIn("channel 1:", text)
        self.assertIn("verdict: bass-dominant", text)
        rows = list(csv.reader(io.StringIO(
            format_spectrum_csv(result))))
        self.assertEqual(rows[0][:3], ["scope", "channel", "band"])
        # Pooled + 2 channels, one row per band each.
        self.assertEqual(len(rows), 1 + 3 * len(BANDS))
        bass = [r for r in rows[1:]
                if r[0] == "pooled" and r[2] == "bass"][0]
        self.assertAlmostEqual(
            float(bass[rows[0].index("share_percent")]), 80.0,
            delta=0.5)
        silent = spectrum_pcm(b"\x00" * 8192, 1, 48000)
        rows = list(csv.reader(io.StringIO(
            format_spectrum_csv(silent))))
        self.assertEqual(rows[1][rows[0].index("centroid_hz")], "")
        self.assertIn("digital silence",
                      format_spectrum_report(silent))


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
        result = measure_spectrum(self.scene, sample_rate=RATE)
        self.assertTrue(result.silent)
        self.assertIsNone(result.output)
        self.assertEqual(result.duration, 2.0)
        self.assertEqual(result.verdict, "silence")
        self.assertIsNone(result.to_dict()["audio"])
        self.assertIsNone(result.centroid_hz)

    def test_fitted_audio_known_tone(self):
        wav = self.tone_wav()  # 440 Hz: low-mid
        result = measure_spectrum(self.scene, sample_rate=RATE,
                                  channels=1, audio=AudioTrack(wav))
        self.assertEqual(result.dominant_band, "low-mid")
        self.assertAlmostEqual(result.dominant_frequency_hz, 440.0,
                               delta=10.0)
        self.assertGreater(
            result.overall.band("low-mid").share_percent, 90.0)
        self.assertAlmostEqual(result.centroid_hz, 440.0, delta=25.0)

    def test_stereo_channels_differ(self):
        frames = 48000
        left = [round(19660 * math.sin(2 * math.pi * 120 * i / 48000)
                      + 9830 * math.sin(2 * math.pi * 2000 * i / 48000))
                for i in range(frames)]
        right = [round(19660 * math.sin(2 * math.pi * 120 * i / 48000)
                       + 9830 * math.sin(2 * math.pi * 8000 * i / 48000))
                 for i in range(frames)]
        wav = write_stereo_wav(self.dir / "mix.wav", left, right)
        result = measure_spectrum(self.scene, duration=1.0,
                                  audio=AudioTrack(wav))
        self.assertAlmostEqual(
            result.overall.band("bass").share_percent, 80.0, delta=1.0)
        self.assertAlmostEqual(result.centroid_hz, 1096.0, delta=10.0)
        self.assertEqual(result.dominant_band, "bass")

    def test_missing_audio_file_is_an_error(self):
        with self.assertRaises(AudioError):
            measure_spectrum(
                self.scene, sample_rate=RATE,
                audio=AudioTrack(self.dir / "missing.wav"))

    def test_looped_audio_keeps_its_spectrum(self):
        wav = self.tone_wav()
        result = measure_spectrum(
            self.scene, sample_rate=RATE, channels=1,
            audio=AudioTrack(wav, loop=True))
        self.assertEqual(result.dominant_band, "low-mid")
        self.assertGreater(
            result.overall.band("low-mid").share_percent, 90.0)

    def test_trim_window(self):
        result = measure_spectrum(self.scene, start=1.0, duration=1.0,
                                  sample_rate=RATE)
        self.assertEqual(result.start, 1.0)
        self.assertEqual(result.duration, 1.0)
        self.assertEqual(result.frames, RATE)

    def test_json_csv_and_txt_report_files(self):
        wav = self.tone_wav()
        out = self.dir / "spectrum.json"
        result = measure_spectrum(self.scene, out, sample_rate=RATE,
                                  channels=1, audio=AudioTrack(wav))
        self.assertEqual(result.report_format, "json")
        self.assertEqual(result.size_bytes, out.stat().st_size)
        data = json.loads(out.read_text())
        self.assertTrue(data["ok"])
        self.assertEqual(data["output"], str(out))
        self.assertEqual(data["dominant_band"], "low-mid")
        self.assertIn("bands", data["overall"])
        self.assertEqual(len(data["bands"]), len(BANDS))
        csv_out = self.dir / "spectrum.csv"
        result = measure_spectrum(self.scene, csv_out,
                                  sample_rate=RATE, channels=1,
                                  audio=AudioTrack(wav))
        self.assertEqual(result.report_format, "csv")
        rows = list(csv.reader(io.StringIO(csv_out.read_text())))
        self.assertEqual(len(rows), 1 + 2 * len(BANDS))
        txt = self.dir / "spectrum.txt"
        measure_spectrum(self.scene, txt, sample_rate=RATE,
                         channels=1, audio=AudioTrack(wav))
        self.assertIn("verdict: low-mid-dominant", txt.read_text())

    def test_extension_and_overwrite_refusals(self):
        with self.assertRaises(SpectrumError):
            measure_spectrum(self.scene, self.dir / "spectrum.wav")
        wav = self.tone_wav()
        source = self.dir / "source.json"
        source.write_bytes(wav.read_bytes())
        with self.assertRaises(SpectrumError):
            measure_spectrum(self.scene, source,
                             audio=AudioTrack(source))
        folder = self.dir / "folder.csv"
        folder.mkdir()
        with self.assertRaises(SpectrumError):
            measure_spectrum(self.scene, folder)

    def test_failure_keeps_previous_report(self):
        out = self.dir / "spectrum.json"
        out.write_text("previous")
        broken = self.dir / "broken.wav"
        broken.write_bytes(b"not audio at all" * 10)
        with self.assertRaises(SpectrumError):
            measure_spectrum(self.scene, out,
                             audio=AudioTrack(broken))
        self.assertEqual(out.read_text(), "previous")
        leftovers = [p.name for p in self.dir.iterdir()
                     if ".tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_creates_parent_folders(self):
        out = self.dir / "deep" / "nested" / "spectrum.csv"
        measure_spectrum(self.scene, out, sample_rate=RATE)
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
            ["spectrum", str(self.scene), "--audio", str(wav),
             "--channels", "1", "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        self.assertIn("pooled: sub", stdout)
        self.assertIn("verdict: low-mid-dominant", stdout)
        report = self.dir / "spectrum.csv"
        code, stdout, _ = self.run_cli(
            ["spectrum", str(self.scene), "-o", str(report),
             "--json", "--sample-rate", str(RATE),
             "--fft-size", "1024"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["silent"])
        self.assertEqual(data["verdict"], "silence")
        self.assertEqual(data["fft_size"], 1024)
        self.assertTrue(report.is_file())

    def test_cli_errors_are_json_with_json_flag(self):
        code, stdout, _ = self.run_cli(
            ["spectrum", str(self.scene), "-o",
             str(self.dir / "spectrum.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, stdout, _ = self.run_cli(
            ["spectrum", str(self.scene), "--audio",
             str(self.dir / "missing.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, _, stderr = self.run_cli(
            ["spectrum", str(self.scene), "--audio-volume", "0.5"])
        self.assertEqual(code, 1)
        self.assertIn("without --audio", stderr)
        code, _, stderr = self.run_cli(
            ["spectrum", str(self.scene), "--fft-size", "1000"])
        self.assertEqual(code, 1)
        self.assertIn("fft-size", stderr)
        code, _, stderr = self.run_cli(
            ["spectrum", str(self.scene), "--channels", "3"])
        self.assertEqual(code, 1)
        self.assertIn("channels", stderr)

    def test_cli_refuses_scene_overwrite(self):
        code, _, stderr = self.run_cli(
            ["spectrum", str(self.scene), "-o", str(self.scene)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)
        self.assertEqual(self.scene.read_text(), SCENE)

    def test_cli_hello_example(self):
        code, stdout, _ = self.run_cli(
            ["spectrum", str(HELLO), "--json",
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["duration"], 3.0)
        self.assertTrue(data["silent"])
        self.assertIsNone(data["centroid_hz"])


class MetaTests(unittest.TestCase):
    def test_version_and_exports(self):
        self.assertEqual(__version__, "0.31.0")
        self.assertEqual(REPORT_FORMATS, ("json", "csv", "txt"))
        self.assertEqual(SPECTRUM_REPORT_FORMATS, REPORT_FORMATS)
        self.assertEqual(SPECTRUM_SAMPLE_RATES, SAMPLE_RATES)
        self.assertIn(48000, SAMPLE_RATES)
        self.assertEqual(DEFAULT_FFT_SIZE, 4096)
        self.assertEqual(SPECTRUM_DEFAULT_FFT_SIZE, DEFAULT_FFT_SIZE)
        self.assertEqual(SPECTRUM_MIN_FFT_SIZE, MIN_FFT_SIZE)
        self.assertEqual(SPECTRUM_MAX_FFT_SIZE, MAX_FFT_SIZE)
        self.assertEqual(SPECTRUM_BANDS, BANDS)
        self.assertEqual([b[0] for b in BANDS],
                         ["sub", "bass", "low-mid", "mid", "high",
                          "air"])
        self.assertEqual(SPECTRUM_ROLLOFF_FRACTION, ROLLOFF_FRACTION)


if __name__ == "__main__":
    unittest.main()
