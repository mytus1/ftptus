"""Download queue: persistence, job paths and local names, the staging ->
destination move, move cancellation, resume-state protection, staging-folder
checks, how lftp is started, and the app's own files (queue, logs, settings).

Everything happens inside temporary directories.  Filesystem identity and the
staging decision are faked, and lftp is never run: subprocess.Popen is a mock.
Remote names are untrusted, so a good part of this checks that hostile names
and planted symbolic links never make the app write outside its folders.
"""
from __future__ import annotations

import json
import os
import re
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication

from ftptus import config, jobs, lftp, paths, progress
from ftptus.config import Settings
from ftptus.jobs import (
    Job,
    JobManager,
    MoveWorker,
    Phase,
    _move_tree,
    _tree_size,
    drop_resume_state,
    prepare_staging,
    protect_resume_state,
    repair_resume_state,
)
from ftptus.progress import file_done_bytes, tree_done_bytes
from tests.unit import takes_undecodable_names

APP = QCoreApplication.instance() or QCoreApplication([])

GiB = 1024 ** 3


def temp_dir(test: unittest.TestCase) -> Path:
    return Path(test.enterContext(tempfile.TemporaryDirectory()))


def mode_of(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


# ---- queue persistence -----------------------------------------------------
def sample_job(**overrides) -> Job:
    args = dict(name="Show S01", remote_path="/data/Show S01", is_dir=True,
                destination="/srv/test-drive/TV", total_bytes=42 * GiB)
    args.update(overrides)
    return Job(**args)


def json_round_trip(job: Job) -> Job:
    return Job.from_dict(json.loads(json.dumps(job.to_dict())))


class JobPersistenceTest(unittest.TestCase):
    def test_job_survives_a_json_round_trip_with_every_saved_field(self):
        job = sample_job(use_staging=True, staging_root="/srv/test-staging",
                         segments=8, parallel=3, error="was offline",
                         log_path="/srv/test-logs/x.log", local_name="Show (renamed)")
        job.done_bytes = 10 * GiB
        job.phase = Phase.DONE
        self.assertEqual(json_round_trip(job).to_dict(), job.to_dict())

    def test_local_name_is_saved(self):
        self.assertEqual(sample_job(local_name="Other").to_dict()["local_name"], "Other")

    def test_entry_from_an_older_version_gets_the_remote_folders_name(self):
        raw = sample_job().to_dict()
        del raw["local_name"]
        self.assertEqual(Job.from_dict(raw).local_name, "Show S01")

    def test_in_flight_job_comes_back_paused_not_downloading(self):
        for phase in (Phase.DOWNLOADING, Phase.MOVING, Phase.QUEUED, Phase.SIZING, Phase.PAUSED):
            with self.subTest(phase=phase):
                job = sample_job()
                job.phase = phase
                self.assertIs(json_round_trip(job).phase, Phase.PAUSED)

    def test_finished_failed_and_cancelled_jobs_keep_their_state(self):
        for phase in (Phase.DONE, Phase.FAILED, Phase.CANCELLED):
            with self.subTest(phase=phase):
                job = sample_job()
                job.phase = phase
                self.assertIs(json_round_trip(job).phase, phase)

    def test_runtime_only_figures_are_not_saved(self):
        job = sample_job()
        job.speed, job.eta, job.connections = 5e6, 30.0, 4
        job.waiting_reason = "Waiting for a drive"
        saved = job.to_dict()
        for key in ("speed", "eta", "connections", "move_total", "move_done", "waiting_reason"):
            with self.subTest(key=key):
                self.assertNotIn(key, saved)

    def test_entry_with_unknown_fields_or_phase_still_loads_paused(self):
        raw = sample_job().to_dict()
        raw["phase"] = "Teleporting"
        raw["added_by_a_newer_version"] = True
        self.assertIs(Job.from_dict(raw).phase, Phase.PAUSED)

    def test_an_id_that_could_name_a_path_is_replaced(self):
        for bad in ("../../x", "a/b", "", 7):
            with self.subTest(bad=bad):
                raw = sample_job().to_dict()
                raw["id"] = bad
                job = Job.from_dict(raw)
                self.assertRegex(job.id, r"^[0-9a-f]{12}$")


class QueueFileTest(unittest.TestCase):
    """JobManager.save() / load() through a queue file in a temporary folder."""

    def setUp(self):
        self.tmp = temp_dir(self)
        self.queue_file = self.tmp / "state" / "queue.json"
        self.queue_file.parent.mkdir()
        self.enterContext(mock.patch.object(jobs, "QUEUE_FILE", self.queue_file))
        self.enterContext(mock.patch.object(jobs, "LOG_DIR", self.tmp / "logs"))
        self.enterContext(mock.patch.object(jobs, "RESUME_DIR", self.tmp / "resume"))
        self.dest = self.tmp / "dest"
        self.dest.mkdir()
        self.running = Job(name="film.mkv", remote_path="/r/film.mkv", is_dir=False,
                           destination=str(self.dest), total_bytes=10_000)
        self.running.phase = Phase.DOWNLOADING
        self.done = Job(name="old.mkv", remote_path="/r/old.mkv", is_dir=False,
                        destination=str(self.dest), total_bytes=500)
        self.done.phase = Phase.DONE
        self.done.done_bytes = 500

    def manager(self) -> JobManager:
        manager = JobManager(Settings())
        self.addCleanup(manager.shutdown)
        return manager

    def save_and_reload(self) -> JobManager:
        first = self.manager()
        first.jobs = [self.running, self.done]
        first.save()
        revived = self.manager()
        revived.load()
        return revived

    def test_saved_queue_comes_back_in_order_with_in_flight_jobs_paused(self):
        revived = self.save_and_reload()
        self.assertEqual([j.id for j in revived.jobs], [self.running.id, self.done.id])
        self.assertEqual([j.phase for j in revived.jobs], [Phase.PAUSED, Phase.DONE])

    def test_loading_recovers_progress_already_on_disk(self):
        payload = self.dest / "film.mkv"
        payload.write_bytes(b"x" * 5000)
        self.running.done_bytes = 1            # stale figure in the file
        revived = self.save_and_reload()
        self.assertEqual(revived.jobs[0].done_bytes, file_done_bytes(payload))
        self.assertEqual(revived.jobs[1].done_bytes, 500)

    def test_slow_recovery_never_blocks_resume_of_another_download(self):
        second = Job(name="other", remote_path="/other", is_dir=False,
                     destination=str(self.dest))
        (self.dest / "other").write_bytes(b"data")
        first = self.manager()
        first.jobs = [self.running, second, self.done]
        first.save()
        revived = self.manager()
        revived._timer.stop()
        blocked, release = threading.Event(), threading.Event()
        real = jobs.scan_payload

        def delayed(path):
            if path.name == self.running.name:
                blocked.set()
                release.wait(3)
            return real(path)

        with mock.patch.object(jobs, "scan_payload", side_effect=delayed):
            try:
                revived.load(background=True)
                self.assertTrue(blocked.wait(1))
                revived.resume_all()
                deadline = time.monotonic() + 1
                while second.id in revived._restoring and time.monotonic() < deadline:
                    APP.processEvents()
                    time.sleep(.005)
                with mock.patch.object(revived, "_start") as start:
                    revived._start_due()
                    start.assert_called_once_with(revived.jobs[1])
                self.assertEqual(revived.jobs[0].waiting_reason, "Checking saved progress…")
                self.assertEqual(revived.jobs[1].done_bytes, 4)
                self.assertEqual(revived.jobs[2].done_bytes, 500)
                revived.remove(self.running.id)
            finally:
                release.set()

    def test_old_progress_cannot_change_a_reloaded_or_closed_queue(self):
        first = self.manager()
        first.jobs = [self.running]
        first.save()
        manager = self.manager()
        with mock.patch.object(jobs._Recovery, "start"):
            manager.load(background=True)
            old = manager._recovery
            manager.load(background=True)
            current = manager._recovery
            manager._recovered(old, self.running.id, 1)
            self.assertTrue(old.stopped.is_set())
            self.assertEqual(manager.jobs[0].done_bytes, 0)
            manager._recovered(current, self.running.id, 2**34)
            self.assertEqual(manager.jobs[0].done_bytes, 2**34)
            manager.shutdown()
            manager._recovered(current, self.running.id, 4)
            self.assertEqual(manager.jobs[0].done_bytes, 2**34)

    def test_unreadable_queue_file_leaves_the_queue_empty(self):
        for text in ("{not json", "[1, 2]", '{"jobs": [3]}', '{"jobs": [{"name": "x"}]}'):
            with self.subTest(text=text):
                self.queue_file.write_text(text, encoding="utf-8")
                manager = self.manager()
                with self.assertLogs(jobs.log, "WARNING"):
                    manager.load()
                self.assertEqual(manager.jobs, [])

    def test_queue_file_is_private_even_with_a_permissive_umask(self):
        old = os.umask(0)
        try:
            self.save_and_reload()
        finally:
            os.umask(old)
        self.assertEqual(mode_of(self.queue_file), 0o600)

    def test_saving_leaves_no_temporary_files_and_uses_a_unique_name_each_time(self):
        manager = self.manager()
        manager.jobs = [self.running]
        with mock.patch.object(paths.tempfile, "mkstemp", wraps=paths.tempfile.mkstemp) as mkstemp:
            manager.save()
            manager.save()
        temps = [call.kwargs.get("dir") for call in mkstemp.call_args_list]
        self.assertEqual(temps, [self.queue_file.parent] * 2)
        self.assertEqual(sorted(p.name for p in self.queue_file.parent.iterdir()), ["queue.json"])

    def test_a_failed_save_is_logged_and_keeps_the_old_queue(self):
        manager = self.manager()
        manager.jobs = [self.running]
        manager.save()
        before = self.queue_file.read_text(encoding="utf-8")
        manager.jobs = []
        with mock.patch.object(paths.os, "fsync", side_effect=OSError("disk full")), \
                self.assertLogs(jobs.log, "WARNING"):
            manager.save()
        self.assertEqual(self.queue_file.read_text(encoding="utf-8"), before)
        self.assertEqual(sorted(p.name for p in self.queue_file.parent.iterdir()), ["queue.json"])


# ---- where a job writes ------------------------------------------------------
class JobPathsTest(unittest.TestCase):
    def staged_job(self, remote_path: str = "/data/a/x", **kw) -> Job:
        return Job(name="x", remote_path=remote_path, is_dir=True,
                   destination="/srv/test-drive", use_staging=True,
                   staging_root="/srv/test-staging", **kw)

    def test_staged_job_writes_into_its_own_folder_under_the_staging_root(self):
        job = self.staged_job()
        self.assertEqual(job.work_dir, Path("/srv/test-staging") / job.id)

    def test_staged_payload_is_named_after_the_remote_folder(self):
        job = self.staged_job()
        self.assertEqual(job.staged_payload, job.work_dir / "x")

    def test_trailing_slash_on_the_remote_folder_is_ignored(self):
        self.assertEqual(self.staged_job("/data/a/x/").staged_payload.name, "x")

    def test_final_payload_lands_on_the_destination(self):
        self.assertEqual(self.staged_job().final_payload, Path("/srv/test-drive/x"))

    def test_unstaged_job_downloads_straight_to_the_destination(self):
        job = Job(name="x", remote_path="/data/a/x", is_dir=True, destination="/srv/test-drive")
        self.assertEqual(job.work_dir, Path("/srv/test-drive"))
        self.assertEqual(job.staged_payload, job.final_payload)

    def test_an_explicit_local_name_is_used_for_both_payload_paths(self):
        job = self.staged_job(local_name="Renamed")
        self.assertEqual(job.staged_payload, job.work_dir / "Renamed")
        self.assertEqual(job.final_payload, Path("/srv/test-drive/Renamed"))

    def test_an_unsafe_name_never_becomes_a_path_outside_the_destination(self):
        for remote, local in (("/data/..", ""), ("/data/x", ".."), ("/data/x", "sub/.."),
                              ("/data/x", "a/b"), ("/", ""), ("/data/x", "a\nb")):
            with self.subTest(remote=remote, local=local):
                job = self.staged_job(remote, local_name=local)
                self.assertFalse(job.has_safe_local_name)
                for path, parent in ((job.staged_payload, job.work_dir),
                                     (job.final_payload, Path("/srv/test-drive"))):
                    self.assertEqual(path.parent, parent)
                    self.assertNotIn(path.name, ("..", "."))
                    self.assertNotIn("/", path.name)

    def test_backups_of_resume_state_live_in_the_apps_own_folder(self):
        job = self.staged_job()
        self.assertEqual(job.resume_dir, jobs.RESUME_DIR / job.id)


class AddJobTest(unittest.TestCase):
    def setUp(self):
        tmp = temp_dir(self)
        self.enterContext(mock.patch.object(jobs, "QUEUE_FILE", tmp / "queue.json"))
        self.enterContext(mock.patch.object(jobs, "needs_staging", return_value=False))
        self.manager = JobManager(Settings())
        self.addCleanup(self.manager.shutdown)
        self.finished: list[tuple[str, bool, str]] = []
        self.manager.job_finished.connect(lambda i, ok, m: self.finished.append((i, ok, m)))
        self.dest = str(tmp / "dest")

    def test_local_name_defaults_to_the_remote_name(self):
        job = self.manager.add("Film", "/data/Film.mkv", False, self.dest)
        self.assertEqual(job.local_name, "Film.mkv")
        self.assertIs(job.phase, Phase.QUEUED)

    def test_an_explicit_local_name_is_kept(self):
        job = self.manager.add("Film", "/data/Film.mkv", False, self.dest, local_name="Mine.mkv")
        self.assertEqual(job.local_name, "Mine.mkv")

    def test_unsafe_names_are_added_already_failed_with_a_plain_message(self):
        cases = [("/data/..", None), ("/data/x", ".."), ("/data/x", "sub/.."),
                 ("/data/Movie\n!cd;touch PWNED\n.mkv", None), ("/data/x", "a\x1b[2Jb")]
        for remote, local in cases:
            with self.subTest(remote=remote, local=local), \
                    self.assertLogs(jobs.log, "WARNING") as logs:
                job = self.manager.add("x", remote, False, self.dest, local_name=local)
                self.assertIs(job.phase, Phase.FAILED)
                self.assertEqual(job.error, jobs.UNSAFE_NAME)
                self.assertIn((job.id, False, jobs.UNSAFE_NAME), self.finished)
                # Names are logged with repr(), so escape sequences stay inert.
                self.assertFalse(any("\n!cd" in line or "\x1b" in line for line in logs.output))

    def test_a_refused_job_is_never_sized_on_the_server(self):
        with self.assertLogs(jobs.log, "WARNING"):
            job = self.manager.add("x", "/data/..", True, self.dest)
        backend = mock.Mock()
        self.manager.request_size(job, backend)
        backend.recursive_size.assert_not_called()
        self.assertIs(job.phase, Phase.FAILED)


# ---- the move phase ------------------------------------------------------------
class MoveTestCase(unittest.TestCase):
    """A staged payload ready to move.  `same_filesystem` is patched to False,
    as for a move onto an NTFS drive, so the real chunked copy runs; the chunk
    size is shrunk so a small file still takes several chunks."""

    CHUNK = 64 * 1024

    def setUp(self):
        tmp = temp_dir(self)
        self.tmp = tmp
        self.staging = tmp / "staging"
        self.destination = tmp / "destination"
        self.staging.mkdir()
        self.destination.mkdir()
        self.same_fs = self.enterContext(
            mock.patch.object(jobs, "same_filesystem", return_value=False))
        self.enterContext(mock.patch.object(jobs, "MOVE_CHUNK", self.CHUNK))

        self.payload = self.staging / "Payload Folder [test]"
        (self.payload / "nested").mkdir(parents=True)
        self.big = os.urandom(5 * self.CHUNK + 123)
        (self.payload / "big.bin").write_bytes(self.big)
        (self.payload / "nested" / "small.txt").write_text("hello server\n", encoding="utf-8")
        self.expected = _tree_size(self.payload)
        self.landed = self.destination / self.payload.name
        self.reports: list[int] = []

        # Something a planted link might point at.
        self.outside = tmp / "outside"
        self.outside.mkdir()
        self.secret = self.outside / "secret.txt"
        self.secret.write_text("keep me\n", encoding="utf-8")

    def move(self, is_cancelled=lambda: False) -> bool:
        return _move_tree(self.payload, self.landed, self.reports.append, is_cancelled)

    def part_files(self) -> list[Path]:
        return list(self.destination.rglob("*.part"))


class MoveAcrossFilesystemsTest(MoveTestCase):
    def test_move_says_it_finished(self):
        self.assertTrue(self.move())

    def test_payload_arrives_with_its_nested_files_intact(self):
        self.move()
        self.assertEqual((self.landed / "big.bin").read_bytes(), self.big)
        self.assertEqual((self.landed / "nested" / "small.txt").read_text(encoding="utf-8"),
                         "hello server\n")

    def test_byte_count_at_the_destination_matches_the_source(self):
        self.move()
        self.assertEqual(_tree_size(self.landed), self.expected)

    def test_progress_is_reported_in_chunks_that_add_up_to_the_total(self):
        self.move()
        self.assertGreater(len(self.reports), 1)
        self.assertLessEqual(max(self.reports), self.CHUNK)
        self.assertEqual(sum(self.reports), self.expected)

    def test_staging_copy_is_removed(self):
        self.move()
        self.assertFalse(self.payload.exists())

    def test_no_partial_files_are_left_at_the_destination(self):
        self.move()
        self.assertEqual(self.part_files(), [])

    def test_file_times_are_kept(self):
        when = time.time() - 86400 * 30
        os.utime(self.payload / "big.bin", (when, when))
        self.move()
        self.assertAlmostEqual((self.landed / "big.bin").stat().st_mtime, when, delta=1)


def _case_sensitive(folder: Path) -> bool:
    probe = folder / "Case-Probe"
    probe.write_bytes(b"")
    try:
        return not (folder / "case-probe").exists()
    finally:
        probe.unlink()


class MoveToADriveThatIgnoresCaseTest(MoveTestCase):
    """A drive that ignores case (exFAT, FAT, NTFS; a Mac's): "EP.mkv" finds
    "ep.mkv".  Neither may be taken for the other: not as an earlier
    attempt's copy (which would delete the staged file), and a folder isn't
    merged into one whose name differs in capitals."""

    def move_casefold(self) -> tuple[bool, str, list]:
        renamed: list = []
        done, name = jobs.move_payload(self.payload, self.landed, self.reports.append,
                                       lambda: False, True, renamed)
        return done, name, renamed

    def same_time(self, *paths: Path) -> None:
        when = time.time() - 3600
        for path in paths:
            os.utime(path, (when, when))

    def test_a_file_differing_in_capitals_is_never_taken_for_ours(self):
        # The person's own "ep.mkv" is there already, the same size and time
        # as the staged "EP.mkv": it used to count as "already moved", and
        # the staged file was deleted.
        (self.landed).mkdir()
        theirs, mine = b"their own file!", b"the downloaded"
        mine += b"!" * (len(theirs) - len(mine))
        (self.landed / "ep.mkv").write_bytes(theirs)
        (self.payload / "EP.mkv").write_bytes(mine)
        self.same_time(self.landed / "ep.mkv", self.payload / "EP.mkv")
        done, _name, renamed = self.move_casefold()
        self.assertTrue(done)
        self.assertEqual((self.landed / "ep.mkv").read_bytes(), theirs)
        self.assertEqual((self.landed / "EP (2).mkv").read_bytes(), mine)
        self.assertEqual(renamed, [("EP.mkv", "EP (2).mkv")])

    def test_an_exact_earlier_copy_is_still_recognised(self):
        # A move stopped after copying, before deleting the staged file.
        (self.landed / "nested").mkdir(parents=True)
        (self.landed / "big.bin").write_bytes(self.big)
        self.same_time(self.landed / "big.bin", self.payload / "big.bin")
        done, _name, renamed = self.move_casefold()
        self.assertTrue(done)
        self.assertFalse((self.landed / "big (2).bin").exists())
        self.assertEqual(renamed, [])

    def test_a_folder_differing_in_capitals_is_not_merged(self):
        (self.landed / "NESTED").mkdir(parents=True)
        (self.landed / "NESTED" / "small.txt").write_text("theirs\n", encoding="utf-8")
        done, _name, renamed = self.move_casefold()
        self.assertTrue(done)
        self.assertEqual((self.landed / "NESTED" / "small.txt").read_text(encoding="utf-8"),
                         "theirs\n")
        self.assertEqual((self.landed / "nested (2)" / "small.txt").read_text(encoding="utf-8"),
                         "hello server\n")
        self.assertEqual(renamed, [("nested", "nested (2)")])

    def test_siblings_differing_in_capitals_both_arrive(self):
        if not _case_sensitive(self.staging):
            self.skipTest("this computer's temporary folder ignores case (a Mac's)")
        a, b = b"lower-case one!", b"UPPER-CASE ONE!"
        (self.payload / "ep.mkv").write_bytes(a)
        (self.payload / "EP.mkv").write_bytes(b)
        self.same_time(self.payload / "ep.mkv", self.payload / "EP.mkv")
        self.same_fs.return_value = False
        # The destination is case-sensitive here too: casefold=True makes the
        # move compare names as an exFAT drive would.
        done, _name, renamed = self.move_casefold()
        self.assertTrue(done)
        got = {f.name: f.read_bytes() for f in self.landed.iterdir() if f.suffix == ".mkv"}
        self.assertEqual(sorted(got.values()), sorted([a, b]))
        self.assertEqual(len(renamed), 1)

    def test_the_note_names_them(self):
        self.assertEqual(jobs.moved_names_note([("EP.mkv", "EP (2).mkv")]),
                         "Saved as \u201cEP (2).mkv\u201d: this drive doesn't tell capitals "
                         "apart, and \u201cEP.mkv\u201d would have taken the place of a name "
                         "beside it.")
        note = jobs.moved_names_note([(f"a{i}\x1b", f"a{i} (2)") for i in range(5)])
        self.assertTrue(note.startswith("5 items inside were saved under new names"), note)
        self.assertIn("and 2 more", note)
        self.assertNotIn("\x1b", note)


class MoveIsDurableBeforeTheSourceGoesTest(MoveTestCase):
    """The staged copy is deleted only once the destination copy is on disk."""

    def test_each_file_is_fsynced_and_its_folder_synced_before_the_source_is_removed(self):
        events: list[str] = []
        real_fsync, real_unlink = os.fsync, Path.unlink

        def fsync(fd):
            events.append("fsync")
            return real_fsync(fd)

        def unlink(path, missing_ok=False):
            if path.name == "big.bin":
                events.append("unlink-source")
            return real_unlink(path, missing_ok=missing_ok)

        with mock.patch.object(jobs.os, "fsync", side_effect=fsync), \
                mock.patch.object(jobs, "fsync_dir", side_effect=lambda p: events.append("fsync-dir")), \
                mock.patch.object(Path, "unlink", unlink):
            (self.payload / "nested" / "small.txt").unlink()
            self.assertTrue(self.move())
        self.assertEqual(events, ["fsync", "fsync-dir", "unlink-source"])

    def test_a_failed_fsync_keeps_the_staged_copy_and_leaves_no_partial_file(self):
        with mock.patch.object(jobs.os, "fsync", side_effect=OSError("I/O error")), \
                self.assertRaises(OSError):
            self.move()
        self.assertEqual((self.payload / "big.bin").read_bytes(), self.big)
        self.assertEqual(self.part_files(), [])

    def test_source_survives_if_the_folder_sync_fails(self):
        with mock.patch.object(jobs, "fsync_dir", side_effect=OSError("gone")), \
                self.assertRaises(OSError):
            self.move()
        self.assertTrue(any((self.payload).rglob("*.bin")))


class MoveNeverFollowsLinksTest(MoveTestCase):
    def test_a_link_to_a_file_outside_is_not_copied(self):
        (self.payload / "linked.txt").symlink_to(self.secret)
        with self.assertLogs(jobs.log, "WARNING"):
            self.assertTrue(self.move())
        self.assertFalse(os.path.lexists(self.landed / "linked.txt"))
        self.assertEqual(self.secret.read_text(encoding="utf-8"), "keep me\n")

    def test_a_link_to_a_folder_outside_is_not_entered(self):
        (self.payload / "linked-dir").symlink_to(self.outside, target_is_directory=True)
        with self.assertLogs(jobs.log, "WARNING"):
            self.assertTrue(self.move())
        self.assertFalse(os.path.lexists(self.landed / "linked-dir"))
        self.assertTrue(self.secret.exists())

    def test_links_are_cleared_from_staging_so_nothing_is_left_behind(self):
        (self.payload / "linked.txt").symlink_to(self.secret)
        with self.assertLogs(jobs.log, "WARNING"):
            self.move()
        self.assertFalse(os.path.lexists(self.payload))

    def test_same_filesystem_rename_carries_no_links_either(self):
        self.same_fs.return_value = True
        (self.payload / "linked.txt").symlink_to(self.secret)
        with self.assertLogs(jobs.log, "WARNING"):
            self.assertTrue(self.move())
        self.assertTrue((self.landed / "big.bin").exists())
        self.assertFalse(os.path.lexists(self.landed / "linked.txt"))

    def test_a_staged_payload_that_is_itself_a_link_is_not_moved(self):
        link = self.staging / "link-payload"
        link.symlink_to(self.outside, target_is_directory=True)
        with self.assertLogs(jobs.log, "WARNING"):
            self.assertTrue(_move_tree(link, self.destination / "link-payload",
                                       self.reports.append, lambda: False))
        self.assertFalse(os.path.lexists(self.destination / "link-payload"))
        self.assertTrue(self.secret.exists())

    def test_a_link_already_at_the_destination_is_not_written_through(self):
        self.landed.symlink_to(self.outside, target_is_directory=True)
        with self.assertRaises(OSError):
            self.move()
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), ["secret.txt"])

    def test_a_planted_part_file_link_is_not_written_through(self):
        self.landed.mkdir()
        (self.landed / ".ftptus-0123456789ab.part").symlink_to(self.secret)
        with self.assertRaises(OSError):
            jobs.move_payload(self.payload, self.landed, self.reports.append, lambda: False,
                              tag="0123456789ab")
        self.assertEqual(self.secret.read_text(encoding="utf-8"), "keep me\n")


class MoveOnOneFilesystemTest(MoveTestCase):
    def test_same_filesystem_move_is_one_rename_reporting_the_full_size(self):
        self.same_fs.return_value = True
        self.assertTrue(self.move())
        self.assertEqual(self.reports, [self.expected])
        self.assertEqual((self.landed / "big.bin").read_bytes(), self.big)
        self.assertFalse(self.payload.exists())


class MoveCancelTest(MoveTestCase):
    def cancel_after_first_chunk(self) -> bool:
        return len(self.reports) >= 1

    def test_cancel_before_the_move_starts_moves_nothing(self):
        self.assertFalse(self.move(lambda: True))
        self.assertFalse(self.landed.exists())
        self.assertEqual(_tree_size(self.payload), self.expected)

    def test_cancel_part_way_through_a_file_says_it_did_not_finish(self):
        self.assertFalse(self.move(self.cancel_after_first_chunk))

    def test_cancel_part_way_through_a_file_leaves_nothing_half_written(self):
        self.move(self.cancel_after_first_chunk)
        self.assertEqual(self.part_files(), [])
        self.assertFalse((self.landed / "big.bin").exists())

    def test_cancel_keeps_the_source_so_a_retry_can_resume(self):
        self.move(self.cancel_after_first_chunk)
        self.assertEqual((self.payload / "big.bin").read_bytes(), self.big)
        self.assertEqual(_tree_size(self.payload), self.expected)

    def test_retry_after_a_cancel_completes_the_move(self):
        self.move(self.cancel_after_first_chunk)
        self.reports.clear()
        self.assertTrue(self.move())
        self.assertEqual(_tree_size(self.landed), self.expected)
        self.assertFalse(self.payload.exists())


class MoveWorkerTest(unittest.TestCase):
    """The move as its own job phase: MoveWorker.run(), called directly."""

    def setUp(self):
        tmp = temp_dir(self)
        dest = tmp / "dest"
        dest.mkdir()
        self.enterContext(mock.patch.object(jobs, "same_filesystem", return_value=False))
        self.enterContext(mock.patch.object(jobs, "MOVE_CHUNK", 4096))
        self.job = Job(name="Show", remote_path="/remote/Show", is_dir=True,
                       destination=str(dest), use_staging=True,
                       staging_root=str(tmp / "staging"))
        self.job.staged_payload.mkdir(parents=True)
        (self.job.staged_payload / "e1.mkv").write_bytes(b"e" * 10_000)
        self.total = _tree_size(self.job.staged_payload)

        self.worker = MoveWorker(self.job)
        self.progress: list[int] = []
        self.ok: list[str] = []
        self.errors: list[tuple[str, str]] = []
        self.worker.progressed.connect(lambda _id, n: self.progress.append(n))
        self.worker.finished_ok.connect(self.ok.append)
        self.worker.finished_error.connect(lambda i, m: self.errors.append((i, m)))

    def test_worker_moves_the_payload_and_reports_success(self):
        self.worker.run()
        self.assertEqual((self.ok, self.errors), ([self.job.id], []))
        self.assertEqual(_tree_size(self.job.final_payload), self.total)

    def test_worker_reports_running_totals_ending_at_the_payload_size(self):
        self.worker.run()
        self.assertEqual(self.progress, sorted(self.progress))
        self.assertEqual(self.progress[-1], self.total)

    def test_worker_removes_the_empty_per_job_staging_folder(self):
        self.worker.run()
        self.assertFalse(self.job.work_dir.exists())

    def test_worker_reports_a_cancel_as_an_error_not_a_success(self):
        self.worker.cancel()
        self.worker.run()
        self.assertEqual(self.ok, [])
        self.assertEqual(self.errors, [(self.job.id, "Cancelled during move.")])
        self.assertEqual(_tree_size(self.job.staged_payload), self.total)


# ---- lftp's resume state -------------------------------------------------------
GOOD = "size=785501075\n0.pos=1048576\n0.limit=392750537\n1.pos=393799113\n1.limit=785501075\n"
LATER = "size=785501075\n0.pos=2097152\n0.limit=392750537\n1.pos=394847689\n1.limit=785501075\n"
PLACEHOLDER = "size=-2\n0.pos=17268736\n"     # what lftp writes as it starts up
HALF_WRITTEN = GOOD.rsplit("1.limit", 1)[0]


def partial(path: Path, status: str = GOOD) -> None:
    """A partial download as long as lftp's status says (a hole, no data)."""
    with open(path, "wb") as fh:
        fh.truncate(max(int(n) for n in re.findall(r"pos=(\d+)", status)) + 4_000_000)


def sidecar(payload: Path, suffix: str = ".lftp-pget-status") -> Path:
    return payload.with_name(payload.name + suffix)


class ResumeStateFileTest(unittest.TestCase):
    """A single-file download and its pget status sidecar."""

    def setUp(self):
        tmp = temp_dir(self)
        (tmp / "dest").mkdir()
        self.payload = tmp / "dest" / "episode.mkv"
        partial(self.payload)
        self.status = sidecar(self.payload)
        self.backups = tmp / "app-cache" / "resume" / "job1"
        self.backup = self.backups / self.status.name
        self.status.write_text(GOOD, encoding="utf-8")

    def protect(self) -> None:
        protect_resume_state(self.payload, self.backups)

    def repair(self) -> int:
        return repair_resume_state(self.payload, self.backups)

    def protect_then_write(self, text: str) -> None:
        self.protect()
        self.status.write_text(text, encoding="utf-8")

    def test_good_resume_state_is_copied_into_the_apps_folder(self):
        self.protect()
        self.assertEqual(self.backup.read_text(encoding="utf-8"), GOOD)

    def test_nothing_is_written_next_to_the_downloaded_files(self):
        self.protect()
        self.assertEqual(sorted(p.name for p in self.payload.parent.iterdir()),
                         ["episode.mkv", "episode.mkv.lftp-pget-status"])

    def test_copies_are_private(self):
        self.protect()
        self.assertEqual(mode_of(self.backup), 0o600)
        self.assertEqual(mode_of(self.backups), 0o700)

    def test_placeholder_never_overwrites_the_copy(self):
        self.protect_then_write(PLACEHOLDER)
        self.protect()
        self.assertEqual(self.backup.read_text(encoding="utf-8"), GOOD)

    def test_newer_good_state_replaces_the_older_copy(self):
        self.protect_then_write(LATER)
        later = self.backup.stat().st_mtime_ns + 1_000_000_000
        os.utime(self.status, ns=(later, later))
        self.protect()
        self.assertEqual(self.backup.read_text(encoding="utf-8"), LATER)

    def test_repair_puts_the_good_state_back_over_the_placeholder(self):
        self.protect_then_write(PLACEHOLDER)
        self.assertEqual(self.repair(), 1)
        self.assertEqual(self.status.read_text(encoding="utf-8"), GOOD)

    def test_missing_state_is_restored(self):
        self.protect()
        self.status.unlink()
        self.assertEqual(self.repair(), 1)
        self.assertEqual(self.status.read_text(encoding="utf-8"), GOOD)

    def test_state_is_not_restored_once_the_download_itself_is_gone(self):
        self.protect()
        self.status.unlink()
        self.payload.unlink()
        self.assertEqual(self.repair(), 0)
        self.assertFalse(self.status.exists())

    def test_good_state_is_left_alone(self):
        self.protect()
        self.assertEqual(self.repair(), 0)
        self.assertEqual(self.status.read_text(encoding="utf-8"), GOOD)

    def test_half_written_state_counts_as_bad_and_is_repaired(self):
        self.protect_then_write(HALF_WRITTEN)
        self.assertEqual(self.repair(), 1)
        self.assertEqual(self.status.read_text(encoding="utf-8"), GOOD)

    def test_nothing_is_repaired_without_a_saved_copy(self):
        self.status.write_text(PLACEHOLDER, encoding="utf-8")
        self.assertEqual(self.repair(), 0)
        self.assertEqual(self.status.read_text(encoding="utf-8"), PLACEHOLDER)

    def test_finished_download_leaves_no_state_files_but_keeps_the_payload(self):
        self.protect()
        drop_resume_state(self.payload, self.backups)
        self.assertFalse(self.status.exists())
        self.assertFalse(self.backups.exists())
        self.assertTrue(self.payload.exists())

    def test_copies_left_beside_the_files_by_older_versions_are_cleaned_up(self):
        legacy = sidecar(self.payload, ".lftp-pget-status.good")
        legacy.write_text(GOOD, encoding="utf-8")
        drop_resume_state(self.payload, self.backups)
        self.assertFalse(legacy.exists())


class ResumeStateNeverFollowsLinksTest(unittest.TestCase):
    """Links a hostile server could plant in a download, aimed at a file the
    person cares about (standing in for ~/.bashrc)."""

    def setUp(self):
        tmp = temp_dir(self)
        self.victim = tmp / "home" / ".bashrc"
        self.victim.parent.mkdir()
        self.victim.write_text("# my shell setup\n", encoding="utf-8")
        self.outside = tmp / "elsewhere"
        self.outside.mkdir()
        self.dest = tmp / "dest"
        self.folder = self.dest / "Show S01"
        self.folder.mkdir(parents=True)
        self.episode = self.folder / "e1.mkv"
        self.episode.write_bytes(b"y" * 2048)
        self.backups = tmp / "app-cache" / "resume" / "job1"

    def victim_untouched(self) -> None:
        self.assertEqual(self.victim.read_text(encoding="utf-8"), "# my shell setup\n")

    def test_a_planted_legacy_backup_link_is_never_written_through(self):
        # What older versions were tricked by: x.lftp-pget-status.good -> ~/.bashrc
        sidecar(self.episode).write_text(GOOD, encoding="utf-8")
        sidecar(self.episode, ".lftp-pget-status.good").symlink_to(self.victim)
        protect_resume_state(self.folder, self.backups)
        sidecar(self.episode).write_text(PLACEHOLDER, encoding="utf-8")
        repair_resume_state(self.folder, self.backups)
        drop_resume_state(self.folder, self.backups)
        self.victim_untouched()

    def test_a_status_file_that_is_a_link_is_neither_read_nor_restored_through(self):
        good_elsewhere = self.outside / "good-status"
        good_elsewhere.write_text(GOOD, encoding="utf-8")
        sidecar(self.episode).symlink_to(good_elsewhere)
        protect_resume_state(self.folder, self.backups)
        self.assertFalse(self.backups.exists())          # not read through the link

        # Even with a real backup on hand, the link is not written through.
        self.backups.joinpath(self.folder.name).mkdir(parents=True)
        self.backups.joinpath(self.folder.name, sidecar(self.episode).name).write_text(
            GOOD, encoding="utf-8")
        sidecar(self.episode).unlink()
        sidecar(self.episode).symlink_to(self.victim)
        with self.assertNoLogs(jobs.log, "ERROR"):
            self.assertEqual(repair_resume_state(self.folder, self.backups), 0)
        self.victim_untouched()

    def test_a_linked_subfolder_is_not_searched_or_restored_into(self):
        (self.outside / "e9.mkv").write_bytes(b"z" * 10)
        sidecar(self.outside / "e9.mkv").write_text(GOOD, encoding="utf-8")
        (self.folder / "sub").symlink_to(self.outside, target_is_directory=True)
        protect_resume_state(self.folder, self.backups)
        self.assertFalse(self.backups.exists())

        # A backup whose path runs through the link is refused, not followed.
        saved = self.backups / self.folder.name / "sub" / "e9.mkv.lftp-pget-status"
        saved.parent.mkdir(parents=True)
        saved.write_text(GOOD, encoding="utf-8")
        sidecar(self.outside / "e9.mkv").write_text(PLACEHOLDER, encoding="utf-8")
        with self.assertLogs(jobs.log, "WARNING"):
            self.assertEqual(repair_resume_state(self.folder, self.backups), 0)
        self.assertEqual(sidecar(self.outside / "e9.mkv").read_text(encoding="utf-8"), PLACEHOLDER)

    def test_a_payload_folder_that_is_a_link_is_left_alone(self):
        sidecar(self.outside / "e1.mkv").write_text(GOOD, encoding="utf-8")
        link = self.dest / "Linked"
        link.symlink_to(self.outside, target_is_directory=True)
        protect_resume_state(link, self.backups)
        drop_resume_state(link, self.backups)
        self.assertTrue(sidecar(self.outside / "e1.mkv").exists())

    def test_cleanup_removes_no_link_and_no_unrelated_file(self):
        sidecar(self.episode).symlink_to(self.victim)
        odd = self.folder / "notes.lftp-pget-status"     # a payload file, not lftp's
        odd.write_text("just a file with an odd name\n", encoding="utf-8")
        drop_resume_state(self.folder, self.backups)
        self.assertTrue(os.path.islink(sidecar(self.episode)))
        self.assertTrue(odd.exists())
        self.victim_untouched()


class ResumeStateFolderTest(unittest.TestCase):
    """A folder download with a status sidecar in a subfolder."""

    def setUp(self):
        self.root = temp_dir(self)
        self.folder = self.root / "Show S01"
        (self.folder / "sub").mkdir(parents=True)
        self.episode = self.folder / "sub" / "e2.mkv"
        partial(self.episode)
        self.status = sidecar(self.episode)
        self.status.write_text(GOOD, encoding="utf-8")
        self.backups = self.root / "app-cache" / "job1"

    def test_nested_states_are_protected_and_repaired(self):
        protect_resume_state(self.folder, self.backups)
        self.assertEqual(
            (self.backups / "Show S01" / "sub" / self.status.name).read_text(encoding="utf-8"), GOOD)
        self.status.write_text(PLACEHOLDER, encoding="utf-8")
        self.assertEqual(repair_resume_state(self.folder, self.backups), 1)
        self.assertEqual(self.status.read_text(encoding="utf-8"), GOOD)

    def test_status_files_never_count_as_downloaded_data(self):
        protect_resume_state(self.folder, self.backups)
        sidecar(self.episode, ".lftp-pget-status.good").write_text(GOOD, encoding="utf-8")
        self.assertEqual(tree_done_bytes(self.folder), file_done_bytes(self.episode))

    def test_finished_folder_leaves_no_state_files_behind(self):
        protect_resume_state(self.folder, self.backups)
        drop_resume_state(self.folder, self.backups)
        self.assertEqual(list(self.folder.rglob("*lftp-pget-status*")), [])
        self.assertFalse(self.backups.exists())
        self.assertTrue(self.episode.exists())


# ---- staging folders --------------------------------------------------------------
class StagingFolderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = temp_dir(self)
        self.root = self.tmp / "staging"
        self.work = self.root / "job1"

    def test_creates_the_root_and_the_jobs_folder_owner_only(self):
        old = os.umask(0)
        try:
            self.assertEqual(prepare_staging(self.root, self.work), "")
        finally:
            os.umask(old)
        self.assertEqual(mode_of(self.root), 0o700)
        self.assertEqual(mode_of(self.work), 0o700)

    def test_an_existing_private_root_is_fine(self):
        self.root.mkdir(mode=0o755)
        self.assertEqual(prepare_staging(self.root, self.work), "")

    def test_a_root_that_is_a_link_is_refused(self):
        real = self.tmp / "real"
        real.mkdir(mode=0o700)
        self.root.symlink_to(real, target_is_directory=True)
        message = prepare_staging(self.root, self.work)
        self.assertIn("can't be used safely", message)
        self.assertFalse((real / "job1").exists())

    def test_a_root_others_can_write_to_is_refused(self):
        self.root.mkdir()
        os.chmod(self.root, 0o777)
        self.assertIn("other users can change it", prepare_staging(self.root, self.work))

    def test_a_root_owned_by_someone_else_is_refused(self):
        self.root.mkdir(mode=0o700)
        with mock.patch.object(jobs.os, "getuid", return_value=os.getuid() + 1):
            self.assertIn("belongs to another user", prepare_staging(self.root, self.work))

    def test_a_jobs_folder_that_is_a_link_is_refused(self):
        self.root.mkdir(mode=0o700)
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        self.work.symlink_to(elsewhere, target_is_directory=True)
        self.assertIn("can't be used safely", prepare_staging(self.root, self.work))

    def test_a_jobs_folder_of_ours_left_open_is_made_private(self):
        self.root.mkdir(mode=0o700)
        self.work.mkdir()
        os.chmod(self.work, 0o777)
        self.assertEqual(prepare_staging(self.root, self.work), "")
        self.assertEqual(mode_of(self.work), 0o700)

    def test_a_relative_root_is_refused(self):
        self.assertIn("full path", prepare_staging(Path("staging"), Path("staging/job1")))


# ---- starting lftp ---------------------------------------------------------------
class StartTestCase(unittest.TestCase):
    """JobManager starting a queued job.  Popen is a mock: nothing is run."""

    PASSWORD = 'hunter2,"x'
    STAGING = False

    def setUp(self):
        tmp = temp_dir(self)
        self.tmp = tmp
        self.dest = tmp / "dest"
        self.dest.mkdir()
        self.logs = tmp / "logs"
        self.legacy_scripts = tmp / "scripts"
        for target, name, value in (
            (jobs, "QUEUE_FILE", tmp / "queue.json"),
            (jobs, "LOG_DIR", self.logs),
            (jobs, "RESUME_DIR", tmp / "resume"),
            (jobs, "LEGACY_SCRIPT_DIR", self.legacy_scripts),
            (lftp, "LFTP", "/usr/bin/lftp"),
            (lftp, "SETPRIV", "/usr/bin/setpriv"),
        ):
            self.enterContext(mock.patch.object(target, name, value))
        self.enterContext(mock.patch.object(jobs, "needs_staging", return_value=self.STAGING))
        self.enterContext(mock.patch.object(jobs, "missing_drive", return_value=""))
        # The same on every drive: a drive that tells every name apart (ext4),
        # unless a test says otherwise (macOS's temporary folder doesn't).
        self.folding = self.enterContext(
            mock.patch.object(jobs, "name_folding", return_value=None))
        self.popen = self.enterContext(mock.patch.object(jobs.subprocess, "Popen"))
        self.popen.return_value.pid = 4_242_424

        self.settings = Settings(host="sftp.example.com", user="user", port=2222,
                                 staging_dir=str(tmp / "staging"))
        self.manager = JobManager(self.settings)
        # Ticked by hand (_start_due, _poll_running): no timer, and so no
        # tick of its own when a job is queued or lftp ends (JobManager._soon).
        self.manager._timer.stop()
        self.addCleanup(self.stop_manager)
        self.manager.set_password(self.PASSWORD)

    def start(self, **job_args) -> Job:
        args = dict(name="b.mkv", remote_path="/data/b.mkv", is_dir=False,
                    destination=str(self.dest))
        args.update(job_args)
        job = Job(**args)
        self.manager.jobs.append(job)
        self.manager._start_due()
        return job

    def stop_manager(self):
        # Forget the fake process first, so shutdown() never signals any pid.
        self.manager._procs.clear()
        for job_id in list(self.manager._logs):
            self.manager._close_log(job_id)
        self.manager.shutdown()

    def stdin_text(self) -> str:
        written = self.popen.return_value.stdin.write.call_args.args[0]
        return written.decode("utf-8")


class StartDownloadTest(StartTestCase):
    def setUp(self):
        super().setUp()
        self.job = self.start()

    def test_queued_job_starts_downloading(self):
        self.assertIs(self.job.phase, Phase.DOWNLOADING)
        self.popen.assert_called_once()

    def test_lftp_runs_under_setpriv_and_never_gets_the_password_on_its_command_line(self):
        argv = self.popen.call_args.args[0]
        self.assertEqual(argv, ["/usr/bin/setpriv", "--pdeathsig", "TERM", "/usr/bin/lftp", "--norc"])
        for arg in argv:
            self.assertNotIn("hunter2", arg)

    def test_the_script_goes_to_lftps_stdin_which_is_then_closed(self):
        self.assertEqual(self.popen.call_args.kwargs["stdin"], jobs.subprocess.PIPE)
        text = self.stdin_text()
        self.assertIn('open -u "user,hunter2,\\"x" -p 2222 sftp://sftp.example.com', text)
        self.assertTrue(text.endswith("quit\n"))
        self.popen.return_value.stdin.close.assert_called_once()

    def test_lftp_is_told_the_exact_local_file(self):
        self.assertIn(f'pget -c -n 16 "/data/b.mkv" -o "{self.dest}/b.mkv"', self.stdin_text())

    def test_no_script_file_is_written_anywhere(self):
        self.assertFalse(self.legacy_scripts.exists())
        self.assertEqual([p.name for p in self.tmp.rglob("*.lftp")], [])

    def test_job_log_shows_the_script_with_the_password_redacted(self):
        for job_id in list(self.manager._logs):
            self.manager._close_log(job_id)
        text = Path(self.job.log_path).read_text(encoding="utf-8")
        self.assertIn('open -u "user,<password redacted>" -p 2222 sftp://sftp.example.com', text)
        self.assertNotIn("hunter2", text)

    def test_job_log_is_private(self):
        self.assertEqual(mode_of(Path(self.job.log_path)), 0o600)
        self.assertEqual(Path(self.job.log_path).parent, self.logs)

    def test_lftp_runs_in_its_own_process_group(self):
        self.assertIs(self.popen.call_args.kwargs["start_new_session"], True)


class StartWithoutPasswordTest(StartTestCase):
    def test_key_sign_in_puts_ssh_in_batch_mode(self):
        self.manager.set_password(None)
        self.start()
        self.assertIn("-o BatchMode=yes", self.stdin_text())
        self.assertIn('open -u "user," -p 2222', self.stdin_text())


class StartRefusesUnsafeValuesTest(StartTestCase):
    def test_an_injection_in_the_remote_name_fails_the_job_without_running_lftp(self):
        with self.assertLogs(jobs.log, "WARNING"):
            job = self.start(remote_path="/data/Movie\n!cd;touch PWNED\n.mkv", local_name="Movie.mkv")
        self.assertIs(job.phase, Phase.FAILED)
        self.assertEqual(job.error, jobs.UNSAFE_NAME)
        self.popen.assert_not_called()

    def test_a_traversal_name_saved_by_an_older_version_fails_the_job(self):
        for remote in ("/data/..", "/data/sub/.."):
            with self.subTest(remote=remote), self.assertLogs(jobs.log, "WARNING"):
                job = self.start(remote_path=remote)
                self.assertIs(job.phase, Phase.FAILED)
                self.assertEqual(job.error, jobs.UNSAFE_NAME)
        self.popen.assert_not_called()
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_invalid_connection_settings_fail_the_job_with_a_plain_message(self):
        self.settings.host = "sftp.example.com;touch PWNED"
        with self.assertLogs(jobs.log, "WARNING"):
            job = self.start()
        self.assertIs(job.phase, Phase.FAILED)
        self.assertEqual(job.error, "The server address in Settings isn't valid.")
        self.popen.assert_not_called()

    def test_a_password_with_a_line_break_fails_the_job_without_echoing_it(self):
        self.manager.set_password("hunter2\n!touch PWNED")
        with self.assertLogs(jobs.log, "WARNING") as logs:
            job = self.start()
        self.assertIs(job.phase, Phase.FAILED)
        self.assertNotIn("hunter2", job.error)
        self.assertFalse(any("hunter2" in line for line in logs.output))
        self.popen.assert_not_called()

    def test_errors_never_escape_the_timer(self):
        self.settings.port = "not a port"
        with self.assertLogs(jobs.log, "WARNING"):
            job = self.start()
            self.manager._tick()          # would raise if a ValueError leaked
        self.assertIs(job.phase, Phase.FAILED)
        self.assertEqual(job.error, "The port setting isn't a number.")

    def test_a_link_with_the_payloads_name_in_the_destination_is_not_written_through(self):
        target = self.tmp / "elsewhere.txt"
        target.write_text("keep\n", encoding="utf-8")
        (self.dest / "b.mkv").symlink_to(target)
        with self.assertLogs(jobs.log, "WARNING"):
            job = self.start()
        self.assertIs(job.phase, Phase.FAILED)
        self.popen.assert_not_called()

    def test_lftp_dying_before_it_reads_the_script_fails_the_job(self):
        self.popen.return_value.stdin.write.side_effect = BrokenPipeError("gone")
        with mock.patch.object(jobs.os, "getpgid", side_effect=OSError), \
                self.assertLogs(jobs.log, "WARNING"):
            job = self.start()
        self.assertIs(job.phase, Phase.FAILED)
        self.assertIn("Could not start lftp", job.error)


class StartStagedTest(StartTestCase):
    STAGING = True

    def test_staged_job_gets_a_private_folder_and_lftp_writes_inside_it(self):
        job = self.start()
        self.assertIs(job.phase, Phase.DOWNLOADING)
        self.assertEqual(mode_of(job.work_dir), 0o700)
        self.assertIn(f'-o "{job.work_dir}/b.mkv"', self.stdin_text())

    def test_unsafe_staging_root_fails_the_job_with_a_plain_message(self):
        root = Path(self.settings.staging_dir)
        root.mkdir()
        os.chmod(root, 0o777)
        with self.assertLogs(jobs.log, "WARNING"):
            job = self.start()
        self.assertIs(job.phase, Phase.FAILED)
        self.assertIn("Choose another staging folder", job.error)
        self.popen.assert_not_called()


# ---- keeping the GUI thread light --------------------------------------------------
class SchedulingCostTest(StartTestCase):
    def test_starting_due_jobs_counts_active_jobs_once_however_long_the_list(self):
        for _ in range(300):
            done = Job(name="old", remote_path="/data/old", is_dir=False, destination=str(self.dest))
            done.phase = Phase.DONE
            self.manager.jobs.append(done)
        with mock.patch.object(JobManager, "_active_count", autospec=True,
                               side_effect=JobManager._active_count) as counted:
            self.manager._start_due()
        self.assertEqual(counted.call_count, 1)

    def test_starts_no_more_than_the_concurrency_limit(self):
        self.settings.concurrent_jobs = 2
        queued = [Job(name=f"f{i}", remote_path=f"/data/f{i}.mkv", is_dir=False,
                      destination=str(self.dest)) for i in range(4)]
        self.manager.jobs.extend(queued)
        self.manager._start_due()
        self.assertEqual([j.phase for j in queued],
                         [Phase.DOWNLOADING, Phase.DOWNLOADING, Phase.QUEUED, Phase.QUEUED])
        self.assertEqual(self.popen.call_count, 2)


class PollCostTest(StartTestCase):
    """The 1 s poll: one pass over each download, big ones less often."""

    def setUp(self):
        super().setUp()
        self.job = self.start(name="Show", remote_path="/data/Show", is_dir=True)
        self.popen.return_value.poll.return_value = None          # lftp still running
        self.enterContext(mock.patch.object(jobs, "count_ssh_children", return_value=3))

    def test_one_walk_gives_progress_and_the_status_files(self):
        (self.dest / "Show" / "sub").mkdir(parents=True)
        (self.dest / "Show" / "sub" / "e1.mkv").write_bytes(b"x" * 5000)
        sidecar(self.dest / "Show" / "sub" / "e1.mkv").write_text(GOOD, encoding="utf-8")
        with mock.patch.object(jobs, "scan_payload", wraps=jobs.scan_payload) as scans, \
                mock.patch.object(jobs, "_status_files", wraps=jobs._status_files) as walks:
            self.manager._poll_running()
        self.assertEqual(scans.call_count, 1)
        walks.assert_not_called()
        self.assertEqual(self.job.done_bytes, file_done_bytes(self.dest / "Show" / "sub" / "e1.mkv"))
        self.assertTrue((self.job.resume_dir / "Show" / "sub" / "e1.mkv.lftp-pget-status").exists())
        self.assertEqual(self.job.connections, 3)

    def test_a_download_of_thousands_of_files_is_measured_every_few_seconds(self):
        big = progress.PayloadScan(done_bytes=10, status_files=[], files=jobs.BIG_TREE_FILES + 1)
        clock = [1000.0]
        with mock.patch.object(jobs, "scan_payload", return_value=big) as scans, \
                mock.patch.object(jobs.time, "monotonic", side_effect=lambda: clock[0]):
            for _ in range(3):
                self.manager._poll_running()
                clock[0] += 1.0
            self.assertEqual(scans.call_count, 1)
            clock[0] += jobs.BIG_TREE_SCAN_S
            self.manager._poll_running()
        self.assertEqual(scans.call_count, 2)

    def test_a_small_download_is_measured_every_poll(self):
        with mock.patch.object(jobs, "scan_payload", wraps=jobs.scan_payload) as scans:
            for _ in range(3):
                self.manager._poll_running()
        self.assertEqual(scans.call_count, 3)


class SaveCostTest(unittest.TestCase):
    def setUp(self):
        tmp = temp_dir(self)
        self.queue_file = tmp / "queue.json"
        for name, value in (("QUEUE_FILE", self.queue_file), ("LOG_DIR", tmp / "logs"),
                            ("RESUME_DIR", tmp / "resume")):
            self.enterContext(mock.patch.object(jobs, name, value))
        self.manager = JobManager(Settings())
        self.addCleanup(self.manager.shutdown)
        self.dest = str(tmp)

    def finished_jobs(self, n: int) -> list[Job]:
        out = []
        for i in range(n):
            job = Job(name=f"f{i}", remote_path=f"/data/f{i}", is_dir=False, destination=self.dest)
            job.phase = Phase.DONE
            out.append(job)
        self.manager.jobs.extend(out)
        return out

    def test_to_dict_does_not_deep_copy_the_job(self):
        with mock.patch("dataclasses.asdict") as asdict:
            sample_job().to_dict()
        asdict.assert_not_called()
        self.assertFalse(hasattr(jobs, "asdict"))

    def test_changes_are_saved_together_a_moment_later(self):
        job = Job(name="f", remote_path="/data/f", is_dir=False, destination=self.dest)
        self.manager.jobs.append(job)
        with mock.patch.object(jobs, "write_private_file") as write:
            for _ in range(5):
                self.manager.pause(job.id)
                self.manager.enqueue_again(job.id)
            write.assert_not_called()
            self.assertTrue(self.manager._save_timer.isActive())
            deadline = time.monotonic() + 3
            while not write.called and time.monotonic() < deadline:
                QCoreApplication.processEvents()
                time.sleep(0.02)
        self.assertEqual(write.call_count, 1)

    def test_shutdown_saves_at_once(self):
        job = Job(name="f", remote_path="/data/f", is_dir=False, destination=self.dest)
        self.manager.jobs.append(job)
        self.manager.pause(job.id)
        self.manager.shutdown()
        saved = json.loads(self.queue_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["jobs"][0]["phase"], "Paused")

    def test_clear_finished_removes_every_job_in_one_pass_with_one_save(self):
        done = self.finished_jobs(50)
        removed: list[str] = []
        self.manager.job_removed.connect(removed.append)
        with mock.patch.object(jobs, "write_private_file") as write:
            self.manager.clear_finished()
            self.manager.save()
        self.assertEqual(removed, [j.id for j in done])
        self.assertEqual(self.manager.jobs, [])
        self.assertEqual(write.call_count, 1)


class MoveWorkerLifetimeTest(unittest.TestCase):
    def setUp(self):
        tmp = temp_dir(self)
        for name, value in (("QUEUE_FILE", tmp / "queue.json"), ("LOG_DIR", tmp / "logs"),
                            ("RESUME_DIR", tmp / "resume")):
            self.enterContext(mock.patch.object(jobs, name, value))
        self.enterContext(mock.patch.object(jobs, "same_filesystem", return_value=False))
        self.manager = JobManager(Settings())
        self.addCleanup(self.manager.shutdown)
        dest = tmp / "dest"
        dest.mkdir()
        self.job = Job(name="f.mkv", remote_path="/data/f.mkv", is_dir=False,
                       destination=str(dest), use_staging=True, staging_root=str(tmp / "staging"))
        self.job.work_dir.mkdir(parents=True)
        self.job.staged_payload.write_bytes(b"m" * 300_000)
        self.manager.jobs.append(self.job)

    def test_a_finished_move_thread_is_deleted(self):
        import shiboken6
        from PySide6.QtCore import QEvent
        self.manager._after_download(self.job)
        mover = self.manager._movers[self.job.id]
        self.assertTrue(mover.wait(10_000))
        deadline = time.monotonic() + 3
        while shiboken6.isValid(mover) and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertFalse(shiboken6.isValid(mover))
        self.assertIs(self.job.phase, Phase.DONE)

    def test_move_progress_is_throttled_but_always_ends_at_the_total(self):
        self.enterContext(mock.patch.object(jobs, "MOVE_CHUNK", 1000))
        self.enterContext(mock.patch.object(jobs, "MOVE_PROGRESS_S", 3600))
        worker = MoveWorker(self.job)
        seen: list[int] = []
        worker.progressed.connect(lambda _id, n: seen.append(n))
        worker.run()
        self.assertLessEqual(len(seen), 2)          # 300 chunks, at most 2 signals
        self.assertEqual(seen[-1], 300_000)


class UnsaveableNamesTest(unittest.TestCase):
    """A name this computer's drive can't store (APFS takes only UTF-8): lftp
    saves the rest of the folder, says so per file and exits 1."""

    TARGET = "/home/user/Downloads/Show"

    def line(self, rel: str, cmd: str = "mirror") -> str:
        return f"{cmd}: {self.TARGET}/{rel}: Illegal byte sequence"

    def test_the_names_left_out(self):
        out = ["---> RETR plain.txt", self.line("\udcff.txt"),
               self.line("Season 1/\udce9p.mkv", "pget")]
        self.assertEqual(jobs.unsaveable_names(out, self.TARGET),
                         ["\udcff.txt", "Season 1/\udce9p.mkv"])

    def test_any_other_complaint_means_none(self):
        for other in ("mirror: Access failed: 550 No such file or directory. (x.txt)",
                      f"mirror: {self.TARGET}/x.txt: No space left on device",
                      "mirror: Fatal error: max-retries exceeded",
                      "get1: /elsewhere/\udcff.txt: Illegal byte sequence",
                      f"mirror: {self.TARGET}/: Illegal byte sequence"):
            with self.subTest(other=other):
                self.assertEqual(jobs.unsaveable_names([self.line("\udcff.txt"), other],
                                                       self.TARGET), [])

    def test_nothing_said_means_none(self):
        self.assertEqual(jobs.unsaveable_names([], self.TARGET), [])
        self.assertEqual(jobs.unsaveable_names(["<--- 226 Transfer complete"], self.TARGET), [])

    def test_the_note_names_them_safely(self):
        note = jobs.unsaveable_note(["\udcff.txt"])
        self.assertEqual(note, "1 file wasn't saved, because this drive can't store its name: "
                               "\u201c\ufffd.txt\u201d. Rename it on the server, then download "
                               "it again.")
        note = jobs.unsaveable_note(["a\x1b[2Jb\udcff", "Sub/\u202egpj.exe", "c\udce9",
                                     "d\udce9", "e\udce9"])
        self.assertTrue(note.startswith("5 files weren't saved, because this drive can't store "
                                        "their names: \u201ca_[2Jb\ufffd\u201d, "
                                        "\u201cSub/_gpj.exe\u201d, \u201cc\ufffd\u201d and 2 "
                                        "more."), note)
        self.assertNotIn("\x1b", note)
        self.assertNotIn("\u202e", note)


class UnsaveableNamesJobTest(StartTestCase):
    """The job ends Done with a note when the drive refused only some names."""

    def setUp(self):
        super().setUp()
        self.job = self.start(name="Show", remote_path="/data/Show", is_dir=True)
        (self.dest / "Show" / "plain.txt").write_bytes(b"x")
        self.enterContext(mock.patch.object(jobs, "count_ssh_children", return_value=0))

    def lftp_says(self, *lines: str, code: int = 1) -> None:
        with open(self.job.log_path, "ab") as fh:
            for line in lines:
                fh.write(line.encode("utf-8", "surrogateescape") + b"\n")
        self.popen.return_value.poll.return_value = code
        self.manager._poll_running()

    def refused(self, rel: str) -> str:
        return f"mirror: {self.dest}/Show/{rel}: Illegal byte sequence"

    def test_done_with_the_names_in_a_note(self):
        self.lftp_says(self.refused("\udcff.txt"))
        self.assertIs(self.job.phase, Phase.DONE)
        self.assertIn("1 file wasn't saved", self.job.note)
        self.assertIn("\u201c\ufffd.txt\u201d", self.job.note)
        self.assertNotIn(self.job.id, self.manager._log_starts)

    def test_another_failure_still_fails(self):
        self.lftp_says(self.refused("\udcff.txt"), "mirror: Fatal error: max-retries exceeded")
        self.assertIs(self.job.phase, Phase.FAILED)

    def test_only_this_attempts_output_counts(self):
        # An earlier attempt's complaint, in the script copy before lftp's
        # output, is never read: the log start is taken at each launch.
        self.assertGreater(self.manager._log_starts[self.job.id], 0)
        self.lftp_says(self.refused("\udcff.txt"))
        self.assertIs(self.job.phase, Phase.DONE)

    def test_a_log_trimmed_while_it_ran_is_not_trusted(self):
        self.manager._log_starts[self.job.id] = 0
        Path(self.job.log_path).write_bytes(b"[earlier lines were removed to keep this log small]\n")
        self.lftp_says(self.refused("\udcff.txt"))
        self.assertIs(self.job.phase, Phase.FAILED)

    def test_only_a_folder_skips(self):
        self.job.is_dir = False             # a file's local name is the app's own
        self.lftp_says(self.refused("\udcff.txt"))
        self.assertIs(self.job.phase, Phase.FAILED)


class LogTailTest(unittest.TestCase):
    def test_only_the_end_of_a_huge_log_is_read(self):
        tmp = temp_dir(self)
        log_file = tmp / "x.log"
        with open(log_file, "w", encoding="utf-8") as fh:
            for i in range(200_000):
                fh.write(f"progress line {i}\n")
            fh.write("mirror: Access failed: No such file\n")
        job = Job(name="x", remote_path="/data/x", is_dir=False, destination=str(tmp),
                  log_path=str(log_file))
        with mock.patch.object(jobs, "QUEUE_FILE", tmp / "queue.json"):
            manager = JobManager(Settings())
            self.addCleanup(manager.shutdown)
            real_open = open
            with mock.patch("builtins.open", side_effect=real_open) as opened:
                tail = manager._log_tail(job)
        self.assertEqual(tail, "progress line 199998 | progress line 199999 | "
                               "mirror: Access failed: No such file")
        self.assertEqual(opened.call_args.args[1], "rb")

    def test_a_short_log_keeps_its_first_line(self):
        tmp = temp_dir(self)
        (tmp / "x.log").write_text("only line\n", encoding="utf-8")
        job = Job(name="x", remote_path="/data/x", is_dir=False, destination=str(tmp),
                  log_path=str(tmp / "x.log"))
        with mock.patch.object(jobs, "QUEUE_FILE", tmp / "queue.json"):
            manager = JobManager(Settings())
            self.addCleanup(manager.shutdown)
            self.assertEqual(manager._log_tail(job), "only line")


# ---- the app's own files ---------------------------------------------------------
class LegacyScriptSweepTest(unittest.TestCase):
    def test_scripts_left_by_older_versions_are_deleted_at_startup(self):
        tmp = temp_dir(self)
        scripts = tmp / "scripts"
        scripts.mkdir()
        (scripts / "abc123.lftp").write_text('open -u "u,secret"\n', encoding="utf-8")
        keep = tmp / "keep.lftp"
        keep.write_text("not ours\n", encoding="utf-8")
        (scripts / "link.lftp").symlink_to(keep)
        self.enterContext(mock.patch.object(jobs, "LEGACY_SCRIPT_DIR", scripts))
        self.enterContext(mock.patch.object(jobs, "QUEUE_FILE", tmp / "queue.json"))
        manager = JobManager(Settings())
        self.addCleanup(manager.shutdown)
        self.assertFalse(scripts.exists())
        self.assertEqual(keep.read_text(encoding="utf-8"), "not ours\n")


class JobLogsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = temp_dir(self)
        self.logs = self.tmp / "logs"
        self.logs.mkdir()
        self.resume = self.tmp / "resume"
        for name, value in (("QUEUE_FILE", self.tmp / "queue.json"), ("LOG_DIR", self.logs),
                            ("RESUME_DIR", self.resume)):
            self.enterContext(mock.patch.object(jobs, name, value))
        self.manager = JobManager(Settings())
        self.addCleanup(self.manager.shutdown)

    def job_with_log(self, phase: Phase = Phase.DONE) -> Job:
        job = Job(name="x", remote_path="/data/x", is_dir=False, destination=str(self.tmp))
        job.phase = phase
        job.log_path = str(self.logs / f"{job.id}.log")
        Path(job.log_path).write_text("log\n", encoding="utf-8")
        (self.resume / job.id).mkdir(parents=True)
        self.manager.jobs.append(job)
        return job

    def test_removing_a_job_deletes_its_log_and_resume_copies(self):
        job = self.job_with_log(Phase.FAILED)
        self.manager.remove(job.id)
        self.assertFalse(Path(job.log_path).exists())
        self.assertFalse((self.resume / job.id).exists())

    def test_clearing_finished_jobs_deletes_their_logs(self):
        done, failed = self.job_with_log(Phase.DONE), self.job_with_log(Phase.FAILED)
        self.manager.clear_finished()
        self.assertFalse(Path(done.log_path).exists())
        self.assertTrue(Path(failed.log_path).exists())

    def test_a_log_path_outside_the_log_folder_is_never_deleted(self):
        job = self.job_with_log(Phase.FAILED)
        precious = self.tmp / "precious.txt"
        precious.write_text("mine\n", encoding="utf-8")
        job.log_path = str(precious)
        self.manager.remove(job.id)
        self.assertTrue(precious.exists())

    def test_startup_prunes_old_logs_but_keeps_those_of_listed_jobs(self):
        listed = Job(name="x", remote_path="/data/x", is_dir=False, destination=str(self.tmp))
        listed.phase = Phase.FAILED
        self.manager.jobs = [listed]
        self.manager.save()
        month_ago = time.time() - 31 * 86400
        for name in (f"{listed.id}.log", "gone-job.log", "recent.log"):
            (self.logs / name).write_text("log\n", encoding="utf-8")
        for name in (f"{listed.id}.log", "gone-job.log"):
            os.utime(self.logs / name, (month_ago, month_ago))
        (self.resume / "gone-job").mkdir(parents=True)
        (self.resume / listed.id).mkdir(parents=True)

        revived = JobManager(Settings())
        self.addCleanup(revived.shutdown)
        revived.load()
        self.assertEqual(sorted(p.name for p in self.logs.iterdir()),
                         sorted([f"{listed.id}.log", "recent.log"]))
        self.assertEqual([p.name for p in self.resume.iterdir()], [listed.id])

    def test_logs_moved_from_the_old_folder_are_found_again(self):
        job = Job(name="x", remote_path="/data/x", is_dir=False, destination=str(self.tmp))
        job.log_path = str(self.tmp / "old-cache" / "logs" / f"{job.id}.log")
        (self.logs / f"{job.id}.log").write_text("log\n", encoding="utf-8")
        self.manager.jobs = [job]
        self.manager.save()
        revived = JobManager(Settings())
        self.addCleanup(revived.shutdown)
        revived.load()
        self.assertEqual(revived.jobs[0].log_path, str(self.logs / f"{job.id}.log"))


class AppFilesTest(unittest.TestCase):
    """paths.py and Settings: private folders, atomic writes, XDG rules and the
    one-time move from where older versions kept things."""

    def setUp(self):
        self.tmp = temp_dir(self)

    def test_relative_xdg_values_are_ignored(self):
        default = self.tmp / "default"
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": "relative/state"}):
            self.assertEqual(paths._xdg("XDG_STATE_HOME", default), default)
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.tmp / "abs")}):
            self.assertEqual(paths._xdg("XDG_STATE_HOME", default), self.tmp / "abs")

    def test_queue_and_logs_live_in_the_state_folder(self):
        self.assertEqual(paths.QUEUE_FILE.parent, paths.STATE_DIR)
        self.assertEqual(paths.LOG_DIR.parent, paths.STATE_DIR)
        self.assertEqual(paths.STATE_DIR.name, "state")       # under FTPTUS_HOME

    def test_app_folders_are_made_private(self):
        folder = self.tmp / "config"
        folder.mkdir(mode=0o755)
        os.chmod(folder, 0o755)
        paths.make_private_dir(folder)
        self.assertEqual(mode_of(folder), 0o700)
        paths.make_private_dir(self.tmp / "new" / "logs")
        self.assertEqual(mode_of(self.tmp / "new" / "logs"), 0o700)

    def test_private_files_are_written_atomically_and_owner_only(self):
        target = self.tmp / "settings.json"
        target.write_text("old", encoding="utf-8")
        os.chmod(target, 0o644)
        paths.write_private_file(target, "new")
        self.assertEqual(target.read_text(encoding="utf-8"), "new")
        self.assertEqual(mode_of(target), 0o600)
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["settings.json"])

    def test_old_queue_and_logs_are_moved_once(self):
        old_queue = self.tmp / "config" / "queue.json"
        old_logs = self.tmp / "cache" / "logs"
        new_queue = self.tmp / "state" / "queue.json"
        new_logs = self.tmp / "state" / "logs"
        old_logs.mkdir(parents=True)
        old_queue.parent.mkdir()
        new_logs.mkdir(parents=True)
        old_queue.write_text('{"jobs": []}', encoding="utf-8")
        (old_logs / "a.log").write_text("a\n", encoding="utf-8")
        with mock.patch.multiple(paths, LEGACY_QUEUE_FILE=old_queue, LEGACY_LOG_DIR=old_logs,
                                 QUEUE_FILE=new_queue, LOG_DIR=new_logs, _migrated=False):
            paths._migrate_once()
        self.assertEqual(new_queue.read_text(encoding="utf-8"), '{"jobs": []}')
        self.assertEqual((new_logs / "a.log").read_text(encoding="utf-8"), "a\n")
        self.assertFalse(old_queue.exists())
        self.assertFalse(old_logs.exists())
        self.assertEqual(mode_of(new_queue), 0o600)

    def test_an_existing_new_queue_is_never_overwritten_by_the_old_one(self):
        old_queue = self.tmp / "old.json"
        new_queue = self.tmp / "new.json"
        old_queue.write_text("old", encoding="utf-8")
        new_queue.write_text("new", encoding="utf-8")
        with mock.patch.multiple(paths, LEGACY_QUEUE_FILE=old_queue, QUEUE_FILE=new_queue,
                                 LEGACY_LOG_DIR=self.tmp / "none", _migrated=False):
            paths._migrate_once()
        self.assertEqual(new_queue.read_text(encoding="utf-8"), "new")

    def test_settings_save_is_atomic_private_and_never_raises(self):
        target = self.tmp / "settings.json"
        with mock.patch.object(config, "SETTINGS_FILE", target):
            Settings(host="sftp.example.com").save()
            self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["host"],
                             "sftp.example.com")
            self.assertEqual(mode_of(target), 0o600)
            with mock.patch.object(config, "write_private_file", side_effect=OSError("read-only")), \
                    self.assertLogs(config.log, "WARNING"):
                Settings().save()             # logged, not raised

    def test_default_remote_folder_is_the_server_home(self):
        self.assertEqual(config.DEFAULT_REMOTE_ROOT, "")
        self.assertEqual(Settings().remote_root, "")

    def test_default_destination_is_the_desktops_downloads_folder(self):
        self.assertEqual(Settings().last_destination, str(paths.default_downloads_dir()))
        self.assertTrue(Path(Settings().last_destination).is_absolute())


# ---- uploads ---------------------------------------------------------------------------
def settle(manager: JobManager, job: Job, timeout: float = 5.0) -> None:
    """Let the upload measuring thread report back (its signal is queued to
    this thread)."""
    deadline = time.monotonic() + timeout
    while job.phase is Phase.SIZING:
        QCoreApplication.processEvents()
        if time.monotonic() > deadline:
            raise AssertionError("the upload was never measured")
        time.sleep(0.01)


class UploadJobPersistenceTest(unittest.TestCase):
    def upload(self, **overrides) -> Job:
        args = dict(name="Film.mkv", remote_path="/srv/up/Film (2).mkv", is_dir=False,
                    destination="/srv/up", direction="upload",
                    local_source="/home/user/Videos/Film.mkv", overwrite=True,
                    local_name="Film.mkv", total_bytes=3 * GiB)
        args.update(overrides)
        return Job(**args)

    def test_an_upload_survives_a_json_round_trip(self):
        job = self.upload()
        job.done_bytes = GiB
        job.phase = Phase.FAILED
        again = json_round_trip(job)
        self.assertEqual(again.to_dict(), job.to_dict())
        self.assertEqual((again.direction, again.local_source, again.overwrite),
                         ("upload", "/home/user/Videos/Film.mkv", True))
        self.assertTrue(again.is_upload)

    def test_a_running_upload_comes_back_paused_with_its_progress(self):
        job = self.upload()
        job.phase, job.done_bytes = Phase.DOWNLOADING, 12345
        again = json_round_trip(job)
        self.assertIs(again.phase, Phase.PAUSED)
        self.assertEqual(again.done_bytes, 12345)

    def test_an_unknown_direction_loads_as_a_download(self):
        raw = self.upload().to_dict()
        raw["direction"] = "sideways"
        self.assertEqual(Job.from_dict(raw).direction, "download")

    def test_transferring_is_the_running_phase_for_both_directions(self):
        self.assertIs(Phase.TRANSFERRING, Phase.DOWNLOADING)
        self.assertTrue(Phase.TRANSFERRING.is_active)
        self.assertNotIn("TRANSFERRING", [p.name for p in Phase])     # an alias, not a new state


class UploadNamesTest(unittest.TestCase):
    def test_good_names(self):
        for local, remote in (("/home/user/My Show [2024]", "/srv/My Show [2024]"),
                              ("/home/user/it's \"q\" $x \\b.txt", "/up/-rf.txt"),
                              ("/home/user/ünïcödé.txt", "/up/ünïcödé (2).txt"),
                              ("/home/user/x/", "/up/x/")):
            with self.subTest(local=local):
                self.assertTrue(jobs.upload_names_ok(local, remote))

    def test_unsafe_names_at_either_end(self):
        for local, remote in (("relative/x", "/up/x"), ("/", "/up/x"), ("/home/user/..", "/up/x"),
                              ("/home/user/a\nb", "/up/x"), ("/home/user/x‮gpj.exe", "/up/x"),
                              ("/home/te\x1bst/x", "/up/x"), ("/home/user/\udcff", "/up/x"),
                              ("/home/user/x", "up/x"), ("/home/user/x", "/"),
                              ("/home/user/x", "/up/.."), ("/home/user/x", "/up/a\rb"),
                              ("/home/user/x", "/up/‮x"), (None, "/up/x"), ("/home/user/x", 7)):
            with self.subTest(local=local, remote=remote):
                self.assertFalse(jobs.upload_names_ok(local, remote))


class MeasureUploadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = temp_dir(self)
        self.outside = self.tmp / "outside"
        self.outside.mkdir()
        (self.outside / "secret").write_bytes(b"s" * 999)
        self.folder = self.tmp / "Show"
        (self.folder / "sub").mkdir(parents=True)
        (self.folder / "a.bin").write_bytes(b"a" * 1000)
        (self.folder / "sub" / "b.bin").write_bytes(b"b" * 234)
        (self.folder / "empty").mkdir()

    def test_a_file(self):
        got = jobs.measure_upload(str(self.folder / "a.bin"), False)
        self.assertEqual((got.total, got.files, got.problem), (1000, 1, ""))

    def test_a_folder_counts_its_plain_files(self):
        got = jobs.measure_upload(str(self.folder), True)
        self.assertEqual((got.total, got.files, got.problem), (1234, 2, ""))

    def test_links_inside_are_neither_followed_nor_counted(self):
        (self.folder / "link").symlink_to(self.outside / "secret")
        (self.folder / "dirlink").symlink_to(self.outside, target_is_directory=True)
        # A link's own name never reaches the server, so it doesn't matter.
        (self.folder / "bad\nlink").symlink_to(self.outside / "secret")
        self.assertEqual(jobs.measure_upload(str(self.folder), True).total, 1234)

    def test_an_unsafe_name_inside_refuses_the_whole_folder(self):
        for bad in ("evil\r\nDELE x", "x‮gpj.exe", "tab\there"):
            with self.subTest(bad=bad):
                path = self.folder / "sub" / bad
                path.write_bytes(b"x")
                got = jobs.measure_upload(str(self.folder), True)
                path.unlink()
                self.assertTrue(got.problem.startswith(jobs.UPLOAD_UNSAFE_INSIDE))
                shown = got.problem[len(jobs.UPLOAD_UNSAFE_INSIDE):]
                self.assertTrue(shown.startswith("sub/"))
                self.assertFalse(any(c in shown for c in "\r\n\t‮"))

    def test_a_link_as_the_item_itself_is_refused(self):
        link = self.tmp / "link.bin"
        link.symlink_to(self.outside / "secret")
        self.assertEqual(jobs.measure_upload(str(link), False).problem, jobs.UPLOAD_LINK)
        dlink = self.tmp / "dlink"
        dlink.symlink_to(self.folder, target_is_directory=True)
        self.assertEqual(jobs.measure_upload(str(dlink), True).problem, jobs.UPLOAD_LINK)

    def test_something_missing_or_of_the_wrong_kind(self):
        missing = jobs.measure_upload(str(self.tmp / "gone"), False)
        self.assertEqual((missing.problem, missing.missing), (jobs.UPLOAD_MISSING, True))
        self.assertEqual(jobs.measure_upload(str(self.folder), False).problem, jobs.UPLOAD_NOT_PLAIN)
        self.assertEqual(jobs.measure_upload(str(self.folder / "a.bin"), True).problem,
                         jobs.UPLOAD_NOT_PLAIN)
        fifo = self.tmp / "fifo"
        os.mkfifo(fifo)
        self.assertEqual(jobs.measure_upload(str(fifo), False).problem, jobs.UPLOAD_NOT_PLAIN)


class UploadTestCase(StartTestCase):
    """JobManager with uploads.  Popen is a mock: nothing is run; lftp's
    output is written into the job's log by the test."""

    def setUp(self):
        super().setUp()
        self.settings.protocol = "ftp"
        self.settings.port = 2121
        # Signed in to that server (the password belongs to the server Settings
        # point at when it is given).
        self.manager.set_password(self.PASSWORD)
        self.src = self.tmp / "src"
        self.src.mkdir()
        self.file = self.src / "Film [2024].mkv"
        self.file.write_bytes(b"f" * 5000)
        self.folder = self.src / "Show"
        (self.folder / "s1").mkdir(parents=True)
        (self.folder / "s1" / "e1.mkv").write_bytes(b"e" * 3000)
        self.popen.return_value.poll.return_value = None
        self.staging = self.enterContext(mock.patch.object(jobs, "prepare_staging"))
        self.needs_staging = self.enterContext(
            mock.patch.object(jobs, "needs_staging", return_value=True))   # never asked
        self.repair = self.enterContext(mock.patch.object(jobs, "repair_resume_state",
                                                          wraps=jobs.repair_resume_state))
        self.finished: list[tuple[str, bool, str]] = []
        self.manager.job_finished.connect(lambda i, ok, m: self.finished.append((i, ok, m)))

    def mark(self, job: Job) -> str:
        """What lftp prints once the target is the job's, for its source now."""
        return f"{lftp.UPLOAD_STARTED_MARK} {self.manager._source_state(job)}"

    def add(self, source: Path | None = None, remote: str = "/up/Film [2024].mkv",
            is_dir: bool = False, **kw) -> Job:
        job = self.manager.add_upload(str(source or self.file), remote, is_dir, **kw)
        settle(self.manager, job)
        return job

    def run_job(self, job: Job) -> None:
        self.popen.reset_mock()
        self.popen.return_value.poll.return_value = None
        self.manager._start_due()

    def stop_lftp(self) -> None:
        """Forget the fake lftp the way _kill would (without signalling any
        pid): Pause then has nothing to stop."""
        for job_id in list(self.manager._procs):
            self.manager._procs.pop(job_id)
            self.manager._close_log(job_id)

    def lftp_says(self, job: Job, *lines: str, code: int | None) -> None:
        for handle in list(self.manager._logs.values()):
            handle.flush()
        with open(job.log_path, "a", encoding="utf-8") as fh:
            fh.write("".join(ln + "\n" for ln in lines))
        self.popen.return_value.poll.return_value = code
        self.manager._poll_running()


class AddUploadTest(UploadTestCase):
    def test_an_upload_is_measured_then_queued(self):
        job = self.manager.add_upload(str(self.file), "/up/Film [2024].mkv", False)
        self.assertIs(job.phase, Phase.SIZING)
        self.assertEqual((job.direction, job.local_source, job.remote_path, job.destination,
                          job.name, job.overwrite, job.is_dir),
                         ("upload", str(self.file), "/up/Film [2024].mkv", "/up",
                          "Film [2024].mkv", False, False))
        settle(self.manager, job)
        self.assertIs(job.phase, Phase.QUEUED)
        self.assertEqual(job.total_bytes, 5000)

    def test_the_list_shows_the_name_it_gets_on_the_server(self):
        # After "Keep both" the upload goes up as "<name> (2)"; that's its name.
        job = self.manager.add_upload(str(self.file), "/up/Film (2).mkv", False)
        self.assertEqual((job.name, job.local_name), ("Film (2).mkv", self.file.name))
        settle(self.manager, job)

    def test_a_folder_is_measured_on_the_worker_thread(self):
        real = jobs.measure_upload
        threads: list[bool] = []

        def spy(path, is_dir):
            from PySide6.QtCore import QThread
            threads.append(QThread.currentThread() is APP.thread())
            return real(path, is_dir)

        with mock.patch.object(jobs, "measure_upload", side_effect=spy):
            job = self.add(self.folder, "/up/Show", True)
        self.assertEqual(threads, [False])
        self.assertEqual(job.total_bytes, 3000)

    def test_unsafe_names_are_added_already_failed(self):
        for source, remote in ((str(self.src / "a\nb"), "/up/x"), (str(self.file), "/up/.."),
                               (str(self.file), "/up/x‮gpj"), ("relative", "/up/x")):
            with self.subTest(source=source, remote=remote), self.assertLogs(jobs.log, "WARNING"):
                job = self.manager.add_upload(source, remote, False)
                self.assertIs(job.phase, Phase.FAILED)
                self.assertEqual(job.error, jobs.UNSAFE_UPLOAD_NAME)
                self.assertIn((job.id, False, jobs.UNSAFE_UPLOAD_NAME), self.finished)

    def test_a_folder_with_an_unsafe_name_inside_fails_once_measured(self):
        (self.folder / "s1" / "x\r\nDELE y").write_bytes(b"x")
        with self.assertLogs(jobs.log, "WARNING"):
            job = self.add(self.folder, "/up/Show", True)
        self.assertIs(job.phase, Phase.FAILED)
        self.assertTrue(job.error.startswith(jobs.UPLOAD_UNSAFE_INSIDE))

    def test_a_missing_source_fails_unless_its_drive_is_just_unplugged(self):
        with self.assertLogs(jobs.log, "WARNING"):
            job = self.add(self.src / "gone.mkv", "/up/gone.mkv")
        self.assertEqual((job.phase, job.error), (Phase.FAILED, jobs.UPLOAD_MISSING))
        with mock.patch.object(jobs, "missing_drive", return_value="Media"):
            job = self.add(Path("/run/media/user/Media/film.mkv"), "/up/film.mkv")
            self.assertIs(job.phase, Phase.QUEUED)
            self.manager._start_due()
            self.assertIs(job.phase, Phase.QUEUED)
            self.assertEqual(job.waiting_reason, "Waiting for Media to be plugged in")
        self.popen.assert_not_called()

    def test_a_paused_measurement_keeps_the_job_paused(self):
        job = self.manager.add_upload(str(self.file), "/up/f.mkv", False)
        self.manager.pause(job.id)
        deadline = time.monotonic() + 3
        while job.total_bytes == 0 and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.01)
        self.assertIs(job.phase, Phase.PAUSED)
        self.assertEqual(job.total_bytes, 5000)

    def test_asking_for_a_server_size_measures_here_instead(self):
        job = self.add()
        backend = mock.Mock()
        self.manager.request_size(job, backend)
        backend.recursive_size.assert_not_called()
        settle(self.manager, job)
        self.assertIs(job.phase, Phase.QUEUED)

    def test_uploads_and_downloads_share_the_concurrency_limit(self):
        self.settings.concurrent_jobs = 2
        up1, up2 = self.add(), self.add(remote="/up/other.mkv")
        down = Job(name="d", remote_path="/data/d.mkv", is_dir=False, destination=str(self.dest))
        self.manager.jobs.append(down)
        self.manager._start_due()
        self.assertEqual([j.phase for j in (up1, up2, down)],
                         [Phase.TRANSFERRING, Phase.TRANSFERRING, Phase.QUEUED])


class StartUploadTest(UploadTestCase):
    def test_the_upload_script_goes_to_lftps_stdin(self):
        job = self.add()
        self.run_job(job)
        self.assertIs(job.phase, Phase.TRANSFERRING)
        text = self.stdin_text()
        self.assertIn('open -u "user,hunter2,\\"x" -p 2121 ftp://sftp.example.com', text)
        self.assertIn(f'find -d 0 "/up/Film [2024].mkv" && exit {lftp.UPLOAD_TAKEN_EXIT}', text)
        self.assertIn(f'put "{self.file}" -o "/up/Film [2024].mkv" && echo "ftptus-upload:" "sent" && du -b', text)
        argv = self.popen.call_args.args[0]
        self.assertFalse(any("hunter2" in a for a in argv))
        self.assertEqual(self.manager.upload_mode(job), "new")

    def test_the_log_shows_the_script_without_the_password(self):
        job = self.add()
        self.run_job(job)
        self.manager._close_log(job.id)
        text = Path(job.log_path).read_text(encoding="utf-8")
        self.assertIn('open -u "user,<password redacted>"', text)
        self.assertNotIn("hunter2", text)

    def test_replace_and_folders(self):
        job = self.add(overwrite=True)
        self.run_job(job)
        self.assertIn('rm -f "/up/Film [2024].mkv"', self.stdin_text())
        folder = self.add(self.folder, "/up/Show", True)
        self.stop_lftp()
        job.phase = Phase.DONE
        self.run_job(folder)
        self.assertIn('mkdir "/up/Show" && echo "ftptus-upload:" "started" "'
                      f'{self.manager._source_state(folder)}" && mirror -R',
                      self.stdin_text())

    def test_no_download_only_step_runs_for_an_upload(self):
        job = self.add()
        self.run_job(job)
        self.lftp_says(job, lftp.UPLOAD_STARTED_MARK, code=None)
        self.stop_lftp()
        self.manager.pause(job.id)
        self.manager.enqueue_again(job.id)
        settle(self.manager, job)
        self.needs_staging.assert_not_called()
        self.staging.assert_not_called()
        self.repair.assert_not_called()
        self.assertFalse(Path("/up").exists())                  # nothing made here for it
        self.assertFalse(job.resume_dir.exists())
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_a_source_that_vanished_fails_without_lftp(self):
        job = self.add()
        self.file.unlink()
        with self.assertLogs(jobs.log, "WARNING"):
            self.run_job(job)
        self.assertEqual((job.phase, job.error), (Phase.FAILED, jobs.UPLOAD_MISSING))
        self.popen.assert_not_called()


class UploadOutcomeTest(UploadTestCase):
    def setUp(self):
        super().setUp()
        self.job = self.add()
        self.run_job(self.job)

    def du(self, size: int) -> str:
        return f"{size}\t/up/Film [2024].mkv"

    def test_success_when_the_server_has_every_byte(self):
        self.lftp_says(self.job, lftp.UPLOAD_STARTED_MARK, self.du(5000), code=0)
        self.assertIs(self.job.phase, Phase.DONE)
        self.assertEqual(self.job.done_bytes, 5000)
        self.assertIn((self.job.id, True, ""), self.finished)

    def test_a_name_taken_meanwhile(self):
        with self.assertLogs(jobs.log, "WARNING"):
            self.lftp_says(self.job, "/up/Film [2024].mkv", code=lftp.UPLOAD_TAKEN_EXIT)
        self.assertEqual((self.job.phase, self.job.error), (Phase.FAILED, jobs.UPLOAD_TAKEN))

    def test_the_failure_message_is_lftps_words_not_the_script(self):
        with self.assertLogs(jobs.log, "WARNING"):
            self.lftp_says(self.job, "find: Access failed: 550 No such file or directory. (/up/x)",
                           lftp.UPLOAD_STARTED_MARK,
                           "put: /src/x: Access failed: 553 Not enough privileges.", code=1)
        self.assertEqual(self.job.error, "lftp exited with status 1. "
                                         "put: /src/x: Access failed: 553 Not enough privileges.")

    def test_a_short_upload_sends_the_rest_then_gives_up(self):
        for attempt in range(jobs.SHORT_RETRIES):
            with self.assertLogs(jobs.log, "WARNING"):
                self.lftp_says(self.job, self.mark(self.job), self.du(4096), code=0)
            settle(self.manager, self.job)
            self.assertIs(self.job.phase, Phase.QUEUED, attempt)
            self.run_job(self.job)
            self.assertIn('put -c "', self.stdin_text())          # carries on from the server's size
        with self.assertLogs(jobs.log, "WARNING"):
            self.lftp_says(self.job, self.du(4096), code=0)
        self.assertEqual((self.job.phase, self.job.error), (Phase.FAILED, jobs.UPLOAD_SIZE_DIFFERS))

    def test_a_bigger_file_on_the_server_fails_at_once(self):
        with self.assertLogs(jobs.log, "WARNING"):
            self.lftp_says(self.job, lftp.UPLOAD_STARTED_MARK, self.du(9999), code=0)
        self.assertEqual((self.job.phase, self.job.error), (Phase.FAILED, jobs.UPLOAD_SIZE_DIFFERS))

    def resume(self) -> None:
        self.stop_lftp()
        self.manager.pause(self.job.id)
        self.manager.enqueue_again(self.job.id)
        settle(self.manager, self.job)
        self.run_job(self.job)

    def test_continuing_what_the_server_already_has_restarts_it_once(self):
        self.lftp_says(self.job, self.mark(self.job), code=None)
        self.resume()
        self.assertEqual(self.manager._upload_modes[self.job.id], "continue")
        self.lftp_says(self.job, f"put: {self.file}: file size increased during transfer", code=1)
        settle(self.manager, self.job)
        self.run_job(self.job)
        self.assertEqual(self.manager._upload_modes[self.job.id], "restart")
        text = self.stdin_text()
        self.assertIn('\nrm -f "/up/Film [2024].mkv"\n', text)
        self.assertIn(f'\nput "{self.file}" -o', text)
        self.assertNotIn(f"exit {lftp.UPLOAD_TAKEN_EXIT}", text)
        # A second time it is a real failure.
        self.resume()
        with self.assertLogs(jobs.log, "WARNING"):
            self.lftp_says(self.job, f"put: {self.file}: file size increased during transfer",
                           code=1)
        self.assertIs(self.job.phase, Phase.FAILED)


class UploadControlTest(UploadTestCase):
    def test_pause_stops_lftp_and_resume_measures_then_continues(self):
        job = self.add()
        self.run_job(job)
        self.lftp_says(job, self.mark(job), code=None)
        with mock.patch.object(jobs.os, "getpgid", return_value=4_242_424), \
                mock.patch.object(jobs.os, "killpg") as killpg:
            self.manager.pause(job.id)
        killpg.assert_called_once()
        self.assertIs(job.phase, Phase.PAUSED)
        self.manager.enqueue_again(job.id)
        self.assertIs(job.phase, Phase.SIZING)
        settle(self.manager, job)
        self.run_job(job)
        self.assertIn('put -c "', self.stdin_text())
        self.assertNotIn("find -d 0", self.stdin_text())

    def test_before_the_target_is_ours_a_resume_checks_the_name_again(self):
        job = self.add()
        self.run_job(job)
        self.stop_lftp()
        self.manager.pause(job.id)                # stopped while still connecting
        self.manager.enqueue_again(job.id)
        settle(self.manager, job)
        self.run_job(job)
        self.assertIn("find -d 0", self.stdin_text())

    def test_cancel_and_resume(self):
        job = self.add()
        self.run_job(job)
        self.stop_lftp()
        self.manager.cancel(job.id)
        self.assertIs(job.phase, Phase.CANCELLED)
        self.manager.retry_all()
        self.assertIs(job.phase, Phase.CANCELLED)          # retry_all is for failed jobs
        self.manager.resume_all()
        settle(self.manager, job)
        self.assertIs(job.phase, Phase.QUEUED)

    def test_quit_and_restart_keep_the_uploads_place(self):
        job = self.add()
        self.run_job(job)
        self.lftp_says(job, self.mark(job), code=None)
        job.done_bytes = 2500
        self.stop_lftp()
        self.manager.shutdown()
        revived = JobManager(self.settings)
        self.addCleanup(revived.shutdown)
        with mock.patch.object(jobs, "scan_payload") as scan:
            revived.load()
        scan.assert_not_called()                   # nothing local is measured for an upload
        again = revived.find(job.id)
        self.assertEqual((again.phase, again.done_bytes, again.direction),
                         (Phase.PAUSED, 2500, "upload"))
        self.assertEqual(revived.upload_mode(again), "continue")

    def test_removing_an_upload_forgets_it(self):
        job = self.add()
        self.run_job(job)
        self.lftp_says(job, self.mark(job), code=None)
        self.stop_lftp()
        self.manager.pause(job.id)
        self.assertEqual(self.manager.upload_mode(job), "continue")
        self.manager.remove(job.id)
        self.assertNotIn(job.id, self.manager._source_states)
        self.assertFalse(Path(job.log_path).exists())

    def test_progress_comes_from_the_meter_and_is_capped_at_the_total(self):
        job = self.add()
        self.run_job(job)
        meter = mock.Mock()
        meter.sample.return_value = 999_999
        self.manager._upload_meters[job.id] = meter
        with mock.patch.object(jobs, "count_ftp_connections", return_value=1) as count:
            self.manager._poll_running()
        self.assertEqual((job.done_bytes, job.connections), (5000, 1))
        count.assert_called_once_with(4_242_424, 2121)


# ---- phase 2: audit fixes --------------------------------------------------------------
class ServerIdentityTest(StartTestCase):
    """Item 1: a job belongs to the server it was queued for, and gets only
    that server's password."""

    def setUp(self):
        super().setUp()
        self.settings.protocol, self.settings.host = "ftp", "ftp.example.com"
        self.settings.user, self.settings.port = "alice", 21
        self.manager.set_password("alice-secret")

    def queue(self) -> Job:
        return self.manager.add("Movie.mkv", "/pub/Movie.mkv", False, str(self.dest))

    def test_a_job_remembers_its_server_and_keeps_it_across_a_restart(self):
        job = self.queue()
        self.assertEqual((job.protocol, job.host, job.port, job.user),
                         ("ftp", "ftp.example.com", 21, "alice"))
        again = json_round_trip(job)
        self.assertEqual((again.protocol, again.host, again.port, again.user),
                         ("ftp", "ftp.example.com", 21, "alice"))

    def test_switching_servers_never_sends_one_servers_password_to_another(self):
        job = self.queue()
        # The proof from the audit: the person switches server in Settings
        # (the same Settings object) while the job is queued.
        self.settings.host, self.settings.user = "ftp.other.example", "bob"
        self.manager._start_due()
        self.popen.assert_not_called()
        self.assertIs(job.phase, Phase.QUEUED)
        self.assertEqual(job.waiting_reason, "Waiting for a connection to ftp.example.com")
        # Signed in to the other server: still not this job's.
        self.manager.set_password("bob-secret")
        self.manager._start_due()
        self.popen.assert_not_called()
        # Back on the job's own server, signed in again: it starts, with that password.
        self.settings.host, self.settings.user = "ftp.example.com", "alice"
        self.manager.set_password("alice-secret")
        self.manager._start_due()
        self.assertIs(job.phase, Phase.DOWNLOADING)
        self.assertIn('open -u "alice,alice-secret" -p 21 ftp://ftp.example.com', self.stdin_text())
        self.assertNotIn("bob", self.stdin_text())
        self.assertEqual(job.waiting_reason, "")

    def test_after_set_password_none_a_job_that_needs_one_waits(self):
        job = self.queue()
        self.manager.set_password(None)
        self.manager._start_due()
        self.popen.assert_not_called()
        self.assertEqual(job.waiting_reason, "Waiting for you to sign in to ftp.example.com")
        self.manager.set_password("alice-secret")
        self.manager._start_due()
        self.assertIs(job.phase, Phase.DOWNLOADING)

    def test_changed_details_without_set_password_none_still_never_reuse_it(self):
        self.settings.port = 2121                    # same host, another server
        job = self.queue()                           # queued for :2121
        self.manager._start_due()
        self.popen.assert_not_called()
        self.assertEqual(job.waiting_reason, "Waiting for you to sign in to ftp.example.com")

    def test_sftp_with_a_key_needs_no_password(self):
        self.settings.protocol, self.settings.port = "sftp", 22
        self.manager.set_password(None)
        job = self.queue()
        self.manager._start_due()
        self.assertIs(job.phase, Phase.DOWNLOADING)
        self.assertIn('open -u "alice," -p 22 sftp://ftp.example.com', self.stdin_text())
        self.settings.auth_mode = "password"
        other = self.queue()
        self.manager._start_due()
        self.assertEqual(other.waiting_reason, "Waiting for you to sign in to ftp.example.com")

    def test_a_guest_ftp_server_needs_no_password(self):
        self.settings.user = "anonymous"
        self.manager.set_password(None)
        job = self.queue()
        self.manager._start_due()
        self.assertIs(job.phase, Phase.DOWNLOADING)
        self.assertEqual(job.waiting_reason, "")
        self.assertIn('open -u "anonymous,anonymous@" -p 21 ftp://ftp.example.com',
                      self.stdin_text())

    def test_the_same_server_written_differently_is_the_same(self):
        self.assertEqual(jobs.server_key("sftp", "[2001:DB8::1]", 22, "u"),
                         jobs.server_key("sftp", "2001:db8::1", "22", "u"))
        self.assertNotEqual(jobs.server_key("sftp", "h", 22, "u"), jobs.server_key("ftp", "h", 22, "u"))

    def test_a_queue_saved_before_jobs_knew_their_server_is_the_current_one(self):
        queue_file = self.tmp / "queue.json"
        raw = Job(name="old", remote_path="/pub/old.mkv", is_dir=False,
                  destination=str(self.dest)).to_dict()
        for key in ("protocol", "host", "port", "user"):
            del raw[key]
        queue_file.write_text(json.dumps({"version": 1, "jobs": [raw]}), encoding="utf-8")
        revived = JobManager(self.settings)
        self.addCleanup(revived.shutdown)
        revived.load()
        self.assertEqual(revived.jobs[0].server_key, jobs.server_key("ftp", "ftp.example.com", 21,
                                                                     "alice"))

    def test_uploads_belong_to_their_server_too(self):
        src = self.tmp / "a.bin"
        src.write_bytes(b"x")
        job = self.manager.add_upload(str(src), "/up/a.bin", False)
        settle(self.manager, job)
        self.settings.host = "ftp.other.example"
        self.manager._start_due()
        self.popen.assert_not_called()
        self.assertEqual(job.waiting_reason, "Waiting for a connection to ftp.example.com")


class CurrentTuningTest(StartTestCase):
    """Item 2: Settings › Advanced as they are when a job (re)starts."""

    def test_lowering_connections_per_file_applies_on_try_again(self):
        job = self.manager.add("Big.mkv", "/data/Big.mkv", False, str(self.dest))
        self.assertEqual(job.segments, 16)
        self.settings.segments, self.settings.parallel_files = 4, 5
        self.manager._start_due()
        self.assertIn('pget -c -n 4 "/data/Big.mkv"', self.stdin_text())
        self.assertEqual((job.segments, job.parallel), (4, 5))

    def test_folders_and_uploads_too(self):
        self.settings.segments, self.settings.parallel_files = 3, 7
        self.start(name="Show", remote_path="/data/Show", is_dir=True)
        self.assertIn("mirror -c --parallel=7 --use-pget-n=3 ", self.stdin_text())


class StagingCleanupTest(unittest.TestCase):
    """Item 3: a staged download taken off the list takes its partial data
    in the staging area with it; startup prunes folders no job owns."""

    def setUp(self):
        self.tmp = temp_dir(self)
        self.root = self.tmp / "staging"
        self.root.mkdir(mode=0o700)
        for name, value in (("QUEUE_FILE", self.tmp / "queue.json"), ("LOG_DIR", self.tmp / "logs"),
                            ("RESUME_DIR", self.tmp / "resume")):
            self.enterContext(mock.patch.object(jobs, name, value))
        self.settings = Settings(staging_dir=str(self.root))
        self.manager = JobManager(self.settings)
        self.addCleanup(self.manager.shutdown)

    def staged_job(self, phase: Phase = Phase.PAUSED) -> Job:
        job = Job(name="f", remote_path="/data/f.mkv", is_dir=False, destination=str(self.tmp),
                  use_staging=True, staging_root=str(self.root))
        job.phase = phase
        self.assertEqual(prepare_staging(self.root, job.work_dir), "")
        (job.work_dir / "f.mkv").write_bytes(b"partial" * 1000)
        self.manager.jobs.append(job)
        return job

    def test_removing_a_paused_failed_or_cancelled_staged_download_deletes_its_folder(self):
        for phase in (Phase.PAUSED, Phase.FAILED, Phase.CANCELLED):
            with self.subTest(phase=phase):
                job = self.staged_job(phase)
                self.manager.remove(job.id)
                self.assertFalse(os.path.lexists(job.work_dir))
        self.assertTrue(self.root.is_dir())

    def test_only_a_real_private_folder_of_the_job_is_deleted(self):
        outside = self.tmp / "outside"
        outside.mkdir(mode=0o700)
        (outside / "keep").write_text("mine", encoding="utf-8")
        job_id = "abcdef123456"
        (self.root / job_id).symlink_to(outside, target_is_directory=True)
        self.assertFalse(jobs.remove_job_staging(str(self.root), job_id))
        self.assertTrue((outside / "keep").exists())
        loose = self.root / "fedcba654321"
        loose.mkdir(mode=0o755)                  # not made by prepare_staging
        self.assertFalse(jobs.remove_job_staging(str(self.root), loose.name))
        self.assertTrue(loose.exists())
        for bad in ("../x", "", "a/b"):
            self.assertFalse(jobs.remove_job_staging(str(self.root), bad))
        self.assertFalse(jobs.remove_job_staging("relative", job_id))

    def test_startup_prunes_staging_folders_no_job_owns(self):
        listed = self.staged_job()
        orphan = self.root / "0123456789ab"
        orphan.mkdir(mode=0o700)
        (orphan / "x").write_bytes(b"x")
        other = self.root / "My Stuff"
        other.mkdir(mode=0o700)
        self.manager.save()
        revived = JobManager(self.settings)
        self.addCleanup(revived.shutdown)
        revived.load()
        self.assertFalse(orphan.exists())
        self.assertTrue(listed.work_dir.exists())
        self.assertTrue(other.exists())


class MoverDrainingTest(unittest.TestCase):
    """Item 4: Pause/Remove/Quit during a move never wait on the GUI thread;
    a stopped mover is waited for only at shutdown."""

    def setUp(self):
        tmp = temp_dir(self)
        for name, value in (("QUEUE_FILE", tmp / "queue.json"), ("LOG_DIR", tmp / "logs"),
                            ("RESUME_DIR", tmp / "resume")):
            self.enterContext(mock.patch.object(jobs, name, value))
        self.release = __import__("threading").Event()

        def slow_move(src, dst, on_bytes, is_cancelled, casefold=None, renamed=None,
                      tag=""):
            # One long write on a slow drive: cancel is only seen afterwards.
            self.release.wait(10)
            return (not is_cancelled(), dst.name)

        self.enterContext(mock.patch.object(jobs, "move_payload", slow_move))
        self.manager = JobManager(Settings())
        self.manager._timer.stop()
        self.addCleanup(self.cleanup)
        dest = tmp / "dest"
        dest.mkdir()
        self.job = Job(name="f.mkv", remote_path="/data/f.mkv", is_dir=False, destination=str(dest),
                       use_staging=True, staging_root=str(tmp / "staging"))
        self.job.work_dir.mkdir(parents=True)
        self.job.staged_payload.write_bytes(b"m" * 1000)
        self.manager.jobs.append(self.job)

    def cleanup(self):
        self.release.set()
        self.manager.shutdown()

    def start_move(self) -> MoveWorker:
        self.manager._after_download(self.job)
        mover = self.manager._movers[self.job.id]
        time.sleep(0.05)
        self.assertTrue(mover.isRunning())
        return mover

    def test_pause_returns_at_once_and_the_job_waits_for_the_mover(self):
        mover = self.start_move()
        started = time.monotonic()
        self.manager.pause(self.job.id)
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertIs(self.job.phase, Phase.PAUSED)
        self.assertIn(self.job.id, self.manager._draining)
        self.manager.enqueue_again(self.job.id)
        self.manager._start_due()
        self.assertIs(self.job.phase, Phase.QUEUED)
        self.assertEqual(self.job.waiting_reason, "Waiting for the stopped move to finish")
        self.release.set()
        self.assertTrue(mover.wait(5000))
        deadline = time.monotonic() + 3
        while self.job.id in self.manager._draining and time.monotonic() < deadline:
            QCoreApplication.processEvents()
        self.assertNotIn(self.job.id, self.manager._draining)

    def test_shutdown_waits_for_a_stopped_mover(self):
        mover = self.start_move()
        self.manager.pause(self.job.id)
        threading = __import__("threading")
        threading.Timer(0.3, self.release.set).start()
        self.manager.shutdown()
        self.assertTrue(mover.isFinished())
        self.assertEqual(self.manager._draining, {})

    def test_a_stopped_movers_last_words_dont_touch_the_new_mover(self):
        old = self.start_move()
        self.manager.pause(self.job.id)
        new = MoveWorker(self.job, self.manager)
        self.manager._movers[self.job.id] = new
        self.job.phase = Phase.MOVING
        old.finished_error.emit(self.job.id, "Cancelled during move.")   # direct: sender is old
        old.progressed.emit(self.job.id, 999)
        self.assertIs(self.manager._movers.get(self.job.id), new)
        self.assertIs(self.job.phase, Phase.MOVING)
        self.assertNotEqual(self.job.move_done, 999)
        self.manager._movers.pop(self.job.id)
        new.deleteLater()

    def test_a_stopped_mover_that_finished_anyway_completes_the_job(self):
        old = self.start_move()
        self.manager.pause(self.job.id)
        old.finished_ok.emit(self.job.id)
        self.assertIs(self.job.phase, Phase.DONE)


class MoveCancelAndSyncTest(MoveTestCase):
    def test_a_cancel_after_the_last_chunk_skips_the_final_sync(self):
        # Pause lands after the last chunk was written: the move looks once on
        # the way in, once more for the file, then before each of the 6 reads
        # and the one that finds the end; the next look, before the final
        # fsync, sees it, and no long fsync follows.
        calls = [0]

        def cancelled() -> bool:
            calls[0] += 1
            return calls[0] > 1 + 1 + 6 + 1

        with mock.patch.object(jobs.os, "fsync", wraps=os.fsync) as fsync:
            done = _move_tree(self.payload / "big.bin", self.landed, self.reports.append, cancelled)
        self.assertFalse(done)
        fsync.assert_not_called()
        self.assertEqual(self.part_files(), [])
        self.assertTrue((self.payload / "big.bin").exists())

    def test_big_files_are_synced_as_they_go(self):
        self.enterContext(mock.patch.object(jobs, "MOVE_SYNC_CHUNKS", 2))
        with mock.patch.object(jobs, "sync_data", wraps=jobs.sync_data) as fdatasync:
            self.assertTrue(self.move())
        self.assertGreaterEqual(fdatasync.call_count, 2)


class StagedSpaceTest(StartTestCase):
    """Item 5: a resumed staged download needs what's left in staging, but all
    of it at the destination (the move brings everything over)."""

    STAGING = True

    def test_the_destination_must_hold_the_whole_download(self):
        GB = 1024 ** 3
        free = {"dest": 10 * GB, "staging": 500 * GB}
        with mock.patch.object(jobs, "free_bytes",
                               side_effect=lambda p: free["dest"] if "dest" in str(p) else free["staging"]), \
                mock.patch.object(jobs, "same_filesystem", return_value=False), \
                self.assertLogs(jobs.log, "WARNING"):
            job = self.start(total_bytes=100 * GB, done_bytes=95 * GB)
        self.assertIs(job.phase, Phase.FAILED)
        self.assertTrue(job.error.startswith("Destination ("), job.error)
        self.assertIn("is needed", job.error)
        self.popen.assert_not_called()

    def test_staging_needs_only_what_is_left(self):
        GB = 1024 ** 3
        with mock.patch.object(jobs, "free_bytes",
                               side_effect=lambda p: 200 * GB if "dest" in str(p) else 6 * GB), \
                mock.patch.object(jobs, "same_filesystem", return_value=False):
            job = self.start(total_bytes=100 * GB, done_bytes=95 * GB)
        self.assertIs(job.phase, Phase.DOWNLOADING)


class CarryOnWhereThePartialIsTest(StartTestCase):
    """A job that ran before keeps writing where its partial download is,
    even if the staging rule now says otherwise (seen on a Mac: a newer
    version staged SMB shares, and an 11 GB download 10 GB in started again
    from nothing, leaving the partial file under the real name)."""

    STAGING = True                      # the rule now: prepare in staging

    def ran_before(self, **extra):
        log = self.tmp / "old.log"
        log.write_text("", encoding="utf-8")
        args = dict(log_path=str(log), use_staging=False, staging_root="", done_bytes=10)
        args.update(extra)
        return args

    def test_a_partial_download_at_the_destination_carries_on_there(self):
        (self.dest / "b.mkv").write_bytes(b"x" * 10)
        (self.dest / ("b.mkv" + jobs._STATUS)).write_text(
            "size=20\n0.pos=10\n0.limit=20\n", encoding="utf-8")
        with self.assertLogs(jobs.log, "INFO") as logs:
            job = self.start(**self.ran_before())
            self.listed(job)
        self.assertFalse(job.use_staging)
        self.assertIn(f'-o "{self.dest}/b.mkv"', self.stdin_text())
        self.assertIn("carrying on at the destination", "\n".join(logs.output))

    def listed(self, job) -> None:
        """The listing that comes before carrying on has ended."""
        self.manager._listings[job.id].write_text(
            "-rw-r--r--  1/1  20 2024-01-02 03:04:05 /data/b.mkv\n", encoding="utf-8")
        self.popen.return_value.poll.return_value = 0
        self.manager._poll_running()

    def test_only_the_status_file_is_not_enough(self):
        (self.dest / ("b.mkv" + jobs._STATUS)).write_text(
            "size=20\n0.pos=10\n0.limit=20\n", encoding="utf-8")
        job = self.start(**self.ran_before())
        self.assertTrue(job.use_staging)            # there is nothing to carry on

    def test_a_file_without_a_sign_of_lftp_is_not_a_partial_download(self):
        (self.dest / "b.mkv").write_bytes(b"x" * 10)
        job = self.start(**self.ran_before())
        self.assertTrue(job.use_staging)

    def test_nothing_there_follows_the_rule(self):
        job = self.start(**self.ran_before())
        self.assertTrue(job.use_staging)
        self.assertIn(f'-o "{self.tmp / "staging" / job.id}/b.mkv"', self.stdin_text())

    def test_a_job_that_never_ran_follows_the_rule(self):
        (self.dest / "b.mkv").write_bytes(b"someone else's")
        job = self.start(use_staging=False)
        self.assertTrue(job.use_staging)

    def test_never_kept_writing_into_a_folder_others_can_change(self):
        (self.dest / "b.mkv").write_bytes(b"x" * 10)
        with mock.patch.object(jobs, "shared_folder", return_value=True), \
                self.assertLogs(jobs.log, "INFO"):
            job = self.start(**self.ran_before())
        self.assertTrue(job.use_staging)

    def test_a_partial_in_the_staging_folder_stays_there(self):
        old_root = self.tmp / "old-staging"
        with mock.patch.object(jobs, "needs_staging", return_value=False):
            job = Job(name="b.mkv", remote_path="/data/b.mkv", is_dir=False,
                      destination=str(self.dest), **self.ran_before(
                          use_staging=True, staging_root=str(old_root)))
            (old_root / job.id).mkdir(parents=True, mode=0o700)
            (old_root / job.id / "b.mkv").write_bytes(b"x" * 10)
            self.manager.jobs.append(job)
            job.phase = Phase.PAUSED
            self.manager.enqueue_again(job.id)
            self.manager._start_due()
        self.listed(job)
        self.assertTrue(job.use_staging)
        self.assertEqual(job.staging_root, str(old_root))
        self.assertIn(f'-o "{old_root / job.id}/b.mkv"', self.stdin_text())


class ReadOnlyDriveTest(StartTestCase):
    """A destination on a read-only drive (a Mac's NTFS) fails at once, not
    after the whole download has been prepared (found on a disk image)."""

    STAGING = True

    def test_fails_before_anything_is_downloaded(self):
        with mock.patch.object(jobs, "read_only", return_value=True) as ro, \
                self.assertLogs(jobs.log, "WARNING"):
            job = self.start()
        ro.assert_called_with(str(self.dest))
        self.assertIs(job.phase, Phase.FAILED)
        self.assertEqual(job.error, jobs.READ_ONLY_DRIVE)
        self.popen.assert_not_called()
        self.assertFalse((self.tmp / "staging").exists())

    def test_a_writable_drive_starts(self):
        with mock.patch.object(jobs, "read_only", return_value=False):
            job = self.start()
        self.assertIs(job.phase, Phase.DOWNLOADING)


class QueueLoaderTest(unittest.TestCase):
    """Item 6: a damaged queue file never stops the app starting, and one bad
    entry doesn't cost the others."""

    def setUp(self):
        self.tmp = temp_dir(self)
        self.queue_file = self.tmp / "queue.json"
        for name, value in (("QUEUE_FILE", self.queue_file), ("LOG_DIR", self.tmp / "logs"),
                            ("RESUME_DIR", self.tmp / "resume")):
            self.enterContext(mock.patch.object(jobs, name, value))

    def load(self, payload) -> JobManager:
        text = payload if isinstance(payload, str) else json.dumps(payload)
        self.queue_file.write_text(text, encoding="utf-8")
        manager = JobManager(Settings(host="sftp.example.com", user="user"))
        self.addCleanup(manager.shutdown)
        with self.assertLogs(jobs.log, "WARNING"):
            manager.load()
        return manager

    def good(self, **kw) -> dict:
        raw = Job(name="good", remote_path="/good", is_dir=False, destination="/srv/test").to_dict()
        raw.update(kw)
        return raw

    def test_the_audits_entries_load_or_are_left_out_without_a_crash(self):
        manager = self.load({"version": 1, "jobs": [
            {"id": "abc", "name": "x", "remote_path": "/x", "is_dir": False, "destination": None,
             "phase": "Paused"},
            self.good(id="ok1"),
            {"id": "bad", "remote_path": "/no-name", "is_dir": False, "destination": "/tmp"},
        ]})
        self.assertEqual([j.id for j in manager.jobs], ["ok1", "bad"])
        self.assertEqual(manager.jobs[1].name, "no-name")               # derived, not dropped
        self.assertTrue(self.queue_file.with_name("queue.json.bad").exists())

    def test_wrong_types_fall_back_to_defaults(self):
        manager = self.load({"version": 1, "jobs": [self.good(
            total_bytes="lots", done_bytes=-5, segments=0, parallel=True, port=99999,
            error=7, created_at="yesterday", phase=["x"], use_staging="yes"), {},
            self.good(id="smb1", protocol="smb")]})        # a server it can't know: left out
        self.assertEqual(len(manager.jobs), 1)
        job = manager.jobs[0]
        self.assertEqual((job.total_bytes, job.done_bytes, job.segments, job.parallel, job.error),
                         (0, 0, 16, 2, ""))
        self.assertIs(job.phase, Phase.PAUSED)
        self.assertFalse(job.use_staging)
        self.assertEqual(job.port, 0)

    def test_out_of_range_numbers_do_not_discard_a_valid_job(self):
        job = Job.from_dict(self.good(created_at=10**400, done_bytes=10**400))
        self.assertEqual(job.done_bytes, 0)
        self.assertGreater(job.created_at, 0)

    def test_upload_entries_are_checked_like_new_uploads(self):
        up = dict(self.good(), direction="upload", remote_path="/up/a", local_source="/home/user/a")
        manager = self.load({"version": 1, "jobs": [
            dict(up, id="u1", overwrite="true"),
            dict(up, id="u2", local_source="relative/a"),
            dict(up, id="u3", local_source="/home/user/a\nb"),
            dict(up, id="u4", overwrite=True),
            dict(self.good(id="d1"), direction="sideways", overwrite=True, local_source="/x"),
        ]})
        self.assertEqual([j.id for j in manager.jobs], ["u1", "u4", "d1"])
        self.assertEqual([j.overwrite for j in manager.jobs], [False, True, False])
        self.assertEqual(manager.jobs[2].direction, "download")
        self.assertEqual(manager.jobs[2].local_source, "")

    def test_an_unreadable_file_is_kept_aside_and_the_queue_starts_empty(self):
        for text in ("{not json", "[1, 2]", '{"jobs": {"a": 1}}', "\x00\xff",
                     "[" * 2000 + "]" * 2000):
            with self.subTest(text=text):
                manager = self.load(text)
                self.assertEqual(manager.jobs, [])
                self.assertEqual(self.queue_file.with_name("queue.json.bad").read_text(
                    encoding="utf-8"), text)


class UnsafeNamesInsideDownloadsTest(unittest.TestCase):
    """Item 8: lftp writes what is inside a downloaded folder exactly as the
    server names it; afterwards nothing that could be misused is left."""

    def setUp(self):
        self.tmp = temp_dir(self)
        if not takes_undecodable_names(self.tmp):
            self.skipTest("this filesystem refuses names that aren't UTF-8")
        self.root = self.tmp / "Show"
        (self.root / "sub\tdir").mkdir(parents=True)
        self.outside = self.tmp / "outside.txt"
        self.outside.write_text("keep", encoding="utf-8")
        for name in ("a\nb.txt", "invoice‮gpj.exe", "esc\x1b]0;x\x07.txt", "a_b.txt",
                     "fine.txt"):
            (self.root / name).write_bytes(name.encode("utf-8", "surrogateescape"))
        (self.root / "sub\tdir" / "x\ry").write_bytes(b"deep")
        os.symlink(self.outside, os.fsencode(self.root) + b"/link\x1b")
        with open(os.fsencode(self.root) + b"/bad\xff.txt", "wb") as fh:
            fh.write(b"latin-1")

    def test_every_unsafe_name_is_renamed_to_a_safe_visible_one(self):
        renamed = jobs.make_names_safe(self.root)
        names = sorted(p.name for p in self.root.rglob("*"))
        for name in names:
            self.assertTrue(jobs.is_safe_remote_name(name), repr(name))
        self.assertIn("a_b (2).txt", names)                  # kept unique: a_b.txt was there
        self.assertIn("a_b.txt", names)
        self.assertIn("invoice_gpj.exe", names)
        self.assertIn("bad�.txt", names)
        self.assertIn("x_y", names)
        self.assertIn("sub_dir", names)
        self.assertEqual((self.root / "sub_dir" / "x_y").read_bytes(), b"deep")
        self.assertEqual((self.root / "a_b.txt").read_bytes(), b"a_b.txt")    # theirs untouched
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep")      # link not followed
        self.assertTrue((self.root / "link_").is_symlink())
        self.assertEqual(len(renamed), 7)
        for old, new in renamed:
            self.assertFalse(any(c in old for c in "\n\r\t\x1b‮"), old)

    def test_a_finished_download_is_cleaned_up_and_says_so(self):
        for name, value in (("QUEUE_FILE", self.tmp / "queue.json"), ("LOG_DIR", self.tmp / "logs"),
                            ("RESUME_DIR", self.tmp / "resume")):
            self.enterContext(mock.patch.object(jobs, name, value))
        manager = JobManager(Settings())
        self.addCleanup(manager.shutdown)
        job = Job(name="Show", remote_path="/data/Show", is_dir=True, destination=str(self.tmp))
        manager.jobs.append(job)
        with self.assertLogs(jobs.log, "WARNING"):
            manager._after_download(job)
        self.assertIs(job.phase, Phase.DONE)
        self.assertTrue(job.note.startswith("7 names inside had characters that could be misused"))
        self.assertEqual(job.note.count("→"), 3)
        self.assertTrue(job.note.endswith(" and 4 more."))
        self.assertFalse(any(c in job.note for c in "\n\r\t\x1b\x07‮"))
        self.assertEqual(json_round_trip(job).note, job.note)


class SharedDestinationTest(unittest.TestCase):
    """Item 10: a folder others can change is downloaded into through the
    staging folder, and the move never follows a link planted there."""

    def setUp(self):
        self.tmp = temp_dir(self)
        self.enterContext(mock.patch.object(jobs, "QUEUE_FILE", self.tmp / "queue.json"))
        self.enterContext(mock.patch.object(jobs, "needs_staging", return_value=False))
        self.manager = JobManager(Settings(staging_dir=str(self.tmp / "staging")))
        self.addCleanup(self.manager.shutdown)

    def test_a_folder_anyone_can_write_to_is_staged(self):
        shared = self.tmp / "shared"
        shared.mkdir()
        os.chmod(shared, 0o777)
        with self.assertLogs(jobs.log, "INFO"):
            job = self.manager.add("f", "/data/f.mkv", False, str(shared))
        self.assertTrue(job.use_staging)
        mine = self.tmp / "mine"
        mine.mkdir(mode=0o755)
        self.assertFalse(self.manager.add("f", "/data/f.mkv", False, str(mine)).use_staging)
        self.assertFalse(jobs.shared_folder(mine / "not" / "made" / "yet"))
        self.assertTrue(jobs.shared_folder(shared / "not" / "made" / "yet"))

    def test_group_writable_counts_unless_the_group_is_the_users_own(self):
        group = self.tmp / "group"
        group.mkdir()
        os.chmod(group, 0o770)
        with mock.patch.object(jobs, "_private_group", return_value=False):
            self.assertTrue(jobs.shared_folder(group))
        with mock.patch.object(jobs, "_private_group", return_value=True):
            self.assertFalse(jobs.shared_folder(group))

    def test_a_folder_of_another_user_is_staged(self):
        mine = self.tmp / "theirs"
        mine.mkdir(mode=0o755)
        with mock.patch.object(jobs.os, "getuid", return_value=os.getuid() + 1):
            self.assertTrue(jobs.shared_folder(mine))


class MoveKeepsBothTest(MoveTestCase):
    """Items 10 and 11: the move goes through directory descriptors, replaces
    nothing that is already there, and ignores case on FAT/exFAT/NTFS."""

    def file_move(self, casefold: bool = False):
        src = self.payload / "big.bin"
        return jobs.move_payload(src, self.destination / "big.bin", self.reports.append,
                                 lambda: False, casefold)

    def test_a_different_file_with_the_name_is_kept_and_ours_saved_beside_it(self):
        (self.destination / "big.bin").write_bytes(b"theirs")
        done, name = self.file_move()
        self.assertEqual((done, name), (True, "big (2).bin"))
        self.assertEqual((self.destination / "big.bin").read_bytes(), b"theirs")
        self.assertEqual((self.destination / "big (2).bin").read_bytes(), self.big)

    def test_names_are_compared_without_case_on_fat_like_filesystems(self):
        (self.destination / "BIG.BIN").write_bytes(b"theirs")
        done, name = self.file_move(casefold=True)
        self.assertEqual(name, "big (2).bin")
        self.assertEqual((self.destination / "BIG.BIN").read_bytes(), b"theirs")

    def test_our_own_copy_from_a_stopped_move_isnt_duplicated(self):
        src = self.payload / "big.bin"
        (self.destination / "big.bin").write_bytes(self.big)
        st = src.stat()
        os.utime(self.destination / "big.bin", ns=(st.st_atime_ns, st.st_mtime_ns))
        done, name = self.file_move()
        self.assertEqual((done, name), (True, "big.bin"))
        self.assertFalse(src.exists())
        self.assertEqual(sorted(p.name for p in self.destination.iterdir()), ["big.bin"])

    def test_one_filesystem_moves_keep_both_too(self):
        self.same_fs.return_value = True
        (self.destination / "big.bin").write_bytes(b"theirs")
        done, name = self.file_move()
        self.assertEqual(name, "big (2).bin")
        self.assertEqual((self.destination / "big.bin").read_bytes(), b"theirs")

    def test_a_link_planted_inside_a_folder_being_merged_is_refused(self):
        (self.landed / "nested").mkdir(parents=True)
        os.rmdir(self.landed / "nested")
        (self.landed / "nested").symlink_to(self.outside, target_is_directory=True)
        with self.assertRaises(OSError):
            self.move()
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), ["secret.txt"])

    def test_the_movers_final_name_reaches_the_job(self):
        tmp = self.tmp
        for name, value in (("QUEUE_FILE", tmp / "queue.json"), ("LOG_DIR", tmp / "logs"),
                            ("RESUME_DIR", tmp / "resume")):
            self.enterContext(mock.patch.object(jobs, name, value))
        manager = JobManager(Settings())
        self.addCleanup(manager.shutdown)
        job = Job(name="Payload", remote_path="/data/x.bin", is_dir=False,
                  destination=str(self.destination), use_staging=True,
                  staging_root=str(tmp / "stage"), local_name="x.bin")
        job.work_dir.mkdir(parents=True)
        job.staged_payload.write_bytes(b"ours")
        (self.destination / "x.bin").write_bytes(b"theirs!")
        manager.jobs.append(job)
        manager._after_download(job)
        mover = manager._movers[job.id]
        self.assertTrue(mover.wait(5000))
        deadline = time.monotonic() + 3
        while job.phase is not Phase.DONE and time.monotonic() < deadline:
            QCoreApplication.processEvents()
        self.assertIs(job.phase, Phase.DONE)
        self.assertEqual(job.local_name, "x (2).bin")
        self.assertIn("x (2).bin", job.note)
        self.assertEqual((self.destination / "x.bin").read_bytes(), b"theirs!")


class NameTakenAtStartTest(StartTestCase):
    """Item 11: "never overwrites" is checked again when a download starts."""

    def test_a_file_that_took_the_name_after_queueing_is_kept(self):
        job = self.manager.add("b.mkv", "/data/b.mkv", False, str(self.dest))
        (self.dest / "b.mkv").write_bytes(b"someone else's")
        with self.assertLogs(jobs.log, "INFO"):
            self.manager._start_due()
        self.assertIs(job.phase, Phase.DOWNLOADING)
        self.assertEqual(job.local_name, "b (2).mkv")
        self.assertIn(f'-o "{self.dest}/b (2).mkv"', self.stdin_text())
        self.assertIn("b (2).mkv", job.note)
        self.assertEqual((self.dest / "b.mkv").read_bytes(), b"someone else's")

    def test_having_run_before_doesnt_make_what_is_there_the_jobs(self):
        job = self.manager.add("b.mkv", "/data/b.mkv", False, str(self.dest))
        job.log_path = str(self.logs / f"{job.id}.log")          # it ran before
        (self.dest / "b.mkv").write_bytes(b"someone else's")
        self.manager._start_due()
        self.assertEqual(job.local_name, "b (2).mkv")
        self.assertIn(f'-o "{self.dest}/b (2).mkv"', self.stdin_text())


class QueueWriterTest(unittest.TestCase):
    """Item 14: queue saves are written off the GUI thread, newest last."""

    def setUp(self):
        self.tmp = temp_dir(self)
        self.queue_file = self.tmp / "queue.json"
        self.enterContext(mock.patch.object(jobs, "QUEUE_FILE", self.queue_file))

    def test_the_save_timer_writes_on_another_thread(self):
        import threading
        manager = JobManager(Settings())
        self.addCleanup(manager.shutdown)
        threads: list[str] = []
        real = jobs.write_private_file

        def spy(path, text):
            threads.append(threading.current_thread().name)
            real(path, text)

        with mock.patch.object(jobs, "write_private_file", side_effect=spy):
            manager.jobs.append(Job(name="f", remote_path="/f", is_dir=False, destination="/srv/t"))
            manager._save_soon()
            manager._writer.flush(5)
        self.assertEqual(threads, ["queue-writer"])
        self.assertEqual(json.loads(self.queue_file.read_text(encoding="utf-8"))["jobs"][0]["name"], "f")

    def test_an_older_state_never_lands_after_a_newer_one(self):
        import threading
        writer = jobs._QueueWriter()
        gate = threading.Event()
        real = jobs.write_private_file
        calls: list[str] = []

        def slow_first(path, text):
            calls.append(text)
            if text == "A":
                gate.wait(5)                     # a slow disk, while B arrives
            real(path, text)

        with mock.patch.object(jobs, "write_private_file", side_effect=slow_first):
            writer.submit("A")
            time.sleep(0.05)
            threading.Timer(0.2, gate.set).start()
            writer.write_now("B")
            writer.submit("C")
            writer.submit("D")
            writer.flush(5)
        self.assertEqual(self.queue_file.read_text(encoding="utf-8"), "D")
        self.assertNotIn("C", calls[calls.index("B") + 1:-1])

    def test_shutdown_writes_the_final_state_before_returning(self):
        manager = JobManager(Settings())
        manager.jobs.append(Job(name="last", remote_path="/l", is_dir=False, destination="/srv/t"))
        manager._save_soon()
        manager.shutdown()
        self.assertEqual(json.loads(self.queue_file.read_text(encoding="utf-8"))["jobs"][0]["name"],
                         "last")


class NetworkFilesystemScanTest(StartTestCase):
    """A download to a network share is measured on a thread of its own: on
    a Mac's SMB share a stat of the file lftp is writing waited more than 5 s
    (a sample of the frozen window showed it in lstat, from the poll)."""

    def start_on_share(self):
        with mock.patch.object(jobs, "network_filesystem", return_value=True):
            job = self.start(name="Show", remote_path="/data/Show", is_dir=True)
        self.assertIn(job.id, self.manager._slow_fs)
        self.popen.return_value.poll.return_value = None
        self.clock = [1000.0]
        self.enterContext(mock.patch.object(jobs.time, "monotonic",
                                            side_effect=lambda: self.clock[0]))
        self.enterContext(mock.patch.object(jobs, "count_ssh_children", return_value=0))
        return job

    def settle(self, job):
        scan = self.manager._scans.get(job.id)
        if scan is not None:
            scan._done.wait(5)

    def test_a_download_to_a_network_filesystem_is_measured_every_few_seconds(self):
        job = self.start_on_share()
        with mock.patch.object(jobs, "scan_payload", wraps=jobs.scan_payload) as scans:
            for _ in range(3):
                self.manager._poll_running()
                self.settle(job)
                self.clock[0] += 1.0
            self.assertEqual(scans.call_count, 1)
            self.clock[0] += jobs.BIG_TREE_SCAN_S
            self.manager._poll_running()
            self.settle(job)
        self.assertEqual(scans.call_count, 2)

    def test_never_measured_on_the_windows_thread_and_never_waited_for(self):
        job = self.start_on_share()
        folder = self.dest / "Show"
        (folder / "a.mkv").write_bytes(b"x" * 300)
        status = folder / ("a.mkv" + jobs._STATUS)
        status.write_text("size=600\n0.pos=300\n0.limit=600\n", encoding="utf-8")
        gate = threading.Event()
        threads = []
        real = jobs.scan_payload

        def stuck_share(target, per_file=False, last=None):
            threads.append(threading.current_thread())
            gate.wait(5)                       # the share doesn't answer yet
            return real(target, per_file, last)

        with mock.patch.object(jobs, "scan_payload", side_effect=stuck_share):
            began = time.perf_counter()
            for _ in range(3):
                self.manager._poll_running()      # returns at once, every time
                self.clock[0] += jobs.BIG_TREE_SCAN_S
            self.assertLess(time.perf_counter() - began, 1.0)
            self.assertEqual(len(threads), 1)     # one measurement at a time
            self.assertEqual(job.done_bytes, 0)
            self.assertIs(job.phase, Phase.DOWNLOADING)
            gate.set()
            self.settle(job)
            self.manager._poll_running()          # the result is taken
        self.assertIsNot(threads[0], threading.main_thread())
        self.assertEqual(job.done_bytes, 300)
        backup = job.resume_dir / "Show" / status.name
        self.assertEqual(backup.read_text(encoding="utf-8"), status.read_text(encoding="utf-8"))

    def test_a_late_result_is_dropped_once_lftp_has_stopped(self):
        job = self.start_on_share()
        gate = threading.Event()
        real = jobs.scan_payload
        with mock.patch.object(jobs, "scan_payload",
                               side_effect=lambda *a: (gate.wait(5), real(*a))[1]):
            self.manager._poll_running()
            scan = self.manager._scans[job.id]
            self.popen.return_value.poll.return_value = 1      # lftp stops
            self.manager._poll_running()
            self.assertNotIn(job.id, self.manager._scans)
            gate.set()
            scan._done.wait(5)
        self.assertFalse(job.resume_dir.exists())

    def test_a_local_drive_is_still_measured_at_once(self):
        job = self.start(name="Show", remote_path="/data/Show", is_dir=True)
        self.assertNotIn(job.id, self.manager._slow_fs)
        self.popen.return_value.poll.return_value = None
        with mock.patch.object(jobs, "scan_payload", wraps=jobs.scan_payload) as scans, \
                mock.patch.object(jobs, "count_ssh_children", return_value=0):
            self.manager._poll_running()
        self.assertEqual(scans.call_count, 1)
        self.assertEqual(self.manager._scans, {})

    def test_types(self):
        with mock.patch.object(jobs, "fstype", return_value="nfs4"):
            self.assertTrue(jobs.network_filesystem("/mnt/x"))
        with mock.patch.object(jobs, "fstype", return_value="ext4"):
            self.assertFalse(jobs.network_filesystem("/home"))


class LogCapTest(StartTestCase):
    """Item 15: a running job's log is trimmed to its last part."""

    def test_a_long_log_keeps_its_end(self):
        self.enterContext(mock.patch.object(jobs, "LOG_MAX_BYTES", 10_000))
        self.enterContext(mock.patch.object(jobs, "LOG_KEEP_BYTES", 2_000))
        job = self.start()
        handle = self.manager._logs[job.id]
        for i in range(2000):
            handle.write(f"debug line {i}\n")
        handle.flush()
        self.manager._cap_log(job)
        handle.write("after the trim\n")
        handle.flush()
        text = Path(job.log_path).read_text(encoding="utf-8")
        self.assertLess(len(text), 2_200)
        self.assertTrue(text.startswith("[earlier lines were removed to keep this log small]\n"))
        self.assertIn("debug line 1999\n", text)
        self.assertTrue(text.endswith("after the trim\n"))
        self.assertNotIn("debug line 0\n", text)

    def test_an_uploads_mark_survives_the_trim(self):
        self.enterContext(mock.patch.object(jobs, "LOG_MAX_BYTES", 10_000))
        self.enterContext(mock.patch.object(jobs, "LOG_KEEP_BYTES", 2_000))
        job = self.start()
        handle = self.manager._logs[job.id]
        handle.write(f"{lftp.UPLOAD_STARTED_MARK} 0a\n{lftp.UPLOAD_STARTED_MARK} ab12\n")
        for i in range(2000):
            handle.write(f"debug line {i}\n")
        handle.flush()
        self.manager._cap_log(job)
        self.assertEqual(jobs._started_mark(job), "ab12")

    def test_a_short_log_is_left_alone(self):
        job = self.start()
        before = Path(job.log_path).read_bytes()
        self.manager._cap_log(job)
        self.assertEqual(Path(job.log_path).read_bytes(), before)


# ---- start at a set time ------------------------------------------------------
def local(hour: int, minute: int = 0, days: int = 0) -> float:
    """A moment on this computer's clock: 28 Nov 2026 (+ days) at hour:minute."""
    import datetime
    day = datetime.date(2026, 11, 28) + datetime.timedelta(days=days)
    return datetime.datetime.combine(day, datetime.time(hour, minute)).timestamp()


class FakeClock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class StartWordsTest(unittest.TestCase):
    """The words a waiting job uses while a set time is to come."""

    def test_today_tomorrow_and_further_off(self):
        now = local(18, 48)
        self.assertEqual(jobs.start_words(local(23, 0), now), "at 23:00")
        self.assertEqual(jobs.start_words(local(7, 30, days=1), now), "tomorrow at 07:30")
        self.assertEqual(jobs.start_words(local(9, 5, days=3), now), "on 1 Dec at 09:05")
        self.assertEqual(jobs.start_words(local(9, 5, days=40), now), "on 7 Jan 2027 at 09:05")

    def test_the_waiting_reason(self):
        now = local(18, 48)
        self.assertEqual(jobs.scheduled_reason(local(23, 0), now), "Starts at 23:00")
        self.assertEqual(jobs.scheduled_reason(local(0, 30, days=1), now),
                         "Starts tomorrow at 00:30")
        self.assertTrue(jobs.is_scheduled_reason("Starts at 23:00"))
        self.assertFalse(jobs.is_scheduled_reason("Waiting for Media to be plugged in"))
        self.assertFalse(jobs.is_scheduled_reason(""))

    def test_a_time_that_cant_be_one_still_reads(self):
        self.assertEqual(jobs.start_words(1e300, local(18, 0)), "")
        self.assertEqual(jobs.scheduled_reason(1e300, local(18, 0)), "Starts later")


class ScheduledStartTest(StartTestCase):
    """Start at a set time: nothing new starts before it; then the queue
    starts as usual and the set time is forgotten."""

    def setUp(self):
        super().setUp()
        self.settings_file = self.tmp / "settings.json"
        self.enterContext(mock.patch.object(config, "SETTINGS_FILE", self.settings_file))
        self.clock = FakeClock(local(18, 48))
        self.manager.now = self.clock
        self.changed: list[bool] = []
        self.reached: list[int] = []
        self.manager.schedule_changed.connect(lambda: self.changed.append(True))
        self.manager.schedule_reached.connect(self.reached.append)

    def queue(self, n: int = 1, **job_args) -> list[Job]:
        out = []
        for i in range(n):
            args = dict(name=f"f{i}.mkv", remote_path=f"/data/f{i}.mkv", is_dir=False,
                        destination=str(self.dest))
            args.update(job_args)
            job = Job(**args)
            job.set_server(self.settings)
            self.manager.jobs.append(job)
            out.append(job)
        return out

    def saved_start(self) -> float:
        return json.loads(self.settings_file.read_text(encoding="utf-8"))["scheduled_start"]

    def test_nothing_starts_before_the_time_and_the_rows_say_when(self):
        waiting = self.queue(2)
        self.manager.schedule_start(local(23, 0))
        self.assertEqual(self.manager.start_at, local(23, 0))
        self.assertEqual(self.changed, [True])
        self.assertEqual(self.saved_start(), local(23, 0))
        # Said at once, before the next tick.
        self.assertEqual([j.waiting_reason for j in waiting], ["Starts at 23:00"] * 2)
        for t in (local(18, 49), local(22, 59), local(23, 0) - 0.5):
            self.clock.t = t
            self.manager._tick()
        self.popen.assert_not_called()
        self.assertEqual([j.phase for j in waiting], [Phase.QUEUED, Phase.QUEUED])
        self.assertEqual(waiting[0].waiting_reason, "Starts at 23:00")

    def test_at_the_time_it_is_cleared_and_the_queue_starts(self):
        waiting = self.queue(2)
        self.manager.schedule_start(local(23, 0))
        self.clock.t = local(23, 0)
        self.manager._start_due()
        self.assertIsNone(self.manager.start_at)
        self.assertEqual(self.settings.scheduled_start, 0.0)
        self.assertEqual(self.saved_start(), 0.0)
        self.assertEqual(self.changed, [True, True])
        self.assertEqual(self.reached, [2])
        # concurrent_jobs is 1: one starts, the other waits in line as usual.
        self.assertEqual([j.phase for j in waiting], [Phase.DOWNLOADING, Phase.QUEUED])
        self.assertEqual(waiting[1].waiting_reason, "")
        self.manager._start_due()
        self.assertEqual(self.reached, [2])               # once only

    def test_the_concurrency_limit_still_applies_when_the_time_comes(self):
        self.settings.concurrent_jobs = 2
        waiting = self.queue(4)
        self.manager.schedule_start(local(23, 0))
        self.clock.t = local(23, 1)                       # the computer was asleep at 23:00
        self.manager._start_due()
        self.assertEqual([j.phase for j in waiting],
                         [Phase.DOWNLOADING, Phase.DOWNLOADING, Phase.QUEUED, Phase.QUEUED])
        self.assertEqual(self.popen.call_count, 2)

    def test_running_transfers_carry_on_and_paused_ones_stay_paused(self):
        running = self.start()
        self.assertIs(running.phase, Phase.DOWNLOADING)
        paused, = self.queue(1, name="p.mkv", remote_path="/data/p.mkv")
        paused.phase = Phase.PAUSED
        with mock.patch.object(self.manager, "_kill") as kill:
            self.manager.schedule_start(local(23, 0))
            self.manager._start_due()
        kill.assert_not_called()
        self.assertIs(running.phase, Phase.DOWNLOADING)
        self.assertEqual(running.waiting_reason, "")
        self.clock.t = local(23, 0)
        self.manager._procs.clear()                   # the running one finished meanwhile
        running.phase = Phase.DONE
        self.manager._start_due()
        self.assertIs(paused.phase, Phase.PAUSED)
        self.assertEqual(self.popen.call_count, 1)

    def test_transfers_added_or_resumed_meanwhile_wait_too(self):
        self.manager.schedule_start(local(23, 0))
        added = self.manager.add("New.mkv", "/data/New.mkv", False, str(self.dest))
        resumed, = self.queue(1, name="r.mkv", remote_path="/data/r.mkv")
        resumed.phase = Phase.PAUSED
        self.manager.enqueue_again(resumed.id)
        self.manager.resume_all()
        self.manager._start_due()
        self.popen.assert_not_called()
        self.assertEqual((added.phase, added.waiting_reason), (Phase.QUEUED, "Starts at 23:00"))
        self.assertEqual((resumed.phase, resumed.waiting_reason),
                         (Phase.QUEUED, "Starts at 23:00"))

    def test_a_time_set_on_an_empty_list_holds_what_is_added_later(self):
        # "Download this tonight": the time is picked first, then things are added.
        self.assertEqual(self.manager.jobs, [])
        self.manager.schedule_start(local(23, 0))
        self.clock.t = local(19, 30)
        added = self.manager.add("Later.mkv", "/data/Later.mkv", False, str(self.dest))
        for t in (local(19, 30), local(19, 31), local(22, 59)):
            self.clock.t = t
            self.manager._tick()
        self.popen.assert_not_called()
        self.assertEqual((added.phase, added.waiting_reason), (Phase.QUEUED, "Starts at 23:00"))
        self.clock.t = local(23, 0)
        self.manager._tick()
        self.assertIs(added.phase, Phase.DOWNLOADING)
        self.assertIsNone(self.manager.start_at)
        self.assertEqual(self.reached, [1])

    def test_start_now_clears_it_and_the_next_tick_starts(self):
        waiting = self.queue(1)
        self.manager.schedule_start(local(23, 0))
        self.manager.schedule_start(None)
        self.assertIsNone(self.manager.start_at)
        self.assertEqual(self.saved_start(), 0.0)
        self.assertEqual(self.changed, [True, True])
        self.assertEqual(waiting[0].waiting_reason, "")   # said at once
        self.popen.assert_not_called()                    # started by the tick, not here
        self.manager._start_due()
        self.assertIs(waiting[0].phase, Phase.DOWNLOADING)
        self.assertEqual(self.reached, [])                # not "the time came"

    def test_a_time_already_past_or_not_a_time_means_now(self):
        for when in (local(18, 0), local(18, 48), float("nan"), float("inf"), "23:00", True, -5):
            with self.subTest(when=when):
                self.manager.schedule_start(local(23, 0))
                self.manager.schedule_start(when)
                self.assertIsNone(self.manager.start_at)
                self.assertEqual(self.settings.scheduled_start, 0.0)

    def test_setting_the_same_time_again_changes_nothing(self):
        self.manager.schedule_start(local(23, 0))
        with mock.patch.object(self.settings, "save") as save:
            self.manager.schedule_start(local(23, 0))
            self.manager.schedule_start(None)
            self.manager.schedule_start(None)
        self.assertEqual(save.call_count, 1)
        self.assertEqual(self.changed, [True, True])

    def test_after_midnight_tomorrow_becomes_today(self):
        waiting = self.queue(1)
        self.manager.schedule_start(local(7, 30, days=1))
        self.assertEqual(waiting[0].waiting_reason, "Starts tomorrow at 07:30")
        seen: list[str] = []
        self.manager.job_changed.connect(seen.append)
        self.manager._start_due()
        self.assertEqual(seen, [])                        # unchanged: no repaint
        self.clock.t = local(0, 1, days=1)
        self.manager._start_due()
        self.assertEqual(waiting[0].waiting_reason, "Starts at 07:30")
        self.assertEqual(seen, [waiting[0].id])

    def test_something_else_holding_a_job_up_is_said_first(self):
        other, = self.queue(1)
        self.settings.host = "sftp.other.example"         # the job is the first server's
        mine, = self.queue(1, name="m.mkv", remote_path="/data/m.mkv")
        self.manager.set_password(self.PASSWORD)
        self.manager.schedule_start(local(23, 0))
        self.manager._start_due()
        self.assertEqual(other.waiting_reason, "Waiting for a connection to sftp.example.com")
        self.assertEqual(mine.waiting_reason, "Starts at 23:00")
        # At the time, the other server's job still waits for its own server.
        self.clock.t = local(23, 0)
        self.manager._start_due()
        self.assertIs(other.phase, Phase.QUEUED)
        self.assertEqual(other.waiting_reason, "Waiting for a connection to sftp.example.com")
        self.assertIs(mine.phase, Phase.DOWNLOADING)
        self.assertEqual(self.popen.call_count, 1)
        self.assertIn("sftp://sftp.other.example", self.stdin_text())

    def test_a_job_that_needs_a_sign_in_still_waits_for_one(self):
        self.settings.protocol, self.settings.port = "ftp", 21
        job, = self.queue(1)
        self.manager.set_password(None)
        self.manager.schedule_start(local(23, 0))
        self.clock.t = local(23, 0)
        self.manager._start_due()
        self.popen.assert_not_called()
        self.assertEqual(job.waiting_reason, "Waiting for you to sign in to sftp.example.com")
        self.manager.set_password("ftp-secret")
        self.manager._start_due()
        self.assertIs(job.phase, Phase.DOWNLOADING)

    def test_the_set_time_survives_a_restart(self):
        self.manager.schedule_start(local(23, 0))
        loaded = Settings.load()
        self.assertEqual(loaded.scheduled_start, local(23, 0))
        revived = JobManager(loaded)
        self.addCleanup(revived.shutdown)
        self.assertEqual(revived.start_at, local(23, 0))


class ScheduledStartAcrossRestartTest(StartTestCase):
    """What was waiting for a set time when the app closed."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(config, "SETTINGS_FILE", self.tmp / "settings.json"))
        self.clock = FakeClock(local(18, 48))
        waiting = Job(name="w.mkv", remote_path="/data/w.mkv", is_dir=False,
                      destination=str(self.dest))
        running = Job(name="r.mkv", remote_path="/data/r.mkv", is_dir=False,
                      destination=str(self.dest))
        paused = Job(name="p.mkv", remote_path="/data/p.mkv", is_dir=False,
                     destination=str(self.dest))
        for job, phase in ((waiting, Phase.QUEUED), (running, Phase.DOWNLOADING),
                           (paused, Phase.PAUSED)):
            job.set_server(self.settings)
            job.phase = phase
            self.manager.jobs.append(job)
        self.ids = [waiting.id, running.id, paused.id]
        self.manager.save()

    def reopen(self, scheduled: float) -> JobManager:
        self.settings.scheduled_start = scheduled
        revived = JobManager(self.settings)
        revived.now = self.clock
        revived.set_password(self.PASSWORD)

        def stop():
            revived._procs.clear()
            for job_id in list(revived._logs):
                revived._close_log(job_id)
            revived.shutdown()
        self.addCleanup(stop)
        revived.load()
        return revived

    def phases(self, manager: JobManager) -> list[Phase]:
        return [manager.find(i).phase for i in self.ids]

    def test_without_a_set_time_everything_comes_back_paused_as_before(self):
        revived = self.reopen(0.0)
        self.assertEqual(self.phases(revived), [Phase.PAUSED] * 3)

    def test_before_the_time_what_was_waiting_waits_again(self):
        revived = self.reopen(local(23, 0))
        self.assertEqual(self.phases(revived), [Phase.QUEUED, Phase.PAUSED, Phase.PAUSED])
        self.assertEqual(revived.find(self.ids[0]).waiting_reason, "Starts at 23:00")
        self.assertEqual(revived.start_at, local(23, 0))
        revived._start_due()
        self.popen.assert_not_called()

    def test_a_time_that_passed_while_closed_starts_it_straight_away(self):
        self.clock.t = local(9, 0, days=1)                # opened the next morning
        revived = self.reopen(local(23, 0))
        self.assertIsNone(revived.start_at)
        saved = json.loads((self.tmp / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["scheduled_start"], 0.0)
        self.assertEqual(self.phases(revived), [Phase.QUEUED, Phase.PAUSED, Phase.PAUSED])
        revived._start_due()
        self.assertEqual(self.phases(revived), [Phase.DOWNLOADING, Phase.PAUSED, Phase.PAUSED])

    def test_a_value_that_isnt_a_time_is_forgotten(self):
        revived = self.reopen(float("nan"))
        self.assertIsNone(revived.start_at)
        self.assertEqual(self.settings.scheduled_start, 0.0)
        self.assertEqual(self.phases(revived), [Phase.PAUSED] * 3)


class ScheduledUploadTest(UploadTestCase):
    def test_an_upload_added_after_a_time_set_on_an_empty_list_waits_for_it(self):
        self.enterContext(mock.patch.object(config, "SETTINGS_FILE", self.tmp / "settings.json"))
        clock = FakeClock(local(18, 48))
        self.manager.now = clock
        self.assertEqual(self.manager.jobs, [])
        self.manager.schedule_start(local(23, 0))
        src = self.tmp / "holiday.mkv"
        src.write_bytes(b"x" * 10)
        job = self.manager.add_upload(str(src), "/up/holiday.mkv", False)
        settle(self.manager, job)
        self.manager._start_due()
        self.popen.assert_not_called()
        self.assertEqual((job.phase, job.waiting_reason), (Phase.QUEUED, "Starts at 23:00"))
        clock.t = local(23, 0)
        self.manager._start_due()
        self.assertIs(job.phase, Phase.DOWNLOADING)


if __name__ == "__main__":
    unittest.main()


class UploadTakenAwayTest(UploadTestCase):
    """A server (or a program on it) that takes a file away as soon as it
    arrives, like a folder another program watches: the upload went through."""

    def setUp(self):
        super().setUp()
        self.job = self.add()
        self.run_job(self.job)

    def test_a_file_gone_right_after_it_was_sent_counts_as_done(self):
        with self.assertLogs(jobs.log, "INFO"):
            self.lftp_says(self.job, "find: Access failed: No such file (/up/Film [2024].mkv)",
                           lftp.UPLOAD_STARTED_MARK, lftp.UPLOAD_SENT_MARK,
                           "du: Access failed: No such file (/up/Film [2024].mkv)", code=1)
        self.assertIs(self.job.phase, Phase.DONE)
        self.assertIn("took the file away", self.job.note)
        self.assertIn((self.job.id, True, ""), self.finished)

    def test_a_failed_put_is_still_a_failure(self):
        with self.assertLogs(jobs.log, "WARNING"):
            self.lftp_says(self.job, lftp.UPLOAD_STARTED_MARK,
                           "put: Access failed: No such file (/up/Film [2024].mkv)", code=1)
        self.assertIs(self.job.phase, Phase.FAILED)

    def test_another_error_after_sending_is_still_a_failure(self):
        with self.assertLogs(jobs.log, "WARNING"):
            self.lftp_says(self.job, lftp.UPLOAD_STARTED_MARK, lftp.UPLOAD_SENT_MARK,
                           "du: Access failed: Permission denied (/up/Film [2024].mkv)", code=1)
        self.assertIs(self.job.phase, Phase.FAILED)


# ---- no waiting for the next tick ------------------------------------------------
class PromptTickTest(unittest.TestCase):
    """A transfer that can start starts at once, and one whose lftp has
    ended is noticed at once, not at the next POLL_MS tick."""

    def setUp(self):
        tmp = temp_dir(self)
        self.enterContext(mock.patch.object(jobs, "QUEUE_FILE", tmp / "queue.json"))
        self.enterContext(mock.patch.object(jobs, "needs_staging", return_value=False))
        self.manager = JobManager(Settings())
        self.addCleanup(self.manager.shutdown)
        self.dest = str(tmp / "dest")

    def test_idle_poll_slows_down_then_immediately_returns_to_normal(self):
        m = self.manager
        m._tick()
        self.assertEqual(m._timer.interval(), jobs.IDLE_POLL_MS)
        with mock.patch.object(m, "_start_due") as start_due:
            m.add("Film", "/data/Film.mkv", False, self.dest)
            APP.processEvents()
            start_due.assert_called_once()
            self.assertEqual(m._timer.interval(), jobs.POLL_MS)

    def test_adding_a_job_ticks_on_the_next_event_loop_turn(self):
        with mock.patch.object(self.manager, "_start_due") as start_due:
            self.manager.add("Film", "/data/Film.mkv", False, self.dest)
            start_due.assert_not_called()           # nothing happens inside add()
            APP.processEvents()
            start_due.assert_called_once()

    def test_resuming_a_job_ticks_on_the_next_event_loop_turn(self):
        with mock.patch.object(self.manager, "_start_due") as start_due:
            job = self.manager.add("Film", "/data/Film.mkv", False, self.dest)
            APP.processEvents()
            job.phase = Phase.PAUSED
            start_due.reset_mock()
            self.manager.enqueue_again(job.id)
            APP.processEvents()
            start_due.assert_called_once()

    def test_no_extra_tick_when_the_regular_poll_is_stopped(self):
        self.manager._timer.stop()                  # tests that tick by hand; shutdown
        with mock.patch.object(self.manager, "_start_due") as start_due:
            self.manager.add("Film", "/data/Film.mkv", False, self.dest)
            APP.processEvents()
            start_due.assert_not_called()

    def test_lftp_ending_ticks_at_once(self):
        with mock.patch.object(self.manager, "_tick") as tick:
            self.manager._lftp_exited.emit()        # as a watch_exit thread does
            deadline = time.monotonic() + 2
            while not tick.called and time.monotonic() < deadline:
                APP.processEvents()
                time.sleep(0.01)
            tick.assert_called_once()


class WatchExitTest(unittest.TestCase):
    def test_notifies_once_the_child_ends_and_leaves_it_to_be_reaped(self):
        import subprocess
        import sys
        ended = threading.Event()
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.3)"])
        jobs.watch_exit(proc.pid, ended.set)
        self.assertFalse(ended.is_set())
        self.assertTrue(ended.wait(10))
        self.assertEqual(proc.wait(5), 0)           # the exit status is still Popen's

    def test_says_nothing_about_a_child_already_reaped(self):
        import subprocess
        import sys
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        called = threading.Event()
        jobs.watch_exit(proc.pid, called.set)
        self.assertFalse(called.wait(0.5))

    def test_a_gone_manager_is_not_an_error(self):
        import subprocess
        import sys
        done = threading.Event()

        def gone():
            done.set()
            raise RuntimeError("Internal C++ object already deleted.")
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        jobs.watch_exit(proc.pid, gone)
        self.assertTrue(done.wait(10))
        proc.wait(5)
