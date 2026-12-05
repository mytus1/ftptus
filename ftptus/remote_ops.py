"""Changing things on the server: a new folder, a new name, deleting.

SftpBackend and FtpBackend both offer make_folder(path), rename(path,
new_name) and delete(paths), and answer every one of them with
file_op_done(op, paths, message): `op` is one of OP_MKDIR / OP_RENAME /
OP_DELETE, `paths` the paths the request named (rename: the old path and
the new one) and `message` "" when it worked, else what went wrong, in
plain words, ready to show.  This module holds what the two have in
common: the checks every request passes before anything is sent, the caps
on deleting, and the wording.

The rules (both backends):
  * Only absolute paths made of safe names (validation.is_safe_remote_path)
    are touched, never "/" itself, and a new name is one safe component.
  * Nothing is ever replaced: a new folder or a new name that is already
    taken is refused, checked before the request goes out.
  * Deleting never follows a link: a link is removed, never what it points
    at.  Everything to delete is looked at first (at most DELETE_MAX_ITEMS
    items, within DELETE_LOOK_TIME seconds), so a folder too big to delete
    is refused before anything has gone; then it is deleted, deepest first,
    stopping at the first error (or after DELETE_TIME_LIMIT seconds), and
    the message says what was and wasn't deleted.
Names found inside a folder being deleted come from the server and may be
anything a filesystem allows (anyone may have named them).  They are
only ever sent back to the server, never shown except through shown(),
and a name that couldn't be sent back faithfully ("..", one with "/", or
one the protocol can't carry) stops the delete before anything has gone.
"""
from __future__ import annotations

import posixpath
from dataclasses import dataclass, field

from .validation import (has_control_chars, has_direction_override, is_safe_remote_name,
                         is_safe_remote_path)

OP_MKDIR, OP_RENAME, OP_DELETE = "mkdir", "rename", "delete"

# ---- caps --------------------------------------------------------------------
# Deleting a folder: give up before deleting anything past this many items
# (files, folders and links inside it, all together) or after looking through
# it for this many seconds...
DELETE_MAX_ITEMS = 100_000
DELETE_LOOK_TIME = 600.0
# ...and stop deleting (saying what is left) after this many seconds.
DELETE_TIME_LIMIT = 3600.0
# A new folder or a rename: the whole request, every round trip included.
OP_TIME_LIMIT = 60.0
# A new name: no longer than Linux allows (255 bytes).
MAX_NAME_BYTES = 255
# Any part of a path asked about (as the listings' cap, sftp.MAX_NAME_BYTES).
_PATH_PART_BYTES = 1024

NOT_CONNECTED = "Not connected to the server."

# Why a request failed, as the second half of a sentence.
PERMISSION = "the server didn't allow it"
MISSING = "it isn't on the server any more"
LOST = "the connection to the server dropped"
TOO_SLOW = "the server took too long to answer"


class OpError(Exception):
    """A request that can't be done (or failed), with the words to show."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


# ---- names and paths -------------------------------------------------------------
def shown(text, limit: int = 60) -> str:
    """A name or path made fit for a sentence: control characters and
    direction overrides become �, bytes that aren't text too, and anything
    longer than `limit` characters is shortened in the middle."""
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8", "replace")
    text = "".join("�" if has_control_chars(ch) or has_direction_override(ch) else ch
                   for ch in str(text))
    text = text.encode("utf-8", "replace").decode("utf-8")
    if len(text) <= limit:
        return text
    head = (limit - 1) * 2 // 3
    return text[:head] + "…" + text[len(text) - (limit - 1 - head):]


def name_of(path: str) -> str:
    return posixpath.basename(path) or path


def parent_of(path: str) -> str:
    return posixpath.dirname(path) or "/"


def child(folder: str, name: str) -> str:
    return f"/{name}" if folder == "/" else f"{folder}/{name}"


def renamed_path(path, new_name) -> str:
    """Where `path` goes when it is renamed to `new_name` (for the answer;
    "" when either isn't text)."""
    if not isinstance(path, str) or not isinstance(new_name, str):
        return ""
    return child(parent_of(path.rstrip("/") or "/"), new_name)


def is_under(path: str, root: str) -> bool:
    """Is `path` the same as `root`, or inside it?"""
    if root == "/":
        return path.startswith("/")
    return path == root or path.startswith(root + "/")


def target(path) -> str:
    """The absolute path a request names, normalised; OpError when it isn't
    one this app may change ("/" included)."""
    if not isinstance(path, str) or not path.startswith("/") or not is_safe_remote_path(path):
        raise OpError(f"This app can't change “{shown(path)}”: the name has characters "
                      "it can't use.")
    norm = "/" + "/".join(part for part in path.split("/") if part)
    if norm == "/":
        raise OpError("The top of the server (“/”) can't be changed.")
    if any(len(part.encode("utf-8")) > _PATH_PART_BYTES for part in norm.split("/")):
        raise OpError(f"This app can't change “{shown(name_of(norm))}”: the name is too long.")
    return norm


def name_problem(name: str) -> str:
    """What is wrong with `name` as a new file or folder name, in plain
    words ("" when it is fine).  The dialogs say the same."""
    if not isinstance(name, str) or not name.strip():
        return "Type a name."
    if "/" in name:
        return "A name can't contain “/”."
    if name in (".", ".."):
        return "A name can't be “.” or “..”."
    if has_control_chars(name):
        return "A name can't contain line breaks, tabs or other hidden characters."
    if has_direction_override(name):
        return "A name can't contain characters that change the direction of text."
    if name != name.strip():
        return "A name can't start or end with a space."
    if not is_safe_remote_name(name):
        return "That name can't be used."
    if len(name.encode("utf-8")) > MAX_NAME_BYTES:
        return "That name is too long."
    return ""


def new_name(name) -> str:
    """`name` when it is fine as a new name; OpError otherwise."""
    problem = name_problem(name)
    if problem:
        raise OpError(problem)
    return name


def outermost(paths: list[str]) -> list[str]:
    """`paths` without duplicates and without any that sit inside another
    one (deleting a folder deletes what is in it), in their order."""
    out: list[str] = []
    for path in paths:
        if path in out or any(is_under(path, other) for other in paths if other != path):
            continue
        out.append(path)
    return out


# ---- what to say -------------------------------------------------------------------
def exists_message(name: str, folder: str) -> str:
    return f"There's already something called “{shown(name)}” in {shown(folder, 72)}."


def gone_message(name: str) -> str:
    return f"“{shown(name)}” isn't on the server any more."


def mkdir_failed(name: str, folder: str, reason: str) -> str:
    return f"Couldn't make the folder “{shown(name)}” in {shown(folder, 72)}: {reason}."


def rename_failed(old: str, new: str, reason: str) -> str:
    return f"Couldn't rename “{shown(old)}” to “{shown(new)}”: {reason}."


def server_said(text: str) -> str:
    """The server's own words, quoted, as a reason."""
    text = shown(" ".join(str(text).split()), 120).rstrip(".")
    return f"the server said “{text}”" if text else "the server refused"


# ---- deleting: what is planned, and how it went ---------------------------------------
@dataclass
class Step:
    """One thing to delete: a file or link (folder=False, removed as it is)
    or an emptied folder (folder=True), and which requested item it is part
    of.  `path` is what the backend sends (str for FTP, bytes for SFTP)."""
    path: object
    folder: bool
    top: int


@dataclass
class DeletePlan:
    """Everything a delete will remove, deepest first, and how far it got."""
    tops: list[str]
    steps: list[Step] = field(default_factory=list)
    done: int = 0                                     # steps carried out
    gone: list[int] = field(default_factory=list)     # tops completely deleted
    done_of: dict[int, int] = field(default_factory=dict)   # steps carried out, per top
    _left: dict[int, int] | None = None

    def finished(self, step: Step) -> None:
        """`step` worked: count it, and its item once nothing of it is left."""
        if self._left is None:
            self._left = {}
            for s in self.steps:
                self._left[s.top] = self._left.get(s.top, 0) + 1
        self.done += 1
        self.done_of[step.top] = self.done_of.get(step.top, 0) + 1
        self._left[step.top] -= 1
        if self._left[step.top] == 0:
            self.gone.append(step.top)


def shown_inside(top: str, path) -> str:
    """`path` (a step's) relative to the folder holding `top`: "Season 1"
    or "Season 1/Episode 1.mkv"."""
    if isinstance(path, (bytes, bytearray)):
        path = bytes(path).decode("utf-8", "surrogateescape")
    base = parent_of(top)
    rel = path[len(base):].lstrip("/") if is_under(path, base) else path
    return shown(rel or name_of(top), 72)


def _what_went(plan: DeletePlan, failed_top: int | None) -> str:
    """'Nothing was deleted.' or what was, and that the rest is still there."""
    n = len(plan.tops)
    whole = len(plan.gone)
    partly = (failed_top is not None and failed_top not in plan.gone
              and plan.done_of.get(failed_top, 0) > 0)
    if not whole and not partly:
        return "Nothing was deleted."
    parts = []
    if whole:
        parts.append(f"{whole} of the {n} items" if n > 1 else "it")
    if partly:
        parts.append(f"part of “{shown(name_of(plan.tops[failed_top]))}”")
    said = " and ".join(parts) + (" were" if len(parts) > 1 or whole > 1 else " was")
    return f"{said[:1].upper()}{said[1:]} deleted; the rest is still on the server."


def step_failed(plan: DeletePlan, step: Step, reason: str) -> str:
    where = shown_inside(plan.tops[step.top], step.path)
    return f"Couldn't delete “{where}”: {reason}. {_what_went(plan, step.top)}"


def _minutes(seconds: float) -> str:
    n = max(1, round(seconds / 60))
    return f"{n} minute" if n == 1 else f"{n} minutes"


def too_slow_deleting(plan: DeletePlan, step: Step | None) -> str:
    return (f"Deleting took longer than {_minutes(DELETE_TIME_LIMIT)}, so it stopped. "
            f"{_what_went(plan, step.top if step is not None else None)}")


def too_many(top: str) -> str:
    return (f"“{shown(name_of(top))}” holds more than {DELETE_MAX_ITEMS:,} items: too many to "
            "delete from here. Nothing was deleted.")


def too_slow_looking(top: str) -> str:
    return (f"Looking through “{shown(name_of(top))}” took longer than "
            f"{_minutes(DELETE_LOOK_TIME)}, so nothing was deleted.")


def unsendable(top: str, name) -> str:
    return (f"“{shown(name_of(top))}” holds something whose name can't be sent back to the "
            f"server (“{shown(name, 40)}”), so nothing was deleted.")


def couldnt_look(top: str, inside, reason: str) -> str:
    return (f"Couldn't look inside “{shown_inside(top, inside)}”: {reason}. "
            "Nothing was deleted.")
