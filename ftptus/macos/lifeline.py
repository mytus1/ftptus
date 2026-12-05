"""lftp never outliving the app, without a parent-death signal (inventory item 3).

Linux starts lftp under `setpriv --pdeathsig TERM`, so the kernel stops it
when the app goes.  macOS has nothing like that, so one small reaper process
runs beside the app instead.  It reads lines from a pipe the app holds open:

    add <pgid>      a new lftp process group (each lftp runs in its own)
    del <pgid>      that lftp has ended or was stopped by the app

When the pipe closes (the app quit, crashed or was killed), the reaper sends
SIGTERM to every group still listed, waits up to GRACE seconds, then sends
SIGKILL to what is left, and exits.  A normal quit stops lftp first, so the
list is empty by then and the reaper just exits.

The reaper is `python -m ftptus.macos.lifeline`, started with the app's own
Python (the bundle's, or the one running a source checkout).  It runs in its
own session, so a Ctrl+C in a terminal or a signal to the app's group never
reaches it before the app has gone.  It is plain POSIX and runs on Linux too,
which is how its tests run there; the app uses it only on macOS.
"""
from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

GRACE = 5.0          # seconds between SIGTERM and SIGKILL
_POLL = 0.1


# ---- the reaper ------------------------------------------------------------------
def _alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:       # someone else's group now: not ours to stop
        return False
    return True


def stop_groups(groups: set[int], grace: float = GRACE) -> None:
    """SIGTERM every group, then SIGKILL whatever is still there after `grace`."""
    for pgid in groups:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + grace
    left = {g for g in groups if _alive(g)}
    while left and time.monotonic() < deadline:
        time.sleep(_POLL)
        left = {g for g in left if _alive(g)}
    for pgid in left:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass


def parse_line(line: bytes) -> tuple[str, int] | None:
    """("add" | "del", pgid) for a well-formed line, else None."""
    parts = line.split()
    if len(parts) != 2 or parts[0] not in (b"add", b"del"):
        return None
    try:
        pgid = int(parts[1])
    except ValueError:
        return None
    if pgid <= 1:                 # 0 and 1 would mean "our group" and init
        return None
    return parts[0].decode(), pgid


def serve(stream, grace: float = GRACE) -> set[int]:
    """Follow `stream` (binary, line by line) until it ends, then stop every
    group still listed.  Returns the groups it stopped."""
    groups: set[int] = set()
    for line in stream:
        parsed = parse_line(line)
        if parsed is None:
            continue
        op, pgid = parsed
        if op == "add":
            groups.add(pgid)
        else:
            groups.discard(pgid)
    if groups:
        stop_groups(groups, grace)
    return groups


def main() -> int:
    # The app's own signals are not ours: only the pipe closing ends this.
    for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, signal.SIG_IGN)
    serve(sys.stdin.buffer)
    return 0


# ---- the app's side --------------------------------------------------------------
class Lifeline:
    """The app's end of the pipe.  Started on first use; thread-safe."""

    def __init__(self, argv: list[str] | None = None) -> None:
        self._argv = argv
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._failed = False

    def _command(self) -> list[str]:
        return self._argv or [sys.executable, "-m", "ftptus.macos.lifeline"]

    def _start(self) -> subprocess.Popen | None:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        if self._failed:
            return None
        env = dict(os.environ)
        # Find this very package, also from a source checkout.
        root = str(Path(__file__).resolve().parents[2])
        env["PYTHONPATH"] = os.pathsep.join(p for p in (root, env.get("PYTHONPATH", "")) if p)
        try:
            self._proc = subprocess.Popen(
                self._command(), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True, env=env, close_fds=True)
        except OSError as exc:
            log.warning("could not start the lftp reaper: %s", exc)
            self._failed = True
            return None
        log.debug("lftp reaper started: pid %s", self._proc.pid)
        return self._proc

    def _send(self, op: str, pgid: int) -> None:
        with self._lock:
            proc = self._start()
            if proc is None or proc.stdin is None:
                return
            try:
                proc.stdin.write(f"{op} {int(pgid)}\n".encode())
                proc.stdin.flush()
            except OSError as exc:
                log.warning("the lftp reaper went away: %s", exc)
                self._proc = None

    def add(self, pgid: int) -> None:
        self._send("add", pgid)

    def remove(self, pgid: int) -> None:
        if self._proc is not None:
            self._send("del", pgid)

    def close(self) -> None:
        """Close the pipe: the reaper stops what is still listed and exits."""
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is not None and proc.stdin is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main())
