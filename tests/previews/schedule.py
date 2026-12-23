"""Preview + checks: start at a set time (ui/schedule_dialog.py and the
Transfers header in ui/downloads_panel.py), in both themes.

    python tests/previews/schedule.py

Renders the "Start later" dialog (tonight, tomorrow, changing a set time),
the Transfers header offering "Start later…" (on an empty list too), and the
header once a time is set ("Starts at 23:00 (in 4 h) · Start now  Change…")
over waiting rows that say "Waiting · starts at 23:00", or over an empty
list (what is added afterwards waits), wide and narrow.  Checks the wording, the
"in …" line following the clock, Enter and Esc in the dialog, the buttons
and links calling the manager, keyboard focus, and the moment the time comes
(the notice goes, the rows are worded as usual again).

The clock is fake (a fixed evening on this computer's clock), the manager's
scheduler is stopped and its start is replaced, so nothing is transferred;
the dialog is never exec()'d (the panel's ask_time is replaced).  Prints
"problems: none" (exit 0) when every check passes.
"""
import datetime
import sys
import warnings

from _harness import (
    DOWNLOADS, MEDIA_TV, ROOT, fake_settings, install_fakes, make_app, pump, set_theme, snap,
)

warnings.simplefilter("default")
app = make_app("dark")
install_fakes()

from PySide6.QtCore import QTime, Qt, QtMsgType, qInstallMessageHandler  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QDialog  # noqa: E402

from ftptus.jobs import Job, JobManager, Phase  # noqa: E402
from ftptus.ui.downloads_panel import DownloadsPanel  # noqa: E402
from ftptus.ui.schedule_dialog import (  # noqa: E402
    ScheduleDialog, day_and_time, default_time, in_words, next_at, when_line,
)

shots: list = []
problems: list[str] = []
qt_messages: list[str] = []
py_errors: list[str] = []


def on_qt(kind, ctx, msg):
    if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg) \
            and not (msg.startswith("This plugin does not support")
                     or ctx.category == "kf.windowsystem"):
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


def at(hour: int, minute: int = 0, days: int = 0) -> float:
    """A moment on this computer's clock: a fixed day (28 Nov 2026) + days."""
    day = datetime.date(2026, 11, 28) + datetime.timedelta(days=days)
    return datetime.datetime.combine(day, datetime.time(hour, minute)).timestamp()


class Clock:
    def __init__(self, t: float):
        self.t = t

    def __call__(self) -> float:
        return self.t


def new_manager(clock) -> JobManager:
    manager = JobManager(fake_settings())
    manager._timer.stop()                    # never let it tick
    manager.now = clock
    started: list[str] = []

    def fake_start(job, _manager=manager):
        """Started as far as the list can tell; nothing is run."""
        started.append(job.id)
        job.phase = Phase.DOWNLOADING
        _manager.job_changed.emit(job.id)
    manager._start = fake_start
    manager._waiting_for = lambda job: ""    # its own server, signed in, drive there
    manager.started = started
    return manager


def make_job(manager, name, phase=Phase.QUEUED, dest=DOWNLOADS, **attrs) -> Job:
    job = Job(name=name, remote_path=f"{ROOT}/{name}", is_dir="." not in name[-5:],
              destination=dest)
    job.set_server(manager.settings)
    job.phase = phase
    for k, v in attrs.items():
        setattr(job, k, v)
    manager.jobs.append(job)
    return job


def evening_jobs(manager) -> list[Job]:
    """One download running, five waiting, one paused, one done."""
    jobs = [
        make_job(manager, "Quiet.Harbor.The.Series.S01.1080p.VMEO.WEB-DL.AAC2.0.x264-NoGrp",
                 Phase.DOWNLOADING, MEDIA_TV, total_bytes=6_228_676_078,
                 done_bytes=2_412_000_000, speed=41_500_000, eta=92),
        make_job(manager, "Blue.Coast.2010.1080p.BluRay.DTS.x264.GRP-01.mkv",
                 total_bytes=16_400_000_000),
        make_job(manager, "Silver.Fields.2024.S01E01.2160p.WEB-DL.mkv", total_bytes=7_900_000_000),
        make_job(manager, "Glass.Meridian.2024.2160p.UHD.BluRay.x265-GRP-01.mkv",
                 total_bytes=31_000_000_000, done_bytes=4_200_000_000),
        make_job(manager, "Bramble 1080p [SUB]", dest=MEDIA_TV, total_bytes=3_300_000_000),
        make_job(manager, "Amber.Lane.S02E12.1080p.WEB.h264-NoGrp.mkv", total_bytes=3_100_000_000),
        make_job(manager, "Orchard Games 11-08-2024 Rowing Finals 720p50_EN_Sportcast.mp4",
                 Phase.PAUSED, MEDIA_TV, total_bytes=5_640_000_000, done_bytes=2_030_000_000),
        make_job(manager, "The Wanderers - Afterglow (2025) [WEB V0]", Phase.DONE,
                 total_bytes=64_000_000, done_bytes=64_000_000),
    ]
    manager.jobs_reset.emit()
    return jobs


def new_panel(manager) -> DownloadsPanel:
    panel = DownloadsPanel(manager)
    panel.opener = lambda path: True
    panel.folder_exists = lambda path: True
    return panel


# ---- 1. the words ----------------------------------------------------------------
print("words")
evening = at(18, 48)
check(next_at(23, 0, evening) == at(23, 0), "23:00 picked at 18:48 is tonight")
check(next_at(7, 30, at(22, 30)) == at(7, 30, days=1), "07:30 picked at 22:30 is tomorrow")
check(next_at(18, 48, evening) == at(18, 48, days=1), "the time it is now means tomorrow")
check(when_line(at(23, 0), evening) == "Tonight at 23:00 · in 4 h 12 min",
      f"tonight: {when_line(at(23, 0), evening)!r}")
check(when_line(at(7, 30, 1), at(22, 30)) == "Tomorrow at 07:30 · in 9 h",
      f"tomorrow: {when_line(at(7, 30, 1), at(22, 30))!r}")
check(when_line(at(14, 0), at(9, 35)) == "Today at 14:00 · in 4 h 25 min",
      f"today: {when_line(at(14, 0), at(9, 35))!r}")
check([in_words(s) for s in (20, 60, 25 * 60, 3600, 3600 + 59 * 60 + 40, -5)]
      == ["in less than a minute", "in 1 min", "in 25 min", "in 1 h", "in 2 h",
          "in less than a minute"], "in …: rounded as a person says it")
check(in_words(4 * 3600 + 12 * 60, short=True) == "in 4 h", "the header's short form: whole hours")
check(day_and_time(at(9, 0, 3), evening) == "On 1 Dec at 09:00", "further off: the date")
check(default_time(evening) == (23, 0) and default_time(at(22, 40)) == (0, 0)
      and default_time(evening, at(6, 15, 1)) == (6, 15),
      "the picker starts at 23:00, the hour after next late at night, or the time set")

# ---- 2. renders ----------------------------------------------------------------
for theme_name in ("dark", "light"):
    set_theme(theme_name)

    # The dialog: tonight, with something running.
    clock = Clock(evening)
    dialog = ScheduleDialog(waiting=5, running=1, what="download", clock=clock)
    shot(dialog, f"schedule-dialog-tonight-{theme_name}", None)
    check(dialog.when_text() == "Tonight at 23:00 · in 4 h 12 min"
          and dialog.start_button.text() == "Start at 23:00"
          and dialog.subtitle.text() == "5 downloads are waiting. Pick when they should start."
          and dialog.note_text() == "FTPtus needs to be open then. Transfers that are "
                                    "already running carry on.",
          f"{theme_name}: the dialog says tonight, in how long, and what to expect")
    check(dialog.time_edit.hasFocus() or not dialog.isActiveWindow(),
          f"{theme_name}: the time picker has the keyboard")
    check(dialog.width() <= 640 and dialog.height() <= 330,
          f"{theme_name}: compact ({dialog.width()}×{dialog.height()})")
    dialog.close()

    # Tomorrow morning, nothing running (the note says only what matters).
    clock = Clock(at(22, 30))
    dialog = ScheduleDialog(waiting=1, clock=clock)
    dialog.set_time(7, 30)
    shot(dialog, f"schedule-dialog-tomorrow-{theme_name}", None)
    check(dialog.when_text() == "Tomorrow at 07:30 · in 9 h"
          and dialog.start_button.text() == "Start at 07:30"
          and dialog.subtitle.text() == "1 transfer is waiting. Pick when it should start."
          and dialog.note_text() == "FTPtus needs to be open then.",
          f"{theme_name}: tomorrow: {dialog.when_text()!r}")
    dialog.close()

    # Nothing waiting yet: the time is picked first.
    dialog = ScheduleDialog(clock=Clock(evening))
    shot(dialog, f"schedule-dialog-nothing-waiting-{theme_name}", None)
    check(dialog.subtitle.text() == "Pick when transfers should start. Anything you download "
                                    "or upload before then waits until that time."
          and dialog.height() <= 330,
          f"{theme_name}: nothing waiting: says what happens to what is added")
    dialog.close()

    # The panel: "Start later…" beside Pause all while transfers wait.
    clock = Clock(evening)
    manager = new_manager(clock)
    panel = new_panel(manager)
    jobs = evening_jobs(manager)
    shot(panel, f"schedule-start-later-{theme_name}", (1300, 330))
    check(panel.later_button.isVisible() and panel.schedule_notice.isHidden(),
          f"{theme_name}: Start later… is offered while transfers wait")
    check(panel.later_button.x() < panel.pause_button.x()
          or panel.pause_button.isHidden(), f"{theme_name}: it sits before Pause all")
    shot(panel, f"schedule-start-later-narrow-{theme_name}", (900, 330))

    # A time set: the header says when; waiting rows say so too.
    panel.ask_time = lambda: next_at(23, 0, clock())
    panel.later_button.click()
    pump(0.05)
    shot(panel, f"schedule-set-{theme_name}", (1300, 330))
    shot(panel, f"schedule-set-narrow-{theme_name}", (900, 330))
    waiting = [j for j in jobs if j.phase is Phase.QUEUED]
    check(panel.schedule_text() == "Starts at 23:00 (in 4 h)"
          and panel.schedule_notice.isVisible() and panel.later_button.isHidden(),
          f"{theme_name}: the header says when ({panel.schedule_text()!r})")
    check(all(panel.status_text(j.id) == "Waiting · starts at 23:00" for j in waiting),
          f"{theme_name}: waiting rows: {panel.status_text(waiting[0].id)!r}")
    check(panel.status_text(jobs[0].id) == "Downloading"
          and panel.status_text(jobs[6].id).startswith("Paused"),
          f"{theme_name}: running and paused rows are left as they are")
    check(panel.status_line(waiting[0].id) == "Waiting · starts at 23:00",
          f"{theme_name}: Details says the same")
    notice = panel.schedule_notice
    check(notice.geometry().right() < panel.pause_button.geometry().left()
          or panel.pause_button.isHidden(), f"{theme_name}: the notice sits before Pause all")
    check(notice.message.shown_text() == "Starts at 23:00 (in 4 h) ·"
          and not any(b.is_compact() for b in panel._header_buttons()),
          f"{theme_name}: 900 px: the notice is whole ({notice.message.shown_text()!r}), "
          "every button has its words")
    panel.resize(1300, 330)
    panel.activateWindow()
    pump(0.05)
    notice.change_button.clearFocus()        # it may have had it since the window opened
    notice.change_button.setFocus(Qt.TabFocusReason)
    shot(panel, f"schedule-set-focus-{theme_name}", (1300, 330))
    check(notice.change_button.hasFocus(), f"{theme_name}: the keyboard reaches Change…")

    # Tomorrow morning.
    manager.schedule_start(next_at(7, 30, clock()))
    pump(0.05)
    check(panel.schedule_text() == "Starts tomorrow at 07:30 (in 12 h)"
          and panel.status_text(waiting[0].id) == "Waiting · starts tomorrow at 07:30",
          f"{theme_name}: tomorrow: {panel.schedule_text()!r} / "
          f"{panel.status_text(waiting[0].id)!r}")
    shot(panel, f"schedule-set-tomorrow-narrow-{theme_name}", (900, 330))
    panel.close()

# ---- 2b. an empty list: the time is picked before anything is added -------------
print("empty list")
for theme_name in ("dark", "light"):
    set_theme(theme_name)
    clock = Clock(evening)
    manager = new_manager(clock)
    panel = new_panel(manager)
    shot(panel, f"schedule-empty-{theme_name}", (1300, 120))
    check(panel.is_empty_state() and panel.later_button.isVisible()
          and panel.schedule_notice.isHidden(),
          f"{theme_name}: an empty list offers Start later…")
    shot(panel, f"schedule-empty-narrow-{theme_name}", (900, 120))
    check(not panel.later_button.is_compact(), f"{theme_name}: 900 px: with its words")
    panel.ask_time = lambda: next_at(23, 0, clock())
    panel.later_button.click()
    pump(0.05)
    shot(panel, f"schedule-empty-set-{theme_name}", (1300, 120))
    shot(panel, f"schedule-empty-set-narrow-{theme_name}", (900, 120))
    check(panel.is_empty_state() and panel.schedule_notice.isVisible()
          and panel.later_button.isHidden()
          and panel.schedule_text() == "Starts at 23:00 (in 4 h)",
          f"{theme_name}: an empty list with a time set says when ({panel.schedule_text()!r})")
    # Added afterwards: it waits for the time, then starts.
    clock.t = at(19, 30)
    job = manager.add("Paper.Lanterns.2023.1080p.mkv", f"{ROOT}/Paper.Lanterns.2023.1080p.mkv",
                      False, DOWNLOADS, total_bytes=9_800_000_000)
    manager._start_due()
    pump(0.05)
    check(manager.started == [] and panel.status_text(job.id) == "Waiting · starts at 23:00",
          f"{theme_name}: added later, it waits: {panel.status_text(job.id)!r}")
    shot(panel, f"schedule-empty-then-added-{theme_name}", (1300, 160))
    clock.t = at(23, 0)
    manager._start_due()
    pump(0.05)
    check(manager.started == [job.id] and panel.schedule_notice.isHidden()
          and panel.later_button.isVisible(),
          f"{theme_name}: at 23:00 it starts; Start later… is offered again")
    panel.close()

# ---- 3. behaviour ----------------------------------------------------------------
print("behaviour")
set_theme("dark")
clock = Clock(evening)
manager = new_manager(clock)
panel = new_panel(manager)
jobs = evening_jobs(manager)
panel.resize(1300, 330)
panel.show()
pump(0.1)

# Cancel in the dialog changes nothing.
panel.ask_time = lambda: None
panel.later_button.click()
check(manager.start_at is None and panel.later_button.isVisible(), "Cancel: nothing is set")

# Set 23:00; the header follows the clock.
panel.ask_time = lambda: next_at(23, 0, clock())
panel.later_button.click()
check(manager.start_at == at(23, 0) and manager.settings.scheduled_start == at(23, 0),
      "Start at 23:00: the manager has it (and the settings)")
clock.t = at(22, 25)
panel._schedule_timer.timeout.emit()
check(panel.schedule_text() == "Starts at 23:00 (in 35 min)",
      f"the header follows the clock ({panel.schedule_text()!r})")
check(panel._schedule_timer.isActive(), "it keeps following it while a time is set")

# Change…: the dialog is asked again, and the new time replaces the old.
asked = []
panel.ask_time = lambda: (asked.append(1), next_at(23, 30, clock()))[1]
QTest.mouseClick(panel.schedule_notice.change_button, Qt.LeftButton)
check(asked == [1] and manager.start_at == at(23, 30)
      and panel.schedule_text() == "Starts at 23:30 (in 1 h)",
      f"Change…: a new time ({panel.schedule_text()!r})")

# The keyboard: Space on Start later…, Enter on the links.
manager.schedule_start(None)
pump(0.05)
check(manager.start_at is None and panel.later_button.isVisible(), "cleared: Start later… is back")
panel.ask_time = lambda: next_at(23, 0, clock())
panel.later_button.setFocus(Qt.TabFocusReason)
QTest.keyClick(panel.later_button, Qt.Key_Space)
pump(0.05)
check(manager.start_at == at(23, 0) and panel.schedule_notice.change_button.hasFocus(),
      "Space on Start later…: set, and the keyboard moves to the notice's Change…")
QTest.keyClick(panel.schedule_notice.change_button, Qt.Key_Tab, Qt.ShiftModifier)
check(panel.schedule_notice.start_button.hasFocus(), "Shift+Tab: Start now")

# Start now: cleared; waiting transfers start at the next tick.
QTest.keyClick(panel.schedule_notice.start_button, Qt.Key_Return)
pump(0.3)                                  # a link's Enter is an animated click
check(manager.start_at is None and manager.settings.scheduled_start == 0.0
      and panel.schedule_notice.isHidden() and panel.view.hasFocus(),
      "Start now: cleared, the notice goes, the keyboard goes to the list")
check(all(not j.waiting_reason for j in jobs if j.phase is Phase.QUEUED),
      "the rows stop saying 'starts at'")
manager.settings.concurrent_jobs = 2
manager._start_due()
check(len(manager.started) == 1, f"the next tick starts one more (limit 2): {len(manager.started)}")

# The time comes: cleared, the notice goes, the rows are worded as usual.
manager.settings.concurrent_jobs = 3
manager.started.clear()
manager.schedule_start(at(23, 0))
reached = []
manager.schedule_reached.connect(reached.append)
clock.t = at(22, 59) + 30
manager._start_due()
check(manager.started == [] and panel.schedule_text() == "Starts at 23:00 (in less than a minute)",
      "half a minute before: nothing starts")
clock.t = at(23, 0)
manager._start_due()
pump(0.05)
check(manager.start_at is None and panel.schedule_notice.isHidden() and len(manager.started) == 1
      and reached == [4], f"23:00: cleared, one more starts (limit 3), reached {reached}")
queued = [j for j in jobs if j.phase is Phase.QUEUED]
check(all(panel.status_text(j.id).startswith("Waiting · ") and "starts" not in panel.status_text(j.id)
          for j in queued), f"the rest wait in line: {panel.status_text(queued[0].id)!r}")

# Enter and Esc in the dialog.
dialog = ScheduleDialog(waiting=2, clock=Clock(evening))
dialog.show()
pump(0.05)
dialog.time_edit.setFocus(Qt.TabFocusReason)
QTest.keyClicks(dialog.time_edit, "2130")
check(dialog.time_text() == "21:30" and dialog.when_text() == "Tonight at 21:30 · in 2 h 42 min",
      f"typing 2130 picks 21:30 ({dialog.time_text()}, {dialog.when_text()!r})")
QTest.keyClick(dialog.time_edit, Qt.Key_Return)
pump(0.05)
check(dialog.result() == QDialog.Accepted and dialog.chosen() == at(21, 30),
      "Enter in the picker: Start at 21:30")
dialog = ScheduleDialog(waiting=2, clock=Clock(evening))
dialog.show()
pump(0.05)
QTest.keyClick(dialog, Qt.Key_Escape)
pump(0.05)
check(dialog.result() == QDialog.Rejected, "Esc: Cancel")
dialog = ScheduleDialog(current=at(6, 15, 1), clock=Clock(evening))
check(dialog.time_edit.time() == QTime(6, 15)
      and dialog.subtitle.text() == "Pick when transfers should start. Anything you download "
                                    "or upload before then waits until that time.",
      "Change… starts from the time set; with nothing waiting it says what happens")
dialog.time_edit.stepBy(-1)
check(dialog.time_edit.time() == QTime(5, 15), "the arrows change the hours")
dialog.close()

# "Start later…" is there whenever no time is set: everything running or
# finished, nothing waiting, still offers it.
for job in jobs:
    if job.phase in (Phase.QUEUED, Phase.PAUSED):
        job.phase, job.waiting_reason = Phase.DONE, ""
        manager.job_changed.emit(job.id)
pump(0.05)
check(panel.later_button.isVisible() and panel.schedule_notice.isHidden(),
      "nothing waiting (running and finished only): Start later… is still offered")
panel.close()

# ---- 4. theme switch with a time set ----------------------------------------------
manager = new_manager(Clock(evening))
panel = new_panel(manager)
evening_jobs(manager)
manager.schedule_start(at(23, 0))
panel.resize(1300, 330)
panel.show()
pump(0.05)
set_theme("light")
pump(0.1)
shot(panel, "schedule-set-switched-light", (1300, 330))
check(panel.schedule_notice.isVisible(), "a live theme switch keeps the notice")
panel.close()

# ---- 5. a crowded header at 900 px --------------------------------------------------
# Every header button at once: short of room, buttons show just their icons
# (Start later… first), so the summary keeps what is under way and what
# couldn't finish, and the notice keeps the time.
print("crowded header")
for theme_name in ("dark", "light"):
    set_theme(theme_name)
    manager = new_manager(Clock(evening))
    panel = new_panel(manager)
    jobs = evening_jobs(manager)
    for name, phase, attrs in (
            ("Music", Phase.CANCELLED, dict(total_bytes=9_000_000_000, done_bytes=1_100_000_000)),
            ("notes.txt", Phase.FAILED, dict(total_bytes=1483, error="Login failed")),
            ("Orbit.Lines.2023.2160p.BluRay.x265.mkv", Phase.FAILED,
             dict(total_bytes=48_000_000_000, error="Login failed"))):
        make_job(manager, name, phase, **attrs)
    make_job(manager, "holiday.mkv", Phase.DOWNLOADING, dest="/srv/files",       # an upload
             direction="upload", local_source="/home/user/Videos/holiday.mkv",
             remote_path="/srv/files/holiday.mkv", total_bytes=1_200_000_000,
             done_bytes=480_000_000, speed=11_500_000, eta=92)
    manager.jobs_reset.emit()
    panel.resize(900, 330)
    panel.show()
    pump(0.1)
    later = panel.later_button
    shown = panel.summary.shown_text()
    check(later.isVisible() and later.is_compact() and later.toolTip().startswith("Start later…\n")
          and later.accessibleName() == "Start later…",
          f"{theme_name}: 900 px: Start later… is its clock, its words in the tooltip")
    check(shown.startswith("1 downloading · 1 uploading") and shown.endswith("2 couldn't finish"),
          f"{theme_name}: 900 px: the summary keeps what matters ({shown!r})")
    shot(panel, f"schedule-crowded-narrow-{theme_name}", (900, 330))
    manager.schedule_start(at(23, 0))
    pump(0.1)
    notice = panel.schedule_notice
    shown = panel.summary.shown_text()
    shot(panel, f"schedule-crowded-set-narrow-{theme_name}", (900, 330))
    check(notice.message.shown_text() == "Starts at 23:00 ·"
          and notice.toolTip().startswith("Starts at 23:00 (in 4 h). "),
          f"{theme_name}: 900 px: the notice keeps the time, '(in 4 h)' goes first "
          f"({notice.message.shown_text()!r})")
    check(shown == "1 downloading · 1 uploading · 2 couldn't finish",
          f"{theme_name}: 900 px, a time set: the summary keeps what matters ({shown!r})")
    panel.resize(1400, 330)
    pump(0.1)
    check(not any(b.is_compact() for b in panel._header_buttons())
          and notice.message.text() == "Starts at 23:00 (in 4 h) ·",
          f"{theme_name}: wide again: everything has its words back")
    panel.close()

pump(0.1)
for path in shots:
    print(path)
print(f"\n{len(shots)} screenshots")
for msg in qt_messages:
    problems.append(f"Qt: {msg}")
for err in py_errors:
    problems.append(f"Python: {err}")
print("problems: " + ("none" if not problems else f"{len(problems)}"))
for p in problems:
    print("  -", p)
sys.exit(1 if problems else 0)
