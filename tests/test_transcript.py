import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from reelcrew import __version__
from reelcrew.cli import main
from reelcrew.scene import parse_scene
from reelcrew.transcript import (TranscriptError, build_transcript,
                                 export_transcript, format_transcript,
                                 infer_transcript_format)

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


# Title, overlapping subtitle, then a later card: the
# examples/hello.html shape stretched out.
CARDS = (text("HELLO REELCREW", 0.3, 20, size=56)
         + text("HTML SCENE TO MP4", 1.2, 20, size=21)
         + text("OUTRO", 45, 60, size=56))


class BuildingTests(unittest.TestCase):
    def test_every_element_becomes_an_entry_in_start_order(self):
        entries = build_transcript(scene(CARDS))
        self.assertEqual(
            [(e.start_ms, e.end_ms, e.text) for e in entries],
            [(300, 20000, "HELLO REELCREW"),
             (1200, 20000, "HTML SCENE TO MP4"),
             (45000, 60000, "OUTRO")])
        self.assertEqual([e.index for e in entries], [1, 2, 3])

    def test_ordered_by_start_not_document_order_ties_keep_order(self):
        body = (text("LATE", 30, 60) + text("FIRST AT TEN", 10, 60)
                + text("SECOND AT TEN", 10, 60))
        entries = build_transcript(scene(body))
        self.assertEqual([e.text for e in entries],
                         ["FIRST AT TEN", "SECOND AT TEN", "LATE"])

    def test_overlaps_and_repeats_are_kept(self):
        # Unlike subtitles (stacked cues) and chapters (collapsed
        # titles), a transcript records every showing.
        body = (text("AGAIN", 0, 30) + text("AGAIN", 10, 40)
                + text("AGAIN", 40, 60))
        entries = build_transcript(scene(body))
        self.assertEqual([e.text for e in entries], ["AGAIN"] * 3)

    def test_multiline_text_normalised_breaks_kept(self):
        body = text("  HELLO\n   WIDE   WORLD  \n\n  AGAIN ", 0, 60)
        entries = build_transcript(scene(body))
        self.assertEqual(entries[0].lines,
                         ("HELLO", "WIDE WORLD", "AGAIN"))
        self.assertEqual(entries[0].text, "HELLO\nWIDE WORLD\nAGAIN")

    def test_invisible_text_skipped_and_counted_shapes_ignored(self):
        body = ('<div data-kind="rect" data-start="0" data-end="60" '
                'data-x="0" data-y="0" data-w="10" data-h="10"></div>'
                + text("GHOST", 0, 60, extra='data-opacity="0"')
                + text("SEEN", 5, 60))
        result = export_transcript(scene(body))
        self.assertEqual([e.text for e in result.entries], ["SEEN"])
        self.assertEqual(result.skipped_invisible, 1)
        self.assertEqual(result.text_elements, 1)

    def test_times_clamped_inside_the_scene(self):
        body = text("EDGE", 59.9996, 60)
        entries = build_transcript(scene(body))
        self.assertEqual((entries[0].start_ms, entries[0].end_ms),
                         (59999, 60000))

    def test_no_visible_text_is_a_plain_error(self):
        body = ('<div data-kind="circle" data-start="0" data-end="60" '
                'data-x="10" data-y="10" data-r="5"></div>')
        with self.assertRaisesRegex(TranscriptError, "no visible text"):
            build_transcript(scene(body))
        with self.assertRaisesRegex(TranscriptError, "no visible text"):
            build_transcript(scene(
                text("GHOST", 0, 60, extra='data-opacity="0"')))

    def test_bad_scene_is_a_plain_error(self):
        with self.assertRaises(TranscriptError):
            build_transcript("not a scene")


class FormatTests(unittest.TestCase):
    def test_text_format_timestamped_paragraphs(self):
        result = export_transcript(scene(CARDS))
        self.assertEqual(result.format, "text")
        self.assertEqual(
            result.content,
            "[00:00] HELLO REELCREW\n"
            "\n"
            "[00:01] HTML SCENE TO MP4\n"
            "\n"
            "[00:45] OUTRO\n")
        self.assertIsNone(result.output)
        self.assertIsNone(result.size_bytes)

    def test_text_continuation_lines_indented_under_timestamp(self):
        body = text("FIRST LINE\nSECOND LINE", 65, 120)
        result = export_transcript(scene(body, duration=120))
        self.assertEqual(result.content,
                         "[01:05] FIRST LINE\n"
                         "        SECOND LINE\n")

    def test_text_no_timestamps_is_a_clean_reading_copy(self):
        result = export_transcript(scene(CARDS), timestamps=False)
        self.assertEqual(result.content,
                         "HELLO REELCREW\n\nHTML SCENE TO MP4\n\n"
                         "OUTRO\n")

    def test_text_title_heads_the_document(self):
        result = export_transcript(scene(CARDS), title="  My   Film ")
        self.assertTrue(result.content.startswith(
            "My Film\n\n[00:00] HELLO REELCREW\n"))
        self.assertEqual(result.title, "My Film")

    def test_markdown_format_heading_and_bold_timestamps(self):
        result = export_transcript(scene(CARDS), format="markdown")
        self.assertEqual(
            result.content,
            "# Transcript\n"
            "\n"
            "- **[00:00]** HELLO REELCREW\n"
            "\n"
            "- **[00:01]** HTML SCENE TO MP4\n"
            "\n"
            "- **[00:45]** OUTRO\n")

    def test_markdown_title_no_timestamps_and_continuation(self):
        body = text("FIRST\n# NOT A HEADING", 0, 60)
        result = export_transcript(scene(body), format="markdown",
                                   timestamps=False, title="Notes")
        self.assertEqual(result.content,
                         "# Notes\n\n- FIRST\n  \\# NOT A HEADING\n")

    def test_json_format_carries_exact_times(self):
        result = export_transcript(scene(CARDS), format="json",
                                   title="My Film")
        payload = json.loads(result.content)
        self.assertEqual(payload["title"], "My Film")
        self.assertEqual(payload["duration"], 60)
        self.assertTrue(payload["timestamps"])
        self.assertEqual(payload["entries"][1], {
            "index": 2, "start": 1.2, "end": 20.0,
            "start_ms": 1200, "end_ms": 20000,
            "timestamp": "00:01", "text": "HTML SCENE TO MP4",
            "lines": ["HTML SCENE TO MP4"]})

    def test_json_no_timestamps_keeps_exact_times_only(self):
        result = export_transcript(scene(CARDS), format="json",
                                   timestamps=False)
        payload = json.loads(result.content)
        self.assertFalse(payload["timestamps"])
        self.assertNotIn("timestamp", payload["entries"][0])
        self.assertEqual(payload["entries"][0]["start_ms"], 300)

    def test_timestamp_grows_past_an_hour(self):
        # Scenes cap at 600s, so an hour-plus entry is built
        # directly: the formatter must still grow the timestamp.
        from reelcrew.transcript import TranscriptEntry
        entry = TranscriptEntry(3723000, 3800000, ("LATE",))
        self.assertEqual(format_transcript([entry], "text"),
                         "[1:02:03] LATE\n")
        self.assertEqual(entry.timestamp, "1:02:03")

    def test_word_count(self):
        result = export_transcript(scene(CARDS))
        self.assertEqual(result.words, 2 + 4 + 1)

    def test_format_inference(self):
        self.assertEqual(infer_transcript_format(None), "text")
        self.assertEqual(infer_transcript_format(None, "markdown"),
                         "markdown")
        self.assertEqual(infer_transcript_format("t.txt"), "text")
        self.assertEqual(infer_transcript_format("t.md"), "markdown")
        self.assertEqual(infer_transcript_format("t.markdown"),
                         "markdown")
        self.assertEqual(infer_transcript_format("t.json"), "json")
        self.assertEqual(infer_transcript_format("t.dat", "text"),
                         "text")
        with self.assertRaisesRegex(TranscriptError, "does not match"):
            infer_transcript_format("t.md", "text")
        with self.assertRaisesRegex(TranscriptError, "cannot tell"):
            infer_transcript_format("t.dat")
        with self.assertRaisesRegex(TranscriptError,
                                    "transcript format"):
            infer_transcript_format(None, "srt")

    def test_format_transcript_rejects_empty_and_unknown(self):
        with self.assertRaises(TranscriptError):
            format_transcript([], "text")
        entries = build_transcript(scene(CARDS))
        with self.assertRaises(TranscriptError):
            format_transcript(entries, "srt")

    def test_bad_options_are_plain_errors(self):
        good = scene(CARDS)
        for kwargs in ({"timestamps": "yes"}, {"timestamps": 1},
                       {"title": ""}, {"title": "   "},
                       {"title": 42}, {"title": "x" * 201}):
            with self.assertRaises(TranscriptError, msg=str(kwargs)):
                export_transcript(good, **kwargs)


class ExportTests(unittest.TestCase):
    def test_file_export_is_atomic_and_summarised(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "transcript.md"
            result = export_transcript(scene(CARDS), out,
                                       title="My Film")
            self.assertEqual(out.read_text(encoding="utf-8"),
                             result.content)
            self.assertEqual(result.format, "markdown")
            self.assertEqual(result.size_bytes, out.stat().st_size)
            summary = result.to_dict()
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["entries"], 3)
            self.assertEqual(summary["words"], 7)
            self.assertEqual(summary["entry_list"][0]["text"],
                             "HELLO REELCREW")
            self.assertEqual(list(out.parent.glob("*.tmp")), [])

    def test_failed_export_keeps_previous_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "transcript.txt"
            out.write_text("previous\n", encoding="utf-8")
            with self.assertRaises(TranscriptError):
                export_transcript(scene(CARDS), out, title="")
            self.assertEqual(out.read_text(encoding="utf-8"),
                             "previous\n")

    def test_output_directory_is_a_plain_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(TranscriptError, "directory"):
                export_transcript(scene(CARDS), tmp, format="text")


class CliTests(unittest.TestCase):
    def run_cli(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cli_stdout_text_from_example(self):
        code, stdout, _ = self.run_cli(["transcript", str(HELLO)])
        self.assertEqual(code, 0)
        self.assertEqual(stdout, "[00:00] HELLO REELCREW\n"
                                 "\n"
                                 "[00:01] HTML SCENE TO MP4\n")

    def test_cli_no_timestamps_and_title(self):
        code, stdout, _ = self.run_cli(
            ["transcript", str(HELLO), "--no-timestamps",
             "--title", "Hello"])
        self.assertEqual(code, 0)
        self.assertEqual(stdout, "Hello\n\nHELLO REELCREW\n\n"
                                 "HTML SCENE TO MP4\n")

    def test_cli_file_and_json_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "transcript.md"
            code, stdout, _ = self.run_cli(
                ["transcript", str(HELLO), "-o", str(out), "--json",
                 "--title", "Hello"])
            self.assertEqual(code, 0)
            summary = json.loads(stdout)
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["format"], "markdown")
            self.assertEqual(summary["entries"], 2)
            self.assertIn("# Hello", out.read_text())

    def test_cli_plain_summary_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "transcript.json"
            code, stdout, _ = self.run_cli(
                ["transcript", str(HELLO), "-o", str(out)])
            self.assertEqual(code, 0)
            self.assertIn("2 entry(s)", stdout)
            payload = json.loads(out.read_text())
            self.assertEqual(len(payload["entries"]), 2)

    def test_cli_json_without_output_is_an_error(self):
        code, stdout, _ = self.run_cli(
            ["transcript", str(HELLO), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])

    def test_cli_json_error_shape_for_bad_scene(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "transcript.txt"
            code, stdout, _ = self.run_cli(
                ["transcript", str(Path(tmp) / "missing.html"),
                 "-o", str(out), "--json"])
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(stdout)["ok"])
            self.assertFalse(out.exists())

    def test_cli_refuses_to_overwrite_the_scene(self):
        code, _, stderr = self.run_cli(
            ["transcript", str(HELLO), "-o", str(HELLO),
             "--format", "text"])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)

    def test_cli_format_extension_mismatch_is_plain_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "transcript.md"
            code, _, stderr = self.run_cli(
                ["transcript", str(HELLO), "-o", str(out),
                 "--format", "json"])
            self.assertEqual(code, 1)
            self.assertIn("does not match", stderr)
            self.assertFalse(out.exists())


class VersionTests(unittest.TestCase):
    def test_version_bumped(self):
        self.assertEqual(__version__, "0.18.0")


if __name__ == "__main__":
    unittest.main()
