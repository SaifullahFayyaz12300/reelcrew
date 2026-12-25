import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from reelcrew import __version__
from reelcrew.audio import (AudioError, AudioTrack, audio_filter,
                            audio_input_args, make_audio_track, parse_audio,
                            validate_audio)
from reelcrew.cli import main
from reelcrew.render import build_encode_command, render
from reelcrew.scene import parse_scene
from reelcrew.timeline import TimelineError, parse_timeline, render_timeline

TINY = ('<section class="scene" data-width="160" data-height="90" '
        'data-fps="10" data-duration="1" data-background="#000000">'
        '<div data-kind="rect" data-start="0" data-end="1" data-x="10" '
        'data-y="10" data-w="40" data-h="20" data-color="#ff0000"></div>'
        '</section>')


def tone(path, seconds=0.3, freq=440):
    """Generate a real sine tone file with ffmpeg (test fixture)."""
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}",
         str(path)], check=True)
    return path


def probe_streams(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_type,codec_name", "-show_entries",
         "format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, check=True).stdout
    return json.loads(out)


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "music.wav"
        self.file.write_bytes(b"not really audio, but non-empty")

    def test_valid_track_passes_unchanged(self):
        track = AudioTrack(self.file, volume=0.5, fade_in=0.2,
                           fade_out=0.3, loop=True)
        self.assertIs(validate_audio(track, 1.0), track)

    def test_missing_and_empty_files(self):
        with self.assertRaisesRegex(AudioError, "not found"):
            validate_audio(AudioTrack(Path(self.tmp.name) / "nope.mp3"), 1.0)
        empty = Path(self.tmp.name) / "empty.mp3"
        empty.touch()
        with self.assertRaisesRegex(AudioError, "empty"):
            validate_audio(AudioTrack(empty), 1.0)

    def test_volume_range(self):
        for bad in (-0.1, 2.1, float("nan"), True, "loud"):
            with self.assertRaisesRegex(AudioError, "volume"):
                validate_audio(AudioTrack(self.file, volume=bad), 1.0)
        validate_audio(AudioTrack(self.file, volume=0), 1.0)
        validate_audio(AudioTrack(self.file, volume=2), 1.0)

    def test_fades(self):
        with self.assertRaisesRegex(AudioError, "fade-in"):
            validate_audio(AudioTrack(self.file, fade_in=-1), 1.0)
        with self.assertRaisesRegex(AudioError, "fade-out"):
            validate_audio(AudioTrack(self.file, fade_out=-0.5), 1.0)
        with self.assertRaisesRegex(AudioError, "longer than the film"):
            validate_audio(
                AudioTrack(self.file, fade_in=0.6, fade_out=0.6), 1.0)
        # Exactly the film length is allowed.
        validate_audio(AudioTrack(self.file, fade_in=0.5, fade_out=0.5), 1.0)

    def test_modifiers_without_audio_are_an_error(self):
        self.assertIsNone(make_audio_track())
        for kwargs in ({"volume": 0.5}, {"fade_in": 1}, {"fade_out": 1},
                       {"loop": True}):
            with self.assertRaisesRegex(AudioError, "without --audio"):
                make_audio_track(**kwargs)
        track = make_audio_track("x.mp3", volume=0.5, loop=True)
        self.assertEqual((track.volume, track.fade_in, track.loop),
                         (0.5, 0.0, True))

    def test_parse_audio_json(self):
        track = parse_audio({"file": "music.wav", "volume": 0.8,
                             "fade_out": 0.25, "loop": True},
                            base_dir=self.tmp.name)
        self.assertEqual(track.path, self.file)
        self.assertEqual((track.volume, track.fade_out, track.loop),
                         (0.8, 0.25, True))
        for bad, pattern in (
                ({"volume": 1}, 'missing required "file"'),
                ({"file": "music.wav", "tempo": 2}, "unknown key"),
                ({"file": "music.wav", "loop": "yes"}, "true or false"),
                ({"file": "gone.mp3"}, "not found"),
                ("music.wav", "must be an object")):
            with self.assertRaisesRegex(AudioError, pattern):
                parse_audio(bad, base_dir=self.tmp.name)


class CommandBuilderTests(unittest.TestCase):
    def test_filter_trims_pads_volume_and_fades(self):
        track = AudioTrack("music.mp3", volume=0.5, fade_in=0.2,
                           fade_out=0.4)
        self.assertEqual(
            audio_filter(track, 2.0),
            "atrim=0:2,asetpts=PTS-STARTPTS,apad=whole_dur=2,"
            "volume=0.5,afade=t=in:st=0:d=0.2,afade=t=out:st=1.6:d=0.4")

    def test_filter_omits_zero_fades(self):
        self.assertNotIn("afade", audio_filter(AudioTrack("m.mp3"), 3.0))

    def test_input_args_loop_is_an_input_option(self):
        self.assertEqual(audio_input_args(AudioTrack("m.mp3")),
                         ["-i", "m.mp3"])
        self.assertEqual(
            audio_input_args(AudioTrack("m.mp3", loop=True)),
            ["-stream_loop", "-1", "-i", "m.mp3"])

    def test_command_without_audio_is_silent(self):
        cmd = build_encode_command("ffmpeg", 160, 90, 10, "out.mp4")
        self.assertIn("-an", cmd)
        self.assertNotIn("aac", cmd)

    def test_command_with_audio_maps_and_encodes_aac(self):
        track = AudioTrack("music.mp3", volume=1.5, loop=True)
        cmd = build_encode_command("ffmpeg", 160, 90, 10, "out.mp4",
                                   audio=track, duration=2.5)
        self.assertNotIn("-an", cmd)
        # Loop flag sits before the audio input, after the video input.
        self.assertLess(cmd.index("-stream_loop"), cmd.index("music.mp3"))
        self.assertEqual(cmd[cmd.index("-map") + 1], "0:v:0")
        self.assertIn("1:a:0", cmd)
        self.assertEqual(cmd[cmd.index("-c:a") + 1], "aac")
        self.assertEqual(cmd[cmd.index("-t") + 1], "2.5")
        self.assertIn("volume=1.5", cmd[cmd.index("-af") + 1])


class TimelineAudioTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        (self.dir / "a.html").write_text(TINY)
        (self.dir / "music.wav").write_bytes(b"x" * 64)

    def test_timeline_json_audio_resolves_relative(self):
        timeline = parse_timeline(
            {"scenes": ["a.html"],
             "audio": {"file": "music.wav", "volume": 0.7}},
            base_dir=self.dir)
        self.assertEqual(timeline.audio.path, self.dir / "music.wav")
        self.assertEqual(timeline.summary()["audio"]["volume"], 0.7)

    def test_timeline_audio_errors_are_timeline_errors(self):
        with self.assertRaisesRegex(TimelineError, "not found"):
            parse_timeline({"scenes": ["a.html"],
                            "audio": {"file": "gone.mp3"}},
                           base_dir=self.dir)
        with self.assertRaisesRegex(TimelineError, "longer than the film"):
            parse_timeline({"scenes": ["a.html"],
                            "audio": {"file": "music.wav",
                                      "fade_in": 0.8, "fade_out": 0.8}},
                           base_dir=self.dir)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "ffmpeg/ffprobe not installed")
class RealRenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.scene = parse_scene(TINY)  # 1 second, 10 fps

    def test_short_tone_is_padded_to_film_duration(self):
        track = AudioTrack(tone(self.dir / "tone.wav", 0.3),
                           volume=0.8, fade_in=0.1, fade_out=0.2)
        out = self.dir / "film.mp4"
        result = render(self.scene, out, audio=track)
        self.assertEqual(result.audio, track)
        info = probe_streams(out)
        kinds = {(s["codec_type"], s["codec_name"])
                 for s in info["streams"]}
        self.assertIn(("video", "h264"), kinds)
        self.assertIn(("audio", "aac"), kinds)
        self.assertAlmostEqual(float(info["format"]["duration"]), 1.0,
                               delta=0.15)

    def test_looped_tone_fills_the_whole_film(self):
        track = AudioTrack(tone(self.dir / "tone.wav", 0.3), loop=True)
        out = self.dir / "looped.mp4"
        render(self.scene, out, audio=track)
        # Mean volume of the last 0.4s: tone still playing, not silence.
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-ss", "0.6", "-i", str(out),
             "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True, text=True)
        mean = [line for line in proc.stderr.splitlines()
                if "mean_volume" in line][0]
        self.assertNotIn("-inf", mean)
        self.assertGreater(float(mean.split(":")[1].split("dB")[0]), -40)

    def test_long_tone_is_trimmed_to_film_duration(self):
        track = AudioTrack(tone(self.dir / "long.wav", 3.0))
        out = self.dir / "trimmed.mp4"
        render(self.scene, out, audio=track)
        info = probe_streams(out)
        self.assertAlmostEqual(float(info["format"]["duration"]), 1.0,
                               delta=0.15)

    def test_timeline_render_with_json_audio_and_cli_override(self):
        (self.dir / "a.html").write_text(TINY)
        tone(self.dir / "music.wav", 0.3)
        timeline_file = self.dir / "timeline.json"
        timeline_file.write_text(json.dumps(
            {"scenes": ["a.html", "a.html"],
             "audio": {"file": "music.wav", "loop": True,
                       "fade_out": 0.5}}))
        out = self.dir / "timeline.mp4"
        result = render_timeline(timeline_file, out)
        self.assertTrue(result.audio.loop)
        info = probe_streams(out)
        self.assertIn("aac", {s["codec_name"] for s in info["streams"]})
        self.assertAlmostEqual(float(info["format"]["duration"]), 2.0,
                               delta=0.15)
        # CLI-style override replaces the JSON track.
        override = AudioTrack(self.dir / "music.wav", volume=0.5)
        result = render_timeline(timeline_file, out, audio=override)
        self.assertEqual(result.audio.volume, 0.5)
        self.assertFalse(result.audio.loop)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        (self.dir / "a.html").write_text(TINY)

    def test_invalid_audio_writes_no_output(self):
        out = self.dir / "film.mp4"
        code = main(["render", str(self.dir / "a.html"), "-o", str(out),
                     "--audio", str(self.dir / "gone.mp3")])
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())
        code = main(["render", str(self.dir / "a.html"), "-o", str(out),
                     "--audio-volume", "0.5"])
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_cli_render_and_timeline_with_audio(self):
        tone(self.dir / "tone.wav", 0.3)
        out = self.dir / "film.mp4"
        code = main(["render", str(self.dir / "a.html"), "-o", str(out),
                     "--audio", str(self.dir / "tone.wav"),
                     "--audio-volume", "0.8", "--audio-fade-out", "0.2",
                     "--audio-loop"])
        self.assertEqual(code, 0)
        self.assertGreater(out.stat().st_size, 0)
        timeline_file = self.dir / "timeline.json"
        timeline_file.write_text(json.dumps({"scenes": ["a.html"]}))
        out2 = self.dir / "timeline.mp4"
        code = main(["timeline", str(timeline_file), "-o", str(out2),
                     "--audio", str(self.dir / "tone.wav")])
        self.assertEqual(code, 0)
        self.assertGreater(out2.stat().st_size, 0)

    def test_version_bumped(self):
        self.assertEqual(__version__, "0.14.0")


if __name__ == "__main__":
    unittest.main()
