"""Command line: ``python3 -m reelcrew render|inspect|check|storyboard``."""

from __future__ import annotations

import argparse
import json
import sys

from .check import CheckReport, Issue, check_scene
from .render import RenderError, render
from .scene import SceneError, load_scene
from .storyboard import StoryboardError, storyboard


def _run_check(path: str, as_json: bool, strict: bool) -> int:
    try:
        report = check_scene(load_scene(path))
    except SceneError as exc:
        # A scene that does not parse is one error issue, not a crash, so
        # --json consumers always get the same report shape.
        report = CheckReport(
            issues=[Issue("error", "invalid-scene", str(exc))])
    if as_json:
        print(json.dumps(report.to_dict(strict=strict), indent=2))
    else:
        for issue in report.issues:
            print(issue)
        if report.issues:
            print(f"check: {len(report.errors)} error(s), "
                  f"{len(report.warnings)} warning(s) in {path}")
        else:
            print(f"check: ok, no issues in {path}")
    return report.exit_code(strict=strict)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="reelcrew",
        description="Render a small HTML scene file to MP4.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_render = sub.add_parser("render", help="render a scene to MP4")
    p_render.add_argument("scene", help="scene .html file")
    p_render.add_argument("-o", "--output", required=True, help="output .mp4")

    p_inspect = sub.add_parser("inspect", help="print a scene summary as JSON")
    p_inspect.add_argument("scene", help="scene .html file")

    p_check = sub.add_parser(
        "check",
        help="validate a scene and warn about likely mistakes "
             "(blank gaps, off-canvas or invisible elements, unsupported "
             "text characters, long static holds, duplicated text); "
             "exit 0 = no errors, 1 = errors found "
             "(with --strict, warnings also exit 1)")
    p_check.add_argument("scene", help="scene .html file")
    p_check.add_argument("--json", action="store_true",
                         help="print the report as JSON")
    p_check.add_argument("--strict", action="store_true",
                         help="treat warnings as failures (exit 1)")

    p_story = sub.add_parser(
        "storyboard",
        help="export a storyboard contact sheet (PNG grid of evenly "
             "spaced frames with timestamp labels; no ffmpeg needed)")
    p_story.add_argument("scene", help="scene .html file")
    p_story.add_argument("-o", "--output", required=True,
                         help="output .png")
    p_story.add_argument("--frames", type=int, default=6,
                         help="frames to sample (default 6)")
    p_story.add_argument("--columns", type=int, default=3,
                         help="grid columns (default 3)")
    p_story.add_argument("--thumb-width", type=int, default=320,
                         help="thumbnail width in pixels (default 320; "
                              "never upscales past the scene width)")

    args = parser.parse_args(argv)
    if args.command == "check":
        return _run_check(args.scene, args.json, args.strict)
    try:
        scene = load_scene(args.scene)
        if args.command == "inspect":
            print(json.dumps(scene.summary(), indent=2))
            return 0
        if args.command == "storyboard":
            sheet = storyboard(scene, args.output, frames=args.frames,
                               columns=args.columns,
                               thumb_width=args.thumb_width)
            times = ", ".join(f"{t:g}s" for t in sheet.times)
            print(f"wrote {sheet.output} "
                  f"({sheet.width}x{sheet.height} PNG, {sheet.frames} "
                  f"frames, {sheet.columns}x{sheet.rows} grid, "
                  f"thumbs {sheet.thumb_width}x{sheet.thumb_height}; "
                  f"sampled at {times})")
            return 0
        result = render(scene, args.output)
        print(f"wrote {result.output} "
              f"({result.width}x{result.height}, {result.fps} fps, "
              f"{result.frames} frames, {result.duration:g}s)")
        return 0
    except (SceneError, RenderError, StoryboardError) as exc:
        print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
