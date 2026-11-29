"""The shadow listener's trace, its one-at-a-time lock, and the
comparison with the window's listener (#46, step 1).

Files only: no audio, bus or engine. Traces are written by hand in the
shape the shadow writes them.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from steno import shadow
from steno.notices import error_notice, recording_notice
from steno.state import MANUAL

APP = "ZOOM VoiceEngine"
T0 = 1_800_000_000.0


class Trail:
    """A trace written the way one shadow writes it: its own statuses
    as it says them, the window's as it reads them a moment later."""

    def __init__(self, pid: int = 7, at: float = 0.0):
        self.records: list[dict] = []
        self.pid = pid
        self.shadow("idle", at=at)
        self.window("idle", at=at + 0.5)

    def shadow(self, status: str, detail: str = "", *, at: float):
        self.records.append({
            "t": T0 + at, "pid": self.pid, "side": "shadow",
            "status": status, "detail": detail,
        })
        return self

    def window(  # noqa: PLR0913 - each field a window record can have
        self, status: str, detail: str = "", *, at: float,
        read_after: float = 0.7, since: float | None = None,
        session: str | None = None,
    ):
        """`since` defaults to `at`: when the window wrote it."""
        record = {
            "t": T0 + at + read_after, "pid": self.pid, "side": "window",
            "status": status, "detail": detail,
            "since": T0 + (at if since is None else since),
        }
        if session is not None:
            record["session"] = session
        self.records.append(record)
        return self

    def notice(self, notice, *, at: float):
        self.records.append({
            "t": T0 + at, "pid": self.pid, "side": "shadow",
            "notice": shadow.notice_record(notice),
        })
        return self

    def shadow_meeting(
        self, start: float, end: float, *, kept: bool = True,
        app: str = APP, asked: bool = False,
    ):
        self.notice(recording_notice(app, keep_at_end=not asked), at=start)
        self.shadow("recording", app, at=start)
        if kept:
            self.shadow("finalizing", "20270115-080000", at=end)
        self.shadow("idle", at=end)
        return self

    def window_meeting(
        self, start: float, end: float, *, kept: bool = True,
        app: str = APP,
    ):
        self.window("recording", app, at=start)
        if kept:
            self.window("finalizing", "20270115-080000", at=end)
            self.window("finalizing", "Writing the summary…", at=end + 5)
            end += 60
        self.window("idle", at=end)
        return self

    def compare(self) -> list[shadow.Meeting]:
        return shadow.compare(self.records)


def sides(meeting: shadow.Meeting) -> tuple[shadow.Span, shadow.Span]:
    """The window's and the shadow's recording of a meeting both made."""
    assert meeting.window is not None
    assert meeting.shadow is not None
    return meeting.window, meeting.shadow


class TestCompare(unittest.TestCase):
    def only(self, trail: Trail) -> shadow.Meeting:
        [meeting] = trail.compare()
        return meeting

    def test_the_same_meeting_agrees(self):
        meeting = self.only(
            Trail().shadow_meeting(100, 2900).window_meeting(100.8, 2900.4)
        )
        self.assertEqual((meeting.verdict, meeting.reasons), ("agree", ()))
        window, shade = sides(meeting)
        self.assertEqual(window.outcome, shadow.KEPT)
        self.assertEqual(shade.outcome, shadow.KEPT)

    def test_the_window_is_timed_by_when_it_wrote_its_state(self):
        """The shadow reads the window's state up to a second late; a
        poll that came 8 s late still times the window by `since`."""
        trail = Trail().shadow_meeting(100, 2900)
        trail.window("recording", APP, at=100.5, read_after=8)
        trail.window("finalizing", "x", at=2900.5, read_after=8)
        meeting = self.only(trail)
        window, _ = sides(meeting)
        self.assertEqual(window.start, T0 + 100.5)
        self.assertEqual(window.end, T0 + 2900.5)
        self.assertEqual(meeting.verdict, "agree")

    def test_a_pause_does_not_take_its_end_for_a_time(self):
        """While paused, `since` is when the pause ends."""
        trail = Trail().window("recording", APP, at=100)
        trail.window("paused", at=200, since=200 + 3600)
        [span] = shadow.meeting_spans(trail.records)
        self.assertEqual(span.end, T0 + 200 + 0.7)
        self.assertEqual(span.outcome, shadow.DELETED)

    def test_a_kept_meeting_whose_finishing_went_unseen_agrees(self):
        """Notes that fail at once leave "finalizing" up for a tenth of
        a second (seen on Broadway, 2026-11-28: 113 ms), between two
        looks; the folder still there says it was kept."""
        trail = Trail().shadow_meeting(100, 900)
        trail.window("recording", APP, at=100)
        trail.window("idle", at=900, session="20270115-080000")
        meeting = self.only(trail)
        self.assertEqual(meeting.verdict, "agree")
        window, _ = sides(meeting)
        self.assertEqual(window.outcome, shadow.KEPT)

    def test_a_meeting_whose_folder_is_gone_was_deleted(self):
        trail = Trail().shadow_meeting(100, 900)
        trail.window("recording", APP, at=100)
        trail.window("idle", at=300, session="")
        window, _ = sides(self.only(trail))
        self.assertEqual(window.outcome, shadow.DELETED)

    def test_ask_and_nobody_kept_it_agrees(self):
        meeting = self.only(
            Trail()
            .shadow_meeting(100, 900, kept=False, asked=True)
            .window_meeting(100, 900, kept=False)
        )
        self.assertEqual(meeting.verdict, "agree")

    def test_a_deletion_in_the_window_first_is_partial(self):
        """Don't record, which the shadow cannot hear, or a window that
        ended the call by itself: the trace cannot tell them apart, so
        the reason says which it is in either case."""
        meeting = self.only(
            Trail()
            .shadow_meeting(100, 900)
            .window_meeting(100, 300, kept=False)
        )
        self.assertEqual(meeting.verdict, "partial")
        self.assertEqual(meeting.reasons, (
            f"the window ended it at {shadow.clock_text(T0 + 300)}, "
            "10m 00s before the shadow: Don't record, if you pressed it "
            "then (the shadow hears no buttons); if you pressed nothing, "
            "the two disagree",
        ))

    def test_a_window_that_ends_and_keeps_first_is_partial(self):
        meeting = self.only(
            Trail().shadow_meeting(100, 900).window_meeting(100, 300)
        )
        self.assertEqual(meeting.verdict, "partial")
        [reason] = meeting.reasons
        self.assertIn("before the shadow: Stop, if you pressed it", reason)
        self.assertIn("if you pressed nothing, the two disagree", reason)

    def test_keep_under_ask_is_partial(self):
        meeting = self.only(
            Trail()
            .shadow_meeting(100, 900, kept=False, asked=True)
            .window_meeting(100, 900)
        )
        self.assertEqual(meeting.verdict, "partial")
        [reason] = meeting.reasons
        self.assertIn("would have deleted it: Keep, if you pressed", reason)
        self.assertIn("if you pressed nothing, the two disagree", reason)

    def test_kept_against_deleted_without_ask_differs(self):
        meeting = self.only(
            Trail()
            .shadow_meeting(100, 900, kept=False)
            .window_meeting(100, 900)
        )
        self.assertEqual(meeting.verdict, "differ")
        self.assertEqual(meeting.reasons, (
            "the window kept it and the shadow would have deleted it",
        ))

    def test_another_app_differs(self):
        meeting = self.only(
            Trail()
            .shadow_meeting(100, 900, app="firefox")
            .window_meeting(100, 900)
        )
        self.assertEqual(meeting.verdict, "differ")
        self.assertIn("recorded ZOOM VoiceEngine and the shadow firefox",
                      meeting.reasons[0])

    def test_a_late_start_differs(self):
        meeting = self.only(
            Trail().shadow_meeting(125, 900).window_meeting(100, 900)
        )
        self.assertEqual(meeting.verdict, "differ")
        self.assertEqual(meeting.reasons, ("the shadow started 25s later",))

    def test_starts_within_the_margin_agree(self):
        meeting = self.only(
            Trail().shadow_meeting(109, 900).window_meeting(100, 900)
        )
        self.assertEqual(meeting.verdict, "agree")

    def test_a_shadow_that_ends_first_differs(self):
        meeting = self.only(
            Trail().shadow_meeting(100, 600).window_meeting(100, 900)
        )
        self.assertEqual(meeting.verdict, "differ")
        self.assertEqual(meeting.reasons, ("the shadow ended 5m 00s earlier",))

    def test_a_meeting_the_shadow_missed_differs(self):
        meeting = self.only(Trail().window_meeting(100, 900))
        self.assertEqual(meeting.verdict, "differ")
        self.assertIsNone(meeting.shadow)
        self.assertEqual(meeting.reasons, ("the shadow did not detect it",))

    def test_a_recording_started_by_hand_is_partial(self):
        meeting = self.only(Trail().window_meeting(100, 900, app=MANUAL))
        self.assertEqual(meeting.verdict, "partial")
        self.assertIn("started by hand", meeting.reasons[0])

    def test_a_meeting_begun_before_the_shadow_is_partial(self):
        """A shadow started mid-meeting reads "recording" whose `since`
        is before its own first record."""
        trail = Trail(at=1000)
        trail.records[1:] = []
        trail.window("recording", APP, at=400, read_after=600.5)
        trail.window("finalizing", "x", at=1500)
        meeting = self.only(trail)
        self.assertEqual(meeting.verdict, "partial")
        self.assertEqual(
            meeting.reasons, ("it began before the shadow started",)
        )

    def test_a_meeting_only_the_shadow_saw(self):
        meeting = self.only(Trail().shadow_meeting(100, 900))
        self.assertEqual(meeting.verdict, "differ")
        self.assertEqual(meeting.reasons, ("the window did not record it",))

    def test_with_the_window_not_running_it_is_partial(self):
        trail = Trail().window("off", at=50).shadow_meeting(100, 900)
        meeting = self.only(trail)
        self.assertEqual(meeting.verdict, "partial")
        self.assertEqual(
            meeting.reasons, ("the window's listener was not running",)
        )

    def test_a_shadow_stopped_mid_meeting_leaves_no_end(self):
        """"recording", then "off": what a shadow stopped mid-call
        writes (test_listen, TestShadowCommand)."""
        trail = Trail()
        trail.shadow("recording", APP, at=100)
        trail.window("recording", APP, at=100)
        trail.shadow("off", at=300)
        meeting = self.only(trail)
        self.assertEqual(meeting.verdict, "partial")
        window, shade = sides(meeting)
        self.assertIsNone(window.end)
        self.assertEqual(shade.outcome, shadow.UNKNOWN)

    def test_shadows_are_not_paired_across_a_restart(self):
        """A shadow that died mid-meeting wrote no "off"; the next one's
        records are its own."""
        first = Trail(pid=7)
        first.shadow("recording", APP, at=100)
        first.window("recording", APP, at=100)
        second = Trail(pid=8, at=200)
        meetings = shadow.compare(first.records + second.records)
        self.assertEqual([m.verdict for m in meetings], ["partial"])
        window, _ = sides(meetings[0])
        self.assertIsNone(window.end)

    def test_two_meetings_pair_by_nearest_start(self):
        meetings = (
            Trail()
            .shadow_meeting(100, 900).window_meeting(101, 900)
            .shadow_meeting(1000, 1900).window_meeting(1002, 1900)
            .compare()
        )
        self.assertEqual([m.verdict for m in meetings], ["agree", "agree"])
        self.assertEqual(
            [w.start - s.start for w, s in map(sides, meetings)], [1, 2]
        )

    def test_an_error_between_meetings_goes_with_neither(self):
        trail = Trail().notice(
            error_notice("engine", "detection failed: retrying"), at=50
        )
        trail.shadow_meeting(100, 900).window_meeting(100, 900)
        _, shade = sides(self.only(trail))
        self.assertEqual([n.id for n in shade.notices], ["recording"])

    def test_the_recording_notice_goes_with_its_meeting(self):
        meeting = self.only(
            Trail()
            .shadow_meeting(100, 900, asked=True, kept=False)
            .window_meeting(100, 900, kept=False)
        )
        window, shade = sides(meeting)
        [notice] = shade.notices
        self.assertEqual(notice.title, "Recording: keep it?")
        self.assertFalse(window.notices)


class TestReport(unittest.TestCase):
    def lines(self, meetings, holder=None):
        return shadow.report_lines(
            meetings, trace=Path("/s/shadow.jsonl"),
            log=Path("/s/shadow.log"), holder=holder,
        )

    def test_no_meetings_yet(self):
        said = self.lines([], holder=4242)
        self.assertEqual(said[0], "shadow listener: running (pid 4242)")
        self.assertIn("no meetings in the trace yet", said[3])
        self.assertEqual(
            said[-1], "each mic stream and decision of the shadow: "
            "/s/shadow.log",
        )

    def test_a_meeting_and_the_tally(self):
        meetings = (
            Trail()
            .shadow_meeting(100, 900).window_meeting(100, 900)
            .window_meeting(1000, 1900, app=MANUAL)
            .compare()
        )
        said = self.lines(meetings)
        self.assertEqual(said[0], "shadow listener: not running")
        text = "\n".join(said)
        start = shadow.clock_text(T0 + 100)
        end = shadow.clock_text(T0 + 900)
        self.assertIn(f"  window  {start} to {end} (13m 20s), kept", text)
        self.assertIn(
            f"  shadow  {start} to {end} (13m 20s), would keep", text
        )
        self.assertIn(
            'shadow would notify recording: "Recording" - ZOOM '
            "VoiceEngine opened the microphone.", text,
        )
        self.assertIn("2 meetings: 1 agree, 1 partial, 0 differ", text)


class TestTrace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state" / "shadow.jsonl"
        self.now = T0
        self.trace = shadow.Trace(
            self.path, pid=7, clock=lambda: self.now, max_bytes=400,
        )

    def test_records_read_back(self):
        self.trace.status("shadow", "recording", APP)
        self.trace.status("window", "recording", APP, since=T0 - 1)
        self.trace.notice(recording_notice(APP))
        first, second, third = shadow.read_trace(self.path)
        self.assertEqual(first, {
            "t": T0, "pid": 7, "side": "shadow", "status": "recording",
            "detail": APP,
        })
        self.assertEqual(second["since"], T0 - 1)
        self.assertEqual(
            shadow.notice_from(third["notice"]), recording_notice(APP)
        )

    def test_a_full_file_moves_aside_and_both_are_read(self):
        for i in range(12):
            self.now = T0 + i
            self.trace.status("shadow", "idle", f"{i}")
        self.assertTrue(shadow.older(self.path).exists())
        said = [r["detail"] for r in shadow.read_trace(self.path)]
        self.assertEqual(said, sorted(said, key=int))
        self.assertEqual(said[-1], "11")

    def test_a_line_cut_short_is_left_out(self):
        self.trace.status("shadow", "idle")
        with self.path.open("a") as out:
            out.write('{"t": 1, "pid": 7, "side": "sha')
        self.assertEqual(len(shadow.read_trace(self.path)), 1)

    def test_records_of_another_shape_are_left_out(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(
            json.dumps({"t": "noon", "pid": 7, "side": "shadow"}) + "\n"
            + json.dumps({"t": 1.0, "pid": 7, "side": "tray"}) + "\n"
            + json.dumps([1, 2]) + "\n"
        )
        self.assertEqual(shadow.read_trace(self.path), [])

    def test_no_trace_reads_as_none(self):
        self.assertEqual(shadow.read_trace(self.path), [])

    def test_a_trace_it_cannot_write_is_no_failure(self):
        self.path.parent.parent.joinpath("state").write_text("a file")
        self.trace.status("shadow", "idle")
        self.assertEqual(shadow.read_trace(self.path), [])


class TestLock(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "run" / "shadow.lock"

    def test_one_shadow_at_a_time(self):
        self.assertIsNone(shadow.lock_holder(self.path))
        with shadow.take_lock(self.path, pid=4242):
            self.assertEqual(shadow.lock_holder(self.path), 4242)
            with self.assertRaises(shadow.AlreadyRunning) as refused:
                shadow.take_lock(self.path, pid=4343)
            self.assertEqual(refused.exception.pid, 4242)
        self.assertIsNone(shadow.lock_holder(self.path))
        with shadow.take_lock(self.path, pid=4343):
            self.assertEqual(shadow.lock_holder(self.path), 4343)


if __name__ == "__main__":
    unittest.main()
