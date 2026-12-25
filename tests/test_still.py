import contextlib
import io
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from reelcrew import __version__, export_still, still_plan
from reelcrew.captions import CaptionError, load_captions
from reelcrew.cli import main
from reelcrew.scene import Scene, parse_scene
from reelcrew.still import StillError, scale_frame, still_png

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"

# 64x36, 10 fps, 2s = 20 frames.  Red for the first second, green for
# the second, over a dark background, so the chosen frame is visible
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

    def test_default_is_the_middle_frame_at_scene_size(self):
        plan = still_plan(self.scene)
        self.assertEqual((plan.frame_index, plan.time), (10, 1.0))
        self.assertEqual((plan.width, plan.height), (64, 36))

    def test_frame_selector(self):
        self.assertEqual(still_plan(self.scene, frame=0).time, 0.0)
        last = still_plan(self.scene, frame=19)
        self.assertEqual((last.frame_index, last.time), (19, 1.9))

    def test_at_snaps_to_the_containing_frame(self):
        # 0.95s lies inside frame 9 (0.9s); the still is that frame,
        # not an invented in-between picture.
        plan = still_plan(self.scene, at=0.95)
        self.assertEqual((plan.frame_index, plan.time), (9, 0.9))
        # An instant exactly on a boundary belongs to that frame.
        self.assertEqual(still_plan(self.scene, at=1.0).frame_index, 10)
        self.assertEqual(still_plan(self.scene, at=0).frame_index, 0)

    def test_fraction_selector(self):
        self.assertEqual(still_plan(self.scene, fraction=0).frame_index, 0)
        self.assertEqual(still_plan(self.scene, fraction=0.5).frame_index, 10)
        self.assertEqual(still_plan(self.scene, fraction=0.99).frame_index, 19)

    def test_width_keeps_aspect_ratio_both_ways(self):
        small = still_plan(self.scene, width=32)
        self.assertEqual((small.width, small.height), (32, 18))
        big = still_plan(self.scene, width=128)
        self.assertEqual((big.width, big.height), (128, 72))

    def test_invalid_selectors_raise_plain_errors(self):
        bad = [
            dict(frame=-1), dict(frame=20), dict(frame=1.5),
            dict(frame=True), dict(at=-0.1), dict(at=2.0), dict(at=2.5),
            dict(at=float("nan")), dict(at=float("inf")), dict(at="1"),
            dict(fraction=-0.1), dict(fraction=1.0), dict(fraction=1.5),
            dict(at=1, frame=2), dict(frame=2, fraction=0.5),
            dict(width=15), dict(width=3841), dict(width=32.5),
            dict(width=True),
        ]
        for kwargs in bad:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(StillError):
                    still_plan(self.scene, **kwargs)

    def test_tall_scene_width_is_pixel_guarded(self):
        tall = Scene(width=16, height=2160, fps=10, duration=1.0)
        with self.assertRaises(StillError):
            still_plan(tall, width=3840)


class ScaleTests(unittest.TestCase):
    def test_identity_returns_the_same_pixels(self):
        frame = bytes(range(24))
        self.assertEqual(scale_frame(frame, 4, 2, 4, 2), frame)

    def test_downscale_area_averages(self):
        # 2x2 -> 1x1 is the mean of all four pixels, per channel.
        frame = bytes([255, 0, 0, 0, 255, 0,
                       0, 0, 255, 255, 255, 255])
        self.assertEqual(scale_frame(frame, 2, 2, 1, 1),
                         bytes([128, 128, 128]))

    def test_downscale_keeps_a_thin_line_as_a_faint_line(self):
        # One white column in four: nearest-neighbour could drop it
        # entirely; area averaging keeps it at quarter strength.
        frame = b"".join(bytes([255, 255, 255]) if x == 1
                         else bytes([0, 0, 0]) for x in range(4))
        self.assertEqual(scale_frame(frame, 4, 1, 1, 1),
                         bytes([64, 64, 64]))

    def test_upscale_is_nearest_neighbour(self):
        frame = bytes([255, 0, 0, 0, 0, 255])  # red, blue
        scaled = scale_frame(frame, 2, 1, 4, 1)
        self.assertEqual(scaled, bytes([255, 0, 0, 255, 0, 0,
                                        0, 0, 255, 0, 0, 255]))

    def test_bad_sizes_and_data_raise(self):
        with self.assertRaises(StillError):
            scale_frame(b"\x00" * 5, 2, 2, 1, 1)
        with self.assertRaises(StillError):
            scale_frame(b"\x00" * 12, 2, 2, 0, 1)


class StillPngTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_pixels_match_the_chosen_frame(self):
        png, plan = still_png(self.scene, at=0.5)
        width, height, pixel = decode_png(png)
        self.assertEqual((width, height), (64, 36))
        self.assertEqual(pixel(32, 18), (255, 0, 0))   # first second
        png, plan = still_png(self.scene)              # middle: 1.0s
        _w, _h, pixel = decode_png(png)
        self.assertEqual(pixel(32, 18), (0, 255, 0))   # second second

    def test_scaled_still_dimensions_and_colour(self):
        png, plan = still_png(self.scene, frame=0, width=32)
        width, height, pixel = decode_png(png)
        self.assertEqual((width, height), (32, 18))
        self.assertEqual(pixel(16, 9), (255, 0, 0))

    def test_captions_burn_in_like_the_film(self):
        with tempfile.TemporaryDirectory() as tmp:
            srt = Path(tmp) / "subs.srt"
            srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nHELLO\n",
                           encoding="utf-8")
            track = load_captions(srt)
            plain, _ = still_png(self.scene, frame=0)
            captioned, _ = still_png(self.scene, frame=0, captions=track)
            self.assertNotEqual(plain, captioned)
            _w, _h, pixel = decode_png(captioned)
            _w, _h, plain_pixel = decode_png(plain)
            # The plain frame is solid red; the captioned one has the
            # dark bar and white text over it in the lower half.
            changed = sum(1 for y in range(18, 36) for x in range(64)
                          if pixel(x, y) != plain_pixel(x, y))
            self.assertGreater(changed, 50)

    def test_caption_past_the_end_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            srt = Path(tmp) / "subs.srt"
            srt.write_text("1\n00:00:00,000 --> 00:00:09,000\nLATE\n",
                           encoding="utf-8")
            with self.assertRaises(CaptionError):
                still_png(self.scene, captions=load_captions(srt))


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(SCENE)

    def test_export_writes_png_and_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "poster.png"
            result = export_still(self.scene, out, fraction=0.25,
                                  width=32)
            self.assertTrue(out.is_file())
            self.assertEqual((result.width, result.height), (32, 18))
            self.assertEqual((result.frame_index, result.time), (5, 0.5))
            self.assertEqual(result.size_bytes, out.stat().st_size)
            width, height, _pixel = decode_png(out.read_bytes())
            self.assertEqual((width, height), (32, 18))

    def test_invalid_export_writes_nothing_and_preserves_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "poster.png"
            out.write_bytes(b"previous still")
            with self.assertRaises(StillError):
                export_still(self.scene, out, at=99)
            self.assertEqual(out.read_bytes(), b"previous still")
            self.assertEqual([p.name for p in Path(tmp).iterdir()],
                             ["poster.png"])  # no temp left behind

    def test_output_directory_is_a_plain_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(StillError):
                export_still(self.scene, tmp)


class CliTests(unittest.TestCase):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_cli_frame_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "poster.png")
            code, stdout, _err = self.run_cli(
                ["frame", str(HELLO), "-o", out,
                 "--fraction", "0.5", "--width", "320"])
            self.assertEqual(code, 0)
            self.assertIn("320x180 PNG, frame 36 at 1.5s", stdout)
            width, height, _pixel = decode_png(Path(out).read_bytes())
            self.assertEqual((width, height), (320, 180))

    def test_cli_invalid_writes_no_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "poster.png"
            code, _stdout, stderr = self.run_cli(
                ["frame", str(HELLO), "-o", str(out), "--at", "99"])
            self.assertEqual(code, 1)
            self.assertIn("reelcrew: error:", stderr)
            self.assertFalse(out.exists())

    def test_cli_selectors_are_mutually_exclusive(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "poster.png")
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    main(["frame", str(HELLO), "-o", out,
                          "--at", "1", "--frame", "2"])
            self.assertEqual(caught.exception.code, 2)

    def test_cli_caption_modifier_without_captions_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "poster.png"
            code, _stdout, stderr = self.run_cli(
                ["frame", str(HELLO), "-o", str(out),
                 "--caption-size", "28"])
            self.assertEqual(code, 1)
            self.assertIn("--captions", stderr)
            self.assertFalse(out.exists())

    def test_version_unchanged_in_this_batch(self):
        self.assertEqual(__version__, "0.14.0")


if __name__ == "__main__":
    unittest.main()
