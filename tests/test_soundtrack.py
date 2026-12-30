import contextlib
import io
import json
import math
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path

from reelcrew import __version__
from reelcrew.audio import AudioError, AudioTrack
from reelcrew.cli import main
from reelcrew.scene import parse_scene
from reelcrew.soundtrack import (FORMATS, SAMPLE_RATES, SoundtrackError,
                                 build_soundtrack_command,
                                 export_soundtrack,
                                 infer_soundtrack_format,
                                 soundtrack_plan)

# 160x90, 10 fps, 2 seconds; a rect sweeping across.
SCENE = ('<section class="scene" data-width="160" data-height="90" '
         'data-fps="10" data-duration="2" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="2" '
         'data-x="0" data-x2="120" data-y="35" data-w="40" data-h="20" '
         'data-color="#f2c14e"></div></section>')

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"


def write_wav(path, seconds=1.0, rate=8000):
    """A small real WAV file (sine tone) for audio tests."""
    frames = b"".join(
        struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate)))
        for i in range(int(seconds * rate)))
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(frames)
    return path


def probed(path):
    """(codec, sample_rate, channels, bits, duration, title)."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_name,sample_rate,channels,bits_per_raw_sample",
         "-show_entries", "format=duration", "-show_entries",
         "format_tags=title", "-of", "json", str(path)],
        capture_output=True, text=True, check=True).stdout
    data = json.loads(out)
    stream = data["streams"][0]
    bits = stream.get("bits_per_raw_sample")
    return (stream["codec_name"], int(stream["sample_rate"]),
            stream["channels"], int(bits) if bits else None,
            float(data["format"]["duration"]),
            data["format"].get("tags", {}).get("title"))


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults_are_wav_48k_stereo_16bit_silence(self):
        plan = soundtrack_plan(self.scene)
        self.assertEqual(plan.format, "wav")
        self.assertEqual(plan.codec, "pcm_s16le")
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.sample_rate, 48000)
        self.assertEqual(plan.channels, 2)
        self.assertEqual(plan.bit_depth, 16)
        self.assertIsNone(plan.bitrate)
        self.assertIsNone(plan.title)
        self.assertIsNone(plan.audio)
        self.assertEqual(plan.samples, 96000)

    def test_format_defaults_and_codecs(self):
        self.assertEqual(FORMATS, ("wav", "flac", "mp3"))
        flac = soundtrack_plan(self.scene, format="flac", bit_depth=24)
        self.assertEqual((flac.codec, flac.bit_depth), ("flac", 24))
        mp3 = soundtrack_plan(self.scene, format="mp3")
        self.assertEqual((mp3.codec, mp3.bitrate), ("libmp3lame", 192))
        self.assertIsNone(mp3.bit_depth)

    def test_trim_window_and_samples(self):
        plan = soundtrack_plan(self.scene, start=0.5, duration=1.0,
                               sample_rate=44100, channels=1)
        self.assertEqual((plan.start, plan.duration), (0.5, 1.0))
        self.assertEqual(plan.samples, 44100)
        self.assertEqual(soundtrack_plan(self.scene, start=1.5).duration,
                         0.5)
        soundtrack_plan(self.scene, start=1.0, duration=1.0)

    def test_title_is_stripped(self):
        plan = soundtrack_plan(self.scene, title="  Hello Theme  ")
        self.assertEqual(plan.title, "Hello Theme")

    def test_infer_format_from_extension(self):
        self.assertEqual(infer_soundtrack_format("a/b.WAV"), "wav")
        self.assertEqual(infer_soundtrack_format("x.flac"), "flac")
        self.assertEqual(infer_soundtrack_format("x.mp3"), "mp3")
        for bad in ("x.ogg", "x", "x.wav.tmp"):
            with self.assertRaises(SoundtrackError):
                infer_soundtrack_format(bad)


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_bad_format_rate_channels(self):
        for kwargs in ({"format": "ogg"}, {"format": None},
                       {"sample_rate": 12345}, {"sample_rate": "48000"},
                       {"sample_rate": True}, {"channels": 0},
                       {"channels": 3}, {"channels": 2.0}):
            with self.assertRaises(SoundtrackError, msg=str(kwargs)):
                soundtrack_plan(self.scene, **kwargs)
        for rate in SAMPLE_RATES:
            soundtrack_plan(self.scene, sample_rate=rate)

    def test_mp3_sample_rate_ceiling(self):
        soundtrack_plan(self.scene, format="mp3", sample_rate=48000)
        with self.assertRaises(SoundtrackError):
            soundtrack_plan(self.scene, format="mp3", sample_rate=96000)
        soundtrack_plan(self.scene, format="flac", sample_rate=192000)

    def test_bit_depth_and_bitrate_belong_to_their_formats(self):
        for kwargs in ({"format": "mp3", "bit_depth": 16},
                       {"format": "wav", "bitrate": 192},
                       {"format": "flac", "bitrate": 192},
                       {"bit_depth": 8}, {"bit_depth": 32},
                       {"format": "mp3", "bitrate": 16},
                       {"format": "mp3", "bitrate": 512},
                       {"format": "mp3", "bitrate": 192.0}):
            with self.assertRaises(SoundtrackError, msg=str(kwargs)):
                soundtrack_plan(self.scene, **kwargs)
        soundtrack_plan(self.scene, format="mp3", bitrate=32)
        soundtrack_plan(self.scene, format="mp3", bitrate=320)

    def test_bad_trim_window(self):
        for kwargs in ({"start": -1}, {"start": 2}, {"start": 3},
                       {"duration": 0}, {"duration": -1},
                       {"start": 1.5, "duration": 1},
                       {"start": "1"}, {"duration": float("inf")}):
            with self.assertRaises(SoundtrackError, msg=str(kwargs)):
                soundtrack_plan(self.scene, **kwargs)

    def test_bad_title(self):
        for title in ("", "   ", 42):
            with self.assertRaises(SoundtrackError):
                soundtrack_plan(self.scene, title=title)

    def test_audio_validated_against_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav", seconds=0.5)
            plan = soundtrack_plan(
                self.scene, audio=AudioTrack(tone, fade_out=1.0))
            self.assertEqual(plan.audio.path, tone)
            # fades longer than the trim window are refused up front
            with self.assertRaises(AudioError):
                soundtrack_plan(
                    self.scene, duration=0.5,
                    audio=AudioTrack(tone, fade_in=0.4, fade_out=0.4))
            with self.assertRaises(AudioError):
                soundtrack_plan(
                    self.scene, audio=AudioTrack(Path(tmp) / "no.wav"))


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silence_command(self):
        plan = soundtrack_plan(self.scene, channels=1,
                               sample_rate=44100, title="Theme")
        cmd = build_soundtrack_command("ffmpeg", plan, "out.wav")
        self.assertIn("anullsrc=channel_layout=mono:sample_rate=44100",
                      cmd)
        self.assertEqual(cmd[cmd.index("-c:a") + 1], "pcm_s16le")
        self.assertEqual(cmd[cmd.index("-t") + 1], "2")
        self.assertEqual(cmd[cmd.index("-metadata") + 1], "title=Theme")
        self.assertEqual(cmd[-3:], ["-f", "wav", "out.wav"])

    def test_audio_command_fits_track(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav", seconds=0.5)
            track = AudioTrack(tone, volume=0.5, fade_out=0.5, loop=True)
            plan = soundtrack_plan(self.scene, format="mp3",
                                   bitrate=128, audio=track)
            cmd = build_soundtrack_command("ffmpeg", plan, "out.mp3")
            self.assertEqual(cmd[cmd.index("-stream_loop") + 1], "-1")
            self.assertIn(str(tone), cmd)
            filt = cmd[cmd.index("-af") + 1]
            self.assertIn("atrim=0:2", filt)
            self.assertIn("apad=whole_dur=2", filt)
            self.assertIn("volume=0.5", filt)
            self.assertIn("afade=t=out:st=1.5:d=0.5", filt)
            self.assertEqual(cmd[cmd.index("-c:a") + 1], "libmp3lame")
            self.assertEqual(cmd[cmd.index("-b:a") + 1], "128k")
            self.assertEqual(cmd[-3:], ["-f", "mp3", "out.mp3"])

    def test_flac_24bit_command(self):
        plan = soundtrack_plan(self.scene, format="flac", bit_depth=24)
        cmd = build_soundtrack_command("ffmpeg", plan, "out.flac")
        self.assertEqual(cmd[cmd.index("-sample_fmt") + 1], "s32")
        self.assertEqual(
            cmd[cmd.index("-bits_per_raw_sample") + 1], "24")


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class ExportTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_silent_wav_is_exact_scene_length(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "sub" / "silence.wav"
            result = export_soundtrack(self.scene, out)
            self.assertEqual(result.format, "wav")
            self.assertIsNone(result.audio)
            self.assertGreater(result.size_bytes, 0)
            with wave.open(str(out), "rb") as wav:
                self.assertEqual(wav.getnchannels(), 2)
                self.assertEqual(wav.getframerate(), 48000)
                self.assertEqual(wav.getsampwidth(), 2)
                self.assertEqual(wav.getnframes(), 96000)
                self.assertEqual(set(wav.readframes(96000)), {0})
            summary = result.to_dict()
            self.assertTrue(summary["ok"])
            self.assertIsNone(summary["audio"])

    def test_fitted_audio_wav_padded_to_scene(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav", seconds=0.5)
            out = Path(tmp) / "bed.wav"
            result = export_soundtrack(
                self.scene, out, audio=AudioTrack(tone, fade_out=0.5),
                sample_rate=8000, channels=1, title="Bed")
            self.assertEqual(result.audio.path, tone)
            with wave.open(str(out), "rb") as wav:
                self.assertEqual(wav.getnframes(), 16000)  # 2s at 8k
                frames = wav.readframes(16000)
            # tone first, then padded silence to the scene end
            self.assertTrue(any(frames[:8000]))
            self.assertEqual(set(frames[12000:]), {0})
            if shutil.which("ffprobe"):
                codec, rate, channels, _bits, duration, title = \
                    probed(out)
                self.assertEqual((codec, rate, channels),
                                 ("pcm_s16le", 8000, 1))
                self.assertAlmostEqual(duration, 2.0, places=2)
                self.assertEqual(title, "Bed")

    def test_flac_and_mp3_real_encodes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav", seconds=0.5)
            flac = Path(tmp) / "bed.flac"
            export_soundtrack(self.scene, flac, bit_depth=24,
                              audio=AudioTrack(tone, loop=True))
            mp3 = Path(tmp) / "bed.mp3"
            export_soundtrack(self.scene, mp3, bitrate=128,
                              sample_rate=44100, channels=1,
                              audio=AudioTrack(tone, loop=True),
                              duration=1.0)
            if shutil.which("ffprobe"):
                codec, rate, channels, bits, duration, _t = probed(flac)
                self.assertEqual((codec, rate, channels, bits),
                                 ("flac", 48000, 2, 24))
                self.assertAlmostEqual(duration, 2.0, places=2)
                codec, rate, channels, _b, duration, _t = probed(mp3)
                self.assertEqual((codec, rate, channels),
                                 ("mp3", 44100, 1))
                self.assertAlmostEqual(duration, 1.0, places=1)

    def test_format_must_match_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SoundtrackError):
                export_soundtrack(self.scene, Path(tmp) / "x.wav",
                                  format="mp3")
            with self.assertRaises(SoundtrackError):
                export_soundtrack(self.scene, Path(tmp) / "x.ogg")
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_failed_export_keeps_previous_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "bed.wav"
            out.write_bytes(b"previous")
            with self.assertRaises(SoundtrackError):
                export_soundtrack(self.scene, out, channels=3)
            self.assertEqual(out.read_bytes(), b"previous")
            # no temporary files left behind
            self.assertEqual([p.name for p in Path(tmp).iterdir()],
                             ["bed.wav"])

    def test_output_never_overwrites_source_audio(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav", seconds=0.5)
            before = tone.read_bytes()
            with self.assertRaises(SoundtrackError):
                export_soundtrack(self.scene, tone,
                                  audio=AudioTrack(tone))
            self.assertEqual(tone.read_bytes(), before)

    def test_cli_soundtrack_text_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            tone = write_wav(Path(tmp) / "tone.wav", seconds=0.5)
            out = Path(tmp) / "hello.wav"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(["soundtrack", str(HELLO), "-o", str(out),
                             "--audio", str(tone), "--audio-loop",
                             "--duration", "1", "--json"])
            self.assertEqual(code, 0)
            summary = json.loads(stdout.getvalue())
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["format"], "wav")
            self.assertEqual(summary["duration"], 1.0)
            self.assertEqual(summary["audio"]["file"], str(tone))
            self.assertTrue(summary["audio"]["loop"])

            silent = Path(tmp) / "silent.flac"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(["soundtrack", str(HELLO), "-o", str(silent)])
            self.assertEqual(code, 0)
            self.assertIn("FLAC soundtrack", stdout.getvalue())
            self.assertIn("silence", stdout.getvalue())

    def test_cli_refusals(self):
        with tempfile.TemporaryDirectory() as tmp:
            # --json consumers get JSON on failure too
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(["soundtrack", str(HELLO), "-o",
                             str(Path(tmp) / "bad.wav"),
                             "--channels", "3", "--json"])
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(stdout.getvalue())["ok"])

            # audio modifiers without --audio are an error
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main(["soundtrack", str(HELLO), "-o",
                             str(Path(tmp) / "bad2.wav"),
                             "--audio-volume", "0.5"])
            self.assertEqual(code, 1)
            self.assertIn("without --audio", stderr.getvalue())

            # format/extension mismatch
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main(["soundtrack", str(HELLO), "-o",
                             str(Path(tmp) / "bad3.wav"),
                             "--format", "mp3"])
            self.assertEqual(code, 1)
            self.assertIn("does not match", stderr.getvalue())

            # the scene file itself is never overwritten
            scene_copy = Path(tmp) / "scene.html"
            scene_copy.write_text(HELLO.read_text())
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main(["soundtrack", str(scene_copy),
                             "-o", str(scene_copy)])
            self.assertEqual(code, 1)
            self.assertIn("overwrite the scene", stderr.getvalue())
            self.assertIn("HELLO REELCREW", scene_copy.read_text())


class VersionTests(unittest.TestCase):
    def test_version_bumped(self):
        self.assertEqual(__version__, "0.34.0")


if __name__ == "__main__":
    unittest.main()
