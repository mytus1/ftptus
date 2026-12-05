"""Byte counts over 2 GiB must survive Qt signals intact.

Qt's `int` is 32 bits, so a signal declared with int would wrap or fail for a
5.8 GiB folder.  Each value is sent both directly and through a queued
connection, which copies the arguments the way a cross-thread emit does
(the move runs on a worker thread, SFTP results come from the asyncio thread).
"""
from __future__ import annotations

import unittest

from PySide6.QtCore import QCoreApplication, Qt

from ftptus.jobs import Job, MoveWorker
from ftptus.sftp import SftpBackend

APP = QCoreApplication.instance() or QCoreApplication([])

LARGE = (6_228_676_078, 212_312_789_504, 5_000_000_000)   # 5.8 GiB, 198 GiB, 4.7 GiB
CONNECTIONS = {"direct": Qt.ConnectionType.DirectConnection,
               "queued": Qt.ConnectionType.QueuedConnection}


def deliver(signal, first_arg: str, values, connection) -> list:
    received: list = []
    signal.connect(lambda _first, n: received.append(n), connection)
    for value in values:
        signal.emit(first_arg, value)
    QCoreApplication.processEvents()      # delivers the queued emits
    return received


class SizeReadyTest(unittest.TestCase):
    def setUp(self):
        self.backend = SftpBackend()       # starts its idle loop thread; no connection
        self.addCleanup(self.backend.shutdown)    # stops and closes its loop

    def test_folder_sizes_over_2_gib_arrive_unchanged(self):
        for name, connection in CONNECTIONS.items():
            with self.subTest(connection=name):
                got = deliver(self.backend.size_ready, "/x", LARGE, connection)
                self.assertEqual(got, list(LARGE))


class MoveProgressTest(unittest.TestCase):
    def test_move_progress_over_2_gib_arrives_unchanged(self):
        job = Job(name="x", remote_path="/x", is_dir=False, destination="/srv/test-drive")
        for name, connection in CONNECTIONS.items():
            with self.subTest(connection=name):
                mover = MoveWorker(job)        # never started
                got = deliver(mover.progressed, job.id, LARGE, connection)
                self.assertEqual(got, list(LARGE))


if __name__ == "__main__":
    unittest.main()
