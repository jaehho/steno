"""A test run leaves the NVIDIA GPU alone (gotcha #50).

tests/__init__ sets what keeps it so. Without it, the first test that opens
a meeting with audio makes GStreamer load every installed plugin, nvcodec
and vulkan among them, whenever its registry is missing.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path

from tests import GST_REGISTRY

ROOT = Path(__file__).resolve().parent.parent

PLUGIN_PATHS = ("GST_PLUGIN_SYSTEM_PATH_1_0", "GST_PLUGIN_PATH_1_0")
GUARDED = (*PLUGIN_PATHS, "GST_REGISTRY_1_0", "CUDA_VISIBLE_DEVICES")


class TestTheGpuStaysAsleep(unittest.TestCase):
    def assert_guarded(self, environment: Mapping[str, str]) -> None:
        """`environment` holds what tests/__init__ sets: no plugin path, a
        registry that cannot exist, and no CUDA device."""
        for name in PLUGIN_PATHS:
            self.assertEqual(environment.get(name), "", name)
        self.assertEqual(environment.get("GST_REGISTRY_1_0"), GST_REGISTRY)
        self.assertFalse(Path(GST_REGISTRY).parent.exists(), GST_REGISTRY)
        self.assertEqual(environment.get("CUDA_VISIBLE_DEVICES"), "")

    def test_importing_the_tests_overrides_the_callers_environment(self):
        """A shell that points GStreamer at the real plugins and registry,
        and shows CUDA a device, loses all of it on `import tests`."""
        with tempfile.TemporaryDirectory() as tmp:
            users_registry = Path(tmp) / "registry.x86_64.bin"
            users_registry.write_bytes(b"")
            env = {
                **os.environ,
                "GST_PLUGIN_SYSTEM_PATH_1_0": "/usr/lib/gstreamer-1.0",
                "GST_PLUGIN_PATH_1_0": "/usr/lib/gstreamer-1.0",
                "GST_REGISTRY_1_0": str(users_registry),
                "CUDA_VISIBLE_DEVICES": "0",
            }
            done = subprocess.run(
                [sys.executable, "-c",
                 "import json, os, sys, tests; "
                 "print(json.dumps({k: os.environ.get(k) for k in sys.argv[1:]}))",
                 *GUARDED],
                cwd=ROOT, env=env, capture_output=True, text=True,
                timeout=60, check=False,
            )
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        self.assert_guarded(json.loads(done.stdout))

    def test_gstreamer_starts_with_no_plugin_from_disk(self):
        """Started as the player starts it, GStreamer has only what is built
        in. The guard is checked first, so a broken one fails here instead
        of scanning the plugins or rewriting the user's registry."""
        self.assert_guarded(os.environ)
        try:
            import gi  # noqa: PLC0415 - only this test needs GStreamer
            gi.require_version("Gst", "1.0")
            from gi.repository import Gst  # noqa: PLC0415
        except (ImportError, ValueError):
            self.skipTest("no GStreamer introspection data")
        Gst.init(None)
        from_disk = [
            plugin.get_filename()
            for plugin in Gst.Registry.get().get_plugin_list()
            if plugin.get_filename()
        ]
        self.assertEqual(from_disk, [])


if __name__ == "__main__":
    unittest.main()
