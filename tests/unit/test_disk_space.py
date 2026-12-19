"""A download never fills the drive it writes to.

Before it starts, it must fit beside what the other running downloads still
need on that drive, and leave the drive's safety floor free (fsinfo.space_floor).
While it runs, it stops before the drive gets below that floor, whatever is
filling it, keeping what it has for Try again.  The words a person reads
for both come from messages.friendly_error."""
from __future__ import annotations

import os
import unittest
from collections import namedtuple
from unittest import mock

from ftptus import fsinfo, jobs, lftp, messages
from ftptus.jobs import Phase
from ftptus.ui import downloads_panel as dp
from tests.unit.test_jobs import StartTestCase

GB, MB = 10 ** 9, 10 ** 6          # as the window counts them (friendly_size)
GIB, MIB = 1024 ** 3, 1024 ** 2
Usage = namedtuple("Usage", "total used free")


class SpaceFloorTest(unittest.TestCase):
    def test_half_a_gigabyte_or_five_percent_of_a_small_drive(self):
        with mock.patch.object(fsinfo.shutil, "disk_usage", return_value=Usage(500 * GIB, 0, 0)):
            self.assertEqual(fsinfo.space_floor("/"), 512 * MIB)
        with mock.patch.object(fsinfo.shutil, "disk_usage", return_value=Usage(4 * GIB, 0, 0)):
            self.assertEqual(fsinfo.space_floor("/"), 4 * GIB // 20)

    def test_a_drive_that_doesnt_say_its_size_has_none(self):
        with mock.patch.object(fsinfo.shutil, "disk_usage", return_value=Usage(0, 0, 0)):
            self.assertEqual(fsinfo.space_floor("/"), 0)


class SpaceTestCase(StartTestCase):
    """Downloads to a share that doesn't report its free space (a share opened
    through kio-fuse), put together in the preparation folder first: the
    case that filled a system drive."""

    STAGING = True

    def setUp(self):
        super().setUp()
        self.settings.concurrent_jobs = 2
        self.free = {"staging": 61 * GB, "dest": fsinfo.FREE_UNKNOWN}
        for name, fake in (
            ("free_bytes", lambda p: self.free["staging" if "staging" in str(p) else "dest"]),
            ("same_filesystem", lambda a, b: ("staging" in str(a)) == ("staging" in str(b))),
            ("space_floor", lambda p: 500 * MB),
            ("count_ssh_children", lambda *a: 0),
        ):
            self.enterContext(mock.patch.object(jobs, name, side_effect=fake))
        self.enterContext(mock.patch.object(lftp, "process_started"))
        self.enterContext(mock.patch.object(lftp, "process_ended"))
        self.popen.return_value.poll.return_value = None        # lftp keeps running

    def download(self, name, size, **extra):
        return self.start(name=name, remote_path=f"/data/{name}", is_dir=True,
                          total_bytes=size, **extra)


class BeforeItStartsTest(SpaceTestCase):
    def test_two_downloads_that_each_fit_alone_but_not_together(self):
        first = self.download("Show A", 40 * GB)
        self.assertIs(first.phase, Phase.DOWNLOADING)
        with self.assertLogs(jobs.log, "WARNING"):
            second = self.download("Show B", 30 * GB)
        self.assertIs(second.phase, Phase.FAILED)
        self.assertIn("is needed with the other downloads going there", second.error)
        self.assertEqual(self.popen.call_count, 1)                 # never started

    def test_it_leaves_the_floor_free(self):
        self.free["staging"] = 10 * GB
        with self.assertLogs(jobs.log, "WARNING"):
            job = self.download("Show", 10 * GB - 100 * MB)
        self.assertIs(job.phase, Phase.FAILED)
        self.assertNotIn("other downloads", job.error)

    def test_an_unknown_size_needs_the_floor_at_least(self):
        self.free["staging"] = 300 * MB
        with self.assertLogs(jobs.log, "WARNING"):
            job = self.download("Show", 0)
        self.assertIs(job.phase, Phase.FAILED)
        self.assertIn("has 300 MB free but 500 MB is needed", job.error)

    def test_an_unknown_size_with_room_starts(self):
        job = self.download("Show", 0)
        self.assertIs(job.phase, Phase.DOWNLOADING)

    def test_a_drive_that_doesnt_report_its_space_is_never_refused(self):
        self.free["staging"] = 900 * GB                             # room to prepare it
        job = self.start(name="b.mkv", remote_path="/data/b.mkv", is_dir=False,
                         total_bytes=500 * GB)
        self.assertIs(job.phase, Phase.DOWNLOADING, job.error)


class WhileItRunsTest(SpaceTestCase):
    def test_stopped_before_the_drive_fills_and_what_it_has_is_kept(self):
        job = self.download("Show", 0)
        part = job.staged_payload / "ep 1.mkv"
        part.parent.mkdir(parents=True)
        part.write_bytes(b"x" * 4096)
        self.manager._poll_running()
        self.assertIs(job.phase, Phase.DOWNLOADING)               # still room
        self.free["staging"] = 200 * MB                            # something filled it
        self.manager._next_scan.clear()
        with self.assertLogs(jobs.log, "WARNING"):
            self.manager._poll_running()
        self.assertIs(job.phase, Phase.FAILED)
        self.assertTrue(job.error.startswith("Staging area ("), job.error)
        self.assertIn("is nearly full: 200 MB free", job.error)
        self.assertNotIn(job.id, self.manager._procs)               # lftp was stopped
        self.popen.return_value.terminate.assert_called()
        self.assertTrue(part.exists())                              # kept for Try again
        self.assertEqual(self.manager._claims_on(self.settings.staging_dir, None), 0)

    def test_the_others_on_the_drive_are_counted_only_while_running(self):
        first = self.download("Show A", 40 * GB, done_bytes=10 * GB)
        self.assertEqual(self.manager._claims_on(self.settings.staging_dir, None), 30 * GB)
        self.manager.pause(first.id)
        self.assertEqual(self.manager._claims_on(self.settings.staging_dir, None), 0)

    def test_a_share_is_left_to_say_so_itself(self):
        job = self.download("Show", 0)
        self.manager._slow_fs.add(job.id)
        self.free["staging"] = 1 * MB
        with mock.patch.object(self.manager, "_background_scan", return_value=None):
            self.manager._poll_running()
        self.assertIs(job.phase, Phase.DOWNLOADING)


class WordsTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch("ftptus.places.missing_drive", return_value=""))
        self.enterContext(mock.patch.object(
            messages, "drive_name",
            side_effect=lambda p: "This computer" if p == "/" else "Media"))

    def test_a_preparation_folder_nearly_full(self):
        raw = ("Staging area (/) is nearly full: 200 MB free. "
               "Stopped before it filled up; what was downloaded is kept.")
        headline, advice = messages.friendly_error(raw, "/run/media/user/Media/TV")
        self.assertEqual(headline, "Stopped before the drive filled up")
        self.assertIn("preparation folder on your system drive, which has only 200 MB left",
                      advice)
        self.assertIn("Settings › Advanced", advice)
        self.assertIn("What was downloaded is kept.", advice)

    def test_a_destination_nearly_full(self):
        raw = "Destination (/run/media/user/Media) is nearly full: 90 MB free. Stopped."
        headline, advice = messages.friendly_error(raw, "/run/media/user/Media/TV")
        self.assertEqual(headline, "Stopped before the drive filled up")
        self.assertTrue(advice.startswith("Media has only 90 MB left."), advice)

    def test_the_other_downloads_are_named(self):
        raw = ("Staging area (/) has 61.0 GB free but 71.2 GB is needed with the other "
               "downloads going there.")
        _headline, advice = messages.friendly_error(raw, "/run/media/user/Media/TV")
        self.assertIn("this needs 71.2 GB with the other downloads going there.", advice)


class KeptOnThisComputerTest(unittest.TestCase):
    """A paused download put together on this computer says how much room
    its partial copy takes there."""

    def job(self, **attrs):
        job = jobs.Job(name="Show", remote_path="/data/Show", is_dir=True,
                       destination="/run/media/user/Media/TV")
        job.phase = Phase.PAUSED
        for key, value in attrs.items():
            setattr(job, key, value)
        return job

    def test_staged(self):
        job = self.job(use_staging=True, staging_root="/home/user/.cache/ftptus/staging",
                       done_bytes=1_700_000_000)
        self.assertEqual(dp.paused_direction(job), " · 1.7 GB kept on this computer")

    def test_otherwise_the_direction(self):
        self.assertEqual(dp.paused_direction(self.job(done_bytes=5)), " · downloading")
        self.assertEqual(dp.paused_direction(self.job(use_staging=True, staging_root="/s")),
                         " · downloading")


class UnresumableTest(unittest.TestCase):
    """A file lftp was writing in parts, stopped before it first saved its
    status, has holes and nothing to say where: it downloads again from the
    start instead of being taken as done up to its length."""

    def setUp(self):
        from tests.unit.test_jobs import temp_dir
        self.dir = temp_dir(self)
        probe = self.dir / "probe"
        with open(probe, "wb") as fh:
            fh.truncate(1 << 20)
        if os.lstat(probe).st_blocks:
            self.skipTest("this drive doesn't keep holes")
        probe.unlink()

    def holey(self, path, size=4 << 20):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(b"x" * (1 << 20))            # part 1 written
            fh.seek(size - (1 << 20))
            fh.write(b"y" * (1 << 20))            # the last part written, a hole between
        return path

    def test_a_file_with_holes_and_no_status_goes(self):
        part = self.holey(self.dir / "Big File.bin")
        self.assertEqual(jobs.discard_unresumable(part), [part])
        self.assertFalse(part.exists())

    def test_one_with_a_good_status_stays(self):
        part = self.holey(self.dir / "Big File.bin", size=4 << 20)
        good = ("size=4194304\n0.pos=1048576\n0.limit=2097152\n"
                "1.pos=4194304\n1.limit=4194304\n")
        (self.dir / ("Big File.bin" + jobs._STATUS)).write_text(good)
        self.assertEqual(jobs.discard_unresumable(part), [])
        self.assertTrue(part.exists())

    def test_a_placeholder_status_doesnt_save_it(self):
        part = self.holey(self.dir / "Big File.bin")
        (self.dir / ("Big File.bin" + jobs._STATUS)).write_text("size=-2\n0.pos=17268736\n")
        self.assertEqual(jobs.discard_unresumable(part), [part])

    def test_a_file_written_from_the_start_stays(self):
        part = self.dir / "notes.txt"
        part.write_bytes(b"half of it")          # lftp carries on from its end
        self.assertEqual(jobs.discard_unresumable(part), [])

    def test_inside_a_folder_only_the_files_with_holes(self):
        folder = self.dir / "Show"
        bad = self.holey(folder / "Season 1" / "ep 1.mkv")
        done = folder / "ep 0.mkv"
        done.write_bytes(b"z" * 4096)
        link = folder / "away"
        os.symlink(bad, link)
        self.assertEqual(jobs.discard_unresumable(folder), [bad])
        self.assertTrue(done.exists() and os.path.islink(link))

    def test_nothing_there(self):
        self.assertEqual(jobs.discard_unresumable(self.dir / "missing"), [])


if __name__ == "__main__":
    unittest.main()
