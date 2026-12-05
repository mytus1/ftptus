"""Plain words for FTP and FTPS failures: lftp's (downloads, as the job sees
them: "lftp exited with status 1. <last log lines>"), and ftplib's and the
ssl module's (the browser's connection and folder errors).  The SFTP wording
must not move."""
from __future__ import annotations

import unittest
from unittest import mock

from ftptus import messages

# The job's error is "lftp exited with status N. " plus the last log lines
# joined with " | " (JobManager._log_tail).
PGET = 'pget -c -n 16 "/pub/Show.mkv" -o "/home/user/Downloads/Show.mkv"'
QUIT = "quit"


def job_error(*log_lines: str) -> str:
    return "lftp exited with status 1. " + " | ".join([PGET, QUIT, *log_lines][-3:])


class FtpJobErrorTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch("ftptus.places._is_mounted", return_value=True))

    def headline(self, raw: str) -> str:
        return messages.friendly_error(raw, "/home/user/Downloads")[0]

    def test_lftp_ftp_failures(self):
        cases = {
            # Sign-in
            "pget: Login failed: 530 Login incorrect.": "The server didn't accept the login",
            "mirror: Login failed: 530 Authentication failed.": "The server didn't accept the login",
            # Servers that cap connections per address
            "pget: Login failed: 421 Too many connections from the same IP address.":
                "The server has too many connections open",
            "pget: /pub/Show.mkv: Fatal error: 421 There are too many connections from your "
            "internet address.": "The server has too many connections open",
            "Login failed: 530 Sorry, the maximum number of clients (3) from your host are "
            "already connected.": "The server has too many connections open",
            "421 Too many users - please try again later": "The server has too many connections open",
            # Certificates, as lftp's GnuTLS build words them (measured) ...
            "pget: Fatal error: Certificate verification: The certificate is NOT trusted. "
            "The certificate issuer is unknown.  (A5:1E:BC:16:9A:0F:32:3A:F0:BA:29:4C:74:A5:"
            "4A:CE:81:02:19:0D)": "The server's identity couldn't be confirmed",
            "pget: Fatal error: Certificate verification: The certificate is NOT trusted. "
            "The certificate chain uses expired certificate.  (77:CB)":
                "The server's certificate has expired",
            "pget: Fatal error: Certificate verification: certificate common name doesn't "
            "match requested host name ‘ftp.example.com’ (E9:22)":
                "The server's certificate is for a different address",
            # ... and its OpenSSL build.
            "mirror: Fatal error: Certificate verification: Not trusted (AA:BB)":
                "The server's identity couldn't be confirmed",
            "pget: Fatal error: Certificate verification: certificate has expired (AA:BB)":
                "The server's certificate has expired",
            "Fatal error: Certificate verification: hostname mismatch":
                "The server's certificate is for a different address",
            # TLS that never got going (the first three are lftp's exact words,
            # captured against pyftpdlib)
            "pget: /big file.bin: Login failed: ftp:ssl-force is set and server does not "
            "support or allow SSL": "The server doesn't offer FTPS",
            "pget: /big file.bin: Fatal error: gnutls_handshake: An unexpected TLS packet was "
            "received.": "Couldn't set up a secure connection",
            "pget: /big file.bin: Login failed: 550 SSL/TLS required on the control channel.":
                "The server only accepts secure connections",
            "pget: Login failed: 530 Non-anonymous sessions must use encryption.":
                "The server only accepts secure connections",
            "pget: Login failed: 421 Sorry, cleartext sessions are not accepted on this server.":
                "The server only accepts secure connections",
            "pget: Fatal error: ftp:ssl-force is set and server does not support or allow SSL":
                "The server doesn't offer FTPS",
            "pget: Fatal error: gnutls_handshake: An unexpected TLS packet was received.":
                "Couldn't set up a secure connection",
            # Files and folders
            "pget: /pub/Show.mkv: Access failed: 550 No such file or directory.":
                "It's no longer on the server",
            "mirror: Access failed: 550 /pub/Show: No such file or directory":
                "It's no longer on the server",
            "pget: /pub/Show.mkv: Access failed: 550 Permission denied.":
                "Your account can't download this",
            # lftp's exact words (captured against pyftpdlib)
            "pget: /big file.bin: Login failed: 530 Authentication failed.":
                "The server didn't accept the login",
            "pget: Access failed: 550 No such file or directory. (/nope.bin)":
                "It's no longer on the server",
            "mirror: Access failed: 550 No such file or directory. (/nope)":
                "It's no longer on the server",
            "pget: /big file.bin: Fatal error: max-retries exceeded (421 Too many connections "
            "from the same IP address.)": "The server has too many connections open",
            "pget: /a: Fatal error: max-retries exceeded (Connection refused)":
                "The server didn't accept the connection",
            # Network
            "pget: Fatal error: max-retries exceeded (Connection refused)":
                "The server didn't accept the connection",
            "Data socket error (Operation not permitted) - reconnecting":
                "The server's file connections were blocked",
            "pget: Fatal error: 425 Can't open data connection.":
                "The server's file connections were blocked",
        }
        for line, want in cases.items():
            with self.subTest(line=line):
                self.assertEqual(self.headline(job_error(line)), want)

    def test_tls_noise_does_not_hide_the_real_reason(self):
        raw = job_error("gnutls_record_recv: The TLS connection was non-properly terminated.",
                        "pget: /pub/Show.mkv: Access failed: 550 No such file or directory.")
        self.assertEqual(self.headline(raw), "It's no longer on the server")

    def test_script_lines_in_the_tail_are_not_mistaken_for_errors(self):
        # Only the open/pget/quit lines: nothing went wrong that lftp said.
        raw = "lftp exited with status 1. " + " | ".join([
            'open -u "user,<password redacted>" -p 990 ftps://ftp.example.com', PGET, QUIT])
        self.assertEqual(self.headline(raw), "The download stopped unexpectedly")

    def test_new_refusals_from_build_script(self):
        self.assertEqual(self.headline("The connection type in Settings isn't valid."),
                         "The server details aren't valid")
        self.assertEqual(self.headline("The saved certificate for this server can't be used."),
                         "The server's saved certificate can't be used")

    def test_every_ftp_answer_has_advice(self):
        for line in ("pget: Login failed: 530 Login incorrect.",
                     "Certificate verification: Not trusted", "421 Too many connections"):
            with self.subTest(line=line):
                headline, advice = messages.friendly_error(job_error(line), "/home/user/Downloads")
                self.assertTrue(headline and advice.endswith("."))


class SftpWordingUnchangedTest(unittest.TestCase):
    """The rules SFTP failures go through give the same answers as before."""

    def setUp(self):
        self.enterContext(mock.patch("ftptus.places._is_mounted", return_value=True))

    def test_sftp_failures(self):
        cases = {
            "lftp exited with status 1. Login failed: Permission denied":
                "The server didn't accept the login",
            "lftp exited with status 1. Permission denied (publickey,password).":
                "The server didn't accept the login",
            "lftp exited with status 1. pget: /a/b.mkv: Access failed: No such file (/a/b.mkv)":
                "It's no longer on the server",
            "lftp exited with status 1. ssh: connect to host h port 22: Connection refused":
                "The server didn't accept the connection",
            "lftp exited with status 1. Fatal error: max-retries exceeded":
                "The download stopped unexpectedly",
            "lftp exited with status 1. No space left on device": "Not enough free space",
            "Cannot create /home/user/Downloads/x: Permission denied":
                "Couldn't save to that folder",
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(messages.friendly_error(raw, "/home/user/Downloads")[0], want)


class FtpConnectErrorTest(unittest.TestCase):
    def headline(self, kind: str, raw: str) -> str:
        return messages.friendly_connect_error(kind, raw)[0]

    def test_existing_kinds_keep_their_wording(self):
        self.assertEqual(messages.friendly_connect_error("auth", "x"),
                         ("Couldn't sign in to the server",
                          "Enter your password again, or check your sign-in details in Settings."))
        self.assertEqual(self.headline("hostkey", "x"), "The server's identity couldn't be confirmed")
        # A refused port is the port or the server program, not the internet.
        self.assertEqual(self.headline("other", "[Errno 111] Connection refused"),
                         "The server didn't accept the connection")
        self.assertEqual(self.headline("other", "timed out"), "Couldn't reach the server")
        self.assertEqual(self.headline("other", "could not open the home folder"),
                         "Couldn't open the server's home folder")
        self.assertEqual(self.headline("other", "SFTP subsystem request failed"),
                         "The server didn't respond properly")
        self.assertEqual(self.headline("other", "weird"), "Couldn't connect to the server")

    def test_a_start_folder_problem_says_so(self):
        for raw in ("Couldn't open the start folder /srv/media: No such file or directory",
                    "550 The start folder isn't there"):
            with self.subTest(raw=raw):
                self.assertEqual(messages.friendly_connect_error("other", raw),
                                 ("Couldn't open the start folder",
                                  "Open Settings and choose the folder to start in."))
        # The browser's home-folder message mentions the start folder as advice.
        self.assertEqual(self.headline("other", "The home folder on the server has a name this "
                                                "app can't use: '/x'. Choose a start folder in "
                                                "Settings."),
                         "Couldn't open the server's home folder")

    def test_cert_kind(self):
        cases = {
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed "
            "certificate (_ssl.c:1032)": "The server's identity couldn't be confirmed",
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: certificate has "
            "expired (_ssl.c:1032)": "The server's certificate has expired",
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: Hostname mismatch, "
            "certificate is not valid for 'ftp.example.com'. (_ssl.c:1032)":
                "The server's certificate is for a different address",
            "": "The server's identity couldn't be confirmed",
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(self.headline("cert", raw), want)

    def test_ftp_replies_and_ssl_errors_as_other(self):
        cases = {
            "530 Login incorrect.": "Couldn't sign in to the server",
            "530 Authentication failed.": "Couldn't sign in to the server",
            "421 Too many connections from the same IP address.":
                "The server has too many connections open",
            "530 Sorry, the maximum number of clients (5) from your host are already connected.":
                "The server has too many connections open",
            "421 Service not available, closing control connection.": "The server is busy",
            "550 SSL/TLS required on the control channel.":
                "The server only accepts secure connections",
            "530 Non-anonymous sessions must use encryption.":
                "The server only accepts secure connections",
            "500 AUTH not understood.": "The server doesn't offer FTPS",
            "534 Request denied for policy reasons.": "The server doesn't offer FTPS",
            "[SSL: WRONG_VERSION_NUMBER] wrong version number (_ssl.c:1032)":
                "Couldn't set up a secure connection",
            "EOF occurred in violation of protocol (_ssl.c:1032)":
                "Couldn't set up a secure connection",
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local "
            "issuer certificate (_ssl.c:1032)": "The server's identity couldn't be confirmed",
            "timed out": "Couldn't reach the server",
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(self.headline("other", raw), want)


class FtpListingErrorTest(unittest.TestCase):
    def test_existing_wording_is_kept(self):
        self.assertEqual(messages.friendly_listing_error("No such file"),
                         "This folder isn't on the server any more. It may have been moved or deleted.")
        self.assertEqual(messages.friendly_listing_error("Permission denied"),
                         "Your account on the server isn't allowed to open this folder.")
        self.assertEqual(messages.friendly_listing_error("Not connected"),
                         "You're not connected to the server right now.")
        self.assertEqual(messages.friendly_listing_error("Connection reset by peer"),
                         "The connection to the server dropped. Check your internet, then try again.")

    def test_ftplib_replies(self):
        cases = {
            "550 /pub/x: No such file or directory.":
                "This folder isn't on the server any more. It may have been moved or deleted.",
            "550 Permission denied.":
                "Your account on the server isn't allowed to open this folder.",
            "550 Access is denied.":
                "Your account on the server isn't allowed to open this folder.",
            "550 /pub/a.txt: Not a directory.": "This isn't a folder on the server.",
            "550 Failed to change directory.":
                "The server wouldn't open this folder. It may have been moved, or your account "
                "may not be allowed in.",
            "421 Too many connections from the same IP address.":
                "The server has too many connections open. Wait a moment, then try again.",
            "421 Timeout.": "The server closed the connection. Wait a moment, then try again.",
            "425 Can't open data connection.":
                "The server couldn't send this folder's list. A firewall may be blocking FTP's "
                "data connections.",
            "[Errno 1] Operation not permitted":
                "The server couldn't send this folder's list. A firewall may be blocking FTP's "
                "data connections.",
            "522 SSL connection failed: session reuse required":
                "The server refused the secure connection for this folder's list. Try again; "
                "if it keeps happening, ask your provider.",
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate":
                "The server's certificate wasn't accepted. Connect again from Settings to review it.",
            "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol":
                "The secure connection to the server dropped. Wait a moment, then try again.",
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(messages.friendly_listing_error(raw), want)


if __name__ == "__main__":
    unittest.main()
