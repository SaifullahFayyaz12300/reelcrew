import json

import pytest

from reelcrew import (PaletteError, build_palette, contrast_ratio,
                      export_palette, format_palette, parse_scene)
from reelcrew.cli import main

SCENE = """<section class="scene" data-width="640" data-height="360"
 data-fps="24" data-duration="4" data-background="#10131a">
 <div data-kind="rect" data-start="0" data-end="4" data-x="0" data-y="300"
  data-w="640" data-h="8" data-color="#f2c14e"></div>
 <h1 data-kind="text" data-start="0" data-end="2" data-x="320" data-y="100"
  data-color="#ffffff">HELLO</h1>
 <h1 data-kind="text" data-start="2" data-end="4" data-x="320" data-y="100"
  data-color="#222222">DARK</h1>
 <div data-kind="circle" data-start="0" data-end="4" data-x="10" data-y="10"
  data-r="5" data-color="#ff0000" data-opacity="0"></div>
 <div data-kind="circle" data-start="0" data-end="2" data-x="10" data-y="10"
  data-r="5" data-color="#fff" data-opacity="0.5"></div>
</section>"""


def test_background_first_then_screen_time():
    result = build_palette(parse_scene(SCENE))
    assert [e.hex for e in result.entries] == [
        "#10131a", "#f2c14e", "#ffffff", "#222222"]
    white = result.entries[2]
    assert white.roles == ["text", "shape"] and white.elements == 2
    assert white.screen_seconds == pytest.approx(3.0)
    assert result.skipped_invisible == 1


def test_contrast_black_white_is_21():
    assert contrast_ratio((0, 0, 0), (255, 255, 255)) == pytest.approx(21.0)
    result = build_palette(parse_scene(SCENE))
    assert [e.hex for e in result.low_contrast_text] == ["#222222"]


def test_formats():
    result = build_palette(parse_scene(SCENE))
    text = format_palette(result, "text")
    assert "LOW CONTRAST TEXT" in text and "#f2c14e" in text
    payload = json.loads(format_palette(result, "json"))
    assert payload["background"] == "#10131a"
    assert payload["low_contrast_text"] == ["#222222"]
    assert payload["colors"][1]["contrast_vs_background"] > 1
    css = format_palette(result, "css")
    assert "--reelcrew-background: #10131a;" in css
    assert "--reelcrew-2: #f2c14e;" in css
    with pytest.raises(PaletteError):
        format_palette(result, "yaml")


def test_export_atomic_and_cli(tmp_path, capsys):
    scene = tmp_path / "scene.html"
    scene.write_text(SCENE)
    out = tmp_path / "palette.css"
    out.write_text("old")
    result = export_palette(parse_scene(SCENE), str(out), format="css")
    assert result.output == str(out) and "reelcrew-background" in out.read_text()
    assert main(["palette", str(scene), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert main(["palette", str(scene), "-o", str(scene)]) == 1
    assert scene.read_text() == SCENE
    with pytest.raises(PaletteError):
        export_palette(parse_scene(SCENE), str(tmp_path / "no" / "x.css"))
