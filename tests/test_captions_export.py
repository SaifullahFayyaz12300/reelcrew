import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from reelcrew import __version__
from reelcrew.captions import parse_srt
from reelcrew.cli import main
from reelcrew.scene import parse_scene
from reelcrew.subtitles import (SubtitleError, build_subtitle_cues,
                                export_subtitles, format_subtitles,
                                infer_subtitle_format)

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"


def scene(body, duration=4):
    return parse_scene(
        f'<section class="scene" data-width="640" data-height="360" '
        f'data-fps="24" data-duration="{duration}" '
        f'data-background="#10131a">{body}</section>')


def text(content, start, end, extra=""):
    return (f'<p data-kind="text" data-start="{start}" data-end="{end}" '
            f'data-x="320" data-y="100" data-size="32" '
            f'data-align="center" {extra}>{content}</p>')


# Title held while a subtitle joins it (the examples/hello.html shape).
OVERLAP = text("HELLO REELCREW", 0.3, 3) + text("HTML SCENE TO MP4", 1.2, 3)


class CueBuildingTests(unittest.TestCase):
    def test_overlapping_texts_stack_as_lines_never_overlap(self):
        cues = build_subtitle_cues(scene(OVERLAP, duration=3))
        self.assertEqual(
            [(c.start_ms, c.end_ms, c.lines) for c in cues],
            [(300, 1200, ("HELLO REELCREW",)),
             (1200, 3000, ("HELLO REELCREW", "HTML SCENE TO MP4"))])
        self.assertEqual([c.index for c in cues], [1, 2])

    def test_document_order_kept_inside_a_cue(self):
        body = text("SECOND ON SCREEN", 0, 2) + text("FIRST BY TIME", 0, 2)
        cues = build_subtitle_cues(scene(body, duration=2))
        self.assertEqual(cues[0].lines,
                         ("SECOND ON SCREEN", "FIRST BY TIME"))

    def test_shapes_are_ignored(self):
        body = ('<div data-kind="rect" data-start="0" data-end="2" '
                'data-x="0" data-y="0" data-w="10" data-h="10"></div>'
                + text("ONLY TEXT", 0.5, 1.5))
        cues = build_subtitle_cues(scene(body, duration=2))
        self.assertEqual(len(cues), 1)
        self.assertEqual(cues[0].text, "ONLY TEXT")

    def test_no_text_is_a_plain_error(self):
        body = ('<div data-kind="circle" data-start="0" data-end="2" '
                'data-x="10" data-y="10" data-r="5"></div>')
        with self.assertRaisesRegex(SubtitleError, "no visible text"):
            build_subtitle_cues(scene(body, duration=2))

    def test_invisible_text_skipped_and_counted(self):
        body = (text("GHOST", 0, 2, 'data-opacity="0"')
                + text("SEEN", 0, 2))
        result = export_subtitles(scene(body, duration=2))
        self.assertEqual([c.text for c in result.cues], ["SEEN"])
        self.assertEqual(result.text_elements, 1)
        self.assertEqual(result.skipped_invisible, 1)

    def test_all_invisible_text_is_an_error(self):
        with self.assertRaisesRegex(SubtitleError, "no visible text"):
            build_subtitle_cues(
                scene(text("GHOST", 0, 2, 'data-opacity="0"'), duration=2))

    def test_duplicate_lines_collapse_within_a_cue(self):
        body = text("SAME LINE", 0, 2) + text("SAME LINE", 0.5, 2)
        cues = build_subtitle_cues(scene(body, duration=2))
        # One line only, and the identical neighbours merge into
        # one held cue.
        self.assertEqual([c.lines for c in cues], [("SAME LINE",)])
        self.assertEqual((cues[0].start_ms, cues[0].end_ms), (0, 2000))

    def test_whitespace_normalised_line_breaks_kept(self):
        cues = build_subtitle_cues(scene(
            text("  HELLO\n   WIDE   WORLD  ", 0, 2), duration=2))
        self.assertEqual(cues[0].lines, ("HELLO", "WIDE WORLD"))

    def test_millisecond_rounding_is_half_up(self):
        cues = build_subtitle_cues(scene(text("TICK", 0.0005, 1.2345),
                                         duration=2))
        self.assertEqual((cues[0].start_ms, cues[0].end_ms), (1, 1235))

    def test_sub_millisecond_text_still_gets_one_millisecond(self):
        cues = build_subtitle_cues(scene(text("BLIP", 1.0, 1.0001),
                                         duration=2))
        self.assertEqual((cues[0].start_ms, cues[0].end_ms), (1000, 1001))

    def test_text_ending_at_scene_end_clamped_inside(self):
        cues = build_subtitle_cues(scene(text("TAIL", 2.9999, 3),
                                         duration=3))
        self.assertEqual((cues[0].start_ms, cues[0].end_ms), (2999, 3000))


class MergeGapTests(unittest.TestCase):
    BODY = text("REPEAT", 0, 1) + text("REPEAT", 1.2, 2)

    def test_identical_cues_do_not_merge_across_silence_by_default(self):
        cues = build_subtitle_cues(scene(self.BODY, duration=2))
        self.assertEqual(len(cues), 2)

    def test_merge_gap_bridges_short_silence(self):
        cues = build_subtitle_cues(scene(self.BODY, duration=2),
                                   merge_gap=0.25)
        self.assertEqual(len(cues), 1)
        self.assertEqual((cues[0].start_ms, cues[0].end_ms), (0, 2000))

    def test_merge_gap_too_small_does_not_merge(self):
        cues = build_subtitle_cues(scene(self.BODY, duration=2),
                                   merge_gap=0.1)
        self.assertEqual(len(cues), 2)

    def test_touching_identical_cues_merge_by_default(self):
        body = text("HELD", 0, 1) + text("HELD", 1, 2)
        cues = build_subtitle_cues(scene(body, duration=2))
        self.assertEqual(len(cues), 1)
        self.assertEqual((cues[0].start_ms, cues[0].end_ms), (0, 2000))

    def test_different_text_never_merges(self):
        body = text("ONE", 0, 1) + text("TWO", 1.1, 2)
        cues = build_subtitle_cues(scene(body, duration=2), merge_gap=5)
        self.assertEqual(len(cues), 2)


class MinDurationGapTests(unittest.TestCase):
    def test_min_duration_extends_into_silence(self):
        cues = build_subtitle_cues(scene(text("SHORT", 0, 0.4), duration=4),
                                   min_duration=1.5)
        self.assertEqual(cues[0].end_ms, 1500)

    def test_min_duration_capped_by_next_cue(self):
        body = text("SHORT", 0, 0.4) + text("NEXT", 1, 2)
        cues = build_subtitle_cues(scene(body, duration=2),
                                   min_duration=1.5)
        self.assertEqual(cues[0].end_ms, 1000)
        self.assertEqual(cues[1].start_ms, 1000)

    def test_min_duration_capped_by_scene_end(self):
        cues = build_subtitle_cues(scene(text("LATE", 1.8, 2), duration=2),
                                   min_duration=5)
        self.assertEqual(cues[0].end_ms, 2000)

    def test_min_duration_respects_min_gap(self):
        body = text("SHORT", 0, 0.4) + text("NEXT", 1, 2)
        cues = build_subtitle_cues(scene(body, duration=2),
                                   min_duration=1.5, min_gap=0.2)
        self.assertEqual(cues[0].end_ms, 800)

    def test_min_gap_trims_earlier_cue(self):
        body = text("ONE", 0, 1) + text("TWO", 1, 2)
        cues = build_subtitle_cues(scene(body, duration=2), min_gap=0.25)
        self.assertEqual(cues[0].end_ms, 750)
        self.assertEqual(cues[1].start_ms, 1000)

    def test_min_gap_already_satisfied_changes_nothing(self):
        body = text("ONE", 0, 1) + text("TWO", 1.5, 2)
        cues = build_subtitle_cues(scene(body, duration=2), min_gap=0.25)
        self.assertEqual(cues[0].end_ms, 1000)

    def test_impossible_min_gap_is_a_plain_error(self):
        body = text("ONE", 0, 0.1) + text("TWO", 0.1, 2)
        with self.assertRaisesRegex(SubtitleError, "min_gap"):
            build_subtitle_cues(scene(body, duration=2), min_gap=0.5)


class OptionValidationTests(unittest.TestCase):
    def setUp(self):
        self.scene = scene(text("HELLO", 0, 1), duration=2)

    def test_negative_options_rejected(self):
        for kwargs in ({"merge_gap": -1}, {"min_duration": -0.5},
                       {"min_gap": -2}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(SubtitleError):
                    build_subtitle_cues(self.scene, **kwargs)

    def test_oversized_options_rejected(self):
        for kwargs in ({"merge_gap": 11}, {"min_duration": 31},
                       {"min_gap": 10.5}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaisesRegex(SubtitleError, "must be 0.."):
                    build_subtitle_cues(self.scene, **kwargs)

    def test_non_numeric_and_non_finite_options_rejected(self):
        for bad in ("1", True, float("nan"), float("inf"), None):
            with self.subTest(bad=bad):
                with self.assertRaises(SubtitleError):
                    build_subtitle_cues(self.scene, merge_gap=bad)

    def test_bad_scene_rejected(self):
        with self.assertRaisesRegex(SubtitleError, "must be a Scene"):
            build_subtitle_cues("not a scene")


class FormatTests(unittest.TestCase):
    def setUp(self):
        self.cues = build_subtitle_cues(scene(OVERLAP, duration=3))

    def test_srt_exact_shape(self):
        self.assertEqual(
            format_subtitles(self.cues, "srt"),
            "1\n00:00:00,300 --> 00:00:01,200\nHELLO REELCREW\n\n"
            "2\n00:00:01,200 --> 00:00:03,000\n"
            "HELLO REELCREW\nHTML SCENE TO MP4\n")

    def test_vtt_exact_shape(self):
        self.assertEqual(
            format_subtitles(self.cues, "vtt"),
            "WEBVTT\n\n"
            "00:00:00.300 --> 00:00:01.200\nHELLO REELCREW\n\n"
            "00:00:01.200 --> 00:00:03.000\n"
            "HELLO REELCREW\nHTML SCENE TO MP4\n")

    def test_srt_round_trips_through_burn_in_parser(self):
        parsed = parse_srt(format_subtitles(self.cues, "srt"))
        self.assertEqual(
            [(c.start_ms, c.end_ms, c.lines) for c in parsed],
            [(c.start_ms, c.end_ms, c.lines) for c in self.cues])

    def test_vtt_escapes_markup_characters(self):
        cues = build_subtitle_cues(scene(
            text("FISH &amp; CHIPS &lt;HOT&gt;", 0, 1), duration=2))
        vtt = format_subtitles(cues, "vtt")
        self.assertIn("FISH &amp; CHIPS &lt;HOT&gt;", vtt)
        self.assertIn("FISH & CHIPS <HOT>",
                      format_subtitles(cues, "srt"))

    def test_unknown_format_rejected(self):
        with self.assertRaisesRegex(SubtitleError, "format must be"):
            format_subtitles(self.cues, "ass")

    def test_empty_cue_list_rejected(self):
        with self.assertRaisesRegex(SubtitleError, "no subtitle cues"):
            format_subtitles((), "srt")

    def test_format_inferred_from_extension(self):
        self.assertEqual(infer_subtitle_format("subs.srt"), "srt")
        self.assertEqual(infer_subtitle_format("subs.VTT"), "vtt")
        self.assertEqual(infer_subtitle_format(None), "srt")
        self.assertEqual(infer_subtitle_format(None, "vtt"), "vtt")
        self.assertEqual(infer_subtitle_format("subs.txt", "vtt"), "vtt")

    def test_format_extension_mismatch_rejected(self):
        with self.assertRaisesRegex(SubtitleError, "does not match"):
            infer_subtitle_format("subs.srt", "vtt")

    def test_unknown_extension_without_format_rejected(self):
        with self.assertRaisesRegex(SubtitleError, "cannot tell"):
            infer_subtitle_format("subs.txt")
        with self.assertRaisesRegex(SubtitleError, "cannot tell"):
            infer_subtitle_format("subs")


class ExportFileTests(unittest.TestCase):
    def setUp(self):
        self.scene = scene(OVERLAP, duration=3)

    def test_export_writes_srt_and_reports_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "subs.srt"
            result = export_subtitles(self.scene, out)
            self.assertEqual(result.format, "srt")
            self.assertEqual(result.output, out)
            self.assertEqual(result.size_bytes, out.stat().st_size)
            self.assertEqual(out.read_text(encoding="utf-8"),
                             result.content)
            self.assertEqual(result.text_elements, 2)
            summary = result.to_dict()
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["cues"], 2)
            self.assertEqual(summary["cue_list"][0]["text"],
                             "HELLO REELCREW")

    def test_export_creates_parent_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "deep" / "nested" / "subs.vtt"
            result = export_subtitles(self.scene, out)
            self.assertTrue(out.is_file())
            self.assertTrue(result.content.startswith("WEBVTT\n"))

    def test_stdout_mode_writes_nothing(self):
        result = export_subtitles(self.scene, format="vtt")
        self.assertIsNone(result.output)
        self.assertIsNone(result.size_bytes)
        self.assertTrue(result.content.startswith("WEBVTT\n"))

    def test_failed_export_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "subs.srt"
            out.write_text("PREVIOUS\n", encoding="utf-8")
            with self.assertRaises(SubtitleError):
                export_subtitles(self.scene, out, merge_gap=-1)
            self.assertEqual(out.read_text(encoding="utf-8"), "PREVIOUS\n")
            self.assertEqual([p.name for p in Path(tmp).iterdir()],
                             ["subs.srt"])   # no temp file left behind

    def test_output_directory_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "subs.srt"
            folder.mkdir()
            with self.assertRaisesRegex(SubtitleError, "is a directory"):
                export_subtitles(self.scene, folder)


class CliTests(unittest.TestCase):
    def run_cli(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cli_writes_srt_by_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "hello.srt"
            code, stdout, _ = self.run_cli(
                ["captions", str(HELLO), "-o", str(out)])
            self.assertEqual(code, 0)
            self.assertIn("SRT, 2 cue(s) from 2 text element(s)", stdout)
            self.assertIn("HELLO REELCREW", out.read_text())

    def test_cli_writes_vtt_by_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "hello.vtt"
            code, stdout, _ = self.run_cli(
                ["captions", str(HELLO), "-o", str(out)])
            self.assertEqual(code, 0)
            self.assertIn("VTT, 2 cue(s)", stdout)
            self.assertTrue(out.read_text().startswith("WEBVTT\n"))

    def test_cli_prints_to_stdout_without_output(self):
        code, stdout, _ = self.run_cli(["captions", str(HELLO)])
        self.assertEqual(code, 0)
        self.assertTrue(stdout.startswith("1\n00:00:00,300"))
        code, stdout, _ = self.run_cli(
            ["captions", str(HELLO), "--format", "vtt"])
        self.assertEqual(code, 0)
        self.assertTrue(stdout.startswith("WEBVTT\n"))

    def test_cli_options_reach_the_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            scene_path = Path(tmp) / "scene.html"
            scene_path.write_text(
                '<section class="scene" data-width="640" '
                'data-height="360" data-fps="24" data-duration="2">'
                + text("REPEAT", 0, 0.5) + text("REPEAT", 0.7, 1.2)
                + "</section>")
            out = Path(tmp) / "subs.srt"
            code, stdout, _ = self.run_cli(
                ["captions", str(scene_path), "-o", str(out),
                 "--merge-gap", "0.3", "--min-duration", "1.5"])
            self.assertEqual(code, 0)
            self.assertIn("1 cue(s)", stdout)
            self.assertIn("00:00:00,000 --> 00:00:01,500",
                          out.read_text())

    def test_cli_json_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "hello.srt"
            code, stdout, _ = self.run_cli(
                ["captions", str(HELLO), "-o", str(out), "--json"])
            self.assertEqual(code, 0)
            summary = json.loads(stdout)
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["format"], "srt")
            self.assertEqual(summary["cues"], 2)
            self.assertEqual(summary["cue_list"][1]["text"],
                             "HELLO REELCREW\nHTML SCENE TO MP4")

    def test_cli_json_without_output_is_an_error(self):
        code, stdout, _ = self.run_cli(
            ["captions", str(HELLO), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])

    def test_cli_json_error_shape_for_bad_scene(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "subs.srt"
            code, stdout, _ = self.run_cli(
                ["captions", str(Path(tmp) / "missing.html"),
                 "-o", str(out), "--json"])
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(stdout)["ok"])
            self.assertFalse(out.exists())

    def test_cli_plain_error_exit_code_and_no_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "subs.txt"
            code, _, stderr = self.run_cli(
                ["captions", str(HELLO), "-o", str(out)])
            self.assertEqual(code, 1)
            self.assertIn("reelcrew: error:", stderr)
            self.assertIn("--format", stderr)
            self.assertFalse(out.exists())

    def test_cli_refuses_to_overwrite_the_scene(self):
        code, _, stderr = self.run_cli(
            ["captions", str(HELLO), "-o", str(HELLO),
             "--format", "srt"])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", stderr)

    def test_cli_bad_option_value_is_plain_error(self):
        code, _, stderr = self.run_cli(
            ["captions", str(HELLO), "--min-gap", "-1"])
        self.assertEqual(code, 1)
        self.assertIn("min_gap must be 0..10", stderr)


class VersionTests(unittest.TestCase):
    def test_version_bumped(self):
        self.assertEqual(__version__, "0.15.0")


if __name__ == "__main__":
    unittest.main()
