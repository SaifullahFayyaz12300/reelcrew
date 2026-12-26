import contextlib
import io
import json
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from reelcrew import __version__, export_spritesheet, spritesheet_plan
from reelcrew.cli import main
from reelcrew.scene import parse_scene
from reelcrew.spritesheet import SpritesheetError

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"

SCENE = ('<section class="scene" data-width="64" data-height="36" '
         'data-fps="10" data-duration="2" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="1" data-x="0" '
         'data-y="0" data-w="64" data-h="36" data-color="#ff0000"></div>'
         '<div data-kind="rect" data-start="1" data-end="2" data-x="0" '
         'data-y="0" data-w="64" data-h="36" data-color="#00ff00"></div>'
         '</section>')


def decode_png(data):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, width, height = 8, b"", None, None
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        if tag == b"IHDR":
            width, height = struct.unpack(">II", body[:8])
        elif tag == b"IDAT":
            idat += body
        pos += 12 + length
    raw = zlib.decompress(idat)
    stride = width * 3 + 1

    def pixel(x, y):
        i = y * stride + 1 + x * 3
        return tuple(raw[i:i + 3])

    return width, height, pixel


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)  # 20 frames at 10 fps

    def test_default_grid_is_near_square(self):
        plan = spritesheet_plan(self.scene)
        self.assertEqual((plan.frames, plan.columns, plan.rows), (20, 5, 4))
        self.assertEqual((plan.atlas_width, plan.atlas_height), (320, 144))

    def test_columns_padding_and_rects(self):
        plan = spritesheet_plan(self.scene, columns=4, padding=2, width=32)
        self.assertEqual((plan.frame_width, plan.frame_height), (32, 18))
        self.assertEqual((plan.columns, plan.rows), (4, 5))
        self.assertEqual(plan.frame_rect(0), (2, 2, 32, 18))
        self.assertEqual(plan.frame_rect(5), (36, 22, 32, 18))
        self.assertEqual(plan.atlas_width, 4 * 32 + 5 * 2)
        self.assertEqual(plan.atlas_height, 5 * 18 + 6 * 2)

    def test_trim_and_fps_cap(self):
        plan = spritesheet_plan(self.scene, fps=5, start=0.5, duration=1)
        self.assertEqual((plan.frames, plan.fps, plan.start), (5, 5.0, 0.5))
        self.assertAlmostEqual(plan.frame_time(2), 0.9)

    def test_bad_options(self):
        for kwargs in ({"columns": 0}, {"columns": 65}, {"padding": -1},
                       {"padding": 65}, {"columns": 2.5},
                       {"fps": 0}, {"start": 2}, {"width": 8}):
            with self.assertRaises(SpritesheetError, msg=str(kwargs)):
                spritesheet_plan(self.scene, **kwargs)


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_export_pixels_and_sidecar(self):
        out = self.dir / "atlas.png"
        result = export_spritesheet(self.scene, out, columns=5)
        width, height, pixel = decode_png(out.read_bytes())
        self.assertEqual((width, height), (320, 144))
        # Frame 0 (t=0) is red, frame 15 (t=1.5) is green.
        self.assertEqual(pixel(1, 1), (255, 0, 0))
        x, y = (15 % 5) * 64, (15 // 5) * 36
        self.assertEqual(pixel(x + 1, y + 1), (0, 255, 0))
        sidecar = json.loads((self.dir / "atlas.json").read_text())
        self.assertEqual(sidecar["frames"], 20)
        self.assertEqual(sidecar["image"], "atlas.png")
        self.assertEqual(sidecar["frame_rects"][15]["x"], x)
        self.assertEqual(sidecar["frame_rects"][15]["time"], 1.5)
        self.assertEqual(result.size_bytes, out.stat().st_size)

    def test_padding_filled_with_background(self):
        out = self.dir / "atlas.png"
        export_spritesheet(self.scene, out, columns=2, padding=3,
                           duration=0.2)
        _, _, pixel = decode_png(out.read_bytes())
        self.assertEqual(pixel(0, 0), (0x10, 0x13, 0x1a))
        self.assertEqual(pixel(4, 4), (255, 0, 0))

    def test_deterministic_and_atomic_overwrite(self):
        out = self.dir / "atlas.png"
        export_spritesheet(self.scene, out, columns=5)
        first = out.read_bytes()
        export_spritesheet(self.scene, out, columns=5)
        self.assertEqual(out.read_bytes(), first)
        self.assertEqual(list(self.dir.glob("*.tmp")), [])

    def test_non_png_output_refused(self):
        with self.assertRaises(SpritesheetError):
            export_spritesheet(self.scene, self.dir / "atlas.jpg")

    def test_cli_json_and_scene_overwrite_refusal(self):
        out = self.dir / "atlas.png"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["spritesheet", str(HELLO), "-o", str(out),
                         "--fps", "6", "--width", "320", "--json"])
        self.assertEqual(code, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["ok"])
        self.assertTrue(out.exists())
        self.assertTrue((self.dir / "atlas.json").exists())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["spritesheet", str(HELLO), "-o", str(HELLO),
                         "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(buf.getvalue())["ok"])

    def test_version(self):
        self.assertEqual(__version__, "0.18.0")


if __name__ == "__main__":
    unittest.main()
