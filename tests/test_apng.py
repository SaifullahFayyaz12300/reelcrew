import contextlib
import io
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from reelcrew import __version__
from reelcrew.apng import (ApngError, apng_plan, build_apng_command,
                           export_apng)
from reelcrew.captions import CaptionError, CaptionTrack, parse_srt
from reelcrew.cli import main
from reelcrew.scene import parse_scene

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

SRT = "1\n00:00:00,000 --> 00:00:01,500\nHELLO APNG\n"


def apng_chunks(path):
    """(signature, width, height, acTL frames, acTL plays, fcTL count).

    Walks the PNG chunk list properly: IHDR carries the canvas size
    and the acTL chunk carries num_frames then num_plays (0 =
    forever), each as a big-endian 32-bit integer; every animation
    frame has one fcTL chunk.
    """
    data = Path(path).read_bytes()
    width = height = frames = plays = None
    fctl = 0
    at = 8
    while at + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[at:at + 8])
        body = data[at + 8:at + 8 + length]
        if kind == b"IHDR":
            width, height = struct.unpack(">II", body[:8])
        elif kind == b"acTL":
            frames, plays = struct.unpack(">II", body[:8])
        elif kind == b"fcTL":
            fctl += 1
        at += 12 + length
    return data[:8], width, height, frames, plays, fctl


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
        plan = apng_plan(self.scene)
        self.assertEqual((plan.width, plan.height), (160, 90))
        self.assertEqual(plan.fps, 10)          # scene fps, under cap
        self.assertEqual(plan.frames, 20)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.apng_duration, 2.0)
        self.assertEqual((plan.loop, plan.plays), (0, 0))
        self.assertEqual(plan.compression, 6)
        self.assertIsNone(plan.captions)

    def test_defaults_cap_fps_and_width(self):
        plan = apng_plan(parse_scene(BIG))
        self.assertEqual(plan.fps, 15)          # capped from 30
        self.assertEqual((plan.width, plan.height), (640, 360))
        self.assertEqual(plan.frames, 45)

    def test_fps_cap_never_invents_frames(self):
        self.assertEqual(apng_plan(self.scene, fps=60).fps, 10)
        plan = apng_plan(self.scene, fps=4)
        self.assertEqual((plan.fps, plan.frames), (4, 8))
        self.assertEqual(plan.frame_time(3), 0.75)

    def test_width_scaling_keeps_aspect_and_may_upscale(self):
        plan = apng_plan(self.scene, width=80)
        self.assertEqual((plan.width, plan.height), (80, 45))
        plan = apng_plan(self.scene, width=320)
        self.assertEqual((plan.width, plan.height), (320, 180))

    def test_trim_window(self):
        plan = apng_plan(self.scene, start=0.5, duration=1.0)
        self.assertEqual(plan.frames, 10)
        self.assertEqual(plan.frame_time(0), 0.5)
        self.assertEqual(plan.frame_time(9), 1.4)
        # duration defaults to the rest of the scene
        self.assertEqual(apng_plan(self.scene, start=1.5).frames, 5)
        # a window ending exactly at the scene end is fine
        apng_plan(self.scene, start=1.0, duration=1.0)

    def test_loop_maps_to_play_count(self):
        # Same meaning as gif/webp: 0 = forever, N = N extra plays,
        # so the stored acTL play count is 0 or N + 1.
        self.assertEqual(apng_plan(self.scene, loop=0).plays, 0)
        self.assertEqual(apng_plan(self.scene, loop=1).plays, 2)
        self.assertEqual(apng_plan(self.scene, loop=3).plays, 4)
        plan = apng_plan(self.scene, loop=65534, compression=9)
        self.assertEqual((plan.loop, plan.plays), (65534, 65535))
        self.assertEqual(plan.compression, 9)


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
            ({"loop": -1}, "loop must be 0..65534"),
            ({"loop": 65535}, "loop must be 0..65534"),
            ({"compression": -1}, "compression must be 0..9"),
            ({"compression": 10}, "compression must be 0..9"),
            ({"compression": 6.5}, "compression must be a whole number"),
            ({"start": -0.1}, "start must be 0 or more"),
            ({"start": 2.0}, "past the end of the scene"),
            ({"duration": 0}, "duration must be more than 0"),
            ({"start": 1.5, "duration": 1.0},
             "runs past the end of the scene"),
        ]
        for kwargs, message in bad:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ApngError) as ctx:
                    apng_plan(self.scene, **kwargs)
                self.assertIn(message, str(ctx.exception))

    def test_frame_count_guard(self):
        long_scene = parse_scene(SCENE.replace('data-duration="2"',
                                               'data-duration="600"'))
        with self.assertRaises(ApngError) as ctx:
            apng_plan(long_scene)
        self.assertIn("frames (limit 3600)", str(ctx.exception))
        # ...but trimming the same scene is fine
        self.assertEqual(apng_plan(long_scene, duration=2).frames, 20)

    def test_captions_validated_against_scene(self):
        track = CaptionTrack(cues=parse_srt(SRT))
        plan = apng_plan(self.scene, captions=track)
        self.assertIs(plan.captions, track)
        late = CaptionTrack(cues=parse_srt(
            "1\n00:00:01,000 --> 00:00:09,000\nTOO LATE\n"))
        with self.assertRaises(CaptionError):
            apng_plan(self.scene, captions=late)

    def test_invalid_export_writes_nothing_and_keeps_old_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "keep.apng"
            out.write_bytes(b"previous")
            with self.assertRaises(ApngError):
                export_apng(self.scene, out, compression=99)
            self.assertEqual(out.read_bytes(), b"previous")
            self.assertEqual(list(Path(tmp).iterdir()), [out])

    def test_output_directory_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ApngError):
                export_apng(self.scene, tmp)


class CommandTests(unittest.TestCase):
    def test_command_shape(self):
        scene = parse_scene(SCENE)
        plan = apng_plan(scene, width=80, fps=5, loop=3, compression=9)
        cmd = build_apng_command("ffmpeg", scene, plan, "out.apng")
        self.assertEqual(cmd[:2], ["ffmpeg", "-hide_banner"])
        self.assertIn("160x90", cmd)            # scene-sized input
        self.assertEqual(cmd[cmd.index("-r") + 1], "5")
        self.assertEqual(cmd[cmd.index("-vf") + 1],
                         "scale=80:45:flags=lanczos")
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "apng")
        self.assertEqual(cmd[cmd.index("-compression_level") + 1], "9")
        # loop 3 = first play + 3 loops = 4 plays in the acTL chunk
        self.assertEqual(cmd[cmd.index("-plays") + 1], "4")
        self.assertEqual(cmd[-3:], ["-f", "apng", "out.apng"])

    def test_forever_loop_plays_zero(self):
        scene = parse_scene(SCENE)
        cmd = build_apng_command("ffmpeg", scene, apng_plan(scene),
                                 "out.apng")
        self.assertEqual(cmd[cmd.index("-plays") + 1], "0")
        self.assertEqual(cmd[cmd.index("-compression_level") + 1], "6")


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class ExportTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_real_apng_chunks_dimensions_and_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "scene.apng"
            result = export_apng(self.scene, out)
            self.assertEqual((result.width, result.height), (160, 90))
            self.assertEqual(result.frames, 20)
            self.assertEqual((result.loop, result.plays), (0, 0))
            self.assertEqual(result.size_bytes, out.stat().st_size)
            self.assertGreater(result.size_bytes, 0)
            sig, width, height, frames, plays, fctl = apng_chunks(out)
            self.assertEqual(sig, b"\x89PNG\r\n\x1a\n")
            self.assertEqual((width, height), (160, 90))
            self.assertEqual((frames, plays), (20, 0))  # loops forever
            self.assertEqual(fctl, 20)          # one fcTL per frame
            if shutil.which("ffprobe"):
                self.assertEqual(probed_frames(out),
                                 ("apng", 160, 90, 20))

    def test_scaled_trimmed_looping_apng(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "small.apng"
            result = export_apng(self.scene, out, width=80, fps=5,
                                 loop=3, compression=9,
                                 start=0.5, duration=1.0)
            self.assertEqual((result.width, result.height), (80, 45))
            self.assertEqual(result.frames, 5)
            self.assertEqual(result.duration, 1.0)
            self.assertEqual((result.loop, result.plays), (3, 4))
            _, width, height, frames, plays, fctl = apng_chunks(out)
            self.assertEqual((width, height, frames, plays, fctl),
                             (80, 45, 5, 4, 5))
            if shutil.which("ffprobe"):
                self.assertEqual(probed_frames(out),
                                 ("apng", 80, 45, 5))

    def test_compression_levels_both_encode(self):
        with tempfile.TemporaryDirectory() as tmp:
            for level in (0, 9):
                out = Path(tmp) / f"c{level}.apng"
                result = export_apng(self.scene, out, compression=level,
                                     duration=0.5)
                self.assertEqual(result.compression, level)
                self.assertEqual(apng_chunks(out)[3], 5)

    def test_caption_burn_in_changes_picture(self):
        track = CaptionTrack(cues=parse_srt(SRT))
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "plain.apng"
            captioned = Path(tmp) / "captioned.apng"
            export_apng(self.scene, plain)
            result = export_apng(self.scene, captioned, captions=track)
            self.assertIs(result.captions, track)
            self.assertNotEqual(plain.read_bytes(),
                                captioned.read_bytes())
            self.assertEqual(apng_chunks(captioned)[3], 20)

    def test_cli_apng_and_invalid_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "hello.apng"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(["apng", str(HELLO), "-o", str(out),
                             "--width", "320", "--fps", "10",
                             "--duration", "1"])
            self.assertEqual(code, 0)
            self.assertIn("320x180 APNG, 10 fps, 10 frames, 1s, "
                          "loops forever, lossless, compression 6",
                          stdout.getvalue())
            self.assertEqual(apng_chunks(out)[1:],
                             (320, 180, 10, 0, 10))

            bad = Path(tmp) / "bad.apng"
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main(["apng", str(HELLO), "-o", str(bad),
                             "--compression", "99"])
            self.assertEqual(code, 1)
            self.assertIn("compression must be 0..9", stderr.getvalue())
            self.assertFalse(bad.exists())

    def test_cli_apng_loop_with_captions(self):
        with tempfile.TemporaryDirectory() as tmp:
            srt = Path(tmp) / "subs.srt"
            srt.write_text(SRT)
            out = Path(tmp) / "hello.apng"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(["apng", str(HELLO), "-o", str(out),
                             "--loop", "2", "--duration", "1",
                             "--captions", str(srt)])
            self.assertEqual(code, 0)
            self.assertIn("loops 2 time(s)", stdout.getvalue())
            self.assertIn("captions subs.srt (1 cue(s), bottom)",
                          stdout.getvalue())
            self.assertEqual(apng_chunks(out)[4], 3)  # 1 play + 2 loops


class VersionTests(unittest.TestCase):
    def test_version_bumped(self):
        self.assertEqual(__version__, "0.16.0")


if __name__ == "__main__":
    unittest.main()
