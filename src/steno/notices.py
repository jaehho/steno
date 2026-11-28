"""What the listener tells the person, worked out without a toolkit.

The window's app and the headless listener (`steno.listener`) hear the
same engine events and owe the person the same notices: a call that is
recording, a room kept on the laptop, a summary that landed, a failure
nobody would otherwise see. Each is a `Notice` here, and the caller
decides how it reaches the desktop (a `Gio.Notification` in the
window's app; a log line in the listener's shadow mode).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .notesjob import NotesPhase, NotesState
from .state import MANUAL

if TYPE_CHECKING:
    from .projectnotes import Result

# The id the recording notice is sent and withdrawn under.
RECORDING_NOTIFICATION = "recording"
# Failures that mean a meeting did not turn into notes (or could not
# start). With the window closed, which is the usual state, a toast is
# never seen.
ERROR_NOTICES = {
    "summary": "No summary was written",
    "transcribe": "Your side was not transcribed",
    "capture": "Could not start recording",
    "engine": "Steno hit an error",
}
ERROR_NOTICE_EVERY_S = 60
# Files a notice names before it says "…".
NAMED_AT_MOST = 2

# A meeting in a room (steno.room): its recording waits on the laptop
# for the user's word that everyone agreed.
ROOM_KEPT_TITLE = "Recorded in a room"
ROOM_KEPT_BODY = (
    "Nothing has left this laptop. Open it to transcribe it once "
    "everyone there has agreed."
)


@dataclass(frozen=True)
class Notice:
    """One notification: its id, words, buttons and click.

    `buttons` are (label, app action) pairs, and `action` is the app
    action a click on the notice runs, with `target` as its string
    parameter when it takes one ("" for none).
    """

    id: str
    title: str
    body: str
    buttons: tuple[tuple[str, str], ...] = ()
    action: str = "show"
    target: str = ""


def recording_notice(app: str, *, keep_at_end: bool = True) -> Notice:
    """The notice that a recording started, with its stop button.

    Recording other people without their knowing is the one thing this
    tool must never do quietly, and with the window closed this is the
    only signal at the moment it starts. A call steno started by itself
    also offers Don't record, which deletes it; one that is not kept
    yet (`STENO_CONSENT=ask`) offers Keep in place of Stop.
    """
    manual = app == MANUAL
    if manual:
        body = "Recording started."
    elif keep_at_end:
        body = f"{app} opened the microphone."
    else:
        body = (
            f"{app} opened the microphone. The recording is deleted when "
            "the call ends unless you keep it."
        )
    buttons = [
        ("Stop", "stop-record") if keep_at_end else ("Keep", "keep-record")
    ]
    if not manual:
        buttons.append(("Don't record", "discard-record"))
    return Notice(
        id=RECORDING_NOTIFICATION,
        title="Recording" if keep_at_end else "Recording: keep it?",
        body=body,
        buttons=tuple(buttons),
    )


def room_kept_notice(session_dir: Path) -> Notice:
    """A room recording waits for the user's word that everyone in it
    agreed; with the window closed, this is how they hear it waits."""
    return Notice(
        id=f"room-{session_dir.name}",
        title=ROOM_KEPT_TITLE,
        body=ROOM_KEPT_BODY,
        action="open-session",
        target=str(session_dir),
    )


def summary_notice(session_dir: Path, title: str, to_sort: int) -> Notice:
    """A meeting's summary landed; `to_sort` is its to-dos said in a
    room that wait for the user to say whose they are."""
    return Notice(
        id=f"summary-{session_dir.name}",
        title=title or "Meeting summarized",
        body=summary_ready_body(to_sort),
        action="open-session",
        target=str(session_dir),
    )


def error_notice(where: str, message: str) -> Notice | None:
    """The notice for a failure the person has to hear about, or None
    for one that is not news (a dropped stream that retries)."""
    title = ERROR_NOTICES.get(where)
    if title is None:
        return None
    return Notice(id=f"error-{where}", title=title, body=message)


def summary_ready_body(to_sort: int) -> str:
    """The notification's line when a summary lands."""
    if not to_sort:
        return "Summary and todos are ready."
    which = "its to-do is" if to_sort == 1 else f"its {to_sort} to-dos are"
    return f"Summary ready. Said in a room: say whether {which} yours."


def notes_running_text(phase: NotesPhase | None) -> str:
    """What to say while a notes job is under way."""
    if phase is NotesPhase.TRANSCRIBING:
        return "Transcribing your side…"
    return "Writing the summary…"


def notes_status_detail(
    state: NotesState, phase: NotesPhase | None, error: str
) -> str | None:
    """What the bar's "finalizing" says about a notes job, or None when
    this change of the job says nothing there. A caller says it only
    while no meeting records: the last one finishing is not news then.
    """
    if state is NotesState.RUNNING:
        return notes_running_text(phase)
    if state is NotesState.FAILED and error:
        return error
    return None


def project_notes_problem(result: Result) -> str:
    """What to tell the person when a meeting's project notes were not
    written all the way, "" when there is nothing to tell.

    A page that is not steno's to replace is left as it is and named;
    a write that failed says why. A meeting with no project, or notes
    switched off, is not a problem and says nothing.
    """
    if result.error:
        return f"Project notes: {result.error}"
    left = result.skipped
    if not left:
        return ""
    shown = left[:NAMED_AT_MOST]
    names = ", ".join(c.path.name for c in shown)
    if len(left) > len(shown):
        names += ", …"
    return f"Project notes: left {names} as it is ({left[0].note})"


def describe_notice(notice: Notice) -> str:
    """One line for a notice: its title, body, buttons and click."""
    buttons = "".join(
        f" [{label} -> {action}]" for label, action in notice.buttons
    )
    click = notice.action + (f" {notice.target}" if notice.target else "")
    return (
        f"{notice.id}: \"{notice.title}\" - {notice.body}{buttons}"
        f" (click: {click})"
    )
