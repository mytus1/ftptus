"""First-run setup and sign-in: the friendly front door to the server.

    SetupWizard        Welcome -> The server (first run), or one "Connection"
                       page later on.  Replaces ConnectDialog.  Signing in is
                       automatic (key first, password only if needed); the
                       "Always use my password" choice lives under Advanced.
    TrustServerDialog  The one-time "is this really the server?" check: one
                       fingerprint, with "Show all".  Replaces HostKeyDialog.
    PasswordPrompt     Asks for the server password, optionally saying why
                       and what went wrong.  Replaces PasswordDialog.
    KeyTipDialog       A gentle, optional tip from password to SSH key, with
                       the two commands to copy.  Replaces PasswordTipDialog.

Nothing in here touches the network or runs a program; the only outside
calls are the injectable `rclone_reader` / `rclone_lister`, which the wizard
uses to pre-fill details from the first rclone SFTP remote.

Everything shown is plain text unless a label is built with rich=True for
fixed wording; host and user names never become markup.
"""
from __future__ import annotations

import os
import re
import shlex
import sys
from collections.abc import Callable
from urllib.parse import unquote

from PySide6.QtCore import QEvent, QPointF, QRectF, QRegularExpression, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor, QFontDatabase, QGuiApplication, QIcon, QKeySequence, QPainter, QPen,
    QPixmap, QRegularExpressionValidator, QShortcut,
)
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLayout, QLineEdit, QPushButton, QRadioButton, QSizePolicy, QStackedWidget,
    QToolButton, QVBoxLayout, QWidget,
)

from .. import APP_TITLE, rclone_import
from ..config import DEFAULT_PORTS, PROTOCOL_LABELS, PROTOCOLS
from ..validation import (
    ANONYMOUS_USER, is_anonymous, is_safe_remote_path, is_valid_host, is_valid_password, is_valid_user,
)
from . import theme
from .theme import L, M, RADIUS, S, XL, XS, colors, font, set_role
from .widgets import (
    Card, ElidedLabel, IconButton, Note, PrimaryButton, SecondaryButton, icon, label,
)

DEFAULT_PORT = 22
EXAMPLE_HOST = "sftp.example.com"

# The connection types, in the order the picker lists them.
PROTOCOL_CHOICES = (
    ("sftp", "SFTP — secure, over SSH (recommended)"),
    ("ftps", "FTPS — FTP with encryption"),
    ("ftps-implicit", "FTPS with implicit encryption (port 990)"),
    ("ftp", "FTP — not encrypted"),
)
PLAIN_FTP_WARNING = ("Plain FTP isn't encrypted: your password and your files cross the "
                     "network as readable text. Use it only on a network you trust, or "
                     "choose FTPS if the server offers it.")
# What a pasted address's scheme says about the connection type.  "ftp://" is
# left to _scheme_protocol: it keeps an FTP choice and otherwise picks FTPS,
# so a pasted address never quietly turns encryption off.
_SCHEMES = {"sftp": "sftp", "ssh": "sftp", "ftpes": "ftps", "ftps": "ftps-implicit"}


def _scheme_protocol(text: str, current: str) -> str | None:
    """The connection type a pasted 'scheme://…' address asks for, if any."""
    m = re.match(r"^\s*([a-z][a-z0-9+.-]*)://", text or "", flags=re.I)
    if not m:
        return None
    scheme = m.group(1).lower()
    if scheme == "ftp":
        return current if current in ("ftps", "ftp") else "ftps"
    return _SCHEMES.get(scheme)


# ===========================================================================
# small local building blocks
# ===========================================================================
def _tinted(names: tuple[str, ...], colour: QColor) -> QIcon:
    """A monochrome theme icon recoloured to `colour`, so it reads on any
    background whatever the icon engine does (plain Qt doesn't recolour
    Breeze's symbolic icons for a dark palette)."""
    base = icon(*names)
    out = QIcon()
    for size in (16, 22, 24, 32):
        pm = base.pixmap(size, size)
        if pm.isNull():
            continue
        img = QPixmap(pm.size())
        img.setDevicePixelRatio(pm.devicePixelRatio())
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.drawPixmap(0, 0, pm)
        p.setCompositionMode(QPainter.CompositionMode_SourceIn)
        p.fillRect(img.rect(), colour)
        p.end()
        out.addPixmap(img)
    return out


def _luminance(c: QColor) -> float:
    def channel(v: int) -> float:
        v = v / 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * channel(c.red()) + 0.7152 * channel(c.green()) + 0.0722 * channel(c.blue())


def _contrast(a: QColor, b: QColor) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def readable(colour: QColor, background: QColor, target: float = 4.5) -> QColor:
    """`colour`, nudged darker (light theme) or lighter (dark theme) just
    enough to be easy to read as small text on `background`."""
    towards = QColor(0, 0, 0) if _luminance(background) > 0.18 else QColor(255, 255, 255)
    out = QColor(colour)
    t = 0.0
    while _contrast(out, background) < target and t < 1.0:
        t += 0.04
        out = theme.mix(colour, towards, t)
    return out


class _ErrorLabel(QLabel):
    """A friendly problem message under a field, in a danger red that stays
    readable on both themes (Breeze's red alone is too faint for small text)."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setFont(font("caption"))
        self.setWordWrap(True)
        self.setTextFormat(Qt.PlainText)
        self._sheet = ""
        self._recolour()

    def _recolour(self) -> None:
        c = colors(QGuiApplication.palette())
        colour = readable(c.danger, c.window)
        sheet = f"color: rgb({colour.red()}, {colour.green()}, {colour.blue()});"
        if sheet != self._sheet:          # setting it raises another change event
            self._sheet = sheet
            self.setStyleSheet(sheet)

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if (event.type() in (QEvent.PaletteChange, QEvent.StyleChange)
                and hasattr(self, "_sheet")):
            self._recolour()
        super().changeEvent(event)


def _mono_font():
    f = QFontDatabase.systemFont(QFontDatabase.FixedFont)
    body = font("body")
    if body.pointSizeF() > 0:
        f.setPointSizeF(body.pointSizeF())
    return f


def _quiet(button: QPushButton) -> QPushButton:
    """Enter always means the screen's primary button, never a focused one."""
    button.setAutoDefault(False)
    button.setDefault(False)
    return button


class _TintedButton(IconButton):
    """A flat icon button whose symbolic icon follows the text colour."""

    def __init__(self, icon_names: tuple[str, ...], tooltip: str, text: str = "",
                 parent: QWidget | None = None, tone: str = "text") -> None:
        super().__init__(QIcon(), tooltip, text, parent)
        self._names = icon_names
        self._tone = tone
        self._retint()

    def set_icon_names(self, names: tuple[str, ...], tone: str = "text") -> None:
        self._names, self._tone = names, tone
        self._retint()

    def _retint(self) -> None:
        if not hasattr(self, "_names"):
            return      # a palette event during construction
        c = colors(self.palette())
        self.setIcon(_tinted(self._names, getattr(c, self._tone, c.text)))

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.type() == QEvent.PaletteChange:
            self._retint()
        super().changeEvent(event)


class _CopyButton(_TintedButton):
    """"Copy" that briefly says "Copied" so people know it worked."""

    def __init__(self, text_to_copy: str, what: str, parent: QWidget | None = None) -> None:
        super().__init__(("edit-copy",), f"Copy {what}", "Copy", parent)
        self.setAccessibleName(f"Copy {what}")
        self._payload = text_to_copy
        self._reset = QTimer(self)
        self._reset.setSingleShot(True)
        self._reset.setInterval(1600)
        self._reset.timeout.connect(self._restore)
        self.clicked.connect(self._copy)

    def set_text_to_copy(self, text: str) -> None:
        self._payload = text

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self._payload)
        self.setText("Copied")
        self.set_icon_names(("checkmark", "dialog-ok-apply"), tone="success")
        self._reset.start()

    def _restore(self) -> None:
        self.setText("Copy")
        self.set_icon_names(("edit-copy",))


class _Badge(QWidget):
    """A soft tinted circle holding a full-colour icon: the dialog's mascot."""

    def __init__(self, icon_names: tuple[str, ...], diameter: int = 56,
                 tone: str = "accent", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._names = icon_names
        self._tone = tone
        self.setFixedSize(diameter, diameter)

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = colors(self.palette())
        fill = {"accent": theme.mix(c.surface, c.accent, 0.24 if c.is_dark else 0.17),
                "success": c.tint(c.success, 0.22 if c.is_dark else 0.16),
                "warning": c.tint(c.warning, 0.20)}.get(self._tone, c.accent_soft)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(fill)
        p.drawEllipse(QRectF(self.rect()))
        size = round(self.width() * 0.57)
        off = (self.width() - size) / 2
        p.drawPixmap(QPointF(off, off), icon(*self._names).pixmap(size, size))
        p.end()


class _Avatar(QWidget):
    """A round initial for an account, like a contact picture."""

    def __init__(self, name: str, diameter: int = 40, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(diameter, diameter)
        self.setFont(font("heading"))
        self.set_name(name)

    def set_name(self, name: str) -> None:
        letters = [ch for ch in (name or "").strip() if ch.isalnum()]
        self._initial = letters[0].upper() if letters else "?"
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = colors(self.palette())
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(c.accent)
        p.drawEllipse(QRectF(self.rect()))
        p.setPen(c.accent_text)
        p.drawText(QRectF(self.rect()), Qt.AlignCenter, self._initial)
        p.end()


class _JourneyArt(QWidget):
    """Welcome illustration: the server <--> this computer (files go both ways)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(156)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumWidth(320)

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = colors(self.palette())
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.NoPen)
        p.setBrush(theme.mix(c.surface, c.accent, 0.12 if c.is_dark else 0.07))
        p.drawRoundedRect(r, RADIUS, RADIUS)

        radius = 38
        cy = r.top() + 20 + radius
        gap = min(132.0, r.width() / 4)
        left = QPointF(r.center().x() - gap, cy)
        right = QPointF(r.center().x() + gap, cy)
        cap_font = font("caption")
        for centre, names, caption in (
            (left, ("computer", "computer-laptop"), "This computer"),
            (right, ("folder-cloud", "network-server"), "The server"),
        ):
            p.setPen(QPen(c.border, 1))
            p.setBrush(c.surface)
            p.drawEllipse(centre, radius, radius)
            p.drawPixmap(QPointF(centre.x() - 22, centre.y() - 22),
                         icon(*names).pixmap(44, 44))
            p.setPen(c.text)
            p.setFont(cap_font)
            p.drawText(QRectF(centre.x() - 80, centre.y() + radius + 8, 160, 20),
                       Qt.AlignHCenter | Qt.AlignTop, caption)

        # Two calm dotted paths, one each way (downloads come to this
        # computer, uploads go to the server), and a dot half-way with ↓↑.
        x0, x1 = left.x() + radius + 14, right.x() - radius - 14
        lane = 7.0                                   # each path's distance from the middle
        dots = QPen(c.accent, 2.4, Qt.CustomDashLine)
        dots.setDashPattern([0.01, 2.6])
        dots.setCapStyle(Qt.RoundCap)
        p.setPen(dots)
        p.drawLine(QPointF(x0, cy - lane), QPointF(x1 - 4, cy - lane))     # to the server
        p.drawLine(QPointF(x0 + 4, cy + lane), QPointF(x1, cy + lane))     # to this computer
        head = QPen(c.accent, 2.4)
        head.setCapStyle(Qt.RoundCap)
        head.setJoinStyle(Qt.RoundJoin)
        p.setPen(head)
        p.setBrush(Qt.NoBrush)
        top, bottom = cy - lane, cy + lane
        p.drawPolyline([QPointF(x1 - 6, top - 5.5), QPointF(x1, top), QPointF(x1 - 6, top + 5.5)])
        p.drawPolyline([QPointF(x0 + 6, bottom - 5.5), QPointF(x0, bottom),
                        QPointF(x0 + 6, bottom + 5.5)])
        mid = QPointF((x0 + x1) / 2, cy)
        p.setPen(Qt.NoPen)
        p.setBrush(c.accent)
        p.drawEllipse(mid, 16, 16)
        arrow = QPen(c.accent_text, 2.2)
        arrow.setCapStyle(Qt.RoundCap)
        arrow.setJoinStyle(Qt.RoundJoin)
        p.setPen(arrow)
        down, up = mid.x() - 4.5, mid.x() + 4.5
        p.drawLine(QPointF(down, mid.y() - 6), QPointF(down, mid.y() + 5.5))
        p.drawPolyline([QPointF(down - 3.5, mid.y() + 2), QPointF(down, mid.y() + 5.5),
                        QPointF(down + 3.5, mid.y() + 2)])
        p.drawLine(QPointF(up, mid.y() + 6), QPointF(up, mid.y() - 5.5))
        p.drawPolyline([QPointF(up - 3.5, mid.y() - 2), QPointF(up, mid.y() - 5.5),
                        QPointF(up + 3.5, mid.y() - 2)])
        p.end()


class _StepDots(QWidget):
    """'Where am I' dots for the first-run steps."""

    def __init__(self, count: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._count = count
        self._current = 0
        self.setFixedSize(count * 16 + 8, 20)

    def set_current(self, index: int) -> None:
        self._current = index
        self.setAccessibleName(f"Step {index + 1} of {self._count}")
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = colors(self.palette())
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        cy = self.height() / 2
        x = 4.0
        for i in range(self._count):
            if i == self._current:
                p.setBrush(c.accent)
                p.drawRoundedRect(QRectF(x, cy - 4, 18, 8), 4, 4)
                x += 18 + 6
            else:
                p.setBrush(theme.mix(c.track, c.muted, 0.35))
                p.drawEllipse(QRectF(x, cy - 4, 8, 8))
                x += 8 + 6
        p.end()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._count * 14 + 18, 20)


class _StepNumber(QWidget):
    """A numbered circle for step-by-step instructions."""

    def __init__(self, number: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._n = str(number)
        self.setFont(font("strong"))
        self.setFixedSize(24, 24)

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = colors(self.palette())
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(theme.mix(c.surface, c.accent, 0.24 if c.is_dark else 0.17))
        p.drawEllipse(QRectF(self.rect()))
        p.setPen(c.text)
        p.drawText(QRectF(self.rect()), Qt.AlignCenter, self._n)
        p.end()


class _LinkButton(QPushButton):
    """Looks like a link, behaves like a button (Tab + Space work)."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        _quiet(self)
        self.setFlat(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setStyleSheet(
            "QPushButton { color: palette(link); background: transparent; border: none;"
            f" padding: {XS}px {XS}px; font-weight: 600; }}"
            "QPushButton:hover, QPushButton:focus { text-decoration: underline; }"
        )


class _Expander(QToolButton):
    """'› Advanced' that opens and closes a section below it.

    Looks and reads like the Settings dialog's Expander (flat chevron + bold
    title, "Show/Hide …" tooltip); Tab goes from the title into its content.
    """

    def __init__(self, text: str, body: QWidget, parent: QWidget | None = None,
                 on_toggle: Callable[[], None] | None = None) -> None:
        super().__init__(parent)
        set_role(self, "subtle")
        self.setText(text)
        self.setFont(font("strong"))
        self.setCheckable(True)
        self.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.setIconSize(QSize(16, 16))
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAutoRaise(True)
        self.setAccessibleName(text)
        self._body = body
        self._on_toggle = on_toggle
        self._tab_order_set = False
        self._fix_tab_order()
        self._sync(False)
        self.toggled.connect(self._flip)

    def _fix_tab_order(self) -> None:
        """Put the content's controls right after the title in Tab order.

        Qt ignores (and warns about) setTabOrder between widgets in different
        windows, which is the case while this button is still unparented, so
        this runs again on first show, once both are in the same window.
        """
        if self._tab_order_set:
            return
        targets = [w for w in self._body.findChildren(QWidget)
                   if w.focusPolicy() & Qt.TabFocus and w.focusProxy() is None]
        if not targets or any(w.window() is not self.window() for w in targets):
            return
        prev = self
        for w in targets:
            QWidget.setTabOrder(prev, w)
            prev = w
        self._tab_order_set = True

    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self._fix_tab_order()
        super().showEvent(event)

    def _sync(self, open_: bool) -> None:
        self._body.setVisible(open_)
        if open_:
            self.setIcon(icon("arrow-down", "go-down"))
        elif self.layoutDirection() == Qt.RightToLeft:
            self.setIcon(icon("arrow-left", "go-previous"))
        else:
            self.setIcon(icon("arrow-right", "go-next"))
        what = self.text().lower()
        self.setToolTip(f"Hide {what}" if open_ else f"Show {what}")
        self.setAccessibleDescription("Expanded" if open_ else "Collapsed")

    def _flip(self, open_: bool) -> None:
        self._sync(open_)
        if self._on_toggle:
            self._on_toggle()


class _Field(QWidget):
    """Label above a line edit, with room for a friendly inline problem."""

    def __init__(self, caption: str, text: str = "", placeholder: str = "",
                 parent: QWidget | None = None, inline_error: bool = True) -> None:
        super().__init__(parent)
        self.caption = label(caption, "strong")
        self.edit = QLineEdit(text)
        self.edit.setPlaceholderText(placeholder)
        self.edit.setAccessibleName(caption)
        self.caption.setBuddy(self.edit)
        self.error = _ErrorLabel()
        self.error.hide()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(XS + 2)
        lay.addWidget(self.caption)
        lay.addWidget(self.edit)
        if inline_error:          # otherwise the caller places self.error
            lay.addWidget(self.error)
        self.edit.textEdited.connect(self._clear_error)

    def _clear_error(self, *_args) -> None:
        self.set_error("")

    def text(self) -> str:
        return self.edit.text().strip()

    def set_error(self, message: str) -> None:
        self.error.setText(message)
        self.error.setVisible(bool(message))
        self.edit.setAccessibleDescription(message)


class _CommandBox(QFrame):
    """A monospace command in a sunken well, with its own Copy button."""

    def __init__(self, command: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        set_role(self, "panel")
        self.text = QLabel()
        self.text.setTextFormat(Qt.PlainText)
        self.text.setText(command)
        self.text.setFont(_mono_font())
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.text.setAccessibleName(command)
        self.copy = _CopyButton(command, "command")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(M, XS, XS, XS)
        lay.setSpacing(S)
        lay.addWidget(self.text, 1)
        lay.addWidget(self.copy, 0, Qt.AlignVCenter)


class _PasswordEdit(QLineEdit):
    """Password field with a show/hide eye inside it (reachable with Tab)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setEchoMode(QLineEdit.Password)
        self.setMinimumHeight(34)
        self.toggle = _TintedButton(("password-show-on", "view-visible"), "Show password")
        self.toggle.setParent(self)
        self.toggle.setCheckable(True)
        self.toggle.setIconSize(QSize(16, 16))
        self.toggle.setCursor(Qt.ArrowCursor)
        self.toggle.toggled.connect(self._reveal)

    def _reveal(self, shown: bool) -> None:
        self.setEchoMode(QLineEdit.Normal if shown else QLineEdit.Password)
        tip = "Hide password" if shown else "Show password"
        self.toggle.setToolTip(tip)
        self.toggle.setAccessibleName(tip)
        self.toggle.set_icon_names(("password-show-off", "view-hidden") if shown
                                   else ("password-show-on", "view-visible"))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        side = self.height() - 8
        self.toggle.setFixedSize(side, side)
        self.toggle.move(self.width() - side - 4, (self.height() - side) // 2)
        self.setTextMargins(0, 0, side, 0)


# ===========================================================================
# dialog chrome shared by all four
# ===========================================================================
class _FriendlyDialog(QDialog):
    """Generous margins, a header, a body and a footer with one primary button.

    The dialog sizes itself to its content at a comfortable fixed width
    (`natural_width`), so wrapped sentences never get squeezed or clipped.
    """

    def __init__(self, parent: QWidget | None, natural_width: int) -> None:
        super().__init__(parent)
        self.setModal(True)
        self._natural_width = natural_width
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(XL, XL, XL, L + XS)
        self._outer.setSpacing(L)
        # Qt's default would pin the minimum height to every wrapped label's
        # narrowest-case height, leaving a slab of empty space; the dialog
        # manages its own minimum from height-for-width instead.
        self._outer.setSizeConstraint(QLayout.SetNoConstraint)

    def _content_height(self, width: int) -> int:
        lay = self.layout()
        if lay.hasHeightForWidth():
            return lay.totalHeightForWidth(width)
        return lay.totalSizeHint().height()

    def sizeHint(self) -> QSize:  # noqa: N802
        lay = self.layout()
        if lay is None:
            return QSize(self._natural_width, 200)
        w = max(self._natural_width, lay.totalMinimumSize().width())
        return QSize(w, self._content_height(w))

    def showEvent(self, event) -> None:  # noqa: N802
        # Never squeezed into an awkward column, and never below what the
        # content needs (a long command or fingerprint stays whole).
        lay = self.layout()
        if lay is not None:
            self.setMinimumWidth(max(lay.totalMinimumSize().width(),
                                     self._natural_width - 80))
            self._keep_content_visible()
        super().showEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._keep_content_visible()

    def _keep_content_visible(self) -> None:
        if self.layout() is None:
            return
        need = self._content_height(max(self.width(), self.minimumWidth()))
        if need != self.minimumHeight():
            self.setMinimumHeight(need)

    def _refit(self) -> None:
        """Grow or shrink to fit after a section opens or closes."""
        lay = self.layout()
        if lay is None:
            return
        lay.activate()
        w = max(self.width(), self.minimumWidth())
        need = self._content_height(w)
        self.setMinimumHeight(need)
        self.resize(w, need)

    @staticmethod
    def _header(icon_names: tuple[str, ...], title: str, subtitle: str = "",
                tone: str = "accent") -> tuple[QHBoxLayout, QLabel, QLabel]:
        badge = _Badge(icon_names, 56, tone)
        heading = label(title, "title", wrap=True)
        heading.setAccessibleName(title)
        sub = label(subtitle, "body", role="muted", wrap=True)     # plain: may hold a host
        # Only ever hide it here: showing a widget that has no parent yet makes
        # it a window of its own for a moment, which takes the focus.  It
        # becomes visible with the dialog it's put in.
        if not subtitle:
            sub.hide()
        words = QVBoxLayout()
        words.setSpacing(XS)
        words.addStretch(1)
        words.addWidget(heading)
        words.addWidget(sub)
        words.addStretch(1)
        row = QHBoxLayout()
        row.setSpacing(L)
        row.addWidget(badge, 0, Qt.AlignTop)
        row.addLayout(words, 1)
        return row, heading, sub

    @staticmethod
    def _footer(*items) -> QHBoxLayout:
        """None = stretch.  The PrimaryButton becomes the Enter button."""
        row = QHBoxLayout()
        row.setContentsMargins(0, XS, 0, 0)
        row.setSpacing(S)
        for item in items:
            if item is None:
                row.addStretch(1)
            elif isinstance(item, PrimaryButton):
                item.setDefault(True)
                item.setAutoDefault(True)
                row.addWidget(item)
            else:
                if isinstance(item, QPushButton):
                    _quiet(item)
                row.addWidget(item, 0, Qt.AlignVCenter)
        return row


def _is_kde() -> bool:
    """KDE Plasma: KWallet keeps passwords and Konsole is the terminal."""
    desktops = (os.environ.get("XDG_CURRENT_DESKTOP") or "").upper().split(":")
    return "KDE" in desktops or bool(os.environ.get("KDE_FULL_SESSION"))


def _paragraph(text: str, role: str | None = None, kind: str = "body",
               rich: bool = False) -> QLabel:
    """A wrapped sentence.  rich=True only for fixed wording with markup."""
    lab = label(text, kind, role=role, wrap=True, rich=rich)
    lab.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
    return lab


# ===========================================================================
# SetupWizard
# ===========================================================================
def _to_port(value, fallback=DEFAULT_PORT) -> int:
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        return int(fallback or DEFAULT_PORT)
    return port if 1 <= port <= 65535 else int(fallback or DEFAULT_PORT)


def _split_address(text: str) -> tuple[str, str, str, str]:
    """Split a server address, keeping a pasted start folder and IPv6 brackets.
    Discard embedded passwords. Sign-in has a separate masked field.
    """
    text = text.strip()
    text = re.sub(r"^[a-z][a-z0-9+.-]*://", "", text, flags=re.I)
    text = re.split(r"[?#]", text, maxsplit=1)[0]
    text, slash, folder = text.partition("/")
    user = ""
    if "@" in text:
        user, _, text = text.rpartition("@")
        user = user.partition(":")[0]
    port = ""
    m = re.fullmatch(r"(\[[^]]+\]|[^:]+):([0-9]{1,5})", text)
    if m:
        text, port = m.groups()
    return text.strip(), user.strip(), port, slash + folder


class SetupWizard(_FriendlyDialog):
    """First-run welcome plus 'The server' page; later just 'Connection'.

    Replaces ConnectDialog.  exec() returns Accepted only with valid details;
    then call apply_to(settings) and save.
    """

    def __init__(self, settings, parent: QWidget | None = None, first_run: bool = False,
                 rclone_reader: Callable[..., dict] | None = None,
                 rclone_lister: Callable[[], list[str]] | None = None) -> None:
        super().__init__(parent, natural_width=600)
        self._first_run = bool(first_run)
        # reader(name) -> details of that remote; reader() -> the first SFTP
        # remote's.  The lister names the SFTP remotes, so the card can say
        # which one was used; an injected reader is called with no name.
        self._reader = rclone_reader or rclone_import.read_remote
        if rclone_lister is None and rclone_reader is None:
            rclone_lister = getattr(rclone_import, "list_remotes", None)
        self._lister = rclone_lister
        self.remote_name = ""
        self.setWindowTitle(f"Welcome to {APP_TITLE}" if self._first_run
                            else f"Connection — {APP_TITLE}")

        host, user, port, self.source = self._initial_details(settings)

        self.stack = QStackedWidget()
        self.welcome_page = self._build_welcome() if self._first_run else None
        self.details_page = self._build_details(settings, host, user, port)
        if self.welcome_page is not None:
            self.stack.addWidget(self.welcome_page)
        self.stack.addWidget(self.details_page)
        self._outer.addWidget(self.stack, 1)

        self.back_button = SecondaryButton("Back")
        self.back_button.clicked.connect(self.go_back)
        self.dots = _StepDots(2)
        self.cancel_button = SecondaryButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.primary = PrimaryButton("Connect")
        self.primary.clicked.connect(self._primary_clicked)
        self._outer.addLayout(self._footer(
            self.back_button, self.dots, None, self.cancel_button, self.primary))
        QShortcut(QKeySequence.Back, self, activated=self.go_back)

        self._show_page(self.welcome_page or self.details_page)

    # ---- where the details come from ----------------------------------
    def _initial_details(self, settings) -> tuple[str, str, int, str]:
        port = _to_port(getattr(settings, "port", DEFAULT_PORT))
        protocol = getattr(settings, "protocol", "sftp")
        self.initial_protocol = protocol if protocol in PROTOCOLS else "sftp"
        if settings.host and settings.user:
            return settings.host, settings.user, port, "saved"
        try:
            if self._lister is not None:
                names = list(self._lister() or [])
                found = (self._reader(names[0]) or {}) if names else {}
                if found:
                    self.remote_name = names[0]
            else:
                found = self._reader() or {}
        except Exception:  # noqa: BLE001 - a missing/odd rclone must never block setup
            found = {}
        if found.get("host") or found.get("user"):
            if found.get("protocol") in PROTOCOLS:
                self.initial_protocol = found["protocol"]
            return (found.get("host") or settings.host or "",
                    found.get("user") or settings.user or "",
                    _to_port(found.get("port"), port), "rclone")
        return settings.host or "", settings.user or "", port, "none"

    # ---- pages ----------------------------------------------------------
    def _build_welcome(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(M)
        # The step is as tall as 'The server'; centre the welcome in it.
        lay.addStretch(1)
        lay.addWidget(_JourneyArt())
        lay.addSpacing(M)
        headline = label("Let's connect to the server", "title", wrap=True)
        headline.setAlignment(Qt.AlignHCenter)
        lay.addWidget(headline)
        intro = _paragraph(
            "Your computer is on the left and the server is on the right. "
            "Tick files or folders on either side to transfer them to the other.",
            role="muted")
        intro.setAlignment(Qt.AlignHCenter)
        intro.setContentsMargins(L, 0, L, 0)
        lay.addWidget(intro)
        lay.addStretch(1)
        lay.addSpacing(M)
        self.welcome_note = Note({
            "rclone": "Good news: we already found the server details, so this is quick.",
            "saved": "The server details are already saved, so this is quick.",
        }.get(self.source, "Have your server address and user name ready. "
                           "You can also paste a server address on the next screen."))
        lay.addWidget(self.welcome_note)
        return page

    def _build_details(self, settings, host: str, user: str, port: int) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(L)

        # header
        if self._first_run:
            title = "The server"
            subtitle = {
                "rclone": "We found your details. Check they look right, then connect.",
                "saved": "Check your details, then connect.",
            }.get(self.source, "Enter the server details, then connect.")
        else:
            title = "Connection"
            subtitle = "The server this app transfers files with."
        header, self.heading, self.subtitle = self._header(
            ("folder-cloud", "network-server"), title, subtitle)
        lay.addLayout(header)

        # -- the server: a summary card, or the fields
        self.summary = Card(padding=L, spacing=2)
        self.summary_title = ElidedLabel(f"{user} on {host}")
        self.summary_title.setFont(font("strong"))
        source_words = {"rclone": "Found on this computer",
                        "saved": "Saved on this computer"}.get(self.source, "")
        if self.source == "rclone" and self.remote_name:
            source_words += f" (“{self.remote_name}”)"     # which of several
        extra = []
        if self.initial_protocol != "sftp":
            extra.append(PROTOCOL_LABELS[self.initial_protocol])
        if port != DEFAULT_PORTS.get(self.initial_protocol, DEFAULT_PORT):
            extra.append(f"port {port}")
        if extra:
            tail = " · ".join(extra)
            source_words = f"{source_words} · {tail}" if source_words else tail[:1].upper() + tail[1:]
        self.summary_caption = label(source_words, "caption", role="muted")
        self.change_link = _LinkButton("Change details")
        self.change_link.setAccessibleName("Change server details")
        self.change_link.clicked.connect(self.show_fields)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(self.summary_title)
        words.addWidget(self.summary_caption)
        self.avatar = _Avatar(user)
        row = QHBoxLayout()
        row.setSpacing(M)
        row.addWidget(self.avatar, 0, Qt.AlignVCenter)
        row.addLayout(words, 1)
        row.addWidget(self.change_link, 0, Qt.AlignVCenter)
        self.summary.body.addLayout(row)
        lay.addWidget(self.summary)

        self.fields = QWidget()
        grid = QGridLayout(self.fields)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(M)
        grid.setVerticalSpacing(M)
        self.protocol_field = QWidget()
        pf = QVBoxLayout(self.protocol_field)
        pf.setContentsMargins(0, 0, 0, 0)
        pf.setSpacing(XS + 2)
        self.protocol_combo = QComboBox()
        for key, text in PROTOCOL_CHOICES:
            self.protocol_combo.addItem(text, key)
        self.protocol_combo.setCurrentIndex(
            [k for k, _t in PROTOCOL_CHOICES].index(self.initial_protocol))
        self.protocol_combo.setAccessibleName("Connection type")
        self.protocol_combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        protocol_caption = label("Connection type", "strong")
        protocol_caption.setBuddy(self.protocol_combo)
        pf.addWidget(protocol_caption)
        pf.addWidget(self.protocol_combo, 0, Qt.AlignLeft)
        self._protocol = self.initial_protocol
        self.address_field = _Field("Server address", host, f"e.g. {EXAMPLE_HOST}")
        self.user_field = _Field("User name", user, "The name you sign in with",
                                 inline_error=False)
        self.port_field = _Field("Port", str(port), str(DEFAULT_PORT), inline_error=False)
        self.port_field.edit.setValidator(
            QRegularExpressionValidator(QRegularExpression(r"\d{0,5}"), self.port_field.edit))
        self.port_field.setFixedWidth(120)
        self.port_field.setToolTip("Leave this at 22 unless your hosting provider "
                                   "gave you a different number.")
        # the user name and port share a row, so their messages go full width below it
        row_errors = QVBoxLayout()
        row_errors.setContentsMargins(0, 0, 0, 0)
        row_errors.setSpacing(XS)
        row_errors.addWidget(self.user_field.error)
        row_errors.addWidget(self.port_field.error)
        self.port_hint = _paragraph("", role="muted", kind="caption")
        grid.addWidget(self.protocol_field, 0, 0, 1, 2)
        grid.addWidget(self.address_field, 1, 0, 1, 2)
        grid.addWidget(self.user_field, 2, 0, Qt.AlignTop)
        grid.addWidget(self.port_field, 2, 1, Qt.AlignTop)
        grid.addLayout(row_errors, 3, 0, 1, 2)
        grid.addWidget(self.port_hint, 4, 0, 1, 2)
        grid.setColumnStretch(0, 1)
        lay.addWidget(self.fields)

        # the edit widgets, for callers and tests
        self.address = self.address_field.edit
        self.user = self.user_field.edit
        self.port = self.port_field.edit

        show_card = self.source in ("rclone", "saved") and bool(host and user)
        self.summary.setVisible(show_card)
        self.fields.setVisible(not show_card)

        # -- how signing in will go: no choice to make here (it's under Advanced)
        self.sign_in_note = Note("")
        lay.addWidget(self.sign_in_note)
        self.plain_ftp_note = Note(PLAIN_FTP_WARNING, "warning")
        lay.addWidget(self.plain_ftp_note)

        # -- advanced: how to sign in, and where to start
        self.advanced_box = QWidget()
        adv = QVBoxLayout(self.advanced_box)
        adv.setContentsMargins(L + XS, 0, 0, 0)
        adv.setSpacing(XS + 2)

        self.sign_in_title = sign_in_title = label("Sign in", "strong")
        self.auto_choice = QRadioButton(
            "Automatic — use my SSH key, or ask for my password (recommended)")
        self.password_choice = QRadioButton("Always use my password")
        self.key_choice = self.auto_choice          # the name callers knew before
        self.sign_in_group = QButtonGroup(self)
        for button in (self.auto_choice, self.password_choice):
            self.sign_in_group.addButton(button)
            button.toggled.connect(self._update_sign_in_note)
        use_password = getattr(settings, "auth_mode", "key") == "password"
        (self.password_choice if use_password else self.auto_choice).setChecked(True)
        adv.addWidget(sign_in_title)
        adv.addSpacing(2)
        adv.addWidget(self.auto_choice)
        adv.addWidget(self.password_choice)
        self.sign_in_gap = QWidget()
        self.sign_in_gap.setFixedHeight(M)
        adv.addWidget(self.sign_in_gap)

        self.folder_field = _Field("Start in this folder on the server",
                                   getattr(settings, "remote_root", "") or "",
                                   "Empty: the home folder")
        self.folder = self.folder_field.edit
        adv.addWidget(self.folder_field)
        adv.addWidget(_paragraph("The first folder you see after connecting. Leave it "
                                 "empty to start in your home folder.",
                                 role="muted", kind="caption"))
        self.advanced = _Expander("Advanced", self.advanced_box, on_toggle=self._refit_later)
        lay.addWidget(self.advanced, 0, Qt.AlignLeft)
        lay.addWidget(self.advanced_box)
        lay.addStretch(1)
        self.protocol_combo.currentIndexChanged.connect(self._on_protocol_changed)
        self.address.editingFinished.connect(self._tidy_address)
        self.user.textChanged.connect(self._update_sign_in_note)
        self._apply_protocol()
        # A changed sign-in choice shouldn't hide behind a closed section.
        if use_password and not self._first_run:
            self.advanced.setChecked(True)
        return page

    # ---- connection type -------------------------------------------------
    def protocol(self) -> str:
        return self.protocol_combo.currentData() or "sftp"

    def set_protocol(self, protocol: str) -> None:
        keys = [k for k, _t in PROTOCOL_CHOICES]
        if protocol in keys:
            self.protocol_combo.setCurrentIndex(keys.index(protocol))

    def _on_protocol_changed(self, *_args) -> None:
        old, new = self._protocol, self.protocol()
        if old == new:
            return
        # A port still at the old type's usual number follows the new type.
        if self.port_field.text() in ("", str(DEFAULT_PORTS[old])):
            self.port.setText(str(DEFAULT_PORTS[new]))
        self._protocol = new
        self.port_field.set_error("")
        self._apply_protocol()
        self._refit_later()

    def _apply_protocol(self) -> None:
        """Port hints, sign-in options and warnings for the chosen type."""
        protocol = self.protocol()
        usual = DEFAULT_PORTS[protocol]
        self.address.setPlaceholderText(
            "e.g. " + (EXAMPLE_HOST if protocol == "sftp" else "ftp.example.com"))
        self.port.setPlaceholderText(str(usual))
        self.port_field.setToolTip(f"Leave this at {usual} unless your hosting provider "
                                   "gave you a different number.")
        self.port_hint.setText("You'll find these in the welcome email from your hosting "
                               f"provider. The port is almost always {usual}.")
        sftp = protocol == "sftp"
        # FTP has a guest sign-in; SFTP always needs an account.
        self.user.setPlaceholderText("The name you sign in with" if sftp
                                     else "Empty if the server has no sign-in")
        for w in (self.sign_in_title, self.auto_choice, self.password_choice, self.sign_in_gap):
            w.setVisible(sftp)          # FTP always signs in with a password
        self.plain_ftp_note.setVisible(protocol == "ftp")
        self._update_sign_in_note()

    def _update_sign_in_note(self, *_args) -> None:
        protocol = self.protocol()
        if protocol != "sftp" and (not self.user_field.text()
                                   or is_anonymous(self.user_field.text())):
            self.sign_in_note.set_text(
                f"No user name: signs in as a guest ({ANONYMOUS_USER}), with no password. "
                "For devices on your own network that don't ask you to sign in.")
            return
        if protocol == "ftp":
            self.sign_in_note.set_text("FTP signs in with your password, and asks for it "
                                       "when it's needed.")
            return
        if protocol != "sftp":
            self.sign_in_note.set_text("FTPS signs in with your password over an encrypted "
                                       "connection, and asks for it when it's needed.")
            return
        if self.password_choice.isChecked():
            self.sign_in_note.set_text(
                "This app signs in with your password, and asks for it when it's needed.")
        else:
            self.sign_in_note.set_text(
                "Signing in is automatic. You'll only be asked for your password if needed.")

    # ---- navigation -----------------------------------------------------
    def _on_welcome(self) -> bool:
        return self.welcome_page is not None and self.stack.currentWidget() is self.welcome_page

    def _show_page(self, page: QWidget) -> None:
        self.stack.setCurrentWidget(page)
        welcome = page is self.welcome_page
        self.back_button.setVisible(self._first_run and not welcome)
        self.dots.setVisible(self._first_run)
        self.dots.set_current(0 if welcome else 1)
        if welcome:
            self.primary.setText("Get started")
            self.cancel_button.setText("Not now")
        else:
            self.primary.setText("Connect" if self._first_run else "Save")
            self.cancel_button.setText("Cancel")
        self.primary.setDefault(True)
        QTimer.singleShot(0, self, self._focus_first)

    def _focus_first(self) -> None:
        if self._on_welcome() or not self.fields.isVisibleTo(self):
            self.primary.setFocus(Qt.OtherFocusReason)
            return
        for field in (self.address_field, self.user_field, self.port_field):
            if not field.text():
                field.edit.setFocus(Qt.OtherFocusReason)
                return
        self.address.setFocus(Qt.OtherFocusReason)

    def show_details(self) -> None:
        """Go to 'The server' page (first run: the Get started step)."""
        self._show_page(self.details_page)

    def go_back(self) -> None:
        if self.welcome_page is not None and not self._on_welcome():
            self._show_page(self.welcome_page)

    def show_fields(self) -> None:
        """Swap the summary card for editable fields ('Change details')."""
        if self.fields.isVisibleTo(self) and not self.summary.isVisibleTo(self):
            return
        self.summary.hide()
        self.fields.show()
        self._refit_later()
        QTimer.singleShot(0, self, self._focus_address)

    def _focus_address(self) -> None:
        self.address.setFocus(Qt.OtherFocusReason)
        self.address.selectAll()

    def set_advanced_open(self, open_: bool) -> None:
        self.advanced.setChecked(open_)

    def _refit_later(self) -> None:
        if self.isVisible():
            QTimer.singleShot(0, self, self._refit)

    def _primary_clicked(self) -> None:
        if self._on_welcome():
            self.show_details()
        else:
            self.accept()

    # ---- validation -----------------------------------------------------
    def _tidy_address(self) -> None:
        """Split pasted 'user@host:port' into the right boxes; a pasted
        'ftps://…' or 'sftp://…' also picks the connection type."""
        wanted = _scheme_protocol(self.address.text(), self.protocol())
        if wanted and wanted != self.protocol():
            self.set_protocol(wanted)
        host, user, port, folder = _split_address(self.address.text())
        if wanted and folder and not self.folder_field.text():
            self.folder.setText(unquote(folder))
            self.set_advanced_open(True)
        if host != self.address.text():
            self.address.setText(host)
        if user and not self.user_field.text():
            self.user.setText(user)
        if port and self.port_field.text() in ("", str(DEFAULT_PORTS[self.protocol()])):
            self.port.setText(port)

    def validate(self) -> bool:
        """Check the details; show friendly messages beside any problem."""
        self._tidy_address()
        problems: list[tuple[_Field, str]] = []
        host = self.address_field.text()
        if not host:
            problems.append((self.address_field,
                             f"Enter the server address, for example {EXAMPLE_HOST}."))
        elif any(ch.isspace() for ch in host):
            problems.append((self.address_field, "The address can't contain spaces."))
        elif not is_valid_host(host):
            problems.append((self.address_field,
                             "That doesn't look like a server address. It should look "
                             f"like {EXAMPLE_HOST}."))
        user = self.user_field.text()
        if not user and self.protocol() != "sftp":
            pass                                     # a guest sign-in (see apply_to)
        elif not user:
            problems.append((self.user_field, "Enter the user name for the server."))
        elif not is_valid_user(user):
            problems.append((self.user_field,
                             "A user name can only use letters, numbers, dots, underscores, "
                             "dashes, @ and +, and can't start with a dash."))
        port_text = self.port_field.text()
        if not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
            problems.append((self.port_field,
                             "The port should be a number from 1 to 65535 — usually "
                             f"{DEFAULT_PORTS[self.protocol()]}."))
        folder = self.folder_field.text()
        if folder and not is_safe_remote_path("/" + folder):
            self.set_advanced_open(True)
            problems.append((self.folder_field,
                             "Check the folder name. Remove hidden characters and any "
                             "‘.’ or ‘..’ path components."))
        for field in (self.address_field, self.user_field, self.port_field, self.folder_field):
            field.set_error("")
        for field, message in problems:
            field.set_error(message)
        if problems:
            if self._on_welcome():
                self.show_details()
            self.summary.hide()
            self.fields.show()
            self._refit_later()
            problems[0][0].edit.setFocus(Qt.OtherFocusReason)
            return False
        return True

    def accept(self) -> None:
        if self._on_welcome():
            self.show_details()
            return
        if self.validate():
            super().accept()

    # ---- result ---------------------------------------------------------
    def apply_to(self, settings) -> None:
        self._tidy_address()
        settings.host = self.address_field.text()
        guest = ANONYMOUS_USER if self.protocol() != "sftp" else ""
        settings.user = self.user_field.text() or guest      # FTP's guest sign-in
        settings.port = _to_port(self.port_field.text(), DEFAULT_PORTS[self.protocol()])
        settings.protocol = self.protocol()
        settings.auth_mode = "password" if self.password_choice.isChecked() else "key"
        settings.remote_root = self.folder.text().strip()     # "" = the server home


# ===========================================================================
# TrustCertificateDialog
# ===========================================================================
def _fingerprint_lines(fingerprint: str) -> str:
    """'AB:CD:…' (32 bytes) as two lines of 16, so it fits and reads in chunks."""
    parts = [p for p in (fingerprint or "").split(":") if p]
    if len(parts) <= 16:
        return ":".join(parts) or "Not available"
    return ":".join(parts[:16]) + ":\n" + ":".join(parts[16:])


def _friendly_date(value) -> str:
    try:
        return value.strftime("%-d %B %Y")
    except (AttributeError, ValueError):
        return str(value or "")


class TrustCertificateDialog(_FriendlyDialog):
    """FTPS: the server's certificate is one this computer can't vouch for
    (self-signed, issued for another name, expired), or it differs from the
    one trusted before (`changed`).  Shows why, who it says it is, and its
    SHA-256 fingerprint.  Accepted = trust this exact certificate.

    `info` is a certs.CertInfo: sha256, subject, issuer, not_after, problems.
    Everything shown comes from the server, so it is shown as plain text.
    """

    def __init__(self, host: str, port: int, info, changed: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent, natural_width=620)
        self.setWindowTitle("Certificate changed" if changed else "Check the certificate")
        where = host if int(port or 21) in (21, 990) else f"{host} · port {port}"
        title = ("This server's certificate has changed" if changed
                 else "Check this server's certificate")
        header, _h, _s = self._header(("security-medium", "dialog-warning"), title, where,
                                      tone="warning")
        self._outer.addLayout(header)
        if changed:
            intro = ("It isn't the certificate you trusted before. That's expected if the "
                     "server's owner replaced it, but it's also what someone listening in "
                     "between you and the server would show. Only continue if you know "
                     "why it changed.")
        else:
            intro = ("The connection will be encrypted, but nothing on this computer can "
                     "confirm who is on the other end:")
        self._outer.addWidget(_paragraph(intro))

        self.problem_labels: list[QLabel] = []
        problems = list(getattr(info, "problems", []) or [])
        if problems and not changed:
            box = QVBoxLayout()
            box.setSpacing(XS)
            box.setContentsMargins(M, 0, 0, 0)
            for text in problems:
                lab = QLabel()
                lab.setTextFormat(Qt.PlainText)          # may name what the server sent
                lab.setText(f"•  {text}")
                lab.setWordWrap(True)
                box.addWidget(lab)
                self.problem_labels.append(lab)
            self._outer.addLayout(box)

        # who it says it is
        facts = QGridLayout()
        facts.setHorizontalSpacing(L)
        facts.setVerticalSpacing(XS)
        rows = [("Issued to", getattr(info, "subject", "") or "—"),
                ("Issued by", getattr(info, "issuer", "") or "—"),
                ("Valid until", _friendly_date(getattr(info, "not_after", None)) or "—")]
        self.fact_values: dict[str, QLabel] = {}
        for i, (name, value) in enumerate(rows):
            key = label(name, "caption", role="muted")
            val = QLabel()
            val.setTextFormat(Qt.PlainText)
            val.setText(str(value))
            val.setWordWrap(True)
            val.setTextInteractionFlags(Qt.TextSelectableByMouse)
            facts.addWidget(key, i, 0, Qt.AlignTop)
            facts.addWidget(val, i, 1)
            self.fact_values[name] = val
        facts.setColumnStretch(1, 1)
        self._outer.addLayout(facts)

        # the fingerprint
        self.fingerprint = getattr(info, "sha256", "") or ""
        self.well_title = label("Fingerprint (SHA-256) — a code unique to this certificate",
                                "strong")
        self.copy_button = _CopyButton(self.fingerprint, "fingerprint")
        top = QHBoxLayout()
        top.setSpacing(S)
        top.addWidget(self.well_title, 1)
        top.addWidget(self.copy_button, 0, Qt.AlignVCenter)
        self.well = QFrame()
        set_role(self.well, "panel")
        wl = QVBoxLayout(self.well)
        wl.setContentsMargins(L, M, L, M)
        self.fingerprint_label = QLabel()
        self.fingerprint_label.setTextFormat(Qt.PlainText)
        self.fingerprint_label.setText(_fingerprint_lines(self.fingerprint))
        self.fingerprint_label.setFont(_mono_font())
        self.fingerprint_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        wl.addWidget(self.fingerprint_label)
        self.well.setAccessibleName("Certificate fingerprint")
        self.well.setAccessibleDescription(self.fingerprint)
        box = QVBoxLayout()
        box.setSpacing(S)
        box.addLayout(top)
        box.addWidget(self.well)
        self._outer.addLayout(box)
        self._outer.addWidget(_paragraph(
            "To be sure, compare the fingerprint with the one your hosting provider lists. "
            "The app remembers this certificate and warns you if it ever changes.",
            role="muted", kind="caption"))
        self._outer.addStretch(1)

        self.cancel_button = SecondaryButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.trust_button = PrimaryButton("Trust the new certificate" if changed
                                          else "Trust this certificate")
        self.trust_button.clicked.connect(self.accept)
        self._outer.addLayout(self._footer(None, self.cancel_button, self.trust_button))
        # Trusting is only ever done on purpose: Enter means Cancel.
        self.trust_button.setDefault(False)
        self.trust_button.setAutoDefault(False)
        self.cancel_button.setAutoDefault(True)
        self.cancel_button.setDefault(True)
        self.cancel_button.setFocus(Qt.OtherFocusReason)


# ===========================================================================
# TrustServerDialog
# ===========================================================================
_FINGERPRINT = re.compile(r"^\s*\d+\s+(\S+)\s+.*?\(([\w-]+)\)\s*$")


def _fingerprint_rows(text: str) -> list[tuple[str, str]]:
    """'256 SHA256:abc… host (ED25519)' -> ('ED25519', 'SHA256:abc…')."""
    rows = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        m = _FINGERPRINT.match(line)
        rows.append((m.group(2).upper(), m.group(1)) if m else ("", line))
    return rows


class TrustServerDialog(_FriendlyDialog):
    """'First time connecting to this server' — the one-time identity check.

    Shows one fingerprint (ED25519 when there is one) with "Show all" for the
    rest; Copy copies what is shown.  Replaces HostKeyDialog (same
    arguments).  Accepted = trust it.
    """

    def __init__(self, host: str, port: int, fingerprints: str,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent, natural_width=600)
        self.setWindowTitle("First time connecting")
        where = host if int(port or DEFAULT_PORT) == DEFAULT_PORT else f"{host} · port {port}"
        header, _h, _s = self._header(("security-high", "preferences-security"),
                                      "First time connecting to this server", where,
                                      tone="success")
        self._outer.addLayout(header)
        self._outer.addWidget(_paragraph(
            "This is a quick, one-time check to make sure it's really the server "
            "you're connecting to, and not something pretending to be it."))

        rows = _fingerprint_rows(fingerprints)
        if not rows:
            rows = [("", "Not available")]
        first = next((i for i, (kind, _v) in enumerate(rows) if kind == "ED25519"), 0)
        self._rows = [rows[first]] + [r for i, r in enumerate(rows) if i != first]

        self.well_title = label("", "strong")
        self.show_all = _LinkButton("Show all")
        self.show_all.clicked.connect(self._toggle_all)
        self.show_all.setVisible(len(self._rows) > 1)
        self.copy_button = _CopyButton("", "fingerprint")
        top = QHBoxLayout()
        top.setSpacing(S)
        top.addWidget(self.well_title, 1)
        top.addWidget(self.show_all, 0, Qt.AlignVCenter)
        top.addWidget(self.copy_button, 0, Qt.AlignVCenter)

        self.well = QFrame()
        set_role(self.well, "panel")
        grid = QGridLayout(self.well)
        grid.setContentsMargins(L, M, L, M)
        grid.setHorizontalSpacing(L)
        grid.setVerticalSpacing(S)
        mono = _mono_font()
        self._extra: list[QWidget] = []
        for i, (kind, value) in enumerate(self._rows):
            kind_lab = label(kind, "caption", role="muted")
            value_lab = QLabel()
            value_lab.setTextFormat(Qt.PlainText)       # what the server sent, as is
            value_lab.setText(value)
            value_lab.setFont(mono)
            value_lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
            grid.addWidget(kind_lab, i, 0, Qt.AlignVCenter)
            grid.addWidget(value_lab, i, 1, Qt.AlignVCenter)
            if i:
                self._extra += [kind_lab, value_lab]
        grid.setColumnStretch(1, 1)
        self.well.setAccessibleName("Fingerprint")

        box = QVBoxLayout()
        box.setSpacing(S)
        box.addLayout(top)
        box.addWidget(self.well)
        self._outer.addLayout(box)
        self._outer.addWidget(_paragraph(
            "The app remembers it and will warn you if it ever changes. To be extra "
            "careful, you can compare it with the one your hosting provider lists.",
            role="muted", kind="caption"))
        self._outer.addStretch(1)

        self.cancel_button = SecondaryButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.trust_button = PrimaryButton("Trust and continue")
        self.trust_button.clicked.connect(self.accept)
        self._outer.addLayout(self._footer(None, self.cancel_button, self.trust_button))
        # A new identity is only ever trusted on purpose: Enter means Cancel.
        self.trust_button.setDefault(False)
        self.trust_button.setAutoDefault(False)
        self.cancel_button.setAutoDefault(True)
        self.cancel_button.setDefault(True)

        self._all_shown = True
        self.set_show_all(False)
        self.cancel_button.setFocus(Qt.OtherFocusReason)

    def _toggle_all(self, *_args) -> None:
        self.set_show_all(not self._all_shown)

    def shown_fingerprints(self) -> str:
        """What the well shows now — and what Copy puts on the clipboard."""
        rows = self._rows if self._all_shown else self._rows[:1]
        return "\n".join(f"{kind} {value}" if kind else value for kind, value in rows)

    def set_show_all(self, on: bool) -> None:
        on = bool(on) and len(self._rows) > 1
        if on == self._all_shown:
            return
        self._all_shown = on
        for w in self._extra:
            w.setVisible(on)
        others = len(self._rows) - 1
        self.show_all.setText("Show less" if on else "Show all")
        self.show_all.setToolTip(
            "Show only the main fingerprint" if on else
            f"Show the other {others} fingerprint{'s' if others != 1 else ''} too")
        self.show_all.setAccessibleName(
            "Show only the main fingerprint" if on else "Show all fingerprints")
        self.well_title.setText("The server's fingerprints — codes unique to it" if on
                                else "The server's fingerprint — a code unique to it")
        shown = self.shown_fingerprints()
        self.copy_button.set_text_to_copy(shown)
        self.copy_button.setToolTip("Copy fingerprints" if on else "Copy fingerprint")
        self.well.setAccessibleDescription(shown)
        if self.isVisible():
            QTimer.singleShot(0, self, self._refit)


# ===========================================================================
# PasswordPrompt
# ===========================================================================
class PasswordPrompt(_FriendlyDialog):
    """Asks for the server password.  Replaces PasswordDialog.

    `reason` replaces the subtitle (why we're asking now); `error` shows under
    the field (what went wrong last time) and goes away as soon as they type.
    """

    DEFAULT_SUBTITLE = "Enter your password to connect."

    def __init__(self, user: str, host: str, can_save: bool,
                 parent: QWidget | None = None, reason: str = "", error: str = "") -> None:
        super().__init__(parent, natural_width=500)
        self.setWindowTitle("Sign in")
        header, self.heading, self.subtitle = self._header(
            ("dialog-password", "object-locked"), "Sign in to the server",
            reason or self.DEFAULT_SUBTITLE)
        self._outer.addLayout(header)

        # the account, plainly
        account = Card(padding=M, spacing=0)
        who = _Avatar(user, 36)
        name = ElidedLabel(user)
        name.setFont(font("strong"))
        on_host = ElidedLabel(f"on {host}")
        set_role(on_host, "muted")
        words = QVBoxLayout()
        words.setSpacing(0)
        words.addWidget(name)
        words.addWidget(on_host)
        row = QHBoxLayout()
        row.setSpacing(M)
        row.addWidget(who, 0, Qt.AlignVCenter)
        row.addLayout(words, 1)
        account.body.addLayout(row)
        account.setAccessibleName(f"Account: {user} on {host}")
        self._outer.addWidget(account)

        caption = label("Password", "strong")
        self.password = _PasswordEdit()
        self._field_name = f"Password for {user} on {host}"
        self.password.setAccessibleName(self._field_name)
        caption.setBuddy(self.password)
        self.error = _ErrorLabel()
        self.error.hide()
        self.password.textEdited.connect(self._clear_error)

        self.save = QCheckBox("Remember on this computer")
        self.save.setChecked(False)
        self.save.setEnabled(bool(can_save))
        keeper = ("password keeper (such as KWallet)" if _is_kde() else
                  "Keychain" if sys.platform == "darwin" else "password keeper")
        why = (f"This computer has no {keeper} running, so "
               "you'll be asked each time you connect.")
        if not can_save:
            self.save.setToolTip(why)

        form = QVBoxLayout()
        form.setSpacing(XS + 2)
        form.addWidget(caption)
        form.addWidget(self.password)
        form.addWidget(self.error)
        form.addSpacing(XS)
        form.addWidget(self.save)
        if not can_save:
            note = _paragraph(why, role="muted", kind="caption")
            note.setContentsMargins(L + XS + 2, 0, 0, 0)
            form.addWidget(note)
        self._outer.addLayout(form)
        self._outer.addStretch(1)

        self.cancel_button = SecondaryButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.sign_in_button = PrimaryButton("Sign in")
        self.sign_in_button.clicked.connect(self.accept)
        self._outer.addLayout(self._footer(None, self.cancel_button, self.sign_in_button))
        self.set_error(error)
        self.password.setFocus(Qt.OtherFocusReason)

    @property
    def value(self) -> str:
        return self.password.text()

    @property
    def should_save(self) -> bool:
        return self.save.isEnabled() and self.save.isChecked()

    def _clear_error(self, *_args) -> None:
        self.set_error("")

    def set_error(self, message: str) -> None:
        """Show (or with "" clear) a problem under the password field."""
        message = message or ""
        changed = message != self.error.text() or bool(message) == self.error.isHidden()
        self.error.setText(message)
        self.error.setVisible(bool(message))
        self.password.setAccessibleDescription(message)
        if changed and self.isVisible():
            QTimer.singleShot(0, self, self._refit)

    def accept(self) -> None:
        if not self.value:
            self.set_error("Enter your password to sign in.")
            self.password.setFocus(Qt.OtherFocusReason)
            return
        if not is_valid_password(self.value):
            self.set_error("A password can't contain line breaks, tabs or other hidden "
                           "characters. If you pasted it, check nothing extra came along.")
            self.password.setFocus(Qt.OtherFocusReason)
            return
        super().accept()


# ===========================================================================
# KeyTipDialog
# ===========================================================================
class KeyTipDialog(_FriendlyDialog):
    """An optional, gentle tip: sign in with an SSH key instead of a password.
    Replaces PasswordTipDialog; read `dont_show.isChecked()` afterwards.

    `always_password=True` (the person picked "Always use my password") adds
    the step of switching Sign in back to Automatic.
    """

    def __init__(self, user: str, host: str, port: int,
                 parent: QWidget | None = None, *, always_password: bool = False) -> None:
        super().__init__(parent, natural_width=620)
        self.setWindowTitle("A tip for smoother transfers")
        header, _h, _s = self._header(("application-pgp-keys", "dialog-password"),
                                      "Make transfers more reliable",
                                      "An optional, one-time setup. It takes about two "
                                      "minutes.")
        self._outer.addLayout(header)
        self._outer.addWidget(_paragraph(
            "Right now this app signs in with your password. That works, but when "
            "several transfers run at once the server sometimes turns the password "
            "away, and transfers stall. An SSH key avoids this: it's like a secure "
            "pass kept on this computer, and it signs in by itself every time."))

        port = int(port or DEFAULT_PORT)
        self.keygen_command = "ssh-keygen -t ed25519"
        # Shown to paste into a terminal: quote the names for the shell.
        self.copy_id_command = f"ssh-copy-id -p {port} {shlex.quote(user)}@{shlex.quote(host)}"
        steps = QGridLayout()
        steps.setContentsMargins(0, XS, 0, 0)
        steps.setHorizontalSpacing(M)
        steps.setVerticalSpacing(S)
        self.keygen_box = _CommandBox(self.keygen_command)
        self.copy_id_box = _CommandBox(self.copy_id_command)
        last = ("Then open Connection settings and, under Advanced, set Sign in to "
                "<b>Automatic</b>." if always_password else
                "That's it. The next time you connect, the app signs in by itself.")
        rows = (
            (("Open Konsole (the terminal app)" if _is_kde() else
              "Open Terminal (in Applications › Utilities)" if sys.platform == "darwin" else
              "Open a terminal")
             + " and paste this to create a key. Press "
             "Enter at each question to keep the suggested answer.", self.keygen_box, False),
            ("Then paste this to give the key to the server. It asks for the server "
             "password one last time.", self.copy_id_box, False),
            (last, None, always_password),       # fixed wording with <b>
        )
        r = 0
        for n, (words, box, rich) in enumerate(rows, start=1):
            steps.addWidget(_StepNumber(n), r, 0, Qt.AlignTop)
            steps.addWidget(_paragraph(words, rich=rich), r, 1)
            r += 1
            if box is not None:
                steps.addWidget(box, r, 1)
                steps.setRowMinimumHeight(r, 0)
                r += 1
                steps.addItem(_spacer(XS), r, 1)
                r += 1
        steps.setColumnStretch(1, 1)
        self._outer.addLayout(steps)
        self._outer.addStretch(1)

        self.dont_show = QCheckBox("Don't show this again")
        self.dont_show.setChecked(True)
        self.ok_button = PrimaryButton("Got it")
        self.ok_button.clicked.connect(self.accept)
        self._outer.addLayout(self._footer(self.dont_show, None, self.ok_button))
        self.ok_button.setFocus(Qt.OtherFocusReason)


def _spacer(height: int):
    from PySide6.QtWidgets import QSpacerItem
    return QSpacerItem(0, height, QSizePolicy.Minimum, QSizePolicy.Fixed)


__all__ = ["KeyTipDialog", "PasswordPrompt", "SetupWizard", "TrustCertificateDialog",
           "TrustServerDialog"]
