"""The mount table and drives on macOS (inventory items 12, 13; a first cut).

fsinfo.mounts() reads /proc/self/mountinfo on Linux; here the table comes
from psutil.disk_partitions(all=True) (getfsstat underneath).  Drives live
under /Volumes: the boot volume shows up there too, as a link to "/", and is
left out.

Not done yet (Phase 2): measuring whether exFAT needs staging on macOS,
read-only NTFS, F_FULLFSYNC, case-insensitive name clashes, folder
permission (TCC) advice.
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
    return [(p.mountpoint, p.fstype, p.device) for p in parts]


def is_volume(path: str) -> bool:
    """A drive at /Volumes/<name> that is not the boot volume."""
    name = path[len(VOLUMES):].strip("/") if path.startswith(VOLUMES) else ""
    if not name or "/" in name:
        return False
    return os.path.realpath(path) != "/"


def drive_root(parts: tuple[str, ...]) -> str | None:
    """/Volumes/<name> for a path under it, from the path alone."""
    if len(parts) >= 3 and parts[1] == "Volumes":
        return os.path.join(*parts[:3])
    return None
