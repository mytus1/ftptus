"""The window's layout settings: Show / Hide folders, and whether the person
moved the splitters themselves (until they do, the window shares itself by
need, whatever an older version saved).

Each test writes its own settings.json in a temporary folder; nothing
outside it is read or written.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ftptus import config
from ftptus.config import Settings


class LayoutSettings(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "settings.json"
        patcher = mock.patch.object(config, "SETTINGS_FILE", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def load(self, data) -> Settings:
        self.file.write_text(json.dumps(data), encoding="utf-8")
        return Settings.load()

    def test_defaults(self):
        s = Settings()
        self.assertTrue(s.show_server_tree)
        self.assertFalse(s.pane_split_moved)
        self.assertFalse(s.splitter_moved)

    def test_an_older_file_keeps_its_split_but_not_as_a_choice(self):
        # 1.3.0 saved the splits on every quit, moved or not.
        s = self.load({"pane_split": "AAAA", "splitter_state": "BBBB"})
        self.assertEqual((s.pane_split, s.splitter_state), ("AAAA", "BBBB"))
        self.assertFalse(s.pane_split_moved)
        self.assertFalse(s.splitter_moved)
        self.assertTrue(s.show_server_tree)

    def test_choices_round_trip(self):
        s = Settings()
        s.show_server_tree, s.pane_split_moved, s.splitter_moved = False, True, True
        s.save()
        back = Settings.load()
        self.assertEqual((back.show_server_tree, back.pane_split_moved, back.splitter_moved),
                         (False, True, True))

    def test_wrong_types_fall_back_to_the_defaults(self):
        for name in ("show_server_tree", "pane_split_moved", "splitter_moved"):
            for value in (None, 1, "yes", [True]):
                with self.subTest(name=name, value=value), self.assertLogs(config.log, "WARNING"):
                    s = self.load({name: value})
                    self.assertEqual(getattr(s, name), getattr(Settings(), name))


if __name__ == "__main__":
    unittest.main()
