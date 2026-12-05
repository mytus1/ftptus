"""known_hosts handling.

lftp drives the system ssh via sftp:connect-program, so the host key has to be
in ~/.ssh/known_hosts for transfers to work at all.  We therefore use the
system tools (ssh-keygen -F / ssh-keyscan) rather than asyncssh's own store,
so that accepting a key once fixes both the browser and the transfer engine.
"""
from __future__ import annotations

import logging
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
    return host, port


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
            capture_output=True, text=True, timeout=15, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and bool(proc.stdout.strip())


def scan(host: str, port: int = 22, timeout: int = 20) -> tuple[str, str]:
    """Fetch the host's public keys.

    Returns (known_hosts_lines, human_readable_fingerprints).  Raises
    RuntimeError when the host or port is not valid, the host cannot be
    reached, or ssh-keyscan is missing.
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
            capture_output=True, text=True, timeout=timeout + 10, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"could not reach {host}:{port}: {exc}") from exc

    lines = [ln for ln in proc.stdout.splitlines() if ln.strip() and not ln.startswith("#")]
    if not lines:
        why = proc.stderr.strip()
        if _only_broken_pipe(why) and time.monotonic() - started < 0.9 * timeout:
            # macOS's ssh-keyscan says only this when the port refuses.
            why = _why_no_answer(host, port, min(10, int(timeout))) or why
        elif not why and time.monotonic() - started < 0.9 * timeout:
            why = _why_no_answer(host, port, min(10, int(timeout)))
        elif not why:                   # it waited all along: nothing answered
            why = f"Couldn't connect to {host} on port {port}: TimeoutError: timed out"
        raise RuntimeError(f"no host keys returned for {host}:{port}. {why or 'Host unreachable?'}")

    fingerprints = []
    if SSH_KEYGEN:
        try:
            fp = subprocess.run(
                [SSH_KEYGEN, "-lf", "-"], input=proc.stdout, capture_output=True,
                text=True, timeout=15, check=False,
            )
            fingerprints = [ln.strip() for ln in fp.stdout.splitlines() if ln.strip()]
        except (OSError, subprocess.TimeoutExpired):
            pass
    return "\n".join(lines) + "\n", "\n".join(fingerprints) or "(fingerprint unavailable)"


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
    except OSError as exc:              # socket.gaierror and timeouts included
        return f"Couldn't connect to {host} on port {port}: {type(exc).__name__}: {exc}"


def accept(lines: str) -> None:
    """Append scanned key lines to ~/.ssh/known_hosts."""
    KNOWN_HOSTS.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    existing = KNOWN_HOSTS.read_text(encoding="utf-8") if KNOWN_HOSTS.exists() else ""
    # Compare whole lines: a substring test would skip a key that merely
    # appears inside a longer existing line.
    have = {ln.strip() for ln in existing.splitlines() if ln.strip()}
    new = []
    for ln in lines.splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#") and ln not in have and ln not in new:
            new.append(ln)
    if not new:
        return
    with KNOWN_HOSTS.open("a", encoding="utf-8") as fh:
        if existing and not existing.endswith("\n"):
            fh.write("\n")
        fh.write("\n".join(new) + "\n")
    KNOWN_HOSTS.chmod(0o600)
    log.info("added %d host key(s) to %s", len(new), KNOWN_HOSTS)
