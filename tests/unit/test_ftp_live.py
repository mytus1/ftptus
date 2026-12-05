"""FtpBackend and certs.fetch against real FTP servers on 127.0.0.1.

The servers are pyftpdlib (plain FTP, FTPS with AUTH TLS, FTPS with implicit
TLS), each on a random port in its own thread, serving a temporary folder
with certificates made here.  Nothing leaves the machine.

pyftpdlib (python-pyftpdlib) and pyOpenSSL (python-pyopenssl, for its TLS
handler) are optional: without them every test here is skipped, so the rest
of the suite and the package build still pass.
"""
from __future__ import annotations

import datetime as dt
import ipaddress
import logging
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication

from ftptus import certs
from ftptus import ftp as ftp_mod
from ftptus.config import Settings
from ftptus.ftp import FtpBackend

APP = QCoreApplication.instance() or QCoreApplication([])

try:
    from pyftpdlib.authorizers import DummyAuthorizer
    from pyftpdlib.handlers import FTPHandler
    from pyftpdlib.ioloop import IOLoop
    from pyftpdlib.servers import FTPServer
except ImportError:
    FTPD = None
else:
    FTPD = True
    # pyftpdlib configures logging to stderr (and changes global logging
    # settings) on first use unless its logger already has a handler.
    _ftpd_log = logging.getLogger("pyftpdlib")
    _ftpd_log.addHandler(logging.NullHandler())
    _ftpd_log.setLevel(logging.CRITICAL)
    _ftpd_log.propagate = False

try:
    import OpenSSL  # noqa: F401
    from OpenSSL import SSL
    from pyftpdlib.handlers import TLS_FTPHandler
except ImportError:
    TLS = None
else:
    TLS = True

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

USER, PASSWORD = "alice", "correct horse"
HOST = "127.0.0.1"


def need_ftpd(test):
    if FTPD is None:
        test.skipTest("pyftpdlib is not installed (python-pyftpdlib)")


def need_tls(test):
    need_ftpd(test)
    if TLS is None:
        test.skipTest("pyOpenSSL is not installed (python-pyopenssl)")


# ---- certificates -------------------------------------------------------------
def make_cert(folder: Path, name: str, *, cn="127.0.0.1", ips=("127.0.0.1",), dns=("localhost",),
              ca=None, days=30, is_ca=False):
    """Write <name>.pem (certificate and key) and return (path, der, key, cert)."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    issuer_name, issuer_key = (ca[3].subject, ca[2]) if ca else (subject, key)
    now = dt.datetime.now(dt.timezone.utc)
    builder = (x509.CertificateBuilder()
               .subject_name(subject).issuer_name(issuer_name)
               .public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(now - dt.timedelta(days=1))
               .not_valid_after(now + dt.timedelta(days=days)))
    alt = [x509.DNSName(d) for d in dns] + [x509.IPAddress(ipaddress.ip_address(i)) for i in ips]
    if alt:
        builder = builder.add_extension(x509.SubjectAlternativeName(alt), critical=False)
    builder = builder.add_extension(x509.BasicConstraints(ca=is_ca, path_length=None), critical=True)
    if is_ca:
        builder = builder.add_extension(
            x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                          data_encipherment=False, key_agreement=False, key_cert_sign=True,
                          crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
    builder = builder.add_extension(
        x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
    if ca:
        builder = builder.add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
            critical=False)
    cert = builder.sign(issuer_key, hashes.SHA256())
    path = folder / f"{name}.pem"
    path.write_bytes(
        cert.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()))
    return path, cert.public_bytes(serialization.Encoding.DER), key, cert


# ---- servers -------------------------------------------------------------------
class LiveServer:
    """A pyftpdlib server in a thread.  `commands` records (command, over_tls)
    for every command the server received, before it checks anything."""

    def __init__(self, kind: str, home: Path, certfile: Path | None = None,
                 tls_required: bool = True, perm: str = "elr") -> None:
        self.commands: list[tuple[str, bool]] = []
        self.args: list[str] = []               # each command's argument, in the same order
        self.data_tls: list[bool] = []
        authorizer = DummyAuthorizer()
        authorizer.add_user(USER, PASSWORD, str(home), perm=perm)
        record = self.commands
        args = self.args

        if kind == "ftp":
            base = FTPHandler
        else:
            base = TLS_FTPHandler

        def pre_process_command(handler, line, cmd, arg):
            secure = TLS is not None and isinstance(handler.socket, SSL.Connection) \
                and handler._ssl_established
            record.append((cmd, bool(secure)))
            args.append(arg if cmd != "PASS" else "")
            return base.pre_process_command(handler, line, cmd, arg)

        attrs = {"authorizer": authorizer, "auth_failed_timeout": 0, "banner": "test server",
                 "pre_process_command": pre_process_command, "timeout": 30}
        if kind != "ftp":
            attrs.update(certfile=str(certfile), ssl_context=None,
                         tls_control_required=tls_required, tls_data_required=tls_required)
        if kind == "ftps-implicit":
            def handle(handler):
                handler.secure_connection(handler.ssl_context)

            def handle_ssl_established(handler):
                TLS_FTPHandler.handle(handler)
            attrs.update(handle=handle, handle_ssl_established=handle_ssl_established)
        self.handler = type(f"Handler_{kind.replace('-', '_')}", (base,), attrs)
        self.ioloop = IOLoop()
        self.server = FTPServer((HOST, 0), self.handler, ioloop=self.ioloop)
        self.port = self.server.address[1]
        self._active = True
        self._thread = threading.Thread(target=self._run, name=f"ftpd-{kind}", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while self._active:
            self.server.serve_forever(timeout=0.02, blocking=False, handle_exit=False)
        self.server.close_all()

    def use_certificate(self, certfile: Path) -> None:
        """New connections get this certificate."""
        self.handler.certfile = self.handler.keyfile = str(certfile)
        self.handler.ssl_context = None

    def stop(self) -> None:
        if self._active:
            self._active = False
            self._thread.join(5)

    def logins(self) -> list[tuple[str, bool]]:
        return [(c, s) for c, s in self.commands if c in ("USER", "PASS")]


def wait_for(events: list, predicate, timeout: float = 15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        for event in list(events):
            if predicate(event):
                return event
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting; events so far: {events!r}")


def first(kinds):
    kinds = set(kinds)
    return lambda e: e[0] in kinds


class LiveTestCase(unittest.TestCase):
    """A temporary home folder, certificates, a private trust store, and a
    backend whose signals are recorded in self.events."""

    tls = False

    def setUp(self):
        need_tls(self) if self.tls else need_ftpd(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.home = self.tmp / "home"
        (self.home / "data" / "sub" / "deeper").mkdir(parents=True)
        (self.home / "data" / "a.bin").write_bytes(b"x" * 1000)
        (self.home / "data" / "sub" / "b.bin").write_bytes(b"y" * 2345)
        (self.home / "data" / "sub" / "deeper" / "c.bin").write_bytes(b"z" * 10)
        (self.home / "readme.txt").write_bytes(b"hello")
        (self.home / "esc\x1b[31m.txt").write_bytes(b"!")
        (self.home / "big").mkdir()
        os.symlink("data", self.home / "link_to_data")
        os.symlink("readme.txt", self.home / "link_to_readme")
        self.store = mock.patch.object(certs, "STORE", self.tmp / "trusted.json")
        self.store.start()
        self.addCleanup(self.store.stop)
        self.events: list[tuple] = []
        self.backend = self.new_backend(self.events)

    def new_backend(self, events):
        b = FtpBackend()
        self.addCleanup(b.shutdown)
        b.connected.connect(lambda mode: events.append(("connected", mode, b.root_path)))
        b.connect_failed.connect(lambda kind, msg: events.append(("failed", kind, msg)))
        b.disconnected.connect(lambda: events.append(("disconnected",)))
        b.listing_ready.connect(lambda listing: events.append(("listing", listing)))
        b.listing_failed.connect(lambda path, msg: events.append(("listing_failed", path, msg)))
        b.size_ready.connect(lambda path, n: events.append(("size", path, n)))
        b.size_failed.connect(lambda path, msg: events.append(("size_failed", path, msg)))
        b.connection_lost.connect(lambda msg: events.append(("lost", msg)))
        b.file_op_done.connect(lambda op, paths, msg: events.append(("op", op, paths, msg)))
        return b

    def start(self, kind, certfile=None, **kw) -> LiveServer:
        server = LiveServer(kind, self.home, certfile, **kw)
        self.addCleanup(server.stop)
        return server

    def settings(self, server, protocol, **kw) -> Settings:
        return Settings(protocol=protocol, host=HOST, port=server.port, user=USER, **kw)

    def connect(self, server, protocol, password=PASSWORD, backend=None, events=None, **kw):
        backend = backend or self.backend
        events = self.events if events is None else events
        del events[:]
        backend.connect(self.settings(server, protocol, **kw), password)
        return wait_for(events, first(("connected", "failed")))

    def listing(self, path, refresh=True):
        del self.events[:]
        self.backend.list_dir(path, refresh)
        event = wait_for(self.events, first(("listing", "listing_failed")))
        self.assertEqual(event[0], "listing", event)
        return event[1]

    def size(self, path):
        del self.events[:]
        self.backend.recursive_size(path)
        return wait_for(self.events, first(("size", "size_failed")))

    def check_tree(self, listing):
        names = {e.name: e for e in listing.entries}
        self.assertNotIn("esc\x1b[31m.txt", names)          # unsafe: left out
        self.assertEqual(names["readme.txt"].size, 5)
        self.assertFalse(names["readme.txt"].is_dir)
        self.assertTrue(names["data"].is_dir)
        self.assertTrue(names["link_to_data"].is_dir)       # a link to a folder acts as one
        self.assertFalse(names["link_to_readme"].is_dir)
        self.assertEqual(names["link_to_readme"].size, 5)
        self.assertGreater(names["readme.txt"].mtime, 1e9)
        for e in listing.entries:
            self.assertEqual(e.path, f"{listing.path.rstrip('/')}/{e.name}")


# ---- plain FTP -------------------------------------------------------------------
class PlainFtpTest(LiveTestCase):
    def test_connect_home_listing_and_size(self):
        server = self.start("ftp")
        event = self.connect(server, "ftp")
        self.assertEqual(event, ("connected", "Connected via FTP (not encrypted)", "/"))
        self.assertTrue(self.backend.is_connected)
        with self.assertLogs("ftptus.ftp", "WARNING") as logs:
            listing = self.listing("/")
        self.assertIn("unsafe", "\n".join(logs.output))
        self.assertEqual(listing.path, "/")
        self.check_tree(listing)
        self.assertEqual(self.size("/data"), ("size", "/data", 3355))
        self.assertEqual(self.size("/readme.txt"), ("size", "/readme.txt", 5))
        self.assertIs(self.backend.cached("/"), listing)

    def test_fewer_round_trips_still_work_with_a_real_server(self):
        # The listing command goes out while the data connection is made,
        # and TYPE I waits for the first SIZE.
        server = self.start("ftp")
        self.connect(server, "ftp")
        self.assertNotIn("TYPE", [c for c, _ in server.commands])
        for _ in range(3):
            with self.assertLogs("ftptus.ftp", "WARNING"):
                self.check_tree(self.listing("/"))
            self.assertEqual({e.name for e in self.listing("/data").entries}, {"a.bin", "sub"})
        self.assertTrue(self.backend._session.ftp.pipeline_data)
        self.assertTrue(self.backend._pipeline_data)
        self.assertNotIn("TYPE", [c for c, _ in server.commands])
        self.assertEqual(self.size("/readme.txt"), ("size", "/readme.txt", 5))
        commands = [c for c, _ in server.commands]
        self.assertEqual(commands.count("TYPE"), 1)         # once, for the first SIZE
        self.assertLess(commands.index("TYPE"), commands.index("SIZE"))

    def test_list_fallback_parses_ls_output_and_classifies_links(self):
        server = self.start("ftp")
        real_setup = ftp_mod._Session.setup

        def without_mlsd(session):          # as with a server that has no MLSD
            real_setup(session)
            session.mlsd = False

        with mock.patch.object(ftp_mod._Session, "setup", without_mlsd):
            self.connect(server, "ftp")
            with self.assertLogs("ftptus.ftp", "WARNING"):
                listing = self.listing("/")
            self.check_tree(listing)
            names = {e.name: e for e in listing.entries}
            self.assertTrue(names["link_to_data"].is_link)
            self.assertTrue(names["link_to_readme"].is_link)
            with self.assertLogs("ftptus.ftp", "WARNING"):      # the unsafe name again
                # Links aren't followed, and the unsafe name is left out as in the browser.
                self.assertEqual(self.size("/"), ("size", "/", 3355 + 5))
        self.assertIn(("LIST", False), server.commands)
        self.assertNotIn(("MLSD", False), server.commands)

    def test_configured_start_folder_and_missing_folder(self):
        server = self.start("ftp")
        event = self.connect(server, "ftp", remote_root="/data/")
        self.assertEqual(event[2], "/data")
        self.assertEqual({e.name for e in self.listing("/data").entries}, {"a.bin", "sub"})
        del self.events[:]
        self.backend.list_dir("/nope", True)
        event = wait_for(self.events, first(("listing", "listing_failed")))
        self.assertEqual(event[0], "listing_failed")
        self.assertIn("no such", event[2].lower())

    def test_wrong_password_is_an_auth_failure(self):
        server = self.start("ftp")
        event = self.connect(server, "ftp", password="wrong")
        self.assertEqual(event[:2], ("failed", "auth"))
        event = self.connect(server, "ftp", password=None)
        self.assertEqual(event[:2], ("failed", "auth"))
        self.assertEqual(server.logins(), [("USER", False), ("PASS", False)])   # none sent without one

    def test_disconnect_and_shutdown(self):
        server = self.start("ftp")
        self.connect(server, "ftp")
        self.backend.disconnect()
        wait_for(self.events, first(("disconnected",)))
        self.assertFalse(self.backend.is_connected)
        self.assertEqual(self.backend.root_path, "")
        self.assertIn(("QUIT", False), server.commands)
        self.backend.shutdown()
        self.backend.shutdown()
        self.assertFalse(self.backend._browse.alive)
        self.assertFalse(self.backend._sizer.alive)

    def test_connection_lost_once_when_the_server_goes_away(self):
        server = self.start("ftp")
        self.connect(server, "ftp")
        server.stop()
        del self.events[:]
        with self.assertLogs("ftptus.ftp", "WARNING"):
            self.backend.list_dir("/data", True)
            wait_for(self.events, first(("lost",)))
            time.sleep(0.3)
            QCoreApplication.processEvents()
        kinds = [e[0] for e in self.events]
        self.assertEqual(kinds.count("lost"), 1, self.events)
        self.assertIn("listing_failed", kinds)
        self.assertFalse(self.backend.is_connected)

    def test_idle_keepalive_notices_a_dead_server(self):
        server = self.start("ftp")
        with mock.patch.object(ftp_mod, "KEEPALIVE", 0.3):
            self.connect(server, "ftp")
            wait_for([0], lambda _: ("NOOP", False) in server.commands, timeout=5)
            server.stop()
            del self.events[:]
            with self.assertLogs("ftptus.ftp", "WARNING"):
                wait_for(self.events, first(("lost",)), timeout=10)
                time.sleep(1.0)
                QCoreApplication.processEvents()
        self.assertEqual([e[0] for e in self.events], ["lost"])

    def test_browsing_carries_on_while_a_folder_is_measured(self):
        server = self.start("ftp")
        self.connect(server, "ftp")
        started = threading.Event()
        release = threading.Event()
        real = ftp_mod._walk_size

        def slow_walk(session, path, **kw):
            started.set()
            release.wait(10)
            return real(session, path, **kw)

        with mock.patch.object(ftp_mod, "_walk_size", slow_walk):
            del self.events[:]
            self.backend.recursive_size("/data")
            self.backend.recursive_size("/data")      # deduplicated
            self.assertTrue(started.wait(10))
            listing = self.listing("/data")           # answered while the walk waits
            self.assertEqual({e.name for e in listing.entries}, {"a.bin", "sub"})
            release.set()
            wait_for(self.events, first(("size",)))
            time.sleep(0.2)
            QCoreApplication.processEvents()
        self.assertEqual([e for e in self.events if e[0] == "size"], [("size", "/data", 3355)])
        self.assertEqual(sum(1 for c, _ in server.commands if c == "USER"), 2)   # two connections

    def test_ftps_against_a_plain_server_never_sends_the_password(self):
        server = self.start("ftp")
        event = self.connect(server, "ftps")
        self.assertEqual(event[:2], ("failed", "other"))
        self.assertIn("AUTH TLS", event[2])
        self.assertEqual(server.logins(), [])

    def test_fetch_from_a_server_without_tls(self):
        server = self.start("ftp")
        with self.assertRaisesRegex(RuntimeError, "doesn't support FTPS"):
            certs.fetch(HOST, server.port, implicit=False, timeout=5)
        with self.assertRaisesRegex(RuntimeError, "Couldn't reach|didn't start"):
            certs.fetch(HOST, server.port, implicit=True, timeout=3)


# ---- FTPS ---------------------------------------------------------------------------
class FtpsTest(LiveTestCase):
    tls = True

    def setUp(self):
        super().setUp()
        self.cert, self.der, _, _ = make_cert(self.tmp, "server")
        self.other, self.other_der, _, _ = make_cert(self.tmp, "other")

    def check_secure_logins(self, server):
        logins = server.logins()
        self.assertTrue(logins)
        self.assertTrue(all(secure for _, secure in logins), server.commands)

    def test_unknown_self_signed_certificate_then_trusted_then_changed(self):
        server = self.start("ftps", self.cert)
        event = self.connect(server, "ftps")
        self.assertEqual(event[:2], ("failed", "cert"))
        self.assertIn("self-signed", event[2])
        self.assertEqual(server.logins(), [])                 # decided before USER/PASS
        info = self.backend.certificate
        self.assertEqual(info.der, self.der)

        fetched = certs.fetch(HOST, server.port, implicit=False, timeout=5)
        self.assertEqual(fetched.der, self.der)
        self.assertFalse(fetched.trusted_by_system)
        self.assertTrue(fetched.hostname_ok)
        self.assertEqual(fetched.problems, [certs.SELF_SIGNED])
        self.assertEqual(server.logins(), [])

        certs.trust(HOST, server.port, fetched.der)
        event = self.connect(server, "ftps")
        self.assertEqual(event, ("connected", "Connected via FTPS", "/"))
        self.check_secure_logins(server)
        with self.assertLogs("ftptus.ftp", "WARNING"):
            self.check_tree(self.listing("/"))
        self.assertTrue(self.backend._session.ftp.data_session_reused)
        self.assertTrue(self.backend._session.ftp.pipeline_data)   # MLSD went out early, fine
        self.assertEqual(self.size("/data"), ("size", "/data", 3355))

        self.backend.disconnect()
        wait_for(self.events, first(("disconnected",)))
        server.use_certificate(self.other)
        del server.commands[:]
        event = self.connect(server, "ftps")
        self.assertEqual(event[:2], ("failed", "cert"))
        self.assertIn("different from the certificate you trusted before", event[2])
        self.assertTrue(self.backend.certificate.changed)
        self.assertEqual(server.logins(), [])

    def test_implicit_tls(self):
        server = self.start("ftps-implicit", self.cert)
        event = self.connect(server, "ftps-implicit")
        self.assertEqual(event[:2], ("failed", "cert"))
        self.assertEqual(server.logins(), [])
        fetched = certs.fetch(HOST, server.port, implicit=True, timeout=5)
        self.assertEqual(fetched.der, self.der)
        certs.trust(HOST, server.port, fetched.der)
        event = self.connect(server, "ftps-implicit")
        self.assertEqual(event, ("connected", "Connected via FTPS (implicit TLS)", "/"))
        self.check_secure_logins(server)
        self.assertNotIn("AUTH", [c for c, _ in server.commands])
        with self.assertLogs("ftptus.ftp", "WARNING"):
            self.check_tree(self.listing("/"))
        self.assertEqual(self.size("/data"), ("size", "/data", 3355))

    def test_wrong_password_over_tls(self):
        server = self.start("ftps", self.cert)
        certs.trust(HOST, server.port, self.der)
        event = self.connect(server, "ftps", password="wrong")
        self.assertEqual(event[:2], ("failed", "auth"))
        self.check_secure_logins(server)

    def test_certificate_from_a_trusted_authority_needs_no_question(self):
        ca = make_cert(self.tmp, "ca", cn="Throwaway Test CA", ips=(), dns=(), is_ca=True, days=60)
        leaf, leaf_der, _, _ = make_cert(self.tmp, "leaf", ca=ca)
        wrong, _, _, _ = make_cert(self.tmp, "wrong", cn="other.example", ips=(),
                                   dns=("other.example",), ca=ca)
        real = certs.verifying_context

        def with_test_ca():
            ctx = real()
            ctx.load_verify_locations(cadata=ca[1])
            return ctx

        server = self.start("ftps", leaf)
        with mock.patch.object(certs, "verifying_context", with_test_ca):
            event = self.connect(server, "ftps")
            self.assertEqual(event[:2], ("connected", "Connected via FTPS"))
            self.assertIsNone(certs.pinned(HOST, server.port))
            with self.assertLogs("ftptus.ftp", "WARNING"):
                self.check_tree(self.listing("/"))
            fetched = certs.fetch(HOST, server.port, implicit=False, timeout=5)
            self.assertTrue(fetched.trusted_by_system and fetched.hostname_ok)
            self.assertEqual(fetched.problems, [])

            self.backend.disconnect()
            wait_for(self.events, first(("disconnected",)))
            server.use_certificate(wrong)
            event = self.connect(server, "ftps")
            self.assertEqual(event[:2], ("failed", "cert"))
            self.assertIn("issued for other.example, not 127.0.0.1", event[2])
            self.assertNotIn("self-signed", event[2])

        # Without the test CA it is an unknown authority.
        server.use_certificate(leaf)
        del server.commands[:]
        event = self.connect(server, "ftps")
        self.assertEqual(event[:2], ("failed", "cert"))
        self.assertIn("Throwaway Test CA, which isn't a certificate authority this computer trusts",
                      event[2])
        self.assertEqual(server.logins(), [])

    def test_plain_ftp_to_a_server_that_requires_tls(self):
        server = self.start("ftps", self.cert)
        event = self.connect(server, "ftp")
        self.assertEqual(event[:2], ("failed", "other"))
        self.assertIn("encrypted", event[2])

    def test_connection_lost_over_tls(self):
        server = self.start("ftps", self.cert)
        certs.trust(HOST, server.port, self.der)
        self.connect(server, "ftps")
        server.stop()
        del self.events[:]
        with self.assertLogs("ftptus.ftp", "WARNING"):
            self.backend.list_dir("/data", True)
            wait_for(self.events, first(("lost",)))
            time.sleep(0.3)
            QCoreApplication.processEvents()
        self.assertEqual([e[0] for e in self.events].count("lost"), 1)


# ---- new folder, rename, delete ---------------------------------------------------------
WRITE = "elradfmwMT"        # pyftpdlib: the account may change things
# Names a filesystem allows and FTP can carry (a line break it can't).
HOSTILE = ["esc\x1b[31m.txt", "bell\x07", "tab\tname", "rtl‮gpj.exe", " leading space"]


class FileOpsTest(LiveTestCase):
    """make_folder, rename and delete against pyftpdlib, which reports a
    link to a folder as type=dir in MLSD (it follows links there) and
    leaves broken links out: only LIST shows them as links."""

    protocol = "ftp"

    def setUp(self):
        super().setUp()
        keep = self.home / "keep"
        (keep / "precious-dir").mkdir(parents=True)
        (keep / "precious.txt").write_bytes(b"keep me")
        (keep / "precious-dir" / "inner.txt").write_bytes(b"keep me too")
        doomed = self.doomed = self.home / "doomed"
        (doomed / "sub" / "deeper").mkdir(parents=True)
        (doomed / "sub" / "deeper" / "c.bin").write_bytes(b"c" * 10)
        (doomed / "a.bin").write_bytes(b"a")
        for name in HOSTILE:
            (doomed / name).write_bytes(b"!")
            (doomed / "sub" / name).mkdir()
            (doomed / "sub" / name / "x").write_bytes(b"x")
        os.symlink("../keep/precious.txt", doomed / "link-to-file")
        os.symlink("../../keep/precious-dir", doomed / "sub" / "link-to-dir")
        os.symlink("nowhere", doomed / "broken")
        self.server = self.start_server()
        event = self.connect(self.server, self.protocol)
        self.assertEqual(event[0], "connected", event)

    def start_server(self):
        return self.start("ftp", perm=WRITE)

    def op(self, call, *args, timeout=20):
        del self.events[:]
        getattr(self.backend, call)(*args)
        return wait_for(self.events, first(("op",)), timeout)[1:]

    def test_make_folder(self):
        self.listing("/")
        self.assertIsNotNone(self.backend.cached("/"))
        self.assertEqual(self.op("make_folder", "/New folder"), ("mkdir", ["/New folder"], ""))
        self.assertTrue((self.home / "New folder").is_dir())
        self.assertIsNone(self.backend.cached("/"))
        self.assertEqual(self.op("make_folder", "/data/inside")[2], "")
        self.assertTrue((self.home / "data" / "inside").is_dir())
        self.assertEqual(self.op("make_folder", "/New folder")[2],
                         "There's already something called “New folder” in /.")
        self.assertIn("already something called “readme.txt”",
                      self.op("make_folder", "/readme.txt")[2])
        self.assertEqual((self.home / "readme.txt").read_bytes(), b"hello")
        self.assertIn("already something called “broken”",
                      self.op("make_folder", "/doomed/broken")[2])         # a dangling link
        self.assertIn("isn't on the server any more", self.op("make_folder", "/no/such")[2])
        self.assertIn("can't be changed", self.op("make_folder", "/")[2])
        self.assertIn("can't use", self.op("make_folder", "/bad\r\nDELE readme.txt")[2])
        self.assertIn("ends with a space", self.op("make_folder", "/trailing ")[2])
        self.assertTrue((self.home / "readme.txt").exists())

    def test_rename_a_file_and_a_folder(self):
        self.assertEqual(self.op("rename", "/readme.txt", "read me.md"),
                         ("rename", ["/readme.txt", "/read me.md"], ""))
        self.assertEqual((self.home / "read me.md").read_bytes(), b"hello")
        self.listing("/data/sub")
        self.assertEqual(self.op("rename", "/data", "Data 2")[2], "")
        self.assertTrue((self.home / "Data 2" / "sub" / "b.bin").is_file())
        self.assertIsNone(self.backend.cached("/data/sub"))
        # RNTO would replace these on pyftpdlib: refused before it is sent
        (self.home / "other.txt").write_bytes(b"other")
        for taken in ("read me.md", "Data 2", "keep"):
            with self.subTest(taken=taken):
                self.assertEqual(self.op("rename", "/other.txt", taken)[2],
                                 f"There's already something called “{taken}” in /.")
        self.assertIn("already something called “broken”",
                      self.op("rename", "/doomed/a.bin", "broken")[2])
        self.assertTrue(os.path.islink(self.doomed / "broken"))
        self.assertEqual((self.home / "other.txt").read_bytes(), b"other")
        self.assertEqual((self.home / "read me.md").read_bytes(), b"hello")
        self.assertIn("isn't on the server any more", self.op("rename", "/gone", "x")[2])
        self.assertIn("can't contain “/”", self.op("rename", "/other.txt", "../x")[2])
        self.assertIn("hidden characters", self.op("rename", "/other.txt", "a\r\nDELE b")[2])
        self.assertIn("RNTO", [c for c, _ in self.server.commands])
        self.assertEqual(self.op("rename", "/other.txt", "other.txt")[2], "")    # unchanged

    def test_delete_a_tree_with_hostile_names_and_links_outside_it(self):
        self.listing("/")
        self.listing("/doomed")
        self.assertEqual(self.op("delete", ["/doomed"]), ("delete", ["/doomed"], ""))
        self.assertFalse(os.path.lexists(self.doomed))
        keep = self.home / "keep"
        self.assertEqual((keep / "precious.txt").read_bytes(), b"keep me")
        self.assertEqual((keep / "precious-dir" / "inner.txt").read_bytes(), b"keep me too")
        self.assertIsNone(self.backend.cached("/"))
        self.assertIsNone(self.backend.cached("/doomed"))
        # The link MLSD called a folder was never gone into, only removed.
        named = [(c, a) for (c, _), a in zip(self.server.commands, self.server.args)
                 if a.startswith("/doomed/sub/link-to-dir")]
        self.assertEqual(named, [("DELE", "/doomed/sub/link-to-dir")])

    def test_delete_links_files_and_several_at_once(self):
        # MLSD calls this link a folder; it goes as a link, its target stays
        self.assertEqual(self.op("delete", ["/doomed/sub/link-to-dir"])[2], "")
        self.assertFalse(os.path.lexists(self.doomed / "sub" / "link-to-dir"))
        self.assertTrue((self.home / "keep" / "precious-dir" / "inner.txt").is_file())
        self.assertEqual(self.op("delete", ["/link_to_data"])[2], "")
        self.assertTrue((self.home / "data" / "a.bin").is_file())
        paths = ["/doomed/sub", "/doomed/sub/deeper/c.bin", "/readme.txt"]
        self.assertEqual(self.op("delete", paths), ("delete", paths, ""))
        self.assertFalse(os.path.lexists(self.doomed / "sub"))
        self.assertFalse((self.home / "readme.txt").exists())
        self.assertTrue((self.doomed / "a.bin").exists())

    def test_delete_refuses_what_it_must_not_touch(self):
        for paths, words in ((["/"], "can't be changed"), (["data"], "can't use"),
                             (["/gone"], "isn't on the server any more"),
                             (["/data/a.bin "], "ends with a space")):
            with self.subTest(paths=paths):
                self.assertEqual(self.op("delete", paths), ("delete", paths, ANY_TEXT(words)))
        self.assertTrue((self.home / "data" / "a.bin").is_file())

    def test_delete_a_link_out_of_the_servers_root_keeps_its_target(self):
        outside = self.tmp / "outside"
        (outside / "dir").mkdir(parents=True)
        (outside / "dir" / "secret.txt").write_bytes(b"secret")
        os.symlink(outside / "dir", self.home / "escape")
        message = self.op("delete", ["/escape"])[2]
        # pyftpdlib won't touch anything that resolves outside its root
        self.assertTrue(message.startswith("Couldn't delete “escape”"), message)
        self.assertEqual((outside / "dir" / "secret.txt").read_bytes(), b"secret")

    def test_delete_caps_stop_before_anything_goes(self):
        for i in range(30):
            (self.home / "big" / f"f{i:02d}").touch()
        with mock.patch.object(ftp_mod.ops, "DELETE_MAX_ITEMS", 5):
            self.assertEqual(self.op("delete", ["/doomed"])[2],
                             "“doomed” holds more than 5 items: too many to delete from here. "
                             "Nothing was deleted.")
            self.assertIn("more than 5 items", self.op("delete", ["/big"])[2])
        with mock.patch.object(ftp_mod.ops, "DELETE_LOOK_TIME", 0):
            self.assertEqual(self.op("delete", ["/doomed"])[2],
                             "Looking through “doomed” took longer than 1 minute, so nothing "
                             "was deleted.")
        with mock.patch.object(ftp_mod.ops, "DELETE_TIME_LIMIT", 0):
            self.assertIn("Deleting took longer than 1 minute, so it stopped. Nothing was "
                          "deleted.", self.op("delete", ["/doomed"])[2])
        self.assertTrue((self.doomed / "sub" / "deeper" / "c.bin").exists())
        self.assertEqual(len(list((self.home / "big").iterdir())), 30)
        self.assertNotIn("DELE", [c for c, _ in self.server.commands])

    @unittest.skipIf(os.geteuid() == 0, "root may delete anything")
    def test_delete_stops_at_the_first_error_and_says_what_went(self):
        self.doomed.chmod(0o555)
        self.addCleanup(self.doomed.chmod, 0o755)
        paths = ["/readme.txt", "/doomed", "/data"]
        op, got, message = self.op("delete", paths)
        self.assertEqual((op, got), ("delete", paths))
        self.assertTrue(message.startswith("Couldn't delete “doomed/sub”: "), message)
        self.assertTrue(message.endswith(" 1 of the 3 items and part of “doomed” were deleted; "
                                         "the rest is still on the server."), message)
        self.assertFalse((self.home / "readme.txt").exists())
        self.assertEqual(list((self.doomed / "sub").iterdir()), [])
        self.assertTrue((self.home / "data" / "a.bin").exists())

    def test_a_name_ftp_cant_carry_stops_the_delete(self):
        bad = self.home / "bad"
        bad.mkdir()
        (bad / "fine.txt").write_bytes(b"fine")
        (bad / "nl\nname").write_bytes(b"!")
        message = self.op("delete", ["/bad"])[2]
        self.assertTrue(message.startswith("Couldn't delete “bad”"), message)
        self.assertTrue((bad / "nl\nname").exists())

    def test_deleting_carries_on_beside_browsing_and_without_a_second_connection(self):
        self.assertEqual(self.op("delete", ["/doomed/a.bin"])[2], "")
        self.assertEqual(sum(1 for c, _ in self.server.commands if c == "USER"), 2)
        self.backend._drop_size_session()
        with mock.patch.object(ftp_mod, "_open_session",
                               side_effect=ftp_mod._ConnectError("other", "421 Too many")):
            self.assertEqual(self.op("delete", ["/doomed/link-to-file"])[2], "")
        self.assertFalse(os.path.lexists(self.doomed / "link-to-file"))
        self.assertTrue((self.home / "keep" / "precious.txt").exists())
        self.assertEqual({e.name for e in self.listing("/data").entries}, {"a.bin", "sub"})


class ANY_TEXT(str):                    # noqa: N801 - reads as a matcher in assertEqual
    """Equal to any string containing it."""

    def __eq__(self, other):
        return isinstance(other, str) and str.__contains__(other, str(self))

    __hash__ = str.__hash__


class FtpsFileOpsTest(FileOpsTest):
    tls = True
    protocol = "ftps"

    def start_server(self):
        cert, der, _, _ = make_cert(self.tmp, "server")
        server = self.start("ftps", cert, perm=WRITE)
        certs.trust(HOST, server.port, der)
        return server


if __name__ == "__main__":
    unittest.main()
