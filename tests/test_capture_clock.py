"""A capture's audio against the clock, in the log (#38)."""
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
        waits = [0.0] * 595  # 59.5 s of audio over a minute
        waits[7] = 0.25
        with self.assertLogs("steno.capture", "INFO") as logs:
            for i, waited in enumerate(waits):
                now[0] = (i + 1) * 60 / len(waits)
                clock.received(chunk, waited)
        self.assertEqual(logs.output, [
            "INFO:steno.capture:capture them: 59.50 s of audio in 60.00 s, "
            "0.500 s behind; longest hand-on 0.250 s",
        ])

    def test_a_recording_logs_its_end(self):
        async def parec(_source: str) -> asyncio.subprocess.Process:
            return await asyncio.create_subprocess_exec(
                "head", "-c", str(audio.BYTES_PER_SECOND), "/dev/zero",
                stdout=asyncio.subprocess.PIPE)

        with (
            tempfile.TemporaryDirectory() as tmp,
            wave.open(str(Path(tmp) / "you.wav"), "wb") as wav,
            mock.patch.object(audio, "spawn_parec", parec),
            self.assertLogs("steno.capture", "INFO") as logs,
        ):
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(audio.SAMPLE_RATE)
            asyncio.run(audio.record_only("mic", wav))
        self.assertEqual(len(logs.output), 1)
        self.assertIn("capture you ended: 1.00 s of audio", logs.output[0])


if __name__ == "__main__":
    unittest.main()
