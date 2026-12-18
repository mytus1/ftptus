"""Friendly names for where downloads go: 'Downloads', 'Media', 'This computer'.

The main window never shows mount points or filesystem types; it talks about
drives by the name the person gave them.
"""
from __future__ import annotations

import getpass
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from . import kiofuse
from .fsinfo import free_bytes, mount_point, mounts, needs_staging
from .paths import default_downloads_dir

HOME = Path.home()
# The desktop's Downloads folder (XDG user dirs), ~/Downloads if none is set.
DOWNLOADS = default_downloads_dir()

# Mount points that are part of "this computer" rather than a separate drive.
_SYSTEM_MOUNTS = {"/", "/home", "/var", "/usr", "/opt", "/srv"}


@dataclass(frozen=True)
class Place:
    path: str
    label: str            # what to call the folder: "Downloads", "TV Shows", "/home/user"
    drive: str            # what to call the drive: "This computer", "Media"
    kind: str             # "downloads" | "home" | "drive" | "folder"
    free: int             # bytes free on that drive
    needs_staging: bool   # NTFS/exFAT/FAT: prepared on this computer first

    @property
    def title(self) -> str:
        """One-line name: 'Downloads', 'Media', 'Media › TV Shows'."""
        if self.kind == "drive" or self.label == self.drive:
            return self.drive
        if self.drive == "This computer":
            return self.label
        return f"{self.drive} › {self.label}"


def _mount(path: str | os.PathLike) -> str:
    """The drive's own folder: its mount point, or a share's folder."""
    return kiofuse.share_root(path) or mount_point(path)


def drive_name(path: str | os.PathLike) -> str:
    if kiofuse.is_kiofuse(path):
        return kiofuse.share_name(path)        # the share's name, as Dolphin shows it
    mount = mount_point(path)
    if mount in _SYSTEM_MOUNTS:
        return "This computer"
    return os.path.basename(mount.rstrip("/")) or "This computer"


def describe(path: str | os.PathLike) -> Place:
    p = Path(path).expanduser()
    drive = drive_name(p)
    mount = _mount(p)
    if p == DOWNLOADS:
        kind, label = "downloads", "Downloads"
    elif p == HOME:
        kind, label = "home", str(p)          # its real path, never a made-up name
    elif str(p).rstrip("/") == mount.rstrip("/") and drive != "This computer":
        kind, label = "drive", drive
    else:
        kind, label = "folder", p.name or str(p)
    return Place(path=str(p), label=label, drive=drive, kind=kind,
                 free=free_bytes(p), needs_staging=needs_staging(p))


def _extra_drives() -> list[str]:
    """Mounted drives a person would save to: /run/media/<user>/*, /mnt/*."""
    try:
        user = getpass.getuser()
    except (OSError, KeyError):
        user = ""
    user_media = f"/run/media/{user}/" if user else None
    drives = []
    for target in (m.target for m in mounts()):
        if ((user_media and target.startswith(user_media)) or target.startswith("/mnt/")
                or _is_mac_volume(target)) and os.access(target, os.W_OK):
            drives.append(target)
    return sorted(set(drives))


def _is_mac_volume(target: str) -> bool:
    """A drive under /Volumes on macOS (never true on Linux)."""
    if sys.platform != "darwin":
        return False
    from .macos.mounts import is_volume
    return is_volume(target)


def _exists(path: str) -> bool:
    return Path(path).exists()


def known_places(recent: list[str] | None = None) -> list[Place]:
    """Downloads, then other drives, then recent folders not already listed."""
    seen: set[str] = set()
    places: list[Place] = []
    for path in [str(DOWNLOADS), *_extra_drives(), *(recent or [])]:
        norm = str(Path(path).expanduser()).rstrip("/") or "/"
        if norm in seen or not _exists(norm):
            continue
        seen.add(norm)
        places.append(describe(norm))
    return places


def _is_mounted(path: str) -> bool:
    return os.path.ismount(path)


def drive_root(path: str | os.PathLike) -> str | None:
    """The mount point a removable/extra drive would have, from the path alone:
    /run/media/<user>/<name>, /media/<name> or /mnt/<name>.  None otherwise."""
    parts = Path(path).expanduser().parts
    if sys.platform == "darwin":
        from .macos.mounts import drive_root as mac_drive_root
        return mac_drive_root(parts)
    if len(parts) >= 5 and parts[1:3] == ("run", "media"):
        return str(Path(*parts[:5]))
    if len(parts) >= 3 and parts[1] in ("media", "mnt"):
        return str(Path(*parts[:3]))
    return None


def missing_drive(path: str | os.PathLike) -> str:
    """The drive's name if `path` is on a drive that isn't plugged in, else ''.
    A share opened through kio-fuse at an earlier login, not open again yet,
    counts as one (its name)."""
    if kiofuse.is_stale(path) and kiofuse.translate(os.fspath(path)) == os.fspath(path):
        return kiofuse.share_name(path)
    root = drive_root(path)
    if root is None or _is_mounted(root):
        return ""
    return os.path.basename(root)
