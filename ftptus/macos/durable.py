"""Making a moved file durable on macOS (inventory item 14).

On macOS, fsync() hands the data to the drive but doesn't make the drive
write out its own cache, so a file that "was synced" can still be lost if a
USB drive is pulled or the power goes.  F_FULLFSYNC asks the drive to flush
its cache as well.  The staged copy of a download is deleted only after this
has returned, as on Linux.

Python has no os.fdatasync on macOS; the periodic syncs during a long move
(which only keep the last one short) use an ordinary fsync.
"""
from __future__ import annotations

import errno
import fcntl
import os
from pathlib import Path

# A filesystem that can't do a full sync (some network shares and FUSE
# drivers) answers with one of these; the ordinary fsync before it has done
# what it can.
_NOT_SUPPORTED = {errno.ENOTSUP, errno.EINVAL, errno.ENOTTY, errno.EOPNOTSUPP}


def full_sync(fd: int) -> None:
    """fsync, then ask the drive to flush its cache.  Raises OSError when
    the fsync fails or the flush fails for a reason other than "not
    supported"."""
    os.fsync(fd)
    try:
        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
    except OSError as exc:
        if exc.errno not in _NOT_SUPPORTED:
            raise


def sync_data(fd: int) -> None:
    """The periodic sync while a big file is copied."""
    os.fsync(fd)


def sync_file(fd: int) -> None:
    """The final sync of a copied file, before its staged copy is deleted."""
    full_sync(fd)


def sync_dir(path: Path) -> None:
    """Make a rename in `path` durable, drive cache included.  As on Linux,
    a folder that can't be opened or synced (FAT, exFAT, FUSE) is not an
    error."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        return
    try:
        full_sync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)
