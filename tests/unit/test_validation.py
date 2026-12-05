"""Names, user names and paths that may reach a filename, an lftp script or the screen."""
from __future__ import annotations

import unittest

from ftptus.validation import (
    has_direction_override, is_anonymous, is_safe_remote_name, is_safe_remote_path, is_valid_host,
    is_valid_user,
)


class UserNameTest(unittest.TestCase):
    def test_unix_and_ftp_style_names(self):
        for user in ("alice", "a.b_c-d", "_svc", "jane@example.com", "user+ftp", "u" * 128):
            self.assertTrue(is_valid_user(user), user)

    def test_refused(self):
        for user in ("", "-oProxyCommand=x", "@x", "a b", "a,b", "a\nb", "a\tb", "ä", "u" * 129,
                     'a"b', "a/b"):
            self.assertFalse(is_valid_user(user), repr(user))


class GuestSignInTest(unittest.TestCase):
    def test_the_guest_names(self):
        for user in ("anonymous", "Anonymous", "ftp", "FTP"):
            self.assertTrue(is_anonymous(user), user)
            self.assertTrue(is_valid_user(user), user)

    def test_other_names_are_not_guests(self):
        for user in ("", None, "alice", "anonymous2", "ftpuser", " anonymous"):
            self.assertFalse(is_anonymous(user), repr(user))


class DirectionOverrideTest(unittest.TestCase):
    def test_disguised_names_are_unsafe(self):
        for ch in ("‪", "‫", "‬", "‭", "‮",
                   "⁦", "⁧", "⁨", "⁩"):
            name = f"invoice{ch}gpj.exe"
            self.assertTrue(has_direction_override(name))
            self.assertFalse(is_safe_remote_name(name), repr(name))
            self.assertFalse(is_safe_remote_path(f"/pub/{name}"), repr(name))

    def test_right_to_left_scripts_are_fine(self):
        for name in ("שלום.txt", "مرحبا.mkv", "日本語.srt", "Ünïcödé — ok.flac"):
            self.assertTrue(is_safe_remote_name(name), name)


if __name__ == "__main__":
    unittest.main()


class HostTest(unittest.TestCase):
    def test_names_and_addresses(self):
        for host in ("sftp.example.com", "box", "192.168.1.10", "::1", "[::1]",
                     "fe80::1%eth0", "[fe80::1%wlan0]", "2001:db8::7", "server.example.com."):
            self.assertTrue(is_valid_host(host), host)

    def test_refused(self):
        for host in ("", "-oProxyCommand=x", "a b", "host;rm", "a..b", "[192.168.1.1]",
                     "sftp.example.com:22", "[::1", "x" * 254):
            self.assertFalse(is_valid_host(host), host)

    def test_an_ipv6_zone_cannot_carry_commands(self):
        # ipaddress accepts nearly anything after "%"; the host goes into
        # lftp's "open" command, where ";" ends a command and "!" runs a shell.
        for host in ("fe80::1%x;!touch PWNED;", "::1%a\nquit", "[fe80::1%x;!cmd]",
                     "fe80::1%x;!a=touch$'\\x20'PWNED;${=a};#", "fe80::1%", "fe80::1%" + "e" * 16,
                     "fe80::1%eth0/x", "fe80::1%eth0 x"):
            self.assertFalse(is_valid_host(host), repr(host))
