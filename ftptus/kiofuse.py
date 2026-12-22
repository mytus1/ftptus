"""Shares opened the KDE way (smb://…) as folders lftp can write to.

Dolphin opens a Windows or Samba share at an address such as
`smb://nas.example.com/media`.  That isn't a folder on disk, so lftp can't
write there and "This computer" can't list it.  KDE's kio-fuse makes such an
address a real folder: asked over D-Bus (`mountUrl`), it answers a path such
as `/run/user/1000/kio-fuse-AbC123/smb/nas.example.com/media`, which works
like any other folder.  Anything written there goes to the share when the
file is closed, so downloads are prepared on this computer first and then
moved in (fsinfo.needs_staging), as for a drive formatted for Windows.

The `kio-fuse-AbC123` part is new at every login.  A saved folder under an
older one (Transfers, the folder last open, Save to) is stale: `is_stale`
tells, and `translate` gives the same place under today's, once the share
has been opened again (`Opener`).

Linux with KDE only.  On a Mac, shares are mounted under /Volumes by Finder,
and an smb:// address gets a sentence saying so.
"""
from __future__ import annotations

import logging
import os
import re
import sys
import threading

from PySide6.QtCore import QObject, Signal

from .validation import has_control_chars, has_direction_override

log = logging.getLogger(__name__)

SCHEMES = ("smb",)                   # addresses this app opens through kio-fuse
FSTYPE = "fuse.kio-fuse"
MOUNT_TIMEOUT_MS = 120_000           # long enough to type a password into KDE's prompt

_SERVICE, _OBJECT, _INTERFACE = "org.kde.KIOFuse", "/org/kde/KIOFuse", "org.kde.KIOFuse.VFS"
# <runtime dir>/kio-fuse-XXXXXX/<scheme>/<[user@]host[:port]>/<rest>
_PATH = re.compile(r"^(?P<root>/(?:[^/]+/)*kio-fuse-[A-Za-z0-9]+)"
                   r"/(?P<scheme>[a-z][a-z0-9+.-]*)/(?P<authority>[^/]+)(?P<rest>/.*)?$")

INSTALL_ADVICE = ("Opening smb:// addresses needs kio-fuse, which isn't installed. "
                  "Install it (sudo pacman -S kio-fuse), sign out and in again, "
                  "then try again.")
MAC_ADVICE = ("Connect to the share in Finder first (Go › Connect to Server), "
              "then open it under /Volumes.")


# ---- addresses ----------------------------------------------------------------------
def is_address(text: str) -> bool:
    """An address this app opens through kio-fuse (smb://…)."""
    head, sep, _ = text.strip().partition("://")
    return bool(sep) and head.lower() in SCHEMES


def clean_address(text: str) -> str | None:
    """The address as kio-fuse is given it, or None when it can't be used:
    control characters or direction overrides anywhere, no host, or `..`."""
    text = text.strip()
    if not is_address(text) or has_control_chars(text) or has_direction_override(text):
        return None
    scheme, _, rest = text.partition("://")
    host, _, path = rest.partition("/")
    if not host or ".." in path.split("/"):
        return None
    return f"{scheme.lower()}://{host}/{path}".rstrip("/") if path else f"{scheme.lower()}://{host}"


def _without_user(authority: str) -> str:
    return authority.rpartition("@")[2]


def shown_address(text: str) -> str:
    """An address as the window says it: without the user name."""
    scheme, sep, rest = text.partition("://")
    if not sep:
        return text
    host, slash, path = rest.partition("/")
    return f"{scheme}://{_without_user(host)}{slash}{path}"


# ---- kio-fuse's folders -------------------------------------------------------------
def split(path: str | os.PathLike) -> tuple[str, str, str, str] | None:
    """(root, scheme, authority, rest) of a kio-fuse folder, else None.
    `rest` is "" or starts with "/"."""
    if sys.platform == "darwin":
        return None
    m = _PATH.match(os.fspath(path))
    if not m:
        return None
    return m["root"], m["scheme"], m["authority"], (m["rest"] or "").rstrip("/")


def is_kiofuse(path: str | os.PathLike) -> bool:
    return split(path) is not None


def address_of(path: str | os.PathLike) -> str:
    """The share address a kio-fuse folder stands for ("" if it isn't one).
    What would end or change the path in an address ("Vol #1", "100%") is
    percent-encoded, and a space at its end, which clean_address trims."""
    parts = split(path)
    if parts is None:
        return ""
    _root, scheme, authority, rest = parts
    rest = rest.replace("%", "%25").replace("#", "%23").replace("?", "%3F")
    if rest.endswith(" "):
        rest = rest[:-1] + "%20"
    return f"{scheme}://{authority}{rest}"


def _share(rest: str) -> str:
    return rest.split("/")[1] if rest else ""


def share_root(path: str | os.PathLike) -> str:
    """The share's own folder (…/smb/host/share) of a path inside it ("" if
    it isn't a kio-fuse folder; the host's folder for a path with no share)."""
    parts = split(path)
    if parts is None:
        return ""
    root, scheme, authority, rest = parts
    base = f"{root}/{scheme}/{authority}"
    share = _share(rest)
    return f"{base}/{share}" if share else base


def share_name(path: str | os.PathLike) -> str:
    """What to call the share: its name ("media"), else its host."""
    parts = split(path)
    if parts is None:
        return ""
    return _share(parts[3]) or _without_user(parts[2])


# The kio-fuse folder of the last share it opened for us: it is today's, even
# if the mount table doesn't list it yet.
_answered = ""


def _is_there(folder: str) -> bool:
    """Is `folder` there?  One that says nothing in time counts: it is open,
    if slow, and opening it again wouldn't help.  (places.missing_drive keeps
    anything from being saved to it.)"""
    from . import fsinfo
    return fsinfo.is_folder(folder) or fsinfo.is_hung(folder)


def live_root() -> str:
    """kio-fuse's folder for this login ("" when it isn't running)."""
    if sys.platform == "darwin":
        return ""
    if _answered and _is_there(_answered):
        return _answered
    from .fsinfo import mounts
    for m in mounts():
        if m.fstype == FSTYPE and _PATH.match(m.target + "/x/y") and _is_there(m.target):
            return m.target
    return ""


def is_stale(path: str | os.PathLike) -> bool:
    """A kio-fuse folder from an earlier login (or one kio-fuse has let go of):
    it needs opening again before it can be used."""
    parts = split(path)
    if parts is None:
        return False
    if parts[0] != live_root():
        return True
    return not _is_there(share_root(path))


def translate(path: str) -> str:
    """`path` under today's kio-fuse folder, if its share is open there now;
    else `path` unchanged."""
    parts = split(path)
    live = live_root()
    if parts is None or not live or parts[0] == live:
        return path
    _root, scheme, authority, rest = parts
    candidate = f"{live}/{scheme}/{authority}{rest}"
    return candidate if _is_there(share_root(candidate)) else path


# ---- opening an address ---------------------------------------------------------------
def mount(address: str, timeout_ms: int = MOUNT_TIMEOUT_MS) -> tuple[str, str]:
    """Ask kio-fuse for the folder of `address` (blocking; run it off the GUI
    thread): (path, "") or ("", what went wrong, in plain words).  KDE asks
    for a password itself if the share wants one."""
    if sys.platform == "darwin":
        return "", MAC_ADVICE
    clean = clean_address(address)
    if clean is None:
        return "", f"“{shown_address(address)}” isn't an address FTPtus can open."
    try:
        from PySide6.QtDBus import QDBusConnection, QDBusInterface, QDBusMessage
    except ImportError:
        return "", INSTALL_ADVICE
    bus = QDBusConnection.sessionBus()
    if not bus.isConnected():
        return "", "This desktop session has no message bus, so the share can't be opened."
    iface = QDBusInterface(_SERVICE, _OBJECT, _INTERFACE, bus)
    iface.setTimeout(timeout_ms)
    reply = iface.call("mountUrl", clean)
    if reply.type() != QDBusMessage.ReplyMessage or not reply.arguments():
        name = reply.errorName()
        log.info("kio-fuse couldn't open %s: %s %s", shown_address(clean), name,
                 reply.errorMessage())
        if name in ("org.freedesktop.DBus.Error.ServiceUnknown",
                    "org.freedesktop.DBus.Error.NameHasNoOwner"):
            return "", INSTALL_ADVICE
        if name == "org.freedesktop.DBus.Error.NoReply":
            return "", (f"{shown_address(clean)} didn't answer in time. Check that it's "
                        "switched on and on the network, then try again.")
        detail = reply.errorMessage().strip()
        return "", (f"Couldn't open {shown_address(clean)}"
                    + (f": {detail}" if detail and not has_control_chars(detail) else ".")
                    + " Check the address, and that you can open it in Dolphin.")
    path = str(reply.arguments()[0])
    # kio-fuse answers a path even for a share that isn't there.
    if not is_kiofuse(path) or not os.path.isdir(path):
        return "", (f"Couldn't open {shown_address(clean)}. Check the share's name, and "
                    "that you can open it in Dolphin.")
    global _answered
    _answered = split(path)[0]
    return path, ""


class Opener(QObject):
    """Opens addresses off the GUI thread: opened(address, path, problem),
    exactly one per open() (path "" when it failed, with the reason)."""

    opened = Signal(str, str, str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._busy: set[str] = set()
        # Emitted from a worker thread; a bound method of a QObject on the
        # GUI thread runs there (queued).  Listeners: connect methods too.
        self.opened.connect(self._done)

    def is_opening(self, address: str) -> bool:
        return address in self._busy

    def open(self, address: str) -> None:
        if address in self._busy:
            return                      # the answer to the first one serves both
        self._busy.add(address)

        def work() -> None:
            try:
                path, problem = mount(address)
            except Exception as exc:  # noqa: BLE001 - say it, don't crash
                log.exception("opening %s failed", shown_address(address))
                path, problem = "", f"Couldn't open {shown_address(address)}: {exc}"
            self.opened.emit(address, path, problem)
        threading.Thread(target=work, name="kio-fuse-open", daemon=True).start()

    def _done(self, address: str, _path: str, _problem: str) -> None:
        self._busy.discard(address)


_opener: Opener | None = None


def opener() -> Opener:
    """The app's one Opener (made on first use, on the GUI thread)."""
    global _opener
    if _opener is None:
        _opener = Opener()
    return _opener
