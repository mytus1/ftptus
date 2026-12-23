"""Settings: one compact form, everything in view at once.

Names on the left, controls on the right, lined up; under a control at most
one short line, with the whole explanation in the tooltip (and for screen
readers).  The first row says which server the app uses and how it signs in,
with "Change…" to edit that.  The technical options are last, under their own
title.  Narrow, each name goes above its control.  The page scrolls only when
the screen is too short for it.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QScrollArea, QSizePolicy, QSpinBox, QToolButton,
    QVBoxLayout, QWidget,
)

from .. import fsinfo, places
from ..config import DEFAULT_PORTS, PROTOCOL_LABELS, STAGING_FSTYPES, Settings
from ..humanize import friendly_size
from ..validation import is_anonymous
from . import theme
from .theme import L, M, S, XS, font, set_role
from .widgets import (
    Divider, ElidedLabel, Note, PrimaryButton, SecondaryButton, icon, label, plain_tooltip,
)

# How many transfers (downloads and uploads together: one queue) run side by
# side (Settings.concurrent_jobs).
CONCURRENT_CHOICES: tuple[tuple[int, str], ...] = (
    (1, "One at a time"),
    (2, "Two at a time"),
    (3, "Three at a time"),
    (4, "Four at a time"),
)
SEGMENTS_RANGE = (1, 64)
PARALLEL_RANGE = (1, 16)

# How the app looks (Settings.theme): its value and what the menu says.
APPEARANCE_CHOICES: tuple[tuple[str, str], ...] = (
    ("system", "Follow the desktop"),
    ("light", "Light"),
    ("dark", "Dark"),
)

# Filesystems held in memory: a big download prepared there eats RAM.
_RAM_FSTYPES = frozenset({"tmpfs", "ramfs"})

# The fields this dialog edits; "Restore defaults" resets exactly these.
EDITED_FIELDS = ("notifications", "concurrent_jobs", "theme", "segments", "parallel_files",
                 "staging_dir", "verbose_logging")


# ---- small shared helpers (also used by details_dialog) --------------------
def fit_to_contents(dialog: QWidget, width: int | None = None) -> None:
    """Resize a dialog to its natural height for `width` (default: current).

    Wrapped text makes height depend on width, which QWidget.adjustSize only
    half-handles; this asks the layout directly, so expanders open and close
    cleanly without leaving gaps or clipping.
    """
    lay = dialog.layout()
    if lay is None:
        return
    lay.invalidate()
    lay.activate()
    w = max(width or dialog.width(), dialog.minimumWidth(),
            lay.totalMinimumSize().width())
    if lay.hasHeightForWidth():
        h = lay.totalHeightForWidth(w)
    else:
        h = lay.totalSizeHint().height()
    h = max(h, lay.totalMinimumSize().height())
    dialog.resize(w, h)


def _plain(text: str) -> str:
    """Button text without its '&' mnemonic marker."""
    return text.replace("&&", "\0").replace("&", "").replace("\0", "&")


class Expander(QWidget):
    """A tidy disclosure section: a chevron + title that shows or hides content.

    Keyboard: Tab to the title, Space/Enter toggles; the title's mnemonic
    (e.g. Alt+A for "&Advanced") works too.
    """

    toggled = Signal(bool)

    def __init__(self, title: str, content: QWidget, expanded: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(S)
        self.button = QToolButton(self)
        set_role(self.button, "subtle")
        self.button.setText(title)
        self.button.setFont(font("strong"))
        self.button.setCheckable(True)
        self.button.setAutoRaise(True)
        self.button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.button.setIconSize(QSize(16, 16))
        self.button.setCursor(Qt.PointingHandCursor)
        self.button.setFocusPolicy(Qt.StrongFocus)
        self.button.setAccessibleName(_plain(title))
        self.content = content
        lay.addWidget(self.button, 0, Qt.AlignLeft)
        lay.addWidget(content)
        self._put_title_first_in_tab_order()
        self.button.setChecked(expanded)
        self._sync(expanded)
        self.button.toggled.connect(self._on_toggled)

    def _put_title_first_in_tab_order(self) -> None:
        """The content was built before the title button, so Tab would reach
        the title last; move the content's controls to just after it."""
        chain, w = [], self.button.nextInFocusChain()
        while w is not None and w is not self.button and len(chain) < 500:
            if (self.content.isAncestorOf(w) and w.focusProxy() is None
                    and w.focusPolicy() & Qt.TabFocus):
                chain.append(w)
            w = w.nextInFocusChain()
        prev = self.button
        for w in chain:
            QWidget.setTabOrder(prev, w)
            prev = w

    def is_expanded(self) -> bool:
        return self.button.isChecked()

    def set_expanded(self, on: bool) -> None:
        self.button.setChecked(on)      # emits toggled when it changes

    def _on_toggled(self, on: bool) -> None:
        self._sync(on)
        self.toggled.emit(on)

    def _sync(self, on: bool) -> None:
        self.content.setVisible(on)
        if on:
            self.button.setIcon(icon("arrow-down", "go-down"))
        elif self.layoutDirection() == Qt.RightToLeft:
            self.button.setIcon(icon("arrow-left", "go-previous"))
        else:
            self.button.setIcon(icon("arrow-right", "go-next"))
        what = _plain(self.button.text()).lower()
        self.button.setToolTip(f"Hide {what}" if on else f"Show {what}")
        self.button.setAccessibleDescription("Expanded" if on else "Collapsed")


# ---- the preparation ("staging") folder --------------------------------------
@dataclass
class _Disk:
    path: str
    fstype: str
    free: int
    mount: str
    suggested: bool      # offered by fsinfo.staging_candidates, not typed/browsed
    drive: str = ""      # what to call it: "This computer", "storage", "Memory (RAM)"

    def __post_init__(self) -> None:
        if not self.drive:
            if (self.fstype or "").lower() in _RAM_FSTYPES:
                self.drive = "Memory (RAM)"
            else:
                self.drive = places.drive_name(self.mount) if self.mount else "This computer"


def _disk_for(path: str) -> _Disk:
    return _Disk(path=path, fstype=fsinfo.fstype(path), free=fsinfo.free_bytes(path),
                 mount=fsinfo.mount_point(path), suggested=False)


def _same(a: str, b: str) -> bool:
    return os.path.normpath(a) == os.path.normpath(b)


# ---- a page that scrolls only when it must ------------------------------------
class _Scroller(QScrollArea):
    """Frameless and see-through; asks for the page's full height, so the
    dialog is as tall as its content until the screen runs out."""

    def __init__(self, page: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.NoFocus)          # Tab goes straight to the controls
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        page.setAutoFillBackground(False)
        self.setWidget(page)
        self.viewport().setAutoFillBackground(False)

    def viewportEvent(self, event) -> bool:  # noqa: N802 - Qt naming
        # The scroll bar coming or going resizes the viewport.  (An override
        # rather than a rangeChanged connection: signals still arrive while
        # the dialog is being torn down.)
        if event.type() == QEvent.Resize:
            self._make_room_for_bar()
        return super().viewportEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        QTimer.singleShot(0, self, self._make_room_for_bar)

    def _make_room_for_bar(self) -> None:
        """Keep the cards clear of the scroll bar, while there is one."""
        if not self.isVisible():
            return      # hidden or being torn down: no layout work then
        page = self.widget()
        lay = page.layout() if page is not None else None
        if lay is None:
            return
        m = lay.contentsMargins()
        right = S if self.verticalScrollBar().isVisibleTo(self) else 0
        if m.right() != right:
            lay.setContentsMargins(m.left(), m.top(), right, m.bottom())

    def page_height(self, width: int) -> int:
        """The page's height at `width` with nothing to scroll."""
        lay = self.widget().layout()
        lay.activate()
        width += lay.contentsMargins().right()      # that gap only exists while scrolling
        if lay.hasHeightForWidth():
            return lay.totalHeightForWidth(width)
        return lay.totalSizeHint().height()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        page = self.widget()
        width = max(self.viewport().width(), page.minimumSizeHint().width())
        return QSize(page.sizeHint().width(), self.page_height(width))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.widget().minimumSizeHint().width(), 160)


# ---- the dialog ---------------------------------------------------------------
class SettingsDialog(QDialog):
    """Which server, how many transfers at once, notifications and the look;
    then the technical options, titled Advanced.

    on_change_connection: called by the "Change…" button beside the server
        (the button is hidden when it's None).  The row re-reads `settings`
        afterwards, so editing them in place shows up straight away.
    open_advanced: open with Advanced in view and the keyboard in it.

    Appearance shows at once as it is changed (theme.set_mode); Cancel, Esc
    or closing the dialog puts back the look it opened with.
    """

    WIDTH = 520               # opens this wide
    STACK_UNDER = 400         # narrower: each name above its control

    def __init__(self, settings: Settings, parent: QWidget | None = None,
                 on_change_connection: Callable[[], object] | None = None,
                 open_advanced: bool = False) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(300)
        self._disks: list[_Disk] = []
        self._settings = settings
        self._on_change_connection = on_change_connection
        self._reveal_advanced_on_show = bool(open_advanced)
        # The look the app had when the dialog opened: Cancel goes back to it.
        self._mode_at_open = theme.current_mode()

        root = QVBoxLayout(self)
        root.setContentsMargins(L, L, L, L)
        root.setSpacing(L)
        self.page = QWidget()
        page = QVBoxLayout(self.page)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(0)
        self.scroller = _Scroller(self.page)
        root.addWidget(self.scroller, 1)
        # One form for every section, so all the controls line up.
        form = self.form = QFormLayout()
        form.setHorizontalSpacing(L)
        form.setVerticalSpacing(S)
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        form.setFormAlignment(Qt.AlignLeft | Qt.AlignTop)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        page.addLayout(form)
        page.addStretch(1)

        # -- which server ----------------------------------------------------
        self._add_connection()
        form.addRow(self._rule())

        # -- plain options ------------------------------------------------
        self.concurrent = self._menu(CONCURRENT_CHOICES)
        self._add("&Transfers at the same time", self.concurrent,
                  "Downloads and uploads together. Others wait and start by themselves. "
                  "One at a time is fastest for each transfer.")
        self.appearance = self._menu(APPEARANCE_CHOICES)
        self._add("App&earance", self.appearance,
                  "Light or dark colours, or the same as the rest of the desktop.")
        self.notifications = QCheckBox("&Notify me when a transfer finishes")
        self._add_check(self.notifications,
                        "For downloads and uploads. You'll also hear if one couldn't finish.")

        # -- advanced -------------------------------------------------------
        form.addRow(self._rule())
        self.advanced = label("Advanced", "strong")
        form.addRow(self.advanced)
        self.segments = self._spin(*SEGMENTS_RANGE)
        self._add("&Connections per file", self.segments,
                  "For downloads: each file is fetched in this many pieces at once. "
                  "16 works well for a server overseas. Uploads send each file on one "
                  "connection.", "16 suits a distant server")
        self.parallel = self._spin(*PARALLEL_RANGE)
        self._add("&Files at once inside a folder", self.parallel,
                  "When you download or upload a folder, how many of its files go side by side.")
        self._add_staging()
        self.verbose = QCheckBox("Detailed &logs for troubleshooting")
        self._add_check(self.verbose,
                        "Writes much more into each transfer's technical log. "
                        "Only needed when tracking down a problem.")

        # -- buttons ----------------------------------------------------------
        self.restore_button = SecondaryButton("&Restore defaults")
        self.restore_button.setToolTip("Put the options here back to how they started. "
                                       "The server details stay as they are.")
        self.restore_button.clicked.connect(self.restore_defaults)
        self.restored_note = label("", "caption", "muted", wrap=True)
        self.cancel_button = SecondaryButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.save_button = PrimaryButton("Save")
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.setSpacing(S)
        row.addWidget(self.restore_button)
        row.addWidget(self.restored_note, 1)
        row.addWidget(self.cancel_button)
        row.addWidget(self.save_button)
        root.addLayout(row)

        self.load(settings)
        # Connected after load(): opening the dialog changes nothing.
        self.appearance.currentIndexChanged.connect(self._preview_appearance)
        # Its narrowest: names above controls, clear of a scroll bar.
        self._stack_rows(0)
        self.page.layout().activate()
        self.setMinimumWidth(max(300, self.page.minimumSizeHint().width() + 2 * L
                                 + theme.SCROLL_BAR + S))
        self._fit_now(self.WIDTH)

    # ---- which server ----------------------------------------------------
    def _add_connection(self) -> None:
        self.connection_title = ElidedLabel("")
        self.connection_title.setFont(font("strong"))
        self.connection_caption = label("", "caption", "muted", wrap=True)
        self.change_button = SecondaryButton("C&hange…")
        self.change_button.setAccessibleName("Change server connection")
        self.change_button.setToolTip("Change the server address, user name or how "
                                      "this app signs in")
        self.change_button.clicked.connect(self._change_connection)
        self.change_button.setVisible(self._on_change_connection is not None)
        words = QVBoxLayout()
        words.setSpacing(0)
        words.addWidget(self.connection_title)
        words.addWidget(self.connection_caption)
        self.connection_box = QWidget()
        row = QHBoxLayout(self.connection_box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(M)
        row.addLayout(words, 1)
        row.addWidget(self.change_button, 0, Qt.AlignVCenter)
        self.form.addRow("Server", self.connection_box)
        self.set_connection(self._settings)

    def set_connection(self, settings: Settings) -> None:
        """Show which server `settings` point at, and how it signs in."""
        self._settings = settings
        host, user = settings.host or "", settings.user or ""
        if host and user:
            title = f"{user} on {host}"
            protocol = getattr(settings, "protocol", "sftp")
            if protocol == "sftp":
                caption = ("SFTP · signs in with a password" if settings.auth_mode == "password"
                           else "SFTP · signs in automatically")
            elif protocol == "ftp":
                caption = "FTP · not encrypted"
            else:
                caption = f"{PROTOCOL_LABELS[protocol]} · encrypted"
            if protocol != "sftp" and is_anonymous(user):
                caption += " · no sign-in"
            port = int(settings.port or DEFAULT_PORTS.get(protocol, 22))
            if port != DEFAULT_PORTS.get(protocol, 22):
                caption += f" · port {port}"
            self.change_button.setText("C&hange…")
            self.change_button.setAccessibleName("Change server connection")
        else:
            title = "No server set up yet"
            caption = "Add the server details to start transferring files."
            self.change_button.setText("Set &up…")
            self.change_button.setAccessibleName("Set up the server")
        self.connection_title.setText(title)
        self.connection_caption.setText(caption)
        self.connection_box.setAccessibleName(f"Server: {title}. {caption}")

    def _change_connection(self) -> None:
        if self._on_change_connection is None:
            return
        self._on_change_connection()
        # Settings edited in place show at once; the context object drops the
        # call if the dialog was closed and deleted meanwhile.
        QTimer.singleShot(0, self, self._reread_connection)

    def _reread_connection(self) -> None:
        self.set_connection(self._settings)

    # ---- building blocks --------------------------------------------------
    @staticmethod
    def _spin(lo: int, hi: int) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(lo, hi)
        spin.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        spin.setMinimumWidth(72)
        spin.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        return spin

    @staticmethod
    def _menu(choices: tuple[tuple[object, str], ...]) -> QComboBox:
        box = QComboBox()
        for value, text in choices:
            box.addItem(text, value)
        return box

    @staticmethod
    def _rule() -> QWidget:
        """A hairline between sections, with a little air."""
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, XS, 0, XS)
        lay.addWidget(Divider())
        return box

    def _add(self, title: str, control: QWidget, explanation: str, hint: str = "") -> None:
        """A row: the name, its control, and `hint` (one short line) under it.
        The explanation is the tooltip of both and what a screen reader says."""
        name = label(title)
        name.setTextFormat(Qt.PlainText)
        name.setContentsMargins(0, 0, 2, 0)      # a Mac's font overhangs its own width
        name.setBuddy(control)
        control.setAccessibleName(_plain(title))
        control.setAccessibleDescription(explanation)
        for w in (name, control):
            w.setToolTip(plain_tooltip(explanation))
        if not hint:
            self.form.addRow(name, control)
            return
        beside = QHBoxLayout()
        beside.setSpacing(M)
        beside.addWidget(control)
        beside.addWidget(label(hint, "caption", "muted", wrap=True), 1)
        self.form.addRow(name, beside)

    def _add_check(self, box: QCheckBox, explanation: str) -> None:
        box.setAccessibleDescription(explanation)
        box.setToolTip(plain_tooltip(explanation))
        self.form.addRow(box)

    def _add_staging(self) -> None:
        self.staging = QComboBox()
        self.staging.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.staging.setMinimumContentsLength(10)
        self.staging.setIconSize(QSize(16, 16))
        self.staging.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.staging.currentIndexChanged.connect(self._update_staging_status)

        self.browse_button = SecondaryButton("&Browse…")
        self.browse_button.setToolTip("Choose a different folder for preparing downloads")
        self.browse_button.clicked.connect(self._browse_staging)

        self.staging_path = ElidedLabel("")
        self.staging_path.setFont(font("caption"))
        set_role(self.staging_path, "muted")
        self.staging_path.setTextInteractionFlags(Qt.TextSelectableByMouse)

        picker = QHBoxLayout()
        picker.setSpacing(S)
        picker.addWidget(self.staging, 1)
        picker.addWidget(self.browse_button)
        both = QVBoxLayout()
        both.setSpacing(2)
        both.addLayout(picker)
        both.addWidget(self.staging_path)
        both.addWidget(label("For drives formatted for Windows",
                             "caption", "muted", wrap=True))

        why = ("Drives formatted for Windows, often external ones, are slow to download "
               "onto. Downloads for them are prepared here first, then moved across "
               "automatically. Pick a disk with room for your biggest download.")
        name = label("&Preparation folder")
        name.setTextFormat(Qt.PlainText)
        name.setBuddy(self.staging)
        name.setToolTip(plain_tooltip(why))
        self.staging.setAccessibleName("Preparation folder")
        self.staging.setAccessibleDescription(why)
        self.form.addRow(name, both)

        self.staging_warning = Note("", "warning")
        self.staging_warning.hide()
        self.form.addRow(self.staging_warning)

    # ---- staging picker ---------------------------------------------------
    def _fill_staging(self, current: str) -> None:
        disks: list[_Disk] = [
            _Disk(c.path, c.fstype, c.free, c.mount, True)
            for c in fsinfo.staging_candidates(current or None)
        ]
        if current and not any(_same(d.path, current) for d in disks):
            disks.insert(0, _disk_for(current))
        self._disks = disks
        self._rebuild_items(select=current)

    def _rebuild_items(self, select: str) -> None:
        self.staging.blockSignals(True)
        self.staging.clear()
        drives = [d.drive for d in self._disks]
        for disk, drive in zip(self._disks, drives):
            name = drive
            # Two entries on one drive: tell them apart by folder name.
            if drives.count(drive) > 1 and not disk.suggested:
                name = f"{drive} › {Path(disk.path).name or disk.path}"
            text = f"{name} · {friendly_size(disk.free)} free"
            if drive == "This computer":
                ic = icon("computer", "drive-harddisk")
            elif (disk.fstype or "").lower() in _RAM_FSTYPES:
                ic = icon("media-flash", "drive-harddisk")
            else:
                ic = icon("drive-harddisk", "drive-removable-media")
            self.staging.addItem(ic, text, disk.path)
            self.staging.setItemData(self.staging.count() - 1, plain_tooltip(disk.path),
                                     Qt.ToolTipRole)
        index = next((i for i, d in enumerate(self._disks) if _same(d.path, select)), 0)
        self.staging.setCurrentIndex(index if self._disks else -1)
        self.staging.blockSignals(False)
        self._update_staging_status()

    def _current_disk(self) -> _Disk | None:
        i = self.staging.currentIndex()
        return self._disks[i] if 0 <= i < len(self._disks) else None

    def staging_dir(self) -> str:
        disk = self._current_disk()
        return disk.path if disk else ""

    def set_staging_dir(self, path: str) -> None:
        """Select `path`, adding it to the list if it isn't there yet."""
        if not path:
            return
        if not any(_same(d.path, path) for d in self._disks):
            self._disks.insert(0, _disk_for(path))
        self._rebuild_items(select=path)

    def _browse_staging(self) -> None:
        start = self.staging_dir() or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Preparation folder", start)
        if chosen:
            self.set_staging_dir(chosen)

    def _update_staging_status(self, *_args) -> None:
        disk = self._current_disk()
        if disk is None:
            self.staging_path.setText("")
            self.staging_warning.hide()
            return
        self.staging_path.setText(f"Folder: {disk.path}")
        kind = (disk.fstype or "").lower()
        warning = ""
        if kind in STAGING_FSTYPES:
            warning = (f"{disk.drive} is formatted for Windows too, so preparing "
                       "downloads there would be just as slow. Choose another disk.")
        elif kind in _RAM_FSTYPES:
            warning = ("This folder is kept in your computer's memory (RAM), with only "
                       f"{friendly_size(disk.free)} to spare. A big download prepared "
                       "here could fill it up. Choose a disk instead.")
        self.staging_warning.set_text(warning)
        was_visible = not self.staging_warning.isHidden()
        self.staging_warning.setVisible(bool(warning))
        if was_visible != bool(warning):
            self._refit()

    # ---- values -------------------------------------------------------------
    def load(self, settings: Settings) -> None:
        """Show the values of `settings` (also used by Restore defaults)."""
        self.notifications.setChecked(bool(settings.notifications))
        jobs = max(1, int(settings.concurrent_jobs))
        i = self.concurrent.findData(jobs)
        if i < 0:   # an unusual number from an older version: keep it on offer
            self.concurrent.addItem(f"{jobs} at a time", jobs)
            i = self.concurrent.count() - 1
        self.concurrent.setCurrentIndex(i)
        mode = getattr(settings, "theme", "system")
        i = self.appearance.findData(mode)
        self.appearance.setCurrentIndex(i if i >= 0 else 0)
        self.segments.setValue(int(settings.segments))
        self.parallel.setValue(int(settings.parallel_files))
        self.verbose.setChecked(bool(settings.verbose_logging))
        if self._disks:
            self.set_staging_dir(settings.staging_dir)
        else:
            self._fill_staging(settings.staging_dir)

    def restore_defaults(self) -> None:
        self.load(Settings())
        self.restored_note.setText("Defaults are back. Save to keep them.")

    def apply_to(self, settings: Settings) -> None:
        settings.notifications = self.notifications.isChecked()
        settings.concurrent_jobs = int(self.concurrent.currentData() or 1)
        settings.segments = int(self.segments.value())
        settings.parallel_files = int(self.parallel.value())
        settings.staging_dir = self.staging_dir() or settings.staging_dir
        settings.verbose_logging = self.verbose.isChecked()
        settings.theme = self.appearance_mode()

    # ---- appearance -------------------------------------------------------------
    def appearance_mode(self) -> str:
        """"system", "light" or "dark", as chosen in the Appearance menu."""
        return str(self.appearance.currentData() or "system")

    def _preview_appearance(self, *_args) -> None:
        theme.set_mode(QApplication.instance(), self.appearance_mode())

    def done(self, result: int) -> None:
        # Cancel, Esc and the window's close button all end here: a look only
        # tried out goes back to how it was.
        if result != QDialog.Accepted and theme.current_mode() != self._mode_at_open:
            theme.set_mode(QApplication.instance(), self._mode_at_open)
        super().done(result)

    # ---- sizing ---------------------------------------------------------------
    def _refit(self, *_args) -> None:
        # After the layout has caught up; the context object cancels the call
        # if the dialog is gone by then.
        QTimer.singleShot(0, self, self._fit_now)

    def _max_height(self) -> int:
        """The tallest the dialog may be: what the screen has, less room for
        the title bar."""
        screen = self.screen()
        if screen is None:
            return 10_000
        return max(360, screen.availableGeometry().height() - 48)

    def natural_size(self, width: int | None = None) -> QSize:
        """Width and the height that shows everything without scrolling."""
        lay = self.layout()
        self._stack_rows(width or self.width())
        self.scroller.updateGeometry()     # drop the layout's cached size hint for it
        lay.invalidate()
        lay.activate()
        w = max(width or self.width(), self.minimumWidth(), lay.totalMinimumSize().width())
        m = lay.contentsMargins()
        others = lay.totalSizeHint().height() - self.scroller.sizeHint().height()
        h = others + self.scroller.page_height(w - m.left() - m.right())
        return QSize(w, h)

    def _fit_now(self, width: int | None = None) -> None:
        size = self.natural_size(width)
        self.resize(size.width(), min(size.height(), self._max_height()))

    def _stack_rows(self, width: int) -> None:
        """Each name beside its control, or above it when there's no room."""
        em = self.fontMetrics().averageCharWidth()
        narrow = width < max(self.STACK_UNDER, 50 * em)
        self.form.setRowWrapPolicy(QFormLayout.WrapAllRows if narrow
                                   else QFormLayout.DontWrapRows)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._stack_rows(event.size().width())

    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().showEvent(event)
        if self._reveal_advanced_on_show:
            self._reveal_advanced_on_show = False
            QTimer.singleShot(0, self, self.reveal_advanced)

    def reveal_advanced(self) -> None:
        """Bring Advanced into view and put the keyboard in its first option."""
        self.page.layout().activate()
        bar = self.scroller.verticalScrollBar()
        top = self.advanced.mapTo(self.page, QPoint(0, 0)).y()
        bar.setValue(min(bar.maximum(), max(0, top - XS)))
        self.segments.setFocus(Qt.OtherFocusReason)


__all__ = ["APPEARANCE_CHOICES", "CONCURRENT_CHOICES", "EDITED_FIELDS", "Expander",
           "SettingsDialog", "fit_to_contents"]
