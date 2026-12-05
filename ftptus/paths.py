"""Where the app keeps its own files, following the XDG base directory spec.

  settings      $XDG_CONFIG_HOME/ftptus/settings.json
  queue, logs   $XDG_STATE_HOME/ftptus/{queue.json,logs/}
  staging, resume-state backups
                $XDG_CACHE_HOME/ftptus/{staging,resume}/

The app's own folders are private to the owner (0700) and its files are
written owner-only (0600): the queue and logs name what is being downloaded.
"""
from __future__ import annotations

import logging
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

from . import APP_NAME, APP_TITLE

log = logging.getLogger(__name__)


def _xdg(var: str, default: Path) -> Path:
    raw = os.environ.get(var, "")
    # The spec: a relative value is invalid and must be ignored.
    return Path(raw) if raw and os.path.isabs(raw) else default


HOME = Path.home()

# FTPTUS_HOME moves only this app's own files (settings, queue,
# logs, default staging) somewhere else, e.g. for a test run or a portable
# install.  Redirecting XDG_CONFIG_HOME instead would also hide the desktop's
# kdeglobals from KDE's theme plugin, and the app would no longer look like it
# does in normal use.
_OVERRIDE = os.environ.get("FTPTUS_HOME")
if _OVERRIDE:
    _BASE = Path(_OVERRIDE).expanduser()
    CONFIG_DIR = _BASE / "config"
    CACHE_DIR = _BASE / "cache"
    STATE_DIR = _BASE / "state"
elif sys.platform == "darwin":
    # macOS's own places (inventory item 2): settings, queue and logs in
    # Application Support, staging and resume backups in Caches.
    CONFIG_DIR = HOME / "Library" / "Application Support" / APP_TITLE
    CACHE_DIR = HOME / "Library" / "Caches" / APP_TITLE
    STATE_DIR = CONFIG_DIR / "state"
else:
    CONFIG_DIR = _xdg("XDG_CONFIG_HOME", HOME / ".config") / APP_NAME
    CACHE_DIR = _xdg("XDG_CACHE_HOME", HOME / ".cache") / APP_NAME
    STATE_DIR = _xdg("XDG_STATE_HOME", HOME / ".local" / "state") / APP_NAME

SETTINGS_FILE = CONFIG_DIR / "settings.json"
QUEUE_FILE = STATE_DIR / "queue.json"
LOG_DIR = STATE_DIR / "logs"
DEFAULT_STAGING = CACHE_DIR / "staging"
# Copies of lftp's segmented-download state, one folder per job (see jobs.py).
RESUME_DIR = CACHE_DIR / "resume"

# Where older versions kept things.  The queue and logs are moved once by
# ensure_dirs(); SCRIPT_DIR held lftp scripts (with the password in them) and
# is only ever emptied: JobManager deletes any *.lftp left there.
LEGACY_QUEUE_FILE = CONFIG_DIR / "queue.json"
LEGACY_LOG_DIR = CACHE_DIR / "logs"
SCRIPT_DIR = CACHE_DIR / "scripts"


def default_downloads_dir() -> Path:
    """The desktop's Downloads folder (XDG user dirs, via Qt), else ~/Downloads."""
    try:
        from PySide6.QtCore import QStandardPaths
        found = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
    except ImportError:
        found = ""
    return Path(found) if found and os.path.isabs(found) else HOME / "Downloads"


def make_private_dir(path: Path) -> None:
    """Create `path` (and parents) and make it owner-only.  Raises OSError if
    it cannot be created; a mode that cannot be tightened is only logged."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        log.warning("could not check %s: %s", path, exc)
        return
    try:
        st = os.fstat(fd)
        if st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) != 0o700:
            os.fchmod(fd, 0o700)
    except OSError as exc:
        log.warning("could not make %s private: %s", path, exc)
    finally:
        os.close(fd)


def fsync_dir(path: Path) -> None:
    """Make a rename or unlink in `path` durable.  Some filesystems (FAT,
    exFAT, FUSE) refuse to sync a directory; that is not an error."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def write_private_file(path: Path, text: str) -> None:
    """Replace `path` with `text` atomically, owner read/write only.

    A unique temporary file in the same folder (never a fixed name, which two
    running copies of the app would fight over), fsync'd, then renamed over
    the target.  Raises OSError.
    """
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    fsync_dir(path.parent)


def _is_regular(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _move_if_absent(src: Path, dst: Path) -> None:
    """Move an old file to its new home unless one is already there."""
    if not _is_regular(src) or os.path.lexists(dst):
        return
    try:
        shutil.move(src, dst)
        os.chmod(dst, 0o600)
        log.info("moved %s to %s", src, dst)
    except OSError as exc:
        log.warning("could not move %s to %s: %s", src, dst, exc)


_migrated = False


def _migrate_once() -> None:
    """Move the queue and logs from where older versions kept them."""
    global _migrated
    if _migrated:
        return
    _migrated = True
    if LEGACY_QUEUE_FILE != QUEUE_FILE:
        _move_if_absent(LEGACY_QUEUE_FILE, QUEUE_FILE)
    if LEGACY_LOG_DIR == LOG_DIR:
        return
    try:
        with os.scandir(LEGACY_LOG_DIR) as entries:
            old_logs = [Path(e.path) for e in entries
                        if e.name.endswith(".log") and e.is_file(follow_symlinks=False)]
    except OSError:
        return                       # nothing there (the usual case)
    for old in old_logs:
        _move_if_absent(old, LOG_DIR / old.name)
    try:
        LEGACY_LOG_DIR.rmdir()
    except OSError:
        pass


def ensure_dirs() -> None:
    """Create the app's private folders, and move files left by older versions."""
    for d in (CONFIG_DIR, CACHE_DIR, STATE_DIR, LOG_DIR):
        make_private_dir(d)
    _migrate_once()
