"""Destination filesystem detection and free-space checks.

Mounts come from /proc/self/mountinfo, read directly (no findmnt subprocess
on the GUI thread) and kept until the kernel says they changed (poll), or for
a few seconds where nothing says so (macOS): the window asks about the same
few folders many times a second while a menu or card is drawn.

Everything here may be called from the GUI thread.  A question about a drive
that can stop answering (a network share, FUSE) is put to it from a thread of
its own and waited for only briefly (_look); see not_answering().
"""
from __future__ import annotations

import errno
import logging
import os
import re
import select
import shutil
import stat
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .config import STAGING_FSTYPES
from .kiofuse import FSTYPE as KIO_FUSE_FSTYPE
from .paths import DEFAULT_STAGING

log = logging.getLogger(__name__)

MOUNTINFO = "/proc/self/mountinfo"
MOUNT_TABLE_TTL = 5.0        # seconds a parsed table is reused, if nothing reports changes

# Filesystems offered for the staging area.
LINUX_FSTYPES = frozenset({"ext2", "ext3", "ext4", "btrfs", "xfs", "f2fs", "zfs", "jfs", "reiserfs"})
STAGING_OK_FSTYPES = LINUX_FSTYPES
if sys.platform == "darwin":
    from .macos.mounts import MAC_FSTYPES
    STAGING_OK_FSTYPES = LINUX_FSTYPES | MAC_FSTYPES


@dataclass(frozen=True)
class Mount:
    target: str      # mount point
    fstype: str
    source: str      # device or server
    id: str = field(default="", compare=False)   # new each time it is mounted (Linux)


_OCTAL = re.compile(rb"\\([0-7]{3})")
_cache: tuple[str, float, tuple[Mount, ...]] | None = None
_table_lock = threading.RLock()
# The open mountinfo and its poll(): the kernel flags it when a mount changes.
_watched: tuple[str, int, object] | None = None      # (its path, descriptor, poll)


def _unescape(field: bytes) -> str:
    """mountinfo writes space, tab, newline and backslash as \\040 etc."""
    raw = _OCTAL.sub(lambda m: bytes([int(m.group(1), 8) & 0xFF]), field)
    return raw.decode("utf-8", "surrogateescape")


def parse_mountinfo(data: bytes) -> tuple[Mount, ...]:
    """Mounts in mountinfo order (a later mount on the same point hides an
    earlier one)."""
    out: list[Mount] = []
    for line in data.splitlines():
        fields = line.split(b" ")
        # id parent major:minor root target options [optional...] - fstype source super
        try:
            sep = fields.index(b"-", 6)
            out.append(Mount(_unescape(fields[4]), _unescape(fields[sep + 1]),
                             _unescape(fields[sep + 2]), fields[0].decode("ascii", "replace")))
        except (ValueError, IndexError):
            continue
    return tuple(out)


def _changes_reported() -> bool:
    """Does the system say when the mount table changes?  (Linux's own
    mountinfo does; a Mac, or a test's file, doesn't.)"""
    return sys.platform.startswith("linux") and MOUNTINFO.startswith("/proc/")


def _read_mountinfo() -> bytes:
    global _watched
    if not _changes_reported():
        with open(MOUNTINFO, "rb") as fh:
            return fh.read()
    if _watched is None or _watched[0] != MOUNTINFO:
        fd = os.open(MOUNTINFO, os.O_RDONLY | os.O_CLOEXEC)      # stays open
        poll = select.poll()
        poll.register(fd, select.POLLPRI)
        _watched = (MOUNTINFO, fd, poll)
    fd, parts = _watched[1], []
    os.lseek(fd, 0, os.SEEK_SET)
    while part := os.read(fd, 1 << 16):
        parts.append(part)
    return b"".join(parts)


def _still_good(now: float) -> bool:
    """Is the cached table still the current one?  (Asking clears the
    kernel's flag, so a changed table must be read again after this.)"""
    if _cache is None or _cache[0] != MOUNTINFO:
        return False
    if _changes_reported() and _watched is not None:
        return not _watched[2].poll(0)
    return now - _cache[1] < MOUNT_TABLE_TTL


def mounts() -> tuple[Mount, ...]:
    """Every mount, read again when it has changed (or, where the system
    doesn't say, when the cached table is older than MOUNT_TABLE_TTL)."""
    global _cache
    with _table_lock:
        now = time.monotonic()
        if _still_good(now):
            return _cache[2]
        if sys.platform == "darwin":         # no /proc: the system's own table
            from .macos.mounts import mount_table
            table = tuple(Mount(*row) for row in mount_table())
        else:
            try:
                table = parse_mountinfo(_read_mountinfo())
            except OSError as exc:
                log.warning("could not read %s: %s", MOUNTINFO, exc)
                table = ()
        _cache = (MOUNTINFO, now, table)
        return table


def forget_mounts() -> None:
    """Drop the cached mount table (e.g. right after a drive was plugged in)."""
    global _cache
    with _table_lock:
        _cache = None


def current_mounts() -> tuple[Mount, ...]:
    """mounts(), never a few seconds old: for what is decided by it (where a
    download is written, whether a drive is there), not only shown."""
    if not _changes_reported():
        forget_mounts()
    return mounts()


# ---- asking a drive that may not answer ------------------------------------------------
# A network share whose server has gone, or a FUSE drive whose program hangs,
# keeps whoever touches it waiting, for minutes or for good.  The mount table
# says which mount a path is on without touching it, so only paths on these are
# asked about in a thread of their own.  A thread that isn't back in time is
# left behind, and while it is, nothing else is sent to that mount.
ANSWER_WAIT = 0.5            # seconds a drive gets to answer
SLOW_WAIT = 0.05             # ... if it kept us waiting less than SLOW_FOR ago
SLOW_FOR = 30.0
_LOOK_TTL = 1.0              # what a drive like that said is good for this long
# Filesystems on a disk (or in memory): asked directly.  Any other can hang.
_DIRECT_FSTYPES = LINUX_FSTYPES | {
    "bcachefs", "apfs", "hfs", "hfsplus", "exfat", "vfat", "msdos", "ntfs", "ntfs3", "udf",
    "iso9660", "tmpfs", "ramfs", "devtmpfs", "devfs", "overlay", "squashfs", "proc", "sysfs"}
# What a drive that is mounted but not there any more says.
_GONE_ERRNOS = frozenset(getattr(errno, n) for n in (
    "EIO", "ENOTCONN", "ESTALE", "EHOSTDOWN", "EHOSTUNREACH", "ETIMEDOUT", "ENXIO", "ENODEV",
    "ECONNABORTED", "ECONNREFUSED", "ECONNRESET", "ENETDOWN", "ENETUNREACH", "EREMOTEIO",
    "ENOMEDIUM") if hasattr(errno, n))


class NotAnswering(OSError):
    """The drive at `mount` didn't answer: `hung` when it said nothing in
    time, else it answered that it has gone (its errno)."""

    def __init__(self, mount: Mount, code: int = errno.ETIMEDOUT, hung: bool = True) -> None:
        super().__init__(code, "the drive isn't answering", mount.target)
        self.mount = mount
        self.hung = hung


class _Indirect(Exception):
    """This path leads to a mount that has to be asked in a thread."""

    def __init__(self, mount: Mount) -> None:
        super().__init__(mount.target)
        self.mount = mount


def _is_empty(folder: Path) -> bool:
    with os.scandir(folder) as entries:
        return next(entries, None) is None


# What can be asked about a folder (looked up when asked, as tests replace them).
_FACTS: dict[str, Callable[[Path], object]] = {
    "stat": lambda p: os.stat(p),
    "usage": lambda p: shutil.disk_usage(p),
    "flags": lambda p: os.statvfs(p).f_flag,
    "writable": lambda p: os.access(p, os.W_OK),
    "empty": _is_empty,
}


class _Look:
    """What is at a path: `folder`, its real path or that of the nearest thing
    above it that exists; `exists`, whether that is the path itself; and the
    `mount` it is on.  get() is one of _FACTS about `folder`."""

    def __init__(self, folder: Path, exists: bool, mount: Mount | None) -> None:
        self.folder, self.exists, self.mount = folder, exists, mount
        self._facts: dict[str, object] = {}

    def get(self, fact: str):
        if fact not in self._facts:
            try:
                self._facts[fact] = _FACTS[fact](self.folder)
            except OSError as exc:
                self._facts[fact] = exc
        value = self._facts[fact]
        if isinstance(value, OSError):
            if self.mount is not None and value.errno in _GONE_ERRNOS:
                raise NotAnswering(self.mount, value.errno, hung=False)
            raise value
        return value


def _walk(path: str, touch: Callable[[Mount | None], None]) -> _Look:
    """Follow `path` folder by folder, links included, calling touch(mount)
    before anything on that mount is looked at.  A mount point is known to be
    a folder from the table alone."""
    table = mounts()
    by_target = {m.target: m for m in table}

    def holding(folder: str) -> Mount | None:
        while folder not in by_target and folder != "/":
            folder = os.path.dirname(folder)
        return by_target.get(folder)

    here, links = "/", 0
    todo = [part for part in reversed(path.split("/")) if part and part != "."]
    exists = True
    while todo:
        part = todo.pop()
        if part == "..":
            here = os.path.dirname(here)
            continue
        there = os.path.join(here, part)
        if there in by_target:
            here = there
            continue
        mount = holding(here)
        touch(mount)
        try:
            st = os.lstat(there)
            target = os.readlink(there) if stat.S_ISLNK(st.st_mode) else ""
        except (OSError, ValueError) as exc:        # ValueError: a NUL in the name
            code = getattr(exc, "errno", None)
            if mount is not None and mount.fstype == "autofs":
                by_target = {m.target: m for m in current_mounts()}
                if by_target.get(mount.target, mount).fstype == "autofs":
                    raise NotAnswering(mount, code, hung=False) from None   # couldn't be mounted
            if mount is not None and code in _GONE_ERRNOS:
                raise NotAnswering(mount, code, hung=False) from None
            exists = False              # not there, or not for us to see
            break
        if mount is not None and mount.fstype == "autofs":
            by_target = {m.target: m for m in current_mounts()}     # mounted by looking
        if not target:
            here = there
            continue
        links += 1
        if links > 40:                  # a loop
            exists = False
            break
        if target.startswith("/"):
            here = "/"
        todo.extend(part for part in reversed(target.split("/")) if part and part != ".")
    mount = holding(here)
    look = _Look(Path(here), exists, mount)
    if mount is not None and mount.fstype == "autofs":
        touch(mount)                    # its own folder: asking for space mounts it
        try:
            look.get("usage")
        except NotAnswering:
            raise
        except OSError as exc:
            raise NotAnswering(mount, exc.errno, hung=False) from None
        by_target = {m.target: m for m in current_mounts()}
        look = _Look(Path(here), exists, holding(here))
    return look


_ask_lock = threading.Lock()
_stuck: dict[tuple[str, str], threading.Thread] = {}      # mount -> the thread waiting for it
_slow: dict[tuple[str, str], float] = {}                  # mount -> when it last kept us waiting
_looks: dict[str, tuple[float, tuple[Mount, ...], _Look]] = {}


def _key(mount: Mount) -> tuple[str, str]:
    return mount.target, getattr(mount, "id", "")


def _refuse_if_stuck(mount: Mount) -> None:
    with _ask_lock:
        thread = _stuck.get(_key(mount))
        if thread is not None:
            if thread.is_alive():
                raise NotAnswering(mount)
            del _stuck[_key(mount)]


def _touch_directly(mount: Mount | None) -> None:
    if mount is not None and mount.fstype.lower() not in _DIRECT_FSTYPES:
        _refuse_if_stuck(mount)
        raise _Indirect(mount)


def _look(path: str | os.PathLike) -> _Look:
    """What is at `path`, without ever waiting long: NotAnswering when the
    drive it is on (or one a link on the way leads to) doesn't answer."""
    path = os.path.join(os.getcwd(), path) if not os.path.isabs(path) else os.fspath(path)
    try:
        look = _walk(path, _touch_directly)
        _touch_directly(look.mount)
        return look
    except _Indirect as exc:
        first = exc.mount
    table = mounts()
    with _ask_lock:
        kept = _looks.get(path)
        if kept is not None and kept[1] is table and time.monotonic() - kept[0] < _LOOK_TTL:
            return kept[2]
    at = [first]                        # the mount being asked, for when it hangs
    answer: list[object] = []

    def touch(mount: Mount | None) -> None:
        if mount is not None:
            _refuse_if_stuck(mount)
            at[0] = mount

    def work() -> None:
        try:
            look = _walk(path, touch)
            touch(look.mount)
            for fact in _FACTS:         # all of it now: nobody asks this drive again
                try:
                    look.get(fact)
                except OSError:
                    pass                # kept, for whoever asks for it
            answer.append(look)
        except Exception as exc:  # noqa: BLE001 - raised where it was asked
            answer.append(exc)

    thread = threading.Thread(target=work, name="ftptus-drive", daemon=True)
    with _ask_lock:
        slow = time.monotonic() - _slow.get(_key(first), -SLOW_FOR) < SLOW_FOR
    thread.start()
    thread.join(SLOW_WAIT if slow else ANSWER_WAIT)
    if not answer:
        mount = at[0]
        with _ask_lock:
            _stuck[_key(mount)] = thread
            _slow[_key(mount)] = time.monotonic()
        log.warning("the drive at %s (%s) isn't answering", mount.target, mount.fstype)
        raise NotAnswering(mount)
    if isinstance(answer[0], Exception):
        raise answer[0]
    with _ask_lock:
        if len(_looks) > 64:
            _looks.clear()
        _looks[path] = (time.monotonic(), table, answer[0])
    return answer[0]


def not_answering(path: str | os.PathLike) -> Mount | None:
    """The mount that keeps `path` from being reached: a network share or
    drive that is mounted but says nothing, or that it has gone.  None when
    `path` can be asked about (whether it exists or not)."""
    try:
        _look(path).get("flags")
    except NotAnswering as exc:
        return exc.mount
    except OSError:
        pass
    return None


def is_hung(path: str | os.PathLike) -> bool:
    """Is `path` on a drive that says nothing at all (it may yet)?"""
    try:
        _look(path).get("flags")
    except NotAnswering as exc:
        return exc.hung
    except OSError:
        pass
    return False


def is_folder(path: str | os.PathLike) -> bool:
    """os.path.isdir, without waiting for a drive that doesn't answer (False)."""
    try:
        look = _look(path)
        return look.exists and stat.S_ISDIR(look.get("stat").st_mode)
    except OSError:
        return False


def is_empty_or_gone(folder: str | os.PathLike) -> bool:
    """Is there no such folder, or nothing in it?  False when it can't be told."""
    try:
        look = _look(folder)
        return not look.exists or bool(look.get("empty"))
    except OSError:
        return False


def is_writable(folder: str | os.PathLike) -> bool:
    """May this account write in `folder` (or its nearest existing parent)?"""
    try:
        return bool(_look(folder).get("writable"))
    except OSError:
        return False


def mount_of(path: str | os.PathLike) -> Mount | None:
    """The mount holding `path` (or its nearest existing parent): the longest
    mount point that contains its real path.  For a drive that isn't answering,
    that drive's."""
    try:
        return _look(path).mount
    except NotAnswering as exc:
        return exc.mount


def fstype(path: str | os.PathLike) -> str:
    """Filesystem type of the mount holding `path` (nearest existing parent)."""
    m = mount_of(path)
    return m.fstype if m else "unknown"


def needs_staging(path: str | os.PathLike) -> bool:
    """Prepared in the staging folder first: NTFS, exFAT and FAT; a share
    opened through kio-fuse (it sends a file to the share only once it is
    closed); on a Mac network shares too (macos.mounts.MAC_NETWORK_STAGED);
    and a drive that isn't answering, which nothing may be written to directly."""
    current_mounts()
    kind = fstype(path).lower()
    if kind in STAGING_FSTYPES or kind == KIO_FUSE_FSTYPE:
        return True
    if sys.platform == "darwin":
        from .macos.mounts import MAC_NETWORK_STAGED
        if kind in MAC_NETWORK_STAGED:
            return True
    return not_answering(path) is not None


def mount_point(path: str | os.PathLike) -> str:
    m = mount_of(path)
    return m.target if m else "/"


def read_only(path: str | os.PathLike) -> bool:
    """Is the drive holding `path` (or its nearest existing parent) mounted
    read-only?  A Mac mounts drives formatted for Windows (NTFS) that way;
    Linux a damaged drive, or one mounted `ro`.  False when it can't be told."""
    try:
        return bool(_look(path).get("flags") & os.ST_RDONLY)
    except (OSError, AttributeError) as exc:
        log.debug("statvfs(%s) failed: %s", path, exc)
        return False


# Free space a drive doesn't report (a share opened through kio-fuse says it
# holds 0 bytes): large enough that no space check fails on it, and shown as
# nothing at all (free_known).
FREE_UNKNOWN = sys.maxsize


def free_known(free: int | None) -> bool:
    return free is not None and free < FREE_UNKNOWN


def free_bytes(path: str | os.PathLike) -> int:
    """Bytes free on the drive holding `path`; FREE_UNKNOWN when it doesn't
    say (it reports a size of 0); 0 when it can't be asked."""
    try:
        usage = _look(path).get("usage")
        return usage.free if usage.total else FREE_UNKNOWN
    except NotAnswering as exc:
        log.debug("no free space for %s: %s", path, exc)    # said once, in _look
        return 0
    except OSError as exc:
        log.warning("disk_usage(%s) failed: %s", path, exc)
        return 0


# Room a download always leaves on the drive it writes to: it stops before
# the drive gets any fuller, so the drive never runs out for everything else
# on it (the system, other programs).  A small drive keeps 5% of its size.
SPACE_FLOOR = 512 << 20


def space_floor(path: str | os.PathLike) -> int:
    """Bytes a download leaves free on the drive holding `path`: SPACE_FLOOR,
    or 5% of a drive smaller than 10 GiB; 0 when the drive doesn't say how
    big it is (FREE_UNKNOWN)."""
    try:
        total = _look(path).get("usage").total
    except OSError as exc:
        log.debug("disk_usage(%s) failed: %s", path, exc)
        return SPACE_FLOOR
    return min(SPACE_FLOOR, total // 20)


def same_filesystem(a: str | os.PathLike, b: str | os.PathLike) -> bool:
    def dev(p: str | os.PathLike) -> int | None:
        try:
            return _look(p).get("stat").st_dev
        except OSError:
            return None
    da, db = dev(a), dev(b)
    return da is not None and da == db


@dataclass
class SpaceCheck:
    ok: bool
    message: str = ""


HEADROOM = 1.02   # margin on top of the bytes needed, shared with the UI


def check_space(need: int, destination: str, staging: str | None, headroom: float = HEADROOM) -> SpaceCheck:
    """Verify both staging and destination can hold `need` bytes."""
    from .humanize import friendly_size as human_size   # GB, as the window shows

    required = int(need * headroom)
    checks: list[tuple[str, str]] = [("Destination", destination)]
    if staging and not same_filesystem(staging, destination):
        checks.append(("Staging area", staging))

    for label, path in checks:
        avail = free_bytes(path)
        if avail < required:
            return SpaceCheck(
                False,
                f"{label} ({mount_point(path)}) has {human_size(avail)} free but "
                f"{human_size(required)} is needed.",
            )
    return SpaceCheck(True)


@dataclass
class StagingCandidate:
    path: str
    fstype: str
    free: int
    mount: str

    @property
    def label(self) -> str:
        from .humanize import human_size
        return f"{self.path}  —  {self.fstype}, {human_size(self.free)} free"


def staging_candidates(current: str | None = None) -> list[StagingCandidate]:
    """Writable directories on Linux filesystems (APFS and HFS+ on macOS),
    best (most free space) first.

    Offered in Settings so the staging area can be put on a drive with room,
    rather than wherever the default happened to land.
    """
    # The app's default staging folder (in its cache folder, out of the way
    # and out of $HOME's backups) stands for whichever mount holds it; every
    # other mount gets a hidden folder at its top.
    default_mount = mount_point(DEFAULT_STAGING)

    seen: set[str] = set()
    out: list[StagingCandidate] = []
    for m in mounts():
        mount, kind = m.target, m.fstype
        if mount in seen or kind.lower() not in STAGING_OK_FSTYPES:
            continue
        seen.add(mount)

        if mount == default_mount:
            path = str(DEFAULT_STAGING)
        else:
            path = str(Path(mount) / ".ftptus-staging")

        # Writable where the folder would be created (its nearest existing
        # parent), not merely at the mount point.
        if not is_writable(path):
            continue
        out.append(
            StagingCandidate(path=path, fstype=kind, free=free_bytes(mount), mount=mount)
        )

    out.sort(key=lambda c: c.free, reverse=True)
    if current:
        current = str(current)
        if not any(c.path == current for c in out):
            out.insert(
                0,
                StagingCandidate(
                    path=current, fstype=fstype(current),
                    free=free_bytes(current), mount=mount_point(current),
                ),
            )
    return out
