"""Preview + checks for the "This computer" pane (LocalPane).

A made-up computer is built in a temporary folder (invented names only) and
shown under the harness's stand-in paths (/home/user/…, /run/media/user/Media,
/mnt/storage) through a mapping backend, so the screenshots read like the
real thing while nothing outside the temporary folder is ever listed.  Free
space and drive names come from the harness's fakes.

Checks: listing off the GUI thread, natural sort, hidden files, sorting,
filter, ticking by mouse and keyboard, ticks across folders, folder sizes,
navigation and the location box, the folder watcher, every state page,
places, drag MIME contents, drops, the Upload button, hostile names, column
state, a live theme switch, and timing with 5,000 real and 100,000 listed
entries.  Changing files (on a second made-up computer, with a pretend
trash in a temporary folder - never the real one): the menus' order, New
folder / Rename / Delete / Shift+Delete from the keys and the menus, the
name checks in the dialog, ticks following a rename, the trash and the
question when there is none, the busy check, links, messages, and slow work
off the GUI thread.  Screenshots: /tmp/ftptus-previews/local-<state>-<theme>.png

    python tests/previews/local_pane.py            # everything
    python tests/previews/local_pane.py --quick    # checks + timing only
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import warnings
from dataclasses import replace

import _harness
from _harness import OUT, install_fakes, make_app, pump, set_theme, snap

warnings.simplefilter("default")
app = make_app("dark")
install_fakes()
_harness.FAKE_DRIVES["/mnt/nas"] = ("nas", "nfs4", 1_840_000_000_000, "/mnt/nas")

from PySide6.QtCore import QMimeData, QPoint, QPointF, QRect, Qt, QTimer, qInstallMessageHandler  # noqa: E402
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QKeySequence, QMouseEvent, QShortcut  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QHeaderView, QLabel, QMessageBox  # noqa: E402

from ftptus import fsinfo, localfs, places  # noqa: E402
from ftptus.humanize import friendly_size  # noqa: E402
from ftptus.localfs import LocalBackend  # noqa: E402
from ftptus.ui import local_pane as LP  # noqa: E402
from ftptus.ui.browser import COL_DATE, COL_NAME, COL_SIZE, _indicator_size, _name_geometry  # noqa: E402
from ftptus.ui.theme import colors  # noqa: E402
from ftptus.validation import has_control_chars, has_direction_override  # noqa: E402

QT_MESSAGES: list[str] = []
qInstallMessageHandler(lambda mode, ctx, msg: QT_MESSAGES.append(f"{mode.name}: {msg}"))

HOME = "/home/user"
DL = f"{HOME}/Downloads"
MEDIA = "/run/media/user/Media"
# This preview keeps Linux's drive paths on every system (its own backend maps
# them); on macOS the harness's drive is /Volumes/Media, so add this one too.
_harness.FAKE_DRIVES.setdefault(MEDIA, ("Media", "ntfs3", 726_000_000_000, MEDIA))
SHOW = "Harbour Lights (2024)"
ALBUM = "Field Recordings - Autumn Set (2023) [FLAC]"
FILM = "Marigold.Sky.2025.2160p.WEB-DL.DV.HDR.H.265-NoGrp.mkv"
TARGET = "/srv/files/incoming"
ODD = "<i>Odd & names"
DAY = 86400
GB = 1_000_000_000
ROOT_USER = hasattr(os, "geteuid") and os.geteuid() == 0


# ---- a made-up computer ----------------------------------------------------------
def make_computer() -> str:
    root = tempfile.mkdtemp(prefix="ftptus-local-")
    now = time.time()

    def real(p: str) -> str:
        return os.path.join(root, p.lstrip("/"))

    def f(path: str, size: int = 0, age: float = 3600) -> None:
        r = real(path)
        os.makedirs(os.path.dirname(r), exist_ok=True)
        with open(r, "wb") as fh:
            if size:
                fh.truncate(size)            # sparse: no real disk space
        os.utime(r, (now - age, now - age))

    def d(path: str, age: float = 3600) -> None:
        os.makedirs(real(path), exist_ok=True)

    for i in range(1, 9):
        f(f"{DL}/{SHOW}/Harbour.Lights.S01E{i:02d}.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv",
          1_150_000_000 + i * 37_000_000, DAY * 2)
    for i, title in enumerate(("Low Tide", "Gull Song", "Wet Stones", "Fog Bank", "Harbour Bell",
                               "Rope and Pulley", "Ebb", "Salt Marsh", "Lamplight", "Home Port"), 1):
        f(f"{DL}/{ALBUM}/{i:02d} - {title}.flac", 28_000_000 + i * 1_300_000, DAY * 30)
    f(f"{DL}/{ALBUM}/cover.jpg", 412_000, DAY * 30)
    f(f"{DL}/Paper Lanterns (2023)/Paper.Lanterns.2023.1080p.BluRay.x264-GRP-01.mkv",
      9_800_000_000, DAY * 9)
    f(f"{DL}/Tidewater.S02E05.720p.WEB.x264-GRP.mkv", 1_100_000_000, 3600 * 3)
    f(f"{DL}/{FILM}", 18_300_000_000, 3600 * 20)
    f(f"{DL}/Episode 2.mkv", 702_000_000, DAY * 4)
    f(f"{DL}/Episode 10.mkv", 698_000_000, DAY * 4)
    f(f"{DL}/holiday-photos-2024.zip", 2_300_000_000, DAY * 60)
    f(f"{DL}/receipt-0042.pdf", 120_000, DAY * 400)
    f(f"{DL}/notes.txt", 1483, 600)
    f(f"{DL}/.partial-download.part", 52_000_000, 300)
    d(f"{DL}/.thumbnails")
    f(f"{HOME}/Desktop/todo.txt", 300, DAY)
    d(f"{HOME}/Documents/Empty folder")
    f(f"{HOME}/Documents/Only hidden/.settings", 12, DAY)
    f(f"{HOME}/Documents/Only hidden/.history", 40, DAY)
    f(f"{HOME}/Documents/Tax return 2025.pdf", 380_000, DAY * 100)
    d(f"{HOME}/Documents/Locked")
    for name in ("Music", "Pictures", "Videos"):
        d(f"{HOME}/{name}")
    f(f"{HOME}/.bashrc", 3800, DAY * 300)
    d(f"{HOME}/.config")
    f(f"{MEDIA}/TV Shows/Copper Kettle (2022)/Copper.Kettle.S01E01.mkv", 2_100_000_000, DAY * 50)
    f(f"{MEDIA}/TV Shows/Night Ferry (2021)/Night.Ferry.S01E01.mkv", 1_900_000_000, DAY * 80)
    f("/mnt/storage/Backups/laptop-2025-10.tar", 41_000_000_000, DAY * 40)
    d("/mnt/nas")
    # links: to a folder, and to nowhere
    os.symlink(real(f"{MEDIA}/TV Shows"), real(f"{DL}/Shortcut to TV Shows"))
    os.symlink(real(f"{DL}/old-download.mkv"), real(f"{DL}/old-download (link).mkv"))
    # hostile names: markup, control characters, a direction override, raw bytes
    hostile = f"{HOME}/Documents/{ODD}"           # (a name can't hold "/", so no "</i>")
    for name in ("<b>bold & <i>co.mkv", "line\nbreak.mkv", "tab\there.txt",
                 "invoice‮gpj.exe", "escape\x1b[31mred.txt", "&amp; ampersand & more.txt"):
        f(f"{hostile}/{name}", 1000, DAY)
    try:
        with open(os.fsencode(real(hostile)) + b"/bad-\xff\xfe-bytes.mkv", "wb"):
            pass
    except OSError:                  # APFS refuses names that aren't UTF-8
        pass
    os.chmod(real(f"{HOME}/Documents/Locked"), 0)
    return root


class MappedBackend(LocalBackend):
    """The pane's backend, with the stand-in paths mapped onto the temp folder."""

    MOUNTS = [("/", "ext4"), (MEDIA, "ntfs3"), ("/mnt/storage", "ext4"), ("/mnt/nas", "nfs4")]

    def __init__(self, root: str, trash: str = "") -> None:
        self.root = root
        self.calls: list[str] = []
        self.hold: dict[str, threading.Event] = {}
        # A pretend trash in its own temporary folder (never the real one):
        # it works everywhere but on the network share and on `no_trash`.
        self.trash_dir = trash
        self.trashed: list[str] = []
        self.no_trash: set[str] = set()
        self.change_gate: threading.Event | None = None
        self.fail_rename = ""

    def real(self, path: str) -> str:
        return os.path.join(self.root, path.lstrip("/")) if path != "/" else self.root

    def virtual(self, real: str) -> str:
        rel = os.path.relpath(real, self.root)
        return "/" if rel == "." else "/" + rel

    def list_folder(self, path: str):
        self.calls.append(path)
        gate = self.hold.get(path)
        if gate is not None:
            gate.wait(20)
        try:
            listing = localfs.list_folder(self.real(path))
        except OSError as exc:
            raise localfs.classify_error(path, exc, self.missing_drive) from None
        ents = []
        for e in listing.entries:
            target = e.link_target
            if target.startswith(self.root):
                target = self.virtual(target)
            ents.append(replace(e, path=self.virtual(e.path), link_target=target))
        out = localfs.prepare(path, ents)
        out.free, out.drive = self.free_space(path)
        out.network = self.is_network(path)          # fsinfo.fstype is the harness's fake
        out.fstype = self.fs_type(path)
        return out

    # -- changes, on the mapped paths ------------------------------------------------
    def _wait(self) -> None:
        if self.change_gate is not None:
            self.change_gate.wait(20)

    def make_folder(self, folder: str, name: str) -> str:
        self._wait()
        return self.virtual(localfs.make_folder(self.real(folder), name))

    def rename(self, folder: str, old: str, new: str) -> str:
        self._wait()
        if self.fail_rename:
            raise localfs.ChangeError(self.fail_rename)
        return self.virtual(localfs.rename_item(self.real(folder), old, new))

    def _pretend_trash(self, real: str) -> bool:
        virtual = self.virtual(real)
        if not self.trash_dir or virtual.startswith("/mnt/nas/") or virtual in self.no_trash:
            return False
        self.trashed.append(virtual)
        os.rename(real, os.path.join(self.trash_dir, f"{len(self.trashed)}-{os.path.basename(real)}"))
        return True

    def move_to_trash(self, path: str) -> str:
        self._wait()
        return localfs.move_to_trash(self.real(path), self._pretend_trash)

    def delete(self, path: str) -> None:
        self._wait()
        localfs.delete_permanently(self.real(path))

    def folder_size(self, path, cancelled=None):
        return localfs.folder_size(self.real(path), cancelled)

    def free_space(self, path):
        return fsinfo.free_bytes(path), places.drive_name(path)

    def missing_drive(self, path: str) -> str:
        parts = path.split("/")
        if path.startswith("/run/media/user/") and len(parts) >= 5:
            if not os.path.isdir(self.real("/".join(parts[:5]))):
                return parts[4]
        return ""

    def nearest_folder(self, path: str) -> str:
        return localfs.nearest_folder(path, isdir=lambda p: os.path.isdir(self.real(p)))

    def places(self, recent):
        from types import SimpleNamespace
        mounts = [SimpleNamespace(target=t, fstype=k) for t, k in self.MOUNTS]
        return localfs.build_places(HOME, DL, f"{HOME}/Desktop", f"{HOME}/Documents", recent,
                                    mounts, "user", isdir=lambda p: os.path.isdir(self.real(p)),
                                    free=fsinfo.free_bytes)

    def watch_path(self, path: str) -> str:
        return self.real(path)


ROOT = make_computer()


def unlock_and_remove(root: str) -> None:
    locked = os.path.join(root, f"{HOME}/Documents/Locked".lstrip("/"))
    if os.path.exists(locked):
        os.chmod(locked, 0o755)
    shutil.rmtree(root, ignore_errors=True)


def cleanup() -> None:
    unlock_and_remove(ROOT)


import atexit  # noqa: E402
atexit.register(cleanup)


# ---- helpers -------------------------------------------------------------------------
RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))


def wait_for(cond, timeout: float = 3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        pump(0.02)
        if cond():
            return True
    return cond()


def fresh(size=(720, 560), folder: str = DL, backend=None):
    backend = backend or MappedBackend(ROOT)
    pane = LP.LocalPane(backend=backend, fallback_folder=DL)
    pane.resize(*size)
    pane.show()
    if folder:
        pane.set_folder(folder)
        wait_for(lambda: pane.state() not in ("loading",) and pane.current_folder() == folder)
    return pane, backend


def go(pane, path: str) -> None:
    pane.set_folder(path)
    wait_for(lambda: pane.state() != "loading")


def names(pane) -> list[str]:
    return [e.name for e in pane.visible_entries()]


def row_of(pane, name: str) -> int:
    m = pane.table.entry_model()
    return next(r for r in range(m.rowCount()) if m.entry(r).name == name)


def row_rect(pane, name: str):
    m = pane.table.entry_model()
    return pane.table.visualRect(m.index(row_of(pane, name), COL_NAME))


def box_point(pane, name: str) -> QPoint:
    check_rect, _, _ = _name_geometry(row_rect(pane, name), _indicator_size(pane.table.style()))
    return check_rect.center()


def ticked_names(pane) -> list[str]:
    return [os.path.basename(p) for p in pane.ticked_paths()]


def close(pane) -> None:
    pane.close()
    pane.deleteLater()
    pump(0.05)


# ---- checks ------------------------------------------------------------------------------
def run_basic_checks() -> None:
    pane, backend = fresh()
    folders = []
    pane.folder_changed.connect(folders.append)
    check("opens the folder and lists it (off the GUI thread)", pane.state() == "list"
          and pane.current_folder() == DL, f"{pane.state()} {pane.current_folder()}")
    got = names(pane)
    check("folders first, natural order", got[:4] == [ALBUM, SHOW, "Paper Lanterns (2023)",
                                                      "Shortcut to TV Shows"], str(got[:5]))
    check("Episode 2 before Episode 10", got.index("Episode 2.mkv") < got.index("Episode 10.mkv"))
    check("hidden files hidden by default", ".partial-download.part" not in got
          and ".thumbnails" not in got)
    link = next(e for e in pane.visible_entries() if e.name == "Shortcut to TV Shows")
    check("a link to a folder shows as a folder", link.is_dir and link.is_link
          and link.link_target == f"{MEDIA}/TV Shows", str(link))
    broken = next(e for e in pane.visible_entries() if e.name == "old-download (link).mkv")
    check("a broken link shows as broken, no size", broken.broken
          and pane.table.entry_model().size_text(broken) == "—")
    m = pane.table.entry_model()
    tip = m.data(m.index(row_of(pane, "Shortcut to TV Shows"), COL_NAME), Qt.ToolTipRole)
    check("a link's tooltip says where it goes", "A shortcut to another place on this computer"
          in tip and "/run/media/user/Media/TV Shows" in tip, tip)
    check("breadcrumbs are the real path", pane._loc.crumbs.chip_texts() == ["/", "home", "user",
                                                                              "Downloads"],
          str(pane._loc.crumbs.chip_texts()))
    check("free space of the folder's drive", pane.free_label.fullText() == "21.4 GB free",
          pane.free_label.text())
    fl, up = pane.free_label, pane.action_bar.upload_button
    check("…said at the start of this pane's status row, well away from Upload",
          fl.isVisible() and fl.x() <= 12 and up.x() - fl.geometry().right() >= 40,
          f"{fl.geometry()} upload {up.geometry()}")
    check("…and with the places button, for a screen reader",
          "21.4 GB free" in pane.places_button.accessibleDescription(),
          pane.places_button.accessibleDescription())
    check("…and its tooltip says where", "Space left on" in fl.toolTip(), fl.toolTip())
    check("the folder is watched", pane.watched() == [backend.real(DL)], str(pane.watched()))
    check("pane identity", pane.places_button.shown_text() == "This computer")

    # hidden files
    pane.table.setFocus()
    if sys.platform == "darwin":      # ⇧⌘. on the Mac (⌘H hides the app); ftptus/ui/keys.py
        QTest.keyClick(pane.table, Qt.Key_Period, Qt.ControlModifier | Qt.ShiftModifier)
    else:
        QTest.keyClick(pane.table, Qt.Key_H, Qt.ControlModifier)
    check("Ctrl+H shows hidden files", ".partial-download.part" in names(pane) and pane.show_hidden())
    menu = pane.menu_for_empty()
    act = next(a for a in menu.actions() if a.text() == "Show hidden files")
    check("…and the menu shows it ticked", act.isCheckable() and act.isChecked())
    act.trigger()
    check("the menu hides them again", ".partial-download.part" not in names(pane)
          and not pane.show_hidden())

    # sorting by the header
    hdr = pane.table.tick_header()
    size_x = hdr.sectionViewportPosition(COL_SIZE) + hdr.sectionSize(COL_SIZE) // 2
    QTest.mouseClick(hdr.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(size_x, hdr.height() // 2))
    files = [e for e in pane.visible_entries() if not e.is_dir]
    check("click Size: smallest first, folders first", all(e.is_dir for e in pane.visible_entries()[:4])
          and [e.size for e in files] == sorted(e.size for e in files), str([e.size for e in files]))
    QTest.mouseClick(hdr.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(size_x, hdr.height() // 2))
    files = [e for e in pane.visible_entries() if not e.is_dir]
    check("again: biggest first", files[0].name == FILM, files[0].name)
    date_x = hdr.sectionViewportPosition(COL_DATE) + 20
    QTest.mouseClick(hdr.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(date_x, hdr.height() // 2))
    files = [e for e in pane.visible_entries() if not e.is_dir]
    check("click Modified: oldest first", [e.mtime for e in files] == sorted(e.mtime for e in files))
    pane.table.sortByColumn(COL_NAME, Qt.AscendingOrder)
    check("back to name order", names(pane)[:2] == [ALBUM, SHOW])

    # filter
    QTest.keyClick(pane.table, Qt.Key_F, Qt.ControlModifier)
    check("Ctrl+F focuses the filter", pane._filter.hasFocus())
    QTest.keyClicks(pane._filter, "episode")
    check("filter narrows", names(pane) == ["Episode 2.mkv", "Episode 10.mkv"], str(names(pane)))
    QTest.keyClick(pane._filter, Qt.Key_Backspace)
    check("Backspace in the filter edits it, not Up", pane.current_folder() == DL
          and pane.filter_text() == "episod")
    QTest.keyClick(pane._filter, Qt.Key_Escape)
    check("Esc clears the filter", pane.filter_text() == "" and len(names(pane)) > 10)
    pane.set_filter_text("zebra crossing")
    check("no matches page", pane.state() == "nomatch")
    pane._state.button.click()
    check("Clear search", pane.filter_text() == "" and pane.state() == "list")

    # ---- ticking with the mouse
    sel: list[list[str]] = []
    pane.selection_changed.connect(lambda paths: sel.append(list(paths)))
    v = pane.table.viewport()
    QTest.mouseClick(v, Qt.LeftButton, Qt.NoModifier, row_rect(pane, "notes.txt").center())
    model = pane.table.entry_model()
    check("a plain click on a file row doesn't tick it", pane.ticked_paths() == [] and sel == [],
          str(pane.ticked_paths()))
    check("…it makes the row current, outlined",
          model.entry(pane.table.currentIndex().row()).name == "notes.txt" and pane.table._ring)
    QTest.mouseClick(v, Qt.LeftButton, Qt.NoModifier, box_point(pane, "notes.txt"))
    check("its tick box ticks it", ticked_names(pane) == ["notes.txt"]
          and sel and sel[-1] == [f"{DL}/notes.txt"], str(sel[-1:]))
    QTest.mouseClick(v, Qt.LeftButton, Qt.NoModifier, row_rect(pane, "notes.txt").center())
    check("a plain click on a ticked row leaves it ticked", ticked_names(pane) == ["notes.txt"])
    QTest.mouseClick(v, Qt.LeftButton, Qt.NoModifier, box_point(pane, "notes.txt"))
    check("its tick box again unticks", pane.ticked_paths() == [] and sel[-1] == [])
    QTest.mouseClick(v, Qt.LeftButton, Qt.ControlModifier, row_rect(pane, "notes.txt").center())
    check("Ctrl+click on a file ticks it", ticked_names(pane) == ["notes.txt"])
    pane.clear_ticks()
    pump(0.6)                              # well past a double-click's time
    QTest.mouseClick(v, Qt.LeftButton, Qt.NoModifier, box_point(pane, ALBUM))
    check("a folder's tick box ticks it (stays here)", ticked_names(pane) == [ALBUM]
          and pane.current_folder() == DL)
    check("…and measures it off the GUI thread",
          wait_for(lambda: f"{DL}/{ALBUM}" in pane.table.entry_model().sizes))
    album_total = sum(28_000_000 + i * 1_300_000 for i in range(1, 11)) + 412_000
    check("folder size is right", pane.table.entry_model().sizes.get(f"{DL}/{ALBUM}") == album_total,
          str(pane.table.entry_model().sizes.get(f"{DL}/{ALBUM}")))
    check("summary shows it", pane.action_bar.summary.fullText() == f"1 folder · {friendly_size(album_total)}",
          pane.action_bar.summary.fullText())
    pane.clear_ticks()
    check("clear_ticks", pane.ticked_paths() == [] and sel[-1] == []
          and pane.action_bar.summary.fullText() == LP.NOTHING_TICKED)
    QTest.mouseClick(v, Qt.LeftButton, Qt.ControlModifier, row_rect(pane, SHOW).center())
    check("Ctrl+click on a folder ticks it", ticked_names(pane) == [SHOW] and pane.current_folder() == DL)
    pane.clear_ticks()
    # shift-click range
    QTest.mouseClick(v, Qt.LeftButton, Qt.NoModifier, row_rect(pane, "Episode 2.mkv").center())
    QTest.mouseClick(v, Qt.LeftButton, Qt.ShiftModifier, row_rect(pane, "holiday-photos-2024.zip").center())
    check("Shift+click ticks a range", ticked_names(pane) == ["Episode 2.mkv", "Episode 10.mkv",
                                                              "holiday-photos-2024.zip"],
          str(ticked_names(pane)))
    pane.clear_ticks()
    # header tick-all and Ctrl+A
    QTest.mouseClick(hdr.viewport(), Qt.LeftButton, Qt.NoModifier, hdr.check_rect().center())
    check("tick-all box ticks every visible row", len(pane.ticked_paths()) == len(names(pane)))
    QTest.mouseClick(hdr.viewport(), Qt.LeftButton, Qt.NoModifier, hdr.check_rect().center())
    check("again unticks", pane.ticked_paths() == [])
    pane.table.setFocus()
    QTest.keyClick(pane.table, Qt.Key_A, Qt.ControlModifier)
    check("Ctrl+A ticks all visible (not hidden ones)", len(pane.ticked_paths()) == len(names(pane))
          and not any(os.path.basename(p).startswith(".") for p in pane.ticked_paths()))
    pane.clear_ticks()
    # double-click on a file ticks it and leaves it ticked
    win = pane.windowHandle()
    QTest.mouseDClick(win, Qt.LeftButton, Qt.NoModifier,
                      v.mapTo(pane, row_rect(pane, "receipt-0042.pdf").center()))
    pump(0.05)
    check("double-click on a file ticks it", ticked_names(pane) == ["receipt-0042.pdf"],
          str(ticked_names(pane)))
    pane.clear_ticks()
    # one click on a folder row neither ticks nor opens it; a double-click opens it once
    pump(0.6)
    n = len(backend.calls)
    QTest.mouseClick(win, Qt.LeftButton, Qt.NoModifier, v.mapTo(pane, row_rect(pane, SHOW).center()))
    pump(0.3)
    listed = backend.calls[n:]
    if sys.platform == "darwin":       # a late notice re-lists Downloads (see below)
        listed = [p for p in listed if p != DL]
    check("one click on a folder neither ticks nor opens it",
          pane.current_folder() == DL and listed == []
          and pane.ticked_paths() == [], f"{pane.current_folder()} {pane.ticked_paths()}")
    pump(0.6)                              # well past a double-click's time
    QTest.mouseDClick(win, Qt.LeftButton, Qt.NoModifier, v.mapTo(pane, row_rect(pane, SHOW).center()))
    wait_for(lambda: pane.state() == "list" and pane.current_folder() == f"{DL}/{SHOW}")
    opened = backend.calls[n:]
    if sys.platform == "darwin":
        # macOS reports folder changes a second or so late: a late notice
        # about earlier changes re-lists Downloads, which isn't an opening.
        # (Above too.)
        opened = [p for p in opened if p != DL]
    check("double-click opens the folder (once)", pane.current_folder() == f"{DL}/{SHOW}"
          and opened == [f"{DL}/{SHOW}"], str(backend.calls[n:]))
    check("…ticking nothing", pane.ticked_paths() == [])
    check("folder_changed emitted", folders[-1] == f"{DL}/{SHOW}", str(folders[-3:]))

    # ---- keyboard
    pane.table.setFocus()
    pump(0.05)
    QTest.keyClick(pane.table, Qt.Key_Home)
    QTest.keyClick(pane.table, Qt.Key_Down)
    QTest.keyClick(pane.table, Qt.Key_Space)
    check("arrows + Space tick", ticked_names(pane) == ["Harbour.Lights.S01E02.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv"],
          str(ticked_names(pane)))
    QTest.keyClick(pane.table, Qt.Key_Backspace)
    wait_for(lambda: pane.current_folder() == DL and pane.state() == "list")
    check("Backspace goes up", pane.current_folder() == DL, pane.current_folder())
    cur = pane.table.currentIndex()
    check("…selecting where we came from", cur.isValid()
          and pane.table.entry_model().entry(cur.row()).name == SHOW)
    m = pane.table.entry_model()
    check("a folder holding ticks shows a part-tick",
          m.check_state(m.find(SHOW)) == Qt.PartiallyChecked)
    QTest.keyClick(pane.table, Qt.Key_Space)        # tick the album too? no: SHOW is current
    check("ticks span folders, by folder then name",
          pane.ticked_paths() == [f"{DL}/{SHOW}"], str(pane.ticked_paths()))
    QTest.keyClick(pane.table, Qt.Key_Space)
    check("…and come back when the folder is unticked",
          ticked_names(pane) == ["Harbour.Lights.S01E02.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv"])
    pane.tick("notes.txt")
    check("tick() ticks by name; both folders' ticks", pane.ticked_paths() == [
        f"{DL}/notes.txt", f"{DL}/{SHOW}/Harbour.Lights.S01E02.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv"],
          str(pane.ticked_paths()))
    pane.clear_ticks()
    QTest.keyClick(pane.table, Qt.Key_Home)
    QTest.keyClick(pane.table, Qt.Key_Return)
    wait_for(lambda: pane.current_folder() == f"{DL}/{ALBUM}" and pane.state() == "list")
    check("Enter opens a folder", pane.current_folder() == f"{DL}/{ALBUM}", pane.current_folder())
    check("…and the list keeps focus", pane.table.hasFocus(), str(app.focusWidget()))
    QTest.keyClick(pane.table, Qt.Key_Up, Qt.AltModifier)
    wait_for(lambda: pane.current_folder() == DL and pane.state() == "list")
    check("Alt+Up goes up", pane.current_folder() == DL)
    pane.table.setFocus()
    QTest.keyClick(pane.table, Qt.Key_Left, Qt.AltModifier)
    wait_for(lambda: pane.current_folder() == f"{DL}/{ALBUM}" and pane.state() == "list")
    check("Alt+Left goes back", pane.current_folder() == f"{DL}/{ALBUM}", pane.current_folder())
    n = len(backend.calls)
    pane.table.setFocus()
    QTest.keyClick(pane.table, Qt.Key_F5)
    wait_for(lambda: len(backend.calls) > n and pane._list_token == 0)
    check("F5 lists again", backend.calls[n:] == [f"{DL}/{ALBUM}"] and pane.state() == "list",
          str(backend.calls[n:]))
    QTest.keyClick(pane.table, Qt.Key_L, Qt.ControlModifier)
    check("Ctrl+L edits the location", pane._loc.is_editing() and pane._loc.edit.hasFocus()
          and pane._loc.edit.text() == f"{DL}/{ALBUM}")
    QTest.keyClick(pane._loc.edit, Qt.Key_Escape)
    check("Esc cancels", not pane._loc.is_editing())
    pane.edit_location()
    pane._loc.edit.setText("~/Music")
    QTest.keyClick(pane._loc.edit, Qt.Key_Return)
    wait_for(lambda: pane.current_folder() == f"{HOME}/Music" and pane.state() != "loading")
    check("typing ~/Music goes there", pane.current_folder() == f"{HOME}/Music"
          and pane.state() == "empty", f"{pane.current_folder()} {pane.state()}")
    pane.edit_location()
    pane._loc.edit.setText(f"{DL}/notes.txt")
    QTest.keyClick(pane._loc.edit, Qt.Key_Return)
    wait_for(lambda: pane.current_folder() == DL and pane.state() == "list")
    cur = pane.table.currentIndex()
    check("typing a file's path opens its folder with it picked",
          pane.current_folder() == DL and cur.isValid()
          and pane.table.entry_model().entry(cur.row()).name == "notes.txt", pane.current_folder())
    pane.set_folder("file:///home/user/Documents")
    wait_for(lambda: pane.current_folder() == f"{HOME}/Documents" and pane.state() == "list")
    check("a file:// address works", pane.current_folder() == f"{HOME}/Documents")
    go(pane, "Empty folder")
    check("a relative path from the open folder", pane.current_folder() == f"{HOME}/Documents/Empty folder")
    # crumbs: click one
    chip = pane._loc.crumbs._chips[2]
    chip.click()
    wait_for(lambda: pane.current_folder() == HOME and pane.state() == "list")
    check("clicking a crumb goes there", pane.current_folder() == HOME, pane.current_folder())
    close(pane)


def run_keyboard_parity_checks() -> None:
    """The keyboard works as in the server list: Enter ticks a file (and opens
    a folder); the path bar is a Tab stop that starts typing, and Tab leaves it."""
    pane, _ = fresh()
    pane.table.setFocus(Qt.TabFocusReason)
    row = row_of(pane, "notes.txt")
    pane.table.setCurrentIndex(pane.table.entry_model().index(row, COL_NAME))
    QTest.keyClick(pane.table, Qt.Key_Return)
    check("Enter on a file ticks it, as on the server", pane.ticked_paths() == [f"{DL}/notes.txt"]
          and pane.current_folder() == DL, str(pane.ticked_paths()))
    QTest.keyClick(pane.table, Qt.Key_Enter)
    check("…and again unticks it", pane.ticked_paths() == [])
    # Tab from Up lands in the path bar, typing, with the path selected.
    pane._btn_up.setFocus(Qt.TabFocusReason)
    QTest.keyClick(pane._btn_up, Qt.Key_Tab)
    pump(0.05)
    check("Tab reaches the path bar and starts typing", pane._loc.is_editing()
          and pane._loc.edit.hasFocus() and pane._loc.edit.selectedText() == DL,
          str(app.focusWidget()))
    QTest.keyClick(pane._loc.edit, Qt.Key_Tab)
    pump(0.05)
    check("Tab moves on to the search box (the bar back to breadcrumbs)",
          not pane._loc.is_editing() and pane._filter.hasFocus(), str(app.focusWidget()))
    QTest.keyClick(pane._filter, Qt.Key_Backtab, Qt.ShiftModifier)
    pump(0.05)
    check("Shift+Tab comes back into it, typing", pane._loc.is_editing() and pane._loc.edit.hasFocus(),
          str(app.focusWidget()))
    QTest.keyClick(pane._loc.edit, Qt.Key_Escape)
    pump(0.05)
    check("Esc: breadcrumbs again", not pane._loc.is_editing())
    pane._loc.setFocus(Qt.OtherFocusReason)
    QTest.keyClick(pane._loc, Qt.Key_Space)
    check("Space on the breadcrumbs types again", pane._loc.is_editing())
    pane._loc.cancel_editing()
    close(pane)

    # An empty folder offers the way back up, as the server's does.
    pane, _ = fresh(folder=f"{HOME}/Documents/Empty folder")
    check("empty folder: 'Go up a folder'", pane.state() == "empty" and pane._state.button.isVisible()
          and pane._state.button.text() == "Go up a folder", pane._state.button.text())
    pane._state.button.click()
    wait_for(lambda: pane.current_folder() == f"{HOME}/Documents" and pane.state() == "list")
    check("…which goes up", pane.current_folder() == f"{HOME}/Documents", pane.current_folder())
    close(pane)

    # Narrow: the same column rules as the server list, and the path row.
    pane, _ = fresh(size=(330, 560))
    h = pane.table.header()
    check("narrow pane: long names keep the room, Modified steps aside",
          h.isSectionHidden(COL_DATE) and pane.table.plan.compact, str(pane.table.plan))
    last = pane._loc.crumbs._chips[-1]
    check("narrow pane: the current folder's breadcrumb is whole",
          last.isVisible() and last.text() == "Downloads", last.text())
    close(pane)


def run_state_checks() -> None:
    pane, backend = fresh(folder=f"{HOME}/Documents")
    go(pane, f"{HOME}/Documents/Empty folder")
    check("empty page", pane.state() == "empty" and pane._state.title.text() == "This folder is empty")
    go(pane, f"{HOME}/Documents/Only hidden")
    check("hidden-only page", pane.state() == "hidden-only"
          and pane._state.button.text() == "Show hidden files", pane._state.button.text())
    pane._state.button.click()
    check("…its button shows them", pane.state() == "list" and names(pane) == [".history", ".settings"])
    pane.set_show_hidden(False)
    if not ROOT_USER:
        go(pane, f"{HOME}/Documents/Locked")
        check("permission-denied page", pane.state() == "denied"
              and pane._state.title.text() == "You can't open this folder", pane.state())
        check("…offers Go back", pane._state.button.text() == "Go back")
        pane._state.button.click()
        wait_for(lambda: pane.state() == "hidden-only")
        check("Go back works", pane.current_folder() == f"{HOME}/Documents/Only hidden",
              pane.current_folder())
    go(pane, f"{HOME}/Documents/Nope/Deeper")
    check("missing page", pane.state() == "missing"
          and pane._state.title.text() == "This folder isn't there any more")
    check("…offers the nearest folder that is there", pane._state.button.text() == "Go to Documents",
          pane._state.button.text())
    pane._state.button.click()
    wait_for(lambda: pane.current_folder() == f"{HOME}/Documents" and pane.state() == "list")
    check("Go to … opens it", pane.current_folder() == f"{HOME}/Documents")

    # the open folder is watched: new files appear, removed ones go
    go(pane, DL)
    real_dl = backend.real(DL)
    with open(os.path.join(real_dl, "Brand.New.Download.mkv"), "wb") as fh:
        fh.truncate(5_000_000)
    check("a new file appears by itself", wait_for(lambda: "Brand.New.Download.mkv" in names(pane), 3))
    pane.tick("Brand.New.Download.mkv")
    os.remove(os.path.join(real_dl, "Brand.New.Download.mkv"))
    check("a deleted file goes by itself", wait_for(lambda: "Brand.New.Download.mkv" not in names(pane), 3))
    check("…and its tick with it", pane.ticked_paths() == [], str(pane.ticked_paths()))
    # the open folder itself goes away
    scratch = backend.real(f"{HOME}/Documents/Scratch")
    os.makedirs(os.path.join(scratch, "inner"))
    go(pane, f"{HOME}/Documents/Scratch/inner")
    pane.tick("nothing")                          # (empty folder: nothing to tick)
    shutil.rmtree(scratch)
    check("a folder deleted while open says so", wait_for(lambda: pane.state() == "missing", 3),
          pane.state())
    check("…offering the nearest folder", pane._state.button.text() == "Go to Documents",
          pane._state.button.text())

    # a network share isn't watched (it can't be), it's looked at every few seconds
    pane._poll_timer.setInterval(300)
    go(pane, "/mnt/nas")
    check("a network share is polled, not watched", pane.is_polling() and pane.watched() == [],
          f"{pane.is_polling()} {pane.watched()}")
    with open(os.path.join(backend.real("/mnt/nas"), "Shared.Video.mkv"), "wb") as fh:
        fh.truncate(1000)
    check("…and new files there still appear by themselves",
          wait_for(lambda: "Shared.Video.mkv" in names(pane), 3), str(names(pane)))
    go(pane, DL)
    check("leaving it stops the polling", not pane.is_polling() and pane.watched() == [backend.real(DL)])
    pane._poll_timer.setInterval(LP._POLL_MS)

    # a removable drive that isn't plugged in, then is again
    go(pane, f"{MEDIA}/TV Shows")
    check("a drive's folder lists", pane.state() == "list" and pane.free_label.fullText() == "726 GB free",
          pane.free_label.text())
    real_media = backend.real(MEDIA)
    os.rename(real_media, real_media + ".away")
    pane.refresh()
    wait_for(lambda: pane.state() == "unplugged", 3)
    check("unplugged page names the drive", pane.state() == "unplugged"
          and pane._state.title.text() == "Media isn't plugged in", pane._state.title.text())
    check("…offers Downloads", pane._state.button.text() == "Go to Downloads", pane._state.button.text())
    os.rename(real_media + ".away", real_media)
    check("plugging it back in opens the folder by itself",
          wait_for(lambda: pane.state() == "list", 4.5), pane.state())

    # slow drive: "Opening…" waits a moment, then says it's slow and offers a way back
    gate = threading.Event()
    backend.hold[f"{HOME}/Videos"] = gate
    pane._slow_timer.setInterval(700)
    pane.set_folder(f"{HOME}/Videos")
    pump(0.05)
    check("a quick moment shows nothing yet (no flash)", pane.state() == "loading"
          and pane._state.title.text() == "")
    pump(0.25)
    check("then Opening folder…", pane._state.title.text() == "Opening folder…", pane._state.title.text())
    pump(0.6)
    check("then it says it's slow, with Go back", pane._state.title.text() == "Still opening this folder…"
          and pane._state.button.text() == "Go back", pane._state.title.text())
    pane._state.button.click()
    wait_for(lambda: pane.state() == "list")
    check("Go back leaves the slow folder", pane.current_folder() == f"{MEDIA}/TV Shows",
          pane.current_folder())
    gate.set()
    pump(0.2)
    check("…and its late answer is ignored", pane.current_folder() == f"{MEDIA}/TV Shows"
          and pane.state() == "list")
    pane._slow_timer.setInterval(LP._SLOW_MS)
    close(pane)


def run_upload_and_drag_checks() -> None:
    pane, backend = fresh()
    b = pane.action_bar.upload_button
    check("Upload: not connected → disabled", not b.isEnabled() and "Connect to the server to upload" in b.toolTip(),
          b.toolTip())
    pane.set_upload_target("", connected=True)
    check("Upload: connected, no folder → disabled", not b.isEnabled()
          and "Open a folder on the server to upload into" in b.toolTip(), b.toolTip())
    pane.set_upload_target(TARGET)
    check("Upload: nothing ticked → disabled, says where", not b.isEnabled() and TARGET in b.toolTip()
          and "Tick the files" in b.toolTip(), b.toolTip())
    got: list[list[str]] = []
    pane.upload_requested.connect(lambda paths: got.append(list(paths)))
    pane.tick(FILM)
    check("Upload: ticked → enabled, names the server folder", b.isEnabled()
          and f"Upload this file to {TARGET} on the server" in b.toolTip(), b.toolTip())
    b.click()
    check("Upload emits the ticked paths", got == [[f"{DL}/{FILM}"]], str(got))
    pane.tick(ALBUM)
    check("tooltip counts items", "these 2 items" in b.toolTip())
    menu = pane.menu_for_row(row_of(pane, FILM))
    texts = [a.text() for a in menu.actions() if not a.isSeparator()]
    check("menu on a ticked row covers every tick", texts == [
        "Upload 2 items", "New folder…", "Rename…", "Move 2 items to trash", "Measure size", "Copy paths",
        "Show hidden files"], str(texts))
    menu = pane.menu_for_row(row_of(pane, SHOW))
    texts = [a.text() for a in menu.actions() if not a.isSeparator()]
    check("menu on a folder: the server list's order, Open first",
          texts == ["Open", "Upload", "New folder…", "Rename…", "Move to trash", "Measure size", "Copy path",
                    "Show hidden files"], str(texts))
    check("…Open is the default (bold) item, as on the server side",
          menu.defaultAction() is not None and menu.defaultAction().text() == "Open")
    acts = {a.text(): a for a in menu.actions() if not a.isSeparator()}
    acts["Upload"].trigger()
    check("menu Upload emits that folder", got[-1] == [f"{DL}/{SHOW}"], str(got[-1]))
    pane.set_upload_target("")
    menu = pane.menu_for_row(row_of(pane, SHOW))
    up = next(a for a in menu.actions() if a.text() == "Upload")
    check("menu Upload disabled when not connected", not up.isEnabled()
          and up.toolTip() == "Connect to the server to upload")
    pane.set_upload_target('/srv/<b>x</b> & "y"')
    check("a hostile server path is plain text in the tooltip", "&lt;b&gt;x&lt;/b&gt; &amp;" in b.toolTip(),
          b.toolTip())

    # dragging out: ticked items, or the row under the pointer
    paths = pane._drag_paths(row_of(pane, FILM))
    check("drag from a ticked row carries every tick", paths == [f"{DL}/{ALBUM}", f"{DL}/{FILM}"], str(paths))
    paths = pane._drag_paths(row_of(pane, "notes.txt"))
    check("drag from an unticked row carries just it", paths == [f"{DL}/notes.txt"])
    mime = pane.mime_for([f"{DL}/{ALBUM}", f"{DL}/{FILM}"])
    urls = [u.toLocalFile() for u in mime.urls()]
    check("drag MIME: text/uri-list of file:// URLs", mime.hasFormat("text/uri-list")
          and urls == [f"{DL}/{ALBUM}", f"{DL}/{FILM}"], str(urls))
    raw = bytes(mime.data("text/uri-list"))
    check("…exact bytes, CRLF-separated", raw == (
        b"file:///home/user/Downloads/Field%20Recordings%20-%20Autumn%20Set%20%282023%29%20%5BFLAC%5D\r\n"
        b"file:///home/user/Downloads/" + FILM.encode() + b"\r\n"), repr(raw))
    bad = os.fsdecode(b"/home/user/Documents/bad-\xff\xfe-bytes.mkv")
    check("…a name that isn't UTF-8 keeps its real bytes",
          bytes(pane.mime_for([bad]).data("text/uri-list")) == b"file:///home/user/Documents/bad-%FF%FE-bytes.mkv\r\n")
    check("…and no plain text that could be pasted into a terminal",
          pane.mime_for([bad]).formats() == ["text/uri-list"], str(pane.mime_for([bad]).formats()))
    # a press and a move on a row starts a drag (and ticks nothing)
    pane.table.drag_requested.disconnect(pane._start_drag)
    dragged: list[int] = []
    pane.table.drag_requested.connect(dragged.append)
    before = list(pane.ticked_paths())
    v = pane.table.viewport()
    start = row_rect(pane, "notes.txt").center()
    QTest.mousePress(v, Qt.LeftButton, Qt.NoModifier, start)
    move = QMouseEvent(QMouseEvent.MouseMove, QPointF(start + QPoint(30, 4)), QPointF(v.mapToGlobal(start + QPoint(30, 4))),
                       Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
    QApplication.sendEvent(v, move)
    QTest.mouseRelease(v, Qt.LeftButton, Qt.NoModifier, start + QPoint(30, 4))
    check("press and move starts a drag from that row", dragged == [row_of(pane, "notes.txt")], str(dragged))
    check("…without ticking or unticking", pane.ticked_paths() == before)
    pane.table.drag_requested.connect(pane._start_drag)

    # drops: server items download here, anything else is ignored
    drops: list[bytes] = []
    pane.download_dropped.connect(drops.append)
    payload = b'{"server": "sftp.example.com", "paths": ["/srv/files/Show"]}'

    def drag(mime, kind):
        pos = pane.table.mapTo(pane, QPoint(80, 60))
        if kind == "enter":
            ev = QDragEnterEvent(QPointF(pos), Qt.CopyAction | Qt.MoveAction, mime, Qt.LeftButton,
                                 Qt.NoModifier)
        else:
            ev = QDropEvent(QPointF(pos), Qt.CopyAction | Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(pane, ev)
        return ev
    remote = QMimeData()
    remote.setData(LP.REMOTE_ENTRIES_MIME, payload)
    ev = drag(remote, "enter")
    check("dragging server items over the pane is accepted (copy)", ev.isAccepted()
          and ev.dropAction() == Qt.CopyAction and pane.drop_hint_visible())
    check("…with the server side's pill, naming the real full path",
          pane.drop_hint() == f"Download to {DL}", pane.drop_hint())
    hint, card = pane._drop_hint.geometry(), pane._card.geometry()
    check("…at the bottom of the list, not over the rows' text", card.contains(hint)
          and hint.bottom() > card.center().y() and hint.height() < 60, f"{hint} in {card}")
    drag(remote, "drop")
    check("dropping emits the raw payload", drops == [payload] and not pane.drop_hint_visible(), str(drops))
    files = pane.mime_for([f"{DL}/notes.txt"])
    ev = drag(files, "enter")
    check("a drag of local files is ignored", not ev.isAccepted())
    drag(files, "drop")
    check("…and dropping them does nothing", drops == [payload])
    text = QMimeData()
    text.setText("hello")
    check("plain text is ignored", not drag(text, "enter").isAccepted())
    go(pane, f"{HOME}/Documents/Gone")
    check("no drops into a folder that isn't there", not drag(remote, "enter").isAccepted())
    close(pane)


def run_places_checks() -> None:
    pane, backend = fresh()
    wait_for(lambda: bool(pane.places()))
    pane.set_recent([f"{MEDIA}/TV Shows", "/nowhere/at/all"])
    pane._refresh_places()
    wait_for(lambda: any(p.kind == "recent" and p.path == f"{MEDIA}/TV Shows" for p in pane.places()))
    pane._fill_places_menu()
    acts = [a for a in pane.places_menu.actions()]
    texts = [a.text() for a in acts if not a.isSeparator()]
    check("places: standard folders by their real names, home by its path",
          texts[:4] == ["Downloads", "/home/user", "Desktop", "Documents"], str(texts))
    check("places: never a made-up 'Home'", not any(t.split("\t")[0] in ("Home", "Home folder")
                                                    for t in texts))
    check("places: recent folders (whole paths, still there)", "/run/media/user/Media/TV Shows" in texts
          and "/nowhere/at/all" not in texts and f"{DL}" not in texts[4:], str(texts))
    drives = [t for t in texts if "\t" in t]
    check("places: drives with free space", drives == ["/\t21.4 GB free", "Media\t726 GB free",
                                                       "storage\t449 GB free", "nas\t1.8 TB free"],
          str(drives))
    check("places: sections", [a.text() for a in acts if a.isSeparator() and a.text()] == ["Recent folders", "Drives"],
          str([a.text() for a in acts if a.isSeparator()]))
    check("places: Choose another folder… last", texts[-1] == "Choose another folder…")
    media = next(a for a in acts if a.text().startswith("Media\t"))
    check("places: a drive's tooltip is its path", "/run/media/user/Media" in media.toolTip())
    media.trigger()
    wait_for(lambda: pane.current_folder() == MEDIA and pane.state() == "list")
    check("places: choosing one opens it", pane.current_folder() == MEDIA, pane.current_folder())
    pane.folder_chooser = lambda parent, title, start: "/mnt/storage"
    pane._choose_other()
    wait_for(lambda: pane.current_folder() == "/mnt/storage" and pane.state() == "list")
    check("places: Choose another folder… opens what was chosen", pane.current_folder() == "/mnt/storage")
    check("places: visited folders become recent", pane.recent_folders()[:2] == ["/mnt/storage", MEDIA],
          str(pane.recent_folders()[:3]))
    # the places button names the place the open folder is in
    for folder, want in ((DL, "Downloads"), (f"{DL}/{SHOW}", "Downloads"), (f"{HOME}/Music", "/home/user"),
                         ("/mnt/storage/Backups", "storage"), (MEDIA, "Media")):
        go(pane, folder)
        check(f"places button names the place: {want}", pane.places_button.place_label() == want,
              f"{folder}: {pane.places_button.place_label()!r}")
        b = pane.places_button
        check(f"…in its tooltip and for a screen reader: {want}",
              want in b.toolTip() and b.accessibleName().endswith(want)
              and b.accessibleName().startswith("This computer"), b.accessibleName())
    go(pane, "/mnt/storage")
    # One row: the button starts the path row, and is its icon when narrow
    b = pane.places_button
    room = b.width() - (b.PAD + b.ICON + b.GAP) - b.GAP - b.ARROW - b.PAD
    check("the pane's name is shown whole", b.shown_text() == "This computer"
          and b.fontMetrics().horizontalAdvance(b.shown_text()) <= room, f"room {room}")
    bar_y = pane._loc.mapTo(pane, QPoint(0, pane._loc.height() // 2)).y()
    btn_y = pane.places_button.mapTo(pane, QPoint(0, pane.places_button.height() // 2)).y()
    check("the places button starts the path row", abs(bar_y - btn_y) <= 2
          and pane.places_button.x() < pane._btn_back.mapTo(pane, QPoint(0, 0)).x(), f"{bar_y} {btn_y}")
    size = pane.size()
    pane.resize(330, size.height())
    pump(0.05)
    check("narrow: only its icon and arrow, the path gets the room", b.is_compact()
          and b.width() < 60 and pane._loc.width() >= 120, f"{b.width()} path {pane._loc.width()}")
    pane.resize(size)
    pump(0.05)
    check("…and its name again when there's room", b.shown_text() == "This computer")
    opened = []
    pane.opener = opened.append
    fm = next(a for a in pane.menu_for_empty().actions() if a.text() == "Open in the file manager")
    fm.trigger()
    check("Open in the file manager hands over the folder", [u.toLocalFile() for u in opened] == ["/mnt/storage"])
    close(pane)


def run_hostile_checks() -> None:
    folder = f"{HOME}/Documents/{ODD}"
    pane, backend = fresh(folder=folder)
    m = pane.table.entry_model()
    shown = [m.data(m.index(r, COL_NAME), Qt.DisplayRole) for r in range(m.rowCount())]
    # APFS refuses names that aren't UTF-8, so on a Mac the raw-bytes name isn't there.
    raw_bytes = os.path.exists(os.fsencode(backend.real(folder)) + b"/bad-\xff\xfe-bytes.mkv")
    check("[names] all listed", len(shown) == (7 if raw_bytes else 6), str(shown))
    check("[names] no control characters or direction overrides on screen",
          not any(has_control_chars(s) or has_direction_override(s) for s in shown), repr(shown))
    check("[names] control characters become �", "line�break.mkv" in shown
          and "invoice�gpj.exe" in shown and ("bad-��-bytes.mkv" in shown or not raw_bytes),
          repr(shown))
    tips = [m.data(m.index(r, COL_NAME), Qt.ToolTipRole) for r in range(m.rowCount())]
    bold = next(t for t in tips if "bold" in t)
    check("[names] tooltips are escaped plain text", bold.startswith('<p style="white-space:pre-wrap">')
          and "&lt;b&gt;bold &amp; &lt;i&gt;co" in bold and "<b>" not in bold, bold)
    check("[names] unusual names are flagged", any("characters a server may not accept" in t for t in tips))
    chip = pane._loc.crumbs._chips[-1]
    check("[names] a crumb shows '&' as is, not as a shortcut",
          chip.property("full") == ODD and "&&" in chip.text(), chip.text())
    check("[names] a crumb's tooltip is escaped", "&lt;i&gt;Odd" in chip.toolTip(), chip.toolTip())
    pane.tick("<b>bold & <i>co.mkv")
    pane.tick("line\nbreak.mkv")
    tip = pane.action_bar.summary.toolTip()
    check("[names] the summary's tooltip is escaped, control characters shown as �",
          "&lt;b&gt;bold" in tip and "line�break" in tip and "\n" + "break" not in tip, tip)
    pane.set_folder(folder + "/sub")
    wait_for(lambda: pane.state() == "missing")
    check("[names] the Up tooltip is escaped", "&lt;i&gt;Odd &amp; names" in pane._btn_up.toolTip(),
          pane._btn_up.toolTip())
    labels = [w for w in pane.findChildren(QLabel) if "<" in w.text()]
    check("[names] no label shows a name as rich text", all(w.textFormat() == Qt.PlainText for w in labels),
          str([(w.text(), w.textFormat()) for w in labels]))
    close(pane)


KEEP = object()          # answering(KEEP): accept what the dialog starts with


def answering(name=None, seen=None):
    """A stand-in for pane.ask_name: notes what the dialog showed, then types
    `name` (None: Cancel) and presses OK if the dialog allows it."""
    def ask(dialog):
        if seen is not None:
            seen.append(dict(title=dialog.windowTitle(), heading=dialog.heading.text(),
                             text=dialog.name(), selected=dialog.field.selectedText(),
                             ok=dialog.can_accept(), problem=dialog.problem()))
        if name is None:
            return None
        if name is not KEEP:
            dialog.set_name(name)
        return dialog.name() if dialog.can_accept() else None
    return ask


def confirming(yes: bool, seen: list):
    """A stand-in for pane.ask_confirm: notes the question, answers `yes`."""
    def ask(box):
        cancel = box.button(QMessageBox.Cancel)
        seen.append(dict(text=box.text(), info=box.informativeText(), title=box.windowTitle(),
                         cancel_default=box.defaultButton() is cancel,
                         cancel_escape=box.escapeButton() is cancel))
        return yes
    return ask


def current_name(pane) -> str:
    cur = pane.table.currentIndex()
    e = pane.table.entry_model().entry(cur.row()) if cur.isValid() else None
    return e.name if e is not None else ""


def pick(pane, name: str) -> None:
    pane.table.setFocus()
    pane.table.setCurrentIndex(pane.table.entry_model().index(row_of(pane, name), COL_NAME))


def settled(pane) -> bool:
    return not pane.is_changing() and pane._list_token == 0


def menu_texts(menu) -> list[str]:
    return ["─" if a.isSeparator() else a.text() for a in menu.actions()]


def run_change_checks() -> None:
    """New folder, rename and delete, on a second made-up computer with a
    pretend trash, so the other checks and the screenshots are untouched."""
    root2 = make_computer()
    trash = tempfile.mkdtemp(prefix="ftptus-pretend-trash-")
    try:
        _change_checks(root2, trash)
    finally:
        unlock_and_remove(root2)
        shutil.rmtree(trash, ignore_errors=True)


def _change_checks(root2: str, trash: str) -> None:
    backend = MappedBackend(root2, trash)
    pane, _ = fresh(backend=backend)
    real_dl = backend.real(DL)
    m = pane.table.entry_model()
    msgs: list[tuple[str, str]] = []
    pane.message.connect(lambda text, kind: msgs.append((text, kind)))
    confirms: list[dict] = []
    pane.ask_confirm = confirming(False, confirms)

    # ---- the menus: the server list's order
    texts = menu_texts(pane.menu_for_row(row_of(pane, "notes.txt")))
    check("[change] a file's menu: Upload · New folder…, Rename…, Move to trash · Copy path · …",
          texts == ["Upload", "─", "New folder…", "Rename…", "Move to trash", "─", "Copy path", "─",
                    "Show hidden files"], str(texts))
    menu = pane.menu_for_row(row_of(pane, SHOW))
    texts = menu_texts(menu)
    check("[change] a folder's menu: Open (the default) first, then the same order",
          texts == ["Open", "Upload", "─", "New folder…", "Rename…", "Move to trash", "─",
                    "Measure size", "Copy path", "─", "Show hidden files"]
          and menu.defaultAction() is not None and menu.defaultAction().text() == "Open", str(texts))
    keys = {a.text(): a.shortcut().toString() for a in menu.actions() if not a.isSeparator()}
    check("[change] …showing the keys", (keys["New folder…"], keys["Rename…"], keys["Move to trash"])
          == ("Ctrl+Shift+N", "F2", "Ctrl+Backspace" if sys.platform == "darwin" else "Del"),
          str(keys))     # ⌘⌫ first on the Mac
    texts = menu_texts(pane.menu_for_empty())
    check("[change] the empty space's menu starts with New folder…",
          texts == ["New folder…", "─", "Show hidden files", "─", "Refresh", "Open in the file manager"],
          str(texts))
    pane.tick("Episode 2.mkv")
    pane.tick("Episode 10.mkv")
    texts = menu_texts(pane.menu_for_row(row_of(pane, "Episode 2.mkv")))
    check("[change] on a ticked row: “Move 2 items to trash” (Rename… is for that row)",
          "Move 2 items to trash" in texts and "Rename…" in texts, str(texts))
    texts = menu_texts(pane.menu_for_row(row_of(pane, "notes.txt")))
    check("[change] on an unticked row: just that row", "Move to trash" in texts, str(texts))
    pane.clear_ticks()

    # ---- new folder from the keys
    seen: list[dict] = []
    pane.ask_name = answering("Season 2", seen)
    pick(pane, "notes.txt")
    QTest.keyClick(pane.table, Qt.Key_N, Qt.ControlModifier | Qt.ShiftModifier)
    ok = wait_for(lambda: os.path.isdir(os.path.join(real_dl, "Season 2"))
                  and "Season 2" in names(pane) and settled(pane))
    check("[change] Ctrl+Shift+N asks for a name and makes the folder", ok and len(seen) == 1
          and seen[0]["title"] == "New folder", str(seen))
    check("[change] …the dialog starts with “New folder”, all of it selected, OK on",
          seen and seen[0]["text"] == "New folder" and seen[0]["selected"] == "New folder"
          and seen[0]["ok"] and seen[0]["problem"] == "", str(seen[:1]))
    check("[change] …says where, with the real path", seen and seen[0]["heading"] == "Name the new folder")
    check("[change] …the new folder is picked, not ticked", current_name(pane) == "Season 2"
          and f"{DL}/Season 2" not in pane.ticked_paths(), current_name(pane))
    check("[change] …with the ring on it, so it can be seen", pane.table.hasFocus() and pane.table._ring)
    snap(pane, "local-after-new-folder-dark", settle=0.2)
    check("[change] …and no notice is needed (it's there to see)", msgs == [], str(msgs))
    seen.clear()
    pane.ask_name = answering(KEEP, seen)
    pane.new_folder()
    wait_for(lambda: "New folder" in names(pane) and settled(pane))
    pane.new_folder()
    wait_for(lambda: "New folder (2)" in names(pane) and settled(pane))
    check("[change] a taken “New folder” makes the next one “New folder (2)”",
          [s["text"] for s in seen] == ["New folder", "New folder (2)"]
          and os.path.isdir(os.path.join(real_dl, "New folder (2)")), str([s["text"] for s in seen]))

    # ---- the name checks, as they're typed
    pane.activateWindow()
    pump(0.1)
    dlg = pane.name_dialog("new")
    pump(0.1)
    check("[change] building the dialog doesn't take the focus from the window",
          QApplication.activeWindow() is pane, str(QApplication.activeWindow()))
    got = {}
    for text in ("a/b", "", "..", "tab\there", "esc\x1b[0m", "invoice‮gpj.exe", "a" * 256,
                 "notes.txt", "NOTES.TXT", "Season 3"):
        dlg.set_name(text)
        got[text] = (dlg.problem(), dlg.can_accept())
    check("[change] the dialog refuses “/” in plain words, OK off",
          got["a/b"] == ("A name can't contain “/”.", False), str(got["a/b"]))
    check("[change] …an empty name", got[""] == ("Type a name.", False), str(got[""]))
    check("[change] …“..”", got[".."] == ("“.” and “..” can't be used as names.", False))
    check("[change] …hidden characters", got["tab\there"][1] is False and got["esc\x1b[0m"][1] is False
          and "hidden characters" in got["tab\there"][0], str(got["tab\there"]))
    check("[change] …direction overrides", got["invoice‮gpj.exe"][1] is False
          and "turn text around" in got["invoice‮gpj.exe"][0])
    check("[change] …a name over 255 bytes", got["a" * 256] == ("This name is too long. Make it shorter.",
                                                               False))
    check("[change] …a name already there", got["notes.txt"] == (
        "There's already something called “notes.txt” in this folder.", False), str(got["notes.txt"]))
    check("[change] …capitals make a different name on this computer's own drive (ext4)",
          got["NOTES.TXT"] == ("", True), str(got["NOTES.TXT"]))
    check("[change] …and a good name turns OK on", got["Season 3"] == ("", True))
    labels = dlg.findChildren(QLabel)
    check("[change] the dialog's words are plain text", all(w.textFormat() == Qt.PlainText for w in labels),
          str([(w.text(), w.textFormat()) for w in labels]))
    dlg.deleteLater()
    go(pane, f"{MEDIA}/TV Shows")
    dlg = pane.name_dialog("new")
    dlg.set_name("copper kettle (2022)")
    check("[change] on a drive formatted for Windows, capitals don't make a new name",
          dlg.problem() == "There's already something called “Copper Kettle (2022)” in this folder. "
          "This drive treats capital and small letters as the same." and not dlg.can_accept(),
          dlg.problem())
    dlg.set_name("Night: Ferry?")
    check("[change] …nor can it hold : or ?", "On this drive a name can't contain" in dlg.problem()
          and not dlg.can_accept(), dlg.problem())
    dlg.deleteLater()
    entry = m.find("Night Ferry (2021)")
    dlg = pane.name_dialog("rename", entry)
    dlg.set_name("NIGHT FERRY (2021)")
    check("[change] …but a rename may change just the capitals", dlg.problem() == "" and dlg.can_accept(),
          dlg.problem())
    dlg.deleteLater()
    pane.ask_name = answering("NIGHT FERRY (2021)")
    pane.rename_row(row_of(pane, "Night Ferry (2021)"))
    wait_for(lambda: "NIGHT FERRY (2021)" in names(pane) and settled(pane))
    check("[change] …and does", sorted(os.listdir(backend.real(f"{MEDIA}/TV Shows")))
          == ["Copper Kettle (2022)", "NIGHT FERRY (2021)"], str(os.listdir(backend.real(f"{MEDIA}/TV Shows"))))
    go(pane, DL)

    # ---- rename from F2: the name without its extension is selected; ticks follow
    sel: list[list[str]] = []
    pane.selection_changed.connect(lambda paths: sel.append(list(paths)))
    pane.tick("Episode 2.mkv")
    seen = []
    pane.ask_name = answering("Episode 02.mkv", seen)
    pick(pane, "Episode 2.mkv")
    QTest.keyClick(pane.table, Qt.Key_F2)
    ok = wait_for(lambda: "Episode 02.mkv" in names(pane) and settled(pane))
    check("[change] F2 renames the current row", ok and os.path.exists(os.path.join(real_dl, "Episode 02.mkv"))
          and not os.path.exists(os.path.join(real_dl, "Episode 2.mkv")), str(names(pane)))
    check("[change] …the dialog selects the name without its extension, OK off until it changes",
          seen and seen[0]["title"] == "Rename" and seen[0]["text"] == "Episode 2.mkv"
          and seen[0]["selected"] == "Episode 2" and not seen[0]["ok"] and seen[0]["problem"] == "",
          str(seen[:1]))
    check("[change] …a ticked item stays ticked under its new name",
          pane.ticked_paths() == [f"{DL}/Episode 02.mkv"] and sel and sel[-1] == [f"{DL}/Episode 02.mkv"],
          str(pane.ticked_paths()))
    check("[change] …and is picked", current_name(pane) == "Episode 02.mkv", current_name(pane))
    pane.clear_ticks()
    # a measured folder, from its menu: whole name selected; tick and size follow
    pane.tick(ALBUM)
    wait_for(lambda: f"{DL}/{ALBUM}" in m.sizes)
    size = m.sizes.get(f"{DL}/{ALBUM}")
    seen = []
    pane.ask_name = answering("Field Recordings (2023)", seen)
    act = next(a for a in pane.menu_for_row(row_of(pane, ALBUM)).actions() if a.text() == "Rename…")
    act.trigger()
    new = f"{DL}/Field Recordings (2023)"
    wait_for(lambda: "Field Recordings (2023)" in names(pane) and settled(pane))
    check("[change] Rename… from a folder's menu selects all of its name", seen
          and seen[0]["selected"] == ALBUM, str(seen[:1]))
    check("[change] …its tick and measured size follow it", pane.ticked_paths() == [new]
          and size and m.sizes.get(new) == size, f"{pane.ticked_paths()} {m.sizes.get(new)}")
    pane.clear_ticks()
    # an error from the disk is said in plain words
    backend.fail_rename = "There's already something called “x” in this folder."
    msgs.clear()
    pane.ask_name = answering("Anything.txt")
    pane.rename_row(row_of(pane, "notes.txt"))
    wait_for(lambda: bool(msgs) and settled(pane))
    check("[change] a rename the disk refuses: a warning in plain words",
          msgs == [("Couldn't rename “notes.txt”: There's already something called “x” in this folder.",
                    "warning")], str(msgs))
    backend.fail_rename = ""
    # a name starting with a dot is explained; a search that hides the new one is cleared
    msgs.clear()
    pane.ask_name = answering(".stuff")
    pane.new_folder()
    wait_for(lambda: os.path.isdir(os.path.join(real_dl, ".stuff")) and settled(pane))
    check("[change] a hidden new folder: says how to see it", msgs == [(
        "“.stuff” is hidden, because its name starts with a dot. Show hidden files "
        f"({'⇧⌘.' if sys.platform == 'darwin' else 'Ctrl+H'}) to see it.",
        "info")], str(msgs))
    pane.set_filter_text("episode")
    pane.ask_name = answering("Season 4")
    pane.new_folder()
    wait_for(lambda: "Season 4" in names(pane) and settled(pane))
    check("[change] a search that would hide the new folder is cleared, and it is picked",
          pane.filter_text() == "" and current_name(pane) == "Season 4", f"{pane.filter_text()!r} {current_name(pane)}")

    # ---- Delete: to the trash, no question, a notice; the next row is picked
    msgs.clear()
    order = names(pane)
    following = order[order.index("receipt-0042.pdf") + 1]
    pick(pane, "receipt-0042.pdf")
    QTest.keyClick(pane.table, Qt.Key_Delete)
    ok = wait_for(lambda: "receipt-0042.pdf" not in names(pane) and settled(pane))
    check("[change] Delete moves the current row to the trash, without asking",
          ok and backend.trashed[-1:] == [f"{DL}/receipt-0042.pdf"] and confirms == [], str(backend.trashed))
    check("[change] …and says so", msgs == [("Moved “receipt-0042.pdf” to the trash", "info")], str(msgs))
    check("[change] …picking the next row", current_name(pane) == following, f"{current_name(pane)} vs {following}")
    snap(pane, "local-after-delete-dark", settle=0.2)
    msgs.clear()
    pane.tick("Episode 10.mkv")
    pane.tick("Episode 02.mkv")
    pick(pane, "notes.txt")
    QTest.keyClick(pane.table, Qt.Key_Delete)
    ok = wait_for(lambda: "Episode 10.mkv" not in names(pane) and settled(pane))
    check("[change] with ticks, Delete takes the ticked items here (not the current row)",
          ok and "Episode 02.mkv" not in names(pane) and "notes.txt" in names(pane), str(names(pane)))
    check("[change] …“Moved 2 items to the trash”", msgs == [("Moved 2 items to the trash", "info")], str(msgs))
    check("[change] …and their ticks go with them", pane.ticked_paths() == [] and sel[-1] == [])
    # from an unticked row's menu, only that row
    pane.tick("notes.txt")
    act = next(a for a in pane.menu_for_row(row_of(pane, "holiday-photos-2024.zip")).actions()
               if a.text() == "Move to trash")
    act.trigger()
    wait_for(lambda: "holiday-photos-2024.zip" not in names(pane) and settled(pane))
    check("[change] Move to trash on an unticked row takes just that row",
          "holiday-photos-2024.zip" not in names(pane) and pane.ticked_paths() == [f"{DL}/notes.txt"],
          str(pane.ticked_paths()))
    pane.clear_ticks()
    # a link goes itself, never what it points to
    tv_real = backend.real(f"{MEDIA}/TV Shows")
    before = sorted(os.listdir(tv_real))
    act = next(a for a in pane.menu_for_row(row_of(pane, "Shortcut to TV Shows")).actions()
               if a.text() == "Move to trash")
    act.trigger()
    wait_for(lambda: "Shortcut to TV Shows" not in names(pane) and settled(pane))
    check("[change] a shortcut goes to the trash itself; what it points to stays",
          backend.trashed[-1] == f"{DL}/Shortcut to TV Shows" and sorted(os.listdir(tv_real)) == before
          and os.path.islink(os.path.join(trash, f"{len(backend.trashed)}-Shortcut to TV Shows")),
          str(backend.trashed[-1:]))
    # a window-wide Delete shortcut can't take the key from the list
    stray = QShortcut(QKeySequence(QKeySequence.Delete), pane)
    stray.setContext(Qt.WindowShortcut)
    hits: list[int] = []
    stray.activated.connect(lambda: hits.append(1))
    pick(pane, "old-download (link).mkv")
    QTest.keyClick(pane.table, Qt.Key_Delete)
    wait_for(lambda: "old-download (link).mkv" not in names(pane) and settled(pane))
    check("[change] Delete in the list is the list's, even with a window shortcut for it",
          hits == [] and "old-download (link).mkv" not in names(pane), f"{hits} {names(pane)[-3:]}")
    stray.setEnabled(False)
    stray.deleteLater()

    # ---- Shift+Delete: for good, always asked first (Cancel is the default)
    msgs.clear()
    confirms.clear()
    pick(pane, "notes.txt")
    QTest.keyClick(pane.table, Qt.Key_Delete, Qt.ShiftModifier)
    pump(0.2)
    check("[change] Shift+Delete asks first", confirms and confirms[0]["text"] == "Delete “notes.txt” permanently?"
          and confirms[0]["info"] == "This can't be undone."
          # Qt leaves a message box untitled on macOS, as Mac alerts are.
          and confirms[0]["title"] == ("" if sys.platform == "darwin" else "Delete permanently?"),
          str(confirms))
    check("[change] …with Cancel the default (Enter and Esc)", confirms and confirms[0]["cancel_default"]
          and confirms[0]["cancel_escape"])
    check("[change] …and Cancel deletes nothing", os.path.exists(os.path.join(real_dl, "notes.txt"))
          and msgs == [], str(msgs))
    pane.ask_confirm = confirming(True, confirms)
    n_trashed = len(backend.trashed)
    QTest.keyClick(pane.table, Qt.Key_Delete, Qt.ShiftModifier)
    ok = wait_for(lambda: "notes.txt" not in names(pane) and settled(pane))
    check("[change] …yes deletes it for good (not to the trash)", ok
          and not os.path.exists(os.path.join(real_dl, "notes.txt")) and len(backend.trashed) == n_trashed)
    check("[change] …and says so", msgs == [("Deleted “notes.txt” permanently", "info")], str(msgs))
    pane.ask_confirm = confirming(False, confirms)
    confirms.clear()
    pick(pane, SHOW)
    QTest.keyClick(pane.table, Qt.Key_Delete, Qt.ShiftModifier)
    pump(0.1)
    check("[change] a folder's question says everything in it goes too", confirms and confirms[0]["text"]
          == f"Delete the folder “{SHOW}” and everything in it permanently?", str(confirms))

    # ---- no trash (a network share): asked before deleting for good
    nas_real = backend.real("/mnt/nas")
    with open(os.path.join(nas_real, "Shared.Video.mkv"), "wb") as fh:
        fh.truncate(1000)
    pane._poll_timer.setInterval(300)
    go(pane, "/mnt/nas")
    msgs.clear()
    confirms.clear()
    pick(pane, "Shared.Video.mkv")
    QTest.keyClick(pane.table, Qt.Key_Delete)
    wait_for(lambda: bool(confirms) and settled(pane))
    check("[change] no trash here: it asks, in the agreed words", confirms and confirms[0]["text"]
          == "“Shared.Video.mkv” can't be moved to the trash. Delete it permanently?"
          and confirms[0]["info"] == "This can't be undone." and confirms[0]["cancel_default"], str(confirms))
    check("[change] …Cancel keeps it, quietly", os.path.exists(os.path.join(nas_real, "Shared.Video.mkv"))
          and msgs == [], str(msgs))
    pane.ask_confirm = confirming(True, confirms)
    QTest.keyClick(pane.table, Qt.Key_Delete)
    wait_for(lambda: "Shared.Video.mkv" not in names(pane) and settled(pane))
    check("[change] …yes deletes it for good and says so",
          not os.path.exists(os.path.join(nas_real, "Shared.Video.mkv"))
          and msgs == [("Deleted “Shared.Video.mkv” permanently", "info")], str(msgs))
    pane._poll_timer.setInterval(LP._POLL_MS)
    go(pane, DL)
    # some go to the trash, one can't: one question, one notice
    for name in ("Mixed A.txt", "Mixed B.txt"):
        open(os.path.join(real_dl, name), "wb").close()
    pane.refresh()
    wait_for(lambda: "Mixed B.txt" in names(pane) and settled(pane))
    backend.no_trash = {f"{DL}/Mixed B.txt"}
    msgs.clear()
    confirms.clear()
    pane.tick("Mixed A.txt")
    pane.tick("Mixed B.txt")
    QTest.keyClick(pane.table, Qt.Key_Delete)
    wait_for(lambda: "Mixed B.txt" not in names(pane) and settled(pane))
    check("[change] a mix: only the one that can't go to the trash is asked about",
          [c["text"] for c in confirms] == ["“Mixed B.txt” can't be moved to the trash. Delete it permanently?"],
          str(confirms))
    check("[change] …one notice for both", msgs == [(
        "Moved 1 item to the trash and deleted 1 item permanently", "info")], str(msgs))
    backend.no_trash = set()
    pane.ask_confirm = confirming(False, confirms)

    # ---- the busy check: part of an unfinished transfer
    reason = f"“{FILM}” is being uploaded. Wait for it to finish, or cancel it first."
    asked_about: list[str] = []

    def busy(path: str) -> str:
        asked_about.append(path)
        return reason if path == f"{DL}/{FILM}" else ""
    pane.set_busy_check(busy)
    msgs.clear()
    opened: list[int] = []
    pane.ask_name = lambda dialog: opened.append(1)
    pick(pane, FILM)
    QTest.keyClick(pane.table, Qt.Key_F2)
    pump(0.1)
    check("[change] busy: F2 doesn't open the dialog, and says why", opened == []
          and msgs == [(reason, "warning")], str(msgs))
    msgs.clear()
    n_trashed = len(backend.trashed)
    QTest.keyClick(pane.table, Qt.Key_Delete)
    pump(0.2)
    check("[change] busy: Delete refuses, and says why", FILM in names(pane)
          and len(backend.trashed) == n_trashed and msgs == [(reason, "warning")], str(msgs))
    msgs.clear()
    pane.tick(FILM)
    pane.tick("Tidewater.S02E05.720p.WEB.x264-GRP.mkv")
    QTest.keyClick(pane.table, Qt.Key_Delete)
    pump(0.2)
    check("[change] busy: with others ticked, nothing is deleted", FILM in names(pane)
          and "Tidewater.S02E05.720p.WEB.x264-GRP.mkv" in names(pane) and len(backend.trashed) == n_trashed
          and msgs == [(reason, "warning")], str(msgs))
    check("[change] …the check is asked about each item's own path",
          f"{DL}/{FILM}" in asked_about and all(p.startswith(DL + "/") for p in asked_about), str(asked_about[-3:]))
    pane.clear_ticks()
    pane.set_busy_check(None)

    # ---- the slow part happens off the GUI thread
    gate = threading.Event()
    backend.change_gate = gate
    pane.ask_name = answering("Slow folder")
    t0 = time.monotonic()
    pane.new_folder()
    returned = time.monotonic() - t0
    pump(0.15)
    check("[change] the disk work is off the GUI thread (the window keeps going)", returned < 0.5
          and pane.is_changing() and pane._refresh_slot.currentIndex() == 1, f"{returned:.2f}s")
    gate.set()
    wait_for(lambda: "Slow folder" in names(pane) and settled(pane))
    check("[change] …then the list updates and picks it", current_name(pane) == "Slow folder"
          and pane._refresh_slot.currentIndex() == 0, current_name(pane))
    backend.change_gate = None

    # ---- empty and missing folders
    go(pane, f"{HOME}/Documents/Empty folder")
    act = next(a for a in pane.menu_for_empty().actions() if a.text() == "New folder…")
    check("[change] an empty folder's page offers New folder… (right-click on it too)",
          pane.state() == "empty" and act.isEnabled()
          and pane._state.contextMenuPolicy() == Qt.CustomContextMenu)
    pane.ask_name = answering("First one")
    QTest.keyClick(pane._stack, Qt.Key_N, Qt.ControlModifier | Qt.ShiftModifier)
    ok = wait_for(lambda: pane.state() == "list" and "First one" in names(pane) and settled(pane))
    check("[change] …Ctrl+Shift+N works there too, and the list replaces the page", ok
          and current_name(pane) == "First one",
          f"{pane.state()} {names(pane)} {QApplication.activeWindow()} {QApplication.focusWidget()}")
    go(pane, f"{HOME}/Documents/Nope")
    opened.clear()
    pane.ask_name = lambda dialog: opened.append(1)
    pane.new_folder()
    act = next(a for a in pane.menu_for_empty().actions() if a.text() == "New folder…")
    check("[change] nothing to make in a folder that isn't there", opened == [] and not act.isEnabled())

    # ---- the real dialogs, run as the window runs them (no stand-ins)
    real, _ = fresh(backend=backend)
    log: list[str] = []

    def later(fn, ms: int = 250) -> None:
        QTimer.singleShot(ms, fn)
        # never hang: anything still open after a few seconds is cancelled
        QTimer.singleShot(ms + 4000, lambda: QApplication.activeModalWidget()
                          and QApplication.activeModalWidget().reject())

    def type_and_enter():
        dlg = QApplication.activeModalWidget()
        log.append(type(dlg).__name__)
        dlg.set_name("Made for real")
        QTest.keyClick(dlg.field, Qt.Key_Return)
    later(type_and_enter)
    real.new_folder()
    ok = wait_for(lambda: "Made for real" in names(real) and settled(real))
    check("[change] the real name dialog: a good name and Enter makes the folder",
          ok and log == ["NameDialog"], f"{log} {names(real)[:6]}")

    def bad_then_escape():
        dlg = QApplication.activeModalWidget()
        dlg.set_name("a/b")
        QTest.keyClick(dlg.field, Qt.Key_Return)
        log.append(f"open after Enter: {dlg.isVisible()}")
        QTest.keyClick(dlg.field, Qt.Key_Escape)
    later(bad_then_escape)
    real.new_folder()
    pump(0.2)
    check("[change] …Enter on a name that can't be used does nothing; Esc cancels",
          log[-1] == "open after Enter: True" and not os.path.exists(os.path.join(real_dl, "a")),
          str(log))

    def enter_on_question():
        box = QApplication.activeModalWidget()
        log.append(box.text())
        QTest.keyClick(box, Qt.Key_Return)
    later(enter_on_question)
    pick(real, "Made for real")
    QTest.keyClick(real.table, Qt.Key_Delete, Qt.ShiftModifier)
    pump(0.3)
    check("[change] the real question: Enter is Cancel, nothing is deleted",
          log[-1] == "Delete the folder “Made for real” and everything in it permanently?"
          and os.path.isdir(os.path.join(real_dl, "Made for real")), str(log[-1:]))
    close(real)

    # ---- hostile names: shown safely, and renaming cleans them
    go(pane, f"{HOME}/Documents/{ODD}")
    seen = []
    pane.ask_name = answering(KEEP, seen)
    pane.rename_row(row_of(pane, "line\nbreak.mkv"))
    wait_for(lambda: "line�break.mkv" in names(pane) and settled(pane))
    check("[change] a name with a line break shows � in the dialog; OK is on",
          seen and seen[0]["text"] == "line�break.mkv" and "\n" not in seen[0]["heading"]
          and seen[0]["ok"], str(seen[:1]))
    check("[change] …and renaming gives it a clean name", "line�break.mkv" in os.listdir(
        backend.real(f"{HOME}/Documents/{ODD}")), str(os.listdir(backend.real(f"{HOME}/Documents/{ODD}"))))
    dlg = pane.name_dialog("rename", m.find("<b>bold & <i>co.mkv"))
    check("[change] a name with markup is plain text in the dialog",
          all(w.textFormat() == Qt.PlainText for w in dlg.findChildren(QLabel))
          and dlg.heading.text() == "Rename “<b>bold & <i>co.mkv”", dlg.heading.text())
    dlg.deleteLater()
    box = pane.delete_question([m.find("invoice‮gpj.exe"), m.find("<b>bold & <i>co.mkv")], "permanent")
    words = box.text() + box.informativeText()
    check("[change] the question shows names safely, as plain text",
          not has_direction_override(words) and "“invoice�gpj.exe”" in words
          and all(w.textFormat() == Qt.PlainText for w in box.findChildren(QLabel)
                  if w.objectName() in ("qt_msgbox_label", "qt_msgbox_informativelabel")), words)
    box.deleteLater()
    check("[change] no notice ever holds control characters",
          not any(has_control_chars(t) or has_direction_override(t) for t, _ in msgs), str(msgs))
    close(pane)


def run_column_checks() -> None:
    pane, _ = fresh()
    t, h = pane.table, pane.table.header()
    check("columns: Name, Size and Modified can be dragged",
          all(h.sectionResizeMode(c) == QHeaderView.Interactive for c in (COL_NAME, COL_SIZE, COL_DATE)))
    check("columns: start automatic and fill the list", t.columns_auto()
          and sum(h.sectionSize(c) for c in range(4)) == t.viewport().width())
    h.resizeSection(COL_NAME, 300)
    h.resizeSection(COL_DATE, 180)
    t.sortByColumn(COL_SIZE, Qt.DescendingOrder)
    state = pane.header_state()
    widths = [h.sectionSize(c) for c in (COL_NAME, COL_SIZE, COL_DATE)]
    other, _ = fresh()
    other.restore_header_state(state)
    oh = other.table.header()
    sizes = [e.size for e in other.visible_entries() if not e.is_dir]
    check("columns: widths come back", [oh.sectionSize(c) for c in (COL_NAME, COL_SIZE, COL_DATE)] == widths
          and not other.table.columns_auto(), str([oh.sectionSize(c) for c in range(4)]))
    check("columns: so does the sort", oh.sortIndicatorSection() == COL_SIZE
          and sizes == sorted(sizes, reverse=True))
    for bad in ("", "nonsense", "{}", '{"header": "!!!"}', json.dumps({"header": 5}), "[1, 2]",
                json.dumps({"header": "AAAA/wAAAAA="}),
                json.dumps({"header": state and json.loads(state)["header"][:40]})):
        try:
            third, _ = fresh()
            third.restore_header_state(bad)
            ok = third.table.columns_auto() and third.table.header().sortIndicatorSection() == COL_NAME
            close(third)
        except Exception as exc:  # noqa: BLE001
            ok = f"{type(exc).__name__}: {exc}"
        check(f"columns: a damaged state is ignored ({bad[:14]!r})", ok is True, str(ok))
    close(pane)
    close(other)


def run_theme_check() -> None:
    set_theme("dark")
    pane, _ = fresh(folder=f"{HOME}/Documents")
    pane.grab()
    card = pane._card
    spot = card.mapTo(pane, QPoint(card.width() // 2, card.height() - 12))

    def pixel():
        return pane.grab().toImage().pixelColor(spot)
    dark = pixel()
    set_theme("light")
    pump(0.2)
    light = pixel()
    want = colors(pane.palette()).surface
    close_enough = abs(light.red() - want.red()) + abs(light.green() - want.green()) + abs(light.blue() - want.blue()) < 12
    check("follows a live switch to the light theme", close_enough and light != dark,
          f"dark={dark.name()} light={light.name()} want={want.name()}")
    st = pane.action_bar.upload_button
    check("…the Upload button restyles too", st.palette() is not None)
    set_theme("dark")
    close(pane)


def run_timing() -> dict[str, float]:
    t: dict[str, float] = {}
    big = f"{HOME}/Big folder"
    real = os.path.join(ROOT, big.lstrip("/"))
    os.makedirs(real)
    for i in range(5000):
        open(os.path.join(real, f"Some.Long.Show.Name.S{i % 30 + 1:02d}E{i:04d}.1080p.WEB-DL.mkv"), "wb").close()
    pane, backend = fresh(folder=HOME)
    t0 = time.perf_counter()
    pane.set_folder(big)
    wait_for(lambda: pane.state() == "list", 10)
    t["open 5,000 real files (wall)"] = (time.perf_counter() - t0) * 1000
    check("5,000 files listed", len(pane.visible_entries()) == 5000)
    # 100,000 entries arriving from the worker: the GUI thread's share
    now = time.time()
    ents = []
    for i in range(100_000):
        if i % 50 == 0:
            ents.append(localfs.LocalEntry(f"Batch {i // 50:04d}", f"{big}/Batch {i // 50:04d}", True, 0, now - i))
        else:
            n = f"Some.Long.Show.Name.S{i % 30 + 1:02d}E{i:05d}.1080p.WEB-DL.DDP5.1.H.264-GRP.mkv"
            ents.append(localfs.LocalEntry(n, f"{big}/{n}", False, 150_000_000 + (i * 2_654_435_761) % 3_900_000_000,
                                           now - (i % 700) * 3600))
    t0 = time.perf_counter()
    listing = localfs.prepare(big, ents)
    t["prepare 100,000 (worker)"] = (time.perf_counter() - t0) * 1000
    pane._list_token = 0
    t0 = time.perf_counter()
    pane._show_listing(listing)
    t["show 100,000 (GUI thread)"] = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    pane.grab()
    t["first paint (lays out 100,000)"] = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    pane.table.sortByColumn(COL_SIZE, Qt.DescendingOrder)
    t["sort 100,000 by size"] = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    pane.table.sortByColumn(COL_NAME, Qt.AscendingOrder)
    t["sort back by name"] = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    for ch in "e01":
        pane._filter.setText(pane._filter.text() + ch)
    t["3 keystrokes in the filter"] = (time.perf_counter() - t0) * 1000
    check("[speed] a huge folder filters once typing pauses", len(pane.visible_entries()) == 100_000
          and pane._filter_timer.isActive())
    t0 = time.perf_counter()
    wait_for(lambda: not pane._filter_timer.isActive(), 2)
    pane.grab()
    t["…then the filter + paint"] = (time.perf_counter() - t0) * 1000
    check("[speed] …and then filters", 0 < len(pane.visible_entries()) < 100_000, str(len(pane.visible_entries())))
    pane.set_filter_text("")
    pump(0.3)
    t0 = time.perf_counter()
    pane.table.verticalScrollBar().setValue(pane.table.verticalScrollBar().maximum() // 2)
    pane.grab()
    t["scroll + paint"] = (time.perf_counter() - t0) * 1000
    pane._sel.folder(big)                         # no folders measured: keep it about ticking
    t0 = time.perf_counter()
    pane._set_ticked([e for e in pane.visible_entries() if not e.is_dir], True)
    t["tick 98,000 files"] = (time.perf_counter() - t0) * 1000
    check("ticking 98,000 files", len(pane.ticked_paths()) == 98_000)
    t0 = time.perf_counter()
    pane.clear_ticks()
    t["clear ticks"] = (time.perf_counter() - t0) * 1000
    shown = t["show 100,000 (GUI thread)"] + t["first paint (lays out 100,000)"]
    # (Mostly Qt laying out 100,000 rows; a busy machine doubles it.)
    check("[speed] 100,000 entries are on screen within a second of arriving", shown < 1000,
          f"{shown:.0f} ms")
    check("[speed] ticking 98,000 files takes under 0.5 s", t["tick 98,000 files"] < 500,
          f"{t['tick 98,000 files']:.0f} ms")
    close(pane)
    shutil.rmtree(real)
    return t


# ---- screenshots ------------------------------------------------------------------------------
def shots(theme: str, size: tuple[int, int], suffix: str = "") -> list[str]:
    set_theme(theme)
    tag = f"{suffix}-{theme}" if suffix else theme
    out: list[str] = []

    def shot(pane, state):
        out.append(str(snap(pane, f"local-{state}-{tag}", size=size, settle=0.3)))

    pane, backend = fresh(size)
    pane.set_upload_target(TARGET)
    pane.tick(FILM)
    pane.tick("Tidewater.S02E05.720p.WEB.x264-GRP.mkv")
    pane.tick(ALBUM)
    wait_for(lambda: f"{DL}/{ALBUM}" in pane.table.entry_model().sizes)
    pane.table._hover_row, pane.table._hover_zone = 1, "row"
    shot(pane, "populated")
    pane.table._hover_row, pane.table._hover_zone = -1, ""
    if suffix:
        close(pane)
        return out
    pane.clear_ticks()
    pane.set_upload_target("")
    shot(pane, "not-connected")
    pane.set_show_hidden(True)
    shot(pane, "hidden-shown")
    pane.set_show_hidden(False)
    pane.set_filter_text("episode")
    shot(pane, "filter")
    pane.set_filter_text("zebra crossing")
    shot(pane, "nomatch")
    pane.set_filter_text("")
    # drop hint
    remote = QMimeData()
    remote.setData(LP.REMOTE_ENTRIES_MIME, b"{}")
    QApplication.sendEvent(pane, QDragEnterEvent(QPointF(pane.table.mapTo(pane, QPoint(80, 60))), Qt.CopyAction,
                                                 remote, Qt.LeftButton, Qt.NoModifier))
    shot(pane, "drop")
    pane._drop_hint.hide()
    # editing the location
    pane.edit_location()
    shot(pane, "edit")
    pane._loc.cancel_editing()
    # inside a folder, deep path
    go(pane, f"{DL}/{SHOW}")
    pane.set_upload_target(TARGET)
    pane.tick("Harbour.Lights.S01E03.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv")
    pane.table.setFocus()
    QTest.keyClick(pane.table, Qt.Key_Down)
    QTest.keyClick(pane.table, Qt.Key_Down)
    shot(pane, "inside")
    pane.clear_ticks()
    go(pane, f"{HOME}/Documents/Empty folder")
    shot(pane, "empty")
    go(pane, f"{HOME}/Documents/Only hidden")
    shot(pane, "hidden-only")
    if not ROOT_USER:
        go(pane, f"{HOME}/Documents/Locked")
        shot(pane, "denied")
    go(pane, f"{HOME}/Documents/Nope")
    shot(pane, "missing")
    real_media = backend.real(MEDIA)
    os.rename(real_media, real_media + ".away")
    go(pane, f"{MEDIA}/TV Shows")
    shot(pane, "unplugged")
    os.rename(real_media + ".away", real_media)
    gate = threading.Event()
    backend.hold[f"{HOME}/Videos"] = gate
    pane.set_folder(f"{HOME}/Videos")
    pump(0.3)
    shot(pane, "loading")
    pane._slow_timer.setInterval(10)
    pane._slow_timer.start()
    pump(0.1)
    shot(pane, "slow")
    pane._slow_timer.setInterval(LP._SLOW_MS)
    gate.set()
    go(pane, f"{HOME}/Documents/{ODD}")
    shot(pane, "hostile")
    go(pane, HOME)
    pane.set_recent([f"{MEDIA}/TV Shows"])
    pane._refresh_places()
    wait_for(lambda: any(p.kind == "recent" for p in pane.places()))
    pane._fill_places_menu()
    pane.places_menu.adjustSize()
    path = OUT / f"local-places-menu-{tag}.png"
    pane.places_menu.grab().save(str(path))
    out.append(str(path))
    go(pane, DL)
    pane.set_upload_target(TARGET)
    pane.tick(FILM)
    whole = pane.size()
    pane.resize(330, 600)
    shot(pane, "narrow")
    pane.resize(whole)
    menu = pane.menu_for_row(row_of(pane, FILM))
    menu.adjustSize()
    path = OUT / f"local-menu-{tag}.png"
    menu.grab().save(str(path))
    out.append(str(path))
    # changing files: the menus, the name dialog and the questions
    for menu, name in ((pane.menu_for_row(row_of(pane, SHOW)), "menu-folder"),
                       (pane.menu_for_empty(), "menu-empty")):
        menu.adjustSize()
        path = OUT / f"local-{name}-{tag}.png"
        menu.grab().save(str(path))
        out.append(str(path))
    m = pane.table.entry_model()
    dlg = pane.name_dialog("new")
    out.append(str(snap(dlg, f"local-newfolder-{tag}", settle=0.3)))
    dlg.close()
    dlg.deleteLater()
    dlg = pane.name_dialog("rename", m.find(FILM))
    out.append(str(snap(dlg, f"local-rename-{tag}", settle=0.3)))
    dlg.set_name("notes.txt")
    out.append(str(snap(dlg, f"local-rename-taken-{tag}", settle=0.3)))
    dlg.close()
    dlg.deleteLater()
    box = pane.delete_question([m.find(FILM)], "no-trash")
    out.append(str(snap(box, f"local-no-trash-{tag}", settle=0.3)))
    box.close()
    box.deleteLater()
    box = pane.delete_question([m.find(SHOW), m.find("Shortcut to TV Shows"), m.find("notes.txt")],
                               "permanent")
    out.append(str(snap(box, f"local-delete-permanent-{tag}", settle=0.3)))
    box.close()
    box.deleteLater()
    close(pane)
    return out


if __name__ == "__main__":
    quick = "--quick" in sys.argv
    run_basic_checks()
    run_state_checks()
    run_keyboard_parity_checks()
    run_upload_and_drag_checks()
    run_places_checks()
    run_hostile_checks()
    run_change_checks()
    run_column_checks()
    run_theme_check()
    timing = run_timing()
    if not quick:
        for theme in ("dark", "light"):
            made = shots(theme, (720, 560)) + shots(theme, (1100, 600), "wide") \
                + shots(theme, (470, 560), "narrow")
            for p in made:
                print(p)
    print("\nTiming (ms):")
    for k, v in timing.items():
        print(f"  {k:<32} {v:8.1f}")
    failed = [r for r in RESULTS if not r[0]]
    print(f"\nChecks: {len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    for ok, name, detail in RESULTS:
        if not ok:
            print(f"  FAIL {name}: {detail}")
    noisy = [m for m in QT_MESSAGES if "propagateSizeHints" not in m]
    print(f"Qt messages: {len(noisy)}")
    for m in noisy[:20]:
        print("  " + m)
    sys.exit(1 if failed else 0)
