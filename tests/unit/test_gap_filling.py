"""A drive that fills the gaps a segmented download leaves with zeros, as a
Mac's does (progress.FILLS_GAPS): a download stopped before lftp first saved
its status must not be taken as done up to its length, and the progress shown
must be what arrived.  Played on any system by filling the gaps here."""
from __future__ import annotations

import datetime
import os
import time
import unittest
from pathlib import Path
from unittest import mock

from ftptus import jobs, progress
from ftptus.config import Settings
from ftptus.jobs import Job, JobManager, Phase

from . import test_lftp_ftp_live as live
from .test_jobs import temp_dir
from .test_review_engine import HALF, STATUS, EngineTestCase, listed

MiB = 1 << 20


def fill_gaps(path: Path) -> None:
    """Every hole of `path` written out as zeros: same bytes and time (the app
    knows its own partial file by it), no holes."""
    st = path.stat()
    path.write_bytes(path.read_bytes())
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


def day(offset: float) -> str:
    when = datetime.datetime.fromtimestamp(time.time() + offset, datetime.UTC)
    return when.strftime("%Y-%m-%d") + " 12:00:00"


class CarryOnTest(EngineTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(progress, "FILLS_GAPS", True))

    def kept(self, job: Job, answer: str) -> bool:
        path, before = job.staged_payload, job.staged_payload.read_bytes()
        self.again(job)
        self.answer(job, answer)
        return path.read_bytes() == before

    def test_without_a_status_it_starts_again(self):
        job = self.stopped_half_way(status=None, total_bytes=20)
        with self.assertLogs(jobs.log, "WARNING"):
            self.assertFalse(self.kept(job, listed(20)))

    def test_with_a_status_it_carries_on(self):
        self.assertTrue(self.kept(self.stopped_half_way(), listed(20)))

    def test_over_one_connection_it_carries_on(self):
        self.manager.settings.segments = 1
        job = self.stopped_half_way(status=None, total_bytes=20)
        self.assertTrue(job.one_part)
        self.assertTrue(Job.from_dict(job.to_dict()).one_part)
        self.assertTrue(self.kept(job, listed(20)))
        self.assertTrue(job.one_part)

    def test_parts_from_an_earlier_attempt_are_not_forgotten(self):
        job = self.stopped_half_way()                     # 16 connections
        self.manager.settings.segments = 1
        self.assertTrue(self.kept(job, listed(20)))       # its status says where
        self.assertFalse(job.one_part)
        self.lftp_fails()
        (self.dest / ("b.mkv" + STATUS)).unlink(missing_ok=True)
        jobs.remove_resume_backups(job.resume_dir)
        with self.assertLogs(jobs.log, "WARNING"):
            self.assertFalse(self.kept(job, listed(20)))

    def test_a_finished_file_of_a_folder_is_kept(self):
        """Its time is the server's.  A server that lists only the date of an
        older file: lftp reads that as noon, and gives the file its exact time."""
        old = time.time() - 400 * 86400
        for name, listing, stamp, kept in (
                ("exact", "2024-01-02 03:04:05", 1704164645, True),
                ("date only", day(-400 * 86400), old, True),
                ("another day", day(-400 * 86400), old - 3 * 86400, False),
                ("being written", day(0), time.time(), False),
                ("put there just now", datetime.datetime.now(datetime.UTC).strftime(
                    "%Y-%m-%d %H:%M:%S"), time.time(), False)):
            with self.subTest(name):
                job = self.start(name="Show", remote_path="/data/Show", is_dir=True)
                text = listed(20, listing, "/data/Show/a")
                job.contents_path.write_text(text)
                path = job.staged_payload / "a"
                path.write_bytes(b"x" * 20)
                os.utime(path, (stamp, stamp))
                self.lftp_fails()
                self.again(job)
                self.answer(job, text)
                self.assertEqual(path.exists(), kept)
                self.lftp_fails()
                self.manager.remove(job.id)


class MeasureTest(unittest.TestCase):
    def setUp(self):
        self.dir = temp_dir(self)
        self.enterContext(mock.patch.object(progress, "FILLS_GAPS", True))
        # Every block of the length is there, as after a flush.
        self.enterContext(mock.patch.object(progress, "_done_from_stat", lambda st: st.st_size))
        self.file = self.dir / "a.bin"
        self.file.write_bytes(bytes(4 * MiB))
        self.side = self.dir / ("a.bin" + STATUS)

    def measure(self, last=None) -> int:
        """The same for the file alone and inside a folder."""
        alone = progress.scan_payload(self.file, last=None if last is None else {"": last})
        folder = progress.scan_payload(self.dir, True, None if last is None else {"a.bin": last})
        self.assertEqual(folder.per_file, {"a.bin": alone.done_bytes})
        self.assertEqual(folder.done_bytes, alone.done_bytes)
        self.assertEqual(folder.status_files, alone.status_files)
        return alone.done_bytes

    def test_the_status_says_what_arrived(self):
        self.side.write_text(f"size={4 * MiB}\n0.pos=1000\n0.limit={2 * MiB}\n"
                             f"1.pos={3 * MiB}\n1.limit={4 * MiB}\n")
        self.assertEqual(self.measure(), 1000 + MiB)

    def test_the_last_figure_stands_until_lftp_says(self):
        self.assertEqual(self.measure(last=0), 0)          # just begun, in parts
        self.side.write_text("size=-2\n0.pos=17268736\n")   # carrying on
        self.assertEqual(self.measure(last=777), 777)

    def test_a_finished_file_counts_in_full(self):
        os.utime(self.file, (1e9, 1e9))                    # the server's time
        self.assertEqual(self.measure(last=5), 4 * MiB)

    def test_over_one_connection_the_length_is_right(self):
        self.assertEqual(self.measure(), 4 * MiB)

    def test_a_link_in_place_of_the_status_isnt_followed(self):
        real = self.dir.parent / (self.dir.name + "-elsewhere")
        real.write_text(HALF)
        self.addCleanup(real.unlink)
        self.side.symlink_to(real)
        self.assertIsNone(progress._status_done(str(self.side)))


class LiveTest(unittest.TestCase):
    """Real lftp, against a server on this computer."""

    def setUp(self):
        live._need_ftp(self)
        from PySide6.QtCore import QCoreApplication
        self.app = QCoreApplication.instance() or QCoreApplication([])
        self.enterContext(mock.patch.object(progress, "FILLS_GAPS", True))
        self.work = temp_dir(self)
        for name in ("server", "computer"):
            (self.work / name).mkdir()

    def until(self, done, limit: float) -> bool:
        end = time.monotonic() + limit
        while time.monotonic() < end:
            self.app.processEvents()
            if done():
                return True
            time.sleep(.005)
        return False

    def run_early_pause(self, folder: bool) -> None:
        blob = os.urandom(24 * MiB)
        inside = "Show/ep 1.mkv" if folder else "Show.mkv"
        remote = self.work / "server" / inside
        remote.parent.mkdir(exist_ok=True)
        remote.write_bytes(blob)
        server = live._Server(self.work / "server", self.work, rate=MiB)
        self.addCleanup(server.stop)
        manager = JobManager(Settings(
            protocol="ftp", host="127.0.0.1", user=live.USER, port=server.port,
            notifications=False, segments=16, staging_dir=str(self.work / "staging")))
        self.addCleanup(manager.shutdown)
        manager.set_password(live.PASSWORD)
        name = inside.split("/")[0]
        job = manager.add(name, "/" + name, folder, str(self.work / "computer"), len(blob))
        path = self.work / "computer" / inside
        self.assertTrue(self.until(lambda: path.exists() and path.stat().st_size > 2 * MiB, 20),
                        job.error)
        manager.pause(job.id)
        status = path.with_name(path.name + STATUS)
        # For a folder lftp knows the size and writes the status first.
        self.assertEqual(jobs._status_is_good(status), folder)
        fill_gaps(path)
        self.assertNotEqual(path.read_bytes(), blob)
        manager.enqueue_again(job.id)
        self.assertTrue(self.until(lambda: job.phase in (Phase.DONE, Phase.FAILED), 40))
        self.assertIs(job.phase, Phase.DONE, job.error)
        self.assertEqual(job.staged_payload, self.work / "computer" / name)
        self.assertTrue(path.read_bytes() == blob, "the file isn't what the server has")

    def test_a_file_paused_at_once_arrives_intact(self):
        self.run_early_pause(folder=False)

    def test_a_file_in_a_folder_too(self):
        self.run_early_pause(folder=True)


if __name__ == "__main__":
    unittest.main()
