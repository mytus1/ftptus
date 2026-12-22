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

from . import fsinfo, kiofuse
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
    answers: bool = True  # False: a drive or share that isn't answering (free is 0)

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
                 free=free_bytes(p), needs_staging=needs_staging(p),
                 answers=fsinfo.not_answering(p) is None)


def _user() -> str:
    try:
        return getpass.getuser()
    except (OSError, KeyError):
        return ""


def _extra_drives() -> list[str]:
    """Mounted drives a person would save to: /run/media/<user>/*, /mnt/*."""
    user = _user()
    user_media = f"/run/media/{user}/" if user else None
    drives = []
    for target in (m.target for m in mounts()):
        if ((user_media and target.startswith(user_media)) or target.startswith("/mnt/")
                or _is_mac_volume(target)) \
                and (fsinfo.is_writable(target) or fsinfo.not_answering(target)):
            drives.append(target)
    return sorted(set(drives))


def _is_mac_volume(target: str) -> bool:
    """A drive under /Volumes on macOS (never true on Linux)."""
    if sys.platform != "darwin":
        return False
    from .macos.mounts import is_volume
    return is_volume(target, mounted=True)


def _exists(path: str) -> bool:
    return fsinfo.is_folder(path) or fsinfo.not_answering(path) is not None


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
    """Is `path` on a drive or share of its own, mounted at its drive_root or
    anywhere below it (/mnt/nas/media), or reached through a link?"""
    root = drive_root(path)
    if root is None:
        return True
    targets = {m.target for m in fsinfo.current_mounts() if m.fstype != "autofs"}
    folder = os.path.normpath(path)
    while folder != os.path.dirname(root) and folder != "/":
        if folder in targets:
            return True
        folder = os.path.dirname(folder)
    here = fsinfo.mount_of(path)
    return here is not None and here.fstype != "autofs" \
        and here != fsinfo.mount_of(os.path.dirname(root))


def drive_root(path: str | os.PathLike) -> str | None:
    """The mount point a removable/extra drive would have, from the path alone:
    /run/media/<user>/<name>, /media/<name>, /media/<user>/<name> for this
    user, or /mnt/<name>.  None otherwise."""
    parts = Path(path).expanduser().parts
    if sys.platform == "darwin":
        from .macos.mounts import drive_root as mac_drive_root
        return mac_drive_root(parts)
    if len(parts) >= 5 and parts[1:3] == ("run", "media"):
        return str(Path(*parts[:5]))
    if len(parts) >= 3 and parts[1] == "media" and parts[2] == _user():
        return str(Path(*parts[:4])) if len(parts) >= 4 else None
    if len(parts) >= 3 and parts[1] in ("media", "mnt"):
        return str(Path(*parts[:3]))
    return None


FSTAB = "/etc/fstab"


def _fstab_mount(path: str, root: str) -> str:
    """The deepest mount point /etc/fstab lists at `root` or below it that
    holds `path`: a drive that belongs there, mounted or not.  "" if none."""
    try:
        with open(FSTAB, "rb") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return ""
    path, best = os.path.normpath(path), ""
    for line in lines:
        fields = line.split()
        if len(fields) < 3 or fields[0].startswith(b"#") or not fields[1].startswith(b"/"):
            continue
        target = os.path.normpath(fsinfo._unescape(fields[1]))
        if (target == root or target.startswith(root + "/")) and len(target) > len(best) \
                and (path == target or path.startswith(target + "/")):
            best = target
    return best


def not_answering(path: str | os.PathLike) -> str:
    """The drive's name if `path` is on one that is mounted but isn't
    answering (a network share whose server has gone), else ''."""
    path = os.path.expanduser(path)
    mount = fsinfo.not_answering(path)
    if mount is None:
        return ""
    return kiofuse.share_name(path) or os.path.basename(mount.target.rstrip("/")) \
        or "This computer"


def missing_drive(path: str | os.PathLike) -> str:
    """The drive's name if nothing can be saved to `path` because its drive
    isn't there, else ''.  Not there: it isn't plugged in (or mounted), so
    that writing would fill the disk its empty mount point is on; or it isn't
    answering (not_answering() tells).  A share opened through kio-fuse at an
    earlier login, not open again yet, counts as one (its name).

    With nothing mounted, an ordinary folder (/mnt/data on the main disk) is
    told from a mount point by /etc/fstab, and by there being something in it."""
    path = os.path.expanduser(path)
    if kiofuse.is_stale(path) and kiofuse.translate(path) == path:
        return kiofuse.share_name(path)
    silent = not_answering(path)
    if silent:
        return silent
    root = drive_root(path)
    if root is None or _is_mounted(path):
        return ""
    listed = _fstab_mount(path, root)
    if listed:
        return os.path.basename(listed)
    return os.path.basename(root) if fsinfo.is_empty_or_gone(root) else ""
