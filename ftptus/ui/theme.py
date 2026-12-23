"""The visual language: spacing, type, colour roles and the app stylesheet.

Colours come from the live palette, so the app follows the desktop theme
(Breeze Dark, Breeze Light or anything else), including a switch while it is
running.  set_mode() can instead keep the app light or dark whatever the
desktop does ("Appearance" in Settings).  Native controls keep their native
look; widgets opt in to the extra styling with a `role` property (see
set_role), never by restyling every QPushButton or QFrame in the app.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QFileInfo, QObject, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QIcon, QPalette
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

# ---- spacing: dense, a 2 px grid -------------------------------------------
# The room goes to files.  Hairlines separate areas; margins only keep text
# off an edge.  Heights come from the font (control_height, list_row_height),
# so larger text still gets the room it needs.
XS, S, M, L, XL, XXL = 4, 6, 8, 12, 16, 24
RADIUS = 6         # cards, notes and dialogs' panels
RADIUS_SM = 4      # buttons, chips, inputs
BAR_HEIGHT = 6     # progress bars
SCROLL_BAR = 10    # a scroll bar's gutter; its thumb is 4 px slimmer

# Breeze's own status colours (KDE colour scheme Positive/Neutral/Negative).
_SUCCESS = QColor(39, 174, 96)
_WARNING = QColor(246, 116, 0)
_DANGER = QColor(218, 68, 83)


def mix(a: QColor, b: QColor, t: float) -> QColor:
    """Blend a towards b by t (0..1)."""
    return QColor(
        round(a.red() + (b.red() - a.red()) * t),
        round(a.green() + (b.green() - a.green()) * t),
        round(a.blue() + (b.blue() - a.blue()) * t),
    )


def luminance(c: QColor) -> float:
    """WCAG relative luminance."""
    def ch(v: int) -> float:
        v = v / 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(c.red()) + 0.7152 * ch(c.green()) + 0.0722 * ch(c.blue())


def contrast(a: QColor, b: QColor) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def readable_fill(fill: QColor, text: QColor, target: float = 4.5) -> QColor:
    """Darken (or lighten, for dark text) a fill until `text` on it is readable."""
    out = QColor(fill)
    lighten = luminance(text) < 0.18
    for _ in range(12):
        if contrast(out, text) >= target:
            break
        out = out.lighter(108) if lighten else out.darker(108)
    return out


def _visible(colour: QColor, backgrounds, target: float = 3.0) -> QColor:
    """`colour`, darkened (on light backgrounds) or lightened (on dark ones)
    until it stands out at `target`:1 against every one of them: what a
    keyboard focus ring needs to be seen."""
    out = QColor(colour)
    dark = all(luminance(bg) < 0.18 for bg in backgrounds)
    for _ in range(16):
        if min(contrast(out, bg) for bg in backgrounds) >= target:
            break
        out = out.lighter(110) if dark else out.darker(110)
    return out


@dataclass(frozen=True)
class Colors:
    is_dark: bool
    window: QColor        # window background
    surface: QColor       # cards
    surface_hover: QColor
    sunken: QColor        # list wells, panel backgrounds
    border: QColor        # hairlines around cards and inputs
    text: QColor
    muted: QColor         # secondary text, still readable
    accent: QColor        # the desktop's highlight colour
    accent_text: QColor   # text on accent
    accent_soft: QColor   # tinted backgrounds: selection, info notes
    success: QColor
    warning: QColor
    danger: QColor
    track: QColor         # empty part of a progress bar
    disabled_fill: QColor # a disabled primary button: keeps its shape on any surface
    primary: QColor       # primary button fill: the accent, made readable under its text
    focus: QColor         # keyboard focus rings: the accent, at 3:1 on cards and the window

    def tint(self, colour: QColor, strength: float = 0.16) -> QColor:
        """A soft background in the given colour, e.g. behind a status pill."""
        return mix(self.surface, colour, strength)


_COLORS: dict[int, Colors] = {}       # palette.cacheKey() -> Colors
_COLORS_MAX = 32


def colors(palette: QPalette | None = None) -> Colors:
    """The app's colours for `palette` (default: the application's).

    Painting asks for these in every paintEvent and list cell, so they are
    worked out once per palette (QPalette.cacheKey() changes whenever a
    palette does).  Treat the result as read-only: copy a QColor before
    changing it."""
    p = palette or QGuiApplication.palette()
    key = p.cacheKey()
    found = _COLORS.get(key)
    if found is None:
        found = _colors(p)
        if len(_COLORS) >= _COLORS_MAX:
            _COLORS.pop(next(iter(_COLORS)))
        _COLORS[key] = found
    return found


def _colors(p: QPalette) -> Colors:
    window = p.color(QPalette.Window)
    text = p.color(QPalette.WindowText)
    base = p.color(QPalette.Base)
    accent = p.color(QPalette.Highlight)
    dark = window.lightness() < 128
    white, black = QColor(255, 255, 255), QColor(0, 0, 0)

    surface = mix(window, white, 0.05) if dark else base
    sunken = mix(window, black, 0.16) if dark else mix(window, black, 0.025)
    # Secondary text: the theme's placeholder grey, nudged toward the text
    # colour until it reads at 4.5:1 on every surface it sits on.  (Breeze
    # Light's grey is only ~3.5:1 on a panel.)
    muted = p.color(QPalette.PlaceholderText)
    for _ in range(20):
        if min(contrast(muted, bg) for bg in (window, surface, sunken)) >= 4.5:
            break
        muted = mix(muted, text, 0.08)
    return Colors(
        is_dark=dark,
        window=window,
        surface=surface,
        surface_hover=mix(surface, text, 0.07),
        sunken=sunken,
        border=mix(window, text, 0.16 if dark else 0.13),
        text=text,
        muted=muted,
        accent=accent,
        accent_text=p.color(QPalette.HighlightedText),
        accent_soft=mix(surface, accent, 0.22 if dark else 0.14),
        success=_SUCCESS,
        warning=_WARNING,
        danger=_DANGER,
        track=mix(surface, text, 0.13 if dark else 0.10),
        # Darker than both the window and a `panel` surface, so a disabled
        # button never melts into the bar behind it (an issue in Breeze Light).
        disabled_fill=mix(mix(window, black, 0.16) if dark else mix(window, black, 0.025),
                          text, 0.13 if dark else 0.09),
        primary=readable_fill(accent, p.color(QPalette.HighlightedText)),
        focus=_visible(accent, (window, surface)),
    )


def font(kind: str = "body") -> QFont:
    """title / heading / strong / body / caption, relative to the system font."""
    f = QFont(QGuiApplication.font())
    pt = f.pointSizeF() if f.pointSizeF() > 0 else 10.0
    if kind == "title":
        f.setPointSizeF(pt * 1.5)
        f.setWeight(QFont.DemiBold)
    elif kind == "heading":
        f.setPointSizeF(pt * 1.18)
        f.setWeight(QFont.DemiBold)
    elif kind == "strong":
        f.setWeight(QFont.DemiBold)
    elif kind == "caption":
        f.setPointSizeF(max(8.0, pt * 0.9))
    return f


def list_row_height(font_: QFont | None = None) -> int:
    """The height of one row in a file list: compact and from the font (its
    height plus 4 px, 22 px with the usual 10 pt font), so every list in the
    app keeps the same rhythm and grows with a bigger font."""
    fm = QFontMetrics(font_ if font_ is not None else QGuiApplication.font())
    return max(20, fm.height() + 4)


def control_height(font_: QFont | None = None) -> int:
    """The height of a button, a path box or a search box (26 px with the
    usual 10 pt font): one figure, so a row of them lines up."""
    fm = QFontMetrics(font_ if font_ is not None else QGuiApplication.font())
    return max(24, fm.height() + 8)


def set_role(widget: QWidget, role: str) -> QWidget:
    """Opt a widget in to one of the stylesheet roles below."""
    if widget.property("role") == role:
        return widget
    widget.setProperty("role", role)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    return widget


def _rgb(c: QColor) -> str:
    return f"rgb({c.red()}, {c.green()}, {c.blue()})"


def _readable_on(colour: QColor, background: QColor, toward: QColor,
                 target: float = 4.5) -> QColor:
    """`colour` blended toward `toward` just enough to read on `background`."""
    for step in range(11):
        out = mix(colour, toward, step / 10)
        if contrast(out, background) >= target:
            return out
    return QColor(toward)


def stylesheet(c: Colors) -> str:
    """Rules keyed on the `role` property; unroled widgets stay native."""
    return f"""
QFrame[role="masthead"] {{
    background: {_rgb(c.surface)};
    border: none;
    border-bottom: 1px solid {_rgb(c.border)};
}}
QPushButton[role="server-switch"] {{
    background: {_rgb(c.window)};
    border: 1px solid {_rgb(c.border)};
    border-radius: {RADIUS_SM}px;
}}
QPushButton[role="server-switch"]:hover {{ background: {_rgb(c.accent_soft)}; }}
QPushButton[role="server-switch"]:focus {{ border: 2px solid {_rgb(c.focus)}; }}
QPushButton[role="server-switch"]:disabled {{ background: transparent; border: none; }}
QFrame[role="card"] {{
    background: {_rgb(c.surface)};
    border: 1px solid {_rgb(c.border)};
    border-radius: {RADIUS}px;
}}
QFrame[role="pane"] {{
    background: {_rgb(c.surface)};
    border: none;
    border-top: 1px solid {_rgb(c.border)};
    border-bottom: 1px solid {_rgb(c.border)};
}}
QFrame[role="card"][hovered="true"] {{ background: {_rgb(c.surface_hover)}; }}
QFrame[role="panel"] {{
    background: {_rgb(c.sunken)};
    border: 1px solid {_rgb(c.border)};
    border-radius: {RADIUS}px;
}}
QFrame[role="note"] {{
    background: {_rgb(c.accent_soft)};
    border: none;
    border-radius: {RADIUS_SM}px;
}}
QFrame[role="note-warning"] {{
    background: {_rgb(c.tint(c.warning, 0.18))};
    border: none;
    border-radius: {RADIUS_SM}px;
}}
QFrame[role="note-danger"] {{
    background: {_rgb(c.tint(c.danger, 0.18))};
    border: none;
    border-radius: {RADIUS_SM}px;
}}
QFrame[role="toast"] {{
    background: {_rgb(mix(c.surface, c.accent, 0.12))};
    border: 1px solid {_rgb(mix(c.border, c.accent, 0.45))};
    border-radius: {RADIUS_SM}px;
}}
QFrame[role="toast-warning"] {{
    background: {_rgb(c.tint(c.warning, 0.16))};
    border: 1px solid {_rgb(mix(c.border, c.warning, 0.55))};
    border-radius: {RADIUS_SM}px;
}}
QFrame[role="toast-danger"] {{
    background: {_rgb(c.tint(c.danger, 0.16))};
    border: 1px solid {_rgb(mix(c.border, c.danger, 0.55))};
    border-radius: {RADIUS_SM}px;
}}
QPushButton[role="toast-action"] {{
    background: transparent;
    border: none;
    padding: 2px 6px;
    font-weight: 600;
    color: {_rgb(_readable_on(c.accent, mix(c.surface, c.accent, 0.12), c.text))};
}}
QPushButton[role="toast-action"]:hover {{ text-decoration: underline; }}
QFrame[role="divider"] {{ background: {_rgb(c.border)}; border: none; }}
QLabel[role="muted"] {{ color: {_rgb(c.muted)}; }}
QLabel[role="danger"] {{ color: {_rgb(_readable_on(c.danger, c.window, c.text))}; }}
QLabel[role="success"] {{ color: {_rgb(_readable_on(c.success, c.window, c.text))}; }}
QLabel[role="warning"] {{ color: {_rgb(_readable_on(c.warning, c.window, c.text))}; }}

QPushButton[role="primary"] {{
    background: {_rgb(c.primary)};
    color: {_rgb(c.accent_text)};
    border: none;
    border-radius: {RADIUS_SM}px;
    padding: 3px 12px;
    font-weight: 600;
}}
QPushButton[role="primary"][kbfocus="true"] {{
    border: 2px solid {_rgb(c.text)};
    padding: 1px 10px;
}}
QPushButton[role="primary"]:hover {{ background: {_rgb(readable_fill(c.primary.lighter(106), c.accent_text))}; }}
QPushButton[role="primary"]:pressed {{ background: {_rgb(readable_fill(c.primary.darker(112), c.accent_text))}; }}
QPushButton[role="primary"]:disabled {{
    background: {_rgb(c.disabled_fill)};
    color: {_rgb(c.muted)};
}}
QPushButton[role="secondary"] {{
    background: {_rgb(c.surface)};
    color: {_rgb(c.text)};
    border: 1px solid {_rgb(c.border)};
    border-radius: {RADIUS_SM}px;
    padding: 3px 10px;
}}
QPushButton[role="secondary"][kbfocus="true"] {{
    border: 2px solid {_rgb(c.focus)};
    padding: 2px 9px;
}}
QPushButton[role="secondary"]:hover {{ background: {_rgb(c.surface_hover)}; }}
QPushButton[role="secondary"]:disabled {{ color: {_rgb(c.muted)}; }}

QToolButton[role="subtle"], QToolButton[role="chip"] {{
    background: transparent;
    border: none;
    border-radius: {RADIUS_SM}px;
    padding: 4px;
    color: {_rgb(c.text)};
}}
QToolButton[role="chip"] {{ padding: 2px 4px; }}
QToolButton[role="subtle"]:hover, QToolButton[role="chip"]:hover {{
    background: {_rgb(c.surface_hover)};
}}
QToolButton[role="subtle"]:pressed, QToolButton[role="chip"]:pressed {{
    background: {_rgb(c.accent_soft)};
}}
QToolButton[role="toggle"] {{
    background: transparent;
    border: none;
    border-radius: {RADIUS_SM}px;
    padding: 4px;
}}
QToolButton[role="toggle"]:hover {{ background: {_rgb(c.surface_hover)}; }}
QToolButton[role="toggle"]:checked {{ background: {_rgb(c.accent_soft)}; }}
QToolButton[role="toggle"]:checked:hover {{ background: {_rgb(mix(c.accent_soft, c.text, 0.06))}; }}
QToolButton[role="tab"] {{
    background: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    padding: 3px 6px;
    color: {_rgb(c.muted)};
}}
QToolButton[role="tab"]:hover, QToolButton[role="tab"]:focus {{
    background: {_rgb(c.surface_hover)};
    color: {_rgb(c.text)};
}}
QToolButton[role="tab"]:checked {{
    border-bottom: 2px solid {_rgb(c.focus)};
    color: {_rgb(c.text)};
    font-weight: 600;
}}
QToolButton[role="chip"][current="true"] {{ font-weight: 600; }}
QToolButton[role="subtle"]:disabled, QToolButton[role="chip"]:disabled {{
    color: {_rgb(c.muted)};
}}
QToolButton[role="subtle"]::menu-indicator {{ image: none; width: 0; }}
{_scroll_bars(c)}"""


def _scroll_bars(c: Colors) -> str:
    """Slim scroll bars everywhere: a rounded thumb in a gutter the colour of
    what it scrolls, no arrows and no track.  Breeze's own take 21 px, a tenth of a narrow
    pane.  The thumb stands out at 3:1 and fills the gutter under the pointer."""
    surfaces = (c.surface, c.window, c.sunken)
    thumb = next((t for t in (mix(c.surface, c.text, n / 20) for n in range(6, 21))
                  if min(contrast(t, bg) for bg in surfaces) >= 3.0), c.text)
    hot = mix(thumb, c.text, 0.35)
    return f"""
QScrollBar {{ background: {_rgb(c.surface)}; border: none; margin: 0; }}
QScrollArea QScrollBar {{ background: {_rgb(c.window)}; }}
QScrollBar:vertical {{ width: {SCROLL_BAR}px; }}
QScrollBar:horizontal {{ height: {SCROLL_BAR}px; }}
QScrollBar::handle {{ background: {_rgb(thumb)}; border-radius: 3px; margin: 2px; }}
QScrollBar::handle:vertical {{ min-height: 28px; }}
QScrollBar::handle:horizontal {{ min-width: 28px; }}
QScrollBar::handle:hover, QScrollBar::handle:pressed {{
    background: {_rgb(hot)}; border-radius: 4px; margin: 1px;
}}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QAbstractScrollArea::corner {{ background: transparent; border: none; }}
"""


# ---- light, dark, or follow the desktop ---------------------------------------
MODES = ("system", "light", "dark")      # the values of Settings.theme

# KDE's Breeze Light and Breeze Dark colour schemes (BreezeLight.colors and
# BreezeDark.colors), so a light or dark look chosen in the app is the
# desktop's own wherever the app runs, without reading the scheme files.
_BREEZE = {
    "light": dict(window=(239, 240, 241), window_text=(35, 38, 41), base=(255, 255, 255),
                  alternate=(247, 247, 247), text=(35, 38, 41), button=(252, 252, 252),
                  button_text=(35, 38, 41), selection=(61, 174, 233),
                  selection_text=(255, 255, 255), tooltip=(247, 247, 247),
                  tooltip_text=(35, 38, 41), inactive=(112, 125, 138),
                  link=(41, 128, 185), visited=(155, 89, 182)),
    "dark": dict(window=(32, 35, 38), window_text=(252, 252, 252), base=(20, 22, 24),
                 alternate=(29, 31, 34), text=(252, 252, 252), button=(41, 44, 48),
                 button_text=(252, 252, 252), selection=(61, 174, 233),
                 selection_text=(252, 252, 252), tooltip=(41, 44, 48),
                 tooltip_text=(252, 252, 252), inactive=(161, 169, 177),
                 link=(29, 153, 243), visited=(155, 89, 182)),
}
_ICON_THEMES = {"light": "breeze", "dark": "breeze-dark"}


def breeze_palette(name: str) -> QPalette:
    """The Breeze Light ("light") or Breeze Dark ("dark") palette, with
    every colour role set, so nothing of another theme shows through."""
    s = _BREEZE["dark" if name == "dark" else "light"]

    def q(key: str) -> QColor:
        return QColor(*s[key])

    pal = QPalette()
    button = q("button")
    roles = {
        QPalette.Window: q("window"),
        QPalette.WindowText: q("window_text"),
        QPalette.Base: q("base"),
        QPalette.AlternateBase: q("alternate"),
        QPalette.Text: q("text"),
        QPalette.Button: button,
        QPalette.ButtonText: q("button_text"),
        QPalette.Highlight: q("selection"),
        QPalette.HighlightedText: q("selection_text"),
        QPalette.ToolTipBase: q("tooltip"),
        QPalette.ToolTipText: q("tooltip_text"),
        QPalette.PlaceholderText: q("inactive"),
        QPalette.Link: q("link"),
        QPalette.LinkVisited: q("visited"),
        QPalette.BrightText: QColor(255, 255, 255),
        QPalette.Light: button.lighter(150),
        QPalette.Midlight: button.lighter(125),
        QPalette.Mid: button.darker(130),
        QPalette.Dark: button.darker(160),
        QPalette.Shadow: QColor(0, 0, 0),
    }
    if hasattr(QPalette, "Accent"):                    # Qt 6.6 and later
        roles[QPalette.Accent] = q("selection")
    for role, colour in roles.items():
        pal.setColor(QPalette.All, role, colour)
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, role, q("inactive"))
    return pal


def icon_theme_exists(name: str) -> bool:
    """Is the icon theme `name` installed where Qt looks for icon themes?"""
    return any(QFileInfo(f"{base}/{name}/index.theme").exists()
               for base in QIcon.themeSearchPaths())


_KEYBOARD_FOCUS = (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason)


class _Keeper(QObject):
    """One application-wide event filter that

    * rebuilds the stylesheet whenever the palette changes, so everything
      styled from it follows a theme switch while the app runs;
    * keeps a light or dark look chosen in the app in place when the desktop
      changes its theme meanwhile (the desktop may set its own palette on
      the app, as Plasma does);
    * remembers what the desktop provides (palette, icon theme), so
      "Follow the desktop" can go back to it;
    * marks a primary or secondary button that the keyboard moved to
      (`kbfocus`), so it shows a focus ring that a mouse click doesn't.
    """

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self._app = app
        self.mode = "system"
        self.busy = False            # this module is changing the palette itself
        self._queued = False
        self._forced: QPalette | None = None
        self._reapplied: list[float] = []
        self._icon_paths = list(QIcon.themeSearchPaths())
        self._icons_pinned = self._app_set_icon_theme()
        self._remember_desktop()
        hints = QGuiApplication.styleHints()
        if hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(self._desktop_changed)

    @staticmethod
    def _app_set_icon_theme() -> bool:
        """Did the app (rather than the desktop) choose the icon theme?  Then
        "Follow the desktop" puts that name back; otherwise it lets the
        desktop's own theme show again, and follow it live."""
        name, paths = QIcon.themeName(), list(QIcon.themeSearchPaths())
        QIcon.setThemeName("")          # changes nothing unless the app had set one
        pinned = QIcon.themeName() != name or list(QIcon.themeSearchPaths()) != paths
        if pinned:
            QIcon.setThemeSearchPaths(paths)
            QIcon.setThemeName(name)
        return pinned

    def _remember_desktop(self) -> None:
        app = self._app
        self._desktop_palette = QPalette(app.palette())
        self._desktop_explicit = app.testAttribute(Qt.AA_SetPalette)
        if self.mode == "system":
            self._desktop_icons = QIcon.themeName()

    # -- the filter ------------------------------------------------------------
    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt naming
        etype = event.type()
        if etype == QEvent.ApplicationPaletteChange:
            if obj is self._app:
                self._palette_changed()
        elif etype == QEvent.FocusIn or etype == QEvent.FocusOut:
            if isinstance(obj, QPushButton):
                self._focus_ring(obj, etype == QEvent.FocusIn
                                 and event.reason() in _KEYBOARD_FOCUS)
        return False

    @staticmethod
    def _focus_ring(button: QPushButton, on: bool) -> None:
        if button.property("role") not in ("primary", "secondary"):
            return
        if bool(button.property("kbfocus")) != on:
            button.setProperty("kbfocus", on)
            style = button.style()
            style.unpolish(button)
            style.polish(button)

    def _palette_changed(self) -> None:
        if not self.busy:
            if self.mode == "system":
                self._remember_desktop()
            elif self._forced is not None and self._app.palette() != self._forced:
                self._remember_desktop()      # the desktop switched theme meanwhile
                self._queue_reapply()
        restyle(self._app)

    def _desktop_changed(self, *_args) -> None:
        if not self.busy and self.mode != "system":
            self._queue_reapply()

    def _queue_reapply(self) -> None:
        if not self._queued:
            self._queued = True
            # After whatever the desktop is doing has finished.
            QTimer.singleShot(0, self, self._reapply)

    def _reapply(self) -> None:
        self._queued = False
        if self.mode == "system":
            return
        now = time.monotonic()
        self._reapplied = [t for t in self._reapplied if now - t < 2.0] + [now]
        if len(self._reapplied) > 5:
            return                      # something keeps fighting back: don't loop
        self.force(self.mode)
        restyle(self._app)

    # -- switching -------------------------------------------------------------
    def force(self, mode: str) -> None:
        """Light or dark, whatever the desktop does."""
        app = self._app
        self.busy = True
        try:
            name = _ICON_THEMES[mode]
            # Without Breeze Dark's light icons, dark icons on a dark window
            # would all but vanish: then the desktop's icons stay.
            if QIcon.themeName() != name and icon_theme_exists(name):
                QIcon.setThemeName(name)
            app.setPalette(breeze_palette(mode))
            self._forced = QPalette(app.palette())
        finally:
            self.busy = False

    def follow_desktop(self) -> None:
        """Back to the palette and icons the desktop provides, following its
        changes again."""
        app = self._app
        self.busy = True
        try:
            if self._icons_pinned:
                if QIcon.themeName() != self._desktop_icons:
                    QIcon.setThemeName(self._desktop_icons)
            else:
                QIcon.setThemeName("")
                if list(QIcon.themeSearchPaths()) != self._icon_paths:
                    QIcon.setThemeSearchPaths(self._icon_paths)
            # An empty palette resolves entirely to the desktop's and keeps
            # doing so when it changes; a palette the app itself had set at
            # the start (the previews do) is put back as it was.
            app.setPalette(self._desktop_palette if self._desktop_explicit else QPalette())
            self._forced = None
        finally:
            self.busy = False
        self._remember_desktop()


_KEEPER: _Keeper | None = None


def _keeper(app: QApplication) -> _Keeper:
    global _KEEPER
    if _KEEPER is None:
        _KEEPER = _Keeper(app)
        app.installEventFilter(_KEEPER)
    return _KEEPER


def _request_color_scheme(mode: str) -> None:
    """Tell the platform too (Qt 6.8+): native parts such as macOS's
    controls and title bars follow it.  "system" lets the desktop decide."""
    hints = QGuiApplication.styleHints()
    if mode == "system":
        if hasattr(hints, "unsetColorScheme"):
            hints.unsetColorScheme()
        elif hasattr(hints, "setColorScheme"):
            hints.setColorScheme(Qt.ColorScheme.Unknown)
    elif hasattr(hints, "setColorScheme"):
        hints.setColorScheme(Qt.ColorScheme.Dark if mode == "dark" else Qt.ColorScheme.Light)


def set_mode(app: QApplication | None = None, mode: str = "system") -> str:
    """Show the app light ("light"), dark ("dark") or as the desktop does
    ("system", also for anything unknown).  Light and dark use Breeze's
    colours and, when installed, its matching icons, and stay when the
    desktop changes theme; "system" goes back to what the desktop provides
    and follows it live.  Everything styled from the palette restyles at
    once.  Returns the mode now in use."""
    app = app or QApplication.instance()
    mode = mode if mode in MODES else "system"
    keeper = _keeper(app)
    keeper.mode = mode
    keeper.busy = True
    try:
        _request_color_scheme(mode)
    finally:
        keeper.busy = False
    if mode == "system":
        keeper.follow_desktop()
    else:
        keeper.force(mode)
    restyle(app)
    return mode


def current_mode() -> str:
    """"system", "light" or "dark": what set_mode() last chose."""
    return _KEEPER.mode if _KEEPER is not None else "system"


def restyle(app: QApplication) -> None:
    """Build the stylesheet from the palette in use now."""
    sheet = stylesheet(colors(app.palette()))
    if app.styleSheet() != sheet:
        app.setStyleSheet(sheet)


def apply(app: QApplication) -> None:
    """Install the stylesheet, and keep it in step with the desktop theme
    (or with the mode chosen through set_mode)."""
    _keeper(app)
    restyle(app)
