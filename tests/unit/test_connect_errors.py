"""A mistyped server address or port is not an internet problem.

The words the real libraries use reach their own advice: an address that
doesn't exist ("Couldn't find sftp.example.com" / check the address) and a
port nobody listens on ("… didn't accept the connection on port 2222" /
check the port), while timeouts and a computer that is offline still say
"Couldn't reach the server" / check the internet connection.

The backends run for real (SftpBackend with asyncssh, FtpBackend with
ftplib, hostkey.scan with ssh-keyscan) against a port on 127.0.0.1 that
nothing listens on.  An address that doesn't exist is played by making
getaddrinfo fail the way glibc does (its own error text, from gai_strerror),
so nothing is ever looked up on the network.  HOME is a temporary folder and
SSH_AUTH_SOCK is removed for the whole test.
"""
from __future__ import annotations

import ctypes
import os
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication

from ftptus import hostkey
from ftptus.config import Settings
from ftptus.messages import friendly_connect_error

APP = QCoreApplication.instance() or QCoreApplication([])

UNKNOWN = "Check the server address in Settings."
REFUSED = "Check the port in Settings, or whether the server is running."
OFFLINE = "Check your internet connection, then try again."


def gai_text(code: int) -> str:
    """What getaddrinfo itself says for `code` (glibc's gai_strerror)."""
    try:
        libc = ctypes.CDLL(None)
        libc.gai_strerror.restype = ctypes.c_char_p
        return libc.gai_strerror(code).decode()
    except (OSError, AttributeError):
        return {socket.EAI_NONAME: "Name or service not known",
                socket.EAI_AGAIN: "Temporary failure in name resolution"}[code]


def no_such_address(*_args, **_kwargs):
    raise socket.gaierror(socket.EAI_NONAME, gai_text(socket.EAI_NONAME))


def closed_port() -> int:
    """A port on 127.0.0.1 that nothing listens on (bound, then released)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(events: list, timeout: float = 20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if events:
            return events[0]
        time.sleep(0.01)
    raise AssertionError("timed out waiting for the backend to answer")


class AdviceTest(unittest.TestCase):
    """The words alone (as the backends and the host key check put them)."""

    def advice(self, raw: str, **where) -> tuple[str, str]:
        return friendly_connect_error("other", raw, **where)

    def test_an_address_that_does_not_exist(self):
        nonames = (
            # SftpBackend (asyncssh) and FtpBackend (ftplib), as they send it now
            "Couldn't connect to sftp.example.com on port 22: gaierror: [Errno -2] "
            "Name or service not known",
            # ssh-keyscan's own words, through hostkey.scan
            "no host keys returned for sftp.example.com:22. getaddrinfo sftp.example.com: "
            "Name or service not known",
            # macOS
            "Couldn't connect to sftp.example.com on port 22: gaierror: [Errno 8] "
            "nodename nor servname provided, or not known",
            "Couldn't connect to sftp.example.com on port 22: gaierror: [Errno -5] "
            "No address associated with hostname",
        )
        for raw in nonames:
            with self.subTest(raw=raw):
                self.assertEqual(self.advice(raw), ("Couldn't find sftp.example.com", UNKNOWN))

    def test_a_port_that_refuses(self):
        refusals = (
            "Couldn't connect to sftp.example.com on port 2222: ConnectionRefusedError: "
            "[Errno 111] Connect call failed ('192.0.2.7', 2222)",
            # asyncio tried IPv6 and IPv4: no "refused" in it, only the number
            "Couldn't connect to sftp.example.com on port 2222: OSError: Multiple exceptions: "
            "[Errno 111] Connect call failed ('::1', 2222, 0, 0), [Errno 111] Connect call "
            "failed ('127.0.0.1', 2222)",
            "Couldn't connect to sftp.example.com on port 2222: ConnectionRefusedError: "
            "[Errno 111] Connection refused",
            "no host keys returned for sftp.example.com:2222. Couldn't connect to "
            "sftp.example.com on port 2222: ConnectionRefusedError: [Errno 111] Connection refused",
            # macOS numbers it 61
            "Couldn't connect to sftp.example.com on port 2222: ConnectionRefusedError: "
            "[Errno 61] Connect call failed ('192.0.2.7', 2222)",
        )
        for raw in refusals:
            with self.subTest(raw=raw):
                self.assertEqual(self.advice(raw), (
                    "sftp.example.com didn't accept the connection on port 2222", REFUSED))

    def test_the_address_from_settings_wins(self):
        self.assertEqual(self.advice("[Errno 111] Connection refused",
                                     host="ftp.example.com", port=2121),
                         ("ftp.example.com didn't accept the connection on port 2121", REFUSED))
        self.assertEqual(self.advice("gaierror: [Errno -2] Name or service not known",
                                     host="ftp.example.com"),
                         ("Couldn't find ftp.example.com", UNKNOWN))

    def test_without_an_address_it_is_the_server(self):
        self.assertEqual(self.advice("[Errno 111] Connection refused"),
                         ("The server didn't accept the connection", REFUSED))
        self.assertEqual(self.advice("[Errno -2] Name or service not known"),
                         ("Couldn't find the server", UNKNOWN))

    def test_offline_and_slow_still_mean_the_internet(self):
        for raw in ("Couldn't connect to sftp.example.com on port 22: gaierror: [Errno -3] "
                    "Temporary failure in name resolution",
                    "Couldn't connect to sftp.example.com on port 22: TimeoutError: ",
                    "timed out",
                    "Couldn't connect to sftp.example.com on port 22: OSError: [Errno 101] "
                    "Network is unreachable",
                    "no host keys returned for sftp.example.com:22. Host unreachable?",
                    "Connection reset by peer"):
            with self.subTest(raw=raw):
                self.assertEqual(self.advice(raw), ("Couldn't reach the server", OFFLINE))

    def test_hostile_host_names_are_shown_plainly(self):
        headline, _ = self.advice("[Errno -2] Name or service not known",
                                  host="evil\x1b[2J‮" + "a" * 200 + ".example.com")
        self.assertNotIn("\x1b", headline)
        self.assertLess(len(headline), 120)


class SftpBackendTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / ".ssh").mkdir(mode=0o700)
        env = mock.patch.dict(os.environ, {"HOME": str(home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("SSH_AUTH_SOCK", None)
        patcher = mock.patch.object(hostkey, "KNOWN_HOSTS", home / ".ssh" / "known_hosts")
        patcher.start()
        self.addCleanup(patcher.stop)
        from ftptus.sftp import SftpBackend
        self.backend = SftpBackend()
        self.addCleanup(self.backend.shutdown)
        self.events: list[tuple[str, str]] = []
        self.backend.connect_failed.connect(lambda kind, msg: self.events.append((kind, msg)))

    def connect(self, host: str, port: int) -> tuple[str, str]:
        self.backend.connect(Settings(protocol="sftp", host=host, port=port, user="user"),
                             "a password")
        return wait_for(self.events)

    def test_a_port_nobody_listens_on(self):
        port = closed_port()
        kind, message = self.connect("127.0.0.1", port)
        self.assertEqual(kind, "other")
        self.assertEqual(friendly_connect_error(kind, message),
                         (f"127.0.0.1 didn't accept the connection on port {port}", REFUSED))
        self.assertFalse(self.backend.offered_keys)

    def test_localhost_tries_both_addresses_and_still_says_refused(self):
        port = closed_port()
        kind, message = self.connect("localhost", port)
        self.assertEqual(friendly_connect_error(kind, message)[1], REFUSED, message)

    def test_an_address_that_does_not_exist(self):
        with mock.patch("socket.getaddrinfo", no_such_address):
            kind, message = self.connect("sftp.example.com", 22)
        self.assertEqual(friendly_connect_error(kind, message),
                         ("Couldn't find sftp.example.com", UNKNOWN))


class FtpBackendTest(unittest.TestCase):
    def setUp(self):
        from ftptus.ftp import FtpBackend
        self.backend = FtpBackend()
        self.addCleanup(self.backend.shutdown)
        self.events: list[tuple[str, str]] = []
        self.backend.connect_failed.connect(lambda kind, msg: self.events.append((kind, msg)))

    def connect(self, host: str, port: int, protocol: str = "ftp") -> tuple[str, str]:
        self.backend.connect(Settings(protocol=protocol, host=host, port=port, user="user"),
                             "a password")
        return wait_for(self.events)

    def test_a_port_nobody_listens_on(self):
        for protocol in ("ftp", "ftps", "ftps-implicit"):
            with self.subTest(protocol=protocol):
                del self.events[:]
                port = closed_port()
                kind, message = self.connect("127.0.0.1", port, protocol)
                self.assertEqual(friendly_connect_error(kind, message),
                                 (f"127.0.0.1 didn't accept the connection on port {port}",
                                  REFUSED))
        self.assertFalse(self.backend.offered_keys)

    def test_an_address_that_does_not_exist(self):
        with mock.patch("socket.getaddrinfo", no_such_address):
            kind, message = self.connect("ftp.example.com", 21)
        self.assertEqual(friendly_connect_error(kind, message),
                         ("Couldn't find ftp.example.com", UNKNOWN))


@unittest.skipUnless(hostkey.SSH_KEYSCAN, "ssh-keyscan isn't installed")
class HostKeyScanTest(unittest.TestCase):
    """A server not seen before: its key is fetched first (ssh-keyscan), and
    that is where a wrong port shows up."""

    def test_a_port_nobody_listens_on(self):
        port = closed_port()
        with self.assertRaises(RuntimeError) as caught:
            hostkey.scan("127.0.0.1", port, timeout=5)
        self.assertEqual(friendly_connect_error("other", str(caught.exception)),
                         (f"127.0.0.1 didn't accept the connection on port {port}", REFUSED))

    def test_macos_ssh_keyscan_saying_broken_pipe_on_a_refused_port(self):
        port = closed_port()
        said = mock.Mock(returncode=1, stdout=b"",
                         stderr=b"write (127.0.0.1): Broken pipe\n" * 3)
        with mock.patch("subprocess.run", return_value=said):
            with self.assertRaises(RuntimeError) as caught:
                hostkey.scan("127.0.0.1", port, timeout=5)
        self.assertEqual(friendly_connect_error("other", str(caught.exception)),
                         (f"127.0.0.1 didn't accept the connection on port {port}", REFUSED))

    def test_ssh_keyscan_naming_an_unknown_address(self):
        said = mock.Mock(returncode=1, stdout=b"",
                         stderr=b"getaddrinfo sftp.example.com: Name or service not known\n")
        with mock.patch("subprocess.run", return_value=said):
            with self.assertRaises(RuntimeError) as caught:
                hostkey.scan("sftp.example.com", 22)
        self.assertEqual(friendly_connect_error("other", str(caught.exception)),
                         ("Couldn't find sftp.example.com", UNKNOWN))

    def test_ssh_keyscan_that_waited_all_along_is_not_asked_again(self):
        said = mock.Mock(returncode=1, stdout=b"", stderr=b"")
        clock = iter([100.0, 125.0])                  # it took the whole timeout
        with mock.patch("subprocess.run", return_value=said), \
                mock.patch.object(hostkey, "time", mock.Mock(monotonic=lambda: next(clock))), \
                mock.patch("socket.create_connection",
                           side_effect=AssertionError("probed again")):
            with self.assertRaises(RuntimeError) as caught:
                hostkey.scan("sftp.example.com", 22, timeout=20)
        self.assertEqual(friendly_connect_error("other", str(caught.exception)),
                         ("Couldn't reach the server", OFFLINE))

    def test_a_server_that_answers_but_not_with_keys(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            said = mock.Mock(returncode=1, stdout=b"", stderr=b"")
            with mock.patch("subprocess.run", return_value=said):
                with self.assertRaises(RuntimeError) as caught:
                    hostkey.scan("127.0.0.1", port)
        self.assertIn("Host unreachable?", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
