"""Starting at login is per-user, opt-in, and honest about who starts it."""
from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from steno import autostart, livesrc
from steno.cli import main
from tests.test_sidebar_menu import ROOT, SCRUBBED, broadway_runtime, start_broadway

# Where `steno autostart` says it runs from: the installed checkout on
# main, or a worktree handed over for a try.
INSTALLED = livesrc.Source("/src/steno", "main", "abc1234", "/src/steno")
TEST_BUILD = livesrc.Source(
    "/src/steno.wt/46-listener", "46-listener", "def5678", "/src/steno"
)


class AutostartCase(unittest.TestCase):
    """A scratch config folder, and a system entry inside it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name)
        # XDG_DATA_HOME too: `steno.cli.main` looks for pre-steno
        # folders before it runs a command.
        env = mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.config),
            "XDG_DATA_HOME": str(self.config / "data"),
        })
        env.start()
        self.addCleanup(env.stop)
        # As from ssh or a systemd unit, unless a test names the desktop.
        os.environ.pop("XDG_CURRENT_DESKTOP", None)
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

    def test_another_desktops_line_does_not_count(self):
        """#58: a Hyprland line left behind starts nothing in GNOME, so
        Start at login reads off and `on` writes the entry."""
        conf = self.config / "hypr" / "hyprland.lua"
        conf.parent.mkdir(parents=True)
        conf.write_text('hl.exec_cmd("/usr/bin/steno gui --background")\n')
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}):
            self.assertIsNone(autostart.started_by_compositor())
            self.assertFalse(autostart.is_enabled())
            self.assertIsNone(autostart.turn_on())
            self.assertTrue(autostart.user_entry().is_file())
            self.assertTrue(autostart.is_enabled())

    def test_the_running_desktops_line_counts(self):
        conf = self.config / "sway" / "config"
        conf.parent.mkdir(parents=True)
        conf.write_text("exec steno gui --background\n")
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "Hyprland:sway"}):
            self.assertEqual(autostart.started_by_compositor(), conf)
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "Hyprland"}):
            self.assertIsNone(autostart.started_by_compositor())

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

    def steno(
        self, *args: str, reads_autostart: bool = True,
        source: livesrc.Source | None = INSTALLED,
    ) -> str:
        """`steno ARGS` run from `source` (None: from this checkout, as
        it really is)."""
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["steno", *args]), \
             mock.patch.object(
                 autostart, "session_reads_autostart",
                 lambda: reads_autostart,
             ), \
             mock.patch.object(
                 livesrc, "describe_running",
                 (lambda _root: source) if source is not None
                 else livesrc.describe_running,
             ), \
             redirect_stdout(out):
            main()
        return out.getvalue()

    def shadow_exec(self) -> str:
        [line] = [
            line for line in autostart.shadow_entry().read_text().splitlines()
            if line.startswith("Exec=")
        ]
        return line.removeprefix("Exec=")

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

    def test_on_beside_a_compositor_line_skips_its_desktop(self):
        """#61: the entry and the line both stay, and each desktop
        starts one listener."""
        self.hypr('hl.exec_cmd("steno gui --background")\n'
                  'hl.exec_cmd("steno listen --shadow")')
        said = self.steno("autostart", "on", "--shadow")
        self.assertEqual(
            said, "start at login: on\nshadow listener at login: on\n"
        )
        for entry in (autostart.user_entry(), autostart.shadow_entry()):
            self.assertIn("NotShowIn=Hyprland;\n", entry.read_text())
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}):
            self.assertIsNone(autostart.started_by_compositor())
            self.assertTrue(autostart.is_enabled())
            self.assertTrue(autostart.is_shadow_enabled())

    def test_on_beside_a_compositor_line_keeps_an_earlier_entry(self):
        """#61: turned on in GNOME, then in Hyprland, the entry GNOME
        runs stays."""
        self.hypr('hl.exec_cmd("steno gui --background")')
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}):
            autostart.turn_on()
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "Hyprland"}):
            self.assertEqual(autostart.turn_on(), self.config / "hypr" / "hyprland.lua")
        self.assertIn("NotShowIn=Hyprland;", autostart.user_entry().read_text())

    def test_a_desktop_variable_naming_another_desktop_starts_no_second(self):
        """#61: in Hyprland with XDG_CURRENT_DESKTOP=GNOME (set for
        portals, or an old tmux server's), the line is not counted, and
        the entry written skips Hyprland, which the line starts."""
        self.hypr('hl.exec_cmd("steno gui --background")')
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}):
            self.assertIsNone(autostart.turn_on())
        self.assertIn("NotShowIn=Hyprland;", autostart.user_entry().read_text())

    def test_off_names_a_line_the_desktop_variable_skips(self):
        """#61: off in Hyprland with XDG_CURRENT_DESKTOP=GNOME says
        Hyprland's line still starts the listener there."""
        conf = self.hypr('hl.exec_cmd("steno gui --background")')
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}):
            self.steno("autostart", "on")
            said = self.steno("autostart", "off")
        self.assertFalse(autostart.user_entry().exists())
        self.assertEqual(said, (
            f"still started in Hyprland by {conf}; remove that line to stop "
            "it there\nstart at login: off\n"
        ))

    def test_each_desktop_with_a_line_is_skipped(self):
        self.hypr('hl.exec_cmd("steno gui --background")')
        (self.config / "sway").mkdir()
        (self.config / "sway" / "config").write_text("exec steno gui --background\n")
        autostart.turn_on()
        self.assertIn("NotShowIn=Hyprland;sway;\n", autostart.user_entry().read_text())

    def test_a_shadow_entry_skipping_this_desktop_is_not_on_here(self):
        conf = self.hypr('hl.exec_cmd("steno listen --shadow")')
        autostart.turn_on_shadow()
        conf.write_text("")
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "Hyprland"}):
            self.assertFalse(autostart.is_shadow_enabled())
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}):
            self.assertTrue(autostart.is_shadow_enabled())

    def test_refresh_skips_a_line_added_after_the_entry(self):
        """`make hypr`, or a line added by hand for sway, after the
        entry was written: refresh brings NotShowIn up to it, and takes
        it away with the line."""
        autostart.turn_on()
        autostart.turn_on_shadow("/src/steno.wt/try")
        conf = self.hypr('hl.exec_cmd("steno gui --background")\n'
                         'hl.exec_cmd("steno listen --shadow")')
        autostart.refresh()
        for entry in (autostart.user_entry(), autostart.shadow_entry()):
            self.assertIn("NotShowIn=Hyprland;\n", entry.read_text())
        self.assertIn("STENO_SRC=/src/steno.wt/try", self.shadow_exec())
        conf.write_text("")
        autostart.refresh()
        self.assertEqual(autostart.user_entry().read_text(), autostart.entry_text())
        self.assertEqual(
            autostart.shadow_entry().read_text(),
            autostart.shadow_entry_text("/src/steno.wt/try"),
        )

    def test_refresh_leaves_a_hidden_entry_hidden(self):
        self.system.parent.mkdir(parents=True)
        self.system.write_text("[Desktop Entry]\n")
        autostart.disable()
        hidden = autostart.user_entry().read_text()
        self.hypr('hl.exec_cmd("steno gui --background")')
        autostart.refresh()
        self.assertEqual(autostart.user_entry().read_text(), hidden)

    def test_a_test_build_beside_a_shadow_line_is_named(self):
        """#61 review: the entry is written beside the line now, and
        other desktops run the test build."""
        self.hypr('hl.exec_cmd("steno listen --shadow")')
        said = self.steno("autostart", "on", "--shadow", source=TEST_BUILD)
        self.assertIn("STENO_SRC=/src/steno.wt/46-listener", self.shadow_exec())
        self.assertIn("the shadow runs this test build", said)

    def test_off_names_shadow_lines_the_desktop_variable_skips(self):
        conf = self.hypr('hl.exec_cmd("steno gui --background")\n'
                         'hl.exec_cmd("steno listen --shadow")')
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}):
            said = self.steno("autostart", "off", "--shadow")
        self.assertIn(
            f"the shadow listener is still started in Hyprland by {conf}; "
            "remove that line to stop it there\n", said,
        )

    def test_off_beside_this_desktops_line_says_others_lost_the_entry(self):
        conf = self.hypr('hl.exec_cmd("steno gui --background")')
        self.steno("autostart", "on")
        said = self.steno("autostart", "off")
        self.assertFalse(autostart.user_entry().exists())
        self.assertEqual(said, (
            f"other desktops no longer start it\nstill started by {conf}; "
            "remove that line to stop it\nstart at login: on\n"
        ))

    def test_two_configs_for_one_desktop_are_named_once(self):
        """started_by_compositor and compositor_lines pick the same
        config, so the line that starts it here is not named again as
        another desktop's."""
        self.hypr('hl.exec_cmd("steno gui --background")')
        (self.config / "hypr" / "hyprland.conf").write_text("exec-once = steno gui --background\n")
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "Hyprland"}):
            said = self.steno("autostart", "off")
        self.assertNotIn("still started in", said)

    def test_an_entry_that_skips_this_desktop_is_not_on_here(self):
        """The line it skipped Hyprland for has gone: nothing starts the
        listener there, until the switch writes the entry again."""
        conf = self.hypr('hl.exec_cmd("steno gui --background")')
        autostart.turn_on()
        conf.write_text("")
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "Hyprland"}):
            self.assertFalse(autostart.is_enabled())
            autostart.turn_on()
            self.assertNotIn("NotShowIn", autostart.user_entry().read_text())
            self.assertTrue(autostart.is_enabled())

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

    def test_the_installed_steno_starts_itself(self):
        self.steno("autostart", "on", "--shadow")
        self.assertEqual(self.shadow_exec(), autostart.shadow_command())
        self.assertNotIn("STENO_SRC", self.shadow_exec())

    def test_a_test_build_starts_its_own_tree(self):
        """The launcher alone runs the installed checkout, not the build
        being tried."""
        said = self.steno(
            "autostart", "on", "--shadow", source=TEST_BUILD,
            reads_autostart=False,
        )
        command = (
            "env STENO_SRC=/src/steno.wt/46-listener "
            f"{autostart._executable()} listen --shadow"
        )
        self.assertEqual(self.shadow_exec(), command)
        self.assertIn(
            "the shadow runs this test build, /src/steno.wt/46-listener,",
            said,
        )
        self.assertIn(f"`{command}` from its config", said)
        # The window's listener stays the installed one.
        self.assertNotIn("STENO_SRC", autostart.user_entry().read_text())

    def test_a_tree_the_launcher_was_pointed_at_is_named(self):
        """As the launcher runs it with STENO_SRC: the tree it runs is
        not the installed one it exports."""
        installed = self.config / "installed-steno"
        with mock.patch.dict(
            os.environ, {livesrc.DEFAULT_ROOT_ENV: str(installed)}
        ):
            self.steno("autostart", "on", "--shadow", source=None)
        tree = livesrc.package_tree(livesrc.__file__)
        self.assertTrue(
            self.shadow_exec().startswith(f"env STENO_SRC={tree} ")
        )

    def test_off_names_the_line_that_still_starts_the_shadow(self):
        conf = self.hypr('hl.exec_cmd("steno listen --shadow")')
        said = self.steno("autostart", "off")
        self.assertIn(
            f"the shadow listener is still started by {conf}", said
        )
        self.assertIn("shadow listener at login: on", said)


class TestTheSwitchOnBroadway(unittest.TestCase):
    """The window's switch, in tests/gtk_autostart.py, which needs a
    display: a private Broadway one, with no screen; skipped without
    gtk4-broadwayd."""

    def test_the_switch_on_broadway(self):
        with broadway_runtime() as runtime:
            server, number = start_broadway(runtime)
            if server is None:
                self.skipTest("no gtk4-broadwayd to open windows on")
            env = {k: v for k, v in os.environ.items() if k not in SCRUBBED}
            env.update(
                XDG_RUNTIME_DIR=runtime,
                XDG_DATA_HOME=runtime,
                GDK_BACKEND="broadway",
                BROADWAY_DISPLAY=f":{number}",
                GSETTINGS_BACKEND="memory",
                GTK_A11Y="none",
                NO_AT_BRIDGE="1",
            )
            try:
                done = subprocess.run(
                    [sys.executable, "-W", "ignore::DeprecationWarning",
                     "-m", "unittest", "-v", "tests.gtk_autostart"],
                    cwd=ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
            finally:
                server.terminate()
                server.wait()
        self.assertEqual(done.returncode, 0, done.stderr[-4000:])


if __name__ == "__main__":
    unittest.main()
