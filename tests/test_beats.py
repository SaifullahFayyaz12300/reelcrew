import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from reelcrew import __version__
from reelcrew.beats import (BeatError, Handoff, beat_frame, beat_plan,
                            beat_time, frame_for_time, hero_landing,
                            parse_handoff, plan_beats, settle_frames,
                            validate_handoffs)
from reelcrew.cli import main
from reelcrew.timeline import TimelineError, parse_timeline


class BeatMathTests(unittest.TestCase):
    def test_beat_time_with_offset_and_fractional_beats(self):
        self.assertEqual(beat_time(0, 120), 0.0)
        self.assertEqual(beat_time(4, 120), 2.0)
        self.assertAlmostEqual(beat_time(2.5, 120, offset=0.1), 1.35)
        self.assertAlmostEqual(beat_time(1, 90, offset=0.25), 0.25 + 2 / 3)

    def test_frame_for_time_rounds_half_up_once(self):
        self.assertEqual(frame_for_time(0, 24), 0)
        self.assertEqual(frame_for_time(1.0, 24), 24)
        # Exactly half a frame rounds up, never banker's rounding.
        self.assertEqual(frame_for_time(0.5 / 24, 24), 1)
        self.assertEqual(frame_for_time(2.5 / 24, 24), 3)
        self.assertEqual(frame_for_time(0.49 / 24, 24), 0)

    def test_beat_frame_rounds_from_absolute_time_not_accumulated(self):
        # 100 BPM at 24 fps = 14.4 frames per beat.  Accumulating a
        # rounded 14-frame step would put beat 10 on frame 140; the
        # absolute-time rule keeps it on the true frame 144.
        self.assertEqual(beat_frame(1, 100, 24), 14)
        self.assertEqual(beat_frame(10, 100, 24), 144)
        self.assertEqual(beat_frame(100, 100, 24), 1440)
        landings = plan_beats(6.0, 100, 24)
        self.assertEqual([landing.frame for landing in landings],
                         [0, 14, 29, 43, 58, 72, 86, 101, 115, 130, 144])

    def test_every_landing_is_within_half_a_frame(self):
        for landing in plan_beats(30.0, 127, 24, offset=0.13):
            self.assertLessEqual(abs(landing.error_ms), 1000 / 48 + 1e-9)
            self.assertEqual(landing.frame,
                             beat_frame(landing.beat, 127, 24, offset=0.13))

    def test_offset_shifts_the_whole_grid(self):
        self.assertEqual(beat_frame(0, 120, 24, offset=0.5), 12)
        landings = plan_beats(2.0, 120, 24, offset=0.5)
        self.assertEqual([landing.time for landing in landings],
                         [0.5, 1.0, 1.5, 2.0])
        self.assertEqual([landing.frame for landing in landings],
                         [12, 24, 36, 48])

    def test_plan_beats_every_and_first_beat(self):
        bars = plan_beats(8.0, 120, 24, every=4)
        self.assertEqual([landing.beat for landing in bars], [0, 4, 8, 12, 16])
        eighths = plan_beats(1.0, 120, 24, every=0.5)
        self.assertEqual([landing.beat for landing in eighths],
                         [0, 0.5, 1.0, 1.5, 2.0])
        later = plan_beats(2.0, 120, 24, first_beat=2)
        self.assertEqual([landing.beat for landing in later], [2, 3, 4])
        self.assertIs(beat_plan, plan_beats)

    def test_plan_beats_stops_at_duration_and_can_be_empty(self):
        self.assertEqual(plan_beats(0.4, 120, 24, offset=0.5), [])
        landings = plan_beats(1.99, 120, 24)
        self.assertEqual([landing.beat for landing in landings],
                         [0, 1, 2, 3])

    def test_invalid_beat_inputs_are_plain_errors(self):
        for call in (
                lambda: beat_time(-1, 120),
                lambda: beat_time(0, 0),
                lambda: beat_time(0, -120),
                lambda: beat_time(0, 120, offset=-0.1),
                lambda: beat_time(0, "fast"),
                lambda: beat_time(0, float("inf")),
                lambda: frame_for_time(-1, 24),
                lambda: frame_for_time(1, 0),
                lambda: plan_beats(0, 120, 24),
                lambda: plan_beats(4, 120, 24, every=0),
                lambda: plan_beats(4, 120, 24, first_beat=-1),
                lambda: settle_frames(-0.1, 24),
        ):
            with self.assertRaises(BeatError):
                call()


class SettleBudgetTests(unittest.TestCase):
    def test_settle_frames_rounds_up(self):
        self.assertEqual(settle_frames(0, 24), 0)
        self.assertEqual(settle_frames(0.25, 24), 6)   # exact, not 7
        self.assertEqual(settle_frames(0.1, 24), 3)    # 2.4 -> 3
        self.assertEqual(settle_frames(0.5, 30), 15)
        self.assertEqual(settle_frames(0.001, 24), 1)

    def test_plan_budgets_motion_end_before_each_landing(self):
        landings = plan_beats(2.0, 120, 24, settle=0.25)
        self.assertEqual([landing.frame for landing in landings],
                         [0, 12, 24, 36, 48])
        self.assertEqual([landing.motion_end_frame for landing in landings],
                         [-6, 6, 18, 30, 42])
        # Beat 0 cannot settle before the film starts; the rest fit.
        self.assertEqual([landing.settle_fits for landing in landings],
                         [False, True, True, True, True])

    def test_settle_longer_than_the_beat_gap_does_not_fit(self):
        # 240 BPM at 24 fps: beats 6 frames apart, settle needs 12.
        landings = plan_beats(1.0, 240, 24, settle=0.5)
        self.assertTrue(all(not landing.settle_fits
                            for landing in landings[1:]))

    def test_hero_landing_feasible_and_shortfall(self):
        hero = hero_landing(8, 120, 24, settle=0.25)
        self.assertEqual(hero.time, 4.0)
        self.assertEqual(hero.arrival_frame, 96)
        self.assertEqual(hero.settle_frames, 6)
        self.assertEqual(hero.motion_end_frame, 90)
        self.assertTrue(hero.feasible)
        self.assertEqual(hero.shortfall_frames, 0)

        tight = hero_landing(8, 120, 24, settle=0.25, earliest_frame=92)
        self.assertFalse(tight.feasible)
        self.assertEqual(tight.shortfall_frames, 2)
        self.assertEqual(tight.to_dict()["arrival_frame"], 96)

    def test_hero_landing_rejects_bad_earliest_frame(self):
        with self.assertRaises(BeatError):
            hero_landing(8, 120, 24, earliest_frame=-1)
        with self.assertRaises(BeatError):
            hero_landing(8, 120, 24, earliest_frame=1.5)


class HandoffTests(unittest.TestCase):
    def test_matching_handoff_is_ok(self):
        report = validate_handoffs([
            {"name": "scene 1 -> scene 2",
             "exit": {"x": 620, "y": 180, "scale": 1},
             "arrival": {"x": 620, "y": 180, "scale": 1}},
        ])
        self.assertTrue(report.ok)
        self.assertEqual(report.handoffs, 1)
        self.assertEqual(report.to_dict()["issues"], [])

    def test_mismatch_reports_both_values_and_difference(self):
        report = validate_handoffs([
            Handoff("join", exit={"x": 620, "speed": 12},
                    arrival={"x": 600, "speed": 12}),
        ])
        self.assertFalse(report.ok)
        self.assertEqual(len(report.issues), 1)
        issue = report.issues[0]
        self.assertEqual((issue.key, issue.kind), ("x", "mismatch"))
        self.assertEqual(issue.difference, 20)
        self.assertIn("exits at 620 but arrives at 600", str(issue))

    def test_tolerance_boundary(self):
        handoff = {"exit": {"x": 100.0}, "arrival": {"x": 100.5}}
        self.assertTrue(validate_handoffs([handoff], tolerance=0.5).ok)
        self.assertFalse(validate_handoffs([handoff], tolerance=0.49).ok)
        with self.assertRaises(BeatError):
            validate_handoffs([handoff], tolerance=-1)

    def test_one_sided_values_are_reported_both_ways(self):
        report = validate_handoffs([
            {"name": "join", "exit": {"x": 1, "rotation": 45},
             "arrival": {"x": 1, "opacity": 0.5}},
        ])
        kinds = {(issue.key, issue.kind) for issue in report.issues}
        self.assertEqual(kinds, {("rotation", "missing-arrival"),
                                 ("opacity", "missing-exit")})

    def test_all_joins_checked_and_single_dict_accepted(self):
        report = validate_handoffs({"exit": {"x": 1}, "arrival": {"x": 2}})
        self.assertEqual(report.handoffs, 1)
        report = validate_handoffs([
            {"exit": {"x": 1}, "arrival": {"x": 1}},
            {"exit": {"x": 1}, "arrival": {"x": 9}},
            {"exit": {"y": 1}, "arrival": {}},
        ])
        self.assertEqual(report.handoffs, 3)
        self.assertEqual(len(report.issues), 2)
        self.assertEqual(report.issues[0].handoff, "handoff 2")

    def test_malformed_handoffs_raise_plain_errors(self):
        for bad in (
                [{"exit": {"x": "left"}, "arrival": {"x": 1}}],
                [{"exit": {"x": True}, "arrival": {"x": 1}}],
                [{"exit": {"x": float("nan")}, "arrival": {"x": 1}}],
                [{"exit": [1, 2], "arrival": {"x": 1}}],
                [{"middle": {"x": 1}}],
                ["not a handoff"],
        ):
            with self.assertRaises(BeatError):
                validate_handoffs(bad)
        parsed = parse_handoff({"exit": {"x": 1}})
        self.assertEqual(parsed.name, "handoff 1")
        self.assertEqual(parsed.arrival, {})


def scene_html(color="#ff0000"):
    return ('<section class="scene" data-width="160" data-height="90" '
            'data-fps="10" data-duration="1" data-background="#000000">'
            f'<div data-kind="rect" data-start="0" data-end="1" '
            f'data-x="0" data-y="0" data-w="160" data-h="90" '
            f'data-color="{color}"></div></section>')


class TimelineHandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "a.html").write_text(scene_html("#ff0000"))
        (self.dir / "b.html").write_text(scene_html("#0000ff"))
        (self.dir / "c.html").write_text(scene_html("#00ff00"))

    def tearDown(self):
        self.tmp.cleanup()

    def parse(self, data):
        return parse_timeline(data, base_dir=self.dir)

    def test_matching_exit_arrival_join_passes(self):
        timeline = self.parse({"scenes": [
            {"file": "a.html", "exit": {"x": 620, "scale": 1}},
            {"file": "b.html", "arrival": {"x": 620, "scale": 1}},
        ]})
        report = timeline.handoff_report()
        self.assertTrue(report.ok)
        self.assertEqual(report.handoffs, 1)
        self.assertEqual(timeline.handoffs()[0].name, "scene 1 -> scene 2")
        self.assertTrue(timeline.summary()["handoffs"]["ok"])

    def test_mismatched_join_fails_before_rendering(self):
        with self.assertRaisesRegex(TimelineError,
                                    "scene 1 -> scene 2: x exits at 620 "
                                    "but arrives at 600"):
            self.parse({"scenes": [
                {"file": "a.html", "exit": {"x": 620}},
                {"file": "b.html", "arrival": {"x": 600}},
            ]})

    def test_one_sided_declaration_fails_and_names_the_side(self):
        with self.assertRaisesRegex(TimelineError, "no arrival value"):
            self.parse({"scenes": [
                {"file": "a.html", "exit": {"x": 620}},
                "b.html",
            ]})
        with self.assertRaisesRegex(TimelineError, "no exit value"):
            self.parse({"scenes": [
                "a.html",
                {"file": "b.html", "arrival": {"x": 620}},
            ]})

    def test_undeclared_joins_are_not_checked(self):
        timeline = self.parse(["a.html", "b.html", "c.html"])
        self.assertEqual(timeline.handoffs(), [])
        self.assertTrue(timeline.handoff_report().ok)

    def test_only_declared_joins_among_many_are_checked(self):
        timeline = self.parse({"scenes": [
            "a.html",
            {"file": "b.html", "exit": {"x": 10}},
            {"file": "c.html", "arrival": {"x": 10}},
        ]})
        self.assertEqual([h.name for h in timeline.handoffs()],
                         ["scene 2 -> scene 3"])

    def test_handoff_tolerance_from_timeline(self):
        data = {"handoff_tolerance": 0.5, "scenes": [
            {"file": "a.html", "exit": {"x": 100}},
            {"file": "b.html", "arrival": {"x": 100.4}},
        ]}
        self.assertTrue(self.parse(data).handoff_report().ok)
        data["handoff_tolerance"] = 0.1
        with self.assertRaisesRegex(TimelineError, "handoff mismatch"):
            self.parse(data)
        data["handoff_tolerance"] = -1
        with self.assertRaisesRegex(TimelineError, "handoff_tolerance"):
            self.parse(data)

    def test_bad_state_values_are_plain_errors(self):
        for entry in ({"file": "a.html", "exit": {"x": "left"}},
                      {"file": "a.html", "exit": {}},
                      {"file": "a.html", "exit": [1]},
                      {"file": "a.html", "arrival": {"": 1}}):
            with self.assertRaises(TimelineError):
                self.parse({"scenes": [entry, "b.html"]})


class BeatsCliTests(unittest.TestCase):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_beats_text_output(self):
        code, out, _ = self.run_cli(
            ["beats", "--bpm", "120", "--duration", "2", "--fps", "24",
             "--settle", "0.25"])
        self.assertEqual(code, 0)
        self.assertIn("beat 4 at 2.000s -> frame 48", out)
        self.assertIn("motion ends by frame 42 (6-frame settle)", out)
        self.assertIn("DOES NOT FIT", out)  # beat 0 cannot settle
        self.assertIn("beats: 5 landing(s)", out)

    def test_beats_json_output(self):
        code, out, _ = self.run_cli(
            ["beats", "--bpm", "100", "--duration", "6", "--fps", "24",
             "--offset", "0", "--json"])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["bpm"], 100)
        self.assertEqual(data["landings"][-1]["frame"], 144)
        self.assertEqual(data["landings"][1]["beat"], 1)

    def test_beats_invalid_input_exits_1(self):
        code, _, err = self.run_cli(
            ["beats", "--bpm", "0", "--duration", "2"])
        self.assertEqual(code, 1)
        self.assertIn("bpm must be > 0", err)

    def test_version_still_0_3_0(self):
        self.assertEqual(__version__, "0.18.0")


if __name__ == "__main__":
    unittest.main()
