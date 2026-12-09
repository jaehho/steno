"""Hand a meeting's action items to asst, and read their state back.

asst owns the task list; steno only files items and mirrors the checkbox. The
link is `asst add --source steno:<session>/<key>`, which is idempotent on that
key, so re-summarizing a meeting never duplicates its to-dos on the phone.

Items are filed when a summary lands, never when a meeting is opened or
listed: reading todos (the window, `steno todos`) only reads asst.

Your items file into the asst list named after the meeting's project when that
list exists; otherwise the inbox. A list tied to a GitHub repo will open issues
for them, which is why an unset project stays out of those lists.

What someone else promised files only when asst has a list called
"Waiting" (`WAITING_LIST`), and only there: never the inbox, never a
project list, so it is neither counted with your work nor opened as an
issue. Making that list is how a user turns this on. Its title in asst
starts "Waiting on them: " (`THEIRS_PREFIX`), because the summary words
every item as an order ("Send the quote"), and in a view of every list,
or on the phone, that would read as a task of yours.

A task is filed with its due date, when the summary found one, and a note that
leads back to the meeting. Both go across once, in the `add`: after that asst
owns them, and a date changed there is left alone.

Without `asst` on PATH nothing here does anything — the local `todos.json` is
still the whole story, and a meeting must never fail because a task app is not
installed. The CLI is only a client: writes need **asstd** (the daemon) on the
session bus. The GTK window is not required.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
from datetime import datetime
from pathlib import Path

TIMEOUT_S = 15.0
COMPLETED_LIMIT = "9999"
OFF_ENV = "STENO_NO_ASST"
# The list others' promises go to. No such list, nothing of theirs files.
WAITING_LIST = "Waiting"
# Before the words of a promise of theirs in asst, so that outside the
# Waiting list it does not read as a task of yours. Not the row's words:
# a title read back from asst loses it (`words_of`).
THEIRS_PREFIX = "Waiting on them: "

log = logging.getLogger("steno.asst")


def available() -> bool:
    """False when STENO_NO_ASST is set to anything, else asst on PATH.

    The switch is for scratch runs: `asst` writes through D-Bus to the
    user's real daemon and its GitHub-backed lists, and a PATH shim cannot
    be trusted to come first. "0" turns it off too: a switch that guards
    real data fails to the safe side.
    """
    if os.environ.get(OFF_ENV):
        return False
    return shutil.which("asst") is not None


def source_key(session_dir: Path, todo_key: str) -> str:
    """The `--source` that makes a re-run a no-op. Stable per session and text."""
    return f"steno:{session_dir.name}/{todo_key}"


def source_prefix(session_dir: Path) -> str:
    return f"steno:{session_dir.name}/"


def _exec(args: list[str]) -> str | None:
    """`asst --json …`'s stdout, "" when it printed none, or None if asst
    is missing or refuses.

    `--json` leads, so it cannot fall after a `--` and become title text.
    """
    if not available():
        return None
    try:
        proc = subprocess.run(
            ["asst", "--json", *args],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def _run(args: list[str]) -> str | None:
    """`_exec`, for a command whose answer is its output: no output is no
    answer."""
    return _exec(args) or None


def _parse_id(raw: str | None) -> str | None:
    """The short UID out of `asst add --json` (an `Added`/`TaskView`)."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if isinstance(data, dict) and data.get("id"):
        return str(data["id"])
    return None


def _parse_completed(raw: str | None) -> bool | None:
    """Completed state out of `asst show --json`, or None if it cannot tell."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    if "completed" in data:
        return data.get("completed") is not None
    if "status" in data:
        return str(data["status"]).lower() == "completed"
    return None


def _parse_tasks(raw: str | None) -> list[dict]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return (
        [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []
    )


def fetch_list_names() -> list[str] | None:
    """Every asst list name. None when asst cannot answer, which is not
    the same as an answer with no lists."""
    raw = _run(["lists"])
    if raw is None:
        return None
    return [str(r["name"]) for r in _parse_tasks(raw) if r.get("name")]


def target_list(session_dir: Path, project: str | None = None) -> str | None:
    """asst list for this meeting's project, or None for the inbox.

    A project with no matching list is not an error: meeting items still file,
    just into the inbox. asst accepts an unambiguous case-insensitive prefix,
    so match that way here and fall back rather than let `add` fail.

    asst not answering for its lists gives the inbox as well: a task in
    the inbox beats one left unfiled until the meeting is summarized
    again. That reads like having no such list and is not, so it is
    logged.
    """
    if project is None:
        project = _project_of(session_dir)
    if not project or not available():
        return None
    names = fetch_list_names()
    if names is None:
        log.warning(
            "%s: asst did not answer for its lists; any of yours it takes "
            "now go to its inbox, not the %s list, and no later summary "
            "moves them; the rest stay unfiled or where they were",
            session_dir.name, project,
        )
        return None
    return match_list(project, names)


def match_list(project: str, names: list[str]) -> str | None:
    """The one of asst's list `names` for `project`: its own name, or the
    only one it begins, ignoring case, as asst itself accepts; else None."""
    if project in names:
        return project
    low = project.lower()
    hits = [n for n in names if n.lower().startswith(low)]
    return hits[0] if len(hits) == 1 else None


def waiting_list(names: list[str]) -> str | None:
    """The asst list for what others promised, as asst spells it, or
    None when there is none.

    Matched whole, ignoring case: unlike a project, a prefix is not
    enough, or a list that only starts with the word would take them.
    """
    want = WAITING_LIST.lower()
    return next((n for n in names if n.lower() == want), None)


def title_for(text: str, *, theirs: bool) -> str:
    """The title asst shows for a row's words: a promise of theirs says
    so first."""
    return THEIRS_PREFIX + text if theirs else text


def words_of(title: str, *, theirs: bool) -> str:
    """A row's words in an asst title, `title_for` undone: the prefix
    comes off a promise of theirs, in any case. A title with nothing
    after it, or one of yours, is the words as they stand."""
    head = THEIRS_PREFIX.rstrip()
    if theirs and title[:len(head)].lower() == head.lower():
        rest = title[len(head):].strip()
        if rest:
            return rest
    return title


def _project_of(session_dir: Path) -> str | None:
    try:
        value = json.loads((session_dir / "meta.json").read_text()).get("project")
    except (OSError, json.JSONDecodeError, AttributeError):
        return None
    return str(value) if value else None


def archived(session_dir: Path) -> bool:
    """Put away by the user. Its to-dos are closed: nothing is filed for
    it and nothing counts.

    Read as `summarize.is_archived` reads it, a real `true` and nothing
    else. That module imports notes, which imports this one, so it
    cannot be asked here.
    """
    try:
        meta = json.loads((session_dir / "meta.json").read_text())
        return meta.get("archived") is True
    except (OSError, json.JSONDecodeError, AttributeError):
        return False


def origin_note(
    session_name: str, title: str | None, started_at: float | None
) -> str:
    """Which meeting a task came from, for wherever it is read, the
    phone included. asst opens the meeting itself (Open meeting, from
    the task's source), so the note names it and no more."""
    when = (
        datetime.fromtimestamp(started_at).strftime("%B %-d, %Y")
        if started_at else ""
    )
    origin = ", ".join(part for part in (title, when) if part)
    return f"From {origin or 'meeting ' + session_name}."


def _note_for(session_dir: Path) -> str:
    """`origin_note` from what `meta.json` says; a damaged file costs the
    title and the date, not the command."""
    try:
        meta = json.loads((session_dir / "meta.json").read_text())
        title = meta.get("title")
        started_at = float(meta.get("started_at") or 0.0)
        return origin_note(
            session_dir.name, str(title) if title else None, started_at
        )
    except (
        OSError, json.JSONDecodeError, AttributeError,
        TypeError, ValueError, OverflowError,
    ):
        return origin_note(session_dir.name, None, None)


def add_todo(
    session_dir: Path,
    text: str,
    todo_key: str,
    list_name: str | None = None,
    due: str = "",
) -> str | None:
    """File one action item under the meeting's source. Returns asst's id.

    `due` is a date asst can read, or "" for none.

    Only a recorded meeting may create tasks. A scratch directory (the test
    suite's `mkdtemp`, a half-made export, anything without `meta.json`) must
    never reach the phone — that is how fixture to-dos filled the Inbox twice
    (gotcha #13).

    A refusal is asked again with the bare item: a promise filed with no
    date beats one lost over its date or its note.
    """
    if not (session_dir / "meta.json").is_file():
        return None
    raw = _run(add_command(session_dir, text, todo_key, list_name, due))
    if raw is None:
        log.warning("asst did not take the date or note; filing it bare")
        raw = _run([*_add_head(session_dir, todo_key, list_name), "--", text])
    return _parse_id(raw)


def _add_head(
    session_dir: Path, todo_key: str, list_name: str | None
) -> list[str]:
    args = ["add", "--literal", "--source", source_key(session_dir, todo_key)]
    if list_name:
        args.extend(["--list", list_name])
    return args


def add_command(
    session_dir: Path,
    text: str,
    todo_key: str,
    list_name: str | None = None,
    due: str = "",
) -> list[str]:
    """What `add_todo` asks asst first, after `asst --json`: the item
    with its list, date and note. A dry run prints it."""
    extras = ["--due", due] if due else []
    extras += ["--note", _note_for(session_dir)]
    return [*_add_head(session_dir, todo_key, list_name), *extras, "--", text]


def set_done(uid: str, done: bool) -> bool:
    """Mirror a checkbox into asst. False means it did not take."""
    cmd = "done" if done else "reopen"
    return _run([cmd, uid]) is not None


def completed(uid: str) -> bool | None:
    """Read one task's checked state back. None when asst cannot answer."""
    return _parse_completed(_run(["show", uid]))


def move_todos(uids: list[str], list_name: str | None) -> int:
    """Move filed tasks to `list_name` (None = the inbox). Returns how many moved.

    Only touches rows that already have an asst id. A missing id is left alone
    rather than treated as a failure the meeting should care about.
    """
    target = list_name or "inbox"
    moved = 0
    for uid in uids:
        if uid and _run(["edit", uid, "--list", target]) is not None:
            moved += 1
    return moved


def set_title(uid: str, text: str) -> bool:
    """Reword a filed task. False means asst did not take it.

    `--title=TEXT`, one argument: wording that starts with a dash is text,
    not an option.
    """
    return bool(uid) and _run(["edit", uid, f"--title={text}"]) is not None


def open_todo(uid: str) -> bool:
    """Show a filed task in asst's window. False when it could not start.

    Started and left alone: `asst open` may stay until the window it asked
    for is closed, so it must not run under a timeout that kills it.
    """
    if not uid or not available():
        return False
    try:
        proc = subprocess.Popen(
            ["asst", "open", uid],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    # Reaped when it ends, without anyone waiting on it.
    threading.Thread(target=proc.wait, name="asst-open", daemon=True).start()
    return True


def rm_todo(uid: str) -> bool:
    """Delete one filed task. False means asst did not delete it.

    `asst --json rm` prints nothing when it works, so the exit status is
    the answer here, not the output.
    """
    return bool(uid) and _exec(["rm", uid]) is not None


def rm_todos(uids: list[str]) -> int:
    """Delete filed tasks. Returns how many asst accepted.

    Used when the meeting itself goes away. asst is the task store: if the
    meeting is gone, the tasks it filed should not outlive it on the phone.
    """
    return sum(rm_todo(uid) for uid in uids)


def fetch_session(session_dir: Path) -> dict[str, dict] | None:
    """This meeting's asst tasks, keyed by their `--source` string.

    Two process calls cover open and completed; `completed` defaults to 20
    rows, so the limit has to be explicit or old check-offs look open again.
    Each value is `{"id", "completed", "list", "title"}`. Pull is read-only: nothing is
    filed or deleted here. None when asst cannot answer, or answers only half
    (open without completed): that is not the same as "no tasks", and must
    not clear local uids.
    """
    open_raw = _run(["ls"])
    done_raw = _run(["completed", "-n", COMPLETED_LIMIT])
    # Both or nothing. With only the open list, every finished task looks
    # deleted, and the pull would drop the local record of finished work.
    if open_raw is None or done_raw is None:
        return None
    prefix = source_prefix(session_dir)
    out: dict[str, dict] = {}
    for raw in (open_raw, done_raw):
        for row in _parse_tasks(raw):
            source = row.get("source")
            if not isinstance(source, str) or not source.startswith(prefix):
                continue
            out[source] = {
                "id": str(row.get("id") or ""),
                "completed": str(row.get("status") or "").lower() == "completed"
                or row.get("completed") is not None,
                "list": str(row.get("list_name") or ""),
                # asst's name for the title (iCalendar's SUMMARY).
                "title": str(row.get("summary") or ""),
            }
    return out
