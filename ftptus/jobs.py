"""Transfer queue: job model, lftp process control, and the move phase.

Downloads and uploads share one queue, one scheduler and the same limits
(Settings.concurrent_jobs); Job.direction says which way a job goes.

Remote names are untrusted (whoever put the files on the server chose them).  The rules here:
  - a job's local name is one checked path component (validation), and lftp
    is always told the exact local target, never left to derive it;
  - nothing in a download, a staging folder or a resume-state backup is ever
    followed through a symbolic link: links are skipped, not copied, read or
    written through;
  - lftp's script (with the password) only ever goes to lftp's stdin.

Local names are untrusted as well when uploading (files on this computer may
have been named by anyone): the item's own name and every name inside an uploaded
folder must pass the same checks, a link is never uploaded (nor anything it
points to), and only plain files and folders are sent.  Uploads never use the
staging folder, the move phase or the resume-state copies: lftp reads the
source where it is and the server keeps the partial upload.
"""
from __future__ import annotations

import datetime
import errno
import hashlib
import json
import logging
import math
import os
import posixpath
import queue
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
import unicodedata
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TypeVar

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal

from . import certs, lftp
from .config import PROTOCOLS, STAGING_FSTYPES, Settings
from .fsinfo import (
    HEADROOM, free_bytes, free_known, fstype, mount_point, needs_staging, read_only,
    same_filesystem, space_floor,
)
from .localfs import name_problem
from .logfilter import RedactingPipe
from .naming import Clash, find_clashes, fold_key, free_name
from .paths import (
    LEGACY_LOG_DIR,
    LOG_DIR,
    QUEUE_FILE,
    RESUME_DIR,
    ensure_dirs,
    fsync_dir,
    write_private_file,
)
from .paths import SCRIPT_DIR as LEGACY_SCRIPT_DIR
from . import kiofuse, progress
from .places import missing_drive, not_answering
from .progress import (
    RateMeter,
    UploadMeter,
    count_ftp_connections,
    count_ssh_children,
    scan_payload,
)
from .validation import (
    has_control_chars, has_direction_override, is_anonymous, is_safe_remote_name, is_safe_remote_path,
)

if sys.platform == "darwin":
    # fsync doesn't flush a Mac drive's own cache; F_FULLFSYNC does (item 14).
    from .macos.durable import sync_data, sync_file  # noqa: F401
    from .macos.durable import sync_dir as fsync_dir  # noqa: F811
else:
    def sync_data(fd: int) -> None:
        """The periodic sync while a big file is moved (keeps the last one short)."""
        os.fdatasync(fd)

    def sync_file(fd: int) -> None:
        """The final sync of a moved file, before its staged copy is deleted."""
        os.fsync(fd)


log = logging.getLogger(__name__)

POLL_MS = 1000
IDLE_POLL_MS = 30_000
SAVE_DELAY_MS = 300                   # queue saves within this window are coalesced
BIG_TREE_FILES = 2000                 # downloads with more files than this ...
BIG_TREE_SCAN_S = 4.0                 # ... are measured every few seconds, not every second
SCRIPT_AT_ONCE = 4096                 # a script this long fits any pipe (_write_script)
MOVE_CHUNK = 8 * 1024 * 1024
MOVE_PROGRESS_S = 0.25                # at most ~4 move-progress signals a second
LOG_TAIL_BYTES = 64 * 1024            # how much of a log a failure message reads
LOG_MAX_AGE = 30 * 24 * 3600          # job logs older than this are pruned at startup
LOG_MAX_BYTES = 16 * 1024 * 1024      # a running job's log is trimmed past this ...
LOG_KEEP_BYTES = 4 * 1024 * 1024      # ... to its last few MB

UNSAFE_NAME = lftp.UNSAFE_NAME        # "This item's name can't be downloaded safely."
LFTP_MISSING = "lftp is not installed."   # messages.install_lftp_advice() says how to get it
# The destination's drive is mounted read-only: found before anything is
# downloaded (it used to fail only at the move, after the whole download).
READ_ONLY_DRIVE = "The destination drive is read-only."

# Why an upload didn't start or stopped, as the job's error (messages.py turns
# them into plain words).  None of them contains a name.
UNSAFE_UPLOAD_NAME = lftp.UNSAFE_UPLOAD_NAME   # "This item's name can't be uploaded safely."
UPLOAD_UNSAFE_INSIDE = "Something inside this folder has a name that can't be uploaded safely: "
UPLOAD_MISSING = "The item to upload is no longer on this computer."
UPLOAD_LINK = "The item to upload is a link to something else, so it wasn't uploaded."
UPLOAD_NOT_PLAIN = "The item to upload isn't a plain file or folder, so it wasn't uploaded."
UPLOAD_TAKEN = "Something with the same name is already on the server, so nothing was replaced."
UPLOAD_SIZE_DIFFERS = ("The server said the upload was complete, but the file it has "
                       "isn't the same size as the one sent.")
SHORT_RETRIES = 2          # times the rest is sent again when the server has less
# lftp's words when the source grew while it was read, and when `put -c`
# finds the server already has as much as this computer (lftp 4.9.3, measured).
_LFTP_GREW = "file size increased during transfer"

# ---- start at a set time --------------------------------------------------
# While a set time is still to come (Settings.scheduled_start), nothing new
# starts and every waiting job's waiting_reason says when it will:
# "Starts at 23:00", "Starts tomorrow at 07:30".  The window recognises the
# words by this beginning.
STARTS = "Starts "


def start_words(when: float, now: float) -> str:
    """When a set time is, as a person says it after "Starts": 'at 23:00'
    (today), 'tomorrow at 07:30', 'on 30 Nov at 07:30' (further off), on
    this computer's clock and in the 24-hour times the app uses everywhere
    (humanize.friendly_date).  '' if `when` can't be a time."""
    try:
        moment = datetime.datetime.fromtimestamp(when)
        today = datetime.datetime.fromtimestamp(now).date()
    except (OverflowError, OSError, ValueError, TypeError):
        return ""
    days = (moment.date() - today).days
    clock = f"{moment:%H:%M}"
    if days <= 0:
        return f"at {clock}"
    if days == 1:
        return f"tomorrow at {clock}"
    if moment.year == today.year:
        return f"on {moment.day} {moment:%b} at {clock}"
    return f"on {moment.day} {moment:%b %Y} at {clock}"


def scheduled_reason(when: float, now: float) -> str:
    """A waiting job's waiting_reason while the set time `when` is still to
    come: 'Starts at 23:00', 'Starts tomorrow at 07:30'."""
    words = start_words(when, now)
    return STARTS + (words or "later")


def is_scheduled_reason(reason: str) -> bool:
    """True for a waiting_reason that means "waits for the set time"."""
    return reason.startswith(STARTS)


# ---- the order of the queue -------------------------------------------------
# JobManager.jobs is the queue: waiting transfers start from the top of it,
# downloads and uploads alike, and the Transfers list shows it in this order.
# The person can change it (JobManager.move / move_before).  These two work
# out a new order without changing anything, so the list can also ask "would
# this move anything?" (to enable its menu items) about the rows it shows.
MOVES = ("top", "up", "down", "bottom")
_T = TypeVar("_T")


def _same(x):
    return x


def _chosen_set(chosen) -> set:
    return {chosen} if isinstance(chosen, str) else set(chosen)


def moved_order(order: Sequence[_T], chosen: Iterable[str], where: str,
                key: Callable[[_T], str] = _same) -> list[_T]:
    """`order` with the `chosen` items (by key: a job's id) moved as one
    block, keeping their order: to the "top", one place "up", one place
    "down" or to the "bottom".  "up" and "down" move the block past the
    neighbouring item and stop at the ends; a block with gaps closes up
    first, starting one place above its first item ("up") or ending one
    place below its last one ("down").  Keys not in `order` are ignored, and
    `order` itself is never changed."""
    if where not in MOVES:
        raise ValueError(f"unknown move {where!r}")
    picked = _chosen_set(chosen)
    at_ = [i for i, x in enumerate(order) if key(x) in picked]
    if not at_:
        return list(order)
    block = [order[i] for i in at_]
    rest = [x for x in order if key(x) not in picked]
    if where == "top":
        return block + rest
    if where == "bottom":
        return rest + block
    if where == "up":
        spot = max(0, at_[0] - 1)                      # none chosen before the first
    else:
        spot = min(len(rest), at_[-1] - len(block) + 2)
    return rest[:spot] + block + rest[spot:]


def moved_before(order: Sequence[_T], chosen: Iterable[str], target: str | None,
                 key: Callable[[_T], str] = _same) -> list[_T]:
    """`order` with the `chosen` items moved as one block (keeping their
    order) to just before the item whose key is `target`, or to the end when
    `target` is None: a drop between two rows.  Dropped on one of its own
    items, the block goes where that item is (before the next item that
    isn't moving), so dropping a block in place changes nothing.  An unknown
    target changes nothing either; unknown chosen keys are ignored."""
    picked = _chosen_set(chosen)
    block = [x for x in order if key(x) in picked]
    if not block:
        return list(order)
    rest = [x for x in order if key(x) not in picked]
    if target is not None:
        found = next((i for i, x in enumerate(order) if key(x) == target), -1)
        if found < 0:
            return list(order)
        if target in picked:
            target = next((key(x) for x in order[found + 1:] if key(x) not in picked), None)
    spot = len(rest) if target is None else next(
        i for i, x in enumerate(rest) if key(x) == target)
    return rest[:spot] + block + rest[spot:]


_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_NOFOLLOW_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC


class Phase(StrEnum):
    QUEUED = "Queued"
    SIZING = "Measuring"
    DOWNLOADING = "Downloading"
    # A running transfer in either direction is DOWNLOADING; TRANSFERRING is
    # the same member under a name that reads right for uploads
    # (Phase.TRANSFERRING is Phase.DOWNLOADING).  The window shows
    # "Uploading" for a job whose direction is "upload".
    TRANSFERRING = "Downloading"
    MOVING = "Moving"
    DONE = "Done"
    FAILED = "Failed"
    PAUSED = "Paused"
    CANCELLED = "Cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in (Phase.DONE, Phase.FAILED, Phase.CANCELLED)

    @property
    def is_active(self) -> bool:
        return self in (Phase.DOWNLOADING, Phase.MOVING)


_PERSISTED = (
    "id", "name", "remote_path", "local_name", "is_dir", "destination", "use_staging",
    "staging_root", "phase", "total_bytes", "done_bytes", "segments",
    "parallel", "created_at", "error", "log_path",
    "direction", "local_source", "overwrite",
    "protocol", "host", "port", "user", "note", "target",
    "one_part",
)

# How from_dict checks what a saved queue says (the file is the app's own,
# but a damaged or hand-edited one must not stop the app from starting).
_STR_FIELDS = ("id", "name", "remote_path", "local_name", "destination", "staging_root",
               "error", "log_path", "direction", "local_source", "protocol", "host", "user",
               "note", "target")
_COUNT_FIELDS = ("total_bytes", "done_bytes", "segments", "parallel", "port")
_BOOL_FIELDS = ("is_dir", "use_staging", "overwrite", "one_part")

# Which way a job goes (Job.direction).
DIRECTIONS = ("download", "upload")


@dataclass
class Job:
    name: str                  # what the window shows
    remote_path: str
    is_dir: bool
    destination: str
    segments: int = 16
    parallel: int = 2
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    phase: Phase = Phase.QUEUED
    total_bytes: int = 0
    done_bytes: int = 0
    use_staging: bool = False
    staging_root: str = ""
    error: str = ""
    log_path: str = ""
    created_at: float = field(default_factory=time.time)
    # The file or folder name the download gets on this computer.  Defaults to
    # the last component of remote_path.  Must pass
    # validation.is_safe_remote_name, or the job fails without starting.
    local_name: str = ""
    # Which way the job goes.  "download": server -> this computer, from
    # remote_path into destination/local_name (as above).  "upload": this
    # computer -> server, from local_source to remote_path (the full path it
    # gets on the server, after any "Keep both" renaming); destination then
    # holds the server folder it goes into, for the list to show.
    direction: str = "download"     # one of DIRECTIONS
    local_source: str = ""          # uploads: the file or folder sent (absolute path)
    overwrite: bool = False         # uploads: replace what is already at remote_path
    # The server the job belongs to, as Settings had it when it was queued.
    # It only ever starts while Settings point at that same server
    # (JobManager._start_due), with that server's password.
    protocol: str = ""
    host: str = ""
    port: int = 0
    user: str = ""
    # Something the person should know about how it went (plain words, for
    # the Details view), e.g. names inside a download that had to be changed.
    note: str = ""
    # Downloads straight into the destination: what this job made there, so a
    # later attempt never takes someone else's file for its own
    # (JobManager._owns_target); "staged" for one that ran in the staging
    # folder.  "" = nothing yet, or an older version's job.
    target: str = ""
    # Downloads: what is there was only ever fetched over one connection, so
    # each file was written from its start on and has no gaps.
    one_part: bool = False

    # runtime only
    speed: float = 0.0
    eta: float | None = None
    connections: int = 0
    move_total: int = 0
    move_done: int = 0
    waiting_reason: str = ""   # e.g. "Waiting for Media to be plugged in"
    # A folder download's files (job_files) and how far each one got: bytes
    # on disk by its path inside the folder, and the ones lftp is writing,
    # as last measured (progress.scan_payload).
    files: list | None = field(default=None, repr=False)
    files_seen: tuple = field(default=(), repr=False)   # the listing file read (size, mtime)
    file_done: dict = field(default_factory=dict, repr=False)
    file_busy: set = field(default_factory=set, repr=False)
    # Each file's own speed (bytes a second) while it is being written.
    file_speed: dict = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if not self.local_name:
            self.local_name = posixpath.basename(self.remote_path.rstrip("/"))

    # ---- derived paths ----------------------------------------------
    @property
    def has_safe_local_name(self) -> bool:
        return is_safe_remote_name(self.local_name)

    @property
    def _payload_name(self) -> str:
        # An unsafe name (e.g. ".." or "sub/..") never becomes a path.  Such a
        # job fails before lftp starts; until then its paths point at a name
        # that can't exist, so nothing outside the destination is ever
        # measured, moved or cleaned up on its behalf.
        return self.local_name if self.has_safe_local_name else f".invalid-name-{self.id}"

    @property
    def work_dir(self) -> Path:
        """Where lftp writes: the staging area, or straight to the target."""
        if self.use_staging and self.staging_root:
            return Path(self.staging_root) / self.id
        return Path(self.destination)

    @property
    def staged_payload(self) -> Path:
        return self.work_dir / self._payload_name

    @property
    def final_payload(self) -> Path:
        return Path(self.destination) / self._payload_name

    @property
    def resume_dir(self) -> Path:
        """App-owned folder for copies of this job's lftp resume state."""
        return RESUME_DIR / self.id

    @property
    def contents_path(self) -> Path:
        """A download's listing (lftp `find -l`), beside its log: what the
        Transfers list shows inside a folder (job_files), and what the item
        was on the server when its download started (JobManager._vet_partial)."""
        return LOG_DIR / f"{self.id}{CONTENTS_SUFFIX}"

    @property
    def percent(self) -> float | None:
        if self.phase is Phase.DONE:
            return 100.0
        if self.phase is Phase.MOVING:
            if self.move_total <= 0:
                return None
            return min(100.0, self.move_done / self.move_total * 100.0)
        if self.total_bytes <= 0:
            return None
        return min(100.0, self.done_bytes / self.total_bytes * 100.0)

    @property
    def destination_label(self) -> str:
        return self.destination

    @property
    def is_upload(self) -> bool:
        return self.direction == "upload"

    @property
    def server_key(self) -> tuple[str, str, str, str]:
        return server_key(self.protocol, self.host, self.port, self.user)

    def set_server(self, settings) -> None:
        """Belong to the server `settings` point at."""
        self.protocol, self.host = settings.protocol, settings.host
        self.port, self.user = settings.port, settings.user

    # ---- persistence -------------------------------------------------
    def to_dict(self) -> dict:
        # Built field by field: dataclasses.asdict deep-copies every job and
        # dominated the cost of saving a long queue.
        data = {k: getattr(self, k) for k in _PERSISTED}
        data["phase"] = str(self.phase)
        return data

    @classmethod
    def from_dict(cls, raw: dict) -> "Job":
        """A job from a saved queue entry.  Every field is checked: a value of
        the wrong type is dropped (the default is used), and ValueError is
        raised for an entry that can't be a job at all (no remote path or
        destination, an upload whose names aren't safe)."""
        if not isinstance(raw, dict):
            raise ValueError("a queue entry isn't an object")
        data: dict = {}
        for key in _STR_FIELDS:
            if isinstance(raw.get(key), str):
                data[key] = raw[key]
        for key in _COUNT_FIELDS:
            value = raw.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**63:
                data[key] = value
        for key in _BOOL_FIELDS:
            if isinstance(raw.get(key), bool):     # so overwrite is only ever saved True
                data[key] = raw[key]
        created = raw.get("created_at")
        if (isinstance(created, (int, float)) and not isinstance(created, bool)
                and 0 <= created < 253402300800):  # before year 10000
            data["created_at"] = float(created)
        if "remote_path" not in data or "destination" not in data or "is_dir" not in data:
            raise ValueError("a queue entry has no remote path, destination or kind")
        data.setdefault("name", posixpath.basename(data["remote_path"].rstrip("/"))
                        or data["remote_path"])
        for key in ("segments", "parallel"):
            if data.get(key, 1) < 1:
                data.pop(key)
        if data.get("port", 0) > 65535:
            data.pop("port")
        if data.get("protocol", "") not in ("", *PROTOCOLS):
            raise ValueError("a queue entry names a connection type this app doesn't know")
        try:
            phase = Phase(raw.get("phase", Phase.QUEUED))
        except (ValueError, TypeError):
            phase = Phase.QUEUED
        # Anything that was mid-flight when the app closed comes back paused.
        if not phase.is_terminal:
            phase = Phase.PAUSED
        data["phase"] = phase
        if data.get("direction") not in DIRECTIONS:
            data["direction"] = "download"      # older queues held downloads only
        # The id names a staging folder, a log and a backup folder.
        if not _ID.match(data.get("id", "")):
            data.pop("id", None)
        if data["direction"] == "upload":
            if not upload_names_ok(data.get("local_source", ""), data["remote_path"]):
                raise ValueError("an upload in the queue has a name that can't be used")
        else:
            data.pop("local_source", None)
            data.pop("overwrite", None)
        return cls(**data)


def _entry_id(raw) -> str:
    """The job id in a saved queue entry, "" when it has none."""
    found = raw.get("id") if isinstance(raw, dict) else None
    return found if isinstance(found, str) and _ID.match(found) else ""


def _job_id(job: Job) -> str:
    return job.id


def server_key(protocol, host, port, user) -> tuple[str, str, str, str]:
    """What makes two connections the same server: protocol, host (case and
    IPv6 brackets aside), port and user."""
    return (str(protocol or ""), str(host or "").strip("[]").lower(),
            str(port).strip() if port not in (None, "") else "", str(user or ""))


# ---- reading and writing without following links ------------------------
def _lstat(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except OSError:
        return None


def _is_regular(path: Path) -> bool:
    st = _lstat(path)
    return st is not None and stat.S_ISREG(st.st_mode)


def _is_real_dir(path: Path) -> bool:
    st = _lstat(path)
    return st is not None and stat.S_ISDIR(st.st_mode)


def _regular_files(root: Path):
    """Every regular file under the folder `root`.  Symbolic links are never
    followed: a link to a folder is not entered, a link to a file is not
    listed."""
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            yield Path(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue


def _read_regular(path: Path, limit: int = 64 * 1024) -> tuple[bytes, os.stat_result] | None:
    """Contents and stat of a regular file, refusing links; None otherwise."""
    try:
        fd = os.open(path, _NOFOLLOW_READ)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        return os.read(fd, limit), st
    except OSError:
        return None
    finally:
        os.close(fd)


def _open_parent_beneath(base: Path, parts: tuple[str, ...]) -> int:
    """A directory fd for base/parts[:-1], refusing a link at every step.
    Raises OSError (ELOOP/ENOTDIR for a link)."""
    dfd = os.open(base, _DIR_FLAGS)
    try:
        for part in parts[:-1]:
            nfd = os.open(part, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=dfd)
            os.close(dfd)
            dfd = nfd
    except BaseException:
        os.close(dfd)
        raise
    return dfd


# ---- the move phase ----------------------------------------------------------
# The destination may be a folder other users can write to (a shared folder,
# a drive mounted for everyone).  So below the destination folder itself
# (which the person chose, links in its path included) everything is reached
# through directory descriptors, opened without following a link at any
# level, and new files are created exclusively (O_EXCL): a link planted at
# any name on the way is refused, never written through.  Nothing that is
# already there is replaced: a file with the same name that isn't this
# download's own earlier copy is kept, and ours gets the first free
# "Name (2)" name (compared without regard to case on FAT, exFAT and NTFS).
MOVE_SYNC_CHUNKS = 8          # fdatasync every 64 MiB, so the last fsync is short


def _stat_at(dfd: int, name: str) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=dfd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _existing_name(dfd: int, name: str, casefold: bool) -> str | None:
    """The name of what is already at `name` in the folder (on a filesystem
    that ignores case, whatever differs only in case), as it is written
    there, or None."""
    if _stat_at(dfd, name) is not None:
        if casefold:
            # The drive found it, maybe under other capitals ("ep.mkv" for
            # "EP.mkv"): say which, so it isn't taken for this file's own.
            try:
                names = os.listdir(dfd)
            except OSError:
                return name
            if name not in names:
                low = name.casefold()
                return next((other for other in names if other.casefold() == low), name)
        return name
    if casefold:
        low = name.casefold()
        try:
            for other in os.listdir(dfd):
                if other.casefold() == low:
                    return other
        except OSError:
            pass
    return None


def _free_name_at(dfd: int, name: str, is_dir: bool, casefold: bool) -> str:
    return free_name(name, is_dir, lambda n: _existing_name(dfd, n, casefold) is not None)


def _is_our_copy(have: os.stat_result, mine: os.stat_result) -> bool:
    """A file already at the destination that is this file, moved there by
    an earlier attempt that stopped before deleting the staged copy: same
    size, same time (FAT keeps it to 2 s)."""
    return stat.S_ISREG(have.st_mode) and have.st_size == mine.st_size \
        and abs(have.st_mtime - mine.st_mtime) <= 2


_TEMP = ".ftptus-"            # how a file still being moved is named, then the job's id


def _create_exclusive(dfd: int, name: str) -> int:
    """A new file `name` (a _TEMP one) in the folder, created exclusively,
    never through a link.  A leftover regular file of that name (this job's
    move stopped part-way) is replaced; anything else there (a link) raises
    OSError."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        return os.open(name, flags, 0o666, dir_fd=dfd)
    except FileExistsError:
        st = _stat_at(dfd, name)
        if st is None or not stat.S_ISREG(st.st_mode):
            raise OSError(errno.EEXIST, "something that isn't a plain file is in the way",
                          name) from None
        os.unlink(name, dir_fd=dfd)
        return os.open(name, flags, 0o666, dir_fd=dfd)


def storable_name(name: str) -> str:
    """`name` as a drive formatted for Windows can store it: `name` itself
    when localfs.name_problem has nothing against it there, else with "_"
    for each character it refuses and without the dots and spaces it can't
    end with."""
    if not name_problem(name, fstype="exfat"):
        return name
    text = "".join("_" if name_problem(f"a{ch}a", fstype="exfat") else ch for ch in name)
    return text.rstrip(" .") or "_"


def _name_there(dfd: int, name: str) -> str:
    """The name `name` gets in the folder: storable_name's when the drive
    refuses `name` as it is.  Only a name a Windows drive wouldn't take is
    tried out, with a file made and removed again: many drives do take it."""
    other = storable_name(name)
    if other == name:
        return name
    try:
        os.close(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                         | os.O_CLOEXEC, 0o600, dir_fd=dfd))
    except FileExistsError:
        return name if name in os.listdir(dfd) else other
    except OSError as exc:
        if exc.errno in (errno.EINVAL, errno.EILSEQ, errno.ENOENT, errno.EIO):
            return other
        raise
    kept = name in os.listdir(dfd)              # FAT drops a dot at the end
    os.unlink(name, dir_fd=dfd)
    return name if kept else other


def _place(dfd: int, tmp: str, name: str, is_dir: bool, casefold: bool) -> str:
    """Give the finished temporary file its name without replacing anything
    that took the name meanwhile: a hard link fails if the name exists.
    Where the filesystem has no hard links (FAT, exFAT), checked just
    before a rename.  Returns the name used."""
    for _ in range(100):
        try:
            os.link(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
            os.unlink(tmp, dir_fd=dfd)
            return name
        except FileExistsError:
            name = _free_name_at(dfd, name, is_dir, casefold)
        except OSError as exc:
            if exc.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EMLINK,
                                 errno.EXDEV, errno.ENOSYS):
                raise
            if _existing_name(dfd, name, casefold) is not None:
                name = _free_name_at(dfd, name, is_dir, casefold)
            os.rename(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
            return name
    raise OSError(errno.EEXIST, "no free name", name)


def _copy_file(src: Path, dfd: int, dst_dir: Path, name: str, on_bytes, is_cancelled,
               casefold: bool = False, tag: str = "") -> tuple[bool, str]:
    """Copy one regular file into the folder `dfd` (at `dst_dir`) durably,
    then delete the source.  Returns (finished, the name it got).

    Written under a name of the app's own (_TEMP and `tag`, the job's id: never
    one a person's file has; created exclusively), fsync'd, given its name
    (_place) and the folder fsync'd, and only then is the staged copy
    removed: a crash or a pulled drive at any point leaves at least one
    complete copy.  The cancel flag is looked at between chunks and before
    every sync, so stopping waits for one chunk at most.
    """
    try:
        sfd = os.open(src, _NOFOLLOW_READ)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            log.warning("move: skipping link %r", str(src))
            return True, name
        raise
    with os.fdopen(sfd, "rb") as rf:
        st = os.fstat(rf.fileno())
        if not stat.S_ISREG(st.st_mode):
            log.warning("move: skipping %r, not a regular file", str(src))
            return True, name
        have_name = _existing_name(dfd, name, casefold)
        if have_name is not None:
            have = _stat_at(dfd, have_name)
            if have is not None and stat.S_ISLNK(have.st_mode):
                raise OSError(errno.ELOOP, "a link is in the way", str(dst_dir / have_name))
            # Only a file of exactly this name can be an earlier attempt's
            # copy of it: one that differs in capitals ("ep.mkv" beside
            # "EP.mkv" in the staged folder) is another file.
            if have is not None and have_name == name and _is_our_copy(have, st):
                src.unlink(missing_ok=True)
                on_bytes(st.st_size)
                return True, have_name
            name = _free_name_at(dfd, name, False, casefold)
        tmp = f"{_TEMP}{tag or uuid.uuid4().hex[:12]}.part"
        wfd = _create_exclusive(dfd, tmp)
        cancelled = False
        try:
            with os.fdopen(wfd, "wb") as wf:
                chunks = 0
                while True:
                    if is_cancelled():
                        cancelled = True
                        break
                    chunk = rf.read(MOVE_CHUNK)
                    if not chunk:
                        break
                    wf.write(chunk)
                    on_bytes(len(chunk))
                    chunks += 1
                    if chunks % MOVE_SYNC_CHUNKS == 0 and not is_cancelled():
                        wf.flush()
                        sync_data(wf.fileno())
                if not cancelled and is_cancelled():
                    cancelled = True                  # don't start the final sync
                if not cancelled:
                    wf.flush()
                    try:
                        os.utime(wf.fileno(), ns=(st.st_atime_ns, st.st_mtime_ns))
                    except OSError:
                        pass  # FAT/NTFS may refuse; the data is what matters
                    sync_file(wf.fileno())
        except BaseException:
            _unlink_at(dfd, tmp)
            raise
    if cancelled:
        _unlink_at(dfd, tmp)
        return False, name
    try:
        name = _place(dfd, tmp, name, False, casefold)
    except BaseException:
        _unlink_at(dfd, tmp)
        raise
    fsync_dir(dst_dir)
    src.unlink(missing_ok=True)
    return True, name


def _unlink_at(dfd: int, name: str) -> None:
    try:
        os.unlink(name, dir_fd=dfd)
    except OSError:
        pass


def _move_into(src: Path, dfd: int, dst_dir: Path, name: str, on_bytes, is_cancelled,
               casefold: bool, renamed: list[tuple[str, str]] | None = None,
               tag: str = "") -> tuple[bool, str]:
    """Move `src` into the folder `dfd` (at `dst_dir`) as `name`, below which
    nothing is followed through a link.  Returns (finished, the name used):
    a folder is merged into a real folder of exactly the same name; a file
    that finds another file in its place keeps both; a name the drive can't
    store is changed (_name_there).  Items inside that got
    another name are added to `renamed` as (old path, new path), relative to
    the moved folder."""
    if is_cancelled():
        return False, name
    st = _lstat(src)
    if st is None:
        return True, name
    if stat.S_ISLNK(st.st_mode):
        log.warning("move: skipping link %r", str(src))
        src.unlink(missing_ok=True)
        return True, name
    if stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode):
        name = _name_there(dfd, name)
    if stat.S_ISDIR(st.st_mode):
        have_name = _existing_name(dfd, name, casefold)
        if have_name is not None:
            have = _stat_at(dfd, have_name)
            if have is not None and stat.S_ISLNK(have.st_mode):
                raise OSError(errno.ELOOP, "a link is in the way", str(dst_dir / have_name))
            if have is not None and stat.S_ISDIR(have.st_mode) and have_name == name:
                name = have_name                       # carry on in it (a retry, a merge)
            else:
                name = _free_name_at(dfd, name, True, casefold)
                os.mkdir(name, 0o777, dir_fd=dfd)
        else:
            os.mkdir(name, 0o777, dir_fd=dfd)
        cfd = os.open(name, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=dfd)
        try:
            with os.scandir(src) as it:
                children = sorted(it, key=lambda e: e.name)
            for child in children:
                if child.is_symlink():
                    log.warning("move: skipping link %r", child.path)
                    Path(child.path).unlink(missing_ok=True)
                    continue
                inner: list[tuple[str, str]] = []
                done, got = _move_into(Path(child.path), cfd, dst_dir / name, child.name,
                                       on_bytes, is_cancelled, casefold, inner, tag)
                if renamed is not None:
                    if got != child.name:
                        renamed.append((child.name, got))
                    renamed.extend((posixpath.join(got, old), posixpath.join(got, new))
                                   for old, new in inner)
                if not done:
                    return False, name
        finally:
            os.close(cfd)
        try:
            src.rmdir()
        except OSError:
            pass  # leftovers (e.g. a cancelled child) stay for a retry
        return True, name
    if not stat.S_ISREG(st.st_mode):
        log.warning("move: skipping %r, not a regular file", str(src))
        return True, name
    return _copy_file(src, dfd, dst_dir, name, on_bytes, is_cancelled, casefold, tag)


def _casefolding(path: Path) -> bool:
    """Whether the filesystem at `path` treats "A.txt" and "a.txt" as the
    same name (FAT, exFAT, NTFS: the staging filesystems)."""
    try:
        return fstype(path).lower() in STAGING_FSTYPES | {"fuse.kio-fuse"}
    except OSError:
        return False


def move_payload(src: Path, dst: Path, on_bytes, is_cancelled,
                 casefold: bool | None = None,
                 renamed: list[tuple[str, str]] | None = None,
                 tag: str = "") -> tuple[bool, str]:
    """Move src to dst (dst's folder must exist), reporting progress as it
    goes.  Returns (finished, the name the payload got in dst's folder).

    `finished` is True when everything was moved, False when it stopped
    part-way because the job was cancelled.  The caller must use it rather
    than its own cancel flag: a same-filesystem move is a single atomic
    rename, so a cancel that arrives after it has gone through has not
    prevented anything, and reporting it as cancelled would strand a payload
    that is in fact complete at the destination.

    Symbolic links in the staged copy are never followed or copied: each is
    logged and removed from staging.
    """
    # Checked before the fast path below, so a cancel that lands before the
    # rename leaves the staging copy where a retry can pick it up.
    if is_cancelled():
        return False, dst.name
    st = _lstat(src)
    if st is None:
        return True, dst.name
    if stat.S_ISLNK(st.st_mode):
        log.warning("move: skipping link %r", str(src))
        src.unlink(missing_ok=True)
        return True, dst.name
    if casefold is None:
        casefold = _casefolding(dst.parent)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dfd = os.open(dst.parent, _DIR_FLAGS)              # the destination folder itself
    try:
        name = dst.name
        if same_filesystem(src.parent, dst.parent) \
                and _existing_name(dfd, name, casefold) is None:
            try:
                if stat.S_ISDIR(st.st_mode):
                    _drop_links(src)
                    size = _tree_size(src)
                    # Fails rather than replace a folder that isn't empty.
                    os.rename(src, name, dst_dir_fd=dfd)
                else:
                    size = st.st_size
                    name = _place_file_by_link(src, dfd, name, casefold)
            except OSError as exc:
                # One drive, but mounted twice (a bind mount) or put together
                # from several: it has to be copied after all.
                if exc.errno != errno.EXDEV:
                    raise
            else:
                on_bytes(size)
                return True, name
        return _move_into(src, dfd, dst.parent, name, on_bytes, is_cancelled, casefold, renamed,
                          tag)
    finally:
        os.close(dfd)


def _place_file_by_link(src: Path, dfd: int, name: str, casefold: bool) -> str:
    """The one-filesystem move of a file: a hard link (which can't replace
    anything), then the staged name removed."""
    for _ in range(100):
        try:
            os.link(src, name, dst_dir_fd=dfd, follow_symlinks=False)
            src.unlink()
            return name
        except FileExistsError:
            name = _free_name_at(dfd, name, False, casefold)
        except OSError as exc:
            if exc.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EMLINK):
                raise
            os.rename(src, name, dst_dir_fd=dfd)
            return name
    raise OSError(errno.EEXIST, "no free name", name)


def _refused_there(old: str, new: str) -> bool:
    """Was `old` renamed to `new` in a move because the drive can't store
    its name (_name_there), rather than for a name beside it?"""
    old, new = posixpath.basename(old), posixpath.basename(new)
    return storable_name(old) != old and storable_name(new) == new


def moved_names_note(renamed: list[tuple[str, str]]) -> str:
    """What Transfers says about items a move saved under new names: because
    the drive can't store theirs ("02: The Return.mkv" on exFAT), or because
    it ignores case (a folder holding "ep.mkv" and "EP.mkv")."""
    def shown(path: str) -> str:
        return "\u201c" + shown_name("/".join(safe_visible_name(p) for p in path.split("/"))) \
            + "\u201d"
    refused = [pair for pair in renamed if _refused_there(*pair)]
    if refused:
        renamed = [pair for pair in renamed if pair not in refused]
        listed = ", ".join(f"{shown(old)} \u2192 {shown(new)}" for old, new in refused[:3])
        more = f" and {len(refused) - 3} more" if len(refused) > 3 else ""
        note = (f"{len(refused)} item{'s' if len(refused) > 1 else ''} inside "
                f"{'were' if len(refused) > 1 else 'was'} saved under "
                f"{'new names' if len(refused) > 1 else 'a new name'}, because this drive "
                f"can't store some of the characters: {listed}{more}.")
        return _with_note(note, moved_names_note(renamed)) if renamed else note
    if len(renamed) == 1:
        old, new = renamed[0]
        return (f"Saved as {shown(new)}: this drive doesn't tell capitals apart, and "
                f"{shown(old)} would have taken the place of a name beside it.")
    listed = ", ".join(f"{shown(old)} \u2192 {shown(new)}" for old, new in renamed[:3])
    more = f" and {len(renamed) - 3} more" if len(renamed) > 3 else ""
    return (f"{len(renamed)} items inside were saved under new names, because this drive "
            f"doesn't tell capitals apart: {listed}{more}.")


def _move_tree(src: Path, dst: Path, on_bytes, is_cancelled) -> bool:
    """move_payload, for callers that only need to know whether it finished."""
    return move_payload(src, dst, on_bytes, is_cancelled)[0]


def _drop_links(root: Path) -> None:
    """Remove (and log) every symbolic link inside a staged folder."""
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.is_symlink():
                        log.warning("move: skipping link %r", entry.path)
                        try:
                            os.unlink(entry.path)
                        except OSError:
                            pass
                    elif entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
        except OSError:
            continue


def _tree_size(path: Path) -> int:
    """Bytes in the regular files at or under `path`; links not followed."""
    st = _lstat(path)
    if st is None or stat.S_ISLNK(st.st_mode):
        return 0
    if stat.S_ISREG(st.st_mode):
        return st.st_size
    if not stat.S_ISDIR(st.st_mode):
        return 0
    total = 0
    for f in _regular_files(path):
        fst = _lstat(f)
        if fst is not None:
            total += fst.st_size
    return total


# ---- network filesystems ------------------------------------------------------------
# Measuring a download walks it; on these every stat is a round trip, so it
# is done every few seconds instead of every second.
NETWORK_FSTYPES = frozenset({
    "nfs", "nfs4", "cifs", "smb3", "smbfs", "9p", "afs", "ceph", "glusterfs", "lustre", "ncpfs",
    "fuse.sshfs", "sshfs", "fuse.rclone", "fuse.s3fs", "fuse.davfs2", "davfs", "fuse.glusterfs",
    "fuse.kio-fuse",
})


CONTENTS_SUFFIX = ".contents"
# The most files a folder's row lists (and the most of its listing read):
# more than anyone scrolls through, and the list stays quick.
MAX_FILE_ROWS = 20_000
_CONTENTS_MAX_BYTES = 16 << 20


def job_files(job: Job) -> list[tuple[str, int]]:
    """The files of a folder download, as (path inside the folder, size or
    -1), from its listing (Job.contents_path): read again only when that
    file changed (lftp writes it as it lists), and only up to its last whole
    line.  [] for a file or an upload, and until the folder has been listed.
    Never follows a link, and reads at most MAX_FILE_ROWS of them."""
    if not job.is_dir or job.is_upload:
        return []
    path = job.contents_path
    try:
        st = os.lstat(path)
    except OSError:
        return job.files or []
    if not stat.S_ISREG(st.st_mode):
        return []
    seen = (st.st_size, st.st_mtime_ns)
    if job.files is not None and job.files_seen == seen:
        return job.files
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as fh:
            data = fh.read(_CONTENTS_MAX_BYTES)
    except OSError:
        return job.files or []
    data = data[:data.rfind(b"\n") + 1]
    lines = data.decode("utf-8", "surrogateescape").splitlines()
    job.files = lftp.parse_contents(lines, job.remote_path, MAX_FILE_ROWS)
    job.files_seen = seen
    return job.files


def network_filesystem(path: str | os.PathLike) -> bool:
    try:
        return fstype(path).lower() in NETWORK_FSTYPES
    except OSError:
        return False


# ---- folders other users can change ----------------------------------------------
def _private_group(gid: int) -> bool:
    """True for this user's own group (user private groups: same name as
    the user, no other members), whose write bit lets nobody else in."""
    try:
        import grp
        import pwd
        group = grp.getgrgid(gid)
        return gid == os.getgid() and not group.gr_mem \
            and group.gr_name == pwd.getpwuid(os.getuid()).pw_name
    except (ImportError, KeyError, OSError):
        return False


def shared_folder(path: str | os.PathLike) -> bool:
    """Whether someone else could plant files or links in `path` (the
    nearest folder of it that exists): it belongs to another user, or others
    may write in it (a shared folder, an NTFS/exFAT drive mounted with
    umask=000, /tmp)."""
    p = Path(path)
    while True:
        try:
            st = os.stat(p)
            break
        except FileNotFoundError:
            if p.parent == p:
                return False
            p = p.parent
        except OSError:
            return False
    if st.st_uid != os.getuid() or st.st_mode & 0o002:
        return True
    return bool(st.st_mode & 0o020) and not _private_group(st.st_gid)


# ---- names inside a downloaded folder ---------------------------------------------
def safe_visible_name(name: str) -> str:
    """`name` with control characters and direction overrides as "_" and
    bytes that aren't UTF-8 as U+FFFD: shown as it is, safe to use."""
    text = name.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    text = "".join("_" if has_control_chars(ch) or has_direction_override(ch) else ch
                   for ch in text)
    return text if text not in ("", ".", "..") else f"_{text}"


def make_names_safe(root: Path, key: Callable[[str], str] | None = None) -> list[tuple[str, str]]:
    """Rename every entry under the folder `root` whose name fails
    validation.is_safe_remote_name (whoever put it on the server chose it:
    a line break, "invoice\\u202egpj.exe", a terminal escape, bytes that
    aren't UTF-8) to safe_visible_name, made unique among its neighbours as
    the drive compares names (`key`: name_folding's, None for exactly), so a
    rename never lands on a name that is already there.  Walked through
    directory descriptors without following a link at any level; a link is
    renamed, never followed.  Returns (old, new) pairs relative to `root`,
    the old names shown safely."""
    renamed: list[tuple[str, str]] = []
    if not _is_real_dir(root):
        return renamed
    same = key or (lambda name: name)
    for dirpath, dirnames, filenames, dirfd in os.fwalk(root, follow_symlinks=False):
        try:
            taken = {same(name) for name in os.listdir(dirfd)}
        except OSError:
            continue
        rel = os.path.relpath(dirpath, root)
        for listing, is_dir in ((dirnames, True), (filenames, False)):
            for index, name in enumerate(list(listing)):
                if is_safe_remote_name(name):
                    continue
                new = free_name(safe_visible_name(name), is_dir,
                                lambda candidate: same(candidate) in taken)
                try:
                    os.rename(name, new, src_dir_fd=dirfd, dst_dir_fd=dirfd)
                except OSError as exc:
                    log.warning("could not rename %r in %r: %s", name, dirpath, exc)
                    if is_dir:
                        listing.remove(name)        # don't go into it
                    continue
                taken.discard(same(name))
                taken.add(same(new))
                listing[index] = new                 # fwalk goes into the new name
                log.warning("renamed %r to %r inside a download: the server's name wasn't safe",
                            os.path.join(rel, name), os.path.join(rel, new))
                renamed.append((shown_name(os.path.normpath(os.path.join(rel, name))),
                                os.path.normpath(os.path.join(rel, new))))
    return renamed


# lftp's words when this computer's drive refuses a name (APFS takes only
# UTF-8 names; the server may have any bytes).  mirror carries on with the
# rest of the folder and exits 1 at the end.
_UNSAVEABLE = ": Illegal byte sequence"
_LFTP_ERROR = re.compile(r"^(?:mirror|pget|get1?): ")


def unsaveable_names(output: list[str], target: str) -> list[str]:
    """The names, relative to the folder `target`, that a folder download
    left out because this computer's drive can't store them; [] unless that
    is the only thing lftp complained about in `output` (its lines, decoded
    with surrogateescape)."""
    prefix = target.rstrip("/") + "/"
    names: list[str] = []
    for line in output:
        line = line.rstrip("\r\n")
        if not _LFTP_ERROR.match(line):
            continue
        at = line.find(prefix)
        if not line.endswith(_UNSAVEABLE) or at < 0:
            return []
        rel = line[at + len(prefix):-len(_UNSAVEABLE)]
        if not rel:
            return []
        names.append(rel)
    return names


def unsaveable_note(names: list[str]) -> str:
    """What Transfers says about files left out by unsaveable_names."""
    shown = ", ".join(
        f"\u201c{shown_name('/'.join(safe_visible_name(part) for part in name.split('/')))}\u201d"
        for name in names[:3])
    more = f" and {len(names) - 3} more" if len(names) > 3 else ""
    if len(names) == 1:
        return (f"1 file wasn't saved, because this drive can't store its name: {shown}. "
                "Rename it on the server, then download it again.")
    return (f"{len(names)} files weren't saved, because this drive can't store their names: "
            f"{shown}{more}. Rename them on the server, then download them again.")


def _with_note(note: str, more: str) -> str:
    """`note` with `more` added (once: a note already there isn't repeated)."""
    if not more or more in note:
        return note
    return f"{note} {more}" if note else more


# ---- names the drive can't tell apart ------------------------------------------------
# A folder download to a drive that ignores case or Unicode normalisation
# (macOS's by default) is listed first, and names inside that the drive would
# take for one beside them are saved under free names (naming.find_clashes,
# lftp.clash_plan).  Elsewhere (ext4, btrfs: Linux as it always was) nothing
# changes: no listing, the same script.
_PROBE = ".ftptus-names-"
CLASH_UNSAFE = ("Some names inside this folder are the same name on this drive, and they "
                "can't be changed safely. Rename them on the server, then try again.")


def name_folding(folder: Path) -> Callable[[str], str] | None:
    """How the drive at the folder `folder` compares names: None when name
    for name, as they are written (ext4, btrfs); else naming.fold_key for
    what it ignores (case, Unicode normalisation: APFS ignores both).

    Measured with a probe file created there (then removed): whether the
    same name in other capitals, and written in decomposed form, find it.
    When no probe can be made, a Mac drive is taken to ignore both (the
    listing that follows costs little) and any other to ignore neither."""
    base = f"{_PROBE}{uuid.uuid4().hex[:12]}-"
    made = folder / f"{base}A\u00e9"    # the accent precomposed (NFC)
    try:
        fd = os.open(made, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600)
    except OSError as exc:
        log.info("could not test how %s compares names: %s", folder, exc)
        return fold_key if sys.platform == "darwin" else None
    try:
        mine = os.fstat(fd)

        def finds(name: str) -> bool:
            st = _lstat(folder / name)
            return st is not None and (st.st_dev, st.st_ino) == (mine.st_dev, mine.st_ino)

        case = finds(f"{base}a\u00e9")
        normalisation = finds(f"{base}Ae\u0301")
    finally:
        os.close(fd)
        try:
            os.unlink(made)
        except OSError as exc:
            log.warning("could not remove the probe file %s: %s", made, exc)
    if not (case or normalisation):
        return None
    return lambda name: fold_key(name, case=case, normalisation=normalisation)


def _shown_path(parts: Sequence[str]) -> str:
    return shown_name("/".join(safe_visible_name(part) for part in parts))


def _how_alike(name: str, kept: str) -> str:
    """'looks the same as "kept"' (the same letters, written differently)
    or 'differs from "kept" only in capitals'."""
    if unicodedata.normalize("NFC", name) == unicodedata.normalize("NFC", kept):
        return f"looks the same as \u201c{_shown_path([kept])}\u201d"
    return f"differs from \u201c{_shown_path([kept])}\u201d only in capitals"


def clash_note(clashes: Sequence[Clash]) -> str:
    """What Transfers says about the names saved under new ones (the
    fetched part of lftp.clash_plan); '' for none."""
    if not clashes:
        return ""
    if len(clashes) == 1:
        clash = clashes[0]
        return (f"Saved as \u201c{_shown_path(clash.local)}\u201d: its name "
                f"{_how_alike(clash.remote[-1], clash.kept)}, and this drive treats them "
                "as the same.")
    kinds = {_how_alike(c.remote[-1], c.kept).startswith("looks") for c in clashes}
    how = ("look the same or differ only in capitals" if len(kinds) > 1
           else "look the same" if True in kinds else "differ only in capitals")
    shown = ", ".join(f"\u201c{_shown_path(c.local)}\u201d" for c in clashes[:3])
    more = f" and {len(clashes) - 3} more" if len(clashes) > 3 else ""
    return (f"{len(clashes)} items inside were saved under new names, because this drive "
            f"treats them as the same as names beside them that {how}: {shown}{more}.")


def left_out_note(clashes: Sequence[Clash]) -> str:
    """What Transfers says about the names left out (lftp.clash_plan's
    left_out); '' for none."""
    if not clashes:
        return ""
    if len(clashes) == 1:
        clash = clashes[0]
        return (f"\u201c{_shown_path(clash.remote)}\u201d wasn't saved: its name "
                f"{_how_alike(clash.remote[-1], clash.kept)}, this drive treats them as the "
                "same, and it can't be renamed safely. Rename it on the server, then "
                "download it again.")
    shown = ", ".join(f"\u201c{_shown_path(c.remote)}\u201d" for c in clashes[:3])
    more = f" and {len(clashes) - 3} more" if len(clashes) > 3 else ""
    return (f"{len(clashes)} items weren't saved, because this drive treats their names as "
            f"the same as names beside them, and they can't be renamed safely: {shown}{more}. "
            "Rename them on the server, then download them again.")


def left_out_exactly(plan: lftp.ClashPlan, entries) -> bool:
    """Whether each pattern that leaves a name out (lftp.exclude_pattern:
    its unsafe characters matched loosely) matches nothing else in the
    listing `entries` (lftp.parse_listing), so nothing else goes missing.
    Python's re reads these patterns as POSIX ERE does.  (Another name
    that is left out or fetched on its own anyway doesn't count.)"""
    planned = {clash.remote for clash in (*plan.fetched, *plan.left_out)}
    for clash in plan.left_out:
        owner = plan.owner(clash)
        pattern = re.compile(lftp.exclude_pattern(clash.remote[len(owner):], clash.is_dir)[1:-1])
        for parts, is_dir in entries:
            if parts in planned or parts[:len(owner)] != owner:
                continue
            if pattern.fullmatch("/".join(parts[len(owner):]) + ("/" if is_dir else "")):
                return False
    return True


# ---- saving the queue ------------------------------------------------------------
class _QueueWriter:
    """Writes the queue file on a thread of its own, so the GUI thread never
    waits for a disk (fsync on a slow or busy disk can take seconds).

    submit() hands over a new state: the newest one wins, and each write is
    numbered, so an older state never lands after a newer one.  write_now()
    writes on the calling thread (shutdown, explicit saves) and supersedes
    anything still waiting."""

    def __init__(self) -> None:
        import threading
        self._lock = threading.Condition()
        self._io = threading.Lock()
        self._pending: tuple[int, str] | None = None
        self._seq = 0
        self._written = 0
        self._thread: threading.Thread | None = None
        self._threading = threading

    def submit(self, text: str) -> None:
        with self._lock:
            self._seq += 1
            self._pending = (self._seq, text)
            if self._thread is None or not self._thread.is_alive():
                self._thread = self._threading.Thread(target=self._run, name="queue-writer",
                                                      daemon=True)
                self._thread.start()
            self._lock.notify()

    def write_now(self, text: str) -> None:
        with self._lock:
            self._seq += 1
            seq = self._seq
            self._pending = None
        self._write(seq, text, log_errors=True)

    def flush(self, timeout: float | None = None) -> None:
        """Wait until nothing submitted is left unwritten."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            with self._lock:
                if self._pending is None:
                    break
            if deadline is not None and time.monotonic() > deadline:
                return
            time.sleep(0.005)
        with self._io:                       # the write in progress, if any
            pass

    def _run(self) -> None:
        while True:
            with self._lock:
                while self._pending is None:
                    if not self._lock.wait(timeout=30):
                        if self._pending is None:
                            self._thread = None
                            return
                seq, text = self._pending
                self._pending = None
            self._write(seq, text, log_errors=True)

    def _write(self, seq: int, text: str, *, log_errors: bool) -> None:
        with self._io:
            if seq <= self._written:
                return                       # a newer state is already on disk
            try:
                ensure_dirs()
                QUEUE_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                write_private_file(QUEUE_FILE, text)
                self._written = seq
            except OSError as exc:
                if log_errors:
                    log.warning("could not save queue: %s", exc)


# ---- what an upload sends ----------------------------------------------------------
def upload_names_ok(local_source: str, remote_path: str) -> bool:
    """True when an upload's two ends can be used: an absolute local path
    whose last part is a safe name (validation.is_safe_remote_name: no
    control characters, direction overrides, "." or ".."), with no control
    character or direction override anywhere in it, and an absolute remote
    path made of safe names, other than "/"."""
    if not isinstance(local_source, str) or not isinstance(remote_path, str):
        return False
    if not os.path.isabs(local_source) or has_control_chars(local_source) \
            or has_direction_override(local_source) \
            or any(part in (".", "..") for part in local_source.split("/")):
        return False
    local = os.path.normpath(local_source)
    if local == "/" or not is_safe_remote_name(os.path.basename(local)):
        return False
    remote = remote_path.rstrip("/")
    return bool(remote) and is_safe_remote_path(remote) \
        and is_safe_remote_name(posixpath.basename(remote))


def shown_name(name: str, limit: int = 120) -> str:
    """A name made safe to put in a message: control characters and direction
    overrides become U+FFFD, undecodable bytes too, and a long name is cut."""
    text = "".join("�" if has_control_chars(ch) or has_direction_override(ch) else ch
                   for ch in name)
    text = text.encode("utf-8", "replace").decode("utf-8")
    return text if len(text) <= limit else text[:limit - 1] + "…"


@dataclass
class UploadSource:
    """What measure_upload found."""
    total: int = 0           # bytes in the plain files that will be sent
    files: int = 0
    problem: str = ""        # why it can't be uploaded ('' = fine): a job error
    state: str = ""          # stands for it as it is now (_source_state)
    missing: bool = False    # the item isn't there at all


def _source_state(items: Iterable[tuple[str, os.stat_result]]) -> str:
    """Hex digits that stand for the files to upload as they are now (their
    paths, sizes and times): another when one of them has changed."""
    digest = hashlib.sha256()
    for rel, st in sorted(items, key=lambda item: item[0]):
        digest.update(f"{rel}\0{st.st_size}\0{st.st_mtime_ns}\0".encode("utf-8", "surrogateescape"))
    return digest.hexdigest()[:32]


def measure_upload(path: str, is_dir: bool) -> UploadSource:
    """Size what an upload of `path` will send, and check it can be sent.

    A file: its size.  A folder: every plain file in it, walked without
    following a link (a link to a folder is not entered, a link to a file is
    not counted: lftp's `mirror --no-symlinks` skips both).  Every name inside
    the folder that would reach the server (everything but links) must be
    safe, or the whole folder is refused with UPLOAD_UNSAFE_INSIDE and the
    first such name (shown safely): a name with a line break could otherwise
    end an FTP command on the server.  The item itself must be a plain file
    or folder as `is_dir` says, and not a link.  Runs on a worker thread for
    a big folder (UploadSizer)."""
    st = _lstat(Path(path))
    if st is None:
        return UploadSource(problem=UPLOAD_MISSING, missing=True)
    if stat.S_ISLNK(st.st_mode):
        return UploadSource(problem=UPLOAD_LINK)
    if not is_dir:
        if not stat.S_ISREG(st.st_mode):
            return UploadSource(problem=UPLOAD_NOT_PLAIN)
        return UploadSource(total=st.st_size, files=1, state=_source_state([("", st)]))
    if not stat.S_ISDIR(st.st_mode):
        return UploadSource(problem=UPLOAD_NOT_PLAIN)
    result = UploadSource()
    seen: list[tuple[str, os.stat_result]] = []
    stack = [path]
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue            # skipped by mirror, never sent
                        if not is_safe_remote_name(entry.name):
                            rel = os.path.relpath(entry.path, path)
                            return UploadSource(problem=UPLOAD_UNSAFE_INSIDE + shown_name(rel))
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            est = entry.stat(follow_symlinks=False)
                            result.total += est.st_size
                            result.files += 1
                            seen.append((entry.path, est))
                    except OSError:
                        continue
        except OSError:
            continue                            # unreadable: lftp will say so
    result.state = _source_state(seen)
    return result


class UploadSizer(QThread):
    """Measures uploads (measure_upload) one after another on its own thread,
    so a folder of a hundred thousand files never holds up the window."""

    measured = Signal(str, object)       # (job_id, UploadSource)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._requests: queue.Queue = queue.Queue()

    def request(self, job_id: str, path: str, is_dir: bool) -> None:
        self._requests.put((job_id, path, is_dir))
        if not self.isRunning():
            self.start()

    def stop(self) -> None:
        if self.isRunning():
            self._requests.put(None)
            self.wait(10000)

    def run(self) -> None:  # noqa: D102 - QThread entry point
        while True:
            item = self._requests.get()
            if item is None:
                return
            job_id, path, is_dir = item
            try:
                found = measure_upload(path, is_dir)
            except Exception as exc:          # never let the thread die silently
                log.warning("measuring an upload failed: %s", exc)
                found = UploadSource()
            self.measured.emit(job_id, found)


# ---- protecting lftp's resume state ------------------------------------
# lftp keeps a segmented download's progress in "<file>.lftp-pget-status".
# Measured on a real server: in the first seconds of every resume, before it
# has reopened its connections, lftp overwrites that file with a placeholder
# ("size=-2" and one chunk).  Stopped in that window, the next resume can't
# use it and starts the file again.  (It never corrupts anything, it just
# throws progress away.)  So while a download runs we keep a copy of the last
# good state, and put it back if lftp is stopped while the placeholder is in
# place.  An older state is always safe: lftp just fetches a little again.
#
# The copies live in an app-owned folder (Job.resume_dir), mirroring each
# status file's path relative to the job's work folder; never next to the
# downloaded files, where a link planted by the server could redirect a
# write.  Nothing here follows a symbolic link.
_STATUS = ".lftp-pget-status"
_LEGACY_GOOD = _STATUS + ".good"         # where versions before 1.1 kept the copies
_GOOD_SIZE = re.compile(r"^size=(\d+)\s*$", re.M)
_ANY_SIZE = re.compile(r"^size=-?\d+\s*$", re.M)


def _status_text_is_good(text: str) -> bool:
    m = _GOOD_SIZE.search(text)
    if not m or int(m.group(1)) <= 0:
        return False               # lftp's "size unknown" placeholder
    size = int(m.group(1))
    pos = {int(k) for k in re.findall(r"^(\d+)\.pos=\d+\s*$", text, re.M)}
    limits = {int(k): int(v) for k, v in re.findall(r"^(\d+)\.limit=(\d+)\s*$", text, re.M)}
    # Complete: every chunk 0..n-1 has a position and a limit, and the last
    # chunk ends at the file size (so a half-written file can't pass).
    return bool(limits) and set(limits) == pos == set(range(len(limits))) \
        and limits[len(limits) - 1] == size


def _status_fits(text: str, data: os.stat_result) -> bool:
    """Whether a good status text can describe the data file `data` beside
    it: a regular file no longer than the download, and long enough to hold
    every part the status says was begun."""
    size = int(_GOOD_SIZE.search(text).group(1))
    limits = {int(k): int(v) for k, v in re.findall(r"^(\d+)\.limit=(\d+)\s*$", text, re.M)}
    written = max((int(pos) for k, pos in re.findall(r"^(\d+)\.pos=(\d+)\s*$", text, re.M)
                   if int(pos) > limits.get(int(k) - 1, 0)), default=0)
    return stat.S_ISREG(data.st_mode) and written <= data.st_size <= size


def _status_is_good(path: Path) -> bool:
    got = _read_regular(path)
    return got is not None and _status_text_is_good(got[0].decode("utf-8", "replace"))


def _status_files(payload: Path, suffix: str = _STATUS) -> list[Path]:
    """lftp status files belonging to `payload` (regular files only)."""
    if _is_real_dir(payload):
        return [p for p in _regular_files(payload) if p.name.endswith(suffix)]
    side = payload.with_name(payload.name + suffix)
    return [side] if _is_regular(side) else []


def _write_backup(backup: Path, data: bytes, st: os.stat_result) -> None:
    backup.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = backup.with_name(f".{backup.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.write(fd, data)
        os.utime(fd, ns=(st.st_atime_ns, st.st_mtime_ns))
    finally:
        os.close(fd)
    os.replace(tmp, backup)


def read_resume_state(status_files: list[str]) -> list[tuple[Path, bytes, os.stat_result]]:
    """The good ones among lftp's status files (progress.scan_payload's
    list), read: what protect_resume_state keeps a copy of.  Only reads the
    download's drive, so it can run on a background thread (a network
    share)."""
    out = []
    for name in status_files:
        status = Path(name)
        got = _read_regular(status)
        if got is None:
            continue
        data, st = got
        if _status_text_is_good(data.decode("utf-8", "replace")):
            out.append((status, data, st))
    return out


def save_resume_state(payload: Path, backup_dir: Path,
                      read: list[tuple[Path, bytes, os.stat_result]]) -> None:
    """Keep a copy of each status file read by read_resume_state in
    `backup_dir` (the app's own folder), unless the copy there is as new."""
    base = payload.parent
    for status, data, st in read:
        try:
            backup = backup_dir / status.relative_to(base)
        except ValueError:
            continue
        old = _lstat(backup)
        if old is not None and stat.S_ISREG(old.st_mode) and old.st_mtime_ns >= st.st_mtime_ns:
            continue
        try:
            _write_backup(backup, data, st)
        except OSError as exc:
            log.debug("could not back up resume state %r: %s", str(status), exc)


def protect_resume_state(payload: Path, backup_dir: Path,
                         status_files: list[str] | None = None) -> None:
    """Copy every good status file of `payload` into `backup_dir` (cheap: a
    few hundred bytes each).  `status_files`, from progress.scan_payload,
    saves walking the download a second time."""
    found = (_status_files(payload) if status_files is None
             else [Path(p) for p in status_files])
    save_resume_state(payload, backup_dir, read_resume_state([str(f) for f in found]))


class _Recovery(QObject):
    """Read saved downloads off the GUI thread. Only the manager mutates jobs."""

    measured = Signal(object, str, object)

    def __init__(self) -> None:
        super().__init__()
        self.stopped = threading.Event()

    def start(self, pending: dict[str, Job]) -> None:
        tasks = queue.SimpleQueue()
        for job in pending.values():
            tasks.put((job.id, job.staged_payload))

        def worker() -> None:
            while not self.stopped.is_set():
                try:
                    job_id, path = tasks.get_nowait()
                except queue.Empty:
                    return
                try:
                    done = scan_payload(path).done_bytes
                except Exception:  # a failed measurement must not strand a waiting job
                    log.warning("Could not measure saved transfer %s", job_id, exc_info=True)
                    done = 0
                if not self.stopped.is_set():
                    self.measured.emit(self, job_id, done)

        # A blocked share can occupy a worker indefinitely. Allow other drives
        # to progress without creating a thread per file or delaying quit.
        for _ in range(min(2, len(pending))):
            threading.Thread(target=worker, daemon=True, name="ftptus-restore").start()


class BackgroundScan:
    """One measurement of a download (progress.scan_payload, then its status
    files read) on a thread of its own, for a download to a network share:
    there a stat of a file lftp is writing can wait for the share, and the
    window must never wait with it.  Daemon thread: a share that stops
    answering can't hold up quitting.  `result` is (scan, read) once `done`,
    or None if it failed."""

    def __init__(self, target: Path, per_file: bool = False,
                 last: dict[str, int] | None = None) -> None:
        import threading
        self.target = target
        self.per_file = per_file
        self.last = last
        self.result = None
        self._done = threading.Event()
        threading.Thread(target=self._run, name="ftptus-scan", daemon=True).start()

    def _run(self) -> None:
        try:
            scan = scan_payload(self.target, self.per_file, self.last)
            self.result = (scan, read_resume_state(scan.status_files))
        except Exception:  # noqa: BLE001 - a measurement must never stop the app
            log.debug("measuring %s failed", self.target, exc_info=True)
        finally:
            self._done.set()

    @property
    def done(self) -> bool:
        return self._done.is_set()


def _restore_one(base: Path, rel: tuple[str, ...], data: bytes, st: os.stat_result) -> bool:
    """Write a saved status file back to base/rel unless a good one is there.

    Every folder on the way is opened without following links, and the file
    itself is opened with O_NOFOLLOW, so a link planted in the download can't
    redirect the write.  Only restored next to a data file that exists.
    """
    leaf = rel[-1]
    dfd = _open_parent_beneath(base, rel)
    try:
        data_name = leaf[: -len(_STATUS)]
        try:
            beside = os.stat(data_name, dir_fd=dfd, follow_symlinks=False)
            if not _status_fits(data.decode("utf-8", "replace"), beside):
                return False
        except FileNotFoundError:
            return False               # the download itself is gone
        try:
            cur = os.stat(leaf, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            cur = None
        if cur is not None:
            if not stat.S_ISREG(cur.st_mode):
                return False           # a link or something odd: leave it alone
            fd = os.open(leaf, _NOFOLLOW_READ, dir_fd=dfd)
            try:
                if _status_text_is_good(os.read(fd, 64 * 1024).decode("utf-8", "replace")):
                    return False
            finally:
                os.close(fd)
        fd = os.open(leaf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
                     | os.O_NONBLOCK | os.O_CLOEXEC, 0o666, dir_fd=dfd)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return False
            os.write(fd, data)
            try:
                os.utime(fd, ns=(st.st_atime_ns, st.st_mtime_ns))
            except OSError:
                pass
        finally:
            os.close(fd)
        return True
    finally:
        os.close(dfd)


def drop_stale_state(payload: Path, backup_dir: Path) -> None:
    """Before a download starts or carries on: remove each status file, and
    each of our copies, whose data file is gone or isn't the one it describes
    (_status_fits).  The person may have deleted a partial download to start
    again; lftp would take the old status for the new file and leave holes
    where the old one had data."""
    def stale(path: Path, data: Path) -> bool:
        st = _lstat(data)
        got = _read_regular(path)
        if st is None or got is None:
            return True
        text = got[0].decode("utf-8", "replace")
        return _status_text_is_good(text) and not _status_fits(text, st)

    def data_of(path: Path) -> Path:
        return path.with_name(path.name[:-len(_STATUS)])

    for path in _status_files(payload):
        if stale(path, data_of(path)) and _looks_like_status(path):
            _remove_partial(path)
    if _is_real_dir(backup_dir):
        for path in list(_regular_files(backup_dir)):
            if not path.name.endswith(_STATUS) \
                    or stale(path, data_of(payload.parent / path.relative_to(backup_dir))):
                _remove_partial(path)


def _remove_partial(path: Path) -> bool:
    try:
        path.unlink()
        return True
    except OSError as exc:
        log.warning("could not remove the unusable partial file %r: %s", str(path), exc)
        return False


def _tells_holes(folder: Path) -> bool:
    """Whether the drive at `folder` can say where a file has holes
    (SEEK_HOLE), found out with a file of the app's own that has one, before
    and after it is flushed.  Many network shares can't: a file there looks
    complete up to its length.  A Mac's drives can't either: they fill the
    smaller gaps with zeros (progress.FILLS_GAPS)."""
    if progress.FILLS_GAPS:
        return False
    path = folder / f"{_TEMP}holes-{uuid.uuid4().hex[:12]}"
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600)
    except OSError:
        return False
    try:
        os.pwrite(fd, b"x", 1 << 20)
        if os.lseek(fd, 0, os.SEEK_HOLE) != 0:
            return False
        os.fsync(fd)
        return os.lseek(fd, 0, os.SEEK_HOLE) == 0
    except (OSError, AttributeError):
        return False
    finally:
        os.close(fd)
        _remove_partial(path)


def _listed_at(when: str, mtime: float, within: float = 0) -> bool:
    """Is `mtime` the time `when` of a listing (parse_states, in UTC)?  To
    the minute, as many servers list no more than that, or to `within`
    seconds either way."""
    if len(when) < 16:
        return False
    try:
        listed = datetime.datetime.fromisoformat(when).replace(tzinfo=datetime.UTC).timestamp()
    except ValueError:
        return False
    return abs(mtime - listed) < within or -1 <= mtime - listed < 61


def _finished_time(when: str, mtime: float, added: float) -> bool:
    """Is `mtime` the server's time `when` for the file, which lftp gives it
    only once it is complete?  Until then it is when the file was last
    written to, so never before the download was `added`; a file put on the
    server a moment earlier could otherwise pass for finished.  Many servers
    list only the date of an older file, which lftp takes as noon."""
    if mtime >= added - 2:
        return False
    return _listed_at(when, mtime) or (
        when.endswith(" 12:00:00") and _listed_at(when, mtime, 36 * 3600))


def repair_resume_state(payload: Path, backup_dir: Path) -> int:
    """Put back a good status file wherever lftp left a placeholder (or none)
    next to a file it was downloading.  Returns how many were repaired."""
    if not _is_real_dir(backup_dir):
        return 0
    base = payload.parent
    repaired = 0
    for backup in _regular_files(backup_dir):
        if not backup.name.endswith(_STATUS):
            continue
        got = _read_regular(backup)
        if got is None or not _status_text_is_good(got[0].decode("utf-8", "replace")):
            continue
        rel = backup.relative_to(backup_dir).parts
        try:
            if _restore_one(base, rel, *got):
                repaired += 1
        except OSError as exc:
            log.warning("not restoring resume state %r: %s", str(base.joinpath(*rel)), exc)
    return repaired


def _has_data(payload: Path) -> bool:
    """Is anything of the download `payload` (a file or a folder) there?"""
    files = _regular_files(payload) if _is_real_dir(payload) else [payload]
    return any(st is not None and st.st_size > 0 for st in map(_lstat, files))


def _has_hole(path: Path, st: os.stat_result) -> bool:
    """Does the file have a hole (a part never written)?  Asked of the
    filesystem (SEEK_HOLE), so data a drive compresses is never taken for
    one; a drive that can't tell says there is none.  Only a file with fewer
    blocks on disk than its length can have one, so most are never opened."""
    if st.st_size <= 0 or st.st_blocks * 512 >= st.st_size:
        return False
    seek_hole = getattr(os, "SEEK_HOLE", None)
    if seek_hole is None:
        return False
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        return os.lseek(fd, 0, seek_hole) < st.st_size
    except OSError:
        return False
    finally:
        os.close(fd)


def discard_unresumable(payload: Path) -> list[Path]:
    """Remove the partial files of `payload` lftp can't carry on from: written
    in parts at once (pget), so with holes where parts were still to come,
    and no good status file beside them to say which.  lftp -c would take
    such a file as done up to its length and keep the holes (seen when a
    download was stopped in its first second, before lftp first saved its
    status).  They download again from the start instead.  Runs after
    repair_resume_state, which puts back a status file we kept a copy of.
    Returns what was removed.  Links are never followed or removed."""
    if _is_real_dir(payload):
        files = list(_regular_files(payload))
    elif _is_regular(payload):
        files = [payload]
    else:
        return []
    removed = []
    for path in files:
        if path.name.endswith((_STATUS, _LEGACY_GOOD)):
            continue
        st = _lstat(path)
        if st is None or not stat.S_ISREG(st.st_mode) or not _has_hole(path, st):
            continue
        if _status_is_good(path.with_name(path.name + _STATUS)):
            continue
        try:
            path.unlink()
            removed.append(path)
        except OSError as exc:
            log.warning("could not remove the unusable partial file %r: %s", str(path), exc)
    return removed


def _looks_like_status(path: Path) -> bool:
    got = _read_regular(path)
    return got is not None and bool(_ANY_SIZE.search(got[0].decode("utf-8", "replace")))


def drop_resume_state(payload: Path, backup_dir: Path) -> None:
    """After a finished download: remove our copies, any status file lftp
    left, and copies older versions kept next to the files.  Only regular
    files that look like lftp's are removed; links are left alone."""
    remove_resume_backups(backup_dir)
    for path in [*_status_files(payload, _LEGACY_GOOD), *_status_files(payload)]:
        if _looks_like_status(path):
            try:
                path.unlink()
            except OSError:
                pass


def remove_resume_backups(backup_dir: Path) -> None:
    """Delete a job's resume-state copies (an app-owned folder)."""
    if _is_real_dir(backup_dir):
        shutil.rmtree(backup_dir, ignore_errors=True)


def _target_running(st: os.stat_result) -> str:
    """Job.target while lftp writes to the file or folder `st`."""
    return f"run:{st.st_ino}"


def _target_stopped(st: os.stat_result) -> str:
    """Job.target once lftp has stopped: exactly what it left.  A file by
    its size and time (inode numbers are used again), a folder by itself."""
    return f"end:{st.st_ino if stat.S_ISDIR(st.st_mode) else st.st_size}:{st.st_mtime_ns}"


def _read_states(path: Path, remote_path: str) -> dict[str, tuple[int, str]]:
    """lftp.parse_states of a saved listing; {} when there is none."""
    try:
        fd = os.open(path, _NOFOLLOW_READ)
        with os.fdopen(fd, "rb") as fh:
            return lftp.parse_states((raw.decode("utf-8", "surrogateescape") for raw in fh),
                                     remote_path)
    except OSError:
        return {}


# ---- staging folders ------------------------------------------------------------
def _check_private_dir(path: Path, *, fix_mode: bool) -> str:
    """'' if `path` is a real folder (not a link) owned by this user that
    nobody else can write to; otherwise why not.  With fix_mode, a folder of
    ours that others could write to is made 0700 instead."""
    try:
        fd = os.open(path, _DIR_FLAGS | os.O_NOFOLLOW)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            return "it isn't a plain folder"
        return exc.strerror or str(exc)
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid():
            return "it belongs to another user"
        if st.st_mode & 0o022:
            if not fix_mode:
                return "other users can change it"
            os.fchmod(fd, 0o700)
        return ""
    except OSError as exc:
        return exc.strerror or str(exc)
    finally:
        os.close(fd)


def prepare_staging(root: Path, work_dir: Path) -> str:
    """Create the staging root and a job's folder in it, both 0700, and check
    both are ours alone.  '' when fine, else a plain message for the job."""
    if not root.is_absolute():
        return "The staging folder in Settings isn't a full path."
    try:
        if not os.path.lexists(root):
            root.parent.mkdir(parents=True, exist_ok=True)
            os.mkdir(root, 0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        return f"Cannot create the staging folder {root}: {exc.strerror or exc}"
    problem = _check_private_dir(root, fix_mode=False)
    if problem:
        return (f"The staging folder {root} can't be used safely ({problem}). "
                "Choose another staging folder in Settings.")
    try:
        os.mkdir(work_dir, 0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        return f"Cannot create {work_dir}: {exc.strerror or exc}"
    problem = _check_private_dir(work_dir, fix_mode=True)
    if problem:
        return f"The staging folder {work_dir} can't be used safely ({problem})."
    return ""


_JOB_FOLDER = re.compile(r"^[0-9a-f]{12}$")     # how a job's staging folder is named


def _own_private_dir(path: Path) -> bool:
    """A real folder (not a link) of this user's that nobody else can use:
    what prepare_staging makes for a job."""
    st = _lstat(path)
    return st is not None and stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() \
        and stat.S_IMODE(st.st_mode) == 0o700


def remove_job_staging(staging_root: str, job_id: str) -> bool:
    """Delete a job's folder in the staging area (a download taken off the
    list leaves its partial data there otherwise), but only if it really is
    one: `staging_root`/`job_id`, a job id's shape, a private folder of this
    user's in a staging root of this user's.  Nothing is followed through a
    link (shutil.rmtree works through directory descriptors).  True if it was
    deleted."""
    if not staging_root or not _ID.match(job_id or ""):
        return False
    root = Path(staging_root)
    folder = root / job_id
    root_st = _lstat(root)
    if not root.is_absolute() or root_st is None or not stat.S_ISDIR(root_st.st_mode) \
            or root_st.st_uid != os.getuid() or not _own_private_dir(folder):
        return False
    shutil.rmtree(folder, ignore_errors=True)
    return not os.path.lexists(folder)


def prune_staging(staging_root: Path, keep: set[str]) -> None:
    """Delete the staging folders of jobs no longer listed (left by a crash,
    or by versions that didn't clean up).  Only folders named like a job,
    private to this user (0700, as prepare_staging makes them)."""
    try:
        with os.scandir(staging_root) as entries:
            stale = [e.name for e in entries
                     if _JOB_FOLDER.match(e.name) and e.name not in keep
                     and e.is_dir(follow_symlinks=False)]
    except OSError:
        return
    for name in stale:
        if remove_job_staging(str(staging_root), name):
            log.info("removed the staging folder of a job no longer listed: %s", name)


class MoveWorker(QThread):
    """Staging -> destination, as its own job phase."""

    # `object`, not int: Qt's int is 32-bit and wraps after 2 GiB moved.
    progressed = Signal(str, object)     # (job_id, bytes moved so far)
    finished_ok = Signal(str)            # job_id
    finished_error = Signal(str, str)    # (job_id, message)

    def __init__(self, job: Job, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.job_id = job.id
        self._src = job.staged_payload
        self._dst = job.final_payload
        self._moved = 0
        self._cancelled = False
        self._casefold = _casefolding(self._dst.parent)
        self.final_name = self._dst.name      # the name it got (another, to keep both)
        self.renamed_inside: list[tuple[str, str]] = []   # (old, new) below the payload
        self.staging_root = job.staging_root if job.use_staging else ""

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:  # noqa: D102 - QThread entry point
        last_emit = 0.0
        emitted = -1

        def on_bytes(n: int) -> None:
            nonlocal last_emit, emitted
            self._moved += n
            now = time.monotonic()
            # Every 8 MiB chunk would be ~25 signals a second on a fast
            # drive, each one redrawing the card; a few a second is plenty.
            if now - last_emit >= MOVE_PROGRESS_S:
                last_emit, emitted = now, self._moved
                self.progressed.emit(self.job_id, self._moved)

        try:
            completed, self.final_name = move_payload(
                self._src, self._dst, on_bytes, lambda: self._cancelled, self._casefold,
                self.renamed_inside, self.job_id)
        except OSError as exc:
            self.finished_error.emit(self.job_id, f"Move failed: {exc}")
            return
        finally:
            if emitted != self._moved:          # always report where it got to
                self.progressed.emit(self.job_id, self._moved)
        if not completed:
            self.finished_error.emit(self.job_id, "Cancelled during move.")
            return
        # Clean up the now-empty per-job staging directory.
        try:
            self._src.parent.rmdir()
        except OSError:
            pass
        self.finished_ok.emit(self.job_id)


def _started_mark(job: Job) -> str | None:
    """lftp.started_mark of the job's log (its own file in LOG_DIR, never a
    path read from the queue)."""
    try:
        fd = os.open(LOG_DIR / f"{job.id}.log", _NOFOLLOW_READ)
        with os.fdopen(fd, "rb") as fh:
            return lftp.started_mark(fh)
    except OSError:
        return None


def _write_script(pipe, script: bytes) -> None:
    """Write a long script to lftp's stdin from a thread of its own, then
    close it: lftp reads on only as it gets through the commands before, so
    the write can take as long as the transfer does.  It ends with lftp."""
    def write() -> None:
        try:
            with pipe:
                pipe.write(script)
        except (OSError, ValueError):    # lftp stopped: the poll says how it ended
            pass

    threading.Thread(target=write, name="lftp-script", daemon=True).start()


def watch_exit(pid: int, notify: Callable[[], None]) -> None:
    """Call `notify` (from another thread) once child `pid` has ended,
    without reaping it: os.waitid with WNOWAIT only looks, so Popen.poll()
    still collects the exit status as before.  If the child is reaped first
    (Pause, Cancel), waitid fails and nothing is called; the regular poll
    covers anything this misses.  Where waitid or WNOWAIT is missing, it
    does nothing and the poll alone notices."""
    waitid = getattr(os, "waitid", None)
    flags = getattr(os, "WEXITED", None), getattr(os, "WNOWAIT", None)
    if waitid is None or None in flags:
        return

    def wait() -> None:
        while True:
            try:
                waitid(os.P_PID, pid, flags[0] | flags[1])
            except InterruptedError:
                continue
            except (OSError, TypeError, ValueError):   # already reaped (ECHILD), unsupported
                return
            break
        try:
            notify()
        except RuntimeError:         # the manager has gone meanwhile
            pass

    threading.Thread(target=wait, name=f"lftp-exit-{pid}", daemon=True).start()


def _sweep_legacy_scripts(folder: Path) -> None:
    """Older versions wrote each job's lftp script, password included, to a
    file here.  Delete any that were left behind."""
    try:
        with os.scandir(folder) as entries:
            leftovers = [Path(e.path) for e in entries
                         if e.name.endswith(".lftp") and not e.is_dir(follow_symlinks=False)]
    except OSError:
        return
    for path in leftovers:
        try:
            path.unlink()
            log.info("removed an old lftp script file")
        except OSError as exc:
            log.warning("could not remove old lftp script %s: %s", path, exc)
    try:
        folder.rmdir()
    except OSError:
        pass


class JobManager(QObject):
    """Owns the queue, starts lftp, polls progress, runs the move phase.

    Signals (the window's only view of the queue):
      jobs_reset()                  the whole list was replaced (load)
      job_added(job_id)             a job was appended (add, add_upload)
      job_changed(job_id)           anything about it changed, including
                                    progress (once a second while it runs)
      job_removed(job_id)
      job_finished(job_id, ok, message)   it reached Done (ok) or Failed
      order_changed()               the same jobs, in a new order (move,
                                    move_before): the list follows it
      schedule_changed()            the set time to start at was set, changed
                                    or cleared (start_at says which)
      schedule_reached(waiting)     the set time came: `waiting` transfers
                                    were waiting for it and start now

    The order of `jobs` is the queue: waiting transfers start from the top,
    downloads and uploads alike (the concurrency limit, the server rules and
    a set time to start at decide when, never which comes first).  New jobs
    join the end; move() and move_before() change the order, and nothing
    else does.  Moving a running job changes nothing for it now: its place
    only counts if it is paused and resumed later.

    Start at a set time (schedule_start): a one-off moment for what is
    waiting to begin, kept in Settings.scheduled_start.  Until then nothing
    new starts and each waiting job says when it will ("Starts at 23:00");
    running transfers carry on, paused ones stay paused, and anything added
    or resumed meanwhile waits too.  When the time comes the set time is
    cleared and the queue starts as usual (the concurrency limit and the
    server rules still apply).  What was waiting for it when the app closed
    waits again after a restart; a set time that passed while the app was
    closed starts it straight away.  `now` is the clock (replaceable in
    tests).

    A download goes QUEUED -> (SIZING, when the window asks) -> DOWNLOADING ->
    (MOVING, when staged) -> DONE.  An upload goes SIZING (measured on this
    computer by the manager itself) -> QUEUED -> DOWNLOADING (= TRANSFERRING)
    -> DONE, and every Resume or Try again measures it again first.  Either
    can stop at PAUSED, CANCELLED or FAILED.
    """

    jobs_reset = Signal()
    job_added = Signal(str)
    job_changed = Signal(str)
    job_removed = Signal(str)
    job_finished = Signal(str, bool, str)   # (job_id, ok, message)
    order_changed = Signal()
    schedule_changed = Signal()
    schedule_reached = Signal(int)          # how many transfers were waiting for it
    _lftp_exited = Signal()                 # from a watch_exit thread (queued)

    def __init__(self, settings: Settings, parent: QObject | None = None) -> None:
        super().__init__(parent)
        # A share opened again (kio-fuse): the transfers waiting for it go.
        kiofuse.opener().opened.connect(self._on_share_opened)
        self.settings = settings
        self.jobs: list[Job] = []
        # The wall clock the set time is compared with (seconds since the
        # epoch); tests put a fake one here.
        self.now = time.time
        self._password: str | None = None
        self._procs: dict[str, subprocess.Popen] = {}
        self._pipes: dict[str, RedactingPipe] = {}     # verbose jobs' output (logfilter)
        self._logs: dict[str, object] = {}
        self._meters: dict[str, RateMeter] = {}
        # A folder download's files being written: path -> its own RateMeter,
        # and when the folder was last measured (_file_speeds).
        self._file_meters: dict[str, dict[str, RateMeter]] = {}
        self._file_scan_at: dict[str, float] = {}
        self._movers: dict[str, MoveWorker] = {}
        self._pending_size: dict[str, list[str]] = {}
        self._next_scan: dict[str, float] = {}     # job id -> when to measure it again
        # Downloads to a network share are measured on a thread (BackgroundScan).
        self._scans: dict[str, BackgroundScan] = {}
        self._recovery: _Recovery | None = None
        self._restoring: dict[str, Job] = {}
        # Uploads only.
        self._sizer: UploadSizer | None = None     # started on the first upload
        self._upload_meters: dict[str, UploadMeter] = {}
        self._upload_modes: dict[str, str] = {}    # job id -> lftp.UPLOAD_MODES of this run
        self._log_starts: dict[str, int] = {}      # job id -> where lftp's output starts in its log
        self._source_states: dict[str, str] = {}   # job id -> its source as last measured
        self._restart: set[str] = set()            # send again from the start next time
        self._restarted: set[str] = set()          # ... which happens once per session at most
        self._short_retries: dict[str, int] = {}   # job id -> rests sent after a short upload
        # Movers stopped by Pause/Cancel/Remove that are still finishing their
        # current chunk: never waited for on the GUI thread (only at shutdown),
        # and their job isn't started again until they are done.
        self._draining: dict[str, MoveWorker] = {}
        self._password_server: tuple | None = None   # whose password _password is
        self._slow_fs: set[str] = set()              # downloads to a network filesystem
        # Folder downloads to a drive that can't tell some names apart (APFS):
        # the folder is listed first (lftp's output goes to the listing file),
        # then downloaded with the names that clash saved under new ones.
        self._listings: dict[str, Path] = {}         # job id -> its listing file, while listed
        self._folding: dict[str, Callable[[str], str]] = {}   # job id -> name_folding's key
        self._clashes: dict[str, list[Clash]] = {}   # job id -> this attempt's clashes
        # Jobs in the queue file that couldn't be read: what they left in the
        # staging folder and among the resume copies is never pruned.
        self._unread_ids: set[str] = set()
        self._writer = _QueueWriter()

        _sweep_legacy_scripts(LEGACY_SCRIPT_DIR)

        # Changes come in bursts (a click can touch every job); one write
        # SAVE_DELAY_MS after the last of them is enough.
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_DELAY_MS)
        self._save_timer.timeout.connect(self._save_soon)

        self._timer = QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

        # A tick as soon as there is something to do, not at the next one:
        # a transfer that can start does so at once (not up to POLL_MS
        # later), and one whose lftp has ended is seen to be done at once
        # (watch_exit).  Together they took about 1.8 s off every transfer.
        self._soon_timer = QTimer(self)
        self._soon_timer.setSingleShot(True)
        self._soon_timer.setInterval(0)
        self._soon_timer.timeout.connect(self._tick)
        self._lftp_exited.connect(self._soon, Qt.ConnectionType.QueuedConnection)

    # ---- credentials --------------------------------------------------
    def set_password(self, password: str | None) -> None:
        """The password for the server Settings point at now (None: none,
        e.g. SFTP signing in with a key, or the connection details changed and
        nobody has signed in yet).  It is only ever given to jobs of that
        server.  A job that needs a password (FTP, FTPS, SFTP with password
        sign-in) and has none waits, with waiting_reason "Waiting for you to
        sign in to <host>", until one is set."""
        self._password = password
        self._password_server = self._current_server()

    def _current_server(self) -> tuple:
        s = self.settings
        return server_key(s.protocol, s.host, s.port, s.user)

    def _needs_password(self, job: Job) -> bool:
        if job.protocol in ("ftp", "ftps", "ftps-implicit"):
            return not is_anonymous(job.user)
        return job.protocol == "sftp" and self.settings.auth_mode == "password"

    def _password_for(self, job: Job) -> str | None:
        """The session's password, only if it is this job's server's."""
        return self._password if self._password_server == job.server_key else None

    def _waiting_for(self, job: Job) -> str:
        """Why a queued job can't start yet ('' if it can)."""
        if job.server_key != self._current_server():
            return f"Waiting for a connection to {job.host or 'its server'}"
        if self._needs_password(job) and not self._password_for(job):
            return f"Waiting for you to sign in to {job.host or 'the server'}"
        if job.id in self._draining:
            return "Waiting for the stopped move to finish"
        if job.id in self._restoring:
            return "Checking saved progress…"
        local = job.local_source if job.is_upload else job.destination
        if kiofuse.is_stale(local):
            # A share opened through kio-fuse at an earlier login: under
            # today's folder once it is open again (asked for here).
            live = kiofuse.translate(local)
            if live != local:
                if job.is_upload:
                    job.local_source = live
                else:
                    job.destination = live
                self._schedule_save()
            else:
                kiofuse.opener().open(kiofuse.address_of(kiofuse.share_root(local)))
                return f"Waiting for {kiofuse.share_name(local)} to open"
        local = job.local_source if job.is_upload else job.destination
        silent = not_answering(local)
        if silent:
            return f"Waiting for {silent} to answer"
        drive = missing_drive(local)
        if drive:
            return f"Waiting for {drive} to be plugged in"
        return ""

    # ---- queue management ---------------------------------------------
    def find(self, job_id: str) -> Job | None:
        return next((j for j in self.jobs if j.id == job_id), None)

    def add(self, name: str, remote_path: str, is_dir: bool, destination: str,
            total_bytes: int = 0, local_name: str | None = None) -> Job:
        """Queue a download.  `local_name` is what the file or folder is called
        on this computer (default: the last part of remote_path).  A name that
        isn't safe as a single local file name (e.g. ".." or one containing a
        line break) is refused: the job is added already failed, so the person
        sees why."""
        job = Job(
            name=name,
            remote_path=remote_path,
            is_dir=is_dir,
            destination=str(destination),
            segments=self.settings.segments,
            parallel=self.settings.parallel_files,
            total_bytes=total_bytes,
            local_name=local_name or "",
        )
        job.set_server(self.settings)
        job.use_staging = self._staging_needed(job.destination)
        job.staging_root = self.settings.staging_dir
        self.jobs.append(job)
        self.job_added.emit(job.id)
        if not job.has_safe_local_name:
            log.warning("refusing to download %r: unsafe local name %r",
                        remote_path, job.local_name)
            self._fail(job, UNSAFE_NAME)
            return job
        self._schedule_save()
        self._soon()
        return job

    def add_upload(self, local_source: str, remote_path: str, is_dir: bool, *,
                   overwrite: bool = False) -> Job:
        """Queue an upload of the file or folder `local_source` (an absolute
        path on this computer) to `remote_path`, the full path it gets on the
        server (the window has already chosen a free name, or the person
        chose Replace: `overwrite`).

        The job is added at once in SIZING ("Getting ready") while a worker
        thread measures it, then joins the queue like a download.  An unsafe
        name at either end is refused the way add() refuses one: the job is
        added already failed, with UNSAFE_UPLOAD_NAME.  So is a folder with an
        unsafe name inside it, a link, or something that isn't a plain file
        or folder, once measured.

        overwrite=False never replaces anything: if the name has been taken
        on the server meanwhile, the job fails with UPLOAD_TAKEN.
        overwrite=True replaces a file, or uploads into an existing folder
        replacing the files with the same names (nothing else there is
        touched)."""
        local_source = str(local_source or "")
        remote_path = str(remote_path or "")
        names_ok = upload_names_ok(local_source, remote_path)
        if names_ok:                     # no "." or ".." in it: only slashes change
            local_source = os.path.normpath(local_source)
        remote_path = remote_path.rstrip("/") or remote_path
        name = os.path.basename(local_source)
        job = Job(
            # The name it gets on the server: after "Keep both" that's
            # "holiday (2).mkv", which is what the list should show.
            name=posixpath.basename(remote_path) or name or remote_path,
            remote_path=remote_path,
            is_dir=bool(is_dir),
            destination=posixpath.dirname(remote_path) or "/",
            segments=self.settings.segments,
            parallel=self.settings.parallel_files,
            local_name=name,
            direction="upload",
            local_source=local_source,
            overwrite=bool(overwrite),
        )
        job.set_server(self.settings)
        self.jobs.append(job)
        self.job_added.emit(job.id)
        if not names_ok:
            log.warning("refusing to upload %r to %r: unsafe name", local_source, remote_path)
            self._fail(job, UNSAFE_UPLOAD_NAME)
            return job
        self._measure_upload(job)
        self._schedule_save()
        return job

    def _measure_upload(self, job: Job) -> None:
        """Put an upload into SIZING and have the worker thread measure it."""
        job.phase = Phase.SIZING
        job.waiting_reason = ""
        if self._sizer is None:
            self._sizer = UploadSizer(self)
            self._sizer.measured.connect(self._on_upload_measured,
                                         Qt.ConnectionType.QueuedConnection)
        self.job_changed.emit(job.id)
        self._sizer.request(job.id, job.local_source, job.is_dir)

    def _on_upload_measured(self, job_id: str, found: UploadSource) -> None:
        job = self.find(job_id)
        if job is None or not job.is_upload:
            return                          # removed meanwhile
        if job.phase is not Phase.SIZING:
            # Paused or cancelled while it was measured: just keep the size.
            if not found.problem:
                job.total_bytes = found.total
                self.job_changed.emit(job.id)
            return
        if found.missing and missing_drive(job.local_source):
            # On a drive that isn't plugged in: wait for it (_start_due).
            job.phase = Phase.QUEUED
        elif found.problem:
            log.warning("job %s: not uploading %r: %s", job.id, job.local_source, found.problem)
            self._fail(job, found.problem)
            return
        else:
            job.total_bytes = found.total
            job.phase = Phase.QUEUED
        self._source_states[job.id] = found.state
        self.job_changed.emit(job.id)
        self._schedule_save()
        self._soon()

    def remove(self, job_id: str) -> None:
        """Take a job off the list (stopping it first), deleting its log and
        its resume-state copies.  Downloaded data is left where it is."""
        job = self.find(job_id)
        if job is None:
            return
        if job.phase.is_active:
            self.cancel(job_id)
        self.jobs = [j for j in self.jobs if j.id != job_id]
        self._forget(job)
        self.job_removed.emit(job_id)
        self._schedule_save()

    def measure_files(self, job_id: str) -> bool:
        """Measure each file of a folder download that isn't running now (its
        row was opened in the Transfers list): how far each got, as a running
        one is measured at every check.  Not on a network share (that could
        keep the window waiting), and not for one that is done.  True if the
        figures changed."""
        job = self.find(job_id)
        if (job is None or not job.is_dir or job.is_upload or job.phase in (
                Phase.DOWNLOADING, Phase.MOVING, Phase.DONE) or not job_files(job)):
            return False
        if job.id in self._slow_fs or network_filesystem(job.work_dir):
            return False
        scan = scan_payload(job.staged_payload, per_file=True)
        if (scan.per_file, scan.busy) == (job.file_done, job.file_busy):
            return False
        job.file_done, job.file_busy = scan.per_file, scan.busy
        return True

    def clear_finished(self) -> None:
        """Remove every finished job in one pass, with one save."""
        done = [j for j in self.jobs if j.phase is Phase.DONE]
        if not done:
            return
        gone = {j.id for j in done}
        self.jobs = [j for j in self.jobs if j.id not in gone]
        for job in done:
            self._forget(job)
            self.job_removed.emit(job.id)
        self._schedule_save()

    # ---- the order of the queue ----------------------------------------
    def move(self, job_ids: Iterable[str], where: str) -> bool:
        """Move these jobs as one block, keeping their order: to the "top",
        one place "up", one place "down" or to the "bottom" of the queue
        (see moved_order: a block with gaps closes up; the ends stop it).
        Ids not in the queue are ignored.  True if the order changed; then
        order_changed is emitted and the queue saved (coalesced, like every
        change).  ValueError for any other `where`."""
        return self._reorder(moved_order(self.jobs, job_ids, where, key=_job_id))

    def move_before(self, job_ids: Iterable[str], target_id: str | None) -> bool:
        """Move these jobs as one block, keeping their order, to just before
        the job `target_id`, or to the end of the queue for None: a drop in
        the Transfers list.  Dropped on one of its own jobs the block stays
        where it is; an unknown target moves nothing, unknown ids are
        ignored.  True if the order changed (see move)."""
        return self._reorder(moved_before(self.jobs, job_ids, target_id, key=_job_id))

    def _reorder(self, jobs: list[Job]) -> bool:
        if len(jobs) == len(self.jobs) and all(a is b for a, b in zip(jobs, self.jobs)):
            return False
        # A new list, never changed in place: a loop over the old one (in a
        # slot of one of our signals, say) carries on safely.
        self.jobs = jobs
        self.order_changed.emit()
        self._schedule_save()
        return True

    def _forget(self, job: Job) -> None:
        self._restoring.pop(job.id, None)
        self._meters.pop(job.id, None)
        self._end_file_speeds(job)
        self._next_scan.pop(job.id, None)
        self._scans.pop(job.id, None)
        self._end_listing(job.id)
        self._clashes.pop(job.id, None)
        self._folding.pop(job.id, None)
        self._close_log(job.id)
        self._delete_log(job)
        try:
            job.contents_path.unlink()
        except OSError:
            pass
        self._slow_fs.discard(job.id)
        if job.is_upload:
            self._forget_upload_run(job.id)
            for cache in (self._restart, self._restarted):
                cache.discard(job.id)
            self._source_states.pop(job.id, None)
            self._short_retries.pop(job.id, None)
        else:
            remove_resume_backups(job.resume_dir)
            # Its partial data in the staging area is nobody's now.  (A mover
            # still finishing its chunk there removes it when it ends.)
            if job.id not in self._draining:
                remove_job_staging(job.staging_root, job.id)

    def _forget_upload_run(self, job_id: str) -> None:
        self._upload_meters.pop(job_id, None)
        self._upload_modes.pop(job_id, None)
        self._log_starts.pop(job_id, None)

    # ---- sizing --------------------------------------------------------
    def request_size(self, job: Job, backend) -> None:
        if job.phase.is_terminal:
            return                  # e.g. refused for an unsafe name
        if job.is_upload:
            # Measured here, on this computer; the server has nothing to measure yet.
            if job.phase is not Phase.SIZING and not job.phase.is_active:
                self._measure_upload(job)
            return
        job.phase = Phase.SIZING
        self._pending_size.setdefault(job.remote_path, []).append(job.id)
        self.job_changed.emit(job.id)
        backend.recursive_size(job.remote_path)

    def _sized(self, remote_path: str, key: tuple | None) -> list[Job]:
        """The jobs waiting for the size of `remote_path` (with `key`, only
        that server's: another may have the same path), no longer waiting."""
        found, rest = [], []
        for job_id in self._pending_size.pop(remote_path, []):
            job = self.find(job_id)
            if job is not None:
                (found if key is None or job.server_key == tuple(key) else rest).append(job)
        if rest:
            self._pending_size[remote_path] = [job.id for job in rest]
        return found

    def on_size_ready(self, remote_path: str, total: int, server_key: tuple | None = None) -> None:
        for job in self._sized(remote_path, server_key):
            job.total_bytes = total
            if job.phase is Phase.SIZING:
                job.phase = Phase.QUEUED
            self.job_changed.emit(job.id)
        self._schedule_save()
        self._soon()

    def on_size_failed(self, remote_path: str, message: str,
                       server_key: tuple | None = None) -> None:
        for job in self._sized(remote_path, server_key):
            log.warning("could not size %r: %r", remote_path, message)
            if job.phase is Phase.SIZING:
                job.phase = Phase.QUEUED
            self.job_changed.emit(job.id)
        self._soon()

    def abandon_sizing(self, server_key: tuple) -> None:
        """The connection to this server is gone, and with it any answer
        about sizes: its downloads being measured join the queue with an
        unknown size."""
        for remote_path in list(self._pending_size):
            self._sized(remote_path, server_key)
        for job in list(self.jobs):
            if job.phase is Phase.SIZING and not job.is_upload \
                    and job.server_key == tuple(server_key):
                job.phase = Phase.QUEUED
                self.job_changed.emit(job.id)
        self._schedule_save()
        self._soon()

    # ---- control -------------------------------------------------------
    def enqueue_again(self, job_id: str) -> None:
        """Resume / retry: put a stopped job back in line."""
        job = self.find(job_id)
        if job is None or job.phase.is_active:
            return
        if job.is_upload:
            if job.phase is Phase.SIZING:
                return
            if not upload_names_ok(job.local_source, job.remote_path):
                self._fail(job, UNSAFE_UPLOAD_NAME)     # e.g. a hand-edited queue file
                return
            job.error = ""
            # Measured again: the file may have changed, gone, or (a folder)
            # gained files whose names have to be checked.
            self._measure_upload(job)
            self._schedule_save()
            return
        job.error = ""
        job.phase = Phase.QUEUED
        # Keep the old location until _choose_work_dir checks for a partial
        # download. This also avoids probing the destination on Resume all.
        self.job_changed.emit(job.id)
        self._schedule_save()
        self._soon()

    def pause(self, job_id: str) -> None:
        job = self.find(job_id)
        if job is None:
            return
        if job.phase is Phase.MOVING:
            self._stop_mover(job_id)
            job.phase = Phase.PAUSED
        elif job.phase is Phase.DOWNLOADING:
            self._kill(job_id)
            job.phase = Phase.PAUSED
        elif job.phase in (Phase.QUEUED, Phase.SIZING):
            job.phase = Phase.PAUSED
        else:
            return
        job.speed = 0.0
        job.eta = None
        job.connections = 0
        self._meters.pop(job_id, None)
        self._end_file_speeds(job)
        self._next_scan.pop(job_id, None)
        self._scans.pop(job_id, None)
        if job.is_upload:
            self._forget_upload_run(job_id)
        self.job_changed.emit(job_id)
        self._schedule_save()

    def cancel(self, job_id: str) -> None:
        job = self.find(job_id)
        if job is None:
            return
        if job.phase is Phase.MOVING:
            self._stop_mover(job_id)
        else:
            self._kill(job_id)
        job.phase = Phase.CANCELLED
        job.speed = 0.0
        job.eta = None
        job.connections = 0
        self._meters.pop(job_id, None)
        self._end_file_speeds(job)
        self._next_scan.pop(job_id, None)
        self._scans.pop(job_id, None)
        if job.is_upload:
            self._forget_upload_run(job_id)
        self.job_changed.emit(job_id)
        self._schedule_save()

    def pause_all(self) -> None:
        for job in list(self.jobs):
            if job.phase.is_active or job.phase in (Phase.QUEUED, Phase.SIZING):
                self.pause(job.id)

    def _kill(self, job_id: str) -> None:
        """Terminate lftp and every ssh it spawned, as one process group."""
        proc = self._procs.pop(job_id, None)
        if proc is None:
            return
        try:
            pgid = os.getpgid(proc.pid)
        except OSError:
            pgid = None
        try:
            if pgid is not None:
                os.killpg(pgid, signal.SIGTERM)
            else:
                proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            try:
                if pgid is not None:
                    os.killpg(pgid, signal.SIGKILL)
                else:
                    proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                log.warning("lftp for job %s would not die", job_id)
        if proc.poll() is not None:
            lftp.process_ended(proc.pid)
        self._close_log(job_id)
        self._slow_fs.discard(job_id)
        self._end_listing(job_id)
        self._clashes.pop(job_id, None)
        self._folding.pop(job_id, None)
        job = self.find(job_id)
        if job is not None and not job.is_upload:     # uploads keep no resume state here
            fixed = repair_resume_state(job.staged_payload, job.resume_dir)
            if fixed:
                log.info("job %s: restored %d resume state file(s)", job_id, fixed)
            self._settle_target(job)

    def _stop_mover(self, job_id: str) -> None:
        """Ask a move to stop, without waiting for it on this (the GUI)
        thread: it finishes its current chunk on its own, meanwhile its job
        isn't started again (it is "draining"), and anything it still reports
        is ignored.  Only shutdown() waits for it."""
        mover = self._movers.pop(job_id, None)
        if mover is None:
            return
        mover.cancel()
        if mover.isFinished():
            mover.deleteLater()     # else its own finished signal does it
        else:
            self._draining[job_id] = mover

    # ---- starting work -------------------------------------------------
    def _active_count(self) -> int:
        return sum(1 for j in self.jobs if j.phase.is_active)

    def _tick(self) -> None:
        self._soon_timer.stop()
        self._poll_running()
        self._start_due()
        # An idle window needs no per-second queue scan. Add, resume and
        # measurement completion each schedule an immediate tick. Keep the
        # normal cadence for clock changes, waiting drives and space checks.
        busy = self.start_at is not None or any(
            j.phase.is_active or j.phase is Phase.QUEUED for j in self.jobs)
        interval = POLL_MS if busy else IDLE_POLL_MS
        if self._timer.interval() != interval:
            self._timer.setInterval(interval)

    def _soon(self) -> None:
        """Tick as soon as control returns to the event loop.  Only while the
        regular poll runs (not once shutdown has stopped it, nor in tests
        that tick by hand)."""
        if self._timer.isActive():
            self._soon_timer.start()

    def _on_share_opened(self, _address: str, path: str, _problem: str) -> None:
        if path:
            self._start_due()

    def _start_due(self) -> None:
        limit = max(1, int(self.settings.concurrent_jobs))
        active = self._active_count()        # counted once, not once per job
        held = self._held_until()            # "Starts at 23:00" while a set time is to come
        for job in self.jobs:                # the queue order: the first waiting one goes first
            if job.phase is not Phase.QUEUED:
                continue
            if not job.host and not job.protocol:
                job.set_server(self.settings)  # made without one (older code paths)
            # A job only starts for its own server, with that server's
            # password; and doesn't download gigabytes only to fail at the
            # end because the drive it's going to (an upload: comes from) has
            # been unplugged.  It waits instead, saying what for.  Before a
            # set time it waits for that (unless something else holds it up:
            # that is said instead, as it needs doing first).
            reason = self._waiting_for(job)
            was_unplugged = job.waiting_reason.endswith(("to be plugged in", "to answer"))
            if held and not reason:
                if job.is_upload and was_unplugged:
                    self._measure_upload(job)   # plugged back in: measure it now, start later
                    continue
                reason = held
            if reason != job.waiting_reason:
                job.waiting_reason = reason
                self.job_changed.emit(job.id)
            if reason or active >= limit:
                continue                        # (still says why the others wait)
            if job.is_upload and was_unplugged:
                self._measure_upload(job)       # plugged back in: measure what is there now
                continue
            self._start(job)
            if job.phase.is_active:
                active += 1

    # ---- start at a set time -------------------------------------------
    @property
    def start_at(self) -> float | None:
        """When what is waiting starts (seconds since the epoch), or None
        when nothing is set."""
        when = self.settings.scheduled_start
        if isinstance(when, bool) or not isinstance(when, (int, float)):
            return None
        return float(when) if when > 0 and math.isfinite(when) else None

    def schedule_start(self, when: float | None) -> None:
        """Start what is waiting at `when` (seconds since the epoch) rather
        than now.  None, or a time already past, clears the set time: what
        waits starts at once (on the next tick).  Saved with the settings.
        Running transfers carry on either way, and paused ones stay paused."""
        value = 0.0
        if when is not None and not isinstance(when, bool):
            try:
                value = float(when)
            except (TypeError, ValueError):
                value = 0.0
            if not math.isfinite(value) or value <= self.now():
                value = 0.0
        if value == (self.start_at or 0.0):
            return
        self.settings.scheduled_start = value
        self.settings.save()
        log.info("start at a set time: %s", time.ctime(value) if value else "cleared")
        self.schedule_changed.emit()
        self._reword_waiting()
        self._soon()

    def _clear_schedule(self) -> None:
        self.settings.scheduled_start = 0.0
        self.settings.save()
        self.schedule_changed.emit()

    def _held_until(self) -> str:
        """While a set time is still to come: what waiting jobs say ("Starts
        at 23:00"), worked out once per tick.  When it has come, it is
        cleared (and saved), schedule_reached says so, and '' lets the queue
        start as usual."""
        when = self.start_at
        if when is None:
            if self.settings.scheduled_start:       # 0 is the only "nothing set"
                self.settings.scheduled_start = 0.0
            return ""
        now = self.now()
        if now < when:
            return scheduled_reason(when, now)
        waiting = sum(1 for j in self.jobs if j.phase in (Phase.QUEUED, Phase.SIZING))
        log.info("the set time has come: starting what waits (%d)", waiting)
        self._clear_schedule()
        self.schedule_reached.emit(waiting)
        return ""

    def _reword_waiting(self) -> None:
        """Right after the set time changes, waiting jobs say so at once (the
        next tick checks everything else again, and starts what is due)."""
        when = self.start_at
        held = scheduled_reason(when, self.now()) if when is not None else ""
        for job in self.jobs:
            if job.phase is not Phase.QUEUED:
                continue
            if job.waiting_reason and not is_scheduled_reason(job.waiting_reason):
                continue                         # held up by something else first
            if job.waiting_reason != held:
                job.waiting_reason = held
                self.job_changed.emit(job.id)

    def resume_all(self) -> None:
        """Resume every paused or stopped download."""
        for job in list(self.jobs):
            if job.phase in (Phase.PAUSED, Phase.CANCELLED):
                self.enqueue_again(job.id)

    def retry_all(self) -> None:
        """Try every failed download again."""
        for job in list(self.jobs):
            if job.phase is Phase.FAILED:
                self.enqueue_again(job.id)

    def _script_args(self, job: Job, password: str | None) -> dict:
        """build_script's arguments for `job`: its own server (which is the
        one Settings point at, or it wouldn't be starting)."""
        cert_der = None
        if job.protocol in ("ftps", "ftps-implicit"):
            # A certificate the user chose to trust (self-signed and the like);
            # one a certificate authority vouches for needs no pin.
            try:
                cert_der = certs.pinned(job.host, int(job.port))
            except (TypeError, ValueError):
                cert_der = None
        return dict(
            protocol=job.protocol,
            cert_der=cert_der,
            host=job.host,
            user=job.user,
            port=job.port,
            password=password,
            remote_path=job.remote_path,
            local_dir=str(job.work_dir),
            local_name=job.local_name,
            is_dir=job.is_dir,
            segments=job.segments,
            parallel=job.parallel,
            verbose=self.settings.verbose_logging,
        )

    def _apply_current_tuning(self, job: Job) -> None:
        """Settings › Advanced as they are now: the advice for a busy server
        is to lower Connections per file, then press Try again."""
        job.segments = self.settings.segments
        job.parallel = self.settings.parallel_files

    def _staging_needed(self, destination: str) -> bool:
        """Download through the staging folder: for NTFS/exFAT/FAT, and for
        a folder other users can change (lftp then never writes into it; only
        the move does, without following links)."""
        if needs_staging(destination):
            return True
        if shared_folder(destination):
            log.info("downloading to %r through the staging folder: other users can change it",
                     destination)
            return True
        return False

    def _choose_work_dir(self, job: Job) -> None:
        """Where lftp writes this time: the staging folder or the destination,
        as _staging_needed says now.  But a job that has run before carries
        on where its partial download is, so a change of rule (a newer
        version staging network shares, the preparation folder moved, a
        drive remounted) never starts it again from nothing, nor leaves a
        half-written file under the real name for the move to step around.
        Never kept: writing straight into a folder other users can change."""
        was, was_root = job.use_staging, job.staging_root
        want, root = self._staging_needed(job.destination), self.settings.staging_dir
        if job.log_path and (was, was_root if was else "") != (want, root if want else "") \
                and self._partial_at(job, was, was_root) \
                and (was or not shared_folder(job.destination)):
            log.info("job %s: carrying on %s, where its partial download is", job.id,
                     "in the staging folder" if was else "at the destination")
            want, root = was, was_root
        job.use_staging, job.staging_root = want, root

    def _partial_at(self, job: Job, staged: bool, staging_root: str) -> bool:
        """Is part of `job` already downloaded where lftp wrote it when
        use_staging was `staged` (staging root `staging_root`)?"""
        if staged:
            if not staging_root:
                return False
            target = Path(staging_root) / job.id / job._payload_name
        else:
            return self._owns_target(job)
        return os.path.lexists(target) or (
            not job.is_dir and os.path.lexists(f"{target}{_STATUS}"))

    def _owns_target(self, job: Job) -> bool:
        """Whether what is at the destination under the job's name is what
        this job made there.  Having run before proves nothing: the attempt
        may have failed before it wrote anything, or the person may have put
        a file of theirs in place of the partial one."""
        path = job.final_payload
        st = _lstat(path)
        if st is None or not (stat.S_ISDIR if job.is_dir else stat.S_ISREG)(st.st_mode):
            return False
        empty = next(iter(_regular_files(path)), None) is None if job.is_dir else not st.st_size
        if empty and job.target == _target_running(st):
            return True                             # just made (_make_target)
        if job.target.startswith("end:"):
            if job.target == _target_stopped(st):
                return True
            if not job.is_dir:
                return False
        if job.target:
            if job.target.split(":")[1:2] != [str(st.st_ino)]:
                return False                    # another one
            # The app ended while lftp ran, or the folder changed since.  (An
            # inode number alone proves little: they are used again.)
        elif not job.log_path:
            return False                        # never ran
        return self._looks_ours(job, st)

    @staticmethod
    def _looks_ours(job: Job, st: os.stat_result) -> bool:
        """When job.target doesn't settle it (an older version's job, say): do
        the files show it?  A good lftp status, beside a file or among our
        copies, that describes the data; or, for a folder, nothing in it but
        files of the listing, each complete."""
        path, base = job.final_payload, job.final_payload.parent
        found = _status_files(path)
        if _is_real_dir(job.resume_dir):
            found += [p for p in _regular_files(job.resume_dir) if p.name.endswith(_STATUS)]
        for status in found:
            inside = base / status.relative_to(job.resume_dir) \
                if status.is_relative_to(job.resume_dir) else status
            data = _lstat(inside.with_name(inside.name[:-len(_STATUS)]))
            got = _read_regular(status)
            text = got[0].decode("utf-8", "replace") if got else ""
            if data is not None and _status_text_is_good(text) and _status_fits(text, data):
                return True
        if not job.is_dir:
            return False
        listed = _read_states(job.contents_path, job.remote_path)
        sizes = [(f.relative_to(path).as_posix(), _lstat(f)) for f in _regular_files(path)]
        return bool(sizes) and all(
            fst is not None and listed.get(rel, (-1, ""))[0] == fst.st_size for rel, fst in sizes)

    def _claim_local_name(self, job: Job) -> None:
        """"Never overwrites", checked again as a download starts: the name
        was free when it was queued, but if something has taken it since, the
        download keeps both, under the first free "Name (2)" name, and says so
        in job.note.  Its own partial download is carried on
        (_owns_target); a staged one is in the staging folder, and the move
        looks for a free name again."""
        if job.use_staging and job.staging_root:
            if job.log_path or not os.path.lexists(job.final_payload):
                return
        elif self._owns_target(job):
            return
        dest = Path(job.destination)
        ran = bool(job.log_path)

        def taken(name: str) -> bool:
            # (lftp would take a status file left there for this download's.)
            return os.path.lexists(dest / name) or (
                not ran and _is_regular(dest / f"{name}{_STATUS}"))

        old = job.local_name
        if not taken(old):
            return
        new = free_name(old, job.is_dir, taken)
        job.local_name = new
        job.target = ""
        remove_resume_backups(job.resume_dir)       # of what had the old name
        job.note = (f"Saved as \u201c{shown_name(new)}\u201d: something called "
                    f"\u201c{shown_name(old)}\u201d appeared in the folder after it was queued.")
        log.info("job %s: %r is taken now; downloading as %r", job.id, old, new)
        self.job_changed.emit(job.id)

    def _make_target(self, job: Job) -> str:
        """Make the file or folder a download straight into the destination
        writes to, unless it is there already and the job's own.  Made here,
        exclusively, and remembered (job.target), so that the name can't be
        anyone else's when lftp, which would write to whatever has it, gets
        there: not a person's file, nor another download's on a drive that
        takes "Movie.mkv" and "movie.mkv" for one name.  '' or a job error."""
        if job.use_staging and job.staging_root:
            job.target = "staged"               # the job's own folder: nobody else's
            return ""
        for _ in range(100):
            path = job.final_payload
            if not self._owns_target(job):
                try:
                    if job.is_dir:
                        os.mkdir(path)
                    else:
                        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                         | os.O_NOFOLLOW | os.O_CLOEXEC, 0o666))
                except FileExistsError:
                    self._claim_local_name(job)
                    continue
                except OSError as exc:
                    return f"Cannot create {path}: {exc}"
            st = _lstat(path)
            if st is not None:
                job.target = _target_running(st)
                return ""
        return f"Cannot create {job.final_payload}: something keeps taking its name"

    def _settle_target(self, job: Job) -> None:
        """lftp has stopped before the download was done: remember what it
        left at the destination, as it is now (_owns_target).  If that is
        nothing, what _make_target made goes again."""
        if not job.target.startswith("run:"):
            return
        path = job.final_payload
        st = _lstat(path)
        ours = st is not None and job.target == _target_running(st)
        job.target = ""
        if not ours:
            return
        try:
            if stat.S_ISDIR(st.st_mode):
                os.rmdir(path)                  # only when it is empty
            elif st.st_size == 0:
                os.unlink(path)
            else:
                job.target = _target_stopped(st)
        except OSError:
            job.target = _target_stopped(st)
        if not job.target:
            drop_stale_state(path, job.resume_dir)

    def _vet_partial(self, job: Job, now: dict[str, tuple[int, str]],
                     clashes: Sequence[Clash]) -> int:
        """Before a download carries on: remove each file of it that lftp
        would continue into the wrong data, so it starts again from nothing.
        One that is no longer the same on the server (`now`, against the
        listing its download started with: size and time, or the size alone
        when that is all there is), and one that may have holes on a drive
        that can't say (_tells_holes), unless it was fetched over one
        connection (Job.one_part).  Returns how many were removed; raises
        OSError when one can't be."""
        payload = job.staged_payload
        before = _read_states(job.contents_path, job.remote_path)
        # An older version listed times in this computer's zone: sizes only.
        timed = bool(job.target)
        renamed = {clash.local: clash.remote for clash in clashes}
        tells: bool | None = None
        removed = 0
        for path in list(_regular_files(payload)) if job.is_dir else [payload]:
            st = _lstat(path)
            if path.name.endswith((_STATUS, _LEGACY_GOOD)) or st is None \
                    or not stat.S_ISREG(st.st_mode) or not st.st_size:
                continue
            parts = path.relative_to(payload).parts
            for n in range(len(parts), 0, -1):          # the nearest name that clashed
                if parts[:n] in renamed:
                    parts = renamed[parts[:n]] + parts[n:]
                    break
            rel = "/".join(parts)
            size, when = now.get(rel, (-1, ""))
            if job.is_dir and rel not in now:
                continue                                # not on the server: lftp leaves it
            status = _read_regular(path.with_name(path.name + _STATUS))
            text = status[0].decode("utf-8", "replace") if status else ""
            begun = int(_GOOD_SIZE.search(text).group(1)) if _status_text_is_good(text) else None
            if rel in before:
                was, was_when = before[rel]
                same = was == size and (not timed or not when or not was_when or when == was_when)
            else:
                same = begun == size or st.st_size == size \
                    or (not job.is_dir and 0 < job.total_bytes == size)
            same = same and size >= 0 and begun in (None, size)
            finished = st.st_size == size and _finished_time(when, st.st_mtime, job.created_at)
            if same and begun is None and not finished and not job.one_part:
                if tells is None:
                    tells = _tells_holes(job.work_dir)
                same = tells
            if not same:
                path.unlink()
                log.warning("job %s: %r can't be carried on (it changed on the server, or may be "
                            "incomplete); downloading it again from the start", job.id, str(path))
                removed += 1
        if removed:
            drop_stale_state(payload, job.resume_dir)
        return removed

    def _space_problem(self, job: Job) -> str:
        """'' if there's room, else a plain message.  What is left to fetch
        has to fit where lftp writes; a staged download's destination then
        has to take all of it (the move brings the whole payload over).  On
        top of that, each drive keeps what the other downloads running there
        still need (_claims_on) and its safety floor (fsinfo.space_floor),
        so downloads that each fit alone never fill a drive together.  A
        download of unknown size needs only those, and is stopped by the
        poll if the drive runs low (_low_space)."""
        total = max(0, job.total_bytes)
        remaining = max(0, total - job.done_bytes)
        if job.use_staging and job.staging_root \
                and not same_filesystem(job.staging_root, job.destination):
            checks = [("Staging area", job.staging_root, remaining),
                      ("Destination", job.destination, total)]
        else:
            checks = [("Destination", job.destination, remaining)]
        from .humanize import friendly_size
        for label, path, need in checks:
            avail = free_bytes(path)
            if not free_known(avail):
                continue                     # a share that doesn't say
            others = self._claims_on(path, job)
            required = int(need * HEADROOM) + others + space_floor(path)
            if avail < required:
                with_others = " with the other downloads going there" if others else ""
                return (f"{label} ({mount_point(path)}) has {friendly_size(avail)} free but "
                        f"{friendly_size(required)} is needed{with_others}.")
        return ""

    def _claims_on(self, path: str | os.PathLike, job: Job) -> int:
        """Bytes the other running downloads will still write to the drive
        holding `path`: what lftp has left to fetch where it writes, the whole
        download at a staged one's destination, what a move has left."""
        claims = 0
        for other in self.jobs:
            if other is job or other.is_upload:
                continue
            total = max(0, other.total_bytes)
            if other.phase is Phase.DOWNLOADING:
                if same_filesystem(other.work_dir, path):
                    claims += max(0, total - other.done_bytes)
                if other.use_staging and other.staging_root \
                        and not same_filesystem(other.work_dir, other.destination) \
                        and same_filesystem(other.destination, path):
                    claims += total
            elif other.phase is Phase.MOVING and same_filesystem(other.destination, path):
                claims += max(0, (other.move_total or total) - other.move_done)
        return claims

    def _low_space(self, job: Job) -> str:
        """'' while the drive a running download writes to has room, else the
        message it is stopped with: it never takes the drive below its
        safety floor (fsinfo.space_floor), whatever else is filling it."""
        path = job.work_dir
        avail = free_bytes(path)
        if not free_known(avail) or avail >= space_floor(path):
            return ""
        from .humanize import friendly_size
        label = "Staging area" if job.use_staging and job.staging_root else "Destination"
        return (f"{label} ({mount_point(path)}) is nearly full: {friendly_size(avail)} free. "
                "Stopped before it filled up; what was downloaded is kept.")

    def _stop_short_of_space(self, job: Job, message: str) -> None:
        """Stop a running download for want of room, keeping what it has, so
        Try again carries on once there is space."""
        log.warning("job %s: %s", job.id, message)
        self._kill(job.id)
        self._close_log(job.id)
        self._end_listing(job.id)
        self._meters.pop(job.id, None)
        self._next_scan.pop(job.id, None)
        self._scans.pop(job.id, None)
        self._end_file_speeds(job)
        self._fail(job, message)

    def _open_log(self, job: Job):
        """The job's log, appended to, owner-only.  Raises OSError."""
        LOG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = LOG_DIR / f"{job.id}.log"
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
                     | os.O_CLOEXEC, 0o600)
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        job.log_path = str(path)
        return os.fdopen(fd, "a", buffering=1, encoding="utf-8", errors="replace")

    def _start(self, job: Job) -> None:
        if lftp.LFTP is None:
            self._fail(job, LFTP_MISSING)
            return
        if not self.settings.is_configured:
            self._fail(job, "No server connection is configured.")
            return
        if job.is_upload:
            self._start_upload(job)
            return
        if not job.has_safe_local_name:
            log.warning("job %s: not starting %r: unsafe local name %r",
                        job.id, job.remote_path, job.local_name)
            self._fail(job, UNSAFE_NAME)
            return

        self._apply_current_tuning(job)
        # Re-evaluate staging in case the drive was remounted, unless the
        # job's partial download is where it was going before.
        self._choose_work_dir(job)

        if not job.log_path and os.path.islink(job.final_payload):
            self._fail(job, f"There's a link called {job.local_name} in the destination "
                            "folder; it was left alone. Move it away and try again.")
            return
        self._claim_local_name(job)

        if read_only(job.destination):
            self._fail(job, READ_ONLY_DRIVE)
            return
        problem = self._space_problem(job)
        if problem:
            self._fail(job, problem)
            return

        if job.use_staging and job.staging_root:
            problem = prepare_staging(Path(job.staging_root), job.work_dir)
            if problem:
                self._fail(job, problem)
                return
        else:
            try:
                job.work_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                self._fail(job, f"Cannot create {job.work_dir}: {exc}")
                return
        if os.path.islink(job.staged_payload):
            self._fail(job, f"There's a link called {job.local_name} in the destination "
                            "folder; it was left alone. Move it away and try again.")
            return
        # Nothing kept from a partial download that is gone may be used for the
        # new one.  A crash or a kill we didn't see may have left a
        # placeholder behind.
        drop_stale_state(job.staged_payload, job.resume_dir)
        repair_resume_state(job.staged_payload, job.resume_dir)
        # A file stopped before lftp first saved its status has holes and
        # nothing to say where: it starts again rather than keep them.
        for path in discard_unresumable(job.staged_payload):
            log.warning("job %s: %r was stopped before lftp saved its progress; "
                        "downloading it again from the start", job.id, str(path))
        if network_filesystem(job.work_dir):
            self._slow_fs.add(job.id)          # measured every few seconds, not every second
        else:
            self._slow_fs.discard(job.id)

        self._clashes.pop(job.id, None)
        self._folding.pop(job.id, None)
        if job.is_dir:
            # Listed again at every start: the server's folder may have changed.
            key = name_folding(job.work_dir)
            if key is not None:
                self._folding[job.id] = key
        # What is there already is only carried on if it is still the same
        # item on the server: looked at first (_vet_partial).
        if job.id in self._folding or os.path.lexists(job.staged_payload):
            self._start_listing(job)
            return
        self._start_download(job)

    def _start_download(self, job: Job) -> None:
        """Start lftp on the download itself (after the listing, if any)."""
        job.one_part = job.segments == 1 and (job.one_part or not _has_data(job.staged_payload))
        problem = self._make_target(job)
        if problem:
            self._fail(job, problem)
            return
        clashes = self._clashes.get(job.id, [])
        if clashes:
            # pget doesn't make the folders its file goes in.
            try:
                for clash in lftp.clash_plan(clashes).fetched:
                    job.staged_payload.joinpath(*clash.local[:-1]).mkdir(parents=True,
                                                                        exist_ok=True)
            except (OSError, ValueError) as exc:
                self._fail(job, f"Cannot create a folder in {job.staged_payload}: {exc}")
                return
        # The password this session signed in with (None when the key worked),
        # independent of the saved preference: with "Automatic" sign-in a
        # refused key falls back to a password for this session only.  Never
        # another server's (_start_due only starts this server's jobs).
        password = self._password_for(job)
        # The item is listed (with sizes and times) on the download's own
        # connection, for the Transfers list and for a later attempt, unless
        # it was just listed.
        listing = "" if job.id in self._clashes else str(job.contents_path)
        if listing:
            try:
                ensure_dirs()
                LOG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
            except OSError:
                listing = ""
        try:
            script = lftp.build_script(**self._script_args(job, password), clashes=clashes,
                                       contents_path=listing)
            shown = lftp.script_for_log(**self._script_args(job, password), clashes=clashes,
                                        contents_path=listing)
            # Local paths may hold bytes that aren't UTF-8; pass them as-is.
            script_bytes = script.encode("utf-8", "surrogateescape")
        except ValueError as exc:       # ScriptError, or an unencodable path
            log.warning("job %s: not starting %r: %s", job.id, job.remote_path, exc)
            self._fail(job, str(exc) if isinstance(exc, lftp.ScriptError) else UNSAFE_NAME)
            return
        if self._launch(job, script_bytes, shown, "download") is None:
            return
        log.info("job %s started: lftp pid %s", job.id, self._procs[job.id].pid)

    def _start_listing(self, job: Job) -> None:
        """List the folder first (lftp.build_list_script), into a private
        file of its own; _after_listing goes on from there."""
        args = self._script_args(job, self._password_for(job))
        args = {k: args[k] for k in ("protocol", "cert_der", "host", "user", "port", "password",
                                     "remote_path", "verbose")}
        try:
            script = lftp.build_list_script(**args)
            shown = lftp.list_script_for_log(**args)
            script_bytes = script.encode("utf-8", "surrogateescape")
        except ValueError as exc:
            log.warning("job %s: not listing %r: %s", job.id, job.remote_path, exc)
            self._fail(job, str(exc) if isinstance(exc, lftp.ScriptError) else UNSAFE_NAME)
            return
        path = LOG_DIR / f"{job.id}.list"
        try:
            ensure_dirs()
            LOG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
                         | os.O_CLOEXEC, 0o600)
        except OSError as exc:
            self._fail(job, f"Cannot open a listing file for this download: {exc}")
            return
        self._listings[job.id] = path
        with os.fdopen(fd, "wb") as listing:
            proc = self._launch(job, script_bytes, shown, "download", stdout=listing)
        if proc is None:
            self._end_listing(job.id)
            return
        log.info("job %s: listing it first (to carry on, or for names this drive can't tell "
                 "apart): lftp pid %s", job.id, proc.pid)

    def _end_listing(self, job_id: str) -> None:
        """Forget the job's listing and remove its file."""
        path = self._listings.pop(job_id, None)
        if path is not None:
            try:
                path.unlink()
            except OSError:
                pass

    def _after_listing(self, job: Job, code: int) -> None:
        """The listing lftp has ended: download the item, without what can't
        be carried on (_vet_partial) and with the names that clash saved
        under new ones, or fail as a download would."""
        path = self._listings.get(job.id)
        lines: list[str] = []
        if path is not None:
            try:
                with open(path, "rb") as fh:
                    lines = [raw.decode("utf-8", "surrogateescape") for raw in fh]
            except OSError as exc:
                log.warning("job %s: could not read the listing: %s", job.id, exc)
                code = code or 1
        key = self._folding.get(job.id)
        # A folder with something in it that can't be read is still carried
        # on with (and fails at the end), unless its names had to be known.
        now = lftp.parse_states(lines, job.remote_path)
        if code != 0 and key is None and job.is_dir and now:
            code = 0
        # A server that let the file be downloaded, but not looked up, before
        # (the listing then is there, and empty) still does: nothing says it
        # is the same file, so it starts again.
        if code != 0 and not job.is_dir and job.contents_path.is_file() \
                and not _read_states(job.contents_path, job.remote_path):
            code = 0
        self._log_starts.pop(job.id, None)
        if code != 0:
            self._end_listing(job.id)
            tail = self._log_tail(job)
            self._fail(job, f"lftp exited with status {code}. {tail}".strip())
            return
        entries = lftp.parse_listing(lines, job.remote_path)
        clashes = find_clashes(entries, key) if key is not None else []
        plan = lftp.clash_plan(clashes)
        if not left_out_exactly(plan, entries):
            self._end_listing(job.id)
            log.warning("job %s: a name to leave out can't be told apart from others", job.id)
            self._fail(job, CLASH_UNSAFE)
            return
        if clashes:
            log.info("job %s: %d name(s) inside are saved under new names, %d left out",
                     job.id, len(plan.fetched), len(plan.left_out))
        try:
            removed = self._vet_partial(job, now, plan.fetched)
        except OSError as exc:
            self._end_listing(job.id)
            self._fail(job, f"Cannot start this download again from the beginning: {exc}")
            return
        if path is not None:
            try:
                os.replace(path, job.contents_path)      # what the list shows inside
            except OSError:
                pass
        self._end_listing(job.id)
        size = now.get("", (-1, ""))[0]
        if removed or (not job.is_dir and size not in (-1, job.total_bytes)):
            if not job.is_dir and size >= 0:
                job.total_bytes = size
            job.done_bytes = scan_payload(job.staged_payload).done_bytes
            problem = self._space_problem(job)
            if problem:
                self._fail(job, problem)
                return
        self._clashes[job.id] = clashes
        self._start_download(job)

    def _launch(self, job: Job, script_bytes: bytes, shown: str, noun: str,
                stdout=None) -> subprocess.Popen | None:
        """Open the job's log, write `shown` (the script without the password)
        to it, start lftp with the script on its stdin, and mark the job
        running.  None (the job failed) if lftp couldn't be started.  lftp's
        output goes to the log, or its standard output to `stdout`."""
        try:
            ensure_dirs()
            handle = self._open_log(job)
        except OSError as exc:
            self._fail(job, f"Cannot open log for this {noun}: {exc}")
            return None
        self._logs[job.id] = handle
        try:
            handle.write(
                f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} starting {job.name!r} ===\n"
                f"{shown}\n"
            )
        except OSError as exc:
            self._close_log(job.id)
            self._fail(job, f"Cannot write log for this {noun}: {exc}")
            return None
        # lftp's own output starts here; a failure is read from here on, so
        # the script's own lines (with the item's names) never are.
        try:
            handle.flush()
            self._log_starts[job.id] = os.fstat(handle.fileno()).st_size
        except OSError:
            self._log_starts.pop(job.id, None)

        # Verbose logging: lftp writes the FTP password in its debug output,
        # so its output goes through a pipe that takes it out (logfilter).
        pipe = None
        if self.settings.verbose_logging:
            try:
                pipe = RedactingPipe(handle.fileno(), self._password_for(job))
            except OSError as exc:
                self._close_log(job.id)
                self._fail(job, f"Could not start lftp: {exc}")
                return None
        out = handle if pipe is None else pipe.write_fd
        # Times in listings are compared between attempts: always in UTC,
        # wherever this computer is by then.
        env = {**(lftp.launch_env(job.protocol, job.is_upload) or os.environ), "TZ": "UTC0"}
        try:
            proc = subprocess.Popen(
                lftp.launch_argv(),
                env=env,
                stdout=out if stdout is None else stdout,
                stderr=out,
                # The script (with the password) goes in through a pipe:
                # never a file, never the command line.
                stdin=subprocess.PIPE,
                # Own process group, so Pause/Cancel can take down lftp and
                # all of its ssh children in one signal.
                start_new_session=True,
            )
        except OSError as exc:
            if pipe is not None:
                pipe.finish()
            self._close_log(job.id)
            self._fail(job, f"Could not start lftp: {exc}")
            return None
        if pipe is not None:
            pipe.close_write()
            self._pipes[job.id] = pipe
        self._procs[job.id] = proc
        watch_exit(proc.pid, self._lftp_exited.emit)
        lftp.process_started(proc.pid)
        try:
            if len(script_bytes) > SCRIPT_AT_ONCE:
                _write_script(proc.stdin, script_bytes)
            else:
                proc.stdin.write(script_bytes)
                proc.stdin.close()
        except OSError as exc:          # lftp died at once (BrokenPipeError)
            try:
                proc.stdin.close()
            except OSError:
                pass
            self._kill(job.id)
            self._fail(job, f"Could not start lftp: {exc}")
            return None

        self._meters[job.id] = RateMeter()
        self._end_file_speeds(job)
        job.phase = Phase.DOWNLOADING
        job.error = ""
        self.job_changed.emit(job.id)
        self._schedule_save()
        return proc

    @staticmethod
    def _connections(job: Job, pid: int) -> int:
        if job.protocol == "sftp":
            return count_ssh_children(pid)
        try:
            return count_ftp_connections(pid, int(job.port))
        except (TypeError, ValueError):
            return 0

    # ---- uploads -------------------------------------------------------
    def _source_state(self, job: Job) -> str:
        """What the job is to upload, as it is now: a folder as it was
        measured a moment ago (every attempt measures it first)."""
        if job.is_dir:
            return self._source_states.get(job.id, "")
        st = _lstat(Path(job.local_source))
        return "" if st is None else _source_state([("", st)])

    def upload_mode(self, job: Job) -> str:
        """The lftp.UPLOAD_MODES the next attempt at `job` runs in.  An
        earlier attempt made the target on the server its own if lftp printed
        UPLOAD_STARTED_MARK into the job's log; the mark says for which state
        of the source, and only the same one is continued."""
        started = _started_mark(job)
        if started is None:
            return "replace" if job.overwrite else "new"
        if not started or started != self._source_state(job) \
                or (not job.is_dir and job.id in self._restart):
            return "restart"
        return "continue"

    def _upload_script_args(self, job: Job, password: str | None, mode: str) -> dict:
        args = self._script_args(job, password)
        for key in ("local_dir", "local_name", "segments"):
            del args[key]
        args.update(local_path=job.local_source, mode=mode, overwrite=job.overwrite,
                    source_mark=self._source_state(job))
        return args

    def _start_upload(self, job: Job) -> None:
        if not upload_names_ok(job.local_source, job.remote_path):
            log.warning("job %s: not uploading %r to %r: unsafe name",
                        job.id, job.local_source, job.remote_path)
            self._fail(job, UNSAFE_UPLOAD_NAME)
            return
        # Measured a moment ago, but check the item is still what it was.
        st = _lstat(Path(job.local_source))
        if st is None:
            self._fail(job, UPLOAD_MISSING)
            return
        if stat.S_ISLNK(st.st_mode):
            self._fail(job, UPLOAD_LINK)
            return
        if not (stat.S_ISDIR(st.st_mode) if job.is_dir else stat.S_ISREG(st.st_mode)):
            self._fail(job, UPLOAD_NOT_PLAIN)
            return

        self._apply_current_tuning(job)
        mode = self.upload_mode(job)
        password = self._password_for(job)
        try:
            args = self._upload_script_args(job, password, mode)
            script = lftp.build_upload_script(**args)
            shown = lftp.upload_script_for_log(**args)
            script_bytes = script.encode("utf-8", "surrogateescape")
        except ValueError as exc:       # ScriptError, or an unencodable path
            log.warning("job %s: not uploading %r: %s", job.id, job.local_source, exc)
            self._fail(job, str(exc) if isinstance(exc, lftp.ScriptError) else UNSAFE_UPLOAD_NAME)
            return
        proc = self._launch(job, script_bytes, shown, "upload")
        if proc is None:
            return
        self._restart.discard(job.id)
        self._upload_modes[job.id] = mode
        self._upload_meters[job.id] = UploadMeter(job.local_source, job.is_dir,
                                                  base=job.done_bytes, pid=proc.pid)
        log.info("job %s started (upload, %s): lftp pid %s", job.id, mode, proc.pid)

    def _poll_upload(self, job: Job, now: float) -> None:
        proc = self._procs.get(job.id)
        if proc is None:
            job.phase = Phase.PAUSED
            self.job_changed.emit(job.id)
            return
        meter = self._upload_meters.get(job.id)
        if meter is None:
            meter = self._upload_meters[job.id] = UploadMeter(
                job.local_source, job.is_dir, base=job.done_bytes)
        self._cap_log(job)
        done = meter.sample(proc.pid)
        if job.total_bytes > 0:
            done = min(done, job.total_bytes)
        job.done_bytes = done
        rate = self._meters.setdefault(job.id, RateMeter())
        job.speed = rate.update(done, now)
        job.eta = rate.eta(done, job.total_bytes)
        job.connections = self._connections(job, proc.pid)
        code = proc.poll()
        if code is None:
            self.job_changed.emit(job.id)
            return

        # lftp exited.
        self._procs.pop(job.id, None)
        lftp.process_ended(proc.pid)
        self._close_log(job.id)
        job.speed = 0.0
        job.eta = None
        job.connections = 0
        mode = self._upload_modes.get(job.id, "")
        output = self._upload_output(job)
        tail = "" if code in (0, lftp.UPLOAD_TAKEN_EXIT) else self._upload_log_tail(job, output)
        self._forget_upload_run(job.id)
        short = self._short_upload(job, output) if code == 0 and not job.is_dir else ""
        if code != 0 and not job.is_dir and self._sent_then_gone(output):
            # `put` succeeded; only the size check afterwards failed because
            # the file was already gone: the server (or a program on it) took
            # it away as soon as it arrived.  Sending it again would send it
            # twice.
            log.info("job %s: uploaded; the server moved it away at once", job.id)
            job.note = ("The server took the file away as soon as it arrived "
                        "(a folder another program watches, for example).")
            code, tail = 0, ""
        if code == 0 and not short:
            job.done_bytes = job.total_bytes or job.done_bytes
            self._short_retries.pop(job.id, None)
            self._succeed(job)
        elif short:
            # The server confirmed the upload but has a different size.
            tries = self._short_retries.get(job.id, 0)
            if short == "less" and tries < SHORT_RETRIES:
                log.warning("job %s: the server has less than was sent; sending the rest", job.id)
                self._short_retries[job.id] = tries + 1
                self._measure_upload(job)          # then continues (`put -c`)
            else:
                self._fail(job, UPLOAD_SIZE_DIFFERS)
        elif code == lftp.UPLOAD_TAKEN_EXIT:
            self._fail(job, UPLOAD_TAKEN)
        elif (mode == "continue" and not job.is_dir and _LFTP_GREW in tail.lower()
              and job.id not in self._restarted):
            # `put -c` found the server already has as much as this computer
            # (it was sent in full just as it was paused, or the file here
            # got shorter).  It is this job's own file: send it again whole.
            log.info("job %s: can't continue the upload; sending it again from the start", job.id)
            self._restarted.add(job.id)
            self._restart.add(job.id)
            self._measure_upload(job)
        else:
            self._fail(job, f"lftp exited with status {code}. {tail}".strip())

    def _run_output(self, job: Job) -> list[str]:
        """All the lines lftp wrote in this attempt, bytes that aren't UTF-8
        kept (surrogateescape); [] when they can't all be read: the log was
        trimmed while it ran, or is longer than LOG_TAIL_BYTES."""
        start = self._log_starts.get(job.id)
        if not job.log_path or start is None:
            return []
        try:
            with open(job.log_path, "rb") as fh:
                size = fh.seek(0, os.SEEK_END)
                if size - start > LOG_TAIL_BYTES:
                    return []
                fh.seek(start)
                data = fh.read()
        except OSError:
            return []
        if start == 0 and data.startswith(b"[earlier lines were removed"):
            return []
        return data.decode("utf-8", "surrogateescape").splitlines()

    def _upload_output(self, job: Job) -> list[str]:
        """The lines lftp wrote in this attempt (the end of them: at most
        LOG_TAIL_BYTES), never the copy of the script before them."""
        if not job.log_path or job.id not in self._log_starts:
            return []
        start = self._log_starts[job.id]
        try:
            with open(job.log_path, "rb") as fh:
                size = fh.seek(0, os.SEEK_END)
                begin = max(start, size - LOG_TAIL_BYTES)
                fh.seek(begin)
                data = fh.read()
        except OSError:
            return []
        rows = data.decode("utf-8", "replace").splitlines()
        if begin > start and rows:
            rows = rows[1:]                  # the first line was cut part-way
        return rows

    @staticmethod
    def _upload_log_tail(job: Job, output: list[str], lines: int = 3) -> str:
        """The last few lines of `output`, without the expected complaints of
        the script's own checks (`find` saying the name is free, `rm -f`
        finding nothing to delete) and without its own marker."""
        keep = [ln.strip() for ln in output
                if ln.strip() and not ln.startswith(("find: ", "rm: "))
                and not ln.startswith((lftp.UPLOAD_STARTED_MARK, lftp.UPLOAD_SENT_MARK))]
        # Unless they are all there is: then the server couldn't be asked.
        keep = keep or [ln.strip() for ln in output if ln.startswith(("find: ", "rm: "))]
        return " | ".join(keep[-lines:])

    @staticmethod
    def _sent_then_gone(output: list[str]) -> bool:
        """Did `put` finish (the sent mark) with nothing going wrong after it
        but the size check finding no file there?"""
        rows = [ln.strip() for ln in output if ln.strip()]
        if lftp.UPLOAD_SENT_MARK not in rows:
            return False
        after = rows[len(rows) - 1 - rows[::-1].index(lftp.UPLOAD_SENT_MARK) + 1:]
        return bool(after) and all(ln.startswith("du: ") and "no such file" in ln.lower()
                                   for ln in after)

    @staticmethod
    def _short_upload(job: Job, output: list[str]) -> str:
        """'' if the size the server reported for a single-file upload (`du
        -b`, lftp.uploaded_size) is the file's size here, or wasn't reported;
        'less' or 'more' otherwise."""
        got = lftp.uploaded_size("\n".join(output), job.remote_path)
        st = _lstat(Path(job.local_source))
        if got is None or st is None or got == st.st_size:
            return ""
        log.warning("job %s: the server has %d bytes, this computer %d", job.id, got, st.st_size)
        return "less" if got < st.st_size else "more"

    # ---- polling -------------------------------------------------------
    def _background_scan(self, job: Job, target: Path, now: float):
        """For a download to a network share: the result of the measurement
        started earlier, once it has finished, else None; and the next one
        started every few seconds, one at a time.  Nothing here waits."""
        got = None
        running = self._scans.get(job.id)
        if running is not None and running.done:
            del self._scans[job.id]
            if running.target == target:
                got = running.result
        if job.id not in self._scans and now >= self._next_scan.get(job.id, 0.0):
            self._scans[job.id] = BackgroundScan(target, job.is_dir, self._last_measured(job))
            self._next_scan[job.id] = now + BIG_TREE_SCAN_S
        return got

    @staticmethod
    def _last_measured(job: Job) -> dict[str, int] | None:
        """scan_payload's `last` for a running download."""
        if job.segments == 1:
            return None
        return dict(job.file_done) if job.is_dir else {"": job.done_bytes}

    def _file_speeds(self, job: Job, per_file: dict[str, int], busy: set[str],
                     now: float) -> dict[str, float]:
        """Each file's own speed, from this measurement of the folder and the
        last: for the files lftp is writing (a status file beside them) or
        that grew since.  A file that wasn't there last time got its bytes
        since then; one already there when this run started is timed from
        the second measurement on (its bytes came from an earlier run)."""
        meters = self._file_meters.get(job.id, {})
        before = self._file_scan_at.get(job.id)
        old = job.file_done
        kept: dict[str, RateMeter] = {}
        speeds: dict[str, float] = {}
        for path, done in per_file.items():
            if path not in busy and old.get(path) == done:
                continue                                  # not being written
            meter = meters.get(path)
            if meter is None:
                meter = RateMeter()
                if before is not None and path not in old:
                    meter.update(0, before)               # new since the last look
            speeds[path] = meter.update(done, now)
            kept[path] = meter
        self._file_meters[job.id] = kept
        self._file_scan_at[job.id] = now
        return speeds

    def _end_file_speeds(self, job: Job) -> None:
        """The folder's files are no longer being written by this run."""
        self._file_meters.pop(job.id, None)
        self._file_scan_at.pop(job.id, None)
        job.file_speed = {}

    def _poll_running(self) -> None:
        now = time.monotonic()
        for job in list(self.jobs):
            if job.phase is not Phase.DOWNLOADING:
                continue
            if job.is_upload:
                self._poll_upload(job, now)
                continue
            proc = self._procs.get(job.id)
            target = job.staged_payload
            # One pass gives both the bytes on disk and lftp's status files.
            # A download of thousands of files is measured every few seconds.
            scan = None
            read = None                    # status files read by a BackgroundScan
            if job.id in self._slow_fs:
                got = self._background_scan(job, target, now)
                if got is not None:
                    scan, read = got
            elif now >= self._next_scan.get(job.id, 0.0):
                scan = scan_payload(target, job.is_dir, self._last_measured(job))
                slow = scan.files > BIG_TREE_FILES
                self._next_scan[job.id] = now + (BIG_TREE_SCAN_S if slow else 0.0)
            if scan is not None:
                if job.is_dir:
                    job.file_speed = self._file_speeds(job, scan.per_file, scan.busy, now)
                    job.file_done, job.file_busy = scan.per_file, scan.busy
                job.done_bytes = scan.done_bytes
                meter = self._meters.setdefault(job.id, RateMeter())
                job.speed = meter.update(job.done_bytes, now)
                job.eta = meter.eta(job.done_bytes, job.total_bytes)
                # Never fill the drive: stopped before it falls under its
                # floor, whatever is filling it.  (A network share answers
                # slowly and says so itself when it is full.)
                if proc is not None and job.id not in self._slow_fs:
                    short = self._low_space(job)
                    if short:
                        self._stop_short_of_space(job, short)
                        continue

            if proc is None:
                job.phase = Phase.PAUSED
                self._next_scan.pop(job.id, None)
                self._scans.pop(job.id, None)
                self.job_changed.emit(job.id)
                continue

            job.connections = self._connections(job, proc.pid)
            self._cap_log(job)
            if read is not None:
                save_resume_state(target, job.resume_dir, read)
            elif scan is not None:
                protect_resume_state(target, job.resume_dir, scan.status_files)
            code = proc.poll()
            if code is None:
                self.job_changed.emit(job.id)
                continue

            # lftp exited.
            self._procs.pop(job.id, None)
            lftp.process_ended(proc.pid)
            self._next_scan.pop(job.id, None)
            self._scans.pop(job.id, None)
            self._close_log(job.id)
            job.speed = 0.0
            job.eta = None
            job.connections = 0
            self._end_file_speeds(job)
            if job.id in self._listings:
                self._after_listing(job, code)
                continue

            skipped = (unsaveable_names(self._run_output(job), str(job.staged_payload))
                       if code == 1 and job.is_dir else [])
            self._log_starts.pop(job.id, None)
            if code == 0:
                self._after_download(job)
            elif skipped:
                log.warning("job %s: this drive can't store %d name(s) inside; done without them",
                            job.id, len(skipped))
                self._after_download(job, skipped)
            else:
                tail = self._log_tail(job)
                self._fail(job, f"lftp exited with status {code}. {tail}".strip())

    def _after_download(self, job: Job, skipped: list[str] | None = None) -> None:
        drop_resume_state(job.staged_payload, job.resume_dir)
        if skipped:
            job.note = _with_note(job.note, unsaveable_note(skipped))
        plan = lftp.clash_plan(self._clashes.pop(job.id, []))
        job.note = _with_note(job.note, clash_note(plan.fetched))
        job.note = _with_note(job.note, left_out_note(plan.left_out))
        key = self._folding.pop(job.id, None)
        if job.is_dir:
            # lftp names what is inside exactly as the server does; nothing
            # that could be misused stays (before the move, before Done).
            renamed = make_names_safe(job.staged_payload, key)
            if renamed:
                shown = "; ".join(f"\u201c{old}\u201d \u2192 \u201c{new}\u201d"
                                  for old, new in renamed[:3])
                more = f" and {len(renamed) - 3} more" if len(renamed) > 3 else ""
                many = len(renamed) > 1
                changed = (f"{len(renamed)} name{'s' if many else ''} inside had characters "
                           f"that could be misused, so {'they were' if many else 'it was'} "
                           f"changed: {shown}{more}.")
                job.note = _with_note(job.note, changed)
        if not job.use_staging:
            job.done_bytes = job.total_bytes or job.done_bytes
            self._succeed(job)
            return
        st = _lstat(job.staged_payload)
        if st is None:
            self._fail(job, f"lftp reported success but {job.staged_payload} is missing.")
            return
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
            self._fail(job, "The download isn't a plain file or folder, so it wasn't moved.")
            return

        job.phase = Phase.MOVING
        job.move_total = _tree_size(job.staged_payload)
        job.move_done = 0
        self.job_changed.emit(job.id)

        mover = MoveWorker(job, self)
        mover.finished.connect(self._on_mover_ended)    # QThread's own signal
        mover.finished.connect(mover.deleteLater)
        mover.progressed.connect(self._on_move_progress)
        mover.finished_ok.connect(self._on_move_done)
        mover.finished_error.connect(self._on_move_failed)
        self._movers[job.id] = mover
        mover.start()

    def _current_mover(self, job_id: str) -> bool:
        """Whether the signal being handled comes from the job's current
        mover (not one stopped earlier and still draining)."""
        sender = self.sender()
        return sender is None or self._movers.get(job_id) is sender

    def _on_move_progress(self, job_id: str, moved: int) -> None:
        job = self.find(job_id)
        if job is None or not self._current_mover(job_id):
            return
        job.move_done = moved
        self.job_changed.emit(job_id)

    def _on_move_done(self, job_id: str) -> None:
        mover = self.sender()
        job = self.find(job_id)
        if not self._current_mover(job_id):
            # A stopped mover that had in fact finished (a one-step rename
            # can't be stopped half-way): the download is complete at its
            # destination, whatever was pressed meanwhile.
            if job is not None and not job.phase.is_active:
                self._finish_move(job, mover)
            return
        self._movers.pop(job_id, None)
        if job is not None:
            self._finish_move(job, mover)

    def _finish_move(self, job: Job, mover) -> None:
        final = getattr(mover, "final_name", "") or job.local_name
        if final != job.local_name:
            why = ("this drive can't store some of the characters in "
                   f"\u201c{shown_name(job.local_name)}\u201d."
                   if _refused_there(job.local_name, final) else
                   f"something called \u201c{shown_name(job.local_name)}\u201d was already "
                   "in the folder.")
            job.note = _with_note(job.note, f"Saved as \u201c{shown_name(final)}\u201d: {why}")
            log.info("job %s: saved as %r", job.id, final)
            job.local_name = final
        inside = getattr(mover, "renamed_inside", None)
        if inside:
            job.note = _with_note(job.note, moved_names_note(inside))
            log.info("job %s: %d item(s) inside saved under new names on a drive that "
                     "ignores case", job.id, len(inside))
        job.move_done = job.move_total
        job.done_bytes = job.total_bytes or job.done_bytes
        self._succeed(job)

    def _on_move_failed(self, job_id: str, message: str) -> None:
        if not self._current_mover(job_id):
            return                          # a stopped mover's last word
        self._movers.pop(job_id, None)
        job = self.find(job_id)
        # Pausing or removing a download mid-move stops the mover, whose
        # "cancelled" report arrives afterwards; that isn't a failure.
        if job is not None and job.phase is Phase.MOVING:
            self._fail(job, message)

    def _on_mover_ended(self) -> None:
        """A mover's thread ended: if it was draining, its job may start again,
        and if its job was removed meanwhile, its staging folder goes now."""
        self._soon()                        # a place in the queue may be free
        mover = self.sender()
        job_id = getattr(mover, "job_id", None)
        if job_id is None or self._draining.get(job_id) is not mover:
            return
        del self._draining[job_id]
        if self.find(job_id) is None:
            remove_job_staging(getattr(mover, "staging_root", ""), job_id)

    # ---- outcomes ------------------------------------------------------
    def _succeed(self, job: Job) -> None:
        job.phase = Phase.DONE
        job.target = ""                     # the person's file from now on
        job.error = ""
        self.job_changed.emit(job.id)
        self.job_finished.emit(job.id, True, "")
        self._schedule_save()

    def _fail(self, job: Job, message: str) -> None:
        self._settle_target(job)
        job.phase = Phase.FAILED
        job.error = message
        job.speed = 0.0
        job.eta = None
        job.connections = 0
        self._end_file_speeds(job)
        log.warning("job %s failed: %r", job.id, message)
        self.job_changed.emit(job.id)
        self.job_finished.emit(job.id, False, message)
        self._schedule_save()

    def _log_tail(self, job: Job, lines: int = 3) -> str:
        """The last few lines of the job's log (only its end is read: a
        verbose log can run to tens of megabytes)."""
        if not job.log_path:
            return ""
        try:
            with open(job.log_path, "rb") as fh:
                size = fh.seek(0, os.SEEK_END)
                fh.seek(max(0, size - LOG_TAIL_BYTES))
                data = fh.read()
        except OSError:
            return ""
        rows = data.decode("utf-8", "replace").splitlines()
        if size > LOG_TAIL_BYTES:
            rows = rows[1:]                  # the first line was cut part-way
        tail = [ln.strip() for ln in rows if ln.strip()][-lines:]
        return " | ".join(tail)

    def _cap_log(self, job: Job) -> None:
        """Keep a running job's log under LOG_MAX_BYTES (verbose logging writes a lot):
        past it, only its last LOG_KEEP_BYTES stay.  lftp appends (O_APPEND),
        so it carries on at the new end.  An upload's mark that its target is
        its own is kept."""
        handle = self._logs.get(job.id)
        if handle is None:
            return
        try:
            fd = handle.fileno()
            if os.fstat(fd).st_size <= LOG_MAX_BYTES:
                return
            handle.flush()
            rfd = os.open(LOG_DIR / f"{job.id}.log", _NOFOLLOW_READ)   # ours is write-only
            with os.fdopen(rfd, "rb") as fh:
                data = fh.read()
        except (OSError, ValueError):
            return
        cut = data.find(b"\n", max(0, len(data) - LOG_KEEP_BYTES))
        if cut < 0:
            return
        head, tail = data[:cut + 1], data[cut + 1:]
        keep = [b"[earlier lines were removed to keep this log small]\n"]
        started = lftp.started_mark(head.splitlines())
        if started is not None:
            keep.append(f"{lftp.UPLOAD_STARTED_MARK} {started}".rstrip().encode() + b"\n")
        try:
            os.ftruncate(fd, 0)
            os.write(fd, b"".join(keep) + tail)          # O_APPEND: at the (new) end
        except OSError as exc:
            log.debug("could not trim the log of job %s: %s", job.id, exc)
            return
        if job.id in self._log_starts:
            self._log_starts[job.id] = 0

    def _close_log(self, job_id: str) -> None:
        pipe = self._pipes.pop(job_id, None)
        if pipe is not None:            # lftp has ended: let its last lines in
            pipe.finish()
        handle = self._logs.pop(job_id, None)
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass

    @staticmethod
    def _delete_log(job: Job) -> None:
        """Delete a job's log.  Only files in the app's own log folders: the
        path saved in the queue is never trusted beyond that."""
        candidates = {LOG_DIR / f"{job.id}.log"}
        if job.log_path:
            saved = Path(job.log_path)
            if saved.parent in (LOG_DIR, LEGACY_LOG_DIR):
                candidates.add(saved)
        for path in candidates:
            if _is_regular(path):
                try:
                    path.unlink()
                except OSError as exc:
                    log.warning("could not delete %s: %s", path, exc)

    # ---- persistence ---------------------------------------------------
    def _schedule_save(self) -> None:
        self._save_timer.start()

    def _queue_text(self) -> str:
        data = {"version": 1, "jobs": [j.to_dict() for j in self.jobs]}
        if self._unread_ids:
            data["unread"] = sorted(self._unread_ids)
        return json.dumps(data, indent=2)

    def save(self) -> None:
        """Write the queue now, on this thread (changes made through the
        manager are saved by themselves, SAVE_DELAY_MS later, on the writer's
        thread)."""
        self._save_timer.stop()
        self._writer.write_now(self._queue_text())

    def _save_soon(self) -> None:
        """The save timer: the state is taken here, written off this thread."""
        self._writer.submit(self._queue_text())

    def _keep_bad_queue(self) -> None:
        """Keep a copy of a queue file that couldn't be read in full, as
        queue.json.bad, before the next save replaces it."""
        try:
            shutil.copyfile(QUEUE_FILE, QUEUE_FILE.with_name(QUEUE_FILE.name + ".bad"))
            os.chmod(QUEUE_FILE.with_name(QUEUE_FILE.name + ".bad"), 0o600)
        except OSError as exc:
            log.warning("could not keep a copy of the queue file: %s", exc)

    def load(self, *, background: bool = False) -> None:
        """Read the saved queue.  An entry that can't be read is left out
        (and the file kept as queue.json.bad); a file that can't be read at
        all leaves the queue empty.  Neither stops the app starting.

        Anything that was under way or waiting comes back paused, except
        when a set time to start at is kept (Settings.scheduled_start): what
        was waiting for it waits again, and if the time passed while the app
        was closed, the set time is cleared and it starts now."""
        self._stop_recovery()
        waited = self._load_queue(background)
        when = self.start_at
        if when is None:
            if self.settings.scheduled_start:
                self.settings.scheduled_start = 0.0     # not a time: forget it
            return
        if when <= self.now():
            log.info("the set time passed while the app was closed: starting what waited (%d)",
                     len(waited))
            self._clear_schedule()
        for job_id in waited:
            self.enqueue_again(job_id)    # measured again first if it's an upload
        self._reword_waiting()            # "Starts at 23:00" from the start

    def _stop_recovery(self) -> None:
        if self._recovery is not None:
            self._recovery.stopped.set()
            self._recovery = None
        self._restoring.clear()

    def _recovered(self, source: _Recovery, job_id: str, done: int) -> None:
        if source is not self._recovery:
            return
        job = self._restoring.pop(job_id, None)
        if job is not None:
            if job.done_bytes != done:
                job.done_bytes = done
                self.job_changed.emit(job_id)
            if job.phase is Phase.QUEUED:
                self._soon()
        if not self._restoring:
            self._stop_recovery()

    def _load_queue(self, background: bool = False) -> list[str]:
        """load()'s reading of the queue file.  Returns the ids of the jobs
        that were waiting (or getting ready) when it was saved."""
        if not QUEUE_FILE.exists():
            self._housekeeping()
            return []
        try:
            payload = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
            entries = payload["jobs"] if isinstance(payload, dict) else None
            if not isinstance(entries, list):
                raise ValueError("no list of jobs")
        except (OSError, ValueError, KeyError, RecursionError) as exc:
            log.warning("could not read queue: %s", exc)
            self._keep_bad_queue()
            self._unread_ids |= self._ids_on_disk()
            return []
        unread = payload.get("unread")
        if isinstance(unread, list):
            self._unread_ids.update(i for i in unread if isinstance(i, str) and _ID.match(i))
        jobs: list[Job] = []
        waited: list[str] = []
        for raw in entries:
            try:
                job = Job.from_dict(raw)
            except (ValueError, TypeError) as exc:
                log.warning("left out a queue entry that can't be read: %s", exc)
                self._unread_ids |= {_entry_id(raw)} if _entry_id(raw) else self._ids_on_disk()
                continue
            if not (isinstance(raw, dict) and isinstance(raw.get("host"), str)):
                job.set_server(self.settings)    # saved before jobs knew their server
            if raw.get("phase") in (Phase.QUEUED.value, Phase.SIZING.value) \
                    and job.phase is Phase.PAUSED:
                waited.append(job.id)
            jobs.append(job)
        if len(jobs) != len(entries):
            self._keep_bad_queue()
        self.jobs = jobs
        for job in self.jobs:
            # Logs moved from where older versions kept them.
            if job.log_path and Path(job.log_path).parent != LOG_DIR:
                moved = LOG_DIR / Path(job.log_path).name
                if moved.exists():
                    job.log_path = str(moved)
            # Recover progress already on disk, so a job shows where it really
            # got to before it is resumed.  Cancelled and failed jobs keep their
            # partial data too (Resume / Retry continue from it), so they are
            # included.  (An upload's progress is on the server: it keeps the
            # figure it had, and nothing on this computer is looked at.)
            if job.phase is not Phase.DONE and not job.is_upload:
                if background:
                    self._restoring[job.id] = job
                else:
                    job.done_bytes = scan_payload(job.staged_payload).done_bytes
        if self._restoring:
            self._recovery = _Recovery()
            self._recovery.measured.connect(self._recovered, Qt.ConnectionType.QueuedConnection)
            self._recovery.start(self._restoring)
        self._housekeeping()
        self.jobs_reset.emit()
        return waited

    def _ids_on_disk(self) -> set[str]:
        """Every job that has something in the staging folder or among the
        resume copies: when part of the queue can't be read, any may be its."""
        found: set[str] = set()
        for folder in (self.settings.staging_dir, RESUME_DIR):
            try:
                found.update(name for name in os.listdir(folder) if _ID.match(name))
            except OSError:
                pass
        return found

    def _housekeeping(self) -> None:
        """At startup: prune job logs older than LOG_MAX_AGE (except those of
        jobs still listed), resume-state copies of jobs no longer listed, and
        their folders in the staging area.  A folder listing left by a run
        that ended without cleaning up (_start_listing) goes too: nothing is
        being listed yet."""
        keep = {j.id for j in self.jobs} | self._unread_ids
        prune_staging(Path(self.settings.staging_dir), keep)
        cutoff = time.time() - LOG_MAX_AGE
        try:
            with os.scandir(LOG_DIR) as entries:
                for entry in entries:
                    if entry.name.endswith(CONTENTS_SUFFIX) \
                            and entry.name[:-len(CONTENTS_SUFFIX)] not in keep:
                        try:
                            if entry.is_file(follow_symlinks=False):
                                os.unlink(entry.path)
                        except OSError:
                            pass
                        continue
                    if entry.name.endswith(".list") and _ID.match(entry.name[:-5]):
                        try:
                            if entry.is_file(follow_symlinks=False):
                                os.unlink(entry.path)
                        except OSError:
                            pass
                        continue
                    if not entry.name.endswith(".log") or entry.name[:-4] in keep:
                        continue
                    try:
                        if entry.is_file(follow_symlinks=False) \
                                and entry.stat(follow_symlinks=False).st_mtime < cutoff:
                            os.unlink(entry.path)
                    except OSError:
                        pass
        except OSError:
            pass
        try:
            with os.scandir(RESUME_DIR) as entries:
                stale = [Path(e.path) for e in entries
                         if e.name not in keep and e.is_dir(follow_symlinks=False)]
        except OSError:
            stale = []
        for folder in stale:
            remove_resume_backups(folder)

    def shutdown(self) -> None:
        self._stop_recovery()
        self._timer.stop()
        self._soon_timer.stop()
        if self._sizer is not None:
            self._sizer.stop()
        for job_id in list(self._movers):
            self._stop_mover(job_id)
        # The only place a mover is waited for: it ends at its next chunk.
        for mover in list(self._draining.values()):
            mover.wait()
        self._draining.clear()
        for job_id in list(self._procs):
            self._kill(job_id)
        for job in self.jobs:
            if job.phase.is_active:
                job.phase = Phase.PAUSED
        self.save()
