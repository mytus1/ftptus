"""Remote browsing over FTP and FTPS (ftplib), driven from the Qt thread.

FtpBackend has the same signals, properties and methods as
sftp.SftpBackend, so the main window can pick one by protocol and treat
them alike.  ftplib blocks, so each connection lives on its own worker
thread and every result reaches the GUI thread as a Qt signal:

  browse  signs in, lists folders and checks links; sends NOOP while idle
          so the server doesn't drop it
  size    a second connection for folder sizes, opened on the first request
          and closed again after a minute unused, so browsing carries on
          while a folder is measured (as SFTP's separate size lock does).
          When the server won't allow a second connection, sizes are
          measured on the browse connection instead.

Security:
  * FTPS: the certificate is decided (certs.py) straight after the TLS
    handshake, before USER/PASS, and nothing is sent in the clear when AUTH
    TLS is refused.  Plain FTP sends the password in the clear by definition.
  * Data connections are encrypted too (PROT P) and reuse the control
    connection's TLS session, which vsftpd, ProFTPD and Pure-FTPd require by
    default.  With a pinned (not CA-verified) certificate, a data connection
    that isn't a resumed session must present that same certificate.
  * Passive mode only.  The address in a PASV reply is ignored (ftplib's
    default): data connections go to the control connection's peer.
  * Everything the server sends is untrusted, as in sftp.py: names that are
    not one safe path component are left out, listings, replies and
    folder-size walks are capped, and every read has a timeout.
"""
from __future__ import annotations

import calendar
import dataclasses
import errno
import ftplib
import logging
import math
import os
import queue
import re
import selectors
import socket
import ssl
import sys
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone

from PySide6.QtCore import QObject, Signal

from . import certs
from . import remote_ops as ops
from .config import Settings
from .messages import _TOO_MANY
from .sftp import (_CACHE_MAX_ENTRIES, _DROPPED_SAMPLE, _MAX_LINK_STATS, _SIZE_PATH_BUDGET,
                   CONNECT_TIMEOUT, KEEPALIVE, MAX_LISTING_BYTES, MAX_LISTING_ENTRIES,
                   MAX_NAME_BYTES, SIZE_MAX_ENTRIES, SIZE_TIME_LIMIT, Listing, RemoteEntry,
                   SizeLimitError, _child_path, _name_ok, _normalise, start_folder_setting)
from .validation import has_control_chars, is_anonymous, is_safe_remote_path

log = logging.getLogger(__name__)

__all__ = ["FtpBackend", "Listing", "RemoteEntry", "SizeLimitError"]

FTP_PROTOCOLS = ("ftps", "ftps-implicit", "ftp")

# Any single read or write on a control or data connection.
COMMAND_TIMEOUT = 30
# The size connection is closed after this many seconds unused.
SIZE_IDLE_CLOSE = 60
# One listing's data must have arrived within this many seconds, so a server
# that trickles bytes can't hold the browse connection for ever.
LISTING_TIME_LIMIT = 300
# Time spent per listing finding out which symlinks point at folders (one
# CWD each, plus a SIZE for links to files).  Links past it stay files.
LINK_PROBE_TIME = 10.0
# Waiting for the final reply after a transfer was cut short.
_RESYNC_TIMEOUT = 10
# QUIT on disconnect: polite, but never worth waiting long for.
_QUIT_TIMEOUT = 3
# shutdown() gives the threads this long to finish; the window waits for it.
_SHUTDOWN_WAIT = 0.3
# One MLSD or LIST line: facts or ls columns, and a name.
_MAX_LINE = MAX_NAME_BYTES + 4096
# One reply on the control connection (a FEAT list, a banner).
_MAX_REPLY_LINES = 1000
_MAX_REPLY_BYTES = 256 * 1024
_READ_CHUNK = 256 * 1024

_AUTH_MODES = {
    "ftps": "Connected via FTPS",
    "ftps-implicit": "Connected via FTPS (implicit TLS)",
    "ftp": "Connected via FTP (not encrypted)",
}

# How servers word "it isn't there" and "you may not" in a 4xx/5xx reply.
_PERMISSION = re.compile(r"permission|access (is )?denied|not allowed|forbidden|not authori[sz]ed")
_MISSING = re.compile(
    r"no such|not found|does ?n[o']t exist|not exist|cannot find|can't find|couldn't find|"
    r"not a directory|failed to change directory|can't change directory|"
    r"cannot change directory|unknown (file|directory)")
# "It isn't there" in a reply to DELE, RMD or RNFR (not "not a directory").
_GONE = re.compile(r"no such|not found|does ?n[o']t exist|not exist|cannot find|can't find|"
                   r"couldn't find|unknown (file|directory)")
# The message of a connection we gave up on ourselves (connect/disconnect).
_CANCELLED = "Not connected."
# _measure's answer when a kept size connection turned out to be dead.
_RETRY = object()
# Replies to USER/PASS that mean "use FTPS", not "wrong password".
_NEEDS_TLS = re.compile(r"\btls\b|\bssl\b|encrypt|secure|cleartext|clear text")
# A "530 Too many connections" at login is a busy server, not a wrong
# password: lftp's segments often use up the server's per-address limit just
# as the browser reconnects.  The same words messages.py recognises.
_BUSY = re.compile(_TOO_MANY, re.IGNORECASE)
TOO_MANY_CONNECTIONS = ("The server has too many connections open from this computer right now "
                        "(it answered “{reply}”). Wait for a download to finish, or pause one, "
                        "then try again.")


# ---- errors ----------------------------------------------------------------
class _ConnectError(Exception):
    """Connecting failed; kind is one of auth / cert / other."""

    def __init__(self, kind: str, message: str, certificate=None) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.certificate = certificate


class DataConnectionError(Exception):
    """A data connection failed; the control connection is still usable.

    owes_reply: the server already answered the command with a 1xx and
    still owes its final reply (e.g. the TLS handshake failed after it)."""

    def __init__(self, message: str, owes_reply: bool = False) -> None:
        super().__init__(message)
        self.owes_reply = owes_reply


class _Deadline(Exception):
    """A transfer took longer than it was allowed."""


class ConnectionDesync(Exception):
    """The control connection is out of step or gone."""


def _code(exc: BaseException) -> str:
    return str(exc)[:3]


def _short(exc: BaseException) -> str:
    """A server reply or error as one short, printable line."""
    text = certs.printable(exc, 300)
    return text or type(exc).__name__


def _describe(exc: BaseException) -> str:
    """"<Type>: <detail>", as sftp.py reports errors."""
    if isinstance(exc, EOFError):
        return "EOFError: the server closed the connection"
    if isinstance(exc, TimeoutError) and not str(exc):
        return "TimeoutError: timed out"
    return f"{type(exc).__name__}: {_short(exc)}"


def _classify(exc: BaseException) -> str:
    """reply: the server answered with an error, the connection is fine.
    data: a data connection failed.  deadline: too slow.  lost: the control
    connection is gone or out of step.  bug: anything else."""
    if isinstance(exc, DataConnectionError):
        return "data"
    if isinstance(exc, _Deadline):
        return "deadline"
    if isinstance(exc, (ftplib.error_perm, ftplib.error_temp)):
        return "lost" if _code(exc) == "421" else "reply"
    if isinstance(exc, (ConnectionDesync, ftplib.Error, OSError, EOFError, UnicodeError)):
        return "lost"
    return "bug"


def _op_reason(exc: BaseException) -> str:
    """Why a request to change something failed, as half a sentence."""
    if isinstance(exc, (ftplib.error_perm, ftplib.error_temp)):
        if _code(exc) == "421":
            return ops.LOST
        low = str(exc).lower()
        if _PERMISSION.search(low):
            return ops.PERMISSION
        if _GONE.search(low):
            return ops.MISSING
        return ops.server_said(_short(exc))
    if isinstance(exc, ftplib.error_reply):
        return ops.server_said(_short(exc))
    if isinstance(exc, (_Deadline, TimeoutError)):
        return ops.TOO_SLOW
    if isinstance(exc, DataConnectionError):
        return "the data connection to the server failed"
    if isinstance(exc, (ConnectionDesync, OSError, EOFError, ftplib.Error, UnicodeError)):
        return ops.LOST
    return ops.server_said(_describe(exc))


def _check_command_path(path: str) -> None:
    """A path at the end of an FTP command line: one that ends in a space
    could reach a server that trims lines as another name, so it isn't
    sent (OpError)."""
    if path != path.rstrip():
        raise ops.OpError(f"This app can't change “{ops.shown(ops.name_of(path))}” over FTP: "
                          "the name ends with a space.")


def _listing_error(key: str, exc: BaseException) -> str:
    """listing_failed's message, worded as sftp.py words it."""
    if isinstance(exc, (ftplib.error_perm, ftplib.error_temp)):
        low = str(exc).lower()
        if _PERMISSION.search(low):
            return f"Permission denied: {key}"
        if _MISSING.search(low):
            return f"No such directory: {key}"
    if isinstance(exc, _Deadline):
        return f"TimeoutError: the listing took longer than {LISTING_TIME_LIMIT} seconds"
    return _describe(exc)


# ---- dropped names, logged once per listing ------------------------------------
class _Dropped:
    """Names left out of one listing, reported in a single log line."""

    __slots__ = ("count", "malformed", "sample")

    def __init__(self) -> None:
        self.count = 0
        self.malformed = 0
        self.sample: list[str] = []

    def add(self, name: str) -> None:
        self.count += 1
        if len(self.sample) < _DROPPED_SAMPLE:
            self.sample.append(name)

    def report(self, where: str) -> None:
        if self.count:
            more = f" and {self.count - len(self.sample)} more" if self.count > len(self.sample) else ""
            log.warning("left out %d unsafe or duplicate name(s) in %r: %r%s",
                        self.count, where, self.sample, more)
        if self.malformed:
            log.warning("left out %d malformed listing line(s) in %r", self.malformed, where)


# ---- MLSD and LIST parsing -------------------------------------------------------
_SKIP = object()     # a line that is valid but not an entry ("total 12", ".", "..")

_MLSD_TIME = re.compile(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?:\.(\d{1,9}))?$")
_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
# A Unix `ls -l` line: the mode, then (after link count, owner and group, any
# of which may be missing) the size and the date, then exactly one space and
# the name.  The date is "Mar  3 12:34", "Mar  3  2025" or "2025-03-03 12:34".
_UNIX_MODE = re.compile(r"^[-a-zA-Z?][-rwxsStTlL?]{9}[.+@]?(?=\s)")
_UNIX_TAIL = re.compile(
    r"\s(?P<size>\d+)\s+"
    r"(?:(?P<mon>[^\s\d]{3,4}\.?)\s+(?P<day>\d{1,2})"
    r"|(?P<iy>\d{4})-(?P<im>\d{1,2})-(?P<id>\d{1,2}))\s+"
    r"(?P<when>\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?|\d{4})"
    r" (?P<name>.+)$")
# DOS/IIS: "03-03-26  12:34PM  <DIR>  name" or "03-03-2026  12:34  1234 name".
# The spaces are possessive (*+, ++): a hostile line of thousands of them
# would otherwise be tried every way they can be split, holding up the window.
_DOS_LINE = re.compile(
    r"^(?:(?P<m>\d{1,2})-(?P<d>\d{1,2})-(?P<y>\d{2}|\d{4})|(?P<iy>\d{4})-(?P<im>\d{1,2})-(?P<id>\d{1,2}))"
    r"\s+(?P<h>\d{1,2}):(?P<mi>\d{2})(?:\s*+(?P<ampm>[AaPp][Mm]))?\s++"
    r"(?:(?P<dir><DIR>)|(?P<size>\d[\d,]*))\s+(?P<name>.+)$")


def _sane_mtime(value: float) -> float:
    return value if math.isfinite(value) and abs(value) <= 1e11 else 0.0


def _mlsd_time(value: str | None) -> float:
    """A MLSD modify fact (UTC, YYYYMMDDHHMMSS[.sss]) as a timestamp; 0 if unknown."""
    m = _MLSD_TIME.match(value or "")
    if not m:
        return 0.0
    try:
        stamp = calendar.timegm(datetime(*(int(g) for g in m.groups()[:6])).timetuple())
    except (ValueError, OverflowError):
        return 0.0
    frac = float(f"0.{m.group(7)}") if m.group(7) else 0.0
    return _sane_mtime(stamp + frac)


def _size_value(raw: str | None) -> int | None:
    if raw is None or not raw.isascii() or not raw.isdigit() or len(raw) > 30:
        return None                     # int() refuses "²" and thousands of digits
    size = int(raw)
    return size if size < 2 ** 63 else None


def parse_mlsd_line(line: str):
    """(name, kind, size, mtime) for one MLSD line, kind "d", "f" or "l";
    _SKIP for the folder itself and its parent; None when malformed."""
    facts_part, sep, name = line.partition(" ")
    if not sep or not name:
        return None
    facts: dict[str, str] = {}
    for fact in facts_part.split(";"):
        if not fact:
            continue
        key, eq, value = fact.partition("=")
        if not eq:
            return None
        facts[key.strip().lower()] = value
    kind_fact = facts.get("type", "").lower()
    if kind_fact in ("cdir", "pdir") or name in (".", ".."):
        return _SKIP
    if kind_fact == "dir":
        kind = "d"
    elif kind_fact.startswith("os.unix=slink") or kind_fact.startswith("os.unix=symlink") \
            or kind_fact.startswith("os.unix=link"):
        kind = "l"
    else:
        kind = "f"                  # file, or a device or something else odd
    size = 0
    if "size" in facts:
        size = _size_value(facts["size"])
        if size is None:
            return None
    return name, kind, size, _mlsd_time(facts.get("modify"))


def _unix_mtime(m: re.Match, now: datetime) -> float:
    try:
        if m.group("iy"):
            year, month, day = int(m.group("iy")), int(m.group("im")), int(m.group("id"))
        else:
            month = _MONTHS.get(m.group("mon").rstrip(".").lower()[:3])
            if month is None:
                return 0.0          # a month name in another language
            day = int(m.group("day"))
            year = now.year
        when = m.group("when")
        if ":" in when:
            hour, minute = (int(x) for x in when.split(":")[:2])
            stamp = datetime(year, month, day, hour, minute, tzinfo=timezone.utc)
            # ls shows a time instead of a year for the last six months, so
            # a date ahead of today is from last year.
            if not m.group("iy") and stamp > now + timedelta(days=1):
                stamp = stamp.replace(year=year - 1)
        else:
            stamp = datetime(int(when), month, day, tzinfo=timezone.utc)
        return _sane_mtime(stamp.timestamp())
    except (ValueError, OverflowError):
        return 0.0


def _dos_mtime(m: re.Match) -> float:
    try:
        if m.group("iy"):
            year, month, day = int(m.group("iy")), int(m.group("im")), int(m.group("id"))
        else:
            month, day, year = int(m.group("m")), int(m.group("d")), int(m.group("y"))
            if year < 100:
                year += 2000 if year < 70 else 1900
        hour, minute = int(m.group("h")), int(m.group("mi"))
        ampm = (m.group("ampm") or "").lower()
        if ampm == "pm" and hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
        return _sane_mtime(datetime(year, month, day, hour, minute, tzinfo=timezone.utc).timestamp())
    except (ValueError, OverflowError):
        return 0.0


def parse_list_line(line: str, now: datetime | None = None):
    """(name, kind, size, mtime) for one LIST line, in Unix `ls -l` or
    DOS/IIS style; _SKIP for "total N", "." and ".."; None when malformed."""
    if line.startswith("total ") and line[6:].strip().isdigit():
        return _SKIP
    now = now or datetime.now(timezone.utc)
    mode = _UNIX_MODE.match(line)
    if mode:
        m = _UNIX_TAIL.search(line, mode.end())
        if not m:
            return None
        kind = {"d": "d", "l": "l"}.get(line[0].lower(), "f")
        name = m.group("name")
        if kind == "l" and " -> " in name:
            name = name.split(" -> ", 1)[0]
        if name in (".", ".."):
            return _SKIP
        size = _size_value(m.group("size"))
        if size is None:
            return None
        return name, kind, size, _unix_mtime(m, now)
    m = _DOS_LINE.match(line)
    if m:
        name = m.group("name")
        if name in (".", ".."):
            return _SKIP
        if m.group("dir"):
            return name, "d", 0, _dos_mtime(m)
        size = _size_value(m.group("size").replace(",", ""))
        if size is None:
            return None
        return name, "f", size, _dos_mtime(m)
    return None


def _list_link_names(line: str) -> list[str]:
    """For a Unix LIST line of a link ("lrwx… name -> target"), every name
    it could be: "a -> b -> c" is a link called "a" or "a -> b" (or a whole
    "a -> b -> c" whose target wasn't shown).  [] for anything else."""
    mode = _UNIX_MODE.match(line)
    if not mode or line[:1].lower() != "l":
        return []
    m = _UNIX_TAIL.search(line, mode.end())
    if not m:
        return []
    full = m.group("name")
    names = [full]
    at = full.find(" -> ")
    while at > 0:
        names.append(full[:at])
        at = full.find(" -> ", at + 1)
    return names


def _sendable_name(name: str) -> bool:
    """A name found inside a folder being deleted that can be sent back in
    an FTP command as it is: one component (not "." or "..", no "/"),
    nothing that ends a command line (CR, LF, NUL), valid UTF-8.  Other
    control characters are fine: the name only goes back to the server."""
    if not name or name in (".", "..") or "/" in name or any(c in name for c in "\r\n\0"):
        return False
    try:
        return len(name.encode("utf-8")) <= MAX_NAME_BYTES
    except UnicodeEncodeError:              # bytes that weren't UTF-8 (surrogates)
        return False


class _ListingParser:
    """Turns MLSD or LIST output into RemoteEntry objects as it arrives.

    Lines that are too long, malformed, unsafe or duplicated are left out
    (an over-long line is skipped without being buffered); after `limit`
    entries the rest are ignored and `truncated` is set.

    permissive=True (deleting a folder): every name that can be sent back
    (_sendable_name) is kept, those that can't are collected in `refused`,
    and a LIST's links are collected in `links` by every name they could
    have (_list_link_names).
    """

    def __init__(self, parent: str, mlsd: bool, *, limit: int | None = None,
                 dropped: _Dropped | None = None, now: datetime | None = None,
                 permissive: bool = False) -> None:
        self.parent = parent
        self.mlsd = mlsd
        self.limit = MAX_LISTING_ENTRIES if limit is None else limit
        self.report = dropped is None
        self.dropped = dropped if dropped is not None else _Dropped()
        self.entries: list[RemoteEntry] = []
        self.truncated = False
        self.permissive = permissive
        self.refused: list[str] = []
        self.links: set[str] = set()
        self._now = now or datetime.now(timezone.utc)
        self._seen: set[str] = set()
        self._tail = b""
        self._skipping = False

    def feed(self, data: bytes) -> None:
        start = 0
        while not self.truncated:
            nl = data.find(b"\n", start)
            if nl < 0:
                if not self._skipping:
                    piece = data[start:]
                    if len(self._tail) + len(piece) > _MAX_LINE:
                        self._tail = b""
                        self._skipping = True
                        self.dropped.malformed += 1
                    else:
                        self._tail += piece
                return
            piece = data[start:nl]
            start = nl + 1
            if self._skipping:
                self._skipping = False
                continue
            line = self._tail + piece if self._tail else piece
            self._tail = b""
            if len(line) > _MAX_LINE:
                self.dropped.malformed += 1
                continue
            self._line(line)

    def finish(self) -> None:
        """End of data: a last line without its newline still counts."""
        if self._tail and not self._skipping and not self.truncated:
            self._line(self._tail)
        self._tail = b""
        self._skipping = False

    def _line(self, raw: bytes) -> None:
        if raw.endswith(b"\r"):
            raw = raw[:-1]
        if not raw.strip():
            return
        # surrogateescape: an undecodable name fails _name_ok and is left out
        # instead of failing the folder.
        text = raw.decode("utf-8", "surrogateescape")
        record = parse_mlsd_line(text) if self.mlsd else parse_list_line(text, self._now)
        if record is _SKIP:
            return
        if record is None:
            self.dropped.malformed += 1
            return
        name, kind, size, mtime = record
        if self.permissive:
            if not self.mlsd and kind == "l":
                self.links.update(_list_link_names(text))
            if name in self._seen:
                self.dropped.add(name)
                return
            if not _sendable_name(name):
                self.refused.append(name)
                return
        elif not _name_ok(name) or name in self._seen:
            self.dropped.add(name)
            return
        if len(self.entries) >= self.limit:
            self.truncated = True
            return
        self._seen.add(name)
        is_dir = kind == "d"
        self.entries.append(RemoteEntry(
            name=name, path=_child_path(self.parent, name), is_dir=is_dir,
            size=0 if is_dir else size, mtime=mtime, is_link=kind == "l"))


def _parse_feat(reply: str) -> tuple[set[str], str]:
    """(feature names in upper case, the MLST facts string) from a FEAT reply."""
    features: set[str] = set()
    mlst = ""
    for line in reply.split("\n")[1:]:
        if line[:3].isdigit() and line[3:4] in (" ", ""):
            break                   # the closing "211 End"
        word, _, rest = line.strip().partition(" ")
        word = word.upper()
        if word:
            features.add(word)
            if word == "MLST":
                mlst = rest.strip()
    return features, mlst


# ---- ftplib, hardened -------------------------------------------------------------
def _hard_shutdown(sock) -> None:
    """Wake any thread blocked on `sock` (from another thread): shut down
    the connection itself, not the Python object, so a TLS socket's state is
    left alone for its owner to clean up."""
    if sock is None:
        return
    try:
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except (OSError, ValueError, TypeError):
        pass


def _close_quietly(sock) -> None:
    try:
        sock.close()
    except Exception:  # noqa: BLE001
        pass


class _Hardened:
    """Mixin for ftplib's classes: replies decoded leniently and capped,
    passive data connections only (whose failures are told apart from the
    control connection's), and the open data connection kept where another
    thread can cut it."""

    data_conn = None
    expected_der: bytes | None = None   # pinned certificate the data connections must show
    data_session_reused: bool | None = None
    pipeline_data = True                # send the command while the data connection is made

    def _prepare(self, host, port, timeout, source_address) -> None:
        if host != "":
            self.host = host
        if port > 0:
            self.port = port
        if timeout != -999:
            self.timeout = timeout
        if source_address is not None:
            self.source_address = source_address
        if self.timeout is not None and not self.timeout:
            raise ValueError("Non-blocking socket (timeout=0) is not supported")
        sys.audit("ftplib.connect", self, self.host, self.port)

    def _make_file(self) -> None:
        self.file = self.sock.makefile("r", encoding="utf-8", errors="surrogateescape")

    def connect(self, host="", port=0, timeout=-999, source_address=None):
        self._prepare(host, port, timeout, source_address)
        self.sock = socket.create_connection((self.host, self.port), self.timeout,
                                             source_address=self.source_address)
        self.af = self.sock.family
        self._make_file()
        self.welcome = self.getresp()
        return self.welcome

    def sendcmd(self, cmd):
        # ftplib looks for the address in PASV's reply with a regular
        # expression that takes minutes over a long run of digits.
        resp = super().sendcmd(cmd)
        return resp[:512] if cmd == "PASV" else resp

    def getmultiline(self):
        line = self.getline()
        if line[3:4] == "-":
            code = line[:3]
            lines = [line]
            size = len(line)
            while True:
                nextline = self.getline()
                lines.append(nextline)
                size += len(nextline)
                if len(lines) > _MAX_REPLY_LINES or size > _MAX_REPLY_BYTES:
                    raise ftplib.error_proto("the server sent an endless reply")
                if nextline[:3] == code and nextline[3:4] != "-":
                    break
            line = "\n".join(lines)
        return line

    def ntransfercmd(self, cmd, rest=None):
        host, port = self.makepasv()
        if rest is None and self.pipeline_data:
            return self._pipelined_transfer(cmd, host, port)
        try:
            conn = socket.create_connection((host, port), self.timeout,
                                            source_address=self.source_address)
        except OSError as exc:
            raise DataConnectionError(f"couldn't open a data connection: {_describe(exc)}") from exc
        self.data_conn = conn
        try:
            if rest is not None:
                self.sendcmd(f"REST {rest}")
            resp = self.sendcmd(cmd)
            if resp[0] == "2":          # some servers send a 200 before the 150
                resp = self.getresp()
            if resp[0] != "1":
                raise ftplib.error_reply(resp)
        except BaseException:
            self.data_conn = None
            conn.close()
            raise
        try:
            conn = self._secure_data(conn)
        except DataConnectionError:
            self.data_conn = None
            raise
        self.data_conn = conn
        return conn, None

    def _pipelined_transfer(self, cmd, host, port):
        """The command goes out while the data connection is still being
        made, saving a round trip per listing.  Servers wait for the data
        connection before they answer (they must, for clients that connect
        late), as FileZilla and curl rely on too.  If the connection then
        fails, the server still owes its reply (usually a 425) and this
        connection connects first from then on."""
        try:
            conn = _connect_later(host, port, self.source_address)
        except OSError as exc:
            raise DataConnectionError(f"couldn't open a data connection: {_describe(exc)}") from exc
        self.data_conn = conn
        try:
            self.putcmd(cmd)
            try:
                _connected(conn, self.timeout)
            except OSError as exc:
                self.pipeline_data = False
                raise DataConnectionError(f"couldn't open a data connection: {_describe(exc)}",
                                          owes_reply=True) from exc
            resp = self.getresp()
            if resp[0] == "2":          # some servers send a 200 before the 150
                resp = self.getresp()
            if resp[0] != "1":
                raise ftplib.error_reply(resp)
        except BaseException:
            self.data_conn = None
            conn.close()
            raise
        try:
            conn = self._secure_data(conn)
        except DataConnectionError:
            self.data_conn = None
            raise
        self.data_conn = conn
        return conn, None

    def _secure_data(self, conn):
        return conn


def _connect_later(host: str, port: int, source_address=None) -> socket.socket:
    """A TCP connection to host:port, started but not waited for.  `host` is
    the control connection's peer address (numeric), so nothing is looked up."""
    family, kind, proto, _, address = socket.getaddrinfo(
        host, port, 0, socket.SOCK_STREAM, 0, socket.AI_NUMERICHOST)[0]
    sock = socket.socket(family, kind, proto)
    try:
        if source_address:
            sock.bind(source_address)
        sock.setblocking(False)
        err = sock.connect_ex(address)
        if err not in (0, errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EAGAIN):
            raise OSError(err, os.strerror(err))
    except BaseException:
        sock.close()
        raise
    return sock


def _connected(sock: socket.socket, timeout: float | None) -> None:
    """Wait for a connection _connect_later started; raise OSError (or
    TimeoutError) when it failed.  The socket blocks again afterwards."""
    if not isinstance(timeout, (int, float)):
        timeout = None                  # ftplib's "global default" stand-in
    with selectors.DefaultSelector() as selector:
        selector.register(sock, selectors.EVENT_WRITE)
        if not selector.select(timeout):
            raise TimeoutError("timed out")
    err = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
    if err:
        raise OSError(err, os.strerror(err))
    sock.settimeout(timeout)


class _PlainFTP(_Hardened, ftplib.FTP):
    pass


class _ExplicitTLS(_Hardened, ftplib.FTP_TLS):
    """FTPS with AUTH TLS."""

    def auth(self):
        if isinstance(self.sock, ssl.SSLSocket):
            raise ValueError("Already using TLS")
        resp = self.voidcmd("AUTH TLS")
        self.sock = self.context.wrap_socket(self.sock, server_hostname=self.host)
        self._make_file()
        return resp

    def _secure_data(self, conn):
        if not self._prot_p:
            return conn
        # Reuse the control connection's TLS session: vsftpd, ProFTPD and
        # Pure-FTPd refuse data connections that don't, by default.
        session = getattr(self.sock, "session", None)
        try:
            tls = self.context.wrap_socket(conn, server_hostname=self.host, session=session)
        except (ssl.SSLError, OSError) as exc:
            conn.close()
            raise DataConnectionError(f"the data connection's TLS handshake failed: {_describe(exc)}",
                             owes_reply=True) from exc
        self.data_session_reused = tls.session_reused
        if self.expected_der is not None and not tls.session_reused \
                and tls.getpeercert(binary_form=True) != self.expected_der:
            tls.close()
            raise DataConnectionError("the data connection showed a different certificate "
                             "from the one trusted for this server", owes_reply=True)
        return tls


class _ImplicitTLS(_ExplicitTLS):
    """FTPS with TLS from the first byte (usually port 990)."""

    def connect(self, host="", port=0, timeout=-999, source_address=None):
        self._prepare(host, port, timeout, source_address)
        raw = socket.create_connection((self.host, self.port), self.timeout,
                                       source_address=self.source_address)
        self.af = raw.family
        self.sock = raw                 # so abort() can reach it during the handshake
        try:
            self.sock = self.context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise
        self._make_file()
        self.welcome = self.getresp()
        return self.welcome


_FTP_CLASSES = {"ftp": _PlainFTP, "ftps": _ExplicitTLS, "ftps-implicit": _ImplicitTLS}


# ---- one signed-in connection ----------------------------------------------------
class _Session:
    """One FTP connection.  Used by one worker thread at a time; abort() may
    be called from any thread."""

    def __init__(self, protocol: str, host: str, port: int, pipeline_data: bool = True) -> None:
        self.protocol = protocol
        self.host = host
        self.port = port
        self.ftp = None
        self.der: bytes | None = None   # the accepted certificate (FTPS)
        self.pinned = False             # accepted as the trusted certificate, not by a CA
        self.mlsd = False
        self.can_size = False
        self.list_cmd = "LIST -a"
        self.aborted = False            # closed under it by another thread
        self.broken = False             # out of step: don't use it again
        self.last_used = time.monotonic()
        self.last_asked = self.last_used    # the last size asked for (size connection)
        self.gen = 0                    # the backend's connect generation it belongs to
        self.binary = False             # TYPE I sent (SIZE needs it; listings don't)
        self.pipeline_data = pipeline_data  # see _Hardened._pipelined_transfer

    # ---- life cycle --------------------------------------------------
    def abort(self) -> None:
        self.aborted = True
        ftp = self.ftp
        if ftp is not None:
            _hard_shutdown(getattr(ftp, "data_conn", None))
            _hard_shutdown(getattr(ftp, "sock", None))

    def close(self, polite: bool = False) -> None:
        ftp, self.ftp = self.ftp, None
        if ftp is None:
            return
        if polite and not self.aborted and not self.broken and ftp.sock is not None:
            try:
                ftp.sock.settimeout(_QUIT_TIMEOUT)
                ftp.voidcmd("QUIT")
            except Exception:  # noqa: BLE001 - leaving anyway
                pass
        if getattr(ftp, "data_conn", None) is not None:
            _close_quietly(ftp.data_conn)
        try:
            ftp.close()
        except Exception:  # noqa: BLE001
            pass

    def _check(self) -> None:
        if self.aborted:
            raise _ConnectError("other", _CANCELLED)

    # ---- connecting --------------------------------------------------
    def _new_ftp(self, ctx=None):
        cls = _FTP_CLASSES[self.protocol]
        ftp = cls(timeout=CONNECT_TIMEOUT) if ctx is None else cls(context=ctx, timeout=CONNECT_TIMEOUT)
        ftp.passiveserver = True
        ftp.trust_server_pasv_ipv4_address = False
        ftp.pipeline_data = self.pipeline_data
        self.ftp = ftp
        return ftp

    def _greet(self, ftp) -> None:
        """Connect and read the banner (and for implicit FTPS, shake hands)."""
        self._check()
        try:
            ftp.connect(self.host, self.port)
        except ssl.SSLCertVerificationError:
            raise
        except ssl.SSLError as exc:
            raise _ConnectError("other", "The secure (TLS) connection failed: "
                                f"{certs.printable(exc.reason or exc)}") from exc
        except (ftplib.error_perm, ftplib.error_temp) as exc:
            raise _ConnectError("other", f"The server didn't accept the connection: {_short(exc)}") from exc
        except OSError as exc:
            # Named, so the window can say which address couldn't be found
            # or which port refused (messages.friendly_connect_error).
            raise _ConnectError("other", f"Couldn't connect to {self.host} on port {self.port}: "
                                         f"{_describe(exc)}") from exc
        except (EOFError, ftplib.Error, UnicodeError) as exc:
            raise _ConnectError("other", _describe(exc)) from exc
        self._check()

    def connect_plain(self) -> None:
        self._greet(self._new_ftp())

    def _tls_handshake(self, verify: bool) -> bytes:
        """A connection with TLS set up (verifying or not); the certificate."""
        ftp = self._new_ftp(certs.verifying_context() if verify else certs.unverified_context())
        self._greet(ftp)
        if self.protocol == "ftps":
            try:
                ftp.auth()
            except ssl.SSLCertVerificationError:
                raise
            except (ftplib.error_perm, ftplib.error_temp, ftplib.error_reply) as exc:
                raise _ConnectError(
                    "other", "The server doesn't support FTPS with explicit TLS: it answered "
                             f"“{_short(exc)}” to AUTH TLS.") from exc
            except ssl.SSLError as exc:
                raise _ConnectError("other", "The secure (TLS) connection failed: "
                                    f"{certs.printable(exc.reason or exc)}") from exc
            except (OSError, EOFError, ftplib.Error, UnicodeError) as exc:
                raise _ConnectError("other", _describe(exc)) from exc
        self._check()
        der = ftp.sock.getpeercert(binary_form=True) if isinstance(ftp.sock, ssl.SSLSocket) else None
        if not der:
            raise _ConnectError("other", "The server didn't send a certificate.")
        return der

    def _drop_ftp(self) -> None:
        ftp, self.ftp = self.ftp, None
        if ftp is not None:
            try:
                ftp.close()
            except Exception:  # noqa: BLE001
                pass

    def _cert_error(self, der: bytes | None, exc: ssl.SSLCertVerificationError) -> _ConnectError:
        code = getattr(exc, "verify_code", None)
        message = getattr(exc, "verify_message", "") or str(exc)
        if der is None:
            return _ConnectError(
                "cert", f"The certificate of {certs.printable(self.host)} isn't trusted: "
                        f"{certs.printable(message)}.")
        info = certs.describe(self.host, self.port, der, trusted_by_system=False,
                              verify_code=code, verify_message=message)
        return _ConnectError("cert", certs.failure_message(info), info)

    def connect_tls(self) -> None:
        """Set up TLS and decide on the certificate, before anything is
        sent that could identify the user.  Raises _ConnectError("cert")
        when it isn't trusted."""
        pin = certs.pinned(self.host, self.port)
        if pin is not None:
            der = self._tls_handshake(verify=False)
            if certs.decide(self.host, self.port, der, False) is None:
                self.der, self.pinned = der, True
                return
            # Not the trusted certificate.  It may be one a certificate
            # authority vouches for now, which is accepted as anywhere else.
            self._drop_ftp()
            try:
                self.der = self._tls_handshake(verify=True)
            except ssl.SSLCertVerificationError as exc:
                self._drop_ftp()
                raise self._cert_error(der, exc) from None
            return
        try:
            self.der = self._tls_handshake(verify=True)
        except ssl.SSLCertVerificationError as exc:
            self._drop_ftp()
            der = None
            try:
                der = self._tls_handshake(verify=False)   # only to say what's wrong
            except Exception:  # noqa: BLE001 - the verification error is the answer
                der = None
            finally:
                self._drop_ftp()
            raise self._cert_error(der, exc) from None

    def login(self, user: str, password: str | None) -> None:
        ftp = self.ftp
        if self.protocol != "ftp" and not isinstance(ftp.sock, ssl.SSLSocket):
            raise _ConnectError("other", "The secure connection wasn't set up.")   # never send it in the clear
        if password is None and not is_anonymous(user):
            raise _ConnectError("auth", "A password is needed to sign in to this server.")
        try:
            ftp.sock.settimeout(COMMAND_TIMEOUT)
            ftp.timeout = COMMAND_TIMEOUT
            ftplib.FTP.login(ftp, user, password or "")
        except (ftplib.error_perm, ftplib.error_temp, ftplib.error_reply) as exc:
            text = _short(exc)
            if _NEEDS_TLS.search(text.lower()) and self.protocol == "ftp":
                raise _ConnectError(
                    "other", f"The server only accepts encrypted connections (FTPS): {text}") from exc
            if _BUSY.search(text):
                raise _ConnectError("other", TOO_MANY_CONNECTIONS.format(reply=text)) from exc
            if isinstance(exc, ftplib.error_perm) and _code(exc) == "530":
                raise _ConnectError("auth", text) from exc
            raise _ConnectError("other", text) from exc
        except (OSError, EOFError, ftplib.Error, UnicodeError) as exc:
            raise _ConnectError("other", _describe(exc)) from exc
        self._check()
        if self.protocol != "ftp":
            try:
                ftp.prot_p()
            except (ftplib.error_perm, ftplib.error_temp, ftplib.error_reply) as exc:
                raise _ConnectError(
                    "other", f"The server won't encrypt file listings (PROT P): {_short(exc)}") from exc
            except (OSError, EOFError, ftplib.Error, UnicodeError) as exc:
                raise _ConnectError("other", _describe(exc)) from exc
            if self.pinned:
                ftp.expected_der = self.der

    def setup(self) -> None:
        """Features: MLSD, SIZE, UTF-8 names.  Binary mode (for SIZE) waits
        until the first SIZE: a round trip less when connecting."""
        ftp = self.ftp
        try:
            try:
                reply = ftp.sendcmd("FEAT")
            except (ftplib.error_perm, ftplib.error_temp) as exc:
                if _code(exc) == "421":
                    raise
                reply = ""
            features, mlst_facts = _parse_feat(reply)
            if "UTF8" in features:
                self._optional("OPTS UTF8 ON")
            if "MLST" in features:
                self.mlsd = True
                facts = {f.rstrip("*").lower(): f.endswith("*")
                         for f in mlst_facts.split(";") if f}
                wanted = [f for f in ("type", "size", "modify") if f in facts]
                if not all(facts[f] for f in wanted):
                    self._optional("OPTS MLST " + "".join(f + ";" for f in wanted))
            self.can_size = "SIZE" in features
        except (OSError, EOFError, ftplib.Error, UnicodeError) as exc:
            raise _ConnectError("other", _describe(exc)) from exc

    def _optional(self, command: str) -> None:
        try:
            self.ftp.sendcmd(command)
        except (ftplib.error_perm, ftplib.error_temp) as exc:
            if _code(exc) == "421":
                raise
            log.debug("server refused %r: %s", command, exc)

    def home(self) -> str:
        """The folder the server put us in (PWD), absolute; raises _ConnectError."""
        try:
            raw = ftplib.parse257(self.ftp.sendcmd("PWD"))
        except (ftplib.error_perm, ftplib.error_temp, ftplib.error_reply) as exc:
            raise _ConnectError(
                "other", f"Couldn't find the home folder on the server: {_short(exc)}") from exc
        except (OSError, EOFError, ftplib.Error, UnicodeError) as exc:
            raise _ConnectError("other", _describe(exc)) from exc
        if not is_safe_remote_path(raw):
            raise _ConnectError(
                "other", "The home folder on the server has a name this app can't use: "
                         f"{certs.printable(repr(raw))}. Choose a start folder in Settings.")
        return raw.rstrip("/") or "/"

    # ---- requests ----------------------------------------------------
    def noop(self) -> None:
        self.ftp.voidcmd("NOOP")
        self.last_used = time.monotonic()

    def _resync(self) -> bool:
        """After a transfer was cut short: read its final reply (226, 426 or
        451, whichever) so the control connection stays in step."""
        sock = self.ftp.sock
        try:
            sock.settimeout(_RESYNC_TIMEOUT)
            self.ftp.getresp()
        except (ftplib.error_perm, ftplib.error_temp):
            pass                        # an error reply is still the reply
        except Exception:  # noqa: BLE001
            return False
        finally:
            try:
                sock.settimeout(COMMAND_TIMEOUT)
            except OSError:
                pass
        return True

    def _transfer(self, command: str, parser: _ListingParser, deadline: float) -> _ListingParser:
        """Run a listing command and feed its data to `parser`, within the
        byte cap and the deadline."""
        ftp = self.ftp
        self.last_used = time.monotonic()
        try:
            conn = ftp.transfercmd(command)
        except DataConnectionError as exc:
            self.pipeline_data = getattr(ftp, "pipeline_data", True)
            if exc.owes_reply and not self._resync():
                self.broken = True
            raise
        complete = False
        failure: BaseException | None = None
        received = 0
        try:
            while True:
                if time.monotonic() > deadline:
                    failure = _Deadline()
                    break
                data = conn.recv(_READ_CHUNK)
                if not data:
                    complete = True
                    break
                received += len(data)
                if received > MAX_LISTING_BYTES:
                    parser.feed(data[: len(data) - (received - MAX_LISTING_BYTES)])
                    parser.truncated = True
                    break
                parser.feed(data)
                if parser.truncated:
                    break
            if complete:
                parser.finish()
                if isinstance(conn, ssl.SSLSocket):
                    try:
                        conn.unwrap()
                    except (ssl.SSLError, OSError, ValueError):
                        pass
        except OSError as exc:            # timeouts and TLS errors on the data connection
            failure = exc
        finally:
            ftp.data_conn = None
            _close_quietly(conn)
        self.last_used = time.monotonic()
        if complete:
            ftp.voidresp()
            return parser
        if not self._resync():
            self.broken = True
            if failure is not None and not isinstance(failure, _Deadline):
                raise ConnectionDesync(_describe(failure)) from failure
        if failure is None:
            return parser               # cut short at a cap: still a listing
        if isinstance(failure, _Deadline):
            raise failure
        raise DataConnectionError(f"the data connection failed: {_describe(failure)}") from failure

    def read_folder(self, path: str, *, limit: int | None = None,
                    dropped: _Dropped | None = None,
                    deadline: float | None = None, permissive: bool = False,
                    force_list: bool = False) -> _ListingParser:
        """One folder's safe entries (links not yet classified).
        permissive: see _ListingParser; force_list: LIST even where MLSD
        works (it shows links as links, MLSD on some servers doesn't)."""
        deadline = deadline if deadline is not None else time.monotonic() + LISTING_TIME_LIMIT

        def parser(mlsd: bool) -> _ListingParser:
            return _ListingParser(path, mlsd, limit=limit, dropped=dropped, permissive=permissive)

        if self.mlsd and not force_list:
            try:
                return self._transfer(f"MLSD {path}", parser(True), deadline)
            except ftplib.error_perm as exc:
                if _code(exc) not in ("500", "502"):
                    raise
                log.info("MLSD was advertised but refused (%s); using LIST", _short(exc))
                self.mlsd = False
        self.ftp.cwd(path)
        try:
            return self._transfer(self.list_cmd, parser(False), deadline)
        except ftplib.error_perm:
            if self.list_cmd == "LIST":
                raise
            # Some servers read "-a" as a file name.
            result = self._transfer("LIST", parser(False), deadline)
            self.list_cmd = "LIST"
            return result

    def file_size(self, path: str) -> int | None:
        if not self.can_size:
            return None
        if not self.binary:
            self._optional("TYPE I")    # some servers refuse SIZE in ASCII mode
            self.binary = True
        try:
            size = self.ftp.size(path)
        except (ftplib.error_perm, ftplib.error_temp) as exc:
            if _code(exc) == "421":
                raise
            return None
        except ValueError:
            return None
        return size if isinstance(size, int) and 0 <= size < 2 ** 63 else None

    def classify_links(self, links: list[RemoteEntry]) -> None:
        """Find out which links point at folders (CWD follows them on the
        server), and the size of the files the others point at.  At most
        _MAX_LINK_STATS links and LINK_PROBE_TIME seconds per listing."""
        stop = time.monotonic() + LINK_PROBE_TIME
        for index, entry in enumerate(links[:_MAX_LINK_STATS]):
            if time.monotonic() > stop:
                log.info("left %d link(s) unclassified: checking them took too long",
                         len(links) - index)
                break
            try:
                self.ftp.cwd(entry.path)
            except (ftplib.error_perm, ftplib.error_temp) as exc:
                if _code(exc) == "421":
                    raise
                size = self.file_size(entry.path)
                if size is not None:
                    entry.size = size
                continue
            entry.is_dir = True
            entry.size = 0
        self.last_used = time.monotonic()

    def listing(self, key: str) -> Listing:
        parser = self.read_folder(key)
        entries = parser.entries
        links = [e for e in entries if e.is_link]
        if links:
            self.classify_links(links)
        parser.dropped.report(key)
        if parser.truncated:
            log.warning("listing of %r cut short at %d entries", key, len(entries))
        entries.sort(key=lambda e: e.sort_key)
        return Listing(path=key, entries=entries, truncated=parser.truncated)

    def children(self, folder: str, deadline: float, limit: int) -> _ListingParser:
        """What is in `folder`, to delete it or to check a name is free:
        every name that can be sent back (`refused`: those that can't),
        with is_dir only for real folders.

        MLSD follows links on some servers (pyftpdlib reports a link to a
        folder as type=dir, and leaves broken links out), so where MLSD is
        used a LIST of the same folder, which shows links as links, adds
        the links: an entry LIST calls a link is never taken for a folder,
        and one only LIST shows (a broken link) is added."""
        parsed = self.read_folder(folder, limit=limit, deadline=deadline, permissive=True)
        if parsed.mlsd:
            try:
                listed = self.read_folder(folder, limit=limit, deadline=deadline,
                                          permissive=True, force_list=True)
            except (ftplib.error_perm, ftplib.error_temp) as exc:
                if _code(exc) == "421":
                    raise
                log.info("couldn't LIST %r to find its links (%s); going by MLSD",
                         folder, _short(exc))
            else:
                parsed.links |= listed.links
                parsed.refused.extend(listed.refused)
                parsed.truncated = parsed.truncated or listed.truncated
                known = {e.name for e in parsed.entries}
                parsed.entries.extend(e for e in listed.entries if e.name not in known)
        for entry in parsed.entries:
            if entry.is_link or entry.name in parsed.links:
                entry.is_link, entry.is_dir = True, False
        self.last_used = time.monotonic()
        return parsed


def _open_session(settings: Settings, password: str | None, *,
                  register=None, unregister=None, pipeline_data: bool = True) -> _Session:
    """A signed-in session, set up for listing.  Raises _ConnectError."""
    protocol = settings.protocol
    if protocol not in FTP_PROTOCOLS:
        raise _ConnectError("other", f"Not an FTP protocol: {protocol!r}")
    checked = certs.checked_address(settings.host, settings.port)
    if checked is None:
        raise _ConnectError("other", f"The server address or port in Settings isn't valid: "
                                     f"{certs.printable(settings.host)}:{certs.printable(settings.port)}")
    host, port = checked
    user = settings.user or ""
    if not user or has_control_chars(user) or len(user) > 256:
        raise _ConnectError("other", "The user name in Settings isn't valid.")
    if password is not None and (has_control_chars(password) or len(password) > 1024):
        raise _ConnectError("auth", "The password contains characters that can't be sent.")
    session = _Session(protocol, host, port, pipeline_data)
    if register is not None:
        register(session)
    try:
        if protocol == "ftp":
            session.connect_plain()
        else:
            session.connect_tls()
        session.login(user, password)
        session.setup()
    except BaseException:
        session.close()
        if unregister is not None:
            unregister(session)
        raise
    return session


def _walk_size(session: _Session, path: str, *,
               max_entries: int = SIZE_MAX_ENTRIES,
               time_limit: float = SIZE_TIME_LIMIT) -> int:
    """Total size of a remote path, counting what a download would fetch.

    A path that is itself a link is followed (CWD follows it, as the
    download does), but links inside folders are never followed or counted.
    Each folder is listed once, and unsafe names are left out, as in the
    browser.

    Raises SizeLimitError past max_entries items, time_limit seconds or
    _SIZE_PATH_BUDGET bytes of folder paths, and the server's error for a
    missing top-level path or a lost connection.  Folders that can't be read
    (gone, no permission) count as empty.
    """
    deadline = time.monotonic() + time_limit
    root = path.rstrip("/") or "/"
    try:
        session.ftp.cwd(root)
    except ftplib.error_perm:
        size = session.file_size(root)
        if size is None:
            raise
        return size

    def too_slow() -> SizeLimitError:
        return SizeLimitError(f"measuring took longer than {time_limit:.0f} seconds")

    total = 0
    count = 0
    path_bytes = len(root)
    visited = {root}
    pending = deque([root])
    dropped = _Dropped()
    try:
        while pending:
            if time.monotonic() > deadline:
                raise too_slow()
            folder = pending.popleft()
            try:
                parsed = session.read_folder(
                    folder, dropped=dropped, deadline=deadline,
                    limit=min(MAX_LISTING_ENTRIES, max_entries - count + 1))
            except _Deadline:
                raise too_slow() from None
            except (ftplib.error_perm, ftplib.error_temp) as exc:
                if _code(exc) == "421":
                    raise
                log.debug("size: skipping %r (%s)", folder, exc)
                continue
            count += len(parsed.entries)
            if parsed.truncated or count > max_entries:
                raise SizeLimitError(f"too many items to measure (more than {max(count, 1):,})")
            for entry in parsed.entries:
                if entry.is_link:
                    continue            # never followed, never downloaded
                if entry.is_dir:
                    if entry.path in visited:
                        continue
                    visited.add(entry.path)
                    path_bytes += len(entry.path)
                    if path_bytes > _SIZE_PATH_BUDGET:
                        raise SizeLimitError("too many nested folders to measure")
                    pending.append(entry.path)
                else:
                    total += entry.size
            if session.broken:
                raise ConnectionDesync("the server stopped answering after a cut-short listing")
    finally:
        dropped.report(root)
    return total


# ---- worker threads ------------------------------------------------------------------
class _Worker:
    """One thread running jobs in order; `on_idle` runs after `interval()`
    seconds without a job."""

    def __init__(self, name: str, on_idle, interval) -> None:
        self._jobs: queue.SimpleQueue = queue.SimpleQueue()
        self._on_idle = on_idle
        self._interval = interval
        self._stopped = False
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self._thread.start()

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def submit(self, job) -> None:
        if not self._stopped:
            self._jobs.put(job)

    def stop(self, timeout: float) -> None:
        self._stopped = True
        self._jobs.put(None)
        if self._thread is not threading.current_thread():
            self._thread.join(timeout)

    def _run(self) -> None:
        while True:
            try:
                job = self._jobs.get(timeout=max(0.05, float(self._interval())))
            except queue.Empty:
                job = self._on_idle
            if job is None:
                return
            try:
                job()
            except Exception:  # noqa: BLE001 - last-resort guard for the thread
                log.exception("unhandled error in FTP task")


# ---- the backend -------------------------------------------------------------------
class FtpBackend(QObject):
    """Owns the FTP connections and serves listings to the UI.

    The same interface as sftp.SftpBackend.  root_path is the start folder,
    known once `connected` is emitted: the configured remote_root, or the
    server's home folder (PWD) when remote_root is empty.
    Listing.truncated marks a folder too big to list in full.

    connect_failed kinds: "auth" (the server refused the user name or
    password, or none was given), "cert" (the FTPS certificate isn't trusted;
    `certificate` then holds the details), "other" (anything else).
    """

    connected = Signal(str)            # human-readable connection mode
    connect_failed = Signal(str, str)  # (kind, message); kind in auth/cert/other
    disconnected = Signal()
    listing_ready = Signal(object)     # Listing
    listing_failed = Signal(str, str)  # (path, message)
    # Byte counts travel as `object`: Signal(int) is Qt's 32-bit int.
    size_ready = Signal(str, object)   # (path, total bytes)
    size_failed = Signal(str, str)
    status = Signal(str)
    connection_lost = Signal(str)      # the link dropped without us closing it
    # make_folder / rename / delete: (op, paths, "" or what went wrong); see remote_ops.
    file_op_done = Signal(str, list, str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._session: _Session | None = None        # browse worker only
        self._size_session: _Session | None = None   # size worker only
        self._live: set[_Session] = set()            # every open session, for abort
        self._live_guard = threading.Lock()
        self._gen = 0                  # bumped by connect/disconnect/shutdown
        self._ready = False
        self._closing = False
        self._shut = False
        self._emit_guard = threading.RLock()
        self._auth_mode = ""
        self._root_path = ""
        self._login: tuple[Settings, str | None, int] | None = None   # for the size connection
        # False once a data connection failed after its command went out
        # (_Hardened._pipelined_transfer): then data connections come first.
        self._pipeline_data = True
        self._certificate = None
        self._cache: dict[str, Listing] = {}
        self._cache_entries = 0
        self._cache_guard = threading.Lock()
        self._sizing: set[str] = set()
        self._sizing_guard = threading.Lock()
        self._browse = _Worker("ftp-browse", self._keepalive, lambda: KEEPALIVE)
        self._sizer = _Worker("ftp-size", self._size_idle,
                              lambda: min(KEEPALIVE, SIZE_IDLE_CLOSE))

    # ---- plumbing --------------------------------------------------------
    def _emit(self, signal, *args) -> None:
        """Every signal goes through here: none is sent once shutdown() has
        returned (the QObject may be deleted then), whatever still runs."""
        with self._emit_guard:
            if self._shut:
                return
            try:
                signal.emit(*args)
            except RuntimeError:        # the QObject is already gone
                pass

    def _register(self, session: _Session) -> None:
        with self._live_guard:
            self._live.add(session)
        if self._closing:               # shutdown() came first and missed this one
            session.abort()

    def _unregister(self, session: _Session) -> None:
        with self._live_guard:
            self._live.discard(session)

    def _abort(self, keep: _Session | None = None) -> None:
        """Cut every open session except `keep` (any thread)."""
        with self._live_guard:
            doomed = [s for s in self._live if s is not keep]
        for session in doomed:
            session.abort()

    def shutdown(self) -> None:
        """Close the connections and stop the threads.  Safe to call twice.

        A thread that is still looking up or connecting to a server that
        doesn't answer can't be interrupted.  It isn't waited for: it says
        nothing more, signs in nowhere, and ends when that gives up."""
        if self._shut:
            return
        self._closing = True
        self._gen += 1
        self._ready = False
        self._abort()
        with self._emit_guard:
            self._shut = True
        self._browse.submit(lambda: self._teardown(polite=False))
        self._sizer.submit(self._drop_size_session)
        end = time.monotonic() + _SHUTDOWN_WAIT
        self._browse.stop(timeout=_SHUTDOWN_WAIT)
        self._sizer.stop(timeout=max(0.0, end - time.monotonic()))

    # ---- cache -------------------------------------------------------------
    def _remember(self, listing: Listing) -> None:
        with self._cache_guard:
            old = self._cache.pop(listing.path, None)
            if old is not None:
                self._cache_entries -= len(old.entries)
            self._cache[listing.path] = listing
            self._cache_entries += len(listing.entries)
            while self._cache_entries > _CACHE_MAX_ENTRIES and len(self._cache) > 1:
                oldest = next(iter(self._cache))
                self._cache_entries -= len(self._cache.pop(oldest).entries)

    # ---- public API --------------------------------------------------------
    @property
    def is_connected(self) -> bool:
        return self._ready

    @property
    def auth_mode(self) -> str:
        return self._auth_mode

    # As SftpBackend.offered_keys: FTP and FTPS sign in with a password and
    # never offer a key, so it stays False.
    offered_keys = False

    @property
    def root_path(self) -> str:
        """The start folder, without a trailing slash (except "/").  Set
        before `connected` is emitted; "" while not connected."""
        return self._root_path

    @property
    def certificate(self):
        """The certs.CertInfo behind the last connect_failed("cert"), set
        before that signal is emitted; None otherwise (or when the
        certificate couldn't be read).  certs.fetch() gives the same."""
        return self._certificate

    def connect(self, settings: Settings, password: str | None = None) -> None:
        self._gen += 1
        gen = self._gen
        self._ready = False
        self._abort()                   # don't wait for a stuck listing or walk
        snapshot = dataclasses.replace(settings)
        self._browse.submit(lambda: self._connect(snapshot, password, gen))

    def disconnect(self) -> None:
        self._gen += 1
        gen = self._gen
        self._ready = False
        with self._live_guard:
            current = self._session
        self._abort(keep=current)       # the browse session gets a polite QUIT
        self._browse.submit(lambda: self._disconnect(gen))

    def list_dir(self, path: str, refresh: bool = False) -> None:
        self._browse.submit(lambda: self._list_dir(path, refresh))

    def recursive_size(self, path: str) -> None:
        with self._sizing_guard:
            if path in self._sizing:
                return          # already queued or running; its size_ready answers this too
            self._sizing.add(path)
        self._sizer.submit(lambda: self._recursive_size(path))

    def invalidate(self, path: str | None = None) -> None:
        with self._cache_guard:
            if path is None:
                self._cache.clear()
                self._cache_entries = 0
            else:
                old = self._cache.pop(path.rstrip("/") or "/", None)
                if old is not None:
                    self._cache_entries -= len(old.entries)

    def cached(self, path: str) -> Listing | None:
        key = path.rstrip("/") or "/"
        with self._cache_guard:
            listing = self._cache.pop(key, None)
            if listing is not None:
                self._cache[key] = listing      # most recently used goes last
            return listing

    # ---- changing things on the server (remote_ops has the rules) --------------
    def make_folder(self, path: str) -> None:
        """MKD `path` (never one that is already there), on the browsing
        connection.  Answered by file_op_done("mkdir", [path], message)."""
        self._browse.submit(lambda: self._op_on_browse(
            ops.OP_MKDIR, [path], lambda session: self._make_folder(session, path)))

    def rename(self, path: str, new_name: str) -> None:
        """RNFR/RNTO `path` to `new_name` in the same folder, after checking
        nothing has that name (RNTO replaces on many servers).  Answered by
        file_op_done("rename", [path, new path], message)."""
        paths = [path, ops.renamed_path(path, new_name)]
        self._browse.submit(lambda: self._op_on_browse(
            ops.OP_RENAME, paths, lambda session: self._rename(session, path, new_name)))

    def delete(self, paths: list[str]) -> None:
        """Delete `paths`, folders with everything in them, on the second
        connection (browsing carries on; the browsing connection when the
        server allows only one).  Answered by file_op_done("delete", paths,
        message)."""
        paths = list(paths)
        self._sizer.submit(lambda: self._delete_job(paths))

    def _forget_changed(self, folders, trees=()) -> None:
        """Drop the cached listings of `folders`, and of `trees` and every
        folder inside them: they have changed (or gone)."""
        with self._cache_guard:
            for key in list(self._cache):
                if key in folders or any(ops.is_under(key, t) for t in trees):
                    self._cache_entries -= len(self._cache.pop(key).entries)

    # ---- browse worker -------------------------------------------------------
    def _teardown(self, polite: bool = True) -> None:
        self._ready = False
        with self._live_guard:
            session, self._session = self._session, None
        if session is not None:
            self._unregister(session)
            session.close(polite=polite)
        with self._live_guard:
            size_session = self._size_session
        if size_session is not None:
            size_session.abort()        # the size worker drops it next time

    def _connect(self, settings: Settings, password: str | None, gen: int) -> None:
        if gen != self._gen:
            return                      # superseded before it started
        self._teardown()
        self.invalidate()
        self._root_path = ""
        self._certificate = None
        self._login = None
        host, user, port = settings.host, settings.user, settings.port
        self._emit(self.status, f"Connecting to {user}@{host}:{port}…")
        session = None
        try:
            session = _open_session(settings, password, register=self._register,
                                    unregister=self._unregister,
                                    pipeline_data=self._pipeline_data)
            root = self._start_folder(session, settings)
        except _ConnectError as exc:
            if session is not None:
                self._unregister(session)
                session.close()
            if gen == self._gen:
                self._certificate = exc.certificate
                self._emit(self.connect_failed, exc.kind, exc.message)
            return
        if gen != self._gen or session.aborted:
            self._unregister(session)
            session.close()
            return
        session.gen = gen
        with self._live_guard:
            self._session = session
        self._root_path = root
        self._login = (settings, password, gen)
        self._auth_mode = _AUTH_MODES[settings.protocol]
        self._ready = True
        self._emit(self.connected, self._auth_mode)

    def _start_folder(self, session: _Session, settings: Settings) -> str:
        """The configured start folder, absolute (a relative one, or one
        starting with ~/, is in the home folder), or the home folder."""
        try:
            start = start_folder_setting(settings)
        except ValueError as exc:
            raise _ConnectError("other", certs.printable(str(exc))) from None
        if start is None:
            return session.home()
        if start.startswith("/"):
            return start
        return _normalise(f"{session.home()}/{start}")

    def _disconnect(self, gen: int | None = None) -> None:
        self._teardown(polite=True)
        if gen is not None and gen != self._gen:
            return              # a connect came in after it: that one answers
        self._auth_mode = ""
        self._root_path = ""
        self._login = None
        self.invalidate()
        self._emit(self.disconnected)

    def _lost(self, session: _Session, exc: BaseException) -> None:
        """The browse connection died.  Reported once, and only when we
        didn't close it ourselves and no newer connect or disconnect came
        in (they answer instead): the news isn't about the next server."""
        with self._live_guard:
            if session is not self._session:
                return
            self._session = None
        self._ready = False
        self._unregister(session)
        session.close()
        self.invalidate()
        with self._live_guard:
            size_session = self._size_session
        if size_session is not None:
            size_session.abort()
        if session.aborted or self._closing or session.gen != self._gen:
            return
        log.warning("FTP connection lost: %s", _describe(exc))
        self._emit(self.connection_lost, _describe(exc))

    def _keepalive(self) -> None:
        session = self._session
        if session is None or not self._ready:
            return
        if time.monotonic() - session.last_used < KEEPALIVE * 0.9:
            return
        try:
            session.noop()
        except Exception as exc:  # noqa: BLE001
            if _classify(exc) == "reply":
                return                  # a server that doesn't like NOOP; it's alive
            self._lost(session, exc)

    def _list_dir(self, path: str, refresh: bool) -> None:
        key = path.rstrip("/") or "/"
        if not refresh:
            hit = self.cached(key)
            if hit is not None:
                self._emit(self.listing_ready, hit)
                return
        session = self._session
        if not self._ready or session is None:
            self._emit(self.listing_failed, path, "Not connected.")
            return
        if not is_safe_remote_path(key):
            self._emit(self.listing_failed, path,
                       f"ValueError: this app can't open {certs.printable(repr(key))}")
            return
        try:
            listing = session.listing(key)
        except Exception as exc:  # noqa: BLE001 - every failure gets an answer
            if session.aborted or session.gen != self._gen:
                if session.broken or _classify(exc) == "lost":
                    self._lost(session, exc)
                return                  # we closed it: connect/disconnect answers instead
            if not session.pipeline_data and self._pipeline_data:
                log.info("a data connection failed after its command: connecting first from now on")
                self._pipeline_data = False
            kind = _classify(exc)
            if kind == "bug":
                log.exception("listing %r failed", key)
            self._emit(self.listing_failed, path, _listing_error(key, exc))
            if kind == "lost" or session.broken:
                self._lost(session, exc)
            return
        if session.gen == self._gen:    # else connect/disconnect answers instead
            self._remember(listing)
            self._emit(self.listing_ready, listing)
        if session.broken:
            self._lost(session, ConnectionDesync("the server stopped answering after a cut-short listing"))

    # ---- sizes ---------------------------------------------------------------
    def _measure(self, session: _Session, path: str, on_lost, retry_lost: bool = False):
        """Measure on `session`; reports failures itself and returns None.
        With retry_lost, a lost connection is not reported: _RETRY instead."""
        try:
            return _walk_size(session, path)
        except SizeLimitError as exc:
            log.warning("could not measure %r: %s", path, exc)
            self._emit(self.size_failed, path, str(exc))
        except Exception as exc:  # noqa: BLE001 - never leave "Measuring…" up
            kind = _classify(exc)
            if kind == "bug":
                log.exception("measuring %r failed", path)
            if retry_lost and kind == "lost" and not session.aborted:
                on_lost(exc)
                return _RETRY
            message = _listing_error(path, exc) if kind == "reply" else _describe(exc)
            self._emit(self.size_failed, path, message)
            if kind == "lost" or session.broken:
                on_lost(exc)
        return None

    def _recursive_size(self, path: str) -> None:
        handed_over = False
        total = None
        try:
            login = self._login
            if not self._ready or login is None:
                self._emit(self.size_failed, path, "Not connected.")
                return
            try:
                session, reused = self._size_connection(login)
            except _ConnectError as exc:
                if exc.kind == "other" and exc.message != _CANCELLED:
                    # e.g. "421 Too many connections": measure on the browse
                    # connection instead (browsing waits meanwhile).
                    log.info("no second connection for measuring (%s); "
                             "using the browsing connection", exc.message)
                    handed_over = True
                    self._browse.submit(lambda: self._recursive_size_on_browse(path))
                else:
                    self._emit(self.size_failed, path, exc.message)
                return
            session.last_asked = time.monotonic()
            total = self._measure(session, path, lambda exc: self._drop_size_session(),
                                  retry_lost=reused)
            if total is _RETRY:
                # The connection kept from an earlier size had died (a server
                # that drops idle connections): one new login, then measure.
                log.info("the size connection had closed; signing in again")
                try:
                    session, _ = self._size_connection(login)
                except _ConnectError as exc:
                    self._emit(self.size_failed, path, exc.message)
                    return
                session.last_asked = time.monotonic()
                total = self._measure(session, path, lambda exc: self._drop_size_session())
        finally:
            if not handed_over:
                with self._sizing_guard:
                    self._sizing.discard(path)
        if total is not None:
            self._emit(self.size_ready, path, total)

    def _recursive_size_on_browse(self, path: str) -> None:
        total = None
        try:
            session = self._session
            if not self._ready or session is None:
                self._emit(self.size_failed, path, "Not connected.")
                return
            total = self._measure(session, path, lambda exc: self._lost(session, exc))
        finally:
            with self._sizing_guard:
                self._sizing.discard(path)
        if total is not None:
            self._emit(self.size_ready, path, total)

    def _size_connection(self, login) -> tuple[_Session, bool]:
        """The size connection, and whether it is one kept from before."""
        settings, password, gen = login
        session = self._size_session
        if session is not None and not session.aborted and not session.broken \
                and session.ftp is not None and getattr(session, "gen", None) == gen:
            return session, True
        self._drop_size_session()
        session = _open_session(settings, password, register=self._register,
                                unregister=self._unregister, pipeline_data=self._pipeline_data)
        session.gen = gen
        if gen != self._gen or self._closing:
            self._unregister(session)
            session.close()
            raise _ConnectError("other", _CANCELLED)
        with self._live_guard:
            self._size_session = session
        return session, False

    # ---- changing things on the server ----------------------------------------------
    def _run_op(self, session: _Session, on_lost, op: str, paths: list, work) -> None:
        """Run one change on `session` and answer it, whatever happens.  A
        connection left broken is reported (on_lost) after the answer is
        known."""
        try:
            message = work(session) or ""
        except ops.OpError as exc:
            message = exc.message
        except Exception as exc:  # noqa: BLE001 - every request gets an answer
            log.exception("%s %r failed", op, paths)
            message = f"Something went wrong: {_describe(exc)}"
            if _classify(exc) == "lost":
                session.broken = True
        if message:
            log.info("%s %r: %s", op, paths, message)
        if session.broken and not session.aborted:
            on_lost(ConnectionDesync("the connection broke while changing something on the server"))
        self._emit(self.file_op_done, op, list(paths), message)

    def _op_on_browse(self, op: str, paths: list, work) -> None:
        session = self._session
        if not self._ready or session is None:
            self._emit(self.file_op_done, op, list(paths), ops.NOT_CONNECTED)
            return
        self._run_op(session, lambda exc: self._lost(session, exc), op, paths, work)

    def _delete_job(self, paths: list) -> None:
        """On the size worker: delete on the second connection, or hand the
        job to the browsing connection when the server won't allow one."""
        login = self._login
        if not self._ready or login is None:
            self._emit(self.file_op_done, ops.OP_DELETE, list(paths), ops.NOT_CONNECTED)
            return
        try:
            session, reused = self._size_connection(login)
            if reused:
                try:
                    session.noop()
                except Exception as exc:  # noqa: BLE001
                    if _classify(exc) != "reply":
                        log.info("the size connection had closed; signing in again")
                        self._drop_size_session()
                        session, _ = self._size_connection(login)
        except _ConnectError as exc:
            if exc.kind == "other" and exc.message != _CANCELLED:
                log.info("no second connection for deleting (%s); using the browsing "
                         "connection", exc.message)
                self._browse.submit(lambda: self._op_on_browse(
                    ops.OP_DELETE, paths, lambda s: self._delete(s, paths)))
            else:
                self._emit(self.file_op_done, ops.OP_DELETE, list(paths), exc.message)
            return
        session.last_asked = time.monotonic()
        self._run_op(session, lambda exc: self._drop_size_session(), ops.OP_DELETE, paths,
                     lambda s: self._delete(s, paths))
        session.last_asked = time.monotonic()

    @staticmethod
    def _failed(session: _Session, exc: BaseException, message: str) -> ops.OpError:
        """The OpError to raise for `exc`; a connection that is gone or out
        of step is marked broken (it is reported once the answer is sent).
        A bug is raised as it is."""
        kind = _classify(exc)
        if kind == "bug":
            raise exc
        if kind == "lost":
            session.broken = True
        return ops.OpError(message)

    def _names_in(self, session: _Session, folder: str, deadline: float) -> set[str]:
        """Every name in `folder` (links and broken links included)."""
        parsed = session.children(folder, deadline, MAX_LISTING_ENTRIES)
        return {e.name for e in parsed.entries} | parsed.links | set(parsed.refused)

    def _make_folder(self, session: _Session, path: str) -> str:
        path = ops.target(path)
        _check_command_path(path)
        folder, name = ops.parent_of(path), ops.name_of(path)
        known = self.cached(folder)
        if known is not None and any(e.name == name for e in known.entries):
            raise ops.OpError(ops.exists_message(name, folder))
        try:
            try:
                session.ftp.voidcmd(f"MKD {path}")
            except (ftplib.error_perm, ftplib.error_temp) as exc:
                if _code(exc) == "421":
                    raise
                try:
                    taken = name in self._names_in(session, folder,
                                                   time.monotonic() + ops.OP_TIME_LIMIT)
                except (ftplib.error_perm, ftplib.error_temp, _Deadline, DataConnectionError):
                    taken = False
                if taken:
                    raise ops.OpError(ops.exists_message(name, folder)) from None
                reason = ("that folder isn't on the server any more"
                          if _GONE.search(str(exc).lower()) else _op_reason(exc))
                raise ops.OpError(ops.mkdir_failed(name, folder, reason)) from None
        except ops.OpError:
            raise
        except Exception as exc:  # noqa: BLE001 - _failed raises a bug as it is
            raise self._failed(session, exc, ops.mkdir_failed(name, folder, _op_reason(exc))) \
                from None
        finally:
            self._forget_changed({folder})
        session.last_used = time.monotonic()
        return ""

    def _rename(self, session: _Session, path: str, new_name: str) -> str:
        path = ops.target(path)
        name = ops.new_name(new_name)
        _check_command_path(path)
        folder, old = ops.parent_of(path), ops.name_of(path)
        new_path = ops.child(folder, name)
        if new_path == path:
            return ""
        try:
            names = self._names_in(session, folder, time.monotonic() + ops.OP_TIME_LIMIT)
            if old not in names:
                raise ops.OpError(ops.gone_message(old))
            if name in names:
                raise ops.OpError(ops.exists_message(name, folder))
            ftp = session.ftp
            reply = ftp.sendcmd(f"RNFR {path}")
            if reply[:1] != "3":
                raise ftplib.error_reply(reply)
            ftp.voidcmd(f"RNTO {new_path}")
        except ops.OpError:
            raise
        except Exception as exc:  # noqa: BLE001 - _failed raises a bug as it is
            raise self._failed(session, exc, ops.rename_failed(old, name, _op_reason(exc))) \
                from None
        finally:
            self._forget_changed({folder}, [path])
        session.last_used = time.monotonic()
        return ""

    def _delete(self, session: _Session, paths: list) -> str:
        tops = ops.outermost([ops.target(p) for p in paths])
        for top in tops:
            _check_command_path(top)
        if not tops:
            return ""
        plan = ops.DeletePlan(tops)
        try:
            self._plan_delete(session, plan)
            self._carry_out(session, plan)
        finally:
            self._forget_changed({ops.parent_of(t) for t in tops}, tops)
        return ""

    def _look(self, session: _Session, top: str, folder: str, deadline: float,
              limit: int) -> _ListingParser:
        if time.monotonic() > deadline:
            raise ops.OpError(ops.too_slow_looking(top))
        try:
            return session.children(folder, deadline, limit)
        except _Deadline:
            raise ops.OpError(ops.too_slow_looking(top)) from None
        except Exception as exc:  # noqa: BLE001 - _failed raises a bug as it is
            raise self._failed(session, exc, ops.couldnt_look(top, folder, _op_reason(exc))) \
                from None

    def _plan_delete(self, session: _Session, plan: ops.DeletePlan) -> None:
        """Everything to delete, deepest first, in plan.steps; nothing is
        deleted yet.  What is a folder comes from session.children (MLSD
        checked against LIST), so a link is never followed, only removed."""
        deadline = time.monotonic() + ops.DELETE_LOOK_TIME
        limit = min(MAX_LISTING_ENTRIES, ops.DELETE_MAX_ITEMS + 1)
        kinds_in: dict[str, dict[str, bool]] = {}
        for index, top in enumerate(plan.tops):
            parent, name = ops.parent_of(top), ops.name_of(top)
            if parent not in kinds_in:
                parsed = self._look(session, top, parent, deadline, MAX_LISTING_ENTRIES)
                kinds_in[parent] = {e.name: e.is_dir for e in parsed.entries}
            kinds = kinds_in[parent]
            if name not in kinds:
                raise ops.OpError(f"{ops.gone_message(name)} Nothing was deleted.")
            if not kinds[name]:
                plan.steps.append(ops.Step(top, False, index))
            else:
                folders = [top]                 # parents before children
                files: dict[str, list[str]] = {}
                pending = deque([top])
                count = len(plan.steps)
                while pending:
                    folder = pending.popleft()
                    parsed = self._look(session, top, folder, deadline, limit)
                    if parsed.refused:
                        raise ops.OpError(ops.unsendable(top, parsed.refused[0]))
                    if parsed.truncated:
                        raise ops.OpError(ops.too_many(top))
                    for entry in parsed.entries:
                        if entry.is_dir:
                            folders.append(entry.path)
                            pending.append(entry.path)
                        else:                   # a file, a link: removed as it is
                            files.setdefault(folder, []).append(entry.path)
                        count += 1
                        if count > ops.DELETE_MAX_ITEMS:
                            raise ops.OpError(ops.too_many(top))
                for folder in reversed(folders):
                    plan.steps.extend(ops.Step(p, False, index) for p in files.get(folder, ()))
                    plan.steps.append(ops.Step(folder, True, index))
            if len(plan.steps) > ops.DELETE_MAX_ITEMS:
                raise ops.OpError(ops.too_many(top))

    def _carry_out(self, session: _Session, plan: ops.DeletePlan) -> None:
        """DELE and RMD plan.steps in order, stopping at the first error.
        Something already gone counts as deleted."""
        deadline = time.monotonic() + ops.DELETE_TIME_LIMIT
        ftp = session.ftp
        for step in plan.steps:
            if time.monotonic() > deadline:
                raise ops.OpError(ops.too_slow_deleting(plan, step))
            try:
                ftp.voidcmd(("RMD " if step.folder else "DELE ") + step.path)
            except (ftplib.error_perm, ftplib.error_temp) as exc:
                if _code(exc) == "421" or not _GONE.search(str(exc).lower()):
                    raise self._failed(session, exc, ops.step_failed(
                        plan, step, _op_reason(exc))) from None
            except Exception as exc:  # noqa: BLE001 - _failed raises a bug as it is
                raise self._failed(session, exc, ops.step_failed(
                    plan, step, _op_reason(exc))) from None
            plan.finished(step)
            session.last_used = time.monotonic()

    def _drop_size_session(self) -> None:
        with self._live_guard:
            session, self._size_session = self._size_session, None
        if session is not None:
            self._unregister(session)
            session.close(polite=not session.aborted)

    def _size_idle(self) -> None:
        """Between sizes: close the size connection SIZE_IDLE_CLOSE seconds
        after the last size asked for, and until then keep it alive with a
        NOOP, so the next tick doesn't pay a new login."""
        session = self._size_session
        if session is None:
            return
        now = time.monotonic()
        if session.aborted or session.broken or now - session.last_asked >= SIZE_IDLE_CLOSE * 0.9:
            self._drop_size_session()
            return
        if now - session.last_used < KEEPALIVE * 0.9:
            return
        try:
            session.noop()
        except Exception as exc:  # noqa: BLE001
            if _classify(exc) != "reply":
                log.info("the size connection closed: %s", _describe(exc))
                self._drop_size_session()
