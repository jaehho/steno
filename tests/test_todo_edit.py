"""Rewording, removing, adding and moving a to-do by hand (issue #22).

The local half is a write to todos.json and is checked there; the asst
half runs against tests/fakeasst.py, so a call is a subprocess with the
exit status and silence the real one has. The real asst is never on the
PATH of these tests.
"""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from steno import asstlink, notes
from steno.asstlink import fetch_session
from steno.notes import (
    add_todo_row,
    deliver_remove,
    deliver_title,
    file_with_asst,
    flush_asst,
    load_todos,
    move_todo,
    pull_todos,
    remove_todo,
    rename_todo,
    sync_todos,
)
from tests.fakeasst import FakeAsst

SUMMARY = """# Lab sync

## Action items
**You**
- Send the usage figures by Friday
- Draft the comparison table

**Them**
- Revised quote next week
"""
SEND = "send the usage figures by friday"
THEIRS = "revised quote next week"


class EditCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "20260801-090000"
        self.dir.mkdir()
        (self.dir / "meta.json").write_text(json.dumps({"project": "lab"}))
        self.asst = FakeAsst().start()
        self.addCleanup(self.asst.stop)
        sync_todos(self.dir, SUMMARY)

    def row(self, key: str):
        return next(t for t in load_todos(self.dir) if t.key == key)


class TestRewording(EditCase):
    def test_the_row_takes_the_new_words_and_keeps_its_task(self):
        before = self.row(SEND)
        done = rename_todo(self.dir, SEND, "Send the Q3 usage figures")
        self.assertIsNotNone(done)
        after = next(t for t in load_todos(self.dir) if "Q3" in t.text)
        self.assertEqual(after.text, "Send the Q3 usage figures")
        self.assertEqual((after.uid, after.src), (before.uid, before.src))
        self.assertEqual(len(load_todos(self.dir)), 3)

    def test_asst_is_told_the_new_title_of_that_task(self):
        uid = self.row(SEND).uid
        rename_todo(self.dir, SEND, "Send the Q3 usage figures")
        self.assertTrue(deliver_title(self.dir, uid, "Send the Q3 usage figures"))
        (task,) = [t for t in self.asst.tasks() if t["id"] == uid]
        self.assertEqual(task["title"], "Send the Q3 usage figures")

    def test_a_title_that_starts_with_a_dash_is_text_not_an_option(self):
        uid = self.row(SEND).uid
        self.assertTrue(deliver_title(self.dir, uid, "--list nonsense"))
        (task,) = [t for t in self.asst.tasks() if t["id"] == uid]
        self.assertEqual(task["title"], "--list nonsense")
        self.assertEqual(task["list_name"], "lab")

    def test_a_pull_still_finds_the_reworded_task(self):
        rename_todo(self.dir, SEND, "Send the Q3 usage figures")
        self.asst.complete(self.row("send the q3 usage figures").uid)
        pull_todos(self.dir)
        reworded = next(t for t in load_todos(self.dir) if "Q3" in t.text)
        self.assertTrue(reworded.done)
        self.assertEqual(len(load_todos(self.dir)), 3)

    def test_a_summary_again_puts_the_models_words_back_here_and_in_asst(self):
        uid = self.row(SEND).uid
        rename_todo(self.dir, SEND, "Send the Q3 figures")
        deliver_title(self.dir, uid, "Send the Q3 figures")
        sync_todos(self.dir, SUMMARY)
        rows = [t for t in load_todos(self.dir) if t.uid == uid]
        self.assertEqual(
            [(t.text, t.edited, t.retitle) for t in rows],
            [("Send the usage figures by Friday", False, False)],
        )
        (task,) = [t for t in self.asst.tasks() if t["id"] == uid]
        self.assertEqual(task["title"], "Send the usage figures by Friday")
        self.assertEqual(self.asst.calls("add")[2:], [])

    def test_a_row_added_by_hand_stays_through_a_summary_again(self):
        add_todo_row(self.dir, "Book the room")
        self.assertFalse(self.row("book the room").edited)
        sync_todos(self.dir, SUMMARY)
        self.assertEqual(self.row("book the room").text, "Book the room")

    def test_an_untouched_row_still_takes_the_summarys_new_words(self):
        sync_todos(self.dir, SUMMARY.replace("usage figures", "usage figure"))
        self.assertIn(SEND.replace("figures", "figure"), [
            t.key for t in load_todos(self.dir)
        ])

    def test_empty_wording_or_wording_another_row_has_is_refused(self):
        self.assertIsNone(rename_todo(self.dir, SEND, "   "))
        self.assertIsNone(
            rename_todo(self.dir, SEND, "draft the  Comparison table")
        )
        self.assertEqual(self.row(SEND).text, "Send the usage figures by Friday")

    def test_a_row_that_is_gone_is_not_made_up(self):
        self.assertIsNone(rename_todo(self.dir, "no such row", "anything"))

    def test_an_unfiled_row_has_nothing_to_tell_asst(self):
        self.assertTrue(deliver_title(self.dir, "", "anything"))
        self.assertEqual(self.asst.calls("edit"), [])

    def test_a_refusal_by_asst_is_said(self):
        self.asst.down = True
        self.assertFalse(deliver_title(self.dir, self.row(SEND).uid, "x"))


class TestTitlesFromAsst(EditCase):
    """A title changed in asst comes back, and one given here is kept
    until asst has taken it."""

    def test_a_title_changed_in_asst_becomes_the_rows_words(self):
        uid = self.row(SEND).uid
        self.asst.retitle(uid, "Send the Q3 usage figures")
        pull_todos(self.dir)
        (row,) = [t for t in load_todos(self.dir) if t.uid == uid]
        self.assertEqual(row.text, "Send the Q3 usage figures")
        self.assertTrue(row.edited)
        self.assertEqual(len(load_todos(self.dir)), 3)

    def test_words_asst_has_not_taken_are_kept_and_sent_again(self):
        uid = self.row(SEND).uid
        rename_todo(self.dir, SEND, "Send the Q3 usage figures")
        self.asst.down = True
        self.assertFalse(deliver_title(self.dir, uid, "Send the Q3 usage figures"))
        self.asst.down = False
        pull_todos(self.dir)
        (row,) = [t for t in load_todos(self.dir) if t.uid == uid]
        self.assertEqual(row.text, "Send the Q3 usage figures")
        self.assertFalse(row.retitle)
        (task,) = [t for t in self.asst.tasks() if t["id"] == uid]
        self.assertEqual(task["title"], "Send the Q3 usage figures")

    def test_a_title_another_row_already_has_is_left_in_asst(self):
        uid = self.row(SEND).uid
        self.asst.retitle(uid, "Draft the comparison table")
        pull_todos(self.dir)
        (row,) = [t for t in load_todos(self.dir) if t.uid == uid]
        self.assertEqual(row.text, "Send the usage figures by Friday")

    def test_an_unchanged_title_is_not_an_edit(self):
        pull_todos(self.dir)
        self.assertFalse(any(t.edited for t in load_todos(self.dir)))


class TestRemoving(EditCase):
    def test_the_row_goes_and_so_does_its_task(self):
        uid = self.row(SEND).uid
        gone = remove_todo(self.dir, SEND)
        self.assertEqual(gone.uid, uid)
        self.assertEqual(len(load_todos(self.dir)), 2)
        self.assertTrue(deliver_remove(gone.uid))
        self.assertEqual(len(self.asst.tasks()), 1)
        self.assertEqual([c[1] for c in self.asst.calls("rm")], [uid])

    def test_a_row_of_theirs_is_local_and_asst_is_not_called(self):
        gone = remove_todo(self.dir, THEIRS)
        self.assertEqual(gone.uid, "")
        self.assertTrue(deliver_remove(gone.uid))
        self.assertEqual(self.asst.calls("rm"), [])
        self.assertEqual(len(self.asst.tasks()), 2)

    def test_a_pull_does_not_bring_it_back(self):
        remove_todo(self.dir, SEND)
        pull_todos(self.dir)
        self.assertEqual(
            sorted(t.key for t in load_todos(self.dir)),
            ["draft the comparison table", THEIRS],
        )

    def test_a_task_asst_would_not_delete_is_reported(self):
        gone = remove_todo(self.dir, SEND)
        self.asst.refuse_rm(gone.uid)
        self.assertFalse(deliver_remove(gone.uid))

    def test_a_row_that_is_gone_is_not_made_up(self):
        self.assertIsNone(remove_todo(self.dir, "no such row"))


class TestAdding(EditCase):
    def test_it_is_yours_and_open_and_files_into_the_projects_list(self):
        row = add_todo_row(self.dir, "  Email   the committee ")
        self.assertEqual((row.text, row.owner), ("Email the committee", "you"))
        self.assertEqual(self.row("email the committee").uid, "")
        before = len(self.asst.tasks())

        file_with_asst(self.dir, [row])

        after = self.row("email the committee")
        self.assertTrue(after.uid)
        self.assertEqual(after.list_name, "lab")
        self.assertEqual(len(self.asst.tasks()), before + 1)

    def test_filing_it_files_nothing_else(self):
        # Something of yours that never reached asst stays where it is.
        waiting = add_todo_row(self.dir, "Left over")
        row = add_todo_row(self.dir, "Asked for")
        file_with_asst(self.dir, [row])
        self.assertEqual(self.row("left over").uid, "")
        self.assertTrue(self.row("asked for").uid)
        self.assertIsNotNone(waiting)

    def test_without_asst_it_stays_here(self):
        self.asst.down = True
        row = add_todo_row(self.dir, "Email the committee")
        file_with_asst(self.dir, [row])
        self.assertEqual(self.row("email the committee").uid, "")

    def test_a_summary_again_keeps_it(self):
        add_todo_row(self.dir, "Email the committee")
        sync_todos(self.dir, SUMMARY)
        self.assertEqual(
            len([t for t in load_todos(self.dir) if t.owner == "you"]), 3
        )

    def test_a_summary_that_names_an_added_item_words_it_as_the_model_does(self):
        add_todo_row(self.dir, "SEND THE USAGE FIGURES BY FRIDAY again")
        sync_todos(
            self.dir, SUMMARY + "- send the usage figures by friday again\n"
        )
        texts = [t.text for t in load_todos(self.dir)]
        self.assertIn("send the usage figures by friday again", texts)
        self.assertEqual(len(texts), 4)

    def test_empty_wording_or_wording_already_there_is_refused(self):
        self.assertIsNone(add_todo_row(self.dir, ""))
        self.assertIsNone(add_todo_row(self.dir, "Draft the comparison TABLE"))
        self.assertEqual(len(load_todos(self.dir)), 3)


class TestMoving(EditCase):
    def test_the_task_and_the_row_change_lists(self):
        uid = self.row(SEND).uid
        self.assertTrue(move_todo(self.dir, SEND, "thesis"))
        self.assertEqual(self.row(SEND).list_name, "thesis")
        (task,) = [t for t in self.asst.tasks() if t["id"] == uid]
        self.assertEqual(task["list_name"], "thesis")

    def test_the_inbox_is_no_list_at_all(self):
        self.assertTrue(move_todo(self.dir, SEND, None))
        self.assertEqual(self.row(SEND).list_name, "Inbox")
        self.assertEqual(self.asst.calls("edit")[-1][2:], ["--list", "inbox"])

    def test_only_that_row_moves(self):
        move_todo(self.dir, SEND, "thesis")
        self.assertEqual(
            self.row("draft the comparison table").list_name, "lab"
        )

    def test_an_unfiled_row_has_no_task_to_move(self):
        self.assertFalse(move_todo(self.dir, THEIRS, "thesis"))
        self.assertEqual(self.asst.calls("edit"), [])

    def test_a_task_asst_would_not_move_leaves_the_row_alone(self):
        self.asst.down = True
        self.assertFalse(move_todo(self.dir, SEND, "thesis"))
        self.assertEqual(self.row(SEND).list_name, "lab")


class TestMovingDuringAPull(EditCase):
    """A pull reads asst, waits, then writes what it read. A move that
    lands in between is newer than what the pull read."""

    def pull_with_a_move_in_the_middle(self) -> None:
        fetch = asstlink.fetch_session

        def fetch_then_move(session_dir: Path) -> dict | None:
            read = fetch(session_dir)  # asst still says "lab"
            self.assertTrue(move_todo(self.dir, SEND, "thesis"))
            return read

        with mock.patch.object(
            asstlink, "fetch_session", side_effect=fetch_then_move
        ):
            pull_todos(self.dir)

    def test_the_move_wins(self):
        self.pull_with_a_move_in_the_middle()
        self.assertEqual(self.row(SEND).list_name, "thesis")

    def test_the_next_pull_follows_asst_again(self):
        """Only that pull's word is older than the move; a move made in
        asst after it is still taken."""
        self.pull_with_a_move_in_the_middle()
        self.asst.move(self.row(SEND).uid, "lab")
        pull_todos(self.dir)
        self.assertEqual(self.row(SEND).list_name, "lab")


class TestRewordingDuringAPull(EditCase):
    """A pull reads asst, waits, then writes what it read. New words a
    row is given meanwhile, which may reach asst after the read, are
    newer than the title the pull read (#49)."""

    NEW_WORDS = "Send the Q3 usage figures by Friday"

    def pull(self, *, before_read=None, during_read=None) -> None:
        """Pull, with `before_read` run after the pull has sent asst what
        it owed and before it reads asst, and `during_read` while the
        read is held."""
        def flush_then(session_dir: Path, todos=None) -> list:
            out = flush_asst(session_dir, todos)
            if before_read is not None:
                before_read()
            return out

        def fetch_then(session_dir: Path) -> dict | None:
            read = fetch_session(session_dir)
            if during_read is not None:
                during_read()
            return read

        with mock.patch.object(
            notes, "flush_asst", side_effect=flush_then
        ), mock.patch.object(
            asstlink, "fetch_session", side_effect=fetch_then
        ):
            pull_todos(self.dir)

    def summary_again(self, *, file: bool = True) -> None:
        sync_todos(
            self.dir, SUMMARY.replace("Send the", "Send the Q3"), file=file
        )

    def words_of(self, uid: str) -> tuple[str, bool]:
        (row,) = [t for t in load_todos(self.dir) if t.uid == uid]
        return row.text, row.edited

    def test_the_words_of_a_summary_again_stay_and_are_not_an_edit(self):
        uid = self.row(SEND).uid
        self.pull(during_read=self.summary_again)
        self.assertEqual(self.words_of(uid), (self.NEW_WORDS, False))
        (task,) = [t for t in self.asst.tasks() if t["id"] == uid]
        self.assertEqual(task["title"], self.NEW_WORDS)

    def test_words_saved_before_the_read_and_sent_during_it_stay(self):
        """A summary lands in two steps, the words saved and then sent;
        the read can fall between them."""
        uid = self.row(SEND).uid
        self.pull(
            before_read=lambda: self.summary_again(file=False),
            during_read=lambda: flush_asst(self.dir),
        )
        self.assertEqual(self.words_of(uid), (self.NEW_WORDS, False))

    def test_words_edited_by_hand_stay(self):
        uid = self.row(SEND).uid
        self.pull(during_read=lambda: (
            rename_todo(self.dir, SEND, self.NEW_WORDS),
            deliver_title(self.dir, uid, self.NEW_WORDS),
        ))
        self.assertEqual(self.words_of(uid), (self.NEW_WORDS, True))

    def test_a_promise_of_theirs_that_becomes_yours_loses_waiting_on_them(self):
        """asst called it "Waiting on them: ..." when the pull read it."""
        self.asst.lists = ("thesis", "lab", asstlink.WAITING_LIST)
        file_with_asst(self.dir, load_todos(self.dir))
        uid = self.row(THEIRS).uid
        self.assertTrue(uid)
        yours = SUMMARY.replace("\n\n**Them**\n", "\n")
        self.pull(during_read=lambda: sync_todos(self.dir, yours))
        self.assertEqual(
            self.words_of(uid), ("Revised quote next week", False)
        )

    def test_the_next_pull_takes_a_title_changed_in_asst_again(self):
        """Only that pull's title is older than the new words; one the
        user gives the task in asst after it is still taken."""
        uid = self.row(SEND).uid
        self.pull(during_read=self.summary_again)
        self.asst.retitle(uid, "Send Alice the Q3 usage figures")
        pull_todos(self.dir)
        self.assertEqual(
            self.words_of(uid), ("Send Alice the Q3 usage figures", True)
        )


class TestOpening(EditCase):
    def test_it_asks_asst_to_show_that_task(self):
        uid = self.row(SEND).uid
        self.assertTrue(asstlink.open_todo(uid))
        deadline = time.monotonic() + 5
        while not self.asst.calls("open") and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.asst.calls("open"), [["open", uid]])

    def test_an_unfiled_row_opens_nothing(self):
        self.assertFalse(asstlink.open_todo(""))


if __name__ == "__main__":
    unittest.main()
