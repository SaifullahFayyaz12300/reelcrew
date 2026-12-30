# Changelog

## 0.35.0 — 2026-12-30

- Musical key: `python3 -m reelcrew key scene.html --audio
  music.mp3` measures the estimated musical key of a
  scene's fitted soundtrack from its chromagram, on the
  exact track as it sits under the film (trimmed, padded
  with silence or looped, volume-adjusted and faded to the
  scene or a `--start`/`--duration` trim window). The track
  is cut into fixed FFT windows (`--fft-size`, default
  8192 samples, a power of two from 1024 to 65536; the
  last may be short and is zero-padded), each window is
  Hann-windowed and transformed, and every bin between
  50 and 5000 Hz adds its magnitude to the pitch class
  (C, C#, ..., B) its frequency falls in, folding every
  octave onto twelve classes, per channel and on the
  pooled scope, which for key is the mono mix (channels
  averaged frame by frame, so opposite-phase channels
  honestly cancel). The summed chroma, normalised to
  shares of the whole, is correlated against a major and
  a minor key profile for each tonic -- 24 candidate keys,
  the profiles weighting the tonic most, then the
  dominant, the mediant and the other scale degrees, with
  out-of-key classes low -- and the best fit is the
  estimated key, its correlation (0..1) the confidence,
  with the runner-up candidate and the margin over it
  reported too, so a relative major/minor pair fitting
  almost equally well reads as uncertain. Tonic names use
  sharp spelling (C# major, never Db). A key is reported
  only when the overall RMS reaches -50 dBFS, the best
  correlation reaches 0.6, at least three pitch classes
  hold a real share (5% each) of the chroma, no single
  class holds more than half of it, the strongest class
  stands clear of a flat chroma, and the winner beats the
  runner-up by a real margin, so silence, DC, noise, a
  steady single tone or drone, a bare power chord and a
  chromatic wash report no key: key, tonic, mode,
  runner-up and margin are `null` in JSON, an empty CSV
  field, never made up, while the confidence still shows
  the best correlation found when there was one to
  measure. Per channel and pooled it also reports the
  window count, sample peak and overall RMS, the twelve
  pitch-class shares, how many classes hold a real share,
  and the strongest class with its share. The verdict
  names the pooled reading (`silence`, `no-key`,
  `uncertain-key` under 0.85 confidence or a margin under
  0.08, else `clear-key`). A key estimate summarises the
  whole scanned window, so music that modulates reads as
  whichever key dominates; trim to ask about one section.
  `--channels` and `--sample-rate` match the loudness
  command, whose decode is shared so the fitting can
  never drift. With no `--audio` the exact-length silence
  placeholder reports honest zeros; a missing or
  undecodable `--audio` file is an error. The summary
  prints as text, the full data as JSON with `--json`,
  and/or to a `-o` report file (`.json` full data, `.csv`
  one row per scope with the chroma shares as columns,
  `.txt` summary) landed via a temporary file moved into
  place only on success, with scene/source-audio
  overwrite refusal. New module `reelcrew/key.py` (its
  error type is `MusicalKeyError`, never shadowing
  Python's own `KeyError`); Python API: `measure_key()`,
  `key_pcm()`, `key_plan()`, `build_key_command()`,
  `format_key_report()`, `format_key_csv()`,
  `infer_key_format()`, `key_verdict()`, `KeyPlan`,
  `ChannelKey`, `KeyResult`, `MusicalKeyError`,
  `KEY_REPORT_FORMATS`, `KEY_SAMPLE_RATES`,
  `KEY_DEFAULT_FFT_SIZE`, `KEY_MIN_FFT_SIZE`,
  `KEY_MAX_FFT_SIZE`, `KEY_MIN_FREQUENCY`,
  `KEY_MAX_FREQUENCY`, `KEY_NOTE_NAMES`,
  `KEY_MAJOR_PROFILE`, `KEY_MINOR_PROFILE`,
  `KEY_MIN_CONFIDENCE`, `KEY_CLEAR_CONFIDENCE`,
  `KEY_CLEAR_MARGIN`, `KEY_MIN_MARGIN`,
  `KEY_LEVEL_THRESHOLD_DBFS`, `KEY_SIGNIFICANT_SHARE`,
  `KEY_MIN_PITCH_CLASSES`, `KEY_MIN_DOMINANT_SHARE`,
  `KEY_MAX_DOMINANT_SHARE`.
- Tests for plan defaults/trim and validation (including
  the FFT-size refusals), silence/fitted command shape,
  known major keys (C, G, D, F# and A# by sharp spelling)
  and minor keys (A, D, E, B) from I-IV-V-I and i-iv-V-i
  chord progressions, relative major/minor told apart,
  C-major statistics (chroma shares summing to one,
  runner-up and margin), harmonic-rich and bass-weighted
  chords, major/minor scale melodies, a single triad
  reading uncertain rather than clear,
  silence/steady-tone/harmonic-tone/power-chord/noise/DC/
  quiet/chromatic no-key honesty, stereo channels
  differing, opposite-phase channels cancelling in the
  mono mix, FFT sizes across the range, a partial last
  window, the chroma band capped at Nyquist, verdict band
  edges, the no-audio silence, fitted audio chords then
  padding, missing-audio error, looped fitted audio,
  JSON/CSV/text report files, extension and overwrite
  refusals, previous-report preservation on decode
  failure, parent-folder creation, and CLI
  text/JSON/errors.

## 0.34.0 — 2026-12-30

- Tempo: `python3 -m reelcrew tempo scene.html --audio
  music.mp3` measures the estimated tempo of a scene's
  fitted soundtrack from its onset-energy envelope, on the
  exact track as it sits under the film (trimmed, padded
  with silence or looped, volume-adjusted and faded to the
  scene or a `--start`/`--duration` trim window). The track
  is cut into fixed windows (`--window`, default 0.01s; the
  last may be short, more than a million windows refused,
  and a window too wide to hold two hops per beat at the
  fastest searched tempo refused) and each window's RMS
  level is taken per channel and on the pooled scope, which
  for tempo is the mono mix (channels averaged frame by
  frame, so opposite-phase channels honestly cancel). The
  onset flux is the positive RMS jump from the previous
  window, with jumps under 5% of the loudest window's level
  gated to zero so a steady tone's RMS ripple and a noise
  bed's jitter do not fake onsets (the first window has no
  predecessor and contributes no onset); the flux is lightly
  smoothed and autocorrelated over the lags matching
  `--min-bpm`..`--max-bpm` (default 40..240 BPM), and the
  shortest lag reaching 90% of the best correlation is the
  beat period -- not half the tempo at the double lag --
  with parabolic interpolation for a sub-window period.
  Strong offbeats can still read at double the felt tempo,
  which narrowing `--max-bpm` settles. Per channel and
  pooled it reports the window count, the onset count
  (local flux peaks at least a quarter as strong as the
  strongest), sample peak and overall RMS, and the
  estimated BPM, beat interval in seconds, how many beats
  the scanned length holds, and the confidence (the
  autocorrelation at the beat lag, 0..1). A tempo is
  reported only when the overall RMS reaches -50 dBFS and
  confidence reaches 0.3, so silence, a steady tone, DC and
  noise report no tempo: BPM, beat interval and beat count
  are `null` in JSON, an empty CSV field, never made up,
  while the confidence still shows the best correlation
  found when there was one to measure. The verdict names
  the pooled reading (`silence`, `no-tempo`,
  `uncertain-tempo` under 0.6 confidence, else
  `steady-tempo`). `--channels` and `--sample-rate` match
  the loudness command, whose decode is shared so the
  fitting can never drift. With no `--audio` the
  exact-length silence placeholder reports honest zeros; a
  missing or undecodable `--audio` file is an error. The
  summary prints as text, the full data as JSON with
  `--json`, and/or to a `-o` report file (`.json` full
  data, `.csv` one row per scope, `.txt` summary) landed
  via a temporary file moved into place only on success,
  with scene/source-audio overwrite refusal. New module
  `reelcrew/tempo.py`; Python API: `measure_tempo()`,
  `tempo_pcm()`, `tempo_plan()`, `build_tempo_command()`,
  `format_tempo_report()`, `format_tempo_csv()`,
  `infer_tempo_format()`, `tempo_verdict()`, `TempoPlan`,
  `ChannelTempo`, `TempoResult`, `TempoError`,
  `TEMPO_REPORT_FORMATS`, `TEMPO_SAMPLE_RATES`,
  `TEMPO_DEFAULT_WINDOW`, `TEMPO_MAX_WINDOWS`,
  `TEMPO_DEFAULT_MIN_BPM`, `TEMPO_DEFAULT_MAX_BPM`,
  `TEMPO_MIN_CONFIDENCE`, `TEMPO_STEADY_CONFIDENCE`,
  `TEMPO_ONSET_THRESHOLD_DBFS`, `TEMPO_ONSET_GATE_FRACTION`.
- Tests for plan defaults/trim and validation (including
  the window, BPM-range and million-window refusals),
  silence/fitted command shape, known click tracks across
  the range (45 BPM not read at half tempo, 90/128/174 BPM
  periods between windows, 120 and 200 BPM, beat interval
  and beat count), weaker offbeats keeping the beat,
  amplitude-modulated pulses, silence/steady-tone/DC/noise/
  quiet/irregular/too-short no-tempo honesty, stereo
  channels differing, opposite-phase channels cancelling in
  the mono mix, a custom BPM range, partial last and
  oversized windows, verdict band edges, the no-audio
  silence, fitted audio clicks then padding, missing-audio
  error, looped fitted audio, JSON/CSV/text report files,
  extension and overwrite refusals, previous-report
  preservation on decode failure, parent-folder creation,
  and CLI text/JSON/errors.

## 0.33.0 — 2026-12-30

- Fundamental pitch: `python3 -m reelcrew pitch scene.html
  --audio music.mp3` measures the fundamental pitch of a
  scene's fitted soundtrack by autocorrelation -- the
  repeating period a listener hears as a note -- on the
  exact track as it sits under the film (trimmed, padded
  with silence or looped, volume-adjusted and faded to the
  scene or a `--start`/`--duration` trim window). The track
  is cut into fixed windows (`--window`, default 0.05s; the
  last may be short, more than a million windows refused,
  and a window too short to hold two periods of the lowest
  searched pitch refused) and each window is pitch-tracked
  per channel and on the pooled scope, which for pitch is
  the mono mix (channels averaged frame by frame, so
  opposite-phase channels honestly cancel). In each window
  the mean is removed, the window is block-averaged down
  towards about 12 kHz, and the autocorrelation is read as
  a YIN-style cumulative-mean normalised difference over
  the lags matching `--min-frequency`..`--max-frequency`
  (default 50..1000 Hz): the first difference dip under
  0.1, descended to its local minimum, is the period, so a
  low tone is neither read at the shortest lag nor an
  octave low, with parabolic interpolation for a sub-sample
  period. A window is voiced only when its RMS reaches
  -50 dBFS and its confidence (overlap-normalised
  autocorrelation at the winning lag, 0..1) reaches 0.5, so
  silence, DC and noise report no pitch. Per channel and
  pooled it reports the window count, voiced windows and
  percentage, sample peak and overall RMS, and over the
  voiced windows the median, mean, smallest and largest
  pitch in Hz, the pitch range in semitones, and the mean,
  median, smallest and largest confidence, plus the nearest
  equal-tempered note to the median pitch (A4 = 440 Hz)
  with its MIDI number and cents offset; with no voiced
  window every pitch number is `null` in JSON, an empty CSV
  field, never made up. The verdict names the pooled
  reading (`silence`, `unvoiced`, `sparse-pitch` under 25%
  voiced, `intermittent-pitch` under 75%, then
  `steady-pitch` within a semitone or `varying-pitch`).
  `--channels` and `--sample-rate` match the loudness
  command, whose decode is shared so the fitting can never
  drift. With no `--audio` the exact-length silence
  placeholder reports honest zeros; a missing or
  undecodable `--audio` file is an error. The summary
  prints as text, the full data as JSON with `--json`,
  and/or to a `-o` report file (`.json` full data, `.csv`
  one row per scope, `.txt` summary) landed via a temporary
  file moved into place only on success, with
  scene/source-audio overwrite refusal. New module
  `reelcrew/pitch.py`; Python API: `measure_pitch()`,
  `pitch_pcm()`, `pitch_plan()`, `build_pitch_command()`,
  `format_pitch_report()`, `format_pitch_csv()`,
  `infer_pitch_format()`, `pitch_verdict()`,
  `note_for_frequency()`, `PitchPlan`, `ChannelPitch`,
  `PitchResult`, `PitchError`, `PITCH_REPORT_FORMATS`,
  `PITCH_SAMPLE_RATES`, `PITCH_DEFAULT_WINDOW`,
  `PITCH_MAX_WINDOWS`, `PITCH_DEFAULT_MIN_FREQUENCY`,
  `PITCH_DEFAULT_MAX_FREQUENCY`, `PITCH_MIN_CONFIDENCE`,
  `PITCH_VOICED_THRESHOLD_DBFS`, `PITCH_NOTE_NAMES`.
- Tests for plan defaults/trim and validation (including
  the window, frequency-range and million-window
  refusals), silence/fitted command shape, known tones
  across the range (low 55 Hz not read at the shortest lag
  or an octave off, 440 Hz as A4, 880 Hz, middle C),
  harmonic-rich sawtooth/square tones, a two-note track
  (min/max/median, varying verdict), tone-then-silence
  voiced share, silence/DC/noise/quiet unvoiced honesty,
  stereo channels differing, opposite-phase channels
  cancelling in the mono mix, a custom frequency range,
  partial last and oversized windows, note naming and
  cents, verdict band edges, the no-audio silence, fitted
  audio tone then padding, missing-audio error, looped
  fitted audio, JSON/CSV/text report files, extension and
  overwrite refusals, previous-report preservation on
  decode failure, parent-folder creation, and CLI
  text/JSON/errors.

## 0.32.0 — 2026-12-29

- Amplitude envelope: `python3 -m reelcrew envelope
  scene.html --audio music.mp3` measures the shape of a
  scene's fitted soundtrack's loudness over time -- the
  exact track as it sits under the film (trimmed, padded
  with silence or looped, volume-adjusted and faded to the
  scene or a `--start`/`--duration` trim window). The track
  is cut into fixed windows (`--window`, default 0.01s; the
  last may be short, more than a million windows refused)
  and each window's peak and RMS are measured per channel
  and pooled across channels (a pooled window's RMS is over
  every channel's samples in it). Per channel and pooled
  it reports the window count, sample peak and overall RMS,
  the mean, median, smallest and largest window RMS, the
  loudest window (largest window RMS, first on a tie) with
  its index, start/end times and peak, the attack character
  against the loudest window's RMS (the start of the first
  window reaching 90% of it, and the classic 10%-to-90%
  rise time, so a signal that starts loud attacks in 0s),
  the decay after the peak (the first window after the
  loudest at or below 10% of it, timed from the loudest
  window's start; `null` in JSON, an empty CSV field, when
  it never falls that far, never made up), the dynamic
  envelope range (largest over smallest non-silent window
  RMS in dB, so silence windows never make it infinite),
  and how many windows and what percentage sit below
  -40 dBFS window RMS, silence included. The verdict names
  the pooled dynamic range (`silence`, `steady` under 3 dB,
  `gentle` under 12 dB, `dynamic` under 30 dB,
  `wide-dynamic`). `--channels` and `--sample-rate` match
  the loudness command, whose decode is shared so the
  fitting can never drift. With no `--audio` the
  exact-length silence placeholder reports honest zeros; a
  missing or undecodable `--audio` file is an error. The
  summary prints as text, the full data as JSON with
  `--json`, and/or to a `-o` report file (`.json` full
  data, `.csv` one row per scope, `.txt` summary) landed
  via a temporary file moved into place only on success,
  with scene/source-audio overwrite refusal. New module
  `reelcrew/envelope.py`; Python API: `measure_envelope()`,
  `envelope_pcm()`, `envelope_plan()`,
  `build_envelope_command()`, `format_envelope_report()`,
  `format_envelope_csv()`, `infer_envelope_format()`,
  `envelope_verdict()`, `EnvelopePlan`, `ChannelEnvelope`,
  `EnvelopeResult`, `EnvelopeError`,
  `ENVELOPE_REPORT_FORMATS`, `ENVELOPE_SAMPLE_RATES`,
  `ENVELOPE_DEFAULT_WINDOW`, `ENVELOPE_MAX_WINDOWS`,
  `ENVELOPE_ATTACK_FRACTION`, `ENVELOPE_DECAY_FRACTION`,
  `ENVELOPE_QUIET_THRESHOLD_DBFS`.
- Tests for plan defaults/trim and validation (including
  the window and million-window refusals), silence/fitted
  command shape, a ramp-up-then-fall envelope with known
  attack/decay/dynamic-range/quiet numbers, a decaying
  exponential (instant attack, known decay point,
  wide-dynamic), a constant level and a constant tone
  (steady, no decay), silence honest zeros/nulls, stereo
  pooled windows pooling samples while channels differ,
  the -40 dBFS quiet threshold, partial last and oversized
  windows, loudest-at-end never decaying, verdict band
  edges, the no-audio silence, fitted audio decaying into
  its padding, stereo with a silent channel, missing-audio
  error, looped fitted audio staying loud, JSON/CSV/text
  report files, extension and overwrite refusals,
  previous-report preservation on decode failure,
  parent-folder creation, and CLI text/JSON/errors.

## 0.31.0 — 2026-12-29

- Zero crossings: `python3 -m reelcrew zerocross scene.html
  --audio music.mp3` measures how often a scene's fitted
  soundtrack's waveform crosses zero -- the exact track as
  it sits under the film (trimmed, padded with silence or
  looped, volume-adjusted and faded to the scene or a
  `--start`/`--duration` trim window). A crossing is a
  change of sign between nonzero samples: exact zeros are
  neither positive nor negative, so touching zero and
  returning to the same sign is not a crossing, while
  passing through a zero run to the other sign is exactly
  one, positioned by linear interpolation between the
  bracketing nonzero samples. Per channel and pooled across
  channels it reports the crossing count with its rising
  (negative to positive) and falling split, crossings per
  second, the implied frequency (half the crossing rate --
  exact for a pure tone, a roughness/noisiness reading for
  anything else) with its rate band (the spectrum command's
  sub/bass/low-mid/mid/high/air edges), the mean, shortest
  and longest interval between consecutive crossings, the
  first and last crossing times, the longest gap without a
  crossing (leading and trailing stretches included, so a
  scope that never crosses reports the whole window), and
  the RMS and sample peak. The pooled scope sums the
  channels' crossings and divides by the channel-seconds
  scanned, so its rate is the per-channel average --
  identical stereo pools to the same rate, never double --
  pooled intervals combine the channels' own intervals, and
  the pooled longest gap is the longest single-channel gap.
  The verdict names the pooled rate band (for example
  `low-mid-rate`); digital silence verdicts as `silence`
  and a non-silent signal that never crosses (DC offset,
  one-sided) as `no crossings`, with implied frequency and
  intervals `null` in JSON (an empty CSV field), never made
  up. `--channels` and `--sample-rate` match the loudness
  command, whose decode is shared so the fitting can never
  drift. With no `--audio` the exact-length silence
  placeholder reports honest zeros; a missing or
  undecodable `--audio` file is an error. The summary prints
  as text, the full data as JSON with `--json`, and/or to a
  `-o` report file (`.json` full data, `.csv` one row per
  scope, `.txt` summary) landed via a temporary file moved
  into place only on success, with scene/source-audio
  overwrite refusal. New module `reelcrew/zerocross.py`;
  Python API: `measure_zerocross()`, `zerocross_pcm()`,
  `zerocross_plan()`, `build_zerocross_command()`,
  `format_zerocross_report()`, `format_zerocross_csv()`,
  `infer_zerocross_format()`, `zerocross_verdict()`,
  `rate_band()`, `ZerocrossPlan`, `ChannelZerocross`,
  `ZerocrossResult`, `ZerocrossError`,
  `ZEROCROSS_REPORT_FORMATS`, `ZEROCROSS_SAMPLE_RATES`,
  `ZEROCROSS_RATE_BANDS`.
- Tests for plan defaults/trim and validation, silence/
  fitted command shape, known tones at 100/440/1000/6000 Hz
  (crossing count, rising/falling split, rate, implied
  frequency and band, mean/min/max interval, longest gap,
  first/last crossing), stereo pooled rate as the
  per-channel average and identical stereo pooling to the
  same rate, exact-zero handling and interpolation between
  unequal samples, silence and DC honest zeros/nulls, one
  crossing and alternating samples, a held stretch as the
  longest gap, RMS/peak, rate-band edges, the no-audio
  silence, fitted audio with a known tone, stereo channels
  differing, missing-audio error, looped fitted audio,
  JSON/CSV/text report files, extension and overwrite
  refusals, previous-report preservation on decode failure,
  parent-folder creation, and CLI text/JSON/errors.

## 0.30.0 — 2026-12-29

- Spectrum / frequency-band energy: `python3 -m reelcrew
  spectrum scene.html --audio music.mp3` measures where a
  scene's fitted soundtrack's energy lives in frequency --
  the exact track as it sits under the film (trimmed,
  padded with silence or looped, volume-adjusted and faded
  to the scene or a `--start`/`--duration` trim window).
  The fitted track is cut into non-overlapping Hann-windowed
  FFT segments (`--fft-size`, a power of two 256-65536,
  default 4096; the last segment may be short and is
  zero-padded) with a pure-Python radix-2 FFT, and the
  segment power spectra are summed one-sided (interior bins
  doubled), so every sample counts once and louder passages
  weigh in proportion to their energy. Six bands cover
  0 Hz to Nyquist with no gaps -- sub 0-60, bass 60-250,
  low-mid 250-1000, mid 1000-4000, high 4000-10000, air
  10000-Nyquist (edges above Nyquist clip to it, a band
  entirely above it reports honest zero) -- so per channel
  and pooled across channels (pooled sums the channels'
  power spectra, never an average of shares) each band
  reports its energy, share of the total and level relative
  to the total in dB, and the shares sum to 100%. Also per
  channel and pooled: the power-weighted spectral centroid,
  the spectral bandwidth around it, the 85% rolloff
  frequency, the dominant frequency (strongest FFT bin, DC
  included) with its band and share, and the time-domain
  RMS and sample peak. The verdict names the pooled
  dominant band (for example `bass-dominant`); digital
  silence verdicts as `silence` with centroid, bandwidth,
  rolloff and dominant `null` in JSON (an empty CSV field),
  never made up. `--channels` and `--sample-rate` match the
  loudness command, whose decode is shared so the fitting
  can never drift. With no `--audio` the exact-length
  silence placeholder reports honest zeros; a missing or
  undecodable `--audio` file is an error. The summary prints
  as text, the full data as JSON with `--json`, and/or to a
  `-o` report file (`.json` full data, `.csv` one row per
  band per scope, `.txt` summary) landed via a temporary
  file moved into place only on success, with scene/source-
  audio overwrite refusal. New module
  `reelcrew/spectrum.py`; Python API: `measure_spectrum()`,
  `spectrum_pcm()`, `spectrum_plan()`,
  `build_spectrum_command()`, `format_spectrum_report()`,
  `format_spectrum_csv()`, `infer_spectrum_format()`,
  `spectrum_verdict()`, `band_for_frequency()`,
  `SpectrumPlan`, `BandEnergy`, `ChannelSpectrum`,
  `SpectrumResult`, `SpectrumError`,
  `SPECTRUM_REPORT_FORMATS`, `SPECTRUM_SAMPLE_RATES`,
  `SPECTRUM_BANDS`, `SPECTRUM_DEFAULT_FFT_SIZE`,
  `SPECTRUM_MIN_FFT_SIZE`, `SPECTRUM_MAX_FFT_SIZE`,
  `SPECTRUM_ROLLOFF_FRACTION`.
- Tests for plan defaults/trim/FFT-size and validation,
  silence/fitted command shape, bin-aligned tones landing
  in each of the six bands with dominant frequency and
  centroid on the tone, a known stereo mix's 80/10/10
  pooled band shares and per-channel centroids, equal tones
  splitting energy with rolloff/bandwidth/relative dB,
  pooled energy weighting against a quiet channel, silence
  zeros and nulls, DC and Nyquist extremes, band clipping
  at a low sample rate, a short zero-padded segment, RMS/
  peak, band-edge naming, the no-audio silence, fitted
  audio with a known tone, stereo channels differing,
  missing-audio error, looped fitted audio, JSON/CSV/text
  report files, extension and overwrite refusals, previous-
  report preservation on decode failure, parent-folder
  creation, and CLI text/JSON/FFT-size flag/errors.

## 0.29.0 — 2026-12-29

- Clipping / near-clipping: `python3 -m reelcrew clipping
  scene.html --audio music.mp3` measures whether a scene's
  fitted soundtrack ever runs out of room -- the exact track
  as it sits under the film (trimmed, padded with silence or
  looped, volume-adjusted and faded to the scene or a
  `--start`/`--duration` trim window). Two thresholds on the
  sample magnitude, both adjustable: clipped is
  `|sample| >= --clip-threshold` (default 0.999 of full
  scale, so a hard-clipped integer sample lands there while
  an honest close peak does not) and near-clipped is
  `--near-threshold <= |sample| < --clip-threshold` (default
  0.99: not cut off, but resampling or encoding can push it
  over); the bands are disjoint and `at_or_near` counts
  their union. Per channel and pooled across channels it
  reports clipped, near-clipped and at-or-near counts and
  percentages, the clipped split by sign, samples strictly
  over full scale, the sample peak with headroom in dB, and
  the signed extremes. Clipped runs (maximal consecutive
  stretches) are counted with the longest run in samples and
  milliseconds and when it starts, plus first/last clipped
  and near-clipped times in scene seconds; pooled runs are
  frame runs (any channel clipped), so a stereo flat top is
  one pooled run. The verdict reads the worst evidence: any
  clipped sample is `clipped`, else any near-clipped sample
  is `near clipping (little headroom)`, else `clean`, and
  digital silence verdicts as `silence`. Fixed `--window
  SECONDS` slices (default 0.5, last window short) report
  per-channel and pooled counts, frames with any clipping,
  and the window peak; the result names the worst channel
  and window and counts clipped and near-only windows.
  Undefined dBFS values are `null` in JSON (an empty CSV
  field), never made up. `--channels` and `--sample-rate`
  match the loudness command, whose decode is shared so the
  fitting can never drift. With no `--audio` the exact-length
  silence placeholder reports honest zeros; a missing or
  undecodable `--audio` file is an error. The summary prints
  as text, the full data as JSON with `--json`, and/or to a
  `-o` report file (`.json` full data, `.csv` one row per
  window, `.txt` summary) landed via a temporary file moved
  into place only on success, with scene/source-audio
  overwrite refusal. New module `reelcrew/clipping.py`;
  Python API: `measure_clipping()`, `clipping_pcm()`,
  `clipping_plan()`, `build_clipping_command()`,
  `format_clipping_report()`, `format_clipping_csv()`,
  `infer_clipping_format()`, `clipping_verdict()`,
  `ClippingPlan`, `ChannelClipping`, `ClippingWindow`,
  `ClippingResult`, `ClippingError`,
  `CLIPPING_REPORT_FORMATS`, `CLIPPING_SAMPLE_RATES`,
  `CLIPPING_DEFAULT_WINDOW`, `CLIPPING_MAX_WINDOWS`,
  `DEFAULT_CLIP_THRESHOLD`, `DEFAULT_NEAR_THRESHOLD`.
- Tests for plan defaults/trim/thresholds and validation,
  silence/fitted command shape, hand-counted per-channel and
  pooled clipped/near counts and percentages, sign split,
  runs with longest run and first/last times (pooled frame
  runs merging overlapping channel runs), peak/headroom and
  extremes, over-full-scale samples, threshold boundaries
  and custom thresholds, clean/near/silence verdicts, window
  counts finding the passage, a run spanning a window
  boundary, mono and short last window, the no-audio
  silence, fitted audio with a known flat top, volume boost
  creating clipping, missing-audio error, looped fitted
  audio, JSON/CSV/text report files, extension and overwrite
  refusals, previous-report preservation on decode failure,
  parent-folder creation, and CLI text/JSON/threshold
  flags/errors.

## 0.28.0 — 2026-12-28

- DC offset / drift: `python3 -m reelcrew offset scene.html
  --audio music.mp3` measures whether a scene's fitted
  soundtrack sits on zero -- the exact track as it sits
  under the film (trimmed, padded with silence or looped,
  volume-adjusted and faded to the scene or a
  `--start`/`--duration` trim window). Per channel and
  pooled across channels it reports the signed mean (the
  offset itself), linear, as dBFS of its magnitude, and as a
  percentage of full scale; sample peak and RMS before DC
  removal and after removing each channel's own mean (the
  after peak from the signed extremes, the after RMS from
  the variance, both exact), with the headroom removal
  returns in dB; the share of the track's power that is DC
  (pooled from the per-channel means, so opposite offsets
  cannot cancel their way to a clean reading); and the
  signed sample extremes. The verdict reads the worst
  channel, never the pooled mean alone: under -60 dBFS
  negligible, under -40 dBFS small, under -20 dBFS
  noticeable (remove before mastering), at or over -20 dBFS
  severe, and digital silence verdicts as silence. Fixed
  `--window SECONDS` slices (default 0.5, last window short)
  report each channel's mean, the pooled mean, and the drift
  of each channel's window mean from its overall mean; the
  result names the worst-drift and worst-offset windows and
  counts the windows at/over -40 and -20 dBFS, so a wandering
  baseline is findable even when the overall mean looks
  clean. Undefined dBFS values are `null` in JSON (an empty
  CSV field), never made up. `--channels` and
  `--sample-rate` match the loudness command, whose decode
  is shared so the fitting can never drift. With no
  `--audio` the exact-length silence placeholder reports
  honest zeros; a missing or undecodable `--audio` file is
  an error. The summary prints as text, the full data as
  JSON with `--json`, and/or to a `-o` report file (`.json`
  full data, `.csv` one row per window, `.txt` summary)
  landed via a temporary file moved into place only on
  success, with scene/source-audio overwrite refusal. New
  module `reelcrew/offset.py`; Python API:
  `measure_offset()`, `offset_pcm()`, `offset_plan()`,
  `build_offset_command()`, `format_offset_report()`,
  `format_offset_csv()`, `infer_offset_format()`,
  `offset_verdict()`, `OffsetPlan`, `ChannelOffset`,
  `OffsetWindow`, `OffsetResult`, `OffsetError`,
  `OFFSET_REPORT_FORMATS`, `OFFSET_SAMPLE_RATES`,
  `OFFSET_DEFAULT_WINDOW`, `OFFSET_MAX_WINDOWS`,
  `OFFSET_NEGLIGIBLE_DBFS`, `OFFSET_SMALL_DBFS`,
  `OFFSET_NOTICEABLE_DBFS`.
- Tests for plan defaults/trim and validation,
  silence/fitted command shape, known per-channel and pooled
  DC, peak/RMS before vs after removal with headroom and DC
  power share, opposite offsets not cancelling the verdict,
  clean-tone negligible reading, verdict thresholds and
  boundaries, constant signal as all DC, silence and mono
  honesty, window drift finding a wandering baseline, short
  last window, the no-audio silence, fitted audio with known
  DC, missing-audio error, padded-tail dilution, looped
  fitted audio, JSON/CSV/text report files, extension and
  overwrite refusals, previous-report preservation on decode
  failure, parent-folder creation, and CLI text/JSON/errors.

## 0.27.0 — 2026-12-28

- Stereo balance / phase: `python3 -m reelcrew stereo
  scene.html --audio music.mp3` measures where a scene's
  fitted soundtrack sits between the speakers and whether
  the two channels agree -- the exact track as it sits under
  the film (trimmed, padded with silence or looped,
  volume-adjusted and faded to the scene or a
  `--start`/`--duration` trim window) -- overall and in
  fixed `--window SECONDS` slices (default 0.5, last window
  short), so a track leaning to one side, a polarity-inverted
  channel, or a passage that flips out of phase is findable.
  Each scope reports left/right sample peak and RMS (linear
  and dBFS), the balance between them (right-minus-left RMS
  dB and a -1..+1 pan position), the phase correlation
  between the channels (Pearson, means removed so DC cannot
  fake agreement; +1 identical, 0 unrelated, -1 inverted),
  mid/side RMS and the stereo width between them
  (side-minus-mid dB), the mono fold-down RMS with its loss
  in dB against the pooled stereo power and the share of
  energy that survives folding to mono, whether the channels
  are sample-identical (dual mono) or exact polarity
  opposites, and a plain phase verdict. The result names the
  most left-leaning, most right-leaning and
  lowest-correlation windows and counts the silent and
  negative-correlation ones. Undefined numbers are `null`
  in JSON (an empty CSV field), never made up: balance dB
  when either channel is silent, correlation when a channel
  is constant or silent, width/mono-loss dB when the side or
  the fold-down is exact silence, and every stereo number
  under `--channels 1`. `--channels` and `--sample-rate`
  match the loudness command, whose decode is shared so the
  fitting can never drift. With no `--audio` the exact-length
  silence placeholder reports honest zeros. The summary
  prints as text, the full data as JSON with `--json`,
  and/or to a `-o` report file (`.json` full data, `.csv`
  one row per window, `.txt` summary) landed via a temporary
  file moved into place only on success, with
  scene/source-audio overwrite refusal. New module
  `reelcrew/stereo.py`; Python API: `measure_stereo()`,
  `stereo_pcm()`, `stereo_plan()`, `build_stereo_command()`,
  `format_stereo_report()`, `format_stereo_csv()`,
  `infer_stereo_format()`, `StereoPlan`, `StereoScope`,
  `StereoWindow`, `StereoResult`, `StereoError`,
  `STEREO_REPORT_FORMATS`, `STEREO_SAMPLE_RATES`,
  `STEREO_DEFAULT_WINDOW`, `STEREO_MAX_WINDOWS`.
- Tests for plan defaults/trim and validation,
  silence/fitted command shape, dual-mono identity,
  half-amplitude balance/pan/width, inverted-channel mono
  cancellation, unrelated-channel correlation and fold-down
  energy, one silent channel, silence and mono honesty, DC
  not faking correlation, constant-channel undefined
  correlation, window tiling/extremes and short last window,
  the no-audio silence, fitted stereo balance, mono source
  duplicated to dual mono, padded-tail and looped fitted
  audio, JSON/CSV/text report files, extension and overwrite
  refusals, previous-report preservation on decode failure,
  parent-folder creation, and CLI text/JSON/refusals.

## 0.26.0 — 2026-12-28

- Crest factor / dynamic range: `python3 -m reelcrew crest
  scene.html --audio music.mp3` describes the shape of a
  scene's fitted soundtrack -- the exact track as it sits
  under the film (trimmed, padded with silence or looped,
  volume-adjusted and faded to the scene or a
  `--start`/`--duration` trim window) -- overall and per
  channel, so a squashed bed and an open recording with real
  transients read differently at a glance. Each scope reports
  sample peak and RMS (linear and dBFS), the crest factor
  between them (peak dBFS minus RMS dBFS), percentile levels
  of the sample magnitudes (`--percentiles LIST`, default
  p10/p25/p50/p75/p90/p95/p99/p99.9, p100 is the exact peak),
  headroom under full scale, the exact-zero share of samples,
  samples at/over full scale, mean absolute level and DC
  offset. The dynamic-range estimate is p95 minus p10 of the
  RMS level of fixed `--window SECONDS` windows (default
  0.1; only full windows count, except a scan shorter than
  one window), so it measures loud passages against quiet
  ones over time rather than a tone's zero crossings; it is
  `null` when the p10 window is silence. Percentiles come
  from streaming 0.01 dB magnitude histograms (magnitudes
  under -120 dBFS group at that floor), so long windows never
  buffer the whole track, and dBFS is `null` in JSON (an
  empty CSV field) for digital silence. `--channels` and
  `--sample-rate` match the loudness command, whose decode is
  shared so the fitting can never drift. With no `--audio`
  the exact-length silence placeholder reports honest zeros.
  The summary prints as text, the full data as JSON with
  `--json`, and/or to a `-o` report file (`.json` full data,
  `.csv` one row per scope and percentile, `.txt` summary)
  landed via a temporary file moved into place only on
  success, with scene/source-audio overwrite refusal. New
  module `reelcrew/crest.py`; Python API: `measure_crest()`,
  `crest_pcm()`, `crest_plan()`, `build_crest_command()`,
  `format_crest_report()`, `format_crest_csv()`,
  `infer_crest_format()`, `parse_percentiles()`, `CrestPlan`,
  `ChannelCrest`, `PercentileLevel`, `CrestResult`,
  `CrestError`, `CREST_REPORT_FORMATS`, `CREST_SAMPLE_RATES`,
  `DEFAULT_PERCENTILES`, `CREST_DEFAULT_WINDOW`,
  `CREST_MAX_PERCENTILES`.
- Tests for plan defaults/trim/percentile sorting and
  validation, percentile-list parsing, silence/fitted command
  shape, sine and constant crest factors, two-level percentile
  distributions with exact p100 and clipping counts,
  quiet-then-loud dynamic range, window size and partial-tail
  handling, silence and half-silence honesty, one silent
  channel pooling, over-full-scale headroom, the no-audio
  silence, padded-tail and looped fitted audio, JSON/CSV/text
  report files, extension and overwrite refusals,
  previous-report preservation on decode failure,
  parent-folder creation, and CLI text/JSON/refusals.

## 0.25.0 — 2026-12-28

- Per-window peak/RMS levels: `python3 -m reelcrew peaks
  scene.html --audio music.mp3` exports the numbers behind
  the waveform picture -- a scene's fitted soundtrack, the
  exact track as it sits under the film (trimmed, padded
  with silence or looped, volume-adjusted and faded to the
  scene or a `--start`/`--duration` trim window), cut into
  fixed `--window SECONDS` slices (default 0.1, last window
  short when the length does not divide evenly) -- so an
  editor, a caption-timing script, a ducking pass or a
  spreadsheet can find the loud hit, the quiet passage, or
  the moment a fade lands. Each window reports index, start,
  end, duration and frame count in scene seconds (the trim
  window's start offset included), peak and RMS overall and
  per channel, linear and dBFS; the overall RMS pools every
  channel, and dBFS is `null` in JSON (an empty CSV field)
  for digital silence rather than a made-up floor. The
  result also carries the whole window's peak and RMS, the
  loudest window's index, and whether the track is silent
  throughout. A window longer than the scan is one short
  window; one that would produce over a million windows is
  refused. `--channels` and `--sample-rate` match the
  loudness command, whose decode is shared so the fitting
  can never drift; the scan itself is a streaming
  pure-Python pass keeping only the open window's running
  totals and the finished windows. With no `--audio` the
  exact-length silence placeholder reports honest zero
  windows. The summary prints as text, the full data as JSON
  with `--json`, and/or to a `-o` report file (`.json` full
  data, `.csv` one row per window, `.txt` summary) landed
  via a temporary file moved into place only on success,
  with scene/source-audio overwrite refusal. New module
  `reelcrew/peaks.py`; Python API: `measure_peaks()`,
  `peaks_pcm()`, `peaks_plan()`, `build_peaks_command()`,
  `format_peaks_report()`, `format_peaks_csv()`,
  `infer_peaks_format()`, `PeaksPlan`, `WindowLevel`,
  `PeaksResult`, `PeaksError`, `PEAKS_REPORT_FORMATS`,
  `PEAKS_SAMPLE_RATES`, `DEFAULT_WINDOW`, `PEAKS_MAX_WINDOWS`.
- Tests for plan defaults/trim/validation (including window
  edges and the million-window cap), silence/fitted command
  shape, per-window peak/RMS/dBFS with channel levels, short
  last and over-long windows, silence everywhere, mono and
  one-silent-channel pooling, trim-window scene-second
  offsets, the no-audio zero windows, padded-tail and looped
  fitted audio, JSON/CSV/text report files, extension and
  overwrite refusals, previous-report preservation on decode
  failure, parent-folder creation, and CLI text/JSON/
  refusals.

## 0.24.0 — 2026-12-27

- Silent-range detection: `python3 -m reelcrew silence
  scene.html --audio music.mp3` finds every silent range in a
  scene's fitted soundtrack -- the exact track as it sits
  under the film (trimmed, padded with silence or looped,
  volume-adjusted and faded to the scene or a
  `--start`/`--duration` trim window) -- so dead air, a padded
  tail, a gap between voice takes, or a fade that drops under
  the floor too early can be located to the second and
  trimmed or filled. A frame is silent when every channel
  sits under `--threshold DBFS` (alias `--silence-threshold`,
  -120..0, default -50); a range is a maximal silent run at
  least `--min-duration SECONDS` long (alias
  `--minimum-duration`, default 0.5, so zero crossings and
  brief dips never count). Ranges are reported in scene
  seconds (the trim window's start offset included), each
  with start, end and duration, plus the range count, total
  silent seconds, their percentage of the window, and the
  longest range; runs under the minimum are neither reported
  nor counted, so the total is exactly the sum of the ranges.
  `--channels` and `--sample-rate` match the loudness command,
  whose decode is shared so the fitting can never drift; the
  scan itself is a streaming pure-Python pass keeping only
  the open run and the finished ranges. With no `--audio` the
  exact-length silence placeholder reports as one whole-window
  range, and a track with nothing that long reports an empty
  list and honest zeros. The report prints as text, as JSON
  with `--json`, and/or to a `-o` report file (`.json` or
  `.txt`) landed via a temporary file moved into place only
  on success, with scene/source-audio overwrite refusal.
  New module `reelcrew/silence.py`; Python API:
  `detect_silence()`, `detect_pcm()`, `silence_plan()`,
  `build_silence_command()`, `format_silence_report()`,
  `infer_report_format()`, `SilencePlan`, `SilenceRange`,
  `SilenceResult`, `SilenceError`, `SILENCE_REPORT_FORMATS`,
  `SILENCE_SAMPLE_RATES`, `DEFAULT_THRESHOLD_DB`,
  `DEFAULT_MIN_DURATION`.
- Tests for plan defaults/trim/validation (including
  threshold and minimum edges and a minimum longer than the
  window), silence/fitted command shape, range start/end/
  duration with totals and percent, short gaps under the
  minimum, silence everywhere (including shorter than the
  minimum), no silence, configurable threshold, one loud
  channel breaking silence, trim-window scene-second offsets,
  the no-audio whole-window range, padded-tail and looped
  fitted audio, JSON/text report files, extension and
  overwrite refusals, previous-report preservation on decode
  failure, parent-folder creation, and CLI text/JSON/aliases/
  refusals.

## 0.23.0 — 2026-12-27

- Loudness-normalized soundtrack export: `python3 -m
  reelcrew normalize scene.html -o film.wav --audio
  music.mp3` exports a scene's fitted soundtrack -- the
  exact track as it sits under the film (trimmed, padded
  with silence or looped, volume-adjusted and faded to the
  scene or a `--start`/`--duration` trim window) --
  loudness-normalized to `--target LUFS` (-70..0, default
  -14). The fitted track is first measured exactly as the
  loudness command measures it (K-weighted, gated,
  approximate LUFS plus a true-peak estimate), then encoded
  with one constant gain (target minus measured) applied
  after the fitting, so fades keep their shape.
  `--true-peak-ceiling DBTP` (alias `--ceiling`, -20..0,
  default -1) caps the gain so the estimated true peak
  after it never exceeds the ceiling: a quiet-but-peaky
  track is lifted only as far as its peaks allow, and peaks
  already over the ceiling are pulled down to it. The
  summary reports the measured loudness before, the
  estimated loudness after (measured plus gain), the
  applied gain in dB, whether the ceiling capped it
  (`capped yes/no`, `gain_capped` in `--json`), and the
  true peak before/after estimate. Formats and options
  match the soundtrack export (`.wav`/`.flac`/`.mp3` by
  extension, `--format` must agree, `--bit-depth` for
  WAV/FLAC, `--bitrate` for MP3, `--channels`, `--title`),
  except `--sample-rate` takes the loudness command's
  rates, since the track is measured at the export rate.
  With no `--audio` the exact-length silence placeholder is
  exported unchanged (0 dB gain, null loudness numbers,
  never a fake floor). Everything is validated before any
  output is touched and the encode lands via a temporary
  file moved into place only on success, with
  scene/source-audio overwrite refusal. New module
  `reelcrew/normalize.py`; Python API:
  `export_normalized()`, `normalize_plan()`,
  `build_normalize_command()`, `gain_for_target()`,
  `NormalizePlan`, `NormalizeResult`, `NormalizeError`,
  `NORMALIZE_FORMATS`, `NORMALIZE_SAMPLE_RATES`,
  `DEFAULT_TARGET_LUFS`, `DEFAULT_TRUE_PEAK_CEILING_DB`.
- Tests for plan defaults/trim/validation (including target
  and ceiling edges), gain arithmetic (uncapped, capped,
  peaks already over the ceiling, exactly at the ceiling,
  silence, no peak), silence/fitted/FLAC/MP3 command shape
  with the gain after the fitting, a quiet track landing on
  target when the encoded file is re-measured, ceiling
  capping verified by re-measurement, custom target/ceiling,
  silence placeholder, FLAC/MP3 exports, trim window with
  fades, extension and overwrite refusals, previous-output
  preservation on decode failure, parent-folder creation,
  and CLI text/JSON/capped/silence/refusals.

## 0.22.0 — 2026-12-27

- Loudness measurement: `python3 -m reelcrew loudness
  scene.html --audio music.mp3 --target -16` measures a
  scene's fitted soundtrack -- the exact track as it sits
  under the film (trimmed, padded with silence or looped,
  volume-adjusted and faded to the scene or a
  `--start`/`--duration` trim window) -- so a mix can be
  checked against a platform target before uploading.
  Integrated loudness in LUFS is K-weighted with absolute
  (-70 LUFS) and relative (-10 LU) gating over 400 ms blocks
  in the spirit of ITU-R BS.1770 (an approximation: mono/
  left/right weights of 1.0, no surround weighting), with
  momentary (400 ms) and short-term (3 s) maxima. Also RMS
  and sample peak (linear and dBFS), a true-peak estimate
  from 4x cubic interpolation, crest factor, per-channel
  RMS/peak/true-peak/DC-offset/clipped counts, silence as
  the share of the window in runs of at least 50 ms under
  `--silence-threshold` (default -60 dBFS; longest, leading
  and trailing runs, so a padded tail shows up), and clipped
  samples (at/over 0.999 full scale) overall and per channel.
  `--target LUFS` adds the gain that would hit the target
  and the projected true peak. `--channels 1|2` (default
  stereo), `--sample-rate` (default 48000), text report,
  `--json` summary/error, and an optional `-o` report file
  (`.json` or `.txt`) written atomically, with
  scene/source-audio overwrite refusal. With no `--audio` it
  measures the exact-length silence placeholder and reports
  null loudness/dBFS values, never a fake floor. Decoding is
  the only ffmpeg step; measuring is a streaming pure-Python
  pass keeping only 100 ms block energies. New module
  `reelcrew/loudness.py`; Python API: `measure_loudness()`,
  `measure_pcm()`, `loudness_plan()`,
  `build_loudness_command()`, `format_loudness_report()`,
  `infer_report_format()`, `LoudnessPlan`, `LoudnessResult`,
  `ChannelStats`, `LoudnessError`, `LOUDNESS_REPORT_FORMATS`,
  `LOUDNESS_SAMPLE_RATES`.
- Tests for plan defaults/trim/validation, silence vs
  fitted-audio command shape, full-scale/quieter/mono LUFS
  levels, silent nulls, padded-tail silence and gating,
  leading silence and short-gap exclusion, configurable
  silence threshold, clipping and DC offset, per-channel
  stats, true-peak overshoot, target gain/projection,
  relative gating, report text, fitted padding/volume/loop/
  trim measurement, JSON/TXT report files, extension and
  overwrite refusals, previous-report preservation on decode
  failure, and CLI text/JSON/refusals.

## 0.21.0 — 2026-12-27

- Waveform export: `python3 -m reelcrew waveform scene.html
  -o film-wave.png --audio music.mp3` draws a scene's fitted
  soundtrack as a PNG -- the exact track as it sits under the
  film (trimmed, padded with silence or looped,
  volume-adjusted and faded to the scene or a
  `--start`/`--duration` trim window), for a README, a review
  note, or spotting where the voice/music lands against the
  picture. `--width` 64-8000 (default 1200), `--height`
  32-2000 (default 240), `--style bars` (min/max per pixel
  column, default) or `envelope` (symmetric peak outline),
  paler RMS overlay (`--no-rms` to omit), `--channels 1`
  mono mixdown lane (default) or `2` stereo lanes, absolute
  scale by default (full height = full scale; quiet looks
  quiet, clipping flattens) with `--normalize` to stretch the
  loudest sample to full height, and `--background` /
  `--color` / `--marker-color` colours. `--markers both`
  (default) draws chapter markers with titles and caption
  markers at cue starts, derived exactly as the chapters and
  captions exports derive them (`chapters`/`captions`/`none`
  narrow it; no timed text draws none, never an error), with
  time labels unless `--no-labels`. With no `--audio` the
  picture is the exact-length silence placeholder, a flat
  centre line. `--json` summary/error (peak, RMS, silence,
  marker list), atomic writes, and scene/source-audio
  overwrite refusal. Decoding is the only ffmpeg step (raw
  float samples at a width-chosen analysis rate); peaks and
  drawing are pure Python over the shared PNG encoder. New
  module `reelcrew/waveform.py`; Python API:
  `export_waveform()`, `waveform_plan()`,
  `build_waveform_command()`, `peaks_from_pcm()`,
  `draw_waveform()`, `WaveformPlan`, `WaveformResult`,
  `WaveformMarker`, `WaveformError`, `WAVEFORM_STYLES`,
  `WAVEFORM_MARKERS`.
- Tests for plan defaults, marker derivation/modes and trim
  filtering, analysis-rate bounds, validation, silence vs
  fitted-audio command shape, peak min/max/RMS and stereo
  deinterleaving, drawn bars/envelope/normalize/silence
  pixels, real fitted peak with padded-silence tail, loop +
  volume + fade, stereo lanes, extension/overwrite refusals,
  previous-file preservation on decode failure, and CLI
  text/JSON/refusals.

## 0.20.0 — 2026-12-26

- Soundtrack export: `python3 -m reelcrew soundtrack
  scene.html -o film.wav --audio music.mp3` exports a scene's
  fitted soundtrack on its own -- the exact music/voice bed as
  it sits under the film (trimmed, padded with silence or
  looped, volume and fades applied, fitted to the scene or a
  `--start`/`--duration` trim window sample-exactly), for an
  editor, podcast cut, loudness check or separate upload.
  Format from the output extension (`.wav` uncompressed PCM,
  `.flac` lossless, `.mp3` lossy; `--format` must agree with
  it), `--bit-depth` 16 (default)/24 for WAV/FLAC, `--bitrate`
  32-320 kbit/s (default 192) for MP3 -- each an error for the
  wrong format, never silently ignored -- `--sample-rate`
  (default 48000, MP3 at most 48000), `--channels` 1/2
  (default stereo), `--title` metadata, `--json`
  summary/error, atomic writes, and scene/source-audio
  overwrite refusal. With no `--audio` the export is digital
  silence of exactly the scene's length, a sync placeholder
  aligned from sample zero. New module
  `reelcrew/soundtrack.py`; Python API:
  `export_soundtrack()`, `soundtrack_plan()`,
  `build_soundtrack_command()`, `infer_soundtrack_format()`,
  `SoundtrackPlan`, `SoundtrackResult`, `SoundtrackError`,
  `SOUNDTRACK_FORMATS`, `SOUNDTRACK_SAMPLE_RATES`.
- Tests for plan defaults per format, trim windows and sample
  counts, format inference, validation (rates, channels,
  depth/bitrate combinations, MP3 rate ceiling, fades vs
  window), command shape (silence vs fitted audio, FLAC
  24-bit), real WAV sample-exactness and padded-silence tail,
  real FLAC 24-bit and MP3 encodes via ffprobe, title
  metadata, format/extension mismatch, previous-file and
  source-audio preservation, and CLI text/JSON/refusals.

## 0.19.0 — 2026-12-26

- ProRes MOV editing export: `python3 -m reelcrew mov
  scene.html -o film.mov` exports a scene as a ProRes MOV --
  the frame-exact editing intermediate DaVinci Resolve,
  Premiere Pro, Final Cut and CapCut desktop cut with (every
  frame stored on its own, so scrubbing/trimming/re-encoding
  costs no quality). A film, not a looping preview: scene fps
  and size by default (`--fps` cap never above the scene's own
  rate, `--width` 16-3840 may upscale, dimensions rounded down
  to even for 4:2:2 chroma), `--profile` proxy/lt/standard/
  hq (default)/4444/4444xq (4:2:2 profiles at 10-bit
  `yuv422p10le`, 4444 profiles full-chroma `yuv444p10le`,
  `apl0` vendor tag), `--start`/`--duration` trim, one audio
  track muxed as uncompressed PCM stereo 48 kHz (`--audio`
  plus volume/fades/loop, fitted to the exported window as in
  the MP4), caption burn-in, `--json` summary/error, atomic
  writes and scene-overwrite refusal. New module
  `reelcrew/mov.py`; Python API: `export_mov()`, `mov_plan()`,
  `build_mov_command()`, `MovPlan`, `MovResult`, `MovError`,
  `MOV_PROFILES`.
- Tests for plan defaults (no preview caps), fps/width/trim
  handling and even dimensions, every profile and its pixel
  format, validation and previous-file preservation, command
  shape (profile numbers, vendor tag, silent vs PCM audio),
  real ProRes MOV container/profile/dimensions/frame count
  and PCM stream via ffprobe (HQ, Proxy and 4444 encodes),
  caption burn-in, and CLI text/JSON/refusals.

## 0.18.0 — 2026-12-26

- WebM film export: `python3 -m reelcrew webm scene.html -o
  film.webm` exports a scene as a WebM film (VP9 video in the
  open web-native container) -- plays directly in browsers and
  typically smaller than the MP4 at the same quality, for
  embedding a scene in a page. A film, not a looping preview:
  scene fps and size by default (`--fps` cap never above the
  scene's own rate, `--width` 16-3840 may upscale, dimensions
  rounded down to even for `yuv420p`), `--crf` 0-63 (default 31,
  constant quality via `-b:v 0`), `--lossless` for exact pixels
  (not combinable with `--crf`), `--speed` 0-8 (default 4,
  libvpx `cpu-used`), `--start`/`--duration` trim, one audio
  track muxed as Opus (`--audio` plus volume/fades/loop,
  `--audio-bitrate` 32-320 kbit/s, fitted to the exported
  window as in the MP4), caption burn-in, `--json`
  summary/error, atomic writes and scene-overwrite refusal. New
  module `reelcrew/webm.py`; Python API: `export_webm()`,
  `webm_plan()`, `build_webm_command()`, `WebmPlan`,
  `WebmResult`, `WebmError`.
- Tests for plan defaults (no preview caps), fps/width/trim
  handling and even dimensions, quality/speed/lossless,
  validation and previous-file preservation, command shape
  (constant-quality flags, silent vs Opus audio), real WebM
  container/dimensions/frame count and Opus stream via ffprobe,
  caption burn-in, and CLI text/JSON/refusals.

## 0.17.0 — 2026-12-26

- Animated SVG export: `python3 -m reelcrew svg scene.html -o
  preview.svg` exports a scene as an animated SVG -- shapes and
  real text instead of pixels, sharp at any size, playing inline
  in a browser or README with no JavaScript and no ffmpeg. Each
  element carries SMIL animations for its timed window (hard cuts
  as 1ms ramps), linear `data-fade` ramps (finely sampled when
  the two ramps overlap), and motion to `data-x2`/`data-y2` with
  the scene easings reproduced exactly as SMIL splines. Text is
  system sans-serif anchored like the rasterizer and stretched
  with `textLength` to the bitmap renderer's exact width;
  explicit line breaks stack. `--width` scales the display size
  (viewBox stays native), `--loop` matches the other previews
  (0 = forever, N = N extra plays then freeze on the last
  frame), `--at SECONDS` exports a static vector poster of one
  instant, `--transparent` omits the background, `--title` sets
  the accessible title; stdout when no `-o`, `--json`
  summary/error, atomic writes and scene-overwrite refusal. A
  viewer without SMIL still shows the first frame. New module
  `reelcrew/svg.py`; Python API: `export_svg()`, `build_svg()`,
  `svg_plan()`, `SvgPlan`, `SvgResult`, `SvgError`.
- Tests for root/background/order, width scaling, transparency,
  title escaping, invisible skipping, window cuts, fade ramps
  (including overlapping), finite-loop freeze, exact easing
  splines, motion hold outside the window, text anchoring/width/
  multiline, static snapshots, validation, atomic export and
  previous-file preservation, and CLI stdout/JSON/refusals.

## 0.16.0 — 2026-12-25

- Animated AVIF export: `python3 -m reelcrew avif scene.html -o
  preview.avif` exports a scene as an animated AVIF (AV1 in an
  image container) -- the smallest inline preview, true colour,
  playing in modern browsers like a GIF/WebP. Defaults match
  WebP's (fps capped at 24, width at 960, aspect ratio kept, never
  above the scene's own fps); `--crf` 0-63 (default 32, lower is
  sharper, 0 is lossless, constant quality via `-b:v 0`), `--speed`
  0-8 (default 6, libaom `cpu-used`: higher is faster and a little
  larger), full-chroma `yuv444p` so flat colour and text edges
  stay crisp and odd sizes stay legal, `--loop` (0 = forever, N =
  N extra plays), `--start`/`--duration` trim, caption burn-in,
  `--json` summary/error, atomic writes and scene-overwrite
  refusal. New module `reelcrew/avif.py`; Python API:
  `export_avif()`, `avif_plan()`, `build_avif_command()`,
  `AvifPlan`, `AvifResult`, `AvifError`.
- Tests for plan defaults/caps, fps/width/trim handling, quality
  and speed extremes, validation and previous-file preservation,
  command shape (constant-quality flags, full chroma, loop), real
  AVIF brand/dimensions/frame count via ffprobe, odd-size lossless
  encode, caption burn-in, and CLI text/JSON/refusals.

## 0.15.0 — 2026-12-25

- Shot-list export: `python3 -m reelcrew shotlist scene.html`
  lists every timed element of a scene -- text, rect and circle
  alike, unlike the text-only subtitle, chapter and transcript
  exports -- as a production table with columns `index`, `start`,
  `end`, `duration` and `label` (the element's own text, or a
  compact shape description with size, colour, position and
  motion). Rows are in start order with document order breaking
  ties and overlaps kept separate; fully transparent elements are
  skipped and counted. Formats: CSV (the stdout default, times in
  seconds to three decimals), a Markdown table under a
  `# Shot list` heading (pipes in labels escaped), and JSON with
  exact millisecond times and each element's kind. `--kind
  text|rect|circle` keeps one kind and `--min-duration` drops
  shorter rows, both counted in the summary. Format from the
  `-o` extension or `--format`; stdout when no `-o`; atomic
  writes, scene-overwrite refusal, `--json` summary/error. No
  ffmpeg needed to export. New module `reelcrew/shotlist.py`;
  Python API: `export_shotlist()`, `build_shotlist()`,
  `format_shotlist()`, `infer_shotlist_format()`, `Shot`,
  `ShotlistResult`, `ShotlistError`, `SHOTLIST_FORMATS`.
- Tests for derivation (ordering and tie-breaks, labels for text,
  shapes and motion, invisible/kind/min-duration drops and
  counts, clamping), all three formats and CSV/Markdown escaping,
  format inference, atomic export and previous-file preservation,
  and CLI JSON/refusals.

## 0.14.0 — 2026-12-25

- Transcript export: `python3 -m reelcrew transcript scene.html`
  turns a scene's timed `text` elements into a readable document --
  every visible element, in appearance order, overlaps kept as
  separate entries and repeated lines kept again (unlike subtitle
  cues, which stack, and chapters, which collapse). Formats:
  `[MM:SS]`-prefixed text paragraphs (`[H:MM:SS]` past an hour,
  floored to whole seconds, continuation lines indented), Markdown
  (`#` heading, bold-timestamp list entries, line-leading `#`/`>`
  escaped), and JSON with exact millisecond starts/ends. Fully
  transparent text is skipped and counted; `--no-timestamps` drops
  the markers for a clean reading copy (JSON keeps exact times),
  and `--title` heads the document. Format from the `-o` extension
  or `--format`; stdout when no `-o`; atomic writes,
  scene-overwrite refusal, `--json` summary/error with entry and
  word counts. No ffmpeg needed to export. New module
  `reelcrew/transcript.py`; Python API: `export_transcript()`,
  `build_transcript()`, `format_transcript()`,
  `infer_transcript_format()`, `TranscriptEntry`,
  `TranscriptResult`, `TranscriptError`, `TRANSCRIPT_FORMATS`.
- Tests for derivation (ordering and tie-breaks, overlaps/repeats
  kept, multiline normalisation, invisible skipping, clamping),
  all three formats with/without timestamps and titles, format
  inference, atomic export and previous-file preservation, and CLI
  JSON/refusals.

## 0.13.0 — 2026-12-25

- Chapter export: `python3 -m reelcrew chapters scene.html`
  derives chapter markers from the scene's timed `text` elements
  -- one chapter per title card, starting when that text appears.
  Formats: `MM:SS Title` lines for a platform description
  (`H:MM:SS` past an hour, floored to whole seconds), JSON with
  exact millisecond starts/ends, and ffmetadata (`[CHAPTER]`
  blocks, `TIMEBASE=1/1000`, titles escaped) to mux real markers
  into an MP4/MKV. The first chapter is pinned to the scene start
  so the list covers the whole scene and begins at `00:00`; each
  chapter ends where the next begins. Same-instant texts collapse
  to the largest heading, repeated titles and fully transparent
  text are skipped and counted; `--min-gap` drops chapters too
  close to the previous kept one (10 matches common platform
  minimums) and `--start-offset` shifts every marker for a scene
  inside a longer film. Format from the `-o` extension or
  `--format`; stdout when no `-o`; atomic writes, scene-overwrite
  refusal, `--json` summary/error. No ffmpeg needed to export.
  New module `reelcrew/chapters.py`; Python API:
  `export_chapters()`, `build_chapters()`, `format_chapters()`,
  `format_timestamp()`, `infer_chapter_format()`, `Chapter`,
  `ChapterResult`, `ChapterError`, `CHAPTER_FORMATS`.
- Tests for derivation (pinning, ordering, heading-wins,
  duplicate/min-gap drops, offset), all three formats and
  ffmetadata escaping, format inference, atomic export and
  previous-file preservation, and CLI JSON/refusals.

## 0.12.0 — 2026-12-24

- Sprite-sheet atlas export: `python3 -m reelcrew spritesheet
  scene.html -o atlas.png` tiles the sampled frames into one PNG
  atlas plus an `atlas.json` sidecar mapping each frame rectangle
  (x, y, width, height) and scene time, for game engines, web
  animation, and thumbnail strips. Sampling/validation matches the
  frame-sequence export (fps cap never above the scene's own,
  per-frame `--width`, `--start`/`--duration` trim, caption
  burn-in); `--columns` fixes the grid (default near-square),
  `--padding` adds background-filled gaps against texture bleeding,
  and the atlas is capped near 64 megapixels with a plain error.
  Both files land atomically; non-`.png` output and overwriting
  the scene are refused; `--json` summary/error. No ffmpeg needed.
  New module `reelcrew/spritesheet.py`; Python API:
  `export_spritesheet()`, `spritesheet_plan()`, `SpritesheetPlan`,
  `SpritesheetResult`, `SpritesheetError`, `MAX_ATLAS_PIXELS`.
- Tests for grid/padding/rect maths, trim and fps cap, bad options,
  atlas pixels (red first second, green second), sidecar contents,
  padding fill, determinism, and CLI JSON/refusals.

## 0.11.0 — 2026-12-24

- Frame-sequence export: `python3 -m reelcrew frames scene.html
  -o frames.zip` exports the scene as a numbered PNG sequence
  (`frame_000001.png`, `frame_000002.png`, ...) packed into one
  zip archive, or into a folder with `-o folder`; a
  `manifest.json` travels with the frames either way, recording
  size, frame rate, trim window and each frame's scene time.
  Defaults are frame-exact (the scene's own fps and width);
  `--fps` caps the rate (never above the scene's own -- no
  invented frames), `--width` rescales keeping the aspect ratio
  (16-3840, may upscale), `--start`/`--duration` trim a window,
  `--prefix` renames the frames, and `--captions subs.srt` burns
  cues in exactly as the MP4 does. `--json` prints the export
  summary (or the error) as JSON. The zip is deterministic
  (fixed entry timestamps: same scene + options = same bytes).
  Everything is validated before any output is touched -- bad
  fps/width/prefix/trim, a sequence over 10000 frames, or an
  output that would overwrite the scene -- and the result lands
  atomically via a temporary file/folder, so failures never
  clobber a previous export; a folder target that already
  contains files is refused rather than merged into. No ffmpeg
  needed. New module `reelcrew/frames.py`; Python API:
  `export_frames()`, `frames_plan()`, `frame_name()`,
  `FramesPlan`, `FramesResult`, `FramesError`,
  `FRAMES_MAX_FRAMES`.
- Tests for frame-exact defaults, fps capping, trim windows, the
  10000-frame cap, prefix validation, zip contents/manifest/
  determinism, caption burn-in, folder export and non-empty
  refusal, atomic failure behaviour, CLI JSON and scene
  overwrite refusal.

## 0.10.0 — 2026-12-24

- Colour palette: `python3 -m reelcrew palette scene.html` lists
  every colour a scene uses -- background first, then element
  colours ranked by opacity-weighted screen seconds -- with roles
  (background/text/shape), element counts, relative luminance and
  WCAG contrast ratio against the background; text colours under
  the 4.5:1 AA line are flagged LOW CONTRAST TEXT. Fully
  transparent elements are skipped and counted. `--format json`
  for machines, `--format css` for `:root` custom properties
  (`--reelcrew-background`, `--reelcrew-2`, ...), `-o FILE`
  writes atomically and refuses to overwrite the scene. No ffmpeg
  needed. New module `reelcrew/palette.py`; Python API:
  `build_palette()`, `format_palette()`, `export_palette()`,
  `contrast_ratio()`, `relative_luminance()`, `PaletteEntry`,
  `PaletteResult`, `PaletteError`, `PALETTE_FORMATS`.
- Tests for ranking/roles/screen-seconds, invisible skipping,
  black/white 21:1 contrast, low-contrast flagging, all three
  formats, atomic export, CLI JSON and overwrite refusal.

## 0.9.0 — 2026-12-24

- Subtitle export: `python3 -m reelcrew captions scene.html
  -o subs.srt` turns the scene's own timed `text` elements into a
  standard subtitle file -- the reverse of the SRT burn-in -- so
  the words can travel as a separate, selectable track instead of
  living only as pixels. `-o subs.vtt` writes WebVTT; the format
  is inferred from the extension or given with `--format srt|vtt`
  (which must agree with a `.srt`/`.vtt` extension and may name
  the format for any other), and with no `-o` the subtitles print
  to stdout. Cues never overlap: simultaneous texts split the
  timeline at every start/end boundary and stack as lines in one
  cue, in document order, with exact duplicate lines collapsed,
  whitespace normalised (line breaks kept), fully transparent
  text skipped, and integer-millisecond times rounded half-up
  (every cue at least 1ms). `--merge-gap SECONDS` merges
  identical consecutive cues across a short silence (default 0 =
  touching/overlapping repeats only), `--min-gap SECONDS` trims
  cue ends to keep that much silence between cues, and
  `--min-duration SECONDS` extends short cues where there is room
  (never past the next cue, keeping `--min-gap`, or the scene
  end). WebVTT carries the `WEBVTT` header, dot milliseconds and
  `&`/`<`/`>` escaping; SRT is numbered, comma milliseconds,
  literal text, and round-trips through the burn-in parser.
  `--json` prints the summary (or the error) as JSON and needs
  `-o`. Everything is validated before any output is written --
  no visible text, format/extension mismatch, unknown extension
  without `--format`, out-of-range options, an impossible
  `--min-gap`, or an output that would overwrite the scene --
  with plain errors; the file lands via a temporary file moved
  into place only on success, so failures never clobber a
  previous subtitle file. No ffmpeg needed. New module
  `reelcrew/subtitles.py`. Python API: `export_subtitles()`,
  `build_subtitle_cues()`, `format_subtitles()`,
  `infer_subtitle_format()`, `SubtitleResult`, `SubtitleError`,
  `SUBTITLE_FORMATS` exported from the package.
- Tests for overlapping texts stacking without overlapping cues,
  document order, shape/invisible/duplicate handling, whitespace
  normalisation, millisecond rounding and clamping, merge-gap
  bridging and its limits, min-duration extension caps (next cue,
  scene end, min-gap), min-gap trimming and the impossible case,
  the option validation matrix, exact SRT/WebVTT shapes, SRT
  round-trip through the burn-in parser, WebVTT escaping, format
  inference and mismatch, atomic export preserving an existing
  file with no temp leftovers, parent-folder creation, stdout and
  `--json` CLI modes including JSON errors, and the
  overwrite-the-scene guard.

## 0.8.0 — 2026-12-23

- Animated PNG (APNG) export: `python3 -m reelcrew apng scene.html
  -o preview.apng` exports one scene as the lossless inline preview
  -- plays in browsers and chat like a GIF, but every frame is a
  true-colour PNG (no 256-colour palette, no lossy artefacts), and
  viewers that do not animate it still show the first frame as an
  ordinary PNG. Frames come from the same rasterizer as the MP4
  render, encoded with ffmpeg's `apng` encoder. Because lossless
  PNG frames grow fast, the defaults are GIF-sized: `--fps` is a cap
  (default 15, never above the scene's own fps, at most 60),
  `--width` defaults to the scene width capped at 640px with the
  aspect ratio kept (explicit 16-1920, may upscale, lanczos
  scaling). `--compression N` is the zlib effort per frame, 0-9
  (default 6; higher is smaller and slower, always lossless).
  `--loop N` keeps the GIF/WebP meaning -- 0 loops forever (the
  default), N loops N more times after the first play -- written
  as N + 1 in APNG's acTL play-count field, so the largest loop is
  65534. `--start`/`--duration` trim a window out of the scene, and
  `--captions` plus the usual caption options burns each frame's
  cue in exactly as the MP4 does (captions past the scene end are
  an error). Everything is validated before any output is written
  -- bad fps/width/loop/compression, a trim window past the scene
  end, or more than 3600 frames -- with plain errors; the encode
  writes a temporary file moved into place only on success, so a
  failure leaves no partial APNG and never clobbers a previous one.
  New module `reelcrew/apng.py`. Python API: `export_apng()`,
  `apng_plan()`, `build_apng_command()`, `ApngPlan`, `ApngResult`,
  `ApngError` exported from the package.
- Tests for plan defaults and caps (fps/width ceilings, no invented
  frames, aspect-preserving scaling and upscaling, trim windows,
  loop-to-play-count mapping including the 65534 ceiling), the
  validation matrix and frame-count guard, caption validation
  against the scene, invalid exports writing nothing and preserving
  an existing file, the exact ffmpeg command shape (including
  `-plays` for forever and finite loops), and real APNG exports
  checked by walking the PNG chunks (IHDR size, acTL frame/play
  counts, one fcTL per frame) and ffprobe codec/frame counts,
  compression levels, caption burn-in changing the picture, and the
  CLI including finite loop with captions and invalid options.

## 0.7.0 — 2026-12-23

- Animated WebP export: `python3 -m reelcrew webp scene.html -o
  preview.webp` exports one scene as the modern inline preview --
  plays in browsers, READMEs and chat like a GIF, but true colour
  instead of a 256-colour palette and typically much smaller.
  Frames come from the same rasterizer as the MP4 render, encoded
  with ffmpeg `libwebp_anim`. Defaults are preview-sized but less
  stingy than GIF: `--fps` is a cap (default 24, never above the
  scene's own fps, at most 60), `--width` defaults to the scene
  width capped at 960px with the aspect ratio kept (explicit
  16-1920, may upscale, lanczos scaling). `--quality N` is 0-100
  (default 80); `--lossless` keeps every pixel exact (quality then
  sets compression effort only, and the preset is deliberately not
  passed because libwebp presets reset the lossless flag and would
  silently make the export lossy); `--preset` picks libwebp content
  tuning (`drawing` default, `photo`, `picture`, `icon`, `text`,
  `default`, `none`). `--loop N` sets the loop count (0 = forever,
  the default), `--start`/`--duration` trim a window out of the
  scene, and `--captions` plus the usual caption options burns each
  frame's cue in exactly as the MP4 does (captions past the scene
  end are an error). Everything is validated before any output is
  written -- bad fps/width/loop/quality/preset, a trim window past
  the scene end, or more than 3600 frames -- with plain errors; the
  encode writes a temporary file moved into place only on success,
  so a failure leaves no partial WebP and never clobbers a previous
  one. New module `reelcrew/webp.py`. Python API: `export_webp()`,
  `webp_plan()`, `build_webp_command()`, `WebpPlan`, `WebpResult`,
  `WebpError`, `WEBP_PRESETS` exported from the package.
- Tests for plan defaults and caps (fps/width ceilings, no invented
  frames, aspect-preserving scaling and upscaling, trim windows,
  quality/lossless/preset carried), the validation matrix and
  frame-count guard, caption validation against the scene, invalid
  exports writing nothing and preserving an existing file, the
  exact ffmpeg command shape (including lossless omitting the
  preset), and real WebP exports checked by RIFF/WEBP header bytes
  (VP8X canvas size, ANIM loop count, ANMF frame chunks, VP8L
  lossless bitstream) and ffprobe frame counts, caption burn-in
  changing the picture, and the CLI including lossless with
  captions and invalid options.

## 0.6.0 — 2026-12-23

- Contact-sheet export: `python3 -m reelcrew sheet scene.html -o
  sheet.png` tiles exact frames into one PNG grid for reviewing
  chosen moments side by side. Every tile is a frame the film really
  contains, snapped to the frame grid like the still export. Tiles
  are picked one way: `--count N` (default 9, 1-120, no more than
  the scene's frame count) samples segment midpoints snapped to
  distinct frames, or `--at SECONDS,...` names explicit instants
  (each snapped to its containing frame, order kept; instants on
  the same frame or at/past the exact end are errors). `--cols N`
  (1-12) sets the grid, near-square by default; `--width PX`
  (48-1920) is the tile width with the aspect ratio kept (default
  320 or the scene width; explicit widths may upscale), shrinking
  area-averaged and enlarging nearest-neighbour via the still
  export's scaler. Tiles are labelled `F<frame> <time>S` on a dark
  bar (`--no-labels` for a clean grid), `--gap PX` (0-64, default
  8) and `--background COLOUR` (default `#181a20`) style the sheet,
  and `--captions` plus the usual caption options burns each
  frame's cue into its tile exactly as the MP4 does. Everything is
  validated before any output is written (with a sheet-size guard),
  and the PNG lands via a temporary file moved into place, so a
  failure leaves no partial sheet and never clobbers a previous
  one. No ffmpeg needed. New module `reelcrew/sheet.py`. Python
  API: `export_sheet()`, `sheet_plan()`, `sheet_png()`,
  `parse_sheet_times()`, `SheetPlan`, `SheetResult`, `SheetError`
  exported from the package.
- Tests for even/explicit tile selection and frame snapping
  (including same-frame and exact-end rejection), near-square and
  explicit grids, tile scaling/upscaling, labels on/off, gap and
  background colours, partial last rows, caption burn-in per tile
  and past-the-end rejection, the validation matrix and size
  guard, atomic export preserving a previous sheet, and the CLI
  including mutually exclusive `--count`/`--at`.

## 0.5.0 — 2026-12-22

- Animated GIF export: `python3 -m reelcrew gif scene.html -o
  preview.gif` exports one scene as the inline-playing preview for
  READMEs, issues and chat. Frames come from the same rasterizer as
  the MP4 render, sampled by time, and ffmpeg builds an optimal
  palette from the actual frames (`palettegen` weighted towards
  inter-frame change, `paletteuse` to apply it) in a single pass, so
  flat scene colours stay exact. Defaults are preview-sized because
  GIFs grow fast: `--fps` is a cap (default 15, never above the
  scene's own fps, at most 50 -- GIF delays are hundredths of a
  second), `--width` defaults to the scene width capped at 640px
  with the aspect ratio kept (explicit 16-1920, may upscale,
  lanczos scaling). `--loop N` sets the loop count (0 = forever,
  the default), `--colors N` caps the palette (2-256), `--dither`
  picks `sierra2_4a` (default), `bayer`, `floyd_steinberg` or
  `none`, and `--start`/`--duration` trim a window out of the
  scene. Everything is validated before any output is written --
  bad fps/width/loop/colours/dither, a trim window past the scene
  end, or more than 3600 frames -- with plain errors; the encode
  writes a temporary file moved into place only on success, so a
  failure leaves no partial GIF and never clobbers a previous one.
  New module `reelcrew/gif.py`. Python API: `export_gif()`,
  `gif_plan()`, `build_gif_command()`, `GifPlan`, `GifResult`,
  `GifError` exported from the package.
- Tests for plan defaults and caps (fps/width ceilings, no invented
  frames, aspect-preserving scaling and upscaling, trim windows),
  the validation matrix and frame-count guard, invalid exports
  writing nothing and preserving an existing file, the exact
  ffmpeg command shape, and real GIF exports checked by header
  bytes (GIF89a, logical-screen size, NETSCAPE loop count) and
  ffprobe frame counts, including through the CLI.

- Single-frame still export: `python3 -m reelcrew frame scene.html
  -o poster.png` exports one chosen frame as a PNG poster/thumbnail
  from the same rasterizer as the MP4 render, so the still is a frame
  the film really contains. The frame is picked one way at most:
  `--frame N` (0 = first), `--at SECONDS` (the containing frame,
  snapped to the frame grid), or `--fraction F` (0 <= F < 1 of the
  duration); with no selector the middle frame is used, and the exact
  end -- which has no frame -- is an error rather than a blank
  poster. `--width PX` (16-3840) rescales keeping the aspect ratio
  (area-averaged shrinking so thin lines fade instead of vanishing,
  nearest-neighbour enlarging so flat colours stay crisp, with a
  pixel-count guard for tall scenes). `--captions PATH` plus the
  usual caption options burns that frame's cue in exactly as the MP4
  does, drawn at scene size before scaling. Everything is validated
  before any output is written, and the PNG lands via a temporary
  file moved into place, so a failure leaves no partial file and
  never clobbers a previous still. No ffmpeg needed (the PNG encoder
  is shared with the storyboard). New module `reelcrew/still.py`.
  Python API: `export_still()`, `still_plan()`, `still_png()`,
  `scale_frame()`, `StillPlan`, `StillResult`, `StillError` exported
  from the package.
- Tests for the three selectors and their boundaries (containing-
  frame snapping, exact-end rejection, mutual exclusion, middle-
  frame default), width/aspect and pixel guards, area-average and
  nearest-neighbour scaling pixel-exactly (including a thin line
  surviving a shrink at quarter strength), still pixels matching the
  chosen frame, caption burn-in and past-the-end rejection, atomic
  export preserving a previous still on failure, and the CLI
  including mutually exclusive selectors and caption modifiers
  without `--captions`.

- Batch rendering: `python3 -m reelcrew batch batch.json` renders
  many scenes to many MP4s from one JSON manifest
  (`{"defaults": {...}, "jobs": [{"scene": ..., "output": ...},
  ...]}`; a bare list of jobs is shorthand; paths resolve relative
  to the manifest file; at most 256 jobs). Each job takes optional
  `name` (unique label), `fps` (1-60, scene sampled by time at the
  new rate), `width` (even, 16-3840, aspect kept with the height
  rounded to even, area-average/nearest-neighbour scaling as in
  the still export), `duration` (scene time-scaled to fit, as in a
  timeline), and `audio` / `captions` in the same string-or-object
  forms as render/timeline, fitted to that job's film length with
  captions burned in at the output size. `defaults` sets any of
  those options for every job; a job's value wins, audio/caption
  objects merge key by key, and `"audio": null` /
  `"captions": null` turns a default track off for one job. Every
  job is validated before any rendering starts -- missing or
  unparseable scenes, missing audio/caption files, bad options,
  captions past the film end, fades longer than the film,
  non-`.mp4` outputs, duplicate outputs or names, an output that
  would overwrite any input or the manifest, unknown keys -- and
  all problems are reported together, each naming its job.
  Rendering is all-or-nothing: films encode to temporary files
  beside their outputs and move into place only after every job
  succeeds, so a failure leaves every previous output untouched,
  no temporary files, and no folders it created. `--dry-run`
  validates and prints the plan writing nothing (no ffmpeg
  needed); `--json` prints the per-job summary and totals, and
  errors as JSON too, with exit code 1. New module
  `reelcrew/batch.py`. Python API: `load_batch()`, `parse_batch()`,
  `render_batch()`, `Batch`, `BatchJob`, `BatchResult`,
  `BatchJobResult`, `BatchError` exported from the package.
- Tests for defaults/overrides and fps/width/duration math,
  manifest-relative paths, audio/caption string/object/merge/null
  forms, the validation matrix (manifest shape, job options,
  output rules including duplicates by different spelling and
  overwriting inputs or the manifest, audio/caption errors), all
  job errors reported together, dry runs writing nothing (not even
  folders), validation and render failures leaving every previous
  output untouched with no temp files or created folders left,
  missing-ffmpeg and deleted-input preflight, a real two-job batch
  (fps/width/duration overrides plus audio and captions) probed
  with ffprobe for size, frame count and the AAC stream, and the
  CLI in text/JSON/dry-run/error modes with exit codes.

## 0.4.0 — 2026-12-22

- SRT caption burn-in for `render` and `timeline`: `--captions
  PATH` burns SubRip cues into the picture (white centred text on a
  translucent dark bar, wrapped to the canvas width, explicit line
  breaks kept) so they show in every player. Timing is exact to
  the frame -- cue times are integer milliseconds and a cue shows
  on frame `i` exactly when `start <= i / fps < end`, computed with
  integer arithmetic so boundary cues never land a frame early or
  late; for timelines cues are timed against the total runtime and
  drawn over crossfades. `--caption-size PX` (default automatic,
  ~1/18 of frame height), `--caption-position bottom|top|center`
  (default bottom) and `--caption-margin PX` place the text. A
  timeline JSON may declare the captions instead
  (`"captions": {"file": ..., "size": ..., "position": ...,
  "margin": ...}`, file resolved relative to the timeline file);
  CLI options override the JSON. The parser accepts a BOM, CRLF,
  missing sequence numbers and dot milliseconds, and strips inline
  markup (`<i>`, `{\an8}`). Everything is validated before any
  output is written -- missing/empty/unparseable SRT, out-of-order
  or overlapping cues, a cue ending past the film or falling
  between frames, a word wider than the frame, bad
  size/position/margin, unknown JSON keys, or a `--caption-*`
  modifier without `--captions` -- with plain errors naming the
  cue and no partial MP4. New module `reelcrew/captions.py`.
  Python API: `CaptionTrack`, `CaptionCue`, `parse_srt()`,
  `load_captions()`, `make_caption_track()`, `parse_captions()`,
  `validate_captions()`, `wrap_caption_lines()`, `draw_captions()`,
  `CaptionError` exported from the package, plus `captions=`
  parameters on `render()` / `render_timeline()` and `captions` in
  the timeline summary and results.
- Tests for SRT parsing (BOM/CRLF/numberless cues, tag stripping,
  timing errors, overlaps), frame-exact cue boundaries, the
  validation matrix (past film end, between frames, over-wide word,
  modifiers without `--captions`), wrapping and bar/text drawing
  at all three positions, timeline JSON captions, CLI failures
  writing no output, and real ffmpeg renders (single scene and
  timeline, JSON captions plus CLI override) probed with ffprobe.
- Audio track support for `render` and `timeline`: `--audio PATH`
  muxes one music/voice track into the MP4 as AAC (192k, stereo,
  48 kHz), fitted to the film exactly -- longer audio is trimmed,
  shorter audio is padded with silence, and `--audio-loop` repeats
  it until the film ends instead of padding. `--audio-volume` is
  0-2 (1 = unchanged); `--audio-fade-in` / `--audio-fade-out` are
  seconds, with the fade-out anchored to the end of the film even
  when the source is shorter. For timelines the fitted length is the
  total runtime (scene durations minus crossfade overlaps), and a
  timeline JSON may declare the track instead
  (`"audio": {"file": ..., "volume": ..., "fade_in": ...,
  "fade_out": ..., "loop": ...}`, file resolved relative to the
  timeline file); CLI options override the JSON track. Everything is
  validated before any output is written -- missing/empty audio
  file, volume outside 0-2, negative fades, fades together longer
  than the film, unknown JSON keys, or an `--audio-*` modifier
  without `--audio` -- with plain errors and no partial MP4. Without
  `--audio` the output is silent (`-an`), exactly as before. New
  module `reelcrew/audio.py`; the ffmpeg command is now built by a
  pure `build_encode_command()`. Python API: `AudioTrack`,
  `validate_audio()`, `make_audio_track()`, `parse_audio()`,
  `audio_filter()`, `audio_input_args()`, `AudioError`,
  `build_encode_command()`, `render()`, `RenderResult`,
  `RenderError` exported from the package, plus `audio=` parameters
  on `render()` / `render_timeline()` and `audio` in the timeline
  summary and results.
- Tests for the validation matrix (missing/empty file, volume range,
  fades vs film length, modifiers without `--audio`, JSON parsing),
  the filter/input/command builders (trim/pad/volume/fade chain,
  loop as an input option, AAC mapping, silent default), timeline
  JSON audio resolution and errors, CLI failure writing no output,
  and real ffmpeg renders with a generated tone: short tone padded
  to the film, looped tone still sounding in the last segment, long
  tone trimmed, and a two-scene timeline with JSON audio plus a CLI
  override -- each probed for h264 + AAC streams and duration.

## 0.3.0 — 2026-12-21

- Multi-scene timelines: `python3 -m reelcrew timeline timeline.json
  -o film.mp4` joins HTML scenes listed in a JSON timeline file into
  one MP4. Scene paths resolve relative to the timeline file. Each
  entry is a path string or an object with `file`, an optional
  `duration` override (the scene's animation is time-scaled to fit),
  and an optional `crossfade` into the next scene; a top-level
  `crossfade` sets the default for every join and a top-level `fps`
  the output frame rate (default: first scene's fps). A bare JSON
  list is shorthand for `{"scenes": [...]}`. Total runtime is the
  scene durations minus the crossfade overlaps. Everything is
  validated before any output is written -- missing timeline/scene
  files, invalid JSON, empty scene list, unknown keys, non-positive
  or non-numeric durations, negative crossfades, a crossfade as long
  as a neighbouring scene, a middle scene too short for its two
  fades, a crossfade on the last scene, bad fps, and mismatched
  scene sizes -- with plain errors naming the offending scene. The
  ffmpeg encoding pipe is now shared (`encode_frames`) between
  single-scene and timeline rendering. Python API: `load_timeline()`,
  `parse_timeline()`, `render_timeline()`, `blend_frames()`,
  `Timeline`, `TimelineEntry`, `TimelineResult`, `TimelineError`
  exported from the package.
- Tests for crossfade blending, total-duration/start/frame math,
  duration-override time scaling, relative-path resolution, fps
  handling, the full validation matrix (including that a failed CLI
  run writes no output), and end-to-end MP4 rendering of two scenes
  with a crossfade.
- Beat and handoff helpers (`reelcrew/beats.py`): beat-to-frame math
  that rounds once from each beat's absolute time
  (`offset + beat * 60 / bpm`), so landings never drift the way an
  accumulated rounded frames-per-beat step does; settle-frame
  budgeting (frames a landing must sit still before the beat, rounded
  up, with fit/shortfall reporting per landing and for one hero
  landing); and traveller handoff validation comparing a join's exit
  values against its arrival values within a tolerance, reporting
  mismatches and one-sided values. New CLI:
  `python3 -m reelcrew beats --bpm N --duration S [--fps 24]
  [--offset S] [--settle S] [--every N] [--json]`. Timelines declare
  handoffs per scene (`"exit"` / `"arrival"` number objects, top-level
  `"handoff_tolerance"`); declared joins are validated before any
  output is written and a mismatch fails naming the join and both
  values. Python API: `plan_beats()` / `beat_plan()`, `beat_time()`,
  `beat_frame()`, `frame_for_time()`, `settle_frames()`,
  `hero_landing()`, `validate_handoffs()`, `parse_handoff()`,
  `BeatLanding`, `HeroLanding`, `Handoff`, `HandoffIssue`,
  `HandoffReport`, `BeatError` exported from the package, plus
  `Timeline.handoffs()` / `Timeline.handoff_report()`.
- Tests for absolute-time rounding (including the 100 BPM drift case),
  half-frame rounding, offsets, subdivisions, settle budgeting and
  hero-landing shortfalls, handoff matching/mismatch/tolerance/
  one-sided values, timeline handoff integration, and the `beats`
  CLI in text and JSON modes.

## 0.2.0 — 2026-12-21

- Storyboard contact-sheet export:
  `python3 -m reelcrew storyboard scene.html -o sheet.png
  [--frames 6] [--columns 3] [--thumb-width 320]` samples frames evenly
  across the scene (segment midpoints, so never the opening instant or
  the exact end), shrinks them to thumbnails (nearest-neighbour, aspect
  kept, never upscaled), and tiles them into one PNG grid with a frame
  number + timestamp label on a dark bar under each thumbnail. The PNG
  writer is a small standard-library encoder (`zlib`/`struct`), so a
  storyboard needs no ffmpeg and no image library. Invalid options fail
  with a plain error before any file is written. Python API:
  `storyboard()`, `sample_times()`, `StoryboardResult`,
  `StoryboardError` exported from the package.
- Tests for sampling times, grid math, PNG signature/dimensions/pixels,
  label rendering, invalid options, and the CLI end to end on
  `examples/hello.html`.

## 0.1.0 — Phase 1: engine core

- HTML scene format: one `<section class="scene">` canvas with timed
  `rect` / `circle` / `text` elements in `data-*` attributes, motion with
  easing, opacity and fades, and plain validation errors.
- Renderer: standard-library rasterizer (including a tiny built-in bitmap
  font) piping RGB frames to ffmpeg/libx264 for MP4 output.
- CLI: `python3 -m reelcrew render scene.html -o out.mp4` and
  `python3 -m reelcrew inspect scene.html`.
- QC: `python3 -m reelcrew check scene.html [--json] [--strict]`
  validates a scene and reports likely mistakes before rendering --
  errors (empty scene, fully off-canvas elements, opacity 0, characters
  the built-in font cannot draw, windows containing no frame instant)
  and warnings (blank timeline gaps, static holds over 5s with no
  motion or fade, duplicated overlapping text, faint or
  background-coloured elements, over-long fades, text wider than the
  canvas). Exit codes: 0 = no errors, 1 = errors found (warnings too
  under `--strict`), 2 = command-line usage error; an unparseable scene
  is reported as a single `invalid-scene` error, in JSON too.
- `examples/hello.html` animated example scene.
- Unit tests for parsing, validation, timeline visibility, frame drawing,
  the QC checks and their exit codes, and end-to-end MP4 rendering.
