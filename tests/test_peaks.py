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

from reelcrew import (DEFAULT_WINDOW, PEAKS_MAX_WINDOWS,
                      PEAKS_REPORT_FORMATS, PEAKS_SAMPLE_RATES,
                      __version__)
from reelcrew.audio import AudioError, AudioTrack
from reelcrew.cli import main
from reelcrew.peaks import (MAX_WINDOWS, REPORT_FORMATS, SAMPLE_RATES,
                            PeaksError, build_peaks_command,
                            format_peaks_csv, format_peaks_report,
                            infer_peaks_format, measure_peaks,
                            peaks_pcm, peaks_plan)
from reelcrew.scene import parse_scene

SCENE = ('<section class="scene" data-width="160" data-height="90" '
         'data-fps="10" data-duration="2" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="2" '
         'data-x="0" data-y="35" data-w="40" data-h="20" '
         'data-color="#f2c14e"></div></section>')

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"
FFMPEG = shutil.which("ffmpeg")
RATE = 16000


def write_wav(path, seconds=1.0, rate=8000, amplitude=8000, channels=1):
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


def pcm_sine(amplitude=0.5, seconds=1.0, rate=RATE, channels=2,
             freq=1000):
    frames = []
    for i in range(int(seconds * rate)):
        value = amplitude * math.sin(2 * math.pi * freq * i / rate)
        frames.append(struct.pack("<f", value) * channels)
    return b"".join(frames)


def pcm_constant(value=0.5, seconds=1.0, rate=RATE, channels=2):
    return struct.pack("<f", value) * (channels * int(seconds * rate))


def pcm_silence(seconds=1.0, rate=RATE, channels=2):
    return b"\x00" * (4 * channels * int(seconds * rate))


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults(self):
        plan = peaks_plan(self.scene)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.channels, 2)
        self.assertEqual(plan.sample_rate, 48000)
        self.assertEqual(plan.window, 0.1)
        self.assertIsNone(plan.audio)
        self.assertEqual(plan.samples, 96000)
        self.assertEqual(plan.window_frames, 4800)
        self.assertEqual(plan.window_count, 20)

    def test_trim_window_and_short_last_window(self):
        plan = peaks_plan(self.scene, start=0.5, duration=1.0,
                          window=0.3)
        self.assertEqual((plan.start, plan.duration), (0.5, 1.0))
        self.assertEqual(plan.window_count, 4)
        self.assertEqual(peaks_plan(self.scene, start=1.5).duration,
                         0.5)
        # A window longer than the scan is one short window.
        plan = peaks_plan(self.scene, window=10.0)
        self.assertEqual(plan.window_count, 1)

    def test_validation(self):
        bad = [dict(channels=3), dict(channels=True),
               dict(sample_rate=12345), dict(sample_rate="48000"),
               dict(window=0), dict(window=-0.1),
               dict(window="tenth"), dict(window=float("inf")),
               dict(window=True), dict(start=-1), dict(start=2),
               dict(duration=0), dict(start=1.5, duration=1.0),
               dict(start=float("nan")),
               # 2s at a microsecond window is over the cap.
               dict(window=0.000001)]
        for kwargs in bad:
            with self.assertRaises(PeaksError, msg=str(kwargs)):
                peaks_plan(self.scene, **kwargs)
        with self.assertRaises(PeaksError):
            peaks_plan("not a scene")

    def test_audio_validated_against_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav")
            plan = peaks_plan(self.scene, duration=1.0,
                              audio=AudioTrack(tone, fade_out=1.0))
            self.assertIsNotNone(plan.audio)
            with self.assertRaises(AudioError):
                peaks_plan(self.scene, duration=0.5,
                           audio=AudioTrack(tone, fade_out=1.0))

    def test_infer_peaks_format(self):
        self.assertEqual(infer_peaks_format("r.json"), "json")
        self.assertEqual(infer_peaks_format("r.CSV"), "csv")
        self.assertEqual(infer_peaks_format("r.txt"), "txt")
        for name in ("r.wav", "r", "r.md"):
            with self.assertRaises(PeaksError):
                infer_peaks_format(name)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silence_command(self):
        cmd = build_peaks_command(
            "ffmpeg", peaks_plan(self.scene, sample_rate=RATE))
        self.assertIn("anullsrc=channel_layout=stereo"
                      f":sample_rate={RATE}", cmd)
        self.assertEqual(cmd[-5:], ["-t", "2", "-f", "f32le", "-"])

    def test_fitted_audio_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav")
            plan = peaks_plan(
                self.scene, duration=1.0, channels=1,
                audio=AudioTrack(tone, volume=0.5, loop=True))
            cmd = build_peaks_command("ffmpeg", plan)
            self.assertIn("-stream_loop", cmd)
            self.assertIn(str(tone), cmd)
            joined = " ".join(cmd)
            self.assertIn("volume=0.5", joined)
            self.assertIn("apad=whole_dur=1", joined)


class PeaksPcmTests(unittest.TestCase):
    def test_window_levels_peak_and_rms(self):
        data = (pcm_constant(0.5, seconds=0.5)
                + pcm_silence(0.5)
                + pcm_constant(-0.25, seconds=0.5)
                + pcm_sine(0.8, seconds=0.5))
        result = peaks_pcm(data, 2, RATE, window=0.5)
        self.assertEqual(result.window_count, 4)
        first, second, third, fourth = result.windows
        self.assertEqual((first.index, first.start, first.end,
                          first.duration, first.frames),
                         (0, 0.0, 0.5, 0.5, RATE // 2))
        self.assertAlmostEqual(first.peak, 0.5, places=6)
        self.assertAlmostEqual(first.rms, 0.5, places=6)
        self.assertAlmostEqual(first.peak_dbfs, -6.0206, places=3)
        self.assertEqual(first.channel_peaks, (0.5, 0.5))
        self.assertEqual(second.peak, 0.0)
        self.assertEqual(second.rms, 0.0)
        self.assertIsNone(second.peak_dbfs)
        self.assertIsNone(second.rms_dbfs)
        self.assertAlmostEqual(third.peak, 0.25, places=6)
        self.assertAlmostEqual(third.rms, 0.25, places=6)
        self.assertAlmostEqual(fourth.peak, 0.8, delta=0.01)
        self.assertAlmostEqual(fourth.rms, 0.8 / math.sqrt(2),
                               delta=0.01)
        self.assertAlmostEqual(result.peak, 0.8, delta=0.01)
        self.assertEqual(result.loudest_window, 3)
        self.assertFalse(result.silent)
        json.dumps(result.to_dict())

    def test_short_last_window(self):
        result = peaks_pcm(pcm_constant(0.5, seconds=1.0), 2, RATE,
                           window=0.3)
        self.assertEqual(result.window_count, 4)
        last = result.windows[-1]
        self.assertAlmostEqual(last.start, 0.9, places=6)
        self.assertAlmostEqual(last.end, 1.0, places=6)
        self.assertAlmostEqual(last.duration, 0.1, places=6)
        self.assertEqual(last.frames, RATE // 10)
        self.assertEqual(sum(w.frames for w in result.windows), RATE)

    def test_window_longer_than_data_is_one_window(self):
        result = peaks_pcm(pcm_constant(0.5, seconds=0.5, channels=1),
                           1, RATE,
                           window=10.0)
        self.assertEqual(result.window_count, 1)
        self.assertEqual(result.windows[0].duration, 0.5)
        self.assertEqual(result.window_frames, 10 * RATE)

    def test_silence_everywhere(self):
        result = peaks_pcm(pcm_silence(2.0), 2, RATE)
        self.assertTrue(result.silent)
        self.assertEqual(result.window_count, 20)
        self.assertEqual(result.peak, 0.0)
        self.assertEqual(result.rms, 0.0)
        self.assertIsNone(result.peak_dbfs)
        self.assertEqual(result.loudest_window, 0)

    def test_mono_and_one_silent_channel(self):
        mono = peaks_pcm(pcm_constant(0.5, channels=1), 1, RATE,
                         window=1.0)
        self.assertEqual(mono.windows[0].channel_peaks, (0.5,))
        frames = []
        for i in range(RATE):
            value = 0.5 * math.sin(2 * math.pi * 1000 * i / RATE)
            frames.append(struct.pack("<ff", 0.0, value))
        result = peaks_pcm(b"".join(frames), 2, RATE, window=1.0)
        window = result.windows[0]
        self.assertEqual(window.channel_peaks[0], 0.0)
        self.assertEqual(window.channel_rms[0], 0.0)
        self.assertAlmostEqual(window.channel_peaks[1], 0.5,
                               delta=0.01)
        # Overall RMS pools both channels, so it sits below the
        # loud channel's own RMS.
        self.assertAlmostEqual(
            window.rms, window.channel_rms[1] / math.sqrt(2),
            delta=0.01)
        self.assertAlmostEqual(window.peak, window.channel_peaks[1],
                               places=6)

    def test_start_offsets_windows_into_scene_seconds(self):
        result = peaks_pcm(pcm_constant(seconds=1.0), 2, RATE,
                           window=0.5, start=10.0)
        self.assertEqual(result.start, 10.0)
        self.assertEqual((result.windows[0].start,
                          result.windows[0].end), (10.0, 10.5))
        self.assertEqual((result.windows[1].start,
                          result.windows[1].end), (10.5, 11.0))

    def test_partial_trailing_sample_ignored(self):
        result = peaks_pcm(pcm_silence(1.0) + b"\x00\x00", 2, RATE)
        self.assertEqual(result.frames, RATE)

    def test_validation(self):
        with self.assertRaises(PeaksError):
            peaks_pcm(b"", 2, RATE)
        with self.assertRaises(PeaksError):
            peaks_pcm(pcm_silence(), 3, RATE)
        with self.assertRaises(PeaksError):
            peaks_pcm(pcm_silence(), 2, 10)
        with self.assertRaises(PeaksError):
            peaks_pcm(pcm_silence(), 2, RATE, window=0)
        with self.assertRaises(PeaksError):
            peaks_pcm(pcm_silence(), 2, RATE, start=-1)

    def test_text_report_and_csv(self):
        data = pcm_constant(0.5, seconds=0.5) + pcm_silence(0.5)
        result = peaks_pcm(data, 2, RATE, window=0.5)
        text = format_peaks_report(result)
        self.assertIn("windows: 2 of 0.5s", text)
        self.assertIn("loudest window: 0 (0.000s to 0.500s", text)
        rows = list(csv.reader(io.StringIO(format_peaks_csv(result))))
        self.assertEqual(rows[0], ["index", "start", "end",
                                   "duration", "frames", "peak",
                                   "peak_dbfs", "rms", "rms_dbfs",
                                   "peak_ch1", "rms_ch1",
                                   "peak_ch2", "rms_ch2"])
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1][0], "0")
        self.assertAlmostEqual(float(rows[1][5]), 0.5, places=6)
        self.assertAlmostEqual(float(rows[1][6]), -6.021, places=3)
        # Digital silence leaves the dBFS fields empty.
        self.assertEqual(rows[2][5], "0.000000")
        self.assertEqual(rows[2][6], "")
        self.assertEqual(rows[2][8], "")
        mono = peaks_pcm(pcm_constant(channels=1), 1, RATE)
        header = format_peaks_csv(mono).splitlines()[0]
        self.assertTrue(header.endswith("peak_ch1,rms_ch1"))


@unittest.skipUnless(FFMPEG, "ffmpeg required")
class MeasureTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_audio_is_honest_zero_windows(self):
        result = measure_peaks(self.scene, sample_rate=RATE)
        self.assertTrue(result.silent)
        self.assertIsNone(result.output)
        self.assertEqual(result.duration, 2.0)
        self.assertEqual(result.window_count, 20)
        self.assertTrue(all(w.peak == 0.0 and w.rms == 0.0
                            for w in result.windows))
        self.assertIsNone(result.to_dict()["audio"])

    def test_fitted_audio_padding_is_silent_windows(self):
        tone = write_wav(self.dir / "tone.wav", seconds=1.0,
                         amplitude=16384)
        result = measure_peaks(self.scene, sample_rate=RATE,
                               channels=1, window=0.5,
                               audio=AudioTrack(tone))
        self.assertFalse(result.silent)
        self.assertEqual(result.window_count, 4)
        self.assertAlmostEqual(result.windows[0].peak, 0.5,
                               delta=0.02)
        # The padded tail is silent but for resampling ringing
        # where the tone stops.
        self.assertLess(result.windows[2].peak, 0.02)
        self.assertLess(result.windows[3].peak, 0.02)
        self.assertIn(result.loudest_window, (0, 1))

    def test_looped_audio_fills_every_window(self):
        tone = write_wav(self.dir / "tone.wav", seconds=0.5,
                         amplitude=16384)
        result = measure_peaks(
            self.scene, sample_rate=RATE, channels=1, window=0.5,
            audio=AudioTrack(tone, loop=True))
        self.assertTrue(all(w.peak > 0.4 for w in result.windows))

    def test_trim_window_windows_in_scene_seconds(self):
        result = measure_peaks(self.scene, start=1.0, duration=1.0,
                               sample_rate=RATE, window=0.5)
        self.assertEqual(result.start, 1.0)
        self.assertEqual(result.duration, 1.0)
        self.assertEqual((result.windows[0].start,
                          result.windows[-1].end), (1.0, 2.0))

    def test_json_csv_and_txt_report_files(self):
        tone = write_wav(self.dir / "tone.wav")
        out = self.dir / "peaks.json"
        result = measure_peaks(self.scene, out, sample_rate=RATE,
                               audio=AudioTrack(tone))
        self.assertEqual(result.report_format, "json")
        self.assertEqual(result.size_bytes, out.stat().st_size)
        data = json.loads(out.read_text())
        self.assertTrue(data["ok"])
        self.assertEqual(data["output"], str(out))
        self.assertEqual(data["window_count"], len(data["windows"]))
        self.assertEqual(set(data["windows"][0]),
                         {"index", "start", "end", "duration",
                          "frames", "peak", "peak_dbfs", "rms",
                          "rms_dbfs", "channel_peaks",
                          "channel_rms"})
        csv_out = self.dir / "peaks.csv"
        result = measure_peaks(self.scene, csv_out,
                               sample_rate=RATE, window=0.5,
                               audio=AudioTrack(tone))
        self.assertEqual(result.report_format, "csv")
        rows = list(csv.reader(io.StringIO(csv_out.read_text())))
        self.assertEqual(len(rows), 1 + 4)
        txt = self.dir / "peaks.txt"
        measure_peaks(self.scene, txt, sample_rate=RATE,
                      audio=AudioTrack(tone))
        self.assertIn("loudest window:", txt.read_text())

    def test_extension_and_overwrite_refusals(self):
        with self.assertRaises(PeaksError):
            measure_peaks(self.scene, self.dir / "peaks.wav")
        tone = write_wav(self.dir / "tone.wav")
        source = self.dir / "source.json"
        source.write_bytes(tone.read_bytes())
        with self.assertRaises(PeaksError):
            measure_peaks(self.scene, source,
                          audio=AudioTrack(source))
        folder = self.dir / "folder.csv"
        folder.mkdir()
        with self.assertRaises(PeaksError):
            measure_peaks(self.scene, folder)

    def test_failure_keeps_previous_report(self):
        out = self.dir / "peaks.json"
        out.write_text("previous")
        broken = self.dir / "broken.wav"
        broken.write_bytes(b"not audio at all" * 10)
        with self.assertRaises(PeaksError):
            measure_peaks(self.scene, out, audio=AudioTrack(broken))
        self.assertEqual(out.read_text(), "previous")
        leftovers = [p.name for p in self.dir.iterdir()
                     if ".tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_creates_parent_folders(self):
        out = self.dir / "deep" / "nested" / "peaks.csv"
        measure_peaks(self.scene, out, sample_rate=RATE)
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
            ["peaks", str(self.scene), "--audio", str(tone),
             "--sample-rate", str(RATE), "--window", "0.5"])
        self.assertEqual(code, 0)
        self.assertIn("windows: 4 of 0.5s", stdout)
        self.assertIn("loudest window:", stdout)
        report = self.dir / "peaks.csv"
        code, stdout, _ = self.run_cli(
            ["peaks", str(self.scene), "-o", str(report),
             "--json", "--sample-rate", str(RATE),
             "--window", "0.25"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["silent"])
        self.assertEqual(data["window"], 0.25)
        self.assertEqual(data["window_count"], 8)
        self.assertEqual(data["windows"][0]["peak"], 0.0)
        self.assertIsNone(data["windows"][0]["peak_dbfs"])
        self.assertTrue(report.is_file())

    def test_cli_errors_are_json_with_json_flag(self):
        code, stdout, _ = self.run_cli(
            ["peaks", str(self.scene), "-o",
             str(self.dir / "peaks.wav"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        code, _, stderr = self.run_cli(
            ["peaks", str(self.scene), "--audio-volume", "0.5"])
        self.assertEqual(code, 1)
        self.assertIn("without --audio", stderr)
        code, _, stderr = self.run_cli(
            ["peaks", str(self.scene), "--window", "0"])
        self.assertEqual(code, 1)
        self.assertIn("window", stderr)

    def test_cli_refuses_scene_overwrite(self):
        code, _, stderr = self.run_cli(
            ["peaks", str(self.scene), "-o", str(self.scene)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)
        self.assertEqual(self.scene.read_text(), SCENE)

    def test_cli_hello_example(self):
        code, stdout, _ = self.run_cli(
            ["peaks", str(HELLO), "--json",
             "--sample-rate", str(RATE)])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertEqual(data["duration"], 3.0)
        self.assertTrue(data["silent"])
        self.assertEqual(data["window_count"], 30)


class MetaTests(unittest.TestCase):
    def test_version_and_exports(self):
        self.assertEqual(__version__, "0.35.0")
        self.assertEqual(REPORT_FORMATS, ("json", "csv", "txt"))
        self.assertEqual(PEAKS_REPORT_FORMATS, REPORT_FORMATS)
        self.assertEqual(PEAKS_SAMPLE_RATES, SAMPLE_RATES)
        self.assertIn(48000, SAMPLE_RATES)
        self.assertEqual(DEFAULT_WINDOW, 0.1)
        self.assertEqual(PEAKS_MAX_WINDOWS, MAX_WINDOWS)


if __name__ == "__main__":
    unittest.main()
