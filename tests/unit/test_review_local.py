"""Local files, drives, settings and startup: what an independent review found
(folder names ending in a space, drives guessed to be missing, drives that
stop answering, a mount table read a moment too early, settings lost on
loading, the lock).  No real drive is asked anything: a mount table is a file
made here, and a dead share is a folder whose lstat() waits for the test."""
from __future__ import annotations

import errno
import fcntl
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QUrl
from PySide6.QtWidgets import QApplication

import ftptus.__main__ as app_main
from ftptus import config, fsinfo, kiofuse, localfs, places
from ftptus.config import Settings
from tests.unit import IS_LINUX, linux_only
from tests.unit.test_fsinfo import mountinfo_line


CHILD = "FTPTUS_REVIEW_LOCAL_CHILD"


def need_widgets(test: unittest.TestCase) -> None:
    """Widgets need a QApplication; the full suite makes a QCoreApplication,
    and WidgetsInTheirOwnProcess runs these tests then."""
    app = QCoreApplication.instance() or QApplication([])
    need_widgets.app = app              # kept for as long as the process
    if not isinstance(app, QApplication):
        test.skipTest("a QCoreApplication exists: run in WidgetsInTheirOwnProcess")


def spin(done, seconds: float = 5.0) -> bool:
    app = QCoreApplication.instance() or QApplication([])
    end = time.monotonic() + seconds
    while not done() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)
    return bool(done())


class DrivesCase(unittest.TestCase):
    """/mnt, /media and /run/media in a temporary folder, with a mount table
    and an fstab of their own."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.mountinfo, self.fstab = self.tmp / "mountinfo", self.tmp / "fstab"
        self.fstab.write_text("# nothing\n", encoding="utf-8")
        self.enterContext(mock.patch.object(fsinfo, "MOUNTINFO", str(self.mountinfo)))
        self.enterContext(mock.patch.object(places, "FSTAB", str(self.fstab)))
        for name in ("_stuck", "_slow", "_looks"):
            self.enterContext(mock.patch.dict(getattr(fsinfo, name), clear=True))
        self.table()
        fsinfo.forget_mounts()
        self.addCleanup(fsinfo.forget_mounts)
        # drive_root works on the path alone; here "/mnt" is self.tmp/mnt.
        real = places.drive_root

        def drive_root(path):
            path = str(path)
            if not path.startswith(f"{self.tmp}/"):
                return real(path)
            root = real(path[len(str(self.tmp)):])
            return root and f"{self.tmp}{root}"
        self.enterContext(mock.patch.object(places, "drive_root", drive_root))

    def table(self, *mounts: tuple[object, str]) -> None:
        """What is mounted, as the system would say it: nobody is told."""
        self.mountinfo.write_text("".join(
            mountinfo_line(i + 20, str(t), k) for i, (t, k) in
            enumerate([("/", "ext4"), *mounts])), encoding="utf-8")

    def folder(self, path: str) -> str:
        (self.tmp / path).mkdir(parents=True, exist_ok=True)
        return str(self.tmp / path)

    def hang(self, folder: str) -> list[str]:
        """Whatever looks at `folder` or into it waits until the test ends."""
        over = threading.Event()
        self.addCleanup(over.set)
        asked: list[str] = []

        def slow(real):
            def call(path, *args, **kwargs):
                if str(path) == folder or str(path).startswith(folder + "/"):
                    asked.append(threading.current_thread().name)
                    over.wait(20)
                return real(path, *args, **kwargs)
            return call
        for name in ("lstat", "stat", "statvfs", "access", "scandir"):
            self.enterContext(mock.patch.object(os, name, slow(getattr(os, name))))
        self.asked = asked
        return asked


@linux_only
class MissingDriveTest(DrivesCase):
    def test_a_drive_mounted_below_the_guessed_root_is_there(self):
        tv = self.folder("mnt/nas/media/TV")
        self.table((self.tmp / "mnt/nas/media", "ext4"))
        self.fstab.write_text(f"//nas/media {self.tmp}/mnt/nas/media cifs noauto 0 0\n")
        self.assertEqual(places.missing_drive(tv), "")

    def test_an_ordinary_folder_with_something_in_it_is_there(self):
        self.assertEqual(places.missing_drive(self.folder("mnt/data/films")), "")

    def test_an_empty_mount_point_is_a_missing_drive(self):
        usb = self.folder("mnt/usb")
        self.assertEqual(places.missing_drive(usb), "usb")
        self.assertEqual(places.missing_drive(usb + "/films"), "usb")

    def test_a_mount_point_that_isnt_there_is_a_missing_drive(self):
        self.assertEqual(places.missing_drive(f"{self.tmp}/run/media/user/Media/TV"), "Media")

    def test_an_unmounted_drive_in_fstab_is_missing_whatever_is_in_its_folder(self):
        # Something was saved into the empty mount point before: still not the drive.
        tv = self.folder("mnt/nas/media/TV")
        self.fstab.write_text(f"//nas/media {self.tmp}/mnt/nas/media cifs noauto 0 0\n")
        self.assertEqual(places.missing_drive(tv), "media")
        self.assertEqual(places.missing_drive(self.folder("mnt/nas/other")), "")
        (self.tmp / "mnt/My Disk/a").mkdir(parents=True)
        self.fstab.write_text(f"UUID=1 {self.tmp}/mnt/My\\040Disk ext4 defaults 0 2\n")
        self.assertEqual(places.missing_drive(f"{self.tmp}/mnt/My Disk/a"), "My Disk")

    def test_an_automount_that_mounts_nothing_is_missing(self):
        self.folder("mnt/data")
        self.table((self.tmp / "mnt/data", "autofs"))
        self.fstab.write_text(f"UUID=1 {self.tmp}/mnt/data ntfs3 x-systemd.automount 0 0\n")
        self.assertEqual(places.missing_drive(f"{self.tmp}/mnt/data"), "data")

    def test_a_link_at_the_root_leads_to_the_drive(self):
        self.folder("disks/storage/films")
        self.table((self.tmp / "disks/storage", "ext4"))
        self.folder("mnt")
        os.symlink(self.tmp / "disks/storage", self.tmp / "mnt/storage")
        self.assertEqual(places.missing_drive(f"{self.tmp}/mnt/storage/films"), "")


class DriveRootTest(unittest.TestCase):
    @linux_only
    def test_media_with_and_without_a_folder_per_person(self):
        with mock.patch.object(places, "_user", return_value="user"):
            self.assertEqual(places.drive_root("/media/user/USB/films"), "/media/user/USB")
            self.assertEqual(places.drive_root("/media/USB/films"), "/media/USB")
            self.assertIsNone(places.drive_root("/media/user"))


@linux_only
class DriveNotAnsweringTest(DrivesCase):
    def setUp(self):
        super().setUp()
        self.nas = self.folder("mnt/nas")
        self.films = self.folder("mnt/nas/films")
        self.table((self.nas, "nfs4"))
        self.enterContext(mock.patch.object(fsinfo, "ANSWER_WAIT", 0.2))

    def test_nothing_waits_and_nothing_is_guessed(self):
        self.hang(self.nas)
        with self.assertLogs(fsinfo.log, "WARNING"):
            began = time.monotonic()
            place = places.describe(self.films)
        self.assertEqual((place.answers, place.free, place.needs_staging, place.drive),
                         (False, 0, True, "nas"))
        self.assertEqual(places.missing_drive(self.films), "nas")
        self.assertEqual(places.not_answering(self.films), "nas")
        self.assertEqual(fsinfo.free_bytes(self.films), 0)
        self.assertEqual(fsinfo.space_floor(self.films), fsinfo.SPACE_FLOOR)
        self.assertFalse(fsinfo.same_filesystem(self.films, self.films))
        self.assertFalse(fsinfo.read_only(self.films))
        self.assertFalse(fsinfo.is_folder(self.films))
        self.assertLess(time.monotonic() - began, 1.0)       # one wait of 0.2 s, not a dozen

    def test_asking_again_starts_no_more_threads(self):
        asked = self.hang(self.nas)
        with self.assertLogs(fsinfo.log, "WARNING"):
            for i in range(50):
                places.missing_drive(f"{self.films}/{i}")
                fsinfo.free_bytes(self.films)
        self.assertEqual(asked, ["ftptus-drive"])            # and never on this thread

    def test_a_link_into_it_doesnt_wait_either(self):
        self.hang(self.nas)
        os.symlink(self.films, self.tmp / "Films")
        with self.assertLogs(fsinfo.log, "WARNING"):
            self.assertEqual(places.missing_drive(self.tmp / "Films"), "nas")
        self.assertEqual(places.missing_drive(self.folder("home")), "")   # the rest still works

    def test_a_share_that_has_gone_isnt_the_disk_below_it(self):
        real = os.lstat

        def gone(path, **kw):
            if str(path).startswith(self.nas + "/"):
                raise OSError(errno.ENOTCONN, "Transport endpoint is not connected")
            return real(path, **kw)
        with mock.patch.object(os, "lstat", gone):
            self.assertEqual(fsinfo.free_bytes(self.films), 0)
            self.assertTrue(fsinfo.needs_staging(self.films))
            self.assertEqual(fsinfo.fstype(self.films), "nfs4")
            self.assertEqual(places.missing_drive(self.films), "nas")

    def test_it_is_used_again_once_it_answers(self):
        over = threading.Event()
        self.addCleanup(over.set)
        real = os.lstat

        def lstat(path, **kw):
            if str(path).startswith(self.nas + "/"):
                over.wait(20)
            return real(path, **kw)
        with mock.patch.object(os, "lstat", lstat):
            with self.assertLogs(fsinfo.log, "WARNING"):
                self.assertEqual(places.missing_drive(self.films), "nas")
            over.set()
            self.assertTrue(spin(lambda: not places.missing_drive(self.films)))
        self.assertGreater(fsinfo.free_bytes(self.films), 0)

    def test_the_picker_says_so(self):
        need_widgets(self)
        from ftptus.ui.download_bar import DestinationPicker
        self.hang(self.nas)
        picker = DestinationPicker()
        self.addCleanup(picker.deleteLater)
        with self.assertLogs(fsinfo.log, "WARNING"):
            picker.set_destination(self.films)
        self.assertEqual((picker.fits(), picker.problem_kind()), (False, "missing"))
        self.assertIn("nas isn't answering right now", picker.problem())
        self.assertEqual(picker.button.detail(), "not answering")


@linux_only
class FreshMountsTest(DrivesCase):
    def test_a_drive_plugged_in_a_moment_ago(self):
        usb = self.folder("run/media/user/USB")
        self.assertFalse(fsinfo.needs_staging(usb))
        self.table((usb, "exfat"))
        self.assertTrue(fsinfo.needs_staging(usb))
        self.table()
        self.assertEqual(places.missing_drive(usb), "USB")

    def test_an_automount_is_looked_at_again_once_it_has_mounted(self):
        data = self.folder("mnt/data/films").removesuffix("/films")
        self.table((data, "autofs"))
        real = os.lstat

        def lstat(path, **kw):           # looking inside is what mounts it
            if str(path).startswith(data + "/"):
                self.table((data, "autofs"), (data, "ntfs3"))
            return real(path, **kw)
        with mock.patch.object(os, "lstat", lstat):
            self.assertTrue(fsinfo.needs_staging(data + "/films"))
            self.assertEqual(places.missing_drive(data + "/films"), "")

    def test_the_kernels_table_is_read_again_only_when_it_changes(self):
        with mock.patch.object(fsinfo, "MOUNTINFO", "/proc/self/mountinfo"):
            fsinfo.forget_mounts()
            first = fsinfo.mounts()
            with mock.patch.object(fsinfo, "_read_mountinfo",
                                   side_effect=AssertionError("read again")):
                for _ in range(20):
                    self.assertIs(fsinfo.current_mounts(), first)
                later = time.monotonic() + 3600
                with mock.patch.object(fsinfo.time, "monotonic", return_value=later):
                    self.assertIs(fsinfo.mounts(), first)

    def test_the_kernel_says_when_something_is_mounted(self):
        code = ("import subprocess, sys; from ftptus import fsinfo; d = sys.argv[1]\n"
                "assert fsinfo.fstype(d) != 'tmpfs' or fsinfo.mount_point(d) != d\n"
                "subprocess.run(['mount', '-t', 'tmpfs', 'x', d], check=True)\n"
                "assert (fsinfo.mount_point(d), fsinfo.fstype(d)) == (d, 'tmpfs')\n"
                "subprocess.run(['umount', d], check=True); assert fsinfo.mount_point(d) != d\n")
        private = ["unshare", "-Urm"]
        try:
            able = subprocess.run([*private, "true"], capture_output=True, timeout=20).returncode
        except OSError:
            able = 1
        if able:
            self.skipTest("no private mount namespace here")
        done = subprocess.run([*private, sys.executable, "-c", code, self.folder("m")],
                              capture_output=True, text=True, timeout=60,
                              cwd=Path(__file__).resolve().parents[2])
        self.assertEqual(done.returncode, 0, done.stderr)


@linux_only
class KioFuseTest(DrivesCase):
    def setUp(self):
        super().setUp()
        self.share = self.folder("kio-fuse-AbC123/smb/nas.example.com/media")
        self.enterContext(mock.patch.object(kiofuse, "_answered", ""))

    def test_a_share_just_opened_isnt_opened_again(self):
        # The table doesn't list kio-fuse yet, and never will in this test.
        need_widgets(self)
        from ftptus.ui.local_pane import LocalPane
        asked = []

        def opens(address, timeout_ms=0):
            asked.append(address)
            return self.share, ""
        home = self.folder("home")
        backend = localfs.LocalBackend()
        backend.places = lambda recent: []
        with mock.patch.object(kiofuse, "mount", opens):
            pane = LocalPane(folder=home, backend=backend, fallback_folder=home)
            self.addCleanup(pane.deleteLater)
            pane.set_folder("smb://nas.example.com/media")
            self.assertTrue(spin(lambda: pane.current_folder() == self.share))
            spin(lambda: False, 0.2)
        self.assertEqual(len(asked), 1)

    def test_what_kio_fuse_answered_is_todays_before_the_table_says_so(self):
        self.assertTrue(kiofuse.is_stale(self.share))
        with mock.patch.object(kiofuse, "_answered", kiofuse.split(self.share)[0]):
            self.assertFalse(kiofuse.is_stale(self.share))
            self.assertEqual(places.missing_drive(self.share), "")
        old = "/run/user/1000/kio-fuse-Zz9Yy8/smb/nas.example.com/media"
        self.assertTrue(kiofuse.is_stale(old))

    def test_a_folders_address_leads_back_to_it(self):
        root = "/run/user/1000/kio-fuse-AbC123/smb/nas.example.com"
        for name in ("Vol #1", "100%", "a%20b", "what?", "tail ", "plain & simple", "Café"):
            with self.subTest(name=name):
                address = kiofuse.clean_address(kiofuse.address_of(f"{root}/media/{name}"))
                url = QUrl(address)
                self.assertEqual((url.path(), url.fragment(), url.query()),
                                 (f"/media/{name}", "", ""))


class SpacesInNamesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = str(Path(self.enterContext(tempfile.TemporaryDirectory())).resolve())
        for name in ("Movies", "Movies ", " lead"):
            os.mkdir(f"{self.tmp}/{name}")
        Path(self.tmp, "Movies", "keep.mkv").touch()

    def test_real_paths_keep_their_spaces(self):
        self.assertEqual(localfs.normalize("/a/Movies /"), "/a/Movies ")
        self.assertEqual(localfs.list_folder(f"{self.tmp}/Movies ").entries, [])
        self.assertEqual(localfs.nearest_folder(f"{self.tmp}/Movies "), f"{self.tmp}/Movies ")
        self.assertEqual(localfs.crumbs("/a /b")[1], ("a ", "/a "))

    def test_typed_spaces_are_a_slip_unless_the_folder_has_them(self):
        def typed(text):
            return localfs.resolve_typed(text, self.tmp, "/home/user", os.path.isdir)
        self.assertEqual(typed(f"{self.tmp}/Movies "), f"{self.tmp}/Movies ")
        self.assertEqual(typed(" lead"), f"{self.tmp}/ lead")
        self.assertEqual(typed(f"  {self.tmp}/Movies"), f"{self.tmp}/Movies")
        os.rmdir(f"{self.tmp}/Movies ")
        self.assertEqual(typed(f"{self.tmp}/Movies "), f"{self.tmp}/Movies")
        self.assertEqual(typed("   "), "")

    def test_the_pane_opens_the_folder_that_was_opened(self):
        need_widgets(self)
        from ftptus.ui.local_pane import LocalPane
        backend = localfs.LocalBackend()
        backend.places = lambda recent: []
        pane = LocalPane(folder=f"{self.tmp}/Movies ", backend=backend, fallback_folder=self.tmp)
        self.addCleanup(pane.deleteLater)                 # as saved in the settings
        self.assertTrue(spin(lambda: pane.state() == "empty"), pane.state())
        self.assertEqual(pane.current_folder(), f"{self.tmp}/Movies ")
        pane.set_folder(self.tmp)
        pane.set_folder(f"{self.tmp}/Movies ")            # a double-click
        self.assertEqual(pane.current_folder(), f"{self.tmp}/Movies ")
        os.rmdir(f"{self.tmp}/Movies ")
        pane._loc.edit.setText(f"{self.tmp}/Movies ")
        pane._loc._commit()                               # typed, with a slip
        self.assertEqual(pane.current_folder(), f"{self.tmp}/Movies")


def server(n: int, **changes) -> dict:
    return {"id": f"{n:012x}", "name": f"S{n}", "protocol": "sftp", "host": f"h{n}.example.com",
            "port": 2222, "user": "user", "auth_mode": "key", "remote_root": "", **changes}


class SettingsKeptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.tmp / "settings.json"
        self.enterContext(mock.patch.object(config, "SETTINGS_FILE", self.file))
        self.enterContext(mock.patch.object(config, "_unread", None))

    def write(self, raw) -> str:
        text = raw if isinstance(raw, str) else json.dumps(raw)
        self.file.write_text(text, encoding="utf-8")
        return text

    def raw(self, *servers, **top) -> dict:
        in_use = {k: servers[0][k] for k in config.SERVER_FIELDS} if servers else {}
        return {**in_use, "servers": list(servers),
                "current_server": servers[0]["id"] if servers else "", **top}

    def bad(self) -> list[str]:
        return sorted(p.name for p in self.tmp.glob("*.bad*"))

    def test_every_saved_server_is_loaded(self):
        self.write(self.raw(*[server(n) for n in range(150)]))
        s = Settings.load()
        s.save()
        self.assertEqual(len(Settings.load().servers), 150)
        self.assertEqual((self.bad(), s.load_problem), ([], ""))

    def test_a_server_left_out_is_kept_in_a_copy_and_said(self):
        text = self.write(self.raw(server(1), server(2, protocol="sftp3")))
        with self.assertLogs(config.log, "WARNING"):
            s = Settings.load()
        s.save()
        self.assertEqual([e["name"] for e in s.servers], ["S1"])
        self.assertEqual((self.tmp / "settings.json.bad").read_text(), text)
        self.assertEqual((self.tmp / "settings.json.bad").stat().st_mode & 0o777, 0o600)
        self.assertIn("A saved server couldn't be read", s.load_problem)
        self.assertIn("settings.json.bad", s.load_problem)

    def test_a_server_with_a_damaged_id_gets_a_new_one(self):
        self.write(self.raw(server(1), server(2, id="?"), server(3, id=server(1)["id"])))
        s = Settings.load()
        self.assertEqual([e["name"] for e in s.servers], ["S1", "S2", "S3"])
        self.assertEqual(len({e["id"] for e in s.servers}), 3)

    def test_a_later_bad_file_never_replaces_an_earlier_copy(self):
        for text in ("{one", "{two", "{one", "{three"):
            self.write(text)
            with self.assertLogs(config.log, "WARNING"):
                Settings.load()
        self.assertEqual({(self.tmp / n).read_text() for n in self.bad()},
                         {"{one", "{two", "{three"})
        self.assertEqual(len(self.bad()), 3)

    def test_a_file_that_cant_be_read_is_never_saved_over(self):
        text = self.write(self.raw(server(1)))
        for code in (errno.EIO, errno.EACCES):
            with self.subTest(code=code), self.assertLogs(config.log, "WARNING"):
                with mock.patch.object(Path, "read_bytes", side_effect=OSError(code, "no")), \
                        mock.patch.object(Path, "read_text", side_effect=OSError(code, "no")):
                    s = Settings.load()
                s.host = "new.example.com"
                s.save()
                self.assertEqual(self.file.read_text(), text)
                self.assertEqual(self.bad(), [])
                self.assertIn("aren't saved", s.load_problem)
        s = Settings.load()                      # it can be read again: all as before
        s.save()
        self.assertEqual(Settings.load().servers[0]["name"], "S1")

    def test_a_damaged_file_that_cant_be_copied_is_never_saved_over(self):
        text = self.write("{broken")
        with mock.patch.object(config.os, "fsync", side_effect=OSError(errno.ENOSPC, "full")), \
                self.assertLogs(config.log, "WARNING"):
            s = Settings.load()
            s.save()
        self.assertEqual((self.file.read_text(), self.bad()), (text, []))

    def test_a_damaged_connection_doesnt_change_the_saved_server(self):
        for change in ({"port": None}, {"port": 0}, {"host": 5}, {"host": "a;b"}, {"host": ""},
                       {"protocol": "gopher"}, {"auth_mode": []}):
            with self.subTest(change=change):
                self.write(self.raw(server(1), server(2), **change))
                with mock.patch.object(config.log, "warning"):
                    s = Settings.load()
                self.assertEqual(s.servers, [server(1), server(2)])
                self.assertEqual(s.connection_fields(),
                                 {k: server(1)[k] for k in config.SERVER_FIELDS})


class StartupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.locks = [self.tmp / "config" / "instance.lock", self.tmp / "state" / "instance.lock"]

    def test_both_folders_are_locked(self):
        from ftptus.paths import CONFIG_DIR, QUEUE_FILE
        self.assertEqual([p.parent for p in app_main._lock_paths()],
                         [CONFIG_DIR, QUEUE_FILE.parent])
        for held in self.locks:                 # an older version holds only the first
            with self.subTest(held=held.parent.name):
                fd = app_main._acquire_instance_lock(held)
                self.assertEqual(app_main._acquire_instance_locks(self.locks), (None, True))
                os.close(fd)
                locks, certain = app_main._acquire_instance_locks(self.locks)   # let go of both
                self.assertEqual((len(locks), certain), (2, True))
                for fd in locks:
                    os.close(fd)

    def test_a_folder_without_locks_isnt_another_copy(self):
        with mock.patch.object(fcntl, "flock", side_effect=OSError(errno.ENOLCK, "No locks")), \
                self.assertLogs(app_main.log, "WARNING"):
            self.assertEqual(app_main._acquire_instance_locks(self.locks), ([], False))
        for code in (errno.EWOULDBLOCK, errno.EACCES):
            with mock.patch.object(fcntl, "flock", side_effect=OSError(code, "locked")):
                self.assertEqual(app_main._acquire_instance_locks(self.locks), (None, True))

    def main(self, **patches) -> tuple[int, str, mock.Mock]:
        err = io.StringIO()
        with mock.patch.object(app_main, "_check_dependencies", return_value=[]), \
                mock.patch.object(app_main.logging, "basicConfig"), \
                mock.patch.object(app_main, "_show_missing_dialog") as dialog, \
                mock.patch.multiple(app_main, **patches), redirect_stderr(err):
            return app_main.main([]), err.getvalue(), dialog

    def test_a_folder_that_cant_be_written_is_said(self):
        denied = PermissionError(errno.EACCES, "Permission denied", str(self.tmp / "config"))
        with mock.patch("ftptus.paths.ensure_dirs", side_effect=denied):
            code, err, dialog = self.main(make_application=mock.Mock())
        self.assertEqual(code, 1)
        self.assertIn(str(self.tmp / "config"), err)
        self.assertIn("can't write to a folder", err)
        dialog.assert_called_once()

    def test_without_locks_a_copy_that_answers_is_found(self):
        ask = mock.Mock(return_value=True)
        code, _err, _dialog = self.main(
            _acquire_instance_locks=lambda paths: ([], False), _ask_running_instance_to_show=ask,
            make_application=mock.Mock(side_effect=AssertionError("started a second copy")))
        self.assertEqual(code, 0)
        ask.assert_called_once()


class RenameOnAMacTest(unittest.TestCase):
    """renamex_np stood in for: what matters is that it is asked, and heeded."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.tmp / "a").write_text("a")
        self.enterContext(mock.patch.object(localfs, "_renameat2", return_value=None))

    def rename(self, call):
        with mock.patch.object(localfs, "_renamex_np", return_value=call):
            localfs.rename_noreplace(str(self.tmp / "a"), str(self.tmp / "b"))

    def test_a_file_made_at_the_last_moment_isnt_replaced(self):
        import ctypes

        def exclusive(src, dst, flags):
            self.assertEqual(flags, 0x4)
            Path(os.fsdecode(dst)).write_text("theirs")
            ctypes.set_errno(errno.EEXIST)
            return -1
        with self.assertRaises(FileExistsError):
            self.rename(exclusive)
        self.assertEqual((self.tmp / "b").read_text(), "theirs")

    def test_a_drive_that_doesnt_know_it_still_renames(self):
        import ctypes

        def unsupported(*_args):
            ctypes.set_errno(errno.ENOTSUP)
            return -1
        self.rename(unsupported)
        self.assertEqual((self.tmp / "b").read_text(), "a")


class WidgetsInTheirOwnProcess(unittest.TestCase):
    TESTS = ("DriveNotAnsweringTest.test_the_picker_says_so",
             "KioFuseTest.test_a_share_just_opened_isnt_opened_again",
             "SpacesInNamesTest.test_the_pane_opens_the_folder_that_was_opened")

    def test_widgets(self):
        app = QCoreApplication.instance()
        if os.environ.get(CHILD) or app is None or isinstance(app, QApplication):
            self.skipTest("they run in this process")
        done = subprocess.run(
            [sys.executable, "-m", "unittest", *(f"{__name__}.{name}" for name in self.TESTS)],
            env={**os.environ, CHILD: "1"}, capture_output=True, text=True, timeout=120,
            cwd=Path(__file__).resolve().parents[2])
        self.assertEqual(done.returncode, 0, done.stderr)
        if IS_LINUX:                       # a Mac skips Linux's own
            self.assertNotIn("skipped", done.stderr)


if __name__ == "__main__":
    unittest.main()
