"""The listener with no window (#46): detect, record, finish, say so.

`steno gui --background` holds the engine inside the GTK app. `steno
listen` runs the same `Engine` on an asyncio loop of its own, and hands
its events to `Listener`, which makes the window's app's decisions
(`gui/app.py`, `_on_event`) through the same `steno.notices`: what the
bar shows, which notice goes out, how a landed summary is finished.

With `shadow=True` it records nothing. `ShadowEngine` keeps the
engine's detection and decisions (`_watch`, `_on_detect`, `_end`) and
swaps each step that would capture, write or delete for a log line;
the sinks log what would reach the bar and the desktop. Meant to run
beside the window's listener, it publishes no state, takes no lease
and leaves every meeting alone; stopped mid-call, it ends nothing.
Two more traces sit beside it in the log: each microphone stream as
it opens and closes, and each change in what the window's listener
publishes, for comparing the two. Its own
status, its notices and the window's status also go to the trace
`steno listen --compare` reads (`steno.shadow`), and one shadow runs
at a time.

Logs go to `steno.listen`; the engine's own lines to `steno.session`.
The shadow's go to `shadow.log`, the window's listener keeping
`steno.log`.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path

from . import livesrc, migrate_legacy, projectnotes, shadow
from .detect import (
    DEFAULT_ALLOW,
    RecordingStream,
    list_recording_streams,
    qualifying,
)
from .events import (
    EngineError,
    Event,
    MeetingDiscarded,
    MeetingEnded,
    MeetingKept,
    MeetingStarted,
    NotesStatus,
    StatusChanged,
    SummaryReady,
)
from .kept import mark_all
from .notes import held_count, sync_todos
from .notesjob import NotesState
from .notices import (
    ERROR_NOTICE_EVERY_S,
    RECORDING_NOTIFICATION,
    Notice,
    describe_notice,
    error_notice,
    notes_status_detail,
    project_notes_problem,
    recording_notice,
    room_kept_notice,
    summary_notice,
)
from .retention import prune_audio
from .session import Engine, Recording, paused_until, session_name
from .state import clear_state, read_state, write_state
from .sync import remote as sync_remote
from .sync import session_dirs
from .sync import sync as sync_meetings

log = logging.getLogger("steno.listen")

# Re-assert the published state this often, so the bar heals itself:
# the runtime file can be swept, or overwritten by a second instance.
REPUBLISH_S = 20
# How often finished meetings are pushed, when STENO_SYNC_REMOTE is
# set. The first push waits a minute so it does not compete with
# start-up.
SYNC_FIRST_S = 60
SYNC_EVERY_S = 600
# How long a quit waits for a meeting that is ending to be turned into
# notes, and then for its to-dos and project notes.
STOP_TIMEOUT_S = 90.0
FINISH_TIMEOUT_S = 20.0
# The shadow's traces: how often it looks at the microphone streams
# and at what the window's listener publishes.
TRACE_EVERY_S = 1.0


# ------------------------------------------------------------- start-up


def prepare_sessions(root: Path | None) -> None:
    """The housekeeping a listener does before it listens: old folders
    moved into place, audio past its retention window pruned, and each
    meeting's backup marker made to match its meta.json."""
    for _old, _new in migrate_legacy():
        pass
    prune_audio()
    mark_all(session_dirs(root))


def write_landed(session_dir: Path) -> str:
    """Put a summary that has just landed into its project, if it has
    one. What to tell the person, if anything. Never raises: the
    notification and the window must hear of the summary whatever
    happened to the copy."""
    try:
        result = projectnotes.try_write(session_dir)
    except Exception:
        log.exception("project notes: %s", session_dir.name)
        return "Project notes: not written, see the log"
    return project_notes_problem(result)


def sync_once() -> None:
    """Push and pull finished meetings once, and log what happened.
    Never raises."""
    try:
        result = sync_meetings()
    except Exception:
        log.exception("sync")
        return
    log.log(
        logging.WARNING if result.status in ("error", "held") else logging.INFO,
        "sync %s: pushed %s, pulled %s, trashed %s here and %s on the server, "
        "conflicts %s, failed %s %s",
        result.status, result.pushed, result.pulled, result.trashed_local,
        result.trashed_remote, result.conflicts, result.failed, result.detail,
    )


# ------------------------------------------------------------ decisions


@dataclass(frozen=True)
class Sinks:
    """Where the listener's decisions go.

    `publish(status, detail, since)` is the bar's state, `since` None
    for now; `notify` sends a notice and `withdraw` takes one back by
    its id.
    """

    publish: Callable[[str, str, float | None], None]
    notify: Callable[[Notice], None]
    withdraw: Callable[[str], None]


class Listener:
    """The engine's one subscriber when no window runs.

    The decisions of the window's app (`App._on_event`), with the
    desktop behind `sinks`. `is_recording` says whether the engine is
    recording now; `finish` turns a landed summary into to-dos and
    project notes and returns what to tell the person.
    """

    def __init__(
        self,
        sinks: Sinks,
        *,
        is_recording: Callable[[], bool],
        finish: Callable[[SummaryReady], str] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.sinks = sinks
        self.is_recording = is_recording
        self.finish = finish or finish_summary
        self.clock = clock
        self._error_noticed: dict[str, float] = {}
        self._finishing: set[asyncio.Task] = set()

    def on_event(self, event: Event) -> None:
        """Act on one engine event. Runs on the engine's loop."""
        if isinstance(event, StatusChanged):
            since = paused_until() if event.status == "paused" else None
            self.sinks.publish(event.status, event.detail, since)
        elif isinstance(event, MeetingStarted):
            self.sinks.notify(
                recording_notice(event.app, keep_at_end=event.keep_at_end)
            )
        elif isinstance(event, MeetingKept):
            self.sinks.notify(recording_notice(event.app))
        elif isinstance(event, (MeetingEnded, MeetingDiscarded)):
            self.sinks.withdraw(RECORDING_NOTIFICATION)
        elif isinstance(event, NotesStatus):
            self._on_notes(event)
        elif isinstance(event, SummaryReady):
            task = asyncio.get_running_loop().create_task(
                self._finish(event)
            )
            self._finishing.add(task)
            task.add_done_callback(self._finishing.discard)
        elif isinstance(event, EngineError):
            self._on_error(event)

    async def drain(self, timeout: float = FINISH_TIMEOUT_S) -> None:
        """Wait for summaries still being finished, up to `timeout`."""
        if self._finishing:
            await asyncio.wait(self._finishing, timeout=timeout)

    def _on_notes(self, event: NotesStatus) -> None:
        if event.state is NotesState.HELD:
            self.sinks.notify(room_kept_notice(event.session_dir))
        detail = notes_status_detail(event.state, event.phase, event.error)
        if detail is not None and not self.is_recording():
            self.sinks.publish("finalizing", detail, None)

    async def _finish(self, event: SummaryReady) -> None:
        """File the summary's to-dos and write its project notes off the
        loop, then say the summary is ready."""
        problem = await asyncio.to_thread(self.finish, event)
        if not event.requested:
            self.sinks.notify(summary_notice(
                event.session_dir, event.title, held_count(event.session_dir)
            ))
        if problem:
            log.warning("%s: %s", event.session_dir.name, problem)

    def _on_error(self, event: EngineError) -> None:
        """A failure the person has to hear about, at most once a minute
        for each place it happens."""
        notice = error_notice(event.where, event.message)
        if notice is None:
            return
        now = self.clock()
        last = self._error_noticed.get(event.where)
        if last is not None and now - last < ERROR_NOTICE_EVERY_S:
            return
        self._error_noticed[event.where] = now
        self.sinks.notify(notice)


def finish_summary(event: SummaryReady) -> str:
    """File a landed summary's to-dos, then write its project notes.
    What to tell the person, "" for nothing. Never raises."""
    try:
        sync_todos(event.session_dir, event.body)
    except Exception:
        log.exception("to-dos: %s", event.session_dir.name)
    return write_landed(event.session_dir)


# --------------------------------------------------------------- shadow


class ShadowEngine(Engine):
    """The engine, with nothing recorded.

    Detection, consent and the end of a meeting are the engine's own
    code; the three steps that would open audio, write a folder or
    delete one say what they would do instead.
    """

    async def _start(
        self, app: str, manual: bool = False, keep_at_end: bool = True
    ) -> None:
        if self.current is not None:
            return
        started_at = time.time()
        rec = Recording(
            session_dir=self.root / session_name(started_at),
            started_at=started_at, app=app, manual=manual,
            keep_at_end=keep_at_end or manual,
        )
        self.current = rec
        self.transcript = []
        log.info(
            "would start recording %s into %s: %s",
            app, rec.session_dir, keeping_rule(
                manual=manual, keep_at_end=rec.keep_at_end
            ),
        )
        self.emit(MeetingStarted(
            rec.session_dir, app, started_at, manual, rec.keep_at_end
        ))
        self._status("recording", app)

    async def _discard(self) -> None:
        rec = self.current
        if rec is None:
            return
        self.current = None
        self.transcript = []
        log.info(
            "would delete %s (%s) after %s: not kept",
            rec.session_dir.name, rec.app,
            minutes_since(rec.started_at, time.time()),
        )
        self.emit(MeetingDiscarded(rec.session_dir, rec.app))
        self._settle()

    def abandon(self) -> None:
        """Forget the recording it pretends to make, without ending it.

        For a shadow that is stopping (a logout, a `kill`): the meeting
        goes on, so the trace says the shadow stopped ("off"), not what
        the end of the meeting would have done. Ending it, as a quit of
        a listener that records does, would trace a meeting kept at the
        moment the shadow stopped.
        """
        rec = self.current
        if rec is None:
            return
        self.current = None
        self.transcript = []
        log.info(
            "stopped while it would be recording %s (%s), %s in: the "
            "meeting is not over, so it says nothing of how it ends",
            rec.session_dir.name, rec.app,
            minutes_since(rec.started_at, time.time()),
        )

    async def _run_notes_job(
        self,
        session_dir: Path,
        *,
        rec: Recording | None = None,
        requested: bool = False,  # noqa: ARG002 - Engine's signature
        counted: bool = False,
    ) -> None:
        if not counted:
            self._finalizing += 1
        try:
            took = (
                minutes_since(rec.started_at, time.time())
                if rec is not None else "?"
            )
            log.info(
                "would stop recording %s (%s) after %s, then transcribe "
                "your side, write the summary, file its to-dos and write "
                "its project notes",
                session_dir.name, rec.app if rec is not None else "",
                took,
            )
        finally:
            self._finalizing -= 1
            self._settle()


def keeping_rule(*, manual: bool, keep_at_end: bool) -> str:
    """How a recording that just started would be kept or deleted."""
    if manual:
        return "started by hand, always kept"
    if keep_at_end:
        return "consent auto: kept unless Don't record is pressed"
    return (
        "consent ask: deleted when the call ends unless Keep is pressed "
        "(the shadow hears no button)"
    )


def minutes_since(started_at: float, now: float) -> str:
    """`now - started_at` as "12m 05s"."""
    seconds = max(0, round(now - started_at))
    return f"{seconds // 60}m {seconds % 60:02d}s"


def describe_stream(
    stream: RecordingStream, *, counts: bool, paused: bool
) -> str:
    """One line for a microphone stream, and whether it counts as a
    meeting."""
    verdict = "counts as a meeting" if counts else "ignored"
    if counts and paused:
        verdict += ", but detection is paused"
    return (
        f"{stream.label} (binary={stream.binary or '?'}, "
        f"pid={stream.pid or '?'}"
        f"{', corked' if stream.corked else ''}): {verdict}"
    )


def stream_changes(
    before: dict[int, str], after: dict[int, str]
) -> list[str]:
    """The streams that opened, closed or changed between two looks,
    each described as in `after` (or `before`, for one that closed)."""
    changes = [
        f"opened #{index} {after[index]}"
        for index in sorted(after.keys() - before.keys())
    ]
    changes += [
        f"now #{index} {after[index]}"
        for index in sorted(after.keys() & before.keys())
        if after[index] != before[index]
    ]
    changes += [
        f"closed #{index} {before[index]}"
        for index in sorted(before.keys() - after.keys())
    ]
    return changes


def describe_window(state: dict) -> str:
    """What the window's listener publishes, as `read_state` gives it."""
    detail = state.get("detail", "")
    return f"{state['status']} {detail}".strip()


async def trace_mic(
    *,
    allow: tuple[str, ...] | None,
    deny: tuple[str, ...],
    every_s: float = TRACE_EVERY_S,
) -> None:
    """Log each microphone stream as it opens, changes and closes."""
    seen: dict[int, str] = {}
    while True:
        streams = await list_recording_streams()
        counted = {s.index for s in qualifying(streams, allow, deny)}
        paused = paused_until() is not None
        now = {
            s.index: describe_stream(
                s, counts=s.index in counted, paused=paused
            )
            for s in streams
        }
        for change in stream_changes(seen, now):
            log.info("mic: %s", change)
        seen = now
        await asyncio.sleep(every_s)


async def trace_window(
    trace: shadow.Trace, root: Path, every_s: float = TRACE_EVERY_S
) -> None:
    """Log and trace each change in what the window's listener
    publishes.

    When its recording ends in "idle" or "paused", the trace also
    says whether the meeting's folder under `root` is still there: a
    kept meeting whose notes failed fast is "finalizing" for a tenth
    of a second, between two looks, and only the folder tells it from
    one deleted.
    """
    said = None
    recording_since = None
    while True:
        state = read_state()
        now = describe_window(state)
        if now != said:
            status = state["status"]
            session = None
            if recording_since is not None and status in ("idle", "paused"):
                session = window_session(root, recording_since)
            log.info(
                "window: %s%s", now,
                "" if session is None
                else f" (its meeting {session or 'is gone'})",
            )
            trace.status(
                shadow.WINDOW, status, state.get("detail", ""),
                since=state.get("since"), session=session,
            )
            recording_since = (
                state.get("since") if status == "recording" else None
            )
            said = now
        await asyncio.sleep(every_s)


def window_session(root: Path, since: float, *, before_s: int = 3) -> str:
    """The folder of the meeting the window's listener began recording
    at `since`, as it published it: named for the moment it decided to
    record, up to `before_s` seconds before (or one after, where that
    name was taken). "" when there is none, as after Don't record: the
    folder goes before the window says "idle". Looks at names only."""
    for back in range(-1, before_s + 1):
        name = session_name(since - back)
        if (root / name).is_dir():
            return name
    return ""


def shadow_sinks(trace: shadow.Trace) -> Sinks:
    """Sinks that only say what would reach the bar and the desktop,
    in the log and in the trace `steno listen --compare` reads."""

    def publish(status: str, detail: str, _since: float | None) -> None:
        log.info("would publish %s", f"{status} {detail}".strip())
        trace.status(shadow.SHADOW, status, detail)

    def notify(notice: Notice) -> None:
        log.info("would notify %s", describe_notice(notice))
        trace.notice(notice)

    def withdraw(notice_id: str) -> None:
        log.info("would withdraw the %s notice", notice_id)

    return Sinks(publish=publish, notify=notify, withdraw=withdraw)


# -------------------------------------------------------- the real thing


class StatePublisher:
    """The bar's state, as `write_state` puts it on disk, kept so it
    can be put there again (`republish`)."""

    def __init__(self) -> None:
        self.status = "idle"
        self.detail = ""
        self.since = 0.0

    def publish(
        self, status: str, detail: str = "", since: float | None = None
    ) -> None:
        self.status = status
        self.detail = detail
        self.since = since or time.time()
        write_state(status, detail, since=self.since)

    def republish(self) -> None:
        """Re-assert what we are doing, and notice a pause that has
        lapsed."""
        if self.status in ("idle", "paused"):
            until = paused_until()
            self.publish("paused" if until else "idle", since=until)
        else:
            write_state(self.status, self.detail, since=self.since)


def desktop_sinks(state: StatePublisher) -> Sinks:
    """Sinks for the recording listener: the bar's state on disk.

    Notices are logged, not shown: the notification with Stop and
    Don't record is the next step of #46, and until then the window's
    listener is the one that shows them.
    """

    def notify(notice: Notice) -> None:
        log.info("notice (not shown yet) %s", describe_notice(notice))

    def withdraw(notice_id: str) -> None:
        log.info("notice withdrawn %s", notice_id)

    return Sinks(publish=state.publish, notify=notify, withdraw=withdraw)


async def republish_forever(
    state: StatePublisher, every_s: float = REPUBLISH_S
) -> None:
    while True:
        await asyncio.sleep(every_s)
        state.republish()


async def sync_forever(
    first_s: float = SYNC_FIRST_S, every_s: float = SYNC_EVERY_S
) -> None:
    """Push finished meetings off the loop, when a remote is set."""
    await asyncio.sleep(first_s)
    while True:
        if sync_remote():
            await asyncio.to_thread(sync_once)
        await asyncio.sleep(every_s)


# ---------------------------------------------------------------- running


async def stop_engine(
    engine: Engine, task: asyncio.Task, timeout: float = STOP_TIMEOUT_S
) -> None:
    """Stop the engine, giving a meeting that is ending time to finish.

    As `EngineBridge.stop`: a meeting being recorded is ended, and its
    batch transcription and summary get up to `timeout` seconds before
    the engine's task is cancelled.
    """
    if engine.current is not None:
        engine.stop_now()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    await asyncio.sleep(0)
    while engine.busy and loop.time() < deadline:
        await asyncio.sleep(0.05)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def serve(
    engine: Engine,
    listener: Listener,
    beside: list[Coroutine],
    *,
    stop: asyncio.Event | None = None,
    before_stop: Callable[[], None] | None = None,
) -> None:
    """Run the engine and the tasks `beside` it until SIGINT, SIGTERM
    or `stop`, then end what records and wait for what finishes.
    `before_stop` runs first, once stopping begins."""
    loop = asyncio.get_running_loop()
    stop = stop or asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    engine_task = asyncio.create_task(engine.run())
    side_tasks = [asyncio.create_task(c) for c in beside]
    stopping = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait(
            {engine_task, stopping}, return_when=asyncio.FIRST_COMPLETED
        )
        log.info("stopping")
        if before_stop is not None:
            before_stop()
        await stop_engine(engine, engine_task)
        await listener.drain()
    finally:
        for task in [*side_tasks, stopping]:
            task.cancel()
        await asyncio.gather(*side_tasks, stopping, return_exceptions=True)
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)


def run(
    *,
    shadow: bool,
    root: Path | None = None,
    allow: tuple[str, ...] | None = DEFAULT_ALLOW,
    deny: tuple[str, ...] = (),
    **engine_kw,
) -> int:
    """Listen until stopped. Returns the exit status.

    The recording listener refuses to start beside another one (the
    window's, most likely): two would record every call twice.
    """
    if shadow:
        return _run_shadow(root=root, allow=allow, deny=deny, **engine_kw)
    published = read_state()
    if published["status"] != "off":
        log.error(
            "steno is already listening (%s); quit it first, or use "
            "--shadow to run beside it", describe_window(published),
        )
        return 1
    prepare_sessions(root)
    livesrc.publish(
        pid=os.getpid(), started_at=time.time(),
        default_root=os.environ.get(livesrc.DEFAULT_ROOT_ENV, ""),
    )
    state = StatePublisher()
    engine: Engine
    listener = Listener(
        desktop_sinks(state), is_recording=lambda: engine.current is not None
    )
    engine = Engine(
        emit=listener.on_event, root=root, allow=allow, deny=deny,
        **engine_kw,
    )
    log.info("listening, recording each meeting (pid %s)", os.getpid())
    try:
        asyncio.run(serve(engine, listener, [
            republish_forever(state), sync_forever(),
        ]))
    finally:
        clear_state()
    return 0


def _run_shadow(
    *,
    root: Path | None,
    allow: tuple[str, ...] | None,
    deny: tuple[str, ...],
    **engine_kw,
) -> int:
    try:
        lock = shadow.take_lock(shadow.lock_path(), pid=os.getpid())
    except shadow.AlreadyRunning as running:
        return refuse_second_shadow(running.pid)
    with lock:
        trace = shadow.Trace(shadow.trace_path(), pid=os.getpid())
        engine: ShadowEngine
        listener = Listener(
            shadow_sinks(trace),
            is_recording=lambda: engine.current is not None,
        )
        engine = ShadowEngine(
            emit=listener.on_event, root=root, allow=allow, deny=deny,
            **engine_kw,
        )
        log.info(
            "shadow: listening, recording nothing (pid %s, start hold "
            "%.0fs, end grace %.0fs); %s; trace in %s", os.getpid(),
            engine.start_hold_s, engine.end_grace_s, source_line(),
            trace.path,
        )
        try:
            asyncio.run(serve(engine, listener, [
                trace_mic(allow=allow, deny=deny),
                trace_window(trace, engine.root),
            ], before_stop=engine.abandon))
        finally:
            trace.status(shadow.SHADOW, "off")
    return 0


def refuse_second_shadow(pid: int) -> int:
    """Say which shadow is running already. The exit status."""
    log.error(
        "a shadow listener is already running (pid %s); its log is %s",
        pid or "?", shadow.shadow_log_path(),
    )
    return 1


def source_line() -> str:
    """Which tree this listener runs from, as the window's listener
    logs it (`livesrc`), without taking the window's lease."""
    return livesrc.log_line(livesrc.describe_running(
        os.environ.get(livesrc.DEFAULT_ROOT_ENV, "")
    ))
