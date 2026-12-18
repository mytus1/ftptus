"""Shares opened the KDE way (kiofuse): addresses, kio-fuse's folders, a
folder from an earlier login, and what the places and the queue make of
them.  Offline: kio-fuse itself is never asked (tests/previews and a manual
run against a share do that); its mount table is made up."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from ftptus import fsinfo, kiofuse, places

ROOT = "/run/user/1000/kio-fuse-AbC123"
OLD = "/run/user/1000/kio-fuse-Zz9Yy8"


@unittest.skipIf(sys.platform == "darwin", "kio-fuse is Linux only")
class AddressTest(unittest.TestCase):
    def test_only_smb_addresses(self):
        self.assertTrue(kiofuse.is_address("smb://nas.example.com/media"))
        self.assertTrue(kiofuse.is_address("  SMB://nas.example.com "))
        for text in ("/srv/files", "ftp://h/x", "smb:/h", "~/smb://x", ""):
            self.assertFalse(kiofuse.is_address(text), text)

    def test_cleaned_or_refused(self):
        c = kiofuse.clean_address
        self.assertEqual(c("SMB://user@nas.example.com/media/TV/"),
                         "smb://user@nas.example.com/media/TV")
        self.assertEqual(c("smb://nas.example.com"), "smb://nas.example.com")
        for bad in ("smb://", "smb:///media", "smb://h/media/../etc", "smb://h/a\x07b",
                    "smb://h/a‮b", "ftp://h/x"):
            self.assertIsNone(c(bad), repr(bad))

    def test_shown_without_the_user_name(self):
        self.assertEqual(kiofuse.shown_address("smb://user@nas.example.com:445/media"),
                         "smb://nas.example.com:445/media")


@unittest.skipIf(sys.platform == "darwin", "kio-fuse is Linux only")
class FolderTest(unittest.TestCase):
    P = f"{ROOT}/smb/user@nas.example.com/media/TV Shows"

    def test_its_parts(self):
        self.assertEqual(kiofuse.split(self.P),
                         (ROOT, "smb", "user@nas.example.com", "/media/TV Shows"))
        self.assertEqual(kiofuse.address_of(self.P), "smb://user@nas.example.com/media/TV Shows")
        self.assertEqual(kiofuse.share_root(self.P), f"{ROOT}/smb/user@nas.example.com/media")
        self.assertEqual(kiofuse.share_name(self.P), "media")
        self.assertEqual(kiofuse.share_name(f"{ROOT}/smb/user@nas.example.com"),
                         "nas.example.com")

    def test_other_folders_are_not_kio_fuse(self):
        for path in ("/srv/files", "/run/user/1000/other/smb/h/s", "/mnt/nas/media"):
            self.assertFalse(kiofuse.is_kiofuse(path), path)
            self.assertFalse(kiofuse.is_stale(path), path)
            self.assertEqual(kiofuse.translate(path), path)


@unittest.skipIf(sys.platform == "darwin", "kio-fuse is Linux only")
class StaleTest(unittest.TestCase):
    """A made-up kio-fuse folder for 'today', with the share open in it."""

    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.live = str(tmp / "kio-fuse-AbC123")
        os.makedirs(f"{self.live}/smb/nas.example.com/media/TV")
        self.old = str(tmp / "kio-fuse-Zz9Yy8")
        table = [SimpleNamespace(target=self.live, fstype=kiofuse.FSTYPE)]
        self.enterContext(mock.patch.object(fsinfo, "mounts", return_value=table))

    def test_an_earlier_logins_folder_is_stale(self):
        old = f"{self.old}/smb/nas.example.com/media/TV"
        self.assertTrue(kiofuse.is_stale(old))
        self.assertFalse(kiofuse.is_stale(f"{self.live}/smb/nas.example.com/media/TV"))

    def test_translated_once_the_share_is_open_today(self):
        old = f"{self.old}/smb/nas.example.com/media/TV"
        self.assertEqual(kiofuse.translate(old), f"{self.live}/smb/nas.example.com/media/TV")

    def test_not_translated_while_the_share_isnt_open(self):
        old = f"{self.old}/smb/nas.example.com/music"
        self.assertTrue(kiofuse.is_stale(old))
        self.assertEqual(kiofuse.translate(old), old)
        self.assertEqual(places.missing_drive(old), "music")     # it waits, by name

    def test_places_name_the_share(self):
        here = f"{self.live}/smb/nas.example.com/media/TV"
        self.assertEqual(places.drive_name(here), "media")
        with mock.patch.object(places, "needs_staging", return_value=True), \
                mock.patch.object(places, "free_bytes", return_value=fsinfo.FREE_UNKNOWN):
            top = places.describe(f"{self.live}/smb/nas.example.com/media")
            inside = places.describe(here)
        self.assertEqual((top.kind, top.title), ("drive", "media"))
        self.assertEqual(inside.title, "media › TV")


class MountWithoutKioFuseTest(unittest.TestCase):
    def test_refused_address_never_reaches_dbus(self):
        path, problem = kiofuse.mount("smb://h/../etc")
        self.assertEqual(path, "")
        self.assertIn("isn't an address FTPtus can open", problem) if sys.platform != "darwin" \
            else self.assertIn("Finder", problem)


if __name__ == "__main__":
    unittest.main()
