"""The real main window against a made-up connection (run by test_review_ui.py).

Not a test module (the name doesn't start with "test"): windows need a
QApplication, and other tests in the same run have already made a
QCoreApplication.  test_review_ui.py runs this one in its own process:

    python -m unittest tests.unit._review_ui_cases

Offline: the connection is FakeBackend, the password store a dict, "This
computer" a temporary folder, and no transfer is ever started.
"""
from __future__ import annotations

import gc
import inspect
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PySide6.QtCore import QEvent, QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

import tests.unit  # noqa: F401 - the sandbox, before the app is imported
from ftptus import credentials, fsinfo, hostkey, localfs, rclone_import
from ftptus.config import Settings
from ftptus.jobs import Phase
from ftptus.paths import QUEUE_FILE, ensure_dirs
from ftptus.sftp import Listing, RemoteEntry
from ftptus.ui import conflict_dialog, downloads_panel
from ftptus.ui import main_window as mw
from ftptus.ui.conflict_dialog import KEEP, REPLACE, SKIP
from ftptus.ui.details_dialog import DetailsDialog
from ftptus.ui.onboarding import PasswordPrompt, SetupWizard

APP = QApplication.instance() or QApplication([])
ensure_dirs()


def server(host: str, protocol: str = "sftp", auth_mode: str = "password") -> dict:
    return dict(protocol=protocol, host=host, port=22 if protocol == "sftp" else 21,
                user=f"user-{host[0]}", auth_mode=auth_mode, remote_root="")


A, B, C = server("a.example"), server("b.example"), server("c.example", "ftps")


class FakeBackend(QObject):
    connected = Signal(str)
    connect_failed = Signal(str, str)
    disconnected = Signal()
    listing_ready = Signal(object)
    listing_failed = Signal(str, str)
    size_ready = Signal(str, object)
    size_failed = Signal(str, str)
    connection_lost = Signal(str)
    file_op_done = Signal(str, list, str)
    offered_keys = False
    certificate = None
    root_path = "/"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.answers = True          # connect() works at once
        self.is_connected = False
        self.logins: list = []
        self.listings: dict = {}

    def connect(self, settings, password=None):
        self.logins.append((settings.host, password))
        if self.answers:
            self.is_connected = True
            self.connected.emit("made up")

    def disconnect(self):
        self.is_connected = False

    shutdown = disconnect

    def list_dir(self, path, refresh=False):
        self.listing_ready.emit(self.listings.get(path) or Listing(path=path))

    def cached(self, path):
        return self.listings.get(path)

    def recursive_size(self, path):
        pass

    def invalidate(self, path=None):
        pass


class Folders(localfs.LocalBackend):
    """Real listings of the test's folder; never the computer's drives."""

    def places(self, recent):
        return []

    def is_network(self, path):
        return False

    def missing_drive(self, path):
        return ""

    def free_space(self, path):
        return 10 ** 12, "This computer"


def pump(seconds: float = 0.1) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        APP.processEvents()
        time.sleep(0.005)


def on_thread(fn) -> None:
    thread = threading.Thread(target=fn, name="connection")
    thread.start()
    thread.join()


class WindowCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ftptus-ui-")
        self.addCleanup(tmp.cleanup)
        self.here = Path(tmp.name)
        self.store: dict = {}
        for target, name, value in (
                (credentials, "available", lambda: True),
                (credentials, "lookup", lambda *who: self.store.get(who)),
                (credentials, "store", lambda h, u, p, pw: bool(self.store.update({(h, u, p): pw}))),
                (credentials, "clear", lambda *who: self.store.pop(who, None)),
                (hostkey, "is_known", lambda *a: True),
                (rclone_import, "list_remotes", lambda *a: []),
                (rclone_import, "read_remote", lambda *a: {}),
                (mw.notify, "notify", lambda *a, **k: None),
                (mw, "make_backend", lambda protocol, parent=None: FakeBackend(parent))):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        # A question no test expected must fail it, not wait for ever.
        unexpected = QTimer(interval=5000)
        unexpected.timeout.connect(lambda: APP.activeModalWidget() and APP.activeModalWidget().close())
        unexpected.start()
        self.addCleanup(unexpected.stop)

    def account(self, fields: dict) -> tuple:
        return fields["host"], fields["user"], fields["port"]

    def window(self, *servers) -> mw.MainWindow:
        settings = Settings()
        settings.notifications = False
        settings.local_folder = str(self.here)
        self.ids = [settings.add_server(dict(s)) for s in servers]
        for s in servers:
            self.store.setdefault(self.account(s), f"saved-{s['host']}")
        if self.ids:
            settings.use_server(self.ids[0])
        for old in getattr(self, "windows", []):
            self.close(old)                      # saves its queue: before the next one reads it
        QUEUE_FILE.unlink(missing_ok=True)
        w = mw.MainWindow(settings, local_backend=Folders())
        w.confirm_quit = False
        w.manager._timer.stop()
        w.manager._soon_timer.timeout.disconnect()       # nothing is ever started
        w.notes = []
        flash = w._flash
        w._flash = lambda text, *a, **k: (w.notes.append(text), flash(text, *a, **k))
        w.show()
        self.windows = [w]
        self.addCleanup(self.close, w)
        return w

    def close(self, w) -> None:
        if w not in self.windows:
            return
        self.windows.remove(w)
        w._cancel_pending_sign_in()
        w.close()
        w.deleteLater()
        APP.sendPostedEvents(None, QEvent.DeferredDelete)

    def answer(self, kind, act, after: int = 50) -> None:
        """Do `act(dialog)` once a dialog of `kind` is on screen."""
        def look(tries=100):
            dialog = APP.activeModalWidget()
            if isinstance(dialog, kind) and dialog.isVisible():
                act(dialog)
            elif tries:
                QTimer.singleShot(20, lambda: look(tries - 1))
        QTimer.singleShot(after, look)


class WizardGoesOnTheGuiThread(WindowCase):
    """The setup dialog's widgets are destroyed by Qt on the GUI thread, never
    by Python's garbage collector on whichever thread it runs (the
    connection's: the crash after adding a server and connecting)."""

    def gone_properly(self, w, open_it) -> None:
        gc.collect()
        gc.disable()                     # only so that it runs where we say
        self.addCleanup(gc.enable)
        open_it()
        on_thread(gc.collect)
        # (Looked for only now: a look before would itself keep it alive.)
        self.assertEqual(len(w.findChildren(SetupWizard)), 1,
                         "destroyed by the garbage collector on another thread")
        APP.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertEqual(w.findChildren(SetupWizard), [], "left behind in the window")
        self.assertEqual(mw.let_go.__globals__["_LEAVING"], {}, "still held")

    @staticmethod
    def fill(dialog) -> None:
        dialog.address.setText("new.example")
        dialog.user.setText("someone")
        dialog.primary.click()

    def test_every_way_of_opening_it_cancelled(self):
        w = self.window(A)
        pump()
        for name, open_it in (("add", w._add_server), ("edit", w._edit_connection),
                              ("change", lambda: w._change_server(self.ids[0]))):
            with self.subTest(name):
                self.answer(SetupWizard, lambda d: d.reject())
                self.gone_properly(w, open_it)

    def test_a_server_added(self):
        w = self.window(A)
        pump()
        self.store[("new.example", "someone", 22)] = "x"
        self.answer(SetupWizard, self.fill)
        self.gone_properly(w, w._add_server)
        self.assertEqual((w.settings.host, w.settings.user), ("new.example", "someone"))

    def test_the_first_run(self):
        w = self.window()
        with mock.patch.object(w, "_edit_connection"):
            pump()                       # its own first look waits for this test
        self.answer(SetupWizard, lambda d: d.reject())
        self.gone_properly(w, lambda: w._edit_connection(first_run=True))

    def test_an_error_while_reading_it(self):
        w = self.window(A)
        pump()

        def fails():
            with mock.patch.object(SetupWizard, "apply_to", side_effect=ValueError):
                with self.assertRaises(ValueError):
                    w._add_server()
        self.answer(SetupWizard, self.fill)
        self.gone_properly(w, fails)


class DetailsSignIn(WindowCase):
    """"Enter password" in Details is only for a transfer of the server in use."""

    def failed_job(self, w, fields):
        w._switch_server(self.ids[[A, B].index(fields)])
        pump()
        job = w.manager.add("film.mkv", "/film.mkv", False, str(self.here), 10)
        job.phase, job.error = Phase.FAILED, "Login failed: Login incorrect"
        return job

    def test_another_servers_transfer_switches_first(self):
        w = self.window(A, B)
        pump()
        job = self.failed_job(w, B)
        w._switch_server(self.ids[0])
        pump()
        before = dict(self.store)
        w.backend.logins.clear()
        seen = []

        def press(dialog):
            seen.append((dialog.action_key(), dialog.action_button.text(),
                         "user-b on b.example" in dialog.problem.text.text()))
            dialog.action_button.click()
        self.answer(DetailsDialog, press)
        w._show_details(job.id)
        pump()
        self.assertEqual(seen, [("switch", "Switch server", True)])
        self.assertEqual(w.settings.host, "b.example")
        self.assertEqual(w.backend.logins, [("b.example", "saved-b.example")])
        self.assertEqual(self.store, before)

    def test_a_server_no_longer_saved(self):
        w = self.window(A, B)
        pump()
        job = self.failed_job(w, B)
        w._switch_server(self.ids[0])
        w._forget_server(self.ids[1])
        pump()
        w.backend.logins.clear()
        seen = []

        def look(dialog):
            seen.append((dialog.action_key(), dialog.problem.text.text()))
            dialog.reject()
        self.answer(DetailsDialog, look)
        w._show_details(job.id)
        self.assertEqual(seen[0][0], "retry")
        self.assertIn("no longer one of your servers", seen[0][1])
        self.assertEqual(w.backend.logins, [])

    def test_this_servers_transfer_and_cancelling(self):
        w = self.window(A, B)
        pump()
        job = self.failed_job(w, A)
        w.backend.logins.clear()
        seen = []

        def press(dialog):
            self.answer(PasswordPrompt, lambda p: p.reject())
            dialog.action_button.click()
            seen.append(dialog.action_key())             # cancelled: not signed in

            def give(prompt):
                prompt.password.setText("typed")
                prompt.accept()
            self.answer(PasswordPrompt, give)
            dialog.action_button.click()
            seen.append(dialog.action_key())
            dialog.reject()
        self.answer(DetailsDialog, press)
        w._show_details(job.id)
        self.assertEqual(seen, ["sign_in", "retry"])
        self.assertEqual(w.backend.logins, [("a.example", "typed")])

    def test_the_banner_goes_with_the_last_server(self):
        w = self.window(A)
        pump()
        w._cancelled_sign_in()
        self.assertTrue(w.banner.isVisible())
        w._forget_server(self.ids[0])
        self.assertFalse(w.banner.isVisible())           # "Enter password": for whom?


class LateNews(WindowCase):
    """The connection object is kept between servers of one type; what the old
    connection still says is not about the new server."""

    def test_a_refusal_already_on_its_way(self):
        w = self.window(A, B)
        pump()
        w.backend.answers = False
        # The other thread's news is waiting for the event loop when the person switches.
        on_thread(lambda: w.backend.connect_failed.emit("auth", "Permission denied"))
        with mock.patch.object(w, "_ask_password", side_effect=AssertionError("asked")):
            w._switch_server(self.ids[1])
            pump()
        self.assertEqual(self.store[self.account(B)], "saved-b.example")
        self.assertEqual(w.backend.logins[-1], ("b.example", "saved-b.example"))

    def test_the_old_connection_dies_while_the_password_is_asked_for(self):
        w = self.window(A, B)
        pump()
        del self.store[self.account(B)]
        w._reconnect_timer.setInterval(30)
        prompts = []

        def typing(prompt):
            on_thread(lambda: w.backend.connection_lost.emit("EOFError"))
            on_thread(lambda: w.backend.connect_failed.emit("auth", "late"))
            on_thread(lambda: w.backend.size_ready.emit("/Backup", 5))
            pump(0.3)
            prompts.extend(p for p in w.findChildren(PasswordPrompt) if p.isVisible())
            prompt.password.setText("typed")
            prompt.accept()
        self.answer(PasswordPrompt, typing)
        w._switch_server(self.ids[1])
        pump(0.8)
        self.assertEqual(len(prompts), 1)
        self.assertEqual(w.backend.logins[-1], ("b.example", "typed"))
        self.assertEqual(w.header.pill.text(), "Connected")
        self.assertFalse(w.banner.isVisible())
        self.assertEqual(w._sizes, {})

    def test_this_connection_lost_while_typing_waits_for_the_answer(self):
        w = self.window(A)
        pump()
        w._reconnect_timer.setInterval(30)

        def typing(prompt):
            on_thread(lambda: w.backend.connection_lost.emit("EOFError"))
            pump(0.3)
            self.assertTrue(prompt.isVisible())
            prompt.password.setText("typed")
            prompt.accept()
        self.answer(PasswordPrompt, typing)
        self.assertTrue(w._reenter_password())
        pump(0.3)
        self.assertEqual([pw for _host, pw in w.backend.logins], ["saved-a.example", "typed"])

    def test_a_question_dropped_by_a_newer_attempt_says_nothing(self):
        w = self.window(A)
        pump()
        self.store.clear()
        w._password = None
        w.backend.logins.clear()

        def newer(_prompt):
            self.store[self.account(A)] = "found"
            w._begin_connect()
        self.answer(PasswordPrompt, newer)
        w._begin_connect()
        pump(0.5)
        self.assertEqual(w.backend.logins, [("a.example", "found")])
        self.assertEqual(w.header.pill.text(), "Connected")
        self.assertFalse(w.banner.isVisible())

    def test_a_change_on_the_server_is_answered_across_a_reconnect(self):
        w = self.window(A, B)
        pump()
        w._server_ops.append(("mkdir", ["/New"]))
        on_thread(lambda: w.backend.file_op_done.emit("mkdir", ["/New"], "it broke"))
        w._begin_connect()
        pump()
        self.assertEqual(w._server_ops, [])
        self.assertIn("it broke", w.notes)
        on_thread(lambda: w.backend.file_op_done.emit("mkdir", ["/New"], "old server's"))
        w._switch_server(self.ids[1])
        w._server_ops.append(("mkdir", ["/New"]))        # the same, asked of the new one
        pump()
        self.assertNotIn("old server's", w.notes)


class MeasuringAcrossServers(WindowCase):
    """A folder download being measured when its connection goes."""

    def backup(self, w):
        w._download([RemoteEntry("Backup", "/Backup", True)])
        return w.manager.jobs[-1]

    def test_switching_away(self):
        for other in (B, C):                      # the same connection object; another one
            with self.subTest(other["protocol"]):
                w = self.window(A, other)
                pump()
                job = self.backup(w)
                self.assertIs(job.phase, Phase.SIZING)
                w._switch_server(self.ids[1])
                self.assertIs(job.phase, Phase.QUEUED)
                pump()
                theirs = self.backup(w)
                w.backend.size_ready.emit("/Backup", 5_000_000)
                self.assertEqual((theirs.phase, theirs.total_bytes), (Phase.QUEUED, 5_000_000))
                self.assertEqual(job.total_bytes, 0)

    def test_the_connection_lost(self):
        w = self.window(A)
        pump()
        job = self.backup(w)
        w.backend.connection_lost.emit("EOFError")
        self.assertIs(job.phase, Phase.QUEUED)


class SameNamesUploaded(WindowCase):
    def setUp(self):
        super().setUp()
        self.paths = []
        for month in ("feb", "jan", "mar"):
            (self.here / month).mkdir()
            path = self.here / month / "report.txt"
            path.write_text(month)
            self.paths.append(str(path))

    def upload(self, on_server: list[str], answers: list) -> tuple[list, list]:
        w = self.window(A)
        pump()
        w.backend.listings["/up"] = Listing(path="/up", entries=[
            RemoteEntry(n, f"/up/{n}", False, 3) for n in on_server])
        asked = []

        def ask(item, folder, kept, others, can_replace, existing=None):
            asked.append((item.name, others))
            return answers.pop(0)
        w._ask_conflict = ask
        w._upload(self.paths, "/up")
        return [(os.path.basename(os.path.dirname(j.local_source)),
                 os.path.basename(j.remote_path), j.overwrite) for j in w.manager.jobs], asked

    def test_replace_replaces_once(self):
        for rest in (False, True):
            with self.subTest(rest=rest):
                jobs, asked = self.upload(["report.txt"], [(REPLACE, rest)])
                self.assertEqual(jobs, [("feb", "report.txt", True),
                                        ("jan", "report (2).txt", False),
                                        ("mar", "report (3).txt", False)])
                self.assertEqual(asked, [("report.txt", 0)])

    def test_it_says_so(self):
        w = self.window(A)
        pump()
        w.backend.listings["/up"] = Listing(path="/up", entries=[
            RemoteEntry("report.txt", "/up/report.txt", False, 3)])
        w._ask_conflict = lambda *a, **k: (REPLACE, True)
        w._upload(self.paths[:2], "/up")
        self.assertTrue(any("goes up as “report (2).txt”" in n for n in w.notes), w.notes)

    def test_other_answers(self):
        self.assertEqual(self.upload(["report.txt"], [(SKIP, True)])[0], [])
        self.assertEqual(self.upload(["report.txt"], [(KEEP, True)])[0],
                         [("feb", "report (2).txt", False), ("jan", "report (3).txt", False),
                          ("mar", "report (4).txt", False)])
        jobs, asked = self.upload(["report.txt"], [(SKIP, False), (REPLACE, False)])
        self.assertEqual(jobs, [("jan", "report.txt", True), ("mar", "report (2).txt", False)])
        self.assertEqual(len(asked), 2)


class DownloadedAgain(WindowCase):
    """A finished item can be downloaded again, never over the copy there is."""

    def download(self, w, name, is_dir):
        before = len(w.manager.jobs)
        w._download([RemoteEntry(name, f"/{name}", is_dir, 0 if is_dir else 10)])
        return w.manager.jobs[before:]

    def test_finished(self):
        for name, is_dir, second in (("notes.txt", False, "notes (2).txt"),
                                     ("Show.S01", True, "Show.S01 (2)")):
            with self.subTest(name):
                w = self.window(A)
                pump()
                first, = self.download(w, name, is_dir)
                first.phase = Phase.DONE
                target = self.here / name
                target.mkdir() if is_dir else target.write_text("the copy")
                again, = self.download(w, name, is_dir)          # the copy is still there
                self.assertEqual(again.local_name or name, second)
                self.assertTrue(any(f"it will be saved as “{second}”" in n for n in w.notes))
                again.phase = Phase.DONE
                target.rmdir() if is_dir else target.unlink()
                third, = self.download(w, name, is_dir)          # both gone: its own name
                self.assertEqual(third.local_name or name, name)

    def test_an_unfinished_one_wins_whatever_the_order(self):
        for order in (1, -1):
            for phase in (Phase.QUEUED, Phase.SIZING, Phase.DOWNLOADING, Phase.MOVING,
                          Phase.PAUSED, Phase.FAILED, Phase.CANCELLED):
                with self.subTest(order=order, phase=phase):
                    w = self.window(A)
                    pump()
                    done, = self.download(w, "notes.txt", False)
                    done.phase = Phase.DONE
                    other, = self.download(w, "notes.txt", False)
                    other.phase = phase
                    w.manager.jobs[:] = [done, other][::order]
                    w.notes.clear()
                    self.assertEqual(self.download(w, "notes.txt", False), [])
                    if phase in (Phase.PAUSED, Phase.FAILED, Phase.CANCELLED):
                        self.assertIs(other.phase, Phase.QUEUED)
                    else:
                        self.assertEqual(w.notes, ["Already in Transfers: notes.txt."])
                    self.assertIs(done.phase, Phase.DONE)


class DrivesThatDoNotAnswer(WindowCase):
    """A share whose server has gone keeps whoever asks about it waiting: the
    window says so and asks nothing more."""

    def setUp(self):
        super().setUp()
        dead = str(self.here / "dead")
        os.mkdir(dead)
        self.dead = dead
        real = os.lstat

        def lstat(path, *a, **k):
            if os.fspath(path) == dead or str(os.fspath(path)).startswith(dead + "/"):
                raise AssertionError("asked a drive that isn't answering")
            return real(path, *a, **k)

        def silent(path):
            return "Share" if str(path).startswith(dead) else ""
        for target, name, value in (
                (mw, "not_answering", silent),
                (mw, "missing_drive", lambda path: self.fail("looked further")),
                (fsinfo, "not_answering", lambda path: SimpleNamespace(target=dead) if silent(path) else None)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.lstat = lstat

    def test_a_download_into_it(self):
        w = self.window(A)
        pump()
        w._destination = lambda: self.dead
        w._download([RemoteEntry("notes.txt", "/notes.txt", False, 10)])
        self.assertEqual(w.manager.jobs, [])
        self.assertIn("Share isn't answering right now. Check that it's connected", w.notes[-1])

    def test_an_upload_from_it(self):
        good = self.here / "good.txt"
        good.write_text("x")
        w = self.window(A)
        pump()
        w.backend.listings["/up"] = Listing(path="/up")
        with mock.patch.object(mw.os, "lstat", self.lstat):
            w._upload([f"{self.dead}/a.txt", f"{self.dead}/b.txt", str(good)], "/up")
        self.assertEqual([j.local_source for j in w.manager.jobs], [str(good)])
        self.assertTrue(any("Skipped 2 items: Share isn't answering" in n for n in w.notes), w.notes)

    def test_nothing_else_asks(self):
        with mock.patch.object(conflict_dialog.os, "lstat", self.lstat):
            self.assertIsNone(conflict_dialog.copy_of(f"{self.dead}/a.txt"))
        with mock.patch.object(downloads_panel.QDesktopServices, "openUrl",
                               side_effect=AssertionError("asked")):
            self.assertFalse(downloads_panel.open_in_file_manager(self.dead))
        w = self.window(A)
        pump()
        self.assertIs(w.downloads.folder_exists, fsinfo.is_folder)
        self.assertIs(inspect.signature(downloads_panel.folder_for).parameters["exists"].default,
                      fsinfo.is_folder)


if __name__ == "__main__":
    unittest.main()
