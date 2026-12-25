import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from reelcrew import __version__
from reelcrew.chapters import (ChapterError, build_chapters,
                               export_chapters, format_chapters,
                               format_timestamp, infer_chapter_format)
from reelcrew.cli import main
from reelcrew.scene import parse_scene

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"


def scene(body, duration=60):
    return parse_scene(
        f'<section class="scene" data-width="640" data-height="360" '
        f'data-fps="24" data-duration="{duration}" '
        f'data-background="#10131a">{body}</section>')


def text(content, start, end, size=32, extra=""):
    return (f'<p data-kind="text" data-start="{start}" data-end="{end}" '
            f'data-x="320" data-y="100" data-size="{size}" '
            f'data-align="center" {extra}>{content}</p>')


# Three title cards, the examples/hello.html shape stretched out.
CARDS = (text("INTRO", 0.3, 20, size=56)
         + text("THE BUILD", 20, 45, size=56)
         + text("OUTRO", 45, 60, size=56))


class BuildingTests(unittest.TestCase):
    def test_chapters_from_title_cards_first_pinned_to_zero(self):
        chapters = build_chapters(scene(CARDS))
        self.assertEqual(
            [(c.start_ms, c.end_ms, c.title) for c in chapters],
            [(0, 20000, "INTRO"), (20000, 45000, "THE BUILD"),
             (45000, 60000, "OUTRO")])
        self.assertEqual([c.index for c in chapters], [1, 2, 3])

    def test_ordered_by_start_not_document_order(self):
        body = text("LATE", 30, 60) + text("EARLY", 0, 30)
        chapters = build_chapters(scene(body))
        self.assertEqual([c.title for c in chapters],
                         ["EARLY", "LATE"])

    def test_same_instant_largest_heading_wins(self):
        body = (text("small caption", 10, 60, size=18)
                + text("BIG HEADING", 10, 60, size=56)
                + text("INTRO", 0, 10, size=56))
        result = export_chapters(scene(body))
        self.assertEqual([c.title for c in result.chapters],
                         ["INTRO", "BIG HEADING"])
        self.assertEqual(result.skipped_duplicate, 1)
        self.assertEqual(result.text_elements, 3)

    def test_repeated_title_collapses(self):
        body = (text("INTRO", 0, 20) + text("INTRO", 20, 40)
                + text("OUTRO", 40, 60))
        result = export_chapters(scene(body))
        self.assertEqual([c.title for c in result.chapters],
                         ["INTRO", "OUTRO"])
        self.assertEqual(result.chapters[0].end_ms, 40000)
        self.assertEqual(result.skipped_duplicate, 1)

    def test_min_gap_drops_too_close_chapters(self):
        body = (text("INTRO", 0, 60) + text("QUICK", 4, 60)
                + text("LATER", 25, 60))
        result = export_chapters(scene(body), min_gap=10)
        self.assertEqual([c.title for c in result.chapters],
                         ["INTRO", "LATER"])
        self.assertEqual(result.skipped_too_close, 1)
        # Without the gap every card is a chapter.
        self.assertEqual(len(build_chapters(scene(body))), 3)

    def test_min_gap_boundary_is_kept(self):
        body = text("INTRO", 0, 60) + text("TEN IN", 10, 60)
        chapters = build_chapters(scene(body), min_gap=10)
        self.assertEqual([c.title for c in chapters],
                         ["INTRO", "TEN IN"])

    def test_start_offset_shifts_every_marker(self):
        chapters = build_chapters(scene(CARDS), start_offset=90)
        self.assertEqual(
            [(c.start_ms, c.end_ms) for c in chapters],
            [(90000, 110000), (110000, 135000), (135000, 150000)])
        self.assertEqual(chapters[0].timestamp, "01:30")

    def test_title_is_first_line_whitespace_normalised(self):
        body = text("  HELLO\n   WIDE   WORLD  ", 0, 60)
        chapters = build_chapters(scene(body))
        self.assertEqual(chapters[0].title, "HELLO")

    def test_invisible_text_skipped_and_counted_shapes_ignored(self):
        body = ('<div data-kind="rect" data-start="0" data-end="60" '
                'data-x="0" data-y="0" data-w="10" data-h="10"></div>'
                + text("GHOST", 0, 60, extra='data-opacity="0"')
                + text("SEEN", 5, 60))
        result = export_chapters(scene(body))
        self.assertEqual([c.title for c in result.chapters], ["SEEN"])
        self.assertEqual(result.skipped_invisible, 1)
        self.assertEqual(result.text_elements, 1)

    def test_no_visible_text_is_a_plain_error(self):
        body = ('<div data-kind="circle" data-start="0" data-end="60" '
                'data-x="10" data-y="10" data-r="5"></div>')
        with self.assertRaisesRegex(ChapterError, "no visible text"):
            build_chapters(scene(body))
        with self.assertRaisesRegex(ChapterError, "no visible text"):
            build_chapters(scene(
                text("GHOST", 0, 60, extra='data-opacity="0"')))

    def test_bad_options_are_plain_errors(self):
        good = scene(CARDS)
        for kwargs in ({"min_gap": -1}, {"min_gap": 601},
                       {"min_gap": "10"}, {"min_gap": True},
                       {"start_offset": -5},
                       {"start_offset": 90000},
                       {"start_offset": float("inf")}):
            with self.assertRaises(ChapterError, msg=str(kwargs)):
                build_chapters(good, **kwargs)
        with self.assertRaises(ChapterError):
            build_chapters("not a scene")


class FormatTests(unittest.TestCase):
    def test_text_format_mm_ss_lines(self):
        result = export_chapters(scene(CARDS))
        self.assertEqual(result.format, "text")
        self.assertEqual(result.content,
                         "00:00 INTRO\n00:20 THE BUILD\n00:45 OUTRO\n")
        self.assertIsNone(result.output)
        self.assertIsNone(result.size_bytes)

    def test_timestamp_floors_and_grows_past_an_hour(self):
        self.assertEqual(format_timestamp(0), "00:00")
        self.assertEqual(format_timestamp(1999), "00:01")
        self.assertEqual(format_timestamp(754000), "12:34")
        self.assertEqual(format_timestamp(3723000), "1:02:03")

    def test_json_format_carries_exact_times(self):
        result = export_chapters(scene(CARDS), format="json",
                                 start_offset=5)
        payload = json.loads(result.content)
        self.assertEqual(payload["duration"], 60)
        self.assertEqual(payload["start_offset"], 5.0)
        self.assertEqual(payload["chapters"][1], {
            "index": 2, "start": 25.0, "end": 50.0,
            "start_ms": 25000, "end_ms": 50000,
            "timestamp": "00:25", "title": "THE BUILD"})

    def test_ffmetadata_format(self):
        result = export_chapters(scene(CARDS), format="ffmetadata")
        self.assertTrue(result.content.startswith(";FFMETADATA1\n"))
        self.assertIn("[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\n"
                      "END=20000\ntitle=INTRO\n", result.content)
        self.assertIn("START=45000\nEND=60000\ntitle=OUTRO\n",
                      result.content)
        self.assertEqual(result.content.count("[CHAPTER]"), 3)

    def test_ffmetadata_title_escaping(self):
        body = text("A=B; C#D \\ E", 0, 60)
        result = export_chapters(scene(body), format="ffmetadata")
        self.assertIn(r"title=A\=B\; C\#D \\ E", result.content)

    def test_format_inference(self):
        self.assertEqual(infer_chapter_format(None), "text")
        self.assertEqual(infer_chapter_format(None, "json"), "json")
        self.assertEqual(infer_chapter_format("c.txt"), "text")
        self.assertEqual(infer_chapter_format("c.json"), "json")
        self.assertEqual(infer_chapter_format("c.ffmeta"),
                         "ffmetadata")
        self.assertEqual(infer_chapter_format("c.txt", "ffmetadata"),
                         "ffmetadata")
        self.assertEqual(infer_chapter_format("c.dat", "text"), "text")
        with self.assertRaisesRegex(ChapterError, "does not match"):
            infer_chapter_format("c.json", "text")
        with self.assertRaisesRegex(ChapterError, "cannot tell"):
            infer_chapter_format("c.dat")
        with self.assertRaisesRegex(ChapterError, "chapter format"):
            infer_chapter_format(None, "srt")

    def test_format_chapters_rejects_empty_and_unknown(self):
        with self.assertRaises(ChapterError):
            format_chapters([], "text")
        chapters = build_chapters(scene(CARDS))
        with self.assertRaises(ChapterError):
            format_chapters(chapters, "srt")


class ExportTests(unittest.TestCase):
    def test_file_export_is_atomic_and_summarised(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "chapters.txt"
            result = export_chapters(scene(CARDS), out, min_gap=10)
            self.assertEqual(out.read_text(encoding="utf-8"),
                             result.content)
            self.assertEqual(result.size_bytes, out.stat().st_size)
            summary = result.to_dict()
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["chapters"], 3)
            self.assertEqual(summary["chapter_list"][0]["title"],
                             "INTRO")
            self.assertEqual(list(out.parent.glob("*.tmp")), [])

    def test_failed_export_keeps_previous_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "chapters.txt"
            out.write_text("previous\n", encoding="utf-8")
            with self.assertRaises(ChapterError):
                export_chapters(scene(CARDS), out, min_gap=-1)
            self.assertEqual(out.read_text(encoding="utf-8"),
                             "previous\n")

    def test_output_directory_is_a_plain_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ChapterError, "directory"):
                export_chapters(scene(CARDS), tmp, format="text")


class CliTests(unittest.TestCase):
    def run_cli(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cli_stdout_text_from_example(self):
        code, stdout, _ = self.run_cli(["chapters", str(HELLO)])
        self.assertEqual(code, 0)
        self.assertEqual(stdout, "00:00 HELLO REELCREW\n"
                                 "00:01 HTML SCENE TO MP4\n")

    def test_cli_file_and_json_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "chapters.ffmeta"
            code, stdout, _ = self.run_cli(
                ["chapters", str(HELLO), "-o", str(out), "--json",
                 "--start-offset", "30"])
            self.assertEqual(code, 0)
            summary = json.loads(stdout)
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["format"], "ffmetadata")
            self.assertEqual(summary["chapters"], 2)
            self.assertIn("START=30000", out.read_text())

    def test_cli_plain_summary_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "chapters.json"
            code, stdout, _ = self.run_cli(
                ["chapters", str(HELLO), "-o", str(out)])
            self.assertEqual(code, 0)
            self.assertIn("2 chapter(s)", stdout)
            payload = json.loads(out.read_text())
            self.assertEqual(len(payload["chapters"]), 2)

    def test_cli_json_without_output_is_an_error(self):
        code, stdout, _ = self.run_cli(
            ["chapters", str(HELLO), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])

    def test_cli_json_error_shape_for_bad_scene(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "chapters.txt"
            code, stdout, _ = self.run_cli(
                ["chapters", str(Path(tmp) / "missing.html"),
                 "-o", str(out), "--json"])
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(stdout)["ok"])
            self.assertFalse(out.exists())

    def test_cli_refuses_to_overwrite_the_scene(self):
        code, _, stderr = self.run_cli(
            ["chapters", str(HELLO), "-o", str(HELLO),
             "--format", "text"])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)

    def test_cli_bad_option_value_is_plain_error(self):
        code, _, stderr = self.run_cli(
            ["chapters", str(HELLO), "--min-gap", "-1"])
        self.assertEqual(code, 1)
        self.assertIn("min_gap must be 0..600", stderr)


class VersionTests(unittest.TestCase):
    def test_version_bumped(self):
        self.assertEqual(__version__, "0.16.0")


if __name__ == "__main__":
    unittest.main()
