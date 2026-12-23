"""Main window: the header, "This computer" beside the server, and the transfers.

    ┌ header: FTPtus · user on sftp.example.com     (● Connected)  [⚙] [☰] ┐
    ├ This computer (LocalPane)        │ Server (BrowserPanel)             ┤
    │  … its list …                    │  … folder tree and list …         │
    │  2 items · 1.2 GB  726 GB free [Upload] │ 3 items · 10 GB  [Download] │
    ├ Transfers (DownloadsPanel) ───────────────────────────────────────────┤

This file lays the parts out and wires them together.  Each part is its own
component (see DESIGN.md, "Round 3"); the connection flow, the queueing of
downloads and uploads (with the "already on the server" question) and the
job plumbing live here.

Downloads go into the folder open in "This computer" (one answer to "where
do downloads go"); uploads go into the server folder open on the right, or
the folder they're dropped on.
"""
from __future__ import annotations

import html
import json
import logging
import os
import posixpath
import queue
import re
import stat
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QObject, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QAccessible, QAccessibleEvent, QActionGroup, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QFrame, QHBoxLayout, QMainWindow, QMenu, QMessageBox,
    QPushButton, QSizePolicy, QSplitter, QToolButton, QVBoxLayout, QWidget,
)

from .. import APP_TITLE, credentials, hostkey, notify
from .. import remote_ops
from ..config import SERVER_FIELDS, THEMES, Settings, server_label
from ..jobs import JobManager, Phase, name_folding, server_key, upload_names_ok
from ..messages import friendly_connect_error, friendly_job_error, friendly_listing_error
from ..naming import fold_key, free_name
from .. import kiofuse
from ..places import describe, missing_drive, not_answering
from ..sftp import Listing, RemoteEntry, SftpBackend
from ..validation import has_control_chars, has_direction_override, is_safe_remote_name
from . import keys, theme
from .browser import BrowserPanel
from .conflict_dialog import KEEP, REPLACE, SKIP, ConflictDialog, shown
from .details_dialog import AboutDialog, DetailsDialog
from .download_bar import DownloadBar
from .downloads_panel import DownloadsPanel, list_name
from .item_dialogs import DeleteDialog, NameDialog
from .local_pane import LocalPane
from .onboarding import (
    KeyTipDialog, PasswordPrompt, SetupWizard, TrustCertificateDialog, TrustServerDialog,
)
from .servers_dialog import ServersDialog, server_detail
from .settings_dialog import SettingsDialog
from .theme import M, S, XS
from .widgets import (
    ElidedLabel, IconButton, Note, SecondaryButton, Splitter, StatusPill, Toast, icon,
    label, let_go, plain_tooltip,
)

log = logging.getLogger(__name__)

KEY_REJECTED = ("The server didn't accept the key on this computer. "
                "Enter your password instead.")
WRONG_PASSWORD = "That password didn't work. Check it and try again."
NOT_CONNECTED_PAGE = "Not connected to the server"
CONNECTION_SETTINGS = "Connection settings"     # the banner's button that opens them

# How the window is shared until the person moves a splitter themselves.
HANDLE = 5                 # a splitter's handle, a hairline in its middle
SERVER_SHARE = 0.63        # the server pane has the folder tree beside its list
TRANSFERS_SHARE = 0.3      # the Transfers list, once it has something in it
TRANSFERS_ROWS = 4         # …and room for at least this many transfers
MIN_WIDTH, MIN_HEIGHT = 340, 300     # a strip beside another window
LOCAL_MIN_W, SERVER_MIN_W = 260, 340

# How the window arranges its three parts, by its shape (arrangement_for):
#   wide     the two panes side by side, Transfers under them
#   low      short and very wide: all three side by side
#   stacked  tall and narrow: one above the other
#   single   small: one at a time, with a row of tabs
WIDE_FROM = 680            # px of width for two panes side by side
LOW_UNDER, LOW_FROM = 520, 1150    # lower than this and at least this wide: "low"
STACKED_FROM = 580         # px of height for all three above each other


def arrangement_for(width: int, height: int) -> str:
    if width < WIDE_FROM:
        return "stacked" if height >= STACKED_FROM else "single"
    return "low" if height < LOW_UNDER and width >= LOW_FROM else "wide"


# A connection failure about something in the connection details (the
# address, the port, the user, the kind of connection, the start folder):
# the banner's second button opens them directly.
_DETAILS_PROBLEMS = re.compile(
    # the address: no such host (not "temporary failure in name resolution",
    # which is a computer that is offline)
    r"name or service not known|nodename nor servname|no address associated with hostname|"
    r"could not resolve host|unknown host|host not found|"
    r"connection refused|connectionrefusederror|\[errno (111|61)\]|"      # the port
    r"port in settings|invalid port|"
    r"start folder|home folder|"
    r"wrong version number|handshake|unexpected eof|"                     # the connection type
    r"(ssl|tls)(/(ssl|tls))? (is )?required|encryption (is )?required|must use encryption|"
    r"does not support or allow ssl|ssl-force|"
    r"^\s*530\b|login incorrect", re.IGNORECASE)                         # the user name
_NOT_DETAILS = re.compile(r"certificate|too many|no more connections|maximum number",
                          re.IGNORECASE)


def is_details_problem(kind: str, message: str) -> bool:
    """Is a failed connection most likely fixed in the connection details
    (address, user, port, connection type, start folder) rather than by
    waiting, a password, or the server's identity?"""
    if kind in ("auth", "cert", "hostkey"):
        return False
    text = message or ""
    return bool(_DETAILS_PROBLEMS.search(text)) and not _NOT_DETAILS.search(text)


# Items dragged from the server list onto "This computer" (browser.drag_payload):
# a hostile or broken drag never gets far.
DROP_MAX_BYTES = 8 * 1024 * 1024
DROP_MAX_ENTRIES = 20_000

# Settings.theme values and what ☰ › Appearance calls them (as Settings does).
APPEARANCE = (("system", "Follow the desktop"), ("light", "Light"), ("dark", "Dark"))
# How the header names the kind of connection (no "implicit TLS" there).
SHORT_PROTOCOL = {"sftp": "SFTP", "ftps": "FTPS", "ftps-implicit": "FTPS", "ftp": "FTP"}


class _TakenNames:
    """The names other downloads into `folder` will use, compared as its
    drive compares them: on one that ignores case or accents (macOS's by
    default), "Movie.mkv" takes "movie.mkv" too.  The drive is only asked
    (name_folding makes a probe file) once two names are that much alike."""

    def __init__(self, folder: str, names=()) -> None:
        self._folder = folder
        self._names: set[str] = set()
        self._alike: dict[str, set[str]] = {}      # fold_key -> the names with it
        self._asked = False
        self._key = None                           # name_folding's answer
        for name in names:
            self.add(name)

    def add(self, name: str) -> None:
        self._names.add(name)
        self._alike.setdefault(fold_key(name), set()).add(name)

    def __contains__(self, name: str) -> bool:
        if name in self._names:
            return True
        alike = self._alike.get(fold_key(name))
        if not alike:
            return False
        if not self._asked:
            self._asked, self._key = True, name_folding(Path(self._folder))
        key = self._key
        return key is not None and any(key(other) == key(name) for other in alike)


def free_local_name(folder: str, name: str, is_dir: bool,
                    taken: set[str] | frozenset[str] | _TakenNames = frozenset(),
                    exists=os.path.lexists) -> str:
    """`name`, or the first of 'Name (2).ext', 'Name (3).ext', … that is
    neither in `folder` already nor in `taken` (names other downloads into
    `folder` will use), as the drive compares names.  Folders keep their
    dots: 'Show.S01 (2)'."""
    if not isinstance(taken, _TakenNames):
        taken = _TakenNames(folder, taken)
    return free_name(name, is_dir,
                     lambda c: c in taken or exists(os.path.join(folder, c)))


def _shown_name(name: str, limit: int = 80) -> str:
    """A name made safe to show in a sentence (see conflict_dialog.shown)."""
    text = "".join("�" if has_control_chars(ch) or has_direction_override(ch) else ch
                   for ch in str(name))
    text = text.encode("utf-8", "replace").decode("utf-8")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _local_name(job) -> str:
    """What a download is (or will be) called in its destination folder."""
    return getattr(job, "local_name", None) or posixpath.basename(job.remote_path.rstrip("/"))


def renamed_notes(here: list[tuple[str, str]], taken: list[tuple[str, str]],
                  folder: str) -> list[str]:
    """What to say about downloads saved under a new name: `here` are
    (name, new name) pairs whose name is already in `folder` on this
    computer, `taken` those whose name another download will use."""
    where = _shown_name(os.path.basename(folder.rstrip(os.sep)) or folder or os.sep)
    notes = []
    if len(here) == 1:
        old, new = here[0]
        notes.append(f"“{_shown_name(old)}” is already in {where}, so it will be saved as "
                     f"“{_shown_name(new)}”.")
    elif here:
        notes.append(f"{len(here)} items are already in {where}, so they get new names like "
                     f"“{_shown_name(here[0][1])}”.")
    if len(taken) == 1:
        old, new = taken[0]
        notes.append(f"Another download is already called “{_shown_name(old)}”, so this one "
                     f"will be saved as “{_shown_name(new)}”.")
    elif taken:
        notes.append(f"{len(taken)} items get new names, like “{_shown_name(taken[0][1])}”: "
                     f"other downloads into {where} already use theirs.")
    return notes


def is_kde() -> bool:
    """Running in KDE Plasma (where the password store is KWallet and the
    terminal is Konsole)."""
    desktops = (os.environ.get("XDG_CURRENT_DESKTOP") or "").upper().split(":")
    return "KDE" in desktops or bool(os.environ.get("KDE_FULL_SESSION"))


def password_store_name() -> str:
    """What to call the place passwords are kept: KWallet only where it is."""
    if sys.platform == "darwin":
        return "the Keychain"
    return "KWallet" if is_kde() else "the password store"


def _norm_remote(path: str) -> str:
    """'/a/b/' -> '/a/b'; '' and relative paths -> '' (not usable)."""
    if not isinstance(path, str) or not path.startswith("/"):
        return ""
    out = posixpath.normpath(path)
    if out.startswith("//"):
        out = "/" + out.lstrip("/")
    return out


def _ancestors(path: str) -> list[str]:
    """'/a/b/c' -> ['/a/b/c', '/a/b', '/a', '/']."""
    out = []
    while path:
        out.append(path)
        if path == "/":
            break
        path = posixpath.dirname(path) or "/"
    return out


# Transfers whose server item can't be renamed or deleted (a download that
# is moving its files on this computer has finished with the server)...
_SERVER_BUSY = (Phase.QUEUED, Phase.SIZING, Phase.DOWNLOADING)
# ...and whose files on this computer can't be (moving included).
_LOCAL_BUSY = (Phase.QUEUED, Phase.SIZING, Phase.DOWNLOADING, Phase.MOVING)
NEW_FOLDER_NAME = "New folder"


def _under(path: str, root: str) -> bool:
    """Is `path` the same as `root` or inside it (both normalised, "/" paths)?"""
    if root == "/":
        return path.startswith("/")
    return path == root or path.startswith(root + "/")


def busy_reason(item: str, busy: str) -> str:
    """Why `item` can't be renamed or deleted while `busy` (a normalised
    path, on the same side) is being transferred: it is that, holds it, or
    is part of it.  "" when they have nothing to do with each other."""
    if not item or not busy:
        return ""
    name = _shown_name(posixpath.basename(item) or item)
    after = " Pause or remove that transfer first."
    if busy == item:
        return f"“{name}” is being transferred.{after}"
    if _under(busy, item):
        return (f"“{name}” holds “{_shown_name(posixpath.basename(busy))}”, which is being "
                f"transferred.{after}")
    if _under(item, busy):
        return (f"“{name}” is being transferred, as part of "
                f"“{_shown_name(posixpath.basename(busy) or busy)}”.{after}")
    return ""


def what_items(names: list[str]) -> str:
    """'“Season 1”' or '3 items', for a sentence."""
    return f"“{_shown_name(names[0])}”" if len(names) == 1 else f"{len(names)} items"


def parse_remote_entries(data: bytes) -> list[RemoteEntry]:
    """The server items in a drag from the server list (browser.drag_payload:
    UTF-8 JSON, [{"name", "path", "is_dir", "size"}]), checked as if it came
    from anywhere: too big, not a list of objects, a relative or unsafe path,
    or a name that isn't the path's last part are all refused (left out).
    Raises ValueError when nothing usable is in it."""
    if not isinstance(data, (bytes, bytearray)) or not data or len(data) > DROP_MAX_BYTES:
        raise ValueError("not a list of server items")
    try:
        raw = json.loads(bytes(data).decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError("not a list of server items") from exc
    if not isinstance(raw, list):
        raise ValueError("not a list of server items")
    entries: list[RemoteEntry] = []
    seen: set[str] = set()
    for item in raw[:DROP_MAX_ENTRIES]:
        if not isinstance(item, dict):
            continue
        name, path = item.get("name"), item.get("path")
        is_dir, size = item.get("is_dir"), item.get("size", 0)
        if not isinstance(name, str) or not isinstance(path, str) or not isinstance(is_dir, bool):
            continue
        if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size < 2**63:
            size = 0
        norm = _norm_remote(path)
        if not norm or norm == "/" or norm != path.rstrip("/") or has_control_chars(path) \
                or has_direction_override(path):
            continue
        if posixpath.basename(norm) != name or not is_safe_remote_name(name) \
                or any(not is_safe_remote_name(part) for part in norm.strip("/").split("/")):
            continue
        if norm in seen:
            continue
        seen.add(norm)
        entries.append(RemoteEntry(name, norm, is_dir, 0 if is_dir else size, 0.0))
    if not entries:
        raise ValueError("nothing usable in the drop")
    return entries


class _ServerButton(QPushButton):
    """Keep the account plain text, with the dropdown arrow outside the elision."""

    def __init__(self) -> None:
        super().__init__()
        theme.set_role(self, "server-switch")
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(M, 0, M, 0)
        row.setSpacing(S)
        self.account = ElidedLabel()
        self.arrow = label("▾", role="muted")
        for part in (self.account, self.arrow):
            part.setAttribute(Qt.WA_TransparentForMouseEvents)
            row.addWidget(part)
        row.setStretch(0, 1)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.account.sizeHint().width() + 2 * M + S + self.arrow.sizeHint().width(),
                     theme.control_height(self.font()))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(72, self.sizeHint().height())


class HeaderBar(QFrame):
    """Who we're connected to, how that is going, and the menus.  (The window's
    title bar has the app's name.)"""

    connect_clicked = Signal()
    settings_clicked = Signal()
    servers_clicked = Signal()       # the server switcher was activated

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # One slim row (DESIGN.md, Round 3): the room goes to the file lists.
        lay = QHBoxLayout(self)
        theme.set_role(self, "masthead")
        lay.setContentsMargins(S, XS, S, XS)
        lay.setSpacing(S)

        self.switcher = _ServerButton()
        self.switcher.clicked.connect(self.servers_clicked.emit)
        self.subtitle = self.switcher.account
        self.protocol = label("", "strong", role="muted")
        self.protocol.hide()
        self._plain = False                  # FTP without encryption
        self._switchable = False

        self.pill = StatusPill("Not connected", "idle")
        self.action = SecondaryButton("Connect")
        self.action.clicked.connect(self.connect_clicked.emit)

        self.settings_button = IconButton(icon("configure", "settings-configure",
                                               "preferences-system"), f"Settings ({keys.shown('Ctrl+,')})")
        self.settings_button.clicked.connect(self.settings_clicked.emit)
        self.menu_button = IconButton(icon("application-menu", "open-menu-symbolic",
                                           "open-menu"), "Menu")
        self.menu_button.setPopupMode(IconButton.InstantPopup)

        # The server, and beside it how the connection to it is going.
        lay.addWidget(self.switcher, 0, Qt.AlignVCenter)
        lay.addWidget(self.pill, 0, Qt.AlignVCenter)
        lay.addWidget(self.protocol, 0, Qt.AlignVCenter)
        lay.addWidget(self.action, 0, Qt.AlignVCenter)
        lay.addStretch(1)
        lay.addWidget(self.settings_button, 0, Qt.AlignVCenter)
        lay.addWidget(self.menu_button, 0, Qt.AlignVCenter)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        """Narrow: "Connected" becomes its dot, "SFTP" goes (never the plain
        FTP warning) and Settings is in the ☰ menu alone."""
        em = self.fontMetrics().averageCharWidth()
        self.pill.set_compact(self.width() < 62 * em)
        self.protocol.setVisible(bool(self.protocol.text())
                                 and (self._plain or self.width() >= 62 * em))
        self.settings_button.setVisible(self.width() >= 52 * em)

    def set_state(self, state: str, who: str = "", offer_action: bool = True) -> None:
        """state: idle / connecting / reconnecting / connected / failed / lost.

        `offer_action=False` hides the button when the problem banner or the
        server pane already carries the same action (one place to act, not
        three)."""
        text, kind, action = {
            "idle": ("Not connected", "idle", "Connect"),
            "connecting": ("Connecting…", "busy", None),
            "reconnecting": ("Reconnecting…", "busy", None),
            "connected": ("Connected", "ok", None),
            "failed": ("Couldn't connect", "error", "Try again"),
            "lost": ("Connection lost", "error", "Reconnect"),
        }[state]
        self.pill.set_status(text, kind)
        self.action.setVisible(action is not None and offer_action)
        if action:
            self.action.setText(action)
        if who:
            self._who = who
            self._show_who()

    def set_switchable(self, on: bool) -> None:
        """Whether the server name opens the Servers menu (when one is set up)."""
        self._switchable = bool(on)
        self.switcher.setEnabled(on)
        self.switcher.arrow.setVisible(on)
        self.switcher.setCursor(Qt.PointingHandCursor if on else Qt.ArrowCursor)
        self._show_who()

    def _show_who(self) -> None:
        who = getattr(self, "_who", "")
        self.subtitle.setText(who)
        self.switcher.setAccessibleName(f"Switch server, {who}" if self._switchable else who)
        tip = f"{who}\nSwitch to another server or add one" if self._switchable else who
        self.switcher.setToolTip(plain_tooltip(tip))
        self.switcher.updateGeometry()

    def set_protocol(self, protocol: str) -> None:
        # This warning must stay whole even if a very long account name is shortened.
        plain = protocol == "ftp"
        self.protocol.setText("FTP, not encrypted" if plain else SHORT_PROTOCOL.get(protocol, ""))
        theme.set_role(self.protocol, "warning" if plain else "muted")
        self._plain = plain
        self._fit()


class _PartTabs(QWidget):
    """"This computer | Server | Transfers" for a window too small to show
    them together (the "single" arrangement)."""

    chosen = Signal(str)            # "local" / "server" / "transfers"
    PARTS = (("local", "This computer"), ("server", "Server"), ("transfers", "Transfers"))

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAccessibleName("Show")
        row = QHBoxLayout(self)
        row.setContentsMargins(S, XS, S, 0)
        row.setSpacing(2)
        self._group = QButtonGroup(self)
        self.buttons: dict[str, QToolButton] = {}
        for key, text in self.PARTS:
            b = QToolButton()
            theme.set_role(b, "tab")
            b.setText(text)
            b.setCheckable(True)
            b.setFocusPolicy(Qt.StrongFocus)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            b.clicked.connect(lambda _on=False, k=key: self.chosen.emit(k))
            self._group.addButton(b)
            self.buttons[key] = b
            row.addWidget(b, 1)
        self.buttons["server"].setChecked(True)

    def current(self) -> str:
        return next(k for k, b in self.buttons.items() if b.isChecked())

    def set_current(self, key: str) -> None:
        self.buttons[key].setChecked(True)

    def set_transfers(self, going: int) -> None:
        """How many are on their way, so the other two tabs say so."""
        self.buttons["transfers"].setText(f"Transfers · {going}" if going else "Transfers")


class _HostKeyScan(QObject):
    """Runs ssh-keyscan off the UI thread (it can take up to ~30 s)."""

    finished = Signal(int, bool, str, str)   # attempt, ok, lines, fingerprints-or-error

    def start(self, attempt: int, host: str, port: int) -> None:
        def work() -> None:
            try:
                lines, fingerprints = hostkey.scan(host, port)
            except RuntimeError as exc:
                self.finished.emit(attempt, False, "", str(exc))
            else:
                self.finished.emit(attempt, True, lines, fingerprints)
        threading.Thread(target=work, name="hostkey-scan", daemon=True).start()


class _CertFetch(QObject):
    """Fetches an FTPS server's certificate off the UI thread, to show it."""

    finished = Signal(int, bool, object, str)   # attempt, ok, certs.CertInfo or None, error

    def start(self, attempt: int, host: str, port: int, implicit: bool) -> None:
        def work() -> None:
            from .. import certs
            try:
                info = certs.fetch(host, port, implicit)
            except Exception as exc:  # noqa: BLE001 - shown to the user as a failure
                self.finished.emit(attempt, False, None, str(exc))
            else:
                self.finished.emit(attempt, True, info, "")
        threading.Thread(target=work, name="cert-fetch", daemon=True).start()


class _Keyring(QObject):
    """The password store (secret-tool) off the UI thread: looking up a
    password can wait for a wallet to be unlocked.  One worker thread, so
    the requests happen in the order they were made (a clear is never
    overtaken by a later lookup)."""

    found = Signal(int, object)     # (token, password or None)
    stored = Signal(bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._jobs: queue.Queue = queue.Queue()
        self._token = 0
        self._guard = threading.Lock()
        self._running = False

    def _submit(self, fn) -> None:
        with self._guard:
            self._jobs.put(fn)
            if not self._running:
                threading.Thread(target=self._run, name="keyring", daemon=True).start()
                self._running = True

    def _run(self) -> None:
        while True:
            # Retire atomically with the empty check, so a concurrent lookup
            # either reaches this worker or starts the next one.
            with self._guard:
                try:
                    fn = self._jobs.get_nowait()
                except queue.Empty:
                    self._running = False
                    return
            try:
                fn()
            except Exception as exc:  # keep store-provided details out of logs
                log.warning("password store request failed: %s", type(exc).__name__)

    def lookup(self, host: str, user: str, port: int) -> int:
        """Look a password up; found(token, password-or-None) answers."""
        self._token += 1
        token = self._token
        self._submit(lambda: self.found.emit(token, credentials.lookup(host, user, port)))
        return token

    def store(self, host: str, user: str, port: int, password: str) -> None:
        self._submit(lambda: self.stored.emit(bool(credentials.store(host, user, port, password))))

    def clear(self, host: str, user: str, port: int) -> None:
        self._submit(lambda: credentials.clear(host, user, port))


class _BackendNews(QObject):
    """Carries one browsing connection's news to the window, and drops what
    is no longer about the server in use: everything once the connection
    object has been replaced (the protocol changed), and, while it is kept,
    what an attempt that has been replaced still had to say.

    Each piece of news is stamped with the attempt (`_turn`) it was sent
    during, in the thread that sent it, so what was already on its way when
    the person switched arrives with an old stamp.  A connection that is
    being left can also still speak up afterwards: between stop() and the
    next start() nothing is believed, and after start() nothing but how that
    attempt went, until it has connected.

    It lives in the GUI thread, so the window's slots run there.  They never
    ask Qt who sent them: calling one directly is never mistaken for late
    news."""

    _sent = Signal(int, str, object)       # (turn, what, its arguments)

    def __init__(self, backend, window: "MainWindow") -> None:
        super().__init__(window)
        self.backend = backend
        self._window = window
        self._turn = 0
        self._server_turn = 0                       # the first turn with this server
        self._expected: tuple[str, ...] | None = None        # None: anything
        self._sent.connect(self._deliver)
        for signal, slot in (
                (backend.connected, self._connected),
                (backend.connect_failed, self._connect_failed),
                (backend.disconnected, self._disconnected),
                (backend.connection_lost, self._connection_lost),
                (backend.listing_ready, self._listing_ready),
                (backend.listing_failed, self._listing_failed),
                (backend.size_ready, self._size_ready),
                (backend.size_failed, self._size_failed),
                (backend.file_op_done, self._file_op_done)):
            signal.connect(slot, Qt.DirectConnection)        # stamped where it is sent

    def start(self) -> None:
        """A new attempt to connect begins."""
        self._turn += 1
        self._expected = ("connected", "connect_failed", "disconnected")

    def stop(self, new_server: bool = False) -> None:
        """The connection is being left (`new_server`: for another server)."""
        self._turn += 1
        self._expected = ("disconnected",)
        if new_server:
            self._server_turn = self._turn

    def is_current(self) -> bool:
        return self._window.backend is self.backend

    @Slot(int, str, object)
    def _deliver(self, turn: int, what: str, args: tuple) -> None:
        if not self.is_current():
            return
        if what == "file_op_done":
            # Answered whatever happened to the connection since, as long as
            # it is the same server: the change may well have been made.
            if turn >= self._server_turn:
                self._window._on_file_op_done(*args)
            return
        if turn != self._turn or (self._expected is not None and what not in self._expected):
            log.debug("ignoring late news from a connection left behind: %s", what)
            return
        if what == "connected":
            self._expected = None
        getattr(self._window, {"listing_ready": "_on_listing"}.get(what, f"_on_{what}"))(*args)

    def _send(self, what: str, *args) -> None:
        """Any thread: pass news on to the GUI thread, stamped."""
        try:
            self._sent.emit(self._turn, what, args)
        except RuntimeError:                # replaced and deleted meanwhile
            pass

    @Slot(str)
    def _connected(self, mode: str) -> None:
        self._send("connected", mode)

    @Slot(str, str)
    def _connect_failed(self, kind: str, message: str) -> None:
        self._send("connect_failed", kind, message)

    @Slot()
    def _disconnected(self) -> None:
        self._send("disconnected")

    @Slot(str)
    def _connection_lost(self, message: str) -> None:
        self._send("connection_lost", message)

    @Slot(object)
    def _listing_ready(self, listing) -> None:
        self._send("listing_ready", listing)

    @Slot(str, str)
    def _listing_failed(self, path: str, message: str) -> None:
        self._send("listing_failed", path, message)

    @Slot(str, object)
    def _size_ready(self, path: str, total) -> None:
        self._send("size_ready", path, total)

    @Slot(str, str)
    def _size_failed(self, path: str, message: str) -> None:
        self._send("size_failed", path, message)

    @Slot(str, list, str)
    def _file_op_done(self, op: str, paths: list, message: str) -> None:
        self._send("file_op_done", op, paths, message)


def make_backend(protocol: str, parent: QObject | None = None):
    """The browsing connection for a protocol: asyncssh for SFTP, ftplib for
    the FTP kinds.  Both have the same signals and methods."""
    if protocol in ("ftps", "ftps-implicit", "ftp"):
        from ..ftp import FtpBackend
        return FtpBackend(parent)
    return SftpBackend(parent)


@dataclass
class _UploadItem:
    local: str          # absolute path on this computer
    name: str           # its name (the name it gets on the server, unless renamed)
    is_dir: bool


@dataclass
class _WaitingUpload:
    """Uploads waiting for the target folder's listing (to find names taken)."""
    folder: str
    items: list
    notes: list
    from_pane: bool


class MainWindow(QMainWindow):
    closing = Signal()

    def __init__(self, settings: Settings, *, local_backend=None) -> None:
        super().__init__()
        self.settings = settings
        self.setWindowTitle(APP_TITLE)
        self.setWindowIcon(icon("folder-download", "download"))
        self.resize(1440, 900)
        self.setMinimumSize(MIN_WIDTH, MIN_HEIGHT)
        self.confirm_quit = True              # tests switch this off

        self.backend = make_backend(settings.protocol, self)
        self._backend_protocol = settings.protocol
        self._news = _BackendNews(self.backend, self)
        self.manager = JobManager(settings, self)
        self._local_backend = local_backend
        self._password: str | None = None
        self._password_prompt: PasswordPrompt | None = None     # the one open, if any
        self._sizing_key: tuple | None = None     # whose folders the connection measures
        self._save_password_once_connected = False
        self._tried_password_fallback = False
        self._auto_reconnects = 0
        self._sizes: dict[str, int] = {}          # remote folder path -> bytes
        self._selection: list[RemoteEntry] = []
        self._local_ticks: list[str] = []
        self._last_ticked = ""                    # "local" / "server": whose action is primary
        self._waiting_uploads: list[_WaitingUpload] = []
        self._refresh_after_upload: set[str] = set()
        # New folder / rename / delete sent and not answered yet: (op, paths).
        self._server_ops: list[tuple[str, list[str]]] = []
        self._lookup_token = 0                    # the password lookup we wait for (0: none)
        self._lookup_purpose = ""
        self._reconnect_timer = QTimer(self, singleShot=True, interval=1500)
        self._reconnect_timer.timeout.connect(self._reconnect)
        self._attempt = 0
        self._scan = _HostKeyScan(self)
        self._scan.finished.connect(self._on_host_key_scanned)
        self._cert_fetch = _CertFetch(self)
        self._cert_fetch.finished.connect(self._on_cert_fetched)
        self._keyring = _Keyring(self)
        self._servers_dialog: ServersDialog | None = None
        self._keyring.found.connect(self._on_password_found)
        self._keyring.stored.connect(self._on_password_stored)
        self._title_timer = QTimer(self)
        self._title_timer.setSingleShot(True)
        self._title_timer.setInterval(500)
        self._title_timer.timeout.connect(self._update_title)
        self._upload_refresh_timer = QTimer(self)
        self._upload_refresh_timer.setSingleShot(True)
        self._upload_refresh_timer.setInterval(400)
        self._upload_refresh_timer.timeout.connect(self._refresh_uploaded_folders)
        # Until the person drags a splitter, the window shares itself by need.
        self._panes_moved = bool(settings.pane_split_moved)
        self._split_moved = bool(settings.splitter_moved)
        self._transfers_rows: int | None = None    # how many the Transfers list has room for
        self._notice_action = None                   # what the notice's action does

        self._build()
        self._actions()
        self._wire()

        self.manager.load(background=True)
        self._restore_geometry()
        self._set_connected(False)
        self.header.set_state("idle", self._who(), offer_action=False)
        QTimer.singleShot(0, self._autoconnect)

    # ---- layout ----------------------------------------------------------
    def _initial_local_folder(self) -> str:
        s = self.settings
        folder = s.local_folder or s.last_destination or ""
        if kiofuse.is_stale(folder):
            # A share opened through kio-fuse at an earlier login: today's
            # folder if it is open already, else opened again once the
            # window is up (_wire), and the usual folder meanwhile.
            live = kiofuse.translate(folder)
            if live == folder:
                self._reopen_share = folder
                return ""
            return live
        return folder

    def _build(self) -> None:
        self.header = HeaderBar()

        # Connection problems: one banner, with the actions that fix them.
        # Rich text (a bold headline): _show_problem escapes every value.
        self.banner = Note("", "danger", rich=True)
        self.banner.hide()
        self.banner_retry = SecondaryButton("Try again")
        self.banner_second = SecondaryButton("Settings")
        row = QHBoxLayout()
        row.setSpacing(XS)
        row.addWidget(self.banner_retry)
        row.addWidget(self.banner_second)
        self.banner.layout().addLayout(row)
        self._banner_second_action = self._edit_settings

        # A gentle, dismissible tip (key sign-in), never a pop-up.
        self.tip = Note("", "info", rich=True)       # fixed words only
        self.tip.hide()
        self.tip_show = SecondaryButton("Show me how")
        self.tip_dismiss = SecondaryButton("Not now")
        tip_row = QHBoxLayout()
        tip_row.setSpacing(S)
        tip_row.addWidget(self.tip_show)
        tip_row.addWidget(self.tip_dismiss)
        self.tip.layout().addLayout(tip_row)

        # "This computer" on the left, the server on the right (FileZilla's order).
        self.local_pane = LocalPane(folder=self._initial_local_folder(),
                                    backend=self._local_backend)
        self.browser = BrowserPanel()
        self.download_bar = DownloadBar(show_destination=False)
        self.downloads = DownloadsPanel(self.manager)

        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(0)
        lv.addWidget(self.local_pane, 1)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(0)                         # as LocalPane's own rows
        rv.addWidget(self.browser, 1)
        rv.addWidget(self.download_bar)

        self.panes = Splitter(Qt.Horizontal)
        self.panes.setChildrenCollapsible(False)
        self.panes.setHandleWidth(HANDLE)
        self.panes.addWidget(left)
        self.panes.addWidget(right)
        # A wider or narrower window keeps the panes' shares.
        self.panes.setStretchFactor(0, round(100 * (1 - SERVER_SHARE)))
        self.panes.setStretchFactor(1, round(100 * SERVER_SHARE))
        self._left, self._right = left, right

        top = QWidget()
        top_lay = QVBoxLayout(top)
        top_lay.setContentsMargins(0, 0, 0, 0)
        top_lay.setSpacing(0)
        top_lay.addWidget(self.panes, 1)
        self._top = top

        # Short-lived messages ("Already in Transfers: …"): over the bottom of
        # the panes, not in the layout, so nothing moves when one appears.
        self.notice = Toast(top)
        self.notice.action_clicked.connect(self._on_notice_action)
        top.installEventFilter(self)

        bottom = QWidget()
        bottom_lay = QVBoxLayout(bottom)
        bottom_lay.setContentsMargins(0, 0, 0, 0)
        bottom_lay.addWidget(self.downloads)
        self._bottom = bottom

        self.split = Splitter(Qt.Vertical)
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(HANDLE)
        self.split.addWidget(top)
        self.split.addWidget(bottom)
        self._stretch_split(True)
        # The person moving a splitter: from then on their shares are kept.
        self.panes.splitterMoved.connect(self._on_panes_moved)
        self.split.splitterMoved.connect(self._on_split_moved)

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.tabs = _PartTabs()
        self.tabs.hide()
        self.tabs.chosen.connect(lambda _key: self._show_parts())
        lay.addWidget(self.header)
        lay.addWidget(self.tabs)
        lay.addWidget(self.banner)               # over every part, whichever is shown
        lay.addWidget(self.tip)
        lay.addWidget(self.split, 1)
        self.setCentralWidget(central)
        self.arrangement = "wide"
        # Each arrangement's splitters as they were left: (panes, split).
        self._shares: dict[str, tuple[str, str]] = {}
        self._moved_elsewhere: set[tuple[str, str]] = set()
        self._limit_parts()

    def _actions(self) -> None:
        menu = QMenu(self)
        self.menu = menu
        self.servers_menu = menu.addMenu(icon("network-server", "folder-cloud"), "Servers")
        self.servers_menu.setToolTipsVisible(True)
        self._server_group = QActionGroup(self.servers_menu)
        self.servers_menu.aboutToShow.connect(self._rebuild_servers_menu)
        self._rebuild_servers_menu()
        self.act_connection = menu.addAction(icon("network-connect", "network-server"),
                                             "Connection settings…", self._edit_connection)
        self.act_settings = menu.addAction(icon("configure"), "Settings…", self._edit_settings)
        self.act_settings.setShortcut(QKeySequence("Ctrl+,"))
        self.appearance_menu = menu.addMenu(icon("color-management", "preferences-desktop-theme",
                                                 "preferences-desktop-color"), "Appearance")
        self._appearance_group = QActionGroup(self.appearance_menu)
        self._appearance_group.setExclusive(True)
        self.appearance_actions = {}
        for mode, text in APPEARANCE:
            act = self.appearance_menu.addAction(text)
            act.setCheckable(True)
            act.setData(mode)
            act.triggered.connect(lambda _on=False, m=mode: self.set_appearance(m))
            self._appearance_group.addAction(act)
            self.appearance_actions[mode] = act
        self.appearance_menu.aboutToShow.connect(self._sync_appearance_menu)
        self._sync_appearance_menu()
        menu.addSeparator()
        self.act_reconnect = menu.addAction(icon("view-refresh"), "Reconnect",
                                            self._connect_clicked)
        self.act_clear = menu.addAction(icon("edit-clear-history", "edit-clear"),
                                        "Clear finished", self.manager.clear_finished)
        self.act_clear.setToolTip("Take finished transfers off the list. The files stay "
                                  "where they are.")
        menu.addSeparator()
        menu.addAction(icon("help-about"), f"About {APP_TITLE}", self._about)
        self.act_quit = menu.addAction(icon("application-exit"), "Quit", self.close)
        self.act_quit.setShortcut(QKeySequence.Quit)
        menu.setToolTipsVisible(True)
        self.header.menu_button.setMenu(menu)
        for act in (self.act_settings, self.act_quit):
            act.setShortcutContext(Qt.ApplicationShortcut)
            self.addAction(act)
        if sys.platform == "darwin":
            # The Mac's own menu bar (item 11): About, Settings, Quit where a
            # Mac app has them.  The ☰ menu stays as it is.
            from ..macos.menubar import install as install_menu_bar
            install_menu_bar(self)
        # One key for each pane's action, wherever the focus is in the window.
        self.download_shortcut = QShortcut(QKeySequence("Ctrl+D"), self)
        self.download_shortcut.activated.connect(self._download_shortcut)
        self.upload_shortcut = QShortcut(QKeySequence("Ctrl+U"), self)
        self.upload_shortcut.activated.connect(self._upload_shortcut)

    def _wire(self) -> None:
        self.header.connect_clicked.connect(self._connect_clicked)
        self.header.servers_clicked.connect(self._show_servers_menu)
        self.header.set_switchable(self.settings.is_configured or bool(self.settings.servers))
        self.header.settings_clicked.connect(self._edit_settings)
        self.banner_retry.clicked.connect(self._connect_clicked)
        self.banner_second.clicked.connect(self._on_banner_second)
        self.tip_show.clicked.connect(self._show_key_tip)
        self.tip_dismiss.clicked.connect(self._dismiss_tip)

        br = self.browser
        br.listing_requested.connect(self._on_listing_requested)
        br.size_requested.connect(self._on_size_requested)
        br.selection_changed.connect(self._on_selection_changed)
        br.download_requested.connect(self._download)
        br.connect_requested.connect(self._connect_clicked)
        br.upload_dropped.connect(self._on_upload_dropped)
        br.show_hidden_changed.connect(self._on_server_hidden_changed)
        br.tree_wanted_changed.connect(self._on_tree_wanted_changed)
        br.new_folder_requested.connect(self._new_server_folder)
        br.rename_requested.connect(self._rename_on_server)
        br.delete_requested.connect(self._delete_on_server)

        lp = self.local_pane
        # "This computer" asks before changing a file a transfer is using,
        # and says what it did in the window's notice.  (Guarded: a pane
        # without these hooks just goes without.)
        set_busy_check = getattr(lp, "set_busy_check", None)
        if callable(set_busy_check):
            set_busy_check(self.local_busy_reason)
        pane_message = getattr(lp, "message", None)
        if pane_message is not None and hasattr(pane_message, "connect"):
            pane_message.connect(self._on_pane_message)
        lp.shortcut_hint = keys.shown("Ctrl+U")
        lp.set_recent(self.settings.recent_destinations)
        lp.folder_changed.connect(self._on_local_folder)
        lp.selection_changed.connect(self._on_local_selection)
        lp.upload_requested.connect(self._upload_from_pane)
        lp.download_dropped.connect(self._on_download_dropped)
        lp.show_hidden_changed.connect(self._on_local_hidden_changed)

        bar = self.download_bar
        picker = bar.picker
        picker.set_recent(self.settings.recent_destinations)
        picker.set_destination(lp.current_folder() or self._initial_local_folder()
                               or str(Path.home() / "Downloads"))
        picker.set_staging_dir(self.settings.staging_dir)
        bar.set_concurrent_jobs(int(self.settings.concurrent_jobs))
        bar.set_shortcut_hint(keys.shown("Ctrl+D"))
        bar.download_clicked.connect(self._download_selected)
        bar.clear_requested.connect(self.browser.clear_selection)
        bar.settings_requested.connect(self._edit_advanced_settings)
        picker.message.connect(lambda text: self._flash(text, "warning"))
        reopen = getattr(self, "_reopen_share", "")
        if reopen:
            QTimer.singleShot(0, lambda: self.local_pane.set_folder(reopen))

        self.downloads.details_requested.connect(self._show_details)
        self.downloads.show_on_server_requested.connect(self._show_job_on_server)
        self.manager.job_finished.connect(self._on_job_finished)
        self.manager.schedule_reached.connect(self._on_schedule_reached)
        self.manager.job_changed.connect(self._schedule_title)
        self.manager.job_changed.connect(
            lambda *_: self.tabs.isVisible()
            and self.tabs.set_transfers(self._jobs_running()))
        self.manager.jobs_reset.connect(self._schedule_title)
        for sig in (self.manager.job_added, self.manager.job_removed, self.manager.jobs_reset):
            sig.connect(self._on_transfers_changed)
        if sys.platform == "darwin":
            # No App Nap while transfers run (item 20).
            from ..macos.activity import watch_transfers
            self._transfer_activity = watch_transfers(self.manager, self.closing)
        self._update_primary()

    # ---- appearance ------------------------------------------------------------
    def set_appearance(self, mode: str) -> None:
        """☰ › Appearance: follow the desktop, or always light or dark.  Shown
        at once and remembered (the same as Settings › Appearance)."""
        mode = mode if mode in THEMES else "system"
        theme.set_mode(QApplication.instance(), mode)
        if self.settings.theme != mode:
            self.settings.theme = mode
            self.settings.save()
        self._sync_appearance_menu()

    def _sync_appearance_menu(self) -> None:
        mode = self.settings.theme if self.settings.theme in THEMES else "system"
        for m, act in self.appearance_actions.items():
            act.setChecked(m == mode)

    # ---- connection --------------------------------------------------------
    def _who(self) -> str:
        s = self.settings
        if not s.is_configured:
            return "Not set up yet"
        entry = s.server(s.current_server)
        return server_label(entry) if entry and entry.get("name") else f"{s.user} on {s.host}"

    def _update_server_title(self) -> None:
        s = self.settings
        self.header.set_protocol(s.protocol if s.is_configured else "")

    def _start_folder(self) -> str:
        """The server start folder: the connection's resolved, absolute one
        (an empty setting means the server home), else the setting itself
        ("" when that is the home and we're not connected)."""
        return getattr(self.backend, "root_path", "") or self.settings.remote_root

    def _jobs_running(self) -> int:
        return sum(1 for j in self.manager.jobs
                   if j.phase.is_active or j.phase in (Phase.QUEUED, Phase.SIZING))

    def _set_connected(self, connected: bool) -> None:
        self.browser.set_connected(connected)
        self.download_bar.set_connected(connected)
        self.act_reconnect.setEnabled(self.settings.is_configured)
        self._update_server_title()
        self._sync_upload_target()

    def _sync_upload_target(self) -> None:
        """Keep "This computer"'s Upload pointing at the server folder open."""
        connected = self.backend.is_connected
        target = self.browser.current_path() if connected else ""
        self.local_pane.set_upload_target(target, connected)

    def _show_problem(self, headline: str, advice: str, second: str = "Settings",
                      second_action=None) -> None:
        """One banner with the words and the fix; the header and the server
        pane only say that there's no connection (not the same words thrice)."""
        extra = ""
        if self._jobs_running():
            extra = "<br><i>Transfers already running carry on.</i>"
        # The headline and advice can quote a server message or a path.
        self.banner.set_text(f"<b>{html.escape(headline)}</b><br>"
                             f"{html.escape(advice)}{extra}")
        self.banner_second.setText(second)
        self._banner_second_action = second_action or self._edit_settings
        self.banner.show()
        self.browser.show_offline(NOT_CONNECTED_PAGE, "")
        self._announce(self.banner, f"{headline}. {advice}" +
                       (" Transfers already running carry on." if extra else ""))

    @staticmethod
    def _announce(widget: QWidget, message: str) -> None:
        """Expose the full plain message without moving keyboard focus."""
        widget.setAccessibleName(message)
        if QAccessible.isActive() and widget.isVisible():
            QAccessible.updateAccessibility(QAccessibleEvent(widget, QAccessible.Event.Alert))

    def _hide_problem(self) -> None:
        self.banner.hide()

    def _flash(self, text: str, kind: str = "info", seconds: float = 6,
               action: tuple | None = None) -> None:
        """A short message over the bottom of the panes (nothing moves for
        it), with an action link when `action` is (words, callable)."""
        self._notice_action = action[1] if action else None
        # Over the panes, or over Transfers where that's all there is.
        host = self._bottom if self._top.isHidden() else self._top
        if self.notice.parentWidget() is not host:
            self.notice.setParent(host)
        self.notice.show_message(text, kind, seconds, action[0] if action else "")
        self._place_notice()
        self._announce(self.notice, f"{text} {action[0]}" if action else text)

    def _place_notice(self) -> None:
        """Over the bottom of the panes' lists, above their action rows, so
        it never covers the Upload or Download button."""
        top = self.notice.parentWidget()
        if top is not self._top:
            self.notice.place(top.rect())
            return
        panes = self.panes.geometry()
        bars = [w for w in (self.local_pane.action_bar, self.download_bar) if w.isVisible()]
        bottom = min((w.mapTo(top, w.rect().topLeft()).y() for w in bars),
                     default=panes.bottom()) - S
        area = panes.adjusted(0, 0, 0, bottom - panes.bottom())
        self.notice.place(area)

    def _on_notice_action(self) -> None:
        act, self._notice_action = self._notice_action, None
        if act is not None:
            act()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt naming
        if obj is getattr(self, "_top", None) and event.type() == QEvent.Resize \
                and self.notice.isVisible():
            QTimer.singleShot(0, self._place_notice)    # once the panes are laid out
        return super().eventFilter(obj, event)

    def _autoconnect(self) -> None:
        if not self.settings.is_configured:
            self._edit_connection(first_run=True)
            return
        self._begin_connect()

    def _connect_clicked(self) -> None:
        if not self.settings.is_configured:
            self._edit_connection(first_run=True)
            return
        self._auto_reconnects = 0
        self._begin_connect()

    def _cancel_pending_sign_in(self) -> None:
        # Results from worker threads can arrive after a retry, switch or quit.
        self._reconnect_timer.stop()
        self._attempt += 1
        self._lookup_token = 0
        self._lookup_purpose = ""
        if self._password_prompt is not None:
            self._password_prompt.reject()       # it asks for the attempt just dropped

    def _connect_backend(self, password: str | None) -> None:
        """Connect to the server in Settings; whatever an earlier attempt or
        connection still has to say no longer counts."""
        self._abandon_sizing()
        self._sizing_key = self._current_server_key()
        self._news.start()
        self.backend.connect(self.settings, password)

    def _disconnect_backend(self) -> None:
        self._abandon_sizing()
        self._news.stop()
        self.backend.disconnect()

    def _abandon_sizing(self) -> None:
        """The connection measuring folders for downloads is gone, and its
        answers with it: those downloads go on without a size."""
        key, self._sizing_key = self._sizing_key, None
        if key is not None:
            self.manager.abandon_sizing(key)

    def _begin_connect(self, reconnecting: bool = False) -> None:
        self._cancel_pending_sign_in()
        self._tried_password_fallback = False
        self._hide_problem()
        self.header.set_state("reconnecting" if reconnecting else "connecting", self._who())
        self.browser.show_connecting()
        self.download_bar.set_connected(False)
        host, port = self.settings.host, int(self.settings.port)
        if self.settings.is_ftp:
            self._authenticate()          # FTPS checks its certificate as it connects
        elif hostkey.is_known(host, port):
            self._authenticate()
        else:
            self._scan.start(self._attempt, host, port)        # answer arrives in _on_host_key_scanned

    @Slot(int, bool, str, str)
    def _on_host_key_scanned(self, attempt: int, ok: bool, lines: str, detail: str) -> None:
        if attempt != self._attempt:
            return
        host, port = self.settings.host, int(self.settings.port)
        if not ok:
            log.warning("host key scan failed: %s", detail)
            self._fail_connect("other", detail)
            return
        dialog = TrustServerDialog(host, port, detail, self)
        result = dialog.exec()
        let_go(dialog)
        if attempt != self._attempt:
            return
        if result != TrustServerDialog.Accepted:
            self._go_idle()
            return
        try:
            hostkey.accept(lines)
        except OSError as exc:
            log.warning("could not save host key: %s", exc)
            self._fail_ui("Couldn't save the server's identity",
                          "Check that your home folder isn't full, then try again.")
            return
        self._authenticate()

    def _go_idle(self) -> None:
        self.header.set_state("idle", self._who(), offer_action=False)
        self._set_connected(False)

    def _check_certificate(self, message: str) -> None:
        """FTPS refused the certificate: fetch it and let the user decide."""
        log.info("certificate not trusted: %s", message)
        self._cert_problem = message
        info = getattr(self.backend, "certificate", None)
        if info is not None:          # the connection kept what it was shown
            self._on_cert_fetched(self._attempt, True, info, "")
            return
        self._cert_fetch.start(self._attempt, self.settings.host, int(self.settings.port),
                               self.settings.protocol == "ftps-implicit")

    @Slot(int, bool, object, str)
    def _on_cert_fetched(self, attempt: int, ok: bool, info, error: str) -> None:
        if attempt != self._attempt:
            return
        from .. import certs
        host, port = self.settings.host, int(self.settings.port)
        if not ok:
            log.warning("could not fetch the certificate: %s", error)
            self._fail_connect("other", error)
            return
        pinned = certs.pinned(host, port)
        if pinned is not None and pinned == info.der:
            # Already trusted, yet refused: don't ask the same question again.
            self._fail_connect("cert", getattr(self, "_cert_problem", ""))
            return
        dialog = TrustCertificateDialog(host, port, info, changed=pinned is not None, parent=self)
        result = dialog.exec()
        let_go(dialog)
        if attempt != self._attempt:
            return
        if result != TrustCertificateDialog.Accepted:
            self._go_idle()
            return
        try:
            certs.trust(host, port, info.der)
        except OSError as exc:
            log.warning("could not save the certificate: %s", exc)
            self._fail_ui("Couldn't save the server's certificate",
                          "Check that your home folder isn't full, then try again.")
            return
        self._authenticate()

    def _account(self) -> tuple[str, str, int]:
        return self.settings.host, self.settings.user, int(self.settings.port)

    def _authenticate(self) -> None:
        if self.settings.signs_in_anonymously:
            self.manager.set_password(None)          # a guest: no password at all
            self._connect_backend(None)
        elif self.settings.is_ftp or self.settings.auth_mode == "password":
            if self._password:
                self._connect_with(self._password)
                return
            # The password store can wait for a wallet to open: ask it off
            # the UI thread and carry on in _on_password_found.
            self._lookup_purpose = "sign-in"
            self._lookup_token = self._keyring.lookup(*self._account())
        else:
            self.manager.set_password(None)
            self._connect_backend(None)

    def _connect_with(self, password: str) -> None:
        self._password = password
        self.manager.set_password(password)
        self._connect_backend(password)

    def _on_password_found(self, token: int, password) -> None:
        if token != self._lookup_token:
            return                       # asked for another server, or no longer wanted
        self._lookup_token = 0
        purpose, self._lookup_purpose = self._lookup_purpose, ""
        password = password if isinstance(password, str) and password else None
        attempt = self._attempt
        if purpose == "sign-in":
            if not password:
                password = self._ask_password()
                if attempt != self._attempt:
                    return               # another attempt began meanwhile: it tells its own story
                if password is None:
                    self._cancelled_sign_in()
                    return
            self._connect_with(password)
        elif purpose == "fallback":
            # "The server didn't accept the key" only when a key was offered;
            # with none to offer, just ask for the password.
            reason = KEY_REJECTED if getattr(self.backend, "offered_keys", False) else ""
            password = password or self._ask_password(reason=reason)
            if attempt != self._attempt:
                return
            if password:
                # For this session only; "Automatic" stays the preference.
                self._connect_with(password)
                return
            self._cancelled_sign_in()

    def _on_password_stored(self, ok: bool) -> None:
        if not ok:
            self._flash(f"Your password couldn't be saved in {password_store_name()}, so it "
                        "will be asked for again next time.", "warning")

    def _ask_password(self, reason: str = "", error: str = "") -> str | None:
        """Ask for the password.  It is only saved once it has worked.
        None when cancelled, when another attempt to connect began meanwhile,
        or when the question is already on screen (that one goes on)."""
        if self._password_prompt is not None:
            return None
        dialog = PasswordPrompt(self.settings.user, self.settings.host,
                                credentials.available(), self, reason=reason, error=error)
        attempt = self._attempt
        self._save_password_once_connected = False
        self._password_prompt = dialog
        try:
            if dialog.exec() != PasswordPrompt.Accepted or attempt != self._attempt:
                return None
            self._save_password_once_connected = bool(dialog.should_save)
            return dialog.value or None
        finally:
            self._password_prompt = None
            dialog.password.clear()
            let_go(dialog)

    def _cancelled_sign_in(self) -> None:
        self._fail_ui("You're not signed in", "Enter your password to see your files.",
                      second="Enter password", second_action=self._reenter_password)

    def _reenter_password(self) -> bool:
        """Forget the saved password and ask again, for the server in use
        (also from Details, for its transfers).  False when cancelled."""
        if self.settings.signs_in_anonymously:
            self._edit_connection()                  # no password to ask for: a user name is
            return False
        password = self._ask_password()
        if password is None:
            return False
        self._cancel_pending_sign_in()               # this answer replaces what was under way
        self._keyring.clear(*self._account())
        self._hide_problem()
        self.header.set_state("connecting", self._who())
        self.browser.show_connecting()
        self._connect_with(password)
        return True

    def _on_connected(self, mode: str) -> None:
        if self._save_password_once_connected and self._password:
            self._keyring.store(*self._account(), self._password)
        self._save_password_once_connected = False
        self._auto_reconnects = 0
        self._hide_problem()
        self.header.set_state("connected", self._who())
        self.header.pill.setToolTip(mode)
        self._set_connected(True)
        self._forget_sizes()                  # the server may have changed meanwhile
        # The same server again: stay in the folder shown, with its history
        # and ticks (a new server was reset in _edit_connection).
        self.browser.reconnected(self._start_folder() or "/")
        self._sync_upload_target()
        if self._password and not self.settings.password_tip_shown and not self.settings.is_ftp:
            self.tip.set_text("<b>Tip:</b> signing in with a key instead of a password is "
                              "more reliable for big transfers.")
            self.tip.show()

    def _on_connect_failed(self, kind: str, message: str) -> None:
        log.warning("connection failed (%s): %s", kind, message)
        if kind == "cert":
            self._check_certificate(message)
            return
        if kind == "auth" and self.settings.auth_mode != "password" \
                and not self.settings.is_ftp and not self._tried_password_fallback:
            # The key didn't work: fall back to a password, as the spec says.
            self._tried_password_fallback = True
            self._lookup_purpose = "fallback"
            self._lookup_token = self._keyring.lookup(*self._account())
            return
        if kind == "auth" and self.settings.signs_in_anonymously:
            self._fail_ui("The server wants a user name",
                          "This server doesn't let guests in. Add your user name and "
                          "password in the connection details.",
                          second=CONNECTION_SETTINGS, second_action=self._edit_connection)
            return
        if kind == "auth":
            # The password was wrong (or changed): forget it and ask again.
            self._keyring.clear(*self._account())
            self._password = None
            self.manager.set_password(None)
            attempt = self._attempt
            password = self._ask_password(error=WRONG_PASSWORD)
            if attempt != self._attempt:
                return
            if password:
                self._connect_with(password)
                return
            self._fail_ui(*friendly_connect_error("auth", message),
                          second="Enter password", second_action=self._reenter_password)
            return
        self._fail_connect(kind, message)

    def _fail_connect(self, kind: str, message: str) -> None:
        """A connection that failed for `kind` / `message`: the banner's
        second button opens the connection details straight away when that's
        where the fix is (the address, user, port, type or start folder)."""
        words = friendly_connect_error(kind, message, host=self.settings.host,
                                       port=self.settings.port)
        if is_details_problem(kind, message):
            self._fail_ui(*words, second=CONNECTION_SETTINGS, second_action=self._edit_connection)
        else:
            self._fail_ui(*words)

    def _fail_ui(self, headline: str, advice: str, second: str = "Settings",
                 second_action=None) -> None:
        self.header.set_state("failed", self._who(), offer_action=False)
        self._set_connected(False)
        self._drop_waiting_uploads()
        self._show_problem(headline, advice, second, second_action)

    def _on_connection_lost(self, message: str) -> None:
        log.warning("connection lost: %s", message)
        self._drop_waiting_uploads()
        self._abandon_sizing()
        if self._auto_reconnects < 1:
            self._auto_reconnects += 1
            self.header.set_state("reconnecting", self._who())
            self.browser.show_connecting()
            self.download_bar.set_connected(False)
            self._sync_upload_target()
            self._reconnect_timer.start()
            return
        self.header.set_state("lost", self._who(), offer_action=False)
        self._set_connected(False)
        self._show_problem("The connection to the server dropped",
                           "Check your internet connection, then press Try again.")

    def _on_banner_second(self) -> None:
        self._banner_second_action()

    def _edit_advanced_settings(self) -> None:
        self._edit_settings(open_advanced=True)

    def _schedule_title(self, _job_id: str = "") -> None:
        # A throttle, not a debounce: a busy move sends many events a second,
        # and restarting the timer each time would never let it fire.
        if not self._title_timer.isActive():
            self._title_timer.start()

    def _reconnect(self) -> None:
        if self._password_prompt is not None:
            self._reconnect_timer.start()      # never close it under the person typing
            return
        self._begin_connect(reconnecting=True)

    def _on_disconnected(self) -> None:
        self._drop_waiting_uploads()
        self._go_idle()

    def _show_key_tip(self) -> None:
        dialog = KeyTipDialog(self.settings.user, self.settings.host, int(self.settings.port),
                              self, always_password=self.settings.auth_mode == "password")
        dialog.exec()
        if dialog.dont_show.isChecked():
            self._dismiss_tip()
        let_go(dialog)

    def _dismiss_tip(self) -> None:
        self.tip.hide()
        self.settings.password_tip_shown = True
        self.settings.save()

    # ---- browsing ------------------------------------------------------------
    def _on_listing_requested(self, path: str, refresh: bool) -> None:
        self._sync_upload_target()
        if not self.backend.is_connected:
            log.debug("folder %r asked for while not connected: not sent", path)
            return
        if refresh:
            self.backend.invalidate(path)
            self._forget_sizes(path)          # a fresh look: no stale folder sizes
        else:
            cached = self.backend.cached(path)
            log.debug("folder %r asked for: %s", path,
                      "already fetched" if cached is not None else "asking the server")
            if cached is not None:
                self._show_listing(cached)
                return
        self.backend.list_dir(path, refresh)

    def _on_listing(self, listing: Listing) -> None:
        self._show_listing(listing)
        self._continue_uploads(listing)

    def _show_listing(self, listing: Listing) -> None:
        log.debug("showing %r (%d entries; on screen: %r)", listing.path,
                  len(listing.entries), self.browser.current_path())
        self.browser.show_listing(listing)
        self._sync_upload_target()
        if getattr(listing, "truncated", False) and listing.path == self.browser.current_path():
            self._flash(f"This folder holds more than can be shown: showing the first "
                        f"{len(listing.entries):,} items.")

    def _on_listing_failed(self, path: str, message: str) -> None:
        log.info("listing %s failed: %s", path, message)
        kind = "missing" if "no such" in message.lower() else "other"
        self.browser.show_error(path, friendly_listing_error(message), kind=kind)
        self._uploads_blocked(path, message)

    def _on_size_requested(self, paths: list) -> None:
        for path in paths:
            if path in self._sizes:
                self.browser.set_folder_size(path, self._sizes[path])
            else:
                self.backend.recursive_size(path)

    def _forget_sizes(self, under: str | None = None) -> None:
        """Drop measured folder sizes (all, or `under` and inside it), so a
        new download never takes a stale size as its total."""
        if under is None:
            self._sizes.clear()
        else:
            root = under.rstrip("/") or "/"
            prefix = "/" if root == "/" else root + "/"
            for path in [p for p in self._sizes if p == root or p.startswith(prefix)]:
                del self._sizes[path]
        self.browser.forget_sizes(under)
        self.download_bar.set_selection(self._selection, self._sizes)

    def _on_size_ready(self, path: str, total: int) -> None:
        self._sizes[path] = total
        self.browser.set_folder_size(path, total)
        self.manager.on_size_ready(path, total, self._current_server_key())
        self.download_bar.set_selection(self._selection, self._sizes)

    def _on_size_failed(self, path: str, message: str) -> None:
        self.manager.on_size_failed(path, message, self._current_server_key())
        self.browser.folder_size_failed(path)     # stop showing "Measuring…"

    def _on_selection_changed(self, entries: list) -> None:
        had = len(self._selection)
        self._selection = list(entries)
        if len(self._selection) > had:
            self._last_ticked = "server"
        elif not self._selection and self._last_ticked == "server":
            self._last_ticked = "local" if self._local_ticks else ""
        self.download_bar.set_selection(self._selection, self._sizes)
        self._update_primary()

    def _on_local_selection(self, paths: list) -> None:
        had = len(self._local_ticks)
        self._local_ticks = list(paths)
        if len(self._local_ticks) > had:
            self._last_ticked = "local"
        elif not self._local_ticks and self._last_ticked == "local":
            self._last_ticked = "server" if self._selection else ""
        self._update_primary()

    def _update_primary(self) -> None:
        """One primary action on screen: the action of the pane with ticks
        (the one ticked last, when both have some)."""
        self.download_bar.set_primary(self._last_ticked == "server")
        self.local_pane.set_upload_primary(self._last_ticked == "local")

    def _on_local_folder(self, path: str) -> None:
        """Downloads go into the folder open in "This computer"."""
        if path:
            self.download_bar.picker.set_destination(path)
            self.settings.local_folder = path

    def _on_server_hidden_changed(self, on: bool) -> None:
        self.settings.show_hidden = bool(on)

    def _on_local_hidden_changed(self, on: bool) -> None:
        self.settings.local_show_hidden = bool(on)

    def _on_tree_wanted_changed(self, on: bool) -> None:
        """Show / Hide folders: remembered at once (a crash keeps it too)."""
        if self.settings.show_server_tree != bool(on):
            self.settings.show_server_tree = bool(on)
            self.settings.save()

    def _show_on_server(self, path: str) -> None:
        if not self.backend.is_connected:
            self._flash("Connect to the server to see it there.", "warning")
            return
        self._show_part("server")
        self.browser.show_on_server(path)

    def _current_server_key(self) -> tuple:
        s = self.settings
        return server_key(s.protocol, s.host, s.port, s.user)

    def _show_job_on_server(self, job_id: str) -> None:
        """"Show on the server" for a transfer (Transfers list, Details): its
        server path — where an upload went, where a download came from — in
        the server pane, if it's on the server connected to."""
        job = self.manager.find(job_id)
        if job is None:
            return
        # A transfer queued before transfers knew their server is this one's.
        theirs = job.server_key if (job.host or job.protocol) else self._current_server_key()
        if theirs != self._current_server_key():
            self._flash(f"That's on {_shown_name(job.host)}. Connect to it to see it.")
            return
        self._show_on_server(job.remote_path)

    # ---- downloading -----------------------------------------------------------
    def _download_shortcut(self) -> None:
        if self.download_bar.download_button.isEnabled():
            self._download_selected()

    def _download_selected(self) -> None:
        self._download(self.browser.selected_entries())

    def _on_download_dropped(self, data: bytes) -> None:
        """Server items dropped on "This computer": download them into its folder."""
        try:
            entries = parse_remote_entries(data)
        except ValueError as exc:
            log.info("ignoring a drop: %s", exc)
            self._flash("That can't be downloaded from here.", "warning")
            return
        if not self.backend.is_connected:
            self._flash("Connect to the server to download.", "warning")
            return
        self._download(entries)

    def _destination(self) -> str:
        return self.local_pane.current_folder() or self.download_bar.picker.destination()

    def _download(self, entries: list) -> None:
        if not entries or not self.backend.is_connected:
            return
        # Defence in depth: the browser only lists safe names, but a name that
        # could become a bad local file name or script line never gets queued.
        safe: list[RemoteEntry] = []
        refused: list[RemoteEntry] = []
        for e in entries:
            ok = is_safe_remote_name(e.name) and not has_control_chars(e.path) \
                and not has_direction_override(e.path)
            (safe if ok else refused).append(e)
        entries = safe
        notes: list[str] = []
        if refused:
            what = (f"“{_shown_name(refused[0].name)}”" if len(refused) == 1
                    else f"{len(refused)} items")
            notes.append(f"Skipped {what}: the name has characters that can't be "
                         "saved safely on this computer.")
        if not entries:
            self._flash(" ".join(notes), "warning")
            return
        destination = self._destination()
        if not destination:
            self._flash("Open a folder in “This computer” to download into.", "warning")
            return
        if self.download_bar.picker.destination() != destination:
            self.download_bar.picker.set_destination(destination)
        drive = not_answering(destination)
        if drive:
            self._flash(f"{_shown_name(drive)} isn't answering right now. Check that it's "
                        "connected, or open another folder in “This computer”.", "warning")
            return
        drive = missing_drive(destination)
        if drive:
            self._flash(f"{drive} isn't plugged in right now. Plug it in, or open another "
                        "folder in “This computer”.", "warning")
            return
        try:
            Path(destination).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            log.warning("cannot use %s: %s", destination, exc)
            self._flash(f"Couldn't save to {_shown_name(destination)}. Open another folder in "
                        "“This computer”.", "warning")
            return
        self.settings.remember_destination(destination)
        self.settings.save()
        self.download_bar.picker.set_recent(self.settings.recent_destinations)
        self.local_pane.set_recent(self.settings.recent_destinations)

        here = self._current_server_key()
        # Every server shares the same local namespace. Only the same
        # server's jobs can be resumed, even when two remote paths match.
        # A finished download is done with: its item can be downloaded again,
        # and its name is free once the file has gone (what is still in the
        # folder is never overwritten: free_local_name looks there).
        taken = _TakenNames(destination)
        previous = {}
        for job in self.manager.jobs:
            if not job.is_upload and job.destination == destination \
                    and job.phase is not Phase.DONE:
                taken.add(_local_name(job))
                if getattr(job, "server_key", here) == here:
                    previous.setdefault(job.remote_path, job)
        already: list[str] = []
        renamed_here: list[tuple[str, str]] = []     # the name is already in the folder
        renamed_taken: list[tuple[str, str]] = []    # another download will have the name
        for entry in entries:
            existing = previous.get(entry.path)
            if existing is not None:
                # The same item to the same folder: this app's own download.
                if existing.phase in (Phase.FAILED, Phase.PAUSED, Phase.CANCELLED):
                    self.manager.enqueue_again(existing.id)     # carry on, don't duplicate
                else:
                    already.append(entry.name)
                continue
            # Never overwrite something already there: save beside it instead.
            local = free_local_name(destination, entry.name, entry.is_dir, taken)
            if local != entry.name:
                on_disk = os.path.lexists(os.path.join(destination, entry.name))
                (renamed_here if on_disk else renamed_taken).append((entry.name, local))
            taken.add(local)
            known = self._sizes.get(entry.path) if entry.is_dir else entry.size
            extra = {"local_name": local} if local != entry.name else {}
            job = self.manager.add(entry.name, entry.path, entry.is_dir,
                                   destination, total_bytes=known or 0, **extra)
            if not known:
                self.manager.request_size(job, self.backend)
        if already:
            names = (_shown_name(already[0]) if len(already) == 1
                     else f"{len(already)} items")
            notes.append(f"Already in Transfers: {names}.")
        notes.extend(renamed_notes(renamed_here, renamed_taken, destination))
        if notes:
            self._flash(" ".join(notes), "warning" if refused else "info")
        self.browser.clear_selection()

    # ---- uploading -------------------------------------------------------------
    def _upload_shortcut(self) -> None:
        if self.local_pane.action_bar.upload_button.isEnabled():
            self._upload_from_pane(self.local_pane.ticked_paths())

    def _upload_from_pane(self, paths: list) -> None:
        """Upload in "This computer" (or Ctrl+U): into the server folder open."""
        self._upload(paths, self.browser.current_path(), from_pane=True)

    def _on_upload_dropped(self, paths: list, folder: str) -> None:
        """Files dropped on the server list, a folder, the tree or a crumb."""
        self._upload(paths, folder)

    def _upload(self, paths: list, folder: str, from_pane: bool = False) -> None:
        """Queue uploads of local `paths` into the server `folder`, asking
        first about every name that is already there."""
        if not paths:
            return
        if not self.backend.is_connected:
            self._flash("Connect to the server to upload.", "warning")
            return
        folder = _norm_remote(folder)
        if not folder or has_control_chars(folder) or has_direction_override(folder) \
                or any(not is_safe_remote_name(p) for p in folder.strip("/").split("/") if p):
            self._flash("Open a folder on the server to upload into.", "warning")
            return
        items: list[_UploadItem] = []
        refused: list[str] = []
        gone: list[str] = []
        silent: list[tuple[str, str]] = []         # (name, its drive): not answering
        drives: dict[str, str] = {}                # folder -> its drive, if that is silent
        seen: set[str] = set()
        for raw in paths:
            if not isinstance(raw, str) or not os.path.isabs(raw):
                continue
            local = os.path.normpath(raw)
            name = os.path.basename(local)
            if not upload_names_ok(local, posixpath.join(folder, name or "x")):
                refused.append(name or local)
                continue
            if local in seen:
                continue
            seen.add(local)
            within = os.path.dirname(local)
            if within not in drives:
                drives[within] = not_answering(local)
            if drives[within]:
                silent.append((name, drives[within]))
                continue
            try:
                st = os.lstat(local)
            except OSError:
                gone.append(name)
                continue
            items.append(_UploadItem(local, name, stat.S_ISDIR(st.st_mode)))
        notes: list[str] = []
        if refused:
            what = (f"“{_shown_name(refused[0])}”" if len(refused) == 1
                    else f"{len(refused)} items")
            notes.append(f"Skipped {what}: the name has characters that can't be "
                         "uploaded safely.")
        if gone:
            what = f"“{_shown_name(gone[0])}”" if len(gone) == 1 else f"{len(gone)} items"
            notes.append(f"Skipped {what}: no longer on this computer.")
        if silent:
            what = f"“{_shown_name(silent[0][0])}”" if len(silent) == 1 else f"{len(silent)} items"
            notes.append(f"Skipped {what}: {_shown_name(silent[0][1])} isn't answering right "
                         "now. Check that it's connected.")
        if not items:
            self._flash(" ".join(notes) or "Nothing to upload.", "warning")
            return
        # What's in the folder already decides what needs asking about.
        listing = self.backend.cached(folder)
        if listing is None:
            self._waiting_uploads.append(_WaitingUpload(folder, items, notes, from_pane))
            self.backend.list_dir(folder, False)      # continues in _continue_uploads
            return
        self._queue_uploads(folder, items, listing, notes, from_pane)

    def _continue_uploads(self, listing: Listing) -> None:
        path = _norm_remote(listing.path) or "/"
        ready = [w for w in self._waiting_uploads if w.folder == path]
        if not ready:
            return
        self._waiting_uploads = [w for w in self._waiting_uploads if w.folder != path]
        for w in ready:
            self._queue_uploads(w.folder, w.items, listing, w.notes, w.from_pane)

    def _uploads_blocked(self, path: str, message: str) -> None:
        """The folder to upload into couldn't be looked at: say so, queue nothing."""
        path = _norm_remote(path) or "/"
        blocked = [w for w in self._waiting_uploads if w.folder == path]
        if not blocked:
            return
        self._waiting_uploads = [w for w in self._waiting_uploads if w.folder != path]
        n = sum(len(w.items) for w in blocked)
        what = "it" if n == 1 else "them"
        self._flash(f"Couldn't look in {_shown_name(path)} on the server, so nothing was "
                    f"uploaded ({friendly_listing_error(message)}). Try again once you can "
                    f"open that folder, or upload {what} somewhere else.", "warning", seconds=10)

    def _drop_waiting_uploads(self) -> None:
        if self._waiting_uploads:
            self._waiting_uploads.clear()
            self._flash("The connection ended before the upload could start. Connect "
                        "again, then upload once more.", "warning", seconds=10)

    def _ask_conflict(self, item: _UploadItem, folder: str, kept: str, others: int,
                      can_replace: bool, existing=None) -> tuple[str, bool]:
        """Replace / Keep both / Skip for one name already on the server,
        with the facts of both: `existing` is the server's entry (size,
        date), item.local the one on this computer."""
        dialog = ConflictDialog(item.name, folder, item.is_dir, kept, others=others,
                                can_replace=can_replace, parent=self, on_server=existing,
                                on_this_computer=item.local)
        dialog.exec()
        choice, rest = dialog.choice(), dialog.apply_to_rest()
        let_go(dialog)
        return choice, rest

    def _queue_uploads(self, folder: str, items: list, listing: Listing, notes: list,
                       from_pane: bool) -> None:
        on_server = {e.name: e for e in listing.entries}
        here = self._current_server_key()
        previous = {}
        taken = set(on_server)
        claimed = set()               # names other uploads into this folder will write to
        for job in self.manager.jobs:
            if job.is_upload and job.destination == folder and getattr(job, "server_key", here) == here:
                if job.phase is not Phase.DONE:
                    previous.setdefault(job.local_source, job)
                if not job.phase.is_terminal:
                    claimed.add(posixpath.basename(job.remote_path))
        taken |= claimed
        remembered = ""
        moved_aside: list[tuple[str, str]] = []    # renamed without asking (see below)
        already: list[str] = []
        for i, item in enumerate(items):
            existing = previous.get(item.local)
            if existing is not None:
                if existing.phase in (Phase.FAILED, Phase.PAUSED, Phase.CANCELLED):
                    self.manager.enqueue_again(existing.id)     # carry on, don't duplicate
                else:
                    already.append(item.name)
                continue
            name, overwrite = item.name, False
            if item.name in claimed and not (item.name in on_server and remembered == SKIP):
                # Another upload into this folder (in this batch, or queued
                # earlier) will have the name, whether or not something on
                # the server has it now: this one goes beside it.
                name = free_name(item.name, item.is_dir, taken)
                moved_aside.append((item.name, name))
            elif item.name in on_server:
                can_replace = on_server[item.name].is_dir == item.is_dir
                kept = free_name(item.name, item.is_dir, taken)
                choice = remembered
                if choice == REPLACE and not can_replace:
                    choice = ""                  # nothing to replace: ask about this one
                if not choice:
                    # How many more would be asked about after this one.
                    others = len({it.name for it in items[i + 1:]
                                  if it.name in on_server and it.name not in claimed
                                  and it.local not in previous} - {item.name})
                    choice, rest = self._ask_conflict(item, folder, kept, others,
                                                      can_replace, on_server[item.name])
                    if rest:
                        remembered = choice
                if choice == SKIP:
                    continue
                if choice == REPLACE and can_replace:
                    overwrite = True
                else:
                    name = kept               # Keep both, as asked
            taken.add(name)
            claimed.add(name)
            self.manager.add_upload(item.local, posixpath.join(folder, name), item.is_dir,
                                    overwrite=overwrite)
        if already:
            names = f"“{_shown_name(already[0])}”" if len(already) == 1 else f"{len(already)} items"
            notes.append(f"Already in Transfers: {names}.")
        if len(moved_aside) == 1:
            notes.append(f"Another upload is already called “{_shown_name(moved_aside[0][0])}”, "
                         f"so this one goes up as “{_shown_name(moved_aside[0][1])}”.")
        elif moved_aside:
            notes.append(f"{len(moved_aside)} items go up under new names: other uploads "
                         "into that folder already use theirs.")
        if notes:
            self._flash(" ".join(notes), "info")
        if from_pane:
            self.local_pane.clear_ticks()

    def _refresh_uploaded_folders(self) -> None:
        folders, self._refresh_after_upload = self._refresh_after_upload, set()
        current = self.browser.current_path()
        if current in folders and self.backend.is_connected:
            self.browser.refresh()

    # ---- new folder, rename, delete on the server -----------------------------------
    def server_busy_reason(self, path: str) -> str:
        """Why the server item `path` can't be renamed or deleted right now
        ("" when it can): a transfer for this server is moving it, or
        something in it, or the folder it is in; or it is being deleted."""
        path = _norm_remote(path)
        if not path:
            return ""
        here = self._current_server_key()
        for job in self.manager.jobs:
            if job.phase not in _SERVER_BUSY:
                continue
            # A transfer queued before transfers knew their server is this one's.
            theirs = job.server_key if (job.host or job.protocol) else here
            if theirs != here:
                continue
            reason = busy_reason(path, _norm_remote(job.remote_path))
            if reason:
                return reason
        return self._being_deleted(path)

    def _being_deleted(self, path: str) -> str:
        """Why nothing may be done to `path` (it, a folder above it or
        something in it is being deleted), or ""."""
        for op, paths in self._server_ops:
            if op != remote_ops.OP_DELETE:
                continue
            for gone in paths:
                if _under(path, gone) or _under(gone, path):
                    return (f"“{_shown_name(posixpath.basename(path) or path)}” is being "
                            "deleted. Wait for that to finish.")
        return ""

    def local_busy_reason(self, local_path: str) -> str:
        """For "This computer": why `local_path` can't be renamed or deleted
        right now ("" when it can): an unfinished download is writing it (or
        into it, or it is a folder holding what one writes), or an upload is
        sending it (or something in it)."""
        if not isinstance(local_path, str) or not os.path.isabs(local_path):
            return ""
        path = os.path.normpath(local_path)
        for job in self.manager.jobs:
            if job.phase not in _LOCAL_BUSY:
                continue
            if job.is_upload:
                busy = [job.local_source]
            else:
                busy = [str(job.final_payload)]
                if job.use_staging and job.staging_root:
                    busy.append(str(job.staged_payload))
            for one in busy:
                if one and os.path.isabs(one):
                    reason = busy_reason(path, os.path.normpath(one))
                    if reason:
                        return reason
        return ""

    def _on_pane_message(self, text: str, kind: str = "info") -> None:
        """A notice from "This computer" (what it did, or why it couldn't)."""
        self._flash(str(text), kind if kind in ("info", "warning", "danger") else "info")

    def _names_in(self, folder: str) -> set[str]:
        """The names the server folder holds, as last listed (empty when it
        hasn't been: the server refuses a taken name anyway)."""
        listing = self.backend.cached(folder)
        return {e.name for e in listing.entries} if listing is not None else set()

    def _ask_name(self, *, title: str, heading: str, folder: str, ok_text: str, name: str,
                  current: str = "", is_dir: bool = True,
                  icon_names: tuple[str, ...] = ("folder-new", "folder")) -> str | None:
        """New folder… / Rename…: the name typed, or None (a separate step,
        so tests can stand in)."""
        dialog = NameDialog(title=title, heading=heading, ok_text=ok_text, name=name,
                            where=f"In {_shown_name(folder, 72)} on the server",
                            taken=self._names_in(folder), current=current, is_dir=is_dir,
                            icon_names=icon_names, parent=self)
        accepted = dialog.exec() == NameDialog.Accepted
        value = dialog.value()
        let_go(dialog)
        return value if accepted and value else None

    def _ask_delete(self, entries: list) -> bool:
        """The delete question; True to delete (a separate step, so tests can
        stand in)."""
        dialog = DeleteDialog([(e.name, e.is_dir) for e in entries], parent=self)
        accepted = dialog.exec() == DeleteDialog.Accepted
        let_go(dialog)
        return accepted

    def _send_server_op(self, op: str, paths: list[str]) -> None:
        self._server_ops.append((op, list(paths)))
        if op == remote_ops.OP_MKDIR:
            self.backend.make_folder(paths[0])
        elif op == remote_ops.OP_RENAME:
            self.backend.rename(paths[0], posixpath.basename(paths[1]))
        else:
            self.backend.delete(paths)

    def _new_server_folder(self, folder: str) -> None:
        """New folder… (Ctrl+Shift+N) in the server folder `folder`."""
        folder = _norm_remote(folder)
        if not folder:
            return
        if not self.backend.is_connected:
            self._flash("Connect to the server to make a folder there.", "warning")
            return
        reason = self._being_deleted(folder)
        if reason:
            self._flash(reason, "warning")
            return
        taken = self._names_in(folder)
        name = self._ask_name(title="New folder", heading="New folder", folder=folder,
                              ok_text="Make folder",
                              name=free_name(NEW_FOLDER_NAME, True, taken))
        if name is None or not self.backend.is_connected:
            return
        self._send_server_op(remote_ops.OP_MKDIR, [posixpath.join(folder, name)])

    def _rename_on_server(self, entry) -> None:
        """Rename… (F2) for one server item."""
        path = _norm_remote(getattr(entry, "path", ""))
        if not path or path == "/":
            return
        if not self.backend.is_connected:
            self._flash("Connect to the server to rename things there.", "warning")
            return
        reason = self.server_busy_reason(path)
        if reason:
            self._flash(reason, "warning")
            return
        old = posixpath.basename(path)
        folder = posixpath.dirname(path) or "/"
        name = self._ask_name(title="Rename", heading=f"Rename “{_shown_name(old, 60)}”",
                              folder=folder, ok_text="Rename", name=old, current=old,
                              is_dir=bool(entry.is_dir),
                              icon_names=("edit-rename", "document-edit"))
        if name is None or name == old or not self.backend.is_connected:
            return
        self._send_server_op(remote_ops.OP_RENAME, [path, posixpath.join(folder, name)])

    def _delete_on_server(self, entries: list) -> None:
        """Delete… (the Delete key): asks first, always; never something a
        transfer is using."""
        chosen = [e for e in entries if _norm_remote(getattr(e, "path", "")) not in ("", "/")]
        if not chosen:
            return
        if not self.backend.is_connected:
            self._flash("Connect to the server to delete things there.", "warning")
            return
        for entry in chosen:
            reason = self.server_busy_reason(entry.path)
            if reason:
                self._flash(reason, "warning")
                return
        if not self._ask_delete(chosen) or not self.backend.is_connected:
            return
        paths = [_norm_remote(e.path) for e in chosen]
        self._send_server_op(remote_ops.OP_DELETE, paths)
        self._flash(f"Deleting {what_items([e.name for e in chosen])} from the server…",
                    seconds=3600)

    def _forget_changed_sizes(self, path: str) -> None:
        """`path` changed or went: its measured size, those inside it and
        its folders' totals are out of date (ticked ones are measured again)."""
        self._forget_sizes(path)
        above = _ancestors(posixpath.dirname(path) or "/")
        for folder in above:
            self._sizes.pop(folder, None)
        self.browser.forget_size_of(above)
        self.download_bar.set_selection(self._selection, self._sizes)

    def _on_file_op_done(self, op: str, paths: list, message: str) -> None:
        """A new folder, a rename or a delete was answered: say how it went,
        and show the server as it is now."""
        entry = (op, list(paths))
        if entry not in self._server_ops:
            return                          # asked before a switch of server: not this one's
        self._server_ops.remove(entry)
        connected = self.backend.is_connected
        if op == remote_ops.OP_DELETE:
            gone = [_norm_remote(p) for p in paths if _norm_remote(p)]
            if not message:
                self.browser.forget_deleted(gone)
                self._flash(f"Deleted {what_items([posixpath.basename(p) for p in gone])} "
                            "from the server")
            else:
                self._flash(message, "warning", seconds=12)
            for path in gone:
                self._forget_changed_sizes(path)
            self.browser.refresh_folders({posixpath.dirname(p) or "/" for p in gone})
            current = self.browser.current_path()
            inside = [p for p in gone if _under(current, p)]
            if inside and connected:
                # The folder on screen was deleted (or something above it):
                # its folder, if that still stands.
                self.browser.open_folder(posixpath.dirname(min(inside, key=len)) or "/")
        elif op == remote_ops.OP_MKDIR and paths:
            path = _norm_remote(paths[0])
            if message:
                self._flash(message, "warning", seconds=10)
            elif path:
                self.browser.select_when_listed(path)
            if path:
                self.browser.refresh_folders([posixpath.dirname(path) or "/"])
        elif op == remote_ops.OP_RENAME and len(paths) == 2:
            old, new = _norm_remote(paths[0]), _norm_remote(paths[1])
            if not old or not new:
                return
            if message:
                self._flash(message, "warning", seconds=10)
            else:
                self.browser.move_ticks(old, new)
            self._forget_changed_sizes(old)
            self.browser.refresh_folders([posixpath.dirname(old) or "/"])
            current = self.browser.current_path()
            if not message and _under(current, old) and connected:
                self.browser.open_folder(new + current[len(old):])
            elif not message:
                self.browser.select_when_listed(new)
        self._sync_upload_target()

    # ---- transfers ---------------------------------------------------------------
    def _show_details(self, job_id: str) -> None:
        job = self.manager.find(job_id)
        if job is not None:
            # Details passes the job id along, as the Transfers list does.
            dialog = DetailsDialog(job, self, manager=self.manager, on_sign_in=self._reenter_password,
                                   on_show_on_server=self._show_job_on_server,
                                   server_of=self._server_of,
                                   on_switch_server=self._switch_to_server_of)
            dialog.exec()
            let_go(dialog)

    def _saved_server_of(self, job) -> str:
        """The id of the saved server a transfer is for ("": not saved)."""
        return next((e["id"] for e in self.settings.servers
                     if server_key(e["protocol"], e["host"], e["port"], e["user"])
                     == job.server_key), "")

    def _server_of(self, job) -> str:
        """Where a transfer's server is: "here" (the one in use), "saved"
        (another saved one) or "gone" (no longer saved)."""
        # A transfer queued before transfers knew their server is this one's.
        if not (job.host or job.protocol) or job.server_key == self._current_server_key():
            return "here"
        return "saved" if self._saved_server_of(job) else "gone"

    def _switch_to_server_of(self, job_id: str) -> bool:
        """Details' "Switch server": sign in to the server a transfer is for.
        False when that can't be done (any more)."""
        job = self.manager.find(job_id)
        server_id = self._saved_server_of(job) if job is not None else ""
        if not server_id:
            return False
        self._switch_server(server_id)
        return True

    def _on_schedule_reached(self, waiting: int) -> None:
        """The time set with "Start later…" has come: say so once."""
        if waiting and self.settings.notifications:
            notify.notify("Starting the waiting transfers",
                          f"It's the time you set: {waiting} waiting transfer"
                          f"{'s are' if waiting != 1 else ' is'} starting.",
                          icon="chronometer")

    def _on_job_finished(self, job_id: str, ok: bool, message: str) -> None:
        job = self.manager.find(job_id)
        if job is None:
            return
        if ok and job.is_upload and job.server_key == self._current_server_key():
            # The folder it went into has changed: never show the old listing.
            folder = _norm_remote(job.destination) or "/"
            self.backend.invalidate(folder)
            for path in _ancestors(folder):
                self._sizes.pop(path, None)
            self.browser.forget_sizes(folder)
            self._refresh_after_upload.add(folder)
            self._upload_refresh_timer.start()
        if not self.settings.notifications:
            return
        # The name as the Transfers list shows it: a renamed download by the
        # name it was saved under ("Movie (2).mkv").
        name = list_name(job)
        if ok and job.is_upload:
            notify.notify("Upload finished", f"{name}\nUploaded to {job.destination} "
                          "on the server", icon="folder-upload")
        elif ok:
            where = describe(job.destination).title
            notify.notify("Download finished", f"{name}\nSaved to {where}",
                          icon="folder-download")
        else:
            headline, advice = friendly_job_error(job)
            notify.notify("Couldn't upload" if job.is_upload else "Couldn't download",
                          f"{name}\n{headline}. {advice}", urgency="critical", icon="dialog-error")

    def _update_title(self) -> None:
        """Overall progress in the title, so the taskbar shows it."""
        active = [j for j in self.manager.jobs
                  if j.phase is Phase.DOWNLOADING and j.total_bytes]
        if not active:
            self.setWindowTitle(APP_TITLE)
            return
        done = sum(min(j.done_bytes, j.total_bytes) for j in active)
        total = sum(j.total_bytes for j in active)
        self.setWindowTitle(f"{int(done / total * 100)}% · {APP_TITLE}")

    # ---- dialogs -----------------------------------------------------------------
    def _connection_details(self) -> tuple:
        s = self.settings
        return (s.protocol, s.host, s.user, int(s.port), s.remote_root)

    def _edit_connection(self, first_run: bool = False) -> None:
        dialog = SetupWizard(self.settings, self, first_run=first_run)
        try:
            if dialog.exec() != SetupWizard.Accepted:
                if first_run:
                    self.header.set_state("idle", "Not set up yet", offer_action=False)
                return
            before = self._connection_details()
            dialog.apply_to(self.settings)
        finally:
            let_go(dialog)
        self.settings.sync_current_server()
        self.settings.save()
        self._apply_connection(before)

    def _apply_connection(self, before: tuple) -> None:
        """The connection fields changed (edited, or another server picked):
        forget the old server if it was another one, then connect."""
        if self._connection_details() != before:
            self._server_changed()
        self._use_backend_for(self.settings.protocol)
        self.header.set_state("idle", self._who(), offer_action=False)
        self.header.set_switchable(self.settings.is_configured or bool(self.settings.servers))
        self._update_server_title()
        if self.settings.is_configured:
            self._disconnect_backend()
            self._auto_reconnects = 0
            self._begin_connect()

    # ---- saved servers -------------------------------------------------------------
    def _rebuild_servers_menu(self) -> None:
        m = self.servers_menu
        m.clear()
        group = self._server_group
        for entry in self.settings.servers:
            act = m.addAction(server_label(entry).replace("&", "&&"))
            act.setCheckable(True)
            act.setChecked(entry["id"] == self.settings.current_server)
            act.setToolTip(plain_tooltip(server_detail(entry)))
            act.setData(entry["id"])
            act.triggered.connect(lambda _on=False, sid=entry["id"]: self._switch_server(sid))
            group.addAction(act)
        if not self.settings.servers:
            m.addAction("No servers yet").setEnabled(False)
        m.addSeparator()
        m.addAction(icon("list-add", "document-new"), "Add a server…", self._add_server)
        m.addAction(icon("configure", "document-edit"), "Edit servers…", self._edit_servers)

    def _show_servers_menu(self) -> None:
        sub = self.header.switcher
        self.servers_menu.popup(sub.mapToGlobal(sub.rect().bottomLeft()))

    def _switch_server(self, server_id: str) -> None:
        s = self.settings
        if server_id == s.current_server and s.is_configured:
            if not self.backend.is_connected:
                self._connect_clicked()
            return
        before = self._connection_details()
        if not s.use_server(server_id):
            return
        s.save()
        self._apply_connection(before)

    def _add_server(self) -> None:
        draft = Settings()               # the defaults: nothing read from disk
        dialog = SetupWizard(draft, self)
        try:
            if dialog.exec() != SetupWizard.Accepted:
                return
            dialog.apply_to(draft)
        finally:
            let_go(dialog)
        if not draft.is_configured:
            return
        server_id = self.settings.add_server(draft.connection_fields())
        self.settings.save()
        self._switch_server(server_id)
        if self._servers_dialog is not None:
            self._servers_dialog.refresh()

    def _transfers_for(self, entry: dict) -> int:
        key = server_key(entry["protocol"], entry["host"], entry["port"], entry["user"])
        return sum(1 for j in self.manager.jobs
                   if not j.phase.is_terminal and getattr(j, "server_key", None) == key)

    def _edit_servers(self) -> None:
        dialog = ServersDialog(self.settings, self, transfers_for=self._transfers_for)
        self._servers_dialog = dialog
        dialog.connect_requested.connect(lambda sid: (self._switch_server(sid), dialog.refresh()))
        dialog.change_requested.connect(lambda sid: (self._change_server(sid), dialog.refresh()))
        dialog.remove_requested.connect(lambda sid: (self._forget_server(sid), dialog.refresh()))
        dialog.add_requested.connect(self._add_server)
        dialog.renamed.connect(lambda _sid: self.header.set_state(
            "connected" if self.backend.is_connected else "idle", self._who(),
            offer_action=False))
        try:
            dialog.exec()
        finally:
            self._servers_dialog = None
            let_go(dialog)

    def _change_server(self, server_id: str) -> None:
        s = self.settings
        entry = s.server(server_id)
        if entry is None:
            return
        draft = Settings()
        for name in SERVER_FIELDS:
            setattr(draft, name, entry[name])
        dialog = SetupWizard(draft, self)
        try:
            if dialog.exec() != SetupWizard.Accepted:
                return
            dialog.apply_to(draft)
        finally:
            let_go(dialog)
        if not draft.is_configured:
            return
        if server_id == s.current_server:
            before = self._connection_details()
            s.update_server(server_id, draft.connection_fields())
            s.sync_current_server()
            s.save()
            self._apply_connection(before)
            return
        twin = s.find_server(draft.connection_fields())
        if twin is not None and twin["id"] != server_id:
            s.remove_server(server_id)           # now the same as another saved one
        else:
            s.update_server(server_id, draft.connection_fields())
        s.save()

    def _forget_server(self, server_id: str) -> None:
        """Forget a saved server and, unless another saved server signs in as
        the same account, its saved password."""
        s = self.settings
        was_current = server_id == s.current_server
        before = self._connection_details()
        entry = s.remove_server(server_id)
        if entry is None:
            return
        if not s.account_in_use(entry["host"], entry["user"], int(entry["port"])):
            self._keyring.clear(entry["host"], entry["user"], int(entry["port"]))
        if not was_current:
            s.save()
            return
        if s.servers:
            s.use_server(s.servers[0]["id"])
            s.save()
            self._apply_connection(before)
            return
        s.save()
        self._server_changed()
        self._disconnect_backend()
        self._hide_problem()                     # its buttons were about that server
        self._set_connected(False)
        self.header.set_state("idle", self._who(), offer_action=True)
        self.header.set_switchable(False)

    def _server_changed(self) -> None:
        """Another server (or another account or start folder on it): nothing
        of the old one may carry over.  Its password is forgotten first, so a
        queued transfer can never be handed to the wrong server."""
        self._password = None
        self.manager.set_password(None)
        self._cancel_pending_sign_in()
        self._save_password_once_connected = False
        self._waiting_uploads.clear()
        self._refresh_after_upload.clear()
        self._server_ops.clear()            # their answers are about the old server
        self._news.stop(new_server=True)
        self._abandon_sizing()
        self.backend.invalidate()
        self.browser.reset()
        self._forget_sizes()
        self._sync_upload_target()

    def _use_backend_for(self, protocol: str) -> None:
        """Switch to the browsing connection for `protocol` if it differs."""
        if protocol == self._backend_protocol:
            return
        old, old_news = self.backend, self._news
        self.backend = make_backend(protocol, self)
        self._backend_protocol = protocol
        self._news = _BackendNews(self.backend, self)
        try:
            old.shutdown()
        except Exception:  # noqa: BLE001 - the new connection must still work
            log.exception("closing the old connection failed")
        old_news.deleteLater()
        old.deleteLater()

    def _edit_settings(self, open_advanced: bool = False) -> None:
        dialog = SettingsDialog(self.settings, self, on_change_connection=self._edit_connection,
                                open_advanced=open_advanced)
        result = dialog.exec()
        let_go(dialog)
        if result != SettingsDialog.Accepted:
            self._sync_appearance_menu()
            return
        dialog.apply_to(self.settings)
        self.settings.save()
        self._sync_appearance_menu()
        self.download_bar.picker.set_staging_dir(self.settings.staging_dir)
        self.download_bar.set_concurrent_jobs(int(self.settings.concurrent_jobs))

    def _about(self) -> None:
        dialog = AboutDialog(self)
        dialog.exec()
        let_go(dialog)

    # ---- geometry / lifecycle ------------------------------------------------------
    def _restore_geometry(self) -> None:
        s = self.settings
        if s.file_columns:
            self.browser.table.restore_column_state(s.file_columns)
        if s.local_columns:
            self.local_pane.restore_header_state(s.local_columns)
        if s.download_columns:
            self.downloads.restore_header_state(s.download_columns)
        if s.browser_split:
            self.browser.restore_split_state(s.browser_split)
        self.browser.set_show_hidden(bool(s.show_hidden))
        self.browser.set_tree_wanted(bool(s.show_server_tree))
        self.local_pane.set_show_hidden(bool(s.local_show_hidden))
        if s.window_geometry:
            try:
                self.restoreGeometry(QByteArray.fromBase64(s.window_geometry.encode()))
            except (ValueError, TypeError):
                pass
        # A splitter the person moved comes back as they left it; one they
        # never touched shares the window by need (what an older version
        # saved for it is not their choice).
        if not (self._panes_moved and s.pane_split
                and self._restore_splitter(self.panes, s.pane_split)):
            self._panes_moved = False
            QTimer.singleShot(0, self._initial_panes)
        if not (self._split_moved and s.splitter_state
                and self._restore_splitter(self.split, s.splitter_state)):
            self._split_moved = False
            QTimer.singleShot(0, self._initial_split)

    @staticmethod
    def _restore_splitter(splitter: QSplitter, state: str) -> bool:
        # The saved state carries the handle's width and the direction too
        # (an earlier version's were others): only the shares are wanted.
        way = splitter.orientation()
        try:
            return bool(splitter.restoreState(QByteArray.fromBase64(state.encode())))
        except (ValueError, TypeError):
            return False
        finally:
            splitter.setOrientation(way)
            splitter.setHandleWidth(HANDLE)
            splitter.setChildrenCollapsible(False)

    # ---- the window's shape --------------------------------------------------------
    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        if hasattr(self, "arrangement"):
            self._arrange()

    def _arrange(self) -> None:
        """Follow the window's shape (arrangement_for).  Each arrangement
        keeps its own shares, so passing through another one (a window
        snapped narrow and back) changes nothing."""
        want = arrangement_for(self.width(), self.height())
        if want == self.arrangement:
            return
        self._shares[self.arrangement] = (self._encoded(self.panes), self._encoded(self.split))
        self.arrangement = want
        self.panes.setOrientation(Qt.Vertical if want == "stacked" else Qt.Horizontal)
        self.split.setOrientation(Qt.Horizontal if want == "low" else Qt.Vertical)
        self._limit_parts()
        self._show_parts()
        self._transfers_rows = None
        # Shares the person set come back; the others are worked out afresh.
        panes, split = self._shares.get(want, ("", ""))
        if not (self._was_moved("panes") and self._restore_splitter(self.panes, panes)):
            self._initial_panes()
        if not (self._was_moved("split") and self._restore_splitter(self.split, split)):
            self._initial_split()

    def _was_moved(self, which: str) -> bool:
        """Did the person move this splitter in the arrangement shown now?"""
        if self.arrangement == "wide":           # remembered between runs
            return self._panes_moved if which == "panes" else self._split_moved
        return (self.arrangement, which) in self._moved_elsewhere

    def _limit_parts(self) -> None:
        """The least each part is dragged or squeezed down to."""
        side_by_side = self.arrangement in ("wide", "low")
        line = theme.list_row_height()
        few = theme.control_height() * 2 + 5 * line
        self._left.setMinimumSize(LOCAL_MIN_W if side_by_side else 0,
                                  few if self.arrangement == "stacked" else 0)
        self._right.setMinimumSize(SERVER_MIN_W if side_by_side else 0,
                                   few if self.arrangement == "stacked" else 0)
        self._top.setMinimumHeight(0 if self.arrangement == "single" else few)
        self._bottom.setMinimumWidth(320 if self.arrangement == "low" else 0)

    def _show_parts(self) -> None:
        """All three, or in a small window the one its tab picks."""
        single = self.arrangement == "single"
        self.tabs.setVisible(single)
        part = self.tabs.current() if single else ""
        self._left.setVisible(part in ("", "local"))
        self._right.setVisible(part in ("", "server"))
        self._top.setVisible(part != "transfers")
        self._bottom.setVisible(part in ("", "transfers"))

    def _show_part(self, key: str) -> None:
        """Bring a part into view where only one is shown."""
        self.tabs.set_current(key)
        if self.arrangement == "single":
            self._show_parts()

    def _initial_split(self) -> None:
        """Until the person moves it, Transfers is as tall as what is in it:
        its title and one line while empty, then a row more for each transfer,
        up to TRANSFERS_SHARE of the height.  It grows but never shrinks under
        the pointer as transfers are cleared, until it is empty again."""
        self._transfers_rows = -1
        self._size_transfers()

    def _transfers_height_small(self) -> int:
        """The Transfers list's title and its one-line empty state."""
        return max(self._bottom.minimumHeight(), self._bottom.minimumSizeHint().height())

    def _size_transfers(self) -> None:
        if self._was_moved("split"):
            return
        jobs = len(self.manager.jobs)
        rows = max(TRANSFERS_ROWS, jobs, self._transfers_rows or 0) if jobs else 0
        if rows == self._transfers_rows:
            return
        self._transfers_rows = rows
        across = self.arrangement == "low"
        total = sum(self.split.sizes()) or max(
            self.split.width() if across else self.split.height(), 600)
        share = round(total * TRANSFERS_SHARE)
        # +1 row: the column titles
        fits = self._transfers_height_small() + ((rows + 1) * theme.list_row_height()
                                                 if rows else 0)
        follow = across or fits >= share
        low = share if follow else fits
        self.split.setSizes([total - low, low])
        self._stretch_split(follow)

    def _stretch_split(self, follow: bool) -> None:
        """A taller window gives both parts their share of the extra height
        (follow), or all of it to the panes: Transfers fits as it is."""
        share = round(100 * TRANSFERS_SHARE)
        self.split.setStretchFactor(0, 100 - share if follow else 1)
        self.split.setStretchFactor(1, share if follow else 0)

    def _on_transfers_changed(self, *_args) -> None:
        self.tabs.set_transfers(self._jobs_running())
        if self._transfers_rows is not None:
            self._size_transfers()

    # Only the usual arrangement's shares are the person's choice to remember
    # between runs; the others keep theirs until the app closes.
    def _on_split_moved(self, *_args) -> None:
        self._transfers_rows = None             # theirs from here on
        self._stretch_split(True)
        if self.arrangement == "wide":
            self._split_moved = True
        else:
            self._moved_elsewhere.add((self.arrangement, "split"))

    def _on_panes_moved(self, *_args) -> None:
        if self.arrangement == "wide":
            self._panes_moved = True
        else:
            self._moved_elsewhere.add((self.arrangement, "panes"))

    def _initial_panes(self) -> None:
        """Until the person moves it: the server pane gets SERVER_SHARE of the
        width (it has the folder tree beside its list); "This computer"
        keeps at least its minimum.  Above each other they share evenly."""
        if self._was_moved("panes"):
            return
        if self.arrangement == "stacked":
            half = max(1, self.panes.height() // 2)
            self.panes.setSizes([half, half])
            return
        total = max(self.panes.width() - self.panes.handleWidth(),
                    self._left.minimumWidth() + self._right.minimumWidth())
        left = max(self._left.minimumWidth(), round(total * (1 - SERVER_SHARE)))
        right = max(self._right.minimumWidth(), total - left)
        self.panes.setSizes([total - right, right])

    @staticmethod
    def _encoded(splitter: QSplitter) -> str:
        return bytes(splitter.saveState().toBase64()).decode()

    # "Quit anyway?" while it is on screen, so quit_without_asking can answer it.
    _quit_question: QMessageBox | None = None

    def quit_without_asking(self) -> bool:
        """A signal (logout on Linux, `kill`): pause the transfers and close
        now, never waiting on a question.  If "Quit anyway?" is already up, it
        is answered with Quit and the close it belongs to carries on (a second
        close() would do nothing while the first runs); then True."""
        self.confirm_quit = False
        if self._quit_question is not None:
            self._quit_question.reject()
            return True
        self.close()
        return False

    @staticmethod
    def _session_ending() -> bool:
        """The Mac is logging out, restarting or shutting down (Linux sends a
        signal instead, see __main__._install_signal_handlers)."""
        if sys.platform != "darwin":
            return False
        from ..macos.session import session_ending
        why = session_ending()
        if why:
            log.info("the Mac is quitting the app to %s: pausing without asking", why)
        return bool(why)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        running = self._jobs_running()
        if running and self.confirm_quit and not self._session_ending():
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Question)
            box.setWindowTitle("Transfers still running")
            box.setText(f"{running} transfer{'s are' if running != 1 else ' is'} "
                        "still going. Quit anyway?")
            box.setInformativeText("They'll pause, and you can resume them next time "
                                   "you open the app.")
            keep = box.addButton("Keep going", QMessageBox.RejectRole)
            box.addButton("Quit", QMessageBox.AcceptRole)
            box.setDefaultButton(keep)
            self._quit_question = box
            try:
                box.exec()
            finally:
                self._quit_question = None
                let_go(box)
            if box.clickedButton() is keep and self.confirm_quit:
                event.ignore()
                return
        # Stop transfers and the connection first: a settings file that can't
        # be written must never leave lftp running after the window is gone.
        # A removal still waiting behind "Undo" is made for real first.
        self._cancel_pending_sign_in()
        for stop in (self.downloads.commit_pending_removals, self.manager.shutdown,
                     self.backend.shutdown):
            try:
                stop()
            except Exception:  # noqa: BLE001 - keep going: the next one must run too
                log.exception("shutting down failed")
        try:
            s = self.settings
            s.window_geometry = bytes(self.saveGeometry().toBase64()).decode()
            panes, split = (self._shares.get("wide", ("", "")) if self.arrangement != "wide"
                            else (self._encoded(self.panes), self._encoded(self.split)))
            s.splitter_state, s.pane_split = split, panes
            s.splitter_moved = self._split_moved
            s.pane_split_moved = self._panes_moved
            s.file_columns = self.browser.table.column_state()
            s.local_columns = self.local_pane.header_state()
            s.download_columns = self.downloads.header_state()
            s.browser_split = self.browser.split_state()
            s.show_hidden = self.browser.show_hidden()
            s.local_show_hidden = self.local_pane.show_hidden()
            s.show_server_tree = self.browser.tree_wanted()
            if self.local_pane.current_folder():
                s.local_folder = self.local_pane.current_folder()
            s.save()
        except Exception:  # noqa: BLE001 - quitting must not fail over a settings file
            log.exception("could not save settings on quit")
        self.closing.emit()
        super().closeEvent(event)
