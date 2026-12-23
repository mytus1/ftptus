"""Measuring how much of a transfer is done.

Downloads: lftp writes a segmented download at many offsets at once, so
st_size jumps to the full length almost immediately and is useless as a
progress signal.  The allocated block count is what grows with real data, so
that is what we read, clamped to the file length (a finished file allocates a
little more than its size because of block rounding).  Where the drive fills
the gaps itself (FILLS_GAPS), lftp's own status file says it instead.

Uploads: what lftp has read from the source, less what is still queued on
its connections (UploadMeter, and the notes above it).
"""
from __future__ import annotations

import logging
import os
import re
import stat
import sys
import time
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

# lftp's pget bookkeeping sidecar (and the copies older versions kept beside
# it); not part of the payload.
STATUS_SUFFIX = ".lftp-pget-status"
_SIDECAR_SUFFIXES = (STATUS_SUFFIX, STATUS_SUFFIX + ".good")


# APFS allocates the gaps under 16 MiB that a segmented download leaves
# between its parts, full of zeros, as soon as the file is flushed (measured
# on macOS 26).  Neither the block count nor SEEK_HOLE then says which parts
# have arrived.
FILLS_GAPS = sys.platform == "darwin"
# pget's smallest part is 1 MiB, so a shorter file is never written in parts.
_IN_PARTS_FROM = 2 << 20
_BEGUN_S = 3.0          # lftp first saves its status after about a second


def _status_done(path: str) -> int | None:
    """Bytes that have arrived, from the lftp status file at `path`.  None
    without a complete one (lftp's placeholder has no size)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            text = fh.read(64 * 1024).decode("ascii", "replace")
    except OSError:
        return None
    found = re.search(r"^size=(\d+)\s*$", text, re.M)
    pos = dict(re.findall(r"^(\d+)\.pos=(\d+)\s*$", text, re.M))
    limit = dict(re.findall(r"^(\d+)\.limit=(\d+)\s*$", text, re.M))
    if not found or not limit or pos.keys() != limit.keys():
        return None
    size = int(found[1])
    return max(0, size - sum(max(0, int(limit[n]) - int(pos[n])) for n in limit))


def _measure(st: os.stat_result, side: str | None, last: int | None) -> int:
    """Bytes of one file that have arrived.  `side`: its status file, None
    without one.  `last`: what it was measured at before, while lftp is
    writing it in parts; it stands while a drive that fills gaps leaves
    nothing to tell by, in the first moments of a run."""
    done = _done_from_stat(st)
    if not FILLS_GAPS or not done:
        return done
    if side is not None:
        arrived = _status_done(side)
        if arrived is not None:
            return min(arrived, done)
        return done if last is None else min(last, done)
    if last is not None and st.st_size >= _IN_PARTS_FROM \
            and abs(time.time() - st.st_mtime) < _BEGUN_S:
        return min(last, done)
    return done


def _done_from_stat(st: os.stat_result) -> int:
    if not stat.S_ISREG(st.st_mode) or not st.st_size:
        return 0
    return min(st.st_blocks * 512, st.st_size)


def file_done_bytes(path: str | os.PathLike) -> int:
    """Bytes of `path` actually on disk.  A symbolic link counts as nothing:
    it is never followed (it could point anywhere on this computer)."""
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    return _done_from_stat(st)


@dataclass
class PayloadScan:
    """What one pass over a download found."""
    done_bytes: int = 0                                     # payload bytes on disk
    status_files: list[str] = field(default_factory=list)  # lftp's pget status sidecars
    files: int = 0                                          # payload files seen
    # With per_file (a folder): each payload file's bytes on disk, by its path
    # inside the folder ("Extras/notes.txt"), and the files lftp is still
    # writing (a pget status file beside them).
    per_file: dict[str, int] = field(default_factory=dict)
    busy: set[str] = field(default_factory=set)


def scan_payload(root: str | os.PathLike, per_file: bool = False,
                 last: dict[str, int] | None = None) -> PayloadScan:
    """One pass over a download: bytes on disk (partially written files
    included) and lftp's status sidecars, which are not counted as payload.

    A folder is walked; anything else is measured as a single file, with its
    sidecar next to it.  Links are never followed: a linked folder is not
    entered, a linked file is not counted or listed.  `per_file`: a folder's
    files are also measured one by one (PayloadScan.per_file and busy).
    `last`, while lftp is writing in parts: what each file was measured at
    before, by the same paths ("" for a single file).  See _measure.
    """
    scan = PayloadScan()
    try:
        st = os.lstat(root)
    except OSError:
        st = None
    if st is None or not stat.S_ISDIR(st.st_mode):
        side = os.fspath(root) + STATUS_SUFFIX
        try:
            if stat.S_ISREG(os.lstat(side).st_mode):
                scan.status_files.append(side)
        except OSError:
            pass
        if st is not None:
            scan.done_bytes = _measure(st, side if scan.status_files else None,
                                       None if last is None else last.get("", 0))
            scan.files = 1
        return scan

    stack = [(os.fspath(root), "")]
    while stack:
        folder, inside = stack.pop()
        try:
            with os.scandir(folder) as found:
                entries = list(found)
                sides = ({e.name for e in entries if e.name.endswith(STATUS_SUFFIX)}
                         if FILLS_GAPS else ())
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append((entry.path, inside + entry.name + "/"))
                        elif not entry.is_file(follow_symlinks=False):
                            continue
                        elif entry.name.endswith(STATUS_SUFFIX):
                            scan.status_files.append(entry.path)
                            if per_file:
                                scan.busy.add(inside + entry.name[:-len(STATUS_SUFFIX)])
                        elif not entry.name.endswith(_SIDECAR_SUFFIXES):
                            side = entry.name + STATUS_SUFFIX
                            done = _measure(
                                entry.stat(follow_symlinks=False),
                                entry.path + STATUS_SUFFIX if side in sides else None,
                                None if last is None else last.get(inside + entry.name, 0))
                            scan.done_bytes += done
                            scan.files += 1
                            if per_file:
                                scan.per_file[inside + entry.name] = done
                    except OSError:
                        continue
        except OSError:
            continue
    return scan


def tree_done_bytes(root: str | os.PathLike) -> int:
    """Bytes on disk under `root`, counting partially written files.  Links
    are not followed: a linked folder is not entered, a linked file is not
    counted."""
    return scan_payload(root).done_bytes


def _ppid_map() -> dict[int, tuple[int, str]]:
    """pid -> (ppid, comm) for every readable process."""
    out: dict[int, tuple[int, str]] = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return out
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        try:
            with open(f"/proc/{pid}/stat", "rb") as fh:
                data = fh.read()
        except OSError:
            continue
        # comm is parenthesised and may itself contain spaces/parens.
        open_paren = data.find(b"(")
        close_paren = data.rfind(b")")
        if open_paren < 0 or close_paren < 0:
            continue
        comm = data[open_paren + 1:close_paren].decode("utf-8", "replace")
        rest = data[close_paren + 2:].split(b" ")
        if len(rest) < 2:
            continue
        try:
            ppid = int(rest[1])
        except ValueError:
            continue
        out[pid] = (ppid, comm)
    return out


def _count_by_scanning(pid: int) -> int:
    """count_ssh_children the slow way: every process in /proc.  Only used
    where the kernel has no /proc/<pid>/task/<tid>/children."""
    table = _ppid_map()
    children: dict[int, list[int]] = {}
    for child, (parent, _comm) in table.items():
        children.setdefault(parent, []).append(child)

    count = 0
    stack = [pid]
    seen = set()
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        for child in children.get(current, ()):
            comm = table.get(child, (0, ""))[1]
            if comm == "ssh":
                count += 1
            stack.append(child)
    return count


class _NoChildrenFile(Exception):
    pass


def _children(pid: int) -> list[int]:
    """Direct children of every thread of `pid` ([] once it has exited).
    Raises _NoChildrenFile if the kernel doesn't provide the list."""
    try:
        tasks = os.listdir(f"/proc/{pid}/task")
    except OSError:
        return []                    # gone already
    out: list[int] = []
    for tid in tasks:
        try:
            with open(f"/proc/{pid}/task/{tid}/children", "rb") as fh:
                out.extend(int(x) for x in fh.read().split())
        except FileNotFoundError:
            if os.path.isdir(f"/proc/{pid}/task/{tid}"):
                raise _NoChildrenFile from None
        except (OSError, ValueError):
            continue
    return out


def _comm(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/comm", "rb") as fh:
            return fh.read().strip().decode("utf-8", "replace")
    except OSError:
        return ""


def count_ssh_children(pid: int) -> int:
    """How many ssh processes lftp currently has open (= live connections).

    Walks only lftp's own descendants through /proc/<pid>/task/<tid>/children,
    rather than reading every process on the system each second.
    """
    if pid <= 0:
        return 0
    count = 0
    stack = [pid]
    seen: set[int] = set()
    try:
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            for child in _children(current):
                if _comm(child) == "ssh":
                    count += 1
                stack.append(child)
    except _NoChildrenFile:
        return _count_by_scanning(pid)
    return count


# ---- FTP connections ---------------------------------------------------------
# An FTP download is a single lftp process with one control connection per
# segment (each with its own data connection on a passive port), so the
# count is its established TCP connections to the server's control port.

_TCP_TABLES = ("/proc/net/tcp", "/proc/net/tcp6")
_TCP_ESTABLISHED = "01"


def _socket_inodes(pid: int) -> set[int]:
    """Inodes of the sockets `pid` has open; empty once it has exited or if
    its fds can't be read.  An fd that closes while we look is skipped."""
    try:
        fds = os.listdir(f"/proc/{pid}/fd")
    except OSError:
        return set()
    inodes: set[int] = set()
    for fd in fds:
        try:
            target = os.readlink(f"/proc/{pid}/fd/{fd}")
        except OSError:
            continue
        if target.startswith("socket:[") and target.endswith("]"):
            try:
                inodes.add(int(target[8:-1]))
            except ValueError:
                continue
    return inodes


def established_to_port(table: str, port: int) -> set[int]:
    """Socket inodes of the ESTABLISHED connections in a /proc/net/tcp or
    tcp6 table whose remote port is `port`.

    Each row is "sl local_address rem_address st ... uid timeout inode ...",
    addresses as hex "ADDR:PORT" (8 hex digits for IPv4, 32 for IPv6).  The
    header row and anything malformed are skipped.
    """
    out: set[int] = set()
    for row in table.splitlines():
        cols = row.split()
        if len(cols) < 10 or not cols[0].endswith(":") or cols[3] != _TCP_ESTABLISHED:
            continue
        _addr, sep, remote_port = cols[2].rpartition(":")
        try:
            if not sep or int(remote_port, 16) != port:
                continue
            inode = int(cols[9])
        except ValueError:
            continue
        if inode:
            out.add(inode)
    return out


def count_ftp_connections(pid: int, port: int) -> int:
    """How many connections an FTP download has open: established TCP
    connections of process `pid` to remote port `port` (the server's control
    port), from its /proc/<pid>/fd socket inodes matched against
    /proc/net/tcp and /proc/net/tcp6.

    The data connections (passive ports) are not counted, so this is one per
    segment, like count_ssh_children for SFTP.  0 when the process has gone
    or nothing can be read; a socket that opens or closes between the two
    reads is simply counted or not.
    """
    try:
        pid = int(pid)
        port = int(port)
    except (TypeError, ValueError):
        return 0
    if pid <= 0 or not 0 < port <= 65535:
        return 0
    inodes = _socket_inodes(pid)
    if not inodes:
        return 0
    matched: set[int] = set()
    for path in _TCP_TABLES:
        try:
            with open(path, encoding="ascii", errors="replace") as fh:
                table = fh.read()
        except OSError:
            continue                    # e.g. no IPv6 in this kernel
        matched |= established_to_port(table, port)
    return len(matched & inodes)


# ---- uploads -----------------------------------------------------------------
# An upload's bytes can't be read off the disk the way a download's can, and
# the server isn't asked (that would cost a connection and round trips every
# second).  What lftp has *read* from the source is exact and costs a few
# /proc reads:
#
#   - A single file: the file position of lftp's open descriptor on it
#     (/proc/<pid>/fdinfo/<fd>, "pos:").  lftp reads the file front to back,
#     and a resumed upload (`put -c`) first seeks to the size the server
#     already has, so the position counts that part too.
#   - A folder (`mirror -R`, several files at once, files that finish between
#     two polls, files skipped on a resume): the bytes lftp's main thread has
#     read in total (/proc/<pid>/task/<pid>/io, "rchar"), counted from when
#     it started, on top of what earlier attempts had done.  rchar also
#     counts lftp reading the server's replies and its own settings: measured
#     against pyftpdlib, ~42 KB for a 27 MiB tree of 22 files (0.15%).  The
#     thread's own figure, not the whole process's: the process figure adds
#     each ssh lftp waits for when it exits (its reads are the upload again).
#
# Read is not sent: what lftp has written to a socket may still be waiting in
# the kernel (up to net.ipv4.tcp_wmem's 4 MiB a connection), which on a slow
# upstream link is seconds of transfer.  So the bytes still queued on lftp's
# connections (and, for SFTP, on its ssh processes' connections) are taken
# off: /proc/net/tcp's tx_queue, the bytes the server hasn't acknowledged.

def read_rchar(pid: int) -> int | None:
    """Bytes the main thread of `pid` has read (any file, pipe or socket),
    or None if it has gone or can't be read."""
    try:
        with open(f"/proc/{int(pid)}/task/{int(pid)}/io", "rb") as fh:
            for line in fh.read().splitlines():
                if line.startswith(b"rchar:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def _fd_pos(pid: int, fd: str) -> int | None:
    try:
        with open(f"/proc/{pid}/fdinfo/{fd}", "rb") as fh:
            for line in fh.read().splitlines():
                if line.startswith(b"pos:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def source_offset(pid: int, dev: int, ino: int) -> int | None:
    """How far `pid` has read into the file (dev, ino): the largest position
    among its descriptors open on that file, or None if it has none open (not
    yet, or not any more) or has gone.  The file is matched by device and
    inode, not by name, so a rename or an odd name changes nothing."""
    try:
        pid = int(pid)
        fds = os.listdir(f"/proc/{pid}/fd")
    except (OSError, TypeError, ValueError):
        return None
    best = None
    for fd in fds:
        try:
            st = os.stat(f"/proc/{pid}/fd/{fd}")      # the file the descriptor is open on
        except OSError:
            continue
        if st.st_ino != ino or st.st_dev != dev or not stat.S_ISREG(st.st_mode):
            continue
        pos = _fd_pos(pid, fd)
        if pos is not None and (best is None or pos > best):
            best = pos
    return best


def ssh_processes(pid: int) -> list[int]:
    """The ssh processes below `pid` (SFTP's connections)."""
    if pid <= 0:
        return []
    found: list[int] = []
    stack = [pid]
    seen: set[int] = set()
    try:
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            for child in _children(current):
                if _comm(child) == "ssh":
                    found.append(child)
                stack.append(child)
    except _NoChildrenFile:
        table = _ppid_map()
        kids: dict[int, list[int]] = {}
        for child, (parent, _comm_name) in table.items():
            kids.setdefault(parent, []).append(child)
        found, stack, seen = [], [pid], set()
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            for child in kids.get(current, ()):
                if table.get(child, (0, ""))[1] == "ssh":
                    found.append(child)
                stack.append(child)
    return found


def queued_in_table(table: str, inodes: set[int]) -> int:
    """Sum of tx_queue (bytes sent but not yet acknowledged by the other end)
    over the ESTABLISHED connections in a /proc/net/tcp or tcp6 table whose
    socket inode is in `inodes`.  Row: "sl local rem st tx_queue:rx_queue
    ... inode ...", the queues in hex."""
    total = 0
    for row in table.splitlines():
        cols = row.split()
        if len(cols) < 10 or not cols[0].endswith(":") or cols[3] != _TCP_ESTABLISHED:
            continue
        try:
            if int(cols[9]) not in inodes:
                continue
            total += int(cols[4].split(":", 1)[0], 16)
        except (ValueError, IndexError):
            continue
    return total


def unsent_bytes(pids) -> int:
    """Bytes the processes `pids` have written to their TCP connections that
    the other end hasn't acknowledged yet.  0 when nothing can be read."""
    inodes: set[int] = set()
    for pid in pids:
        try:
            inodes |= _socket_inodes(int(pid))
        except (TypeError, ValueError):
            continue
    if not inodes:
        return 0
    total = 0
    for path in _TCP_TABLES:
        try:
            with open(path, encoding="ascii", errors="replace") as fh:
                total += queued_in_table(fh.read(), inodes)
        except OSError:
            continue
    return total


# A folder's progress where there is no rchar to read (macOS: set below).
FolderReads = None


class UploadMeter:
    """Bytes of one lftp run's upload that have left this computer, sampled
    once a poll (see the notes above).  Never goes down during a run; starts
    at `base`, what earlier attempts are known to have sent."""

    def __init__(self, source: str | os.PathLike, is_dir: bool, base: int = 0,
                 pid: int | None = None) -> None:
        self.is_dir = bool(is_dir)
        self.done = max(0, int(base or 0))
        self._base = self.done
        self._ident: tuple[int, int] | None = None
        self._size = 0
        self._seen_open = False
        if not self.is_dir:
            try:
                st = os.lstat(source)
            except OSError:
                st = None
            if st is not None and stat.S_ISREG(st.st_mode):
                self._ident = (st.st_dev, st.st_ino)
                self._size = st.st_size
        # Read straight after lftp starts: it has read next to nothing yet.
        self._rchar0 = read_rchar(pid) if (self.is_dir and pid) else None
        # Where there is no rchar (macOS), the folder's open files are read.
        self._folder = (FolderReads(source, resumed=self._base > 0)
                        if self.is_dir and FolderReads is not None else None)

    def _read(self, pid: int) -> int | None:
        if self._folder is not None:
            got = self._folder.read(pid)
            return None if got is None else self._base + got
        if self.is_dir:
            now = read_rchar(pid)
            if now is None:
                return None
            if self._rchar0 is None:
                self._rchar0 = 0
            return self._base + max(0, now - self._rchar0)
        if self._ident is None:
            return None
        pos = source_offset(pid, *self._ident)
        if pos is not None:
            self._seen_open = True
            return pos
        # Closed again after being read: lftp read all of it and is waiting
        # for the server to confirm (or is about to report an error and exit).
        return self._size if self._seen_open else None

    def sample(self, pid: int) -> int:
        read = self._read(pid)
        if read is None:
            return self.done
        value = read - unsent_bytes([pid, *ssh_processes(pid)])
        if value > self.done:
            self.done = value
        return self.done


class RateMeter:
    """Exponentially smoothed transfer rate, with an ETA."""

    def __init__(self, alpha: float = 0.3) -> None:
        self.alpha = alpha
        self._last_bytes: int | None = None
        self._last_time: float | None = None
        self.rate: float = 0.0

    def update(self, done: int, now: float) -> float:
        if self._last_bytes is None or self._last_time is None:
            self._last_bytes, self._last_time = done, now
            return self.rate
        elapsed = now - self._last_time
        if elapsed <= 0:
            return self.rate
        delta = done - self._last_bytes
        self._last_bytes, self._last_time = done, now
        if delta < 0:   # file replaced or truncated; restart the estimate
            self.rate = 0.0
            return self.rate
        sample = delta / elapsed
        self.rate = sample if self.rate <= 0 else (
            self.alpha * sample + (1 - self.alpha) * self.rate
        )
        return self.rate

    def eta(self, done: int, total: int) -> float | None:
        if total <= 0 or self.rate <= 0 or done >= total:
            return None
        return (total - done) / self.rate

    def reset(self) -> None:
        self._last_bytes = None
        self._last_time = None
        self.rate = 0.0


# macOS has no /proc: connection counts come from psutil there
# (ftptus/macos/procinfo.py), and a file's upload progress from libproc
# (ftptus/macos/fdinfo.py).  A folder's upload progress has no rchar to read
# there: it comes from the folder's files lftp has open (FolderReads).
if sys.platform == "darwin":
    from .macos.procinfo import count_ftp_connections, count_ssh_children  # noqa: E402,F401,F811
    from .macos.fdinfo import (  # noqa: E402,F401,F811
        FolderReads, read_rchar, source_offset, ssh_processes, unsent_bytes,
    )
