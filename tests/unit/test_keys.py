"""The keys that differ on the Mac (ftptus/ui/keys.py), in both panes and
Transfers; Linux must keep every key and every word exactly as before.

Each platform is tried on any machine by patching sys.platform: keys.current()
reads it each time.  What a real Mac keyboard delivers (⇧⌘. arrives as
Qt.Key_Period with Ctrl+Shift; ⌘⌫ as Key_Backspace with Ctrl) was checked
with real NSEvents on the cocoa platform (docs/macos-port.md, progress log);
here the same key events are sent with QTest, offscreen.

The widget tests need a QApplication.  The full suite makes a QCoreApplication
first, so there this file runs itself again in a process of its own
(InItsOwnProcess), as test_macos_menubar does.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QAction, QKeyEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QMenu

from ftptus.ui import keys

REPO = Path(__file__).resolve().parents[2]
CHILD = "FTPTUS_KEYS_TEST_CHILD"
LINUX, MAC = "linux", "darwin"


def key(k, mods=Qt.NoModifier) -> QKeyEvent:
    return QKeyEvent(QEvent.KeyPress, k, mods)


C, S, A = Qt.ControlModifier, Qt.ShiftModifier, Qt.AltModifier
BKSP, DEL = Qt.Key_Backspace, Qt.Key_Delete


class Table(unittest.TestCase):
    def test_linux_is_todays_keys_and_words(self):
        k = keys.current(LINUX)
        self.assertEqual(
            (k.hidden, k.hidden_text, k.back_text, k.up_text, k.location_text, k.filter_text,
             k.tick_all_text, k.delete_now_text, k.extra_delete, k.extra_delete_now),
            ("Ctrl+H", "Ctrl+H", "Alt+Left", "Alt+Up", "Ctrl+L", "Ctrl+F", "Ctrl+A",
             "Shift+Delete", (), ()))

    def test_mac(self):
        k = keys.current(MAC)
        self.assertEqual(
            (k.hidden, k.hidden_text, k.back_text, k.up_text, k.location_text, k.filter_text,
             k.tick_all_text, k.delete_now_text, k.extra_delete, k.extra_delete_now),
            ("Ctrl+Shift+.", "⇧⌘.", "⌘[", "⌘↑", "⌘L", "⌘F", "⌘A", "⌥⌘⌫",
             ("Ctrl+Backspace",), ("Ctrl+Alt+Backspace",)))

    def test_follows_sys_platform(self):
        for plat, want in ((LINUX, keys.LINUX), (MAC, keys.MAC), ("freebsd", keys.LINUX)):
            with mock.patch("sys.platform", plat):
                self.assertIs(keys.current(), want)

    def test_mac_back_and_up_name_the_menu_bars_keys(self):
        from ftptus.macos import menubar
        k = keys.current(MAC)
        self.assertEqual(QKeySequence(menubar.BACK_KEY).toString(), "Ctrl+[")
        self.assertEqual(QKeySequence(menubar.UP_KEY).toString(), "Ctrl+Up")
        self.assertEqual((k.back_text, k.up_text), ("⌘[", "⌘↑"))

    def test_mac_words_are_what_mac_menus_show(self):
        """The same symbols, in the same order, as Qt's own native text on
        macOS (⌃⌥⇧⌘), so tooltips match the menus."""
        if sys.platform != "darwin":
            self.skipTest("Qt's native text is the Mac's only on macOS")
        k = keys.current(MAC)
        native = lambda s: QKeySequence(s).toString(QKeySequence.NativeText)  # noqa: E731
        self.assertEqual(native(k.hidden), k.hidden_text)
        self.assertEqual(native("Ctrl+["), k.back_text)
        self.assertEqual(native("Ctrl+Up"), k.up_text)
        self.assertEqual(native(k.extra_delete_now[0]), k.delete_now_text)
        self.assertEqual(native(k.extra_delete[0]), "⌘⌫")
        for portable, shown in (("Ctrl+L", k.location_text), ("Ctrl+F", k.filter_text),
                                ("Ctrl+A", k.tick_all_text)):
            self.assertEqual(native(portable), shown)

    def test_mac_hidden_key_is_not_cmd_h(self):
        self.assertNotIn("H", keys.current(MAC).hidden)       # ⌘H is "Hide FTPtus"


class Shown(unittest.TestCase):
    def test_linux_keeps_the_words(self):
        for seq in ("Ctrl+Z", "Ctrl+,", "Ctrl+Shift+N", "Alt+Left", "F2", "Ctrl++"):
            self.assertEqual(keys.shown(seq, LINUX), seq)

    def test_mac_symbols_in_the_menus_order(self):
        for seq, want in (("Ctrl+Z", "⌘Z"), ("Ctrl+,", "⌘,"), ("Ctrl+U", "⌘U"),
                          ("Ctrl+Shift+N", "⇧⌘N"), ("Ctrl+Alt+Backspace", "⌥⌘⌫"), ("Ctrl+Up", "⌘↑"),
                          ("Meta+Ctrl+F", "⌃⌘F"), ("F2", "F2"), ("Ctrl++", "⌘+")):
            self.assertEqual(keys.shown(seq, MAC), want, seq)

    def test_matches_qts_own_mac_text(self):
        if sys.platform != "darwin":
            self.skipTest("Qt's native text is the Mac's only on macOS")
        for seq in ("Ctrl+Z", "Ctrl+,", "Ctrl+U", "Ctrl+D", "Ctrl+Shift+N", "Ctrl+Up",
                    "Ctrl+Alt+Backspace", "Ctrl+Home"):
            self.assertEqual(keys.shown(seq, MAC), QKeySequence(seq).toString(QKeySequence.NativeText))

    def test_follows_sys_platform(self):
        with mock.patch("sys.platform", MAC):
            self.assertEqual(keys.shown("Ctrl+Z"), "⌘Z")
        with mock.patch("sys.platform", LINUX):
            self.assertEqual(keys.shown("Ctrl+Z"), "Ctrl+Z")


class ExtraDeleteKey(unittest.TestCase):
    CASES = [((BKSP, C), "trash"), ((BKSP, C | A), "delete"),
             ((BKSP, C | Qt.KeypadModifier), "trash"),
             ((BKSP, Qt.NoModifier), ""), ((BKSP, A), ""), ((BKSP, C | S), ""),
             ((BKSP, C | Qt.MetaModifier), ""), ((DEL, Qt.NoModifier), ""), ((DEL, S), ""),
             ((Qt.Key_H, C), "")]

    def test_mac(self):
        with mock.patch("sys.platform", MAC):
            for (k, m), want in self.CASES:
                self.assertEqual(keys.extra_delete_key(key(k, m)), want, (k, m))

    def test_never_on_linux(self):
        with mock.patch("sys.platform", LINUX):
            for (k, m), _want in self.CASES:
                self.assertEqual(keys.extra_delete_key(key(k, m)), "", (k, m))


def widgets_app() -> QApplication | None:
    app = QCoreApplication.instance()
    if app is None:
        return QApplication([])
    return app if isinstance(app, QApplication) else None


def pump(app, seconds: float = 0.05) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()


def wait_for(app, cond, seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end and not cond():
        app.processEvents()
        time.sleep(0.005)
    return cond()


def shortcut_keys(widget) -> dict[str, list[str]]:
    """Every QShortcut under `widget`: its keys, by the class of its parent."""
    out: dict[str, list[str]] = {}
    for sc in widget.findChildren(QShortcut):
        out.setdefault(type(sc.parent()).__name__, []).extend(k.toString() for k in sc.keys())
    return {name: sorted(v) for name, v in out.items()}


class _WidgetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = widgets_app()
        if cls.app is None:
            raise unittest.SkipTest("a QCoreApplication exists: run in InItsOwnProcess")

    def on(self, plat: str) -> None:
        """Be `plat` for the rest of this test (the platform never changes
        while the app runs, so the whole test is on one)."""
        patcher = mock.patch("sys.platform", plat)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        for w in getattr(self, "made", []):
            if shiboken6.isValid(w):
                w.close()
                w.deleteLater()
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


class SetDeleteShortcut(_WidgetTest):
    def test_linux_unchanged(self):
        with mock.patch("sys.platform", LINUX):
            for linux_key in (QKeySequence(QKeySequence.Delete), QKeySequence("Delete")):
                act = QAction("x")
                keys.set_delete_shortcut(act, linux_key)
                self.assertEqual([k.toString() for k in act.shortcuts()], ["Del"])
            act = QAction("x")
            keys.set_delete_shortcut(act, QKeySequence.Delete)     # a standard key, as Transfers
            ref = QAction("x")
            ref.setShortcut(QKeySequence.Delete)
            self.assertEqual(act.shortcuts(), ref.shortcuts())

    def test_mac_shows_cmd_backspace_first(self):
        with mock.patch("sys.platform", MAC):
            act = QAction("x")
            keys.set_delete_shortcut(act, QKeySequence.Delete)
            self.assertEqual([k.toString() for k in act.shortcuts()], ["Ctrl+Backspace", "Del"])
            self.assertEqual(act.shortcut().toString(), "Ctrl+Backspace")   # what a menu shows


def quiet_backend():
    """The real backend for the test's own folder, but nothing about this
    computer's drives, mounts or free space."""
    from ftptus.localfs import LocalBackend

    class Quiet(LocalBackend):
        def places(self, recent):
            return []

        def free_space(self, path):
            return None, ""

        def missing_drive(self, path):
            return ""

        def is_network(self, path):
            return False

        def fs_type(self, path):
            return ""

    return Quiet()


class LocalPaneKeys(_WidgetTest):
    def pane(self, plat):
        from ftptus.ui import local_pane as LP
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = self.tmp.name
        os.mkdir(os.path.join(root, "Sub"))
        Path(root, "a.txt").write_text("a")
        self.on(plat)
        pane = LP.LocalPane(folder=root, fallback_folder=root, backend=quiet_backend())
        self.made = [pane]
        pane.set_folder(root)
        self.assertTrue(wait_for(self.app, lambda: pane.state() == "list"), pane.state())
        return pane, root

    def row_menu(self, pane, plat):
        row = next(r for r in range(pane._model.rowCount())
                   if pane._model.index(r, 0).data() == "a.txt")
        with mock.patch("sys.platform", plat):
            return {a.text(): a for a in pane.menu_for_row(row).actions() if not a.isSeparator()}

    def test_linux_exactly_as_before(self):
        from ftptus.ui import local_pane as LP
        pane, root = self.pane(LINUX)
        self.assertEqual(pane._btn_back.toolTip(), "Back (Alt+Left)")
        self.assertIn("(Alt+Up)", pane._btn_up.toolTip())
        self.assertEqual(pane._filter.toolTip(), "Show only names containing these words (Ctrl+F)")
        self.assertEqual(LP._CrumbStrip().toolTip(), "Click to type or paste a location (Ctrl+L)")
        self.assertEqual(shortcut_keys(pane), {"LocalPane": sorted(
            ["Alt+Left", "Alt+Up", "Backspace", "Ctrl+L", "F5", "Ctrl+R", "Ctrl+F", "Ctrl+H",
             "Ctrl+Shift+N"])})
        acts = self.row_menu(pane, LINUX)
        self.assertEqual([k.toString() for k in acts["Move to trash"].shortcuts()], ["Del"])
        self.assertEqual(acts["Move to trash"].toolTip(),
                         "It can be taken back out of the trash (Shift+Delete deletes for good)")
        self.assertEqual(acts["Show hidden files"].shortcut().toString(), "Ctrl+H")
        msgs = []
        pane.message.connect(lambda text, kind: msgs.append(text))
        with mock.patch("sys.platform", LINUX):
            pane._reveal(".x")
        self.assertEqual(msgs, ["“.x” is hidden, because its name starts with a dot. "
                                "Show hidden files (Ctrl+H) to see it."])
        with mock.patch("sys.platform", LINUX):
            pane._update_nav()
        self.assertIn("(Alt+Up)", pane._btn_up.toolTip())
        with mock.patch("sys.platform", LINUX):
            fk = {(k, m): LP._LocalList.file_key(key(k, m)) for k, m in
                  ((DEL, Qt.NoModifier), (DEL, S), (DEL, C), (BKSP, C), (BKSP, C | A),
                   (Qt.Key_F2, Qt.NoModifier), (Qt.Key_N, C | S))}
        self.assertEqual(list(fk.values()), ["trash", "delete", "", "", "", "rename", "new"])

    def test_mac(self):
        from ftptus.ui import local_pane as LP
        pane, root = self.pane(MAC)
        self.assertEqual(pane._btn_back.toolTip(), "Back (⌘[)")
        self.assertIn("(⌘↑)", pane._btn_up.toolTip())
        self.assertEqual(pane._filter.toolTip(), "Show only names containing these words (⌘F)")
        with mock.patch("sys.platform", MAC):
            self.assertEqual(LP._CrumbStrip().toolTip(), "Click to type or paste a location (⌘L)")
        sc = shortcut_keys(pane)["LocalPane"]
        self.assertIn("Ctrl+Shift+.", sc)
        self.assertNotIn("Ctrl+H", sc)
        self.assertIn("Backspace", sc)                     # still Up one folder
        acts = self.row_menu(pane, MAC)
        self.assertEqual([k.toString() for k in acts["Move to trash"].shortcuts()],
                         ["Ctrl+Backspace", "Del"])
        self.assertEqual(acts["Move to trash"].toolTip(),
                         "It can be taken back out of the trash (⌥⌘⌫ deletes for good)")
        self.assertEqual(acts["Show hidden files"].shortcut().toString(), "Ctrl+Shift+.")
        msgs = []
        pane.message.connect(lambda text, kind: msgs.append(text))
        with mock.patch("sys.platform", MAC):
            pane._reveal(".x")
        self.assertEqual(msgs, ["“.x” is hidden, because its name starts with a dot. "
                                "Show hidden files (⇧⌘.) to see it."])
        with mock.patch("sys.platform", MAC):
            fk = [LP._LocalList.file_key(key(k, m)) for k, m in
                  ((DEL, Qt.NoModifier), (DEL, S), (BKSP, C), (BKSP, C | A), (BKSP, Qt.NoModifier),
                   (BKSP, A), (BKSP, C | S))]
        self.assertEqual(fk, ["trash", "delete", "trash", "delete", "", "", ""])

    def test_mac_keys_act_in_the_list_only(self):
        """⌘⌫ and ⌥⌘⌫ in the list delete; in the search field they edit the
        text (the list's own keyPressEvent has them, not a pane shortcut)."""
        from PySide6.QtTest import QTest
        pane, root = self.pane(MAC)
        pane.resize(700, 400)
        pane.show()
        pane.activateWindow()
        pump(self.app, 0.2)
        got = []
        pane.table.delete_key.disconnect()             # nothing is really deleted
        pane.table.delete_key.connect(lambda row, permanently: got.append(permanently))
        with mock.patch("sys.platform", MAC):
            pane.table.setFocus()
            QTest.keyClick(pane.table, BKSP, C)
            QTest.keyClick(pane.table, BKSP, C | A)
            QTest.keyClick(pane.table, DEL)
            QTest.keyClick(pane.table, DEL, S)
            self.assertEqual(got, [False, True, False, True])
            self.assertEqual(os.path.realpath(pane.current_folder()), os.path.realpath(root))
            got.clear()
            pane._filter.setFocus()
            pane._filter.setText("big word")
            QTest.keyClick(pane._filter, BKSP, C)
            QTest.keyClick(pane._filter, BKSP, C | A)
            self.assertEqual(got, [])
            self.assertNotEqual(pane._filter.text(), "big word")

    def test_hidden_key_per_platform(self):
        from PySide6.QtTest import QTest
        for plat, works, other in ((MAC, (Qt.Key_Period, C | S), (Qt.Key_H, C)),
                                   (LINUX, (Qt.Key_H, C), (Qt.Key_Period, C | S))):
            pane, _root = self.pane(plat)
            pane.resize(700, 400)
            pane.show()
            pane.activateWindow()
            pump(self.app, 0.2)
            pane.table.setFocus()
            QTest.keyClick(pane.table, *other)
            self.assertFalse(pane.show_hidden(), plat)
            QTest.keyClick(pane.table, *works)
            self.assertTrue(pane.show_hidden(), plat)
            pane.set_show_hidden(False)
            pane.close()


class BrowserKeys(_WidgetTest):
    ROOT = "/srv/files"

    def panel(self, plat):
        from ftptus.sftp import Listing, RemoteEntry
        from ftptus.ui import browser as B
        self.on(plat)
        panel = B.BrowserPanel()
        self.made = [panel]
        rows = [RemoteEntry("Docs", f"{self.ROOT}/Docs", True, 0, 0.0),
                RemoteEntry("a.txt", f"{self.ROOT}/a.txt", False, 3, 0.0),
                RemoteEntry(".dot", f"{self.ROOT}/.dot", False, 3, 0.0)]
        panel.listing_requested.connect(
            lambda path, refresh: panel.show_listing(
                Listing(path, rows if path == self.ROOT else [])))
        self.deleted = []
        panel.delete_requested.connect(lambda entries: self.deleted.append([e.name for e in entries]))
        panel.resize(900, 450)
        panel.show()
        panel.activateWindow()
        panel.set_connected(True)
        panel.set_root(self.ROOT)
        panel.open_folder(self.ROOT)
        self.assertTrue(wait_for(self.app, lambda: panel.table.model().rowCount() >= 2))
        pump(self.app, 0.1)
        self.assertTrue(wait_for(self.app, lambda: QApplication.activeWindow() is panel))
        panel.table.setFocus()
        panel.table.setCurrentIndex(panel.table.model().index(0, 0))
        pump(self.app, 0.05)
        return panel

    def menu(self, panel, plat):
        from ftptus.sftp import RemoteEntry
        m = QMenu()
        self.addCleanup(m.deleteLater)
        with mock.patch("sys.platform", plat):
            panel._add_hidden_toggle(m)
            panel._add_changes(m, self.ROOT, [RemoteEntry("a.txt", f"{self.ROOT}/a.txt", False)])
        return {a.text(): a for a in m.actions()}

    def test_linux_exactly_as_before(self):
        from ftptus.ui import browser as B
        panel = self.panel(LINUX)
        self.assertEqual(panel._btn_back.toolTip(), "Back (Alt+Left)")
        self.assertEqual(panel._filter.toolTip(), "Show only names containing these words (Ctrl+F)")
        with mock.patch("sys.platform", LINUX):
            self.assertEqual(B._CrumbStrip().toolTip(), "Click to type or paste a location (Ctrl+L)")
            panel._update_nav()
        self.assertIn("(Alt+Up)", panel._btn_up.toolTip())
        self.assertEqual(shortcut_keys(panel), {"BrowserPanel": sorted(
            ["Alt+Left", "Alt+Up", "Backspace", "Ctrl+L", "F6", "Alt+D", "F5", "Ctrl+R", "Ctrl+F",
             "Ctrl+H", "Ctrl+Shift+N", "F2", "Del"])})
        a = self.menu(panel, LINUX)
        self.assertEqual([k.toString() for k in a["Delete…"].shortcuts()], ["Del"])
        self.assertEqual(a["Show hidden files"].shortcut().toString(), "Ctrl+H")

    def test_mac(self):
        from ftptus.ui import browser as B
        panel = self.panel(MAC)
        self.assertEqual(panel._btn_back.toolTip(), "Back (⌘[)")
        self.assertEqual(panel._filter.toolTip(), "Show only names containing these words (⌘F)")
        with mock.patch("sys.platform", MAC):
            self.assertEqual(B._CrumbStrip().toolTip(), "Click to type or paste a location (⌘L)")
            panel._update_nav()
        self.assertIn("(⌘↑)", panel._btn_up.toolTip())
        sc = shortcut_keys(panel)
        self.assertIn("Ctrl+Shift+.", sc["BrowserPanel"])
        self.assertNotIn("Ctrl+H", sc["BrowserPanel"])
        self.assertIn("Del", sc["BrowserPanel"])
        self.assertNotIn("Ctrl+Backspace", sc["BrowserPanel"])     # not in the text fields
        self.assertEqual((sc["FileList"], sc["FolderTree"]), (["Ctrl+Backspace"], ["Ctrl+Backspace"]))
        a = self.menu(panel, MAC)
        self.assertEqual([k.toString() for k in a["Delete…"].shortcuts()], ["Ctrl+Backspace", "Del"])
        self.assertEqual(a["Show hidden files"].shortcut().toString(), "Ctrl+Shift+.")

    def test_tick_all_tooltip_names_the_key(self):
        from ftptus.ui import browser as B
        src = Path(B.__file__).read_text(encoding="utf-8")
        self.assertIn('f"{tip} ({keys.current().tick_all_text})"', src)

    def test_mac_keys(self):
        from PySide6.QtTest import QTest
        panel = self.panel(MAC)
        panel.table.setFocus()
        QTest.keyClick(panel.table, BKSP, C)
        self.assertEqual(len(self.deleted), 1)
        QTest.keyClick(panel.table, DEL)
        self.assertEqual(len(self.deleted), 2)
        self.deleted.clear()
        panel._filter.setFocus()
        panel._filter.setText("big word")
        QTest.keyClick(panel._filter, BKSP, C)
        self.assertEqual(self.deleted, [])
        self.assertNotEqual(panel._filter.text(), "big word")
        panel._filter.clear()
        panel.table.setFocus()
        QTest.keyClick(panel.table, Qt.Key_H, C)
        self.assertFalse(panel.show_hidden())
        QTest.keyClick(panel.table, Qt.Key_Period, C | S)
        self.assertTrue(panel.show_hidden())

    def test_linux_keys(self):
        from PySide6.QtTest import QTest
        panel = self.panel(LINUX)
        panel.table.setFocus()
        QTest.keyClick(panel.table, BKSP, C)
        self.assertEqual(self.deleted, [])
        QTest.keyClick(panel.table, DEL)
        self.assertEqual(len(self.deleted), 1)
        QTest.keyClick(panel.table, Qt.Key_Period, C | S)
        self.assertFalse(panel.show_hidden())
        QTest.keyClick(panel.table, Qt.Key_H, C)
        self.assertTrue(panel.show_hidden())


class TransfersKeys(_WidgetTest):
    def view(self):
        from ftptus.config import Settings
        from ftptus.jobs import Job, JobManager, Phase
        from ftptus.ui.downloads_panel import DownloadsPanel
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        manager = JobManager(Settings())
        manager._timer.stop()
        job = Job(name="a.txt", remote_path="/srv/a.txt", is_dir=False, destination=tmp.name)
        job.phase = Phase.QUEUED
        manager.jobs.append(job)
        manager.jobs_reset.emit()
        panel = DownloadsPanel(manager)
        panel.opener = lambda path: True              # never a real file manager
        panel.folder_exists = lambda path: True
        self.made = [panel]
        view = panel.view
        self.removed = []
        view.remove_requested.disconnect()
        view.remove_requested.connect(lambda: self.removed.append(1))
        idx = view.model().index(0, 0)
        view.setCurrentIndex(idx)
        sel = view.selectionModel()
        sel.select(idx, sel.SelectionFlag.ClearAndSelect | sel.SelectionFlag.Rows)
        return panel, view

    def test_delete_keys(self):
        for plat, cmd_backspace in ((LINUX, False), (MAC, True)):
            panel, view = self.view()
            with mock.patch("sys.platform", plat):
                for k, m, want in ((DEL, Qt.NoModifier, True), (BKSP, C, cmd_backspace),
                                   (BKSP, Qt.NoModifier, False), (BKSP, C | A, False)):
                    self.removed.clear()
                    view.keyPressEvent(key(k, m))
                    self.assertEqual(bool(self.removed), want, (plat, k, m))
                menu = panel.menu_for(panel.selected_ids())
                rm = next(a for a in menu.actions() if a.text() == "Remove from list")
                self.assertEqual(rm.shortcut().toString(), "Ctrl+Backspace" if cmd_backspace else "Del")
                menu.deleteLater()


class InItsOwnProcess(unittest.TestCase):
    """Under the full suite only a QCoreApplication exists: run the widget
    tests above in a process of their own, with a QApplication."""

    def test_widget_tests(self):
        app = QCoreApplication.instance()
        if os.environ.get(CHILD) or app is None or isinstance(app, QApplication):
            self.skipTest("the widget tests run in this process")
        env = dict(os.environ, **{CHILD: "1"})
        run = subprocess.run([sys.executable, "-m", "unittest", "-v", __name__],
                             cwd=REPO, env=env, capture_output=True, text=True, timeout=300)
        self.assertEqual(run.returncode, 0, run.stderr[-4000:])
        self.assertNotIn("skipped 'a QCoreApplication", run.stderr)
        self.assertRegex(run.stderr, r"Ran \d+ tests")


if __name__ == "__main__":
    unittest.main()
