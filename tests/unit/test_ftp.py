"""FtpBackend against a hostile FTP server, with fakes only (no network).

Covers: MLSD and LIST (Unix and DOS) parsing, unsafe names left out of every
listing, listing and reply caps, error wording, the certificate decided
before any user name or password is sent, the TLS session reused on data
connections, PASV addresses ignored, symlinks classified within bounds,
connection loss reported once, folder sizes on a second connection, and the
same public interface as SftpBackend.  test_ftp_live.py runs the real thing
against pyftpdlib.
"""
from __future__ import annotations

import ftplib
import ssl
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QMetaMethod

from ftptus import certs
from ftptus import ftp as ftp_mod
from ftptus.config import Settings
from ftptus.ftp import (FtpBackend, _ListingParser, _parse_feat, _walk_size, parse_list_line,
                        parse_mlsd_line)
from ftptus.messages import friendly_connect_error, friendly_listing_error
from ftptus.sftp import MAX_NAME_BYTES, Listing, SftpBackend, SizeLimitError
from .test_certs import make_cert

APP = QCoreApplication.instance() or QCoreApplication([])
SKIP = ftp_mod._SKIP
NOW = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)

UNSAFE_NAMES = ["bad\rname", "..", ".", "sub/..", "/etc", "a/b", "tab\there", "esc\x1b[31m",
                "del\x7f", "x" * (MAX_NAME_BYTES + 1)]
INVALID_UTF8 = b"\xff\xfebroken.mkv"


# ---- parsing --------------------------------------------------------------------------
class MlsdLineTest(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(parse_mlsd_line("type=file;size=12;modify=20260303123456; a b;c.mkv"),
                         ("a b;c.mkv", "f", 12, 1772541296.0))
        self.assertEqual(parse_mlsd_line("Type=DIR;Size=4096;Modify=20260303123456.5; Films")[:3],
                         ("Films", "d", 4096))
        self.assertEqual(parse_mlsd_line("type=OS.unix=slink:/data/x;size=6; latest")[:2],
                         ("latest", "l"))
        self.assertEqual(parse_mlsd_line("type=OS.unix=symlink;size=6; latest")[:2], ("latest", "l"))
        self.assertEqual(parse_mlsd_line("size=3; no-type")[:3], ("no-type", "f", 3))
        self.assertEqual(parse_mlsd_line("type=OS.unix=chr-13/29; tty")[:2], ("tty", "f"))
        self.assertEqual(parse_mlsd_line("type=file;  leading space"), (" leading space", "f", 0, 0.0))
        self.assertEqual(parse_mlsd_line("type=file;modify=20260303123456.250; x")[3], 1772541296.25)

    def test_skipped_and_malformed(self):
        for line in ("type=cdir;modify=20260303123456; /home/u", "type=pdir; ..", "type=dir; .",
                     "type=dir; .."):
            self.assertIs(parse_mlsd_line(line), SKIP, line)
        for line in ("no-space-here", "type=file;size=-1; x", "type=file;size=1e9; x",
                     "type=file;size=99999999999999999999999; x", "type=file;bogus; x", "type=file; "):
            self.assertIsNone(parse_mlsd_line(line), line)
        self.assertEqual(parse_mlsd_line("type=file;modify=99999999999999; x")[3], 0.0)
        self.assertEqual(parse_mlsd_line("type=file;modify=yesterday; x")[3], 0.0)


class ListLineTest(unittest.TestCase):
    def parse(self, line):
        return parse_list_line(line, NOW)

    def test_unix(self):
        stamp = datetime(2026, 3, 3, 12, 34, tzinfo=timezone.utc).timestamp()
        self.assertEqual(self.parse("-rw-r--r--    1 u  g      1234 Mar  3 12:34 a file.mkv"),
                         ("a file.mkv", "f", 1234, stamp))
        self.assertEqual(self.parse("drwxr-xr-x  2 1000 1000  4096 Mar  3  2025 Films")[:3],
                         ("Films", "d", 4096))
        self.assertEqual(self.parse("drwxr-xr-x  2 1000 1000  4096 Mar  3  2025 Films")[3],
                         datetime(2025, 3, 3, tzinfo=timezone.utc).timestamp())
        self.assertEqual(self.parse("lrwxrwxrwx 1 u g 6 Mar 3 12:34 latest -> data/x")[:2],
                         ("latest", "l"))
        self.assertEqual(self.parse("-rw-r--r-- 1 owner 5 Jan 10 09:00 nogroup")[:3],
                         ("nogroup", "f", 5))
        self.assertEqual(self.parse("-rw-r--r--+ 1 u g 7 Jan 10 09:00 acl")[:3], ("acl", "f", 7))
        self.assertEqual(self.parse("-rw-r--r-- 1 u g 7 2026-01-10 09:00  two spaces")[:3],
                         (" two spaces", "f", 7))
        self.assertEqual(self.parse("crw-r--r-- 1 root root 4, 64 Mar 3 12:34 tty0")[:2], ("tty0", "f"))
        # A name that looks like the columns before it.
        self.assertEqual(self.parse("-rw-r--r-- 1 u g 9 Mar 3 12:34 x 1 Mar 3 2020 y")[0],
                         "x 1 Mar 3 2020 y")
        # A month name in another language: kept, date unknown.
        self.assertEqual(self.parse("-rw-r--r-- 1 u g 9 Mär 3 12:34 umlaut"), ("umlaut", "f", 9, 0.0))

    def test_year_is_inferred_for_recent_dates(self):
        # ls shows a time for the last six months: December is last year's.
        self.assertEqual(self.parse("-rw-r--r-- 1 u g 1 Dec 24 18:00 gift")[3],
                         datetime(2025, 12, 24, 18, 0, tzinfo=timezone.utc).timestamp())

    def test_dos(self):
        self.assertEqual(self.parse("03-03-26  12:34PM       <DIR>          Films"),
                         ("Films", "d", 0, datetime(2026, 3, 3, 12, 34, tzinfo=timezone.utc).timestamp()))
        self.assertEqual(self.parse("03-03-2026  12:05AM   1,234,567 big file.iso"),
                         ("big file.iso", "f", 1234567,
                          datetime(2026, 3, 3, 0, 5, tzinfo=timezone.utc).timestamp()))
        self.assertEqual(self.parse("11-30-99  13:00  42 old.txt")[2:],
                         (42, datetime(1999, 11, 30, 13, 0, tzinfo=timezone.utc).timestamp()))
        self.assertEqual(self.parse("2026-03-03  09:00  <DIR>  iso"), ("iso", "d", 0,
                         datetime(2026, 3, 3, 9, 0, tzinfo=timezone.utc).timestamp()))

    def test_skipped_and_malformed(self):
        for line in ("total 48", "drwxr-xr-x 2 u g 4096 Mar 3 12:34 .",
                     "drwxr-xr-x 2 u g 4096 Mar 3 12:34 ..", "03-03-26  12:34PM  <DIR>  .."):
            self.assertIs(self.parse(line), SKIP, line)
        for line in ("hello world", "-rw-r--r-- 1 u g lots Mar 3 12:34 x",
                     "ls: cannot open directory .: Permission denied", "-rw-r--r-- garbage"):
            self.assertIsNone(self.parse(line), line)
        self.assertEqual(self.parse("-rw-r--r-- 1 u g 1 Feb 30 12:00 nodate")[3], 0.0)


def mlsd(*entries) -> bytes:
    """MLSD data for (name, kind, size) entries; names may be bytes."""
    facts = {"d": "dir", "f": "file", "l": "OS.unix=slink:/target"}
    out = b"type=cdir;modify=20260101000000; /\r\n"
    for name, kind, size in entries:
        raw = name if isinstance(name, bytes) else name.encode("utf-8", "surrogateescape")
        out += f"type={facts[kind]};size={size};modify=20260303123456; ".encode() + raw + b"\r\n"
    return out


def listing_lines(*entries) -> bytes:
    modes = {"d": "drwxr-xr-x", "f": "-rw-r--r--", "l": "lrwxrwxrwx"}
    out = b"total 8\r\n"
    for name, kind, size in entries:
        raw = name if isinstance(name, bytes) else name.encode("utf-8", "surrogateescape")
        tail = b" -> elsewhere" if kind == "l" else b""
        out += f"{modes[kind]} 1 u g {size:>8} Mar  3 12:34 ".encode() + raw + tail + b"\r\n"
    return out


class ListingParserTest(unittest.TestCase):
    def parse(self, data: bytes, mlsd_mode=True, parent="/r", **kw):
        p = _ListingParser(parent, mlsd_mode, now=NOW, **kw)
        p.feed(data)
        p.finish()
        return p

    def test_hostile_names_are_left_out_and_logged_once(self):
        for mode, render in ((True, mlsd), (False, listing_lines)):
            entries = [("ok.mkv", "f", 1), *((n, "f", 1) for n in UNSAFE_NAMES),
                       (INVALID_UTF8, "f", 1), ("ok.mkv", "f", 2)]   # and a duplicate
            with self.subTest(mlsd=mode), self.assertLogs("ftptus.ftp", "WARNING") as logs:
                p = self.parse(render(*entries), mode)
                p.dropped.report("/r")
            self.assertEqual([(e.name, e.size, e.path) for e in p.entries], [("ok.mkv", 1, "/r/ok.mkv")])
            self.assertEqual(len([line for line in logs.output if "unsafe" in line]), 1)
            self.assertIn("left out 10 unsafe", logs.output[0])   # "." and ".." are skipped quietly
            self.assertIn("and 5 more", logs.output[0])           # five samples quoted

    def test_a_newline_in_a_name_cannot_smuggle_in_a_path(self):
        # FTP can't carry a newline in a name: the line splits in two.  The
        # first half is an ordinary (if wrong) name, the second is malformed.
        p = self.parse(mlsd(("evil\n/etc/passwd", "f", 1)))
        self.assertEqual([(e.name, e.path) for e in p.entries], [("evil", "/r/evil")])
        self.assertEqual(p.dropped.malformed, 1)
        p = self.parse(listing_lines(("evil\n-rw-r--r-- 1 u g 1 Mar 3 12:34 ../../x", "f", 1)),
                       mlsd_mode=False)
        self.assertEqual([e.name for e in p.entries], ["evil"])

    def test_chunk_boundaries_do_not_matter(self):
        data = mlsd(*((f"file {i}.bin", "f", i) for i in range(50)), ("folder", "d", 0))
        whole = self.parse(data)
        bytewise = _ListingParser("/r", True, now=NOW)
        for i in range(len(data)):
            bytewise.feed(data[i:i + 1])
        bytewise.finish()
        self.assertEqual(whole.entries, bytewise.entries)
        self.assertEqual(len(whole.entries), 51)
        self.assertEqual(self.parse(data, parent="/").entries[0].path, "/file 0.bin")

    def test_last_line_without_newline_and_bare_lf(self):
        p = self.parse(b"type=file;size=1; a\ntype=file;size=2; b", True)
        self.assertEqual([e.name for e in p.entries], ["a", "b"])

    def test_overlong_line_is_skipped_without_buffering(self):
        p = _ListingParser("/r", True, now=NOW)
        p.feed(b"type=file;size=1; " + b"x" * 1000)
        for _ in range(100):
            p.feed(b"y" * 100_000)
            self.assertLessEqual(len(p._tail), ftp_mod._MAX_LINE)
        p.feed(b"\r\ntype=file;size=3; fine\r\n")
        p.finish()
        self.assertEqual([e.name for e in p.entries], ["fine"])
        self.assertEqual(p.dropped.malformed, 1)

    def test_entry_cap(self):
        p = self.parse(mlsd(*((f"f{i}", "f", 1) for i in range(30))), limit=10)
        self.assertTrue(p.truncated)
        self.assertEqual(len(p.entries), 10)

    def test_links_and_folders(self):
        p = self.parse(mlsd(("d", "d", 4096), ("l", "l", 7), ("f", "f", 9)))
        self.assertEqual([(e.name, e.is_dir, e.is_link, e.size) for e in p.entries],
                         [("d", True, False, 0), ("l", False, True, 7), ("f", False, False, 9)])


class FeatTest(unittest.TestCase):
    def test_parse(self):
        reply = ("211-Features:\n MDTM\n MLST type*;size*;modify*;perm;\n SIZE\n UTF8\n"
                 " AUTH TLS\n211 End")
        features, facts = _parse_feat(reply)
        self.assertEqual(features, {"MDTM", "MLST", "SIZE", "UTF8", "AUTH"})
        self.assertEqual(facts, "type*;size*;modify*;perm;")
        self.assertEqual(_parse_feat("211 No features"), (set(), ""))


class ErrorWordingTest(unittest.TestCase):
    def test_listing_errors(self):
        e = ftp_mod._listing_error
        for reply in ("550 /x: No such file or directory", "550 Failed to change directory.",
                      "550 Directory not found.", "550 '/x': not a directory",
                      "450 /x: does not exist"):
            with self.subTest(reply=reply):
                self.assertEqual(e("/x", ftplib.error_perm(reply)), "No such directory: /x")
        for reply in ("550 Permission denied.", "550 Access is denied.", "553 Not allowed"):
            with self.subTest(reply=reply):
                self.assertEqual(e("/x", ftplib.error_perm(reply)), "Permission denied: /x")
        self.assertEqual(e("/x", ftplib.error_temp("451 Local error in processing")),
                         "error_temp: 451 Local error in processing")
        self.assertEqual(e("/x", EOFError()), "EOFError: the server closed the connection")
        self.assertIn("timed out", e("/x", TimeoutError("timed out")))
        self.assertIn("took longer", e("/x", ftp_mod._Deadline()))
        # The main window's wording picks these up.
        self.assertIn("isn't on the server", friendly_listing_error(e("/x", ftplib.error_perm("550 No such file"))))
        self.assertIn("isn't allowed", friendly_listing_error(e("/x", ftplib.error_perm("550 Permission denied"))))
        self.assertIn("dropped", friendly_listing_error(e("/x", EOFError())))

    def test_server_text_is_cleaned(self):
        text = ftp_mod._describe(ftplib.error_perm("550 bad\x1b[31m\nname\u202e" + "x" * 1000))
        self.assertFalse(any(c in text for c in "\x1b\n\u202e"))
        self.assertLess(len(text), 400)

    def test_classify(self):
        c = ftp_mod._classify
        self.assertEqual(c(ftplib.error_perm("550 x")), "reply")
        self.assertEqual(c(ftplib.error_temp("450 x")), "reply")
        self.assertEqual(c(ftplib.error_temp("421 Timeout")), "lost")
        self.assertEqual(c(ftplib.error_proto("garbage")), "lost")
        self.assertEqual(c(EOFError()), "lost")
        self.assertEqual(c(ConnectionResetError()), "lost")
        self.assertEqual(c(ftp_mod.DataConnectionError("x")), "data")
        self.assertEqual(c(KeyError("x")), "bug")


# ---- ftplib, hardened ---------------------------------------------------------------------
class HardenedFtplibTest(unittest.TestCase):
    def test_pasv_address_is_ignored_and_data_failures_are_told_apart(self):
        ftp = ftp_mod._PlainFTP(timeout=5)
        ftp.af = __import__("socket").AF_INET
        sent = []
        ftp.sendcmd = lambda cmd: sent.append(cmd) or "227 Entering Passive Mode (10,0,0,1,4,1)."
        ftp.sock = mock.Mock(getpeername=lambda: ("203.0.113.5", 21))
        ftp.putcmd = sent.append
        connected = []

        def refuse(address, timeout=None, source_address=None):
            connected.append(address)
            raise ConnectionRefusedError(111, "Connection refused")

        def refuse_at_once(host, port, source_address=None):
            connected.append((host, port))
            raise ConnectionRefusedError(111, "Connection refused")

        for pipelined in (False, True):
            del connected[:], sent[:]
            ftp.pipeline_data = pipelined
            with self.subTest(pipelined=pipelined), \
                    mock.patch.object(ftp_mod.socket, "create_connection", refuse), \
                    mock.patch.object(ftp_mod, "_connect_later", refuse_at_once), \
                    self.assertRaises(ftp_mod.DataConnectionError) as caught:
                ftp.ntransfercmd("MLSD /")
            self.assertEqual(connected, [("203.0.113.5", 1025)])   # not 10.0.0.1
            self.assertEqual(sent, ["PASV"])                       # MLSD never sent
            self.assertFalse(caught.exception.owes_reply)

    def test_the_command_goes_out_while_the_data_connection_is_made(self):
        ftp = ftp_mod._PlainFTP(timeout=5)
        ftp.af = __import__("socket").AF_INET
        order = []
        ftp.sendcmd = lambda cmd: order.append(cmd) or "227 Entering Passive Mode (10,0,0,1,4,1)."
        ftp.putcmd = order.append
        ftp.getresp = lambda: order.append("(reply)") or "150 Here it comes"
        ftp.sock = mock.Mock(getpeername=lambda: ("127.0.0.1", 21))
        data = mock.Mock()

        def started(host, port, source_address=None):
            order.append(f"connect {host}:{port}")
            return data
        with mock.patch.object(ftp_mod, "_connect_later", started), \
                mock.patch.object(ftp_mod, "_connected", lambda s, t: order.append("connected")):
            self.assertEqual(ftp.ntransfercmd("MLSD /"), (data, None))
        self.assertEqual(order, ["PASV", "connect 127.0.0.1:1025", "MLSD /", "connected", "(reply)"])

        # The connection fails after the command went out: the server owes
        # its reply, and data connections come first from then on.
        del order[:]
        with mock.patch.object(ftp_mod, "_connect_later", started), \
                mock.patch.object(ftp_mod, "_connected",
                                  side_effect=ConnectionRefusedError(111, "Connection refused")), \
                self.assertRaises(ftp_mod.DataConnectionError) as caught:
            ftp.ntransfercmd("MLSD /")
        self.assertTrue(caught.exception.owes_reply)
        self.assertEqual(order, ["PASV", "connect 127.0.0.1:1025", "MLSD /"])
        self.assertFalse(ftp.pipeline_data)
        data.close.assert_called()
        del order[:]
        with mock.patch.object(ftp_mod.socket, "create_connection",
                               lambda *a, **kw: order.append("connect first") or data), \
                mock.patch.object(ftp, "sendcmd",
                                  lambda cmd: order.append(cmd) or (
                                      "227 Entering Passive Mode (10,0,0,1,4,1)." if cmd == "PASV"
                                      else "150 Here it comes")):
            ftp.ntransfercmd("MLSD /")
        self.assertEqual(order, ["PASV", "connect first", "MLSD /"])

    def test_waiting_for_a_data_connection_on_a_real_socket(self):
        import socket
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        sock = ftp_mod._connect_later("127.0.0.1", server.getsockname()[1])
        self.addCleanup(sock.close)
        ftp_mod._connected(sock, 5)
        self.assertEqual(sock.gettimeout(), 5)
        closed = socket.create_server(("127.0.0.1", 0))
        port = closed.getsockname()[1]
        closed.close()                                   # nothing listens there now
        with self.assertRaises(OSError):
            refused = ftp_mod._connect_later("127.0.0.1", port)
            self.addCleanup(refused.close)
            ftp_mod._connected(refused, 5)

    def test_data_tls_reuses_the_control_session(self):
        made = []

        class Ctx:
            def wrap_socket(self, sock, server_hostname=None, session=None):
                made.append((server_hostname, session))
                return mock.Mock(session_reused=True, getpeercert=lambda binary_form: b"OTHER")

        ftp = ftp_mod._ExplicitTLS(context=Ctx(), timeout=5)
        ftp.host = "ftp.example.com"
        ftp.sock = mock.Mock(session="SESSION")
        ftp._prot_p = True
        ftp.expected_der = b"PINNED"
        ftp._secure_data(mock.Mock())
        self.assertEqual(made, [("ftp.example.com", "SESSION")])
        self.assertTrue(ftp.data_session_reused)

    def test_data_tls_without_reuse_must_show_the_pinned_certificate(self):
        class Ctx:
            def __init__(self, der):
                self.der = der

            def wrap_socket(self, sock, server_hostname=None, session=None):
                return mock.Mock(session_reused=False, getpeercert=lambda binary_form: self.der)

        for der, ok in ((b"PINNED", True), (b"IMPOSTOR", False)):
            ftp = ftp_mod._ExplicitTLS(context=Ctx(der), timeout=5)
            ftp.sock = mock.Mock(session=None)
            ftp._prot_p = True
            ftp.expected_der = b"PINNED"
            with self.subTest(der=der):
                if ok:
                    ftp._secure_data(mock.Mock())
                else:
                    with self.assertRaises(ftp_mod.DataConnectionError) as caught:
                        ftp._secure_data(mock.Mock())
                    self.assertTrue(caught.exception.owes_reply)

    def test_endless_reply_is_capped(self):
        ftp = ftp_mod._PlainFTP(timeout=5)
        ftp.getline = lambda: "211-more"
        with self.assertRaises(ftplib.error_proto):
            ftp.getmultiline()
        lines = iter(["211-Features:", " UTF8", "211 End"])
        ftp.getline = lambda: next(lines)
        self.assertEqual(ftp.getmultiline(), "211-Features:\n UTF8\n211 End")


# ---- a fake server behind fake ftplib objects ---------------------------------------------------
class FakeTLS(ssl.SSLSocket):
    """Passes isinstance(sock, ssl.SSLSocket) without a real connection."""

    def __init__(self, der):            # noqa: super().__init__ refuses to run
        self._der = der

    def getpeercert(self, binary_form=False):
        return self._der

    def settimeout(self, timeout):
        pass

    def close(self):
        pass


class FakePlain:
    def settimeout(self, timeout):
        pass

    def close(self):
        pass


class FakeData:
    def __init__(self, data: bytes, chunk: int, delay: float = 0.0):
        self.data, self.chunk, self.delay = data, chunk, delay

    def recv(self, n):
        if self.delay:
            time.sleep(self.delay)
        piece, self.data = self.data[: min(n, self.chunk)], self.data[min(n, self.chunk):]
        return piece

    def close(self):
        pass


def verify_error(code=18, message="self-signed certificate"):
    exc = ssl.SSLCertVerificationError(1, f"[SSL: CERTIFICATE_VERIFY_FAILED] {message}")
    exc.verify_code = code
    exc.verify_message = message
    return exc


class FakeServer:
    """A tree of folders {path: [(name, kind, size)]}, users, a certificate,
    and a log of (command, over_tls) for everything the client sent."""

    def __init__(self, tree=None, *, mlsd=True, pwd="/home/u", der=b"DER", verified=False,
                 auth_tls=True, users=None, links=None, chunk=1 << 20):
        self.tree = tree if tree is not None else {"/home/u": []}
        self.mlsd = mlsd
        self.pwd = pwd
        self.der = der
        self.verified = verified
        self.auth_tls = auth_tls
        self.users = users or {"u": "pw"}
        self.links = links or {}              # path -> ("d" | "f", size)
        self.chunk = chunk
        self.log: list[tuple[str, bool]] = []
        self.errors: dict[str, BaseException] = {}
        self.raw: dict[str, bytes] = {}
        self.final: str | BaseException = "226 Transfer complete."
        self.after_abort: str | BaseException = "426 Connection closed; transfer aborted."
        self.data_delay = 0.0
        self.no_list_a = False

    def children(self, path):
        return self.tree(path) if callable(self.tree) else self.tree.get(path)

    def is_dir(self, path):
        return self.children(path) is not None or self.links.get(path, ("f",))[0] == "d"

    def size_of(self, path):
        if path in self.links and self.links[path][0] == "f":
            return self.links[path][1]
        parent, _, name = path.rpartition("/")
        for n, kind, size in self.children(parent or "/") or []:
            if n == name and kind == "f":
                return size
        return None

    def ftp_classes(self):
        server = self

        class FakeFTP:
            implicit = False

            def __init__(self, context=None, timeout=None):
                self.context = context
                self.timeout = timeout
                self.sock = None
                self.data_conn = None
                self.expected_der = None
                self.data_session_reused = None
                self._prot_p = False
                self.cwd_path = "/"
                self.user = ""

            @property
            def verifying(self):
                return self.context is not None and self.context.verify_mode == ssl.CERT_REQUIRED

            def _log(self, what):
                server.log.append((what, isinstance(self.sock, FakeTLS)))

            def _handshake(self):
                self._log(f"handshake verify={self.verifying}")
                if self.verifying and not server.verified:
                    raise verify_error()
                self.sock = FakeTLS(server.der)

            def connect(self, host, port):
                self._log(f"connect {host}:{port}")
                if "connect" in server.errors:
                    raise server.errors["connect"]
                self.sock = FakePlain()
                if self.implicit:
                    self._handshake()
                return "220 Welcome"

            def auth(self):
                self._log("AUTH TLS")
                if not server.auth_tls:
                    raise ftplib.error_perm("500 AUTH not understood")
                self._handshake()
                return "234 Go ahead"

            def sendcmd(self, cmd):
                self._log(cmd)
                if cmd in server.errors:
                    raise server.errors[cmd]
                verb, _, arg = cmd.partition(" ")
                if verb == "USER":
                    self.user = arg
                    return "331 Password required"
                if verb == "PASS":
                    if server.users.get(self.user) == arg:
                        return "230 Logged in"
                    raise ftplib.error_perm("530 Login incorrect.")
                if verb == "FEAT":
                    mlst = " MLST type*;size*;modify*;\n" if server.mlsd else ""
                    return f"211-Features:\n{mlst} SIZE\n UTF8\n211 End"
                if verb in ("OPTS", "TYPE", "NOOP", "PBSZ", "PROT"):
                    return "200 OK"
                if verb == "PWD":
                    return f'257 "{server.pwd}" is the current directory'
                if verb == "CWD":
                    if server.is_dir(arg):
                        self.cwd_path = arg
                        return "250 OK"
                    raise ftplib.error_perm(f"550 {arg}: No such file or directory")
                if verb == "SIZE":
                    size = server.size_of(arg)
                    if size is None:
                        raise ftplib.error_perm("550 Could not get file size.")
                    return f"213 {size}"
                if verb == "QUIT":
                    return "221 Goodbye"
                raise ftplib.error_perm(f"500 Unknown command {verb}")

            def voidcmd(self, cmd):
                resp = self.sendcmd(cmd)
                if not resp.startswith("2"):
                    raise ftplib.error_reply(resp)
                return resp

            def cwd(self, path):
                return self.voidcmd(f"CWD {path}")

            def size(self, path):
                return int(self.sendcmd(f"SIZE {path}")[3:].strip())

            def prot_p(self):
                self.voidcmd("PBSZ 0")
                self.voidcmd("PROT P")
                self._prot_p = True

            def transfercmd(self, cmd):
                self._log(cmd)
                if cmd in server.errors:
                    raise server.errors[cmd]
                verb, _, arg = cmd.partition(" ")
                if cmd in server.raw:
                    return FakeData(server.raw[cmd], server.chunk, server.data_delay)
                if verb == "MLSD":
                    if not server.mlsd:
                        raise ftplib.error_perm("500 Unknown command MLSD")
                    children = server.children(arg)
                    if children is None:
                        raise ftplib.error_perm(f"550 {arg}: No such file or directory")
                    return FakeData(mlsd(*children), server.chunk, server.data_delay)
                if verb == "LIST":
                    if arg == "-a" and server.no_list_a:
                        raise ftplib.error_perm("550 -a: No such file or directory")
                    children = server.children(self.cwd_path)
                    return FakeData(listing_lines(*children), server.chunk, server.data_delay)
                raise ftplib.error_perm("500 ?")

            def _reply(self, what):
                if isinstance(what, BaseException):
                    raise what
                return what

            def voidresp(self):
                return self._reply(server.final)

            def getresp(self):
                self._log("(read final reply)")
                return self._reply(server.after_abort)

            def close(self):
                self._log("close")
                self.sock = None

        class FakeImplicit(FakeFTP):
            implicit = True

        return {"ftp": FakeFTP, "ftps": FakeFTP, "ftps-implicit": FakeImplicit}

    def commands(self):
        return [c for c, _ in self.log]


class BackendTestBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for patcher in (mock.patch.object(certs, "STORE", Path(tmp.name) / "trusted.json"),):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.backend = FtpBackend()
        self.addCleanup(self.backend.shutdown)
        self.events: list[tuple] = []
        b = self.backend
        b.connected.connect(lambda mode: self.events.append(("connected", mode, b.root_path)))
        b.connect_failed.connect(lambda kind, msg: self.events.append(("failed", kind, msg)))
        b.disconnected.connect(lambda: self.events.append(("disconnected",)))
        b.listing_ready.connect(lambda listing: self.events.append(("listing", listing)))
        b.listing_failed.connect(lambda path, msg: self.events.append(("listing_failed", path, msg)))
        b.size_ready.connect(lambda path, n: self.events.append(("size", path, n)))
        b.size_failed.connect(lambda path, msg: self.events.append(("size_failed", path, msg)))
        b.connection_lost.connect(lambda msg: self.events.append(("lost", msg)))
        b.status.connect(lambda text: None)

    def use(self, server: FakeServer):
        patcher = mock.patch.dict(ftp_mod._FTP_CLASSES, server.ftp_classes())
        patcher.start()
        self.addCleanup(patcher.stop)
        return server

    def settings(self, protocol="ftp", **kw):
        kw.setdefault("host", "ftp.example.com")
        kw.setdefault("user", "u")
        kw.setdefault("port", {"ftp": 21, "ftps": 21, "ftps-implicit": 990}[protocol])
        return Settings(protocol=protocol, **kw)

    def connect(self, protocol="ftp", password="pw", **kw):
        """Run a connect on this thread; returns the one event it produced."""
        del self.events[:]
        self.backend._gen += 1
        self.backend._connect(self.settings(protocol, **kw), password, self.backend._gen)
        self.assertEqual(len(self.events), 1, self.events)
        return self.events[0]

    def list_dir(self, path, refresh=True):
        del self.events[:]
        self.backend._list_dir(path, refresh)
        return self.events


# ---- connecting ---------------------------------------------------------------------------------
class ConnectTest(BackendTestBase):
    def test_plain_ftp_home_folder(self):
        server = self.use(FakeServer(pwd="/srv/home/u/"))
        self.assertEqual(self.connect(), ("connected", "Connected via FTP (not encrypted)", "/srv/home/u"))
        self.assertTrue(self.backend.is_connected)
        self.assertEqual(self.backend.auth_mode, "Connected via FTP (not encrypted)")
        self.assertEqual(server.commands()[:3], ["connect ftp.example.com:21", "USER u", "PASS pw"])
        for expected in ("FEAT", "OPTS UTF8 ON", "PWD"):
            self.assertIn(expected, server.commands())
        self.assertNotIn("TYPE I", server.commands())     # a round trip less: only SIZE needs it

    def test_configured_start_folder(self):
        self.use(FakeServer())
        self.assertEqual(self.connect(remote_root="/data/files/")[2], "/data/files")
        self.assertEqual(self.connect(remote_root="/")[2], "/")
        self.assertEqual(self.connect(remote_root="downloads/")[2], "/home/u/downloads")
        self.assertEqual(self.connect(remote_root="~/downloads")[2], "/home/u/downloads")
        self.assertEqual(self.connect(remote_root="~")[2], "/home/u")
        self.assertEqual(self.connect(remote_root="//data//files")[2], "/data/files")
        event = self.connect(remote_root="/data/bad\nname")
        self.assertEqual(event[:2], ("failed", "other"))
        self.assertIn("start folder", event[2])

    def test_unusable_home_folder(self):
        for pwd in ("/home/u\x1b[2J", "relative", "/home/\udcffbad"):
            self.use(FakeServer(pwd=pwd))
            event = self.connect()
            with self.subTest(pwd=pwd):
                self.assertEqual(event[:2], ("failed", "other"))
                self.assertIn("home folder", friendly_connect_error(event[1], event[2])[0])
                self.assertEqual(self.backend.root_path, "")
                self.assertFalse(self.backend.is_connected)
                self.assertNotIn("\x1b", event[2])

    def test_auth_failures(self):
        server = self.use(FakeServer())
        self.assertEqual(self.connect(password="wrong")[:2], ("failed", "auth"))
        del server.log[:]
        event = self.connect(password=None)
        self.assertEqual(event[:2], ("failed", "auth"))
        self.assertNotIn("USER u", server.commands())          # nothing sent without a password
        self.assertEqual(self.connect(password="pw\r\nDELE x")[:2], ("failed", "auth"))
        server.users["anonymous"] = "anonymous@"
        self.assertEqual(self.connect(password=None, user="anonymous")[0], "connected")

    def test_too_many_connections_at_login_is_not_a_wrong_password(self):
        # lftp's segments use up the server's per-address limit just as the
        # browser reconnects: the window must not delete the saved password.
        server = self.use(FakeServer())
        for reply in ("530 Too many connections (8) from this IP",
                      "530 Sorry, the maximum number of clients (4) from your host are already connected.",
                      "421 Too many users logged in"):
            server.errors["PASS pw"] = ftplib.error_perm(reply) if reply[0] == "5" \
                else ftplib.error_temp(reply)
            event = self.connect()
            with self.subTest(reply=reply):
                self.assertEqual(event[:2], ("failed", "other"))
                self.assertIn("too many connections open from this computer", event[2])
                self.assertEqual(friendly_connect_error(event[1], event[2])[0],
                                 "The server has too many connections open")
        server.errors["PASS pw"] = ftplib.error_perm("530 Login incorrect.")
        self.assertEqual(self.connect()[:2], ("failed", "auth"))

    def test_plain_ftp_to_a_server_that_wants_tls(self):
        server = self.use(FakeServer())
        server.errors["USER u"] = ftplib.error_perm("530 Non-anonymous sessions must use encryption.")
        event = self.connect()
        self.assertEqual(event[:2], ("failed", "other"))
        self.assertIn("encrypted", event[2])

    def test_unreachable_and_invalid(self):
        server = self.use(FakeServer())
        server.errors["connect"] = ConnectionRefusedError(111, "Connection refused")
        event = self.connect()
        self.assertEqual(event[:2], ("failed", "other"))
        self.assertEqual(friendly_connect_error(*event[1:])[0],
                         "ftp.example.com didn't accept the connection on port 21")
        del server.log[:]
        for host in ("-oProxyCommand=x", "bad host", ""):
            self.assertEqual(self.connect(host=host)[:2], ("failed", "other"))
        self.assertEqual(self.connect(port=0)[:2], ("failed", "other"))
        self.assertEqual(self.connect(user="u\nx")[:2], ("failed", "other"))
        self.assertEqual(server.log, [])

    def test_a_superseded_connect_says_nothing(self):
        self.use(FakeServer())
        del self.events[:]
        gen = self.backend._gen = self.backend._gen + 1
        self.backend._gen += 1                       # a newer connect/disconnect came in
        self.backend._connect(self.settings(), "pw", gen)
        self.assertEqual(self.events, [])
        self.assertFalse(self.backend.is_connected)


class CertificateDecisionTest(BackendTestBase):
    """The certificate is decided before USER/PASS, and the password never
    travels unencrypted."""

    def assert_no_login(self, server):
        self.assertFalse([c for c in server.commands() if c.startswith(("USER", "PASS"))], server.log)

    def assert_logins_encrypted(self, server):
        logins = [(c, tls) for c, tls in server.log if c.startswith(("USER", "PASS"))]
        self.assertEqual([c for c, _ in logins], ["USER u", "PASS pw"])
        self.assertTrue(all(tls for _, tls in logins))

    def test_unknown_certificate_fails_with_cert_before_login(self):
        made = make_cert("ftp.example.com")
        for protocol in ("ftps", "ftps-implicit"):
            server = self.use(FakeServer(der=made.der))
            with self.subTest(protocol=protocol):
                event = self.connect(protocol)
                self.assertEqual(event[:2], ("failed", "cert"))
                self.assertIn("self-signed", event[2])
                self.assert_no_login(server)
                info = self.backend.certificate
                self.assertEqual(info.der, made.der)
                self.assertEqual(info.problems, [certs.SELF_SIGNED])
                # Verified first; then once more, unverified, only to read it.
                self.assertEqual([c for c in server.commands() if c.startswith("handshake")],
                                 ["handshake verify=True", "handshake verify=False"])

    def test_trusted_certificate_connects_with_encrypted_login(self):
        made = make_cert("box.local")              # self-signed, another name: trusted anyway
        for protocol, port in (("ftps", 21), ("ftps-implicit", 990)):
            server = self.use(FakeServer(der=made.der))
            certs.trust("ftp.example.com", port, made.der)
            with self.subTest(protocol=protocol):
                event = self.connect(protocol)
                self.assertEqual(event[0], "connected")
                self.assertEqual(event[1], {"ftps": "Connected via FTPS",
                                            "ftps-implicit": "Connected via FTPS (implicit TLS)"}[protocol])
                self.assert_logins_encrypted(server)
                commands = server.commands()
                self.assertLess(commands.index("handshake verify=False"), commands.index("USER u"))
                self.assertLess(commands.index("PASS pw"), commands.index("PBSZ 0"))
                self.assertLess(commands.index("PBSZ 0"), commands.index("PROT P"))
                self.assertEqual(self.backend._session.ftp.expected_der, made.der)
                self.assertEqual("AUTH TLS" in commands, protocol == "ftps")

    def test_a_changed_certificate_is_refused(self):
        old, new = make_cert(), make_cert()
        certs.trust("ftp.example.com", 21, old.der)
        server = self.use(FakeServer(der=new.der))
        event = self.connect("ftps")
        self.assertEqual(event[:2], ("failed", "cert"))
        self.assertIn(certs.CHANGED, event[2])
        self.assertTrue(self.backend.certificate.changed)
        self.assert_no_login(server)

    def test_a_changed_certificate_a_ca_vouches_for_is_accepted(self):
        old = make_cert()
        certs.trust("ftp.example.com", 21, old.der)
        server = self.use(FakeServer(der=b"CA-SIGNED", verified=True))
        self.assertEqual(self.connect("ftps")[0], "connected")
        self.assertIsNone(self.backend._session.ftp.expected_der)
        self.assert_logins_encrypted(server)

    def test_system_trusted_certificate_needs_no_question(self):
        server = self.use(FakeServer(der=b"CA-SIGNED", verified=True))
        self.assertEqual(self.connect("ftps")[0], "connected")
        self.assertEqual([c for c in server.commands() if c.startswith("handshake")],
                         ["handshake verify=True"])
        self.assertIsNone(certs.pinned("ftp.example.com", 21))

    def test_auth_tls_refused_never_falls_back_to_plain(self):
        server = self.use(FakeServer(auth_tls=False))
        event = self.connect("ftps")
        self.assertEqual(event[:2], ("failed", "other"))
        self.assertIn("doesn't support FTPS", event[2])
        self.assert_no_login(server)

    def test_wrong_password_over_tls_is_auth(self):
        made = make_cert()
        certs.trust("ftp.example.com", 21, made.der)
        server = self.use(FakeServer(der=made.der))
        self.assertEqual(self.connect("ftps", password="nope")[:2], ("failed", "auth"))
        self.assertTrue(all(tls for c, tls in server.log if c.startswith(("USER", "PASS"))))


# ---- listings ---------------------------------------------------------------------------------------
class ListingTest(BackendTestBase):
    def connected(self, server, **kw):
        self.use(server)
        self.assertEqual(self.connect(**kw)[0], "connected")
        return server

    def test_listing_drops_unsafe_names_and_follows_links_to_folders(self):
        tree = {"/home/u": [], "/r": [("ok", "f", 1), ("dirlink", "l", 0), ("filelink", "l", 0),
                                      ("broken", "l", 0), *((n, "f", 1) for n in UNSAFE_NAMES)]}
        server = self.connected(FakeServer(tree, links={"/r/dirlink": ("d", 0),
                                                        "/r/filelink": ("f", 777)}))
        with self.assertLogs("ftptus.ftp", "WARNING"):
            events = self.list_dir("/r/")
        listing = events[-1][1]
        self.assertEqual(listing.path, "/r")
        self.assertEqual([(e.name, e.is_dir, e.is_link, e.size) for e in listing.entries],
                         [("dirlink", True, True, 0), ("broken", False, True, 0),
                          ("filelink", False, True, 777), ("ok", False, False, 1)])
        self.assertIs(self.backend.cached("/r"), listing)
        commands = server.commands()
        self.assertIn("MLSD /r", commands)
        self.assertEqual(commands.count("TYPE I"), 1)          # once, before the first SIZE
        self.assertLess(commands.index("TYPE I"), commands.index("SIZE /r/broken"))
        self.list_dir("/r", refresh=False)                     # from the cache
        self.assertIs(self.events[-1][1], listing)

    def test_link_checks_are_bounded(self):
        tree = {"/home/u": [], "/r": [(f"l{i}", "l", 0) for i in range(20)]}
        server = self.connected(FakeServer(tree))
        with mock.patch.object(ftp_mod, "_MAX_LINK_STATS", 5):
            self.list_dir("/r")
        self.assertEqual(sum(1 for c in server.commands() if c.startswith("CWD /r/l")), 5)
        del server.log[:]
        with mock.patch.object(ftp_mod, "LINK_PROBE_TIME", 0.0):
            self.list_dir("/r")
        self.assertFalse([c for c in server.commands() if c.startswith("CWD")])

    def test_list_fallback(self):
        tree = {"/home/u": [], "/r": [("a b", "f", 3), ("d", "d", 0), ("ln", "l", 0)]}
        server = self.connected(FakeServer(tree, mlsd=False, links={"/r/ln": ("d", 0)}))
        listing = self.list_dir("/r")[-1][1]
        self.assertEqual([(e.name, e.is_dir) for e in listing.entries],
                         [("d", True), ("ln", True), ("a b", False)])
        commands = server.commands()
        self.assertLess(commands.index("CWD /r"), commands.index("LIST -a"))
        self.assertLess(commands.index("LIST -a"), commands.index("CWD /r/ln"))   # the link probe
        self.assertNotIn("MLSD /r", commands)
        server.no_list_a = True                     # a server that reads "-a" as a name
        self.list_dir("/r")
        self.assertEqual(self.events[-1][0], "listing")
        self.assertEqual(self.backend._session.list_cmd, "LIST")

    def test_mlsd_advertised_but_refused_switches_to_list(self):
        server = self.connected(FakeServer({"/home/u": [], "/r": [("a", "f", 1)]}))
        server.errors["MLSD /r"] = ftplib.error_perm("502 Command not implemented")
        self.assertEqual(self.list_dir("/r")[-1][0], "listing")
        self.assertFalse(self.backend._session.mlsd)
        self.assertIn("LIST -a", server.commands())

    def test_errors_are_worded_like_sftp(self):
        server = self.connected(FakeServer({"/home/u": []}))
        self.assertEqual(self.list_dir("/gone"), [("listing_failed", "/gone", "No such directory: /gone")])
        server.errors["MLSD /secret"] = ftplib.error_perm("550 /secret: Permission denied")
        self.assertEqual(self.list_dir("/secret")[-1][2], "Permission denied: /secret")
        server.errors["MLSD /odd"] = ftplib.error_temp("451 Local error")
        self.assertEqual(self.list_dir("/odd")[-1][2], "error_temp: 451 Local error")
        self.assertTrue(self.backend.is_connected)              # replies don't break the link
        self.assertEqual(self.list_dir("/bad\npath")[-1][0], "listing_failed")

    def test_not_connected(self):
        self.assertEqual(self.list_dir("/x"), [("listing_failed", "/x", "Not connected.")])

    def test_listing_caps(self):
        many = {"/home/u": [], "/r": [(f"f{i}", "f", 1) for i in range(50)]}
        server = self.connected(FakeServer(many, chunk=64))
        with mock.patch.object(ftp_mod, "MAX_LISTING_ENTRIES", 10), \
                self.assertLogs("ftptus.ftp", "WARNING"):
            listing = self.list_dir("/r")[-1][1]
        self.assertTrue(listing.truncated)
        self.assertEqual(len(listing.entries), 10)
        self.assertIn("(read final reply)", server.commands())  # kept in step after cutting it short
        with mock.patch.object(ftp_mod, "MAX_LISTING_BYTES", 300), \
                self.assertLogs("ftptus.ftp", "WARNING"):
            listing = self.list_dir("/r")[-1][1]
        self.assertTrue(listing.truncated)
        self.assertLess(len(listing.entries), 10)
        self.assertTrue(self.backend.is_connected)

    def test_a_server_that_goes_silent_after_a_cut_is_dropped(self):
        server = self.connected(FakeServer({"/home/u": [], "/r": [(f"f{i}", "f", 1) for i in range(50)]}))
        server.after_abort = TimeoutError("timed out")
        with mock.patch.object(ftp_mod, "MAX_LISTING_ENTRIES", 10), \
                self.assertLogs("ftptus.ftp", "WARNING"):
            events = self.list_dir("/r")
        self.assertEqual([e[0] for e in events], ["listing", "lost"])
        self.assertFalse(self.backend.is_connected)

    def test_slow_listing_hits_its_deadline(self):
        server = self.connected(FakeServer({"/home/u": [], "/r": [("a", "f", 1)]}, chunk=4))
        server.data_delay = 0.01
        with mock.patch.object(ftp_mod, "LISTING_TIME_LIMIT", 0.02):
            events = self.list_dir("/r")
        self.assertEqual(events[-1][0], "listing_failed")
        self.assertIn("took longer", events[-1][2])
        self.assertTrue(self.backend.is_connected)

    def test_data_connection_failure_is_not_a_lost_connection(self):
        server = self.connected(FakeServer({"/home/u": []}))
        server.errors["MLSD /r"] = ftp_mod.DataConnectionError(
            "couldn't open a data connection: TimeoutError: timed out")
        events = self.list_dir("/r")
        self.assertEqual([e[0] for e in events], ["listing_failed"])
        self.assertIn("timed out", events[0][2])
        self.assertTrue(self.backend.is_connected)

    def test_connection_lost_is_reported_once(self):
        server = self.connected(FakeServer({"/home/u": [], "/r": []}))
        self.backend._remember(Listing(path="/old"))
        server.errors["MLSD /r"] = EOFError()
        with self.assertLogs("ftptus.ftp", "WARNING"):
            events = self.list_dir("/r")
        self.assertEqual([e[0] for e in events], ["listing_failed", "lost"])
        self.assertIn("closed", events[1][1])
        self.assertFalse(self.backend.is_connected)
        self.assertIsNone(self.backend.cached("/old"))
        self.assertEqual(self.list_dir("/r"), [("listing_failed", "/r", "Not connected.")])
        server.errors.clear()
        server.errors["MLSD /r"] = ftplib.error_temp("421 Timeout.")
        self.connect()
        with self.assertLogs("ftptus.ftp", "WARNING"):
            self.assertEqual([e[0] for e in self.list_dir("/r")], ["listing_failed", "lost"])

    def test_a_connection_we_closed_ourselves_is_not_lost(self):
        server = self.connected(FakeServer({"/home/u": [], "/r": []}))
        server.errors["MLSD /r"] = EOFError()
        self.backend._session.abort()                # as connect()/disconnect() do
        self.assertEqual(self.list_dir("/r"), [])

    def test_keepalive(self):
        server = self.connected(FakeServer())
        del self.events[:]
        session = self.backend._session
        session.last_used -= 3600
        self.backend._keepalive()
        self.assertEqual(server.commands()[-1], "NOOP")
        self.assertEqual(self.events, [])
        server.errors["NOOP"] = ftplib.error_perm("500 NOOP not understood")
        session.last_used -= 3600
        self.backend._keepalive()                     # alive, just odd
        self.assertTrue(self.backend.is_connected)
        server.errors["NOOP"] = ConnectionResetError(104, "Connection reset by peer")
        session.last_used -= 3600
        with self.assertLogs("ftptus.ftp", "WARNING"):
            self.backend._keepalive()
        self.assertEqual([e[0] for e in self.events], ["lost"])
        self.backend._keepalive()                     # nothing left to keep alive
        self.assertEqual(len(self.events), 1)

    def test_disconnect(self):
        server = self.connected(FakeServer())
        del self.events[:]
        self.backend._disconnect()
        self.assertEqual(self.events, [("disconnected",)])
        self.assertIn("QUIT", server.commands())
        self.assertFalse(self.backend.is_connected)
        self.assertEqual((self.backend.root_path, self.backend.auth_mode), ("", ""))

    def test_a_disconnect_followed_by_a_connect_says_nothing(self):
        # Change… disconnects and connects at once: "disconnected" would
        # arrive after the window already shows "Connecting…".
        server = self.connected(FakeServer())
        del self.events[:]
        gen = self.backend._gen = self.backend._gen + 1
        self.backend._gen += 1                       # the connect that followed
        self.backend._disconnect(gen)
        self.assertEqual(self.events, [])
        self.assertIn("QUIT", server.commands())
        self.assertFalse(self.backend.is_connected)


# ---- sizes -------------------------------------------------------------------------------------------
class WalkSizeTest(BackendTestBase):
    def session(self, tree, **kw):
        server = self.use(FakeServer(tree, **kw))
        return server, ftp_mod._open_session(self.settings(), "pw")

    def test_links_are_never_followed_or_counted(self):
        tree = {"/r": [("a", "f", 10), ("sub", "d", 0), ("loop", "l", 0), ("bad\x1bx", "f", 99)],
                "/r/sub": [("b", "f", 5), ("up", "l", 0)]}
        server, session = self.session(tree, links={"/r/loop": ("d", 0)})
        with self.assertLogs("ftptus.ftp", "WARNING"):
            self.assertEqual(_walk_size(session, "/r/"), 15)
        self.assertEqual([c for c in server.commands() if c.startswith("MLSD")], ["MLSD /r", "MLSD /r/sub"])

    def test_top_level_file_and_missing_path(self):
        _, session = self.session({"/r": [("a", "f", 10)]})
        self.assertEqual(_walk_size(session, "/r/a"), 10)
        with self.assertRaises(ftplib.error_perm):
            _walk_size(session, "/nope")

    def test_unreadable_folder_counts_as_empty_but_a_lost_link_fails(self):
        server, session = self.session({"/r": [("a", "f", 1), ("locked", "d", 0), ("gone", "d", 0)],
                                        "/r/locked": [], "/r/gone": []})
        server.errors["MLSD /r/locked"] = ftplib.error_perm("550 Permission denied")
        server.errors["MLSD /r/gone"] = ftplib.error_temp("450 No such directory")
        self.assertEqual(_walk_size(session, "/r"), 1)
        server.errors["MLSD /r/gone"] = EOFError()
        with self.assertRaises(EOFError):
            _walk_size(session, "/r")

    def test_entry_and_time_caps(self):
        _, session = self.session(lambda p: [("d", "d", 0), ("f", "f", 1)])
        with self.assertRaisesRegex(SizeLimitError, "too many items"):
            _walk_size(session, "/r", max_entries=50)
        with self.assertRaisesRegex(SizeLimitError, "longer than"):
            _walk_size(session, "/r", time_limit=0.05)
        with mock.patch.object(ftp_mod, "_SIZE_PATH_BUDGET", 200), \
                self.assertRaisesRegex(SizeLimitError, "nested folders"):
            _walk_size(session, "/r")

    def test_duplicate_folder_names_do_not_multiply_the_walk(self):
        raw = {"MLSD /r": mlsd(("sub", "d", 0)) + mlsd(("sub", "d", 0))}
        server, session = self.session({"/r": [("sub", "d", 0)], "/r/sub": [("f", "f", 4)]})
        server.raw.update(raw)
        with self.assertLogs("ftptus.ftp", "WARNING"):
            self.assertEqual(_walk_size(session, "/r"), 4)


class BackendSizeTest(BackendTestBase):
    def test_size_on_a_second_connection_and_its_failures(self):
        server = self.use(FakeServer({"/home/u": [], "/r": [("a", "f", 6_228_676_078)]}))
        self.connect()
        del self.events[:]
        self.backend._recursive_size("/r")
        self.assertEqual(self.events, [("size", "/r", 6_228_676_078)])   # over 2 GiB, intact
        self.assertIsInstance(self.events[0][2], int)
        self.assertEqual(server.commands().count("USER u"), 2)
        self.backend._recursive_size("/r")                              # the connection is reused
        self.assertEqual(server.commands().count("USER u"), 2)
        self.assertEqual(self.backend._sizing, set())

        del self.events[:]
        self.backend._recursive_size("/gone")
        self.assertEqual(self.events, [("size_failed", "/gone", "No such directory: /gone")])

        with mock.patch.object(ftp_mod, "_walk_size",
                               side_effect=SizeLimitError("too many items to measure")), \
                self.assertLogs("ftptus.ftp", "WARNING"):
            self.backend._recursive_size("/r")
        self.assertEqual(self.events[-1], ("size_failed", "/r", "too many items to measure"))

    def test_no_second_connection_measures_on_the_browse_one(self):
        server = self.use(FakeServer({"/home/u": [], "/r": [("a", "f", 3)]}))
        self.connect()
        real = ftp_mod._open_session

        def one_connection(*a, **kw):
            raise ftp_mod._ConnectError("other", "The server didn't accept the connection: "
                                                 "421 Too many connections")
        submitted = []
        with mock.patch.object(ftp_mod, "_open_session", one_connection), \
                mock.patch.object(self.backend._browse, "submit", submitted.append):
            del self.events[:]
            self.backend._sizing.add("/r")
            self.backend._recursive_size("/r")
        self.assertEqual(self.events, [])
        self.assertEqual(len(submitted), 1)
        submitted[0]()                                   # what the browse thread would run
        self.assertEqual(self.events, [("size", "/r", 3)])
        self.assertEqual(self.backend._sizing, set())
        self.assertIs(ftp_mod._open_session, real)
        self.assertEqual(server.commands().count("USER u"), 1)

    def test_the_size_connection_is_kept_alive_then_closed_and_replaced_when_dead(self):
        server = self.use(FakeServer({"/home/u": [], "/r": [("a", "f", 3)]}))
        self.connect()
        self.backend._recursive_size("/r")
        session = self.backend._size_session
        # Idle, but a size was asked for recently: a NOOP keeps it open.
        session.last_used -= 3600
        del server.log[:]
        self.backend._size_idle()
        self.assertEqual(server.commands(), ["NOOP"])
        self.assertIs(self.backend._size_session, session)
        self.backend._size_idle()                         # just kept alive: nothing to do
        self.assertEqual(server.commands(), ["NOOP"])
        # A minute after the last size: closed.
        session.last_asked -= 3600
        self.backend._size_idle()
        self.assertIsNone(self.backend._size_session)
        self.assertIn("QUIT", server.commands())

        # A kept connection the server dropped meanwhile: one new login, and
        # the size is still answered (it used to fail with "lost").
        self.backend._recursive_size("/r")
        dead = self.backend._size_session

        def gone(path):
            raise EOFError()
        dead.ftp.cwd = gone
        logins = server.commands().count("USER u")
        del self.events[:]
        with self.assertLogs("ftptus.ftp", "INFO"):
            self.backend._recursive_size("/r")
        self.assertEqual(self.events, [("size", "/r", 3)])
        self.assertEqual(server.commands().count("USER u"), logins + 1)
        self.assertIsNot(self.backend._size_session, dead)

    def test_a_busy_server_at_the_second_login_measures_on_the_browse_one(self):
        server = self.use(FakeServer({"/home/u": [], "/r": [("a", "f", 3)]}))
        self.connect()
        server.errors["PASS pw"] = ftplib.error_perm("530 Too many connections (2) from this IP")
        submitted = []
        with mock.patch.object(self.backend._browse, "submit", submitted.append):
            del self.events[:]
            self.backend._sizing.add("/r")
            self.backend._recursive_size("/r")
        self.assertEqual((self.events, len(submitted)), ([], 1))
        submitted[0]()
        self.assertEqual(self.events, [("size", "/r", 3)])

    def test_not_connected(self):
        self.backend._recursive_size("/r")
        self.assertEqual(self.events, [("size_failed", "/r", "Not connected.")])


# ---- threads: the real workers ------------------------------------------------------------------------
def wait_for(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("timed out")


class ThreadedBackendTest(BackendTestBase):
    def test_browsing_carries_on_while_a_size_is_measured(self):
        server = self.use(FakeServer({"/home/u": [], "/slow": [("f", "f", 3)], "/r": [("a", "f", 1)]}))
        started, release = threading.Event(), threading.Event()
        real = ftp_mod._walk_size

        def slow(session, path, **kw):
            started.set()
            release.wait(5)
            return real(session, path, **kw)

        self.backend.connect(self.settings(), "pw")
        wait_for(lambda: self.events)
        self.assertEqual(self.events[0][0], "connected")
        with mock.patch.object(ftp_mod, "_walk_size", slow):
            self.backend.recursive_size("/slow")
            self.backend.recursive_size("/slow")          # deduplicated
            self.assertTrue(started.wait(5))
            self.backend.list_dir("/r", True)
            wait_for(lambda: any(e[0] == "listing" for e in self.events))
            self.assertFalse(any(e[0] == "size" for e in self.events))
            release.set()
            wait_for(lambda: any(e[0] == "size" for e in self.events))
            time.sleep(0.05)
            QCoreApplication.processEvents()
        self.assertEqual([e for e in self.events if e[0] == "size"], [("size", "/slow", 3)])
        self.assertEqual(server.commands().count("USER u"), 2)

    def test_keepalive_and_idle_size_connection(self):
        server = self.use(FakeServer({"/home/u": [], "/r": [("a", "f", 1)]}))
        with mock.patch.object(ftp_mod, "KEEPALIVE", 0.05), \
                mock.patch.object(ftp_mod, "SIZE_IDLE_CLOSE", 0.05):
            self.backend.connect(self.settings(), "pw")
            wait_for(lambda: self.events)
            wait_for(lambda: "NOOP" in server.commands())
            self.backend.recursive_size("/r")
            wait_for(lambda: any(e[0] == "size" for e in self.events))
            wait_for(lambda: self.backend._size_session is None)
        self.assertGreaterEqual(server.commands().count("QUIT"), 1)

    def test_disconnect_and_shutdown(self):
        self.use(FakeServer())
        self.backend.connect(self.settings(), "pw")
        wait_for(lambda: self.events)
        self.backend.disconnect()
        wait_for(lambda: ("disconnected",) in self.events)
        self.assertFalse(self.backend.is_connected)
        self.backend.shutdown()
        self.backend.shutdown()
        self.assertFalse(self.backend._browse.alive)
        self.assertFalse(self.backend._sizer.alive)
        self.backend.list_dir("/x")                       # ignored after shutdown, no error

    def test_connect_cuts_a_stuck_listing(self):
        server = self.use(FakeServer({"/home/u": [], "/r": [("a", "f", 1)]}, chunk=1))
        server.data_delay = 0.05
        self.backend.connect(self.settings(), "pw")
        wait_for(lambda: self.events)
        self.backend.list_dir("/r", True)
        time.sleep(0.05)
        server.data_delay = 0
        self.backend.connect(self.settings(), "pw")
        wait_for(lambda: len([e for e in self.events if e[0] == "connected"]) == 2, timeout=10)
        self.assertNotIn("lost", [e[0] for e in self.events])


# ---- the same interface as SftpBackend ------------------------------------------------------------------
def signals(cls) -> set[str]:
    meta = cls.staticMetaObject
    return {bytes(meta.method(i).methodSignature()).decode()
            for i in range(meta.methodOffset(), meta.methodCount())
            if meta.method(i).methodType() == QMetaMethod.MethodType.Signal}


class InterfaceTest(unittest.TestCase):
    def test_same_signals(self):
        self.assertEqual(signals(FtpBackend), signals(SftpBackend))
        self.assertIn("size_ready(QString,PyObject)", signals(FtpBackend))

    def test_same_public_methods_and_properties(self):
        def public(cls):
            return {n for n in vars(cls) if not n.startswith("_")}
        self.assertLessEqual(public(SftpBackend), public(FtpBackend))
        self.assertEqual(public(FtpBackend) - public(SftpBackend), {"certificate"})


if __name__ == "__main__":
    unittest.main()
