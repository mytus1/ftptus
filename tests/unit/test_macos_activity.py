"""No App Nap while transfers run (docs/macos-port.md, item 20).

- ftptus/macos/activity.py's TransferActivity and watch_transfers, with a
  stand-in for the Objective-C runtime and for the JobManager (no widgets:
  other tests may have made a QCoreApplication).  Run everywhere.
- The real NSProcessInfo activity, on a Mac only, in a process of its own
  (a crash there must not take the suite down): begun and ended 1000 times,
  the token never null, owned only by us after endActivity:, and no memory
  kept once the main run loop has run.
- The hook in MainWindow, read from its source.
"""
from __future__ import annotations

import inspect
import json
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from PySide6.QtCore import QCoreApplication, QObject, Signal

from ftptus.jobs import Phase
from ftptus.macos import activity

from . import REPO

APP = QCoreApplication.instance() or QCoreApplication([])


class FakeRuntime:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []
        self._next = 0x1000

    def begin(self, reason: str) -> int:
        self._next += 0x10
        self.calls.append(("begin", reason))
        return self._next

    def end(self, token: int) -> None:
        self.calls.append(("end", token))

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


class FakeManager(QObject):
    jobs_reset = Signal()
    job_added = Signal(str)
    job_changed = Signal(str)
    job_removed = Signal(str)
    job_finished = Signal(str, bool, str)

    def __init__(self) -> None:
        super().__init__()
        self.jobs: list[SimpleNamespace] = []

    def add(self, job_id: str, phase: Phase) -> SimpleNamespace:
        job = SimpleNamespace(id=job_id, phase=phase)
        self.jobs.append(job)
        self.job_added.emit(job_id)
        return job

    def set(self, job: SimpleNamespace, phase: Phase) -> None:
        job.phase = phase
        self.job_changed.emit(job.id)


class Closing(QObject):
    closing = Signal()


class OptionsTest(unittest.TestCase):
    def test_app_nap_off_but_the_mac_may_sleep(self):
        # Foundation's values: NSActivityUserInitiated is 0x00FFFFFF, and
        # NSActivityIdleSystemSleepDisabled (1 << 20) is taken out of it.
        self.assertEqual(activity.NS_ACTIVITY_USER_INITIATED_ALLOWING_IDLE_SYSTEM_SLEEP,
                         0x00EFFFFF)
        self.assertFalse(activity.NS_ACTIVITY_USER_INITIATED_ALLOWING_IDLE_SYSTEM_SLEEP
                         & activity.NS_ACTIVITY_IDLE_SYSTEM_SLEEP_DISABLED)
        # NSActivityIdleDisplaySleepDisabled (1 << 40) isn't asked for either.
        self.assertFalse(activity.NS_ACTIVITY_USER_INITIATED_ALLOWING_IDLE_SYSTEM_SLEEP
                         & (1 << 40))


class TransferActivityTest(unittest.TestCase):
    def setUp(self):
        self.rt = FakeRuntime()
        self.made = 0

        def factory():
            self.made += 1
            return self.rt
        self.act = activity.TransferActivity(factory)

    def test_nothing_until_a_transfer_runs(self):
        self.act.running(False)
        self.assertEqual(self.rt.calls, [])
        self.assertEqual(self.made, 0)          # the runtime isn't even loaded
        self.assertFalse(self.act.held)

    def test_begins_once_and_ends_once(self):
        for _ in range(3):
            self.act.running(True)
        self.assertTrue(self.act.held)
        self.assertEqual(self.rt.calls, [("begin", activity.REASON)])
        for _ in range(3):
            self.act.running(False)
        self.assertFalse(self.act.held)
        self.assertEqual(self.rt.names(), ["begin", "end"])
        self.assertEqual(self.rt.calls[1][1], 0x1010)     # the token it was given

    def test_again_after_a_pause(self):
        for running in (True, False, True, False):
            self.act.running(running)
        self.assertEqual(self.rt.names(), ["begin", "end", "begin", "end"])
        self.assertEqual(self.made, 1)

    def test_release_ends_it_for_good(self):
        self.act.running(True)
        self.act.release()
        self.act.release()
        self.assertEqual(self.rt.names(), ["begin", "end"])
        self.act.running(True)                  # a late signal while closing
        self.assertEqual(self.rt.names(), ["begin", "end"])
        self.assertFalse(self.act.held)

    def test_release_with_nothing_held(self):
        self.act.release()
        self.assertEqual(self.rt.calls, [])

    def test_a_runtime_that_fails_is_tried_once_and_never_raises(self):
        tries = []

        def broken():
            tries.append(1)
            raise OSError("no Foundation here")
        act = activity.TransferActivity(broken)
        with self.assertLogs(activity.log, "WARNING"):
            act.running(True)
        act.running(False)
        act.running(True)
        act.release()
        self.assertEqual(len(tries), 1)
        self.assertFalse(act.held)

    def test_an_end_that_fails_still_lets_go(self):
        self.act.running(True)
        with mock.patch.object(self.rt, "end", side_effect=OSError):
            self.act.running(False)
        self.assertFalse(self.act.held)
        self.act.running(True)
        self.assertEqual(self.rt.names(), ["begin", "begin"])


class WatchTransfersTest(unittest.TestCase):
    def setUp(self):
        self.rt = FakeRuntime()
        self.manager = FakeManager()
        self.window = Closing()
        darwin = mock.patch.object(activity, "sys", SimpleNamespace(platform="darwin"))
        runtime = mock.patch.object(activity, "_Runtime", lambda: self.rt)
        for patch in (darwin, runtime):
            patch.start()
            self.addCleanup(patch.stop)

    def watch(self):
        return activity.watch_transfers(self.manager, self.window.closing)

    def test_nothing_off_macos(self):
        with mock.patch.object(activity, "sys", SimpleNamespace(platform="linux")):
            self.assertIsNone(self.watch())
        self.manager.add("a", Phase.DOWNLOADING)
        self.assertEqual(self.rt.calls, [])

    def test_only_active_phases_hold_it(self):
        act = self.watch()
        job = self.manager.add("a", Phase.QUEUED)
        for phase in (Phase.SIZING, Phase.PAUSED, Phase.QUEUED):
            self.manager.set(job, phase)
            self.assertFalse(act.held, phase)
        for phase in (Phase.DOWNLOADING, Phase.TRANSFERRING, Phase.MOVING):
            self.manager.set(job, phase)
            self.assertTrue(act.held, phase)
        self.assertEqual(self.rt.names(), ["begin"])

    def test_from_the_first_transfer_to_the_last(self):
        act = self.watch()
        self.assertFalse(act.held)
        one = self.manager.add("one", Phase.DOWNLOADING)
        two = self.manager.add("two", Phase.QUEUED)
        self.manager.set(two, Phase.DOWNLOADING)        # an upload: the same phase
        self.manager.set(one, Phase.MOVING)
        self.assertEqual(self.rt.names(), ["begin"])
        one.phase = Phase.DONE
        self.manager.job_finished.emit("one", True, "")
        self.assertTrue(act.held)                        # two still runs
        self.manager.jobs.remove(two)                    # cancelled and removed
        self.manager.job_removed.emit("two")
        self.assertFalse(act.held)
        self.assertEqual(self.rt.names(), ["begin", "end"])

    def test_a_failure_ends_it(self):
        act = self.watch()
        job = self.manager.add("a", Phase.DOWNLOADING)
        job.phase = Phase.FAILED
        self.manager.job_finished.emit("a", False, "Login failed")
        self.assertFalse(act.held)

    def test_progress_updates_do_not_walk_the_queue(self):
        class NoIteration(list):
            def __iter__(self):
                raise AssertionError("scanned every transfer on a progress update")
        act = self.watch()
        self.manager.jobs = NoIteration()
        job = self.manager.add("a", Phase.DOWNLOADING)
        self.manager.set(job, Phase.MOVING)
        self.assertTrue(act.held)
        self.manager.set(job, Phase.DONE)
        self.assertFalse(act.held)

    def test_a_queue_loaded_with_a_running_job(self):
        self.manager.jobs.append(SimpleNamespace(id="a", phase=Phase.DOWNLOADING))
        act = self.watch()                               # read at once
        self.assertTrue(act.held)
        self.manager.jobs.clear()
        self.manager.jobs_reset.emit()
        self.assertFalse(act.held)

    def test_closing_the_window_ends_it(self):
        act = self.watch()
        self.manager.add("a", Phase.DOWNLOADING)
        # JobManager.shutdown pauses the jobs without a signal; closing comes next.
        self.window.closing.emit()
        self.assertFalse(act.held)
        self.assertEqual(self.rt.names(), ["begin", "end"])
        self.manager.job_changed.emit("a")
        self.assertEqual(self.rt.names(), ["begin", "end"])


class HookTest(unittest.TestCase):
    def test_the_window_watches_its_transfers_on_macos_only(self):
        from ftptus.ui.main_window import MainWindow
        src = inspect.getsource(MainWindow._wire)
        hook = src[src.index('if sys.platform == "darwin":'):]
        self.assertIn("watch_transfers(self.manager, self.closing)", hook)
        self.assertIn("self._transfer_activity =", hook)


CHILD = r"""
import ctypes, ctypes.util, json, sys
from ftptus.macos.activity import _Runtime

class Stats(ctypes.Structure):
    _fields_ = [("blocks_in_use", ctypes.c_uint), ("size_in_use", ctypes.c_size_t),
                ("max_size_in_use", ctypes.c_size_t), ("size_allocated", ctypes.c_size_t)]

libc = ctypes.CDLL(None)
libc.malloc_zone_statistics.argtypes = [ctypes.c_void_p, ctypes.POINTER(Stats)]
cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
cf.CFRunLoopRunInMode.restype = ctypes.c_int32
cf.CFRunLoopRunInMode.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.c_bool]
mode = ctypes.c_void_p.in_dll(cf, "kCFRunLoopDefaultMode")

def blocks():
    # NSProcessInfo leaves two small blocks on the main queue per activity;
    # the app's event loop runs them, here the run loop does.
    cf.CFRunLoopRunInMode(mode, 0.0, False)
    s = Stats()
    libc.malloc_zone_statistics(None, ctypes.byref(s))
    return s.blocks_in_use

objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
objc.sel_registerName.restype = ctypes.c_void_p
objc.sel_registerName.argtypes = [ctypes.c_char_p]
retain_count = ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p)(
    ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value)
RC = objc.sel_registerName(b"retainCount")

rt = _Runtime()
for _ in range(100):
    rt.end(rt.begin("Transferring files"))
before = blocks()
null = 0
counts = set()
for i in range(1000):
    token = rt.begin("Transferring files")
    null += not token
    counts.add(retain_count(token, RC))
    rt.end(token)
    if i % 100 == 99:
        cf.CFRunLoopRunInMode(mode, 0.0, False)
print(json.dumps({"null": null, "retain_counts": sorted(counts),
                  "blocks_grew": blocks() - before}))
"""


@unittest.skipUnless(sys.platform == "darwin", "the real NSProcessInfo is on a Mac")
class RealRuntimeTest(unittest.TestCase):
    def test_begin_and_end_1000_times(self):
        run = subprocess.run([sys.executable, "-c", CHILD], cwd=REPO,
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr[-4000:])
        result = json.loads(run.stdout.strip().splitlines()[-1])
        self.assertEqual(result["null"], 0)
        # Held only by our retain once the pool around begin is gone.
        self.assertEqual(result["retain_counts"], [1])
        # A token kept by mistake costs at least 2 blocks a time (2000 here).
        self.assertLess(result["blocks_grew"], 200, result)


if __name__ == "__main__":
    unittest.main()
