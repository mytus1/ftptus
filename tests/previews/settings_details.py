"""Preview + checks: Settings, Download / Upload details and About, in both themes.

    python tests/previews/settings_details.py

Renders every state to the harness OUT dir and checks that Settings.apply_to
round-trips every field, that Restore defaults works, and that the details
dialog says exactly what the transfers list says (downloads and uploads),
shows From and To, refreshes itself while open, and carries the row's main
action ("Show on the server" for a finished upload).  Nothing touches the
network or real drives: install_fakes() runs first, logs are written inside
the sandbox, an upload is never measured on a real disk, and "Open folder" /
"Enter password" / "Show on the server" are spies.
"""
import os
import sys
import time
import warnings
from pathlib import Path

warnings.simplefilter("default")       # surface any warnings we cause

import _harness  # noqa: E402
from _harness import (  # noqa: E402
    DOWNLOADS, HOME, HOST, MEDIA, MEDIA_TV, STORAGE, USER, install_fakes, make_app, pump,
    set_theme, snap,
)

install_fakes()
app = make_app("dark")

from PySide6.QtCore import Qt, QtMsgType, qInstallMessageHandler  # noqa: E402
from PySide6.QtWidgets import QAbstractButton, QDialog  # noqa: E402

from ftptus.config import Settings  # noqa: E402
from ftptus.jobs import UPLOAD_TAKEN, Job, JobManager, Phase  # noqa: E402
from ftptus.ui import downloads_panel as dp  # noqa: E402
from ftptus.ui.details_dialog import (  # noqa: E402
    LOG_LINES, SIGN_IN_ADVICE, AboutDialog, DetailsDialog, read_log_tail, server_path,
)
from ftptus.ui.downloads_panel import DownloadsPanel, status_text  # noqa: E402
from ftptus.ui import settings_dialog  # noqa: E402
from ftptus.ui.settings_dialog import SettingsDialog  # noqa: E402
from ftptus.ui.theme import colors, contrast  # noqa: E402
from ftptus.ui.widgets import plain_tooltip  # noqa: E402

EDITED_FIELDS = getattr(settings_dialog, "EDITED_FIELDS",
                        ("notifications", "concurrent_jobs", "segments", "parallel_files",
                         "staging_dir", "verbose_logging"))
SANDBOX = Path(os.environ["FTPTUS_HOME"])
LOGS = SANDBOX / "preview-logs"          # not cache/logs: the app moves old logs from there
LOGS.mkdir(parents=True, exist_ok=True)
STAGING = str(HOME / ".cache/ftptus/staging")
ROOT = _harness.ROOT
DL = DOWNLOADS

# A RAM-backed folder for the tmpfs warning (fake: nothing real is queried).
_harness.FAKE_DRIVES["/dev/shm"] = ("shm", "tmpfs", 7_800_000_000, "/dev/shm")

failures: list[str] = []
qt_messages: list[str] = []
py_errors: list[str] = []


def on_qt(kind, ctx, msg):
    # The offscreen platform describing itself when a popup opens, and KDE's
    # window-system helper finding no plugin for it, are not problems.
    if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg) \
            and not msg.startswith("This plugin does not support") \
            and ctx.category != "kf.windowsystem":
        qt_messages.append(msg)


qInstallMessageHandler(on_qt)
_hook = sys.excepthook


def on_error(kind, value, tb):
    py_errors.append(f"{kind.__name__}: {value}")
    _hook(kind, value, tb)


sys.excepthook = on_error


def check(cond: bool, what: str) -> None:
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures.append(what)


# ---- sample logs (inside the sandbox) ---------------------------------------
SCRIPT = """set sftp:max-packets-in-flight 64
set sftp:connect-program "ssh -a -x -o Compression=no -c aes128-gcm@openssh.com"
set net:connection-limit 0
set pget:default-n 16
set mirror:use-pget-n 16
open -u "{user},hunter2" -p 22 sftp://{host}
""".format(user=USER, host=HOST)


def write_log(job: Job, body: str, append: bool = False) -> None:
    path = LOGS / f"{job.id}.log"
    with open(path, "a" if append else "w", encoding="utf-8") as fh:
        fh.write(body)
    job.log_path = str(path)


def downloading_log(job: Job) -> str:
    head = f"\n=== 2026-11-26 14:02:11 starting {job.name} ===\n{SCRIPT}"
    head += f'mirror -c --parallel=2 --use-pget-n=16 "{job.remote_path}" "/staging/{job.id}/"\n'
    rows = []
    for i in range(1, 801):          # longer than LOG_LINES, to test the tail
        ep = (i % 10) + 1
        rows.append(f"Transferring file `Quiet.Harbor.The.Series.S01E{ep:02d}.1080p.VMEO.WEB-DL"
                    f".AAC2.0.x264-NoGrp.mkv' ({i})")
    return head + "\n".join(rows) + "\n"


def failed_log(job: Job) -> str:
    return (f"\n=== 2026-11-26 13:40:52 starting {job.name} ===\n{SCRIPT}"
            f'pget -c -n 16 "{job.remote_path}" -o "{MEDIA_TV}/"\n'
            "mirror: Fatal error: max-retries exceeded\n"
            "pget: Login failed: Permission denied (publickey,password).\n"
            "lftp: Login failed: Permission denied\n")


# ---- jobs --------------------------------------------------------------------
_manager_settings = Settings()
_manager_settings.remote_root = ROOT       # the start folder: the harness ROOT
manager = JobManager(_manager_settings)


def _measured_at_once(job):
    """Resume / Try again on an upload measures it on this computer first:
    here it is "measured" at once, without looking at any disk."""
    job.phase, job.waiting_reason = Phase.QUEUED, ""
    manager.job_changed.emit(job.id)


manager._measure_upload = _measured_at_once
jobs = {j.phase: j for j in _harness.fake_jobs(manager)}
now = time.time()
for j in jobs.values():
    j.created_at = now - 3600
    j.staging_root = STAGING if j.use_staging else ""
write_log(jobs[Phase.DOWNLOADING], downloading_log(jobs[Phase.DOWNLOADING]))
write_log(jobs[Phase.MOVING], downloading_log(jobs[Phase.MOVING])[:1600])
write_log(jobs[Phase.DONE], f"=== starting {jobs[Phase.DONE].name} ===\n{SCRIPT}"
          "Total: 1 directory, 12 files, 0 symlinks\nNew: 12 files, 0 symlinks\n"
          "64000000 bytes transferred in 3 seconds (20.3 MiB/s)\n")
write_log(jobs[Phase.FAILED], failed_log(jobs[Phase.FAILED]))
jobs[Phase.FAILED].use_staging = True
jobs[Phase.FAILED].staging_root = STAGING
jobs[Phase.QUEUED].log_path = ""                       # never started: no log
jobs[Phase.PAUSED].log_path = str(LOGS / "missing.log")  # log was deleted
# One that lives in a sub-folder of the start folder.
jobs[Phase.DOWNLOADING].remote_path = f"{ROOT}/TV Shows/{jobs[Phase.DOWNLOADING].name}"

# Uploads: from a folder on this computer into a folder on the server.
SERVER = "/srv/files"
LOCAL = str(HOME / "Videos")


def _upload(name, phase, folder=SERVER, **attrs) -> Job:
    job = Job(name=name, remote_path=f"{folder}/{name}", is_dir="." not in name[-5:],
              destination=folder, direction="upload", local_source=f"{LOCAL}/{name}")
    job.phase, job.created_at = phase, now - 600
    for k, v in attrs.items():
        setattr(job, k, v)
    manager.jobs.append(job)
    return job


uploads = {
    Phase.DOWNLOADING: _upload("holiday.mkv", Phase.DOWNLOADING, total_bytes=1_200_000_000,
                               done_bytes=480_000_000, speed=11_500_000, eta=92, connections=4),
    Phase.PAUSED: _upload("Recipes", Phase.PAUSED, total_bytes=2_000_000_000,
                          done_bytes=500_000_000),
    Phase.FAILED: _upload("minutes-2026.odt", Phase.FAILED, total_bytes=48_000,
                          error=UPLOAD_TAKEN),
    Phase.DONE: _upload("Wedding Album", Phase.DONE, folder=f"{SERVER}/Photos and more/2026",
                        total_bytes=3_400_000_000, done_bytes=3_400_000_000),
}
write_log(uploads[Phase.DOWNLOADING],
          f"=== starting {uploads[Phase.DOWNLOADING].name} ===\n{SCRIPT}"
          f'put -c "{uploads[Phase.DOWNLOADING].local_source}" -o '
          f'"{uploads[Phase.DOWNLOADING].remote_path}"\n')


def spy_on(mgr) -> list:
    calls = []
    for name in ("pause", "enqueue_again"):
        original = getattr(mgr, name)

        def spy(*args, _name=name, _original=original):
            calls.append((_name, *args))
            return _original(*args)
        setattr(mgr, name, spy)
    return calls


# ---- checks -------------------------------------------------------------------
def tab_chain(dialog) -> list[str]:
    """Names of the controls Tab visits, in order (dialog shown offscreen)."""
    dialog.show()
    pump(0.05)
    names, w = [], dialog.nextInFocusChain()
    while w is not dialog and len(names) < 100:
        if (w.isVisible() and w.isEnabled() and w.focusProxy() is None
                and w.focusPolicy() & Qt.TabFocus):
            name = w.accessibleName() or getattr(w, "text", lambda: "")()
            names.append(name.replace("&", ""))
        w = w.nextInFocusChain()
    dialog.hide()
    return names


def in_order(seq: list[str], wanted: list[str]) -> bool:
    """`wanted` appear in `seq` in this order (other controls may sit between)."""
    it = iter(seq)
    return all(any(x == w for x in it) for w in wanted)


def button_texts(dialog) -> list[str]:
    return [b.text().replace("&", "") for b in dialog.findChildren(QAbstractButton)
            if b.isVisibleTo(dialog) and b.text()]


def fact(dialog, title):
    for f, (main, _cap) in zip(dialog._facts, dialog._fact_widgets):
        if f.title == title:
            return f, main
    return None, None


def check_settings() -> None:
    # settings round trip: every field, both directions
    src = _harness.fake_settings()
    src.notifications, src.concurrent_jobs, src.segments = False, 3, 32
    src.parallel_files, src.verbose_logging = 5, True
    src.staging_dir = f"{STORAGE}/.ftptus-staging"
    dlg = SettingsDialog(src)
    out = Settings()
    out.host = "untouched"
    dlg.apply_to(out)
    for name in EDITED_FIELDS:
        check(getattr(out, name) == getattr(src, name), f"apply_to round-trips {name}")
    check(out.host == "untouched", "apply_to leaves other fields alone")

    odd = Settings()
    odd.concurrent_jobs, odd.staging_dir = 6, "/srv/somewhere/else"
    dlg2 = SettingsDialog(odd)
    back = Settings()
    dlg2.apply_to(back)
    check(back.concurrent_jobs == 6, "unusual concurrent_jobs (6) is kept")
    check(back.staging_dir == "/srv/somewhere/else", "custom staging folder is kept")
    dlg2.deleteLater()

    order = tab_chain(dlg)
    check(in_order(order, ["Transfers at the same time", "Connections per file",
                           "Files at once inside a folder", "Preparation folder", "Browse…",
                           "Restore defaults", "Cancel", "Save"]),
          f"settings tab order: {order}")
    dlg.restore_defaults()
    restored = _harness.fake_settings()
    restored.notifications, restored.segments = False, 40
    dlg.apply_to(restored)
    defaults = Settings()
    for name in EDITED_FIELDS:
        if name in ("host", "user", "port"):
            continue
        check(getattr(restored, name) == getattr(defaults, name), f"restore defaults resets {name}")
    check(restored.host == HOST, "restore defaults keeps connection")
    dlg.deleteLater()


def check_settings_wording() -> None:
    """One queue for downloads and uploads: Settings says "transfers" where a
    setting covers both, and names downloads where it covers only them."""
    from PySide6.QtWidgets import QLabel
    dlg = SettingsDialog(_harness.fake_settings())
    # What each option does is its tooltip, and what a screen reader says.
    words = " | ".join(f"{w.text()} | {w.toolTip()}" for w in dlg.findChildren(QLabel))
    words += " | " + " | ".join(w.accessibleDescription() for w in (
        dlg.concurrent, dlg.notifications, dlg.segments, dlg.parallel, dlg.verbose))
    words += " | " + dlg.notifications.text() + " | " + " | ".join(
        dlg.concurrent.itemText(i) for i in range(dlg.concurrent.count()))
    for want in ("&Transfers at the same time", "Downloads and uploads together",
                 "&Notify me when a transfer finishes", "For downloads and uploads",
                 "fastest for each transfer", "For downloads: each file is fetched",
                 "Uploads send each file on one connection",
                 "download or upload a folder", "each transfer's technical log"):
        check(want in words, f"settings say {want!r}")
    for gone in ("Downloads at the same time", "when a download finishes",
                 "if a download couldn't finish", "fastest for each download",
                 "When you download a folder", "each download's technical log"):
        check(gone not in words, f"settings no longer say {gone!r}")
    blank = Settings()
    blank.host = blank.user = ""
    dlg.set_connection(blank)
    check(dlg.connection_caption.text() == "Add the server details to start transferring files.",
          f"no server yet: {dlg.connection_caption.text()!r}")
    dlg.deleteLater()


def check_wording() -> None:
    """Details says exactly what the card says, for every state."""
    expect = {
        Phase.DOWNLOADING: "Downloading · 2.4 of 6.2 GB · 41.5 MB/s · about 2 min left",
        Phase.MOVING: "Moving to Media · 43%",
        Phase.SIZING: "Getting ready…",
        Phase.QUEUED: "Waiting · next in line",
        Phase.DONE: "Downloaded · 64.0 MB",
        Phase.PAUSED: "Paused · 2.0 of 5.6 GB downloaded",
        Phase.CANCELLED: "Paused · 1.1 of 9.0 GB downloaded",
        Phase.FAILED: "Couldn't download · the server didn't accept the login",
    }
    panel = DownloadsPanel(manager)
    for phase, want in expect.items():
        job = jobs[phase]
        d = DetailsDialog(job, manager=manager)
        check(d.status_text() == want, f"details {phase.name}: {d.status_text()!r}")
        check(panel.status_line(job.id) == d.status_text()
              and d.status_text().startswith(panel.state_for(job.id).card.lead),
              f"details and the downloads list agree for {phase.name}")
        check(status_text(job, manager) == want, f"status_text {phase.name}")
        d.deleteLater()
    panel.deleteLater()

    queued = jobs[Phase.QUEUED]
    queued.waiting_reason = "Waiting for Media to be plugged in"
    d = DetailsDialog(queued, manager=manager)
    check(d.status_text() == "Waiting for Media to be plugged in", "details shows waiting_reason")
    d.deleteLater()
    queued.waiting_reason = ""
    check(not hasattr(sys.modules["ftptus.ui.details_dialog"], "status_line"),
          "no second wording helper left in details_dialog")


def check_details() -> None:
    # facts: "How", "From" (the real path on the server) and "To"
    d = DetailsDialog(jobs[Phase.DOWNLOADING], manager=manager)
    check(d.windowTitle() == "Download details", f"title {d.windowTitle()!r}")
    f, main = fact(d, "How")
    check(f is not None and f.value == "On this computer first, then moved to Media",
          f"How: {f.value if f else None!r}")
    f, main = fact(d, "From")
    check(f.value == jobs[Phase.DOWNLOADING].remote_path and f.caption == "On the server",
          f"From: the real path on the server: {f.value!r} ({f.caption!r})")
    check(main.toolTip() == plain_tooltip(jobs[Phase.DOWNLOADING].remote_path),
          "full server path in the tooltip (as plain text)")
    f, main = fact(d, "To")
    full = f"{MEDIA_TV}/{jobs[Phase.DOWNLOADING].local_name}"
    check(f.value == full and f.caption == "On Media" and main.toolTip() == plain_tooltip(full),
          f"To: the full path it is saved as: {f.value!r} ({f.caption!r})")
    check([x.title for x in d._facts][:3] == ["From", "To", "How"], "From, To, How first")
    check(fact(d, "Prepared in")[0] is None and fact(d, "On the server")[0] is None
          and fact(d, "Save to")[0] is None, "no 'Prepared in' / 'On the server' / 'Save to' rows")
    check(fact(d, "Downloaded")[0] is not None, "Downloaded row")
    check("Refresh" not in button_texts(d), "no Refresh button")
    d.deleteLater()
    d = DetailsDialog(jobs[Phase.DOWNLOADING])
    check(fact(d, "From")[0].value == jobs[Phase.DOWNLOADING].remote_path,
          "no manager: the same real path")
    d.deleteLater()
    check(server_path("/a/b/c") == "/a/b/c" and server_path("/data/x/") == "/data/x"
          and server_path("/data//x") == "/data/x" and server_path("") == "",
          "server_path edge cases")
    about = AboutDialog()
    check(about.license_label.text() == "MIT License"
          and not about.license_label.isHidden(), "About shows 'MIT License' under the version")
    about.deleteLater()

    # states
    d = DetailsDialog(jobs[Phase.QUEUED], manager=manager)
    check(not d.no_log.isHidden() and d.log_view.isHidden() and d.log_actions.isHidden(),
          "details: no log handled")
    check(not d.problem.isVisibleTo(d), "details: no problem note when not failed")
    d.deleteLater()
    d = DetailsDialog(jobs[Phase.DONE])
    check(d.bar.tone() == "success" and d.bar.value() == 1.0, "details: done bar full success")
    d.deleteLater()

    # footer action per state, with a manager and spies
    signed: list[str] = []
    calls = spy_on(manager)
    want = {Phase.DOWNLOADING: "Pause", Phase.SIZING: "Pause", Phase.QUEUED: "Pause",
            Phase.MOVING: None, Phase.DONE: "Open folder", Phase.PAUSED: "Resume",
            Phase.CANCELLED: "Resume", Phase.FAILED: "Enter password"}
    for phase, text in want.items():
        d = DetailsDialog(jobs[phase], manager=manager, on_sign_in=lambda: signed.append("x"))
        shown = d.action_button.text() if d.action_button.isVisibleTo(d) else None
        check(shown == text, f"footer action {phase.name}: {shown!r}")
        d.deleteLater()
    d = DetailsDialog(jobs[Phase.FAILED], manager=manager)
    check(d.action_button.text() == "Try again", "login failure without on_sign_in: Try again")
    d.deleteLater()
    d = DetailsDialog(jobs[Phase.DOWNLOADING])
    check(not d.action_button.isVisibleTo(d), "no manager: no Pause")
    d.deleteLater()
    d = DetailsDialog(jobs[Phase.DONE])
    check(d.action_button.text() == "Open folder", "no manager: Open folder still works")
    d.deleteLater()

    # Pause → Resume round trip from Details
    pure = jobs[Phase.DOWNLOADING]
    saved = (pure.phase, pure.speed, pure.eta, pure.connections)
    d = DetailsDialog(pure, manager=manager)
    d.action_button.click()
    check(calls[-1] == ("pause", pure.id), "Details Pause → manager.pause")
    check(d.status_text() == "Paused · 2.4 of 6.2 GB downloaded" and d.action_button.text() == "Resume",
          f"…and Details follows at once ({d.status_text()!r})")
    d.action_button.click()
    check(calls[-1] == ("enqueue_again", pure.id), "Details Resume → manager.enqueue_again")
    check(d.status_text().startswith("Waiting") and d.action_button.text() == "Pause",
          f"waiting now, Pause offered ({d.status_text()!r})")
    d.deleteLater()
    pure.phase, pure.speed, pure.eta, pure.connections = saved

    # Open folder → the opener (spy), never a real file manager
    opened: list[str] = []
    done = jobs[Phase.DONE]
    d = DetailsDialog(done, manager=manager)
    d.opener = lambda path: opened.append(path) or True
    d.folder_exists = lambda path: True
    d.action_button.click()
    check(opened == [str(done.final_payload.parent)], f"Open folder → opener {opened}")
    d.deleteLater()

    # Enter password → on_sign_in, then Try again
    failed = jobs[Phase.FAILED]
    login_error = failed.error
    signed.clear()
    d = DetailsDialog(failed, manager=manager, on_sign_in=lambda: signed.append("asked"))
    check(d.problem.text.text() == SIGN_IN_ADVICE, f"advice names the button ({d.problem.text.text()!r})")
    d.technical.set_expanded(True)
    order = tab_chain(d)
    check(order == ["Technical log", "Technical log", "Copy log", "Open log file", "Enter password",
                    "Close"], f"details tab order: {order}")
    check(not d.log_view.isHidden() and d.no_log.isHidden() and not d.log_actions.isHidden(),
          "details: a log shows, without the 'No log yet' line")
    d.action_button.click()
    check(signed == ["asked"], "Enter password → on_sign_in()")
    check(d.action_button.text() == "Try again", "…then the button offers Try again")
    n = len(calls)
    d.action_button.click()
    check(calls[n:] == [("enqueue_again", failed.id)], "Try again → manager.enqueue_again")
    d.deleteLater()
    failed.phase, failed.error = Phase.FAILED, login_error      # as it was before Try again
    d = DetailsDialog(failed, manager=manager, on_sign_in=lambda: False)
    d.action_button.click()
    check(d.action_button.text() == "Enter password", "on_sign_in returning False keeps Enter password")
    check(d.problem.isVisibleTo(d) and d.bar.tone() == "danger", "failed: problem note, danger bar")
    d.deleteLater()
    # another server's transfer: never "Enter password" (that asks for the one in use)
    where = ["saved"]
    d = DetailsDialog(failed, manager=manager, on_sign_in=lambda: signed.append("wrong"),
                      server_of=lambda _job: where[0], on_switch_server=lambda i: signed.append(i))
    signed.clear()
    check(d.action_button.text() == "Switch server" and "Press Switch server" in d.problem.text.text(),
          f"another saved server: Switch server ({d.problem.text.text()!r})")
    d.action_button.click()
    check(signed == [failed.id], "Switch server → on_switch_server(job id)")
    where[0] = "gone"
    d.refresh()
    check(d.action_button.text() == "Try again" and "no longer one of your servers"
          in d.problem.text.text(), f"a forgotten server: says so ({d.problem.text.text()!r})")
    d.deleteLater()
    other = Job(name="x.mkv", remote_path=f"{ROOT}/x.mkv", is_dir=False, destination=DL,
                phase=Phase.FAILED, error="lftp exited with status 1. Connection timed out")
    manager.jobs.append(other)
    d = DetailsDialog(other, manager=manager, on_sign_in=lambda: None)
    check(d.action_button.text() == "Try again" and d.status_text()
          == "Couldn't download · couldn't reach the server", "other failures: Try again")
    d.deleteLater()
    manager.jobs.remove(other)

    # Live: refreshes itself every second while open, and stops when closed.
    job = Job(name="Live.mkv", remote_path=f"{ROOT}/Live.mkv", is_dir=False,
              destination=DL, total_bytes=1_000_000_000)
    manager.jobs.append(job)
    d = DetailsDialog(job, manager=manager)
    d.show()
    pump(0.05)
    check(d.is_live(), "live while open")
    rows = d._grid.count()
    job.phase, job.done_bytes, job.speed, job.eta, job.connections = (
        Phase.DOWNLOADING, 250_000_000, 20_000_000, 40, 16)
    write_log(job, "=== starting Live.mkv ===\npget -c -n 16 ...\n")
    pump(1.3)
    check(d.status_text() == "Downloading · 250 MB of 1.0 GB · 20.0 MB/s · less than a minute left",
          f"refreshed by itself: {d.status_text()!r}")
    check(d._grid.count() == rows + 2, "the Connections row appeared, no leftovers")
    check(d.action_button.text() == "Pause", "footer followed (Pause)")
    widgets = [id(w) for w, _c in d._fact_widgets]
    job.done_bytes = 400_000_000
    pump(1.2)
    check(fact(d, "Downloaded")[0].value == "400 MB · 40%", "facts follow the download")
    check([id(w) for w, _c in d._fact_widgets] == widgets, "updated in place, not rebuilt")
    d.technical.set_expanded(True)
    pump(0.1)
    check(not d.log_view.isHidden() and "pget" in d.log_view.toPlainText(), "log read on opening")
    write_log(job, "Transferring file `Live.mkv'\n", append=True)
    pump(1.2)
    check("Transferring" in d.log_view.toPlainText(), "log follows while open")
    manager.remove(job.id)
    pump(1.2)
    check(not d.action_button.isVisibleTo(d), "removed from the list: no action offered")
    d.hide()
    check(not d.is_live(), "stops refreshing when closed")
    d.deleteLater()

    # the log tail
    tail = read_log_tail(jobs[Phase.DOWNLOADING].log_path)
    check(tail is not None and tail.count("\n") + 1 == LOG_LINES, "log tail is 500 lines")
    check(read_log_tail("") is None and read_log_tail(str(LOGS / "nope.log")) is None,
          "missing log reads as None")
    failed_tail = read_log_tail(jobs[Phase.FAILED].log_path) or ""
    check("hunter2" not in failed_tail and "password redacted" in failed_tail, "log password redacted")


def check_upload_details() -> None:
    """Upload details: its own title and words, From this computer To the
    server, and the list row's main action in the footer."""
    panel = DownloadsPanel(manager)
    want = {
        Phase.DOWNLOADING: ("Uploading · 480 MB of 1.2 GB · 11.5 MB/s · about 2 min left", "Pause"),
        Phase.PAUSED: ("Paused · 500 MB of 2.0 GB uploaded", "Resume"),
        Phase.FAILED: ("Couldn't upload · something with this name is already on the server",
                       "Try again"),
        Phase.DONE: ("Uploaded · 3.4 GB", None),    # nothing connected: no Show on the server
    }
    for phase, (line, action) in want.items():
        job = uploads[phase]
        d = DetailsDialog(job, manager=manager)
        shown = d.action_button.text() if d.action_button.isVisibleTo(d) else None
        check(d.windowTitle() == "Upload details" and d.status_text() == line
              and panel.status_line(job.id) == line, f"upload details {phase.name}: {d.status_text()!r}")
        check(shown == action, f"upload footer {phase.name}: {shown!r}")
        f_from, m_from = fact(d, "From")
        f_to, _m = fact(d, "To")
        check(f_from.value == job.local_source and f_from.caption == "On this computer"
              and m_from.toolTip() == plain_tooltip(job.local_source),
              f"upload From: {f_from.value!r} ({f_from.caption!r})")
        check(f_to.value == job.remote_path and f_to.caption == "On the server",
              f"upload To: {f_to.value!r} ({f_to.caption!r})")
        check(fact(d, "How")[0] is None and fact(d, "Uploaded")[0] is not None
              and fact(d, "Downloaded")[0] is None, f"upload {phase.name}: Uploaded, no How")
        d.deleteLater()
    panel.deleteLater()
    d = DetailsDialog(uploads[Phase.DOWNLOADING], manager=manager)
    check(fact(d, "Connections")[0].caption == "Separate links to the server sharing this upload"
          and d.reason_title.text() == "What the uploader reported", "upload words in the facts and log")
    check(d.action_button.toolTip() == "Pause this upload. You can carry on later.",
          f"footer tooltip names the upload ({d.action_button.toolTip()!r})")
    d.deleteLater()
    d = DetailsDialog(uploads[Phase.FAILED], manager=manager)
    check(d.problem.text.text().startswith("It appeared there after you started"),
          f"failed upload: advice from friendly_job_error ({d.problem.text.text()!r})")
    d.deleteLater()

    # A finished upload: "Show on the server" when the window listens for it.
    done = uploads[Phase.DONE]
    shown_paths: list[str] = []
    d = DetailsDialog(done, manager=manager, on_show_on_server=shown_paths.append)
    check(d.action_key() == "show", "on_show_on_server: the button is there from the start")
    d.deleteLater()
    d = DetailsDialog(done, manager=manager)
    d.show_on_server_requested.connect(shown_paths.append)     # connected after building it
    d.show()
    pump(0.05)
    check(d.action_button.isVisibleTo(d) and d.action_button.text() == "Show on the server"
          and d.action_key() == "show", "finished upload: Show on the server in the footer")
    d.action_button.click()
    check(shown_paths == [done.id] and not d.isVisible() and d.result() == QDialog.Accepted,
          f"…emits the job's id (as the Transfers list does) and closes ({shown_paths})")
    d.deleteLater()
    d = DetailsDialog(done)            # no manager either: still offered, it needs none
    d.show_on_server_requested.connect(shown_paths.append)
    d.refresh()
    check(d.action_key() == "show", "no manager: Show on the server still offered")
    d.deleteLater()

    # Pause → Resume from an upload's details.
    calls = spy_on(manager)
    running = uploads[Phase.DOWNLOADING]
    saved = (running.phase, running.speed, running.eta)
    d = DetailsDialog(running, manager=manager)
    d.action_button.click()
    check(calls[-1] == ("pause", running.id) and d.status_text() == "Paused · 480 MB of 1.2 GB uploaded",
          f"upload Pause → manager.pause ({d.status_text()!r})")
    d.action_button.click()
    check(calls[-1] == ("enqueue_again", running.id) and d.status_text().startswith("Waiting"),
          f"upload Resume → manager.enqueue_again ({d.status_text()!r})")
    d.deleteLater()
    running.phase, running.speed, running.eta = saved

    # A download saved under another name: the name it has here, the full
    # path both ways, and a note saying why.
    renamed = Job(name="Harbour.Lights.2024.mkv", remote_path=f"{ROOT}/Harbour.Lights.2024.mkv",
                  is_dir=False, destination=DL, local_name="Harbour.Lights.2024 (2).mkv",
                  total_bytes=4_100_000_000)
    manager.jobs.append(renamed)
    d = DetailsDialog(renamed, manager=manager)
    note = fact(d, "Note")[0]
    check(d.name.text() == "Harbour.Lights.2024 (2).mkv"
          and fact(d, "From")[0].value == f"{ROOT}/Harbour.Lights.2024.mkv"
          and fact(d, "To")[0].value == f"{DL}/Harbour.Lights.2024 (2).mkv"
          and fact(d, "To")[0].caption == "On this computer",
          f"renamed download: saved name, From and To in full ({d.name.text()!r}, "
          f"{fact(d, 'To')[0].value!r})")
    check(note is not None and note.value == "Saved as “Harbour.Lights.2024 (2).mkv”: the name "
          "“Harbour.Lights.2024.mkv” was already taken in that folder.",
          f"…with a note saying why ({note.value if note else None!r})")
    d.deleteLater()
    renamed.note = ("Saved as “Harbour.Lights.2024 (2).mkv”: something called "
                    "“Harbour.Lights.2024.mkv” was already in the folder.")
    d = DetailsDialog(renamed, manager=manager)
    check(fact(d, "Note")[0].value == renamed.note, "the job's own note, said once")
    d.deleteLater()
    manager.jobs.remove(renamed)

    # Untrusted names: control characters and direction overrides as �.
    odd = _upload("re\u202eport\nfinal.odt", Phase.QUEUED, total_bytes=10)
    d = DetailsDialog(odd, manager=manager)
    check(d.name.text() == "re�port�final.odt" and fact(d, "From")[0].value.endswith("re�port�final.odt")
          and fact(d, "To")[0].value.endswith("re�port�final.odt"),
          f"names and paths shown as plain text, overrides and line breaks as � ({d.name.text()!r})")
    d.deleteLater()
    manager.jobs.remove(odd)

    # Status colours read on the dialog's background, both themes.
    for theme_name in ("dark", "light"):
        set_theme(theme_name)
        d = DetailsDialog(uploads[Phase.FAILED], manager=manager)
        back = colors(d.palette()).window
        worst = min(contrast(d.status_colour(t), back)
                    for t in ("text", "muted", "success", "warning", "danger"))
        check(worst >= 4.5, f"{theme_name}: status colours in Details read at {worst:.1f}:1 or more")
        d.deleteLater()
    set_theme("dark")


# ---- renders --------------------------------------------------------------------
def render(theme_name: str) -> list[Path]:
    set_theme(theme_name)
    shots = []

    def take(widget, name):
        shots.append(snap(widget, f"{name}-{theme_name}"))
        widget.close()
        widget.deleteLater()

    s = _harness.fake_settings()
    s.staging_dir = STAGING
    take(SettingsDialog(s), "settings-basic")

    dlg = SettingsDialog(s)
    take(dlg, "settings-advanced")

    s_ntfs = _harness.fake_settings()
    s_ntfs.staging_dir = f"{MEDIA}/.staging"
    dlg = SettingsDialog(s_ntfs)
    take(dlg, "settings-ntfs-warning")

    s_ram = _harness.fake_settings()
    s_ram.staging_dir = "/dev/shm/ftptus-staging"
    dlg = SettingsDialog(s_ram)
    take(dlg, "settings-tmpfs-warning")

    s_custom = _harness.fake_settings()
    s_custom.segments, s_custom.concurrent_jobs = 40, 3
    s_custom.staging_dir = f"{STORAGE}/.ftptus-staging"
    dlg = SettingsDialog(s_custom)
    dlg.restore_defaults()
    take(dlg, "settings-restored")

    sign_in = lambda: None  # noqa: E731
    take(DetailsDialog(jobs[Phase.DOWNLOADING], manager=manager), "details-downloading")
    clock = [5000.0]
    dp._clock = lambda: clock[0]
    mover = jobs[Phase.MOVING]
    dp.forget_move(mover.id)
    for _ in range(4):                       # a few seconds of moving: time left is known
        dp.move_eta(mover)
        clock[0] += 1.0
        mover.move_done += 14_000_000
    take(DetailsDialog(mover, manager=manager), "details-moving")
    dp._clock = time.monotonic
    mover.move_done = 1_750_000_000
    take(DetailsDialog(jobs[Phase.DONE], manager=manager), "details-done")
    take(DetailsDialog(jobs[Phase.QUEUED], manager=manager), "details-waiting")
    d = DetailsDialog(jobs[Phase.FAILED], manager=manager, on_sign_in=sign_in)
    d.technical.set_expanded(True)
    take(d, "details-failed")
    d = DetailsDialog(jobs[Phase.PAUSED], manager=manager)
    d.technical.set_expanded(True)
    take(d, "details-nolog")
    d = DetailsDialog(jobs[Phase.DOWNLOADING], manager=manager)
    d.technical.set_expanded(True)
    take(d, "details-log")
    d = DetailsDialog(jobs[Phase.FAILED], manager=manager, on_sign_in=sign_in)
    d.setMinimumWidth(0)
    d.resize(560, 10)
    d.show()
    pump(0.05)
    settings_dialog.fit_to_contents(d, 560)
    take(d, "details-narrow")
    take(DetailsDialog(uploads[Phase.DOWNLOADING], manager=manager), "details-upload-running")
    d = DetailsDialog(uploads[Phase.FAILED], manager=manager)
    take(d, "details-upload-failed")
    renamed = Job(name="Harbour.Lights.2024.mkv", remote_path=f"{ROOT}/Harbour.Lights.2024.mkv",
                  is_dir=False, destination=DL, local_name="Harbour.Lights.2024 (2).mkv",
                  total_bytes=4_100_000_000, done_bytes=4_100_000_000, phase=Phase.DONE)
    take(DetailsDialog(renamed), "details-renamed")
    take(DetailsDialog(uploads[Phase.DONE], manager=manager, on_show_on_server=lambda job_id: None),
         "details-upload-done")
    take(AboutDialog(), "about")
    pump(0.1)
    return shots


if __name__ == "__main__":
    check_settings()
    check_settings_wording()
    check_wording()
    check_details()
    check_upload_details()
    for theme_name in ("dark", "light"):
        for path in render(theme_name):
            print(path)
    pump(0.2)
    check(not qt_messages, f"no Qt warnings ({qt_messages[:3]})")
    check(not py_errors, f"no Python errors ({py_errors[:3]})")
    if failures:
        print(f"\n{len(failures)} check(s) failed:\n  " + "\n  ".join(failures), file=sys.stderr)
        sys.exit(1)
    print("\nall checks passed")
