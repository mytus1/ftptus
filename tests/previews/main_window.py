"""The whole two-pane window, offscreen, with sample data in every part.

Screenshots: "This computer" beside the server over the transfers (downloads
and uploads), light and dark, at 900×640, 1000×640, 1100×760, 1280×720,
1440×900 and 2560×1440, connected, idle and failed; tall, small and low
windows; the notice over the panes; the empty Transfers list kept small; the "already on the server"
question (one clash, several, a folder); drag and drop both ways; the
☰ › Appearance switch.

Checks, through the window's real signals and controls (button clicks,
drops, menu actions, the connection's own signals) rather than calls of
its slots:
  * the layout: two labelled panes side by side, nothing clipped from
    900 px up, one primary action (the pane ticked last);
  * server names readable: the server list's Name column measured at every
    size, and at 1440 px every sample name shown whole (no "…"), measured in
    Noto Sans 10's text widths (another font is scaled to it); the server
    pane gets most of the width, the folder tree steps aside when narrow;
  * the window's shape: side by side, one above the other, one at a time with
    tabs, or all three beside each other; nothing clipped in any of them, and
    the splitters come back as they were;
  * a notice never moves anything; an empty Transfers list stays small,
    then is as tall as what's in it; a moved splitter is kept; the window fits
    half of a 1920 px screen; Tab goes header → This computer → server →
    Transfers;
  * downloads go into the folder open in "This computer", never overwrite
    what's there ('Name (2).ext'), refuse unsafe names, and a drop of server
    items on "This computer" downloads them there (a hostile drop is refused);
  * uploads go into the server folder open (or the one dropped on); a name
    already there asks Replace / Keep both / Skip ("Do the same for the
    other N"); a folder that can't be listed queues nothing;
  * reconnecting keeps the folder and Back; another server resets the
    browser and forgets the password; news from a replaced connection is
    dropped but a direct call never is;
  * ☰ › Appearance switches live, and is remembered;
  * the problem banner escapes what it quotes and is said once; quitting
    commits removals behind Undo, stops transfers, then saves.
"""
import json
import logging
import os
import sys

from _harness import (DOWNLOADS, HOME, ROOT, SANDBOX, MappedLocalBackend, fake_jobs, make_computer,
                      fake_listing, fake_settings, fake_upload_jobs, install_fakes, make_app,
                      pump, set_theme, snap, text_scale)

app = make_app("dark")
install_fakes()
from PySide6.QtCore import QMimeData, QObject, QPoint, QPointF, Qt, QTimer, QUrl  # noqa: E402
from PySide6.QtGui import QColor, QDragEnterEvent, QDragMoveEvent, QDropEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from ftptus import localfs  # noqa: E402
from ftptus.jobs import Job, Phase  # noqa: E402
from ftptus.sftp import Listing, RemoteEntry  # noqa: E402
from ftptus.ui import main_window as MW  # noqa: E402
from ftptus.ui import keys, theme  # noqa: E402
from ftptus.ui.browser import REMOTE_ENTRIES_MIME  # noqa: E402
from ftptus.ui.conflict_dialog import ConflictDialog  # noqa: E402
from ftptus.ui.main_window import MainWindow, free_local_name, parse_remote_entries  # noqa: E402

MainWindow._autoconnect = lambda self: None          # never touch the network
problems: list[str] = []
SERVER = "/srv/files"
COMPUTER = SANDBOX / "computer"
make_computer(COMPUTER)                               # the made-up computer, once


def part(name: str) -> bool:
    """Run this part?  All of them (sizes, shapes, work), or those named: --part shapes
    (each takes a while; they can run at the same time)."""
    named = [b for a, b in zip(sys.argv, sys.argv[1:]) if a == "--part"]
    return name in named or not named


def check(what: str, ok: bool, detail: str = "") -> None:
    print(("  ok   " if ok else "  FAIL ") + what + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        problems.append(what)


def server_listing(path: str = SERVER, extra=()) -> Listing:
    names = [("holiday.mkv", False, 1_100_000_000), ("Harbour Lights (2024)", True, 0),
             ("notes.txt", False, 900), *extra]
    return Listing(path=path, entries=[RemoteEntry(n, f"{path}/{n}", d, s, 0.0)
                                       for n, d, s in names])


def connect(w: MainWindow, root: str = ROOT, *listings: Listing) -> None:
    """Connected, the way the connection says it: through its own signal."""
    b = w.backend
    b.list_dir = lambda *_a: None          # no network: only cached folders open
    b.recursive_size = lambda *_a: None
    for listing in (fake_listing(root), *listings):
        b._remember(listing)
    b._root_path, b._ready = root, True
    b.connected.emit("Connected via key")


def close(w: MainWindow) -> None:
    w.backend._ready = False
    w.confirm_quit = False
    w.close()
    pump(0.1)
    w.deleteLater()
    pump(0.1)


SIZES = {900: 640, 1000: 640, 1100: 760, 1280: 720, 1440: 900, 2560: 1440}
# The server list's Name column at least this wide, with the sample listing
# (measured, not guessed: today's 1440 px window showed names in fragments).
# Measured with Noto Sans 10; with a wider font, Size and Modified are wider
# too and Name gives up that much (readability_checks).
NAME_AT_LEAST = {900: 300, 1000: 340, 1100: 420, 1280: 380, 1440: 500, 2560: 900}


def build(state: str, width: int) -> MainWindow:
    s = fake_settings()
    w = MainWindow(s, local_backend=MappedLocalBackend(COMPUTER))
    w.manager._timer.stop()
    w.resize(width, SIZES[width])
    if state == "connected":
        connect(w)
        for name in ("Parakeets.2025.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv",
                     "Blue.Coast.2010.1080p.BluRay.DTS.x264.GRP-01.mkv"):
            if not w.browser.check_entry(name):
                problems.append(f"could not tick {name}")
        w.manager.jobs.clear()       # the previous sample window saved its queue
        fake_jobs(w.manager)
        fake_upload_jobs(w.manager)
    elif state == "failed":
        w.backend.connect_failed.emit("other", "Network is unreachable")   # the real path
    return w


# ---- screenshots and layout checks -------------------------------------------------
def layout_checks(w: MainWindow, tag: str) -> None:
    lp, br = w.local_pane, w.browser
    left = lp.mapTo(w, QPoint(0, 0)).x()
    right = br.mapTo(w, QPoint(0, 0)).x()
    check(f"[{tag}] This computer on the left, the server on the right", left < right)
    check(f"[{tag}] both panes are labelled", "This computer" in lp.places_button.accessibleName()
          and lp.places_button.isVisible() and br.pane_title.isVisible()
          and br.pane_title.accessibleName() == "Server"
          and "sftp.example.com" in w.header.switcher.accessibleName())
    tops = (lp.table.mapTo(w, QPoint(0, 0)).y(), br.table.mapTo(w, QPoint(0, 0)).y())
    check(f"[{tag}] the two lists start at the same height", abs(tops[0] - tops[1]) <= 1, str(tops))
    for name, widget in (("Upload", lp.action_bar.upload_button),
                         ("Download", w.download_bar.download_button),
                         ("summary", lp.action_bar.summary), ("server summary", w.download_bar.summary)):
        g = widget.geometry()
        top_left = widget.mapTo(w, QPoint(0, 0))
        inside = widget.isVisible() and top_left.x() >= 6 and top_left.x() + g.width() <= w.width() - 6
        check(f"[{tag}] {name} is whole and inside the window", inside,
              f"x={top_left.x()} w={g.width()} window={w.width()}")
    s_left = lp.action_bar.summary.mapTo(lp, QPoint(0, 0)).x()
    check(f"[{tag}] the local summary doesn't touch the pane's edge", s_left >= 6, str(s_left))
    check(f"[{tag}] no sideways scrolling in either list",
          not br.table.horizontalScrollBar().isVisible()
          and not lp.table.horizontalScrollBar().isVisible())
    heights = {br.table.row_height(), lp.table.sizeHintForRow(0) if lp.table.model().rowCount() else
               br.table.row_height(), w.downloads.view.row_height()}
    check(f"[{tag}] the three lists share one row height", len(heights) == 1, str(heights))
    for pane, loc in (("This computer", lp._loc), ("server", br._loc)):
        last = loc.crumbs._chips[-1] if loc.crumbs._chips else None
        check(f"[{tag}] {pane}: the current folder's breadcrumb is whole",
              last is not None and last.isVisible()
              and last.text().replace("&&", "&") == last.property("full"),
              last.text() if last is not None else "no crumbs")


def shown_whole(table, name: str, scale: float = 1.0, given_up: int = 0) -> bool:
    """Is `name` drawn without "…" in the server list (as its delegate draws
    it)?  With another font (`scale`, text_scale), whether the layout would
    hold it in Noto Sans 10: with the room Name `given_up` to the wider Size
    and Modified columns, and the text as wide as Noto Sans draws it.  The
    layout is checked, not how wide the font is."""
    model = table.entry_model()
    row = next(r for r in range(model.rowCount()) if model.entry(r).name == name)
    cell = table.visualRect(model.index(row, 0))
    from ftptus.ui.browser import S as GAP, _indicator_size, _name_geometry
    _, _, text_x = _name_geometry(cell, _indicator_size(table.style()))
    room = max(0, cell.right() - text_x - GAP)
    room = int((room + given_up) * scale)
    return table.fontMetrics().elidedText(name, Qt.ElideMiddle, room) == name


def readability_checks(w: MainWindow, tag: str, width: int) -> None:
    """Server names: the Name column measured, and which names fit whole.
    The figures are Noto Sans 10's; another font is measured against them
    (text_scale), so the checks are about the room the layout gives."""
    br = w.browser
    h = br.table.header()
    name_w = h.sectionSize(0)
    scale = text_scale(br.table.fontMetrics())
    # Size and Modified are fitted to their text: a wider font widens them,
    # and Name gives up that much.
    given_up = round((h.sectionSize(1) + h.sectionSize(2)) * (1 - 1 / scale))
    least = NAME_AT_LEAST[width] - given_up
    check(f"[{tag}] server Name column ≥ {least} px", name_w >= least,
          f"{name_w} px; columns {[h.sectionSize(c) for c in range(4)]}, tree shown "
          f"{br.tree_shown()}, text scale {scale:.3f}")
    names = [e.name for e in fake_listing(ROOT).entries]
    whole = [n for n in names if shown_whole(br.table, n, scale, given_up)]
    if width >= 1440:
        check(f"[{tag}] every sample name is shown whole (no “…”), the longest included",
              whole == names, f"cut: {[n for n in names if n not in whole]}")
    elif width >= 1100:
        check(f"[{tag}] the reviewer's example name is whole",
              "Blue.Coast.2010.1080p.BluRay.DTS.x264.GRP-01.mkv" in whole,
              f"cut: {[n for n in names if n not in whole]}")
    check(f"[{tag}] the server pane gets at least 60% of the width",
          w.panes.sizes()[1] >= 0.6 * sum(w.panes.sizes()), str(w.panes.sizes()))
    if width <= 1100:
        check(f"[{tag}] narrow: the folder tree has stepped aside for the names (choice kept)",
              not br.tree_shown() and br.tree_squeezed() and br.tree_wanted())
    else:
        check(f"[{tag}] the folder tree is shown", br.tree_shown())


shots = []
for theme_name in ("dark", "light") if part("sizes") else ():
    set_theme(theme_name)
    for width in SIZES:
        w = build("connected", width)
        shots.append(snap(w, f"main-connected-{width}-{theme_name}", settle=1.0))
        layout_checks(w, f"{theme_name} {width}")
        readability_checks(w, f"{theme_name} {width}", width)
        check(f"[{theme_name} {width}] server ticks: Download is the primary action",
              w.download_bar.download_button.is_primary()
              and not w.local_pane.action_bar.upload_button.is_primary())
        if width == 1440:
            check("the download destination stays visible next to the action",
                  w.download_bar.target.isVisible()
                  and w.download_bar.target.fullText() == f"To {w.local_pane.current_folder()}"
                  and w.download_bar.target.geometry().right() < w.download_bar.download_button.x())
            w.local_pane.tick("holiday.mkv")
            w.local_pane.tick("notes.txt")
            pump(0.2)
            check(f"[{theme_name}] local ticks last: Upload is primary, Download isn't",
                  w.local_pane.action_bar.upload_button.is_primary()
                  and not w.download_bar.download_button.is_primary())
            ic = w.local_pane.action_bar.upload_button
            check(f"[{theme_name}] the primary button's icon is drawn in its text colour",
                  ic.icon_colour() == theme.colors(ic.palette()).accent_text)
            shots.append(snap(w, f"main-both-ticked-{theme_name}", settle=0.5))
            w.browser.check_entry("notes.txt")
            check("another server tick makes Download primary again",
                  w.download_bar.download_button.is_primary()
                  and not w.local_pane.action_bar.upload_button.is_primary())
            # the transfers list, scrolled to the uploads
            w.downloads.view.scrollToBottom()
            shots.append(snap(w, f"main-transfers-uploads-{theme_name}", settle=0.4))
        if w.manager._procs:
            problems.append("a transfer was started")
        close(w)
    for state in ("idle", "failed"):
        for width in (900, 1440, 2560):
            w = build(state, width)
            shots.append(snap(w, f"main-{state}-{width}-{theme_name}", settle=0.8))
            page_title = w.browser._state.title.text()
            tag = f"[{theme_name} {width}] {state}"
            if state == "failed":
                check(f"{tag}: the words are in the banner only",
                      w.banner.isVisible() and page_title == MW.NOT_CONNECTED_PAGE
                      and not w.browser._state.message.text()
                      and w.header.pill.text() == "Couldn't connect", page_title)
            else:
                check(f"{tag}: Connect is offered once, in the server pane",
                      w.browser.state() == "offline" and w.browser._state.button.isVisible(),
                      w.browser.state())
            check(f"{tag}: the header offers no second Connect", not w.header.action.isVisible())
            check(f"{tag}: This computer works without a connection",
                  w.local_pane.state() == "list"
                  and not w.local_pane.action_bar.upload_button.isEnabled())
            close(w)
    w = build("connected", 1100)
    w.resize(960, 1040)                   # half of a 1920 px screen, as KDE tiles it
    pump(0.2)
    check(f"[{theme_name}] the window fits half of a 1920 px screen",
          w.width() == 960 and w.minimumWidth() <= 900, f"{w.width()} (min {w.minimumWidth()})")
    close(w)


# ---- the window's shape ------------------------------------------------------------
def inside(w: MainWindow, widget) -> bool:
    """Is all of `widget` on screen, not cut off by the window or a parent?"""
    if not widget.isVisible():
        return False
    # (a notice's shadow makes its region larger than it is)
    return widget.visibleRegion().boundingRect().contains(widget.rect())


def shape_checks(theme_name: str) -> None:
    w = build("connected", 1280)
    w.show()
    pump(0.4)
    before = (w.panes.sizes(), w.split.sizes())
    lp, br, dl = w.local_pane, w.browser, w.downloads
    bars = (lp.action_bar.upload_button, w.download_bar.download_button)
    for (width, height), want in (((480, 1000), "stacked"), ((MW.MIN_WIDTH, 900), "stacked"),
                                  ((640, 480), "single"),
                                  ((MW.MIN_WIDTH, MW.MIN_HEIGHT), "single"),
                                  ((1400, 420), "low"), ((900, 420), "wide"),
                                  ((960, 1040), "wide")):
        w.resize(width, height)
        pump(0.25)
        tag = f"[{theme_name} {width}×{height}]"
        check(f"{tag} the window takes that size, {want}",
              (w.width(), w.height()) == (width, height) and w.arrangement == want,
              f"{w.width()}×{w.height()} {w.arrangement}")
        check(f"{tag} the menu is always there", inside(w, w.header.menu_button))
        at = [p.mapTo(w, QPoint(0, 0)) for p in (lp, br, dl)]
        if want == "single":
            for key, part, button in (("local", lp, bars[0]), ("server", br, bars[1]),
                                      ("transfers", dl, None)):
                QTest.mouseClick(w.tabs.buttons[key], Qt.LeftButton)
                pump(0.1)
                shown = [p for p in (lp, br, dl) if p.isVisible()]
                check(f"{tag} the {key} tab shows it alone, whole", shown == [part]
                      and inside(w, part) and (button is None or inside(w, button)))
            QTest.mouseClick(w.tabs.buttons["server"], Qt.LeftButton)
            pump(0.1)
            check(f"{tag} at least four files are in view",
                  br.table.viewport().height() >= 4 * br.table.row_height(),
                  f"{br.table.viewport().height()}")
        else:
            check(f"{tag} all three parts and their buttons are whole", not w.tabs.isVisible()
                  and all(inside(w, p) for p in (lp, br, dl, *bars)))
        if want == "stacked":
            check(f"{tag} one above the other", at[0].y() < at[1].y() < at[2].y()
                  and at[0].x() == at[1].x() == at[2].x(), str(at))
        elif want == "low":
            check(f"{tag} beside each other", at[0].x() < at[1].x() < at[2].x(), str(at))
        check(f"{tag} no sideways scrolling", not any(
            v.horizontalScrollBar().isVisible() for v in (lp.table, br.table, dl.view)))
        shots.append(snap(w, f"main-shape-{width}x{height}-{theme_name}", settle=0.2))
        w._show_problem("Couldn't connect", "Check the port in Connection settings, or ask "
                        "whoever runs the server which one it uses.", "Connection settings")
        pump(0.15)
        check(f"{tag} a connection problem can be read and acted on, whole",
              all(inside(w, x) and x.width() >= x.minimumSizeHint().width()
                  for x in (w.banner, w.banner_retry, w.banner_second, w.banner.text))
              and w.banner.text.height() >= w.banner.text.heightForWidth(w.banner.text.width()),
              f"{w.banner.geometry()} {w.banner_second.geometry()}")
        shots.append(snap(w, f"main-shape-banner-{width}x{height}-{theme_name}", settle=0.1))
        w._hide_problem()
        connect(w)
        pump(0.1)
    w.resize(1280, SIZES[1280])
    pump(0.25)
    check(f"[{theme_name}] back to its size: the splitters are as they were",
          (w.panes.sizes(), w.split.sizes()) == before,
          f"{before} -> {(w.panes.sizes(), w.split.sizes())}")
    check(f"[{theme_name}] scroll bars are slim",
          br.table.verticalScrollBar().sizeHint().width() <= theme.SCROLL_BAR)
    # Only Transfers shown: a notice and a connection problem still show, and
    # "Show on the server" goes there.
    w.resize(640, 480)
    pump(0.1)
    QTest.mouseClick(w.tabs.buttons["transfers"], Qt.LeftButton)
    w._flash("Already in Transfers: notes.txt.")
    pump(0.1)
    check(f"[{theme_name}] Transfers alone: a notice shows over it", inside(w, w.notice))
    w._show_problem("Connection lost", "Try again")
    pump(0.1)
    check(f"[{theme_name}] …and so does a connection problem", inside(w, w.banner))
    shots.append(snap(w, f"main-shape-problem-{theme_name}", settle=0.2))
    w._hide_problem()
    connect(w)
    w._show_on_server(f"{ROOT}/notes.txt")
    pump(0.1)
    check(f"[{theme_name}] …Show on the server brings the server into view",
          w.tabs.current() == "server" and br.isVisible() and not dl.isVisible())
    w._flash("Already in Transfers: notes.txt.")
    pump(0.1)
    check(f"[{theme_name}] …and a notice is over the pane again", inside(w, w.notice)
          and w.notice.parentWidget() is w._top)
    w.resize(1280, SIZES[1280])
    pump(0.25)
    # Quitting from another shape saves the usual arrangement's splitters.
    w.panes.moveSplitter(500, 1)
    pump(0.1)
    panes = w._encoded(w.panes)
    w.resize(480, 1000)
    pump(0.1)
    saved = {}
    w.settings.save = lambda: saved.update(vars(w.settings))
    close(w)
    check(f"[{theme_name}] closed while narrow: the wide split is what's remembered",
          saved.get("pane_split") == panes and saved.get("pane_split_moved") is True)
    # Opened narrow (as it was closed), then made wide: that split comes back.
    s = fake_settings()
    s.pane_split, s.pane_split_moved = saved["pane_split"], True
    w = MainWindow(s, local_backend=MappedLocalBackend(COMPUTER))
    w.manager._timer.stop()
    w.resize(480, 1000)
    w.show()
    pump(0.3)
    narrow = w.arrangement, w.panes.sizes()
    w.resize(1280, SIZES[1280])
    pump(0.25)
    check(f"[{theme_name}] opened narrow, then wide: the split is as it was left",
          narrow[0] == "stacked" and abs(narrow[1][0] - narrow[1][1]) <= 2
          and abs(w.panes.sizes()[0] - 500) <= 2, f"{narrow} -> {w.panes.sizes()}")
    close(w)


for theme_name in ("dark", "light") if part("shapes") else ():
    set_theme(theme_name)
    shape_checks(theme_name)


# ---- the "already on the server" question -----------------------------------------
def dialog_shots() -> None:
    for theme_name in ("dark", "light"):
        set_theme(theme_name)
        for tag, args in (("one", ("holiday.mkv", SERVER, False, "holiday (2).mkv")),
                          ("several", ("holiday.mkv", SERVER, False, "holiday (2).mkv")),
                          ("folder", ("Harbour Lights (2024)", SERVER, True,
                                      "Harbour Lights (2024) (2)")),
                          ("kinds", ("notes.txt", SERVER, False, "notes (2).txt"))):
            kw = {"others": 3 if tag == "several" else 0, "can_replace": tag != "kinds"}
            d = ConflictDialog(*args, **kw)
            shots.append(snap(d, f"conflict-{tag}-{theme_name}", settle=0.4))
            if tag == "one":
                check(f"[{theme_name}] conflict: the sentence names the item and the folder",
                      d.sentence() == f"“holiday.mkv” is already in {SERVER} on the server."
                      and d.heading.textFormat() == Qt.PlainText
                      and d.same_for_rest.isHidden() and d.keep_button.isDefault())
            if tag == "several":
                check(f"[{theme_name}] conflict: 'Do the same for the other 3'",
                      not d.same_for_rest.isHidden()
                      and d.same_for_rest.text() == "Do the same for the other 3")
            if tag == "folder":
                check(f"[{theme_name}] conflict: Replace for a folder says it uploads into it",
                      "uploads into that folder" in d.explanation.text())
            if tag == "kinds":
                check(f"[{theme_name}] conflict: a file can't replace a folder",
                      d.replace_button.isHidden())
            QTest.keyClick(d, Qt.Key_Escape)
            check(f"[{theme_name}] conflict {tag}: Esc is Skip", d.choice() == "skip")
            d.deleteLater()
            pump(0.05)
    hostile = ConflictDialog('<img src="file:///x">‮' + "x" * 300 + ".mkv", "/srv/<b>", False,
                             "y.mkv")
    check("conflict: hostile names are plain text, shortened, overrides replaced",
          hostile.heading.textFormat() == Qt.PlainText and "‮" not in hostile.heading.text()
          and len(hostile.heading.text()) < 200)
    hostile.deleteLater()


class Answer:
    """Answers the next ConflictDialogs the way a person would: clicks."""

    def __init__(self, *choices, rest: bool = False) -> None:
        self.choices = list(choices)
        self.rest = rest
        self.seen: list[str] = []
        self.facts: list[str] = []
        self.timer = QTimer()
        self.timer.setInterval(30)
        self.timer.timeout.connect(self._poll)
        self.timer.start()

    def _poll(self) -> None:
        d = QApplication.activeModalWidget()
        if not isinstance(d, ConflictDialog) or not d.isVisible():
            return
        self.seen.append(d.sentence())
        self.facts.append(d.facts_text())
        choice = self.choices.pop(0) if self.choices else "skip"
        if self.rest and not d.same_for_rest.isHidden():
            d.same_for_rest.setChecked(True)
        button = {"replace": d.replace_button, "keep": d.keep_button,
                  "skip": d.skip_button}[choice]
        QTest.mouseClick(button, Qt.LeftButton)

    def stop(self) -> None:
        self.timer.stop()


def sandbox_window(dest) -> MainWindow:
    """A window whose "This computer" lists a real sandbox folder (so
    downloads and uploads use real paths there)."""
    class Sandboxed(localfs.LocalBackend):
        def places(self, recent):                       # never the real drives
            return []

    s = fake_settings()
    s.local_folder = str(dest)
    s.notifications = False
    w = MainWindow(s, local_backend=Sandboxed())
    w.manager._timer.stop()             # nothing ever starts
    w.manager.jobs.clear()
    w.resize(1440, 900)
    return w


def wait(pred, seconds: float = 3.0) -> bool:
    import time
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        pump(0.03)
        if pred():
            return True
    return bool(pred())


def upload_checks() -> None:
    print("uploads:")
    local = SANDBOX / "up"
    (local / "Harbour Lights (2024)").mkdir(parents=True, exist_ok=True)
    (local / "Harbour Lights (2024)" / "e01.mkv").write_bytes(b"x" * 10)
    for name in ("holiday.mkv", "notes.txt", "fresh.mkv"):
        (local / name).write_bytes(name.encode())
    w = sandbox_window(local)
    w.show()
    connect(w, SERVER, server_listing())
    check("connected: the server folder is the upload target",
          w.browser.current_path() == SERVER and w.local_pane._target == SERVER)
    wait(lambda: w.local_pane.state() == "list")
    lp = w.local_pane

    def uploads():
        return {j.remote_path: j for j in w.manager.jobs if j.is_upload}

    # a free name: queued at once, no question
    lp.tick("fresh.mkv")
    QTest.mouseClick(lp.action_bar.upload_button, Qt.LeftButton)
    up = uploads()
    check("Upload: a free name goes up at once into the folder open",
          f"{SERVER}/fresh.mkv" in up and up[f"{SERVER}/fresh.mkv"].local_source == str(local / "fresh.mkv")
          and not up[f"{SERVER}/fresh.mkv"].overwrite)
    check("…and the ticks are cleared once queued", lp.ticked_paths() == [])

    # one clash: Keep both
    lp.tick("holiday.mkv")
    ans = Answer("keep")
    QTest.mouseClick(lp.action_bar.upload_button, Qt.LeftButton)
    ans.stop()
    up = uploads()
    check("a name already there asks first", len(ans.seen) == 1
          and ans.seen[0] == f"“holiday.mkv” is already in {SERVER} on the server.", str(ans.seen))
    check("Keep both: it goes up as 'holiday (2).mkv'", f"{SERVER}/holiday (2).mkv" in up
          and f"{SERVER}/holiday.mkv" not in up)
    check("…the question gave both copies' facts (the server's entry, the local file)",
          len(ans.facts) == 1 and "On the server" in ans.facts[0]
          and "On this computer" in ans.facts[0], str(ans.facts))

    # Replace
    lp.tick("notes.txt")
    ans = Answer("replace")
    w.upload_shortcut.activated.emit()          # Ctrl+U
    ans.stop()
    job = uploads().get(f"{SERVER}/notes.txt")
    check("Ctrl+U uploads too; Replace queues it to replace", job is not None and job.overwrite)

    # several clashes, "Do the same for the other N", a folder among them
    w.manager.jobs.clear()
    for name in ("holiday.mkv", "notes.txt", "Harbour Lights (2024)"):
        lp.tick(name)
    ans = Answer("skip", rest=True)
    QTest.mouseClick(lp.action_bar.upload_button, Qt.LeftButton)
    ans.stop()
    check("Skip with 'Do the same for the other 2': asked once, nothing queued",
          len(ans.seen) == 1 and not uploads(), f"{ans.seen} {list(uploads())}")
    for name in ("holiday.mkv", "Harbour Lights (2024)"):
        lp.tick(name)
    ans = Answer("replace", "replace")
    QTest.mouseClick(lp.action_bar.upload_button, Qt.LeftButton)
    ans.stop()
    up = uploads()
    folder_job = up.get(f"{SERVER}/Harbour Lights (2024)")
    check("a folder: Replace uploads into it", folder_job is not None and folder_job.is_dir
          and folder_job.overwrite and len(ans.seen) == 2, f"{list(up)} {ans.seen}")

    # dropped from the file manager onto the server list
    w.manager.jobs.clear()
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(local / "fresh.mkv"))])
    vp = w.browser.table.viewport()
    pos = QPointF(vp.width() / 2, vp.height() - 6)
    for ev in (QDragEnterEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier),
               QDragMoveEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)):
        QApplication.sendEvent(vp, ev)
    shots.append(snap(w, "main-drop-upload", settle=0.2))
    QApplication.sendEvent(vp, QDropEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier))
    check("a file dropped on the server list goes up into the folder shown",
          f"{SERVER}/fresh.mkv" in uploads(), str(list(uploads())))

    # dropped on a folder that hasn't been listed: asks the server first
    w.manager.jobs.clear()
    asked = []
    w.backend.list_dir = lambda path, refresh=False: asked.append(path)
    w.browser.upload_dropped.emit([str(local / "holiday.mkv")], "/srv/other")
    check("a folder not listed yet is looked at first; nothing queued meanwhile",
          asked == ["/srv/other"] and not uploads(), str(asked))
    ans = Answer("keep")
    w.backend.listing_ready.emit(server_listing("/srv/other"))
    pump(0.1)
    ans.stop()
    check("…then the question, and Keep both", f"/srv/other/holiday (2).mkv" in uploads()
          and len(ans.seen) == 1, str(list(uploads())))
    w.manager.jobs.clear()
    w.browser.upload_dropped.emit([str(local / "fresh.mkv")], "/srv/locked")
    w.backend.listing_failed.emit("/srv/locked", "Permission denied")
    pump(0.05)
    check("a folder that can't be looked at: nothing queued, said plainly",
          not uploads() and "Couldn't look in /srv/locked on the server" in w.notice.text.text(),
          w.notice.text.text())

    # unsafe or missing local items
    w.browser.upload_dropped.emit([str(local / "bad\nname.mkv"), str(local / "gone.mkv")], SERVER)
    check("unsafe and missing items are refused, plainly", not uploads()
          and w.notice.text.textFormat() == Qt.PlainText and "Skipped" in w.notice.text.text(),
          w.notice.text.text())

    # a finished upload refreshes the folder it went to
    refreshed = []
    w.browser.refresh = lambda: refreshed.append(w.browser.current_path())
    w.browser.upload_dropped.emit([str(local / "fresh.mkv")], SERVER)
    job = uploads()[f"{SERVER}/fresh.mkv"]
    w.manager.job_finished.emit(job.id, True, "")
    check("an upload done: the server folder is no longer taken from the cache",
          w.backend.cached(SERVER) is None)
    wait(lambda: refreshed, 2)
    check("…and the folder on screen is refreshed", refreshed == [SERVER], str(refreshed))
    check("nothing was ever started", not w.manager._procs)
    close(w)


def download_checks() -> None:
    print("downloads:")
    dest = SANDBOX / "downloads-check"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "Movie.mkv").write_bytes(b"someone else's file")
    (dest / "Show.S01").mkdir(exist_ok=True)
    w = sandbox_window(dest)
    w.show()
    connect(w, ROOT)
    wait(lambda: w.local_pane.state() in ("list", "empty"))
    check("downloads go into the folder open in This computer",
          w.download_bar.picker.destination() == str(dest))
    w._sizes[f"{ROOT}/Show.S01"] = 1234

    def entry(name, is_dir=False, folder=ROOT):
        return RemoteEntry(name, f"{folder}/{name}", is_dir, 0 if is_dir else 1000, 0.0)

    def local(job):
        return job.local_name or os.path.basename(job.remote_path)

    w.browser.download_requested.emit([entry("Movie.mkv"), entry("Show.S01", True), entry("New.mkv")])
    by_name = {j.name: j for j in w.manager.jobs}
    check("an existing file is never overwritten", local(by_name["Movie.mkv"]) == "Movie (2).mkv")
    check("an existing folder is never merged into", local(by_name["Show.S01"]) == "Show.S01 (2)")
    check("a free name is used as it is", local(by_name["New.mkv"]) == "New.mkv"
          and by_name["New.mkv"].destination == str(dest))
    check("the existing file is untouched", (dest / "Movie.mkv").read_bytes() == b"someone else's file")
    check("…and the notice says why they get new names",
          w.notice.isVisible() and w.notice.text.text() == "2 items are already in downloads-check, "
          "so they get new names like “Movie (2).mkv”.", w.notice.text.text())
    w.browser.download_requested.emit([entry("Movie.mkv", folder=f"{ROOT}/other")])
    check("one renamed download: named in full in the notice",
          w.notice.text.text() == "“Movie.mkv” is already in downloads-check, so it will be saved "
          "as “Movie (3).mkv”.", w.notice.text.text())
    w.browser.download_requested.emit([entry("Same.mkv", folder=f"{ROOT}/a"),
                                       entry("Same.mkv", folder=f"{ROOT}/b")])
    same = [local(j) for j in w.manager.jobs if j.name == "Same.mkv"]
    check(f"two items with one name get two names: {same}", same == ["Same.mkv", "Same (2).mkv"])
    check("…and the notice says it's another download's name",
          w.notice.text.text() == "Another download is already called “Same.mkv”, so this one "
          "will be saved as “Same (2).mkv”.", w.notice.text.text())
    check("…in plain text", w.notice.text.textFormat() == Qt.PlainText)
    prior = by_name["New.mkv"]
    prior.host, prior.phase = "other.example.com", Phase.PAUSED
    w.browser.download_requested.emit([entry("New.mkv")])
    check("a different server's paused download keeps its name and stays paused",
          prior.phase is Phase.PAUSED and local(w.manager.jobs[-1]) == "New (2).mkv")
    n = len(w.manager.jobs)
    w.browser.download_requested.emit([entry("bad\nname.mkv"), entry("..")])
    check("unsafe names are refused", len(w.manager.jobs) == n)
    check("…with a plain notice", "Skipped 2 items" in w.notice.text.text()
          and w.notice.text.textFormat() == Qt.PlainText, w.notice.text.text())

    # the Download button and Ctrl+D, after ticking on the server
    w.manager.jobs.clear()
    w.browser.check_entry("notes.txt")
    QTest.mouseClick(w.download_bar.download_button, Qt.LeftButton)
    check("Download: the ticked file goes into the local folder",
          [(j.name, j.destination) for j in w.manager.jobs] == [("notes.txt", str(dest))])
    check("…and the server ticks are cleared", w.browser.selected_entries() == [])
    tip = w.download_bar.download_button.toolTip()
    w.browser.check_entry("Music")
    w.download_shortcut.activated.emit()
    check("Ctrl+D downloads what is ticked", any(j.name == "Music" for j in w.manager.jobs))
    w.browser.check_entry("notes.txt")
    check("Download's tooltip names the real folder and the key",
          str(dest) in w.download_bar.download_button.toolTip()
          and keys.shown("Ctrl+D") in w.download_bar.download_button.toolTip(), tip)
    w.browser.clear_selection()

    # server items dragged onto This computer
    w.manager.jobs.clear()
    entries = [e for e in fake_listing(ROOT).entries if e.name in ("Music", "notes.txt")]
    payload = w.browser.drag_payload(entries)
    mime = QMimeData()
    mime.setData(REMOTE_ENTRIES_MIME, payload)
    pos = QPoint(w.local_pane.width() // 2, w.local_pane.height() // 2)
    for ev in (QDragEnterEvent(QPointF(pos), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier),
               QDragMoveEvent(QPointF(pos), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)):
        QApplication.sendEvent(w.local_pane, ev)
    shots.append(snap(w, "main-drop-download", settle=0.2))
    QApplication.sendEvent(w.local_pane, QDropEvent(QPointF(pos), Qt.CopyAction, mime,
                                                    Qt.LeftButton, Qt.NoModifier))
    check("server items dropped on This computer download into its folder",
          sorted((j.name, j.destination) for j in w.manager.jobs)
          == [("Music", str(dest)), ("notes.txt", str(dest))],
          str([(j.name, j.destination) for j in w.manager.jobs]))
    n = len(w.manager.jobs)
    for bad in (b"not json", json.dumps({"a": 1}).encode(), b"x" * (MW.DROP_MAX_BYTES + 1),
                json.dumps([{"name": "..", "path": "/srv/..", "is_dir": False, "size": 1},
                            {"name": "x", "path": "relative/x", "is_dir": False, "size": 1},
                            {"name": "y", "path": "/srv/z", "is_dir": False, "size": 1},
                            {"name": "a\nb", "path": "/srv/a\nb", "is_dir": False}]).encode()):
        w.local_pane.download_dropped.emit(bad)
    check("hostile drops queue nothing and say so", len(w.manager.jobs) == n
          and "can't be downloaded" in w.notice.text.text())
    got = parse_remote_entries(json.dumps([{"name": "ok.mkv", "path": "/srv/ok.mkv",
                                            "is_dir": False, "size": 5}]).encode())
    check("a good drop parses", [(e.name, e.path, e.size) for e in got] == [("ok.mkv", "/srv/ok.mkv", 5)])
    check("nothing was ever started", not w.manager._procs)
    close(w)


def connection_checks() -> None:
    print("connection:")
    w = MainWindow(fake_settings(), local_backend=MappedLocalBackend(COMPUTER))
    w.manager._timer.stop()
    w.resize(1440, 900)
    w.show()
    music = f"{ROOT}/Music"
    connect(w, ROOT, fake_listing(music))
    w.browser.open_folder(music)
    w.browser.check_entry("notes.txt")
    check("opened a folder below the start folder", w.browser.current_path() == music)
    # the connection drops and comes back (the auto-reconnect, or Reconnect)
    w._auto_reconnects = 5                           # no timer: we bring it back ourselves
    w.backend._ready = False
    w.backend.connection_lost.emit("connection reset")
    check("connection lost: the banner says it once", w.banner.isVisible()
          and w.browser._state.title.text() == MW.NOT_CONNECTED_PAGE)
    w.backend._remember(fake_listing(music))
    w.backend._ready = True
    w.backend.connected.emit("Connected via key")
    check("reconnecting keeps the folder", w.browser.current_path() == music,
          w.browser.current_path())
    check("…and Back still leads to the start folder", w.browser._back[-1:] == [ROOT],
          str(w.browser._back))
    check("…and the ticks", [e.name for e in w.browser.selected_entries()] == ["notes.txt"])

    # a direct call is never mistaken for news from an old connection
    w._on_size_ready(f"{ROOT}/direct", 5)
    check("a direct call of a slot is never dropped", w._sizes.get(f"{ROOT}/direct") == 5)

    # another server: everything of the old one goes, the password first
    class FakeWizard(QObject):
        Accepted = 1

        def __init__(self, settings, parent=None, first_run=False):
            super().__init__()

        def exec(self):
            return 1

        def apply_to(self, settings):
            settings.host, settings.protocol, settings.port = "other.example.com", "ftp", 21

    began = []
    real_wizard = MW.SetupWizard
    MW.SetupWizard = FakeWizard
    w._begin_connect = lambda *a, **k: began.append(True)
    w.manager.set_password("hunter2-sample")
    old = w.backend
    try:
        w.act_connection.trigger()                    # ☰ › Connection settings…
    finally:
        MW.SetupWizard = real_wizard
    check("another server: the browser is reset", w.browser.current_path() == ""
          and w.browser.selected_entries() == [] and w.browser.tree.topLevelItemCount() == 0)
    check("…the password is forgotten before reconnecting", w.manager._password is None
          and w._password is None and began == [True])
    check("…a new connection for the new protocol", w.backend is not old)
    check("…and the header names the new server",
          "other.example.com" in w.header.switcher.accessibleName(),
          w.header.switcher.accessibleName())
    shown_before = w.browser.current_path()
    old.listing_ready.emit(fake_listing(ROOT))       # late news from the old connection
    pump(0.05)
    check("late news from the replaced connection is dropped",
          w.browser.current_path() == shown_before and w.browser.tree.item_for(ROOT) is None)
    w.backend._remember(fake_listing("/"))
    w.backend._root_path, w.backend._ready = "/", True
    w._news.start()                                  # _begin_connect is stood in for above
    w.backend.connected.emit("Signed in with a password")
    check("the new connection's news is taken", w.browser.current_path() == "/")
    check("the header names FTP plainly", w.header.protocol.text() == "FTP, not encrypted")
    close(w)


def appearance_checks() -> None:
    print("appearance:")
    set_theme("dark")
    w = MainWindow(fake_settings(), local_backend=MappedLocalBackend(COMPUTER))
    w.manager._timer.stop()
    w.resize(1440, 900)
    connect(w)
    saved = []
    w.settings.save = lambda: saved.append(w.settings.theme)
    w.appearance_actions["light"].trigger()
    pump(0.3)
    check("☰ › Appearance › Light: the app is light at once", theme.current_mode() == "light"
          and not theme.colors(app.palette()).is_dark)
    check("…remembered", w.settings.theme == "light" and saved[-1:] == ["light"])
    check("…the menu shows it", w.appearance_actions["light"].isChecked()
          and not w.appearance_actions["system"].isChecked())
    shots.append(snap(w, "main-appearance-light", settle=0.6))
    w.appearance_actions["dark"].trigger()
    pump(0.3)
    check("…Dark", theme.current_mode() == "dark" and theme.colors(app.palette()).is_dark)
    shots.append(snap(w, "main-appearance-dark", settle=0.6))
    w.appearance_actions["system"].trigger()
    pump(0.2)
    check("…Follow the desktop", theme.current_mode() == "system" and w.settings.theme == "system")
    names = [a.text() for a in w.appearance_menu.actions()]
    check("the three choices, in the Settings dialog's words",
          names == ["Follow the desktop", "Light", "Dark"], str(names))
    close(w)
    set_theme("dark")


def logic_checks() -> None:
    print("checks:")
    none = lambda _p: False          # noqa: E731 - nothing exists on disk
    check("a.mkv → a (2).mkv", free_local_name("/d", "a.mkv", False, {"a.mkv"}, none) == "a (2).mkv")
    check("folders keep their dots: Show.S01 (2)",
          free_local_name("/d", "Show.S01", True, {"Show.S01"}, none) == "Show.S01 (2)")
    long = "x" * 251 + ".mkv"
    got = free_local_name("/d", long, False, {long}, none)
    check("a long name is shortened to fit", len(got.encode()) <= 255 and got.endswith(" (2).mkv"))

    w = MainWindow(fake_settings(), local_backend=MappedLocalBackend(COMPUTER))
    w.manager._timer.stop()
    # -- the problem banner escapes what it quotes
    w.backend.connect_failed.emit("other", '<img src="file:///nonexistent/x.png"> & co')
    w._fail_ui('<img src="file:///nonexistent/x.png"> & co', "Try <b>this</b>")
    banner = w.banner.text.text()
    check("banner: bold headline, every value escaped", w.banner.text.textFormat() == Qt.RichText
          and "<b>&lt;img" in banner and "Try &lt;b&gt;this&lt;/b&gt;" in banner
          and "&amp; co" in banner)
    check("browser offline page: plain text", w.browser._state.title.textFormat() == Qt.PlainText)

    # -- a folder too big to list in full says so, quietly
    connect(w)
    big = fake_listing(ROOT)
    big.truncated = True
    w.backend.listing_ready.emit(big)
    check("truncated listing notice", f"showing the first {len(big.entries)} items"
          in w.notice.text.text() and not w.notice.isHidden(), w.notice.text.text())

    # -- measured folder sizes never go stale
    w._sizes.update({f"{ROOT}/Music": 1, f"{ROOT}/Music/Live": 2, f"{ROOT}/Films": 3})
    w.browser.listing_requested.emit(f"{ROOT}/Music", True)
    check("refreshing a folder forgets its sizes", f"{ROOT}/Music" not in w._sizes
          and f"{ROOT}/Music/Live" not in w._sizes and f"{ROOT}/Films" in w._sizes, str(w._sizes))
    w.backend.size_ready.emit(f"{ROOT}/Films", 99)
    check("a measured size arrives through the connection's signal", w._sizes[f"{ROOT}/Films"] == 99)

    # -- the title follows a busy transfer (a throttle, not a debounce)
    w._title_timer.stop()
    w.manager.job_changed.emit("x")
    left = w._title_timer.remainingTime()
    pump(0.1)
    w.manager.job_changed.emit("x")
    check("job events don't keep pushing the title back", w._title_timer.remainingTime() < left)

    # -- sizes and dates stay readable on every row fill, in both lists and themes
    from ftptus.ui.browser import muted_on, row_fill
    worst = 99.0
    for theme_name in ("dark", "light"):
        set_theme(theme_name)
        c = theme.colors(app.palette())
        for ticked in (False, True):
            for hovered in (False, True):
                for dropping in (False, True):
                    fill = row_fill(c, ticked, hovered, dropping)
                    worst = min(worst, theme.contrast(muted_on(c, fill), fill or c.surface))
    set_theme("dark")
    check("sizes and dates read at 4.5:1 on every row fill (ticked rows too)", worst >= 4.5,
          f"{worst:.2f}")

    # -- KWallet named only on KDE; macOS's is the Keychain
    if sys.platform == "darwin":
        check("the password store is the Keychain on macOS",
              MW.password_store_name() == "the Keychain")
    else:
        os.environ["XDG_CURRENT_DESKTOP"] = "GNOME"
        os.environ.pop("KDE_FULL_SESSION", None)
        check("the password store isn't called KWallet outside KDE",
              MW.password_store_name() == "the password store")
        os.environ["XDG_CURRENT_DESKTOP"] = "KDE"
        check("…and is on KDE", MW.password_store_name() == "KWallet")

    # -- quitting: removals behind Undo, transfers, the connection, then the save
    order = []
    real = (w.downloads.commit_pending_removals, w.manager.shutdown, w.backend.shutdown)
    w.downloads.commit_pending_removals = lambda: (order.append("removals"), real[0]())
    w.manager.shutdown = lambda: (order.append("manager"), real[1]())
    w.backend.shutdown = lambda: (order.append("backend"), real[2]())

    def failing_save():
        order.append("save")
        raise OSError("disk full")
    w.settings.save = failing_save
    logging.getLogger("ftptus.ui.main_window").disabled = True   # expected error
    closed = []
    w.closing.connect(lambda: closed.append(True))
    w.backend._ready = False
    w.confirm_quit = False
    w.close()
    pump(0.1)
    logging.getLogger("ftptus.ui.main_window").disabled = False
    check("quit order", order == ["removals", "manager", "backend", "save"], str(order))
    check("the window still closes when saving fails", closed == [True] and not w.isVisible())
    w.deleteLater()
    pump(0.1)


def persistence_checks() -> None:
    print("remembered:")
    s = fake_settings()
    s.local_folder = f"{HOME}/Videos"
    s.show_hidden = True
    s.local_show_hidden = True
    w = MainWindow(s, local_backend=MappedLocalBackend(COMPUTER))
    w.manager._timer.stop()
    w.resize(1440, 900)
    w.show()
    pump(0.3)
    check("This computer opens the folder it had", w.local_pane.current_folder() == f"{HOME}/Videos")
    check("hidden files as they were", w.browser.show_hidden() and w.local_pane.show_hidden())
    w.panes.setSizes([500, 900])
    pump(0.1)
    saved = {}
    w.settings.save = lambda: saved.update(vars(w.settings))
    w.local_pane.set_folder(DOWNLOADS)
    pump(0.3)
    close(w)
    check("on quit: the folder, the split, the columns and the tree width are kept",
          saved.get("local_folder") == DOWNLOADS and saved.get("pane_split")
          and saved.get("local_columns") and saved.get("browser_split") is not None
          and saved.get("show_hidden") is True)


def positions(w: MainWindow) -> dict:
    """Where the things a person aims at are, in window coordinates."""
    out = {}
    for name, widget in (("Download", w.download_bar.download_button),
                         ("Upload", w.local_pane.action_bar.upload_button),
                         ("server list", w.browser.table), ("local list", w.local_pane.table),
                         ("transfers", w.downloads)):
        out[name] = (widget.mapTo(w, QPoint(0, 0)).toTuple(), widget.size().toTuple())
    return out


def notice_checks() -> None:
    print("notices:")
    for theme_name in ("dark", "light"):
        set_theme(theme_name)
        w = build("connected", 1440)
        w.show()
        pump(0.6)
        before = positions(w)
        acted = []
        w._flash("“Movie.mkv” is already in Downloads, so it will be saved as “Movie (2).mkv”.",
                 action=("Show", lambda: acted.append(True)))
        pump(0.3)
        after = positions(w)
        t = w.notice
        moved = [k for k in before if before[k] != after[k]]
        check(f"[{theme_name}] a notice moves nothing on screen", not moved, f"moved: {moved}")
        check(f"[{theme_name}] …it floats: in no layout", t.isVisible() and t.parent() is w._top
              and w._top.layout().indexOf(t) == -1)
        bar_top = min(b.mapTo(w._top, QPoint(0, 0)).y()
                      for b in (w.local_pane.action_bar, w.download_bar))
        g = t.geometry()
        check(f"[{theme_name}] …over the bottom of the panes, never over Upload or Download",
              w.panes.geometry().contains(g) and g.bottom() < bar_top, f"{g} bars at {bar_top}")
        check(f"[{theme_name}] …on one line when it fits", g.height() <= 50, str(g))
        shots.append(snap(w, f"main-notice-{theme_name}", settle=0.3))
        img = t.grab().toImage()
        fill = img.pixelColor(3, img.height() // 2)
        ratio = theme.contrast(t.text.palette().color(t.text.foregroundRole()), fill)
        check(f"[{theme_name}] …readable (text on its own background ≥ 4.5:1)", ratio >= 4.5,
              f"{ratio:.2f} on {fill.name()}")
        check(f"[{theme_name}] …with its action", t.action.isVisible() and t.action.text() == "Show")
        QTest.mouseClick(t.action, Qt.LeftButton)
        check(f"[{theme_name}] the action acts and the notice goes", acted == [True]
              and not t.isVisible())
        w._flash("Already in Transfers: notes.txt.")
        pump(0.1)
        check(f"[{theme_name}] no action: no link", t.isVisible() and not t.action.isVisible())
        # (a coarse timer: Qt may let it run up to 5% late)
        check(f"[{theme_name}] it goes by itself after a while", 4000 < t.remaining_ms() <= 6300,
              str(t.remaining_ms()))
        t._timer.timeout.emit()
        check(f"[{theme_name}] …and then it's gone, still nothing moved",
              not t.isVisible() and positions(w) == before)
        close(w)
    set_theme("dark")


def transfers_split_checks() -> None:
    print("transfers height:")
    folder = SANDBOX / "split-check"
    folder.mkdir(parents=True, exist_ok=True)
    w = sandbox_window(folder)
    w.manager.jobs_reset.emit()
    w.show()
    pump(0.6)
    small = w.split.sizes()[1]
    check("an empty Transfers list is kept about two rows tall", small <= 130,
          f"{w.split.sizes()}")
    check("…so the panes get the room", w.split.sizes()[0] >= 0.8 * sum(w.split.sizes()))
    shots.append(snap(w, "main-transfers-empty", settle=0.3))
    w.resize(1440, 1000)
    pump(0.2)
    check("…and stays small in a taller window", w.split.sizes()[1] == small, str(w.split.sizes()))
    fake_jobs(w.manager)
    pump(0.2)
    total = sum(w.split.sizes())
    view = w.downloads.view
    rows = view.model().rowCount()
    room = view.viewport().height() / view.row_height()
    check("transfers come: the list is as tall as its rows, up to its share",
          abs(w.split.sizes()[1] - total * MW.TRANSFERS_SHARE) <= 2
          or rows <= room <= max(rows, MW.TRANSFERS_ROWS) + 2.5,
          f"{w.split.sizes()}: {rows} rows, room for {room:.1f}")
    for job in w.manager.jobs[2:]:
        w.manager.jobs.remove(job)
    w.manager.jobs_reset.emit()
    pump(0.1)
    check("…cleared to two: nothing moves under the pointer",
          abs(sum(w.split.sizes()) - total) <= 1 and w.split.sizes()[1] > small)
    w.manager.jobs.clear()
    w.manager.jobs_reset.emit()
    pump(0.1)
    check("empty again: small again", w.split.sizes()[1] == small, str(w.split.sizes()))
    # The person drags the divide: from then on it's theirs.
    w.split.moveSplitter(int(total * 0.5), 1)
    pump(0.1)
    theirs = w.split.sizes()
    fake_jobs(w.manager)
    pump(0.1)
    check("a moved splitter is respected when transfers come", w.split.sizes() == theirs
          and theirs[1] > small, f"{theirs} -> {w.split.sizes()}")
    w.panes.moveSplitter(500, 1)
    pump(0.1)
    panes = w.panes.sizes()
    saved = {}
    w.settings.save = lambda: saved.update(vars(w.settings))
    close(w)
    check("…and remembered", saved.get("splitter_moved") is True
          and saved.get("pane_split_moved") is True and bool(saved.get("splitter_state")))
    s = fake_settings()
    for key in ("splitter_moved", "pane_split_moved", "splitter_state", "pane_split"):
        setattr(s, key, saved[key])
    w2 = MainWindow(s, local_backend=MappedLocalBackend(COMPUTER))
    w2.manager._timer.stop()
    w2.manager.jobs.clear()
    w2.manager.jobs_reset.emit()
    w2.resize(1440, 1000)        # as the first window was (offscreen windows keep no geometry)
    w2.show()
    pump(0.5)
    check("next time: the splitters come back as the person left them",
          w2.split.sizes() == theirs and w2.panes.sizes() == panes,
          f"{w2.split.sizes()} vs {theirs}; {w2.panes.sizes()} vs {panes}")
    close(w2)
    # An older version's saved split (never moved by the person) is not kept.
    s = fake_settings()
    s.pane_split, s.pane_split_moved = saved["pane_split"], False
    w3 = MainWindow(s, local_backend=MappedLocalBackend(COMPUTER))
    w3.manager._timer.stop()
    w3.resize(1440, 900)
    w3.show()
    pump(0.5)
    check("a split saved but never chosen: the server pane gets its share again",
          w3.panes.sizes()[1] >= 0.6 * sum(w3.panes.sizes()), str(w3.panes.sizes()))
    close(w3)


def banner_checks() -> None:
    print("connection problems:")
    w = MainWindow(fake_settings(), local_backend=MappedLocalBackend(COMPUTER))
    w.manager._timer.stop()
    w.resize(1440, 900)
    w.show()
    pump(0.3)
    opened = []

    class FakeWizard(QObject):
        Accepted = 1

        def __init__(self, settings, parent=None, first_run=False):
            super().__init__()
            opened.append(first_run)

        def exec(self):
            return 0

    real_wizard, MW.SetupWizard = MW.SetupWizard, FakeWizard
    settings_opened = []
    w._edit_settings = lambda *a, **k: settings_opened.append(True)
    w._banner_second_action = w._edit_settings
    try:
        for message in ("[Errno -2] Name or service not known", "Connection refused",
                        "The port in Settings isn't valid: 'x'", "Couldn't open the start folder "
                        "/srv/gone: No such file", "530 Login incorrect."):
            opened.clear()
            w.backend.connect_failed.emit("other", message)
            check(f"banner for {message[:28]!r}: 'Connection settings'",
                  w.banner.isVisible() and w.banner_second.text() == MW.CONNECTION_SETTINGS,
                  w.banner_second.text())
            QTest.mouseClick(w.banner_second, Qt.LeftButton)
            check("…which opens the connection details in one step", opened == [False], str(opened))
        settings_opened.clear()
        w.backend.connect_failed.emit("other", "421 Too many connections from this IP")
        check("a busy server: the second button stays 'Settings'",
              w.banner_second.text() == "Settings", w.banner_second.text())
        QTest.mouseClick(w.banner_second, Qt.LeftButton)
        check("…and opens Settings", settings_opened == [True])
    finally:
        MW.SetupWizard = real_wizard
    check("is_details_problem: a certificate or a computer offline isn't; an unknown address is",
          not MW.is_details_problem("other", "ssl: certificate verify failed")
          and not MW.is_details_problem("auth", "Permission denied")
          and not MW.is_details_problem("other", "Network is unreachable")
          and MW.is_details_problem("other", "Could not resolve host: sftp.example.com"))

    # The key → password fallback says "the key wasn't accepted" only when one was offered.
    asked = []
    w._ask_password = lambda reason="", error="": asked.append(reason)
    w._cancelled_sign_in = lambda: None
    for offered in (True, False):
        asked.clear()
        if offered:
            w.backend.offered_keys = True
        elif hasattr(w.backend, "offered_keys"):
            w.backend.offered_keys = False
        w._lookup_token, w._lookup_purpose = 7, "fallback"
        w._on_password_found(7, None)
        want = MW.KEY_REJECTED if offered else ""
        check(f"password asked for after key sign-in, a key {'was' if offered else 'was not'} "
              "offered: " + ("says the key wasn't accepted" if offered else "no reason given"),
              asked == [want], str(asked))
    w.backend._ready = False
    w.confirm_quit = False
    w.close()
    w.deleteLater()
    pump(0.1)


def show_on_server_checks() -> None:
    print("show on the server:")
    w = MainWindow(fake_settings(), local_backend=MappedLocalBackend(COMPUTER))
    w.manager._timer.stop()
    w.manager.jobs.clear()
    w.resize(1440, 900)
    w.show()
    connect(w, SERVER, server_listing())
    shown = []
    w.browser.show_on_server = shown.append
    up = Job(name="fresh.mkv", remote_path=f"{SERVER}/fresh.mkv", is_dir=False, destination=SERVER,
             direction="upload", local_source=str(SANDBOX / "fresh.mkv"), local_name="fresh.mkv")
    up.set_server(w.settings)
    up.phase = Phase.DONE
    w.manager.jobs.append(up)
    w.downloads.show_on_server_requested.emit(up.id)
    check("Transfers › Show on the server (an upload): where it went", shown == [f"{SERVER}/fresh.mkv"],
          str(shown))
    shown.clear()
    other = fake_settings()
    other.host = "other.example.com"
    dl = Job(name="old.mkv", remote_path="/srv/old.mkv", is_dir=False, destination=str(SANDBOX))
    dl.set_server(other)
    dl.phase = Phase.PAUSED
    w.manager.jobs.append(dl)
    w.manager.jobs_reset.emit()
    w.downloads.show_on_server_requested.emit(dl.id)
    check("…a transfer from another server: says where it is, shows nothing",
          shown == [] and w.notice.isVisible()
          and w.notice.text.text() == "That's on other.example.com. Connect to it to see it.",
          w.notice.text.text())
    w.downloads.show_on_server_requested.emit("no-such-job")
    check("…an unknown transfer: nothing happens", shown == [])

    # Desktop notifications name a transfer as the list does.
    told = []
    real_notify, MW.notify.notify = MW.notify.notify, lambda title, body, **kw: told.append(
        (title, body))
    w.settings.notifications = True
    try:
        renamed = Job(name="Movie.mkv", remote_path=f"{SERVER}/Movie.mkv", is_dir=False,
                      destination=str(SANDBOX), local_name="Movie (2).mkv")
        renamed.set_server(w.settings)
        renamed.phase = Phase.DONE
        failed = Job(name="fresh.mkv", remote_path=f"{SERVER}/fresh.mkv", is_dir=False,
                     destination=SERVER, direction="upload", local_source=str(SANDBOX / "f"),
                     local_name="fresh.mkv")
        failed.set_server(w.settings)
        failed.phase, failed.error = Phase.FAILED, "Login failed: Permission denied"
        w.manager.jobs.extend([renamed, failed])
        w.manager.job_finished.emit(renamed.id, True, "")
        w.manager.job_finished.emit(failed.id, False, "")
    finally:
        MW.notify.notify = real_notify
    check("notifications: a renamed download by the name it was saved under",
          told and told[0][0] == "Download finished" and told[0][1].startswith("Movie (2).mkv\n"),
          str(told[:1]))
    check("notifications: 'Couldn't upload' for an upload that failed",
          len(told) == 2 and told[1][0] == "Couldn't upload" and told[1][1].startswith("fresh.mkv\n"),
          str(told[1:]))
    w.manager.jobs.clear()
    close(w)


def tab_order_checks() -> None:
    print("keyboard:")
    w = build("connected", 1440)
    w.show()
    w.activateWindow()
    pump(0.6)
    regions = (("header", w.header), ("This computer", w.local_pane), ("server", w._right),
               ("Transfers", w._bottom))

    def region(widget) -> int:
        return next((i for i, (_n, r) in enumerate(regions) if widget is r or r.isAncestorOf(widget)),
                    -1)

    start = w.header.switcher
    start.setFocus(Qt.TabFocusReason)
    pump(0.05)
    seen, order = [], []
    for _ in range(60):
        cur = QApplication.focusWidget()
        seen.append(cur)
        order.append(region(cur))
        QTest.keyClick(cur, Qt.Key_Tab)
        pump(0.03)
        if QApplication.focusWidget() is start:
            break
    check("Tab goes header → This computer → server → Transfers, never back",
          order == sorted(order) and set(order) >= {0, 1, 2, 3},
          str([(regions[i][0] if i >= 0 else "?", type(x).__name__) for i, x in zip(order, seen)]))
    lp = w.local_pane
    check("…the local path bar is a stop, as the server's",
          lp._loc.edit in seen and w.browser._loc.edit in seen)
    check("…the server pane's Show / Hide folders too", w.browser._btn_tree in seen)
    close(w)


def servers_checks() -> None:
    """Saved servers: the menu, switching (the old server's password and
    files never carry over), forgetting, and the Edit servers dialog."""
    print("servers:")
    from ftptus.ui.servers_dialog import ServersDialog
    settings = fake_settings()
    settings.sync_current_server()             # what loading an older settings file does
    w = MainWindow(settings, local_backend=MappedLocalBackend(COMPUTER))
    w.manager._timer.stop()
    w.resize(1440, 900)
    w.show()
    connects, cleared = [], []
    w._begin_connect = lambda *a, **k: connects.append(w.settings.host)
    w._keyring.clear = lambda host, user, port: cleared.append((host, user, port))
    first = settings.current_server
    check("the server in use is saved", len(settings.servers) == 1 and bool(first))
    check("the server name under the title opens the Servers menu",
          w.header.switcher.isEnabled() and w.header._switchable
          and w.header.switcher.focusPolicy() & Qt.TabFocus)
    QTest.keyClick(w.header.switcher, Qt.Key_Space)
    check("Space opens the server switcher", w.servers_menu.isVisible())
    w.servers_menu.hide()
    w._rebuild_servers_menu()
    texts = [a.text() for a in w.servers_menu.actions() if not a.isSeparator()]
    check("menu: the saved server (ticked), Add a server…, Edit servers…",
          texts == ["user on sftp.example.com", "Add a server…", "Edit servers…"]
          and w.servers_menu.actions()[0].isChecked(), str(texts))
    # another server, chosen from the menu
    first_attempt = w._attempt
    w._save_password_once_connected = True
    w.manager.set_password("secret-for-the-first")
    resets = []
    real_reset = w.browser.reset
    w.browser.reset = lambda: (resets.append(True), real_reset())
    second = settings.add_server({"protocol": "ftps", "host": "ftp.example.com", "port": 21,
                                  "user": "anna", "auth_mode": "key", "remote_root": "/pub"},
                                 name="Backups <b>&</b>")
    w._rebuild_servers_menu()
    next(a for a in w.servers_menu.actions() if a.data() == second).trigger()
    w._scan.finished.emit(first_attempt, False, "", "Cancelled")
    w._cert_fetch.finished.emit(first_attempt, False, None, "Cancelled")
    check("a switch discards old identity checks and the remember choice",
          w._attempt != first_attempt and w.banner.isHidden()
          and not w._save_password_once_connected)
    check("switching uses the chosen server", (settings.current_server, settings.host,
          settings.protocol, settings.user) == (second, "ftp.example.com", "ftps", "anna"))
    check("…forgets the old server's password and files, then connects",
          w.manager._password is None and resets == [True] and connects == ["ftp.example.com"],
          f"{w.manager._password!r} {resets} {connects}")
    check("…and the header names it by its own name, as plain text",
          w.header.subtitle.fullText() == "Backups <b>&</b>" and w.header.protocol.text() == "FTPS"
          and w.header.subtitle.textFormat() == Qt.PlainText, w.header.subtitle.text())
    w._rebuild_servers_menu()
    check("menu items keep a '&' in a name", any(a.text() == "Backups <b>&&</b>"
                                                  for a in w.servers_menu.actions()))
    w.backend._ready = True                          # connected to it
    w._switch_server(second)
    check("picking the server in use again doesn't reconnect it", connects == ["ftp.example.com"])
    w.backend._ready = False                         # not connected: picking it connects
    w._switch_server(second)
    check("…unless it isn't connected: then it connects",
          connects == ["ftp.example.com", "ftp.example.com"], str(connects))
    # transfers waiting for a server are counted before it is forgotten
    job = Job(name="a.mkv", remote_path="/pub/a.mkv", is_dir=False, destination=str(DOWNLOADS))
    job.set_server(settings)
    w.manager.jobs.append(job)
    check("a server's waiting transfers are counted", w._transfers_for(settings.server(second)) == 1)
    w.manager.jobs.remove(job)
    # forgetting the one in use: the other takes over, its password goes
    w._forget_server(second)
    check("forgetting the server in use switches to the other one",
          (settings.current_server, settings.host) == (first, "sftp.example.com")
          and connects[-1] == "sftp.example.com", str(connects))
    check("…and its saved password is forgotten", cleared == [("ftp.example.com", "anna", 21)])
    # a second entry on the same account (another start folder) keeps the password
    twin = settings.add_server(dict(settings.connection_fields(), remote_root="/srv"))
    w._forget_server(twin)
    check("a password another saved server still uses is kept", len(cleared) == 1)
    w._forget_server(first)
    check("forgetting the last server leaves nothing set up",
          not settings.is_configured and settings.servers == []
          and w.header.subtitle.fullText() == "Not set up yet" and not w.header._switchable)
    close(w)

    # the Edit servers dialog, in both themes
    s2 = fake_settings()
    s2.sync_current_server()
    s2.add_server({"protocol": "ftp", "host": "nas.example.com", "port": 21, "user": "media",
                   "auth_mode": "password", "remote_root": "/volume1/share"}, name="Home NAS")
    s2.add_server({"protocol": "sftp", "host": "vps.example.com", "port": 2222, "user": "deploy",
                   "auth_mode": "key", "remote_root": ""}, name="<i>web</i> server")
    for theme_name in ("dark", "light"):
        set_theme(theme_name)
        d = ServersDialog(s2, transfers_for=lambda e: 0)
        d.list.setCurrentRow(1)
        shots.append(snap(d, f"servers-dialog-{theme_name}", size=(640, 360)))
        if theme_name == "dark":
            items = [d.list.item(i).text().split("\n")[0] for i in range(d.list.count())]
            check("the dialog lists every server, the one in use marked",
                  items == ["user on sftp.example.com (in use)", "Home NAS", "<i>web</i> server"],
                  str(items))
            check("Connect is offered for another server, not the one in use",
                  d.connect_button.isEnabled())
            d.list.setCurrentRow(0)
            check("…and not for the one in use", not d.connect_button.isEnabled())
            asked = []
            d.confirm_remove = lambda entry: asked.append(entry["id"]) or False
            removed = []
            d.remove_requested.connect(removed.append)
            d.remove_button.click()
            check("Forget asks first, and Cancel forgets nothing", len(asked) == 1 and not removed)
        d.deleteLater()
        pump(0.05)
    set_theme("dark")


class Person:
    """Plays the person in the next modal dialogs: each step is a function
    of the dialog that answers it (and closes it); with none left, Cancel."""

    def __init__(self, *steps) -> None:
        self.steps = list(steps)
        self.seen: list = []
        self.timer = QTimer()
        self.timer.setInterval(30)
        self.timer.timeout.connect(self._poll)
        self.timer.start()

    def _poll(self) -> None:
        d = QApplication.activeModalWidget()
        if d is None or not d.isVisible() or d in self.seen:
            return
        self.seen.append(d)
        step = self.steps.pop(0) if self.steps else (lambda dialog: dialog.reject())
        step(d)

    def stop(self) -> None:
        self.timer.stop()


def change_dialog_shots() -> None:
    """New folder…, Rename… and Delete…, in both themes."""
    from ftptus.ui.item_dialogs import DeleteDialog, NameDialog
    taken = {"holiday.mkv", "Harbour Lights (2024)", "notes.txt", "New folder"}
    for theme_name in ("dark", "light"):
        set_theme(theme_name)
        d = NameDialog(title="New folder", heading="New folder", ok_text="Make folder",
                       where=f"In {SERVER} on the server", name="New folder (2)", taken=taken)
        shots.append(snap(d, f"server-name-new-folder-{theme_name}", settle=0.3))
        d.edit.setText("notes.txt")
        pump(0.05)
        shots.append(snap(d, f"server-name-taken-{theme_name}", settle=0.3))
        check(f"[{theme_name}] new folder: a taken name is said, OK off",
              d.error.text() == "There's already something called “notes.txt” here."
              and not d.ok_button.isEnabled() and d.error.isVisible())
        d.deleteLater()
        d = NameDialog(title="Rename", heading="Rename “holiday.mkv”", ok_text="Rename",
                       where=f"In {SERVER} on the server", name="holiday.mkv", current="holiday.mkv",
                       taken=taken, is_dir=False, icon_names=("edit-rename", "document-edit"))
        shots.append(snap(d, f"server-name-rename-{theme_name}", settle=0.3))
        check(f"[{theme_name}] rename: the name without its extension is picked",
              d.edit.selectedText() == "holiday" and not d.ok_button.isEnabled()
              and d.error.isHidden(), d.edit.selectedText())
        d.deleteLater()
        for tag, items in (("file", [("holiday.mkv", False)]),
                           ("folder", [("Harbour Lights (2024)", True)]),
                           ("several", [(f"Lantern.Street.S02E{i:02d}.2160p.WEB-DL.mkv", False)
                                        for i in range(1, 7)] + [("Extras", True)])):
            d = DeleteDialog(items)
            shots.append(snap(d, f"server-delete-{tag}-{theme_name}", settle=0.3))
            if tag == "several":
                check(f"[{theme_name}] delete: '7 items', five names, 'and 2 more', folders said",
                      d.question() == "Delete 7 items from the server?"
                      and d.names_shown()[-1] == "and 2 more" and len(d.names_shown()) == 6
                      and d.details_text() == "Folders are deleted with everything in them. "
                                              "This can't be undone.", str(d.names_shown()))
            if tag == "file":
                check(f"[{theme_name}] delete one file: its name, and that it can't be undone",
                      d.question() == "Delete “holiday.mkv” from the server?"
                      and d.details_text() == "This can't be undone." and not d.names_shown())
                check(f"[{theme_name}] delete: Cancel is the default, and has the focus",
                      d.cancel_button.isDefault() and not d.delete_button.isDefault()
                      and d.focusWidget() is d.cancel_button)
                fill = d.delete_button.fill()
                check(f"[{theme_name}] delete: the Delete button is red, its words readable",
                      fill.red() > fill.green() + 60 and theme.contrast(fill, QColor(255, 255, 255)) >= 4.5)
                QTest.keyClick(d, Qt.Key_Escape)
                check(f"[{theme_name}] delete: Esc cancels", d.result() == DeleteDialog.Rejected)
            if tag == "folder":
                check(f"[{theme_name}] delete one folder: everything in it goes too",
                      d.details_text() == "The folder is deleted with everything in it. "
                                          "This can't be undone.")
            d.deleteLater()
            pump(0.05)
    hostile = DeleteDialog([('<b>x</b>‮gpj.exe' + "y" * 300, False), ("two", True)])
    labels = [w for w in hostile.findChildren(QLabel) if w.text()]
    check("delete: hostile names are plain text, overrides replaced",
          all(w.textFormat() == Qt.PlainText or "<b>" not in w.text() for w in labels)
          and not any("‮" in w.text() for w in labels))
    hostile.deleteLater()
    set_theme("dark")


def change_checks() -> None:
    """New folder, rename and delete through the window: the menus and keys
    of the server pane, the real dialogs (answered by Person), the
    connection's answers (its own signal), the notices, the refresh and the
    ticks; and the refusals while a transfer uses an item."""
    print("new folder, rename, delete:")
    dest = SANDBOX / "changes"
    dest.mkdir(parents=True, exist_ok=True)
    from ftptus.ui.local_pane import LocalPane
    busy_hooks: list = []
    real_hook = getattr(LocalPane, "set_busy_check", None)
    if real_hook is not None:
        LocalPane.set_busy_check = lambda pane, fn: (busy_hooks.append(fn), real_hook(pane, fn))
    try:
        w = sandbox_window(dest)
    finally:
        if real_hook is not None:
            LocalPane.set_busy_check = real_hook
    w.show()
    w.activateWindow()
    fs = {SERVER: list(server_listing().entries),
          f"{SERVER}/Harbour Lights (2024)": [RemoteEntry("e01.mkv", f"{SERVER}/Harbour Lights (2024)/e01.mkv",
                                                          False, 10, 0.0)]}
    connect(w, SERVER, server_listing())
    b = w.backend

    def list_dir(path, refresh=False):
        if path in fs:
            b._remember(Listing(path, list(fs[path])))
            b.listing_ready.emit(Listing(path, list(fs[path])))
        else:
            b.listing_failed.emit(path, f"No such directory: {path}")
    b.list_dir = list_dir
    sent: list = []
    b.make_folder = lambda path: sent.append(("mkdir", path))
    b.rename = lambda path, name: sent.append(("rename", path, name))
    b.delete = lambda paths: sent.append(("delete", list(paths)))
    br = w.browser
    wait(lambda: br.current_path() == SERVER and br.visible_entries())

    def row_of(name):
        m = br.table.entry_model()
        return next(r for r in range(m.rowCount()) if m.entry(r).name == name)

    def menu_action(menu, text):
        return next(a for a in menu.actions() if a.text() == text)

    def focus_list():
        """The keyboard in the server list (a closed dialog leaves the window
        inactive offscreen; on the desktop it comes back by itself)."""
        w.activateWindow()
        pump(0.05)
        br.table.setFocus()

    # New folder… from the list's empty part: the dialog, a taken name, then a good one
    seen_words = []

    def new_folder(d):
        seen_words.append((d.edit.text(), d.edit.selectedText()))
        d.edit.setText("notes.txt")
        seen_words.append((d.error.text(), d.ok_button.isEnabled()))
        d.edit.setText("Season/2")
        seen_words.append((d.error.text(), d.ok_button.isEnabled()))
        d.edit.setText("  Season 2  ")
        QTest.mouseClick(d.ok_button, Qt.LeftButton)
    person = Person(new_folder)
    menu_action(br.menu_for_folder(), "New folder…").trigger()
    person.stop()
    check("New folder… starts as 'New folder', all picked",
          seen_words[0] == ("New folder", "New folder"), str(seen_words[:1]))
    check("…a name already there is said, and OK is off",
          seen_words[1] == ("There's already something called “notes.txt” here.", False),
          str(seen_words[1]))
    check("…so is a '/'", seen_words[2] == ("A name can't contain “/”.", False), str(seen_words[2]))
    check("…and the folder is asked for, without the spaces at the ends",
          sent == [("mkdir", f"{SERVER}/Season 2")], str(sent))
    fs[SERVER].append(RemoteEntry("Season 2", f"{SERVER}/Season 2", True, 0, 0.0))
    b.file_op_done.emit("mkdir", [f"{SERVER}/Season 2"], "")
    wait(lambda: any(e.name == "Season 2" for e in br.visible_entries()))
    cur = br.table.currentIndex()
    check("made: the folder is listed and picked",
          cur.isValid() and br.table.entry_model().entry(cur.row()).name == "Season 2")
    check("…and in the tree", br.tree.item_for(f"{SERVER}/Season 2") is not None)
    b.file_op_done.emit("mkdir", [f"{SERVER}/Season 2"], "")
    check("an answer nobody asked for changes nothing", not w.notice.isVisible()
          or "Season 2" not in w.notice.text.text())

    # an error from the server is said
    sent.clear()
    person = Person(lambda d: (d.edit.setText("Locked"), QTest.mouseClick(d.ok_button, Qt.LeftButton)))
    focus_list()
    QTest.keyClick(br.table, Qt.Key_N, Qt.ControlModifier | Qt.ShiftModifier)
    person.stop()
    check("Ctrl+Shift+N asks too", sent == [("mkdir", f"{SERVER}/Locked")], str(sent))
    b.file_op_done.emit("mkdir", [f"{SERVER}/Locked"],
                        f"Couldn't make the folder “Locked” in {SERVER}: the server didn't allow it.")
    check("…and the server's refusal is said, plainly",
          w.notice.isVisible() and "didn't allow it" in w.notice.text.text()
          and w.notice.text.textFormat() == Qt.PlainText, w.notice.text.text())

    # Rename… with F2: the name without its extension picked; the tick follows
    sent.clear()
    br.check_entry("holiday.mkv")
    focus_list()
    br.table.setCurrentIndex(br.table.entry_model().index(row_of("holiday.mkv"), 0))
    picked = []

    def rename(d):
        picked.append((d.edit.text(), d.edit.selectedText(), d.ok_button.isEnabled()))
        d.edit.setText("trip.mkv")
        QTest.mouseClick(d.ok_button, Qt.LeftButton)
    person = Person(rename)
    QTest.keyClick(br.table, Qt.Key_F2)
    person.stop()
    check("F2: Rename… with the name picked up to its extension, OK off until it changes",
          picked == [("holiday.mkv", "holiday", False)], str(picked))
    check("…and the new name is sent", sent == [("rename", f"{SERVER}/holiday.mkv", "trip.mkv")],
          str(sent))
    fs[SERVER] = [e for e in fs[SERVER] if e.name != "holiday.mkv"] + [
        RemoteEntry("trip.mkv", f"{SERVER}/trip.mkv", False, 1_100_000_000, 0.0)]
    b.file_op_done.emit("rename", [f"{SERVER}/holiday.mkv", f"{SERVER}/trip.mkv"], "")
    wait(lambda: any(e.name == "trip.mkv" for e in br.visible_entries()))
    check("renamed: the tick moved to the new name",
          [e.name for e in br.selected_entries()] == ["trip.mkv"],
          str([e.name for e in br.selected_entries()]))
    cur = br.table.currentIndex()
    check("…which is listed and picked",
          cur.isValid() and br.table.entry_model().entry(cur.row()).name == "trip.mkv")
    br.clear_selection()

    # Delete: asks first (Cancel and Esc keep everything), then deletes
    sent.clear()
    br.check_entry("trip.mkv")
    br.check_entry("Harbour Lights (2024)")
    questions = []

    def look_then(answer):
        def step(d):
            questions.append((d.question(), d.names_shown(), d.details_text()))
            if answer == "esc":
                QTest.keyClick(d, Qt.Key_Escape)
            elif answer == "enter":
                QTest.keyClick(d, Qt.Key_Return)
            else:
                QTest.mouseClick(d.delete_button, Qt.LeftButton)
        return step
    person = Person(look_then("esc"), look_then("enter"), look_then("delete"))
    for _ in range(3):
        focus_list()
        QTest.keyClick(br.table, Qt.Key_Delete)
        pump(0.05)
    person.stop()
    check("Delete asks: the ticked items, folders and 'can't be undone'",
          questions and questions[0] == ("Delete 2 items from the server?",
                                         ["Harbour Lights (2024)", "trip.mkv"],
                                         "Folders are deleted with everything in them. "
                                         "This can't be undone."), str(questions[:1]))
    check("…Esc and Enter both cancel; only the Delete button deletes",
          len(questions) == 3 and sent == [("delete", [f"{SERVER}/Harbour Lights (2024)",
                                                       f"{SERVER}/trip.mkv"])], str(sent))
    check("…and while it works, a notice says so",
          w.notice.isVisible() and w.notice.text.text() == "Deleting 2 items from the server…",
          w.notice.text.text())
    check("…while nothing can be done to what is being deleted",
          w.server_busy_reason(f"{SERVER}/Harbour Lights (2024)/e01.mkv")
          == "“e01.mkv” is being deleted. Wait for that to finish.")
    fs[SERVER] = [e for e in fs[SERVER] if e.name not in ("trip.mkv", "Harbour Lights (2024)")]
    b.file_op_done.emit("delete", [f"{SERVER}/Harbour Lights (2024)", f"{SERVER}/trip.mkv"], "")
    wait(lambda: not any(e.name == "trip.mkv" for e in br.visible_entries()))
    check("deleted: said, the ticks gone, the folder shown again",
          w.notice.text.text() == "Deleted 2 items from the server" and not br.selected_entries()
          and {e.name for e in br.visible_entries()} == {"notes.txt", "Season 2"},
          f"{w.notice.text.text()} {[e.name for e in br.visible_entries()]}")
    check("…and the tree forgot the folder", br.tree.item_for(f"{SERVER}/Harbour Lights (2024)") is None)
    check("…and Delete works again on it", w.server_busy_reason(f"{SERVER}/notes.txt") == "")

    # a delete that stopped half-way: the server's words
    sent.clear()
    person = Person(look_then("delete"))
    menu_action(br.menu_for_row(row_of("notes.txt")), "Delete…").trigger()
    person.stop()
    message = ("Couldn't delete “notes.txt”: the server didn't allow it. Nothing was deleted.")
    b.file_op_done.emit("delete", [f"{SERVER}/notes.txt"], message)
    check("a refused delete is said as the server said it",
          w.notice.text.text() == message, w.notice.text.text())

    # the folder on screen deleted (from the tree): its folder opens
    fs[f"{SERVER}/Season 2"] = []
    br.open_folder(f"{SERVER}/Season 2")
    wait(lambda: br.current_path() == f"{SERVER}/Season 2")
    sent.clear()
    person = Person(look_then("delete"))
    menu_action(br.menu_for_tree_item(br.tree.item_for(f"{SERVER}/Season 2")), "Delete…").trigger()
    person.stop()
    fs[SERVER] = [e for e in fs[SERVER] if e.name != "Season 2"]
    del fs[f"{SERVER}/Season 2"]
    b.file_op_done.emit("delete", [f"{SERVER}/Season 2"], "")
    wait(lambda: br.current_path() == SERVER and br.state() == "list")
    check("the folder on screen deleted: the folder it was in opens", br.current_path() == SERVER,
          br.current_path())

    # transfers: their items can't be renamed or deleted (until paused)
    here = w.settings
    down = Job(name="notes.txt", remote_path=f"{SERVER}/notes.txt", is_dir=False,
               destination=str(dest))
    down.set_server(here)
    up = Job(name="clip.mkv", remote_path=f"{SERVER}/Extras/clip.mkv", is_dir=False,
             destination=f"{SERVER}/Extras", direction="upload", local_source=str(dest / "clip.mkv"))
    up.set_server(here)
    up.phase = Phase.DOWNLOADING
    w.manager.jobs.extend([down, up])
    sent.clear()
    person = Person(look_then("delete"))
    menu_action(br.menu_for_row(row_of("notes.txt")), "Delete…").trigger()
    pump(0.1)
    person.stop()
    check("a download's item: not deleted, not even asked, and said why",
          not sent and len(person.seen) == 0
          and w.notice.text.text() == "“notes.txt” is being transferred. Pause or remove that "
                                      "transfer first.", w.notice.text.text())
    check("…renaming it neither", w.server_busy_reason(f"{SERVER}/notes.txt") != "")
    check("a folder an upload goes into: it holds what is being sent",
          w.server_busy_reason(f"{SERVER}/Extras") == "“Extras” holds “clip.mkv”, which is being "
                                                       "transferred. Pause or remove that transfer first.",
          w.server_busy_reason(f"{SERVER}/Extras"))
    check("the folder above too", w.server_busy_reason(SERVER).startswith("“files” holds"))
    down.phase = Phase.PAUSED
    check("a paused transfer's item can be deleted", w.server_busy_reason(f"{SERVER}/notes.txt") == "")
    down.phase = Phase.QUEUED
    down.host = "other.example.com"
    check("another server's transfer doesn't count",
          w.server_busy_reason(f"{SERVER}/notes.txt") == "")
    # "This computer": what transfers use there
    check("This computer: a download's destination folder holds what it writes",
          w.local_busy_reason(str(dest)).startswith(f"“{dest.name}” holds “notes.txt”"),
          w.local_busy_reason(str(dest)))
    check("…the download's own file (any server's)",
          w.local_busy_reason(str(dest / "notes.txt")).startswith("“notes.txt” is being transferred"))
    check("…an upload's source", w.local_busy_reason(str(dest / "clip.mkv"))
          == "“clip.mkv” is being transferred. Pause or remove that transfer first.")
    check("…and something else is free", w.local_busy_reason(str(dest / "other.mkv")) == "")
    down.phase = Phase.DONE
    up.phase = Phase.FAILED
    check("finished or failed transfers hold nothing", w.local_busy_reason(str(dest)) == ""
          and w.server_busy_reason(f"{SERVER}/Extras") == "")
    if busy_hooks:
        check("This computer was handed the window's check",
              len(busy_hooks) == 1 and busy_hooks[0] == w.local_busy_reason, str(busy_hooks))
    else:
        print("  (This computer has no set_busy_check: not checked)")
    pane_message = getattr(w.local_pane, "message", None)
    if pane_message is not None:
        pane_message.emit("Moved “a.txt” to the trash", "info")
        check("This computer's notices show in the window's notice",
              w.notice.text.text() == "Moved “a.txt” to the trash")

    # another server: answers about the old one are dropped
    sent.clear()
    person = Person(look_then("delete"))
    menu_action(br.menu_for_row(row_of("notes.txt")), "Delete…").trigger()
    person.stop()
    w._server_changed()
    w.notice.dismiss()
    b.file_op_done.emit("delete", [f"{SERVER}/notes.txt"], "")
    check("after a switch of server, the old server's answers are dropped",
          not w.notice.isVisible() and not w._server_ops)
    check("nothing was ever started", not w.manager._procs)
    close(w)


change_dialog_shots()
for run in (change_checks, dialog_shots, servers_checks, notice_checks, transfers_split_checks,
            banner_checks, show_on_server_checks, tab_order_checks, upload_checks,
            download_checks, connection_checks, appearance_checks, logic_checks,
            persistence_checks) if part("work") else ():
    run()
for s in shots:
    print(s)
print("problems:", problems or "none")
sys.exit(1 if problems else 0)
