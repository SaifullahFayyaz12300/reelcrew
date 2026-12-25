import contextlib
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path

from reelcrew import __version__
from reelcrew.cli import main
from reelcrew.scene import parse_scene
from reelcrew.shotlist import (ShotlistError, build_shotlist,
                               export_shotlist, format_shotlist,
                               infer_shotlist_format)

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"


def scene(body, duration=60):
    return parse_scene(
        f'<section class="scene" data-width="640" data-height="360" '
        f'data-fps="24" data-duration="{duration}" '
        f'data-background="#10131a">{body}</section>')


def text(content, start, end, extra=""):
    return (f'<p data-kind="text" data-start="{start}" data-end="{end}" '
            f'data-x="320" data-y="100" data-size="32" '
            f'data-align="center" {extra}>{content}</p>')


def rect(start, end, extra=""):
    return (f'<div data-kind="rect" data-start="{start}" '
            f'data-end="{end}" data-x="40" data-y="292" data-w="560" '
            f'data-h="8" data-color="#2b3245" {extra}></div>')


def circle(start, end, extra=""):
    return (f'<div data-kind="circle" data-start="{start}" '
            f'data-end="{end}" data-x="320" data-y="330" data-r="46" '
            f'data-color="#f2c14e" {extra}></div>')


# The examples/hello.html shape stretched out: shapes first, then
# title cards, then a late outro.
MIXED = (circle(0, 60, extra='data-y2="150"')
         + rect(0, 60)
         + text("HELLO REELCREW", 0.3, 20)
         + text("HTML SCENE TO MP4", 1.2, 20)
         + text("OUTRO", 45, 60))


class BuildingTests(unittest.TestCase):
    def test_every_element_becomes_a_row_in_start_order(self):
        shots = build_shotlist(scene(MIXED))
        self.assertEqual(
            [(s.start_ms, s.end_ms, s.kind) for s in shots],
            [(0, 60000, "circle"), (0, 60000, "rect"),
             (300, 20000, "text"), (1200, 20000, "text"),
             (45000, 60000, "text")])
        self.assertEqual([s.index for s in shots], [1, 2, 3, 4, 5])
        self.assertEqual(shots[2].duration_ms, 19700)
        self.assertEqual(shots[2].duration, 19.7)

    def test_ordered_by_start_not_document_order_ties_keep_order(self):
        body = text("LATE", 30, 60) + rect(10, 60) + circle(10, 60)
        shots = build_shotlist(scene(body))
        self.assertEqual([s.kind for s in shots],
                         ["rect", "circle", "text"])

    def test_labels_text_shapes_and_motion(self):
        shots = build_shotlist(scene(MIXED))
        self.assertEqual(
            shots[0].label,
            "circle r=46 #f2c14e at (320,330) -> (320,150)")
        self.assertEqual(shots[1].label,
                         "rect 560x8 #2b3245 at (40,292)")
        self.assertEqual(shots[2].label, "HELLO REELCREW")

    def test_text_label_normalised_breaks_joined(self):
        body = text("  HELLO\n   WIDE   WORLD  \n\n  AGAIN ", 0, 60)
        shots = build_shotlist(scene(body))
        self.assertEqual(shots[0].label, "HELLO / WIDE WORLD / AGAIN")

    def test_invisible_elements_skipped_and_counted(self):
        body = (rect(0, 60, extra='data-opacity="0"')
                + text("SEEN", 5, 60))
        result = export_shotlist(scene(body))
        self.assertEqual([s.label for s in result.shots], ["SEEN"])
        self.assertEqual(result.skipped_invisible, 1)
        self.assertEqual(result.elements, 2)

    def test_kind_filter_keeps_one_kind_and_counts(self):
        result = export_shotlist(scene(MIXED), kind="text")
        self.assertEqual([s.label for s in result.shots],
                         ["HELLO REELCREW", "HTML SCENE TO MP4",
                          "OUTRO"])
        self.assertEqual([s.index for s in result.shots], [1, 2, 3])
        self.assertEqual(result.skipped_kind, 2)
        self.assertEqual(result.kind, "text")

    def test_min_duration_drops_short_rows_and_counts(self):
        body = text("FLASH", 0, 0.5) + text("HELD", 1, 20)
        result = export_shotlist(scene(body), min_duration=1)
        self.assertEqual([s.label for s in result.shots], ["HELD"])
        self.assertEqual(result.skipped_short, 1)
        # Exactly at the minimum is kept.
        kept = build_shotlist(scene(body), min_duration=0.5)
        self.assertEqual(len(kept), 2)

    def test_times_clamped_inside_the_scene(self):
        shots = build_shotlist(scene(text("EDGE", 59.9996, 60)))
        self.assertEqual((shots[0].start_ms, shots[0].end_ms),
                         (59999, 60000))

    def test_no_rows_is_a_plain_error(self):
        with self.assertRaisesRegex(ShotlistError,
                                    "no timed elements"):
            build_shotlist(scene(""))
        with self.assertRaisesRegex(ShotlistError,
                                    "no timed elements"):
            build_shotlist(scene(
                rect(0, 60, extra='data-opacity="0"')))
        with self.assertRaisesRegex(ShotlistError, "kind 'circle'"):
            build_shotlist(scene(rect(0, 60) + text("HELLO", 0, 60)),
                           kind="circle")
        with self.assertRaisesRegex(ShotlistError, "at least 30s"):
            build_shotlist(scene(text("SHORT", 0, 5)),
                           min_duration=30)

    def test_bad_options_are_plain_errors(self):
        good = scene(MIXED)
        for kwargs in ({"min_duration": -1}, {"min_duration": 601},
                       {"min_duration": "x"}, {"min_duration": True},
                       {"min_duration": float("inf")},
                       {"kind": "image"}, {"kind": 42}):
            with self.assertRaises(ShotlistError, msg=str(kwargs)):
                export_shotlist(good, **kwargs)
        with self.assertRaises(ShotlistError):
            build_shotlist("not a scene")


class FormatTests(unittest.TestCase):
    def test_csv_is_the_stdout_default(self):
        result = export_shotlist(scene(MIXED))
        self.assertEqual(result.format, "csv")
        rows = list(csv.reader(io.StringIO(result.content)))
        self.assertEqual(rows[0], ["index", "start", "end",
                                   "duration", "label"])
        self.assertEqual(rows[3], ["3", "0.300", "20.000", "19.700",
                                   "HELLO REELCREW"])
        self.assertEqual(len(rows), 6)
        self.assertIsNone(result.output)
        self.assertIsNone(result.size_bytes)

    def test_csv_quotes_labels_with_commas_and_quotes(self):
        body = text('HELLO, "WORLD"', 0, 60)
        result = export_shotlist(scene(body))
        rows = list(csv.reader(io.StringIO(result.content)))
        self.assertEqual(rows[1][4], 'HELLO, "WORLD"')

    def test_markdown_table_with_heading(self):
        result = export_shotlist(scene(MIXED), format="markdown")
        lines = result.content.splitlines()
        self.assertEqual(lines[0], "# Shot list")
        self.assertEqual(lines[2],
                         "| index | start | end | duration | label |")
        self.assertEqual(
            lines[6],
            "| 3 | 0.300 | 20.000 | 19.700 | HELLO REELCREW |")
        self.assertTrue(result.content.endswith("\n"))

    def test_markdown_escapes_pipes_in_labels(self):
        body = text("A | B", 0, 60)
        result = export_shotlist(scene(body), format="markdown")
        self.assertIn(r"A \| B", result.content)

    def test_json_format_carries_exact_times_and_kind(self):
        result = export_shotlist(scene(MIXED), format="json",
                                 min_duration=1, kind="text")
        payload = json.loads(result.content)
        self.assertEqual(payload["duration"], 60)
        self.assertEqual(payload["min_duration"], 1.0)
        self.assertEqual(payload["kind"], "text")
        self.assertEqual(payload["shots"][0], {
            "index": 1, "start": 0.3, "end": 20.0, "duration": 19.7,
            "start_ms": 300, "end_ms": 20000, "duration_ms": 19700,
            "kind": "text", "label": "HELLO REELCREW"})

    def test_format_inference(self):
        self.assertEqual(infer_shotlist_format(None), "csv")
        self.assertEqual(infer_shotlist_format(None, "markdown"),
                         "markdown")
        self.assertEqual(infer_shotlist_format("s.csv"), "csv")
        self.assertEqual(infer_shotlist_format("s.md"), "markdown")
        self.assertEqual(infer_shotlist_format("s.markdown"),
                         "markdown")
        self.assertEqual(infer_shotlist_format("s.json"), "json")
        self.assertEqual(infer_shotlist_format("s.dat", "csv"), "csv")
        with self.assertRaisesRegex(ShotlistError, "does not match"):
            infer_shotlist_format("s.csv", "json")
        with self.assertRaisesRegex(ShotlistError, "cannot tell"):
            infer_shotlist_format("s.dat")
        with self.assertRaisesRegex(ShotlistError, "shot list format"):
            infer_shotlist_format(None, "srt")

    def test_format_shotlist_rejects_empty_and_unknown(self):
        with self.assertRaises(ShotlistError):
            format_shotlist([], "csv")
        shots = build_shotlist(scene(MIXED))
        with self.assertRaises(ShotlistError):
            format_shotlist(shots, "srt")


class ExportTests(unittest.TestCase):
    def test_file_export_is_atomic_and_summarised(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "shots.csv"
            result = export_shotlist(scene(MIXED), out)
            self.assertEqual(out.read_text(encoding="utf-8"),
                             result.content)
            self.assertEqual(result.format, "csv")
            self.assertEqual(result.size_bytes, out.stat().st_size)
            summary = result.to_dict()
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["shots"], 5)
            self.assertEqual(summary["elements"], 5)
            self.assertEqual(summary["shot_list"][2]["label"],
                             "HELLO REELCREW")
            self.assertEqual(list(out.parent.glob("*.tmp")), [])

    def test_failed_export_keeps_previous_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "shots.csv"
            out.write_text("previous\n", encoding="utf-8")
            with self.assertRaises(ShotlistError):
                export_shotlist(scene(MIXED), out, min_duration=-1)
            self.assertEqual(out.read_text(encoding="utf-8"),
                             "previous\n")

    def test_output_directory_is_a_plain_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ShotlistError, "directory"):
                export_shotlist(scene(MIXED), tmp, format="csv")


class CliTests(unittest.TestCase):
    def run_cli(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cli_stdout_csv_from_example(self):
        code, stdout, _ = self.run_cli(["shotlist", str(HELLO)])
        self.assertEqual(code, 0)
        rows = list(csv.reader(io.StringIO(stdout)))
        self.assertEqual(rows[0], ["index", "start", "end",
                                   "duration", "label"])
        self.assertEqual(len(rows), 6)   # header + 5 elements
        self.assertEqual(rows[4], ["4", "0.300", "3.000", "2.700",
                                   "HELLO REELCREW"])

    def test_cli_kind_and_min_duration_filters(self):
        code, stdout, _ = self.run_cli(
            ["shotlist", str(HELLO), "--kind", "text",
             "--min-duration", "2"])
        self.assertEqual(code, 0)
        rows = list(csv.reader(io.StringIO(stdout)))
        self.assertEqual([row[4] for row in rows[1:]],
                         ["HELLO REELCREW"])

    def test_cli_file_and_json_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "shots.md"
            code, stdout, _ = self.run_cli(
                ["shotlist", str(HELLO), "-o", str(out), "--json"])
            self.assertEqual(code, 0)
            summary = json.loads(stdout)
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["format"], "markdown")
            self.assertEqual(summary["shots"], 5)
            self.assertIn("# Shot list", out.read_text())

    def test_cli_plain_summary_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "shots.json"
            code, stdout, _ = self.run_cli(
                ["shotlist", str(HELLO), "-o", str(out)])
            self.assertEqual(code, 0)
            self.assertIn("5 shot(s)", stdout)
            payload = json.loads(out.read_text())
            self.assertEqual(len(payload["shots"]), 5)

    def test_cli_json_without_output_is_an_error(self):
        code, stdout, _ = self.run_cli(["shotlist", str(HELLO),
                                        "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])

    def test_cli_json_error_shape_for_bad_scene(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "shots.csv"
            code, stdout, _ = self.run_cli(
                ["shotlist", str(Path(tmp) / "missing.html"),
                 "-o", str(out), "--json"])
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(stdout)["ok"])
            self.assertFalse(out.exists())

    def test_cli_refuses_to_overwrite_the_scene(self):
        code, _, stderr = self.run_cli(
            ["shotlist", str(HELLO), "-o", str(HELLO),
             "--format", "csv"])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)

    def test_cli_format_extension_mismatch_is_plain_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "shots.csv"
            code, _, stderr = self.run_cli(
                ["shotlist", str(HELLO), "-o", str(out),
                 "--format", "json"])
            self.assertEqual(code, 1)
            self.assertIn("does not match", stderr)
            self.assertFalse(out.exists())


class VersionTests(unittest.TestCase):
    def test_version_bumped(self):
        self.assertEqual(__version__, "0.16.0")


if __name__ == "__main__":
    unittest.main()
