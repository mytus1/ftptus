"""New folder, rename and delete on the server, with fakes only.

The rules both connections follow (remote_ops): which paths and names may
be touched, what is said; SftpBackend and FtpBackend against in-memory
servers (one whose rename replaces things, one whose MLSD follows links,
hostile names, errors half-way); and the window's side: what it refuses
while a transfer uses an item, and what it does with each answer.  No
network, no widgets.
"""
from __future__ import annotations

import asyncio
import ftplib
import logging
import stat as statmod
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import asyncssh
from PySide6.QtCore import QCoreApplication

from ftptus import ftp as ftp_mod
from ftptus import remote_ops as ops
from ftptus import sftp as sftp_mod
from ftptus.ftp import FtpBackend, _ListingParser, _list_link_names, _sendable_name
from ftptus.jobs import Job, Phase
from ftptus.sftp import RemoteEntry, SftpBackend
from ftptus.ui import main_window as mw
from ftptus.ui.item_dialogs import delete_question, stem_length

APP = QCoreApplication.instance() or QCoreApplication([])
MODES = {"d": statmod.S_IFDIR | 0o755, "f": statmod.S_IFREG | 0o644,
         "l": statmod.S_IFLNK | 0o777}


# ---- the rules ----------------------------------------------------------------------
class Rules(unittest.TestCase):
    def test_only_safe_absolute_paths_and_never_the_top(self):
        self.assertEqual(ops.target("/srv/files/a.mkv"), "/srv/files/a.mkv")
        self.assertEqual(ops.target("/srv//files/"), "/srv/files")
        for bad in ("", "relative", "/srv/../etc", "/srv/a\nb", "/srv/rtl‮gpj.exe",
                    "/srv/./x", None, b"/srv"):
            with self.subTest(bad=bad), self.assertRaises(ops.OpError) as caught:
                ops.target(bad)
            self.assertIn("can't use", caught.exception.message)
        for top in ("/", "//"):
            with self.assertRaises(ops.OpError) as caught:
                ops.target(top)
            self.assertEqual(caught.exception.message, "The top of the server (“/”) can't be changed.")

    def test_new_names_in_plain_words(self):
        self.assertEqual(ops.name_problem("Season 2"), "")
        self.assertEqual(ops.name_problem(".hidden"), "")
        cases = {"": "Type a name.", "   ": "Type a name.", "a/b": "A name can't contain “/”.",
                 "..": "A name can't be “.” or “..”.", ".": "A name can't be “.” or “..”.",
                 "a\tb": "A name can't contain line breaks, tabs or other hidden characters.",
                 "a\nb": "A name can't contain line breaks, tabs or other hidden characters.",
                 "x‮gpj.exe": "A name can't contain characters that change the direction of text.",
                 " lead": "A name can't start or end with a space.",
                 "é" * 200: "That name is too long."}
        for name, words in cases.items():
            with self.subTest(name=name):
                self.assertEqual(ops.name_problem(name), words)
        self.assertEqual(ops.new_name("ok.txt"), "ok.txt")
        with self.assertRaises(ops.OpError):
            ops.new_name("a/b")

    def test_paths(self):
        self.assertEqual(ops.outermost(["/a/b", "/a", "/c", "/a", "/ab"]), ["/a", "/c", "/ab"])
        self.assertEqual(ops.renamed_path("/srv/a.txt", "b.txt"), "/srv/b.txt")
        self.assertEqual(ops.renamed_path("/a.txt", "b.txt"), "/b.txt")
        self.assertEqual(ops.renamed_path(None, "b"), "")
        self.assertTrue(ops.is_under("/a/b", "/a") and ops.is_under("/a", "/a"))
        self.assertFalse(ops.is_under("/ab", "/a"))
        self.assertTrue(ops.is_under("/x", "/"))

    def test_names_are_shown_safely(self):
        self.assertEqual(ops.shown("esc\x1b[31m"), "esc�[31m")
        self.assertEqual(ops.shown("rtl‮gpj.exe"), "rtl�gpj.exe")
        self.assertEqual(ops.shown(b"\xff\xfeok"), "��ok")
        long = ops.shown("x" * 300)
        self.assertEqual(len(long), 60)
        self.assertIn("…", long)
        self.assertEqual(ops.server_said("550  Permission\r\ndenied."),
                         "the server said “550 Permission denied”")

    def test_what_a_stopped_delete_says(self):
        plan = ops.DeletePlan(["/s/a.txt", "/s/Show", "/s/b.txt"])
        plan.steps = [ops.Step("/s/a.txt", False, 0), ops.Step("/s/Show/1.mkv", False, 1),
                      ops.Step("/s/Show/2.mkv", False, 1), ops.Step("/s/Show", True, 1),
                      ops.Step("/s/b.txt", False, 2)]
        self.assertEqual(ops.step_failed(plan, plan.steps[0], ops.PERMISSION),
                         "Couldn't delete “a.txt”: the server didn't allow it. Nothing was deleted.")
        plan.finished(plan.steps[0])
        self.assertEqual(plan.gone, [0])
        self.assertEqual(ops.step_failed(plan, plan.steps[1], ops.LOST),
                         "Couldn't delete “Show/1.mkv”: the connection to the server dropped. "
                         "1 of the 3 items was deleted; the rest is still on the server.")
        plan.finished(plan.steps[1])
        self.assertEqual(ops.step_failed(plan, plan.steps[2], ops.MISSING),
                         "Couldn't delete “Show/2.mkv”: it isn't on the server any more. 1 of the "
                         "3 items and part of “Show” were deleted; the rest is still on the server.")
        one = ops.DeletePlan(["/s/Show"], [ops.Step("/s/Show/1.mkv", False, 0),
                                            ops.Step("/s/Show", True, 0)])
        one.finished(one.steps[0])
        self.assertTrue(ops.step_failed(one, one.steps[1], "x").endswith(
            "Part of “Show” was deleted; the rest is still on the server."))
        with mock.patch.object(ops, "DELETE_TIME_LIMIT", 7200):
            self.assertEqual(ops.too_slow_deleting(one, one.steps[1]),
                             "Deleting took longer than 120 minutes, so it stopped. Part of "
                             "“Show” was deleted; the rest is still on the server.")
        self.assertEqual(ops.too_many("/s/Show"),
                         f"“Show” holds more than {ops.DELETE_MAX_ITEMS:,} items: too many to "
                         "delete from here. Nothing was deleted.")
        self.assertIn("(“bad�name”)", ops.unsendable("/s/Show", b"bad\nname"))

    def test_dialog_words(self):
        self.assertEqual(delete_question(["Season 1"]), "Delete “Season 1” from the server?")
        self.assertEqual(delete_question(["a", "b", "c"]), "Delete 3 items from the server?")
        self.assertEqual(delete_question(["x\x1b"]), "Delete “x�” from the server?")
        self.assertEqual(stem_length("Episode 1.mkv", False), len("Episode 1"))
        self.assertEqual(stem_length("archive.tar.gz", False), len("archive.tar"))
        self.assertEqual(stem_length(".bashrc", False), len(".bashrc"))
        self.assertEqual(stem_length("Show.S01", True), len("Show.S01"))


# ---- SFTP, against an in-memory server ----------------------------------------------------
class FakeFiles:
    """An SFTP client over {bytes path: ("d",) | ("f",) | ("l", target)}.

    rename_replaces: the server's plain rename replaces what is there (as
    asyncssh's own server does for a dangling link, and others for
    anything).  ignore_case: names are found whatever their case.  deny:
    paths whose removal is refused.  Every request is in `calls`."""

    def __init__(self, items: dict, *, rename_replaces=False, ignore_case=False,
                 plain_rename_fails=False, deny=(), hostile=None):
        self.items = {self._b(k): v for k, v in items.items()}
        self.rename_replaces = rename_replaces
        self.ignore_case = ignore_case
        self.plain_rename_fails = plain_rename_fails
        self.deny = {self._b(p) for p in deny}
        self.hostile = hostile or {}            # folder -> extra raw names it lists
        self.calls: list[tuple] = []

    @staticmethod
    def _b(path) -> bytes:
        return path if isinstance(path, bytes) else path.encode("utf-8", "surrogateescape")

    def _find(self, path: bytes):
        if path in self.items:
            return path
        if self.ignore_case:
            for key in self.items:
                if key.lower() == path.lower():
                    return key
        return None

    async def lstat(self, path):
        path = self._b(path)
        self.calls.append(("lstat", path))
        key = self._find(path)
        if key is None:
            raise asyncssh.SFTPNoSuchFile("no such file")
        return asyncssh.SFTPAttrs(permissions=MODES[self.items[key][0]])

    async def scandir(self, path):
        path = self._b(path)
        self.calls.append(("scandir", path))
        if self.items.get(path, ("?",))[0] != "d":
            raise asyncssh.SFTPNoSuchFile("not a folder")
        for name in (b".", b".."):
            yield asyncssh.SFTPName(name, attrs=asyncssh.SFTPAttrs(permissions=MODES["d"]))
        prefix = path + b"/"
        for key, value in list(self.items.items()):
            if key.startswith(prefix) and b"/" not in key[len(prefix):]:
                yield asyncssh.SFTPName(key[len(prefix):],
                                        attrs=asyncssh.SFTPAttrs(permissions=MODES[value[0]]))
        for raw in self.hostile.get(path, ()):
            yield asyncssh.SFTPName(raw, attrs=asyncssh.SFTPAttrs(permissions=MODES["f"]))

    async def mkdir(self, path):
        path = self._b(path)
        self.calls.append(("mkdir", path))
        if self._find(path) is not None:
            raise asyncssh.SFTPFailure("exists")
        self.items[path] = ("d",)

    async def rename(self, old, new, flags=0):
        old, new = self._b(old), self._b(new)
        self.calls.append(("rename", old, new))
        if self.plain_rename_fails:
            raise asyncssh.SFTPFailure("Failure")
        if self._find(new) is not None and not self.rename_replaces:
            raise asyncssh.SFTPFailure("exists")
        self._move(old, new)

    async def posix_rename(self, old, new):
        old, new = self._b(old), self._b(new)
        self.calls.append(("posix_rename", old, new))
        self._move(old, new)

    def _move(self, old, new):
        key = self._find(old)
        for k in [k for k in self.items if k == key or k.startswith(key + b"/")]:
            self.items[new + k[len(key):]] = self.items.pop(k)

    async def remove(self, path):
        path = self._b(path)
        self.calls.append(("remove", path))
        if path in self.deny:
            raise asyncssh.SFTPPermissionDenied("Permission denied")
        if path not in self.items:
            raise asyncssh.SFTPNoSuchFile("no such file")
        if self.items[path][0] == "d":
            raise asyncssh.SFTPFailure("is a folder")
        del self.items[path]

    async def rmdir(self, path):
        path = self._b(path)
        self.calls.append(("rmdir", path))
        if path in self.deny:
            raise asyncssh.SFTPPermissionDenied("Permission denied")
        if any(k.startswith(path + b"/") for k in self.items):
            raise asyncssh.SFTPFailure("not empty")
        del self.items[path]

    def touched_under(self, path: bytes) -> list:
        """Requests that reached inside `path` (through a link, say)."""
        return [c for c in self.calls if any(isinstance(a, bytes) and a.startswith(path + b"/")
                                             for a in c[1:])]


def doomed_tree():
    return {"/srv": ("d",), "/srv/doomed": ("d",), "/srv/doomed/a.bin": ("f",),
            "/srv/doomed/sub": ("d",), "/srv/doomed/sub/deep": ("d",),
            "/srv/doomed/sub/deep/c.bin": ("f",), "/srv/doomed/esc\x1b[31m.txt": ("f",),
            b"/srv/doomed/\xff\xfe.bin": ("f",),
            "/srv/doomed/link": ("l", "/srv/keep"),            # a link to a folder outside
            "/srv/keep": ("d",), "/srv/keep/precious.txt": ("f",),
            "/srv/notes.txt": ("f",), "/srv/other.txt": ("f",)}


class SftpRules(unittest.TestCase):
    def setUp(self):
        self.backend = SftpBackend()
        self.addCleanup(self.backend.shutdown)
        quiet = logging.NullHandler()                   # "cut short" at a cap: expected here
        logging.getLogger("ftptus.sftp").addHandler(quiet)
        self.addCleanup(logging.getLogger("ftptus.sftp").removeHandler, quiet)

    def use(self, fake: FakeFiles) -> FakeFiles:
        async def op_sftp():
            return fake
        self.backend._op_sftp = op_sftp
        return fake

    def message(self, coro) -> str:
        try:
            return asyncio.run(coro)
        except ops.OpError as exc:
            return exc.message

    def test_deleting_removes_a_link_and_never_goes_through_it(self):
        fake = self.use(FakeFiles(doomed_tree()))
        self.assertEqual(self.message(self.backend._delete(["/srv/doomed"])), "")
        self.assertFalse(any(k.startswith(b"/srv/doomed") for k in fake.items))
        self.assertIn(b"/srv/keep/precious.txt", fake.items)
        self.assertEqual(fake.touched_under(b"/srv/doomed/link"), [])
        removed = [c[1] for c in fake.calls if c[0] in ("remove", "rmdir")]
        self.assertIn(b"/srv/doomed/link", removed)
        self.assertIn(b"/srv/doomed/\xff\xfe.bin", removed)      # not UTF-8: still deleted
        self.assertEqual(removed[-1], b"/srv/doomed")             # deepest first

    def test_a_name_that_cant_be_sent_back_stops_it_before_anything_goes(self):
        for raw in (b"a/b", b"nul\0", b"/etc"):        # ("." and ".." are skipped, as always)
            with self.subTest(raw=raw):
                fake = self.use(FakeFiles(doomed_tree(), hostile={b"/srv/doomed/sub": [raw]}))
                message = self.message(self.backend._delete(["/srv/doomed"]))
                self.assertTrue(message.startswith("“doomed” holds something whose name can't be "
                                                   "sent back to the server"), message)
                self.assertFalse([c for c in fake.calls if c[0] in ("remove", "rmdir")])

    def test_a_delete_stops_at_the_first_error(self):
        fake = self.use(FakeFiles(doomed_tree(), deny=["/srv/doomed/sub/deep/c.bin"]))
        message = self.message(self.backend._delete(["/srv/notes.txt", "/srv/doomed",
                                                     "/srv/other.txt"]))
        self.assertTrue(message.startswith("Couldn't delete “doomed/sub/deep/c.bin”: the server "
                                           "didn't allow it."), message)
        self.assertNotIn(b"/srv/notes.txt", fake.items)
        self.assertIn(b"/srv/other.txt", fake.items)               # after the error: untouched
        self.assertIn(b"/srv/doomed/sub", fake.items)

    def test_caps_and_missing_items_delete_nothing(self):
        fake = self.use(FakeFiles(doomed_tree()))
        with mock.patch.object(ops, "DELETE_MAX_ITEMS", 3):
            self.assertIn("holds more than 3 items", self.message(self.backend._delete(["/srv/doomed"])))
        self.assertEqual(self.message(self.backend._delete(["/srv/gone", "/srv/notes.txt"])),
                         "“gone” isn't on the server any more. Nothing was deleted.")
        self.assertFalse([c for c in fake.calls if c[0] in ("remove", "rmdir")])

    def test_something_already_gone_counts_as_deleted(self):
        fake = self.use(FakeFiles(doomed_tree()))
        real_remove = fake.remove

        async def remove(path):
            fake.items.pop(fake._b(path), None)            # someone else got there first
            return await real_remove(path)
        fake.remove = remove
        self.assertEqual(self.message(self.backend._delete(["/srv/doomed"])), "")

    def test_rename_never_replaces_even_where_the_server_would(self):
        fake = self.use(FakeFiles(doomed_tree(), rename_replaces=True))
        self.assertEqual(self.message(self.backend._rename("/srv/notes.txt", "other.txt")),
                         "There's already something called “other.txt” in /srv.")
        self.assertFalse([c for c in fake.calls if "rename" in c[0]])
        self.assertEqual(self.message(self.backend._rename("/srv/notes.txt", "new.txt")), "")
        self.assertIn(b"/srv/new.txt", fake.items)
        self.assertEqual(self.message(self.backend._rename("/srv/nope", "x")),
                         "“nope” isn't on the server any more.")

    def test_a_change_of_case_where_the_server_ignores_case(self):
        fake = self.use(FakeFiles(doomed_tree(), ignore_case=True))
        self.assertEqual(self.message(self.backend._rename("/srv/notes.txt", "Notes.txt")), "")
        self.assertIn(b"/srv/Notes.txt", fake.items)
        fake.items[b"/srv/OTHER.txt"] = ("f",)
        self.assertIn("already something called “OTHER.txt”",
                      self.message(self.backend._rename("/srv/other.txt", "OTHER.txt")))

    def test_posix_rename_only_once_the_name_was_seen_free(self):
        fake = self.use(FakeFiles(doomed_tree(), plain_rename_fails=True))
        self.assertEqual(self.message(self.backend._rename("/srv/notes.txt", "new.txt")), "")
        kinds = [c[0] for c in fake.calls]
        self.assertEqual(kinds[-3:], ["rename", "lstat", "posix_rename"])   # looked again first
        self.assertEqual(fake.calls[-2], ("lstat", b"/srv/new.txt"))

    def test_make_folder_never_on_a_taken_name(self):
        fake = self.use(FakeFiles(doomed_tree()))
        self.assertEqual(self.message(self.backend._make_folder("/srv/notes.txt")),
                         "There's already something called “notes.txt” in /srv.")
        self.assertNotIn("mkdir", [c[0] for c in fake.calls])
        self.assertEqual(self.message(self.backend._make_folder("/srv/New")), "")
        self.assertEqual(fake.items[b"/srv/New"], ("d",))
        self.assertIn("can't be changed", self.message(self.backend._make_folder("/")))

    def test_every_request_is_answered(self):
        got = []
        self.backend.file_op_done.connect(lambda op, paths, msg: got.append((op, paths, msg)))
        self.backend.make_folder("/srv/x")                  # not connected
        self.backend.rename("/srv/a", "b")
        self.backend.delete(["/srv/c"])
        end = time.monotonic() + 5
        while len(got) < 3 and time.monotonic() < end:
            APP.processEvents()
            time.sleep(0.01)
        self.assertEqual(got, [("mkdir", ["/srv/x"], ops.NOT_CONNECTED),
                               ("rename", ["/srv/a", "/srv/b"], ops.NOT_CONNECTED),
                               ("delete", ["/srv/c"], ops.NOT_CONNECTED)])


# ---- FTP, against an in-memory server --------------------------------------------------------
class FakeFtpServer:
    """FTP over {path: kind} (kind "d", "f", or "l" for a link to a folder
    that, as on pyftpdlib, MLSD calls a folder and only LIST shows as a
    link).  `ftp` takes the commands; `children` is _Session.children."""

    def __init__(self, items: dict[str, str], *, deny=(), rnto_replaces=True, links=None):
        self.items = dict(items)
        self.links = dict(links or {"/doomed/link": "/keep"})
        self.deny = set(deny)
        self.rnto_replaces = rnto_replaces
        self.commands: list[str] = []
        self.listed: list[str] = []
        self.broken = self.aborted = False
        self.last_used = 0.0
        self._rnfr = None
        self.ftp = SimpleNamespace(voidcmd=self.voidcmd, sendcmd=self.sendcmd)

    def children(self, folder, deadline, limit):
        self.listed.append(folder)
        real = self.links.get(folder, folder)     # listing a link lists what it points at
        if self.items.get(real) != "d":
            raise ftplib.error_perm("550 No such file or directory.")
        parser = _ListingParser(folder, True, permissive=True)
        prefix = "/" if real == "/" else real + "/"
        for path, kind in self.items.items():
            if path.startswith(prefix) and path != real and "/" not in path[len(prefix):]:
                name = path[len(prefix):]
                path = ops.child(folder, name)
                if not _sendable_name(name):
                    parser.refused.append(name)
                    continue
                parser.entries.append(RemoteEntry(name, path, kind in ("d", "l")))
                if kind == "l":
                    parser.links.add(name)
        for entry in parser.entries:
            if entry.name in parser.links:
                entry.is_dir, entry.is_link = False, True
        return parser

    def sendcmd(self, line):
        self.commands.append(line)
        cmd, _, arg = line.partition(" ")
        if cmd == "RNFR":
            if arg not in self.items:
                raise ftplib.error_perm("550 No such file or directory.")
            self._rnfr = arg
            return "350 Ready for destination name."
        raise AssertionError(line)

    def voidcmd(self, line):
        self.commands.append(line)
        cmd, _, arg = line.partition(" ")
        if arg in self.deny:
            raise ftplib.error_perm("550 Permission denied.")
        if cmd == "MKD":
            if arg in self.items:
                raise ftplib.error_perm("550 File exists.")
            if self.items.get(ops.parent_of(arg)) != "d":
                raise ftplib.error_perm("550 No such file or directory.")
            self.items[arg] = "d"
        elif cmd == "DELE":
            if self.items.get(arg) == "d":
                raise ftplib.error_perm("550 Is a directory.")
            if arg not in self.items:
                raise ftplib.error_perm("550 No such file or directory.")
            del self.items[arg]
        elif cmd == "RMD":
            if any(p.startswith(arg + "/") for p in self.items):
                raise ftplib.error_perm("550 Directory not empty.")
            del self.items[arg]
        elif cmd == "RNTO":
            old, self._rnfr = self._rnfr, None
            for p in [p for p in self.items if p == old or p.startswith(old + "/")]:
                self.items[arg + p[len(old):]] = self.items.pop(p)
        else:
            raise AssertionError(line)
        return "250 OK"


def ftp_tree():
    return {"/": "d", "/doomed": "d", "/doomed/a.bin": "f", "/doomed/sub": "d",
            "/doomed/sub/c.bin": "f", "/doomed/tab\tname": "f", "/doomed/link": "l",
            "/keep": "d", "/keep/precious.txt": "f", "/notes.txt": "f", "/other.txt": "f"}


class FtpRules(unittest.TestCase):
    def setUp(self):
        self.backend = FtpBackend()
        self.addCleanup(self.backend.shutdown)

    def message(self, call, *args) -> str:
        try:
            return call(*args)
        except ops.OpError as exc:
            return exc.message

    def test_a_link_mlsd_calls_a_folder_is_removed_never_entered(self):
        server = FakeFtpServer(ftp_tree())
        self.assertEqual(self.message(self.backend._delete, server, ["/doomed"]), "")
        self.assertNotIn("/doomed/link", server.listed)
        self.assertIn("DELE /doomed/link", server.commands)
        self.assertNotIn("DELE /doomed/link/precious.txt", server.commands)
        self.assertIn("DELE /doomed/tab\tname", server.commands)
        self.assertEqual(server.commands[-1], "RMD /doomed")
        self.assertIn("/keep/precious.txt", server.items)

    def test_rename_never_replaces(self):
        server = FakeFtpServer(ftp_tree())
        self.assertEqual(self.message(self.backend._rename, server, "/notes.txt", "other.txt"),
                         "There's already something called “other.txt” in /.")
        self.assertFalse([c for c in server.commands if c.startswith(("RNFR", "RNTO"))])
        self.assertEqual(self.message(self.backend._rename, server, "/notes.txt", "new.txt"), "")
        self.assertEqual(server.commands[-2:], ["RNFR /notes.txt", "RNTO /new.txt"])
        self.assertIn("ends with a space",
                      self.message(self.backend._rename, server, "/other.txt ", "x"))

    def test_make_folder(self):
        server = FakeFtpServer(ftp_tree())
        self.assertEqual(self.message(self.backend._make_folder, server, "/New"), "")
        self.assertEqual(self.message(self.backend._make_folder, server, "/notes.txt"),
                         "There's already something called “notes.txt” in /.")
        self.assertIn("isn't on the server any more",
                      self.message(self.backend._make_folder, server, "/nope/x"))

    def test_a_delete_stops_at_the_first_error_and_marks_nothing_broken(self):
        server = FakeFtpServer(ftp_tree(), deny={"/doomed/sub/c.bin"})
        message = self.message(self.backend._delete, server, ["/notes.txt", "/doomed", "/other.txt"])
        self.assertTrue(message.startswith("Couldn't delete “doomed/sub/c.bin”: the server didn't "
                                           "allow it."), message)
        self.assertIn("/other.txt", server.items)
        self.assertNotIn("/notes.txt", server.items)
        self.assertFalse(server.broken)

    def test_a_dropped_connection_is_said_and_marked(self):
        server = FakeFtpServer(ftp_tree())

        def gone(line):
            raise EOFError
        server.ftp.voidcmd = gone
        message = self.message(self.backend._delete, server, ["/notes.txt"])
        self.assertEqual(message, "Couldn't delete “notes.txt”: the connection to the server "
                                  "dropped. Nothing was deleted.")
        self.assertTrue(server.broken)

    def test_names_ftp_cant_carry_stop_it_before_anything_goes(self):
        items = ftp_tree()
        items["/doomed/nl\nname"] = "f"
        server = FakeFtpServer(items)
        message = self.message(self.backend._delete, server, ["/doomed"])
        self.assertIn("can't be sent back to the server", message)
        self.assertFalse([c for c in server.commands if c.startswith(("DELE", "RMD"))])

    def test_parsing_for_a_delete(self):
        parser = _ListingParser("/f", False, permissive=True)
        parser.feed(b"lrwxrwxrwx 1 u g 4 Mar  3 12:34 a -> b -> c\r\n"
                    b"-rw-r--r-- 1 u g 1 Mar  3 12:34 esc\x1b[1m\r\n"
                    b"-rw-r--r-- 1 u g 1 Mar  3 12:34 bad\xffname\r\n"
                    b"drwxr-xr-x 2 u g 4096 Mar  3 12:34 dir\r\n")
        parser.finish()
        self.assertEqual({e.name for e in parser.entries}, {"a", "esc\x1b[1m", "dir"})
        self.assertEqual(parser.links, {"a -> b -> c", "a -> b", "a"})
        self.assertEqual(len(parser.refused), 1)                 # not UTF-8: can't be sent
        self.assertEqual(_list_link_names("drwx------ 2 u g 1 Mar  3 12:34 x"), [])
        for bad in ("", ".", "..", "a/b", "a\rb", "a\nb", "nul\0", "x" * 2000):
            self.assertFalse(_sendable_name(bad), bad)
        self.assertTrue(_sendable_name("tab\there") and _sendable_name(" lead"))

    def test_reasons(self):
        self.assertEqual(ftp_mod._op_reason(ftplib.error_perm("550 Permission denied.")), ops.PERMISSION)
        self.assertEqual(ftp_mod._op_reason(ftplib.error_perm("550 No such file.")), ops.MISSING)
        self.assertEqual(ftp_mod._op_reason(ftplib.error_temp("421 Timeout.")), ops.LOST)
        self.assertEqual(ftp_mod._op_reason(ftplib.error_perm("553 Odd name.")),
                         "the server said “553 Odd name”")
        self.assertEqual(sftp_mod._op_reason(asyncssh.SFTPPermissionDenied("x")), ops.PERMISSION)
        self.assertEqual(sftp_mod._op_reason(asyncssh.SFTPConnectionLost("x")), ops.LOST)


# ---- the window's side ------------------------------------------------------------------------
SERVER = ("sftp", "sftp.example.com", "22", "user")


def fake_window(jobs=()):
    """What MainWindow's server-change methods use, and nothing else."""
    w = SimpleNamespace()
    w.manager = SimpleNamespace(jobs=list(jobs))
    w._server_ops = []
    w._current_server_key = lambda: SERVER
    w._being_deleted = lambda path: mw.MainWindow._being_deleted(w, path)
    w.server_busy_reason = lambda path: mw.MainWindow.server_busy_reason(w, path)
    w.browser = mock.MagicMock()
    w.browser.current_path.return_value = "/srv"
    w.backend = mock.MagicMock()
    w.backend.is_connected = True
    w._flash = mock.MagicMock()
    w._forget_changed_sizes = mock.MagicMock()
    w._sync_upload_target = mock.MagicMock()
    w._ask_delete = mock.MagicMock(return_value=True)
    w._send_server_op = lambda op, paths: mw.MainWindow._send_server_op(w, op, paths)
    return w


def job(remote, phase=Phase.DOWNLOADING, upload=False, host="sftp.example.com", **kw):
    j = Job(name=remote.rsplit("/", 1)[-1], remote_path=remote, is_dir=False,
            destination=kw.pop("destination", "/home/user/Downloads"),
            direction="upload" if upload else "download", **kw)
    j.protocol, j.host, j.port, j.user = "sftp", host, 22, "user"
    j.phase = phase
    return j


class WindowSide(unittest.TestCase):
    def test_busy_words(self):
        after = " Pause or remove that transfer first."
        self.assertEqual(mw.busy_reason("/srv/a.mkv", "/srv/a.mkv"),
                         "“a.mkv” is being transferred." + after)
        self.assertEqual(mw.busy_reason("/srv", "/srv/Show/e1.mkv"),
                         "“srv” holds “e1.mkv”, which is being transferred." + after)
        self.assertEqual(mw.busy_reason("/srv/Show/e1.mkv", "/srv/Show"),
                         "“e1.mkv” is being transferred, as part of “Show”." + after)
        self.assertEqual(mw.busy_reason("/srv/Show 2", "/srv/Show"), "")
        self.assertEqual(mw.busy_reason("/srv/x", ""), "")
        self.assertEqual(mw.what_items(["a"]), "“a”")
        self.assertEqual(mw.what_items(["a", "b"]), "2 items")

    def test_a_transfer_for_this_server_holds_its_items(self):
        w = fake_window([job("/srv/Show/e1.mkv"), job("/srv/up.mkv", Phase.QUEUED, upload=True,
                                                         local_source="/home/user/up.mkv"),
                         job("/srv/paused.mkv", Phase.PAUSED), job("/srv/done.mkv", Phase.DONE),
                         job("/srv/moving.mkv", Phase.MOVING),
                         job("/srv/elsewhere.mkv", host="other.example.com")])
        busy = mw.MainWindow.server_busy_reason
        self.assertTrue(busy(w, "/srv/Show").startswith("“Show” holds “e1.mkv”"))
        self.assertTrue(busy(w, "/srv/up.mkv").startswith("“up.mkv” is being transferred"))
        for free in ("/srv/paused.mkv", "/srv/done.mkv", "/srv/moving.mkv",
                     "/srv/elsewhere.mkv", "/srv/other"):
            self.assertEqual(busy(w, free), "", free)
        w._server_ops.append(("delete", ["/srv/doomed"]))
        self.assertEqual(busy(w, "/srv/doomed/x"), "“x” is being deleted. Wait for that to finish.")

    def test_this_computers_files_a_transfer_uses(self):
        down = job("/srv/Show", destination="/home/user/Downloads")
        staged = job("/srv/film.mkv", Phase.MOVING, destination="/media/disk/Films",
                     use_staging=True, staging_root="/home/user/.cache/ftptus/staging")
        up = job("/srv/up.mkv", Phase.QUEUED, upload=True, local_source="/home/user/Videos/up.mkv",
                 host="another.example.com")
        w = fake_window([down, staged, up, job("/srv/x", Phase.PAUSED,
                                               destination="/home/user/Paused")])
        local = mw.MainWindow.local_busy_reason
        self.assertTrue(local(w, "/home/user/Downloads/Show").startswith("“Show” is being transferred"))
        self.assertTrue(local(w, "/home/user/Downloads").startswith("“Downloads” holds “Show”"))
        self.assertTrue(local(w, "/home/user/Downloads/Show/e1.mkv").startswith("“e1.mkv” is being "
                                                                                 "transferred, as part"))
        self.assertTrue(local(w, "/media/disk/Films/film.mkv").startswith("“film.mkv” is being"))
        self.assertTrue(local(w, f"/home/user/.cache/ftptus/staging/{staged.id}").startswith(
            f"“{staged.id}” holds “film.mkv”"))
        self.assertTrue(local(w, "/home/user/Videos").startswith("“Videos” holds “up.mkv”"))
        for free in ("/home/user/Paused/x", "/home/user/Other", "relative", ""):
            self.assertEqual(local(w, free), "", free)

    def test_delete_asks_only_when_nothing_holds_the_items(self):
        w = fake_window([job("/srv/busy.mkv")])
        entries = [RemoteEntry("busy.mkv", "/srv/busy.mkv", False), RemoteEntry("a", "/srv/a", True)]
        mw.MainWindow._delete_on_server(w, entries)
        w._ask_delete.assert_not_called()
        w.backend.delete.assert_not_called()
        self.assertIn("is being transferred", w._flash.call_args.args[0])
        mw.MainWindow._delete_on_server(w, entries[1:])
        w._ask_delete.assert_called_once()
        w.backend.delete.assert_called_once_with(["/srv/a"])
        self.assertEqual(w._flash.call_args.args[0], "Deleting “a” from the server…")
        self.assertEqual(w._server_ops, [("delete", ["/srv/a"])])
        w._ask_delete.return_value = False
        mw.MainWindow._delete_on_server(w, [RemoteEntry("b", "/srv/b", False)])
        w.backend.delete.assert_called_once()                       # Cancel: nothing sent
        mw.MainWindow._delete_on_server(w, [RemoteEntry("/", "/", True)])
        self.assertEqual(w._ask_delete.call_count, 2)               # the top: not even asked

    def test_what_each_answer_does(self):
        w = fake_window()
        done = mw.MainWindow._on_file_op_done
        done(w, "delete", ["/srv/x"], "")                           # never asked: ignored
        w._flash.assert_not_called()
        w.browser.refresh_folders.assert_not_called()

        w._server_ops = [("delete", ["/srv/a", "/srv/Show"])]
        w.browser.current_path.return_value = "/srv/Show/Season 1"
        done(w, "delete", ["/srv/a", "/srv/Show"], "")
        w.browser.forget_deleted.assert_called_once_with(["/srv/a", "/srv/Show"])
        self.assertEqual(w._flash.call_args.args[0], "Deleted 2 items from the server")
        w.browser.refresh_folders.assert_called_with({"/srv"})
        w.browser.open_folder.assert_called_once_with("/srv")       # the folder shown went
        self.assertEqual(w._server_ops, [])

        w._server_ops = [("delete", ["/srv/b"])]
        w.browser.current_path.return_value = "/srv"
        done(w, "delete", ["/srv/b"], "Couldn't delete “b”: no.")
        self.assertEqual(w._flash.call_args.args[:2], ("Couldn't delete “b”: no.", "warning"))
        w.browser.forget_deleted.assert_called_once()               # not for a refused one

        w._server_ops = [("rename", ["/srv/Show", "/srv/Series"])]
        w.browser.current_path.return_value = "/srv/Show/Season 1"
        done(w, "rename", ["/srv/Show", "/srv/Series"], "")
        w.browser.move_ticks.assert_called_once_with("/srv/Show", "/srv/Series")
        w.browser.open_folder.assert_called_with("/srv/Series/Season 1")

        w._server_ops = [("mkdir", ["/srv/New"])]
        w.browser.current_path.return_value = "/srv"
        done(w, "mkdir", ["/srv/New"], "")
        w.browser.select_when_listed.assert_called_with("/srv/New")
        w.browser.refresh_folders.assert_called_with(["/srv"])


if __name__ == "__main__":
    unittest.main()
