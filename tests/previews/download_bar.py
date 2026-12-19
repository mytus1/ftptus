"""Preview of the download bar and the "Save to" picker, every state, both themes.

    python tests/previews/download_bar.py
    python -W error tests/previews/download_bar.py

Never touches real drives: install_fakes() runs first, the places list is a
fake provider, and "Choose another folder…" is never executed.

Besides the screenshots it checks the bar's promises: one slim row (at most
HEIGHT_BUDGET px at the default font), nothing overlapping, clipped or
outside the bar at any width, Download never squeezed, and a problem always
visible in the row without hovering.  Ends with "problems: none".
"""
import sys
import warnings

from _harness import (
    DOWNLOADS, FAKE_DRIVES, MEDIA, MEDIA_TV, OUT, ROOT, SHARE, STORAGE, install_fakes, make_app,
    pump,
    set_theme, snap,
)

install_fakes()          # before anything can ask about real drives
if not sys.warnoptions:  # respect -W error
    warnings.simplefilter("default")
app = make_app("dark")

from PySide6.QtCore import QPoint, QRect, Qt, QtMsgType, qInstallMessageHandler  # noqa: E402
from PySide6.QtGui import QPainter, QPalette, QPixmap  # noqa: E402
from PySide6.QtWidgets import QVBoxLayout, QWidget  # noqa: E402

from ftptus import places  # noqa: E402
from ftptus.places import Place  # noqa: E402
from ftptus.sftp import RemoteEntry  # noqa: E402
from ftptus.ui.download_bar import (  # noqa: E402
    DownloadBar, control_height, preparation_need, summarize,
)
from ftptus.ui.theme import L, XS, colors, contrast  # noqa: E402
from ftptus.ui.widgets import plain_tooltip  # noqa: E402

QT_MESSAGES: list[str] = []
PROBLEMS: list[str] = []
HEIGHT_BUDGET = 44       # px at the default font: one button's height and a little air


def expect(ok: bool, what: str) -> None:
    if not ok:
        PROBLEMS.append(what)


def _qt_handler(kind, ctx, msg):
    # The offscreen platform can't raise windows, grab the keyboard for a
    # popup or talk to the window system; those notes aren't about our code.
    noise = msg.startswith("This plugin does not support") or ctx.category == "kf.windowsystem"
    if kind != QtMsgType.QtDebugMsg and not noise:
        QT_MESSAGES.append(msg)


qInstallMessageHandler(_qt_handler)

TV = f"{ROOT}/TV Shows"          # a second server folder, for selections that span folders


def fake_places(recent):
    """What known_places() would say, from the harness's fake drives only."""
    out = [
        Place(DOWNLOADS, "Downloads", "This computer", "downloads", FAKE_DRIVES[DOWNLOADS][2], False),
        Place(MEDIA, "Media", "Media", "drive", FAKE_DRIVES[MEDIA][2], True),
        Place(STORAGE, "storage", "storage", "drive", FAKE_DRIVES[STORAGE][2], False),
    ]
    seen = {p.path for p in out}
    for path in recent:
        if path not in seen:
            seen.add(path)
            out.append(places.describe(path))     # fakes are installed
    return out


def entry(name, is_dir, size=0, folder=ROOT):
    return RemoteEntry(name, f"{folder}/{name}", is_dir, size, 0.0)


PURE = entry("Quiet.Harbor.The.Series.S01.1080p.VMEO.WEB-DL.AAC2.0.x264-NoGrp", True, 4096)
BRAMBLE = entry("Bramble 1080p [SUB]", True, 4096)
PARAKEETS = entry("Parakeets.2025.1080p.WEB-DL.DDP5.1.H.264-NoGrp.mkv", False, 4_069_000_000)
SAMPLE = entry("Quiet.Harbor.S01E01.sample.mkv", False, 731_000_000)
SWAN = entry("Blue.Coast.2010.1080p.BluRay.DTS.x264.GRP-01.mkv", False, 16_400_000_000)
ORCHARD = entry("Orchard Games 11-08-2024 Rowing Finals 720p50_EN_Sportcast.mp4", False, 5_640_000_000)
SIZES = {BRAMBLE.path: 9_310_000_000, PURE.path: 6_228_676_078}
# in TV Shows/
LANTERN = entry("Lantern.Street.S02.1080p.WEB-DL.DDP5.1.H.264-NoGrp", True, 4096, TV)
EP1 = entry("Copper.Kettle.S03E01.1080p.WEB.h264-NoGrp.mkv", False, 2_810_000_000, TV)
EP2 = entry("Copper.Kettle.S03E02.1080p.WEB.h264-NoGrp.mkv", False, 2_640_000_000, TV)
MULTI = [BRAMBLE, PARAKEETS, PURE, EP1, EP2]
MULTI_SIZES = {**SIZES}

# state name -> (destination, entries, sizes, connected, downloads at once)
STATES = {
    "empty": (DOWNLOADS, [], {}, True, 1),
    "onefile": (DOWNLOADS, [SAMPLE], {}, True, 1),
    "several": (DOWNLOADS, [BRAMBLE, PARAKEETS, PURE], {BRAMBLE.path: 9_310_000_000}, True, 1),
    "multifolder": (MEDIA_TV, MULTI, MULTI_SIZES, True, 1),
    "multifolder-measuring": (MEDIA_TV, [*MULTI, LANTERN], MULTI_SIZES, True, 1),
    "media": (MEDIA_TV, [PURE, PARAKEETS], SIZES, True, 1),
    "nospace": (DOWNLOADS, [SWAN, ORCHARD], {}, True, 1),
    # the review's case: 26.1 GB to Media, 21.4 GB free here, one at a time → fits
    "staging-fits": (MEDIA_TV, [SWAN, ORCHARD, PARAKEETS], {}, True, 1),
    # …but with three at once the preparation folder is short
    "nospace-staging": (MEDIA_TV, [SWAN, ORCHARD, PARAKEETS], {}, True, 3),
    "notconnected": (DOWNLOADS, [], {}, False, 1),
    "offline-ticked": (MEDIA_TV, [PURE, PARAKEETS], SIZES, False, 1),
    "nodest": ("", [SAMPLE], {}, True, 1),
    "longname": (f"{MEDIA_TV}/Quiet Harbor The Series Season One Complete Collection",
                 [PURE, BRAMBLE, PARAKEETS, SWAN], {}, True, 1),
}
WIDTHS = (1300, 900, 760)        # screenshots
SQUEEZED = (600, 480)            # layout checks only: the row must still hold together
FORCED = 320                     # …even below the bar's minimum width
HEIGHTS: dict[tuple[str, str, int], int] = {}


def build(state):
    dest, entries, sizes, connected, jobs = STATES[state]
    root = QWidget()
    lay = QVBoxLayout(root)
    lay.setContentsMargins(L, L, L, L)
    bar = DownloadBar(places_provider=fake_places)
    bar.picker.set_recent([MEDIA_TV, DOWNLOADS])
    bar.picker.folder_chooser = lambda *a: ""        # never open a real dialog
    bar.picker.set_destination(dest)
    bar.set_concurrent_jobs(jobs)
    bar.set_connected(connected)
    bar.set_selection(entries, sizes)
    lay.addWidget(bar)
    lay.addStretch(1)
    return root, bar


def height_for(root, width):
    lay = root.layout()
    h = lay.heightForWidth(width) if lay.hasHeightForWidth() else -1
    return max(h, root.sizeHint().height())


def render(state, theme, width):
    root, bar = build(state)
    root.resize(width, 400)
    root.show()
    pump(0.05)
    path = snap(root, f"downloadbar-{state}-{theme}-{width}", size=(width, height_for(root, width)))
    HEIGHTS[(state, theme, width)] = bar.height()
    check_layout(state, bar, width)
    return root, bar, path


def squeeze(state, width):
    """Layout checks at widths narrower than any screenshot."""
    root, bar = build(state)
    root.resize(width, 200)
    root.show()
    pump(0.05)
    check_layout(state, bar, width)
    root.close()
    root.deleteLater()


def force(state, width):
    """A bar made narrower than its minimum (no layout to stop it): parts may
    go, but nothing overlaps and Download stays whole."""
    _root, bar = build(state)
    bar.setParent(None)
    bar.resize(width, bar.sizeHint().height())
    bar.show()
    pump(0.05)
    check_layout(state, bar, width)
    bar.close()
    bar.deleteLater()
    _root.deleteLater()


def _name(w) -> str:
    return w.objectName() or type(w).__name__.lstrip("_")


def check_layout(state, bar, width):
    """One slim row; nothing clipped, overlapping or outside the bar; Download
    whole; a problem visible without hovering."""
    tag = f"{state}@{width}"
    h = bar.height()
    expect(h <= HEIGHT_BUDGET, f"{tag}: the bar is {h} px tall, budget {HEIGHT_BUDGET}")
    expect(h == bar.sizeHint().height(), f"{tag}: height {h} != size hint {bar.sizeHint().height()}")
    inside = bar.rect()

    def rect(w):
        return QRect(w.mapTo(bar, QPoint(0, 0)), w.size())

    row = [bar.summary, bar.clear_button, bar.problem_chip, bar.info_badge,
           bar.save_to_label, bar.picker, bar.download_button]     # reading order
    shown = [(w, rect(w)) for w in row if w.isVisible()]
    for w, g in shown:
        expect(inside.contains(g), f"{tag}: {_name(w)} {g} is outside the bar {inside}")
    for (a, ga), (b, gb) in zip(shown, shown[1:]):
        expect(ga.right() < gb.left(), f"{tag}: {_name(a)} {ga} overlaps {_name(b)} {gb}")

    # Download: always there, never squeezed, a control's height.
    d = bar.download_button
    expect(d.isVisible() and d.width() >= d.sizeHint().width(),
           f"{tag}: Download is squeezed to {d.width()} px (wants {d.sizeHint().width()})")
    ch = control_height()
    for w in (bar.picker, d) + ((bar.problem_chip,) if bar.problem_chip.isVisible() else ()):
        expect(w.height() == ch, f"{tag}: {_name(w)} is {w.height()} px tall, not {ch}")

    # Text: what's painted fits; if it's shortened, the whole of it is in the tooltip.
    s = bar.summary
    expect(s.fontMetrics().horizontalAdvance(s.text()) <= s.width(),
           f"{tag}: summary clipped ({s.text()!r} in {s.width()} px)")
    if s.text() != s.fullText():
        expect(bar.summary_text() in s.toolTip().replace("&#x27;", "'"),
               f"{tag}: the shortened summary has no full tooltip")
    if width >= 760:
        expect(s.text() == s.fullText() or s.width() >= min(bar.SUMMARY_MIN, s.sizeHint().width()),
               f"{tag}: summary squeezed to {s.width()} px")
    title, _detail = bar.picker.button.shown_text()
    expect(bool(title), f"{tag}: the picker shows no place name")

    problem = bar.problem_text()
    chip = bar.problem_chip
    usable = bar.width() >= bar.minimumSizeHint().width()    # not forced below its minimum
    if problem and usable:
        expect(chip.isVisible(), f"{tag}: a problem is not visible in the row: {problem!r}")
    if problem and chip.isVisible():
        t = chip.text
        expect(t.fontMetrics().horizontalAdvance(t.text()) <= t.width(),
               f"{tag}: problem text clipped")
        expect(chip.toolTip() == plain_tooltip(problem), f"{tag}: problem tooltip isn't the full text")
        if width >= 760:
            expect(t.width() >= 100, f"{tag}: only {t.width()} px of the problem shows: {t.text()!r}")
        link = bar.picker.settings_button
        if link.isVisible():
            lg, tg = QRect(link.mapTo(chip, QPoint(0, 0)), link.size()), QRect(t.mapTo(chip, QPoint(0, 0)), t.size())
            expect(chip.rect().contains(lg) and tg.right() < lg.left(),
                   f"{tag}: the settings link {lg} doesn't sit after the text {tg} in the chip")
    elif not problem:
        expect(chip.isHidden(), f"{tag}: a problem chip without a problem")
    if bar.summary_text() and bar._entries and usable:
        expect(bar.clear_button.isVisible(), f"{tag}: Clear is missing")


def render_menu(theme, width):
    root, bar = build("media")
    root.resize(width, 400)
    root.show()
    pump(0.05)
    root.resize(width, height_for(root, width))
    pump(0.2)
    bar.picker.show_menu()
    pump(0.4)
    menu = bar.picker.menu
    m_pix = menu.grab()
    r_pix = root.grab()
    # Where show_menu() puts it on a real screen (the offscreen "screen" is
    # only 800 px wide, so Qt nudges the popup left to fit).
    btn = bar.picker.button
    off = btn.mapTo(root, QPoint(0, btn.height() + XS))
    w = max(r_pix.width(), off.x() + m_pix.width() + L)
    h = max(r_pix.height(), off.y() + m_pix.height() + L)
    out = QPixmap(w, h)
    out.fill(colors().window)
    p = QPainter(out)
    p.drawPixmap(0, 0, r_pix)
    p.drawPixmap(off, m_pix)
    p.end()
    path = OUT / f"downloadbar-menu-{theme}-{width}.png"
    out.save(str(path))
    menu.hide()
    return root, bar, path


def check_api():
    """The contract, exercised without any real drive."""
    from PySide6.QtTest import QTest

    root, bar = build("empty")
    pk = bar.picker
    assert bar.summary_text() == "Nothing selected — tick files or folders to download"
    assert not bar.download_button.isEnabled()
    assert bar.clear_button.isHidden(), "Clear shows only when something is ticked"
    assert bar.problem_text() == "" and bar.problem_chip.isHidden()
    bar.set_selection([SAMPLE])
    assert bar.summary_text() == "1 file · 731 MB", bar.summary_text()
    assert not bar.clear_button.isHidden()
    assert bar.download_button.isEnabled() and pk.fits() and pk.problem() == ""
    assert bar.download_button.accessibleDescription() == "Download this file to Downloads", \
        bar.download_button.accessibleDescription()
    assert bar.download_button.toolTip() == plain_tooltip("Download this file to Downloads"), \
        bar.download_button.toolTip()
    assert bar.summary.accessibleName() == "Selected: 1 file · 731 MB", bar.summary.accessibleName()
    assert SAMPLE.name in bar.summary.toolTip(), "the summary's tooltip lists what's ticked"
    bar.set_selection([BRAMBLE, PARAKEETS, PURE], {BRAMBLE.path: 9_310_000_000})
    assert bar.summary_text() == "2 items · 13.4 GB + 1 folder (measuring…)", bar.summary_text()
    bar.set_selection([PURE])
    assert bar.summary_text() == "1 folder (measuring…)", bar.summary_text()
    bar.set_selection([PURE], {PURE.path: 6_228_676_078})
    assert bar.summary_text() == "1 folder · 6.2 GB", bar.summary_text()
    bar.set_selection([SWAN, ORCHARD, SAMPLE])
    assert bar.summary_text() == "3 items · 22.8 GB", bar.summary_text()
    assert not pk.fits() and not bar.download_button.isEnabled()
    assert pk.problem() == ("This computer has 21.4 GB free, but this needs 22.8 GB. "
                            "Free up space, or choose another folder."), pk.problem()
    assert pk.problem_kind() == "destination"
    assert bar.download_button.toolTip() == plain_tooltip(pk.problem())
    assert bar.problem_text() == pk.problem(), "the problem is shown in the row"
    assert not bar.problem_chip.isHidden()
    assert bar.problem_chip.toolTip() == plain_tooltip(pk.problem())
    assert bar.problem_chip.accessibleName() == pk.problem()
    assert pk.settings_button.isHidden(), "no 'Change preparation folder…' for a full destination"
    assert pk.button.detail_tone() == "warning", "a full drive's free space is in the warning tone"

    # ---- selections that span folders, and Clear ----
    bar.set_selection(MULTI, MULTI_SIZES)
    total = sum([9_310_000_000, 4_069_000_000, 6_228_676_078, 2_810_000_000, 2_640_000_000])
    assert summarize(MULTI, MULTI_SIZES)[1] == total
    assert bar.summary_text() == "5 items in 2 folders · 25.1 GB", bar.summary_text()
    bar.set_selection([*MULTI, LANTERN], MULTI_SIZES)
    assert bar.summary_text() == "6 items in 2 folders · 25.1 GB so far (measuring…)", bar.summary_text()
    bar.set_selection([PURE, LANTERN], {})
    assert bar.summary_text() == "2 items in 2 folders (measuring…)", bar.summary_text()
    cleared = []
    bar.clear_requested.connect(lambda: cleared.append(True))
    assert not bar.clear_button.isHidden()
    bar.clear_button.click()
    assert cleared == [True], "Clear emits clear_requested"
    bar.clear_button.setFocus(Qt.TabFocusReason)
    QTest.keyClick(bar.clear_button, Qt.Key_Return)
    QTest.keyClick(bar.clear_button, Qt.Key_Space)
    assert cleared == [True, True, True], f"Clear works from the keyboard: {cleared}"
    assert bar.clear_button.accessibleName() == "Clear selection"

    # ---- downloads at once: the preparation folder holds only the n largest ----
    review = [SWAN, ORCHARD, PARAKEETS]                    # 26.1 GB in all
    assert preparation_need(review, {}, 1) == (16_400_000_000, False, "the biggest item")
    assert preparation_need(review, {}, 2) == (22_040_000_000, False, "the 2 biggest items")
    assert preparation_need(review, {}, 3) == (26_109_000_000, False, "this")
    assert preparation_need(review, {}, 8) == (26_109_000_000, False, "this")
    assert preparation_need([PURE, SAMPLE], {}, 1) == (731_000_000, True, "the biggest item")
    assert preparation_need([PURE, SAMPLE], {}, 2) == (731_000_000, True, "this")
    seen = []
    pk.destination_changed.connect(seen.append)
    pk.set_destination(MEDIA_TV + "/")
    assert seen == [MEDIA_TV] and pk.destination() == MEDIA_TV
    first = "Goes to this computer first, then moves to Media automatically."
    hint = pk.staging_message()
    # …and where it is put together, with the room there: it needs that too.
    assert hint.startswith(first + " It is put together in ") and hint.endswith(" free."), hint
    assert pk._staging in hint, hint
    # A share that doesn't say how much room it has: the room that counts is
    # this computer's, where it is put together first.
    from ftptus import kiofuse
    kiofuse_stale, kiofuse.is_stale = kiofuse.is_stale, lambda path: False   # opened this login
    pk.set_destination(SHARE + "/TV")
    kiofuse.is_stale = kiofuse_stale
    name = pk.button.accessibleName()
    assert name.endswith(", via this computer, 21.4 GB free"), name
    assert "21.4 GB free" in pk.staging_message(), pk.staging_message()
    pk.set_destination(MEDIA_TV + "/")
    seen[:] = [MEDIA_TV]                     # as before the share was tried
    hint = pk.staging_message()
    # the hint is the picker's tooltip and the ⓘ's, not a second line
    assert hint in pk.button.toolTip() and pk.button.toolTip().startswith('<p style="white-space:pre-wrap">')
    assert hint in pk.button.accessibleDescription(), pk.button.accessibleDescription()
    assert bar.info_badge.toolTip() == plain_tooltip(hint)
    assert bar.info_badge.focusPolicy() == Qt.NoFocus, "the ⓘ stays out of the Tab order"
    bar.set_selection(review)
    assert bar.concurrent_jobs() == 1
    assert bar.summary_text() == "3 items · 26.1 GB", bar.summary_text()
    assert pk.fits() and bar.download_button.isEnabled(), \
        f"review case: the biggest (16.4 GB) fits in 21.4 GB, so it must be allowed: {pk.problem()}"
    assert bar.problem_text() == ""
    bar.set_concurrent_jobs(3)
    assert not pk.fits() and pk.problem_kind() == "staging"
    assert pk.problem() == ("This computer needs 26.1 GB free to prepare this for Media, "
                            "but has 21.4 GB. Free up space, or change the preparation folder."), pk.problem()
    assert bar.problem_text() == pk.problem()
    assert not pk.settings_button.isHidden(), "'Change preparation folder…' offered for the staging case"
    assert pk.settings_button.parentWidget() is bar.problem_chip, "…inside the warning"
    asked = []
    bar.settings_requested.connect(lambda: asked.append(True))
    pk.settings_button.click()
    assert asked == [True], "settings_requested reaches the bar"
    pk._rebuild_menu()                       # …and it's in the picker's menu too
    prep = [a for a in pk.menu.actions() if a.text() == "Change preparation folder…"]
    assert len(prep) == 1, [a.text() for a in pk.menu.actions()]
    prep[0].trigger()
    pump(0.05)
    assert asked == [True, True], "the menu's 'Change preparation folder…' asks for Settings"
    bar.set_concurrent_jobs(2)
    assert pk.problem() == ("This computer needs 22.0 GB free to prepare the 2 biggest items for Media, "
                            "but has 21.4 GB. Free up space, or change the preparation folder."), pk.problem()
    bar.set_concurrent_jobs(1)
    assert pk.fits() and pk.settings_button.isHidden() and bar.problem_chip.isHidden()
    pk._rebuild_menu()
    assert not [a for a in pk.menu.actions() if a.text() == "Change preparation folder…"]
    big = entry("Huge.Remux.2160p.mkv", False, 24_000_000_000)
    bar.set_selection([big, SAMPLE])
    assert pk.problem().startswith("This computer needs 24.0 GB free to prepare the biggest item for Media"), pk.problem()
    # a folder still measuring makes the figure a lower bound
    bar.set_selection([big, PURE])
    assert pk.problem().startswith("This computer needs at least 24.0 GB free to prepare the biggest item"), pk.problem()
    # only the safety margin missing
    bar.set_selection([entry("edge.mkv", False, 21_200_000_000)])
    assert pk.problem().startswith("This computer needs about 21.6 GB free to prepare this for Media safely, "
                                   "but has only 21.4 GB."), pk.problem()
    # the destination check still uses the full total
    bar.set_selection([entry("enormous.mkv", False, 800_000_000_000), SAMPLE])
    assert pk.problem_kind() == "destination" and pk.problem().startswith("Media has 726 GB free"), pk.problem()
    assert pk.settings_button.isHidden()
    bar.set_selection(review)
    bar.set_concurrent_jobs(3)
    pk.set_staging_dir(f"{STORAGE}/.ftptus-staging")     # 449 GB free on 'storage'
    assert pk.fits() and bar.download_button.isEnabled(), pk.problem()
    pk.set_destination(MEDIA_TV)                              # same path: no signal
    assert seen == [MEDIA_TV]
    pk.set_staging_dir("")
    bar.set_concurrent_jobs(1)
    # only the safety margin is missing on the destination
    pk.set_destination(DOWNLOADS)
    assert pk.staging_message() == "" and bar.info_badge.isHidden(), "no ⓘ for a folder on this computer"
    bar.set_selection([entry("big.mkv", False, 21_200_000_000)])
    assert pk.problem() == ("This computer has only 21.4 GB free, and this needs about 21.6 GB to be safe. "
                            "Free up space, or choose another folder."), pk.problem()
    # not connected
    bar.set_selection([SAMPLE])
    bar.set_connected(False)
    assert not bar.download_button.isEnabled()
    assert "not connected" in bar.download_button.toolTip()
    assert bar.problem_text().startswith("Not connected to the server"), bar.problem_text()
    bar.set_selection([])
    assert bar.summary_text() == "Connect to the server to choose files"
    assert bar.problem_text() == "", "nothing ticked: the summary already says so"
    bar.set_connected(True)
    assert bar.summary_text() == "Nothing selected — tick files or folders to download"
    # menu: places + current marked + choose another folder
    bar.set_selection([SAMPLE])
    pk.set_destination(MEDIA)
    pk._rebuild_menu()
    acts = [a for a in pk.menu.actions() if not a.isSeparator()]
    texts = [a.text().split("\t")[0] for a in acts]
    assert texts[:3] == ["Downloads", "Media", "storage"], texts
    assert texts[-1] == "Choose another folder…"
    assert [a.text().split("\t")[0] for a in acts if a.isChecked()] == ["Media"]
    pk.folder_chooser = lambda *a: f"{STORAGE}/Films"
    acts[-1].trigger()
    pump(0.05)
    assert pk.destination() == f"{STORAGE}/Films", pk.destination()
    pk._rebuild_menu()
    assert "storage › Films" in [a.text().split("\t")[0] for a in pk.menu.actions()]
    # a drive that isn't plugged in (places.missing_drive)
    real_mounted = places._is_mounted
    places._is_mounted = lambda path: not str(path).startswith(MEDIA)
    try:
        pk.set_destination(MEDIA_TV)
        assert not pk.fits() and pk.problem_kind() == "missing"
        assert pk.problem() == "Media isn't plugged in right now. Plug it in, or choose another folder.", pk.problem()
        assert pk.staging_message() == "" and pk.settings_button.isHidden()
        assert bar.problem_text() == pk.problem() and pk.button.detail() == "not available"
        bar.set_selection([])
        assert bar.problem_text() == pk.problem(), "a missing drive shows even with nothing ticked"
        bar.set_selection([SAMPLE])
        pk.set_destination(f"{STORAGE}/Films")                   # storage is still there
        assert pk.fits(), pk.problem()
        assert bar.problem_text() == ""
    finally:
        places._is_mounted = real_mounted
    # plain text only: a hostile folder name is shown as written
    hostile = f"{STORAGE}/<i>Films & <img src=x>"
    pk.set_destination(hostile)
    assert pk.button.title() == "storage › <i>Films & <img src=x>", pk.button.title()
    assert "&lt;i&gt;Films &amp; &lt;img" in pk.button.toolTip(), pk.button.toolTip()
    assert "<i>" not in pk.button.toolTip() and "<i>" not in bar.download_button.toolTip()
    pk.set_destination(MEDIA_TV)
    # keyboard: Clear → (the warning's link) → picker → Download
    assert pk.button.focusPolicy() & Qt.TabFocus

    def next_tab(w):
        w = w.nextInFocusChain()
        while not (w.focusPolicy() & Qt.TabFocus):
            w = w.nextInFocusChain()
        return w
    assert next_tab(bar.clear_button) is pk.settings_button
    assert next_tab(pk.settings_button) is pk.button
    assert next_tab(pk.button) is bar.download_button
    # the picker opens like a combo box: Space, Enter, Alt+Down, F4
    root.show()
    pump(0.05)
    for key, mods in ((Qt.Key_Space, Qt.NoModifier), (Qt.Key_Return, Qt.NoModifier),
                      (Qt.Key_Down, Qt.AltModifier), (Qt.Key_F4, Qt.NoModifier)):
        opened = []
        pk.menu.aboutToShow.connect(lambda: opened.append(True))
        pk.button.setFocus(Qt.TabFocusReason)
        QTest.keyClick(pk.button, key, mods)
        pump(0.05)
        assert opened, f"the picker doesn't open with {key}"
        pk.menu.hide()
        pk.menu.aboutToShow.disconnect()
        pump(0.02)
    root.close()
    root.deleteLater()
    print("API checks passed")


def check_contrast(theme):
    """Warning text and the links must read at ≥ 4.5:1 on what's behind them."""
    root, bar = build("nospace")
    root.resize(1300, 200)
    root.show()
    pump(0.05)
    btn = bar.picker.button
    assert btn.detail_tone() == "warning"
    c = colors(btn.palette())
    results = []
    for state in ("normal", "hover", "menu open"):
        btn.setAttribute(Qt.WA_UnderMouse, state == "hover")
        btn.set_menu_open(state == "menu open")
        fg, bg = btn.detail_colour(), btn.background()
        results.append((f"free space, warning, {state}", contrast(fg, bg), contrast(c.warning, bg)))
    btn.setAttribute(Qt.WA_UnderMouse, False)
    btn.set_menu_open(False)
    behind = bar.background()
    link = bar.clear_button.text_colour()
    pal_link = bar.palette().color(QPalette.Link)
    results.append(("Clear link on the window", contrast(link, behind), contrast(pal_link, behind)))
    results.append(("muted 'Save to' and hint", contrast(c.muted, behind), contrast(c.muted, behind)))
    root.close()
    root.deleteLater()

    root, bar = build("nospace-staging")
    root.resize(1300, 200)
    root.show()
    pump(0.05)
    chip = bar.problem_chip
    tint = chip.background()
    text = chip.text.palette().color(QPalette.WindowText)
    results.append(("problem text on its tint", contrast(text, tint), contrast(text, tint)))
    link = bar.picker.settings_button.text_colour()
    results.append(("settings link on the tint", contrast(link, tint), contrast(pal_link, tint)))
    for name, ours, raw in results:
        print(f"  contrast {theme:5} {name:34} {ours:4.2f}:1  (raw colour {raw:4.2f}:1)")
        expect(ours >= 4.5, f"{theme}: {name} only {ours:.2f}:1")
    root.close()
    root.deleteLater()


def render_missing(theme, width):
    real_mounted = places._is_mounted
    places._is_mounted = lambda path: not str(path).startswith(MEDIA)
    try:
        return render_state_custom("drive-missing", theme, width, MEDIA_TV, [SAMPLE], {})
    finally:
        places._is_mounted = real_mounted


def render_state_custom(state, theme, width, dest, entries, sizes, jobs=1):
    STATES[state] = (dest, entries, sizes, True, jobs)
    try:
        return render(state, theme, width)
    finally:
        del STATES[state]


def render_focus(theme, width):
    """The picker as it looks after tabbing to it."""
    root, bar = build("onefile")
    root.resize(width, 400)
    root.show()
    root.activateWindow()
    pump(0.05)
    bar.picker.button.clearFocus()       # it got focus when the window opened
    bar.picker.button.setFocus(Qt.TabFocusReason)
    assert bar.picker.button.hasFocus()
    path = snap(root, f"downloadbar-focus-{theme}-{width}", size=(width, height_for(root, width)))
    return root, bar, path


def render_focus_clear(theme, width):
    """The Clear link reached with Tab, in a selection that spans folders."""
    root, bar = build("multifolder")
    root.resize(width, 400)
    root.show()
    root.activateWindow()
    pump(0.05)
    focused = root.focusWidget()
    if focused is not None:
        focused.clearFocus()             # something got focus when the window opened
    bar.clear_button.setFocus(Qt.TabFocusReason)
    assert bar.clear_button.hasFocus()
    path = snap(root, f"downloadbar-focus-clear-{theme}-{width}", size=(width, height_for(root, width)))
    return root, bar, path


def render_focus_link(theme, width):
    """The warning's "Change preparation folder…" reached with Tab."""
    root, bar = build("nospace-staging")
    root.resize(width, 400)
    root.show()
    root.activateWindow()
    pump(0.05)
    focused = root.focusWidget()
    if focused is not None:
        focused.clearFocus()
    bar.picker.settings_button.setFocus(Qt.TabFocusReason)
    assert bar.picker.settings_button.hasFocus()
    path = snap(root, f"downloadbar-focus-link-{theme}-{width}", size=(width, height_for(root, width)))
    return root, bar, path


def render_hover(theme, width):
    """The picker under the pointer (WA_UnderMouse is what underMouse() reads)."""
    root, bar = build("media")
    root.resize(width, 400)
    root.show()
    pump(0.05)
    bar.picker.button.setAttribute(Qt.WA_UnderMouse, True)
    path = snap(root, f"downloadbar-hover-{theme}-{width}", size=(width, height_for(root, width)))
    return root, bar, path


def run_checked(fn, *args):
    try:
        return fn(*args)
    except AssertionError as exc:
        import traceback
        where = traceback.extract_tb(exc.__traceback__)[-1]
        PROBLEMS.append(f"{fn.__name__} (line {where.lineno}: {where.line}): {exc}")
        return None


run_checked(check_api)
keep = []
for theme in ("dark", "light"):
    set_theme(theme)
    run_checked(check_contrast, theme)
    for width in WIDTHS:
        for state in STATES:
            root, bar, path = render(state, theme, width)
            keep.append(root)
            print(path)
        root, bar, path = render_missing(theme, width)
        keep.append(root)
        print(path)
        root, bar, path = render_menu(theme, width)
        keep.append(root)
        print(path)
    for extra in (render_focus, render_focus_clear, render_focus_link, render_hover):
        root, bar, path = extra(theme, 1300)
        keep.append(root)
        print(path)
    for r in keep:
        r.close()
        r.deleteLater()
    keep.clear()
    pump(0.05)
for width in SQUEEZED:
    for state in STATES:
        squeeze(state, width)
for state in STATES:
    force(state, FORCED)

# A live switch from dark to light: everything repaints in the new colours.
set_theme("dark")
root, bar = build("nospace-staging")
root.resize(900, 400)
root.show()
pump(0.1)
set_theme("light")
pump(0.2)
print(snap(root, "downloadbar-switched-light-900", size=(900, height_for(root, 900))))
img = root.grab().toImage()
btn = bar.download_button
centre = btn.mapTo(root, btn.rect().topLeft()) + QPoint(8, btn.height() // 2)
got = img.pixelColor(centre)
want = colors().disabled_fill
expect(max(abs(got.red() - want.red()), abs(got.green() - want.green()), abs(got.blue() - want.blue())) <= 3,
       f"disabled Download after the switch is {got.name()}, want {want.name()}")
expect(contrast(want, bar.background()) > 1.1, "disabled Download keeps its shape on the window")
tint = bar.problem_chip.background()
chip_px = img.pixelColor(bar.problem_chip.mapTo(root, QPoint(3, bar.problem_chip.height() // 2)))
expect(max(abs(chip_px.red() - tint.red()), abs(chip_px.green() - tint.green()),
           abs(chip_px.blue() - tint.blue())) <= 3,
       f"the warning's tint after the switch is {chip_px.name()}, want {tint.name()}")
root.close()
root.deleteLater()
pump(0.05)

print("bar heights (px):")
for state in [*STATES, "drive-missing"]:
    row = [f"{HEIGHTS[(state, t, w)]:3}" for t in ("dark", "light") for w in WIDTHS]
    print(f"  {state:22} dark {'/'.join(map(str, WIDTHS))}: {' '.join(row[:3])}   light: {' '.join(row[3:])}")
heights = set(HEIGHTS.values())
expect(len(heights) == 1, f"the bar's height changes between states: {sorted(heights)}")

if QT_MESSAGES:
    PROBLEMS.extend(f"Qt: {m}" for m in QT_MESSAGES)
print("problems:", "none" if not PROBLEMS else "")
for p in PROBLEMS:
    print("  ", p)
sys.exit(1 if PROBLEMS else 0)
