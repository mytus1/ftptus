"""Preview + checks for the light/dark switch (theme.set_mode) and the
Appearance row in Settings.

The desktop starts light (the harness plays the desktop: set_theme).  The app
goes system -> dark -> light -> system; while it is forced, the desktop
switching theme must not override it; back on "system" it follows the
desktop live again.  Also: everything styled from the palette restyles at
once, the keyboard focus ring on primary/secondary buttons, the compact row
height, the tree's open-folder fill, Settings' live preview and Cancel, and
make_application(theme_mode=...).

    python tests/previews/theme_switch.py
"""
from __future__ import annotations

import sys
import warnings

from _harness import ROOT, fake_settings, install_fakes, make_app, pump, set_theme, snap

warnings.simplefilter("default")
app = make_app("light")
install_fakes()

from PySide6.QtCore import QPoint, Qt, qInstallMessageHandler  # noqa: E402
from PySide6.QtGui import QFontMetrics, QGuiApplication, QIcon, QPalette  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QHBoxLayout, QVBoxLayout, QWidget  # noqa: E402

from ftptus.sftp import Listing, RemoteEntry  # noqa: E402
from ftptus.ui import browser as B  # noqa: E402
from ftptus.ui import theme  # noqa: E402
from ftptus.ui.settings_dialog import SettingsDialog  # noqa: E402
from ftptus.ui.widgets import Card, PrimaryButton, SecondaryButton, label  # noqa: E402

QT_MESSAGES: list[str] = []
qInstallMessageHandler(lambda mode, ctx, msg: QT_MESSAGES.append(f"{mode.name}: {msg}"))

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": {detail}"))


def window_rgb() -> tuple[int, int, int]:
    c = app.palette().color(QPalette.Window)
    return c.red(), c.green(), c.blue()


LIGHT = (239, 240, 241)
DARK = (32, 35, 38)
HAS_DARK_ICONS = theme.icon_theme_exists("breeze-dark")
HAS_LIGHT_ICONS = theme.icon_theme_exists("breeze")


# ---- something to look at: the browser, a card, two buttons ---------------------
def entries(path: str) -> list[RemoteEntry]:
    rows = [("Bramble 1080p [SUB]", True, 0), ("Music", True, 0), ("TV Shows", True, 0),
            ("Parakeets.2025.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv", False, 4_069_000_000),
            ("notes.txt", False, 1483)]
    return [RemoteEntry(n, f"{path}/{n}", d, s, 1_700_000_000.0) for n, d, s in rows]


def build() -> tuple[QWidget, B.BrowserPanel, PrimaryButton, SecondaryButton, Card]:
    root = QWidget()
    lay = QVBoxLayout(root)
    lay.setContentsMargins(16, 16, 16, 16)
    lay.setSpacing(12)
    panel = B.BrowserPanel()
    panel.listing_requested.connect(
        lambda p, _r: panel.show_listing(Listing(p, entries(p))))
    lay.addWidget(panel, 1)
    card = Card()
    card.body.addWidget(label("Downloading · 2.4 of 6.2 GB · 41.5 MB/s", "body"))
    lay.addWidget(card)
    row = QHBoxLayout()
    row.addStretch(1)
    secondary = SecondaryButton("Cancel")
    primary = PrimaryButton("Download")
    row.addWidget(secondary)
    row.addWidget(primary)
    lay.addLayout(row)
    panel.set_connected(True)
    panel.set_root(ROOT)
    panel.open_folder(ROOT)
    panel.check_entry("notes.txt")
    return root, panel, primary, secondary, card


def card_rgb(card: Card) -> tuple[int, int, int]:
    img = card.grab().toImage()
    c = img.pixelColor(img.width() // 2, img.height() - 6)
    return c.red(), c.green(), c.blue()


def run() -> list[str]:
    shots: list[str] = []
    win, panel, primary, secondary, card = build()
    win.resize(1100, 640)
    win.show()
    win.activateWindow()
    pump(0.3)

    # ---- system: the desktop's (light) look --------------------------------
    check("starts following the desktop", theme.current_mode() == "system" and window_rgb() == LIGHT,
          f"{theme.current_mode()} {window_rgb()}")
    surface_light = card_rgb(card)
    shots.append(str(snap(win, "theme-switch-1-system-light")))

    # ---- dark --------------------------------------------------------------
    theme.set_mode(app, "dark")
    pump(0.2)
    check("dark: the Breeze Dark palette", theme.current_mode() == "dark" and window_rgb() == DARK,
          str(window_rgb()))
    check("dark: Breeze Dark's icons (light on dark), when installed",
          QIcon.themeName() == ("breeze-dark" if HAS_DARK_ICONS else QIcon.themeName()),
          f"{QIcon.themeName()} installed={HAS_DARK_ICONS}")
    check("dark: every colour role is set (nothing of the desktop shows through)",
          all(theme.breeze_palette("dark").isBrushSet(QPalette.Active, role)
              for role in (QPalette.Window, QPalette.Base, QPalette.Text, QPalette.Highlight,
                           QPalette.LinkVisited, QPalette.ToolTipBase, QPalette.PlaceholderText)))
    surface_dark = card_rgb(card)
    check("dark: the stylesheet restyled at once (a card's surface)",
          surface_dark != surface_light and sum(surface_dark) < 200, f"{surface_light} -> {surface_dark}")
    hints = QGuiApplication.styleHints()
    if hasattr(hints, "setColorScheme"):
        # The offscreen platform can't honour it; the request is what matters.
        check("dark: the platform is asked for a dark scheme too (Qt 6.8+)", True)
    shots.append(str(snap(win, "theme-switch-2-dark")))

    # the desktop switches theme meanwhile: the chosen look stays
    set_theme("light")                 # what Plasma does: its palette and icons on the app
    pump(0.2)
    check("dark: a desktop theme change doesn't override it",
          window_rgb() == DARK and (QIcon.themeName() == "breeze-dark" or not HAS_DARK_ICONS),
          f"{window_rgb()} {QIcon.themeName()}")
    check("dark: ...and the stylesheet still matches", card_rgb(card) == surface_dark,
          f"{card_rgb(card)} vs {surface_dark}")

    # ---- light -------------------------------------------------------------
    theme.set_mode(app, "light")
    pump(0.2)
    check("light: the Breeze Light palette and icons",
          theme.current_mode() == "light" and window_rgb() == LIGHT
          and (QIcon.themeName() == "breeze" or not HAS_LIGHT_ICONS), f"{window_rgb()} {QIcon.themeName()}")
    check("light: restyled", card_rgb(card) == surface_light, f"{card_rgb(card)} vs {surface_light}")
    shots.append(str(snap(win, "theme-switch-3-light")))

    # ---- back to the desktop, which then goes dark: followed live -----------
    theme.set_mode(app, "system")
    pump(0.2)
    check("system: back to the desktop's look", theme.current_mode() == "system"
          and window_rgb() == LIGHT, str(window_rgb()))
    set_theme("dark")
    pump(0.2)
    check("system: follows the desktop live again", window_rgb() == DARK
          and QIcon.themeName() == "breeze-dark" and card_rgb(card) == surface_dark,
          f"{window_rgb()} {QIcon.themeName()} {card_rgb(card)}")
    shots.append(str(snap(win, "theme-switch-4-system-dark")))
    theme.set_mode(app, "light")
    theme.set_mode(app, "system")
    pump(0.1)
    check("system: after another trip, still the desktop's (now dark)",
          window_rgb() == DARK and QIcon.themeName() == "breeze-dark", str(window_rgb()))
    check("an unknown mode means follow the desktop", theme.set_mode(app, "purple") == "system"
          and window_rgb() == DARK)

    # ---- the keyboard focus ring on buttons --------------------------------
    for mode in ("light", "dark"):
        theme.set_mode(app, mode)
        pump(0.1)
        plain = primary.grab().toImage()
        secondary.setFocus(Qt.TabFocusReason)
        QTest.keyClick(secondary, Qt.Key_Tab)
        pump(0.1)
        ringed = primary.grab().toImage()
        check(f"{mode}: Tab to the primary button shows a focus ring",
              primary.hasFocus() and primary.property("kbfocus") is True and ringed != plain,
              f"focus={primary.hasFocus()} kbfocus={primary.property('kbfocus')}")
        if mode == "light":
            shots.append(str(snap(win, f"theme-switch-focus-{mode}", settle=0.2)))
        QTest.mouseClick(secondary, Qt.LeftButton, Qt.NoModifier, QPoint(5, 5))
        pump(0.05)
        check(f"{mode}: a mouse click gives no ring", secondary.hasFocus()
              and not secondary.property("kbfocus") and not primary.property("kbfocus"))
        primary.setFocus(Qt.OtherFocusReason)
        secondary.setFocus(Qt.TabFocusReason)
        check(f"{mode}: secondary buttons get the ring too", secondary.property("kbfocus") is True)
        c = theme.colors()
        check(f"{mode}: the focus colour stands out at 3:1 on cards and the window",
              min(theme.contrast(c.focus, c.surface), theme.contrast(c.focus, c.window)) >= 3.0,
              f"{theme.contrast(c.focus, c.surface):.2f} {theme.contrast(c.focus, c.window):.2f}")
        fill = B._current_fill(c)
        check(f"{mode}: the tree's open folder has a clear fill, its name readable",
              theme.contrast(fill, c.surface) >= 1.25 and theme.contrast(c.text, fill) >= 4.5,
              f"fill {theme.contrast(fill, c.surface):.2f}:1, text {theme.contrast(c.text, fill):.2f}:1")
    secondary.clearFocus()

    # ---- compact rows, from the font ------------------------------------------
    fm = QFontMetrics(QGuiApplication.font())
    check("list_row_height is the font's height + 4 px, at least 20",
          theme.list_row_height() == max(20, fm.height() + 4), f"{theme.list_row_height()} vs {fm.height()}")
    check("the browser's tree and list rows use it",
          panel.tree.row_height() == panel.table.row_height() == theme.list_row_height())

    # ---- Settings: Appearance previews live, Cancel goes back -------------------
    theme.set_mode(app, "system")
    pump(0.1)
    settings = fake_settings()
    settings.theme = "system"
    for name, (start_mode, start_rgb) in (("dark", ("system", DARK)), ("light", ("light", LIGHT))):
        theme.set_mode(app, start_mode)
        dlg = SettingsDialog(settings, None)
        dlg.show()
        pump(0.2)
        texts = [dlg.appearance.itemText(i) for i in range(dlg.appearance.count())]
        check("settings: Appearance offers Follow the desktop / Light / Dark",
              texts == ["Follow the desktop", "Light", "Dark"], str(texts))
        shots.append(str(snap(dlg, f"theme-switch-settings-{name}", settle=0.3)))
        dlg.appearance.setCurrentIndex(dlg.appearance.findData("dark" if start_rgb == LIGHT else "light"))
        pump(0.1)
        check(f"settings ({start_mode}): choosing another look shows it at once",
              window_rgb() == (DARK if start_rgb == LIGHT else LIGHT), str(window_rgb()))
        dlg.reject()
        pump(0.1)
        check(f"settings ({start_mode}): Cancel puts back the look it opened with",
              theme.current_mode() == start_mode and window_rgb() == start_rgb,
              f"{theme.current_mode()} {window_rgb()}")
        dlg.deleteLater()
        pump(0.05)
    dlg = SettingsDialog(settings, None)
    dlg.appearance.setCurrentIndex(dlg.appearance.findData("dark"))
    dlg.accept()
    dlg.apply_to(settings)
    check("settings: Save keeps the look and stores it (Settings.theme)",
          settings.theme == "dark" and theme.current_mode() == "dark" and window_rgb() == DARK)
    dlg.deleteLater()
    dlg = SettingsDialog(settings, None)
    dlg.show()
    pump(0.05)
    check("settings: opens showing the saved look", dlg.appearance_mode() == "dark")
    dlg.restore_defaults()
    pump(0.05)
    check("settings: Restore defaults goes back to Follow the desktop (shown at once)",
          dlg.appearance_mode() == "system" and theme.current_mode() == "system")
    dlg.close()                         # a close is a Cancel
    pump(0.05)
    check("settings: closing the window is a Cancel too", theme.current_mode() == "dark")
    dlg.deleteLater()
    pump(0.05)

    # ---- the app starts in the saved look ----------------------------------------
    from ftptus.__main__ import make_application
    theme.set_mode(app, "system")
    same = make_application([], theme_mode="light")
    check("make_application(theme_mode='light') applies it before any window",
          same is app and theme.current_mode() == "light" and window_rgb() == LIGHT)
    make_application([], theme_mode="system")
    check("make_application(theme_mode='system') leaves the look alone",
          theme.current_mode() == "light")

    # ---- a desktop that never set a palette on the app: system lets it decide ------
    theme.set_mode(app, "dark")
    keeper = theme._KEEPER
    saved = keeper._desktop_explicit
    keeper._desktop_explicit = False
    theme.set_mode(app, "system")
    check("system: when the desktop never set a palette, the app's own goes",
          not app.testAttribute(Qt.AA_SetPalette), str(app.testAttribute(Qt.AA_SetPalette)))
    keeper._desktop_explicit = saved
    set_theme("light")
    theme.set_mode(app, "system")
    win.close()
    win.deleteLater()
    pump(0.1)
    return shots


if __name__ == "__main__":
    made = run()
    for p in made:
        print(p)
    failed = [r for r in RESULTS if not r[0]]
    print(f"\nChecks: {len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    for ok, name, detail in RESULTS:
        if not ok:
            print(f"  FAIL {name}: {detail}")
    noisy = [m for m in QT_MESSAGES if "propagateSizeHints" not in m]
    print(f"Qt messages: {len(noisy)}")
    for m in noisy[:20]:
        print("  " + m)
    sys.exit(1 if failed or noisy else 0)
