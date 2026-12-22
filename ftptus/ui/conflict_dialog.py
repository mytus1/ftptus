"""'Already on the server': what to do when an upload's name is taken.

Asked once per name when uploads are queued (DESIGN.md Round 3, "Name
already on the server"):

    “holiday.mkv” is already in /srv/files on the server.
    On the server: 1.1 GB, Monday · On this computer: 1.2 GB, today at 14:32
    Replace puts the one from this computer in its place. Keep both uploads
    it as “holiday (2).mkv”. Skip leaves it out.
    [ ] Do the same for the other 2              [Skip] [Keep both] [Replace]

Keep both is the default button (nothing is lost either way); Esc is Skip.
For a folder, Replace means "upload into it, replacing files with the same
names" (nothing else in it is touched).  When a file meets a folder of the
same name (or the other way round) there is nothing sensible to replace, so
only Keep both and Skip are offered.

Every name and path shown here comes from this computer or the server and is
untrusted: plain text only, control characters shown as �, long ones
shortened in the middle.
"""
from __future__ import annotations

import os
import stat
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QWidget

from .. import fsinfo
from ..humanize import friendly_date, friendly_size
from ..validation import has_control_chars, has_direction_override
from .onboarding import _FriendlyDialog, _paragraph
from .theme import font
from .widgets import PrimaryButton, SecondaryButton, plain_tooltip

__all__ = ["ConflictDialog", "Copy", "REPLACE", "KEEP", "SKIP", "copy_of", "facts_line",
           "shown", "when"]

REPLACE, KEEP, SKIP = "replace", "keep", "skip"


# ---- the facts: both copies' size and date ---------------------------------
@dataclass(frozen=True)
class Copy:
    """One of the two things with the name: what the facts line says about it."""
    is_dir: bool
    size: int | None = None        # bytes; files only
    mtime: float | None = None     # last changed, seconds since 1970; None or 0 = not known


def copy_of(thing) -> Copy | None:
    """A Copy from what the window has at hand: a server listing entry (any
    object with is_dir, size and mtime: the RemoteEntry both backends list),
    a path on this computer (looked at with lstat, never through a link: a
    link gives no facts), a Copy, or None."""
    if thing is None or isinstance(thing, Copy):
        return thing
    if isinstance(thing, (str, os.PathLike)):
        try:
            if fsinfo.not_answering(thing) is not None:
                return None               # its drive would keep the window waiting
            st = os.lstat(thing)
        except (OSError, ValueError):
            return None
        if stat.S_ISDIR(st.st_mode):
            return Copy(True, mtime=st.st_mtime)
        if stat.S_ISREG(st.st_mode):
            return Copy(False, st.st_size, st.st_mtime)
        return None                       # a link, a device…: nothing to compare
    try:
        is_dir = bool(thing.is_dir)
        size = getattr(thing, "size", None)
        mtime = getattr(thing, "mtime", None)
    except Exception:  # noqa: BLE001 - something odd: just no facts
        return None
    size = size if isinstance(size, int) and not isinstance(size, bool) and size >= 0 else None
    mtime = float(mtime) if isinstance(mtime, (int, float)) and not isinstance(mtime, bool) \
        and mtime > 0 else None
    return Copy(is_dir, None if is_dir else size, mtime)


def when(ts: float | None, now: float | None = None) -> str:
    """The app's friendly date (humanize.friendly_date) as it reads inside a
    sentence: 'today at 14:32', 'yesterday at 09:10', 'Monday', '12 Mar',
    '12 Mar 2024'; '' when not known."""
    text = friendly_date(ts, now)
    for word in ("Today", "Yesterday"):
        if text.startswith(word + ", "):
            return f"{word.lower()} at {text[len(word) + 2:]}"
    return text


def _describe(copy: Copy, now: float | None) -> str:
    if copy.is_dir:
        return "a folder"
    parts = [friendly_size(copy.size) if copy.size is not None else "", when(copy.mtime, now)]
    return ", ".join(p for p in parts if p) or "a file"


def facts_line(on_server=None, on_this_computer=None, now: float | None = None) -> str:
    """'On the server: 1.1 GB, Monday · On this computer: 1.2 GB, today at
    14:32' (either side left out when not known; '' when neither is).
    Accepts whatever copy_of() does."""
    parts = []
    for where, thing in (("On the server", on_server), ("On this computer", on_this_computer)):
        copy = copy_of(thing)
        if copy is not None:
            parts.append(f"{where}: {_describe(copy, now)}")
    return " · ".join(parts)


def shown(text: str, limit: int = 64) -> str:
    """A name or path made fit for a sentence: control characters and
    direction overrides become �, bytes that aren't text too, and anything
    longer than `limit` characters is shortened in the middle."""
    text = "".join("�" if has_control_chars(ch) or has_direction_override(ch) else ch
                   for ch in str(text))
    text = text.encode("utf-8", "replace").decode("utf-8")
    if len(text) <= limit:
        return text
    head = (limit - 1) * 2 // 3
    return text[:head] + "…" + text[len(text) - (limit - 1 - head):]


class ConflictDialog(_FriendlyDialog):
    """Replace · Keep both · Skip for one name already on the server.

    name:          the item's name (as it would be on the server)
    folder:        the server folder it goes into
    is_dir:        the item being uploaded is a folder
    kept_name:     what "Keep both" would call it ("holiday (2).mkv")
    others:        how many more names clash after this one (offers
                   "Do the same for the other N" when > 0)
    can_replace:   False when a file meets a folder (or the reverse): no Replace
    on_server:     optional: what is there already, to show its size and date
                   (the server listing's entry, e.g. RemoteEntry, or a Copy)
    on_this_computer:
                   optional: the item being uploaded (its path on this
                   computer, looked at with lstat, or a Copy)
    Given either, a line under the question compares them: "On the server:
    1.1 GB, Monday · On this computer: 1.2 GB, today at 14:32" (a folder
    is just "a folder").
    After exec(): choice() is REPLACE, KEEP or SKIP (Esc and closing: SKIP);
    apply_to_rest() says whether the same answer goes for the others.
    """

    def __init__(self, name: str, folder: str, is_dir: bool, kept_name: str, *,
                 others: int = 0, can_replace: bool = True,
                 parent: QWidget | None = None, on_server=None,
                 on_this_computer=None) -> None:
        super().__init__(parent, natural_width=560)
        self.setWindowTitle("Already on the server")
        self._choice = SKIP
        self._can_replace = bool(can_replace)
        what = shown(name)
        where = shown(folder or "/", 72)
        self._sentence = f"“{what}” is already in {where} on the server."
        # A path is never broken across lines at its slashes (word joiners).
        title = self._sentence.replace(where, where.replace("/", "/\u2060"), 1)
        self._facts = facts_line(on_server, on_this_computer)
        # Each copy's words stay together on a line; the line breaks between them.
        unbroken = " · ".join(side.replace(" ", "\u00a0") for side in self._facts.split(" · "))
        header, self.heading, self.facts = self._header(
            ("document-replace", "edit-copy", "dialog-question"), title, unbroken,
            tone="accent")
        self.facts.setAccessibleName(self._facts)
        self.heading.setFont(font("heading"))
        self.heading.setAccessibleName(self._sentence)
        self.heading.setToolTip(plain_tooltip(f"{name}\nin {folder} on the server"
                                              if len(what) < len(str(name)) else ""))
        self._outer.addLayout(header)

        keep = f"Keep both uploads it as “{shown(kept_name)}”."
        if not can_replace:
            there = "a folder" if not is_dir else "a file"
            sentence = (f"What's there is {there} of that name, so it can't be replaced. "
                        f"{keep} Skip leaves it out.")
        elif is_dir:
            sentence = ("Replace uploads into that folder, replacing the files that have "
                        "the same names; nothing else in it is touched. "
                        f"{keep} Skip leaves it out.")
        else:
            sentence = (f"Replace puts the one from this computer in its place. {keep} "
                        "Skip leaves it out.")
        self.explanation = _paragraph(sentence)          # plain text: it quotes names
        self._outer.addWidget(self.explanation)

        n = max(0, int(others))
        self.same_for_rest = QCheckBox(
            "Do the same for the other one" if n == 1 else f"Do the same for the other {n}")
        self.same_for_rest.setVisible(n > 0)

        self.skip_button = SecondaryButton("Skip")
        self.skip_button.setToolTip("Leave this one out")
        self.keep_button = PrimaryButton("Keep both")
        self.keep_button.setToolTip(plain_tooltip(f"Upload it as “{shown(kept_name)}”"))
        self.replace_button = SecondaryButton("Replace")
        self.replace_button.setToolTip(
            "Upload into the folder on the server, replacing files with the same names"
            if is_dir else "Replace the one on the server with the one from this computer")
        self.replace_button.setVisible(self._can_replace)
        for b, choice in ((self.skip_button, SKIP), (self.keep_button, KEEP),
                          (self.replace_button, REPLACE)):
            b.clicked.connect(lambda _on=False, c=choice: self._answer(c))
            b.setAutoDefault(False)
        self.keep_button.setDefault(True)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.same_for_rest, 0, Qt.AlignVCenter)
        row.addStretch(1)
        row.addWidget(self.skip_button)
        row.addWidget(self.keep_button)
        row.addWidget(self.replace_button)
        self._outer.addLayout(row)
        QWidget.setTabOrder(self.same_for_rest, self.skip_button)
        QWidget.setTabOrder(self.skip_button, self.keep_button)
        QWidget.setTabOrder(self.keep_button, self.replace_button)
        self.keep_button.setFocus(Qt.OtherFocusReason)

    # ---- answers ---------------------------------------------------------
    def sentence(self) -> str:
        """The question as plain words (the heading, without line-break hints)."""
        return self._sentence

    def facts_text(self) -> str:
        """The line comparing the two copies ('' when none was given)."""
        return self._facts

    def choice(self) -> str:
        return self._choice

    def apply_to_rest(self) -> bool:
        return not self.same_for_rest.isHidden() and self.same_for_rest.isChecked()

    def can_replace(self) -> bool:
        return self._can_replace

    def _answer(self, choice: str) -> None:
        if choice == REPLACE and not self._can_replace:
            return
        self._choice = choice
        self.accept() if choice != SKIP else self.reject()

    def reject(self) -> None:  # Esc, the window's close button: Skip
        self._choice = SKIP
        super().reject()
