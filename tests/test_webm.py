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
from reelcrew.captions import CaptionError, CaptionTrack, parse_srt
from reelcrew.cli import main
from reelcrew.scene import parse_scene
from reelcrew.webm import (WebmError, build_webm_command, export_webm,
                           webm_plan)

# 160x90, 10 fps, 2 seconds; a rect sweeping across.
SCENE = ('<section class="scene" data-width="160" data-height="90" '
         'data-fps="10" data-duration="2" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="2" '
         'data-x="0" data-x2="120" data-y="35" data-w="40" data-h="20" '
         'data-color="#f2c14e"></div></section>')

# Bigger/faster than any preview cap: WebM is a film, so the plan
# keeps the scene's own fps and size by default.
BIG = ('<section class="scene" data-width="1280" data-height="720" '
       'data-fps="30" data-duration="3" data-background="#000000">'
       '<div data-kind="circle" data-start="0" data-end="3" '
       'data-x="640" data-y="360" data-r="80" '
       'data-color="#ffffff"></div></section>')

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"

SRT = "1\n00:00:00,000 --> 00:00:01,500\nHELLO WEBM\n"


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


def probed_streams(path):
    """[(codec_type, codec_name, width, height, frames), ...]."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames",
         "-show_entries",
         "stream=codec_type,codec_name,width,height,nb_read_frames",
         "-of", "json", str(path)],
        capture_output=True, text=True, check=True).stdout
    streams = []
    for stream in json.loads(out)["streams"]:
        streams.append((stream["codec_type"], stream["codec_name"],
                        stream.get("width"), stream.get("height"),
                        int(stream["nb_read_frames"])))
    return streams


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults_keep_scene_fps_and_size(self):
        plan = webm_plan(self.scene)
        self.assertEqual((plan.width, plan.height), (160, 90))
        self.assertEqual(plan.fps, 10)
        self.assertEqual(plan.frames, 20)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.webm_duration, 2.0)
        self.assertEqual((plan.crf, plan.lossless, plan.speed),
                         (31, False, 4))
        self.assertEqual(plan.audio_bitrate, 128)
        self.assertIsNone(plan.audio)
        self.assertIsNone(plan.captions)

    def test_no_preview_caps_on_big_scene(self):
        plan = webm_plan(parse_scene(BIG))
        self.assertEqual(plan.fps, 30)          # not capped at 24
        self.assertEqual((plan.width, plan.height), (1280, 720))
        self.assertEqual(plan.frames, 90)

    def test_fps_cap_never_invents_frames(self):
        self.assertEqual(webm_plan(self.scene, fps=60).fps, 10)
        plan = webm_plan(self.scene, fps=4)
        self.assertEqual((plan.fps, plan.frames), (4, 8))
        self.assertEqual(plan.frame_time(3), 0.75)

    def test_width_scaling_even_dimensions_and_upscale(self):
        plan = webm_plan(self.scene, width=80)
        self.assertEqual((plan.width, plan.height), (80, 44))
        plan = webm_plan(self.scene, width=320)
        self.assertEqual((plan.width, plan.height), (320, 180))
        # odd requests round down to even (yuv420p), aspect kept
        plan = webm_plan(self.scene, width=161)
        self.assertEqual((plan.width, plan.height), (160, 90))
        self.assertEqual(plan.width % 2, 0)
        self.assertEqual(plan.height % 2, 0)

    def test_trim_window(self):
        plan = webm_plan(self.scene, start=0.5, duration=1.0)
        self.assertEqual(plan.frames, 10)
        self.assertEqual(plan.frame_time(0), 0.5)
        self.assertEqual(plan.frame_time(9), 1.4)
        self.assertEqual(webm_plan(self.scene, start=1.5).frames, 5)
        webm_plan(self.scene, start=1.0, duration=1.0)

    def test_quality_speed_and_lossless(self):
        plan = webm_plan(self.scene, crf=0, speed=0)
        self.assertEqual((plan.crf, plan.lossless, plan.speed),
                         (0, False, 0))
        plan = webm_plan(self.scene, crf=63, speed=8)
        self.assertEqual((plan.crf, plan.speed), (63, 8))
        plan = webm_plan(self.scene, lossless=True)
        self.assertEqual((plan.crf, plan.lossless), (0, True))
        with self.assertRaises(WebmError) as ctx:
            webm_plan(self.scene, lossless=True, crf=20)
        self.assertIn("drop crf or drop lossless", str(ctx.exception))


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_bad_options_raise_plain_errors(self):
        bad = [
            ({"fps": 0}, "fps must be"),
            ({"fps": 61}, "fps must be"),
            ({"fps": float("inf")}, "finite"),
            ({"fps": "fast"}, "fps must be a number"),
            ({"fps": True}, "fps must be a number"),
            ({"width": 8}, "width must be 16..3840"),
            ({"width": 4000}, "width must be 16..3840"),
            ({"width": 100.5}, "width must be a whole number"),
            ({"crf": -1}, "crf must be 0..63"),
            ({"crf": 64}, "crf must be 0..63"),
            ({"crf": 31.5}, "crf must be a whole number"),
            ({"speed": -1}, "speed must be 0..8"),
            ({"speed": 9}, "speed must be 0..8"),
            ({"lossless": "yes"}, "lossless must be True or False"),
            ({"audio_bitrate": 16}, "audio_bitrate must be 32..320"),
            ({"audio_bitrate": 999}, "audio_bitrate must be 32..320"),
            ({"start": -0.1}, "start must be 0 or more"),
            ({"start": 2.0}, "past the end of the scene"),
            ({"duration": 0}, "duration must be more than 0"),
            ({"start": 1.5, "duration": 1.0},
             "runs past the end of the scene"),
        ]
        for kwargs, message in bad:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(WebmError) as ctx:
                    webm_plan(self.scene, **kwargs)
                self.assertIn(message, str(ctx.exception))

    def test_frame_count_guard(self):
        long_scene = parse_scene(
            SCENE.replace('data-duration="2"', 'data-duration="600"')
                 .replace('data-fps="10"', 'data-fps="60"'))
        with self.assertRaises(WebmError) as ctx:
            webm_plan(long_scene)
        self.assertIn("frames (limit 18000)", str(ctx.exception))
        self.assertEqual(webm_plan(long_scene, duration=2).frames, 120)

    def test_captions_validated_against_scene(self):
        track = CaptionTrack(cues=parse_srt(SRT))
        self.assertIs(webm_plan(self.scene, captions=track).captions,
                      track)
        late = CaptionTrack(cues=parse_srt(
            "1\n00:00:01,000 --> 00:00:09,000\nTOO LATE\n"))
        with self.assertRaises(CaptionError):
            webm_plan(self.scene, captions=late)

    def test_audio_validated_against_export_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "tone.wav")
            track = AudioTrack(path=wav, fade_out=1.5)
            plan = webm_plan(self.scene, audio=track)
            self.assertIs(plan.audio, track)
            # fades must fit the trimmed window, not the whole scene
            with self.assertRaises(AudioError):
                webm_plan(self.scene, audio=track, duration=1.0)
            with self.assertRaises(AudioError):
                webm_plan(self.scene,
                          audio=AudioTrack(path=Path(tmp) / "no.wav"))

    def test_invalid_export_writes_nothing_and_keeps_old_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "keep.webm"
            out.write_bytes(b"previous")
            with self.assertRaises(WebmError):
                export_webm(self.scene, out, crf=99)
            self.assertEqual(out.read_bytes(), b"previous")
            self.assertEqual(list(Path(tmp).iterdir()), [out])

    def test_output_must_be_webm_and_not_a_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(WebmError) as ctx:
                export_webm(self.scene, Path(tmp) / "film.mp4")
            self.assertIn("must end in .webm", str(ctx.exception))
            folder = Path(tmp) / "film.webm"
            folder.mkdir()
            with self.assertRaises(WebmError):
                export_webm(self.scene, folder)


class CommandTests(unittest.TestCase):
    def test_silent_command_shape(self):
        scene = parse_scene(SCENE)
        plan = webm_plan(scene, width=80, fps=5, crf=20, speed=6)
        cmd = build_webm_command("ffmpeg", scene, plan, "out.webm")
        self.assertEqual(cmd[:2], ["ffmpeg", "-hide_banner"])
        self.assertIn("160x90", cmd)            # scene-sized input
        self.assertEqual(cmd[cmd.index("-r") + 1], "5")
        self.assertIn("-an", cmd)
        self.assertEqual(cmd[cmd.index("-vf") + 1],
                         "scale=80:44:flags=lanczos")
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "libvpx-vp9")
        self.assertEqual(cmd[cmd.index("-crf") + 1], "20")
        # constant quality needs a zero bitrate target
        self.assertEqual(cmd[cmd.index("-b:v") + 1], "0")
        self.assertEqual(cmd[cmd.index("-deadline") + 1], "good")
        self.assertEqual(cmd[cmd.index("-cpu-used") + 1], "6")
        self.assertEqual(
            cmd[cmd.index("-pix_fmt", cmd.index("-c:v")) + 1], "yuv420p")
        self.assertNotIn("-lossless", cmd)
        self.assertEqual(cmd[-3:], ["-f", "webm", "out.webm"])

    def test_lossless_and_audio_command_shape(self):
        scene = parse_scene(SCENE)
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "tone.wav")
            plan = webm_plan(scene, lossless=True, speed=8,
                             audio=AudioTrack(path=wav, volume=0.5),
                             audio_bitrate=96)
            cmd = build_webm_command("ffmpeg", scene, plan, "out.webm")
        self.assertEqual(cmd[cmd.index("-crf") + 1], "0")
        self.assertEqual(cmd[cmd.index("-lossless") + 1], "1")
        self.assertNotIn("-an", cmd)
        self.assertIn(str(wav), cmd)
        self.assertEqual(cmd[cmd.index("-c:a") + 1], "libopus")
        self.assertEqual(cmd[cmd.index("-b:a") + 1], "96k")
        self.assertEqual(cmd[cmd.index("-t") + 1], "2")
        self.assertIn("volume=0.5", cmd[cmd.index("-af") + 1])


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class ExportTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_real_webm_dimensions_and_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "scene.webm"
            result = export_webm(self.scene, out, speed=8)
            self.assertEqual((result.width, result.height), (160, 90))
            self.assertEqual(result.frames, 20)
            self.assertEqual((result.crf, result.lossless), (31, False))
            self.assertEqual(result.size_bytes, out.stat().st_size)
            self.assertGreater(result.size_bytes, 0)
            # EBML magic: a real WebM/Matroska container
            self.assertEqual(out.read_bytes()[:4],
                             b"\x1a\x45\xdf\xa3")
            summary = result.to_dict()
            self.assertEqual(summary["format"], "webm")
            self.assertEqual(summary["codec"], "vp9")
            self.assertIsNone(summary["audio"])
            if shutil.which("ffprobe"):
                self.assertEqual(probed_streams(out),
                                 [("video", "vp9", 160, 90, 20)])

    def test_scaled_trimmed_lossless_webm(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "small.webm"
            result = export_webm(self.scene, out, width=81, fps=5,
                                 lossless=True, speed=8,
                                 start=0.5, duration=1.0)
            self.assertEqual((result.width, result.height), (80, 44))
            self.assertEqual(result.frames, 5)
            self.assertEqual(result.duration, 1.0)
            self.assertTrue(result.lossless)
            if shutil.which("ffprobe"):
                self.assertEqual(probed_streams(out),
                                 [("video", "vp9", 80, 44, 5)])

    def test_audio_track_becomes_opus_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "tone.wav", seconds=0.5)
            out = Path(tmp) / "with-audio.webm"
            result = export_webm(
                self.scene, out, speed=8,
                audio=AudioTrack(path=wav, fade_out=0.5),
                audio_bitrate=64)
            self.assertEqual(result.audio_bitrate, 64)
            self.assertEqual(result.to_dict()["audio"]["file"], str(wav))
            if shutil.which("ffprobe"):
                streams = probed_streams(out)
                self.assertEqual(streams[0],
                                 ("video", "vp9", 160, 90, 20))
                self.assertEqual(streams[1][0:2], ("audio", "opus"))

    def test_caption_burn_in_changes_picture(self):
        track = CaptionTrack(cues=parse_srt(SRT))
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "plain.webm"
            captioned = Path(tmp) / "captioned.webm"
            export_webm(self.scene, plain, speed=8)
            result = export_webm(self.scene, captioned, speed=8,
                                 captions=track)
            self.assertIs(result.captions, track)
            self.assertNotEqual(plain.read_bytes(),
                                captioned.read_bytes())
            self.assertEqual(result.to_dict()["captions"], 1)

    def test_cli_webm_and_invalid_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "hello.webm"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(["webm", str(HELLO), "-o", str(out),
                             "--width", "320", "--fps", "10",
                             "--duration", "1", "--speed", "8"])
            self.assertEqual(code, 0)
            self.assertIn("320x180 WebM (VP9), 10 fps, 10 frames, 1s, "
                          "crf 31, speed 8", stdout.getvalue())
            if shutil.which("ffprobe"):
                self.assertEqual(probed_streams(out),
                                 [("video", "vp9", 320, 180, 10)])

            bad = Path(tmp) / "bad.webm"
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main(["webm", str(HELLO), "-o", str(bad),
                             "--crf", "99"])
            self.assertEqual(code, 1)
            self.assertIn("crf must be 0..63", stderr.getvalue())
            self.assertFalse(bad.exists())

    def test_cli_webm_json_audio_captions_and_overwrite_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            srt = Path(tmp) / "subs.srt"
            srt.write_text(SRT)
            wav = write_wav(Path(tmp) / "tone.wav", seconds=0.5)
            out = Path(tmp) / "hello.webm"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(["webm", str(HELLO), "-o", str(out),
                             "--duration", "1", "--speed", "8",
                             "--audio", str(wav),
                             "--captions", str(srt), "--json"])
            self.assertEqual(code, 0)
            summary = json.loads(stdout.getvalue())
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["format"], "webm")
            self.assertEqual((summary["width"], summary["height"]),
                             (640, 360))
            self.assertEqual(summary["frames"], 24)
            self.assertEqual(summary["audio"]["file"], str(wav))
            self.assertEqual(summary["audio_bitrate"], 128)
            self.assertEqual(summary["captions"], 1)
            self.assertGreater(summary["size_bytes"], 0)

            # --json consumers get JSON on failure too
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(["webm", str(HELLO), "-o",
                             str(Path(tmp) / "bad.webm"),
                             "--speed", "99", "--json"])
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(stdout.getvalue())["ok"])

            # audio modifiers without --audio are an error, not silence
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main(["webm", str(HELLO), "-o",
                             str(Path(tmp) / "bad2.webm"),
                             "--audio-volume", "0.5"])
            self.assertEqual(code, 1)
            self.assertIn("without --audio", stderr.getvalue())

            # the scene file itself is never overwritten
            scene_copy = Path(tmp) / "scene.html"
            scene_copy.write_text(HELLO.read_text())
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main(["webm", str(scene_copy),
                             "-o", str(scene_copy)])
            self.assertEqual(code, 1)
            self.assertIn("overwrite the scene", stderr.getvalue())
            self.assertIn("HELLO REELCREW", scene_copy.read_text())


class VersionTests(unittest.TestCase):
    def test_version_bumped(self):
        self.assertEqual(__version__, "0.18.0")


if __name__ == "__main__":
    unittest.main()
