import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from reelcrew import __version__
from reelcrew.cli import main
from reelcrew.timeline import (TimelineError, blend_frames, load_timeline,
                               parse_timeline, render_timeline)


def scene_html(color="#ff0000", width=160, height=90, fps=10, duration=1):
    return (f'<section class="scene" data-width="{width}" '
            f'data-height="{height}" data-fps="{fps}" '
            f'data-duration="{duration}" data-background="#000000">'
            f'<div data-kind="rect" data-start="0" data-end="{duration}" '
            f'data-x="0" data-y="0" data-w="{width}" data-h="{height}" '
            f'data-color="{color}"></div></section>')


def pixel(frame, width=160, x=0, y=0):
    i = (y * width + x) * 3
    return tuple(frame[i:i + 3])


class TimelineTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "red.html").write_text(scene_html("#ff0000"))
        (self.dir / "blue.html").write_text(scene_html("#0000ff"))
        (self.dir / "green.html").write_text(scene_html("#00ff00"))

    def tearDown(self):
        self.tmp.cleanup()

    def parse(self, data):
        return parse_timeline(data, base_dir=self.dir)


class BlendTests(unittest.TestCase):
    def test_alpha_endpoints_and_midpoint(self):
        red, blue = bytes([255, 0, 0]), bytes([0, 0, 255])
        self.assertEqual(blend_frames(red, blue, 0.0), red)
        self.assertEqual(blend_frames(red, blue, 1.0), blue)
        self.assertEqual(blend_frames(red, blue, 0.5), bytes([128, 0, 128]))
        self.assertEqual(blend_frames(red, blue, 0.25), bytes([191, 0, 64]))

    def test_alpha_is_clamped(self):
        red, blue = bytes([255, 0, 0]), bytes([0, 0, 255])
        self.assertEqual(blend_frames(red, blue, -1), red)
        self.assertEqual(blend_frames(red, blue, 2), blue)

    def test_size_mismatch_is_a_plain_error(self):
        with self.assertRaisesRegex(TimelineError, "different sizes"):
            blend_frames(b"\x00\x00\x00", b"\x00", 0.5)


class ParseAndMathTests(TimelineTestCase):
    def test_total_duration_starts_and_frame_count(self):
        timeline = self.parse({"scenes": [
            {"file": "red.html", "duration": 2, "crossfade": 0.5},
            {"file": "blue.html", "duration": 3, "crossfade": 0.3},
            {"file": "green.html", "duration": 1},
        ]})
        self.assertAlmostEqual(timeline.total_duration, 5.2)
        self.assertEqual(timeline.starts(), [0.0, 1.5, 4.2])
        self.assertEqual(timeline.fps, 10)
        self.assertEqual(timeline.frame_count, 52)
        self.assertEqual((timeline.width, timeline.height), (160, 90))

    def test_hard_cuts_by_default_and_string_shorthand(self):
        timeline = self.parse(["red.html", "blue.html"])
        self.assertEqual(timeline.total_duration, 2.0)
        self.assertEqual([e.crossfade for e in timeline.entries], [0.0, 0.0])
        self.assertEqual(pixel(timeline.frame_at(0.9)), (255, 0, 0))
        self.assertEqual(pixel(timeline.frame_at(1.0)), (0, 0, 255))

    def test_top_level_crossfade_and_per_scene_override(self):
        timeline = self.parse({"crossfade": 0.4, "scenes": [
            {"file": "red.html"},
            {"file": "blue.html", "crossfade": 0.2},
            {"file": "green.html"},
        ]})
        self.assertEqual([e.crossfade for e in timeline.entries],
                         [0.4, 0.2, 0.0])
        self.assertAlmostEqual(timeline.total_duration, 2.4)

    def test_crossfade_frame_blends_tail_into_head(self):
        timeline = self.parse({"crossfade": 0.4, "scenes": [
            {"file": "red.html"}, {"file": "blue.html"}]})
        self.assertEqual(pixel(timeline.frame_at(0.5)), (255, 0, 0))
        self.assertEqual(pixel(timeline.frame_at(0.6)), (255, 0, 0))
        mid = pixel(timeline.frame_at(0.8))  # halfway: half red, half blue
        self.assertTrue(all(abs(got - want) <= 1
                            for got, want in zip(mid, (128, 0, 128))))
        self.assertEqual(pixel(timeline.frame_at(1.0)), (0, 0, 255))
        # Exact end clamps to the last visible instant, not a blank.
        self.assertEqual(pixel(timeline.frame_at(1.6)), (0, 0, 255))

    def test_duration_override_time_scales_the_scene(self):
        (self.dir / "late.html").write_text(
            '<section class="scene" data-width="160" data-height="90" '
            'data-fps="10" data-duration="1" data-background="#000000">'
            '<div data-kind="rect" data-start="0.5" data-end="1" '
            'data-x="0" data-y="0" data-w="160" data-h="90" '
            'data-color="#ff0000"></div></section>')
        timeline = self.parse({"scenes": [
            {"file": "late.html", "duration": 2}]})
        self.assertEqual(pixel(timeline.frame_at(0.75)), (0, 0, 0))
        self.assertEqual(pixel(timeline.frame_at(1.25)), (255, 0, 0))

    def test_paths_resolve_relative_to_the_timeline_file(self):
        sub = self.dir / "project"
        sub.mkdir()
        (sub / "red.html").write_text(scene_html())
        (sub / "timeline.json").write_text(
            json.dumps({"scenes": [{"file": "red.html"}]}))
        timeline = load_timeline(sub / "timeline.json")
        self.assertEqual(timeline.entries[0].path, sub / "red.html")

    def test_fps_override_and_mixed_scene_fps(self):
        (self.dir / "fast.html").write_text(scene_html("#0000ff", fps=24))
        timeline = self.parse({"fps": 30, "scenes": [
            {"file": "red.html"}, {"file": "fast.html"}]})
        self.assertEqual(timeline.fps, 30)
        self.assertEqual(timeline.frame_count, 60)

    def test_path_alias_and_summary(self):
        timeline = self.parse({"scenes": [{"path": "red.html"}]})
        summary = timeline.summary()
        self.assertEqual(summary["duration"], 1.0)
        self.assertEqual(summary["frames"], 10)
        self.assertTrue(summary["scenes"][0]["file"].endswith("red.html"))


class ValidationTests(TimelineTestCase):
    def assert_bad(self, data, pattern):
        with self.assertRaisesRegex(TimelineError, pattern):
            self.parse(data)

    def test_missing_and_invalid_timeline_file(self):
        with self.assertRaisesRegex(TimelineError, "not found"):
            load_timeline(self.dir / "nope.json")
        bad = self.dir / "bad.json"
        bad.write_text("{not json")
        with self.assertRaisesRegex(TimelineError, "not valid JSON"):
            load_timeline(bad)

    def test_shape_errors(self):
        self.assert_bad(42, "must be a JSON object")
        self.assert_bad({}, 'missing required "scenes"')
        self.assert_bad({"scenes": "red.html"}, '"scenes" must be a list')
        self.assert_bad({"scenes": []}, '"scenes" is empty')
        self.assert_bad({"scenes": [42]}, "entry must be")
        self.assert_bad({"scenes": [{"duration": 1}]},
                        'missing required "file"')
        self.assert_bad({"scenes": [{"file": "  "}]},
                        'missing required "file"')
        self.assert_bad({"scenes": ["red.html"], "bogus": 1},
                        "unknown key")
        self.assert_bad({"scenes": [{"file": "red.html", "bogus": 1}]},
                        "unknown key")

    def test_missing_scene_file_names_the_scene(self):
        self.assert_bad({"scenes": ["red.html", "ghost.html"]},
                        "scene 2: scene file not found")

    def test_unparseable_scene_is_wrapped(self):
        (self.dir / "broken.html").write_text("<p>no scene here</p>")
        self.assert_bad({"scenes": ["broken.html"]}, r"scene 1 \(broken\.html\)")

    def test_bad_durations(self):
        for value in (0, -1, "2", True, 601, float("nan")):
            with self.subTest(duration=value):
                self.assert_bad(
                    {"scenes": [{"file": "red.html", "duration": value}]},
                    "duration")

    def test_bad_crossfades(self):
        self.assert_bad({"crossfade": -0.5, "scenes": ["red.html"]},
                        "crossfade must be >= 0")
        self.assert_bad({"crossfade": "0.5", "scenes": ["red.html"]},
                        "must be a number")
        self.assert_bad({"scenes": [
            {"file": "red.html", "crossfade": -1}, "blue.html"]},
            "crossfade must be >= 0")
        # Longer than, or equal to, a neighbouring scene.
        for fade in (1.0, 1.5):
            with self.subTest(crossfade=fade):
                self.assert_bad({"crossfade": fade, "scenes": [
                    "red.html", "blue.html"]},
                    "must be shorter than both neighbouring scenes")
        # Shorter than the first scene but not the (overridden) second.
        self.assert_bad({"scenes": [
            {"file": "red.html", "duration": 2, "crossfade": 0.8},
            {"file": "blue.html", "duration": 0.5}]},
            "must be shorter than both neighbouring scenes")
        self.assert_bad({"scenes": [
            "red.html", {"file": "blue.html", "crossfade": 0.5}]},
            "last scene")

    def test_middle_scene_too_short_for_both_fades(self):
        self.assert_bad({"crossfade": 0.6, "scenes": [
            {"file": "red.html", "duration": 2},
            {"file": "blue.html", "duration": 1},
            {"file": "green.html", "duration": 2}]},
            "three scenes would overlap")

    def test_mismatched_scene_sizes(self):
        (self.dir / "big.html").write_text(
            scene_html("#0000ff", width=320, height=180))
        self.assert_bad({"scenes": ["red.html", "big.html"]},
                        "all scenes in a timeline must be the same size")

    def test_bad_fps(self):
        for value in (0, 61, 24.5, "24", True):
            with self.subTest(fps=value):
                self.assert_bad({"fps": value, "scenes": ["red.html"]},
                                "fps must be")


class CliTests(TimelineTestCase):
    def test_invalid_timeline_writes_no_output(self):
        timeline = self.dir / "timeline.json"
        timeline.write_text(json.dumps({"scenes": ["ghost.html"]}))
        out = self.dir / "out.mp4"
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = main(["timeline", str(timeline), "-o", str(out)])
        self.assertEqual(code, 1)
        self.assertIn("scene file not found", stderr.getvalue())
        self.assertFalse(out.exists())

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_cli_renders_two_scenes_with_crossfade(self):
        timeline = self.dir / "timeline.json"
        timeline.write_text(json.dumps({"crossfade": 0.4, "scenes": [
            {"file": "red.html"},
            {"file": "blue.html", "duration": 1},
        ]}))
        out = self.dir / "joined.mp4"
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = main(["timeline", str(timeline), "-o", str(out)])
        self.assertEqual(code, 0)
        self.assertIn("2 scenes", stdout.getvalue())
        self.assertIn("16 frames", stdout.getvalue())  # 1.6s at 10 fps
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
            self.assertAlmostEqual(duration, 1.6, delta=0.15)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_render_timeline_api_accepts_a_path(self):
        timeline = self.dir / "timeline.json"
        timeline.write_text(json.dumps({"scenes": ["red.html", "blue.html"]}))
        result = render_timeline(timeline, self.dir / "api.mp4")
        self.assertEqual((result.scenes, result.frames), (2, 20))
        self.assertEqual(result.duration, 2.0)
        self.assertTrue(result.output.is_file())

    def test_version_bumped(self):
        self.assertEqual(__version__, "0.16.0")


if __name__ == "__main__":
    unittest.main()
