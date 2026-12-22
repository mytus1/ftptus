"""Run repeated upload/download batches against a disposable loopback server.

python3 tests/transfer_soak.py [batches]
Uses a fresh queue and real lftp. Samples only this process between batches.
"""
from __future__ import annotations

import gc
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.unit import test_lftp_ftp_live as live  # installs a private FTPTUS_HOME

from PySide6.QtCore import QCoreApplication
from ftptus.config import Settings
from ftptus.jobs import JobManager, Phase


def sample() -> None:
    gc.collect()
    fds = Path("/proc/self/fd")
    status = Path("/proc/self/status")
    count = len(list(fds.iterdir())) if fds.exists() else "n/a"
    rss = next((line for line in status.read_text().splitlines()
                if line.startswith("VmRSS:")), "") if status.exists() else ""
    print(f"{threading.active_count()} threads, {count} descriptors, {rss}", flush=True)


def run(work: Path, batches: int) -> None:
    app = QCoreApplication([])
    remote, local = work / "server", work / "computer"
    remote.mkdir()
    local.mkdir()
    server = live._Server(remote, work, perm="elradfmwMT")
    settings = Settings(protocol="ftp", host="127.0.0.1", user=live.USER, port=server.port,
                        notifications=False, segments=2, concurrent_jobs=3,
                        staging_dir=str(work / "staging"))
    manager = JobManager(settings)
    manager.set_password(live.PASSWORD)
    try:
        for i in range(batches):
            settings.verbose_logging = bool(i % 2)
            payload = os.urandom(512 * 1024)
            for j in range(4):
                name = f"sample-{j}.bin"
                (remote / name).write_bytes(payload)
                manager.add(name, "/" + name, False, str(local), len(payload))
                (local / f"out-{j}").write_bytes(payload)
                manager.add_upload(str(local / f"out-{j}"), f"/upload-{j}", False)
            deadline = time.monotonic() + 45
            while not all(job.phase is Phase.DONE for job in manager.jobs):
                app.processEvents()
                if time.monotonic() > deadline or any(job.phase is Phase.FAILED for job in manager.jobs):
                    raise RuntimeError([(job.phase, job.error) for job in manager.jobs])
                time.sleep(.01)
            for j in range(4):
                for path in (local / f"sample-{j}.bin", remote / f"upload-{j}"):
                    if path.read_bytes() != payload:
                        raise RuntimeError(f"Wrong contents in {path.name}")
                    path.unlink()
            manager.clear_finished()
            app.processEvents()
            if manager.jobs or manager._procs or manager._pipes or manager._logs:
                raise RuntimeError("Finished jobs retained resources")
            if not i or (i + 1) % 5 == 0 or i + 1 == batches:
                print(f"{8 * (i + 1)} transfers:", end=" ")
                sample()
    finally:
        manager.shutdown()
        server.stop()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp), int(sys.argv[1]) if len(sys.argv) > 1 else 25)
