"""The macOS modules (ftptus/macos/), tested hermetically on any POSIX system.

Nothing here needs a Mac: keyring and psutil are replaced by fakes, the
reaper (lifeline) is plain POSIX and is run for real against throwaway
`sleep` processes, and the dispatch test imports the app's modules in a
child Python that believes it is on macOS.
"""
from __future__ import annotations

import errno
import io
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import ctypes
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from ftptus.macos import durable, fdinfo, icons, keychain, lifeline, mounts, notify, procinfo

REPO = Path(__file__).resolve().parents[2]


def _sleeper() -> subprocess.Popen:
    """A process in its own group, as JobManager starts lftp."""
    return subprocess.Popen(["sleep", "60"], start_new_session=True)


def _gone(proc: subprocess.Popen, within: float) -> bool:
    try:
        proc.wait(timeout=within)
    except subprocess.TimeoutExpired:
        return False
    return True


class LifelineTest(unittest.TestCase):
    def test_parse_line(self):
        self.assertEqual(lifeline.parse_line(b"add 1234\n"), ("add", 1234))
        self.assertEqual(lifeline.parse_line(b"del 99"), ("del", 99))
        for bad in (b"", b"add", b"add x", b"kill 5", b"add 1", b"add 0", b"add -5",
                    b"add 5 6"):
            self.assertIsNone(lifeline.parse_line(bad), bad)

    def test_serve_stops_what_is_still_listed(self):
        keep, stop = _sleeper(), _sleeper()
        try:
            stream = io.BytesIO(f"add {keep.pid}\nadd {stop.pid}\ndel {keep.pid}\n".encode())
            stopped = lifeline.serve(stream, grace=2)
            self.assertEqual(stopped, {stop.pid})
            self.assertTrue(_gone(stop, 3))
            self.assertIsNone(keep.poll())          # taken off the list: left alone
        finally:
            for p in (keep, stop):
                p.kill()
                p.wait()

    def test_serve_kills_what_ignores_sigterm(self):
        stubborn = subprocess.Popen(
            [sys.executable, "-c", "import signal, time; "
             "signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); "
             "time.sleep(60)"],
            start_new_session=True, stdout=subprocess.PIPE)
        try:
            stubborn.stdout.readline()                # its handler is in place
            started = time.monotonic()
            lifeline.serve(io.BytesIO(f"add {stubborn.pid}\n".encode()), grace=0.5)
            self.assertTrue(_gone(stubborn, 3))
            self.assertEqual(stubborn.returncode, -signal.SIGKILL)
            self.assertLess(time.monotonic() - started, 3)
        finally:
            stubborn.kill()
            stubborn.wait()
            stubborn.stdout.close()

    def test_the_reaper_stops_lftp_when_the_app_end_closes(self):
        """The whole round trip: the app's side starts the reaper process,
        registers a group, and closing the pipe (the app quitting or dying)
        makes the reaper stop it."""
        line = lifeline.Lifeline()
        child = _sleeper()
        try:
            line.add(child.pid)
            time.sleep(0.3)
            self.assertIsNone(child.poll())
            reaper = line._proc
            line.close()
            self.assertTrue(_gone(child, lifeline.GRACE + 3))
            reaper.wait(timeout=5)
            reaper.stdin.close()
        finally:
            child.kill()
            child.wait()

    def test_a_removed_group_survives_the_app_closing(self):
        line = lifeline.Lifeline()
        child = _sleeper()
        try:
            line.add(child.pid)
            line.remove(child.pid)
            reaper = line._proc
            line.close()
            reaper.wait(timeout=5)                    # the reaper has finished
            reaper.stdin.close()
            self.assertIsNone(child.poll())
        finally:
            child.kill()
            child.wait()


class _FakeKeyring:
    def __init__(self):
        self.items: dict[tuple[str, str], str] = {}

    def set_password(self, service, account, password):
        self.items[(service, account)] = password

    def get_password(self, service, account):
        return self.items.get((service, account))

    def delete_password(self, service, account):
        if (service, account) not in self.items:
            raise keychain.PasswordDeleteError("not there")
        del self.items[(service, account)]


class KeychainTest(unittest.TestCase):
    def setUp(self):
        self.fake = _FakeKeyring()
        patcher = mock.patch.object(keychain, "keyring", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_store_lookup_clear(self):
        self.assertTrue(keychain.store("sftp.example.com", "user", 22, "s3cret pass"))
        self.assertEqual(self.fake.items, {("FTPtus", "user@sftp.example.com:22"): "s3cret pass"})
        self.assertEqual(keychain.lookup("sftp.example.com", "user", 22), "s3cret pass")
        self.assertIsNone(keychain.lookup("sftp.example.com", "user", 2222))
        keychain.clear("sftp.example.com", "user", 22)
        self.assertIsNone(keychain.lookup("sftp.example.com", "user", 22))
        keychain.clear("sftp.example.com", "user", 22)      # nothing saved: no error

    def test_refuses_what_credentials_refuses(self):
        self.assertFalse(keychain.store("-oProxyCommand=x", "user", 22, "pw"))
        self.assertFalse(keychain.store("sftp.example.com", "-user", 22, "pw"))
        self.assertFalse(keychain.store("sftp.example.com", "user", 70000, "pw"))
        self.assertFalse(keychain.store("sftp.example.com", "user", 22, "two\nlines"))
        self.assertFalse(keychain.store("sftp.example.com", "user", 22, ""))
        self.assertEqual(self.fake.items, {})

    def test_a_saved_password_with_a_line_break_is_not_handed_back(self):
        self.fake.items[("FTPtus", "user@sftp.example.com:22")] = "bad\npw"
        self.assertIsNone(keychain.lookup("sftp.example.com", "user", 22))

    def test_without_keyring(self):
        with mock.patch.object(keychain, "keyring", None):
            self.assertFalse(keychain.available())
            self.assertFalse(keychain.store("sftp.example.com", "user", 22, "pw"))
            self.assertIsNone(keychain.lookup("sftp.example.com", "user", 22))

    def test_invalid_store_response_and_unavailable_keychain(self):
        account = ("sftp.example.com", "user", 22)
        self.fake.items[("FTPtus", "user@sftp.example.com:22")] = b"not text"
        self.assertIsNone(keychain.lookup(*account))
        with mock.patch.object(self.fake, "get_password", side_effect=OSError("locked")):
            self.assertIsNone(keychain.lookup(*account))


class NotifyTest(unittest.TestCase):
    def test_text_goes_in_as_arguments_never_into_the_script(self):
        evil = 'Film" & do shell script "touch /tmp/x" & "'
        argv = notify.command("Download finished", evil)
        sep = argv.index("--")
        script = argv[1:sep]
        self.assertEqual(argv[sep + 1:], ["Download finished", evil])
        self.assertFalse(any(evil in part for part in script))
        self.assertIn("on run argv", script)

    def test_lines_joined_and_control_characters_dropped(self):
        argv = notify.command("Done\x1b[2J", "first\nsecond‮exe.jpg")
        self.assertEqual(argv[-2], "Done [2J")
        self.assertEqual(argv[-1], "first · second exe.jpg")

    def test_no_osascript_no_notification(self):
        with mock.patch.object(notify, "OSASCRIPT", None), \
                mock.patch.object(notify._worker, "send") as send:
            notify.notify("Download finished", "Film")
        send.assert_not_called()


class _Proc:
    def __init__(self, name="", children=(), conns=()):
        self._name, self._children, self._conns = name, list(children), list(conns)

    def name(self):
        return self._name

    def children(self, recursive=False):
        return self._children

    def net_connections(self, kind="inet"):
        return self._conns


class ProcinfoTest(unittest.TestCase):
    def _psutil(self, procs):
        return SimpleNamespace(Process=lambda pid: procs[pid], Error=Exception,
                               CONN_ESTABLISHED="ESTABLISHED")

    def test_counts_ssh_children(self):
        tree = _Proc("lftp", [_Proc("ssh"), _Proc("ssh"), _Proc("sh"), _Proc("ssh")])
        with mock.patch.object(procinfo, "psutil", self._psutil({42: tree})), \
                mock.patch.object(procinfo, "_GONE", (KeyError,)):
            self.assertEqual(procinfo.count_ssh_children(42), 3)
            self.assertEqual(procinfo.count_ssh_children(7), 0)     # gone
            self.assertEqual(procinfo.count_ssh_children(0), 0)

    def test_counts_established_connections_to_the_port(self):
        def conn(status, port):
            return SimpleNamespace(status=status, raddr=SimpleNamespace(port=port) if port else ())
        lftp = _Proc("lftp", conns=[conn("ESTABLISHED", 21), conn("ESTABLISHED", 21),
                                    conn("ESTABLISHED", 50123), conn("TIME_WAIT", 21),
                                    conn("LISTEN", None)])
        with mock.patch.object(procinfo, "psutil", self._psutil({42: lftp})), \
                mock.patch.object(procinfo, "_GONE", (KeyError,)):
            self.assertEqual(procinfo.count_ftp_connections(42, 21), 2)
            self.assertEqual(procinfo.count_ftp_connections(42, 0), 0)

    def test_without_psutil(self):
        with mock.patch.object(procinfo, "psutil", None):
            self.assertEqual(procinfo.count_ssh_children(1234), 0)
            self.assertEqual(procinfo.count_ftp_connections(1234, 21), 0)


class MountsTest(unittest.TestCase):
    def test_drive_root(self):
        self.assertIsNone(mounts.drive_root(("relative", "Volumes", "Media")))
        self.assertIsNone(mounts.drive_root(("/", "Volumes", "..")))
        self.assertEqual(mounts.drive_root(Path("/Volumes/Media/TV/a.mkv").parts),
                         "/Volumes/Media")
        self.assertIsNone(mounts.drive_root(Path("/Users/user/Downloads").parts))
        self.assertIsNone(mounts.drive_root(Path("/Volumes").parts))

    def test_is_volume(self):
        self.assertFalse(mounts.is_volume("/Volumes/"))
        self.assertFalse(mounts.is_volume("/Volumes/Media/TV"))
        self.assertFalse(mounts.is_volume("/Users/user"))
        with mock.patch.object(mounts.os.path, "realpath", lambda p: p):
            self.assertTrue(mounts.is_volume("/Volumes/Media"))
        with mock.patch.object(mounts.os.path, "realpath", lambda p: "/"):
            self.assertFalse(mounts.is_volume("/Volumes/Macintosh HD"))    # the boot volume

    def test_mount_table(self):
        parts = [SimpleNamespace(mountpoint="/", fstype="apfs", device="/dev/disk3s1"),
                 SimpleNamespace(mountpoint="/Volumes/Media", fstype="exfat", device="/dev/disk4s1")]
        fake = SimpleNamespace(disk_partitions=lambda all=False: parts)
        with mock.patch.object(mounts, "psutil", fake):
            self.assertEqual(mounts.mount_table(), [("/", "apfs", "/dev/disk3s1"),
                                                    ("/Volumes/Media", "exfat", "/dev/disk4s1")])
        with mock.patch.object(mounts, "psutil", None):
            self.assertEqual(mounts.mount_table(), [])


class BundledProgramTest(unittest.TestCase):
    def _bundle(self, root: Path, minos: str | None) -> Path:
        home = root / "Contents" / "Resources" / "lftp"
        (home / "bin").mkdir(parents=True)
        (home / "bin" / "lftp").write_text("")
        if minos is not None:
            (home / "minos").write_text(minos + "\n")
        return root / "Contents"

    def test_new_enough_macos_uses_the_bundled_lftp(self):
        from ftptus.macos import bundled_program
        with tempfile.TemporaryDirectory() as tmp:
            contents = self._bundle(Path(tmp), "15.0")
            want = str(contents / "Resources" / "lftp" / "bin" / "lftp")
            self.assertEqual(bundled_program("lftp", contents, "15.0"), want)
            self.assertEqual(bundled_program("lftp", contents, "26.1"), want)
            self.assertIsNone(bundled_program("lftp", contents, "14.7.1"))   # too old: PATH's
            self.assertIsNone(bundled_program("rclone", contents, "26.1"))   # not bundled

    def test_unknown_versions_use_the_bundled_one(self):
        from ftptus.macos import bundled_program
        with tempfile.TemporaryDirectory() as tmp:
            contents = self._bundle(Path(tmp), None)
            self.assertIsNotNone(bundled_program("lftp", contents, "14.0"))
            self.assertIsNotNone(bundled_program("lftp", contents, ""))

    def test_not_in_a_bundle(self):
        from ftptus.macos import bundle_contents, bundled_program
        self.assertIsNone(bundle_contents())          # a checkout's Python
        self.assertIsNone(bundled_program("lftp"))


class IconsTest(unittest.TestCase):
    def test_both_themes_are_there_with_the_main_icons(self):
        for theme in ("breeze", "breeze-dark"):
            root = icons.ICONS / theme
            self.assertTrue((root / "index.theme").is_file(), theme)
            names = {p.stem for p in root.rglob("*.svg")}
            for needed in ("folder", "download", "view-refresh", "network-server",
                           "dialog-warning", "go-up", "text-x-generic", "video-x-generic"):
                self.assertIn(needed, names, f"{theme}: {needed}")
        self.assertTrue((icons.ICONS / "LGPL-3.0-or-later.txt").is_file())

    def test_every_listed_directory_exists(self):
        for theme in ("breeze", "breeze-dark"):
            root = icons.ICONS / theme
            text = (root / "index.theme").read_text(encoding="utf-8")
            dirs = next(l for l in text.splitlines() if l.startswith("Directories="))
            for d in dirs.split("=", 1)[1].split(","):
                self.assertTrue((root / d).is_dir(), f"{theme}/{d}")
                self.assertIn(f"[{d}]", text)


_DISPATCH = r"""
import json, sys
# Python's own ctypes.util is loaded first, as the Linux it really runs on:
# from 3.14 it looks up macOS-only symbols at import when sys.platform says
# darwin, and the macOS modules import it.
import ctypes.util
sys.platform = "darwin"           # what the app's modules check at import
import ftptus.paths as paths, ftptus.credentials as cred, ftptus.notify as notify
import ftptus.progress as progress, ftptus.fsinfo as fsinfo, ftptus.lftp as lftp
import ftptus.jobs as jobs
print(json.dumps({
    "config": str(paths.CONFIG_DIR), "cache": str(paths.CACHE_DIR), "state": str(paths.STATE_DIR),
    "store": cred.store.__module__, "notify": notify.notify.__module__,
    "ssh": progress.count_ssh_children.__module__, "ftp": progress.count_ftp_connections.__module__,
    "staging_ok": sorted(fsinfo.STAGING_OK_FSTYPES - fsinfo.LINUX_FSTYPES),
    "lifeline": type(lftp._LIFELINE).__name__,
    "sync": jobs.sync_file.__module__, "sync_dir": jobs.fsync_dir.__module__,
    "upload": progress.source_offset.__module__, "unsent": progress.unsent_bytes.__module__,
    "folder": getattr(progress.FolderReads, "__module__", None),
}))
"""


class DurableTest(unittest.TestCase):
    """Item 14: the final sync also asks the drive to flush its cache."""

    def setUp(self):
        fd, self.path = tempfile.mkstemp()
        self.addCleanup(os.unlink, self.path)
        self.fd = fd
        self.addCleanup(os.close, fd)

    def _fcntl(self, side_effect=None):
        fake = SimpleNamespace(F_FULLFSYNC=51, calls=[])

        def fcntl(fd, cmd):
            fake.calls.append((fd, cmd))
            if side_effect is not None:
                raise side_effect
            return 0
        fake.fcntl = fcntl
        return mock.patch.object(durable, "fcntl", fake), fake

    def test_fsync_then_full_flush(self):
        patch, fake = self._fcntl()
        with patch, mock.patch.object(durable.os, "fsync") as fsync:
            durable.sync_file(self.fd)
        fsync.assert_called_once_with(self.fd)
        self.assertEqual(fake.calls, [(self.fd, 51)])

    def test_periodic_sync_is_an_ordinary_fsync(self):
        patch, fake = self._fcntl()
        with patch, mock.patch.object(durable.os, "fsync") as fsync:
            durable.sync_data(self.fd)
        fsync.assert_called_once_with(self.fd)
        self.assertEqual(fake.calls, [])

    def test_a_filesystem_without_full_sync_is_not_an_error(self):
        patch, _ = self._fcntl(OSError(errno.ENOTSUP, "not supported"))
        with patch, mock.patch.object(durable.os, "fsync"):
            durable.sync_file(self.fd)

    def test_a_failing_flush_is_an_error(self):
        patch, _ = self._fcntl(OSError(errno.EIO, "I/O error"))
        with patch, mock.patch.object(durable.os, "fsync"), self.assertRaises(OSError):
            durable.sync_file(self.fd)

    def test_a_failing_fsync_is_an_error(self):
        patch, fake = self._fcntl()
        with patch, mock.patch.object(durable.os, "fsync", side_effect=OSError(errno.EIO, "x")), \
                self.assertRaises(OSError):
            durable.sync_file(self.fd)
        self.assertEqual(fake.calls, [])

    def test_folder_sync_never_raises(self):
        patch, fake = self._fcntl(OSError(errno.EIO, "I/O error"))
        with tempfile.TemporaryDirectory() as d, patch:
            durable.sync_dir(Path(d))
            durable.sync_dir(Path(d) / "missing")
        self.assertEqual(len(fake.calls), 1)

    @unittest.skipUnless(sys.platform == "darwin", "F_FULLFSYNC is macOS-only")
    def test_real_full_sync_on_this_disk(self):
        os.write(self.fd, b"data")
        durable.sync_file(self.fd)
        durable.sync_dir(Path(self.path).parent)


class FakeLibproc:
    """proc_pidinfo / proc_pidfdinfo answering from a table, laid out as
    <sys/proc_info.h> lays them out."""

    def __init__(self, fds: dict[int, tuple[int, bytes]]):
        self.fds = fds                   # fd -> (type, the structure's bytes)

    def proc_pidinfo(self, pid, flavor, arg, buf, size):
        data = b"".join(struct.pack("=iI", fd, kind) for fd, (kind, _) in self.fds.items())
        if buf is None:
            return len(data)
        ctypes.memmove(buf, data, min(size, len(data)))
        return min(size, len(data))

    def proc_pidfdinfo(self, pid, fd, flavor, buf, size):
        kind, data = self.fds.get(fd, (0, b""))
        want = {fdinfo.PROC_PIDFDVNODEPATHINFO: fdinfo.PROX_FDTYPE_VNODE,
                fdinfo.PROC_PIDFDSOCKETINFO: fdinfo.PROX_FDTYPE_SOCKET}[flavor]
        if kind != want or len(data) != size:
            return 0
        ctypes.memmove(buf, data, size)
        return size


def vnode(dev: int, ino: int, offset: int, mode: int = 0o100644, *, size: int = 0,
          path: bytes = b"", flags: int = 1) -> tuple[int, bytes]:
    """flags: the kernel's FREAD (1) / FWRITE (2)."""
    raw = bytearray(fdinfo.VNODE_PATH_INFO_SIZE)
    struct.pack_into("=I", raw, 0, flags)
    struct.pack_into("=q", raw, 8, offset)
    struct.pack_into("=IH2xQ", raw, 24, dev, mode, ino)
    struct.pack_into("=q", raw, 24 + 88, size)
    raw[24 + 152:24 + 152 + len(path)] = path
    return fdinfo.PROX_FDTYPE_VNODE, bytes(raw)


def tcp(unsent: int, protocol: int = 6, family: int = socket.AF_INET) -> tuple[int, bytes]:
    raw = bytearray(fdinfo.SOCKET_INFO_SIZE)
    struct.pack_into("=ii", raw, 24 + 156, protocol, family)
    struct.pack_into("=I", raw, 24 + 208, unsent)
    return fdinfo.PROX_FDTYPE_SOCKET, bytes(raw)


class FdinfoTest(unittest.TestCase):
    """Item 25: upload progress from libproc, read at the documented offsets."""

    def use(self, fds):
        self.enterContext(mock.patch.object(fdinfo, "_libproc", return_value=FakeLibproc(fds)))

    def test_the_furthest_read_of_that_file(self):
        self.use({3: vnode(7, 42, 1000), 4: vnode(7, 42, 5000), 5: vnode(7, 43, 9000),
                  6: vnode(8, 42, 9000), 7: tcp(10)})
        self.assertEqual(fdinfo.source_offset(123, 7, 42), 5000)

    def test_not_open_is_none(self):
        self.use({3: vnode(7, 43, 9000)})
        self.assertIsNone(fdinfo.source_offset(123, 7, 42))

    def test_only_regular_files_count(self):
        self.use({3: vnode(7, 42, 9000, mode=0o040755)})
        self.assertIsNone(fdinfo.source_offset(123, 7, 42))

    def test_a_negative_device_number_matches(self):
        # st_dev is signed on macOS; the kernel's vst_dev is unsigned.
        self.use({3: vnode(0xFFFFFFFE, 42, 77)})
        self.assertEqual(fdinfo.source_offset(123, -2, 42), 77)

    def test_unsent_bytes_add_up_over_tcp_sockets_only(self):
        self.use({3: tcp(100), 4: tcp(50, family=socket.AF_INET6), 5: tcp(999, protocol=17),
                  6: tcp(999, family=socket.AF_UNIX), 7: vnode(1, 2, 3)})
        self.assertEqual(fdinfo.unsent_bytes([123, 124]), 300)

    def test_a_process_that_has_gone(self):
        self.use({})
        self.assertIsNone(fdinfo.source_offset(123, 7, 42))
        self.assertEqual(fdinfo.unsent_bytes([123, "x"]), 0)

    def test_the_folders_files_open_for_reading(self):
        self.use({3: vnode(7, 1, 100, size=1000, path=b"/up/Show/a.mkv"),
                  4: vnode(7, 1, 400, size=1000, path=b"/up/Show/a.mkv"),
                  5: vnode(7, 2, 50, size=500, path=b"/up/Show/sub/b.txt"),
                  6: vnode(7, 3, 9, size=99, path=b"/up/Show/log", flags=2),      # written
                  7: vnode(7, 4, 9, size=99, path=b"/up/Show/rw", flags=3),
                  8: vnode(7, 5, 9, size=99, path=b"/up/Shows/c.mkv"),            # a neighbour
                  9: vnode(7, 6, 9, size=99, path=b"/up/Show/dir", mode=0o040755),
                  10: vnode(7, 7, 9, size=99, path=b"/etc/ssl/cert.pem")})
        self.assertEqual(fdinfo.files_read_under(123, b"/up/Show"),
                         {(7, 1): (400, 1000), (7, 2): (50, 500)})
        self.assertEqual(fdinfo.files_read_under(123, b"/up/Show/"),
                         {(7, 1): (400, 1000), (7, 2): (50, 500)})

    def test_a_process_that_has_gone_has_no_files(self):
        self.use({})
        self.assertIsNone(fdinfo._fds(123, fdinfo.PROX_FDTYPE_VNODE))
        self.assertIsNone(fdinfo.files_read_under(123, b"/up"))


class FolderReadsTest(unittest.TestCase):
    """Item 25 for folders: closed files count whole, open ones to their
    offset; a resumed run counts from where each file was first seen."""

    def reads(self, resumed=False):
        self.answers = []
        patcher = mock.patch.object(fdinfo, "files_read_under",
                                    side_effect=lambda pid, root: self.answers.pop(0))
        self.enterContext(patcher)
        return fdinfo.FolderReads("/up/Show", resumed=resumed)

    def test_a_fresh_run(self):
        meter = self.reads()
        self.answers += [{}, {(1, 1): (300, 1000)}, {(1, 2): (50, 500)},
                         {(1, 2): (500, 500)}, {}]
        self.assertEqual([meter.read(9) for _ in range(5)], [0, 300, 1050, 1500, 1500])

    def test_a_resumed_run_counts_only_what_it_reads(self):
        meter = self.reads(resumed=True)
        self.answers += [{(1, 1): (600, 1000)}, {(1, 1): (900, 1000)}, {}]
        self.assertEqual([meter.read(9) for _ in range(3)], [0, 300, 400])

    def test_a_file_opened_again_is_not_counted_twice(self):
        meter = self.reads()
        self.answers += [{(1, 1): (300, 1000)}, {}, {(1, 1): (200, 1000)}, {}]
        self.assertEqual([meter.read(9) for _ in range(4)], [300, 1000, 200, 1000])

    def test_nothing_is_said_once_lftp_has_gone(self):
        meter = self.reads()
        self.answers += [{(1, 1): (300, 1000)}, None]
        self.assertEqual(meter.read(9), 300)
        self.assertIsNone(meter.read(9))
        self.assertIsNone(meter.read("x"))

    def test_without_libproc(self):
        self.enterContext(mock.patch.object(fdinfo, "_libproc", return_value=None))
        self.assertIsNone(fdinfo.source_offset(os.getpid(), 1, 2))
        self.assertEqual(fdinfo.unsent_bytes([os.getpid()]), 0)
        self.assertIsNone(fdinfo.read_rchar(os.getpid()))

    @unittest.skipUnless(sys.platform == "darwin", "the real libproc is macOS's")
    def test_the_real_libproc_reads_this_process(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "source.bin"
            path.write_bytes(os.urandom(100_000))
            st = path.stat()
            self.assertIsNone(fdinfo.source_offset(os.getpid(), st.st_dev, st.st_ino))
            with open(path, "rb", buffering=0) as fh:
                fh.read(60_000)
                self.assertEqual(fdinfo.source_offset(os.getpid(), st.st_dev, st.st_ino), 60_000)
        with socket.socket() as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            with socket.create_connection(srv.getsockname()) as c:
                peer, _ = srv.accept()
                with peer:
                    c.sendall(b"x" * 1000)
                    time.sleep(0.2)
                    raw = fdinfo._fdinfo(os.getpid(), peer.fileno(), fdinfo.PROC_PIDFDSOCKETINFO,
                                         fdinfo.SOCKET_INFO_SIZE)
                    self.assertEqual(struct.unpack_from("=ii", raw, 24 + 156),
                                     (6, socket.AF_INET))
                    # soi_rcv.sbi_cc, 24 bytes before soi_snd.sbi_cc: the
                    # 1000 bytes waiting to be read prove the layout.
                    self.assertEqual(struct.unpack_from("=I", raw, 24 + 184)[0], 1000)
        self.assertEqual(fdinfo.unsent_bytes([os.getpid()]), 0)


class MacStyleTest(unittest.TestCase):
    """Item 8: Fusion on macOS, with the lists behaving as on Linux.  Fusion
    exists everywhere, so this runs on Linux too."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtWidgets import QApplication
        from ftptus.macos.style import make_style
        # Another test may have made a QCoreApplication: no widgets then.
        cls.app = QCoreApplication.instance() or QApplication([])
        cls.style = make_style()

    def test_it_is_fusion(self):
        self.assertEqual(self.style.baseStyle().name().lower(), "fusion")

    def test_arrows_move_the_keyboard_row_not_the_ticks(self):
        from PySide6.QtWidgets import QStyle
        H = QStyle.StyleHint
        self.assertEqual(self.style.styleHint(H.SH_ItemView_MovementWithoutUpdatingSelection), 1)
        self.assertEqual(self.style.styleHint(H.SH_ItemView_ArrowKeysNavigateIntoChildren), 1)

    def test_no_underlined_letters(self):
        from PySide6.QtWidgets import QStyle
        self.assertEqual(self.style.styleHint(QStyle.StyleHint.SH_UnderlineShortcut), 0)

    def test_no_row_backgrounds_for_views_that_draw_their_own_rows(self):
        from PySide6.QtWidgets import QProxyStyle, QStyle
        from ftptus.macos import style
        P = QStyle.PrimitiveElement
        own = SimpleNamespace(property=lambda name: name == style.OWN_HIGHLIGHT)
        plain = SimpleNamespace(property=lambda name: None)
        drawn = []
        # What would go on to Fusion is recorded instead of painted.
        with mock.patch.object(QProxyStyle, "drawPrimitive", lambda *a: drawn.append(a[1:])):
            for element in (P.PE_PanelItemViewRow, P.PE_FrameFocusRect):
                self.style.drawPrimitive(element, None, None, own)
            self.assertEqual(drawn, [])
            self.style.drawPrimitive(P.PE_PanelItemViewRow, None, None, plain)
            self.style.drawPrimitive(P.PE_IndicatorCheckBox, None, None, own)
        self.assertEqual([d[0] for d in drawn], [P.PE_PanelItemViewRow, P.PE_IndicatorCheckBox])

    def test_a_focus_frame_asked_for_without_its_widget_is_left_out_too(self):
        # QTreeView::drawRow names no widget for the focus frame; the
        # painter's device is the view's viewport.
        from PySide6.QtWidgets import QApplication, QProxyStyle, QStyle, QWidget
        if not isinstance(self.app, QApplication):
            self.skipTest("another test made a QCoreApplication")
        from ftptus.macos import style
        view, other = QWidget(), QWidget()
        view.setProperty(style.OWN_HIGHLIGHT, True)
        drawn = []
        with mock.patch.object(QProxyStyle, "drawPrimitive", lambda *a: drawn.append(a[1:])):
            for owner, viewport in ((view, QWidget(view)), (other, QWidget(other))):
                painter = SimpleNamespace(device=lambda vp=viewport: vp)
                self.style.drawPrimitive(QStyle.PrimitiveElement.PE_FrameFocusRect, None, painter)
        self.assertEqual(len(drawn), 1)            # only the other view's frame

    def test_every_view_with_its_own_rows_says_so(self):
        import ast
        from ftptus.ui import widgets
        self.assertEqual(widgets.OWN_HIGHLIGHT, "ownHighlight")
        marked = set()
        for name in ("browser", "local_pane", "downloads_panel"):
            tree = ast.parse((REPO / "ftptus" / "ui" / f"{name}.py").read_text(encoding="utf-8"))
            for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
                if "setProperty(OWN_HIGHLIGHT, True)" in ast.unparse(cls):
                    marked.add(cls.name)
        self.assertEqual(marked, {"FileList", "FolderTree", "_LocalList", "QueueView"})

    def test_the_folder_tree_says_it_draws_its_own(self):
        from PySide6.QtWidgets import QApplication
        if not isinstance(self.app, QApplication):
            self.skipTest("another test made a QCoreApplication")
        from ftptus.ui import browser
        self.assertTrue(browser.FolderTree().property(browser.OWN_HIGHLIGHT))


class Tls12ForFtpsUploadsTest(unittest.TestCase):
    """Item 17: macOS's lftp is built with OpenSSL, which has no ssl:priority
    word for TLS 1.3; FTPS uploads get TLS 1.2 through OPENSSL_CONF."""

    def test_the_settings_file_caps_at_tls_1_2(self):
        from ftptus import lftp
        text = Path(lftp.MACOS_TLS12_CONF).read_text(encoding="utf-8")
        self.assertIn("MaxProtocol = TLSv1.2", text)
        self.assertIn("openssl_conf = ", text)

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_only_ftps_uploads_get_it(self):
        from ftptus import lftp
        utf8 = {**os.environ, "LANG": "en_US.UTF-8"}
        env = lftp.launch_env("ftps", upload=True, environ=utf8)
        self.assertEqual(env["OPENSSL_CONF"], lftp.MACOS_TLS12_CONF)
        self.assertEqual(env["PATH"], utf8["PATH"])
        self.assertIsNotNone(lftp.launch_env("ftps-implicit", upload=True, environ=utf8))
        for protocol, upload in (("ftps", False), ("ftp", True), ("sftp", True)):
            self.assertIsNone(lftp.launch_env(protocol, upload=upload, environ=utf8), protocol)

    @unittest.skipIf(sys.platform == "darwin", "Linux keeps lftp's environment")
    def test_linux_never_adds_openssl_settings(self):
        from ftptus import lftp
        utf8 = {**os.environ, "LANG": "en_US.UTF-8"}
        for protocol in ("ftps", "ftps-implicit", "ftp", "sftp"):
            for upload in (True, False):
                self.assertIsNone(lftp.launch_env(protocol, upload=upload, environ=utf8))


class DispatchTest(unittest.TestCase):
    """The app's modules pick the macOS code on macOS, and only there."""

    def _run(self, code: str, home: str) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in ("FTPTUS_HOME",)}
        env.update(HOME=home, PYTHONPATH=str(REPO))
        out = subprocess.run([sys.executable, "-c", code], env=env, cwd=home,
                             capture_output=True, text=True, timeout=60, check=True)
        return json.loads(out.stdout)

    def test_macos_picks_the_macos_modules(self):
        with tempfile.TemporaryDirectory() as home:
            got = self._run(_DISPATCH, home)
            self.assertEqual(got["config"], f"{home}/Library/Application Support/FTPtus")
            self.assertEqual(got["state"], f"{home}/Library/Application Support/FTPtus/state")
            self.assertEqual(got["cache"], f"{home}/Library/Caches/FTPtus")
            self.assertEqual(got["store"], "ftptus.macos.keychain")
            self.assertEqual(got["notify"], "ftptus.macos.notify")
            self.assertEqual(got["ssh"], "ftptus.macos.procinfo")
            self.assertEqual(got["ftp"], "ftptus.macos.procinfo")
            self.assertEqual(got["staging_ok"], ["apfs", "hfs"])
            self.assertEqual(got["lifeline"], "Lifeline")
            self.assertEqual(got["sync"], "ftptus.macos.durable")
            self.assertEqual(got["sync_dir"], "ftptus.macos.durable")
            self.assertEqual(got["upload"], "ftptus.macos.fdinfo")
            self.assertEqual(got["unsent"], "ftptus.macos.fdinfo")
            self.assertEqual(got["folder"], "ftptus.macos.fdinfo")

    def test_linux_keeps_its_own(self):
        with tempfile.TemporaryDirectory() as home:
            got = self._run(_DISPATCH.replace('sys.platform = "darwin"', 'sys.platform = "linux"'), home)
            self.assertEqual(got["store"], "ftptus.credentials")
            self.assertEqual(got["notify"], "ftptus.notify")
            self.assertEqual(got["ssh"], "ftptus.progress")
            self.assertEqual(got["staging_ok"], [])
            self.assertEqual(got["lifeline"], "NoneType")
            self.assertNotIn("Library", got["config"])
            self.assertEqual(got["sync"], "ftptus.jobs")
            self.assertEqual(got["sync_dir"], "ftptus.paths")
            self.assertEqual(got["upload"], "ftptus.progress")
            self.assertIsNone(got["folder"])            # rchar


if __name__ == "__main__":
    unittest.main()
