"""Upload progress without /proc (inventory item 25).

The same source_offset, unsent_bytes and ssh_processes as ftptus/progress.py,
read through libproc, the system library behind Activity Monitor and lsof
(only your own processes, no admin rights needed):

  - how far lftp has read into the file it uploads: its descriptors
    (proc_pidinfo PROC_PIDLISTFDS), and for each one open on a file, the
    file's device, inode and offset (proc_pidfdinfo PROC_PIDFDVNODEPATHINFO);
  - what still waits to be sent: each TCP socket's send buffer
    (proc_pidfdinfo PROC_PIDFDSOCKETINFO, soi_snd.sbi_cc), the bytes the
    other end hasn't acknowledged yet, like Linux's tx_queue.

macOS has no per-process count of bytes read (Linux's rchar), so read_rchar
says None.  A folder's upload progress comes from FolderReads instead: the
files under the folder that lftp has open for reading (the kernel gives each
one's path, size and offset), counted whole once lftp has closed them.  A
small file opened and closed between two polls is never seen, so it counts
only when lftp finishes: the figure runs a little behind, never ahead.

The structures are read at fixed offsets from <sys/proc_info.h>; their sizes
are checked against what the kernel answers, and anything unexpected reads
as "nothing known" (None or 0), never as a wrong number.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import socket
import stat
import struct

try:
    import psutil
except ImportError:                       # not bundled: no ssh children found
    psutil = None                         # type: ignore[assignment]

PROC_PIDLISTFDS = 1
PROX_FDTYPE_VNODE = 1
PROX_FDTYPE_SOCKET = 2
PROC_PIDFDVNODEPATHINFO = 2
PROC_PIDFDSOCKETINFO = 3

FDINFO_SIZE = 8                           # struct proc_fdinfo
VNODE_PATH_INFO_SIZE = 1200               # struct vnode_fdinfowithpath
SOCKET_INFO_SIZE = 792                    # struct socket_fdinfo

# struct proc_fileinfo (24 bytes) starts both: fi_openflags (the kernel's
# FREAD/FWRITE) at 0, fi_offset at 8.
_FLAGS = struct.Struct("=I")
_FREAD, _FWRITE = 1, 2
_OFFSET = struct.Struct("=q")
_OFFSET_AT = 8
# vnode_fdinfowithpath: then vinfo_stat, vst_dev (u32) at 24, vst_mode (u16)
# at 28, vst_ino (u64) at 32.
_VNODE = struct.Struct("=IH2xQ")
_VNODE_AT = 24
# vinfo_stat's vst_size (i64) at 24+88; vnode_info is 152 bytes, so the path
# (MAXPATHLEN, NUL-terminated, symbolic links resolved) is at 24+152.
_SIZE = struct.Struct("=q")
_SIZE_AT = 24 + 88
_PATH_AT = 24 + 152
# socket_fdinfo: socket_info starts at 24; soi_protocol (int) at 24+156,
# soi_family (int) at 24+160, soi_snd.sbi_cc (u32) at 24+208.
_PROTO_FAMILY = struct.Struct("=ii")
_PROTO_AT = 24 + 156
_SEND_CC = struct.Struct("=I")
_SEND_CC_AT = 24 + 208
_IPPROTO_TCP = 6
_INET = {socket.AF_INET, socket.AF_INET6}

_lib = None


def _libproc():
    global _lib
    if _lib is None:
        path = ctypes.util.find_library("proc")
        _lib = ctypes.CDLL(path, use_errno=True) if path else False
        if _lib:
            _lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64,
                                          ctypes.c_void_p, ctypes.c_int]
            _lib.proc_pidinfo.restype = ctypes.c_int
            _lib.proc_pidfdinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                            ctypes.c_void_p, ctypes.c_int]
            _lib.proc_pidfdinfo.restype = ctypes.c_int
    return _lib or None


def _fds(pid: int, kind: int) -> list[int] | None:
    """`pid`'s open descriptors of one type; None when it has gone (or
    libproc can't be read)."""
    lib = _libproc()
    if lib is None or pid <= 0:
        return None
    for _ in range(3):                    # it may open more between the two calls
        need = lib.proc_pidinfo(pid, PROC_PIDLISTFDS, 0, None, 0)
        if need <= 0:
            return None
        room = need + 32 * FDINFO_SIZE
        buf = ctypes.create_string_buffer(room)
        got = lib.proc_pidinfo(pid, PROC_PIDLISTFDS, 0, buf, room)
        if got <= 0:
            return None
        if got < room:
            break
    raw = buf.raw[:got - got % FDINFO_SIZE]
    return [fd for fd, fdtype in struct.iter_unpack("=iI", raw) if fdtype == kind]


def _fdinfo(pid: int, fd: int, flavor: int, size: int) -> bytes | None:
    lib = _libproc()
    if lib is None:
        return None
    buf = ctypes.create_string_buffer(size)
    if lib.proc_pidfdinfo(pid, fd, flavor, buf, size) != size:
        return None                       # closed meanwhile, or not that kind
    return buf.raw


def source_offset(pid: int, dev: int, ino: int) -> int | None:
    """How far `pid` has read into the file (dev, ino): the largest offset
    among its descriptors open on that file, or None if it has none open or
    has gone.  Matched by device and inode, as on Linux."""
    try:
        pid, dev, ino = int(pid), int(dev), int(ino)
    except (TypeError, ValueError):
        return None
    best = None
    for fd in _fds(pid, PROX_FDTYPE_VNODE) or ():
        raw = _fdinfo(pid, fd, PROC_PIDFDVNODEPATHINFO, VNODE_PATH_INFO_SIZE)
        if raw is None:
            continue
        vdev, mode, vino = _VNODE.unpack_from(raw, _VNODE_AT)
        if vino != ino or vdev != dev & 0xFFFFFFFF or not stat.S_ISREG(mode):
            continue
        (pos,) = _OFFSET.unpack_from(raw, _OFFSET_AT)
        if pos >= 0 and (best is None or pos > best):
            best = pos
    return best


def _unsent(pid: int) -> int:
    total = 0
    for fd in _fds(pid, PROX_FDTYPE_SOCKET) or ():
        raw = _fdinfo(pid, fd, PROC_PIDFDSOCKETINFO, SOCKET_INFO_SIZE)
        if raw is None:
            continue
        proto, family = _PROTO_FAMILY.unpack_from(raw, _PROTO_AT)
        if proto != _IPPROTO_TCP or family not in _INET:
            continue
        total += _SEND_CC.unpack_from(raw, _SEND_CC_AT)[0]
    return total


def files_read_under(pid: int, root: bytes) -> dict[tuple[int, int], tuple[int, int]] | None:
    """The regular files below the folder `root` (a resolved path, as bytes)
    that `pid` has open for reading only: (device, inode) -> (offset, size),
    the furthest offset when one is open twice.  None when `pid` has gone."""
    fds = _fds(pid, PROX_FDTYPE_VNODE)
    if fds is None:
        return None
    prefix = root.rstrip(b"/") + b"/"
    found: dict[tuple[int, int], tuple[int, int]] = {}
    for fd in fds:
        raw = _fdinfo(pid, fd, PROC_PIDFDVNODEPATHINFO, VNODE_PATH_INFO_SIZE)
        if raw is None:
            continue
        (flags,) = _FLAGS.unpack_from(raw, 0)
        vdev, mode, vino = _VNODE.unpack_from(raw, _VNODE_AT)
        if flags & (_FREAD | _FWRITE) != _FREAD or not stat.S_ISREG(mode):
            continue
        path = raw[_PATH_AT:].split(b"\0", 1)[0]
        if not path.startswith(prefix):
            continue
        (pos,) = _OFFSET.unpack_from(raw, _OFFSET_AT)
        (size,) = _SIZE.unpack_from(raw, _SIZE_AT)
        if pos < 0 or size < 0:
            continue
        key = (vdev, vino)
        if key not in found or pos > found[key][0]:
            found[key] = (pos, size)
    return found


class FolderReads:
    """How much of the files in the folder `source` one lftp run (`mirror
    -R`) has read, sampled once a poll.  A file lftp has closed counts whole;
    one it has open counts up to its offset.

    On a resumed run (`resumed`), lftp seeks past what the server already
    has, which earlier attempts account for, so each file counts from the
    offset it was first seen at.  On a fresh run every file counts from 0."""

    def __init__(self, source, resumed: bool = False) -> None:
        self._root = os.fsencode(os.path.realpath(os.fsdecode(source)))
        self._resumed = bool(resumed)
        self._start: dict[tuple[int, int], int] = {}
        self._open: dict[tuple[int, int], tuple[int, int]] = {}
        self._closed: dict[tuple[int, int], int] = {}

    def read(self, pid: int) -> int | None:
        """Bytes read this run, or None when nothing can be said (lftp has
        gone: a file it held then may have been cut short)."""
        try:
            now = files_read_under(int(pid), self._root)
        except (TypeError, ValueError):
            return None
        if now is None:
            return None
        for key, (_, size) in self._open.items():
            if key not in now:
                self._closed[key] = max(0, size - self._start.get(key, 0))
        for key, (pos, _) in now.items():
            self._closed.pop(key, None)       # opened again (a retry)
            if key not in self._start:
                self._start[key] = pos if self._resumed else 0
        self._open = now
        return (sum(self._closed.values())
                + sum(max(0, pos - self._start[key]) for key, (pos, _) in now.items()))


def unsent_bytes(pids) -> int:
    """Bytes the processes `pids` have written to their TCP connections that
    the other end hasn't acknowledged yet.  0 when nothing can be read."""
    total = 0
    for pid in pids:
        try:
            total += _unsent(int(pid))
        except (TypeError, ValueError):
            continue
    return total


def ssh_processes(pid: int) -> list[int]:
    """The ssh processes below `pid` (SFTP's connections)."""
    if psutil is None or pid <= 0:
        return []
    try:
        children = psutil.Process(int(pid)).children(recursive=True)
    except (TypeError, ValueError, psutil.Error):
        return []
    found = []
    for child in children:
        try:
            if child.name() == "ssh":
                found.append(child.pid)
        except psutil.Error:
            continue
    return found


def read_rchar(pid: int) -> int | None:
    """macOS keeps no count of the bytes a process has read: unknown."""
    return None
