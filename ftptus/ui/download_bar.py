"""The download bar: what's ticked, where it will be saved, and the Download button.

One slim row, about a button's height, like the action strip under the file
list of a desktop FTP client:

    2 items · 20.5 GB  Clear    [⚠ Media has 2.1 GB free, but …]  ⓘ Save to [▣ Media › TV Shows  726 GB free ⌄] [Download]

* Left: the selection summary and a "Clear" link, or a quiet hint when
  nothing is ticked.
* Right: "Save to", the picker and the Download button, all one height.
* A problem (won't fit, drive not plugged in, not connected) shows inline as
  a soft warning chip just before "Save to", shortened to fit, the whole
  sentence in its tooltip.  The preparation-folder case carries a
  "Change preparation folder…" link.
* "Goes to this computer first, then moves to Media automatically" is the
  picker's tooltip and the tooltip of a small ⓘ beside "Save to".

When the window is narrow the row gives way in a fixed order (see
`DownloadBar._squeezed`): with a problem, the picker's free space and the
sentence's advice first; then the ⓘ, "Save to", the place name (elided in
the middle) and finally the summary.  Download is never squeezed out.

`DestinationPicker` is the "Save to" control: a combo-like button showing the
place and its free space, with a menu of known places and "Choose another
folder…".  It also knows whether the selection fits (on the drive, and on the
preparation folder for Windows-formatted drives) and says so in plain words.
"""
from __future__ import annotations

import logging
import posixpath
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction, QActionGroup, QColor, QFontMetrics, QIcon, QPainter, QPainterPath, QPalette, QPen,
)
from PySide6.QtWidgets import (
    QAbstractButton, QFileDialog, QFrame, QHBoxLayout, QLabel, QMenu, QSizePolicy, QWidget,
)

from .. import fsinfo, kiofuse, places
from ..fsinfo import HEADROOM
from ..humanize import friendly_size
from ..localfs import shown_name
from ..paths import DEFAULT_STAGING
from .theme import L, M, RADIUS_SM, S, XS, Colors, colors, contrast, font, mix, set_role
from .widgets import ActionButton, TransferTarget, choose_folder, icon, label, plain_tooltip

if TYPE_CHECKING:
    from ..sftp import RemoteEntry

log = logging.getLogger(__name__)

NOTHING_SELECTED = "Tick items to download"
NOT_CONNECTED = "Connect to the server to choose files"
OFFLINE_PROBLEM = "Not connected to the server"

CONTROL_MIN = 32         # the row's controls: a Breeze combo box / line edit at 10 pt
READABLE = 4.5           # WCAG AA contrast for normal-size text


def control_height() -> int:
    """Height of the picker, the Download button and the problem chip: a
    standard Breeze control (32 px at the default font), growing with it."""
    return max(CONTROL_MIN, QFontMetrics(font("body")).height() + 14)


# ---- small helpers ---------------------------------------------------------
def _norm(path: str) -> str:
    if not path:
        return ""
    return str(Path(path).expanduser()).rstrip("/") or "/"


def _parent(remote_path: str) -> str:
    return posixpath.dirname(remote_path.rstrip("/")) or "/"


_NUMBER_UNIT = re.compile(r"(?<=\d) (?=(?:bytes?|kB|MB|GB|TB|PB)\b)")


def _keep_together(text: str) -> str:
    """Never break or cut between a number and its unit ('26.1 GB')."""
    return _NUMBER_UNIT.sub("\u00a0", text)


_SENTENCE_END = re.compile(r"(?<=[.!?]) (?=[A-Z])")


def elide_words(fm: QFontMetrics, text: str, width: int) -> str:
    """`text` shortened to fit `width`: whole sentences if at least one fits
    ('Media has 2.1 GB free, but this needs 6.2 GB.' without the advice
    after it), else cut between words with '…' when that keeps most of the
    room ('This computer needs 26.1 GB free to…'), never between a number
    and its unit; letter by letter as a last resort."""
    if fm.horizontalAdvance(text) <= width:
        return text
    sentences = ""
    for end in _SENTENCE_END.finditer(text):
        if fm.horizontalAdvance(text[:end.start()]) > width:
            break
        sentences = text[:end.start()]
    if sentences:
        return sentences
    room = width - fm.horizontalAdvance("…")
    if room <= 0:
        return ""
    best = ""
    for i, ch in enumerate(text):
        if ch != " ":
            continue
        head = text[:i].rstrip(" .,;:·—+(")
        if fm.horizontalAdvance(head) > room:
            break
        best = head
    if best and fm.horizontalAdvance(best) >= room - max(40, room // 3):
        return best + "…"
    return fm.elidedText(text, Qt.ElideRight, width)


def readable(colour: QColor, background: QColor, toward: QColor,
             target: float = READABLE) -> QColor:
    """`colour`, blended toward `toward` (the text colour) just enough to read
    on `background`.  Status oranges and link blues are often too light on
    Breeze Light's white and pale grey."""
    for step in range(11):
        out = mix(colour, toward, step / 10)
        if contrast(out, background) >= target:
            return out
    return QColor(toward)


def warning_text(c: Colors, background: QColor) -> QColor:
    """Warning-orange text that stays readable on `background` in both themes.

    Like the downloads panel, light themes start a quarter of the way toward
    the text colour; then it's nudged further until it reaches 4.5:1.
    """
    start = c.warning if c.is_dark else mix(c.warning, c.text, 0.25)
    return readable(start, background, c.text)


def link_text(palette: QPalette, background: QColor) -> QColor:
    c = colors(palette)
    return readable(palette.color(QPalette.Link), background, c.text)


def _removable(path: str) -> bool:
    return path.startswith(("/run/media/", "/media/"))


def place_icon(place) -> QIcon:
    """Downloads folder, home, a drive (removable or not), or a plain folder."""
    if place is None:
        return icon("folder")
    if place.kind == "downloads":
        return icon("folder-download", "folder-downloads", "folder")
    if place.kind == "home":
        return icon("user-home", "folder")
    if place.kind == "drive":
        if _removable(place.path):
            return icon("drive-removable-media-usb", "drive-removable-media", "drive-harddisk")
        return icon("drive-harddisk", "drive-removable-media")
    return icon("folder")


def _two_sizes(a: int, b: int) -> tuple[str, str]:
    """friendly_size for two numbers, with more digits if they'd look equal."""
    sa, sb = friendly_size(a), friendly_size(b)
    if sa == sb and a != b:
        for unit, div in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6), ("kB", 1e3)):
            if max(a, b) >= div:
                return f"{a / div:.2f} {unit}", f"{b / div:.2f} {unit}"
    return sa, sb


def _shortfall(where: str, free: int, need: int, at_least: bool) -> str:
    """'Media has 2.1 GB free, but this needs 6.2 GB. Free up space, or …'"""
    required = int(need * HEADROOM)
    if free >= need:          # only the safety margin is missing
        free_txt, req_txt = _two_sizes(free, required)
        sentence = f"{where} has only {free_txt} free, and this needs about {req_txt} to be safe."
    else:
        free_txt, need_txt = _two_sizes(free, need)
        if at_least:
            need_txt = f"at least {need_txt}"
        sentence = f"{where} has {free_txt} free, but this needs {need_txt}."
    return f"{sentence} Free up space, or choose another folder."


def _prep_shortfall(where: str, free: int, need: int, at_least: bool, what: str,
                    drive: str) -> str:
    """'This computer needs 26.1 GB free to prepare this for Media, but has 21.4 GB. …'"""
    required = int(need * HEADROOM)
    if free >= need:          # only the safety margin is missing
        free_txt, req_txt = _two_sizes(free, required)
        sentence = (f"{where} needs about {req_txt} free to prepare {what} for {drive} "
                    f"safely, but has only {free_txt}.")
    else:
        free_txt, need_txt = _two_sizes(free, need)
        if at_least:
            need_txt = f"at least {need_txt}"
        sentence = f"{where} needs {need_txt} free to prepare {what} for {drive}, but has {free_txt}."
    return f"{sentence} Free up space, or change the preparation folder."


def _size_of(entry: RemoteEntry, sizes: dict[str, int]) -> int | None:
    """Bytes for a file; a folder's measured size, or None while unmeasured."""
    if entry.is_dir:
        size = sizes.get(entry.path)
        return None if size is None else max(0, int(size))
    return max(0, int(entry.size))


def summarize(entries: list[RemoteEntry], sizes: dict[str, int] | None = None, *,
              single_folder: bool = False
              ) -> tuple[str, int, bool]:
    """(plain-words summary, known total bytes, whether some folders are unmeasured).

    One folder:     '3 items · 4.2 GB', '2 items · 731 MB + 1 folder (measuring…)'
    Several:        '5 items in 2 folders · 31 GB',
                    '5 items in 2 folders · 22 GB so far (measuring…)'
    """
    sizes = sizes or {}
    if not entries:
        return NOTHING_SELECTED, 0, False
    known_is_dir = False
    known_total = 0
    unmeasured = 0
    for entry in entries:
        size = _size_of(entry, sizes)
        if size is None:
            unmeasured += 1
            continue
        known_total += size
        known_is_dir = entry.is_dir

    known = len(entries) - unmeasured
    folders = 1 if single_folder else len({_parent(e.path) for e in entries})
    if folders > 1:
        count = f"{len(entries)} items in {folders} folders"
        if not known:
            return f"{count} (measuring…)", 0, True
        size_txt = friendly_size(known_total)
        if unmeasured:
            return f"{count} · {size_txt} so far (measuring…)", known_total, True
        return f"{count} · {size_txt}", known_total, False

    parts = []
    if known:
        count = f"{known} items"
        if known == 1:
            count = "1 folder" if known_is_dir else "1 file"
        parts.append(f"{count} · {friendly_size(known_total)}")
    if unmeasured:
        folders_txt = "1 folder" if unmeasured == 1 else f"{unmeasured} folders"
        parts.append(f"{folders_txt} (measuring…)")
    return " + ".join(parts), known_total, unmeasured > 0


def preparation_need(entries: list[RemoteEntry], sizes: dict[str, int] | None,
                     concurrent: int) -> tuple[int, bool, str]:
    """What the preparation folder must hold at once: (bytes, at_least, what).

    Downloads to a Windows-formatted drive are prepared on this computer and
    moved one at a time per download slot, so with `concurrent` slots only the
    that-many largest items are ever there together.  Folders still being
    measured make the figure a lower bound (at_least).  `what` names it for
    the warning: 'this', 'the biggest item', 'the 2 biggest items'.
    """
    sizes = sizes or {}
    known: list[int] = []
    unknown = 0
    for entry in entries:
        size = _size_of(entry, sizes)
        if size is None:
            unknown += 1
        else:
            known.append(size)
    n = max(1, int(concurrent))
    if len(entries) <= n:
        return sum(known), unknown > 0, "this"
    top = sorted(known, reverse=True)[:n]
    what = "the biggest item" if n == 1 else f"the {n} biggest items"
    return sum(top), unknown > 0, what


def _surface_behind(widget: QWidget) -> QColor:
    """The colour a widget in the bar is painted on: the problem chip's tint,
    the bar's own background, or the window."""
    w = widget.parentWidget()
    while w is not None:
        if isinstance(w, (_ProblemChip, DownloadBar)):
            return w.background()
        w = w.parentWidget()
    return colors(widget.palette()).window


# ---- a quiet text button ("Clear", "Change preparation folder…") ----------
class _LinkButton(QAbstractButton):
    """Link-coloured text that acts as a button.  Underlined on hover; a focus
    ring when reached with the keyboard.  The colour is checked against the
    surface it sits on, so it stays readable on the bar and on a warning."""

    PAD_X = 3

    def __init__(self, text: str, parent: QWidget | None = None, kind: str = "body") -> None:
        super().__init__(parent)
        self.setText(text)
        self._kind = kind
        self._keyboard_focus = False
        self.setFont(font(kind))
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_Hover)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return self.size_for(self.text())

    def size_for(self, text: str) -> QSize:
        fm = QFontMetrics(font(self._kind))
        return QSize(fm.horizontalAdvance(text) + 2 * self.PAD_X, fm.height() + 4)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def text_colour(self) -> QColor:
        return link_text(self.palette(), _surface_behind(self))

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.click()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802
        self._keyboard_focus = event.reason() in (
            Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason)
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._keyboard_focus = False
        super().focusOutEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._keyboard_focus = False
        super().mousePressEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = colors(self.palette())
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        focus = self._keyboard_focus and self.hasFocus()
        if focus:
            p.setPen(QPen(c.accent, 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 3, 3)
        f = font(self._kind)
        f.setUnderline(self.isEnabled() and (self.underMouse() or focus or self.isDown()))
        p.setFont(f)
        p.setPen(self.text_colour() if self.isEnabled() else c.muted)
        p.drawText(self.rect(), Qt.AlignCenter, self.text())
        p.end()


# ---- the "Save to" button --------------------------------------------------
class _PickerButton(QAbstractButton):
    """A combo-like button on one line: icon, the place, its free space, ⌄.

    Painted by hand so the place can elide in the middle while the free space
    stays, and so it looks like one soft control in both themes.
    """

    PAD_X = S
    ICON = 16
    GAP = S - 2              # icon → name, and name/free space → chevron
    ARROW = 10
    DETAIL_GAP = M           # name → free space
    MAX_WIDTH = 420
    TITLE_MIN = 72           # the name keeps this much once the free space has gone

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._icon = QIcon()
        self._title = ""
        self._detail = ""
        self._detail_tone = "muted"
        self._menu_open = False
        self._keyboard_focus = False
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_Hover)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

    # content
    def set_content(self, icon_: QIcon, title: str, detail: str, tone: str = "muted") -> None:
        self._icon, self._title, self._detail, self._detail_tone = icon_, title, detail, tone
        self.updateGeometry()
        self.update()

    def title(self) -> str:
        return self._title

    def detail(self) -> str:
        return self._detail

    def detail_tone(self) -> str:
        return self._detail_tone

    def set_menu_open(self, on: bool) -> None:
        self._menu_open = on
        self.update()

    # colours (also used by the preview's contrast check)
    def background(self) -> QColor:
        c = colors(self.palette())
        if self._menu_open or self.isDown():
            return c.accent_soft
        if self.isEnabled() and self.underMouse():
            return c.surface_hover
        return c.surface

    def detail_colour(self) -> QColor:
        c = colors(self.palette())
        if not self.isEnabled() or self._detail_tone == "muted":
            return c.muted
        bg = self.background()
        if self._detail_tone == "danger":
            return readable(c.danger if c.is_dark else mix(c.danger, c.text, 0.2), bg, c.text)
        return warning_text(c, bg)

    # geometry
    def _chrome(self) -> int:
        return 2 * self.PAD_X + self.ICON + 2 * self.GAP + self.ARROW

    def _widths(self) -> tuple[int, int]:
        fm = QFontMetrics(font("body"))
        title = fm.horizontalAdvance(self._title)
        detail = fm.horizontalAdvance(self._detail) if self._detail else 0
        return title, detail

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        title, detail = self._widths()
        w = self._chrome() + title + (self.DETAIL_GAP + detail if detail else 0) + 2
        return QSize(min(w, self.MAX_WIDTH), control_height())

    def width_keeping(self, title_px: int, free_space: bool = True) -> int:
        """Width that shows up to `title_px` of the name, and the free space
        beside it unless `free_space` is False."""
        title, detail = self._widths()
        w = self._chrome() + min(title, title_px) + 2
        if free_space and detail:
            w += self.DETAIL_GAP + detail
        return min(w, self.sizeHint().width())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        title, _ = self._widths()
        w = self._chrome() + min(title, self.TITLE_MIN) + 2
        return QSize(min(w, self.sizeHint().width()), control_height())

    def shown_text(self) -> tuple[str, str]:
        """(name, free space) as painted at the current width: the name elided
        in the middle, the free space dropped when there's no room for it."""
        fm = QFontMetrics(font("body"))
        avail = max(0, self.width() - self._chrome())
        detail = self._detail
        dw = fm.horizontalAdvance(detail) if detail else 0
        title_room = avail - (dw + self.DETAIL_GAP if detail else 0)
        if detail and title_room < min(self.TITLE_MIN, fm.horizontalAdvance(self._title)):
            detail, title_room = "", avail          # too tight: keep the name
        return fm.elidedText(self._title, Qt.ElideMiddle, max(0, title_room)), detail

    # keyboard: Space (QAbstractButton), plus Enter, F4 and Alt+Down like a combo box
    def keyPressEvent(self, event) -> None:  # noqa: N802
        key = event.key()
        if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_F4) or (
                key in (Qt.Key_Down, Qt.Key_Up) and event.modifiers() & Qt.AltModifier):
            self.click()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802
        self._keyboard_focus = event.reason() in (
            Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason)
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._keyboard_focus = False
        super().focusOutEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._keyboard_focus = False
        super().mousePressEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().leaveEvent(event)

    # painting
    def paintEvent(self, _event) -> None:  # noqa: N802
        c = colors(self.palette())
        fm = QFontMetrics(font("body"))
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        enabled = self.isEnabled()
        hovered = enabled and self.underMouse()
        if self._menu_open or self.isDown():
            border = c.accent
        elif hovered:
            border = mix(c.border, c.text, 0.18)
        else:
            border = c.border
        focus_ring = self._keyboard_focus and self.hasFocus()
        if focus_ring:
            border = c.accent
        p.setPen(QPen(border, 1))
        p.setBrush(self.background())
        p.drawRoundedRect(r, RADIUS_SM, RADIUS_SM)
        if focus_ring:                      # a second, softer ring inside
            soft = QColor(c.accent)
            soft.setAlpha(110)
            p.setPen(QPen(soft, 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), RADIUS_SM - 1, RADIUS_SM - 1)

        h = self.height()
        icon_rect = QRect(self.PAD_X, (h - self.ICON) // 2, self.ICON, self.ICON)
        self._icon.paint(p, icon_rect, Qt.AlignCenter,
                         QIcon.Normal if enabled else QIcon.Disabled)

        x0 = self.PAD_X + self.ICON + self.GAP
        right = self.width() - self.PAD_X - self.ARROW - self.GAP
        baseline = (h - fm.height()) / 2 + fm.ascent()
        title, detail = self.shown_text()
        p.setFont(font("body"))
        p.setPen(c.text if enabled else c.muted)
        p.drawText(QPointF(x0, baseline), title)
        if detail:
            p.setPen(self.detail_colour())
            p.drawText(QPointF(right - fm.horizontalAdvance(detail), baseline), detail)

        # chevron ⌄ (⌃ while the menu is open)
        cx = self.width() - self.PAD_X - self.ARROW / 2
        cy = h / 2
        dy = -2.2 if self._menu_open else 2.2
        path = QPainterPath(QPointF(cx - 4.5, cy - dy))
        path.lineTo(QPointF(cx, cy + dy))
        path.lineTo(QPointF(cx + 4.5, cy - dy))
        pen = QPen(c.text if hovered or self._menu_open else c.muted, 1.5)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        p.end()


# ---- DestinationPicker -------------------------------------------------------
class DestinationPicker(QWidget):
    """'Save to' with free space, a menu of places and plain-words space checks.

    destination_changed fires when the folder changes (from the menu, from
    "Choose another folder…" or from set_destination with a new path).
    fits_changed fires whenever fits()/problem() may have changed.
    settings_requested fires from "Change preparation folder…", offered (as
    `settings_button` and in the menu) when only the preparation folder is
    short of space.
    view_changed fires after what the picker shows has been updated.
    """

    destination_changed = Signal(str)
    fits_changed = Signal(bool)
    message = Signal(str)                # a problem to show (a share that wouldn't open)
    settings_requested = Signal()
    view_changed = Signal()

    REFRESH_MS = 30_000   # free space drifts while downloads run

    def __init__(self, parent: QWidget | None = None,
                 places_provider: Callable[[list[str]], list] | None = None,
                 describer: Callable[[str], object] | None = None) -> None:
        super().__init__(parent)
        self._provider = places_provider or (lambda recent: places.known_places(recent))
        self._describe = describer or (lambda path: places.describe(path))
        self._dest = ""
        self._place = None
        self._missing = ""                       # the drive's name when it can't be used...
        self._silent = False                     # ...because it isn't answering
        self._recent: list[str] = []
        self._required: int | None = None
        self._at_least = False
        self._prep_bytes: int | None = None      # None: the whole selection
        self._prep_at_least = False
        self._prep_what = "this"
        self._staging = str(DEFAULT_STAGING)
        self._staging_separate = False
        self._staging_free: int | None = None
        self._staging_drive = ""
        self._staging_text = ""
        self._problem = ""
        self._problem_kind = "choose"
        self._fits = False
        # Overridable for tests: (parent, title, start_dir) -> chosen dir or "".
        self.folder_chooser: Callable[[QWidget, str, str], str] = (
            choose_folder)
        self._opening = ""                       # an smb:// address being opened
        kiofuse.opener().opened.connect(self._on_address_opened)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(S)
        self.button = _PickerButton(self)
        self.button.clicked.connect(self.show_menu)
        lay.addWidget(self.button, 1)

        # Offered when only the preparation folder is short of space.  The
        # download bar shows it inside its warning; on its own the picker
        # keeps it beside the button.
        self.settings_button = _LinkButton("Change preparation folder…", self)
        self.settings_button.setToolTip("Open Settings to choose where downloads are prepared")
        self.settings_button.setAccessibleName("Change preparation folder")
        self.settings_button.setAccessibleDescription(self.settings_button.toolTip())
        self.settings_button.clicked.connect(self.settings_requested.emit)
        self.settings_button.hide()
        lay.addWidget(self.settings_button, 0, Qt.AlignVCenter)

        self.menu = QMenu(self)
        self.menu.setToolTipsVisible(True)
        # One group for the menu's lifetime: menu.clear() deletes the actions
        # (they leave the group as they go), never a group made per opening.
        self._group = QActionGroup(self.menu)
        self._group.setExclusive(True)
        self.menu.aboutToHide.connect(lambda: self.button.set_menu_open(False))

        self._timer = QTimer(self)
        self._timer.setInterval(self.REFRESH_MS)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._evaluate()

    # ---- public API ----------------------------------------------------------
    def destination(self) -> str:
        return self._dest

    def set_destination(self, path: str) -> None:
        path = kiofuse.translate(path) if path else path   # a share from an earlier login
        path = _norm(path)
        changed = path != self._dest
        self._dest = path
        self.refresh()
        if changed and path:
            self.destination_changed.emit(path)

    def set_recent(self, paths: list[str]) -> None:
        self._recent = [p for p in (paths or []) if p]

    def set_required_bytes(self, n: int | None, at_least: bool = False, *,
                           staging_bytes: int | None = None,
                           staging_at_least: bool | None = None,
                           staging_what: str = "this") -> None:
        """How much the selection needs; None or 0 = unknown/nothing.

        at_least: n is only what's known so far (folders still measuring).
        staging_bytes: what the preparation folder must hold at once, if less
        than the whole selection (see preparation_need); staging_what names
        it in the warning ("the biggest item").
        """
        self._required = int(n) if n else None
        self._at_least = bool(at_least)
        if staging_bytes is None:
            self._prep_bytes, self._prep_at_least, self._prep_what = None, False, "this"
        else:
            self._prep_bytes = max(0, int(staging_bytes))
            self._prep_at_least = self._at_least if staging_at_least is None else bool(staging_at_least)
            self._prep_what = staging_what or "this"
        self._evaluate()

    def set_staging_dir(self, path: str) -> None:
        self._staging = _norm(path) or str(DEFAULT_STAGING)
        self._refresh_staging()
        self._evaluate()

    def fits(self) -> bool:
        """A destination is set, its drive is there, and the selection fits."""
        return self._fits

    def problem(self) -> str:
        """Why it won't work, in plain words; '' when fits()."""
        return self._problem

    def problem_kind(self) -> str:
        """'' (fits), 'choose' (no folder yet), 'missing' (drive not plugged in,
        or not answering), 'destination' (drive too full) or 'staging'
        (preparation folder too full)."""
        return self._problem_kind

    def place(self):
        """The current places.Place (or None before a destination is set)."""
        return self._place

    def staging_message(self) -> str:
        """'Goes to this computer first, then moves to Media automatically.'
        while the destination is prepared on this computer first, else ''."""
        return self._staging_text

    def refresh(self) -> None:
        """Re-read free space and drive details for the destination."""
        if self._dest:
            try:
                self._place = self._describe(self._dest)
            except Exception:  # noqa: BLE001 - never let a drive query break the bar
                log.exception("Couldn't describe %s", self._dest)
                self._place = None
            try:
                silent = places.not_answering(self._dest)
                self._silent = bool(silent)
                self._missing = silent or places.missing_drive(self._dest)
            except Exception:  # noqa: BLE001
                log.exception("Couldn't check whether %s is plugged in", self._dest)
                self._missing, self._silent = "", False
        else:
            self._place, self._missing, self._silent = None, "", False
        self._refresh_staging()
        self._evaluate()

    def show_menu(self) -> None:
        """Open the places menu under the button (above it near the screen edge)."""
        self._rebuild_menu()
        menu = self.menu
        menu.setMinimumWidth(self.button.width())
        hint = menu.sizeHint()
        pos = self.button.mapToGlobal(QPoint(0, self.button.height() + XS))
        screen = self.button.screen()
        if screen is not None:
            area = screen.availableGeometry()
            above = self.button.mapToGlobal(QPoint(0, -hint.height() - XS))
            if pos.y() + hint.height() > area.bottom() and above.y() >= area.top():
                pos = above
        self.button.set_menu_open(True)
        menu.popup(pos)

    # ---- internals -----------------------------------------------------------
    def _tick(self) -> None:
        if self.isVisible() and self._dest and not self.menu.isVisible():
            self.refresh()

    def _refresh_staging(self) -> None:
        self._staging_separate = False
        self._staging_free = None
        self._staging_drive = ""
        place = self._place
        if not (place and place.needs_staging and self._staging and not self._missing):
            return
        try:
            self._staging_separate = not fsinfo.same_filesystem(self._staging, self._dest)
            if self._staging_separate:
                self._staging_free = fsinfo.free_bytes(self._staging)
                self._staging_drive = places.drive_name(self._staging)
        except Exception:  # noqa: BLE001
            log.exception("Couldn't check the preparation folder %s", self._staging)
            self._staging_separate = False

    def _evaluate(self) -> None:
        place = self._place
        problem, kind = "", ""
        if not self._dest or place is None:
            problem, kind = "Choose where to save your downloads first.", "choose"
        elif self._missing:
            problem = (f"{self._missing} isn't answering right now. Check that it's "
                       "connected, or choose another folder." if self._silent else
                       f"{self._missing} isn't plugged in right now. "
                       f"Plug it in, or choose another folder.")
            kind = "missing"
        elif self._required:
            need = self._required
            if place.free < int(need * HEADROOM):
                problem = _shortfall(place.drive, place.free, need, self._at_least)
                kind = "destination"
            elif self._staging_separate and self._staging_free is not None:
                if self._prep_bytes is None:
                    prep, prep_at_least, what = need, self._at_least, "this"
                else:
                    prep, prep_at_least, what = (self._prep_bytes, self._prep_at_least,
                                                 self._prep_what)
                if prep and self._staging_free < int(prep * HEADROOM):
                    problem = _prep_shortfall(self._staging_drive or "This computer",
                                              self._staging_free, prep, prep_at_least,
                                              what, place.drive)
                    kind = "staging"
        fits = not problem
        changed = fits != self._fits or problem != self._problem
        self._fits, self._problem, self._problem_kind = fits, problem, kind
        self._update_view()
        if changed:
            self.fits_changed.emit(fits)

    def _update_view(self) -> None:
        place = self._place
        b = self.button
        staging = bool(place and place.needs_staging and not self._missing)
        # Where it is put together first, and the room there: a download
        # needs that much free on this computer too.
        prep_free = (self._staging_free if staging and self._staging_separate
                     and fsinfo.free_known(self._staging_free) else None)
        self._staging_text = (
            f"Goes to this computer first, then moves to {place.drive} automatically."
            + (f" It is put together in {self._staging} first, which has "
               f"{friendly_size(prep_free)} free." if prep_free is not None else "")
            if staging else "")
        if place is None:
            b.set_content(icon("folder"), "Choose a folder", "")
            b.setToolTip("Choose where to save your downloads")
            b.setAccessibleName("Save to: no folder chosen yet")
        else:
            free = ("not answering" if self._silent
                    else "not available" if self._missing
                    else f"{friendly_size(place.free)} free" if fsinfo.free_known(place.free)
                    else f"via this computer, {friendly_size(prep_free)} free"
                    if prep_free is not None
                    else "free space not reported")
            tone = ("warning" if self._problem_kind in ("missing", "destination", "staging")
                    else "muted")
            b.set_content(place_icon(place), place.title, free, tone)
            tip = f"Choose where to save your downloads\nNow saving to {place.path}"
            if staging:
                tip += f"\n\n{self._staging_text}"
            b.setToolTip(plain_tooltip(tip))          # names a folder: plain text
            b.setAccessibleName(f"Save to: {place.title}, {free}")
        b.setAccessibleDescription(" ".join(
            t for t in ("Opens a list of places to save to.", self._staging_text) if t))
        self.settings_button.setVisible(self._problem_kind == "staging")
        self.view_changed.emit()

    def _known(self) -> list:
        try:
            found = list(self._provider(list(self._recent)))
        except Exception:  # noqa: BLE001
            log.exception("Couldn't list places")
            found = []
        current = _norm(self._dest)
        for place in found:
            if _norm(place.path) == current:
                if not self._missing:
                    self._place = place      # fresher free space; keep the view in step
                break
        else:
            if self._place is not None and not self._missing:
                found.append(self._place)
        return found

    def _rebuild_menu(self) -> None:
        menu = self.menu
        menu.clear()
        group = self._group
        current = _norm(self._dest)
        known = self._known()
        for place in known:
            free = ("not answering" if not getattr(place, "answers", True)
                    else f"{friendly_size(place.free)} free" if fsinfo.free_known(place.free)
                    else "")
            title = place.title.replace("&", "&&")     # '&' as is, not a shortcut
            act = QAction(place_icon(place), f"{title}\t{free}" if free else title, menu)
            act.setCheckable(True)
            act.setChecked(_norm(place.path) == current)
            act.setData(place.path)
            tip = place.path
            if place.needs_staging:
                tip += f"\nGoes to this computer first, then moves to {place.drive}."
            act.setToolTip(plain_tooltip(tip))
            act.triggered.connect(lambda _on=False, p=place.path: self._choose(p))
            group.addAction(act)
            menu.addAction(act)
        if known:
            menu.addSeparator()
        other = menu.addAction(icon("folder-open", "document-open-folder", "folder"),
                               "Choose another folder…")
        other.setToolTip("Pick any folder on this computer or a drive")
        other.triggered.connect(lambda: QTimer.singleShot(0, self._choose_other))
        self._evaluate()
        if self._problem_kind == "staging":
            menu.addSeparator()
            prep = menu.addAction(icon("configure", "settings-configure"),
                                  "Change preparation folder…")
            prep.setToolTip(self.settings_button.toolTip())
            prep.triggered.connect(lambda: QTimer.singleShot(0, self.settings_requested.emit))

    def _remember(self, path: str) -> None:
        path = _norm(path)
        self._recent = [path, *[p for p in self._recent if _norm(p) != path]][:8]

    def _choose(self, path: str) -> None:
        if kiofuse.is_address(path):
            self._opening = path
            kiofuse.opener().open(path)
            return
        self._remember(path)
        self.set_destination(path)

    def _on_address_opened(self, address: str, path: str, problem: str) -> None:
        if address != self._opening:
            return
        self._opening = ""
        if path:
            self._choose(path)
        else:
            self.message.emit(problem)

    def _choose_other(self) -> None:
        start = self._dest if self._dest and not self._missing else str(places.DOWNLOADS)
        chosen = self.folder_chooser(self.window(), "Choose where to save", start)
        if chosen:
            self._choose(chosen)


# ---- the row's small parts -----------------------------------------------------
class _FitLabel(QLabel):
    """One line of plain text that shortens itself to its width (elide_words).
    fullText() is always the whole of it; the owner sets the tooltip."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full = ""
        self.setTextFormat(Qt.PlainText)
        self.setTextInteractionFlags(Qt.NoTextInteraction)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def setText(self, text: str) -> None:  # noqa: N802 - Qt naming
        self._full = text or ""
        self.setAccessibleName(self._full)
        self._refit()
        self.updateGeometry()

    def fullText(self) -> str:  # noqa: N802
        return self._full

    def natural_width(self) -> int:
        return self.fontMetrics().horizontalAdvance(_keep_together(self._full)) + 2

    def is_shortened(self) -> bool:
        return self.text() != _keep_together(self._full)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.natural_width(), self.fontMetrics().height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(0, self.fontMetrics().height())

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._refit()

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.FontChange and hasattr(self, "_full"):
            self._refit()
            self.updateGeometry()
        super().changeEvent(event)

    def _refit(self) -> None:
        shown = elide_words(self.fontMetrics(), _keep_together(self._full), max(0, self.width()))
        if self._full in (NOTHING_SELECTED, "Tick items to upload") and shown.endswith("…"):
            shown = elide_words(self.fontMetrics(), "Tick items", max(0, self.width()))
        if shown != super().text():
            super().setText(shown)


class _InfoBadge(QWidget):
    """A small muted ⓘ whose tooltip explains something (the preparation step)."""

    SIZE = 16

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setAttribute(Qt.WA_Hover)
        self.setFocusPolicy(Qt.NoFocus)

    def enterEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = colors(self.palette())
        tone = c.text if self.underMouse() else c.muted
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        s = float(self.SIZE)
        p.setPen(QPen(tone, 1.2))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QRectF(1.1, 1.1, s - 2.2, s - 2.2))
        p.setPen(Qt.NoPen)
        p.setBrush(tone)
        p.drawEllipse(QPointF(s / 2, s * 0.31), 1.05, 1.05)
        pen = QPen(tone, 1.6)
        pen.setCapStyle(Qt.FlatCap)
        p.setPen(pen)
        p.drawLine(QPointF(s / 2, s * 0.44), QPointF(s / 2, s * 0.74))
        p.end()


class _ProblemChip(QWidget):
    """⚠ and a sentence on a soft warning tint, shortened to fit (the whole
    sentence in the tooltip), with room for one link at the end."""

    PAD = S
    ICON = 16
    GAP = S - 2

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tone = "warning"
        lay = QHBoxLayout(self)
        lay.setContentsMargins(self.PAD, 0, self.PAD - _LinkButton.PAD_X, 0)
        lay.setSpacing(self.GAP)
        self.icon = QLabel(self)
        self.icon.setFixedSize(self.ICON, self.ICON)
        self.text = _FitLabel(self)
        lay.addWidget(self.icon, 0, Qt.AlignVCenter)
        lay.addWidget(self.text, 1, Qt.AlignVCenter)
        self._load_icon()

    def add_link(self, link: _LinkButton) -> None:
        link.setParent(self)
        self.layout().addWidget(link, 0, Qt.AlignVCenter)

    def set_problem(self, text: str, tone: str = "warning") -> None:
        self.text.setText(text)               # plain text
        self.setToolTip(plain_tooltip(text))  # the whole sentence, also as plain text
        self.text.setToolTip(self.toolTip())
        self.setAccessibleName(text)
        if tone != self._tone:
            self._tone = tone
            self._load_icon()
            self.update()

    def problem(self) -> str:
        return self.text.fullText()

    def tone(self) -> str:
        return self._tone

    def background(self) -> QColor:
        c = colors(self.palette())
        return c.tint(c.danger if self._tone == "danger" else c.warning, 0.18)

    def text_width(self) -> int:
        return self.text.natural_width()

    def width_for(self, text_w: int, link_w: int) -> int:
        """Chip width for `text_w` px of sentence and a link `link_w` wide (0: none)."""
        w = self.PAD + self.ICON + self.GAP + text_w + self.PAD
        if link_w:
            w += self.GAP + link_w - _LinkButton.PAD_X
        return w

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() in (QEvent.PaletteChange, QEvent.StyleChange):
            self._load_icon()              # light and dark icon sets
        super().changeEvent(event)

    def _load_icon(self) -> None:
        if not hasattr(self, "icon"):
            return
        ic = icon("dialog-error") if self._tone == "danger" else icon("dialog-warning")
        self.icon.setPixmap(ic.pixmap(self.ICON, self.ICON))

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(self.background())
        p.drawRoundedRect(QRectF(self.rect()), RADIUS_SM, RADIUS_SM)
        p.end()


@dataclass(frozen=True)
class _Plan:
    """Widths for one row layout (see DownloadBar._plan)."""
    summary: int
    clear: int            # 0: no Clear link
    chip: bool
    text: int             # the problem sentence's width inside the chip
    link: str             # "" | "long" | "short": the chip's settings link
    info: bool
    save_to: bool
    picker: int
    download: int


# ---- DownloadBar -------------------------------------------------------------
class DownloadBar(QFrame):
    """Selection summary · Save to · Download, as one slim row.

    clear_requested: the "Clear" link next to the summary (untick everything,
    in every folder; the window asks the browser to clear its selection).
    settings_requested: "Change preparation folder…" in the space warning.
    """

    download_clicked = Signal()
    clear_requested = Signal()
    settings_requested = Signal()

    SUMMARY_MIN = 96         # px the summary keeps before anything else gives up
    PROBLEM_ROOMY = 360      # px of problem sentence kept before the optional labels go,
    PROBLEM_KEEP = 240       # …before the place name is shortened,
    PROBLEM_MIN = 180        # …and before the summary gives way
    TITLE_ROOMY = 180        # px of the place name kept before the ⓘ goes (no problem shown)
    TITLE_KEEP = 120         # …and while "Save to" is still shown
    PAD_X = 0                # no frame: the row lines up with the browser's edges
    PAD_Y = XS
    SHORT_LINK = "Settings…"
    CLEAR_GAP = S - _LinkButton.PAD_X     # "Clear" sits a word-space after the summary

    def __init__(self, parent: QWidget | None = None,
                 places_provider: Callable[[list[str]], list] | None = None, *,
                 show_destination: bool = True) -> None:
        super().__init__(parent)
        # False in the two-pane window: downloads go into the folder open in
        # "This computer", so the picker stays out of sight and only does the
        # checks (free space, preparation folder, drive plugged in) for it.
        self._show_destination = bool(show_destination)
        self._shortcut = ""
        self._entries: list[RemoteEntry] = []
        self._sizes: dict[str, int] = {}
        self._connected = True
        self._concurrent = 1        # Settings' "downloads at once" (default 1)
        self._summary_plain = ""
        self._chip_wanted = False

        self.picker = DestinationPicker(self, places_provider=places_provider)
        self.picker.settings_requested.connect(self.settings_requested.emit)

        # Left: the summary and Clear.
        self.summary = _FitLabel(self)
        self.target = TransferTarget(self)
        self.clear_button = _LinkButton("Clear", self)
        self.clear_button.setToolTip("Untick everything you've ticked, in every folder")
        self.clear_button.setAccessibleName("Clear selection")
        self.clear_button.setAccessibleDescription(self.clear_button.toolTip())
        self.clear_button.clicked.connect(self.clear_requested.emit)

        # Right: [problem]  ⓘ Save to [picker] [Download]
        self.problem_chip = _ProblemChip(self)
        self.problem_chip.add_link(self.picker.settings_button)
        self.problem_chip.hide()
        self.info_badge = _InfoBadge(self)
        self.info_badge.hide()
        self.save_to_label = label("Save to", "body", role="muted", parent=self)
        self.download_button = ActionButton("Download", ("download", "go-down"), self)
        self.download_button.setAccessibleName("Download")
        self.download_button.clicked.connect(self.download_clicked.emit)
        self._fit_heights()

        # Left to right, as it reads.
        for a, b in ((self.clear_button, self.picker.settings_button),
                     (self.picker.settings_button, self.picker.button),
                     (self.picker.button, self.download_button)):
            QWidget.setTabOrder(a, b)

        self.picker.fits_changed.connect(lambda _ok: self._update_button())
        self.picker.destination_changed.connect(lambda _p: self._update_button())
        self.picker.view_changed.connect(self._sync)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._update()

    # ---- public API ----------------------------------------------------------
    def set_selection(self, entries: list[RemoteEntry],
                      sizes: dict[str, int] | None = None) -> None:
        """Everything ticked, in any folder; sizes = measured folder sizes."""
        self._entries = list(entries or [])
        if sizes is not None:
            self._sizes = dict(sizes)
        self._update()

    def set_connected(self, connected: bool) -> None:
        self._connected = bool(connected)
        self._update()

    def set_concurrent_jobs(self, n: int) -> None:
        """How many downloads run at once (Settings).  Only that many items
        are in the preparation folder together, so its space check uses the
        n largest; the destination still has to hold everything."""
        n = max(1, int(n or 1))
        if n != self._concurrent:
            self._concurrent = n
            self._update()

    def concurrent_jobs(self) -> int:
        return self._concurrent

    def summary_text(self) -> str:
        """The summary in plain words, e.g. '3 items · 4.2 GB'."""
        return self._summary_plain

    def is_connected(self) -> bool:
        return self._connected

    def problem_text(self) -> str:
        """The problem shown in the row ('' when there is none)."""
        return self.problem_chip.problem() if self._chip_wanted else ""

    def shows_destination(self) -> bool:
        """False when the picker is hidden (downloads go to a folder chosen
        elsewhere, set through picker.set_destination)."""
        return self._show_destination

    def set_primary(self, on: bool) -> None:
        """Show Download as the screen's primary action (True) or as a plain
        button (another pane's action is the next step)."""
        self.download_button.set_primary(on)
        self._relayout()

    def background(self) -> QColor:
        """What the bar's text sits on (for readable link and warning colours):
        the bar has no frame or fill of its own, so the window."""
        return colors(self.palette()).window

    # ---- geometry ------------------------------------------------------------
    def _frame_px(self) -> int:
        return self.frameWidth()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return self._size_for(self._preferred())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self._size_for(self._squeezed(self._preferred(), 0))

    def _size_for(self, plan: _Plan) -> QSize:
        f = self._frame_px()
        return QSize(self._width_of(plan) + 2 * (f + self.PAD_X),
                     control_height() + 2 * (f + self.PAD_Y))

    def _inner(self) -> QRect:
        """Where the row's controls go: inside the frame and the padding."""
        f = self._frame_px()
        return self.rect().adjusted(f + self.PAD_X, f + self.PAD_Y,
                                    -(f + self.PAD_X), -(f + self.PAD_Y))

    def _fit_heights(self) -> None:
        """Fonts and heights from the current app font (also after it changes)."""
        self.download_button.setFont(font("strong"))
        self.download_button.setFixedHeight(control_height())
        self.summary.setFont(font("strong" if self._entries else "body"))

    def _preferred(self) -> _Plan:
        chip = self._chip_wanted
        link = "long" if chip and not self.picker.settings_button.isHidden() else ""
        return _Plan(
            summary=self.summary.natural_width(),
            clear=self.clear_button.sizeHint().width() if self._entries else 0,
            chip=chip,
            text=self.problem_chip.text_width() if chip else 0,
            link=link,
            info=bool(self.picker.staging_message()),
            save_to=self._show_destination,
            picker=self.picker.button.sizeHint().width() if self._show_destination else 0,
            download=self.download_button.sizeHint().width(),
        )

    def _width_of(self, p: _Plan) -> int:
        w = p.summary
        if p.clear:
            w += self.CLEAR_GAP + p.clear
        w += L                                    # between the two sides, at least
        if p.chip:
            w += self.problem_chip.width_for(p.text, self._link_width(p.link)) + L
        if p.info:
            w += _InfoBadge.SIZE + S
        if p.save_to:
            w += self.save_to_label.sizeHint().width() + S
        return w + (p.picker + S if p.picker else 0) + p.download

    def _link_width(self, which: str) -> int:
        link = self.picker.settings_button
        if which == "long":
            return link.size_for("Change preparation folder…").width()
        if which == "short":
            return link.size_for(self.SHORT_LINK).width()
        return 0

    def _squeezed(self, p: _Plan, width: int) -> _Plan:
        """Give way, a step at a time, until the row fits `width`.

        With a problem shown, the picker's free space goes first (the
        sentence has the numbers), then the sentence's tail (its advice), the
        settings link's long wording, the ⓘ, "Save to", more of the sentence
        and then the place name (middle-elided, to TITLE_KEEP) before the
        sentence goes below PROBLEM_MIN.
        Otherwise the place name gives way first, keeping the free space,
        then the ⓘ, "Save to" and the free space.  Then the summary (to
        SUMMARY_MIN), and at last the rest of the sentence and the summary.
        Download never gives way; the summary and the problem's ⚠ stay to
        the end."""
        b = self.picker.button

        def text_to(px):
            return lambda p, d: replace(p, text=max(min(p.text, px), p.text - d))

        def picker_to(px):
            return lambda p, d: replace(p, picker=max(min(p.picker, px), p.picker - d))

        def drop(**what):
            return lambda p, d: replace(p, **what)

        if p.chip:
            steps = [
                drop(picker=min(p.picker, b.width_keeping(b.MAX_WIDTH, free_space=False))),
                text_to(self.PROBLEM_ROOMY),
                drop(link="short" if p.link else ""),
                drop(info=False),
                drop(save_to=False),
                text_to(self.PROBLEM_KEEP),
                picker_to(b.width_keeping(self.TITLE_KEEP, free_space=False)),
                text_to(self.PROBLEM_MIN),
                picker_to(b.minimumSizeHint().width()),
            ]
        else:
            steps = [
                picker_to(b.width_keeping(self.TITLE_ROOMY)),
                drop(info=False),
                picker_to(b.width_keeping(self.TITLE_KEEP)),
                drop(save_to=False),
                picker_to(b.minimumSizeHint().width()),
            ]
        steps += [
            lambda p, d: replace(p, summary=max(min(p.summary, self.SUMMARY_MIN), p.summary - d)),
            text_to(0),
            lambda p, d: replace(p, summary=max(0, p.summary - d)),
        ]
        for step in steps:
            deficit = self._width_of(p) - width
            if deficit <= 0:
                break
            p = step(p, deficit)
        return p

    def _relayout(self) -> None:
        r = self._inner()
        if r.width() <= 0:
            return
        chip = self.problem_chip
        fm = chip.text.fontMetrics()
        problem = _keep_together(chip.problem())

        def shown_width(px: int) -> int:
            shown = elide_words(fm, problem, px)
            return min(px, fm.horizontalAdvance(shown) + 2) if shown else 0

        preferred = self._preferred()
        p = self._squeezed(preferred, r.width())
        text_w = 0
        if p.chip:
            # Cut at a sentence or a word, the problem may need less than
            # planned.  Plan again for what it really shows, so what it gave
            # up ("Save to", the place name) comes back if it now fits; any
            # rest goes to the place name, then stays open space.
            text_w = shown_width(p.text)
            if text_w < p.text:
                p = self._squeezed(replace(preferred, text=text_w), r.width())
                text_w = shown_width(p.text)
            if self._show_destination:
                whole = self.picker.button.width_keeping(_PickerButton.MAX_WIDTH,
                                                         free_space=False)
                p = replace(p, picker=p.picker + max(0, min(p.text - text_w, whole - p.picker)))
        h = control_height()
        mid = r.top() + r.height() / 2

        def place(w: QWidget, x: int, width: int, height: int) -> None:
            w.setGeometry(QRect(x, round(mid - height / 2), max(0, width), height))

        # Right side, from the right edge: Download is always there.
        x = r.right() + 1 - p.download
        place(self.download_button, x, p.download, h)
        self.picker.setVisible(bool(p.picker))
        if p.picker:
            x -= S + p.picker
            place(self.picker, x, p.picker, h)
        self.save_to_label.setVisible(p.save_to)
        if p.save_to:
            sw = self.save_to_label.sizeHint().width()
            x -= S + sw
            place(self.save_to_label, x, sw, self.save_to_label.sizeHint().height())
        self.info_badge.setVisible(p.info)
        if p.info:
            x -= S + _InfoBadge.SIZE
            place(self.info_badge, x, _InfoBadge.SIZE, _InfoBadge.SIZE)
        right_edge = x

        # Left side.  Below the minimum width (a parent ignoring it) the
        # summary gives way and then Clear goes, rather than run into the right.
        x = r.left()
        budget = right_edge - L - x
        clear_w = self.CLEAR_GAP + p.clear if p.clear else 0
        if clear_w and budget < clear_w:
            clear_w = 0
        self.clear_button.setVisible(clear_w > 0)
        summary_w = max(0, min(p.summary, budget - clear_w))
        place(self.summary, x, summary_w, self.summary.sizeHint().height())
        x += summary_w
        if clear_w:
            x += self.CLEAR_GAP
            place(self.clear_button, x, p.clear, self.clear_button.sizeHint().height())
            x += p.clear

        target = (self.picker.destination() if self._entries and self._connected
                  and not self._show_destination and not self._chip_wanted else "")
        self.target.fit(shown_name(target) if target else "", x + L, right_edge - M)

        # The problem sits just before "Save to", in whatever room is left.
        link = self.picker.settings_button
        wording = "Change preparation folder…" if p.link == "long" else self.SHORT_LINK
        if p.link and link.text() != wording:
            link.setText(wording)
        link_w = self._link_width(p.link)
        room = right_edge - L - (x + L)
        chip.setVisible(p.chip and room >= chip.width_for(0, link_w))
        if chip.isVisibleTo(self):
            chip_w = min(chip.width_for(text_w, link_w), room)
            place(chip, right_edge - L - chip_w, chip_w, h)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._relayout()

    def event(self, event) -> bool:
        if event.type() == QEvent.LayoutRequest:      # a child's size hint changed
            self._relayout()
            self.updateGeometry()
        return super().event(event)

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._fit_heights()
            self._relayout()
            self.updateGeometry()
        super().changeEvent(event)

    # ---- internals -----------------------------------------------------------
    def _update(self) -> None:
        text, total, partial = summarize(self._entries, self._sizes)
        has = bool(self._entries)
        if not has and not self._connected:
            text = NOT_CONNECTED
        self._summary_plain = text
        self.summary.setFont(font("strong" if has else "body"))
        set_role(self.summary, "" if has else "muted")
        self.summary.setText(text)
        self.clear_button.setVisible(has)
        self.summary.setAccessibleName(f"Selected: {text}" if has else text)
        tip = text
        if has:                         # what's ticked, by name (names: plain text)
            names = [e.name for e in self._entries[:12]]
            if len(self._entries) > 12:
                names.append(f"and {len(self._entries) - 12} more")
            tip += "\n\n" + "\n".join(names)
        self.summary.setToolTip(plain_tooltip(tip))
        if has and total > 0:
            prep, prep_partial, what = preparation_need(self._entries, self._sizes,
                                                        self._concurrent)
            self.picker.set_required_bytes(total, at_least=partial, staging_bytes=prep,
                                           staging_at_least=prep_partial, staging_what=what)
        else:
            self.picker.set_required_bytes(None)
        self._update_button()
        self._sync()

    def _sync(self) -> None:
        """Bring the problem chip and the ⓘ in step with the picker, and lay
        the row out again."""
        pk = self.picker
        if pk.problem() and pk.place() is not None:
            problem = pk.problem()
        elif self._entries and not self._connected:
            problem = OFFLINE_PROBLEM
        else:
            problem = ""
        self._chip_wanted = bool(problem)
        if problem:
            self.problem_chip.set_problem(problem, "warning")
        hint = pk.staging_message()
        self.info_badge.setToolTip(plain_tooltip(hint))     # names a drive
        self.info_badge.setAccessibleName("How saving works here")
        self.info_badge.setAccessibleDescription(hint)
        self._relayout()
        self.updateGeometry()

    def _update_button(self) -> None:
        b = self.download_button
        if not self._connected:
            reason = "You're not connected to the server yet."
        elif not self._entries:
            reason = "Tick the files or folders you want to download first."
        elif not self.picker.fits():
            reason = self.picker.problem()
        else:
            reason = ""
        b.setEnabled(not reason)
        if reason:
            tip = reason
        else:
            place = self.picker.place()
            if place is None:
                where = "the chosen folder"
            elif self._show_destination:
                where = place.title
            else:                   # the folder open in "This computer": its real path
                where = shown_name(place.path)
            n = len(self._entries)
            if n == 1:
                what = "this folder" if self._entries[0].is_dir else "this file"
            else:
                what = f"these {n} items"
            tip = f"Download {what} to {where}"
        shown = f"{tip} ({self._shortcut})" if self._shortcut and not reason else tip
        b.setToolTip(plain_tooltip(shown))        # names a drive or folder
        b.setAccessibleDescription(tip)

    def set_shortcut_hint(self, keys: str) -> None:
        """The keys the window gave Download (e.g. "Ctrl+D"), for its tooltip."""
        self._shortcut = keys or ""
        self._update_button()


__all__ = ["DestinationPicker", "DownloadBar", "summarize", "preparation_need", "place_icon"]
