"""Shared building blocks.  Every screen is made from these, so the app reads
as one design: same cards, same buttons, same progress bars, same spacing."""
from __future__ import annotations

import html
import time

import shiboken6
from PySide6.QtCore import (
    QEasingCurve, QEvent, QObject, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal,
)
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QBoxLayout, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSplitter,
    QSplitterHandle, QStyle, QToolButton, QVBoxLayout, QWidget,
)

from . import theme
from .theme import BAR_HEIGHT, L, M, S, XS, colors, font, set_role

# A view that draws its own row highlight and focus ring sets this property:
# the style mustn't paint its own as well (ftptus/macos/style.py).
OWN_HIGHLIGHT = "ownHighlight"


# ---- icons ----------------------------------------------------------------
def icon(*names: str, fallback: QStyle.StandardPixmap | None = None) -> QIcon:
    """First available theme icon (Breeze on KDE), else a Qt standard icon."""
    for name in names:
        ic = QIcon.fromTheme(name)
        if not ic.isNull():
            return ic
    if fallback is not None:
        from PySide6.QtWidgets import QApplication
        return QApplication.style().standardIcon(fallback)
    return QIcon()


def tinted(icon_: QIcon, colour: QColor, size: int = 16, dpr: float = 1.0) -> QPixmap:
    """`icon_` drawn in one colour (its shape kept, its own colours dropped),
    so a monochrome symbol reads on any fill, e.g. the accent of a primary
    button in either theme."""
    px = icon_.pixmap(QSize(size, size), dpr)
    if px.isNull():
        return px
    out = QPixmap(px.size())
    out.setDevicePixelRatio(px.devicePixelRatio())
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.drawPixmap(0, 0, px)
    p.setCompositionMode(QPainter.CompositionMode_SourceIn)
    p.fillRect(out.rect(), colour)
    p.end()
    return out


# ---- text -----------------------------------------------------------------
# Remote names are chosen by anyone and can be anything a filesystem allows,
# including text that looks like HTML ('<img src="file:///dev/zero">.mkv').
# Qt guesses "rich text" for labels and tooltips, so every label that may show
# a name is plain text, and every tooltip that may hold one goes through
# plain_tooltip() (tooltips have no plain-text mode).
def plain_tooltip(text: str) -> str:
    """Tooltip markup that shows `text` exactly as written: never as rich
    text, line breaks and spaces kept.  "" stays "" (no tooltip)."""
    if not text:
        return ""
    return '<p style="white-space:pre-wrap">' + html.escape(text) + "</p>"


# Dialogs and menus on their way out (let_go): id -> the Python object.
_LEAVING: dict[int, QObject] = {}


def let_go(widget: QObject) -> None:
    """Have Qt delete a dialog or menu that is done with, as deleteLater(),
    and keep its Python object until it has.

    Most of them sit in reference cycles (a lambda that names the dialog).
    Dropped as they are, Python's garbage collector destroys their widgets on
    whichever thread it happens to run, often the connection's: a crash."""
    key = id(widget)
    _LEAVING[key] = widget
    widget.destroyed.connect(lambda *_: _LEAVING.pop(key, None))
    widget.deleteLater()


class ElidedLabel(QLabel):
    """A label that shortens itself with '…' to fit, showing all on hover.

    Middle elision by default, so long file names keep their start and their
    episode number / extension: 'Some.Show…S01E01…GROUP.mkv'.  Always plain
    text.
    """

    def __init__(self, text: str = "", parent: QWidget | None = None,
                 mode: Qt.TextElideMode = Qt.ElideMiddle) -> None:
        super().__init__(parent)
        self._full = ""
        self._mode = mode
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 - Qt naming
        self._full = text or ""
        self.setToolTip(plain_tooltip(self._full))
        self._refit()

    def fullText(self) -> str:  # noqa: N802
        return self._full

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._refit()

    def changeEvent(self, event) -> None:  # noqa: N802
        from PySide6.QtCore import QEvent
        if event.type() == QEvent.FontChange and hasattr(self, "_full"):
            self._refit()             # setFont() after construction
            self.updateGeometry()
        super().changeEvent(event)

    def _refit(self) -> None:
        width = max(10, self.width())
        super().setText(self.fontMetrics().elidedText(self._full, self._mode, width))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(20, super().minimumSizeHint().height())

    def sizeHint(self) -> QSize:  # noqa: N802
        full = getattr(self, "_full", "")
        return QSize(self.fontMetrics().horizontalAdvance(full) + 4,
                     super().sizeHint().height())


def label(text: str = "", kind: str = "body", role: str | None = None,
          wrap: bool = False, parent: QWidget | None = None, rich: bool = False) -> QLabel:
    """A label in one of the type styles: title/heading/strong/body/caption.

    Plain text unless `rich` (then every inserted value must be escaped)."""
    lab = QLabel(parent)
    lab.setTextFormat(Qt.RichText if rich else Qt.PlainText)
    lab.setText(text)
    lab.setFont(font(kind))
    lab.setWordWrap(wrap)
    if role:
        set_role(lab, role)
    return lab


# ---- surfaces -------------------------------------------------------------
class TransferTarget(ElidedLabel):
    """The destination beside an enabled action, when there's room for it."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent=parent)
        set_role(self, "muted")
        self.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.hide()

    def fit(self, path: str, left: int, right: int) -> None:
        # Don't show a fragment which could be mistaken for another destination.
        w = right - left
        if not path or w < self.fontMetrics().horizontalAdvance("To …/Downloads"):
            self.hide()
            return
        self.setGeometry(left, 0, w, self.parentWidget().height())
        text = f"To {path}"
        if text != self.fullText():
            self.setText(text)
            self.setAccessibleName(text)
        self.show()


_SCALED: dict[tuple, QPixmap] = {}


def paint_entry_icon(p: QPainter, ic: QIcon, rect: QRect, folder: bool) -> None:
    """A row's icon.  Breeze draws a folder this small as a grey outline, so
    folders are its colourful one scaled down: folders and files are told
    apart at a glance.  Scaled once per icon, theme and screen."""
    if not folder:
        inner = QRect(0, 0, 16, 16)
        inner.moveCenter(rect.center())
        ic.paint(p, inner)
        return
    dpr = p.device().devicePixelRatioF()
    key = (ic.cacheKey(), QIcon.themeName(), QGuiApplication.palette().cacheKey(),
           rect.width(), dpr)
    pm = _SCALED.get(key)
    if pm is None:
        if len(_SCALED) > 32:
            _SCALED.clear()
        side = round(rect.width() * dpr)
        pm = ic.pixmap(QSize(48, 48), dpr)
        pm = pm.scaled(side, side, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        pm.setDevicePixelRatio(dpr)
        _SCALED[key] = pm
    p.drawPixmap(rect.topLeft(), pm)


class PaneTitle(QWidget):
    """Whose files a pane shows ("[icon] Server"), at the start of its path
    row.  Short of room only the icon stays; the name is still its tooltip
    and what a screen reader says."""

    def __init__(self, text: str, icon_names: tuple[str, ...],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._names = icon_names
        self._compact = False
        lay = QHBoxLayout(self)
        lay.setContentsMargins(XS, 0, S, 0)
        lay.setSpacing(S)
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(16, 16)
        self.title = label(text, "strong")
        lay.addWidget(self.icon_label, 0, Qt.AlignVCenter)
        lay.addWidget(self.title, 0, Qt.AlignVCenter)
        self.setAccessibleName(text)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        self._draw_icon()

    def full_width(self) -> int:
        """How wide it is with its name."""
        return XS + 16 + S + self.title.sizeHint().width() + S

    def is_compact(self) -> bool:
        return self._compact

    def set_compact(self, on: bool) -> None:
        if on != self._compact:
            self._compact = on
            self.title.setVisible(not on)
            self.setToolTip(self.title.text() if on else "")

    def _draw_icon(self) -> None:
        self.icon_label.setPixmap(icon(*self._names).pixmap(QSize(16, 16),
                                                            self.devicePixelRatioF()))

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().changeEvent(event)
        if event.type() in (QEvent.PaletteChange, QEvent.StyleChange) \
                and hasattr(self, "icon_label"):
            self._draw_icon()


class Card(QFrame):
    """A rounded surface.  `hoverable` lightens it under the pointer."""

    def __init__(self, parent: QWidget | None = None, hoverable: bool = False,
                 padding: int = L, spacing: int = S) -> None:
        super().__init__(parent)
        set_role(self, "card")
        self._hoverable = hoverable
        self.setProperty("hovered", False)
        self.body = QVBoxLayout(self)
        edge = max(0, padding - 2)
        self.body.setContentsMargins(padding, edge, padding, edge)
        self.body.setSpacing(spacing)

    def enterEvent(self, event) -> None:  # noqa: N802
        if self._hoverable:
            self._set_hover(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._hoverable:
            self._set_hover(False)
        super().leaveEvent(event)

    def _set_hover(self, on: bool) -> None:
        self.setProperty("hovered", on)
        self.style().unpolish(self)
        self.style().polish(self)


class Note(QFrame):
    """A soft-tinted strip with an icon and a sentence: info / warning / danger.

    Plain text unless `rich`; a rich note must html.escape() every value it
    shows (names, paths, error messages)."""

    STACK_UNDER = 560              # narrower than this: buttons under the words

    def __init__(self, text: str = "", kind: str = "info",
                 parent: QWidget | None = None, rich: bool = False) -> None:
        super().__init__(parent)
        self._body: QBoxLayout | None = None         # add_buttons
        lay = QHBoxLayout(self)
        lay.setContentsMargins(M, XS, M, XS)
        lay.setSpacing(S)
        self._icon = QLabel()
        self._icon.setFixedSize(18, 18)
        self.text = QLabel()
        self.text.setTextFormat(Qt.RichText if rich else Qt.PlainText)
        self.text.setText(text)
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self._icon, 0, Qt.AlignTop)
        lay.addWidget(self.text, 1)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self.set_kind(kind)

    def changeEvent(self, event) -> None:  # noqa: N802
        # Re-fetch the icon when the theme changes (light and dark icon sets).
        from PySide6.QtCore import QEvent
        if event.type() in (QEvent.PaletteChange, QEvent.StyleChange):
            self._load_icon()
        super().changeEvent(event)

    def _load_icon(self) -> None:
        # Qt can deliver palette/style events while __init__ is still running.
        if not hasattr(self, "_icon"):
            return
        ic = {"info": icon("dialog-information", "help-about"),
              "warning": icon("dialog-warning"),
              "danger": icon("dialog-error")}[getattr(self, "_kind", "info")]
        self._icon.setPixmap(ic.pixmap(18, 18))

    def set_kind(self, kind: str) -> None:
        self._kind = kind
        role = {"info": "note", "warning": "note-warning", "danger": "note-danger"}[kind]
        set_role(self, role)
        self._load_icon()

    def set_text(self, text: str) -> None:
        self.text.setText(text)

    def add_buttons(self, *buttons: QPushButton) -> None:
        """Buttons beside the sentence, or below it in a narrow window."""
        row = QHBoxLayout()
        row.setSpacing(XS)
        for button in buttons:
            row.addWidget(button)
        row.addStretch(0)
        self._body = QBoxLayout(QBoxLayout.LeftToRight)
        self._body.setSpacing(S)
        lay = self.layout()
        lay.removeWidget(self.text)
        self._body.addWidget(self.text, 1)
        self._body.addLayout(row)
        lay.addLayout(self._body, 1)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._body is not None:
            self._body.setDirection(QBoxLayout.TopToBottom if event.size().width()
                                    < self.STACK_UNDER else QBoxLayout.LeftToRight)


class Toast(Note):
    """A short message that floats over the bottom of an area instead of
    taking a place in a layout, so nothing on screen moves when it comes and
    goes: icon, sentence (plain text), an optional action and a close button.

    The owner places it (place) and shows it (show_message); it hides by
    itself after a while, but not while the pointer is on it."""

    action_clicked = Signal()

    MAX_W = 640

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("", "info", parent)
        self.setAttribute(Qt.WA_StyledBackground)
        lay = self.layout()
        lay.setContentsMargins(M, XS, XS, XS)
        self.action = QPushButton()
        set_role(self.action, "toast-action")
        self.action.setCursor(Qt.PointingHandCursor)
        self.action.setFocusPolicy(Qt.NoFocus)       # it goes by itself; never in the Tab order
        self.action.clicked.connect(self._on_action)
        self.action.hide()
        self.close_button = IconButton(icon("window-close", "dialog-close"), "Dismiss")
        self.close_button.setIconSize(QSize(14, 14))
        self.close_button.setFocusPolicy(Qt.NoFocus)
        self.close_button.clicked.connect(self.dismiss)
        lay.addWidget(self.action, 0, Qt.AlignVCenter)
        lay.addWidget(self.close_button, 0, Qt.AlignTop)
        self.text.setTextInteractionFlags(Qt.NoTextInteraction)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.dismiss)
        self._ms = 0
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(18)
        shadow.setOffset(0, 3)
        shadow.setColor(QColor(0, 0, 0, 70))
        self.setGraphicsEffect(shadow)
        self.hide()

    def set_kind(self, kind: str) -> None:
        self._kind = kind
        set_role(self, {"info": "toast", "warning": "toast-warning",
                        "danger": "toast-danger"}[kind])
        self._load_icon()

    def show_message(self, text: str, kind: str = "info", seconds: float = 6,
                     action: str = "") -> None:
        """Show `text` for `seconds` (longer for a long sentence), with an
        action link when `action` names one (action_clicked)."""
        self.set_kind(kind)
        self.set_text(text)
        self.setAccessibleName(text)
        self.action.setText(action.replace("&", "&&"))
        self.action.setVisible(bool(action))
        # About 15 letters a second, so a long sentence stays long enough to read.
        self._ms = int(max(seconds, len(text) / 15) * 1000)
        self._timer.start(self._ms)
        self.show()
        self.raise_()

    def place(self, area) -> None:
        """Centre it at the bottom of `area` (a QRect in the parent's
        coordinates), as wide as its words need, never wider than MAX_W."""
        lay = self.layout()
        room = max(160, min(self.MAX_W, area.width() - 2 * L))
        # On one line when it fits: the words' own width plus the icon, the
        # action, the close button and the margins.
        words = self.text.fontMetrics().horizontalAdvance(self.text.text()) + 4
        chrome = lay.sizeHint().width() - self.text.sizeHint().width()
        width = min(room, max(240, words + chrome))
        height = lay.totalHeightForWidth(width) if lay.hasHeightForWidth() \
            else lay.sizeHint().height()
        self.setGeometry(area.center().x() - width // 2, area.bottom() - height - S,
                         width, height)
        self.raise_()

    def dismiss(self) -> None:
        self._timer.stop()
        self.hide()

    def remaining_ms(self) -> int:
        return self._timer.remainingTime() if self._timer.isActive() else 0

    def _on_action(self) -> None:
        self.dismiss()
        self.action_clicked.emit()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()                 # being read: stay
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self.isVisible():
            self._timer.start(max(2000, self._ms // 2))
        super().leaveEvent(event)


class Divider(QFrame):
    def __init__(self, parent: QWidget | None = None, vertical: bool = False) -> None:
        super().__init__(parent)
        set_role(self, "divider")
        if vertical:
            self.setFixedWidth(1)
        else:
            self.setFixedHeight(1)


class _SplitHandle(QSplitterHandle):
    """A divide the person can drag: always a hairline, so it can be found,
    and a thicker accent bar while the pointer is on it or dragging it."""

    def __init__(self, orientation, parent: "Splitter") -> None:
        super().__init__(orientation, parent)
        self.setAttribute(Qt.WA_Hover)
        if parent.tooltip:
            self.setToolTip(parent.tooltip)

    def enterEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        super().mouseReleaseEvent(event)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = colors(self.palette())
        inset = self.splitter().inset
        across = self.orientation() == Qt.Horizontal     # side-by-side panes: a vertical line
        long_side = self.height() if across else self.width()
        mid = (self.width() if across else self.height()) // 2
        hot = self.underMouse()
        thick, start = (3, mid - 1) if hot else (1, mid)
        length_start = inset + (XS if hot else 0)
        length = max(0, long_side - 2 * length_start)
        p = QPainter(self)
        rect = (QRect(start, length_start, thick, length) if across
                else QRect(length_start, start, length, thick))
        p.fillRect(rect, c.focus if hot else c.border)
        p.end()


class Splitter(QSplitter):
    """QSplitter whose handles always show where to drag (see _SplitHandle).
    `inset` keeps the line clear of the window's side margins."""

    def __init__(self, orientation, parent: QWidget | None = None, *, inset: int = 0,
                 tooltip: str = "") -> None:
        super().__init__(orientation, parent)
        self.inset = inset
        self.tooltip = tooltip

    def createHandle(self) -> QSplitterHandle:  # noqa: N802
        return _SplitHandle(self.orientation(), self)


# ---- buttons --------------------------------------------------------------
class PrimaryButton(QPushButton):
    """The one main action on a screen: accent-filled."""

    def __init__(self, text: str, icon_: QIcon | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        set_role(self, "primary")
        self.setCursor(Qt.PointingHandCursor)
        if icon_ is not None:
            self.setIcon(icon_)
        self.setMinimumHeight(theme.control_height())


def choose_folder(parent: QWidget | None, title: str, start: str) -> str:
    """The desktop's folder dialog: a folder's path, an smb:// address when
    the person picked a share (KDE's dialog lets them browse Network; the
    window opens it through kio-fuse), or "" when cancelled."""
    from PySide6.QtCore import QUrl
    from PySide6.QtWidgets import QFileDialog
    url = QFileDialog.getExistingDirectoryUrl(
        parent, title, QUrl.fromLocalFile(start) if start else QUrl(),
        QFileDialog.ShowDirsOnly, ["file", "smb"])
    if url.isEmpty():
        return ""
    if url.isLocalFile():
        return url.toLocalFile()
    return url.toString(QUrl.PrettyDecoded) if url.scheme().lower() == "smb" else ""


class ActionButton(PrimaryButton):
    """A pane's main action (Download, Upload): accent-filled while it is
    *the* next step (set_primary(True)), a plain button otherwise, so only
    one primary action shows at a time.  Its icon is drawn in the button's
    text colour (the accent text on the fill), so it reads in both themes."""

    def __init__(self, text: str, icon_names: tuple[str, ...],
                 parent: QWidget | None = None) -> None:
        super().__init__(text, None, parent)
        self._names = tuple(icon_names)
        self._primary = True
        self.setIconSize(QSize(16, 16))
        self._retint()

    def is_primary(self) -> bool:
        return self._primary

    def set_primary(self, on: bool) -> None:
        on = bool(on)
        if on == self._primary:
            return
        self._primary = on
        set_role(self, "primary" if on else "secondary")
        self._retint()
        self.updateGeometry()

    def icon_colour(self) -> QColor:
        """The colour the icon is drawn in now (enabled)."""
        c = colors(self.palette())
        return c.accent_text if self._primary else c.text

    def _retint(self) -> None:
        base = icon(*self._names)
        if base.isNull():
            self.setIcon(QIcon())
            return
        c = colors(self.palette())
        dpr = self.devicePixelRatioF() if self.isVisible() else 1.0
        size = self.iconSize().width()
        ic = QIcon()
        for dpr_ in {1.0, dpr, 2.0}:
            ic.addPixmap(tinted(base, self.icon_colour(), size, dpr_), QIcon.Normal)
            ic.addPixmap(tinted(base, c.muted, size, dpr_), QIcon.Disabled)
        self.setIcon(ic)

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().changeEvent(event)
        if event.type() in (QEvent.PaletteChange, QEvent.StyleChange) \
                and hasattr(self, "_names"):
            self._retint()


class SecondaryButton(QPushButton):
    def __init__(self, text: str, icon_: QIcon | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        set_role(self, "secondary")
        self.setCursor(Qt.PointingHandCursor)
        if icon_ is not None:
            self.setIcon(icon_)
        self.setMinimumHeight(theme.control_height())


class IconButton(QToolButton):
    """A flat button: icon, optional text beside it, tooltip always."""

    def __init__(self, icon_: QIcon, tooltip: str, text: str = "",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        set_role(self, "subtle")
        self.setIcon(icon_)
        self.setIconSize(QSize(16, 16))
        self.setToolTip(tooltip)
        self.setAccessibleName(text or tooltip)
        self.setCursor(Qt.PointingHandCursor)
        self.setAutoRaise(True)
        if text:
            self.setText(text)
            self.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)


# ---- status ---------------------------------------------------------------
class StatusPill(QWidget):
    """A coloured dot (or spinner) and a short phrase.

    kinds: ok (green), busy (spinner), warn (orange), error (red), idle (grey)

    set_compact(True) keeps only the dot while all is well ("ok"); anything
    that needs reading keeps its words.
    """

    def __init__(self, text: str = "", kind: str = "idle",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._text = text
        self._kind = kind
        self._angle = 0
        self._compact = False
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._spin)
        self.setFont(font("strong"))
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.set_status(text, kind)

    def set_status(self, text: str, kind: str) -> None:
        self._text, self._kind = text, kind
        self.setAccessibleName(text)
        if kind == "busy" and self.isVisible():
            self._timer.start()
        else:
            self._timer.stop()
        self._sync_words()

    def text(self) -> str:
        return self._text

    def set_compact(self, on: bool) -> None:
        if on != self._compact:
            self._compact = on
            self._sync_words()

    def _sync_words(self) -> None:
        self.setToolTip("" if self.shows_words() else self._text)
        self.updateGeometry()
        self.update()

    def shows_words(self) -> bool:
        return not (self._compact and self._kind == "ok")

    def kind(self) -> str:
        return self._kind

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._kind == "busy":
            self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def _spin(self) -> None:
        self._angle = (self._angle + 12) % 360
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = self.fontMetrics()
        words = fm.horizontalAdvance(self._text) + S + 2 if self.shows_words() else 0
        return QSize(words + 12 + 2 * XS, theme.control_height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = colors(self.palette())
        tone = {"ok": c.success, "warn": c.warning, "error": c.danger,
                "busy": c.accent, "idle": c.muted}.get(self._kind, c.muted)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cy = self.height() / 2
        if self._kind == "busy":
            pen = QPen(tone, 2)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawArc(QRectF(XS + 1, cy - 5, 10, 10), -self._angle * 16, 270 * 16)
        else:
            p.setPen(Qt.NoPen)
            p.setBrush(tone)
            p.drawEllipse(QRectF(XS + 2, cy - 4, 8, 8))
        if self.shows_words():
            x = XS + 12 + S
            p.setPen(c.text)
            p.drawText(QRectF(x, 0, self.width() - x, self.height()),
                       Qt.AlignVCenter | Qt.AlignLeft, self._text)
        p.end()


class _SweepClock(QObject):
    """One ~30 fps timer for every "working on it" ProgressBar.

    Bars register while they sweep and are shown; each tick repaints only the
    ones with something on screen.  The sweep's position comes from the clock,
    so every bar moves in step and a bar that was scrolled away picks up where
    the others are."""

    INTERVAL_MS = 33
    SPEED = 0.75                  # sweep lengths per second (as at 60 fps before)

    _instance: "_SweepClock | None" = None

    @classmethod
    def get(cls) -> "_SweepClock":
        inst = cls._instance
        if inst is None or not shiboken6.isValid(inst):
            from PySide6.QtCore import QCoreApplication
            inst = cls._instance = cls(QCoreApplication.instance())
        return inst

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._bars: set[ProgressBar] = set()
        self._timer = QTimer(self)
        self._timer.setInterval(self.INTERVAL_MS)
        self._timer.timeout.connect(self._tick)

    @classmethod
    def position(cls) -> float:
        return (time.monotonic() * cls.SPEED) % 1.4

    def add(self, bar: "ProgressBar") -> None:
        self._bars.add(bar)
        if not self._timer.isActive():
            self._timer.start()

    def discard(self, bar: "ProgressBar") -> None:
        self._bars.discard(bar)
        if not self._bars:
            self._timer.stop()

    def is_driving(self, bar: "ProgressBar") -> bool:
        return bar in self._bars

    def _tick(self) -> None:
        for bar in list(self._bars):
            if not shiboken6.isValid(bar):
                self._bars.discard(bar)          # deleted without being hidden first
            elif not bar.visibleRegion().isEmpty():
                bar.update()
        if not self._bars:
            self._timer.stop()


class ProgressBar(QWidget):
    """A slim rounded bar that glides to its new value.

    value: 0..1, or None for "working on it" (an animated sweep).
    tone:  accent | success | warning | danger | muted

    Only a jump (more than GLIDE_MIN) glides; the small steps of a running
    download are drawn straight away, so a once-a-second tick costs one paint.
    """

    GLIDE_MIN = 0.02

    def __init__(self, parent: QWidget | None = None, height: int = BAR_HEIGHT) -> None:
        super().__init__(parent)
        self._shown = 0.0
        self._target: float | None = 0.0
        self._tone = "accent"
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._anim = QVariantAnimation(self)
        self._anim.valueChanged.connect(self._set_shown)
        self._anim.setDuration(450)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)

    def _set_shown(self, v: float) -> None:
        self._shown = v
        self.update()

    def set_value(self, value: float | None, animate: bool = True) -> None:
        if value is None:
            self._target = None
            self._anim.stop()
            if self.isVisible():
                _SweepClock.get().add(self)
            self.update()
            return
        value = max(0.0, min(1.0, float(value)))
        _SweepClock.get().discard(self)
        was_indeterminate = self._target is None
        self._target = value
        if self._anim.state() == QVariantAnimation.Running and self._anim.endValue() == value:
            return                            # already gliding there
        self._anim.stop()
        if (animate and not was_indeterminate and self.isVisible()
                and abs(value - self._shown) > self.GLIDE_MIN):
            self._anim.setStartValue(self._shown)
            self._anim.setEndValue(value)
            self._anim.start()
        else:
            self._set_shown(value)

    def value(self) -> float | None:
        return self._target

    def set_tone(self, tone: str) -> None:
        if tone != self._tone:
            self._tone = tone
            self.update()

    def tone(self) -> str:
        return self._tone

    def is_sweeping(self) -> bool:
        """True while the "working on it" sweep is being animated."""
        return _SweepClock.get().is_driving(self)

    def showEvent(self, event) -> None:  # noqa: N802
        if self._target is None:
            _SweepClock.get().add(self)
        super().showEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        _SweepClock.get().discard(self)       # nothing to animate while hidden
        super().hideEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = colors(self.palette())
        colour = {"accent": c.accent, "success": c.success, "warning": c.warning,
                  "danger": c.danger, "muted": c.muted}.get(self._tone, c.accent)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        rad = r.height() / 2
        p.setPen(Qt.NoPen)
        p.setBrush(c.track)
        p.drawRoundedRect(r, rad, rad)
        clip = QPainterPath()
        clip.addRoundedRect(r, rad, rad)
        p.setClipPath(clip)
        p.setBrush(colour)
        if self._target is None:
            seg = r.width() * 0.3
            x = (_SweepClock.position() - 0.3) * r.width()
            p.drawRoundedRect(QRectF(x, 0, seg, r.height()), rad, rad)
        elif self._shown > 0:
            w = max(r.height(), r.width() * self._shown)
            p.drawRoundedRect(QRectF(0, 0, w, r.height()), rad, rad)
        p.end()


class Spinner(QWidget):
    """A small turning arc for 'connecting…' / 'loading…'."""

    def __init__(self, size: int = 20, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._angle = 0
        self.setFixedSize(size, size)
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)

    def showEvent(self, event) -> None:  # noqa: N802
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def _tick(self) -> None:
        self._angle = (self._angle + 12) % 360
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = colors(self.palette())
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = self.width()
        pen = QPen(c.track, max(2.0, w / 9))
        p.setPen(pen)
        inset = pen.widthF()
        box = QRectF(inset, inset, w - 2 * inset, w - 2 * inset)
        p.drawEllipse(box)
        pen.setColor(c.accent)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawArc(box, -self._angle * 16, 100 * 16)
        p.end()


class EmptyState(QWidget):
    """Centred icon, title, sentence and an optional button."""

    action_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(L, theme.XL, L, theme.XL)
        lay.setSpacing(S)
        lay.addStretch(1)
        self._icon = QLabel()
        self._icon.setAlignment(Qt.AlignCenter)
        self._spinner = Spinner(28)
        self._spinner.hide()
        self.title = label("", "heading")
        self.title.setAlignment(Qt.AlignCenter)
        self.message = label("", "body", role="muted", wrap=True)
        self.message.setAlignment(Qt.AlignCenter)
        # A centred, word-wrapped label in a box layout is given its narrow
        # size hint and clips; let it take the width (up to a readable
        # measure) and centre the text inside it instead.
        self.message.setMinimumWidth(220)
        self.message.setMaximumWidth(460)
        message_row = QHBoxLayout()
        message_row.addStretch(1)
        message_row.addWidget(self.message, 20)
        message_row.addStretch(1)
        self.button = SecondaryButton("")
        self.button.clicked.connect(self.action_clicked.emit)
        self.button.hide()
        for w in (self._icon, self._spinner, self.title):
            lay.addWidget(w, 0, Qt.AlignHCenter)
        lay.addLayout(message_row)
        lay.addSpacing(XS)
        lay.addWidget(self.button, 0, Qt.AlignHCenter)
        lay.addStretch(1)

    def set_content(self, icon_: QIcon | None, title: str, message: str = "",
                    action: str | None = None, busy: bool = False) -> None:
        self._spinner.setVisible(busy)
        self._icon.setVisible(not busy and icon_ is not None)
        if icon_ is not None:
            self._icon.setPixmap(icon_.pixmap(48, 48))
        self.title.setText(title)
        self.message.setText(message)
        self.message.setVisible(bool(message))
        self.button.setVisible(bool(action))
        if action:
            self.button.setText(action)


def hbox(*widgets, spacing: int = S, margins: tuple = (0, 0, 0, 0)) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(spacing)
    lay.setContentsMargins(*margins)
    for w in widgets:
        if w is None:
            lay.addStretch(1)
        elif isinstance(w, int):
            lay.addSpacing(w)
        else:
            lay.addWidget(w)
    return lay


__all__ = [
    "Card", "Divider", "ElidedLabel", "EmptyState", "IconButton", "Note",
    "PrimaryButton", "ProgressBar", "SecondaryButton", "Spinner", "StatusPill",
    "hbox", "icon", "label", "plain_tooltip", "XS",
]
