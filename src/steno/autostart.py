"""Starting the listener at login, as something the user turns on.

The package used to install this system-wide, which made every account on the
machine start recording detected calls at its next login without anyone having
asked. Now it is one per-user XDG autostart entry, written when the user flips
"Start at login" and removed when they flip it back.

While #46 step 1 lasts, a second entry can start the shadow listener
(`steno listen --shadow`) beside the window's, to compare the two on real
meetings. It is opt-in (`steno autostart on --shadow`), and turning start at
login off removes it with the other: a shadow beside no window has nothing to
compare. Turned on from a test build, the entry runs that build's tree
through the launcher's `STENO_SRC`. A compositor line that starts either
counts as on in that compositor's session. The entry is written beside
such a line all the same, with `NotShowIn` naming the desktops whose
configs carry one, so a desktop's session starts one listener, by its
line or by the entry, whichever desktop the switch was turned on from,
as long as its XDG_CURRENT_DESKTOP names it (#61). `refresh` keeps
`NotShowIn` up with lines added or removed after the entry was written.

Headless and GTK-free, so the CLI and the tests share it with the window.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

FILENAME = "steno.desktop"
SHADOW_FILENAME = "steno-shadow.desktop"
SYSTEM_ENTRY = Path("/etc/xdg/autostart") / FILENAME

# Desktops whose session manager reads ~/.config/autostart by itself.
READS_AUTOSTART = {
    "GNOME", "KDE", "XFCE", "X-Cinnamon", "MATE", "LXQt", "LXDE", "Budgie",
    "Pantheon", "Unity", "Deepin", "COSMIC",
}

# Compositor configs that start the listener themselves (`make hypr` writes one),
# each with the name XDG_CURRENT_DESKTOP gives the desktop that reads it.
COMPOSITOR_CONFIGS = (
    ("hypr/hyprland.lua", "Hyprland"),
    ("hypr/hyprland.conf", "Hyprland"),
    ("sway/config", "sway"),
    ("niri/config.kdl", "niri"),
)
MARK = "steno gui --background"
SHADOW_MARK = "steno listen --shadow"


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config"))


def started_by_compositor(mark: str = MARK) -> Path | None:
    """The compositor config that starts the listener, if one does
    (the shadow listener with `mark=SHADOW_MARK`).

    Read-only: that line is the user's own, so the toggle reports it and leaves
    removing it to them.

    Only the running desktop's config counts: a line in Hyprland's starts
    nothing in a GNOME session (#58). Where XDG_CURRENT_DESKTOP is unset
    (ssh, a systemd unit, an old tmux server) every config counts, so a line
    Hyprland runs under uwsm does not get an entry beside it that would start
    a second listener.
    """
    running = os.environ.get("XDG_CURRENT_DESKTOP")
    desktops = running.split(":") if running else None
    for rel, desktop in COMPOSITOR_CONFIGS:
        if desktops is not None and desktop not in desktops:
            continue
        path = _config_home() / rel
        if _has_line(path, mark):
            return path
    return None


def compositor_lines(mark: str = MARK) -> dict[str, Path]:
    """Each desktop whose own config starts the listener (the shadow
    with `mark=SHADOW_MARK`), whichever desktop is running, and that
    config: the entry's `NotShowIn`."""
    lines: dict[str, Path] = {}
    for rel, desktop in COMPOSITOR_CONFIGS:
        path = _config_home() / rel
        if desktop not in lines and _has_line(path, mark):
            lines[desktop] = path
    return lines


def lines_elsewhere(here: Path | None, mark: str = MARK) -> dict[str, Path]:
    """`compositor_lines` less `here`, the line `started_by_compositor`
    found for this desktop's session: the lines that start it only in
    other desktops' sessions."""
    return {desktop: line for desktop, line in compositor_lines(mark).items() if line != here}


def _has_line(path: Path, mark: str) -> bool:
    try:
        text = path.read_text()
    except OSError:
        return False
    for line in text.splitlines():
        # Whole-line comments only: the mark itself contains Lua's `--`.
        commented = line.lstrip().startswith(("--", "#", "//"))
        if mark in line and not commented:
            return True
    return False


def user_entry() -> Path:
    return _config_home() / "autostart" / FILENAME


def shadow_entry() -> Path:
    return _config_home() / "autostart" / SHADOW_FILENAME


def _executable() -> str:
    """Absolute path if we can find one.

    A session's startup exec inherits the environment the session was started
    with, which often lacks `~/.local/bin`.
    """
    stable = [Path.home() / ".local/bin/steno", Path("/usr/bin/steno")]
    found = next((p for p in stable if p.is_file()), None)
    # `which` last: under `uv run` it points into the project venv, the one path
    # that stops working the moment the checkout moves.
    return str(found) if found else (shutil.which("steno") or "steno")


def listener_command() -> str:
    return f"{_executable()} gui --background"


def shadow_command(tree: str = "") -> str:
    """The shadow's start line; with `tree`, that test build's."""
    command = f"{_executable()} listen --shadow"
    return f"env STENO_SRC={tree} {command}" if tree else command


def _not_show_in(desktops: list[str]) -> list[str]:
    return [f"NotShowIn={';'.join(desktops)};"] if desktops else []


def entry_text(hidden: bool = False, not_show_in: list[str] | None = None) -> str:
    """The listener's entry; `not_show_in` names the desktops that
    start it from their own config."""
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=Steno (listener)",
        "Comment=Watches for meetings in the background",
        # --background: someone who has just logged in did not ask for a window.
        f"Exec={listener_command()}",
        "Icon=dev.jaeho.Steno",
        "Terminal=false",
        "NoDisplay=true",
        "X-GNOME-Autostart-enabled=true",
        *_not_show_in(not_show_in or []),
    ]
    if hidden:
        lines.append("Hidden=true")
    return "\n".join(lines) + "\n"


def shadow_entry_text(tree: str = "", not_show_in: list[str] | None = None) -> str:
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        "Name=Steno (shadow listener)",
        "Comment=Logs what a listener without the window would record, "
        "beside the window's; records nothing",
        f"Exec={shadow_command(tree)}",
        "Icon=dev.jaeho.Steno",
        "Terminal=false",
        "NoDisplay=true",
        "X-GNOME-Autostart-enabled=true",
        *_not_show_in(not_show_in or []),
    ]) + "\n"


def _values(path: Path, key: str) -> list[str] | None:
    """A key's value in an entry, split as a list; None without it."""
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        name, sep, value = line.partition("=")
        if sep and name.strip() == key:
            return [v for v in value.strip().split(";") if v]
    return None


def _hidden(path: Path) -> bool:
    try:
        return any(
            line.strip().lower() == "hidden=true" for line in path.read_text().splitlines()
        )
    except OSError:
        return False


def _runs_here(path: Path) -> bool:
    """Whether this desktop's session runs the entry, decided as
    systemd-xdg-autostart-condition does: the first desktop in
    XDG_CURRENT_DESKTOP that `OnlyShowIn` or `NotShowIn` names decides,
    and with none named, the variable unset included, it runs unless
    `OnlyShowIn` is set."""
    only = _values(path, "OnlyShowIn") or []
    never = _values(path, "NotShowIn") or []
    for desktop in filter(None, os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")):
        if desktop in only:
            return True
        if desktop in never:
            return False
    return not only


def has_entry() -> bool:
    """Whether the user's entry starts the listener in some desktop's
    session: written, and not hidden."""
    entry = user_entry()
    return entry.is_file() and not _hidden(entry)


def is_enabled() -> bool:
    """The user's entry wins over a system one, per the XDG autostart spec."""
    if started_by_compositor() is not None:
        return True
    user = user_entry()
    if user.is_file():
        return not _hidden(user) and _runs_here(user)
    return SYSTEM_ENTRY.is_file()


def is_shadow_enabled() -> bool:
    if started_by_compositor(SHADOW_MARK) is not None:
        return True
    entry = shadow_entry()
    return entry.is_file() and _runs_here(entry)


def enable() -> None:
    path = user_entry()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(entry_text(not_show_in=sorted(compositor_lines())))


def enable_shadow(tree: str = "") -> None:
    """Start the shadow at login; with `tree`, that test build."""
    path = shadow_entry()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(shadow_entry_text(tree, sorted(compositor_lines(SHADOW_MARK))))


def turn_on() -> Path | None:
    """Start the listener at login, and return the config whose line
    starts it in this desktop's session, if one does. The entry is
    written beside such a line too, skipping the desktops whose configs
    start it, so a session whose XDG_CURRENT_DESKTOP names its desktop
    starts one: deciding by the running desktop instead wrote a second
    start where the variable named another desktop, and took away the
    entry another desktop needed (#61). A session whose variable names
    another desktop (set for portals in the user manager, say) still
    runs both."""
    enable()
    return started_by_compositor()


def refresh() -> None:
    """Bring each entry's `NotShowIn` up to the lines in the configs,
    leaving the rest of it as written: a line added after the entry (by
    `make hypr`, or by hand for sway and niri) would otherwise start a
    second listener beside it."""
    for entry, mark in ((user_entry(), MARK), (shadow_entry(), SHADOW_MARK)):
        try:
            text = entry.read_text()
        except OSError:
            continue
        if _hidden(entry):
            continue
        kept = [line for line in text.splitlines() if line.partition("=")[0].strip() != "NotShowIn"]
        fresh = "\n".join(kept + _not_show_in(sorted(compositor_lines(mark)))) + "\n"
        if fresh != text:
            entry.write_text(fresh)


def turn_on_shadow(tree: str = "") -> Path | None:
    """`turn_on` for the shadow listener; `tree` as for `enable_shadow`."""
    enable_shadow(tree)
    return started_by_compositor(SHADOW_MARK)


def _no_entry() -> None:
    path = user_entry()
    if SYSTEM_ENTRY.is_file():
        # An older package installed one for everyone; only a user entry marked
        # Hidden can switch that off without root.
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(entry_text(hidden=True))
    else:
        path.unlink(missing_ok=True)


def disable() -> None:
    """Start nothing at login: the listener, and the shadow beside it."""
    _no_entry()
    disable_shadow()


def disable_shadow() -> None:
    shadow_entry().unlink(missing_ok=True)


def session_reads_autostart() -> bool:
    """Will this session actually run the entry? False means "not sure".

    Compositors like Hyprland and sway ignore autostart entries unless they were
    started through systemd (uwsm, for one), which runs them via this target.
    """
    try:
        active = subprocess.run(
            ["systemctl", "--user", "is-active", "xdg-desktop-autostart.target"],
            capture_output=True, text=True, timeout=2, check=False,
        ).stdout.strip() == "active"
    except (OSError, subprocess.SubprocessError):
        active = False
    if active:
        return True
    desktops = os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")
    return any(d in READS_AUTOSTART for d in desktops)
