import contextlib
import io
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from reelcrew import __version__
from reelcrew.captions import CaptionError, CaptionTrack, parse_srt
from reelcrew.cli import main
from reelcrew.scene import parse_scene
from reelcrew.webp import (WebpError, build_webp_command, export_webp,
                           webp_plan)

# 160x90, 10 fps, 2 seconds; a rect sweeping across.
SCENE = ('<section class="scene" data-width="160" data-height="90" '
         'data-fps="10" data-duration="2" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="2" '
         'data-x="0" data-x2="120" data-y="35" data-w="40" data-h="20" '
         'data-color="#f2c14e"></div></section>')

# Wider than the default caps: 1280x720 at 30 fps for 3 seconds.
BIG = ('<section class="scene" data-width="1280" data-height="720" '
       'data-fps="30" data-duration="3" data-background="#000000">'
       '<div data-kind="circle" data-start="0" data-end="3" '
       'data-x="640" data-y="360" data-r="80" '
       'data-color="#ffffff"></div></section>')

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"

SRT = "1\n00:00:00,000 --> 00:00:01,500\nHELLO WEBP\n"


def webp_header(path):
    """(riff, webp, width, height, loop, frame chunks) from bytes.

    The VP8X chunk carries canvas size minus one as 24-bit
    little-endian fields; the ANIM chunk carries a 4-byte background
    colour then the 16-bit loop count; each frame is one ANMF chunk.
    """
    data = Path(path).read_bytes()
    at = data.find(b"VP8X")
    width = int.from_bytes(data[at + 12:at + 15], "little") + 1
    height = int.from_bytes(data[at + 15:at + 18], "little") + 1
    at = data.find(b"ANIM")
    loop = struct.unpack("<H", data[at + 12:at + 14])[0] \
        if at >= 0 else None
    return (data[:4], data[8:12], width, height, loop,
            data.count(b"ANMF"))


def probed_frames(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames",
         "-select_streams", "v:0",
         "-show_entries", "stream=codec_name,width,height,nb_read_frames",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True).stdout.strip()
    codec, width, height, frames = out.split(",")
    return codec, int(width), int(height), int(frames)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults_keep_small_scene_as_is(self):
        plan = webp_plan(self.scene)
        self.assertEqual((plan.width, plan.height), (160, 90))
        self.assertEqual(plan.fps, 10)          # scene fps, under cap
        self.assertEqual(plan.frames, 20)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.webp_duration, 2.0)
        self.assertEqual((plan.loop, plan.quality), (0, 80))
        self.assertFalse(plan.lossless)
        self.assertEqual(plan.preset, "drawing")
        self.assertIsNone(plan.captions)

    def test_defaults_cap_fps_and_width(self):
        plan = webp_plan(parse_scene(BIG))
        self.assertEqual(plan.fps, 24)          # capped from 30
        self.assertEqual((plan.width, plan.height), (960, 540))
        self.assertEqual(plan.frames, 72)

    def test_fps_cap_never_invents_frames(self):
        self.assertEqual(webp_plan(self.scene, fps=60).fps, 10)
        plan = webp_plan(self.scene, fps=4)
        self.assertEqual((plan.fps, plan.frames), (4, 8))
        self.assertEqual(plan.frame_time(3), 0.75)

    def test_width_scaling_keeps_aspect_and_may_upscale(self):
        plan = webp_plan(self.scene, width=80)
        self.assertEqual((plan.width, plan.height), (80, 45))
        plan = webp_plan(self.scene, width=320)
        self.assertEqual((plan.width, plan.height), (320, 180))

    def test_trim_window(self):
        plan = webp_plan(self.scene, start=0.5, duration=1.0)
        self.assertEqual(plan.frames, 10)
        self.assertEqual(plan.frame_time(0), 0.5)
        self.assertEqual(plan.frame_time(9), 1.4)
        # duration defaults to the rest of the scene
        self.assertEqual(webp_plan(self.scene, start=1.5).frames, 5)
        # a window ending exactly at the scene end is fine
        webp_plan(self.scene, start=1.0, duration=1.0)

    def test_quality_lossless_preset_carried(self):
        plan = webp_plan(self.scene, quality=0, lossless=True,
                         preset="text", loop=65535)
        self.assertEqual((plan.quality, plan.loop), (0, 65535))
        self.assertTrue(plan.lossless)
        self.assertEqual(plan.preset, "text")


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_bad_options_raise_plain_errors(self):
        bad = [
            ({"fps": 0}, "fps must be"),
            ({"fps": -5}, "fps must be"),
            ({"fps": 61}, "fps must be"),
            ({"fps": float("inf")}, "finite"),
            ({"fps": "fast"}, "fps must be a number"),
            ({"fps": True}, "fps must be a number"),
            ({"width": 8}, "width must be 16..1920"),
            ({"width": 4000}, "width must be 16..1920"),
            ({"width": 100.5}, "width must be a whole number"),
            ({"loop": -1}, "loop must be 0..65535"),
            ({"loop": 65536}, "loop must be 0..65535"),
            ({"quality": -1}, "quality must be 0..100"),
            ({"quality": 101}, "quality must be 0..100"),
            ({"quality": 80.5}, "quality must be a whole number"),
            ({"lossless": "yes"}, "lossless must be True or False"),
            ({"preset": "sparkle"}, "preset must be one of"),
            ({"start": -0.1}, "start must be 0 or more"),
            ({"start": 2.0}, "past the end of the scene"),
            ({"duration": 0}, "duration must be more than 0"),
            ({"start": 1.5, "duration": 1.0},
             "runs past the end of the scene"),
        ]
        for kwargs, message in bad:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(WebpError) as ctx:
                    webp_plan(self.scene, **kwargs)
                self.assertIn(message, str(ctx.exception))

    def test_frame_count_guard(self):
        long_scene = parse_scene(SCENE.replace('data-duration="2"',
                                               'data-duration="600"'))
        with self.assertRaises(WebpError) as ctx:
            webp_plan(long_scene)
        self.assertIn("frames (limit 3600)", str(ctx.exception))
        # ...but trimming the same scene is fine
        self.assertEqual(webp_plan(long_scene, duration=2).frames, 20)

    def test_captions_validated_against_scene(self):
        track = CaptionTrack(cues=parse_srt(SRT))
        plan = webp_plan(self.scene, captions=track)
        self.assertIs(plan.captions, track)
        late = CaptionTrack(cues=parse_srt(
            "1\n00:00:01,000 --> 00:00:09,000\nTOO LATE\n"))
        with self.assertRaises(CaptionError):
            webp_plan(self.scene, captions=late)

    def test_invalid_export_writes_nothing_and_keeps_old_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "keep.webp"
            out.write_bytes(b"previous")
            with self.assertRaises(WebpError):
                export_webp(self.scene, out, quality=999)
            self.assertEqual(out.read_bytes(), b"previous")
            self.assertEqual(list(Path(tmp).iterdir()), [out])

    def test_output_directory_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(WebpError):
                export_webp(self.scene, tmp)


class CommandTests(unittest.TestCase):
    def test_command_shape(self):
        scene = parse_scene(SCENE)
        plan = webp_plan(scene, width=80, fps=5, loop=3, quality=55,
                         preset="photo")
        cmd = build_webp_command("ffmpeg", scene, plan, "out.webp")
        self.assertEqual(cmd[:2], ["ffmpeg", "-hide_banner"])
        self.assertIn("160x90", cmd)            # scene-sized input
        self.assertEqual(cmd[cmd.index("-r") + 1], "5")
        self.assertEqual(cmd[cmd.index("-vf") + 1],
                         "scale=80:45:flags=lanczos")
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "libwebp_anim")
        self.assertEqual(cmd[cmd.index("-quality") + 1], "55")
        self.assertEqual(cmd[cmd.index("-lossless") + 1], "0")
        self.assertEqual(cmd[cmd.index("-preset") + 1], "photo")
        self.assertEqual(cmd[cmd.index("-loop") + 1], "3")
        self.assertEqual(cmd[-3:], ["-f", "webp", "out.webp"])

    def test_lossless_command_omits_preset(self):
        # A libwebp preset resets lossless to 0, so the command must
        # not carry one or the export would silently be lossy.
        scene = parse_scene(SCENE)
        plan = webp_plan(scene, lossless=True, preset="photo")
        cmd = build_webp_command("ffmpeg", scene, plan, "out.webp")
        self.assertEqual(cmd[cmd.index("-lossless") + 1], "1")
        self.assertNotIn("-preset", cmd)

    def test_lossy_command_flag(self):
        scene = parse_scene(SCENE)
        cmd = build_webp_command("ffmpeg", scene, webp_plan(scene),
                                 "out.webp")
        self.assertEqual(cmd[cmd.index("-lossless") + 1], "0")
        self.assertEqual(cmd[cmd.index("-quality") + 1], "80")


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class ExportTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_real_webp_header_dimensions_and_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "scene.webp"
            result = export_webp(self.scene, out)
            self.assertEqual((result.width, result.height), (160, 90))
            self.assertEqual(result.frames, 20)
            self.assertEqual(result.size_bytes, out.stat().st_size)
            self.assertGreater(result.size_bytes, 0)
            riff, webp, width, height, loop, chunks = webp_header(out)
            self.assertEqual((riff, webp), (b"RIFF", b"WEBP"))
            self.assertEqual((width, height), (160, 90))
            self.assertEqual(loop, 0)           # loops forever
            self.assertEqual(chunks, 20)        # one ANMF per frame
            if shutil.which("ffprobe"):
                self.assertEqual(probed_frames(out),
                                 ("webp_anim", 160, 90, 20))

    def test_scaled_trimmed_looping_webp(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "small.webp"
            result = export_webp(self.scene, out, width=80, fps=5,
                                 loop=3, quality=40,
                                 start=0.5, duration=1.0)
            self.assertEqual((result.width, result.height), (80, 45))
            self.assertEqual(result.frames, 5)
            self.assertEqual(result.duration, 1.0)
            _, _, width, height, loop, chunks = webp_header(out)
            self.assertEqual((width, height, loop, chunks),
                             (80, 45, 3, 5))
            if shutil.which("ffprobe"):
                self.assertEqual(probed_frames(out),
                                 ("webp_anim", 80, 45, 5))

    def test_lossless_uses_vp8l_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "lossless.webp"
            result = export_webp(self.scene, out, lossless=True,
                                 duration=0.5)
            self.assertTrue(result.lossless)
            data = out.read_bytes()
            self.assertEqual(data.count(b"ANMF"), 5)
            self.assertIn(b"VP8L", data)        # lossless bitstream
            if shutil.which("ffprobe"):
                self.assertEqual(probed_frames(out),
                                 ("webp_anim", 160, 90, 5))

    def test_caption_burn_in_changes_picture(self):
        track = CaptionTrack(cues=parse_srt(SRT))
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "plain.webp"
            captioned = Path(tmp) / "captioned.webp"
            export_webp(self.scene, plain, lossless=True)
            result = export_webp(self.scene, captioned, lossless=True,
                                 captions=track)
            self.assertIs(result.captions, track)
            self.assertNotEqual(plain.read_bytes(),
                                captioned.read_bytes())
            self.assertEqual(webp_header(captioned)[5], 20)

    def test_cli_webp_and_invalid_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "hello.webp"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(["webp", str(HELLO), "-o", str(out),
                             "--width", "320", "--fps", "10",
                             "--duration", "1"])
            self.assertEqual(code, 0)
            self.assertIn("320x180 WebP, 10 fps, 10 frames, 1s, "
                          "loops forever, quality 80, drawing preset",
                          stdout.getvalue())
            self.assertEqual(webp_header(out)[:5],
                             (b"RIFF", b"WEBP", 320, 180, 0))

            bad = Path(tmp) / "bad.webp"
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main(["webp", str(HELLO), "-o", str(bad),
                             "--quality", "999"])
            self.assertEqual(code, 1)
            self.assertIn("quality must be 0..100", stderr.getvalue())
            self.assertFalse(bad.exists())

    def test_cli_webp_lossless_with_captions(self):
        with tempfile.TemporaryDirectory() as tmp:
            srt = Path(tmp) / "subs.srt"
            srt.write_text(SRT)
            out = Path(tmp) / "hello.webp"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(["webp", str(HELLO), "-o", str(out),
                             "--lossless", "--duration", "1",
                             "--captions", str(srt)])
            self.assertEqual(code, 0)
            self.assertIn("lossless", stdout.getvalue())
            self.assertIn("captions subs.srt (1 cue(s), bottom)",
                          stdout.getvalue())
            self.assertTrue(out.is_file())


class VersionTests(unittest.TestCase):
    def test_version_bumped(self):
        self.assertEqual(__version__, "0.16.0")


if __name__ == "__main__":
    unittest.main()
