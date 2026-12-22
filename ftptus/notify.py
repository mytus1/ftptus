"""Desktop notifications through notify-send (libnotify).

When notify-send is not installed, notifications are dropped (and logged at
debug level); there is no other fallback.

The body usually carries a download's name, which comes from the server and
is untrusted: notify-send would read a leading "-" as an option and the
notification server reads the body as markup.  So the summary and body go
after "--", and the body is HTML-escaped.  notify-send also expands backslash
escapes in the body ("\\074" becomes "<", after our escaping), so each
backslash is doubled.  It leaves the summary as it is.
"""
from __future__ import annotations

import html
import logging
import shutil
import sys

from . import APP_TITLE
from .notification_worker import NotificationWorker

log = logging.getLogger(__name__)
NOTIFY_SEND = shutil.which("notify-send")
_worker = NotificationWorker("notify-send")

# Lets the desktop (e.g. Plasma) attribute notifications to the app's
# .desktop entry: its name, icon and notification settings.
DESKTOP_ENTRY = "ftptus"
_URGENCIES = ("low", "normal", "critical")


def available() -> bool:
    return NOTIFY_SEND is not None


def notify(summary: str, body: str = "", urgency: str = "normal", icon: str = "folder-download") -> None:
    """Show a notification.  summary is plain text; body is plain text too
    (it is escaped here), with "\\n" between lines."""
    if not NOTIFY_SEND:
        log.debug("notify-send unavailable; dropping notification %r", summary)
        return
    cmd = [
        NOTIFY_SEND,
        "--app-name", APP_TITLE,
        "--urgency", urgency if urgency in _URGENCIES else "normal",
        "--icon", icon,
        f"--hint=string:desktop-entry:{DESKTOP_ENTRY}",
        "--",
        summary,
    ]
    if body:
        cmd.append(html.escape(body, quote=False).replace("\\", "\\\\"))
    combined = [NOTIFY_SEND, "--app-name", APP_TITLE, "--", "Transfer updates",
                "Open Transfers to review completed items and any problems."]
    _worker.send(cmd, combined)


# macOS: osascript, the text passed as arguments (ftptus/macos/notify.py).
if sys.platform == "darwin":
    from .macos.notify import available, notify  # noqa: E402,F401,F811
