"""Exercise Qt's accessibility interfaces, keyboard focus and large system text.

Run in a new process with QT_SCALE_FACTOR=1, 1.5 or 2 for each scale.
"""
import os

from _harness import (DOWNLOADS, ROOT, MappedLocalBackend, fake_jobs, fake_listing,
                      fake_settings, install_fakes, make_app, make_computer, pump, snap)

app = make_app("light")
install_fakes()

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QAccessible  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from ftptus.ui.main_window import MainWindow  # noqa: E402
from ftptus.ui.browser import COL_NAME, COL_SIZE  # noqa: E402
from ftptus.ui.widgets import ProgressBar  # noqa: E402


def name(widget):
    interface = QAccessible.queryAccessibleInterface(widget)
    assert interface and interface.isValid()
    return interface.text(QAccessible.Name)


def check():
    MainWindow._autoconnect = lambda self: None
    settings = fake_settings()
    settings.local_folder = DOWNLOADS
    settings.protocol = "ftp"
    settings.notifications = False
    font = app.font()
    font.setPointSize(16)
    app.setFont(font)
    w = MainWindow(settings, local_backend=MappedLocalBackend(make_computer()))
    w.manager._timer.stop()
    try:
        w.resize(900, 660)
        w.show()
        w.activateWindow()
        server = w.backend
        server.list_dir = server.recursive_size = lambda *_: None
        server._remember(fake_listing(ROOT))
        server._root_path, server._ready = ROOT, True
        server.connected.emit("Connected")
        fake_jobs(w.manager)
        w.manager.jobs_reset.emit()
        pump(.3)
        w.browser.check_entry("notes.txt")
        pump(.2)
        local = w.local_pane
        for edit, side in ((local._filter, "computer"), (w.browser._filter, "server")):
            assert side in name(edit)
            assert edit.height() >= edit.fontMetrics().height()
            edit.setFocus(Qt.TabFocusReason)
            QTest.keyClick(edit, Qt.Key_Down)
            assert not edit.hasFocus()
        assert "server" in name(w.header.switcher).lower()
        assert "not encrypted" in name(w.header.protocol)
        places = local.places_button
        assert "This computer" in name(places)
        assert places.width() >= places.sizeHint().width()
        assert w.browser.pane_title.width() >= w.browser.pane_title.sizeHint().width()
        assert "Server" in name(w.browser.pane_title)
        plan = local.table.plan
        assert plan.name - local.table.column_widths().gutter >= 10 * local.table.fontMetrics().averageCharWidth()
        model = local.table.model()
        row = next(r for r in range(model.rowCount()) if not model.entry(r).is_dir)
        assert model.index(row, COL_NAME).data(Qt.AccessibleDescriptionRole) == model.index(row, COL_SIZE).data()
        assert local.free_label.isHidden() or local.free_label.width() >= local.free_label.sizeHint().width()
        assert local._filter_box.height() == w.browser._filter_box.height()
        assert w.header.protocol.width() >= w.header.protocol.sizeHint().width()
        button = w.download_bar.download_button
        assert name(button) == "Download"
        assert DOWNLOADS in QAccessible.queryAccessibleInterface(button).text(QAccessible.Description)
        assert not local.action_bar.summary.text().endswith("…")
        view = w.downloads.view
        assert name(view) == "Transfers list"
        assert view.shows_button(0) and view.viewport().rect().contains(view.button_rect(0))
        snap(w, f"large-type-{os.getenv('QT_SCALE_FACTOR', '1')}", settle=.1)
        w.resize(1600, 900)
        pump(.1)
        assert not local.table.header().isSectionHidden(COL_SIZE)
        button.setFocus(Qt.TabFocusReason)
        w._flash("Saved as file (2).txt")
        assert "file (2).txt" in name(w.notice) and button.hasFocus()
        w._show_problem("Connection lost", "Try again")
        assert name(w.banner).startswith("Connection lost. Try again")
        bar = ProgressBar(w)
        bar.show()
        bar.set_value(.75)
        pump(.6)
        assert abs(bar._shown - .75) < .001
    finally:
        w.backend._ready = False
        w.confirm_quit = False
        w.close()
        w.deleteLater()
        pump(.1)


check()
print("All accessible label, focus, large type and progress checks passed")
