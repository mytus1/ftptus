"""The two-pane window's pure helpers: reading server items dropped on "This
computer" (untrusted bytes), free names for downloads, names and paths made
fit for a sentence, and platform words.  No window is built."""
from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

from ftptus.ui import conflict_dialog as cd
from ftptus.ui import main_window as mw
from tests.unit import linux_only


def payload(*items) -> bytes:
    return json.dumps(list(items)).encode()


def item(name="a.mkv", path="/srv/files/a.mkv", is_dir=False, size=5):
    return {"name": name, "path": path, "is_dir": is_dir, "size": size}


class DroppedServerItems(unittest.TestCase):
    def test_a_good_drop(self):
        got = mw.parse_remote_entries(payload(item(), item("Show", "/srv/files/Show", True, 0)))
        self.assertEqual([(e.name, e.path, e.is_dir, e.size) for e in got],
                         [("a.mkv", "/srv/files/a.mkv", False, 5),
                          ("Show", "/srv/files/Show", True, 0)])

    def test_not_a_list_of_items(self):
        for bad in (b"", b"not json", b"\xff\xfe", payload(), json.dumps({"a": 1}).encode(),
                    json.dumps("text").encode(), b"x" * (mw.DROP_MAX_BYTES + 1), None, "str"):
            with self.subTest(bad=bad[:20] if isinstance(bad, (bytes, str)) else bad):
                with self.assertRaises(ValueError):
                    mw.parse_remote_entries(bad)

    def test_unsafe_or_inconsistent_items_are_left_out(self):
        bad = [
            item("..", "/srv/.."),
            item("x", "relative/x"),
            item("y", "/srv/z"),                         # name isn't the path's last part
            item("a\nb", "/srv/a\nb"),
            item("rlo‮gpj.exe", "/srv/rlo‮gpj.exe"),
            item("c", "/srv/../etc/c"),
            item("d", "/srv//d"),
            item("/", "/"),
            {"name": "e", "path": "/srv/e", "is_dir": "yes"},
            {"name": 1, "path": "/srv/1", "is_dir": False},
            "not a dict",
        ]
        with self.assertRaises(ValueError):
            mw.parse_remote_entries(payload(*bad))
        got = mw.parse_remote_entries(payload(*bad, item()))
        self.assertEqual([e.path for e in got], ["/srv/files/a.mkv"])

    def test_bad_metadata_never_reaches_size_formatting(self):
        self.assertEqual(mw.parse_remote_entries(payload(item(size=10**400)))[0].size, 0)
        with self.assertRaises(ValueError):
            mw.parse_remote_entries(b"[" * 5000 + b"]" * 5000)

    def test_odd_sizes_and_repeats(self):
        got = mw.parse_remote_entries(payload(item(size=-3), item(size=True), item(size="9")))
        self.assertEqual([(e.path, e.size) for e in got], [("/srv/files/a.mkv", 0)])

    def test_trailing_slash_is_fine(self):
        got = mw.parse_remote_entries(payload(item("Show", "/srv/Show/", True, 0)))
        self.assertEqual(got[0].path, "/srv/Show")

    def test_too_many_items_are_cut(self):
        many = [item(f"f{i}", f"/srv/f{i}") for i in range(mw.DROP_MAX_ENTRIES + 50)]
        self.assertEqual(len(mw.parse_remote_entries(payload(*many))), mw.DROP_MAX_ENTRIES)


class FreeLocalNames(unittest.TestCase):
    def test_free_names(self):
        none = lambda _p: False          # noqa: E731 - nothing on disk
        self.assertEqual(mw.free_local_name("/d", "a.mkv", False, {"a.mkv"}, none), "a (2).mkv")
        self.assertEqual(mw.free_local_name("/d", "Show.S01", True, {"Show.S01"}, none),
                         "Show.S01 (2)")
        self.assertEqual(mw.free_local_name("/d", "free.mkv", False, set(), none), "free.mkv")

    def test_what_is_on_disk_counts(self):
        on_disk = {"/d/a.mkv", "/d/a (2).mkv"}
        self.assertEqual(mw.free_local_name("/d", "a.mkv", False, set(), on_disk.__contains__),
                         "a (3).mkv")


class Paths(unittest.TestCase):
    def test_norm_remote(self):
        self.assertEqual(mw._norm_remote("/a/b/"), "/a/b")
        self.assertEqual(mw._norm_remote("//a//b"), "/a/b")
        self.assertEqual(mw._norm_remote("/"), "/")
        self.assertEqual(mw._norm_remote("a/b"), "")
        self.assertEqual(mw._norm_remote(""), "")
        self.assertEqual(mw._norm_remote(None), "")

    def test_ancestors(self):
        self.assertEqual(mw._ancestors("/a/b"), ["/a/b", "/a", "/"])
        self.assertEqual(mw._ancestors("/"), ["/"])


class Words(unittest.TestCase):
    def test_shown(self):
        self.assertEqual(cd.shown("a\nb‮c"), "a�b�c")
        long = "x" * 200 + ".mkv"
        out = cd.shown(long, 40)
        self.assertEqual(len(out), 40)
        self.assertTrue(out.startswith("x") and out.endswith(".mkv") and "…" in out)
        self.assertEqual(mw._shown_name("a\tb"), "a�b")

    @unittest.skipUnless(sys.platform == "darwin", "macOS wording")
    def test_password_store_on_macos_is_the_keychain(self):
        self.assertEqual(mw.password_store_name(), "the Keychain")

    @linux_only
    def test_password_store_is_named_only_where_it_is_kwallet(self):
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}, clear=False):
            os.environ.pop("KDE_FULL_SESSION", None)
            self.assertEqual(mw.password_store_name(), "the password store")
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"}, clear=False):
            self.assertEqual(mw.password_store_name(), "KWallet")
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}, clear=False):
            os.environ.pop("KDE_FULL_SESSION", None)
            self.assertFalse(mw.is_kde())


class RenamedDownloads(unittest.TestCase):
    """The notice for downloads saved under a new name on this computer."""

    def test_one_name_already_in_the_folder(self):
        self.assertEqual(mw.renamed_notes([("Movie.mkv", "Movie (2).mkv")], [],
                                          "/home/user/Downloads"),
                         ["“Movie.mkv” is already in Downloads, so it will be saved as "
                          "“Movie (2).mkv”."])

    def test_several_are_summed_up(self):
        got = mw.renamed_notes([("Movie.mkv", "Movie (2).mkv"), ("a", "a (2)"), ("b", "b (2)")],
                               [], "/home/user/Downloads/")
        self.assertEqual(got, ["3 items are already in Downloads, so they get new names like "
                               "“Movie (2).mkv”."])

    def test_a_name_another_download_will_use(self):
        self.assertEqual(mw.renamed_notes([], [("Same.mkv", "Same (2).mkv")], "/d/Films"),
                         ["Another download is already called “Same.mkv”, so this one will be "
                          "saved as “Same (2).mkv”."])
        self.assertIn("2 items get new names", mw.renamed_notes(
            [], [("a", "a (2)"), ("b", "b (2)")], "/d/Films")[0])

    def test_nothing_renamed_says_nothing(self):
        self.assertEqual(mw.renamed_notes([], [], "/d"), [])

    def test_hostile_names_are_made_safe(self):
        note = mw.renamed_notes([("a\nb‮.mkv", "a\nb‮ (2).mkv")], [], "/srv/x\ty")[0]
        self.assertNotIn("\n", note)
        self.assertNotIn("‮", note)
        self.assertNotIn("\t", note)


class ConnectionDetailsProblems(unittest.TestCase):
    """Which failed connections open the connection details straight away."""

    def test_problems_fixed_in_the_connection_details(self):
        for message in ("[Errno -2] Name or service not known", "Connection refused",
                        "[Errno 111] Connect call failed", "Could not resolve host: x",
                        "The port in Settings isn't valid: 'x'",
                        "Couldn't open the start folder /srv/x", "The home folder isn't there",
                        "[SSL: WRONG_VERSION_NUMBER] wrong version number",
                        "550 SSL/TLS required on the control channel", "530 Login incorrect."):
            with self.subTest(message=message):
                self.assertTrue(mw.is_details_problem("other", message))

    def test_problems_that_are_not(self):
        for kind, message in (("auth", "Permission denied"), ("cert", "self-signed"),
                              ("hostkey", "changed"), ("other", "421 Too many connections"),
                              ("other", "certificate verify failed (timed out?)"),
                              ("other", "SFTP subsystem failed"), ("other", ""),
                              ("other", "[Errno 101] Network is unreachable"),
                              ("other", "timed out"),
                              ("other", "Temporary failure in name resolution"),
                              ("other", None)):
            with self.subTest(kind=kind, message=message):
                self.assertFalse(mw.is_details_problem(kind, message))


class ColumnSharing(unittest.TestCase):
    """How both file lists share their width (browser.plan_columns): names
    first, then short dates, then no dates; Name never below its minimum."""

    W = None

    @classmethod
    def setUpClass(cls):
        from ftptus.ui import browser
        cls.B = browser
        cls.W = browser.ColumnWidths(size=102, size_short=83, date=125, date_short=100, gutter=82)

    def test_room_for_every_name_keeps_everything(self):
        p = self.B.plan_columns(1400, 500, self.W)
        self.assertFalse(p.compact)
        self.assertEqual((p.size, p.date, p.open), (102, 125, self.B._OPEN_W))
        self.assertEqual(p.name + p.size + p.date + p.open, 1400)

    def test_names_short_of_room_get_short_dates_first(self):
        p = self.B.plan_columns(700, 507, self.W)
        self.assertTrue(p.compact)
        self.assertFalse(p.date_hidden)
        self.assertEqual((p.size, p.date, p.open), (83, 100, self.B._OPEN_NARROW))
        self.assertEqual(p.name, 700 - 83 - 100 - self.B._OPEN_NARROW)

    def test_then_modified_steps_aside(self):
        p = self.B.plan_columns(420, 507, self.W)
        self.assertTrue(p.date_hidden)
        self.assertEqual(p.date, 0)
        self.assertEqual(p.name, 420 - 83 - self.B._OPEN_NARROW)

    def test_short_names_keep_their_dates_in_a_narrow_list(self):
        p = self.B.plan_columns(420, 150, self.W)
        self.assertFalse(p.date_hidden)

    def test_name_has_a_minimum(self):
        self.assertEqual(self.B.plan_columns(100, 600, self.W).name, self.B._NAME_MIN)

    def test_wider_never_shows_less(self):
        """A wider list gives Name more room, or brings Modified (or the
        dates' times) back, never neither; and whatever comes back, Name
        keeps a fair share: what the names need, with times."""
        before = self.B.plan_columns(150, 507, self.W)
        for width in range(151, 1600):
            now = self.B.plan_columns(width, 507, self.W)
            with self.subTest(width=width):
                self.assertTrue(now.name >= before.name
                                or (before.date_hidden and not now.date_hidden)
                                or (before.compact and not now.compact))
                if not now.date_hidden:
                    self.assertGreaterEqual(now.name, self.B._NAME_KEEP_DATE)
                if not now.compact:
                    self.assertGreaterEqual(now.name, 507)
            before = now

    def test_date_only(self):
        self.assertEqual(self.B.date_only("Today, 14:32"), "Today")
        self.assertEqual(self.B.date_only("Yesterday, 09:10"), "Yesterday")
        self.assertEqual(self.B.date_only("12 Mar 2024"), "12 Mar 2024")

    def test_name_need(self):
        self.assertEqual(self.B.name_need(0, self.W), self.B._NAME_ROOMY)
        self.assertEqual(self.B.name_need(300, self.W), 382)
        self.assertEqual(self.B.name_need(5000, self.W), self.B._NAME_CAP)


class StartupCheck(unittest.TestCase):
    """__main__ finds its Python packages without importing them."""

    def test_cryptography_is_checked(self):
        import sys

        import ftptus.__main__ as app_main
        with mock.patch.dict(sys.modules, {"cryptography": None}), \
                mock.patch.object(app_main.shutil, "which", lambda name: f"/usr/bin/{name}"):
            missing = app_main._check_dependencies()
        self.assertIn("python-cryptography", [pkg for _what, pkg in missing])

    def test_a_package_is_found_without_importing_it(self):
        import sys

        import ftptus.__main__ as app_main
        with mock.patch.dict(sys.modules):
            sys.modules.pop("colorsys", None)
            self.assertTrue(app_main._installed("colorsys"))
            self.assertNotIn("colorsys", sys.modules)
        self.assertFalse(app_main._installed("surely_not_a_module_xyz"))


if __name__ == "__main__":
    unittest.main()
