"""The displayed version and the versions the packages carry. A candidate
shows as 1.2.0-rc.1, while the wheel, the Arch package and the Mac bundle
all use 1.2.0rc1, which sorts after 1.1.1 and before 1.2.0."""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
import unittest
from pathlib import Path

import ftptus

REPO = Path(__file__).resolve().parents[2]


def load_mac_builder():
    spec = importlib.util.spec_from_file_location(
        "ftptus_macos_build", REPO / "packaging" / "macos" / "build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BundleVersionTest(unittest.TestCase):
    def setUp(self):
        self.bundle_version = load_mac_builder().bundle_version

    def test_stable_versions_are_unchanged(self):
        self.assertEqual(self.bundle_version("1.1.1"), "1.1.1")
        self.assertEqual(self.bundle_version("1.2.0"), "1.2.0")

    def test_candidates_lose_the_dash(self):
        self.assertEqual(self.bundle_version("1.2.0-rc.1"), "1.2.0rc1")
        self.assertEqual(self.bundle_version("1.2.0-rc.2"), "1.2.0rc2")
        self.assertEqual(self.bundle_version("2.0.0-b.3"), "2.0.0b3")

    def test_other_forms_are_refused(self):
        for bad in ("", "1.2.0-dev", "1.2.0 rc1", "v1.2.0", "1.2.0-rc.1\n"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.bundle_version(bad)

    def test_matches_the_wheel(self):
        try:
            from packaging.version import Version
        except ImportError:
            self.skipTest("the packaging module isn't installed")
        for shown in ("1.1.1", "1.2.0-rc.1", ftptus.__version__):
            with self.subTest(shown=shown):
                self.assertEqual(self.bundle_version(shown), str(Version(shown)))


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class ArchVersionTest(unittest.TestCase):
    def test_build_script_matches_the_bundle(self):
        script = REPO / "packaging" / "arch" / "build.sh"
        result = subprocess.run(["bash", str(script), "--version"], capture_output=True,
                                text=True, check=True, timeout=30)
        self.assertEqual(result.stdout.strip(),
                         load_mac_builder().bundle_version(ftptus.__version__))

    def test_build_script_refuses_unknown_options(self):
        script = REPO / "packaging" / "arch" / "build.sh"
        result = subprocess.run(["bash", str(script), "--versoin"], capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage", result.stderr)


if __name__ == "__main__":
    unittest.main()
