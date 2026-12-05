"""The previews and tests/smoke_gui.py never use or delete the caller's FTPTUS_HOME.

FTPTUS_HOME may point at a portable copy's real settings and transfers list.
The preview harness must make its own temporary sandbox regardless, and
remove only that one when the run ends.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PREVIEWS = REPO / "tests" / "previews"


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "needs PySide6")
class HarnessSandbox(unittest.TestCase):
    def test_caller_ftptus_home_is_ignored_and_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            portable = Path(tmp) / "portable"
            portable.mkdir()
            marker = portable / "settings.json"
            marker.write_text("{}")
            env = {**os.environ, "FTPTUS_HOME": str(portable),
                   "PREVIEW_OUT": str(Path(tmp) / "out")}
            code = ("import os, _harness; "
                    "print(_harness.SANDBOX); print(os.environ['FTPTUS_HOME'])")
            result = subprocess.run([sys.executable, "-c", code], cwd=PREVIEWS,
                                    env=env, capture_output=True, text=True,
                                    timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)
            sandbox, env_home = result.stdout.split()[-2:]
            self.assertEqual(sandbox, env_home)
            self.assertNotEqual(Path(sandbox), portable)
            self.assertFalse(Path(sandbox).is_relative_to(portable))
            self.assertFalse(Path(sandbox).exists(), "sandbox left behind")
            self.assertTrue(marker.is_file(), "the caller's FTPTUS_HOME was touched")
            self.assertEqual(sorted(p.name for p in portable.iterdir()),
                             ["settings.json"])


class SmokeTestSandbox(unittest.TestCase):
    def test_smoke_gui_never_deletes_ftptus_home(self):
        source = (REPO / "tests" / "smoke_gui.py").read_text()
        self.assertNotIn('rmtree(os.environ["FTPTUS_HOME"]', source)
        self.assertNotIn("rmtree(os.environ['FTPTUS_HOME']", source)
        self.assertIn("import _harness", source)


if __name__ == "__main__":
    unittest.main()
