import contextlib
import io
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from reelcrew import __version__, export_sheet, sheet_plan
from reelcrew.captions import CaptionError, load_captions
from reelcrew.cli import main
from reelcrew.scene import Scene, parse_scene
from reelcrew.sheet import (LABEL_H, SheetError, parse_sheet_times,
                            sheet_png)

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"

# 64x36, 10 fps, 2s = 20 frames.  Red for the first second, green for
# the second, so each tile's frame is visible in the pixels.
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
    assert all(raw[y * stride] == 0 for y in range(height))

    def pixel(x, y):
        i = y * stride + 1 + x * 3
        return tuple(raw[i:i + 3])

    return width, height, pixel


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)  # 20 frames at 10 fps

    def test_default_is_nine_even_tiles_near_square(self):
        plan = sheet_plan(self.scene)
        self.assertEqual(plan.count, 9)
        self.assertEqual((plan.columns, plan.rows), (3, 3))
        # Segment midpoints of 20 frames snapped down, all distinct.
        self.assertEqual(plan.frame_indices,
                         (1, 3, 5, 7, 10, 12, 14, 16, 18))
        self.assertEqual(plan.times,
                         tuple(i / 10 for i in plan.frame_indices))
        # Default tile width never upscales past the scene.
        self.assertEqual((plan.tile_width, plan.tile_height), (64, 36))
        self.assertEqual((plan.width, plan.height),
                         (8 * 2 + 3 * 64 + 2 * 8,
                          8 * 2 + 3 * (36 + LABEL_H) + 2 * 8))

    def test_count_one_is_the_middle_frame(self):
        plan = sheet_plan(self.scene, count=1)
        self.assertEqual(plan.frame_indices, (10,))
        self.assertEqual((plan.columns, plan.rows), (1, 1))

    def test_count_equal_to_frame_count_uses_every_frame(self):
        plan = sheet_plan(self.scene, count=20, columns=5)
        self.assertEqual(plan.frame_indices, tuple(range(20)))

    def test_explicit_times_snap_to_containing_frames(self):
        plan = sheet_plan(self.scene, times=[0, 0.55, 1.0, 1.99])
        self.assertEqual(plan.frame_indices, (0, 5, 10, 19))
        self.assertEqual(plan.times, (0.0, 0.5, 1.0, 1.9))
        self.assertEqual((plan.columns, plan.rows), (2, 2))

    def test_explicit_times_keep_the_given_order(self):
        plan = sheet_plan(self.scene, times=[1.5, 0.5], columns=2)
        self.assertEqual(plan.frame_indices, (15, 5))

    def test_explicit_width_may_upscale_and_keeps_aspect(self):
        plan = sheet_plan(self.scene, count=2, columns=2, width=128)
        self.assertEqual((plan.tile_width, plan.tile_height), (128, 72))

    def test_no_labels_and_zero_gap_shrink_the_sheet(self):
        plan = sheet_plan(self.scene, count=4, columns=2, gap=0,
                          labels=False)
        self.assertEqual((plan.width, plan.height), (128, 72))

    def test_background_colour_forms(self):
        self.assertEqual(sheet_plan(self.scene, background="#f00").background,
                         (255, 0, 0))
        self.assertEqual(
            sheet_plan(self.scene, background="white").background,
            (255, 255, 255))

    def test_parse_sheet_times(self):
        self.assertEqual(parse_sheet_times("0.5, 1.5,2"), (0.5, 1.5, 2.0))
        for bad in ("", "  ", "0.5,,1", "0.5,", "soon", "nan", "inf",
                    None, 1.5):
            with self.assertRaises(SheetError, msg=repr(bad)):
                parse_sheet_times(bad)


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_invalid_options_raise_plain_errors(self):
        bad = [
            dict(count=0), dict(count=121), dict(count=21),  # > frames
            dict(count=2.5), dict(count=True), dict(count="9"),
            dict(count=4, times=[0.5]),
            dict(times=[]), dict(times=[-0.1]), dict(times=[2.0]),
            dict(times=[2.5]), dict(times=["0.5"]), dict(times=[True]),
            dict(times=[float("nan")]), dict(times="0.5,1.5"),
            dict(times=[0.51, 0.59]),          # same containing frame
            dict(times=[0.5] * 121),
            dict(count=4, columns=0), dict(count=4, columns=13),
            dict(count=4, columns=5), dict(count=4, columns=2.0),
            dict(width=47), dict(width=1921), dict(width=64.0),
            dict(gap=-1), dict(gap=65), dict(gap=1.5),
            dict(labels="yes"), dict(background="octarine"),
            dict(background=""), dict(background=None),
        ]
        for kwargs in bad:
            with self.assertRaises(SheetError, msg=repr(kwargs)):
                sheet_plan(self.scene, **kwargs)

    def test_oversized_sheet_is_rejected_before_rendering(self):
        big = Scene(width=1920, height=1080, fps=24, duration=60.0)
        with self.assertRaises(SheetError):
            sheet_plan(big, count=120, columns=12, width=1920)

    def test_bad_scene_values_are_rejected(self):
        for scene in (Scene(width=0, height=36, fps=10, duration=2.0),
                      Scene(width=64, height=36, fps=0, duration=2.0),
                      Scene(width=64, height=36, fps=10, duration=0.0)):
            with self.assertRaises(SheetError):
                sheet_plan(scene)


class PngTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_tiles_show_their_frames_with_labels(self):
        png, plan = sheet_png(self.scene, times=[0.5, 1.5], columns=2)
        width, height, pixel = decode_png(png)
        self.assertEqual((width, height), (plan.width, plan.height))
        gap, tile_w, tile_h = plan.gap, plan.tile_width, plan.tile_height
        # Sheet background in the margin; red tile, then green tile.
        self.assertEqual(pixel(0, 0), plan.background)
        self.assertEqual(pixel(gap + 2, gap + 2), (255, 0, 0))
        self.assertEqual(pixel(gap + tile_w + gap + 2, gap + 2),
                         (0, 255, 0))
        # Label bar under the first tile: dark bar with bright ink.
        label_y = gap + tile_h
        self.assertEqual(pixel(gap + 1, label_y + 1), (10, 11, 14))
        ink = sum(1 for y in range(label_y, label_y + LABEL_H)
                  for x in range(gap, gap + tile_w)
                  if pixel(x, y) == (235, 238, 245))
        self.assertGreater(ink, 20)

    def test_no_labels_means_no_label_bar(self):
        png, plan = sheet_png(self.scene, count=2, columns=2,
                              labels=False, gap=0)
        _w, height, pixel = decode_png(png)
        self.assertEqual(height, plan.tile_height)
        self.assertEqual(pixel(2, height - 2), (255, 0, 0))

    def test_partial_last_row_keeps_background(self):
        png, plan = sheet_png(self.scene, count=5, columns=3,
                              background="#0000ff")
        _w, _h, pixel = decode_png(png)
        # Third cell of the second row is empty sheet background.
        x = plan.gap + 2 * (plan.tile_width + plan.gap) + 2
        y = plan.gap + (plan.tile_height + LABEL_H + plan.gap) + 2
        self.assertEqual(pixel(x, y), (0, 0, 255))

    def test_caption_burn_in_matches_the_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            srt = Path(tmp) / "subs.srt"
            srt.write_text(
                "1\n00:00:00,000 --> 00:00:01,000\nHELLO\n\n"
                "2\n00:00:01,000 --> 00:00:02,000\nWORLD\n")
            plain, _ = sheet_png(self.scene, times=[0.5, 1.5],
                                 columns=2, labels=False, gap=0)
            captioned, _ = sheet_png(self.scene, times=[0.5, 1.5],
                                     columns=2, labels=False, gap=0,
                                     captions=load_captions(srt))
        self.assertNotEqual(plain, captioned)
        _w, _h, pixel = decode_png(captioned)
        # Caption bar/text changes pixels in both tiles.
        _w2, _h2, plain_pixel = decode_png(plain)
        for x0 in (0, 64):
            changed = sum(1 for y in range(36) for x in range(x0, x0 + 64)
                          if pixel(x, y) != plain_pixel(x, y))
            self.assertGreater(changed, 20)

    def test_captions_past_the_end_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            srt = Path(tmp) / "subs.srt"
            srt.write_text("1\n00:00:00,000 --> 00:00:09,000\nHELLO\n")
            with self.assertRaises(CaptionError):
                sheet_png(self.scene, captions=load_captions(srt))


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_export_writes_png_and_reports_the_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "sheet.png"
            result = export_sheet(self.scene, out, count=4, columns=2)
            data = out.read_bytes()
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(result.size_bytes, len(data))
        self.assertEqual((result.count, result.columns, result.rows),
                         (4, 2, 2))
        self.assertEqual(result.frame_indices, (2, 7, 12, 17))

    def test_failed_export_preserves_previous_sheet(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "sheet.png"
            out.write_bytes(b"previous")
            with self.assertRaises(SheetError):
                export_sheet(self.scene, out, times=[9.9])
            self.assertEqual(out.read_bytes(), b"previous")
            self.assertEqual([p.name for p in Path(tmp).iterdir()],
                             ["sheet.png"])

    def test_output_directory_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SheetError):
                export_sheet(self.scene, tmp)


class CliTests(unittest.TestCase):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_cli_sheet_defaults_and_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "sheet.png"
            code, stdout, _ = self.run_cli(
                ["sheet", str(HELLO), "-o", str(out),
                 "--count", "6", "--cols", "3", "--width", "160"])
            self.assertEqual(code, 0)
            self.assertIn("6 tiles, 3x2 grid", stdout)
            width, height, _pixel = decode_png(out.read_bytes())
            self.assertEqual((width, height),
                             (8 * 2 + 3 * 160 + 2 * 8,
                              8 * 2 + 2 * (90 + LABEL_H) + 8))

    def test_cli_sheet_at_list_and_no_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "sheet.png"
            code, stdout, _ = self.run_cli(
                ["sheet", str(HELLO), "-o", str(out),
                 "--at", "0.5,1.5,2.5", "--cols", "3", "--no-labels"])
            self.assertEqual(code, 0)
            self.assertIn("3 tiles", stdout)
            self.assertIn("frames [12, 36, 60] at 0.5s, 1.5s, 2.5s", stdout)
            _w, height, _p = decode_png(out.read_bytes())
            self.assertEqual(height, 8 * 2 + 180)

    def test_cli_count_and_at_are_mutually_exclusive(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "sheet.png"
            with self.assertRaises(SystemExit) as caught:
                with contextlib.redirect_stderr(io.StringIO()):
                    main(["sheet", str(HELLO), "-o", str(out),
                          "--count", "4", "--at", "0.5"])
            self.assertEqual(caught.exception.code, 2)
            self.assertFalse(out.exists())

    def test_cli_invalid_options_write_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "sheet.png"
            for extra in (["--at", "9.9"], ["--at", "0.5,,1"],
                          ["--count", "0"], ["--cols", "99"],
                          ["--background", "octarine"],
                          ["--caption-size", "20"]):
                code, _stdout, stderr = self.run_cli(
                    ["sheet", str(HELLO), "-o", str(out)] + extra)
                self.assertEqual(code, 1, extra)
                self.assertIn("reelcrew: error:", stderr)
                self.assertFalse(out.exists(), extra)

    def test_version_is_0_6_0(self):
        self.assertEqual(__version__, "0.18.0")


if __name__ == "__main__":
    unittest.main()
