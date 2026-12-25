import contextlib
import io
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from reelcrew import __version__
from reelcrew.cli import main
from reelcrew.gif import (GifError, build_gif_command, export_gif,
                          gif_plan)
from reelcrew.scene import parse_scene

# 160x90, 10 fps, 2 seconds; a rect sweeping across.
SCENE = ('<section class="scene" data-width="160" data-height="90" '
         'data-fps="10" data-duration="2" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="2" '
         'data-x="0" data-x2="120" data-y="35" data-w="40" data-h="20" '
         'data-color="#f2c14e"></div></section>')

# Wider than the default caps: 1280x720 at 24 fps for 3 seconds.
BIG = ('<section class="scene" data-width="1280" data-height="720" '
       'data-fps="24" data-duration="3" data-background="#000000">'
       '<div data-kind="circle" data-start="0" data-end="3" '
       'data-x="640" data-y="360" data-r="80" '
       'data-color="#ffffff"></div></section>')

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"


def gif_header(path):
    """(signature, width, height, loop count or None) from the bytes."""
    data = Path(path).read_bytes()
    width, height = struct.unpack("<HH", data[6:10])
    at = data.find(b"NETSCAPE2.0")
    loop = struct.unpack("<H", data[at + 13:at + 15])[0] if at >= 0 \
        else None
    return data[:6], width, height, loop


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
        plan = gif_plan(self.scene)
        self.assertEqual((plan.width, plan.height), (160, 90))
        self.assertEqual(plan.fps, 10)          # scene fps, under cap
        self.assertEqual(plan.frames, 20)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.gif_duration, 2.0)
        self.assertEqual((plan.loop, plan.colors), (0, 256))

    def test_defaults_cap_fps_and_width(self):
        plan = gif_plan(parse_scene(BIG))
        self.assertEqual(plan.fps, 15)          # capped from 24
        self.assertEqual((plan.width, plan.height), (640, 360))
        self.assertEqual(plan.frames, 45)

    def test_fps_cap_never_invents_frames(self):
        self.assertEqual(gif_plan(self.scene, fps=30).fps, 10)
        plan = gif_plan(self.scene, fps=4)
        self.assertEqual((plan.fps, plan.frames), (4, 8))
        self.assertEqual(plan.frame_time(3), 0.75)

    def test_width_scaling_keeps_aspect_and_may_upscale(self):
        plan = gif_plan(self.scene, width=80)
        self.assertEqual((plan.width, plan.height), (80, 45))
        plan = gif_plan(self.scene, width=320)
        self.assertEqual((plan.width, plan.height), (320, 180))

    def test_trim_window(self):
        plan = gif_plan(self.scene, start=0.5, duration=1.0)
        self.assertEqual(plan.frames, 10)
        self.assertEqual(plan.frame_time(0), 0.5)
        self.assertEqual(plan.frame_time(9), 1.4)
        # duration defaults to the rest of the scene
        self.assertEqual(gif_plan(self.scene, start=1.5).frames, 5)
        # a window ending exactly at the scene end is fine
        gif_plan(self.scene, start=1.0, duration=1.0)


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_bad_options_raise_plain_errors(self):
        bad = [
            ({"fps": 0}, "fps must be"),
            ({"fps": -5}, "fps must be"),
            ({"fps": 51}, "fps must be"),
            ({"fps": float("nan")}, "finite"),
            ({"fps": "fast"}, "fps must be a number"),
            ({"width": 8}, "width must be 16..1920"),
            ({"width": 4000}, "width must be 16..1920"),
            ({"width": 100.5}, "width must be a whole number"),
            ({"loop": -1}, "loop must be 0..65535"),
            ({"loop": 65536}, "loop must be 0..65535"),
            ({"colors": 1}, "colors must be 2..256"),
            ({"colors": 257}, "colors must be 2..256"),
            ({"dither": "sparkle"}, "dither must be one of"),
            ({"start": -0.1}, "start must be 0 or more"),
            ({"start": 2.0}, "past the end of the scene"),
            ({"duration": 0}, "duration must be more than 0"),
            ({"start": 1.5, "duration": 1.0},
             "runs past the end of the scene"),
        ]
        for kwargs, message in bad:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(GifError) as ctx:
                    gif_plan(self.scene, **kwargs)
                self.assertIn(message, str(ctx.exception))

    def test_frame_count_guard(self):
        long_scene = parse_scene(SCENE.replace('data-duration="2"',
                                               'data-duration="600"'))
        with self.assertRaises(GifError) as ctx:
            gif_plan(long_scene)
        self.assertIn("frames (limit 3600)", str(ctx.exception))
        # ...but trimming the same scene is fine
        self.assertEqual(gif_plan(long_scene, duration=2).frames, 20)

    def test_invalid_export_writes_nothing_and_keeps_old_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "keep.gif"
            out.write_bytes(b"previous")
            with self.assertRaises(GifError):
                export_gif(self.scene, out, width=8)
            self.assertEqual(out.read_bytes(), b"previous")
            self.assertEqual(list(Path(tmp).iterdir()), [out])

    def test_output_directory_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(GifError):
                export_gif(self.scene, tmp)


class CommandTests(unittest.TestCase):
    def test_command_shape(self):
        scene = parse_scene(SCENE)
        plan = gif_plan(scene, width=80, fps=5, loop=3, colors=64,
                        dither="none")
        cmd = build_gif_command("ffmpeg", scene, plan, "out.gif")
        self.assertEqual(cmd[:2], ["ffmpeg", "-hide_banner"])
        self.assertIn("160x90", cmd)            # scene-sized input
        self.assertEqual(cmd[cmd.index("-r") + 1], "5")
        filt = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("scale=80:45:flags=lanczos", filt)
        self.assertIn("palettegen=max_colors=64:stats_mode=diff", filt)
        self.assertIn("paletteuse=dither=none", filt)
        self.assertEqual(cmd[cmd.index("-loop") + 1], "3")
        self.assertEqual(cmd[-3:], ["-f", "gif", "out.gif"])


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class ExportTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_real_gif_header_dimensions_and_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "scene.gif"
            result = export_gif(self.scene, out)
            self.assertEqual((result.width, result.height), (160, 90))
            self.assertEqual(result.frames, 20)
            self.assertEqual(result.size_bytes, out.stat().st_size)
            self.assertGreater(result.size_bytes, 0)
            signature, width, height, loop = gif_header(out)
            self.assertEqual(signature, b"GIF89a")
            self.assertEqual((width, height), (160, 90))
            self.assertEqual(loop, 0)           # loops forever
            if shutil.which("ffprobe"):
                self.assertEqual(probed_frames(out),
                                 ("gif", 160, 90, 20))

    def test_scaled_trimmed_looping_gif(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "small.gif"
            result = export_gif(self.scene, out, width=80, fps=5,
                                loop=3, colors=32, dither="bayer",
                                start=0.5, duration=1.0)
            self.assertEqual((result.width, result.height), (80, 45))
            self.assertEqual(result.frames, 5)
            self.assertEqual(result.duration, 1.0)
            signature, width, height, loop = gif_header(out)
            self.assertEqual(signature, b"GIF89a")
            self.assertEqual((width, height, loop), (80, 45, 3))
            if shutil.which("ffprobe"):
                self.assertEqual(probed_frames(out), ("gif", 80, 45, 5))

    def test_cli_gif_and_invalid_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "hello.gif"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(["gif", str(HELLO), "-o", str(out),
                             "--width", "320", "--fps", "10",
                             "--duration", "1"])
            self.assertEqual(code, 0)
            self.assertIn("320x180 GIF, 10 fps, 10 frames, 1s, "
                          "loops forever", stdout.getvalue())
            self.assertEqual(gif_header(out)[:3], (b"GIF89a", 320, 180))

            bad = Path(tmp) / "bad.gif"
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main(["gif", str(HELLO), "-o", str(bad),
                             "--colors", "999"])
            self.assertEqual(code, 1)
            self.assertIn("colors must be 2..256", stderr.getvalue())
            self.assertFalse(bad.exists())


class VersionTests(unittest.TestCase):
    def test_version_bumped(self):
        self.assertEqual(__version__, "0.16.0")


if __name__ == "__main__":
    unittest.main()
