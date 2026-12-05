"""The keys that differ on the Mac, and how tooltips and messages name keys.

Qt maps Ctrl to ⌘ (Cmd) and Alt to ⌥ (Option) on macOS, so most of the
app's keys need nothing here: Ctrl+F is ⌘F on the Mac by itself.  This
module holds only what has to be chosen per platform (docs/macos-port.md,
DESIGN.md "macOS differences"):

- Show hidden files: Ctrl+H on Linux.  ⌘H is "Hide FTPtus" on the Mac,
  so there it is ⇧⌘. ("Ctrl+Shift+." to Qt), as in the Finder.  A real
  ⇧⌘. arrives as Qt.Key_Period with Ctrl+Shift (checked with real NSEvents
  on a US-style layout), and a shortcut for "Ctrl+Shift+." takes it.  Only
  that one: one for "Ctrl+>" as well would match the same key, and Qt
  then runs neither (an ambiguous shortcut).
- Deleting: the Delete key everywhere, as today.  On most Mac keyboards
  that key is Fn+⌫, so the Mac adds ⌘⌫ ("Ctrl+Backspace": to the trash,
  delete on the server, remove from Transfers) and ⌥⌘⌫ ("Ctrl+Alt+
  Backspace": delete for good, the Finder's "Delete Immediately") beside
  Shift+Delete.  They act only in the file lists (the views handle them),
  never as a window-wide shortcut: in a text field ⌘⌫ deletes text.
- The names of keys in tooltips and messages: Linux keeps its words
  exactly ("Back (Alt+Left)"); the Mac shows the symbols its menus use
  ("Back (⌘[)").  Back and Up name ⌘[ and ⌘↑, the menu bar's Go keys
  (ftptus/macos/menubar.py), which is what a Mac user presses; the panes'
  own Alt+Left and Alt+Up still work.

`current()` is read each time it is needed (not once at import), so a test
can patch sys.platform.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence


@dataclass(frozen=True)
class Keys:
    hidden: str            # Show hidden files: the key (a QKeySequence string)
    hidden_text: str       # ...and its name in tooltips and messages
    back_text: str         # Back
    up_text: str           # Up one folder
    location_text: str     # type or paste a location
    filter_text: str       # Search this folder
    tick_all_text: str     # tick everything shown
    delete_now_text: str   # delete for good (This computer)
    extra_delete: tuple[str, ...]      # added beside Delete in the menus (shown first)
    extra_delete_now: tuple[str, ...]  # added beside Shift+Delete


LINUX = Keys(
    hidden="Ctrl+H", hidden_text="Ctrl+H",
    back_text="Alt+Left", up_text="Alt+Up",
    location_text="Ctrl+L", filter_text="Ctrl+F", tick_all_text="Ctrl+A",
    delete_now_text="Shift+Delete",
    extra_delete=(), extra_delete_now=(),
)

MAC = Keys(
    hidden="Ctrl+Shift+.", hidden_text="⇧⌘.",
    back_text="⌘[", up_text="⌘↑",
    location_text="⌘L", filter_text="⌘F", tick_all_text="⌘A",
    delete_now_text="⌥⌘⌫",
    extra_delete=("Ctrl+Backspace",), extra_delete_now=("Ctrl+Alt+Backspace",),
)


def current(platform: str | None = None) -> Keys:
    """The keys for `platform` (default: this one)."""
    return MAC if (platform or sys.platform) == "darwin" else LINUX


_MAC_MODIFIERS = (("Meta", "\u2303"), ("Alt", "\u2325"), ("Shift", "\u21e7"), ("Ctrl", "\u2318"))


_MAC_KEYS = {"Backspace": "\u232b", "Del": "\u2326", "Delete": "\u2326", "Up": "\u2191",
             "Down": "\u2193", "Left": "\u2190", "Right": "\u2192", "Return": "\u21a9",
             "Esc": "\u238b", "Home": "\u2196", "End": "\u2198"}


def shown(seq: str, platform: str | None = None) -> str:
    """How tooltips and messages name the key `seq` (Qt's portable words,
    e.g. "Ctrl+Z"): unchanged on Linux; the Mac's symbols, in its menus'
    order (\u2303\u2325\u21e7\u2318), there: "Ctrl+Z" is "\u2318Z", "Ctrl+," is "\u2318,"."""
    if (platform or sys.platform) != "darwin":
        return seq
    parts = seq.split("+")
    if seq.endswith("+") and len(parts) > 1:      # "Ctrl++": the key is "+"
        parts = parts[:-2] + ["+"]
    mods, key = set(parts[:-1]), parts[-1]
    return "".join(sym for name, sym in _MAC_MODIFIERS if name in mods) + _MAC_KEYS.get(key, key)


def _is(event, seqs: tuple[str, ...]) -> bool:
    """Is `event` exactly one of `seqs` (same key, same modifiers)?"""
    mods = event.modifiers() & ~Qt.KeypadModifier
    for seq in seqs:
        combo = QKeySequence(seq)[0]
        if combo.key() == event.key() and combo.keyboardModifiers() == mods:
            return True
    return False


def extra_delete_key(event) -> str:
    """Which of the Mac's extra delete keys `event` is: "trash" (⌘⌫),
    "delete" (⌥⌘⌫, delete for good) or "" (none, and always "" on Linux)."""
    k = current()
    if _is(event, k.extra_delete):
        return "trash"
    if _is(event, k.extra_delete_now):
        return "delete"
    return ""


def set_delete_shortcut(action, linux_key) -> None:
    """Show a delete action's key in its menu: `linux_key` exactly as before
    on Linux; on the Mac ⌘⌫ first (what the menu shows), then Delete."""
    extra = current().extra_delete
    if not extra:
        action.setShortcut(linux_key)
        return
    action.setShortcuts([QKeySequence(s) for s in extra] + [QKeySequence(QKeySequence.Delete)])
