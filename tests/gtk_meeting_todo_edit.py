"""GTK checks for editing the to-dos on a meeting page (issue #22).

Run by test_meeting_todo_edit.py, in a child process on a Broadway
display and never on a real one. The name keeps test discovery from
importing this file in the main process, where `import gi` would connect
to the desktop.

asst is tests/fakeasst.py, a script on a PATH of its own. The prompts
are stood in for (a dialog needs someone to answer it); what they ask
and what the page does with the answer is checked.
"""
from __future__ import annotations

# ruff: noqa: E402  # gi.require_version must precede gi.repository imports
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Gdk, Gio, GLib, Gtk

from steno import asstlink
from steno.gui.meeting import MeetingPage
from steno.gui.window import Window
from steno.notes import load_todos, sync_todos
from steno.summarize import set_archived
from tests.fakeasst import FakeAsst
from tests.gtk_meeting_scroll import wait_for
from tests.gtk_sidebar_menu import StubApp, controllers, labels, settle

SUMMARY = """# Call

## Action items
**You**
- Send the usage figures by Friday
- Draft the comparison table

**Them**
- Revised quote next week
"""
STAMP = "20260801-090000"
SEND = "Send the usage figures by Friday"
DRAFT = "Draft the comparison table"
THEIRS = "Revised quote next week"


def setUpModule():
    display = Gdk.Display.get_default()
    name = None if display is None else display.__gtype__.name
    assert name == "GdkBroadwayDisplay", f"refusing to open windows on {name}"


def make_meeting(root: Path) -> Path:
    folder = root / STAMP
    folder.mkdir(parents=True)
    line = {"speaker": "them", "text": "hello", "ts": 1.0}
    (folder / "transcript.jsonl").write_text(json.dumps(line) + "\n")
    (folder / "meta.json").write_text(json.dumps({"title": "Call"}))
    (folder / "summary.md").write_text(SUMMARY)
    return folder


def walk(widget: Gtk.Widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def join_threads_since(
    before: set[threading.Thread], *, seconds: float = 30.0
) -> list[str]:
    """Wait for every thread started since `before` was taken, running
    the main loop in between, since what a thread hands back to it can
    start another. The names of those still running after `seconds`."""
    end = time.monotonic() + seconds
    while started := [t for t in threading.enumerate() if t not in before]:
        if time.monotonic() > end:
            return [t.name for t in started]
        for thread in started:
            thread.join(max(0.0, end - time.monotonic()))
        settle()
    return []


class TodoEditCase(unittest.TestCase):
    def setUp(self):
        self._threads = set(threading.enumerate())
        self.raised: list[BaseException] = []
        self._hook = sys.excepthook
        sys.excepthook = lambda _kind, value, _tb: self.raised.append(value)

        self.asst = FakeAsst().start()
        self.addCleanup(self.asst.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.dir = make_meeting(self.root)
        self.prepare()
        self.app = StubApp()
        self.app.register(None)
        self.window = Window(self.app, self.root)
        self.window.present()
        settle()
        self.page: MeetingPage = self.window.meeting
        self.toasts: list[str] = []
        self.page._toast = lambda text, **_kw: self.toasts.append(text)

    def prepare(self) -> None:
        """Your two items are filed in asst; theirs stays here."""
        sync_todos(self.dir, SUMMARY)

    def tearDown(self):
        # The page pulls from asst and tells it of edits on threads of
        # its own. One still running as the folders go writes into them
        # mid-removal ("Directory not empty"), and once the fake is
        # stopped its `asst` is whatever the restored PATH finds.
        running = join_threads_since(self._threads)
        sys.excepthook = self._hook
        self.window.destroy()
        settle()
        self._tmp.cleanup()
        self.assertEqual(self.raised, [])
        self.assertEqual(running, [], "threads still running at teardown")

    def rows(self) -> dict[str, Gtk.Box]:
        """The to-do rows by their words."""
        found = {}
        for row in self.page.todo_box:
            if not isinstance(row, Gtk.Box):
                continue
            for w in walk(row):
                if isinstance(w, Gtk.Label) and w.get_label():
                    found.setdefault(w.get_label(), row)
        return found

    def row(self, text: str) -> Gtk.Box:
        return self.rows()[text]

    def box(self, text: str) -> Gtk.CheckButton:
        """The tick box of the row with these words."""
        return self.page._todo_rows[" ".join(text.lower().split())][1]

    def focus(self) -> Gtk.Widget | None:
        return self.window.get_focus()

    def right_click(self, text: str) -> Gtk.PopoverMenu:
        row = self.row(text)
        secondary = [
            g for g in controllers(row, Gtk.GestureClick)
            if g.get_button() == Gdk.BUTTON_SECONDARY
        ]
        self.assertEqual(len(secondary), 1)
        secondary[0].emit("pressed", 1, 8.0, 8.0)
        popover = self.page._row_menus.popover
        self.assertIsInstance(popover, Gtk.PopoverMenu)
        self.assertIs(popover.get_parent(), row)
        return popover

    def local(self, text: str):
        return next(t for t in load_todos(self.dir) if t.text == text)

    def task(self, uid: str) -> dict:
        (found,) = [t for t in self.asst.tasks() if t["id"] == uid]
        return found

    def answers(self, name: str, text: str):
        """Stand in for a prompt: it answers `text`, and what it asked
        is kept."""
        asked: list[dict] = []

        def ask(_parent, heading, body, on_text, **kw):
            asked.append({"heading": heading, "body": body, **kw})
            on_text(text)

        patch = mock.patch(f"steno.gui.meeting.{name}", ask)
        patch.start()
        self.addCleanup(patch.stop)
        return asked


class TestTheMenu(TodoEditCase):
    def actions(self, text: str) -> list[str]:
        popover = self.right_click(text)
        model = popover.get_menu_model()
        found = []

        def collect(menu: Gio.MenuModel) -> None:
            for i in range(menu.get_n_items()):
                action = menu.get_item_attribute_value(i, "action", None)
                if action is not None:
                    found.append(action.get_string())
                section = menu.get_item_link(i, Gio.MENU_LINK_SECTION)
                if section is not None:
                    collect(section)

        collect(model)
        return found

    def test_a_filed_row_offers_all_four(self):
        self.assertEqual(
            self.actions(SEND),
            ["todo.edit", "todo.open", "todo.move", "todo.remove"],
        )

    def test_a_row_of_theirs_offers_only_what_stays_here(self):
        self.assertEqual(self.actions(THEIRS), ["todo.edit", "todo.remove"])

    def test_remove_is_last_and_says_it_asks_first(self):
        popover = self.right_click(SEND)
        self.assertEqual(labels(popover.get_menu_model())[-1], "Remove…")

    def shortcuts(self, text: str) -> dict[str, Gtk.Shortcut]:
        (keys,) = controllers(self.row(text), Gtk.ShortcutController)
        return {s.get_trigger().to_string(): s for s in keys}

    def press(self, text: str, key: str) -> bool:
        flags = Gtk.ShortcutActionFlags.EXCLUSIVE
        action = self.shortcuts(text)[key].get_action()
        return action.activate(flags, self.row(text), None)

    def test_the_menu_key_opens_it_on_the_row_with_the_focus(self):
        row = self.row(SEND)
        for key in ("Menu", "<Shift>F10"):
            self.page._row_menus.drop()
            self.assertTrue(self.press(SEND, key))
            self.assertIs(self.page._row_menus.popover.get_parent(), row)

    def test_each_item_has_a_letter_as_in_lazyvims_explorer(self):
        self.assertLessEqual(
            {"r", "d", "m", "o", "a"}, set(self.shortcuts(SEND)))
        # A row asst does not hold has nothing to open or move there.
        self.assertEqual(
            {"r", "d", "a"}, set(self.shortcuts(THEIRS)) - {"Menu", "<Shift>F10"})

    def test_r_edits_d_removes_and_a_adds(self):
        asked = self.answers("ask_text", "Send the Q3 usage figures")
        self.assertTrue(self.press(SEND, "r"))
        self.assertEqual(asked[-1]["heading"], "Edit to-do")
        self.assertIn("Send the Q3 usage figures", self.rows())
        with mock.patch.object(self.page, "_dialog") as dialog:
            self.assertTrue(self.press(DRAFT, "d"))
        self.assertEqual(dialog.call_args.args[0], "Remove this to-do?")
        self.answers("ask_text", "Book the room")
        self.assertTrue(self.press(THEIRS, "a"))
        self.assertIn("Book the room", self.rows())

    def test_the_menu_shows_each_items_letter(self):
        model = self.right_click(SEND).get_menu_model()
        accels = []
        for i in range(model.get_n_items()):
            section = model.get_item_link(i, Gio.MENU_LINK_SECTION)
            for j in range(section.get_n_items()):
                accel = section.get_item_attribute_value(
                    j, "accel", GLib.VariantType.new("s"))
                accels.append(accel.get_string())
        self.assertEqual(accels, ["r", "o", "m", "d"])

    def test_a_meeting_put_away_is_read_not_edited(self):
        set_archived(self.dir, True)
        self.window.sidebar.refresh()
        self.page.reload()
        settle()
        self.assertFalse(self.page.current is None)
        self.assertTrue(self.page.current.archived)
        for row in self.page.todo_box:
            if isinstance(row, Gtk.Box):
                self.assertEqual(controllers(row, Gtk.ShortcutController), [])
        self.assertFalse(
            any(
                isinstance(w, Gtk.Button) and w.has_css_class("add-todo")
                for w in walk(self.page.todo_box)
            )
        )

    def test_closing_it_leaves_focus_on_its_row(self):
        popover = self.right_click(DRAFT)
        settle()
        popover.popdown()
        settle()
        self.assertIs(self.focus(), self.box(DRAFT))

    def test_an_item_puts_focus_on_its_row_before_it_asks(self):
        seen = []
        patch = mock.patch(
            "steno.gui.meeting.ask_text",
            lambda *_a, **_k: seen.append(self.focus()),
        )
        patch.start()
        self.addCleanup(patch.stop)
        popover = self.right_click(DRAFT)
        popover.activate_action("todo.edit", None)
        self.assertEqual(seen, [self.box(DRAFT)])

    def test_rebuilding_the_list_keeps_focus_on_the_same_row(self):
        self.box(DRAFT).grab_focus()
        self.page._refresh_todos(self.page.current)
        self.assertIs(self.focus(), self.box(DRAFT))

    def test_rebuilding_the_list_leaves_focus_elsewhere_alone(self):
        search = self.window.sidebar.search
        search.grab_focus()
        before = self.focus()
        self.page._refresh_todos(self.page.current)
        self.assertIs(self.focus(), before)

    def test_rebuilding_the_list_takes_the_menu_down(self):
        popover = self.right_click(SEND)
        self.page._load_todos(self.page.current, load_todos(self.dir))
        self.assertIsNone(popover.get_parent())


class TestEditing(TodoEditCase):
    def test_the_prompt_starts_on_the_words_and_the_row_takes_the_answer(self):
        asked = self.answers("ask_text", "Send the Q3 usage figures")
        popover = self.right_click(SEND)
        uid = self.local(SEND).uid

        self.assertTrue(popover.activate_action("todo.edit", None))

        (prompt,) = asked
        self.assertEqual(prompt["initial"], SEND)
        self.assertIn("Send the Q3 usage figures", self.rows())
        self.assertNotIn(SEND, self.rows())
        self.assertEqual(self.local("Send the Q3 usage figures").uid, uid)
        self.assertTrue(
            wait_for(
                lambda: self.task(uid).get("title")
                == "Send the Q3 usage figures"
            ),
            "asst never heard the new wording",
        )
        self.assertEqual(self.toasts, [])

    def test_capitals_alone_are_a_change_that_reaches_asst(self):
        self.answers("ask_text", SEND.upper())
        uid = self.local(SEND).uid
        self.right_click(SEND).activate_action("todo.edit", None)
        self.assertIn(SEND.upper(), self.rows())
        self.assertTrue(
            wait_for(lambda: self.task(uid).get("title") == SEND.upper()),
            "asst never heard the new capitals",
        )

    def test_focus_is_on_the_row_that_took_the_new_words(self):
        self.answers("ask_text", "Send the Q3 usage figures")
        self.right_click(SEND).activate_action("todo.edit", None)
        self.assertIs(self.focus(), self.box("Send the Q3 usage figures"))

    def test_summarize_again_warns_that_your_words_go(self):
        self.answers("ask_text", "Send the Q3 usage figures")
        self.right_click(SEND).activate_action("todo.edit", None)
        with mock.patch.object(self.page, "_dialog") as dialog:
            self.page._confirm_summarize()
        _heading, body, _confirm, _go = dialog.call_args.args
        self.assertIn("You reworded 1 to-do,", body)
        self.assertTrue(dialog.call_args.kwargs["destructive"])

    def test_without_words_of_yours_summarize_again_does_not_warn(self):
        with mock.patch.object(self.page, "_dialog") as dialog:
            self.page._confirm_summarize()
        self.assertNotIn("reworded", dialog.call_args.args[1])
        self.assertFalse(dialog.call_args.kwargs["destructive"])

    def test_the_same_words_change_nothing_and_call_nothing(self):
        self.answers("ask_text", SEND)
        self.right_click(SEND).activate_action("todo.edit", None)
        settle()
        self.assertEqual(self.asst.calls("edit"), [])
        self.assertIn(SEND, self.rows())

    def test_words_already_on_the_list_are_refused_and_said(self):
        self.answers("ask_text", DRAFT)
        self.right_click(SEND).activate_action("todo.edit", None)
        self.assertEqual(self.toasts, ["That is empty, or already on the list"])
        self.assertIn(SEND, self.rows())

    def test_a_row_of_theirs_is_reworded_here_only(self):
        self.answers("ask_text", "Revised quote by Monday")
        self.right_click(THEIRS).activate_action("todo.edit", None)
        self.assertIn("Revised quote by Monday", self.rows())
        settle()
        self.assertEqual(self.asst.calls("edit"), [])

    def test_when_asst_is_down_the_row_is_still_reworded_and_it_says_so(self):
        self.answers("ask_text", "Send the Q3 usage figures")
        popover = self.right_click(SEND)
        self.asst.down = True
        popover.activate_action("todo.edit", None)
        self.assertIn("Send the Q3 usage figures", self.rows())
        self.assertTrue(
            wait_for(lambda: bool(self.toasts)), "nothing was said"
        )
        self.assertIn("asst did not take the new wording", self.toasts[0])


class TestRemoving(TodoEditCase):
    def confirm(self):
        patch = mock.patch.object(
            self.page, "_dialog",
            side_effect=lambda _h, _b, _c, go, **_kw: go(),
        )
        self.dialog = patch.start()
        self.addCleanup(patch.stop)

    def test_it_asks_first_and_says_the_task_goes_too(self):
        with mock.patch.object(self.page, "_dialog") as dialog:
            self.right_click(SEND).activate_action("todo.remove", None)
        heading, body, confirm, _go = dialog.call_args.args
        self.assertEqual(heading, "Remove this to-do?")
        self.assertIn(SEND, body)
        self.assertIn("asst", body)
        self.assertEqual(confirm, "Remove")
        self.assertIn(SEND, self.rows())  # not before the answer
        self.assertEqual(len(self.asst.calls("rm")), 0)

    def test_a_row_of_theirs_says_nothing_of_asst(self):
        with mock.patch.object(self.page, "_dialog") as dialog:
            self.right_click(THEIRS).activate_action("todo.remove", None)
        self.assertNotIn("asst", dialog.call_args.args[1])

    def test_yes_removes_the_row_and_its_task(self):
        self.confirm()
        uid = self.local(SEND).uid
        self.right_click(SEND).activate_action("todo.remove", None)
        self.assertNotIn(SEND, self.rows())
        self.assertNotIn(SEND, [t.text for t in load_todos(self.dir)])
        self.assertTrue(
            wait_for(lambda: uid not in [t["id"] for t in self.asst.tasks()]),
            "the task is still in asst",
        )
        self.assertEqual(self.toasts, [])

    def test_focus_moves_to_the_row_after_it_or_to_add(self):
        self.confirm()
        self.right_click(SEND).activate_action("todo.remove", None)
        self.assertIs(self.focus(), self.box(DRAFT))
        self.right_click(THEIRS).activate_action("todo.remove", None)
        self.assertIs(self.focus(), self.page.add_todo_button)

    def test_the_count_follows(self):
        self.confirm()
        self.assertEqual(self.window.sidebar.sessions[0].open_todos, 2)
        self.right_click(SEND).activate_action("todo.remove", None)
        self.assertEqual(self.window.sidebar.sessions[0].open_todos, 1)

    def test_a_task_asst_would_not_delete_is_said(self):
        self.confirm()
        self.asst.refuse_rm(self.local(SEND).uid)
        self.right_click(SEND).activate_action("todo.remove", None)
        self.assertTrue(wait_for(lambda: bool(self.toasts)))
        self.assertIn("would not delete", self.toasts[0])

    def test_the_last_row_leaves_the_empty_page_and_the_way_to_add(self):
        self.confirm()
        for text in (SEND, DRAFT, THEIRS):
            self.right_click(text).activate_action("todo.remove", None)
        self.assertEqual(self.rows(), {})
        self.assertTrue(self.page.add_todo_button.get_visible())


class TestAdding(TodoEditCase):
    def test_it_closes_your_group_not_the_list(self):
        """Under "Waiting on them" it read as adding to theirs."""
        add = self.page.add_todo_button
        self.assertIs(add.get_prev_sibling(), self.row(DRAFT))
        self.assertEqual(add.get_next_sibling().get_label(), "Waiting on them")
        labels_ = [
            w.get_label() for w in walk(add) if isinstance(w, Gtk.Label)
        ]
        self.assertEqual(labels_, ["Add a to-do"])

    def test_the_answer_becomes_your_row_and_is_filed(self):
        asked = self.answers("ask_text", "Email the committee")
        self.page.add_todo_button.emit("clicked")

        self.assertEqual(asked[0]["heading"], "Add a to-do")
        self.assertIn("Email the committee", self.rows())
        self.assertEqual(self.local("Email the committee").owner, "you")
        self.assertTrue(
            wait_for(lambda: self.local("Email the committee").uid != ""),
            "it was never filed in asst",
        )
        self.assertEqual(self.window.sidebar.sessions[0].open_todos, 3)
        # Back on the list with the way to its task.
        self.assertTrue(
            wait_for(lambda: any(
                isinstance(w, Gtk.Button) and w.has_css_class("todo-list")
                for w in walk(self.row("Email the committee"))
            ))
        )
        self.assertIs(
            self.page.add_todo_button.get_prev_sibling(),
            self.row("Email the committee"),
        )

    def test_focus_is_on_the_new_row_and_stays_when_it_comes_back_filed(self):
        self.answers("ask_text", "Book the room")
        self.page.add_todo_button.emit("clicked")
        self.assertIs(self.focus(), self.box("Book the room"))
        self.assertTrue(wait_for(lambda: self.local("Book the room").uid))
        self.assertTrue(wait_for(
            lambda: any(
                w.has_css_class("todo-list")
                for w in walk(self.row("Book the room"))
            )
        ))
        self.assertIs(self.focus(), self.box("Book the room"))

    def test_nothing_else_waiting_is_filed_with_it(self):
        self.asst.down = True
        sync_todos(self.dir, SUMMARY)  # nothing new; asst is down
        self.asst.down = False
        before = len(self.asst.calls("add"))
        self.answers("ask_text", "Email the committee")
        self.page.add_todo_button.emit("clicked")
        self.assertTrue(
            wait_for(lambda: self.local("Email the committee").uid != "")
        )
        self.assertEqual(len(self.asst.calls("add")), before + 1)

    def test_empty_or_repeated_words_are_refused_and_said(self):
        self.answers("ask_text", DRAFT)
        self.page.add_todo_button.emit("clicked")
        self.assertEqual(self.toasts, ["That is empty, or already on the list"])
        self.assertEqual(len(load_todos(self.dir)), 3)

    def test_without_asst_it_stays_here(self):
        self.asst.down = True
        self.answers("ask_text", "Email the committee")
        self.page.add_todo_button.emit("clicked")
        settle()
        self.assertIn("Email the committee", self.rows())
        self.assertEqual(self.local("Email the committee").uid, "")


class TestTheListName(TodoEditCase):
    def list_button(self, text: str) -> Gtk.Button | None:
        found = [
            w for w in walk(self.row(text))
            if isinstance(w, Gtk.Button) and w.has_css_class("todo-list")
        ]
        return found[0] if found else None

    def test_a_filed_row_names_its_list_on_a_button_that_opens_the_task(self):
        uid = self.local(SEND).uid
        button = self.list_button(SEND)
        self.assertEqual(button.get_label(), "Inbox")
        button.emit("clicked")
        self.assertTrue(
            wait_for(lambda: self.asst.calls("open") == [["open", uid]]),
            f"asst was asked {self.asst.calls('open')}",
        )

    def test_a_row_that_is_not_filed_has_no_list_to_name(self):
        self.assertIsNone(self.list_button(THEIRS))

    def test_open_in_the_menu_does_the_same(self):
        uid = self.local(SEND).uid
        self.right_click(SEND).activate_action("todo.open", None)
        self.assertTrue(
            wait_for(lambda: self.asst.calls("open") == [["open", uid]])
        )


class TestSettingTheProject(TodoEditCase):
    """Set project... moves your filed tasks to that project's list."""

    def save(self, project: str | None) -> None:
        self.page._save_project(self.page.current, project)
        self.assertTrue(wait_for(lambda: bool(self.toasts)), "no toast")

    def test_your_tasks_follow_the_project_to_its_list(self):
        uid = self.local(SEND).uid
        self.save("lab")
        self.assertEqual(self.toasts, ["Project: lab · 2 task(s) → lab"])
        self.assertEqual(self.task(uid)["list_name"], "lab")
        self.assertTrue(wait_for(lambda: self.local(SEND).list_name == "lab"))
        self.assertEqual(json.loads((self.dir / "meta.json").read_text())["project"], "lab")

    def test_with_asst_silent_on_its_lists_nothing_moves(self):
        """No answer is not "no such list": taken for one, every task
        went to the inbox (#46)."""
        uid = self.local(SEND).uid
        before = self.task(uid)["list_name"]
        self.asst.silence("lists")
        self.save("lab")
        self.assertEqual(self.toasts, [
            "Project: lab · asst did not answer; your tasks stay where they are",
        ])
        self.assertEqual(self.task(uid)["list_name"], before)
        self.assertEqual(self.local(SEND).list_name, before)
        self.assertEqual(json.loads((self.dir / "meta.json").read_text())["project"], "lab")

    def test_set_twice_quickly_the_last_one_wins(self):
        """Each follow ran on a thread of its own, and the tasks ended in
        whichever list asst answered for last: here, the first one."""
        uid = self.local(SEND).uid
        real = asstlink.fetch_list_names
        asked: list[int] = []

        def slow_first() -> list[str] | None:
            asked.append(1)
            if len(asked) == 1:
                time.sleep(1.0)
            return real()

        with mock.patch.object(asstlink, "fetch_list_names", slow_first):
            self.page._save_project(self.page.current, "lab")
            self.page._save_project(self.page.current, "thesis")
            self.assertEqual(join_threads_since(self._threads), [])
        self.assertEqual(self.task(uid)["list_name"], "thesis")
        self.assertEqual(self.local(SEND).list_name, "thesis")
        self.assertEqual(self.toasts, ["Project: thesis · 2 task(s) → thesis"])

    def test_a_meeting_deleted_while_following_stays_deleted(self):
        real = asstlink.move_todos
        moved_in_asst = threading.Event()
        go_on = threading.Event()

        def held(uids: list[str], list_name: str | None) -> int:
            n = real(uids, list_name)
            moved_in_asst.set()
            go_on.wait(10)
            return n

        with mock.patch.object(asstlink, "move_todos", held):
            self.page._save_project(self.page.current, "lab")
            self.assertTrue(moved_in_asst.wait(10))
            self.page._delete(self.page.current)
            self.assertFalse(self.dir.exists())
            go_on.set()
            self.assertEqual(join_threads_since(self._threads), [])
        settle()
        self.assertFalse(self.dir.exists())
        self.assertEqual([t for t in self.toasts if t.startswith("Project")], [])


class TestMoving(TodoEditCase):
    def pick(self, name: str):
        asked: list[tuple] = []

        def ask(_parent, heading, names, current, on_pick):
            asked.append((heading, list(names), current))
            on_pick(name)

        patch = mock.patch("steno.gui.meeting.ask_list", ask)
        patch.start()
        self.addCleanup(patch.stop)
        return asked

    def test_it_offers_the_inbox_and_asts_lists_and_moves_the_task(self):
        asked = self.pick("thesis")
        uid = self.local(SEND).uid
        self.right_click(SEND).activate_action("todo.move", None)
        self.assertTrue(wait_for(lambda: bool(asked)), "no list was offered")
        self.assertEqual(asked[0][1], ["Inbox", "thesis", "lab"])
        self.assertEqual(asked[0][2], "Inbox")
        self.assertTrue(
            wait_for(lambda: self.task(uid)["list_name"] == "thesis")
        )
        self.assertTrue(
            wait_for(lambda: self.local(SEND).list_name == "thesis")
        )
        self.assertEqual(self.local(DRAFT).list_name, "Inbox")

    def test_with_asst_down_it_says_asst_did_not_answer(self):
        asked = self.pick("thesis")
        self.asst.down = True
        popover = self.right_click(SEND)
        popover.activate_action("todo.move", None)
        self.assertTrue(wait_for(lambda: bool(self.toasts)))
        self.assertEqual(
            self.toasts, ["asst did not answer; its task stays where it is"]
        )
        self.assertEqual(asked, [])

    def test_without_lists_it_says_so(self):
        asked = self.pick("thesis")
        self.asst.lists = ()
        popover = self.right_click(SEND)
        popover.activate_action("todo.move", None)
        self.assertTrue(wait_for(lambda: bool(self.toasts)))
        self.assertEqual(self.toasts, ["asst has no lists to move it to"])
        self.assertEqual(asked, [])

    def test_a_pull_that_read_asst_before_the_move_keeps_the_move(self):
        """The pull reads asst, the move lands, then the pull lands: the
        row names the list it was moved to, not the one asst said."""
        self.pick("thesis")
        self.assertTrue(wait_for(lambda: not self.page._pull_in_flight))
        fetch = asstlink.fetch_session
        read, moved = threading.Event(), threading.Event()

        def fetch_until_moved(session_dir: Path) -> dict | None:
            said = fetch(session_dir)  # asst still says "Inbox"
            read.set()
            moved.wait(10)
            return said

        patch = mock.patch.object(
            asstlink, "fetch_session", side_effect=fetch_until_moved
        )
        patch.start()
        self.addCleanup(patch.stop)
        self.page.pull_now()
        self.assertTrue(wait_for(read.is_set), "the pull never read asst")
        self.right_click(SEND).activate_action("todo.move", None)
        self.assertTrue(
            wait_for(lambda: self.local(SEND).list_name == "thesis")
        )
        moved.set()
        self.assertTrue(wait_for(lambda: not self.page._pull_in_flight))
        settle()
        self.assertEqual(self.local(SEND).list_name, "thesis")
        self.assertEqual(self.list_label(SEND), "thesis")

    def list_label(self, text: str) -> str:
        (button,) = [
            w for w in walk(self.row(text))
            if isinstance(w, Gtk.Button) and w.has_css_class("todo-list")
        ]
        return button.get_label()


if __name__ == "__main__":
    unittest.main()
