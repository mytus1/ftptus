"""The start-up dependency check.  Whether each dependency is installed is
faked, so the result never depends on what the build machine has."""
from __future__ import annotations

import contextlib
import io
import sys
import types
import unittest
from unittest import mock

import ftptus.__main__ as app_main
from tests.unit import linux_only


def check_with(*, lftp: bool = True, ssh: bool = True, pyside6: bool = True,
               asyncssh: bool = True):
    """Run _check_dependencies() with each dependency present or absent."""
    modules = {
        # A module object makes `import X` succeed; None makes it raise ImportError.
        "PySide6": types.ModuleType("PySide6") if pyside6 else None,
        "asyncssh": types.ModuleType("asyncssh") if asyncssh else None,
    }
    present = {"lftp": lftp, "ssh": ssh}
    which = mock.Mock(side_effect=lambda name: f"/usr/bin/{name}" if present.get(name) else None)
    with mock.patch.dict(sys.modules, modules), \
            mock.patch.object(app_main.shutil, "which", which):
        missing = app_main._check_dependencies()
    which.assert_has_calls([mock.call("lftp"), mock.call("ssh")], any_order=True)
    return missing


def packages(missing) -> list[str]:
    return [pkg for _what, pkg in missing]


class DependencyCheckTest(unittest.TestCase):
    def test_nothing_is_reported_when_everything_is_installed(self):
        self.assertEqual(check_with(), [])

    def test_missing_lftp_is_reported_with_its_pacman_package(self):
        self.assertEqual(packages(check_with(lftp=False)), ["lftp"])

    def test_missing_ssh_is_reported_as_openssh(self):
        # lftp runs `ssh` for every connection; lftp itself doesn't pull it in.
        self.assertEqual(packages(check_with(ssh=False)), ["openssh"])

    def test_missing_asyncssh_is_reported_with_its_pacman_package(self):
        self.assertEqual(packages(check_with(asyncssh=False)), ["python-asyncssh"])

    def test_missing_pyside6_is_reported_with_its_pacman_package(self):
        self.assertEqual(packages(check_with(pyside6=False)), ["pyside6"])

    def test_everything_missing_is_reported_together(self):
        missing = check_with(lftp=False, ssh=False, pyside6=False, asyncssh=False)
        self.assertEqual(packages(missing), ["pyside6", "python-asyncssh", "lftp", "openssh"])


class MainWithMissingDependencyTest(unittest.TestCase):
    def setUp(self):
        missing = [("lftp (the transfer engine)", "lftp"),
                   ("asyncssh (SFTP browsing)", "python-asyncssh")]
        self.enterContext(mock.patch.object(app_main, "_check_dependencies", return_value=missing))
        self.enterContext(mock.patch.object(app_main.logging, "basicConfig"))
        self.make_application = self.enterContext(
            mock.patch.object(app_main, "make_application"))
        self.stderr = io.StringIO()
        with contextlib.redirect_stderr(self.stderr):
            self.code = app_main.main([])

    def test_exits_with_status_1(self):
        self.assertEqual(self.code, 1)

    @linux_only
    def test_tells_the_user_what_is_missing_and_the_pacman_command(self):
        text = self.stderr.getvalue()
        self.assertIn("lftp (the transfer engine)", text)
        self.assertIn("asyncssh (SFTP browsing)", text)
        self.assertIn("sudo pacman -S lftp python-asyncssh", text)

    def test_never_starts_the_gui(self):
        self.make_application.assert_not_called()


class MissingTextTest(unittest.TestCase):
    """The advice for each system, whichever system the tests run on."""

    MISSING = [("PySide6 (Qt 6 for Python)", "pyside6"),
               ("asyncssh (browsing the server)", "python-asyncssh"),
               ("lftp (the transfer engine)", "lftp")]

    def test_linux_names_the_pacman_packages(self):
        text = app_main._missing_text(self.MISSING, "linux")
        self.assertIn("sudo pacman -S pyside6 python-asyncssh lftp", text)
        self.assertNotIn("brew", text)

    def test_macos_uses_homebrew_for_lftp_and_pip_for_python_packages(self):
        text = app_main._missing_text(self.MISSING, "darwin")
        self.assertIn("lftp (the transfer engine)", text)
        self.assertIn("  brew install lftp ", text)
        self.assertIn("  python3 -m pip install PySide6 asyncssh\n", text)
        self.assertNotIn("pacman", text)
        self.assertNotIn("python-asyncssh", text)

    def test_macos_without_anything_from_homebrew(self):
        text = app_main._missing_text([("asyncssh (browsing the server)", "python-asyncssh")],
                                      "darwin")
        self.assertNotIn("brew", text)
        self.assertIn("python3 -m pip install asyncssh", text)

    def test_every_package_has_a_macos_name(self):
        missing = check_with(lftp=False, ssh=False, pyside6=False, asyncssh=False)
        for _what, pkg in missing:
            self.assertIn(pkg, app_main._MACOS_PACKAGES)


if __name__ == "__main__":
    unittest.main()
