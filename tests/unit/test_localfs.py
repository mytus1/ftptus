"""The "This computer" pane's view of local folders (ftptus.localfs).

Hermetic: every folder is a tempfile.TemporaryDirectory made by the test;
mount tables, free space and drive names are fakes.  Nothing looks at the
real home folder, drives or mounts."""
from __future__ import annotations

import errno
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from ftptus import localfs as L
from tests.unit import linux_only, takes_undecodable_names, tells_capitals_apart

ROOT_USER = hasattr(os, "geteuid") and os.geteuid() == 0


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def file(self, rel: str, size: int = 0, age: float = 0.0) -> Path:
        p = self.tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "wb") as fh:
            if size:
                fh.truncate(size)            # sparse: costs no disk space
        if age:
            t = time.time() - age
            os.utime(p, (t, t))
        return p

    def folder(self, rel: str) -> Path:
        p = self.tmp / rel
        p.mkdir(parents=True, exist_ok=True)
        return p

    def names(self, listing) -> list[str]:
        return [e.name for e in listing.entries]


# ---- listing --------------------------------------------------------------------
class ListFolderTest(TempCase):
    def test_folders_first_then_natural_order_ignoring_case(self):
        for n in ("Episode 10.mkv", "episode 2.mkv", "Episode 1.mkv", "b.txt", "A.txt"):
            self.file(n)
        for n in ("zeta", "Alpha", "folder 10", "folder 9"):
            self.folder(n)
        got = self.names(L.list_folder(str(self.tmp)))
        self.assertEqual(got, ["Alpha", "folder 9", "folder 10", "zeta",
                               "A.txt", "b.txt", "Episode 1.mkv", "episode 2.mkv", "Episode 10.mkv"])

    def test_sizes_dates_and_paths(self):
        self.file("film.mkv", size=4_069_000_000, age=86400)
        self.folder("Season 1")
        listing = L.list_folder(str(self.tmp))
        by = {e.name: e for e in listing.entries}
        self.assertEqual(by["film.mkv"].size, 4_069_000_000)
        self.assertFalse(by["film.mkv"].is_dir)
        self.assertAlmostEqual(by["film.mkv"].mtime, time.time() - 86400, delta=5)
        self.assertEqual(by["film.mkv"].path, str(self.tmp / "film.mkv"))
        self.assertTrue(by["Season 1"].is_dir)
        self.assertEqual(by["Season 1"].size, 0)
        self.assertEqual(listing.path, str(self.tmp))

    def test_lower_names_and_keys_line_up_with_the_entries(self):
        for n in ("Bee.TXT", "ant", "Cat 3"):
            self.file(n)
        listing = L.list_folder(str(self.tmp))
        self.assertEqual(listing.lower, [e.name.lower() for e in listing.entries])
        self.assertEqual(listing.keys, [L.natural_key(e.name) for e in listing.entries])

    def test_dot_names_are_hidden(self):
        self.file(".partial.part")
        self.folder(".cache")
        self.file("visible.txt")
        listing = L.list_folder(str(self.tmp))
        hidden = {e.name for e in listing.entries if e.hidden}
        self.assertEqual(hidden, {".partial.part", ".cache"})
        self.assertEqual(listing.hidden_count, 2)

    def test_a_link_to_a_folder_is_a_folder_marked_as_a_link(self):
        self.folder("Real")
        os.symlink(self.tmp / "Real", self.tmp / "Shortcut")
        e = {x.name: x for x in L.list_folder(str(self.tmp)).entries}["Shortcut"]
        self.assertTrue(e.is_dir)
        self.assertTrue(e.is_link)
        self.assertFalse(e.broken)
        self.assertEqual(e.link_target, str(self.tmp / "Real"))

    def test_a_link_to_a_file_has_the_files_size(self):
        self.file("big.bin", size=123_456)
        os.symlink("big.bin", self.tmp / "link.bin")
        e = {x.name: x for x in L.list_folder(str(self.tmp)).entries}["link.bin"]
        self.assertFalse(e.is_dir)
        self.assertTrue(e.is_link)
        self.assertEqual(e.size, 123_456)
        self.assertEqual(e.link_target, "big.bin")

    def test_a_broken_link_is_listed_as_broken(self):
        os.symlink(self.tmp / "nowhere", self.tmp / "dangling")
        e = L.list_folder(str(self.tmp)).entries[0]
        self.assertEqual(e.name, "dangling")
        self.assertTrue(e.is_link and e.broken)
        self.assertFalse(e.is_dir)
        self.assertEqual(e.size, 0)

    def test_a_pipe_is_special_with_no_size(self):
        os.mkfifo(self.tmp / "pipe")
        e = L.list_folder(str(self.tmp)).entries[0]
        self.assertTrue(e.special)
        self.assertEqual(e.size, 0)

    def test_names_that_arent_utf8_are_listed_and_shown_with_a_replacement(self):
        if not takes_undecodable_names(self.tmp):
            self.skipTest("this filesystem refuses names that aren't UTF-8")
        raw = os.fsencode(str(self.tmp)) + b"/bad-\xff-name.mkv"
        with open(raw, "wb"):
            pass
        e = L.list_folder(str(self.tmp)).entries[0]
        self.assertEqual(os.fsencode(e.path), raw)            # the real file
        self.assertEqual(L.shown_name(e.name), "bad-�-name.mkv")

    def test_a_missing_folder_raises(self):
        with self.assertRaises(FileNotFoundError):
            L.list_folder(str(self.tmp / "gone"))

    def test_a_file_raises_not_a_folder(self):
        self.file("x.txt")
        with self.assertRaises(NotADirectoryError):
            L.list_folder(str(self.tmp / "x.txt"))

    @unittest.skipIf(ROOT_USER, "root can read any folder")
    def test_an_unreadable_folder_raises_permission_error(self):
        locked = self.folder("locked")
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        with self.assertRaises(PermissionError):
            L.list_folder(str(locked))

    def test_path_is_normalised(self):
        self.folder("a")
        listing = L.list_folder(str(self.tmp) + "/a/../a/")
        self.assertEqual(listing.path, str(self.tmp / "a"))


# ---- errors ---------------------------------------------------------------------
class ClassifyErrorTest(unittest.TestCase):
    def test_missing(self):
        err = L.classify_error("/x", FileNotFoundError(errno.ENOENT, "No such file"))
        self.assertEqual(err.kind, "missing")
        self.assertEqual(err.title, "This folder isn't there any more")

    def test_missing_on_a_drive_that_isnt_plugged_in(self):
        err = L.classify_error("/run/media/user/Media/TV", FileNotFoundError(errno.ENOENT, "x"),
                               missing_drive=lambda p: "Media")
        self.assertEqual((err.kind, err.drive), ("unplugged", "Media"))
        self.assertEqual(err.title, "Media isn't plugged in")

    def test_a_failing_drive_check_still_says_missing(self):
        def boom(_p):
            raise OSError("mount table unreadable")
        err = L.classify_error("/x", FileNotFoundError(errno.ENOENT, "x"), missing_drive=boom)
        self.assertEqual(err.kind, "missing")

    def test_denied(self):
        err = L.classify_error("/x", PermissionError(errno.EACCES, "Permission denied"))
        self.assertEqual(err.kind, "denied")
        self.assertIn("isn't allowed", err.message)

    def test_macos_privacy_settings_saying_no(self):
        # macOS refuses Downloads, Desktop, Documents and removable drives with
        # EPERM until the app is allowed (item 16); Linux's EPERM is the
        # folder's own permissions.
        eperm = PermissionError(errno.EPERM, "Operation not permitted")
        with mock.patch("sys.platform", "darwin"):
            err = L.classify_error("/x", eperm)
            self.assertEqual((err.kind, err.title), ("denied", "macOS didn't let FTPtus open this folder"))
            self.assertIn("Privacy & Security", err.message)
            self.assertIn("System Settings", L.describe_change_error(eperm))
            # The folder's own permissions are still worded as such.
            self.assertIn("isn't allowed", L.classify_error(
                "/x", PermissionError(errno.EACCES, "Permission denied")).message)
        with mock.patch("sys.platform", "linux"):
            err = L.classify_error("/x", eperm)
            self.assertIn("isn't allowed", err.message)
            self.assertNotIn("System Settings", L.describe_change_error(eperm))

    def test_not_a_folder(self):
        self.assertEqual(L.classify_error("/x", NotADirectoryError(errno.ENOTDIR, "x")).kind,
                         "notfolder")

    def test_a_share_that_stopped_answering(self):
        for code in (errno.EIO, errno.ENOTCONN, errno.ESTALE, errno.EHOSTDOWN):
            with self.subTest(code=code):
                err = L.classify_error("/mnt/nas", OSError(code, os.strerror(code)))
                self.assertEqual(err.kind, "unavailable")

    def test_anything_else_quotes_the_reason_as_a_sentence(self):
        err = L.classify_error("/x", OSError(errno.ELOOP, "too many levels of symbolic links"))
        self.assertEqual(err.kind, "other")
        self.assertEqual(err.message, "Too many levels of symbolic links.")

    def test_a_reason_with_control_characters_is_made_safe(self):
        err = L.classify_error("/x", OSError(errno.EINVAL, "bad\nname\x1b[2J"))
        self.assertNotIn("\n", err.message)
        self.assertNotIn("\x1b", err.message)

    def test_list_error_can_be_raised_and_caught(self):
        with self.assertRaises(L.ListError) as cm:
            raise L.classify_error("/x", FileNotFoundError(errno.ENOENT, "x"))
        self.assertIn("isn't there any more", str(cm.exception))


# ---- measuring --------------------------------------------------------------------
class FolderSizeTest(TempCase):
    def test_adds_up_every_file_inside(self):
        self.file("show/s1/e1.mkv", 1000)
        self.file("show/s1/e2.mkv", 2000)
        self.file("show/s2/e1.mkv", 3000)
        self.file("show/notes.txt", 7)
        self.assertEqual(L.folder_size(str(self.tmp / "show")), (6007, True))

    def test_links_inside_are_not_followed(self):
        self.file("outside/huge.bin", 10_000_000)
        self.file("show/e1.mkv", 100)
        os.symlink(self.tmp / "outside", self.tmp / "show" / "to-folder")
        os.symlink(self.tmp / "outside" / "huge.bin", self.tmp / "show" / "to-file")
        os.symlink(self.tmp / "show", self.tmp / "show" / "loop")
        self.assertEqual(L.folder_size(str(self.tmp / "show")), (100, True))

    def test_the_folder_itself_may_be_a_link(self):
        self.file("real/a.bin", 500)
        os.symlink(self.tmp / "real", self.tmp / "link")
        self.assertEqual(L.folder_size(str(self.tmp / "link")), (500, True))

    def test_a_file_is_its_own_size(self):
        self.file("one.bin", 4242)
        self.assertEqual(L.folder_size(str(self.tmp / "one.bin")), (4242, True))

    def test_a_missing_path_is_nothing_and_incomplete(self):
        self.assertEqual(L.folder_size(str(self.tmp / "gone")), (0, False))

    @unittest.skipIf(ROOT_USER, "root can read any folder")
    def test_an_unreadable_folder_inside_makes_it_incomplete(self):
        self.file("show/a.bin", 10)
        locked = self.folder("show/locked")
        self.file("show/locked/b.bin", 99)
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        self.assertEqual(L.folder_size(str(self.tmp / "show")), (10, False))

    def test_can_be_cancelled(self):
        for i in range(1100):
            self.file(f"many/{i}.bin", 1)
        total, complete = L.folder_size(str(self.tmp / "many"), cancelled=lambda: True)
        self.assertFalse(complete)
        self.assertLess(total, 1100)


# ---- sorting and filtering ----------------------------------------------------------
def E(name, is_dir=False, size=0, mtime=0.0, hidden=None):
    return L.LocalEntry(name, f"/f/{name}", is_dir, size, mtime,
                        hidden=name.startswith(".") if hidden is None else hidden)


class SortFilterTest(unittest.TestCase):
    def setUp(self):
        listing = L.prepare("/f", [
            E("Zeta", True, mtime=50), E("alpha", True, mtime=10), E(".dot", True, mtime=70),
            E("big.mkv", size=9000, mtime=20), E("Episode 2.mkv", size=10, mtime=30),
            E("Episode 10.mkv", size=500, mtime=40), E(".hidden.txt", size=1, mtime=60)])
        self.ents, self.keys, self.lower = listing.entries, listing.keys, listing.lower
        self.rows = list(range(len(self.ents)))

    def names(self, rows):
        return [self.ents[i].name for i in rows]

    def test_prepare_sorts_folders_first_naturally(self):
        self.assertEqual(self.names(self.rows), [".dot", "alpha", "Zeta", ".hidden.txt",
                                                 "big.mkv", "Episode 2.mkv", "Episode 10.mkv"])

    def test_name_descending_keeps_folders_first(self):
        got = self.names(L.sort_rows(self.ents, self.keys, self.rows, L.NAME, True))
        self.assertEqual(got, ["Zeta", "alpha", ".dot", "Episode 10.mkv", "Episode 2.mkv",
                               "big.mkv", ".hidden.txt"])

    def test_size_uses_measured_folder_sizes(self):
        sizes = {"/f/Zeta": 5, "/f/alpha": 7}
        got = self.names(L.sort_rows(self.ents, self.keys, self.rows, L.SIZE, False, sizes))
        self.assertEqual(got, [".dot", "Zeta", "alpha",       # unmeasured first
                               ".hidden.txt", "Episode 2.mkv", "Episode 10.mkv", "big.mkv"])
        got = self.names(L.sort_rows(self.ents, self.keys, self.rows, L.SIZE, True, sizes))
        self.assertEqual(got[:3], ["alpha", "Zeta", ".dot"])
        self.assertEqual(got[3], "big.mkv")

    def test_modified(self):
        got = self.names(L.sort_rows(self.ents, self.keys, self.rows, L.MODIFIED, False))
        self.assertEqual(got, ["alpha", "Zeta", ".dot",
                               "big.mkv", "Episode 2.mkv", "Episode 10.mkv", ".hidden.txt"])

    def test_filter_words_and_hidden(self):
        self.assertEqual(self.names(L.filter_rows(self.ents, self.lower, [], False)),
                         ["alpha", "Zeta", "big.mkv", "Episode 2.mkv", "Episode 10.mkv"])
        self.assertEqual(len(L.filter_rows(self.ents, self.lower, [], True)), 7)
        self.assertEqual(self.names(L.filter_rows(self.ents, self.lower, ["episode", "1"], False)),
                         ["Episode 10.mkv"])
        self.assertEqual(self.names(L.filter_rows(self.ents, self.lower, ["hidden"], False)), [])
        self.assertEqual(self.names(L.filter_rows(self.ents, self.lower, ["hidden"], True)),
                         [".hidden.txt"])


# ---- names, paths and URLs ---------------------------------------------------------------
class NamesAndPathsTest(unittest.TestCase):
    def test_shown_name_makes_control_and_direction_characters_visible(self):
        self.assertEqual(L.shown_name("plain name.mkv"), "plain name.mkv")
        self.assertEqual(L.shown_name("line\nbreak\t.mkv"), "line�break�.mkv")
        self.assertEqual(L.shown_name("invoice‮gpj.exe"), "invoice�gpj.exe")
        self.assertEqual(L.shown_name("esc\x1b[31m"), "esc�[31m")
        self.assertEqual(L.shown_name("bad\udcffbyte"), "bad�byte")
        self.assertEqual(L.shown_name("<b>Tom & Jerry</b>"), "<b>Tom & Jerry</b>")

    def test_natural_key(self):
        names = ["Episode 10", "episode 2", "Episode 1", "Episode"]
        self.assertEqual(sorted(names, key=L.natural_key),
                         ["Episode", "Episode 1", "episode 2", "Episode 10"])

    def test_crumbs_are_the_real_path_from_the_top(self):
        self.assertEqual(L.crumbs("/home/user/Downloads"),
                         [("/", "/"), ("home", "/home"), ("user", "/home/user"),
                          ("Downloads", "/home/user/Downloads")])
        self.assertEqual(L.crumbs("/"), [("/", "/")])
        self.assertEqual(L.crumbs(""), [])

    def test_resolve_typed(self):
        cur, home = "/home/user/Downloads", "/home/user"
        self.assertEqual(L.resolve_typed("/mnt/storage/", cur, home), "/mnt/storage")
        self.assertEqual(L.resolve_typed("TV/Season 1", cur, home), f"{cur}/TV/Season 1")
        self.assertEqual(L.resolve_typed("..", cur, home), home)
        self.assertEqual(L.resolve_typed("~", cur, home), home)
        self.assertEqual(L.resolve_typed("~/Music", cur, home), "/home/user/Music")
        self.assertEqual(L.resolve_typed("file:///home/user/My%20Films", cur, home),
                         "/home/user/My Films")
        self.assertEqual(os.fsencode(L.resolve_typed("file:///tmp/bad-%FF", cur, home)),
                         b"/tmp/bad-\xff")
        self.assertEqual(L.resolve_typed("   ", cur, home), "")
        self.assertEqual(L.resolve_typed("//double//slash", cur, home), "/double/slash")

    def test_parent_and_under(self):
        self.assertEqual(L.parent_folder("/a/b"), "/a")
        self.assertEqual(L.parent_folder("/a"), "/")
        self.assertEqual(L.parent_folder("/"), "")
        self.assertTrue(L.is_under("/a/b/c", "/a/b"))
        self.assertTrue(L.is_under("/a/b", "/a/b"))
        self.assertFalse(L.is_under("/a/bc", "/a/b"))
        self.assertTrue(L.is_under("/x", "/"))

    def test_nearest_folder(self):
        with tempfile.TemporaryDirectory() as d:
            d = str(Path(d).resolve())
            os.mkdir(f"{d}/a")
            self.assertEqual(L.nearest_folder(f"{d}/a/b/c"), f"{d}/a")
            self.assertEqual(L.nearest_folder(f"{d}/a"), f"{d}/a")
        self.assertEqual(L.nearest_folder("/x/y", isdir=lambda p: False), "/")

    def test_file_url_keeps_the_real_bytes(self):
        self.assertEqual(L.file_url("/home/user/My Films/a#b.mkv"),
                         b"file:///home/user/My%20Films/a%23b.mkv")
        self.assertEqual(L.file_url(os.fsdecode(b"/tmp/bad-\xff.mkv")), b"file:///tmp/bad-%FF.mkv")
        self.assertEqual(L.file_url("/tmp/café"), b"file:///tmp/caf%C3%A9")


# ---- ticks across folders -------------------------------------------------------------------
def entry(path: str, is_dir: bool = False, size: int = 0) -> L.LocalEntry:
    return L.LocalEntry(os.path.basename(path), path, is_dir, size)


class SelectionTest(unittest.TestCase):
    def setUp(self):
        self.sel = L.Selection()

    def test_ticks_in_several_folders_by_folder_then_name(self):
        self.sel.set("/b", [entry("/b/z.mkv"), entry("/b/Episode 10.mkv"), entry("/b/Episode 2.mkv")], True)
        self.sel.folder("/empty")
        self.assertFalse(self.sel.spans_folders())
        snapshot = self.sel.entries()
        snapshot.reverse()
        self.assertEqual(self.sel.paths()[0], "/b/Episode 2.mkv")
        self.sel.set("/a", [entry("/a/notes.txt")], True)
        self.assertTrue(self.sel.spans_folders())
        self.assertEqual(self.sel.paths(), ["/a/notes.txt", "/b/Episode 2.mkv",
                                            "/b/Episode 10.mkv", "/b/z.mkv"])
        self.assertEqual(self.sel.count(), 4)
        self.assertTrue(self.sel.is_ticked("/b/z.mkv"))
        self.assertFalse(self.sel.is_ticked("/b/y.mkv"))

    def test_set_reports_whether_anything_changed(self):
        e = entry("/a/x")
        self.assertTrue(self.sel.set("/a", [e], True))
        self.assertFalse(self.sel.set("/a", [e], True))
        self.assertTrue(self.sel.set("/a", [e], False))
        self.assertFalse(self.sel.set("/a", [e], False))

    def test_the_folder_dict_is_live(self):
        live = self.sel.folder("/a")
        self.sel.set("/a", [entry("/a/x")], True)
        self.assertIn("/a/x", live)

    def test_items_inside_a_ticked_folder_are_folded_into_it(self):
        self.sel.set("/top", [entry("/top/Show", True)], True)
        self.sel.set("/top/Show", [entry("/top/Show/e1.mkv")], True)
        self.sel.set("/top/Show/Extras", [entry("/top/Show/Extras/t.mkv")], True)
        self.assertEqual(self.sel.paths(), ["/top/Show"])
        self.sel.set("/top", [entry("/top/Show", True)], False)
        self.assertEqual(self.sel.paths(), ["/top/Show/e1.mkv", "/top/Show/Extras/t.mkv"])

    def test_inner_marks_every_folder_above_a_tick(self):
        self.sel.set("/a/b/c", [entry("/a/b/c/x")], True)
        self.assertEqual(self.sel.inner(), {"/a/b/c", "/a/b", "/a", "/"})
        self.sel.clear()
        self.assertEqual(self.sel.inner(), set())

    def test_reconcile_drops_what_has_gone_and_takes_new_details(self):
        self.sel.set("/a", [entry("/a/x", size=1), entry("/a/y")], True)
        changed = self.sel.reconcile("/a", [entry("/a/x", size=5)])
        self.assertTrue(changed)
        self.assertEqual([(e.path, e.size) for e in self.sel.entries()], [("/a/x", 5)])
        self.assertFalse(self.sel.reconcile("/a", [entry("/a/x", size=5)]))
        self.assertFalse(self.sel.reconcile("/elsewhere", []))

    def test_drop_under_forgets_a_folder_that_has_gone(self):
        self.sel.set("/a", [entry("/a/gone", True), entry("/a/keep")], True)
        self.sel.set("/a/gone", [entry("/a/gone/x")], True)
        self.sel.set("/a/gone/deeper", [entry("/a/gone/deeper/y")], True)
        self.assertTrue(self.sel.drop_under("/a/gone"))
        self.assertEqual(self.sel.paths(), ["/a/keep"])
        self.assertFalse(self.sel.drop_under("/a/gone"))

    def test_many_ticks_are_put_in_order_from_the_lists_own_order(self):
        ents = [entry(f"/a/Episode {n}.mkv") for n in range(1, 101)]
        asked = []

        def order():
            asked.append(1)
            return ents
        self.sel.set_order("/a", order)
        self.sel.set("/a", list(reversed(ents)), True)
        self.assertEqual(self.sel.paths(), [e.path for e in ents])
        self.assertEqual(len(asked), 1)
        self.sel.forget_order("/a")                  # leaving the folder keeps them in order
        self.assertEqual(self.sel.paths(), [e.path for e in ents])
        self.sel.set("/a", [ents[0]], False)          # …and later changes sort by name
        self.assertEqual(self.sel.paths(), [e.path for e in ents[1:]])

    def test_an_order_that_lacks_some_ticks_falls_back_to_sorting(self):
        ents = [entry(f"/a/{n:03d}") for n in range(80)]
        self.sel.set_order("/a", lambda: ents[:70])
        self.sel.set("/a", list(reversed(ents)), True)
        self.assertEqual(self.sel.paths(), [e.path for e in ents])

    def test_clear(self):
        self.assertFalse(self.sel.clear())
        self.sel.set("/a", [entry("/a/x")], True)
        self.assertTrue(self.sel.clear())
        self.assertEqual(self.sel.paths(), [])


# ---- places --------------------------------------------------------------------------------
def M(target: str, fstype: str) -> SimpleNamespace:
    return SimpleNamespace(target=target, fstype=fstype, source="/dev/fake")


class PlacesTest(unittest.TestCase):
    MOUNTS = [
        M("/", "btrfs"), M("/home", "btrfs"), M("/boot", "vfat"), M("/proc", "proc"),
        M("/tmp", "tmpfs"), M("/run/user/1000", "tmpfs"), M("/var/lib/docker", "ext4"),
        M("/run/media/user/Media", "ntfs3"), M("/run/media/user/Camera", "exfat"),
        M("/media/usb0", "vfat"), M("/mnt/storage", "ext4"), M("/mnt/nas", "nfs4"),
        M("/home/user/remote", "fuse.sshfs"), M("/srv/share", "cifs"),
        M("/run/media/other/Theirs", "ext4"), M("/snap/core/1", "squashfs"),
        M("/mnt/old", "ext4"), M("/mnt/old", "tmpfs"),            # a later mount hides it
    ]

    def test_drives(self):
        got = L.drive_places(self.MOUNTS, user="user", home="/home/user")
        self.assertEqual(got, [
            ("/", "/", "internal"),
            ("Camera", "/run/media/user/Camera", "removable"),
            ("Media", "/run/media/user/Media", "removable"),
            ("usb0", "/media/usb0", "removable"),
            ("storage", "/mnt/storage", "internal"),
            ("nas", "/mnt/nas", "network"),
            ("remote", "/home/user/remote", "network"),
        ])

    def test_standard_folders_use_real_names_and_the_home_folders_path(self):
        exists = {"/home/user/Downloads", "/home/user/Documents"}.__contains__
        got = L.standard_folders("/home/user", "/home/user/Downloads", "/home/user/Desktop",
                                 "/home/user/Documents", isdir=exists)
        self.assertEqual([(p.kind, p.label, p.path) for p in got], [
            ("downloads", "Downloads", "/home/user/Downloads"),
            ("home", "/home/user", "/home/user"),
            ("documents", "Documents", "/home/user/Documents"),
        ])
        self.assertNotIn("Home", [p.label for p in got])

    def test_a_desktop_that_is_the_home_folder_is_left_out(self):
        got = L.standard_folders("/home/user", "/home/user/Téléchargements", "/home/user",
                                 isdir=lambda p: True)
        self.assertEqual([p.label for p in got], ["Téléchargements", "/home/user"])

    def test_build_places_orders_and_skips(self):
        isdir = {"/home/user/Downloads", "/home/user", "/data/a", "/data/b",
                 "/run/media/user/Media/TV"}.__contains__
        frees = {"/": 21_400_000_000, "/run/media/user/Media": 726_000_000_000}

        def free(path):
            if path == "/mnt/nas":
                raise OSError("stuck")
            return frees.get(path)
        got = L.build_places("/home/user", "/home/user/Downloads", recent=[
            "/data/a", "/home/user/Downloads", "/gone", "/data/a/", "/run/media/user/Media/TV",
            "/data/b"], mounts=[M("/", "ext4"), M("/run/media/user/Media", "ntfs3"),
                                M("/mnt/nas", "nfs")],
            user="user", isdir=isdir, free=free, max_recent=2)
        self.assertEqual([(p.kind, p.label) for p in got], [
            ("downloads", "Downloads"), ("home", "/home/user"),
            ("recent", "/data/a"), ("recent", "/run/media/user/Media/TV"),
            ("drive", "/"), ("drive", "Media"), ("drive", "nas")])
        self.assertEqual([p.free for p in got if p.kind == "drive"],
                         [21_400_000_000, 726_000_000_000, None])
        self.assertEqual([p.drive_kind for p in got if p.kind == "drive"],
                         ["internal", "removable", "network"])


# ---- names for new folders and renames ------------------------------------------------
class NameRulesTest(unittest.TestCase):
    def test_ordinary_names_are_fine(self):
        for name in ("Season 2", "holiday.mkv", ".hidden", "Holidays — 2024", "холодно", "日本語",
                     "émigré (2).txt", "a" * 255, "é" * 127, "-starts-with-a-dash"):
            with self.subTest(name=name):
                self.assertEqual(L.name_problem(name, ["Other"]), "")

    def test_each_problem_in_plain_words(self):
        cases = {
            "": "Type a name.",
            "   ": "Type a name.",
            "a/b": "A name can't contain “/”.",
            ".": "“.” and “..” can't be used as names.",
            "..": "“.” and “..” can't be used as names.",
            "line\nbreak": "A name can't contain line breaks, tabs or other hidden characters.",
            "tab\there": "A name can't contain line breaks, tabs or other hidden characters.",
            "esc\x1b[31m": "A name can't contain line breaks, tabs or other hidden characters.",
            "del\x7f": "A name can't contain line breaks, tabs or other hidden characters.",
            "nul\x00": "A name can't contain line breaks, tabs or other hidden characters.",
            "sep ": "A name can't contain line breaks, tabs or other hidden characters.",
            "invoice‮gpj.exe": "A name can't contain characters that turn text around.",
            "iso⁦late": "A name can't contain characters that turn text around.",
            os.fsdecode(b"bad-\xff"): "This name can't be used.",
            "a" * 256: "This name is too long. Make it shorter.",
            "é" * 128: "This name is too long. Make it shorter.",        # 256 bytes
        }
        for name, want in cases.items():
            with self.subTest(name=repr(name)):
                self.assertEqual(L.name_problem(name), want)

    def test_drives_formatted_for_windows_refuse_their_characters(self):
        for fs in ("vfat", "msdos", "exfat", "ntfs", "ntfs3", "ntfs-3g", "fuseblk"):
            for name in ('a:b', 'what?', 'star*', 'pipe|', 'quote"', 'back\\slash', '<tag>'):
                with self.subTest(fs=fs, name=name):
                    self.assertIn("On this drive a name can't contain",
                                  L.name_problem(name, fstype=fs))
            for name in ("ends with a dot.", "ends with a space "):
                with self.subTest(fs=fs, name=name):
                    self.assertEqual(L.name_problem(name, fstype=fs),
                                     "On this drive a name can't end with a space or a dot.")
        for name in ('a:b', 'what?', "ends with a dot.", "ends with a space "):
            with self.subTest(fs="ext4", name=name):
                self.assertEqual(L.name_problem(name, fstype="ext4"), "")

    def test_a_name_already_there(self):
        here = ["Movie.mkv", "Season 1"]
        self.assertEqual(L.name_problem("Movie.mkv", here),
                         "There's already something called “Movie.mkv” in this folder.")
        self.assertEqual(L.name_problem("movie.mkv", here, fstype="ext4"), "")   # Linux: different
        for fs in ("vfat", "exfat", "ntfs3", "fuseblk", "apfs", "cifs"):
            with self.subTest(fs=fs):
                self.assertEqual(
                    L.name_problem("movie.MKV", here, fstype=fs),
                    "There's already something called “Movie.mkv” in this folder. "
                    "This drive treats capital and small letters as the same.")

    def test_renaming_may_change_only_the_capitals(self):
        here = ["movie.mkv", "Other.mkv"]
        self.assertEqual(L.name_problem("Movie.mkv", here, fstype="exfat", current="movie.mkv"), "")
        self.assertIn("“Other.mkv”", L.name_problem("other.mkv", here, fstype="exfat",
                                                     current="movie.mkv"))
        self.assertEqual(L.name_problem("Movie.mkv", here, current="movie.mkv"), "")

    def test_a_name_set_is_worked_out_once_and_gives_the_same_answers(self):
        names = L.NameSet(["Alpha", "beta"], "vfat")
        self.assertTrue(names.folds)
        self.assertEqual(names.clash("ALPHA"), "Alpha")
        self.assertEqual(names.clash("alpha", current="Alpha"), "")
        self.assertEqual(names.clash("gamma"), "")
        self.assertEqual(L.name_problem("BETA", names), L.name_problem("BETA", ["Alpha", "beta"],
                                                                     fstype="vfat"))
        exact = L.NameSet(["Alpha"], "ext4")
        self.assertEqual((exact.clash("Alpha"), exact.clash("alpha")), ("Alpha", ""))

    def test_a_clashing_name_is_quoted_safely(self):
        msg = L.name_problem("odd name", ["odd name"])        # (no-break space: fine)
        self.assertIn("“odd name”", msg)
        names = L.NameSet([os.fsdecode(b"BAD-\xff")], "vfat")
        msg = L.name_problem("bad-\udcff", names)
        self.assertEqual(msg, "This name can't be used.")             # refused before the clash
        names = L.NameSet(["Tab\there"], "vfat")
        self.assertEqual(L.free_name("tab\there", names), "tab\there (2)")

    def test_free_name(self):
        self.assertEqual(L.free_name("New folder", []), "New folder")
        self.assertEqual(L.free_name("New folder", ["New folder"]), "New folder (2)")
        self.assertEqual(L.free_name("New folder", ["New folder", "New folder (2)"]),
                         "New folder (3)")
        self.assertEqual(L.free_name("New folder", L.NameSet(["new folder"], "exfat")),
                         "New folder (2)")
        self.assertEqual(L.free_name("New folder", L.NameSet(["new folder"], "ext4")),
                         "New folder")

    def test_which_filesystems_fold_case(self):
        for fs, folds, windows in (("ext4", False, False), ("btrfs", False, False),
                                   ("vfat", True, True), ("exFAT", True, True),
                                   ("ntfs3", True, True), ("fuseblk", True, True),
                                   ("apfs", True, False), ("cifs", True, False),
                                   ("nfs4", False, False), ("", False, False)):
            with self.subTest(fs=fs):
                self.assertIs(L.folds_case(fs), folds)
                self.assertIs(L.windows_names(fs), windows)


# ---- making, renaming, trashing and deleting --------------------------------------------
class DescribeChangeErrorTest(unittest.TestCase):
    def test_plain_words_for_each_kind(self):
        cases = [
            (FileExistsError(errno.EEXIST, "x"), "There's already something with that name here."),
            (OSError(errno.ENOTEMPTY, "x"), "There's already something with that name here."),
            (FileNotFoundError(errno.ENOENT, "x"), "It isn't there any more."),
            (PermissionError(errno.EACCES, "x"),
             "Your account on this computer isn't allowed to change this."),
            (OSError(errno.EROFS, "x"), "This drive can only be read, not changed."),
            (OSError(errno.ENOSPC, "x"), "The drive is full."),
            (OSError(errno.ENAMETOOLONG, "x"), "The name is too long for this drive."),
            (OSError(errno.EINVAL, "x"), "This drive doesn't accept that name."),
            (OSError(errno.EBUSY, "x"), "It's in use by another program."),
            (OSError(errno.EIO, "x"), "The drive or network share isn't answering."),
            (L.ChangeError("Said already."), "Said already."),
        ]
        for exc, want in cases:
            with self.subTest(exc=exc):
                self.assertEqual(L.describe_change_error(exc), want)

    def test_anything_else_is_a_safe_sentence(self):
        self.assertEqual(L.describe_change_error(OSError(errno.ELOOP, "too many\nlinks")),
                         "Too many�links.")
        self.assertEqual(L.describe_change_error(RuntimeError("odd")), "Odd.")


class MakeFolderTest(TempCase):
    def test_makes_it_and_returns_its_path(self):
        path = L.make_folder(str(self.tmp), "Season 2")
        self.assertEqual(path, str(self.tmp / "Season 2"))
        self.assertTrue(os.path.isdir(path))

    def test_never_takes_over_a_name_already_there(self):
        self.file("taken", 5)
        with self.assertRaises(L.ChangeError) as cm:
            L.make_folder(str(self.tmp), "taken")
        self.assertEqual(str(cm.exception), "There's already something with that name here.")
        self.assertEqual(os.path.getsize(self.tmp / "taken"), 5)

    def test_names_that_could_escape_the_folder_are_refused(self):
        for name in ("../escape", "..", "a/b", "line\nbreak"):
            with self.subTest(name=name), self.assertRaises(L.ChangeError):
                L.make_folder(str(self.tmp / "inside"), name)
        self.assertEqual(os.listdir(self.tmp), [])

    def test_a_folder_that_has_gone(self):
        with self.assertRaises(L.ChangeError) as cm:
            L.make_folder(str(self.tmp / "gone"), "x")
        self.assertEqual(str(cm.exception), "It isn't there any more.")

    @unittest.skipIf(ROOT_USER, "root may write anywhere")
    def test_a_folder_you_cant_change(self):
        locked = self.folder("locked")
        locked.chmod(0o555)
        self.addCleanup(locked.chmod, 0o755)
        with self.assertRaises(L.ChangeError) as cm:
            L.make_folder(str(locked), "x")
        self.assertIn("isn't allowed", str(cm.exception))


class RenameTest(TempCase):
    def test_renames_a_file_and_a_folder(self):
        self.file("old.txt", 7)
        self.folder("Old folder/inside")
        self.assertEqual(L.rename_item(str(self.tmp), "old.txt", "new.txt"), str(self.tmp / "new.txt"))
        self.assertEqual(os.path.getsize(self.tmp / "new.txt"), 7)
        L.rename_item(str(self.tmp), "Old folder", "New folder")
        self.assertTrue((self.tmp / "New folder" / "inside").is_dir())
        self.assertEqual(sorted(os.listdir(self.tmp)), ["New folder", "new.txt"])

    def test_the_same_name_does_nothing(self):
        self.file("same.txt")
        self.assertEqual(L.rename_item(str(self.tmp), "same.txt", "same.txt"),
                         str(self.tmp / "same.txt"))

    def test_never_overwrites_a_file(self):
        self.file("a.txt", 1)
        self.file("b.txt", 2)
        with self.assertRaises(L.ChangeError) as cm:
            L.rename_item(str(self.tmp), "a.txt", "b.txt")
        self.assertEqual(str(cm.exception), "There's already something called “b.txt” in this folder.")
        self.assertEqual((os.path.getsize(self.tmp / "a.txt"), os.path.getsize(self.tmp / "b.txt")),
                         (1, 2))

    def test_never_replaces_an_empty_folder(self):
        # (a plain os.rename would quietly replace an empty folder with another)
        self.folder("from/inside")
        self.folder("empty")
        with self.assertRaises(L.ChangeError):
            L.rename_item(str(self.tmp), "from", "empty")
        self.assertTrue((self.tmp / "from" / "inside").is_dir())
        self.assertTrue((self.tmp / "empty").is_dir())

    def test_bad_new_names_are_refused_before_anything_moves(self):
        self.file("a.txt")
        for name in ("../out.txt", "..", "x/y", "tab\there", "‮txt.exe", ""):
            with self.subTest(name=repr(name)), self.assertRaises(L.ChangeError):
                L.rename_item(str(self.tmp), "a.txt", name)
        self.assertEqual(os.listdir(self.tmp), ["a.txt"])

    def test_a_missing_item(self):
        with self.assertRaises(L.ChangeError) as cm:
            L.rename_item(str(self.tmp), "nothing.txt", "something.txt")
        self.assertEqual(str(cm.exception), "It isn't there any more.")

    def test_only_capitals_on_a_drive_that_tells_them_apart(self):
        self.file("movie.mkv", 3)
        L.rename_item(str(self.tmp), "movie.mkv", "Movie.mkv")
        self.assertEqual(os.listdir(self.tmp), ["Movie.mkv"])

    def _pretend_case_insensitive(self):
        """lstat as a drive that ignores capitals answers it: a name that
        differs only in capitals finds the same file."""
        real_lstat = os.lstat
        folder = str(self.tmp)

        def lstat(path, *a, **k):
            p = os.fspath(path)
            try:
                return real_lstat(p, *a, **k)
            except FileNotFoundError:
                if os.path.dirname(p) != folder:
                    raise
            for n in os.listdir(folder):
                if n.lower() == os.path.basename(p).lower():
                    return real_lstat(os.path.join(folder, n))
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), p)
        return mock.patch("ftptus.localfs.os.lstat", side_effect=lstat)

    def test_only_capitals_on_a_drive_that_ignores_them_goes_through_a_temporary_name(self):
        self.file("movie.mkv", 3)
        steps = []
        real = L.rename_noreplace

        def record(src, dst):
            steps.append((os.path.basename(src), os.path.basename(dst)))
            real(src, dst)
        with self._pretend_case_insensitive(), mock.patch.object(L, "rename_noreplace", record):
            got = L.rename_item(str(self.tmp), "movie.mkv", "Movie.mkv")
        self.assertEqual(got, str(self.tmp / "Movie.mkv"))
        self.assertEqual(os.listdir(self.tmp), ["Movie.mkv"])
        self.assertEqual(os.path.getsize(self.tmp / "Movie.mkv"), 3)
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0][0], "movie.mkv")
        self.assertTrue(steps[0][1].startswith(".ftptus-rename-"))
        self.assertEqual(steps[1], (steps[0][1], "Movie.mkv"))

    def test_if_the_second_step_fails_the_old_name_comes_back(self):
        self.file("movie.mkv", 3)
        real = L.rename_noreplace
        calls = []

        def flaky(src, dst):
            calls.append(dst)
            if len(calls) == 2:
                raise OSError(errno.EIO, "gone quiet")
            real(src, dst)
        with self._pretend_case_insensitive(), mock.patch.object(L, "rename_noreplace", flaky):
            with self.assertRaises(L.ChangeError) as cm:
                L.rename_item(str(self.tmp), "movie.mkv", "Movie.mkv")
        self.assertEqual(str(cm.exception), "The drive or network share isn't answering.")
        self.assertEqual(os.listdir(self.tmp), ["movie.mkv"])

    def test_two_names_for_one_file_are_still_two_names(self):
        # Hard links "a" and "A" on a drive that tells capitals apart: renaming
        # one onto the other must not quietly lose a name.
        if not tells_capitals_apart(self.tmp):
            self.skipTest("this filesystem doesn't tell capitals apart")
        self.file("a", 1)
        os.link(self.tmp / "a", self.tmp / "A")
        with self.assertRaises(L.ChangeError):
            L.rename_item(str(self.tmp), "a", "A")
        self.assertEqual(sorted(os.listdir(self.tmp)), ["A", "a"])

    def test_a_link_is_renamed_itself_not_what_it_points_to(self):
        target = self.folder("Real folder")
        self.file("Real folder/inside.txt")
        os.symlink(target, self.tmp / "Shortcut")
        os.symlink(self.tmp / "nowhere", self.tmp / "Broken")
        L.rename_item(str(self.tmp), "Shortcut", "Renamed shortcut")
        L.rename_item(str(self.tmp), "Broken", "Still broken")
        self.assertTrue(os.path.islink(self.tmp / "Renamed shortcut"))
        self.assertEqual(os.readlink(self.tmp / "Renamed shortcut"), str(target))
        self.assertTrue(os.path.islink(self.tmp / "Still broken"))
        self.assertEqual(os.listdir(target), ["inside.txt"])
        self.assertEqual(sorted(os.listdir(self.tmp)), ["Real folder", "Renamed shortcut",
                                                        "Still broken"])


class RenameNoReplaceTest(TempCase):
    def _both_ways(self):
        yield "renameat2"
        with mock.patch.object(L, "_RENAMEAT2", False):
            yield "check, then rename"

    def test_refuses_to_replace_and_leaves_both(self):
        for way in self._both_ways():
            with self.subTest(way=way):
                self.file("a", 1)
                self.file("b", 2)
                with self.assertRaises(FileExistsError):
                    L.rename_noreplace(str(self.tmp / "a"), str(self.tmp / "b"))
                self.assertEqual(os.path.getsize(self.tmp / "b"), 2)
                L.rename_noreplace(str(self.tmp / "a"), str(self.tmp / "c"))
                self.assertEqual(sorted(os.listdir(self.tmp)), ["b", "c"])
                for n in os.listdir(self.tmp):
                    os.remove(self.tmp / n)

    def test_a_drive_without_renameat2_falls_back(self):
        import ctypes

        def unsupported(*_args):
            ctypes.set_errno(errno.EINVAL)
            return -1
        self.file("a", 1)
        self.file("b", 2)
        with mock.patch.object(L, "_RENAMEAT2", unsupported):
            with self.assertRaises(FileExistsError):
                L.rename_noreplace(str(self.tmp / "a"), str(self.tmp / "b"))
            L.rename_noreplace(str(self.tmp / "a"), str(self.tmp / "c"))
        self.assertEqual(sorted(os.listdir(self.tmp)), ["b", "c"])

    def test_other_errors_from_renameat2_are_raised(self):
        import ctypes

        def denied(*_args):
            ctypes.set_errno(errno.EACCES)
            return -1
        self.file("a")
        with mock.patch.object(L, "_RENAMEAT2", denied), self.assertRaises(PermissionError):
            L.rename_noreplace(str(self.tmp / "a"), str(self.tmp / "c"))
        self.assertEqual(os.listdir(self.tmp), ["a"])


class FakeTrash:
    """A trash in the test's own folder: never the real one."""

    def __init__(self, where: Path, works: bool = True) -> None:
        self.where = where
        self.works = works
        self.asked: list[str] = []
        where.mkdir(exist_ok=True)

    def __call__(self, path: str) -> bool:
        self.asked.append(path)
        if not self.works:
            return False
        os.rename(path, self.where / f"{len(self.asked)}-{os.path.basename(path)}")
        return True


class TrashTest(TempCase):
    def test_moved_to_the_trash(self):
        f = self.file("work/old.txt")
        trash = FakeTrash(self.tmp / "trash")
        self.assertEqual(L.move_to_trash(str(f), trash), "trashed")
        self.assertFalse(f.exists())
        self.assertEqual(os.listdir(self.tmp / "trash"), ["1-old.txt"])

    def test_a_link_goes_itself_never_what_it_points_to(self):
        target = self.folder("work/Real")
        self.file("work/Real/keep.txt")
        link = self.tmp / "work" / "Shortcut"
        os.symlink(target, link)
        trash = FakeTrash(self.tmp / "trash")
        self.assertEqual(L.move_to_trash(str(link), trash), "trashed")
        self.assertEqual(trash.asked, [str(link)])           # the link's path, not resolved
        self.assertEqual(os.listdir(target), ["keep.txt"])
        self.assertTrue(os.path.islink(self.tmp / "trash" / "1-Shortcut"))

    def test_already_gone(self):
        trash = FakeTrash(self.tmp / "trash")
        self.assertEqual(L.move_to_trash(str(self.tmp / "nothing"), trash), "gone")
        self.assertEqual(trash.asked, [])

    def test_no_trash_here_means_ask(self):
        f = self.file("work/old.txt")
        self.assertEqual(L.move_to_trash(str(f), FakeTrash(self.tmp / "trash", works=False)),
                         "no-trash")
        self.assertTrue(f.exists())

    def test_a_trash_that_fails_counts_as_none(self):
        f = self.file("work/old.txt")

        def broken(_path):
            raise RuntimeError("no trash for you")
        self.assertEqual(L.move_to_trash(str(f), broken), "no-trash")
        self.assertTrue(f.exists())

    def test_gone_meanwhile(self):
        f = self.file("work/old.txt")

        def vanish(path):
            os.remove(path)
            return False
        self.assertEqual(L.move_to_trash(str(f), vanish), "gone")

    @unittest.skipIf(ROOT_USER, "root may write anywhere")
    def test_a_folder_you_cant_change_is_an_error_not_a_question(self):
        f = self.file("locked/old.txt")
        (self.tmp / "locked").chmod(0o555)
        self.addCleanup((self.tmp / "locked").chmod, 0o755)
        with self.assertRaises(L.ChangeError) as cm:
            L.move_to_trash(str(f), FakeTrash(self.tmp / "trash", works=False))
        self.assertIn("isn't allowed", str(cm.exception))

    def test_a_read_only_drive_is_an_error_not_a_question(self):
        f = self.file("work/old.txt")
        ro = SimpleNamespace(f_flag=os.ST_RDONLY)
        with mock.patch("ftptus.localfs.os.statvfs", return_value=ro), \
                self.assertRaises(L.ChangeError) as cm:
            L.move_to_trash(str(f), FakeTrash(self.tmp / "trash", works=False))
        self.assertEqual(str(cm.exception), "This drive can only be read, not changed.")

    def test_qt_is_never_given_a_name_that_isnt_utf8(self):
        if not takes_undecodable_names(self.tmp):
            self.skipTest("this filesystem refuses names that aren't UTF-8")
        # Qt would turn the bad bytes into U+FFFD and could reach another file.
        bad = os.fsencode(str(self.tmp)) + b"/bad-\xff.mkv"
        open(bad, "wb").close()
        lookalike = self.file("bad-�.mkv")
        with mock.patch("PySide6.QtCore.QFile.moveToTrash") as qt:
            self.assertFalse(L.qt_trash(os.fsdecode(bad)))
        qt.assert_not_called()
        self.assertTrue(os.path.exists(bad) and lookalike.exists())


@linux_only    # macOS's trash is always the user's own ~/.Trash, whatever HOME says
class RealQtTrashTest(TempCase):
    """Qt's own trash, with the home folder and XDG_DATA_HOME pointed into
    the test's folder (so the trash is the test's): files and links."""

    def setUp(self):
        super().setUp()
        try:
            from PySide6.QtCore import QDir, QStorageInfo
        except ImportError:
            self.skipTest("PySide6 isn't installed")
        home = self.folder("home")
        self.folder("home/data")
        env = {"HOME": str(home), "XDG_DATA_HOME": str(home / "data")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.work = self.folder("work")
        # Only when the files are on the home folder's drive does Qt use
        # $XDG_DATA_HOME/Trash; anywhere else it would make a trash at that
        # drive's top, outside the test's folder.  Never let it.
        if QStorageInfo(QDir.home()) != QStorageInfo(str(self.work)) \
                or QDir.homePath() != str(home):
            self.skipTest("the test folder isn't where Qt would look for the home folder")
        self.trash = home / "data" / "Trash"

    def test_a_file_goes_to_the_trash_with_its_info(self):
        f = self.file("work/holiday.mkv", 10)
        self.assertEqual(L.move_to_trash(str(f)), "trashed")
        self.assertFalse(f.exists())
        self.assertEqual(os.listdir(self.trash / "files"), ["holiday.mkv"])
        info = (self.trash / "info" / "holiday.mkv.trashinfo").read_text()
        self.assertIn("[Trash Info]", info)

    def test_a_link_goes_itself_and_what_it_points_to_stays(self):
        target = self.folder("work/Real")
        self.file("work/Real/keep.txt")
        os.symlink(target, self.work / "Shortcut")
        os.symlink(self.work / "nowhere", self.work / "Broken")
        self.assertEqual(L.move_to_trash(str(self.work / "Shortcut")), "trashed")
        self.assertEqual(L.move_to_trash(str(self.work / "Broken")), "trashed")
        self.assertEqual(os.listdir(target), ["keep.txt"])
        self.assertTrue(os.path.islink(self.trash / "files" / "Shortcut"))
        self.assertEqual(os.listdir(self.work), ["Real"])


class DeletePermanentlyTest(TempCase):
    def test_a_file_and_a_folder_with_everything_in_it(self):
        f = self.file("a.txt")
        self.file("Show/Season 1/e1.mkv", 10)
        self.file("Show/notes.txt")
        L.delete_permanently(str(f))
        L.delete_permanently(str(self.tmp / "Show"))
        self.assertEqual(os.listdir(self.tmp), [])

    def test_a_link_is_deleted_itself_never_what_it_points_to(self):
        target = self.folder("Real")
        self.file("Real/keep.txt")
        os.symlink(target, self.tmp / "Shortcut")
        os.symlink(self.tmp / "nowhere", self.tmp / "Broken")
        L.delete_permanently(str(self.tmp / "Shortcut"))
        L.delete_permanently(str(self.tmp / "Broken"))
        self.assertEqual(os.listdir(self.tmp), ["Real"])
        self.assertEqual(os.listdir(target), ["keep.txt"])

    def test_links_inside_a_folder_are_removed_not_followed(self):
        outside = self.folder("Outside")
        self.file("Outside/keep.txt")
        self.folder("Doomed")
        os.symlink(outside, self.tmp / "Doomed" / "link to outside")
        L.delete_permanently(str(self.tmp / "Doomed"))
        self.assertEqual(os.listdir(self.tmp), ["Outside"])
        self.assertEqual(os.listdir(outside), ["keep.txt"])

    def test_already_gone_is_fine(self):
        L.delete_permanently(str(self.tmp / "nothing"))

    @unittest.skipIf(ROOT_USER, "root may write anywhere")
    def test_what_can_be_deleted_is_and_the_rest_is_explained(self):
        self.file("Mixed/free.txt")
        self.file("Mixed/locked/stuck.txt")
        (self.tmp / "Mixed" / "locked").chmod(0o555)
        self.addCleanup(lambda: (self.tmp / "Mixed" / "locked").exists()
                        and (self.tmp / "Mixed" / "locked").chmod(0o755))
        with self.assertRaises(L.ChangeError) as cm:
            L.delete_permanently(str(self.tmp / "Mixed"))
        self.assertTrue(str(cm.exception).startswith("Some things inside couldn't be deleted. "))
        self.assertFalse((self.tmp / "Mixed" / "free.txt").exists())
        self.assertTrue((self.tmp / "Mixed" / "locked" / "stuck.txt").exists())


class SelectionMoveTest(unittest.TestCase):
    def e(self, path, is_dir=False):
        return L.LocalEntry(os.path.basename(path), path, is_dir)

    def test_a_ticked_item_stays_ticked_under_its_new_name(self):
        sel = L.Selection()
        live = sel.folder("/dl")
        sel.set("/dl", [self.e("/dl/old.mkv"), self.e("/dl/other.mkv")], True)
        self.assertTrue(sel.move("/dl/old.mkv", "/dl/new.mkv"))
        self.assertIs(sel.folder("/dl"), live)            # the list's live dict, still
        self.assertEqual(sel.paths(), ["/dl/new.mkv", "/dl/other.mkv"])
        self.assertEqual(sel.folder("/dl")["/dl/new.mkv"].name, "new.mkv")

    def test_ticks_inside_a_renamed_folder_follow_it(self):
        sel = L.Selection()
        sel.set("/dl", [self.e("/dl/Show", True)], True)
        sel.set("/dl/Show/S1", [self.e("/dl/Show/S1/e1.mkv")], True)
        sel.set("/dl/Showcase", [self.e("/dl/Showcase/x.mkv")], True)   # a name that starts the same
        sel.move("/dl/Show", "/dl/Show (2024)")
        self.assertTrue(sel.is_ticked("/dl/Show (2024)"))
        self.assertTrue(sel.is_ticked("/dl/Show (2024)/S1/e1.mkv"))
        self.assertTrue(sel.is_ticked("/dl/Showcase/x.mkv"))
        self.assertFalse(sel.is_ticked("/dl/Show/S1/e1.mkv"))
        self.assertEqual(sel.folder("/dl/Show (2024)/S1")["/dl/Show (2024)/S1/e1.mkv"].path,
                         "/dl/Show (2024)/S1/e1.mkv")

    def test_nothing_ticked_nothing_changes(self):
        sel = L.Selection()
        sel.set("/dl", [self.e("/dl/a")], True)
        self.assertFalse(sel.move("/dl/b", "/dl/c"))
        self.assertFalse(sel.move("/dl/a", "/dl/a"))
        self.assertEqual(sel.paths(), ["/dl/a"])


# ---- the backend ----------------------------------------------------------------------------
class BackendTest(TempCase):
    def test_lists_with_free_space_and_drive(self):
        self.file("a.txt", 3)
        backend = L.LocalBackend()
        with mock.patch("ftptus.fsinfo.free_bytes", return_value=5_000_000_000), \
                mock.patch("ftptus.places.drive_name", return_value="This computer"), \
                mock.patch("ftptus.fsinfo.fstype", return_value="ext4"):
            listing = backend.list_folder(str(self.tmp))
        self.assertEqual([e.name for e in listing.entries], ["a.txt"])
        self.assertEqual((listing.free, listing.drive), (5_000_000_000, "This computer"))
        self.assertFalse(listing.network)

    def test_network_shares_are_recognised(self):
        backend = L.LocalBackend()
        for kind, want in (("nfs4", True), ("cifs", True), ("fuse.sshfs", True),
                           ("ext4", False), ("ntfs3", False)):
            with self.subTest(kind=kind), mock.patch("ftptus.fsinfo.fstype", return_value=kind):
                self.assertIs(backend.is_network("/mnt/x"), want)
        with mock.patch("ftptus.fsinfo.fstype", side_effect=OSError("stuck")):
            self.assertFalse(backend.is_network("/mnt/x"))

    def test_errors_come_back_as_list_errors(self):
        backend = L.LocalBackend()
        with mock.patch.object(backend, "missing_drive", return_value="Media"):
            with self.assertRaises(L.ListError) as cm:
                backend.list_folder(str(self.tmp / "TV"))
        self.assertEqual(cm.exception.kind, "unplugged")
        with mock.patch.object(backend, "missing_drive", return_value=""):
            with self.assertRaises(L.ListError) as cm:
                backend.list_folder(str(self.tmp / "TV"))
        self.assertEqual(cm.exception.kind, "missing")

    def test_free_space_failure_is_unknown(self):
        with mock.patch("ftptus.fsinfo.free_bytes", side_effect=OSError("stuck")):
            self.assertEqual(L.LocalBackend().free_space(str(self.tmp)), (None, ""))

    def test_listing_says_which_filesystem(self):
        self.file("a.txt")
        backend = L.LocalBackend()
        with mock.patch("ftptus.fsinfo.free_bytes", return_value=1), \
                mock.patch("ftptus.places.drive_name", return_value="Media"), \
                mock.patch("ftptus.fsinfo.fstype", return_value="exFAT"):
            self.assertEqual(backend.list_folder(str(self.tmp)).fstype, "exfat")
        for kind, want in (("unknown", ""), ("btrfs", "btrfs")):
            with self.subTest(kind=kind), mock.patch("ftptus.fsinfo.fstype", return_value=kind):
                self.assertEqual(backend.fs_type(str(self.tmp)), want)
        with mock.patch("ftptus.fsinfo.fstype", side_effect=OSError("stuck")):
            self.assertEqual(backend.fs_type(str(self.tmp)), "")

    def test_changes_go_through_the_backend_and_its_trash(self):
        backend = L.LocalBackend()
        seen = []
        backend.trasher = lambda p: seen.append(p) or os.remove(p) or True
        made = backend.make_folder(str(self.tmp), "Season 2")
        self.assertTrue(os.path.isdir(made))
        moved = backend.rename(str(self.tmp), "Season 2", "Season 3")
        self.assertEqual(moved, str(self.tmp / "Season 3"))
        f = self.file("old.txt")
        self.assertEqual(backend.move_to_trash(str(f)), "trashed")
        self.assertEqual(seen, [str(f)])
        backend.delete(moved)
        self.assertFalse(os.path.lexists(moved))
        self.assertIs(L.LocalBackend.trasher, L.LocalBackend().trasher)   # the default is Qt's
        self.assertIs(L.LocalBackend().trasher, L.qt_trash)


if __name__ == "__main__":
    unittest.main()
