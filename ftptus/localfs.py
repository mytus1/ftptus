"""The "This computer" pane's view of local folders, without any widgets.

Everything here is plain Python so it can be tested without a GUI, and
everything that touches the disk may block (a network share that stopped
answering, a drive being unplugged), so the pane only ever calls it from a
worker thread:

  list_folder(path)         one folder's entries, sorted folders-first in
                            natural order ("Episode 2" before "Episode 10"),
                            with lower-cased names and sort keys worked out
                            ahead, so 100,000 entries reach the list quickly
  folder_size(path)         bytes inside a folder, never following links
  ListError                 why a folder couldn't be listed, in plain words
  Selection                 ticks in any number of folders (they stay when
                            you change folder), with items inside a ticked
                            folder folded into it
  build_places(...)         the places menu: Downloads, the home folder,
                            Desktop and Documents, recent folders and drives
  name_problem(name, ...)   why a name can't be used for a new folder or a
                            rename, in plain words ("" when it can)
  make_folder, rename_item, move_to_trash, delete_permanently
                            the changes the pane makes (never overwriting,
                            never following links), raising ChangeError
  LocalBackend              all of the above against the real computer, in
                            one object the previews and tests replace

Names on a disk can be anything a filesystem allows (anyone may have
named them): shown_name() is how a name is shown, never the raw name.  Links
are listed as what they point to (a link to a folder opens it), are marked
as links, and are never followed when a folder is measured, renamed, moved
to the trash or deleted (the link itself goes, never what it points to).
"""
from __future__ import annotations

import errno
import os
import re
import secrets
import shutil
import stat
import sys
from dataclasses import dataclass, field, replace
from typing import Callable, Iterable
from urllib.parse import quote_from_bytes, unquote_to_bytes, urlsplit

from .validation import has_control_chars, has_direction_override, is_safe_remote_name

__all__ = [
    "LocalEntry", "FolderListing", "ListError", "Selection", "PlaceItem", "LocalBackend",
    "list_folder", "folder_size", "classify_error", "natural_key", "sort_rows",
    "filter_rows", "shown_name", "crumbs", "resolve_typed", "parent_folder",
    "nearest_folder", "is_under", "build_places", "drive_places", "standard_folders",
    "file_url", "ChangeError", "NameSet", "name_problem", "free_name", "folds_case",
    "windows_names", "make_folder", "rename_item", "move_to_trash", "delete_permanently",
    "qt_trash", "describe_change_error", "rename_noreplace",
]

# ---- names -------------------------------------------------------------------
_DIGITS = re.compile(r"(\d+)")
_INVISIBLE = re.compile("[‪-‮⁦-⁩]")


def natural_key(name: str) -> tuple:
    """Sort key so 'Episode 2' comes before 'Episode 10' (case ignored).
    The parts alternate text, number, text…, so any two keys compare."""
    parts = _DIGITS.split(name.lower())
    return tuple(int(p) if i % 2 else p for i, p in enumerate(parts))


def shown_name(name: str) -> str:
    """A name as the pane shows it: control characters (a line break or an
    escape in a downloaded file's name), direction overrides (which make
    'invoice<RLO>gpj.exe' read as 'invoiceexe.jpg') and bytes that aren't
    UTF-8 all become the replacement character �."""
    if has_control_chars(name) or has_direction_override(name):
        name = "".join("�" if has_control_chars(ch) or _INVISIBLE.match(ch) else ch
                       for ch in name)
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:            # undecodable bytes arrive as lone surrogates
        name = "".join("�" if "\ud800" <= ch <= "\udfff" else ch for ch in name)
    return name


def file_url(path: str) -> bytes:
    """A file:// URL for `path`, percent-encoded from the path's real bytes,
    so a name that isn't valid UTF-8 still points at the right file."""
    return b"file://" + quote_from_bytes(os.fsencode(path), safe="/").encode("ascii")


# ---- paths -------------------------------------------------------------------
def normalize(path: str) -> str:
    """'/a/b/' -> '/a/b', '/a/../c' -> '/c'; '' stays ''.  Spaces at the
    ends stay: "Movies " and "Movies" are two folders."""
    if not path or not isinstance(path, str):
        return ""
    out = os.path.normpath(path)
    if out.startswith("//"):
        out = "/" + out.lstrip("/")
    return out


def parent_folder(path: str) -> str:
    """The folder above, '' above '/'."""
    path = normalize(path)
    if path in ("", "/"):
        return ""
    return os.path.dirname(path) or "/"


def is_under(path: str, root: str) -> bool:
    """Is `path` `root` itself or inside it?"""
    if not path or not root:
        return False
    if root == "/":
        return path.startswith("/")
    return path == root or path.startswith(root.rstrip("/") + "/")


def crumbs(path: str) -> list[tuple[str, str]]:
    """The real path, folder by folder from '/': [('/', '/'), ('home', '/home'), …]."""
    path = normalize(path)
    if not path.startswith("/"):
        return []
    out = [("/", "/")]
    acc = "/"
    for part in [p for p in path.split("/") if p]:
        acc = os.path.join(acc, part)
        out.append((part, acc))
    return out


def resolve_typed(text: str, current: str, home: str = "",
                  isdir: Callable[[str], bool] | None = None) -> str:
    """What someone typed or pasted in the location box, as an absolute path:
    '/a/b', 'sub/folder' (from the folder open now), '~/Music', 'file:///…'.
    Spaces around it are taken for a slip, unless `isdir` finds a folder that
    is named with them."""
    typed, text = text or "", (text or "").strip()
    if not text:
        return ""
    if isdir is not None and typed != text:
        exact = _absolute(typed, current, home)
        if isdir(exact):
            return exact
    return _absolute(text, current, home)


def _absolute(text: str, current: str, home: str) -> str:
    if text.lower().startswith("file://"):
        raw = unquote_to_bytes(urlsplit(text).path)
        text = os.fsdecode(raw) or "/"
    if text == "~" or text.startswith("~/"):
        home = home or os.path.expanduser("~")
        text = home + text[1:]
    if not text.startswith("/"):
        text = os.path.join(current or home or "/", text)
    return normalize(text)


def nearest_folder(path: str, isdir: Callable[[str], bool] = os.path.isdir) -> str:
    """`path` or the closest folder above it that is there."""
    p = normalize(path)
    while p:
        if isdir(p):
            return p
        p = parent_folder(p)
    return "/"


# ---- one folder ---------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class LocalEntry:
    """One item in a folder.  A link is listed as what it points to: a link
    to a folder is a folder (it opens), a link to a file has that file's
    size; `is_link` marks it and `link_target` says where it points."""
    name: str
    path: str
    is_dir: bool
    size: int = 0
    mtime: float = 0.0
    is_link: bool = False
    hidden: bool = False
    broken: bool = False         # a link to something that isn't there
    special: bool = False        # a device, socket or pipe: nothing to upload
    link_target: str = ""

    @property
    def sort_key(self) -> tuple[int, tuple]:
        return (0 if self.is_dir else 1, natural_key(self.name))


@dataclass
class FolderListing:
    """A folder's entries in name order (folders first), with each entry's
    lower-cased name and natural sort key alongside, ready for the list."""
    path: str
    entries: list[LocalEntry] = field(default_factory=list)
    lower: list[str] = field(default_factory=list)
    keys: list[tuple] = field(default_factory=list)
    free: int | None = None      # bytes free on the folder's drive, if known
    drive: str = ""              # that drive's name ("This computer", "Media")
    network: bool = False        # on a network share: changes there aren't reported
    fstype: str = ""             # the drive's filesystem ("ext4", "exfat"…), "" if not known

    @property
    def hidden_count(self) -> int:
        return sum(1 for e in self.entries if e.hidden)


_UF_HIDDEN = getattr(stat, "UF_HIDDEN", 0)        # macOS "hidden" flag (Linux: 0)


def _entry(folder: str, de: os.DirEntry) -> LocalEntry:
    name = de.name
    path = os.path.join(folder, name)
    try:
        st = de.stat(follow_symlinks=False)
    except OSError:
        # Gone between reading the folder and looking at it, or unreadable.
        return LocalEntry(name, path, False, hidden=name.startswith("."))
    hidden = name.startswith(".") or bool(_UF_HIDDEN and getattr(st, "st_flags", 0) & _UF_HIDDEN)
    mode = st.st_mode
    if stat.S_ISLNK(mode):
        try:
            target = os.readlink(path)
        except OSError:
            target = ""
        try:
            tst = os.stat(path)
        except OSError:
            return LocalEntry(name, path, False, 0, st.st_mtime, True, hidden, True, False, target)
        is_dir = stat.S_ISDIR(tst.st_mode)
        regular = stat.S_ISREG(tst.st_mode)
        return LocalEntry(name, path, is_dir, tst.st_size if regular else 0, tst.st_mtime, True,
                          hidden, False, not (is_dir or regular), target)
    if stat.S_ISDIR(mode):
        return LocalEntry(name, path, True, 0, st.st_mtime, False, hidden)
    regular = stat.S_ISREG(mode)
    return LocalEntry(name, path, False, st.st_size if regular else 0, st.st_mtime, False,
                      hidden, False, not regular)


def prepare(path: str, entries: Iterable[LocalEntry]) -> FolderListing:
    """Sort entries folders-first in natural order, and work out the
    lower-cased names and keys the list filters and sorts by."""
    decorated = [((0 if e.is_dir else 1), natural_key(e.name), e) for e in entries]
    decorated.sort(key=lambda t: (t[0], t[1]))
    out = [t[2] for t in decorated]
    return FolderListing(path=path, entries=out, lower=[e.name.lower() for e in out],
                         keys=[t[1] for t in decorated])


def list_folder(path: str) -> FolderListing:
    """List one folder (not following links to decide what is in it, only to
    describe what a link points to).  Raises OSError if it can't be read;
    classify_error() turns that into words."""
    path = normalize(path) or "/"
    with os.scandir(path) as it:
        entries = [_entry(path, de) for de in it]
    return prepare(path, entries)


def folder_size(path: str, cancelled: Callable[[], bool] | None = None) -> tuple[int, bool]:
    """(bytes, complete): the size of every file inside `path`, as an upload
    would send it.  Links inside are never followed (they cost nothing to
    send, and following them could count the same files twice or loop
    forever); `path` itself may be a link to a folder.  Folders that can't
    be read are left out and make `complete` False.  A file is its own size."""
    try:
        st = os.stat(path)
    except OSError:
        return 0, False
    if not stat.S_ISDIR(st.st_mode):
        return (st.st_size if stat.S_ISREG(st.st_mode) else 0), True
    total, complete = 0, True
    stack = [path]
    seen = 0
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(folder) as it:
                for de in it:
                    seen += 1
                    if cancelled is not None and seen % 512 == 0 and cancelled():
                        return total, False
                    try:
                        if de.is_symlink():
                            continue
                        if de.is_dir(follow_symlinks=False):
                            stack.append(de.path)
                            continue
                        fst = de.stat(follow_symlinks=False)
                        if stat.S_ISREG(fst.st_mode):
                            total += fst.st_size
                    except OSError:
                        complete = False
        except OSError:
            complete = False
        if cancelled is not None and cancelled():
            return total, False
    return total, complete


# ---- sorting and filtering ------------------------------------------------------
NAME, SIZE, MODIFIED = "name", "size", "modified"


def sort_rows(entries: list[LocalEntry], keys: list[tuple], rows: list[int], column: str,
              descending: bool = False, sizes: dict[str, int] | None = None) -> list[int]:
    """`rows` (indexes into entries) in the order shown: by name, size or
    date, with folders first whichever way round.  Ties keep name order.
    A folder's size is its measured size (unmeasured ones sort as smallest)."""
    rows = sorted(rows, key=keys.__getitem__, reverse=descending and column == NAME)
    if column == SIZE:
        sizes = sizes or {}
        rows.sort(key=lambda i: sizes.get(entries[i].path, -1) if entries[i].is_dir
                  else entries[i].size, reverse=descending)
    elif column == MODIFIED:
        rows.sort(key=lambda i: entries[i].mtime or 0.0, reverse=descending)
    return [i for i in rows if entries[i].is_dir] + [i for i in rows if not entries[i].is_dir]


def filter_rows(entries: list[LocalEntry], lower: list[str], words: list[str],
                show_hidden: bool) -> list[int]:
    """Indexes of the entries to show: every word in the name, hidden ones
    only when they're shown."""
    if show_hidden:
        if not words:
            return list(range(len(entries)))
        return [i for i, low in enumerate(lower) if all(w in low for w in words)]
    if not words:
        return [i for i, e in enumerate(entries) if not e.hidden]
    return [i for i, low in enumerate(lower)
            if not entries[i].hidden and all(w in low for w in words)]


# ---- errors ---------------------------------------------------------------------
# macOS asks before an app uses Downloads, Desktop, Documents or a removable
# drive (its privacy settings); a refusal arrives as EPERM, "Operation not
# permitted" (docs/macos-port.md, item 16).  Elsewhere EPERM is the folder's
# own permissions, worded as such.
FOLDER_ACCESS_ADVICE = ("Allow FTPtus in System Settings › Privacy & Security › "
                        "Files and Folders, then try again.")


def macos_refused(code) -> bool:
    """Was this macOS's privacy settings saying no (not the folder's own
    permissions)?"""
    return sys.platform == "darwin" and code == errno.EPERM


_UNAVAILABLE = {getattr(errno, n) for n in (
    "EIO", "ENOTCONN", "ESTALE", "EHOSTDOWN", "EHOSTUNREACH", "ETIMEDOUT", "ENXIO",
    "ENODEV", "ECONNABORTED", "ECONNRESET", "ENETDOWN", "ENETUNREACH", "EREMOTEIO",
    "ENOMEDIUM") if hasattr(errno, n)}


@dataclass(eq=False)
class ListError(Exception):
    """Why a folder couldn't be opened.

    kind: "missing" (not there any more), "unplugged" (on a drive that isn't
    plugged in; `drive` names it), "denied" (not allowed), "notfolder" (it is
    a file), "unavailable" (a drive or network share that isn't answering)
    or "other".  title and message are what the pane says."""
    path: str
    kind: str
    title: str
    message: str
    drive: str = ""

    def __str__(self) -> str:
        return f"{self.title}. {self.message}"


def classify_error(path: str, exc: BaseException,
                   missing_drive: Callable[[str], str] | None = None) -> ListError:
    """Turn what went wrong opening `path` into plain words."""
    code = getattr(exc, "errno", None)
    if isinstance(exc, FileNotFoundError) or code == errno.ENOENT:
        drive = ""
        if missing_drive is not None:
            try:
                drive = missing_drive(path) or ""
            except Exception:  # noqa: BLE001 - only a nicer message is at stake
                drive = ""
        if drive:
            return ListError(path, "unplugged", f"{drive} isn't plugged in",
                             "Plug it in and this folder opens again by itself.", drive)
        return ListError(path, "missing", "This folder isn't there any more",
                         "It may have been moved, renamed or deleted.")
    if isinstance(exc, NotADirectoryError) or code == errno.ENOTDIR:
        return ListError(path, "notfolder", "This isn't a folder",
                         "It's a file. Open the folder it's in instead.")
    if macos_refused(code):
        return ListError(path, "denied", "macOS didn't let FTPtus open this folder",
                         FOLDER_ACCESS_ADVICE)
    if isinstance(exc, PermissionError) or code in (errno.EACCES, errno.EPERM):
        return ListError(path, "denied", "You can't open this folder",
                         "Your account on this computer isn't allowed to look inside it.")
    if code in _UNAVAILABLE:
        return ListError(path, "unavailable", "Couldn't open this folder",
                         "The drive or network share isn't answering. "
                         "Check that it's connected, then try again.")
    reason = getattr(exc, "strerror", None) or str(exc) or type(exc).__name__
    reason = shown_name(reason)
    if reason and not reason.endswith("."):
        reason += "."
    return ListError(path, "other", "Couldn't open this folder", reason[:1].upper() + reason[1:])


# ---- ticks in any number of folders -------------------------------------------
class Selection:
    """Ticks in any number of folders: folder path -> {entry path: entry}.

    The folder on screen ticks into its own dict (folder()), so the list and
    the selection always agree.  entries() is everything ticked, by folder
    and then by name; an item inside a ticked folder is left out, since the
    folder brings it along."""

    def __init__(self) -> None:
        self._ticks: dict[str, dict[str, LocalEntry]] = {}
        self._sorted: dict[str, list[LocalEntry]] = {}
        self._order: dict[str, Callable[[], list[LocalEntry]]] = {}

    def set_order(self, folder: str, order: Callable[[], list[LocalEntry]]) -> None:
        """A cheap way to get `folder`'s entries in name order (the list
        already has them), used to put many ticks in order at once."""
        self._order[folder] = order
        self._sorted.pop(folder, None)

    def forget_order(self, folder: str) -> None:
        """The list has moved on from `folder`: put its ticks in order now,
        while that is cheap, and let go of its listing."""
        if folder in self._order:
            if len(self._ticks.get(folder) or ()) > 64:
                self._sorted_folder(folder)
            del self._order[folder]

    # -- changing -------------------------------------------------------------
    def folder(self, folder: str) -> dict[str, LocalEntry]:
        """The live ticks of one folder (made empty if it has none)."""
        return self._ticks.setdefault(folder, {})

    def set(self, folder: str, entries: Iterable[LocalEntry], on: bool) -> bool:
        ticks = self.folder(folder)
        before = len(ticks)
        if on:
            for e in entries:
                ticks[e.path] = e
        else:
            for e in entries:
                ticks.pop(e.path, None)
        changed = len(ticks) != before
        if changed:
            self._sorted.pop(folder, None)
        return changed

    def clear(self) -> bool:
        had = self.count() > 0
        for ticks in self._ticks.values():
            ticks.clear()
        self._sorted.clear()
        return had

    def reconcile(self, folder: str, entries: Iterable[LocalEntry]) -> bool:
        """A fresh listing of `folder`: drop ticks on things that have gone,
        take the new details of the rest.  True if the selection changed."""
        ticks = self._ticks.get(folder)
        if not ticks:
            return False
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
        if changed:
            self._sorted.pop(folder, None)
        return changed

    def drop_under(self, path: str) -> bool:
        """`path` has gone: forget the ticks on it and everything inside it."""
        changed = False
        for folder, ticks in self._ticks.items():
            if is_under(folder, path):
                if ticks:
                    ticks.clear()
                    changed = True
                    self._sorted.pop(folder, None)
                continue
            gone = [p for p in ticks if is_under(p, path)]
            for p in gone:
                del ticks[p]
            if gone:
                changed = True
                self._sorted.pop(folder, None)
        return changed

    def move(self, old: str, new: str) -> bool:
        """`old` has been renamed to `new`: a tick on it, and ticks on things
        inside it (a renamed folder), follow it to the new path."""
        if not old or not new or old == new:
            return False
        changed = False

        def moved(p: str) -> str:
            return new + p[len(old):]
        for folder in list(self._ticks):
            ticks = self._ticks[folder]
            if is_under(folder, old):
                if ticks:
                    target = self._ticks.setdefault(moved(folder), {})
                    for p, e in ticks.items():
                        target[moved(p)] = replace(e, path=moved(e.path))
                    changed = True
                    self._sorted.pop(moved(folder), None)
                del self._ticks[folder]
                self._sorted.pop(folder, None)
                self._order.pop(folder, None)
                continue
            if old in ticks:
                e = ticks.pop(old)
                ticks[new] = replace(e, name=os.path.basename(new), path=new)
                self._sorted.pop(folder, None)
                changed = True
        return changed

    # -- reading --------------------------------------------------------------
    def count(self) -> int:
        return sum(len(t) for t in self._ticks.values())

    def spans_folders(self) -> bool:
        """Whether raw ticks span folders, before folding away descendants."""
        return sum(bool(ticks) for ticks in self._ticks.values()) > 1

    def is_ticked(self, path: str) -> bool:
        folder = parent_folder(path)
        return path in self._ticks.get(folder, ())

    def raw(self) -> list[LocalEntry]:
        """Every tick, nothing folded away, in no particular order."""
        return [e for ticks in self._ticks.values() for e in ticks.values()]

    def _sorted_folder(self, folder: str) -> list[LocalEntry]:
        cached = self._sorted.get(folder)
        ticks = self._ticks.get(folder) or {}
        if cached is None or len(cached) != len(ticks):
            order = self._order.get(folder)
            cached = None
            if order is not None and len(ticks) > 64:
                cached = [ticks[e.path] for e in order() if e.path in ticks]
                if len(cached) != len(ticks):        # ticks the listing doesn't have
                    cached = None
            if cached is None:
                cached = sorted(ticks.values(), key=lambda e: natural_key(e.name))
            self._sorted[folder] = cached
        return cached

    def entries(self) -> list[LocalEntry]:
        groups = sorted((f for f, t in self._ticks.items() if t), key=natural_key)
        if not groups:
            return []
        if len(groups) == 1:
            return self._sorted_folder(groups[0]).copy()
        ticked_folders = {e.path for f in groups for e in self._ticks[f].values() if e.is_dir}
        out: list[LocalEntry] = []
        for f in groups:
            if ticked_folders and _inside_any(f, ticked_folders):
                continue
            out.extend(self._sorted_folder(f))
        return out

    def paths(self) -> list[str]:
        return [e.path for e in self.entries()]

    def inner(self) -> set[str]:
        """Folders holding ticks somewhere inside them (their own tick box
        shows a part-tick): every folder with ticks, and every folder above."""
        out: set[str] = set()
        for folder, ticks in self._ticks.items():
            if ticks:
                p = normalize(folder)
                while p and p not in out:
                    out.add(p)
                    p = parent_folder(p)
        return out


def _inside_any(path: str, folders: set[str]) -> bool:
    p = normalize(path)
    while p:
        if p in folders:
            return True
        p = parent_folder(p)
    return False


# ---- places -----------------------------------------------------------------------
@dataclass(frozen=True)
class PlaceItem:
    """One line of the places menu.

    kind: downloads, home, desktop, documents, recent or drive.  label is the
    folder's real name (Downloads), its whole path (the home folder, recent
    folders) or a drive's own name (the name it is mounted under, "/" for the
    main drive) - never a made-up name.  drive_kind for drives: internal,
    removable or network."""
    kind: str
    label: str
    path: str
    free: int | None = None
    drive_kind: str = ""


DISK_FS = frozenset({
    "ext2", "ext3", "ext4", "btrfs", "xfs", "f2fs", "zfs", "jfs", "reiserfs", "bcachefs",
    "ntfs", "ntfs3", "ntfs-3g", "fuseblk", "exfat", "vfat", "msdos", "hfsplus", "apfs",
    "udf", "iso9660"})
NETWORK_FS = frozenset({
    "nfs", "nfs4", "cifs", "smb3", "smbfs", "9p", "afs", "ceph", "glusterfs", "davfs",
    "sshfs", "fuse.sshfs", "fuse.rclone", "fuse.davfs2", "fuse.s3fs", "fuse.gcsfuse",
    "fuse.kio-fuse"})
# Mount points that are the system itself, not a place to save to or upload from.
_SYSTEM_PREFIXES = ("/proc", "/sys", "/dev", "/run", "/boot", "/efi", "/var", "/usr",
                    "/opt", "/snap", "/tmp", "/etc", "/srv", "/root", "/home")


def _mac_volume(target: str) -> bool:
    """A drive under /Volumes on macOS, not the boot volume (never on Linux)."""
    if sys.platform != "darwin":
        return False
    from .macos.mounts import is_volume
    return is_volume(target, mounted=True)


def drive_places(mounts: Iterable, user: str = "", home: str = "") -> list[tuple[str, str, str]]:
    """(label, path, kind) for the drives a person would browse, from a mount
    table (objects with .target and .fstype, as fsinfo.mounts() gives): the
    main drive "/", removable drives (/run/media/<user>/*, /media/*), other
    disks under /mnt and network shares mounted anywhere outside the system
    folders.  A drive's label is the name it is mounted under."""
    by_target: dict[str, str] = {}
    for m in mounts:
        by_target[m.target] = m.fstype           # a later mount hides an earlier one
    user_media = f"/run/media/{user}/" if user else "/run/media/"
    home = normalize(home)
    out: list[tuple[str, str, str]] = []
    for target, kind in by_target.items():
        fs = (kind or "").lower()
        if target == "/":
            out.append(("/", "/", "internal"))
            continue
        removable = target.startswith(user_media) or (
            target.startswith("/media/") and target.count("/") >= 2) or _mac_volume(target)
        network = fs in NETWORK_FS
        disk = fs in DISK_FS or (sys.platform == "darwin" and fs == "hfs")
        if not (network or disk):
            continue
        if removable:
            place_kind = "network" if network else "removable"
        elif target.startswith("/mnt/"):
            place_kind = "network" if network else "internal"
        elif home and is_under(target, home) and target != home:
            place_kind = "network" if network else "internal"
        elif network and not target.startswith(_SYSTEM_PREFIXES):
            place_kind = "network"
        else:
            continue
        label = os.path.basename(target.rstrip("/")) or target
        out.append((label, target, place_kind))
    rank = {"internal": 1, "removable": 0, "network": 2}
    out.sort(key=lambda t: (t[1] != "/", rank.get(t[2], 3), natural_key(t[0])))
    return out


def standard_folders(home: str, downloads: str = "", desktop: str = "", documents: str = "",
                     isdir: Callable[[str], bool] = os.path.isdir) -> list[PlaceItem]:
    """Downloads (by its real name), the home folder (by its path), then
    Desktop and Documents (by their real names) when they are there."""
    out: list[PlaceItem] = []
    seen: set[str] = set()
    home = normalize(home)
    for kind, path in (("downloads", downloads), ("home", home),
                       ("desktop", desktop), ("documents", documents)):
        path = normalize(path)
        if not path or path in seen or (kind in ("desktop", "documents") and path == home):
            continue
        if kind != "home" and not isdir(path):
            continue
        seen.add(path)
        label = path if kind == "home" else (os.path.basename(path) or path)
        out.append(PlaceItem(kind, label, path))
    return out


def build_places(home: str, downloads: str = "", desktop: str = "", documents: str = "",
                 recent: Iterable[str] = (), mounts: Iterable = (), user: str = "",
                 isdir: Callable[[str], bool] = os.path.isdir,
                 free: Callable[[str], int | None] | None = None,
                 max_recent: int = 6) -> list[PlaceItem]:
    """Everything the places menu lists, in order: the standard folders, up
    to `max_recent` recent folders (whole paths, not already listed, still
    there) and the drives with their free space."""
    folders = standard_folders(home, downloads, desktop, documents, isdir)
    seen = {p.path for p in folders}
    recents: list[PlaceItem] = []
    for path in recent:
        path = normalize(path)
        if not path or path in seen or not isdir(path):
            continue
        seen.add(path)
        recents.append(PlaceItem("recent", path, path))
        if len(recents) >= max_recent:
            break
    drives: list[PlaceItem] = []
    for label, path, kind in drive_places(mounts, user, home):
        space = None
        if free is not None:
            try:
                space = free(path)
            except Exception:  # noqa: BLE001 - a drive that won't say stays listed
                space = None
        drives.append(PlaceItem("drive", label, path, space, kind))
    return folders + recents + drives


# ---- changing things: new folder, rename, trash, delete ----------------------------
NAME_MAX_BYTES = 255              # the longest name Linux filesystems take (in UTF-8 bytes)
# Drives formatted for Windows: names that differ only in capitals are the
# same name there, and some characters can't be used at all.
# (A share opened through kio-fuse is one too, as far as names go: SMB
# takes Windows names only.)
WINDOWS_FS = frozenset({"vfat", "msdos", "exfat", "ntfs", "ntfs3", "ntfs-3g", "fuseblk",
                        "fuse.kio-fuse"})
# …plus the Mac's own (case-insensitive by default) and Windows shares.
CASE_INSENSITIVE_FS = WINDOWS_FS | frozenset({"hfsplus", "apfs", "cifs", "smb3", "smbfs"})
_WINDOWS_CHARS = '\\:*?"<>|'


def folds_case(fstype: str) -> bool:
    """Does this filesystem treat "Movie.mkv" and "movie.mkv" as one name?"""
    return (fstype or "").lower() in CASE_INSENSITIVE_FS


def windows_names(fstype: str) -> bool:
    """Is this a drive formatted for Windows (FAT, exFAT, NTFS), with its
    rules on characters and trailing dots?"""
    return (fstype or "").lower() in WINDOWS_FS


class NameSet:
    """The names in one folder, ready for checking a new name against them
    (a folder can hold 100,000 names; this is worked out once, not per key)."""

    def __init__(self, names: Iterable[str] = (), fstype: str = "") -> None:
        self.fstype = (fstype or "").lower()
        self.folds = folds_case(self.fstype)
        self.exact = set(names)
        self.lower: dict[str, list[str]] = {}
        if self.folds:
            for n in self.exact:
                self.lower.setdefault(n.lower(), []).append(n)

    def clash(self, name: str, current: str = "") -> str:
        """The name already in the folder that `name` would collide with ("" if
        none); `current` (the item being renamed) doesn't count."""
        if self.folds:
            return next((n for n in self.lower.get(name.lower(), ()) if n != current), "")
        return name if name in self.exact and name != current else ""


def name_problem(name: str, existing: NameSet | Iterable[str] = (), *, fstype: str = "",
                 current: str = "") -> str:
    """Why `name` can't be used for a new folder (or as the new name of
    `current`) in a folder holding `existing` names, in plain words; "" when
    it can.  `fstype` brings the rules of drives formatted for Windows, where
    capitals don't make a name different."""
    names = existing if isinstance(existing, NameSet) else NameSet(existing, fstype)
    if not name or not name.strip():
        return "Type a name."
    if "/" in name:
        return "A name can't contain “/”."
    if name in (".", ".."):
        return "“.” and “..” can't be used as names."
    if has_control_chars(name):
        return "A name can't contain line breaks, tabs or other hidden characters."
    if has_direction_override(name):
        return "A name can't contain characters that turn text around."
    if not is_safe_remote_name(name):
        return "This name can't be used."
    if len(name.encode("utf-8")) > NAME_MAX_BYTES:
        return "This name is too long. Make it shorter."
    if windows_names(names.fstype):
        if any(ch in _WINDOWS_CHARS for ch in name):
            return f"On this drive a name can't contain any of these: {' '.join(_WINDOWS_CHARS)}"
        if name[-1] in " .":
            return "On this drive a name can't end with a space or a dot."
    taken = names.clash(name, current)
    if taken:
        text = f"There's already something called “{shown_name(taken)}” in this folder."
        if taken != name:
            text += " This drive treats capital and small letters as the same."
        return text
    return ""


def free_name(base: str, existing: NameSet | Iterable[str] = ()) -> str:
    """`base`, or "base (2)", "base (3)"… : the first that isn't taken."""
    names = existing if isinstance(existing, NameSet) else NameSet(existing)
    if not names.clash(base):
        return base
    n = 2
    while names.clash(f"{base} ({n})"):
        n += 1
    return f"{base} ({n})"


class ChangeError(Exception):
    """Why something on this computer couldn't be made, renamed or deleted:
    str(err) is a sentence in plain words."""


def describe_change_error(exc: BaseException) -> str:
    """What went wrong changing something, in plain words."""
    if isinstance(exc, ChangeError):
        return str(exc)
    code = getattr(exc, "errno", None)
    if isinstance(exc, FileExistsError) or code in (errno.EEXIST, errno.ENOTEMPTY):
        return "There's already something with that name here."
    if isinstance(exc, FileNotFoundError) or code == errno.ENOENT:
        return "It isn't there any more."
    if code == errno.EROFS:
        return "This drive can only be read, not changed."
    if macos_refused(code):
        return "macOS didn't let FTPtus change this. " + FOLDER_ACCESS_ADVICE
    if isinstance(exc, PermissionError) or code in (errno.EACCES, errno.EPERM):
        return "Your account on this computer isn't allowed to change this."
    if code in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
        return "The drive is full."
    if code == errno.ENAMETOOLONG:
        return "The name is too long for this drive."
    if code in (errno.EINVAL, getattr(errno, "EILSEQ", -1)):
        return "This drive doesn't accept that name."
    if code in (errno.EBUSY, getattr(errno, "ETXTBSY", -1)):
        return "It's in use by another program."
    if code in _UNAVAILABLE:
        return "The drive or network share isn't answering."
    reason = shown_name(getattr(exc, "strerror", None) or str(exc) or type(exc).__name__)
    if reason and not reason.endswith("."):
        reason += "."
    return reason[:1].upper() + reason[1:]


# renameat2(RENAME_NOREPLACE): a rename that fails instead of replacing
# what's already there, in one step (Linux).  None until looked up; False if
# this system hasn't got it.
_RENAMEAT2 = None
_AT_FDCWD = -100
_RENAME_NOREPLACE = 1


def _renameat2():
    global _RENAMEAT2
    if _RENAMEAT2 is None:
        fn = False
        if sys.platform.startswith("linux"):
            try:
                import ctypes
                libc = ctypes.CDLL(None, use_errno=True)
                fn = libc.renameat2
                fn.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
                               ctypes.c_uint)
                fn.restype = ctypes.c_int
            except (OSError, AttributeError):
                fn = False
        _RENAMEAT2 = fn
    return _RENAMEAT2 or None


# The same on macOS: renamex_np(from, to, RENAME_EXCL).
_RENAMEX_NP = None
_RENAME_EXCL = 0x4


def _renamex_np():
    global _RENAMEX_NP
    if _RENAMEX_NP is None:
        fn = False
        if sys.platform == "darwin":
            try:
                import ctypes
                libc = ctypes.CDLL(None, use_errno=True)
                fn = libc.renamex_np
                fn.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
                fn.restype = ctypes.c_int
            except (OSError, AttributeError):
                fn = False
        _RENAMEX_NP = fn
    return _RENAMEX_NP or None


def rename_noreplace(src: str, dst: str) -> None:
    """Rename `src` to `dst`, never replacing anything already at `dst`
    (FileExistsError).  Links are renamed themselves, never followed."""
    call, args = _renameat2(), (_AT_FDCWD, os.fsencode(src), _AT_FDCWD, os.fsencode(dst),
                                _RENAME_NOREPLACE)
    if call is None:
        call, args = _renamex_np(), (os.fsencode(src), os.fsencode(dst), _RENAME_EXCL)
    if call is not None:
        import ctypes
        if call(*args) == 0:
            return
        err = ctypes.get_errno()
        # Filesystems without it (some FUSE drives; FAT and shares on a Mac)
        # say EINVAL or ENOTSUP: check, then rename.
        if err not in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP,
                       getattr(errno, "ENOTSUP", errno.EOPNOTSUPP)):
            raise OSError(err, os.strerror(err), src, None, dst)
    if os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst)
    os.rename(src, dst)


def make_folder(folder: str, name: str) -> str:
    """Make the folder `name` inside `folder` and return its path.  Never
    takes over anything already there (on any drive: one that ignores
    capitals says the name is taken)."""
    problem = name_problem(name)
    if problem:
        raise ChangeError(problem)
    path = os.path.join(folder, name)
    try:
        os.mkdir(path)
    except OSError as exc:
        raise ChangeError(describe_change_error(exc)) from None
    return path


def rename_item(folder: str, old: str, new: str) -> str:
    """Rename `old` to `new` inside `folder` and return the new path.  Never
    replaces anything; a link is renamed itself.  On a drive that ignores
    capitals, changing only the capitals ("movie" -> "Movie") goes through a
    temporary name, since the drive sees "Movie" as already there."""
    src = os.path.join(folder, old)
    if new == old:
        return src
    problem = name_problem(new)
    if problem:
        raise ChangeError(problem)
    dst = os.path.join(folder, new)
    try:
        sst = os.lstat(src)
        try:
            dst_st = os.lstat(dst)
        except FileNotFoundError:
            dst_st = None
        if dst_st is None:
            rename_noreplace(src, dst)
            return dst
        same = (os.path.samestat(sst, dst_st) and old.lower() == new.lower()
                and new not in os.listdir(folder))
        if not same:
            raise ChangeError(f"There's already something called “{shown_name(new)}” "
                              "in this folder.")
        # The drive sees "Movie" and "movie" as one: step aside to a name
        # of our own first, then take the new one.
        tmp = os.path.join(folder, f".ftptus-rename-{secrets.token_hex(6)}")
        rename_noreplace(src, tmp)
        try:
            rename_noreplace(tmp, dst)
        except OSError:
            try:
                rename_noreplace(tmp, src)
            except OSError:
                pass
            raise
    except OSError as exc:
        raise ChangeError(describe_change_error(exc)) from None
    return dst


def qt_trash(path: str) -> bool:
    """Move `path` to the desktop's trash with Qt (the freedesktop.org
    trash: the home folder's, or a drive's own .Trash folder).  A link goes
    itself.  False if it couldn't, including for a name that isn't UTF-8,
    which Qt can't name exactly (it might reach a different file)."""
    try:
        os.fsencode(path).decode("utf-8")
    except UnicodeDecodeError:
        return False
    from PySide6.QtCore import QFile
    return bool(QFile.moveToTrash(path))


def _cant_remove_in(folder: str) -> str:
    """Why nothing can be removed from `folder` at all ("" if it can)."""
    try:
        if os.statvfs(folder).f_flag & os.ST_RDONLY:
            return "This drive can only be read, not changed."
    except OSError:
        pass
    if not os.access(folder, os.W_OK | os.X_OK):
        return "Your account on this computer isn't allowed to change this folder."
    return ""


def move_to_trash(path: str, trash: Callable[[str], bool] | None = None) -> str:
    """Move one item to the trash.  Returns "trashed"; "gone" if it wasn't
    there any more; or "no-trash" if it is still there and couldn't go to
    the trash (the drive or network share has none it can use): ask before
    deleting it permanently.  Raises ChangeError when it couldn't be removed
    at all (a read-only drive, a folder you aren't allowed to change)."""
    trash = trash or qt_trash
    try:
        os.lstat(path)
    except FileNotFoundError:
        return "gone"
    except OSError as exc:
        raise ChangeError(describe_change_error(exc)) from None
    try:
        ok = trash(path)
    except Exception:  # noqa: BLE001 - a trash that fails is a trash we can't use
        ok = False
    if ok:
        return "trashed"
    if not os.path.lexists(path):
        return "gone"
    problem = _cant_remove_in(os.path.dirname(path) or "/")
    if problem:
        raise ChangeError(problem)
    return "no-trash"


def delete_permanently(path: str) -> None:
    """Delete `path` for good: a file, a link (only the link, never what it
    points to) or a folder with everything in it (links inside are removed,
    never followed).  Whatever can be deleted is; if anything couldn't,
    ChangeError says why."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ChangeError(describe_change_error(exc)) from None
    if not stat.S_ISDIR(st.st_mode):
        try:
            os.unlink(path)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise ChangeError(describe_change_error(exc)) from None
        return
    errors: list[BaseException] = []
    shutil.rmtree(path, onexc=lambda _fn, _p, exc: errors.append(exc))
    real = [e for e in errors if not isinstance(e, FileNotFoundError)]   # gone meanwhile: fine
    if real and os.path.lexists(path):
        raise ChangeError("Some things inside couldn't be deleted. "
                          + describe_change_error(real[0]))


# ---- the real computer ------------------------------------------------------------
class LocalBackend:
    """What the pane asks of the computer.  Every method but watch_path may
    block (a network share that stopped answering), so the pane calls them
    from worker threads.  Previews and tests hand the pane their own."""

    # How things go to the trash: path -> True if moved there (tests replace it).
    trasher: Callable[[str], bool] = staticmethod(qt_trash)

    def list_folder(self, path: str) -> FolderListing:
        """The folder's entries plus its drive's free space and filesystem;
        raises ListError."""
        try:
            listing = list_folder(path)
        except OSError as exc:
            raise classify_error(path, exc, self.missing_drive) from None
        listing.free, listing.drive = self.free_space(listing.path)
        listing.network = self.is_network(listing.path)
        listing.fstype = self.fs_type(listing.path)
        return listing

    # -- changes (each raises ChangeError, in plain words) --------------------
    def make_folder(self, folder: str, name: str) -> str:
        """Make `name` inside `folder`; returns its path."""
        return make_folder(folder, name)

    def rename(self, folder: str, old: str, new: str) -> str:
        """Rename `old` to `new` inside `folder` (never replacing anything);
        returns the new path."""
        return rename_item(folder, old, new)

    def move_to_trash(self, path: str) -> str:
        """"trashed", "gone" or "no-trash" (see localfs.move_to_trash)."""
        return move_to_trash(path, self.trasher)

    def delete(self, path: str) -> None:
        """Delete for good (a link itself, a folder with everything in it)."""
        delete_permanently(path)

    def folder_size(self, path: str, cancelled: Callable[[], bool] | None = None) -> tuple[int, bool]:
        return folder_size(path, cancelled)

    def free_space(self, path: str) -> tuple[int | None, str]:
        from . import fsinfo, places
        try:
            free = fsinfo.free_bytes(path)
            return (free if fsinfo.free_known(free) else None), places.drive_name(path)
        except Exception:  # noqa: BLE001 - free space is a nicety
            return None, ""

    def missing_drive(self, path: str) -> str:
        from . import places
        return places.missing_drive(path)

    def is_network(self, path: str) -> bool:
        """Is `path` on a network share (NFS, SMB, SSHFS…)?  Watching one for
        changes doesn't work (and can hang if the server goes quiet)."""
        from . import fsinfo
        try:
            return fsinfo.fstype(path).lower() in NETWORK_FS
        except Exception:  # noqa: BLE001
            return False

    def fs_type(self, path: str) -> str:
        """The filesystem `path` is on ("ext4", "exfat"…), "" if not known."""
        from . import fsinfo
        try:
            kind = fsinfo.fstype(path).lower()
        except Exception:  # noqa: BLE001
            return ""
        return "" if kind == "unknown" else kind

    def nearest_folder(self, path: str) -> str:
        return nearest_folder(path)

    def places(self, recent: list[str]) -> list[PlaceItem]:
        import getpass

        from . import fsinfo
        from .paths import HOME, default_downloads_dir
        home = str(HOME)
        desktop = documents = ""
        try:
            from PySide6.QtCore import QStandardPaths
            loc = QStandardPaths.StandardLocation
            desktop = QStandardPaths.writableLocation(loc.DesktopLocation)
            documents = QStandardPaths.writableLocation(loc.DocumentsLocation)
        except ImportError:
            pass
        try:
            user = getpass.getuser()
        except (OSError, KeyError):
            user = ""
        # A drive that isn't answering has no free space to show, and mustn't
        # keep the rest of the menu waiting.
        return build_places(home, str(default_downloads_dir()), desktop, documents, recent,
                            fsinfo.mounts(), user, isdir=fsinfo.is_folder,
                            free=lambda path: None if fsinfo.not_answering(path)
                            else fsinfo.free_bytes(path))

    def watch_path(self, path: str) -> str:
        """The folder on disk to watch for changes when `path` is open."""
        return path
