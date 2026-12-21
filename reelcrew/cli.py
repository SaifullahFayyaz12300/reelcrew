"""Command line: ``python3 -m reelcrew render|inspect|check scene.html``."""

from __future__ import annotations

import argparse
import json
import sys

from .check import CheckReport, Issue, check_scene
from .render import RenderError, render
from .scene import SceneError, load_scene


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

    args = parser.parse_args(argv)
    if args.command == "check":
        return _run_check(args.scene, args.json, args.strict)
    try:
        scene = load_scene(args.scene)
        if args.command == "inspect":
            print(json.dumps(scene.summary(), indent=2))
            return 0
        result = render(scene, args.output)
        print(f"wrote {result.output} "
              f"({result.width}x{result.height}, {result.fps} fps, "
              f"{result.frames} frames, {result.duration:g}s)")
        return 0
    except (SceneError, RenderError) as exc:
        print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
