"""Host keys, sign-in and shutdown against hostile servers (review of 1.2.0-rc.1).

Loopback only: asyncssh servers on 127.0.0.1, the real ssh, ssh-keyscan and
ssh-keygen with a known_hosts of the test's own (ssh gets -F /dev/null, so
nothing in ~/.ssh is read), and sockets that never answer.
"""
from __future__ import annotations

import asyncio
import base64
import os
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    import asyncssh
    import asyncssh.connection
except ImportError:
    asyncssh = None

from PySide6.QtCore import QCoreApplication, Qt

from ftptus import ftp, hostkey, lftp, sftp
from ftptus.config import Settings
from ftptus.validation import is_valid_host, is_valid_user

HOST = "127.0.0.1"
PASSWORD = "not-a-real-password"
SSH = shutil.which("ssh")
live = unittest.skipUnless(asyncssh and SSH and hostkey.SSH_KEYSCAN and hostkey.SSH_KEYGEN,
                           "needs asyncssh and the OpenSSH client")


def new_key(kind="ssh-ed25519"):
    return asyncssh.generate_private_key(kind)


def public(key) -> str:
    return " ".join(key.export_public_key().decode().split()[:2])


class SshServer:
    """Host keys and a password, on 127.0.0.1, in its own thread."""

    def __init__(self, keys, banner: bytes | None = None, port: int = 0, **options) -> None:
        self.passwords: list[str] = []
        self.agent_requests = 0
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self._banner = banner
        self._keys, self._options = keys, options
        self.acceptor = self._call(self._listen(port))
        self.port = self.acceptor.sockets[0].getsockname()[1]

    def _call(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(20)

    async def _listen(self, port):
        outer = self

        class Server(asyncssh.SSHServer):

            def begin_auth(self, _user):
                return True

            def password_auth_supported(self):
                return True

            def validate_password(self, _user, password):
                outer.passwords.append(password)
                return True

        options = dict(server_host_keys=self._keys, server_factory=Server,
                       sftp_factory=True, **self._options)
        if self._banner is None:
            return await asyncssh.listen(HOST, port, **options)
        banner = self._banner

        class Connection(asyncssh.connection.SSHServerConnection):
            def _send_version(self):
                self._server_version = banner
                self._extra.update(server_version="x")
                self._send(banner + b"\r\n")
        self._patch = mock.patch("asyncssh.connection.SSHServerConnection", Connection)
        self._patch.start()
        return await asyncssh.listen(HOST, port, **options)

    def stop(self) -> None:
        if self._banner is not None:
            self._patch.stop()

        async def close():
            self.acceptor.close()
            others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for task in others:
                task.cancel()
            await asyncio.gather(*others, return_exceptions=True)
        self._call(close())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(os.path.realpath(tmp.name))
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("SSH_AUTH_SOCK", None)
        self.known = self.home / ".ssh" / "known_hosts"
        patcher = mock.patch.object(hostkey, "KNOWN_HOSTS", self.known)
        patcher.start()
        self.addCleanup(patcher.stop)

    def server(self, *keys, **options) -> SshServer:
        server = SshServer(list(keys), **options)
        self.addCleanup(server.stop)
        return server

    def trust(self, *lines: str) -> None:
        self.known.parent.mkdir(exist_ok=True)
        self.known.write_text("".join(f"{ln}\n" for ln in lines))

    def browse(self, host: str, port: int) -> tuple:
        """The app's browsing connection: its first answer."""
        backend, answers = sftp.SftpBackend(), []
        done = threading.Event()

        def answer(*what):
            answers.append(what)
            done.set()
        backend.connected.connect(lambda *_: answer("connected"), Qt.DirectConnection)
        backend.connect_failed.connect(answer, Qt.DirectConnection)
        backend.connect(Settings(host=host, user="jane", port=port, auth_mode="password"),
                        PASSWORD)
        done.wait(20)
        backend.shutdown()
        return answers[0]

    def ssh_accepts(self, host: str, port: int) -> bool:
        """Does the ssh that lftp runs get past the host key?"""
        command = lftp.SSH_COMMAND.replace("~/.ssh/known_hosts", str(self.known)).split()
        said = subprocess.run(
            [SSH, *command[1:], "-F", "/dev/null", "-o", "BatchMode=yes", "-o",
             "PreferredAuthentications=none", "-p", str(port), f"jane@{host}", "true"],
            capture_output=True, timeout=30, check=False).stderr
        self.assertRegex(said, rb"Permission denied|verification failed|incorrect signature")
        return b"Permission denied" in said


# ---- first use ---------------------------------------------------------------------
@live
class FirstUseTest(Case):
    def test_a_banner_can_not_plant_a_key(self):
        evil = new_key()
        for separator in ("\x0b", "\x0c", "\x1c", "\x85", "\u2028", "\r"):
            with self.subTest(separator=separator):
                key = new_key()
                server = SshServer([key], f"SSH-2.0-x{separator}* {public(evil)}".encode())
                try:
                    line, shown = hostkey.scan(HOST, server.port, timeout=5)
                finally:
                    server.stop()
                self.assertEqual(line, f"[{HOST}]:{server.port} {public(key)}\n")
                self.assertEqual(shown, f"{key.get_fingerprint()} (ED25519)")

    def test_a_banner_that_is_not_utf8(self):
        key = new_key()
        server = self.server(key, banner=b"SSH-2.0-caf\xe9")
        self.assertIn(public(key), hostkey.scan(HOST, server.port, timeout=5)[0])

    def test_only_the_key_shown_is_saved_and_someone_elses_is_refused(self):
        # Someone in between sends the real ED25519 key, which they can't
        # use, along with an ECDSA key of their own.
        real, theirs = new_key(), new_key("ecdsa-sha2-nistp256")
        pretend = asyncssh.load_keypairs([new_key()])[0]
        pretend.public_data = real.public_data
        server = self.server(pretend, theirs)
        line, shown = hostkey.scan(HOST, server.port, timeout=5)
        self.assertIn(real.get_fingerprint(), shown)
        hostkey.accept(line)
        self.assertEqual(self.known.read_text(), f"[{HOST}]:{server.port} {public(real)}\n")
        self.assertNotEqual(self.browse(HOST, server.port)[0], "connected")
        self.assertFalse(self.ssh_accepts(HOST, server.port))
        self.assertEqual(server.passwords, [])

    def test_both_clients_connect_with_the_one_saved_key(self):
        kinds = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ssh-rsa")
        keys = [new_key(kind) for kind in (kinds[0], kinds[1], kinds[3])]
        server = self.server(*keys)
        hostkey.accept(hostkey.scan(HOST, server.port, timeout=5)[0])
        self.assertTrue(hostkey.is_known(HOST, server.port))
        self.assertEqual(self.browse(HOST, server.port), ("connected",))
        self.assertTrue(self.ssh_accepts(HOST, server.port))
        for key in keys[1:]:            # saved by an earlier version, or by ssh
            with self.subTest(saved=public(key).split()[0]):
                self.trust(f"[{HOST}]:{server.port} {public(key)}")
                self.assertEqual(self.browse(HOST, server.port), ("connected",))
                self.assertTrue(self.ssh_accepts(HOST, server.port))
        for kind in kinds[1:]:          # the only key a server has
            with self.subTest(only=kind):
                other = self.server(new_key(kind))
                hostkey.accept(hostkey.scan(HOST, other.port, timeout=5)[0])
                self.assertEqual(self.browse(HOST, other.port), ("connected",))
                self.assertTrue(self.ssh_accepts(HOST, other.port))


class ScanOutputTest(Case):
    """scan() and accept() with whatever bytes."""
    BLOB = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + b"k" * 32
    KEY = "ssh-ed25519 " + base64.b64encode(BLOB).decode()

    def scan(self, output: bytes, host="sftp.example.com", port=22, stderr=b"x"):
        said = subprocess.CompletedProcess([], 0, output, stderr)
        with mock.patch.object(hostkey, "SSH_KEYSCAN", "/fake/ssh-keyscan"), \
                mock.patch.object(hostkey.subprocess, "run", return_value=said):
            return hostkey.scan(host, port)

    def bad_lines(self, host: str) -> list[bytes]:
        encoded = self.KEY.split()[1]
        return [ln.encode("latin-1") for ln in (
            f"* {self.KEY}", f"@cert-authority {host} {self.KEY}", f"{host},* {self.KEY}",
            f"{host} {self.KEY} comment", f"{host}  {self.KEY}", f"\t{host} {self.KEY}",
            f"{host} ssh-rsa {encoded}", f"{host} ssh-dss {encoded}",
            f"{host} ssh-ed25519 {encoded[:-4]}", f"{host} ssh-ed25519 {encoded}AAAA",
            f"{host} ssh-ed25519 !!!", f"{host} ssh-ed25519 ", f"{host} ssh-ed25519",
            f"{host} {self.KEY}\x0b* {self.KEY}", f"{host} {self.KEY}\r", f"|1|a|b {self.KEY}",
            f"!{host} {self.KEY}", f"caf\xe9 {self.KEY}")]

    def test_scan_takes_only_this_host_and_a_whole_key(self):
        host = "sftp.example.com"
        for bad in [*self.bad_lines(host), f"other.example {self.KEY}".encode(),
                    f"[{host}]:2222 {self.KEY}".encode()]:
            with self.subTest(line=bad):
                with self.assertRaises(RuntimeError):
                    self.scan(bad + b"\n")
                good = f"{host} {self.KEY}\n"
                self.assertEqual(self.scan(bad + b"\n" + good.encode())[0], good)

    def test_scan_raises_only_runtime_error(self):
        for output, stderr in ((b"\xff\xfe", b"\xff"), (b"\0", b"\0"), (b"", b"caf\xe9")):
            with self.assertRaises(RuntimeError):
                self.scan(output, stderr=stderr)
        with mock.patch.object(hostkey, "SSH_KEYSCAN", "/fake/none"), \
                self.assertRaises(RuntimeError):
            hostkey.scan("sftp.example.com", 22)
        with self.assertRaises(RuntimeError):       # a name Python can't look up
            self.scan(b"", host="sftp..", stderr=b"")

    def test_accept_refuses_anything_else_and_saves_nothing(self):
        good = f"sftp.example.com {self.KEY}"
        for bad in [*(ln.decode("latin-1") for ln in self.bad_lines("sftp.example.com")),
                    "", "\n", f"[*]:22 {self.KEY}", f"[sftp.example.com]:0 {self.KEY}"]:
            with self.subTest(line=bad), self.assertRaises(OSError):
                hostkey.accept(f"{good}\n{bad}\n" if bad.strip() else bad)
        self.assertFalse(self.known.exists())

    def test_accept_leaves_the_file_as_it_is(self):
        before = b"old.example ssh-ed25519 AAAA caf\xe9\r\n# \xff\nno newline at the end"
        self.known.parent.mkdir()
        self.known.write_bytes(before)
        self.known.chmod(0o644)
        line = f"[sftp.example.com]:2222 {self.KEY}\n"
        hostkey.accept(line)
        hostkey.accept(line)                        # already there: once is enough
        self.assertEqual(self.known.read_bytes(), before + b"\n" + line.encode())
        self.assertEqual(stat.S_IMODE(self.known.stat().st_mode), 0o644)

    def test_accept_makes_a_private_file(self):
        hostkey.accept(f"2001:db8::1 {self.KEY}\n")
        self.assertEqual(stat.S_IMODE(self.known.stat().st_mode), 0o600)

    @unittest.skipUnless(hostkey.SSH_KEYGEN, "needs ssh-keygen")
    def test_a_known_host_with_a_comment_that_is_not_utf8(self):
        self.known.parent.mkdir()
        self.known.write_bytes(f"old.example {self.KEY} caf".encode() + b"\xe9\n")
        self.assertTrue(hostkey.is_known("old.example"))
        self.assertEqual(hostkey.trusted_keys("OLD.example", None)[0], [self.KEY.encode()])


# ---- known_hosts means what it means to ssh ------------------------------------------
@live
class KnownHostsTest(Case):
    def hashed(self, host: str, key) -> str:
        path = self.home / "to-hash"
        path.write_text(f"{host} {public(key)}\n")
        subprocess.run([hostkey.SSH_KEYGEN, "-H", "-f", str(path)], check=True,
                       capture_output=True, timeout=15)
        return path.read_text().strip()

    def test_the_browser_accepts_what_the_transfers_ssh_accepts(self):
        mine, other = new_key(), new_key()
        server = self.server(mine)
        p, me, them = server.port, public(mine), public(other)
        name, address = f"[localhost]:{p}", f"[{HOST}]:{p}"
        cases = {       # known_hosts lines -> is `localhost` accepted?
            "the key": ([f"{name} {me}"], True),
            "another key": ([f"{name} {them}"], False),
            "nothing": ([f"other.example {me}"], False),
            "an address vouches for no name": ([f"{name} {them}", f"{address} {me}"], False),
            "an address alone": ([f"{address} {me}"], False),
            "an address without the port": ([f"{HOST} {me}"], False),
            "one of two keys": ([f"{name} {them}", f"{name} {me}"], True),
            "hashed": ([self.hashed(name, mine)], True),
            "hashed, another key": ([self.hashed(name, other)], False),
            "hashed address": ([self.hashed(name, other), self.hashed(address, mine)], False),
            "without the port": ([f"localhost {me}"], True),
            "without the port, hashed": ([self.hashed("localhost", mine)], True),
            "the port's key wins": ([f"{name} {them}", f"localhost {me}"], False),
            "another port": ([f"[localhost]:1 {me}"], False),
            "wildcard": ([f"[local*]:{p} {me}"], True),
            "any host": ([f"* {me}"], True),
            "negated": ([f"*,!{name},!localhost {me}"], False),
            "negated with the port only": ([f"*,!{name} {me}"], True),
            "negated without the port": ([f"local*,!localhost {me}"], False),
            "negated address": ([f"*,!{address} {me}"], True),
            "a network isn't a pattern": ([f"127.0.0.0/8 {me}"], False),
            "a list": ([f"other.example,{name} {me}"], True),
            "upper case": ([f"[LOCALHOST]:{p} {me}"], True),
            "revoked": ([f"@revoked {name} {me}", f"{name} {me}"], False),
            "revoked everywhere": ([f"{name} {me}", f"@revoked * {me}"], False),
            "revoked for the address": ([f"{name} {me}", f"@revoked {address} {me}"], True),
            "revoked, found without the port":
                ([f"@revoked {name} {me}", f"localhost {me}"], False),
            "another revoked": ([f"{name} {me}", f"@revoked * {them}"], True),
            "an authority isn't a key": ([f"@cert-authority {name} {me}"], False),
            "beside an authority": ([f"@cert-authority {name} {them}", f"{name} {me}"], True),
            "an unknown type beside it": ([f"{name} ssh-new AAAA", f"{name} {me}"], True),
            "a broken line": (["garbage", f"{name} {me} a comment"], True),
        }
        for what, (lines, expected) in cases.items():
            with self.subTest(what):
                self.trust(*lines)
                self.assertEqual(self.ssh_accepts("localhost", p), expected, "ssh")
                answer = self.browse("LocalHost", p)
                self.assertEqual(answer[0], "connected" if expected else "hostkey", answer)
        self.trust(f"{address} {me}")
        self.assertEqual(self.browse(HOST, p), ("connected",))

    def test_certificate_authorities(self):
        authority, other, mine = new_key(), new_key(), new_key()
        certificate = authority.generate_host_certificate(mine, "host", principals=["localhost"])
        server = self.server((mine, certificate))
        p, trusted, them = server.port, public(authority), public(other)
        name = f"[localhost]:{p}"
        cases = {
            "the authority": ([f"@cert-authority {name} {trusted}"], True),
            "by wildcard": ([f"@cert-authority * {trusted}"], True),
            "without the port": ([f"@cert-authority localhost {trusted}"], True),
            "another authority": ([f"@cert-authority {name} {them}"], False),
            "not marked": ([f"{name} {trusted}"], False),
            "for the address": ([f"@cert-authority [{HOST}]:{p} {trusted}"], False),
            "revoked": ([f"@cert-authority * {trusted}", f"@revoked * {trusted}"], False),
        }
        for what, (lines, expected) in cases.items():
            with self.subTest(what):
                self.trust(*lines)
                self.assertEqual(self.ssh_accepts("localhost", p), expected, "ssh")
                answer = self.browse("localhost", p)
                self.assertEqual(answer[0] == "connected", expected, answer)

    def test_port_22_has_no_port_in_its_name(self):
        key = public(new_key())
        self.trust(f"sftp.example.com {key}", f"[sftp.example.com]:2222 {public(new_key())}")
        self.assertEqual(hostkey.trusted_keys("sftp.example.com", None), ([key.encode()], [], []))


# ---- ~/.ssh/config ------------------------------------------------------------------
@live
class SshConfigTest(Case):
    def test_the_agent_and_the_display_are_not_lent_but_the_rest_applies(self):
        key = new_key()
        server = self.server(key)
        self.trust(f"[{HOST}]:{server.port} {public(key)}")
        (self.home / ".ssh" / "config").write_text(
            f"Host files\n  HostName {HOST}\n"
            "Host *\n  ForwardAgent yes\n  ForwardX11 yes\n  ForwardX11Trusted yes\n")
        seen = {}
        real = asyncssh.connection.SSHClientConnectionOptions.prepare

        def prepare(options, *args, **kwargs):
            real(options, *args, **kwargs)
            seen.update(agent=options.agent_forward_path, x11=options.x11_forwarding)
        with mock.patch.dict(os.environ, {"SSH_AUTH_SOCK": str(self.home / "agent"),
                                          "DISPLAY": ":99"}), \
                mock.patch.object(asyncssh.connection.SSHClientConnectionOptions,
                                  "prepare", prepare):
            self.assertEqual(self.browse("files", server.port), ("connected",))
        self.assertFalse(seen["agent"])
        self.assertFalse(seen["x11"])


# ---- names ----------------------------------------------------------------------------
class NamesTest(unittest.TestCase):
    def test_a_line_break_at_the_end_is_not_a_name(self):
        self.assertTrue(is_valid_user("jane"))
        self.assertFalse(is_valid_user("jane\n"))
        self.assertFalse(is_valid_host("sftp.example.com\n"))

    def test_pasted_addresses_never_keep_a_piece_of_the_password(self):
        from ftptus.ui.onboarding import _split_address
        host = "sftp.example.com"
        for text, expected in {
            f"sftp://jane:s3cret@{host}:2222/data": (host, "jane", "2222", "/data"),
            f"sftp://jane:s3/cret@{host}/data": (host, "jane", "", "/data"),
            f"jane:s3#cret@{host}": (host, "jane", "", ""),
            f"jane:s3?cret@{host}:2222": (host, "jane", "2222", ""),
            f"jane:s3@cret@{host}": (host, "jane", "", ""),
            f"jane@example.com:s3cret@{host}": (host, "jane@example.com", "", ""),
            # Nothing secret in these, whatever the folder is called.
            f"sftp://jane@{host}/team@work": (host, "jane", "", "/team@work"),
            f"sftp://{host}/a:b@c": (host, "", "", "/a:b@c"),
            "[2001:db8::1]:2222/a@b": ("[2001:db8::1]", "", "2222", "/a@b"),
            "2001:db8::1/a@b": ("2001:db8::1", "", "", "/a@b"),
        }.items():
            with self.subTest(text):
                self.assertEqual(_split_address(text), expected)
        # More than one way to read it: no guess, an address that isn't valid.
        for text in (f"sftp://jane:12/34@{host}", f"jane:12#34@{host}", f"jane:/34@{host}",
                     f"jane:s3@cr/et@{host}", f"jane:s3/cr@et@{host}",
                     f"jane@example.com:s3/cret@{host}"):
            with self.subTest(text):
                address, *rest = _split_address(text)
                self.assertFalse(is_valid_host(address))
                self.assertEqual(rest, ["", "", ""])


# ---- listings that take for ever to read -----------------------------------------------
class SlowLinesTest(unittest.TestCase):
    def test_no_line_takes_long(self):
        fill = ftp._MAX_LINE - 80
        unix = "-rw-r--r-- "
        lines = [head + char * fill + tail
                 for head in ("", "03-03-26 ", "03-03-26 12:34", "03-03-26 12:34PM",
                              "03-03-26 12:34 1", "03-03-26 12:34 <DIR>", unix, unix + "1 ",
                              unix + "1 jan", unix + "1 jan 1", unix + "1 jan 1 12:34",
                              unix + "1 2026-01-01", "total ", "type=file;", "size=")
                 for char in (" ", "1", "1 ", " 1", "a", "\t", "1,", ";", "=", "-", "a ")
                 for tail in ("", "x", " x", "\u00b2")]
        lines = [ln[:ftp._MAX_LINE] for ln in lines]
        started = time.monotonic()
        for line in lines:
            ftp.parse_list_line(line)
            ftp.parse_mlsd_line(line)
            ftp._list_link_names("l" + line[1:])
        # Before: about half a second for each of the worst lines.
        self.assertLess(time.monotonic() - started, 0.02 * len(lines))

    def test_the_longest_run_of_spaces(self):
        line = "03-03-26 12:34" + " " * (ftp._MAX_LINE - 20) + "x"
        started = time.monotonic()
        for _ in range(100):
            self.assertIsNone(ftp.parse_list_line(line))
        self.assertLess(time.monotonic() - started, 10)       # before: about a minute

    def test_dos_lines_read_as_before(self):
        for line, name, kind, size in (
                ("03-03-26  12:34PM       <DIR>          My files", "My files", "d", 0),
                ("03-03-26  12:34 PM  1,234 a.txt", "a.txt", "f", 1234),
                ("03-03-2026  12:34  1234 PM.txt", "PM.txt", "f", 1234),
                ("2026-03-03 01:02am 7 x", "x", "f", 7)):
            with self.subTest(line):
                self.assertEqual(ftp.parse_list_line(line)[:3], (name, kind, size))
        self.assertIsNone(ftp.parse_list_line("03-03-26 12:34PM1 x"))
        self.assertIsNone(ftp.parse_mlsd_line("size=\u00b2; x"))
        self.assertIsNone(ftp.parse_mlsd_line(f"size={'9' * 5000}; x"))

    def test_the_reply_to_pasv(self):
        client = ftp._PlainFTP()
        client.af = socket.AF_INET
        client.sock = mock.Mock(getpeername=lambda: (HOST, 21))
        client.putcmd = lambda _cmd: None
        client.getresp = lambda: "227-" + "1" * 100_000
        started = time.monotonic()
        with self.assertRaises(ftp.ftplib.error_proto):
            client.makepasv()
        self.assertLess(time.monotonic() - started, 2)
        client.getresp = lambda: "227 Entering Passive Mode (10,0,0,9,4,1)"
        self.assertEqual(client.makepasv(), (HOST, 1025))


# ---- leaving a server -------------------------------------------------------------------
class LeavingTest(unittest.TestCase):
    SIGNALS = ("connected", "connect_failed", "disconnected", "listing_ready", "listing_failed",
               "size_ready", "size_failed", "status", "connection_lost", "file_op_done")

    def setUp(self):
        self.app = QCoreApplication.instance() or QCoreApplication([])

    def listen_in(self, backend) -> list:
        heard = []
        for name in self.SIGNALS:
            getattr(backend, name).connect(lambda *a, n=name: heard.append((n, *a)),
                                           Qt.DirectConnection)
        return heard

    def silent_port(self) -> int:
        """Accepts connections (or lets them queue) and never says a word."""
        listener = socket.create_server((HOST, 0))
        self.addCleanup(listener.close)
        return listener.getsockname()[1]

    def deaf_connect(self):
        """socket.create_connection to a server whose packets are dropped."""
        gave_up = threading.Event()
        self.addCleanup(gave_up.set)

        def connect(*_args, **_kwargs):
            gave_up.wait(30)
            raise TimeoutError("timed out")
        return gave_up, mock.patch.object(ftp.socket, "create_connection", connect)

    def test_shutdown_does_not_wait_for_a_server_that_does_not_answer(self):
        gave_up, patch = self.deaf_connect()
        with patch:
            backend = ftp.FtpBackend()
            heard = self.listen_in(backend)
            backend.connect(Settings(protocol="ftp", host="ftp.example.com", user="jane", port=21),
                            PASSWORD)
            time.sleep(0.2)
            started = time.monotonic()
            backend.shutdown()
            self.assertLess(time.monotonic() - started, 2)
            del heard[:]
            gave_up.set()
            backend._browse._thread.join(10)
        self.assertFalse(backend._browse.alive)
        self.assertEqual(heard, [])

    def test_a_connect_that_starts_as_shutdown_runs_signs_in_nowhere(self):
        backend = ftp.FtpBackend()
        backend.shutdown()
        session = ftp._Session("ftp", HOST, 21)
        backend._register(session)
        self.assertTrue(session.aborted)

    def test_shutdown_with_silent_servers(self):
        for make, protocol in ((ftp.FtpBackend, "ftp"), (ftp.FtpBackend, "ftps-implicit"),
                               (sftp.SftpBackend, "sftp")):
            if protocol == "sftp" and asyncssh is None:
                continue
            with self.subTest(protocol):
                backend = make()
                heard = self.listen_in(backend)
                backend.connect(Settings(protocol=protocol, host=HOST, user="jane",
                                         port=self.silent_port()), PASSWORD)
                time.sleep(0.5)
                started = time.monotonic()
                backend.shutdown()
                self.assertLess(time.monotonic() - started, 2)
                del heard[:]
                time.sleep(0.3)
                self.assertEqual(heard, [])

    @unittest.skipIf(asyncssh is None, "needs asyncssh")
    def test_sftp_shutdown_cuts_a_connection_that_will_not_close(self):
        backend = sftp.SftpBackend()

        class Stuck:
            aborted = False

            def close(self):
                pass

            def abort(self):
                self.aborted = True

            async def wait_closed(self):
                await asyncio.sleep(60)
        conn = backend._conn = Stuck()
        started = time.monotonic()
        backend.shutdown()
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertTrue(conn.aborted)
        self.assertFalse(backend._thread.is_alive())

    def test_nothing_is_said_after_shutdown(self):
        for make in (ftp.FtpBackend, sftp.SftpBackend):
            backend = make()
            heard = self.listen_in(backend)
            backend.shutdown()
            del heard[:]
            backend._emit(backend.connection_lost, "late")
            self.assertEqual(heard, [])

    def test_an_ftp_connection_dying_after_the_switch_is_not_news(self):
        for newer in (0, 1):
            backend = ftp.FtpBackend()
            self.addCleanup(backend.shutdown)
            heard = self.listen_in(backend)
            session = ftp._Session("ftp", HOST, 21)
            session.gen = backend._gen
            backend._session = session
            backend._gen += newer                   # as connect() and disconnect() do
            with self.subTest(newer=newer):
                backend._lost(session, EOFError())
                self.assertEqual([h[0] for h in heard], [] if newer else ["connection_lost"])
                self.assertIsNone(backend._session)

    def test_an_sftp_connection_dying_after_the_switch_is_not_news(self):
        for newer in (0, 1):
            backend = sftp.SftpBackend()
            self.addCleanup(backend.shutdown)
            heard = self.listen_in(backend)
            conn = backend._conn = mock.Mock()
            backend._gen += newer
            with self.subTest(newer=newer):
                backend._on_connection_lost(conn, None)
                self.assertEqual([h[0] for h in heard], [] if newer else ["connection_lost"])
                self.assertIsNone(backend._conn)
            backend._conn = None


if __name__ == "__main__":
    unittest.main()
