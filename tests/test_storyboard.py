import contextlib
import io
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from reelcrew import __version__
from reelcrew.cli import main
from reelcrew.scene import Scene, parse_scene
from reelcrew.storyboard import (GAP, LABEL_H, StoryboardError, encode_png,
                                 sample_times, sheet_layout, storyboard,
                                 storyboard_png)

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"

SCENE = ('<section class="scene" data-width="640" data-height="360" '
         'data-fps="24" data-duration="3" data-background="#10131a">'
         '<div data-kind="rect" data-start="0" data-end="3" data-x="0" '
         'data-y="0" data-w="640" data-h="360" data-color="#ff0000"></div>'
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


class SampleTimesTests(unittest.TestCase):
    def test_midpoint_sampling_avoids_both_ends(self):
        self.assertEqual(sample_times(3.0, 6),
                         [0.25, 0.75, 1.25, 1.75, 2.25, 2.75])

    def test_single_frame_is_the_middle(self):
        self.assertEqual(sample_times(4.0, 1), [2.0])

    def test_never_samples_the_exact_end(self):
        for frames in (1, 2, 7, 60):
            times = sample_times(5.0, frames)
            self.assertTrue(all(0 < t < 5.0 for t in times))
            self.assertEqual(len(times), frames)


class LayoutTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)  # 640x360, 3s

    def test_grid_math(self):
        # thumbs 320x180, 3 cols x 2 rows, 8px gaps, 22px label bars
        self.assertEqual(sheet_layout(self.scene, 6, 3, 320),
                         (992, 428, 320, 180, 2))

    def test_partial_last_row_still_counts_a_row(self):
        self.assertEqual(sheet_layout(self.scene, 5, 3, 320)[4], 2)
        self.assertEqual(sheet_layout(self.scene, 4, 4, 320)[4], 1)

    def test_never_upscales_past_scene_width(self):
        small = Scene(width=160, height=90, fps=10, duration=1.0)
        _w, _h, thumb_w, thumb_h, _rows = sheet_layout(small, 2, 2, 320)
        self.assertEqual((thumb_w, thumb_h), (160, 90))


class PngTests(unittest.TestCase):
    def test_encode_png_round_trip(self):
        data = encode_png(2, 1, bytes([255, 0, 0, 0, 0, 255]))
        width, height, pixel = decode_png(data)
        self.assertEqual((width, height), (2, 1))
        self.assertEqual(pixel(0, 0), (255, 0, 0))
        self.assertEqual(pixel(1, 0), (0, 0, 255))

    def test_encode_png_rejects_wrong_pixel_count(self):
        with self.assertRaises(StoryboardError):
            encode_png(2, 2, b"\x00" * 5)

    def test_sheet_pixels_and_label_bar(self):
        scene = parse_scene(SCENE)  # solid red every frame
        png, times = storyboard_png(scene, frames=6, columns=3,
                                    thumb_width=320)
        self.assertEqual(times, (0.25, 0.75, 1.25, 1.75, 2.25, 2.75))
        width, height, pixel = decode_png(png)
        self.assertEqual((width, height), (992, 428))
        # First thumbnail is the red frame; sheet background is dark.
        self.assertEqual(pixel(GAP + 5, GAP + 5), (255, 0, 0))
        self.assertNotEqual(pixel(0, 0), (255, 0, 0))
        # Label bar under the first thumb: dark bar, bright label ink.
        label_y = GAP + 180
        self.assertEqual(pixel(GAP + 2, label_y + 2), (10, 11, 14))
        ink = sum(1 for y in range(label_y, label_y + LABEL_H)
                  for x in range(GAP, GAP + 320)
                  if pixel(x, y) == (235, 238, 245))
        self.assertGreater(ink, 50)


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_invalid_options_raise_plain_errors(self):
        bad = [dict(frames=0), dict(frames=121), dict(frames=2.5),
               dict(frames=True), dict(columns=0), dict(columns=13),
               dict(frames=2, columns=3), dict(thumb_width=10),
               dict(thumb_width=5000)]
        for kwargs in bad:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(StoryboardError):
                    storyboard_png(self.scene, **kwargs)

    def test_invalid_duration_and_sample_args(self):
        with self.assertRaises(StoryboardError):
            sample_times(0, 6)
        with self.assertRaises(StoryboardError):
            sample_times(3.0, 0)


class CliTests(unittest.TestCase):
    def test_cli_storyboard_on_hello_example(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "sheet.png"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(["storyboard", str(HELLO), "-o", str(out)])
            self.assertEqual(code, 0)
            self.assertIn("6 frames", stdout.getvalue())
            self.assertIn("992x428", stdout.getvalue())
            width, height, _pixel = decode_png(out.read_bytes())
            self.assertEqual((width, height), (992, 428))

    def test_cli_options_and_parent_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "sheet.png"
            with contextlib.redirect_stdout(io.StringIO()):
                code = main(["storyboard", str(HELLO), "-o", str(out),
                             "--frames", "4", "--columns", "2",
                             "--thumb-width", "160"])
            self.assertEqual(code, 0)
            width, height, _pixel = decode_png(out.read_bytes())
            # thumbs 160x90, 2x2 grid
            self.assertEqual((width, height), (344, 248))

    def test_cli_invalid_options_exit_1_without_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "sheet.png"
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main(["storyboard", str(HELLO), "-o", str(out),
                             "--frames", "0"])
            self.assertEqual(code, 1)
            self.assertIn("frames must be", stderr.getvalue())
            self.assertFalse(out.exists())

    def test_write_result_fields(self):
        scene = parse_scene(SCENE)
        with tempfile.TemporaryDirectory() as tmp:
            result = storyboard(scene, Path(tmp) / "s.png", frames=3,
                                columns=3, thumb_width=320)
            self.assertEqual((result.frames, result.columns, result.rows),
                             (3, 3, 1))
            self.assertEqual(result.times, (0.5, 1.5, 2.5))
            self.assertTrue(result.output.is_file())

    def test_version_bumped(self):
        self.assertEqual(__version__, "0.11.0")


if __name__ == "__main__":
    unittest.main()
