"""Loudness-normalized soundtrack export (stdlib + ffmpeg).

The loudness command measures a scene's fitted soundtrack and
reports the gain a target would need; this command applies
that gain: it exports the fitted track -- trimmed, padded
with silence (or looped), volume-adjusted and faded to the
scene (or to a ``start``/``duration`` trim window of it),
exactly as it sits under the film -- loudness-normalized to
a target integrated loudness (default -14 LUFS, the level
most streaming/video platforms aim for), so the exported
file lands at the platform level without a separate
mastering step.

Two passes over the same fitting, so the numbers and the
file always describe the same track: first the fitted track
is measured (see :mod:`reelcrew.loudness` -- K-weighted,
gated, approximate LUFS plus a true-peak estimate), then it
is encoded with one extra constant gain.  The gain is the
target minus the measured loudness, capped so the estimated
true peak after the gain never exceeds a ceiling (default
-1 dBTP): a quiet-but-peaky track is lifted only as far as
its peaks allow, and a track whose peaks already sit above
the ceiling is pulled down to it even when that moves it
away from the target.  The report says whether the ceiling
capped the gain, so a file that misses the target on
purpose is never mistaken for one that hit it.  The
after-loudness and after-peak numbers are estimates (the
measured values plus the applied gain; a lossy MP3 encode
can nudge peaks slightly), labelled as such.

Formats and options match the soundtrack export -- ``wav`` /
``flac`` / ``mp3`` by output extension, ``bit_depth`` for
WAV/FLAC, ``bitrate`` for MP3, ``sample_rate``, ``channels``,
``title`` -- except the sample rates are the loudness
measurement's set, since the track is measured at the rate
it is exported at.  With no audio track the export is the
exact-length silence placeholder: no gain can normalize
silence, so it is exported unchanged with a gain of 0 dB and
null loudness numbers, never a fake floor.

Everything is validated before any output is touched, and
the encode goes to a temporary file in the output folder
that is moved into place only on success, so a failed
export never leaves a partial file behind and never
clobbers a previous one (or the source audio file).
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .audio import AudioTrack, audio_filter, audio_input_args
from .loudness import LoudnessError, measure_loudness
from .loudness import SAMPLE_RATES as _LOUDNESS_SAMPLE_RATES
from .scene import Scene
from .soundtrack import (FORMATS, SoundtrackError, SoundtrackPlan,
                         infer_soundtrack_format, soundtrack_plan)

__all__ = ["NormalizeError", "NormalizePlan", "NormalizeResult",
           "normalize_plan", "build_normalize_command",
           "export_normalized", "gain_for_target",
           "FORMATS", "SAMPLE_RATES", "DEFAULT_SAMPLE_RATE",
           "DEFAULT_TARGET_LUFS", "DEFAULT_TRUE_PEAK_CEILING_DB"]

# The measurement rates: the track is measured at the rate it
# is exported at, so these are the loudness command's rates.
SAMPLE_RATES = _LOUDNESS_SAMPLE_RATES
DEFAULT_SAMPLE_RATE = 48000
DEFAULT_TARGET_LUFS = -14.0
DEFAULT_TRUE_PEAK_CEILING_DB = -1.0
# A ceiling above 0 dBTP would license clipping; a target
# outside the loudness command's range is not measurable.
MIN_TARGET_LUFS = -70.0
MAX_TARGET_LUFS = 0.0
MIN_CEILING_DB = -20.0
MAX_CEILING_DB = 0.0


class NormalizeError(ValueError):
    """Raised when normalize options are invalid or encoding fails."""


@dataclass
class NormalizePlan:
    """A validated normalize export: soundtrack plan + targets."""

    soundtrack: SoundtrackPlan
    target_lufs: float = DEFAULT_TARGET_LUFS
    true_peak_ceiling_db: float = DEFAULT_TRUE_PEAK_CEILING_DB

    @property
    def format(self) -> str:
        return self.soundtrack.format

    @property
    def start(self) -> float:
        return self.soundtrack.start

    @property
    def duration(self) -> float:
        return self.soundtrack.duration

    @property
    def sample_rate(self) -> int:
        return self.soundtrack.sample_rate

    @property
    def channels(self) -> int:
        return self.soundtrack.channels

    @property
    def bit_depth(self) -> int | None:
        return self.soundtrack.bit_depth

    @property
    def bitrate(self) -> int | None:
        return self.soundtrack.bitrate

    @property
    def title(self) -> str | None:
        return self.soundtrack.title

    @property
    def audio(self) -> AudioTrack | None:
        return self.soundtrack.audio

    @property
    def samples(self) -> int:
        """Samples per channel in the finished export."""
        return self.soundtrack.samples

    @property
    def codec(self) -> str:
        """ffmpeg encoder name for the plan's format/depth."""
        return self.soundtrack.codec


@dataclass
class NormalizeResult:
    output: Path
    format: str
    codec: str
    duration: float       # seconds the export plays for
    start: float
    sample_rate: int
    channels: int
    bit_depth: int | None
    bitrate: int | None
    title: str | None
    size_bytes: int
    target_lufs: float
    true_peak_ceiling_db: float
    # Measured on the fitted track before the gain; None when
    # the track is digital silence (no gain can reach a
    # target from silence, and no fake floor is reported).
    measured_lufs_before: float | None
    # measured + applied gain; an estimate, not a re-measure
    # of the encoded file.
    estimated_lufs_after: float | None
    applied_gain_db: float
    gain_capped: bool     # the ceiling limited the gain
    true_peak_before_dbfs: float | None
    estimated_true_peak_after_dbfs: float | None
    silent: bool
    audio: AudioTrack | None = None

    def to_dict(self) -> dict:
        return {
            "ok": True,
            "output": str(self.output),
            "format": self.format,
            "codec": self.codec,
            "duration": self.duration,
            "start": self.start,
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "bit_depth": self.bit_depth,
            "bitrate": self.bitrate,
            "title": self.title,
            "size_bytes": self.size_bytes,
            "target_lufs": self.target_lufs,
            "true_peak_ceiling_db": self.true_peak_ceiling_db,
            "measured_lufs_before": self.measured_lufs_before,
            "estimated_lufs_after": self.estimated_lufs_after,
            "applied_gain_db": self.applied_gain_db,
            "gain_capped": self.gain_capped,
            "true_peak_before_dbfs": self.true_peak_before_dbfs,
            "estimated_true_peak_after_dbfs":
                self.estimated_true_peak_after_dbfs,
            "silent": self.silent,
            "audio": (self.audio.to_dict()
                      if self.audio is not None else None),
        }


def _check_number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise NormalizeError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise NormalizeError(
            f"{name} must be a finite number, got {value}")
    return value


def _check_target(value) -> float:
    value = _check_number("target", value)
    if not MIN_TARGET_LUFS <= value <= MAX_TARGET_LUFS:
        raise NormalizeError(
            f"target must be {MIN_TARGET_LUFS:g}..{MAX_TARGET_LUFS:g} "
            f"LUFS, got {value:g}")
    return value


def _check_ceiling(value) -> float:
    value = _check_number("true-peak-ceiling", value)
    if not MIN_CEILING_DB <= value <= MAX_CEILING_DB:
        raise NormalizeError(
            f"true-peak-ceiling must be {MIN_CEILING_DB:g}.."
            f"{MAX_CEILING_DB:g} dBTP, got {value:g}")
    return value


def normalize_plan(scene: Scene, format: str = "wav",
                   start: float = 0.0, duration: float | None = None,
                   audio: AudioTrack | None = None,
                   sample_rate: int = DEFAULT_SAMPLE_RATE,
                   channels: int = 2,
                   bit_depth: int | None = None,
                   bitrate: int | None = None,
                   title: str | None = None,
                   target_lufs: float = DEFAULT_TARGET_LUFS,
                   true_peak_ceiling_db: float =
                   DEFAULT_TRUE_PEAK_CEILING_DB) -> NormalizePlan:
    """Validate normalize options against ``scene``; pure.

    Format/trim/audio validation is the soundtrack export's
    (see :func:`reelcrew.soundtrack.soundtrack_plan`), except
    ``sample_rate`` must be a rate the loudness measurement
    supports, since the track is measured at the export rate.
    ``target_lufs`` is -70..0 and ``true_peak_ceiling_db``
    -20..0 dBTP.
    """
    if not isinstance(scene, Scene):
        raise NormalizeError(
            f"scene must be a Scene, got {type(scene).__name__}")
    target_lufs = _check_target(target_lufs)
    true_peak_ceiling_db = _check_ceiling(true_peak_ceiling_db)
    if isinstance(sample_rate, bool) \
            or not isinstance(sample_rate, int) \
            or sample_rate not in SAMPLE_RATES:
        raise NormalizeError(
            f"sample-rate must be one of "
            f"{', '.join(str(r) for r in SAMPLE_RATES)}, "
            f"got {sample_rate!r}")
    try:
        soundtrack = soundtrack_plan(
            scene, format=format, start=start, duration=duration,
            audio=audio, sample_rate=sample_rate, channels=channels,
            bit_depth=bit_depth, bitrate=bitrate, title=title)
    except SoundtrackError as exc:
        raise NormalizeError(str(exc)) from exc
    return NormalizePlan(soundtrack=soundtrack,
                         target_lufs=target_lufs,
                         true_peak_ceiling_db=true_peak_ceiling_db)


def gain_for_target(measured_lufs: float | None,
                    true_peak_dbfs: float | None,
                    target_lufs: float,
                    true_peak_ceiling_db: float) -> tuple[float, bool]:
    """Gain that hits ``target_lufs`` under the peak ceiling.

    Returns ``(gain_db, capped)``.  The wanted gain is
    ``target - measured``; the ceiling allows at most
    ``ceiling - true_peak``.  When the wanted gain is more
    than the ceiling allows -- including a track whose peaks
    already sit above the ceiling, where the allowed gain is
    negative -- the allowed gain is applied and ``capped`` is
    True, so the estimated true peak after the gain lands
    exactly on the ceiling and never above it.  Silence
    (``measured_lufs`` is None) gets 0 dB, uncapped: no gain
    reaches a target from silence.
    """
    target_lufs = _check_target(target_lufs)
    true_peak_ceiling_db = _check_ceiling(true_peak_ceiling_db)
    if measured_lufs is None:
        return 0.0, False
    measured_lufs = _check_number("measured loudness", measured_lufs)
    wanted = target_lufs - measured_lufs
    if true_peak_dbfs is None:
        return wanted, False
    true_peak_dbfs = _check_number("true peak", true_peak_dbfs)
    allowed = true_peak_ceiling_db - true_peak_dbfs
    if wanted > allowed:
        return allowed, True
    return wanted, False


def _fmt(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def build_normalize_command(ffmpeg: str, plan: NormalizePlan,
                            gain_db: float,
                            output: str | Path) -> list[str]:
    """The exact ffmpeg command for a normalized encode (pure).

    The soundtrack export's fitting (or ``anullsrc`` silence
    with no track) plus one constant ``volume`` gain in dB,
    applied after the fitting so fades keep their shape and
    the measured loudness shifts by exactly the gain.  The
    gain is always written, even 0 dB, so the command a plan
    produces never depends on the measurement having found
    something to change.
    """
    gain_db = _check_number("gain", gain_db)
    gain_filter = f"volume={_fmt(gain_db)}dB"
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    if plan.audio is None:
        layout = "mono" if plan.channels == 1 else "stereo"
        cmd += ["-f", "lavfi", "-i",
                f"anullsrc=channel_layout={layout}"
                f":sample_rate={plan.sample_rate}",
                "-af", gain_filter]
    else:
        cmd += audio_input_args(plan.audio)
        cmd += ["-vn", "-af",
                audio_filter(plan.audio, plan.duration)
                + "," + gain_filter]
    cmd += ["-ac", str(plan.channels), "-ar", str(plan.sample_rate),
            "-c:a", plan.codec]
    if plan.format == "flac":
        # FLAC stores 24-bit samples in 32-bit words; name the
        # real depth so players/editors report it correctly.
        cmd += ["-sample_fmt", "s16" if plan.bit_depth == 16 else "s32",
                "-bits_per_raw_sample", str(plan.bit_depth)]
    if plan.format == "mp3":
        cmd += ["-b:a", f"{plan.bitrate}k"]
    if plan.title is not None:
        cmd += ["-metadata", f"title={plan.title}"]
    cmd += ["-t", _fmt(plan.duration), "-f", plan.format, str(output)]
    return cmd


def export_normalized(scene: Scene, output: str | Path,
                      format: str | None = None,
                      start: float = 0.0,
                      duration: float | None = None,
                      audio: AudioTrack | None = None,
                      sample_rate: int = DEFAULT_SAMPLE_RATE,
                      channels: int = 2,
                      bit_depth: int | None = None,
                      bitrate: int | None = None,
                      title: str | None = None,
                      target_lufs: float = DEFAULT_TARGET_LUFS,
                      true_peak_ceiling_db: float =
                      DEFAULT_TRUE_PEAK_CEILING_DB) -> NormalizeResult:
    """Export ``scene``'s fitted soundtrack, loudness-normalized.

    The format comes from the output extension (``.wav`` /
    ``.flac`` / ``.mp3``); an explicit ``format`` must agree
    with it.  Options are validated (see
    :func:`normalize_plan`) and ffmpeg is located before any
    output is touched; then the fitted track is measured,
    the capped gain computed, and the encode written to a
    temporary file beside the target and moved into place
    only when ffmpeg succeeds, so failures leave no partial
    file and keep any previous file intact.
    """
    out = Path(output)
    try:
        inferred = infer_soundtrack_format(out)
    except SoundtrackError as exc:
        raise NormalizeError(
            str(exc).replace("soundtrack output", "normalize output")
        ) from exc
    if format is not None and format != inferred:
        raise NormalizeError(
            f"format {format!r} does not match the output "
            f"extension .{inferred}; rename the output or drop "
            f"--format")
    plan = normalize_plan(scene, format=inferred, start=start,
                          duration=duration, audio=audio,
                          sample_rate=sample_rate, channels=channels,
                          bit_depth=bit_depth, bitrate=bitrate,
                          title=title, target_lufs=target_lufs,
                          true_peak_ceiling_db=true_peak_ceiling_db)
    if out.is_dir():
        raise NormalizeError(f"output path is a directory: {out}")
    if (plan.audio is not None
            and Path(plan.audio.path).resolve() == out.resolve()):
        raise NormalizeError(
            "output would overwrite the source audio file; "
            "choose a different -o path")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise NormalizeError(
            "ffmpeg not found on PATH; reelcrew needs ffmpeg to "
            "measure and encode a normalized soundtrack")
    try:
        measured = measure_loudness(
            scene, start=plan.start, duration=plan.duration,
            audio=plan.audio, channels=plan.channels,
            sample_rate=plan.sample_rate,
            target_lufs=plan.target_lufs)
    except LoudnessError as exc:
        raise NormalizeError(str(exc)) from exc
    gain_db, capped = gain_for_target(
        measured.integrated_lufs, measured.true_peak_dbfs,
        plan.target_lufs, plan.true_peak_ceiling_db)
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=out.name + ".", suffix=f".tmp.{plan.format}",
            dir=parent)
        os.close(fd)
    except OSError as exc:
        raise NormalizeError(
            f"cannot create output folder {parent}: {exc}") from exc
    tmp = Path(tmp_name)
    try:
        cmd = build_normalize_command(ffmpeg, plan, gain_db, tmp)
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE)
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", "replace")
            raise NormalizeError(
                f"ffmpeg failed: {stderr.strip() or 'unknown error'}")
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise NormalizeError(
                f"ffmpeg produced no output at {out}")
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    before = measured.integrated_lufs
    peak_before = measured.true_peak_dbfs
    return NormalizeResult(
        output=out, format=plan.format, codec=plan.codec,
        duration=plan.duration, start=plan.start,
        sample_rate=plan.sample_rate, channels=plan.channels,
        bit_depth=plan.bit_depth, bitrate=plan.bitrate,
        title=plan.title, size_bytes=out.stat().st_size,
        target_lufs=plan.target_lufs,
        true_peak_ceiling_db=plan.true_peak_ceiling_db,
        measured_lufs_before=before,
        estimated_lufs_after=(before + gain_db
                              if before is not None else None),
        applied_gain_db=gain_db, gain_capped=capped,
        true_peak_before_dbfs=peak_before,
        estimated_true_peak_after_dbfs=(
            peak_before + gain_db if peak_before is not None else None),
        silent=measured.silent, audio=plan.audio)
