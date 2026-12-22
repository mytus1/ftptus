"""The mount table and drives on macOS.

fsinfo.mounts() reads /proc/self/mountinfo on Linux; here the table comes
from psutil.disk_partitions(all=True) (getfsstat underneath).  Drives live
under /Volumes: the boot volume shows up there too, as a link to "/", and is
left out.

Staging and read-only decisions use the shared fsinfo helpers.
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)

try:
    import psutil
except ImportError:
    psutil = None                         # type: ignore[assignment]

VOLUMES = "/Volumes/"
# Filesystems good for the staging area (fsinfo.LINUX_FSTYPES on Linux).
MAC_FSTYPES = frozenset({"apfs", "hfs"})
# Network shares are downloaded through the staging area on a Mac too: lftp's
# many writes at scattered offsets crawl over macOS's SMB client (seen with
# SFTP to an SMB share, 2026-12-05), and a stat of the file being written
# waits for the share.  The move then copies each file across in one pass.
MAC_NETWORK_STAGED = frozenset({"smbfs", "nfs", "afpfs", "webdav"})


def mount_table() -> list[tuple[str, str, str]]:
    """(mount point, filesystem type, device) for every mount, or [] when
    it can't be read."""
    if psutil is None:
        return []
    try:
        parts = psutil.disk_partitions(all=True)
    except (OSError, RuntimeError) as exc:
        log.warning("could not read the mount table: %s", exc)
        return []
    return [(os.path.normpath(p.mountpoint), p.fstype.lower(), p.device)
            for p in parts if p.mountpoint and os.path.isabs(p.mountpoint)]


def is_volume(path: str, mounted: bool = False) -> bool:
    """A drive at /Volumes/<name> that is not the boot volume.  `mounted`: it
    is in the mount table, so it can't be the boot volume's link to "/", and
    isn't looked at (a share that isn't answering would never return)."""
    name = path[len(VOLUMES):].strip("/") if path.startswith(VOLUMES) else ""
    if not name or "/" in name:
        return False
    return mounted or os.path.realpath(path) != "/"


def drive_root(parts: tuple[str, ...]) -> str | None:
    """/Volumes/<name> for a path under it, from the path alone."""
    if len(parts) >= 3 and parts[:2] == ("/", "Volumes") and parts[2] not in ("", ".", ".."):
        return os.path.join(*parts[:3])
    return None
