"""What a folder download holds, file by file, for its row in the Transfers
list: lftp's `find -l` listing (lftp.parse_contents), written by the
download's own script; each file's bytes on disk (progress.scan_payload
with per_file); the listing kept beside the job's log and read when it
changes (jobs.job_files); and JobManager keeping it all up to date.  The
real lftp writing the listing is tested against live servers
(test_lftp_ftp_live, test_lftp_upload_live)."""
from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest import mock

from ftptus import jobs, lftp, progress
from ftptus.jobs import Job, Phase, job_files
from ftptus.naming import fold_key
from tests.unit.test_jobs import StartTestCase, temp_dir

# lftp's `find -l` over SFTP and FTP (owner, size, date, path).
LISTING = """\
drwxr-xr-x  user/user          4096 2026-12-19 08:50:13 /data/My Show/
-rw-r--r--  user/user             6 2026-12-19 08:49:31 /data/My Show/notes.txt
drwxr-xr-x  user/user          4096 2026-12-19 08:49:31 /data/My Show/Season 1/
-rw-r--r--  user/user    1048593 2026-12-19 08:49:31 /data/My Show/Season 1/ep 1.mkv
-rw-r--r--  1000/1000       300000 Dec 19  2024 /data/My Show/Season 1/ep 2.mkv
lrwxrwxrwx  user/user             4 2026-12-19 08:49:31 /data/My Show/away -> /etc
-rw-r--r--  ?/?                       2026-12-19 08:49:31 /data/My Show/no size.txt
"""


class ParseContentsTest(unittest.TestCase):
    def test_files_with_their_sizes_in_the_order_listed(self):
        self.assertEqual(lftp.parse_contents(LISTING.splitlines(), "/data/My Show"), [
            ("notes.txt", 6), ("Season 1/ep 1.mkv", 1048593), ("Season 1/ep 2.mkv", 300000),
            ("no size.txt", -1)])

    def test_at_most_limit(self):
        self.assertEqual(len(lftp.parse_contents(LISTING.splitlines(), "/data/My Show", 2)), 2)

    def test_lines_that_are_not_below_the_folder(self):
        lines = ["find: Access failed: 550 (x)",
                 "-rw-r--r--  u/g  5 2026-12-19 08:49:31 /data/My Showtime/a",
                 "-rw-r--r--  u/g  5 2026-12-19 08:49:31 /data/My Show/../etc/passwd",
                 "-rw-r--r--  u/g  5 2026-12-19 08:49:31 /data/My Show//a",
                 "/data/My Show/plain line.txt"]          # plain `find`: no size
        self.assertEqual(lftp.parse_contents(lines, "/data/My Show"),
                         [("plain line.txt", -1)])

    def test_the_listing_also_finds_clashes(self):
        # The names-clash listing reads the same lines; links stay out of it.
        self.assertEqual(lftp.parse_listing(LISTING.splitlines(), "/data/My Show/"), [
            (("notes.txt",), False), (("Season 1",), True), (("Season 1", "ep 1.mkv"), False),
            (("Season 1", "ep 2.mkv"), False), (("no size.txt",), False)])


class ScriptTest(unittest.TestCase):
    ARGS = dict(host="sftp.example.com", user="user", port=22, password=None,
                remote_path="/data/My Show", local_dir="/tmp/dest", local_name="My Show",
                segments=4, parallel=2)

    def test_a_folder_is_listed_first_on_the_same_connection(self):
        lines = lftp.build_script(**self.ARGS, is_dir=True,
                                  contents_path="/state/logs/abc.contents").splitlines()
        at = lines.index('find -l "/data/My Show" > "/state/logs/abc.contents" || echo -n')
        self.assertTrue(lines[at + 1].startswith("mirror "))
        self.assertTrue(lines[at - 1].startswith("open "))

    def test_a_file_is_listed_too_without_waiting_long_for_the_server(self):
        lines = lftp.build_script(**self.ARGS, is_dir=False,
                                  contents_path="/state/logs/abc.contents").splitlines()
        at = lines.index('find -l "/data/My Show" > "/state/logs/abc.contents" || echo -n')
        self.assertEqual(lines[at - 1], "set net:max-retries 2")
        before = [ln for ln in lines[:at - 1] if ln.startswith("set net:max-retries ")]
        self.assertEqual(lines[at + 1], before[-1])
        self.assertTrue(lines[at + 2].startswith("pget "))

    def test_a_listing_file_that_isnt_a_full_path_or_has_a_line_break(self):
        for bad in ("logs/abc.contents", "/state/logs/a\nb.contents"):
            with self.subTest(bad=bad), self.assertRaises(lftp.ScriptError):
                lftp.build_script(**self.ARGS, is_dir=True, contents_path=bad)


class PerFileScanTest(unittest.TestCase):
    def test_each_file_and_the_ones_being_written(self):
        root = temp_dir(self) / "Show"
        (root / "Season 1").mkdir(parents=True)
        (root / "notes.txt").write_bytes(b"hello\n")
        (root / "Season 1" / "ep 1.mkv").write_bytes(b"x" * 9000)
        (root / "Season 1" / ("ep 1.mkv" + progress.STATUS_SUFFIX)).write_text("size=20000\n")
        os.symlink("/etc/hostname", root / "link")
        scan = progress.scan_payload(root, per_file=True)
        self.assertEqual(set(scan.per_file), {"notes.txt", "Season 1/ep 1.mkv"})
        self.assertEqual(scan.per_file["notes.txt"], 6)
        self.assertEqual(scan.busy, {"Season 1/ep 1.mkv"})
        self.assertEqual(scan.done_bytes, sum(scan.per_file.values()))
        plain = progress.scan_payload(root)
        self.assertEqual((plain.per_file, plain.busy, plain.done_bytes),
                         ({}, set(), scan.done_bytes))


class JobFilesTest(unittest.TestCase):
    def setUp(self):
        self.logs = temp_dir(self)
        self.enterContext(mock.patch.object(jobs, "LOG_DIR", self.logs))
        self.job = Job(name="My Show", remote_path="/data/My Show", is_dir=True,
                       destination="/tmp")

    def write(self, text: str) -> None:
        self.job.contents_path.write_bytes(text.encode("utf-8", "surrogateescape"))

    def test_read_from_the_listing_beside_the_log(self):
        self.assertEqual(job_files(self.job), [])            # not listed yet
        self.write(LISTING)
        files = job_files(self.job)
        self.assertEqual(files[0], ("notes.txt", 6))
        self.assertIs(job_files(self.job), files)           # unchanged: not read again

    def test_a_line_lftp_is_still_writing_waits(self):
        lines = LISTING.splitlines(keepends=True)
        self.write("".join(lines[:3]) + lines[3][:40])
        self.assertEqual(job_files(self.job), [("notes.txt", 6)])
        self.write(LISTING)
        self.assertEqual(len(job_files(self.job)), 4)

    def test_at_most_max_file_rows(self):
        with mock.patch.object(jobs, "MAX_FILE_ROWS", 3):
            self.write(LISTING)
            self.assertEqual(len(job_files(self.job)), 3)

    def test_never_a_link_nor_for_a_file_or_an_upload(self):
        target = self.logs / "elsewhere"
        target.write_text(LISTING)
        os.symlink(target, self.job.contents_path)
        self.assertEqual(job_files(self.job), [])
        self.job.contents_path.unlink()
        self.write(LISTING)
        for job in (Job(name="a", remote_path="/data/a", is_dir=False, destination="/tmp",
                        id=self.job.id),
                    Job(name="a", remote_path="/up/a", is_dir=True, destination="/up",
                        direction="upload", local_source="/tmp/a", id=self.job.id)):
            self.assertEqual(job_files(job), [])


class FolderJobTest(StartTestCase):
    """JobManager with a folder download: listed in its own script, each file
    measured at every check, the listing gone with the job."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(jobs, "count_ssh_children", return_value=0))
        self.enterContext(mock.patch.object(lftp, "process_started"))
        self.enterContext(mock.patch.object(lftp, "process_ended"))

    def test_listed_by_the_download_then_each_file_measured(self):
        job = self.start(name="My Show", remote_path="/data/My Show", is_dir=True)
        self.assertIn(f'find -l "/data/My Show" > "{job.contents_path}" || echo -n',
                      self.stdin_text())
        job.contents_path.write_text(LISTING)
        target = self.dest / "My Show" / "Season 1"
        target.mkdir()
        (target / "ep 1.mkv").write_bytes(b"x" * 4096)
        (target / ("ep 1.mkv" + progress.STATUS_SUFFIX)).write_text("size=1048593\n")
        self.popen.return_value.poll.return_value = None
        self.manager._poll_running()
        self.assertEqual(job.file_done, {"Season 1/ep 1.mkv": 4096})
        self.assertEqual(job.file_busy, {"Season 1/ep 1.mkv"})
        self.assertEqual(len(job_files(job)), 4)

    def test_a_single_file_is_listed_but_has_nothing_inside(self):
        job = self.start()
        self.assertIn("find -l", self.stdin_text())           # to see later if it changed
        job.contents_path.write_text("-rw-r--r--  1/1  9 2024-01-02 03:04:05 /data/b.mkv\n")
        self.assertEqual(job_files(job), [])

    def test_the_listing_goes_with_the_job(self):
        job = self.start(name="My Show", remote_path="/data/My Show", is_dir=True)
        job.contents_path.write_text(LISTING)
        self.manager.remove(job.id)
        self.assertFalse(job.contents_path.exists())

    def test_listings_of_jobs_no_longer_listed_go_at_startup(self):
        self.logs.mkdir(exist_ok=True)
        kept = Job(name="a", remote_path="/data/a", is_dir=True, destination=str(self.dest))
        self.manager.jobs.append(kept)
        kept.contents_path.write_text(LISTING)
        gone = self.logs / f"0123456789ab{jobs.CONTENTS_SUFFIX}"
        gone.write_text(LISTING)
        self.manager._housekeeping()
        self.assertTrue(kept.contents_path.exists())
        self.assertFalse(gone.exists())

    def test_a_paused_folder_is_measured_when_its_row_is_opened(self):
        job = self.start(name="My Show", remote_path="/data/My Show", is_dir=True)
        job.contents_path.write_text(LISTING)
        (self.dest / "My Show" / "notes.txt").write_bytes(b"hello\n")
        self.manager._procs.clear()
        job.phase = Phase.PAUSED
        job.file_done = {}
        self.assertTrue(self.manager.measure_files(job.id))
        self.assertEqual(job.file_done, {"notes.txt": 6})
        self.assertFalse(self.manager.measure_files(job.id))      # nothing new
        job.phase = Phase.DONE
        self.assertFalse(self.manager.measure_files(job.id))


class FileSpeedTest(StartTestCase):
    """Each file of a folder download has its own speed while it is written:
    measured from one check of the folder to the next."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(jobs, "count_ssh_children", return_value=0))
        self.enterContext(mock.patch.object(lftp, "process_started"))
        self.enterContext(mock.patch.object(lftp, "process_ended"))
        self.job = Job(name="My Show", remote_path="/data/My Show", is_dir=True,
                       destination=str(self.dest))
        self.speeds = self.manager._file_speeds

    def test_from_one_measurement_to_the_next(self):
        a, b = "Season 1/ep 1.mkv", "Season 1/ep 2.mkv"
        busy = {a, b}
        self.assertEqual(self.speeds(self.job, {a: 1000, b: 0}, busy, 10.0), {a: 0.0, b: 0.0})
        self.job.file_done = {a: 1000, b: 0}
        speeds = self.speeds(self.job, {a: 3000, b: 500}, busy, 11.0)
        self.assertEqual(speeds, {a: 2000.0, b: 500.0})

    def test_a_file_new_since_the_last_look_got_its_bytes_since_then(self):
        a, new = "a.mkv", "b.mkv"
        self.speeds(self.job, {a: 100}, {a}, 10.0)
        self.job.file_done = {a: 100}
        speeds = self.speeds(self.job, {a: 100, new: 4000}, {a, new}, 12.0)
        self.assertEqual(speeds[new], 2000.0)

    def test_files_already_there_when_the_run_started_wait_for_a_second_look(self):
        # Their bytes came from an earlier run, not from the last second.
        self.assertEqual(self.speeds(self.job, {"a.mkv": 10**9}, {"a.mkv"}, 10.0),
                         {"a.mkv": 0.0})

    def test_only_files_being_written(self):
        done, idle_busy, growing = "done.txt", "stalled.mkv", "small.txt"
        self.speeds(self.job, {done: 6, idle_busy: 100, growing: 1}, {idle_busy}, 10.0)
        self.job.file_done = {done: 6, idle_busy: 100, growing: 1}
        speeds = self.speeds(self.job, {done: 6, idle_busy: 100, growing: 9}, {idle_busy}, 11.0)
        self.assertNotIn(done, speeds)                   # finished: no speed
        self.assertEqual(speeds[growing], 8.0)           # written without a status file
        self.assertEqual(speeds[idle_busy], 0.0)         # being written, nothing arrived

    def test_measured_at_each_check_and_gone_when_it_stops(self):
        job = self.start(name="My Show", remote_path="/data/My Show", is_dir=True)
        target = self.dest / "My Show"
        part = target / "ep 1.mkv"
        (target / ("ep 1.mkv" + progress.STATUS_SUFFIX)).write_text("size=1048593\n")
        self.popen.return_value.poll.return_value = None
        part.write_bytes(b"x" * 4096)
        with mock.patch.object(jobs.time, "monotonic", return_value=100.0):
            self.manager._poll_running()
        part.write_bytes(b"x" * 4096 * 3)
        self.manager._next_scan.clear()
        with mock.patch.object(jobs.time, "monotonic", return_value=101.0):
            self.manager._poll_running()
        self.assertEqual(job.file_speed, {"ep 1.mkv": 8192.0})
        self.manager.pause(job.id)
        self.assertEqual(job.file_speed, {})
        self.assertNotIn(job.id, self.manager._file_meters)


class ClashListingIsTheContentsTest(StartTestCase):
    """On a drive that can't tell some names apart the folder is listed
    first anyway: that listing is what the row shows, not listed twice."""

    def setUp(self):
        super().setUp()
        self.folding.return_value = fold_key
        self.enterContext(mock.patch.object(jobs, "count_ssh_children", return_value=0))
        self.enterContext(mock.patch.object(lftp, "process_started"))
        self.enterContext(mock.patch.object(lftp, "process_ended"))

    def test_it(self):
        job = self.start(name="My Show", remote_path="/data/My Show", is_dir=True)
        listing = self.logs / f"{job.id}.list"
        listing.write_text(LISTING)
        self.popen.return_value.poll.return_value = 0
        self.manager._poll_running()                        # the listing ended
        self.assertFalse(listing.exists())
        self.assertEqual(len(job_files(job)), 4)
        script = self.stdin_text()
        self.assertTrue(script.rstrip().endswith("quit"))
        self.assertIn("mirror ", script)
        self.assertNotIn("find -l", script)


if __name__ == "__main__":
    unittest.main()
