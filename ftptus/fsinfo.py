"""Destination filesystem detection and free-space checks.

Mounts come from /proc/self/mountinfo, read directly (no findmnt subprocess
on the GUI thread) and cached for a few seconds: the window asks about the
same few folders many times a second while a menu or card is drawn.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .config import STAGING_FSTYPES
from .kiofuse import FSTYPE as KIO_FUSE_FSTYPE
from .paths import DEFAULT_STAGING

log = logging.getLogger(__name__)

MOUNTINFO = "/proc/self/mountinfo"
MOUNT_TABLE_TTL = 5.0        # seconds a parsed mount table is reused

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


_OCTAL = re.compile(rb"\\([0-7]{3})")
_cache: tuple[str, float, tuple[Mount, ...]] | None = None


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
                             _unescape(fields[sep + 2])))
        except (ValueError, IndexError):
            continue
    return tuple(out)


def mounts() -> tuple[Mount, ...]:
    """Every mount, re-read when the cached table is older than MOUNT_TABLE_TTL."""
    global _cache
    now = time.monotonic()
    if _cache is not None and _cache[0] == MOUNTINFO and now - _cache[1] < MOUNT_TABLE_TTL:
        return _cache[2]
    if sys.platform == "darwin":         # no /proc: the system's own table
        from .macos.mounts import mount_table
        table = tuple(Mount(*row) for row in mount_table())
    else:
        try:
            with open(MOUNTINFO, "rb") as fh:
                table = parse_mountinfo(fh.read())
        except OSError as exc:
            log.warning("could not read %s: %s", MOUNTINFO, exc)
            table = ()
    _cache = (MOUNTINFO, now, table)
    return table


def forget_mounts() -> None:
    """Drop the cached mount table (e.g. right after a drive was plugged in)."""
    global _cache
    _cache = None


def _nearest_existing(path: str | os.PathLike) -> Path:
    target = Path(path)
    while not target.exists() and target != target.parent:
        target = target.parent
    return target


def mount_of(path: str | os.PathLike) -> Mount | None:
    """The mount holding `path` (or its nearest existing parent): the longest
    mount point that contains its real path."""
    real = os.path.realpath(_nearest_existing(path))
    best: Mount | None = None
    for m in mounts():
        t = m.target
        if t == "/" or real == t or real.startswith(t.rstrip("/") + "/"):
            if best is None or len(t) >= len(best.target):
                best = m
    return best


def fstype(path: str | os.PathLike) -> str:
    """Filesystem type of the mount holding `path` (nearest existing parent)."""
    m = mount_of(path)
    return m.fstype if m else "unknown"


def needs_staging(path: str | os.PathLike) -> bool:
    """Prepared in the staging folder first: NTFS, exFAT and FAT; a share
    opened through kio-fuse (it sends a file to the share only once it is
    closed); on a Mac network shares too (macos.mounts.MAC_NETWORK_STAGED)."""
    kind = fstype(path).lower()
    if kind in STAGING_FSTYPES or kind == KIO_FUSE_FSTYPE:
        return True
    if sys.platform == "darwin":
        from .macos.mounts import MAC_NETWORK_STAGED
        return kind in MAC_NETWORK_STAGED
    return False


def mount_point(path: str | os.PathLike) -> str:
    m = mount_of(path)
    return m.target if m else "/"


def read_only(path: str | os.PathLike) -> bool:
    """Is the drive holding `path` (or its nearest existing parent) mounted
    read-only?  A Mac mounts drives formatted for Windows (NTFS) that way;
    Linux a damaged drive, or one mounted `ro`.  False when it can't be told."""
    target = _nearest_existing(path)
    try:
        return bool(os.statvfs(target).f_flag & os.ST_RDONLY)
    except (OSError, AttributeError) as exc:
        log.debug("statvfs(%s) failed: %s", target, exc)
        return False


# Free space a drive doesn't report (a share opened through kio-fuse says it
# holds 0 bytes): large enough that no space check fails on it, and shown as
# nothing at all (free_known).
FREE_UNKNOWN = sys.maxsize


def free_known(free: int | None) -> bool:
    return free is not None and free < FREE_UNKNOWN


def free_bytes(path: str | os.PathLike) -> int:
    """Bytes free on the drive holding `path`; FREE_UNKNOWN when it doesn't
    say (it reports a size of 0)."""
    target = _nearest_existing(path)
    try:
        usage = shutil.disk_usage(target)
        return usage.free if usage.total else FREE_UNKNOWN
    except OSError as exc:
        log.warning("disk_usage(%s) failed: %s", target, exc)
        return 0


# Room a download always leaves on the drive it writes to: it stops before
# the drive gets any fuller, so the drive never runs out for everything else
# on it (the system, other programs).  A small drive keeps 5% of its size.
SPACE_FLOOR = 512 << 20


def space_floor(path: str | os.PathLike) -> int:
    """Bytes a download leaves free on the drive holding `path`: SPACE_FLOOR,
    or 5% of a drive smaller than 10 GiB; 0 when the drive doesn't say how
    big it is (FREE_UNKNOWN)."""
    target = _nearest_existing(path)
    try:
        total = shutil.disk_usage(target).total
    except OSError as exc:
        log.debug("disk_usage(%s) failed: %s", target, exc)
        return SPACE_FLOOR
    return min(SPACE_FLOOR, total // 20)


def same_filesystem(a: str | os.PathLike, b: str | os.PathLike) -> bool:
    def dev(p: str | os.PathLike) -> int | None:
        try:
            return os.stat(_nearest_existing(p)).st_dev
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
        if not os.access(_nearest_existing(path), os.W_OK):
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
