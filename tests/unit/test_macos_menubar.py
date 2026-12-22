"""The Mac menu bar (ftptus/macos/menubar.py, docs/macos-port.md item 11).

Hermetic: a stand-in window with the ☰ menu MainWindow builds (the same
texts, keys and slots), offscreen.  A parentless QMenuBar is never shown, so
this runs on Linux too; what the real Mac menu bar shows was checked on the
desktop (see the port's progress log).

The widget tests need a QApplication.  The full suite makes a QCoreApplication
first (other modules do at import), so there this file runs itself again in
a process of its own (InItsOwnProcess).
"""
from __future__ import annotations

import inspect
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QApplication, QLineEdit, QMenu, QWidget

from ftptus import APP_TITLE

REPO = Path(__file__).resolve().parents[2]
CHILD = "FTPTUS_MENUBAR_TEST_CHILD"
Role = QAction.MenuRole


def widgets_app() -> QApplication | None:
    app = QCoreApplication.instance()
    if app is None:
        return QApplication([])
    return app if isinstance(app, QApplication) else None


def flush_deletes(app) -> None:
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


class FakePane(QWidget):
    """A pane with the two methods the menu bar reuses, and a list inside."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.list = QLineEdit(self)
        self.calls: list[str] = []

    def _go_back(self) -> None:
        self.calls.append("back")

    def _go_up(self) -> None:
        self.calls.append("up")


class FakeWindow(QWidget):
    """What MainWindow has when it calls install(): its ☰ menu (as built in
    MainWindow._actions), the two panes and Transfers."""

    SERVER_NAMES = ("Setup box", "About the NAS", "Quit early", "Copy of sftp.example.com")

    def __init__(self) -> None:
        super().__init__()
        self.closed = 0
        menu = QMenu(self)
        self.menu = menu
        self.servers_menu = menu.addMenu("Servers")
        self.servers_menu.aboutToShow.connect(self._rebuild_servers_menu)
        self._rebuild_servers_menu()
        menu.addAction("Connection settings…")
        self.act_settings = menu.addAction("Settings…", lambda: None)
        self.act_settings.setShortcut(QKeySequence("Ctrl+,"))
        appearance = menu.addMenu("Appearance")
        for text in ("Like the desktop", "Light", "Dark"):
            appearance.addAction(text)
        menu.addSeparator()
        menu.addAction("Reconnect")
        menu.addAction("Clear finished")
        menu.addSeparator()
        menu.addAction(f"About {APP_TITLE}", lambda: None)
        self.act_quit = menu.addAction("Quit", self.close)
        self.act_quit.setShortcut(QKeySequence.Quit)
        for act in (self.act_settings, self.act_quit):
            act.setShortcutContext(Qt.ApplicationShortcut)
            self.addAction(act)
        self.local_pane = FakePane(self)
        self.browser = FakePane(self)
        self.downloads = FakePane(self)
        self.header = QLineEdit(self)

    def _rebuild_servers_menu(self) -> None:
        self.servers_menu.clear()
        for name in self.SERVER_NAMES:
            self.servers_menu.addAction(name)

    def closeEvent(self, event) -> None:  # noqa: N802
        self.closed += 1
        super().closeEvent(event)


def all_actions(menu) -> list[QAction]:
    found = []
    for act in menu.actions():
        found.append(act)
        if act.menu() is not None:
            found.extend(all_actions(act.menu()))
    return found


class AppMenuWordsTest(unittest.TestCase):
    """Qt's own words for the application menu: only "Preferences..." changes."""

    def setUp(self):
        from ftptus.macos.menubar import AppMenuWords
        self.words = AppMenuWords()

    def test_settings_not_preferences(self):
        self.assertEqual(self.words.translate("MAC_APPLICATION_MENU", "Preferences..."),
                         "Settings…")

    def test_everything_else_is_left_to_qt(self):
        # None is "no translation" (a null QString).  An empty string would
        # blank every text in the app; a name without the %1 makes Qt warn.
        for context, text in (("MAC_APPLICATION_MENU", "Quit %1"),
                              ("MAC_APPLICATION_MENU", "About %1"),
                              ("MAC_APPLICATION_MENU", "Hide %1"),
                              ("MAC_APPLICATION_MENU", "Services"),
                              ("QPlatformTheme", "OK"),
                              ("QCocoaMenuItem", "Preferences...")):
            self.assertIsNone(self.words.translate(context, text), (context, text))
        self.assertFalse(self.words.isEmpty())


class MainWindowHookTest(unittest.TestCase):
    """What install() relies on in MainWindow._actions is still there."""

    def test_the_names_install_reads(self):
        from ftptus.ui.main_window import MainWindow
        src = inspect.getsource(MainWindow._actions)
        for needed in ('f"About {APP_TITLE}"', "self.act_settings =", "self.act_quit =",
                       "self.servers_menu =", '"Quit", self.close', "install_menu_bar(self)"):
            self.assertIn(needed, src)
        # install() comes after the ☰ menu is complete.
        self.assertLess(src.index("self.act_quit ="), src.index("install_menu_bar(self)"))


class _WidgetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = widgets_app()
        if cls.app is None:
            raise unittest.SkipTest("a QCoreApplication exists: run in InItsOwnProcess")

    def setUp(self):
        from ftptus.macos import menubar
        self.menubar = menubar
        self.w = FakeWindow()
        self.bar = menubar.install(self.w)
        self.m = self.w.mac_menus

    def tearDown(self):
        for obj in (self.w, self.bar):
            if shiboken6.isValid(obj):
                obj.deleteLater()
        flush_deletes(self.app)

    def menus(self) -> dict[str, QMenu]:
        return {a.text(): a.menu() for a in self.bar.actions()}


class MenuBarTest(_WidgetTest):
    def test_window_destruction_disposes_of_the_global_bar(self):
        self.w.deleteLater()
        flush_deletes(self.app)
        flush_deletes(self.app)
        self.assertFalse(shiboken6.isValid(self.bar))

    def test_the_bar_belongs_to_no_window(self):
        self.assertIs(self.w.mac_menu_bar, self.bar)
        self.assertIsNone(self.bar.parent())
        self.assertFalse(self.bar.isVisible())

    def test_menus_and_texts(self):
        menus = self.menus()
        self.assertEqual(list(menus), [APP_TITLE, "Go", "Window"])
        self.assertEqual([a.text() for a in menus["Go"].actions()], ["Back", "Up one folder"])
        self.assertEqual([a.text() for a in menus["Window"].actions()], ["Minimize", "Zoom"])

    def test_the_application_menu_reuses_the_hamburger_actions(self):
        about = self.menubar.about_action(self.w)
        self.assertEqual(about.text(), f"About {APP_TITLE}")
        app_menu = self.menus()[APP_TITLE].actions()
        self.assertEqual(app_menu, [about, self.w.act_settings, self.w.act_quit])
        self.assertEqual([a.menuRole() for a in app_menu],
                         [Role.AboutRole, Role.PreferencesRole, Role.QuitRole])
        # The ☰ menu keeps them, with their keys.
        for act in app_menu:
            self.assertIn(act, self.w.menu.actions())
        self.assertEqual(self.w.act_settings.shortcut(), QKeySequence("Ctrl+,"))
        self.assertEqual(self.w.act_quit.shortcut(), QKeySequence(QKeySequence.Quit))

    def test_quit_goes_through_window_close(self):
        self.w.show()
        self.menus()[APP_TITLE].actions()[2].trigger()
        self.assertEqual(self.w.closed, 1)

    def test_no_other_action_has_a_role_qt_would_move(self):
        keep = self.m.app_actions
        bar_actions = list(self.bar.actions())
        for menu in self.menus().values():
            bar_actions.extend(all_actions(menu))
        for act in bar_actions + all_actions(self.w.menu):
            if act not in keep:
                self.assertEqual(act.menuRole(), Role.NoRole, act.text())

    def test_servers_rebuilt_on_opening_get_no_role_either(self):
        self.w.servers_menu.aboutToShow.emit()
        acts = self.w.servers_menu.actions()
        self.assertEqual([a.text() for a in acts], list(FakeWindow.SERVER_NAMES))
        self.assertEqual({a.menuRole() for a in acts}, {Role.NoRole})

    def test_keys(self):
        self.m._on_focus(None, self.w.local_pane.list)
        with mock.patch.object(QApplication, "focusWidget",
                               staticmethod(lambda: self.w.local_pane.list)):
            self.m._update_go()
        self.assertEqual(self.m.act_back.shortcut(), QKeySequence("Ctrl+["))
        self.assertEqual(self.m.act_up.shortcut(), QKeySequence("Ctrl+Up"))
        self.assertEqual(self.m.act_minimize.shortcut(), QKeySequence("Ctrl+M"))
        self.assertTrue(self.m.act_zoom.shortcut().isEmpty())

    def test_no_key_is_taken_twice(self):
        keys: dict[str, QAction] = {}
        for act in [*self.w.actions(), *all_actions(self.w.menu),
                    *(a for menu in self.menus().values() for a in all_actions(menu))]:
            key = act.shortcut().toString()
            if key:
                self.assertIs(keys.setdefault(key, act), act, key)

    def test_installing_twice_adds_one_translator(self):
        self.menubar.install(self.w)
        words = self.app._ftptus_app_menu_words
        self.assertIsInstance(words, self.menubar.AppMenuWords)
        self.assertEqual(QCoreApplication.translate("MAC_APPLICATION_MENU", "Preferences..."),
                         "Settings…")
        self.assertEqual(QCoreApplication.translate("QPlatformTheme", "OK"), "OK")


class GoTest(_WidgetTest):
    """Back and Up act on the pane with the focus, or the one used last."""

    def focused(self, widget):
        return mock.patch.object(QApplication, "focusWidget", staticmethod(lambda: widget))

    def focus(self, widget):
        with self.focused(widget):
            self.m._on_focus(None, widget)

    def test_the_pane_with_the_focus(self):
        for pane in (self.w.local_pane, self.w.browser):
            self.focus(pane.list)
            with self.focused(pane.list):
                self.assertIs(self.m.target(), pane)
                self.m.act_back.trigger()
                self.m.act_up.trigger()
            self.assertEqual(pane.calls, ["back", "up"])

    def test_else_the_pane_used_last(self):
        self.focus(self.w.browser.list)
        self.focus(self.w.header)
        with self.focused(self.w.header):
            self.assertIs(self.m.target(), self.w.browser)
        self.assertTrue(self.m.act_up.isEnabled())

    def test_off_in_transfers_and_the_keys_left_to_it(self):
        self.focus(self.w.local_pane.list)
        self.focus(self.w.downloads.list)
        with self.focused(self.w.downloads.list):
            self.assertIsNone(self.m.target())
            self.m.act_up.trigger()
        for act in (self.m.act_back, self.m.act_up):
            self.assertFalse(act.isEnabled())
            # A disabled menu item would still take Cmd+Up from the queue.
            self.assertTrue(act.shortcut().isEmpty())
        self.assertEqual(self.w.local_pane.calls, [])
        self.focus(self.w.local_pane.list)
        self.assertEqual(self.m.act_up.shortcut(), QKeySequence("Ctrl+Up"))

    def test_off_in_another_window(self):
        self.focus(self.w.local_pane.list)
        other = QLineEdit()
        self.addCleanup(other.deleteLater)
        self.focus(other)
        with self.focused(other):
            self.assertIsNone(self.m.target())
        self.assertFalse(self.m.act_back.isEnabled())

    def test_nothing_before_a_pane_is_used(self):
        self.focus(self.w.header)
        with self.focused(self.w.header):
            self.assertIsNone(self.m.target())

    def test_once_the_window_has_gone(self):
        self.focus(self.w.local_pane.list)
        self.w.deleteLater()
        flush_deletes(self.app)
        with self.focused(None):
            self.assertIsNone(self.m.target())
            self.m._on_focus(None, None)            # no error
            self.m.act_back.trigger()


class WindowMenuTest(_WidgetTest):
    def test_minimize_and_zoom_the_window_in_front(self):
        win = mock.Mock(spec=["showMinimized", "showMaximized", "showNormal", "isMaximized"])
        win.isMaximized.return_value = False
        with mock.patch.object(QApplication, "activeWindow", staticmethod(lambda: win)):
            self.m.act_minimize.trigger()
            self.m.act_zoom.trigger()
            win.isMaximized.return_value = True
            self.m.act_zoom.trigger()
        win.showMinimized.assert_called_once_with()
        win.showMaximized.assert_called_once_with()
        win.showNormal.assert_called_once_with()

    def test_the_main_window_when_none_is_active(self):
        with mock.patch.object(QApplication, "activeWindow", staticmethod(lambda: None)), \
                mock.patch.object(self.w, "showMinimized") as minimized:
            self.m.act_minimize.trigger()
        minimized.assert_called_once_with()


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
