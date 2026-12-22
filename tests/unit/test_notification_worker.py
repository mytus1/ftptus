"""Exercise both notification adapters' shared worker without sending anything."""
import threading
import unittest
from unittest.mock import patch

from ftptus.notification_worker import NotificationWorker


class NotificationTest(unittest.TestCase):
    def test_a_busy_helper_combines_a_burst_and_recovers(self):
        calls = []
        busy, release, combined = threading.Event(), threading.Event(), threading.Event()
        worker = NotificationWorker("test-notification")

        def run(cmd, **options):
            calls.append(cmd)
            if len(calls) == 1:
                busy.set()
                release.wait(3)
                raise OSError("unavailable")
            combined.set()

        with patch("ftptus.notification_worker.subprocess.run", side_effect=run):
            try:
                worker.send(["one"], ["summary"])
                self.assertTrue(busy.wait(1))
                for i in range(100):
                    worker.send([str(i)], ["summary"])
                self.assertEqual(calls, [["one"]])
            finally:
                release.set()
            self.assertTrue(combined.wait(1))
            self.assertEqual(calls, [["one"], ["summary"]])
