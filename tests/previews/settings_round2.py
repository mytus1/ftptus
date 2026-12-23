"""Preview + checks for Round 2 of Settings (ui/settings_dialog.py).

    python tests/previews/settings_round2.py [--checks-only]

Covers the server row at the top ("user on sftp.example.com",
"Signs in automatically" / "Signs in with a password", Change…), the
one form with every option in view, the narrow layout (names above their
controls), the `open_advanced` option (in view, also on a very short screen),
and that apply_to / Restore defaults still round-trip.
Offscreen on a fake 1920×1080 screen, no network, no real drives or rclone.
"""
import json
import os
import sys
import warnings
from pathlib import Path

import _harness  # noqa: E402  (sets up the offscreen sandbox)

# A desktop-sized offscreen screen, so "as tall as its content" isn't
# squeezed by the default 800×600 one.  Must be set before the app exists.
_screen_cfg = Path(os.environ["FTPTUS_HOME"]) / "offscreen-screen.json"
_screen_cfg.write_text(json.dumps({"screens": [{
    "name": "preview", "x": 0, "y": 0, "width": 1920, "height": 1080,
    "logicalDpi": 96, "logicalBaseDpi": 96, "dpr": 1}]}), encoding="utf-8")
os.environ["QT_QPA_PLATFORM"] = f"offscreen:configfile={_screen_cfg}"

from _harness import install_fakes, make_app, pump, set_theme, snap  # noqa: E402

warnings.simplefilter("error")
app = make_app("dark")
install_fakes()

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QtMsgType, qInstallMessageHandler  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from ftptus.config import Settings  # noqa: E402
from ftptus.ui.settings_dialog import EDITED_FIELDS, SettingsDialog  # noqa: E402

QT_PROBLEMS: list[str] = []
OFFSCREEN_NOISE = ("does not support propagateSizeHints",)


def _qt_messages(kind, _context, message) -> None:
    if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
        if not any(noise in message for noise in OFFSCREEN_NOISE):
            QT_PROBLEMS.append(message)


qInstallMessageHandler(_qt_messages)
PY_ERRORS: list[str] = []
sys.excepthook = lambda kind, value, _tb: PY_ERRORS.append(f"{kind.__name__}: {value}")

USER, HOST = _harness.USER, _harness.HOST
STAGING = str(_harness.HOME / ".cache/ftptus/staging")
LAPTOP_MAX = 768 - 44 - 48      # a 1366×768 laptop: panel, then room for the title bar
SHORT_MAX = 300                 # far shorter than any screen: it has to scroll

failures: list[str] = []


def check(cond: bool, what: str) -> None:
    print(("  ok  " if cond else "  FAIL ") + what)
    if not cond:
        failures.append(what)


def settings(auth_mode: str = "key", port: int = 22):
    s = _harness.fake_settings()
    s.auth_mode, s.port, s.staging_dir = auth_mode, port, STAGING
    return s


def dispose(dlg) -> None:
    """Close and really delete a dialog.  Without a running event loop,
    deleteLater() alone never happens, and hidden dialogs pile up."""
    dlg.close()
    dlg.deleteLater()
    app.sendPostedEvents(None, QEvent.DeferredDelete)


def in_view(dlg: SettingsDialog, widget) -> bool:
    """Is the top of `widget` inside the scroller's visible area?"""
    vp = dlg.scroller.viewport()
    top_left = widget.mapTo(vp, QPoint(0, 0))
    return QRect(QPoint(0, 0), vp.size()).contains(top_left + QPoint(2, 2))


def tab_chain(dialog) -> list[str]:
    names, w = [], dialog.nextInFocusChain()
    while w is not dialog and len(names) < 100:
        if (w.isVisible() and w.isEnabled() and w.focusProxy() is None
                and w.focusPolicy() & Qt.TabFocus):
            name = w.accessibleName() or getattr(w, "text", lambda: "")()
            names.append(name.replace("&", ""))
        w = w.nextInFocusChain()
    return names


def checks() -> None:
    print("checks:")
    check(app.primaryScreen().size().height() == 1080, "preview screen is 1920×1080")

    # -- the server card, both sign-in modes --------------------------------
    dlg = SettingsDialog(settings("key"), on_change_connection=lambda: None)
    check(dlg.connection_title.fullText() == f"{USER} on {HOST}", "card: who and where")
    check(dlg.connection_caption.text() == "SFTP · signs in automatically",
          "card: key mode says 'Signs in automatically'")
    check(not dlg.change_button.isHidden()
          and dlg.change_button.text().replace("&", "") == "Change…",
          "card: Change… is offered with a callback")
    dispose(dlg)
    dlg = SettingsDialog(settings("password", 2222))
    check(dlg.connection_caption.text() == "SFTP · signs in with a password · port 2222",
          "card: password mode (and an unusual port)")
    check(dlg.change_button.isHidden(), "card: no callback, no Change… button")
    dispose(dlg)
    blank = Settings()
    dlg = SettingsDialog(blank, on_change_connection=lambda: None)
    check(dlg.connection_title.fullText() == "No server set up yet"
          and dlg.change_button.text().replace("&", "") == "Set up…",
          "card: nothing set up yet offers Set up…")
    dispose(dlg)

    # -- Change… calls the callback, and the card follows edits in place ----
    s = settings("key")
    calls: list[int] = []

    def change() -> None:
        calls.append(1)
        s.user, s.auth_mode = "alice", "password"

    dlg = SettingsDialog(s, on_change_connection=change)
    dlg.show()
    pump(0.05)
    QTest.mouseClick(dlg.change_button, Qt.LeftButton)
    pump(0.05)
    check(calls == [1], "Change… calls on_change_connection once")
    check(dlg.connection_title.fullText() == f"alice on {HOST}"
          and dlg.connection_caption.text() == "SFTP · signs in with a password",
          "the card shows the new details afterwards")
    order = tab_chain(dlg)
    check(order[:2] == ["Change server connection", "Transfers at the same time"],
          f"Tab starts at Change…, then the options: {order[:3]}")
    dispose(dlg)
    # Without a callback the Tab order is exactly what it was before Round 2.
    dlg = SettingsDialog(settings())
    dlg.show()
    pump(0.05)
    order = tab_chain(dlg)
    check(order == ["Transfers at the same time", "Appearance",
                    "Notify me when a transfer finishes",
                    "Connections per file", "Files at once inside a folder",
                    "Preparation folder", "Browse…", "Detailed logs for troubleshooting",
                    "Restore defaults", "Cancel", "Save"], f"Tab follows the form, top to bottom: {order}")
    dispose(dlg)

    # -- everything in view at once -------------------------------------------
    dlg = SettingsDialog(settings(), on_change_connection=lambda: None)
    natural = dlg.natural_size().height()
    check(dlg.height() == natural <= 460,
          f"every option without scrolling, in at most 460 px ({dlg.width()}×{natural})")
    check(natural <= LAPTOP_MAX, "it fits a small laptop's screen")
    dlg.show()
    pump(0.1)
    check(dlg.scroller.verticalScrollBar().maximum() == 0, "nothing to scroll")
    options = (dlg.concurrent, dlg.appearance, dlg.notifications, dlg.segments, dlg.parallel,
               dlg.staging, dlg.verbose)
    check(all(in_view(dlg, w) for w in options), "every option is in view")
    lefts = {w.mapTo(dlg, QPoint(0, 0)).x() for w in (dlg.concurrent, dlg.appearance,
                                                      dlg.segments, dlg.parallel, dlg.staging)}
    check(max(lefts) - min(lefts) <= 1, f"the controls line up ({sorted(lefts)})")
    dispose(dlg)

    # -- narrow: names above their controls, nothing cut off -------------------
    dlg = SettingsDialog(settings(), on_change_connection=lambda: None)
    dlg.resize(dlg.minimumWidth(), 420)
    dlg.show()
    pump(0.1)
    check(dlg.width() <= 340, f"goes down to {dlg.width()} px wide")
    view = dlg.scroller.viewport()
    check(dlg.page.width() <= view.width(), "narrow: nothing is cut off at the right")
    name = dlg.form.labelForField(dlg.concurrent)
    check(name.mapTo(dlg, QPoint(0, 0)).y() < dlg.concurrent.mapTo(dlg, QPoint(0, 0)).y()
          and abs(name.x() - dlg.concurrent.x()) <= 2, "narrow: each name is above its control")
    dispose(dlg)

    # -- open_advanced --------------------------------------------------------
    dlg = SettingsDialog(settings(), open_advanced=True)
    dlg.show()
    pump(0.1)
    check(in_view(dlg, dlg.advanced) and in_view(dlg, dlg.staging),
          "open_advanced: Advanced and the preparation folder are in view")
    check(dlg.focusWidget() is dlg.segments, "keyboard focus is on Advanced's first option")
    dispose(dlg)

    dlg = SettingsDialog(settings(), open_advanced=True)
    dlg._max_height = lambda: SHORT_MAX
    dlg._fit_now()
    dlg.show()
    pump(0.1)
    bar = dlg.scroller.verticalScrollBar()
    check(dlg.height() == SHORT_MAX, f"short screen: the dialog stops at {SHORT_MAX} px")
    check(bar.maximum() > 0 and bar.value() > 0, "short screen: the page scrolls to Advanced")
    check(in_view(dlg, dlg.advanced) and in_view(dlg, dlg.segments),
          "short screen: Advanced is in view")
    check(dlg.save_button.isVisible(), "short screen: Save stays visible below the page")
    dispose(dlg)

    # -- apply_to / load / restore_defaults still round-trip -------------------
    for extra in ({}, {"open_advanced": True, "on_change_connection": lambda: None}):
        src = settings("password")
        src.notifications, src.concurrent_jobs, src.segments = False, 3, 32
        src.parallel_files, src.verbose_logging = 5, True
        src.staging_dir = f"{_harness.STORAGE}/.ftptus-staging"
        dlg = SettingsDialog(src, **extra)
        out = Settings()
        out.host, out.user, out.auth_mode = "untouched", "untouched", "key"
        dlg.apply_to(out)
        label = "with open_advanced + callback" if extra else "plain"
        check(all(getattr(out, f) == getattr(src, f) for f in EDITED_FIELDS),
              f"apply_to round-trips every option ({label})")
        check((out.host, out.user, out.auth_mode) == ("untouched", "untouched", "key"),
              f"apply_to leaves the connection alone ({label})")
        dlg.restore_defaults()
        dlg.apply_to(out)
        defaults = Settings()
        check(all(getattr(out, f) == getattr(defaults, f) for f in EDITED_FIELDS),
              f"Restore defaults resets every option ({label})")
        check(dlg.connection_title.fullText() == f"{USER} on {HOST}"
              and dlg.connection_caption.text() == "SFTP · signs in with a password",
              f"Restore defaults leaves the server card alone ({label})")
        dlg.load(src)
        dlg.apply_to(out)
        check(all(getattr(out, f) == getattr(src, f) for f in EDITED_FIELDS),
              f"load() shows a settings object again ({label})")
        dlg.set_staging_dir(f"{_harness.MEDIA}/.staging")
        check(dlg.staging_dir() == f"{_harness.MEDIA}/.staging",
              f"set_staging_dir / staging_dir ({label})")
        dispose(dlg)

    # -- the desktop theme changes while it's open ----------------------------
    dlg = SettingsDialog(settings(), on_change_connection=lambda: None, open_advanced=True)
    dlg.show()
    for name in ("light", "dark", "light", "dark"):
        set_theme(name)
        pump(0.05)
    dispose(dlg)
    pump(0.05)
    check(not app.topLevelWidgets(), "every dialog was really deleted")
    check(not PY_ERRORS, "no Python errors" + (f": {PY_ERRORS}" if PY_ERRORS else ""))
    check(not QT_PROBLEMS, "no Qt warnings" + (f": {QT_PROBLEMS}" if QT_PROBLEMS else ""))


def render() -> None:
    for theme_name in ("dark", "light"):
        set_theme(theme_name)

        def take(dlg, state, size=None):
            path = snap(dlg, f"settings-r2-{state}-{theme_name}", size=size)
            print(f"{path}  ({dlg.width()}×{dlg.height()})")
            dispose(dlg)
            pump(0.05)

        take(SettingsDialog(settings("key"), on_change_connection=lambda: None), "card")
        take(SettingsDialog(settings("password", 2222), on_change_connection=lambda: None),
             "card-password")
        take(SettingsDialog(settings("key")), "no-callback")
        take(SettingsDialog(Settings(), on_change_connection=lambda: None), "not-set-up")
        take(SettingsDialog(settings("key"), on_change_connection=lambda: None,
                            open_advanced=True), "open-advanced")
        dlg = SettingsDialog(settings("key"), on_change_connection=lambda: None,
                             open_advanced=True)
        dlg._max_height = lambda: SHORT_MAX
        dlg._fit_now()
        take(dlg, "open-advanced-short")
        dlg = SettingsDialog(settings("password"), on_change_connection=lambda: None,
                             open_advanced=True)
        dlg._fit_now(dlg.minimumWidth())
        take(dlg, "narrow")


if __name__ == "__main__":
    checks()
    if "--checks-only" not in sys.argv:
        render()
    if failures:
        print(f"\n{len(failures)} check(s) failed", file=sys.stderr)
        sys.exit(1)
    print("\nall checks passed")
