"""Desktop notifications through notify-send (libnotify).

When notify-send is not installed, notifications are dropped (and logged at
debug level); there is no other fallback.

The body usually carries a download's name, which comes from the server and
is untrusted: notify-send would read a leading "-" as an option and the
notification server reads the body as markup.  So the summary and body go
after "--", and the body is HTML-escaped.
"""
from __future__ import annotations

import html
import logging
import shutil
import subprocess
import sys
import threading

from . import APP_TITLE

log = logging.getLogger(__name__)
NOTIFY_SEND = shutil.which("notify-send")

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
        cmd.append(html.escape(body, quote=False))
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        log.warning("notify-send failed: %s", exc)
        return
    # Reap it off the GUI thread, so no zombie is left behind.
    threading.Thread(target=_reap, args=(proc,), name="notify-send", daemon=True).start()


def _reap(proc: subprocess.Popen) -> None:
    try:
        proc.wait(timeout=60)
    except subprocess.TimeoutExpired:       # a notification server that hangs
        proc.kill()
        proc.wait()


# macOS: osascript, the text passed as arguments (ftptus/macos/notify.py).
if sys.platform == "darwin":
    from .macos.notify import available, notify  # noqa: E402,F401,F811
