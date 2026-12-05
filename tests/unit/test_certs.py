"""Certificate trust for FTPS (certs.py), with certificates made here.

Covers the plain-English problems shown in the trust dialog (self-signed,
issued for another name, expired, not yet valid, an unknown authority,
changed since it was trusted), host name matching, the trust store (atomic,
owner-only, damaged files ignored), the policy FtpBackend applies, and
fetch() against a TLS server on a socket pair: no network.
"""
from __future__ import annotations

import datetime as dt
import ipaddress
import json
import os
import socket
import ssl
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from ftptus import certs

NOW = dt.datetime(2026, 11, 26, 12, 0, tzinfo=dt.timezone.utc)


class Made:
    """A certificate made for a test: its DER, key, and PEM file (if written)."""

    def __init__(self, cert, key):
        self.cert = cert
        self.key = key
        self.der = cert.public_bytes(serialization.Encoding.DER)
        self.pem = (cert.public_bytes(serialization.Encoding.PEM)
                    + key.private_bytes(serialization.Encoding.PEM,
                                        serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))

    def write(self, folder: Path, name: str) -> Path:
        path = folder / f"{name}.pem"
        path.write_bytes(self.pem)
        return path


def make_cert(cn="ftp.example.com", *, dns=None, ips=(), issuer: Made | None = None,
              not_before=NOW - dt.timedelta(days=30), not_after=NOW + dt.timedelta(days=60),
              is_ca=False, subject_attrs=None) -> Made:
    """A certificate for `cn` (and `dns`/`ips` as subject alternative names;
    dns defaults to [cn], pass () for none), self-signed unless `issuer`."""
    key = ec.generate_private_key(ec.SECP256R1())
    attrs = subject_attrs or [x509.NameAttribute(NameOID.COMMON_NAME, cn)]
    subject = x509.Name(attrs)
    issuer_name = issuer.cert.subject if issuer else subject
    signing_key = issuer.key if issuer else key
    builder = (x509.CertificateBuilder()
               .subject_name(subject).issuer_name(issuer_name)
               .public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(not_before).not_valid_after(not_after)
               .add_extension(x509.BasicConstraints(ca=is_ca, path_length=None), critical=True))
    dns = [cn] if dns is None else list(dns)
    alt = [x509.DNSName(d) for d in dns] + [x509.IPAddress(ipaddress.ip_address(i)) for i in ips]
    if alt:
        builder = builder.add_extension(x509.SubjectAlternativeName(alt), critical=False)
    return Made(builder.sign(signing_key, hashes.SHA256()), key)


class StoreSandbox(unittest.TestCase):
    """Each test gets its own trust store file."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        patcher = mock.patch.object(certs, "STORE", self.tmp / "config" / "trusted_certificates.json")
        patcher.start()
        self.addCleanup(patcher.stop)


# ---- reading certificates -------------------------------------------------------
class DescribeTest(StoreSandbox):
    def describe(self, made, host="ftp.example.com", **kw):
        kw.setdefault("trusted_by_system", False)
        return certs.describe(host, 21, made.der, now=NOW, **kw)

    def test_fingerprints(self):
        made = make_cert()
        info = self.describe(made)
        self.assertRegex(info.sha256, r"^([0-9A-F]{2}:){31}[0-9A-F]{2}$")
        self.assertRegex(info.sha1, r"^([0-9A-F]{2}:){19}[0-9A-F]{2}$")
        self.assertEqual(info.sha256, made.cert.fingerprint(hashes.SHA256()).hex(":").upper())

    def test_self_signed(self):
        made = make_cert(dns=("ftp.example.com", "www.example.com"))
        info = self.describe(made, verify_code=18, verify_message="self-signed certificate")
        self.assertEqual(info.problems, ["It's self-signed: no certificate authority vouches for it."])
        self.assertTrue(info.self_signed)
        self.assertTrue(info.hostname_ok)
        self.assertFalse(info.trusted_by_system)
        self.assertEqual(info.subject, "ftp.example.com")
        self.assertEqual(info.issuer, "ftp.example.com")
        self.assertEqual(info.names, ["ftp.example.com", "www.example.com"])
        self.assertEqual(info.not_after, NOW + dt.timedelta(days=60))
        self.assertEqual(info.not_before, NOW - dt.timedelta(days=30))
        self.assertEqual(info.verify_message, "self-signed certificate")
        # Recognised from the certificate itself too.
        self.assertTrue(self.describe(made).self_signed)

    def test_issued_for_another_name(self):
        ca = make_cert("Throwaway CA", dns=(), is_ca=True)
        made = make_cert("other.example.com", issuer=ca)
        info = self.describe(made, trusted_by_system=True)
        self.assertFalse(info.hostname_ok)
        self.assertEqual(info.problems, ["It was issued for other.example.com, not ftp.example.com."])

    def test_many_names_are_summarised(self):
        made = make_cert("a.example", dns=("a.example", "b.example"))
        self.assertIn("issued for a.example and b.example, not ftp.example.com.",
                      self.describe(made, trusted_by_system=True).problems[0])
        made = make_cert("a.example", dns=[f"{c}.example" for c in "abcde"])
        self.assertIn("issued for a.example, b.example, c.example and 2 other names, "
                      "not ftp.example.com.", self.describe(made, trusted_by_system=True).problems[0])

    def test_expired(self):
        ca = make_cert("Throwaway CA", dns=(), is_ca=True)
        made = make_cert(issuer=ca, not_before=dt.datetime(2025, 3, 3, tzinfo=dt.timezone.utc),
                         not_after=dt.datetime(2026, 3, 3, 12, tzinfo=dt.timezone.utc))
        info = self.describe(made, verify_code=10, verify_message="certificate has expired")
        self.assertEqual(info.problems, ["It expired on 3 March 2026."])
        self.assertTrue(info.expired)

    def test_not_yet_valid(self):
        made = make_cert(not_before=dt.datetime(2027, 1, 15, tzinfo=dt.timezone.utc),
                         not_after=dt.datetime(2028, 1, 15, tzinfo=dt.timezone.utc))
        info = self.describe(made, verify_code=18)
        self.assertEqual(info.problems, [certs.SELF_SIGNED, "It isn't valid until 15 January 2027."])

    def test_unknown_authority(self):
        ca = make_cert("Throwaway CA", dns=(), is_ca=True)
        made = make_cert(issuer=ca)
        info = self.describe(made, verify_code=20,
                             verify_message="unable to get local issuer certificate")
        self.assertFalse(info.self_signed)
        self.assertEqual(info.issuer, "Throwaway CA")
        self.assertEqual(info.problems, [
            "It was issued by Throwaway CA, which isn't a certificate authority this "
            "computer trusts."])

    def test_everything_wrong_at_once(self):
        made = make_cert("box.local", not_after=dt.datetime(2026, 3, 3, tzinfo=dt.timezone.utc),
                         not_before=dt.datetime(2025, 3, 3, tzinfo=dt.timezone.utc))
        info = self.describe(made, verify_code=18)
        self.assertEqual(info.problems, [
            certs.SELF_SIGNED,
            "It was issued for box.local, not ftp.example.com.",
            "It expired on 3 March 2026."])
        message = certs.failure_message(info)
        self.assertTrue(message.startswith("The certificate of ftp.example.com isn't trusted. "))
        for problem in info.problems:
            self.assertIn(problem, message)

    def test_trusted_and_matching_has_no_problems(self):
        ca = make_cert("Throwaway CA", dns=(), is_ca=True)
        info = self.describe(make_cert(issuer=ca), trusted_by_system=True)
        self.assertEqual(info.problems, [])
        self.assertTrue(info.hostname_ok and info.trusted_by_system and not info.changed)

    def test_changed_since_trusted_comes_first(self):
        old, new = make_cert(), make_cert()
        certs.trust("ftp.example.com", 21, old.der)
        info = self.describe(new, verify_code=18)
        self.assertEqual(info.problems, [certs.CHANGED, certs.SELF_SIGNED])
        self.assertTrue(info.changed)
        self.assertEqual(info.previous_sha256, certs.fingerprint(old.der))
        self.assertFalse(self.describe(old, verify_code=18).changed)

    def test_unexplained_failure_still_says_something(self):
        ca = make_cert("Throwaway CA", dns=(), is_ca=True)
        info = self.describe(make_cert(issuer=ca), verify_code=26,
                             verify_message="unsuitable certificate purpose")
        self.assertEqual(info.problems,
                         ["This computer couldn't verify it (unsuitable certificate purpose)."])

    def test_ip_addresses(self):
        made = make_cert("box", dns=("box.example",), ips=("192.0.2.7", "2001:db8::7"))
        self.assertTrue(certs.describe("192.0.2.7", 21, made.der, trusted_by_system=True).hostname_ok)
        self.assertTrue(certs.describe("[2001:db8::7]", 21, made.der, trusted_by_system=True).hostname_ok)
        info = certs.describe("192.0.2.8", 21, made.der, trusted_by_system=True)
        self.assertFalse(info.hostname_ok)
        self.assertIn("box.example, 192.0.2.7 and 2001:db8::7", info.problems[0])

    def test_no_names_at_all(self):
        made = make_cert(dns=(), subject_attrs=[x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Acme")])
        info = self.describe(made, trusted_by_system=True)
        self.assertEqual(info.subject, "Acme")
        self.assertEqual(info.problems,
                         ["It doesn't name any server, so it can't be checked against ftp.example.com."])

    def test_hostile_names_are_cleaned_for_the_dialog(self):
        evil = "ftp.example.com\n\u202eevil\x1b[31m"
        made = make_cert(dns=(), subject_attrs=[x509.NameAttribute(NameOID.COMMON_NAME, evil)])
        info = self.describe(made, trusted_by_system=True)
        for text in [info.subject, *info.problems]:
            self.assertFalse(any(c in text for c in "\n\x1b\u202e"), repr(text))
        self.assertFalse(info.hostname_ok)
        made = make_cert(dns=["x" * 300 + ".example"])
        self.assertLessEqual(len(self.describe(made).subject), 200)

    def test_garbage_is_not_a_certificate(self):
        info = certs.describe("ftp.example.com", 21, b"\x30\x03junk", trusted_by_system=False)
        self.assertEqual(info.problems, ["It can't be read: it isn't a valid certificate."])
        self.assertEqual(info.subject, "(unreadable)")


class HostnameTest(unittest.TestCase):
    def test_rules(self):
        m = certs.hostname_matches
        self.assertTrue(m("FTP.Example.com.", ["ftp.example.COM"], []))
        self.assertTrue(m("ftp.example.com", ["*.example.com"], []))
        self.assertFalse(m("example.com", ["*.example.com"], []))
        self.assertFalse(m("a.ftp.example.com", ["*.example.com"], []))
        self.assertFalse(m("ftp.example.com", ["f*.example.com"], []))     # no partial wildcards
        self.assertFalse(m("ftp.com", ["*.com"], []))
        self.assertFalse(m("ftp.example.com", ["*"], []))
        # The common name counts only when there are no DNS names.
        self.assertTrue(m("ftp.example.com", [], [], ["ftp.example.com"]))
        self.assertFalse(m("ftp.example.com", ["other.example"], [], ["ftp.example.com"]))
        # IP addresses match IP names only.
        self.assertTrue(m("10.0.0.1", ["10.0.0.1"], ["10.0.0.1"]))
        self.assertFalse(m("10.0.0.1", ["10.0.0.1"], []))
        self.assertTrue(m("::1", [], ["0:0::1"]))


# ---- the trust store --------------------------------------------------------------
class StoreTest(StoreSandbox):
    def test_trust_pinned_forget(self):
        made = make_cert()
        self.assertIsNone(certs.pinned("ftp.example.com", 21))
        certs.trust("FTP.Example.com.", 21, made.der)
        self.assertEqual(certs.pinned("ftp.example.com", 21), made.der)
        self.assertIsNone(certs.pinned("ftp.example.com", 990))      # per port
        data = json.loads(certs.STORE.read_text())
        self.assertEqual(list(data), ["ftp.example.com:21"])
        self.assertEqual(data["ftp.example.com:21"]["sha256"], certs.fingerprint(made.der))
        self.assertIn("der", data["ftp.example.com:21"])
        self.assertEqual(stat.S_IMODE(os.stat(certs.STORE).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(certs.STORE.parent).st_mode), 0o700)
        other = make_cert()
        certs.trust("ftp.example.com", 21, other.der)                # replaces
        self.assertEqual(certs.pinned("ftp.example.com", 21), other.der)
        certs.forget("ftp.example.com", 21)
        self.assertIsNone(certs.pinned("ftp.example.com", 21))
        certs.forget("ftp.example.com", 21)                          # nothing to forget

    def test_ipv6_keys(self):
        made = make_cert()
        certs.trust("[2001:db8:0::1]", 990, made.der)
        self.assertEqual(certs.pinned("2001:db8::1", 990), made.der)
        self.assertIn("[2001:db8::1]:990", json.loads(certs.STORE.read_text()))

    def test_bad_json_is_ignored_and_replaced(self):
        certs.STORE.parent.mkdir(parents=True)
        for junk in ("{not json", "[1, 2]", '"text"', '{"ftp.example.com:21": 5}'):
            certs.STORE.write_text(junk)
            with self.subTest(junk=junk):
                if junk.startswith("{\"ftp"):
                    self.assertIsNone(certs.pinned("ftp.example.com", 21))
                else:
                    with self.assertLogs("ftptus.certs", "WARNING"):
                        self.assertIsNone(certs.pinned("ftp.example.com", 21))
        made = make_cert()
        with self.assertLogs("ftptus.certs", "WARNING"):
            certs.STORE.write_text("{not json")
            certs.trust("ftp.example.com", 21, made.der)
        self.assertEqual(certs.pinned("ftp.example.com", 21), made.der)

    def test_tampered_entry_is_ignored(self):
        made, other = make_cert(), make_cert()
        certs.trust("ftp.example.com", 21, made.der)
        data = json.loads(certs.STORE.read_text())
        data["ftp.example.com:21"]["sha256"] = certs.fingerprint(other.der)
        certs.STORE.write_text(json.dumps(data))
        with self.assertLogs("ftptus.certs", "WARNING"):
            self.assertIsNone(certs.pinned("ftp.example.com", 21))
        data["ftp.example.com:21"] = {"sha256": "x", "der": "%%%not base64"}
        certs.STORE.write_text(json.dumps(data))
        with self.assertLogs("ftptus.certs", "WARNING"):
            self.assertIsNone(certs.pinned("ftp.example.com", 21))

    def test_writes_are_atomic(self):
        made = make_cert()
        certs.trust("ftp.example.com", 21, made.der)
        before = certs.STORE.read_bytes()
        with mock.patch("ftptus.paths.os.replace", side_effect=OSError("disk full")), \
                self.assertRaises(OSError):
            certs.trust("other.example.com", 21, make_cert().der)
        self.assertEqual(certs.STORE.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in certs.STORE.parent.iterdir()),
                         ["trusted_certificates.json"])          # no temporary file left

    def test_invalid_input_is_refused(self):
        with self.assertRaises(ValueError):
            certs.trust("-oProxyCommand=x", 21, make_cert().der)
        with self.assertRaises(ValueError):
            certs.trust("ftp.example.com", 70000, make_cert().der)
        with self.assertRaises(ValueError):
            certs.trust("ftp.example.com", 21, b"not a certificate")
        self.assertIsNone(certs.pinned("bad host", 21))
        self.assertFalse(certs.STORE.exists())


class DecideTest(StoreSandbox):
    def test_policy(self):
        made, other = make_cert(), make_cert()
        self.assertIsNone(certs.decide("ftp.example.com", 21, made.der, True))
        problem = certs.decide("ftp.example.com", 21, made.der, False, verify_code=18)
        self.assertIn("self-signed", problem)
        certs.trust("ftp.example.com", 21, made.der)
        self.assertIsNone(certs.decide("ftp.example.com", 21, made.der, False))
        problem = certs.decide("ftp.example.com", 21, other.der, False, verify_code=18)
        self.assertIn(certs.CHANGED, problem)
        self.assertIsNone(certs.decide("ftp.example.com", 21, other.der, True))   # a CA vouches

    def test_contexts(self):
        strict = certs.verifying_context()
        self.assertEqual(strict.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(strict.check_hostname)
        self.assertFalse(strict.verify_flags & ssl.VERIFY_X509_STRICT)
        self.assertGreaterEqual(strict.minimum_version, ssl.TLSVersion.TLSv1_2)
        loose = certs.unverified_context()
        self.assertEqual(loose.verify_mode, ssl.CERT_NONE)
        self.assertFalse(loose.check_hostname)
        self.assertGreaterEqual(loose.minimum_version, ssl.TLSVersion.TLSv1_2)


# ---- fetch, over a socket pair -----------------------------------------------------------
class PairServer:
    """Stands in for socket.create_connection: each call returns one end of a
    socket pair, and a thread plays an FTPS server on the other end."""

    def __init__(self, certfile: Path, *, implicit=False, banner=b"220 Welcome\r\n",
                 auth_reply=b"234 AUTH TLS ok\r\n", tls=True):
        self.certfile = certfile
        self.implicit = implicit
        self.banner = banner
        self.auth_reply = auth_reply
        self.tls = tls
        self.calls: list[tuple] = []
        self.received: list[bytes] = []
        self.threads: list[threading.Thread] = []

    def __call__(self, address, timeout=None, *args, **kwargs):
        self.calls.append(address)
        client, server = socket.socketpair()
        client.settimeout(timeout)
        server.settimeout(5)
        thread = threading.Thread(target=self._serve, args=(server,), daemon=True)
        thread.start()
        self.threads.append(thread)
        return client

    def _serve(self, sock):
        try:
            if not self.implicit:
                sock.sendall(self.banner)
                data = b""
                while not data.endswith(b"\n"):
                    chunk = sock.recv(1024)
                    if not chunk:
                        return
                    data += chunk
                self.received.append(data)
                sock.sendall(self.auth_reply)
                if not self.auth_reply.startswith(b"234"):
                    return
            if not self.tls:
                return
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(self.certfile)
            with ctx.wrap_socket(sock, server_side=True) as tls:
                try:
                    while tls.recv(1024):
                        pass
                except (OSError, ssl.SSLError):
                    pass
        except (OSError, ssl.SSLError):
            pass
        finally:
            sock.close()

    def join(self):
        for thread in self.threads:
            thread.join(5)


class FetchTest(StoreSandbox):
    def fetch(self, server, host="ftp.example.com", port=21, implicit=False):
        with mock.patch.object(certs.socket, "create_connection", server):
            try:
                return certs.fetch(host, port, implicit, timeout=5)
            finally:
                getattr(server, "join", lambda: None)()

    def test_explicit_tls_sends_only_auth_tls(self):
        made = make_cert()
        server = PairServer(made.write(self.tmp, "c"))
        info = self.fetch(server)
        self.assertEqual(info.der, made.der)
        self.assertFalse(info.trusted_by_system)
        self.assertTrue(info.self_signed and info.hostname_ok)
        self.assertEqual(info.problems, [certs.SELF_SIGNED])
        self.assertIn("self-signed", info.verify_message)
        # A verifying handshake, then one without verification to read it.
        self.assertEqual(server.calls, [("ftp.example.com", 21)] * 2)
        self.assertEqual(server.received, [b"AUTH TLS\r\n"] * 2)

    def test_implicit_tls(self):
        made = make_cert("box.local")
        server = PairServer(made.write(self.tmp, "c"), implicit=True)
        info = self.fetch(server, port=990, implicit=True)
        self.assertEqual(info.der, made.der)
        self.assertEqual(info.port, 990)
        self.assertEqual(info.problems, [certs.SELF_SIGNED,
                                         "It was issued for box.local, not ftp.example.com."])
        self.assertEqual(server.received, [])

    def test_trusted_by_a_known_authority(self):
        ca = make_cert("Throwaway CA", dns=(), is_ca=True)
        made = make_cert(issuer=ca)
        server = PairServer(made.write(self.tmp, "c"))
        real = certs.verifying_context

        def with_ca():
            ctx = real()
            ctx.load_verify_locations(cadata=ca.der)
            return ctx

        with mock.patch.object(certs, "verifying_context", with_ca):
            info = self.fetch(server)
        self.assertTrue(info.trusted_by_system)
        self.assertEqual(info.problems, [])
        self.assertEqual(len(server.calls), 1)

    def test_server_without_tls(self):
        made = make_cert()
        server = PairServer(made.write(self.tmp, "c"), auth_reply=b"500 AUTH not understood\r\n")
        with self.assertRaisesRegex(RuntimeError, "doesn't support FTPS with explicit TLS.*500"):
            self.fetch(server)
        server = PairServer(made.write(self.tmp, "c"), tls=False)
        with self.assertRaisesRegex(RuntimeError, "didn't start a secure"):
            self.fetch(server)
        server = PairServer(made.write(self.tmp, "c"), banner=b"421 Too many users\r\n")
        with self.assertRaisesRegex(RuntimeError, "didn't accept the connection"):
            self.fetch(server)

    def test_hostile_banner_is_capped(self):
        made = make_cert()
        server = PairServer(made.write(self.tmp, "c"), banner=b"220-" + b"x" * 20000 + b"\r\n")
        with self.assertRaisesRegex(RuntimeError, "overlong"):
            self.fetch(server)
        server = PairServer(made.write(self.tmp, "c"), banner=b"220-hi\r\n" * 500)
        with self.assertRaisesRegex(RuntimeError, "overlong"):
            self.fetch(server)

    def test_unreachable(self):
        def refuse(address, timeout=None, *a, **kw):
            raise ConnectionRefusedError(111, "Connection refused")
        with self.assertRaisesRegex(RuntimeError, "Couldn't reach ftp.example.com:21: Connection refused"):
            self.fetch(refuse)

    def test_invalid_host_or_port_never_connects(self):
        def boom(*a, **kw):
            raise AssertionError("must not connect")
        for host, port in (("-oProxyCommand=x", 21), ("ftp.example.com", 0), ("a b", 21),
                           ("", 21), ("ftp.example.com", "x")):
            with self.subTest(host=host, port=port), self.assertRaises(RuntimeError):
                self.fetch(boom, host=host, port=port)


if __name__ == "__main__":
    unittest.main()
