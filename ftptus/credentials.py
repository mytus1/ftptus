"""Password storage via the Secret Service (KWallet/ksecretd) using secret-tool.

secret-tool ships with libsecret, which is already present on the system, so
this adds no Python dependency.  The password is fed to secret-tool on stdin
and never appears in argv.

Host, user and port are checked before they reach secret-tool's arguments,
and a password with control characters (which could end a line in an lftp
script) is neither stored nor handed back.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import sys

from .validation import is_valid_host, is_valid_password, is_valid_user

log = logging.getLogger(__name__)

SECRET_TOOL = shutil.which("secret-tool")
_LABEL = "FTPtus"
_SCHEMA = "ftptus"


def available() -> bool:
    return SECRET_TOOL is not None


def _valid_account(host: str, user: str, port: int) -> bool:
    """True when host, user and port are fit to use as lookup attributes."""
    if not isinstance(host, str) or not is_valid_host(host):
        return False
    if not isinstance(user, str) or not is_valid_user(user):
        return False
    try:
        return 1 <= int(port) <= 65535
    except (TypeError, ValueError, OverflowError):
        return False


def _attrs(host: str, user: str, port: int, schema: str = _SCHEMA) -> list[str]:
    return [
        "service", schema,
        "host", host,
        "user", user,
        "port", str(int(port)),
    ]


def store(host: str, user: str, port: int, password: str) -> bool:
    """Save a password.  Returns False if no secret service is reachable, or
    when the host, user, port or password is not valid."""
    if not available():
        return False
    if not _valid_account(host, user, port):
        log.warning("not saving a password: invalid host, user or port")
        return False
    if not isinstance(password, str) or not is_valid_password(password):
        log.warning("not saving a password: it is empty or has control characters")
        return False
    cmd = [SECRET_TOOL, "store", "--label", f"{_LABEL} ({user}@{host})", *_attrs(host, user, port)]
    try:
        proc = subprocess.run(
            cmd, input=password, text=True, capture_output=True, timeout=30, check=False
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
        log.warning("secret-tool store failed: %s", type(exc).__name__)
        return False
    if proc.returncode != 0:
        log.warning("secret-tool store returned %s", proc.returncode)
        return False
    return True


def lookup(host: str, user: str, port: int) -> str | None:
    """The saved password, or None (also for an invalid host, user or port,
    and for a saved password with control characters).  A password saved by
    the app under its old name is found too, and moved to the new name."""
    if not available() or not _valid_account(host, user, port):
        return None
    return _lookup(_attrs(host, user, port))


def _lookup(attrs: list[str]) -> str | None:
    cmd = [SECRET_TOOL, "lookup", *attrs]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as exc:
        log.warning("secret-tool lookup failed: %s", type(exc).__name__)
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    password = proc.stdout.rstrip("\n")
    if not is_valid_password(password):
        log.warning("ignoring the saved password: it has control characters")
        return None
    return password


def clear(host: str, user: str, port: int) -> None:
    """Forget the saved password (under the app's old name too)."""
    if not available() or not _valid_account(host, user, port):
        return
    _clear(_attrs(host, user, port))


def _clear(attrs: list[str]) -> None:
    try:
        subprocess.run([SECRET_TOOL, "clear", *attrs],
                       capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


# macOS: the Keychain, with the same checks (ftptus/macos/keychain.py).
if sys.platform == "darwin":
    from .macos.keychain import available, clear, lookup, store  # noqa: E402,F401,F811
