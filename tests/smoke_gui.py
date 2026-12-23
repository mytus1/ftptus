#!/usr/bin/env python3
"""End-to-end GUI smoke test on the real desktop (Wayland + the real KDE theme).

Offline: no server connection, no lftp.  The app's own files go to a sandbox
and every query about real drives, mounts or rclone is faked, so nothing of
the user's is read.  One window appears briefly.

Run with:  python3 tests/smoke_gui.py [screenshot-dir]
"""
from __future__ import annotations

import html
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tests" / "previews"))
import _harness  # noqa: E402  (sandbox + fakes + sample data)

from ftptus import APP_NAME  # noqa: E402

os.environ.pop("QT_QPA_PLATFORM", None)          # real desktop, not offscreen
# The harness swaps in a stand-in home and XDG folders for offscreen previews.
# This test checks the app on the real desktop theme, so put those back: KDE's
# theme plugin reads them.  The app's own files stay in the sandbox
# (FTPTUS_HOME), and every query about drives is still faked.
for _var, _value in _harness.ORIGINAL_ENV.items():
    if _value is None:
        os.environ.pop(_var, None)
    else:
        os.environ[_var] = _value
SANDBOX_DOWNLOADS = _harness.SANDBOX / "Downloads"
SANDBOX_DOWNLOADS.mkdir(parents=True, exist_ok=True)
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else _harness.OUT
OUT.mkdir(parents=True, exist_ok=True)

failures: list[str] = []
qt_warnings: list[str] = []
py_errors: list[str] = []


def desktop_entry_installed() -> bool:
    """Is the app's .desktop file where the desktop looks for it?"""
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    data_dirs = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    return any((Path(d) / "applications" / f"{APP_NAME}.desktop").is_file()
               for d in [data_home, *data_dirs] if d)


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  [{'ok  ' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    if not ok:
        failures.append(name)


def main() -> int:
    from PySide6.QtCore import QtMsgType, qInstallMessageHandler
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QApplication

    def on_qt(kind, _ctx, msg):
        if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
            qt_warnings.append(msg)
    qInstallMessageHandler(on_qt)
    sys.excepthook = lambda k, v, tb: py_errors.append(f"{k.__name__}: {v}")

    from ftptus.__main__ import make_application
    from ftptus.paths import ensure_dirs
    ensure_dirs()
    app = make_application(sys.argv)     # exactly as the real app starts
    _harness.install_fakes()

    from ftptus.ui.details_dialog import DetailsDialog
    from ftptus.ui.main_window import MainWindow
    from ftptus.ui.onboarding import SetupWizard
    from ftptus.ui.settings_dialog import SettingsDialog

    print(f"platform: {app.platformName()}  session: {os.environ.get('XDG_SESSION_TYPE')}")
    check("the app's theme is applied (cards, panels, buttons)",
          'role="card"' in app.styleSheet() and 'role="primary"' in app.styleSheet())
    if sys.platform == "darwin":
        check("runs on the native macOS platform", app.platformName() == "cocoa",
              app.platformName())
    else:
        check("runs on Wayland with no platform override", app.platformName() == "wayland",
              app.platformName())

    MainWindow._autoconnect = lambda self: None      # stay offline
    settings = _harness.fake_settings()
    # "This computer" lists a made-up computer in the sandbox, never the real one.
    computer = _harness.make_computer(_harness.SANDBOX / "computer")
    w = MainWindow(settings, local_backend=_harness.MappedLocalBackend(computer))
    w.manager._timer.stop()                          # never start a transfer
    w.show()
    _harness.pump(0.6)
    check("window is visible and mapped", w.isVisible() and bool(
        w.windowHandle() and w.windowHandle().isExposed()))

    # ---- header states ----
    check("two panes: This computer on the left, the server on the right",
          w.local_pane.isVisibleTo(w) and w.browser.isVisibleTo(w)
          and w.local_pane.mapTo(w, w.local_pane.rect().topLeft()).x()
          < w.browser.mapTo(w, w.browser.rect().topLeft()).x())
    _harness.pump(0.4)
    check("This computer lists its folder", w.local_pane.state() == "list"
          and len(w.local_pane.visible_entries()) > 3, w.local_pane.state())
    check("idle: says Not connected; Connect is offered once, in the server pane",
          w.header.pill.text() == "Not connected" and not w.header.action.isVisibleTo(w)
          and w.browser.state() == "offline", w.browser.state())
    w._on_connect_failed("other", "OSError: [Errno 111] Connection refused")
    _harness.pump(0.1)
    check("failure: pill says Couldn't connect", w.header.pill.text() == "Couldn't connect")
    check("failure: plain-language banner shown",
          w.banner.isVisibleTo(w)
          # A refused port: the port or the server program, not the internet.
          and "didn't accept the connection" in html.unescape(w.banner.text.text()),
          w.banner.text.text()[:80])
    check("failure: the browser describes it, with no button of its own",
          w.browser.state() == "offline-notice", w.browser.state())
    check("failure: only the banner offers actions (header button hidden)",
          not w.header.action.isVisibleTo(w))
    w.header.set_state("connecting", w._who())
    w.browser.show_connecting()
    _harness.pump(0.1)
    check("connecting: the browser shows a spinner, not 'Not connected'",
          w.browser.state() == "connecting", w.browser.state())
    w.header.set_state("connected", w._who())
    w.banner.hide()
    w._set_connected(True)
    check("connected: pill says Connected, no action button",
          w.header.pill.text() == "Connected" and not w.header.action.isVisibleTo(w))

    # ---- browser ----
    asked: list[tuple[str, bool]] = []
    w.browser.listing_requested.connect(lambda p, r: asked.append((p, r)))
    w.browser.set_root(_harness.ROOT)
    w.browser.open_folder(_harness.ROOT)
    w.browser.show_listing(_harness.fake_listing(_harness.ROOT))
    _harness.pump(0.2)
    check("opening the root asks for it once", len(asked) == 1, f"{asked}")
    check("root listing shows every entry", len(w.browser.visible_entries()) == 8,
          f"{len(w.browser.visible_entries())}")
    film = "Parakeets.2025.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv"
    check("ticking a file selects it", w.browser.check_entry(film)
          and [e.name for e in w.browser.selected_entries()] == [film])
    _harness.pump(0.1)
    check("download bar summarises the selection", "1 file" in w.download_bar.summary_text(),
          w.download_bar.summary_text())
    folder = "Music"
    sizes_failed: list[str] = []
    w.browser.folder_size_failed = (lambda real: (lambda p: (sizes_failed.append(p), real(p))))(
        w.browser.folder_size_failed)
    w.browser.check_entry(folder)
    _harness.pump(0.4)
    check("an unmeasurable folder is reported back to the browser",
          any(p.endswith("/Music") for p in sizes_failed), f"{sizes_failed}")
    w.browser.check_entry(folder, False)

    # ---- destination: the folder open in This computer ----
    picker = w.download_bar.picker
    w.local_pane.set_folder(_harness.MEDIA_TV)
    _harness.pump(0.4)
    check("downloads go to the folder open in This computer",
          picker.destination() == _harness.MEDIA_TV, picker.destination())
    check("NTFS drive explains staging in plain words", "Media" in picker.staging_message(),
          picker.staging_message())
    bar = w.download_bar
    check("…as an ⓘ beside Download, not a second line", bar.info_badge.isVisibleTo(w)
          and picker.staging_message() in html.unescape(bar.info_badge.toolTip())
          and not picker.isVisibleTo(w))
    from ftptus.ui.download_bar import control_height
    check("both action rows are one slim row, the same height",
          bar.height() == bar.sizeHint().height() <= control_height() + 12
          and bar.download_button.height() == control_height()
          and w.local_pane.action_bar.height() == bar.height(),
          f"{bar.height()} / {w.local_pane.action_bar.height()} px")
    picker.set_required_bytes(10 ** 13)
    _harness.pump(0.1)
    check("too big for the drive: Download disabled with a reason",
          not picker.fits() and not w.download_bar.download_button.isEnabled()
          and bool(w.download_bar.download_button.toolTip()), picker.problem())
    check("…and the reason shows in the row without hovering",
          bar.problem_text() == picker.problem() and bar.problem_chip.isVisibleTo(w)
          and bool(bar.problem_chip.text.text()), bar.problem_chip.text.text())
    picker.set_required_bytes(None)
    w.browser.clear_selection()
    # Real downloads need a real folder: the sandbox's, never the real ~/Downloads.
    w._destination = lambda: str(SANDBOX_DOWNLOADS)

    # ---- the same item twice is not downloaded twice ----
    w.backend._ready = True                     # pretend we're connected (no network)
    entry = next(e for e in w.browser.visible_entries() if e.name == film)
    before = len(w.manager.jobs)
    w._download([entry])
    w._download([entry])
    _harness.pump(0.1)
    check("downloading the same item twice adds it once",
          len(w.manager.jobs) == before + 1, f"{len(w.manager.jobs) - before} added")
    check("…and says it's already there", w.notice.isVisibleTo(w)
          and "Already in Transfers" in w.notice.text.text(), w.notice.text.text())
    w.backend._ready = False
    for job in list(w.manager.jobs):
        w.manager.remove(job.id)

    # ---- downloads ----
    jobs = _harness.fake_jobs(w.manager)
    _harness.pump(0.4)
    dl = w.downloads
    shown = dl.job_ids()
    check("every download is a row in the list, in queue order",
          shown == [j.id for j in w.manager.jobs] and len(shown) == len(jobs),
          f"{len(shown)}/{len(jobs)}")
    check("downloads summary is live", "downloading" in dl.summary_text(), dl.summary_text())
    view = dl.view
    row_h = view.visualRect(dl.proxy.index(0, 0)).height()
    text_h = view.fontMetrics().height()
    check("transfer rows are compact on the desktop font", 0 < row_h <= text_h + 10,
          f"{row_h} px rows for {text_h} px text")
    local_h = w.local_pane.table.visualRect(w.local_pane.table.model().index(0, 0)).height()
    server_h = w.browser.table.row_height()
    check("all three lists share one row height", row_h == local_h == server_h,
          f"{row_h} / {local_h} / {server_h}")
    header = view.header()
    widths = sum(header.sectionSize(c) for c in range(header.count()))
    check("the columns fill the list's width", widths == view.viewport().width(),
          f"{widths} of {view.viewport().width()} px")
    from PySide6.QtCore import Qt
    view.sortByColumn(1, Qt.AscendingOrder)               # Status
    _harness.pump(0.05)
    state = dl.header_state()
    view.sortByColumn(-1, Qt.AscendingOrder)
    dl.restore_header_state(state)
    _harness.pump(0.05)
    check("sorting by a column, and remembering it, works",
          (header.sortIndicatorSection(), dl.status_text(dl.job_ids()[0])) == (1, "Downloading"),
          f"sorted by {header.sortIndicatorSection()}")
    dl.reset_columns()
    _harness.pump(0.05)

    # ---- dialogs build on the real theme ----
    for job in jobs:
        d = DetailsDialog(job, w, manager=w.manager)
        d.show(); _harness.pump(0.05); d.close(); d.deleteLater()
    s = SettingsDialog(settings, w); s.show(); _harness.pump(0.1); s.close(); s.deleteLater()
    wiz = SetupWizard(settings, w, first_run=True, rclone_reader=lambda name=None: {})
    wiz.show(); _harness.pump(0.1); wiz.close(); wiz.deleteLater()
    check("details, settings and setup dialogs open on the real theme", not py_errors,
          "; ".join(py_errors[:2]))

    # ---- new folder, rename, delete on the server: menus and dialogs ----
    from PySide6.QtGui import QColor
    from ftptus.ui import theme as app_theme
    from ftptus.ui.item_dialogs import DeleteDialog, NameDialog
    row = next(r for r in range(w.browser.table.entry_model().rowCount())
               if w.browser.table.entry_model().entry(r).name == film)
    texts = [a.text() for a in w.browser.menu_for_row(row).actions() if not a.isSeparator()]
    check("the server list's menu offers New folder…, Rename… and Delete…",
          texts[1:4] == ["New folder…", "Rename…", "Delete…"], f"{texts}")
    nd = NameDialog(title="New folder", heading="New folder", ok_text="Make folder",
                    where=f"In {_harness.ROOT} on the server", name="New folder", parent=w)
    nd.show(); _harness.pump(0.1)
    nd.grab().save(str(OUT / "smoke-new-folder.png"))
    nd.close(); nd.deleteLater()
    dd = DeleteDialog([(film, False), ("Music", True)], parent=w)
    dd.show(); _harness.pump(0.1)
    dd.grab().save(str(OUT / "smoke-delete.png"))
    fill = dd.delete_button.fill()
    check("the delete question opens on the real theme, Cancel the default, Delete red",
          dd.cancel_button.isDefault() and fill.red() > fill.green() + 60
          and app_theme.contrast(fill, QColor(255, 255, 255)) >= 4.5 and not py_errors)
    dd.close(); dd.deleteLater()

    # ---- readability on the real desktop theme ----
    bg = w.palette().color(QPalette.Window)
    title = w.browser.pane_title.title.palette().color(QPalette.WindowText)
    sub = w.local_pane.free_label.palette().color(QPalette.WindowText)
    c1, c2 = abs(title.lightness() - bg.lightness()), abs(sub.lightness() - bg.lightness())
    check("a pane's name is clearly readable", c1 >= 100, f"lightness difference {c1}")
    check("secondary text is readable", c2 >= 50, f"lightness difference {c2}")

    _harness.pump(0.3)
    shot = OUT / "smoke-main-window.png"
    w.grab().save(str(shot))
    check("no transfer was started (test stays offline)", not w.manager._procs)

    # ---- quitting while downloads run asks first ----
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QMessageBox
    asked: list[str] = []

    def answer_keep():
        box = QApplication.activeModalWidget()
        if isinstance(box, QMessageBox):
            asked.append(box.text())
            for b in box.buttons():
                if b.text() == "Keep going":
                    b.click()
    QTimer.singleShot(300, answer_keep)
    w.close()
    _harness.pump(0.3)
    check("quitting with transfers running asks first", bool(asked), asked[0] if asked else "")
    check("'Keep going' keeps the window open", w.isVisible())

    w.confirm_quit = False
    w.close(); _harness.pump(0.3)
    import json as _json
    try:
        files_saved = _json.loads(w.settings.file_columns).get("header", "")
    except (TypeError, ValueError, AttributeError):
        files_saved = ""
    check("quitting remembers the three lists' columns and the split",
          bool(files_saved) and bool(w.settings.download_columns)
          and bool(w.settings.local_columns) and bool(w.settings.pane_split),
          f"files {len(files_saved)} chars, transfers {len(w.settings.download_columns)} chars")
    w.deleteLater(); _harness.pump(0.2)
    del w
    benign = ("propagateSizeHints",)
    if not desktop_entry_installed():
        # The desktop portal looks the app up by its desktop entry, which only
        # exists once the package (or ./install.sh) has been installed.
        benign += (f"App info not found for '{APP_NAME}'",)
    real_warnings = [m for m in qt_warnings if not any(b in m for b in benign)]
    check("no Qt warnings", not real_warnings, "; ".join(dict.fromkeys(real_warnings))[:200])
    check("no Python errors", not py_errors, "; ".join(py_errors[:2]))

    print(f"\nscreenshot: {shot}")
    if failures:
        print(f"{len(failures)} check(s) failed: " + ", ".join(failures))
        return 1
    print("all GUI checks passed")
    return 0


if __name__ == "__main__":
    # The harness deletes its own sandbox when the run ends; never delete
    # FTPTUS_HOME here, which may have been the caller's folder.
    sys.exit(main())
