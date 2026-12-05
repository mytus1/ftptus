"""Every failure the engine can report gets plain words and an action."""
from __future__ import annotations

import sys
import unittest
from unittest import mock

from ftptus import messages

# Where a removable drive is mounted (the path alone names the drive).
MEDIA = "/Volumes/Media" if sys.platform == "darwin" else "/run/media/user/Media"


class FriendlyErrorTest(unittest.TestCase):
    def setUp(self):
        # Destinations in these tests are never "unplugged".
        self.enterContext(mock.patch("ftptus.places._is_mounted", return_value=True))

    def headline(self, raw: str, dest: str = "/home/user/Downloads") -> str:
        return messages.friendly_error(raw, dest)[0]

    def test_safety_refusals_have_their_own_wording(self):
        cases = {
            "This item's name can't be downloaded safely.": "This item's name isn't safe to download",
            "A value contains a control character and can't be used.": "This item's name isn't safe to download",
            "The password contains characters that can't be used.": "Your password can't be used",
            "The server address in Settings isn't valid.": "The server details aren't valid",
            "The user name in Settings isn't valid.": "The server details aren't valid",
            "The port setting isn't valid.": "The server details aren't valid",
            "The staging folder /x can't be used safely (other users can change it). ":
                "The preparation folder can't be used",
            "Cannot create the staging folder /x: Permission denied":
                "The preparation folder can't be used",
            "There's a link called Show in the destination": "Something with that name is already there",
            "The destination folder's name can't be used safely.": "The folder you're saving to can't be used",
            "The segments setting isn't a number.": "A setting isn't valid",
            "The download isn't a plain file or folder, so it wasn't moved.": "This download couldn't be moved",
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(self.headline(raw), want)

    def test_password_refusal_is_not_mistaken_for_a_login_failure(self):
        self.assertNotEqual(self.headline("The password contains characters that can't be used."),
                            "The server didn't accept the login")

    def test_existing_rules_still_apply(self):
        self.assertEqual(self.headline("lftp exited with status 1. Login failed: Permission denied"),
                         "The server didn't accept the login")
        self.assertEqual(self.headline("Cannot create /home/user/Downloads/x: Permission denied"),
                         "Couldn't save to that folder")

    def test_every_answer_has_advice(self):
        for raw in ("", "weird", "This item's name can't be downloaded safely."):
            with self.subTest(raw=raw):
                headline, advice = messages.friendly_error(raw, "/home/user/Downloads")
                self.assertTrue(headline and advice)


class LocalDownloadProblemTest(unittest.TestCase):
    """Problems on this computer, which lftp words as "<cmd>: /local/path:
    <error>", are told apart from the server's replies."""

    def setUp(self):
        self.enterContext(mock.patch("ftptus.places._is_mounted", return_value=True))

    def said(self, raw, platform):
        with mock.patch("sys.platform", platform):
            return messages.friendly_error(raw, "/home/user/Downloads")

    def test_a_name_the_drive_cant_store(self):
        # Measured: APFS refuses a name that isn't UTF-8; lftp saves the rest.
        raw = "mirror: /home/user/Downloads/Show/\ufffd.txt: Illegal byte sequence"
        for platform in ("darwin", "linux"):
            headline, advice = self.said(raw, platform)
            self.assertEqual(headline, "A name in this folder can't be saved on this drive")
            self.assertIn("Rename that file on the server", advice)

    def test_macos_privacy_settings_saying_no(self):
        raw = "mirror: /home/user/Downloads/Show: Operation not permitted"
        headline, advice = self.said(raw, "darwin")
        self.assertEqual(headline, "macOS didn't let FTPtus save there")
        self.assertIn("Privacy & Security", advice)
        # Linux: the folder's own permissions.
        self.assertEqual(self.said(raw, "linux")[0], "Couldn't save to that folder")

    def test_a_folder_this_account_cant_write_in(self):
        raw = "pget: /home/user/Downloads/Show.mkv: Permission denied"
        for platform in ("darwin", "linux"):
            headline, advice = self.said(raw, platform)
            self.assertEqual(headline, "Couldn't save to that folder")
            self.assertIn("isn't allowed to write there", advice)

    def test_a_drive_that_can_only_be_read(self):
        # Found before the download starts (jobs.READ_ONLY_DRIVE), or a drive
        # that turned read-only during the move.
        for raw in ("The destination drive is read-only.",
                    "Move failed: [Errno 30] Read-only file system: 'Show.mkv.part'"):
            for platform in ("darwin", "linux"):
                headline, advice = self.said(raw, platform)
                self.assertEqual(headline, "This drive can only be read", raw)
                self.assertEqual(advice, "Choose a folder on another drive, then press Try again.")

    def test_a_mac_names_ntfs_when_that_is_why(self):
        raw = "The destination drive is read-only."
        with mock.patch("ftptus.fsinfo.fstype", return_value="ntfs"):
            self.assertIn("formatted for Windows (NTFS)", self.said(raw, "darwin")[1])
            self.assertNotIn("NTFS", self.said(raw, "linux")[1])
        with mock.patch("ftptus.fsinfo.fstype", return_value="exfat"):
            self.assertNotIn("NTFS", self.said(raw, "darwin")[1])

    def test_the_servers_own_replies_keep_their_words(self):
        for platform in ("darwin", "linux"):
            self.assertEqual(self.said("mirror: Access failed: 550 Permission denied (/srv/x)",
                                       platform)[0], "Your account can't download this")
            self.assertEqual(self.said("mirror: Access failed: 550 Operation not permitted",
                                       platform)[0], "Your account can't download this")


class InstallAdviceTest(unittest.TestCase):
    """How to install lftp depends on the system (pacman is Arch's)."""

    def advice(self, *, platform: str, arch_release: bool, pacman: bool) -> str:
        with mock.patch.object(messages.sys, "platform", platform), \
                mock.patch.object(messages.os.path, "exists",
                                  side_effect=lambda p: arch_release and p == "/etc/arch-release"), \
                mock.patch.object(messages.shutil, "which",
                                  side_effect=lambda name: "/usr/bin/pacman" if pacman else None):
            return messages.friendly_error("lftp is not installed.")[1]

    def test_arch_and_cachyos_get_pacman(self):
        self.assertEqual(self.advice(platform="linux", arch_release=True, pacman=True),
                         "Install it with:  sudo pacman -S lftp")
        self.assertEqual(self.advice(platform="linux", arch_release=False, pacman=True),
                         "Install it with:  sudo pacman -S lftp")

    def test_other_linux_systems_and_macos(self):
        self.assertEqual(self.advice(platform="linux", arch_release=False, pacman=False),
                         "Install lftp with your system's package manager.")
        self.assertEqual(self.advice(platform="darwin", arch_release=False, pacman=False),
                         "Install it with:  brew install lftp")

    def test_the_engines_words_name_no_package_manager(self):
        from ftptus import jobs
        self.assertNotIn("pacman", jobs.LFTP_MISSING)
        self.assertEqual(messages.friendly_error(jobs.LFTP_MISSING)[0], "A required program is missing")
        with mock.patch.object(messages.sys, "platform", "darwin"):
            self.assertEqual(messages.friendly_upload_error(jobs.LFTP_MISSING),
                             ("A required program is missing", "Install it with:  brew install lftp"))


class FriendlyUploadErrorTest(unittest.TestCase):
    """Uploads: the engine's own refusals and lftp's words (captured from
    lftp 4.9.3 where marked) get upload wording."""

    def setUp(self):
        self.enterContext(mock.patch("ftptus.places._is_mounted", return_value=True))

    def headline(self, raw: str, source: str = "/home/user/Videos/a.mkv") -> str:
        return messages.friendly_upload_error(raw, source)[0]

    def lftp(self, *lines: str) -> str:
        return "lftp exited with status 1. " + " | ".join(lines)

    def test_the_engines_own_refusals(self):
        from ftptus import jobs
        cases = {
            jobs.UNSAFE_UPLOAD_NAME: "This item's name isn't safe to upload",
            "A value contains a control character and can't be used.":
                "This item's name isn't safe to upload",
            jobs.UPLOAD_UNSAFE_INSIDE + "sub/x�y": "Something in this folder has a name that "
                                                       "isn't safe to upload",
            jobs.UPLOAD_TAKEN: "Something with this name is already on the server",
            jobs.UPLOAD_LINK: "This is a link, not a file",
            jobs.UPLOAD_NOT_PLAIN: "This item can't be uploaded",
            jobs.UPLOAD_MISSING: "It's no longer on this computer",
            jobs.UPLOAD_SIZE_DIFFERS: "The server didn't keep all of it",
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(self.headline(raw), want)

    def test_the_server_refuses(self):
        cases = {
            # Permission (pyftpdlib's words, captured; vsftpd, ProFTPD, SFTP)
            "put: /home/user/a.mkv: Access failed: 550 Not enough privileges. (/x.bin)":
                "The server didn't let you save here",
            "put: /home/user/a.mkv: Access failed: 553 Could not create file.":
                "The server didn't let you save here",
            "put: Access failed: 550 /up/a.mkv: Permission denied":
                "The server didn't let you save here",
            "mirror: Access failed: Permission denied (/up/Show)": "The server didn't let you save here",
            "put: Access failed: 550 Read-only file system": "The server didn't let you save here",
            # Out of space / quota
            "put: /home/user/a.mkv: Access failed: 552 Requested file action aborted. "
            "Exceeded storage allocation.": "The server is out of space",
            "put: Access failed: 452 Insufficient storage space": "The server is out of space",
            "put: Access failed: 550 Disk quota exceeded": "The server is out of space",
            "put: Access failed: No space left on device": "The server is out of space",
            # SFTP's catch-all (OpenSSH says just "Failure", e.g. when its disk is full)
            "put: /home/user/a.mkv: Access failed: Failure": "The server couldn't save it",
            # Busy
            "put: Access failed: 450 File busy": "The file on the server is in use",
            "put: Access failed: 550 The process cannot access the file because it is being "
            "used by another process.": "The file on the server is in use",
            # Name refused
            "put: Access failed: 553 Prohibited file name: a:b.mkv": "The server didn't accept the name",
            "put: Access failed: 553 Requested action not taken.": "The server didn't accept the name",
            "put: Access failed: 550 Invalid file name": "The server didn't accept the name",
            # The folder it was going into has gone (pyftpdlib's words, captured)
            "put: /home/user/a.mkv: Access failed: 550 No such file or directory. (/gone/x.bin)":
                "The server folder isn't there any more",
        }
        for line, want in cases.items():
            with self.subTest(line=line):
                self.assertEqual(self.headline(self.lftp(line)), want)

    def test_problems_on_this_computer(self):
        cases = {
            # captured: a file gone from this computer
            "put: /home/user/not here.bin: No such file or directory":
                "It's no longer on this computer",
            "put: /home/user/a.mkv: Permission denied": "This computer won't let the app read it",
            "mirror: opendir(/home/user/Show/sub): Permission denied":
                "This computer won't let the app read it",
            "put: /home/user/a.mkv: file size increased during transfer":
                "The file changed while it was being uploaded",
        }
        for line, want in cases.items():
            with self.subTest(line=line):
                self.assertEqual(self.headline(self.lftp(line)), want)

    def test_connections(self):
        cases = {
            "put: /home/user/a.mkv: Login failed: 530 Authentication failed.":   # captured
                "The server didn't accept the login",
            "put: /a: Fatal error: Permission denied (publickey,password).":
                "The server didn't accept the login",
            "put: Fatal error: max-retries exceeded (Connection refused)":
                "The server didn't accept the connection",
            "put: Fatal error: max-retries exceeded (421 Too many connections)":
                "The server has too many connections open",
            "put: /home/user/a.mkv: Fatal error: Certificate verification: Not trusted (AA:BB)":
                "The server's identity couldn't be confirmed",
            "put: Access failed: Connection reset by peer": "The connection to the server was lost",
            "Peer closed connection | put: Fatal error: Broken pipe":
                "The connection to the server was lost",
            "put: Fatal error: max-retries exceeded (Connection timed out)":
                "Couldn't reach the server",
        }
        for line, want in cases.items():
            with self.subTest(line=line):
                self.assertEqual(self.headline(self.lftp(line)), want)

    def test_an_unknown_failure_and_nothing_at_all(self):
        self.assertEqual(self.headline(self.lftp("something odd")), "The upload stopped unexpectedly")
        self.assertEqual(self.headline("lftp exited with status 255."),
                         "The upload stopped unexpectedly")
        self.assertEqual(messages.friendly_upload_error("weird"),
                         ("Something went wrong", "Try again, or open Details to see more."))
        self.assertEqual(messages.friendly_upload_error(""), ("Something went wrong", "Try again."))

    def test_no_download_wording_for_an_upload(self):
        for raw in (self.lftp("put: Access failed: 550 Permission denied"),
                    self.lftp("put: Access failed: 550 No such file or directory"),
                    self.lftp("put: Access failed: No space left on device"),
                    "lftp exited with status 1. weird", "Cannot create the staging folder /x"):
            with self.subTest(raw=raw):
                self.assertNotIn("download", " ".join(messages.friendly_upload_error(raw)).lower())

    def test_an_unplugged_drive_it_comes_from_is_named(self):
        with mock.patch("ftptus.places._is_mounted", return_value=False):
            headline, advice = messages.friendly_upload_error(
                self.lftp(f"put: {MEDIA}/a.mkv: No such file or directory"),
                f"{MEDIA}/a.mkv")
        self.assertEqual(headline, "Media isn't plugged in")
        self.assertIn("Plug it back in", advice)

    def test_every_answer_has_advice(self):
        for raw in ("", "x", self.lftp("put: Access failed: 552 x"), "The item to upload is no "
                    "longer on this computer."):
            with self.subTest(raw=raw):
                headline, advice = messages.friendly_upload_error(raw)
                self.assertTrue(headline and advice.endswith("."))

    def test_a_busy_server_gets_advice_that_fits_the_direction(self):
        busy = self.lftp("put: Login failed: 421 Too many connections from the same IP address.")
        headline, advice = messages.friendly_upload_error(busy)
        self.assertEqual(headline, "The server has too many connections open")
        self.assertIn("Transfers at the same time", advice)
        self.assertNotIn("Connections per file", advice)      # uploads use one per file
        down = messages.friendly_error(busy.replace("put:", "pget:"))
        self.assertIn("Connections per file", down[1])

    def test_one_call_for_a_job_of_either_direction(self):
        from ftptus.jobs import Job
        up = Job(name="a", remote_path="/up/a", is_dir=False, destination="/mnt/data/up",
                 direction="upload", local_source="/home/user/a",
                 error=self.lftp("put: Access failed: 550 Not enough privileges."))
        # An upload's destination is a folder on the server: never taken for
        # a drive on this computer (/mnt/data isn't mounted here).
        with mock.patch("ftptus.places._is_mounted", return_value=False):
            self.assertEqual(messages.friendly_job_error(up)[0], "The server didn't let you save here")
        down = Job(name="a", remote_path="/data/a", is_dir=False, destination="/home/user/Downloads",
                   error=self.lftp("pget: Access failed: 550 Permission denied."))
        self.assertEqual(messages.friendly_job_error(down)[0], "Your account can't download this")


if __name__ == "__main__":
    unittest.main()


class LocalUploadRefusalTest(unittest.TestCase):
    def test_macos_privacy_settings_saying_no(self):
        raw = "mirror: /Users/user/Desktop/Show: Operation not permitted"
        with mock.patch("sys.platform", "darwin"):
            headline, advice = messages.friendly_upload_error(raw)
        self.assertEqual(headline, "macOS didn't let FTPtus read it")
        self.assertIn("Privacy & Security", advice)
        with mock.patch("sys.platform", "linux"):
            self.assertEqual(messages.friendly_upload_error(raw)[0],
                             "This computer won't let the app read it")


class SpaceMessageTest(unittest.TestCase):
    """The space check's text names the right drive and says what to do."""

    def setUp(self):
        # The made-up drives are "plugged in" (they don't exist on this machine).
        patcher = mock.patch("ftptus.places.missing_drive", return_value="")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_short_preparation_folder_is_named_as_such(self):
        raw = "Staging area (/) has 7.7 GB free but 9.5 GB is needed."
        with mock.patch.object(messages, "drive_name",
                               side_effect=lambda p: "This computer" if p == "/" else "Media"):
            headline, advice = messages.friendly_error(raw, "/run/media/user/Media/TV")
        self.assertEqual(headline, "Not enough room to prepare this download")
        self.assertIn("Downloads to Media are first put together in the preparation folder "
                      "on your system drive, which has 7.7 GB free; this needs 9.5 GB.", advice)
        self.assertIn("Settings › Advanced", advice)
        self.assertNotIn("This computer", advice)

    def test_a_full_destination_names_the_drive(self):
        raw = "Destination (/run/media/user/Media) has 2.0 GB free but 9.5 GB is needed."
        with mock.patch.object(messages, "drive_name", return_value="Media"):
            headline, advice = messages.friendly_error(raw, "/run/media/user/Media/TV")
        self.assertEqual(headline, "Not enough free space")
        self.assertEqual(advice, "Media has 2.0 GB free, but this needs 9.5 GB. "
                                 "Free up some space there, then press Try again.")

    def test_the_system_drive_is_never_called_this_computer(self):
        raw = "Destination (/) has 1.0 GB free but 3.0 GB is needed."
        with mock.patch.object(messages, "drive_name", return_value="This computer"):
            _headline, advice = messages.friendly_error(raw, "/home/user/Downloads")
        self.assertTrue(advice.startswith("Your system drive has 1.0 GB free"), advice)
