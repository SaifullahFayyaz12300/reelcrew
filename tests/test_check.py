import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from reelcrew.check import check_scene
from reelcrew.cli import main
from reelcrew.scene import parse_scene

BASE = ('<section class="scene" data-width="320" data-height="180" '
        'data-fps="10" data-duration="{duration}" '
        'data-background="#10131a">{body}</section>')

RECT = ('<div data-kind="rect" data-start="{start}" data-end="{end}" '
        'data-x="10" data-y="10" data-w="40" data-h="20" '
        'data-color="#ff0000" {extra}></div>')


def report(body, duration=2):
    return check_scene(parse_scene(
        BASE.format(duration=duration, body=body)))


def codes(rep):
    return [issue.code for issue in rep.issues]


class CleanSceneTests(unittest.TestCase):
    def test_moving_scene_is_clean(self):
        rep = report(RECT.format(start=0, end=2,
                                 extra='data-x2="200"'))
        self.assertEqual(rep.issues, [])
        self.assertTrue(rep.ok)
        self.assertEqual(rep.exit_code(), 0)
        self.assertEqual(rep.exit_code(strict=True), 0)

    def test_shipped_example_is_clean(self):
        from reelcrew.scene import load_scene
        example = Path(__file__).parent.parent / "examples" / "hello.html"
        self.assertEqual(check_scene(load_scene(example)).issues, [])


class ErrorTests(unittest.TestCase):
    def test_empty_scene(self):
        rep = report("")
        self.assertEqual(codes(rep), ["empty-scene"])
        self.assertEqual(rep.exit_code(), 1)

    def test_fully_off_canvas_rect_circle_and_text(self):
        rep = report(
            '<div data-kind="rect" data-x="400" data-y="10" data-w="40" '
            'data-h="20"></div>'
            '<div data-kind="circle" data-x="-60" data-y="90" '
            'data-r="20"></div>'
            '<div data-kind="text" data-x="10" data-y="300">HI</div>')
        off = [i for i in rep.issues if i.code == "off-canvas"]
        self.assertEqual([i.element for i in off], [1, 2, 3])
        self.assertTrue(all(i.severity == "error" for i in off))
        self.assertEqual(rep.exit_code(), 1)

    def test_moving_into_view_is_not_off_canvas(self):
        # Starts off-canvas but sweeps in: the swept box intersects.
        rep = report(
            '<div data-kind="rect" data-x="-100" data-x2="100" '
            'data-y="10" data-w="40" data-h="20"></div>')
        self.assertNotIn("off-canvas", codes(rep))

    def test_partly_off_canvas_is_fine(self):
        rep = report(
            '<div data-kind="circle" data-x="320" data-y="180" '
            'data-r="30"></div>')
        self.assertNotIn("off-canvas", codes(rep))

    def test_opacity_zero_is_invisible_error(self):
        rep = report(RECT.format(start=0, end=2,
                                 extra='data-opacity="0"'))
        issue = rep.issues[0]
        self.assertEqual((issue.severity, issue.code, issue.element),
                         ("error", "invisible-opacity", 1))
        self.assertEqual(rep.exit_code(), 1)

    def test_unsupported_characters(self):
        rep = report(
            '<div data-kind="text" data-x="10" data-y="10">'
            'Price: 5€ ~ok</div>')
        issue = [i for i in rep.issues
                 if i.code == "unsupported-characters"][0]
        self.assertEqual(issue.severity, "error")
        self.assertIn("'€'", issue.message)
        self.assertIn("'~'", issue.message)
        # Lowercase and basic punctuation are supported (drawn uppercase).
        ok = report('<div data-kind="text" data-x="10" data-y="10">'
                    "it's fine, really! (yes) 100%</div>")
        self.assertNotIn("unsupported-characters", codes(ok))

    def test_window_with_no_frame_instant(self):
        # At 10 fps frames fall on 0.5, 0.6, ...; 0.51..0.59 has none.
        rep = report(RECT.format(start=0, end=2, extra='data-x2="50"')
                     + '<div data-kind="circle" data-start="0.51" '
                       'data-end="0.59" data-x="100" data-y="90" '
                       'data-r="10"></div>')
        issue = [i for i in rep.issues if i.code == "never-rendered"][0]
        self.assertEqual((issue.severity, issue.element), ("error", 2))


class WarningTests(unittest.TestCase):
    def test_empty_timeline_gaps(self):
        rep = report(RECT.format(start=0.5, end=1, extra=""))
        gaps = [i for i in rep.issues if i.code == "empty-gap"]
        self.assertEqual(len(gaps), 2)          # before and after
        self.assertIn("0s to 0.5s", gaps[0].message)
        self.assertIn("1s to 2s", gaps[1].message)
        self.assertTrue(rep.ok)                 # warnings do not fail
        self.assertEqual(rep.exit_code(), 0)
        self.assertEqual(rep.exit_code(strict=True), 1)

    def test_tiny_gap_is_not_reported(self):
        rep = report(RECT.format(start=0.02, end=2, extra=""))
        self.assertNotIn("empty-gap", codes(rep))

    def test_invisible_element_does_not_fill_a_gap(self):
        rep = report(RECT.format(start=0, end=2,
                                 extra='data-opacity="0"'))
        self.assertIn("empty-gap", codes(rep))

    def test_long_static_hold(self):
        rep = report(RECT.format(start=0, end=8, extra=""), duration=8)
        issue = [i for i in rep.issues if i.code == "static-hold"][0]
        self.assertEqual(issue.severity, "warning")
        self.assertIn("8s", issue.message)

    def test_motion_or_fade_or_short_hold_is_not_static(self):
        for extra in ('data-x2="100"', 'data-fade="0.5"'):
            rep = report(RECT.format(start=0, end=8, extra=extra),
                         duration=8)
            self.assertNotIn("static-hold", codes(rep), extra)
        short = report(RECT.format(start=0, end=5, extra=""), duration=5)
        self.assertNotIn("static-hold", codes(short))

    def test_duplicate_text_overlap(self):
        text = ('<div data-kind="text" data-start="{s}" data-end="{e}" '
                'data-x="{x}" data-y="10" data-size="14">{t}</div>')
        rep = report(text.format(s=0, e=2, x=10, t="HELLO")
                     + text.format(s=1, e=2, x=20, t="hello"))
        issue = [i for i in rep.issues
                 if i.code == "duplicate-text-overlap"][0]
        self.assertEqual((issue.severity, issue.element), ("warning", 2))
        # Same words at different times, or different places: fine.
        apart_time = report(text.format(s=0, e=1, x=10, t="HELLO")
                            + text.format(s=1, e=2, x=10, t="HELLO"))
        self.assertNotIn("duplicate-text-overlap", codes(apart_time))
        apart_place = report(text.format(s=0, e=2, x=10, t="HELLO")
                             + text.format(s=0, e=2, x=200, t="HELLO"))
        self.assertNotIn("duplicate-text-overlap", codes(apart_place))

    def test_faint_same_background_fade_and_overflow(self):
        rep = report(
            '<div data-kind="rect" data-x="10" data-y="10" data-w="40" '
            'data-h="20" data-opacity="0.02" data-color="#10131a"></div>'
            '<div data-kind="text" data-start="0" data-end="1" '
            'data-fade="0.8" data-x="10" data-y="60" data-size="70">'
            'THIS TEXT IS FAR TOO WIDE</div>')
        found = codes(rep)
        for code in ("faint-opacity", "same-as-background",
                     "fade-too-long", "text-overflow"):
            self.assertIn(code, found)
        self.assertTrue(all(i.severity == "warning"
                            for i in rep.issues if i.code in found))

    def test_errors_sort_before_warnings(self):
        rep = report(RECT.format(start=0.5, end=2,
                                 extra='data-opacity="0"'))
        severities = [i.severity for i in rep.issues]
        self.assertEqual(severities,
                         sorted(severities, key=lambda s: s != "error"))


class CliTests(unittest.TestCase):
    def run_cli(self, html, *flags):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scene.html"
            path.write_text(html, encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["check", str(path), *flags])
            return code, out.getvalue()

    def test_clean_scene_exit_0(self):
        code, out = self.run_cli(BASE.format(
            duration=2, body=RECT.format(start=0, end=2, extra="")))
        self.assertEqual(code, 0)
        self.assertIn("ok, no issues", out)

    def test_warning_exit_0_unless_strict(self):
        html = BASE.format(duration=2,
                           body=RECT.format(start=0.5, end=2, extra=""))
        code, out = self.run_cli(html)
        self.assertEqual(code, 0)
        self.assertIn("warning [empty-gap]", out)
        self.assertIn("0 error(s), 1 warning(s)", out)
        code, _ = self.run_cli(html, "--strict")
        self.assertEqual(code, 1)

    def test_error_exit_1_and_json_shape(self):
        html = BASE.format(
            duration=2,
            body=RECT.format(start=0, end=2, extra='data-opacity="0"'))
        code, out = self.run_cli(html, "--json")
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["errors"], 1)
        self.assertEqual(payload["scene"]["width"], 320)
        first = payload["issues"][0]
        self.assertEqual(first["code"], "invisible-opacity")
        self.assertEqual(first["element"], 1)

    def test_invalid_scene_is_a_json_error_not_a_crash(self):
        code, out = self.run_cli("<html>no scene here</html>", "--json")
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual(payload["issues"][0]["code"], "invalid-scene")
        self.assertIsNone(payload["scene"])

    def test_missing_file_is_an_error(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["check", "/nonexistent/scene.html"])
        self.assertEqual(code, 1)
        self.assertIn("invalid-scene", out.getvalue())


if __name__ == "__main__":
    unittest.main()
