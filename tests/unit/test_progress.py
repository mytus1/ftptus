"""Progress measurement: allocated-bytes maths for sparse files, folder totals
that skip lftp's sidecars and never follow symbolic links, and the smoothed
rate meter with its ETA."""
from __future__ import annotations

import os
import signal
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from ftptus import progress
from ftptus.progress import (
    RateMeter,
    count_ssh_children,
    file_done_bytes,
    scan_payload,
    tree_done_bytes,
)
from tests.unit import linux_only

MiB = 1024 * 1024


def fake_stat(size: int, blocks: int, mode: int = stat.S_IFREG | 0o644):
    return mock.patch.object(progress.os, "lstat", return_value=SimpleNamespace(
        st_size=size, st_blocks=blocks, st_mode=mode))


def plain_size(st) -> int:
    """Stand-in for the allocated-bytes maths: the exact size of a regular file."""
    return st.st_size if stat.S_ISREG(st.st_mode) else 0


def write_synced(path: Path, data: bytes, length: int | None = None) -> None:
    """Write `data` at offset 0, optionally extending the file to `length`."""
    with open(path, "wb") as fh:
        if length is not None:
            fh.truncate(length)
            fh.seek(0)
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


class FileDoneBytesMathsTest(unittest.TestCase):
    """The arithmetic, on faked stat results."""

    def test_counts_allocated_blocks_not_length_for_a_partly_written_file(self):
        with fake_stat(size=100 * MiB, blocks=4 * MiB // 512):
            self.assertEqual(file_done_bytes("/x"), 4 * MiB)

    def test_never_reports_more_than_the_file_length(self):
        with fake_stat(size=1000, blocks=8):          # one 4 KiB block
            self.assertEqual(file_done_bytes("/x"), 1000)

    def test_empty_file_counts_as_nothing(self):
        with fake_stat(size=0, blocks=8):
            self.assertEqual(file_done_bytes("/x"), 0)

    def test_missing_file_counts_as_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(file_done_bytes(Path(tmp) / "absent.bin"), 0)

    def test_anything_but_a_regular_file_counts_as_nothing(self):
        for mode in (stat.S_IFLNK | 0o777, stat.S_IFDIR | 0o755, stat.S_IFIFO | 0o644):
            with self.subTest(mode=oct(mode)), fake_stat(size=4096, blocks=8, mode=mode):
                self.assertEqual(file_done_bytes("/x"), 0)


class FileDoneBytesOnDiskTest(unittest.TestCase):
    """The same, on real files in a temporary directory."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_sparse_file_reports_written_bytes_not_its_length(self):
        probe = self.tmp / "probe.bin"
        write_synced(probe, b"", length=8 * MiB)
        if os.stat(probe).st_blocks * 512 >= 8 * MiB:
            self.skipTest("the temporary filesystem does not support sparse files")

        # What a segmented lftp download looks like mid-flight: full length,
        # only part of the data actually written.
        sparse = self.tmp / "sparse.bin"
        write_synced(sparse, b"x" * (4 * MiB), length=100 * MiB)
        done = file_done_bytes(sparse)
        self.assertGreater(done, 0)
        self.assertLess(done, 20 * MiB)

    def test_fully_written_file_reports_its_size(self):
        solid = self.tmp / "solid.bin"
        write_synced(solid, b"y" * (3 * MiB))
        if os.stat(solid).st_blocks == 0:
            self.skipTest("the temporary filesystem reports allocation lazily")
        self.assertAlmostEqual(file_done_bytes(solid), 3 * MiB, delta=64 * 1024)


class TreeDoneBytesTest(unittest.TestCase):
    """Folder totals.  The allocated-bytes maths is replaced by the plain file
    size, so the totals are exact whatever the temporary filesystem's block
    size."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(progress, "_done_from_stat", side_effect=plain_size))

    def test_sums_every_file_in_nested_folders(self):
        (self.tmp / "show" / "s01").mkdir(parents=True)
        (self.tmp / "show" / "e1.mkv").write_bytes(b"a" * 1000)
        (self.tmp / "show" / "s01" / "e2.mkv").write_bytes(b"b" * 234)
        self.assertEqual(tree_done_bytes(self.tmp / "show"), 1234)

    def test_pget_status_sidecars_are_not_counted_as_payload(self):
        (self.tmp / "sub").mkdir()
        (self.tmp / "sub" / "a.bin").write_bytes(b"z" * 1024)
        (self.tmp / "sub" / "a.bin.lftp-pget-status").write_bytes(b"q" * 4096)
        (self.tmp / "sub" / "a.bin.lftp-pget-status.good").write_bytes(b"g" * 300)
        self.assertEqual(tree_done_bytes(self.tmp / "sub"), 1024)

    def test_a_single_file_payload_is_measured_directly(self):
        single = self.tmp / "film.mkv"
        single.write_bytes(b"f" * 777)
        self.assertEqual(tree_done_bytes(single), 777)

    def test_missing_payload_counts_as_nothing(self):
        self.assertEqual(tree_done_bytes(self.tmp / "not-started"), 0)


class SymlinksAreNeverFollowedTest(unittest.TestCase):
    """A download may contain links planted by the server; measuring progress
    must never read through them (a link to / would make every poll walk the
    whole disk)."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(progress, "_done_from_stat", side_effect=plain_size))
        self.outside = self.tmp / "outside"
        self.outside.mkdir()
        (self.outside / "big.bin").write_bytes(b"o" * 50_000)
        self.show = self.tmp / "show"
        self.show.mkdir()
        (self.show / "e1.mkv").write_bytes(b"a" * 1000)

    def test_a_linked_file_is_not_counted(self):
        (self.show / "link.bin").symlink_to(self.outside / "big.bin")
        self.assertEqual(tree_done_bytes(self.show), 1000)

    def test_a_linked_folder_is_not_entered(self):
        (self.show / "linked-folder").symlink_to(self.outside, target_is_directory=True)
        self.assertEqual(tree_done_bytes(self.show), 1000)

    def test_a_payload_that_is_itself_a_link_counts_as_nothing(self):
        link = self.tmp / "payload"
        link.symlink_to(self.outside, target_is_directory=True)
        self.assertEqual(tree_done_bytes(link), 0)
        file_link = self.tmp / "film.mkv"
        file_link.symlink_to(self.outside / "big.bin")
        self.assertEqual(file_done_bytes(file_link), 0)
        self.assertEqual(tree_done_bytes(file_link), 0)


class ScanPayloadTest(unittest.TestCase):
    """One pass over a download gives the poll everything it needs."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(progress, "_done_from_stat", side_effect=plain_size))

    def test_folder_scan_finds_bytes_status_files_and_file_count_together(self):
        show = self.tmp / "show"
        (show / "sub").mkdir(parents=True)
        (show / "e1.mkv").write_bytes(b"a" * 1000)
        (show / "sub" / "e2.mkv").write_bytes(b"b" * 234)
        (show / "sub" / "e2.mkv.lftp-pget-status").write_text("size=1\n", encoding="utf-8")
        (show / "sub" / "e2.mkv.lftp-pget-status.good").write_text("size=1\n", encoding="utf-8")
        scan = scan_payload(show)
        self.assertEqual(scan.done_bytes, 1234)
        self.assertEqual(scan.files, 2)
        self.assertEqual(scan.status_files, [str(show / "sub" / "e2.mkv.lftp-pget-status")])

    def test_single_file_scan_includes_its_sidecar(self):
        film = self.tmp / "film.mkv"
        film.write_bytes(b"f" * 777)
        Path(str(film) + ".lftp-pget-status").write_text("size=777\n", encoding="utf-8")
        scan = scan_payload(film)
        self.assertEqual((scan.done_bytes, scan.files), (777, 1))
        self.assertEqual(scan.status_files, [str(film) + ".lftp-pget-status"])

    def test_a_sidecar_that_is_a_link_is_not_listed(self):
        film = self.tmp / "film.mkv"
        film.write_bytes(b"f")
        Path(str(film) + ".lftp-pget-status").symlink_to(self.tmp / "elsewhere")
        self.assertEqual(scan_payload(film).status_files, [])

    def test_a_download_not_started_yet_is_empty(self):
        scan = scan_payload(self.tmp / "nothing")
        self.assertEqual((scan.done_bytes, scan.files, scan.status_files), (0, 0, []))


@linux_only
class CountSshChildrenTest(unittest.TestCase):
    """Live connections are counted from lftp's own descendants.  The test
    runs its own harmless processes: `sleep` under the name `ssh`."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fake_ssh = self.tmp / "ssh"
        fake_ssh.symlink_to("/usr/bin/sleep")
        other = self.tmp / "helper"
        other.symlink_to("/usr/bin/sleep")
        # A stand-in for lftp: two "ssh" children, one other child, and an
        # "ssh" grandchild under a shell.
        script = (f"{fake_ssh} 30 & {fake_ssh} 30 & {other} 30 & "
                  f"sh -c '{fake_ssh} 30 & wait' & wait")
        self.parent = subprocess.Popen(["sh", "-c", script], start_new_session=True)
        self.addCleanup(self.stop)

    def stop(self):
        try:
            os.killpg(self.parent.pid, signal.SIGKILL)
        except OSError:
            pass
        self.parent.wait(5)

    def wait_for(self, expected: int) -> int:
        deadline = time.monotonic() + 5
        while True:
            got = count_ssh_children(self.parent.pid)
            if got == expected or time.monotonic() > deadline:
                return got
            time.sleep(0.02)

    def test_counts_every_ssh_below_the_process(self):
        self.assertEqual(self.wait_for(3), 3)

    def test_falls_back_to_scanning_when_the_kernel_has_no_children_lists(self):
        self.wait_for(3)
        table = {10: (1, "lftp"), 11: (10, "ssh"), 12: (10, "sh"), 13: (12, "ssh"), 14: (1, "ssh")}
        with mock.patch.object(progress, "_children", side_effect=progress._NoChildrenFile), \
                mock.patch.object(progress, "_ppid_map", return_value=table):
            self.assertEqual(count_ssh_children(10), 2)

    def test_reads_only_this_process_tree_not_every_process(self):
        self.wait_for(3)
        with mock.patch.object(progress, "_ppid_map") as full_scan:
            count_ssh_children(self.parent.pid)
        full_scan.assert_not_called()

    def test_an_exited_process_has_no_connections(self):
        self.stop()
        self.assertEqual(count_ssh_children(self.parent.pid), 0)
        self.assertEqual(count_ssh_children(0), 0)


# /proc/net/tcp and tcp6 as the kernel writes them (trimmed to the columns
# that matter plus a few after the inode).  Port 21 is 0x0015, 990 is 0x03DE.
TCP_TABLE = """\
  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 00000000:0016 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1111 1 0000000000000000 100 0 0 10 0
   1: 0100007F:A1B2 5DB8D822:0015 01 00000000:00000000 00:00000000 00000000  1000        0 2001 1 0000000000000000 20 4 30 10 -1
   2: 0100007F:A1B3 5DB8D822:0015 01 00000000:00000000 00:00000000 00000000  1000        0 2002 1 0000000000000000 20 4 30 10 -1
   3: 0100007F:A1B4 5DB8D822:0015 06 00000000:00000000 03:00001770 00000000     0        0 0 3 0000000000000000
   4: 0100007F:A1B5 5DB8D822:C350 01 00000000:00000000 00:00000000 00000000  1000        0 2003 1 0000000000000000 20 4 30 10 -1
   5: 0100007F:A1B6 5DB8D822:0015 08 00000000:00000000 00:00000000 00000000  1000        0 2004 1 0000000000000000 20 4 30 10 -1
   6: 0100007F:A1B7 5DB8D822:0015 01 00000000:00000000 00:00000000 00000000  1000        0 9999 1 0000000000000000 20 4 30 10 -1
   7: garbage line
   8: 0100007F:A1B8 5DB8D822:ZZZZ 01 00000000:00000000 00:00000000 00000000  1000        0 2005 1
"""
TCP6_TABLE = """\
  sl  local_address                         remote_address                        st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 00000000000000000000000001000000:B000 20010DB8000000000000000000000001:0015 01 00000000:00000000 00:00000000 00000000  1000        0 3001 1 0000000000000000 20 4 30 10 -1
   1: 0000000000000000FFFF00000100007F:B001 0000000000000000FFFF00005DB8D822:0015 01 00000000:00000000 00:00000000 00000000  1000        0 3002 1 0000000000000000 20 4 30 10 -1
   2: 00000000000000000000000001000000:B002 20010DB8000000000000000000000001:03DE 01 00000000:00000000 00:00000000 00000000  1000        0 3003 1 0000000000000000 20 4 30 10 -1
"""


class EstablishedToPortTest(unittest.TestCase):
    """Parsing the kernel's TCP tables: established rows to one remote port."""

    def test_ipv4_rows_to_the_port_that_are_established(self):
        # 2001/2002/9999 are established to :21; 2004 is closing (08), the
        # TIME_WAIT row (06) has no inode, 2003 goes to a passive data port.
        self.assertEqual(progress.established_to_port(TCP_TABLE, 21), {2001, 2002, 9999})

    def test_ipv6_rows_including_ipv4_mapped_ones(self):
        self.assertEqual(progress.established_to_port(TCP6_TABLE, 21), {3001, 3002})
        self.assertEqual(progress.established_to_port(TCP6_TABLE, 990), {3003})

    def test_the_header_listening_sockets_and_garbage_are_skipped(self):
        self.assertEqual(progress.established_to_port(TCP_TABLE, 22), set())
        self.assertEqual(progress.established_to_port("", 21), set())
        self.assertEqual(progress.established_to_port("nonsense\n\n  1: x y z\n", 21), set())

    def test_a_data_port_is_a_different_port(self):
        self.assertEqual(progress.established_to_port(TCP_TABLE, 50000), {2003})


@linux_only
class CountFtpConnectionsTest(unittest.TestCase):
    """count_ftp_connections: this process's sockets matched against the TCP
    tables, so other programs' connections to the same port don't count."""

    def fake_proc(self, fds: dict[str, str | BaseException], tables: dict[str, str | BaseException],
                  listdir_error: BaseException | None = None):
        def listdir(path):
            if path.endswith("/fd"):
                if listdir_error:
                    raise listdir_error
                return list(fds)
            raise AssertionError(f"unexpected listdir {path}")

        def readlink(path):
            target = fds[path.rsplit("/", 1)[1]]
            if isinstance(target, BaseException):
                raise target
            return target

        real_open = open

        def fake_open(path, *args, **kwargs):
            if path in tables:
                content = tables[path]
                if isinstance(content, BaseException):
                    raise content
                return mock.mock_open(read_data=content)()
            return real_open(path, *args, **kwargs)

        self.enterContext(mock.patch.object(progress.os, "listdir", side_effect=listdir))
        self.enterContext(mock.patch.object(progress.os, "readlink", side_effect=readlink))
        self.enterContext(mock.patch("builtins.open", side_effect=fake_open))

    TABLES = {"/proc/net/tcp": TCP_TABLE, "/proc/net/tcp6": TCP6_TABLE}

    def test_counts_only_this_processs_established_control_connections(self):
        # 9999 (established to :21) belongs to some other process.
        self.fake_proc({"0": "/dev/null", "3": "socket:[2001]", "4": "socket:[2002]",
                        "5": "socket:[2003]", "6": "pipe:[77]", "7": "socket:[3002]",
                        "8": "anon_inode:[eventpoll]"}, self.TABLES)
        self.assertEqual(progress.count_ftp_connections(1234, 21), 3)

    def test_an_fd_that_closes_while_reading_is_skipped(self):
        self.fake_proc({"3": "socket:[2001]", "4": FileNotFoundError(), "5": "socket:[2002]"},
                       self.TABLES)
        self.assertEqual(progress.count_ftp_connections(1234, 21), 2)

    def test_a_process_that_has_gone_has_no_connections(self):
        self.fake_proc({}, self.TABLES, listdir_error=FileNotFoundError())
        self.assertEqual(progress.count_ftp_connections(1234, 21), 0)

    def test_fds_that_cant_be_read_count_as_nothing(self):
        self.fake_proc({}, self.TABLES, listdir_error=PermissionError())
        self.assertEqual(progress.count_ftp_connections(1234, 21), 0)

    def test_a_missing_ipv6_table_still_counts_ipv4(self):
        self.fake_proc({"3": "socket:[2001]", "4": "socket:[3002]"},
                       {"/proc/net/tcp": TCP_TABLE, "/proc/net/tcp6": FileNotFoundError()})
        self.assertEqual(progress.count_ftp_connections(1234, 21), 1)

    def test_no_sockets_means_the_tables_are_not_read(self):
        self.fake_proc({"0": "/dev/null"}, {"/proc/net/tcp": AssertionError("read"),
                                            "/proc/net/tcp6": AssertionError("read")})
        self.assertEqual(progress.count_ftp_connections(1234, 21), 0)

    def test_nonsense_arguments_are_zero(self):
        for pid, port in ((0, 21), (-1, 21), (1234, 0), (1234, 70000), (None, 21), ("x", 21)):
            with self.subTest(pid=pid, port=port):
                self.assertEqual(progress.count_ftp_connections(pid, port), 0)


class CountFtpConnectionsLiveTest(unittest.TestCase):
    """The real /proc, with loopback sockets this test opens itself (no
    network): the client ends count, the server's accepted ends don't."""

    def test_counts_this_processs_own_loopback_connections(self):
        import socket
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        port = listener.getsockname()[1]
        clients, accepted = [], []
        for _ in range(3):
            clients.append(socket.create_connection(("127.0.0.1", port), timeout=5))
            accepted.append(listener.accept()[0])
        for sock in clients + accepted:
            self.addCleanup(sock.close)
        self.assertEqual(progress.count_ftp_connections(os.getpid(), port), 3)
        clients[0].close()
        self.assertEqual(progress.count_ftp_connections(os.getpid(), port), 2)


class RateMeterTest(unittest.TestCase):
    def steady_meter(self) -> RateMeter:
        """10 MiB per second for two seconds."""
        meter = RateMeter()
        meter.update(0, 0.0)
        meter.update(10 * MiB, 1.0)
        meter.update(20 * MiB, 2.0)
        return meter

    def test_rate_matches_a_steady_transfer(self):
        self.assertAlmostEqual(self.steady_meter().rate, 10 * MiB)

    def test_first_sample_only_sets_the_baseline(self):
        self.assertEqual(RateMeter().update(5 * MiB, 0.0), 0.0)

    def test_eta_is_remaining_bytes_over_the_rate(self):
        eta = self.steady_meter().eta(20 * MiB, 120 * MiB)
        self.assertAlmostEqual(eta, 10.0)

    def test_eta_is_unknown_when_the_total_is_unknown(self):
        self.assertIsNone(self.steady_meter().eta(5, 0))

    def test_eta_is_unknown_before_any_rate_is_measured(self):
        self.assertIsNone(RateMeter().eta(0, 100))

    def test_eta_is_unknown_once_everything_has_arrived(self):
        self.assertIsNone(self.steady_meter().eta(120 * MiB, 120 * MiB))

    def test_a_one_second_spike_is_smoothed(self):
        meter = self.steady_meter()
        meter.update(20 * MiB + 100 * MiB, 3.0)       # 100 MiB/s for one second
        self.assertGreater(meter.rate, 10 * MiB)
        self.assertLess(meter.rate, 100 * MiB)

    def test_rate_restarts_when_the_file_shrinks(self):
        meter = self.steady_meter()
        self.assertEqual(meter.update(1 * MiB, 3.0), 0.0)

    def test_repeated_timestamp_keeps_the_last_rate(self):
        meter = self.steady_meter()
        self.assertAlmostEqual(meter.update(30 * MiB, 2.0), 10 * MiB)

    def test_reset_forgets_the_rate(self):
        meter = self.steady_meter()
        meter.reset()
        self.assertEqual(meter.rate, 0.0)
        self.assertEqual(meter.update(50 * MiB, 9.0), 0.0)


# ---- uploads ---------------------------------------------------------------------------
QUEUED_TABLE = """\
  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 0100007F:A1B2 5DB8D822:0015 01 00000010:00000000 00:00000000 00000000  1000        0 2001 1
   1: 0100007F:A1B3 5DB8D822:C350 01 00100000:00000000 00:00000000 00000000  1000        0 2002 1
   2: 0100007F:A1B4 5DB8D822:C351 01 00200000:00000000 00:00000000 00000000  1000        0 9999 1
   3: 0100007F:A1B5 5DB8D822:C352 04 00300000:00000000 00:00000000 00000000  1000        0 2003 1
   4: garbage
"""


@linux_only
class UploadProcReadingTest(unittest.TestCase):
    """The /proc readings an upload's progress is built from, on this test's
    own process (offline)."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.tmp / "source.bin"
        self.file.write_bytes(os.urandom(100_000))
        st = os.stat(self.file)
        self.ident = (st.st_dev, st.st_ino)

    def test_rchar_counts_what_this_thread_reads(self):
        before = progress.read_rchar(os.getpid())
        with open(self.file, "rb") as fh:
            fh.read()
        self.assertGreaterEqual(progress.read_rchar(os.getpid()) - before, 100_000)
        self.assertIsNone(progress.read_rchar(4_242_424))          # no such process

    def test_the_offset_is_how_far_the_file_has_been_read(self):
        self.assertIsNone(progress.source_offset(os.getpid(), *self.ident))     # not open
        with open(self.file, "rb", buffering=0) as a, open(self.file, "rb", buffering=0) as b:
            a.read(30_000)
            b.read(70_000)
            self.assertEqual(progress.source_offset(os.getpid(), *self.ident), 70_000)
        self.assertIsNone(progress.source_offset(os.getpid(), *self.ident))
        self.assertIsNone(progress.source_offset(4_242_424, *self.ident))

    def test_another_file_is_not_the_source(self):
        with open(self.file, "rb", buffering=0) as fh:
            fh.read(10)
            self.assertIsNone(progress.source_offset(os.getpid(), self.ident[0], self.ident[1] + 1))

    def test_queued_bytes_of_this_processs_established_connections(self):
        self.assertEqual(progress.queued_in_table(QUEUED_TABLE, {2001, 2002, 2003}),
                         0x10 + 0x100000)                 # 2003 isn't established; 9999 isn't ours
        self.assertEqual(progress.queued_in_table(QUEUED_TABLE, set()), 0)

    def test_unsent_bytes_of_a_real_stalled_connection(self):
        import socket
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        client = socket.create_connection(listener.getsockname(), timeout=5)
        self.addCleanup(client.close)
        server, _ = listener.accept()
        self.addCleanup(server.close)
        client.setblocking(False)
        try:
            while True:                     # until the other end's window is full
                client.send(b"x" * 65536)
        except BlockingIOError:
            pass
        self.assertGreater(progress.unsent_bytes([os.getpid()]), 0)
        self.assertEqual(progress.unsent_bytes([4_242_424]), 0)

    def test_ssh_processes_are_found_through_the_children_lists(self):
        tree = {10: [11, 12], 12: [13], 11: [], 13: []}
        names = {11: "ssh", 12: "sh", 13: "ssh"}
        with mock.patch.object(progress, "_children", side_effect=lambda p: tree.get(p, [])), \
                mock.patch.object(progress, "_comm", side_effect=lambda p: names.get(p, "")):
            self.assertCountEqual(progress.ssh_processes(10), [11, 13])
        table = {10: (1, "lftp"), 11: (10, "ssh"), 12: (10, "sh"), 13: (12, "ssh"), 14: (1, "ssh")}
        with mock.patch.object(progress, "_children", side_effect=progress._NoChildrenFile), \
                mock.patch.object(progress, "_ppid_map", return_value=table):
            self.assertCountEqual(progress.ssh_processes(10), [11, 13])
        self.assertEqual(progress.ssh_processes(0), [])


class UploadMeterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.tmp / "source.bin"
        self.file.write_bytes(os.urandom(100_000))
        self.unsent = self.enterContext(mock.patch.object(progress, "unsent_bytes", return_value=0))
        self.enterContext(mock.patch.object(progress, "ssh_processes", return_value=[]))

    def test_a_file_reads_as_far_as_lftp_has_read_it_less_what_waits_to_be_sent(self):
        meter = progress.UploadMeter(self.file, False)
        self.assertEqual(meter.sample(os.getpid()), 0)            # not opened yet
        with open(self.file, "rb", buffering=0) as fh:
            fh.read(60_000)
            self.unsent.return_value = 15_000
            self.assertEqual(meter.sample(os.getpid()), 45_000)
            self.unsent.return_value = 0
            self.assertEqual(meter.sample(os.getpid()), 60_000)
            fh.seek(10_000)                                       # never goes back
            self.assertEqual(meter.sample(os.getpid()), 60_000)
        # Closed after being read: all of it has left lftp.
        self.assertEqual(meter.sample(os.getpid()), 100_000)

    def test_a_resumed_file_starts_where_the_server_was(self):
        meter = progress.UploadMeter(self.file, False, base=40_000)
        self.assertEqual(meter.sample(os.getpid()), 40_000)
        with open(self.file, "rb", buffering=0) as fh:
            fh.seek(40_000)                                       # `put -c` seeks first
            fh.read(10_000)
            self.assertEqual(meter.sample(os.getpid()), 50_000)

    def test_a_folder_adds_what_lftp_reads_to_what_was_done_before(self):
        counts = iter([1_000, 1_000, 51_000, 31_000, None, 91_000])
        with mock.patch.object(progress, "read_rchar", side_effect=lambda pid: next(counts)), \
                mock.patch.object(progress, "FolderReads", None):     # Linux: rchar
            meter = progress.UploadMeter(self.tmp, True, base=7, pid=123)
            self.assertEqual([meter.sample(123) for _ in range(5)],
                             [7, 50_007, 50_007, 50_007, 90_007])

    def test_a_folder_without_rchar_reads_its_open_files(self):
        # macOS: ftptus/macos/fdinfo.FolderReads, told whether this is a resume.
        made = []

        class Reads:
            def __init__(self, source, resumed):
                made.append((source, resumed))
                self.answers = iter([0, 50_000, None, 90_000])

            def read(self, pid):
                return next(self.answers)

        with mock.patch.object(progress, "FolderReads", Reads):
            meter = progress.UploadMeter(self.tmp, True, base=7, pid=123)
            self.assertEqual([meter.sample(123) for _ in range(4)],
                             [7, 50_007, 50_007, 90_007])
            progress.UploadMeter(self.tmp, True, pid=123)
        self.assertEqual(made, [(self.tmp, True), (self.tmp, False)])

    def test_a_meter_for_something_gone_reports_what_it_had(self):
        meter = progress.UploadMeter(self.tmp / "gone", False, base=5)
        self.assertEqual(meter.sample(os.getpid()), 5)


if __name__ == "__main__":
    unittest.main()
