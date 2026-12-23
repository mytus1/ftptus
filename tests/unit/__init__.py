"""Offline unit tests for FTPtus (standard library only).

Run from the repository root:

    python -m unittest discover -s tests/unit -t .

Add -v for one line per test, or -W error to turn warnings into errors.  The
same files also run under pytest (python -m pytest tests/unit) without changes.

Everything here is hermetic: no network, no lftp/ssh/rclone, no real drives or
mounts, and nothing is read from or written to the user's own files.  Each
test makes its own tempfile.TemporaryDirectory(); filesystem types, free space
and mount points are faked with unittest.mock.  The one exception is
test_lftp_ftp_live.py, which runs the real lftp against FTP servers it starts
on 127.0.0.1 (with HOME pointed at an empty folder), and skips itself unless
python-pyftpdlib and python-pyopenssl are installed.

This package's __init__ runs before any test module is imported, so it is
where the app's file locations are pointed at a throwaway sandbox:
ftptus.paths reads FTPTUS_HOME once, at import time.
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:          # bare `pytest` does not add the repo root
    sys.path.insert(0, str(REPO))

# Always our own sandbox, even if the caller has the variable set: the tests
# must never write settings, queues, logs or scripts anywhere that matters.
SANDBOX = Path(tempfile.mkdtemp(prefix="ftptus-unit-"))
atexit.register(shutil.rmtree, SANDBOX, ignore_errors=True)
os.environ["FTPTUS_HOME"] = str(SANDBOX)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ftptus import paths as _paths  # noqa: E402

# If something imported the app before this package (e.g. another test tree
# in the same pytest run), its paths may point at the real config directory.
# Refuse to run rather than touch the user's files.
if not _paths.CONFIG_DIR.is_relative_to(SANDBOX):
    raise RuntimeError(
        "ftptus.paths was imported before tests.unit set "
        f"FTPTUS_HOME (CONFIG_DIR={_paths.CONFIG_DIR}); "
        "run this suite in its own process."
    )

# The tests' made-up home is /home/user.  On a Mac /home belongs to the
# automounter, which never answers for it: taken out of the table here.
if sys.platform == "darwin":
    from ftptus.macos import mounts as _mounts  # noqa: E402

    def _without_automounts(table=_mounts.mount_table):
        return [row for row in table() if row[1] != "autofs"]
    _mounts.mount_table = _without_automounts


# Tests that feed Linux's own interfaces (/proc, mountinfo, secret-tool,
# notify-send, the XDG trash, Linux wording) run on Linux only; macOS has its
# own tests for the code that stands in for them (test_macos.py).
import unittest  # noqa: E402

IS_LINUX = sys.platform.startswith("linux")
linux_only = unittest.skipUnless(IS_LINUX, "tests Linux's own interfaces")


def takes_undecodable_names(folder: Path | str) -> bool:
    """Whether the filesystem holding `folder` stores a file name that isn't
    valid UTF-8 (Linux filesystems do; APFS refuses with EILSEQ)."""
    probe = os.path.join(os.fsencode(folder), b"probe-\xff")
    try:
        fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        return False
    os.close(fd)
    os.unlink(probe)
    return True


def tells_capitals_apart(folder: Path | str) -> bool:
    """Whether the filesystem holding `folder` keeps "a" and "A" as two names
    (Linux filesystems do; APFS by default doesn't)."""
    lower = os.path.join(folder, "probe-case")
    fd = os.open(lower, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    try:
        return not os.path.exists(os.path.join(folder, "PROBE-CASE"))
    finally:
        os.unlink(lower)
