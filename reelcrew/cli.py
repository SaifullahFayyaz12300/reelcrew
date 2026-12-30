"""Command line: ``python3 -m reelcrew render|inspect|check|storyboard|sheet|frame|frames|spritesheet|gif|webp|apng|avif|webm|mov|soundtrack|waveform|loudness|normalize|silence|peaks|crest|stereo|offset|clipping|spectrum|zerocross|envelope|pitch|tempo|key|captions|chapters|transcript|shotlist|palette|svg|timeline|batch|beats``."""

from __future__ import annotations

import argparse
import json
import sys

from .apng import ApngError, export_apng
from .avif import AvifError, export_avif
from .audio import AudioError, make_audio_track
from .batch import BatchError, load_batch, render_batch
from .beats import BeatError, plan_beats
from .captions import CaptionError, POSITIONS, make_caption_track
from .chapters import FORMATS as CHAPTER_FORMATS
from .chapters import ChapterError, export_chapters
from .check import CheckReport, Issue, check_scene
from .frames import FramesError, export_frames
from .gif import DITHERS, GifError, export_gif
from .palette import FORMATS as PALETTE_FORMATS
from .palette import PaletteError, export_palette
from .render import RenderError, render
from .scene import KINDS, SceneError, load_scene
from .shotlist import FORMATS as SHOTLIST_FORMATS
from .shotlist import ShotlistError, export_shotlist
from .spritesheet import SpritesheetError, export_spritesheet
from .sheet import SheetError, export_sheet, parse_sheet_times
from .still import StillError, export_still
from .svg import SvgError, export_svg
from .subtitles import FORMATS as SUBTITLE_FORMATS
from .subtitles import SubtitleError, export_subtitles
from .storyboard import StoryboardError, storyboard
from .transcript import FORMATS as TRANSCRIPT_FORMATS
from .transcript import TranscriptError, export_transcript
from .webp import PRESETS, WebpError, export_webp
from .mov import PROFILES as MOV_PROFILES
from .mov import MovError, export_mov
from .webm import WebmError, export_webm
from .soundtrack import FORMATS as SOUNDTRACK_FORMATS
from .soundtrack import SoundtrackError, export_soundtrack
from .waveform import MARKERS as WAVEFORM_MARKERS
from .waveform import STYLES as WAVEFORM_STYLES
from .waveform import WaveformError, export_waveform
from .loudness import LoudnessError, format_loudness_report
from .loudness import measure_loudness
from .normalize import NormalizeError, export_normalized
from .silence import SilenceError, detect_silence, format_silence_report
from .peaks import PeaksError, format_peaks_report, measure_peaks
from .crest import (DEFAULT_PERCENTILES as CREST_PERCENTILES,
                    CrestError, format_crest_report, measure_crest,
                    parse_percentiles)
from .stereo import StereoError, format_stereo_report, measure_stereo
from .offset import OffsetError, format_offset_report, measure_offset
from .clipping import (ClippingError, format_clipping_report,
                       measure_clipping)
from .spectrum import (SpectrumError, format_spectrum_report,
                       measure_spectrum)
from .zerocross import (ZerocrossError, format_zerocross_report,
                        measure_zerocross)
from .envelope import (EnvelopeError, format_envelope_report,
                       measure_envelope)
from .pitch import PitchError, format_pitch_report, measure_pitch
from .tempo import TempoError, format_tempo_report, measure_tempo
from .key import MusicalKeyError, format_key_report, measure_key
from .timeline import TimelineError, load_timeline, render_timeline


def _add_audio_args(parser) -> None:
    """Audio options shared by ``render`` and ``timeline``."""
    parser.add_argument("--audio", metavar="PATH",
                        help="audio file (music/voice) to mux into the "
                             "MP4; trimmed or padded with silence to "
                             "the film duration")
    parser.add_argument("--audio-volume", type=float, default=None,
                        metavar="N",
                        help="audio volume 0-2 (default 1 = unchanged)")
    parser.add_argument("--audio-fade-in", type=float, default=None,
                        metavar="SECONDS", help="audio fade-in seconds")
    parser.add_argument("--audio-fade-out", type=float, default=None,
                        metavar="SECONDS",
                        help="audio fade-out seconds (ends at the "
                             "film's end)")
    parser.add_argument("--audio-loop", action="store_true",
                        help="loop the audio until the film ends "
                             "instead of padding with silence")


def _add_caption_args(parser) -> None:
    """Caption options shared by ``render`` and ``timeline``."""
    parser.add_argument("--captions", metavar="PATH",
                        help="SRT caption file to burn into the picture "
                             "(white text on a dark bar)")
    parser.add_argument("--caption-size", type=float, default=None,
                        metavar="PX",
                        help="caption text height in pixels "
                             "(default: automatic, ~1/18 of frame "
                             "height)")
    parser.add_argument("--caption-position", choices=POSITIONS,
                        default=None,
                        help="where captions sit (default bottom)")
    parser.add_argument("--caption-margin", type=float, default=None,
                        metavar="PX",
                        help="caption distance from the frame edge "
                             "in pixels (default: automatic)")


def _captions_from_args(args):
    return make_caption_track(args.captions, size=args.caption_size,
                              position=args.caption_position,
                              margin=args.caption_margin)


def _caption_note(track) -> str:
    if track is None:
        return ""
    name = track.path.name if track.path else "captions"
    return (f", captions {name} ({len(track.cues)} cue(s), "
            f"{track.position})")


def _audio_from_args(args):
    return make_audio_track(args.audio, volume=args.audio_volume,
                            fade_in=args.audio_fade_in,
                            fade_out=args.audio_fade_out,
                            loop=args.audio_loop)


def _audio_note(track) -> str:
    if track is None:
        return ""
    bits = [f"audio {track.path.name}", f"volume {track.volume:g}"]
    if track.fade_in:
        bits.append(f"fade-in {track.fade_in:g}s")
    if track.fade_out:
        bits.append(f"fade-out {track.fade_out:g}s")
    if track.loop:
        bits.append("looped")
    return ", " + ", ".join(bits)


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


def _run_batch(manifest: str, dry_run: bool, as_json: bool) -> int:
    try:
        result = render_batch(load_batch(manifest), dry_run=dry_run)
    except BatchError as exc:
        if as_json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "dry_run": dry_run,
                              "manifest": manifest,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps(result.to_dict(), indent=2))
        return 0
    for job in result.jobs:
        size_note = (f", {job.size_bytes / 1024:.1f} KiB"
                     if job.size_bytes is not None else "")
        print(f"{job.label}: {job.scene} -> {job.output} "
              f"({job.width}x{job.height}, {job.fps} fps, "
              f"{job.frames} frames, {job.duration:g}s"
              + _audio_note(job.audio) + _caption_note(job.captions)
              + size_note + ")")
    if dry_run:
        print(f"batch: dry run, {len(result.jobs)} job(s) validated, "
              f"{result.total_frames} frames, "
              f"{result.total_duration:g}s of film; nothing written")
    else:
        print(f"batch: wrote {len(result.jobs)} job(s), "
              f"{result.total_frames} frames, "
              f"{result.total_duration:g}s of film, "
              f"{(result.total_size_bytes or 0) / 1024:.1f} KiB total")
    return 0


def _run_captions(args) -> int:
    """Export a scene's timed text as SRT/WebVTT subtitles."""
    try:
        if args.json and not args.output:
            raise SubtitleError(
                "--json needs an output file (-o PATH); without one "
                "the subtitles themselves go to stdout")
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise SubtitleError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = export_subtitles(
            load_scene(args.scene), args.output, format=args.format,
            merge_gap=args.merge_gap, min_duration=args.min_duration,
            min_gap=args.min_gap)
    except (SceneError, SubtitleError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    elif result.output is None:
        sys.stdout.write(result.content)
    else:
        skipped = (f", {result.skipped_invisible} invisible skipped"
                   if result.skipped_invisible else "")
        print(f"wrote {result.output} "
              f"({result.format.upper()}, {len(result.cues)} cue(s) "
              f"from {result.text_elements} text element(s){skipped}, "
              f"{result.size_bytes / 1024:.1f} KiB)")
    return 0


def _run_chapters(args) -> int:
    """Export a scene's timed text as chapter markers."""
    try:
        if args.json and not args.output:
            raise ChapterError(
                "--json needs an output file (-o PATH); without one "
                "the chapters themselves go to stdout")
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise ChapterError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = export_chapters(
            load_scene(args.scene), args.output, format=args.format,
            min_gap=args.min_gap, start_offset=args.start_offset)
    except (SceneError, ChapterError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    elif result.output is None:
        sys.stdout.write(result.content)
    else:
        skipped = result.skipped_invisible + result.skipped_duplicate \
            + result.skipped_too_close
        note = f", {skipped} candidate(s) skipped" if skipped else ""
        print(f"wrote {result.output} "
              f"({result.format}, {len(result.chapters)} chapter(s) "
              f"from {result.text_elements} text element(s){note}, "
              f"{result.size_bytes / 1024:.1f} KiB)")
    return 0


def _run_transcript(args) -> int:
    """Export a scene's timed text as a readable transcript."""
    try:
        if args.json and not args.output:
            raise TranscriptError(
                "--json needs an output file (-o PATH); without one "
                "the transcript itself goes to stdout")
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise TranscriptError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = export_transcript(
            load_scene(args.scene), args.output, format=args.format,
            timestamps=not args.no_timestamps, title=args.title)
    except (SceneError, TranscriptError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    elif result.output is None:
        sys.stdout.write(result.content)
    else:
        skipped = (f", {result.skipped_invisible} invisible skipped"
                   if result.skipped_invisible else "")
        print(f"wrote {result.output} "
              f"({result.format}, {len(result.entries)} entry(s) "
              f"from {result.text_elements} text element(s){skipped}, "
              f"{result.words} word(s), "
              f"{result.size_bytes / 1024:.1f} KiB)")
    return 0


def _run_shotlist(args) -> int:
    """Export every timed element of a scene as a shot list."""
    try:
        if args.json and not args.output:
            raise ShotlistError(
                "--json needs an output file (-o PATH); without one "
                "the shot list itself goes to stdout")
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise ShotlistError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = export_shotlist(
            load_scene(args.scene), args.output, format=args.format,
            min_duration=args.min_duration, kind=args.kind)
    except (SceneError, ShotlistError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    elif result.output is None:
        sys.stdout.write(result.content)
    else:
        skipped = result.skipped_invisible + result.skipped_kind \
            + result.skipped_short
        note = f", {skipped} element(s) skipped" if skipped else ""
        print(f"wrote {result.output} "
              f"({result.format}, {len(result.shots)} shot(s) "
              f"from {result.elements} element(s){note}, "
              f"{result.size_bytes / 1024:.1f} KiB)")
    return 0


def _run_palette(args) -> int:
    """List a scene's colours with contrast against the background."""
    try:
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise PaletteError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = export_palette(load_scene(args.scene), args.output,
                                format=args.format)
    except (SceneError, PaletteError) as exc:
        if args.format == "json":
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.output:
        print(f"wrote {result.output} ({len(result.entries)} colour(s), "
              f"{result.format}, {result.size_bytes / 1024:.1f} KiB)")
    else:
        sys.stdout.write(result.content)
    return 0


def _run_frames(args) -> int:
    """Export a scene as a numbered PNG frame sequence."""
    try:
        from pathlib import Path
        if Path(args.output).resolve() == Path(args.scene).resolve():
            raise FramesError(
                "output would overwrite the scene file; choose a "
                "different -o path")
        result = export_frames(
            load_scene(args.scene), args.output, fps=args.fps,
            width=args.width, start=args.start, duration=args.duration,
            prefix=args.prefix, captions=_captions_from_args(args))
    except (SceneError, CaptionError, FramesError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        print(f"wrote {result.output} "
              f"({result.frames} PNG frames "
              f"{result.first_frame}..{result.last_frame} + "
              f"manifest.json in a {result.container}, "
              f"{result.width}x{result.height}, {result.fps:g} fps, "
              f"{result.duration:g}s from {result.start:g}s, "
              f"{result.size_bytes / 1024:.1f} KiB"
              + _caption_note(result.captions) + ")")
    return 0


def _run_spritesheet(args) -> int:
    """Export a scene as one PNG sprite-sheet atlas + JSON sidecar."""
    try:
        from pathlib import Path
        if Path(args.output).resolve() == Path(args.scene).resolve():
            raise SpritesheetError(
                "output would overwrite the scene file; choose a "
                "different -o path")
        result = export_spritesheet(
            load_scene(args.scene), args.output, fps=args.fps,
            width=args.width, start=args.start, duration=args.duration,
            columns=args.columns, padding=args.padding,
            captions=_captions_from_args(args))
    except (SceneError, CaptionError, SpritesheetError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        print(f"wrote {result.output} "
              f"({result.frames} frames in a {result.columns}x"
              f"{result.rows} grid, atlas {result.atlas_width}x"
              f"{result.atlas_height}, frame {result.frame_width}x"
              f"{result.frame_height}, {result.fps:g} fps, "
              f"{result.duration:g}s from {result.start:g}s, "
              f"{result.size_bytes / 1024:.1f} KiB + "
              f"{result.atlas_json.name}"
              + _caption_note(result.captions) + ")")
    return 0


def _run_avif(args) -> int:
    """Export a scene as an animated AVIF preview."""
    try:
        from pathlib import Path
        if Path(args.output).resolve() == Path(args.scene).resolve():
            raise AvifError(
                "output would overwrite the scene file; choose a "
                "different -o path")
        result = export_avif(
            load_scene(args.scene), args.output, fps=args.fps,
            width=args.width, loop=args.loop, crf=args.crf,
            speed=args.speed, start=args.start,
            duration=args.duration,
            captions=_captions_from_args(args))
    except (SceneError, CaptionError, AvifError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        loop_note = ("loops forever" if result.loop == 0
                     else f"loops {result.loop} time(s)")
        crf_note = ("lossless" if result.crf == 0
                    else f"crf {result.crf}")
        print(f"wrote {result.output} "
              f"({result.width}x{result.height} AVIF, "
              f"{result.fps:g} fps, {result.frames} frames, "
              f"{result.duration:g}s, {loop_note}, {crf_note}, "
              f"speed {result.speed}, "
              f"{result.size_bytes / 1024:.1f} KiB"
              + _caption_note(result.captions) + ")")
    return 0



def _run_webm(args) -> int:
    """Export a scene as a WebM film (VP9, optional Opus audio)."""
    try:
        from pathlib import Path
        if Path(args.output).resolve() == Path(args.scene).resolve():
            raise WebmError(
                "output would overwrite the scene file; choose a "
                "different -o path")
        result = export_webm(
            load_scene(args.scene), args.output, fps=args.fps,
            width=args.width, crf=args.crf, lossless=args.lossless,
            speed=args.speed, start=args.start,
            duration=args.duration, audio=_audio_from_args(args),
            audio_bitrate=args.audio_bitrate,
            captions=_captions_from_args(args))
    except (SceneError, AudioError, CaptionError, WebmError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        quality_note = ("lossless" if result.lossless
                        else f"crf {result.crf}")
        print(f"wrote {result.output} "
              f"({result.width}x{result.height} WebM (VP9), "
              f"{result.fps:g} fps, {result.frames} frames, "
              f"{result.duration:g}s, {quality_note}, "
              f"speed {result.speed}, "
              f"{result.size_bytes / 1024:.1f} KiB"
              + _audio_note(result.audio)
              + _caption_note(result.captions) + ")")
    return 0

def _run_mov(args) -> int:
    """Export a scene as a ProRes MOV (editing intermediate)."""
    try:
        from pathlib import Path
        if Path(args.output).resolve() == Path(args.scene).resolve():
            raise MovError(
                "output would overwrite the scene file; choose a "
                "different -o path")
        result = export_mov(
            load_scene(args.scene), args.output, fps=args.fps,
            width=args.width, profile=args.profile,
            start=args.start, duration=args.duration,
            audio=_audio_from_args(args),
            captions=_captions_from_args(args))
    except (SceneError, AudioError, CaptionError, MovError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        print(f"wrote {result.output} "
              f"({result.width}x{result.height} MOV (ProRes "
              f"{result.profile}), "
              f"{result.fps:g} fps, {result.frames} frames, "
              f"{result.duration:g}s, "
              f"{result.size_bytes / 1024:.1f} KiB"
              + _audio_note(result.audio)
              + _caption_note(result.captions) + ")")
    return 0

def _run_soundtrack(args) -> int:
    """Export a scene's fitted soundtrack (WAV/FLAC/MP3, or silence)."""
    try:
        from pathlib import Path
        if Path(args.output).resolve() == Path(args.scene).resolve():
            raise SoundtrackError(
                "output would overwrite the scene file; choose a "
                "different -o path")
        result = export_soundtrack(
            load_scene(args.scene), args.output, format=args.format,
            start=args.start, duration=args.duration,
            audio=_audio_from_args(args),
            sample_rate=args.sample_rate, channels=args.channels,
            bit_depth=args.bit_depth, bitrate=args.bitrate,
            title=args.title)
    except (SceneError, AudioError, SoundtrackError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        depth_note = (f"{result.bit_depth}-bit"
                      if result.bit_depth is not None
                      else f"{result.bitrate} kbit/s")
        print(f"wrote {result.output} "
              f"({result.format.upper()} soundtrack, "
              f"{result.duration:g}s, {result.sample_rate} Hz, "
              f"{result.channels} channel(s), {depth_note}, "
              f"{result.size_bytes / 1024:.1f} KiB"
              + (_audio_note(result.audio)
                 if result.audio is not None else ", silence")
              + ")")
    return 0


def _run_waveform(args) -> int:
    """Export a scene's fitted soundtrack waveform as a PNG."""
    try:
        from pathlib import Path
        if Path(args.output).resolve() == Path(args.scene).resolve():
            raise WaveformError(
                "output would overwrite the scene file; choose a "
                "different -o path")
        result = export_waveform(
            load_scene(args.scene), args.output, width=args.width,
            height=args.height, start=args.start,
            duration=args.duration, audio=_audio_from_args(args),
            channels=args.channels, style=args.style,
            background=args.background, color=args.color,
            marker_color=args.marker_color, markers=args.markers,
            labels=not args.no_labels, rms=not args.no_rms,
            normalize=args.normalize)
    except (SceneError, AudioError, WaveformError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        chapters = sum(1 for m in result.marker_list
                       if m.kind == "chapter")
        captions = len(result.marker_list) - chapters
        print(f"wrote {result.output} "
              f"({result.width}x{result.height} PNG waveform, "
              f"{result.duration:g}s, {result.channels} channel(s), "
              f"{result.style}, peak {result.peak:.3f}, "
              f"rms {result.rms_level:.3f}, "
              f"{chapters} chapter + {captions} caption marker(s), "
              f"{result.size_bytes / 1024:.1f} KiB"
              + (_audio_note(result.audio)
                 if result.audio is not None else ", silence")
              + ")")
    return 0


def _run_loudness(args) -> int:
    """Measure a scene's fitted soundtrack loudness (LUFS etc.)."""
    try:
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise LoudnessError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = measure_loudness(
            load_scene(args.scene), args.output, start=args.start,
            duration=args.duration, audio=_audio_from_args(args),
            channels=args.channels, sample_rate=args.sample_rate,
            silence_threshold_db=args.silence_threshold,
            target_lufs=args.target)
    except (SceneError, AudioError, LoudnessError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        if result.output is not None:
            print(f"wrote {result.output} "
                  f"({result.report_format} loudness report, "
                  f"{result.size_bytes / 1024:.1f} KiB)")
        sys.stdout.write(format_loudness_report(result))
    return 0


def _run_normalize(args) -> int:
    """Export a scene's fitted soundtrack, loudness-normalized."""
    try:
        from pathlib import Path
        if Path(args.output).resolve() == Path(args.scene).resolve():
            raise NormalizeError(
                "output would overwrite the scene file; choose a "
                "different -o path")
        result = export_normalized(
            load_scene(args.scene), args.output, format=args.format,
            start=args.start, duration=args.duration,
            audio=_audio_from_args(args),
            sample_rate=args.sample_rate, channels=args.channels,
            bit_depth=args.bit_depth, bitrate=args.bitrate,
            title=args.title, target_lufs=args.target,
            true_peak_ceiling_db=args.true_peak_ceiling)
    except (SceneError, AudioError, NormalizeError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        depth_note = (f"{result.bit_depth}-bit"
                      if result.bit_depth is not None
                      else f"{result.bitrate} kbit/s")
        if result.measured_lufs_before is None:
            loud_note = "silent, no gain can reach the target"
        else:
            loud_note = (
                f"measured {result.measured_lufs_before:.1f} -> "
                f"est {result.estimated_lufs_after:.1f} LUFS "
                f"(target {result.target_lufs:g}), gain "
                f"{result.applied_gain_db:+.2f} dB, capped "
                f"{'yes' if result.gain_capped else 'no'} "
                f"(ceiling {result.true_peak_ceiling_db:g} dBTP)")
        print(f"wrote {result.output} "
              f"({result.format.upper()} normalized soundtrack, "
              f"{result.duration:g}s, {result.sample_rate} Hz, "
              f"{result.channels} channel(s), {depth_note}, "
              f"{result.size_bytes / 1024:.1f} KiB, {loud_note}"
              + (_audio_note(result.audio)
                 if result.audio is not None else ", silence")
              + ")")
    return 0


def _run_silence(args) -> int:
    """Detect silent ranges in a scene's fitted soundtrack."""
    try:
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise SilenceError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = detect_silence(
            load_scene(args.scene), args.output, start=args.start,
            duration=args.duration, audio=_audio_from_args(args),
            channels=args.channels, sample_rate=args.sample_rate,
            threshold_db=args.threshold,
            min_duration=args.min_duration)
    except (SceneError, AudioError, SilenceError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        if result.output is not None:
            print(f"wrote {result.output} "
                  f"({result.report_format} silence report, "
                  f"{result.size_bytes / 1024:.1f} KiB)")
        sys.stdout.write(format_silence_report(result))
    return 0


def _run_peaks(args) -> int:
    """Export per-window peak/RMS levels of a fitted soundtrack."""
    try:
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise PeaksError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = measure_peaks(
            load_scene(args.scene), args.output, start=args.start,
            duration=args.duration, audio=_audio_from_args(args),
            channels=args.channels, sample_rate=args.sample_rate,
            window=args.window)
    except (SceneError, AudioError, PeaksError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        if result.output is not None:
            print(f"wrote {result.output} "
                  f"({result.report_format} peaks report, "
                  f"{result.size_bytes / 1024:.1f} KiB)")
        sys.stdout.write(format_peaks_report(result))
    return 0


def _run_crest(args) -> int:
    """Measure crest factor / dynamic range of a fitted soundtrack."""
    try:
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise CrestError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = measure_crest(
            load_scene(args.scene), args.output, start=args.start,
            duration=args.duration, audio=_audio_from_args(args),
            channels=args.channels, sample_rate=args.sample_rate,
            percentiles=parse_percentiles(args.percentiles)
            if args.percentiles else CREST_PERCENTILES,
            window=args.window)
    except (SceneError, AudioError, CrestError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        if result.output is not None:
            print(f"wrote {result.output} "
                  f"({result.report_format} crest report, "
                  f"{result.size_bytes / 1024:.1f} KiB)")
        sys.stdout.write(format_crest_report(result))
    return 0


def _run_stereo(args) -> int:
    """Measure stereo balance/phase of a fitted soundtrack."""
    try:
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise StereoError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = measure_stereo(
            load_scene(args.scene), args.output, start=args.start,
            duration=args.duration, audio=_audio_from_args(args),
            channels=args.channels, sample_rate=args.sample_rate,
            window=args.window)
    except (SceneError, AudioError, StereoError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        if result.output is not None:
            print(f"wrote {result.output} "
                  f"({result.report_format} stereo report, "
                  f"{result.size_bytes / 1024:.1f} KiB)")
        sys.stdout.write(format_stereo_report(result))
    return 0


def _run_offset(args) -> int:
    """Measure DC offset/drift of a fitted soundtrack."""
    try:
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise OffsetError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = measure_offset(
            load_scene(args.scene), args.output, start=args.start,
            duration=args.duration, audio=_audio_from_args(args),
            channels=args.channels, sample_rate=args.sample_rate,
            window=args.window)
    except (SceneError, AudioError, OffsetError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        if result.output is not None:
            print(f"wrote {result.output} "
                  f"({result.report_format} offset report, "
                  f"{result.size_bytes / 1024:.1f} KiB)")
        sys.stdout.write(format_offset_report(result))
    return 0


def _run_clipping(args) -> int:
    """Measure clipping/near-clipping of a fitted soundtrack."""
    try:
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise ClippingError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = measure_clipping(
            load_scene(args.scene), args.output, start=args.start,
            duration=args.duration, audio=_audio_from_args(args),
            channels=args.channels, sample_rate=args.sample_rate,
            window=args.window, clip_threshold=args.clip_threshold,
            near_threshold=args.near_threshold)
    except (SceneError, AudioError, ClippingError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        if result.output is not None:
            print(f"wrote {result.output} "
                  f"({result.report_format} clipping report, "
                  f"{result.size_bytes / 1024:.1f} KiB)")
        sys.stdout.write(format_clipping_report(result))
    return 0


def _run_spectrum(args) -> int:
    """Measure spectrum/band energy of a fitted soundtrack."""
    try:
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise SpectrumError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = measure_spectrum(
            load_scene(args.scene), args.output, start=args.start,
            duration=args.duration, audio=_audio_from_args(args),
            channels=args.channels, sample_rate=args.sample_rate,
            fft_size=args.fft_size)
    except (SceneError, AudioError, SpectrumError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        if result.output is not None:
            print(f"wrote {result.output} "
                  f"({result.report_format} spectrum report, "
                  f"{result.size_bytes / 1024:.1f} KiB)")
        sys.stdout.write(format_spectrum_report(result))
    return 0


def _run_zerocross(args) -> int:
    """Measure zero crossings of a fitted soundtrack."""
    try:
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise ZerocrossError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = measure_zerocross(
            load_scene(args.scene), args.output, start=args.start,
            duration=args.duration, audio=_audio_from_args(args),
            channels=args.channels, sample_rate=args.sample_rate)
    except (SceneError, AudioError, ZerocrossError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        if result.output is not None:
            print(f"wrote {result.output} "
                  f"({result.report_format} zerocross report, "
                  f"{result.size_bytes / 1024:.1f} KiB)")
        sys.stdout.write(format_zerocross_report(result))
    return 0


def _run_envelope(args) -> int:
    """Measure the amplitude envelope of a fitted soundtrack."""
    try:
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise EnvelopeError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = measure_envelope(
            load_scene(args.scene), args.output, start=args.start,
            duration=args.duration, audio=_audio_from_args(args),
            channels=args.channels, sample_rate=args.sample_rate,
            window=args.window)
    except (SceneError, AudioError, EnvelopeError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        if result.output is not None:
            print(f"wrote {result.output} "
                  f"({result.report_format} envelope report, "
                  f"{result.size_bytes / 1024:.1f} KiB)")
        sys.stdout.write(format_envelope_report(result))
    return 0


def _run_pitch(args) -> int:
    """Measure the fundamental pitch of a fitted soundtrack."""
    try:
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise PitchError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = measure_pitch(
            load_scene(args.scene), args.output, start=args.start,
            duration=args.duration, audio=_audio_from_args(args),
            channels=args.channels, sample_rate=args.sample_rate,
            window=args.window, min_frequency=args.min_frequency,
            max_frequency=args.max_frequency)
    except (SceneError, AudioError, PitchError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        if result.output is not None:
            print(f"wrote {result.output} "
                  f"({result.report_format} pitch report, "
                  f"{result.size_bytes / 1024:.1f} KiB)")
        sys.stdout.write(format_pitch_report(result))
    return 0


def _run_tempo(args) -> int:
    """Measure the estimated tempo of a fitted soundtrack."""
    try:
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise TempoError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = measure_tempo(
            load_scene(args.scene), args.output, start=args.start,
            duration=args.duration, audio=_audio_from_args(args),
            channels=args.channels, sample_rate=args.sample_rate,
            window=args.window, min_bpm=args.min_bpm,
            max_bpm=args.max_bpm)
    except (SceneError, AudioError, TempoError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        if result.output is not None:
            print(f"wrote {result.output} "
                  f"({result.report_format} tempo report, "
                  f"{result.size_bytes / 1024:.1f} KiB)")
        sys.stdout.write(format_tempo_report(result))
    return 0


def _run_key(args) -> int:
    """Measure the estimated musical key of a fitted soundtrack."""
    try:
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise MusicalKeyError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = measure_key(
            load_scene(args.scene), args.output, start=args.start,
            duration=args.duration, audio=_audio_from_args(args),
            channels=args.channels, sample_rate=args.sample_rate,
            fft_size=args.fft_size)
    except (SceneError, AudioError, MusicalKeyError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        if result.output is not None:
            print(f"wrote {result.output} "
                  f"({result.report_format} key report, "
                  f"{result.size_bytes / 1024:.1f} KiB)")
        sys.stdout.write(format_key_report(result))
    return 0


def _run_svg(args) -> int:
    """Export a scene as an animated (or static --at) SVG."""
    try:
        if args.json and not args.output:
            raise SvgError(
                "--json needs an output file (-o PATH); without one "
                "the SVG itself goes to stdout")
        if args.output:
            from pathlib import Path
            if Path(args.output).resolve() == Path(args.scene).resolve():
                raise SvgError(
                    "output would overwrite the scene file; choose a "
                    "different -o path")
        result = export_svg(
            load_scene(args.scene), args.output, width=args.width,
            loop=args.loop, at=args.at, transparent=args.transparent,
            title=args.title)
    except (SceneError, SvgError) as exc:
        if args.json:
            # --json consumers always get JSON, success or failure.
            print(json.dumps({"ok": False, "scene": args.scene,
                              "error": str(exc)}, indent=2))
        else:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    elif result.output is None:
        sys.stdout.write(result.content)
    else:
        skipped = (f", {result.skipped_invisible} invisible skipped"
                   if result.skipped_invisible else "")
        if result.animated:
            note = ("loops forever" if result.loop == 0
                    else f"loops {result.loop} time(s)")
            note = f"animated, {result.duration:g}s, {note}"
        else:
            note = f"static frame at {result.at:g}s"
        print(f"wrote {result.output} "
              f"({result.width}x{result.height} SVG, {note}, "
              f"{result.elements} element(s){skipped}, "
              f"{result.size_bytes / 1024:.1f} KiB)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="reelcrew",
        description="Render a small HTML scene file to MP4.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_render = sub.add_parser("render", help="render a scene to MP4")
    p_render.add_argument("scene", help="scene .html file")
    p_render.add_argument("-o", "--output", required=True, help="output .mp4")
    _add_audio_args(p_render)
    _add_caption_args(p_render)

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


    p_sheet = sub.add_parser(
        "sheet",
        help="export a contact sheet (PNG grid of exact frames: "
             "--count evenly spaced tiles or explicit --at times, "
             "frame/time labels, optional caption burn-in; "
             "no ffmpeg needed)")
    p_sheet.add_argument("scene", help="scene .html file")
    p_sheet.add_argument("-o", "--output", required=True,
                         help="output .png")
    pick_sheet = p_sheet.add_mutually_exclusive_group()
    pick_sheet.add_argument("--count", type=int, default=None,
                            metavar="N",
                            help="tiles to sample evenly across the "
                                 "scene (default 9; each tile is a "
                                 "different real frame)")
    pick_sheet.add_argument("--at", default=None, metavar="SECONDS,...",
                            help="explicit tile instants, comma-"
                                 "separated (e.g. --at 0.5,1.5,2.5); "
                                 "each snaps to its containing frame")
    p_sheet.add_argument("--cols", type=int, default=None, metavar="N",
                         help="grid columns (default: near-square)")
    p_sheet.add_argument("--width", type=int, default=None, metavar="PX",
                         help="tile width in pixels, aspect ratio "
                              "kept (default 320 or the scene width; "
                              "may upscale)")
    p_sheet.add_argument("--gap", type=int, default=8, metavar="PX",
                         help="gap around and between tiles "
                              "(default 8)")
    p_sheet.add_argument("--background", default="#181a20",
                         metavar="COLOUR",
                         help="sheet background colour (default "
                              "#181a20)")
    p_sheet.add_argument("--no-labels", action="store_true",
                         help="omit the frame/time label bar under "
                              "each tile")
    _add_caption_args(p_sheet)

    p_frame = sub.add_parser(
        "frame",
        help="export one frame as a PNG still (poster/thumbnail; "
             "middle frame by default, or pick --at/--frame/"
             "--fraction; optional caption burn-in; no ffmpeg needed)")
    p_frame.add_argument("scene", help="scene .html file")
    p_frame.add_argument("-o", "--output", required=True,
                         help="output .png")
    pick = p_frame.add_mutually_exclusive_group()
    pick.add_argument("--at", type=float, default=None, metavar="SECONDS",
                      help="export the frame containing this instant "
                           "(0 <= seconds < duration)")
    pick.add_argument("--frame", type=int, default=None, metavar="N",
                      help="export frame N (0 = first frame)")
    pick.add_argument("--fraction", type=float, default=None, metavar="F",
                      help="export the frame at this fraction of the "
                           "duration (0 <= F < 1; 0.5 = halfway)")
    p_frame.add_argument("--width", type=int, default=None, metavar="PX",
                         help="output width in pixels, aspect ratio "
                              "kept (default: the scene width)")
    _add_caption_args(p_frame)

    p_frames = sub.add_parser(
        "frames",
        help="export a scene as a numbered PNG frame sequence "
             "(frame_000001.png, frame_000002.png, ... plus a "
             "manifest.json; -o frames.zip for one archive or -o "
             "folder for a folder of frames; scene fps and size by "
             "default, optional caption burn-in; no ffmpeg needed)")
    p_frames.add_argument("scene", help="scene .html file")
    p_frames.add_argument("-o", "--output", required=True,
                          help="output .zip archive, or folder to "
                               "write the frames into")
    p_frames.add_argument("--fps", type=float, default=None, metavar="N",
                          help="frame-rate cap (default: the scene's "
                               "own fps, frame-exact; never above it)")
    p_frames.add_argument("--width", type=int, default=None, metavar="PX",
                          help="frame width in pixels, aspect ratio "
                               "kept (default: the scene width; may "
                               "upscale)")
    p_frames.add_argument("--start", type=float, default=0.0,
                          metavar="SECONDS",
                          help="trim: start this far into the scene")
    p_frames.add_argument("--duration", type=float, default=None,
                          metavar="SECONDS",
                          help="trim: export only this many seconds")
    p_frames.add_argument("--prefix", default="frame", metavar="NAME",
                          help="frame file-name prefix (default "
                               "frame: frame_000001.png, ...)")
    p_frames.add_argument("--json", action="store_true",
                          help="print the export summary (or the "
                               "error) as JSON")
    _add_caption_args(p_frames)

    p_sprite = sub.add_parser(
        "spritesheet",
        help="export a scene as one PNG sprite-sheet atlas plus a "
             "JSON sidecar mapping each frame rectangle and time "
             "(grid columns/padding, trim, caption burn-in; "
             "no ffmpeg needed)")
    p_sprite.add_argument("scene", help="scene .html file")
    p_sprite.add_argument("-o", "--output", required=True,
                          help="output atlas .png (sidecar .json "
                               "written beside it)")
    p_sprite.add_argument("--fps", type=float, default=None, metavar="N",
                          help="frame-rate cap (default: the scene's "
                               "own fps; never above it)")
    p_sprite.add_argument("--width", type=int, default=None, metavar="PX",
                          help="per-frame width in pixels, aspect "
                               "ratio kept (default: scene width)")
    p_sprite.add_argument("--columns", type=int, default=None, metavar="N",
                          help="grid columns (default: near-square)")
    p_sprite.add_argument("--padding", type=int, default=0, metavar="PX",
                          help="gap between tiles in pixels, filled "
                               "with the scene background (default 0)")
    p_sprite.add_argument("--start", type=float, default=0.0,
                          metavar="SECONDS",
                          help="trim: start this far into the scene")
    p_sprite.add_argument("--duration", type=float, default=None,
                          metavar="SECONDS",
                          help="trim: export only this many seconds")
    p_sprite.add_argument("--json", action="store_true",
                          help="print the export summary (or the "
                               "error) as JSON")
    _add_caption_args(p_sprite)

    p_gif = sub.add_parser(
        "gif",
        help="export a scene as an animated GIF preview "
             "(fps capped at 15 and width at 640 by default, "
             "optimal palette from the actual frames)")
    p_gif.add_argument("scene", help="scene .html file")
    p_gif.add_argument("-o", "--output", required=True,
                       help="output .gif")
    p_gif.add_argument("--fps", type=float, default=None, metavar="N",
                       help="frame-rate cap (default 15; never above "
                            "the scene's own fps)")
    p_gif.add_argument("--width", type=int, default=None, metavar="PX",
                       help="output width in pixels, aspect ratio "
                            "kept (default: scene width, capped at 640)")
    p_gif.add_argument("--loop", type=int, default=0, metavar="N",
                       help="loop count (default 0 = loop forever)")
    p_gif.add_argument("--colors", type=int, default=256, metavar="N",
                       help="palette size cap, 2-256 (default 256; "
                            "fewer colours make a smaller file)")
    p_gif.add_argument("--dither", choices=DITHERS, default="sierra2_4a",
                       help="palette dither (default sierra2_4a; "
                            "'none' suits flat colours)")
    p_gif.add_argument("--start", type=float, default=0.0,
                       metavar="SECONDS",
                       help="trim: start this far into the scene")
    p_gif.add_argument("--duration", type=float, default=None,
                       metavar="SECONDS",
                       help="trim: export only this many seconds")


    p_webp = sub.add_parser(
        "webp",
        help="export a scene as an animated WebP preview "
             "(true colour, much smaller than GIF; fps capped at 24 "
             "and width at 960 by default, optional caption burn-in)")
    p_webp.add_argument("scene", help="scene .html file")
    p_webp.add_argument("-o", "--output", required=True,
                        help="output .webp")
    p_webp.add_argument("--fps", type=float, default=None, metavar="N",
                        help="frame-rate cap (default 24; never above "
                             "the scene's own fps)")
    p_webp.add_argument("--width", type=int, default=None, metavar="PX",
                        help="output width in pixels, aspect ratio "
                             "kept (default: scene width, capped at 960)")
    p_webp.add_argument("--loop", type=int, default=0, metavar="N",
                        help="loop count (default 0 = loop forever)")
    p_webp.add_argument("--quality", type=int, default=80, metavar="N",
                        help="quality 0-100 (default 80; higher is "
                             "sharper and larger)")
    p_webp.add_argument("--lossless", action="store_true",
                        help="lossless encoding: every pixel exact "
                             "(quality then sets compression effort)")
    p_webp.add_argument("--preset", choices=PRESETS, default="drawing",
                        help="libwebp content preset (default drawing; "
                             "'photo' suits photographic material, "
                             "'text' small sharp lettering)")
    p_webp.add_argument("--start", type=float, default=0.0,
                        metavar="SECONDS",
                        help="trim: start this far into the scene")
    p_webp.add_argument("--duration", type=float, default=None,
                        metavar="SECONDS",
                        help="trim: export only this many seconds")
    _add_caption_args(p_webp)

    p_apng = sub.add_parser(
        "apng",
        help="export a scene as an animated PNG (APNG) preview "
             "(lossless true colour, plays like a GIF and falls "
             "back to a still PNG; fps capped at 15 and width at "
             "640 by default, optional caption burn-in)")
    p_apng.add_argument("scene", help="scene .html file")
    p_apng.add_argument("-o", "--output", required=True,
                        help="output .apng")
    p_apng.add_argument("--fps", type=float, default=None, metavar="N",
                        help="frame-rate cap (default 15; never above "
                             "the scene's own fps)")
    p_apng.add_argument("--width", type=int, default=None, metavar="PX",
                        help="output width in pixels, aspect ratio "
                             "kept (default: scene width, capped at 640)")
    p_apng.add_argument("--loop", type=int, default=0, metavar="N",
                        help="loop count (default 0 = loop forever; "
                             "N loops N more times after the first play)")
    p_apng.add_argument("--compression", type=int, default=6,
                        metavar="N",
                        help="zlib compression effort 0-9 (default 6; "
                             "higher is smaller and slower, always "
                             "lossless)")
    p_apng.add_argument("--start", type=float, default=0.0,
                        metavar="SECONDS",
                        help="trim: start this far into the scene")
    p_apng.add_argument("--duration", type=float, default=None,
                        metavar="SECONDS",
                        help="trim: export only this many seconds")
    _add_caption_args(p_apng)

    p_avif = sub.add_parser(
        "avif",
        help="export a scene as an animated AVIF preview "
             "(AV1 in an image container: the smallest inline "
             "preview, true colour; fps capped at 24 and width "
             "at 960 by default, optional caption burn-in)")
    p_avif.add_argument("scene", help="scene .html file")
    p_avif.add_argument("-o", "--output", required=True,
                        help="output .avif")
    p_avif.add_argument("--fps", type=float, default=None, metavar="N",
                        help="frame-rate cap (default 24; never above "
                             "the scene's own fps)")
    p_avif.add_argument("--width", type=int, default=None, metavar="PX",
                        help="output width in pixels, aspect ratio "
                             "kept (default: scene width, capped at 960)")
    p_avif.add_argument("--loop", type=int, default=0, metavar="N",
                        help="loop count (default 0 = loop forever; "
                             "N loops N more times after the first play)")
    p_avif.add_argument("--crf", type=int, default=32, metavar="N",
                        help="constant quality 0-63 (default 32; "
                             "lower is sharper and larger, 0 is "
                             "lossless)")
    p_avif.add_argument("--speed", type=int, default=6, metavar="N",
                        help="encode speed 0-8 (default 6; higher "
                             "is faster and a little larger, lower "
                             "squeezes harder and is much slower)")
    p_avif.add_argument("--start", type=float, default=0.0,
                        metavar="SECONDS",
                        help="trim: start this far into the scene")
    p_avif.add_argument("--duration", type=float, default=None,
                        metavar="SECONDS",
                        help="trim: export only this many seconds")
    p_avif.add_argument("--json", action="store_true",
                        help="print the export summary (or the "
                             "error) as JSON")
    _add_caption_args(p_avif)



    p_webm = sub.add_parser(
        "webm",
        help="export a scene as a WebM film (VP9 video, plays "
             "directly in browsers; scene fps and size by default, "
             "optional Opus audio track and caption burn-in)")
    p_webm.add_argument("scene", help="scene .html file")
    p_webm.add_argument("-o", "--output", required=True,
                        help="output .webm")
    p_webm.add_argument("--fps", type=float, default=None, metavar="N",
                        help="frame-rate cap (default: the scene's "
                             "own fps; never above it)")
    p_webm.add_argument("--width", type=int, default=None, metavar="PX",
                        help="output width in pixels, aspect ratio "
                             "kept and rounded down to even "
                             "(default: the scene width; may upscale)")
    p_webm.add_argument("--crf", type=int, default=None, metavar="N",
                        help="constant quality 0-63 (default 31; "
                             "lower is sharper and larger)")
    p_webm.add_argument("--lossless", action="store_true",
                        help="lossless encoding: every pixel exact "
                             "(cannot combine with --crf)")
    p_webm.add_argument("--speed", type=int, default=4, metavar="N",
                        help="encode speed 0-8 (default 4; higher "
                             "is faster and a little larger)")
    p_webm.add_argument("--start", type=float, default=0.0,
                        metavar="SECONDS",
                        help="trim: start this far into the scene")
    p_webm.add_argument("--duration", type=float, default=None,
                        metavar="SECONDS",
                        help="trim: export only this many seconds")
    p_webm.add_argument("--audio-bitrate", type=int, default=128,
                        metavar="KBPS",
                        help="Opus audio bitrate 32-320 kbit/s "
                             "(default 128; only with --audio)")
    p_webm.add_argument("--json", action="store_true",
                        help="print the export summary (or the "
                             "error) as JSON")
    _add_audio_args(p_webm)
    _add_caption_args(p_webm)


    p_mov = sub.add_parser(
        "mov",
        help="export a scene as a ProRes MOV editing film "
             "(frame-exact intermediate for DaVinci Resolve / "
             "Premiere Pro / Final Cut; scene fps and size by "
             "default, optional PCM audio track and caption "
             "burn-in)")
    p_mov.add_argument("scene", help="scene .html file")
    p_mov.add_argument("-o", "--output", required=True,
                       help="output .mov")
    p_mov.add_argument("--fps", type=float, default=None, metavar="N",
                       help="frame-rate cap (default: the scene's "
                            "own fps; never above it)")
    p_mov.add_argument("--width", type=int, default=None, metavar="PX",
                       help="output width in pixels, aspect ratio "
                            "kept and rounded down to even "
                            "(default: the scene width; may upscale)")
    p_mov.add_argument("--profile", choices=list(MOV_PROFILES),
                       default="hq",
                       help="ProRes profile (default hq; proxy/lt "
                            "are smaller, 4444/4444xq keep full "
                            "4:4:4 chroma)")
    p_mov.add_argument("--start", type=float, default=0.0,
                       metavar="SECONDS",
                       help="trim: start this far into the scene")
    p_mov.add_argument("--duration", type=float, default=None,
                       metavar="SECONDS",
                       help="trim: export only this many seconds")
    p_mov.add_argument("--json", action="store_true",
                       help="print the export summary (or the "
                            "error) as JSON")
    _add_audio_args(p_mov)
    _add_caption_args(p_mov)

    p_soundtrack = sub.add_parser(
        "soundtrack",
        help="export a scene's fitted soundtrack on its own "
             "(WAV/FLAC/MP3 by output extension; the --audio track "
             "trimmed/padded/looped, volume and fades applied, to "
             "exactly the scene length -- or silence of that "
             "length with no --audio, as a sync placeholder)")
    p_soundtrack.add_argument("scene", help="scene .html file")
    p_soundtrack.add_argument("-o", "--output", required=True,
                              help="output .wav, .flac or .mp3")
    p_soundtrack.add_argument("--format", choices=SOUNDTRACK_FORMATS,
                              default=None,
                              help="soundtrack format (default: from "
                                   "the output extension; must "
                                   "agree with it)")
    p_soundtrack.add_argument("--sample-rate", type=int, default=48000,
                              metavar="HZ",
                              help="sample rate (default 48000, the "
                                   "video standard; MP3 at most "
                                   "48000)")
    p_soundtrack.add_argument("--channels", type=int, default=2,
                              metavar="N",
                              help="1 = mono, 2 = stereo (default)")
    p_soundtrack.add_argument("--bit-depth", type=int, default=None,
                              metavar="N",
                              help="16 (default) or 24; wav/flac only")
    p_soundtrack.add_argument("--bitrate", type=int, default=None,
                              metavar="KBPS",
                              help="MP3 bitrate 32-320 kbit/s "
                                   "(default 192; mp3 only)")
    p_soundtrack.add_argument("--title", default=None, metavar="TEXT",
                              help="title stored as file metadata")
    p_soundtrack.add_argument("--start", type=float, default=0.0,
                              metavar="SECONDS",
                              help="trim: start this far into the scene")
    p_soundtrack.add_argument("--duration", type=float, default=None,
                              metavar="SECONDS",
                              help="trim: export only this many seconds")
    p_soundtrack.add_argument("--json", action="store_true",
                              help="print the export summary (or the "
                                   "error) as JSON")
    _add_audio_args(p_soundtrack)


    p_waveform = sub.add_parser(
        "waveform",
        help="export a scene's fitted soundtrack waveform as a PNG "
             "(the --audio track trimmed/padded/looped, volume and "
             "fades applied, drawn at absolute scale; silence flat "
             "line with no --audio; chapter/caption markers from "
             "the scene's timed text)")
    p_waveform.add_argument("scene", help="scene .html file")
    p_waveform.add_argument("-o", "--output", required=True,
                            help="output .png")
    p_waveform.add_argument("--width", type=int, default=1200,
                            metavar="PX",
                            help="picture width in pixels, 64-8000 "
                                 "(default 1200)")
    p_waveform.add_argument("--height", type=int, default=240,
                            metavar="PX",
                            help="picture height in pixels, 32-2000 "
                                 "(default 240)")
    p_waveform.add_argument("--channels", type=int, default=1,
                            metavar="N",
                            help="1 = mono mixdown lane (default), "
                                 "2 = stereo lanes")
    p_waveform.add_argument("--style", choices=WAVEFORM_STYLES,
                            default="bars",
                            help="bars = min/max per column "
                                 "(default), envelope = symmetric "
                                 "peak outline")
    p_waveform.add_argument("--background", default="#10131a",
                            metavar="COLOR",
                            help="background colour (default "
                                 "#10131a)")
    p_waveform.add_argument("--color", default="#4ec9f2",
                            metavar="COLOR",
                            help="waveform colour (default #4ec9f2)")
    p_waveform.add_argument("--marker-color", default="#f2c14e",
                            metavar="COLOR",
                            help="chapter/caption marker colour "
                                 "(default #f2c14e)")
    p_waveform.add_argument("--markers", choices=WAVEFORM_MARKERS,
                            default="both",
                            help="timed-text markers to draw "
                                 "(default both)")
    p_waveform.add_argument("--no-labels", action="store_true",
                            help="omit chapter titles and time "
                                 "labels")
    p_waveform.add_argument("--no-rms", action="store_true",
                            help="omit the paler RMS overlay")
    p_waveform.add_argument("--normalize", action="store_true",
                            help="stretch the loudest sample to "
                                 "full height (default: absolute "
                                 "scale, full height = full scale)")
    p_waveform.add_argument("--start", type=float, default=0.0,
                            metavar="SECONDS",
                            help="trim: start this far into the scene")
    p_waveform.add_argument("--duration", type=float, default=None,
                            metavar="SECONDS",
                            help="trim: draw only this many seconds")
    p_waveform.add_argument("--json", action="store_true",
                            help="print the export summary (or the "
                                 "error) as JSON")
    _add_audio_args(p_waveform)


    p_loudness = sub.add_parser(
        "loudness",
        help="measure a scene's fitted soundtrack loudness "
             "(integrated LUFS approx with gating, momentary/"
             "short-term max, RMS, sample/true peak, silence and "
             "clipping, per channel; the --audio track trimmed/"
             "padded/looped, volume and fades applied, exactly as "
             "it sits under the film -- or the exact-length "
             "silence placeholder with no --audio)")
    p_loudness.add_argument("scene", help="scene .html file")
    p_loudness.add_argument("-o", "--output", default=None,
                            help="optional report file, .json or "
                                 ".txt (default: print only)")
    p_loudness.add_argument("--channels", type=int, default=2,
                            metavar="N",
                            help="1 = mono, 2 = stereo (default)")
    p_loudness.add_argument("--sample-rate", type=int, default=48000,
                            metavar="HZ",
                            help="measurement sample rate "
                                 "(default 48000)")
    p_loudness.add_argument("--silence-threshold", type=float,
                            default=-60.0, metavar="DBFS",
                            help="silence threshold in dBFS, "
                                 "-120..0 (default -60; only runs "
                                 "of 50 ms or more count)")
    p_loudness.add_argument("--target", type=float, default=None,
                            metavar="LUFS",
                            help="target integrated loudness, "
                                 "-70..0 (reports the gain needed "
                                 "and the projected true peak)")
    p_loudness.add_argument("--start", type=float, default=0.0,
                            metavar="SECONDS",
                            help="trim: start this far into the scene")
    p_loudness.add_argument("--duration", type=float, default=None,
                            metavar="SECONDS",
                            help="trim: measure only this many seconds")
    p_loudness.add_argument("--json", action="store_true",
                            help="print the measurement (or the "
                                 "error) as JSON")
    _add_audio_args(p_loudness)


    p_normalize = sub.add_parser(
        "normalize",
        help="export a scene's fitted soundtrack loudness-"
             "normalized to a target LUFS (default -14) with a "
             "true-peak ceiling (default -1 dBTP) capping the "
             "gain so peaks never exceed it; WAV/FLAC/MP3 by "
             "output extension, the --audio track trimmed/"
             "padded/looped, volume and fades applied, exactly "
             "as it sits under the film -- or exact-length "
             "silence, unchanged, with no --audio)")
    p_normalize.add_argument("scene", help="scene .html file")
    p_normalize.add_argument("-o", "--output", required=True,
                             help="output .wav, .flac or .mp3")
    p_normalize.add_argument("--format", choices=SOUNDTRACK_FORMATS,
                             default=None,
                             help="output format (default: from "
                                  "the output extension; must "
                                  "agree with it)")
    p_normalize.add_argument("--target", type=float, default=-14.0,
                             metavar="LUFS",
                             help="target integrated loudness, "
                                  "-70..0 (default -14)")
    p_normalize.add_argument("--true-peak-ceiling", "--ceiling",
                             type=float, default=-1.0, metavar="DBTP",
                             dest="true_peak_ceiling",
                             help="true-peak ceiling in dBTP, "
                                  "-20..0 (default -1; caps the "
                                  "gain so peaks never exceed it)")
    p_normalize.add_argument("--sample-rate", type=int, default=48000,
                             metavar="HZ",
                             help="sample rate (default 48000, the "
                                  "video standard; the track is "
                                  "measured at this rate)")
    p_normalize.add_argument("--channels", type=int, default=2,
                             metavar="N",
                             help="1 = mono, 2 = stereo (default)")
    p_normalize.add_argument("--bit-depth", type=int, default=None,
                             metavar="N",
                             help="16 (default) or 24; wav/flac only")
    p_normalize.add_argument("--bitrate", type=int, default=None,
                             metavar="KBPS",
                             help="MP3 bitrate 32-320 kbit/s "
                                  "(default 192; mp3 only)")
    p_normalize.add_argument("--title", default=None, metavar="TEXT",
                             help="title stored as file metadata")
    p_normalize.add_argument("--start", type=float, default=0.0,
                             metavar="SECONDS",
                             help="trim: start this far into the scene")
    p_normalize.add_argument("--duration", type=float, default=None,
                             metavar="SECONDS",
                             help="trim: export only this many seconds")
    p_normalize.add_argument("--json", action="store_true",
                             help="print the export summary (or the "
                                  "error) as JSON")
    _add_audio_args(p_normalize)


    p_silence = sub.add_parser(
        "silence",
        help="detect silent ranges in a scene's fitted "
             "soundtrack (every run under --threshold dBFS at "
             "least --min-duration long, with start/end/"
             "duration in scene seconds and the total silent "
             "share; the --audio track trimmed/padded/looped, "
             "volume and fades applied, exactly as it sits "
             "under the film -- or the exact-length silence "
             "placeholder with no --audio)")
    p_silence.add_argument("scene", help="scene .html file")
    p_silence.add_argument("-o", "--output", default=None,
                           help="optional report file, .json or "
                                ".txt (default: print only)")
    p_silence.add_argument("--threshold", "--silence-threshold",
                           type=float, default=-50.0, metavar="DBFS",
                           dest="threshold",
                           help="silence threshold in dBFS, "
                                "-120..0 (default -50; a frame "
                                "is silent when every channel "
                                "sits under it)")
    p_silence.add_argument("--min-duration", "--minimum-duration",
                           type=float, default=0.5, metavar="SECONDS",
                           dest="min_duration",
                           help="shortest silent run that counts "
                                "as a range, in seconds "
                                "(default 0.5)")
    p_silence.add_argument("--channels", type=int, default=2,
                           metavar="N",
                           help="1 = mono, 2 = stereo (default)")
    p_silence.add_argument("--sample-rate", type=int, default=48000,
                           metavar="HZ",
                           help="scan sample rate (default 48000)")
    p_silence.add_argument("--start", type=float, default=0.0,
                           metavar="SECONDS",
                           help="trim: start this far into the scene "
                                "(ranges stay in scene seconds)")
    p_silence.add_argument("--duration", type=float, default=None,
                           metavar="SECONDS",
                           help="trim: scan only this many seconds")
    p_silence.add_argument("--json", action="store_true",
                           help="print the ranges (or the error) "
                                "as JSON")
    _add_audio_args(p_silence)


    p_peaks = sub.add_parser(
        "peaks",
        help="export per-window peak/RMS levels of a scene's "
             "fitted soundtrack (fixed --window slices, peak and "
             "RMS overall and per channel, linear and dBFS, in "
             "scene seconds, as JSON/CSV data or a text summary; "
             "the --audio track trimmed/padded/looped, volume "
             "and fades applied, exactly as it sits under the "
             "film -- or the exact-length silence placeholder "
             "with no --audio)")
    p_peaks.add_argument("scene", help="scene .html file")
    p_peaks.add_argument("-o", "--output", default=None,
                         help="optional report file, .json, .csv "
                              "or .txt (default: print only)")
    p_peaks.add_argument("--window", type=float, default=0.1,
                         metavar="SECONDS",
                         help="window length in seconds "
                              "(default 0.1; the last window "
                              "may be short)")
    p_peaks.add_argument("--channels", type=int, default=2,
                         metavar="N",
                         help="1 = mono, 2 = stereo (default)")
    p_peaks.add_argument("--sample-rate", type=int, default=48000,
                         metavar="HZ",
                         help="scan sample rate (default 48000)")
    p_peaks.add_argument("--start", type=float, default=0.0,
                         metavar="SECONDS",
                         help="trim: start this far into the scene "
                              "(windows stay in scene seconds)")
    p_peaks.add_argument("--duration", type=float, default=None,
                         metavar="SECONDS",
                         help="trim: scan only this many seconds")
    p_peaks.add_argument("--json", action="store_true",
                         help="print the windows (or the error) "
                              "as JSON")
    _add_audio_args(p_peaks)


    p_crest = sub.add_parser(
        "crest",
        help="measure crest factor and dynamic range of a "
             "scene's fitted soundtrack (peak, RMS and their "
             "difference, percentile levels of the sample "
             "magnitudes and a window-RMS p95-p10 dynamic-range "
             "estimate, "
             "overall and per channel, linear and dBFS; the "
             "--audio track trimmed/padded/looped, volume and "
             "fades applied, exactly as it sits under the film "
             "-- or the exact-length silence placeholder with "
             "no --audio)")
    p_crest.add_argument("scene", help="scene .html file")
    p_crest.add_argument("-o", "--output", default=None,
                         help="optional report file, .json, .csv "
                              "or .txt (default: print only)")
    p_crest.add_argument("--percentiles", default=None,
                         metavar="LIST",
                         help="comma-separated percentiles to "
                              "report, each over 0 and at most "
                              "100 (default 10,25,50,75,90,95,"
                              "99,99.9)")
    p_crest.add_argument("--window", type=float, default=0.1,
                         metavar="SECONDS",
                         help="RMS window for the dynamic-range "
                              "estimate (default 0.1)")
    p_crest.add_argument("--channels", type=int, default=2,
                         metavar="N",
                         help="1 = mono, 2 = stereo (default)")
    p_crest.add_argument("--sample-rate", type=int, default=48000,
                         metavar="HZ",
                         help="scan sample rate (default 48000)")
    p_crest.add_argument("--start", type=float, default=0.0,
                         metavar="SECONDS",
                         help="trim: start this far into the scene")
    p_crest.add_argument("--duration", type=float, default=None,
                         metavar="SECONDS",
                         help="trim: scan only this many seconds")
    p_crest.add_argument("--json", action="store_true",
                         help="print the measurement (or the "
                              "error) as JSON")
    _add_audio_args(p_crest)

    p_stereo = sub.add_parser(
        "stereo",
        help="measure stereo balance and phase of a scene's "
             "fitted soundtrack (left/right peak and RMS, "
             "balance in dB and pan position, phase correlation "
             "between the channels, mid/side width and the mono "
             "fold-down loss, overall and in --window slices; "
             "the --audio track trimmed/padded/looped, volume "
             "and fades applied, exactly as it sits under the "
             "film -- or the exact-length silence placeholder "
             "with no --audio)")
    p_stereo.add_argument("scene", help="scene .html file")
    p_stereo.add_argument("-o", "--output", default=None,
                          help="optional report file, .json, .csv "
                               "or .txt (default: print only)")
    p_stereo.add_argument("--window", type=float, default=0.5,
                          metavar="SECONDS",
                          help="balance/correlation window length "
                               "in seconds (default 0.5; the "
                               "last window may be short)")
    p_stereo.add_argument("--channels", type=int, default=2,
                          metavar="N",
                          help="1 = mono, 2 = stereo (default)")
    p_stereo.add_argument("--sample-rate", type=int, default=48000,
                          metavar="HZ",
                          help="scan sample rate (default 48000)")
    p_stereo.add_argument("--start", type=float, default=0.0,
                          metavar="SECONDS",
                          help="trim: start this far into the scene "
                               "(windows stay in scene seconds)")
    p_stereo.add_argument("--duration", type=float, default=None,
                          metavar="SECONDS",
                          help="trim: scan only this many seconds")
    p_stereo.add_argument("--json", action="store_true",
                          help="print the measurement (or the "
                               "error) as JSON")
    _add_audio_args(p_stereo)

    p_offset = sub.add_parser(
        "offset",
        help="measure DC offset and drift of a scene's fitted "
             "soundtrack (signed mean per channel and pooled, "
             "linear and dBFS, sample peak and RMS before vs "
             "after removing each channel's mean, the share of "
             "power that is DC, per --window drift with the "
             "worst-drift and worst-offset windows named, and a "
             "plain verdict from the worst channel; the --audio "
             "track trimmed/padded/looped, volume and fades "
             "applied, exactly as it sits under the film -- or "
             "the exact-length silence placeholder with no "
             "--audio)")
    p_offset.add_argument("scene", help="scene .html file")
    p_offset.add_argument("-o", "--output", default=None,
                          help="optional report file, .json, .csv "
                               "or .txt (default: print only)")
    p_offset.add_argument("--window", type=float, default=0.5,
                          metavar="SECONDS",
                          help="drift window length in seconds "
                               "(default 0.5; the last window "
                               "may be short)")
    p_offset.add_argument("--channels", type=int, default=2,
                          metavar="N",
                          help="1 = mono, 2 = stereo (default)")
    p_offset.add_argument("--sample-rate", type=int, default=48000,
                          metavar="HZ",
                          help="scan sample rate (default 48000)")
    p_offset.add_argument("--start", type=float, default=0.0,
                          metavar="SECONDS",
                          help="trim: start this far into the scene "
                               "(windows stay in scene seconds)")
    p_offset.add_argument("--duration", type=float, default=None,
                          metavar="SECONDS",
                          help="trim: scan only this many seconds")
    p_offset.add_argument("--json", action="store_true",
                          help="print the measurement (or the "
                               "error) as JSON")
    _add_audio_args(p_offset)

    p_clipping = sub.add_parser(
        "clipping",
        help="measure clipping and near-clipping of a scene's "
             "fitted soundtrack (per channel and pooled: clipped "
             "samples at/over --clip-threshold of full scale "
             "(default 0.999) and near-clipped samples from "
             "--near-threshold (default 0.99) up to it, counts "
             "and percentages, clipped runs with the longest "
             "run and first/last clip times, peak and headroom, "
             "per --window counts, and a plain clean / near "
             "clipping / clipped verdict; the --audio track "
             "trimmed/padded/looped, volume and fades applied, "
             "exactly as it sits under the film -- or the "
             "exact-length silence placeholder with no --audio)")
    p_clipping.add_argument("scene", help="scene .html file")
    p_clipping.add_argument("-o", "--output", default=None,
                            help="optional report file, .json, .csv "
                                 "or .txt (default: print only)")
    p_clipping.add_argument("--window", type=float, default=0.5,
                            metavar="SECONDS",
                            help="reporting window length in seconds "
                                 "(default 0.5; the last window "
                                 "may be short)")
    p_clipping.add_argument("--clip-threshold", type=float,
                            default=0.999, metavar="LEVEL",
                            help="|sample| at/over this fraction of "
                                 "full scale counts as clipped "
                                 "(default 0.999)")
    p_clipping.add_argument("--near-threshold", type=float,
                            default=0.99, metavar="LEVEL",
                            help="|sample| at/over this but under "
                                 "the clip threshold counts as "
                                 "near-clipped (default 0.99)")
    p_clipping.add_argument("--channels", type=int, default=2,
                            metavar="N",
                            help="1 = mono, 2 = stereo (default)")
    p_clipping.add_argument("--sample-rate", type=int, default=48000,
                            metavar="HZ",
                            help="scan sample rate (default 48000)")
    p_clipping.add_argument("--start", type=float, default=0.0,
                            metavar="SECONDS",
                            help="trim: start this far into the scene "
                                 "(times stay in scene seconds)")
    p_clipping.add_argument("--duration", type=float, default=None,
                            metavar="SECONDS",
                            help="trim: scan only this many seconds")
    p_clipping.add_argument("--json", action="store_true",
                            help="print the measurement (or the "
                                 "error) as JSON")
    _add_audio_args(p_clipping)

    p_spectrum = sub.add_parser(
        "spectrum",
        help="measure the frequency spectrum of a scene's "
             "fitted soundtrack (energy shares in sub/bass/"
             "low-mid/mid/high/air bands, spectral centroid "
             "and bandwidth, 85% rolloff and dominant "
             "frequency, per channel and pooled; Hann-"
             "windowed FFT segments, --fft-size a power of "
             "two; the --audio track trimmed/padded/looped, "
             "volume and fades applied, exactly as it sits "
             "under the film -- or the exact-length silence "
             "placeholder with no --audio)")
    p_spectrum.add_argument("scene", help="scene .html file")
    p_spectrum.add_argument("-o", "--output", default=None,
                            help="optional report file, .json, .csv "
                                 "or .txt (default: print only)")
    p_spectrum.add_argument("--fft-size", type=int, default=4096,
                            metavar="N",
                            help="FFT segment size in samples, a "
                                 "power of two 256-65536 "
                                 "(default 4096)")
    p_spectrum.add_argument("--channels", type=int, default=2,
                            metavar="N",
                            help="1 = mono, 2 = stereo (default)")
    p_spectrum.add_argument("--sample-rate", type=int, default=48000,
                            metavar="HZ",
                            help="scan sample rate (default 48000)")
    p_spectrum.add_argument("--start", type=float, default=0.0,
                            metavar="SECONDS",
                            help="trim: start this far into the scene")
    p_spectrum.add_argument("--duration", type=float, default=None,
                            metavar="SECONDS",
                            help="trim: scan only this many seconds")
    p_spectrum.add_argument("--json", action="store_true",
                            help="print the measurement (or the "
                                 "error) as JSON")
    _add_audio_args(p_spectrum)

    p_zerocross = sub.add_parser(
        "zerocross",
        help="measure zero crossings of a scene's fitted "
             "soundtrack (crossing count and rising/falling "
             "split, crossings per second and the implied "
             "frequency, mean/shortest/longest interval and "
             "the longest gap without a crossing, per "
             "channel and pooled; the --audio track trimmed/"
             "padded/looped, volume and fades applied, "
             "exactly as it sits under the film -- or the "
             "exact-length silence placeholder with no "
             "--audio)")
    p_zerocross.add_argument("scene", help="scene .html file")
    p_zerocross.add_argument("-o", "--output", default=None,
                             help="optional report file, .json, .csv "
                                  "or .txt (default: print only)")
    p_zerocross.add_argument("--channels", type=int, default=2,
                             metavar="N",
                             help="1 = mono, 2 = stereo (default)")
    p_zerocross.add_argument("--sample-rate", type=int, default=48000,
                             metavar="HZ",
                             help="scan sample rate (default 48000)")
    p_zerocross.add_argument("--start", type=float, default=0.0,
                             metavar="SECONDS",
                             help="trim: start this far into the scene")
    p_zerocross.add_argument("--duration", type=float, default=None,
                             metavar="SECONDS",
                             help="trim: scan only this many seconds")
    p_zerocross.add_argument("--json", action="store_true",
                             help="print the measurement (or the "
                                  "error) as JSON")
    _add_audio_args(p_zerocross)

    p_envelope = sub.add_parser(
        "envelope",
        help="measure the amplitude envelope of a scene's "
             "fitted soundtrack (windowed peak/RMS shape: "
             "loudest window, 10%-to-90% attack, decay to "
             "10% after the peak, dynamic envelope range, "
             "mean/median window RMS and the share of "
             "windows below -40 dBFS, per channel and "
             "pooled; the --audio track trimmed/padded/"
             "looped, volume and fades applied, exactly as "
             "it sits under the film -- or the exact-length "
             "silence placeholder with no --audio)")
    p_envelope.add_argument("scene", help="scene .html file")
    p_envelope.add_argument("-o", "--output", default=None,
                            help="optional report file, .json, .csv "
                                 "or .txt (default: print only)")
    p_envelope.add_argument("--window", type=float, default=0.01,
                            metavar="SECONDS",
                            help="envelope window length in seconds "
                                 "(default 0.01; the last window "
                                 "may be short)")
    p_envelope.add_argument("--channels", type=int, default=2,
                            metavar="N",
                            help="1 = mono, 2 = stereo (default)")
    p_envelope.add_argument("--sample-rate", type=int, default=48000,
                            metavar="HZ",
                            help="scan sample rate (default 48000)")
    p_envelope.add_argument("--start", type=float, default=0.0,
                            metavar="SECONDS",
                            help="trim: start this far into the scene")
    p_envelope.add_argument("--duration", type=float, default=None,
                            metavar="SECONDS",
                            help="trim: scan only this many seconds")
    p_envelope.add_argument("--json", action="store_true",
                            help="print the measurement (or the "
                                 "error) as JSON")
    _add_audio_args(p_envelope)

    p_pitch = sub.add_parser(
        "pitch",
        help="measure the fundamental pitch of a scene's "
             "fitted soundtrack by autocorrelation (median/"
             "mean/min/max Hz over voiced windows, voiced "
             "window share, confidence and the nearest note, "
             "per channel and on the pooled mono mix; the "
             "--audio track trimmed/padded/looped, volume "
             "and fades applied, exactly as it sits under "
             "the film -- or the exact-length silence "
             "placeholder with no --audio)")
    p_pitch.add_argument("scene", help="scene .html file")
    p_pitch.add_argument("-o", "--output", default=None,
                         help="optional report file, .json, .csv "
                              "or .txt (default: print only)")
    p_pitch.add_argument("--window", type=float, default=0.05,
                         metavar="SECONDS",
                         help="pitch window length in seconds "
                              "(default 0.05; the last window "
                              "may be short)")
    p_pitch.add_argument("--min-frequency", type=float, default=50.0,
                         metavar="HZ",
                         help="lowest fundamental searched "
                              "(default 50)")
    p_pitch.add_argument("--max-frequency", type=float, default=1000.0,
                         metavar="HZ",
                         help="highest fundamental searched "
                              "(default 1000)")
    p_pitch.add_argument("--channels", type=int, default=2,
                         metavar="N",
                         help="1 = mono, 2 = stereo (default)")
    p_pitch.add_argument("--sample-rate", type=int, default=48000,
                         metavar="HZ",
                         help="scan sample rate (default 48000)")
    p_pitch.add_argument("--start", type=float, default=0.0,
                         metavar="SECONDS",
                         help="trim: start this far into the scene")
    p_pitch.add_argument("--duration", type=float, default=None,
                         metavar="SECONDS",
                         help="trim: scan only this many seconds")
    p_pitch.add_argument("--json", action="store_true",
                         help="print the measurement (or the "
                              "error) as JSON")
    _add_audio_args(p_pitch)

    p_tempo = sub.add_parser(
        "tempo",
        help="measure the estimated tempo of a scene's "
             "fitted soundtrack from its onset-energy "
             "envelope (BPM by autocorrelation of gated "
             "RMS flux, beat interval, estimated beats, "
             "onset count and confidence, per channel and "
             "on the pooled mono mix; the --audio track "
             "trimmed/padded/looped, volume and fades "
             "applied, exactly as it sits under the film "
             "-- or the exact-length silence placeholder "
             "with no --audio)")
    p_tempo.add_argument("scene", help="scene .html file")
    p_tempo.add_argument("-o", "--output", default=None,
                         help="optional report file, .json, .csv "
                              "or .txt (default: print only)")
    p_tempo.add_argument("--window", type=float, default=0.01,
                         metavar="SECONDS",
                         help="onset window length in seconds "
                              "(default 0.01; the last window "
                              "may be short)")
    p_tempo.add_argument("--min-bpm", type=float, default=40.0,
                         metavar="BPM",
                         help="slowest tempo searched "
                              "(default 40)")
    p_tempo.add_argument("--max-bpm", type=float, default=240.0,
                         metavar="BPM",
                         help="fastest tempo searched "
                              "(default 240)")
    p_tempo.add_argument("--channels", type=int, default=2,
                         metavar="N",
                         help="1 = mono, 2 = stereo (default)")
    p_tempo.add_argument("--sample-rate", type=int, default=48000,
                         metavar="HZ",
                         help="scan sample rate (default 48000)")
    p_tempo.add_argument("--start", type=float, default=0.0,
                         metavar="SECONDS",
                         help="trim: start this far into the scene")
    p_tempo.add_argument("--duration", type=float, default=None,
                         metavar="SECONDS",
                         help="trim: scan only this many seconds")
    p_tempo.add_argument("--json", action="store_true",
                         help="print the measurement (or the "
                              "error) as JSON")
    _add_audio_args(p_tempo)

    p_key = sub.add_parser(
        "key",
        help="measure the estimated musical key of a scene's "
             "fitted soundtrack from its chromagram (FFT "
             "windows folded onto twelve pitch classes, "
             "correlated against major/minor key profiles: "
             "estimated tonic and mode, confidence, "
             "runner-up and margin, pitch-class shares, "
             "per channel and on the pooled mono mix; the "
             "--audio track trimmed/padded/looped, volume "
             "and fades applied, exactly as it sits under "
             "the film -- or the exact-length silence "
             "placeholder with no --audio)")
    p_key.add_argument("scene", help="scene .html file")
    p_key.add_argument("-o", "--output", default=None,
                       help="optional report file, .json, .csv "
                            "or .txt (default: print only)")
    p_key.add_argument("--fft-size", type=int, default=8192,
                       metavar="N",
                       help="FFT window size in samples, a "
                            "power of two (default 8192; the "
                            "last window may be short)")
    p_key.add_argument("--channels", type=int, default=2,
                       metavar="N",
                       help="1 = mono, 2 = stereo (default)")
    p_key.add_argument("--sample-rate", type=int, default=48000,
                       metavar="HZ",
                       help="scan sample rate (default 48000)")
    p_key.add_argument("--start", type=float, default=0.0,
                       metavar="SECONDS",
                       help="trim: start this far into the scene")
    p_key.add_argument("--duration", type=float, default=None,
                       metavar="SECONDS",
                       help="trim: scan only this many seconds")
    p_key.add_argument("--json", action="store_true",
                       help="print the measurement (or the "
                            "error) as JSON")
    _add_audio_args(p_key)

    p_captions = sub.add_parser(
        "captions",
        help="export a scene's timed text as SRT/WebVTT subtitles "
             "(format from the -o extension or --format; without -o "
             "the subtitles print to stdout; overlapping texts stack "
             "as lines in one cue, never overlapping cues)")
    p_captions.add_argument("scene", help="scene .html file")
    p_captions.add_argument("-o", "--output", default=None,
                            help="output .srt or .vtt (default: print "
                                 "to stdout)")
    p_captions.add_argument("--format", choices=SUBTITLE_FORMATS,
                            default=None,
                            help="subtitle format (default: from the "
                                 "output extension; srt for stdout)")
    p_captions.add_argument("--merge-gap", type=float, default=0.0,
                            metavar="SECONDS",
                            help="merge identical consecutive cues "
                                 "separated by at most this much "
                                 "silence (default 0 = only "
                                 "touching/overlapping repeats)")
    p_captions.add_argument("--min-duration", type=float, default=0.0,
                            metavar="SECONDS",
                            help="extend cues shorter than this where "
                                 "there is room (never past the next "
                                 "cue or the scene end)")
    p_captions.add_argument("--min-gap", type=float, default=0.0,
                            metavar="SECONDS",
                            help="trim cue ends so at least this much "
                                 "silence separates consecutive cues")
    p_captions.add_argument("--json", action="store_true",
                            help="print the export summary (or the "
                                 "error) as JSON; needs -o")


    p_chapters = sub.add_parser(
        "chapters",
        help="export chapter markers derived from a scene's timed "
             "text (one chapter per title card, first pinned to "
             "the scene start): MM:SS Title lines for a platform "
             "description, JSON, or ffmetadata to mux into an "
             "MP4/MKV; without -o the chapters print to stdout")
    p_chapters.add_argument("scene", help="scene .html file")
    p_chapters.add_argument("-o", "--output", default=None,
                            help="output .txt, .json or .ffmeta "
                                 "(default: print to stdout)")
    p_chapters.add_argument("--format", choices=CHAPTER_FORMATS,
                            default=None,
                            help="chapter format (default: from "
                                 "the output extension; text for "
                                 "stdout)")
    p_chapters.add_argument("--min-gap", type=float, default=0.0,
                            metavar="SECONDS",
                            help="drop chapters starting less than "
                                 "this after the previous kept "
                                 "chapter (default 0; 10 matches "
                                 "common platform minimums)")
    p_chapters.add_argument("--start-offset", type=float, default=0.0,
                            metavar="SECONDS",
                            help="shift every marker this far "
                                 "later, for a scene placed inside "
                                 "a longer film (default 0)")
    p_chapters.add_argument("--json", action="store_true",
                            help="print the export summary (or the "
                                 "error) as JSON; needs -o")

    p_transcript = sub.add_parser(
        "transcript",
        help="export a scene's timed text as a readable transcript "
             "(every visible text element, in appearance order, "
             "overlaps and repeats kept): [MM:SS]-prefixed text "
             "paragraphs, Markdown with a heading, or JSON with "
             "exact millisecond times; without -o the transcript "
             "prints to stdout")
    p_transcript.add_argument("scene", help="scene .html file")
    p_transcript.add_argument("-o", "--output", default=None,
                              help="output .txt, .md or .json "
                                   "(default: print to stdout)")
    p_transcript.add_argument("--format", choices=TRANSCRIPT_FORMATS,
                              default=None,
                              help="transcript format (default: "
                                   "from the output extension; "
                                   "text for stdout)")
    p_transcript.add_argument("--no-timestamps", action="store_true",
                              help="drop the [MM:SS] markers for a "
                                   "clean reading copy (JSON keeps "
                                   "exact millisecond times)")
    p_transcript.add_argument("--title", default=None, metavar="TEXT",
                              help="heading for the transcript "
                                   "(Markdown default: Transcript)")
    p_transcript.add_argument("--json", action="store_true",
                              help="print the export summary (or "
                                   "the error) as JSON; needs -o")

    p_shotlist = sub.add_parser(
        "shotlist",
        help="export a shot list of a scene's timed elements "
             "(every visible text, rect and circle, in start "
             "order): a CSV table (index, start, end, duration, "
             "label) for a spreadsheet, a Markdown table, or JSON "
             "with exact millisecond times; without -o the shot "
             "list prints to stdout as CSV")
    p_shotlist.add_argument("scene", help="scene .html file")
    p_shotlist.add_argument("-o", "--output", default=None,
                            help="output .csv, .md or .json "
                                 "(default: print to stdout)")
    p_shotlist.add_argument("--format", choices=SHOTLIST_FORMATS,
                            default=None,
                            help="shot list format (default: from "
                                 "the output extension; csv for "
                                 "stdout)")
    p_shotlist.add_argument("--min-duration", type=float, default=0.0,
                            metavar="SECONDS",
                            help="drop shots shorter than this "
                                 "(default 0; keeps every element)")
    p_shotlist.add_argument("--kind", choices=KINDS, default=None,
                            help="keep only elements of this kind "
                                 "(default: text, rect and circle)")
    p_shotlist.add_argument("--json", action="store_true",
                            help="print the export summary (or the "
                                 "error) as JSON; needs -o")


    p_svg = sub.add_parser(
        "svg",
        help="export a scene as an animated SVG (scalable vector "
             "preview with SMIL timing, motion and fades; no "
             "JavaScript, no ffmpeg; --at exports a static vector "
             "poster of one instant; without -o the SVG prints "
             "to stdout)")
    p_svg.add_argument("scene", help="scene .html file")
    p_svg.add_argument("-o", "--output", default=None,
                       help="output .svg (default: print to stdout)")
    p_svg.add_argument("--width", type=int, default=None, metavar="PX",
                       help="output width in pixels, aspect ratio "
                            "kept (default: the scene width; the "
                            "viewBox stays native so it scales)")
    p_svg.add_argument("--loop", type=int, default=0, metavar="N",
                       help="loop count (default 0 = loop forever; "
                            "N loops N more times after the first "
                            "play, then freezes on the last frame)")
    p_svg.add_argument("--at", type=float, default=None,
                       metavar="SECONDS",
                       help="export a static snapshot of this "
                            "instant instead of an animation "
                            "(0 <= seconds < duration)")
    p_svg.add_argument("--transparent", action="store_true",
                       help="omit the background rect, for "
                            "compositing over a page")
    p_svg.add_argument("--title", default=None, metavar="TEXT",
                       help="accessible title for the SVG "
                            "(default: reelcrew scene)")
    p_svg.add_argument("--json", action="store_true",
                       help="print the export summary (or the "
                            "error) as JSON; needs -o")

    p_palette = sub.add_parser(
        "palette",
        help="list a scene's colours (background first, then by "
             "screen time) with roles and WCAG contrast against "
             "the background; low-contrast text is flagged")
    p_palette.add_argument("scene", help="scene .html file")
    p_palette.add_argument("-o", "--output", default=None,
                           help="write to this file instead of stdout")
    p_palette.add_argument("--format", choices=PALETTE_FORMATS,
                           default="text",
                           help="output format (default text)")

    p_timeline = sub.add_parser(
        "timeline",
        help="render a JSON timeline of scenes to one MP4 "
             "(per-scene duration overrides and crossfades; "
             "scene paths are relative to the timeline file)")
    p_timeline.add_argument("timeline", help="timeline .json file")
    p_timeline.add_argument("-o", "--output", required=True,
                            help="output .mp4")
    _add_audio_args(p_timeline)
    _add_caption_args(p_timeline)

    p_batch = sub.add_parser(
        "batch",
        help="render many scenes to many MP4s from one JSON manifest "
             "({\"jobs\": [{\"scene\": ..., \"output\": ...}, ...]} with "
             "optional defaults and per-job fps/width/duration/audio/"
             "captions; paths are relative to the manifest file; "
             "every job is validated before any rendering, and "
             "outputs land only when every job succeeds)")
    p_batch.add_argument("manifest", help="batch manifest .json file")
    p_batch.add_argument("--dry-run", action="store_true",
                         help="validate every job and print the plan; "
                              "write nothing (no ffmpeg needed)")
    p_batch.add_argument("--json", action="store_true",
                         help="print the summary (or the error) as JSON")

    p_beats = sub.add_parser(
        "beats",
        help="plan beat landings for a film cut to music "
             "(each beat rounded once from its absolute time; "
             "optional settle hold budgeted before each landing)")
    p_beats.add_argument("--bpm", type=float, required=True,
                         help="music tempo in beats per minute")
    p_beats.add_argument("--duration", type=float, required=True,
                         help="film duration in seconds")
    p_beats.add_argument("--fps", type=float, default=24,
                         help="film frame rate (default 24)")
    p_beats.add_argument("--offset", type=float, default=0.0,
                         help="seconds from film start to beat 0 "
                              "(default 0)")
    p_beats.add_argument("--settle", type=float, default=0.0,
                         help="still hold in seconds to budget before "
                              "each landing (default 0)")
    p_beats.add_argument("--every", type=float, default=1.0,
                         help="land every N beats (default 1; 0.5 = "
                              "eighth notes, 4 = one per bar)")
    p_beats.add_argument("--json", action="store_true",
                         help="print the plan as JSON")

    args = parser.parse_args(argv)
    if args.command == "frames":
        return _run_frames(args)
    if args.command == "avif":
        return _run_avif(args)
    if args.command == "webm":
        return _run_webm(args)
    if args.command == "mov":
        return _run_mov(args)
    if args.command == "soundtrack":
        return _run_soundtrack(args)
    if args.command == "waveform":
        return _run_waveform(args)
    if args.command == "loudness":
        return _run_loudness(args)
    if args.command == "normalize":
        return _run_normalize(args)
    if args.command == "silence":
        return _run_silence(args)
    if args.command == "peaks":
        return _run_peaks(args)
    if args.command == "crest":
        return _run_crest(args)
    if args.command == "stereo":
        return _run_stereo(args)
    if args.command == "offset":
        return _run_offset(args)
    if args.command == "clipping":
        return _run_clipping(args)
    if args.command == "spectrum":
        return _run_spectrum(args)
    if args.command == "zerocross":
        return _run_zerocross(args)
    if args.command == "envelope":
        return _run_envelope(args)
    if args.command == "pitch":
        return _run_pitch(args)
    if args.command == "tempo":
        return _run_tempo(args)
    if args.command == "key":
        return _run_key(args)
    if args.command == "spritesheet":
        return _run_spritesheet(args)
    if args.command == "captions":
        return _run_captions(args)
    if args.command == "chapters":
        return _run_chapters(args)
    if args.command == "transcript":
        return _run_transcript(args)
    if args.command == "shotlist":
        return _run_shotlist(args)
    if args.command == "svg":
        return _run_svg(args)
    if args.command == "palette":
        return _run_palette(args)
    if args.command == "batch":
        return _run_batch(args.manifest, args.dry_run, args.json)
    if args.command == "check":
        return _run_check(args.scene, args.json, args.strict)
    if args.command == "beats":
        try:
            landings = plan_beats(args.duration, args.bpm, args.fps,
                                  offset=args.offset, settle=args.settle,
                                  every=args.every)
        except BeatError as exc:
            print(f"reelcrew: error: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps({
                "bpm": args.bpm, "duration": args.duration,
                "fps": args.fps, "offset": args.offset,
                "settle": args.settle, "every": args.every,
                "landings": [landing.to_dict() for landing in landings],
            }, indent=2))
        else:
            for landing in landings:
                line = (f"beat {landing.beat:g} at {landing.time:.3f}s "
                        f"-> frame {landing.frame} "
                        f"({landing.frame_time:.3f}s, "
                        f"error {landing.error_ms:+.1f}ms)")
                if landing.settle_frames:
                    line += (f"; motion ends by frame "
                             f"{landing.motion_end_frame} "
                             f"({landing.settle_frames}-frame settle"
                             + ("" if landing.settle_fits
                                else ", DOES NOT FIT") + ")")
                print(line)
            print(f"beats: {len(landings)} landing(s) at {args.bpm:g} "
                  f"BPM, {args.fps:g} fps over {args.duration:g}s")
        return 0
    try:
        if args.command == "timeline":
            track = _audio_from_args(args)
            timeline = load_timeline(args.timeline)
            result = render_timeline(timeline, args.output, audio=track,
                                     captions=_captions_from_args(args))
            fades = ", ".join(f"{e.crossfade:g}s" for e in timeline.entries[:-1])
            print(f"wrote {result.output} "
                  f"({result.width}x{result.height}, {result.fps} fps, "
                  f"{result.frames} frames, {result.duration:g}s, "
                  f"{result.scenes} scenes"
                  + (f", crossfades {fades}" if fades else "")
                  + _audio_note(result.audio)
                  + _caption_note(result.captions) + ")")
            return 0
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
        if args.command == "sheet":
            sheet = export_sheet(
                scene, args.output, count=args.count,
                times=(parse_sheet_times(args.at)
                       if args.at is not None else None),
                columns=args.cols, width=args.width, gap=args.gap,
                labels=not args.no_labels,
                background=args.background,
                captions=_captions_from_args(args))
            times = ", ".join(f"{t:g}s" for t in sheet.times)
            print(f"wrote {sheet.output} "
                  f"({sheet.width}x{sheet.height} PNG, {sheet.count} "
                  f"tiles, {sheet.columns}x{sheet.rows} grid, "
                  f"tiles {sheet.tile_width}x{sheet.tile_height}, "
                  f"{sheet.size_bytes / 1024:.1f} KiB; "
                  f"frames {list(sheet.frame_indices)} at {times}"
                  + _caption_note(sheet.captions) + ")")
            return 0
        if args.command == "frame":
            still = export_still(scene, args.output, at=args.at,
                                 frame=args.frame,
                                 fraction=args.fraction,
                                 width=args.width,
                                 captions=_captions_from_args(args))
            print(f"wrote {still.output} "
                  f"({still.width}x{still.height} PNG, frame "
                  f"{still.frame_index} at {still.time:g}s, "
                  f"{still.size_bytes / 1024:.1f} KiB"
                  + _caption_note(still.captions) + ")")
            return 0
        if args.command == "gif":
            gif = export_gif(scene, args.output, fps=args.fps,
                             width=args.width, loop=args.loop,
                             colors=args.colors, dither=args.dither,
                             start=args.start, duration=args.duration)
            loop_note = ("loops forever" if gif.loop == 0
                         else f"loops {gif.loop} time(s)")
            print(f"wrote {gif.output} "
                  f"({gif.width}x{gif.height} GIF, {gif.fps:g} fps, "
                  f"{gif.frames} frames, {gif.duration:g}s, "
                  f"{loop_note}, {gif.size_bytes / 1024:.1f} KiB)")
            return 0
        if args.command == "webp":
            webp = export_webp(scene, args.output, fps=args.fps,
                               width=args.width, loop=args.loop,
                               quality=args.quality,
                               lossless=args.lossless,
                               preset=args.preset, start=args.start,
                               duration=args.duration,
                               captions=_captions_from_args(args))
            loop_note = ("loops forever" if webp.loop == 0
                         else f"loops {webp.loop} time(s)")
            quality_note = ("lossless" if webp.lossless
                            else f"quality {webp.quality}")
            print(f"wrote {webp.output} "
                  f"({webp.width}x{webp.height} WebP, {webp.fps:g} fps, "
                  f"{webp.frames} frames, {webp.duration:g}s, "
                  f"{loop_note}, {quality_note}, {webp.preset} preset, "
                  f"{webp.size_bytes / 1024:.1f} KiB"
                  + _caption_note(webp.captions) + ")")
            return 0
        if args.command == "apng":
            apng = export_apng(scene, args.output, fps=args.fps,
                               width=args.width, loop=args.loop,
                               compression=args.compression,
                               start=args.start, duration=args.duration,
                               captions=_captions_from_args(args))
            loop_note = ("loops forever" if apng.loop == 0
                         else f"loops {apng.loop} time(s)")
            print(f"wrote {apng.output} "
                  f"({apng.width}x{apng.height} APNG, {apng.fps:g} fps, "
                  f"{apng.frames} frames, {apng.duration:g}s, "
                  f"{loop_note}, lossless, "
                  f"compression {apng.compression}, "
                  f"{apng.size_bytes / 1024:.1f} KiB"
                  + _caption_note(apng.captions) + ")")
            return 0
        result = render(scene, args.output, audio=_audio_from_args(args),
                        captions=_captions_from_args(args))
        print(f"wrote {result.output} "
              f"({result.width}x{result.height}, {result.fps} fps, "
              f"{result.frames} frames, {result.duration:g}s"
              + _audio_note(result.audio)
              + _caption_note(result.captions) + ")")
        return 0
    except (SceneError, RenderError, StoryboardError, TimelineError,
            AudioError, CaptionError, GifError, StillError, WebpError, ApngError,
            SheetError) as exc:
        print(f"reelcrew: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
