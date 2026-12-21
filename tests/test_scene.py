import unittest

from reelcrew.scene import SceneError, parse_color, parse_scene

BASE = ('<section class="scene" data-width="320" data-height="180" '
        'data-fps="12" data-duration="2" data-background="#10131a">'
        '{body}</section>')


def scene(body=""):
    return parse_scene(BASE.format(body=body))


class ParseTests(unittest.TestCase):
    def test_canvas_and_defaults(self):
        s = scene('<div data-kind="rect" data-x="1" data-y="2" '
                  'data-w="10" data-h="5"></div>')
        self.assertEqual((s.width, s.height, s.fps, s.duration),
                         (320, 180, 12, 2.0))
        self.assertEqual(s.background, (16, 19, 26))
        self.assertEqual(s.frame_count, 24)
        el = s.elements[0]
        self.assertEqual((el.start, el.end), (0.0, 2.0))  # defaults

    def test_text_inner_and_motion(self):
        s = scene('<h1 data-kind="text" data-start="0.5" data-end="2" '
                  'data-x="10" data-x2="110" data-y="20" '
                  'data-easing="ease-out">Hi there</h1>')
        el = s.elements[0]
        self.assertEqual(el.text, "Hi there")
        self.assertEqual(el.position_at(0.5), (10.0, 20.0))
        self.assertAlmostEqual(el.position_at(2.0)[0], 110.0)
        # ease-out is ahead of linear halfway through
        self.assertGreater(el.position_at(1.25)[0], 60.0)

    def test_visibility_window(self):
        s = scene('<div data-kind="circle" data-start="0.5" data-end="1.5" '
                  'data-x="50" data-y="50" data-r="10"></div>')
        self.assertEqual(s.elements_at(0.4), [])
        self.assertEqual(len(s.elements_at(0.5)), 1)
        self.assertEqual(len(s.elements_at(1.49)), 1)
        self.assertEqual(s.elements_at(1.5), [])  # end is exclusive

    def test_fade_and_opacity(self):
        s = scene('<div data-kind="rect" data-start="0" data-end="2" '
                  'data-w="4" data-h="4" data-opacity="0.5" '
                  'data-fade="1"></div>')
        el = s.elements[0]
        self.assertAlmostEqual(el.opacity_at(0.0), 0.0)
        self.assertAlmostEqual(el.opacity_at(1.0), 0.5)
        self.assertAlmostEqual(el.opacity_at(1.5), 0.25)

    def test_colors(self):
        self.assertEqual(parse_color("#f2c"), (255, 34, 204))
        self.assertEqual(parse_color("white"), (255, 255, 255))
        with self.assertRaises(SceneError):
            parse_color("chartreuse-ish")


class ValidationTests(unittest.TestCase):
    def assert_bad(self, html):
        with self.assertRaises(SceneError):
            parse_scene(html)

    def test_no_scene_section(self):
        self.assert_bad("<html><body>hello</body></html>")

    def test_odd_dimensions_rejected(self):
        self.assert_bad(BASE.replace('data-width="320"', 'data-width="321"')
                        .format(body=""))

    def test_missing_duration(self):
        self.assert_bad('<section class="scene" data-width="320" '
                        'data-height="180"></section>')

    def test_unknown_kind(self):
        self.assert_bad(BASE.format(
            body='<div data-kind="star" data-w="1" data-h="1"></div>'))

    def test_end_not_after_start(self):
        self.assert_bad(BASE.format(
            body='<div data-kind="rect" data-start="1" data-end="1" '
                 'data-w="1" data-h="1"></div>'))

    def test_end_past_duration(self):
        self.assert_bad(BASE.format(
            body='<div data-kind="rect" data-end="9" '
                 'data-w="1" data-h="1"></div>'))

    def test_rect_needs_positive_size(self):
        self.assert_bad(BASE.format(
            body='<div data-kind="rect" data-w="0" data-h="1"></div>'))
        self.assert_bad(BASE.format(body='<div data-kind="rect"></div>'))

    def test_text_needs_text(self):
        self.assert_bad(BASE.format(body='<h1 data-kind="text"></h1>'))

    def test_bad_numbers_and_choices(self):
        self.assert_bad(BASE.format(
            body='<div data-kind="rect" data-w="wide" data-h="1"></div>'))
        self.assert_bad(BASE.format(
            body='<div data-kind="rect" data-w="1" data-h="1" '
                 'data-easing="bounce"></div>'))
        self.assert_bad(BASE.format(
            body='<div data-kind="rect" data-w="1" data-h="1" '
                 'data-opacity="2"></div>'))


if __name__ == "__main__":
    unittest.main()
