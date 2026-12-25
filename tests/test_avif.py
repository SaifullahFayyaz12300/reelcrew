import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from reelcrew import __version__
from reelcrew.avif import (AvifError, avif_plan, build_avif_command,
                           export_avif)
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

SRT = "1\n00:00:00,000 --> 00:00:01,500\nHELLO AVIF\n"


def avif_brand(path):
    """The ftyp major brand: b'avis' marks an animated AVIF."""
    data = Path(path).read_bytes()
    return data[4:8], data[8:12]


def probed_animation(path):
    """(codec, width, height, frames) of the animation stream.

    An animated AVIF carries a still primary image plus the avis
    track; the track is the stream with the most frames.
    """
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames",
         "-show_entries",
         "stream=codec_name,width,height,nb_read_frames",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True).stdout.strip()
    rows = []
    for line in out.splitlines():
        codec, width, height, frames = line.split(",")
        rows.append((codec, int(width), int(height), int(frames)))
    return max(rows, key=lambda row: row[3])


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_defaults_keep_small_scene_as_is(self):
        plan = avif_plan(self.scene)
        self.assertEqual((plan.width, plan.height), (160, 90))
        self.assertEqual(plan.fps, 10)          # scene fps, under cap
        self.assertEqual(plan.frames, 20)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.avif_duration, 2.0)
        self.assertEqual(plan.loop, 0)
        self.assertEqual((plan.crf, plan.speed), (32, 6))
        self.assertIsNone(plan.captions)

    def test_defaults_cap_fps_and_width(self):
        plan = avif_plan(parse_scene(BIG))
        self.assertEqual(plan.fps, 24)          # capped from 30
        self.assertEqual((plan.width, plan.height), (960, 540))
        self.assertEqual(plan.frames, 72)

    def test_fps_cap_never_invents_frames(self):
        self.assertEqual(avif_plan(self.scene, fps=60).fps, 10)
        plan = avif_plan(self.scene, fps=4)
        self.assertEqual((plan.fps, plan.frames), (4, 8))
        self.assertEqual(plan.frame_time(3), 0.75)

    def test_width_scaling_keeps_aspect_and_may_upscale(self):
        plan = avif_plan(self.scene, width=80)
        self.assertEqual((plan.width, plan.height), (80, 45))
        plan = avif_plan(self.scene, width=320)
        self.assertEqual((plan.width, plan.height), (320, 180))
        # odd sizes stay legal (full-chroma 4:4:4, no subsampling)
        plan = avif_plan(self.scene, width=161)
        self.assertEqual((plan.width, plan.height), (161, 91))

    def test_trim_window(self):
        plan = avif_plan(self.scene, start=0.5, duration=1.0)
        self.assertEqual(plan.frames, 10)
        self.assertEqual(plan.frame_time(0), 0.5)
        self.assertEqual(plan.frame_time(9), 1.4)
        # duration defaults to the rest of the scene
        self.assertEqual(avif_plan(self.scene, start=1.5).frames, 5)
        # a window ending exactly at the scene end is fine
        avif_plan(self.scene, start=1.0, duration=1.0)

    def test_quality_and_speed_extremes(self):
        plan = avif_plan(self.scene, loop=65535, crf=0, speed=0)
        self.assertEqual((plan.loop, plan.crf, plan.speed),
                         (65535, 0, 0))
        plan = avif_plan(self.scene, crf=63, speed=8)
        self.assertEqual((plan.crf, plan.speed), (63, 8))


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
            ({"crf": -1}, "crf must be 0..63"),
            ({"crf": 64}, "crf must be 0..63"),
            ({"crf": 32.5}, "crf must be a whole number"),
            ({"speed": -1}, "speed must be 0..8"),
            ({"speed": 9}, "speed must be 0..8"),
            ({"speed": "fast"}, "speed must be a whole number"),
            ({"start": -0.1}, "start must be 0 or more"),
            ({"start": 2.0}, "past the end of the scene"),
            ({"duration": 0}, "duration must be more than 0"),
            ({"start": 1.5, "duration": 1.0},
             "runs past the end of the scene"),
        ]
        for kwargs, message in bad:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(AvifError) as ctx:
                    avif_plan(self.scene, **kwargs)
                self.assertIn(message, str(ctx.exception))

    def test_frame_count_guard(self):
        long_scene = parse_scene(SCENE.replace('data-duration="2"',
                                               'data-duration="600"'))
        with self.assertRaises(AvifError) as ctx:
            avif_plan(long_scene)
        self.assertIn("frames (limit 3600)", str(ctx.exception))
        # ...but trimming the same scene is fine
        self.assertEqual(avif_plan(long_scene, duration=2).frames, 20)

    def test_captions_validated_against_scene(self):
        track = CaptionTrack(cues=parse_srt(SRT))
        plan = avif_plan(self.scene, captions=track)
        self.assertIs(plan.captions, track)
        late = CaptionTrack(cues=parse_srt(
            "1\n00:00:01,000 --> 00:00:09,000\nTOO LATE\n"))
        with self.assertRaises(CaptionError):
            avif_plan(self.scene, captions=late)

    def test_invalid_export_writes_nothing_and_keeps_old_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "keep.avif"
            out.write_bytes(b"previous")
            with self.assertRaises(AvifError):
                export_avif(self.scene, out, crf=99)
            self.assertEqual(out.read_bytes(), b"previous")
            self.assertEqual(list(Path(tmp).iterdir()), [out])

    def test_output_directory_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(AvifError):
                export_avif(self.scene, tmp)


class CommandTests(unittest.TestCase):
    def test_command_shape(self):
        scene = parse_scene(SCENE)
        plan = avif_plan(scene, width=80, fps=5, loop=3, crf=20,
                         speed=4)
        cmd = build_avif_command("ffmpeg", scene, plan, "out.avif")
        self.assertEqual(cmd[:2], ["ffmpeg", "-hide_banner"])
        self.assertIn("160x90", cmd)            # scene-sized input
        self.assertEqual(cmd[cmd.index("-r") + 1], "5")
        self.assertEqual(cmd[cmd.index("-vf") + 1],
                         "scale=80:45:flags=lanczos")
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "libaom-av1")
        self.assertEqual(cmd[cmd.index("-crf") + 1], "20")
        # constant quality needs a zero bitrate target, or libaom
        # treats the CRF as a cap instead
        self.assertEqual(cmd[cmd.index("-b:v") + 1], "0")
        self.assertEqual(cmd[cmd.index("-cpu-used") + 1], "4")
        self.assertEqual(cmd[cmd.index("-pix_fmt", cmd.index("-c:v")) + 1], "yuv444p")
        self.assertEqual(cmd[cmd.index("-loop") + 1], "3")
        self.assertEqual(cmd[-3:], ["-f", "avif", "out.avif"])

    def test_defaults_in_command(self):
        scene = parse_scene(SCENE)
        cmd = build_avif_command("ffmpeg", scene, avif_plan(scene),
                                 "out.avif")
        self.assertEqual(cmd[cmd.index("-crf") + 1], "32")
        self.assertEqual(cmd[cmd.index("-cpu-used") + 1], "6")
        self.assertEqual(cmd[cmd.index("-loop") + 1], "0")


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class ExportTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_real_avif_brand_dimensions_and_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "scene.avif"
            result = export_avif(self.scene, out)
            self.assertEqual((result.width, result.height), (160, 90))
            self.assertEqual(result.frames, 20)
            self.assertEqual(result.loop, 0)
            self.assertEqual((result.crf, result.speed), (32, 6))
            self.assertEqual(result.size_bytes, out.stat().st_size)
            self.assertGreater(result.size_bytes, 0)
            self.assertEqual(avif_brand(out), (b"ftyp", b"avis"))
            if shutil.which("ffprobe"):
                self.assertEqual(probed_animation(out),
                                 ("av1", 160, 90, 20))

    def test_scaled_trimmed_looping_avif(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "small.avif"
            result = export_avif(self.scene, out, width=80, fps=5,
                                 loop=3, crf=20, speed=8,
                                 start=0.5, duration=1.0)
            self.assertEqual((result.width, result.height), (80, 45))
            self.assertEqual(result.frames, 5)
            self.assertEqual(result.duration, 1.0)
            self.assertEqual(result.loop, 3)
            self.assertEqual(avif_brand(out), (b"ftyp", b"avis"))
            if shutil.which("ffprobe"):
                self.assertEqual(probed_animation(out),
                                 ("av1", 80, 45, 5))

    def test_odd_size_and_lossless_crf_encode(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "odd.avif"
            result = export_avif(self.scene, out, width=161, crf=0,
                                 speed=8, duration=0.5)
            self.assertEqual((result.width, result.height), (161, 91))
            self.assertEqual(result.crf, 0)
            if shutil.which("ffprobe"):
                self.assertEqual(probed_animation(out),
                                 ("av1", 161, 91, 5))

    def test_caption_burn_in_changes_picture(self):
        track = CaptionTrack(cues=parse_srt(SRT))
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "plain.avif"
            captioned = Path(tmp) / "captioned.avif"
            export_avif(self.scene, plain, speed=8)
            result = export_avif(self.scene, captioned, speed=8,
                                 captions=track)
            self.assertIs(result.captions, track)
            self.assertNotEqual(plain.read_bytes(),
                                captioned.read_bytes())
            self.assertEqual(result.to_dict()["captions"], 1)

    def test_cli_avif_and_invalid_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "hello.avif"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(["avif", str(HELLO), "-o", str(out),
                             "--width", "320", "--fps", "10",
                             "--duration", "1"])
            self.assertEqual(code, 0)
            self.assertIn("320x180 AVIF, 10 fps, 10 frames, 1s, "
                          "loops forever, crf 32, speed 6",
                          stdout.getvalue())
            self.assertEqual(avif_brand(out), (b"ftyp", b"avis"))
            if shutil.which("ffprobe"):
                self.assertEqual(probed_animation(out),
                                 ("av1", 320, 180, 10))

            bad = Path(tmp) / "bad.avif"
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main(["avif", str(HELLO), "-o", str(bad),
                             "--crf", "99"])
            self.assertEqual(code, 1)
            self.assertIn("crf must be 0..63", stderr.getvalue())
            self.assertFalse(bad.exists())

    def test_cli_avif_json_loop_captions_and_overwrite_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            srt = Path(tmp) / "subs.srt"
            srt.write_text(SRT)
            out = Path(tmp) / "hello.avif"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(["avif", str(HELLO), "-o", str(out),
                             "--loop", "2", "--duration", "1",
                             "--captions", str(srt), "--json"])
            self.assertEqual(code, 0)
            summary = json.loads(stdout.getvalue())
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["format"], "avif")
            self.assertEqual((summary["width"], summary["height"]),
                             (640, 360))
            self.assertEqual(summary["frames"], 24)
            self.assertEqual(summary["loop"], 2)
            self.assertEqual(summary["captions"], 1)
            self.assertGreater(summary["size_bytes"], 0)

            # --json consumers get JSON on failure too
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(["avif", str(HELLO), "-o",
                             str(Path(tmp) / "bad.avif"),
                             "--speed", "99", "--json"])
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(stdout.getvalue())["ok"])

            # the scene file itself is never overwritten
            scene_copy = Path(tmp) / "scene.html"
            scene_copy.write_text(HELLO.read_text())
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main(["avif", str(scene_copy),
                             "-o", str(scene_copy)])
            self.assertEqual(code, 1)
            self.assertIn("overwrite the scene", stderr.getvalue())
            self.assertIn("HELLO REELCREW", scene_copy.read_text())


class VersionTests(unittest.TestCase):
    def test_version_bumped(self):
        self.assertEqual(__version__, "0.16.0")


if __name__ == "__main__":
    unittest.main()
