"""Destination filesystem detection and free-space checks, with every mount,
filesystem type and free-space figure faked: nothing reads the machine's
real drives.  The mount table is a fake mountinfo file in a temporary
directory, never /proc/self/mountinfo."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from ftptus import fsinfo, places
from tests.unit import linux_only

GB = 1000 ** 3


def mountinfo_line(n: int, target: str, kind: str, source: str = "/dev/fake") -> str:
    escaped = target.replace("\\", "\\134").replace(" ", "\\040").replace("\t", "\\011")
    return f"{n} 1 8:{n} / {escaped} rw,relatime shared:{n} - {kind} {source} rw\n"


class FakeMountsCase(unittest.TestCase):
    """Points fsinfo at a fake mountinfo describing folders in a temp dir."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.mountinfo = self.tmp / "mountinfo"
        self.enterContext(mock.patch.object(fsinfo, "MOUNTINFO", str(self.mountinfo)))
        fsinfo.forget_mounts()
        self.addCleanup(fsinfo.forget_mounts)

    def set_mounts(self, *mounts: tuple[str, str]) -> None:
        self.mountinfo.write_text(
            "".join(mountinfo_line(i + 20, str(t), k) for i, (t, k) in enumerate(mounts)),
            encoding="utf-8")
        fsinfo.forget_mounts()


class MountinfoParsingTest(unittest.TestCase):
    def test_reads_target_type_and_source_past_the_optional_fields(self):
        data = (b"36 35 98:0 /mnt1 /mnt/parent rw,noatime master:1 shared:2 - ext3 /dev/root rw\n"
                b"37 35 98:1 / /home rw - btrfs /dev/sda2 rw,subvol=/@home\n")
        self.assertEqual(fsinfo.parse_mountinfo(data), (
            fsinfo.Mount("/mnt/parent", "ext3", "/dev/root"),
            fsinfo.Mount("/home", "btrfs", "/dev/sda2")))

    def test_octal_escapes_are_undone(self):
        data = b"40 1 8:17 / /run/media/user/My\\040Drive\\011x\\134y rw - ntfs3 /dev/sdb1 rw\n"
        self.assertEqual(fsinfo.parse_mountinfo(data)[0].target, "/run/media/user/My Drive\tx\\y")

    def test_malformed_lines_are_skipped(self):
        self.assertEqual(fsinfo.parse_mountinfo(b"garbage\n1 2 3\n\n"), ())


@linux_only
class FstypeTest(FakeMountsCase):
    """fstype() and mount_point() against the fake mount table."""

    def setUp(self):
        super().setUp()
        (self.tmp / "drive" / "TV").mkdir(parents=True)
        (self.tmp / "drive" / "inner").mkdir()
        self.set_mounts(("/", "btrfs"), (self.tmp / "drive", "ntfs3"),
                        (self.tmp / "drive" / "inner", "ext4"))

    def test_reports_the_type_of_the_mount_holding_the_path(self):
        self.assertEqual(fsinfo.fstype(self.tmp / "drive" / "TV"), "ntfs3")
        self.assertEqual(fsinfo.mount_point(self.tmp / "drive" / "TV"), str(self.tmp / "drive"))

    def test_the_longest_mount_point_wins(self):
        self.assertEqual(fsinfo.fstype(self.tmp / "drive" / "inner"), "ext4")
        self.assertEqual(fsinfo.fstype(self.tmp), "btrfs")

    def test_a_name_that_merely_starts_like_a_mount_point_is_not_inside_it(self):
        (self.tmp / "drive-other").mkdir()
        self.assertEqual(fsinfo.fstype(self.tmp / "drive-other"), "btrfs")

    def test_asks_about_the_nearest_existing_folder_for_a_path_not_yet_created(self):
        self.assertEqual(fsinfo.fstype(self.tmp / "drive" / "not" / "made" / "yet"), "ntfs3")

    def test_links_are_resolved_to_the_mount_they_lead_to(self):
        (self.tmp / "shortcut").symlink_to(self.tmp / "drive" / "TV", target_is_directory=True)
        self.assertEqual(fsinfo.fstype(self.tmp / "shortcut"), "ntfs3")

    def test_a_later_mount_on_the_same_point_hides_the_earlier_one(self):
        self.set_mounts(("/", "btrfs"), (self.tmp / "drive", "ntfs3"), (self.tmp / "drive", "exfat"))
        self.assertEqual(fsinfo.fstype(self.tmp / "drive"), "exfat")

    def test_is_unknown_when_the_mount_table_cannot_be_read(self):
        self.mountinfo.unlink()
        fsinfo.forget_mounts()
        with self.assertLogs(fsinfo.log, "WARNING"):
            self.assertEqual(fsinfo.fstype(self.tmp), "unknown")
        self.assertEqual(fsinfo.mount_point(self.tmp), "/")

    def test_runs_no_subprocess(self):
        with mock.patch("subprocess.run") as run, mock.patch("subprocess.Popen") as popen:
            fsinfo.fstype(self.tmp / "drive")
            fsinfo.mount_point(self.tmp / "drive")
            fsinfo.needs_staging(self.tmp / "drive")
        run.assert_not_called()
        popen.assert_not_called()


@linux_only
class MountTableCacheTest(FakeMountsCase):
    def test_the_table_is_read_once_then_reused_for_a_few_seconds(self):
        self.set_mounts(("/", "ext4"))
        real_open = open
        with mock.patch("builtins.open", side_effect=real_open) as opened:
            for _ in range(20):
                fsinfo.mount_point(self.tmp)
        reads = [c for c in opened.call_args_list if c.args and c.args[0] == str(self.mountinfo)]
        self.assertEqual(len(reads), 1)

    def test_a_stale_table_is_read_again(self):
        self.set_mounts(("/", "ext4"))
        self.assertEqual(fsinfo.fstype(self.tmp), "ext4")
        self.mountinfo.write_text(mountinfo_line(20, "/", "xfs"), encoding="utf-8")
        self.assertEqual(fsinfo.fstype(self.tmp), "ext4")          # still cached
        with mock.patch.object(fsinfo.time, "monotonic",
                               return_value=fsinfo.time.monotonic() + fsinfo.MOUNT_TABLE_TTL + 1):
            self.assertEqual(fsinfo.fstype(self.tmp), "xfs")


class NeedsStagingTest(unittest.TestCase):
    def test_ntfs_exfat_and_fat_destinations_need_staging(self):
        for kind in ("ntfs3", "ntfs", "ntfs-3g", "fuseblk", "exfat", "vfat", "msdos", "NTFS3",
                     "ufsd_NTFS", "tuxera_ntfs"):
            with self.subTest(kind=kind), mock.patch.object(fsinfo, "fstype", return_value=kind):
                self.assertTrue(fsinfo.needs_staging("/srv/test-drive"))

    def test_linux_filesystems_do_not_need_staging(self):
        for kind in ("ext4", "btrfs", "xfs", "tmpfs", "zfs"):
            with self.subTest(kind=kind), mock.patch.object(fsinfo, "fstype", return_value=kind):
                self.assertFalse(fsinfo.needs_staging("/srv/test-drive"))

    def test_network_shares_are_staged_on_a_mac_only(self):
        for kind, mac in (("smbfs", True), ("nfs", True), ("afpfs", True), ("webdav", True),
                          ("cifs", False), ("apfs", False)):
            with self.subTest(kind=kind), mock.patch.object(fsinfo, "fstype", return_value=kind):
                with mock.patch("sys.platform", "darwin"):
                    self.assertIs(fsinfo.needs_staging("/Volumes/Share"), mac)
                with mock.patch("sys.platform", "linux"):
                    self.assertFalse(fsinfo.needs_staging("/mnt/share"))

    def test_unknown_filesystem_is_treated_as_linux(self):
        with mock.patch.object(fsinfo, "fstype", return_value="unknown"):
            self.assertFalse(fsinfo.needs_staging("/srv/test-drive"))


class FreeBytesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_measures_the_nearest_existing_folder(self):
        with mock.patch.object(fsinfo.shutil, "disk_usage",
                               return_value=SimpleNamespace(free=123, total=1000)) as usage:
            self.assertEqual(fsinfo.free_bytes(self.tmp / "a" / "b"), 123)
        usage.assert_called_once_with(self.tmp)

    def test_a_drive_that_reports_no_size_has_unknown_free_space(self):
        # A share opened through kio-fuse says it holds 0 bytes: no space
        # check may fail on it, and nothing is shown for it.
        with mock.patch.object(fsinfo.shutil, "disk_usage",
                               return_value=SimpleNamespace(free=0, total=0)):
            free = fsinfo.free_bytes(self.tmp)
        self.assertEqual(free, fsinfo.FREE_UNKNOWN)
        self.assertFalse(fsinfo.free_known(free))
        self.assertTrue(fsinfo.free_known(0))

    def test_a_kio_fuse_share_is_prepared_on_this_computer_first(self):
        with mock.patch.object(fsinfo, "fstype", return_value="fuse.kio-fuse"):
            self.assertTrue(fsinfo.needs_staging("/run/user/1000/kio-fuse-AbC123/smb/h/s"))

    def test_is_zero_when_the_drive_cannot_be_measured(self):
        with mock.patch.object(fsinfo.shutil, "disk_usage", side_effect=OSError("gone")), \
                self.assertLogs(fsinfo.log, "WARNING"):
            self.assertEqual(fsinfo.free_bytes(self.tmp), 0)


class ReadOnlyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_reads_the_mount_flag_of_the_nearest_existing_folder(self):
        for flag, want in ((os.ST_RDONLY, True), (0, False), (os.ST_RDONLY | os.ST_NOSUID, True)):
            with mock.patch.object(fsinfo.os, "statvfs",
                                   return_value=SimpleNamespace(f_flag=flag)) as vfs:
                self.assertIs(fsinfo.read_only(self.tmp / "a" / "b"), want)
            vfs.assert_called_once_with(self.tmp)

    def test_a_writable_temporary_folder(self):
        self.assertFalse(fsinfo.read_only(self.tmp))

    def test_false_when_it_cannot_be_told(self):
        with mock.patch.object(fsinfo.os, "statvfs", side_effect=OSError("gone")):
            self.assertFalse(fsinfo.read_only(self.tmp))


class SameFilesystemTest(unittest.TestCase):
    """Real stat() calls, but only on folders inside one temporary directory."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.tmp / "a").mkdir()
        (self.tmp / "b").mkdir()

    def test_two_folders_in_one_temp_dir_share_a_filesystem(self):
        self.assertTrue(fsinfo.same_filesystem(self.tmp / "a", self.tmp / "b"))

    def test_paths_not_yet_created_use_their_nearest_existing_parent(self):
        self.assertTrue(fsinfo.same_filesystem(self.tmp / "a" / "new", self.tmp / "b"))


class CheckSpaceTest(unittest.TestCase):
    """check_space() with free space, mount points and filesystem identity faked."""

    DEST = "/srv/test-drive/TV"
    STAGING = "/srv/test-staging"

    def setUp(self):
        self.free = {self.DEST: 500 * GB, self.STAGING: 500 * GB}
        self.free_bytes = self.enterContext(mock.patch.object(
            fsinfo, "free_bytes", side_effect=lambda p: self.free[str(p)]))
        self.enterContext(mock.patch.object(
            fsinfo, "mount_point",
            side_effect=lambda p: "/srv/test-drive" if str(p) == self.DEST else "/srv"))
        self.same_fs = self.enterContext(mock.patch.object(
            fsinfo, "same_filesystem", return_value=False))

    def test_absurd_size_is_refused_with_a_message_naming_the_drive(self):
        result = fsinfo.check_space(10 ** 15, self.DEST, None)
        self.assertFalse(result.ok)
        self.assertIn("Destination", result.message)
        self.assertIn("/srv/test-drive", result.message)
        self.assertIn("is needed", result.message)

    def test_download_that_fits_is_allowed(self):
        result = fsinfo.check_space(100 * GB, self.DEST, None)
        self.assertTrue(result.ok)
        self.assertEqual(result.message, "")

    def test_keeps_a_safety_margin_on_top_of_the_download_size(self):
        just_fits_without_margin = 495 * GB    # 495 GB * 1.02 > 500 GB free
        self.assertFalse(fsinfo.check_space(just_fits_without_margin, self.DEST, None).ok)

    def test_staging_area_on_another_filesystem_must_have_room_too(self):
        self.free[self.STAGING] = 10 * GB
        result = fsinfo.check_space(100 * GB, self.DEST, self.STAGING)
        self.assertFalse(result.ok)
        self.assertIn("Staging area", result.message)

    def test_staging_on_the_same_filesystem_is_only_counted_once(self):
        self.same_fs.return_value = True
        self.free[self.STAGING] = 0           # would fail if it were checked
        self.assertTrue(fsinfo.check_space(100 * GB, self.DEST, self.STAGING).ok)
        self.free_bytes.assert_called_once_with(self.DEST)


@linux_only
class StagingCandidatesTest(FakeMountsCase):
    """staging_candidates() over a fake mount table of temp folders, with free
    space and writability faked."""

    def setUp(self):
        super().setUp()
        self.root = self.tmp / "root"
        self.default = self.root / "cache" / "staging"
        self.big, self.spaced = self.tmp / "big", self.tmp / "with space"
        self.ro, self.ntfs = self.tmp / "ro", self.tmp / "ntfs"
        for d in (self.root, self.big, self.spaced, self.ro, self.ntfs):
            d.mkdir()
        self.set_mounts((self.root, "ext4"), (self.big, "btrfs"), (self.spaced, "xfs"),
                        (self.ro, "ext4"), (self.ntfs, "ntfs3"), (self.tmp / "proc", "proc"))
        self.enterContext(mock.patch.object(fsinfo, "DEFAULT_STAGING", self.default))
        self.free = {str(self.root): 10 * GB, str(self.big): 900 * GB,
                     str(self.spaced): 50 * GB, str(self.ro): 999 * GB, str(self.ntfs): 999 * GB}
        self.enterContext(mock.patch.object(
            fsinfo, "free_bytes", side_effect=lambda p: self.free.get(str(p), 0)))
        real_access = os.access
        self.enterContext(mock.patch.object(
            fsinfo.os, "access",
            side_effect=lambda p, mode: False if str(p) == str(self.ro) else real_access(p, mode)))

    def paths(self) -> list[str]:
        return [c.path for c in fsinfo.staging_candidates()]

    def test_the_mount_holding_the_apps_cache_offers_the_default_staging_folder(self):
        self.assertIn(str(self.default), self.paths())
        self.assertNotIn(str(self.root / ".ftptus-staging"), self.paths())

    def test_other_mounts_offer_a_hidden_folder_at_their_top(self):
        self.assertIn(str(self.big / ".ftptus-staging"), self.paths())

    def test_mount_points_with_spaces_are_handled(self):
        self.assertIn(str(self.spaced / ".ftptus-staging"), self.paths())

    def test_unwritable_mounts_and_non_linux_filesystems_are_not_offered(self):
        paths = self.paths()
        for excluded in (self.ro, self.ntfs, self.tmp / "proc"):
            self.assertFalse(any(p.startswith(str(excluded) + os.sep) for p in paths), paths)

    def test_most_free_space_first(self):
        self.assertEqual(self.paths()[0], str(self.big / ".ftptus-staging"))

    def test_the_current_choice_is_always_listed_first_if_not_offered(self):
        current = str(self.tmp / "elsewhere")
        self.assertEqual(fsinfo.staging_candidates(current)[0].path, current)


@linux_only
class ExtraDrivesTest(FakeMountsCase):
    """places._extra_drives() reads the same cached mount table."""

    def test_lists_the_users_removable_drives_and_mnt_but_not_system_mounts(self):
        user = "someone"
        self.set_mounts(("/", "ext4"), (f"/run/media/{user}/Media", "ntfs3"),
                        ("/run/media/other/Theirs", "ext4"), ("/mnt/backup", "ext4"),
                        ("/home", "btrfs"))
        with mock.patch.object(places.getpass, "getuser", return_value=user), \
                mock.patch.object(places.os, "access", return_value=True):
            self.assertEqual(places._extra_drives(), ["/mnt/backup", f"/run/media/{user}/Media"])

    def test_no_user_name_means_no_run_media_drives(self):
        self.set_mounts((f"/run/media/x/Media", "ntfs3"))
        with mock.patch.object(places.getpass, "getuser", side_effect=OSError), \
                mock.patch.object(places.os, "access", return_value=True):
            self.assertEqual(places._extra_drives(), [])


if __name__ == "__main__":
    unittest.main()
