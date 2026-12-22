"""Keeping App Nap away while transfers run (docs/macos-port.md, item 20).

App Nap slows the timers of an app that is hidden, minimised or behind
other windows: the 1 s poll that reads lftp's progress, starts the next
transfer in the queue and notices that a transfer has finished.  The built
FTPtus.app also sets NSAppSleepDisabled in its Info.plist, but that is
documented as a user-defaults key, and running from source has no
Info.plist at all.  So while at least one transfer is downloading,
uploading or moving, the app holds an NSProcessInfo activity:

    token = [[NSProcessInfo processInfo]
             beginActivityWithOptions:NSActivityUserInitiatedAllowingIdleSystemSleep
                               reason:@"Transferring files"];
    ...
    [[NSProcessInfo processInfo] endActivity:token];

NSActivityUserInitiatedAllowingIdleSystemSleep keeps App Nap off but lets
the Mac go to sleep when it is idle, as Linux does: keeping the Mac awake
is a separate question for the user (item 20, optional part).

Through the Objective-C runtime with ctypes (no PyObjC), as in session.py.
The token comes back autoreleased (the method's name isn't alloc, new or
copy), so it is retained here and released after endActivity:.  Each call
runs inside its own autorelease pool (objc_autoreleasePoolPush/Pop), so the
reason string and the autoreleased token are freed at once, whether or not
an event loop's pool is in place (the unit tests have none); the retain
keeps the token alive past the pool.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import logging
import sys

log = logging.getLogger(__name__)

# NSActivityOptions (uint64_t), from Foundation's NSProcessInfo.h.
NS_ACTIVITY_IDLE_SYSTEM_SLEEP_DISABLED = 1 << 20
NS_ACTIVITY_USER_INITIATED = 0x00FFFFFF | NS_ACTIVITY_IDLE_SYSTEM_SLEEP_DISABLED
NS_ACTIVITY_USER_INITIATED_ALLOWING_IDLE_SYSTEM_SLEEP = (
    NS_ACTIVITY_USER_INITIATED & ~NS_ACTIVITY_IDLE_SYSTEM_SLEEP_DISABLED)

REASON = "Transferring files"


class _Runtime:
    """Just enough of the Objective-C runtime to begin and end an activity."""

    def __init__(self) -> None:
        objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        ctypes.CDLL(ctypes.util.find_library("Foundation"))   # NSProcessInfo, NSString
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        objc.objc_autoreleasePoolPush.restype = ctypes.c_void_p
        objc.objc_autoreleasePoolPush.argtypes = []
        objc.objc_autoreleasePoolPop.restype = None
        objc.objc_autoreleasePoolPop.argtypes = [ctypes.c_void_p]
        self._push = objc.objc_autoreleasePoolPush
        self._pop = objc.objc_autoreleasePoolPop
        send = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
        # objc_msgSend called through the exact prototype of each method
        # (required on Apple Silicon).
        self._id = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(send)
        self._id_cstr = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                         ctypes.c_char_p)(send)
        self._id_opts_id = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                            ctypes.c_uint64, ctypes.c_void_p)(send)
        self._void_id = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p,
                                         ctypes.c_void_p)(send)
        self._void = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)(send)
        self._process_info_class = objc.objc_getClass(b"NSProcessInfo")
        self._string_class = objc.objc_getClass(b"NSString")
        if not self._process_info_class or not self._string_class:
            raise OSError("NSProcessInfo or NSString is missing")
        sel = objc.sel_registerName
        self._process_info = sel(b"processInfo")
        self._string = sel(b"stringWithUTF8String:")
        self._begin = sel(b"beginActivityWithOptions:reason:")
        self._end = sel(b"endActivity:")
        self._retain = sel(b"retain")
        self._release = sel(b"release")

    def begin(self, reason: str) -> int:
        """Begin the activity; the token, retained (the caller owns it)."""
        pool = self._push()
        try:
            info = self._id(self._process_info_class, self._process_info)
            text = self._id_cstr(self._string_class, self._string, reason.encode("utf-8"))
            if not info or not text:
                raise OSError("couldn't reach NSProcessInfo")
            token = self._id_opts_id(info, self._begin,
                                     NS_ACTIVITY_USER_INITIATED_ALLOWING_IDLE_SYSTEM_SLEEP, text)
            if not token:
                raise OSError("beginActivityWithOptions:reason: gave no token")
            self._id(token, self._retain)
            return token
        finally:
            self._pop(pool)

    def end(self, token: int) -> None:
        """End the activity and give up the token."""
        pool = self._push()
        try:
            info = self._id(self._process_info_class, self._process_info)
            if info:
                self._void_id(info, self._end, token)
        finally:
            self._pop(pool)
            self._void(token, self._release)


class TransferActivity:
    """Holds the activity while transfers run, and only then.

    `running(True)` begins it once, `running(False)` ends it once, and
    `release()` ends it for good (the window is closing).  If the runtime
    can't be reached, nothing is held and nothing fails: transfers still
    run, as they do on Linux."""

    def __init__(self, runtime_factory=None) -> None:
        self._factory = runtime_factory or _Runtime
        self._runtime = None
        self._token = None
        self._closed = False
        self._broken = False

    @property
    def held(self) -> bool:
        return self._token is not None

    def running(self, active: bool) -> None:
        if active and self._token is None and not self._closed and not self._broken:
            try:
                if self._runtime is None:
                    self._runtime = self._factory()
                self._token = self._runtime.begin(REASON)
                log.debug("transfers running: App Nap held off")
            except (OSError, AttributeError, TypeError, ValueError, ctypes.ArgumentError):
                self._broken = True
                log.warning("couldn't hold off App Nap; transfers may slow down "
                            "while the window is hidden", exc_info=True)
        elif not active and self._token is not None:
            self._end()

    def release(self) -> None:
        self._closed = True
        if self._token is not None:
            self._end()

    def _end(self) -> None:
        token, self._token = self._token, None
        try:
            self._runtime.end(token)
            log.debug("no transfers running: App Nap allowed again")
        except (OSError, AttributeError, TypeError, ValueError, ctypes.ArgumentError):
            log.debug("couldn't end the App Nap activity", exc_info=True)


def watch_transfers(manager, closing) -> TransferActivity | None:
    """On macOS, hold the activity whenever one of `manager`'s jobs is in an
    active phase (Phase.is_active: downloading, uploading or moving), and let
    it go when `closing` fires.  Returns the holder (keep a reference), or
    None off macOS."""
    if sys.platform != "darwin":
        return None
    activity = TransferActivity()

    # Progress signals are frequent. Track only changed jobs instead of
    # walking a large, mostly finished queue for every single update.
    jobs = {}
    active = set()

    def refresh() -> None:
        jobs.clear()
        jobs.update((job.id, job) for job in manager.jobs)
        active.clear()
        active.update(jid for jid, job in jobs.items() if job.phase.is_active)
        activity.running(bool(active))

    def changed(jid, *_args) -> None:
        job = jobs.get(jid)
        if job is None:
            return
        if job.phase.is_active:
            active.add(jid)
        else:
            active.discard(jid)
        activity.running(bool(active))

    def added(jid) -> None:
        if not manager.jobs or manager.jobs[-1].id != jid:
            refresh()
            return
        jobs[jid] = manager.jobs[-1]
        changed(jid)

    def removed(jid) -> None:
        jobs.pop(jid, None)
        active.discard(jid)
        activity.running(bool(active))

    manager.jobs_reset.connect(refresh)
    manager.job_added.connect(added)
    manager.job_changed.connect(changed)
    manager.job_finished.connect(changed)
    manager.job_removed.connect(removed)
    closing.connect(activity.release)
    refresh()
    return activity
