"""Notifications through osascript (inventory item 6).

The same available/notify as ftptus/notify.py.  Native notification APIs need
a properly signed app, so the app asks AppleScript's `display notification`.
The body usually carries a download's name, which comes from the server and
is untrusted, so the title and body are passed to the script as arguments
(`on run argv`) and never pasted into its text.
"""
from __future__ import annotations

import logging
import shutil

from ..notification_worker import NotificationWorker
from ..validation import _BIDI, _CONTROL

log = logging.getLogger(__name__)
OSASCRIPT = shutil.which("osascript")
_worker = NotificationWorker("osascript")

_SCRIPT = (
    "-e", "on run argv",
    "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
    "-e", "end run",
)


def available() -> bool:
    return OSASCRIPT is not None


def _plain(text: str) -> str:
    """One line of plain text: control characters (line breaks included) and
    direction overrides become spaces, so nothing can rewrite what the
    banner shows."""
    return _BIDI.sub(" ", _CONTROL.sub(" ", text or ""))


def command(summary: str, body: str = "") -> list[str]:
    """The osascript argv for one notification (separate, for tests)."""
    body = " · ".join(_plain(line) for line in body.split("\n") if line) if body else ""
    return [OSASCRIPT or "osascript", *_SCRIPT, "--", _plain(summary), body]


def notify(summary: str, body: str = "", urgency: str = "normal", icon: str = "folder-download") -> None:
    """Show a notification.  urgency and icon are accepted for the Linux
    interface; macOS shows the app's own icon."""
    if not OSASCRIPT:
        log.debug("osascript unavailable; dropping notification %r", summary)
        return
    combined = command("Transfer updates",
                       "Open Transfers to review completed items and any problems.")
    _worker.send(command(summary, body), combined)
