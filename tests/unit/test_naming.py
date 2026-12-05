"""naming.free_name: the "Keep both" name, 'Name (2).ext' / 'Folder (2)'."""
from __future__ import annotations

import unittest

from ftptus.naming import NAME_MAX, free_name


class FreeNameTest(unittest.TestCase):
    def test_a_free_name_stays(self):
        self.assertEqual(free_name("free.mkv", False, set()), "free.mkv")
        self.assertEqual(free_name("free.mkv", False, {"other.mkv"}), "free.mkv")

    def test_the_first_free_number_is_used(self):
        self.assertEqual(free_name("a.mkv", False, {"a.mkv"}), "a (2).mkv")
        self.assertEqual(free_name("a.mkv", False, {"a.mkv", "a (2).mkv"}), "a (3).mkv")
        self.assertEqual(free_name("a.mkv", False, {"a.mkv", "a (3).mkv"}), "a (2).mkv")

    def test_only_the_last_extension_moves(self):
        self.assertEqual(free_name("archive.tar.gz", False, {"archive.tar.gz"}), "archive.tar (2).gz")

    def test_folders_keep_their_dots(self):
        self.assertEqual(free_name("Show.S01", True, {"Show.S01"}), "Show.S01 (2)")

    def test_hidden_names_have_no_extension(self):
        self.assertEqual(free_name(".hidden", False, {".hidden"}), ".hidden (2)")
        self.assertEqual(free_name(".config.json", False, {".config.json"}), ".config (2).json")

    def test_a_long_extension_is_part_of_the_name(self):
        name = "notes.this-is-not-an-extension"
        self.assertEqual(free_name(name, False, {name}), name + " (2)")

    def test_a_name_without_extension(self):
        self.assertEqual(free_name("README", False, {"README"}), "README (2)")

    def test_long_names_are_shortened_to_fit_255_bytes(self):
        long = "x" * 251 + ".mkv"
        got = free_name(long, False, {long})
        self.assertLessEqual(len(got.encode()), NAME_MAX)
        self.assertTrue(got.endswith(" (2).mkv"))

    def test_shortening_never_cuts_a_character_in_half(self):
        long = "日本" * 60 + ".mkv"                    # 3 bytes a character
        got = free_name(long, False, {long})
        self.assertLessEqual(len(got.encode()), NAME_MAX)
        got.encode("utf-8")                           # still valid text
        self.assertTrue(got.endswith(" (2).mkv"))
        self.assertTrue(got.startswith("日本"))

    def test_taken_may_be_a_function(self):
        taken = {"a.mkv", "a (2).mkv"}
        self.assertEqual(free_name("a.mkv", False, taken.__contains__), "a (3).mkv")
        self.assertEqual(free_name("a.mkv", False, lambda n: n.lower() in {"a.mkv"}), "a (2).mkv")

    def test_any_collection_works(self):
        self.assertEqual(free_name("a.mkv", False, ["a.mkv"]), "a (2).mkv")
        self.assertEqual(free_name("a.mkv", False, frozenset({"a.mkv"})), "a (2).mkv")
        self.assertEqual(free_name("a.mkv", False, {"a.mkv": 1}), "a (2).mkv")


if __name__ == "__main__":
    unittest.main()
