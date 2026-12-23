"""Offscreen preview harness: render any widget the way it looks on the desktop.

Nothing appears on screen, nothing touches the network, and nothing of the
real computer shows up: the home folder is a stand-in (/home/user), the app's
own files and Qt's config and caches go to a throwaway sandbox, and drives,
mounts and rclone are faked (install_fakes).  Breeze is loaded with the
Breeze Dark / Breeze Light colours (the app's own copy of KDE's colour
schemes, theme.breeze_palette), plus Breeze icons and Noto Sans 10, so
screenshots match the desktop closely.  set_theme() plays the desktop
switching theme; the app's own light/dark switch is theme.set_mode().

Screenshots go to $PREVIEW_OUT (default: ftptus-previews in the
system temp folder).

    from _harness import make_app, snap, fake_listing, fake_jobs
    app = make_app("dark")
    w = MyWidget(); snap(w, "my-widget-dark", size=(900, 500))
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
os.environ["QT_QPA_PLATFORM"] = "offscreen"

# What the environment said before the harness changed it, for a test that
# deliberately wants the real desktop (its theme lives in the real config).
ORIGINAL_ENV = {var: os.environ.get(var) for var in (
    "HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME")}

# The sandbox: the app's own files (FTPTUS_HOME) and, so no real
# desktop settings or caches are read or written, Qt's XDG folders too.
# Always a fresh temporary folder of our own, even when the caller has
# FTPTUS_HOME set: that may be a portable copy's real files, and the sandbox
# is deleted when the run ends.
SANDBOX = Path(tempfile.mkdtemp(prefix="ftptus-preview-"))
os.environ["FTPTUS_HOME"] = str(SANDBOX)
atexit.register(shutil.rmtree, SANDBOX, ignore_errors=True)
for _var, _sub in (("XDG_CONFIG_HOME", "config"), ("XDG_CACHE_HOME", "cache"),
                   ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state")):
    os.environ[_var] = str(SANDBOX / "xdg" / _sub)
    (SANDBOX / "xdg" / _sub).mkdir(parents=True, exist_ok=True)
# A stand-in home folder (it need not exist): sample paths and the app's
# "Downloads" read /home/user/…, never the real user's name.
os.environ["HOME"] = "/home/user"
HOME = Path("/home/user")

OUT = Path(os.environ.get("PREVIEW_OUT")
           or Path(tempfile.gettempdir()) / "ftptus-previews")
OUT.mkdir(parents=True, exist_ok=True)

from PySide6.QtCore import QEventLoop  # noqa: E402
from PySide6.QtGui import QColor, QFont, QIcon, QPalette  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

# Where KDE keeps the colour schemes the palettes below come from (kept for
# anything that wants to compare; nothing here reads them any more).
SCHEMES = {"dark": "/usr/share/color-schemes/BreezeDark.colors",
           "light": "/usr/share/color-schemes/BreezeLight.colors"}


def kde_palette(theme_name: str) -> QPalette:
    """Breeze Dark ("dark") or Breeze Light ("light"), as the desktop has it."""
    from ftptus.ui import theme
    return theme.breeze_palette(theme_name)


def desktop_font() -> QFont:
    """The desktop's own font: Noto Sans 10 on KDE.  On macOS, the system
    font (SF) at 13 points, which macOS draws 13 pixels high (72 dpi); the
    offscreen platform counts 96 dpi, so it is given in pixels."""
    if sys.platform == "darwin":
        # Offscreen Qt names the fixed-width system font "Monospace", which
        # macOS doesn't have (the real desktop names one it has).  Looking it
        # up once here, quietly, keeps Qt's one-time "missing font family"
        # notice out of the previews' own warning checks.
        from PySide6.QtCore import qInstallMessageHandler
        from PySide6.QtGui import QFontDatabase, QFontInfo
        previous = qInstallMessageHandler(lambda *_args: None)
        try:
            QFontInfo(QFontDatabase.systemFont(QFontDatabase.FixedFont)).family()
        finally:
            qInstallMessageHandler(previous)
        font = QFont(".AppleSystemUIFont")
        font.setPixelSize(13)
        return font
    return QFont("Noto Sans", 10)


# The layout checks' pixel figures were measured with Noto Sans 10, the KDE
# desktop's font.  Another font draws the same text wider or narrower, so
# checks about text room go by text_scale(): how wide this font draws the
# sample names (all of them, one line, spaces between) against Noto Sans 10,
# which drew them REFERENCE_PX wide (NotoSans-Regular from notofonts 2022,
# offscreen, 96 dpi).  Within REFERENCE_SLACK of it counts as the same font,
# so on KDE every check is exactly as it was measured.
REFERENCE_PX = 2013
REFERENCE_SLACK = 0.03


def reference_text() -> str:
    return " ".join(e.name for e in fake_listing(ROOT).entries)


def text_scale(metrics) -> float:
    """How much wider (> 1) or narrower (< 1) `metrics`' font draws text
    than Noto Sans 10: 1.0 for Noto Sans itself."""
    scale = metrics.horizontalAdvance(reference_text()) / REFERENCE_PX
    return 1.0 if abs(scale - 1.0) <= REFERENCE_SLACK else scale


def make_app(theme_name: str = "dark") -> QApplication:
    """One QApplication per process; call set_theme() to switch afterwards."""
    app = QApplication.instance() or QApplication(sys.argv)
    # The style the app uses: Breeze on KDE; on macOS Fusion with the app's
    # small proxy (ftptus/macos/style.py).
    if sys.platform == "darwin":
        from ftptus.macos import mounts
        from ftptus.macos.style import make_style
        # The made-up home is /home/user, and a Mac's automounter owns /home.
        table = mounts.mount_table
        mounts.mount_table = lambda: [row for row in table() if row[1] != "autofs"]
        app.setStyle(make_style())
    else:
        app.setStyle("breeze")
    app.setFont(desktop_font())
    set_theme(theme_name)
    return app


def set_theme(theme_name: str) -> None:
    from ftptus.ui import theme
    app = QApplication.instance()
    # Offscreen Qt only searches its built-in (light) icons; add the system
    # themes so dark previews get Breeze Dark's light icons, as on the desktop.
    if sys.platform == "darwin":
        # No icon themes on macOS: the app's own copy of Breeze, as it runs.
        from ftptus.macos import icons
        icons.install(dark=theme_name == "dark")
    else:
        if "/usr/share/icons" not in QIcon.themeSearchPaths():
            QIcon.setThemeSearchPaths([*QIcon.themeSearchPaths(), "/usr/share/icons"])
        QIcon.setThemeName("breeze-dark" if theme_name == "dark" else "breeze")
    app.setPalette(kde_palette(theme_name))
    theme.apply(app)


def pump(seconds: float = 0.3) -> None:
    from PySide6.QtCore import QEvent
    app = QApplication.instance()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents(QEventLoop.AllEvents, 30)
        # processEvents() alone never runs deleteLater(); without this,
        # "deleted" dialogs pile up hidden and react to theme switches.
        app.sendPostedEvents(None, QEvent.DeferredDelete)
        time.sleep(0.01)


def snap(widget: QWidget, name: str, size: tuple[int, int] | None = None,
         settle: float = 0.6) -> Path:
    """Show offscreen, let animations settle, save a PNG, return its path."""
    if size:
        widget.resize(*size)
    widget.show()
    pump(settle)
    path = OUT / f"{name}.png"
    widget.grab().save(str(path))
    return path


# ---- sample data ---------------------------------------------------------
# Neutral stand-ins, used by every preview: a server at HOST for USER whose
# start folder is ROOT, the Downloads folder, an external NTFS drive labelled
# "Media" and a second internal disk at /mnt/storage.
HOST, USER = "sftp.example.com", "user"
ROOT = "/home/user/downloads"
DOWNLOADS = str(HOME / "Downloads")
# Where a removable drive is mounted: the path alone names it (places.drive_root).
MEDIA = "/Volumes/Media" if sys.platform == "darwin" else "/run/media/user/Media"
MEDIA_TV = f"{MEDIA}/TV Shows"
STORAGE = "/mnt/storage"


def fake_listing(path: str = ROOT):
    """A realistic folder: folders and files, long names, varied sizes/dates."""
    from ftptus.sftp import Listing, RemoteEntry
    now = time.time()
    rows = [
        ("Quiet.Harbor.The.Series.S01.1080p.VMEO.WEB-DL.AAC2.0.x264-NoGrp", True, 0, 3600 * 5),
        ("Bramble 1080p [SUB]", True, 0, 86400 * 3),
        ("Music", True, 0, 86400 * 40),
        ("The Wanderers - Afterglow (2025) [WEB V0]", True, 0, 86400 * 200),
        ("Parakeets.2025.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv", False, 4_069_000_000, 3600 * 2),
        ("Blue.Coast.2010.1080p.BluRay.DTS.x264.GRP-01.mkv", False, 16_400_000_000, 86400),
        ("Orchard Games 11-08-2024 Rowing Finals 720p50_EN_Sportcast.mp4", False, 5_640_000_000, 86400 * 500),
        ("notes.txt", False, 1483, 600),
    ]
    entries = [RemoteEntry(n, f"{path.rstrip('/')}/{n}", d, s, now - age)
               for n, d, s, age in rows]
    entries.sort(key=lambda e: e.sort_key)
    return Listing(path=path.rstrip("/") or "/", entries=entries)


def fake_settings():
    from ftptus.config import Settings
    s = Settings()
    s.host, s.user, s.port = HOST, USER, 22
    s.recent_destinations = [DOWNLOADS, MEDIA_TV]
    s.last_destination = DOWNLOADS
    return s


def fake_jobs(manager) -> list:
    """One job in every state, with plausible numbers.  Stops the scheduler
    first so nothing is ever actually started."""
    from ftptus.jobs import Job, Phase
    manager._timer.stop()
    media = MEDIA_TV
    dl = DOWNLOADS
    specs = [
        ("Quiet.Harbor.The.Series.S01.1080p.VMEO.WEB-DL.AAC2.0.x264-NoGrp", True, media,
         Phase.DOWNLOADING, dict(total_bytes=6_228_676_078, done_bytes=2_412_000_000,
                                 speed=41_500_000, eta=92, connections=32, use_staging=True)),
        ("Parakeets.2025.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv", False, media,
         Phase.MOVING, dict(total_bytes=4_069_000_000, done_bytes=4_069_000_000,
                            move_total=4_069_000_000, move_done=1_750_000_000, use_staging=True)),
        ("Bramble 1080p [SUB]", True, dl, Phase.SIZING, {}),
        ("Blue.Coast.2010.1080p.BluRay.DTS.x264.GRP-01.mkv", False, dl, Phase.QUEUED,
         dict(total_bytes=16_400_000_000)),
        ("The Wanderers - Afterglow (2025) [WEB V0]", True, dl, Phase.DONE,
         dict(total_bytes=64_000_000, done_bytes=64_000_000)),
        ("Orchard Games 11-08-2024 Rowing Finals 720p50_EN_Sportcast.mp4", False, media,
         Phase.PAUSED, dict(total_bytes=5_640_000_000, done_bytes=2_030_000_000)),
        ("Music", True, dl, Phase.CANCELLED, dict(total_bytes=9_000_000_000, done_bytes=1_100_000_000)),
        ("notes.txt", False, media, Phase.FAILED,
         dict(total_bytes=1483, error="lftp exited with status 1. Login failed: Permission denied")),
    ]
    jobs = []
    for name, is_dir, dest, phase, attrs in specs:
        job = Job(name=name, remote_path=f"{ROOT}/{name}", is_dir=is_dir, destination=dest)
        job.phase = phase
        for k, v in attrs.items():
            setattr(job, k, v)
        manager.jobs.append(job)
        jobs.append(job)
    manager.jobs_reset.emit()
    return jobs


# ---- fakes: previews never inspect real drives, mounts or config ----------
# A share opened through kio-fuse: it doesn't say how much room it has.
SHARE = "/run/user/1000/kio-fuse-AbC123/smb/nas.example.com/media"

FAKE_DRIVES = {
    DOWNLOADS: ("This computer", "ext4", 21_400_000_000, "/"),
    str(HOME): ("This computer", "ext4", 21_400_000_000, "/"),
    MEDIA: ("Media", "ntfs3", 726_000_000_000, MEDIA),
    STORAGE: ("storage", "ext4", 449_000_000_000, STORAGE),
    SHARE: ("media", "fuse.kio-fuse", sys.maxsize, SHARE),
}


def _fake_lookup(path):
    p = str(path)
    best = max((k for k in FAKE_DRIVES if p == k or p.startswith(k.rstrip("/") + "/")),
               key=len, default=None)
    return FAKE_DRIVES.get(best, ("This computer", "ext4", 21_400_000_000, "/"))


def install_fakes() -> None:
    """Replace every function that would look at the real system with fakes:
    filesystem types, free space, mount points, the drive list, staging
    candidates and the rclone import.  Call before building widgets."""
    from ftptus import fsinfo, places, rclone_import
    from ftptus.fsinfo import StagingCandidate

    fsinfo.fstype = lambda p: _fake_lookup(p)[1]
    fsinfo.free_bytes = lambda p: _fake_lookup(p)[2]
    fsinfo.mount_point = lambda p: _fake_lookup(p)[3]
    fsinfo.needs_staging = lambda p: _fake_lookup(p)[1] in (
        "ntfs3", "ntfs", "exfat", "vfat", "fuseblk", "fuse.kio-fuse")
    fsinfo.same_filesystem = lambda a, b: _fake_lookup(a)[3] == _fake_lookup(b)[3]
    def fake_candidates(current=None):
        found = [
            StagingCandidate(f"{STORAGE}/.ftptus-staging", "ext4", 449_000_000_000, STORAGE),
            StagingCandidate(str(HOME / ".cache/ftptus/staging"), "ext4",
                             21_400_000_000, "/"),
        ]
        if current and not any(c.path == str(current) for c in found):
            drive = _fake_lookup(current)
            found.insert(0, StagingCandidate(str(current), drive[1], drive[2], drive[3]))
        return found
    fsinfo.staging_candidates = fake_candidates
    # places imported these names directly; point them at the fakes too.
    places.mount_point = fsinfo.mount_point
    places.free_bytes = fsinfo.free_bytes
    places.needs_staging = fsinfo.needs_staging
    places._extra_drives = lambda: [MEDIA, STORAGE]
    places._exists = lambda path: True   # fake drives "exist"; real Path.exists untouched
    places._is_mounted = lambda path: True   # and are plugged in
    # Never the person's real rclone config: every way of reading it is faked.
    rclone_import.read_remote = lambda name=None: {"host": HOST, "user": USER, "port": "22",
                                                   "protocol": "sftp"}
    rclone_import.list_sftp_remotes = lambda: ["myserver"]
    rclone_import.list_remotes = lambda: ["myserver"]
    # Modules that did `from ..fsinfo import x` keep their own reference;
    # patch the ones the UI uses as well.
    import importlib
    for mod_name in ("ftptus.messages", "ftptus.jobs"):
        try:
            mod = importlib.import_module(mod_name)
        except Exception:  # noqa: BLE001 - a module may not exist yet
            continue
        for name in ("fstype", "free_bytes", "mount_point", "needs_staging",
                     "staging_candidates", "same_filesystem"):
            if hasattr(mod, name):
                setattr(mod, name, getattr(fsinfo, name))
        if hasattr(mod, "drive_name"):
            mod.drive_name = places.drive_name
        if hasattr(mod, "read_remote"):
            mod.read_remote = rclone_import.read_remote
        if hasattr(mod, "list_sftp_remotes"):
            mod.list_sftp_remotes = rclone_import.list_sftp_remotes
        if hasattr(mod, "list_remotes"):
            mod.list_remotes = rclone_import.list_remotes


# ---- a made-up computer for "This computer" ----------------------------------
# The window's left pane lists real folders, so previews give it a small
# made-up computer in the sandbox, shown under the stand-in paths above
# (/home/user/…, /run/media/user/Media, /mnt/storage) through a mapping
# backend: nothing outside the sandbox is ever listed.
def make_computer(root: Path | None = None) -> Path:
    """Build the made-up computer (invented names, sparse files: no real
    disk space) and return its folder."""
    root = Path(root or SANDBOX / "computer")
    now = time.time()

    def real(p: str) -> Path:
        return root / p.lstrip("/")

    def f(path: str, size: int = 0, age: float = 3600) -> None:
        r = real(path)
        r.parent.mkdir(parents=True, exist_ok=True)
        with open(r, "wb") as fh:
            if size:
                fh.truncate(size)
        os.utime(r, (now - age, now - age))

    def d(path: str) -> None:
        real(path).mkdir(parents=True, exist_ok=True)

    day = 86400
    for i in range(1, 7):
        f(f"{DOWNLOADS}/Harbour Lights (2024)/Harbour.Lights.S01E{i:02d}.1080p.mkv",
          1_150_000_000 + i * 37_000_000, day * 2)
    for i, title in enumerate(("Low Tide", "Gull Song", "Wet Stones", "Fog Bank"), 1):
        f(f"{DOWNLOADS}/Field Recordings (2023)/{i:02d} - {title}.flac", 28_000_000 + i * 1_300_000,
          day * 30)
    f(f"{DOWNLOADS}/Paper Lanterns (2023)/Paper.Lanterns.2023.1080p.mkv", 9_800_000_000, day * 9)
    f(f"{DOWNLOADS}/holiday.mkv", 1_200_000_000, 3600 * 3)
    f(f"{DOWNLOADS}/Episode 2.mkv", 702_000_000, day * 4)
    f(f"{DOWNLOADS}/Episode 10.mkv", 698_000_000, day * 4)
    f(f"{DOWNLOADS}/holiday-photos-2024.zip", 2_300_000_000, day * 60)
    f(f"{DOWNLOADS}/receipt-0042.pdf", 120_000, day * 400)
    f(f"{DOWNLOADS}/notes.txt", 1483, 600)
    f(f"{DOWNLOADS}/.partial.part", 52_000_000, 300)
    for name in ("Desktop", "Documents", "Music", "Pictures", "Videos"):
        d(f"{HOME}/{name}")
    f(f"{HOME}/Videos/holiday.mkv", 1_200_000_000, day)
    f(f"{MEDIA_TV}/Copper Kettle (2022)/Copper.Kettle.S01E01.mkv", 2_100_000_000, day * 50)
    d(STORAGE)
    return root


class MappedLocalBackend:
    """localfs.LocalBackend for the made-up computer: the stand-in paths are
    mapped onto its folder; free space and drives come from the fakes."""

    MOUNTS = (("/", "ext4"), (MEDIA, "ntfs3"), (STORAGE, "ext4"))

    def __new__(cls, root: Path | str | None = None):
        from ftptus import localfs

        class _Mapped(localfs.LocalBackend):
            def __init__(self, base: Path) -> None:
                self.root = str(base)

            def real(self, path: str) -> str:
                return os.path.join(self.root, path.lstrip("/")) if path != "/" else self.root

            def virtual(self, real: str) -> str:
                rel = os.path.relpath(real, self.root)
                return "/" if rel == "." else "/" + rel

            def list_folder(self, path: str):
                from dataclasses import replace
                try:
                    listing = localfs.list_folder(self.real(path))
                except OSError as exc:
                    raise localfs.classify_error(path, exc, self.missing_drive) from None
                ents = [replace(e, path=self.virtual(e.path)) for e in listing.entries]
                out = localfs.prepare(path, ents)
                out.free, out.drive = self.free_space(path)
                out.network = False
                return out

            def folder_size(self, path, cancelled=None):
                return localfs.folder_size(self.real(path), cancelled)

            def free_space(self, path):
                from ftptus import fsinfo, places
                return fsinfo.free_bytes(path), places.drive_name(path)

            def missing_drive(self, path: str) -> str:
                return ""

            def is_network(self, path: str) -> bool:
                return False

            def nearest_folder(self, path: str) -> str:
                return localfs.nearest_folder(path, isdir=lambda p: os.path.isdir(self.real(p)))

            def places(self, recent):
                from types import SimpleNamespace

                from ftptus import fsinfo
                mounts = [SimpleNamespace(target=t, fstype=k) for t, k in cls.MOUNTS]
                return localfs.build_places(str(HOME), DOWNLOADS, f"{HOME}/Desktop",
                                            f"{HOME}/Documents", recent, mounts, "user",
                                            isdir=lambda p: os.path.isdir(self.real(p)),
                                            free=fsinfo.free_bytes)

            def watch_path(self, path: str) -> str:
                return self.real(path)

        base = Path(root) if root else make_computer()
        return _Mapped(base)


def fake_upload_jobs(manager) -> list:
    """Uploads beside the downloads of fake_jobs: one running, one waiting,
    one done and one that couldn't finish."""
    from ftptus.jobs import Job, Phase
    manager._timer.stop()
    folder = "/srv/files"
    specs = [
        ("holiday.mkv", False, Phase.DOWNLOADING,
         dict(total_bytes=1_200_000_000, done_bytes=240_000_000, speed=11_800_000, eta=81)),
        ("Harbour Lights (2024)", True, Phase.QUEUED, dict(total_bytes=7_300_000_000)),
        ("receipt-0042.pdf", False, Phase.DONE, dict(total_bytes=120_000, done_bytes=120_000)),
    ]
    jobs = []
    for name, is_dir, phase, attrs in specs:
        job = Job(name=name, remote_path=f"{folder}/{name}", is_dir=is_dir, destination=folder,
                  direction="upload", local_source=f"{DOWNLOADS}/{name}", local_name=name)
        job.phase = phase
        for k, v in attrs.items():
            setattr(job, k, v)
        manager.jobs.append(job)
        jobs.append(job)
    manager.jobs_reset.emit()
    return jobs
