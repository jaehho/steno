"""What the shadow listener writes down, and how it is compared with
the window's listener after a meeting (#46, step 1).

`steno listen --shadow` runs beside `steno gui --background` and
records nothing (`listener.ShadowEngine`). Beside its log
(`shadow.log`, lines to read) it keeps a trace, `shadow.jsonl` in the
same folder: one JSON object a line for each change in what either
listener says it is doing. The shadow's side is its own engine's
status and the notices it would send; the window's side is the
window's state file (`state.read_state`) as the shadow polls it each
second. Every record carries the pid of the shadow that wrote it: when
that shadow stops, the trace stops seeing the window too.

`steno listen --compare` reads the trace back, cuts each side into
recordings (`Span`, from "recording" to the status after it) and puts
the window's and the shadow's recording of a meeting side by side
(`Meeting`). They agree when they start and end within
`AGREE_WITHIN_S` of each other on the same app and come to the same
end. The shadow hears no buttons, and the trace cannot tell a press
from a window that decided otherwise. So a recording the window
started by hand is "partial", and so is one the window ended first,
or kept where the shadow would delete it: the reason names the button
that would explain it, and says the two disagree if none was pressed.

No engine or GUI import: `--compare` only reads files.
"""
from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import json
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, NamedTuple

from . import runtime_dir
from .log import SHADOW_LOG_FILENAME, log_path
from .notices import RECORDING_NOTIFICATION, Notice, describe_notice
from .state import MANUAL

TRACE_FILENAME = "shadow.jsonl"
LOCK_FILENAME = "shadow.lock"
# A meeting is a handful of records, so this is months of them. One
# older file is kept beside it.
TRACE_MAX_BYTES = 1024 * 1024
# How far apart the two listeners may start or end one meeting and
# still agree: each watches `pactl` on its own, and the shadow reads
# the window's state once a second.
AGREE_WITHIN_S = 10.0

WINDOW = "window"
SHADOW = "shadow"

KEPT = "kept"
DELETED = "deleted"
UNKNOWN = "unknown"
# What the status after "recording" says became of the recording.
OUTCOMES = {"finalizing": KEPT, "idle": DELETED, "paused": DELETED}

AGREE = "agree"
PARTIAL = "partial"
DIFFER = "differ"

SECONDS_PER_MINUTE = 60


def trace_path() -> Path:
    """The trace, beside the logs: it outlives the login."""
    return log_path().with_name(TRACE_FILENAME)


def shadow_log_path() -> Path:
    return log_path(SHADOW_LOG_FILENAME)


def lock_path() -> Path:
    """Per login, like the bar's state: a lock from the last boot
    means nothing."""
    return runtime_dir() / LOCK_FILENAME


def older(path: Path) -> Path:
    """Where a full trace file is moved to make room."""
    return path.with_name(path.name + ".1")


# ------------------------------------------------------------- one only


class AlreadyRunning(Exception):  # noqa: N818 - a state, not a failure
    """Another shadow listener holds the lock. `pid` is its pid, 0 if
    it has not written it yet."""

    def __init__(self, pid: int) -> None:
        super().__init__(pid)
        self.pid = pid


def take_lock(path: Path, *, pid: int) -> IO[str]:
    """Hold the one-shadow lock while the returned file stays open.

    Two shadows would write every record twice into one trace, and
    rotate one log file under each other. Raises `AlreadyRunning`.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    held = path.open("a+")
    try:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        held.seek(0)
        holder = pid_in(held.read())
        held.close()
        raise AlreadyRunning(holder) from None
    held.seek(0)
    held.truncate()
    held.write(f"{pid}\n")
    held.flush()
    return held


def lock_holder(path: Path) -> int | None:
    """The pid of the shadow listener holding the lock (0 while it has
    not written it), or None when no shadow is running."""
    if not path.exists():
        return None
    with path.open("a+") as probe:
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            probe.seek(0)
            return pid_in(probe.read())
    return None


def pid_in(text: str) -> int:
    """The pid a lock file holds, 0 for none."""
    try:
        return int(text.strip())
    except ValueError:
        return 0


# ---------------------------------------------------------------- trace


def notice_record(notice: Notice) -> dict:
    return dataclasses.asdict(notice)


def notice_from(record: object) -> Notice | None:
    """A notice as `notice_record` wrote it; None for anything else."""
    if not isinstance(record, dict):
        return None
    try:
        return Notice(
            id=str(record["id"]),
            title=str(record["title"]),
            body=str(record["body"]),
            buttons=tuple(
                (str(label), str(action))
                for label, action in record.get("buttons", ())
            ),
            action=str(record.get("action", "show")),
            target=str(record.get("target", "")),
        )
    except (KeyError, TypeError, ValueError):
        return None


class Trace:
    """Appends the shadow's records to the trace file.

    Best-effort: a full disk loses the trace, never the listener. The
    file is opened for each record, a few a meeting, so a trace moved
    or deleted under a running shadow starts again.
    """

    def __init__(
        self,
        path: Path,
        *,
        pid: int,
        clock: Callable[[], float] = time.time,
        max_bytes: int = TRACE_MAX_BYTES,
    ) -> None:
        self.path = path
        self.pid = pid
        self.clock = clock
        self.max_bytes = max_bytes

    def status(
        self,
        side: str,
        status: str,
        detail: str = "",
        *,
        since: float | None = None,
        session: str | None = None,
    ) -> None:
        """What one listener says it is doing now; `since` is when the
        window published it, as its state file says. `session` is the
        folder a recording that just ended left behind, "" for none."""
        record: dict = {"side": side, "status": status, "detail": detail}
        if since is not None:
            record["since"] = since
        if session is not None:
            record["session"] = session
        self._write(record)

    def notice(self, notice: Notice) -> None:
        """A notice the shadow would have sent."""
        self._write({"side": SHADOW, "notice": notice_record(notice)})

    def _write(self, fields: dict) -> None:
        record = {"t": self.clock(), "pid": self.pid, **fields}
        with contextlib.suppress(OSError):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if file_size(self.path) > self.max_bytes:
                self.path.replace(older(self.path))
            with self.path.open("a") as out:
                out.write(json.dumps(record) + "\n")


def file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def read_trace(path: Path) -> list[dict]:
    """Every record in the trace and the older file beside it, oldest
    first. A line that does not parse, the last one of a write cut
    short say, is left out."""
    records = []
    for part in (older(path), path):
        try:
            text = part.read_text()
        except OSError:
            continue
        for line in text.splitlines():
            with contextlib.suppress(json.JSONDecodeError):
                record = json.loads(line)
                if is_record(record):
                    records.append(record)
    return records


def is_record(record: object) -> bool:
    return (
        isinstance(record, dict)
        and isinstance(record.get("t"), (int, float))
        and isinstance(record.get("pid"), int)
        and record.get("side") in (WINDOW, SHADOW)
    )


# ---------------------------------------------------------------- spans


@dataclass(frozen=True)
class Span:
    """One recording, as one listener said it.

    From its "recording" status to the status after it: "finalizing"
    is a recording kept, "idle" or "paused" one deleted, "off" a
    listener that stopped (UNKNOWN). `end` is None, and `outcome`
    UNKNOWN, when the trace stops first: the meeting is still going,
    or the shadow that wrote the trace stopped.

    `pid` is the writing shadow's, `watched_from` the time of its
    first record. `beside` is what the other listener said when this
    recording began ("" before it said anything), and `notices` what
    the shadow would have sent for it (none on the window's side,
    whose notifications the trace cannot see).
    """

    side: str
    app: str
    start: float
    end: float | None
    outcome: str
    pid: int
    watched_from: float
    beside: str = ""
    notices: tuple[Notice, ...] = ()


@dataclass
class _Open:
    app: str
    start: float
    beside: str
    notices: list[Notice] = field(default_factory=list)


class _Writer:
    """The recordings one shadow's records describe, built a record at
    a time."""

    def __init__(self, pid: int, first_t: float) -> None:
        self.pid = pid
        self.watched_from = first_t
        self.open: dict[str, _Open] = {}
        self.said: dict[str, str] = {}
        # The recording notice is sent just before the shadow says
        # "recording"; it belongs to the recording that follows.
        self.pending: list[Notice] = []
        self.spans: list[Span] = []

    def add(self, record: dict) -> None:
        if "notice" in record:
            self._add_notice(record["notice"])
            return
        status = record.get("status")
        if not isinstance(status, str):
            return
        side, t = record["side"], published_at(record)
        if side in self.open:
            self._close(side, t, ended_as(record))
        if side == SHADOW and status == "off":
            # The shadow stopped, and with it the trace of the window.
            for other in list(self.open):
                self._close(other, None, UNKNOWN)
        if status == "recording":
            self._begin(side, str(record.get("detail", "")), t)
        if side == SHADOW:
            self.pending = []
        self.said[side] = status

    def finish(self) -> list[Span]:
        for side in list(self.open):
            self._close(side, None, UNKNOWN)
        return self.spans

    def _add_notice(self, record: object) -> None:
        """A notice goes with the shadow's recording under way, and
        the recording notice with the one it announces. Any other
        between meetings (an error while listening) with none."""
        notice = notice_from(record)
        if notice is None:
            return
        current = self.open.get(SHADOW)
        if current is not None:
            current.notices.append(notice)
        elif notice.id == RECORDING_NOTIFICATION:
            self.pending = [notice]

    def _begin(self, side: str, app: str, t: float) -> None:
        other = SHADOW if side == WINDOW else WINDOW
        self.open[side] = _Open(
            app=app,
            start=t,
            beside=self.said.get(other, ""),
            notices=list(self.pending) if side == SHADOW else [],
        )

    def _close(self, side: str, end: float | None, outcome: str) -> None:
        begun = self.open.pop(side)
        self.spans.append(Span(
            side=side, app=begun.app, start=begun.start, end=end,
            outcome=outcome, pid=self.pid, watched_from=self.watched_from,
            beside=begun.beside, notices=tuple(begun.notices),
        ))


def ended_as(record: dict) -> str:
    """What became of a recording, by the status that followed it.

    "idle" straight after "recording" is a deletion, unless the record
    says the meeting's folder is still there: then it was kept and its
    notes finished, or failed, before the shadow looked again.
    """
    outcome = OUTCOMES.get(record["status"], UNKNOWN)
    if outcome == DELETED and record.get("session"):
        return KEPT
    return outcome


def published_at(record: dict) -> float:
    """When a listener said what the record says.

    The shadow's records are written as it says them. The window's are
    read from its state file up to a second later, and a shadow
    started mid-meeting reads "recording" long after; the state's
    `since` is when the window wrote it. Except while paused, when
    `since` is the end of the pause, a time to come.
    """
    t = float(record["t"])
    since = record.get("since")
    if (
        record["side"] == WINDOW
        and isinstance(since, (int, float))
        and 0 < since <= t
    ):
        return float(since)
    return t


def meeting_spans(records: Iterable[dict]) -> list[Span]:
    """Cut the trace into recordings, both sides, in the order they
    began."""
    writers: dict[int, _Writer] = {}
    for record in records:
        pid = record["pid"]
        if pid not in writers:
            writers[pid] = _Writer(pid, float(record["t"]))
        writers[pid].add(record)
    spans = [span for w in writers.values() for span in w.finish()]
    return sorted(spans, key=lambda span: span.start)


def overlap(one: Span, other: Span, *, within_s: float) -> bool:
    """Do two recordings share a moment, give or take `within_s`?"""
    one_end = one.end if one.end is not None else float("inf")
    other_end = other.end if other.end is not None else float("inf")
    return (
        one.start - within_s <= other_end
        and other.start - within_s <= one_end
    )


def pair_spans(
    spans: list[Span], *, within_s: float
) -> list[tuple[Span | None, Span | None]]:
    """Each window recording with the shadow's recording of the same
    meeting: one the same shadow traced, that overlaps it, with the
    nearest start. None on the side that did not record it. In the
    order they began."""
    shadows = [s for s in spans if s.side == SHADOW]
    pairs: list[tuple[Span | None, Span | None]] = []
    for window in (s for s in spans if s.side == WINDOW):
        match = min(
            (
                s for s in shadows
                if s.pid == window.pid
                and overlap(window, s, within_s=within_s)
            ),
            key=lambda s: abs(s.start - window.start),
            default=None,
        )
        if match is not None:
            shadows.remove(match)
        pairs.append((window, match))
    pairs += [(None, s) for s in shadows]
    return sorted(
        pairs, key=lambda pair: min(s.start for s in pair if s is not None)
    )


# -------------------------------------------------------------- judging


class Verdict(NamedTuple):
    verdict: str  # AGREE, PARTIAL or DIFFER
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class Meeting:
    """One meeting, as each listener recorded it (None for a listener
    that did not), and whether the two agree."""

    window: Span | None
    shadow: Span | None
    verdict: str
    reasons: tuple[str, ...]


NO_BUTTONS = "the shadow hears no buttons"
BY_HAND = f"started by hand in the window; {NO_BUTTONS}"


def window_alone(window: Span) -> Verdict:
    """A recording only the window made."""
    if window.app == MANUAL:
        return Verdict(PARTIAL, (BY_HAND,))
    if window.start < window.watched_from:
        return Verdict(PARTIAL, ("it began before the shadow started",))
    return Verdict(DIFFER, ("the shadow did not detect it",))


def shadow_alone(shadow: Span) -> Verdict:
    """A recording only the shadow would have made."""
    if shadow.beside == "off":
        return Verdict(PARTIAL, ("the window's listener was not running",))
    return Verdict(DIFFER, ("the window did not record it",))


def side_by_side(window: Span, shadow: Span, *, within_s: float) -> Verdict:
    """One meeting both recorded: the same app, start and end, and the
    same end to it, unless a button the shadow cannot hear decided."""
    if window.app == MANUAL:
        return Verdict(PARTIAL, (BY_HAND,))
    if window.start < window.watched_from:
        return Verdict(PARTIAL, ("it began before the shadow started",))
    differ: list[str] = []
    if window.app != shadow.app:
        differ.append(
            f"the window recorded {window.app} and the shadow {shadow.app}"
        )
    start_gap = shadow.start - window.start
    if abs(start_gap) > within_s:
        differ.append(f"the shadow started {gap_words(start_gap)}")
    ending = compare_ends(window, shadow, within_s=within_s)
    if ending.verdict == DIFFER:
        differ += ending.reasons
    if differ:
        return Verdict(DIFFER, tuple(differ))
    return ending


def compare_ends(window: Span, shadow: Span, *, within_s: float) -> Verdict:
    """How the two recordings of one meeting ended: at the same time,
    or one first, and with what end."""
    if (
        window.end is None or shadow.end is None
        or UNKNOWN in (window.outcome, shadow.outcome)
    ):
        return Verdict(PARTIAL, tuple(
            unended(span) for span in (window, shadow)
            if span.end is None or span.outcome == UNKNOWN
        ))
    end_gap = shadow.end - window.end
    if end_gap > within_s:
        button = "Don't record" if window.outcome == DELETED else "Stop"
        return Verdict(PARTIAL, (
            f"the window ended it at {clock_text(window.end)}, "
            f"{duration_words(end_gap)} before the shadow: "
            f"{if_pressed(button)}",
        ))
    if end_gap < -within_s:
        return Verdict(DIFFER, (f"the shadow ended {gap_words(end_gap)}",))
    return compare_outcomes(window, shadow)


def unended(span: Span) -> str:
    """Why one side's recording has no end to compare."""
    if span.end is None:
        return (
            f"the {span.side}'s recording has no end in the trace: the "
            "meeting is still going, or the shadow stopped"
        )
    return (
        f"the {span.side}'s listener stopped at {clock_text(span.end)}, "
        "while recording"
    )


def compare_outcomes(window: Span, shadow: Span) -> Verdict:
    """Two recordings that ended together: kept or deleted alike?"""
    if window.outcome == shadow.outcome:
        return Verdict(AGREE, ())
    if window.outcome == KEPT and offered_keep(shadow):
        return Verdict(PARTIAL, (
            "consent ask: the window kept it and the shadow would have "
            f"deleted it: {if_pressed('Keep')}",
        ))
    return Verdict(DIFFER, (
        f"the window {window.outcome} it and the shadow would have "
        f"{shadow.outcome} it",
    ))


def if_pressed(button: str) -> str:
    """What explains a difference only a button could make, and what
    it is if that button was not pressed."""
    return (
        f"{button}, if you pressed it then ({NO_BUTTONS}); if you "
        "pressed nothing, the two disagree"
    )


def offered_keep(shadow: Span) -> bool:
    """Did the shadow's recording notice offer Keep, as it does when a
    call is deleted at its end unless kept (`STENO_CONSENT=ask`)?"""
    return any(
        action == "keep-record"
        for notice in shadow.notices
        for _label, action in notice.buttons
    )


def judge(
    window: Span | None, shadow: Span | None, *, within_s: float
) -> Meeting:
    if window is not None and shadow is not None:
        verdict = side_by_side(window, shadow, within_s=within_s)
    elif window is not None:
        verdict = window_alone(window)
    elif shadow is not None:
        verdict = shadow_alone(shadow)
    else:
        msg = "a meeting needs a recording on at least one side"
        raise ValueError(msg)
    return Meeting(window, shadow, verdict.verdict, verdict.reasons)


def compare(
    records: Iterable[dict], *, within_s: float = AGREE_WITHIN_S
) -> list[Meeting]:
    """Every meeting in the trace, each listener's recording of it side
    by side, in the order they began."""
    pairs = pair_spans(meeting_spans(records), within_s=within_s)
    return [judge(w, s, within_s=within_s) for w, s in pairs]


# ------------------------------------------------------------ the report


def gap_words(gap_s: float) -> str:
    """A signed gap as "12s later" or "5m 00s earlier"."""
    return f"{duration_words(gap_s)} {'later' if gap_s > 0 else 'earlier'}"


def duration_words(gap_s: float) -> str:
    """The size of a gap as "12s" or "5m 00s"."""
    size = abs(gap_s)
    return f"{size:.0f}s" if size < SECONDS_PER_MINUTE else duration_text(size)


def clock_text(t: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(t))


def duration_text(seconds: float) -> str:
    seconds = max(0, round(seconds))
    return f"{seconds // 60}m {seconds % 60:02d}s"


SPAN_ENDS = {
    WINDOW: {
        KEPT: "kept", DELETED: "deleted", UNKNOWN: "its listener stopped",
    },
    SHADOW: {
        KEPT: "would keep", DELETED: "would delete",
        UNKNOWN: "the shadow stopped",
    },
}


def describe_span(span: Span) -> str:
    """`window  10:15:02 to 11:02:10 (47m 08s), kept`"""
    if span.end is None:
        return (
            f"{span.side:<6}  from {clock_text(span.start)}, "
            "no end in the trace"
        )
    return (
        f"{span.side:<6}  {clock_text(span.start)} to "
        f"{clock_text(span.end)} ({duration_text(span.end - span.start)}), "
        f"{SPAN_ENDS[span.side][span.outcome]}"
    )


def describe_meeting(meeting: Meeting) -> list[str]:
    """A meeting's lines in the report: when, which app, the verdict,
    each side's recording, why, and what the shadow would have sent."""
    first = meeting.window or meeting.shadow
    assert first is not None  # `judge` makes no meeting without one
    day = time.strftime("%a %d %b", time.localtime(first.start))
    lines = [
        f"{day} {clock_text(first.start)}  {first.app}  {meeting.verdict}"
    ]
    lines += [
        f"  {describe_span(span)}"
        for span in (meeting.window, meeting.shadow)
        if span is not None
    ]
    lines += [f"  {reason}" for reason in meeting.reasons]
    if meeting.shadow is not None:
        lines += [
            f"  shadow would notify {describe_notice(notice)}"
            for notice in meeting.shadow.notices
        ]
    return lines


def tally(meetings: list[Meeting]) -> str:
    """`3 meetings: 1 agree, 1 partial, 1 differ`"""
    counts = [
        f"{sum(m.verdict == v for m in meetings)} {v}"
        for v in (AGREE, PARTIAL, DIFFER)
    ]
    noun = "meeting" if len(meetings) == 1 else "meetings"
    return f"{len(meetings)} {noun}: {', '.join(counts)}"


def report_lines(
    meetings: list[Meeting],
    *,
    trace: Path,
    log: Path,
    holder: int | None,
) -> list[str]:
    """What `steno listen --compare` prints."""
    running = (
        "not running" if holder is None
        else f"running (pid {holder or '?'})"
    )
    lines = [f"shadow listener: {running}", f"trace: {trace}", ""]
    if not meetings:
        lines.append(
            "no meetings in the trace yet: the shadow writes one when "
            "either listener records"
        )
    for meeting in meetings:
        lines += [*describe_meeting(meeting), ""]
    if meetings:
        lines.append(tally(meetings))
    lines.append(f"each mic stream and decision of the shadow: {log}")
    return lines
