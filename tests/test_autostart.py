"""Starting at login is per-user, opt-in, and honest about who starts it."""
from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from steno import autostart
from steno.cli import main


class AutostartCase(unittest.TestCase):
    """A scratch config folder, and a system entry inside it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.config)})
        env.start()
        self.addCleanup(env.stop)
        self.system = self.config / "etc-autostart" / autostart.FILENAME
        patched = mock.patch.object(autostart, "SYSTEM_ENTRY", self.system)
        patched.start()
        self.addCleanup(patched.stop)


class TestAutostart(AutostartCase):
    def test_off_by_default(self):
        self.assertFalse(autostart.is_enabled())

    def test_enable_writes_a_background_entry(self):
        autostart.enable()
        text = autostart.user_entry().read_text()
        self.assertIn("gui --background", text)
        self.assertNotIn("Hidden", text)
        self.assertTrue(autostart.is_enabled())

    def test_disable_removes_the_entry(self):
        autostart.enable()
        autostart.disable()
        self.assertFalse(autostart.user_entry().exists())
        self.assertFalse(autostart.is_enabled())

    def test_disable_hides_a_system_entry(self):
        """An older package put one in /etc; only a Hidden user entry beats it."""
        self.system.parent.mkdir(parents=True)
        self.system.write_text("[Desktop Entry]\n")
        self.assertTrue(autostart.is_enabled())
        autostart.disable()
        self.assertIn("Hidden=true", autostart.user_entry().read_text())
        self.assertFalse(autostart.is_enabled())

    def test_compositor_line_counts_as_on(self):
        conf = self.config / "hypr" / "hyprland.lua"
        conf.parent.mkdir(parents=True)
        conf.write_text('hl.exec_cmd("/usr/bin/steno gui --background")  -- listener\n')
        self.assertEqual(autostart.started_by_compositor(), conf)
        self.assertTrue(autostart.is_enabled())

    def test_commented_out_compositor_line_does_not(self):
        conf = self.config / "hypr" / "hyprland.conf"
        conf.parent.mkdir(parents=True)
        conf.write_text("# exec-once = steno gui --background\n")
        self.assertIsNone(autostart.started_by_compositor())


class TestShadowAtLogin(AutostartCase):
    """#46 step 1: the shadow listener beside the window's, opt-in."""

    def hypr(self, line: str) -> Path:
        conf = self.config / "hypr" / "hyprland.lua"
        conf.parent.mkdir(parents=True, exist_ok=True)
        conf.write_text(line + "\n")
        return conf

    def steno(self, *args: str, reads_autostart: bool = True) -> str:
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["steno", *args]), \
             mock.patch.object(
                 autostart, "session_reads_autostart",
                 lambda: reads_autostart,
             ), \
             redirect_stdout(out):
            main()
        return out.getvalue()

    def test_off_unless_asked_for(self):
        autostart.enable()
        self.assertFalse(autostart.is_shadow_enabled())
        self.assertFalse(autostart.shadow_entry().exists())

    def test_an_entry_that_records_nothing(self):
        autostart.enable_shadow()
        text = autostart.shadow_entry().read_text()
        self.assertIn("listen --shadow", text)
        self.assertIn("NoDisplay=true", text)
        self.assertTrue(autostart.is_shadow_enabled())
        self.assertNotEqual(autostart.shadow_entry(), autostart.user_entry())

    def test_turning_start_at_login_off_stops_both(self):
        autostart.enable()
        autostart.enable_shadow()
        autostart.disable()
        self.assertFalse(autostart.is_enabled())
        self.assertFalse(autostart.is_shadow_enabled())

    def test_the_shadow_alone_can_go(self):
        autostart.enable()
        autostart.enable_shadow()
        autostart.disable_shadow()
        self.assertTrue(autostart.is_enabled())
        self.assertFalse(autostart.is_shadow_enabled())

    def test_a_compositor_line_counts_for_its_listener_only(self):
        conf = self.hypr(
            'hl.exec_cmd("env STENO_SRC=/src steno listen --shadow")'
        )
        self.assertEqual(
            autostart.started_by_compositor(autostart.SHADOW_MARK), conf
        )
        self.assertTrue(autostart.is_shadow_enabled())
        self.assertIsNone(autostart.started_by_compositor())
        self.assertFalse(autostart.is_enabled())

    def test_on_with_shadow_writes_both(self):
        said = self.steno("autostart", "on", "--shadow")
        self.assertEqual(
            said, "start at login: on\nshadow listener at login: on\n"
        )
        self.assertTrue(autostart.user_entry().is_file())
        self.assertTrue(autostart.shadow_entry().is_file())

    def test_off_with_shadow_keeps_the_listener(self):
        self.steno("autostart", "on", "--shadow")
        said = self.steno("autostart", "off", "--shadow")
        self.assertEqual(
            said, "start at login: on\nshadow listener at login: off\n"
        )

    def test_the_setting_mentions_no_shadow_nobody_asked_for(self):
        self.steno("autostart", "on")
        self.assertEqual(self.steno("autostart"), "start at login: on\n")

    def test_a_session_that_runs_no_entries_is_told_both_commands(self):
        said = self.steno(
            "autostart", "on", "--shadow", reads_autostart=False
        )
        self.assertIn(
            f"start `{autostart.listener_command()}` and "
            f"`{autostart.shadow_command()}` from its config", said,
        )

    def test_off_names_the_line_that_still_starts_the_shadow(self):
        conf = self.hypr('hl.exec_cmd("steno listen --shadow")')
        said = self.steno("autostart", "off")
        self.assertIn(
            f"the shadow listener is still started by {conf}", said
        )
        self.assertIn("shadow listener at login: on", said)


if __name__ == "__main__":
    unittest.main()
