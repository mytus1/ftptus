"""What the review of the transfer engine found: a transfer never continues
onto data it didn't make, and never touches a person's own file."""
from __future__ import annotations

import errno
import json
import os
import re
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from ftptus import jobs, lftp, messages
from ftptus.config import Settings
from ftptus.jobs import Job, JobManager, Phase, server_key
from ftptus.naming import fold_key

from .test_jobs import StartTestCase, UploadTestCase, settle, temp_dir

STATUS = jobs._STATUS
HALF = "size=20\n0.pos=10\n0.limit=20\n"         # lftp's status: 10 bytes of 20


def listed(size: int, when: str = "2024-01-02 03:04:05", path: str = "/data/b.mkv") -> str:
    return f"-rw-r--r--  1/1  {size} {when} {path}\n"


class EngineTestCase(StartTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(jobs, "count_ssh_children", return_value=0))
        self.enterContext(mock.patch.object(jobs, "not_answering", return_value=""))
        self.popen.return_value.poll.return_value = None

    def ended(self, code: int) -> None:
        self.popen.return_value.poll.return_value = code
        self.manager._poll_running()
        self.popen.return_value.poll.return_value = None

    def lftp_fails(self) -> None:
        with self.assertLogs(jobs.log, "WARNING"):
            self.ended(1)

    def again(self, job: Job) -> None:
        self.manager.enqueue_again(job.id)
        self.manager._start_due()

    def answer(self, job: Job, text: str, code: int = 0) -> None:
        """The listing that comes before carrying on has ended."""
        self.manager._listings[job.id].write_text(text, encoding="utf-8")
        self.ended(code)

    def stopped_half_way(self, status: str | None = HALF, **kw) -> Job:
        """A download of 20 bytes that failed after 10."""
        job = self.start(**kw)
        job.contents_path.write_text(listed(20), encoding="utf-8")
        job.staged_payload.write_bytes(b"x" * 10)
        if status is not None:
            job.staged_payload.with_name(job.local_name + STATUS).write_text(status)
        self.lftp_fails()
        return job


class DownloadOwnsItsTargetTest(EngineTestCase):
    """Finding 3."""

    def test_an_attempt_that_wrote_nothing_leaves_nothing_and_owns_nothing(self):
        job = self.start()
        self.assertTrue((self.dest / "b.mkv").exists())       # made here, before lftp
        self.lftp_fails()
        self.assertEqual(os.listdir(self.dest), [])
        (self.dest / "b.mkv").write_bytes(b"the person's own")
        self.again(job)
        self.assertEqual(job.local_name, "b (2).mkv")
        self.assertIn("Saved as", job.note)
        self.assertEqual((self.dest / "b.mkv").read_bytes(), b"the person's own")

    def test_a_folder_too(self):
        job = self.start(name="Show", remote_path="/data/Show", is_dir=True)
        self.lftp_fails()
        self.assertEqual(os.listdir(self.dest), [])
        (self.dest / "Show").mkdir()
        (self.dest / "Show" / "notes.txt").write_bytes(b"mine")
        self.again(job)
        self.assertEqual(job.local_name, "Show (2)")
        self.assertEqual(os.listdir(self.dest / "Show"), ["notes.txt"])

    def test_a_file_put_in_place_of_the_partial_one_is_left_alone(self):
        job = self.stopped_half_way()
        (self.dest / "b.mkv").unlink()
        (self.dest / "b.mkv").write_bytes(b"theirs, 15 byte")
        self.again(job)
        self.assertEqual(job.local_name, "b (2).mkv")
        self.assertEqual((self.dest / "b.mkv").read_bytes(), b"theirs, 15 byte")
        self.assertFalse(job.resume_dir.exists() and os.listdir(job.resume_dir))

    def test_its_own_partial_is_carried_on(self):
        job = self.stopped_half_way()
        self.again(job)
        self.answer(job, listed(20))
        self.assertEqual(job.local_name, "b.mkv")
        self.assertEqual((self.dest / "b.mkv").read_bytes(), b"x" * 10)
        self.assertIn(f'pget -c -n 16 "/data/b.mkv" -o "{self.dest}/b.mkv"', self.stdin_text())

    def test_an_older_versions_partial_with_a_good_status_is_carried_on(self):
        job = self.stopped_half_way()
        job.target = ""
        job.contents_path.unlink()
        self.again(job)
        self.answer(job, listed(20))
        self.assertEqual(job.local_name, "b.mkv")
        self.assertEqual((self.dest / "b.mkv").read_bytes(), b"x" * 10)

    def test_a_finished_download_is_the_persons_file(self):
        job = self.start()
        (self.dest / "b.mkv").write_bytes(b"x" * 20)
        self.ended(0)
        self.assertIs(job.phase, Phase.DONE)
        self.assertEqual(job.target, "")
        self.assertFalse(self.manager._owns_target(job))

    def test_what_it_made_is_remembered_over_a_restart(self):
        job = self.stopped_half_way()
        again = Job.from_dict(json.loads(json.dumps(job.to_dict())))
        self.assertTrue(again.target.startswith("end:10:"))
        self.assertTrue(self.manager._owns_target(again))

    def test_a_status_file_beside_a_free_name_is_someone_elses(self):
        (self.dest / ("b.mkv" + STATUS)).write_text(HALF)
        job = self.start()
        self.assertEqual(job.local_name, "b (2).mkv")

    def test_two_downloads_whose_names_are_one_on_the_drive(self):
        # A drive that takes "Movie.mkv" and "movie.mkv" for one name.
        real_open, real_lexists, real_lstat = os.open, os.path.lexists, jobs._lstat

        def there(path):
            path = Path(path)
            if path.parent != self.dest:
                return path
            return next((self.dest / n for n in os.listdir(self.dest)
                         if fold_key(n) == fold_key(path.name)), path)

        def folding_open(path, *args, **kw):
            return real_open(there(path) if kw.get("dir_fd") is None else path, *args, **kw)

        with mock.patch.object(os, "open", folding_open), \
                mock.patch.object(os.path, "lexists", lambda p: real_lexists(there(p))), \
                mock.patch.object(jobs, "_lstat", lambda p: real_lstat(there(p))):
            self.settings.concurrent_jobs = 2
            one = self.start(name="Movie.mkv", remote_path="/data/Movie.mkv")
            two = self.start(name="movie.mkv", remote_path="/data/movie.mkv")
        self.assertEqual((one.local_name, two.local_name), ("Movie.mkv", "movie (2).mkv"))


class ChangedOnTheServerTest(EngineTestCase):
    """Finding 4, downloads: the source's size and time are remembered."""

    def carried_on(self, now: str, **kw) -> tuple[Job, bool]:
        job = self.stopped_half_way(**kw)
        self.again(job)
        self.answer(job, now)
        self.assertIn("pget -c", self.stdin_text())
        return job, (self.dest / "b.mkv").read_bytes() == b"x" * 10

    def test_the_same_carries_on(self):
        self.assertTrue(self.carried_on(listed(20))[1])

    def test_another_time_starts_again(self):
        with self.assertLogs(jobs.log, "WARNING"):
            job, kept = self.carried_on(listed(20, "2024-01-02 03:04:06"))
        self.assertFalse(kept)
        self.assertFalse((self.dest / ("b.mkv" + STATUS)).exists())
        self.assertEqual(job.done_bytes, 0)

    def test_another_size_starts_again_with_the_new_total(self):
        with self.assertLogs(jobs.log, "WARNING"):
            job, kept = self.carried_on(listed(30), total_bytes=20)
        self.assertFalse(kept)
        self.assertEqual(job.total_bytes, 30)

    def test_without_a_time_the_size_decides(self):
        job = self.stopped_half_way()
        job.contents_path.write_text("-rw-r--r--  1/1  20 /data/b.mkv\n")
        self.again(job)
        self.answer(job, listed(20))
        self.assertEqual((self.dest / "b.mkv").read_bytes(), b"x" * 10)

    def test_a_server_that_doesnt_answer_costs_nothing(self):
        job = self.stopped_half_way()
        self.again(job)
        with self.assertLogs(jobs.log, "WARNING"):
            self.answer(job, "", code=1)
        self.assertIs(job.phase, Phase.FAILED)
        self.assertEqual((self.dest / "b.mkv").read_bytes(), b"x" * 10)
        self.assertEqual(lftp.parse_states([job.contents_path.read_text()], "/data/b.mkv"),
                         {"": (20, "2024-01-02 03:04:05")})

    def test_only_the_changed_file_of_a_folder_starts_again(self):
        job = self.start(name="Show", remote_path="/data/Show", is_dir=True)
        both = listed(20, path="/data/Show/a") + listed(20, path="/data/Show/b")
        job.contents_path.write_text(both)
        for name in "ab":
            (self.dest / "Show" / name).write_bytes(b"x" * 10)
            (self.dest / "Show" / (name + STATUS)).write_text(HALF)
        self.lftp_fails()
        self.again(job)
        with self.assertLogs(jobs.log, "WARNING"):
            self.answer(job, listed(20, path="/data/Show/a")
                        + listed(20, "2025-01-01 00:00:00", "/data/Show/b"))
        self.assertEqual(sorted(os.listdir(self.dest / "Show")), ["a", "a" + STATUS])

    def test_listings_are_in_one_time_zone_and_the_script_has_no_secret_more(self):
        self.start()
        self.assertEqual(self.popen.call_args.kwargs["env"]["TZ"], "UTC0")
        self.assertNotIn("hunter2", str(self.popen.call_args.kwargs["env"]))


class StaleStateTest(EngineTestCase):
    """Findings 2 and 5: no status that doesn't describe the data beside it."""

    def test_a_deleted_partial_takes_its_status_and_our_copy_along(self):
        job = self.stopped_half_way()
        jobs.protect_resume_state(job.staged_payload, job.resume_dir)
        copy = job.resume_dir / ("b.mkv" + STATUS)
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_text(HALF)
        (self.dest / "b.mkv").unlink()
        self.again(job)
        self.assertFalse(copy.exists())
        self.assertFalse((self.dest / ("b.mkv" + STATUS)).exists())

    def test_a_copy_that_doesnt_fit_the_data_is_never_put_back(self):
        folder = temp_dir(self)
        payload, copies = folder / "b.mkv", folder / "copies"
        payload.write_bytes(b"x" * 5)                       # shorter than the copy says
        copies.mkdir()
        (copies / ("b.mkv" + STATUS)).write_text(HALF)
        self.assertEqual(jobs.repair_resume_state(payload, copies), 0)
        self.assertFalse((folder / ("b.mkv" + STATUS)).exists())

    def test_where_holes_cant_be_ruled_out_it_starts_again(self):
        for tells, kept in ((True, True), (False, False)):
            with self.subTest(tells=tells), \
                    mock.patch.object(jobs, "_tells_holes", return_value=tells):
                job = self.stopped_half_way(status=None, total_bytes=20)
                self.again(job)
                self.answer(job, listed(20))
                self.assertEqual((self.dest / job.local_name).read_bytes() == b"x" * 10, kept)
                self.lftp_fails()
                self.manager.remove(job.id)
                for name in os.listdir(self.dest):
                    (self.dest / name).unlink()

    def test_a_drive_that_has_no_seek_hole(self):
        folder = temp_dir(self)
        with mock.patch.object(os, "lseek", side_effect=OSError(errno.EINVAL, "no")):
            self.assertFalse(jobs._tells_holes(folder))
        with mock.patch.object(os, "lseek", return_value=1 << 20):   # "all data"
            self.assertFalse(jobs._tells_holes(folder))
        self.assertEqual(os.listdir(folder), [])


class UploadOwnershipTest(UploadTestCase):
    """Findings 1 and 4, uploads."""

    def test_only_a_whole_line_lftp_printed_is_the_mark(self):
        mark = lftp.UPLOAD_STARTED_MARK.encode()
        for line in (b"put: /src/" + mark + b" ab: failed", b" " + mark, mark + b" ab x",
                     b"ftptus-upload: sending", mark + b" AB"):
            with self.subTest(line=line):
                self.assertIsNone(lftp.started_mark([line + b"\n"]))
        self.assertEqual(lftp.started_mark([mark + b" 0a\n", mark + b" ab12\n"]), "ab12")

    def test_a_name_with_the_mark_in_it_proves_nothing(self):
        path = self.src / lftp.UPLOAD_STARTED_MARK
        path.write_bytes(b"x")
        job = self.add(path, f"/up/{path.name}")
        self.run_job(job)
        self.lftp_says(job, f"put: {path}: Access failed", code=None)
        self.assertEqual(self.manager.upload_mode(job), "new")

    def test_a_changed_source_starts_again(self):
        job = self.add()
        self.run_job(job)
        self.lftp_says(job, self.mark(job), code=None)
        self.assertEqual(self.manager.upload_mode(job), "continue")
        st = self.file.stat()
        self.file.write_bytes(b"g" * 5000)                   # the same size
        os.utime(self.file, ns=(st.st_atime_ns, st.st_mtime_ns + 1))
        self.assertEqual(self.manager.upload_mode(job), "restart")

    def test_a_changed_file_in_a_folder_starts_again(self):
        job = self.add(self.folder, "/up/Show", True)
        self.run_job(job)
        self.lftp_says(job, self.mark(job), code=None)
        self.assertEqual(self.manager.upload_mode(job), "continue")
        self.stop_lftp()
        self.manager.pause(job.id)
        (self.folder / "s1" / "e1.mkv").write_bytes(b"other")
        self.manager.enqueue_again(job.id)
        settle(self.manager, job)
        self.assertEqual(self.manager.upload_mode(job), "restart")

    def test_an_interrupted_restart_isnt_continued(self):
        job = self.add()
        self.run_job(job)
        self.lftp_says(job, self.mark(job), f"{lftp.UPLOAD_STARTED_MARK} 0", code=None)
        self.assertEqual(self.manager.upload_mode(job), "restart")

    def test_the_error_is_still_told_when_the_server_couldnt_be_asked(self):
        job = self.add()
        self.run_job(job)
        with self.assertLogs(jobs.log, "WARNING"):
            self.lftp_says(job, "rm: Access failed: 550 Permission denied", code=1)
        self.assertIn("Permission denied", job.error)


class MoveTest(unittest.TestCase):
    """Findings 6, 7 and 9, and names a drive refuses."""

    def setUp(self):
        self.tmp = temp_dir(self)
        self.dest = self.tmp / "dest"
        self.dest.mkdir()
        self.src = self.tmp / "staging" / "b.mkv"
        self.src.parent.mkdir()
        self.src.write_bytes(b"new")

    def move(self, src: Path | None = None, same: bool = False, **kw) -> tuple[bool, str]:
        src = src or self.src
        with mock.patch.object(jobs, "same_filesystem", return_value=same):
            return jobs.move_payload(src, self.dest / src.name, lambda n: None, lambda: False,
                                     casefold=False, tag="0123456789ab", **kw)

    def test_a_persons_part_file_is_left_alone(self):
        (self.dest / "b.mkv.part").write_bytes(b"the person's own")
        self.assertEqual(self.move(), (True, "b.mkv"))
        self.assertEqual((self.dest / "b.mkv.part").read_bytes(), b"the person's own")

    def test_its_own_leftover_is_replaced(self):
        (self.dest / ".ftptus-0123456789ab.part").write_bytes(b"half")
        self.assertEqual(self.move(), (True, "b.mkv"))
        self.assertEqual(os.listdir(self.dest), ["b.mkv"])

    def test_the_longest_name_can_be_moved(self):
        src = self.src.with_name("n" * 251 + ".mkv")
        self.src.rename(src)
        self.assertEqual(self.move(src), (True, src.name))

    def test_one_drive_that_wont_link_or_rename_across_is_copied_to(self):
        folder = self.tmp / "staging" / "Show"
        folder.mkdir()
        (folder / "e1").write_bytes(b"one")
        exdev = OSError(errno.EXDEV, "Invalid cross-device link")
        with mock.patch.object(jobs, "_place_file_by_link", side_effect=exdev), \
                mock.patch.object(os, "rename", side_effect=exdev):
            self.assertEqual(self.move(same=True), (True, "b.mkv"))
            self.assertEqual(self.move(folder, same=True), (True, "Show"))
        self.assertEqual((self.dest / "b.mkv").read_bytes(), b"new")
        self.assertEqual((self.dest / "Show" / "e1").read_bytes(), b"one")
        self.assertFalse(self.src.exists())

    def refusing(self):
        """The drive refuses what a drive formatted for Windows does."""
        real_open, real_mkdir = os.open, os.mkdir

        def check(name):
            if re.search(r'[\\:*?"<>|]|[ .]$', os.path.basename(os.fspath(name))):
                raise OSError(errno.EINVAL, "Invalid argument")

        def fake_open(name, flags, *a, **kw):
            if flags & os.O_CREAT:
                check(name)
            return real_open(name, flags, *a, **kw)

        def fake_mkdir(name, *a, **kw):
            check(name)
            return real_mkdir(name, *a, **kw)

        return mock.patch.multiple(os, open=fake_open, mkdir=fake_mkdir)

    def test_names_the_drive_refuses_are_changed_and_told(self):
        folder = self.tmp / "staging" / "Show: 1"
        folder.mkdir()
        (folder / "What?.mkv").write_bytes(b"what")
        (folder / "What_.mkv").write_bytes(b"other")
        renamed: list[tuple[str, str]] = []
        with self.refusing():
            self.assertEqual(self.move(folder, renamed=renamed), (True, "Show_ 1"))
        self.assertEqual(sorted(p.read_bytes() for p in (self.dest / "Show_ 1").iterdir()),
                         [b"other", b"what"])                # both, whatever the order
        self.assertIn("can't store", jobs.moved_names_note([("What?.mkv", "What_.mkv")]))

    def test_a_drive_that_takes_them_keeps_the_names(self):
        src = self.src.with_name("What?.mkv")
        self.src.rename(src)
        self.assertEqual(self.move(src), (True, "What?.mkv"))
        self.assertEqual(os.listdir(self.dest), ["What?.mkv"])


class UnreadQueueTest(unittest.TestCase):
    """Finding 8: what an unreadable entry left is never pruned."""

    def setUp(self):
        self.tmp = temp_dir(self)
        for name in ("QUEUE_FILE", "LOG_DIR", "RESUME_DIR", "LEGACY_SCRIPT_DIR"):
            self.enterContext(mock.patch.object(jobs, name, self.tmp / name.lower()))
        self.enterContext(mock.patch.object(jobs, "missing_drive", return_value=""))
        self.staging = self.tmp / "staging"
        self.data = self.staging / "0123456789ab" / "film.mkv"
        self.data.parent.mkdir(parents=True, mode=0o700)
        self.data.write_bytes(b"x" * 10)
        old = time.time() - 90 * 86400
        for path in (self.data, self.data.parent):
            os.utime(path, (old, old))

    def load(self, text: str) -> JobManager:
        jobs.QUEUE_FILE.write_text(text, encoding="utf-8")
        manager = JobManager(Settings(staging_dir=str(self.staging)))
        manager._timer.stop()
        self.addCleanup(manager.shutdown)
        with self.assertLogs(jobs.log, "WARNING"):
            manager.load()
        manager._housekeeping()
        return manager

    def test_kept_and_still_kept_after_the_next_save(self):
        for entry in ({"id": "0123456789ab", "name": "film.mkv", "protocol": "gopher",
                       "remote_path": "/f", "is_dir": False, "destination": "/srv"},
                      {"name": 5}, "nonsense"):
            with self.subTest(entry=entry):
                manager = self.load(json.dumps({"version": 1, "jobs": [entry]}))
                self.assertTrue(self.data.exists())
                self.assertIn("0123456789ab", json.loads(manager._queue_text())["unread"])

    def test_a_queue_that_cant_be_read_at_all(self):
        self.load("{ not json")
        self.assertTrue(self.data.exists())


class ScriptWriteTest(EngineTestCase):
    """Finding 10: a long script never holds up the window."""

    def test_a_script_lftp_doesnt_read_yet(self):
        gate, wrote = threading.Event(), threading.Event()
        stdin = self.popen.return_value.stdin
        stdin.__enter__ = lambda s: s
        stdin.__exit__ = lambda s, *a: wrote.set()
        stdin.write.side_effect = lambda data: gate.wait(5)
        self.addCleanup(gate.set)
        job = self.start()
        began = time.monotonic()
        with mock.patch.object(jobs, "SCRIPT_AT_ONCE", 10):
            self.manager._launch(job, b"x" * 100, "shown", "download")
        self.assertLess(time.monotonic() - began, 1.0)
        gate.set()
        self.assertTrue(wrote.wait(5))                       # written whole, then closed

    def test_lftp_gone_meanwhile_is_no_error_here(self):
        read, write = os.pipe()
        os.close(read)
        jobs._write_script(os.fdopen(write, "wb"), b"secret " * 100_000)
        for thread in threading.enumerate():
            if thread.name == "lftp-script":
                thread.join(5)
                self.assertFalse(thread.is_alive())


class SizingTest(EngineTestCase):
    A, B = server_key("sftp", "a.example", 22, "u"), server_key("sftp", "b.example", 22, "u")

    def sizing(self, key: tuple) -> Job:
        job = Job(name="Backup", remote_path="/Backup", is_dir=True, destination=str(self.dest),
                  protocol=key[0], host=key[1], port=key[2], user=key[3])
        job.phase = Phase.SIZING
        self.manager.jobs.append(job)
        self.manager._pending_size.setdefault("/Backup", []).append(job.id)
        return job

    def test_another_servers_size_is_not_taken(self):
        a, b = self.sizing(self.A), self.sizing(self.B)
        self.manager.on_size_ready("/Backup", 5_000_000, self.B)
        self.assertEqual((a.phase, a.total_bytes), (Phase.SIZING, 0))
        self.assertEqual((b.phase, b.total_bytes), (Phase.QUEUED, 5_000_000))
        self.manager.on_size_failed("/Backup", "no", self.B)
        self.assertIs(a.phase, Phase.SIZING)
        self.manager.on_size_failed("/Backup", "no", self.A)
        self.assertIs(a.phase, Phase.QUEUED)

    def test_a_connection_that_went_away(self):
        a, b = self.sizing(self.A), self.sizing(self.B)
        self.manager.abandon_sizing(self.A)
        self.assertEqual((a.phase, b.phase), (Phase.QUEUED, Phase.SIZING))
        self.manager.on_size_ready("/Backup", 7)             # without a key, as before
        self.assertEqual((a.total_bytes, b.total_bytes), (0, 7))


class NotAnsweringTest(UploadTestCase):
    def test_a_transfer_waits_for_a_share_that_isnt_answering(self):
        job = self.add()
        with mock.patch.object(jobs, "not_answering", return_value="nas"):
            self.manager._start_due()
            self.assertEqual(job.waiting_reason, "Waiting for nas to answer")
        with mock.patch.object(self.manager, "_measure_upload") as measure:
            self.manager._start_due()
        measure.assert_called_once_with(job)                 # as it is there now

    def test_the_words_for_it(self):
        with mock.patch("ftptus.places.not_answering", return_value="nas"):
            for said in (messages.friendly_error("x", "/mnt/nas"),
                         messages.friendly_upload_error("x", "/mnt/nas/f")):
                self.assertEqual(said[0], "nas isn't answering")
                self.assertIn("connected", said[1])


class FingerprintTest(unittest.TestCase):
    def test_a_line_break_at_the_end_doesnt_pass(self):
        good = ":".join(["AB"] * 20)
        self.assertTrue(lftp._FINGERPRINT.fullmatch(good))
        # Refused by this check, not only by quote() after it.
        with mock.patch.object(lftp, "quote", side_effect=AssertionError("got past it")), \
                self.assertRaises(lftp.ScriptError):
            lftp._pin_line(good + "\n")


if __name__ == "__main__":
    unittest.main()
