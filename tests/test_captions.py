import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from reelcrew.captions import (CaptionError, CaptionTrack, draw_captions,
                               load_captions, make_caption_track,
                               parse_captions, parse_srt,
                               validate_captions, wrap_caption_lines)
from reelcrew.cli import main
from reelcrew.render import render
from reelcrew.scene import parse_scene
from reelcrew.timeline import TimelineError, parse_timeline, render_timeline

SRT = ("1\n00:00:00,000 --> 00:00:00,500\nFIRST LINE\n\n"
       "2\n00:00:00,500 --> 00:00:01,000\nSECOND\ntwo rows\n")

TINY = ('<section class="scene" data-width="160" data-height="90" '
        'data-fps="10" data-duration="1" data-background="#202020">'
        '<div data-kind="rect" data-start="0" data-end="1" data-x="10" '
        'data-y="10" data-w="40" data-h="20" data-color="#ff0000"></div>'
        '</section>')


def pixel(frame, width, x, y):
    idx = (y * width + x) * 3
    return tuple(frame[idx:idx + 3])


class ParseTests(unittest.TestCase):
    def test_basic_cues(self):
        cues = parse_srt(SRT)
        self.assertEqual(len(cues), 2)
        self.assertEqual((cues[0].start, cues[0].end), (0.0, 0.5))
        self.assertEqual(cues[1].lines, ("SECOND", "two rows"))
        self.assertEqual(cues[1].text, "SECOND\ntwo rows")
        self.assertEqual(cues[1].index, 2)

    def test_bom_crlf_no_numbers_tags_and_dot_millis(self):
        text = ("\ufeff00:00:01.250 --> 00:00:02.000 X1:10 X2:600\r\n"
                "<i>Hello</i> {\\an8}world\r\n")
        (cue,) = parse_srt(text)
        self.assertEqual((cue.start_ms, cue.end_ms), (1250, 2000))
        self.assertEqual(cue.lines, ("Hello world",))

    def test_hours_and_whitespace_collapsed(self):
        (cue,) = parse_srt("1\n01:02:03,004 --> 01:02:04,000\n"
                           "  spaced   out  \n")
        self.assertEqual(cue.start_ms, 3723004)
        self.assertEqual(cue.lines, ("spaced out",))

    def test_bad_timing_line(self):
        with self.assertRaisesRegex(CaptionError, "timing line"):
            parse_srt("1\nnot a timing\nHELLO\n")

    def test_end_not_after_start(self):
        with self.assertRaisesRegex(CaptionError, "must be after"):
            parse_srt("1\n00:00:01,000 --> 00:00:01,000\nHELLO\n")

    def test_empty_text_and_no_cues(self):
        with self.assertRaisesRegex(CaptionError, "no caption text"):
            parse_srt("1\n00:00:00,000 --> 00:00:01,000\n<i></i>\n")
        with self.assertRaisesRegex(CaptionError, "no caption cues"):
            parse_srt("  \n\n")

    def test_overlap_and_out_of_order(self):
        with self.assertRaisesRegex(CaptionError, "not overlap"):
            parse_srt("1\n00:00:00,000 --> 00:00:01,000\nA\n\n"
                      "2\n00:00:00,500 --> 00:00:01,500\nB\n")
        with self.assertRaisesRegex(CaptionError, "cue 2"):
            parse_srt("1\n00:00:02,000 --> 00:00:03,000\nA\n\n"
                      "2\n00:00:01,000 --> 00:00:01,500\nB\n")

    def test_touching_cues_are_fine(self):
        self.assertEqual(len(parse_srt(SRT)), 2)  # end == next start


class FrameTimingTests(unittest.TestCase):
    def test_exact_frame_boundaries(self):
        cues = parse_srt(SRT)
        # 10 fps: cue 1 = frames 0-4, cue 2 = frames 5-9, no gap/overlap.
        self.assertEqual(cues[0].frame_range(10), (0, 5))
        self.assertEqual(cues[1].frame_range(10), (5, 10))
        track = CaptionTrack(cues)
        self.assertIs(track.cue_at_frame(4, 10), cues[0])
        self.assertIs(track.cue_at_frame(5, 10), cues[1])
        self.assertIsNone(track.cue_at_frame(10, 10))

    def test_mid_frame_start_waits_for_next_frame(self):
        (cue,) = parse_srt("1\n00:00:00,501 --> 00:00:01,000\nA\n")
        # Frame 5 shows at 0.500s (before start); frame 6 at 0.600s.
        self.assertEqual(cue.frame_range(10), (6, 10))
        self.assertFalse(cue.visible_on_frame(5, 10))
        self.assertTrue(cue.visible_on_frame(6, 10))

    def test_cue_at_time_uses_frame_grid(self):
        track = CaptionTrack(parse_srt(SRT))
        self.assertEqual(track.cue_at_time(0.49, 10).index, 1)
        self.assertEqual(track.cue_at_time(0.5, 10).index, 2)


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.srt = Path(self.tmp.name) / "subs.srt"
        self.srt.write_text(SRT, encoding="utf-8")

    def test_valid_track_passes_unchanged(self):
        track = load_captions(self.srt)
        self.assertIs(validate_captions(track, 1.0, width=160,
                                        height=90, fps=10), track)

    def test_missing_and_empty_files(self):
        with self.assertRaisesRegex(CaptionError, "not found"):
            load_captions(Path(self.tmp.name) / "nope.srt")
        empty = Path(self.tmp.name) / "empty.srt"
        empty.touch()
        with self.assertRaisesRegex(CaptionError, "empty"):
            load_captions(empty)

    def test_cue_past_film_end(self):
        track = load_captions(self.srt)
        with self.assertRaisesRegex(CaptionError, "past the end"):
            validate_captions(track, 0.75)

    def test_cue_between_frames(self):
        track = CaptionTrack(parse_srt(
            "1\n00:00:00,510 --> 00:00:00,590\nBLINK\n"))
        with self.assertRaisesRegex(CaptionError, "between frames"):
            validate_captions(track, 1.0, fps=10)

    def test_bad_size_position_margin(self):
        cues = parse_srt(SRT)
        for kwargs, pattern in (({"size": 3}, "caption size"),
                                ({"size": 500}, "caption size"),
                                ({"position": "left"}, "position"),
                                ({"margin": -1}, "margin")):
            with self.assertRaisesRegex(CaptionError, pattern):
                validate_captions(CaptionTrack(cues, **kwargs), 1.0)
        with self.assertRaisesRegex(CaptionError, "half the frame"):
            validate_captions(CaptionTrack(cues, margin=45), 1.0,
                              width=160, height=90)

    def test_word_wider_than_frame(self):
        track = CaptionTrack(parse_srt(
            "1\n00:00:00,000 --> 00:00:01,000\n"
            "SUPERCALIFRAGILISTICEXPIALIDOCIOUS\n"), size=28)
        with self.assertRaisesRegex(CaptionError, "wider than the frame"):
            validate_captions(track, 1.0, width=160, height=90, fps=10)

    def test_modifiers_without_file(self):
        self.assertIsNone(make_caption_track())
        for kwargs in ({"size": 28}, {"position": "top"},
                       {"margin": 10}):
            with self.assertRaisesRegex(CaptionError, "without --captions"):
                make_caption_track(**kwargs)

    def test_make_track_reads_file(self):
        track = make_caption_track(self.srt, size=21, position="top")
        self.assertEqual((track.size, track.position), (21, "top"))
        self.assertEqual(len(track.cues), 2)


class WrapAndDrawTests(unittest.TestCase):
    def test_wrap_keeps_breaks_and_wraps_long_lines(self):
        lines = wrap_caption_lines(
            ("ONE TWO THREE FOUR", "SHORT"), max_width=60, scale=1)
        self.assertEqual(lines[-1], "SHORT")
        self.assertEqual(" ".join(lines[:-1]), "ONE TWO THREE FOUR")
        for line in lines:
            self.assertLessEqual(len(line) * 6 - 1, 60)

    def test_draw_bottom_bar_and_text(self):
        width, height = 160, 90
        frame = bytes((32, 32, 32)) * (width * height)
        track = CaptionTrack(parse_srt(SRT), size=14)
        drawn = draw_captions(frame, width, height, track, 0, 10)
        self.assertNotEqual(drawn, frame)
        # Dark translucent bar near the bottom, white ink inside it.
        bottom = [pixel(drawn, width, x, height - 8)
                  for x in range(width)]
        self.assertTrue(any(p == (255, 255, 255) for p in bottom)
                        or any(p[0] < 32 for p in bottom))
        whites = sum(1 for y in range(height) for x in range(width)
                     if pixel(drawn, width, x, y) == (255, 255, 255))
        self.assertGreater(whites, 20)
        # Top of the frame untouched for bottom captions.
        self.assertEqual(pixel(drawn, width, 80, 2), (32, 32, 32))
        # Input frame not mutated; frame past the cues unchanged.
        self.assertEqual(frame, bytes((32, 32, 32)) * (width * height))
        self.assertEqual(draw_captions(frame, width, height, track,
                                       10, 10), frame)

    def test_draw_top_and_center_positions(self):
        width, height = 160, 90
        frame = bytes((32, 32, 32)) * (width * height)
        for position, probe_y in (("top", 8), ("center", 45)):
            track = CaptionTrack(parse_srt(SRT), size=14,
                                 position=position)
            drawn = draw_captions(frame, width, height, track, 0, 10)
            row = [pixel(drawn, width, x, probe_y) for x in range(width)]
            self.assertTrue(any(p != (32, 32, 32) for p in row),
                            position)


class TimelineJsonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        (self.dir / "a.html").write_text(TINY, encoding="utf-8")
        (self.dir / "subs.srt").write_text(SRT, encoding="utf-8")

    def test_parse_captions_object(self):
        track = parse_captions({"file": "subs.srt", "size": 21,
                                "position": "top"}, base_dir=self.dir)
        self.assertEqual(track.path, self.dir / "subs.srt")
        self.assertEqual((track.size, track.position), (21, "top"))

    def test_parse_captions_errors(self):
        for data, pattern in (
                ("subs.srt", "must be an object"),
                ({"size": 21}, "missing required"),
                ({"file": "subs.srt", "colour": "red"}, "unknown key"),
                ({"file": "subs.srt", "position": "left"}, "position"),
                ({"file": "nope.srt"}, "not found")):
            with self.assertRaisesRegex(CaptionError, pattern):
                parse_captions(data, base_dir=self.dir)

    def test_timeline_declares_captions(self):
        timeline = parse_timeline(
            {"scenes": ["a.html"],
             "captions": {"file": "subs.srt", "size": 14}},
            base_dir=self.dir)
        self.assertEqual(len(timeline.captions.cues), 2)
        summary = timeline.summary()
        self.assertEqual(summary["captions"]["cues"], 2)
        self.assertTrue(summary["captions"]["file"].endswith("subs.srt"))

    def test_timeline_captions_past_total_duration(self):
        with self.assertRaisesRegex(TimelineError, "past the end"):
            parse_timeline(
                {"scenes": [{"file": "a.html", "duration": 0.5}],
                 "captions": {"file": "subs.srt"}},
                base_dir=self.dir)


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required")
class RenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.srt = self.dir / "subs.srt"
        self.srt.write_text(SRT, encoding="utf-8")

    def probe(self, path):
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "stream=codec_type,codec_name,width,height",
             "-show_entries", "format=duration", "-of", "json",
             str(path)], capture_output=True, text=True,
            check=True).stdout
        return json.loads(out)

    def test_render_with_captions(self):
        out = self.dir / "film.mp4"
        result = render(parse_scene(TINY), out,
                        captions=load_captions(self.srt, size=14))
        self.assertEqual(len(result.captions.cues), 2)
        info = self.probe(out)
        self.assertEqual(info["streams"][0]["codec_name"], "h264")
        self.assertAlmostEqual(float(info["format"]["duration"]), 1.0,
                               delta=0.15)

    def test_render_bad_captions_writes_nothing(self):
        out = self.dir / "film.mp4"
        track = CaptionTrack(parse_srt(
            "1\n00:00:00,000 --> 00:00:05,000\nTOO LONG\n"))
        with self.assertRaisesRegex(CaptionError, "past the end"):
            render(parse_scene(TINY), out, captions=track)
        self.assertFalse(out.exists())

    def test_timeline_json_captions_and_cli_override(self):
        (self.dir / "a.html").write_text(TINY, encoding="utf-8")
        timeline_file = self.dir / "timeline.json"
        timeline_file.write_text(json.dumps(
            {"scenes": ["a.html"],
             "captions": {"file": "subs.srt", "size": 14}}),
            encoding="utf-8")
        out = self.dir / "film.mp4"
        result = render_timeline(timeline_file, out)
        self.assertEqual(len(result.captions.cues), 2)
        self.assertEqual(self.probe(out)["streams"][0]["width"], 160)
        override = load_captions(self.srt, size=7, position="top")
        result = render_timeline(timeline_file, out, captions=override)
        self.assertEqual(result.captions.position, "top")

    def test_cli_render_and_timeline_captions(self):
        scene = self.dir / "a.html"
        scene.write_text(TINY, encoding="utf-8")
        out = self.dir / "film.mp4"
        code = main(["render", str(scene), "-o", str(out),
                     "--captions", str(self.srt),
                     "--caption-size", "14",
                     "--caption-position", "bottom"])
        self.assertEqual(code, 0)
        self.assertTrue(out.is_file())
        timeline_file = self.dir / "timeline.json"
        timeline_file.write_text(json.dumps({"scenes": ["a.html"]}),
                                 encoding="utf-8")
        code = main(["timeline", str(timeline_file), "-o", str(out),
                     "--captions", str(self.srt)])
        self.assertEqual(code, 0)

    def test_cli_modifier_without_captions_writes_nothing(self):
        scene = self.dir / "a.html"
        scene.write_text(TINY, encoding="utf-8")
        out = self.dir / "film.mp4"
        code = main(["render", str(scene), "-o", str(out),
                     "--caption-size", "14"])
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())

    def test_cli_bad_srt_writes_nothing(self):
        scene = self.dir / "a.html"
        scene.write_text(TINY, encoding="utf-8")
        bad = self.dir / "bad.srt"
        bad.write_text("hello\n", encoding="utf-8")
        out = self.dir / "film.mp4"
        code = main(["render", str(scene), "-o", str(out),
                     "--captions", str(bad)])
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
