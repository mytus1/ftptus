"""The order of the transfer queue: moving transfers to the top, up, down or
to the bottom (as a block), dropping them before another one, which one
starts next afterwards (downloads and uploads alike), that a set time to
start at still holds, and that the order is saved (coalesced) and comes back.

Everything happens in temporary folders; lftp is never run (Popen is a mock).
"""
from __future__ import annotations

import json
import time
import unittest
from unittest import mock

from PySide6.QtCore import QCoreApplication

from ftptus import config, jobs
from ftptus.config import Settings
from ftptus.jobs import Job, JobManager, Phase, moved_before, moved_order

from .test_jobs import FakeClock, StartTestCase, UploadTestCase, local, settle, temp_dir

APP = QCoreApplication.instance() or QCoreApplication([])


def ids(items) -> str:
    return "".join(items)


class MovedOrderTest(unittest.TestCase):
    """The pure helper: single and several ids, blocks, ends, gaps."""

    def test_one_item_every_way(self):
        order = list("abcde")
        self.assertEqual(ids(moved_order(order, ["c"], "top")), "cabde")
        self.assertEqual(ids(moved_order(order, ["c"], "up")), "acbde")
        self.assertEqual(ids(moved_order(order, ["c"], "down")), "abdce")
        self.assertEqual(ids(moved_order(order, ["c"], "bottom")), "abdec")
        self.assertEqual(order, list("abcde"))           # never changed in place

    def test_a_single_id_may_be_given_as_a_string(self):
        self.assertEqual(ids(moved_order(list("abc"), "c", "top")), "cab")

    def test_a_block_moves_together_keeping_its_order(self):
        order = list("abcdef")
        self.assertEqual(ids(moved_order(order, ["d", "c"], "top")), "cdabef")
        self.assertEqual(ids(moved_order(order, ["c", "d"], "up")), "acdbef")
        self.assertEqual(ids(moved_order(order, ["c", "d"], "down")), "abecdf")
        self.assertEqual(ids(moved_order(order, ["d", "c"], "bottom")), "abefcd")

    def test_a_block_with_gaps_closes_up(self):
        order = list("aBcDe")
        self.assertEqual(ids(moved_order(order, ["B", "D"], "up")), "BDace")
        self.assertEqual(ids(moved_order(order, ["B", "D"], "down")), "aceBD")
        self.assertEqual(ids(moved_order(order, ["B", "D"], "top")), "BDace")
        self.assertEqual(ids(moved_order(order, ["B", "D"], "bottom")), "aceBD")

    def test_the_ends_stop_it(self):
        self.assertEqual(ids(moved_order(list("abc"), ["a"], "up")), "abc")
        self.assertEqual(ids(moved_order(list("abc"), ["a"], "top")), "abc")
        self.assertEqual(ids(moved_order(list("abc"), ["c"], "down")), "abc")
        self.assertEqual(ids(moved_order(list("abc"), ["c"], "bottom")), "abc")
        self.assertEqual(ids(moved_order(list("abcd"), ["a", "b"], "up")), "abcd")
        self.assertEqual(ids(moved_order(list("abcd"), ["c", "d"], "down")), "abcd")
        # A block with a gap at the top still closes up.
        self.assertEqual(ids(moved_order(list("AbC"), ["A", "C"], "up")), "ACb")

    def test_unknown_ids_are_ignored(self):
        self.assertEqual(ids(moved_order(list("abc"), ["x"], "top")), "abc")
        self.assertEqual(ids(moved_order(list("abc"), ["x", "c"], "top")), "cab")
        self.assertEqual(ids(moved_order(list("abc"), [], "top")), "abc")

    def test_an_unknown_move_is_a_mistake(self):
        with self.assertRaises(ValueError):
            moved_order(list("abc"), ["a"], "sideways")


class MovedBeforeTest(unittest.TestCase):
    """A drop: before a target, or at the end (None)."""

    def test_before_a_target_and_to_the_end(self):
        order = list("abcde")
        self.assertEqual(ids(moved_before(order, ["d"], "b")), "adbce")
        self.assertEqual(ids(moved_before(order, ["a"], "d")), "bcade")
        self.assertEqual(ids(moved_before(order, ["b"], None)), "acdeb")
        self.assertEqual(ids(moved_before(order, ["e", "b"], "a")), "beacd")

    def test_dropped_in_place_changes_nothing(self):
        order = list("aBCd")
        for target in ("B", "C", "d"):
            with self.subTest(target=target):
                self.assertEqual(ids(moved_before(order, ["B", "C"], target)), "aBCd")
        self.assertEqual(ids(moved_before(list("aBC"), ["B", "C"], None)), "aBC")
        self.assertEqual(ids(moved_before(list("aBC"), ["B", "C"], "B")), "aBC")

    def test_dropped_on_its_own_item_a_block_with_gaps_goes_there(self):
        self.assertEqual(ids(moved_before(list("AbCd"), ["A", "C"], "A")), "ACbd")
        self.assertEqual(ids(moved_before(list("AbCd"), ["A", "C"], "C")), "bACd")

    def test_unknown_target_or_ids(self):
        self.assertEqual(ids(moved_before(list("abc"), ["a"], "x")), "abc")
        self.assertEqual(ids(moved_before(list("abc"), ["x"], "a")), "abc")
        self.assertEqual(ids(moved_before(list("abc"), ["x", "c"], "a")), "cab")


class ManagerMoveTest(unittest.TestCase):
    """JobManager.move / move_before: the same objects, a signal, a save."""

    def setUp(self):
        tmp = temp_dir(self)
        self.queue_file = tmp / "queue.json"
        for name, value in (("QUEUE_FILE", self.queue_file), ("LOG_DIR", tmp / "logs"),
                            ("RESUME_DIR", tmp / "resume")):
            self.enterContext(mock.patch.object(jobs, name, value))
        self.manager = JobManager(Settings())
        self.manager._timer.stop()
        self.addCleanup(self.manager.shutdown)
        self.jobs = {}
        for n in "abcde":
            job = Job(name=n, remote_path=f"/data/{n}", is_dir=False, destination=str(tmp))
            self.manager.jobs.append(job)
            self.jobs[n] = job
        self.changed: list[bool] = []
        self.manager.order_changed.connect(lambda: self.changed.append(True))
        self.others: list[str] = []
        for sig in (self.manager.jobs_reset, self.manager.job_added, self.manager.job_removed):
            sig.connect(lambda *a: self.others.append("other"))

    def order(self) -> str:
        return "".join(j.name for j in self.manager.jobs)

    def id(self, *names: str) -> list[str]:
        return [self.jobs[n].id for n in names]

    def test_each_move_for_one_and_for_several(self):
        cases = [(("d",), "top", "dabce"), (("d",), "up", "abdce"), (("b",), "down", "acbde"),
                 (("b",), "bottom", "acdeb"), (("e", "c"), "top", "ceabd"),
                 (("c", "d"), "up", "acdbe"), (("b", "c"), "down", "adbce"),
                 (("a", "c"), "bottom", "bdeac")]
        for names, where, expected in cases:
            with self.subTest(names=names, where=where):
                before = list(self.manager.jobs)
                self.assertTrue(self.manager.move(self.id(*names), where))
                self.assertEqual(self.order(), expected)
                self.manager.jobs = before

    def test_the_same_job_objects_in_a_new_list(self):
        before = self.manager.jobs
        self.manager.move(self.id("e"), "top")
        self.assertIsNot(self.manager.jobs, before)          # never changed in place
        self.assertEqual(before, list(self.jobs.values()))
        self.assertEqual({id(j) for j in self.manager.jobs}, {id(j) for j in before})

    def test_order_changed_only_when_it_did(self):
        self.assertFalse(self.manager.move(self.id("a"), "up"))
        self.assertFalse(self.manager.move(self.id("e"), "bottom"))
        self.assertFalse(self.manager.move(["nope"], "top"))
        self.assertEqual(self.changed, [])
        self.assertTrue(self.manager.move(self.id("c"), "top"))
        self.assertEqual(self.changed, [True])
        self.assertEqual(self.others, [])                     # no reset, no rows added/removed

    def test_move_before_and_to_the_end(self):
        self.assertTrue(self.manager.move_before(self.id("e"), self.jobs["b"].id))
        self.assertEqual(self.order(), "aebcd")
        self.assertTrue(self.manager.move_before(self.id("a", "b"), None))
        self.assertEqual(self.order(), "ecdab")
        self.assertFalse(self.manager.move_before(self.id("e"), "no-such-job"))
        self.assertFalse(self.manager.move_before(["no-such-job"], self.jobs["a"].id))
        self.assertFalse(self.manager.move_before(self.id("c", "d"), self.jobs["c"].id))
        self.assertEqual(self.order(), "ecdab")
        self.assertEqual(len(self.changed), 2)

    def test_unknown_ids_are_ignored(self):
        self.assertTrue(self.manager.move(["nope", self.jobs["d"].id], "top"))
        self.assertEqual(self.order(), "dabce")

    def test_running_and_finished_jobs_can_be_moved_unchanged(self):
        running, done = self.jobs["d"], self.jobs["e"]
        running.phase, done.phase = Phase.DOWNLOADING, Phase.DONE
        self.manager.move(self.id("d", "e"), "top")
        self.assertEqual(self.order(), "deabc")
        self.assertIs(running.phase, Phase.DOWNLOADING)
        self.assertIs(done.phase, Phase.DONE)

    def test_moves_are_saved_together_a_moment_later(self):
        with mock.patch.object(jobs, "write_private_file") as write:
            for where in ("top", "down", "down", "bottom", "up"):
                self.manager.move(self.id("c"), where)
            write.assert_not_called()
            self.assertTrue(self.manager._save_timer.isActive())
            deadline = time.monotonic() + 3
            while not write.called and time.monotonic() < deadline:
                QCoreApplication.processEvents()
                time.sleep(0.02)
            self.manager._writer.flush(3)
        self.assertEqual(write.call_count, 1)

    def test_the_order_survives_a_restart(self):
        self.manager.move(self.id("e", "c"), "top")
        self.manager.move_before(self.id("a"), None)
        self.manager.save()
        saved = json.loads(self.queue_file.read_text(encoding="utf-8"))
        self.assertEqual([j["name"] for j in saved["jobs"]], list("cebda"))   # the block keeps its queue order
        revived = JobManager(Settings())
        revived._timer.stop()
        self.addCleanup(revived.shutdown)
        revived.load()
        self.assertEqual("".join(j.name for j in revived.jobs), "cebda")
        self.assertEqual([j.id for j in revived.jobs], self.id(*"cebda"))


class NextToStartTest(StartTestCase):
    """After a move, the next transfer to start is the one now first in line."""

    def queue(self, names: str) -> dict[str, Job]:
        out = {}
        for n in names:
            job = Job(name=f"{n}.mkv", remote_path=f"/data/{n}.mkv", is_dir=False,
                      destination=str(self.dest))
            job.set_server(self.settings)
            self.manager.jobs.append(job)
            out[n] = job
        return out

    def started(self) -> list[str]:
        return [j.name[0] for j in self.manager.jobs if j.phase is Phase.DOWNLOADING]

    def test_one_at_a_time(self):
        q = self.queue("abcd")
        self.manager.move([q["c"].id], "top")
        self.manager._start_due()
        self.assertEqual(self.started(), ["c"])
        # c finishes; d was moved up past b meanwhile.
        self.manager.move([q["d"].id], "up")              # a b d -> order c a d b
        self.manager._procs.clear()
        q["c"].phase = Phase.DONE
        self.manager.move([q["d"].id], "up")              # now c d a b
        self.manager._start_due()
        self.assertEqual(self.started(), ["d"])

    def test_two_at_a_time(self):
        self.settings.concurrent_jobs = 2
        q = self.queue("abcde")
        self.manager.move([q["e"].id, q["d"].id], "top")
        self.manager._start_due()
        self.assertEqual(self.started(), ["d", "e"])
        self.assertEqual([q[n].phase for n in "abc"], [Phase.QUEUED] * 3)

    def test_a_dropped_job_starts_first(self):
        q = self.queue("abc")
        self.manager.move_before([q["c"].id], q["a"].id)
        self.manager._start_due()
        self.assertEqual(self.started(), ["c"])

    def test_moving_a_running_job_down_stops_nothing(self):
        q = self.queue("abc")
        self.manager._start_due()
        self.assertEqual(self.started(), ["a"])
        launched = self.popen.call_count           # on a Mac its helper process too
        with mock.patch.object(self.manager, "_kill") as kill:
            self.manager.move([q["a"].id], "bottom")
            self.manager._start_due()
        kill.assert_not_called()
        self.assertEqual(self.started(), ["a"])            # still the only one (limit 1)
        self.assertEqual(self.popen.call_count, launched)


class UploadOrderTest(UploadTestCase):
    """Uploads wait in the same line, in the same order."""

    def test_the_upload_moved_to_the_top_starts_first(self):
        first = self.add(remote="/up/first.mkv")
        second = self.add(source=self.folder, remote="/up/Show", is_dir=True)
        self.assertEqual([first.phase, second.phase], [Phase.QUEUED, Phase.QUEUED])
        self.manager.move([second.id], "top")
        self.run_job(second)
        self.assertIs(second.phase, Phase.DOWNLOADING)
        self.assertIs(first.phase, Phase.QUEUED)

    def test_downloads_and_uploads_share_the_order(self):
        self.settings.concurrent_jobs = 2
        self.staging.return_value = ""             # the download's staging folder is fine
        up = self.add(remote="/up/first.mkv")
        down = Job(name="d.mkv", remote_path="/data/d.mkv", is_dir=False,
                   destination=str(self.dest))
        down.set_server(self.settings)
        self.manager.jobs.append(down)
        later = self.add(source=self.folder, remote="/up/Show", is_dir=True)
        settle(self.manager, later)
        self.manager.move([later.id, down.id], "top")
        self.run_job(later)
        self.assertEqual([later.phase, down.phase, up.phase],
                         [Phase.DOWNLOADING, Phase.DOWNLOADING, Phase.QUEUED])


class OrderWithStartLaterTest(StartTestCase):
    """Moving transfers while a set time is to come: the time still holds,
    and when it comes the new first in line starts."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(config, "SETTINGS_FILE", self.tmp / "settings.json"))
        self.clock = FakeClock(local(18, 48))
        self.manager.now = self.clock

    def test_a_set_time_still_holds_after_a_move(self):
        q = []
        for n in "abc":
            job = Job(name=f"{n}.mkv", remote_path=f"/data/{n}.mkv", is_dir=False,
                      destination=str(self.dest))
            job.set_server(self.settings)
            self.manager.jobs.append(job)
            q.append(job)
        self.manager.schedule_start(local(23, 0))
        self.manager.move([q[2].id], "top")
        self.manager._tick()
        self.popen.assert_not_called()
        self.assertEqual(self.manager.start_at, local(23, 0))
        self.assertEqual([j.waiting_reason for j in q], ["Starts at 23:00"] * 3)
        self.clock.t = local(23, 0)
        self.manager._start_due()
        self.assertEqual([j.phase for j in q], [Phase.QUEUED, Phase.QUEUED, Phase.DOWNLOADING])


if __name__ == "__main__":
    unittest.main()
