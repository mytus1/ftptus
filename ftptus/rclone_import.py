"""Pre-fill connection details from an existing rclone sftp or ftp remote.

Nothing here raises: when rclone is missing, slow, has an encrypted config or
no usable remote, the functions return an empty result and setup carries on.
rclone is never asked for a password (--ask-password=false) and gets no
stdin, so it cannot block waiting for input.  A remote's own password (rclone
keeps it obscured, as `pass`) is never read, kept or decoded.
"""
from __future__ import annotations

import logging
import shutil
import subprocess

from .validation import is_valid_host, is_valid_user

log = logging.getLogger(__name__)

# Each rclone call must answer within this many seconds.
_TIMEOUT = 10

# The rclone remote types this app can use.
_TYPES = ("sftp", "ftp")

# Fields of `rclone config show` that are never kept, not even in passing.
_SECRET_KEYS = frozenset({"pass", "password", "key_pem", "key_file_pass", "ask_password"})

# rclone reads booleans with Go's strconv.ParseBool.
_TRUE = frozenset({"1", "t", "true"})
_FALSE = frozenset({"", "0", "f", "false"})


def _rclone(*args: str) -> str | None:
    """stdout of one rclone command, or None on any failure."""
    rclone = shutil.which("rclone")
    if not rclone:
        log.info("rclone not installed; skipping import")
        return None
    try:
        proc = subprocess.run(
            [rclone, "--ask-password=false", *args],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            errors="replace", timeout=_TIMEOUT, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.info("rclone %s failed: %s", args[0] if args else "", type(exc).__name__)
        return None
    if proc.returncode != 0:
        log.info("rclone %s exited with status %s", " ".join(args[:2]), proc.returncode)
        return None
    return proc.stdout


def _remotes_by_type() -> list[tuple[str, str]]:
    """(name, type) of every rclone remote, in rclone's order.

    Parsed from `rclone listremotes --long`: "name:   type" per line, with
    a description after the type in newer rclone versions.  [] when rclone
    is missing or fails.
    """
    out = _rclone("listremotes", "--long")
    if not out:
        return []
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for line in out.splitlines():
        name, sep, rest = line.partition(":")    # remote names cannot contain ':'
        name = name.strip()
        words = rest.split()
        if sep and name and words and name not in seen:
            seen.add(name)
            found.append((name, words[0]))
    return found


def list_sftp_remotes() -> list[str]:
    """Names of the rclone remotes of type sftp, in rclone's order.
    Returns [] when rclone is missing or fails."""
    return [name for name, kind in _remotes_by_type() if kind == "sftp"]


def list_remotes() -> list[str]:
    """Names of the rclone remotes this app can use (types sftp and ftp), in
    rclone's order.  Returns [] when rclone is missing or fails."""
    return [name for name, kind in _remotes_by_type() if kind in _TYPES]


def read_remote(name: str | None = None) -> dict[str, str]:
    """Host, user, port and protocol of an rclone sftp or ftp remote, as
    strings: {"host", "user", "port", "protocol"}, protocol being one of
    config.PROTOCOLS.

    name=None means the first sftp remote, or the first ftp remote when there
    is no sftp one.  Parses `rclone config show <name>`.  Returns {} when
    rclone is missing, there is no such remote of a usable type, or anything
    fails; host and user are left out when they are missing or not valid,
    and a missing or invalid port is the protocol's usual one.
    """
    try:
        return _read_remote(name)
    except Exception:  # noqa: BLE001 - an odd rclone must never break setup
        log.exception("rclone import failed")
        return {}


def _first_remote() -> str | None:
    remotes = _remotes_by_type()
    for wanted in _TYPES:
        for name, kind in remotes:
            if kind == wanted:
                return name
    return None


def _flag(fields: dict[str, str], key: str) -> bool | None:
    """An rclone boolean option: True, False, or None if it isn't one."""
    value = fields.get(key, "").strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    return None


def _ftp_protocol(fields: dict[str, str]) -> str | None:
    """Which FTP kind an rclone ftp remote uses: `tls` is implicit FTPS,
    `explicit_tls` is FTPS with AUTH TLS, neither is plain FTP.  None when the
    remote can't work (rclone refuses both at once) or a flag is unreadable."""
    implicit, explicit = _flag(fields, "tls"), _flag(fields, "explicit_tls")
    if implicit is None or explicit is None or (implicit and explicit):
        return None
    if implicit:
        return "ftps-implicit"
    if explicit:
        return "ftps"
    return "ftp"


def _read_remote(name: str | None) -> dict[str, str]:
    if name is None:
        name = _first_remote()
        if name is None:
            log.info("no rclone sftp or ftp remote found; skipping import")
            return {}
    if not name or name.startswith("-"):
        return {}
    out = _rclone("config", "show", name)
    if out is None:
        log.info("rclone remote %r not found", name)
        return {}

    fields: dict[str, str] = {}
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith("[") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key not in _SECRET_KEYS:
            fields[key] = value.strip()

    kind = fields.get("type")
    if kind == "sftp":
        protocol = "sftp"
        default_port = "22"
    elif kind == "ftp":
        protocol = _ftp_protocol(fields)
        if protocol is None:
            log.info("rclone remote %r has tls/explicit_tls settings that can't be used", name)
            return {}
        # rclone's own default for an ftp remote is 21 whatever its TLS
        # setting, so a remote that works without a port uses 21.
        default_port = "21"
    else:
        log.info("rclone remote %r is type %r, not sftp or ftp", name, kind)
        return {}

    result: dict[str, str] = {}
    host = fields.get("host", "")
    if host and is_valid_host(host):
        result["host"] = host
    user = fields.get("user", "")
    if user and is_valid_user(user):
        result["user"] = user
    port = fields.get("port", "")
    result["port"] = port if port.isdigit() and 1 <= int(port) <= 65535 else default_port
    result["protocol"] = protocol
    return result
