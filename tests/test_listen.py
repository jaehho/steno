"""`steno listen`: the listener with no window, and its shadow mode.

No audio, network or bus. The shadow engine opens nothing by design,
the real engine's capture is faked as in test_consent, and the one
run of the command puts a fake `pactl` on PATH.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from steno import listener, session
from steno.cli import main
from steno.detect import MeetingEvent, RecordingStream
from steno.events import (
    EngineError,
    MeetingDiscarded,
    MeetingEnded,
    MeetingKept,
    MeetingStarted,
    NotesStatus,
    StatusChanged,
    SummaryReady,
)
from steno.notesjob import NotesPhase, NotesState

APP = "ZOOM VoiceEngine"
ROOT = Path(__file__).resolve().parent.parent


def feed(engine: session.Engine, steps: tuple[str, ...]) -> None:
    """Detector events ("start"/"end") and commands, in order."""

    async def scenario():
        for step in steps:
            if step in {"start", "end"}:
                await engine._on_detect(MeetingEvent(step, APP))
            elif step == "toggle":
                await engine._on_command("start")
            else:
                await engine._on_command(step)
        await asyncio.gather(*engine._finishers)

    asyncio.run(scenario())


def feed_real(engine: session.Engine, steps: tuple[str, ...]) -> None:
    """The same, with the real engine's capture and notes job faked."""

    async def opened():
        return "fake-device"

    async def idle(*_a, **_kw):
        return None

    with mock.patch.object(session, "capture_mic", opened), \
         mock.patch.object(session, "default_sink_monitor", opened), \
         mock.patch.object(engine, "_record_mic", idle), \
         mock.patch.object(engine, "_stream_them", idle), \
         mock.patch.object(engine, "_pump", idle), \
         mock.patch.object(engine, "_run_notes_job", idle):
        feed(engine, steps)


def meeting_events(events: list) -> list[tuple]:
    """What each meeting did: started (and whether kept), kept, ended,
    deleted."""
    said = []
    for e in events:
        if isinstance(e, MeetingStarted):
            said.append(("started", e.app, e.manual, e.keep_at_end))
        elif isinstance(e, MeetingKept):
            said.append(("kept", e.app))
        elif isinstance(e, MeetingEnded):
            said.append(("ended",))
        elif isinstance(e, MeetingDiscarded):
            said.append(("deleted", e.app))
    return said


class TestShadowEngine(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.mode = "auto"
        # Both engines read the pause file from the config folder, and
        # remove one that has run out: never the person's own.
        env = mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.tmp / "config"),
            "XDG_RUNTIME_DIR": str(self.tmp / "run"),
        })
        env.start()
        self.addCleanup(env.stop)

    def engine(
        self,
        kind: type[session.Engine] = listener.ShadowEngine,
        root: Path | None = None,
    ):
        events: list = []
        made = kind(
            emit=events.append, root=root or self.tmp / "sessions",
            brief_path=self.tmp / "brief.md", model="m",
            consent=lambda: self.mode,
        )
        return made, events

    def test_decides_as_the_engine_does(self):
        """Every path through consent, keep, Don't record and a start by
        hand ends the same way in the shadow as in the real engine."""
        paths = [
            ("start", "end"),
            ("start", "discard", "end"),
            ("toggle", "end", "stop"),
            ("start", "keep", "end"),
        ]
        for mode in ("auto", "ask"):
            for steps in paths:
                with self.subTest(mode=mode, steps=steps):
                    self.mode = mode
                    real, real_events = self.engine(
                        session.Engine, self.tmp / f"real-{mode}-{len(steps)}"
                    )
                    shadow, shadow_events = self.engine()
                    feed_real(real, steps)
                    feed(shadow, steps)
                    self.assertEqual(
                        meeting_events(shadow_events),
                        meeting_events(real_events),
                    )

    def test_records_and_writes_nothing(self):
        shadow, events = self.engine()
        with self.assertLogs("steno.listen") as said:
            feed(shadow, ("start", "end"))
        self.assertFalse((self.tmp / "sessions").exists())
        [started] = [e for e in events if isinstance(e, MeetingStarted)]
        self.assertEqual(started.session_dir.parent, self.tmp / "sessions")
        self.assertIn("would start recording ZOOM VoiceEngine", said.output[0])
        self.assertIn("would stop recording", said.output[1])
        statuses = [e.status for e in events if isinstance(e, StatusChanged)]
        self.assertEqual(statuses, ["recording", "finalizing", "idle"])
        self.assertFalse(shadow.busy)

    def test_ask_says_it_would_delete_a_call_nobody_kept(self):
        self.mode = "ask"
        self.tmp.joinpath("sessions").mkdir()
        shadow, _events = self.engine()
        with self.assertLogs("steno.listen") as said:
            feed(shadow, ("start", "end"))
        self.assertIn("deleted when the call ends unless Keep", said.output[0])
        self.assertIn("would delete", said.output[1])
        self.assertEqual(list(self.tmp.joinpath("sessions").iterdir()), [])


class RecordingSinks:
    def __init__(self):
        self.said: list[tuple] = []
        self.sinks = listener.Sinks(
            publish=lambda *a: self.said.append(("publish", *a)),
            notify=lambda n: self.said.append(("notify", n)),
            withdraw=lambda i: self.said.append(("withdraw", i)),
        )


class TestListener(unittest.TestCase):
    def setUp(self):
        self.out = RecordingSinks()
        self.recording = False
        self.now = 1000.0
        self.finished: list = []
        self.listener = listener.Listener(
            self.out.sinks,
            is_recording=lambda: self.recording,
            finish=self.finish,
            clock=lambda: self.now,
        )

    def finish(self, event):
        self.finished.append(event.session_dir)
        return ""

    def test_a_call_kept_only_if_you_say_so_offers_keep(self):
        self.listener.on_event(
            MeetingStarted(Path("/s/1"), APP, 0.0, False, False)
        )
        [(_, notice)] = self.out.said
        self.assertEqual(notice.title, "Recording: keep it?")
        self.assertEqual(notice.buttons, (
            ("Keep", "keep-record"), ("Don't record", "discard-record"),
        ))

    def test_the_end_withdraws_the_recording_notice(self):
        self.listener.on_event(MeetingEnded(Path("/s/1"), 60.0))
        self.listener.on_event(MeetingDiscarded(Path("/s/1"), APP))
        self.assertEqual(
            self.out.said, [("withdraw", "recording")] * 2
        )

    def test_status_reaches_the_bar(self):
        self.listener.on_event(StatusChanged("recording", APP))
        self.assertEqual(self.out.said, [("publish", "recording", APP, None)])

    def test_notes_say_nothing_over_a_new_recording(self):
        running = NotesStatus(
            session_dir=Path("/s/1"), state=NotesState.RUNNING,
            phase=NotesPhase.TRANSCRIBING,
        )
        self.recording = True
        self.listener.on_event(running)
        self.assertEqual(self.out.said, [])
        self.recording = False
        self.listener.on_event(running)
        self.assertEqual(self.out.said, [
            ("publish", "finalizing", "Transcribing your side…", None)
        ])

    def test_a_room_kept_back_is_announced(self):
        self.listener.on_event(NotesStatus(
            session_dir=Path("/s/1"), state=NotesState.HELD,
        ))
        [(_, notice)] = self.out.said
        self.assertEqual(
            (notice.action, notice.target), ("open-session", "/s/1")
        )

    def test_errors_are_said_once_a_minute_and_retries_not_at_all(self):
        self.listener.on_event(EngineError("deepgram", "stream error"))
        self.listener.on_event(EngineError("summary", "no key"))
        self.now += 30
        self.listener.on_event(EngineError("summary", "no key"))
        self.now += 31
        self.listener.on_event(EngineError("summary", "no key"))
        self.assertEqual(
            [n.id for _, n in self.out.said], ["error-summary"] * 2
        )

    def test_a_summary_is_finished_then_announced(self):
        with tempfile.TemporaryDirectory() as tmp:
            meeting = Path(tmp)

            async def scenario(requested):
                self.listener.on_event(
                    SummaryReady(meeting, "Standup", "body", requested=requested)
                )
                await self.listener.drain()

            asyncio.run(scenario(False))
            asyncio.run(scenario(True))
        self.assertEqual(self.finished, [meeting, meeting])
        [(_, notice)] = self.out.said
        self.assertEqual(notice.title, "Standup")


class TestBesideAnotherListener(unittest.TestCase):
    def test_recording_refuses_to_start_beside_a_live_listener(self):
        """Two recording listeners would record every call twice."""
        with tempfile.TemporaryDirectory() as runtime, \
             mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime}), \
             mock.patch.object(listener, "prepare_sessions") as prepared:
            Path(runtime, "steno").mkdir()
            Path(runtime, "steno", "state.json").write_text(json.dumps({
                "status": "idle", "detail": "", "since": 0.0,
                "pid": os.getpid(),
            }))
            with self.assertLogs("steno.listen", "ERROR") as said:
                self.assertEqual(listener.run(shadow=False), 1)
        self.assertIn("already listening (idle)", said.output[0])
        prepared.assert_not_called()


class TestPlainListen(unittest.TestCase):
    def test_it_does_not_record_before_step_two(self):
        """Recording with no notification and no Stop waits for #46
        step 2; until then only --shadow and --compare run."""
        err = io.StringIO()
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        # `main` looks for pre-steno folders before it runs a command.
        dirs = {"XDG_CONFIG_HOME": scratch.name, "XDG_DATA_HOME": scratch.name}
        with mock.patch.dict(os.environ, dirs), \
             mock.patch.object(sys, "argv", ["steno", "listen"]), \
             mock.patch.object(listener, "run") as ran, \
             redirect_stderr(err), \
             self.assertRaises(SystemExit) as stopped:
            main()
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("#46 step 2", err.getvalue())
        self.assertIn("steno listen --shadow", err.getvalue())
        ran.assert_not_called()


class TestWindowSession(unittest.TestCase):
    """Whether the window's listener kept the meeting it just ended."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.since = 1_800_000_000.4

    def test_the_folder_named_for_just_before_it_said_so(self):
        name = session.session_name(self.since - 1)
        (self.root / name).mkdir()
        self.assertEqual(listener.window_session(self.root, self.since), name)

    def test_none_after_a_deletion(self):
        (self.root / session.session_name(self.since - 60)).mkdir()
        self.assertEqual(listener.window_session(self.root, self.since), "")

    def test_no_sessions_folder_yet(self):
        missing = self.root / "sessions"
        self.assertEqual(listener.window_session(missing, self.since), "")


class TestTraces(unittest.TestCase):
    def test_stream_changes(self):
        before = {1: "zoom: counts", 2: "firefox: ignored"}
        after = {2: "firefox: counts", 3: "steno: ignored"}
        self.assertEqual(listener.stream_changes(before, after), [
            "opened #3 steno: ignored",
            "now #2 firefox: counts",
            "closed #1 zoom: counts",
        ])

    def test_a_stream_that_counts_while_paused_says_so(self):
        stream = RecordingStream(7, APP, "zoom", 42, corked=False)
        self.assertEqual(
            listener.describe_stream(stream, counts=True, paused=True),
            "ZOOM VoiceEngine (binary=zoom, pid=42): counts as a meeting, "
            "but detection is paused",
        )

    def test_minutes_since(self):
        self.assertEqual(listener.minutes_since(100.0, 825.4), "12m 05s")


FAKE_PACTL = """#!/bin/sh
case "$1" in
  subscribe)
    while :; do echo "Event 'change' on source-output #7"; sleep 0.3; done ;;
  list)
    cat "$FAKE_PACTL_STREAMS" 2>/dev/null ;;
esac
"""

ZOOM_STREAM = """Source Output #7
\tCorked: no
\tProperties:
\t\tapplication.name = "ZOOM VoiceEngine"
\t\tapplication.process.binary = "zoom"
\t\tapplication.process.id = "4242"
"""


class TestShadowCommand(unittest.TestCase):
    """`steno listen --shadow` through one call, with a fake `pactl`."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        pactl = bin_dir / "pactl"
        pactl.write_text(FAKE_PACTL)
        pactl.chmod(0o755)
        self.streams = self.tmp / "streams"
        runtime = self.tmp / "run"
        (runtime / "steno").mkdir(parents=True)
        # The window's listener, as the bar reads it: this test's pid is
        # alive, so the state counts.
        self.state = runtime / "steno" / "state.json"
        self.state.write_text(json.dumps({
            "status": "recording", "detail": APP, "since": time.time(),
            "pid": os.getpid(),
        }))
        self.env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_PACTL_STREAMS": str(self.streams),
            "HOME": str(self.tmp),
            "XDG_CONFIG_HOME": str(self.tmp / "config"),
            "XDG_DATA_HOME": str(self.tmp / "data"),
            "XDG_STATE_HOME": str(self.tmp / "state"),
            "XDG_RUNTIME_DIR": str(runtime),
            "STENO_CONSENT": "ask",
            "STENO_NO_ASST": "1",
        }
        self.log = self.tmp / "listen.log"

    def wait_for(
        self, text: str, timeout: float = 20.0, after: str = ""
    ) -> str:
        """The log once `text` is in it (after the first `after`)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            said = self.log.read_text()
            start = said.find(after) if after else 0
            if start >= 0 and text in said[start:]:
                return said
            time.sleep(0.1)
        msg = f"never logged {text!r}:\n{self.log.read_text()}"
        raise AssertionError(msg)

    def steno(self, *args: str) -> list[str]:
        return [sys.executable, "-c", "from steno.cli import main; main()",
                *args]

    def start_shadow(self) -> subprocess.Popen:
        with self.log.open("w") as out:
            proc = subprocess.Popen(
                self.steno("listen", "--shadow", "--start-hold", "0",
                           "--end-grace", "0"),
                cwd=ROOT, env=self.env, stdout=out, stderr=out,
            )
        self.addCleanup(self.stop, proc)
        return proc

    def stop(self, proc: subprocess.Popen) -> None:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=10)

    def publish_window(self, status: str, detail: str = "") -> None:
        """What the window's listener would write, as this live pid."""
        self.state.write_text(json.dumps({
            "status": status, "detail": detail, "since": time.time(),
            "pid": os.getpid(),
        }))

    def test_one_call_in_ask_mode(self):
        proc = self.start_shadow()
        try:
            self.wait_for("would publish idle")
            self.wait_for("window: recording ZOOM VoiceEngine")
            self.streams.write_text(ZOOM_STREAM)
            self.wait_for(
                "mic: opened #7 ZOOM VoiceEngine (binary=zoom, pid=4242): "
                "counts as a meeting"
            )
            self.wait_for("would start recording ZOOM VoiceEngine")
            said = self.wait_for('would notify recording: "Recording: keep it?"')
            self.assertIn("[Keep -> keep-record]", said)
            self.assertIn("[Don't record -> discard-record]", said)
            self.streams.write_text("")
            self.wait_for("would delete")
            self.wait_for("would withdraw the recording notice")
        finally:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=10)
        self.assertEqual(proc.returncode, 0, self.log.read_text())
        self.assertFalse((self.tmp / "data").exists())
        self.assertEqual(
            json.loads(self.state.read_text())["pid"], os.getpid()
        )
        # Its own log, read after a login with no terminal; never the
        # window's listener's, which two processes would rotate apart.
        logs = self.tmp / "state" / "steno"
        self.assertIn("would delete", (logs / "shadow.log").read_text())
        self.assertFalse((logs / "steno.log").exists())

    def test_a_call_both_record_agrees_in_the_comparison(self):
        """The owner's check after a real meeting, end to end: the
        shadow traces the window's state beside its own decisions, and
        `--compare` finds they agree."""
        self.env["STENO_CONSENT"] = "auto"
        self.publish_window("idle")
        proc = self.start_shadow()
        self.wait_for("window: idle")
        self.streams.write_text(ZOOM_STREAM)
        self.wait_for("would start recording ZOOM VoiceEngine")
        self.publish_window("recording", APP)
        self.wait_for("window: recording ZOOM VoiceEngine")
        self.streams.write_text("")
        self.wait_for("would stop recording")
        self.publish_window("finalizing", "20270115-080000")
        self.wait_for("window: finalizing")
        self.publish_window("idle")
        said = self.wait_for("window: idle", after="window: finalizing")
        self.stop(proc)
        self.assertEqual(proc.returncode, 0, said)

        compared = subprocess.run(
            self.steno("listen", "--compare"), cwd=ROOT, env=self.env,
            capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(compared.returncode, 0, compared.stdout)
        self.assertIn(f"  {APP}  agree\n", compared.stdout)
        self.assertIn("1 meeting: 1 agree, 0 partial, 0 differ",
                      compared.stdout)
        self.assertIn("shadow listener: not running", compared.stdout)
        self.assertFalse((self.tmp / "data").exists())

    def test_stopped_during_a_call_it_ends_nothing(self):
        """A SIGTERM mid-call (a logout, a `kill`) is the shadow
        stopping, not the meeting ending: no "would keep" for it."""
        self.env["STENO_CONSENT"] = "auto"
        self.publish_window("idle")
        proc = self.start_shadow()
        self.wait_for("window: idle")
        self.streams.write_text(ZOOM_STREAM)
        self.wait_for("would start recording ZOOM VoiceEngine")
        self.publish_window("recording", APP)
        self.wait_for("window: recording ZOOM VoiceEngine")
        self.stop(proc)
        self.assertEqual(proc.returncode, 0, self.log.read_text())

        logs = self.tmp / "state" / "steno"
        said = (logs / "shadow.log").read_text()
        self.assertIn("stopped while it would be recording", said)
        self.assertNotIn("would stop recording", said)
        traced = [
            r["status"] for r in map(json.loads, (
                logs / "shadow.jsonl"
            ).read_text().splitlines())
            if r["side"] == "shadow" and "status" in r
        ]
        self.assertEqual(traced, ["idle", "recording", "off"])
        compared = subprocess.run(
            self.steno("listen", "--compare"), cwd=ROOT, env=self.env,
            capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertIn("the shadow stopped\n", compared.stdout)
        self.assertNotIn("would keep", compared.stdout)
        self.assertIn("1 meeting: 0 agree, 1 partial, 0 differ",
                      compared.stdout)

    def test_a_second_shadow_refuses_to_start(self):
        """Two would write every record twice into one trace."""
        proc = self.start_shadow()
        self.wait_for("shadow: listening")
        second = subprocess.run(
            self.steno("listen", "--shadow"), cwd=ROOT, env=self.env,
            capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(second.returncode, 1, second.stderr)
        self.assertIn(
            f"a shadow listener is already running (pid {proc.pid})",
            second.stderr,
        )
        compared = subprocess.run(
            self.steno("listen", "--compare"), cwd=ROOT, env=self.env,
            capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertIn(f"shadow listener: running (pid {proc.pid})",
                      compared.stdout)


if __name__ == "__main__":
    unittest.main()
