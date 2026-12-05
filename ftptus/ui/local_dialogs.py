"""Small questions for changing files: a name, and "delete permanently?".

    NameDialog      one name for a new folder or a rename, checked as it is
                    typed (the problem in plain words under the field; the
                    OK button stays disabled while the name can't be used)
    DeleteConfirm   "Delete permanently? This can't be undone." with Cancel
                    as the default button (Enter and Esc both cancel)
    delete_confirm(entries, why)   that question worded for the items

Nothing here knows where the files are: the caller passes the check and the
wording, so either pane can use them.  Every name shown is untrusted (names
may have been chosen by anyone): plain text only, control characters and
direction overrides shown as �, long names shortened in the middle.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel, QLineEdit, QMessageBox, QVBoxLayout, QWidget

from .conflict_dialog import shown
from .onboarding import _ErrorLabel, _FriendlyDialog
from .theme import XS
from .widgets import PrimaryButton, SecondaryButton, label

__all__ = ["NameDialog", "DeleteConfirm", "delete_confirm", "stem_length"]

_NAME_FIELD_MAX = 1024        # characters; the check says when it's too long for a drive


def stem_length(name: str, is_dir: bool) -> int:
    """How much of a name to pre-select for renaming: a file's name without
    its extension ("holiday" of "holiday.mkv"), a folder's whole name.  A
    name that starts with its only dot (".bashrc") is selected whole."""
    if is_dir:
        return len(name)
    dot = name.rfind(".")
    return dot if dot > 0 else len(name)


class NameDialog(_FriendlyDialog):
    """Asks for one name.

    NameDialog(title=, heading=, where=, name=, ok_text=, check=, *,
               select=None, icon_names=(), field_name="Name", parent=None)
        heading/where: what is being named, and the real folder it is in
        name:   the field's starting text, selected (or its first `select`
                characters, e.g. a file's name without its extension)
        check(text) -> str | None
                why `text` can't be used, shown under the field with OK
                disabled; "" when it can; None when it can't but there is
                nothing to say (the name hasn't been changed)
    After exec(): name() is what was typed.
    """

    def __init__(self, *, title: str, heading: str, where: str, name: str, ok_text: str,
                 check: Callable[[str], str | None], select: int | None = None,
                 icon_names: tuple[str, ...] = ("folder-new", "folder"),
                 field_name: str = "Name", parent: QWidget | None = None) -> None:
        super().__init__(parent, natural_width=460)
        self.setWindowTitle(title)
        self._check = check
        # The line under the heading is filled in once it is inside the
        # dialog: _header() shows a non-empty one while it has no parent yet,
        # which briefly makes it a window of its own (and takes the focus).
        header, self.heading, self.where = self._header(icon_names, heading, "")
        self.heading.setAccessibleName(heading)
        self._outer.addLayout(header)
        self.where.setText(where)
        self.where.setVisible(bool(where))

        caption = label("Name", "strong")
        self.field = QLineEdit()
        self.field.setMaxLength(_NAME_FIELD_MAX)
        self.field.setText(name)
        self.field.setAccessibleName(field_name)
        caption.setBuddy(self.field)
        self.error = _ErrorLabel()
        self.error.hide()
        form = QVBoxLayout()
        form.setSpacing(XS + 2)
        form.addWidget(caption)
        form.addWidget(self.field)
        form.addWidget(self.error)
        self._outer.addLayout(form)
        self._outer.addStretch(1)

        self.cancel_button = SecondaryButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.ok_button = PrimaryButton(ok_text)
        self.ok_button.clicked.connect(self.accept)
        self._outer.addLayout(self._footer(None, self.cancel_button, self.ok_button))

        n = len(name) if select is None else max(0, min(int(select), len(name)))
        self._selection = n
        self.field.textChanged.connect(self._recheck)
        self._recheck()
        self.field.setFocus(Qt.OtherFocusReason)
        self.field.setSelection(0, n)

    # ---- reading ------------------------------------------------------------
    def name(self) -> str:
        """What is in the field, exactly as typed."""
        return self.field.text()

    def problem(self) -> str:
        """What is said under the field now ("" when nothing)."""
        return self.error.text() if not self.error.isHidden() else ""

    def can_accept(self) -> bool:
        return self.ok_button.isEnabled()

    def set_name(self, text: str) -> None:
        self.field.setText(text)

    # ---- checking -----------------------------------------------------------
    def _recheck(self, *_args) -> None:
        problem = self._check(self.field.text())
        self.ok_button.setEnabled(problem == "")
        message = problem or ""
        changed = message != self.error.text() or bool(message) == self.error.isHidden()
        self.error.setText(message)
        self.error.setVisible(bool(message))
        self.field.setAccessibleDescription(message)
        if changed and self.isVisible():
            QTimer.singleShot(0, self, self._refit)

    def accept(self) -> None:
        if not self.ok_button.isEnabled():        # Enter on a name that can't be used
            return
        super().accept()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        # Showing the dialog can move the focus in and select everything:
        # put back the part that is meant to be replaced.
        n = self._selection
        QTimer.singleShot(0, self, lambda: self.field.setSelection(0, n)
                          if self.field.text() and not self.field.isModified() else None)


class DeleteConfirm(QMessageBox):
    """'Delete permanently?' with Cancel as the default (Enter and Esc).
    After exec(), confirmed() says whether the delete button was clicked."""

    def __init__(self, text: str, info: str = "This can't be undone.",
                 ok_text: str = "Delete permanently", parent: QWidget | None = None) -> None:
        super().__init__(QMessageBox.Warning, "Delete permanently?", text, QMessageBox.Cancel,
                         parent)
        self.setInformativeText(info)
        self.setTextFormat(Qt.PlainText)            # it quotes names: never rich text
        for lab in self.findChildren(QLabel):
            if lab.objectName() in ("qt_msgbox_label", "qt_msgbox_informativelabel"):
                lab.setTextFormat(Qt.PlainText)
                lab.setWordWrap(True)
        self.delete_button = self.addButton(ok_text, QMessageBox.DestructiveRole)
        self.setDefaultButton(QMessageBox.Cancel)
        self.setEscapeButton(QMessageBox.Cancel)

    def confirmed(self) -> bool:
        return self.clickedButton() is self.delete_button


def _names(entries: Sequence, limit: int = 8) -> str:
    lines = [f"“{shown(e.name)}”" for e in entries[:limit]]
    if len(entries) > limit:
        lines.append(f"and {len(entries) - limit} more")
    return "\n".join(lines)


def delete_confirm(entries: Sequence, why: str, parent: QWidget | None = None) -> DeleteConfirm:
    """The question before deleting `entries` (objects with name, is_dir
    and is_link) for good.  why: "no-trash" (they couldn't go to the trash)
    or "permanent" (Shift+Delete: asked for)."""
    n = len(entries)
    first = entries[0]
    if why == "no-trash":
        text = (f"“{shown(first.name)}” can't be moved to the trash. Delete it permanently?"
                if n == 1 else
                f"{n} items can't be moved to the trash. Delete them permanently?")
    elif n == 1 and first.is_dir and not first.is_link:
        text = f"Delete the folder “{shown(first.name)}” and everything in it permanently?"
    elif n == 1:
        text = f"Delete “{shown(first.name)}” permanently?"
    else:
        text = f"Delete these {n} items permanently?"
    info = ["This can't be undone."]
    links = [e for e in entries if e.is_link]
    if links:
        info.append("Only the shortcut is deleted, not what it points to." if n == 1 else
                    "Shortcuts are deleted themselves, not what they point to.")
    body = " ".join(info)
    if n > 1:
        body += "\n\n" + _names(entries)
    return DeleteConfirm(text, body, parent=parent)
