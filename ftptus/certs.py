"""Certificate trust for FTPS: like a browser, plus trust on first use.

A certificate that verifies against the system's certificate authorities and
matches the host name is accepted without asking.  Anything else (a
self-signed certificate, one issued for another name, an expired one) is
refused until the person trusts that exact certificate in a dialog.  It is
then pinned for host:port in paths.CONFIG_DIR / "trusted_certificates.json"
(owner-only, written atomically) and accepted for as long as the server
keeps sending the very same certificate; a different one is refused again,
with a warning that it changed.

  fetch(host, port, implicit)   the server's certificate and what is wrong
                                with it, for the dialog (blocking: run it off
                                the GUI thread)
  pinned / trust / forget       the trust store
  decide(...)                   the policy, as FtpBackend applies it

The certificate is read with verification off, so it is untrusted data: every
name in it is cleaned of control and direction-changing characters before it
can reach the dialog.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import ipaddress
import json
import logging
import re
import socket
import ssl
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.x509.oid import NameOID

from . import paths
from .validation import is_valid_host

log = logging.getLogger(__name__)

STORE = paths.CONFIG_DIR / "trusted_certificates.json"
FETCH_TIMEOUT = 20

# OpenSSL's verification results (X509_V_ERR_*) that mean "no certificate
# authority this computer trusts vouches for it".  Any other failure (an
# expired certificate, a host name mismatch) happens after a trusted chain
# was found.
_UNTRUSTED_ISSUER = frozenset({
    2,   # unable to get issuer certificate
    18,  # self-signed certificate
    19,  # self-signed certificate in certificate chain
    20,  # unable to get local issuer certificate
    21,  # unable to verify the first certificate
    27,  # certificate not trusted
})
_SELF_SIGNED = 18

# Shown text from a certificate or a server reply: no control characters,
# no line or paragraph separators, no bidirectional overrides.
_UNPRINTABLE = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]")
_MAX_SHOWN = 200
_MAX_NAMES = 100

_MONTHS = ("January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December")

# Plain-English problems (CertInfo.problems), most serious first.
CHANGED = "It's different from the certificate you trusted before for this server."
SELF_SIGNED = "It's self-signed: no certificate authority vouches for it."

_guard = threading.Lock()


def printable(text, limit: int = _MAX_SHOWN) -> str:
    """Untrusted text made safe to show: control and direction characters
    become spaces, undecodable bytes become "?", and it is cut to `limit`."""
    text = str(text).encode("utf-8", "replace").decode("utf-8", "replace")
    text = " ".join(_UNPRINTABLE.sub(" ", text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ---- host names ---------------------------------------------------------------
def checked_address(host, port) -> tuple[str, int] | None:
    """(host without IPv6 brackets, port), or None when either isn't valid.

    Checked before anything connects, so a "host" can never be an option or
    a URL, as in hostkey.py.
    """
    if not isinstance(host, str) or not is_valid_host(host):
        return None
    try:
        port = int(port)
    except (TypeError, ValueError):
        return None
    if not 1 <= port <= 65535:
        return None
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    return host, port


def _key(host: str, port: int) -> str | None:
    """The trust store's key: "host:port", lower case, IPv6 in brackets."""
    checked = checked_address(host, port)
    if checked is None:
        return None
    host, port = checked
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return f"{host.lower().rstrip('.')}:{port}"
    return f"[{ip.compressed}]:{port}" if ip.version == 6 else f"{ip.compressed}:{port}"


# ---- the trust store ----------------------------------------------------------
def _load() -> dict:
    try:
        raw = STORE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        log.warning("could not read %s: %s", STORE, exc)
        return {}
    try:
        data = json.loads(raw)
    except ValueError as exc:
        log.warning("ignoring %s: not valid JSON (%s)", STORE, exc)
        return {}
    if not isinstance(data, dict):
        log.warning("ignoring %s: not a table of certificates", STORE)
        return {}
    return data


def _save(data: dict) -> None:
    paths.make_private_dir(STORE.parent)
    paths.write_private_file(STORE, json.dumps(data, indent=2, sort_keys=True) + "\n")


def pinned(host: str, port: int) -> bytes | None:
    """The DER of the certificate trusted for host:port, or None.

    An entry whose fingerprint doesn't match its certificate (a damaged or
    hand-edited file) is ignored.
    """
    key = _key(host, port)
    if key is None:
        return None
    with _guard:
        entry = _load().get(key)
    if not isinstance(entry, dict):
        return None
    try:
        der = base64.b64decode(entry.get("der", ""), validate=True)
    except (binascii.Error, ValueError, TypeError):
        log.warning("ignoring the trusted certificate for %s: unreadable", key)
        return None
    if not der or fingerprint(der) != entry.get("sha256"):
        log.warning("ignoring the trusted certificate for %s: fingerprint mismatch", key)
        return None
    return der


def trust(host: str, port: int, der: bytes) -> None:
    """Trust exactly this certificate for host:port from now on (replacing
    any other).  Raises ValueError for an invalid host, port or certificate,
    and OSError when the store can't be written."""
    key = _key(host, port)
    if key is None:
        raise ValueError(f"not a valid host name or port: {host!r}:{port!r}")
    der = bytes(der)
    x509.load_der_x509_certificate(der)         # ValueError if it isn't one
    entry = {
        "sha256": fingerprint(der),
        "der": base64.b64encode(der).decode("ascii"),
        "trusted": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    with _guard:
        data = _load()
        data[key] = entry
        _save(data)
    log.info("trusted the certificate %s for %s", entry["sha256"], key)


def forget(host: str, port: int) -> None:
    """Stop trusting whatever certificate was trusted for host:port."""
    key = _key(host, port)
    if key is None:
        return
    with _guard:
        data = _load()
        if data.pop(key, None) is not None:
            _save(data)
            log.info("forgot the trusted certificate for %s", key)


# ---- reading a certificate ----------------------------------------------------
def fingerprint(der: bytes, algorithm: str = "sha256") -> str:
    """"AB:CD:…", upper case."""
    return ":".join(f"{b:02X}" for b in hashlib.new(algorithm, bytes(der)).digest())


@dataclass
class CertInfo:
    """A server's certificate, read without trusting it, and what is wrong
    with it.  problems is empty for a certificate that would be accepted
    without asking (trusted_by_system and hostname_ok)."""
    host: str                       # as connected to, without IPv6 brackets
    port: int
    der: bytes
    sha256: str                     # "AB:CD:…"
    sha1: str                       # lftp's ssl:verify-certificate/<fingerprint> uses SHA-1
    subject: str                    # who it's for: CN, else a name in it
    issuer: str                     # who signed it
    not_before: datetime | None     # aware, UTC
    not_after: datetime | None
    names: list[str] = field(default_factory=list)   # subject alternative names
    trusted_by_system: bool = False # a system certificate authority vouches for it
    hostname_ok: bool = False       # issued for the host connected to
    self_signed: bool = False
    previous_sha256: str = ""       # a different certificate trusted for host:port before
    verify_message: str = ""        # OpenSSL's own words, for Details
    problems: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.previous_sha256)

    @property
    def expired(self) -> bool:
        return self.not_after is not None and datetime.now(timezone.utc) > self.not_after


def _first(name: x509.Name, *oids) -> str:
    for oid in oids:
        try:
            attrs = name.get_attributes_for_oid(oid)
        except Exception:  # noqa: BLE001 - a malformed name: try the next field
            continue
        for attr in attrs:
            value = attr.value
            if isinstance(value, bytes):
                value = value.decode("utf-8", "replace")
            if value:
                return str(value)
    return ""


def _common_names(name: x509.Name) -> list[str]:
    try:
        return [str(a.value) for a in name.get_attributes_for_oid(NameOID.COMMON_NAME)
                if isinstance(a.value, str)]
    except Exception:  # noqa: BLE001
        return []


def _alt_names(cert: x509.Certificate) -> tuple[list[str], list[str]]:
    """(DNS names, IP addresses) from subjectAltName; empty when it's missing
    or can't be read."""
    try:
        ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
    except x509.ExtensionNotFound:
        return [], []
    except Exception:  # noqa: BLE001 - a malformed extension
        return [], []
    dns = [str(n) for n in ext.value.get_values_for_type(x509.DNSName)]
    ips = [str(ip) for ip in ext.value.get_values_for_type(x509.IPAddress)]
    return dns, ips


def _dns_match(pattern: str, host: str) -> bool:
    """RFC 6125 matching as OpenSSL does it for Python: case-insensitive, and
    a wildcard only as the whole left-most label of a name with at least two
    more labels ("*.example.com" matches "ftp.example.com", not
    "example.com" or "a.ftp.example.com")."""
    pattern = pattern.lower().rstrip(".")
    host = host.lower().rstrip(".")
    if not pattern or not host:
        return False
    if pattern.startswith("*."):
        rest = pattern[2:]
        if "*" in rest or rest.count(".") < 1:
            return False
        label, dot, host_rest = host.partition(".")
        return bool(label and dot) and host_rest == rest
    return "*" not in pattern and pattern == host


def hostname_matches(host: str, dns_names, ip_names, common_names=()) -> bool:
    """Whether a certificate with these names is valid for `host`.

    An IP address is matched against IP address names only; a host name
    against the DNS names, or the common name when there are none.
    """
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        ip = None
    if ip is not None:
        for name in ip_names:
            try:
                if ipaddress.ip_address(name) == ip:
                    return True
            except ValueError:
                continue
        return False
    candidates = list(dns_names) or list(common_names)
    return any(_dns_match(name, host) for name in candidates)


def _date(when: datetime) -> str:
    return f"{when.day} {_MONTHS[when.month - 1]} {when.year}"


def _join(names: list[str]) -> str:
    shown = [printable(n, 80) for n in names[:3]]
    if len(names) > 3:
        return f"{', '.join(shown)} and {len(names) - 3} other names"
    if len(shown) == 1:
        return shown[0]
    return f"{', '.join(shown[:-1])} and {shown[-1]}"


def describe(host: str, port: int, der: bytes, *, trusted_by_system: bool,
             verify_code: int | None = None, verify_message: str = "",
             now: datetime | None = None) -> CertInfo:
    """What the certificate says and what is wrong with it.

    trusted_by_system: the TLS handshake verified it against the system's
    certificate authorities (with or without the host name check).
    verify_code / verify_message: OpenSSL's reason when it didn't
    (ssl.SSLCertVerificationError.verify_code / .verify_message).
    """
    now = now or datetime.now(timezone.utc)
    checked = checked_address(host, port)
    if checked is not None:
        host, port = checked
    der = bytes(der)
    pin = pinned(host, port)
    previous = fingerprint(pin) if pin is not None and pin != der else ""
    info = CertInfo(host=host, port=int(port), der=der, sha256=fingerprint(der),
                    sha1=fingerprint(der, "sha1"), subject="", issuer="",
                    not_before=None, not_after=None, trusted_by_system=trusted_by_system,
                    previous_sha256=previous, verify_message=printable(verify_message))
    problems: list[str] = [CHANGED] if previous else []
    try:
        cert = x509.load_der_x509_certificate(der)
    except ValueError:
        info.subject = info.issuer = "(unreadable)"
        problems.append("It can't be read: it isn't a valid certificate.")
        info.problems = problems
        return info

    dns, ips = _alt_names(cert)
    cns = _common_names(cert.subject)
    info.names = [printable(n, 255) for n in (dns + ips)[:_MAX_NAMES]]
    info.subject = printable(
        _first(cert.subject, NameOID.COMMON_NAME) or (dns + ips + [""])[0]
        or _first(cert.subject, NameOID.ORGANIZATION_NAME, NameOID.ORGANIZATIONAL_UNIT_NAME)
        or cert.subject.rfc4514_string() or "(no name)")
    info.issuer = printable(
        _first(cert.issuer, NameOID.COMMON_NAME, NameOID.ORGANIZATION_NAME,
               NameOID.ORGANIZATIONAL_UNIT_NAME)
        or cert.issuer.rfc4514_string() or "(no name)")
    try:
        info.not_before = cert.not_valid_before_utc
        info.not_after = cert.not_valid_after_utc
    except ValueError:
        pass
    info.hostname_ok = hostname_matches(host, dns, ips, cns)
    info.self_signed = verify_code == _SELF_SIGNED or _is_self_signed(cert)

    expired = info.not_after is not None and now > info.not_after
    early = info.not_before is not None and now < info.not_before
    if not trusted_by_system:
        if info.self_signed:
            problems.append(SELF_SIGNED)
        elif verify_code in _UNTRUSTED_ISSUER or (
                verify_code is None and not (expired or early or not info.hostname_ok)):
            problems.append(f"It was issued by {info.issuer}, which isn't a certificate "
                            "authority this computer trusts.")
    if not info.hostname_ok:
        if dns or ips or cns:
            problems.append(f"It was issued for {_join(dns + ips or cns)}, not {printable(host)}.")
        else:
            problems.append(f"It doesn't name any server, so it can't be checked against "
                            f"{printable(host)}.")
    if expired:
        problems.append(f"It expired on {_date(info.not_after)}.")
    elif early:
        problems.append(f"It isn't valid until {_date(info.not_before)}.")
    if not trusted_by_system and len(problems) == (1 if previous else 0):
        reason = info.verify_message or "no reason given"
        problems.append(f"This computer couldn't verify it ({reason}).")
    info.problems = problems
    return info


def _is_self_signed(cert: x509.Certificate) -> bool:
    """Issued by itself: the same name, and (when the algorithm can be
    checked) signed with its own key."""
    try:
        if cert.issuer != cert.subject:
            return False
    except Exception:  # noqa: BLE001
        return False
    try:
        cert.verify_directly_issued_by(cert)
    except InvalidSignature:
        return False
    except Exception:  # noqa: BLE001 - an algorithm that can't be checked here
        return True
    return True


def failure_message(info: CertInfo) -> str:
    """The text for connect_failed("cert", ...): what is wrong, in plain words."""
    reasons = " ".join(info.problems) or "It couldn't be verified."
    return f"The certificate of {printable(info.host)} isn't trusted. {reasons}"


# ---- the policy ---------------------------------------------------------------
def decide(host: str, port: int, der: bytes, verified_ok: bool, *,
           verify_code: int | None = None, verify_message: str = "") -> str | None:
    """None when the certificate may be used, else why not (in plain words).

    It may be used when it verified against the system's certificate
    authorities for this host name (verified_ok), or when it is exactly the
    certificate trusted for host:port.
    """
    if verified_ok:
        return None
    pin = pinned(host, port)
    if pin is not None and pin == bytes(der):
        return None
    info = describe(host, port, der, trusted_by_system=False,
                    verify_code=verify_code, verify_message=verify_message)
    return failure_message(info)


def verifying_context() -> ssl.SSLContext:
    """TLS 1.2 or newer, the system's certificate authorities, host names
    checked.  Python's VERIFY_X509_STRICT is left off: browsers and lftp
    accept the slightly irregular certificates it refuses (e.g. without an
    authority key identifier)."""
    ctx = ssl.create_default_context()
    ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return ctx


def unverified_context() -> ssl.SSLContext:
    """TLS 1.2 or newer with no verification: for reading a certificate, and
    for a server whose certificate is pinned (compared byte for byte)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


# ---- fetching -----------------------------------------------------------------
_MAX_REPLY_LINE = 8192
_MAX_REPLY_LINES = 200


class _Replies:
    """FTP replies read from a plain socket, with caps and a deadline."""

    def __init__(self, sock: socket.socket, deadline: float) -> None:
        self._file = sock.makefile("rb")
        self._deadline = deadline

    def close(self) -> None:
        self._file.close()

    def _line(self) -> str:
        if time.monotonic() > self._deadline:
            raise TimeoutError("timed out")
        raw = self._file.readline(_MAX_REPLY_LINE + 1)
        if not raw:
            raise RuntimeError("The server closed the connection.")
        if len(raw) > _MAX_REPLY_LINE:
            raise RuntimeError("The server sent an overlong reply.")
        return raw.decode("utf-8", "replace").rstrip("\r\n")

    def read(self) -> str:
        """One reply, multi-line replies joined with spaces."""
        line = self._line()
        lines = [line]
        if line[3:4] == "-":
            code = line[:3]
            while True:
                line = self._line()
                lines.append(line)
                if len(lines) > _MAX_REPLY_LINES:
                    raise RuntimeError("The server sent an overlong reply.")
                if line[:3] == code and line[3:4] != "-":
                    break
        return " ".join(lines)


def _reason(exc: BaseException) -> str:
    if isinstance(exc, socket.gaierror):
        return "the server's name couldn't be found"
    if isinstance(exc, TimeoutError):
        return "timed out"
    text = getattr(exc, "strerror", None) or str(exc) or type(exc).__name__
    return printable(text)


def _handshake(host: str, port: int, implicit: bool, ctx: ssl.SSLContext,
               timeout: float) -> bytes:
    """Connect, ask for TLS (AUTH TLS, unless implicit), shake hands and
    return the server's certificate (DER).  Raises
    ssl.SSLCertVerificationError when ctx verifies and the certificate
    fails, RuntimeError for anything else."""
    deadline = time.monotonic() + 2 * timeout
    try:
        sock = socket.create_connection((host, port), timeout)
    except OSError as exc:
        raise RuntimeError(f"Couldn't reach {host}:{port}: {_reason(exc)}.") from exc
    try:
        if not implicit:
            replies = _Replies(sock, deadline)
            try:
                banner = replies.read()
                if not banner.startswith("2"):
                    raise RuntimeError(
                        f"The server didn't accept the connection: “{printable(banner)}”.")
                sock.sendall(b"AUTH TLS\r\n")
                answer = replies.read()
            except OSError as exc:
                raise RuntimeError(f"Couldn't talk to {host}:{port}: {_reason(exc)}.") from exc
            finally:
                replies.close()
            if not answer.startswith("234"):
                raise RuntimeError(
                    "The server doesn't support FTPS with explicit TLS: it answered "
                    f"“{printable(answer)}” to AUTH TLS.")
        try:
            tls = ctx.wrap_socket(sock, server_hostname=host)
        except ssl.SSLCertVerificationError:
            raise
        except (ssl.SSLError, OSError) as exc:
            raise RuntimeError(
                f"{host}:{port} didn't start a secure (TLS) connection: "
                f"{printable(getattr(exc, 'reason', None) or exc)}.") from exc
        try:
            der = tls.getpeercert(binary_form=True)
        finally:
            tls.close()
    finally:
        sock.close()
    if not der:
        raise RuntimeError("The server didn't send a certificate.")
    return der


def fetch(host: str, port: int, implicit: bool, timeout: float = FETCH_TIMEOUT) -> CertInfo:
    """The server's certificate, and whether and why it isn't trusted.

    Blocking (up to a few times `timeout`): call it off the GUI thread.
    implicit: TLS from the first byte (ftps-implicit); otherwise the banner
    is read and AUTH TLS sent first (ftps).  Nothing else is sent, least of
    all a user name or password.  Raises RuntimeError with a plain message
    when the host or port isn't valid, the server can't be reached, or it
    doesn't speak TLS.
    """
    checked = checked_address(host, port)
    if checked is None:
        raise RuntimeError(f"Not a valid server address or port: {printable(host)}:{printable(port)}")
    host, port = checked
    ctx = verifying_context()
    ctx.check_hostname = False          # the name is checked separately, for the wording
    try:
        der = _handshake(host, port, implicit, ctx, timeout)
    except ssl.SSLCertVerificationError as exc:
        code = getattr(exc, "verify_code", None)
        message = getattr(exc, "verify_message", "") or str(exc)
        der = _handshake(host, port, implicit, unverified_context(), timeout)
        return describe(host, port, der, trusted_by_system=False,
                        verify_code=code, verify_message=message)
    return describe(host, port, der, trusted_by_system=True)
