"""Headless tests.

Nothing here opens audio, reaches the network, needs a display, or talks to the
user's task app — the engine is deliberately separable from both the GUI and the
services it calls, and these exist to keep it that way.
"""
import atexit
import os
import shutil
import tempfile
from unittest import mock

# Every temporary file of a run, and of the programs it starts, goes in one
# folder of its own, removed when the run ends, as pytest's base temp is:
# some 140 places make a folder and leave it, about 270 a run (gotcha #55).
RUN_TMP = tempfile.mkdtemp(prefix="steno-tests-")
os.environ["TMPDIR"] = tempfile.tempdir = RUN_TMP
atexit.register(shutil.rmtree, RUN_TMP, ignore_errors=True)

# Set before anything imports steno, so nothing in it can start GStreamer
# first. A meeting page with audio asks GStreamer whether it can play
# (gui/player.py), and GStreamer that finds no registry at its path loads
# every installed plugin to build one, whatever GST_REGISTRY_UPDATE says;
# nvcodec initialises CUDA and vulkan asks the NVIDIA driver for its
# devices as they load (gotcha #50, dotfiles#102). No test plays audio,
# so GStreamer gets no plugin paths, as in GStreamer's own test suites, and
# a registry path that never exists: an empty scan of the user's registry
# would rewrite it with no plugins. CUDA stays hidden from anything else.
GST_REGISTRY = "/nonexistent/steno-tests/gstreamer-registry.bin"
os.environ["GST_PLUGIN_SYSTEM_PATH_1_0"] = ""
os.environ["GST_PLUGIN_PATH_1_0"] = ""
os.environ["GST_REGISTRY_1_0"] = GST_REGISTRY
os.environ["CUDA_VISIBLE_DEVICES"] = ""

from steno import asstlink  # noqa: E402 - the environment above comes first

# Second layer, below the patch: the session bus asst talks to. Even if a
# run loads the test modules without this package (gotcha #13 recurred that
# way), `asst` cannot reach the user's asstd; it fails to connect and exits.
os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent/steno-tests"

# asst's launcher forks a background cargo build when its checkout moved,
# and that child holds the pipes of any test that captures asst's output
# until the build ends (a 15 s timeout in TestSuiteIsolation). The flag is
# the launcher's own switch for callers that only read.
os.environ["ASST_NO_REBUILD"] = "1"

# The default provider runs the real `claude` on the user's subscription.
# Tests reach model hosts only through a mock transport, so they run on an
# HTTP provider; the tests of `claude -p` put a fake `claude` on PATH.
os.environ["STENO_PROVIDER"] = "openrouter"

# The real `available`, for the test of the STENO_NO_ASST switch itself.
real_available = asstlink.available

# A test run must never file tasks into the real inbox. Tests that mean to
# exercise the asst handshake re-enable asstlink under mock; the default is off.
mock.patch.object(asstlink, "available", lambda: False).start()
