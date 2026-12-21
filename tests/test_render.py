import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from reelcrew.render import render, render_frame
from reelcrew.scene import parse_scene

TINY = ('<section class="scene" data-width="160" data-height="90" '
        'data-fps="10" data-duration="1" data-background="#000000">'
        '<div data-kind="rect" data-start="0" data-end="1" data-x="10" '
        'data-y="10" data-w="40" data-h="20" data-color="#ff0000"></div>'
        '<div data-kind="text" data-start="0.5" data-end="1" data-x="80" '
        'data-y="50" data-size="14" data-align="center" '
        'data-color="#ffffff">HI</div></section>')


def pixel(frame, width, x, y):
    i = (y * width + x) * 3
    return tuple(frame[i:i + 3])


class FrameTests(unittest.TestCase):
    def setUp(self):
        self.scene = parse_scene(TINY)

    def test_frame_size_and_shapes(self):
        frame = render_frame(self.scene, 0.0)
        self.assertEqual(len(frame), 160 * 90 * 3)
        self.assertEqual(pixel(frame, 160, 20, 15), (255, 0, 0))   # rect
        self.assertEqual(pixel(frame, 160, 0, 0), (0, 0, 0))       # bg

    def test_text_appears_on_schedule(self):
        before = render_frame(self.scene, 0.2)
        after = render_frame(self.scene, 0.8)
        white = lambda f: sum(1 for i in range(0, len(f), 3)
                              if f[i:i + 3] == b"\xff\xff\xff")
        self.assertEqual(white(before), 0)
        self.assertGreater(white(after), 0)


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class Mp4Tests(unittest.TestCase):
    def test_tiny_scene_renders_valid_mp4(self):
        scene = parse_scene(TINY)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "tiny.mp4"
            result = render(scene, out)
            self.assertEqual(result.frames, 10)
            self.assertGreater(out.stat().st_size, 0)
            if shutil.which("ffprobe"):
                probe = subprocess.run(
                    ["ffprobe", "-v", "error", "-select_streams", "v:0",
                     "-show_entries", "stream=codec_name,width,height",
                     "-show_entries", "format=duration",
                     "-of", "csv=p=0", str(out)],
                    capture_output=True, text=True, check=True).stdout
                self.assertIn("h264,160,90", probe)
                duration = float(probe.strip().splitlines()[-1])
                self.assertAlmostEqual(duration, 1.0, delta=0.15)


if __name__ == "__main__":
    unittest.main()
