"""Connection counts for the Details view without /proc (inventory item 4).

The same count_ssh_children and count_ftp_connections as ftptus/progress.py,
from psutil, which reads the process table through the system's own calls
(only your own processes, no admin rights needed).  Without psutil both
count 0, and the Details view shows no count.
"""
from __future__ import annotations

try:
    import psutil
except ImportError:                       # not bundled: no counts
    psutil = None                         # type: ignore[assignment]

_GONE = (psutil.Error,) if psutil is not None else ()


def count_ssh_children(pid: int) -> int:
    """How many ssh processes lftp has open (= live SFTP connections)."""
    if psutil is None:
        return 0
    try:
        pid = int(pid)
        if pid <= 0:
            return 0
        children = psutil.Process(pid).children(recursive=True)
    except (TypeError, ValueError, *_GONE):
        return 0
    count = 0
    for child in children:
        try:
            if child.name() == "ssh":
                count += 1
        except _GONE:
            continue
    return count


def count_ftp_connections(pid: int, port: int) -> int:
    """Established TCP connections of `pid` to remote port `port` (one per
    segment, as on Linux)."""
    if psutil is None:
        return 0
    try:
        pid, port = int(pid), int(port)
    except (TypeError, ValueError):
        return 0
    if pid <= 0 or not 0 < port <= 65535:
        return 0
    try:
        proc = psutil.Process(pid)
        conns = proc.net_connections("tcp") if hasattr(proc, "net_connections") \
            else proc.connections("tcp")
    except _GONE:
        return 0
    return sum(1 for c in conns
               if c.status == psutil.CONN_ESTABLISHED and c.raddr and c.raddr.port == port)
