"""The connection layer against a hostile server, with fakes only.

Covers: unsafe names left out of every listing (SFTP and the exec `find`
listing), listing and size-walk caps, symlinks never followed while
measuring, the home folder as the start folder, the rclone import, the
notify-send command line, and host/credential checks before any external
tool runs.  Nothing here touches the network or runs ssh, rclone or a real
notify-send.
"""
from __future__ import annotations

import asyncio
import base64
import functools
import posixpath
import stat as statmod
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import asyncssh
from PySide6.QtCore import QCoreApplication

from ftptus import APP_TITLE, credentials, hostkey, notify, rclone_import
from ftptus import sftp as sftp_mod
from ftptus.config import Settings
from ftptus.messages import friendly_connect_error
from ftptus.sftp import (Listing, SftpBackend, SizeLimitError, _exec_listing,
                                     _readdir, _walk_size)
from tests.unit import linux_only

APP = QCoreApplication.instance() or QCoreApplication([])

MODES = {"d": statmod.S_IFDIR | 0o755, "f": statmod.S_IFREG | 0o644,
         "l": statmod.S_IFLNK | 0o777}

# Names a hostile server might send, none of which may reach the browser.
UNSAFE_NAMES = ["bad\nname", "..", ".", "sub/..", "/etc", "a/b", "tab\there",
                "esc\x1b[31m", "x" * 2000]
INVALID_UTF8 = b"\xff\xfebroken.mkv"


def attrs(kind: str, size: int = 0) -> asyncssh.SFTPAttrs:
    return asyncssh.SFTPAttrs(permissions=MODES[kind], size=size, mtime=1_700_000_000)


def run(coro):
    return asyncio.run(coro)


# ---- fakes -----------------------------------------------------------------
class FakeSftp:
    """An SFTP client over a dict {folder: [(name, kind, size), ...]}.

    It has no `_handler`, so _readdir takes its scandir path.  `tree` may be
    a function of the folder path, for endless trees.  `delay` maps folder
    paths to seconds a listing takes.
    """

    def __init__(self, tree, *, delay=None, home="/home/u"):
        self.tree = tree
        self.delay = delay or {}
        self.home = home
        self.listed: list[str] = []
        self.stats: list[str] = []

    def _children(self, path):
        return self.tree(path) if callable(self.tree) else self.tree.get(path)

    def decode(self, raw: bytes) -> str:
        return raw.decode("utf-8")      # strict, like asyncssh's default

    async def scandir(self, path):
        self.listed.append(path)
        wait = self.delay.get(path, self.delay.get("*", 0))
        if wait:
            await asyncio.sleep(wait)
        children = self._children(path)
        if children is None:
            raise asyncssh.SFTPNoSuchFile("no such file")
        for name, kind, size in [(".", "d", 0), ("..", "d", 0), *children]:
            yield asyncssh.SFTPName(filename=name, attrs=attrs(kind, size))

    async def stat(self, path):
        self.stats.append(path)
        if self._children(path) is not None:
            return attrs("d")
        parent, _, name = path.rpartition("/")
        for child, kind, size in self._children(parent or "/") or []:
            if child == name:
                return attrs("f" if kind == "l" else kind, size)
        raise asyncssh.SFTPNoSuchFile("no such file")

    async def realpath(self, path):
        return self.home

    def exit(self):
        pass


class FakeHandler:
    """asyncssh's request handler: READDIR batches, then EOF."""

    def __init__(self, names, batch=2):
        self.names = names
        self.batch = batch
        self.pos = 0
        self.closed = False

    async def opendir(self, path):
        return b"handle"

    async def readdir(self, handle):
        if self.pos >= len(self.names):
            raise asyncssh.SFTPEOFError("end of directory")
        part = self.names[self.pos:self.pos + self.batch]
        self.pos += len(part)
        return part, False

    async def close(self, handle):
        self.closed = True


class PipelinedSftp:
    """Exercises _readdir's pipelined path (the private handler)."""

    def __init__(self, raw_names):
        self._handler = FakeHandler(
            [asyncssh.SFTPName(filename=n, attrs=attrs("f", 1)) for n in raw_names])

    def compose_path(self, path):
        return path.encode()

    def decode(self, raw):
        return raw.decode("utf-8", "surrogateescape")


class FakeStdin:
    def __init__(self):
        self.data = b""
        self.eof = False

    def write(self, data: bytes) -> None:
        self.data += data

    def write_eof(self) -> None:
        self.eof = True


class FakeStdout:
    def __init__(self, proc, data: bytes, chunk: int, endless: bytes | None):
        self.proc, self.data, self.chunk, self.endless = proc, data, chunk, endless
        self.pos = 0
        self.bytes_read = 0

    async def read(self, n=-1):
        await asyncio.sleep(self.proc.delay)
        if self.data is None:               # an answer to what was sent on stdin
            self.data = self.proc.respond(self.proc.stdin.data)
        if self.pos < len(self.data):
            piece = self.data[self.pos:self.pos + min(n, self.chunk)]
            self.pos += len(piece)
        elif self.endless is not None:
            piece = self.endless
        else:
            piece = b""
        self.bytes_read += len(piece)
        return piece


class FakeProcess:
    def __init__(self, data, status, chunk, endless, respond=None, delay=0.0):
        self.respond = respond
        self.delay = delay
        self.stdin = FakeStdin()
        self.stdout = FakeStdout(self, None if respond else data, chunk, endless)
        self._status = status
        self.exit_status = None
        self.closed = False

    async def wait_closed(self):
        self.exit_status = self._status

    def close(self):
        self.closed = True


class FakeConn:
    """An SSH connection whose exec channel prints `output` (or, with
    `respond`, what respond(stdin bytes) returns)."""

    def __init__(self, output=b"", status=0, *, sftp=None, chunk=7, endless=None,
                 respond=None, delay=0.0):
        self.output, self.status, self.chunk, self.endless = output, status, chunk, endless
        self.respond = respond
        self.delay = delay
        self.sftp = sftp
        self.commands: list[str] = []
        self.process_kwargs: dict = {}
        self.sftp_kwargs: dict = {}
        self.processes: list[FakeProcess] = []
        self.closed = False

    async def create_process(self, command, **kwargs):
        self.commands.append(command)
        self.process_kwargs = kwargs
        proc = FakeProcess(self.output, self.status, self.chunk, self.endless,
                           self.respond, self.delay)
        self.processes.append(proc)
        return proc

    async def start_sftp_client(self, **kwargs):
        self.sftp_kwargs = kwargs
        return self.sftp

    def close(self):
        self.closed = True

    async def wait_closed(self):
        pass


def find_output(*records: bytes, root: bytes | None = None, folder: bool = True) -> bytes:
    """What the listing command prints: the home folder's path (when asked
    for), the folder's own record, then the entries."""
    head = root + b"\0" if root is not None else b""
    me = rec("d", 4096, ".", depth=0) + b"\0" if folder else b""
    return head + me + b"".join(r + b"\0" for r in records)


def rec(kind: str, size: int, name, mtime: str = "1700000000.5", *, link: bool = False,
        depth: int = 1) -> bytes:
    raw = name if isinstance(name, bytes) else name.encode()
    return f"{'L' if link else '-'}{kind}\t{depth}\t{size}\t{mtime}\t".encode() + raw


HOSTILE_RECORDS = [
    rec("f", 10, "good.mkv"),
    rec("d", 4096, "Show"),
    *(rec("f", 1, n) for n in UNSAFE_NAMES),
    rec("f", 1, INVALID_UTF8),
    rec("f", 1, "good.mkv"),                  # a duplicate
    b"not a record",
    rec("f", -5, "negative-size"),
    rec("f", 7, "odd-time.txt", mtime="nan"),
]


def assert_contained(case: unittest.TestCase, listing: Listing) -> None:
    for e in listing.entries:
        case.assertEqual(e.path, posixpath.normpath(e.path))
        case.assertEqual(posixpath.dirname(e.path), listing.path)


# ---- _readdir --------------------------------------------------------------
class ReaddirTest(unittest.TestCase):
    def test_unsafe_names_are_left_out_and_logged_once(self):
        tree = {"/r": [("ok.mkv", "f", 5), *((n, "f", 1) for n in UNSAFE_NAMES),
                       (INVALID_UTF8, "f", 1), ("ok.mkv", "f", 5)]}
        with self.assertLogs("ftptus.sftp", "WARNING") as logs:
            names, truncated = run(_readdir(FakeSftp(tree), "/r"))
        self.assertEqual([n.filename for n in names], ["ok.mkv"])
        self.assertFalse(truncated)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("'bad\\nname'", logs.output[0])      # quoted with %r

    def test_pipelined_path_decodes_leniently_and_filters(self):
        raw = [b"a.mkv", b"..", b".", b"sub/..", b"x\ny", INVALID_UTF8, b"b.mkv", b"a.mkv"]
        fake = PipelinedSftp(raw)
        with self.assertLogs("ftptus.sftp", "WARNING"):
            names, truncated = run(_readdir(fake, "/r"))
        self.assertEqual([n.filename for n in names], ["a.mkv", "b.mkv"])
        self.assertTrue(all(isinstance(n.filename, str) for n in names))
        self.assertFalse(truncated)

    def test_pipelined_rounds_double_up_to_the_maximum(self):
        class Counting(FakeHandler):
            def __init__(self, names, batch):
                super().__init__(names, batch)
                self.calls = self.inflight = self.most = 0

            async def readdir(self, handle):
                self.calls += 1
                self.inflight += 1
                self.most = max(self.most, self.inflight)
                await asyncio.sleep(0)          # a whole round is in flight together
                try:
                    return await super().readdir(handle)
                finally:
                    self.inflight -= 1

        def listing(count):
            fake = PipelinedSftp([f"f{i:05d}".encode() for i in range(count)])
            fake._handler = Counting(fake._handler.names, batch=100)   # OpenSSH's 100 a reply
            names, _ = run(_readdir(fake, "/r"))
            self.assertEqual(len(names), count)
            return fake._handler
        small = listing(150)
        self.assertEqual((small.calls, small.most), (4, 4))       # one round, as before
        big = listing(5000)                 # 51 replies: 4 + 8 + 16 + 32 (4 rounds, was 13)
        self.assertEqual((big.calls, big.most), (60, 32))
        huge = listing(20_000)
        self.assertEqual(huge.most, sftp_mod._PIPELINE_MAX)

    def test_listing_is_capped(self):
        tree = {"/big": [(f"f{i}", "f", 1) for i in range(50)]}
        with self.assertLogs("ftptus.sftp", "WARNING") as logs:
            names, truncated = run(_readdir(FakeSftp(tree), "/big", limit=10))
        self.assertEqual(len(names), 10)
        self.assertTrue(truncated)
        self.assertIn("cut short", logs.output[0])

    def test_name_bytes_are_capped(self):
        tree = {"/big": [(f"{i:04d}" + "n" * 200, "f", 1) for i in range(50)]}
        with mock.patch.object(sftp_mod, "MAX_LISTING_BYTES", 2000), \
                self.assertLogs("ftptus.sftp", "WARNING"):
            names, truncated = run(_readdir(FakeSftp(tree), "/big"))
        self.assertTrue(truncated)
        self.assertLess(len(names), 10)


# ---- the exec listing ------------------------------------------------------
class ExecListingTest(unittest.TestCase):
    def test_hostile_records_are_left_out(self):
        conn = FakeConn(find_output(*HOSTILE_RECORDS))
        with self.assertLogs("ftptus.sftp", "WARNING"):
            listing = run(_exec_listing(conn, "/r/"))
        self.assertEqual(listing.path, "/r")
        self.assertEqual([e.name for e in listing.entries], ["Show", "good.mkv", "odd-time.txt"])
        show, good, odd = listing.entries
        self.assertTrue(show.is_dir)
        self.assertEqual(show.size, 0)
        self.assertEqual((good.size, good.mtime), (10, 1700000000.0))   # whole seconds
        self.assertEqual(odd.mtime, 0.0)                 # nan becomes "unknown"
        assert_contained(self, listing)
        self.assertFalse(listing.truncated)
        self.assertEqual(conn.process_kwargs.get("encoding"), None)
        self.assertIn("find -L /r ", conn.commands[0])

    def test_nonzero_exit_raises_so_the_caller_uses_sftp(self):
        conn = FakeConn(find_output(rec("f", 1, "a")), status=1)
        with self.assertRaises(RuntimeError):
            run(_exec_listing(conn, "/r"))

    def test_entry_cap_truncates_without_waiting(self):
        conn = FakeConn(find_output(*(rec("f", 1, f"f{i}") for i in range(20))), chunk=4096)
        with mock.patch.object(sftp_mod, "MAX_LISTING_ENTRIES", 5), \
                self.assertLogs("ftptus.sftp", "WARNING"):
            listing = run(_exec_listing(conn, "/r"))
        self.assertEqual(len(listing.entries), 5)
        self.assertTrue(listing.truncated)
        self.assertTrue(conn.processes[0].closed)

    def test_endless_output_is_capped(self):
        conn = FakeConn(find_output(), endless=rec("f", 1, "spam") + b"\0", chunk=4096)
        with mock.patch.object(sftp_mod, "MAX_LISTING_BYTES", 10_000), \
                self.assertLogs("ftptus.sftp", "WARNING"):
            listing = run(_exec_listing(conn, "/r"))
        self.assertTrue(listing.truncated)
        self.assertEqual([e.name for e in listing.entries], ["spam"])   # duplicates dropped
        self.assertLessEqual(conn.processes[0].stdout.bytes_read, 10_000 + 4096)

    def test_overlong_record_is_skipped_not_buffered(self):
        out = find_output() + b"-f\t1\t1\t1\t" + b"z" * 50_000 + b"\0" + rec("f", 2, "after") + b"\0"
        conn = FakeConn(out, chunk=1000)
        with self.assertLogs("ftptus.sftp", "WARNING"):
            listing = run(_exec_listing(conn, "/r"))
        self.assertEqual([e.name for e in listing.entries], ["after"])

    def test_home_listing_resolves_the_root_in_one_command(self):
        conn = FakeConn(find_output(rec("d", 1, "data"), rec("f", 3, "x.txt"), root=b"/home/u"))
        listing = run(_exec_listing(conn, None))
        self.assertEqual(listing.path, "/home/u")
        self.assertEqual([e.path for e in listing.entries], ["/home/u/data", "/home/u/x.txt"])
        self.assertEqual(len(conn.commands), 1)
        self.assertIn("cd &&", conn.commands[0])
        self.assertIn("pwd -P", conn.commands[0])

    def test_home_listing_refuses_an_unsafe_root(self):
        for root in (b"/home/u\nevil", b"relative", b"/home/\xff"):
            with self.subTest(root=root), self.assertRaises(ValueError):
                run(_exec_listing(FakeConn(find_output(rec("f", 1, "a"), root=root)), None))

    def test_output_must_start_with_the_folder_itself(self):
        # A forced command (an sftp-server binary, internal-sftp) answers an
        # exec with nothing and exit status 0: that isn't an empty folder.
        for output in (b"", find_output(rec("f", 1, "a"), folder=False),
                       b"garbage\0" + find_output(rec("f", 1, "a")),
                       rec("f", 1, "me", depth=0) + b"\0"):        # the folder is a file
            with self.subTest(output=output), self.assertRaises((RuntimeError, ValueError)):
                run(_exec_listing(FakeConn(output), "/data"))
        with self.assertRaises(RuntimeError):
            run(_exec_listing(FakeConn(b"/home/u\0"), None))          # home path, then nothing
        self.assertEqual(run(_exec_listing(FakeConn(find_output()), "/data")).entries, [])

    def test_links_are_marked(self):
        conn = FakeConn(find_output(rec("d", 0, "to-folder", link=True),
                                    rec("f", 700, "to-file", link=True),
                                    rec("l", 7, "broken", link=True),
                                    rec("d", 0, "folder"), rec("f", 5, "file")))
        listing = run(_exec_listing(conn, "/r"))
        self.assertEqual([(e.name, e.is_dir, e.is_link, e.size) for e in listing.entries],
                         [("folder", True, False, 0), ("to-folder", True, True, 0),
                          ("broken", False, True, 7), ("file", False, False, 5),
                          ("to-file", False, True, 700)])
        self.assertIn("-xtype l", conn.commands[0])

    def test_relative_start_folder_is_resolved_in_the_home_folder(self):
        conn = FakeConn(find_output(rec("f", 3, "Movie.mkv"), root=b"/home/u"))
        listing = run(_exec_listing(conn, "downloads/new"))
        self.assertEqual(listing.path, "/home/u/downloads/new")
        self.assertEqual([e.path for e in listing.entries], ["/home/u/downloads/new/Movie.mkv"])
        self.assertIn("cd &&", conn.commands[0])
        self.assertIn("find -L ./downloads/new -maxdepth 1", conn.commands[0])
        root_at_slash = FakeConn(find_output(rec("f", 3, "a"), root=b"/"))
        self.assertEqual(run(_exec_listing(root_at_slash, "data")).path, "/data")

    def test_awkward_names_never_reach_a_command_line(self):
        for path in ("/data/it's", "/data/back\\slash", "/data/bang!", "rel/it's"):
            conn = FakeConn(find_output())
            with self.subTest(path=path), self.assertRaises(ValueError):
                run(_exec_listing(conn, path))
            self.assertEqual(conn.commands, [])
        conn = FakeConn(find_output())
        run(_exec_listing(conn, "/data/a b; rm -rf ~"))
        self.assertIn("find -L '/data/a b; rm -rf ~' -maxdepth 1", conn.commands[0])
        for path in ("/data/../etc", "/data/x\ny", "rel/../../etc"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                run(_exec_listing(FakeConn(find_output()), path))


# ---- folder sizes ----------------------------------------------------------
class WalkSizeTest(unittest.TestCase):
    def test_symlinks_are_never_followed_or_counted(self):
        tree = {
            "/r": [("a.bin", "f", 100), ("loop1", "l", 0), ("loop2", "l", 0),
                   ("sub", "d", 0)],
            "/r/sub": [("b.bin", "f", 20), ("up", "l", 0)],
            # What the links would lead to, if anything followed them.
            "/r/loop1": [("x", "f", 10**12)], "/r/loop2": [("x", "f", 10**12)],
        }
        fake = FakeSftp(tree)
        self.assertEqual(run(_walk_size(fake, "/r")), 120)
        self.assertEqual(sorted(fake.listed), ["/r", "/r/sub"])

    def test_a_top_level_file_or_link_is_stat_followed(self):
        tree = {"/r": [("movie.mkv", "f", 4_000_000_000)]}
        self.assertEqual(run(_walk_size(FakeSftp(tree), "/r/movie.mkv")), 4_000_000_000)

    def test_duplicate_folder_names_do_not_multiply_the_walk(self):
        # Every folder claims two sub-folders called "a": without de-duplication
        # that is 2**depth listings.
        def endless(path):
            return [("a", "d", 0), ("a", "d", 0), ("f", "f", 1)]
        fake = FakeSftp(endless)
        with self.assertRaises(SizeLimitError) as ctx, \
                self.assertLogs("ftptus.sftp", "WARNING"):
            run(_walk_size(fake, "/r", max_entries=500, concurrency=1))
        self.assertIn("too many items", str(ctx.exception))
        self.assertLess(len(fake.listed), 300)

    def test_entry_cap(self):
        tree = {"/r": [(f"d{i}", "d", 0) for i in range(30)],
                **{f"/r/d{i}": [(f"f{j}", "f", 1) for j in range(30)] for i in range(30)}}
        with self.assertRaises(SizeLimitError), \
                self.assertLogs("ftptus.sftp", "WARNING"):
            run(_walk_size(FakeSftp(tree), "/r", max_entries=200))
        self.assertEqual(run(_walk_size(FakeSftp(tree), "/r", max_entries=2000)), 900)

    def test_time_cap(self):
        fake = FakeSftp(lambda path: [("d", "d", 0)], delay={"*": 0.05})
        started = time.monotonic()
        with self.assertRaises(SizeLimitError) as ctx:
            run(_walk_size(fake, "/r", time_limit=0.3))
        self.assertIn("longer than", str(ctx.exception))
        self.assertLess(time.monotonic() - started, 2)

    def test_unreadable_subfolder_counts_as_empty_but_lost_link_fails(self):
        tree = {"/r": [("a", "f", 5), ("gone", "d", 0)]}
        self.assertEqual(run(_walk_size(FakeSftp(tree), "/r")), 5)

        class Lost(FakeSftp):
            async def scandir(self, path):
                if path != "/r":
                    raise asyncssh.SFTPConnectionLost("connection lost")
                async for item in super().scandir(path):
                    yield item
        with self.assertRaises(asyncssh.Error):
            run(_walk_size(Lost({"/r": [("sub", "d", 0)], "/r/sub": []}), "/r"))


# ---- the backend -----------------------------------------------------------
class BackendTest(unittest.TestCase):
    def setUp(self):
        self.backend = SftpBackend()
        self.addCleanup(self.backend.shutdown)
        self.events: list[tuple] = []
        b = self.backend
        b.connected.connect(lambda mode: self.events.append(("connected", b.root_path)))
        b.connect_failed.connect(lambda kind, msg: self.events.append(("failed", kind, msg)))
        b.listing_ready.connect(lambda listing: self.events.append(("listing", listing)))
        b.size_ready.connect(lambda path, n: self.events.append(("size", path, n)))
        b.size_failed.connect(lambda path, msg: self.events.append(("size_failed", path, msg)))

    def connect_with(self, conn, remote_root=""):
        async def fake_connect(**kwargs):
            return conn
        settings = Settings(host="server.example", user="u", remote_root=remote_root)
        with mock.patch.object(sftp_mod.asyncssh, "connect", fake_connect):
            run(self.backend._connect(settings, None))

    def test_shutdown_closes_the_loop_and_is_idempotent(self):
        self.backend.shutdown()
        self.assertTrue(self.backend._loop.is_closed())
        self.backend.shutdown()

    def test_empty_root_is_the_home_folder_from_the_fast_listing(self):
        conn = FakeConn(find_output(rec("d", 1, "data"), root=b"/home/u"), sftp=FakeSftp({}))
        self.connect_with(conn)
        self.assertEqual(self.events, [("connected", "/home/u")])   # set before the signal
        self.assertEqual(self.backend.root_path, "/home/u")
        self.assertEqual([e.name for e in self.backend.cached("/home/u").entries], ["data"])
        self.assertEqual(conn.sftp_kwargs.get("path_errors"), "surrogateescape")

    def test_empty_root_falls_back_to_sftp_realpath(self):
        sftp = FakeSftp({"/srv/home/u": [("a.mkv", "f", 1)]}, home="/srv/home/u/")
        conn = FakeConn(b"", status=127, sftp=sftp)
        self.connect_with(conn)
        self.assertEqual(self.events, [("connected", "/srv/home/u")])
        # Listed while connecting: on screen at once, and a missing start
        # folder fails the connect instead of leaving "Opening folder…" up.
        self.assertEqual([e.name for e in self.backend.cached("/srv/home/u").entries], ["a.mkv"])
        self.assertEqual(sftp.listed, ["/srv/home/u"])

    def test_silent_exec_is_not_an_empty_start_folder(self):
        # proof_sftp.py #1: a forced sftp-server answers the exec with
        # nothing and exit status 0.  The folder must come from SFTP.
        sftp = FakeSftp({"/data": [("Movie.mkv", "f", 123), ("Show", "d", 0)]})
        self.connect_with(FakeConn(b"", status=0, sftp=sftp), remote_root="/data")
        self.assertEqual(self.events, [("connected", "/data")])
        self.assertEqual([e.name for e in self.backend.cached("/data").entries],
                         ["Show", "Movie.mkv"])

    def test_relative_start_folder_is_absolute_in_the_home_folder(self):
        # proof_sftp.py #2: "downloads" used to stay relative.
        conn = FakeConn(find_output(rec("f", 5, "Movie.mkv"), root=b"/home/u"), sftp=FakeSftp({}))
        self.connect_with(conn, remote_root="downloads/")
        self.assertEqual(self.events, [("connected", "/home/u/downloads")])
        listing = self.backend.cached("/home/u/downloads")
        self.assertEqual([e.path for e in listing.entries], ["/home/u/downloads/Movie.mkv"])
        for remote_root in ("~/downloads", "~/downloads/"):
            del self.events[:]
            conn = FakeConn(find_output(root=b"/home/u"), sftp=FakeSftp({}))
            self.connect_with(conn, remote_root=remote_root)
            self.assertEqual(self.events, [("connected", "/home/u/downloads")])

    def test_relative_start_folder_over_sftp(self):
        sftp = FakeSftp({"/home/u/downloads": [("Movie.mkv", "f", 5)]}, home="/home/u")
        self.connect_with(FakeConn(b"", status=1, sftp=sftp), remote_root="downloads")
        self.assertEqual(self.events, [("connected", "/home/u/downloads")])
        self.assertEqual([e.path for e in self.backend.cached("/home/u/downloads").entries],
                         ["/home/u/downloads/Movie.mkv"])

    def test_unsafe_or_missing_start_folder_fails_clearly(self):
        for remote_root in ("../etc", "/data/bad\nname", "a/./b", "x\u202egpj.exe"):
            del self.events[:]
            conn = FakeConn(find_output(), sftp=FakeSftp({}))
            self.connect_with(conn, remote_root=remote_root)
            with self.subTest(remote_root=remote_root):
                self.assertEqual(self.events[0][:2], ("failed", "other"))
                self.assertIn("start folder in Settings", self.events[0][2])
                self.assertEqual(conn.commands, [])
                self.assertFalse(self.backend.is_connected)
        for remote_root, words in (("/data/gone", "start folder /data/gone"),
                                   ("gone", "home folder")):
            del self.events[:]
            self.connect_with(FakeConn(b"", status=1, sftp=FakeSftp({})), remote_root=remote_root)
            with self.subTest(remote_root=remote_root):
                self.assertEqual(len(self.events), 1)
                kind, message = self.events[0][1:]
                self.assertEqual(kind, "other")
                self.assertIn(words, message)
                self.assertIn("isn't there", message)
                self.assertEqual(self.backend.root_path, "")
                self.assertFalse(self.backend.is_connected)

    def test_unusable_home_folder_fails_clearly(self):
        conn = FakeConn(b"", status=1, sftp=FakeSftp({}, home="/home/u\nx"))
        self.connect_with(conn)
        self.assertEqual(len(self.events), 1)
        kind, message = self.events[0][1:]
        self.assertEqual(kind, "other")
        self.assertEqual(self.backend.root_path, "")
        self.assertIn("home folder", friendly_connect_error(kind, message)[0])

    def test_configured_root_keeps_todays_behaviour(self):
        conn = FakeConn(find_output(rec("f", 1, "a")), sftp=FakeSftp({}))
        self.connect_with(conn, remote_root="/data/files/")
        self.assertEqual(self.backend.root_path, "/data/files")
        self.assertIn("find -L /data/files ", conn.commands[0])
        self.assertEqual(self.backend.cached("/data/files/").path, "/data/files")

    def test_unexpected_errors_still_answer_the_listing(self):
        class Broken(FakeSftp):
            async def scandir(self, path):
                raise KeyError("a bug")
                yield  # pragma: no cover
        self.backend._ready = True
        self.backend._sftp = Broken({})
        failed = []
        self.backend.listing_failed.connect(lambda path, msg: failed.append((path, msg)))
        with self.assertLogs("ftptus.sftp", "ERROR"):
            run(self.backend._list_dir("/r", True))
        self.assertEqual(failed, [("/r", "KeyError: 'a bug'")])
        # Unsafe paths and not being connected are answered too.
        del failed[:]
        run(self.backend._list_dir("/r/../etc", True))
        self.backend._ready = False
        run(self.backend._list_dir("/r", True))
        self.assertEqual([p for p, _ in failed], ["/r/../etc", "/r"])

    def test_listings_and_link_checks_have_a_time_cap(self):
        tree = {"/slow": [("a", "f", 1)], "/links": [("l1", "l", 0), ("l2", "l", 0)],
                "/links/l1": [], "/links/l2": []}

        class SlowStats(FakeSftp):
            async def stat(self, path):
                await asyncio.sleep(5)
                return await super().stat(path)
        failed = []
        self.backend.listing_failed.connect(lambda path, msg: failed.append(msg))
        self.backend._ready = True
        self.backend._sftp = SlowStats(tree, delay={"/slow": 5})
        started = time.monotonic()
        with mock.patch.object(sftp_mod, "LISTING_TIME_LIMIT", 0.2), \
                mock.patch.object(sftp_mod, "LINK_PROBE_TIME", 0.2):
            run(self.backend._list_dir("/slow", True))
            run(self.backend._list_dir("/links", True))
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(len(failed), 1)
        self.assertIn("TimeoutError", failed[0])
        listing = self.events[-1][1]
        self.assertEqual([(e.name, e.is_dir) for e in listing.entries],
                         [("l1", False), ("l2", False)])      # left unclassified

    def test_a_small_folder_does_not_wait_behind_a_big_one(self):
        tree = {"/big": [(f"f{i}", "f", 1) for i in range(100)], "/small": [("a", "f", 1)]}
        sftp = FakeSftp(tree, delay={"/big": 0.5})
        self.backend._ready = True
        self.backend._sftp = sftp

        async def scenario():
            big = asyncio.ensure_future(self.backend._list_dir("/big", True))
            again = asyncio.ensure_future(self.backend._list_dir("/big", True))  # joins it
            await asyncio.sleep(0.01)
            await asyncio.wait_for(self.backend._list_dir("/small", True), 0.3)
            self.assertFalse(big.done())
            await asyncio.gather(big, again)
        run(scenario())
        self.assertEqual([e[1].path for e in self.events if e[0] == "listing"],
                         ["/small", "/big", "/big"])
        self.assertEqual(sorted(sftp.listed), ["/big", "/small"])   # /big listed once

    def test_a_listing_from_before_a_reconnect_is_dropped(self):
        tree = {"/r": [("old", "f", 1)]}
        self.backend._ready = True
        self.backend._sftp = FakeSftp(tree, delay={"/r": 0.2})
        answers = []
        self.backend.listing_failed.connect(lambda path, msg: answers.append(msg))

        async def scenario():
            listing = asyncio.ensure_future(self.backend._list_dir("/r", True))
            await asyncio.sleep(0.05)
            await self.backend._teardown()          # a connect or disconnect came in
            await listing
        run(scenario())
        self.assertEqual([e for e in self.events if e[0] == "listing"], [])
        self.assertEqual(answers, [])
        self.assertIsNone(self.backend.cached("/r"))

    def test_listing_drops_unsafe_names_and_follows_links_to_folders(self):
        tree = {"/r": [("ok", "f", 1), ("dirlink", "l", 0), *((n, "f", 1) for n in UNSAFE_NAMES)],
                "/r/dirlink": []}
        self.backend._ready = True
        self.backend._sftp = FakeSftp(tree)
        with self.assertLogs("ftptus.sftp", "WARNING"):
            run(self.backend._list_dir("/r", True))
        listing = self.events[-1][1]
        self.assertEqual([(e.name, e.is_dir, e.is_link) for e in listing.entries],
                         [("dirlink", True, True), ("ok", False, False)])
        assert_contained(self, listing)

    def test_browsing_continues_while_a_size_is_measured(self):
        tree = {"/slow": [("f", "f", 3)], "/r": [("a", "f", 1)]}
        self.backend._ready = True
        self.backend._sftp = FakeSftp(tree, delay={"/slow": 0.3})

        async def scenario():
            size = asyncio.ensure_future(self.backend._recursive_size("/slow"))
            again = asyncio.ensure_future(self.backend._recursive_size("/slow"))  # deduplicated
            await asyncio.sleep(0.01)
            await asyncio.wait_for(self.backend._list_dir("/r", True), 0.2)
            self.assertFalse(size.done())
            await asyncio.gather(size, again)
        run(scenario())
        kinds = [e[0] for e in self.events]
        self.assertEqual(kinds, ["listing", "size"])
        self.assertEqual(self.events[-1], ("size", "/slow", 3))

    def test_size_limit_reports_size_failed(self):
        self.backend._ready = True
        self.backend._sftp = FakeSftp(lambda p: [("d", "d", 0)])
        with mock.patch.object(sftp_mod, "_walk_size",
                               functools.partial(_walk_size, max_entries=50)), \
                self.assertLogs("ftptus.sftp", "WARNING"):
            run(self.backend._recursive_size("/r"))
        self.assertEqual(self.events[-1][0], "size_failed")


# ---- folder sizes by command -------------------------------------------------
def find_sizes(tree):
    """respond() for FakeConn: what the measuring command prints for the
    paths sent on stdin, from a FakeSftp-style tree (unknown paths: missing)."""
    def records(folder, depth):
        out = b""
        for name, kind, size in tree.get(folder, []):
            raw = name if isinstance(name, bytes) else name.encode()
            out += f"{depth}\t{kind}\t{size}\t".encode() + raw + b"\0"
            if kind == "d" and isinstance(name, str):
                out += records(f"{folder}/{name}", depth + 1)
        return out

    def respond(stdin: bytes) -> bytes:
        out = b""
        for raw in stdin.split(b"\0")[:-1]:
            path = raw.decode()
            out += b"B\0"
            parent, _, base = path.rpartition("/")
            files = {n: (k, sz) for n, k, sz in tree.get(parent or "/", [])}
            if path in tree:
                out += b"0\td\t4096\t" + base.encode() + b"\0" + records(path, 1)
            elif base in files:
                kind, size = files[base]
                out += f"0\t{kind}\t{size}\t{base}".encode() + b"\0"
            out += b"E\0"
        return out
    return respond


SIZE_TREE = {
    "/tv": [("Show A", "d", 0), ("Show B", "d", 0), ("notes.txt", "f", 7)],
    "/tv/Show A": [("e1.mkv", "f", 100), ("e2.mkv", "f", 200), ("up", "l", 0),
                   ("bad\x1bdir", "d", 0), ("evil‮gpj.exe", "f", 10**9), ("Subs", "d", 0)],
    "/tv/Show A/bad\x1bdir": [("hidden.mkv", "f", 10**9)],
    "/tv/Show A/Subs": [("a.srt", "f", 3)],
    "/tv/Show B": [("e1.mkv", "f", 50)],
}


class SizeByCommandTest(unittest.TestCase):
    def setUp(self):
        self.backend = SftpBackend()
        self.addCleanup(self.backend.shutdown)
        self.answers: list[tuple] = []
        self.backend.size_ready.connect(lambda path, n: self.answers.append((path, n)))
        self.backend.size_failed.connect(lambda path, msg: self.answers.append((path, msg)))

    def use(self, conn, tree=SIZE_TREE):
        self.backend._ready = True
        self.backend._conn = conn
        self.backend._exec_sizes = None         # a new connection: not tried yet
        self.backend._sftp = FakeSftp(tree)
        return self.backend._sftp

    def measure(self, *paths):
        async def scenario():
            await asyncio.gather(*(self.backend._recursive_size(p) for p in paths))
        run(scenario())
        return dict(self.answers)

    def test_folders_ticked_together_take_one_command(self):
        conn = FakeConn(respond=find_sizes(SIZE_TREE))
        sftp = self.use(conn)
        with self.assertLogs("ftptus.sftp", "WARNING"):         # the unsafe names
            got = self.measure("/tv/Show A", "/tv/Show B", "/tv", "/tv/notes.txt")
        self.assertEqual(got, {"/tv/Show A": 303, "/tv/Show B": 50, "/tv": 360,
                               "/tv/notes.txt": 7})
        self.assertEqual(conn.commands, [sftp_mod._FIND_SIZES])
        self.assertEqual(conn.processes[0].stdin.data,
                         b"/tv/Show A\0/tv/Show B\0/tv\0/tv/notes.txt\0")
        self.assertEqual(sftp.listed, [])                       # no SFTP walk at all

    def test_the_command_counts_what_the_walk_counts(self):
        for path in ("/tv", "/tv/Show A"):
            with self.subTest(path=path), self.assertLogs("ftptus.sftp", "WARNING"):
                walked = run(_walk_size(FakeSftp(SIZE_TREE), path))
                by_command = run(sftp_mod._exec_sizes(FakeConn(respond=find_sizes(SIZE_TREE)),
                                                      [path]))
                self.assertEqual(by_command, [walked])

    def test_hostile_paths_go_on_stdin_never_on_the_command_line(self):
        hostile = "/tv/it's; rm -rf ~ $(reboot) `x`"
        tree = {hostile: [("a", "f", 4)]}
        conn = FakeConn(respond=find_sizes(tree))
        self.use(conn, tree)
        self.assertEqual(self.measure(hostile), {hostile: 4})
        self.assertNotIn("rm -rf", conn.commands[0])
        self.assertIn(hostile.encode(), conn.processes[0].stdin.data)
        self.assertTrue(conn.processes[0].stdin.eof)

    def test_missing_paths_are_answered_by_the_walk(self):
        conn = FakeConn(respond=find_sizes(SIZE_TREE))
        sftp = self.use(conn)
        got = self.measure("/tv/Show B", "/tv/gone")
        self.assertEqual(got["/tv/Show B"], 50)
        self.assertIn("SFTPNoSuchFile", got["/tv/gone"])
        self.assertEqual(sftp.stats, ["/tv/gone"])

    def test_without_a_usable_command_sizes_come_from_walks(self):
        for output in (b"", b"This account can only use SFTP.\n", b"E\0"):
            self.answers.clear()
            conn = FakeConn(output)
            sftp = self.use(conn)
            with self.subTest(output=output), self.assertLogs("ftptus.sftp", "WARNING"):
                self.assertEqual(self.measure("/tv/Show B", "/tv/Show A"),
                                 {"/tv/Show B": 50, "/tv/Show A": 303})
                self.assertEqual(sorted(sftp.listed),
                                 ["/tv/Show A", "/tv/Show A/Subs", "/tv/Show B"])
                self.assertIs(self.backend._exec_sizes, False)
                self.measure("/tv")                         # not tried again
                self.assertEqual(len(conn.commands), 1)

    def test_caps(self):
        endless = FakeConn(b"B\0" + b"0\td\t1\troot\0", endless=b"1\tf\t1\tspam\0", chunk=4096)
        started = time.monotonic()
        answers = run(sftp_mod._exec_sizes(endless, ["/r"], time_limit=0.3))
        self.assertLess(time.monotonic() - started, 2)
        self.assertIsInstance(answers[0], SizeLimitError)
        self.assertIn("longer than", str(answers[0]))
        many = {"/r": [(f"f{i}", "f", 1) for i in range(30)], "/s": [("a", "f", 2)]}
        answers = run(sftp_mod._exec_sizes(FakeConn(respond=find_sizes(many)), ["/r", "/s"],
                                           max_entries=10))
        self.assertIsInstance(answers[0], SizeLimitError)
        self.assertIn("too many items", str(answers[0]))
        self.assertEqual(answers[1], 2)                     # the next path still counts

    def test_output_is_framed_strictly(self):
        records = sftp_mod._SizeRecords(2, 100)
        with self.assertRaises(ValueError):
            records.feed(b"B\0E\0B\0E\0B\0")                # more than asked for
        records = sftp_mod._SizeRecords(3, 100)
        records.feed(b"junk\0B\0" + b"1\tf\t5\tbefore-root\0" + b"E\0B\0B\0")
        self.assertEqual(records.results, [None, None])      # no own record, no E: walk them
        self.assertGreaterEqual(records.dropped.malformed, 2)


class OverlappingConnectTest(unittest.TestCase):
    """Two connects in flight (Reconnect while connecting, Change… during a
    slow connect), through the backend's own loop thread."""

    def setUp(self):
        self.backend = SftpBackend()
        self.addCleanup(self.backend.shutdown)
        self.events: list[tuple] = []
        b = self.backend
        b.connected.connect(lambda mode: self.events.append(("connected", b.root_path)))
        b.connect_failed.connect(lambda kind, msg: self.events.append(("failed", kind, msg)))
        b.disconnected.connect(lambda: self.events.append(("disconnected",)))
        self.made: list[FakeConn] = []

    def wait(self, predicate, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            QCoreApplication.processEvents()
            if predicate():
                return
            time.sleep(0.005)
        raise AssertionError(f"timed out; events: {self.events}")

    def settle(self, seconds=0.4):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            QCoreApplication.processEvents()
            time.sleep(0.005)

    def fake_connect(self, delays, exec_delay=0.0):
        async def connect(**kwargs):
            n = len(self.made)
            conn = FakeConn(find_output(rec("f", 1, f"from-{n}"), root=f"/home/u{n}".encode()),
                            sftp=FakeSftp({}), delay=exec_delay if n == 0 else 0.0)
            self.made.append(conn)
            await asyncio.sleep(delays[n])
            return conn
        return mock.patch.object(sftp_mod.asyncssh, "connect", connect)

    def test_the_newest_connect_wins_and_the_other_is_closed(self):
        settings = Settings(host="sftp.example.com", user="user")
        # The first is slower, so without generations it would finish last
        # and win (proof_sftp.py #3).
        with self.fake_connect([0.4, 0.05]):
            self.backend.connect(settings)
            time.sleep(0.1)
            self.backend.connect(settings)
            self.wait(lambda: self.events)
            self.settle()
        self.assertEqual(self.events, [("connected", "/home/u1")])
        self.assertTrue(self.made[0].closed)
        self.assertFalse(self.made[1].closed)
        self.assertIs(self.backend._conn, self.made[1])

    def test_a_connect_superseded_after_signing_in_closes_its_connection(self):
        settings = Settings(host="sftp.example.com", user="user")
        with self.fake_connect([0.0, 0.0], exec_delay=0.05):
            self.backend.connect(settings)
            self.wait(lambda: self.made)
            time.sleep(0.05)                # the first is reading its listing now
            self.backend.connect(settings)
            self.wait(lambda: self.events)
            self.settle()
        self.assertEqual(self.events, [("connected", "/home/u1")])
        self.assertTrue(self.made[0].closed)
        self.assertIs(self.backend._conn, self.made[1])

    def test_disconnect_takes_effect_at_once_and_wins_over_a_connect(self):
        settings = Settings(host="sftp.example.com", user="user")
        with self.fake_connect([0.0, 0.3]):
            self.backend.connect(settings)
            self.wait(lambda: self.events)
            self.assertTrue(self.backend.is_connected)
            self.backend.disconnect()
            self.assertFalse(self.backend.is_connected)         # not only once the loop gets to it
            self.wait(lambda: ("disconnected",) in self.events)
            self.backend.connect(settings)
            time.sleep(0.05)
            self.backend.disconnect()                           # while the connect waits
            self.settle(0.6)
        self.assertEqual(self.events, [("connected", "/home/u0"), ("disconnected",),
                                       ("disconnected",)])
        self.assertTrue(all(conn.closed for conn in self.made))
        self.assertIsNone(self.backend._conn)
        self.assertFalse(self.backend.is_connected)


# ---- rclone ----------------------------------------------------------------
class RcloneTest(unittest.TestCase):
    LISTREMOTES = ("gdrive:      drive\n"
                   "box:         sftp\n"
                   "spare box:   sftp   An optional description\n"
                   "crypted:     crypt\n")
    SHOW = ("[box]\ntype = sftp\nhost = server.example\nuser = alice\n"
            "port = 2222\npass = OBSCURED\n")

    def fake_rclone(self, outputs):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            out = outputs.get(tuple(cmd[2:]))
            if isinstance(out, BaseException):
                raise out
            if out is None:
                return subprocess.CompletedProcess(cmd, 1, "", "not found")
            return subprocess.CompletedProcess(cmd, 0, out, "")
        patches = (mock.patch.object(rclone_import.shutil, "which", return_value="/fake/rclone"),
                   mock.patch.object(rclone_import.subprocess, "run", side_effect=fake_run))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return calls

    def test_list_sftp_remotes(self):
        calls = self.fake_rclone({("listremotes", "--long"): self.LISTREMOTES})
        self.assertEqual(rclone_import.list_sftp_remotes(), ["box", "spare box"])
        cmd, kwargs = calls[0]
        self.assertIn("--ask-password=false", cmd)
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)

    def test_read_remote_none_uses_the_first_sftp_remote(self):
        calls = self.fake_rclone({("listremotes", "--long"): self.LISTREMOTES,
                                  ("config", "show", "box"): self.SHOW})
        self.assertEqual(rclone_import.read_remote(),
                         {"host": "server.example", "user": "alice", "port": "2222",
                          "protocol": "sftp"})
        self.assertEqual(calls[-1][0][2:], ["config", "show", "box"])

    def test_read_remote_by_name_and_invalid_fields(self):
        show = "[x]\ntype = sftp\nhost = -oProxyCommand=evil\nuser = bad user\nport = 99999\n"
        self.fake_rclone({("config", "show", "x"): show})
        self.assertEqual(rclone_import.read_remote("x"), {"port": "22", "protocol": "sftp"})

    def test_nothing_to_import(self):
        self.fake_rclone({("listremotes", "--long"): "gdrive: drive\n"})
        self.assertEqual(rclone_import.read_remote(None), {})
        self.assertEqual(rclone_import.read_remote("missing"), {})

    def test_failures_never_raise(self):
        self.fake_rclone({("listremotes", "--long"):
                          subprocess.TimeoutExpired("rclone", 10)})
        self.assertEqual(rclone_import.list_sftp_remotes(), [])
        self.assertEqual(rclone_import.read_remote(), {})

    def test_rclone_missing(self):
        with mock.patch.object(rclone_import.shutil, "which", return_value=None), \
                mock.patch.object(rclone_import.subprocess, "run") as run_:
            self.assertEqual(rclone_import.list_sftp_remotes(), [])
            self.assertEqual(rclone_import.list_remotes(), [])
            self.assertEqual(rclone_import.read_remote(), {})
        run_.assert_not_called()

    # ---- ftp remotes ----------------------------------------------------
    FTP_LIST = ("gdrive:   drive\n"
                "plain:    ftp\n"
                "box:      sftp\n"
                "secure:   ftp   My FTPS host\n")

    @staticmethod
    def ftp_show(name: str, extra: str = "") -> str:
        return (f"[{name}]\ntype = ftp\nhost = ftp.example.com\nuser = bob\n"
                f"pass = OBSCURED-SECRET\n{extra}")

    def test_list_remotes_names_sftp_and_ftp_in_rclones_order(self):
        self.fake_rclone({("listremotes", "--long"): self.FTP_LIST})
        self.assertEqual(rclone_import.list_remotes(), ["plain", "box", "secure"])
        self.assertEqual(rclone_import.list_sftp_remotes(), ["box"])

    def test_ftp_remote_protocols(self):
        cases = {
            "": "ftp",
            "tls = false\nexplicit_tls = false\n": "ftp",
            "explicit_tls = true\n": "ftps",
            "tls = true\n": "ftps-implicit",
            "tls = True\nexplicit_tls = false\n": "ftps-implicit",
        }
        for extra, protocol in cases.items():
            with self.subTest(extra=extra):
                self.fake_rclone({("config", "show", "x"): self.ftp_show("x", extra)})
                self.assertEqual(rclone_import.read_remote("x"),
                                 {"host": "ftp.example.com", "user": "bob", "port": "21",
                                  "protocol": protocol})

    def test_ftp_remote_with_a_port(self):
        self.fake_rclone({("config", "show", "x"): self.ftp_show("x", "tls = true\nport = 990\n")})
        self.assertEqual(rclone_import.read_remote("x")["port"], "990")
        self.fake_rclone({("config", "show", "y"): self.ftp_show("y", "port = 0\n")})
        self.assertEqual(rclone_import.read_remote("y")["port"], "21")

    def test_ftp_remote_that_rclone_itself_would_refuse_is_not_imported(self):
        for extra in ("tls = true\nexplicit_tls = true\n", "tls = maybe\n"):
            with self.subTest(extra=extra):
                self.fake_rclone({("config", "show", "x"): self.ftp_show("x", extra)})
                self.assertEqual(rclone_import.read_remote("x"), {})

    def test_the_obscured_password_is_never_kept(self):
        self.fake_rclone({("config", "show", "x"): self.ftp_show("x")})
        result = rclone_import.read_remote("x")
        self.assertNotIn("OBSCURED-SECRET", repr(result))
        with mock.patch.object(rclone_import, "_ftp_protocol", wraps=rclone_import._ftp_protocol) as seen:
            rclone_import.read_remote("x")
        self.assertNotIn("pass", seen.call_args.args[0])
        self.assertNotIn("OBSCURED-SECRET", repr(seen.call_args))

    def test_first_remote_prefers_sftp_then_ftp(self):
        self.fake_rclone({("listremotes", "--long"): self.FTP_LIST,
                          ("config", "show", "box"): self.SHOW})
        self.assertEqual(rclone_import.read_remote()["protocol"], "sftp")
        calls = self.fake_rclone({("listremotes", "--long"): "plain: ftp\nsecure: ftp\n",
                                  ("config", "show", "plain"): self.ftp_show("plain")})
        self.assertEqual(rclone_import.read_remote()["protocol"], "ftp")
        self.assertEqual(calls[-1][0][2:], ["config", "show", "plain"])

    def test_other_types_are_still_refused(self):
        self.fake_rclone({("config", "show", "g"): "[g]\ntype = drive\nhost = x\n"})
        self.assertEqual(rclone_import.read_remote("g"), {})


# ---- notify-send -----------------------------------------------------------
@linux_only
class NotifyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "argv"
        stub = Path(tmp.name) / "notify-send"
        stub.write_text(f"#!/bin/sh\nprintf '%s\\0' \"$@\" > '{self.out}'\n")
        stub.chmod(0o755)
        patcher = mock.patch.object(notify, "NOTIFY_SEND", str(stub))
        patcher.start()
        self.addCleanup(patcher.stop)

    def argv(self) -> list[str]:
        for thread in threading.enumerate():
            if thread.name == "notify-send":
                thread.join(timeout=10)
        return self.out.read_bytes().decode().split("\0")[:-1]

    def test_positional_text_follows_double_dash_and_body_is_escaped(self):
        notify.notify("--summary", "--rm <b>Show & Co</b>\nSaved to Drive",
                      urgency="--bogus", icon="dialog-error")
        argv = self.argv()
        self.assertEqual(argv, [
            "--app-name", APP_TITLE, "--urgency", "normal", "--icon", "dialog-error",
            "--hint=string:desktop-entry:ftptus", "--",
            "--summary", "--rm &lt;b&gt;Show &amp; Co&lt;/b&gt;\nSaved to Drive",
        ])

    def test_no_body(self):
        notify.notify("Download finished")
        self.assertEqual(self.argv()[-2:], ["--", "Download finished"])


# ---- hostkey and credentials -------------------------------------------------
KEY = "ssh-ed25519 " + base64.b64encode(
    b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + b"k" * 32).decode()
BAD_HOSTS = ["-oProxyCommand=touch /tmp/x", "", "a b", "host;rm", "[::1", "-", "x" * 300]


class HostKeyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        known = Path(tmp.name) / "known_hosts"
        known.write_text("")
        for name, value in (("SSH_KEYSCAN", "/fake/ssh-keyscan"),
                            ("SSH_KEYGEN", "/fake/ssh-keygen"), ("KNOWN_HOSTS", known)):
            p = mock.patch.object(hostkey, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(hostkey.subprocess, "run",
                              return_value=subprocess.CompletedProcess([], 1, b"", b""))
        self.run_ = p.start()
        self.addCleanup(p.stop)

    def test_invalid_hosts_and_ports_never_reach_the_tools(self):
        for host, port in [*((h, 22) for h in BAD_HOSTS), ("ok.example", 0),
                           ("ok.example", 70000), ("ok.example", "22; rm")]:
            with self.subTest(host=host, port=port), \
                    self.assertLogs("ftptus.hostkey", "WARNING"):
                self.assertFalse(hostkey.is_known(host, port))
                with self.assertRaises(RuntimeError):
                    hostkey.scan(host, port)
        self.run_.assert_not_called()

    def test_valid_host_arguments(self):
        self.run_.return_value = subprocess.CompletedProcess(
            [], 0, f"[server.example]:2222 {KEY}\n".encode(), b"")
        hostkey.scan("server.example", 2222)
        cmd = self.run_.call_args_list[0].args[0]
        self.assertEqual(cmd, ["/fake/ssh-keyscan", "-T", "20", "-p", "2222",
                               "-t", "ed25519,ecdsa,rsa", "--", "server.example"])

    def test_bracketed_ipv6(self):
        hostkey.is_known("[2001:db8::1]", 2222)
        self.assertEqual(self.run_.call_args.args[0][2], "[2001:db8::1]:2222")
        with self.assertRaises(RuntimeError):      # no keys returned by the fake
            hostkey.scan("[2001:db8::1]", 22)
        self.assertEqual(self.run_.call_args.args[0][-1], "2001:db8::1")


@linux_only
class CredentialsTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(credentials, "SECRET_TOOL", "/fake/secret-tool")
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(credentials.subprocess, "run",
                              return_value=subprocess.CompletedProcess([], 0, "pw\n", ""))
        self.run_ = p.start()
        self.addCleanup(p.stop)

    def test_invalid_account_or_password_is_refused(self):
        for host, user, port, password in [("-x", "u", 22, "pw"), ("h.example", "-u", 22, "pw"),
                                           ("h.example", "u", 0, "pw"),
                                           ("h.example", "u", 22, "pw\nquit"),
                                           ("h.example", "u", 22, "")]:
            with self.subTest(host=host, user=user, port=port, password=password), \
                    self.assertLogs("ftptus.credentials", "WARNING"):
                self.assertFalse(credentials.store(host, user, port, password))
        self.assertIsNone(credentials.lookup("-x", "u", 22))
        credentials.clear("h.example", "u u", 22)
        self.run_.assert_not_called()

    def test_valid_store_and_lookup(self):
        self.assertTrue(credentials.store("h.example", "u", 22, "s3cret"))
        self.assertEqual(self.run_.call_args.kwargs["input"], "s3cret")
        self.assertNotIn("s3cret", self.run_.call_args.args[0])
        self.assertEqual(credentials.lookup("h.example", "u", 22), "pw")

    def test_saved_password_with_control_characters_is_ignored(self):
        self.run_.return_value = subprocess.CompletedProcess([], 0, "pw\x00x\n", "")
        with self.assertLogs("ftptus.credentials", "WARNING"):
            self.assertIsNone(credentials.lookup("h.example", "u", 22))


if __name__ == "__main__":
    unittest.main()
