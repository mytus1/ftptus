"""known_hosts handling.

lftp drives the system ssh via sftp:connect-program, so the host key has to be
in ~/.ssh/known_hosts for transfers to work at all.  We therefore use the
system tools (ssh-keygen -F / ssh-keyscan) rather than asyncssh's own store,
so that accepting a key once fixes both the browser and the transfer engine.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

from .validation import is_valid_host

log = logging.getLogger(__name__)

KNOWN_HOSTS = Path.home() / ".ssh" / "known_hosts"
SSH_KEYGEN = shutil.which("ssh-keygen")
SSH_KEYSCAN = shutil.which("ssh-keyscan")

# The key types asked for, the one to show and save first, as known_hosts
# names them: (type, its name in the window, how many fields its key has).
_KEY_TYPES = (
    (b"ssh-ed25519", "ED25519", 2),
    (b"ecdsa-sha2-nistp256", "ECDSA", 3),
    (b"ecdsa-sha2-nistp384", "ECDSA", 3),
    (b"ecdsa-sha2-nistp521", "ECDSA", 3),
    (b"ssh-rsa", "RSA", 3),
)


def _checked(host: str, port: int) -> tuple[str, int] | None:
    """(host without IPv6 brackets, port), or None when either is not valid.

    Checked before anything reaches ssh-keygen or ssh-keyscan, so a "host"
    such as "-oProxyCommand=..." can never be read as an option.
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
    return host.lower(), port           # known_hosts names are lower case


def _hostspec(host: str, port: int) -> str:
    """How known_hosts names a host: bare for port 22, else [host]:port."""
    return host if port == 22 else f"[{host}]:{port}"


def is_known(host: str, port: int = 22) -> bool:
    """True when known_hosts has a key for host:port.  False for an invalid
    host or port, or when ssh-keygen or known_hosts is missing."""
    checked = _checked(host, port)
    if checked is None:
        log.warning("not looking up host key: invalid host or port %r:%r", host, port)
        return False
    host, port = checked
    if not SSH_KEYGEN or not KNOWN_HOSTS.exists():
        return False
    try:
        proc = subprocess.run(
            [SSH_KEYGEN, "-F", _hostspec(host, port), "-f", str(KNOWN_HOSTS)],
            capture_output=True, timeout=15, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and bool(proc.stdout.strip())


def trusted_keys(host: str, port: int | None) -> tuple[list[bytes], list[bytes], list[bytes]]:
    """What known_hosts says about host:port (None: 22), as "type base64"
    keys: (the server's own, certificate authorities, revoked ones).

    ssh-keygen finds the lines, so hashed names, wildcards, negation and
    markers mean exactly what they mean to the ssh that lftp runs.  Like that
    ssh, only the name counts, never the address it resolved to (asyncssh's
    own lookup lets a key saved for an address vouch for any name that leads
    there), and when a port other than 22 has no key of its own, the name
    without the port is looked up too.  Raises OSError when known_hosts
    can't be read or looked up.
    """
    with KNOWN_HOSTS.open("rb"):
        pass                            # missing or unreadable: say so
    if not SSH_KEYGEN:
        raise OSError("ssh-keygen is not installed (package: openssh)")
    host = host.lower()
    port = port or 22
    keys, authorities, revoked = _look_up(_hostspec(host, port))
    if port != 22 and not keys:
        more = _look_up(host)
        keys, authorities, revoked = more[0], authorities + more[1], revoked + more[2]
    return keys, authorities, revoked


def _look_up(spec: str) -> tuple[list[bytes], list[bytes], list[bytes]]:
    try:
        proc = subprocess.run([SSH_KEYGEN, "-F", spec, "-f", str(KNOWN_HOSTS)],
                              capture_output=True, timeout=15, check=False)
    except subprocess.TimeoutExpired as exc:
        raise OSError("ssh-keygen took too long to read known_hosts") from exc
    found: tuple[list[bytes], list[bytes], list[bytes]] = ([], [], [])
    for line in proc.stdout.split(b"\n"):
        fields = line.split()
        if not fields or fields[0].startswith(b"#"):
            continue
        kind = 0
        if fields[0].startswith(b"@"):
            kind = {b"@cert-authority": 1, b"@revoked": 2}.get(fields[0].lower(), -1)
            fields = fields[1:]
        if kind >= 0 and len(fields) >= 3:
            found[kind].append(b" ".join(fields[1:3]))
    return found


def _key_line(line: bytes) -> tuple[bytes, int, str] | None:
    """(host, rank in _KEY_TYPES, fingerprint) of a known_hosts line that is
    exactly "host type base64", the base64 being a whole key of that type;
    None for anything else."""
    fields = line.split(b" ")
    if len(fields) != 3:
        return None
    host, kind, encoded = fields
    for rank, (name, label, count) in enumerate(_KEY_TYPES):
        if kind == name:
            break
    else:
        return None
    try:
        blob = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        return None
    if base64.b64encode(blob) != encoded:
        return None
    parts, at = [], 0
    while at < len(blob):
        end = at + 4 + int.from_bytes(blob[at:at + 4], "big")
        if end > len(blob):
            return None
        parts.append(blob[at + 4:end])
        at = end
    if len(parts) != count or parts[0] != name:
        return None
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")
    return host, rank, f"SHA256:{digest} ({label})"


def scan(host: str, port: int = 22, timeout: int = 20) -> tuple[str, str]:
    """Fetch the host's public key.

    Returns (known_hosts_line, fingerprint), the fingerprint as "SHA256:…
    (ED25519)".  Raises RuntimeError, and nothing else, when the host or port
    is not valid, the host cannot be reached, or ssh-keyscan is missing.

    One key, though a server can have several: ssh-keyscan takes a server's
    word for them (nothing proves it holds them), so someone in between could
    send the real ED25519 key along with an RSA key of their own.  Only the
    key the person is shown may be saved.

    Everything ssh-keyscan prints may come from the server (its version
    banner too, in a comment), so only a line that is exactly this host and a
    whole key counts.
    """
    checked = _checked(host, port)
    if checked is None:
        raise RuntimeError(f"not a valid host name or port: {host!r}:{port!r}")
    host, port = checked
    if not SSH_KEYSCAN:
        raise RuntimeError("ssh-keyscan is not installed (package: openssh)")
    started = time.monotonic()
    try:
        proc = subprocess.run(
            [SSH_KEYSCAN, "-T", str(int(timeout)), "-p", str(port),
             "-t", "ed25519,ecdsa,rsa", "--", host],
            capture_output=True, timeout=timeout + 10, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"could not reach {host}:{port}: {exc}") from exc

    spec = _hostspec(host, port).encode("ascii")
    keys = []
    for line in proc.stdout.split(b"\n"):
        key = _key_line(line)
        if key is not None and key[0] == spec:
            keys.append((key[1], line, key[2]))
    if not keys:
        why = proc.stderr.decode("utf-8", "replace").strip()
        if _only_broken_pipe(why) and time.monotonic() - started < 0.9 * timeout:
            # macOS's ssh-keyscan says only this when the port refuses.
            why = _why_no_answer(host, port, min(10, int(timeout))) or why
        elif not why and time.monotonic() - started < 0.9 * timeout:
            why = _why_no_answer(host, port, min(10, int(timeout)))
        elif not why:                   # it waited all along: nothing answered
            why = f"Couldn't connect to {host} on port {port}: TimeoutError: timed out"
        raise RuntimeError(f"no host keys returned for {host}:{port}. {why or 'Host unreachable?'}")
    _rank, line, fingerprint = min(keys)
    return line.decode("ascii") + "\n", fingerprint


def _only_broken_pipe(stderr: str) -> bool:
    """ssh-keyscan's whole complaint is "write (host): Broken pipe", once per
    key type: what macOS's ssh-keyscan says when nothing listens on the port
    (Linux's says nothing)."""
    lines = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
    return bool(lines) and all(ln.startswith("write (") and ln.endswith("): Broken pipe")
                               for ln in lines)


def _why_no_answer(host: str, port: int, timeout: float) -> str:
    """Why ssh-keyscan got no keys, when it didn't say: it is silent when the
    port refuses the connection.  One plain TCP connection finds out, so the
    window can tell a mistyped address or port from a computer that is
    offline: "Couldn't connect to sftp.example.com on port 2222:
    ConnectionRefusedError: [Errno 111] Connection refused".  "" when
    something did answer there (it just isn't an SSH server)."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return ""
    except (OSError, UnicodeError) as exc:      # socket.gaierror and timeouts included
        return f"Couldn't connect to {host} on port {port}: {type(exc).__name__}: {exc}"


def accept(lines: str) -> None:
    """Append scan()'s line to ~/.ssh/known_hosts, leaving what is there as
    it is.  Raises OSError, and nothing else: also for a line that isn't one
    plain host and a whole key, and then nothing is saved."""
    try:
        wanted = [ln for ln in lines.encode("ascii").split(b"\n") if ln]
    except UnicodeError:
        wanted = []
    for line in wanted:
        key = _key_line(line)
        if key is None or not _is_plain_host(key[0].decode("ascii")):
            wanted = []
            break
    if not wanted:
        raise OSError("not a host key: nothing was saved")
    KNOWN_HOSTS.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(KNOWN_HOSTS, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "r+b", buffering=0) as fh:
        existing = fh.readall()
        # Compare whole lines: a substring test would skip a key that merely
        # appears inside a longer existing line.
        have = {ln.strip() for ln in existing.split(b"\n")}
        new = [ln for ln in dict.fromkeys(wanted) if ln not in have]
        if not new:
            return
        data = b"\n".join(new) + b"\n"
        if existing and not existing.endswith(b"\n"):
            data = b"\n" + data
        while data:
            data = data[fh.write(data):]
    log.info("added %d host key(s) to %s", len(new), KNOWN_HOSTS)


def _is_plain_host(spec: str) -> bool:
    """One host as scan() writes it ("host" or "[host]:port"): no wildcard,
    list, marker or hash."""
    if spec.startswith("["):
        host, sep, port = spec[1:].partition("]:")
        return bool(sep) and port.isdigit() and _checked(host, port) is not None
    return _checked(spec, 22) is not None
