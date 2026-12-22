"""The "This computer" pane: the folders on this computer, beside the server.

The window is two panes like FileZilla: this one on the left, the server
(BrowserPanel) on the right.  Downloads go into the folder open here; ticked
files and folders here are uploaded into the server folder open on the
right.  The pane looks and behaves like the server's file list - same
breadcrumbs, tick boxes, natural sort, filter, keyboard and state pages - so
the two read as one app.

Public API (for the window)
---------------------------
    REMOTE_ENTRIES_MIME = "application/x-ftptus-remote-entries"

    class LocalPane(QWidget):
        folder_changed = Signal(str)       # the folder open now (absolute path)
        selection_changed = Signal(object) # [str] absolute paths ticked, in every folder
        upload_requested = Signal(list)    # [str] absolute paths to upload (Upload button,
                                           #   right-click menu); the window clears the
                                           #   ticks with clear_ticks() once queued
        download_dropped = Signal(bytes)   # the raw REMOTE_ENTRIES_MIME payload of server
                                           #   items dropped here: download into
                                           #   current_folder()
        show_hidden_changed = Signal(bool) # extra: "Show hidden files" was switched
        message = Signal(str, str)         # (text, kind): a notice for the window to show;
                                           #   kind is "info" ("Moved 3 items to the trash")
                                           #   or "warning" ("Couldn't rename …", or the
                                           #   busy check's reason)

        LocalPane(parent=None, *, folder="", backend=None, fallback_folder="")
            folder:          open this folder straight away (else the fallback
                             folder is opened when the pane is first shown)
            backend:         localfs.LocalBackend (tests and previews pass their own)
            fallback_folder: where "Go to …" leads when a drive is unplugged
                             (default: the desktop's Downloads folder)
        set_folder(path)                   # open a folder (also "~/…", "file:///…")
        current_folder() -> str
        refresh()                          # list the folder again (F5)
        ticked_paths() -> list[str]        # everything ticked, every folder; an item
                                           #   inside a ticked folder is left out
        clear_ticks()
        set_upload_target(server_folder: str, connected: bool | None = None)
                                           # "" = nowhere to upload: Upload is disabled,
                                           #   "Connect to the server to upload", or with
                                           #   connected=True "Open a folder on the server to
                                           #   upload into"; a path: the tooltip names it
        header_state() -> str              # column widths and sort (Settings.local_columns)
        restore_header_state(state: str)   # damaged or foreign states are ignored
        set_busy_check(fn)                 # fn(path: str) -> str: why `path` (or something
                                           #   inside it) can't be renamed or deleted now,
                                           #   being part of an unfinished transfer; "" if it
                                           #   can (None: no check).  Rename and delete refuse
                                           #   such items: message(reason, "warning")
      extras
        state() -> str                     # list, loading, empty, hidden-only, nomatch,
                                           #   denied, missing, unplugged, error
        set_show_hidden(on) / show_hidden() -> bool   # Ctrl+H and the right-click menu
        set_recent(paths) / recent_folders()          # recent folders in the places menu
        visible_entries() -> list[LocalEntry]; tick(name, on=True) -> bool
        set_filter_text(text) / filter_text(); edit_location() (Ctrl+L)
        set_compact_header(on)             # DESIGN.md Round 3: no "This computer" row,
                                           #   the places button starts the path row
        current_place() -> PlaceItem | None   # what the places button names
        mime_for(paths) -> QMimeData       # what dragging those paths out carries
        new_folder()                       # ask for a name, make it here, pick it (Ctrl+Shift+N)
        rename_row(row=-1)                 # ask for a new name (F2; -1: the current row)
        delete_items(permanently=False, row=-1)
                                           # Delete: to the trash; Shift+Delete: for good
                                           #   (row=-1: the ticked items here, or the current row)
        can_change() -> bool               # a folder is open and listed: those three can run
        is_changing() -> bool              # one of them is still working (off the GUI thread)
        menu_for_row(row) / menu_for_empty() / places_menu  (built, not shown)
        name_dialog(kind, entry=None) / delete_question(entries, why)   (built, not shown)
        opener, folder_chooser             # replaceable: tests never open anything
        ask_name, ask_confirm              # replaceable: run those two dialogs (tests answer)

Listing, measuring folder sizes and free space all happen off the GUI
thread (a folder can hold 100,000 entries, a network share can stop
answering); the open folder is watched (QFileSystemWatcher, throttled) so
finished downloads appear by themselves - a network share, which can't be
watched, is looked at again every few seconds instead (is_polling()).  Names
are only ever shown as plain text, with control characters as �.

Drag and drop: dragging ticked items (or the row under the pointer) out of
the list carries text/uri-list with file:// URLs; drops of
REMOTE_ENTRIES_MIME anywhere on the pane emit download_dropped(bytes); any
other drop is ignored.

Changing files: New folder (Ctrl+Shift+N), Rename (F2) and Delete (Delete)
work in the folder open here, from the keys or the right-click menu (in the
server list's order: Open, Upload, then New folder…, Rename…, Move to
trash).  Delete moves the ticked items shown in this folder (or, with none
ticked, the current row) to the desktop's trash without asking - it can be
undone - and says what happened; anything that can't go to the trash (a
drive or share without one) is only deleted for good after asking, with
Cancel the default.  Shift+Delete deletes for good, always after asking.
On the Mac ⌘⌫ and ⌥⌘⌫ do the same as Delete and Shift+Delete, and ⇧⌘.
shows hidden files (ftptus/ui/keys.py).
Names are checked as they are typed: no "/", "." or "..", no hidden
characters or direction overrides, at most 255 bytes, and not a name already
there (capitals don't count on drives formatted for Windows).  Nothing is
ever overwritten; a link is renamed or removed itself, never what it points
to; the disk work happens off the GUI thread, then the list updates and the
new or renamed item is picked (not ticked).  A ticked item stays ticked
under its new name.
"""
from __future__ import annotations

import itertools
import json
import os
import sys
import queue
import threading
import time
from dataclasses import replace
from typing import Callable

import shiboken6
from PySide6.QtCore import (
    QAbstractTableModel, QByteArray, QCoreApplication, QEvent, QFileSystemWatcher, QMimeData,
    QModelIndex, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, QUrl, Signal, Slot,
)
from PySide6.QtGui import (
    QColor, QCursor, QDesktopServices, QDrag, QFont, QFontMetrics, QGuiApplication, QIcon,
    QKeySequence, QPainter, QPen, QPixmap, QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFileDialog, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMenu, QSizePolicy, QStackedWidget, QStyledItemDelegate, QToolButton,
    QToolTip, QTreeView, QVBoxLayout, QWidget,
)

from .. import fsinfo, kiofuse, localfs
from ..humanize import friendly_date, friendly_size
from ..localfs import FolderListing, ListError, LocalBackend, LocalEntry, PlaceItem, Selection, shown_name
from ..validation import is_safe_remote_name
from . import keys
# The server list's building blocks, so both lists look and behave the same.
from .browser import (
    _CHIP_MAX, _FIELD_HEIGHT, _KEYBOARD_REASONS, _OPEN_NARROW, _OPEN_W, COL_DATE,
    COL_NAME, COL_OPEN, COL_SIZE, MEASURING, ColumnPlan, ColumnWidths, _chevron, _draw_check,
    _DropHint, _entry_icon, _Field, _FilterEdit, _fit_name_column, _indicator_size,
    _name_geometry, _no_mnemonic, _PathEdit, _StatePage, _TickHeader, cell_date_text,
    cell_size_text, column_widths, crumbs_needed_width, fit_filter_to_path, is_user_resize,
    leave_auto_columns, muted_on, name_need, row_fill, widest_of,
)
from .download_bar import _FitLabel, _LinkButton, control_height, summarize
from .downloads_panel import header_state_is_valid
from .conflict_dialog import shown
from .local_dialogs import DeleteConfirm, NameDialog, delete_confirm, stem_length
from .theme import (
    L, M, RADIUS_SM, S, XS, colors, font, list_row_height, mix, set_role,
)
from .widgets import (
    TransferTarget,
    choose_folder,
    OWN_HIGHLIGHT, ActionButton, Card, IconButton, Spinner, icon, label, let_go,
    plain_tooltip,
)

__all__ = ["LocalPane", "REMOTE_ENTRIES_MIME"]

# What server items carry when dragged out of the server list (the window
# decides the payload; this pane only passes the bytes on).
REMOTE_ENTRIES_MIME = "application/x-ftptus-remote-entries"
URI_LIST = "text/uri-list"

_HEADERS = ("Name", "Size", "Modified", "")
_NAME_FLAGS = Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemNeverHasChildren
_CELL_FLAGS = Qt.ItemIsEnabled | Qt.ItemNeverHasChildren
_SORT_KEYS = {COL_NAME: localfs.NAME, COL_SIZE: localfs.SIZE, COL_DATE: localfs.MODIFIED}

_HISTORY = 50              # how far Back remembers
_RECENT = 12               # folders remembered for the places menu
_LOADING_DELAY_MS = 150    # a quick listing never flashes "Opening folder…"
_SLOW_MS = 6000            # then say the drive is slow, and offer a way back
_WATCH_MS = 400            # changes in the open folder: list again at most this often
_RETRY_MS = 3000           # an unplugged drive: look again this often
_POLL_MS = 5000            # a network share (not watchable): look again this often
_PANE_FILTER_MAX = 200
_PANE_FILTER_MIN = 72        # the search box gives way down to this before the breadcrumb is cut
_BIG = 2000                # rows above which the list is repainted rather than told each change
_HUGE = 20_000             # rows above which typing in the filter waits for a pause
_FILTER_PAUSE_MS = 180
_FOLDER_TIP = "Tick the box to upload it · double-click to open"
NOTHING_TICKED = "Tick items to upload"


# ---- work off the GUI thread ---------------------------------------------------
class _Bridge(QObject):
    """Carries results from worker threads back to the GUI thread, to the
    widget that asked (if it still exists)."""

    finished = Signal(int, object)

    def __init__(self) -> None:
        super().__init__(QCoreApplication.instance())
        self._lock = threading.Lock()
        self._callbacks: dict[int, tuple[Callable[[object], None], QObject]] = {}
        self._tokens = itertools.count(1)
        self.finished.connect(self._deliver, Qt.QueuedConnection)

    def register(self, owner: QObject, callback: Callable[[object], None]) -> int:
        with self._lock:
            token = next(self._tokens)
            self._callbacks[token] = (callback, owner)
        return token

    def post(self, token: int, result: object) -> None:
        """From any thread."""
        try:
            if shiboken6.isValid(self):
                self.finished.emit(token, result)
        except RuntimeError:          # the app is shutting down
            pass

    @Slot(int, object)
    def _deliver(self, token: int, result: object) -> None:
        with self._lock:
            callback, owner = self._callbacks.pop(token, (None, None))
        if callback is not None and shiboken6.isValid(owner):
            callback(result)


_BRIDGE: _Bridge | None = None


def _bridge() -> _Bridge:
    global _BRIDGE
    if _BRIDGE is None or not shiboken6.isValid(_BRIDGE):
        _BRIDGE = _Bridge()
    return _BRIDGE


def _run(owner: QObject, fn: Callable[[], object], callback: Callable[[object], None]) -> int:
    """fn() in a thread of its own (a stuck network share never holds up the
    next folder); callback(result or exception) later on the GUI thread."""
    bridge = _bridge()
    token = bridge.register(owner, callback)

    def work() -> None:
        try:
            result = fn()
        except BaseException as exc:  # noqa: BLE001 - delivered to the callback
            result = exc
        bridge.post(token, result)

    threading.Thread(target=work, name="ftptus-local", daemon=True).start()
    return token


class _Pool:
    """A few daemon threads that measure folder sizes, one folder at a time
    each, so ticking hundreds of folders doesn't start hundreds of threads."""

    def __init__(self, workers: int = 3) -> None:
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._workers = workers
        self._started = 0
        self._lock = threading.Lock()

    def submit(self, owner: QObject, fn: Callable[[], object],
               callback: Callable[[object], None]) -> int:
        bridge = _bridge()
        token = bridge.register(owner, callback)
        self._queue.put((bridge, token, fn))
        with self._lock:
            if self._started < self._workers:
                self._started += 1
                threading.Thread(target=self._loop, name="ftptus-measure", daemon=True).start()
        return token

    def _loop(self) -> None:
        while True:
            bridge, token, fn = self._queue.get()
            try:
                result = fn()
            except BaseException as exc:  # noqa: BLE001
                result = exc
            bridge.post(token, result)


_SIZES = _Pool(3)


# ---- small helpers ----------------------------------------------------------------
_ICONS: dict[str, QIcon] = {}


def _themed(*names: str) -> QIcon:
    key = "|".join(names)
    ic = _ICONS.get(key)
    if ic is None:
        ic = _ICONS[key] = icon(*names)
    return ic


def _upload_icon() -> QIcon:
    # Breeze's "cloud-upload" is the arrow-up-from-a-tray twin of "download".
    return _themed("upload", "cloud-upload", "go-up")


def _place_icon(place: PlaceItem) -> QIcon:
    if place.kind == "downloads":
        return _themed("folder-download", "folder-downloads", "folder")
    if place.kind == "home":
        return _themed("user-home", "folder")
    if place.kind == "desktop":
        return _themed("user-desktop", "folder-desktop", "folder")
    if place.kind == "documents":
        return _themed("folder-documents", "folder")
    if place.kind == "drive":
        if place.drive_kind == "removable":
            return _themed("drive-removable-media-usb", "drive-removable-media", "drive-harddisk")
        if place.drive_kind == "network":
            return _themed("folder-network", "network-workgroup", "network-server", "folder")
        return _themed("drive-harddisk", "drive-removable-media")
    return _themed("folder")


def _base(path: str) -> str:
    return os.path.basename(path.rstrip("/")) or "/"


def _name_order(listing: FolderListing) -> Callable[[], list[LocalEntry]]:
    """The listing's entries in name order (folders and files together),
    worked out once, the first time it's needed."""
    done: list[list[LocalEntry]] = []

    def get() -> list[LocalEntry]:
        if not done:
            keys, ents = listing.keys, listing.entries
            done.append([ents[i] for i in sorted(range(len(keys)), key=keys.__getitem__)])
        return done[0]
    return get


def _short(text: str, n: int = 28) -> str:
    return text if len(text) <= n else text[:n // 2 - 1] + "…" + text[-(n // 2 - 1):]


def _run_confirm(box: DeleteConfirm) -> bool:
    box.exec()
    return box.confirmed()


def _items(n: int) -> str:
    return "1 item" if n == 1 else f"{n} items"


def _moved_path(path: str, old: str, new: str) -> str:
    """`path` after `old` was renamed to `new` (unchanged if not inside it)."""
    return new + path[len(old):] if localfs.is_under(path, old) else path


# ---- the list's data --------------------------------------------------------------
class _LocalModel(QAbstractTableModel):
    """One folder's entries, filtered and sorted in Python.  The listing
    arrives with its names lower-cased and its natural sort keys worked out
    (in the worker thread), so 100,000 entries are shown in a blink."""

    check_toggled = Signal(str, bool)   # path, on: a tick set from outside (accessibility)
    repaint_needed = Signal()           # every row looks different (a big folder's ticks)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.path = ""
        self._entries: list[LocalEntry] = []
        self._lower: list[str] = []
        self._keys: list[tuple] = []
        self._order: list[int] = []
        self._dates: dict[int, str] = {}
        self._words: list[str] = []
        self._show_hidden = False
        self._sort = (COL_NAME, Qt.AscendingOrder)
        self.ticked: dict[str, LocalEntry] = {}
        self.inner: set[str] = set()
        self.sizes: dict[str, int] = {}          # measured folder totals, by path
        self.size_mtime: dict[str, float] = {}   # the folder's date when it was measured
        self.partial: set[str] = set()           # totals that left out unreadable folders
        self.measuring: set[str] = set()
        self.fstype = ""                         # the folder's filesystem, from the listing
        self._widest: tuple[tuple, int] | None = None   # (font key, px) of the widest name

    # -- contents ----------------------------------------------------------
    def set_listing(self, listing: FolderListing | None, ticked: dict[str, LocalEntry]) -> None:
        self.beginResetModel()
        if listing is None:
            self.path, self._entries, self._lower, self._keys = "", [], [], []
            self.fstype = ""
        else:
            self.path = listing.path
            self._entries, self._lower, self._keys = listing.entries, listing.lower, listing.keys
            self.fstype = getattr(listing, "fstype", "") or ""
        self._dates = {}
        self._widest = None
        self.ticked = ticked
        self._order = self._sorted(self._visible())
        self.endResetModel()

    def _visible(self) -> list[int]:
        return localfs.filter_rows(self._entries, self._lower, self._words, self._show_hidden)

    def _relist(self) -> None:
        self.beginResetModel()
        self._order = self._sorted(self._visible())
        self.endResetModel()

    def set_filter(self, text: str) -> bool:
        words = text.lower().split()
        if words == self._words:
            return False
        self._words = words
        self._relist()
        return True

    def filter_text(self) -> str:
        return " ".join(self._words)

    def widest_name(self, fm: QFontMetrics) -> int:
        """How wide the folder's widest name is on screen (all of it, hidden
        names included, so the columns stay put while searching)."""
        key = (fm.height(), fm.horizontalAdvance("Wm0"))
        if self._widest is None or self._widest[0] != key:
            self._widest = (key, widest_of([e.name for e in self._entries], fm, shown_name))
        return self._widest[1]

    def set_show_hidden(self, on: bool) -> bool:
        if on == self._show_hidden:
            return False
        self._show_hidden = on
        self._relist()
        return True

    def _sorted(self, rows: list[int]) -> list[int]:
        col, order = self._sort
        if col == COL_NAME and order == Qt.AscendingOrder:
            return rows          # listings arrive in this order (folders first)
        return localfs.sort_rows(self._entries, self._keys, rows, _SORT_KEYS.get(col, localfs.NAME),
                                 order == Qt.DescendingOrder, self.sizes)

    def sort(self, column: int, order: Qt.SortOrder = Qt.AscendingOrder) -> None:
        if column == COL_OPEN:
            return
        self._sort = (column, order)
        self.layoutAboutToBeChanged.emit()
        old = self._order
        persistent = [p for p in self.persistentIndexList() if p.isValid() and p.row() < len(old)]
        self._order = self._sorted(sorted(old))
        if persistent:
            where = {entry: row for row, entry in enumerate(self._order)}
            self.changePersistentIndexList(
                persistent, [self.index(where[old[p.row()]], p.column()) for p in persistent])
        self.layoutChanged.emit()

    def sort_column(self) -> tuple[int, Qt.SortOrder]:
        return self._sort

    # -- ticks and sizes -----------------------------------------------------
    def check_state(self, e: LocalEntry) -> Qt.CheckState:
        if e.path in self.ticked:
            return Qt.Checked
        if e.is_dir and self.inner and e.path in self.inner:
            return Qt.PartiallyChecked
        return Qt.Unchecked

    def set_inner(self, inner: set[str]) -> None:
        if inner != self.inner:
            self.inner = inner
            self.repaint_all()

    def set_size(self, path: str, total: int, complete: bool = True, mtime: float = 0.0) -> None:
        self.sizes[path] = int(total)
        self.size_mtime[path] = mtime
        if complete:
            self.partial.discard(path)
        else:
            self.partial.add(path)
        self.measuring.discard(path)
        self.repaint_path(path)

    def forget_size(self, path: str) -> None:
        self.sizes.pop(path, None)
        self.size_mtime.pop(path, None)
        self.partial.discard(path)

    def move_size(self, old: str, new: str) -> None:
        """A measured folder was renamed: its size goes with it."""
        if old in self.sizes:
            self.sizes[new] = self.sizes.pop(old)
            self.size_mtime[new] = self.size_mtime.pop(old, 0.0)
            if old in self.partial:
                self.partial.discard(old)
                self.partial.add(new)

    def set_measuring(self, paths, on: bool) -> None:
        paths = list(paths)
        for path in paths:
            if on:
                self.measuring.add(path)
            else:
                self.measuring.discard(path)
        if len(paths) > 8:
            self.repaint_all()
        else:
            for path in paths:
                self.repaint_path(path)

    def repaint_all(self) -> None:
        if not self._order:
            return
        if len(self._order) > _BIG:
            # dataChanged over 100,000 rows makes the view walk every one of them.
            self.repaint_needed.emit()
        else:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._order) - 1, COL_OPEN))

    def repaint_path(self, path: str) -> None:
        row = self.row_of(path)
        if row >= 0:
            self.dataChanged.emit(self.index(row, 0), self.index(row, COL_OPEN))

    # -- lookups -------------------------------------------------------------
    def entry(self, row: int) -> LocalEntry | None:
        if 0 <= row < len(self._order):
            return self._entries[self._order[row]]
        return None

    def row_of(self, path: str) -> int:
        ents = self._entries
        for row, i in enumerate(self._order):
            if ents[i].path == path:
                return row
        return -1

    def find(self, name: str) -> LocalEntry | None:
        return next((e for e in self._entries if e.name == name), None)

    def total(self) -> int:
        """Entries in the folder, hidden ones included, whatever the filter."""
        return len(self._entries)

    def shown_total(self) -> int:
        """Entries the list would show with no filter."""
        if self._show_hidden:
            return len(self._entries)
        return sum(1 for e in self._entries if not e.hidden)

    def entries(self) -> list[LocalEntry]:
        return self._entries

    def is_ticked_row(self, row: int) -> bool:
        e = self.entry(row)
        return e is not None and e.path in self.ticked

    def visible_entries(self) -> list[LocalEntry]:
        ents = self._entries
        return [ents[i] for i in self._order]

    def size_text(self, e: LocalEntry) -> str:
        if e.broken or e.special:
            return "—"
        if not e.is_dir:
            return friendly_size(e.size)
        if e.path in self.sizes:
            return friendly_size(self.sizes[e.path])
        if e.path in self.measuring:
            return MEASURING
        return ""                       # not measured yet: blank, as in the server list

    def date_text(self, row: int) -> str:
        i = self._order[row]
        text = self._dates.get(i)
        if text is None:
            text = self._dates[i] = friendly_date(self._entries[i].mtime)
        return text

    def tooltip(self, e: LocalEntry) -> str:
        lines = [shown_name(e.name)]
        if e.broken:
            lines.append("A shortcut to something that isn't there any more")
        elif e.is_dir:
            lines.append(_FOLDER_TIP)
        elif e.special:
            lines.append("Not an ordinary file, so it can't be uploaded")
        else:
            lines.append(friendly_size(e.size))
        if e.is_link and not e.broken:
            where = f" ({shown_name(e.link_target)})" if e.link_target else ""
            lines.append(f"A shortcut to another place on this computer{where}")
        if e.hidden:
            lines.append("Hidden")
        if not is_safe_remote_name(e.name):
            lines.append("Its name has characters a server may not accept")
        return plain_tooltip("\n".join(lines))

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
        e = self._entries[self._order[index.row()]]
        col = index.column()
        if role in (Qt.DisplayRole, Qt.AccessibleTextRole):
            if col == COL_NAME:
                return shown_name(e.name)
            if col == COL_SIZE:
                return self.size_text(e)
            if col == COL_DATE:
                return self.date_text(index.row())
            return "Open" if e.is_dir and role == Qt.AccessibleTextRole else ""
        if col == COL_NAME:
            if role == Qt.AccessibleDescriptionRole:
                return self.size_text(e)
            if role == Qt.CheckStateRole:
                return self.check_state(e).value
            if role == Qt.DecorationRole:
                return _entry_icon(e)
            if role == Qt.ToolTipRole:
                return self.tooltip(e)
        if role == Qt.ToolTipRole:
            if col == COL_OPEN and e.is_dir:
                return "Double-click to open this folder"
            if col == COL_SIZE and e.is_dir and e.path not in self.sizes:
                return MEASURING if e.path in self.measuring else \
                    "Tick the folder to see how big it is"
            if col == COL_SIZE and e.path in self.partial:
                return "Some folders inside couldn't be read, so it may be bigger"
            if col == COL_DATE:
                return self.date_text(index.row()) or None    # in full when the cell is short
        if role == Qt.TextAlignmentRole and col == COL_SIZE:
            return int(Qt.AlignRight | Qt.AlignVCenter)
        return None

    def setData(self, index, value, role=Qt.EditRole) -> bool:  # noqa: N802
        if role != Qt.CheckStateRole or not index.isValid() or index.column() != COL_NAME:
            return False
        e = self.entry(index.row())
        if e is None:
            return False
        self.check_toggled.emit(e.path, value in (Qt.Checked, Qt.Checked.value))
        return True


# ---- the list ------------------------------------------------------------------------
class _LocalDelegate(QStyledItemDelegate):
    """Paints one cell's content; the row background is drawn by the view."""

    def __init__(self, view: "_LocalList") -> None:
        super().__init__(view)
        self._view = view

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        # The same compact rows as the server list and the transfers.
        return QSize(60, list_row_height(self._view.font()))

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
        quiet = entry.hidden or entry.broken or entry.special
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if col == COL_NAME:
            check, icon_rect, text_x = _name_geometry(cell, _indicator_size(view.style()))
            _draw_check(painter, view, check, model.check_state(entry),
                        hover=view.box_hover_row() == index.row())
            if quiet:
                painter.setOpacity(0.55)
            _entry_icon(entry).paint(painter, icon_rect)
            painter.setOpacity(1.0)
            if entry.is_link:
                badge = QRect(icon_rect.left() - 2, icon_rect.bottom() - 10, 12, 12)
                _themed("emblem-symbolic-link", "emblem-link").paint(painter, badge)
            text_rect = QRect(text_x, cell.top(), max(0, cell.right() - text_x - S), cell.height())
            painter.setPen(muted_on(c, view.row_fill(index.row())) if quiet else c.text)
            painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft | Qt.TextSingleLine,
                             fm.elidedText(shown_name(entry.name), Qt.ElideMiddle, text_rect.width()))
        elif col == COL_SIZE:
            area = cell.adjusted(S, 0, -M, 0)
            painter.setPen(muted_on(c, view.row_fill(index.row())))
            painter.drawText(area, Qt.AlignVCenter | Qt.AlignRight,
                             cell_size_text(fm, model.size_text(entry), area.width()))
        elif col == COL_DATE:
            area = cell.adjusted(M, 0, -S, 0)
            painter.setPen(muted_on(c, view.row_fill(index.row())))
            painter.drawText(area, Qt.AlignVCenter | Qt.AlignLeft,
                             cell_date_text(fm, model.date_text(index.row()), area.width()))
        elif col == COL_OPEN and entry.is_dir:
            ow = view.open_width
            center = QPointF(cell.right() + 1 - ow / 2, cell.top() + cell.height() / 2)
            if view.open_hover_row() == index.row():
                painter.setPen(Qt.NoPen)
                painter.setBrush(mix(c.surface_hover, c.text, 0.10))
                r = min(13.0, ow / 2 - 1)
                painter.drawEllipse(center, r, r)
                tone = c.text
            elif view.folder_hover_row() == index.row():
                tone = c.text
            else:
                tone = c.muted
            _chevron(painter, center, 4.5, tone, "right", 1.6)
        painter.restore()


class _LocalList(QTreeView):
    """The folder's contents, behaving like the server's file list: a plain
    click on a row only makes it the current row (outlined, for Space); its
    tick box, Space, Ctrl+click and Shift+click (a range) tick.  A
    double-click opens a folder or ticks a file.  Clicks act on release, so
    pressing and moving drags the row (and everything ticked with it) out
    instead."""

    row_clicked = Signal(int, object)     # row, keyboard modifiers: tick
    row_current = Signal(int)              # a plain click made this row current
    row_double_clicked = Signal(int)
    open_clicked = Signal(int)
    toggle_key = Signal(int)
    open_key = Signal(int)
    tick_all_key = Signal()
    drag_requested = Signal(int)          # row the drag started on
    menu_key = Signal(int)                # the Menu key on a row
    rename_key = Signal(int)              # F2 on a row
    delete_key = Signal(int, bool)        # Delete (False) or Shift+Delete (True); row or -1
    new_folder_key = Signal()             # Ctrl+Shift+N

    def __init__(self, model: _LocalModel, parent=None) -> None:
        super().__init__(parent)
        self._hover_row = -1
        self._hover_zone = ""
        self._ring = False
        self._opened_at = (-1.0, QPoint())
        self._press: tuple[int, str, QPoint, object] | None = None   # row, zone, pos, modifiers
        self._after_double = False
        self.setHeader(_TickHeader(self))
        self.setModel(model)
        model.modelReset.connect(lambda: self._set_hover(-1, ""))
        model.repaint_needed.connect(self.viewport().update)
        self.setItemDelegate(_LocalDelegate(self))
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
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setTextElideMode(Qt.ElideMiddle)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.setAccessibleName("Files and folders on this computer")
        self.setDragEnabled(False)           # drags are started by hand (see mouseMoveEvent)
        self.setAcceptDrops(False)           # drops are the pane's
        self.viewport().setAcceptDrops(False)
        self._auto_fit = True
        self._sizing = False
        self._refit = False
        self._widths: ColumnWidths | None = None
        self.open_width = _OPEN_W
        self.plan: ColumnPlan | None = None
        model.modelReset.connect(self._fit_name)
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

    def entry_model(self) -> _LocalModel:
        return self.model()

    # -- zones -------------------------------------------------------------
    def hover_row(self) -> int:
        return self._hover_row

    def open_hover_row(self) -> int:
        return self._hover_row if self._hover_zone == "open" else -1

    def box_hover_row(self) -> int:
        return self._hover_row if self._hover_zone == "box" else -1

    def folder_hover_row(self) -> int:
        if self._hover_zone in ("row", "open"):
            entry = self.model().entry(self._hover_row)
            if entry is not None and entry.is_dir:
                return self._hover_row
        return -1

    def zone_at(self, pos) -> tuple[int, str]:
        """(row, zone): "box" (the tick box and the gutter before the icon),
        "open" (a folder's ›), "row" (the rest of a row), or (-1, "")."""
        idx = self.indexAt(pos)
        if not idx.isValid():
            return -1, ""
        row, col = idx.row(), idx.column()
        if col == COL_OPEN:
            entry = self.model().entry(row)
            on_chevron = pos.x() >= self.visualRect(idx).right() - self.open_width
            return row, ("open" if entry is not None and entry.is_dir and on_chevron else "row")
        if col == COL_NAME:
            _, icon_rect, _ = _name_geometry(self.visualRect(idx), _indicator_size(self.style()))
            if pos.x() < icon_rect.left() - 3:
                return row, "box"
        return row, "row"

    # -- columns -------------------------------------------------------------
    def column_widths(self) -> ColumnWidths:
        if self._widths is None:
            self._widths = column_widths(self)
        return self._widths

    def name_need(self) -> int:
        return name_need(self.model().widest_name(self.fontMetrics()), self.column_widths())

    def _fit_columns(self) -> None:
        """The same rules as the server list (browser.plan_columns)."""
        self._widths = None
        self._fit_name()

    def _fit_name(self) -> None:
        if not self._auto_fit:
            return
        _fit_name_column(self)

    def _on_section_resized(self, logical: int, old: int, new: int) -> None:
        if is_user_resize(self, logical, old, new):
            self._auto_fit = False
            leave_auto_columns(self)

    def columns_auto(self) -> bool:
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
        raw = bytes(self.header().saveState().toBase64()).decode("ascii")
        return json.dumps({"auto": self._auto_fit, "header": raw})

    def restore_column_state(self, state: str) -> bool:
        """Put back what column_state() returned; anything unreadable,
        damaged or from another set of columns is ignored (False)."""
        try:
            data = json.loads(state) if state else None
            raw = QByteArray.fromBase64(data["header"].encode("ascii"))
            auto = bool(data.get("auto", True))
        except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
            return False
        # Qt trusts what restoreState() reads; a damaged state can crash it.
        if not header_state_is_valid(bytes(raw), len(_HEADERS)):
            return False
        header = self.header()
        self._sizing = True
        try:
            ok = header.restoreState(raw) and header.count() == len(_HEADERS)
            header.setStretchLastSection(True)
            header.setMinimumSectionSize(_OPEN_NARROW)
            for col in (COL_NAME, COL_SIZE, COL_DATE):
                header.setSectionResizeMode(col, QHeaderView.Interactive)
            header.setSectionResizeMode(COL_OPEN, QHeaderView.Fixed)
            for col in range(len(_HEADERS)):
                header.setSectionHidden(col, False)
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
        return ok

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit_name()

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.FontChange:
            self._fit_columns()
        super().changeEvent(event)

    # -- painting ------------------------------------------------------------
    def drawRow(self, painter: QPainter, option, index) -> None:  # noqa: N802
        row = index.row()
        c = colors(self.palette())
        r = QRectF(XS, option.rect.top() + 1, self.viewport().width() - 2 * XS,
                   option.rect.height() - 2)
        fill = self.row_fill(row, c)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if fill is not None:
            painter.setPen(Qt.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(r, RADIUS_SM, RADIUS_SM)
        if self._ring and self.hasFocus() and self.currentIndex().row() == row:
            # The same 2 px ring as the server list (Colors.focus: 3:1 on cards).
            painter.setPen(QPen(c.focus, 2))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(r.adjusted(1, 1, -1, -1), RADIUS_SM, RADIUS_SM)
        painter.restore()
        super().drawRow(painter, option, index)

    def row_fill(self, row: int, c=None) -> QColor | None:
        """The fill behind `row` (None: the card), for readable text on it."""
        c = c or colors(self.palette())
        return row_fill(c, self.model().is_ticked_row(row), row == self._hover_row)

    def _set_hover(self, row: int, zone: str) -> None:
        if (row, zone) != (self._hover_row, self._hover_zone):
            old = self._hover_row
            self._hover_row, self._hover_zone = row, zone
            if self.folder_hover_row() >= 0:
                self.viewport().setCursor(Qt.PointingHandCursor)
            else:
                self.viewport().unsetCursor()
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
        """Does a double-click here open a folder (rather than tick)?"""
        entry = self.model().entry(row)
        if entry is None or not entry.is_dir:
            return False
        if zone == "open":
            return True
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
        when, where = self._opened_at
        if when < 0 or time.monotonic() - when > QApplication.doubleClickInterval() / 1000 + 0.05:
            return False
        reach = max(QApplication.styleHints().mouseDoubleClickDistance(), 4)
        return (pos - where).manhattanLength() <= reach * 2

    # -- mouse ---------------------------------------------------------------
    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        self._hover_from(pos)
        press = self._press
        if press is not None and event.buttons() & Qt.LeftButton:
            if (pos - press[2]).manhattanLength() >= QApplication.startDragDistance():
                self._press = None
                self.drag_requested.emit(press[0])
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
                    tip = "Tick to upload the whole folder"
                else:
                    tip = "Tick to upload this file"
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
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            self.setFocus(Qt.MouseFocusReason)
            self._press = None
            if self._rest_of_open_click(pos):
                event.accept()
                return
            row, zone = self.zone_at(pos)
            if row >= 0:
                self.setCurrentIndex(self.model().index(row, COL_NAME))
                self._press = (row, zone, pos, event.modifiers())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            press, self._press = self._press, None
            if self._after_double:
                self._after_double = False
            elif press is not None:
                row, zone, _pos, modifiers = press
                entry = self.model().entry(row)
                if entry is not None:
                    if self.ticks(zone, modifiers):
                        self.row_clicked.emit(row, modifiers)
                    else:
                        self._mark_current()
                        self.row_current.emit(row)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            self._press = None
            self._after_double = True        # its release is part of this, not a click
            row, zone = self.zone_at(pos)
            if row >= 0 and not self._rest_of_open_click(pos):
                if zone == "box":
                    self.row_clicked.emit(row, event.modifiers())    # two clicks, two ticks
                elif self._opens(row, zone, event.modifiers()):
                    self._opened_at = (time.monotonic(), pos)
                    self.open_clicked.emit(row)
                else:
                    self.row_double_clicked.emit(row)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    # -- keyboard ------------------------------------------------------------
    def focusInEvent(self, event) -> None:  # noqa: N802
        self._ring = event.reason() in _KEYBOARD_REASONS
        super().focusInEvent(event)
        if not self.currentIndex().isValid() and self.model().rowCount() > 0:
            self.setCurrentIndex(self.model().index(0, COL_NAME))
        self.viewport().update()

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        self.viewport().update()

    @staticmethod
    def file_key(event) -> str:
        """Which change a key asks for: "rename" (F2), "trash" (Delete),
        "delete" (Shift+Delete), "new" (Ctrl+Shift+N), or "".  On the Mac
        also ⌘⌫ ("trash") and ⌥⌘⌫ ("delete")."""
        extra = keys.extra_delete_key(event)
        if extra:
            return extra
        key, m = event.key(), event.modifiers()
        shift, ctrl = bool(m & Qt.ShiftModifier), bool(m & Qt.ControlModifier)
        other = bool(m & (Qt.AltModifier | Qt.MetaModifier))
        if other:
            return ""
        if key == Qt.Key_F2 and not (shift or ctrl):
            return "rename"
        if key == Qt.Key_Delete and not ctrl:
            return "delete" if shift else "trash"
        if key == Qt.Key_N and shift and ctrl:
            return "new"
        return ""

    def event(self, event) -> bool:
        # These keys are the list's while it has the focus, even if the
        # window uses them elsewhere (as a shortcut they could be ambiguous).
        if event.type() == QEvent.ShortcutOverride and self.file_key(event):
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if not self._ring:
            self._ring = True
            self.viewport().update()
        cur = self.currentIndex()
        key = event.key()
        what = self.file_key(event)
        if what:
            row = cur.row() if cur.isValid() else -1
            if what == "rename":
                if row >= 0:
                    self.rename_key.emit(row)
            elif what == "new":
                self.new_folder_key.emit()
            else:
                self.delete_key.emit(row, what == "delete")
            return
        if event.matches(QKeySequence.SelectAll):
            self.tick_all_key.emit()
            return
        if key == Qt.Key_Space and not event.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
            if cur.isValid():
                self.toggle_key.emit(cur.row())
            return
        if key in (Qt.Key_Return, Qt.Key_Enter):
            if cur.isValid():
                self.open_key.emit(cur.row())
            return
        if key == Qt.Key_Menu:
            self.menu_key.emit(cur.row() if cur.isValid() else -1)
            return
        super().keyPressEvent(event)


# ---- the path bar ----------------------------------------------------------------------
class _CrumbStrip(QWidget):
    """'/ › home › user › Downloads' as clickable chips; the middle folds into
    '…' when the path is long; click the empty space to type a location."""

    chip_clicked = Signal(str)
    edit_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.IBeamCursor)
        self.setToolTip(f"Click to type or paste a location ({keys.current().location_text})")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setMinimumWidth(80)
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

    def crumbs(self) -> list[tuple[str, str]]:
        return list(self._crumbs)

    def chip_texts(self) -> list[str]:
        """The chips' full (unshortened) texts, as shown."""
        return [c.property("full") for c in self._chips]

    def set_crumbs(self, crumbs: list[tuple[str, str]]) -> None:
        for chip in self._chips:
            chip.hide()
            chip.deleteLater()
        self._chips = []
        self._crumbs = list(crumbs)
        last = len(crumbs) - 1
        for i, (text, path) in enumerate(crumbs):
            shown = shown_name(text)
            chip = self._chip(shown)
            chip.setProperty("full", shown)
            if i == last:
                chip.setProperty("current", True)
                set_role(chip, "chip")
            chip.setToolTip("The top of this computer's main drive" if path == "/"
                            else plain_tooltip(shown_name(path)))
            chip.setAccessibleName(f"Go to {shown}")
            chip.clicked.connect(lambda _=False, p=path: self.chip_clicked.emit(p))
            self._chips.append(chip)
        self.setAccessibleName("Location: " + " › ".join(shown_name(t) for t, _ in crumbs))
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
        sep_w = 16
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
        """The narrowest the strip can be with the current folder's chip whole."""
        return crumbs_needed_width(self._chips, self._more)

    def _show_more(self) -> None:
        menu = self._more_menu
        if menu is None:
            menu = self._more_menu = QMenu(self)
        menu.clear()
        for i in self._hidden:
            text, path = self._crumbs[i]
            act = menu.addAction(_themed("folder"), _no_mnemonic(shown_name(text)))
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

    def paintEvent(self, _event) -> None:  # noqa: N802
        if not self._seps:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        muted = colors(self.palette()).muted
        cy = self.height() / 2
        for x in self._seps:
            _chevron(p, QPointF(x, cy), 3.5, muted, "right", 1.3)
        p.end()


class _LocationBar(_Field):
    """Breadcrumbs normally; a text box for typing or pasting a location.

    A Tab stop, as on the server side: Tab (or Shift+Tab) arriving here
    turns it into the text box with the path selected; Esc goes back to
    the breadcrumbs (Enter or Space types again); Tab moves on."""

    navigate = Signal(str)       # a folder's real path (a breadcrumb)
    typed = Signal(str)          # what was typed, as it was typed
    focus_elsewhere = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFocusPolicy(Qt.TabFocus)
        self.setAccessibleName("Location on this computer")
        self._path = ""
        self._prev_focus: QWidget | None = None
        self._stack = QStackedWidget()
        self.crumbs = _CrumbStrip()
        self.edit = _PathEdit()
        self.edit.setFrame(False)
        self.edit.setPlaceholderText("Type or paste a folder on this computer")
        self.edit.setAccessibleName("Location on this computer")
        self.edit.setToolTip("Press Enter to go there, Esc to cancel")
        self._stack.addWidget(self.crumbs)
        self._stack.addWidget(self.edit)
        self.body.setContentsMargins(XS, 1, XS, 1)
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

    def set_path(self, path: str) -> None:
        self._path = path
        self.crumbs.set_crumbs(localfs.crumbs(path))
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
        if had_focus:
            prev, self._prev_focus = self._prev_focus, None
            try:
                if prev is not None and prev is not self.edit and prev.isVisible():
                    prev.setFocus(Qt.OtherFocusReason)
                    return
            except RuntimeError:
                pass
            self.focus_elsewhere.emit()

    def _commit(self) -> None:
        text = self.edit.text()
        self.cancel_editing()
        if text.strip():
            self.typed.emit(text)


# ---- the header's places button ------------------------------------------------------
class _PlacesButton(QToolButton):
    """'▣ Downloads ⌄': the place the open folder is in (Downloads, the home
    folder, a drive…), opening the places menu; 'Places' until known.
    Painted by hand so the ⌄ always has its own room."""

    PAD = S - 2
    ICON = 16
    GAP = S - 2
    ARROW = 10
    TEXT_MAX = 180

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setPopupMode(QToolButton.InstantPopup)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_Hover)
        self.setToolTip("Go to Downloads, your other folders, recent folders or a drive")
        self._label = ""
        self._shown = ""
        self._keyboard_focus = False
        self.set_place(None, "")

    def set_place(self, icon_: QIcon | None, label: str) -> None:
        """Show the place the open folder is in ("" goes back to 'Places')."""
        self._label = label
        if label:
            self.setIcon(icon_ or _themed("folder"))
            self._shown = self.fontMetrics().elidedText(label, Qt.ElideMiddle, self.TEXT_MAX)
            self.setAccessibleName(f"Places: {label}")
        else:
            self.setIcon(_themed("bookmarks", "folder-favorites", "folder"))
            self._shown = "Places"
            self.setAccessibleName("Places")
        self.setText(_no_mnemonic(self._shown))      # '&' as is, never a shortcut
        self.updateGeometry()
        self.update()

    def place_label(self) -> str:
        return self._label

    def shown_text(self) -> str:
        return self._shown

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = self.fontMetrics()
        # +2: horizontalAdvance() rounds, elidedText() doesn't; never cut by a hair
        w = (self.PAD + self.ICON + self.GAP + fm.horizontalAdvance(self._shown) + 2
             + self.GAP + self.ARROW + self.PAD)
        return QSize(w, max(30, fm.height() + 12))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        # Allow the place name to elide before clipping the pane title.
        return QSize(2 * self.PAD + self.ICON + self.GAP + self.ARROW, self.sizeHint().height())

    def focusInEvent(self, event) -> None:  # noqa: N802
        self._keyboard_focus = event.reason() in _KEYBOARD_REASONS
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._keyboard_focus = False
        super().focusOutEvent(event)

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
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        hovered = self.underMouse() and self.isEnabled()
        if self.isDown():
            p.setPen(Qt.NoPen)
            p.setBrush(c.accent_soft)
            p.drawRoundedRect(r, RADIUS_SM, RADIUS_SM)
        elif hovered:
            p.setPen(Qt.NoPen)
            p.setBrush(c.surface_hover)
            p.drawRoundedRect(r, RADIUS_SM, RADIUS_SM)
        if self._keyboard_focus and self.hasFocus():
            p.setPen(QPen(c.accent, 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), RADIUS_SM, RADIUS_SM)
        h = self.height()
        self.icon().paint(p, QRect(self.PAD, (h - self.ICON) // 2, self.ICON, self.ICON),
                          Qt.AlignCenter, QIcon.Normal if self.isEnabled() else QIcon.Disabled)
        x = self.PAD + self.ICON + self.GAP
        room = self.width() - x - self.GAP - self.ARROW - self.PAD
        fm = self.fontMetrics()
        p.setPen(c.text if self.isEnabled() else c.muted)
        p.drawText(QRect(x, 0, max(0, room), h), Qt.AlignVCenter | Qt.AlignLeft | Qt.TextSingleLine,
                   fm.elidedText(self._shown, Qt.ElideMiddle, max(0, room)))
        _chevron(p, QPointF(self.width() - self.PAD - self.ARROW / 2, h / 2 + 0.5), 3.5,
                 c.text if hovered or self.isDown() else c.muted, "down", 1.4)
        p.end()


# ---- the action bar ---------------------------------------------------------------------
class _ActionBar(QWidget):
    """'3 items · 4.2 GB  Clear                         [⇧ Upload]', one slim
    row like the download bar.  Narrow: the summary shortens; Upload never
    goes.  (The free space is in the pane's title row, beside the places
    button, so it never reads as the server's.)"""

    PAD_Y = XS
    PAD_LEFT = S              # the summary lines up with the list's text, not the pane's edge
    CLEAR_GAP = S - _LinkButton.PAD_X

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.summary = _FitLabel(self)
        self.target = TransferTarget(self)
        self.upload_path = ""
        self.clear_button = _LinkButton("Clear", self)
        self.clear_button.setToolTip("Untick everything you've ticked, in every folder")
        self.clear_button.setAccessibleName("Clear selection")
        self.clear_button.setAccessibleDescription(self.clear_button.toolTip())
        self.upload_button = ActionButton("Upload", ("upload", "cloud-upload", "go-up"), self)
        self.upload_button.setAccessibleName("Upload")
        self._has_ticks = False
        self._fit_heights()
        QWidget.setTabOrder(self.clear_button, self.upload_button)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

    def _fit_heights(self) -> None:
        self.upload_button.setFont(font("strong"))
        self.upload_button.setFixedHeight(control_height())
        self.summary.setFont(font("strong" if self._has_ticks else "body"))

    def set_summary(self, text: str, has_ticks: bool, tip: str) -> None:
        self._has_ticks = has_ticks
        self.summary.setFont(font("strong" if has_ticks else "body"))
        set_role(self.summary, "" if has_ticks else "muted")
        self.summary.setText(text)
        self.summary.setToolTip(plain_tooltip(tip))
        self.summary.setAccessibleName(f"Selected: {text}" if has_ticks else text)
        self.clear_button.setVisible(has_ticks)
        self._relayout()

    def sizeHint(self) -> QSize:  # noqa: N802
        w = (self.PAD_LEFT + self.summary.natural_width() + self.CLEAR_GAP
             + self.clear_button.sizeHint().width() + L + self.upload_button.sizeHint().width())
        return QSize(w, control_height() + 2 * self.PAD_Y)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.upload_button.sizeHint().width() + 120, control_height() + 2 * self.PAD_Y)

    def _relayout(self) -> None:
        r = self.rect()
        if r.width() <= 0:
            return
        h = control_height()
        mid = r.height() / 2

        def place(w: QWidget, x: int, width: int, height: int) -> None:
            w.setGeometry(QRect(x, round(mid - height / 2), max(0, width), height))

        bw = self.upload_button.sizeHint().width()
        x = r.right() + 1 - bw
        place(self.upload_button, x, bw, h)
        clear_w = self.clear_button.sizeHint().width() if self._has_ticks else 0
        summary_w = self.summary.natural_width()
        budget = x - M - self.PAD_LEFT
        if clear_w and budget < clear_w + self.CLEAR_GAP + 40:
            clear_w = 0
        self.clear_button.setVisible(clear_w > 0)
        sw = max(0, min(summary_w, budget - (self.CLEAR_GAP + clear_w if clear_w else 0)))
        place(self.summary, self.PAD_LEFT, sw, self.summary.sizeHint().height())
        if clear_w:
            place(self.clear_button, self.PAD_LEFT + sw + self.CLEAR_GAP, clear_w,
                  self.clear_button.sizeHint().height())
        left = self.PAD_LEFT + sw + (self.CLEAR_GAP + clear_w if clear_w else 0)
        self.target.fit(self.upload_path if self._has_ticks else "", left + L, x - M)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._relayout()

    def event(self, event) -> bool:
        if event.type() == QEvent.LayoutRequest:      # e.g. Upload became primary: new width
            self._relayout()
            self.updateGeometry()
        return super().event(event)

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._fit_heights()
            self._relayout()
            self.updateGeometry()
        super().changeEvent(event)


# ---- the pane --------------------------------------------------------------------------
class LocalPane(QWidget):
    """The folders on this computer (see the module docstring for the API)."""

    folder_changed = Signal(str)
    # Send the fresh Python list directly, avoiding a QVariant per selected path.
    selection_changed = Signal(object)
    upload_requested = Signal(list)
    download_dropped = Signal(bytes)
    show_hidden_changed = Signal(bool)
    message = Signal(str, str)

    def __init__(self, parent=None, *, folder: str = "", backend: LocalBackend | None = None,
                 fallback_folder: str = "") -> None:
        super().__init__(parent)
        self._backend = backend or LocalBackend()
        if not fallback_folder:
            from ..paths import default_downloads_dir
            fallback_folder = str(default_downloads_dir())
        self._fallback = localfs.normalize(fallback_folder) or "/"
        self._current = ""
        self._back: list[str] = []
        self._visited: list[str] = []
        self._recent: list[str] = []
        self._page = ""
        self._error: ListError | None = None
        self._error_target = ""            # "Go to …" for a folder that has gone
        self._list_token = 0               # the listing we're waiting for (0: none)
        self._list_quiet = False           # …a refresh: keep the list on screen meanwhile
        self._dirty = False                # changes seen while a listing was under way
        self._slow = False
        self._came_from = ""
        self._anchor = ""
        self._anchor_plain = False                  # the anchor came from a plain click
        self._parked = ""
        self._quiet_filter = False
        self._started = False
        self._free: tuple[int | None, str] = (None, "")
        self._target = ""
        self._connected = False
        self._places: list[PlaceItem] = []
        self._places_token = 0
        self._sel = Selection()
        self.shortcut_hint = ""            # the window's keys for Upload (e.g. "Ctrl+U")
        self._busy_check: Callable[[str], str] | None = None
        self._changes = 0                  # changes (new folder, rename, delete) under way
        self._changing: set[str] = set()   # paths a change is working on
        self._select_after = ""            # pick this row once the list shows it
        # Replaceable, so tests never open a window or a file manager.
        self.opener: Callable[[QUrl], object] = QDesktopServices.openUrl
        self.folder_chooser: Callable[[QWidget, str, str], str] = choose_folder
        self._opening = ""                 # an smb:// address being opened (kio-fuse)
        kiofuse.opener().opened.connect(self._on_address_opened)
        # …nor a dialog: these run name_dialog() and delete_question() and answer.
        self.ask_name: Callable[[NameDialog], str | None] = (
            lambda dialog: dialog.name() if dialog.exec() == QDialog.Accepted else None)
        self.ask_confirm: Callable[[DeleteConfirm], bool] = _run_confirm

        self._model = _LocalModel(self)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(self._on_folder_changed)
        self._watch_target = ""      # the open folder, as watched
        self._watch_parent = ""      # macOS: its parent too (see _watch)
        self._watch_timer = QTimer(self, singleShot=True, interval=_WATCH_MS)
        self._watch_timer.timeout.connect(self._on_watch_timer)
        self._loading_timer = QTimer(self, singleShot=True, interval=_LOADING_DELAY_MS)
        self._loading_timer.timeout.connect(self._on_loading_timer)
        self._slow_timer = QTimer(self, singleShot=True, interval=_SLOW_MS)
        self._slow_timer.timeout.connect(self._on_slow_timer)
        self._retry_timer = QTimer(self, interval=_RETRY_MS)
        self._retry_timer.timeout.connect(self._on_retry_timer)
        self._poll_timer = QTimer(self, interval=_POLL_MS)
        self._poll_timer.timeout.connect(self._on_poll_timer)
        self._filter_timer = QTimer(self, singleShot=True, interval=_FILTER_PAUSE_MS)
        self._filter_timer.timeout.connect(self._apply_filter)

        self._build()
        self._wire()
        self.setAcceptDrops(True)
        self._update_nav()
        self._update_summary()
        self._update_upload()
        self._show_page("loading")
        if folder:
            self.set_folder(folder)

    # ---- construction --------------------------------------------------------
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(S)

        # header: identity and places
        head = QHBoxLayout()
        head.setContentsMargins(XS, 0, 0, 0)
        head.setSpacing(S)
        self._head_icon = QLabel()
        self._head_icon.setFixedSize(18, 18)
        self._title = label("This computer", "strong")
        self._title.setAccessibleName("This computer")
        self.places_button = _PlacesButton()
        self.places_menu = QMenu(self)
        self.places_menu.setToolTipsVisible(True)
        self.places_menu.aboutToShow.connect(self._on_places_menu)
        self.places_button.setMenu(self.places_menu)
        # "21.4 GB free" beside the place it's about ("▣ Downloads ⌄"), in
        # this pane's title row: never next to Upload, where it read as the
        # server's space.
        self.free_label = QLabel()
        self.free_label.setTextFormat(Qt.PlainText)
        set_role(self.free_label, "muted")
        self.free_label.hide()                # until the folder's drive is known
        head.addWidget(self._head_icon, 0, Qt.AlignVCenter)
        head.addWidget(self._title, 0, Qt.AlignVCenter)
        head.addStretch(1)
        head.addWidget(self.free_label, 0, Qt.AlignVCenter)
        head.addWidget(self.places_button, 0, Qt.AlignVCenter)
        head_box = QWidget()
        head_box.setLayout(head)
        head_box.setFixedHeight(max(_FIELD_HEIGHT, self.fontMetrics().height() + 12))
        outer.addWidget(head_box)
        self._head_layout, self._head_box = head, head_box
        self._compact = False
        self._refresh_head_icon()

        # path bar
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(XS)
        self._btn_back = IconButton(_themed("go-previous"), f"Back ({keys.current().back_text})")
        self._btn_back.setAccessibleName("Back")
        self._btn_up = IconButton(_themed("go-up"), f"Up one folder ({keys.current().up_text})")
        self._btn_up.setAccessibleName("Up one folder")
        self._loc = _LocationBar()
        self._filter_box = _Field()
        self._filter_box.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._filter_box.setMinimumWidth(_PANE_FILTER_MIN)
        self._filter_box.setMaximumWidth(_PANE_FILTER_MAX)
        self._filter = _FilterEdit()
        self._filter.setAccessibleName("Search the folder on this computer")
        self._filter_box.body.setContentsMargins(2, 1, XS, 1)
        self._filter_box.body.addWidget(self._filter)
        self._btn_refresh = IconButton(_themed("view-refresh"), "Refresh (F5)")
        self._btn_refresh.setAccessibleName("Refresh")
        self._refresh_slot = QStackedWidget()
        self._refresh_slot.addWidget(self._btn_refresh)
        spin_holder = QWidget()
        sh = QHBoxLayout(spin_holder)
        sh.setContentsMargins(0, 0, 0, 0)
        self._spinner = Spinner(18)
        self._spinner.setToolTip("Refreshing…")
        sh.addWidget(self._spinner, 0, Qt.AlignCenter)
        self._refresh_slot.addWidget(spin_holder)
        self._refresh_slot.setFixedSize(self._btn_refresh.sizeHint())
        bar.addWidget(self._btn_back)
        bar.addWidget(self._btn_up)
        bar.addSpacing(XS)
        bar.addWidget(self._loc, 1)
        bar.addSpacing(XS)
        bar.addWidget(self._filter_box, 0)
        bar.addWidget(self._refresh_slot)
        outer.addLayout(bar)
        self._bar = bar

        # list / states
        self._card = Card(padding=XS, spacing=0)
        self._stack = QStackedWidget()
        self.table = _LocalList(self._model)
        self._state = _StatePage()
        self._stack.addWidget(self.table)
        self._stack.addWidget(self._state)
        self._card.body.addWidget(self._stack)
        outer.addWidget(self._card, 1)
        self._drop_hint = _DropHint(self)

        # action bar
        self.action_bar = _ActionBar()
        outer.addWidget(self.action_bar)

        QWidget.setTabOrder(self.places_button, self._btn_back)
        QWidget.setTabOrder(self._btn_back, self._btn_up)
        QWidget.setTabOrder(self._btn_up, self._loc)
        QWidget.setTabOrder(self._loc, self._filter)
        QWidget.setTabOrder(self._filter, self._btn_refresh)
        QWidget.setTabOrder(self._btn_refresh, self.table)
        QWidget.setTabOrder(self.table, self.action_bar.clear_button)
        QWidget.setTabOrder(self.action_bar.clear_button, self.action_bar.upload_button)

    def _wire(self) -> None:
        t = self.table
        t.row_clicked.connect(self._on_row_clicked)
        t.row_current.connect(self._on_row_current)
        t.row_double_clicked.connect(self._on_row_double_clicked)
        t.open_clicked.connect(self._open_row)
        t.open_key.connect(self._on_enter)
        t.toggle_key.connect(self._toggle_row)
        t.tick_all_key.connect(lambda: self._set_ticked(self._model.visible_entries(), True))
        t.tick_header().tick_all_clicked.connect(self._toggle_all)
        t.drag_requested.connect(self._start_drag)
        t.customContextMenuRequested.connect(self._list_menu)
        t.menu_key.connect(self._menu_key)
        t.rename_key.connect(self.rename_row)
        # Delete from the keys: the ticked items shown here, or the current row.
        t.delete_key.connect(lambda _row, permanently: self.delete_items(permanently))
        t.new_folder_key.connect(self.new_folder)
        self._model.check_toggled.connect(self._on_check_toggled)
        # The empty-folder pages have the empty space's menu too (New folder…).
        self._state.setContextMenuPolicy(Qt.CustomContextMenu)
        self._state.customContextMenuRequested.connect(self._state_menu)

        self._btn_back.clicked.connect(self._go_back)
        self._btn_up.clicked.connect(self._go_up)
        self._btn_refresh.clicked.connect(self.refresh)
        self._loc.navigate.connect(self.set_folder)
        self._loc.typed.connect(self._open_typed)
        self._loc.focus_elsewhere.connect(lambda: self.table.setFocus(Qt.OtherFocusReason))
        self._filter.textChanged.connect(self._on_filter)
        self._filter.leave_down.connect(self._focus_list)
        self._state.action_clicked.connect(self._on_state_action)
        self.action_bar.clear_button.clicked.connect(self.clear_ticks)
        self.action_bar.upload_button.clicked.connect(self._upload_ticked)

        for seq, slot in (("Alt+Left", self._go_back), ("Alt+Up", self._go_up),
                          ("Backspace", self._go_up), ("Ctrl+L", self.edit_location),
                          ("F5", self.refresh), ("Ctrl+R", self.refresh),
                          ("Ctrl+F", self._focus_filter),
                          (keys.current().hidden, self._toggle_hidden),
                          ("Ctrl+Shift+N", self.new_folder)):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(slot)

    # ---- Qt events ----------------------------------------------------------------
    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._started:
            self._started = True
            if not self._current:
                self.set_folder(self._fallback)
            self._refresh_places()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.FontChange and hasattr(self, "_head_box"):
            self._head_box.setFixedHeight(max(_FIELD_HEIGHT, self.fontMetrics().height() + 12))
            self._fit_header()
        if event.type() in (QEvent.PaletteChange, QEvent.StyleChange):
            if hasattr(self, "_state"):
                self._refresh_head_icon()
                if self._page and self._page != "list":
                    self._show_page(self._page)      # its picture is a pixmap: redraw it

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit_header()
        self._fit_path_row()
        self._place_drop_hint()

    def _fit_header(self) -> None:
        """Show a whole free-space figure or put it in the Places description."""
        space = self.free_label
        need = (XS + self._head_icon.width() + self._title.sizeHint().width()
                + space.sizeHint().width() + self.places_button.minimumSizeHint().width()
                + 3 * S + self.fontMetrics().horizontalAdvance("…"))
        space.setVisible(bool(space.text()) and self.width() >= need)
        self.places_button.setAccessibleDescription(space.accessibleName())

    def _fit_path_row(self) -> None:
        """A narrow pane: the search box gives way before the current
        folder's breadcrumb is cut (as on the server side)."""
        fit_filter_to_path(self._loc, self._filter_box, self._loc.crumbs.needed_width(),
                           _PANE_FILTER_MIN, _PANE_FILTER_MAX)

    def _refresh_head_icon(self) -> None:
        self._head_icon.setPixmap(_themed("computer", "computer-laptop", "drive-harddisk")
                                  .pixmap(QSize(18, 18), self.devicePixelRatioF()))

    # ---- the contract -------------------------------------------------------------
    def set_folder(self, path: str) -> None:
        """Open a folder: an absolute path, '~/…', 'file:///…', a path
        relative to the folder open now, or a share's smb:// address (opened
        through kio-fuse first, as Dolphin does)."""
        if kiofuse.is_address(path):
            self._open_address(path)
            return
        if kiofuse.is_stale(path):
            live = kiofuse.translate(path)
            if live == path:            # a share from an earlier login: open it again
                self._open_address(kiofuse.address_of(path))
                return
            path = live
        # A path from here on is a real one, opened exactly as it is.
        self._open_folder(localfs.normalize(path) if path.startswith("/")
                          else localfs.resolve_typed(path, self._current, self._home()))

    def _open_typed(self, text: str) -> None:
        """What was typed in the location box: spaces around it are a slip,
        unless there is a folder named with them."""
        plain = text.strip()
        if kiofuse.is_address(plain) or kiofuse.is_stale(plain):
            self.set_folder(plain)
        else:
            self._open_folder(localfs.resolve_typed(text, self._current, self._home(),
                                                    fsinfo.is_folder))

    def _open_folder(self, target: str) -> None:
        if not target:
            return
        self._loc.cancel_editing()
        self._came_from = ""
        if target == self._current and self._list_token and not self._list_quiet:
            return                      # already on its way
        if target == self._current and self._model.path == target and not self._list_token:
            self._request(quiet=True)   # already open: just bring it up to date
            return
        self._navigate(target, push=True)

    def current_folder(self) -> str:
        return self._current

    def _open_address(self, address: str) -> None:
        self._loc.cancel_editing()
        self._opening = address
        self.message.emit(f"Opening {kiofuse.shown_address(address)}…", "info")
        kiofuse.opener().open(address)

    def _on_address_opened(self, address: str, path: str, problem: str) -> None:
        if address != self._opening:
            return                      # asked for by someone else, or superseded
        self._opening = ""
        if path:
            # Opened a moment ago, so not a stale one, whatever the mount
            # table says: never asked for a second time from here.
            self._open_folder(localfs.normalize(path))
        else:
            self.message.emit(problem, "warning")

    def refresh(self) -> None:
        """List the folder again (F5).  Folder sizes measured in it are
        measured again where they're ticked."""
        if not self._current:
            return
        for e in self._model.entries():
            if e.is_dir:
                self._model.forget_size(e.path)
        if self._model.path == self._current and self._page in ("list", "empty", "hidden-only",
                                                                "nomatch"):
            self._request(quiet=True)
            self._measure_ticked()
        else:
            self._navigate(self._current, push=False)

    def ticked_paths(self) -> list[str]:
        """Everything ticked, in every folder: by folder, then by name; an
        item inside a ticked folder is left out (the folder brings it)."""
        return self._sel.paths()

    def clear_ticks(self) -> None:
        if self._sel.clear():
            self._model.repaint_all()
            self._update_header_tick()
            self._emit_selection()

    def set_upload_target(self, server_folder: str, connected: bool | None = None) -> None:
        """Where Upload sends things: the server folder open on the right.
        "" = nowhere (not connected, or connected=True: no folder open)."""
        self._target = (server_folder or "").strip()
        self._connected = bool(self._target) if connected is None else bool(connected)
        self._update_upload()

    def set_upload_primary(self, on: bool) -> None:
        """Upload as the screen's primary (accent) action, or a plain button
        while another pane's action is the next step."""
        self.action_bar.upload_button.set_primary(on)

    def header_state(self) -> str:
        """Column widths and sort order, to keep in Settings.local_columns."""
        return self.table.column_state()

    def restore_header_state(self, state: str) -> None:
        """Put back what header_state() returned; anything else is ignored."""
        self.table.restore_column_state(state)

    # ---- extras ------------------------------------------------------------------------
    def state(self) -> str:
        """Which page is up: list, loading, empty, hidden-only, nomatch,
        denied, missing, unplugged or error."""
        return self._page

    def show_hidden(self) -> bool:
        return self._model._show_hidden

    def set_compact_header(self, on: bool) -> None:
        """DESIGN.md Round 3's layout: no "This computer" row; the places
        button (naming the current place) starts the path row instead."""
        on = bool(on)
        if on == self._compact:
            return
        self._compact = on
        if on:
            self._head_layout.removeWidget(self.places_button)
            self._bar.insertWidget(0, self.places_button)
            self._head_box.hide()
        else:
            self._bar.removeWidget(self.places_button)
            self._head_layout.addWidget(self.places_button, 0, Qt.AlignVCenter)
            self._head_box.show()

    def is_compact_header(self) -> bool:
        return self._compact

    def set_show_hidden(self, on: bool) -> None:
        on = bool(on)
        if self._model.set_show_hidden(on):
            if not on:
                # Ticks on hidden items would go on without being seen.
                hidden = [e for e in self._model.ticked.values() if e.hidden]
                if hidden:
                    self._set_ticked(hidden, False)
            self._update_header_tick()
            self._show_current()
            self.show_hidden_changed.emit(on)

    def set_recent(self, paths: list[str]) -> None:
        """Recent folders for the places menu (e.g. where downloads went)."""
        self._recent = [p for p in (paths or []) if isinstance(p, str) and p]

    def recent_folders(self) -> list[str]:
        """Folders opened in this pane, most recent first, then set_recent()."""
        out: list[str] = []
        for p in self._visited + self._recent:
            p = localfs.normalize(p)
            if p and p not in out:
                out.append(p)
        return out[:_RECENT]

    def visible_entries(self) -> list[LocalEntry]:
        return self._model.visible_entries()

    def tick(self, name: str, on: bool = True) -> bool:
        """Tick (or untick) an entry of the folder on screen, by name."""
        entry = self._model.find(name)
        if entry is None:
            return False
        self._set_ticked([entry], on)
        return True

    def filter_text(self) -> str:
        return self._filter.text()

    def set_filter_text(self, text: str) -> None:
        self._filter.setText(text)

    def edit_location(self) -> None:
        self._loc.start_editing()

    def free_space(self) -> tuple[int | None, str]:
        """(bytes free, drive name) for the open folder's drive, if known."""
        return self._free

    def mime_for(self, paths: list[str]) -> QMimeData:
        """What dragging these paths out of the list carries: text/uri-list
        with file:// URLs, percent-encoded from each path's real bytes."""
        mime = QMimeData()
        mime.setData(URI_LIST, b"".join(localfs.file_url(p) + b"\r\n" for p in paths))
        return mime

    # ---- navigation ------------------------------------------------------------------
    def _home(self) -> str:
        return os.path.expanduser("~")

    def _navigate(self, path: str, push: bool) -> None:
        if path != self._current:
            if push and self._current:
                self._back.append(self._current)
                del self._back[:-_HISTORY]
            self._set_current(path)
        self._error = None
        self._request(quiet=False)

    def _set_current(self, path: str) -> None:
        if self._current and self._current != path:
            self._sel.forget_order(self._current)
        self._current = path
        self._anchor = ""
        self._error = None
        self._dirty = False
        self._retry_timer.stop()
        self._quiet_filter = True
        try:
            self._filter.clear()
        finally:
            self._quiet_filter = False
        self._filter_timer.stop()
        self._model.set_filter("")
        self._model.set_listing(None, self._sel.folder(path))
        self._loc.set_path(path)
        self._fit_path_row()
        self._update_places_button()
        self._watch(None)
        self._update_nav()
        self._update_header_tick()
        self.folder_changed.emit(path)

    def _request(self, quiet: bool, busy: bool = True) -> None:
        """List the current folder in a worker.  quiet: a refresh, the list
        stays on screen (with a spinner in place of Refresh, if busy)."""
        path = self._current
        self._dirty = False
        self._list_quiet = quiet
        backend = self._backend

        def work():
            try:
                return backend.list_folder(path)
            except ListError as err:
                target = ""
                if err.kind in ("missing", "unplugged"):
                    try:
                        target = backend.nearest_folder(localfs.parent_folder(path) or "/")
                    except Exception:  # noqa: BLE001
                        target = ""
                return err, target

        token_box: list[int] = []
        token = _run(self, work, lambda result: self._on_listed(token_box[0], path, result))
        token_box.append(token)
        self._list_token = token
        if quiet:
            self._set_busy(busy)
        else:
            self._slow = False
            self._loading_timer.start()
            self._slow_timer.start()
            self._show_page("loading")

    def _on_listed(self, token: int, path: str, result) -> None:
        if token != self._list_token or path != self._current:
            return                      # an answer for a folder we've left
        self._list_token = 0
        self._loading_timer.stop()
        self._slow_timer.stop()
        self._set_busy(False)
        if isinstance(result, FolderListing):
            self._show_listing(result)
        elif isinstance(result, tuple) and result and isinstance(result[0], ListError):
            self._show_error(result[0], result[1])
        else:
            err = localfs.classify_error(path, result if isinstance(result, BaseException)
                                         else RuntimeError("unexpected answer"))
            self._show_error(err, "")
        if self._dirty and self._page in ("list", "empty", "hidden-only", "nomatch"):
            self._request(quiet=True)

    def _show_listing(self, listing: FolderListing) -> None:
        path = self._current
        same = self._model.path == path
        ticks = self._sel.folder(path)
        ticks_changed = self._sel.reconcile(path, listing.entries)
        # A subfolder whose date changed has changed inside: its size is stale.
        m = self._model
        restale = []
        for e in listing.entries:
            if e.is_dir and e.path in m.sizes and m.size_mtime.get(e.path) != e.mtime:
                m.forget_size(e.path)
                if e.path in ticks:
                    restale.append(e.path)
        scroll = self.table.verticalScrollBar().value() if same else 0
        keep = self.table.currentIndex()
        keep_entry = m.entry(keep.row()) if keep.isValid() else None
        keep_path = keep_entry.path if keep_entry is not None else ""
        m.set_listing(listing, ticks)
        self._sel.set_order(path, _name_order(listing))
        self._error = None
        self._retry_timer.stop()
        self._free = (listing.free, listing.drive)
        self._update_free()
        self._watch(path, poll=listing.network)
        self._remember(path)
        self._update_places_button()
        self._update_nav()
        self._show_current()
        self._update_header_tick()
        # After a change: the new or renamed item, or the row after what went.
        picked, self._select_after = self._select_after, ""
        focus_path = self._came_from or picked or keep_path
        focus_idx = None
        if focus_path:
            row = m.row_of(focus_path)
            if row >= 0:
                focus_idx = m.index(row, COL_NAME)
                self.table.setCurrentIndex(focus_idx)
                if self._came_from:
                    self.table.scrollTo(focus_idx, QAbstractItemView.PositionAtCenter)
        if scroll and not self._came_from:
            self.table.doItemsLayout()
            self.table.verticalScrollBar().setValue(scroll)
        if picked and focus_idx is not None and not self._came_from:
            self.table.scrollTo(focus_idx, QAbstractItemView.EnsureVisible)
            # Show which row it is (the ring), unless the focus has moved on
            # to another part of the window meanwhile.
            fw = QApplication.focusWidget()
            if fw is None or fw is self.table or self.isAncestorOf(fw):
                self.table.setFocus(Qt.OtherFocusReason)
                self.table._ring = True
                self.table.viewport().update()
        self._came_from = ""
        if restale:
            self._measure(restale)
        if ticks_changed:
            self._emit_selection()

    def _show_error(self, err: ListError, target: str) -> None:
        path = self._current
        if err.kind == "notfolder":
            # A file's path was typed: open the folder it's in, with it picked.
            parent = localfs.parent_folder(path)
            if parent:
                if self._back and self._back[-1] == parent:
                    self._back.pop()        # Back shouldn't lead to where we are
                self._current = ""          # so the parent counts as a change
                self._set_current(parent)
                self._came_from = path
                self._request(quiet=False)
                return
        self._error = err
        self._error_target = target or ""
        self._watch(None)
        if self._model.path == path:
            self._model.set_listing(None, self._sel.folder(path))
        if err.kind == "missing" and self._sel.drop_under(path):
            self._emit_selection()          # it has gone, and its ticks with it
        if err.kind == "unplugged":
            self._retry_timer.start()
        self._free = (None, "")
        self._update_free()
        self._update_nav()
        self._update_header_tick()
        self._show_current()

    def _up_target(self) -> str:
        return localfs.parent_folder(self._current) if self._current else ""

    def _go_up(self) -> None:
        target = self._up_target()
        if not target:
            return
        came = self._current
        self._loc.cancel_editing()
        self._navigate(target, push=True)
        self._came_from = came

    def _go_back(self) -> None:
        if not self._back:
            return
        target = self._back.pop()
        came = self._current
        self._loc.cancel_editing()
        self._navigate(target, push=False)
        self._came_from = came

    def _open_row(self, row: int) -> None:
        entry = self._model.entry(row)
        if entry is not None and entry.is_dir:
            self.set_folder(entry.path)

    def _on_enter(self, row: int) -> None:
        """Enter: a folder opens, a file is ticked (or unticked), as in the
        server list."""
        entry = self._model.entry(row)
        if entry is None:
            return
        if entry.is_dir:
            self.set_folder(entry.path)
        else:
            self._toggle_row(row)

    def _remember(self, path: str) -> None:
        self._visited = [path, *[p for p in self._visited if p != path]][:_RECENT]

    # ---- watching the open folder ------------------------------------------------------
    def _watch(self, path: str | None, poll: bool = False) -> None:
        """Watch the open folder for changes; a network share is looked at
        again every few seconds instead (watching one only sees changes made
        from this computer, and adding the watch can hang on a quiet server)."""
        if poll and path:
            self._poll_timer.start()
            path = None
        else:
            self._poll_timer.stop()
        old = self._watcher.directories()
        want = self._backend.watch_path(path) if path else ""
        try:
            want.encode("utf-8")
        except UnicodeEncodeError:
            want = ""            # Qt can't hold a path that isn't UTF-8: F5 still works
        wanted = [want] if want else []
        parent = ""
        if want and sys.platform == "darwin":
            # macOS's watcher says nothing when the watched folder itself is
            # deleted or moved away; a change in its parent does.
            parent = os.path.dirname(want)
            if parent and parent != want:
                wanted.append(parent)
            else:
                parent = ""
        self._watch_target, self._watch_parent = want, parent
        if old == wanted:
            return
        if old:
            self._watcher.removePaths(old)
        if wanted:
            self._watcher.addPaths(wanted)

    def watched(self) -> list[str]:
        """The open folder, if it is watched (not the parent macOS watches too)."""
        return [p for p in self._watcher.directories() if p != self._watch_parent]

    def _on_folder_changed(self, path: str) -> None:
        if self._watch_parent and path == self._watch_parent and path != self._watch_target \
                and fsinfo.is_folder(self._watch_target):
            return                         # something beside the open folder changed
        if not self._watch_timer.isActive():
            self._watch_timer.start()      # at most once per _WATCH_MS, never starved

    def _on_watch_timer(self) -> None:
        if not self._current:
            return
        if self._list_token:
            self._dirty = True
            return
        if self._model.path == self._current:
            self._request(quiet=True)
        elif self._page in ("missing", "unplugged", "denied", "error"):
            self._request(quiet=True)

    def _on_poll_timer(self) -> None:
        if (self.isVisible() and not self._list_token and self._model.path == self._current
                and self._page in ("list", "empty", "hidden-only", "nomatch")):
            self._request(quiet=True, busy=False)

    def is_polling(self) -> bool:
        """True while the open folder is a network share looked at every few seconds."""
        return self._poll_timer.isActive()

    def _on_retry_timer(self) -> None:
        if self._page != "unplugged":
            self._retry_timer.stop()
            return
        if not self._list_token:
            self._request(quiet=True, busy=False)     # looking again quietly, every few seconds

    def _on_loading_timer(self) -> None:
        if self._list_token and not self._list_quiet:
            self._show_page("loading")

    def _on_slow_timer(self) -> None:
        if self._list_token and not self._list_quiet:
            self._slow = True
            self._show_page("loading")

    # ---- ticking ------------------------------------------------------------------------
    def _set_ticked(self, entries: list[LocalEntry], on: bool) -> None:
        if not entries or not self._sel.set(self._current, entries, on):
            return
        if len(entries) > 8:
            self._model.repaint_all()
        else:
            for e in entries:
                self._model.repaint_path(e.path)
        if on:
            m = self._model
            unknown = [e.path for e in entries
                       if e.is_dir and e.path not in m.sizes and e.path not in m.measuring]
            if unknown:
                self._measure(unknown)
        self._update_header_tick()
        self._emit_selection()

    def _measure(self, paths: list[str]) -> None:
        m = self._model
        m.set_measuring(paths, True)
        backend = self._backend
        wanted = set(paths)
        mtimes = {e.path: e.mtime for e in m.entries() if e.path in wanted}
        for path in paths:
            mtime = mtimes.get(path, 0.0)
            _SIZES.submit(self, lambda p=path: backend.folder_size(p),
                          lambda result, p=path, t=mtime: self._on_sized(p, t, result))

    def _measure_ticked(self) -> None:
        m = self._model
        unknown = [e.path for e in self._sel.raw()
                   if e.is_dir and e.path not in m.sizes and e.path not in m.measuring]
        if unknown:
            self._measure(unknown)

    def _on_sized(self, path: str, mtime: float, result) -> None:
        if isinstance(result, tuple) and len(result) == 2:
            total, complete = result
            self._model.set_size(path, int(total), bool(complete), mtime)
        else:
            self._model.set_measuring([path], False)
        if self._sel.is_ticked(path):
            self._update_summary()

    def _emit_selection(self) -> None:
        self._model.set_inner(self._sel.inner())
        entries = self._sel.entries()
        self._update_summary(entries)
        self._update_upload(entries)
        self.selection_changed.emit([e.path for e in entries])

    def _update_header_tick(self) -> None:
        visible = self._model.visible_entries()
        ticked = self._model.ticked
        n = sum(1 for e in visible if e.path in ticked)
        state = (Qt.Unchecked if n == 0 else
                 Qt.Checked if n == len(visible) else Qt.PartiallyChecked)
        self.table.tick_header().set_tick_state(state, bool(visible))

    def _toggle_all(self) -> None:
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
        entry = self._model.entry(self._model.row_of(path))
        if entry is not None:
            self._set_ticked([entry], on)

    def _toggle_hidden(self) -> None:
        self.set_show_hidden(not self.show_hidden())

    # ---- the action bar --------------------------------------------------------------------
    def _ticked_entries(self) -> list[LocalEntry]:
        return self._sel.entries()

    def _update_summary(self, entries: list[LocalEntry] | None = None) -> None:
        if entries is None:
            entries = self._ticked_entries()
        if not entries:
            self.action_bar.set_summary(NOTHING_TICKED, False, NOTHING_TICKED)
            return
        text, _total, _partial = summarize(entries, self._model.sizes,
                                           single_folder=not self._sel.spans_folders())
        names = [shown_name(e.name) for e in entries[:12]]
        if len(entries) > 12:
            names.append(f"and {len(entries) - 12} more")
        self.action_bar.set_summary(text, True, text + "\n\n" + "\n".join(names))

    def _update_free(self) -> None:
        free, drive = self._free
        lab = self.free_label
        if free is None:
            lab.setText("")
            lab.setToolTip("")
            lab.setAccessibleName("")
            self._fit_header()
            return
        text = f"{friendly_size(free)} free"
        where = "this computer's drive" if drive in ("", "This computer") else shown_name(drive)
        tip = f"Space left on {where}"
        lab.setText(text)
        lab.setToolTip(plain_tooltip(tip))
        lab.setAccessibleName(f"{text} on {where}")
        self._fit_header()

    def _update_upload(self, entries: list[LocalEntry] | None = None) -> None:
        b = self.action_bar.upload_button
        if entries is None:
            entries = self._ticked_entries()
        target = self._target
        if not target:
            reason = ("Open a folder on the server to upload into" if self._connected
                      else "Connect to the server to upload")
            tip = reason
        elif not entries:
            reason = "nothing ticked"
            tip = (f"Tick the files or folders you want to upload. "
                   f"They'll go to {target} on the server.")
        else:
            reason = ""
            n = len(entries)
            what = (("this folder" if entries[0].is_dir else "this file") if n == 1
                    else f"these {n} items")
            tip = f"Upload {what} to {target} on the server"
        b.setEnabled(not reason)
        self.action_bar.upload_path = shown_name(target) if target else ""
        self.action_bar._relayout()
        shown = f"{tip} ({self.shortcut_hint})" if self.shortcut_hint and not reason else tip
        b.setToolTip(plain_tooltip(shown_name(shown)))
        b.setAccessibleDescription(shown_name(tip))

    def _upload_ticked(self) -> None:
        paths = self.ticked_paths()
        if paths and self._target:
            self.upload_requested.emit(paths)

    # ---- filter ------------------------------------------------------------------------------
    def _on_filter(self, text: str) -> None:
        if self._quiet_filter:
            return
        if self._model.total() > _HUGE and text:
            self._filter_timer.start()       # a huge folder: filter once typing pauses
            return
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
        if self._page == "list":
            self.table.setFocus(Qt.TabFocusReason)
            if not self.table.currentIndex().isValid() and self._model.rowCount():
                self.table.setCurrentIndex(self._model.index(0, COL_NAME))

    # ---- pages -------------------------------------------------------------------------------
    def _show_current(self) -> None:
        if self._list_token and not self._list_quiet:
            self._show_page("loading")
        elif self._error is not None:
            self._show_page({"denied": "denied", "missing": "missing",
                             "unplugged": "unplugged"}.get(self._error.kind, "error"))
        elif self._model.path != self._current:
            self._show_page("loading")
        elif self._model.total() == 0:
            self._show_page("empty")
        elif self._model.shown_total() == 0:
            self._show_page("hidden-only")
        elif self._model.rowCount() == 0:
            self._show_page("nomatch")
        else:
            self._show_page("list")

    def _show_page(self, page: str) -> None:
        self._page = page
        if page == "list":
            self._stack.setCurrentWidget(self.table)
            self._unpark_focus()
            return
        self._park_focus()
        st = self._state
        err = self._error
        if page == "loading":
            if self._loading_timer.isActive():
                st.set_content(None, "")                 # a moment: no flash of "Opening…"
            elif self._slow:
                st.set_content(None, "Still opening this folder…",
                               "The drive or network share is slow to answer.",
                               "Go back" if self._back else None, busy=True)
            else:
                st.set_content(None, "Opening folder…", busy=True)
        elif page == "empty":
            st.set_content(_themed("folder-open", "folder"), "This folder is empty",
                           "Files you download here will show up in this list.",
                           "Go up a folder" if self._up_target() else None)
        elif page == "hidden-only":
            n = self._model.total()
            st.set_content(_themed("view-hidden", "folder-open", "folder"),
                           "Only hidden files here",
                           f"This folder has {n} hidden item{'s' if n != 1 else ''}.",
                           "Show hidden files")
        elif page == "nomatch":
            st.set_content(_themed("edit-find", "search"),
                           f"Nothing here matches “{self._filter.text().strip()}”",
                           "Try a different word, or clear the search.", "Clear search")
        elif page == "denied" and err is not None:
            st.set_content(_themed("folder-locked", "dialog-warning"), err.title, err.message,
                           "Go back" if self._back else ("Go up" if self._up_target() else None))
        elif page == "missing" and err is not None:
            target = self._error_target
            st.set_content(_themed("folder-open", "dialog-warning"), err.title, err.message,
                           f"Go to {_short(shown_name(_base(target)))}" if target else None)
        elif page == "unplugged" and err is not None:
            st.set_content(_themed("drive-removable-media-usb", "drive-removable-media",
                                   "drive-harddisk"),
                           shown_name(err.title), err.message,
                           f"Go to {_short(shown_name(_base(self._fallback)))}")
        elif err is not None:
            st.set_content(_themed("dialog-warning"), err.title, err.message, "Try again")
        else:
            st.set_content(None, "")
        self._stack.setCurrentWidget(st)

    def _park_focus(self) -> None:
        if self.table.hasFocus():
            self._parked = "ring" if self.table._ring else "mouse"
            self._stack.setFocus(Qt.OtherFocusReason)

    def _unpark_focus(self) -> None:
        parked, self._parked = self._parked, ""
        if parked and self._stack.hasFocus():
            self.table.setFocus(Qt.TabFocusReason if parked == "ring" else Qt.OtherFocusReason)

    def _on_state_action(self) -> None:
        page = self._page
        if page == "empty":
            self._go_up()
        elif page == "nomatch":
            self._filter.clear()
            self._focus_list()
        elif page == "hidden-only":
            self.set_show_hidden(True)
        elif page == "loading" and self._slow:
            self._list_token = 0           # forget the folder that won't answer
            self._go_back()
        elif page == "denied":
            if self._back:
                self._go_back()
            else:
                self._go_up()
        elif page == "missing" and self._error_target:
            self.set_folder(self._error_target)
        elif page == "unplugged":
            self.set_folder(self._fallback)
        elif page == "error":
            self._navigate(self._current, push=False)

    def _set_busy(self, busy: bool) -> None:
        working = self._changes > 0          # a folder being deleted can take a while
        self._spinner.setToolTip("Working…" if working else "Refreshing…")
        self._refresh_slot.setCurrentIndex(1 if busy or working else 0)

    def _update_nav(self) -> None:
        self._btn_back.setEnabled(bool(self._back))
        target = self._up_target()
        self._btn_up.setEnabled(bool(target))
        self._btn_refresh.setEnabled(bool(self._current))
        if target:
            self._btn_up.setToolTip(plain_tooltip(
                f"Up to “{shown_name(_base(target))}” ({keys.current().up_text})"))
        else:
            self._btn_up.setToolTip(f"Up one folder ({keys.current().up_text})")

    # ---- changing files: new folder, rename, delete ------------------------------------------
    def set_busy_check(self, fn: Callable[[str], str] | None) -> None:
        """fn(path) -> why `path` (or something inside it) can't be renamed or
        deleted now - it is part of an unfinished transfer - or "" if it can.
        Rename and delete refuse such items and say why (message, "warning")."""
        self._busy_check = fn

    def _busy_reason(self, entries: list[LocalEntry]) -> str:
        fn = self._busy_check
        if fn is None:
            return ""
        for e in entries:
            reason = fn(e.path)
            if reason:
                return str(reason)
        return ""

    def can_change(self) -> bool:
        """Is a folder open and listed, so things can be made, renamed and
        deleted in it?"""
        return (bool(self._current) and self._model.path == self._current
                and self._page in ("list", "empty", "hidden-only", "nomatch"))

    def _names_here(self) -> localfs.NameSet:
        return localfs.NameSet((e.name for e in self._model.entries()), self._model.fstype)

    def name_dialog(self, kind: str, entry: LocalEntry | None = None) -> NameDialog:
        """The dialog asking for a new folder's name (kind "new") or a new
        name for `entry` (kind "rename"), checking it against this folder's
        names as it is typed (built, not shown)."""
        names = self._names_here()
        where = f"In {shown(self._current, 72)}"
        if kind == "rename" and entry is not None:
            current = entry.name

            def check_rename(text: str) -> str | None:
                if text == current:
                    return None             # unchanged: nothing to do, nothing to say
                return localfs.name_problem(text, names, current=current)
            return NameDialog(
                title="Rename", heading=f"Rename “{shown(current)}”", where=where,
                name=shown_name(current), ok_text="Rename", check=check_rename,
                select=stem_length(current, entry.is_dir),
                icon_names=("edit-rename", "document-edit", "folder"),
                field_name=f"New name for {shown(current)}", parent=self.window())
        return NameDialog(
            title="New folder", heading="Name the new folder", where=where,
            name=localfs.free_name("New folder", names), ok_text="Create",
            check=lambda text: localfs.name_problem(text, names),
            icon_names=("folder-new", "folder"), field_name="Name of the new folder",
            parent=self.window())

    def delete_question(self, entries: list[LocalEntry], why: str) -> DeleteConfirm:
        """"Delete permanently?" for `entries` (built, not shown).  why:
        "no-trash" (they couldn't go to the trash) or "permanent" (Shift+Delete)."""
        return delete_confirm(entries, why, parent=self.window())

    def _ask_name(self, dialog: NameDialog) -> str | None:
        try:
            return self.ask_name(dialog)
        finally:
            let_go(dialog)

    def _confirm(self, entries: list[LocalEntry], why: str) -> bool:
        box = self.delete_question(entries, why)
        try:
            return bool(self.ask_confirm(box))
        finally:
            let_go(box)

    def _change(self, paths: list[str], work: Callable[[], object],
                done: Callable[[object], None]) -> None:
        """work() off the GUI thread (a network share can stop answering, a
        big folder takes a while to delete), then done(result) here."""
        self._changes += 1
        self._changing.update(paths)
        self._set_busy(bool(self._list_token and self._list_quiet))

        def finish(result) -> None:
            self._changes -= 1
            self._changing.difference_update(paths)
            self._set_busy(bool(self._list_token and self._list_quiet))
            done(result)
        _run(self, work, finish)

    def is_changing(self) -> bool:
        """True while a new folder, rename or delete is still under way."""
        return self._changes > 0

    def _after_change(self, folder: str, select: str = "", reveal: str = "") -> None:
        """A change in `folder` is done: list it again now, rather than
        waiting for the watcher, and pick `select` once it shows."""
        if folder != self._current:
            return                          # we've moved on; that folder lists afresh anyway
        if reveal:
            self._reveal(reveal)
        if select:
            self._select_after = select
        if self._list_token and not self._list_quiet:
            self._dirty = True              # it's being opened: list again after
        else:
            self._request(quiet=True)

    def _reveal(self, name: str) -> None:
        """`name` was just made or renamed here: make sure it can be seen
        (a search that leaves it out is cleared; a hidden name is explained)."""
        if name.startswith(".") and not self.show_hidden():
            self.message.emit(f"“{shown(name)}” is hidden, because its name starts with a dot. "
                              f"Show hidden files ({keys.current().hidden_text}) to see it.", "info")
            return
        low = name.lower()
        words = self._filter.text().lower().split()
        if words and not all(w in low for w in words):
            self._filter.clear()

    def _report(self, what: str, result) -> None:
        reason = (localfs.describe_change_error(result) if isinstance(result, BaseException)
                  else "Something went wrong.")
        self.message.emit(f"{what}: {reason}", "warning")

    # -- new folder ----------------------------------------------------------------
    def new_folder(self) -> None:
        """Ask for a name and make that folder in the folder open here; it
        is picked (not ticked) once the list shows it (Ctrl+Shift+N)."""
        if not self.can_change():
            return
        folder = self._current
        name = self._ask_name(self.name_dialog("new"))
        if not name or folder != self._current:
            return
        backend = self._backend

        def done(result) -> None:
            if isinstance(result, str):
                self._after_change(folder, select=result, reveal=name)
            else:
                self._report(f"Couldn't make the folder “{shown(name)}”", result)
                self._after_change(folder)
        self._change([], lambda: backend.make_folder(folder, name), done)

    # -- rename --------------------------------------------------------------------
    def rename_row(self, row: int = -1) -> None:
        """Ask for a new name for a row (-1: the current row) and rename it
        (F2).  A ticked item stays ticked; it is picked afterwards."""
        if row < 0:
            cur = self.table.currentIndex()
            row = cur.row() if cur.isValid() else -1
        entry = self._model.entry(row)
        if entry is not None:
            self._rename_entry(entry)

    def _rename_entry(self, entry: LocalEntry) -> None:
        if not self.can_change() or entry.path in self._changing:
            return
        reason = self._busy_reason([entry])
        if reason:
            self.message.emit(reason, "warning")
            return
        folder = self._current
        new = self._ask_name(self.name_dialog("rename", entry))
        if not new or new == entry.name or folder != self._current:
            return
        reason = self._busy_reason([entry])      # a transfer may have started meanwhile
        if reason:
            self.message.emit(reason, "warning")
            return
        was_ticked = self._sel.is_ticked(entry.path)
        backend = self._backend

        def done(result) -> None:
            if isinstance(result, str):
                self._renamed(entry, result, was_ticked)
                self._after_change(folder, select=result, reveal=os.path.basename(result))
            else:
                self._report(f"Couldn't rename “{shown(entry.name)}”", result)
                self._after_change(folder)
        self._change([entry.path], lambda: backend.rename(folder, entry.name, new), done)

    def _renamed(self, entry: LocalEntry, new: str, was_ticked: bool) -> None:
        """`entry` is now at `new`: its tick, measured size and the folders
        remembered for Back follow it."""
        old = entry.path
        changed = self._sel.move(old, new)
        name = os.path.basename(new)
        moved = replace(entry, name=name, path=new)
        folder = localfs.parent_folder(new)
        if was_ticked:
            if name.startswith(".") and not self.show_hidden():
                # Hidden now: a tick that can't be seen would still be uploaded.
                changed = self._sel.set(folder, [moved], False) or changed
            elif not self._sel.is_ticked(new):  # a listing meanwhile dropped the old tick
                changed = self._sel.set(folder, [moved], True) or changed
        self._model.move_size(old, new)
        self._back = [_moved_path(p, old, new) for p in self._back]
        self._visited = [_moved_path(p, old, new) for p in self._visited]
        if changed:
            self._model.repaint_all()
            self._update_header_tick()
            self._emit_selection()

    # -- delete --------------------------------------------------------------------
    def delete_items(self, permanently: bool = False, row: int = -1) -> None:
        """Delete: move to the trash (no question: it can be undone; anything
        that can't go there is deleted for good only after asking).
        permanently (Shift+Delete): delete for good, after asking.  row=-1
        (the keys): the ticked items shown here, or the current row; a row
        (its menu): that row, or every ticked item shown here if it is ticked."""
        self._delete_entries(self._delete_targets(row), permanently)

    def _delete_targets(self, row: int) -> list[LocalEntry]:
        m = self._model
        ticked = [e for e in m.visible_entries() if e.path in m.ticked] if m.ticked else []
        if row < 0:
            if ticked:
                return ticked
            cur = self.table.currentIndex()
            entry = m.entry(cur.row()) if cur.isValid() else None
            return [entry] if entry is not None else []
        entry = m.entry(row)
        if entry is None:
            return []
        return (ticked or [entry]) if entry.path in m.ticked else [entry]

    def _row_after(self, gone: list[LocalEntry]) -> tuple[str, str]:
        """(the current row's path, the row to pick if it goes: the next one
        that stays, else the one before)."""
        cur = self.table.currentIndex()
        entry = self._model.entry(cur.row()) if cur.isValid() else None
        if entry is None:
            return "", ""
        paths = {e.path for e in gone}
        if entry.path not in paths:
            return entry.path, ""
        vis = self._model.visible_entries()
        i = cur.row()
        nxt = next((e.path for e in vis[i:] if e.path not in paths), "")
        if not nxt:
            nxt = next((e.path for e in reversed(vis[:i]) if e.path not in paths), "")
        return entry.path, nxt

    def _delete_entries(self, targets: list[LocalEntry], permanently: bool) -> None:
        targets = [e for e in targets if e.path not in self._changing]
        if not targets or not self.can_change():
            return
        reason = self._busy_reason(targets)
        if reason:
            self.message.emit(reason, "warning")
            return
        folder = self._current
        current, after = self._row_after(targets)
        if permanently:
            if not self._confirm(targets, "permanent") or folder != self._current:
                return
            reason = self._busy_reason(targets)
            if reason:
                self.message.emit(reason, "warning")
                return
            self._delete_for_good(folder, targets, [], [], (current, after))
            return
        backend = self._backend

        def work() -> list:
            out = []
            for e in targets:
                try:
                    out.append((e, backend.move_to_trash(e.path), ""))
                except Exception as exc:  # noqa: BLE001 - said in plain words
                    out.append((e, "error", localfs.describe_change_error(exc)))
            return out

        def done(result) -> None:
            if not isinstance(result, list):
                self._report("Couldn't move to the trash", result)
                self._after_change(folder)
                return
            trashed = [e for e, what, _ in result if what == "trashed"]
            gone = [e for e, what, _ in result if what == "gone"]
            cant = [e for e, what, _ in result if what == "no-trash"]
            failed = [(e, why) for e, what, why in result if what == "error"]
            self._forget(trashed + gone)
            if cant and folder == self._current and self._confirm(cant, "no-trash"):
                self._delete_for_good(folder, cant, trashed, failed, (current, after))
                return
            self._say_done(trashed, [], failed)
            removed = {e.path for e in trashed + gone}
            self._after_change(folder, select=after if current in removed else "")
        self._change([e.path for e in targets], work, done)

    def _delete_for_good(self, folder: str, targets: list[LocalEntry], trashed: list[LocalEntry],
                         failed: list[tuple[LocalEntry, str]], pick: tuple[str, str]) -> None:
        backend = self._backend

        def work() -> list:
            out = []
            for e in targets:
                try:
                    backend.delete(e.path)
                    out.append((e, ""))
                except Exception as exc:  # noqa: BLE001 - said in plain words
                    out.append((e, localfs.describe_change_error(exc)))
            return out

        def done(result) -> None:
            if not isinstance(result, list):
                self._report("Couldn't delete", result)
                self._after_change(folder)
                return
            deleted = [e for e, why in result if not why]
            self._forget(deleted)
            self._say_done(trashed, deleted, failed + [(e, why) for e, why in result if why])
            current, after = pick
            removed = {e.path for e in trashed + deleted}
            self._after_change(folder, select=after if current in removed else "")
        self._change([e.path for e in targets], work, done)

    def _forget(self, entries: list[LocalEntry]) -> None:
        """These have gone: their ticks (and ticks inside them) and sizes too."""
        changed = False
        for e in entries:
            changed = self._sel.drop_under(e.path) or changed
            self._model.forget_size(e.path)
        if changed:
            self._model.repaint_all()
            self._update_header_tick()
            self._emit_selection()

    def _say_done(self, trashed: list[LocalEntry], deleted: list[LocalEntry],
                  failed: list[tuple[LocalEntry, str]]) -> None:
        """One notice for what a delete did: "Moved 3 items to the trash"."""
        parts = []
        if trashed and deleted:
            parts.append(f"Moved {_items(len(trashed))} to the trash and deleted "
                         f"{_items(len(deleted))} permanently")
        elif trashed:
            parts.append(f"Moved “{shown(trashed[0].name)}” to the trash" if len(trashed) == 1
                         else f"Moved {len(trashed)} items to the trash")
        elif deleted:
            parts.append(f"Deleted “{shown(deleted[0].name)}” permanently" if len(deleted) == 1
                         else f"Deleted {len(deleted)} items permanently")
        if failed:
            e, why = failed[0]
            parts.append(f"Couldn't delete “{shown(e.name)}”: {why}" if len(failed) == 1
                         else f"Couldn't delete {len(failed)} items: {why}")
        if parts:
            self.message.emit(". ".join(parts), "warning" if failed else "info")

    # ---- menus -------------------------------------------------------------------------------
    def _targets_for(self, row: int) -> tuple[LocalEntry | None, list[LocalEntry]]:
        entry = self._model.entry(row)
        if entry is None:
            return None, []
        if entry.path in self._model.ticked:
            return entry, self._ticked_entries() or [entry]
        return entry, [entry]

    def menu_for_row(self, row: int) -> QMenu | None:
        """The right-click menu for a row (built, not shown), in the server
        list's order: Open (a folder; the default, in bold), Upload ·
        New folder…, Rename…, Move to trash · Measure size (folders), Copy
        path · Show hidden files."""
        entry, targets = self._targets_for(row)
        if entry is None:
            return None
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        n = len(targets)
        if entry.is_dir:
            op = menu.addAction(_themed("folder-open", "document-open-folder"), "Open")
            op.triggered.connect(lambda: self.set_folder(entry.path))
            menu.setDefaultAction(op)
        up = menu.addAction(_upload_icon(), "Upload" if n == 1 else f"Upload {n} items")
        if self._target:
            up.setToolTip(plain_tooltip(f"Upload to {self._target} on the server"))
            paths = [e.path for e in targets]
            up.triggered.connect(lambda: self.upload_requested.emit(list(paths)))
        else:
            up.setEnabled(False)
            up.setToolTip("Open a folder on the server to upload into" if self._connected
                          else "Connect to the server to upload")
        menu.addSeparator()
        self._add_new_folder_action(menu)
        rn = menu.addAction(_themed("edit-rename", "document-edit"), "Rename…")
        rn.setShortcut(QKeySequence("F2"))
        rn.setShortcutContext(Qt.WidgetShortcut)
        rn.setEnabled(self.can_change())
        rn.triggered.connect(lambda: self._rename_entry(entry))
        gone = self._delete_targets(row)
        tr = menu.addAction(_themed("user-trash", "edit-delete"),
                            "Move to trash" if len(gone) == 1 else f"Move {len(gone)} items to trash")
        keys.set_delete_shortcut(tr, QKeySequence(QKeySequence.Delete))
        tr.setShortcutContext(Qt.WidgetShortcut)
        tr.setToolTip("It can be taken back out of the trash "
                      f"({keys.current().delete_now_text} deletes for good)")
        tr.setEnabled(self.can_change())
        tr.triggered.connect(lambda: self._delete_entries(gone, False))
        menu.addSeparator()
        folders = [e.path for e in targets if e.is_dir]
        if folders:
            ms = menu.addAction(_themed("measure", "view-statistics"),
                                "Measure size" if len(folders) == 1 else "Measure sizes")
            ms.triggered.connect(lambda: self._measure(folders))
        cp = menu.addAction(_themed("edit-copy"), "Copy path" if n == 1 else "Copy paths")
        cp.triggered.connect(lambda: QGuiApplication.clipboard().setText(
            "\n".join(e.path for e in targets)))
        menu.addSeparator()
        self._add_hidden_action(menu)
        return menu

    def menu_for_empty(self) -> QMenu:
        """The right-click menu for the empty part of the list (and an empty
        folder's page): New folder… · Show hidden files · Refresh, Open in
        the file manager."""
        menu = QMenu(self)
        self._add_new_folder_action(menu)
        menu.addSeparator()
        self._add_hidden_action(menu)
        menu.addSeparator()
        rf = menu.addAction(_themed("view-refresh"), "Refresh")
        rf.setShortcut(QKeySequence("F5"))
        rf.triggered.connect(self.refresh)
        fm = menu.addAction(_themed("system-file-manager", "folder-open"),
                            "Open in the file manager")
        fm.setEnabled(bool(self._current) and self._page != "missing")
        fm.triggered.connect(lambda: self.opener(QUrl.fromEncoded(localfs.file_url(self._current))))
        return menu

    def _add_new_folder_action(self, menu: QMenu) -> None:
        act = menu.addAction(_themed("folder-new", "folder"), "New folder…")
        act.setShortcut(QKeySequence("Ctrl+Shift+N"))
        act.setShortcutContext(Qt.WidgetShortcut)
        act.setEnabled(self.can_change())
        act.triggered.connect(self.new_folder)

    def _state_menu(self, pos) -> None:
        if self._page in ("empty", "hidden-only", "nomatch"):
            menu = self.menu_for_empty()
            menu.exec(self._state.mapToGlobal(pos))
            let_go(menu)

    def _add_hidden_action(self, menu: QMenu) -> None:
        act = menu.addAction("Show hidden files")
        act.setCheckable(True)
        act.setChecked(self.show_hidden())
        act.setShortcut(QKeySequence(keys.current().hidden))
        act.triggered.connect(self.set_show_hidden)

    def _list_menu(self, pos) -> None:
        idx = self.table.indexAt(pos)
        menu = self.menu_for_row(idx.row()) if idx.isValid() else self.menu_for_empty()
        if menu is not None:
            menu.exec(self.table.viewport().mapToGlobal(pos))
            let_go(menu)

    def _menu_key(self, row: int) -> None:
        rect = self.table.visualRect(self._model.index(row, COL_NAME)) if row >= 0 else QRect()
        pos = rect.center() if rect.isValid() else QPoint(L, L)
        self._list_menu(pos)

    # ---- places ------------------------------------------------------------------------------
    def _refresh_places(self) -> None:
        recent = self.recent_folders()
        backend = self._backend
        token_box: list[int] = []
        token = _run(self, lambda: backend.places(recent),
                     lambda result: self._on_places(token_box[0], result))
        token_box.append(token)
        self._places_token = token

    def _on_places(self, token: int, result) -> None:
        if token != self._places_token or not isinstance(result, list):
            return
        self._places = result
        self._update_places_button()
        if self.places_menu.isVisible():
            self._fill_places_menu()

    def places(self) -> list[PlaceItem]:
        return list(self._places)

    def current_place(self) -> PlaceItem | None:
        """The place the open folder is in: the deepest of Downloads, the
        home folder, Desktop, Documents and the drives that holds it."""
        best = None
        for place in self._places:
            if place.kind == "recent" or not localfs.is_under(self._current, place.path):
                continue
            if best is None or len(place.path) > len(best.path):
                best = place
        return best

    def _update_places_button(self) -> None:
        place = self.current_place() if self._current else None
        if place is None:
            self.places_button.set_place(None, "")
        else:
            self.places_button.set_place(_place_icon(place), shown_name(place.label))

    def _on_places_menu(self) -> None:
        self._fill_places_menu()
        self._refresh_places()        # free space drifts; the menu updates if it changes

    def _fill_places_menu(self) -> None:
        menu = self.places_menu
        menu.clear()
        fm = QFontMetrics(menu.font())
        groups = (("", [p for p in self._places if p.kind not in ("recent", "drive")]),
                  ("Recent folders", [p for p in self._places if p.kind == "recent"]),
                  ("Drives", [p for p in self._places if p.kind == "drive"]))
        for title, items in groups:
            if not items:
                continue
            if title:
                menu.addSection(title)
            for place in items:
                text = shown_name(place.label)
                if place.kind == "recent":
                    text = fm.elidedText(text, Qt.ElideMiddle, 340)
                text = _no_mnemonic(text)
                if place.kind == "drive" and fsinfo.free_known(place.free):
                    text += f"\t{friendly_size(place.free)} free"
                act = menu.addAction(_place_icon(place), text)
                tip = shown_name(place.path)
                if place.path == "/":
                    tip = "The top of this computer's main drive (/)"
                act.setToolTip(plain_tooltip(tip))
                act.setData(place.path)
                act.triggered.connect(lambda _=False, p=place.path: self.set_folder(p))
        if menu.actions():
            menu.addSeparator()
        other = menu.addAction(_themed("folder-open", "document-open-folder", "folder"),
                               "Choose another folder…")
        other.setToolTip("Pick any folder on this computer or a drive")
        other.triggered.connect(lambda: QTimer.singleShot(0, self._choose_other))

    def _choose_other(self) -> None:
        start = self._current or self._fallback
        if fsinfo.not_answering(start):
            start = self._home()            # the folder dialog would wait for it
        chosen = self.folder_chooser(self.window(), "Choose a folder", start)
        if chosen:
            self.set_folder(chosen)

    # ---- drag and drop -----------------------------------------------------------------------
    def _drag_paths(self, row: int) -> list[str]:
        entry = self._model.entry(row)
        if entry is None:
            return []
        if entry.path in self._model.ticked:
            return self.ticked_paths() or [entry.path]
        return [entry.path]

    def _start_drag(self, row: int) -> None:
        paths = self._drag_paths(row)
        entry = self._model.entry(row)
        if not paths or entry is None:
            return
        drag = QDrag(self.table)
        drag.setMimeData(self.mime_for(paths))
        drag.setPixmap(self._drag_pixmap(entry, len(paths)))
        drag.exec(Qt.CopyAction, Qt.CopyAction)

    def _drag_pixmap(self, entry: LocalEntry, n: int) -> QPixmap:
        dpr = self.devicePixelRatioF()
        pm = QPixmap(QSize(48, 40) * dpr)
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        _entry_icon(entry).paint(p, QRect(4, 4, 32, 32))
        if n > 1:
            c = colors(self.palette())
            f = font("caption")
            f.setWeight(QFont.DemiBold)
            p.setFont(f)
            text = str(n) if n < 1000 else "999+"
            w = max(18, QFontMetrics(f).horizontalAdvance(text) + 8)
            r = QRectF(48 - w, 22, w, 18)
            p.setPen(Qt.NoPen)
            p.setBrush(c.primary)
            p.drawRoundedRect(r, 9, 9)
            p.setPen(c.accent_text)
            p.drawText(r, Qt.AlignCenter, text)
        p.end()
        return pm

    def _accepts(self, event) -> bool:
        mime = event.mimeData()
        return (mime is not None and mime.hasFormat(REMOTE_ENTRIES_MIME)
                and bool(self._current) and self._page not in ("missing", "unplugged", "denied",
                                                               "error"))

    def _place_drop_hint(self) -> None:
        if hasattr(self, "_card") and self._drop_hint.isVisible():
            self._drop_hint.show_text(self._drop_hint.text(), self._card.geometry())

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self._accepts(event):
            event.setDropAction(Qt.CopyAction)
            event.accept()
            # The same pill as the server side's "Upload to …", with the real path.
            self._drop_hint.show_text(f"Download to {shown_name(self._current)}",
                                      self._card.geometry())
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if self._accepts(event):
            event.setDropAction(Qt.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._drop_hint.hide()
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        self._drop_hint.hide()
        if not self._accepts(event):
            event.ignore()
            return
        event.setDropAction(Qt.CopyAction)
        event.accept()
        self.download_dropped.emit(bytes(event.mimeData().data(REMOTE_ENTRIES_MIME)))

    def drop_hint_visible(self) -> bool:
        return self._drop_hint.isVisible()

    def drop_hint(self) -> str:
        """The "Download to …" hint shown while server items are dragged over
        ("" if none)."""
        return self._drop_hint.text() if self._drop_hint.isVisible() else ""
