"""Audio track support: one music/voice track muxed into the MP4.

A track is trimmed to the film's duration when it is longer and
padded with silence when it is shorter (or looped, with ``loop``),
so the audio always spans exactly the film -- never longer, never
cutting the picture short.  Volume (0-2, 1 = unchanged) and fade
in/out seconds are applied after trimming/padding, so a fade-out
always lands at the end of the film even when the source file is
shorter than the film.

Everything is validated before any rendering starts: the file must
exist, volume must be 0..2, fades must be >= 0 and together no
longer than the film.  Failures are plain errors naming the option.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

__all__ = ["AudioError", "AudioTrack", "audio_filter", "audio_input_args",
           "make_audio_track", "parse_audio", "validate_audio"]


class AudioError(ValueError):
    """Raised when an audio track or its options are invalid."""


@dataclass(frozen=True)
class AudioTrack:
    """One audio file plus how it should sit under the film."""

    path: Path
    volume: float = 1.0
    fade_in: float = 0.0
    fade_out: float = 0.0
    loop: bool = False

    def __post_init__(self):
        object.__setattr__(self, "path", Path(self.path))

    def to_dict(self) -> dict:
        return {"file": str(self.path), "volume": self.volume,
                "fade_in": self.fade_in, "fade_out": self.fade_out,
                "loop": self.loop}


def _number(value, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AudioError(f"{where} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise AudioError(f"{where} must be a finite number, got {value!r}")
    return number


def validate_audio(track: AudioTrack, duration: float) -> AudioTrack:
    """Check ``track`` against a film of ``duration`` seconds.

    Returns the track unchanged so callers can validate inline.
    Raises :class:`AudioError` with a plain message on any problem;
    called before rendering so a bad track writes no output.
    """
    if not isinstance(track, AudioTrack):
        raise AudioError(
            f"audio must be an AudioTrack, got {type(track).__name__}")
    duration = _number(duration, "film duration")
    if duration <= 0:
        raise AudioError(f"film duration must be > 0, got {duration}")
    if not track.path.is_file():
        raise AudioError(f"audio file not found: {track.path}")
    if track.path.stat().st_size == 0:
        raise AudioError(f"audio file is empty: {track.path}")
    volume = _number(track.volume, "audio volume")
    if not 0 <= volume <= 2:
        raise AudioError(
            f"audio volume must be between 0 and 2 (1 = unchanged), "
            f"got {volume}")
    for name, fade in (("fade-in", track.fade_in),
                       ("fade-out", track.fade_out)):
        fade = _number(fade, f"audio {name}")
        if fade < 0:
            raise AudioError(f"audio {name} must be >= 0 seconds, "
                             f"got {fade}")
    if track.fade_in + track.fade_out > duration:
        raise AudioError(
            f"audio fade-in ({track.fade_in:g}s) plus fade-out "
            f"({track.fade_out:g}s) is longer than the film "
            f"({duration:g}s); shorten the fades")
    if not isinstance(track.loop, bool):
        raise AudioError(f"audio loop must be true or false, "
                         f"got {track.loop!r}")
    return track


def make_audio_track(path=None, volume=None, fade_in=None, fade_out=None,
                     loop=False) -> AudioTrack | None:
    """Build a track from CLI-style options (``None`` = not given).

    Returns ``None`` when no audio was requested at all.  Giving a
    modifier (volume/fades/loop) without a file is an error, so a
    typo never silently renders a silent film.
    """
    if path is None:
        given = [name for name, value in
                 (("--audio-volume", volume), ("--audio-fade-in", fade_in),
                  ("--audio-fade-out", fade_out)) if value is not None]
        if loop:
            given.append("--audio-loop")
        if given:
            raise AudioError(
                f"{', '.join(given)} given without --audio; "
                "add --audio PATH or drop the option")
        return None
    return AudioTrack(
        path=Path(path),
        volume=1.0 if volume is None else volume,
        fade_in=0.0 if fade_in is None else fade_in,
        fade_out=0.0 if fade_out is None else fade_out,
        loop=bool(loop))


_AUDIO_KEYS = {"file", "path", "volume", "fade_in", "fade_out", "loop"}


def parse_audio(data, base_dir: str | Path = ".") -> AudioTrack:
    """Validate a timeline JSON ``"audio"`` object into a track.

    ``file`` (alias ``path``) resolves relative to ``base_dir`` (the
    timeline file's folder), like scene paths.  Duration-dependent
    checks (fades vs film length) happen in :func:`validate_audio`
    once the film duration is known.
    """
    if not isinstance(data, dict):
        raise AudioError(
            'timeline "audio" must be an object like '
            '{"file": "music.mp3", "volume": 0.8}, got '
            f"{type(data).__name__}")
    unknown = sorted(set(data) - _AUDIO_KEYS)
    if unknown:
        raise AudioError(
            f'timeline "audio": unknown key(s) {", ".join(unknown)} '
            f"(allowed: {', '.join(sorted(_AUDIO_KEYS))})")
    name = data.get("file", data.get("path"))
    if not isinstance(name, str) or not name.strip():
        raise AudioError(
            'timeline "audio": missing required "file" (the audio path)')
    loop = data.get("loop", False)
    if not isinstance(loop, bool):
        raise AudioError(
            f'timeline "audio" loop must be true or false, got {loop!r}')
    track = AudioTrack(
        path=Path(base_dir) / name,
        volume=_number(data.get("volume", 1.0), 'timeline "audio" volume'),
        fade_in=_number(data.get("fade_in", 0.0),
                        'timeline "audio" fade_in'),
        fade_out=_number(data.get("fade_out", 0.0),
                         'timeline "audio" fade_out'),
        loop=loop)
    # File/range checks now (against a dummy long duration); the
    # fade-vs-film check runs again with the real duration.
    validate_audio(track, duration=max(track.fade_in + track.fade_out, 1.0))
    return track


def _fmt(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def audio_input_args(track: AudioTrack) -> list[str]:
    """ffmpeg input arguments for the track (looping is an input option)."""
    args = ["-stream_loop", "-1"] if track.loop else []
    return args + ["-i", str(track.path)]


def audio_filter(track: AudioTrack, duration: float) -> str:
    """ffmpeg audio filter chain fitting the track to ``duration``.

    Trim (or, when looping, cut the loop) at the film's end, pad
    with silence if the source ran out, then volume and fades --
    fade-out is anchored to the film's end, not the source's.
    """
    parts = [f"atrim=0:{_fmt(duration)}", "asetpts=PTS-STARTPTS",
             f"apad=whole_dur={_fmt(duration)}",
             f"volume={_fmt(track.volume)}"]
    if track.fade_in > 0:
        parts.append(f"afade=t=in:st=0:d={_fmt(track.fade_in)}")
    if track.fade_out > 0:
        start = max(0.0, duration - track.fade_out)
        parts.append(f"afade=t=out:st={_fmt(start)}:d={_fmt(track.fade_out)}")
    return ",".join(parts)
