"""GTK checks for the window menu's Start at login switch (app.autostart).

Run by test_autostart.py, in a child process on a Broadway display and
never on a real one.
"""
from __future__ import annotations

# ruff: noqa: E402  # gi.require_version must precede gi.repository imports
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Gdk, Gio, GLib

from steno import autostart
from steno.gui.app import App


def setUpModule():
    display = Gdk.Display.get_default()
    name = None if display is None else display.__gtype__.name
    assert name == "GdkBroadwayDisplay", f"refusing to open windows on {name}"


class TestTheSwitch(unittest.TestCase):
    """A Hyprland session whose config starts the listener."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        config = Path(tmp.name)
        env = mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(config), "XDG_CURRENT_DESKTOP": "Hyprland",
        })
        env.start()
        self.addCleanup(env.stop)
        system = mock.patch.object(autostart, "SYSTEM_ENTRY", config / "none")
        system.start()
        self.addCleanup(system.stop)
        # It asks systemd, on whatever bus the test was given.
        reads = mock.patch.object(autostart, "session_reads_autostart", lambda: True)
        reads.start()
        self.addCleanup(reads.stop)
        line = config / "hypr" / "hyprland.lua"
        line.parent.mkdir(parents=True)
        line.write_text('hl.exec_cmd("steno gui --background")\n')
        self.action = Gio.SimpleAction.new_stateful(
            "autostart", None, GLib.Variant("b", True)
        )
        self.toasts: list[str] = []
        self.app = SimpleNamespace(_window=SimpleNamespace(_toast=self.toasts.append))

    def flip(self, on: bool) -> bool:
        App._on_autostart(self.app, self.action, GLib.Variant("b", on))
        return self.action.get_state().get_boolean()

    def test_on_writes_the_entry_other_desktops_run(self):
        self.assertTrue(self.flip(True))
        self.assertIn("NotShowIn=Hyprland;", autostart.user_entry().read_text())

    def test_off_takes_the_entry_away_and_stays_on_for_the_line(self):
        """#61: other desktops run the entry, so off removes it, and says
        so; the line still starts the listener here, so the switch stays
        on."""
        self.flip(True)
        self.assertTrue(self.flip(False))
        self.assertFalse(autostart.user_entry().exists())
        self.assertEqual(self.toasts, [
            "Other desktops no longer start it; remove the line in hyprland.lua to stop it here",
        ])

    def test_off_with_no_entry_names_the_line(self):
        self.assertTrue(self.flip(False))
        self.assertEqual(self.toasts, ["Started from hyprland.lua; remove that line to stop it"])

    def test_off_says_which_desktop_still_starts_it(self):
        """#61: a desktop variable naming GNOME skips Hyprland's line."""
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}):
            self.flip(True)
            self.assertFalse(self.flip(False))
        self.assertFalse(autostart.user_entry().exists())
        self.assertEqual(self.toasts, ["Still started in Hyprland from its config"])


if __name__ == "__main__":
    unittest.main()
