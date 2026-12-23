"""Preview of the Transfers list (downloads and uploads): every state in both
themes, wide and narrow, long names, a selection of every status and a
hovered row with its action button, the Undo notice, sorted columns, the
empty state, plus checks of the wording (both directions), places in line,
live updates (one row repainted, nothing reset, selection and scroll kept),
sorting by every column, resizing and remembering the columns (a state saved
by the list before "Save to" became "To" too), the menus, header actions and
keys (against a spy), the row buttons, Space, Pause all, Show on the server,
removing with Undo (through real clicks and keys), the contrast of every
text colour against the fill really behind it, names shown as plain text, a
live theme switch and 1,000 transfers.

    python tests/previews/downloads_panel.py

Nothing is transferred: the manager's scheduler is stopped, and the "Open
folder" launcher and folder check are replaced so no file manager opens and
no real folder is looked at.  Prints "problems: none" (exit 0) when every
check passes; exits non-zero if any check fails or Qt / Python report a
problem.
"""
import base64
import dataclasses
import sys
import time
import warnings
from unittest.mock import patch

from _harness import (
    DOWNLOADS, MEDIA, MEDIA_TV, OUT, ROOT, fake_jobs, fake_settings, install_fakes, make_app,
    pump, set_theme, snap,
)

warnings.simplefilter("default")
app = make_app("dark")
install_fakes()

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer, QtMsgType, qInstallMessageHandler  # noqa: E402
from PySide6.QtGui import QContextMenuEvent, QGuiApplication  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QHeaderView, QMenu  # noqa: E402

from ftptus import places  # noqa: E402
from ftptus.jobs import UPLOAD_TAKEN, Job, JobManager, Phase  # noqa: E402
from ftptus.ui import downloads_panel as dp  # noqa: E402
from ftptus.ui.downloads_panel import (  # noqa: E402
    COLUMNS, DownloadsPanel, MoveMeter, card_state, lower_first, ordinal, queue_positions,
    row_state, status_text,
)
from ftptus.ui.theme import XS, colors, contrast, mix  # noqa: E402
from ftptus.ui.widgets import plain_tooltip  # noqa: E402

DL = DOWNLOADS
SERVER = "/srv/files"                       # where the sample uploads go on the server
LOCAL = "/home/user/Videos"                 # where they come from
# A header state saved by the list as it was before this round ("Save to"
# column; Name widened to 420 px, Speed hidden, sorted by Size, largest
# first), so a window's saved settings keep working.
OLD_HEADER_STATE = (
    "AAAA/wAAAAAAAAABAAAAAQAAAAMBAAAAAAAAAAAAAAAHEAAAAAEAAAAEAAAAZAAAA5gAAAAHAAEAAQAAAAAAAAAAAAAAAGQA"
    "AAAxAAAAgQAAAAAAAAAHAAABpAAAAAEAAAAAAAAAZAAAAAEAAAAAAAAAZAAAAAEAAAAAAAAAZAAAAAEAAAAAAAAAAAAAAAEA"
    "AAAAAAAAZAAAAAEAAAAAAAAAZAAAAAEAAAAAAAAD6AAAAABkAAAAAQAAAAAAAAAAAAAAAQ==")
(COL_NAME, COL_STATUS, COL_PROGRESS, COL_SIZE, COL_SPEED, COL_ETA,
 COL_PLACE) = range(len(COLUMNS))
shots: list = []
problems: list[str] = []
qt_messages: list[str] = []
py_errors: list[str] = []


def offscreen_note(ctx, msg: str) -> bool:
    """The offscreen platform describing itself when a popup or tooltip opens
    ("This plugin does not support raise()"), and KDE's window-system helper
    finding no plugin for it: facts about the preview setup, not problems."""
    return msg.startswith("This plugin does not support") or ctx.category == "kf.windowsystem"


def on_qt(kind, ctx, msg):
    if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg) \
            and not offscreen_note(ctx, msg):
        qt_messages.append(msg)


qInstallMessageHandler(on_qt)
_hook = sys.excepthook


def on_error(kind, value, tb):
    py_errors.append(f"{kind.__name__}: {value}")
    _hook(kind, value, tb)


sys.excepthook = on_error


def check(ok: bool, what: str) -> None:
    print(("  ok   " if ok else "  FAIL ") + what)
    if not ok:
        problems.append(what)


def shot(widget, name, size):
    path = snap(widget, name, size=size)
    shots.append(path)
    return path


def new_manager() -> JobManager:
    manager = JobManager(fake_settings())
    manager._timer.stop()          # fake_jobs stops it too; never let it tick

    def measured_at_once(job, _manager=manager):
        """Resume / Try again on an upload measures it on this computer first:
        here it is "measured" at once, without looking at any disk."""
        job.phase, job.waiting_reason = Phase.QUEUED, ""
        _manager.job_changed.emit(job.id)
    manager._measure_upload = measured_at_once
    return manager


def new_panel(manager) -> DownloadsPanel:
    panel = DownloadsPanel(manager)
    panel.opener = lambda path: True              # never a real file manager
    panel.folder_exists = lambda path: True       # never stat the user's real folders
    return panel


def spy_on(manager) -> list:
    calls = []
    for name in ("pause", "cancel", "enqueue_again", "remove", "clear_finished",
                 "resume_all", "retry_all", "pause_all"):
        original = getattr(manager, name)

        def spy(*args, _name=name, _original=original):
            calls.append((_name, *args))
            return _original(*args)
        setattr(manager, name, spy)
    return calls


def by_name(jobs, start):
    return next(j for j in jobs if j.name.startswith(start))


def make_job(manager, name, dest=DL, phase=Phase.QUEUED, **attrs) -> Job:
    job = Job(name=name, remote_path=f"{ROOT}/{name}", is_dir="." not in name[-5:], destination=dest)
    job.phase = phase
    for k, v in attrs.items():
        setattr(job, k, v)
    manager.jobs.append(job)
    return job


def make_upload(manager, name, phase=Phase.QUEUED, folder=SERVER, source=LOCAL, **attrs) -> Job:
    """An upload of `source`/`name` into the server folder `folder`."""
    job = Job(name=name, remote_path=f"{folder}/{name}", is_dir="." not in name[-5:],
              destination=folder, direction="upload", local_source=f"{source}/{name}")
    job.phase = phase
    for k, v in attrs.items():
        setattr(job, k, v)
    manager.jobs.append(job)
    return job


def some_uploads(manager) -> list[Job]:
    """An upload in every state (appended after whatever is there)."""
    return [
        make_upload(manager, "holiday.mkv", Phase.DOWNLOADING, total_bytes=1_200_000_000,
                    done_bytes=480_000_000, speed=11_500_000, eta=92, connections=4),
        make_upload(manager, "Family Photos 2025", Phase.SIZING),
        make_upload(manager, "garden-tour.mp4", Phase.QUEUED, total_bytes=820_000_000),
        make_upload(manager, "Recipes", Phase.PAUSED, total_bytes=2_000_000_000,
                    done_bytes=500_000_000),
        make_upload(manager, "minutes-2026.odt", Phase.FAILED, total_bytes=48_000,
                    error=UPLOAD_TAKEN),
        make_upload(manager, "Wedding Album", Phase.DONE, total_bytes=3_400_000_000,
                    done_bytes=3_400_000_000, folder=f"{SERVER}/Photos and more/2026"),
    ]


def mixed_jobs(manager) -> list[Job]:
    """fake_jobs (a download in every state) followed by an upload in every state."""
    jobs = fake_jobs(manager)
    jobs += some_uploads(manager)
    manager.jobs_reset.emit()
    return jobs


def menu_texts(panel, job_ids) -> list[str]:
    menu = panel.menu_for(job_ids)
    out = [a.text() for a in menu.actions() if a.text()]
    menu.deleteLater()
    return out


def trigger(panel, job_ids, text) -> bool:
    menu = panel.menu_for(job_ids)
    action = next((a for a in menu.actions() if a.text() == text), None)
    if action is not None:
        action.trigger()
    menu.deleteLater()
    return action is not None


def click_header(panel, col) -> None:
    header = panel.view.header()
    x = header.sectionViewportPosition(col) + header.sectionSize(col) // 2
    QTest.mouseClick(header.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(x, header.height() // 2))
    pump(0.02)


def row_point(panel, job_id, col=COL_NAME) -> QPoint:
    return panel.view.visualRect(panel.view.index_of(job_id, col)).center()


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class ModelSpy(QObject):
    """Counts what the list's proxy model tells the view."""

    def __init__(self, model):
        super().__init__()
        self.rows: list[int] = []
        self.resets = self.layouts = self.inserted = self.removed = 0
        model.dataChanged.connect(lambda a, b, *_: self.rows.extend(range(a.row(), b.row() + 1)))
        model.modelReset.connect(lambda: self._bump("resets"))
        model.layoutChanged.connect(lambda *_: self._bump("layouts"))
        model.rowsInserted.connect(lambda *_: self._bump("inserted"))
        model.rowsRemoved.connect(lambda *_: self._bump("removed"))

    def _bump(self, name):
        setattr(self, name, getattr(self, name) + 1)

    def clear(self):
        self.rows.clear()
        self.resets = self.layouts = self.inserted = self.removed = 0


class LayoutCounter(QObject):
    """Counts LayoutRequest events: a progress tick should cause none."""

    def __init__(self):
        super().__init__()
        self.count = 0

    def eventFilter(self, obj, event):  # noqa: N802
        if event.type() == QEvent.LayoutRequest:
            self.count += 1
        return False


def close_popups_later(seen: list, delay=80):
    def close():
        popup = QApplication.activePopupWidget()
        if isinstance(popup, QMenu):
            seen.append([a.text() for a in popup.actions() if a.text()])
            popup.close()
    QTimer.singleShot(delay, close)


def every_state(manager) -> list[Job]:
    """A long list: every wording, places in line, a drive that isn't plugged
    in, two failures, three downloads that finished earlier."""
    manager._timer.stop()
    for name, size in (("The Wanderers - Afterglow (2025) [WEB V0]", 64_000_000),
                       ("Lantern.Street.S01.2160p.WEB-DL.DDP5.1.HDR.H.265-NoGrp", 61_200_000_000),
                       ("Amber.Lane.S02E12.1080p.WEB.h264-NoGrp.mkv", 3_100_000_000)):
        make_job(manager, name, MEDIA_TV, Phase.DONE, total_bytes=size, done_bytes=size)
    jobs = [
        make_job(manager, "Quiet.Harbor.The.Series.S01.1080p.VMEO.WEB-DL.AAC2.0.x264-NoGrp", MEDIA_TV,
                 Phase.DOWNLOADING, total_bytes=6_228_676_078, done_bytes=2_412_000_000,
                 speed=41_500_000, eta=92, connections=32, use_staging=True),
        make_job(manager, "Parakeets.2025.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv", MEDIA_TV,
                 Phase.MOVING, total_bytes=4_069_000_000, done_bytes=4_069_000_000,
                 move_total=4_069_000_000, move_done=1_750_000_000, use_staging=True),
        make_job(manager, "Bramble 1080p [SUB]", DL, Phase.SIZING),
        make_job(manager, "Blue.Coast.2010.1080p.BluRay.DTS.x264.GRP-01.mkv", DL,
                 total_bytes=16_400_000_000),
        make_job(manager, "The.Lantern.Keepers.S03.1080p.WEB-DL.DDP5.1.H.264-NoGrp", MEDIA_TV,
                 total_bytes=22_000_000_000, waiting_reason="Waiting for Media to be plugged in"),
        make_job(manager, "Silver.Fields.2024.S01E01.2160p.WEB-DL.mkv", DL,
                 total_bytes=7_900_000_000),
        make_job(manager, "Glass.Meridian.2024.2160p.UHD.BluRay.x265-GRP-01.mkv", DL,
                 total_bytes=31_000_000_000, done_bytes=4_200_000_000),
        make_job(manager, "Orchard Games 11-08-2024 Rowing Finals 720p50_EN_Sportcast.mp4", MEDIA_TV,
                 Phase.PAUSED, total_bytes=5_640_000_000, done_bytes=2_030_000_000),
        make_job(manager, "Music", DL, Phase.CANCELLED, total_bytes=9_000_000_000,
                 done_bytes=1_100_000_000),
        make_job(manager, "notes.txt", MEDIA_TV, Phase.FAILED, total_bytes=1483,
                 error="lftp exited with status 1. Login failed: Permission denied"),
        make_job(manager, "Orbit.Lines.2023.2160p.BluRay.x265.mkv", MEDIA_TV, Phase.FAILED,
                 total_bytes=48_000_000_000, done_bytes=12_000_000_000,
                 error=f"Not enough space: Media ({MEDIA}) has 1.2 GB free "
                       "but 36.0 GB is needed"),
    ]
    jobs += some_uploads(manager)
    manager.jobs_reset.emit()
    return jobs


def many_jobs(manager, n, running=0) -> list[Job]:
    """n downloads with long, realistic names; the first `running` are
    downloading, the rest a mix of waiting, paused and done."""
    names = ["Quiet.Harbor.The.Series.S01E{:02d}.1080p.VMEO.WEB-DL.AAC2.0.x264-NoGrp.mkv",
             "Blue.Coast.Part.{:02d}.2010.1080p.BluRay.DTS.x264.GRP-01.mkv",
             "Bramble 1080p [SUB] Disc {:02d}"]
    out = []
    for i in range(n):
        name = names[i % 3].format(i + 1)
        job = Job(name=name, remote_path=f"{ROOT}/{name}", is_dir=i % 3 == 2,
                  destination=MEDIA_TV if i % 2 else DL)
        job.total_bytes = 2_000_000_000 + i * 97_000_000
        if i < running:
            job.phase = Phase.DOWNLOADING
            job.done_bytes = job.total_bytes * ((i * 7) % 100) // 100
            job.speed, job.eta, job.connections = 12_000_000 + i * 310_000, 60 + i * 13, 16
        else:
            job.phase = (Phase.QUEUED, Phase.PAUSED, Phase.DONE, Phase.QUEUED)[i % 4]
            job.done_bytes = job.total_bytes if job.phase is Phase.DONE else (
                job.total_bytes // 3 if job.phase is Phase.PAUSED else 0)
        manager.jobs.append(job)
        out.append(job)
    return out


# ---- 1. renders: every state, both themes, wide / narrow / tall --------------
for theme_name in ("dark", "light"):
    set_theme(theme_name)
    manager = new_manager()
    panel = new_panel(manager)
    jobs = mixed_jobs(manager)
    shot(panel, f"transfers-wide-{theme_name}", (1300, 440))
    shot(panel, f"transfers-narrow-{theme_name}", (900, 440))
    # A selected row of every status, and the pointer on another one.
    panel.select([j.id for j in jobs if not j.name.startswith(("Bramble", "Blue.Coast", "garden"))])
    QTest.mouseMove(panel.view.viewport(), row_point(panel, by_name(jobs, "Blue.Coast").id))
    shot(panel, f"transfers-selected-{theme_name}", (1300, 440))
    panel.view.setFocus(Qt.TabFocusReason)
    shot(panel, f"transfers-selected-focused-{theme_name}", (1300, 440))
    panel.close()

    clock = FakeClock()
    dp._clock = clock
    manager = new_manager()
    panel = new_panel(manager)
    jobs = every_state(manager)
    mover = by_name(jobs, "Parakeets")
    for step in range(4):                     # a few seconds of moving: time left is known
        clock.t += 1.0
        mover.move_done += 13_000_000
        manager.job_changed.emit(mover.id)
    done_now = by_name(jobs, "Silver.Fields")
    done_now.phase, done_now.done_bytes = Phase.DONE, done_now.total_bytes
    manager.job_changed.emit(done_now.id)
    pump(0.05)
    shot(panel, f"transfers-states-{theme_name}", (1300, 620))
    shot(panel, f"transfers-states-narrow-{theme_name}", (900, 620))
    shown = panel.summary.shown_text()
    check(shown.startswith("1 downloading · 1 uploading") and shown.endswith("3 couldn't finish")
          and panel.summary.fontMetrics().horizontalAdvance(shown) <= panel.summary.width(),
          f"900 px: the summary keeps what matters ({shown!r})")
    panel.view.sortByColumn(COL_STATUS, Qt.AscendingOrder)
    shot(panel, f"transfers-sorted-status-{theme_name}", (1300, 620))
    panel.view.sortByColumn(COL_PROGRESS, Qt.DescendingOrder)
    shot(panel, f"transfers-sorted-progress-{theme_name}", (900, 620))
    panel.close()
    dp._clock = time.monotonic

    empty = new_panel(new_manager())
    shot(empty, f"transfers-empty-{theme_name}", (1300, 120))
    shot(empty, f"transfers-empty-narrow-{theme_name}", (900, empty.minimumSizeHint().height()))
    empty.close()

    # The row buttons under the pointer, and the Undo notice.
    manager = new_manager()
    panel = new_panel(manager)
    jobs = mixed_jobs(manager)
    panel.resize(1300, 440)
    panel.show()
    pump(0.1)
    panel.select([by_name(jobs, "Wedding").id])
    QTest.mouseMove(panel.view.viewport(), row_point(panel, by_name(jobs, "holiday").id))
    pump(0.05)
    QTest.mouseMove(panel.view.viewport(),
                    panel.view.button_rect(panel.row_for(by_name(jobs, "holiday").id)).center())
    shot(panel, f"transfers-row-button-{theme_name}", (1300, 440))
    panel.select([by_name(jobs, "Quiet").id])
    panel.view.setFocus(Qt.TabFocusReason)
    QTest.keyClick(panel.view, Qt.Key_Delete)
    shot(panel, f"transfers-undo-{theme_name}", (1300, 440))
    shot(panel, f"transfers-undo-narrow-{theme_name}", (900, 440))
    panel.select([by_name(jobs, "Parakeets").id, by_name(jobs, "Recipes").id,
                  by_name(jobs, "holiday").id])
    QTest.keyClick(panel.view, Qt.Key_Delete)
    shot(panel, f"transfers-undo-several-{theme_name}", (1300, 440))
    panel.undo_notice.undo_button.setFocus(Qt.TabFocusReason)
    shot(panel, f"transfers-undo-focus-{theme_name}", (1300, 440))
    panel.undo_removal()
    panel.commit_pending_removals()
    panel.close()

# ---- 2. wording: exactly the Round 2 spec, split into columns --------------
print("wording")
set_theme("dark")
manager = new_manager()
panel = new_panel(manager)
jobs = fake_jobs(manager)
panel.resize(1300, 400)
panel.show()
pump(0.05)
expected = {     # Status column · Details / tooltip line
    "Quiet.Harbor": ("Downloading", "Downloading · 2.4 of 6.2 GB · 41.5 MB/s · about 2 min left"),
    "Parakeets": ("Moving to Media", "Moving to Media · 43%"),
    "Bramble": ("Getting ready…", "Getting ready…"),
    "Blue.Coast": ("Waiting · next in line", "Waiting · next in line"),
    "The Wanderers": ("Downloaded", "Downloaded · 64.0 MB"),
    "Orchard": ("Paused · downloading", "Paused · 2.0 of 5.6 GB downloaded"),
    "Music": ("Paused · downloading", "Paused · 1.1 of 9.0 GB downloaded"),
    "notes.txt": ("Couldn't download · the server didn't accept the login",
                  "Couldn't download · the server didn't accept the login"),
}
for start, (status, line) in expected.items():
    job = by_name(jobs, start)
    check(panel.status_text(job.id) == status, f"{start}: Status {status!r} (got {panel.status_text(job.id)!r})")
    check(panel.status_line(job.id) == line == status_text(job, manager),
          f"{start}: full line {line!r} agrees with status_text() (Details)")
    check(line.startswith(panel.state_for(job.id).card.lead),
          f"{start}: the Status column starts with the line's own words")
columns = {      # Progress · Size · Speed · Time left · To
    "Quiet.Harbor": ("39%", "2.4 of 6.2 GB", "41.5 MB/s", "about 2 min", "Media › TV Shows"),
    "Parakeets": ("43%", "1.8 of 4.1 GB", "", "", "Media › TV Shows"),
    "Bramble": ("", "", "", "", "Downloads"),
    "Blue.Coast": ("", "16.4 GB", "", "", "Downloads"),
    "The Wanderers": ("100%", "64.0 MB", "", "", "Downloads"),
    "Orchard": ("36%", "2.0 of 5.6 GB", "", "", "Media › TV Shows"),
    "Music": ("12%", "1.1 of 9.0 GB", "", "", "Downloads"),
    "notes.txt": ("", "1.5 kB", "", "", "Media › TV Shows"),
}
for start, want in columns.items():
    jid = by_name(jobs, start).id
    got = tuple(panel.cell_text(jid, c) for c in ("Progress", "Size", "Speed", "Time left", "To"))
    check(panel.cell_text(jid, "Save to") == got[-1], f"{start}: the old title still finds the To column")
    check(got == want, f"{start}: columns {got}")
    check(panel.cell_text(jid, "Name") == by_name(jobs, start).name, f"{start}: Name column")
bars = {s: (panel.state_for(by_name(jobs, s).id).bar, panel.state_for(by_name(jobs, s).id).card.bar_tone)
        for s in expected}
check(bars["Bramble"][0] is None and bars["Quiet.Harbor"][1] == "accent" and bars["notes.txt"][1] == "danger"
      and bars["The Wanderers"] == (1.0, "success") and bars["Orchard"][1] == "muted",
      f"bars: sweeping while getting ready, accent / success / muted / danger {bars}")
check(panel.summary_text() == "1 downloading · 41.5 MB/s · 1 moving to Media · 2 waiting · 1 couldn't finish",
      f"summary {panel.summary_text()!r}")
check(panel.resume_button.isVisibleTo(panel), "Resume all shown (2 paused, one of them was stopped)")
check(not panel.retry_button.isVisibleTo(panel), "Try all again hidden (only 1 failed)")
check(panel.clear_button.isVisibleTo(panel), "Clear finished shown (a finished download is listed)")
check(panel.job_ids() == [j.id for j in manager.jobs], "rows follow the queue order (no fold: every download is a row)")
tip = panel.model.data(panel.model.index(panel.model.row_of(by_name(jobs, "notes").id), COL_STATUS), Qt.ToolTipRole)
check("Try again" in tip and tip.startswith(plain_tooltip("Couldn't download")[:-4]),
      "a failure's tooltip has the whole line and the advice")
check(all("connection" not in t.lower() for j in jobs for t in panel.row_texts(j.id).values()),
      "no connection count in the list")

# CANCELLED looks exactly like PAUSED; "Stopped"/"Stop" are gone everywhere.
j = Job(name="x.mkv", remote_path="/x.mkv", is_dir=False, destination=MEDIA_TV,
        total_bytes=9_000_000_000, done_bytes=1_100_000_000)
j.phase = Phase.PAUSED
paused_row = row_state(j)
j.phase = Phase.CANCELLED
cancelled_row = row_state(j)
check(dataclasses.replace(cancelled_row, card=dataclasses.replace(cancelled_row.card, phase=Phase.PAUSED))
      == paused_row, "CANCELLED row == PAUSED row (words, bar, numbers, menu)")
everything = [panel.summary_text()]
for job in jobs:
    everything += list(panel.row_texts(job.id).values()) + menu_texts(panel, job.id)
check(not any("stop" in t.lower() for t in everything), "no 'Stop'/'Stopped' in words, columns or menus")

# Edge wording (card_state is shared with Details).
j = Job(name="x", remote_path="/x", is_dir=False, destination=MEDIA_TV)
j.phase, j.done_bytes, j.speed = Phase.DOWNLOADING, 2_400_000_000, 0
check(card_state(j).line == "Downloading · 2.4 GB so far" and row_state(j).size == "2.4 GB so far"
      and row_state(j).bar is None, "no total → 'so far', sweeping bar")
j.total_bytes, j.done_bytes = 6_200_000_000, 731_000_000
check(card_state(j).line == "Downloading · 731 MB of 6.2 GB" and row_state(j).size == "731 MB of 6.2 GB",
      f"mixed units {card_state(j).line!r}")
j.done_bytes = 6_199_000_000
check(row_state(j).percent == "99%", "never '100%' before it is complete")
j.phase = Phase.QUEUED
check(card_state(j).line == "Waiting to start", "waiting, place unknown")
check([row_state(j, n).status for n in (1, 2, 3, 4)]
      == ["Waiting · next in line", "Waiting · 2nd in line", "Waiting · 3rd in line", "Waiting · 4th in line"],
      "places in line 1–4")
check([ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 23, 101, 111, 112)]
      == ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "23rd", "101st", "111th", "112th"],
      "ordinals")
j.waiting_reason = "Waiting for Media to be plugged in"
st = row_state(j, 1)
check(st.status == "Waiting for Media to be plugged in" and st.card.action == "pause"
      and st.card.lead_tone == "warning", "waiting_reason replaces the words (in the warning tone)")
j.waiting_reason = ""
j.phase, j.error = Phase.FAILED, f"Not enough space: Media ({MEDIA}) has 1.2 GB free but 36.0 GB is needed"
check(row_state(j).status == "Couldn't download · not enough free space", f"space failure {row_state(j).status!r}")
check(card_state(j).advice.startswith("Media has 1.2 GB free"), "advice line unchanged")
real_mounted = places._is_mounted
places._is_mounted = lambda path: not path.startswith(MEDIA)   # Media unplugged
check(card_state(j).line == "Couldn't download · Media isn't plugged in",
      f"drive names keep their capital ({card_state(j).line!r})")
places._is_mounted = real_mounted
check(lower_first("SSH key was refused") == "SSH key was refused"
      and lower_first("KWallet is locked") == "KWallet is locked"
      and lower_first("It's no longer on the server") == "it's no longer on the server",
      "lower_first keeps acronyms and names")
panel.close()

# Places in line follow the queue, skip a download waiting for its drive,
# and move up live.
print("places in line")
manager = new_manager()
panel = new_panel(manager)
a = make_job(manager, "A.mkv", total_bytes=1_000_000_000)
b = make_job(manager, "B.mkv", total_bytes=1_000_000_000)
r = make_job(manager, "R.mkv", MEDIA_TV, total_bytes=1_000_000_000,
             waiting_reason="Waiting for Media to be plugged in")
c_ = make_job(manager, "C.mkv", total_bytes=1_000_000_000)
d = make_job(manager, "D.mkv", total_bytes=1_000_000_000)
manager.jobs_reset.emit()
line = lambda job: panel.status_text(job.id)  # noqa: E731
check([line(x) for x in (a, b, r, c_, d)] == [
    "Waiting · next in line", "Waiting · 2nd in line", "Waiting for Media to be plugged in",
    "Waiting · 3rd in line", "Waiting · 4th in line"], f"queue {[line(x) for x in (a, b, r, c_, d)]}")
check(queue_positions(manager.jobs) == {a.id: 1, b.id: 2, c_.id: 3, d.id: 4}, "queue_positions")
a.phase, a.speed, a.total_bytes = Phase.DOWNLOADING, 30_000_000, 1_000_000_000
manager.job_changed.emit(a.id)
check([line(x) for x in (b, c_, d)] == ["Waiting · next in line", "Waiting · 2nd in line",
                                        "Waiting · 3rd in line"], "everyone moved up when A started")
r.waiting_reason = ""
manager.job_changed.emit(r.id)
check([line(x) for x in (b, r, c_, d)] == ["Waiting · next in line", "Waiting · 2nd in line",
                                           "Waiting · 3rd in line", "Waiting · 4th in line"],
      "drive plugged in: it joins the line in its place")
e = manager.add("E.mkv", f"{ROOT}/E.mkv", False, DL, total_bytes=1)
pump(0.05)
check(line(e) == "Waiting · 5th in line" and panel.job_ids()[-1] == e.id,
      f"a new download joins the end of the list and the line ({line(e)!r})")
manager.remove(b.id)
check(line(r) == "Waiting · next in line" and line(e) == "Waiting · 4th in line", "removing one moves the rest up")
with patch.object(dp, "queue_positions", wraps=queue_positions) as recount:
    for i in range(100):
        extra = make_job(manager, f"batch-{i}.mkv", total_bytes=1)
        manager.job_added.emit(extra.id)
    check(line(extra) == "Waiting · 104th in line" and recount.call_count == 0,
          "appending a batch keeps queue positions without rescanning")
    for earlier in (r, c_, d, e):
        earlier.phase = Phase.PAUSED
        manager.job_changed.emit(earlier.id)
    check(line(extra) == "Waiting · 100th in line" and recount.call_count == 1,
          "one recount handles a burst of pauses")
panel.close()

# Moving: time left and speed from the move speed, once known.
print("moving")
clock = FakeClock()
dp._clock = clock
manager = new_manager()
panel = new_panel(manager)
mv = make_job(manager, "Parakeets.mkv", MEDIA_TV, Phase.MOVING, total_bytes=4_069_000_000,
              done_bytes=4_069_000_000, move_total=4_069_000_000, move_done=1_711_000_000,
              use_staging=True)
manager.jobs_reset.emit()
check(panel.status_line(mv.id) == "Moving to Media · 42%" and panel.cell_text(mv.id, "Time left") == "",
      "no time left at first")
clock.t += 1.0
mv.move_done += 13_000_000
manager.job_changed.emit(mv.id)
check(panel.status_line(mv.id) == "Moving to Media · 42%", "still not after 1 s")
for _ in range(2):
    for _sub in range(4):                    # the mover reports several times a second
        clock.t += 0.25
        mv.move_done += 3_250_000
        manager.job_changed.emit(mv.id)
check(panel.status_line(mv.id) == "Moving to Media · 43% · about 3 min left",
      f"time left once known ({panel.status_line(mv.id)!r})")
check(panel.cell_text(mv.id, "Time left") == "about 3 min" and panel.cell_text(mv.id, "Speed") == "13.0 MB/s"
      and panel.cell_text(mv.id, "Progress") == "43%" and panel.cell_text(mv.id, "Size") == "1.8 of 4.1 GB",
      f"moving row {panel.row_texts(mv.id)}")
check(status_text(mv, manager) == panel.status_line(mv.id), "status_text agrees while moving")
meter = MoveMeter()
for t, done in ((0, 0), (1, 100), (2, 200), (3, 1300)):
    meter.update(done, t)
check(100 < meter.rate < 1100, f"a one-off burst is smoothed ({meter.rate:.0f}/s)")
mv.phase = Phase.DONE
manager.job_changed.emit(mv.id)
check(mv.id not in dp._MOVE_METERS, "meter forgotten when the move ends")
panel.close()
dp._clock = time.monotonic

# ---- 3. live updates touch only the row that changed -----------------------
print("live updates")
manager = new_manager()
panel = new_panel(manager)
many = many_jobs(manager, 200, running=3)
manager.jobs_reset.emit()
panel.resize(1300, 420)
panel.show()
pump(0.1)
spy = ModelSpy(panel.proxy)
bar = panel.view.verticalScrollBar()
bar.setValue(bar.maximum() // 2)
picked = [many[120].id, many[121].id, many[140].id]
panel.select(picked)
current = panel.view.currentIndex()
scroll = bar.value()
pump(0.05)
spy.clear()
pure = many[1]
pure.done_bytes, pure.speed, pure.eta = pure.done_bytes + 400_000_000, 43_900_000, 70
manager.job_changed.emit(pure.id)
pump(0.05)
check(spy.rows == [panel.row_for(pure.id)], f"dataChanged for that one row only ({spy.rows})")
check(spy.resets == spy.layouts == spy.inserted == spy.removed == 0, "no reset, no re-layout, no rows moved")
check(panel.selected_ids() == picked and panel.view.currentIndex() == current, "selection and current row kept")
check(bar.value() == scroll, "scroll position kept")
check(panel.cell_text(pure.id, "Speed") == "43.9 MB/s" and panel.cell_text(pure.id, "Time left") == "about 1 min",
      f"row followed {panel.row_texts(pure.id)}")
spy.clear()
manager.job_changed.emit(pure.id)          # nothing new: nothing repainted
pump(0.05)
check(spy.rows == [], "an unchanged tick repaints nothing")
pure.phase, pure.speed, pure.eta = Phase.DONE, 0, None
pure.done_bytes = pure.total_bytes
manager.job_changed.emit(pure.id)
pump(0.05)
check(panel.status_text(pure.id) == "Downloaded" and panel.row_for(pure.id) == 1,
      "finished: reads Downloaded and stays where it was")
check(panel.selected_ids() == picked and bar.value() == scroll, "…selection and scroll still kept")
panel.close()

# ---- 4. sorting: every column by its underlying value ---------------------
print("sorting")
manager = new_manager()
panel = new_panel(manager)
jobs = every_state(manager)
panel.resize(1300, 620)
panel.show()
pump(0.1)
header = panel.view.header()
queue = [j.id for j in manager.jobs]
check(header.isSortIndicatorShown() and header.sortIndicatorSection() == -1 and panel.job_ids() == queue,
      "starts in the queue order, sort indicator shown")
by_id = {j.id: j for j in manager.jobs}
keys = {
    COL_NAME: lambda j: dp.natural_key(j.name),
    COL_STATUS: lambda j: panel.state_for(j.id).status_key,
    COL_PROGRESS: lambda j: panel.state_for(j.id).progress_key,
    COL_SIZE: lambda j: float(j.total_bytes or j.done_bytes or -1),
    COL_SPEED: lambda j: float(j.speed or 0),
    COL_ETA: lambda j: panel.state_for(j.id).eta_key,
    COL_PLACE: lambda j: panel.model.text(j.id, COL_PLACE).casefold(),
}
for col, key in keys.items():
    click_header(panel, col)
    up = [key(by_id[i]) for i in panel.job_ids()]
    click_header(panel, col)
    down = [key(by_id[i]) for i in panel.job_ids()]
    check(up == sorted(up) and down == sorted(down, reverse=True) and header.sortIndicatorSection() == col,
          f"{COLUMNS[col]}: click sorts up, again sorts down")
    click_header(panel, col)
    check(panel.job_ids() == queue and header.sortIndicatorSection() == -1,
          f"{COLUMNS[col]}: a third click goes back to the queue order")
click_header(panel, COL_STATUS)
order = [panel.status_text(i) for i in panel.job_ids()]
check(order[:3] == ["Downloading", "Uploading", "Moving to Media"]
      and order[-1] in ("Downloaded", "Uploaded")
      and order[3:5] == ["Getting ready…", "Getting ready…"]
      and order.index("Waiting · next in line") < order.index("Waiting · 2nd in line")
      < order.index("Waiting for Media to be plugged in")
      < min(i for i, t in enumerate(order) if t.startswith("Paused")),
      "Status sorts by phase: under way, waiting (by place in line), paused, failed, done")
click_header(panel, COL_STATUS)
click_header(panel, COL_STATUS)
click_header(panel, COL_NAME)
names = [by_id[i].name for i in panel.job_ids()]
check(names.index("Amber.Lane.S02E12.1080p.WEB.h264-NoGrp.mkv") < names.index("Bramble 1080p [SUB]")
      < names.index("notes.txt"), "Name sorts naturally, ignoring case")
# Sorted by speed, a download that speeds up moves; selection follows it.
click_header(panel, COL_NAME)
click_header(panel, COL_NAME)
quiet = by_name(jobs, "Quiet")
waiting = by_name(jobs, "Blue.Coast")
panel.view.sortByColumn(COL_SPEED, Qt.DescendingOrder)
panel.select([waiting.id])
waiting.phase, waiting.speed, waiting.done_bytes = Phase.DOWNLOADING, 90_000_000, 1_000_000_000
manager.job_changed.emit(waiting.id)
pump(0.05)
check(panel.job_ids()[0] == waiting.id and panel.job_ids()[1] == quiet.id
      and panel.job_ids()[2] == by_name(jobs, "holiday").id,
      "sorted by speed: a faster download moves up live")
check(panel.selected_ids() == [waiting.id], "…and stays selected")
shot(panel, "transfers-sorted-speed-dark", (1300, 620))
panel.view.sortByColumn(-1, Qt.DescendingOrder)
check(panel.job_ids() == queue, "no column = the queue order, never reversed")
panel.close()

# ---- 5. columns: resizable, fitted, remembered -----------------------------
print("columns")
manager = new_manager()
panel = new_panel(manager)
fake_jobs(manager)
panel.resize(1300, 330)
panel.show()
pump(0.1)
header = panel.view.header()
sizes = [header.sectionSize(c) for c in range(len(COLUMNS))]
check(all(header.sectionResizeMode(c) == QHeaderView.Interactive for c in range(len(COLUMNS)))
      and header.stretchLastSection(), "every column can be resized by dragging; the last one stretches")
check(sizes[COL_NAME] == max(sizes), f"Name gets the most room by default {sizes}")
check(sum(sizes) == panel.view.viewport().width() and not panel.view.horizontalScrollBar().isVisible(),
      "the columns fill the width exactly, no sideways scrolling")
row_h = panel.view.visualRect(panel.proxy.index(0, 0)).height()
fm_h = panel.view.fontMetrics().height()
check(fm_h + 4 <= row_h <= fm_h + 10, f"compact rows: {row_h} px for {fm_h} px text")
check(len({panel.view.visualRect(panel.proxy.index(i, 0)).height() for i in range(8)}) == 1,
      "uniform row heights")
panel.resize(900, 330)
pump(0.05)
narrow = [header.sectionSize(c) for c in range(len(COLUMNS))]
check(narrow[COL_NAME] >= panel.view.name_min_width() and sum(narrow) == panel.view.viewport().width(),
      f"900 px: refitted, Name keeps a useful width {narrow}")
# Drag the edge between Name and Status.
edge = header.sectionViewportPosition(COL_NAME) + header.sectionSize(COL_NAME) - 1
y = header.height() // 2
QTest.mousePress(header.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(edge, y))
QTest.mouseMove(header.viewport(), QPoint(edge - 60, y))
QTest.mouseRelease(header.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(edge - 60, y))
pump(0.05)
dragged = header.sectionSize(COL_NAME)
check(header.user_sized and dragged < narrow[COL_NAME], f"dragging an edge resizes ({narrow[COL_NAME]} → {dragged})")
panel.resize(1300, 330)
pump(0.05)
check(header.sectionSize(COL_NAME) == dragged, "the person's widths stay when the window resizes")
panel.view.sortByColumn(COL_SIZE, Qt.DescendingOrder)
header.setSectionHidden(COL_SPEED, True)
saved = panel.header_state()
check(bool(saved) and base64.b64decode(saved, validate=True) == bytes(header.saveState()),
      "header_state() is base64 of QHeaderView.saveState()")
other = new_panel(manager)
other.resize(1300, 330)
other.show()
pump(0.05)
other.restore_header_state(saved)
pump(0.05)
oh = other.view.header()
check(oh.sectionSize(COL_NAME) == dragged and oh.isSectionHidden(COL_SPEED)
      and (oh.sortIndicatorSection(), oh.sortIndicatorOrder()) == (COL_SIZE, Qt.DescendingOrder)
      and other.job_ids() == panel.job_ids(), "restore_header_state: widths, hidden columns and sort come back")
other.resize(1000, 330)
pump(0.05)
check(oh.sectionSize(COL_NAME) == dragged and oh.user_sized,
      "widths the person chose aren't refitted when the window changes")
theirs = other.header_state()
other.resize(420, 330)
pump(0.05)
check(not other.view.horizontalScrollBar().isVisible() and oh.length() <= other.view.viewport().width()
      and not oh.isSectionHidden(COL_NAME) and not oh.isSectionHidden(COL_STATUS),
      f"…until they don't fit: then the least needed step aside, no sideways scrolling "
      f"({[oh.sectionSize(c) for c in range(len(COLUMNS))]})")
check(other.header_state() == theirs, "…what is remembered is still theirs")
other.resize(1000, 330)
pump(0.05)
check(oh.sectionSize(COL_NAME) == dragged and other.header_state() == theirs
      and other.view.auto_hidden == set(), "…and with room again they are back")
fresh = new_panel(manager)
fresh.resize(1300, 330)
fresh.show()
pump(0.05)
fresh.view.sortByColumn(COL_STATUS, Qt.AscendingOrder)
fresh.view.header().setSectionHidden(COL_ETA, True)
fresh.view.fit_columns(force=True)
default_state = fresh.header_state()
fresh.resize(1000, 330)
pump(0.05)
fh = fresh.view.header()
fresh.restore_header_state(default_state)
pump(0.05)
check(not fh.user_sized and fh.isSectionHidden(COL_ETA) and fh.sortIndicatorSection() == COL_STATUS
      and sum(fh.sectionSize(c) for c in range(len(COLUMNS)) if not fh.isSectionHidden(c))
      == fresh.view.viewport().width(),
      "default widths saved at 1300 px are fitted to 1000 px; sort and hidden column kept")
fresh.close()
before = bytes(oh.saveState())
messages_before = len(qt_messages)
bad = ["", "   ", "not base64 at all!", "é", base64.b64encode(b"\x00\x01garbage").decode(),
       base64.b64encode(b"").decode(), saved[: len(saved) // 2]]
for junk in bad:
    other.restore_header_state(junk)
other.restore_header_state(None)
check(bytes(oh.saveState()) == before and len(qt_messages) == messages_before,
      "bad or empty states are ignored, quietly")
# Qt's restoreState() can crash on a damaged state, so every cut-short and
# every single-byte change of a real one is thrown at it: none may crash,
# and whatever is accepted must leave a usable list.
raw = base64.b64decode(saved)
damaged = [raw[:n] for n in range(len(raw))]
for pos in range(len(raw)):
    for value in (0x00, 0xFF, raw[pos] ^ 0x01, raw[pos] ^ 0x80):
        if value != raw[pos]:
            damaged.append(raw[:pos] + bytes([value]) + raw[pos + 1:])
accepted = 0
for blob in damaged:
    other.restore_header_state(base64.b64encode(blob).decode())
    if bytes(oh.saveState()) != before:
        accepted += 1
        other.restore_header_state(saved)
    before = bytes(oh.saveState())
check(other._header_is_sane() and not oh.isSectionHidden(COL_NAME),
      f"{len(damaged)} damaged states: no crash, the list stays usable ({accepted} harmless ones accepted)")
other.close()
seen: list = []
close_popups_later(seen)
QApplication.sendEvent(header.viewport(), QContextMenuEvent(
    QContextMenuEvent.Mouse, QPoint(20, 5), header.viewport().mapToGlobal(QPoint(20, 5))))
pump(0.15)
check(bool(seen) and seen[-1] == ["Queue order", *COLUMNS[1:], "Reset columns"],
      f"right-click on the titles: Queue order, show/hide columns, Reset columns ({seen[-1:]})")
cm = panel.columns_menu()
next(a for a in cm.actions() if a.text() == "Speed").trigger()
cm.deleteLater()
check(not header.isSectionHidden(COL_SPEED), "the menu shows a hidden column again")
panel.reset_columns()
pump(0.05)
check(not header.user_sized and header.sortIndicatorSection() == -1 and panel.job_ids() == [j.id for j in manager.jobs]
      and sum(header.sectionSize(c) for c in range(len(COLUMNS))) == panel.view.viewport().width(),
      "Reset columns: default widths, queue order")
panel.close()

# ---- 5b. wide window: whole reasons; To clear of the row button; paths -----------
print("wide window: whole reasons, the To column and the row button")


def status_fits(panel, job) -> bool:
    view = panel.view
    room = view.header().sectionSize(COL_STATUS) - 2 * dp._PAD
    return view.fontMetrics().horizontalAdvance(panel.status_text(job.id)) <= room


def to_text_rect(panel, job):
    """Where the To column's text goes in the job's row (as the delegate lays it out)."""
    view = panel.view
    row = panel.row_for(job.id)
    cell = view.visualRect(panel.proxy.index(row, COL_PLACE))
    _fill, reserve = view.cell_context(row, COL_PLACE)
    left = cell.left() + dp._PAD + dp._ICON + dp._ICON_GAP
    return left, cell.right() - dp._PAD - reserve, row


for theme_name in ("dark", "light"):
    set_theme(theme_name)
    manager = new_manager()
    panel = new_panel(manager)
    jobs = every_state(manager)
    failed = [j for j in jobs if j.phase is Phase.FAILED]
    panel.resize(2560, 620)
    panel.show()
    pump(0.1)
    view = panel.view
    header = view.header()
    check(all(status_fits(panel, j) for j in failed),
          f"[{theme_name}] 2560 px: every reason is whole "
          f"({[panel.status_text(j.id) for j in failed if not status_fits(panel, j)]})")
    roomy = dp._ICON + dp._ICON_GAP + 2 * dp._PAD + 44 * view.fontMetrics().averageCharWidth()
    check(header.sectionSize(COL_NAME) >= roomy, f"[{theme_name}] …and Name still has plenty of room")
    # A longer reason turns up while the list is open: Status follows it.
    odd = by_name(jobs, "garden")
    odd.phase, odd.error = Phase.FAILED, "Something inside this folder has a name that can't be sent."
    manager.job_changed.emit(odd.id)
    pump(0.05)
    check(status_fits(panel, odd) and panel.status_text(odd.id).startswith("Couldn't upload · "),
          f"[{theme_name}] a longer reason appearing widens Status ({panel.status_text(odd.id)!r})")
    panel.select([j.id for j in jobs if j.phase is Phase.FAILED or j.is_upload])
    QTest.mouseMove(view.viewport(), row_point(panel, by_name(jobs, "Quiet").id))
    shot(panel, f"transfers-2560-{theme_name}", (2560, 620))
    panel.close()

    # 1300 px, hovered and selected rows: the To text never goes under the button.
    manager = new_manager()
    panel = new_panel(manager)
    jobs = mixed_jobs(manager)
    panel.resize(1300, 440)
    panel.show()
    pump(0.1)
    view = panel.view
    fm = view.fontMetrics()
    quiet, wedding = by_name(jobs, "Quiet"), by_name(jobs, "Wedding")
    panel.select([quiet.id, wedding.id])
    QTest.mouseMove(view.viewport(), row_point(panel, by_name(jobs, "Orchard").id))
    pump(0.05)
    clear = {}
    for job in (quiet, by_name(jobs, "Orchard"), by_name(jobs, "Music")):
        left, right, row = to_text_rect(panel, job)
        button = view.button_rect(row)
        clear[job.name[:12]] = (right - left >= fm.horizontalAdvance(panel.cell_text(job.id, "To"))
                                and (not view.shows_button(row) or right < button.left()))
    check(all(clear.values()), f"[{theme_name}] 1300 px: 'Media › TV Shows' whole on hovered, "
                               f"selected and plain rows, clear of the button {clear}")
    reserves = {view.cell_context(panel.row_for(j.id), COL_PLACE)[1] for j in jobs}
    check(reserves == {view.button_room()}, "every row keeps the same room for the button: "
                                            "nothing shifts when the pointer comes by")
    shot(panel, f"transfers-row-button-room-{theme_name}", (1300, 440))
    to = panel.cell_text(wedding.id, "To")
    left, right, _row = to_text_rect(panel, wedding)
    shown = dp.elide_path(to, fm, right - left)
    check(shown.startswith("/srv/") and "…" in shown and shown.endswith("/2026"),
          f"[{theme_name}] 1300 px: a long server path is shortened in the middle ({shown!r})")
    panel.resize(900, 440)
    pump(0.05)
    left, right, _row = to_text_rect(panel, wedding)
    shown = dp.elide_path(to, fm, right - left)
    parts = [p for p in shown.split("/") if p and p != "…"]
    check(shown != to and fm.horizontalAdvance(shown) <= right - left
          and all(p in to.split("/") for p in parts) and shown.endswith("/2026"),
          f"[{theme_name}] 900 px: shorter still, only whole folder names ({shown!r})")
    shot(panel, f"transfers-row-button-room-narrow-{theme_name}", (900, 440))
    panel.close()
set_theme("dark")
probe = new_panel(new_manager())
fm = probe.view.fontMetrics()
path = "/srv/files/Photos and more/2026/files"
check(dp.elide_path(path, fm, 10_000) == path, "elide_path: a path that fits is left alone")
mid = dp.elide_path(path, fm, fm.horizontalAdvance("/srv/…/2026/files") + 2)
check(mid == "/srv/…/2026/files", f"elide_path keeps the top folder and the last ones ({mid!r})")
tight = dp.elide_path(path, fm, fm.horizontalAdvance("…/files") + 2)
check(tight == "…/files", f"elide_path, tighter: the last name ({tight!r})")
probe.close()

# ---- 6. menus, header actions and keys call the right manager methods ----------
print("menus, buttons and keys")
manager = new_manager()
calls = spy_on(manager)
panel = new_panel(manager)
opened: list[str] = []
panel.opener = lambda path: opened.append(path) or True
details: list[str] = []
panel.details_requested.connect(details.append)
jobs = fake_jobs(manager)
panel.resize(1300, 400)
panel.show()
pump(0.1)
header_h = panel.header.height()
menus = {s: menu_texts(panel, by_name(jobs, s).id) for s in
         ("Quiet", "Parakeets", "Bramble", "Blue.Coast", "The Wanderers", "Orchard", "Music", "notes")}
MOVES = ["Move to top", "Move up", "Move down", "Move to bottom"]
tail = ["Open folder", "Show on the server", "Details", "Copy server path", *MOVES, "Remove from list"]
check(menus == {"Quiet": ["Pause"] + tail, "Parakeets": tail, "Bramble": ["Pause"] + tail,
                "Blue.Coast": ["Pause"] + tail, "The Wanderers": tail, "Orchard": ["Resume"] + tail,
                "Music": ["Resume"] + tail, "notes": ["Try again"] + tail},
      f"each row's menu offers what applies {menus}")
menu = panel.menu_for(by_name(jobs, "Quiet").id)
check(menu.defaultAction() is not None and menu.defaultAction().text() == "Details",
      "Details is the menu's default (what double-click does)")
remove = next(a for a in menu.actions() if a.text() == "Remove from list")
check(remove.toolTip().startswith("Pauses it and takes it off this list") and "undo" in remove.toolTip()
      and "stays where it is" in remove.toolTip(),
      f"Remove on a running download says it pauses it and can be undone ({remove.toolTip()!r})")
menu.deleteLater()
everyone = [j.id for j in jobs]
check(menu_texts(panel, everyone) == ["Pause", "Resume", "Try again", "Copy server paths", *MOVES, "Remove from list"],
      f"several selected: their actions, no Details, one folder only if they share it "
      f"({menu_texts(panel, everyone)})")
check(menu_texts(panel, [by_name(jobs, "Bramble").id, by_name(jobs, "Blue.Coast").id])
      == ["Pause", "Open folder", "Copy server paths", *MOVES, "Remove from list"],
      "two in one folder: Open folder offered")

quiet = by_name(jobs, "Quiet")
trigger(panel, quiet.id, "Pause")
check(calls[-1] == ("pause", quiet.id) and panel.status_text(quiet.id) == "Paused · downloading",
      "Pause → manager.pause")
trigger(panel, quiet.id, "Resume")
check(calls[-1] == ("enqueue_again", quiet.id) and panel.status_text(quiet.id) == "Waiting · next in line"
      and panel.status_text(by_name(jobs, "Blue.Coast").id) == "Waiting · 2nd in line",
      "Resume → manager.enqueue_again; it takes its place in line")
pair = [by_name(jobs, "Orchard").id, by_name(jobs, "Music").id]
mark = len(calls)
trigger(panel, pair, "Resume")
check(calls[mark:] == [("enqueue_again", pair[0]), ("enqueue_again", pair[1])], "Resume on two → both")
notes = by_name(jobs, "notes")
trigger(panel, notes.id, "Try again")
check(calls[-1] == ("enqueue_again", notes.id), "Try again → manager.enqueue_again")
bramble = by_name(jobs, "Bramble")
trigger(panel, bramble.id, "Details")
check(details == [bramble.id], "Details → details_requested")
trigger(panel, [bramble.id, notes.id], "Copy server paths")
check(QGuiApplication.clipboard().text() == f"{bramble.remote_path}\n{notes.remote_path}",
      "Copy server paths → clipboard, one per line")
wanderers = by_name(jobs, "The Wanderers")
trigger(panel, wanderers.id, "Open folder")
check(opened and opened[-1] == str(wanderers.final_payload.parent), f"Open folder → opener {opened[-1:]}")

# Header: Resume all (≥2 paused) / Try all again (≥2 failed) / Clear finished.
for job in (quiet, by_name(jobs, "Blue.Coast")):
    manager.pause(job.id)
pump(0.05)
check(panel.resume_button.isVisibleTo(panel), "Resume all visible with 2 paused")
mark = len(calls)
panel.resume_button.click()
check(calls[mark:mark + 1] == [("resume_all",)], "Resume all → manager.resume_all")
pump(0.05)
check(not panel.resume_button.isVisibleTo(panel), "Resume all hides once nothing is paused")
for job in (notes, by_name(jobs, "Orchard")):
    job.phase, job.error = Phase.FAILED, "lftp exited with status 1. Connection timed out"
    manager.job_changed.emit(job.id)
pump(0.05)
check(panel.retry_button.isVisibleTo(panel), "Try all again visible with 2 failed")
check(panel.status_text(notes.id) == "Couldn't download · couldn't reach the server",
      f"failure wording {panel.status_text(notes.id)!r}")
shot(panel, "transfers-header-actions-dark", (900, 330))
mark = len(calls)
panel.retry_button.click()
check(calls[mark:mark + 1] == [("retry_all",)], "Try all again → manager.retry_all")
pump(0.05)
check(not panel.retry_button.isVisibleTo(panel), "Try all again hides once nothing failed")
mark = len(calls)
panel.clear_button.click()
pump(0.05)
check(("clear_finished",) in calls[mark:] and wanderers.id not in panel.job_ids(),
      "Clear finished → manager.clear_finished; the finished row goes")
check(not panel.clear_button.isVisibleTo(panel), "Clear finished hides when nothing is done")
check(panel.header.height() == header_h, f"header never changed height ({panel.header.height()} vs {header_h})")

# Keys and mouse on the list.
view = panel.view
view.setFocus(Qt.TabFocusReason)
music = by_name(jobs, "Music")
panel.select([music.id])
details.clear()
QTest.keyClick(view, Qt.Key_Return)
check(details == [music.id], "Enter → details_requested")
QTest.mouseDClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, row_point(panel, bramble.id))
check(details[-1:] == [bramble.id], "double-click → details_requested")
# QTest's double-click leaves Qt thinking the left button is still down (a
# plain QTreeView shows the same); one click on empty space settles it.
QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier,
                 QPoint(5, view.viewport().height() - 3))
panel.select([bramble.id, notes.id])
QTest.keyClick(view, Qt.Key_C, Qt.ControlModifier)
check(QGuiApplication.clipboard().text() == f"{bramble.remote_path}\n{notes.remote_path}", "Ctrl+C copies the paths")
seen = []
close_popups_later(seen)
QApplication.sendEvent(view, QContextMenuEvent(QContextMenuEvent.Keyboard, QPoint(4, 4),
                                               view.mapToGlobal(QPoint(4, 4)), Qt.NoModifier))
pump(0.15)
check(bool(seen) and seen[-1][-1] == "Remove from list" and "Copy server paths" in seen[-1],
      f"Menu key opens the selection's menu ({seen[-1:]})")
parakeets = by_name(jobs, "Parakeets")
seen = []
close_popups_later(seen)
pos = row_point(panel, parakeets.id)
QTest.mousePress(view.viewport(), Qt.RightButton, Qt.NoModifier, pos)
QApplication.sendEvent(view.viewport(), QContextMenuEvent(QContextMenuEvent.Mouse, pos,
                                                          view.viewport().mapToGlobal(pos)))
QTest.mouseRelease(view.viewport(), Qt.RightButton, Qt.NoModifier, pos)
pump(0.15)
check(panel.selected_ids() == [parakeets.id] and bool(seen) and "Details" in seen[-1],
      "right-click on another row selects it and shows its menu")
mark = len(calls)
panel.select([parakeets.id, music.id])
QTest.keyClick(view, Qt.Key_Delete)
pump(0.05)
check(calls[mark:] == [("pause", parakeets.id), ("pause", music.id)]    # Music was resumed above
      and parakeets.id not in panel.job_ids() and music.id not in panel.job_ids()
      and manager.find(parakeets.id) is not None and manager.find(music.id) is not None
      and panel.undo_notice_text() == "Removed 2 transfers · Undo",
      "Delete → both hidden for now (and paused: they were going), 'Removed 2 transfers · Undo'")
mark = len(calls)
panel.commit_pending_removals()
check(calls[mark:] == [("remove", parakeets.id), ("remove", music.id)]
      and manager.find(parakeets.id) is None and manager.find(music.id) is None
      and panel.undo_notice_text() == "", "commit_pending_removals → manager.remove for both")
check(view.accessibleName() == "Transfers list" and panel.accessibleName() == "Transfers",
      "accessible names")


def visible_chain(start, n):
    chain, w = [], start
    while len(chain) < n:
        if w.isVisibleTo(panel) and w.focusPolicy() & Qt.TabFocus:
            chain.append(w)
        w = w.nextInFocusChain()
    return chain


for job in (bramble, notes):
    manager.pause(job.id)
pump(0.05)
check(visible_chain(panel.resume_button, 2) == [panel.resume_button, view], "Tab goes Resume all → the list")
view.setFocus(Qt.TabFocusReason)
panel.select([notes.id])
shot(panel, "transfers-focus-dark", (900, 300))
for job in list(manager.jobs):
    manager.remove(job.id)
pump(0.1)
check(panel.is_empty_state(), "empty state after removing everything")
check(panel.empty_text() == "No transfers yet — tick files above, then press Download or Upload.",
      "empty wording")
check(panel.summary_text() == "", "empty summary")
check(panel.minimumSizeHint().height() <= 90,
      f"the panel stays small (min height {panel.minimumSizeHint().height()} px)")
added = manager.add("Lantern.Street.S02E01.2160p.WEB.H265-NoGrp.mkv", f"{ROOT}/Lantern.Street.S02E01.mkv",
                    False, MEDIA_TV, total_bytes=7_300_000_000)
pump(0.1)
check(not panel.is_empty_state() and panel.job_ids() == [added.id], "a new download leaves the empty state")
check(panel.header.height() == header_h, "header height unchanged throughout")
panel.close()

# ---- 6b. queue order: Move items, keys, dragging, a sorted list ----------------
print("queue order")
from PySide6.QtWidgets import QToolTip  # noqa: E402

QUEUE_NAMES = ("Blue.Coast.2010.1080p.BluRay.mkv", "Bramble 1080p [SUB]", "Silver.Fields.S01E01.mkv",
               "Glass.Meridian.2024.2160p.mkv")


def queue_panel(theme_name="dark", size=(1100, 330)):
    """A running download, four waiting ones, a waiting upload and a finished
    download, in that order."""
    set_theme(theme_name)
    manager = new_manager()
    panel = new_panel(manager)
    q = {"run": make_job(manager, "Quiet.Harbor.S01E01.1080p.mkv", MEDIA_TV, Phase.DOWNLOADING,
                         total_bytes=6_200_000_000, done_bytes=2_400_000_000, speed=41_500_000, eta=92)}
    for i, name in enumerate(QUEUE_NAMES):
        q[name.split(".")[0].split(" ")[0].lower()] = make_job(manager, name,
                                                               total_bytes=(i + 2) * 1_100_000_000)
    q["garden"] = make_upload(manager, "garden-tour.mp4", total_bytes=820_000_000)
    q["done"] = make_job(manager, "The Wanderers - Afterglow (2025) [WEB V0]", DL, Phase.DONE,
                         total_bytes=64_000_000, done_bytes=64_000_000)
    manager.jobs_reset.emit()
    panel.resize(*size)
    panel.show()
    pump(0.1)
    return manager, panel, q


def names_of(panel, q, ids=None):
    back = {j.id: k for k, j in q.items()}
    return [back.get(i, "?") for i in (panel.job_ids() if ids is None else ids)]


def move_items(panel, ids):
    menu = panel.menu_for(ids)
    out = {a.text(): (a.isEnabled(), a.toolTip()) for a in menu.actions() if a.text().startswith("Move")}
    menu.deleteLater()
    return out


def press_drag(view, start, end, steps=12, release=True):
    vp = view.viewport()
    QTest.mousePress(vp, Qt.LeftButton, Qt.NoModifier, start)
    for k in range(1, steps + 1):
        QTest.mouseMove(vp, start + (end - start) * k / steps)
    pump(0.03)
    if release:
        QTest.mouseRelease(vp, Qt.LeftButton, Qt.NoModifier, end)
        pump(0.03)


def row_top(panel, job_id, dy=3):
    """Just inside the top of a row: dropping there puts things before it."""
    r = panel.view.visualRect(panel.view.index_of(job_id))
    return QPoint(r.left() + 120, r.top() + dy)


manager, panel, q = queue_panel()
view = panel.view
order0 = ["run", "blue", "bramble", "silver", "glass", "garden", "done"]
check(names_of(panel, q) == order0, f"the list starts in the queue order {names_of(panel, q)}")
waiting_words = lambda: {k: panel.status_text(q[k].id) for k in ("blue", "bramble", "silver", "glass", "garden")}  # noqa: E731
check(waiting_words() == {"blue": "Waiting · next in line", "bramble": "Waiting · 2nd in line",
                          "silver": "Waiting · 3rd in line", "glass": "Waiting · 4th in line",
                          "garden": "Waiting · 5th in line"}, f"places in line {waiting_words()}")

# The menu: Move items enabled only where they move something.
items = move_items(panel, [q["run"].id])
check([k for k, (on, _t) in items.items() if on] == ["Move down", "Move to bottom"]
      and items["Move up"][1] == "It is already at the top of the list.",
      f"the first row: only Move down / Move to bottom ({items})")
items = move_items(panel, [q["done"].id])
check([k for k, (on, _t) in items.items() if on] == ["Move to top", "Move up"]
      and items["Move to bottom"][1] == "It is already at the bottom of the list.",
      "the last row: only Move to top / Move up")
items = move_items(panel, [q["blue"].id, q["bramble"].id])
check(all(on for on, _t in items.values())
      and items["Move to top"][1].startswith("Put these downloads first in line"),
      "two in the middle: all four, worded for both")
items = move_items(panel, [q["run"].id, q["bramble"].id])
check(items["Move up"][0] and items["Move to top"][0], "a selection with a gap at the top can still close up")
check(not any(on for on, _t in move_items(panel, [q[k].id for k in order0]).values()),
      "everything selected: nothing to move")
menu = panel.menu_for([q["silver"].id])
menu.adjustSize()
shots.append(OUT / "transfers-move-menu-dark.png")
menu.grab().save(str(shots[-1]))
check([a.shortcut().toString() for a in menu.actions() if a.text().startswith("Move")]
      == ["Ctrl+Home", "Ctrl+Up", "Ctrl+Down", "Ctrl+End"], "the menu shows the keys")
menu.deleteLater()

# Move to top from the menu: the queue, the rows, the words and the selection follow.
panel.select([q["glass"].id])
trigger(panel, [q["glass"].id], "Move to top")
check([j.id for j in manager.jobs][:2] == [q["glass"].id, q["run"].id]
      and names_of(panel, q) == ["glass", "run", "blue", "bramble", "silver", "garden", "done"],
      f"Move to top → manager.move; the row is first ({names_of(panel, q)})")
check(panel.status_text(q["glass"].id) == "Waiting · next in line"
      and panel.status_text(q["blue"].id) == "Waiting · 2nd in line"
      and panel.status_text(q["silver"].id) == "Waiting · 4th in line",
      "places in line follow at once")
check(panel.selected_ids() == [q["glass"].id], "the moved row stays selected")

# Keys while the list has the focus.
view.setFocus(Qt.TabFocusReason)
panel.select([q["silver"].id])
QTest.keyClick(view, Qt.Key_Up, Qt.ControlModifier)
check(names_of(panel, q)[3:5] == ["silver", "bramble"] and panel.selected_ids() == [q["silver"].id]
      and panel.status_text(q["silver"].id) == "Waiting · 3rd in line",
      f"Ctrl+Up: one place up, still selected ({names_of(panel, q)})")
QTest.keyClick(view, Qt.Key_Down, Qt.ControlModifier)
check(names_of(panel, q)[3:5] == ["bramble", "silver"], "Ctrl+Down: one place down")
QTest.keyClick(view, Qt.Key_End, Qt.ControlModifier)
check(names_of(panel, q)[-1] == "silver" and panel.status_text(q["silver"].id) == "Waiting · 5th in line",
      "Ctrl+End: to the bottom (behind the finished one; last in line)")
QTest.keyClick(view, Qt.Key_Home, Qt.ControlModifier)
check(names_of(panel, q)[0] == "silver" and panel.status_text(q["silver"].id) == "Waiting · next in line",
      "Ctrl+Home: to the top, next in line")
panel.select([q["blue"].id, q["bramble"].id])
QTest.keyClick(view, Qt.Key_Down, Qt.ControlModifier)
check(names_of(panel, q) == ["silver", "glass", "run", "garden", "blue", "bramble", "done"]
      and panel.selected_ids() == [q["blue"].id, q["bramble"].id],
      f"Ctrl+Down on two: they move together, both still selected ({names_of(panel, q)})")
view.selectionModel().clearSelection()
view.setCurrentIndex(view.index_of(q["done"].id))
view.selectionModel().clearSelection()
QTest.keyClick(view, Qt.Key_Up, Qt.ControlModifier)
check(names_of(panel, q)[-2:] == ["done", "bramble"] and panel.selected_ids() == [q["done"].id],
      "Ctrl+Up with nothing selected moves the current row (and selects it)")
QTest.keyClick(view, Qt.Key_Up)
check(names_of(panel, q)[-2:] == ["done", "bramble"], "a plain Up only moves the keyboard, never a row")
manager.move([q["done"].id], "bottom")
pump(0.02)

# A click, or a press that barely moves, never moves anything.
before = names_of(panel, q)
QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, row_point(panel, q["run"].id))
start = row_point(panel, q["run"].id)
press_drag(view, start, start + QPoint(2, view.drag_distance() - 3), steps=3)
check(names_of(panel, q) == before and not view.is_dragging() and panel.selected_ids() == [q["run"].id],
      f"a click and a shaky press move nothing (threshold {view.drag_distance()} px)")

# Dragging a row up: the insertion line, then the drop.
c = colors(view.palette())
order = names_of(panel, q)
src = row_point(panel, q["bramble"].id)
dst = row_top(panel, q["glass"].id)
press_drag(view, src, dst, release=False)
gap = view.drop_gap()
line_y = view.drop_line_y()
check(view.is_dragging() and gap == order.index("glass") and line_y is not None
      and view.viewport().cursor().shape() == Qt.ClosedHandCursor,
      f"dragging: the line sits above the row it would go before (gap {gap}, y {line_y})")
img = view.viewport().grab().toImage()
dpr = img.devicePixelRatio()
px = img.pixelColor(int(view.viewport().width() / 2 * dpr), int(line_y * dpr))
check(abs(px.red() - c.focus.red()) + abs(px.green() - c.focus.green()) + abs(px.blue() - c.focus.blue()) < 40
      and contrast(c.focus, c.surface) >= 3.0,
      f"the line is drawn in the focus colour, 3:1 on the list ({px.name()} vs {c.focus.name()})")
check(view._hover_row == -1, "no hover fill while dragging")
shots.append(snap(panel, "transfers-drag-dark", size=(1100, 330), settle=0.05))
QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, dst)
pump(0.03)
check(names_of(panel, q)[order.index("glass")] == "bramble" and panel.selected_ids() == [q["bramble"].id]
      and view.drop_line_y() is None and view.viewport().cursor().shape() != Qt.ClosedHandCursor,
      f"dropped: before that row, selected, line and hand gone ({names_of(panel, q)})")
check([j.id for j in manager.jobs] == [q[k].id for k in names_of(panel, q)],
      "the manager's queue has the same order")
check(panel.status_text(q["bramble"].id) == "Waiting · 2nd in line", "and the words say so at once")

# Two rows dragged below the last one go to the end, together.
panel.select([q["silver"].id, q["garden"].id])
last = view.visualRect(view.index_of(panel.job_ids()[-1]))
press_drag(view, row_point(panel, q["garden"].id), QPoint(200, last.bottom() + 12))
check(names_of(panel, q)[-2:] == ["silver", "garden"]
      and panel.selected_ids() == [q["silver"].id, q["garden"].id],
      f"two selected rows dragged past the end: last, in their order ({names_of(panel, q)})")

# Dragged in place: no line, nothing changes.
before = names_of(panel, q)
src = row_point(panel, q["run"].id)
press_drag(view, src, src + QPoint(60, 2), release=False)
check(view.is_dragging() and view.drop_line_y() is None, "over its own place: no line")
QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, src + QPoint(60, 2))
pump(0.02)
check(names_of(panel, q) == before, "dropped in place: nothing moved")

# Escape cancels; the rest of the press does nothing (no drag-selecting).
panel.select([q["run"].id])
src = row_point(panel, q["run"].id)
dst = row_top(panel, q["done"].id)
press_drag(view, src, row_top(panel, q["garden"].id), release=False)
QTest.keyClick(view, Qt.Key_Escape)
check(not view.is_dragging() and view.drop_line_y() is None, "Escape cancels the drag")
QTest.mouseMove(view.viewport(), dst)
QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, dst)
pump(0.02)
check(names_of(panel, q) == before and panel.selected_ids() == [q["run"].id],
      "…and letting go afterwards moves nothing, selects nothing else")
panel.close()

# The light theme.
manager, panel, q = queue_panel("light")
view = panel.view
c = colors(view.palette())
press_drag(view, row_point(panel, q["garden"].id), row_top(panel, q["bramble"].id), release=False)
y = view.drop_line_y()
img = view.viewport().grab().toImage()
px = img.pixelColor(int(view.viewport().width() / 2 * img.devicePixelRatio()), int(y * img.devicePixelRatio()))
check(view.is_dragging() and contrast(px, c.surface) >= 3.0,
      f"light: the line reads at 3:1 ({px.name()} on {c.surface.name()}, {contrast(px, c.surface):.1f}:1)")
shots.append(snap(panel, "transfers-drag-light", size=(1100, 330), settle=0.05))
QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, row_top(panel, q["bramble"].id))
pump(0.03)
check(names_of(panel, q)[:3] == ["run", "blue", "garden"]
      and panel.status_text(q["garden"].id) == "Waiting · 2nd in line",
      "light: the upload dropped into 2nd place in line")
panel.close()
set_theme("dark")

# Dragging near the bottom edge scrolls the list.
manager = new_manager()
panel = new_panel(manager)
long = [make_job(manager, f"Lantern.Street.S01E{i:02d}.1080p.mkv", total_bytes=1_000_000_000)
        for i in range(1, 61)]
manager.jobs_reset.emit()
panel.resize(1000, 300)
panel.show()
pump(0.1)
view = panel.view
bar = view.verticalScrollBar()
shown_rows = view.viewport().height() // view.row_height()
press_drag(view, row_point(panel, long[0].id), QPoint(200, view.viewport().height() - 4), release=False)
pump(0.6)
scrolled = bar.value()
QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(200, view.viewport().height() - 4))
pump(0.03)
moved_to = panel.job_ids().index(long[0].id)
check(scrolled > 0 and moved_to > shown_rows and panel.selected_ids() == [long[0].id],
      f"held near the bottom edge the list scrolls ({scrolled} px), and the row lands further down "
      f"(row {moved_to}, {shown_rows} rows on screen)")
press_drag(view, row_point(panel, long[0].id), QPoint(200, 3), release=False)
before = bar.value()
pump(0.4)
check(bar.value() < before, "…and near the top edge it scrolls back up")
QTest.keyClick(view, Qt.Key_Escape)
QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(200, 3))
check(not view._drag_timer.isActive(), "scrolling stops with the drag")
panel.close()

# Sorted by a column: Move switches back to the queue order; a drag says why it can't.
manager, panel, q = queue_panel()
view = panel.view
header = view.header()
click_header(panel, COL_SIZE)
check(not panel.is_queue_order() and header.sortIndicatorSection() == COL_SIZE, "sorted by size")
cmenu = panel.columns_menu()
qo = next(a for a in cmenu.actions() if a.text() == "Queue order")
check(cmenu.actions()[0] is qo and qo.isCheckable() and not qo.isChecked()
      and "order they start in" in qo.toolTip(), "the titles' menu offers Queue order (not ticked while sorted)")
cmenu.deleteLater()
src = row_point(panel, q["glass"].id)
press_drag(view, src, src + QPoint(0, 3 * view.row_height()), release=False)
tip = QToolTip.text()
check(not view.is_dragging() and view.drop_line_y() is None
      and tip == dp.sorted_hint(COL_SIZE), f"dragging while sorted is refused with a hint ({tip!r})")
shots.append(snap(panel, "transfers-drag-sorted-hint-dark", size=(1100, 330), settle=0.05))
QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, src + QPoint(0, 3 * view.row_height()))
pump(0.02)
QToolTip.hideText()
check(names_of(panel, q, [j.id for j in manager.jobs]) == order0 and not panel.is_queue_order(),
      "…and nothing moved; still sorted")
panel.select([q["glass"].id])
trigger(panel, [q["glass"].id], "Move up")
check(panel.is_queue_order() and header.sortIndicatorSection() == -1
      and names_of(panel, q) == ["run", "blue", "bramble", "glass", "silver", "garden", "done"]
      and panel.selected_ids() == [q["glass"].id],
      f"Move up while sorted: back to the queue order, indicator cleared, the result in view "
      f"({names_of(panel, q)})")
shots.append(snap(panel, "transfers-moved-from-sorted-dark", size=(1100, 330), settle=0.05))
click_header(panel, COL_NAME)
cmenu = panel.columns_menu()
next(a for a in cmenu.actions() if a.text() == "Queue order").trigger()
cmenu.deleteLater()
check(panel.is_queue_order() and names_of(panel, q)[3] == "glass", "Queue order in the titles' menu")
cmenu = panel.columns_menu()
check(next(a for a in cmenu.actions() if a.text() == "Queue order").isChecked(), "…ticked once shown")
cmenu.deleteLater()

# Rows hidden behind "Undo" don't count as neighbours.
panel._remove([q["bramble"].id])
check(q["bramble"].id not in panel.job_ids() and manager.find(q["bramble"].id) is not None, "one row behind Undo")
trigger(panel, [q["glass"].id], "Move up")
check(names_of(panel, q)[:3] == ["run", "glass", "blue"],
      f"Move up passes the row shown above, not the hidden one ({names_of(panel, q)})")
panel.undo_removal()
check(q["bramble"].id in panel.job_ids(), "Undo puts the hidden row back")
panel.close()

# ---- 7. names are plain text, never markup -----------------------------------
print("untrusted names")
manager = new_manager()
panel = new_panel(manager)
evil = make_job(manager, '<img src="file:///nonexistent/x.png"><b>bold</b>.mkv', DL)
broken = make_job(manager, "two\nlines.mkv", DL, Phase.FAILED, error="unsafe name")
manager.jobs_reset.emit()
model = panel.model
row = model.row_of(evil.id)
check(panel.cell_text(evil.id, "Name") == evil.name, "a name that looks like HTML is shown as written")
check(model.data(model.index(row, COL_NAME), Qt.ToolTipRole)
      == plain_tooltip(f"{evil.name}\nDownload from the server")
      and "&lt;img" in model.data(model.index(row, COL_NAME), Qt.ToolTipRole),
      "its tooltip is escaped (plain_tooltip) and says which way it goes")
check(panel.cell_text(broken.id, "Name") == "two�lines.mkv", "a line break in a name is shown as �")
odd = make_upload(manager, "re\u202eport.mkv", folder="/srv/<b>files</b>\nnew")
manager.jobs_reset.emit()
check(panel.cell_text(odd.id, "To") == "/srv/<b>files</b>�new"
      and panel.cell_text(odd.id, "Name") == "re�port.mkv"
      and model.data(model.index(model.row_of(odd.id), COL_PLACE), Qt.ToolTipRole)
      == plain_tooltip("On the server: /srv/<b>files</b>�new"),
      "direction overrides and control characters show as � (name and server folder); "
      "tooltips escaped")
shot(panel, "transfers-plain-names-dark", (1000, 190))
panel.close()

# ---- 7b. uploads: wording, To column, Details agree ---------------------------
print("uploads")
set_theme("dark")
manager = new_manager()
panel = new_panel(manager)
jobs = mixed_jobs(manager)
panel.resize(1300, 440)
panel.show()
pump(0.05)
up_expected = {   # Status column · whole line · Progress · Size · Speed · Time left · To · action
    "holiday": ("Uploading", "Uploading · 480 MB of 1.2 GB · 11.5 MB/s · about 2 min left",
                "40%", "480 MB of 1.2 GB", "11.5 MB/s", "about 2 min", SERVER, "pause"),
    "Family Photos": ("Getting ready…", "Getting ready…", "", "", "", "", SERVER, "pause"),
    "garden": ("Waiting · 2nd in line", "Waiting · 2nd in line", "", "820 MB", "", "", SERVER,
               "pause"),
    "Recipes": ("Paused · uploading", "Paused · 500 MB of 2.0 GB uploaded", "25%",
                "500 MB of 2.0 GB", "", "", SERVER, "resume"),
    "minutes": ("Couldn't upload · something with this name is already on the server",
                "Couldn't upload · something with this name is already on the server",
                "", "48.0 kB", "", "", SERVER, "retry"),
    "Wedding": ("Uploaded", "Uploaded · 3.4 GB", "100%", "3.4 GB", "", "",
                f"{SERVER}/Photos and more/2026", "show"),
}
for start, (status, line, pct, size, speed, eta, to, action) in up_expected.items():
    job = by_name(jobs, start)
    got = (panel.status_text(job.id), panel.status_line(job.id),
           *(panel.cell_text(job.id, c) for c in ("Progress", "Size", "Speed", "Time left", "To")),
           panel.action_for(job.id))
    check(got == (status, line, pct, size, speed, eta, to, action), f"upload {start}: {got}")
    check(status_text(job, manager) == line, f"upload {start}: status_text (Details) agrees")
failed_up = by_name(jobs, "minutes")
check(panel.state_for(failed_up.id).card.advice.startswith("It appeared there after you started"),
      "a failed upload's advice comes from friendly_job_error")
tip = panel.model.data(panel.model.index(panel.model.row_of(by_name(jobs, "holiday").id), COL_PLACE),
                       Qt.ToolTipRole)
check(tip == plain_tooltip(f"On the server: {SERVER}"), f"To tooltip for an upload {tip!r}")
tip = panel.model.data(panel.model.index(panel.model.row_of(by_name(jobs, "Quiet").id), COL_PLACE),
                       Qt.ToolTipRole)
check(tip == plain_tooltip(f"Saves to {MEDIA_TV}"), "To tooltip for a download unchanged")
check(panel.model.place(by_name(jobs, "holiday").id) is None
      and panel.model.target(by_name(jobs, "holiday").id).on_server,
      "an upload's To is a folder on the server, never looked up on this computer")
check(panel.summary_text() == "1 downloading · 1 uploading · 53.0 MB/s · 1 moving to Media · "
      "4 waiting · 2 couldn't finish", f"summary with uploads {panel.summary_text()!r}")
check(COLUMNS[COL_PLACE] == "To" and panel.model.headerData(COL_PLACE, Qt.Horizontal) == "To",
      "the column is titled To")
# An upload from a drive that isn't plugged in keeps the drive's capital.
unplugged = make_upload(manager, "clip.mkv", Phase.FAILED, source=f"{MEDIA}/Clips",
                        error="The item to upload is no longer on this computer.")
real_mounted = places._is_mounted
places._is_mounted = lambda path: not path.startswith(MEDIA)
check(card_state(unplugged).line == "Couldn't upload · Media isn't plugged in",
      f"unplugged drive, upload ({card_state(unplugged).line!r})")
places._is_mounted = real_mounted
manager.jobs.remove(unplugged)
# Summaries with only uploads, and with only downloads.
only_up = [j for j in jobs if j.is_upload]
check(dp.summary_for(only_up) == "1 uploading · 11.5 MB/s · 2 waiting · 1 couldn't finish",
      f"uploads only {dp.summary_for(only_up)!r}")
check(dp.summary_for([j for j in jobs if not j.is_upload])
      == "1 downloading · 41.5 MB/s · 1 moving to Media · 2 waiting · 1 couldn't finish",
      "downloads only: as before")
panel.close()

# ---- 7c. row buttons, Space, Pause all, Show on the server -----------------------
print("row buttons, Space, Pause all, Show on the server")
manager = new_manager()
calls = spy_on(manager)
panel = new_panel(manager)
opened: list[str] = []
panel.opener = lambda path: opened.append(path) or True
shown_on_server: list[str] = []
panel.show_on_server_requested.connect(shown_on_server.append)
jobs = mixed_jobs(manager)
panel.resize(1300, 560)
panel.show()
pump(0.1)
view = panel.view
quiet, holiday = by_name(jobs, "Quiet"), by_name(jobs, "holiday")
wedding, wanderers = by_name(jobs, "Wedding"), by_name(jobs, "The Wanderers")
parakeets, notes = by_name(jobs, "Parakeets"), by_name(jobs, "notes")
# Hover: the row shows its button at the end of the last column.
QTest.mouseMove(view.viewport(), row_point(panel, quiet.id))
row = panel.row_for(quiet.id)
rect = view.button_rect(row)
check(view.shows_button(row) and rect.isValid()
      and rect.right() < view.viewport().width() - XS and rect.height() < view.row_height(),
      f"the hovered row shows its button at its end ({rect})")
QTest.mouseMove(view.viewport(), row_point(panel, parakeets.id))
check(not view.shows_button(panel.row_for(parakeets.id)), "a row with no action (moving) shows none")
check(view.shows_button(row), "Pause stays visible away from the pointer")
check(not view.shows_button(panel.row_for(wedding.id)), "completed actions wait for hover or selection")
QTest.mouseMove(view.viewport(), rect.center())
mark = len(calls)
QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, rect.center())
pump(0.05)
check(calls[mark:] == [("pause", quiet.id)] and panel.status_text(quiet.id) == "Paused · downloading"
      and panel.selected_ids() == [], "clicking the row's button pauses it (and selects nothing)")
check(view.shows_button(row) and view.row_action(row) == "resume", "…and it now offers Resume")
QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, view.button_rect(row).center())
check(calls[-1] == ("enqueue_again", quiet.id), "…which resumes it")
# Selected rows show their buttons too.
panel.select([wedding.id, wanderers.id, notes.id])
QTest.mouseMove(view.viewport(), QPoint(5, view.viewport().height() - 3))
pump(0.05)
for job in (wedding, wanderers, notes):
    check(view.shows_button(panel.row_for(job.id)), f"selected {job.name[:12]}: button shown")
QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier,
                 view.button_rect(panel.row_for(wedding.id)).center())
check(shown_on_server == [wedding.id],
      f"a finished upload's button: Show on the server → its job id {shown_on_server}")
QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier,
                 view.button_rect(panel.row_for(wanderers.id)).center())
check(opened[-1:] == [str(wanderers.final_payload.parent)], "a finished download's button: Open folder")
QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier,
                 view.button_rect(panel.row_for(notes.id)).center())
check(calls[-1] == ("enqueue_again", notes.id), "a failed one's button: Try again")
check(panel.selected_ids() == [wanderers.id, notes.id, wedding.id],
      f"button clicks keep the selection ({panel.selected_ids()})")
# The text in the last column leaves room for the button.
panel.select([wedding.id])
pump(0.05)
log: list = []
view.paint_log = log
view.viewport().repaint()
view.paint_log = None
check(any(entry[1] == "to" for entry in log), "the To column painted with its own colour")
# Tooltip of the button: its action, in plain words.
seen_tips: list[str] = []
from PySide6.QtGui import QHelpEvent  # noqa: E402
from PySide6.QtWidgets import QToolTip  # noqa: E402
brect = view.button_rect(panel.row_for(wedding.id))
QApplication.sendEvent(view.viewport(), QHelpEvent(QEvent.ToolTip, brect.center(),
                                                   view.viewport().mapToGlobal(brect.center())))
check("Show on the server" in QToolTip.text() and "where it went" in QToolTip.text(),
      f"the button's tooltip says what it does ({QToolTip.text()!r})")
QToolTip.hideText()

# Menu: Show on the server (one row): a download's source, an upload's target.
for job in (quiet, holiday, wedding):
    shown_on_server.clear()
    check(trigger(panel, job.id, "Show on the server") and shown_on_server == [job.id],
          f"menu Show on the server for {job.name[:14]} → {shown_on_server}")
check("Show on the server" not in menu_texts(panel, [quiet.id, holiday.id]),
      "Show on the server only for one row")
check(menu_texts(panel, wedding.id) == ["Show on the server", "Details", "Copy server path",
                                        *MOVES, "Remove from list"],
      f"a finished upload: Show on the server first, no Open folder ({menu_texts(panel, wedding.id)})")
check(menu_texts(panel, holiday.id)[:2] == ["Pause", "Show on the server"]
      and "Open folder" not in menu_texts(panel, holiday.id), "an upload never offers Open folder")
pause_action = next(a for a in panel.menu_for(holiday.id).actions() if a.text() == "Pause")
check(pause_action.toolTip() == "Pause this upload. You can carry on later.",
      f"menu tooltips name the direction ({pause_action.toolTip()!r})")

# Space: pause what is going in the selection; if nothing is, resume.
orchard = by_name(jobs, "Orchard")
view.setFocus(Qt.TabFocusReason)
panel.select([holiday.id, orchard.id])
mark = len(calls)
QTest.keyClick(view, Qt.Key_Space)
check(calls[mark:] == [("pause", holiday.id)] and panel.status_text(holiday.id) == "Paused · uploading"
      and panel.status_text(orchard.id) == "Paused · downloading",
      "Space pauses the selected upload that was going")
mark = len(calls)
QTest.keyClick(view, Qt.Key_Space)
check(calls[mark:] == [("enqueue_again", orchard.id), ("enqueue_again", holiday.id)],
      "Space again resumes both")
check(panel.selected_ids() == [orchard.id, holiday.id], "Space keeps the selection")
pump(0.05)
# Pause all: shown with two or more running or waiting; pauses them all.
check(panel.pause_button.isVisibleTo(panel), "Pause all shown (several running or waiting)")
QTest.keyClick(view, Qt.Key_Tab, Qt.ShiftModifier)            # back from the list: the header
focused = QApplication.focusWidget()
check(focused in (panel.pause_button, panel.resume_button, panel.retry_button, panel.clear_button)
      and focused._kb_focus, f"Shift+Tab from the list reaches a header button, with its ring "
      f"({focused.accessibleName() if focused else None})")
panel.pause_button.setFocus(Qt.TabFocusReason)
shot(panel, "transfers-header-focus-dark", (1300, 560))
header_h = panel.header.height()
mark = len(calls)
QTest.mouseClick(panel.pause_button, Qt.LeftButton)
pump(0.05)
check(calls[mark] == ("pause_all",) and not any(
    j.phase in dp.GOING for j in manager.jobs), "Pause all → manager.pause_all; nothing goes on")
check(not panel.pause_button.isVisibleTo(panel) and panel.resume_button.isVisibleTo(panel),
      "Pause all hides; Resume all shows")
check(panel.header.height() == header_h, "the header keeps its height")
shot(panel, "transfers-paused-all-dark", (1300, 560))
panel.close()

# ---- 7d. removing with Undo ------------------------------------------------------
print("removing with Undo")
dp.UNDO_MS = 400                      # the real notice stays 8 s; the preview has no time for that
manager = new_manager()
calls = spy_on(manager)
panel = new_panel(manager)
jobs = mixed_jobs(manager)
panel.resize(1300, 560)
panel.show()
pump(0.1)
view = panel.view
view.setFocus(Qt.TabFocusReason)
quiet, holiday, orchard = by_name(jobs, "Quiet"), by_name(jobs, "holiday"), by_name(jobs, "Orchard")
blue, wanderers, notes = by_name(jobs, "Blue.Coast"), by_name(jobs, "The Wanderers"), by_name(jobs, "notes")
header_h = panel.header.height()
row_before = panel.row_for(quiet.id)
order_before = panel.job_ids()
panel.select([quiet.id])
mark = len(calls)
QTest.keyClick(view, Qt.Key_Delete)
pump(0.05)
check(quiet.id not in panel.job_ids() and manager.find(quiet.id) is quiet
      and calls[mark:] == [("pause", quiet.id)] and quiet.phase is Phase.PAUSED,
      "Delete on a running download: hidden and paused, not removed yet")
check(panel.undo_notice_text() == f"Removed “{quiet.name}” · Undo"
      and panel.pending_removals() == [quiet.id], f"the notice: {panel.undo_notice_text()!r}")
check("paused" in panel.undo_notice.toolTip() and "carries on" in panel.undo_notice.toolTip(),
      "the notice's tooltip says it is paused and Undo carries on")
check(not panel.summary_text().startswith("1 downloading") and "paused" not in panel.summary_text(),
      f"the summary leaves it out ({panel.summary_text()!r})")
check(panel.header.height() == header_h, "the notice doesn't change the header's height")
check(panel.undo_notice.width() < panel.width() // 2
      and panel.undo_notice.message.shown_text() != panel.undo_notice.message.text()
      and panel.undo_notice.message.shown_text().endswith("NoGrp” ·"),
      f"a long name is shortened in the middle ({panel.undo_notice.message.shown_text()!r})")
mark = len(calls)
QTest.mouseClick(panel.undo_notice.undo_button, Qt.LeftButton)
pump(0.05)
check(panel.row_for(quiet.id) == row_before and panel.job_ids() == order_before,
      "Undo puts it back in its place")
check(calls[mark:] == [("enqueue_again", quiet.id)] and quiet.phase is Phase.QUEUED,
      "…and carries on with it (it was only paused meanwhile)")
check(panel.undo_notice_text() == "" and panel.selected_ids() == [quiet.id], "notice gone, row selected")
pump(0.6)
check(manager.find(quiet.id) is quiet and ("remove", quiet.id) not in calls,
      "after Undo nothing is removed when the time is up")

# Ctrl+Z: a paused one comes back still paused.
panel.select([orchard.id])
QTest.keyClick(view, Qt.Key_Delete)
check(orchard.id not in panel.job_ids() and ("pause", orchard.id) not in calls,
      "a paused one is hidden without another pause")
mark = len(calls)
QTest.keyClick(view, Qt.Key_Z, Qt.ControlModifier)
check(orchard.id in panel.job_ids() and calls[mark:] == [] and orchard.phase is Phase.PAUSED,
      "Ctrl+Z puts it back as it was (paused)")

# Time's up: removed for real.
panel.select([blue.id])
QTest.keyClick(view, Qt.Key_Delete)
check(manager.find(blue.id) is blue, "waiting one hidden")
pump(0.7)
check(("remove", blue.id) in calls and manager.find(blue.id) is None and panel.undo_notice_text() == "",
      "when the notice goes, manager.remove is called")

# Several at once (a mix): one notice, one Undo for all.
panel.select([holiday.id, orchard.id, wanderers.id])
mark = len(calls)
QTest.keyClick(view, Qt.Key_Delete)
check(panel.undo_notice_text() == "Removed 3 transfers · Undo"
      and calls[mark:] == [("pause", holiday.id)] and not panel.job_ids().count(wanderers.id),
      f"three: {panel.undo_notice_text()!r}, only the running one paused")
pump(0.05)
check(panel.clear_button.isVisibleTo(panel) == any(
    j.phase is Phase.DONE for j in manager.jobs if j.id in panel.job_ids()),
      "Clear finished follows what is shown")
mark = len(calls)
panel.undo_notice.undo_button.setFocus(Qt.TabFocusReason)
QTest.keyClick(panel.undo_notice.undo_button, Qt.Key_Space)
pump(0.05)
check(all(i in panel.job_ids() for i in (holiday.id, orchard.id, wanderers.id))
      and calls[mark:] == [("enqueue_again", holiday.id)]
      and wanderers.phase is Phase.DONE and orchard.phase is Phase.PAUSED,
      "Undo (Space on the focused button) brings all three back; only the running one carries on")
check(view.hasFocus(), "the keyboard goes back to the list")

# Finished and failed ones go at once, with no notice.
panel.select([wanderers.id, notes.id])
mark = len(calls)
QTest.keyClick(view, Qt.Key_Delete)
check(calls[mark:] == [("remove", wanderers.id), ("remove", notes.id)]
      and panel.undo_notice_text() == "", "finished and failed: removed at once, no Undo")

# A new removal makes the previous one final.
panel.select([orchard.id])
QTest.keyClick(view, Qt.Key_Delete)
panel.select([holiday.id])
mark = len(calls)
QTest.keyClick(view, Qt.Key_Delete)
check(calls[mark:] == [("remove", orchard.id), ("pause", holiday.id)]
      and panel.undo_notice_text() == f"Removed “{holiday.name}” · Undo",
      "removing another one makes the first final; Undo is for the last one")
QTest.keyClick(view, Qt.Key_Z, Qt.ControlModifier)

# Removed by the manager meanwhile: the notice follows, nothing breaks.
a_job, b_job = by_name(jobs, "Bramble"), by_name(jobs, "garden")
panel.select([a_job.id, b_job.id])
QTest.keyClick(view, Qt.Key_Delete)
check(panel.undo_notice_text() == "Removed 2 transfers · Undo", "two hidden")
manager.remove(a_job.id)
pump(0.05)
check(panel.undo_notice_text() == f"Removed “{b_job.name}” · Undo"
      and panel.pending_removals() == [b_job.id], "one removed by the manager: the notice says one")
manager.remove(b_job.id)
pump(0.05)
check(panel.undo_notice_text() == "" and panel.pending_removals() == [], "both gone: the notice goes")
QTest.keyClick(view, Qt.Key_Z, Qt.ControlModifier)
check(a_job.id not in panel.job_ids() and b_job.id not in panel.job_ids(), "Undo then does nothing")

# Set going again from elsewhere (its details' Resume): it comes back into view.
recipes = by_name(jobs, "Recipes")
panel.select([recipes.id])
QTest.keyClick(view, Qt.Key_Delete)
manager.enqueue_again(recipes.id)
pump(0.05)
check(recipes.id in panel.job_ids() and panel.undo_notice_text() == "",
      "resumed elsewhere while hidden: shown again, notice gone")

# Resume all never brings back what was just removed.
for job in (quiet, holiday):
    manager.pause(job.id)
pump(0.05)
paused_now = [j for j in manager.jobs if j.phase in dp.PAUSED_LOOK]
victim = paused_now[-1]
panel.select([victim.id])
QTest.keyClick(view, Qt.Key_Delete)
pump(0.05)
mark = len(calls)
QTest.mouseClick(panel.resume_button, Qt.LeftButton)
check(calls[mark] == ("remove", victim.id) and ("resume_all",) in calls[mark:]
      and manager.find(victim.id) is None, "Resume all: the hidden one is removed first")

# Quitting with a removal pending: commit_pending_removals, then the queue is saved without it.
panel.select([quiet.id])
QTest.keyClick(view, Qt.Key_Delete)
panel.commit_pending_removals()
panel.commit_pending_removals()          # twice is harmless
manager.shutdown()
again = JobManager(fake_settings())
again._timer.stop()
again.load()
check(manager.find(quiet.id) is None and again.find(quiet.id) is None
      and len(again.jobs) == len(manager.jobs),
      "commit_pending_removals before shutdown: gone for good, not back (paused) next time")
again.shutdown()
check(panel.header.height() == header_h, "header height unchanged throughout")
panel.close()
dp.UNDO_MS = 8000

# ---- 7d2. a download saved under another name ("Movie (2).mkv") -----------------
print("renamed downloads")
manager = new_manager()
panel = new_panel(manager)
movie = make_job(manager, "Harbour.Lights.2024.mkv", DL, Phase.QUEUED, total_bytes=4_100_000_000,
                 local_name="Harbour.Lights.2024 (2).mkv")          # chosen when queued
later = make_job(manager, "Blue.Coast.2010.mkv", DL, Phase.QUEUED, total_bytes=16_400_000_000)
same = make_upload(manager, "holiday (2).mkv", Phase.QUEUED, total_bytes=1_200_000_000)
manager.jobs_reset.emit()
panel.resize(1300, 300)
panel.show()
pump(0.05)


def name_tip_of(job):
    return panel.model.data(panel.model.index(panel.model.row_of(job.id), COL_NAME), Qt.ToolTipRole)


check(panel.cell_text(movie.id, "Name") == "Harbour.Lights.2024 (2).mkv",
      f"Name shows the name it is saved under ({panel.cell_text(movie.id, 'Name')!r})")
check(name_tip_of(movie) == plain_tooltip("Saved as “Harbour.Lights.2024 (2).mkv” (on the server: "
                                          "“Harbour.Lights.2024.mkv”)\nDownload from the server"),
      f"…and its tooltip names both ({name_tip_of(movie)!r})")
check(panel.cell_text(later.id, "Name") == "Blue.Coast.2010.mkv"
      and name_tip_of(later) == plain_tooltip("Blue.Coast.2010.mkv\nDownload from the server"),
      "a download keeping its name is shown as before")
check(panel.cell_text(same.id, "Name") == "holiday (2).mkv"
      and "Saved as" not in name_tip_of(same), "an upload shows its name on the server, no 'Saved as'")
# Renamed as it starts (something took the name meanwhile): the row follows.
later.local_name = "Blue.Coast.2010 (2).mkv"
later.note = ("Saved as “Blue.Coast.2010 (2).mkv”: something called “Blue.Coast.2010.mkv” "
              "appeared in the folder after it was queued.")
later.phase = Phase.DOWNLOADING
manager.job_changed.emit(later.id)
pump(0.05)
check(panel.cell_text(later.id, "Name") == "Blue.Coast.2010 (2).mkv",
      f"renamed as it started: the Name column follows ({panel.cell_text(later.id, 'Name')!r})")
hostile = make_job(manager, "plain.mkv", DL, Phase.QUEUED, local_name="evil‮gpj.mkv")
manager.job_added.emit(hostile.id)
pump(0.05)
check(panel.cell_text(hostile.id, "Name") == "evil�gpj.mkv" and "‮" not in name_tip_of(hostile),
      "a saved name is plain text too (overrides replaced)")
panel.select([movie.id])
panel.view.setFocus(Qt.TabFocusReason)
QTest.keyClick(panel.view, Qt.Key_Delete)
check("Harbour.Lights.2024 (2).mkv" in panel.undo_notice_text(),
      f"the Undo notice says the saved name ({panel.undo_notice_text()!r})")
panel.undo_removal()
for theme_name in ("dark", "light"):
    set_theme(theme_name)
    QTest.mouseMove(panel.view.viewport(), row_point(panel, movie.id))
    shot(panel, f"transfers-renamed-{theme_name}", (1300, 300))
set_theme("dark")
panel.close()

# ---- 7e. contrast: every text colour against the fill really behind it ----------
print("contrast")
for theme_name in ("dark", "light"):
    set_theme(theme_name)
    manager = new_manager()
    panel = new_panel(manager)
    jobs = every_state(manager)
    panel.resize(1300, 720)
    panel.show()
    pump(0.1)
    view = panel.view
    c = colors(view.palette())
    ids = panel.job_ids()
    worst = (99.0, "")
    entries = 0
    fills_ok = True
    for focused in (True, False):
        if focused:
            view.setFocus(Qt.TabFocusReason)
        else:
            view.clearFocus()
        for mode in ("plain", "hover", "selected", "selected+hover"):
            panel.select(ids if mode.startswith("selected") else [])
            target_row = panel.row_for(by_name(jobs, "notes").id)
            if mode.endswith("hover"):
                QTest.mouseMove(view.viewport(), view.visualRect(view.model().index(target_row, 1)).center())
            else:
                QTest.mouseMove(view.viewport(), QPoint(view.viewport().width() // 2,
                                                        view.viewport().height() - 2))
            pump(0.02)
            log = []
            view.paint_log = log
            image = panel.grab().toImage()
            view.paint_log = None
            selected = mode.startswith("selected")
            for jid, part, colour, fill in log:
                row = panel.row_for(jid)
                hovered = mode.endswith("hover") and row == target_row
                if fill != view.row_fill(selected, hovered):
                    fills_ok = False
                ratio = contrast(colour, fill)
                entries += 1
                if ratio < worst[0]:
                    worst = (ratio, f"{mode}{' focused' if focused else ''}: "
                                    f"{panel.model.name(jid)[:18]} {part}")
            # The fill used is the colour really painted behind the row.
            for jid in ids:
                rect = view.visualRect(view.index_of(jid))
                point = view.viewport().mapTo(panel, QPoint(XS + 5, rect.center().y()))
                pixel = image.pixelColor(point)
                row = panel.row_for(jid)
                want = view.row_fill(selected, mode.endswith("hover") and row == target_row)
                if max(abs(pixel.red() - want.red()), abs(pixel.green() - want.green()),
                       abs(pixel.blue() - want.blue())) > 3:
                    fills_ok = False
                    print(f"    fill differs on {panel.model.name(jid)[:16]} ({mode}): "
                          f"{pixel.name()} vs {want.name()}")
            if mode == "selected" and focused:
                shot(panel, f"transfers-contrast-selected-{theme_name}", (1300, 720))
    check(entries > 300 and worst[0] >= 4.5,
          f"{theme_name}: every text colour reads at 4.5:1 or more on its row's fill "
          f"({entries} painted, worst {worst[0]:.2f}: {worst[1]})")
    check(fills_ok, f"{theme_name}: the fill each colour was checked against is the one painted")
    parts = {entry[1] for entry in log}
    check({"name", "badge", "status", "status-rest", "percent", "size", "to"} <= parts,
          f"{theme_name}: names, badges, status words, numbers and To are all checked ({sorted(parts)})")
    plain_red = contrast(dp.tone_colour(c, "danger"), view.row_fill(True, False))
    print(f"  {theme_name}: \"Couldn't download\" red without the fix would be {plain_red:.1f}:1 "
          f"on a selected row; now {contrast(dp.ink(c, 'danger', view.row_fill(True, False)), view.row_fill(True, False)):.1f}:1")
    panel.close()

# The Undo link and the header's summary read on what is behind them.
set_theme("dark")
notice = dp.UndoNotice()
notice.set_removed(["holiday.mkv"], "tip")
back = colors(notice.palette()).accent_soft
check(contrast(notice.undo_button.link_colour(), back) >= 4.5,
      f"Undo link: {contrast(notice.undo_button.link_colour(), back):.1f}:1 on the notice")
notice.deleteLater()

# ---- 7f. a header state saved before this round still restores -----------------
print("old header state")
manager = new_manager()
panel = new_panel(manager)
fake_jobs(manager)
panel.resize(1300, 330)
panel.show()
pump(0.05)
panel.restore_header_state(OLD_HEADER_STATE)
pump(0.05)
oh = panel.view.header()
check(oh.sectionSize(COL_NAME) == 420 and oh.isSectionHidden(COL_SPEED) and oh.user_sized
      and (oh.sortIndicatorSection(), oh.sortIndicatorOrder()) == (COL_SIZE, Qt.DescendingOrder)
      and not oh.isSectionHidden(COL_PLACE) and panel._header_is_sane(),
      "the state saved by the old list (with 'Save to') restores: widths, hidden column, sort")
panel.close()

# ---- 7g. a folder's files under its row -----------------------------------------
print("a folder's files")
SEASON = [("Season 1/Episode 01.mkv", 1_400_000_000), ("Season 1/Episode 02.mkv", 1_380_000_000),
          ("Season 1/Episode 10.mkv", 1_420_000_000),
          ("Season 1/Extras/Behind the scenes.mkv", 610_000_000),
          ("Season 1/Extras/notes.txt", 2_400), ("cover.jpg", 840_000)]


def folder_job(manager, name, files, phase=Phase.DOWNLOADING, done=None, busy=(),
               dest=MEDIA_TV, upto=None, **attrs) -> Job:
    """A folder download whose listing (lftp find -l, as the download writes
    it) holds `files`, the first `upto` of them so far; `done` / `busy` are
    the last measurement of each file, as JobManager leaves it."""
    job = make_job(manager, name, dest, phase, **attrs)
    write_listing(job, files[:upto] if upto is not None else files)
    job.file_done, job.file_busy = dict(done or {}), set(busy)
    return job


def write_listing(job, files) -> None:
    lines = [f"drwxr-xr-x  user/user      4096 2026-12-19 08:50:13 {job.remote_path}/"]
    lines += [f"-rw-r--r--  user/user  {size:>10} 2026-12-19 08:50:13 {job.remote_path}/{path}"
              for path, size in files]
    job.contents_path.parent.mkdir(parents=True, exist_ok=True)
    job.contents_path.write_text("\n".join(lines) + "\n", encoding="utf-8", errors="surrogateescape")


for theme_name in ("dark", "light"):
    set_theme(theme_name)
    manager = new_manager()
    measured: list[str] = []

    def measure(jid, _manager=manager):
        """Opening a paused folder measures its files (here: made up, no disk);
        a running or finished one isn't (as JobManager.measure_files)."""
        job = _manager.find(jid)
        if job.phase is not Phase.PAUSED:
            return False
        measured.append(jid)
        job.file_done = {"Season 1/Episode 01.mkv": 1_400_000_000,
                         "Season 1/Episode 02.mkv": 300_000_000}
        job.file_busy = {"Season 1/Episode 02.mkv"}
        return True
    manager.measure_files = measure
    panel = new_panel(manager)
    total = sum(size for _, size in SEASON)
    running = folder_job(
        manager, "Quiet Harbor Season 1", SEASON, Phase.DOWNLOADING, total_bytes=total,
        done_bytes=2_840_000_000, speed=38_000_000, eta=95, connections=16,
        done={"Season 1/Episode 01.mkv": 1_400_000_000, "Season 1/Episode 02.mkv": 600_000_000,
              "cover.jpg": 840_000},
        busy={"Season 1/Episode 02.mkv"})
    running.file_speed = {"Season 1/Episode 02.mkv": 21_400_000.0}
    paused = folder_job(manager, "Lantern Street Season 2", SEASON[:3], Phase.PAUSED,
                        total_bytes=4_200_000_000, done_bytes=1_700_000_000)
    finished = folder_job(manager, "Amber Lane Specials", SEASON[3:], Phase.DONE,
                          total_bytes=610_842_400, done_bytes=610_842_400)
    single = make_job(manager, "Blue.Coast.2010.1080p.mkv", DL, total_bytes=16_400_000_000)
    upload = make_upload(manager, "Recipes", Phase.QUEUED, total_bytes=2_000_000)
    manager.jobs_reset.emit()
    panel.resize(1300, 560)
    panel.show()
    pump(0.1)
    view, proxy = panel.view, panel.proxy

    def count(job):
        return proxy.rowCount(view.index_of(job.id))
    if theme_name == "dark":
        check((count(running), count(paused), count(finished), count(single), count(upload))
              == (6, 3, 3, 0, 0),
              "a folder download's row holds a row per file; a file and an upload hold none")
        check(not panel.files_shown(running.id), "a folder's files start hidden")
    check(panel.show_files(running.id) and panel.files_shown(running.id),
          f"{theme_name}: opening the folder shows its files")
    pump(0.05)
    rows = panel.file_rows(running.id)
    got = [(r["Name"], r["Status"], r["Progress"]) for r in rows]
    check(got == [("Season 1/Episode 01.mkv", "Done", "100%"),
                  ("Season 1/Episode 02.mkv", "Downloading", "43%"),
                  ("Season 1/Episode 10.mkv", "Waiting", ""),
                  ("Season 1/Extras/Behind the scenes.mkv", "Waiting", ""),
                  ("Season 1/Extras/notes.txt", "Waiting", ""),
                  ("cover.jpg", "Done", "100%")],
          f"{theme_name}: each file says where it is: done, downloading (its %), waiting ({got})")
    check(rows[1]["Size"] == f"{dp.amount(600_000_000, 1_380_000_000)}" and rows[2]["Size"],
          f"{theme_name}: and how much of it is here ({rows[1]['Size']!r}, {rows[2]['Size']!r})")
    speeds = [r["Speed"] for r in rows]
    check(speeds == ["", dp.friendly_speed(21_400_000), "", "", "", ""],
          f"{theme_name}: the file being written shows its own speed, the others none ({speeds})")
    panel.show_files(paused.id)
    panel.show_files(finished.id)
    pump(0.05)
    check(measured == [paused.id] and [r["Status"] for r in panel.file_rows(paused.id)]
          == ["Done", "Paused", "Paused"]
          and panel.file_rows(paused.id)[1]["Progress"] == "22%",
          f"{theme_name}: a paused folder is measured when opened ({measured}, "
          f"{[(r['Status'], r['Progress']) for r in panel.file_rows(paused.id)]})")
    check([r["Status"] for r in panel.file_rows(finished.id)] == ["Done"] * 3,
          f"{theme_name}: a finished folder's files are all done")
    shot(panel, f"transfers-folder-files-{theme_name}", (1300, 560))
    measured.clear()

    if theme_name == "dark":
        # A tick: the folder's files follow the download, nothing is rebuilt.
        spy = ModelSpy(proxy)
        running.file_done["Season 1/Episode 02.mkv"] = 1_380_000_000
        running.file_busy = set()
        running.file_done["Season 1/Episode 10.mkv"] = 70_000_000
        running.file_busy = {"Season 1/Episode 10.mkv"}
        running.file_speed = {"Season 1/Episode 10.mkv": 35_000_000.0}
        manager.job_changed.emit(running.id)
        pump(0.05)
        got = [r["Status"] for r in panel.file_rows(running.id)][:3]
        check(got == ["Done", "Done", "Downloading"] and spy.resets == 0 and spy.layouts == 0,
              f"a tick moves each file on, nothing reset ({got}, {spy.resets} resets)")
        speeds = [r["Speed"] for r in panel.file_rows(running.id)][:3]
        check(speeds == ["", "", dp.friendly_speed(35_000_000)],
              f"…and each file's speed with it ({speeds})")
        log: list = []
        view.paint_log = log
        panel.grab()
        view.paint_log = None
        painted = {part for key, part, *_ in log
                   if key == f"{running.id}/Season 1/Episode 10.mkv"}
        check("speed" in painted, f"the speed is painted in the file's row ({sorted(painted)})")

        # The listing arrives while the folder downloads: rows come as it grows.
        growing = folder_job(manager, "Orchard Games Finals", SEASON, Phase.DOWNLOADING, upto=2,
                             total_bytes=total)
        manager.job_added.emit(growing.id)
        pump(0.05)
        first = count(growing)
        panel.show_files(growing.id)
        write_listing(growing, SEASON)
        os_utime = __import__("os").utime
        os_utime(growing.contents_path, ns=(1, 2))          # a new size and time: read again
        spy.clear()
        manager.job_changed.emit(growing.id)
        pump(0.05)
        check((first, count(growing), spy.resets) == (2, 6, 0) and panel.files_shown(growing.id),
              f"rows come as the listing grows, the folder stays open ({first} → "
              f"{count(growing)}, {spy.resets} resets)")

        # Files are never selected, hovered or acted on; the keyboard skips them.
        panel.select([running.id])
        view.setFocus(Qt.TabFocusReason)
        view.setCurrentIndex(view.index_of(running.id))
        QTest.keyClick(view, Qt.Key_Down)
        pump(0.02)
        check(view.job_id_at(view.currentIndex()) == paused.id,
              f"Down goes from a folder to the next transfer, past its files "
              f"({panel.model.name(view.job_id_at(view.currentIndex()))!r})")
        child = proxy.index(1, COL_NAME, view.index_of(running.id))
        QTest.mouseMove(view.viewport(), view.visualRect(child).center())
        pump(0.02)
        check(view._hover_row == -1 and view._button_row_at(view.visualRect(child).center()) < 0,
              "a file's row has no hover fill and no button")
        QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.ControlModifier,
                         view.visualRect(child).center())
        pump(0.02)
        check(all(panel.model.has(j) for j in panel.selected_ids()),
              f"a click on a file selects nothing of its own ({panel.selected_ids()})")
        # Shift+click from the folder to the transfer after its files: the
        # two transfers, never a file's row taken for another transfer.
        QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, row_point(panel, running.id))
        QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.ShiftModifier, row_point(panel, paused.id))
        pump(0.02)
        check(panel.selected_ids() == [running.id, paused.id],
              f"Shift+click across an open folder selects the transfers only "
              f"({[panel.model.name(j) for j in panel.selected_ids()]})")
        check(view._gap_at(view.visualRect(child).center().y()) == view.index_of(running.id).row() + 1,
              "dragging over a folder's files drops after the folder")
        before = panel.file_rows(running.id)
        panel.move_transfers([finished.id], "top")
        pump(0.05)
        check(panel.job_ids()[0] == finished.id and panel.files_shown(running.id)
              and panel.file_rows(running.id) == before and panel.files_shown(finished.id),
              "moving transfers keeps each folder open with its own files")
        click_header(panel, COL_SIZE)               # smallest first
        sizes = [r["Name"] for r in panel.file_rows(running.id)]
        check(sizes[:2] == ["Season 1/Extras/notes.txt", "cover.jpg"]
              and sizes[-1] == "Season 1/Episode 10.mkv",
              f"sorted by size, a folder's files sort among themselves ({sizes})")
        click_header(panel, COL_SIZE)
        click_header(panel, COL_SIZE)               # back to the queue order
        check(panel.is_queue_order(), "and back to the queue order")
        running.file_speed = {"Season 1/Episode 10.mkv": 35_000_000.0,
                              "Season 1/Extras/notes.txt": 9_000.0}
        running.file_busy = set(running.file_speed)
        running.file_done["Season 1/Extras/notes.txt"] = 1
        manager.job_changed.emit(running.id)
        view.sortByColumn(COL_SPEED, Qt.DescendingOrder)
        pump(0.05)
        fastest = [r["Name"] for r in panel.file_rows(running.id)][:2]
        check(fastest == ["Season 1/Episode 10.mkv", "Season 1/Extras/notes.txt"],
              f"sorted by speed, the fastest file comes first ({fastest})")
        view.sortByColumn(-1, Qt.DescendingOrder)
        pump(0.02)
        check(panel.is_queue_order(), "and back to the queue order")

        # Names are plain text: markup shows as typed, direction marks don't turn names round.
        odd = folder_job(manager, "Odd names", [("<b>bold</b>.txt", 10),
                                                ("invoice‮gpj.exe", 20)], Phase.QUEUED)
        manager.job_added.emit(odd.id)
        pump(0.05)
        names = [r["Name"] for r in panel.file_rows(odd.id)]
        check(names[0] == "<b>bold</b>.txt" and "‮" not in names[1],
              f"file names are plain text ({names})")

        # Taking a folder off the list takes its files with it.
        spy.clear()
        qt_before = len(qt_messages)
        manager.remove(running.id)
        pump(0.05)
        check(not panel.model.has(running.id) and len(qt_messages) == qt_before,
              "removing an open folder takes its files with it, quietly")

    # Contrast: every colour on a file's row, and the arrow.
    log: list = []
    view.paint_log = log
    panel.grab()
    view.paint_log = None
    files = [e for e in log if "/" in e[0]]
    arrows = [e for e in log if e[1] == "arrow"]
    worst = min((contrast(colour, fill), part) for _jid, part, colour, fill in files + arrows)
    check(len(files) > 20 and arrows and worst[0] >= 4.5,
          f"{theme_name}: a file's name, status and numbers, and the arrow, read at 4.5:1 "
          f"or more ({len(files)} painted, worst {worst[0]:.2f}: {worst[1]})")
    panel.close()

set_theme("dark")
manager = new_manager()
manager.measure_files = lambda jid: False
panel = new_panel(manager)
many = [(f"Archive/Part {i:04d}.bin", 1_000_000 + i) for i in range(2000)]
big = folder_job(manager, "Big archive", many, Phase.DOWNLOADING, total_bytes=2_002_000_000,
                 done={p: 1_000_000 for p, _ in many[:900]}, busy={many[900][0]})
manager.jobs_reset.emit()
panel.resize(1300, 520)
panel.show()
pump(0.1)
t0 = time.perf_counter()
panel.show_files(big.id)
pump(0.02)
open_ms = (time.perf_counter() - t0) * 1000
ticks = []
for i in range(20):
    big.file_done[many[901 + i][0]] = 500_000
    t0 = time.perf_counter()
    manager.job_changed.emit(big.id)
    pump(0.01)
    ticks.append((time.perf_counter() - t0) * 1000)
t0 = time.perf_counter()
panel.view.sortByColumn(COL_SIZE, Qt.DescendingOrder)
pump(0.02)
sort_ms = (time.perf_counter() - t0) * 1000
panel.view.sortByColumn(-1, Qt.AscendingOrder)
print(f"  2,000 files: opened in {open_ms:.0f} ms, ticks up to {max(ticks):.0f} ms, "
      f"sorted by size in {sort_ms:.0f} ms")
check(open_ms < 800 and max(ticks) < 250 and sort_ms < 1500,
      "a folder of 2,000 files opens, ticks and sorts quickly")
panel.close()

# ---- 8. live theme switch (built dark, shown light) -------------------------
set_theme("dark")
manager = new_manager()
panel = new_panel(manager)
fake_jobs(manager)
panel.resize(1300, 330)
panel.show()
pump(0.2)
set_theme("light")
shot(panel, "transfers-switched-light", (1300, 330))
panel.close()

# ---- 9. 1,000 transfers ------------------------------------------------------
print("stress: 1,000 transfers")
for theme_name in ("dark", "light"):
    set_theme(theme_name)
    manager = new_manager()
    panel = new_panel(manager)
    panel.resize(1300, 520)
    panel.show()
    pump(0.1)
    jobs = many_jobs(manager, 1000, running=60)
    t0 = time.perf_counter()
    manager.jobs_reset.emit()
    pump(0.05)
    build_ms = (time.perf_counter() - t0) * 1000
    spy = ModelSpy(panel.proxy)
    counter = LayoutCounter()
    for w in (panel, panel.card, panel.view, panel.view.viewport()):
        w.installEventFilter(counter)
    panel.select([jobs[5].id, jobs[700].id])
    pump(0.3)
    counter.count = 0
    spy.clear()
    tick_ms = []
    running = [j for j in jobs if j.phase is Phase.DOWNLOADING]
    for tick in range(5):
        t0 = time.perf_counter()
        for job in running:
            job.done_bytes = min(job.total_bytes, job.done_bytes + int(job.speed))
            job.speed *= 1.01
            job.eta = max(0, job.eta - 1)
            manager.job_changed.emit(job.id)
        app.processEvents()
        tick_ms.append((time.perf_counter() - t0) * 1000)
    print(f"  {theme_name}: 1,000 rows built in {build_ms:.0f} ms; a tick of 60 running downloads "
          f"avg {sum(tick_ms) / len(tick_ms):.1f} ms, max {max(tick_ms):.1f} ms; "
          f"layout requests {counter.count}, resets {spy.resets}, re-layouts {spy.layouts}")
    check(counter.count == 0 and spy.resets == 0 and spy.layouts == 0,
          "progress ticks cause no layout requests, resets or re-sorts")
    check(len(spy.rows) == 5 * len(running), f"one dataChanged per changed row ({len(spy.rows)})")
    check(panel.selected_ids() == [jobs[5].id, jobs[700].id], "selection kept through the ticks")
    check(build_ms < 1500, f"1,000 rows build quickly ({build_ms:.0f} ms)")
    check(max(tick_ms) < 250, f"ticks stay smooth (max {max(tick_ms):.0f} ms for 60 updates)")
    cpu0, wall0 = time.process_time(), time.perf_counter()
    for _ in range(3):
        for job in running[:5]:
            job.done_bytes = min(job.total_bytes, job.done_bytes + int(job.speed))
            manager.job_changed.emit(job.id)
        pump(1.0)
    cpu = (time.process_time() - cpu0) / (time.perf_counter() - wall0) * 100
    print(f"  {theme_name}: CPU while 5 of 1,000 downloads tick once a second: {cpu:.0f}% of one core "
          "(offscreen, software painting)")
    if theme_name == "dark":
        t0 = time.perf_counter()
        panel.view.sortByColumn(COL_SIZE, Qt.DescendingOrder)
        sort_ms = (time.perf_counter() - t0) * 1000
        t0 = time.perf_counter()
        manager.resume_all()
        pump(0.05)
        resume_ms = (time.perf_counter() - t0) * 1000
        t0 = time.perf_counter()
        manager.clear_finished()
        pump(0.05)
        clear_ms = (time.perf_counter() - t0) * 1000
        print(f"  sort 1,000 by size {sort_ms:.0f} ms; Resume all (250) {resume_ms:.0f} ms; "
              f"Clear finished (250) {clear_ms:.0f} ms")
        check(sort_ms < 500 and resume_ms < 1500 and clear_ms < 1500,
              "sorting, Resume all and Clear finished stay quick with 1,000 rows")
        panel.view.sortByColumn(-1, Qt.AscendingOrder)
    shot(panel, f"transfers-stress-{theme_name}", (1300, 520))
    panel.close()

pump(0.2)
check(not qt_messages, f"no Qt warnings ({qt_messages[:3]})")
check(not py_errors, f"no Python errors ({py_errors[:3]})")
print()
for p in shots:
    print(p)
print(f"\n{len(shots)} screenshots in {OUT}")
print("problems:", "none" if not problems else f"{len(problems)}\n  " + "\n  ".join(problems))
sys.exit(1 if problems else 0)
