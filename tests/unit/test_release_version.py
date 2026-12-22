"""The displayed version and the versions the packages carry. A candidate
shows as 1.2.0-rc.1, while the wheel, the Arch package and the Mac bundle
all use 1.2.0rc1, which sorts after 1.1.1 and before 1.2.0."""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ftptus

REPO = Path(__file__).resolve().parents[2]


def load_mac_builder():
    spec = importlib.util.spec_from_file_location(
        "ftptus_macos_build", REPO / "packaging" / "macos" / "build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# (as displayed, as packaged); the wheel's own spelling is the packaged one.
GOOD = (("1.1.1", "1.1.1"), ("1.2.0", "1.2.0"), ("2", "2"), ("10.20.30", "10.20.30"),
        ("1.2.0-rc.1", "1.2.0rc1"), ("1.2.0-rc.12", "1.2.0rc12"), ("1.2.0-rc.0", "1.2.0rc0"),
        ("2.0.0-b.3", "2.0.0b3"), ("2.0.0-a.1", "2.0.0a1"))
BAD = ("", "1.2.0rc1", "1.2.0-rc1", "1.2.0-rc", "1.2.0-rc.", "1.2.0-rc.01", "1.02.0",
       "1.2.0-dev", "1.2.0-dev.1", "1.2.0-RC.1", "1.2.0 rc1", "v1.2.0", "1..2", "1.2.", ".1",
       "1.2.0-rc.1-rc.2", "1.2.0-rc.1.1", "1.2.0-rc.1 ", "1.2.0+1", "1.2.٣", "1.2.0;id")


class BundleVersionTest(unittest.TestCase):
    def setUp(self):
        self.bundle_version = load_mac_builder().bundle_version

    def test_table(self):
        for shown, packaged in GOOD:
            with self.subTest(shown=shown):
                self.assertEqual(self.bundle_version(shown), packaged)
        for bad in (*BAD, "1.2.0-rc.1\n"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.bundle_version(bad)

    def test_matches_the_wheel(self):
        try:
            from packaging.version import Version
        except ImportError:
            self.skipTest("the packaging module isn't installed")
        for shown in (ftptus.__version__, *(shown for shown, _ in GOOD)):
            with self.subTest(shown=shown):
                self.assertEqual(self.bundle_version(shown), str(Version(shown)))

    def test_checked_before_any_work(self):
        builder = load_mac_builder()
        with mock.patch.object(builder, "committed_version", return_value="1.2.0rc1"), \
                mock.patch.object(builder, "load_pins") as pins, \
                mock.patch.object(sys, "argv", ["build.py"]), \
                self.assertRaises(SystemExit) as stopped:
            builder.main()
        self.assertIn("1.2.0rc1", str(stopped.exception))
        pins.assert_not_called()


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class ArchVersionTest(unittest.TestCase):
    script = REPO / "packaging" / "arch" / "build.sh"

    def run_script(self, script: Path, option: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(script), option], capture_output=True,
                              text=True, timeout=30)

    def test_build_script_matches_the_bundle(self):
        result = self.run_script(self.script, "--version")
        self.assertEqual((result.returncode, result.stdout.strip()),
                         (0, load_mac_builder().bundle_version(ftptus.__version__)))

    def test_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "packaging" / "arch" / "build.sh"
            script.parent.mkdir(parents=True)
            shutil.copyfile(self.script, script)
            init = Path(tmp) / "ftptus" / "__init__.py"
            init.parent.mkdir()
            for shown, packaged in (*GOOD, *((bad, None) for bad in BAD)):
                with self.subTest(shown=shown):
                    init.write_text(f'__version__ = "{shown}"\n', encoding="utf-8")
                    result = self.run_script(script, "--version")
                    self.assertEqual(result.stdout.strip(), packaged or "")
                    self.assertEqual(result.returncode, 1 if packaged is None else 0)

    def test_build_script_refuses_unknown_options(self):
        result = self.run_script(self.script, "--versoin")
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage", result.stderr)


if __name__ == "__main__":
    unittest.main()
