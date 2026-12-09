"""A track's audio against the clock, in the log (#38)."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from steno import audio


class TestCaptureClock(unittest.TestCase):
    def test_a_minute_that_lost_audio_says_how_much(self):
        now = [0.0]
        clock = audio.CaptureClock("them", clock=lambda: now[0])
        chunk = bytes(audio.CHUNK_BYTES)

        def chunk_at(read: float, handed: float) -> None:
            now[0] = read
            read_at = clock.read(chunk)
            now[0] = handed
            clock.handed(read_at)

        with self.assertLogs("steno.capture", "INFO") as logs:
            for i in range(1, 591):  # 59 s of audio by 59 s
                chunk_at(i / 10, i / 10)
            chunk_at(59.6, 59.85)  # read late, handed on slowly
            chunk_at(60.25, 60.25)  # a minute: the line
        self.assertEqual(logs.output, [
            "INFO:steno.capture:capture them: 59.20 s of audio in 60.25 s, "
            "1.050 s behind; longest gap 0.650 s, longest hand-on 0.250 s",
        ])

    def test_one_clock_counts_a_recording_across_restarts(self):
        async def parec(_source: str) -> asyncio.subprocess.Process:
            return await asyncio.create_subprocess_exec(
                "head", "-c", str(audio.BYTES_PER_SECOND), "/dev/zero",
                stdout=asyncio.subprocess.PIPE)

        clock = audio.CaptureClock("you")
        with (
            tempfile.TemporaryDirectory() as tmp,
            wave.open(str(Path(tmp) / "you.wav"), "wb") as wav,
            mock.patch.object(audio, "spawn_parec", parec),
            self.assertLogs("steno.capture", "INFO") as logs,
        ):
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(audio.SAMPLE_RATE)
            asyncio.run(audio.record_only("mic", wav, clock))
            asyncio.run(audio.record_only("mic", wav, clock))
        self.assertEqual(len(logs.output), 2)
        self.assertIn("capture you (its parec ended): 1.00 s of audio", logs.output[0])
        self.assertIn("capture you (its parec ended): 2.00 s of audio", logs.output[1])


if __name__ == "__main__":
    unittest.main()
