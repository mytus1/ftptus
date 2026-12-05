#!/usr/bin/env python3
"""Measure the README's speed numbers with the real FTPtus transfer engine.

    .venv/bin/python tools/readme_benchmark.py     # about two minutes

Starts a test FTP server on this computer (127.0.0.1, nothing leaves it),
then downloads the same random file with 1, 4, 8 and 16 segments through
FTPtus's own JobManager and lftp, timing each from "added" to "Done" and
checking every byte.  Each is run RUNS times; the middle time is kept, and
the spread is recorded with it.  Two set-ups:

  capped    the server lets each connection send at most CAP bytes a second,
            standing in for a server, or a distance, that holds one
            connection back;
  uncapped  no limit at all: both ends on one computer, so one connection
            is already as fast as the disk.

Writes docs/images/benchmark.json, which tools/readme_graphic.py draws.
Needs pyftpdlib (python-pyftpdlib on Arch) and lftp.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
import tests.unit  # noqa: E402,F401  (a sandboxed FTPTUS_HOME: nothing real is touched)
from tests.unit import test_lftp_ftp_live as live  # noqa: E402

from PySide6.QtCore import QCoreApplication  # noqa: E402

from ftptus.config import Settings  # noqa: E402
from ftptus.jobs import JobManager, Phase  # noqa: E402

MiB = 1024 * 1024
CAP = 2 * MiB              # per connection, in the capped set-up
CAPPED_SIZE = 64 * MiB
UNCAPPED_SIZE = 512 * MiB
SEGMENTS = (1, 4, 8, 16)
RUNS = 5
OUT = REPO / "docs" / "images" / "benchmark.json"

app = QCoreApplication([])


def md5(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(MiB), b""):
            h.update(block)
    return h.hexdigest()


def download(server, work: Path, segments: int, name: str, run_no: int) -> float:
    s = Settings()
    s.protocol, s.host, s.port, s.user = "ftp", "127.0.0.1", server.port, live.USER
    s.notifications = False
    s.segments, s.parallel_files = segments, 1
    s.staging_dir = str(work / "staging")
    m = JobManager(s)
    m.set_password(live.PASSWORD)
    dest = work / f"n{segments}-{run_no}"
    dest.mkdir()
    start = time.monotonic()
    job = m.add(name, f"/{name}", False, str(dest))
    while not job.phase.is_terminal and time.monotonic() - start < 600:
        app.processEvents()
        time.sleep(0.01)
    took = time.monotonic() - start
    if job.phase != Phase.DONE:
        raise SystemExit(f"{segments} segments: {job.phase} {job.error!r}")
    return took


def run(label: str, size: int, rate: int) -> dict:
    work = Path(tempfile.mkdtemp(prefix=f"ftptus-bench-{label}-"))
    home = work / "home"
    home.mkdir()
    name = "test-file.bin"
    with open(home / name, "wb") as f:
        for _ in range(size // MiB):
            f.write(os.urandom(MiB))
    want = md5(home / name)
    server = live._Server(home, work, rate=rate)
    results = []
    try:
        for n in SEGMENTS:
            times = []
            for run_no in range(RUNS):
                times.append(download(server, work, n, name, run_no))
                got = work / f"n{n}-{run_no}" / name
                if md5(got) != want:
                    raise SystemExit(f"{n} segments: the bytes differ")
                got.unlink()
            took = sorted(times)[len(times) // 2]
            results.append({"segments": n, "seconds": round(took, 2),
                            "runs": [round(t, 2) for t in times],
                            "mib_per_s": round(size / MiB / took, 1)})
            print(f"{label:9} {n:2} segments: {took:6.2f} s  {size / MiB / took:7.1f} MiB/s  "
                  f"runs {', '.join(f'{t:.2f}' for t in times)}  bytes OK", flush=True)
    finally:
        server.stop()
        subprocess.run(["rm", "-rf", str(work)])
    return {"file_mib": size // MiB, "cap_mib_per_s_per_connection": rate / MiB if rate else None,
            "results": results}


def main() -> None:
    lftp = subprocess.run(["lftp", "--version"], capture_output=True, text=True).stdout.split("|")[1].strip()
    data = {
        "what": "FTPtus's JobManager and lftp downloading one file from a pyftpdlib FTP server "
                "on 127.0.0.1; seconds from adding the transfer to Done; every byte checked",
        "measured": time.strftime("%Y-%m-%d"),
        "runs": RUNS,
        "machine": f"{platform.system()} {platform.machine()}",
        "lftp": lftp,
        "capped": run("capped", CAPPED_SIZE, CAP),
        "uncapped": run("uncapped", UNCAPPED_SIZE, 0),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, indent=2) + "\n")
    print(OUT)


if __name__ == "__main__":
    main()
