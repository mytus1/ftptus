"""Logging out, restarting and shutting down (docs/macos-port.md, item 10).

On Linux these end the app with SIGTERM, and the signal handler pauses the
transfers and quits without asking.  On macOS they arrive the way Cmd+Q and
Dock › Quit do: as a request to quit, which Qt turns into an ordinary close
of the window.  The difference is in the quit Apple event itself: when
loginwindow sends it (log out, restart, shut down), it carries a reason
attribute ('why?'); a quit from the person (Cmd+Q, the Dock, a script) has
none.  The event is still the one being handled while Qt closes the window,
so MainWindow.closeEvent can ask here, and pause without the "Quit anyway?"
question that would otherwise hold up the logout.

Read through the Objective-C runtime with ctypes (no PyObjC):
[[NSAppleEventManager sharedAppleEventManager] currentAppleEvent], then
-attributeDescriptorForKeyword:'why?' and its -typeCodeValue.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import logging
import struct
import sys

log = logging.getLogger(__name__)


def fourcc(code: str) -> int:
    """A four-character code ('why?') as the 32-bit number Apple events use."""
    return struct.unpack(">I", code.encode("mac_roman"))[0]


# The quit event's class and ID, and the key of its reason attribute
# (kEventParamReason, also known as kAEQuitReason).
QUIT_EVENT = (fourcc("aevt"), fourcc("quit"))
REASON_KEY = fourcc("why?")
# What loginwindow puts there: kAEReallyLogOut, kAERestart, kAEShutDown and
# kAEQuitAll; and, to be safe, the codes for the steps before those
# (kAELogOut and the restart and shutdown dialogs).
SESSION_ENDING = {fourcc(code): name for code, name in (
    ("rlgo", "log out"), ("rest", "restart"), ("shut", "shut down"), ("quia", "quit all"),
    ("logo", "log out"), ("rrst", "restart"), ("rsdn", "shut down"),
)}


class _Runtime:
    """Just enough of the Objective-C runtime to read the current Apple event."""

    def __init__(self) -> None:
        objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        ctypes.CDLL(ctypes.util.find_library("Foundation"))   # NSAppleEventManager
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        send = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
        # objc_msgSend called through the exact prototype of each method
        # (required on Apple Silicon).
        self._id = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(send)
        self._id_code = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                         ctypes.c_uint32)(send)
        self._code = ctypes.CFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p)(send)
        self._manager_class = objc.objc_getClass(b"NSAppleEventManager")
        sel = objc.sel_registerName
        self._shared = sel(b"sharedAppleEventManager")
        self._current = sel(b"currentAppleEvent")
        self._event_class = sel(b"eventClass")
        self._event_id = sel(b"eventID")
        self._attribute = sel(b"attributeDescriptorForKeyword:")
        self._type_code = sel(b"typeCodeValue")
        if not self._manager_class:
            raise OSError("NSAppleEventManager is missing")

    def quit_reason(self) -> int | None:
        """None when no quit Apple event is being handled; otherwise its
        reason code, 0 if it has none."""
        manager = self._id(self._manager_class, self._shared)
        event = self._id(manager, self._current) if manager else None
        if not event:
            return None
        if (self._code(event, self._event_class), self._code(event, self._event_id)) \
                != QUIT_EVENT:
            return None
        reason = self._id_code(event, self._attribute, REASON_KEY)
        return self._code(reason, self._type_code) if reason else 0


_runtime: _Runtime | None = None


def quit_reason() -> int | None:
    """The reason code of the quit Apple event being handled right now (0 if
    it has none), or None when there is no such event or this isn't macOS."""
    global _runtime
    if sys.platform != "darwin":
        return None
    try:
        if _runtime is None:
            _runtime = _Runtime()
        return _runtime.quit_reason()
    except (OSError, AttributeError, TypeError, ValueError, ctypes.ArgumentError):
        log.debug("couldn't read the current Apple event", exc_info=True)
        return None


def session_ending(reason: int | None = None) -> str | None:
    """"log out", "restart", "shut down" or "quit all" when the Mac is
    quitting the app to end the session; None for a quit by the person."""
    if reason is None:
        reason = quit_reason()
    if not reason:
        return None
    # Only loginwindow gives a reason.  One not known here is still a
    # system quit, and must not wait on a question either.
    return SESSION_ENDING.get(reason, "end the session")
