"""Edit servers: the saved servers, to connect to, rename, change or forget.

The dialog shows Settings.servers and renames entries itself; connecting,
changing details, adding and forgetting go back to the window (which owns
the connection, the password store and the transfers) through signals, and
the window calls refresh() afterwards.  Names and addresses are shown as
plain text.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QInputDialog, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QVBoxLayout, QWidget,
)

from ..config import MAX_SERVER_NAME, PROTOCOL_LABELS, server_label
from .theme import M, S
from .widgets import SecondaryButton, label

ID_ROLE = Qt.UserRole + 1


def server_detail(entry: dict) -> str:
    """One line under a server's name: how, where, and the start folder."""
    kind = PROTOCOL_LABELS.get(entry.get("protocol"), "SFTP")
    text = f"{kind} · {entry.get('user')} on {entry.get('host')}:{entry.get('port')}"
    root = entry.get("remote_root") or ""
    return text + (f" · starts in {root}" if root else "")


class ServersDialog(QDialog):
    connect_requested = Signal(str)     # server id
    change_requested = Signal(str)
    remove_requested = Signal(str)
    add_requested = Signal()
    renamed = Signal(str)

    def __init__(self, settings, parent: QWidget | None = None, *, transfers_for=None) -> None:
        super().__init__(parent)
        self.settings = settings
        self._transfers_for = transfers_for or (lambda entry: 0)
        self.setWindowTitle("Servers")
        self.setMinimumWidth(560)

        lay = QVBoxLayout(self)
        lay.setSpacing(M)
        intro = label("Servers you've set up. Switch between them from the server name "
                      "under FTPtus, or from ☰ › Servers.", "body", "muted")
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.PlainText)
        lay.addWidget(intro)

        row = QHBoxLayout()
        row.setSpacing(M)
        self.list = QListWidget()
        self.list.setTextElideMode(Qt.ElideMiddle)
        self.list.setUniformItemSizes(False)
        self.list.setAccessibleName("Saved servers")
        self.list.itemDoubleClicked.connect(lambda _item: self._connect())
        self.list.currentItemChanged.connect(lambda *_: self._update_buttons())
        row.addWidget(self.list, 1)

        buttons = QVBoxLayout()
        buttons.setSpacing(S)
        self.connect_button = SecondaryButton("Connect")
        self.rename_button = SecondaryButton("Rename…")
        self.change_button = SecondaryButton("Change details…")
        self.remove_button = SecondaryButton("Forget…")
        self.add_button = SecondaryButton("Add a server…")
        self.connect_button.clicked.connect(self._connect)
        self.rename_button.clicked.connect(self._rename)
        self.change_button.clicked.connect(lambda: self._emit_for(self.change_requested))
        self.remove_button.clicked.connect(self._remove)
        self.add_button.clicked.connect(self.add_requested.emit)
        for b in (self.connect_button, self.rename_button, self.change_button,
                  self.remove_button):
            buttons.addWidget(b)
        buttons.addStretch(1)
        buttons.addWidget(self.add_button)
        row.addLayout(buttons)
        lay.addLayout(row, 1)

        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.reject)
        lay.addWidget(close)
        self.refresh()

    # ---- contents ------------------------------------------------------------------
    def refresh(self) -> None:
        keep = self.selected_id() or self.settings.current_server
        self.list.clear()
        for entry in self.settings.servers:
            name = server_label(entry)
            if entry["id"] == self.settings.current_server:
                name += " (in use)"
            item = QListWidgetItem(f"{name}\n{server_detail(entry)}")
            item.setData(ID_ROLE, entry["id"])
            item.setToolTip(server_detail(entry))
            font = item.font()
            font.setBold(entry["id"] == self.settings.current_server)
            item.setFont(font)
            self.list.addItem(item)
            if entry["id"] == keep:
                self.list.setCurrentItem(item)
        if self.list.currentItem() is None and self.list.count():
            self.list.setCurrentRow(0)
        self._update_buttons()

    def selected_id(self) -> str:
        item = self.list.currentItem() if hasattr(self, "list") else None
        return item.data(ID_ROLE) if item is not None else ""

    def _update_buttons(self) -> None:
        sid = self.selected_id()
        for b in (self.rename_button, self.change_button, self.remove_button):
            b.setEnabled(bool(sid))
        self.connect_button.setEnabled(bool(sid) and sid != self.settings.current_server)

    # ---- actions ---------------------------------------------------------------------
    def _emit_for(self, signal) -> None:
        sid = self.selected_id()
        if sid:
            signal.emit(sid)

    def _connect(self) -> None:
        sid = self.selected_id()
        if sid and sid != self.settings.current_server:
            self.connect_requested.emit(sid)

    def _rename(self) -> None:
        sid = self.selected_id()
        entry = self.settings.server(sid)
        if entry is None:
            return
        text, ok = QInputDialog.getText(
            self, "Rename server",
            f"A name for {entry['user']} on {entry['host']} (leave empty to use that):",
            QLineEdit.Normal, entry.get("name", ""))
        if not ok:
            return
        self.settings.rename_server(sid, text[:MAX_SERVER_NAME])
        self.settings.save()
        self.refresh()
        self.renamed.emit(sid)

    def confirm_remove(self, entry: dict) -> bool:
        """Ask before forgetting a server (replaceable in tests)."""
        waiting = int(self._transfers_for(entry))
        text = (f"FTPtus will forget {server_label(entry)} and its saved password. "
                "Files on the server and on this computer aren't touched.")
        if waiting:
            text += (f"\n\n{waiting} transfer{'s' if waiting != 1 else ''} for it will wait "
                     "until you add it again.")
        box = QMessageBox(QMessageBox.Question, "Forget this server?", text,
                          QMessageBox.Cancel, self)
        box.setTextFormat(Qt.PlainText)
        forget = box.addButton("Forget", QMessageBox.DestructiveRole)
        box.setDefaultButton(QMessageBox.Cancel)
        box.exec()
        return box.clickedButton() is forget

    def _remove(self) -> None:
        sid = self.selected_id()
        entry = self.settings.server(sid)
        if entry is not None and self.confirm_remove(entry):
            self.remove_requested.emit(sid)
