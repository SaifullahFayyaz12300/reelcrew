import contextlib
import io
import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from reelcrew import __version__
from reelcrew.cli import main
from reelcrew.scene import parse_scene
from reelcrew.svg import SvgError, build_svg, export_svg, svg_plan

HELLO = Path(__file__).resolve().parent.parent / "examples" / "hello.html"
NS = "{http://www.w3.org/2000/svg}"


def scene(body, duration=4):
    return parse_scene(
        f'<section class="scene" data-width="640" data-height="360" '
        f'data-fps="24" data-duration="{duration}" '
        f'data-background="#10131a">{body}</section>')


def rect(start=0, end=4, extra=""):
    return (f'<div data-kind="rect" data-start="{start}" '
            f'data-end="{end}" data-x="40" data-y="292" data-w="560" '
            f'data-h="8" data-color="#2b3245" {extra}></div>')


def text(content="HELLO", start=0, end=4, extra=""):
    return (f'<p data-kind="text" data-start="{start}" data-end="{end}" '
            f'data-x="320" data-y="100" data-size="32" '
            f'data-align="center" {extra}>{content}</p>')


def root(svg_text):
    return ET.fromstring(svg_text)


def groups(svg_text):
    return root(svg_text).findall(f"{NS}g")


def animations(group, tag="animate"):
    return group.findall(f"{NS}{tag}")


class BuildingTests(unittest.TestCase):
    def test_root_background_and_document_order(self):
        svg = build_svg(scene(rect() + text()))
        top = root(svg)
        self.assertEqual(top.attrib["viewBox"], "0 0 640 360")
        self.assertEqual((top.attrib["width"], top.attrib["height"]),
                         ("640", "360"))
        self.assertEqual(top.find(f"{NS}title").text, "reelcrew scene")
        bg = top.find(f"{NS}rect")
        self.assertEqual(bg.attrib["fill"], "#10131a")
        kinds = [list(g)[0].tag.removeprefix(NS) for g in groups(svg)]
        self.assertEqual(kinds, ["rect", "text"])

    def test_width_scales_height_keeps_viewbox(self):
        plan = svg_plan(scene(rect()), width=320)
        self.assertEqual((plan.width, plan.height), (320, 180))
        top = root(build_svg(scene(rect()), width=1000))
        self.assertEqual((top.attrib["width"], top.attrib["height"]),
                         ("1000", "562"))
        self.assertEqual(top.attrib["viewBox"], "0 0 640 360")

    def test_transparent_omits_background(self):
        svg = build_svg(scene(rect()), transparent=True)
        rects = root(svg).findall(f".//{NS}rect")
        self.assertEqual(len(rects), 1)  # only the element itself
        self.assertNotIn("#10131a", svg)

    def test_title_escaped_and_normalised(self):
        svg = build_svg(scene(rect()), title='  A & <B> "C"  ')
        top = root(svg)
        self.assertEqual(top.find(f"{NS}title").text, 'A & <B> "C"')
        self.assertEqual(top.attrib["aria-label"], 'A & <B> "C"')
        self.assertIn("&amp;", svg)

    def test_invisible_elements_skipped_and_counted(self):
        body = rect() + rect(extra='data-opacity="0"')
        plan = svg_plan(scene(body))
        self.assertEqual((plan.elements, plan.skipped_invisible), (2, 1))
        self.assertEqual(len(groups(build_svg(scene(body)))), 1)

    def test_empty_scene_still_exports_background(self):
        svg = build_svg(scene(""))
        self.assertEqual(groups(svg), [])
        self.assertIsNotNone(root(svg).find(f"{NS}rect"))


class AnimationTests(unittest.TestCase):
    def test_window_hard_cuts_and_loop_forever(self):
        svg = build_svg(scene(rect(start=1, end=3)))
        (anim,) = animations(groups(svg)[0])
        self.assertEqual(anim.attrib["values"], "0;0;1;1;0;0")
        times = [float(t) for t in anim.attrib["keyTimes"].split(";")]
        self.assertEqual(times, sorted(times))
        self.assertEqual(len(set(times)), len(times))
        self.assertAlmostEqual(times[2], 0.25)   # start 1s of 4s
        self.assertAlmostEqual(times[3], 0.75)   # end 3s of 4s
        self.assertEqual(anim.attrib["dur"], "4s")
        self.assertEqual(anim.attrib["repeatCount"], "indefinite")
        self.assertNotIn("fill", anim.attrib)
        # Base opacity is the first frame: invisible before start.
        self.assertEqual(groups(svg)[0].attrib["opacity"], "0")

    def test_fade_ramps_and_partial_opacity(self):
        body = text(start=1, end=3,
                    extra='data-opacity="0.5" data-fade="0.5"')
        (anim,) = animations(groups(build_svg(scene(body)))[0])
        self.assertEqual(anim.attrib["values"], "0;0;0;0.5;0.5;0;0;0")
        times = [float(t) for t in anim.attrib["keyTimes"].split(";")]
        self.assertAlmostEqual(times[3], 1.5 / 4)
        self.assertAlmostEqual(times[4], 2.5 / 4)

    def test_overlapping_fades_are_sampled(self):
        body = text(start=0, end=2, extra='data-fade="2"')
        (anim,) = animations(groups(build_svg(scene(body)))[0])
        values = [float(v) for v in anim.attrib["values"].split(";")]
        self.assertGreater(len(values), 8)
        # Peak of the product curve at the midpoint: (0.5)*(0.5).
        self.assertAlmostEqual(max(values), 0.25, places=3)

    def test_finite_loop_repeats_and_freezes(self):
        svg = build_svg(scene(rect()), loop=2)
        (anim,) = animations(groups(svg)[0])
        self.assertEqual(anim.attrib["repeatCount"], "3")
        self.assertEqual(anim.attrib["fill"], "freeze")

    def test_motion_splines_match_scene_easings(self):
        cases = {
            "linear": "0 0 1 1",
            "ease-in": "0.333333 0 0.666667 0.333333",
            "ease-out": "0.333333 0.666667 0.666667 1",
            "ease-in-out": "0.333333 0 0.666667 1",
        }
        for easing, spline in cases.items():
            with self.subTest(easing=easing):
                body = rect(extra=f'data-x2="140" data-y2="200" '
                                  f'data-easing="{easing}"')
                (move,) = animations(groups(build_svg(scene(body)))[0],
                                     "animateTransform")
                self.assertEqual(move.attrib["values"], "0 0;100 -92")
                self.assertEqual(move.attrib["keyTimes"], "0;1")
                self.assertEqual(move.attrib["keySplines"], spline)
                self.assertEqual(move.attrib["calcMode"], "spline")

    def test_motion_holds_outside_element_window(self):
        body = rect(start=1, end=3, extra='data-x2="140"')
        (move,) = animations(groups(build_svg(scene(body)))[0],
                             "animateTransform")
        self.assertEqual(move.attrib["values"], "0 0;0 0;100 0;100 0")
        self.assertEqual(move.attrib["keyTimes"], "0;0.25;0.75;1")
        self.assertEqual(len(move.attrib["keySplines"].split(";")), 3)

    def test_no_motion_animation_when_static(self):
        svg = build_svg(scene(rect()))
        self.assertEqual(animations(groups(svg)[0],
                                    "animateTransform"), [])


class TextTests(unittest.TestCase):
    def test_text_anchor_size_and_bitmap_width(self):
        svg = build_svg(scene(text("HELLO")))
        el = groups(svg)[0].find(f"{NS}text")
        self.assertEqual(el.attrib["text-anchor"], "middle")
        self.assertEqual(el.attrib["font-size"], "32")
        self.assertEqual(el.attrib["dominant-baseline"], "hanging")
        tspan = el.find(f"{NS}tspan")
        self.assertEqual(tspan.text, "HELLO")
        # scale = round(32/7) = 5; width = (5*6 - 1) * 5
        self.assertEqual(tspan.attrib["textLength"], "145")

    def test_text_escaped_and_multiline(self):
        svg = build_svg(scene(text("A &amp; B\nSECOND")))
        tspans = groups(svg)[0].find(f"{NS}text").findall(f"{NS}tspan")
        self.assertEqual([t.text for t in tspans],
                         ["A & B", "SECOND"])
        self.assertEqual(tspans[1].attrib["dy"], "38.4")

    def test_align_left_and_right(self):
        for align, anchor in (("left", "start"), ("right", "end")):
            body = text(extra=f'data-align="{align}"')
            # helper already sets center; rebuild manually
            body = body.replace('data-align="center"',
                                f'data-align="{align}"')
            el = groups(build_svg(scene(body)))[0].find(f"{NS}text")
            self.assertEqual(el.attrib["text-anchor"], anchor)


class StaticTests(unittest.TestCase):
    def test_at_snapshot_positions_opacity_and_visibility(self):
        body = (rect(extra='data-x2="440"')
                + text(start=2, end=4))
        svg = build_svg(scene(body), at=1.0)
        gs = groups(svg)
        self.assertEqual(len(gs), 1)          # text not yet visible
        self.assertEqual(gs[0].attrib["opacity"], "1")
        shape = gs[0].find(f"{NS}rect")
        self.assertEqual(shape.attrib["x"], "140")  # quarter eased? no:
        # linear progress 1/4 of 400px from x=40
        self.assertNotIn("animate", svg)

    def test_at_fade_opacity(self):
        body = text(start=0, end=4, extra='data-fade="2"')
        gs = groups(build_svg(scene(body), at=1.0))
        self.assertEqual(gs[0].attrib["opacity"], "0.5")


class ValidationTests(unittest.TestCase):
    def test_bad_options(self):
        sc = scene(rect())
        for kwargs in ({"width": 15}, {"width": 3841},
                       {"width": 320.5}, {"width": True},
                       {"loop": -1}, {"loop": 65536}, {"loop": 1.5},
                       {"at": -0.1}, {"at": 4}, {"at": float("nan")},
                       {"at": 1, "loop": 1},
                       {"transparent": "yes"},
                       {"title": "   "}, {"title": "x" * 201},
                       {"title": 42}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(SvgError):
                    svg_plan(sc, **kwargs)

    def test_non_scene_rejected(self):
        with self.assertRaises(SvgError):
            build_svg("not a scene")

    def test_output_must_be_svg(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SvgError):
                export_svg(scene(rect()), Path(tmp) / "out.png")


class ExportTests(unittest.TestCase):
    def test_stdout_result_writes_nothing(self):
        result = export_svg(scene(rect()))
        self.assertIsNone(result.output)
        self.assertIsNone(result.size_bytes)
        self.assertTrue(result.animated)
        self.assertIn("<svg", result.content)

    def test_file_export_atomic_and_preserves_previous_on_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "scene.svg"
            result = export_svg(scene(rect()), out, loop=1)
            self.assertEqual(result.output, out)
            self.assertEqual(result.size_bytes, out.stat().st_size)
            root(out.read_text(encoding="utf-8"))
            before = out.read_text(encoding="utf-8")
            with self.assertRaises(SvgError):
                export_svg(scene(rect()), out, width=1)
            self.assertEqual(out.read_text(encoding="utf-8"), before)
            self.assertEqual(list(out.parent.glob("*.tmp")), [])

    def test_result_to_dict(self):
        result = export_svg(scene(rect()), at=0.5, transparent=True)
        data = result.to_dict()
        self.assertEqual(data["format"], "svg")
        self.assertFalse(data["animated"])
        self.assertEqual(data["at"], 0.5)
        self.assertTrue(data["transparent"])


class CliTests(unittest.TestCase):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_stdout_svg(self):
        code, out, _err = self.run_cli(["svg", str(HELLO)])
        self.assertEqual(code, 0)
        self.assertEqual(root(out).attrib["viewBox"], "0 0 640 360")
        self.assertIn("animateTransform", out)

    def test_file_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "hello.svg")
            code, stdout, _err = self.run_cli(
                ["svg", str(HELLO), "-o", out, "--width", "320",
                 "--loop", "2", "--json"])
            self.assertEqual(code, 0)
            data = json.loads(stdout)
            self.assertEqual((data["width"], data["height"]), (320, 180))
            self.assertEqual(data["loop"], 2)
            self.assertTrue(Path(out).is_file())

    def test_static_at_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "poster.svg")
            code, stdout, _err = self.run_cli(
                ["svg", str(HELLO), "-o", out, "--at", "1.5",
                 "--transparent"])
            self.assertEqual(code, 0)
            self.assertIn("static frame at 1.5s", stdout)
            self.assertNotIn("animate", Path(out).read_text())

    def test_json_needs_output(self):
        code, stdout, _err = self.run_cli(
            ["svg", str(HELLO), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout)["ok"])

    def test_refuses_to_overwrite_scene(self):
        code, _out, err = self.run_cli(
            ["svg", str(HELLO), "-o", str(HELLO)])
        self.assertEqual(code, 1)
        self.assertIn("overwrite the scene", err)

    def test_bad_width_json_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "hello.svg")
            code, stdout, _err = self.run_cli(
                ["svg", str(HELLO), "-o", out, "--width", "4",
                 "--json"])
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(stdout)["ok"])
            self.assertFalse(Path(out).exists())

    def test_version(self):
        self.assertEqual(__version__, "0.18.0")


if __name__ == "__main__":
    unittest.main()
