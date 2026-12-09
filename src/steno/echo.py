"""Keeping the speakers out of the microphone.

Steno records two tracks: the microphone (`you`) and the monitor of whatever
the machine is playing (`them`). On headphones those are genuinely separate
signals. On speakers they are not — the microphone hears the far side coming
out of the speakers, so `you.wav` contains a delayed, room-coloured copy of
`them.wav`, and every question the transcript is supposed to answer about who
said something becomes a coin flip.

There is one fix, after the fact: `cancel_file()` follows the delay between
the two tracks through the file and adapts a filter that models the path from
the speakers back into the mic. The reference signal that filter needs is exactly what `them.wav`
already is.

A live PipeWire canceller in front of the microphone was tried and taken back
out: it left two permanent recording streams in every mixer and kept the mic hot
whenever anything woke the speaker path. Offline is enough — on speakers, run
`steno clean-echo` and the bleed comes out. It lives behind a command rather
than running on its own (it is lossy and best-effort) and never overwrites the
original.
"""
from __future__ import annotations

import wave
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from .playback import clean_path

ERLE_WORTHWHILE_DB = 3.0  # below this the canceller found nothing
MIN_RMS = 1e-4  # silence floor for the reference channel
MIN_BLOCKS = 2  # need at least two blocks to estimate a filter
SAMPLE_WIDTH_16BIT = 2  # bytes per sample in the WAV files we read

# --------------------------------------------------------------------- offline

# 64 ms blocks at 16 kHz. Long enough that an hour of audio is tens of thousands
# of iterations rather than millions; short enough to track a room.
BLOCK = 1024
# Eight blocks of tail: half a second of echo path, which covers a laptop's
# speaker-to-mic delay and the buffering on either side of it with room to spare.
# Measured: a longer tail buys nothing, because what limits this is the speaker
# distorting the signal, not the room being bigger than half a second.
PARTITIONS = 8
# All partitions share one normalisation, so the stability bound is 2/PARTITIONS.
# 0.15 sits comfortably under it; 0.5 diverges, loudly and audibly.
STEP = 0.15
# Residual suppression. What the adaptive filter cannot reach is the part of the
# echo that is not a linear function of the reference — mostly the speaker's own
# distortion — so it is attenuated by gain rather than subtracted.
SUPPRESS_FRAME = 512
SUPPRESS_OVER = 2.0
SUPPRESS_FLOOR = 0.1
# The linear estimate is a lower bound on the echo. Speaker distortion is a
# nonlinear function of what was played, so energy lands in bands the filter
# never predicted (harmonics). The far track is the other proxy for "this
# could be theirs". It is only usable after the same room gain the filter
# measured: speakers are loud and the mic is not, and an unscaled far level
# eats your own quiet speech along with the bleed. That gain is taken from
# blocks where the filter was not making things worse; a diverged filter
# inflates estimate energy and would turn the far proxy into a mute-everything
# knob.
FAR_ECHO_WEIGHT = 0.8
# Relative energy gate, after suppression. Residual during far speech is quiet
# next to them; your own voice is not. Absolute RMS cannot tell them apart
# (both sit near 0.005 on a laptop), so the comparison is concurrent with the
# far track. Keep only what is at least as loud as them: residual after a hard
# suppress still sits at 0.2-1x far in short bursts, which is exactly what ASR
# re-attributes as "Yes." / "Okay." next to the same words on `them`. Anything
# quieter than the speaker goes to silence. That mutes quiet questions and
# backchannels during loud talk; you.wav is sacred, and the clean copy is
# lossy on purpose. The window is 50 ms, not a frame of speech: 20 ms peaks
# of residual clear a ratio on their own and hangover then holds the gate.
GATE_FRAME_S = 0.05
GATE_RATIO = 1.0
# Keep the last syllable of your own speech through a brief dip in the ratio,
# but only when the speech clearly dominated them. A borderline keep is still
# residual and must not hold the gate open for ASR. Mute edges fade so the
# gate does not click.
GATE_HANGOVER_S = 0.05
GATE_HANGOVER_RATIO = 2.0
GATE_FADE_S = 0.01
# How far apart the two recordings are allowed to be before we give up on
# aligning them and assume something other than echo is going on.
MAX_DELAY_S = 1.0
# The delay is followed through the file, not taken once: a capture that
# loses samples moves it. On 20261020-140743 (#38) the far track lost them
# for its first seven minutes and in 5.3 ms steps after, so the lag went
# from 47 ms to 677 ms and back to 378 ms. It is measured on windows of
# TRACK_WINDOW_S (rounded up to a power of two) every TRACK_HOP_S, and a
# window counts only when its correlation peak stands TRACK_MIN_PEAK times
# above the mean: there, wrong peaks stood 5 to 10 times above it and right
# ones 30 and more. A median over TRACK_MEDIAN counted windows drops a lone
# wrong one, and a change under TRACK_MIN_STEP_S is a lag between two samples
# read one way and then the other, not a step: the steps there were 5.3 ms.
TRACK_WINDOW_S = 4.0
TRACK_HOP_S = 2.0
TRACK_MIN_PEAK = 20.0
TRACK_MEDIAN = 5
TRACK_MIN_STEP_S = 0.001
# The reference is aligned this far ahead of the measured lag, so that the
# echo starts a little way into the filter: a lag measured a few samples
# long, or a step to a shorter one, would otherwise ask the filter for a
# tap before its first.
ALIGN_MARGIN_S = 0.02
# RMS below which a block of reference audio counts as nothing playing.
ACTIVITY_FLOOR = 1e-3
# Blocks of each track a pass holds at once: 65 s at 16 kHz, a few MB. A
# meeting is never in memory whole; whole, six hours took 15 GB (#56).
STRETCH_BLOCKS = 1024


@dataclass(frozen=True)
class Cancellation:
    """What a cleaning pass actually achieved, in numbers rather than vibes."""

    delay_s: float
    erle_db: float
    seconds: float
    muted_s: float = 0.0

    @property
    def worthwhile(self) -> bool:
        """Did it remove enough to be worth keeping?

        Below a few dB the filter found nothing to cancel, which is the normal
        and happy outcome for a meeting recorded on headphones.
        """
        return self.erle_db >= ERLE_WORTHWHILE_DB


class _Wav:
    """A 16-bit mono WAV file, sliced as the float32 array a whole read
    would give but read only a slice at a time."""

    def __init__(self, handle: wave.Wave_read) -> None:
        self._handle = handle
        self.rate = handle.getframerate()
        self._frames = _frames_held(handle)

    def __len__(self) -> int:
        return self._frames

    def __getitem__(self, span: slice):
        import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

        start, stop, _ = span.indices(self._frames)
        if stop <= start:
            return np.zeros(0, dtype="float32")
        self._handle.setpos(start)
        raw = self._handle.readframes(stop - start)
        return np.frombuffer(raw, dtype="<i2").astype("float32") / 32768.0


def _frames_held(handle: wave.Wave_read) -> int:
    """The whole frames the file holds, which a file cut short, or one
    whose writer never came back to its header, has fewer of than its
    header says."""
    size = handle.getsampwidth() * handle.getnchannels()
    claimed = handle.getnframes()

    def held(frames: int) -> bool:
        handle.setpos(frames - 1)
        try:
            return len(handle.readframes(1)) == size
        except RuntimeError:  # wave's word for a seek past the RIFF chunk
            return False

    if claimed == 0 or held(claimed):
        return claimed
    fewest, most = 0, claimed - 1
    while fewest < most:
        middle = (fewest + most + 1) // 2
        if held(middle):
            fewest = middle
        else:
            most = middle - 1
    return fewest


@contextmanager
def _open(path: Path) -> Iterator[_Wav]:
    with wave.open(str(path)) as handle:
        if handle.getsampwidth() != SAMPLE_WIDTH_16BIT or handle.getnchannels() != 1:
            msg = f"{path.name}: expected 16-bit mono"
            raise ValueError(msg)
        yield _Wav(handle)


def _write(path: Path, chunks: Iterable, rate: int) -> None:
    """Write `chunks` of samples as one 16-bit WAV, under a scratch name
    until the last is in: sync never sends a `.tmp`, and a track cleaned
    halfway never takes the clean copy's name."""
    import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

    scratch = path.with_name(path.name + ".tmp")
    try:
        with wave.open(str(scratch), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(SAMPLE_WIDTH_16BIT)
            handle.setframerate(rate)
            for chunk in chunks:
                clipped = np.clip(chunk, -1.0, 1.0)
                handle.writeframes((clipped * 32767.0).astype("<i2").tobytes())
        scratch.replace(path)
    except BaseException:
        scratch.unlink(missing_ok=True)
        raise


# Where the microphone's lag behind the reference changes: (first sample,
# lag in samples) pairs in order, the first at sample 0.
Track = Sequence[tuple[int, int]]


def _correlate(a, b, limit: int) -> tuple[int, float]:
    """The lag of `a` behind `b` within ±`limit` samples, and how far its
    correlation peak stands above the mean.

    Generalised cross-correlation with phase transform: dividing out the
    magnitude leaves only phase, so the peak is where the two signals line
    up rather than where they are both merely loud.
    """
    import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

    size = 1 << (2 * len(a) - 1).bit_length()
    cross = np.fft.rfft(a, size) * np.conj(np.fft.rfft(b, size))
    cross /= np.abs(cross) + 1e-12
    corr = np.fft.irfft(cross, size)
    # Only lags within the plausible range, both signs: which of the two
    # `parec` processes started first is not something we control.
    joined = np.concatenate([corr[-limit:], corr[:limit + 1]])
    peak = int(np.argmax(joined))
    return peak - limit, float(joined[peak] / (np.mean(np.abs(joined)) + 1e-12))


def estimate_delay(mic, ref, rate: int, max_delay_s: float = MAX_DELAY_S) -> int:
    """Samples the microphone lags the reference by, as one number.

    Measured over several windows and taken as a median, because any single
    window can land on a stretch where only one side is talking and
    correlate with noise.
    """
    import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

    limit = int(max_delay_s * rate)
    usable = min(len(mic), len(ref))
    if usable <= limit * 2:
        return 0
    # 32 s at 16 kHz, or the largest power of two that fits a short recording.
    window = min(1 << 19, 1 << (usable.bit_length() - 1))

    starts = np.linspace(0, max(0, usable - window), 9, dtype=int)
    votes: list[int] = []
    for start in starts:
        a = mic[start:start + window]
        b = ref[start:start + window]
        if len(a) < window or len(b) < window:
            continue
        if float(np.sqrt(np.mean(b * b))) < MIN_RMS:
            continue  # nothing playing: nothing to align to
        votes.append(_correlate(a, b, limit)[0])
    if not votes:
        return 0
    return int(np.median(votes))


def delay_track(mic, ref, rate: int) -> list[tuple[int, int]]:
    """The microphone's lag behind the reference through the file, as
    `Track` pairs; empty when no window found an alignment."""
    import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

    limit = int(MAX_DELAY_S * rate)
    window = 1 << (int(TRACK_WINDOW_S * rate) - 1).bit_length()
    hop = int(TRACK_HOP_S * rate)
    usable = min(len(mic), len(ref))
    centres: list[int] = []
    lags: list[int] = []
    for start in range(0, usable - window + 1, hop):
        a = mic[start:start + window]
        b = ref[start:start + window]
        if float(np.sqrt(np.mean(b * b))) < MIN_RMS:
            continue
        lag, peak = _correlate(a, b, limit)
        if peak >= TRACK_MIN_PEAK:
            centres.append(start + window // 2)
            lags.append(lag)
    half = TRACK_MEDIAN // 2
    min_step = TRACK_MIN_STEP_S * rate
    track: list[tuple[int, int]] = []
    for i in range(len(lags)):
        # A lag one of the windows measured, not the mean of two at the ends.
        near = sorted(lags[max(0, i - half):i + half + 1])
        steady = near[(len(near) - 1) // 2]
        if track and abs(track[-1][1] - steady) < min_step:
            continue
        # A change is taken to fall halfway between the windows that saw it.
        start = 0 if not track else (centres[i - 1] + centres[i]) // 2
        track.append((start, steady))
    return track


def typical_lag(track: Track, length: int) -> int:
    """The lag that holds for the middle sample, sorted by lag: the median
    over the file's length."""
    if not track:
        return 0
    ends = [start for start, _ in track[1:]] + [length]
    spans = sorted((lag, end - start) for (start, lag), end in zip(track, ends, strict=True))
    seen = 0
    for lag, span in spans:
        seen += span
        if seen * 2 >= length:
            return lag
    return spans[-1][0] if spans else 0


def cancel(mic, ref, rate: int, delay: int | Track, suppress: bool = True):
    """Subtract the reference from the microphone, lagged by `delay`: one
    number of samples, or a `Track` of them.

    Returns ``(cleaned, ERLE dB, muted seconds)``.

    A partitioned frequency-domain adaptive filter — the standard multi-delay
    block filter. Each block of reference audio is convolved with a filter that
    is itself updated from how much echo was left over last time, so the thing
    it converges on is a model of the room: the speaker, the air, the desk, and
    the microphone's own colouring of all three.

    There is deliberately no double-talk detector. Your own voice is not
    correlated with what the speakers are playing, so over an hour it pushes the
    filter in no particular direction and averages out of the gradient; a
    detector would converge faster on a short clip and is one more thing to get
    wrong on a long one. Blocks where nothing was playing are skipped, since
    they have nothing to teach.

    What the linear filter cannot reach is then attenuated and, when the far
    side is clearly dominant, gated. ERLE is measured on the linear stage only,
    so the number stays comparable across runs; the gate reports its own
    contribution as muted seconds.
    """
    import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

    measured, gate, chunks = _two_passes(mic, ref, rate, delay, suppress)
    out = np.concatenate(list(chunks))
    return out, measured.erle, gate.muted_s if gate else 0.0


@dataclass
class _Measured:
    """What the linear stage did over the file."""

    energy_in: float = 0.0
    energy_out: float = 0.0
    # Per-block estimate/far gains, from blocks where the filter was not
    # making the signal worse. A diverged filter inflates estimate energy and
    # would turn the far proxy into a mute-everything knob.
    gains: list[float] = field(default_factory=list)

    @property
    def erle(self) -> float:
        import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

        if self.energy_in > 0 and self.energy_out > 0:
            return 10.0 * float(np.log10(self.energy_in / self.energy_out))
        return 0.0

    @property
    def path_gain(self) -> float:
        import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

        return float(np.median(self.gains)) if self.gains else 0.0


def _two_passes(mic, ref, rate: int, delay: int | Track, suppress: bool):
    """What the filter measured over the whole file, the relative gate if
    one applies, and the cleaned microphone to come, in stretches.

    Suppression needs a gain only the whole file gives, so the filter runs
    twice: once to measure, then again as the stretches are taken, rather
    than keep its output of the whole file in memory (#56).
    """
    import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

    measured = _Measured()
    if len(mic) // BLOCK < MIN_BLOCKS:
        return measured, None, iter([np.array(mic[:], dtype="float32")])
    for _stretch in _filtered(mic, ref, rate, delay, measured):
        pass
    if not suppress:
        again = _filtered(mic, ref, rate, delay, _Measured())
        return measured, None, (residual for residual, _estimate, _far in again)
    # The relative gate only applies when the filter actually found echo.
    # On headphones the far track is still "active", and gating on its
    # level alone would punch holes in your own voice.
    gate = _Gate(rate) if measured.erle >= ERLE_WORTHWHILE_DB else None
    again = _filtered(mic, ref, rate, delay, _Measured())
    return measured, gate, _cleaned(again, measured.path_gain, gate)


def _filtered(mic, ref, rate: int, delay: int | Track, measured: _Measured):
    """The microphone less the filter's estimate of the echo, a stretch of
    `STRETCH_BLOCKS` blocks at a time, in order: `(residual, estimate,
    far)`, `far` being the reference aligned to the stretch. Adds what the
    filter measures to `measured`."""
    import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

    n = BLOCK
    bins = n + 1
    length = len(mic)
    blocks = length // n
    ahead = _ahead(delay, rate)
    weights = np.zeros((PARTITIONS, bins), dtype="complex128")
    history = np.zeros((PARTITIONS, bins), dtype="complex128")
    power = np.zeros(bins)
    # Below this the speakers were silent, and a silent block cancels perfectly
    # for reasons that say nothing about the filter.
    floor = ACTIVITY_FLOOR ** 2 * n

    for at in range(0, length, STRETCH_BLOCKS * n):
        end = min(length, at + STRETCH_BLOCKS * n)
        # One block before the stretch too: each block is filtered with the
        # one before it.
        lo = max(0, at - n)
        far = _align_span(ref, ahead, lo, end)
        heard = np.asarray(mic[at:end])
        out = np.array(heard, dtype="float32")
        estimated = np.zeros_like(out)
        for m in range(max(1, at // n), min(blocks, end // n)):
            block = far[(m - 1) * n - lo:(m + 1) * n - lo]
            history = np.roll(history, 1, axis=0)
            history[0] = np.fft.rfft(block)

            estimate = np.fft.irfft(np.sum(weights * history, axis=0))[n:]
            near = heard[m * n - at:(m + 1) * n - at]
            residual = near - estimate
            out[m * n - at:(m + 1) * n - at] = residual
            estimated[m * n - at:(m + 1) * n - at] = estimate

            current = far[m * n - lo:(m + 1) * n - lo]
            if float(current @ current) < floor:
                continue
            measured.energy_in += float(near @ near)
            measured.energy_out += float(residual @ residual)
            if float(residual @ residual) <= float(near @ near):
                measured.gains.append(
                    float(np.sqrt(np.mean(estimate * estimate) / np.mean(current * current)))
                )

            if not power.any():
                # Started from zero, the normalisation is still tiny when the
                # first active blocks come, which are often a far side barely
                # above the floor: the step is divided by that, and the filter
                # grows to several times its settled size and takes a minute to
                # come back, louder than the mic all the while (#38). So it
                # starts as if every partition held this block.
                power = PARTITIONS * np.abs(history[0]) ** 2
            power = 0.9 * power + 0.1 * np.sum(np.abs(history) ** 2, axis=0)
            padded = np.concatenate([np.zeros(n, dtype="float32"), residual])
            error = np.fft.rfft(padded)
            gradient = np.conj(history) * error * (STEP / (power + 1e-6))
            # Keep the filter causal and no longer than its partition: the update is
            # computed in the frequency domain, where nothing stops it from growing
            # a tail that wraps around and models the future.
            taps = np.fft.irfft(gradient, axis=1)
            taps[:, n:] = 0.0
            weights += np.fft.rfft(taps, axis=1)
        yield out, estimated, far[at - lo:]


def _cleaned(stretches: Iterable, path_gain: float, gate: _Gate | None):
    """The residual in `_filtered`'s `stretches` suppressed and, with
    `gate`, gated, in stretches."""
    suppressor = _Suppressor(path_gain)

    def gated(out, far):
        return out if gate is None else gate.feed(out, far)

    for residual, estimate, far in stretches:
        yield gated(*suppressor.feed(residual, estimate, far))
    yield gated(*suppressor.finish())
    if gate is not None:
        yield gate.finish()


def align(ref, delay: int, length: int):
    """Slide the reference by `delay` and make it exactly `length` samples.

    Padded rather than trimmed at the near end: the microphone track is what
    every offset in the transcript is measured against, so its length is not
    ours to change.
    """
    return align_track(ref, [(0, delay)], length)


def _ahead(delay: int | Track, rate: int) -> list[tuple[int, int]]:
    """`delay` as a `Track`, `ALIGN_MARGIN_S` ahead of the lag measured."""
    track = (list(delay) or [(0, 0)]) if isinstance(delay, Sequence) else [(0, int(delay))]
    margin = int(ALIGN_MARGIN_S * rate)
    return [(start, lag - margin) for start, lag in track]


def align_track(ref, track: Track, length: int):
    """As `align`, sliding each stretch of the reference by its own lag."""
    return _align_span(ref, track, 0, length)


def _align_span(ref, track: Track, lo: int, hi: int):
    """Samples `lo` to `hi` of `align_track(ref, track, length)`, for any
    `length` from `hi` on."""
    import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

    out = np.zeros(hi - lo, dtype="float32")
    ends = [start for start, _ in track[1:]] + [hi]
    for (start, lag), end in zip(track, ends, strict=True):
        first, last = max(start, lag, lo), min(end, len(ref) + lag, hi)
        if first < last:
            out[first - lo:last - lo] = ref[first - lag:last - lag]
    return out


class _Suppressor:
    """Turn down what is left of the echo, band by band, a stretch at a time.

    The adaptive filter can only remove the part of the echo that is a linear
    function of what was played; a laptop speaker is not linear, and what
    survives is a quieter, dirtier copy of the same words. It cannot be
    subtracted, but it can be attenuated wherever the echo estimate says most
    of the energy in a band was theirs and not yours.

    The linear estimate alone underestimates that leftover (harmonics land
    where the filter never predicted them). `far` is the delay-aligned
    playback, scaled by `path_gain` (how much of the far track the filter saw
    in the mic). Without that scale the far track is speaker-loud and would
    suppress your own quiet speech along with the bleed.

    Half-overlapped frames under a root-Hann window, applied twice, so the
    frames sum back to unity and a gain that changes between them does not
    click. Where you are the one talking the estimate is small next to what is
    actually there, the gain stays near one, and your voice comes through.

    A sample comes out once no later frame overlaps it, half a frame
    behind what went in; `finish` gives the rest.
    """

    def __init__(self, path_gain: float) -> None:
        import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

        self.frame = SUPPRESS_FRAME
        self.hop = SUPPRESS_FRAME // 2
        self.window = np.sqrt(np.hanning(self.frame + 1)[:self.frame])
        self.path_gain = path_gain
        # What came in from the next frame's start on: the residual, the
        # filter's estimate of the echo in it, and the aligned playback.
        self.left = self.echo = self.far = np.zeros(0, dtype="float32")
        # The overlap-add under the next frame, and the sum of its windows.
        self.out = np.zeros(self.frame, dtype="float32")
        self.norm = np.zeros(self.frame, dtype="float32")
        self.previous = None
        self.seen = 0
        self.given = 0

    def feed(self, residual, estimate, far):
        """The samples now final, and the playback aligned to them."""
        import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

        self.left = np.concatenate([self.left, residual])
        self.echo = np.concatenate([self.echo, estimate])
        self.far = np.concatenate([self.far, far])
        self.seen += len(residual)
        return self._frames()

    def finish(self):
        """`feed` for the rest, the input padded with silence past its end
        until the last frame ends on a whole hop."""
        import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

        before = self.given
        padded = (max(0, self.seen - self.frame) // self.hop + 1) * self.hop + self.frame
        silence = np.zeros(padded - self.given - len(self.left), dtype="float32")
        self.left = np.concatenate([self.left, silence])
        self.echo = np.concatenate([self.echo, silence])
        self.far = np.concatenate([self.far, silence])
        out, far = self._frames()
        last = self.out[:self.hop] / np.maximum(self.norm[:self.hop], 1e-9)
        keep = self.seen - before
        return np.concatenate([out, last])[:keep], np.concatenate([far, self.far])[:keep]

    def _frames(self):
        import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

        frame, hop, window = self.frame, self.hop, self.window
        count = max(0, (len(self.left) - frame) // hop + 1)
        done = np.empty(count * hop, dtype="float32")
        for i in range(0, count * hop, hop):
            spectrum = np.fft.rfft(self.left[i:i + frame] * window)
            echo_spectrum = np.fft.rfft(self.echo[i:i + frame] * window)
            proxy = np.abs(echo_spectrum)
            if self.path_gain > 0.0:
                far_spectrum = np.fft.rfft(self.far[i:i + frame] * window)
                far_level = float(np.sqrt(np.mean(np.abs(far_spectrum) ** 2)))
                proxy = np.maximum(
                    proxy, self.path_gain * FAR_ECHO_WEIGHT * far_level
                )
            gain = np.clip(
                1.0 - SUPPRESS_OVER * proxy / (np.abs(spectrum) + 1e-9),
                SUPPRESS_FLOOR, 1.0,
            )
            if self.previous is not None:
                gain = 0.5 * gain + 0.5 * self.previous
            self.previous = gain
            self.out += np.fft.irfft(spectrum * gain) * window
            self.norm += window * window
            done[i:i + hop] = self.out[:hop] / np.maximum(self.norm[:hop], 1e-9)
            self.out[:hop] = self.out[hop:]
            self.out[hop:] = 0.0
            self.norm[:hop] = self.norm[hop:]
            self.norm[hop:] = 0.0
        used = count * hop
        far = self.far[:used]
        self.left, self.echo, self.far = self.left[used:], self.echo[used:], self.far[used:]
        self.given += used
        return done, far


class _Gate:
    """`gate_far_dominant` a stretch at a time, on the same 50 ms frames. A
    frame is held until the next is decided: a mute that starts there fades
    out the end of this one."""

    def __init__(self, rate: int) -> None:
        import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

        self.rate = rate
        self.frame = max(1, int(GATE_FRAME_S * rate))
        self.fade = max(1, int(GATE_FADE_S * rate))
        self.hangover = max(1, int(GATE_HANGOVER_S / GATE_FRAME_S))
        self.remaining = 0
        self.muted = 0
        # What came in past the last whole frame, and the playback beside it.
        self.near = self.far = np.zeros(0, dtype="float32")
        self.held = None
        self.held_muted = False

    @property
    def muted_s(self) -> float:
        return self.muted * self.frame / self.rate if self.rate else 0.0

    def feed(self, residual, far):
        """The frames this lets go of, as one array."""
        import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

        self.near = np.concatenate([self.near, residual])
        self.far = np.concatenate([self.far, far])
        whole = len(self.near) // self.frame * self.frame
        done = [
            self._decide(self.near[i:i + self.frame], self.far[i:i + self.frame])
            for i in range(0, whole, self.frame)
        ]
        self.near, self.far = self.near[whole:], self.far[whole:]
        return np.concatenate([d for d in done if d is not None] or [self.near[:0]])

    def finish(self):
        """The last frames, the part one past the last whole frame among them."""
        import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

        done = [self._decide(self.near, self.far)] if len(self.near) else []
        done.append(self.held)
        self.held = None
        return np.concatenate([d for d in done if d is not None] or [self.near[:0]])

    def _decide(self, near, far):
        """Mute or keep `near`, and let go of the frame before it."""
        import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

        far_rms = float(np.sqrt(np.mean(far * far))) if len(far) else 0.0
        near_rms = float(np.sqrt(np.mean(near * near))) if len(near) else 0.0
        far_active = far_rms > ACTIVITY_FLOOR
        mute = False
        if (not far_active) or (near_rms >= GATE_RATIO * far_rms):
            # Only speech that clearly dominated them holds the gate open.
            # A borderline keep is residual and must not hang over into ASR.
            if (not far_active) or (near_rms >= GATE_HANGOVER_RATIO * far_rms):
                self.remaining = self.hangover
        elif self.remaining > 0:
            self.remaining -= 1
        else:
            mute = True

        before = self.held
        kept = np.zeros_like(near) if mute else near.copy()
        if mute:
            self.muted += 1
            if before is not None and not self.held_muted:
                # Soften the edges so a gate that chatters does not click.
                at = len(before)
                start = max(0, at - self.fade)
                ramp = np.cos(np.linspace(0.0, np.pi / 2, at - start, endpoint=False)) ** 2
                before[start:at] *= ramp
        elif self.held_muted:
            stop = min(len(kept), self.fade)
            ramp = np.sin(np.linspace(0.0, np.pi / 2, stop, endpoint=False)) ** 2
            kept[:stop] *= ramp
        self.held, self.held_muted = kept, mute
        return before


def gate_far_dominant(residual, far, rate: int):
    """Silence residual that is quiet next to what the speakers are playing.

    After suppression the leftover is still speech-shaped, and ASR will
    transcribe it as you. Energy alone cannot call it speech: residual and a
    quiet near side both sit near the room floor. Concurrent far energy can.
    When they are talking and you are not at least as loud as them, it is
    their bleed; when they are quiet, nothing is gated and a headphones
    meeting comes through untouched.

    A hangover keeps the last syllable of your own speech through a brief dip
    in the ratio, and the mute edges fade so the gate does not click. Length
    is preserved: every offset in the transcript is measured against the mic.
    `far` is the playback aligned to `residual`; a shorter one counts as
    silence past its end, as `align` pads it. Returns ``(gated, muted
    seconds)``.
    """
    import numpy as np  # noqa: PLC0415  # optional extra (clean-echo only)

    gate = _Gate(rate)
    residual = np.asarray(residual, dtype="float32")
    opened = gate.feed(residual, align(far, 0, len(residual)))
    return np.concatenate([opened, gate.finish()]), gate.muted_s


def cancel_file(
    mic_path: Path,
    ref_path: Path,
    out_path: Path | None = None,
    suppress: bool = True,
) -> Cancellation:
    """Clean one recorded microphone track against its own session's playback.

    Writes beside the original rather than over it. A recording is the one thing
    here that cannot be regenerated, and this is a lossy, best-effort filter.
    """
    with _open(mic_path) as mic, _open(ref_path) as ref:
        rate = mic.rate
        if ref.rate != rate:
            msg = "tracks were recorded at different sample rates"
            raise ValueError(msg)
        track = delay_track(mic, ref, rate) or [(0, estimate_delay(mic, ref, rate))]
        measured, gate, chunks = _two_passes(mic, ref, rate, track, suppress)
        lag_s = typical_lag(track, len(mic)) / rate
        seconds = len(mic) / rate if rate else 0.0
        if not Cancellation(lag_s, measured.erle, seconds).worthwhile:
            return Cancellation(lag_s, measured.erle, seconds)
        _write(out_path or clean_path(mic_path), chunks, rate)
    return Cancellation(lag_s, measured.erle, seconds, gate.muted_s if gate else 0.0)
