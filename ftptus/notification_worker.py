"""Keep OS notification helpers off the GUI thread, one process at a time."""
from __future__ import annotations

import logging
import subprocess
import threading
from collections import deque

log = logging.getLogger(__name__)


class NotificationWorker:
    """Fold a backlog into a single reminder to check the Transfers list."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._lock = threading.Lock()
        self._pending: deque[list[str]] = deque()
        self._running = False
        self._combined = False

    def send(self, command: list[str], combined: list[str]) -> None:
        with self._lock:
            if self._combined:
                return
            if len(self._pending) >= 8:
                self._pending.clear()
                self._combined = True
                self._pending.append(combined)
            else:
                self._pending.append(command)
            if not self._running:
                threading.Thread(target=self._run, daemon=True, name=self.name).start()
                self._running = True

    def _run(self) -> None:
        while True:
            with self._lock:
                if not self._pending:
                    self._running = False
                    return
                command = self._pending.popleft()
                self._combined = False
            try:
                subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=15, check=False)
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                log.warning("%s failed: %s", self.name, type(exc).__name__)
