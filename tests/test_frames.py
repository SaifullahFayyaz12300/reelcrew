import contextlib
import io
import json
import struct
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

from reelcrew import __version__, export_frames, frame_name, frames_plan
from reelcrew.captions import load_captions
from reelcrew.cli import main
from reelcrew.frames import FramesError, MAX_FRAMES
from reelcrew.scene import parse_scene

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"

# 64x36, 10 fps, 2s = 20 frames.  Red for the first second, green for
# the second, over a dark background, so the sampled frame is visible
# in the pixels.
SCENE = ('<section class="scene" data-width="64" data-height="36" '
         'data-fps="10" data-duration="2" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="1" data-x="0" '
         'data-y="0" data-w="64" data-h="36" data-color="#ff0000"></div>'
         '<div data-kind="rect" data-start="1" data-end="2" data-x="0" '
         'data-y="0" data-w="64" data-h="36" data-color="#00ff00"></div>'
         '</section>')


def decode_png(data):
    """(width, height, pixel(x, y)) from our own filter-0 RGB PNGs."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "bad PNG signature"
    pos, idat, width, height = 8, b"", None, None
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        if tag == b"IHDR":
            width, height, depth, colour = struct.unpack(">IIBB", body[:10])
            assert (depth, colour) == (8, 2)
        elif tag == b"IDAT":
            idat += body
        pos += 12 + length
    raw = zlib.decompress(idat)
    stride = width * 3 + 1
    assert len(raw) == stride * height

    def pixel(x, y):
        i = y * stride + 1 + x * 3
        return tuple(raw[i:i + 3])

    return width, height, pixel


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)  # 20 frames at 10 fps

    def test_default_is_frame_exact_at_scene_size(self):
        plan = frames_plan(self.scene)
        self.assertEqual((plan.width, plan.height), (64, 36))
        self.assertEqual(plan.fps, 10)
        self.assertEqual(plan.frames, 20)
        self.assertEqual((plan.start, plan.duration), (0.0, 2.0))
        self.assertEqual(plan.frame_time(0), 0.0)
        self.assertEqual(plan.frame_time(19), 1.9)
        self.assertEqual(plan.name(0), "frame_000001.png")
        self.assertEqual(plan.name(19), "frame_000020.png")

    def test_fps_is_a_cap_never_above_the_scene(self):
        self.assertEqual(frames_plan(self.scene, fps=5).frames, 10)
        self.assertEqual(frames_plan(self.scene, fps=60).fps, 10)
        with self.assertRaises(FramesError):
            frames_plan(self.scene, fps=0)
        with self.assertRaises(FramesError):
            frames_plan(self.scene, fps=61)
        with self.assertRaises(FramesError):
            frames_plan(self.scene, fps="fast")

    def test_width_keeps_aspect_and_may_upscale(self):
        plan = frames_plan(self.scene, width=128)
        self.assertEqual((plan.width, plan.height), (128, 72))
        with self.assertRaises(FramesError):
            frames_plan(self.scene, width=8)
        with self.assertRaises(FramesError):
            frames_plan(self.scene, width=3841)

    def test_trim_window(self):
        plan = frames_plan(self.scene, start=0.5, duration=1.0)
        self.assertEqual(plan.frames, 10)
        self.assertEqual(plan.frame_time(0), 0.5)
        self.assertEqual(plan.frame_time(9), 1.4)
        with self.assertRaises(FramesError):
            frames_plan(self.scene, start=2.0)
        with self.assertRaises(FramesError):
            frames_plan(self.scene, start=1.5, duration=1.0)
        with self.assertRaises(FramesError):
            frames_plan(self.scene, duration=0)
        with self.assertRaises(FramesError):
            frames_plan(self.scene, start=-0.1)

    def test_frame_count_cap_is_a_clear_error(self):
        long_scene = parse_scene(
            SCENE.replace('data-fps="10"', 'data-fps="60"')
                 .replace('data-duration="2"', 'data-duration="200"'))
        with self.assertRaises(FramesError) as ctx:
            frames_plan(long_scene)  # 200s at 60 fps = 12000 frames
        self.assertIn(str(MAX_FRAMES), str(ctx.exception))
        # Trimming back under the cap works.
        self.assertEqual(
            frames_plan(long_scene, duration=2).frames, 120)

    def test_prefix_validation(self):
        self.assertEqual(frame_name("shot", 2), "shot_000003.png")
        self.assertEqual(frames_plan(self.scene, prefix="shot-1.a").name(0),
                         "shot-1.a_000001.png")
        for bad in ("", "../evil", "a/b", "a b", "-lead", "manifest"):
            with self.assertRaises(FramesError, msg=bad):
                frames_plan(self.scene, prefix=bad)


class ZipExportTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_zip_holds_numbered_frames_and_manifest(self):
        out = self.dir / "frames.zip"
        result = export_frames(self.scene, out, fps=5)
        self.assertEqual(result.container, "zip")
        self.assertEqual(result.frames, 10)
        self.assertEqual(result.first_frame, "frame_000001.png")
        self.assertEqual(result.last_frame, "frame_000010.png")
        self.assertEqual(result.size_bytes, out.stat().st_size)
        with zipfile.ZipFile(out) as archive:
            names = archive.namelist()
            self.assertEqual(names[-1], "manifest.json")
            self.assertEqual(names[:-1],
                             [f"frame_{i + 1:06d}.png" for i in range(10)])
            # 5 fps over 2s: frames 1-5 red (0-0.8s), 6-10 green.
            _, _, first = decode_png(archive.read(names[0]))
            _, _, last = decode_png(archive.read(names[9]))
            self.assertEqual(first(0, 0), (255, 0, 0))
            self.assertEqual(last(0, 0), (0, 255, 0))
            manifest = json.loads(archive.read("manifest.json"))
        self.assertEqual(manifest["frames"], 10)
        self.assertEqual(manifest["fps"], 5)
        self.assertEqual((manifest["width"], manifest["height"]), (64, 36))
        self.assertEqual(manifest["frame_files"][0],
                         {"file": "frame_000001.png", "index": 0,
                          "time": 0.0})
        self.assertEqual(manifest["frame_files"][9]["time"], 1.8)
        self.assertFalse(manifest["captions_burned_in"])

    def test_zip_is_deterministic(self):
        one, two = self.dir / "one.zip", self.dir / "two.zip"
        export_frames(self.scene, one, fps=5)
        export_frames(self.scene, two, fps=5)
        self.assertEqual(one.read_bytes(), two.read_bytes())

    def test_failed_export_keeps_previous_zip(self):
        out = self.dir / "frames.zip"
        export_frames(self.scene, out, fps=5)
        before = out.read_bytes()
        with self.assertRaises(FramesError):
            export_frames(self.scene, out, fps=0)
        self.assertEqual(out.read_bytes(), before)
        self.assertEqual(list(self.dir.glob("*.tmp*")), [])

    def test_caption_burn_in(self):
        srt = self.dir / "subs.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nHELLO\n",
                       encoding="utf-8")
        out = self.dir / "frames.zip"
        result = export_frames(self.scene, out, fps=5,
                               captions=load_captions(srt))
        self.assertIsNotNone(result.captions)
        with zipfile.ZipFile(out) as archive:
            plain = archive.read("frame_000001.png")
            manifest = json.loads(archive.read("manifest.json"))
        self.assertTrue(manifest["captions_burned_in"])
        plain_out = self.dir / "plain.zip"
        export_frames(self.scene, plain_out, fps=5)
        with zipfile.ZipFile(plain_out) as archive:
            self.assertNotEqual(plain, archive.read("frame_000001.png"))


class DirectoryExportTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_directory_export(self):
        out = self.dir / "seq"
        result = export_frames(self.scene, out, start=1.0, duration=0.5)
        self.assertEqual(result.container, "directory")
        self.assertEqual(result.frames, 5)
        names = sorted(p.name for p in out.iterdir())
        self.assertEqual(names, [f"frame_{i + 1:06d}.png"
                                 for i in range(5)] + ["manifest.json"])
        _, _, pixel = decode_png((out / "frame_000001.png").read_bytes())
        self.assertEqual(pixel(0, 0), (0, 255, 0))  # second second
        self.assertGreater(result.size_bytes, 0)

    def test_existing_empty_folder_is_filled(self):
        out = self.dir / "seq"
        out.mkdir()
        export_frames(self.scene, out, fps=5)
        self.assertTrue((out / "frame_000010.png").is_file())

    def test_non_empty_folder_is_refused_untouched(self):
        out = self.dir / "seq"
        out.mkdir()
        stale = out / "frame_000099.png"
        stale.write_bytes(b"stale")
        with self.assertRaises(FramesError):
            export_frames(self.scene, out)
        self.assertEqual(stale.read_bytes(), b"stale")
        self.assertEqual([p.name for p in out.iterdir()],
                         ["frame_000099.png"])

    def test_existing_file_without_zip_suffix_is_refused(self):
        out = self.dir / "seq"
        out.write_bytes(b"not a folder")
        with self.assertRaises(FramesError):
            export_frames(self.scene, out)
        self.assertEqual(out.read_bytes(), b"not a folder")


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.scene_file = self.dir / "scene.html"
        self.scene_file.write_text(SCENE, encoding="utf-8")

    def run_cli(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cli_zip_and_json_summary(self):
        out = self.dir / "frames.zip"
        code, stdout, _ = self.run_cli(
            ["frames", str(self.scene_file), "-o", str(out),
             "--fps", "5", "--json"])
        self.assertEqual(code, 0)
        summary = json.loads(stdout)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["container"], "zip")
        self.assertEqual(summary["frames"], 10)
        self.assertEqual(summary["first_frame"], "frame_000001.png")
        self.assertTrue(out.is_file())

    def test_cli_plain_output_and_prefix(self):
        out = self.dir / "seq"
        code, stdout, _ = self.run_cli(
            ["frames", str(self.scene_file), "-o", str(out),
             "--prefix", "shot", "--duration", "0.3"])
        self.assertEqual(code, 0)
        self.assertIn("3 PNG frames", stdout)
        self.assertTrue((out / "shot_000003.png").is_file())

    def test_cli_refuses_to_overwrite_the_scene(self):
        before = self.scene_file.read_text(encoding="utf-8")
        code, stdout, _ = self.run_cli(
            ["frames", str(self.scene_file), "-o", str(self.scene_file),
             "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        self.assertEqual(self.scene_file.read_text(encoding="utf-8"),
                         before)

    def test_cli_error_is_json_with_json_flag(self):
        code, stdout, _ = self.run_cli(
            ["frames", str(self.scene_file), "-o",
             str(self.dir / "x.zip"), "--fps", "0", "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])
        self.assertFalse((self.dir / "x.zip").exists())

    def test_hello_example_exports(self):
        out = self.dir / "hello.zip"
        code, stdout, _ = self.run_cli(
            ["frames", str(HELLO), "-o", str(out), "--fps", "8",
             "--width", "320", "--json"])
        self.assertEqual(code, 0)
        summary = json.loads(stdout)
        self.assertEqual((summary["width"], summary["height"]),
                         (320, 180))
        self.assertEqual(summary["frames"], 24)  # 3s at 8 fps

    def test_version(self):
        self.assertEqual(__version__, "0.15.0")


if __name__ == "__main__":
    unittest.main()
