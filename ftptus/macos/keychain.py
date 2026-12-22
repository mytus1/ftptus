"""Password storage in the macOS Keychain (inventory item 5).

The same available/store/lookup/clear as ftptus/credentials.py, with the same
checks on host, user, port and password.  `keyring` talks to the Keychain
through the Security framework in-process, so a password never goes on a
command line.  Each saved password is one Keychain item: service "FTPtus",
account "user@host:port".

The Keychain may ask again after each update of the app: every ad-hoc signed
build is a new app to it (docs/macos-port.md, "Risks").
"""
from __future__ import annotations

import logging
import sys

from ..validation import is_valid_host, is_valid_password, is_valid_user

log = logging.getLogger(__name__)

SERVICE = "FTPtus"

try:
    from keyring.errors import KeyringError, PasswordDeleteError
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
        # Use the promised system store, independent of the default Python
        # keyring configuration. Access prompts still run on the worker.
        keyring = Keyring() if Keyring.priority > 0 else None
    else:
        keyring = None
except (ImportError, RuntimeError, OSError):
    keyring = None                        # type: ignore[assignment]
    KeyringError = PasswordDeleteError = Exception   # type: ignore[assignment,misc]


def available() -> bool:
    return keyring is not None


def _account(host: str, user: str, port: int) -> str | None:
    """"user@host:port", or None when any of them is not valid."""
    if not isinstance(host, str) or not is_valid_host(host):
        return None
    if not isinstance(user, str) or not is_valid_user(user):
        return None
    try:
        port = int(port)
    except (TypeError, ValueError, OverflowError):
        return None
    if not 1 <= port <= 65535:
        return None
    return f"{user}@{host}:{port}"


def store(host: str, user: str, port: int, password: str) -> bool:
    """Save a password.  False when the Keychain can't be used, or when the
    host, user, port or password is not valid."""
    if not available():
        return False
    account = _account(host, user, port)
    if account is None:
        log.warning("not saving a password: invalid host, user or port")
        return False
    if not isinstance(password, str) or not is_valid_password(password):
        log.warning("not saving a password: it is empty or has control characters")
        return False
    try:
        keyring.set_password(SERVICE, account, password)
    except (KeyringError, OSError) as exc:
        log.warning("Keychain store failed: %s", type(exc).__name__)
        return False
    return True


def lookup(host: str, user: str, port: int) -> str | None:
    """The saved password, or None (also for an invalid host, user or port,
    and for a saved password with control characters)."""
    if not available():
        return None
    account = _account(host, user, port)
    if account is None:
        return None
    try:
        password = keyring.get_password(SERVICE, account)
    except (KeyringError, OSError) as exc:
        log.warning("Keychain lookup failed: %s", type(exc).__name__)
        return None
    if not password:
        return None
    if not isinstance(password, str) or not is_valid_password(password):
        log.warning("ignoring the saved password: it has control characters")
        return None
    return password


def clear(host: str, user: str, port: int) -> None:
    """Forget the saved password."""
    if not available():
        return
    account = _account(host, user, port)
    if account is None:
        return
    try:
        keyring.delete_password(SERVICE, account)
    except PasswordDeleteError:           # nothing saved: nothing to do
        pass
    except (KeyringError, OSError) as exc:
        log.warning("Keychain clear failed: %s", type(exc).__name__)
