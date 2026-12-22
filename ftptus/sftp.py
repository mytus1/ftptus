"""Remote browsing over SFTP (asyncssh), driven from the Qt thread.

asyncssh is asyncio-based and Qt is not, so the connection lives on a private
event loop in a daemon thread.  Work is submitted with
asyncio.run_coroutine_threadsafe and every result comes back to the GUI thread
as a Qt signal, which is the only thread-safe way to touch the widgets.

Everything the server sends is untrusted: file and folder names are
chosen by anyone, and the server itself may be hostile.  Every listing therefore
drops names that are not a single safe path component (see
validation.is_safe_remote_name), and listings, exec output and folder-size
walks are all capped so a hostile tree cannot exhaust memory or time.

Two things run as commands on the server, over exec channels, when it allows
it: the first listing after connecting (while SFTP is still starting) and
folder sizes (one `find` for several folders instead of a walk).  Their
output must begin the way the command makes it begin, or it is ignored and
SFTP does the job instead: a forced command (internal-sftp, an sftp-server
binary, a restricted shell) or a `find` without GNU's -printf answers with
something else.  Remote names never reach a command line: the folders to
measure are sent on stdin, and a configured start folder is only put on one
when it has no character any common shell treats specially in quotes.
"""
from __future__ import annotations

import asyncio
import dataclasses
import functools
import importlib
import inspect
import logging
import math
import shlex
import stat as statmod
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from . import APP_TITLE, hostkey
from . import remote_ops as ops
from .config import Settings
from .validation import is_safe_remote_name, is_safe_remote_path

log = logging.getLogger(__name__)


class _LazyModule:
    """A module imported the first time one of its names is used.

    asyncssh takes ~0.1 s to import: this way FTP users never pay for it, and
    SFTP users pay on the backend's own thread when they first connect, not
    before the window is on screen.  (Listing and RemoteEntry, which the
    window and ftp.py use, don't need it.)
    """

    def __init__(self, name: str) -> None:
        self._name = name
        self._module = None

    def __getattr__(self, attr: str):
        module = self._module
        if module is None:
            module = self._module = importlib.import_module(self._name)
        return getattr(module, attr)


asyncssh = _LazyModule("asyncssh")

# A server can be far away (~265 ms per round trip), so be generous with
# timeouts and keep the control connection alive.
CONNECT_TIMEOUT = 30
# shutdown() gives the connection this long to close politely, then cuts it;
# the window waits for it.
SHUTDOWN_WAIT = 0.3
KEEPALIVE = 30

# ---- caps against hostile servers ------------------------------------------
# One folder listing: at most this many entries and this many bytes of names
# (or of exec output).  Anything past that is left out, with a warning.
MAX_LISTING_ENTRIES = 100_000
MAX_LISTING_BYTES = 64 * 1024 * 1024
# Longer than any real file name (Linux allows 255 bytes).
MAX_NAME_BYTES = 1024
# One folder listing over SFTP must be complete within this many seconds, so
# a server that trickles names can't hold a listing slot for ever (as
# ftp.LISTING_TIME_LIMIT).
LISTING_TIME_LIMIT = 300
# Time spent per listing following symlinks to tell links to folders from
# links to files (as ftp.LINK_PROBE_TIME).  Links past it stay files.
LINK_PROBE_TIME = 10.0
# Folder listings that may run at once, each on its own handle, so a small
# folder doesn't wait behind a huge one that is still arriving.
LISTING_CONCURRENCY = 4
# Folder sizes: give up, with a clear message, past this many items or
# seconds (per folder measured).
SIZE_MAX_ENTRIES = 200_000
SIZE_TIME_LIMIT = 120.0
# Folders one SFTP size walk lists at once, overlapping the round trips...
SIZE_CONCURRENCY = 32
# ...and folders listed at once over all the walks running together.
SIZE_POOL = 32
# Size requests that arrive this close together are measured together.
SIZE_BATCH_WAIT = 0.02
# Measuring commands at once.  OpenSSH allows ten sessions per connection
# (MaxSessions), and SFTP and the first listing are sessions too.
SIZE_EXECS = 2
# Total length of the folder paths a size walk keeps in memory.
_SIZE_PATH_BUDGET = 64 * 1024 * 1024
# The browser cache keeps at most this many entries over all folders
# (~320 bytes each, so ~32 MB).  The least recently used folder is dropped
# first: dicts keep insertion order, and a cache hit moves the folder last.
_CACHE_MAX_ENTRIES = 100_000
# Symlinks followed per listing to tell links to folders from links to files.
_MAX_LINK_STATS = 200
# Files removed at once while deleting a folder (requests in flight).
_DELETE_BATCH = 32
# The fast first listing must answer within this many seconds, and a
# measuring command must have started within it.
EXEC_TIMEOUT = 20
# One `find` record: type, depth, size, mtime and a name, or a folder path.
_MAX_RECORD = MAX_NAME_BYTES + 4096 + 128
_READ_CHUNK = 256 * 1024
# How many left-out names a log line quotes.
_DROPPED_SAMPLE = 5

def _skippable() -> tuple:
    """Errors that mean "skip this folder" while measuring; anything else (a
    lost connection, a garbled reply) fails the measurement."""
    return (asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath, asyncssh.SFTPPermissionDenied,
            asyncssh.SFTPNotADirectory, asyncssh.SFTPFailure)


@dataclass(slots=True)
class RemoteEntry:
    name: str
    path: str
    is_dir: bool
    size: int = 0
    mtime: float = 0.0
    is_link: bool = False

    @property
    def sort_key(self) -> tuple[int, str]:
        return (0 if self.is_dir else 1, self.name.lower())


@dataclass
class Listing:
    """One folder's entries.

    truncated is True when the folder held more than MAX_LISTING_ENTRIES
    entries (or MAX_LISTING_BYTES of names) and the rest were left out.
    """
    path: str
    entries: list[RemoteEntry] = field(default_factory=list)
    truncated: bool = False


class AuthError(Exception):
    """Authentication was refused (wrong password, or no usable key)."""


class HostKeyError(Exception):
    """The host key is not in known_hosts."""


class SizeLimitError(Exception):
    """A folder was too big, or took too long, to measure."""


# READDIR pipelining: the first round sends this many requests on one
# directory handle, and each round after it twice as many, up to the most.
_PIPELINE_DEPTH = 4
_PIPELINE_MAX = 64

# ---- commands run on the server --------------------------------------------
# One folder: the folder itself first (depth 0: proof that this `find` really
# ran and the folder is there), then one record per entry: L for a symlink
# (under -L, -xtype l is true for links) or -, its type after following
# links, depth, size, mtime and name.  NUL-terminated, so any name is framed
# safely.  A symlink loop makes find exit 1, and SFTP lists the folder.
_FIND_FORMAT = (r"\( -xtype l -printf 'L%y\t%d\t%s\t%T@\t%f\0' \)"
                r" -o -printf '-%y\t%d\t%s\t%T@\t%f\0'")
# The home folder's absolute path, NUL-terminated.
_FIND_HOME = "cd && find -L \"$(pwd -P)\" -maxdepth 0 -printf '%p\\0'"
_FIND_HOME_LISTING = f"{_FIND_HOME} && find -L . -maxdepth 1 {_FIND_FORMAT}"
_FIND_RELATIVE_LISTING = _FIND_HOME + " && find -L {path} -maxdepth 1 " + _FIND_FORMAT
_FIND_LISTING = "find -L {path} -maxdepth 1 " + _FIND_FORMAT
# Characters some shell treats specially even inside single quotes (fish:
# backslash; csh: !).  A start folder with one isn't listed by a command.
_SHELL_AWKWARD = frozenset("\\'!")
# Folder sizes: the paths arrive on stdin, NUL-separated, and reach `find`
# through xargs and "$p", never through a shell's parsing, so a hostile name
# can't become a command.  Each path's records sit between a B and an E
# printed by the shell, so even a missing path has its pair.  -H follows a
# path that is itself a link (the download does too) but no link inside it.
_SIZE_SCRIPT = (r'for p; do printf "B\0"; find -H "$p" -printf "%d\t%y\t%s\t%f\0"; '
                r'printf "E\0"; done')
_FIND_SIZES = f"xargs -0 sh -c '{_SIZE_SCRIPT}' sh"


def _swallow(fut: asyncio.Future) -> None:
    """Retrieve a fire-and-forget result so asyncio does not warn about it."""
    if not fut.cancelled():
        fut.exception()


def _log_failure(fut: asyncio.Future) -> None:
    """Done-callback for background tasks: log what nothing else reported."""
    if not fut.cancelled() and fut.exception() is not None:
        log.error("unhandled error in SFTP task", exc_info=fut.exception())


def _child_path(parent: str, name: str) -> str:
    """parent/name for a name that has already passed _name_ok."""
    return f"/{name}" if parent == "/" else f"{parent}/{name}"


def _name_ok(name: str) -> bool:
    """A safe single path component of a sensible length."""
    return is_safe_remote_name(name) and len(name.encode("utf-8")) <= MAX_NAME_BYTES


def _raw_name_ok(name: bytes) -> bool:
    """A name found inside a folder being deleted that can be sent back to
    the server as it is: one path component (not "." or "..", no "/" and no
    NUL), of a sensible length.  Anything else a filesystem allows is fine:
    it only ever goes back to the server, never into a local name or a
    script, and is shown only through remote_ops.shown."""
    return (isinstance(name, bytes) and bool(name) and name not in (b".", b"..")
            and b"/" not in name and b"\0" not in name and len(name) <= MAX_NAME_BYTES)


def _op_reason(exc: BaseException) -> str:
    """Why a request to change something failed, as half a sentence."""
    if isinstance(exc, asyncssh.SFTPPermissionDenied):
        return ops.PERMISSION
    if isinstance(exc, (asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath)):
        return ops.MISSING
    if isinstance(exc, (asyncssh.SFTPConnectionLost, asyncssh.DisconnectError,
                        ConnectionError, EOFError)):
        return ops.LOST
    if isinstance(exc, TimeoutError):
        return ops.TOO_SLOW
    if isinstance(exc, asyncssh.SFTPDirNotEmpty):
        return "the folder isn't empty"
    if isinstance(exc, asyncssh.SFTPError):
        return ops.server_said(exc.reason or type(exc).__name__)
    return ops.server_said(f"{type(exc).__name__}: {exc}")


async def _lexists(sftp, path) -> bool:
    """Is there anything (a link included, followed or not) at `path`?
    Errors other than "no such file" are raised."""
    try:
        await sftp.lstat(path)
    except (asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath):
        return False
    return True


def _normalise(path: str) -> str:
    """An absolute path without empty components or a trailing slash."""
    return "/" + "/".join(part for part in path.split("/") if part)


def _sane_mtime(value) -> float:
    """A modification time in whole seconds, or 0.0 when it is unknown or a
    date that would break things."""
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(value) or abs(value) > 1e11:
        return 0.0
    return float(math.floor(value))


def _decode_name(sftp, raw) -> str:
    """A file name as str.  Undecodable bytes become surrogates (and then
    fail _name_ok) instead of failing the whole listing."""
    if isinstance(raw, str):
        return raw
    try:
        name = sftp.decode(raw)
    except Exception:  # noqa: BLE001 - a strict client; decode leniently below
        name = None
    if not isinstance(name, str):
        name = bytes(raw).decode("utf-8", "surrogateescape")
    return name


def start_folder_setting(settings: Settings) -> str | None:
    """The configured start folder: None for the home folder, an absolute
    path, or a path relative to the home folder ("~/x" counts as "x").
    Normalised; raises ValueError (with a message for the window) when a
    part of it isn't a name this app can use."""
    configured = (settings.remote_root or "").strip()
    if configured in ("~", "~/"):
        return None
    if configured.startswith("~/"):
        configured = configured[2:]
    if not configured:
        return None
    absolute = configured.startswith("/")
    full = configured if absolute else "/" + configured
    if not is_safe_remote_path(full):
        raise ValueError("The start folder in Settings has a name this app can't use: "
                         f"{configured!r}. Choose another start folder in Settings.")
    full = _normalise(full)
    return full if absolute else (full[1:] or None)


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
            log.warning("left out %d malformed listing record(s) in %r", self.malformed, where)


async def _readdir(sftp: asyncssh.SFTPClient, path, *,
                   limit: int = MAX_LISTING_ENTRIES,
                   dropped: _Dropped | None = None,
                   raw: bool = False) -> tuple[list, bool]:
    """Safe entries of a remote directory, and whether the listing was cut short.

    Returns (entries, truncated).  Each entry is an SFTPName with a str
    filename that passed _name_ok; '.', '..', unsafe names and duplicates are
    left out.  At most `limit` entries and MAX_LISTING_BYTES of names are
    kept.  Left-out names are logged once per listing, or added to `dropped`
    when the caller reports them itself.

    raw=True (deleting a folder, `path` in bytes): every name but '.', '..'
    and duplicates is kept, as the bytes the server sent, for the caller to
    check (_raw_name_ok) and send back as they are.

    asyncssh's own readdir waits a full round trip for each step: open, read,
    read again to learn it has hit the end, then close.  With a server far
    away (~265 ms per round trip) that is over a second per folder, and many
    seconds for a big one.  Here several READDIRs go out at once on the same
    handle (the server answers them in order, so the batches arrive in
    sequence and the end-of-directory probe is free), and the CLOSE is not
    waited for.  Each round sends twice as many as the last (4, 8, 16, up to
    64): a small folder costs what it did, and a big one far fewer round
    trips, since OpenSSH answers at most 100 names per READDIR and the
    requests past the end are tiny "end of directory" replies.  Measured, a
    1,958-file folder went from 8.8 s (stock) to 2.9 s with four at a time;
    simulated at 280 ms a round trip, 50,000 entries take ~5 s instead of ~39.

    This uses asyncssh's request handler, which is not public API, so it falls
    back to the stock scandir if that ever changes shape.
    """
    report = dropped is None
    if dropped is None:
        dropped = _Dropped()
    entries: list = []
    seen: set[str] = set()
    name_bytes = 0
    truncated = False

    def take(batch) -> bool:
        """Keep the safe entries of one batch; True once a cap is reached."""
        nonlocal name_bytes, truncated
        for entry in batch:
            if raw:
                name = entry.filename
                if isinstance(name, str):
                    name = name.encode("utf-8", "surrogateescape")
                if name in (b".", b".."):
                    continue
                if name in seen:
                    dropped.add(name.decode("utf-8", "replace"))
                    continue
            else:
                name = _decode_name(sftp, entry.filename)
                if name in (".", ".."):
                    continue                    # every server sends these
                if not _name_ok(name) or name in seen:
                    dropped.add(name)
                    continue
            name_bytes += len(name)
            if len(entries) >= limit or name_bytes > MAX_LISTING_BYTES:
                truncated = True
                return True
            entry.filename = name
            entry.longname = ""             # unused, and can be long
            seen.add(name)
            entries.append(entry)
        return False

    handler = getattr(sftp, "_handler", None)
    usable = handler is not None and hasattr(sftp, "compose_path") and all(
        hasattr(handler, name) for name in ("opendir", "readdir", "close")
    )
    if not usable:
        scandir = getattr(sftp, "scandir", None)
        if scandir is None:
            take(await sftp.readdir(path))
        else:
            it = scandir(path)
            try:
                async for entry in it:
                    if take((entry,)):
                        break
            finally:
                aclose = getattr(it, "aclose", None)
                if aclose is not None:
                    await aclose()
    else:
        handle = await handler.opendir(sftp.compose_path(path))
        done = False
        depth = _PIPELINE_DEPTH
        try:
            while not done:
                results = await asyncio.gather(
                    *(handler.readdir(handle) for _ in range(depth)),
                    return_exceptions=True,
                )
                for result in results:
                    if isinstance(result, asyncssh.SFTPEOFError):
                        done = True
                        break
                    if isinstance(result, BaseException):
                        raise result
                    batch, at_end = result
                    if take(batch) or at_end:
                        done = True
                        break
                depth = min(depth * 2, _PIPELINE_MAX)
        finally:
            asyncio.ensure_future(handler.close(handle)).add_done_callback(_swallow)

    if report:
        dropped.report(path)
    if truncated:
        log.warning("listing of %r cut short at %d entries", path, len(entries))
    return entries, truncated


class _NulRecords:
    """NUL-terminated records of exec output, handed to _record as they
    arrive.  A record longer than _MAX_RECORD is skipped without being
    buffered; setting `truncated` stops the parsing."""

    def __init__(self) -> None:
        self.dropped = _Dropped()
        self.truncated = False
        self._tail = b""
        self._skipping = False          # inside an over-long record

    def feed(self, data: bytes) -> None:
        start = 0
        while not self.truncated:
            nul = data.find(b"\0", start)
            if nul < 0:
                if not self._skipping:
                    piece = data[start:]
                    if len(self._tail) + len(piece) > _MAX_RECORD:
                        self._tail = b""
                        self._skipping = True
                        self.dropped.malformed += 1
                    else:
                        self._tail += piece
                return
            piece = data[start:nul]
            start = nul + 1
            if self._skipping:
                self._skipping = False
                continue
            record = self._tail + piece if self._tail else piece
            self._tail = b""
            if len(record) > _MAX_RECORD:
                self.dropped.malformed += 1
                continue
            self._record(record)

    def finish(self) -> None:
        """End of output: a record without its closing NUL is incomplete."""
        if self._tail or self._skipping:
            self.dropped.malformed += 1
        self._tail = b""
        self._skipping = False

    def _record(self, record: bytes) -> None:
        raise NotImplementedError


class _FindRecords(_NulRecords):
    """Turns the listing commands' output into RemoteEntry objects.

    parent=None means the first record is the home folder's absolute path;
    it must pass is_safe_remote_path or ValueError is raised, and `rel` (a
    start folder relative to the home folder) is appended to it.  Then the
    folder's own record must come (depth 0, a folder): without it, ValueError.
    Entry records that are too long, malformed, unsafe or duplicated are left
    out; after MAX_LISTING_ENTRIES entries the rest are ignored and
    `truncated` is set.
    """

    def __init__(self, parent: str | None, rel: str = "") -> None:
        super().__init__()
        self.parent = parent
        self.rel = rel
        self.started = False            # the folder's own record has come
        self.entries: list[RemoteEntry] = []
        self._seen: set[str] = set()

    def _record(self, record: bytes) -> None:
        if self.parent is None:
            root = record.decode("utf-8", "surrogateescape")
            if not is_safe_remote_path(root):
                raise ValueError(f"unusable home folder path {root!r}")
            self.parent = _normalise(f"{root}/{self.rel}" if self.rel else root)
            return
        parts = record.split(b"\t", 4)
        well_formed = len(parts) == 5 and len(parts[0]) == 2 and parts[0][:1] in (b"L", b"-")
        if not self.started:
            if not well_formed or parts[1] != b"0":
                raise ValueError("the listing didn't start with the folder itself")
            if parts[0][1:2] != b"d":
                raise ValueError(f"{self.parent!r} isn't a folder")
            self.started = True
            return
        if not well_formed or parts[1] != b"1":
            self.dropped.malformed += 1
            return
        kind_field, _depth, size_raw, mtime_raw, raw_name = parts
        name = raw_name.decode("utf-8", "surrogateescape")
        if not _name_ok(name) or name in self._seen:
            self.dropped.add(name)
            return
        try:
            size = int(size_raw)
            mtime = float(mtime_raw)
        except ValueError:
            self.dropped.malformed += 1
            return
        if not 0 <= size < 2 ** 63:
            self.dropped.malformed += 1
            return
        if len(self.entries) >= MAX_LISTING_ENTRIES:
            self.truncated = True
            return
        is_dir = kind_field[1:2] == b"d"
        self._seen.add(name)
        self.entries.append(RemoteEntry(
            name=name,
            path=_child_path(self.parent, name),
            is_dir=is_dir,
            size=0 if is_dir else size,
            mtime=_sane_mtime(mtime),       # whole seconds, as SFTP gives them
            is_link=kind_field[:1] == b"L",
        ))


def _listing_command(path: str | None) -> tuple[str, _FindRecords]:
    """The command listing `path` (None: the home folder; else absolute, or
    relative to the home folder) and the parser for its output.  Raises
    ValueError for a path this app can't use, or one with a character that
    is awkward to quote for every shell (SFTP lists those)."""
    if path is None:
        return _FIND_HOME_LISTING, _FindRecords(None)
    absolute = path.startswith("/")
    full = _normalise(path if absolute else "/" + path)
    if not is_safe_remote_path(full):
        raise ValueError(f"unusable folder path {path!r}")
    if _SHELL_AWKWARD & set(full):
        raise ValueError(f"not listing {path!r} with a command: awkward to quote")
    if absolute:
        return _FIND_LISTING.format(path=shlex.quote(full)), _FindRecords(full)
    rel = full[1:]
    if not rel:
        return _FIND_HOME_LISTING, _FindRecords(None)
    return (_FIND_RELATIVE_LISTING.format(path=shlex.quote("./" + rel)),
            _FindRecords(None, rel))


async def _exec_listing(conn: asyncssh.SSHClientConnection, path: str | None) -> Listing:
    """List one directory with a remote `find`, over an exec channel.

    path=None lists the home folder, an absolute path that folder, and a
    relative one that folder inside the home folder; Listing.path is always
    absolute (the home folder resolved in the same round trip).

    Used for the first listing after connecting only.  Starting the SFTP
    subsystem costs four round trips of its own; an exec channel can run
    alongside it, so the first folder is on screen about half a second sooner
    (measured: 2.5 s from connect instead of 3.0 s, against 4.2-5.1 s for the
    stock sequence).  Raises on any problem, and the caller lists over SFTP:
    in particular when the output doesn't start with the folder's own record
    (a server whose forced command answers every exec with nothing, or with
    the SFTP protocol), when find fails, and when it isn't GNU find.

    The output is read as it arrives and capped at MAX_LISTING_BYTES; names
    are decoded with surrogateescape, so a bad name is left out instead of
    breaking the folder.
    """
    command, records = _listing_command(path)
    received = 0
    async with asyncio.timeout(EXEC_TIMEOUT):
        proc = await conn.create_process(
            command, encoding=None, stdin=asyncssh.DEVNULL, stderr=asyncssh.DEVNULL)
        try:
            while not records.truncated:
                data = await proc.stdout.read(_READ_CHUNK)
                if not data:
                    break
                received += len(data)
                if received > MAX_LISTING_BYTES:
                    records.feed(data[: len(data) - (received - MAX_LISTING_BYTES)])
                    records.truncated = True
                    break
                records.feed(data)
            if not records.truncated:
                records.finish()
                await proc.wait_closed()
                if proc.exit_status != 0:
                    raise RuntimeError(f"find exited with status {proc.exit_status}")
        finally:
            proc.close()

    if records.parent is None:
        raise RuntimeError("the home folder path was missing from the output")
    if not records.started:
        raise RuntimeError("the folder's own record was missing from the output")
    where = records.parent
    records.dropped.report(where)
    if records.truncated:
        log.warning("listing of %r cut short at %d entries", where, len(records.entries))
    entries = records.entries
    entries.sort(key=lambda e: e.sort_key)
    return Listing(path=where, entries=entries, truncated=records.truncated)


class _SizeRecords(_NulRecords):
    """The measuring command's output for `count` paths, in order: each
    path's `find` records between a B and an E.

    results gets one item per finished path: its total, a SizeLimitError
    past max_entries items, or None when find didn't list it (it's missing,
    or a broken link), so the SFTP walk can say what's wrong.  Unsafe names
    are left out, and a folder with one isn't counted, as in the SFTP walk;
    links inside are counted as items but never followed.
    """

    def __init__(self, count: int, max_entries: int) -> None:
        super().__init__()
        self.count = count
        self.max_entries = max_entries
        self.results: list[int | SizeLimitError | None] = []
        self.began = False              # a B has come: the command really ran
        self.inside = False
        self._reset()

    def _reset(self) -> None:
        self._found = False             # the path's own record (depth 0) has come
        self._total = 0
        self._items = 0
        self._skip_below: int | None = None
        self._over: SizeLimitError | None = None

    def _record(self, record: bytes) -> None:
        if record == b"B":
            if self.inside:             # no E for the last one
                self.dropped.malformed += 1
                self.results.append(None)
            if len(self.results) >= self.count:
                raise ValueError("more output than paths asked for")
            self.began = self.inside = True
            self._reset()
            return
        if record == b"E":
            if not self.inside:
                self.dropped.malformed += 1
                return
            self.inside = False
            self.results.append(self._over or (self._total if self._found else None))
            return
        if not self.inside or self._over is not None:
            if not self.inside:
                self.dropped.malformed += 1
            return
        parts = record.split(b"\t", 3)
        if len(parts) != 4 or len(parts[1]) != 1:
            self.dropped.malformed += 1
            return
        depth_raw, kind, size_raw, raw_name = parts
        try:
            depth = int(depth_raw)
            size = int(size_raw)
        except ValueError:
            self.dropped.malformed += 1
            return
        if not self._found:
            if depth != 0:                  # not the path itself
                self.dropped.malformed += 1
                return
            if kind == b"l":                # a broken link: the SFTP walk says so
                return
            self._found = True
            if kind != b"d" and 0 <= size < 2 ** 63:
                self._total = size              # a file: its own size
            return
        if depth < 1:
            self.dropped.malformed += 1
            return
        if self._skip_below is not None:
            if depth > self._skip_below:
                return                          # inside a folder left out
            self._skip_below = None
        name = raw_name.decode("utf-8", "surrogateescape")
        if not _name_ok(name):
            self.dropped.add(name)
            if kind == b"d":
                self._skip_below = depth
            return
        self._items += 1
        if self._items > self.max_entries:
            self._over = SizeLimitError(f"too many items to measure (more than {self.max_entries:,})")
            return
        if kind in (b"d", b"l"):
            return
        if 0 <= size < 2 ** 63:
            self._total += size


async def _exec_sizes(conn: asyncssh.SSHClientConnection, paths: list[str], *,
                      max_entries: int = SIZE_MAX_ENTRIES,
                      time_limit: float = SIZE_TIME_LIMIT) -> list:
    """Sizes of several remote paths with one `find` over an exec channel.

    About three round trips whatever the shape of the trees, where the SFTP
    walk needs two per level of folders.  Counts what _walk_size counts.

    Returns a list parallel to `paths`: a total, a SizeLimitError (too many
    items, or longer than `time_limit` seconds for one path), or None where
    the command couldn't tell (the path is missing, or the output stopped)
    and the SFTP walk should answer.  Raises when the exec channel is no use
    at all: refused, a forced command, no GNU find.  `paths` must be
    absolute and safe; they are sent on stdin, never on the command line.
    """
    records = _SizeRecords(len(paths), max_entries)
    async with asyncio.timeout(EXEC_TIMEOUT):
        proc = await conn.create_process(_FIND_SIZES, encoding=None, stderr=asyncssh.DEVNULL)
    try:
        proc.stdin.write(b"".join(p.encode("utf-8") + b"\0" for p in paths))
        proc.stdin.write_eof()
        loop = asyncio.get_running_loop()
        try:
            async with asyncio.timeout(time_limit) as limit:
                finished = 0
                while len(records.results) < len(paths):
                    data = await proc.stdout.read(_READ_CHUNK)
                    if not data:
                        break
                    records.feed(data)
                    if len(records.results) != finished:
                        finished = len(records.results)
                        limit.reschedule(loop.time() + time_limit)   # each path its own time
        except TimeoutError:
            if not records.began:
                raise RuntimeError("the measuring command printed nothing in time") from None
            if len(records.results) < len(paths):
                records.results.append(
                    SizeLimitError(f"measuring took longer than {time_limit:.0f} seconds"))
        else:
            records.finish()
    finally:
        proc.close()
    if not records.began:
        raise RuntimeError("the measuring command's output wasn't what it prints")
    where = paths[0] if len(paths) == 1 else f"{paths[0]} and {len(paths) - 1} more"
    records.dropped.report(where)
    return records.results + [None] * (len(paths) - len(records.results))


@functools.cache
def _client_class():
    """asyncssh.SSHClient that tells the backend when its connection goes
    away, and when a key is offered to the server while signing in (made on
    first use, as asyncssh is imported then)."""

    class _Client(asyncssh.SSHClient):
        def __init__(self, backend: "SftpBackend", gen: int | None = None) -> None:
            self._backend = backend
            self._gen = gen
            self._conn: asyncssh.SSHClientConnection | None = None

        def connection_made(self, conn: asyncssh.SSHClientConnection) -> None:
            self._conn = conn
            _watch_key_offers(conn, lambda: self._backend._key_offered(self._gen))

        def connection_lost(self, exc: Exception | None) -> None:
            self._backend._on_connection_lost(self._conn, exc)

    return _Client


def _watch_key_offers(conn, offered) -> None:
    """Call `offered()` each time `conn` offers the server a key while signing
    in: one of the default key files (~/.ssh/id_*), an ssh-agent identity or
    a key in a PKCS#11 token, whichever asyncssh found.

    asyncssh asks its connection's public_key_auth_requested() for the next
    key to try, and sends what it returns ("Trying public key auth with ...");
    None means no key is left (or there never was one).  Wrapping that one
    call on this connection tells exactly whether a key went to the server,
    without reading any key file ourselves.  If a future asyncssh renames it,
    nothing is wrapped and no key is ever reported (the window then doesn't
    claim a key was turned down)."""
    ask = getattr(conn, "public_key_auth_requested", None)
    if ask is None or not inspect.iscoroutinefunction(ask):
        return

    async def next_key():
        keypair = await ask()
        if keypair is not None:
            offered()
        return keypair

    try:
        conn.public_key_auth_requested = next_key
    except AttributeError:          # a connection type that can't take it
        pass


async def _close(conn) -> None:
    try:
        conn.close()
        await conn.wait_closed()
    except Exception:  # noqa: BLE001
        pass


def _trusted_keys(host: str, _addr: str, port: int | None) -> tuple[list, list, list]:
    """asyncssh's known_hosts, answered by hostkey.trusted_keys: the keys
    known for this name, never for the address it resolved to."""
    def load(keys: list[bytes]) -> list:
        loaded = []
        for key in keys:
            try:
                loaded.append(asyncssh.import_public_key(key))
            except asyncssh.KeyImportError:
                pass                    # a type asyncssh doesn't know: it can't be offered
        return loaded
    keys, authorities, revoked = hostkey.trusted_keys(host, port)
    return load(keys), load(authorities), load(revoked)


def _shown_path(path: Path) -> str:
    """A local path for a message, with the home folder as ~."""
    text = str(path)
    try:
        home = str(Path.home())
    except RuntimeError:
        return text
    return "~" + text[len(home):] if home != "/" and text.startswith(home + "/") else text


def _connect_error(exc: BaseException, host: str, known_hosts: Path,
                   port: int | None = None) -> tuple[str, str]:
    """(kind, message) for connect_failed when asyncssh.connect raised.

    A network error names the address tried ("Couldn't connect to
    sftp.example.com on port 2222: ConnectionRefusedError: ..."), so the
    window can say which address couldn't be found or which port refused."""
    if isinstance(exc, asyncssh.HostKeyNotVerifiable):
        return "hostkey", str(exc)
    if isinstance(exc, FileNotFoundError):
        return "hostkey", f"{host} is not in {_shown_path(known_hosts)} (the file does not exist)."
    if isinstance(exc, (asyncssh.PermissionDenied, asyncssh.misc.PasswordChangeRequired)):
        return "auth", str(exc) or "authentication failed"
    if isinstance(exc, asyncssh.Error):
        msg = str(exc)
        low = msg.lower()
        return ("hostkey" if "host key" in low or "known_hosts" in low else "other"), msg
    if not isinstance(exc, (OSError, asyncio.TimeoutError)):
        log.error("connecting failed unexpectedly", exc_info=exc)
    elif port is not None:
        return "other", f"Couldn't connect to {host} on port {port}: {type(exc).__name__}: {exc}"
    return "other", f"{type(exc).__name__}: {exc}"


def _start_folder_error(start: str | None, root: str, exc: BaseException) -> str:
    """connect_failed's message for a start folder that couldn't be listed."""
    if start is None:
        what = f"the home folder on the server ({root})"
    elif start.startswith("/"):
        what = f"the start folder {root}"
    else:
        what = f"the start folder “{start}” in the home folder on the server ({root})"
    if isinstance(exc, (asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath)):
        return f"Couldn't open {what}: it isn't there. Choose another start folder in Settings."
    if isinstance(exc, asyncssh.SFTPPermissionDenied):
        return (f"Couldn't open {what}: your account isn't allowed in. "
                "Choose another start folder in Settings.")
    if isinstance(exc, TimeoutError):
        return f"Couldn't open {what}: the server took too long to list it."
    return f"Couldn't open {what}: {type(exc).__name__}: {exc}"


async def _fetch_listing(sftp, key: str) -> Listing:
    """One folder over SFTP, its links classified.  Raises the SFTP error,
    or TimeoutError when it takes longer than LISTING_TIME_LIMIT."""
    t0 = time.monotonic()
    try:
        async with asyncio.timeout(LISTING_TIME_LIMIT):
            names, truncated = await _readdir(sftp, key)
    except TimeoutError:
        raise TimeoutError(f"the listing took longer than {LISTING_TIME_LIMIT} seconds") from None

    entries: list[RemoteEntry] = []
    links: list[RemoteEntry] = []
    for item in names:              # names already passed _name_ok
        name = item.filename
        attrs = item.attrs
        perms = attrs.permissions or 0
        is_link = statmod.S_ISLNK(perms)
        is_dir = statmod.S_ISDIR(perms)
        entry = RemoteEntry(
            name=name,
            path=_child_path(key, name),
            is_dir=is_dir,
            size=0 if is_dir else int(attrs.size or 0),     # as the exec listing and FTP
            mtime=_sane_mtime(attrs.mtime or 0),
            is_link=is_link,
        )
        entries.append(entry)
        if is_link:
            links.append(entry)

    # Classify symlinks by following them, so link-to-folder behaves like a
    # folder in the tree, with the size and date of what it points at (as the
    # first listing over exec shows it).  The stats go out together (one
    # round trip, not one each) and are bounded in number and time.
    async def classify(entry: RemoteEntry) -> None:
        try:
            st = await sftp.stat(entry.path)
        except (asyncssh.Error, OSError):
            return
        if st.permissions and statmod.S_ISDIR(st.permissions):
            entry.is_dir = True
            entry.size = 0
        elif st.size is not None:
            entry.size = int(st.size)
        if st.mtime is not None:
            entry.mtime = _sane_mtime(st.mtime)

    t1 = time.monotonic()
    if links:
        try:
            async with asyncio.timeout(LINK_PROBE_TIME):
                await asyncio.gather(*(classify(e) for e in links[:_MAX_LINK_STATS]))
        except TimeoutError:
            log.info("left links in %r unclassified: checking them took too long", key)
    log.debug("listed %r over SFTP: read %d entries in %.2f s, followed %d links in %.2f s",
              key, len(entries), t1 - t0, min(len(links), _MAX_LINK_STATS),
              time.monotonic() - t1)
    entries.sort(key=lambda e: e.sort_key)
    return Listing(path=key, entries=entries, truncated=truncated)


class SftpBackend(QObject):
    """Owns the asyncssh connection and serves listings to the UI.

    root_path is the start folder, known once `connected` is emitted: the
    configured remote_root (absolute, or resolved against the server's home
    folder when relative), or the home folder when remote_root is empty.
    Listing.truncated marks a folder too big to list in full.

    Connects can overlap (Reconnect while connecting, or Change… during a
    slow connect): each connect() or disconnect() starts a new generation on
    the GUI thread, and a connect that finds itself superseded after any wait
    closes what it opened and says nothing, as FtpBackend does.

    Every list_dir is answered with listing_ready or listing_failed, and
    every recursive_size with size_ready or size_failed, unless a newer
    connect or a disconnect came in meanwhile (they answer instead).

    Host keys are checked against hostkey.KNOWN_HOSTS, read at every connect
    (the transfers' ssh uses the same file; tests point it elsewhere).
    """

    connected = Signal(str)            # human-readable auth mode
    connect_failed = Signal(str, str)  # (kind, message); kind in auth/hostkey/other
    disconnected = Signal()
    listing_ready = Signal(object)     # Listing
    listing_failed = Signal(str, str)  # (path, message)
    # Byte counts travel as `object`: Signal(int) is Qt's 32-bit int and
    # silently truncates anything over 2 GiB.
    size_ready = Signal(str, object)   # (path, total bytes)
    size_failed = Signal(str, str)
    status = Signal(str)
    connection_lost = Signal(str)      # the link dropped without us closing it
    # make_folder / rename / delete: (op, paths, "" or what went wrong); see remote_ops.
    file_op_done = Signal(str, list, str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._loop = asyncio.new_event_loop()
        self._conn: asyncssh.SSHClientConnection | None = None
        self._sftp: asyncssh.SFTPClient | None = None
        self._sftp_task: asyncio.Future | None = None
        self._gen = 0               # bumped by connect/disconnect on the GUI thread
        self._conn_gen = 0          # the connect that opened _conn
        self._shut = False
        self._emit_guard = threading.RLock()
        self._epoch = 0             # bumped on the loop whenever we close the connection
        self._ready = False
        self._auth_mode = ""
        self._root_path = ""
        self._offered_keys = False  # a key went to the server in the last sign-in
        # Listings are read from the GUI thread (cached) and written from the
        # loop thread, so the cache has its own lock.
        self._cache: dict[str, Listing] = {}
        self._cache_entries = 0
        self._cache_guard = threading.Lock()
        self._listing_slots = asyncio.Semaphore(LISTING_CONCURRENCY)
        self._listings: dict[str, asyncio.Future] = {}   # folder -> the listing under way
        self._sizing: set[str] = set()     # paths being measured or queued
        self._size_queue: list[tuple[str, asyncio.Future]] = []
        self._size_dispatcher: asyncio.Future | None = None
        self._exec_slots = asyncio.Semaphore(SIZE_EXECS)
        self._walk_pool = asyncio.Semaphore(SIZE_POOL)
        self._exec_sizes: bool | None = None   # does measuring by command work here?
        self._file_ops = asyncio.Lock()        # one change on the server at a time, in order
        self._thread = threading.Thread(
            target=self._run_loop, name="sftp-loop", daemon=True
        )
        self._thread.start()

    # ---- event loop plumbing ----------------------------------------
    def _emit(self, signal, *args) -> None:
        """Every signal goes through here: none is sent once shutdown() has
        returned (the QObject may be deleted then), whatever still runs."""
        with self._emit_guard:
            if not self._shut:
                signal.emit(*args)

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _submit(self, coro) -> None:
        """Fire-and-forget a coroutine on the backend loop."""
        if self._loop.is_closed():
            coro.close()
            return
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)

        def _done(f) -> None:
            if f.cancelled():
                return          # the loop stopped (quitting): nothing went wrong
            try:
                f.result()
            except Exception:  # noqa: BLE001 - last-resort guard for the loop
                log.exception("unhandled error in SFTP task")

        fut.add_done_callback(_done)

    def shutdown(self) -> None:
        """Close the connection and stop and close the loop.  Safe to call twice."""
        if self._loop.is_closed():
            return
        self._gen += 1
        self._ready = False
        with self._emit_guard:
            self._shut = True

        async def _close_all() -> None:
            conn = self._conn
            try:
                async with asyncio.timeout(SHUTDOWN_WAIT):
                    await self._teardown()
            except TimeoutError:        # the server has stopped answering
                if conn is not None:
                    conn.abort()
            # A connect, listing or measurement still waiting ends here, so
            # closing the loop doesn't destroy it half-way.
            others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for task in others:
                task.cancel()
            if others:
                await asyncio.wait(others, timeout=SHUTDOWN_WAIT)
        if self._thread.is_alive():
            # Both calls queue work, so they also hold if the loop thread has
            # not reached run_forever yet.
            try:
                asyncio.run_coroutine_threadsafe(_close_all(), self._loop).result(
                    timeout=3 * SHUTDOWN_WAIT)
            except Exception:  # noqa: BLE001
                pass
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=SHUTDOWN_WAIT)
        if not self._thread.is_alive():
            self._loop.close()          # also closes its self-pipe sockets

    async def _teardown(self) -> None:
        """Close the connection.  Everything is forgotten before the first
        wait, so a connect that starts meanwhile finds a clean slate, and
        connection_lost for this connection is ignored."""
        self._ready = False
        self._epoch += 1
        self._listings.clear()
        self._exec_sizes = None
        task, self._sftp_task = self._sftp_task, None
        if task is not None and not task.done():
            task.cancel()
        sftp, self._sftp = self._sftp, None
        if sftp is not None:
            try:
                sftp.exit()
            except Exception:  # noqa: BLE001
                pass
        conn, self._conn = self._conn, None
        if conn is not None:
            await _close(conn)

    def _on_connection_lost(self, conn, exc: Exception | None) -> None:
        """Runs on the loop thread when any connection closes."""
        if conn is None or conn is not self._conn:
            return                      # a close we asked for, or an old link
        gen = self._conn_gen
        self._ready = False
        self._sftp = None
        self._conn = None
        self._listings.clear()
        task, self._sftp_task = self._sftp_task, None
        if task is not None and not task.done():
            task.cancel()
        self.invalidate()
        if gen == self._gen:            # else a newer connect or a disconnect answers
            self._emit(self.connection_lost, str(exc) if exc else "connection closed")

    # ---- cache ---------------------------------------------------------
    def _remember(self, listing: Listing) -> None:
        """Cache a listing, dropping the least recently used folders past
        _CACHE_MAX_ENTRIES."""
        with self._cache_guard:
            old = self._cache.pop(listing.path, None)
            if old is not None:
                self._cache_entries -= len(old.entries)
            self._cache[listing.path] = listing
            self._cache_entries += len(listing.entries)
            while self._cache_entries > _CACHE_MAX_ENTRIES and len(self._cache) > 1:
                oldest = next(iter(self._cache))
                self._cache_entries -= len(self._cache.pop(oldest).entries)

    # ---- public API --------------------------------------------------
    @property
    def is_connected(self) -> bool:
        return self._ready

    @property
    def auth_mode(self) -> str:
        return self._auth_mode

    @property
    def offered_keys(self) -> bool:
        """True only if an SSH key (a key file in ~/.ssh or an ssh-agent
        identity) was actually offered to the server during the last sign-in
        attempt.  False with a password (no keys are tried then), when this
        computer has no key, and from the start of each connect() until a key
        is offered.  Read it when connect_failed("auth") arrives: only then
        is "the server didn't accept the key on this computer" true."""
        return self._offered_keys

    @offered_keys.setter
    def offered_keys(self, value: bool) -> None:
        # A plain bool to the window (its tests set it); connect() resets it.
        self._offered_keys = bool(value)

    def _key_offered(self, gen: int | None) -> None:
        """A key went to the server (on the loop thread).  An older connect
        still signing in doesn't count."""
        if gen is None or gen == self._gen:
            self._offered_keys = True

    @property
    def root_path(self) -> str:
        """The start folder, absolute, without a trailing slash (except "/").

        The configured remote_root (a relative one resolved against the
        server's home folder), or the home folder when remote_root is empty.
        Set before `connected` is emitted; "" while not connected.
        Listing.path of the start folder's listing is the same string.
        """
        return self._root_path

    def connect(self, settings: Settings, password: str | None = None) -> None:
        self._gen += 1
        gen = self._gen
        self._ready = False
        self._offered_keys = False
        self._submit(self._connect(dataclasses.replace(settings), password, gen))

    def disconnect(self) -> None:
        self._gen += 1
        self._ready = False
        self._submit(self._disconnect(self._gen))

    def list_dir(self, path: str, refresh: bool = False) -> None:
        self._submit(self._list_dir(path, refresh))

    def recursive_size(self, path: str) -> None:
        self._submit(self._recursive_size(path))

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

    # ---- changing things on the server (remote_ops has the rules) ------------
    def make_folder(self, path: str) -> None:
        """Make the folder `path` (absolute; its parent must exist; never
        one that is already there).  Answered by file_op_done("mkdir",
        [path], message)."""
        self._submit(self._file_op(ops.OP_MKDIR, [path], lambda: self._make_folder(path)))

    def rename(self, path: str, new_name: str) -> None:
        """Give `path` the name `new_name` (one component) in the same
        folder, never replacing anything.  Answered by file_op_done(
        "rename", [path, new path], message)."""
        self._submit(self._file_op(ops.OP_RENAME, [path, ops.renamed_path(path, new_name)],
                                   lambda: self._rename(path, new_name)))

    def delete(self, paths: list[str]) -> None:
        """Delete `paths` (folders with everything in them; links, never
        what they point at).  Answered by file_op_done("delete", paths,
        message)."""
        paths = list(paths)
        self._submit(self._file_op(ops.OP_DELETE, paths, lambda: self._delete(paths)))

    def _forget_changed(self, folders, trees=()) -> None:
        """Drop the cached listings of `folders`, and of `trees` and every
        folder inside them: they have changed (or gone)."""
        with self._cache_guard:
            for key in list(self._cache):
                if key in folders or any(ops.is_under(key, t) for t in trees):
                    self._cache_entries -= len(self._cache.pop(key).entries)

    # ---- connecting --------------------------------------------------
    async def _connect(self, settings: Settings, password: str | None,
                       gen: int | None = None) -> None:
        if gen is None:
            gen = self._gen             # called directly (tests)
        if gen != self._gen:
            return                      # superseded before it started
        await self._teardown()
        if gen != self._gen:
            return
        self.invalidate()
        self._root_path = ""
        self._auth_mode = ""
        self._offered_keys = False
        host, user = settings.host, settings.user
        try:
            port = int(settings.port)
        except (TypeError, ValueError):
            self._emit(self.connect_failed, "other", f"The port in Settings isn't valid: {settings.port!r}")
            return
        try:
            start = start_folder_setting(settings)
        except ValueError as exc:
            self._emit(self.connect_failed, "other", str(exc))
            return
        self._emit(self.status, f"Connecting to {user}@{host}:{port}…")
        t0 = time.monotonic()

        known_hosts = Path(hostkey.KNOWN_HOSTS)
        client = _client_class()
        # ~/.ssh/config applies (HostName, ProxyJump, IdentityFile…), but as
        # with the transfers' ssh (lftp.SSH_COMMAND: -a -x) it can't lend the
        # server the ssh-agent or the display.
        options = dict(
            host=host, port=port, username=user,
            known_hosts=_trusted_keys, x509_trusted_certs=None,
            agent_forwarding=False, x11_forwarding=False,
            connect_timeout=CONNECT_TIMEOUT,
            keepalive_interval=KEEPALIVE,
            client_version=f"{APP_TITLE.replace(' ', '_')}",
            client_factory=lambda: client(self, gen),
        )
        if password:
            # An explicit password was supplied (from the wallet or the prompt).
            mode, options = "password", dict(options, password=password, client_keys=None)
        else:
            mode, options = "key", dict(options, password=None)
        try:
            conn = await asyncssh.connect(**options)
        except Exception as exc:  # noqa: BLE001 - every failure gets an answer
            if gen == self._gen:
                self._emit(self.connect_failed, *_connect_error(exc, host, known_hosts, port))
            return
        if gen != self._gen:
            await _close(conn)          # a newer connect or a disconnect came in
            return
        self._conn, self._conn_gen = conn, gen
        log.debug("signed in (%s) after %.2f s", mode, time.monotonic() - t0)
        try:
            await self._sign_in_done(conn, mode, start, gen, t0)
        except Exception as exc:  # noqa: BLE001 - never leave "Connecting…" up
            log.exception("connecting failed")
            if gen == self._gen:
                await self._teardown()
                self._emit(self.connect_failed, "other", f"{type(exc).__name__}: {exc}")
            else:
                await self._abandon(conn)

    async def _sign_in_done(self, conn, mode: str, start: str | None, gen: int,
                            t0: float) -> None:
        """Signed in: find and list the start folder, then say connected."""
        # surrogateescape: an undecodable name is left out of its listing
        # (it fails is_safe_remote_name) instead of failing the folder.
        self._sftp_task = asyncio.ensure_future(
            conn.start_sftp_client(path_errors="surrogateescape"))

        # The first listing runs over an exec channel while SFTP is still
        # starting, so the start folder is on screen as soon as possible.
        t1 = time.monotonic()
        try:
            first = await _exec_listing(conn, start)
        except Exception as exc:  # noqa: BLE001 - any failure: use SFTP
            log.debug("fast first listing unavailable after %.2f s (%s: %s); using SFTP",
                      time.monotonic() - t1, type(exc).__name__, exc)
            first = None
        if gen != self._gen:
            await self._abandon(conn)
            return
        if first is not None:
            self._remember(first)
            root = first.path
            log.debug("start folder %r listed over exec: %d entries in %.2f s",
                      root, len(first.entries), time.monotonic() - t1)
        else:
            sftp = await self._finish_sftp(gen)
            if sftp is None:
                if gen != self._gen:
                    await self._abandon(conn)
                return
            root = await self._open_start_folder(sftp, start, gen)
            if root is None:
                if gen != self._gen:
                    await self._abandon(conn)
                return

        self._root_path = root
        self._auth_mode = (
            "Connected via password" if mode == "password" else "Connected via key"
        )
        self._ready = True
        if gen != self._gen:            # superseded on the GUI thread just now:
            self._ready = False         # the newer request closes this connection
            return
        log.debug("connected after %.2f s; start folder %r", time.monotonic() - t0, root)
        self._emit(self.connected, self._auth_mode)
        if self._sftp is None:
            await self._finish_sftp(gen)
            log.debug("SFTP ready after %.2f s", time.monotonic() - t0)

    async def _abandon(self, conn) -> None:
        """A newer connect or a disconnect came in while a connect waited:
        close what it opened (unless the newer request already took over)."""
        if self._conn is conn:
            await self._teardown()
        else:
            await _close(conn)

    async def _fail_connect(self, gen: int, message: str) -> None:
        if gen == self._gen:
            await self._teardown()
            self._emit(self.connect_failed, "other", message)

    async def _home_folder(self, sftp, gen: int) -> str | None:
        """The home folder's absolute path over SFTP; reports failures itself."""
        try:
            home = await sftp.realpath(".")
        except (asyncssh.Error, OSError) as exc:
            await self._fail_connect(gen, f"Couldn't find the home folder on the server: {exc}")
            return None
        if gen != self._gen:
            return None
        if isinstance(home, bytes):
            home = home.decode("utf-8", "surrogateescape")
        if not isinstance(home, str) or not is_safe_remote_path(home):
            await self._fail_connect(
                gen, f"The home folder on the server has a name this app can't use: "
                     f"{home!r}. Choose a start folder in Settings.")
            return None
        return _normalise(home)

    async def _open_start_folder(self, sftp, start: str | None, gen: int) -> str | None:
        """Over SFTP (the first listing didn't work by command): the start
        folder resolved against the home folder when it needs to be, then
        listed and cached, so a missing one fails the connect clearly.  None
        when superseded or failed (reported)."""
        if start is None or not start.startswith("/"):
            home = await self._home_folder(sftp, gen)
            if home is None:
                return None
            root = home if start is None else _normalise(f"{home}/{start}")
        else:
            root = start
        t1 = time.monotonic()
        try:
            listing = await _fetch_listing(sftp, root)
        except (asyncssh.Error, OSError) as exc:
            await self._fail_connect(gen, _start_folder_error(start, root, exc))
            return None
        if gen != self._gen:
            return None
        self._remember(listing)
        log.debug("start folder %r listed over SFTP: %d entries in %.2f s",
                  root, len(listing.entries), time.monotonic() - t1)
        return root

    async def _finish_sftp(self, gen: int):
        """The SFTP client once it has started, or None: superseded (nothing
        said) or failed (reported as connect_failed)."""
        task = self._sftp_task
        if task is None:
            return self._sftp
        try:
            sftp = await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled():
                raise                   # this coroutine itself is being cancelled
            return None
        except Exception as exc:  # noqa: BLE001
            if gen == self._gen and task is self._sftp_task:
                await self._teardown()
                self._emit(self.connect_failed, "other", f"SFTP subsystem failed: {exc}")
            return None
        if gen != self._gen or task is not self._sftp_task:
            return None
        self._sftp = sftp
        return sftp

    async def _get_sftp(self) -> asyncssh.SFTPClient | None:
        """The SFTP client, waiting for it if it is still starting."""
        if self._sftp is not None:
            return self._sftp
        task = self._sftp_task
        if task is None:
            return None
        try:
            sftp = await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled():
                raise
            return None
        except Exception:  # noqa: BLE001 - reported by _finish_sftp
            return None
        if task is not self._sftp_task:
            return None
        self._sftp = sftp
        return sftp

    async def _disconnect(self, gen: int | None = None) -> None:
        await self._teardown()
        if gen is not None and gen != self._gen:
            return              # a connect came in after it: that one answers
        self._auth_mode = ""
        self._root_path = ""
        self.invalidate()
        self._emit(self.disconnected)

    # ---- listings ----------------------------------------------------
    async def _list_dir(self, path: str, refresh: bool) -> None:
        key = path.rstrip("/") or "/"
        try:
            if not refresh:
                hit = self.cached(key)
                if hit is not None:
                    self._emit(self.listing_ready, hit)
                    return
            if not self._ready:
                self._emit(self.listing_failed, path, "Not connected.")
                return
            if not is_safe_remote_path(key):
                self._emit(self.listing_failed, path, f"ValueError: this app can't open {key!r}")
                return
            # A folder already being listed isn't listed twice at once.
            job = self._listings.get(key)
            if job is None:
                job = asyncio.ensure_future(self._listing_job(key))
                self._listings[key] = job
                job.add_done_callback(functools.partial(self._listing_finished, key))
            result = await asyncio.shield(job)
        except Exception as exc:  # noqa: BLE001 - every request gets an answer
            log.exception("listing %r failed", key)
            result = f"{type(exc).__name__}: {exc}"
        if result is None:
            return                      # a connect or disconnect came in: it answers
        if isinstance(result, Listing):
            self._emit(self.listing_ready, result)
        else:
            self._emit(self.listing_failed, path, result)

    def _listing_finished(self, key: str, job: asyncio.Future) -> None:
        if self._listings.get(key) is job:
            del self._listings[key]

    async def _listing_job(self, key: str) -> Listing | str | None:
        """One folder: a Listing, a message for listing_failed, or None when
        we closed the connection meanwhile.  Several run at once (each on
        its own handle), so a small folder doesn't wait behind a big one."""
        epoch = self._epoch
        t0 = time.monotonic()
        async with self._listing_slots:
            if epoch != self._epoch:
                return None
            try:
                async with asyncio.timeout(LISTING_TIME_LIMIT):
                    sftp = await self._get_sftp()
            except TimeoutError:
                return None if epoch != self._epoch else "TimeoutError: SFTP didn't start in time"
            if sftp is None:
                return None if epoch != self._epoch else "Not connected."
            waited = time.monotonic() - t0
            try:
                result: Listing | str = await _fetch_listing(sftp, key)
            except (asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath):
                result = f"No such directory: {key}"
            except asyncssh.SFTPPermissionDenied:
                result = f"Permission denied: {key}"
            except (asyncssh.Error, OSError) as exc:      # TimeoutError included
                result = f"{type(exc).__name__}: {exc}"
        if epoch != self._epoch:
            return None
        if isinstance(result, Listing):
            self._remember(result)
            if waited > 0.05:
                log.debug("listing %r waited %.2f s for a free slot or SFTP", key, waited)
        return result

    # ---- folder sizes --------------------------------------------------
    async def _recursive_size(self, path: str) -> None:
        """Queue `path` to be measured and wait for its answer.  Requests that
        arrive together are measured together: by one command when the
        server allows it, else by SFTP walks sharing SIZE_POOL listings."""
        if not self._ready:
            self._emit(self.size_failed, path, "Not connected.")
            return
        if path in self._sizing:
            return          # already queued or running; its size_ready answers this too
        self._sizing.add(path)
        answered = asyncio.get_running_loop().create_future()
        self._size_queue.append((path, answered))
        if self._size_dispatcher is None:
            self._size_dispatcher = asyncio.ensure_future(self._dispatch_sizes())
        await answered

    async def _dispatch_sizes(self) -> None:
        try:
            while self._size_queue:
                await asyncio.sleep(SIZE_BATCH_WAIT)    # let requests sent together arrive
                await self._exec_slots.acquire()        # released by _measure_batch
                batch, self._size_queue = self._size_queue, []
                asyncio.ensure_future(self._measure_batch(batch)).add_done_callback(_log_failure)
        finally:
            self._size_dispatcher = None

    async def _measure_batch(self, batch: list[tuple[str, asyncio.Future]]) -> None:
        paths = [path for path, _ in batch]
        epoch = self._epoch
        results: dict[str, object] = {}
        slot = True                     # the exec slot the dispatcher took
        try:
            todo: list[str] = []
            for path in paths:
                key = path.rstrip("/") or "/"
                if is_safe_remote_path(key):
                    todo.append(path)
                else:
                    results[path] = f"ValueError: this app can't measure {key!r}"
            conn = self._conn
            if todo and conn is not None and self._exec_sizes is not False:
                t0 = time.monotonic()
                try:
                    answers = await _exec_sizes(conn, [p.rstrip("/") or "/" for p in todo])
                except Exception as exc:  # noqa: BLE001 - any failure: walk over SFTP
                    log.debug("measuring by command unavailable (%s: %s); using SFTP",
                              type(exc).__name__, exc)
                    if conn is self._conn and not isinstance(exc, asyncssh.ChannelOpenError):
                        self._exec_sizes = False
                else:
                    if conn is self._conn:
                        self._exec_sizes = True
                    for path, answer in zip(todo, answers):
                        if answer is not None:
                            results[path] = answer
                    log.debug("measured %d of %d path(s) by command in %.2f s",
                              sum(a is not None for a in answers), len(todo),
                              time.monotonic() - t0)
            self._exec_slots.release()
            slot = False
            rest = [path for path in todo if path not in results]
            if rest:
                try:
                    async with asyncio.timeout(LISTING_TIME_LIMIT):
                        sftp = await self._get_sftp()
                except TimeoutError:
                    sftp = None
                if sftp is None:
                    results.update(dict.fromkeys(rest, "Not connected."))
                else:
                    outcomes = await asyncio.gather(
                        *(_walk_size(sftp, path, pool=self._walk_pool) for path in rest),
                        return_exceptions=True)
                    results.update(zip(rest, outcomes))
        except Exception as exc:  # noqa: BLE001 - never leave "Measuring…" up
            log.exception("measuring %r failed", paths)
            for path in paths:
                results.setdefault(path, exc)
        finally:
            if slot:
                self._exec_slots.release()
            for path in paths:
                self._sizing.discard(path)
        stale = epoch != self._epoch
        for path, answered in batch:
            self._answer_size(path, "Not connected." if stale else
                              results.get(path, "Not connected."))
            if not answered.done():
                answered.set_result(None)

    def _answer_size(self, path: str, result) -> None:
        if isinstance(result, int) and not isinstance(result, bool):
            self._emit(self.size_ready, path, result)
        elif isinstance(result, str):
            self._emit(self.size_failed, path, result)
        elif isinstance(result, SizeLimitError):
            log.warning("could not measure %r: %s", path, result)
            self._emit(self.size_failed, path, str(result))
        else:
            if not isinstance(result, (asyncssh.Error, OSError)):
                log.error("measuring %r failed", path, exc_info=result)
            self._emit(self.size_failed, path, f"{type(result).__name__}: {result}")

    # ---- changing things on the server ------------------------------------------
    async def _file_op(self, op: str, paths: list, work) -> None:
        """Run one change (one at a time, in the order asked) and answer it,
        whatever happens."""
        try:
            async with self._file_ops:
                message = await work() if self._ready else ops.NOT_CONNECTED
        except ops.OpError as exc:
            message = exc.message
        except Exception as exc:  # noqa: BLE001 - every request gets an answer
            log.exception("%s %r failed", op, paths)
            message = f"Something went wrong: {type(exc).__name__}: {exc}"
        if message:
            log.info("%s %r: %s", op, paths, message)
        self._emit(self.file_op_done, op, list(paths), message or "")

    async def _op_sftp(self):
        try:
            async with asyncio.timeout(ops.OP_TIME_LIMIT):
                sftp = await self._get_sftp()
        except TimeoutError:
            sftp = None
        if sftp is None:
            raise ops.OpError(ops.NOT_CONNECTED)
        return sftp

    async def _make_folder(self, path: str) -> str:
        path = ops.target(path)
        folder, name = ops.parent_of(path), ops.name_of(path)
        sftp = await self._op_sftp()
        try:
            async with asyncio.timeout(ops.OP_TIME_LIMIT):
                if await _lexists(sftp, path):
                    raise ops.OpError(ops.exists_message(name, folder))
                try:
                    await sftp.mkdir(path)
                except (asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath):
                    raise ops.OpError(ops.mkdir_failed(
                        name, folder, "that folder isn't on the server any more")) from None
                except asyncssh.SFTPError as exc:
                    if not isinstance(exc, asyncssh.SFTPConnectionLost) \
                            and await _lexists(sftp, path):
                        raise ops.OpError(ops.exists_message(name, folder)) from None
                    raise
        except ops.OpError:
            raise
        except (asyncssh.Error, OSError) as exc:        # TimeoutError included
            raise ops.OpError(ops.mkdir_failed(name, folder, _op_reason(exc))) from None
        finally:
            self._forget_changed({folder})
        return ""

    async def _name_taken(self, sftp, folder: str, old: str, name: str) -> bool:
        """Is `name` taken in `folder`, where `old` is being renamed to it?"""
        if not await _lexists(sftp, ops.child(folder, name)):
            return False
        if name.casefold() != old.casefold():
            return True
        # Only the case differs: a server that ignores case found the item
        # itself.  Its folder says whether that exact name is there too.
        names, _ = await _readdir(sftp, folder.encode("utf-8"), raw=True)
        return name.encode("utf-8") in {e.filename for e in names}

    async def _rename(self, path: str, new_name: str) -> str:
        path = ops.target(path)
        name = ops.new_name(new_name)
        folder, old = ops.parent_of(path), ops.name_of(path)
        new_path = ops.child(folder, name)
        if new_path == path:
            return ""
        sftp = await self._op_sftp()
        try:
            async with asyncio.timeout(ops.OP_TIME_LIMIT):
                if not await _lexists(sftp, path):
                    raise ops.OpError(ops.gone_message(old))
                if await self._name_taken(sftp, folder, old, name):
                    raise ops.OpError(ops.exists_message(name, folder))
                try:
                    # The standard rename never replaces anything (OpenSSH:
                    # link() for a file, a check first for anything else).
                    await sftp.rename(path, new_path)
                except (asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath,
                        asyncssh.SFTPPermissionDenied, asyncssh.SFTPConnectionLost):
                    raise
                except asyncssh.SFTPError as exc:
                    if await self._name_taken(sftp, folder, old, name):
                        raise ops.OpError(ops.exists_message(name, folder)) from None
                    # Some filesystems refuse the standard rename's hard
                    # link; POSIX rename works there, and the name was just
                    # seen to be free.
                    try:
                        await sftp.posix_rename(path, new_path)
                    except asyncssh.SFTPOpUnsupported:
                        raise exc from None
        except ops.OpError:
            raise
        except (asyncssh.Error, OSError) as exc:
            raise ops.OpError(ops.rename_failed(old, name, _op_reason(exc))) from None
        finally:
            self._forget_changed({folder}, [path])
        return ""

    async def _delete(self, paths: list) -> str:
        tops = ops.outermost([ops.target(p) for p in paths])
        if not tops:
            return ""
        sftp = await self._op_sftp()
        plan = ops.DeletePlan(tops)
        try:
            await self._plan_delete(sftp, plan)
            await self._carry_out(sftp, plan)
        finally:
            self._forget_changed({ops.parent_of(t) for t in tops}, tops)
        return ""

    async def _plan_delete(self, sftp, plan: ops.DeletePlan) -> None:
        """Everything to delete, deepest first, in plan.steps; nothing is
        deleted yet.  lstat for the items asked for, and READDIR's
        attributes inside folders (an lstat's, as OpenSSH sends them): a
        link is never followed, only removed."""
        top = plan.tops[0]
        try:
            async with asyncio.timeout(ops.DELETE_LOOK_TIME):
                for index, top in enumerate(plan.tops):
                    raw = top.encode("utf-8")
                    try:
                        st = await sftp.lstat(raw)
                    except (asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath):
                        raise ops.OpError(f"{ops.gone_message(ops.name_of(top))} "
                                          "Nothing was deleted.") from None
                    except (asyncssh.Error, OSError) as exc:
                        raise ops.OpError(ops.couldnt_look(top, top, _op_reason(exc))) from None
                    if st.permissions is not None and statmod.S_ISDIR(st.permissions):
                        await self._plan_folder(sftp, plan, index, raw)
                    else:
                        plan.steps.append(ops.Step(raw, False, index))
                    if len(plan.steps) > ops.DELETE_MAX_ITEMS:
                        raise ops.OpError(ops.too_many(top))
        except TimeoutError:
            raise ops.OpError(ops.too_slow_looking(top)) from None

    async def _plan_folder(self, sftp, plan: ops.DeletePlan, index: int, root: bytes) -> None:
        top = plan.tops[index]
        limit = min(MAX_LISTING_ENTRIES, ops.DELETE_MAX_ITEMS + 1)
        folders = [root]                    # in the order found: parents before children
        files: dict[bytes, list[bytes]] = {}
        queue = [root]
        count = len(plan.steps)
        while queue:
            batch, queue = queue[:SIZE_CONCURRENCY], queue[SIZE_CONCURRENCY:]
            results = await asyncio.gather(
                *(_readdir(sftp, folder, raw=True, limit=limit) for folder in batch),
                return_exceptions=True)
            for folder, result in zip(batch, results):
                if isinstance(result, BaseException):
                    if isinstance(result, (asyncssh.Error, OSError)):
                        raise ops.OpError(ops.couldnt_look(top, folder, _op_reason(result)))
                    raise result
                names, truncated = result
                if truncated:
                    raise ops.OpError(ops.too_many(top))
                for item in names:
                    name = item.filename
                    if not _raw_name_ok(name):
                        raise ops.OpError(ops.unsendable(top, name))
                    path = folder + b"/" + name
                    perms = item.attrs.permissions
                    if perms is None:           # not sent: ask (never following a link)
                        try:
                            perms = (await sftp.lstat(path)).permissions or 0
                        except (asyncssh.Error, OSError) as exc:
                            raise ops.OpError(
                                ops.couldnt_look(top, path, _op_reason(exc))) from None
                    if statmod.S_ISDIR(perms):
                        folders.append(path)
                        queue.append(path)
                    else:                       # a file, a link, anything else: removed as is
                        files.setdefault(folder, []).append(path)
                    count += 1
                    if count > ops.DELETE_MAX_ITEMS:
                        raise ops.OpError(ops.too_many(top))
        for folder in reversed(folders):        # children before their parents
            plan.steps.extend(ops.Step(p, False, index) for p in files.get(folder, ()))
            plan.steps.append(ops.Step(folder, True, index))

    async def _carry_out(self, sftp, plan: ops.DeletePlan) -> None:
        """Delete plan.steps in order (the files of a folder several at
        once), stopping at the first error.  Something already gone counts
        as deleted."""
        steps = plan.steps
        i = 0
        current: ops.Step | None = None
        gone = (asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath)
        try:
            async with asyncio.timeout(ops.DELETE_TIME_LIMIT):
                while i < len(steps):
                    current = steps[i]
                    if current.folder:
                        try:
                            await sftp.rmdir(current.path)
                        except gone:
                            pass
                        except (asyncssh.Error, OSError) as exc:
                            raise ops.OpError(
                                ops.step_failed(plan, current, _op_reason(exc))) from None
                        plan.finished(current)
                        i += 1
                        continue
                    batch = []
                    while i < len(steps) and not steps[i].folder and len(batch) < _DELETE_BATCH:
                        batch.append(steps[i])
                        i += 1
                    results = await asyncio.gather(*(sftp.remove(s.path) for s in batch),
                                                   return_exceptions=True)
                    failed = None
                    for step, result in zip(batch, results):
                        if isinstance(result, BaseException) and not isinstance(result, gone):
                            if failed is None:
                                failed = (step, result)
                        else:
                            plan.finished(step)
                    if failed is not None:
                        step, exc = failed
                        if not isinstance(exc, (asyncssh.Error, OSError)):
                            raise exc
                        raise ops.OpError(ops.step_failed(plan, step, _op_reason(exc)))
        except TimeoutError:
            raise ops.OpError(ops.too_slow_deleting(plan, current)) from None


async def _walk_size(sftp, path: str, *,
                     max_entries: int = SIZE_MAX_ENTRIES,
                     time_limit: float = SIZE_TIME_LIMIT,
                     concurrency: int = SIZE_CONCURRENCY,
                     pool: asyncio.Semaphore | None = None) -> int:
    """Total size of a remote path, counting what a download would fetch.

    A path that is itself a symlink is followed (the download follows it
    too), but symlinks inside folders are never followed or counted: the
    downloader skips them.  Each folder is listed once (duplicate names
    from a hostile server are ignored), several folders are listed at once
    (no more than `pool` allows over all the walks sharing it), and unsafe
    names are left out, as in the browser.

    Raises SizeLimitError past max_entries items, time_limit seconds or
    _SIZE_PATH_BUDGET bytes of folder paths, and the SFTP error for a
    missing top-level path or a lost connection.  Folders that cannot be
    read (gone, no permission) count as empty.
    """
    st = await sftp.stat(path)              # follows a top-level symlink
    if st.permissions and not statmod.S_ISDIR(st.permissions):
        return int(st.size or 0)

    root = path.rstrip("/") or "/"
    total = 0
    count = 0
    path_bytes = len(root)
    visited = {root}
    queue: asyncio.Queue[str] = asyncio.Queue()
    queue.put_nowait(root)
    dropped = _Dropped()

    async def read(folder: str):
        limit = min(MAX_LISTING_ENTRIES, max_entries - count + 1)
        if pool is None:
            return await _readdir(sftp, folder, dropped=dropped, limit=limit)
        async with pool:
            return await _readdir(sftp, folder, dropped=dropped, limit=limit)

    async def worker() -> None:
        nonlocal total, count, path_bytes
        while True:
            folder = await queue.get()
            try:
                try:
                    names, truncated = await read(folder)
                except _skippable() as exc:
                    log.debug("size: skipping %r (%s)", folder, exc)
                    continue
                count += len(names)
                if truncated or count > max_entries:
                    raise SizeLimitError(
                        f"too many items to measure (more than {max(count, 1):,})")
                for item in names:
                    perms = item.attrs.permissions or 0
                    if statmod.S_ISLNK(perms):
                        continue            # never followed, never downloaded
                    if statmod.S_ISDIR(perms):
                        child = _child_path(folder, item.filename)
                        if child in visited:
                            continue
                        visited.add(child)
                        path_bytes += len(child)
                        if path_bytes > _SIZE_PATH_BUDGET:
                            raise SizeLimitError("too many nested folders to measure")
                        queue.put_nowait(child)
                    else:
                        total += int(item.attrs.size or 0)
            finally:
                queue.task_done()

    workers = [asyncio.ensure_future(worker()) for _ in range(max(1, concurrency))]
    finished = asyncio.ensure_future(queue.join())
    try:
        async with asyncio.timeout(time_limit):
            await asyncio.wait([finished, *workers], return_when=asyncio.FIRST_COMPLETED)
    except TimeoutError:
        raise SizeLimitError(
            f"measuring took longer than {time_limit:.0f} seconds") from None
    finally:
        for task in (finished, *workers):
            task.cancel()
        results = await asyncio.gather(finished, *workers, return_exceptions=True)
        dropped.report(root)
    for result in results:
        if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
            raise result
    return total
