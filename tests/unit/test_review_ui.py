"""Regression tests for the window: _review_ui_cases.py in its own process
(it needs a QApplication), and names two downloads would share on a drive
that ignores case or accents."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from ftptus.naming import fold_key
from ftptus.ui import main_window as mw
from tests.unit import REPO


class WindowInItsOwnProcess(unittest.TestCase):
    def test_window_cases(self):
        done = subprocess.run([sys.executable, "-m", "unittest", "tests.unit._review_ui_cases"],
                              cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, errors="replace", timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout[-8000:])


class NamesTheDriveTakesForOne(unittest.TestCase):
    def names(self, folding, *wanted, is_dir=False) -> tuple[list[str], int]:
        """What `wanted` are saved as, one after the other, and how often the
        drive was asked."""
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(mw, "name_folding", return_value=folding) as asked:
            taken = mw._TakenNames(folder)
            got = []
            for name in wanted:
                got.append(mw.free_local_name(folder, name, is_dir, taken))
                taken.add(got[-1])
            return got, asked.call_count

    def test_a_drive_that_ignores_case_and_accents(self):
        self.assertEqual(self.names(fold_key, "Movie.mkv", "movie.mkv", "MOVIE.mkv"),
                         (["Movie.mkv", "movie (2).mkv", "MOVIE (3).mkv"], 1))
        nfc, nfd = "Caf\u00e9.mkv", "Cafe\u0301.mkv"
        self.assertEqual(self.names(fold_key, nfc, nfd)[0], [nfc, "Cafe\u0301 (2).mkv"])
        self.assertEqual(self.names(fold_key, "Show", "show", is_dir=True)[0], ["Show", "show (2)"])

    def test_only_what_the_drive_ignores(self):
        def case_only(name):
            return fold_key(name, normalisation=False)
        self.assertEqual(self.names(case_only, "Caf\u00e9", "Cafe\u0301", "CAF\u00c9")[0],
                         ["Caf\u00e9", "Cafe\u0301", "CAF\u00c9 (2)"])

    def test_a_drive_that_tells_them_apart(self):
        wanted = ["Movie.mkv", "movie.mkv", "Caf\u00e9", "Cafe\u0301"]
        self.assertEqual(self.names(None, *wanted), (wanted, 1))

    def test_the_drive_is_not_asked_without_a_reason(self):
        self.assertEqual(self.names(fold_key, "a.mkv", "b.mkv", "c.mkv")[1], 0)

    def test_a_plain_set_of_names(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(mw, "name_folding", return_value=fold_key):
            self.assertEqual(mw.free_local_name(folder, "movie.mkv", False, {"Movie.mkv"}),
                             "movie (2).mkv")


if __name__ == "__main__":
    unittest.main()
