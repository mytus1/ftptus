"""The Mac's own menu bar (docs/macos-port.md, item 11).

MainWindow calls install(window) on macOS once its ☰ menu and actions exist
(window.act_settings, window.act_quit, the About entry, ...).  The ☰ menu
stays as it is; the menu bar adds what every Mac app has:

- the application menu: About FTPtus, Settings… (Cmd+,) and Quit FTPtus
  (Cmd+Q).  These are the ☰ menu's own actions, so they do exactly what the
  ☰ entries do (Quit goes through window.close(): running transfers pause,
  and "Quit anyway?" is asked first).  Qt moves them into the application
  menu by their role (QAction.MenuRole) and names them after the app bundle;
  "Preferences..." is called Settings… as on today's macOS (AppMenuWords).
- Go: Back (Cmd+[) and Up one folder (Cmd+Up), as in the Finder, for the
  pane ("This computer" or the server) that has the keyboard focus, or the
  one used last.  They do what the panes' own Alt+Left and Alt+Up do.
- Window: Minimize (Cmd+M) and Zoom.

The bar has no parent, so it is the menu bar of the whole app (every window,
dialogs included) and never shows inside a window, even offscreen.

Qt guesses a role from an action's text ("Settings…", "About …", "Quit",
"Copy", …) for actions in the menu bar's menus (TextHeuristicRole, the
default).  Every action here other than the three above is set to NoRole,
so nothing else can end up in the application menu.
"""
from __future__ import annotations

import weakref

import shiboken6
from PySide6.QtCore import QObject, QTranslator
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QApplication, QMenuBar, QWidget

from .. import APP_TITLE

Role = QAction.MenuRole

BACK_KEY = "Ctrl+["          # Cmd+[ on the Mac: Qt maps Ctrl to Cmd
UP_KEY = "Ctrl+Up"           # Cmd+Up
MINIMIZE_KEY = "Ctrl+M"      # Cmd+M


class AppMenuWords(QTranslator):
    """The application menu's own words (Qt's context MAC_APPLICATION_MENU).
    Qt calls Settings "Preferences...", as macOS did before version 13.

    "About %1", "Hide %1" and "Quit %1" stay Qt's: Qt fills in the name of
    the app bundle (CFBundleName, FTPtus in FTPtus.app) or, run from source,
    the command's file name.  A translation without the %1 makes Qt warn
    "QString::arg: Argument missing" each time it builds the menu."""

    CONTEXT = "MAC_APPLICATION_MENU"
    WORDS = {"Preferences...": "Settings…"}

    def translate(self, context, source, disambiguation=None, n=-1):  # noqa: ARG002
        # None is Qt's "no translation here" (a null QString); an empty
        # string would be taken as the translation of every text in the app.
        if context == self.CONTEXT:
            return self.WORDS.get(source)
        return None

    def isEmpty(self) -> bool:  # noqa: N802 - Qt naming
        return False


def install(window) -> QMenuBar:
    """Give the app the Mac menu bar for `window` (the main window).  Kept
    on window.mac_menu_bar (and its logic on window.mac_menus); returned
    for tests."""
    app = QApplication.instance()
    if getattr(app, "_ftptus_app_menu_words", None) is None:
        words = AppMenuWords(app)
        app.installTranslator(words)
        app._ftptus_app_menu_words = words   # once per app, not per window
    bar = QMenuBar(None)
    # A parentless bar is necessary for the global Mac menu. Arrange for
    # its actions to be released when the owning window is destroyed.
    window.destroyed.connect(bar.deleteLater)
    window.mac_menu_bar = bar            # the bar lives as long as the window
    window.mac_menus = _Menus(window, bar)
    return bar


def about_action(window) -> QAction | None:
    """The ☰ menu's "About FTPtus" entry (MainWindow keeps no name for it)."""
    for act in window.menu.actions():
        if act.text() == f"About {APP_TITLE}":
            return act
    return None


def _no_roles(menu, keep=()) -> None:
    """NoRole for every action in `menu` and its submenus, except `keep`."""
    for act in menu.actions():
        if act not in keep:
            act.setMenuRole(Role.NoRole)
        sub = act.menu()
        if sub is not None:
            _no_roles(sub, keep)


def _alive(obj) -> bool:
    return obj is not None and shiboken6.isValid(obj)


def _inside(widget, outer) -> bool:
    return _alive(outer) and (widget == outer or outer.isAncestorOf(widget))


class _Menus(QObject):
    """The menus, and the keyboard focus behind Go.  A child of the bar; it
    holds the window weakly, so the window, the bar and this make no cycle
    and go together."""

    def __init__(self, window, bar: QMenuBar) -> None:
        super().__init__(bar)
        self._window = weakref.ref(window)
        self._last_pane: QWidget | None = None

        # The application menu.  Qt moves actions with these roles there,
        # whichever menu holds them, and hides a menu left empty: this one
        # only carries them.  The ☰ menu keeps showing them (Qt moves only
        # the menu bar's copy).
        app_menu = bar.addMenu(APP_TITLE)
        self.app_actions: list[QAction] = []
        for act, role in ((about_action(window), Role.AboutRole),
                          (window.act_settings, Role.PreferencesRole),
                          (window.act_quit, Role.QuitRole)):
            if act is None:
                continue
            act.setMenuRole(role)
            app_menu.addAction(act)
            self.app_actions.append(act)

        go = bar.addMenu("Go")
        self.act_back = go.addAction("Back", self._back)
        self.act_up = go.addAction("Up one folder", self._up)

        win = bar.addMenu("Window")
        self.act_minimize = win.addAction("Minimize", self._minimize)
        self.act_minimize.setShortcut(QKeySequence(MINIMIZE_KEY))
        self.act_zoom = win.addAction("Zoom", self._zoom)

        for menu in (app_menu, go, win):
            menu.menuAction().setMenuRole(Role.NoRole)
        for act in (self.act_back, self.act_up, self.act_minimize, self.act_zoom):
            act.setMenuRole(Role.NoRole)

        # The ☰ menu's other entries: none of them belongs in the
        # application menu, whatever its text (a saved server may be called
        # "Setup box").  Qt guesses only for the menu bar's own menus; this
        # makes sure.  Servers is rebuilt each time it opens, and this runs
        # after MainWindow's rebuild (connected later).
        _no_roles(window.menu, keep=self.app_actions)
        if getattr(window, "servers_menu", None) is not None:
            window.servers_menu.aboutToShow.connect(self._servers_no_roles)

        QApplication.instance().focusChanged.connect(self._on_focus)
        self._update_go()

    def window(self):
        """The main window, or None once it has gone."""
        w = self._window()
        return w if _alive(w) else None

    def _servers_no_roles(self) -> None:
        w = self.window()
        if w is not None:
            _no_roles(w.servers_menu)

    # ---- Go ------------------------------------------------------------------
    def _panes(self) -> tuple[QWidget, ...]:
        w = self.window()
        if w is None:
            return ()
        return tuple(p for p in (getattr(w, "local_pane", None), getattr(w, "browser", None))
                     if _alive(p))

    def target(self) -> QWidget | None:
        """The pane Back and Up act on: the one with the keyboard focus,
        else the one used last.  None when the focus is in another window
        (a dialog), or in Transfers, where Cmd+Up moves a transfer up the
        queue."""
        w = self.window()
        if w is None:
            return None
        focus = QApplication.focusWidget()
        if focus is not None:
            if focus.window() != w:
                return None
            if _inside(focus, getattr(w, "downloads", None)):
                return None
            for pane in self._panes():
                if _inside(focus, pane):
                    return pane
        elif QApplication.activeWindow() not in (None, w):
            return None
        return self._last_pane if _alive(self._last_pane) else None

    def _on_focus(self, _old, new) -> None:
        if new is not None:
            for pane in self._panes():
                if _inside(new, pane):
                    self._last_pane = pane
        self._update_go()

    def _update_go(self) -> None:
        """Back and Up, with their keys, only while there is a pane to act
        on.  Otherwise they are off and lose their keys as well: a menu item
        that is merely off still takes its key, and Transfers needs Cmd+Up
        to move a transfer up the queue."""
        on = self.target() is not None
        for act, key in ((self.act_back, BACK_KEY), (self.act_up, UP_KEY)):
            act.setEnabled(on)
            act.setShortcut(QKeySequence(key) if on else QKeySequence())

    def _back(self) -> None:
        pane = self.target()
        if pane is not None:
            pane._go_back()          # what the pane's own Alt+Left does

    def _up(self) -> None:
        pane = self.target()
        if pane is not None:
            pane._go_up()            # what the pane's own Alt+Up does

    # ---- Window --------------------------------------------------------------
    def _active(self) -> QWidget | None:
        """The window in front: the main window or one of its dialogs."""
        active = QApplication.activeWindow()
        return active if active is not None else self.window()

    def _minimize(self) -> None:
        w = self._active()
        if w is not None:
            w.showMinimized()

    def _zoom(self) -> None:
        w = self._active()
        if w is None:
            return
        if w.isMaximized():
            w.showNormal()
        else:
            w.showMaximized()
