#!/usr/bin/env python3
"""Make the README's screenshots: the real window, offscreen, with made-up
files on a made-up computer and server (nothing real is read or shown).

    python3 tools/readme_screenshots.py            # the window and the gallery
    python3 tools/readme_screenshots.py gallery    # only the gallery

Writes docs/images/screenshot-{dark,light}.png, and the gallery's close-ups
(docs/images/gallery-*-{dark,light}.png), which are frames the UI previews in
tests/previews/ draw.  Run it on KDE for the README's usual look: elsewhere
the previews use that system's own font.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "previews"))

from _harness import (DOWNLOADS, SANDBOX, MappedLocalBackend, fake_settings,  # noqa: E402
                      install_fakes, make_app, pump, set_theme)

import _harness  # noqa: E402

app = make_app("dark")
install_fakes()
# A roomier made-up disk than the previews', so nothing ticked is too big.
for _path in (DOWNLOADS, str(_harness.HOME)):
    _harness.FAKE_DRIVES[_path] = ("This computer", "ext4", 1_840_000_000_000, "/")

from ftptus.jobs import Job, Phase  # noqa: E402
from ftptus.sftp import Listing, RemoteEntry  # noqa: E402
from ftptus.ui.main_window import MainWindow  # noqa: E402

MainWindow._autoconnect = lambda self: None          # never touch the network
OUT = REPO / "docs" / "images"
SERVER = "/srv/files"
COMPUTER = SANDBOX / "readme-computer"
DAY = 86400


def make_computer() -> None:
    """Made-up files (sparse: no real disk space) in the stand-in Downloads."""
    now = time.time()

    def f(path: str, size: int, age: float) -> None:
        real = COMPUTER / path.lstrip("/")
        real.parent.mkdir(parents=True, exist_ok=True)
        with open(real, "wb") as fh:
            fh.truncate(size)
        os.utime(real, (now - age, now - age))

    for i in range(1, 9):
        f(f"{DOWNLOADS}/Lisbon trip 2025/IMG_{4810 + i}.heic", 3_400_000 + i * 90_000, DAY * 20)
    for i in range(1, 4):
        f(f"{DOWNLOADS}/Studio sessions/Take {i}.wav", 410_000_000 + i * 9_000_000, DAY * 6)
    f(f"{DOWNLOADS}/Website backup/site-2026-11-27.tar.zst", 2_800_000_000, DAY)
    f(f"{DOWNLOADS}/Holiday in Lisbon (4K).mov", 4_200_000_000, 3600 * 5)
    f(f"{DOWNLOADS}/Linux desktop 26.04 (amd64).iso", 6_100_000_000, DAY * 3)
    f(f"{DOWNLOADS}/Podcast - Episode 41.mp3", 86_000_000, DAY * 2)
    f(f"{DOWNLOADS}/Invoice-0042.pdf", 120_000, DAY * 40)
    f(f"{DOWNLOADS}/Notes.md", 2_400, 900)


def server_listing() -> Listing:
    now = time.time()
    rows = [
        ("Concert 2026 (4K multicam)", True, 0, DAY * 2),
        ("Raw footage - Day 1", True, 0, DAY * 5),
        ("Linux images", True, 0, DAY * 12),
        ("Backups", True, 0, DAY * 30),
        ("Open Movie Night (2026) 4K HDR.mkv", False, 22_400_000_000, 3600 * 7),
        ("Concert 2026 - Main stage.mkv", False, 14_800_000_000, DAY),
        ("Field recordings (FLAC).zip", False, 1_800_000_000, DAY * 9),
        ("Server notes.txt", False, 3_100, DAY * 60),
    ]
    entries = [RemoteEntry(n, f"{SERVER}/{n}", d, s, now - age) for n, d, s, age in rows]
    entries.sort(key=lambda e: e.sort_key)
    return Listing(path=SERVER, entries=entries)


def add_jobs(w: MainWindow) -> None:
    m = w.manager
    m._timer.stop()
    m.jobs.clear()
    specs = [
        ("Open Movie Night (2026) 4K HDR.mkv", False, "download", Phase.DOWNLOADING,
         dict(total_bytes=22_400_000_000, done_bytes=9_300_000_000, speed=104_000_000,
              eta=126, connections=16)),
        ("Holiday in Lisbon (4K).mov", False, "upload", Phase.DOWNLOADING,
         dict(total_bytes=4_200_000_000, done_bytes=1_600_000_000, speed=11_200_000, eta=232)),
        ("Concert 2026 (4K multicam)", True, "download", Phase.QUEUED,
         dict(total_bytes=61_000_000_000)),
        ("Field recordings (FLAC).zip", False, "download", Phase.DONE,
         dict(total_bytes=1_800_000_000, done_bytes=1_800_000_000)),
        ("Website backup", True, "upload", Phase.DONE,
         dict(total_bytes=2_800_000_000, done_bytes=2_800_000_000)),
    ]
    for name, is_dir, direction, phase, attrs in specs:
        if direction == "upload":
            job = Job(name=name, remote_path=f"{SERVER}/{name}", is_dir=is_dir,
                      destination=SERVER, direction="upload",
                      local_source=f"{DOWNLOADS}/{name}", local_name=name)
        else:
            job = Job(name=name, remote_path=f"{SERVER}/{name}", is_dir=is_dir,
                      destination=DOWNLOADS)
        job.set_server(w.settings)
        job.phase = phase
        for k, v in attrs.items():
            setattr(job, k, v)
        m.jobs.append(job)
    m.jobs_reset.emit()


def shoot(theme_name: str) -> Path:
    set_theme(theme_name)
    settings = fake_settings()
    settings.local_folder = DOWNLOADS
    w = MainWindow(settings, local_backend=MappedLocalBackend(COMPUTER))
    w.manager._timer.stop()
    w.resize(1440, 860)
    b = w.backend
    b.list_dir = lambda *_a: None
    b.recursive_size = lambda *_a: None
    b._remember(server_listing())
    b._root_path, b._ready = SERVER, True
    b.connected.emit("Connected via key")
    w.show()
    pump(0.6)
    for name in ("Open Movie Night (2026) 4K HDR.mkv", "Concert 2026 - Main stage.mkv"):
        w.browser.check_entry(name)
    add_jobs(w)
    pump(1.2)
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"screenshot-{theme_name}.png"
    w.grab().save(str(path))
    w.backend._ready = False
    w.confirm_quit = False
    w.close()
    pump(0.2)
    return path


# Gallery close-up -> (preview script, the frame it draws, without -light/-dark)
GALLERY = {
    "setup": ("onboarding.py", "onboarding-wizard-welcome"),
    "trust": ("onboarding.py", "onboarding-trust"),
    "clash": ("conflict_dialog.py", "conflict-facts-file"),
    "later": ("schedule.py", "schedule-dialog-tonight"),
}


def gallery() -> None:
    import shutil
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        for script in sorted({s for s, _ in GALLERY.values()}):
            subprocess.run([sys.executable, str(REPO / "tests" / "previews" / script)],
                           env={**os.environ, "PREVIEW_OUT": tmp}, check=True,
                           stdout=subprocess.DEVNULL)
        for name, (_script, frame) in GALLERY.items():
            for theme_name in ("light", "dark"):
                path = OUT / f"gallery-{name}-{theme_name}.png"
                shutil.copyfile(Path(tmp) / f"{frame}-{theme_name}.png", path)
                print(path)


if __name__ == "__main__":
    if sys.argv[1:] != ["gallery"]:
        make_computer()
        for name in ("dark", "light"):
            print(shoot(name))
    gallery()
