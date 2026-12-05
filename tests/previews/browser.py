"""Preview + checks for the server browser (BrowserPanel).

Renders every state in dark and light at 1300x600 and 900x600 (and short
panels, 150-220 px tall), drives the panel with a fake controller
(listing_requested -> show_listing), checks the signals, the cross-folder
selection, the keyboard and the state pages' geometry, the tree from "/"
(lazy folders above, a folder the server won't list), hidden files, menus,
drag and drop both ways, reconnecting and reset(), and times a 4,096-row
folder.  No network, ever.

    python tests/previews/browser.py            # everything
    python tests/previews/browser.py --quick    # checks + timing only
"""
from __future__ import annotations

import json
import sys
import time
import warnings

from _harness import OUT, ROOT, fake_listing, install_fakes, make_app, pump, set_theme, snap

warnings.simplefilter("default")
app = make_app("dark")
install_fakes()

from PySide6.QtCore import (  # noqa: E402
    QByteArray, QEvent, QMimeData, QPoint, QPointF, QRect, Qt, QUrl, qInstallMessageHandler,
)
from PySide6.QtGui import (  # noqa: E402
    QContextMenuEvent, QDragEnterEvent, QDragMoveEvent, QDropEvent, QKeySequence, QMouseEvent,
)
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QHeaderView, QLabel, QToolButton  # noqa: E402

from ftptus.sftp import Listing, RemoteEntry  # noqa: E402
from ftptus.ui import browser as B  # noqa: E402
from ftptus.ui import theme  # noqa: E402

QT_MESSAGES: list[str] = []
qInstallMessageHandler(lambda mode, ctx, msg: QT_MESSAGES.append(f"{mode.name}: {msg}"))

NOW = time.time()
DAY = 86400


# ---- a fake server -------------------------------------------------------
def _e(parent: str, name: str, is_dir: bool, size: int = 0, age: float = 3600) -> RemoteEntry:
    return RemoteEntry(name, f"{parent}/{name}", is_dir, size, NOW - age)


def build_server() -> dict[str, list[RemoteEntry]]:
    fs: dict[str, list[RemoteEntry]] = {}
    root = list(fake_listing(ROOT).entries)
    root += [_e(ROOT, "TV Shows", True, age=DAY * 2), _e(ROOT, "Films", True, age=DAY * 9),
             _e(ROOT, "Nothing here yet", True, age=DAY * 60),
             _e(ROOT, "Everything (4,096 files)", True, age=DAY * 30)]
    fs[ROOT] = root
    pp = f"{ROOT}/Quiet.Harbor.The.Series.S01.1080p.VMEO.WEB-DL.AAC2.0.x264-NoGrp"
    fs[pp] = [_e(pp, f"Quiet.Harbor.The.Series.S01E{i:02d}.1080p.VMEO.WEB-DL.AAC2.0.x264-NoGrp.mkv",
                 False, 700_000_000 + i * 31_000_000, 3600 * 5) for i in range(1, 9)]
    bz = f"{ROOT}/Bramble 1080p [SUB]"
    fs[bz] = [_e(bz, "Extras", True, age=DAY * 3), _e(bz, "Subtitles", True, age=DAY * 3)] + [
        _e(bz, f"[SUB] Bramble {i:02d} (1080p).mkv", False, 1_100_000_000 + i * 7_000_000, DAY * 3)
        for i in range(1, 26)]
    ex = f"{bz}/Extras"
    fs[ex] = [_e(ex, "Creditless", True, age=DAY * 3), _e(ex, "Making of", True, age=DAY * 3),
              _e(ex, "Trailer.mkv", False, 88_000_000, DAY * 3)]
    fs[f"{ex}/Creditless"] = [_e(f"{ex}/Creditless", f"NCOP{i}.mkv", False, 140_000_000, DAY * 3)
                              for i in (1, 2)]
    fs[f"{ex}/Making of"] = [_e(f"{ex}/Making of", "Part 1.mkv", False, 610_000_000, DAY * 3)]
    fs[f"{bz}/Subtitles"] = [_e(f"{bz}/Subtitles", f"Bramble {i:02d}.en.srt", False, 31_000, DAY * 3)
                             for i in range(1, 26)]
    mu = f"{ROOT}/Music"
    fs[mu] = [_e(mu, n, True, age=DAY * a) for n, a in (
        ("Radiohead - OK Computer (1997) [FLAC]", 400), ("Daft Punk - Discovery (2001)", 380),
        ("Khruangbin - A LA SALA (2024) [WEB FLAC]", 90))]
    for album in fs[mu]:
        fs[album.path] = [_e(album.path, f"{i:02d} - Track {i}.flac", False, 30_000_000 + i * 900_000,
                             DAY * 90) for i in range(1, 12)] + [
            _e(album.path, "cover.jpg", False, 412_000, DAY * 90)]
    lm = f"{ROOT}/The Wanderers - Afterglow (2025) [WEB V0]"
    fs[lm] = [_e(lm, f"{i:02d}. The Wanderers - Song {i}.mp3", False, 7_000_000, DAY * 200)
              for i in range(1, 11)]
    tv = f"{ROOT}/TV Shows"
    fs[tv] = [_e(tv, n, True, age=DAY * a) for n, a in (
        ("Lantern Street (2022)", 5), ("Copper Kettle (2022)", 20), ("Night Ferry (2022)", 50))]
    lantern = f"{tv}/Lantern Street (2022)"
    fs[lantern] = [_e(lantern, "Season 1", True, age=DAY * 400), _e(lantern, "Season 2", True, age=DAY * 5)]
    s2 = f"{lantern}/Season 2"
    fs[s2] = [_e(s2, "Featurettes and behind the scenes", True, age=DAY * 5)] + [
        _e(s2, f"Lantern.Street.S02E{i:02d}.2160p.WEB-DL.DDP5.1.HDR.H.265-NoGrp.mkv", False,
           6_000_000_000 + i * 90_000_000, DAY * 5) for i in range(1, 11)]
    deep = f"{s2}/Featurettes and behind the scenes"
    fs[deep] = [_e(deep, "Inside Lumon - Making the Office.mkv", False, 820_000_000, DAY * 5)]
    for folder in fs[tv] + [fs[lantern][0]]:
        fs.setdefault(folder.path, [_e(folder.path, "Episode.S01E01.mkv", False, 2_000_000_000, DAY)])
    fl = f"{ROOT}/Films"
    fs[fl] = [_e(fl, "Glass.Meridian.2024.2160p.UHD.BluRay.REMUX.HDR.HEVC.Atmos-NoGrp.mkv", False,
                 74_300_000_000, DAY * 30),
              _e(fl, "Paper.Orchard.2023.1080p.BluRay.x264-GRP-01.mkv", False, 11_200_000_000, DAY * 40)]
    fs[f"{ROOT}/Nothing here yet"] = []
    fs[f"{ROOT}/Everything (4,096 files)"] = big_listing(f"{ROOT}/Everything (4,096 files)")
    return fs


def big_listing(path: str, n: int = 4096) -> list[RemoteEntry]:
    out = []
    for i in range(n):
        if i % 16 == 0:
            out.append(_e(path, f"Batch {i // 16:03d} [complete season pack]", True, age=(i % 900) * 3600))
        else:
            out.append(_e(path, f"Some.Long.Show.Name.S{i % 30 + 1:02d}E{i:04d}.1080p.WEB-DL.DDP5.1.H.264-GRP.mkv",
                          False, 150_000_000 + (i * 2_654_435_761) % 3_900_000_000, (i % 700) * 3600))
    return out


def tree_size(fs, path: str) -> int:
    total = 0
    for e in fs.get(path, []):
        total += tree_size(fs, e.path) if e.is_dir else e.size
    return total


class FakeController:
    """Plays the main window: answers the panel's requests from the fake server."""

    def __init__(self, panel: B.BrowserPanel) -> None:
        self.panel = panel
        self.fs = build_server()
        self.requests: list[tuple[str, bool]] = []
        self.size_requests: list[list[str]] = []
        self.hold = False          # simulate a slow server: don't answer
        self.hold_sizes = False
        self.fail_next: str | None = None
        self.fail_paths: dict[str, str] = {}   # folders the server refuses to list, and why
        self.missing_kind = "missing"
        self.connects = 0
        panel.listing_requested.connect(self.on_listing)
        panel.size_requested.connect(self.on_size)
        panel.connect_requested.connect(self.on_connect)

    def on_listing(self, path: str, refresh: bool) -> None:
        self.requests.append((path, refresh))
        if self.hold:
            return
        self.reply(path)

    def reply(self, path: str) -> None:
        if self.fail_next is not None:
            msg, self.fail_next = self.fail_next, None
            self.panel.show_error(path, msg)
        elif path in self.fail_paths:
            self.panel.show_error(path, self.fail_paths[path])
        elif path in self.fs:
            self.panel.show_listing(Listing(path, list(self.fs[path])))
        else:
            self.panel.show_error(path, "This folder isn't on the server any more. "
                                  "It may have been moved or deleted.", kind=self.missing_kind)

    def on_size(self, paths: list[str]) -> None:
        self.size_requests.append(list(paths))
        if not self.hold_sizes:
            for p in paths:
                self.panel.set_folder_size(p, tree_size(self.fs, p))

    def on_connect(self) -> None:
        self.connects += 1


# ---- checks -----------------------------------------------------------------
RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))


def fresh(size=(1300, 600)):
    panel = B.BrowserPanel()
    ctl = FakeController(panel)
    panel.resize(*size)
    return panel, ctl


def start(panel, ctl) -> None:
    panel.set_connected(True)
    panel.set_root(ROOT)
    panel.open_folder(ROOT)


def row_rect(panel, name: str):
    m = panel.table.entry_model()
    row = next(r for r in range(m.rowCount()) if m.entry(r).name == name)
    return panel.table.visualRect(m.index(row, B.COL_NAME)), row


def box_point(panel, name: str) -> QPoint:
    """The middle of a row's tick box."""
    rect, _ = row_rect(panel, name)
    check, _, _ = B._name_geometry(rect, B._indicator_size(panel.table.style()))
    return check.center()


def icon_point(panel, name: str) -> QPoint:
    rect, _ = row_rect(panel, name)
    _, icon_rect, _ = B._name_geometry(rect, B._indicator_size(panel.table.style()))
    return icon_rect.center()


def names_of(entries) -> list[str]:
    return [e.name for e in entries]


def ticked_names(panel) -> set[str]:
    return {e.name for e in panel.table.entry_model().ticked.values()}


def run_checks() -> None:
    panel, ctl = fresh()
    panel.show()
    panel.activateWindow()
    pump(0.2)
    check("starts not connected", panel.state() == "offline", panel.state())
    start(panel, ctl)
    check("set_root + open_folder ask once", ctl.requests == [(ROOT, False)], str(ctl.requests))
    check("root listing shown", panel.state() == "list" and len(panel.visible_entries()) == 12,
          f"{panel.state()} {len(panel.visible_entries())}")
    names = [e.name for e in panel.visible_entries()]
    check("folders first, natural order", [e.is_dir for e in panel.visible_entries()][:8] == [True] * 8
          and names[0] == "Bramble 1080p [SUB]", str(names[:3]))
    top = panel.tree.topLevelItem(0)
    root_item = panel.tree.item_for(ROOT)
    check("tree starts at / (one top item, the server)",
          panel.tree.topLevelItemCount() == 1 and top.text(0) == "/"
          and top.toolTip(0) == "The top of the server", f"{top.text(0)} {top.toolTip(0)}")
    check("tree: the start folder keeps its real name, lists its 8 folders",
          root_item is not None and root_item.text(0) == "downloads" and root_item.childCount() == 8,
          f"{root_item.text(0) if root_item else None} {root_item.childCount() if root_item else 0}")

    sel: list[list[RemoteEntry]] = []
    panel.selection_changed.connect(lambda entries: sel.append(entries))
    # ---- ticking by name
    ok = panel.check_entry("notes.txt")
    check("check_entry ticks a file", ok and [e.name for e in sel[-1]] == ["notes.txt"],
          str([e.name for e in sel[-1]]) if sel else "no signal")
    ctl.hold_sizes = True
    before = len(ctl.size_requests)
    panel.check_entry("Music")
    check("ticking an unmeasured folder asks its size",
          ctl.size_requests[before:] == [[f"{ROOT}/Music"]], str(ctl.size_requests[before:]))
    check("selection has both", {e.name for e in panel.selected_entries()} == {"notes.txt", "Music"})
    m = panel.table.entry_model()
    check("measuring shows", m.size_text(m.find("Music")) == "Measuring…")
    panel.set_folder_size(f"{ROOT}/Music", 1_234_000_000)
    check("set_folder_size shows the total", m.size_text(m.find("Music")) == "1.2 GB")
    n = len(ctl.size_requests)
    panel.check_entry("Music", False)
    panel.check_entry("Music", True)
    check("a measured folder isn't measured again", len(ctl.size_requests) == n)
    check("check_entry unknown -> False", panel.check_entry("nope") is False)
    panel.clear_selection()
    check("clear_selection empties", sel[-1] == [] and panel.selected_entries() == [])

    # ---- mouse
    parakeets = "Parakeets.2025.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv"
    rect, row = row_rect(panel, parakeets)
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier, rect.center())
    check("a plain click on a row doesn't tick it", panel.selected_entries() == [],
          str(names_of(panel.selected_entries())))
    check("...it makes the row current, outlined",
          panel.table.currentIndex().row() == row and panel.table._ring)
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier, box_point(panel, parakeets))
    check("its tick box ticks it", names_of(panel.selected_entries()) == [parakeets])
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier, rect.center())
    check("a plain click on a ticked row leaves it ticked", names_of(panel.selected_entries()) == [parakeets])
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier, box_point(panel, parakeets))
    check("its tick box again unticks", panel.selected_entries() == [])
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.ControlModifier, rect.center())
    check("Ctrl+click on a file ticks it", names_of(panel.selected_entries()) == [parakeets])
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.ControlModifier, rect.center())
    check("...Ctrl+click again unticks", panel.selected_entries() == [])
    pump(0.6)                              # well past a double-click's time
    ctl.hold_sizes = False
    lum = "The Wanderers - Afterglow (2025) [WEB V0]"
    # a folder's tick box ticks it, and its size is asked for straight away
    n = len(ctl.size_requests)
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier, box_point(panel, lum))
    check("folder tick box ticks it", names_of(panel.selected_entries()) == [lum] and panel.current_path() == ROOT,
          f"{names_of(panel.selected_entries())} {panel.current_path()}")
    check("...and asks its size at once (no click delay)", ctl.size_requests[n:] == [[f"{ROOT}/{lum}"]],
          str(ctl.size_requests[n:]))
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier, box_point(panel, lum))
    check("folder tick box again unticks", panel.selected_entries() == [])
    # two quick clicks on a tick box: on, then off (and nothing opens)
    QTest.mouseDClick(panel.windowHandle(), Qt.LeftButton, Qt.NoModifier,
                      panel.table.viewport().mapTo(panel, box_point(panel, lum)))
    pump(0.05)
    check("double-click on a folder's tick box: on, off, stays here",
          panel.selected_entries() == [] and panel.current_path() == ROOT,
          f"{names_of(panel.selected_entries())} {panel.current_path()}")
    # Space ticks a folder (keyboard)
    _, row = row_rect(panel, lum)
    panel.table.setFocus()
    panel.table.setCurrentIndex(panel.table.entry_model().index(row, B.COL_NAME))
    QTest.keyClick(panel.table, Qt.Key_Space)
    check("Space ticks a folder", names_of(panel.selected_entries()) == [lum] and panel.current_path() == ROOT)
    panel.clear_selection()
    # the folder tooltip says what a click does
    m = panel.table.entry_model()
    tip = m.data(m.index(row, B.COL_NAME), Qt.ToolTipRole)
    check("folder tooltip", tip.endswith("Tick the box to download it · double-click to open</p>"),
          tip)
    # one click on a folder neither ticks nor opens it
    n_req = len(ctl.requests)
    rect, _ = row_rect(panel, lum)
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier, rect.center())
    check("one click on a folder's name neither ticks nor opens it", panel.current_path() == ROOT
          and panel.selected_entries() == [] and ctl.requests[n_req:] == [],
          f"{panel.current_path()} {names_of(panel.selected_entries())}")
    pump(0.6)
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier, icon_point(panel, "Music"))
    check("...nor on its icon", panel.selected_entries() == [] and panel.current_path() == ROOT)
    pump(0.6)
    chevron = row_rect(panel, "Music")[0]
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier,
                     QPoint(chevron.right() - 6, chevron.center().y()))
    check("...nor on its ›", panel.selected_entries() == [] and panel.current_path() == ROOT)
    pump(0.6)                              # well past a double-click's time
    # a double-click opens it, ticking nothing, asking for its listing once
    QTest.mouseDClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier, rect.center())
    check("double-click on a folder's name opens it", panel.current_path() == f"{ROOT}/{lum}",
          panel.current_path())
    check("...ticking nothing", panel.selected_entries() == [],
          str(names_of(panel.selected_entries())))
    check("...asking for its listing once", ctl.requests[n_req:] == [(f"{ROOT}/{lum}", False)],
          str(ctl.requests[n_req:]))
    panel.open_folder(ROOT)
    # Shift/Ctrl+click on a folder row ticks instead of opening
    rect, _ = row_rect(panel, "Music")
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.ControlModifier, rect.center())
    check("Ctrl+click on a folder ticks it", names_of(panel.selected_entries()) == ["Music"]
          and panel.current_path() == ROOT)
    panel.clear_selection()
    # hover: a folder row shows the pointing hand; the › brightens
    v = panel.table.viewport()
    rect, row = row_rect(panel, "Music")
    QTest.mouseMove(v, rect.center())
    check("hovering a folder row: hand cursor, row opens",
          panel.table.folder_hover_row() == row and v.cursor().shape() == Qt.PointingHandCursor,
          f"{panel.table.folder_hover_row()} {v.cursor().shape()}")
    QTest.mouseMove(v, box_point(panel, "Music"))
    check("hovering its tick box: arrow, box highlighted",
          panel.table.box_hover_row() == row and panel.table.folder_hover_row() == -1
          and v.cursor().shape() == Qt.ArrowCursor)
    rect, _ = row_rect(panel, "notes.txt")
    QTest.mouseMove(v, rect.center())
    check("hovering a file row: arrow", v.cursor().shape() == Qt.ArrowCursor
          and panel.table.folder_hover_row() == -1)
    panel.clear_selection()
    # shift-click range
    r1, _ = row_rect(panel, "Parakeets.2025.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv")
    r2, _ = row_rect(panel, "notes.txt")
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier, r1.center())
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.ShiftModifier, r2.center())
    check("shift-click ticks a range (notes, Orchard, Parakeets)", len(panel.selected_entries()) == 3,
          str(len(panel.selected_entries())))
    panel.clear_selection()
    # header tick-all
    hdr = panel.table.tick_header()
    QTest.mouseClick(hdr.viewport(), Qt.LeftButton, Qt.NoModifier, hdr.check_rect().center())
    check("tick-all ticks every row", len(panel.selected_entries()) == 12)
    check("tick-all header shows ticked", hdr.tick_state() == Qt.Checked)
    QTest.mouseClick(hdr.viewport(), Qt.LeftButton, Qt.NoModifier, hdr.check_rect().center())
    check("tick-all again unticks", panel.selected_entries() == [])
    # sorting by the header
    size_x = hdr.sectionViewportPosition(B.COL_SIZE) + hdr.sectionSize(B.COL_SIZE) // 2
    QTest.mouseClick(hdr.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(size_x, hdr.height() // 2))
    vis = panel.visible_entries()
    files = [e for e in vis if not e.is_dir]
    check("click Size sorts by size, folders first", all(e.is_dir for e in vis[:8]) and
          [e.size for e in files] == sorted((e.size for e in files)), str([e.size for e in files]))
    QTest.mouseClick(hdr.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(size_x, hdr.height() // 2))
    files = [e for e in panel.visible_entries() if not e.is_dir]
    check("again sorts biggest first", files[0].name.startswith("Blue.Coast"), files[0].name)
    panel.table.sortByColumn(B.COL_NAME, Qt.AscendingOrder)

    # ---- a double-click (file-manager habit) opens one folder, not two.
    # Bramble's first row ("Extras", a folder) lands under the pointer, so the
    # second click must not open that as well.  Sent through the window, so
    # Qt turns it into press, release, double-click, release as on a desktop.
    n_sizes, n_req = len(ctl.size_requests), len(ctl.requests)
    rect, _ = row_rect(panel, "Bramble 1080p [SUB]")
    QTest.mouseDClick(panel.windowHandle(), Qt.LeftButton, Qt.NoModifier,
                      panel.table.viewport().mapTo(panel, rect.center()))
    pump(0.6)
    check("double-click opens the folder (only that one)", panel.current_path() == f"{ROOT}/Bramble 1080p [SUB]",
          panel.current_path())
    check("double-click doesn't measure or tick", len(ctl.size_requests) == n_sizes
          and panel.selected_entries() == [], str(ctl.size_requests[n_sizes:]))
    check("opening asked for the listing once", ctl.requests[n_req:] == [(f"{ROOT}/Bramble 1080p [SUB]", False)],
          str(ctl.requests[n_req:]))
    # a slow server: the double-click's second half lands on the loading page
    panel.open_folder(ROOT)
    ctl.hold = True
    rect, _ = row_rect(panel, "Bramble 1080p [SUB]")
    QTest.mouseDClick(panel.windowHandle(), Qt.LeftButton, Qt.NoModifier,
                      panel.table.viewport().mapTo(panel, rect.center()))
    ctl.hold = False
    ctl.reply(f"{ROOT}/Bramble 1080p [SUB]")
    pump(0.05)
    check("double-click with a slow server opens it once", panel.current_path() == f"{ROOT}/Bramble 1080p [SUB]"
          and panel.state() == "list", f"{panel.current_path()} {panel.state()}")
    # a double-click on a file ticks it (and leaves it ticked)
    rect, _ = row_rect(panel, "[SUB] Bramble 03 (1080p).mkv")
    QTest.mouseDClick(panel.windowHandle(), Qt.LeftButton, Qt.NoModifier,
                      panel.table.viewport().mapTo(panel, rect.center()))
    check("double-click on a file ticks it", names_of(panel.selected_entries()) == ["[SUB] Bramble 03 (1080p).mkv"])
    panel.clear_selection()
    check("tree highlights the folder", panel.tree.current_path == f"{ROOT}/Bramble 1080p [SUB]")
    check("breadcrumbs show the real path", [c.property("full") for c in panel._loc.crumbs._chips] ==
          ["/", "home", "user", "downloads", "Bramble 1080p [SUB]"])

    # ---- keyboard
    panel.table.setFocus()
    pump(0.05)
    check("list has focus", panel.table.hasFocus(), str(app.focusWidget()))
    QTest.keyClick(panel.table, Qt.Key_Home)
    QTest.keyClick(panel.table, Qt.Key_Down)
    QTest.keyClick(panel.table, Qt.Key_Down)
    QTest.keyClick(panel.table, Qt.Key_Space)
    check("arrows + Space tick", [e.name for e in panel.selected_entries()] == ["[SUB] Bramble 01 (1080p).mkv"],
          str([e.name for e in panel.selected_entries()]))
    QTest.keyClick(panel.table, Qt.Key_Space)
    QTest.keyClick(panel.table, Qt.Key_Home)
    n_req = len(ctl.requests)
    ctl.hold = True                       # a real server answers later
    QTest.keyClick(panel.table, Qt.Key_Return)
    check("Enter opens a folder", panel.current_path().endswith("/Extras"), panel.current_path())
    check("...while it loads, focus doesn't jump to the sidebar",
          panel.state() == "loading" and not panel.tree.hasFocus(), str(app.focusWidget()))
    ctl.hold = False
    ctl.reply(panel.current_path())
    check("...and is back in the list (with its ring) once listed",
          panel.table.hasFocus() and panel.table._ring, str(app.focusWidget()))
    QTest.keyClick(panel.table, Qt.Key_Backspace)
    check("Backspace goes up", panel.current_path() == f"{ROOT}/Bramble 1080p [SUB]", panel.current_path())
    cur = panel.table.currentIndex()
    check("going up selects where we came from",
          cur.isValid() and panel.table.entry_model().entry(cur.row()).name == "Extras")
    panel.table.setFocus()
    QTest.keyClick(panel.table, Qt.Key_Up, Qt.AltModifier)
    check("Alt+Up goes up", panel.current_path() == ROOT, panel.current_path())
    panel.table.setFocus()
    QTest.keyClick(panel.table, Qt.Key_Left, Qt.AltModifier)
    check("Alt+Left goes back", panel.current_path() == f"{ROOT}/Bramble 1080p [SUB]", panel.current_path())
    n_req = len(ctl.requests)
    panel.table.setFocus()
    QTest.keyClick(panel.table, Qt.Key_F5)
    check("F5 refreshes", ctl.requests[n_req:] == [(f"{ROOT}/Bramble 1080p [SUB]", True)],
          str(ctl.requests[n_req:]))
    panel.table.setFocus()
    QTest.keyClick(panel.table, Qt.Key_A, Qt.ControlModifier)
    check("Ctrl+A ticks all", len(panel.selected_entries()) == 27, str(len(panel.selected_entries())))
    panel.clear_selection()
    QTest.keyClick(panel.table, Qt.Key_L, Qt.ControlModifier)
    check("Ctrl+L edits the location", panel._loc.is_editing() and panel._loc.edit.hasFocus())
    check("edit box holds the path", panel._loc.edit.text() == f"{ROOT}/Bramble 1080p [SUB]")
    QTest.keyClick(panel._loc.edit, Qt.Key_Escape)
    check("Esc cancels editing", not panel._loc.is_editing() and
          panel.current_path() == f"{ROOT}/Bramble 1080p [SUB]")
    panel.edit_location()
    panel._loc.edit.setText("Extras/Creditless")
    QTest.keyClick(panel._loc.edit, Qt.Key_Return)
    check("typing a relative path goes there", panel.current_path() == f"{ROOT}/Bramble 1080p [SUB]/Extras/Creditless",
          panel.current_path())
    panel.edit_location()
    panel._loc.edit.setText(f"sftp://sftp.example.com/{ROOT.lstrip('/')}/Music/")
    QTest.keyClick(panel._loc.edit, Qt.Key_Return)
    check("pasting an sftp:// address works", panel.current_path() == f"{ROOT}/Music", panel.current_path())
    QTest.keyClick(panel.table, Qt.Key_F, Qt.ControlModifier)
    check("Ctrl+F focuses the filter", panel._filter.hasFocus())
    QTest.keyClicks(panel._filter, "daft")
    check("filter narrows the folder", [e.name for e in panel.visible_entries()] == ["Daft Punk - Discovery (2001)"])
    QTest.keyClick(panel._filter, Qt.Key_Backspace)
    check("Backspace in the filter edits text, not Up", panel.current_path() == f"{ROOT}/Music"
          and panel.filter_text() == "daf")
    QTest.keyClick(panel._filter, Qt.Key_Escape)
    check("Esc clears the filter", panel.filter_text() == "" and len(panel.visible_entries()) == 3)
    panel._filter.setText("zzz")
    check("no matches state", panel.state() == "nomatch")
    panel._state.button.click()
    check("Clear search button", panel.filter_text() == "" and panel.state() == "list")
    check("search box placeholder", panel._filter.placeholderText() == "Search this folder")
    panel._filter.setText("daft")
    panel.open_folder(ROOT)
    check("filter resets on navigation", panel.filter_text() == "" and len(panel.visible_entries()) == 12)
    pump(0.4)
    icons = [b for b in panel._filter.findChildren(QToolButton) if b.isVisible()]
    check("...and its clear button goes too (only the search icon left)", len(icons) == 1, str(len(icons)))

    # ---- tree
    tv_path = f"{ROOT}/TV Shows"
    tv = panel.tree.item_for(tv_path)
    n_req = len(ctl.requests)
    ctl.hold = True
    tv.setExpanded(True)
    tv.setExpanded(False)
    tv.setExpanded(True)
    check("expanding a node asks once", ctl.requests[n_req:] == [(tv_path, False)], str(ctl.requests[n_req:]))
    check("shows Loading… while waiting", tv.child(0).text(0) == "Loading…")
    ctl.hold = False
    ctl.reply(tv_path)
    check("listing fills the node, not the list", tv.childCount() == 3 and panel.current_path() == ROOT)
    lantern = panel.tree.item_for(f"{tv_path}/Lantern Street (2022)")
    lantern.setExpanded(True)
    check("second level expands", lantern.childCount() == 2 and lantern.isExpanded())
    ctl.reply(ROOT)   # a refresh of the root
    check("refresh keeps the tree open", panel.tree.item_for(tv_path).isExpanded()
          and panel.tree.item_for(f"{tv_path}/Lantern Street (2022)").isExpanded())
    fs_root = ctl.fs[ROOT]
    ctl.fs[ROOT] = [e for e in fs_root if e.name != "Films"]
    ctl.reply(ROOT)
    check("removed folders leave the tree and its index",
          panel.tree.item_for(f"{ROOT}/Films") is None and root_item.childCount() == 7)
    ctl.fs[ROOT] = fs_root
    ctl.reply(ROOT)
    panel.show_error(tv_path, "Connection dropped")
    check("a failed refresh keeps loaded children", panel.tree.item_for(tv_path).childCount() == 3)
    films = panel.tree.item_for(f"{ROOT}/Films")
    ctl.hold = True
    films.setExpanded(True)
    panel.show_error(f"{ROOT}/Films", "Permission denied")
    check("an unloaded folder shows the error", films.child(0).text(0) == "Couldn't open"
          and "Permission denied" in films.child(0).toolTip(0))
    n_req = len(ctl.requests)
    panel.tree._on_clicked(films.child(0))
    check("clicking the error row retries", ctl.requests[n_req:] == [(f"{ROOT}/Films", True)]
          and films.child(0).text(0) == "Loading…", str(ctl.requests[n_req:]))
    ctl.hold = False
    ctl.reply(f"{ROOT}/Films")
    panel.tree._on_clicked(panel.tree.item_for(f"{tv_path}/Lantern Street (2022)"))
    check("clicking a tree folder opens it", panel.current_path() == f"{tv_path}/Lantern Street (2022)")
    panel.tree.setFocus(Qt.TabFocusReason)
    panel.tree.setCurrentItem(panel.tree.item_for(f"{ROOT}/Music"))
    QTest.keyClick(panel.tree, Qt.Key_Return)
    check("Enter in the sidebar opens the folder", panel.current_path() == f"{ROOT}/Music", panel.current_path())

    # ---- states
    ctl.hold = True
    panel.open_folder(f"{ROOT}/Films")
    check("loading state", panel.state() == "loading")
    ctl.hold = False
    ctl.reply(f"{ROOT}/Films")
    panel.open_folder(f"{ROOT}/Nothing here yet")
    check("empty state", panel.state() == "empty")
    check("…says how to fill it (drop files, or Upload from This computer)",
          panel._state.title.text() == "This folder is empty"
          and panel._state.message.text() == B.EMPTY_FOLDER_HINT
          and "Upload" in B.EMPTY_FOLDER_HINT and panel._state.button.text() == "Go up a folder",
          panel._state.message.text())
    ctl.missing_kind = "other"
    panel.open_folder(f"{ROOT}/Gone")
    check("error state", panel.state() == "error")
    check("...offers Try again", panel._state.button.isVisible() and panel._state.button.text() == "Try again")
    n_req = len(ctl.requests)
    ctl.fs[f"{ROOT}/Gone"] = []
    panel._state.button.click()
    check("Try again refreshes", ctl.requests[n_req:] == [(f"{ROOT}/Gone", True)] and panel.state() == "empty",
          str(ctl.requests[n_req:]))
    del ctl.fs[f"{ROOT}/Gone"]
    ctl.missing_kind = "missing"
    panel.open_folder(f"{ROOT}/Also gone")
    check("missing folder: error state", panel.state() == "error"
          and panel._state.title.text() == "Couldn't open this folder")
    check("...offers to go to the start folder, by its real name", panel._state.button.isVisible()
          and panel._state.button.text() == "Go to downloads", panel._state.button.text())
    panel._state.button.click()
    check("Go to downloads opens it", panel.current_path() == ROOT and panel.state() == "list",
          f"{panel.current_path()} {panel.state()}")
    panel.show_error(ROOT, "This folder isn't on the server any more.", kind="missing")
    check("a missing start folder offers Try again (going home is no use)",
          panel.state() == "error" and panel._state.button.text() == "Try again", panel._state.button.text())
    ctl.reply(ROOT)
    check("...and a listing brings it back", panel.state() == "list")
    panel.open_folder(ROOT)
    ctl.fail_next = "The connection to the server dropped."
    panel.refresh()
    check("failed refresh keeps the list + banner", panel.state() == "list" and panel._banner.isVisibleTo(panel))
    panel.set_connected(False)
    check("not connected state", panel.state() == "offline")
    check("...with no stale banner over it", not panel._banner.isVisibleTo(panel))
    check("...says so, with Connect", panel._state.title.text() == "Not connected to the server"
          and panel._state.button.isVisible() and panel._state.button.text() == "Connect")
    panel._state.button.click()
    check("Connect button", ctl.connects == 1)
    n_req = len(ctl.requests)
    panel.set_connected(True)
    check("reconnect shows the list again", panel.state() == "list" and len(ctl.requests) == n_req)
    # connecting / offline notice
    panel.show_connecting()
    st = panel._state
    check("show_connecting: spinner, words, no button", panel.state() == "connecting"
          and st.title.text() == "Connecting to the server…"
          and (st._spinner.isVisible() or st._mini.isVisible()) and not st.button.isVisible()
          and not st.message.isVisible())
    check("...and nothing to click in the path bar", not panel._btn_refresh.isEnabled()
          and not panel._loc.isEnabled() and not panel.tree.isEnabled())
    n_req = len(ctl.requests)
    panel.set_connected(True)
    check("set_connected(True) leaves connecting", panel.state() == "list" and len(ctl.requests) == n_req)
    panel.set_connected(False)
    panel.show_offline("No internet connection", "Your computer isn't online. It will connect again by itself.")
    check("show_offline: headline + sentence, no button", panel.state() == "offline-notice"
          and st.title.text() == "No internet connection"
          and st.message.text().startswith("Your computer isn't online") and st.message.isVisible()
          and not st.button.isVisible() and st._icon.isVisible())
    panel.show_connecting()
    check("offline notice -> connecting", panel.state() == "connecting")
    panel.show_offline("Couldn't reach the server", "")
    panel.set_connected(False)
    check("set_connected(False) is the idle page again", panel.state() == "offline" and st.button.isVisible())
    panel.show_offline("Couldn't reach the server", "It didn't answer.")
    panel.set_connected(True)
    check("set_connected(True) leaves the offline notice", panel.state() == "list")
    panel.show_offline("Couldn't reach the server", "It didn't answer.")   # while connected
    check("show_offline while connected disconnects", panel.state() == "offline-notice"
          and not panel._btn_refresh.isEnabled())
    panel.set_connected(True)
    # show_listing for another folder doesn't replace the list
    panel.show_listing(Listing(f"{ROOT}/Music", ctl.fs[f"{ROOT}/Music"]))
    check("other folder's listing leaves the list alone", panel.current_path() == ROOT
          and len(panel.visible_entries()) == 12)
    # right-click menu
    _, row = row_rect(panel, "Music")
    menu = panel.menu_for_row(row)
    texts = [a.text() for a in menu.actions() if not a.isSeparator()]
    check("menu for a folder: Open first", texts == ["Open", "Download", "New folder…", "Rename…",
                                                      "Delete…", "Measure size", "Copy server path",
                                                      "Show hidden files"], str(texts))
    shape = ["─" if a.isSeparator() else a.text() for a in menu.actions()]
    check("...grouped as the left pane's: Open · Download ─ New folder… · Rename… · Delete… ─ …",
          shape == ["Open", "Download", "─", "New folder…", "Rename…", "Delete…", "─",
                    "Measure size", "Copy server path", "─", "Show hidden files"], str(shape))
    check("...Open is the default (bold) item", menu.defaultAction() is not None
          and menu.defaultAction().text() == "Open")
    act = {a.text(): a for a in menu.actions() if not a.isSeparator()}
    got = []
    panel.download_requested.connect(lambda e: got.append(e))
    act["Download"].trigger()
    check("menu Download emits", got and [e.name for e in got[-1]] == ["Music"])
    n = len(ctl.size_requests)
    act["Measure size"].trigger()
    check("menu Measure size emits", ctl.size_requests[n:] == [[f"{ROOT}/Music"]])
    act["Copy server path"].trigger()
    check("menu Copy path", app.clipboard().text() == f"{ROOT}/Music", app.clipboard().text())
    _, frow = row_rect(panel, "notes.txt")
    texts = [a.text() for a in panel.menu_for_row(frow).actions() if not a.isSeparator()]
    check("menu for a file: no Open", texts == ["Download", "New folder…", "Rename…", "Delete…",
                                                "Copy server path", "Show hidden files"], str(texts))
    act["Open"].trigger()
    check("menu Open opens the folder", panel.current_path() == f"{ROOT}/Music", panel.current_path())
    panel.open_folder(ROOT)
    panel.check_entry("notes.txt")
    _, row = row_rect(panel, "notes.txt")
    panel.check_entry("Parakeets.2025.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv")
    texts = [a.text() for a in panel.menu_for_row(row).actions() if not a.isSeparator()]
    check("menu on a ticked row acts on all ticked",
          texts == ["Download 2 items", "New folder…", "Rename…", "Delete 2 items…",
                    "Copy server paths", "Show hidden files"], str(texts))
    panel.close()
    panel.deleteLater()
    pump(0.05)


def run_change_checks() -> None:
    """New folder…, Rename…, Delete…: the menus, the keys, what they act
    on, and the ticks afterwards (the window does the asking and the work)."""
    panel, ctl = fresh()
    panel.show()
    panel.activateWindow()                  # the keys are the panel's while it has the focus
    pump(0.1)
    start(panel, ctl)
    made: list[str] = []
    renamed: list = []
    deleted: list = []
    panel.new_folder_requested.connect(made.append)
    panel.rename_requested.connect(renamed.append)
    panel.delete_requested.connect(lambda entries: deleted.append(names_of(entries)))

    def acts(menu) -> dict:
        return {a.text(): a for a in menu.actions() if not a.isSeparator()}

    # a row's menu: New folder… in the folder shown, Rename/Delete the row
    _, row = row_rect(panel, "Music")
    a = acts(panel.menu_for_row(row))
    check("[change] the menu's items show their keys",
          (a["New folder…"].shortcut().toString(), a["Rename…"].shortcut().toString(),
           a["Delete…"].shortcut().toString())
          == ("Ctrl+Shift+N", "F2", "Ctrl+Backspace" if sys.platform == "darwin" else "Del"),
          str([a[k].shortcut().toString() for k in ("New folder…", "Rename…", "Delete…")]))
    a["New folder…"].trigger()
    a["Rename…"].trigger()
    a["Delete…"].trigger()
    check("[change] New folder… from a row makes it in the folder shown", made == [ROOT], str(made))
    check("[change] Rename… is for the row", [e.name for e in renamed] == ["Music"])
    check("[change] Delete… is for the row", deleted == [["Music"]], str(deleted))

    # ticked rows: Delete takes the ticked ones of this folder, Rename is off
    panel.check_entry("notes.txt")
    panel.check_entry("Music")
    panel.open_folder(f"{ROOT}/Films")
    panel.check_entry("Paper.Orchard.2023.1080p.BluRay.x264-GRP-01.mkv")      # elsewhere
    panel.open_folder(ROOT)
    _, row = row_rect(panel, "notes.txt")
    a = acts(panel.menu_for_row(row))
    check("[change] on a ticked row: Delete 2 items… (this folder's ticks, not other folders')",
          "Delete 2 items…" in a and "Download 3 items" in a, str(list(a)))
    check("[change] ...and Rename… is off (one at a time)", not a["Rename…"].isEnabled())
    a["Delete 2 items…"].trigger()
    check("[change] ...Delete… sends this folder's ticked items", deleted[-1] == ["Music", "notes.txt"],
          str(deleted[-1]))
    _, frow = row_rect(panel, "Bramble 1080p [SUB]")
    a = acts(panel.menu_for_row(frow))
    check("[change] an unticked row's menu is for that row alone",
          a["Rename…"].isEnabled() and "Delete…" in a and "Download" in a, str(list(a)))

    # the keys
    panel.table.setFocus()
    panel.table.setCurrentIndex(panel.table.entry_model().index(frow, B.COL_NAME))
    n = len(deleted)
    QTest.keyClick(panel.table, Qt.Key_Delete)
    check("[change] Delete with ticks here deletes the ticked items",
          len(deleted) == n + 1 and deleted[-1] == ["Music", "notes.txt"], str(deleted[n:]))
    n = len(made)
    QTest.keyClick(panel.table, Qt.Key_F2)
    check("[change] F2 renames the current row", renamed[-1].name == "Bramble 1080p [SUB]",
          renamed[-1].name)
    QTest.keyClick(panel.table, Qt.Key_N, Qt.ControlModifier | Qt.ShiftModifier)
    check("[change] Ctrl+Shift+N: a new folder in the folder shown",
          made[n:] == [ROOT], str(made[n:]))
    panel.check_entry("notes.txt", False)
    panel.check_entry("Music", False)
    n = len(deleted)
    QTest.keyClick(panel.table, Qt.Key_Delete)
    check("[change] Delete without ticks here deletes the current row",
          len(deleted) == n + 1 and deleted[-1] == ["Bramble 1080p [SUB]"], str(deleted[n:]))
    panel._filter.setFocus()
    panel._filter.setText("Music")
    QTest.keyClick(panel._filter, Qt.Key_Delete)
    check("[change] Delete while typing in the search box edits the text",
          len(deleted) == n + 1, str(deleted[n:]))
    panel.set_filter_text("")

    # the tree: its folder, never "/"
    panel.tree.setFocus()
    panel.tree.setCurrentItem(panel.tree.item_for(f"{ROOT}/Films"))
    QTest.keyClick(panel.tree, Qt.Key_Delete)
    check("[change] Delete in the tree deletes its current folder", deleted[-1] == ["Films"],
          str(deleted[-1]))
    QTest.keyClick(panel.tree, Qt.Key_F2)
    check("[change] F2 in the tree renames its current folder", renamed[-1].path == f"{ROOT}/Films")
    top = panel.tree.topLevelItem(0)
    panel.tree.setCurrentItem(top)
    n = len(deleted)
    QTest.keyClick(panel.tree, Qt.Key_Delete)
    check("[change] ...but never the top of the server", len(deleted) == n)
    texts = [x.text() for x in panel.menu_for_tree_item(top).actions() if not x.isSeparator()]
    check("[change] the top's menu: New folder…, no Rename or Delete",
          "New folder…" in texts and "Rename…" not in texts and "Delete…" not in texts, str(texts))
    a = acts(panel.menu_for_tree_item(panel.tree.item_for(f"{ROOT}/Films")))
    shape = [x.text() for x in panel.menu_for_tree_item(panel.tree.item_for(f"{ROOT}/Films")).actions()
             if not x.isSeparator()]
    check("[change] a tree folder's menu", shape == ["Open", "Download", "New folder…", "Rename…",
                                                    "Delete…", "Copy server path", "Show hidden files"],
          str(shape))
    a["New folder…"].trigger()
    check("[change] New folder… from a tree folder makes it inside that folder",
          made[-1] == f"{ROOT}/Films", made[-1])
    texts = [x.text() for x in panel.menu_for_tree_item(None).actions() if not x.isSeparator()]
    check("[change] the tree's empty space: New folder…", texts == ["New folder…", "Show hidden files"],
          str(texts))
    texts = [x.text() for x in panel.menu_for_folder().actions() if not x.isSeparator()]
    check("[change] the list's empty space: New folder… first",
          texts == ["New folder…", "Refresh", "Copy server path", "Show hidden files"], str(texts))

    # after the server changed: ticks follow a rename, go with a delete
    panel.clear_selection()
    panel.check_entry("Music")
    panel.open_folder(f"{ROOT}/Music")
    album = ctl.fs[f"{ROOT}/Music"][0]
    panel.check_entry(album.name)
    panel.open_folder(ROOT)
    panel.check_entry("notes.txt")
    sel: list = []
    panel.selection_changed.connect(lambda e: sel.append([x.path for x in e]))
    panel.move_ticks(f"{ROOT}/Music", f"{ROOT}/Songs")
    paths = {e.path for e in panel._all_ticks()}
    check("[change] a rename moves the tick, and the ticks inside it",
          paths == {f"{ROOT}/Songs", f"{ROOT}/Songs/{album.name}", f"{ROOT}/notes.txt"}, str(paths))
    check("[change] ...and says so", bool(sel))
    panel.move_ticks(f"{ROOT}/notes.txt", f"{ROOT}/notes.md")
    ticked = panel.table.entry_model().ticked
    check("[change] a renamed file's tick moves (its name too)",
          f"{ROOT}/notes.md" in ticked and ticked[f"{ROOT}/notes.md"].name == "notes.md", str(list(ticked)))
    panel.forget_deleted([f"{ROOT}/Songs"])
    paths = {e.path for e in panel._all_ticks()}
    check("[change] a delete drops its ticks and those inside it", paths == {f"{ROOT}/notes.md"}, str(paths))
    # a folder that vanished from a fresh listing takes the ticks inside it along
    panel.check_entry("Bramble 1080p [SUB]", False)
    panel.open_folder(f"{ROOT}/Bramble 1080p [SUB]/Extras")
    panel.check_entry("Trailer.mkv")
    panel.open_folder(ROOT)
    ctl.fs[ROOT] = [e for e in ctl.fs[ROOT] if e.name != "Bramble 1080p [SUB]"]
    panel.refresh_folders([ROOT])
    paths = {e.path for e in panel._all_ticks()}
    check("[change] a folder gone from a fresh listing drops the ticks inside it",
          not any("Bramble" in p for p in paths), str(paths))
    # refresh_folders: the folder shown, and folders the tree has listed
    n = len(ctl.requests)
    panel.refresh_folders([ROOT, f"{ROOT}/Films", "/never/listed"])
    asked = ctl.requests[n:]
    check("[change] refresh_folders asks again for the folder shown and listed tree folders",
          (ROOT, True) in asked and (f"{ROOT}/Films", True) in asked
          and not any(p == "/never/listed" for p, _ in asked), str(asked))
    # select_when_listed: a new folder is picked once its listing comes back
    ctl.fs[ROOT] = ctl.fs[ROOT] + [_e(ROOT, "Brand new", True)]
    ctl.hold = True
    panel.select_when_listed(f"{ROOT}/Brand new")
    panel.refresh()
    ctl.hold = False
    ctl.reply(ROOT)
    cur = panel.table.currentIndex()
    check("[change] the new folder is picked once listed",
          cur.isValid() and panel.table.entry_model().entry(cur.row()).name == "Brand new")
    # offline: nothing
    panel.set_connected(False)
    n = (len(made), len(renamed), len(deleted))
    panel.request_new_folder()
    panel.request_rename()
    panel.request_delete()
    check("[change] the keys do nothing while not connected",
          (len(made), len(renamed), len(deleted)) == n)
    panel.close()
    panel.deleteLater()
    pump(0.05)


def fills(table) -> bool:
    h = table.header()
    return sum(h.sectionSize(c) for c in range(h.count())) == table.viewport().width()


def run_column_checks() -> None:
    """Name, Size and Modified can be dragged; Name fills the window until
    the user does; widths and sort order survive a restart."""
    panel, ctl = fresh()
    panel.show()
    pump(0.2)
    start(panel, ctl)
    pump(0.1)
    t, h = panel.table, panel.table.header()
    check("columns: Name, Size and Modified can be dragged",
          all(h.sectionResizeMode(c) == QHeaderView.Interactive
              for c in (B.COL_NAME, B.COL_SIZE, B.COL_DATE)))
    check("columns: start automatic and fill the list", t.columns_auto() and fills(t),
          f"{[h.sectionSize(c) for c in range(4)]} vs {t.viewport().width()}")
    check("columns: no sideways scroll bar while they fit",
          not t.horizontalScrollBar().isVisible())
    panel.resize(1000, 600)
    pump(0.1)
    check("columns: Name follows the window", t.columns_auto() and fills(t))
    panel.open_folder(f"{ROOT}/Films")
    pump(0.1)
    panel.open_folder(ROOT)
    pump(0.1)
    check("columns: changing folder keeps them automatic", t.columns_auto() and fills(t))

    model = t.entry_model()
    row = next(r for r in range(model.rowCount()) if model.entry(r).name == "TV Shows")
    h.resizeSection(B.COL_NAME, 320)          # what a drag does
    pump(0.1)
    check("columns: a drag makes the widths the user's", not t.columns_auto())
    check("columns: the › column takes up the slack",
          h.sectionSize(B.COL_NAME) == 320 and h.sectionSize(B.COL_OPEN) > B._OPEN_W and fills(t),
          f"{[h.sectionSize(c) for c in range(4)]}")
    cell = t.visualRect(model.index(row, B.COL_OPEN))
    y = cell.center().y()
    check("columns: the › still opens at the right-hand end",
          t.zone_at(QPoint(cell.right() - 12, y)) == (row, "open"), str(t.zone_at(QPoint(cell.right() - 12, y))))
    check("columns: the empty stretch before it is just the row",
          t.zone_at(QPoint(cell.left() + 6, y)) == (row, "row"), str(t.zone_at(QPoint(cell.left() + 6, y))))
    panel.resize(1300, 600)
    pump(0.1)
    check("columns: the user's widths stay when the window changes", h.sectionSize(B.COL_NAME) == 320)
    h.resizeSection(B.COL_NAME, 1500)
    pump(0.1)
    check("columns: wider than the list scrolls sideways", t.horizontalScrollBar().maximum() > 0)
    h.resizeSection(B.COL_NAME, 420)
    h.resizeSection(B.COL_DATE, 230)
    t.sortByColumn(B.COL_SIZE, Qt.DescendingOrder)
    pump(0.1)
    state = t.column_state()
    widths = [h.sectionSize(c) for c in (B.COL_NAME, B.COL_SIZE, B.COL_DATE)]

    other, octl = fresh()
    other.show()
    pump(0.1)
    start(other, octl)
    pump(0.1)
    ot, oh = other.table, other.table.header()
    ot.restore_column_state(state)
    pump(0.1)
    sizes = [e.size for e in other.visible_entries() if not e.is_dir]
    check("columns: widths come back after a restart",
          [oh.sectionSize(c) for c in (B.COL_NAME, B.COL_SIZE, B.COL_DATE)] == widths
          and not ot.columns_auto(), f"{[oh.sectionSize(c) for c in range(4)]} vs {widths}")
    check("columns: so does the sort order",
          oh.sortIndicatorSection() == B.COL_SIZE and oh.sortIndicatorOrder() == Qt.DescendingOrder
          and sizes == sorted(sizes, reverse=True), str(sizes[:4]))
    check("columns: still draggable after a restore",
          all(oh.sectionResizeMode(c) == QHeaderView.Interactive
              for c in (B.COL_NAME, B.COL_SIZE, B.COL_DATE)) and fills(ot))
    ot.fit_columns_to_window()
    pump(0.1)
    check("columns: Fit columns to the window goes back to automatic", ot.columns_auto() and fills(ot))
    for bad in ("", "nonsense", "{}", '{"header": "!!!"}', json.dumps({"header": 5}), "[1, 2]"):
        try:
            third, tctl = fresh()
            third.show()
            start(third, tctl)
            pump(0.05)
            third.table.restore_column_state(bad)
            ok = third.table.columns_auto() and fills(third.table)
            third.close()
        except Exception as exc:  # noqa: BLE001 - any exception is the failure
            ok = f"{type(exc).__name__}: {exc}"
        check(f"columns: a damaged saved state is ignored ({bad[:12]!r})", ok is True, str(ok))
    other.close()

    panel.resize(300, 600)
    pump(0.1)
    t.fit_columns_to_window()
    pump(0.1)
    check("columns: very narrow: Modified steps aside, Name keeps at least its minimum",
          h.isSectionHidden(B.COL_DATE) and h.sectionSize(B.COL_NAME) >= B._NAME_MIN
          and fills(t), str([h.sectionSize(c) for c in range(4)]))
    check("columns: …and the folder tree steps aside too (the choice to show it stays)",
          not panel.tree_shown() and panel.tree_squeezed() and panel.tree_wanted())
    panel.resize(1300, 600)
    pump(0.1)
    check("columns: wide again: Modified and the tree come back",
          not h.isSectionHidden(B.COL_DATE) and panel.tree_shown() and not panel.tree_squeezed()
          and fills(t), str([h.sectionSize(c) for c in range(4)]))
    panel.close()


def run_name_room_checks() -> None:
    """Names first: when the folder's names need more room than Name has,
    the dates lose their times, "Measuring…" becomes "…" (its tooltip says
    it), the › column narrows; then Modified steps aside; and a narrow panel
    puts the folder tree away by itself (Show / Hide folders is remembered)."""
    w = B.ColumnWidths(size=102, size_short=83, date=125, date_short=100, gutter=82)
    full = B.plan_columns(1200, 400, w)
    check("plan: room for every name: everything at full width",
          not full.compact and full.size == 102 and full.date == 125 and full.open == B._OPEN_W
          and full.name == 1200 - 102 - 125 - B._OPEN_W, str(full))
    short = B.plan_columns(650, 507, w)
    check("plan: names short of room: short dates, '…' sizes, a narrow ›",
          short.compact and not short.date_hidden and short.date == 100 and short.size == 83
          and short.open == B._OPEN_NARROW and short.name == 650 - 83 - 100 - B._OPEN_NARROW,
          str(short))
    hide = B.plan_columns(400, 507, w)
    check("plan: still too narrow for the names: Modified steps aside",
          hide.date_hidden and hide.date == 0 and hide.name == 400 - 83 - B._OPEN_NARROW, str(hide))
    keep = B.plan_columns(400, 180, w)
    check("plan: short names in a narrow list keep their dates",
          not keep.date_hidden and keep.name >= 180, str(keep))
    tiny = B.plan_columns(150, 507, w)
    check("plan: Name never below its minimum", tiny.name == B._NAME_MIN, str(tiny))
    fm = app.fontMetrics()
    check("cells: a date loses its time when it doesn't fit, then shortens",
          B.cell_date_text(fm, "Yesterday, 17:38", 400) == "Yesterday, 17:38"
          and B.cell_date_text(fm, "Yesterday, 17:38", fm.horizontalAdvance("Yesterday") + 2)
          == "Yesterday" and B.cell_date_text(fm, "12 Mar 2024", 400) == "12 Mar 2024")
    check("cells: 'Measuring…' becomes '…' when it doesn't fit",
          B.cell_size_text(fm, B.MEASURING, 30) == "…"
          and B.cell_size_text(fm, B.MEASURING, 200) == B.MEASURING
          and B.cell_size_text(fm, "16.4 GB", 30) == "16.4 GB")

    panel, ctl = fresh()
    panel.resize(900, 600)
    panel.show()
    pump(0.1)
    start(panel, ctl)
    pump(0.2)
    t, h, model = panel.table, panel.table.header(), panel.table.entry_model()
    longest = max((e.name for e in model.visible_entries()), key=lambda n: fm.horizontalAdvance(n))
    check("names: the widest name is measured", t.name_need() == min(
        B._NAME_CAP, t.fontMetrics().horizontalAdvance(longest) + t.column_widths().gutter))
    check("names: 900 px panel, long names: compact columns", t.plan.compact
          and h.sectionSize(B.COL_DATE) == t.column_widths().date_short
          and h.sectionSize(B.COL_OPEN) == B._OPEN_NARROW and fills(t),
          f"{t.plan} {[h.sectionSize(c) for c in range(4)]}")
    row = next(r for r in range(model.rowCount()) if model.entry(r).name == "Music")
    model.set_measuring([model.entry(row).path], True)
    check("names: a measuring folder's tooltip still says Measuring…",
          model.data(model.index(row, B.COL_SIZE), Qt.ToolTipRole) == B.MEASURING)
    when = model.data(model.index(row, B.COL_DATE), Qt.ToolTipRole)
    check("names: the date's tooltip gives it in full", bool(when)
          and when == model.date_text(model._order[row]), str(when))
    cell = t.visualRect(model.index(row, B.COL_OPEN))
    check("names: the narrow › still opens its folder",
          t.zone_at(QPoint(cell.right() - 6, cell.center().y())) == (row, "open"))
    model.set_measuring([model.entry(row).path], False)
    # A folder of short names keeps full columns at the same width.
    panel.open_folder(f"{ROOT}/TV Shows")
    pump(0.1)
    check("names: short names, same panel: full columns again", not t.plan.compact
          and h.sectionSize(B.COL_OPEN) == B._OPEN_W, str(t.plan))
    panel.open_folder(ROOT)
    pump(0.1)

    # Show / Hide folders: a button in the path row, remembered by the window.
    told = []
    panel.tree_wanted_changed.connect(told.append)
    panel.resize(1300, 600)
    pump(0.1)
    btn = panel._btn_tree
    check("tree button: shown, pressed, 'Hide folders'", panel.tree_shown() and btn.isChecked()
          and btn.toolTip() == "Hide folders", btn.toolTip())
    QTest.mouseClick(btn, Qt.LeftButton)
    pump(0.1)
    check("tree button: Hide folders hides it and says so", not panel.tree_shown()
          and not panel.tree_wanted() and told == [False] and btn.toolTip() == "Show folders"
          and not btn.isChecked(), f"{told} {btn.toolTip()}")
    check("tree button: the list takes the room", t.viewport().width() > 1000,
          str(t.viewport().width()))
    QTest.mouseClick(btn, Qt.LeftButton)
    pump(0.1)
    check("tree button: Show folders brings it back", panel.tree_shown() and told == [False, True])
    # Too narrow: it steps aside by itself, without changing the choice.
    panel.resize(620, 600)
    pump(0.1)
    check("narrow: the tree steps aside by itself", not panel.tree_shown()
          and panel.tree_squeezed() and panel.tree_wanted() and told == [False, True]
          and "narrow" in btn.toolTip(), btn.toolTip())
    check("narrow: names keep the room (Name ≥ TREE_ROOM)", h.sectionSize(B.COL_NAME) >= B.TREE_ROOM,
          str(h.sectionSize(B.COL_NAME)))
    QTest.mouseClick(btn, Qt.LeftButton)
    pump(0.1)
    check("narrow: Show folders shows it anyway", panel.tree_shown() and panel.tree_wanted())
    panel.resize(1300, 600)
    pump(0.1)
    panel.resize(620, 600)
    pump(0.1)
    check("narrow again later: it steps aside again", not panel.tree_shown())
    panel.resize(1300, 600)
    pump(0.1)
    check("wide: back by itself", panel.tree_shown() and told == [False, True])
    panel.set_tree_wanted(False)
    panel.reset()
    start(panel, ctl)
    pump(0.1)
    check("hidden by choice: stays hidden after a reset and a new listing",
          not panel.tree_shown() and not panel.tree_wanted())
    panel.close()


def run_path_row_checks() -> None:
    """The search box gives way before the current folder's breadcrumb is cut."""
    panel, ctl = fresh()
    panel.resize(1300, 600)
    panel.show()
    pump(0.1)
    start(panel, ctl)
    deep = f"{ROOT}/TV Shows/Lantern Street (2022)/Season 2/Featurettes and behind the scenes"
    panel.open_folder(deep)
    pump(0.2)
    crumbs = panel._loc.crumbs
    wide_filter = panel._filter_box.width()
    for width in (720, 620):
        panel.resize(width, 600)
        pump(0.15)
        last = crumbs._chips[-1]
        # Only the chip's own cap (_CHIP_MAX) may shorten it, never narrowness.
        # With Noto Sans 10 this name is under the cap; a wider font may pass it.
        whole = last.fontMetrics().elidedText(last.property("full"), Qt.ElideMiddle, B._CHIP_MAX)
        check(f"path row at {width}: the current folder's breadcrumb is whole",
              last.isVisible() and last.text().replace("&&", "&") == whole,
              f"{last.text()!r} filter={panel._filter_box.width()}")
    check("path row: the search box gave way first", panel._filter_box.width() < wide_filter
          and panel._filter_box.width() >= B._FILTER_MIN,
          f"{wide_filter} -> {panel._filter_box.width()}")
    panel.resize(1300, 600)
    pump(0.15)
    check("path row: wide again: the search box is back to its size",
          panel._filter_box.width() == wide_filter, str(panel._filter_box.width()))
    panel.close()


def add_upper_folders(ctl) -> None:
    """The server above the start folder: /, /home (two users), /home/user
    with hidden things, and a /srv tree to type a way into."""
    home_parent = ROOT.rsplit("/", 1)[0]               # /home/user
    base = ROOT.rsplit("/", 1)[1]                      # downloads
    ctl.fs[home_parent] = [_e(home_parent, n, True) for n in (base, "watch", "files", ".config")] + [
        _e(home_parent, ".profile", False, 800)]
    ctl.fs[f"{home_parent}/watch"] = [_e(f"{home_parent}/watch", ".keep", False, 0)]
    ctl.fs[f"{home_parent}/.config"] = [_e(f"{home_parent}/.config", "app.conf", False, 120)]
    ctl.fs["/home"] = [_e("/home", n, True) for n in ("user", "other")]
    ctl.fs["/"] = [_e("", n, True) for n in ("home", "srv", "tmp")]
    ctl.fs["/srv"] = [_e("/srv", "media", True)]
    ctl.fs["/srv/media"] = [_e("/srv/media", "tv", True)]
    ctl.fs["/srv/media/tv"] = [_e("/srv/media/tv", "Show.S01E01.mkv", False, 9_000_000)]


def child_paths(item) -> list[str]:
    return [item.child(i).data(0, B.PATH_ROLE) for i in range(item.childCount())]


def shown_child_names(item) -> list[str]:
    return [item.child(i).text(0) for i in range(item.childCount()) if not item.child(i).isHidden()]


def background_requests(ctl, since: int) -> list[str]:
    return [p for p, _ in ctl.requests[since:] if p in ("/", "/home", "/home/user")]


def run_tree_checks() -> None:
    """The tree always starts at "/": the way down to the start folder is
    open, the start folder is marked under its own name, the folders above
    are listed lazily (never ahead of what the user asks for), and a folder
    the server won't list keeps the way down without an error."""
    panel, ctl = fresh()
    add_upper_folders(ctl)
    home_parent = ROOT.rsplit("/", 1)[0]
    panel.show()
    panel.activateWindow()
    pump(0.1)
    start(panel, ctl)
    tree = panel.tree
    top = tree.topLevelItem(0)
    start_item = tree.item_for(ROOT)
    check("[tree] one top item: / with the server icon's tooltip",
          tree.topLevelItemCount() == 1 and top.text(0) == "/"
          and top.data(0, B.PATH_ROLE) == "/" and top.toolTip(0) == "The top of the server")
    check("[tree] the way down from / to the start folder is open",
          all(tree.item_for(p) is not None and tree.item_for(p).isExpanded()
              for p in ("/", "/home", home_parent, ROOT)),
          str([(p, tree.item_for(p).isExpanded() if tree.item_for(p) else None)
               for p in ("/", "/home", home_parent, ROOT)]))
    check("[tree] the start folder keeps its real name, marked in its tooltip",
          start_item.text(0) == "downloads" and f"Start folder: {ROOT}" in start_item.toolTip(0),
          f"{start_item.text(0)} {start_item.toolTip(0)}")
    check("[tree] ...and is opened and listed", start_item.childCount() == 8
          and tree.is_listed(ROOT), str(start_item.childCount()))
    check("[tree] the folder shown is the tree's selected item (for screen readers)",
          start_item.isSelected() and len(tree.selectedItems()) == 1 and tree.currentItem() is start_item)
    check("[tree] the start folder is asked for once, nothing above it yet",
          ctl.requests == [(ROOT, False)], str(ctl.requests))
    check("[tree] above it, only the way down so far", child_paths(top) == ["/home"]
          and not tree.is_listed("/"), str(child_paths(top)))
    check("[tree] tree and list rows are the same compact height",
          tree.row_height() == panel.table.row_height() == theme.list_row_height(),
          f"{tree.row_height()} {panel.table.row_height()} {theme.list_row_height()}")

    # lazily, nearest first, one at a time, only when idle
    n = len(ctl.requests)
    pump(0.6)
    check("[lazy] nothing above is asked for right away", background_requests(ctl, n) == [],
          str(ctl.requests[n:]))
    panel.table.activity.emit()          # the user is busy in the list: wait longer
    pump(0.9)
    check("[lazy] ...nor while the user is busy", background_requests(ctl, n) == [],
          str(ctl.requests[n:]))
    pump(0.6)
    check("[lazy] then the folder just above, alone", background_requests(ctl, n) == [home_parent],
          str(ctl.requests[n:]))
    pump(1.5)
    pump(1.5)
    check("[lazy] then the next ones up, one at a time", background_requests(ctl, n)
          == [home_parent, "/home", "/"], str(ctl.requests[n:]))
    check("[lazy] / now shows its other folders around the way down",
          child_paths(top) == ["/home", "/srv", "/tmp"], str(child_paths(top)))
    check("[lazy] the folder above shows its folders, hidden ones hidden",
          shown_child_names(tree.item_for(home_parent)) == ["downloads", "files", "watch"],
          str(shown_child_names(tree.item_for(home_parent))))
    check("[lazy] the list never moved", panel.current_path() == ROOT and panel.state() == "list")
    n = len(ctl.requests)
    pump(1.5)
    check("[lazy] and nothing is asked twice", ctl.requests[n:] == [], str(ctl.requests[n:]))

    # a slow server: what the user asks for goes first
    slow, sctl = fresh()
    add_upper_folders(sctl)
    slow.show()
    start(slow, sctl)
    sctl.hold = True
    slow.open_folder(f"{ROOT}/TV Shows")
    pump(1.6)
    check("[lazy] while a folder the user opened is on its way, nothing else is asked",
          sctl.requests == [(ROOT, False), (f"{ROOT}/TV Shows", False)], str(sctl.requests))
    sctl.hold = False
    sctl.reply(f"{ROOT}/TV Shows")
    n = len(sctl.requests)
    pump(1.5)
    check("[lazy] ...then the folders above follow, once it's quiet",
          background_requests(sctl, n)[:1] == [ROOT.rsplit("/", 1)[0]], str(sctl.requests[n:]))
    slow.close()
    slow.deleteLater()

    # a shared server: /home can't be listed
    shared, hctl = fresh()
    add_upper_folders(hctl)
    hctl.fail_paths["/home"] = "Permission denied"
    shared.show()
    start(shared, hctl)
    pump(1.5)
    pump(1.5)
    pump(1.5)
    home = shared.tree.item_for("/home")
    kinds = [home.child(i).data(0, B.KIND_ROLE) for i in range(home.childCount())]
    check("[denied] a folder above that can't be listed keeps the way down",
          child_paths(home) == ["/home/user"] and "error" not in kinds, f"{child_paths(home)} {kinds}")
    check("[denied] ...with no error on screen, at most a quiet tooltip",
          shared.state() == "list" and not shared._banner.isVisibleTo(shared)
          and "show what else is in this folder" in home.toolTip(0), home.toolTip(0))
    check("[denied] ...and isn't asked again and again",
          [p for p, _ in hctl.requests].count("/home") == 1, str(hctl.requests))
    check("[denied] the folders around it are still listed",
          child_paths(shared.tree.topLevelItem(0)) == ["/home", "/srv", "/tmp"])
    shared.close()
    shared.deleteLater()

    # Up from the start folder: the same tree, the folder above selected
    panel._go_up()
    pump(0.05)
    check("[up] Up goes above the start folder", panel.current_path() == home_parent
          and panel.state() == "list", f"{panel.current_path()} {panel.state()}")
    check("[up] the folder it came from is picked in the list",
          panel.table.currentIndex().isValid()
          and panel.table.entry_model().entry(panel.table.currentIndex().row()).name == "downloads")
    check("[up] the tree isn't re-rooted: / is still the only top item",
          tree.topLevelItemCount() == 1 and tree.topLevelItem(0) is top
          and tree.currentItem() is tree.item_for(home_parent)
          and tree.item_for(home_parent).isSelected())
    check("[up] crumbs show the real path", [t for t, _ in panel._loc.crumbs._crumbs] == ["/", "home", "user"])
    check("[up] the start folder stays marked", f"Start folder: {ROOT}" in tree.item_for(ROOT).toolTip(0))
    panel.open_folder("/")
    check("[up] all the way to /, then no further", panel.current_path() == "/"
          and not panel._btn_up.isEnabled() and tree.currentItem() is top)

    # a typed path anywhere
    panel.open_folder("/srv/media/tv")
    item = tree.item_for("/srv/media/tv")
    check("[typed] a typed path anywhere opens", panel.current_path() == "/srv/media/tv"
          and names_of(panel.visible_entries()) == ["Show.S01E01.mkv"])
    check("[typed] ...and is revealed under / the same way",
          item is not None and tree.currentItem() is item and item.parent() is tree.item_for("/srv/media")
          and tree.item_for("/srv/media").isExpanded() and tree.item_for("/srv").parent() is top)
    panel.open_folder(f"{home_parent}/nope")
    check("[typed] a mistyped folder says it isn't there", panel.state() == "error")
    check("[typed] ...and leaves nothing behind in the tree", tree.item_for(f"{home_parent}/nope") is None)

    # hidden folders and files
    hidden = tree.item_for(f"{home_parent}/.config")
    check("[hidden] a hidden folder is out of the tree by default", hidden is not None and hidden.isHidden())
    panel.open_folder(home_parent)
    check("[hidden] ...and out of the list",
          names_of(panel.visible_entries()) == ["downloads", "files", "watch"],
          str(names_of(panel.visible_entries())))
    flips = []
    panel.show_hidden_changed.connect(flips.append)
    panel.activateWindow()            # the other panels above took the window focus
    pump(0.05)
    panel.table.setFocus()
    if sys.platform == "darwin":      # ⇧⌘. on the Mac (⌘H hides the app); ftptus/ui/keys.py
        QTest.keyClick(panel.table, Qt.Key_Period, Qt.ControlModifier | Qt.ShiftModifier)
    else:
        QTest.keyClick(panel.table, Qt.Key_H, Qt.ControlModifier)
    check("[hidden] Ctrl+H shows them, in the list and the tree",
          names_of(panel.visible_entries()) == [".config", "downloads", "files", "watch", ".profile"]
          and not hidden.isHidden() and panel.show_hidden() and flips == [True],
          f"{names_of(panel.visible_entries())} {flips}")
    menu = panel.menu_for_folder()
    toggle = next(a for a in menu.actions() if a.text() == "Show hidden files")
    check("[hidden] the menu has it, ticked", toggle.isCheckable() and toggle.isChecked())
    toggle.trigger()
    check("[hidden] ...and unticking it hides them again", not panel.show_hidden()
          and hidden.isHidden() and len(panel.visible_entries()) == 3 and flips == [True, False])
    panel.open_folder(f"{home_parent}/.config")
    check("[hidden] a hidden folder you go into shows in the tree while you're there",
          not tree.item_for(f"{home_parent}/.config").isHidden()
          and names_of(panel.visible_entries()) == ["app.conf"])
    panel.open_folder(f"{home_parent}/watch")
    check("[hidden] leaving it hides it again", tree.item_for(f"{home_parent}/.config").isHidden())
    check("[hidden] a folder holding only hidden files says so",
          panel.state() == "hidden-only" and panel._state.button.text() == "Show hidden files",
          f"{panel.state()} {panel._state.button.text()}")
    panel._state.button.click()
    check("[hidden] ...and its button shows them", panel.state() == "list"
          and names_of(panel.visible_entries()) == [".keep"])
    panel.set_show_hidden(False)

    # a new start folder: a fresh tree, still from /
    panel.set_root(f"{ROOT}/TV Shows")
    check("[tree] a new start folder starts a fresh tree from /",
          tree.topLevelItemCount() == 1 and tree.topLevelItem(0).text(0) == "/"
          and tree.item_for(f"{ROOT}/TV Shows") is not None
          and "Start folder:" in tree.item_for(f"{ROOT}/TV Shows").toolTip(0)
          and tree.item_for(f"{ROOT}/TV Shows").text(0) == "TV Shows")
    panel.close()
    panel.deleteLater()
    pump(0.05)


def run_tree_width_checks() -> None:
    """Deep or long folder names are shortened in the middle; the tree never
    scrolls sideways, so the arrows stay in view."""
    panel, ctl = fresh()
    panel.show()
    pump(0.2)
    start(panel, ctl)
    pump(0.1)
    for path in (f"{ROOT}/TV Shows", f"{ROOT}/TV Shows/Lantern Street (2022)",
                 f"{ROOT}/TV Shows/Lantern Street (2022)/Season 2",
                 f"{ROOT}/TV Shows/Lantern Street (2022)/Season 2/Featurettes and behind the scenes"):
        panel.open_folder(path)
        pump(0.05)
    tree = panel.tree
    deep = tree.item_for(f"{ROOT}/TV Shows/Lantern Street (2022)/Season 2/Featurettes and behind the scenes")
    check("tree: a deep folder is reachable", deep is not None and tree.currentItem() is deep)
    check("tree: no sideways scrolling, ever",
          tree.horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
          and not tree.horizontalScrollBar().isVisible())
    check("tree: one column, exactly as wide as the tree",
          tree.header().sectionSize(0) == tree.viewport().width(),
          f"{tree.header().sectionSize(0)} vs {tree.viewport().width()}")
    rect = tree.visualItemRect(deep)
    check("tree: a long name is shortened in the middle, within the tree",
          tree.textElideMode() == Qt.ElideMiddle and rect.right() <= tree.viewport().width()
          and tree.fontMetrics().horizontalAdvance(deep.text(0)) > rect.width() - 30
          and "Featurettes" in deep.toolTip(0), f"{rect} {tree.viewport().width()}")
    panel.close()
    panel.deleteLater()
    pump(0.05)


def run_interaction_checks() -> None:
    """Keyboard, menus, the mouse's Back button, empty folders, offline,
    reconnecting, another server, and the tree/list split."""
    panel, ctl = fresh()
    panel.show()
    panel.activateWindow()
    pump(0.1)
    start(panel, ctl)
    m = panel.table.entry_model()

    # Enter ticks a file; Ctrl+A toggles everything
    _, row = row_rect(panel, "notes.txt")
    panel.table.setFocus()
    panel.table.setCurrentIndex(m.index(row, B.COL_NAME))
    QTest.keyClick(panel.table, Qt.Key_Return)
    check("[keys] Enter on a file ticks it", names_of(panel.selected_entries()) == ["notes.txt"]
          and panel.current_path() == ROOT)
    QTest.keyClick(panel.table, Qt.Key_Return)
    check("[keys] ...and again unticks it", panel.selected_entries() == [])
    QTest.keyClick(panel.table, Qt.Key_A, Qt.ControlModifier)
    check("[keys] Ctrl+A ticks everything", len(panel.selected_entries()) == 12)
    QTest.keyClick(panel.table, Qt.Key_A, Qt.ControlModifier)
    check("[keys] Ctrl+A again unticks everything (like the header box)", panel.selected_entries() == [])

    # the keyboard's menu is for the current row
    menus: list[tuple[int, QPoint]] = []
    panel.table.menu_requested.connect(lambda r, p: menus.append((r, p)))
    shown: list = []
    panel._popup = lambda menu, where: shown.append([a.text() for a in menu.actions() if not a.isSeparator()])
    _, row = row_rect(panel, "Music")
    panel.table.setCurrentIndex(m.index(row, B.COL_NAME))
    rect = panel.table.visualRect(m.index(row, B.COL_NAME))
    # Qt gives a keyboard menu a point in the list's own coordinates (above the
    # rows' area by the column titles): it must not pick the row below.
    widget_pos = panel.table.viewport().mapTo(panel.table, rect.center())
    QApplication.sendEvent(panel.table, QContextMenuEvent(QContextMenuEvent.Keyboard, widget_pos,
                                                          panel.table.mapToGlobal(widget_pos)))
    check("[menu] the Menu key opens the current row's menu", menus and menus[-1][0] == row
          and shown and shown[-1][0] == "Open", f"{menus[-1:]} {shown[-1:]} want row {row}")
    QTest.keyClick(panel.table, Qt.Key_F10, Qt.ShiftModifier)
    check("[menu] so does Shift+F10", len(menus) == 2 and menus[-1][0] == row, str(menus))
    _, frow = row_rect(panel, "notes.txt")
    fpos = panel.table.visualRect(m.index(frow, B.COL_SIZE)).center()
    QApplication.sendEvent(panel.table.viewport(), QContextMenuEvent(
        QContextMenuEvent.Mouse, fpos, panel.table.viewport().mapToGlobal(fpos)))
    check("[menu] a right-click opens the clicked row's menu", menus[-1][0] == frow
          and shown[-1][0] == "Download", f"{menus[-1]} {shown[-1]}")
    tree_menus: list = []
    panel.tree.menu_requested.connect(lambda item, p: tree_menus.append(item))
    panel.tree.setCurrentItem(panel.tree.item_for(f"{ROOT}/Films"))
    QApplication.sendEvent(panel.tree, QContextMenuEvent(QContextMenuEvent.Keyboard, QPoint(2, 2),
                                                         panel.tree.mapToGlobal(QPoint(2, 2))))
    check("[menu] the Menu key in the tree is for its current folder",
          tree_menus and tree_menus[-1] is panel.tree.item_for(f"{ROOT}/Films")
          and shown[-1][:2] == ["Open", "Download"], str(shown[-1]))

    # the mouse's Back button
    panel.open_folder(f"{ROOT}/Films")
    QTest.mouseClick(panel.table.viewport(), Qt.BackButton, Qt.NoModifier, QPoint(40, 40))
    check("[mouse] the Back side button goes back", panel.current_path() == ROOT, panel.current_path())
    panel.open_folder(f"{ROOT}/Films")
    QTest.mouseClick(panel.tree.viewport(), Qt.BackButton, Qt.NoModifier, QPoint(20, 20))
    check("[mouse] ...over the tree too", panel.current_path() == ROOT, panel.current_path())

    # an empty folder offers the way up
    panel.open_folder(f"{ROOT}/Nothing here yet")
    check("[empty] an empty folder offers Go up a folder",
          panel.state() == "empty" and panel._state.button.isVisible()
          and panel._state.button.text() == "Go up a folder", panel._state.button.text())
    panel._state.button.click()
    check("[empty] ...which goes up", panel.current_path() == ROOT and panel.state() == "list")

    # folder sizes: blank until measured, the tooltip says how
    panel.forget_sizes()
    music = m.find("Music")
    _, mrow = row_rect(panel, "Music")
    check("[size] an unmeasured folder's size is blank",
          m.size_text(music) == "" and m.data(m.index(mrow, B.COL_SIZE), Qt.DisplayRole) == ""
          and m.data(m.index(mrow, B.COL_SIZE), Qt.ToolTipRole) == "Tick the folder to see how big it is")

    # the location bar is a Tab stop
    panel._btn_up.setEnabled(True)
    panel._btn_up.setFocus(Qt.TabFocusReason)
    QTest.keyClick(panel._btn_up, Qt.Key_Tab)
    loc = panel._loc
    check("[location] Tab into the location bar types, the path selected",
          loc.is_editing() and loc.edit.hasFocus() and loc.edit.selectedText() == ROOT,
          f"{loc.is_editing()} {app.focusWidget()} {loc.edit.selectedText()!r}")
    QTest.keyClick(loc.edit, Qt.Key_Escape)
    check("[location] Esc goes back to the breadcrumbs, focus staying there",
          not loc.is_editing() and loc.hasFocus(), str(app.focusWidget()))
    QTest.keyClick(loc, Qt.Key_Tab)
    check("[location] Tab moves on to the search box", panel._filter.hasFocus(), str(app.focusWidget()))
    QTest.keyClick(panel._filter, Qt.Key_Tab, Qt.ShiftModifier)
    check("[location] Shift+Tab comes back into it, typing", loc.is_editing() and loc.edit.hasFocus())
    QTest.keyClick(loc.edit, Qt.Key_Tab, Qt.ShiftModifier)
    check("[location] Shift+Tab from the text goes on back, not round again",
          panel._btn_up.hasFocus() and not loc.is_editing(), str(app.focusWidget()))
    for keys in ((Qt.Key_F6, Qt.NoModifier), (Qt.Key_D, Qt.AltModifier), (Qt.Key_L, Qt.ControlModifier)):
        panel.table.setFocus()
        QTest.keyClick(panel.table, *keys)
        ok = loc.is_editing() and loc.edit.hasFocus()
        QTest.keyClick(loc.edit, Qt.Key_Escape)
        check(f"[location] {QKeySequence(keys[0] | keys[1]).toString()} types a location", ok)

    # offline: the last path stays, greyed
    panel.set_connected(False)
    chips = loc.crumbs._chips
    check("[offline] the location bar keeps the last path, greyed",
          [c.property("full") for c in chips] == ["/", "home", "user", "downloads"]
          and not loc.isEnabled() and not chips[-1].isEnabled())
    panel.set_connected(True)

    # the split between tree and list is kept
    panel._split.setSizes([311, panel._split.width() - 311 - panel._split.handleWidth()])
    state = panel.split_state()
    other, octl = fresh()
    other.restore_split_state(state)
    other.show()
    start(other, octl)
    pump(0.05)
    check("[split] the tree's width comes back", other._split.sizes()[0] == 311
          and json.loads(state) == {"tree": 311}, f"{state} {other._split.sizes()}")
    other.restore_split_state('{"tree": 260}')
    check("[split] ...also once shown", other._split.sizes()[0] == 260, str(other._split.sizes()))
    for bad in ("", "x", "[]", '{"tree": "wide"}', '{"tree": 5}', '{"tree": 1e9}'):
        try:
            other.restore_split_state(bad)
            ok = other._split.sizes()[0] == 260
        except Exception as exc:  # noqa: BLE001 - any exception is the failure
            ok = f"{type(exc).__name__}: {exc}"
        check(f"[split] a damaged state is ignored ({bad!r})", ok is True, str(ok))
    other.close()
    other.deleteLater()

    # reconnecting to the same server keeps the folder and Back's history
    bz = f"{ROOT}/Bramble 1080p [SUB]"
    panel.open_folder(bz)
    panel.open_folder(f"{bz}/Extras")
    panel.check_entry("Trailer.mkv")
    back = list(panel._back)
    panel.set_connected(False)
    panel.show_connecting()
    n = len(ctl.requests)
    panel.set_connected(True)
    panel.reconnected(ROOT)
    check("[reconnect] stays in the folder, refreshing it",
          panel.current_path() == f"{bz}/Extras" and panel.state() == "list"
          and ctl.requests[n:] == [(f"{bz}/Extras", True)], f"{panel.current_path()} {ctl.requests[n:]}")
    check("[reconnect] Back's history and the ticks are kept", panel._back == back
          and names_of(panel.selected_entries()) == ["Trailer.mkv"], f"{panel._back} vs {back}")
    extras = ctl.fs.pop(f"{bz}/Extras")
    panel.set_connected(False)
    panel.set_connected(True)
    panel.reconnected(ROOT)
    check("[reconnect] if the folder has gone meanwhile, the start folder opens",
          panel.current_path() == ROOT and panel.state() == "list", f"{panel.current_path()} {panel.state()}")
    ctl.fs[f"{bz}/Extras"] = extras
    panel.reconnected(f"{ROOT}/TV Shows")
    check("[reconnect] another start folder starts afresh", panel.current_path() == f"{ROOT}/TV Shows"
          and panel._back == [] and panel.tree.item_for(f"{ROOT}/TV Shows") is not None)

    # another server: reset() forgets everything, even with the same start folder
    panel.set_root(ROOT)
    panel.open_folder(ROOT)
    panel.check_entry("notes.txt")
    panel.open_folder(f"{ROOT}/Films")
    sel: list = []
    panel.selection_changed.connect(lambda e: sel.append(list(e)))
    panel.reset()
    check("[reset] forgets the list, the tree, the ticks and the history",
          panel.visible_entries() == [] and panel.selected_entries() == [] and sel[-1:] == [[]]
          and panel.tree.topLevelItemCount() == 0 and panel._back == [] and panel.current_path() == "")
    ctl.hold = True
    n = len(ctl.requests)
    panel.set_root(ROOT)
    panel.open_folder(ROOT)
    check("[reset] the same start folder path is asked for again, from scratch",
          ctl.requests[n:] == [(ROOT, False)] and panel.state() == "loading"
          and panel.visible_entries() == [] and panel.selected_entries() == [],
          f"{ctl.requests[n:]} {panel.state()} {len(panel.visible_entries())}")
    ctl.hold = False
    ctl.reply(ROOT)
    check("[reset] ...and shows the new server's listing with nothing ticked",
          panel.state() == "list" and ticked_names(panel) == set())
    panel.close()
    panel.deleteLater()
    pump(0.05)


def drag_events(widget, pos: QPoint, mime, *, drop: bool = True,
                actions=Qt.CopyAction | Qt.MoveAction) -> dict:
    """Send a drag enter, a move and (if `drop`) a drop at `pos`, as a file
    manager's drag would; say what was accepted."""
    out = {}
    enter = QDragEnterEvent(QPointF(pos), actions, mime, Qt.LeftButton, Qt.NoModifier)
    QApplication.sendEvent(widget, enter)
    out["enter"] = enter.isAccepted()
    move = QDragMoveEvent(QPointF(pos), actions, mime, Qt.LeftButton, Qt.NoModifier)
    QApplication.sendEvent(widget, move)
    out["move"] = move.isAccepted()
    out["move_action"] = move.dropAction()
    if drop:
        ev = QDropEvent(QPointF(pos), actions, mime, Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(widget, ev)
        out["drop"] = ev.isAccepted()
        out["drop_action"] = ev.dropAction()
    return out


def local_files(*paths: str) -> QMimeData:
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
    return mime


def drop_at(widget, pos: QPoint, mime: QMimeData, actions=Qt.CopyAction | Qt.MoveAction) -> tuple:
    """Just the drop (after a hover sent earlier).  `mime` stays referenced
    here while the event points at it."""
    ev = QDropEvent(QPointF(pos), actions, mime, Qt.LeftButton, Qt.NoModifier)
    QApplication.sendEvent(widget, ev)
    return ev.isAccepted(), ev.dropAction()


def run_drag_drop_checks() -> None:
    """Local files dropped on the list, a folder row, a tree folder or a
    breadcrumb upload there; ticked rows drag out as REMOTE_ENTRIES_MIME."""
    panel, ctl = fresh()
    panel.show()
    pump(0.1)
    start(panel, ctl)
    drops: list[tuple[list, str]] = []
    panel.upload_dropped.connect(lambda paths, folder: drops.append((list(paths), folder)))
    files = ["/home/user/Videos/Parakeets.mkv", "/home/user/Videos/Extras"]
    t, m = panel.table, panel.table.entry_model()
    vp = t.viewport()

    # onto a file row or the empty part: the folder shown
    rect, _ = row_rect(panel, "notes.txt")
    got = drag_events(vp, rect.center(), local_files(*files), drop=False)
    check("[drop] dragging files over a file row offers the folder shown",
          got["enter"] and got["move"] and t.drop_row() == -1
          and panel.drop_hint() == f"Upload to {ROOT}", f"{got} {t.drop_row()} {panel.drop_hint()!r}")
    check("[drop] ...always as a copy, never a move", got["move_action"] == Qt.CopyAction)
    accepted, action = drop_at(vp, rect.center(), local_files(*files))
    check("[drop] a drop there emits upload_dropped for the folder shown",
          drops == [(files, ROOT)] and accepted and action == Qt.CopyAction, str(drops))
    check("[drop] ...and the hint goes", panel.drop_hint() == "" and t.drop_row() == -2)
    empty_pos = QPoint(vp.width() // 2, vp.height() - 8)
    got = drag_events(vp, empty_pos, local_files(files[0]))
    check("[drop] the empty part of the list: the folder shown", got.get("drop")
          and drops[-1] == ([files[0]], ROOT), str(drops[-1]))

    # onto a folder row: that folder, highlighted while hovering
    rect, row = row_rect(panel, "Music")
    got = drag_events(vp, rect.center(), local_files(*files), drop=False)
    check("[drop] over a folder row: that folder, the row highlighted",
          got["move"] and t.drop_row() == row and panel.drop_hint() == f"Upload to {ROOT}/Music",
          f"{t.drop_row()} {panel.drop_hint()!r}")
    drop_at(vp, rect.center(), local_files(*files))
    check("[drop] ...and the drop goes into it", drops[-1] == (files, f"{ROOT}/Music"), str(drops[-1]))

    # onto a folder in the tree; resting there opens it
    tree = panel.tree
    tv = tree.item_for(f"{ROOT}/TV Shows")
    tv.setExpanded(False)
    pos = tree.visualItemRect(tv).center()
    n_req = len(ctl.requests)
    got = drag_events(tree.viewport(), pos, local_files(files[0]), drop=False)
    check("[drop] over a tree folder: that folder", got["move"] and tree.drop_path() == f"{ROOT}/TV Shows"
          and panel.drop_hint() == f"Upload to {ROOT}/TV Shows", f"{tree.drop_path()} {panel.drop_hint()!r}")
    pump(0.4)
    check("[drop] ...not opened at once", not tv.isExpanded())
    pump(0.5)
    check("[drop] ...opened after resting there a moment", tv.isExpanded()
          and (f"{ROOT}/TV Shows", False) in ctl.requests[n_req:], str(ctl.requests[n_req:]))
    drop_at(tree.viewport(), pos, local_files(files[0]))
    check("[drop] a drop on a tree folder goes there", drops[-1] == ([files[0]], f"{ROOT}/TV Shows"))
    top_pos = tree.visualItemRect(tree.topLevelItem(0)).center()
    drag_events(tree.viewport(), top_pos, local_files(files[0]))
    check("[drop] ...on / too", drops[-1] == ([files[0]], "/"), str(drops[-1]))

    # onto a breadcrumb
    crumbs = panel._loc.crumbs
    chip = crumbs.chip_for("/home/user")
    cpos = chip.geometry().center()
    got = drag_events(crumbs, cpos, local_files(*files), drop=False)
    check("[drop] over a breadcrumb: its folder", got["move"] and crumbs.drop_path() == "/home/user"
          and panel.drop_hint() == "Upload to /home/user", f"{crumbs.drop_path()} {panel.drop_hint()!r}")
    drop_at(crumbs, cpos, local_files(*files))
    check("[drop] ...and the drop goes there", drops[-1] == (files, "/home/user"), str(drops[-1]))

    # an empty folder's page takes drops too
    panel.open_folder(f"{ROOT}/Nothing here yet")
    got = drag_events(panel._state, QPoint(40, 40), local_files(files[0]))
    check("[drop] an empty folder's page takes files for that folder",
          got.get("drop") and drops[-1] == ([files[0]], f"{ROOT}/Nothing here yet"), str(drops[-1]))
    panel.open_folder(ROOT)

    # what isn't accepted
    n = len(drops)
    text = QMimeData()
    text.setText("hello")
    got = drag_events(vp, QPoint(40, 40), text)
    check("[drop] text isn't taken", not got["enter"] and not got["drop"] and len(drops) == n)
    ours = QMimeData()
    ours.setData(B.REMOTE_ENTRIES_MIME, QByteArray(b"[]"))
    got = drag_events(vp, QPoint(40, 40), ours)
    check("[drop] the server's own entries aren't uploaded back", not got["drop"] and len(drops) == n)
    web = QMimeData()
    web.setUrls([QUrl("https://example.com/file.mkv")])
    got = drag_events(vp, QPoint(40, 40), web)
    check("[drop] web addresses aren't taken", not got["drop"] and len(drops) == n)
    panel.set_connected(False)
    got = drag_events(panel._state, QPoint(40, 40), local_files(files[0]))
    got2 = drag_events(crumbs, cpos, local_files(files[0]))
    check("[drop] nothing is taken while not connected", not got["enter"] and not got2["enter"]
          and len(drops) == n and panel.drop_hint() == "")
    panel.set_connected(True)

    # dragging ticked rows out
    dragged: list[tuple[list, bytes]] = []          # (formats, payload) of each drag
    panel._exec_drag = lambda drag: dragged.append(
        (list(drag.mimeData().formats()), bytes(drag.mimeData().data(B.REMOTE_ENTRIES_MIME))))
    film = "Parakeets.2025.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv"
    panel.check_entry(film)
    panel.check_entry("Music")
    panel.set_folder_size(f"{ROOT}/Music", 1_234_000_000)
    rect, _ = row_rect(panel, film)
    QTest.mousePress(vp, Qt.LeftButton, Qt.NoModifier, rect.center())
    far = rect.center() + QPoint(0, QApplication.startDragDistance() + 6)
    QApplication.sendEvent(vp, QMouseEvent(QEvent.MouseMove, QPointF(far), QPointF(vp.mapToGlobal(far)),
                                           Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    QTest.mouseRelease(vp, Qt.LeftButton, Qt.NoModifier, far)
    payload = json.loads(dragged[-1][1].decode()) if dragged else None
    music = m.find("Music")
    filme = m.find(film)
    want = [{"name": "Music", "path": music.path, "is_dir": True, "size": 1_234_000_000},
            {"name": film, "path": filme.path, "is_dir": False, "size": filme.size}]
    check("[drag] pressing and moving a ticked row drags every ticked entry",
          payload == want, str(payload))
    check("[drag] ...as application/x-ftptus-remote-entries",
          B.REMOTE_ENTRIES_MIME == "application/x-ftptus-remote-entries" and dragged
          and dragged[-1][0] == [B.REMOTE_ENTRIES_MIME], str(dragged[-1][0] if dragged else None))
    check("[drag] ...and the drag ticks or opens nothing", names_of(panel.selected_entries()) == ["Music", film]
          and panel.current_path() == ROOT)
    rect, _ = row_rect(panel, "notes.txt")
    QTest.mousePress(vp, Qt.LeftButton, Qt.NoModifier, rect.center())
    far = rect.center() + QPoint(QApplication.startDragDistance() + 6, 0)
    QApplication.sendEvent(vp, QMouseEvent(QEvent.MouseMove, QPointF(far), QPointF(vp.mapToGlobal(far)),
                                           Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    QTest.mouseRelease(vp, Qt.LeftButton, Qt.NoModifier, far)
    payload = json.loads(dragged[-1][1].decode())
    check("[drag] an unticked row drags just itself", [p["name"] for p in payload] == ["notes.txt"],
          str(payload))
    n = len(dragged)
    before = names_of(panel.selected_entries())
    QTest.mouseClick(vp, Qt.LeftButton, Qt.NoModifier, rect.center())
    check("[drag] a plain click neither drags nor ticks", len(dragged) == n
          and names_of(panel.selected_entries()) == before)
    panel.close()
    panel.deleteLater()
    pump(0.05)
def run_hostile_name_checks() -> None:
    """Remote names are chosen by anyone and may look like HTML or hold '&':
    every label, tooltip and chip shows them exactly as written."""
    panel, ctl = fresh()
    img = '<img src="x.png">'           # (a name can't hold "/", so no full URL here)
    odd = "<b>Tom & Jerry"
    folder, inner = f"{ROOT}/{odd}", f"{ROOT}/{odd}/<i>x"
    ctl.fs[ROOT] = list(ctl.fs[ROOT]) + [_e(ROOT, odd, True)]
    ctl.fs[folder] = [_e(folder, f"{img}.mkv", False, 1000), _e(folder, "<i>x", True)]
    ctl.fs[inner] = []
    panel.show()
    start(panel, ctl)
    panel.open_folder(folder)
    pump(0.05)
    m = panel._model
    tip = m.data(m.index(m.row_of(f"{folder}/{img}.mkv"), B.COL_NAME), Qt.ToolTipRole) or ""
    check("[names] a file's tooltip is escaped plain text",
          tip.startswith('<p style="white-space:pre-wrap">') and "&lt;img" in tip
          and "<img" not in tip, tip)
    item = panel.tree.item_for(folder)
    check("[names] the sidebar's tooltip is escaped",
          item is not None and "&lt;b&gt;Tom &amp; Jerry" in item.toolTip(0),
          item.toolTip(0) if item else "no item")
    chip = panel._loc.crumbs._chips[-1]
    check("[names] a breadcrumb shows '&' as is, not as a shortcut",
          chip.property("full") == odd and "&&" in chip.text(), chip.text())
    check("[names] a breadcrumb's tooltip is escaped", "&lt;b&gt;" in chip.toolTip(), chip.toolTip())
    panel.show_error(folder, f"Permission denied: {img}")
    check("[names] the 'Couldn't refresh' banner is plain text",
          panel._banner.text.textFormat() == Qt.PlainText and img in panel._banner.text.text())
    panel.open_folder(inner)
    pump(0.05)
    check("[names] the Up button's tooltip is escaped",
          "&lt;b&gt;Tom &amp; Jerry" in panel._btn_up.toolTip(), panel._btn_up.toolTip())
    labels = [w for w in panel.findChildren(QLabel) if "<" in w.text()]
    check("[names] no label shows a name as rich text",
          all(w.textFormat() == Qt.PlainText for w in labels),
          str([(w.text(), w.textFormat()) for w in labels]))
    panel.close()
    panel.deleteLater()
    pump(0.05)


def run_selection_checks() -> None:
    """Ticks span folders: they stay when you leave and come back with you."""
    panel, ctl = fresh()
    panel.show()
    pump(0.1)
    start(panel, ctl)
    sel: list[list[RemoteEntry]] = []
    panel.selection_changed.connect(lambda entries: sel.append(list(entries)))
    bz = f"{ROOT}/Bramble 1080p [SUB]"
    film = "Parakeets.2025.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv"
    ep = "[SUB] Bramble 02 (1080p).mkv"

    # tick in A (root), open B, tick in B
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier, box_point(panel, film))
    panel.check_entry("notes.txt")
    n_sig = len(sel)
    rect, _ = row_rect(panel, "Bramble 1080p [SUB]")
    QTest.mouseDClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier, rect.center())
    check("[sel] opening another folder keeps the ticks (no signal)",
          panel.current_path() == bz and len(sel) == n_sig
          and names_of(panel.selected_entries()) == ["notes.txt", film],
          f"{names_of(panel.selected_entries())} signals={len(sel) - n_sig}")
    check("[sel] B starts with nothing ticked on screen", ticked_names(panel) == set()
          and panel.table.tick_header().tick_state() == Qt.Unchecked)
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier, box_point(panel, ep))
    want = ["notes.txt", film, ep]     # by folder (root first), then by name
    check("[sel] selected_entries has A's and B's ticks, by folder then name",
          names_of(panel.selected_entries()) == want, str(names_of(panel.selected_entries())))
    check("[sel] selection_changed emitted the full list", sel and names_of(sel[-1]) == want,
          str(names_of(sel[-1])) if sel else "no signal")
    check("[sel] header shows B's tick only", panel.table.tick_header().tick_state() == Qt.PartiallyChecked)

    # back to A: its ticks are shown again
    panel.table.setFocus()
    QTest.keyClick(panel.table, Qt.Key_Left, Qt.AltModifier)
    check("[sel] back in A, its ticks are shown", panel.current_path() == ROOT
          and ticked_names(panel) == {"notes.txt", film}, str(ticked_names(panel)))
    check("[sel] ...and the header says some are ticked",
          panel.table.tick_header().tick_state() == Qt.PartiallyChecked)
    m = panel.table.entry_model()
    _, row = row_rect(panel, film)
    check("[sel] ...the row paints ticked", m.is_ticked_row(row)
          and m.data(m.index(row, B.COL_NAME), Qt.CheckStateRole) == Qt.Checked.value)
    check("[sel] still everything selected", names_of(panel.selected_entries()) == want)

    # a folder holding ticks shows a part-tick ("–") in its box
    _, brow = row_rect(panel, "Bramble 1080p [SUB]")
    bent = m.entry(brow)
    check("[sel] a folder with ticks inside shows a part-tick",
          m.check_state(bent) == Qt.PartiallyChecked
          and m.data(m.index(brow, B.COL_NAME), Qt.CheckStateRole) == Qt.PartiallyChecked.value)
    _, mrow = row_rect(panel, "Music")
    check("[sel] ...other folders don't", m.check_state(m.entry(mrow)) == Qt.Unchecked)
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier,
                     box_point(panel, "Bramble 1080p [SUB]"))
    check("[sel] clicking a part-tick ticks the whole folder (its inner ticks folded in)",
          m.check_state(bent) == Qt.Checked
          and names_of(panel.selected_entries()) == ["Bramble 1080p [SUB]", "notes.txt", film],
          str(names_of(panel.selected_entries())))
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier,
                     box_point(panel, "Bramble 1080p [SUB]"))
    check("[sel] ...unticking it shows the part-tick again", m.check_state(bent) == Qt.PartiallyChecked
          and names_of(panel.selected_entries()) == want)

    # right-click on a ticked row acts on the whole selection
    menu = panel.menu_for_row(row)
    texts = [a.text() for a in menu.actions() if not a.isSeparator()]
    check("[sel] menu on a ticked row covers every folder", texts[0] == "Download 3 items", str(texts))

    # untick in A leaves B's alone
    panel.check_entry("notes.txt", False)
    check("[sel] unticking in A leaves B's", names_of(panel.selected_entries()) == [film, ep]
          and names_of(sel[-1]) == [film, ep])

    # clear_selection clears both, and the tick-all box
    panel.clear_selection()
    check("[sel] clear_selection clears every folder", panel.selected_entries() == [] and sel[-1] == []
          and ticked_names(panel) == set()
          and panel.table.tick_header().tick_state() == Qt.Unchecked)
    check("[sel] ...and the part-ticks", panel.table.entry_model().inner == set())
    panel.open_folder(bz)
    check("[sel] ...including B's", ticked_names(panel) == set() and panel.selected_entries() == [])
    # ticks two levels down mark every folder on the way
    panel.open_folder(f"{bz}/Extras/Creditless")
    panel.check_entry("NCOP1.mkv")
    panel.open_folder(ROOT)
    m = panel.table.entry_model()
    _, brow = row_rect(panel, "Bramble 1080p [SUB]")
    check("[sel] a tick two levels down part-ticks the top folder",
          m.check_state(m.entry(brow)) == Qt.PartiallyChecked)
    panel.clear_selection()
    panel.open_folder(bz)
    n_sig = len(sel)
    panel.clear_selection()
    check("[sel] clearing nothing says nothing", len(sel) == n_sig)

    # a refresh keeps ticks that still exist, drops the ones that vanished
    panel.check_entry(ep)
    panel.check_entry("[SUB] Bramble 05 (1080p).mkv")
    keep = list(ctl.fs[bz])
    ctl.fs[bz] = [e for e in keep if e.name != ep]
    n_sig = len(sel)
    panel.refresh()
    check("[sel] refresh drops a vanished tick, keeps the rest",
          names_of(panel.selected_entries()) == ["[SUB] Bramble 05 (1080p).mkv"]
          and len(sel) == n_sig + 1 and names_of(sel[-1]) == ["[SUB] Bramble 05 (1080p).mkv"],
          f"{names_of(panel.selected_entries())} signals={len(sel) - n_sig}")
    n_sig = len(sel)
    panel.refresh()
    check("[sel] a refresh that changes nothing says nothing", len(sel) == n_sig)
    # ... and a listing of a folder that isn't on screen does the same
    panel.open_folder(ROOT)
    ctl.fs[bz] = [e for e in keep if e.name != "[SUB] Bramble 05 (1080p).mkv"]
    ctl.reply(bz)
    check("[sel] a listing of another folder drops its vanished ticks",
          panel.selected_entries() == [] and sel[-1] == [], str(names_of(panel.selected_entries())))
    ctl.fs[bz] = keep

    # ticks hidden by the filter stay ticked
    panel.check_entry("notes.txt")
    panel.check_entry(film)
    panel.set_filter_text("mkv")
    check("[sel] filter hides a ticked row but keeps it ticked",
          "notes.txt" not in names_of(panel.visible_entries())
          and names_of(panel.selected_entries()) == ["notes.txt", film])
    hdr = panel.table.tick_header()
    QTest.mouseClick(hdr.viewport(), Qt.LeftButton, Qt.NoModifier, hdr.check_rect().center())
    check("[sel] tick-all with a filter ticks only what's shown",
          len(panel.selected_entries()) == 3 and "notes.txt" in names_of(panel.selected_entries()),
          str(names_of(panel.selected_entries())))
    QTest.mouseClick(hdr.viewport(), Qt.LeftButton, Qt.NoModifier, hdr.check_rect().center())
    check("[sel] ...and untick-all leaves the hidden tick", names_of(panel.selected_entries()) == ["notes.txt"])
    panel.set_filter_text("")
    check("[sel] clearing the filter shows it still ticked", "notes.txt" in ticked_names(panel))
    panel.clear_selection()

    # a ticked folder brings everything in it: ticks inside it aren't doubled
    QTest.mouseClick(panel.table.viewport(), Qt.LeftButton, Qt.NoModifier,
                     box_point(panel, "Bramble 1080p [SUB]"))
    panel.open_folder(bz)
    panel.check_entry(ep)
    panel.open_folder(f"{bz}/Extras")
    panel.check_entry("Trailer.mkv")
    check("[sel] items inside a ticked folder aren't downloaded twice",
          names_of(panel.selected_entries()) == ["Bramble 1080p [SUB]"], str(names_of(panel.selected_entries())))
    panel.open_folder(ROOT)
    panel.check_entry("Bramble 1080p [SUB]", False)
    check("[sel] ...and come back when the folder is unticked",
          names_of(panel.selected_entries()) == [ep, "Trailer.mkv"], str(names_of(panel.selected_entries())))
    panel.clear_selection()

    # a folder that has gone takes its ticks with it
    gone = f"{ROOT}/Music"
    panel.open_folder(gone)
    panel.check_entry("Daft Punk - Discovery (2001)")
    panel.open_folder(f"{gone}/Daft Punk - Discovery (2001)")
    panel.check_entry("01 - Track 1.flac")
    panel.open_folder(ROOT)
    panel.check_entry("notes.txt")
    music = ctl.fs.pop(gone)
    panel.open_folder(gone)
    check("[sel] a missing folder forgets the ticks in and under it",
          names_of(panel.selected_entries()) == ["notes.txt"] and names_of(sel[-1]) == ["notes.txt"],
          str(names_of(panel.selected_entries())))
    ctl.fs[gone] = music
    panel.clear_selection()

    # a new start folder starts a new selection; the same one keeps it
    panel.open_folder(ROOT)
    panel.check_entry("notes.txt")
    panel.set_root(ROOT)
    check("[sel] set_root with the same folder keeps the ticks", names_of(panel.selected_entries()) == ["notes.txt"])
    panel.set_connected(False)
    panel.set_connected(True)
    check("[sel] a reconnect keeps the ticks", names_of(panel.selected_entries()) == ["notes.txt"]
          and "notes.txt" in ticked_names(panel))
    panel.set_root(f"{ROOT}/TV Shows")
    check("[sel] a new start folder clears them", panel.selected_entries() == [] and sel[-1] == [])

    # a lost connection leaves a ticked folder unmeasured: reconnecting asks again
    panel.set_root(ROOT)
    panel.open_folder(ROOT)
    ctl.hold_sizes = True
    panel.check_entry("Music")
    panel.open_folder(f"{ROOT}/Films")
    panel.set_connected(False)
    n = len(ctl.size_requests)
    panel.set_connected(True)
    check("[sel] reconnecting re-asks unmeasured ticked folders (any folder)",
          ctl.size_requests[n:] == [[f"{ROOT}/Music"]], str(ctl.size_requests[n:]))
    ctl.hold_sizes = False
    panel.close()
    panel.deleteLater()
    pump(0.05)


STATE_SETUPS = ("loading", "empty", "error", "missing", "offline", "connecting",
                "offline-notice", "nomatch")


def put_in_state(panel, ctl, state: str) -> None:
    """Drive a started panel to one of the state pages."""
    panel.set_connected(True)
    if state in ("offline", "connecting", "offline-notice"):
        panel.open_folder(ROOT)
    if state == "loading":
        ctl.hold = True
        panel.open_folder(f"{ROOT}/Films")
        ctl.hold = False
    elif state == "empty":
        panel.open_folder(f"{ROOT}/Nothing here yet")
    elif state == "error":
        ctl.hold = True
        panel.open_folder(f"{ROOT}/TV Shows")
        ctl.hold = False
        panel.show_error(f"{ROOT}/TV Shows", "Your account on the server isn't allowed to open this folder.")
    elif state == "missing":
        panel.open_folder(f"{ROOT}/Gone")
    elif state == "offline":
        panel.set_connected(False)
    elif state == "connecting":
        panel.show_connecting()
    elif state == "offline-notice":
        panel.set_connected(False)
        panel.show_offline("Couldn't reach the server",
                           "The server didn't answer. It will try again in a moment.")
    elif state == "nomatch":
        panel.open_folder(ROOT)
        panel.set_filter_text("zebra crossing season 4")


def page_problems(panel) -> list[str]:
    """Anything overlapping, clipped or outside the state page / panel."""
    st = panel._state
    page = st.rect()
    parts = {"icon": st._icon, "spinner": st._spinner, "mini": st._mini,
             "title": st.title, "message": st.message, "button": st.button}
    shown = {k: w for k, w in parts.items() if w.isVisibleTo(st)}
    out = []
    for k, w in shown.items():
        if not page.contains(w.geometry()):
            out.append(f"{k} {w.geometry().getRect()} outside {page.getRect()}")
    keys = list(shown)
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            if shown[a].geometry().intersects(shown[b].geometry()):
                out.append(f"{a} overlaps {b}")
    for k in ("title", "message"):
        w = shown.get(k)
        if w is not None and w.height() < w.heightForWidth(w.width()):
            out.append(f"{k} clipped ({w.height()} < {w.heightForWidth(w.width())})")
    btn = shown.get("button")
    if btn is not None:
        need = btn.fontMetrics().horizontalAdvance(btn.text()) + 16
        if btn.width() < need or btn.height() < btn.minimumHeight():
            out.append(f"button squashed {btn.size().toTuple()}")
    top_left = st.mapTo(panel, QPoint(0, 0))
    if not panel.rect().contains(QRect(top_left, st.size())):
        out.append(f"page {QRect(top_left, st.size()).getRect()} outside panel {panel.rect().getRect()}")
    return out


def run_geometry_checks() -> None:
    """State pages fit any panel height: the illustration goes first."""
    for width in (1300, 900):
        for height in (150, 220, 400, 600):
            panel, ctl = fresh((width, height))
            panel.show()
            pump(0.05)
            check(f"[geo] panel can be {width}x{height}", panel.size().toTuple() == (width, height),
                  str(panel.size().toTuple()))
            start(panel, ctl)
            for state in STATE_SETUPS:
                put_in_state(panel, ctl, state)
                pump(0.01)
                want = "missing" if state == "missing" else state
                got = panel.state()
                if want == "missing":
                    got = "missing" if got == "error" and panel._state.button.text() == "Go to downloads" else got
                problems = page_problems(panel)
                mode = panel._state.mode
                art = panel._state._icon.isVisible() or panel._state._spinner.isVisible()
                ok = got == want and not problems
                if height >= 400:
                    ok = ok and mode == "full" and art
                if height <= 150:
                    # the 56 px pictures must go; a busy page may keep its
                    # small spinner if it fits
                    ok = ok and not panel._state._icon.isVisible()
                check(f"[geo] {state} at {width}x{height}", ok,
                      f"state={got} mode={mode} art={art} {problems}")
            panel.close()
            panel.deleteLater()
            pump(0.02)


def run_timing() -> dict[str, float]:
    panel, ctl = fresh()
    panel.show()
    pump(0.1)
    start(panel, ctl)
    big = f"{ROOT}/Everything (4,096 files)"
    listing = Listing(big, ctl.fs[big])
    ctl.hold = True
    panel.open_folder(big)
    t = {}
    t0 = time.perf_counter()
    panel.show_listing(listing)
    t["show_listing (4,096 rows)"] = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    panel.grab()
    t["first paint"] = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    panel.table.sortByColumn(B.COL_SIZE, Qt.DescendingOrder)
    t["sort by size"] = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    panel.table.sortByColumn(B.COL_DATE, Qt.AscendingOrder)
    t["sort by date"] = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    panel.table.sortByColumn(B.COL_NAME, Qt.AscendingOrder)
    t["sort by name"] = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    panel.set_filter_text("e01")
    t["filter keystroke"] = (time.perf_counter() - t0) * 1000
    panel.set_filter_text("")
    panel._filter.setText("batch 00")            # typed: a big folder waits for a pause
    waited = panel._model.filter_text() == "" and panel.visible_entries() != []
    pump(0.25)
    check("typing in a big folder's search filters once typing pauses",
          waited and panel._model.filter_text() == "batch 00"
          and panel.visible_entries()
          and all("batch" in e.name.lower() and "00" in e.name for e in panel.visible_entries()),
          f"{waited} {panel._model.filter_text()!r}")
    panel.set_filter_text("")
    sizes = []
    panel.size_requested.connect(lambda p: sizes.append(len(p)))
    t0 = time.perf_counter()
    panel._toggle_all()
    t["tick all 4,096"] = (time.perf_counter() - t0) * 1000
    check("tick-all on 4,096 asks for the 256 folder sizes in one go", sizes == [256], str(sizes))
    t0 = time.perf_counter()
    panel.show_listing(listing)
    t["refresh same folder"] = (time.perf_counter() - t0) * 1000
    check("refresh keeps ticks", len(panel.selected_entries()) == 4096)
    t0 = time.perf_counter()
    panel.table.verticalScrollBar().setValue(panel.table.verticalScrollBar().maximum() // 2)
    panel.grab()
    t["scroll + paint"] = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    got = panel.selected_entries()
    t["selected_entries (4,096)"] = (time.perf_counter() - t0) * 1000
    check("selected_entries on 4,096 is in name order", [e.name.lower() for e in got[:3]] ==
          sorted(e.name.lower() for e in got)[:3] and len(got) == 4096)
    ctl.hold = False
    t0 = time.perf_counter()
    panel.open_folder(ROOT)
    t["leave with 4,096 ticked"] = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    panel.check_entry("notes.txt")
    t["tick elsewhere (4,096 kept)"] = (time.perf_counter() - t0) * 1000
    check("ticks elsewhere stay: 4,097", len(panel.selected_entries()) == 4097)
    t0 = time.perf_counter()
    panel.open_folder(big)
    t["come back to 4,096 ticked"] = (time.perf_counter() - t0) * 1000
    check("coming back shows all 4,096 ticked", len(panel.table.entry_model().ticked) == 4096
          and panel.table.tick_header().tick_state() == Qt.Checked)
    t0 = time.perf_counter()
    panel.clear_selection()
    t["clear selection (4,097)"] = (time.perf_counter() - t0) * 1000
    panel.close()
    panel.deleteLater()
    pump(0.05)
    return t


# ---- screenshots --------------------------------------------------------------
def shots(theme: str, size: tuple[int, int], suffix: str) -> list[str]:
    set_theme(theme)
    out: list[str] = []
    tag = f"{suffix}-{theme}" if suffix else theme

    def shot(widget, state):
        out.append(str(snap(widget, f"browser-{state}-{tag}", size=size, settle=0.35)))

    def hover(row: int, zone: str) -> None:
        panel.table._hover_row, panel.table._hover_zone = row, zone

    panel, ctl = fresh(size)
    panel.show()
    shot(panel, "offline")
    panel.show_connecting()
    shot(panel, "connecting")
    panel.set_connected(False)
    panel.show_offline("Couldn't reach the server",
                       "The server didn't answer. It will try again in a moment.")
    shot(panel, "offline-notice")
    start(panel, ctl)
    ctl.hold_sizes = True
    bz = f"{ROOT}/Bramble 1080p [SUB]"
    # ticks in two folders; back in the first, its ticks are shown again
    panel.check_entry("Parakeets.2025.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv")
    panel.check_entry("Blue.Coast.2010.1080p.BluRay.DTS.x264.GRP-01.mkv")
    panel.check_entry("Music")                               # measuring…
    panel.set_folder_size(f"{ROOT}/The Wanderers - Afterglow (2025) [WEB V0]", 77_000_000)
    panel.open_folder(bz)
    panel.check_entry("[SUB] Bramble 01 (1080p).mkv")
    panel.check_entry("[SUB] Bramble 02 (1080p).mkv")
    panel.open_folder(ROOT)
    hover(1, "row")                                          # pointer on a folder row
    shot(panel, "populated")
    _, row = row_rect(panel, "The Wanderers - Afterglow (2025) [WEB V0]")
    hover(row, "box")                                        # pointer on a folder's tick box
    shot(panel, "hover-box")
    hover(-1, "")
    panel.clear_selection()
    # tree two levels deep
    panel.open_folder(bz)
    panel.tree.item_for(f"{bz}/Extras").setExpanded(True)
    panel.tree.item_for(f"{ROOT}/TV Shows").setExpanded(True)
    panel.tree.item_for(f"{ROOT}/TV Shows/Lantern Street (2022)").setExpanded(True)
    shot(panel, "tree")
    # loading
    ctl.hold = True
    panel.open_folder(f"{ROOT}/Films")
    shot(panel, "loading")
    ctl.hold = False
    ctl.reply(f"{ROOT}/Films")
    panel.open_folder(f"{ROOT}/Nothing here yet")
    shot(panel, "empty")
    ctl.hold = True
    panel.open_folder(f"{ROOT}/TV Shows/Copper Kettle (2022)")
    ctl.hold = False
    panel.show_error(f"{ROOT}/TV Shows/Copper Kettle (2022)",
                     "Your account on the server isn't allowed to open this folder.")
    shot(panel, "error")
    panel.open_folder(f"{ROOT}/Gone")
    shot(panel, "missing")
    # filter
    panel.open_folder(ROOT)
    panel.set_filter_text("mkv")
    panel.check_entry("Blue.Coast.2010.1080p.BluRay.DTS.x264.GRP-01.mkv")
    shot(panel, "filter")
    panel.set_filter_text("zebra")
    shot(panel, "nomatch")
    panel.set_filter_text("")
    panel.clear_selection()
    # refresh failed banner
    ctl.fail_next = "The connection to the server dropped. It will try again by itself."
    panel.refresh()
    shot(panel, "banner")
    panel._banner.hide()
    # the connection dropped: the last folder stays in view, greyed
    panel.show_offline("Couldn't reach the server",
                       "The server didn't answer. It will try again in a moment.")
    shot(panel, "offline-later")
    panel.set_connected(True)
    # the folders above, listed while idle; then above the start folder
    add_upper_folders(ctl)
    panel.open_folder(ROOT)
    for _ in range(3):
        panel._list_above()
    shot(panel, "tree-root")
    home_parent = ROOT.rsplit("/", 1)[0]
    panel.open_folder(home_parent)
    shot(panel, "above")
    panel.set_show_hidden(True)
    shot(panel, "hidden")
    panel.set_show_hidden(False)
    panel.open_folder(ROOT)
    # files dragged over a folder row: "Upload to …"
    _, row = row_rect(panel, "Music")
    rect = panel.table.visualRect(panel.table.entry_model().index(row, B.COL_NAME))
    drag_events(panel.table.viewport(), rect.center(), local_files("/home/user/Videos/Clip.mkv"),
                drop=False)
    shot(panel, "drop")
    panel._hide_hint()
    panel.table._set_drop_row(-2)
    # the tree's keyboard ring and the list's
    panel.tree.setFocus(Qt.TabFocusReason)
    panel.tree.setCurrentItem(panel.tree.item_for(f"{ROOT}/Films"))
    shot(panel, "tree-focus")
    # deep path (breadcrumbs fold up)
    panel.open_folder(f"{ROOT}/TV Shows/Lantern Street (2022)/Season 2")
    panel.table.setFocus()
    QTest.keyClick(panel.table, Qt.Key_Down)
    QTest.keyClick(panel.table, Qt.Key_Down)
    shot(panel, "deep")
    # editing the location
    panel.edit_location()
    shot(panel, "edit")
    panel._loc.cancel_editing()
    # 4,096 rows
    panel.open_folder(f"{ROOT}/Everything (4,096 files)")
    panel.table.sortByColumn(B.COL_SIZE, Qt.DescendingOrder)
    panel.check_entry(panel.visible_entries()[300].name)
    panel.table.verticalScrollBar().setValue(300 * panel.table.row_height() - 120)
    shot(panel, "big")
    panel.table.sortByColumn(B.COL_NAME, Qt.AscendingOrder)
    # right-click menu (rendered, not executed)
    panel.open_folder(ROOT)
    _, row = row_rect(panel, "Music")
    menu = panel.menu_for_row(row)
    menu.adjustSize()
    path = OUT / f"browser-menu-{tag}.png"
    menu.grab().save(str(path))
    out.append(str(path))
    # ...two ticked: Delete 2 items…, Rename… off; the tree's; the empty part's
    panel.check_entry("Music")
    panel.check_entry("notes.txt")
    for name, menu in (("ticked", panel.menu_for_row(row)),
                       ("tree", panel.menu_for_tree_item(panel.tree.item_for(f"{ROOT}/Films"))),
                       ("empty", panel.menu_for_folder())):
        menu.adjustSize()
        path = OUT / f"browser-menu-{name}-{tag}.png"
        menu.grab().save(str(path))
        out.append(str(path))
    panel.clear_selection()
    panel.close()
    panel.deleteLater()
    pump(0.05)
    return out


SHORT_SHOTS = {150: ("offline", "connecting", "offline-notice", "missing", "nomatch", "empty"),
               220: ("offline", "offline-notice", "missing", "empty")}


def short_shots(theme: str, width: int, suffix: str) -> list[str]:
    """State pages in short panels: browser-short<h>-<state>-<tag>.png"""
    set_theme(theme)
    out: list[str] = []
    tag = f"{suffix}-{theme}" if suffix else theme
    for height, states in SHORT_SHOTS.items():
        panel, ctl = fresh((width, height))
        panel.show()
        start(panel, ctl)
        for state in states:
            put_in_state(panel, ctl, state)
            out.append(str(snap(panel, f"browser-short{height}-{state}-{tag}",
                                size=(width, height), settle=0.3)))
        panel.close()
        panel.deleteLater()
        pump(0.05)
    return out


if __name__ == "__main__":
    quick = "--quick" in sys.argv
    run_checks()
    run_change_checks()
    run_column_checks()
    run_name_room_checks()
    run_path_row_checks()
    run_tree_checks()
    run_tree_width_checks()
    run_interaction_checks()
    run_drag_drop_checks()
    run_hostile_name_checks()
    run_selection_checks()
    run_geometry_checks()
    timing = run_timing()
    if not quick:
        for theme in ("dark", "light"):
            made = (shots(theme, (1300, 600), "") + shots(theme, (900, 600), "narrow")
                    + short_shots(theme, 1300, "") + short_shots(theme, 900, "narrow"))
            for p in made:
                print(p)
    print("\nTiming (ms):")
    for k, v in timing.items():
        print(f"  {k:<28} {v:7.1f}")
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
