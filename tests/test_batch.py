import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from reelcrew import (__version__, load_batch, parse_batch, render_batch)
from reelcrew.batch import BatchError
from reelcrew.cli import main
from reelcrew.render import RenderError


def scene_html(color="#ff0000", width=64, height=36, fps=10, duration=1):
    return (f'<section class="scene" data-width="{width}" '
            f'data-height="{height}" data-fps="{fps}" '
            f'data-duration="{duration}" data-background="#000000">'
            f'<div data-kind="rect" data-start="0" data-end="{duration}" '
            f'data-x="0" data-y="0" data-w="{width}" data-h="{height}" '
            f'data-color="{color}"></div></section>')


class BatchTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "red.html").write_text(scene_html("#ff0000"))
        (self.dir / "blue.html").write_text(scene_html("#0000ff"))
        (self.dir / "tone.wav").write_bytes(b"not really audio, but "
                                           b"non-empty for parsing")
        (self.dir / "subs.srt").write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nHELLO\n")

    def tearDown(self):
        self.tmp.cleanup()

    def parse(self, data):
        return parse_batch(data, base_dir=self.dir)

    def manifest(self, data, name="batch.json"):
        path = self.dir / name
        path.write_text(json.dumps(data))
        return path


class ParseTests(BatchTestCase):
    def test_defaults_and_per_job_overrides(self):
        batch = self.parse({
            "defaults": {"fps": 5, "width": 32},
            "jobs": [
                {"name": "intro", "scene": "red.html",
                 "output": "out/intro.mp4"},
                {"scene": "blue.html", "output": "out/main.mp4",
                 "fps": 20, "width": 128, "duration": 2},
            ]})
        intro, main_job = batch.jobs
        # Defaults applied: 1s at 5 fps, 64x36 scaled to 32x18.
        self.assertEqual((intro.fps, intro.width, intro.height,
                          intro.frames, intro.duration),
                         (5, 32, 18, 5, 1.0))
        self.assertEqual(intro.label, 'job 1 ("intro")')
        # Overrides win; duration time-scales the 1s scene to 2s.
        self.assertEqual((main_job.fps, main_job.width,
                          main_job.height, main_job.frames,
                          main_job.duration),
                         (20, 128, 72, 40, 2.0))
        self.assertEqual(batch.total_frames, 45)
        self.assertEqual(batch.total_duration, 3.0)
        summary = batch.summary()
        self.assertEqual(summary["totals"],
                         {"jobs": 2, "frames": 45, "duration": 3.0})
        self.assertEqual(summary["jobs"][0]["name"], "intro")

    def test_bare_list_and_scene_defaults(self):
        batch = self.parse([{"scene": "red.html", "output": "a.mp4"}])
        job = batch.jobs[0]
        self.assertEqual((job.fps, job.width, job.height, job.frames),
                         (10, 64, 36, 10))
        self.assertIsNone(job.name)
        self.assertIsNone(job.audio)
        self.assertIsNone(job.captions)

    def test_paths_resolve_relative_to_the_manifest(self):
        project = self.dir / "project"
        project.mkdir()
        (project / "red.html").write_text(scene_html())
        path = project / "batch.json"
        path.write_text(json.dumps({"jobs": [
            {"scene": "red.html", "output": "films/a.mp4"}]}))
        batch = load_batch(path)
        self.assertEqual(batch.jobs[0].scene_path,
                         project / "red.html")
        self.assertEqual(batch.jobs[0].output,
                         project / "films" / "a.mp4")
        self.assertEqual(batch.path, path)

    def test_audio_and_captions_string_object_and_merge(self):
        batch = self.parse({
            "defaults": {"audio": {"volume": 0.5, "fade_out": 0.2},
                         "captions": "subs.srt"},
            "jobs": [
                {"scene": "red.html", "output": "a.mp4",
                 "audio": {"file": "tone.wav"}},
                {"scene": "blue.html", "output": "b.mp4",
                 "audio": "tone.wav",
                 "captions": {"file": "subs.srt",
                              "position": "top"}},
                {"scene": "red.html", "output": "c.mp4",
                 "audio": None, "captions": None},
            ]})
        merged, plain, off = batch.jobs
        # Default audio object merges key by key with the job's file.
        self.assertEqual(merged.audio.path, self.dir / "tone.wav")
        self.assertEqual((merged.audio.volume, merged.audio.fade_out),
                         (0.5, 0.2))
        self.assertIsNotNone(merged.captions)  # default string form
        self.assertEqual(plain.audio.volume, 1.0)
        self.assertEqual(plain.captions.position, "top")
        # null turns a default track off for that job.
        self.assertIsNone(off.audio)
        self.assertIsNone(off.captions)

    def test_width_height_rounded_to_even(self):
        # 64x36 at width 34 -> height 19.125 -> 20 (even for yuv420p).
        batch = self.parse([{"scene": "red.html", "output": "a.mp4",
                             "width": 34}])
        self.assertEqual((batch.jobs[0].width, batch.jobs[0].height),
                         (34, 20))


class ValidationTests(BatchTestCase):
    def assert_batch_error(self, data, *needles):
        with self.assertRaises(BatchError) as caught:
            self.parse(data)
        message = str(caught.exception)
        for needle in needles:
            self.assertIn(needle, message)
        return message

    def test_manifest_shape_errors(self):
        self.assert_batch_error("nope", "must be a JSON object")
        self.assert_batch_error({}, 'missing required "jobs"')
        self.assert_batch_error({"jobs": []}, '"jobs" is empty')
        self.assert_batch_error({"jobs": {}}, '"jobs" must be a list')
        self.assert_batch_error({"jobs": [], "bogus": 1},
                                "unknown key(s) bogus")
        self.assert_batch_error(
            {"defaults": {"scene": "red.html"},
             "jobs": [{"scene": "red.html", "output": "a.mp4"}]},
            '"defaults": unknown key(s) scene')
        self.assert_batch_error({"defaults": 3, "jobs": [{}]},
                                '"defaults" must be an object')
        too_many = [{"scene": "red.html", "output": f"{i}.mp4"}
                    for i in range(257)]
        self.assert_batch_error({"jobs": too_many}, "at most 256")

    def test_job_shape_and_option_errors(self):
        self.assert_batch_error(["red.html"], "job 1: entry must be")
        self.assert_batch_error([{"output": "a.mp4"}],
                                'job 1: missing required "scene"')
        self.assert_batch_error([{"scene": "red.html"}],
                                'job 1: missing required "output"')
        self.assert_batch_error(
            [{"scene": "red.html", "output": "a.mp4", "bogus": 1}],
            "unknown key(s) bogus")
        self.assert_batch_error(
            [{"scene": "missing.html", "output": "a.mp4"}],
            "scene file not found")
        (self.dir / "bad.html").write_text("<p>no scene here</p>")
        self.assert_batch_error(
            [{"scene": "bad.html", "output": "a.mp4"}], "job 1")
        for options, needle in [
                ({"fps": 0}, "fps must be a whole number 1..60"),
                ({"fps": 61}, "fps must be a whole number 1..60"),
                ({"fps": 12.5}, "fps must be a whole number 1..60"),
                ({"fps": True}, "fps must be a number"),
                ({"fps": "24"}, "fps must be a number"),
                ({"width": 63}, "width must be an even whole number"),
                ({"width": 14}, "width must be an even whole number"),
                ({"width": 3842}, "width must be an even whole number"),
                ({"duration": 0}, "duration must be > 0"),
                ({"duration": -1}, "duration must be > 0"),
                ({"duration": 601}, "duration must be > 0"),
                ({"duration": "2"}, "duration must be a number"),
                ({"name": "  "}, '"name" must be a non-empty string'),
                ({"name": 7}, '"name" must be a non-empty string')]:
            with self.subTest(options=options):
                job = {"scene": "red.html", "output": "a.mp4", **options}
                self.assert_batch_error([job], needle)

    def test_output_errors(self):
        self.assert_batch_error(
            [{"scene": "red.html", "output": "a.mov"}],
            "output must end in .mp4")
        (self.dir / "folder.mp4").mkdir()
        self.assert_batch_error(
            [{"scene": "red.html", "output": "folder.mp4"}],
            "output path is a directory")
        (self.dir / "blocker").write_text("a file, not a folder")
        self.assert_batch_error(
            [{"scene": "red.html", "output": "blocker/a.mp4"}],
            "is not a folder")
        # Duplicate outputs, including via a different spelling.
        self.assert_batch_error(
            [{"scene": "red.html", "output": "out/a.mp4"},
             {"scene": "blue.html", "output": "out/../out/a.mp4"}],
            "job 2", "already written by job 1")
        # Duplicate names.
        self.assert_batch_error(
            [{"name": "x", "scene": "red.html", "output": "a.mp4"},
             {"name": "x", "scene": "blue.html", "output": "b.mp4"}],
            'duplicate job name')
        # Output overwriting an input: its own audio file, and
        # another job's scene file (named .mp4 to pass the suffix).
        (self.dir / "tone.mp4").write_bytes(b"audio in an mp4 name")
        self.assert_batch_error(
            [{"scene": "red.html", "output": "tone.mp4",
              "audio": "tone.mp4"}],
            "would overwrite the audio file of job 1")
        (self.dir / "scene.mp4").write_text(scene_html())
        self.assert_batch_error(
            [{"scene": "scene.mp4", "output": "a.mp4"},
             {"scene": "red.html", "output": "scene.mp4"}],
            "would overwrite the scene file of job 1")

    def test_output_may_not_overwrite_the_manifest(self):
        path = self.manifest({"jobs": [
            {"scene": "red.html", "output": "batch.mp4"}]},
            name="batch.mp4")
        # batch.mp4 is not JSON-named but load_batch reads it anyway;
        # the output points at the manifest itself.
        with self.assertRaisesRegex(BatchError, "overwrite the "
                                    "batch manifest"):
            load_batch(path)

    def test_audio_and_caption_errors(self):
        cases = [
            ({"audio": "missing.mp3"}, "audio file not found"),
            ({"audio": {"file": "tone.wav", "volume": 3}},
             "audio volume must be between 0 and 2"),
            ({"audio": {"file": "tone.wav", "fade_in": 0.8,
                        "fade_out": 0.8}},
             "longer than the film"),
            ({"audio": {"volume": 0.5}}, 'missing required "file"'),
            ({"audio": {"file": "tone.wav", "bogus": 1}},
             "unknown key(s) bogus"),
            ({"audio": {"file": "tone.wav", "loop": "yes"}},
             "loop must be true or false"),
            ({"audio": 5}, '"audio" must be a path string'),
            ({"captions": "missing.srt"}, "caption file not found"),
            ({"captions": {"file": "subs.srt", "position": "left"}},
             "caption position must be one of"),
            ({"captions": {"file": "subs.srt", "bogus": 1}},
             "unknown key(s) bogus"),
            ({"captions": 5}, '"captions" must be a path string'),
        ]
        for options, needle in cases:
            with self.subTest(options=options):
                job = {"scene": "red.html", "output": "a.mp4", **options}
                self.assert_batch_error([job], needle)
        # Captions timed past this job's (shortened) film.
        self.assert_batch_error(
            [{"scene": "red.html", "output": "a.mp4", "duration": 0.5,
              "captions": "subs.srt"}],
            "past the end of the film")

    def test_all_job_errors_are_reported_together(self):
        message = self.assert_batch_error(
            [{"scene": "missing.html", "output": "a.mp4"},
             {"scene": "red.html", "output": "b.mov", "fps": 99},
             {"scene": "blue.html", "output": "c.mp4"}],
            "job 1", "scene file not found",
            "job 2", "output must end in .mp4",
            "fps must be a whole number")
        # One bullet per problem, and the good job 3 is not blamed.
        self.assertNotIn("job 3", message)
        self.assertGreaterEqual(message.count("\n- "), 2)

    def test_load_batch_file_errors(self):
        with self.assertRaisesRegex(BatchError, "manifest not found"):
            load_batch(self.dir / "nope.json")
        bad = self.dir / "bad.json"
        bad.write_text("{not json")
        with self.assertRaisesRegex(BatchError, "not valid JSON"):
            load_batch(bad)


class DryRunAndAtomicTests(BatchTestCase):
    def test_dry_run_validates_and_writes_nothing(self):
        batch = self.parse([
            {"name": "a", "scene": "red.html",
             "output": "new/folder/a.mp4"},
            {"scene": "blue.html", "output": "new/b.mp4",
             "audio": "tone.wav", "captions": "subs.srt"}])
        result = render_batch(batch, dry_run=True)
        self.assertTrue(result.dry_run)
        self.assertEqual([j.status for j in result.jobs],
                         ["planned", "planned"])
        self.assertEqual([j.size_bytes for j in result.jobs],
                         [None, None])
        self.assertIsNone(result.total_size_bytes)
        self.assertFalse((self.dir / "new").exists())
        data = result.to_dict()
        self.assertEqual(data["totals"]["jobs"], 2)
        self.assertIsNone(data["totals"]["size_bytes"])

    def test_validation_failure_renders_nothing(self):
        out = self.dir / "a.mp4"
        out.write_bytes(b"previous film")
        with mock.patch("reelcrew.batch.encode_frames") as encode:
            with self.assertRaises(BatchError):
                render_batch(self.manifest({"jobs": [
                    {"scene": "red.html", "output": "a.mp4"},
                    {"scene": "missing.html", "output": "b.mp4"}]}))
        encode.assert_not_called()
        self.assertEqual(out.read_bytes(), b"previous film")
        self.assertFalse((self.dir / "b.mp4").exists())

    def test_render_failure_leaves_every_output_untouched(self):
        for name in ("a.mp4", "b.mp4"):
            (self.dir / name).write_bytes(b"previous " + name.encode())
        batch = self.parse([
            {"scene": "red.html", "output": "a.mp4"},
            {"scene": "blue.html", "output": "sub/b.mp4"}])
        (self.dir / "b.mp4").unlink()
        (self.dir / "sub").mkdir()
        (self.dir / "sub" / "b.mp4").write_bytes(b"previous b")
        calls = []

        def fake_encode(width, height, fps, frames, frame_at, output,
                        duration=None, audio=None):
            calls.append(output)
            Path(output).write_bytes(b"encoded")
            if len(calls) == 2:
                raise RenderError("ffmpeg exploded")
            return mock.Mock()

        with mock.patch("reelcrew.batch.encode_frames", fake_encode):
            with self.assertRaisesRegex(BatchError,
                                        'job 2.*ffmpeg exploded'):
                render_batch(batch)
        # Job 1 encoded fine but its output was NOT replaced, job 2's
        # previous film is intact, and no temp files remain.
        self.assertEqual((self.dir / "a.mp4").read_bytes(),
                         b"previous a.mp4")
        self.assertEqual((self.dir / "sub" / "b.mp4").read_bytes(),
                         b"previous b")
        leftovers = [p for p in self.dir.rglob("*")
                     if p.is_file() and p.name.startswith(".")]
        self.assertEqual(leftovers, [])

    def test_failed_batch_removes_folders_it_created(self):
        batch = self.parse([
            {"scene": "red.html", "output": "fresh/nested/a.mp4"}])
        with mock.patch("reelcrew.batch.encode_frames",
                        side_effect=RenderError("nope")):
            with self.assertRaises(BatchError):
                render_batch(batch)
        self.assertFalse((self.dir / "fresh").exists())

    def test_missing_ffmpeg_fails_before_writing(self):
        batch = self.parse([{"scene": "red.html", "output": "a.mp4"}])
        with mock.patch("reelcrew.batch.shutil.which",
                        return_value=None):
            with self.assertRaisesRegex(BatchError, "ffmpeg not found"):
                render_batch(batch)
            # A dry run needs no ffmpeg.
            self.assertTrue(render_batch(batch, dry_run=True).dry_run)
        self.assertFalse((self.dir / "a.mp4").exists())

    def test_deleted_input_after_load_fails_preflight(self):
        batch = self.parse([
            {"scene": "red.html", "output": "a.mp4",
             "audio": "tone.wav"}])
        (self.dir / "tone.wav").unlink()
        with mock.patch("reelcrew.batch.encode_frames") as encode:
            with self.assertRaisesRegex(BatchError,
                                        "audio file not found"):
                render_batch(batch)
        encode.assert_not_called()


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "needs ffmpeg/ffprobe")
class RealRenderTests(BatchTestCase):
    def probe(self, path):
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-count_frames",
             "-select_streams", "v:0",
             "-show_entries",
             "stream=width,height,codec_name,nb_read_frames",
             "-of", "json", str(path)],
            capture_output=True, text=True, check=True)
        return json.loads(out.stdout)["streams"][0]

    def test_real_batch_with_overrides_audio_and_captions(self):
        # A real half-second tone for the audio job.
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=0.5",
             str(self.dir / "real.wav")], check=True)
        manifest = self.manifest({"jobs": [
            {"name": "small", "scene": "red.html",
             "output": "out/small.mp4", "fps": 5, "width": 32,
             "duration": 2},
            {"name": "full", "scene": "blue.html",
             "output": "out/full.mp4",
             "audio": {"file": "real.wav", "volume": 0.5},
             "captions": "subs.srt"},
        ]})
        result = render_batch(manifest)
        self.assertFalse(result.dry_run)
        self.assertEqual([j.status for j in result.jobs],
                         ["written", "written"])
        for job in result.jobs:
            self.assertTrue(job.output.is_file())
            self.assertEqual(job.size_bytes, job.output.stat().st_size)
        self.assertEqual(result.total_size_bytes,
                         sum(j.size_bytes for j in result.jobs))

        small = self.probe(self.dir / "out" / "small.mp4")
        self.assertEqual((small["codec_name"], small["width"],
                          small["height"], int(small["nb_read_frames"])),
                         ("h264", 32, 18, 10))  # 2s at 5 fps
        full = self.probe(self.dir / "out" / "full.mp4")
        self.assertEqual((full["width"], full["height"],
                          int(full["nb_read_frames"])),
                         (64, 36, 10))  # scene defaults: 1s at 10 fps
        streams = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "stream=codec_type,codec_name", "-of", "csv=p=0",
             str(self.dir / "out" / "full.mp4")],
            capture_output=True, text=True, check=True).stdout
        self.assertIn("aac", streams)  # audio really muxed


class CliTests(BatchTestCase):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_cli_dry_run_text_and_json(self):
        manifest = self.manifest({"jobs": [
            {"name": "a", "scene": "red.html",
             "output": "out/a.mp4", "fps": 5, "width": 32}]})
        code, stdout, _err = self.run_cli(
            ["batch", str(manifest), "--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn('job 1 ("a")', stdout)
        self.assertIn("32x18, 5 fps, 5 frames", stdout)
        self.assertIn("dry run", stdout)
        self.assertIn("nothing written", stdout)
        self.assertFalse((self.dir / "out").exists())

        code, stdout, _err = self.run_cli(
            ["batch", str(manifest), "--dry-run", "--json"])
        self.assertEqual(code, 0)
        data = json.loads(stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["jobs"][0]["status"], "planned")
        self.assertEqual(data["totals"]["frames"], 5)
        self.assertFalse((self.dir / "out").exists())

    def test_cli_invalid_manifest_exit_1_text_and_json(self):
        manifest = self.manifest({"jobs": [
            {"scene": "missing.html", "output": "a.mp4"}]})
        code, _stdout, stderr = self.run_cli(["batch", str(manifest)])
        self.assertEqual(code, 1)
        self.assertIn("reelcrew: error:", stderr)
        self.assertIn("scene file not found", stderr)

        code, stdout, _err = self.run_cli(
            ["batch", str(manifest), "--json"])
        self.assertEqual(code, 1)
        data = json.loads(stdout)  # --json always prints JSON
        self.assertFalse(data["ok"])
        self.assertIn("scene file not found", data["error"])
        self.assertFalse((self.dir / "a.mp4").exists())

    def test_cli_missing_manifest_and_usage_error(self):
        code, _stdout, stderr = self.run_cli(
            ["batch", str(self.dir / "nope.json")])
        self.assertEqual(code, 1)
        self.assertIn("manifest not found", stderr)
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                main(["batch"])  # manifest argument is required
        self.assertEqual(caught.exception.code, 2)

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_cli_real_batch(self):
        manifest = self.manifest({"jobs": [
            {"scene": "red.html", "output": "a.mp4"},
            {"scene": "blue.html", "output": "b.mp4",
             "duration": 0.5}]})
        code, stdout, _err = self.run_cli(["batch", str(manifest)])
        self.assertEqual(code, 0)
        self.assertIn("batch: wrote 2 job(s)", stdout)
        self.assertTrue((self.dir / "a.mp4").is_file())
        self.assertTrue((self.dir / "b.mp4").is_file())

    def test_version_unchanged_in_this_batch(self):
        self.assertEqual(__version__, "0.18.0")


if __name__ == "__main__":
    unittest.main()
