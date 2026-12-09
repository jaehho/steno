"""Pulseaudio/pipewire-pulse capture helpers."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import wave
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger("steno.capture")

SAMPLE_RATE = 16000
CHUNK_BYTES = 3200  # 100ms @ 16kHz s16le mono
BYTES_PER_SECOND = SAMPLE_RATE * 2
# A track's audio against the clock, logged once a minute while it records
# and when a parec ends. One clock spans the whole recording, across the
# parec processes that restart it, so audio lost while a capture restarts
# or connects shows as "behind" (#38: a far track lost about 0.6 s in a
# call's first minutes, and it is read by the loop that also sends to
# Deepgram). The longest gap between two reads and the longest time to hand
# a chunk on say whether we were late to read it. "Behind" also grows with
# the sound card's clock against ours, by tens of parts per million; the
# two tracks side by side tell that from loss.
CAPTURE_LOG_EVERY_S = 60.0

# Tags our own capture streams so meeting detection never sees itself.
CLIENT_NAME = "steno"


async def spawn_parec(source: str) -> asyncio.subprocess.Process:
    """parec on `source`, emitting raw s16le mono PCM on stdout."""
    return await asyncio.create_subprocess_exec(
        "parec",
        f"--device={source}",
        f"--client-name={CLIENT_NAME}",
        "--format=s16le",
        f"--rate={SAMPLE_RATE}",
        "--channels=1",
        "--raw",
        "--latency-msec=20",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )


async def stop_parec(proc: asyncio.subprocess.Process) -> None:
    """Stop a capture. Safe when it has already died (a sink that went away).

    A ProcessLookupError here replaced the CancelledError that was ending the
    task, and the retry loop around it then started a new capture after the
    meeting was over.
    """
    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), timeout=2)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()


class CaptureClock:
    """One track's audio counted against the clock, for the log."""

    def __init__(self, track: str,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.track = track
        self.clock = clock
        self.started = self.logged = self.last_read = clock()
        self.bytes = 0
        self.longest_gap = 0.0
        self.longest_hand_on = 0.0

    def read(self, chunk: bytes) -> float:
        """Count `chunk`, just read. Returns when, for `handed`."""
        now = self.clock()
        self.bytes += len(chunk)
        self.longest_gap = max(self.longest_gap, now - self.last_read)
        self.last_read = now
        return now

    def handed(self, read_at: float) -> None:
        """The chunk read at `read_at` is written or sent."""
        now = self.clock()
        self.longest_hand_on = max(self.longest_hand_on, now - read_at)
        if now - self.logged >= CAPTURE_LOG_EVERY_S:
            self.report()

    def report(self, *, ended: bool = False) -> None:
        now = self.clock()
        elapsed = now - self.started
        audio = self.bytes / BYTES_PER_SECOND
        log.info(
            "capture %s%s: %.2f s of audio in %.2f s, %.3f s behind; "
            "longest gap %.3f s, longest hand-on %.3f s",
            self.track, " (its parec ended)" if ended else "", audio, elapsed,
            elapsed - audio, self.longest_gap, self.longest_hand_on,
        )
        self.logged = now
        self.longest_gap = self.longest_hand_on = 0.0


async def record_only(source: str, wav: wave.Wave_write,
                      clock: CaptureClock | None = None) -> None:
    """Capture `source` straight to `wav` with no transcription, counted
    on `clock` (the recording's, across restarts)."""
    clock = clock or CaptureClock("you")
    proc = await spawn_parec(source)
    try:
        assert proc.stdout is not None
        while True:
            chunk = await proc.stdout.read(CHUNK_BYTES)
            if not chunk:
                return
            read_at = clock.read(chunk)
            wav.writeframes(chunk)
            clock.handed(read_at)
    finally:
        clock.report(ended=True)
        await stop_parec(proc)


async def _pactl(*args: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        "pactl", *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    out, _ = await proc.communicate()
    return out.decode().strip()


async def default_mic() -> str:
    return await _pactl("get-default-source")


async def capture_mic() -> str:
    """The source the near side is recorded from: the default microphone.

    Nothing filters it on the way in. On speakers the far side bleeds into this
    track too; `steno clean-echo` takes it back out afterwards.
    """
    return await default_mic()


async def default_sink_monitor() -> str:
    sink = await _pactl("get-default-sink")
    return f"{sink}.monitor"


def open_wav(path: Path) -> wave.Wave_write:
    w = wave.open(str(path), "wb")  # noqa: SIM115 — caller owns the handle
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(SAMPLE_RATE)
    return w
