"""The server browser: a folder sidebar beside the contents of one folder.

BrowserPanel is the public widget (DESIGN.md, "BrowserPanel").  It never talks
to the server itself: it asks for listings and folder sizes with signals, and
the main window answers with show_listing / show_error / set_folder_size.

Inside it:
  FolderTree    the folder tree, always from "/" (FileZilla style), with the
                way down to the start folder open; filled lazily
  FileList      the folder's contents: a model/view list with a tick per row,
                so thousands of rows load, sort and filter instantly
  _LocationBar  breadcrumb chips that turn into a text box to type a location
  _StatePage    loading / empty / error / connecting / not connected

The tree and the list share one card, under the path bar, so they read as
one pane.  The selection spans folders: each folder's ticks are kept (by
server path) when you move on, and come back when you return.

Drag and drop: local files dropped on the list, a folder row, a tree folder
or a breadcrumb emit upload_dropped(local paths, server folder); ticked rows
dragged out of the list carry REMOTE_ENTRIES_MIME (JSON, see drag_payload).
"""
from __future__ import annotations

import dataclasses
import heapq
import json
import posixpath
import re
import sys
import time
from typing import NamedTuple
from urllib.parse import unquote, urlsplit

from PySide6.QtCore import (
    QAbstractTableModel, QByteArray, QEvent, QItemSelectionModel, QMimeData, QMimeDatabase,
    QModelIndex, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal,
)
from PySide6.QtGui import (
    QColor, QContextMenuEvent, QCursor, QDrag, QFont, QFontMetrics, QGuiApplication, QIcon,
    QKeySequence, QPainter, QPainterPath, QPalette, QPen, QPixmap, QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMenu, QSizePolicy, QStackedWidget, QStyle,
    QStyledItemDelegate, QStyleOptionViewItem, QToolButton, QToolTip, QTreeView,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..humanize import friendly_date, friendly_size
from ..sftp import Listing, RemoteEntry
from . import keys
from .theme import (
    L, M, RADIUS_SM, S, XL, XS, colors, contrast, control_height, font, list_row_height, mix,
    set_role,
)
from .widgets import (
    OWN_HIGHLIGHT, Card, IconButton, PaneTitle, SecondaryButton, Spinner, Splitter, icon, label,
    let_go, paint_entry_icon, plain_tooltip,
)

__all__ = ["BrowserPanel", "FileList", "FolderTree", "REMOTE_ENTRIES_MIME"]

# Entries dragged out of the server list (the "This computer" pane defines the
# same string): UTF-8 JSON, [{"name": str, "path": str, "is_dir": bool,
# "size": int}], one per entry, server paths.
REMOTE_ENTRIES_MIME = "application/x-ftptus-remote-entries"

COL_NAME, COL_SIZE, COL_DATE, COL_OPEN = range(4)
_HEADERS = ("Name", "Size", "Modified", "")

PATH_ROLE = Qt.UserRole + 1      # tree: the folder's server path
LOADED_ROLE = Qt.UserRole + 2    # tree: its subfolders have been listed
KIND_ROLE = Qt.UserRole + 3      # tree: "top" (/) / "folder" / "loading" / "error"
ENTRY_ROLE = Qt.UserRole + 4     # tree: the RemoteEntry the folder came from

# Computed once: QTreeView asks for every row's flags when it lays out.
_NAME_FLAGS = Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemNeverHasChildren
_CELL_FLAGS = Qt.ItemIsEnabled | Qt.ItemNeverHasChildren

_PENDING_TTL = 30.0      # an unanswered listing request may be re-sent after this
_HISTORY = 50            # how far Back remembers
_FILTER_DELAY = 120      # ms of quiet typing before the search box filters
_ANCESTOR_IDLE = 1200    # ms of nothing happening before listing a folder above
_EXPAND_DELAY = 700      # ms a drag hovers a tree folder before it opens
_FEW_ROWS = 24           # up to this many changed rows are repainted one by one
_CHIP_MAX = 200          # widest a breadcrumb chip gets before it is shortened
_NAME_MIN = 150          # Name never gets narrower than this by itself
_OPEN_W = 28             # the folder › column (narrower, _OPEN_NARROW, when names need room)
_GRIP = 5                # how close to a column edge a press grabs it for resizing
_TREE_INDENT = 14
_KEYBOARD_REASONS = (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason)
_FOLDER_TIP = "Tick the box to download it · double-click to open"
MEASURING = "Measuring…"
EMPTY_FOLDER_HINT = "Drop files here, or tick some in “This computer” and press Upload."
# Keys for changing things on the server (the menus show them too).
NEW_FOLDER_KEY, RENAME_KEY, DELETE_KEY = "Ctrl+Shift+N", "F2", "Delete"


# ---- small helpers --------------------------------------------------------
def _norm(path: str) -> str:
    """'/a/b/' -> '/a/b', '/a/../c' -> '/c', '' stays ''."""
    path = (path or "").strip()
    if not path:
        return ""
    out = posixpath.normpath(path)
    if out.startswith("//"):
        out = "/" + out.lstrip("/")
    return out


def _parent(path: str) -> str:
    if path in ("", "/"):
        return ""
    return posixpath.dirname(path) or "/"


def _no_mnemonic(text: str) -> str:
    """Button and menu text shows '&' as is, never as a keyboard shortcut."""
    return text.replace("&", "&&")


def _is_hidden(name: str) -> bool:
    """A dot file or folder, hidden as a file manager would."""
    return name.startswith(".")


def _local_paths(mime: QMimeData | None) -> list[str]:
    """The local files in a drag (file:// URLs, as file managers send them)."""
    if mime is None or not mime.hasUrls():
        return []
    return [u.toLocalFile() for u in mime.urls() if u.isLocalFile() and u.toLocalFile()]


def _current_fill(c) -> QColor:
    """The open folder's row in the tree: clearly tinted in both themes."""
    return mix(c.surface, c.accent, 0.40 if c.is_dark else 0.30)


def _is_under(path: str, root: str) -> bool:
    if not root or not path:
        return False
    if root == "/":
        return path.startswith("/")
    return path == root or path.startswith(root + "/")


def _inside_any(path: str, folders: set[str]) -> bool:
    """Is `path` one of `folders`, or inside one of them?"""
    p = _norm(path)
    while p:
        if p in folders:
            return True
        p = _parent(p)
    return False


def _reconcile(ticks: dict[str, RemoteEntry], entries: list[RemoteEntry]) -> bool:
    """Bring a folder's ticks up to date with a fresh listing of it: drop the
    entries that have gone, take the new details of the rest.  True if the
    selection changed."""
    present = {e.path: e for e in entries}
    changed = False
    for path in list(ticks):
        new = present.get(path)
        if new is None:
            del ticks[path]
            changed = True
        elif new != ticks[path]:
            ticks[path] = new
            changed = True
        else:
            ticks[path] = new
    return changed


_DIGITS = re.compile(r"(\d+)")


def _natural(lower_name: str) -> tuple:
    """Sort key so 'Episode 2' comes before 'Episode 10'."""
    parts = _DIGITS.split(lower_name)
    return tuple(int(p) if i % 2 else p for i, p in enumerate(parts))


_ICONS: dict[str, QIcon] = {}
_MIME: QMimeDatabase | None = None


def _themed(*names: str) -> QIcon:
    key = "|".join(names)
    ic = _ICONS.get(key)
    if ic is None:
        ic = _ICONS[key] = icon(*names)
    return ic


def _top_icon(path: str) -> QIcon:
    """The tree's top item: the server itself for /, else a folder."""
    return _themed("network-server", "folder-root", "folder") if path == "/" else _themed("folder")


def _entry_icon(entry: RemoteEntry) -> QIcon:
    if entry.is_dir:
        return _themed("folder")
    name = entry.name
    dot = name.rfind(".")
    key = "." + name[dot + 1:].lower() if 0 < dot < len(name) - 1 else "."
    ic = _ICONS.get(key)
    if ic is None:
        global _MIME
        if _MIME is None:
            _MIME = QMimeDatabase()
        mime = _MIME.mimeTypeForFile(name, QMimeDatabase.MatchExtension)
        ic = _ICONS[key] = icon(mime.iconName(), mime.genericIconName(),
                                "text-x-generic", "unknown")
    return ic


def _indicator_size(style: QStyle) -> QSize:
    return QSize(style.pixelMetric(QStyle.PM_IndicatorWidth) or 18,
                 style.pixelMetric(QStyle.PM_IndicatorHeight) or 18)


_ROW_ICON = 18           # a file or folder's icon in a list row


def _name_geometry(cell: QRect, indicator: QSize) -> tuple[QRect, QRect, int]:
    """Tick box, icon and text start inside a Name cell (rows and header agree)."""
    check = QRect(cell.left() + M,
                  cell.top() + (cell.height() - indicator.height()) // 2,
                  indicator.width(), indicator.height())
    size = _ROW_ICON
    icon_rect = QRect(check.right() + 1 + S, cell.top() + (cell.height() - size) // 2,
                      size, size)
    return check, icon_rect, icon_rect.right() + 1 + S


_MUTED: dict[tuple[int, int, int], QColor] = {}


def muted_on(c, fill: QColor | None) -> QColor:
    """Secondary text (sizes, dates) that still reads at 4.5:1 (WCAG AA) on
    the row's actual fill: the plain card, a hovered row or a ticked one.
    Breeze's muted grey alone drops below that on a ticked row in the dark
    theme.  Cached: the lists paint this for every visible row."""
    bg = fill if fill is not None else c.surface
    key = (c.muted.rgba(), bg.rgba(), c.text.rgba())
    out = _MUTED.get(key)
    if out is None:
        if len(_MUTED) > 64:
            _MUTED.clear()
        out = QColor(c.text)
        for step in range(11):
            candidate = mix(c.muted, c.text, step / 10)
            if contrast(candidate, bg) >= 4.5:
                out = candidate
                break
        _MUTED[key] = out
    return out


def row_fill(c, ticked: bool, hovered: bool, dropping: bool = False) -> QColor | None:
    """What a file list row is filled with (None: the card shows through)."""
    if dropping:
        return mix(c.accent_soft, c.accent, 0.16)
    if ticked:
        return mix(c.accent_soft, c.accent, 0.10) if hovered else c.accent_soft
    if hovered:
        return c.surface_hover
    return None


_NAME_ROOMY = 280        # what Name asks for when there are no names to measure
_NAME_CAP = 560          # the most room Name asks for, however long the names are
_NAME_KEEP_DATE = 300    # Name short of room and narrower than this even with short dates: no Modified
_OPEN_NARROW = 20        # the › column when names are short of room
PATH_ROOM = 330          # the path row's room beside the pane's name; less, and only its icon shows
TREE_ROOM = 320          # the server list's Name below this: the folder tree steps aside


class ColumnWidths(NamedTuple):
    """A file list's standard column widths for its font (see column_widths)."""
    size: int            # Size, wide enough for "Measuring…"
    size_short: int      # Size when "Measuring…" shows as "…"
    date: int            # Modified with times ("Yesterday, 23:59")
    date_short: int      # Modified with dates only ("Yesterday")
    gutter: int          # Name's room besides the name itself (tick box, icon, padding)


class ColumnPlan(NamedTuple):
    """How a file list shares its width (plan_columns)."""
    name: int
    size: int
    date: int            # 0 when Modified is hidden
    open: int            # the › column
    compact: bool        # dates without times, "…" for "Measuring…", a narrower ›
    date_hidden: bool


def column_widths(view: QWidget) -> ColumnWidths:
    """The standard widths of Size and Modified, full and short, for the
    view's font, and the room a Name cell needs besides the name."""
    fm = view.fontMetrics()
    cap = QFontMetrics(font("caption"))
    pad = M + S + 6
    size_head = cap.horizontalAdvance("Size") + 16
    date_head = cap.horizontalAdvance("Modified") + 16
    size = max(fm.horizontalAdvance(t) for t in ("Measuring…", "999.9 MB")) + pad
    size_short = max(fm.horizontalAdvance("999.9 MB"), size_head) + pad
    date = max(max(fm.horizontalAdvance(t) for t in ("Yesterday, 23:59", "Wednesday",
                                                       "30 Sep 2024")), date_head) + pad
    date_short = max(max(fm.horizontalAdvance(t) for t in ("Yesterday", "Wednesday",
                                                             "30 Sep 2024")), date_head) + pad
    text_x = _name_geometry(QRect(0, 0, 400, 30), _indicator_size(view.style()))[2]
    return ColumnWidths(size, size_short, date, date_short, text_x + S)


def plan_columns(width: int, need: int, w: ColumnWidths) -> ColumnPlan:
    """Share a list's `width` so names get the room they `need` (the widest
    name and its gutter): first everything at full width; when Name is short
    of room, dates lose their times, "Measuring…" becomes "…" and the ›
    column narrows; when Name would still be narrower than _NAME_KEEP_DATE,
    Modified steps aside.  Name never gets less than _NAME_MIN."""
    name = width - w.size - w.date - _OPEN_W
    if name >= need:
        return ColumnPlan(name, w.size, w.date, _OPEN_W, False, False)
    name = width - w.size_short - w.date_short - _OPEN_NARROW
    if name >= _NAME_KEEP_DATE or name >= need:
        return ColumnPlan(max(_NAME_MIN, name), w.size_short, w.date_short, _OPEN_NARROW,
                          True, False)
    name = width - w.size_short - _OPEN_NARROW
    return ColumnPlan(max(_NAME_MIN, name), w.size_short, 0, _OPEN_NARROW, True, True)


def date_only(text: str) -> str:
    """'Today, 14:32' -> 'Today'; dates without a time stay as they are."""
    return text.split(", ", 1)[0]


def cell_date_text(fm: QFontMetrics, text: str, width: int) -> str:
    """A Modified cell's text: with its time while that fits, else the date
    alone, shortened with "…" as a last resort."""
    if fm.horizontalAdvance(text) > width:
        text = date_only(text)
    return fm.elidedText(text, Qt.ElideRight, width)


def cell_size_text(fm: QFontMetrics, text: str, width: int) -> str:
    """A Size cell's text: "Measuring…" becomes "…" when it doesn't fit (the
    cell's tooltip still says it)."""
    if text == MEASURING and fm.horizontalAdvance(text) > width:
        return "…"
    return text


def name_need(widest: int, w: ColumnWidths) -> int:
    """The room Name asks for: its widest name plus the tick box and icon,
    up to _NAME_CAP (or _NAME_ROOMY with nothing to measure)."""
    return min(_NAME_CAP, widest + w.gutter) if widest > 0 else _NAME_ROOMY


def widest_of(names, fm: QFontMetrics, shown=None) -> int:
    """The widest of `names` on screen (as `shown` turns them into text).
    Only the longest few (by letters) are measured, so a folder of 50,000
    names costs next to nothing."""
    longest = heapq.nlargest(48, names, key=len)
    if shown is not None:
        longest = [shown(n) for n in longest]
    return max((fm.horizontalAdvance(n) for n in longest), default=0)


def _fit_name_column(view: QTreeView) -> None:
    """Share the list's width as plan_columns says: Name gets what Size,
    Modified and › leave, and they give way when the names need the room.
    Used by both file lists while their columns are sized automatically."""
    if view._sizing:
        # Changing the columns resized the view (a scroll bar came or went):
        # plan again once this pass is done, with the new width.
        view._refit = True
        return
    header = view.header()
    for _ in range(3):
        view._refit = False
        widths = view.column_widths()
        plan = plan_columns(view.viewport().width(), view.name_need(), widths)
        # At large text sizes a narrow pane can leave only four letters of
        # each filename. Keep enough to distinguish names. The size is also
        # available in the tooltip and the accessible description.
        if plan.date_hidden and plan.name - widths.gutter < 10 * view.fontMetrics().averageCharWidth():
            plan = plan._replace(name=max(_NAME_MIN, view.viewport().width() - plan.open), size=0)
        view.plan = plan
        if (header.isSectionHidden(COL_DATE) == plan.date_hidden
                and header.sectionSize(COL_SIZE) == plan.size
                and (plan.date_hidden or header.sectionSize(COL_DATE) == plan.date)
                and header.sectionSize(COL_NAME) == plan.name and view.open_width == plan.open):
            return
        view._sizing = True
        try:
            view.open_width = plan.open
            header.setSectionHidden(COL_DATE, plan.date_hidden)
            header.setSectionHidden(COL_SIZE, not plan.size)
            if plan.size:
                header.resizeSection(COL_SIZE, plan.size)
            if not plan.date_hidden:
                header.resizeSection(COL_DATE, plan.date)
            header.resizeSection(COL_OPEN, plan.open)
            header.resizeSection(COL_NAME, plan.name)
        finally:
            view._sizing = False
        view.viewport().update()
        if not view._refit:
            return


def is_user_resize(view: QTreeView, logical: int, old: int, new: int) -> bool:
    """Is this column change the person's (a drag or double-click on an
    edge), not ours?  Modified stepping aside or coming back reaches the
    header late (Qt resizes hidden sections lazily), so a change to or from
    nothing never counts."""
    return (view._auto_fit and not view._sizing and logical != COL_OPEN
            and old > 0 and new > 0 and not view.header().isSectionHidden(logical))


def leave_auto_columns(view: QTreeView) -> None:
    """The person has sized a column: Modified comes back if it had stepped
    aside, and the › column (now the slack) keeps its usual hit area."""
    header = view.header()
    view.open_width = _OPEN_W
    if header.isSectionHidden(COL_DATE):
        was, view._sizing = view._sizing, True
        try:
            if header.isSectionHidden(COL_SIZE):
                header.setSectionHidden(COL_SIZE, False)
                header.resizeSection(COL_SIZE, view.column_widths().size_short)
            header.setSectionHidden(COL_DATE, False)
            header.resizeSection(COL_DATE, view.column_widths().date_short)
        finally:
            view._sizing = was


def _chevron(p: QPainter, center: QPointF, half: float, colour: QColor,
             direction: str = "right", width: float = 1.5) -> None:
    pen = QPen(colour, width)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    x, y, h = center.x(), center.y(), half
    path = QPainterPath()
    if direction == "right":
        path.moveTo(x - h / 2, y - h)
        path.lineTo(x + h / 2, y)
        path.lineTo(x - h / 2, y + h)
    elif direction == "up":
        path.moveTo(x - h, y + h / 2)
        path.lineTo(x, y - h / 2)
        path.lineTo(x + h, y + h / 2)
    else:
        path.moveTo(x - h, y - h / 2)
        path.lineTo(x, y + h / 2)
        path.lineTo(x + h, y - h / 2)
    p.drawPath(path)


def _draw_check(p: QPainter, widget: QWidget, rect: QRect, state: Qt.CheckState,
                enabled: bool = True, hover: bool = False) -> None:
    """The desktop's own tick box, as item views draw it."""
    opt = QStyleOptionViewItem()
    opt.initFrom(widget)
    opt.rect = rect
    flags = QStyle.State_Active if widget.isActiveWindow() else QStyle.State_None
    if enabled:
        flags |= QStyle.State_Enabled
    if hover:
        flags |= QStyle.State_MouseOver
    if state == Qt.Checked:
        flags |= QStyle.State_On
    elif state == Qt.PartiallyChecked:
        flags |= QStyle.State_NoChange
    else:
        flags |= QStyle.State_Off
    opt.state = flags
    opt.features = QStyleOptionViewItem.HasCheckIndicator
    opt.checkState = state
    widget.style().drawPrimitive(QStyle.PE_IndicatorItemViewItemCheck, opt, p, widget)


# ---- the list's data --------------------------------------------------------
class _EntryModel(QAbstractTableModel):
    """One folder's entries, filtered and sorted in Python (fast for 4,096)."""

    check_toggled = Signal(str, bool)   # path, on: a tick set from outside (accessibility)
    repaint_all = Signal()              # many rows look different: repaint what's on screen

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.path = ""                         # folder shown; "" until one is loaded
        self._entries: list[RemoteEntry] = []
        self._lower: list[str] = []
        self._keys: list[tuple] = []
        self._dot: list[bool] = []             # hidden (dot) names
        self._order: list[int] = []            # visible row -> entry index
        self._rows: dict[str, int] | None = None   # path -> visible row, on demand
        self._by_name: list[int] | None = None  # entry indexes in name order, on demand
        self._dates: dict[int, str] = {}
        self._words: list[str] = []
        self.hide_dot = True                   # hidden files stay out of sight
        self._sort = (COL_NAME, Qt.AscendingOrder)
        self.ticked: dict[str, RemoteEntry] = {}   # this folder's ticks: path -> entry
        self.inner: set[str] = set()           # folders with ticks somewhere inside
        self.sizes: dict[str, int] = {}        # measured folder totals, by path
        self.measuring: set[str] = set()
        self._widest: tuple[tuple, int] | None = None   # (font key, px) of the widest name

    # -- contents ----------------------------------------------------------
    def set_entries(self, path: str, entries: list[RemoteEntry],
                    ticked: dict[str, RemoteEntry] | None = None) -> None:
        """Show a folder.  `ticked` is that folder's ticks (the panel keeps
        every folder's, and hands them back when the folder comes back)."""
        self.beginResetModel()
        self.path = path
        self._entries = list(entries)
        self._lower = [e.name.lower() for e in self._entries]
        self._keys = [_natural(n) for n in self._lower]
        self._dot = [_is_hidden(e.name) for e in self._entries]
        self._by_name = None
        self._dates = {}
        self._widest = None
        self.ticked = ticked if ticked is not None else {}
        self._order = self._sorted(self._filtered())
        self._rows = None
        self.endResetModel()

    def set_filter(self, text: str) -> bool:
        words = text.lower().split()
        if words == self._words:
            return False
        self.beginResetModel()
        self._words = words
        self._order = self._sorted(self._filtered())
        self._rows = None
        self.endResetModel()
        return True

    def set_hide_dot(self, hide: bool) -> bool:
        """Leave hidden (dot) files out of the list, or show them."""
        hide = bool(hide)
        if hide == self.hide_dot:
            return False
        self.beginResetModel()
        self.hide_dot = hide
        self._order = self._sorted(self._filtered())
        self._rows = None
        self.endResetModel()
        return True

    def filter_text(self) -> str:
        return " ".join(self._words)

    def widest_name(self, fm: QFontMetrics) -> int:
        """How wide the folder's widest name is on screen (all of its
        entries, so the columns don't jump about while searching)."""
        key = (fm.height(), fm.horizontalAdvance("Wm0"))
        if self._widest is None or self._widest[0] != key:
            self._widest = (key, widest_of([e.name for e in self._entries], fm))
        return self._widest[1]

    def hidden_only(self) -> bool:
        """Everything here is hidden (and no search is narrowing it)."""
        return (self.hide_dot and not self._words and bool(self._entries)
                and not self._order)

    def _filtered(self) -> list[int]:
        low, words, dot = self._lower, self._words, self._dot
        hide = self.hide_dot and any(dot)
        if not words:
            if not hide:
                return list(range(len(self._entries)))
            return [i for i in range(len(low)) if not dot[i]]
        return [i for i in range(len(low))
                if not (hide and dot[i]) and all(w in low[i] for w in words)]

    def _sorted(self, rows: list[int]) -> list[int]:
        col, order = self._sort
        desc = order == Qt.DescendingOrder
        ents, sizes = self._entries, self.sizes
        rows = sorted(rows, key=self._keys.__getitem__, reverse=desc and col == COL_NAME)
        if col == COL_SIZE:
            rows.sort(key=lambda i: sizes.get(ents[i].path, -1) if ents[i].is_dir
                      else ents[i].size, reverse=desc)
        elif col == COL_DATE:
            rows.sort(key=lambda i: ents[i].mtime or 0.0, reverse=desc)
        # Folders first, whichever way round.
        return [i for i in rows if ents[i].is_dir] + [i for i in rows if not ents[i].is_dir]

    def sort(self, column: int, order: Qt.SortOrder = Qt.AscendingOrder) -> None:
        if column == COL_OPEN:
            return
        self._sort = (column, order)
        self.layoutAboutToBeChanged.emit()
        old = self._order
        persistent = [p for p in self.persistentIndexList()
                      if p.isValid() and p.row() < len(old)]
        self._order = self._sorted(old)
        self._rows = None
        if persistent:
            where = {entry: row for row, entry in enumerate(self._order)}
            self.changePersistentIndexList(
                persistent, [self.index(where[old[p.row()]], p.column()) for p in persistent])
        self.layoutChanged.emit()

    # -- ticks and sizes -----------------------------------------------------
    def set_ticked(self, entries, on: bool) -> bool:
        entries = list(entries)
        ticked = self.ticked
        before = len(ticked)
        if on:
            for e in entries:
                ticked[e.path] = e
        else:
            for e in entries:
                ticked.pop(e.path, None)
        changed = len(ticked) != before
        if changed:
            # A click ticks one row: repaint that row, not the whole folder
            # (a dataChanged over every row makes the view ask each one again).
            if len(entries) <= _FEW_ROWS:
                for e in entries:
                    self._repaint_path(e.path)
            else:
                self._repaint()
        return changed

    def clear_ticks(self) -> bool:
        if not self.ticked:
            return False
        self.ticked.clear()
        self._repaint()
        return True

    def set_inner(self, inner: set[str]) -> None:
        if inner != self.inner:
            self.inner = inner
            self._repaint()

    def check_state(self, e: RemoteEntry) -> Qt.CheckState:
        """Ticked; part-ticked (a folder with ticks inside it); or not."""
        if e.path in self.ticked:
            return Qt.Checked
        if e.is_dir and self.inner and _norm(e.path) in self.inner:
            return Qt.PartiallyChecked
        return Qt.Unchecked

    def ticked_in_name_order(self) -> list[RemoteEntry]:
        ticked = self.ticked
        if not ticked:
            return []
        if len(ticked) < 64:
            return sorted(ticked.values(), key=lambda e: _natural(e.name.lower()))
        if self._by_name is None:
            self._by_name = sorted(range(len(self._entries)), key=self._keys.__getitem__)
        ents = self._entries
        return [ents[i] for i in self._by_name if ents[i].path in ticked]

    def set_size(self, path: str, total: int) -> None:
        self.sizes[path] = int(total)
        self.measuring.discard(path)
        self._repaint_path(path)

    def set_measuring(self, paths, on: bool) -> None:
        paths = list(paths)
        for path in paths:
            if on:
                self.measuring.add(path)
            else:
                self.measuring.discard(path)
        if len(paths) > 8:
            self._repaint()
        else:
            for path in paths:
                self._repaint_path(path)

    def clear_measuring(self) -> None:
        if self.measuring:
            self.measuring.clear()
            self._repaint()

    def _repaint(self) -> None:
        # The rows' look changed, not their number or text layout: the view
        # repaints what is on screen (cheap even with 50,000 rows).
        if self._order:
            self.repaint_all.emit()

    def _repaint_path(self, path: str) -> None:
        row = self.row_of(path)
        if row >= 0:
            self.dataChanged.emit(self.index(row, 0), self.index(row, COL_OPEN))

    # -- lookups -------------------------------------------------------------
    def entry(self, row: int) -> RemoteEntry | None:
        if 0 <= row < len(self._order):
            return self._entries[self._order[row]]
        return None

    def row_of(self, path: str) -> int:
        rows = self._rows
        if rows is None:
            ents = self._entries
            rows = self._rows = {ents[i].path: row for row, i in enumerate(self._order)}
        return rows.get(path, -1)

    def find(self, name: str) -> RemoteEntry | None:
        return next((e for e in self._entries if e.name == name), None)

    def total(self) -> int:
        return len(self._entries)

    def all_visible(self) -> bool:
        """No search and no hidden files are leaving anything out."""
        return len(self._order) == len(self._entries)

    def is_ticked_row(self, row: int) -> bool:
        e = self.entry(row)
        return e is not None and e.path in self.ticked

    def visible_entries(self) -> list[RemoteEntry]:
        ents = self._entries
        return [ents[i] for i in self._order]

    def size_text(self, e: RemoteEntry) -> str:
        if not e.is_dir:
            return friendly_size(e.size)
        if e.path in self.sizes:
            return friendly_size(self.sizes[e.path])
        if e.path in self.measuring:
            return MEASURING
        return ""            # not measured: a blank cell (the tooltip says how)

    def date_text(self, i: int) -> str:
        text = self._dates.get(i)
        if text is None:
            text = self._dates[i] = friendly_date(self._entries[i].mtime)
        return text

    # -- Qt model API --------------------------------------------------------
    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._order)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(_HEADERS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):  # noqa: N802
        if orientation != Qt.Horizontal or not 0 <= section < len(_HEADERS):
            return None
        if role == Qt.DisplayRole:
            return _HEADERS[section]
        if role == Qt.ToolTipRole and section != COL_OPEN:
            return f"Sort by {_HEADERS[section].lower()}"
        return None

    def flags(self, index):
        return _NAME_FLAGS if index.column() == COL_NAME else _CELL_FLAGS

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= len(self._order):
            return None
        i = self._order[index.row()]
        e = self._entries[i]
        col = index.column()
        if role in (Qt.DisplayRole, Qt.AccessibleTextRole):
            if col == COL_NAME:
                return e.name
            if col == COL_SIZE:
                return self.size_text(e)
            if col == COL_DATE:
                return self.date_text(i)
            return "Open" if e.is_dir and role == Qt.AccessibleTextRole else ""
        if col == COL_NAME:
            if role == Qt.AccessibleDescriptionRole:
                return self.size_text(e)
            if role == Qt.CheckStateRole:
                return self.check_state(e).value
            if role == Qt.DecorationRole:
                return _entry_icon(e)
        if role == Qt.ToolTipRole:
            if col == COL_NAME:
                hint = _FOLDER_TIP if e.is_dir else friendly_size(e.size)
                if e.is_link:
                    hint += "\nA shortcut to another place on the server"
                return plain_tooltip(f"{e.name}\n{hint}")
            if col == COL_OPEN and e.is_dir:
                return "Double-click to open this folder"
            if col == COL_SIZE and e.is_dir and e.path not in self.sizes:
                return MEASURING if e.path in self.measuring else \
                    "Tick the folder to see how big it is"
            if col == COL_DATE:
                return self.date_text(i) or None      # in full when the cell shows the date only
        if role == Qt.TextAlignmentRole and col == COL_SIZE:
            return int(Qt.AlignRight | Qt.AlignVCenter)
        return None

    def setData(self, index, value, role=Qt.EditRole) -> bool:  # noqa: N802
        if role != Qt.CheckStateRole or not index.isValid() or index.column() != COL_NAME:
            return False
        e = self.entry(index.row())
        if e is None:
            return False
        on = value in (Qt.Checked, Qt.Checked.value)
        self.check_toggled.emit(e.path, on)
        return True


# ---- the list -------------------------------------------------------------
class _ListDelegate(QStyledItemDelegate):
    """Paints one cell's content; the row background is drawn by the view."""

    def __init__(self, view: "FileList") -> None:
        super().__init__(view)
        self._view = view

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        return QSize(60, self._view.row_height())

    def paint(self, painter: QPainter, option, index) -> None:
        view = self._view
        model = index.model()
        entry = model.entry(index.row())
        if entry is None:
            return
        c = colors(view.palette())
        cell = option.rect
        fm = option.fontMetrics
        col = index.column()
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if col == COL_NAME:
            check, icon_rect, text_x = _name_geometry(cell, _indicator_size(view.style()))
            _draw_check(painter, view, check, model.check_state(entry),
                        hover=view.box_hover_row() == index.row())
            paint_entry_icon(painter, _entry_icon(entry), icon_rect, entry.is_dir)
            text_rect = QRect(text_x, cell.top(), max(0, cell.right() - text_x - S), cell.height())
            painter.setPen(c.text)
            painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft,
                             fm.elidedText(entry.name, Qt.ElideMiddle, text_rect.width()))
        elif col == COL_SIZE:
            area = cell.adjusted(S, 0, -M, 0)
            painter.setPen(muted_on(c, view.row_fill(index.row())))
            painter.drawText(area, Qt.AlignVCenter | Qt.AlignRight,
                             cell_size_text(fm, model.size_text(entry), area.width()))
        elif col == COL_DATE:
            area = cell.adjusted(M, 0, -S, 0)
            painter.setPen(muted_on(c, view.row_fill(index.row())))
            painter.drawText(area, Qt.AlignVCenter | Qt.AlignLeft,
                             cell_date_text(fm, model.date_text(model._order[index.row()]),
                                            area.width()))
        elif col == COL_OPEN and entry.is_dir:
            # The last column stretches; the › keeps to its right-hand end.
            ow = view.open_width
            center = QPointF(cell.right() + 1 - ow / 2, cell.top() + cell.height() / 2)
            if view.open_hover_row() == index.row():
                painter.setPen(Qt.NoPen)
                painter.setBrush(mix(c.surface_hover, c.text, 0.10))
                r = min(9.0, ow / 2 - 1)
                painter.drawEllipse(center, r, r)
                tone = c.text
            elif view.folder_hover_row() == index.row():
                tone = c.text          # the whole row opens it
            else:
                tone = c.muted
            _chevron(painter, center, 4, tone, "right", 1.5)
        painter.restore()


class _TickHeader(QHeaderView):
    """Column titles with a 'tick all' box over the tick column.  Quiet:
    muted caption text, one hairline under it, no section borders."""

    tick_all_clicked = Signal()

    def __init__(self, view: "FileList") -> None:
        super().__init__(Qt.Horizontal, view)
        self._state = Qt.Unchecked
        self._has_rows = False
        self.setSectionsClickable(True)
        self.setSortIndicatorShown(True)
        self.setHighlightSections(False)
        self.setAutoFillBackground(False)
        self.viewport().setAutoFillBackground(False)
        self.setFixedHeight(list_row_height())
        self.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)

    def set_tick_state(self, state: Qt.CheckState, has_rows: bool) -> None:
        if (state, has_rows) != (self._state, self._has_rows):
            self._state, self._has_rows = state, has_rows
            self.viewport().update()

    def tick_state(self) -> Qt.CheckState:
        return self._state

    def check_rect(self) -> QRect:
        cell = QRect(self.sectionViewportPosition(COL_NAME), 0,
                     self.sectionSize(COL_NAME), self.height())
        return _name_geometry(cell, _indicator_size(self.style()))[0]

    def _font(self) -> QFont:
        f = font("caption")
        f.setWeight(QFont.DemiBold)
        return f

    def paintSection(self, painter: QPainter, rect: QRect, logical: int) -> None:  # noqa: N802
        c = colors(self.palette())
        painter.fillRect(rect, mix(c.surface, c.window, 0.60))
        if logical == COL_OPEN:
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        f = self._font()
        fm = QFontMetrics(f)
        painter.setFont(f)
        text = _HEADERS[logical]
        tw = fm.horizontalAdvance(text)
        sorted_here = self.sortIndicatorSection() == logical
        painter.setPen(c.text if sorted_here else c.muted)
        if logical == COL_NAME:
            check, icon_rect, _ = _name_geometry(rect, _indicator_size(self.style()))
            painter.save()
            _draw_check(painter, self, check, self._state, self._has_rows)
            painter.restore()
            painter.setPen(c.text if sorted_here else c.muted)
            x = icon_rect.left()
            painter.drawText(QRect(x, rect.top(), rect.right() - x, rect.height()),
                             Qt.AlignVCenter | Qt.AlignLeft, text)
            arrow_x = x + tw + 9
        elif logical == COL_SIZE:
            right = rect.right() - M
            painter.drawText(QRect(right - tw, rect.top(), tw + 1, rect.height()),
                             Qt.AlignVCenter | Qt.AlignRight, text)
            arrow_x = right - tw - 9
        else:
            x = rect.left() + M
            painter.drawText(QRect(x, rect.top(), rect.width() - M, rect.height()),
                             Qt.AlignVCenter | Qt.AlignLeft, text)
            arrow_x = x + tw + 9
        if sorted_here:
            up = self.sortIndicatorOrder() == Qt.AscendingOrder
            _chevron(painter, QPointF(arrow_x, rect.top() + rect.height() / 2 + 0.5), 3.5,
                     c.text, "up" if up else "down", 1.4)
        painter.restore()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        p = QPainter(self.viewport())
        p.fillRect(QRect(0, self.height() - 1, self.viewport().width(), 1),
                   colors(self.palette()).border)
        p.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        if event.button() == Qt.LeftButton and self.check_rect().adjusted(-4, -4, 4, 4).contains(pos):
            if self._has_rows:
                self.tick_all_clicked.emit()
            event.accept()
            return
        if (self.logicalIndexAt(pos) == COL_OPEN
                and abs(pos.x() - self.sectionViewportPosition(COL_OPEN)) > _GRIP):
            event.accept()        # the › column has no title to sort by
            return
        super().mousePressEvent(event)

    def viewportEvent(self, event) -> bool:  # noqa: N802
        if event.type() == QEvent.ToolTip and self.check_rect().adjusted(-4, -4, 4, 4).contains(event.pos()):
            tip = ("Untick everything" if self._state == Qt.Checked
                   else "Tick everything in this folder")
            QToolTip.showText(event.globalPos(), f"{tip} ({keys.current().tick_all_text})", self)
            return True
        return super().viewportEvent(event)


class FileList(QTreeView):
    """The folder's contents.  A plain click only makes a row current
    (outlined); its tick box, Space, Ctrl+click and Shift+click (a range)
    tick.  A double-click or Enter opens a folder and ticks a file.  A click
    acts when the button comes up, so a row can be dragged out instead
    (drag_requested)."""

    row_clicked = Signal(int, object)     # row, keyboard modifiers: tick
    row_current = Signal(int)              # a plain click made this row current
    row_double_clicked = Signal(int)
    open_clicked = Signal(int)
    toggle_key = Signal(int)
    open_key = Signal(int)                # Enter: opens a folder, ticks a file
    tick_all_key = Signal()
    menu_requested = Signal(int, QPoint)  # row (-1: the empty part), where to show it (global)
    drag_requested = Signal(int)          # a row was dragged far enough to start a drag
    activity = Signal()                   # the pointer or the keyboard is busy here

    def __init__(self, model: _EntryModel, parent=None) -> None:
        super().__init__(parent)
        self._hover_row = -1
        self._hover_zone = ""     # "box" (tick box), "open" (the ›), "row" (the rest)
        self._ring = False        # focus ring only once the keyboard is in use
        self._row_h = list_row_height(self.font())
        # Where and when a click opened a folder: the rest of a double-click
        # must not land on whatever is in the new folder at that spot.
        self._opened_at = (-1.0, QPoint())
        # A left press waiting for its release: (entry path, zone, where, modifiers).
        self._press: tuple[str, str, QPoint, object] | None = None
        self._drop_row = -2       # a drag over: -2 nothing, -1 the folder shown, else a folder row
        self.drops = None         # BrowserPanel's drop handling (None: no drops)
        self.setHeader(_TickHeader(self))
        self.setModel(model)
        model.modelReset.connect(lambda: self._set_hover(-1, ""))
        model.repaint_all.connect(self._repaint_rows)
        self.setItemDelegate(_ListDelegate(self))
        self.setRootIsDecorated(False)
        self.setIndentation(0)
        self.setItemsExpandable(False)
        self.setUniformRowHeights(True)
        self.setAllColumnsShowFocus(True)
        self.setProperty(OWN_HIGHLIGHT, True)     # drawRow: the fill and the ring
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setMouseTracking(True)
        self.setFrameShape(QFrame.NoFrame)
        self.viewport().setAutoFillBackground(False)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        # Columns can be dragged wider than the window; then it scrolls sideways.
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setTextElideMode(Qt.ElideMiddle)
        # contextMenuEvent below: the keyboard's menu needs the current row,
        # not a point (a keyboard menu's point is in the list's coordinates,
        # a mouse's in the rows' area under the titles).
        self.setContextMenuPolicy(Qt.DefaultContextMenu)
        self.setAcceptDrops(True)
        self.setDragEnabled(False)          # dragging out is done by hand (drag_requested)
        self.setDropIndicatorShown(False)
        self.setAccessibleName("Files and folders on the server")
        # Name, Size and Modified can be resized by dragging their edges (a
        # double-click fits one to its contents).  Until the user does, Name
        # takes whatever room the others leave ("auto"); after that their
        # widths stay as set, and the › column, last, takes up the slack.
        # "Fit columns to the window" (right-click the titles) goes back.
        self._auto_fit = True
        self._sizing = False      # set while the widths are changed in code
        self._refit = False       # …and the view changed size meanwhile: plan again
        self._widths: ColumnWidths | None = None
        self.open_width = _OPEN_W   # the › column's hit area (narrower when names need room)
        self.plan: ColumnPlan | None = None
        model.modelReset.connect(self._fit_name)    # another folder: its names may need more room
        header = self.header()
        header.setMinimumSectionSize(_OPEN_NARROW)
        header.setStretchLastSection(True)
        for col in (COL_NAME, COL_SIZE, COL_DATE):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
        header.setSectionResizeMode(COL_OPEN, QHeaderView.Fixed)
        header.sectionResized.connect(self._on_section_resized)
        header.setContextMenuPolicy(Qt.CustomContextMenu)
        header.customContextMenuRequested.connect(self._header_menu)
        self._fit_columns()
        header.setSortIndicator(COL_NAME, Qt.AscendingOrder)
        self.setSortingEnabled(True)

    def tick_header(self) -> _TickHeader:
        return self.header()

    def entry_model(self) -> _EntryModel:
        return self.model()

    def row_height(self) -> int:
        """Every row's height: theme.list_row_height() for the list's font."""
        return self._row_h

    def _repaint_rows(self) -> None:
        self.viewport().update()

    def hover_row(self) -> int:
        return self._hover_row

    def open_hover_row(self) -> int:
        """The folder row whose › is under the pointer."""
        return self._hover_row if self._hover_zone == "open" else -1

    def box_hover_row(self) -> int:
        """The row whose tick box is under the pointer."""
        return self._hover_row if self._hover_zone == "box" else -1

    def folder_hover_row(self) -> int:
        """The folder row under the pointer, anywhere a click would open it."""
        if self._hover_zone in ("row", "open"):
            entry = self.model().entry(self._hover_row)
            if entry is not None and entry.is_dir:
                return self._hover_row
        return -1

    def drop_row(self) -> int:
        """What a drag over the list would drop on: a folder row, -1 for the
        folder shown, -2 for nothing (no drag, or one that can't drop)."""
        return self._drop_row

    def zone_at(self, pos) -> tuple[int, str]:
        """(row, zone) under a viewport point: zone is "box" for the tick box
        (the whole gutter before the icon, so it's easy to hit), "open" for a
        folder's ›, "row" for anywhere else on the row, "" for no row."""
        idx = self.indexAt(pos)
        if not idx.isValid():
            return -1, ""
        row, col = idx.row(), idx.column()
        if col == COL_OPEN:
            entry = self.model().entry(row)
            on_chevron = pos.x() >= self.visualRect(idx).right() - self.open_width
            return row, ("open" if entry is not None and entry.is_dir and on_chevron else "row")
        if col == COL_NAME:
            cell = self.visualRect(idx)
            _, icon_rect, _ = _name_geometry(cell, _indicator_size(self.style()))
            if pos.x() < icon_rect.left() - 3:
                return row, "box"
        return row, "row"

    def column_widths(self) -> ColumnWidths:
        if self._widths is None:
            self._widths = column_widths(self)
        return self._widths

    def name_need(self) -> int:
        """The room the folder's widest name needs (see plan_columns)."""
        return name_need(self.model().widest_name(self.fontMetrics()), self.column_widths())

    def _fit_columns(self) -> None:
        """The standard widths: Size and Modified fit their longest text, the ›
        column is 40 px, Name gets the rest (plan_columns says what gives way
        when names need more).  Only while the user hasn't sized the columns."""
        self._widths = None
        self._fit_name()

    def _fit_name(self) -> None:
        """Auto: Name fills what the other columns leave of the window.  When
        the names need more room the dates lose their times, then step aside,
        so names stay readable and nothing scrolls sideways."""
        if not self._auto_fit:
            return
        _fit_name_column(self)

    def _on_section_resized(self, logical: int, old: int, new: int) -> None:
        # The › column follows the window by itself; any other change not made
        # in code is the user dragging (or double-clicking) a column edge.
        if is_user_resize(self, logical, old, new):
            self._auto_fit = False
            leave_auto_columns(self)

    def columns_auto(self) -> bool:
        """True while Name follows the window (the user hasn't sized columns)."""
        return self._auto_fit

    def fit_columns_to_window(self) -> None:
        self._auto_fit = True
        self._fit_columns()

    def _header_menu(self, pos: QPoint) -> None:
        menu = QMenu(self)
        act = menu.addAction("Fit columns to the window")
        act.setEnabled(not self._auto_fit)
        act.triggered.connect(self.fit_columns_to_window)
        menu.exec(self.header().mapToGlobal(pos))
        let_go(menu)

    def column_state(self) -> str:
        """Column widths and sort order, to remember between runs."""
        raw = bytes(self.header().saveState().toBase64()).decode("ascii")
        return json.dumps({"auto": self._auto_fit, "header": raw})

    def restore_column_state(self, state: str) -> None:
        """Put back what column_state() returned.  Anything unreadable, or
        from a different set of columns, is ignored."""
        try:
            data = json.loads(state) if state else None
            raw = QByteArray.fromBase64(data["header"].encode("ascii"))
            auto = bool(data.get("auto", True))
        except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
            return
        from .downloads_panel import header_state_is_valid
        if not header_state_is_valid(bytes(raw), len(_HEADERS)):
            return
        header = self.header()
        self._sizing = True
        try:
            ok = header.restoreState(raw) and header.count() == len(_HEADERS)
            # Whatever the saved state says, these are how the columns behave.
            header.setStretchLastSection(True)
            header.setMinimumSectionSize(_OPEN_NARROW)
            for col in (COL_NAME, COL_SIZE, COL_DATE):
                header.setSectionResizeMode(col, QHeaderView.Interactive)
            header.setSectionResizeMode(COL_OPEN, QHeaderView.Fixed)
            for col in range(len(_HEADERS)):
                header.setSectionHidden(col, False)     # Modified may have stepped aside
        finally:
            self._sizing = False
        sort_col = header.sortIndicatorSection()
        if not ok or sort_col not in (COL_NAME, COL_SIZE, COL_DATE):
            header.setSortIndicator(COL_NAME, Qt.AscendingOrder)
            sort_col = COL_NAME
        self.sortByColumn(sort_col, header.sortIndicatorOrder())
        self._auto_fit = auto or not ok
        if self._auto_fit:
            self._fit_columns()
        else:
            self.open_width = _OPEN_W

    def resizeEvent(self, event) -> None:  # noqa: N802
        # QAbstractScrollArea: this is the viewport changing size (the window,
        # or the vertical scroll bar coming and going).
        super().resizeEvent(event)
        self._fit_name()

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.FontChange:
            self._row_h = list_row_height(self.font())
            self.header().setFixedHeight(list_row_height(self.font()))
            self._fit_columns()
            self.scheduleDelayedItemsLayout()
        super().changeEvent(event)

    # -- painting ------------------------------------------------------------
    def drawRow(self, painter: QPainter, option, index) -> None:  # noqa: N802
        row = index.row()
        c = colors(self.palette())
        r = QRectF(2, option.rect.top(), self.viewport().width() - 4,
                   option.rect.height() - 1)
        dropping = row == self._drop_row
        fill = self.row_fill(row, c)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if fill is not None:
            painter.setPen(Qt.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(r, RADIUS_SM, RADIUS_SM)
        if dropping or (self._ring and self.hasFocus() and self.currentIndex().row() == row):
            painter.setPen(QPen(c.focus, 2))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(r.adjusted(1, 1, -1, -1), RADIUS_SM, RADIUS_SM)
        painter.restore()
        super().drawRow(painter, option, index)

    def row_fill(self, row: int, c=None) -> QColor | None:
        """The fill behind `row` (None: the card), for readable text on it."""
        c = c or colors(self.palette())
        return row_fill(c, self.model().is_ticked_row(row), row == self._hover_row,
                        row == self._drop_row)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self._drop_row == -1:
            # A drop here goes into the folder shown: outline the whole list.
            p = QPainter(self.viewport())
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(colors(self.palette()).focus, 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(self.viewport().rect()).adjusted(2, 2, -2, -2),
                              RADIUS_SM, RADIUS_SM)
            p.end()

    def _set_hover(self, row: int, zone: str) -> None:
        if (row, zone) != (self._hover_row, self._hover_zone):
            old = self._hover_row
            self._hover_row, self._hover_zone = row, zone
            if self.folder_hover_row() >= 0:
                self.viewport().setCursor(Qt.PointingHandCursor)
            else:
                self.viewport().unsetCursor()
            # Only the rows that changed: a big folder repaints in microseconds.
            self._update_row(old)
            if row != old:
                self._update_row(row)

    def _update_row(self, row: int) -> None:
        model = self.model()
        if row < 0 or model is None or row >= model.rowCount():
            return
        r = self.visualRect(model.index(row, 0))
        if r.isValid():
            self.viewport().update(QRect(0, r.top(), self.viewport().width(), r.height()))

    def _hover_from(self, pos) -> None:
        self._set_hover(*self.zone_at(pos))

    def _opens(self, row: int, zone: str, modifiers) -> bool:
        """Does a double-click here open a folder?  Yes on a folder's row or
        its ›, not on its tick box nor with Shift/Ctrl held."""
        entry = self.model().entry(row)
        if entry is None or not entry.is_dir:
            return False
        if zone == "open":
            return True
        # Shift/Ctrl+click means "add to the ticks", as in a file manager.
        return zone == "row" and not modifiers & (Qt.ShiftModifier | Qt.ControlModifier)

    @staticmethod
    def ticks(zone: str, modifiers) -> bool:
        """Does a single click tick?  Only on the tick box, or with Ctrl or
        Shift held (one more, or a range).  A plain click on the row only
        makes it current: a stray click never changes what is ticked."""
        return zone == "box" or bool(modifiers & (Qt.ShiftModifier | Qt.ControlModifier))

    def _mark_current(self) -> None:
        """Outline the current row after a plain click (where Space ticks)."""
        self._ring = True
        self.viewport().update()

    def _rest_of_open_click(self, pos) -> bool:
        """Is this the second half of a double-click whose first click opened
        a folder?  (The new folder's rows are now under the pointer.)"""
        when, where = self._opened_at
        if when < 0 or time.monotonic() - when > QApplication.doubleClickInterval() / 1000 + 0.05:
            return False
        reach = max(QApplication.styleHints().mouseDoubleClickDistance(), 4)
        return (pos - where).manhattanLength() <= reach * 2

    # -- mouse -------------------------------------------------------------
    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        self._hover_from(pos)
        self.activity.emit()
        press = self._press
        if press is not None and event.buttons() & Qt.LeftButton:
            if (pos - press[2]).manhattanLength() >= QApplication.startDragDistance():
                self._press = None
                row = self.model().row_of(press[0])
                if row >= 0:
                    self.drag_requested.emit(row)
                event.accept()
                return
        super().mouseMoveEvent(event)

    def viewportEvent(self, event) -> bool:  # noqa: N802
        etype = event.type()
        if etype == QEvent.Leave:
            self._set_hover(-1, "")
        elif etype == QEvent.ToolTip:
            row, zone = self.zone_at(event.pos())
            entry = self.model().entry(row)
            if zone == "box" and entry is not None:
                state = self.model().check_state(entry)
                if state == Qt.Checked:
                    tip = "Click to untick"
                elif state == Qt.PartiallyChecked:
                    tip = "Some things inside are ticked · click to tick the whole folder"
                elif entry.is_dir:
                    tip = "Tick to download the whole folder"
                else:
                    tip = "Tick to download this file"
                QToolTip.showText(event.globalPos(), tip, self.viewport())
                return True
        return super().viewportEvent(event)

    def scrollContentsBy(self, dx: int, dy: int) -> None:  # noqa: N802
        super().scrollContentsBy(dx, dy)
        pos = self.viewport().mapFromGlobal(QCursor.pos())
        if self.viewport().rect().contains(pos):
            self._hover_from(pos)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._ring = False
        self._press = None
        self.activity.emit()
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            self.setFocus(Qt.MouseFocusReason)
            if self._rest_of_open_click(pos):
                event.accept()
                return
            row, zone = self.zone_at(pos)
            entry = self.model().entry(row)
            if entry is not None:
                self.setCurrentIndex(self.model().index(row, COL_NAME))
                # Acted on when the button comes up: a press that moves on
                # drags the row out instead.
                self._press = (entry.path, zone, pos, event.modifiers())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            press, self._press = self._press, None
            if press is not None:
                path, zone, _where, modifiers = press
                row = self.model().row_of(path)
                pos = event.position().toPoint()
                if row >= 0 and self.zone_at(pos)[0] == row:
                    if self.ticks(zone, modifiers):
                        self.row_clicked.emit(row, modifiers)
                    else:
                        self._mark_current()
                        self.row_current.emit(row)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        self._press = None        # the release that follows does nothing more
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            row, zone = self.zone_at(pos)
            if row >= 0 and not self._rest_of_open_click(pos):
                if zone == "box":
                    # Two quick clicks on a tick box are two ticks (on, off).
                    self.row_clicked.emit(row, event.modifiers())
                elif self._opens(row, zone, event.modifiers()):
                    self._opened_at = (time.monotonic(), pos)
                    self.open_clicked.emit(row)
                else:
                    self.row_double_clicked.emit(row)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    # -- menus -------------------------------------------------------------
    def contextMenuEvent(self, event) -> None:  # noqa: N802
        if event.reason() == QContextMenuEvent.Mouse:
            # A mouse's menu arrives through the rows' area: its point is there.
            self.menu_requested.emit(self.indexAt(event.pos()).row(), event.globalPos())
        else:
            self.keyboard_menu()
        event.accept()

    def keyboard_menu(self) -> None:
        """The Menu key or Shift+F10: the menu for the current row, shown
        under its name (or for the folder, when no row is current)."""
        cur = self.currentIndex()
        if not cur.isValid():
            self.menu_requested.emit(-1, self.viewport().mapToGlobal(QPoint(L, L)))
            return
        rect = self.visualRect(self.model().index(cur.row(), COL_NAME))
        x = min(max(rect.left(), 0) + 3 * L, self.viewport().width() - 1)
        self.menu_requested.emit(cur.row(), self.viewport().mapToGlobal(QPoint(x, rect.bottom())))

    # -- drops (local files to upload) ---------------------------------------
    def _drop_target(self, pos: QPoint) -> tuple[int, str]:
        """(row, folder) a drop at `pos` goes to: a folder row, or (-1) the
        folder shown."""
        idx = self.indexAt(pos)
        entry = self.model().entry(idx.row()) if idx.isValid() else None
        if entry is not None and entry.is_dir:
            return idx.row(), entry.path
        return -1, self.model().path

    def _set_drop_row(self, row: int) -> None:
        if row != self._drop_row:
            self._drop_row = row
            self.viewport().update()

    def _drag_over(self, event) -> None:
        if self.drops is None:
            event.ignore()
            return
        row, folder = self._drop_target(event.position().toPoint())
        ok = self.drops.hover(event, folder)
        self._set_drop_row(row if ok else -2)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        super().dragEnterEvent(event)       # (it refuses: the rows take no drops of their own)
        self._drag_over(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        super().dragMoveEvent(event)        # scrolls when the drag nears an edge
        self._drag_over(event)

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        super().dragLeaveEvent(event)
        self._set_drop_row(-2)
        if self.drops is not None:
            self.drops.leave()

    def dropEvent(self, event) -> None:  # noqa: N802
        self.stopAutoScroll()
        self.setState(QAbstractItemView.NoState)
        self._set_drop_row(-2)
        if self.drops is None:
            event.ignore()
            return
        _row, folder = self._drop_target(event.position().toPoint())
        self.drops.drop(event, folder)

    # -- keyboard ----------------------------------------------------------
    def focusInEvent(self, event) -> None:  # noqa: N802
        self._ring = event.reason() in _KEYBOARD_REASONS
        super().focusInEvent(event)
        if not self.currentIndex().isValid() and self.model().rowCount() > 0:
            self.setCurrentIndex(self.model().index(0, COL_NAME))
        self.viewport().update()

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        self.viewport().update()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        self.activity.emit()
        if not self._ring:
            self._ring = True
            self.viewport().update()
        cur = self.currentIndex()
        key = event.key()
        mods = event.modifiers()
        if event.matches(QKeySequence.SelectAll):
            self.tick_all_key.emit()
            return
        if key == Qt.Key_F10 and mods & Qt.ShiftModifier:
            self.keyboard_menu()
            return
        if key == Qt.Key_Space and not mods & (Qt.ControlModifier | Qt.AltModifier):
            if cur.isValid():
                self.toggle_key.emit(cur.row())
            return
        if key in (Qt.Key_Return, Qt.Key_Enter):
            if cur.isValid():
                self.open_key.emit(cur.row())
            return
        super().keyPressEvent(event)


# ---- the sidebar ----------------------------------------------------------
class _TreeDelegate(QStyledItemDelegate):
    """Native item content, minus the native highlight (FolderTree draws a
    softer one behind the whole row)."""

    def __init__(self, tree: "FolderTree") -> None:
        super().__init__(tree)
        self._tree = tree

    def initStyleOption(self, option, index) -> None:  # noqa: N802
        super().initStyleOption(option, index)
        option.state = option.state & ~(QStyle.State_Selected | QStyle.State_MouseOver
                                        | QStyle.State_HasFocus)
        kind = index.data(KIND_ROLE)
        if kind in ("loading", "error"):
            c = colors(self._tree.palette())
            pal = QPalette(option.palette)
            pal.setColor(QPalette.Text, c.muted)
            option.palette = pal
        elif index.data(PATH_ROLE) == self._tree.current_path:
            f = QFont(option.font)
            f.setWeight(QFont.DemiBold)
            option.font = f

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        return QSize(super().sizeHint(option, index).width(), self._tree.row_height())

    def paint(self, painter: QPainter, option, index) -> None:
        # By hand: the style moves shortened and bold names sideways by a few
        # pixels, so a folder's subfolders didn't line up.
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        icon_rect = QRect(opt.rect.left() + 2, 0, _ROW_ICON, _ROW_ICON)
        icon_rect.moveTop(opt.rect.center().y() + 1 - _ROW_ICON // 2)
        left = opt.rect.left() + 2
        if not opt.icon.isNull():
            paint_entry_icon(painter, opt.icon, icon_rect,
                             index.data(KIND_ROLE) in ("folder", "top")
                             and index.data(PATH_ROLE) != "/")
            left = icon_rect.right() + 1 + S
        room = QRect(left, opt.rect.top(), opt.rect.right() - XS - left, opt.rect.height())
        painter.save()
        painter.setFont(opt.font)
        painter.setPen(opt.palette.color(QPalette.Text))
        painter.drawText(room, Qt.AlignVCenter | Qt.AlignLeft | Qt.TextSingleLine,
                         QFontMetrics(opt.font).elidedText(opt.text, Qt.ElideMiddle, room.width()))
        painter.restore()
        path = index.data(PATH_ROLE)
        if not path or path == "/" or path != self._tree.start_path():
            return
        # The start folder: a small badge on its folder icon.
        c = colors(self._tree.palette())
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(c.surface, 1.5))
        painter.setBrush(c.focus)
        painter.drawEllipse(QPointF(icon_rect.right() - 1.5, icon_rect.bottom() - 1.5), 3.6, 3.6)
        painter.restore()


class FolderTree(QTreeWidget):
    """The folder tree.  It always starts at "/", the top of the server, with
    the folders on the way down to the start folder open and the start folder
    marked (FileZilla style); it is never re-rooted.  A folder's subfolders
    are asked for the first time it is expanded; a refresh keeps what is
    open, open.

    Folders on the way to the start folder, or to any place typed or reached,
    are "pinned": known to be there without their parent having been listed
    (as with a home folder inside an unreadable /home).  They stay even if
    their parent can't be listed.  Names that don't fit are shortened in the
    middle (the tooltip has them in full); the tree never scrolls sideways,
    so the arrows stay in view.  The folder being shown is the selected item
    (screen readers say which folder is open); the keyboard moves a ring.
    """

    need_listing = Signal(str)       # expanded a folder we haven't listed
    open_requested = Signal(str)     # clicked / Enter on a folder
    retry_requested = Signal(str)    # clicked a "Couldn't open" row
    menu_requested = Signal(object, QPoint)   # item (None: empty space), global point
    activity = Signal()              # the pointer or the keyboard is busy here

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.current_path = ""
        self._by_path: dict[str, QTreeWidgetItem] = {}
        self._home = ""            # the start folder
        self._pinned: set[str] = set()
        self._listed: set[str] = set()   # folders whose subfolders have been listed once
        self._hover_id: int | None = None
        self._quiet = False
        self._ring = False
        self._show_hidden = False
        self._row_h = list_row_height(self.font())
        self._drop_path = ""       # the folder a drag would drop on
        self.drops = None          # BrowserPanel's drop handling (None: no drops)
        self._expand_timer = QTimer(self)
        self._expand_timer.setSingleShot(True)
        self._expand_timer.setInterval(_EXPAND_DELAY)
        self._expand_timer.timeout.connect(self.expand_drop_target)
        self.setHeaderHidden(True)
        self.setColumnCount(1)
        # One column as wide as the tree: long names are shortened in the
        # middle instead of pushing the tree sideways.
        self.header().setStretchLastSection(True)
        self.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.setUniformRowHeights(True)
        # The view's own selection is left alone by clicks and arrows; the
        # open folder is selected in code (set_current).
        self.setSelectionMode(QAbstractItemView.NoSelection)
        # drawRow draws the open folder's highlight and the keyboard's ring.
        self.setProperty(OWN_HIGHLIGHT, True)
        self.setFrameShape(QFrame.NoFrame)
        self.viewport().setAutoFillBackground(False)
        self.setTextElideMode(Qt.ElideMiddle)
        self.setIconSize(QSize(18, 18))
        self.setIndentation(_TREE_INDENT)
        self.setMouseTracking(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setContextMenuPolicy(Qt.DefaultContextMenu)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setAccessibleName("Folders on the server")
        self.setItemDelegate(_TreeDelegate(self))
        self.itemExpanded.connect(self._on_expanded)
        self.itemClicked.connect(self._on_clicked)
        self.itemActivated.connect(self._on_clicked)

    def row_height(self) -> int:
        return self._row_h

    # -- items ---------------------------------------------------------------
    @staticmethod
    def _marker(kind: str, text: str, tip: str = "") -> QTreeWidgetItem:
        item = QTreeWidgetItem([text])
        item.setData(0, KIND_ROLE, kind)
        item.setFlags(Qt.ItemIsEnabled)
        if tip:
            item.setToolTip(0, plain_tooltip(tip))     # may quote a server message
        if kind == "error":
            item.setIcon(0, _themed("dialog-warning"))
        return item

    def _folder_item(self, entry: RemoteEntry, path: str) -> QTreeWidgetItem:
        item = QTreeWidgetItem([entry.name])
        item.setIcon(0, _themed("folder"))
        item.setData(0, PATH_ROLE, path)
        item.setData(0, LOADED_ROLE, False)
        item.setData(0, KIND_ROLE, "folder")
        item.setData(0, ENTRY_ROLE, entry)
        item.setToolTip(0, plain_tooltip(entry.name))
        # An arrow until it is listed, without a "Loading…" row to make.
        item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
        self._by_path[path] = item
        return item

    def item_for(self, path: str) -> QTreeWidgetItem | None:
        return self._by_path.get(_norm(path) or "/")

    def clear_tree(self) -> None:
        self.clear()
        self._by_path.clear()
        self._pinned.clear()
        self._listed.clear()
        self._home = ""
        self.current_path = ""
        self._hover_id = None
        self._drop_path = ""

    def _make_top(self) -> QTreeWidgetItem:
        top = QTreeWidgetItem(["/"])
        top.setIcon(0, _top_icon("/"))
        top.setData(0, PATH_ROLE, "/")
        top.setData(0, LOADED_ROLE, False)
        top.setData(0, KIND_ROLE, "top")
        top.setToolTip(0, "The top of the server")
        top.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
        self._by_path["/"] = top
        self._pinned.add("/")
        return top

    def set_root(self, path: str) -> None:
        """A fresh tree for a start folder: "/" at the top, the folders on
        the way down to `path` open, and `path` (opened) marked as the start
        folder under its own name."""
        path = _norm(path) or "/"
        self.clear_tree()
        self.addTopLevelItem(self._make_top())
        self._home = path
        item = self.reveal(path)
        self._mark_start(item)
        self._quiet = True
        try:
            node = item
            while node is not None:
                node.setExpanded(True)
                node = node.parent()
        finally:
            self._quiet = False

    def _mark_start(self, item: QTreeWidgetItem | None) -> None:
        if item is None:
            return
        path = item.data(0, PATH_ROLE)
        if path == "/":
            item.setToolTip(0, "The top of the server · Start folder: /")
            return
        # Its own name and the usual folder icon; a small badge on the icon
        # (painted by the delegate) and the tooltip say it's the start folder.
        item.setToolTip(0, plain_tooltip(f"Start folder: {path}"))
        item.setData(0, Qt.AccessibleDescriptionRole, "Start folder")

    def start_path(self) -> str:
        return self._home

    def top_path(self) -> str:
        """Always "/" once there is a tree (it is never re-rooted)."""
        return "/" if self._by_path.get("/") is not None else ""

    def is_pinned(self, path: str) -> bool:
        return (_norm(path) or "/") in self._pinned

    def is_listed(self, path: str) -> bool:
        return (_norm(path) or "/") in self._listed

    def _pinned_folder(self, path: str) -> QTreeWidgetItem:
        """An item for a folder we know is there without having listed its
        parent; still unlisted, so expanding it lists it."""
        name = posixpath.basename(path) or "/"
        item = self._folder_item(RemoteEntry(name=name, path=path, is_dir=True), path)
        item.setToolTip(0, plain_tooltip(path))
        self._pinned.add(path)
        return item

    @staticmethod
    def _drop_markers(item: QTreeWidgetItem) -> None:
        for i in reversed(range(item.childCount())):
            if item.child(i).data(0, KIND_ROLE) in ("loading", "error"):
                item.takeChild(i)

    @staticmethod
    def _has_error(item: QTreeWidgetItem) -> bool:
        return any(item.child(i).data(0, KIND_ROLE) == "error" for i in range(item.childCount()))

    @staticmethod
    def _insert_sorted(parent: QTreeWidgetItem, child: QTreeWidgetItem) -> None:
        key = _natural(posixpath.basename(child.data(0, PATH_ROLE)).lower())
        i = 0
        while i < parent.childCount():
            other = parent.child(i).data(0, PATH_ROLE)
            if other and _natural(posixpath.basename(other).lower()) > key:
                break
            i += 1
        parent.insertChild(i, child)

    def reveal(self, path: str) -> QTreeWidgetItem | None:
        """Make sure `path` has an item under "/": add the folders on the way
        down that haven't been listed yet (pinned)."""
        path = _norm(path) or "/"
        item = self._by_path.get(path)
        if item is not None or not path.startswith("/"):
            return item
        node = self._by_path.get("/")
        if node is None:
            return None
        acc = "/"
        for part in [p for p in path.split("/") if p]:
            acc = posixpath.join(acc, part)
            child = self._by_path.get(acc)
            if child is None:
                self._drop_markers(node)
                child = self._pinned_folder(acc)
                self._insert_sorted(node, child)
                self._apply_hidden(child)
            node = child
        return node

    def forget_missing(self, path: str) -> None:
        """A folder we added on the way somewhere turned out not to exist
        (a mistyped location): take it out again.  Listed folders, "/", the
        start folder, the folders above it and above the folder shown stay."""
        path = _norm(path) or "/"
        item = self._by_path.get(path)
        if (item is None or path not in self._pinned or path == "/"
                or _is_under(self._home, path) or item.parent() is None
                or (path != self.current_path and _is_under(self.current_path, path))):
            return
        parent = item.parent()
        parent.removeChild(item)
        self._forget(item)
        self._pinned.discard(path)

    def unlisted_above(self, path: str) -> list[str]:
        """The open folders above `path` (nearest first) whose other
        subfolders haven't been asked for yet: an expanded row that would
        otherwise look as if it held only the way down."""
        out = []
        p = _parent(_norm(path) or "/")
        while p:
            item = self._by_path.get(p)
            if (item is not None and item.isExpanded() and not item.data(0, LOADED_ROLE)
                    and not self._has_error(item)):
                out.append(p)
            p = _parent(p)
        return out

    def populate(self, path: str, listing: Listing) -> None:
        """Show a folder's subfolders, keeping the ones still there (and
        whatever was open beneath them) instead of rebuilding."""
        item = self.item_for(path)
        if item is None:
            return
        path = item.data(0, PATH_ROLE)
        expanded = self._expanded_paths(item)
        keep: dict[str, QTreeWidgetItem] = {}
        for i in range(item.childCount()):
            child = item.child(i)
            child_path = child.data(0, PATH_ROLE)
            if child_path:
                keep[child_path] = child
        folders = [e for e in listing.entries if e.is_dir]
        folders.sort(key=lambda e: _natural(e.name.lower()))
        item.takeChildren()
        children = []
        for entry in folders:
            child_path = _norm(entry.path)
            child = keep.pop(child_path, None)
            if child is None:
                child = self._folder_item(entry, child_path)
            else:
                child.setData(0, ENTRY_ROLE, entry)
            children.append(child)
        kept = [child for child_path, child in keep.items() if child_path in self._pinned]
        for child_path, gone in keep.items():
            if child_path not in self._pinned:
                self._forget(gone)
        if kept:
            # Known to be there though not listed (an unreadable or hidden name).
            children.extend(kept)
            children.sort(key=lambda it: _natural(
                posixpath.basename(it.data(0, PATH_ROLE)).lower()))
        # Mark loaded before re-expanding, or itemExpanded asks again.
        item.setData(0, LOADED_ROLE, True)
        self._listed.add(path)
        item.setChildIndicatorPolicy(QTreeWidgetItem.DontShowIndicatorWhenChildless)
        if path not in (self._home, "/") and item.data(0, KIND_ROLE) == "folder":
            entry = item.data(0, ENTRY_ROLE)
            name = entry.name if isinstance(entry, RemoteEntry) else posixpath.basename(path)
            item.setToolTip(0, plain_tooltip(path if path in self._pinned else name))
        item.addChildren(children)
        if not self._show_hidden:
            for child in children:
                self._apply_hidden(child)
        self._quiet = True
        try:
            for p in expanded:
                node = self._by_path.get(p)
                if node is not None:
                    node.setExpanded(True)
        finally:
            self._quiet = False
        if self.current_path:
            node = self._by_path.get(self.current_path)
            if node is not None:
                if self.currentItem() is None:
                    self.setCurrentItem(node)
                self._select(node)

    def _expanded_paths(self, item: QTreeWidgetItem) -> list[str]:
        out: list[str] = []
        stack = [item]
        while stack:
            node = stack.pop()
            if node.isExpanded() and node.data(0, PATH_ROLE):
                out.append(node.data(0, PATH_ROLE))
            stack.extend(node.child(i) for i in range(node.childCount()))
        return out

    def _forget(self, item: QTreeWidgetItem) -> None:
        """Drop a removed subtree from the path index."""
        stack = [item]
        while stack:
            node = stack.pop()
            path = node.data(0, PATH_ROLE)
            if path and self._by_path.get(path) is node:
                del self._by_path[path]
                self._pinned.discard(path)
                self._listed.discard(path)
            stack.extend(node.child(i) for i in range(node.childCount()))

    def mark_failed(self, path: str, message: str = "") -> None:
        item = self.item_for(path)
        if item is None:
            return
        if any(item.child(i).data(0, PATH_ROLE) for i in range(item.childCount())):
            # A refresh failed, but what we listed before is still the best we
            # know; throwing it away would make a whole subtree vanish.  A
            # folder on the way to somewhere that the server won't list (often
            # /home on a shared server) keeps the way down, quietly.
            self._drop_markers(item)
            item.setData(0, LOADED_ROLE, True)
            if path not in self._listed:
                base = "The top of the server" if path == "/" else path
                item.setToolTip(0, plain_tooltip(
                    f"{base}\nThe server doesn't show what else is in this folder."))
            return
        # Nothing listed yet: say so, and stay unloaded so re-expanding retries.
        tip = "Couldn't open this folder"
        if message:
            tip += f": {message}"
        item.takeChildren()
        item.addChild(self._marker("error", "Couldn't open", tip + "\nClick to try again."))
        item.setData(0, LOADED_ROLE, False)

    def mark_loading(self, path: str) -> None:
        item = self.item_for(path)
        if item is None:
            return
        if self._has_error(item):
            item.takeChildren()
            item.addChild(self._marker("loading", "Loading…"))

    def _select(self, item: QTreeWidgetItem | None) -> None:
        """The folder shown is the view's selected item: what screen readers
        announce as the open folder."""
        sel = self.selectionModel()
        if item is None:
            sel.clearSelection()
        else:
            sel.select(self.indexFromItem(item), QItemSelectionModel.ClearAndSelect)

    def set_current(self, path: str) -> None:
        """Highlight (select) the folder being shown, opening the folders
        above it to reveal it."""
        old = self.current_path
        self.current_path = path
        item = self.reveal(path)
        if item is not None:
            self._quiet = True
            try:
                parent = item.parent()
                while parent is not None:
                    parent.setExpanded(True)
                    parent = parent.parent()
            finally:
                self._quiet = False
            self.setCurrentItem(item)
            self._select(item)
            self.scrollToItem(item)
        else:
            self.setCurrentItem(None)
            self._select(None)
        if not self._show_hidden:
            for p in (old, path):              # a hidden folder on the way shows while in use
                while p:
                    node = self._by_path.get(p)
                    if node is not None:
                        self._apply_hidden(node)
                    p = _parent(p)
        self.viewport().update()

    # -- hidden folders --------------------------------------------------------
    def set_show_hidden(self, on: bool) -> None:
        on = bool(on)
        if on == self._show_hidden:
            return
        self._show_hidden = on
        for item in list(self._by_path.values()):
            self._apply_hidden(item)

    def _apply_hidden(self, item: QTreeWidgetItem) -> None:
        path = item.data(0, PATH_ROLE)
        if not path or path == "/":
            return
        hide = (not self._show_hidden and _is_hidden(posixpath.basename(path))
                and not _is_under(self.current_path, path) and not _is_under(self._home, path))
        if item.isHidden() != hide:
            item.setHidden(hide)

    # -- reactions -----------------------------------------------------------
    def _on_expanded(self, item: QTreeWidgetItem) -> None:
        if self._quiet or item.data(0, LOADED_ROLE):
            return
        path = item.data(0, PATH_ROLE)
        if not path:
            return
        if self._has_error(item):
            self.mark_loading(path)
            self.retry_requested.emit(path)
            return
        if not any(item.child(i).data(0, KIND_ROLE) == "loading" for i in range(item.childCount())):
            item.addChild(self._marker("loading", "Loading…"))
        self.need_listing.emit(path)

    def _on_clicked(self, item: QTreeWidgetItem, _column: int = 0) -> None:
        kind = item.data(0, KIND_ROLE)
        if kind in ("top", "folder"):
            self.open_requested.emit(item.data(0, PATH_ROLE))
        elif kind == "error" and item.parent() is not None:
            path = item.parent().data(0, PATH_ROLE)
            self.mark_loading(path)
            self.retry_requested.emit(path)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        if event.reason() == QContextMenuEvent.Mouse:
            # A mouse's menu arrives through the rows' area: its point is there.
            self.menu_requested.emit(self.itemAt(event.pos()), event.globalPos())
        else:
            self.keyboard_menu()
        event.accept()

    def keyboard_menu(self) -> None:
        """The Menu key or Shift+F10: the menu for the current folder,
        shown under its name."""
        item = self.currentItem()
        rect = self.visualItemRect(item) if item is not None else QRect(0, 0, 0, 0)
        x = min(max(rect.left(), 0) + 3 * L, self.viewport().width() - 1)
        self.menu_requested.emit(item, self.viewport().mapToGlobal(QPoint(x, rect.bottom())))

    def keyPressEvent(self, event) -> None:  # noqa: N802
        self.activity.emit()
        if not self._ring:
            self._ring = True
            self.viewport().update()
        key = event.key()
        if key == Qt.Key_Space and self.currentItem() is not None:
            self._on_clicked(self.currentItem())
            return
        if key == Qt.Key_F10 and event.modifiers() & Qt.ShiftModifier:
            self.keyboard_menu()
            return
        if sys.platform == "darwin" and key in (Qt.Key_Return, Qt.Key_Enter) \
                and self.currentItem() is not None:
            # Qt on macOS starts renaming on Return instead of opening; open
            # the folder, as on Linux.
            self.itemActivated.emit(self.currentItem(), self.currentColumn())
            event.ignore()
            return
        super().keyPressEvent(event)

    # -- drops (local files to upload) ---------------------------------------
    def _drop_folder(self, pos: QPoint) -> str:
        item = self.itemAt(pos)
        if item is not None and item.data(0, KIND_ROLE) in ("loading", "error"):
            item = item.parent()
        return (item.data(0, PATH_ROLE) or "") if item is not None else ""

    def drop_path(self) -> str:
        """The folder a drag over the tree would drop on ("" for none)."""
        return self._drop_path

    def _set_drop_path(self, path: str) -> None:
        if path != self._drop_path:
            self._drop_path = path
            if path:
                self._expand_timer.start()       # hovering a while opens it
            else:
                self._expand_timer.stop()
            self.viewport().update()

    def expand_drop_target(self) -> None:
        """A drag has rested on a folder: open it, to drop further in."""
        item = self._by_path.get(self._drop_path) if self._drop_path else None
        if item is not None and not item.isExpanded():
            item.setExpanded(True)

    def _drag_over(self, event) -> None:
        if self.drops is None:
            event.ignore()
            return
        folder = self._drop_folder(event.position().toPoint())
        ok = self.drops.hover(event, folder)
        self._set_drop_path(folder if ok else "")

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        super().dragEnterEvent(event)       # (it refuses: the items take no drops of their own)
        self._drag_over(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        super().dragMoveEvent(event)        # scrolls when the drag nears an edge
        self._drag_over(event)

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        super().dragLeaveEvent(event)
        self._set_drop_path("")
        if self.drops is not None:
            self.drops.leave()

    def dropEvent(self, event) -> None:  # noqa: N802
        self.stopAutoScroll()
        self.setState(QAbstractItemView.NoState)
        self._set_drop_path("")
        if self.drops is None:
            event.ignore()
            return
        self.drops.drop(event, self._drop_folder(event.position().toPoint()))

    # -- painting ------------------------------------------------------------
    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        idx = self.indexAt(event.position().toPoint())
        hid = idx.internalId() if idx.isValid() and idx.data(KIND_ROLE) != "loading" else None
        if hid != self._hover_id:
            self._hover_id = hid
            self.viewport().update()
        self.activity.emit()
        super().mouseMoveEvent(event)

    def viewportEvent(self, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Leave and self._hover_id is not None:
            self._hover_id = None
            self.viewport().update()
        return super().viewportEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._ring = False
        self.activity.emit()
        super().mousePressEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802
        self._ring = event.reason() in _KEYBOARD_REASONS
        super().focusInEvent(event)
        self.viewport().update()

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        self.viewport().update()

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.FontChange:
            self._row_h = list_row_height(self.font())
            self.scheduleDelayedItemsLayout()
        super().changeEvent(event)

    def drawBranches(self, painter: QPainter, rect: QRect, index) -> None:  # noqa: N802
        # Just a quiet chevron; no connecting lines.
        if not self.model().hasChildren(index):
            return
        c = colors(self.palette())
        x = rect.right() - self.indentation() / 2 + 1.5
        y = rect.top() + rect.height() / 2 + 0.5
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        _chevron(painter, QPointF(x, y), 3.5, c.muted,
                 "down" if self.isExpanded(index) else "right", 1.4)
        painter.restore()

    def drawRow(self, painter: QPainter, option, index) -> None:  # noqa: N802
        kind = index.data(KIND_ROLE)
        if kind != "loading":
            c = colors(self.palette())
            r = QRectF(2, option.rect.top(), self.viewport().width() - 4,
                       option.rect.height() - 1)
            path = index.data(PATH_ROLE)
            current = kind in ("top", "folder") and path == self.current_path
            hovered = index.internalId() == self._hover_id
            dropping = bool(path) and path == self._drop_path
            painter.save()
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            if dropping:
                painter.setBrush(mix(c.accent_soft, c.accent, 0.16))
                painter.drawRoundedRect(r, RADIUS_SM, RADIUS_SM)
            elif current:
                fill = _current_fill(c)
                painter.setBrush(mix(fill, c.accent, 0.08) if hovered else fill)
                painter.drawRoundedRect(r, RADIUS_SM, RADIUS_SM)
                # A bar at the start of the row: the open folder at a glance.
                painter.setBrush(c.focus)
                painter.drawRoundedRect(QRectF(r.left() + 2, r.top() + 5, 3, r.height() - 10),
                                        1.5, 1.5)
            elif hovered:
                painter.setBrush(c.surface_hover)
                painter.drawRoundedRect(r, RADIUS_SM, RADIUS_SM)
            if dropping or (self._ring and self.hasFocus() and index == self.currentIndex()):
                painter.setPen(QPen(c.focus, 2))
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(r.adjusted(1, 1, -1, -1), RADIUS_SM, RADIUS_SM)
            painter.restore()
        super().drawRow(painter, option, index)


# ---- the path bar -----------------------------------------------------------
class _Field(QWidget):
    """A rounded box that looks like a text field; hosts breadcrumbs or a
    frameless QLineEdit, and shows the accent outline while focused."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_Hover)
        self.setFixedHeight(control_height(self.font()))
        self.body = QHBoxLayout(self)
        self.body.setContentsMargins(XS, 1, XS, 1)
        self.body.setSpacing(XS)
        QApplication.instance().focusChanged.connect(self._focus_moved)

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.FontChange:
            self.setFixedHeight(control_height(self.font()))

    def _holds(self, widget) -> bool:
        return widget is not None and (widget is self or self.isAncestorOf(widget))

    def _focus_moved(self, old, new) -> None:
        if self._holds(old) or self._holds(new):
            self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = colors(self.palette())
        focused = self._holds(QApplication.focusWidget())
        if self.underMouse() and self.isEnabled():
            border = mix(c.border, c.text, 0.22)
        else:
            border = c.border
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if focused:
            # Use the same visible ring for the breadcrumb and the editor.
            p.setPen(QPen(c.focus, 2))
            inset = 1.0
        else:
            p.setPen(QPen(border, 1))
            inset = 0.5
        p.setBrush(self.palette().color(QPalette.Base))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(inset, inset, -inset, -inset),
                          RADIUS_SM, RADIUS_SM)
        p.end()


class _PathEdit(QLineEdit):
    cancelled = Signal()
    tab_out = Signal(bool)     # Tab (True) / Shift+Tab (False) while typing

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.cancelled.emit()
            return
        super().keyPressEvent(event)

    def focusNextPrevChild(self, next_: bool) -> bool:  # noqa: N802
        # The location bar decides where Tab goes from here (not back into
        # itself, which would start typing again).
        self.tab_out.emit(next_)
        return True

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        # Switching windows (to copy a path) or opening a menu keeps it open.
        if event.reason() not in (Qt.ActiveWindowFocusReason, Qt.PopupFocusReason):
            self.cancelled.emit()


class _FilterEdit(QLineEdit):
    leave_down = Signal()    # Down / Enter: carry on in the list
    room_changed = Signal()  # in use or not: a narrow pane shares its row again

    def __init__(self) -> None:
        super().__init__()
        self.setFrame(False)
        self.setAccessibleName("Search the server folder")
        self.setAccessibleDescription("Filter by name. Press Down to move to the results.")
        self.setToolTip(f"Show only names containing these words ({keys.current().filter_text})")
        self.setClearButtonEnabled(True)
        self.addAction(_themed("search", "edit-find"), QLineEdit.LeadingPosition)
        self.setPlaceholderText("Search this folder")
        self.textChanged.connect(self.room_changed)

    def in_use(self) -> bool:
        return self.hasFocus() or bool(self.text())

    def focusInEvent(self, event) -> None:  # noqa: N802
        super().focusInEvent(event)
        self.room_changed.emit()

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        self.room_changed.emit()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        # Leave room for the leading magnifier, margins and text cursor.
        room = self.contentsRect().width() - self.style().pixelMetric(QStyle.PM_SmallIconSize) - 16
        fm = self.fontMetrics()
        for phrase in ("Search this folder", "Search", ""):
            if not phrase or fm.horizontalAdvance(phrase) <= room:
                self.setPlaceholderText(phrase)
                break

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape and self.text():
            self.clear()
            return
        if event.key() in (Qt.Key_Down, Qt.Key_Return, Qt.Key_Enter):
            self.leave_down.emit()
            return
        super().keyPressEvent(event)


_FILTER_MIN = 28         # the search box gives way down to this (its magnifier alone)…
_FILTER_MAX = 170        # …from this, before the current folder's breadcrumb is cut
_FILTER_WORDS = 90       # …but it is never a magnifier with an empty stub beside it
_FILTER_USED = 120       # …but keeps this much while it is being used
_CRUMB_SEP = 12


def crumbs_needed_width(chips: list[QToolButton], more: QToolButton) -> int:
    """The narrowest a breadcrumb strip can be with the current folder's chip
    whole: the first chip, "…" for the folders in between, and the last."""
    if not chips:
        return 0

    def whole(chip: QToolButton) -> int:
        fm = chip.fontMetrics()
        full = chip.property("full") or ""
        pad = chip.sizeHint().width() - fm.horizontalAdvance(chip.text())
        return pad + fm.horizontalAdvance(fm.elidedText(full, Qt.ElideMiddle, _CHIP_MAX)) + 2

    first, last = chips[0], chips[-1]
    if len(chips) == 1:
        total = whole(first)
    elif len(chips) == 2:
        total = whole(first) + _CRUMB_SEP + whole(last)
    else:
        total = whole(first) + _CRUMB_SEP + more.sizeHint().width() + _CRUMB_SEP + whole(last)
    return total + 2 * XS


def fit_filter_to_path(loc: "_Field", filter_box: QWidget, crumbs_need: int,
                       lo: int = _FILTER_MIN, hi: int = _FILTER_MAX) -> None:
    """In a path row, the search box shrinks (down to `lo`) before the
    breadcrumbs have to cut the current folder's name."""
    avail = loc.width() + filter_box.width()
    if avail <= 0:
        return
    m = loc.body.contentsMargins()
    room = avail - crumbs_need - m.left() - m.right()
    edit = filter_box.findChild(_FilterEdit)
    if edit is not None and edit.in_use():
        lo = max(lo, _FILTER_USED)
    width = max(lo, min(hi, room))
    if width < _FILTER_WORDS and lo < width:
        width = lo              # no room for a word: just the magnifier, and more path
    if not filter_box.minimumWidth() == filter_box.maximumWidth() == width:
        filter_box.setFixedWidth(width)


class _CrumbStrip(QWidget):
    """'/ › home › user › TV Shows' as clickable chips.  When the path is too
    long the middle folders fold into a '…' chip; click the empty space to type."""

    chip_clicked = Signal(str)
    edit_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.IBeamCursor)
        self.setToolTip(f"Click to type or paste a location ({keys.current().location_text})")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setMinimumWidth(48)
        self.setAcceptDrops(True)        # a breadcrumb takes files to upload into it
        self.drops = None                # BrowserPanel's drop handling
        self._drop_chip: QToolButton | None = None
        self._crumbs: list[tuple[str, str]] = []
        self._chips: list[QToolButton] = []
        self._hidden: list[int] = []
        self._seps: list[float] = []
        self._more = self._chip("…")
        self._more_menu: QMenu | None = None
        self._more.setToolTip("Show the folders in between")
        self._more.setAccessibleName("Show the folders in between")
        self._more.clicked.connect(self._show_more)
        self._more.hide()

    def _chip(self, text: str) -> QToolButton:
        chip = QToolButton(self)
        set_role(chip, "chip")
        chip.setCursor(Qt.PointingHandCursor)
        chip.setFocusPolicy(Qt.NoFocus)
        chip.setAutoRaise(True)
        chip.setText(text)
        return chip

    def set_crumbs(self, crumbs: list[tuple[str, str]]) -> None:
        self._drop_chip = None
        for chip in self._chips:
            chip.hide()
            chip.deleteLater()
        self._chips = []
        self._crumbs = list(crumbs)
        last = len(crumbs) - 1
        for i, (text, path) in enumerate(crumbs):
            chip = self._chip(text)
            chip.setProperty("full", text)
            chip.setProperty("path", path)
            if i == last:
                chip.setProperty("current", True)
                set_role(chip, "chip")      # re-polish: the theme bolds current chips
            chip.setToolTip("The top of the server" if path == "/" else plain_tooltip(path))
            chip.setAccessibleName(f"Go to {text}")
            chip.clicked.connect(lambda _=False, p=path: self.chip_clicked.emit(p))
            self._chips.append(chip)
        self.setAccessibleName("Location: " + " › ".join(t for t, _ in crumbs))
        self._relayout()

    @staticmethod
    def _fit(chip: QToolButton, width: int) -> None:
        full = chip.property("full") or ""
        chip.setText(_no_mnemonic(chip.fontMetrics().elidedText(full, Qt.ElideMiddle,
                                                               max(16, width))))

    def _relayout(self) -> None:
        chips = self._chips
        self._seps = []
        if not chips:
            self._more.hide()
            self.update()
            return
        for chip in chips:
            self._fit(chip, _CHIP_MAX)
        sep_w = _CRUMB_SEP
        avail = self.width() - 2 * XS
        widths = [chip.sizeHint().width() for chip in chips]
        more_w = self._more.sizeHint().width()
        n = len(chips)
        hidden: list[int] = []

        more = True

        def needed() -> int:
            shown = [i for i in range(n) if i not in hidden]
            total = sum(widths[i] for i in shown) + sep_w * (len(shown) - 1)
            return total + (more_w + sep_w if hidden and more else 0)

        k = 1
        while needed() > avail and k < n - 1:
            hidden.append(k)
            k += 1
        if needed() > avail and n > 1:
            hidden.insert(0, 0)     # very narrow: "… › current", the rest in the "…" menu
        if needed() > avail:
            more = False            # narrowest: the current folder alone (Up and Back still work)
        self._hidden = hidden
        more = more and bool(hidden)
        seq = ([chips[0]] if 0 not in hidden else []) + ([self._more] if more else []) + \
              [chips[i] for i in range(1, n) if i not in hidden]
        for i in hidden:
            chips[i].hide()
        self._more.setVisible(more)
        x, h = XS, self.height()
        for j, w in enumerate(seq):
            if j:
                self._seps.append(x + sep_w / 2)
                x += sep_w
            hint = w.sizeHint()
            room = self.width() - XS - x
            if w is seq[-1] and hint.width() > room and w is not self._more:
                pad = hint.width() - w.fontMetrics().horizontalAdvance(w.text())
                self._fit(w, room - pad - 2)
                hint = w.sizeHint()
            ww = max(0, min(hint.width(), self.width() - XS - x))
            w.setGeometry(x, (h - hint.height()) // 2, ww, hint.height())
            w.show()
            x += ww
        self.update()

    def needed_width(self) -> int:
        """See crumbs_needed_width."""
        return crumbs_needed_width(self._chips, self._more)

    def _show_more(self) -> None:
        menu = self._more_menu
        if menu is None:
            menu = self._more_menu = QMenu(self)     # one menu, refilled each time
        menu.clear()
        for i in self._hidden:
            text, path = self._crumbs[i]
            act = menu.addAction(_themed("folder"), _no_mnemonic(text))
            act.triggered.connect(lambda _=False, p=path: self.chip_clicked.emit(p))
        menu.popup(self._more.mapToGlobal(self._more.rect().bottomLeft()))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._relayout()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.edit_requested.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def chip_for(self, path: str) -> QToolButton | None:
        return next((c for c in self._chips if c.property("path") == path), None)

    def drop_path(self) -> str:
        """The folder of the breadcrumb a drag would drop on ("" for none)."""
        return (self._drop_chip.property("path") or "") if self._drop_chip is not None else ""

    def _chip_at(self, pos: QPoint) -> QToolButton | None:
        w = self.childAt(pos)
        return w if w in self._chips and w.isVisible() else None

    def _set_drop_chip(self, chip: QToolButton | None) -> None:
        if chip is not self._drop_chip:
            self._drop_chip = chip
            self.update()

    def _drag_over(self, event) -> None:
        chip = self._chip_at(event.position().toPoint())
        folder = (chip.property("path") or "") if chip is not None else ""
        ok = self.drops is not None and self.drops.hover(event, folder)
        if self.drops is None:
            event.ignore()
        self._set_drop_chip(chip if ok else None)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        self._drag_over(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        self._drag_over(event)

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._set_drop_chip(None)
        if self.drops is not None:
            self.drops.leave()

    def dropEvent(self, event) -> None:  # noqa: N802
        chip = self._chip_at(event.position().toPoint())
        self._set_drop_chip(None)
        if self.drops is None or chip is None:
            event.ignore()
            if self.drops is not None:
                self.drops.leave()
            return
        self.drops.drop(event, chip.property("path") or "")

    def paintEvent(self, _event) -> None:  # noqa: N802
        if not self._seps and self._drop_chip is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = colors(self.palette())
        if self._drop_chip is not None:
            # The breadcrumb a drop would go to (the chip itself is see-through).
            r = QRectF(self._drop_chip.geometry()).adjusted(0.5, 0.5, -0.5, -0.5)
            p.setPen(QPen(c.focus, 1.5))
            p.setBrush(mix(c.accent_soft, c.accent, 0.16))
            p.drawRoundedRect(r, RADIUS_SM, RADIUS_SM)
        cy = self.height() / 2
        for x in self._seps:
            _chevron(p, QPointF(x, cy), 3.5, c.muted, "right", 1.3)
        p.end()


class _LocationBar(_Field):
    """Breadcrumbs normally; a text box for typing or pasting a path.

    A Tab stop: Tab (or Shift+Tab) arriving here turns it into the text box
    with the path selected; Esc goes back to the breadcrumbs (Enter or Space
    types again); Tab moves on.  Offline it shows the last path, greyed."""

    navigate = Signal(str)
    focus_elsewhere = Signal()   # editing ended and focus needs a new home

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFocusPolicy(Qt.TabFocus)
        self.setAccessibleName("Location on the server")
        self._path = ""
        self._prev_focus: QWidget | None = None
        self._stack = QStackedWidget()
        self.crumbs = _CrumbStrip()
        self.edit = _PathEdit()
        self.edit.setFrame(False)
        self.edit.setPlaceholderText("Type or paste a location on the server")
        self.edit.setAccessibleName("Location on the server")
        self.edit.setToolTip("Press Enter to go there, Esc to cancel")
        self._stack.addWidget(self.crumbs)
        self._stack.addWidget(self.edit)
        self.body.setContentsMargins(2, 1, 2, 1)
        self.body.addWidget(self._stack)
        self.crumbs.chip_clicked.connect(self.navigate.emit)
        self.crumbs.edit_requested.connect(self.start_editing)
        self.edit.returnPressed.connect(self._commit)
        self.edit.cancelled.connect(self.cancel_editing)
        self.edit.tab_out.connect(self._tab_out)

    def focusInEvent(self, event) -> None:  # noqa: N802
        super().focusInEvent(event)
        if event.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason) and not self.is_editing():
            self.start_editing()
        self.update()

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        self.update()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        # The breadcrumbs have the focus (after Esc): Enter or Space types.
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space) and not self.is_editing():
            self.start_editing()
            return
        super().keyPressEvent(event)

    def _tab_out(self, forward: bool) -> None:
        """Tab or Shift+Tab while typing: back to the breadcrumbs and on to
        the next (or previous) control, as if the bar were one stop."""
        self._prev_focus = None
        self.setFocus(Qt.OtherFocusReason)
        self._stack.setCurrentWidget(self.crumbs)
        self.update()
        QWidget.focusNextPrevChild(self, forward)

    def set_path(self, path: str, root: str = "") -> None:
        """The real path, folder by folder from /, as any file manager shows it."""
        self._path = path
        crumbs: list[tuple[str, str]] = []
        if path:
            crumbs.append(("/", "/"))
            acc = "/"
            for part in [p for p in path.split("/") if p]:
                acc = posixpath.join(acc, part)
                crumbs.append((part, acc))
        self.crumbs.set_crumbs(crumbs)
        if self.is_editing():
            self.edit.setText(path)

    def is_editing(self) -> bool:
        return self._stack.currentWidget() is self.edit

    def start_editing(self) -> None:
        if not self.isEnabled():
            return
        if not self.is_editing():
            self._prev_focus = QApplication.focusWidget()
        self.edit.setText(self._path)
        self._stack.setCurrentWidget(self.edit)
        self.edit.setFocus(Qt.ShortcutFocusReason)
        self.edit.selectAll()
        self.update()

    def cancel_editing(self) -> None:
        if not self.is_editing():
            return
        had_focus = self.edit.hasFocus()
        self._stack.setCurrentWidget(self.crumbs)
        self.update()
        if had_focus:      # Esc / Enter: give focus back (a click elsewhere keeps it there)
            prev, self._prev_focus = self._prev_focus, None
            try:
                if prev is not None and prev is not self.edit and prev.isVisible():
                    prev.setFocus(Qt.OtherFocusReason)
                    return
            except RuntimeError:     # that widget has gone
                pass
            self.focus_elsewhere.emit()

    def _commit(self) -> None:
        text = self.edit.text().strip()
        self.cancel_editing()
        if text:
            self.navigate.emit(text)


class _Banner(QFrame):
    """'Couldn't refresh this folder' over a list we still have."""

    retry = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        set_role(self, "note-danger")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(M, XS + 2, XS + 2, XS + 2)
        lay.setSpacing(S)
        self._badge = badge = QLabel()
        self.refresh_icon()
        self.text = QLabel()
        self.text.setTextFormat(Qt.PlainText)        # quotes the server's message
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        again = SecondaryButton("Try again")
        again.clicked.connect(self.retry.emit)
        close = IconButton(_themed("window-close", "dialog-close"), "Dismiss")
        close.clicked.connect(self.hide)
        lay.addWidget(badge, 0, Qt.AlignVCenter)
        lay.addWidget(self.text, 1)
        lay.addWidget(again, 0, Qt.AlignVCenter)
        lay.addWidget(close, 0, Qt.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)

    def refresh_icon(self) -> None:
        self._badge.setPixmap(_themed("dialog-warning").pixmap(18, 18))

    def show_message(self, message: str) -> None:
        text = "Couldn't refresh this folder"
        self.text.setText(f"{text}. {message}" if message else f"{text}.")
        self.show()


class _DropHint(QWidget):
    """"Upload to /path" while files are dragged over the panel: a pill at
    the bottom of the list, never in the way of the rows' text."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._text = ""
        self.hide()

    def text(self) -> str:
        return self._text

    def show_text(self, text: str, area: QRect) -> None:
        """Show `text` (plain, middle-shortened to fit) centred at the
        bottom of `area` (parent coordinates)."""
        self._text = text
        fm = QFontMetrics(self.font())
        room = max(80, area.width() - 2 * L)
        shown = fm.elidedText(text, Qt.ElideMiddle, room - 2 * M)
        w = min(room, fm.horizontalAdvance(shown) + 2 * M + 2)
        h = fm.height() + 2 * S
        self.setProperty("shown", shown)
        self.setGeometry(area.center().x() - w // 2, area.bottom() - h - M, w, h)
        self.raise_()
        self.show()
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = colors(self.palette())
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(c.primary)
        r = QRectF(self.rect())
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        p.setPen(c.accent_text)
        p.drawText(self.rect(), Qt.AlignCenter, self.property("shown") or "")
        p.end()


class _StatePage(QWidget):
    """Illustration, title, sentence and at most one button, centred: loading,
    empty, error, connecting, not connected.

    Laid out by hand so it fits any height without overlapping or clipping:
      full     illustration above the words, roomy margins
      stacked  no illustration (a busy page keeps a small spinner beside its
               title), tighter margins
      row      the words on the left and the button beside them
    and, as a last resort, the sentence goes too."""

    action_clicked = Signal()

    _ICON = 48
    _SPIN = 24
    _MINI = 16
    _TITLE_W = 520
    _TEXT_W = 440

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.mode = "full"
        self._busy = False
        self._action = False
        self._art: QIcon | None = None
        self._icon = QLabel(self)
        self._icon.setFixedSize(self._ICON, self._ICON)
        self._icon.setAlignment(Qt.AlignCenter)
        self._spinner = Spinner(self._SPIN, self)
        self._mini = Spinner(self._MINI, self)
        self.title = label("", "heading", wrap=True, parent=self)
        self.message = label("", "body", role="muted", wrap=True, parent=self)
        self.button = SecondaryButton("", parent=self)
        self.button.clicked.connect(self.action_clicked.emit)
        for w in (self._icon, self._spinner, self._mini, self.message, self.button):
            w.hide()
        # Files dropped on an empty folder's page go into that folder.
        self.drops = None
        self.setAcceptDrops(True)

    def _drag_over(self, event) -> None:
        if self.drops is None:
            event.ignore()
            return
        self.drops.hover(event, self.drops.page_folder())

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        self._drag_over(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        self._drag_over(event)

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        if self.drops is not None:
            self.drops.leave()

    def dropEvent(self, event) -> None:  # noqa: N802
        if self.drops is None:
            event.ignore()
            return
        self.drops.drop(event, self.drops.page_folder())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(160, 48)     # it adapts; never hold the panel open

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(480, 320)

    def set_content(self, icon_: QIcon | None, title: str, message: str = "",
                    action: str | None = None, busy: bool = False,
                    primary: bool = False) -> None:
        self._busy = busy
        self._art = None if busy else icon_
        if self._art is not None:
            self._icon.setPixmap(self._art.pixmap(QSize(self._ICON, self._ICON),
                                                  self.devicePixelRatioF()))
        self.title.setText(title)
        self.message.setText(message)
        self._action = bool(action)
        if action:
            self.button.setText(action)
            set_role(self.button, "primary" if primary else "secondary")
            self.button.setMinimumHeight(control_height())
        self._relayout()

    # -- layout ----------------------------------------------------------------
    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._relayout()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._relayout()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._relayout()

    @staticmethod
    def _natural_width(lab: QLabel) -> int:
        return lab.fontMetrics().horizontalAdvance(lab.text()) + 2

    @staticmethod
    def _balanced_width(lab: QLabel, width: int) -> int:
        """The narrowest width that wraps into no more lines than `width`
        does, so a wrapped sentence doesn't leave one word on its own."""
        height = lab.heightForWidth(width)
        if not lab.text() or height <= lab.fontMetrics().lineSpacing() * 1.5:
            return width
        lo, hi = width // 2, width
        while hi - lo > 4:
            mid = (lo + hi) // 2
            if lab.heightForWidth(mid) > height:
                lo = mid
            else:
                hi = mid
        return hi

    def _relayout(self) -> None:
        if not hasattr(self, "button"):
            return                      # a style event while still being built
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return
        has_msg = bool(self.message.text())
        has_btn = self._action
        art = self._SPIN if self._busy else (self._ICON if self._art is not None else 0)
        bw = bh = 0
        if has_btn:
            hint = self.button.sizeHint()
            bw = min(hint.width(), w - 2 * S)
            bh = max(hint.height(), self.button.minimumHeight())
        side = L if w >= 320 else S
        tw = max(60, min(self._TITLE_W, w - 2 * side))
        mw = max(60, min(self._TEXT_W, w - 2 * side))
        th = self.title.heightForWidth(tw)
        mh = self.message.heightForWidth(mw) if has_msg else 0
        words = th + (XS + mh if has_msg else 0)
        if art and h >= art + M + words + (L + bh if has_btn else 0) + 2 * L:
            mode = "full"
        elif h >= words + (M + bh if has_btn else 0) + 2 * S:
            mode = "stacked"
        elif has_btn:
            mode = "row"
        else:
            mode = "stacked"
        self.mode = mode
        if mode == "row":
            self._layout_row(w, h, has_msg, bw, bh, side)
        else:
            self._layout_stack(w, h, mode, has_msg, has_btn, art, bw, bh, tw, mw)

    def _layout_stack(self, w, h, mode, has_msg, has_btn, art, bw, bh, tw, mw) -> None:
        full = mode == "full"
        inline_spin = self._busy and not full
        # Title: beside a small spinner when the big one doesn't fit.
        if inline_spin:
            title_w = max(40, min(self._natural_width(self.title), tw - self._MINI - S))
        else:
            title_w = self._balanced_width(self.title, tw)
        th = self.title.heightForWidth(title_w)
        if has_msg:
            mw = self._balanced_width(self.message, mw)
        mh = self.message.heightForWidth(mw) if has_msg else 0
        gap = L if full else M
        if not full and has_msg and th + XS + mh + (gap + bh if has_btn else 0) > h - 2 * XS:
            has_msg, mh = False, 0      # no room for the sentence at all
        total = (art + M if full else 0) + th + (XS + mh if has_msg else 0) \
            + (gap + bh if has_btn else 0)
        y = max(XS, round((h - total) * 0.46))    # a touch above the middle
        self._spinner.setVisible(full and self._busy)
        self._icon.setVisible(full and not self._busy and art > 0)
        if full:
            pic = self._spinner if self._busy else self._icon
            pic.move((w - art) // 2, y)
            y += art + M
        self._mini.setVisible(inline_spin)
        if inline_spin:
            x = (w - (self._MINI + S + title_w)) // 2
            line = self.title.fontMetrics().height()
            self._mini.move(x, y + (line - self._MINI) // 2)
            self.title.setAlignment(Qt.AlignLeft | Qt.AlignTop)
            self.title.setGeometry(x + self._MINI + S, y, title_w, th)
        else:
            self.title.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
            self.title.setGeometry((w - title_w) // 2, y, title_w, th)
        y += th
        self.message.setVisible(has_msg)
        if has_msg:
            y += XS
            self.message.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
            self.message.setGeometry((w - mw) // 2, y, mw, mh)
            y += mh
        self.button.setVisible(has_btn)
        if has_btn:
            y += gap
            self.button.setGeometry((w - bw) // 2, y, bw, bh)

    def _layout_row(self, w, h, has_msg, bw, bh, side) -> None:
        """Words on the left, the button beside them: for very short panels."""
        room = max(80, min(self._TITLE_W, w - 2 * side - bw - L))
        block = min(room, max(self._natural_width(self.title),
                              self._natural_width(self.message) if has_msg else 0))
        th = self.title.heightForWidth(block)
        mh = self.message.heightForWidth(block) if has_msg else 0
        if has_msg and th + XS + mh > h - 2 * XS:
            has_msg, mh = False, 0
            block = min(room, self._natural_width(self.title))
            th = self.title.heightForWidth(block)
        words = th + (XS + mh if has_msg else 0)
        group_h = max(words, bh)
        x = max(side, (w - (block + L + bw)) // 2)
        y = max(XS, (h - group_h) // 2)
        for pic in (self._icon, self._spinner, self._mini):
            pic.hide()
        ty = y + (group_h - words) // 2
        self.title.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.title.setGeometry(x, ty, block, th)
        self.message.setVisible(has_msg)
        if has_msg:
            self.message.setAlignment(Qt.AlignLeft | Qt.AlignTop)
            self.message.setGeometry(x, ty + th + XS, block, mh)
        self.button.setGeometry(x + block + L, y + (group_h - bh) // 2, bw, bh)
        self.button.show()


# ---- drag and drop ------------------------------------------------------------
class _Drops:
    """What a drag of local files over the panel may do: upload into the
    server folder under the pointer.  The list, the tree, the breadcrumbs and
    the state page ask it; it answers the drag, shows "Upload to …", and on a
    drop emits the panel's upload_dropped.  Always a copy: a file manager
    must never delete what was dragged from it."""

    def __init__(self, panel: "BrowserPanel") -> None:
        self._panel = panel

    def can_drop(self) -> bool:
        return self._panel._connected

    def page_folder(self) -> str:
        """The folder a drop on the state page goes to: the folder shown,
        while there is one to put files in."""
        p = self._panel
        if p._connected and p._current and p._page in ("list", "empty", "nomatch",
                                                       "hidden-only", "loading"):
            return p._current
        return ""

    def hover(self, event, folder: str) -> bool:
        """Answer a drag enter / move over `folder` ("" for nothing to drop
        on there).  True if a drop there would upload."""
        panel = self._panel
        if not _local_paths(event.mimeData()) or not panel._connected:
            event.ignore()
            panel._hide_hint()
            return False
        if event.type() == QEvent.DragEnter:
            # Keep the moves coming even before a folder is under the pointer.
            event.setDropAction(Qt.CopyAction)
            event.accept()
        if not folder:
            if event.type() != QEvent.DragEnter:
                event.ignore()
            panel._hide_hint()
            return False
        event.setDropAction(Qt.CopyAction)
        event.accept()
        panel._show_hint(folder)
        return True

    def leave(self) -> None:
        self._panel._hide_hint()

    def drop(self, event, folder: str) -> None:
        panel = self._panel
        panel._hide_hint()
        paths = _local_paths(event.mimeData())
        if not paths or not folder or not panel._connected:
            event.ignore()
            return
        event.setDropAction(Qt.CopyAction)
        event.accept()
        panel.upload_dropped.emit(paths, folder)


# ---- the panel --------------------------------------------------------------
class BrowserPanel(QWidget):
    """Browse the server and tick what to download (DESIGN.md contract).

    Beyond the contract: upload_dropped (local files dropped on a folder),
    REMOTE_ENTRIES_MIME drags out of the list, reset() for another server,
    reconnected() for the same one, split_state()/restore_split_state(),
    show_hidden()/set_show_hidden() with show_hidden_changed, and
    show_on_server(path).

    Changing things on the server: the menus' New folder… · Rename… ·
    Delete… and the keys Ctrl+Shift+N, F2 and Delete emit
    new_folder_requested(folder), rename_requested(entry) and
    delete_requested(entries); the window asks, checks and does it, then
    calls refresh_folders(), select_when_listed(), move_ticks() and
    forget_deleted().  Delete acts on what is ticked in the folder shown,
    else on the current row (in the tree: its current folder, never "/")."""

    listing_requested = Signal(str, bool)   # (path, refresh)
    size_requested = Signal(list)           # [folder paths] to measure
    selection_changed = Signal(object)      # [RemoteEntry] ticked, in every folder
    download_requested = Signal(list)       # [RemoteEntry] from the right-click menu
    connect_requested = Signal()            # "Connect" in the not-connected state
    upload_dropped = Signal(list, str)      # [local paths], server folder: dropped to upload
    show_hidden_changed = Signal(bool)      # "Show hidden files" switched (worth remembering)
    tree_wanted_changed = Signal(bool)      # Show / Hide folders pressed (worth remembering)
    # Changing things on the server (the window asks, checks and does it):
    new_folder_requested = Signal(str)      # New folder… / Ctrl+Shift+N: in this server folder
    rename_requested = Signal(object)       # Rename… / F2: this RemoteEntry
    delete_requested = Signal(list)         # Delete… / the Delete key: these [RemoteEntry]

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # The folder tree: the person's choice (Show / Hide folders), whether
        # the panel is too narrow for it beside readable names (it steps
        # aside by itself, the choice stays), and "show it anyway" pressed
        # while it is that narrow.
        self._tree_wanted = True
        self._tree_squeezed = False
        self._tree_insist = False
        self._tree_dragged = False       # the person has set the tree's width
        self._root = ""
        self._current = ""
        self._connected = False
        self._notice: tuple[str, ...] | None = None   # ("connecting",) / ("offline", headline, message)
        self._back: list[str] = []
        self._pending: dict[str, float] = {}       # path -> when asked
        self._background: set[str] = set()         # folders above, listed while idle
        self._reconnect_check = ""                 # refreshed after a reconnect: gone -> start folder
        self._failed_message: str | None = None   # current folder couldn't be listed
        self._failed_kind = "other"                # ... and why: "missing" / "other"
        self._page = ""
        self._parked = ""        # list focus held by the page stack: "ring" / "mouse"
        self._quiet_filter = False
        self._sized = False
        self._split_wanted: int | None = None      # tree width to put back once shown
        self._show_hidden = False
        self._came_from = ""                       # select this row once listed
        self._anchor = ""                          # for shift-click ranges
        self._anchor_plain = False                  # the anchor came from a plain click
        # Ticks in folders other than the one in the list (that one's live in
        # the model): folder path -> {entry path: entry}, plus a name-sorted
        # copy of each, made when first needed.
        self._stash: dict[str, dict[str, RemoteEntry]] = {}
        self._stash_sorted: dict[str, list[RemoteEntry]] = {}

        self._model = _EntryModel(self)
        self._drops = _Drops(self)
        # Folders above the one shown are listed only when nothing else is
        # going on (see _list_above), so they never hold up a listing asked for.
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.setInterval(_ANCESTOR_IDLE)
        self._idle.timeout.connect(self._list_above)
        # Typing in the search box of a big folder: filter once typing pauses.
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(_FILTER_DELAY)
        self._filter_timer.timeout.connect(self._apply_filter)
        self._build()
        self._wire()
        self._update_location()
        self._update_nav()
        self._show_current()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() in (QEvent.PaletteChange, QEvent.StyleChange) and self._page:
            self._show_page(self._page)      # icons are pixmaps: redraw for the new theme
            self._banner.refresh_icon()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._sized and self.width() > 0:
            self._sized = True
            self.layout().activate()
            self._check_tree_room()
            self._size_split()
            self._fit_path_row()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._sized:
            self._check_tree_room()
        self._fit_path_row()

    def _default_tree_width(self) -> int:
        """Under a fifth of the panel, between 170 and 300 px: the list's
        names need the room more than the tree does (it shortens its names
        in the middle; drag the divide to make it wider)."""
        return max(170, min(300, round(self.width() * 0.18)))

    def _size_split(self) -> None:
        """The tree's width: as saved (restore_split_state), else the
        default (narrower in a narrow window, so the list keeps room for
        its names)."""
        if self._split_wanted:
            self._apply_split()
            return
        side = self._default_tree_width()
        total = max(1, self._split.width() - self._split.handleWidth())
        self._split.setSizes([side, max(1, total - side)])

    def _fit_path_row(self) -> None:
        self.pane_title.set_compact(self.width() < self.pane_title.full_width() + PATH_ROOM)
        self.layout().activate()
        fit_filter_to_path(self._loc, self._filter_box, self._loc.crumbs.needed_width())

    # ---- the folder tree: shown, hidden, or out of the way ---------------------------
    def tree_wanted(self) -> bool:
        """The person's choice: show the folder tree (the default) or not."""
        return self._tree_wanted

    def set_tree_wanted(self, on: bool) -> None:
        """Show or hide the folder tree, as Show / Hide folders does, and
        emit tree_wanted_changed when the choice changes.  In a panel too
        narrow for the tree beside readable names it stays out of the way
        until there is room (tree_squeezed()), whatever the choice."""
        on = bool(on)
        changed = on != self._tree_wanted
        self._tree_wanted = on
        if not on:
            self._tree_insist = False
        self._apply_tree()
        if changed:
            self.tree_wanted_changed.emit(on)

    def tree_shown(self) -> bool:
        return not self.tree.isHidden()

    def tree_squeezed(self) -> bool:
        """The panel is too narrow for the tree (TREE_ROOM): it stepped aside."""
        return self._tree_squeezed

    def _toggle_tree(self) -> None:
        if self.tree_shown():
            self.set_tree_wanted(False)
            return
        if self._tree_squeezed:
            self._tree_insist = True        # asked for it, narrow or not
        if self._tree_wanted:
            self._apply_tree()
        else:
            self.set_tree_wanted(True)

    def _on_tree_dragged(self, *_args) -> None:
        self._tree_dragged = True

    def _name_beside_tree(self) -> int:
        """How wide the list's Name column would be beside the tree, with
        short dates (plan_columns' second step)."""
        tree_w = self._split.sizes()[0] if self.tree_shown() else 0
        if tree_w <= 0:
            tree_w = self._split_wanted or self._default_tree_width()
        tree_w = max(tree_w, self.tree.minimumWidth())
        w = self.table.column_widths()
        list_w = self._split.width() - self._split.handleWidth() - tree_w
        return list_w - w.size_short - w.date_short - _OPEN_NARROW

    def _check_tree_room(self) -> None:
        """Step the tree aside when the list's names would get less than
        TREE_ROOM beside it, and bring it back once there's room again (a
        little more than that, so it doesn't flicker at the edge)."""
        if self._split.width() <= 0:
            return
        name = self._name_beside_tree()
        squeezed = name < (TREE_ROOM + 24 if self._tree_squeezed else TREE_ROOM)
        if squeezed != self._tree_squeezed:
            self._tree_squeezed = squeezed
            if not squeezed:
                self._tree_insist = False
            self._apply_tree()

    def _apply_tree(self) -> None:
        has_tree = self.tree.topLevelItemCount() > 0
        show = has_tree and self._tree_wanted and (not self._tree_squeezed or self._tree_insist)
        if self.tree.isHidden() == show:
            if not show and self._sized and self._split.sizes()[0] > 0 and self._tree_dragged:
                self._split_wanted = self._split.sizes()[0]     # back to their width later
            self.tree.setVisible(show)
            self._split.refresh()             # lay out now, not on the next pass
            if show and self._sized:
                self._size_split()
        shown = not self.tree.isHidden()
        b = self._btn_tree
        b.setEnabled(has_tree)
        b.setChecked(shown)
        if shown:
            tip = "Hide folders"
        elif self._tree_wanted and self._tree_squeezed and has_tree:
            tip = "Show folders (hidden while the window is this narrow, to make room for names)"
        else:
            tip = "Show folders"
        b.setToolTip(tip)
        b.setAccessibleDescription(tip)

    # ---- construction --------------------------------------------------------
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # One row over the tree and the list alike: whose files these are,
        # where in them, and the search.
        bar = QHBoxLayout()
        bar.setContentsMargins(S, XS, S, XS)
        bar.setSpacing(2)
        self.pane_title = PaneTitle("Server", ("network-server", "folder-remote",
                                               "network-workgroup"))
        bar.addWidget(self.pane_title)
        # Show or hide the folder tree (remembered; see set_tree_wanted).
        self._btn_tree = IconButton(_themed("view-sidetree", "sidebar-show-symbolic",
                                            "view-split-left-right"), "Hide folders")
        set_role(self._btn_tree, "toggle")         # shows pressed while the tree is shown
        self._btn_tree.setCheckable(True)
        self._btn_tree.setChecked(True)
        self._btn_tree.setAccessibleName("Folders")
        self._btn_back = IconButton(_themed("go-previous"), f"Back ({keys.current().back_text})")
        self._btn_back.setAccessibleName("Back")
        self._btn_up = IconButton(_themed("go-up"), f"Up one folder ({keys.current().up_text})")
        self._btn_up.setAccessibleName("Up one folder")
        self._loc = _LocationBar()
        self._filter_box = _Field()
        self._filter_box.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._filter_box.setMinimumWidth(_FILTER_MIN)
        self._filter_box.setMaximumWidth(_FILTER_MAX)
        self._filter = _FilterEdit()
        self._filter_box.body.setContentsMargins(1, 1, 1, 1)
        self._filter_box.body.addWidget(self._filter)
        self._btn_refresh = IconButton(_themed("view-refresh"), "Refresh (F5)")
        self._btn_refresh.setAccessibleName("Refresh")
        self._refresh_slot = QStackedWidget()
        self._refresh_slot.addWidget(self._btn_refresh)
        spin_holder = QWidget()
        sh = QHBoxLayout(spin_holder)
        sh.setContentsMargins(0, 0, 0, 0)
        self._spinner = Spinner(16)
        self._spinner.setToolTip("Refreshing…")
        sh.addWidget(self._spinner, 0, Qt.AlignCenter)
        self._refresh_slot.addWidget(spin_holder)
        self._refresh_slot.setFixedSize(self._btn_refresh.sizeHint())
        bar.addWidget(self._btn_tree)
        bar.addWidget(self._btn_back)
        bar.addWidget(self._btn_up)
        bar.addSpacing(2)
        bar.addWidget(self._loc, 1)
        bar.addSpacing(2)
        bar.addWidget(self._filter_box, 0)
        bar.addWidget(self._refresh_slot)
        outer.addLayout(bar)

        self._banner = _Banner()
        self._banner.hide()
        outer.addWidget(self._banner)

        # the tree and the list share one card: one pane, a hairline between
        self._card = card = Card(padding=0, spacing=0)
        self._split = Splitter(Qt.Horizontal,
                               tooltip="Drag to make the folder tree wider or narrower")
        set_role(card, "pane")
        self._split.setChildrenCollapsible(False)
        self._split.setHandleWidth(5)
        self.tree = FolderTree()
        self.tree.setMinimumWidth(130)
        self._stack = QStackedWidget()
        self.table = FileList(self._model)
        self._state = _StatePage()
        self._stack.addWidget(self.table)
        self._stack.addWidget(self._state)
        self._split.addWidget(self.tree)
        self._split.addWidget(self._stack)
        self._split.setStretchFactor(0, 0)
        self._split.setStretchFactor(1, 1)
        self._split.setSizes([230, 900])
        card.body.addWidget(self._split)
        outer.addWidget(card, 1)

        self._hint = _DropHint(self)

        QWidget.setTabOrder(self._btn_tree, self._btn_back)
        QWidget.setTabOrder(self._btn_back, self._btn_up)
        QWidget.setTabOrder(self._btn_up, self._loc)
        QWidget.setTabOrder(self._loc, self._filter)
        QWidget.setTabOrder(self._filter, self._btn_refresh)
        QWidget.setTabOrder(self._btn_refresh, self.tree)
        QWidget.setTabOrder(self.tree, self.table)

    def _wire(self) -> None:
        tree = self.tree
        tree.need_listing.connect(lambda p: self._request(p, False))
        tree.open_requested.connect(self.open_folder)
        tree.retry_requested.connect(lambda p: self._request(p, True))
        tree.menu_requested.connect(self._tree_menu)
        tree.activity.connect(self._poke_idle)

        t = self.table
        t.row_clicked.connect(self._on_row_clicked)
        t.row_current.connect(self._on_row_current)
        t.row_double_clicked.connect(self._on_row_double_clicked)
        t.open_clicked.connect(self._open_row)
        t.open_key.connect(self._on_enter)
        t.toggle_key.connect(self._toggle_row)
        t.tick_all_key.connect(self._toggle_all)
        t.tick_header().tick_all_clicked.connect(self._toggle_all)
        t.menu_requested.connect(self._list_menu)
        t.drag_requested.connect(self._start_drag)
        t.activity.connect(self._poke_idle)
        self._model.check_toggled.connect(self._on_check_toggled)

        for target in (t, tree, self._loc.crumbs, self._state):
            target.drops = self._drops
        # The mouse's Back button, wherever it is pressed in the panel (the
        # lists take every press for themselves, so they're watched too).
        t.viewport().installEventFilter(self)
        tree.viewport().installEventFilter(self)

        self._btn_tree.clicked.connect(self._toggle_tree)
        self._split.splitterMoved.connect(self._on_tree_dragged)
        self._btn_back.clicked.connect(self._go_back)
        self._btn_up.clicked.connect(self._go_up)
        self._btn_refresh.clicked.connect(self.refresh)
        self._loc.navigate.connect(self.open_folder)
        self._loc.focus_elsewhere.connect(
            lambda: (self.table if self.table.isVisible() else self.tree).setFocus(Qt.OtherFocusReason))
        self._filter.textChanged.connect(self._on_filter)
        self._filter.leave_down.connect(self._focus_list)
        self._filter.room_changed.connect(self._fit_path_row)
        self._state.action_clicked.connect(self._on_state_action)
        self._banner.retry.connect(self.refresh)

        for seq, slot in (("Alt+Left", self._go_back), ("Alt+Up", self._go_up),
                          ("Backspace", self._go_up), ("Ctrl+L", self.edit_location),
                          ("F6", self.edit_location), ("Alt+D", self.edit_location),
                          ("F5", self.refresh), ("Ctrl+R", self.refresh),
                          ("Ctrl+F", self._focus_filter),
                          (keys.current().hidden, self._toggle_hidden),
                          (NEW_FOLDER_KEY, self.request_new_folder),
                          (RENAME_KEY, self.request_rename), (DELETE_KEY, self.request_delete)):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(slot)
        # The Mac's ⌘⌫ deletes too, but only from the list or the tree: in a
        # text field (the filter, the location) it deletes text.
        for seq in keys.current().extra_delete:
            for view in (self.table, self.tree):
                sc = QShortcut(QKeySequence(seq), view)
                sc.setContext(Qt.WidgetShortcut)
                sc.activated.connect(self.request_delete)

    # ---- the contract ----------------------------------------------------------
    def set_root(self, path: str) -> None:
        """The folder the app opens in (the "start folder").  A new root resets
        the panel and, when connected, asks for it (a following open_folder of
        the same path doesn't ask twice).  The same root again changes nothing.
        The tree always starts at "/", with the way down to it open."""
        path = _norm(path) or "/"
        if path == self._root and self.tree.topLevelItemCount():
            return
        had_ticks = self._has_ticks()
        self._stash.clear()           # another start folder: start a new selection
        self._stash_sorted.clear()
        self._model.clear_ticks()
        self._root = path
        self.tree.set_root(path)
        self._back.clear()
        self._came_from = ""
        self._reconnect_check = ""
        self._set_current(path)
        if self._connected:
            self._request(path, False)
        self._show_current()
        if had_ticks:
            self._emit_selection()

    def reset(self) -> None:
        """Forget everything about the server shown: the start folder, the
        tree, the list, the ticks in every folder, Back's history, measured
        sizes and requests still unanswered.  For a different server (the
        host, user, port, protocol or start folder changed), whose start
        folder may well have the same path; then set_root() and open_folder()
        start afresh.  A reconnect to the same server uses reconnected().
        The "Show hidden files" choice stays."""
        had_ticks = self._has_ticks()
        self._idle.stop()
        self._filter_timer.stop()
        self._root = self._current = ""
        self._back.clear()
        self._pending.clear()
        self._background.clear()
        self._reconnect_check = ""
        self._failed_message = None
        self._failed_kind = "other"
        self._came_from = self._anchor = ""
        self._stash.clear()
        self._stash_sorted.clear()
        self._loc.cancel_editing()
        m = self._model
        m.sizes.clear()
        m.measuring.clear()
        self._quiet_filter = True
        try:
            self._filter.clear()
        finally:
            self._quiet_filter = False
        m.set_filter("")
        m.set_entries("", [], {})
        m.set_inner(set())
        self._banner.hide()
        self._set_busy(False)
        self.tree.clear_tree()
        self._update_location()
        self._update_nav()
        self._update_header_tick()
        self._show_current()
        if had_ticks:
            self.selection_changed.emit([])

    def reconnected(self, root: str) -> None:
        """Connected again to the same server (Reconnect, or after the
        connection dropped), after set_connected(True).  With the same start
        folder the panel stays in the folder shown, keeps Back's history and
        the ticks, and refreshes that folder; if it has gone meanwhile, it
        opens the start folder instead.  A different start folder starts
        afresh (set_root + open_folder)."""
        root = _norm(root) or "/"
        if root != self._root or not self.tree.topLevelItemCount() or not self._current:
            self.set_root(root)
            self.open_folder(root)
            return
        if not self._connected:
            return
        current = self._current
        self._reconnect_check = current if current != root else ""
        self._failed_message = None
        self._failed_kind = "other"
        if not self._is_pending(current):
            if self._model.path != current:
                self._show_page("loading")
            self._request(current, True)
        self._show_current()

    def open_folder(self, path: str) -> None:
        """Go to a folder: shows "Opening folder…" and emits listing_requested."""
        target = self._resolve(path)
        if not target:
            return
        self._loc.cancel_editing()
        if target == self._current and (self._model.path == target or self._is_pending(target)):
            self._show_current()
            return
        self._came_from = ""
        self._navigate(target, push=True)

    def show_on_server(self, path: str) -> None:
        """Open the folder holding `path` and pick `path` in the list once
        it is there (for "Show on the server" elsewhere in the window)."""
        target = self._resolve(path)
        if not target:
            return
        parent = _parent(target)
        if not parent:
            self.open_folder("/")
            return
        if parent == self._current and self._model.path == parent:
            self._select_path(target)
            return
        self.open_folder(parent)
        if self._model.path == parent:
            self._select_path(target)
        else:
            self._came_from = target

    def show_listing(self, listing: Listing) -> None:
        path = _norm(listing.path) or "/"
        self._pending.pop(path, None)
        self._background.discard(path)
        if path == self._reconnect_check:
            self._reconnect_check = ""
        self.tree.populate(path, listing)
        self._arm_idle()
        vanished = self._drop_ticks_in_vanished(path, listing)
        if path != self._current:
            # Not on screen, but it may hold ticks: drop the ones that vanished.
            ticks = self._stash.get(path)
            if ticks and _reconcile(ticks, listing.entries):
                self._stash_sorted.pop(path, None)
                if not ticks:
                    del self._stash[path]
                vanished = True
            if vanished:
                self._emit_selection()
            return
        same = self._model.path == path
        if same:
            ticks = self._model.ticked
        else:
            ticks = self._stash.pop(path, None) or {}
            self._stash_sorted.pop(path, None)
        ticks_changed = bool(ticks) and _reconcile(ticks, listing.entries)
        scroll = self.table.verticalScrollBar().value() if same else 0
        keep = self.table.currentIndex()
        keep_path = self._model.entry(keep.row()).path if keep.isValid() and self._model.entry(keep.row()) else ""
        self._model.set_entries(path, listing.entries, ticks)
        self._failed_message = None
        self._failed_kind = "other"
        self._banner.hide()
        self._set_busy(False)
        self._update_nav()
        self._show_current()
        self._update_header_tick()
        focus_path = self._came_from or keep_path
        if focus_path:
            row = self._model.row_of(focus_path)
            if row >= 0:
                idx = self._model.index(row, COL_NAME)
                self.table.setCurrentIndex(idx)
                if self._came_from:
                    self.table.scrollTo(idx, QAbstractItemView.PositionAtCenter)
        if scroll and not self._came_from:
            self.table.doItemsLayout()
            self.table.verticalScrollBar().setValue(scroll)
        self._came_from = ""
        if ticks_changed or vanished:
            self._emit_selection()

    def _drop_ticks_in_vanished(self, path: str, listing: Listing) -> bool:
        """A fresh listing of `path`: ticks put aside in folders inside a
        child of it that isn't there any more (deleted or renamed) go.  Not
        for a listing cut short, where a missing name proves nothing."""
        if listing.truncated or not self._stash:
            return False
        present = {_norm(e.path) for e in listing.entries}
        prefix = "/" if path == "/" else path + "/"
        changed = False
        for folder in list(self._stash):
            if folder == path or not folder.startswith(prefix) or folder == self._model.path:
                continue
            top = prefix + folder[len(prefix):].split("/", 1)[0]
            if top not in present:
                del self._stash[folder]
                self._stash_sorted.pop(folder, None)
                changed = True
        return changed

    # ---- after a change on the server (new folder, rename, delete) --------------------
    def refresh_folders(self, paths) -> None:
        """Ask again for these folders wherever they show: the list (the
        folder shown) and the tree (folders it has listed)."""
        if not self._connected:
            return
        for path in dict.fromkeys(_norm(p) or "/" for p in paths):
            if path == self._current:
                self.refresh()
            elif self.tree.item_for(path) is not None and self.tree.is_listed(path):
                self._request(path, True)

    def select_when_listed(self, path: str) -> None:
        """Pick `path` in the list once the folder shown holds it (a new
        folder, a new name), now or when its listing comes back."""
        path = _norm(path)
        if not path or _parent(path) != self._current:
            return
        if self._model.path == self._current and self._model.row_of(path) >= 0:
            self._select_path(path)
        else:
            self._came_from = path

    def forget_deleted(self, paths) -> None:
        """These server paths are gone: their ticks go, and every tick
        inside them."""
        changed = False
        for path in paths:
            changed = self._drop_ticks_under(_norm(path) or "/") or changed
        if changed:
            self._update_header_tick()
            self._emit_selection()

    def move_ticks(self, old: str, new: str) -> None:
        """`old` was renamed to `new`: a tick on it moves to the new path,
        and so do the ticks inside it."""
        old, new = _norm(old), _norm(new)
        if not old or not new or old == new or old == "/":
            return

        def moved(e: RemoteEntry) -> RemoteEntry:
            p = new + e.path[len(old):]
            return dataclasses.replace(e, name=posixpath.basename(p), path=p)

        changed = False
        m = self._model
        if m.path and _is_under(m.path, old) and m.ticked:
            # The folder shown is inside it: its ticks wait under the new path.
            folder = new + m.path[len(old):]
            self._stash.setdefault(folder, {}).update(
                (n.path, n) for n in map(moved, m.ticked.values()))
            self._stash_sorted.pop(folder, None)
            m.clear_ticks()
            changed = True
        else:
            hit = [e for p, e in m.ticked.items() if _is_under(_norm(p), old)]
            if hit:
                m.set_ticked(hit, False)
                m.set_ticked([moved(e) for e in hit], True)
                changed = True
        for folder in list(self._stash):
            ticks = self._stash[folder]
            if _is_under(folder, old):
                del self._stash[folder]
                self._stash_sorted.pop(folder, None)
                target = new + folder[len(old):]
                self._stash.setdefault(target, {}).update(
                    (n.path, n) for n in map(moved, ticks.values()))
                self._stash_sorted.pop(target, None)
                changed = True
                continue
            hit = [p for p in ticks if _is_under(_norm(p), old)]
            if hit:
                for p in hit:
                    n = moved(ticks.pop(p))
                    ticks[n.path] = n
                self._stash_sorted.pop(folder, None)
                changed = True
        if changed:
            self._update_header_tick()
            self._emit_selection()

    def show_error(self, path: str, message: str, kind: str = "other") -> None:
        """A folder couldn't be listed.  kind="missing" (it isn't on the
        server any more) offers "Go to <start folder>" instead of "Try again", and
        forgets the ticks in and under it.  A refresh that fails for another
        reason keeps the list on screen with a "Couldn't refresh" banner.  A
        folder above the one shown that the server won't list (often /home on
        a shared server) just keeps the way down, with a quiet tooltip."""
        path = _norm(path) or "/"
        missing = kind == "missing"
        self._pending.pop(path, None)
        self._background.discard(path)
        if path == self._reconnect_check:
            self._reconnect_check = ""
            if missing and path == self._current and self._root and path != self._root:
                # Gone while we were away: the start folder, not an error page.
                self.tree.forget_missing(path)
                if self._drop_ticks_under(path):
                    self._emit_selection()
                self._navigate(self._root, push=False)
                return
        if missing:
            self.tree.forget_missing(path)
        self.tree.mark_failed(path, message)
        self._arm_idle()
        ticks_changed = missing and self._drop_ticks_under(path)
        if path == self._current:
            self._set_busy(False)
            if self._model.path == path and not missing:
                self._banner.show_message(message)    # keep the list we already have
            else:
                if self._model.path == path:          # it's gone: so is its list
                    self._model.set_entries("", [], {})
                    self._banner.hide()
                self._failed_message = message or ""
                self._failed_kind = "missing" if missing else "other"
            self._update_header_tick()
            self._show_current()
        if ticks_changed:
            self._emit_selection()

    def set_folder_size(self, path: str, total: int) -> None:
        self._model.set_size(path, total)
        norm = _norm(path)
        if norm != path:
            self._model.set_size(norm, total)

    def folder_size_failed(self, path: str) -> None:
        """Extra: a measurement didn't work out; the Size cell goes blank again."""
        self._model.set_measuring([path], False)

    def forget_sizes(self, under: str | None = None) -> None:
        """Extra: forget measured folder sizes — all of them, or those of
        `under` and the folders inside it.  Ticked folders among them are
        measured again (when connected), so the download bar's total is
        never built from stale sizes."""
        m = self._model
        if under is None:
            gone = list(m.sizes)
        else:
            root = _norm(under) or "/"
            gone = [p for p in m.sizes if _is_under(_norm(p), root)]
        if not gone:
            return
        for p in gone:
            del m.sizes[p]
        m._repaint()
        if self._connected:
            self._measure_ticked()

    def forget_size_of(self, paths) -> None:
        """Extra: forget the measured sizes of exactly these folders (the
        ones above something that changed); ticked ones are measured again."""
        m = self._model
        gone = [p for p in paths if m.sizes.pop(p, None) is not None]
        if not gone:
            return
        m._repaint()
        if self._connected:
            self._measure_ticked()

    def set_connected(self, connected: bool) -> None:
        """True: browse.  False: the idle "Not connected to the server" page
        with a Connect button.  Either way it leaves show_connecting() and
        show_offline()."""
        self._notice = None
        if connected:
            self._go_online()
        else:
            self._go_offline()

    def show_connecting(self) -> None:
        """Extra: "Connecting to the server…" with a spinner and no button,
        until set_connected().  Implies not connected."""
        self._go_offline()
        self._notice = ("connecting",)
        self._show_current()

    def show_offline(self, headline: str, message: str = "") -> None:
        """Extra: why there's no connection (e.g. "Couldn't reach the
        server"), with no button: the window's banner carries the actions.
        Stays until set_connected(); call it after set_connected(False)."""
        self._go_offline()
        self._notice = ("offline", headline or "Not connected to the server", message or "")
        self._show_current()

    def current_path(self) -> str:
        return self._current

    def selected_entries(self) -> list[RemoteEntry]:
        """Everything ticked, in every folder: by folder, then by name.  An
        item inside a ticked folder is left out (the folder brings it)."""
        m = self._model
        groups = [f for f, ticks in self._stash.items() if ticks]
        if m.path and m.ticked:
            groups.append(m.path)
        if not groups:
            return []
        groups.sort(key=lambda f: _natural(f.lower()))
        lists = [(f, m.ticked_in_name_order() if f == m.path else self._sorted_stash(f))
                 for f in groups]
        folders = {_norm(e.path) for _, entries in lists for e in entries if e.is_dir}
        out: list[RemoteEntry] = []
        for f, entries in lists:
            if not folders or not _inside_any(f, folders):
                out.extend(entries)
        return out

    def clear_selection(self) -> None:
        """Untick everything, in every folder."""
        had = bool(self._stash)
        self._stash.clear()
        self._stash_sorted.clear()
        if self._model.clear_ticks() or had:
            self._update_header_tick()
            self._emit_selection()

    def check_entry(self, name: str, on: bool = True) -> bool:
        """Tick (or untick) an entry of the folder on screen, by name."""
        entry = self._model.find(name)
        if entry is None:
            return False
        self._set_ticked([entry], on)
        return True

    def visible_entries(self) -> list[RemoteEntry]:
        return self._model.visible_entries()

    # ---- extras (handy for the main window and tests) ---------------------------
    def refresh(self) -> None:
        """Ask for the current folder again (F5)."""
        if not self._current or not self._connected:
            return
        self._failed_message = None
        self._failed_kind = "other"
        if self._model.path != self._current:
            self._show_page("loading")
        self._request(self._current, True)
        self._show_current()

    def edit_location(self) -> None:
        """Turn the breadcrumbs into a text box (Ctrl+L, F6, Alt+D)."""
        if self._connected:
            self._loc.start_editing()

    def filter_text(self) -> str:
        return self._filter.text()

    def set_filter_text(self, text: str) -> None:
        """Search for `text`, straight away (no typing pause)."""
        self._filter.setText(text)
        self._apply_filter()

    def show_hidden(self) -> bool:
        """Are hidden (dot) files and folders shown?  No, unless asked."""
        return self._show_hidden

    def set_show_hidden(self, on: bool) -> None:
        """Show hidden (dot) files and folders, or not (Ctrl+H).  Emits
        show_hidden_changed when it changes, so the window can remember it."""
        on = bool(on)
        if on == self._show_hidden:
            return
        self._show_hidden = on
        self._model.set_hide_dot(not on)
        self.tree.set_show_hidden(on)
        self._update_header_tick()
        self._show_current()
        self.show_hidden_changed.emit(on)

    def _toggle_hidden(self) -> None:
        self.set_show_hidden(not self._show_hidden)

    def split_state(self) -> str:
        """The folder tree's width, to remember between runs ("" before the
        panel has been shown with one)."""
        width = 0
        if self._sized:
            sizes = self._split.sizes()
            width = sizes[0] if sizes else 0
        width = width or (self._split_wanted or 0)
        return json.dumps({"tree": int(width)}) if width > 0 else ""

    def restore_split_state(self, state: str) -> None:
        """Put back what split_state() returned (before or after the panel is
        shown).  Anything unreadable is ignored."""
        try:
            width = int(json.loads(state)["tree"]) if state else 0
        except (TypeError, ValueError, KeyError, IndexError, OverflowError):
            return
        if not 60 <= width <= 5000:
            return
        self._split_wanted = width
        if self._sized:
            self._apply_split()

    def _apply_split(self) -> None:
        total = sum(self._split.sizes()) or max(1, self._split.width() - self._split.handleWidth())
        width = min(max(self._split_wanted or 0, self.tree.minimumWidth()), max(150, total - 240))
        self._split.setSizes([width, max(1, total - width)])

    def state(self) -> str:
        """Which page is up: list, loading, empty, nomatch, hidden-only,
        error, offline (not connected, with Connect), connecting, or
        offline-notice (show_offline)."""
        return self._page

    # ---- drags out of the list ------------------------------------------------------
    def drag_payload(self, entries: list[RemoteEntry]) -> bytes:
        """The REMOTE_ENTRIES_MIME data for `entries`: UTF-8 JSON, one
        {"name", "path", "is_dir", "size"} per entry (a folder's size is its
        measured total, 0 if not measured)."""
        sizes = self._model.sizes
        rows = [{"name": e.name, "path": e.path, "is_dir": bool(e.is_dir),
                 "size": int(sizes.get(e.path, 0) if e.is_dir else e.size)}
                for e in entries]
        return json.dumps(rows, ensure_ascii=False).encode("utf-8")

    def drag_mime(self, entries: list[RemoteEntry]) -> QMimeData:
        mime = QMimeData()
        mime.setData(REMOTE_ENTRIES_MIME, QByteArray(self.drag_payload(entries)))
        return mime

    def _start_drag(self, row: int) -> None:
        """A row pressed and moved: drag it out (or all that's ticked, when
        it is ticked), to drop on "This computer"."""
        entry, targets = self._targets_for(row)
        if entry is None or not self._connected:
            return
        drag = QDrag(self.table)
        drag.setMimeData(self.drag_mime(targets))
        drag.setPixmap(self._drag_pixmap(targets))
        self._exec_drag(drag)
        try:
            drag.deleteLater()          # done with it (the list owns it until then)
        except RuntimeError:            # already gone with its source
            pass

    def _exec_drag(self, drag: QDrag) -> None:
        """Run the drag (a separate step, so tests can stand in for it)."""
        drag.exec(Qt.CopyAction)

    def _drag_pixmap(self, targets: list[RemoteEntry]) -> QPixmap:
        c = colors(self.palette())
        fm = self.fontMetrics()
        text = targets[0].name if len(targets) == 1 else f"{len(targets)} items"
        text = fm.elidedText(text, Qt.ElideMiddle, 280)
        size = 20
        w, h = M + size + S + fm.horizontalAdvance(text) + M, size + 2 * S
        dpr = max(1.0, self.devicePixelRatioF())
        pm = QPixmap(int(w * dpr), int(h * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(c.border, 1))
        p.setBrush(c.surface)
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), RADIUS_SM, RADIUS_SM)
        icon_ = _entry_icon(targets[0]) if len(targets) == 1 else _themed("edit-copy", "folder")
        icon_.paint(p, QRect(M, S, size, size))
        p.setPen(c.text)
        p.drawText(QRect(M + size + S, 0, w, h), Qt.AlignVCenter | Qt.AlignLeft, text)
        p.end()
        return pm

    # ---- drops ------------------------------------------------------------------
    def _show_hint(self, folder: str) -> None:
        self._hint.show_text(f"Upload to {folder}", self._card.geometry())

    def _hide_hint(self) -> None:
        self._hint.hide()

    def drop_hint(self) -> str:
        """The "Upload to …" hint shown while files are dragged over ("" if none)."""
        return self._hint.text() if self._hint.isVisible() else ""

    # ---- the mouse's Back button ----------------------------------------------------
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.MouseButtonPress and event.button() == Qt.BackButton:
            self._go_back()
            return True
        return super().eventFilter(obj, event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        # Presses nothing else took (the path bar, the state pages…).
        if event.button() == Qt.BackButton:
            self._go_back()
            event.accept()
            return
        super().mousePressEvent(event)

    # ---- navigation -----------------------------------------------------------
    def _resolve(self, text: str) -> str:
        text = (text or "").strip()
        if not text:
            return ""
        if "://" in text:
            text = unquote(urlsplit(text).path) or "/"
        if not text.startswith("/"):
            text = posixpath.join(self._current or self._root or "/", text)
        return _norm(text)

    def _navigate(self, path: str, push: bool) -> None:
        if path != self._current:
            if push and self._current:
                self._back.append(self._current)
                del self._back[:-_HISTORY]
            self._set_current(path)
        self._failed_message = None
        self._failed_kind = "other"
        self._show_page("loading")
        self._request(path, False)
        self._show_current()

    def _set_current(self, path: str) -> None:
        """Switch folders: put the old folder's ticks aside (they come back
        with it), and forget its list and filter."""
        m = self._model
        if m.path and m.ticked:
            self._stash[m.path] = m.ticked
            self._stash_sorted[m.path] = m.ticked_in_name_order()
        self._current = path
        self._anchor = ""
        self._failed_message = None
        self._failed_kind = "other"
        self._banner.hide()
        self._set_busy(False)
        # Not blockSignals(): the box hides its clear button on textChanged.
        self._filter_timer.stop()
        self._quiet_filter = True
        try:
            self._filter.clear()
        finally:
            self._quiet_filter = False
        m.set_filter("")
        m.set_entries("", [], {})
        self._update_inner()
        self._update_location()
        self.tree.set_current(path)
        self._update_nav()
        self._update_header_tick()

    def _is_pending(self, path: str) -> bool:
        asked = self._pending.get(path)
        return asked is not None and time.monotonic() - asked < _PENDING_TTL

    def _request(self, path: str, refresh: bool) -> bool:
        if not refresh and self._is_pending(path):
            return False
        self._pending[path] = time.monotonic()
        if path == self._current and self._model.path == path:
            self._set_busy(True)
        self.listing_requested.emit(path, bool(refresh))
        return True

    # -- the folders above, listed while idle ----------------------------------------
    def _arm_idle(self) -> None:
        if self._connected:
            self._idle.start()

    def _poke_idle(self) -> None:
        """Someone is using the panel: wait for a pause before listing a
        folder above (it would hold up whatever they ask for next)."""
        if self._idle.isActive():
            self._idle.start()

    def _list_above(self) -> None:
        """One folder above the folder shown (or above the start folder)
        that is open in the tree but not listed yet, so its row doesn't look
        as if it held only the way down.  Only once the folder shown is on
        screen, nothing else is being asked for and the panel has been left
        alone for a moment; one at a time, nearest first."""
        if (not self._connected or not self._current
                or self._model.path != self._current or self._loc.is_editing()):
            return
        if any(self._is_pending(p) for p in self._pending):
            self._idle.start()          # the link is busy: try after the answer
            return
        seen: set[str] = set()
        for base in (self._current, self._root):
            for path in self.tree.unlisted_above(base):
                if path in seen:
                    continue
                seen.add(path)
                self._background.add(path)
                self._request(path, False)
                return

    def _up_target(self) -> str:
        """The folder above, all the way to / (not just to the start folder)."""
        return _parent(self._current) if self._current else ""

    def _go_up(self) -> None:
        target = self._up_target()
        if target and self._connected:
            came = self._current
            self.open_folder(target)
            self._came_from = came if self._model.path != target else ""
            if self._model.path == target:
                self._select_path(came)

    def _go_back(self) -> None:
        if not self._back or not self._connected:
            return
        target = self._back.pop()
        came = self._current
        self._loc.cancel_editing()
        self._came_from = came
        self._navigate(target, push=False)
        if self._model.path == target:
            self._select_path(came)
            self._came_from = ""

    def _select_path(self, path: str) -> None:
        row = self._model.row_of(path)
        if row >= 0:
            idx = self._model.index(row, COL_NAME)
            self.table.setCurrentIndex(idx)
            self.table.scrollTo(idx, QAbstractItemView.PositionAtCenter)

    def _open_row(self, row: int) -> None:
        entry = self._model.entry(row)
        if entry is not None and entry.is_dir:
            self.open_folder(entry.path)

    def _on_enter(self, row: int) -> None:
        """Enter: a folder opens, a file is ticked (or unticked)."""
        entry = self._model.entry(row)
        if entry is None:
            return
        if entry.is_dir:
            self.open_folder(entry.path)
        else:
            self._toggle_row(row)

    # ---- connection -------------------------------------------------------------
    def _go_offline(self) -> None:
        self._connected = False
        self._pending.clear()
        self._background.clear()
        self._idle.stop()
        self._model.clear_measuring()
        self._loc.cancel_editing()
        self._set_busy(False)
        self._banner.hide()
        self._hide_hint()
        self.tree.setEnabled(False)
        self._update_nav()
        self._show_current()

    def _go_online(self) -> None:
        was = self._connected
        self._connected = True
        self.tree.setEnabled(True)
        self._update_nav()
        self._show_current()
        if was:
            return
        if self._current and self._model.path != self._current:
            self._failed_message = None
            self._failed_kind = "other"
            self._request(self._current, False)
            self._show_current()
        self._measure_ticked()

    def _measure_ticked(self) -> None:
        """Ask again for the sizes of ticked folders that a lost connection
        left unmeasured, so the download bar's total can finish."""
        m = self._model
        unknown = [e.path for e in self._all_ticks()
                   if e.is_dir and e.path not in m.sizes and e.path not in m.measuring]
        if unknown:
            m.set_measuring(unknown, True)
            self.size_requested.emit(unknown)

    # ---- ticking ----------------------------------------------------------------
    def _set_ticked(self, entries: list[RemoteEntry], on: bool) -> None:
        if not entries or not self._model.set_ticked(entries, on):
            return
        if on:
            m = self._model
            unknown = [e.path for e in entries
                       if e.is_dir and e.path not in m.sizes and e.path not in m.measuring]
            if unknown:
                m.set_measuring(unknown, True)
                self.size_requested.emit(unknown)
        self._update_header_tick()
        self._emit_selection()

    def _has_ticks(self) -> bool:
        return bool(self._model.ticked) or any(self._stash.values())

    def _all_ticks(self) -> list[RemoteEntry]:
        out = list(self._model.ticked.values())
        for ticks in self._stash.values():
            out.extend(ticks.values())
        return out

    def _sorted_stash(self, folder: str) -> list[RemoteEntry]:
        ticks = self._stash.get(folder) or {}
        cached = self._stash_sorted.get(folder)
        if cached is None or len(cached) != len(ticks):
            cached = sorted(ticks.values(), key=lambda e: _natural(e.name.lower()))
            self._stash_sorted[folder] = cached
        return cached

    def _drop_ticks_under(self, path: str) -> bool:
        """Forget the ticks on `path` and everything inside it (it has gone)."""
        changed = False
        for folder in list(self._stash):
            ticks = self._stash[folder]
            if _is_under(folder, path):
                del self._stash[folder]
                self._stash_sorted.pop(folder, None)
                changed = True
                continue
            gone = [p for p in ticks if _is_under(_norm(p), path)]
            if gone:
                for p in gone:
                    del ticks[p]
                self._stash_sorted.pop(folder, None)
                if not ticks:
                    del self._stash[folder]
                changed = True
        m = self._model
        if m.ticked:
            if m.path and _is_under(m.path, path):
                changed = m.clear_ticks() or changed
            else:
                gone = [e for p, e in m.ticked.items() if _is_under(_norm(p), path)]
                if gone:
                    changed = m.set_ticked(gone, False) or changed
        return changed

    def _update_inner(self) -> None:
        """Mark the folders that hold ticks further in (their box shows "–")."""
        inner: set[str] = set()
        for folder, ticks in self._stash.items():
            if ticks:
                p = _norm(folder)
                while p and p not in inner:
                    inner.add(p)
                    p = _parent(p)
        self._model.set_inner(inner)

    def _emit_selection(self) -> None:
        self._update_inner()
        self.selection_changed.emit(self.selected_entries())

    def _update_header_tick(self) -> None:
        m = self._model
        ticked = m.ticked
        shown = m.rowCount()
        if not ticked:
            n = 0
        elif m.all_visible():
            n = min(len(ticked), shown)       # this folder's ticks are all on screen
        else:
            n = sum(1 for e in m.visible_entries() if e.path in ticked)
        state = (Qt.Unchecked if n == 0 else
                 Qt.Checked if n == shown else Qt.PartiallyChecked)
        self.table.tick_header().set_tick_state(state, shown > 0)

    def _toggle_all(self) -> None:
        """The header's box and Ctrl+A: tick everything shown, or untick it
        all when it is all ticked already."""
        visible = self._model.visible_entries()
        on = not all(e.path in self._model.ticked for e in visible)
        self._set_ticked(visible, on)

    def _toggle_row(self, row: int) -> None:
        entry = self._model.entry(row)
        if entry is not None:
            self._anchor = entry.path
            self._anchor_plain = False
            self._set_ticked([entry], entry.path not in self._model.ticked)

    def _on_row_current(self, row: int) -> None:
        """A plain click: no tick, but Shift+click ticks a range from here."""
        entry = self._model.entry(row)
        if entry is not None:
            self._anchor = entry.path
            self._anchor_plain = True

    def _on_row_clicked(self, row: int, modifiers) -> None:
        entry = self._model.entry(row)
        if entry is None:
            return
        if modifiers & Qt.ShiftModifier and self._anchor:
            start = self._model.row_of(self._anchor)
            if start >= 0:
                # From a row a plain click made current: tick the range;
                # from a ticked or unticked row: give the range its state.
                on = self._anchor_plain or self._anchor in self._model.ticked
                lo, hi = sorted((start, row))
                self._set_ticked([self._model.entry(r) for r in range(lo, hi + 1)], on)
                return
        self._anchor = entry.path
        self._anchor_plain = False
        self._set_ticked([entry], entry.path not in self._model.ticked)

    def _on_row_double_clicked(self, row: int) -> None:
        entry = self._model.entry(row)
        if entry is None:
            return
        if entry.is_dir:
            self._open_row(row)
        elif entry.path not in self._model.ticked:
            self._set_ticked([entry], True)

    def _on_check_toggled(self, path: str, on: bool) -> None:
        row = self._model.row_of(path)
        entry = self._model.entry(row)
        if entry is not None:
            self._set_ticked([entry], on)

    # ---- filter ----------------------------------------------------------------
    def _on_filter(self, _text: str) -> None:
        if self._quiet_filter:
            return
        # A small folder filters as you type; a big one once typing pauses
        # (each pass over tens of thousands of names takes a moment).
        if self._model.total() > 2000 and self._filter.text():
            self._filter_timer.start()
        else:
            self._apply_filter()

    def _apply_filter(self) -> None:
        self._filter_timer.stop()
        if self._model.set_filter(self._filter.text()):
            self._update_header_tick()
            self._show_current()

    def _focus_filter(self) -> None:
        if self._filter.isEnabled():
            self._filter.setFocus(Qt.ShortcutFocusReason)
            self._filter.selectAll()

    def _focus_list(self) -> None:
        if self._filter_timer.isActive():
            self._apply_filter()
        if self._page == "list":
            self.table.setFocus(Qt.TabFocusReason)
            if not self.table.currentIndex().isValid() and self._model.rowCount():
                self.table.setCurrentIndex(self._model.index(0, COL_NAME))

    # ---- pages -----------------------------------------------------------------
    def _show_current(self) -> None:
        if not self._connected:
            notice = self._notice[0] if self._notice else ""
            self._show_page("connecting" if notice == "connecting" else
                            "offline-notice" if notice == "offline" else "offline")
        elif not self._current:
            self._show_page("loading")
        elif self._model.path != self._current:
            self._show_page("loading" if self._failed_message is None else "error")
        elif self._model.total() == 0:
            self._show_page("empty")
        elif self._model.rowCount() == 0:
            self._show_page("hidden-only" if self._model.hidden_only() else "nomatch")
        else:
            self._show_page("list")

    def _show_page(self, page: str) -> None:
        self._page = page
        # Before the first connection the tree has nothing to show: the page
        # takes the whole card rather than sitting beside an empty pane.
        self._apply_tree()
        if page == "list":
            self._stack.setCurrentWidget(self.table)
            self._unpark_focus()
            return
        self._park_focus()
        st = self._state
        if page == "loading":
            st.set_content(None, "Opening folder…", busy=True)
        elif page == "empty":
            st.set_content(_themed("folder-open", "folder"), "This folder is empty",
                           EMPTY_FOLDER_HINT, "Go up a folder" if self._up_target() else None)
        elif page == "nomatch":
            st.set_content(_themed("edit-find", "search"),
                           f"Nothing here matches “{self._filter.text().strip()}”",
                           "Try a different word, or clear the search.", "Clear search")
        elif page == "hidden-only":
            st.set_content(_themed("folder-open", "folder"), "Only hidden items here",
                           "Their names start with a dot, so they're hidden.",
                           "Show hidden files")
        elif page == "error":
            st.set_content(_themed("dialog-warning"), "Couldn't open this folder",
                           self._failed_message or "Something went wrong on the way.",
                           self._root_button_text() if self._offers_root() else "Try again")
        elif page == "offline":
            st.set_content(_themed("network-disconnect", "network-offline"),
                           "Not connected to the server",
                           "Connect to see your files and folders.", "Connect", primary=True)
        elif page == "connecting":
            st.set_content(None, "Connecting to the server…", busy=True)
        elif page == "offline-notice":
            _, headline, message = self._notice
            st.set_content(_themed("network-disconnect", "network-offline"), headline, message)
        self._stack.setCurrentWidget(st)

    def _park_focus(self) -> None:
        """The list is about to be covered (loading, error…).  Hold its focus
        here, or Qt hands it to the sidebar as if Tab had been pressed, and the
        arrow keys end up there once the list is back."""
        if self.table.hasFocus():
            self._parked = "ring" if self.table._ring else "mouse"
            self._stack.setFocus(Qt.OtherFocusReason)

    def _unpark_focus(self) -> None:
        parked, self._parked = self._parked, ""
        if parked and self._stack.hasFocus():
            self.table.setFocus(Qt.TabFocusReason if parked == "ring" else Qt.OtherFocusReason)

    def _offers_root(self) -> bool:
        """The folder has gone: offer the way to the start folder rather than a retry."""
        return (self._failed_kind == "missing" and bool(self._root)
                and self._current != self._root)

    def _root_button_text(self) -> str:
        """'Go to downloads': the start folder by its real name (shortened
        in the middle when long), '/' for the top of the server."""
        name = posixpath.basename(self._root) or "/"
        if len(name) > 28:
            name = name[:13] + "…" + name[-13:]
        return _no_mnemonic(f"Go to {name}")

    def _on_state_action(self) -> None:
        if self._page == "offline":
            self.connect_requested.emit()
        elif self._page == "error":
            if self._offers_root():
                self.open_folder(self._root)
            else:
                self.refresh()
        elif self._page == "nomatch":
            self._filter.clear()
            self._apply_filter()
            self._focus_list()
        elif self._page == "empty":
            self._go_up()
        elif self._page == "hidden-only":
            self.set_show_hidden(True)
            self._focus_list()

    def _set_busy(self, busy: bool) -> None:
        self._refresh_slot.setCurrentIndex(1 if busy else 0)

    def _update_location(self) -> None:
        # Offline the last folder stays in the box, greyed (the box is disabled).
        self._loc.set_path(self._current or self._root, self._root)
        if self._sized:
            self._fit_path_row()

    def _update_nav(self) -> None:
        on = self._connected
        self._btn_back.setEnabled(on and bool(self._back))
        self._btn_up.setEnabled(on and bool(self._up_target()))
        self._btn_refresh.setEnabled(on and bool(self._current))
        self._loc.setEnabled(on)
        self._filter_box.setEnabled(on)
        target = self._up_target()
        if target:
            name = posixpath.basename(target) or "/"
            self._btn_up.setToolTip(plain_tooltip(f"Up to “{name}” ({keys.current().up_text})"))
        else:
            self._btn_up.setToolTip(f"Up one folder ({keys.current().up_text})")

    # ---- menus -----------------------------------------------------------------
    def _targets_for(self, row: int) -> tuple[RemoteEntry | None, list[RemoteEntry]]:
        entry = self._model.entry(row)
        if entry is None:
            return None, []
        if entry.path in self._model.ticked:
            return entry, self.selected_entries() or [entry]
        return entry, [entry]

    def _add_hidden_toggle(self, menu: QMenu) -> None:
        act = menu.addAction("Show hidden files")
        act.setCheckable(True)
        act.setChecked(self._show_hidden)
        act.setShortcut(QKeySequence(keys.current().hidden))
        act.setToolTip("Files and folders whose names start with a dot")
        act.toggled.connect(self.set_show_hidden)

    # -- new folder, rename, delete: what they act on ---------------------------------
    def _ticked_here(self) -> list[RemoteEntry]:
        """What is ticked in the folder shown, by name (Delete acts on these)."""
        return self._model.ticked_in_name_order()

    def _changes_for(self, row: int) -> list[RemoteEntry]:
        """What Rename and Delete act on from a row's menu: the ticked items
        of the folder shown when the row is one of them, else the row."""
        entry = self._model.entry(row)
        if entry is None:
            return []
        if entry.path in self._model.ticked:
            return self._ticked_here() or [entry]
        return [entry]

    @staticmethod
    def _tree_entry(item: QTreeWidgetItem | None) -> RemoteEntry | None:
        """The folder a tree row stands for ("/" stands for nothing that can
        be renamed or deleted)."""
        if item is None or item.data(0, KIND_ROLE) != "folder":
            return None
        path = item.data(0, PATH_ROLE)
        if not path or path == "/":
            return None
        entry = item.data(0, ENTRY_ROLE)
        if isinstance(entry, RemoteEntry) and entry.path == path:
            return entry
        return RemoteEntry(posixpath.basename(path), path, True)

    def _add_changes(self, menu: QMenu, folder: str, targets: list[RemoteEntry]) -> None:
        """New folder… (in `folder`) · Rename… (one item) · Delete… (`targets`)."""
        on = self._connected
        nf = menu.addAction(_themed("folder-new", "folder"), "New folder…")
        nf.setShortcut(QKeySequence(NEW_FOLDER_KEY))
        nf.setShortcutContext(Qt.WidgetShortcut)    # shown in the menu; the panel has the keys
        nf.setEnabled(on and bool(folder))
        nf.triggered.connect(lambda: self.new_folder_requested.emit(folder))
        if not targets:
            return
        rn = menu.addAction(_themed("edit-rename", "document-edit"), "Rename…")
        rn.setShortcut(QKeySequence(RENAME_KEY))
        rn.setShortcutContext(Qt.WidgetShortcut)
        rn.setEnabled(on and len(targets) == 1)
        if len(targets) != 1:
            rn.setToolTip("Rename one item at a time")
        rn.triggered.connect(lambda: self.rename_requested.emit(targets[0]))
        n = len(targets)
        dl = menu.addAction(_themed("edit-delete", "user-trash"),
                            "Delete…" if n == 1 else f"Delete {n} items…")
        keys.set_delete_shortcut(dl, QKeySequence(DELETE_KEY))
        dl.setShortcutContext(Qt.WidgetShortcut)
        dl.setEnabled(on)
        dl.triggered.connect(lambda: self.delete_requested.emit(list(targets)))

    def request_new_folder(self) -> None:
        """Ctrl+Shift+N: a new folder in the folder shown."""
        if self._connected and self._current:
            self.new_folder_requested.emit(self._current)

    def request_rename(self) -> None:
        """F2: rename the list's current row (or the tree's current folder,
        when the tree has the keyboard)."""
        if not self._connected:
            return
        if self.tree.hasFocus():
            entry = self._tree_entry(self.tree.currentItem())
        else:
            cur = self.table.currentIndex()
            entry = self._model.entry(cur.row()) if cur.isValid() and self._page == "list" else None
        if entry is not None:
            self.rename_requested.emit(entry)

    def request_delete(self) -> None:
        """The Delete key (and ⌘⌫ on the Mac, from the list or the tree
        only: ftptus/ui/keys.py): what is ticked in the folder shown, or else the
        list's current row (the tree's current folder, when the tree has
        the keyboard)."""
        if not self._connected:
            return
        if self.tree.hasFocus():
            entry = self._tree_entry(self.tree.currentItem())
            targets = [entry] if entry is not None else []
        else:
            targets = self._ticked_here() if self._model.path == self._current else []
            if not targets and self._page == "list":
                cur = self.table.currentIndex()
                entry = self._model.entry(cur.row()) if cur.isValid() else None
                targets = [entry] if entry is not None else []
        if targets:
            self.delete_requested.emit(targets)

    def menu_for_row(self, row: int) -> QMenu | None:
        """The right-click menu for a row (built, not shown): Open (a
        folder), Download · New folder…, Rename…, Delete… · Measure size
        (folders), Copy server path · Show hidden files."""
        entry, targets = self._targets_for(row)
        if entry is None:
            return None
        menu = QMenu(self)
        n = len(targets)
        if entry.is_dir:
            op = menu.addAction(_themed("folder-open", "document-open-folder"), "Open")
            op.triggered.connect(lambda: self.open_folder(entry.path))
            menu.setDefaultAction(op)
        dl = menu.addAction(_themed("download", "go-down"),
                            "Download" if n == 1 else f"Download {n} items")
        dl.triggered.connect(lambda: self.download_requested.emit(list(targets)))
        menu.addSeparator()
        self._add_changes(menu, self._current, self._changes_for(row))
        menu.addSeparator()
        folders = [e.path for e in targets if e.is_dir]
        if folders:
            ms = menu.addAction(_themed("measure", "view-statistics"),
                                "Measure size" if len(folders) == 1 else "Measure sizes")
            ms.triggered.connect(lambda: self._measure(folders))
        cp = menu.addAction(_themed("edit-copy"),
                            "Copy server path" if n == 1 else "Copy server paths")
        cp.triggered.connect(lambda: QGuiApplication.clipboard().setText(
            "\n".join(e.path for e in targets)))
        menu.addSeparator()
        self._add_hidden_toggle(menu)
        return menu

    def menu_for_folder(self) -> QMenu | None:
        """The menu for the empty part of the list: the folder shown
        (New folder… · Refresh, Copy server path · Show hidden files)."""
        if not self._current:
            return None
        path = self._current
        menu = QMenu(self)
        self._add_changes(menu, path, [])
        menu.addSeparator()
        rf = menu.addAction(_themed("view-refresh"), "Refresh")
        rf.setEnabled(self._connected)
        rf.triggered.connect(self.refresh)
        cp = menu.addAction(_themed("edit-copy"), "Copy server path")
        cp.triggered.connect(lambda: QGuiApplication.clipboard().setText(path))
        menu.addSeparator()
        self._add_hidden_toggle(menu)
        return menu

    def _list_menu(self, row: int, where: QPoint) -> None:
        menu = self.menu_for_row(row) if row >= 0 else self.menu_for_folder()
        if menu is not None:
            self._popup(menu, where)

    def _popup(self, menu: QMenu, where: QPoint) -> None:
        """Show a menu and let it go (a separate step, so tests can stand in)."""
        menu.exec(where)
        let_go(menu)

    def _measure(self, paths: list[str]) -> None:
        self._model.set_measuring(paths, True)
        self.size_requested.emit(list(paths))

    def menu_for_tree_item(self, item: QTreeWidgetItem | None) -> QMenu | None:
        """The right-click menu for a folder in the tree (built, not shown):
        Open, Download · New folder… (inside it), Rename…, Delete… · Copy
        server path · Show hidden files.  The empty part of the tree: New
        folder… in the folder shown, and Show hidden files."""
        if item is None:
            if not self._current or not self._connected:
                return None
            menu = QMenu(self)
            self._add_changes(menu, self._current, [])
            menu.addSeparator()
            self._add_hidden_toggle(menu)
            return menu
        if item.data(0, KIND_ROLE) not in ("top", "folder"):
            return None
        path = item.data(0, PATH_ROLE)
        entry = item.data(0, ENTRY_ROLE)
        menu = QMenu(self)
        op = menu.addAction(_themed("folder-open", "document-open-folder"), "Open")
        op.triggered.connect(lambda: self.open_folder(path))
        menu.setDefaultAction(op)
        if isinstance(entry, RemoteEntry):
            menu.addAction(_themed("download", "go-down"), "Download").triggered.connect(
                lambda: self.download_requested.emit([entry]))
        menu.addSeparator()
        changing = self._tree_entry(item)
        self._add_changes(menu, path, [changing] if changing is not None else [])
        menu.addSeparator()
        menu.addAction(_themed("edit-copy"), "Copy server path").triggered.connect(
            lambda: QGuiApplication.clipboard().setText(path))
        menu.addSeparator()
        self._add_hidden_toggle(menu)
        return menu

    def _tree_menu(self, item, where: QPoint) -> None:
        menu = self.menu_for_tree_item(item)
        if menu is not None:
            self._popup(menu, where)
