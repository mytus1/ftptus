"""Quitting, logging out and shutting down (docs/macos-port.md, item 10).

- ftptus/macos/session.py: the reason the Mac gives for quitting the app.
  The codes are checked everywhere; on a Mac, a real quit Apple event is
  built and handled inside this process (nothing is sent to any other
  process, and nothing asks the system to log out).
- MainWindow.quit_without_asking and _session_ending, on stand-ins (no
  widgets: other tests may have made a QCoreApplication).
- __main__._install_signal_handlers, for real: SIGTERM sent to this
  process, with stand-ins for the window and the application.
"""
from __future__ import annotations

import ctypes
import os
import signal
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from PySide6.QtCore import QCoreApplication, QObject

from ftptus import __main__ as entry
from ftptus.macos import session
from ftptus.ui import main_window

APP = QCoreApplication.instance() or QCoreApplication([])
fourcc = session.fourcc


class ReasonCodesTest(unittest.TestCase):
    def test_four_character_codes(self):
        self.assertEqual(fourcc("why?"), 0x7768793F)
        self.assertEqual(session.QUIT_EVENT, (0x61657674, 0x71756974))   # 'aevt' 'quit'

    def test_what_loginwindow_sends(self):
        self.assertEqual(session.session_ending(fourcc("rlgo")), "log out")
        self.assertEqual(session.session_ending(fourcc("rest")), "restart")
        self.assertEqual(session.session_ending(fourcc("shut")), "shut down")
        self.assertEqual(session.session_ending(fourcc("quia")), "quit all")

    def test_a_quit_with_no_reason_is_the_persons(self):
        with mock.patch.object(session, "quit_reason", return_value=0):
            self.assertIsNone(session.session_ending())
        with mock.patch.object(session, "quit_reason", return_value=None):
            self.assertIsNone(session.session_ending())

    def test_an_unknown_reason_still_does_not_ask(self):
        self.assertEqual(session.session_ending(fourcc("zzzz")), "end the session")

    def test_nothing_is_read_off_macos(self):
        with mock.patch.object(session, "sys", SimpleNamespace(platform="linux")), \
                mock.patch.object(session, "_Runtime", side_effect=AssertionError):
            self.assertIsNone(session.quit_reason())
            self.assertIsNone(session.session_ending())

    def test_a_runtime_that_fails_reads_as_no_event(self):
        with mock.patch.object(session, "sys", SimpleNamespace(platform="darwin")), \
                mock.patch.object(session, "_runtime", None), \
                mock.patch.object(session, "_Runtime", side_effect=OSError("no libobjc")):
            self.assertIsNone(session.quit_reason())
            self.assertIsNone(session.session_ending())


@unittest.skipUnless(sys.platform == "darwin", "the Objective-C runtime is macOS only")
class RealAppleEventTest(unittest.TestCase):
    """A real quit Apple event, handled by a handler this test installs in its
    own process, the way AppKit's handler runs when the Dock or loginwindow
    quits the app.  The handler is removed afterwards."""

    @classmethod
    def setUpClass(cls):
        objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        objc.objc_allocateClassPair.restype = ctypes.c_void_p
        objc.objc_allocateClassPair.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
        objc.objc_registerClassPair.argtypes = [ctypes.c_void_p]
        objc.class_addMethod.restype = ctypes.c_bool
        objc.class_addMethod.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                         ctypes.c_char_p]
        cls.objc = objc
        cls.msg = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
        cls.seen = []
        imp_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                    ctypes.c_void_p)
        cls.imp = imp_type(lambda _self, _cmd, _event, _reply: cls.seen.append(
            (session.quit_reason(), session.session_ending())))
        cls.handle = objc.sel_registerName(b"handle:withReply:")
        name = f"FTPtusQuitTestHandler{os.getpid()}".encode()
        klass = objc.objc_getClass(name)
        if not klass:
            klass = objc.objc_allocateClassPair(objc.objc_getClass(b"NSObject"), name, 0)
            objc.class_addMethod(klass, cls.handle, ctypes.cast(cls.imp, ctypes.c_void_p),
                                 b"v@:@@")
            objc.objc_registerClassPair(klass)
        cls.handler = cls.send(cls.send(klass, "alloc"), "init")
        cls.manager = cls.send(objc.objc_getClass(b"NSAppleEventManager"),
                               "sharedAppleEventManager")

    @classmethod
    def send(cls, obj, name, *args, restype=ctypes.c_void_p, argtypes=()):
        f = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *argtypes)(cls.msg)
        return f(obj, cls.objc.sel_registerName(name.encode()), *args)

    def _dispatch(self, event_class: str, event_id: str, reason: str | None) -> list:
        """Install the handler for (class, id), send such an event to this
        process (handled at once, inside the call), and remove the handler."""
        codes = [ctypes.c_uint32, ctypes.c_uint32]
        self.send(self.manager, "setEventHandler:andSelector:forEventClass:andEventID:",
                  self.handler, self.handle, fourcc(event_class), fourcc(event_id),
                  restype=None, argtypes=[ctypes.c_void_p, ctypes.c_void_p, *codes])
        try:
            desc = self.objc.objc_getClass(b"NSAppleEventDescriptor")
            target = self.send(desc, "currentProcessDescriptor")
            event = self.send(
                desc, "appleEventWithEventClass:eventID:targetDescriptor:returnID:transactionID:",
                fourcc(event_class), fourcc(event_id), target, -1, 0,
                argtypes=[*codes, ctypes.c_void_p, ctypes.c_int16, ctypes.c_int32])
            if reason:
                why = self.send(desc, "descriptorWithTypeCode:", fourcc(reason),
                                argtypes=[ctypes.c_uint32])
                self.send(event, "setAttributeDescriptor:forKeyword:", why, fourcc("why?"),
                          restype=None, argtypes=[ctypes.c_void_p, ctypes.c_uint32])
            del self.seen[:]
            error = ctypes.c_void_p(0)
            self.send(event, "sendEventWithOptions:timeout:error:", 1, 5.0, ctypes.byref(error),
                      argtypes=[ctypes.c_uint64, ctypes.c_double, ctypes.c_void_p])
            self.assertFalse(error.value, "the event wasn't sent")
            return list(self.seen)
        finally:
            self.send(self.manager, "removeEventHandlerForEventClass:andEventID:",
                      fourcc(event_class), fourcc(event_id), restype=None, argtypes=codes)

    def test_no_event_is_being_handled(self):
        self.assertIsNone(session.quit_reason())
        self.assertIsNone(session.session_ending())

    def test_logout(self):
        self.assertEqual(self._dispatch("aevt", "quit", "rlgo"), [(fourcc("rlgo"), "log out")])

    def test_shutdown_and_restart(self):
        self.assertEqual(self._dispatch("aevt", "quit", "shut"), [(fourcc("shut"), "shut down")])
        self.assertEqual(self._dispatch("aevt", "quit", "rest"), [(fourcc("rest"), "restart")])

    def test_dock_quit_has_no_reason(self):
        self.assertEqual(self._dispatch("aevt", "quit", None), [(0, None)])

    def test_another_event_is_not_a_quit(self):
        self.assertEqual(self._dispatch("FTPt", "test", "rlgo"), [(None, None)])


class _Box:
    def __init__(self):
        self.rejected = False

    def reject(self):
        self.rejected = True


class _Window:
    """MainWindow's quitting helpers on a stand-in (no widgets needed)."""
    quit_without_asking = main_window.MainWindow.quit_without_asking
    _quit_question = None

    def __init__(self):
        self.confirm_quit = True
        self.closed = 0

    def close(self):
        self.closed += 1


class QuitWithoutAskingTest(unittest.TestCase):
    def test_closes_without_the_question(self):
        w = _Window()
        self.assertFalse(w.quit_without_asking())
        self.assertFalse(w.confirm_quit)
        self.assertEqual(w.closed, 1)

    def test_answers_a_question_already_on_screen(self):
        w = _Window()
        w._quit_question = box = _Box()
        self.assertTrue(w.quit_without_asking())
        self.assertTrue(box.rejected)          # its close goes on, as if Quit was pressed
        self.assertFalse(w.confirm_quit)
        self.assertEqual(w.closed, 0)          # a second close() would do nothing


class SessionEndingTest(unittest.TestCase):
    def test_linux_never_asks_the_mac(self):
        with mock.patch.object(main_window, "sys", SimpleNamespace(platform="linux")), \
                mock.patch.object(session, "session_ending", side_effect=AssertionError):
            self.assertFalse(main_window.MainWindow._session_ending())

    def test_macos_follows_the_quit_reason(self):
        with mock.patch.object(main_window, "sys", SimpleNamespace(platform="darwin")):
            with mock.patch.object(session, "session_ending", return_value="log out"), \
                    self.assertLogs("ftptus.ui.main_window", "INFO"):
                self.assertTrue(main_window.MainWindow._session_ending())
            with mock.patch.object(session, "session_ending", return_value=None):
                self.assertFalse(main_window.MainWindow._session_ending())


class _SignalWindow(QObject):
    def __init__(self, question_up: bool):
        super().__init__()
        self.question_up = question_up
        self.calls = 0

    def quit_without_asking(self) -> bool:
        self.calls += 1
        return self.question_up


class SignalHandlerTest(unittest.TestCase):
    """SIGTERM to this process, through the real handler."""

    def setUp(self):
        self.old = {sig: signal.getsignal(sig)
                    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
        self.old_fd = signal.set_wakeup_fd(-1)
        signal.set_wakeup_fd(self.old_fd)

    def tearDown(self):
        signal.set_wakeup_fd(self.old_fd)
        for sig, handler in self.old.items():
            signal.signal(sig, handler)

    def _sigterm(self, platform: str, question_up: bool):
        window = _SignalWindow(question_up)
        app = mock.Mock()
        with self.assertLogs("ftptus.__main__", "INFO"):
            received = entry._install_signal_handlers(app, window, platform=platform)
            try:
                os.kill(os.getpid(), signal.SIGTERM)
                deadline = time.monotonic() + 5
                while not received[0] and time.monotonic() < deadline:
                    QCoreApplication.processEvents()
                    time.sleep(0.01)
            finally:
                rsock, wsock, notifier = window._signal_sockets
                notifier.setEnabled(False)
                rsock.close()
                wsock.close()
        self.assertEqual(received[0], signal.SIGTERM)
        self.assertEqual(window.calls, 1)
        return app.quit.called

    def test_linux_pauses_and_quits(self):
        self.assertTrue(self._sigterm("linux", question_up=False))

    def test_linux_quits_even_with_the_question_up(self):
        self.assertTrue(self._sigterm("linux", question_up=True))

    def test_macos_pauses_and_quits(self):
        self.assertTrue(self._sigterm("darwin", question_up=False))

    def test_macos_lets_the_close_under_way_finish(self):
        # A second terminate inside AppKit's terminate would end the process
        # before the transfers are paused.
        self.assertFalse(self._sigterm("darwin", question_up=True))


if __name__ == "__main__":
    unittest.main()
