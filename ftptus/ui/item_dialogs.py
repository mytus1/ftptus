"""New folder…, Rename… and Delete… for the server pane.

    ┌──────────────────────────────────────────────┐
    │ (📁)  New folder                              │
    │       In /srv/files on the server            │
    │ Name                                         │
    │ [New folder                              ]   │
    │ There's already something called “X” here.   │
    │                       [Cancel] [Make folder] │
    └──────────────────────────────────────────────┘

NameDialog asks for one name and checks it as it is typed, in plain words
(remote_ops.name_problem, plus "already there" against the folder's
listing); its OK button stays off while the name can't be used.  Renaming
a file pre-selects its name without the extension, so typing replaces just
that.

DeleteDialog asks before anything on the server is deleted: "Delete 3
items from the server?", the names (the first five, then "and 4 more"),
that folders go with everything in them, and that it can't be undone.
Cancel is the default button and what Esc does; Delete is red.

Every name shown here comes from the server and is untrusted: plain text
only, control characters shown as �, long ones shortened in the middle.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from ..remote_ops import name_problem, shown
from .onboarding import _ErrorLabel, _FriendlyDialog, _paragraph, _quiet
from . import theme
from .theme import RADIUS_SM, S, XS, colors, font, readable_fill
from .widgets import ElidedLabel, PrimaryButton, SecondaryButton, icon, label

__all__ = ["DangerButton", "DeleteDialog", "NameDialog", "delete_question", "stem_length"]

SHOWN_NAMES = 5          # the delete question lists this many names, then "and N more"


def stem_length(name: str, is_dir: bool) -> int:
    """How much of a name to pre-select for renaming: a file's name without
    its extension ("Episode 1" of "Episode 1.mkv"), all of a folder's (and
    of a file like ".bashrc" or "notes")."""
    if is_dir:
        return len(name)
    dot = name.rfind(".")
    return dot if dot > 0 else len(name)


class DangerButton(QPushButton):
    """A button for something that can't be undone: filled red, white words
    (readable on both themes), the keyboard's focus ring as a primary's."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setProperty("role", "primary")      # shape, padding and focus ring
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(theme.control_height())
        self._sheet = ""
        self._recolour()

    def fill(self) -> QColor:
        return readable_fill(colors(self.palette()).danger, QColor(255, 255, 255))

    def _recolour(self) -> None:
        fill = self.fill()

        def rgb(c: QColor) -> str:
            return f"rgb({c.red()}, {c.green()}, {c.blue()})"
        sheet = (f"QPushButton {{ background: {rgb(fill)}; color: white; "
                 f"border-radius: {RADIUS_SM}px; }}"
                 f"QPushButton:hover {{ background: {rgb(fill.lighter(108))}; }}"
                 f"QPushButton:pressed {{ background: {rgb(fill.darker(112))}; }}")
        if sheet != self._sheet:              # setting it raises another change event
            self._sheet = sheet
            self.setStyleSheet(sheet)

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.type() in (QEvent.PaletteChange, QEvent.StyleChange) and hasattr(self, "_sheet"):
            self._recolour()
        super().changeEvent(event)


class NameDialog(_FriendlyDialog):
    """One name, for a new folder or a new name.

    title / heading / where: the window title, the big line ("New folder",
    "Rename “Episode 1.mkv”") and the line under it ("In /srv/files on the
    server").  name: what the field starts with.  taken: the names already
    in the folder (from its listing): one of them is refused as you type.
    current: the name being renamed (it isn't "taken"; while the field
    still holds it, OK is off and nothing is said).  is_dir: for the
    pre-selection.  After exec(): value() is the name, without spaces at
    either end.
    """

    def __init__(self, *, title: str, heading: str, where: str, ok_text: str,
                 name: str = "", taken=(), current: str = "", is_dir: bool = True,
                 icon_names: tuple[str, ...] = ("folder-new", "folder"),
                 parent: QWidget | None = None) -> None:
        super().__init__(parent, natural_width=500)
        self.setWindowTitle(title)
        self._taken = set(taken) - {current}
        self._current = current
        header, self.heading, self.subtitle = self._header(icon_names, heading, where)
        self.heading.setFont(font("heading"))
        self._outer.addLayout(header)

        caption = label("Name", "strong")
        self.edit = QLineEdit(name)
        self.edit.setMinimumHeight(theme.control_height())
        self.edit.setAccessibleName("Name")
        self.edit.setMaxLength(1024)
        caption.setBuddy(self.edit)
        self.error = _ErrorLabel()
        self.error.hide()
        form = QVBoxLayout()
        form.setSpacing(XS + 2)
        form.addWidget(caption)
        form.addWidget(self.edit)
        form.addWidget(self.error)
        self._outer.addLayout(form)
        self._outer.addStretch(1)

        self.cancel_button = SecondaryButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.ok_button = PrimaryButton(ok_text)
        self.ok_button.clicked.connect(self.accept)
        self._outer.addLayout(self._footer(None, self.cancel_button, self.ok_button))

        self.edit.textChanged.connect(self._check)
        self._check()
        self.edit.setFocus(Qt.OtherFocusReason)
        self.edit.setSelection(0, stem_length(name, is_dir))

    def value(self) -> str:
        return self.edit.text().strip()

    def problem(self) -> str:
        """What is wrong with the name typed ("" when it can be used, or
        when it is still the one being renamed, or empty)."""
        name = self.value()
        if not name or name == self._current:
            return ""
        if name in self._taken:
            return f"There's already something called “{shown(name)}” here."
        return name_problem(name)

    def can_accept(self) -> bool:
        name = self.value()
        return bool(name) and name != self._current and not self.problem()

    def _check(self, *_args) -> None:
        message = self.problem()
        changed = message != self.error.text() or bool(message) == self.error.isHidden()
        self.error.setText(message)
        self.error.setVisible(bool(message))
        self.edit.setAccessibleDescription(message)
        self.ok_button.setEnabled(self.can_accept())
        if changed and self.isVisible():
            QTimer.singleShot(0, self, self._refit)

    def accept(self) -> None:
        if self.can_accept():
            super().accept()


def delete_question(names: list[str], where: str = "the server") -> str:
    """'Delete “Season 1” from the server?' or 'Delete 3 items from the server?'."""
    if len(names) == 1:
        return f"Delete “{shown(names[0])}” from {where}?"
    return f"Delete {len(names)} items from {where}?"


class DeleteDialog(_FriendlyDialog):
    """Asks before deleting.  items: (name, is_dir) pairs.  After exec():
    Accepted means delete."""

    def __init__(self, items: list[tuple[str, bool]], where: str = "the server",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent, natural_width=500)
        items = list(items)
        names = [name for name, _ in items]
        folders = sum(1 for _, is_dir in items if is_dir)
        self.setWindowTitle("Delete")
        self._question = delete_question(names, where)
        header, self.heading, _sub = self._header(("edit-delete", "user-trash"), self._question,
                                                  tone="warning")
        self.heading.setFont(font("heading"))
        self._outer.addLayout(header)

        if len(items) > 1:
            box = QWidget()
            rows = QVBoxLayout(box)
            rows.setContentsMargins(S, 0, 0, 0)
            rows.setSpacing(2)
            for name, is_dir in items[:SHOWN_NAMES]:
                row = QHBoxLayout()
                row.setSpacing(S)
                pic = QLabel()
                pic.setPixmap(icon(*(("folder",) if is_dir else ("text-x-generic", "unknown")))
                              .pixmap(16, 16))
                text = ElidedLabel(shown(name, 200))       # its tooltip: the whole name
                row.addWidget(pic, 0, Qt.AlignVCenter)
                row.addWidget(text, 1, Qt.AlignVCenter)
                rows.addLayout(row)
            rest = len(items) - SHOWN_NAMES
            if rest > 0:
                more = label(f"and {rest} more", "body", role="muted")
                more.setContentsMargins(16 + S, 0, 0, 0)
                rows.addWidget(more)
            self._outer.addWidget(box)

        if folders and len(items) == 1:
            folder_words = "The folder is deleted with everything in it."
        elif folders:
            folder_words = "Folders are deleted with everything in them."
        else:
            folder_words = ""
        self._details = " ".join(w for w in (folder_words, "This can't be undone.") if w)
        self.details = _paragraph(self._details)
        self._outer.addWidget(self.details)

        self.cancel_button = SecondaryButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.delete_button = DangerButton("Delete")
        self.delete_button.clicked.connect(self.accept)
        _quiet(self.delete_button)
        row = QHBoxLayout()
        row.setContentsMargins(0, XS, 0, 0)
        row.setSpacing(S)
        row.addStretch(1)
        row.addWidget(self.cancel_button)
        row.addWidget(self.delete_button)
        self._outer.addLayout(row)
        # Enter and Esc both mean Cancel: deleting takes a deliberate click.
        self.cancel_button.setAutoDefault(True)
        self.cancel_button.setDefault(True)
        self.cancel_button.setFocus(Qt.OtherFocusReason)

    def question(self) -> str:
        return self._question

    def details_text(self) -> str:
        """'Folders are deleted with everything in them. This can't be undone.'"""
        return self._details

    def names_shown(self) -> list[str]:
        """The names listed under the question (and 'and N more')."""
        out = [w.fullText() for w in self.findChildren(ElidedLabel)]
        out += [w.text() for w in self.findChildren(QLabel)
                if w.text().startswith("and ") and w.text().endswith(" more")]
        return out
