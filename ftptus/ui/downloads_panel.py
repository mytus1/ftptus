"""The Transfers panel: a compact, sortable list with one row per download
or upload.

Rows
    A QTreeView over DownloadsModel (a QAbstractTableModel, through a
    QSortFilterProxyModel), one single-line row per transfer:
    Name · Status · Progress · Size · Speed · Time left · To.
    By default the rows follow the queue order (``manager.jobs``): the order
    waiting transfers start in.  A new one joins the end, so the transfer
    running now sits above the ones waiting for it.  Clicking a column title
    sorts by that column's underlying value (phase order, fraction, bytes,
    rate, seconds), again to reverse, and a third time goes back to the
    queue order (also "Queue order" in the titles' right-click menu).
    Columns can be resized, and hidden from that menu; header_state() /
    restore_header_state() let the window remember all of that.

Queue order
    The person chooses what goes next: "Move to top", "Move up", "Move down"
    and "Move to bottom" in the right-click menu (Ctrl+Home, Ctrl+Up,
    Ctrl+Down, Ctrl+End in the list) move the selected rows as one block, and
    the selected rows can be dragged to a new place (an insertion line shows
    where they will go; the list scrolls near its edges).  Moving while the
    list is sorted by a column first shows the queue order again, so the
    result is in view; dragging while it is sorted is refused with a hint
    (the rows would jump under the pointer).  The selection follows the
    moved rows, and "Waiting · next in line" follows at once.

    Each row's icon carries a small ↓ (download) or ↑ (upload).  The row
    under the pointer, and every selected row, shows its main action (Pause,
    Resume, Try again, Open folder, Show on the server) as a small button at
    its end; Space pauses or resumes the selection.

Wording
    ``card_state`` is the one place that turns a transfer into words, a bar
    and an action.  Finished, paused and failed rows name their direction
    (Downloaded / Uploaded, Paused · uploading, Couldn't download / Couldn't
    upload), and a download saved under another name shows that name.  ``row_state`` splits its line into the columns, and the
    details dialog shows it whole (``job_state``), so the two can never
    disagree.

Colours
    Every text colour in a row is checked against the fill actually behind
    it (plain, under the pointer, selected) and nudged toward the text colour
    until it reads at 4.5:1 (``ink``).  The answers are cached, so painting
    stays cheap.

Removing
    Taking something that isn't finished off the list first only hides it
    (pausing it if it was going) and offers "Removed “X” · Undo" in the
    header for a few seconds; only then is it removed for real
    (``manager.remove``).  ``commit_pending_removals()`` does that at once:
    the window calls it before quitting.

Start later
    Whenever no time is set (on an empty list too, so the time can be
    picked before anything is added), the header offers "Start later…",
    which asks for a time (ScheduleDialog) and hands it to
    ``manager.schedule_start``.  Once a time is set, the header says
    "Starts at 23:00 (in 4 h)" with "Start now" and "Change…" (following
    the clock; an empty list too, so it's clear what is added will wait),
    and the waiting rows say "Waiting · starts at 23:00".  ``ask_time`` is
    replaceable, so tests never open the dialog.

Speed
    The manager emits ``job_changed`` for every running transfer once a
    second (about four times a second while moving to a drive).  Only that
    row's state is worked out again, and only if it really changed does the
    model emit dataChanged, for that one row: no resets, no layout work, the
    selection and scroll position stay put.  The header summary is coalesced
    into one update per event-loop pass.  Smooth with 1,000 rows.
"""
from __future__ import annotations

import base64
import os
import posixpath
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from PySide6.QtCore import (
    QAbstractItemModel, QByteArray, QDataStream, QEvent, QItemSelectionModel, QMimeDatabase,
    QModelIndex, QObject, QPoint, QPointF, QRect, QRectF, QSignalBlocker, QSize,
    QSortFilterProxyModel, Qt, QTimer, QUrl, Signal,
)
from PySide6.QtGui import (
    QAccessible, QAccessibleEvent, QColor, QCursor, QDesktopServices, QFont, QFontMetrics,
    QGuiApplication, QIcon, QKeySequence, QPainter, QPainterPath, QPalette, QPen, QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QDialog, QFrame, QHBoxLayout, QHeaderView, QMenu,
    QSizePolicy, QStackedWidget, QStyledItemDelegate, QToolTip, QTreeView, QVBoxLayout, QWidget,
)

from .. import APP_TITLE, fsinfo, places
from ..humanize import friendly_eta, friendly_size, friendly_speed
from ..jobs import (
    Job, JobManager, Phase, is_scheduled_reason, job_files, moved_before, moved_order,
    start_words,
)
from ..messages import friendly_job_error
from ..validation import has_control_chars, has_direction_override
from .keys import extra_delete_key, set_delete_shortcut, shown
from .schedule_dialog import ScheduleDialog, in_words
from .theme import (
    RADIUS_SM, Colors, L, M, S, XS, colors, contrast, font, list_row_height, mix, set_role,
)
from .widgets import (
    OWN_HIGHLIGHT, Card, ElidedLabel, IconButton, icon, label, let_go, paint_entry_icon,
    plain_tooltip,
)

WAITING = (Phase.QUEUED, Phase.SIZING)
PAUSED_LOOK = (Phase.PAUSED, Phase.CANCELLED)       # "Stopped" is shown as Paused
GOING = (Phase.QUEUED, Phase.SIZING, Phase.DOWNLOADING, Phase.MOVING)   # running or waiting
FINISHED = (Phase.DONE, Phase.FAILED)               # removed at once, no Undo needed
SEP = " · "
UNDO_MS = 8000              # how long "Removed … · Undo" stays
SCHEDULE_TICK_MS = 15_000   # "Starts at 23:00 (in 4 h)" follows the clock this often
CLOCK_ICON = ("chronometer", "appointment-new", "clock")

# A transfer's main action (first in its menu, the button at the row's end,
# and the details' footer): key -> (text, icon names, tooltip).  The
# tooltips here are the general ones; action_tip() words them for one
# download or upload, or several.
ACTIONS: dict[str, tuple[str, tuple[str, ...], str]] = {
    "pause": ("Pause", ("media-playback-pause",),
              "Pause it. You can carry on later."),
    "resume": ("Resume", ("media-playback-start",),
               "Carry on from where it left off."),
    "retry": ("Try again", ("view-refresh",),
              "Try it again."),
    "open": ("Open folder", ("folder-open", "document-open-folder"),
             "Open the folder it was saved in."),
    "show": ("Show on the server", ("document-open-remote", "folder-remote", "network-server"),
             "Show it in the server's list of files."),
}


# Moving transfers in the queue (the right-click menu, Ctrl + a key in the
# list): where -> (text, icon names, shortcut).
MOVE_ACTIONS: dict[str, tuple[str, tuple[str, ...], str]] = {
    "top": ("Move to top", ("go-top",), "Ctrl+Home"),
    "up": ("Move up", ("go-up",), "Ctrl+Up"),
    "down": ("Move down", ("go-down",), "Ctrl+Down"),
    "bottom": ("Move to bottom", ("go-bottom",), "Ctrl+End"),
}


def move_tip(where: str, jobs: Iterable[Job] | Job = (), can: bool = True) -> str:
    """A Move item's tooltip, for one transfer or several: what it does, or
    (when it can't) why not."""
    jobs = [jobs] if isinstance(jobs, Job) else list(jobs)
    many = len(jobs) > 1
    it = "them" if many else "it"
    if not can:
        top = where in ("top", "up")
        return (f"{'They are' if many else 'It is'} already at the "
                f"{'top' if top else 'bottom'} of the list.")
    what = f"these {noun(jobs)}s" if many else f"this {noun(jobs) if jobs else 'transfer'}"
    if where == "top":
        return f"Put {what} first in line. Waiting transfers start from the top of the list."
    if where == "bottom":
        return f"Put {what} last in line, after everything else on the list."
    return f"Move {it} one place {where} the list. Waiting transfers start from the top."


def noun(jobs: Iterable[Job]) -> str:
    """'download', 'upload' or 'transfer' for these jobs (one word, singular)."""
    kinds = {"upload" if j.is_upload else "download" for j in jobs}
    return kinds.pop() if len(kinds) == 1 else "transfer"


def action_tip(key: str, jobs: Iterable[Job] | Job = ()) -> str:
    """The tooltip of an action for one transfer or several, in plain words:
    'Pause this upload. You can carry on later.'"""
    jobs = [jobs] if isinstance(jobs, Job) else list(jobs)
    many = len(jobs) > 1
    what = noun(jobs) if jobs else "transfer"
    this = f"these {what}s" if many else f"this {what}"
    if key == "pause":
        return f"Pause {this}. You can carry on later."
    if key == "resume":
        return "Carry on from where they left off." if many else "Carry on from where it left off."
    if key == "retry":
        return f"Try {this} again."
    if key == "show":
        if jobs and all(j.is_upload for j in jobs):
            return "Show where it went, in the server's list of files."
        return "Show where it is, in the server's list of files."
    return ACTIONS.get(key, ("", (), ""))[2]


# ---- wording (exact, see DESIGN.md "Round 2 — Downloads wording") ----------
def amount(done: int, total: int) -> str:
    """'2.4 of 6.2 GB'; '731 MB of 6.2 GB' when the units differ; '0 of 6.2 GB'."""
    total_s = friendly_size(total)
    if done <= 0:
        return f"0 of {total_s}"
    done_s = friendly_size(done)
    number, _, unit = done_s.rpartition(" ")
    return f"{number} of {total_s}" if unit == total_s.rpartition(" ")[2] else f"{done_s} of {total_s}"


def ordinal(n: int) -> str:
    """1st, 2nd, 3rd, 4th … 11th, 12th, 13th … 21st, 22nd."""
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def place_in_line(position: int) -> str:
    """'next in line', '2nd in line', '3rd in line' …"""
    return "next in line" if position == 1 else f"{ordinal(position)} in line"


def queue_positions(jobs: Iterable[Job]) -> dict[str, int]:
    """Each waiting download's place in line (1 = next), in queue order.

    Only downloads that will start as soon as a slot frees count: one waiting
    for its drive to be plugged in (``waiting_reason``) is not in the line.
    """
    out: dict[str, int] = {}
    for job in jobs:
        if job.phase is Phase.QUEUED and not job.waiting_reason:
            out[job.id] = len(out) + 1
    return out


def lower_first(headline: str, keep: Iterable[str] = ()) -> str:
    """'The server didn't accept the login' → 'the server didn't accept the login'.

    Names stay as they are: a drive name in `keep` ('Media isn't plugged in')
    and words that aren't plain capitalised words ('SSH', 'KWallet').
    """
    if not headline:
        return headline
    if any(name and headline.startswith(name) for name in keep):
        return headline
    first = headline.split(" ", 1)[0]
    if any(ch.isupper() for ch in first[1:]):
        return headline
    return headline[0].lower() + headline[1:]


def drive_word(place: places.Place) -> str:
    """'Media' for a separate drive, else the folder's own name."""
    return place.drive if place.drive != "This computer" else place.title


def describe_place(path: str) -> places.Place:
    """places.describe, never raising (a bad path still gets a sensible name)."""
    try:
        return places.describe(path)
    except Exception:  # noqa: BLE001 - a name to show is better than a crash
        p = Path(path)
        return places.Place(path=str(p), label=p.name or str(p), drive="This computer",
                            kind="folder", free=0, needs_staging=False)


def _drive_names(job: Job, place: places.Place | None) -> set[str]:
    """Proper names a failure headline may start with ('Media isn't plugged in').

    For an upload that is the drive the item is sent from (its destination
    is a folder on the server, never looked up on this computer)."""
    if job.is_upload:
        root = places.drive_root(job.local_source) if job.local_source else None
        return {os.path.basename(root)} if root else set()
    names = {place.drive} - {"This computer"} if place is not None else set()
    root = places.drive_root(job.destination)
    if root:
        names.add(os.path.basename(root))
    return names


@dataclass(frozen=True)
class CardState:
    """A transfer's wording, bar and main action, derived from a Job: the list
    splits it into columns (RowState), Details shows it whole.  Equal states
    draw the same."""
    phase: Phase
    lead: str                    # the status words: "Downloading", "Uploaded", "Paused"…
    rest: str = ""               # the details after them: " · 2.4 of 6.2 GB · …"
    lead_tone: str = "text"      # text | muted | success | warning | danger
    rest_tone: str = "muted"
    advice: str = ""             # second line, failures only
    bar: float | None = 0.0      # 0..1, or None for the sweeping "working on it"
    bar_tone: str = "muted"
    action: str = ""             # a key of ACTIONS, or "" for none
    badge: str = ""              # done | failed | paused (a summary of the state)

    @property
    def line(self) -> str:
        return self.lead + self.rest


def card_state(job: Job, position: int = 0, place: places.Place | None = None,
               move_eta: float | None = None) -> CardState:
    """The wording, bar and main action for `job` (a download or an upload).

    position: its place in line while waiting (see queue_positions; 0 = not known).
    place: where a download goes (describe_place(job.destination)); unused
    for an upload, whose destination is a folder on the server.
    move_eta: seconds left while moving to its drive, once the speed is known.
    """
    phase = job.phase
    upload = job.is_upload
    total, done = max(0, job.total_bytes or 0), max(0, job.done_bytes or 0)
    frac = min(1.0, done / total) if total else 0.0
    if upload and phase is Phase.MOVING:          # never happens: uploads aren't moved
        phase = Phase.DOWNLOADING

    if phase is Phase.QUEUED:
        if is_scheduled_reason(job.waiting_reason):   # "Starts at 23:00": the set time
            return CardState(phase, "Waiting", SEP + lower_first(job.waiting_reason),
                             lead_tone="muted", bar=frac, bar_tone="muted", action="pause")
        if job.waiting_reason:                    # e.g. "Waiting for Media to be plugged in"
            return CardState(phase, job.waiting_reason, lead_tone="warning",
                             bar=frac, bar_tone="muted", action="pause")
        if position > 0:
            return CardState(phase, "Waiting", SEP + place_in_line(position), lead_tone="muted",
                             bar=frac, bar_tone="muted", action="pause")
        return CardState(phase, "Waiting to start", lead_tone="muted",
                         bar=frac, bar_tone="muted", action="pause")

    if phase is Phase.SIZING:
        return CardState(phase, "Getting ready…", lead_tone="muted", bar=None, bar_tone="accent",
                         action="pause")

    if phase is Phase.DOWNLOADING:
        size = amount(done, total) if total else (f"{friendly_size(done)} so far" if done else "")
        parts = (size, friendly_speed(job.speed), friendly_eta(job.eta) if total else "")
        return CardState(phase, "Uploading" if upload else "Downloading",
                         "".join(SEP + p for p in parts if p),
                         bar=frac if total else None, bar_tone="accent", action="pause")

    if phase is Phase.MOVING:
        pct = job.percent
        where = drive_word(place or describe_place(job.destination))
        parts = (f"{pct:.0f}%", friendly_eta(move_eta)) if pct is not None else ()
        return CardState(phase, f"Moving to {where}", "".join(SEP + p for p in parts if p),
                         bar=pct / 100 if pct is not None else None, bar_tone="accent")

    # Finished, paused and failed transfers say which way they went, so a
    # mixed list reads at a glance: Downloaded / Uploaded, Couldn't download /
    # Couldn't upload ("Paused" rows add it in the list: paused_direction).
    if phase is Phase.DONE:
        size = total or done
        return CardState(phase, "Uploaded" if upload else "Downloaded",
                         f"{SEP}{friendly_size(size)}" if size else "",
                         lead_tone="success", bar=1.0, bar_tone="success",
                         action="show" if upload else "open", badge="done")

    if phase in PAUSED_LOOK:
        got = amount(done, total) if done and total else (friendly_size(done) if done else "")
        verb = "uploaded" if upload else "downloaded"
        return CardState(phase, "Paused", f"{SEP}{got} {verb}" if got else "",
                         bar=frac, bar_tone="muted", action="resume", badge="paused")

    # FAILED.  A tiny red nub even at 0%, so the bar reads as "stopped here".
    headline, advice = friendly_job_error(job)
    if not upload:
        place = place or describe_place(job.destination)
    return CardState(phase, "Couldn't upload" if upload else "Couldn't download",
                     SEP + lower_first(headline, _drive_names(job, place)),
                     lead_tone="danger", rest_tone="text", advice=advice,
                     bar=max(frac, 0.001), bar_tone="danger", action="retry", badge="failed")


# ---- time left while moving to a drive ------------------------------------
class MoveMeter:
    """Smoothed move speed from (bytes moved, time) readings.

    The mover reports every few megabytes, so readings closer together than
    a second are folded into the next window; the speed is an exponential
    average of those windows, and a time left is offered only after a couple
    of seconds of moving (before that it would jump around).
    """

    WINDOW = 1.0       # seconds per speed sample
    WARMUP = 2.0       # seconds of moving before a time left is shown
    ALPHA = 0.35

    def __init__(self) -> None:
        self._start: float | None = None
        self._t = 0.0
        self._bytes = 0
        self.rate = 0.0

    def update(self, done: int, now: float) -> None:
        if self._start is None or done < self._bytes or now < self._t:   # first, or started over
            self._start, self._t, self._bytes, self.rate = now, now, done, 0.0
            return
        elapsed = now - self._t
        if elapsed < self.WINDOW:
            return
        sample = (done - self._bytes) / elapsed
        self.rate = sample if self.rate <= 0 else self.ALPHA * sample + (1 - self.ALPHA) * self.rate
        self._t, self._bytes = now, done

    def eta(self, done: int, total: int) -> float | None:
        if (self._start is None or self._t - self._start < self.WARMUP
                or self.rate <= 0 or total <= 0 or done >= total):
            return None
        return (total - done) / self.rate


_MOVE_METERS: dict[str, MoveMeter] = {}
_clock = time.monotonic          # replaceable in previews


def move_eta(job: Job, now: float | None = None) -> float | None:
    """Seconds left moving `job` to its drive, or None until that is known.

    Shared by the cards and Details: every reading feeds one meter per
    download, so both show the same time left.
    """
    if job.phase is not Phase.MOVING:
        _MOVE_METERS.pop(job.id, None)
        return None
    meter = _MOVE_METERS.setdefault(job.id, MoveMeter())
    meter.update(max(0, job.move_done), _clock() if now is None else now)
    return meter.eta(job.move_done, job.move_total)


def forget_move(job_id: str) -> None:
    _MOVE_METERS.pop(job_id, None)


def job_state(job: Job, manager: JobManager | None = None,
              place: places.Place | None = None) -> CardState:
    """card_state with its place in line and time left filled in."""
    position = queue_positions(manager.jobs).get(job.id, 0) if manager is not None else 0
    return card_state(job, position, place, move_eta(job))


def status_text(job: Job, manager: JobManager | None = None) -> str:
    """The one-line status, for anything else that must agree with the panel."""
    return job_state(job, manager).line


def summary_parts(jobs: list[Job], place_for=describe_place) -> list[tuple[str, int]]:
    """The summary's parts with their importance (0 = keep longest when short of room):
    '1 downloading · 1 uploading · 41.5 MB/s · 1 moving to Media · 2 waiting'."""
    running = [j for j in jobs if j.phase is Phase.DOWNLOADING]
    downloading = sum(1 for j in running if not j.is_upload)
    uploading = len(running) - downloading
    moving = [j for j in jobs if j.phase is Phase.MOVING and not j.is_upload]
    count = lambda *ph: sum(1 for j in jobs if j.phase in ph)  # noqa: E731
    waiting, failed = count(*WAITING), count(Phase.FAILED)
    parts: list[tuple[str, int]] = []
    if downloading:
        parts.append((f"{downloading} downloading", 0))
    if uploading:
        parts.append((f"{uploading} uploading", 0))
    if running:                                    # every running transfer together
        parts.append((friendly_speed(sum(j.speed or 0 for j in running)), 1))
    if moving:
        drives = {drive_word(place_for(j.destination)) for j in moving}
        parts.append((f"{len(moving)} moving" + (f" to {drives.pop()}" if len(drives) == 1 else ""), 2))
    if waiting:
        parts.append((f"{waiting} waiting", 3))
    if not parts:                                  # nothing under way
        paused, done = count(*PAUSED_LOOK), count(Phase.DONE)
        if paused:
            parts.append((f"{paused} paused", 1))
        if done:
            parts.append(("All done" if done == len(jobs) else f"{done} done", 1))
    if failed:
        parts.append((f"{failed} couldn't finish", 0))
    return [(text, rank) for text, rank in parts if text]


def summary_for(jobs: list[Job], place_for=describe_place) -> str:
    """'1 downloading · 1 uploading · 41.5 MB/s · 1 moving to Media · 2 waiting ·
    1 couldn't finish'."""
    return SEP.join(text for text, _rank in summary_parts(jobs, place_for))


def fit_parts(parts: list[tuple[str, int]], fits) -> str:
    """Join `parts`, leaving out the least important ones until `fits(text)`."""
    keep = list(parts)
    while len(keep) > 1 and not fits(SEP.join(t for t, _ in keep)):
        least = max(range(len(keep)), key=lambda i: (keep[i][1], i))
        keep.pop(least)
    return SEP.join(t for t, _ in keep)


def tone_colour(c: Colors, name: str) -> QColor:
    """A text colour for a status tone, readable on either theme."""
    colour = {"text": c.text, "muted": c.muted, "success": c.success,
              "danger": c.danger, "warning": c.warning, "accent": c.accent}.get(name, c.text)
    if name in ("success", "warning") and not c.is_dark:
        colour = mix(colour, c.text, 0.3)   # status greens/oranges: readable on white
    return colour


READABLE = 4.5           # WCAG AA contrast for normal-size text


def readable(colour: QColor, background: QColor, toward: QColor,
             target: float = READABLE) -> QColor:
    """`colour`, blended toward `toward` (the text colour) just enough to read
    on `background` at `target`:1.  The rule the download bar's readable()
    follows, kept here so the list never depends on that module."""
    for step in range(11):
        out = mix(colour, toward, step / 10)
        if contrast(out, background) >= target:
            return out
    return QColor(toward)


_INKS: dict[tuple[int, int, int], QColor] = {}


def ink(c: Colors, tone: str, fill: QColor) -> QColor:
    """The colour for `tone` text drawn on `fill` (the row's real background:
    plain, under the pointer or selected): tone_colour, nudged toward the
    text colour until it reads at 4.5:1 there.  Cached: rows paint often."""
    base = tone_colour(c, tone)
    key = (base.rgba(), fill.rgba(), c.text.rgba())
    found = _INKS.get(key)
    if found is None:
        if len(_INKS) > 512:
            _INKS.clear()
        found = _INKS[key] = readable(base, fill, c.text)
    return found


_MIME: QMimeDatabase | None = None


def job_icon(job: Job) -> QIcon:
    """A folder, or the file type's icon guessed from its name (never its contents)."""
    global _MIME
    if job.is_dir:
        return icon("folder")
    _MIME = _MIME or QMimeDatabase()
    mt = _MIME.mimeTypeForFile(job.name, QMimeDatabase.MatchExtension)
    return icon(mt.iconName(), mt.genericIconName(), "text-x-generic")


def place_icon(place: places.Place) -> QIcon:
    if place.kind == "downloads":
        return icon("folder-download", "folder")
    if place.drive != "This computer":
        return icon("drive-removable-media", "drive-harddisk")
    if place.kind == "home":
        return icon("user-home", "folder")
    return icon("folder")


def open_in_file_manager(path: str) -> bool:
    """Show a folder in the desktop's file manager.  A file URL, never a
    command line, so no name can be read as an option.  False when it can't
    be: also on a drive that isn't answering, which Qt would wait for."""
    if fsinfo.not_answering(path) is not None:
        return False
    return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(path)))


def folder_for(job: Job, exists=fsinfo.is_folder) -> str:
    """The folder 'Open folder' shows: where a download was saved, else where
    it will go.  (Uploads aren't opened this way: "Show on the server".)"""
    parent = str(job.final_payload.parent)
    return parent if exists(parent) else job.destination


# ---- small painted pieces (no layout work when they change) ----------------
class TextLine(QWidget):
    """One line of text whose changes never trigger a re-layout.

    Fixed height, any width; draws `lead` in its tone and `rest` after it in
    its own (muted by default).  Elides the rest first, then the lead;
    hovering shows everything when it doesn't fit.
    """

    def __init__(self, kind: str = "body", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFont(font(kind))
        self._lead = self._rest = ""
        self._lead_tone, self._rest_tone = "text", "muted"
        self.setFixedHeight(self.fontMetrics().height() + 2)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)

    def set_parts(self, lead: str, rest: str = "", lead_tone: str = "text",
                  rest_tone: str = "muted") -> None:
        new = (lead, rest, lead_tone, rest_tone)
        if new == (self._lead, self._rest, self._lead_tone, self._rest_tone):
            return
        self._lead, self._rest, self._lead_tone, self._rest_tone = new
        self.setAccessibleName(self.text())
        self.update()

    def text(self) -> str:
        return self._lead + self._rest

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.fontMetrics().horizontalAdvance(self.text()), self.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(0, self.height())

    def _fits(self) -> bool:
        return self.sizeHint().width() <= self.width()

    def event(self, ev) -> bool:
        if ev.type() == QEvent.ToolTip:
            if self._fits() or not self.text():
                QToolTip.hideText()
            else:
                QToolTip.showText(ev.globalPos(), plain_tooltip(self.text()), self)
            return True
        return super().event(ev)

    def paintEvent(self, _event) -> None:  # noqa: N802
        if not (self._lead or self._rest):
            return
        c = colors(self.palette())
        p = QPainter(self)
        fm = self.fontMetrics()
        base = (self.height() - fm.height()) / 2 + fm.ascent()
        right = self.width()
        lead_w = fm.horizontalAdvance(self._lead)
        if lead_w > right:
            lead, rest = fm.elidedText(self._lead, Qt.ElideRight, right), ""
        else:
            lead = self._lead
            rest = fm.elidedText(self._rest, Qt.ElideRight, right - lead_w) if self._rest else ""
        p.setPen(tone_colour(c, self._lead_tone))
        p.drawText(QPointF(0, base), lead)
        if rest:
            p.setPen(tone_colour(c, self._rest_tone))
            p.drawText(QPointF(lead_w, base), rest)
        p.end()


class SummaryLine(TextLine):
    """The header summary.  Short of room, it leaves out the least important
    parts ('2 waiting') before eliding, so '1 couldn't finish' stays in view;
    hovering shows it all."""

    resized = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("body", parent)
        self._parts: list[tuple[str, int]] = []

    def set_summary(self, parts: list[tuple[str, int]]) -> None:
        if parts != self._parts:
            self._parts = list(parts)
            self.set_parts(SEP.join(t for t, _ in parts), lead_tone="muted")

    def shown_text(self) -> str:
        fm, width = self.fontMetrics(), self.width()
        return fit_parts(self._parts, lambda text: fm.horizontalAdvance(text) <= width)

    def essential_width(self) -> int:
        """The room the parts that matter most need (what is under way, what
        couldn't finish; else the first part)."""
        keep = [t for t, rank in self._parts if rank == 0] or [t for t, _ in self._parts[:1]]
        return self.fontMetrics().horizontalAdvance(SEP.join(keep)) if keep else 0

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.resized.emit()

    def paintEvent(self, _event) -> None:  # noqa: N802
        if not self._parts:
            return
        p = QPainter(self)
        fm = self.fontMetrics()
        p.setPen(tone_colour(colors(self.palette()), "muted"))
        text = fm.elidedText(self.shown_text(), Qt.ElideRight, self.width())
        p.drawText(QPointF(0, (self.height() - fm.height()) / 2 + fm.ascent()), text)
        p.end()


class Glyph(QWidget):
    """A theme icon painted at paint time, so it follows a live theme switch."""

    def __init__(self, size: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._icon = QIcon()
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def set_icon(self, icon_: QIcon) -> None:
        self._icon = icon_
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt naming
        p = QPainter(self)
        self._icon.paint(p, self.rect(), Qt.AlignCenter)
        p.end()


class EmptyLine(QWidget):
    """The empty state: one compact line, so the panes above keep the room."""

    TEXT = "No transfers yet — tick files above, then press Download or Upload."

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAccessibleName(self.TEXT)
        self.glyph = Glyph(16)
        self.glyph.set_icon(icon("folder-sync", "folder-download", "download"))
        self.message = ElidedLabel(self.TEXT, mode=Qt.ElideRight)
        self.message.setFont(font("body"))
        set_role(self.message, "muted")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(M, 2, M, 2)
        lay.setSpacing(S)
        lay.addWidget(self.glyph, 0, Qt.AlignVCenter)
        lay.addWidget(self.message, 1, Qt.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def text(self) -> str:
        return self.message.fullText()


_KEYBOARD_REASONS = (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason)


class LinkButton(QAbstractButton):
    """A small text button drawn as a link ("Undo"): readable on the fill
    behind it, underlined under the pointer, and with the 2 px focus ring
    when the keyboard reaches it.  Space or Enter presses it."""

    def __init__(self, text: str, tip: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setText(text)
        self.setAccessibleName(text)
        if tip:
            self.setToolTip(tip)
        self.setFont(font("strong"))
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_Hover)
        self._kb_focus = False
        self.background: QColor | None = None     # the fill it sits on (None: the window)

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = self.fontMetrics()
        return QSize(fm.horizontalAdvance(self.text()) + 2 * S, fm.height() + 6)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def focusInEvent(self, event) -> None:  # noqa: N802
        self._kb_focus = event.reason() in _KEYBOARD_REASONS
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._kb_focus = False
        super().focusOutEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not event.modifiers():
            self.animateClick()
            event.accept()
            return
        super().keyPressEvent(event)

    def link_colour(self) -> QColor:
        c = colors(self.palette())
        back = self.background if self.background is not None else c.window
        return readable(self.palette().color(QPalette.Link), back, c.text)

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = colors(self.palette())
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.isDown() or self.underMouse():
            back = self.background if self.background is not None else c.window
            p.setPen(Qt.NoPen)
            p.setBrush(mix(back, c.text, 0.16 if self.isDown() else 0.09))
            p.drawRoundedRect(r, RADIUS_SM - 2, RADIUS_SM - 2)
        if self._kb_focus and self.hasFocus():
            p.setPen(QPen(c.focus, 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), RADIUS_SM - 2, RADIUS_SM - 2)
        f = QFont(self.font())
        f.setUnderline(True)                  # always looks like something to click
        p.setFont(f)
        p.setPen(self.link_colour())
        p.drawText(self.rect(), Qt.AlignCenter | Qt.TextSingleLine, self.text())
        p.end()


class NoticeText(QWidget):
    """'Removed “holiday.mkv”': the name shortened in the middle to fit, the
    words around it always whole; hovering shows it all."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFont(font("body"))
        self._before = self._name = self._after = ""
        self.tip = ""                 # what the notice means (its tooltip)
        self.setFixedHeight(self.fontMetrics().height() + 2)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

    def set_parts(self, before: str, name: str = "", after: str = "") -> None:
        self._before, self._name, self._after = before, name, after
        self.setAccessibleName(self.text())
        self.updateGeometry()
        self.update()

    def text(self) -> str:
        return self._before + self._name + self._after

    def shown_text(self) -> str:
        """What fits: the name shortened in the middle first."""
        fm, width = self.fontMetrics(), self.width()
        if fm.horizontalAdvance(self.text()) <= width:
            return self.text()
        room = width - fm.horizontalAdvance(self._before + self._after)
        if self._name and room >= fm.horizontalAdvance("M…M"):
            return self._before + fm.elidedText(self._name, Qt.ElideMiddle, room) + self._after
        return fm.elidedText(self.text(), Qt.ElideRight, width)

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = self.fontMetrics()
        cap = fm.horizontalAdvance(self._before + self._after) + 24 * fm.averageCharWidth()
        return QSize(min(fm.horizontalAdvance(self.text()), cap) + 2, self.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        fm = self.fontMetrics()
        return QSize(min(fm.horizontalAdvance(self.text()),
                         fm.horizontalAdvance(self._before + "M…M" + self._after)) + 2,
                     self.height())

    def event(self, ev) -> bool:
        if ev.type() == QEvent.ToolTip and self.text() and self.shown_text() != self.text():
            # Shortened: the whole name first, then what the notice means.
            whole = self.text() + (f"\n{self.tip}" if self.tip else "")
            QToolTip.showText(ev.globalPos(), plain_tooltip(whole), self)
            return True
        return super().event(ev)      # whole: the notice's own tooltip shows

    def paintEvent(self, _event) -> None:  # noqa: N802
        text = self.shown_text()
        if not text:
            return
        p = QPainter(self)
        fm = self.fontMetrics()
        p.setPen(colors(self.palette()).text)
        p.drawText(QPointF(0, (self.height() - fm.height()) / 2 + fm.ascent()), text)
        p.end()


class UndoNotice(QFrame):
    """'Removed “holiday.mkv” · Undo' (or 'Removed 3 transfers · Undo'): one
    slim line in the panel's header while a removal can still be undone."""

    undo_clicked = Signal()
    hovered = Signal(bool)            # the pointer came in (True) or left

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        set_role(self, "note")
        self.setAccessibleName("Removed from the list")
        self.message = NoticeText()   # ends with " ·" before Undo
        self.undo_button = LinkButton("Undo")
        self.undo_button.clicked.connect(self.undo_clicked)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(S, 0, 2, 0)
        lay.setSpacing(0)
        lay.addWidget(self.message, 1, Qt.AlignVCenter)
        lay.addWidget(self.undo_button, 0, Qt.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.setFixedHeight(self.undo_button.sizeHint().height() + 2)
        self._sync_background()
        self.hide()

    def set_removed(self, names: list[str], tip: str) -> None:
        """Say what was taken off the list: one name, or how many."""
        if len(names) == 1:
            self.message.set_parts("Removed “", names[0], "” ·")
        else:
            self.message.set_parts(f"Removed {len(names)} transfers ·")
        self.message.tip = tip
        plain = plain_tooltip(tip)
        self.setToolTip(plain)
        self.undo_button.setToolTip(plain)
        self.undo_button.setAccessibleDescription(tip)
        self.setAccessibleDescription(self.text())

    def text(self) -> str:
        """The whole notice as words: 'Removed “holiday.mkv” · Undo'."""
        return f"{self.message.text()} {self.undo_button.text()}" if self.message.text() else ""

    def _sync_background(self) -> None:
        if hasattr(self, "undo_button"):          # polishing calls in before it exists
            self.undo_button.background = colors(self.palette()).accent_soft

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.PaletteChange:
            self._sync_background()
        super().changeEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802
        self.hovered.emit(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.hovered.emit(False)
        super().leaveEvent(event)


class ScheduleNotice(QFrame):
    """'(clock) Starts at 23:00 (in 4 h) · Start now  Change…': one slim
    line in the panel's header while a set time to start at is waiting.
    Short of room it leaves out '(in 4 h)' first (set_compact)."""

    start_now_clicked = Signal()
    change_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._words = self._until = ""        # "Starts at 23:00", " (in 4 h)"
        self._compact = False
        set_role(self, "note")
        self.setAccessibleName("Start at a set time")
        self.glyph = Glyph(16)
        self.glyph.set_icon(icon(*CLOCK_ICON))
        self.message = NoticeText()   # ends with " ·" before the links
        self.start_button = LinkButton(
            "Start now", "Start the waiting transfers now, without waiting for the set time.")
        self.start_button.clicked.connect(self.start_now_clicked)
        self.change_button = LinkButton("Change…", "Pick another time.")
        self.change_button.clicked.connect(self.change_clicked)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(S, 0, 2, 0)
        lay.setSpacing(0)
        lay.addWidget(self.glyph, 0, Qt.AlignVCenter)
        lay.addSpacing(XS + 2)
        lay.addWidget(self.message, 1, Qt.AlignVCenter)
        lay.addWidget(self.start_button, 0, Qt.AlignVCenter)
        lay.addWidget(self.change_button, 0, Qt.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.setFixedHeight(self.start_button.sizeHint().height() + 2)
        self._sync_background()
        self.hide()

    def set_text(self, words: str, until: str = "") -> None:
        """words: 'Starts at 23:00'; until: ' (in 4 h)', left out when compact."""
        if (words, until) == (self._words, self._until):
            return
        self._words, self._until = words, until
        self._show_words()
        self.message.tip = (f"{words}{until}. What is waiting starts then, if {APP_TITLE} "
                            "is open. Transfers already running carry on.")
        self.setToolTip(self.message.tip)
        self.setAccessibleDescription(f"{words}{until}")

    def _show_words(self) -> None:
        shown = self._words + ("" if self._compact else self._until)
        self.message.set_parts(f"{shown} ·" if shown else "")

    def is_compact(self) -> bool:
        return self._compact

    def set_compact(self, on: bool) -> None:
        if on != self._compact:
            self._compact = on
            self._show_words()

    def saved_width(self) -> int:
        """How many pixels leaving out '(in 4 h)' saves."""
        return self.message.fontMetrics().horizontalAdvance(self._until)

    def text(self) -> str:
        """The notice as shown, in words: 'Starts at 23:00 (in 4 h) · Start now Change…'."""
        if not self.message.text():
            return ""
        return f"{self.message.text()} {self.start_button.text()} {self.change_button.text()}"

    def _sync_background(self) -> None:
        if hasattr(self, "change_button"):        # polishing calls in before they exist
            back = colors(self.palette()).accent_soft
            self.start_button.background = self.change_button.background = back

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.PaletteChange:
            self._sync_background()
            if hasattr(self, "glyph"):                # the theme's own clock (light or dark)
                self.glyph.set_icon(icon(*CLOCK_ICON))
        super().changeEvent(event)


@dataclass
class PendingRemoval:
    """A transfer taken off the list that can still be put back."""
    job_id: str
    name: str                    # as shown
    resume: bool                 # it was going (and was paused for now): Undo carries on


# ---- one row ----------------------------------------------------------------
COLUMNS = ("Name", "Status", "Progress", "Size", "Speed", "Time left", "To")
COL_NAME, COL_STATUS, COL_PROGRESS, COL_SIZE, COL_SPEED, COL_ETA, COL_PLACE = range(len(COLUMNS))
_RIGHT_ALIGNED = (COL_SIZE, COL_SPEED)
_HIDEABLE = tuple(c for c in range(len(COLUMNS)) if c != COL_NAME)

JOB_ID_ROLE = Qt.UserRole + 1     # the row's job id
SORT_ROLE = Qt.UserRole + 2       # what the column sorts by (a number or a string)
_DISPLAY = Qt.DisplayRole.value
_ACCESSIBLE_TEXT = Qt.AccessibleTextRole.value
_TOOLTIP = Qt.ToolTipRole.value
_ALIGNMENT = Qt.TextAlignmentRole.value
_RIGHT = int((Qt.AlignRight | Qt.AlignVCenter).value)

# Status column order: under way first, then waiting, stopped, failed, done.
_STATUS_RANK = {
    Phase.DOWNLOADING: 0, Phase.MOVING: 1, Phase.SIZING: 2, Phase.QUEUED: 3,
    Phase.PAUSED: 4, Phase.CANCELLED: 4, Phase.FAILED: 5, Phase.DONE: 6,
}
_NOT_IN_LINE = 999_999            # waiting for a drive: after everyone in line
_NO_TIME = 1e12                   # no time left known: last when sorting by it


def percent_text(fraction: float) -> str:
    """'43%'; '100%' only once it really is complete."""
    return "100%" if fraction >= 1 else f"{min(99, round(fraction * 100))}%"


def short_eta(seconds: float | None) -> str:
    """friendly_eta for a column already titled 'Time left': 'about 2 min'."""
    text = friendly_eta(seconds)
    return text.removesuffix(" left")


@dataclass(frozen=True)
class RowState:
    """What one row shows, derived from a Job (via its CardState).  Equal
    states draw the same, so an unchanged tick costs no repaint."""
    card: CardState              # the full wording: Details and the row's tooltip
    status_rest: str = ""        # after card.lead in the Status column: " · next in line"
    percent: str = ""            # "43%" beside the bar ("" = no number)
    size: str = ""               # "2.4 of 6.2 GB", "6.2 GB"
    speed: str = ""              # "41.5 MB/s"
    eta: str = ""                # "about 2 min"
    status_key: float = 0.0
    progress_key: float = -1.0   # the fraction shown; -1 = not known
    size_key: float = -1.0       # bytes; -1 = not known
    speed_key: float = 0.0       # bytes per second
    eta_key: float = _NO_TIME    # seconds

    @property
    def status(self) -> str:
        """The Status column: 'Downloading', 'Waiting · next in line',
        'Paused · uploading', "Couldn't download · the server didn't accept
        the login"."""
        return self.card.lead + self.status_rest

    @property
    def bar(self) -> float | None:
        return self.card.bar


def paused_direction(job: Job) -> str:
    """What a paused row adds after "Paused" in the Status column, so it says
    which way it was going: ' · downloading' or ' · uploading'; and for a
    download put together on this computer first, the room its partial copy
    takes there until it carries on or is removed: ' · 1.7 GB kept on this
    computer'."""
    if job.is_upload:
        return SEP + "uploading"
    kept = max(0, job.done_bytes or 0)
    if job.use_staging and job.staging_root and kept:
        return f"{SEP}{friendly_size(kept)} kept on this computer"
    return SEP + "downloading"


def row_state(job: Job, position: int = 0, place: places.Place | None = None,
              eta_move: float | None = None, move_rate: float = 0.0) -> RowState:
    """The row for `job`: card_state's wording split into columns.

    position: its place in line while waiting (see queue_positions).
    eta_move / move_rate: time left and speed while moving to its drive,
    once known (see move_eta).
    """
    card = card_state(job, position, place, eta_move)
    phase = job.phase
    total, done = max(0, job.total_bytes or 0), max(0, job.done_bytes or 0)
    frac = min(1.0, done / total) if total else 0.0
    rest = card.rest if phase in (Phase.QUEUED, Phase.FAILED) else ""
    if phase in PAUSED_LOOK:
        rest = paused_direction(job)          # the amount is in the Size column
    percent, progress_key = "", -1.0
    size, size_key = "", float(total or done or -1)
    speed, speed_key = "", 0.0
    eta, eta_key = "", _NO_TIME
    sub = 0
    if phase is Phase.QUEUED:
        sub = position if position > 0 and not job.waiting_reason else _NOT_IN_LINE

    if phase is Phase.DOWNLOADING:
        if total:
            percent, progress_key, size = percent_text(frac), frac, amount(done, total)
            eta = short_eta(job.eta)
            if eta:
                eta_key = float(job.eta)
        elif done:
            size = f"{friendly_size(done)} so far"
        speed, speed_key = friendly_speed(job.speed), float(job.speed or 0.0)
    elif phase is Phase.MOVING:
        if card.bar is not None:
            percent, progress_key = percent_text(card.bar), card.bar
        if job.move_total > 0:
            size = amount(max(0, job.move_done), job.move_total)
        elif total:
            size = friendly_size(total)
        eta = short_eta(eta_move)
        if eta:
            eta_key = float(eta_move)
            speed, speed_key = friendly_speed(move_rate), float(move_rate)
    elif phase is Phase.DONE:
        percent, progress_key = "100%", 1.0
        size = friendly_size(total or done) if total or done else ""
    elif phase is not Phase.SIZING:              # waiting, paused, couldn't finish
        if total and done:
            percent, progress_key, size = percent_text(frac), frac, amount(done, total)
        elif total:
            progress_key, size = 0.0, friendly_size(total)
        elif done:
            size = friendly_size(done)
    return RowState(card, rest, percent, size, speed, eta,
                    status_key=float(_STATUS_RANK[phase] * 1_000_000 + sub),
                    progress_key=progress_key, size_key=size_key, speed_key=speed_key,
                    eta_key=eta_key)


_DIGITS = re.compile(r"\d+")


def natural_key(name: str) -> str:
    """A sort key so 'Episode 2' comes before 'Episode 10' (a plain string,
    so the proxy compares it without calling back into Python)."""
    return _DIGITS.sub(lambda m: m.group().zfill(20), name.casefold())


_DIRECTION_MARKS = re.compile("[\u202a-\u202e\u2066-\u2069]")


def shown_name(name: str) -> str:
    """A name (or path) as the list shows it: control characters (a line
    break in a downloaded file's name), direction overrides (which make
    'invoice<RLO>gpj.exe' read as 'invoiceexe.jpg') and bytes that aren't
    UTF-8 all become the replacement character �."""
    name = name or ""
    if has_control_chars(name) or has_direction_override(name):
        name = "".join("�" if has_control_chars(ch) or _DIRECTION_MARKS.match(ch) else ch
                       for ch in name)
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:            # undecodable bytes arrive as lone surrogates
        name = "".join("�" if "\ud800" <= ch <= "\udfff" else ch for ch in name)
    return name


def server_name(job: Job) -> str:
    """The item's own name on the server (the last part of its path there)."""
    return posixpath.basename(job.remote_path.rstrip("/")) or job.remote_path


def saved_name(job: Job) -> str:
    """The name a download was saved under on this computer when that isn't
    its name on the server ("Movie (2).mkv", because a "Movie.mkv" was already
    in the folder: chosen when it was queued, or when it started or moved);
    "" otherwise, and always for an upload."""
    if job.is_upload:
        return ""
    local = job.local_name or ""
    return local if local and local != server_name(job) else ""


def list_name(job: Job) -> str:
    """The name the list shows, as plain text: a renamed download's saved
    name, else the transfer's name (an upload's name on the server)."""
    return shown_name(saved_name(job) or job.name)


def name_tip(job: Job) -> str:
    """The name's tooltip: the whole name, or for a renamed download both
    names: 'Saved as “Movie (2).mkv” (on the server: “Movie.mkv”)'."""
    saved = saved_name(job)
    if saved:
        return (f"Saved as \u201c{shown_name(saved)}\u201d "
                f"(on the server: \u201c{shown_name(server_name(job))}\u201d)")
    return shown_name(job.name)


@dataclass(frozen=True)
class FileRow:
    """One file inside a folder download, as its row under the folder shows
    it: a path inside the folder, its own status, bar, size and speed."""
    path: str                    # "Season 1/Episode 01.mkv", as listed on the server
    status: str                  # "Downloading", "Waiting", "Done"…
    tone: str = "muted"          # text | muted | success | warning | danger
    bar: float = 0.0
    bar_tone: str = "muted"
    percent: str = ""
    size: str = ""
    status_key: float = 0.0
    progress_key: float = -1.0
    size_key: float = -1.0
    speed: str = ""              # "12.4 MB/s", while it is being written
    speed_key: float = 0.0


# Files in the order they'd be worked on, for sorting by Status.
_FILE_RANK = {"Downloading": 0, "Waiting": 1, "Paused": 2, "Not finished": 3,
              "Not downloaded": 4, "Downloaded": 5, "Done": 6}


def file_row(job: Job, path: str, size: int) -> FileRow:
    """The row for the file `path` (size bytes, -1 = not known) of the folder
    download `job`: how far it got, and how fast while it is being written,
    from the last measurements of the folder (Job.file_done, Job.file_busy,
    Job.file_speed)."""
    phase = job.phase
    name = shown_name(path)
    total = size if size >= 0 else -1
    done = job.file_done.get(path)
    busy = path in job.file_busy
    complete = done is not None and not busy and (total < 0 or done >= total)
    if phase is Phase.DONE or phase is Phase.MOVING or complete:
        words = "Done" if phase is not Phase.MOVING else "Downloaded"
        return FileRow(name, words, "success", 1.0, "success", "100%",
                       friendly_size(total) if total >= 0 else "",
                       _FILE_RANK[words], 1.0, float(total))
    started = done is not None
    if phase is Phase.DOWNLOADING:
        words, tone, bar_tone = ("Downloading", "text", "accent") if started else \
            ("Waiting", "muted", "muted")
    elif phase in PAUSED_LOOK:
        words, tone, bar_tone = "Paused", "muted", "muted"
    elif phase is Phase.FAILED:
        words = "Not finished" if started else "Not downloaded"
        tone, bar_tone = "muted", "danger"
    else:
        words, tone, bar_tone = "Waiting", "muted", "muted"
    got = done or 0
    frac = min(1.0, got / total) if total > 0 else 0.0
    percent = percent_text(frac) if started and total > 0 else ""
    if total >= 0:
        size_text = amount(got, total) if started and got else friendly_size(total)
    else:
        size_text = f"{friendly_size(got)} so far" if got else ""
    rate = float(job.file_speed.get(path) or 0.0) if words == "Downloading" else 0.0
    return FileRow(name, words, tone, frac, bar_tone, percent, size_text,
                   float(_FILE_RANK[words]), frac if started else -1.0, float(total),
                   friendly_speed(rate), rate)


def file_icon(path: str) -> QIcon:
    """The file type's icon from its name (never its contents), cached by extension."""
    name = path.rsplit("/", 1)[-1]
    dot = name.rfind(".")
    ext = name[dot + 1:].lower() if 0 < dot < len(name) - 1 else ""
    return _cached_icon("." + ext, lambda: job_icon(
        Job(name=name, remote_path="/" + (name or "x"), is_dir=False, destination="/")))


# Icons by file type and by kind of place, looked up once per icon theme.
_ICONS: dict[tuple[str, str], QIcon] = {}


def _cached_icon(key: str, make) -> QIcon:
    full = (QIcon.themeName(), key)
    found = _ICONS.get(full)
    if found is None:
        if len(_ICONS) > 512:
            _ICONS.clear()
        found = _ICONS[full] = make()
    return found


def row_icon(job: Job) -> QIcon:
    """job_icon, cached by file extension: the list paints it on every repaint."""
    if job.is_dir:
        return _cached_icon("/", lambda: icon("folder"))
    name = job.name
    dot = name.rfind(".")
    ext = name[dot + 1:].lower() if 0 < dot < len(name) - 1 else ""
    return _cached_icon("." + ext, lambda: job_icon(job))


def row_place_icon(place: places.Place) -> QIcon:
    key = "place:" + ("drive" if place.drive != "This computer" else place.kind)
    return _cached_icon(key, lambda: place_icon(place))


@dataclass(frozen=True)
class Target:
    """Where a transfer goes, as the To column shows it: a place on this
    computer (a download) or a folder on the server (an upload)."""
    title: str                       # "Media › TV Shows", or "/srv/files"
    tip: str                         # "Saves to …", "On the server: …"
    on_server: bool = False
    place: places.Place | None = None

    @property
    def sort_key(self) -> str:
        return self.title.casefold()


def target_for(job: Job, place: places.Place | None = None) -> Target:
    """The To column for `job`.  An upload's destination is a folder on the
    server: shown by its real path, never looked up on this computer."""
    if job.is_upload:
        folder = shown_name(job.destination or "/")
        return Target(folder, f"On the server: {folder}", on_server=True)
    place = place or describe_place(job.destination)
    return Target(shown_name(place.title), f"Saves to {shown_name(job.destination)}",
                  place=place)


def row_target_icon(target: Target) -> QIcon:
    if target.on_server or target.place is None:
        return _cached_icon("place:server", lambda: icon("network-server", "folder-remote"))
    return row_place_icon(target.place)


# ---- the model -----------------------------------------------------------------
class DownloadsModel(QAbstractItemModel):
    """The transfers in queue order, one row each.  The panel works out each
    row's RowState (and where it goes, its Target) and hands them over; the
    model only stores and serves them.

    A folder download's row has a row under it for each file in the folder
    (jobs.job_files), worked out from the job when shown (file_row).  A
    file's index carries its folder's key (internalId); a transfer's is 0."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._keys: dict[str, int] = {}          # job id -> the key its files' indexes carry
        self._key_ids: dict[int, str] = {}
        self._next_key = 1
        self._files: dict[str, list] = {}        # job id -> the files shown under its row
        self._file_keys: dict[str, list] = {}    # job id -> their Name sort keys (made once)
        # Folders whose files are shown (the view tells the panel): only
        # these are repainted on a progress tick.
        self.expanded: set[str] = set()
        self._ids: list[str] = []
        self._rows: dict[str, int] = {}
        self._jobs: dict[str, Job] = {}
        self._states: dict[str, RowState] = {}
        self._targets: dict[str, Target] = {}
        self._names: dict[str, str] = {}
        self._name_keys: dict[str, str] = {}
        self._local_names: dict[str, str] = {}   # job.local_name when its name was worked out
        self.sweeping: set[str] = set()      # rows whose bar is "working on it"
        # Bumped whenever a Status text may have changed (a row came, went, or
        # its words changed; not on a progress tick), so the view looks for
        # the longest one only then.
        self.status_version = 0

    # -- feeding -----------------------------------------------------------
    def _store(self, job: Job, state: RowState, target: Target) -> None:
        jid = job.id
        if jid not in self._keys:
            self._keys[jid] = key = self._next_key
            self._key_ids[key] = jid
            self._next_key += 1
        self._files[jid] = job_files(job)
        self._file_keys.pop(jid, None)
        self._jobs[jid] = job
        self._states[jid] = state
        self._targets[jid] = target
        name = list_name(job)
        self._names[jid] = name
        self._name_keys[jid] = natural_key(name)
        self._local_names[jid] = job.local_name
        self.status_version += 1
        if state.bar is None:
            self.sweeping.add(jid)
        else:
            self.sweeping.discard(jid)

    def _stores(self) -> tuple[dict, ...]:
        return (self._jobs, self._states, self._targets, self._names, self._name_keys,
                self._local_names)

    def _forget(self, jid: str) -> None:
        for store in self._stores():
            store.pop(jid, None)
        self._key_ids.pop(self._keys.pop(jid, 0), None)
        self._files.pop(jid, None)
        self._file_keys.pop(jid, None)
        self.expanded.discard(jid)
        self.sweeping.discard(jid)
        self.status_version += 1

    def _reindex(self, start: int = 0) -> None:
        ids, rows = self._ids, self._rows
        for row in range(start, len(ids)):
            rows[ids[row]] = row

    def reset(self, rows: list[tuple[Job, RowState, Target]]) -> None:
        self.beginResetModel()
        self._ids, self._rows = [], {}
        for store in self._stores():
            store.clear()
        for store in (self._keys, self._key_ids, self._files, self._file_keys):
            store.clear()
        self.expanded.clear()
        self.sweeping.clear()
        for job, state, target in rows:
            if job.id in self._rows:
                continue
            self._rows[job.id] = len(self._ids)
            self._ids.append(job.id)
            self._store(job, state, target)
        self.endResetModel()

    def insert(self, row: int, job: Job, state: RowState, target: Target) -> None:
        row = max(0, min(row, len(self._ids)))
        self.beginInsertRows(QModelIndex(), row, row)
        self._ids.insert(row, job.id)
        self._store(job, state, target)
        self._reindex(row)
        self.endInsertRows()

    def remove(self, job_id: str) -> bool:
        row = self._rows.get(job_id, -1)
        if row < 0:
            return False
        self.beginRemoveRows(QModelIndex(), row, row)
        del self._ids[row]
        del self._rows[job_id]
        self._forget(job_id)
        self._reindex(row)
        self.endRemoveRows()
        return True

    def reorder(self, job_ids: list[str]) -> bool:
        """Put the rows in this order (the same rows: the queue's new order).
        One layout change; the selection, the current row and anything else
        holding on to a row follow it.  False (and nothing done) if it is
        already the order, or `job_ids` aren't exactly the rows."""
        if job_ids == self._ids or len(job_ids) != len(self._ids) \
                or set(job_ids) != self._rows.keys():
            return False
        self.layoutAboutToBeChanged.emit()
        new_rows = {jid: row for row, jid in enumerate(job_ids)}
        old_ids = self._ids
        held = self.persistentIndexList()
        self._ids, self._rows = list(job_ids), new_rows
        # A file's index stays as it is: it names its folder by key, not row.
        self.changePersistentIndexList(
            held, [self.createIndex(new_rows[old_ids[i.row()]], i.column(), 0)
                   if not i.internalId() else self.createIndex(i.row(), i.column(), i.internalId())
                   for i in held])
        self.layoutChanged.emit()
        return True

    def update(self, job_id: str, state: RowState) -> bool:
        """Store a new state; repaint (and re-sort) that one row if it changed
        (its state, or its name: a download renamed as it started or moved)."""
        row = self._rows.get(job_id, -1)
        if row < 0:
            return False
        self.sync_files(job_id)
        job = self._jobs.get(job_id)
        renamed = False
        if job is not None and job.local_name != self._local_names.get(job_id):
            self._local_names[job_id] = job.local_name
            name = list_name(job)
            renamed = name != self._names.get(job_id)
            if renamed:
                self._names[job_id] = name
                self._name_keys[job_id] = natural_key(name)
        old = self._states.get(job_id)
        if not renamed and old == state:
            return False
        if old is None or old.card.lead != state.card.lead or old.status_rest != state.status_rest:
            self.status_version += 1
        self._states[job_id] = state
        if state.bar is None:
            self.sweeping.add(job_id)
        else:
            self.sweeping.discard(job_id)
        self.dataChanged.emit(self.index(row, 0), self.index(row, len(COLUMNS) - 1))
        return True

    def sync_files(self, job_id: str) -> None:
        """The folder's files as its job has them now: rows added under it as
        its listing grows (or taken away for a shorter new one), and the
        shown ones repainted (they follow the download at every tick)."""
        row = self._rows.get(job_id, -1)
        job = self._jobs.get(job_id)
        if row < 0 or job is None:
            return
        files, old = job_files(job), self._files.get(job_id, [])
        parent = self.createIndex(row, 0, 0)
        if files is not old:
            self._file_keys.pop(job_id, None)
        if len(files) > len(old):
            self.beginInsertRows(parent, len(old), len(files) - 1)
            self._files[job_id] = files
            self.endInsertRows()
        elif len(files) < len(old):
            self.beginRemoveRows(parent, len(files), len(old) - 1)
            self._files[job_id] = files
            self.endRemoveRows()
        else:
            self._files[job_id] = files
        if files and job_id in self.expanded:
            key = self._keys[job_id]
            self.dataChanged.emit(self.createIndex(0, 0, key),
                                  self.createIndex(len(files) - 1, len(COLUMNS) - 1, key))

    def files(self, job_id: str) -> list:
        """The (path, size) of each file shown under a folder's row."""
        return list(self._files.get(job_id, ()))

    def file_at(self, index: QModelIndex) -> tuple[Job, FileRow] | None:
        """(the folder's job, the file's row) for a file's index (of this
        model), or None for a transfer's own row."""
        key = index.internalId() if index.isValid() else 0
        jid = self._key_ids.get(key) if key else None
        job = self._jobs.get(jid) if jid else None
        files = self._files.get(jid, ()) if jid else ()
        if job is None or not 0 <= index.row() < len(files):
            return None
        path, size = files[index.row()]
        return job, file_row(job, path, size)

    def _file_name_key(self, jid: str, row: int) -> str:
        keys = self._file_keys.get(jid)
        if keys is None:
            keys = self._file_keys[jid] = [natural_key(path) for path, _ in self._files[jid]]
        return keys[row]

    def _file_data(self, index: QModelIndex, role: int):
        found = self.file_at(index)
        if found is None:
            return None
        job, fr = found
        col = index.column()
        if role == SORT_ROLE:
            if col == COL_NAME:
                return self._file_name_key(job.id, index.row())
            return {COL_STATUS: fr.status_key, COL_PROGRESS: fr.progress_key,
                    COL_SIZE: fr.size_key, COL_SPEED: fr.speed_key}.get(col, 0.0)
        if role in (_DISPLAY, _ACCESSIBLE_TEXT):
            return {COL_NAME: fr.path, COL_STATUS: fr.status, COL_PROGRESS: fr.percent,
                    COL_SIZE: fr.size, COL_SPEED: fr.speed}.get(col, "")
        if role == _TOOLTIP and col in (COL_NAME, COL_STATUS):
            return plain_tooltip(f"{fr.path}\n{fr.status}" + (f" · {fr.size}" if fr.size else ""))
        if role == _ALIGNMENT and col in _RIGHT_ALIGNED:
            return _RIGHT
        return None

    # -- lookups -------------------------------------------------------------
    def ids(self) -> list[str]:
        return list(self._ids)

    def row_of(self, job_id: str) -> int:
        return self._rows.get(job_id, -1)

    def has(self, job_id: str) -> bool:
        return job_id in self._rows

    def id_at(self, row: int) -> str:
        return self._ids[row] if 0 <= row < len(self._ids) else ""

    def job(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def state(self, job_id: str) -> RowState | None:
        return self._states.get(job_id)

    def target(self, job_id: str) -> Target | None:
        return self._targets.get(job_id)

    def place(self, job_id: str) -> places.Place | None:
        """Where a download goes on this computer (None for an upload)."""
        target = self._targets.get(job_id)
        return target.place if target is not None else None

    def name(self, job_id: str) -> str:
        return self._names.get(job_id, "")

    def states(self):
        """Every row's RowState (in no particular order)."""
        return self._states.values()

    def text(self, job_id: str, column: int) -> str:
        st = self._states.get(job_id)
        if st is None:
            return ""
        if column == COL_NAME:
            return self._names[job_id]
        if column == COL_STATUS:
            return st.status
        if column == COL_PROGRESS:
            return st.percent
        if column == COL_SIZE:
            return st.size
        if column == COL_SPEED:
            return st.speed
        if column == COL_ETA:
            return st.eta
        if column == COL_PLACE:
            return self._targets[job_id].title
        return ""

    def sort_key(self, job_id: str, column: int):
        st = self._states[job_id]
        if column == COL_NAME:
            return self._name_keys[job_id]
        if column == COL_STATUS:
            return st.status_key
        if column == COL_PROGRESS:
            return st.progress_key
        if column == COL_SIZE:
            return st.size_key
        if column == COL_SPEED:
            return st.speed_key
        if column == COL_ETA:
            return st.eta_key
        return self._targets[job_id].sort_key

    def direction_words(self, job_id: str) -> str:
        """What the ↓ / ↑ on the row's icon means."""
        job = self._jobs.get(job_id)
        if job is None:
            return ""
        return "Upload to the server" if job.is_upload else "Download from the server"

    def tooltip(self, job_id: str, column: int) -> str:
        if column == COL_NAME:
            job = self._jobs.get(job_id)
            name = name_tip(job) if job is not None else self._names[job_id]
            return plain_tooltip(f"{name}\n{self.direction_words(job_id)}")
        if column == COL_PLACE:
            return plain_tooltip(self._targets[job_id].tip)
        card = self._states[job_id].card
        return plain_tooltip(card.line + (f"\n{card.advice}" if card.advice else ""))

    # -- Qt model API ------------------------------------------------------------
    def index(self, row, column, parent=QModelIndex()):
        if row < 0 or not 0 <= column < len(COLUMNS):
            return QModelIndex()
        if not parent.isValid():
            return self.createIndex(row, column, 0) if row < len(self._ids) else QModelIndex()
        jid = "" if parent.internalId() else self.id_at(parent.row())
        if not jid or row >= len(self._files.get(jid, ())):
            return QModelIndex()
        return self.createIndex(row, column, self._keys[jid])

    def parent(self, *args):
        if not args:                                   # QObject.parent()
            return QObject.parent(self)
        index = args[0]
        key = index.internalId() if index.isValid() else 0
        row = self._rows.get(self._key_ids.get(key, ""), -1) if key else -1
        return self.createIndex(row, 0, 0) if row >= 0 else QModelIndex()

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        if not parent.isValid():
            return len(self._ids)
        if parent.internalId():
            return 0
        return len(self._files.get(self.id_at(parent.row()), ()))

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):  # noqa: N802
        if orientation != Qt.Horizontal or not 0 <= section < len(COLUMNS):
            return None
        if role == Qt.DisplayRole:
            return COLUMNS[section]
        if role == Qt.ToolTipRole:
            return (f"Sort by {COLUMNS[section].lower()}. Click again to reverse, "
                    "and once more for the queue order.")
        if role == Qt.InitialSortOrderRole:
            return Qt.AscendingOrder.value
        return None

    _FLAGS = Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemNeverHasChildren
    _FOLDER_FLAGS = Qt.ItemIsEnabled | Qt.ItemIsSelectable
    # A file in a folder: shown, never selected or acted on, and skipped by
    # the keyboard (not enabled), so every action stays with the transfers.
    _FILE_FLAGS = Qt.ItemNeverHasChildren

    def flags(self, index):
        if index.internalId():
            return self._FILE_FLAGS
        return self._FOLDER_FLAGS if self._files.get(self.id_at(index.row())) else self._FLAGS

    def data(self, index, role=_DISPLAY):
        if index.internalId():
            return self._file_data(index, role)
        # Called a great deal while sorting: plain int roles, the sort key first.
        row = index.row()
        ids = self._ids
        if row < 0 or row >= len(ids):
            return None
        if role == SORT_ROLE:
            return self.sort_key(ids[row], index.column())
        if role == _DISPLAY:
            return self.text(ids[row], index.column())
        if role == _ACCESSIBLE_TEXT:
            text = self.text(ids[row], index.column())
            if index.column() == COL_NAME:          # the ↓ / ↑ is only drawn
                text = f"{text}, {self.direction_words(ids[row]).lower()}"
            return text
        if role == JOB_ID_ROLE:
            return ids[row]
        if role == _TOOLTIP:
            return self.tooltip(ids[row], index.column())
        if role == _ALIGNMENT and index.column() in _RIGHT_ALIGNED:
            return _RIGHT
        return None


class _SortProxy(QSortFilterProxyModel):
    """Sorts by SORT_ROLE; 'no column' means the queue order, never reversed."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSortRole(SORT_ROLE)
        self.setDynamicSortFilter(True)

    def sort(self, column: int, order: Qt.SortOrder = Qt.AscendingOrder) -> None:
        super().sort(column, Qt.AscendingOrder if column < 0 else order)


def header_state_is_valid(raw: bytes, sections: int) -> bool:
    """Is `raw` a whole, consistent QHeaderView.saveState() of a horizontal
    header with `sections` columns?

    QHeaderView.restoreState() trusts what it reads: a cut-short or damaged
    state (a settings file edited by hand, a disk hiccup) can crash Qt.  So a
    saved state is read through here first, field by field, as Qt writes it.
    The few plain numbers after the column list differ a little between Qt
    versions, so only their amount is checked."""
    if not 32 <= len(raw) <= 4096 or sections <= 0:
        return False
    stream = QDataStream(QByteArray(raw))
    stream.setVersion(QDataStream.Qt_5_0)

    def count() -> int:
        n = stream.readUInt32()
        if n > sections:
            raise ValueError("too many entries")
        return n

    try:
        if stream.readInt32() != 0xFF or stream.readInt32() != 0:       # marker, version
            return False
        orientation, order, sort_section = (stream.readInt32() for _ in range(3))
        stream.readBool()                                                # indicator shown
        if (orientation != Qt.Horizontal.value or order not in (0, 1)
                or not -1 <= sort_section < sections):
            return False
        for _ in range(2):                         # visual, logical order: none or a permutation
            order_list = [stream.readInt32() for _ in range(count())]
            if order_list and sorted(order_list) != list(range(sections)):
                return False
        bits = count()                             # hidden columns
        if bits not in (0, sections):
            return False
        for _ in range((bits + 7) // 8):
            stream.readUInt8()
        for _ in range(count()):                   # sizes of the hidden columns
            key, size = stream.readInt32(), stream.readInt32()
            if not 0 <= key < sections or size < 0:
                return False
        length = stream.readInt32()
        stream.readInt32()                         # section count (unused by Qt)
        for _ in range(5):                         # movable … cascading
            stream.readBool()
        _stretch, _contents, default, minimum, align, mode = (stream.readInt32()
                                                             for _ in range(6))
        if default < 0 or minimum < 0 or not 0 <= align <= 0x1FF or not 0 <= mode <= 3:
            return False
        if count() != sections:                    # one item per column
            return False
        total = 0
        for _ in range(sections):
            size, span, mode = stream.readInt32(), stream.readInt32(), stream.readInt32()
            if size < 0 or span != 1 or not 0 <= mode <= 3:
                return False
            total += size
        if stream.status() != QDataStream.Ok or total != length:
            return False
        return 0 <= len(raw) - stream.device().pos() <= 64
    except (ValueError, OverflowError):
        return False


def elide_path(path: str, fm: QFontMetrics, width: int) -> str:
    """A server path shortened in the middle so both ends stay readable: the
    top folder and as many of the last folders as fit ('/srv/…/2026/files'),
    never a start cut off ('… more/2026').  Shorter still: '…/files', then
    the last name shortened in its middle."""
    if fm.horizontalAdvance(path) <= width:
        return path
    parts = [p for p in path.split("/") if p]
    if len(parts) >= 3:
        head = ("/" if path.startswith("/") else "") + parts[0]
        for keep in range(len(parts) - 2, 0, -1):
            text = f"{head}/…/" + "/".join(parts[-keep:])
            if fm.horizontalAdvance(text) <= width:
                return text
    if len(parts) >= 2:
        text = "…/" + parts[-1]
        if fm.horizontalAdvance(text) <= width:
            return text
    return fm.elidedText(path, Qt.ElideMiddle, width)


# ---- painting ------------------------------------------------------------------
_PAD = M                  # text inset at both ends of a cell
_ICON = 16                # name and place icons
_ICON_GAP = 6
_BAR_H = 6                # the progress bar in a row
_BAR_GAP = 6              # between the bar and its percentage
# What gives way, in this order, when the list is too narrow for every column.
_STEP_ASIDE = (COL_PLACE, COL_SIZE, COL_ETA, COL_SPEED, COL_PROGRESS)
_SWEEP_MS = 50            # "working on it" bars: about 20 frames a second
_BADGE_R = 5.5            # the ↓ / ↑ on a row's icon: radius of its disc
_TEXT_FLAGS = Qt.AlignVCenter | Qt.TextSingleLine
_SEL = QItemSelectionModel.SelectionFlag
_MIN_DRAG = 8             # px a press must travel (at least) before it drags rows
_DRAG_SCROLL_MS = 30      # dragging near the top or bottom edge scrolls this often
# Ctrl + these keys move the selected rows in the queue.
_MOVE_KEYS = {Qt.Key_Up: "up", Qt.Key_Down: "down", Qt.Key_Home: "top", Qt.Key_End: "bottom"}


class _Drag:
    """A left press on a row, and the drag it may become (QueueView)."""

    def __init__(self, origin: QPoint, job_id: str) -> None:
        self.origin = origin          # where the press was (viewport)
        self.job_id = job_id          # the row pressed
        self.pos = origin             # where the pointer is now
        self.active = False           # past the threshold: rows are being dragged
        self.ignored = False          # refused or cancelled: nothing more until release
        self.ids: list[str] = []      # the rows being dragged, in queue order
        self.gap = -1                 # they go before this row (rowCount = the end); -1: nowhere
        self.target = ""              # the job id at that row, "" = the end


def _header_font() -> QFont:
    f = font("caption")
    f.setWeight(QFont.DemiBold)
    return f


def _chevron(p: QPainter, center: QPointF, half: float, colour: QColor, up: bool) -> None:
    pen = QPen(colour, 1.4)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    x, y, h = center.x(), center.y(), half
    path = QPainterPath()
    dy = h / 2 if up else -h / 2
    path.moveTo(x - h, y + dy)
    path.lineTo(x, y - dy)
    path.lineTo(x + h, y + dy)
    p.drawPath(path)


def _bar_colour(c: Colors, tone: str) -> QColor:
    return {"accent": c.accent, "success": c.success, "warning": c.warning,
            "danger": c.danger, "muted": c.muted}.get(tone, c.accent)


def _sweep_position() -> float:
    """Where the "working on it" segment is, from the clock, so every bar
    moves in step (as widgets.ProgressBar's sweep does)."""
    return (time.monotonic() * 0.75) % 1.4


def paint_bar(p: QPainter, rect: QRectF, value: float | None, colour: QColor,
              track: QColor) -> None:
    """A slim rounded bar: `value` 0..1, or None for the sweeping segment."""
    rad = rect.height() / 2
    p.setPen(Qt.NoPen)
    p.setBrush(track)
    p.drawRoundedRect(rect, rad, rad)
    p.setBrush(colour)
    if value is None:
        clip = QPainterPath()
        clip.addRoundedRect(rect, rad, rad)
        p.save()
        p.setClipPath(clip, Qt.IntersectClip)
        seg = rect.width() * 0.3
        x = rect.left() + (_sweep_position() - 0.3) * rect.width()
        p.drawRoundedRect(QRectF(x, rect.top(), seg, rect.height()), rad, rad)
        p.restore()
    elif value > 0:
        width = max(1.0, rect.width() * min(1.0, value))
        p.drawRoundedRect(QRectF(rect.left(), rect.top(), width, rect.height()), rad, rad)


def paint_direction_badge(p: QPainter, box: QRect, upload: bool, fill: QColor,
                          colour: QColor) -> None:
    """A small ↓ (download) or ↑ (upload) on the bottom-right corner of a
    16 px icon: a disc of the row's own fill, so the arrow never sits on the
    icon's busy pixels, with the arrow in `colour` (readable on that fill)."""
    cx = box.left() + box.width() - 2.5
    cy = box.top() + box.height() - 2.5
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(fill)
    p.drawEllipse(QPointF(cx, cy), _BADGE_R, _BADGE_R)
    pen = QPen(colour, 1.75)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    half = _BADGE_R - 2.0                   # half the shaft
    way = -1.0 if upload else 1.0           # the way the arrow points: up or down
    tip = cy + way * half
    p.drawLine(QPointF(cx, cy - way * half), QPointF(cx, tip))
    wing = half * 0.8
    path = QPainterPath()
    path.moveTo(cx - wing, tip - way * wing)
    path.lineTo(cx, tip)
    path.lineTo(cx + wing, tip - way * wing)
    p.drawPath(path)
    p.restore()


class _QueueDelegate(QStyledItemDelegate):
    """Paints one cell's content as plain text (names are never rich text),
    every colour made readable on the row's real fill; the row background
    and the action button are the view's (drawRow)."""

    def __init__(self, view: "QueueView") -> None:
        super().__init__(view)
        self._view = view

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        """Row height for every row; the width is what the content needs, so
        double-clicking a column's edge fits it."""
        view = self._view
        found = view.row_at(index)
        if found is None:
            return QSize(60, view.row_height())
        model, jid = found
        fm = option.fontMetrics
        col = index.column()
        st = model.state(jid)
        if col == COL_PROGRESS:
            width = view.bar_min_width() + _BAR_GAP + fm.horizontalAdvance("100%")
        elif col == COL_NAME:
            width = _ICON + _ICON_GAP + fm.horizontalAdvance(model.name(jid))
        elif col == COL_PLACE:
            width = _ICON + _ICON_GAP + fm.horizontalAdvance(model.text(jid, col))
        elif col == COL_STATUS:
            width = fm.horizontalAdvance(st.status)
        else:
            width = fm.horizontalAdvance(model.text(jid, col))
        if col == view.last_column():
            width += view.button_room()           # the row's action button sits there
        return QSize(width + 2 * _PAD + 2, view.row_height())

    def paint(self, painter: QPainter, option, index) -> None:
        view = self._view
        found = view.row_at(index)
        if found is None:
            in_folder = view.file_at(index)
            if in_folder is not None:
                self._paint_file(painter, option, index, *in_folder)
            return
        model, jid = found
        st = model.state(jid)
        c = colors(view.palette())
        cell = option.rect
        fm = option.fontMetrics
        col = index.column()
        fill, reserve = view.cell_context(index.row(), col)
        inner = cell.adjusted(_PAD, 0, -_PAD - reserve, 0)
        # With a horizontal scrollbar the action stays at the viewport edge.
        # Reserve its space even when a middle column passes underneath.
        if view.horizontalScrollBar().maximum() > 0:
            inner.setRight(min(inner.right(), view.viewport().width() - view.button_room() - _PAD))
            if inner.width() <= 0:
                return
        if col == COL_NAME and view.header().visualIndex(COL_NAME) == 0:
            inner.setLeft(inner.left() + XS)        # clear of the row's rounded edge
        log = view.paint_log

        def pen(tone: str, part: str) -> QColor:
            colour = ink(c, tone, fill)
            if log is not None:
                log.append((jid, part, QColor(colour), QColor(fill)))
            painter.setPen(colour)
            return colour

        painter.save()
        if col == COL_NAME or col == COL_PLACE:
            if col == COL_NAME:
                job = model.job(jid)
                ic, text, tone, part = row_icon(job), model.name(jid), "text", "name"
                elide = Qt.ElideMiddle               # keep the episode number and extension
            else:
                job, target = None, model.target(jid)
                ic, text, tone, part = row_target_icon(target), target.title, "muted", "to"
                elide = None if target.on_server else Qt.ElideRight  # a path: both ends
            box = QRect(inner.left(), cell.top() + (cell.height() - _ICON) // 2, _ICON, _ICON)
            if inner.width() >= _ICON:
                if job is not None and job.is_dir:
                    paint_entry_icon(painter, ic, box, True)
                else:
                    ic.paint(painter, box)
                if job is not None:
                    arrow = ink(c, "accent", fill)
                    if log is not None:
                        log.append((jid, "badge", QColor(arrow), QColor(fill)))
                    paint_direction_badge(painter, box, job.is_upload, fill, arrow)
            text_rect = inner.adjusted(_ICON + _ICON_GAP, 0, 0, 0)
            if text_rect.width() > 0 and text:
                pen(tone, part)
                shown = (elide_path(text, fm, text_rect.width()) if elide is None
                         else fm.elidedText(text, elide, text_rect.width()))
                painter.drawText(text_rect, _TEXT_FLAGS | Qt.AlignLeft, shown)
        elif col == COL_STATUS:
            aside = COL_PROGRESS in view.auto_hidden and st.card.phase is Phase.DOWNLOADING
            self._paint_status(painter, inner, st, fm, pen, st.percent if aside else "")
        elif col == COL_PROGRESS:
            self._paint_progress(painter, inner, st, c, fm, pen)
        else:
            text = model.text(jid, col)
            if text and inner.width() > 0:
                align = Qt.AlignRight if col in _RIGHT_ALIGNED else Qt.AlignLeft
                pen("muted", COLUMNS[col].lower())
                painter.drawText(inner, _TEXT_FLAGS | align,
                                 fm.elidedText(text, Qt.ElideRight, inner.width()))
        painter.restore()

    def _paint_file(self, painter: QPainter, option, index, job: Job, fr: FileRow) -> None:
        """A file inside a folder download: its icon and path, its status in
        its tone, its own bar, its size and speed, on the list's plain surface."""
        view = self._view
        c = colors(view.palette())
        fill = view.row_fill(False, False)
        cell, fm, col = option.rect, option.fontMetrics, index.column()
        reserve = view.button_room() if col == view.last_column() else 0
        inner = cell.adjusted(_PAD, 0, -_PAD - reserve, 0)
        log = view.paint_log

        def pen(tone: str, part: str) -> None:
            colour = ink(c, tone, fill)
            if log is not None:
                log.append((f"{job.id}/{fr.path}", part, QColor(colour), QColor(fill)))
            painter.setPen(colour)

        painter.save()
        if col == COL_NAME:
            box = QRect(inner.left(), cell.top() + (cell.height() - _ICON) // 2, _ICON, _ICON)
            if inner.width() >= _ICON:
                file_icon(fr.path).paint(painter, box)
            text_rect = inner.adjusted(_ICON + _ICON_GAP, 0, 0, 0)
            if text_rect.width() > 0:
                pen("text", "name")
                painter.drawText(text_rect, _TEXT_FLAGS | Qt.AlignLeft,
                                 fm.elidedText(fr.path, Qt.ElideMiddle, text_rect.width()))
        elif col == COL_STATUS and inner.width() > 0:
            pen(fr.tone, "status")
            painter.drawText(inner, _TEXT_FLAGS | Qt.AlignLeft,
                             fm.elidedText(fr.status, Qt.ElideRight, inner.width()))
        elif col == COL_PROGRESS:
            text_w = fm.horizontalAdvance("100%")
            bar_w = inner.width() - _BAR_GAP - text_w
            if bar_w < 12:
                bar_w, text_w = inner.width(), 0
            if bar_w > 0:
                top = inner.top() + (inner.height() - _BAR_H) / 2
                painter.setRenderHint(QPainter.Antialiasing)
                paint_bar(painter, QRectF(inner.left(), top, bar_w, _BAR_H), fr.bar,
                          _bar_colour(c, fr.bar_tone), c.track)
            if text_w and fr.percent:
                pen("muted", "percent")
                painter.drawText(QRect(inner.right() - text_w + 1, inner.top(), text_w,
                                       inner.height()), _TEXT_FLAGS | Qt.AlignRight, fr.percent)
        elif col in (COL_SIZE, COL_SPEED) and inner.width() > 0:
            text, part = (fr.size, "size") if col == COL_SIZE else (fr.speed, "speed")
            if text:
                pen("muted", part)
                painter.drawText(inner, _TEXT_FLAGS | Qt.AlignRight,
                                 fm.elidedText(text, Qt.ElideRight, inner.width()))
        painter.restore()

    @staticmethod
    def _paint_status(p: QPainter, rect: QRect, st: RowState, fm, pen, percent: str = "") -> None:
        """The status words in their tone; what follows them ('· next in line',
        the reason it couldn't finish) in its own.  The words elide last.
        `percent`: said instead, when the list is too narrow for Progress (the
        arrow on the icon still says which way it goes)."""
        if rect.width() <= 0:
            return
        lead, rest = st.card.lead, st.status_rest
        if percent:
            lead = percent
        lead_w = fm.horizontalAdvance(lead)
        if lead_w > rect.width():
            lead, rest = fm.elidedText(lead, Qt.ElideRight, rect.width()), ""
        elif rest:
            rest = fm.elidedText(rest, Qt.ElideRight, rect.width() - lead_w)
        active = st.card.phase in (Phase.DOWNLOADING, Phase.MOVING)
        pen("accent" if active else st.card.lead_tone, "status")
        p.drawText(rect, _TEXT_FLAGS | Qt.AlignLeft, lead)
        if rest:
            pen(st.card.rest_tone, "status-rest")
            p.drawText(rect.adjusted(lead_w, 0, 0, 0), _TEXT_FLAGS | Qt.AlignLeft, rest)

    def _paint_progress(self, p: QPainter, rect: QRect, st: RowState, c: Colors, fm,
                        pen) -> None:
        text_w = fm.horizontalAdvance("100%")
        bar_w = rect.width() - _BAR_GAP - text_w
        if bar_w < 12:                            # too narrow for both: the bar alone
            bar_w, text_w = rect.width(), 0
        if bar_w > 0:
            top = rect.top() + (rect.height() - _BAR_H) / 2
            p.setRenderHint(QPainter.Antialiasing)
            paint_bar(p, QRectF(rect.left(), top, bar_w, _BAR_H), st.bar,
                      _bar_colour(c, st.card.bar_tone), c.track)
        if text_w and st.percent:
            pen("muted", "percent")
            p.drawText(QRect(rect.right() - text_w + 1, rect.top(), text_w, rect.height()),
                       _TEXT_FLAGS | Qt.AlignRight, st.percent)


class _QueueHeader(QHeaderView):
    """Column titles in the file list's style: muted caption text, the sort
    chevron, short hairlines between the columns (their edges can be
    dragged) and one under them all."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Horizontal, parent)
        self.user_sized = False        # the person dragged a column edge
        self._pressed = False
        self.setSectionsClickable(True)
        self.setSectionsMovable(False)
        self.setSortIndicatorShown(True)
        self.setSortIndicatorClearable(True)
        self.setHighlightSections(False)
        self.setStretchLastSection(True)
        self.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.setAutoFillBackground(False)
        self.viewport().setAutoFillBackground(False)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.sectionResized.connect(self._on_resized)

    def _on_resized(self, _logical: int, _old: int, _new: int) -> None:
        if self._pressed:
            self.user_sized = True

    # Only a left-button drag (or a double-click on an edge, which fits the
    # column) is the person sizing columns; a right-click opens the menu and
    # its release goes there, so it never counts.
    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._pressed = event.button() == Qt.LeftButton
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        super().mouseReleaseEvent(event)
        self._pressed = False

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        self._pressed = event.button() == Qt.LeftButton
        super().mouseDoubleClickEvent(event)
        self._pressed = False

    def _last_visual(self) -> int:
        for visual in range(self.count() - 1, -1, -1):
            if not self.isSectionHidden(self.logicalIndex(visual)):
                return visual
        return -1

    def paintSection(self, painter: QPainter, rect: QRect, logical: int) -> None:  # noqa: N802
        if not 0 <= logical < len(COLUMNS) or not rect.isValid():
            return
        c = colors(self.palette())
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(rect, mix(c.surface, c.window, 0.60))
        f = _header_font()
        fm = QFontMetrics(f)
        painter.setFont(f)
        sorted_here = self.sortIndicatorSection() == logical
        room = rect.adjusted(_PAD, 0, -_PAD, 0)
        if logical == COL_NAME and self.visualIndex(logical) == 0:
            room.setLeft(room.left() + XS)
        chevron = 14 if sorted_here else 0
        text = fm.elidedText(COLUMNS[logical], Qt.ElideRight, max(0, room.width() - chevron))
        tw = fm.horizontalAdvance(text)
        painter.setPen(c.text if sorted_here else c.muted)
        if logical in _RIGHT_ALIGNED:
            painter.drawText(room, _TEXT_FLAGS | Qt.AlignRight, text)
            arrow_x = room.right() - tw - 8
        else:
            painter.drawText(room, _TEXT_FLAGS | Qt.AlignLeft, text)
            arrow_x = room.left() + tw + 9
        if sorted_here and text:
            up = self.sortIndicatorOrder() == Qt.AscendingOrder
            _chevron(painter, QPointF(arrow_x, rect.top() + rect.height() / 2 + 0.5), 3.5,
                     c.text, up)
        if self.visualIndex(logical) < self._last_visual():
            h = round(rect.height() * 0.42)
            painter.fillRect(QRect(rect.right(), rect.top() + (rect.height() - h) // 2, 1, h),
                             c.border)
        painter.restore()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        p = QPainter(self.viewport())
        p.fillRect(QRect(0, self.height() - 1, self.viewport().width(), 1),
                   colors(self.palette()).border)
        p.end()


class QueueView(QTreeView):
    """The list itself: one compact row per transfer, rows selectable
    (Shift/Ctrl for several), sorted by clicking a column title.

    Double-click or Enter shows Details; Space pauses or resumes the
    selection; Delete removes it; Ctrl+C copies where they are on the
    server; Ctrl+Up / Ctrl+Down / Ctrl+Home / Ctrl+End move it in the
    queue; right-click or the Menu key opens the menu for the selection.
    Pause, Resume and Try again stay visible. Finished rows reveal their
    folder action on hover or selection.

    Dragging: a left press on a row that travels further than the desktop's
    drag distance (at least _MIN_DRAG px) drags the selected rows (or the
    row pressed): an insertion line shows where they would go, wherever
    dropping changes the order, and the list scrolls while the pointer is
    near its top or bottom edge.  Releasing there asks for the move
    (drop_requested); Escape cancels.  A press on a row never drag-selects.
    While the list is sorted by a column the rows aren't dragged:
    drag_refused lets the panel say why."""

    details_requested = Signal(str)        # the row's job id
    remove_requested = Signal()            # the selection
    copy_requested = Signal()              # the selection
    menu_requested = Signal(QPoint)        # global position: menu for the selection
    action_requested = Signal(str)         # a row's button was clicked: its job id
    toggle_requested = Signal()            # Space: pause or resume the selection
    move_requested = Signal(str)           # Ctrl + a key: move the selection (MOVE_ACTIONS key)
    drop_requested = Signal(list, str)     # dragged rows' ids, the id they go before ("" = end)
    drag_refused = Signal(str)             # a drag while sorted by a column: the row pressed

    def __init__(self, model: DownloadsModel, proxy: QSortFilterProxyModel,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._source = model
        self._proxy = proxy
        self._hover_row = -1
        self._button_hover = -1            # the row whose action button is under the pointer
        self._button_down = -1             # the row whose action button is being pressed
        self._painting: tuple | None = None   # the row drawRow is painting (see cell_context)
        self.paint_log: list | None = None    # previews: every text colour painted, with its fill
        self._ring = False                 # focus ring only once the keyboard is used
        self._fitting = False
        self.auto_hidden: set[int] = set()   # columns out of the way while it's narrow
        self._theirs: QByteArray | None = None   # the person's columns, too wide for now
        self._fitted_width = -1
        self._row_h = 0
        self._status_widths: dict[str, int] = {}   # Status texts measured (cache)
        self._longest_status = 0                   # what the fitted widths were made for
        self._status_seen = -1                     # model.status_version looked at last
        self._drag: _Drag | None = None            # a left press on a row, maybe a drag
        self._drag_timer = QTimer(self)            # scrolls while dragging near an edge
        self._drag_timer.setInterval(_DRAG_SCROLL_MS)
        self._drag_timer.timeout.connect(self._drag_scroll)
        self.setHeader(_QueueHeader(self))
        self.setModel(proxy)
        self.setItemDelegate(_QueueDelegate(self))
        # A folder download's row opens (its arrow, or Right and Left) to
        # show a row for each file in it.
        self.setRootIsDecorated(True)
        self.setIndentation(_ICON + XS)
        self.setItemsExpandable(True)
        self.setExpandsOnDoubleClick(False)
        self.setUniformRowHeights(True)
        self.setAllColumnsShowFocus(True)
        self.setProperty(OWN_HIGHLIGHT, True)     # drawRow: the fill and the ring
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setDragEnabled(False)
        self.setMouseTracking(True)
        self.setFrameShape(QFrame.NoFrame)
        self.viewport().setAutoFillBackground(False)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setTextElideMode(Qt.ElideMiddle)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("Transfers list")
        self.setAccessibleDescription(
            "One row per download or upload, in the order they start. Enter shows details, "
            "Space pauses or resumes, Delete takes it off the list, Control with Up, Down, "
            "Home or End moves it in the queue, the Menu key shows what you can do. Right "
            "shows the files in a folder, Left hides them.")
        self._measure()
        header = self.header()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setSortIndicator(-1, Qt.AscendingOrder)       # the queue order
        self.setSortingEnabled(True)
        self._sweep = QTimer(self)
        self._sweep.setInterval(_SWEEP_MS)
        self._sweep.timeout.connect(self._sweep_tick)
        model.dataChanged.connect(self._sync_sweep)
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(0)
        self._hover_timer.timeout.connect(self._hover_again)
        for sig in (proxy.rowsInserted, proxy.rowsRemoved, proxy.modelReset, proxy.layoutChanged):
            sig.connect(self._rows_moved)
        # Status widens to the longest reason in the list (see fitted_widths):
        # looked at again once per burst of changes.
        self._content_timer = QTimer(self)
        self._content_timer.setSingleShot(True)
        self._content_timer.setInterval(0)
        self._content_timer.timeout.connect(self._refit_for_content)
        for sig in (model.dataChanged, model.rowsInserted, model.rowsRemoved, model.modelReset):
            sig.connect(self._content_changed)

    # -- geometry ------------------------------------------------------------
    def _measure(self) -> None:
        fm = self.fontMetrics()
        # The same compact rows as the server and "This computer" lists.
        self._row_h = max(list_row_height(self.font()), _ICON + 4)
        header = self.header()
        header.setFixedHeight(list_row_height(self.font()))
        header.setMinimumSectionSize(max(32, fm.horizontalAdvance("100%") + 2 * _PAD))

    def row_height(self) -> int:
        return self._row_h

    def button_size(self) -> int:
        """The side of the square action button at a row's end."""
        return max(18, self._row_h - 4)

    def button_room(self) -> int:
        """Room the last column always keeps at its end for the row's action
        button, so the button never covers its text and nothing shifts when
        the pointer comes by."""
        return self.button_size() + 2 * XS

    def bar_min_width(self) -> int:
        return 3 * self.fontMetrics().averageCharWidth() + 12

    def _text_width(self, *samples: str) -> int:
        """Room for the widest sample in a cell (a little slack: advances round)."""
        fm = self.fontMetrics()
        return max(fm.horizontalAdvance(s) for s in samples) + 2 * _PAD + 4

    def natural_widths(self) -> dict[int, tuple[int, int]]:
        """(comfortable, smallest) width of each column but Name, from the font."""
        fm = self.fontMetrics()
        cap = QFontMetrics(_header_font())
        text = self._text_width

        def title(col: int) -> int:
            return cap.horizontalAdvance(COLUMNS[col]) + 2 * _PAD + 14   # and the sort chevron

        pct = fm.horizontalAdvance("100%") + _BAR_GAP + 2 * _PAD
        place = _ICON + _ICON_GAP
        out = {
            COL_STATUS: (text("Waiting · 12th in line"), text("Downloading")),
            COL_PROGRESS: (self.bar_min_width() + 24 + pct, self.bar_min_width() + pct),
            COL_SIZE: (text("731 MB of 6.2 GB"), text("14.2 of 31.0 GB")),
            COL_SPEED: (text("88.8 MB/s"), text("88.8 MB/s")),
            COL_ETA: (text("about 12 min"), text("about 2 min")),
            COL_PLACE: (place + text("Media › TV Shows"), place + text("Downloads")),
        }
        widths = {col: (max(a, title(col)), max(b, title(col))) for col, (a, b) in out.items()}
        last = self.last_column()
        if last in widths:                       # where the row's action button sits
            wide, small = widths[last]
            widths[last] = (wide + self.button_room(), small + self.button_room())
        return widths

    def longest_status(self) -> int:
        """The width of the longest Status text in the list (the reason a
        transfer couldn't finish, a drive it waits for…)."""
        fm, cache = self.fontMetrics(), self._status_widths
        longest = 0
        for state in self._source.states():
            text = state.status
            width = cache.get(text)
            if width is None:
                if len(cache) > 4096:
                    cache.clear()
                width = cache[text] = fm.horizontalAdvance(text)
            longest = max(longest, width)
        return longest

    def status_cap(self) -> int:
        """The widest Status gets by itself ("within reason")."""
        return 2 * _PAD + 4 + 90 * self.fontMetrics().averageCharWidth()

    def name_min_width(self) -> int:
        return _ICON + _ICON_GAP + 2 * _PAD + 24 * self.fontMetrics().averageCharWidth()

    def _step_aside(self, available: int) -> None:
        """Too narrow for every column at its smallest: hide the least needed
        ones (Details and the row's tooltip still have them) rather than
        scroll sideways, and bring them back when there's room.  A column the
        person hid stays hidden."""
        header = self.header()
        for col in self.auto_hidden:
            header.setSectionHidden(col, False)
        self.auto_hidden = set()
        for col in _STEP_ASIDE:
            shown = [c for c in range(1, header.count()) if not header.isSectionHidden(c)]
            natural = self.natural_widths()
            need = self.name_min_width() + sum(natural[c][1] for c in shown)
            if need <= available:
                break
            if col in shown:
                header.setSectionHidden(col, True)
                self.auto_hidden.add(col)

    def show_every_column(self) -> None:
        """Bring back what _step_aside hid."""
        for col in self.auto_hidden:
            self.header().setSectionHidden(col, False)
        self.auto_hidden = set()

    def put_theirs_back(self) -> None:
        """The columns as the person sized them (the sort stays as it is)."""
        self.show_every_column()
        if self._theirs is not None:
            header = self.header()
            sort = header.sortIndicatorSection(), header.sortIndicatorOrder()
            header.restoreState(self._theirs)
            header.setSortIndicator(*sort)
            self._theirs = None

    def fit_theirs(self) -> None:
        """Columns the person sized stay as they are while they fit.  In a
        list too narrow for them they'd scroll sideways, so until there's room
        again they are fitted like the default ones."""
        header, available = self.header(), self.viewport().width()
        if self._fitting or not header.user_sized or available <= 0:
            return
        self._fitting = True
        try:
            self.put_theirs_back()
            last = self.last_column()            # it stretches: count what it needs
            need = sum(self.natural_widths()[c][1] if c == last and c != COL_NAME
                       else header.sectionSize(c)
                       for c in range(header.count()) if not header.isSectionHidden(c))
            if need > available:
                self._theirs = header.saveState()
                self._step_aside(available)
                for col, width in self.fitted_widths(available, self.longest_status()).items():
                    header.resizeSection(col, width)
        finally:
            self._fitting = False

    def person_state(self) -> QByteArray:
        """The header's state to remember: as it is with room for all of it."""
        header = self.header()
        if not self.auto_hidden and self._theirs is None:
            return header.saveState()
        with QSignalBlocker(header):
            now, aside, theirs = header.saveState(), self.auto_hidden, self._theirs
            self.put_theirs_back()
            if not header.user_sized:
                room = self.name_min_width() + sum(w for w, _ in self.natural_widths().values())
                for col, width in self.fitted_widths(room, 0).items():
                    header.resizeSection(col, width)
            state = header.saveState()
            header.restoreState(now)
            self.auto_hidden, self._theirs = aside, theirs
        return state

    def fitted_widths(self, available: int, longest: int | None = None) -> dict[int, int]:
        """The default widths of the shown columns for a list `available`
        pixels wide: every column at a comfortable width and the rest to
        Name.  With room to spare, Status widens to the longest reason on
        screen (longest_status(), or `longest` pixels; at least a short
        reason, at most status_cap()), while Name keeps room for about 44
        characters.  The last column keeps room for the row's action button.
        Short of room, To, Size, Time left, Progress and Status give some up
        first; shorter still, columns step aside (_step_aside)."""
        header = self.header()
        natural = self.natural_widths()
        widths = {col: wide for col, (wide, _small) in natural.items()
                  if not header.isSectionHidden(col)}
        name = available - sum(widths.values())
        short = self.name_min_width() - name
        for col in (COL_PLACE, COL_SIZE, COL_ETA, COL_PROGRESS, COL_STATUS):
            if short <= 0:
                break
            if col in widths:
                give = min(short, widths[col] - natural[col][1])
                widths[col] -= give
                short -= give
        roomy = _ICON + _ICON_GAP + 2 * _PAD + 44 * self.fontMetrics().averageCharWidth()
        # Give progress a usable scale on a wide screen. Keep the room for
        # filenames and a reason for any stalled transfer on smaller screens.
        if COL_PROGRESS in widths and name > roomy:
            extra = min(112, (name - roomy) // 3)
            widths[COL_PROGRESS] += extra
            name -= extra
        if COL_STATUS in widths and name > roomy:
            if longest is None:
                longest = self.longest_status()
            wide = max(self._text_width("Couldn't download · not enough free space"),
                       min(self.status_cap(), longest + 2 * _PAD + 4))
            widths[COL_STATUS] += max(0, min(name - roomy, wide - widths[COL_STATUS]))
        # With everything that can step aside gone, Name shortens too: a very
        # narrow list still never scrolls sideways.
        rest = available - sum(widths.values())
        widths[COL_NAME] = max(rest, _ICON + _ICON_GAP + 2 * _PAD
                               + 8 * self.fontMetrics().averageCharWidth())
        return widths

    def fit_columns(self, force: bool = False) -> None:
        """Give the columns their default widths for the list's width.  Once
        the person has resized a column (or their widths were restored),
        their widths stay."""
        header = self.header()
        if self._fitting or (header.user_sized and not force):
            return
        available = self.viewport().width()
        if available <= 0 or (available == self._fitted_width and not force):
            return
        self._fitting = True
        try:
            self._step_aside(available)
            self._status_seen = self._source.status_version
            self._longest_status = self.longest_status()
            for col, width in self.fitted_widths(available, self._longest_status).items():
                header.resizeSection(col, width)
            self._fitted_width = available
        finally:
            self._fitting = False

    def _content_changed(self, *_args) -> None:
        if (not self.header().user_sized and not self._content_timer.isActive()
                and self._source.status_version != self._status_seen):
            self._content_timer.start()

    def _refit_for_content(self) -> None:
        """A reason that couldn't fit appeared (or went): the default widths
        follow it, unless the person has chosen their own.  Progress ticks
        change no Status text, so they cost nothing here."""
        if self.header().user_sized or self._fitted_width <= 0:
            return
        if self._source.status_version == self._status_seen:
            return
        self._status_seen = self._source.status_version
        if self.longest_status() != self._longest_status:
            self.fit_columns(force=True)

    def widths_are_fitted(self) -> bool:
        """Are the shown columns the defaults for their total width?  (Then
        nobody chose them, and they may follow the window again.)  Status
        follows the reasons in the list and Name takes what is left, so
        widths fitted for other reasons than today's still count."""
        header = self.header()
        shown = {c: header.sectionSize(c) for c in range(header.count())
                 if not header.isSectionHidden(c)}
        total = sum(shown.values())
        if shown == self.fitted_widths(total):
            return True
        if COL_STATUS not in shown:
            return False
        low, high = self.fitted_widths(total, 0), self.fitted_widths(total, self.status_cap())
        fixed = [c for c in shown if c not in (COL_NAME, COL_STATUS)]
        # A few pixels off is an earlier version's default, not a choice.
        return (all(abs(shown[c] - low[c]) <= 8 and low[c] == high[c] for c in fixed)
                and low[COL_STATUS] <= shown[COL_STATUS] <= high[COL_STATUS])

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.fit_theirs()
        self.fit_columns()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.fit_columns()
        self._sync_sweep()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._sweep.stop()
        self._end_drag()
        super().hideEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.FontChange:
            self._status_widths.clear()
            self._measure()
            self.fit_columns(force=not self.header().user_sized)
        super().changeEvent(event)

    # -- rows ----------------------------------------------------------------------
    def row_at(self, index: QModelIndex) -> tuple[DownloadsModel, str] | None:
        """(source model, job id) for a view index."""
        if not index.isValid():
            return None
        src = self._proxy.mapToSource(index) if index.model() is self._proxy else index
        if src.internalId():                     # a file inside a folder
            return None
        jid = self._source.id_at(src.row())
        return (self._source, jid) if jid else None

    def file_at(self, index: QModelIndex) -> tuple[Job, FileRow] | None:
        """(the folder's job, the file's row) for a view index of a file
        inside a folder download, else None."""
        if not index.isValid():
            return None
        src = self._proxy.mapToSource(index) if index.model() is self._proxy else index
        return self._source.file_at(src)

    @staticmethod
    def _top_row(index: QModelIndex) -> int:
        """The row of a transfer's own index; -1 for a file in a folder or none."""
        return index.row() if index.isValid() and not index.parent().isValid() else -1

    def job_id_at(self, index: QModelIndex) -> str:
        found = self.row_at(index)
        return found[1] if found else ""

    def index_of(self, job_id: str, column: int = 0) -> QModelIndex:
        row = self._source.row_of(job_id)
        if row < 0:
            return QModelIndex()
        return self._proxy.mapFromSource(self._source.index(row, column))

    def selected_ids(self) -> list[str]:
        """The selected downloads, in the order shown."""
        rows = sorted(i.row() for i in self.selectionModel().selectedRows()
                      if not i.parent().isValid())          # never a file in a folder
        out = []
        for row in rows:
            jid = self.job_id_at(self._proxy.index(row, 0))
            if jid:
                out.append(jid)
        return out

    # -- painting ------------------------------------------------------------------
    def row_fill(self, selected: bool, hovered: bool) -> QColor:
        """The row's background: the card's own surface, the soft fill under
        the pointer, or the selection tint (the same whether or not the list
        has the focus).  Text colours are made readable against exactly this."""
        c = colors(self.palette())
        if selected:
            return mix(c.accent_soft, c.accent, 0.10) if hovered else c.accent_soft
        if hovered:
            return c.surface_hover
        return c.surface

    def last_column(self) -> int:
        """The logical index of the last column shown (where the button sits)."""
        header = self.header()
        visual = header._last_visual()
        return header.logicalIndex(visual) if visual >= 0 else COL_NAME

    def row_action(self, row: int) -> str:
        """The main action of the row shown at `row` (a key of ACTIONS, or '')."""
        jid = self.job_id_at(self._proxy.index(row, 0))
        st = self._source.state(jid) if jid else None
        return st.card.action if st is not None else ""

    def _row_context(self, row: int) -> tuple:
        selected = self.selectionModel().isRowSelected(row, QModelIndex())
        hovered = row == self._hover_row
        action = self.row_action(row)
        button = bool(action) and (action in ("pause", "resume", "retry") or selected or hovered)
        return (row, self.row_fill(selected, hovered), selected or hovered,
                self.last_column(), button)

    def cell_context(self, row: int, column: int) -> tuple[QColor, int]:
        """(the row's fill, room to leave at the cell's end for the button:
        always in the last column, whether or not the button shows, so its
        text never shifts or hides under it)."""
        ctx = self._painting
        if ctx is None or ctx[0] != row:
            ctx = self._row_context(row)
        _row, fill, _filled, last, _button = ctx
        return fill, (self.button_room() if column == last else 0)

    def shows_button(self, row: int) -> bool:
        """Hit testing uses exactly the same visibility as painting."""
        return 0 <= row < self._proxy.rowCount() and self._row_context(row)[4]

    def button_rect(self, row: int) -> QRect:
        """Where a row's action button is, in viewport coordinates: at the
        right edge of the last column shown, inside the row's rounded fill."""
        cell = self.visualRect(self._proxy.index(row, self.last_column()))
        if not cell.isValid():
            return QRect()
        size = self.button_size()
        right = min(cell.right(), self.viewport().width() - 1) - XS
        top = cell.top() + (cell.height() - size) // 2
        return QRect(right - size + 1, top, size, size)

    def _button_row_at(self, pos: QPoint) -> int:
        row = self._top_row(self.indexAt(pos))
        if row >= 0 and self.shows_button(row) and self.button_rect(row).contains(pos):
            return row
        return -1

    def drawRow(self, painter: QPainter, option, index) -> None:  # noqa: N802
        """The file list's row look: a rounded soft fill under the pointer,
        the accent tint when selected, a ring for the keyboard's row, and the
        row's action button at its end."""
        if index.parent().isValid():             # a file in a folder: plain, no button
            self._painting = None
            super().drawRow(painter, option, index)
            return
        row = index.row()
        c = colors(self.palette())
        ctx = self._row_context(row)
        _row, fill, filled, _last, button = ctx
        r = QRectF(2, option.rect.top(), self.viewport().width() - 4,
                   option.rect.height() - 1)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if filled:
            painter.setPen(Qt.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(r, RADIUS_SM, RADIUS_SM)
        if self._ring and self.hasFocus() and self._top_row(self.currentIndex()) == row:
            painter.setPen(QPen(c.focus, 2))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(r.adjusted(1, 1, -1, -1), RADIUS_SM, RADIUS_SM)
        painter.restore()
        self._painting = ctx
        try:
            super().drawRow(painter, option, index)
        finally:
            self._painting = None
        if button:
            self._paint_button(painter, row, fill, c)

    def drawBranches(self, painter: QPainter, rect: QRect, index) -> None:  # noqa: N802
        """Only a folder download with files listed gets anything here: its
        chevron (› shut, ⌄ open), in the list's muted ink on the row's fill;
        the style's own branch drawing is never used."""
        if index.parent().isValid() or not self.model().hasChildren(index):
            return
        ctx = self._painting
        fill = ctx[1] if ctx is not None else self.row_fill(False, False)
        colour = ink(colors(self.palette()), "muted", fill)
        if self.paint_log is not None:
            self.paint_log.append((self.job_id_at(index), "arrow", QColor(colour), QColor(fill)))
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        centre = QPointF(rect.right() - (_ICON + XS) / 2 + 2, rect.center().y() + 0.5)
        pen = QPen(colour, 1.6)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        x, y, h = centre.x(), centre.y(), 3.5
        if self.isExpanded(index):                  # ⌄
            points = [QPointF(x - h, y - h / 2), QPointF(x, y + h / 2), QPointF(x + h, y - h / 2)]
        else:                                       # ›
            points = [QPointF(x - h / 2, y - h), QPointF(x + h / 2, y), QPointF(x - h / 2, y + h)]
        painter.drawPolyline(points)
        painter.restore()

    def _paint_button(self, p: QPainter, row: int, fill: QColor, c: Colors) -> None:
        rect = self.button_rect(row)
        key = self.row_action(row)
        if not rect.isValid() or key not in ACTIONS:
            return
        names = ACTIONS[key][1]
        ic = _cached_icon("action:" + key, lambda: icon(*names))
        over = self._button_hover == row
        down = over and self._button_down == row
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(mix(fill, c.text, 0.22 if down else 0.14 if over else 0.07))
        p.drawRoundedRect(QRectF(rect), RADIUS_SM - 1, RADIUS_SM - 1)
        ic.paint(p, QRect(rect.left() + (rect.width() - _ICON) // 2,
                          rect.top() + (rect.height() - _ICON) // 2, _ICON, _ICON))
        p.restore()

    def _update_row(self, row: int) -> None:
        if row < 0 or row >= self._proxy.rowCount():
            return
        r = self.visualRect(self._proxy.index(row, 0))
        if r.isValid():
            self.viewport().update(QRect(0, r.top(), self.viewport().width(), r.height()))

    def _set_hover(self, row: int) -> None:
        if row != self._hover_row:
            old, self._hover_row = self._hover_row, row
            self._update_row(old)
            self._update_row(row)
        if row < 0:
            self._set_button_hover(-1)

    def _set_button_hover(self, row: int) -> None:
        if row != self._button_hover:
            old, self._button_hover = self._button_hover, row
            self._update_row(old)
            self._update_row(row)
            if row >= 0:
                self.viewport().setCursor(Qt.PointingHandCursor)
            else:
                self.viewport().unsetCursor()

    def _hover_from(self, pos) -> None:
        if self.is_dragging():
            self._set_hover(-1)             # the insertion line says it all
            return
        self._set_hover(self._top_row(self.indexAt(pos)))
        self._set_button_hover(self._button_row_at(pos))

    def _rows_moved(self, *_args) -> None:
        """Rows came or went: the hovered row number is stale.  Forget it now
        and look again once the burst is over (asking the view where a row
        is during a burst would lay out every row, once per row)."""
        self._hover_row = -1
        self._button_hover = self._button_down = -1
        if not self.is_dragging():
            self.viewport().unsetCursor()
        if not self._hover_timer.isActive():
            self._hover_timer.start()
        self._sync_sweep()

    def _hover_again(self) -> None:
        if self.is_dragging():
            self._drag_to(self._drag.pos)   # rows came or went under the line
            return
        pos = self.viewport().mapFromGlobal(QCursor.pos())
        if self.viewport().rect().contains(pos) and self.isVisible():
            self._hover_from(pos)

    # -- dragging rows to a new place in the queue ---------------------------------
    def is_dragging(self) -> bool:
        """Are rows being dragged right now?"""
        return self._drag is not None and self._drag.active

    def is_queue_order(self) -> bool:
        """Shown in the queue order (not sorted by a column)?"""
        return self.header().sortIndicatorSection() < 0

    def drag_distance(self) -> int:
        """How far a press must travel to drag rows: the desktop's setting,
        and never so little that a slightly shaky click moves anything."""
        return max(_MIN_DRAG, QGuiApplication.styleHints().startDragDistance())

    def drop_gap(self) -> int:
        """While dragging: the row the dragged rows would go before
        (rowCount() = the end), or -1 where dropping changes nothing."""
        return self._drag.gap if self.is_dragging() else -1

    def drop_line_y(self) -> int | None:
        """Where the insertion line is drawn (viewport y), or None."""
        gap = self.drop_gap()
        rows = self._proxy.rowCount()
        if gap < 0 or rows == 0:
            return None
        if gap < rows:
            return self.visualRect(self._proxy.index(gap, 0)).top()
        last = self._proxy.index(rows - 1, 0)
        shown = self._proxy.rowCount(last) if self.isExpanded(last) else 0
        if shown:                                 # below its files
            last = self._proxy.index(shown - 1, 0, last)
        return self.visualRect(last).bottom() + 1

    def _gap_at(self, y: int) -> int:
        """The gap between rows nearest the pointer at `y` (kept inside the
        list, so a pointer above or below it means the first or last rows
        shown): the row under it if in its top half, the next one if in its
        bottom half, the end below the last row."""
        rows = self._proxy.rowCount()
        if rows == 0:
            return -1
        y = max(0, min(y, self.viewport().height() - 1))
        idx = self.indexAt(QPoint(0, y))
        if not idx.isValid():
            return rows
        if idx.parent().isValid():               # among a folder's files: after the folder
            return idx.parent().row() + 1
        rect = self.visualRect(idx)
        return idx.row() + (1 if 2 * (y - rect.top()) >= rect.height() else 0)

    def _start_drag(self, pos: QPoint) -> None:
        drag = self._drag
        if not self.is_queue_order():
            drag.ignored = True                 # sorted: the panel says why
            self.drag_refused.emit(drag.job_id)
            return
        ids = self.selected_ids()
        if drag.job_id not in ids:
            ids = [drag.job_id]
        drag.active, drag.ids = True, ids
        self._set_hover(-1)
        self._set_button_hover(-1)
        self.viewport().setCursor(Qt.ClosedHandCursor)
        self._drag_to(pos)

    def _drag_to(self, pos: QPoint) -> None:
        """The pointer is at `pos` while dragging: move the insertion line
        there (or hide it where dropping changes nothing), and scroll when
        near an edge."""
        drag = self._drag
        drag.pos = pos
        gap = self._gap_at(pos.y())
        rows = self._proxy.rowCount()
        target = self.job_id_at(self._proxy.index(gap, 0)) if 0 <= gap < rows else ""
        order = self._source.ids()
        if gap < 0 or moved_before(order, drag.ids, target or None) == order:
            gap, target = -1, ""
        if (gap, target) != (drag.gap, drag.target):
            drag.gap, drag.target = gap, target
            self.viewport().update()
        if self._edge_step(pos.y()) and not self._drag_timer.isActive():
            self._drag_timer.start()

    def _edge_step(self, y: int) -> int:
        """Pixels to scroll per tick with the pointer at `y`: none in the
        middle, faster the closer to (or further past) the top or bottom."""
        height = self.viewport().height()
        zone = max(self._row_h, min(3 * self._row_h, height // 5))
        if y < zone:
            depth, way = zone - y, -1
        elif y > height - zone:
            depth, way = y - (height - zone), 1
        else:
            return 0
        return way * max(2, round(self._row_h * 0.5 * min(3.0, depth / zone)))

    def _drag_scroll(self) -> None:
        drag = self._drag
        step = self._edge_step(drag.pos.y()) if self.is_dragging() else 0
        bar = self.verticalScrollBar()
        before = bar.value()
        if step:
            bar.setValue(before + step)
        if bar.value() == before:
            self._drag_timer.stop()             # in the middle, or as far as it goes
            return
        self._drag_to(drag.pos)

    def _end_drag(self) -> None:
        """Forget the press (and the drag, if it became one)."""
        drag, self._drag = self._drag, None
        self._drag_timer.stop()
        if drag is not None and drag.active:
            self.viewport().unsetCursor()
            self.viewport().update()
            if not self._hover_timer.isActive():
                self._hover_timer.start()       # the row under the pointer, again

    def cancel_drag(self) -> None:
        """Escape (or the list losing the keyboard): no line, no move; the
        rest of the press is ignored until the button is let go."""
        drag = self._drag
        if drag is None or not drag.active:
            return
        self._end_drag()
        drag.active, drag.ignored, drag.gap, drag.target = False, True, -1, ""
        self._drag = drag

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        y = self.drop_line_y()
        if y is None:
            return
        # The insertion line: 2 px in the focus colour (the accent, at 3:1 on
        # the list), across the rows, with a small ring at its start.
        c = colors(self.palette())
        vp = self.viewport()
        y = max(3, min(y, vp.height() - 3))
        p = QPainter(vp)
        p.setRenderHint(QPainter.Antialiasing)
        pen = QPen(c.focus, 2)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        left = XS + 2
        p.drawLine(QPointF(left + 6, y), QPointF(vp.width() - XS - 1, y))
        p.setBrush(c.surface)
        p.drawEllipse(QPointF(left + 3, y), 3, 3)
        p.end()

    # The "working on it" sweep: only the visible rows that sweep repaint,
    # only their Progress cell, and only while the list is on screen.
    def _sync_sweep(self, *_args) -> None:
        want = bool(self._source.sweeping) and self.isVisible()
        if want and not self._sweep.isActive():
            self._sweep.start()
        elif not want and self._sweep.isActive():
            self._sweep.stop()

    def _sweep_tick(self) -> None:
        source, sweeping = self._source, self._source.sweeping
        if not sweeping or not self.isVisible():
            self._sweep.stop()
            return
        if self.header().isSectionHidden(COL_PROGRESS):
            return
        bottom = self.viewport().rect().height()
        idx = self.indexAt(QPoint(0, 0))
        while idx.isValid():                      # the rows on screen, files skipped
            rect = self.visualRect(idx)
            if rect.top() >= bottom:
                break
            if not idx.parent().isValid():
                cell = idx.siblingAtColumn(COL_PROGRESS)
                if source.id_at(self._proxy.mapToSource(cell).row()) in sweeping:
                    self.viewport().update(self.visualRect(cell))
            idx = self.indexBelow(idx)

    # -- mouse and keyboard --------------------------------------------------
    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        drag = self._drag
        if drag is not None and not event.buttons() & Qt.LeftButton:
            self._end_drag()                    # the release went elsewhere
            drag = None
        if drag is not None:
            if drag.active:
                self._drag_to(pos)
            else:
                self._hover_from(pos)
                if not drag.ignored and (pos - drag.origin).manhattanLength() >= self.drag_distance():
                    self._start_drag(pos)
            event.accept()                      # a press on a row never drag-selects
            return
        self._hover_from(pos)
        if self._button_down >= 0:
            event.accept()              # pressing a row's button: no drag-selecting
            return
        super().mouseMoveEvent(event)

    def viewportEvent(self, event) -> bool:  # noqa: N802
        etype = event.type()
        if etype == QEvent.Leave:
            self._set_hover(-1)
        elif etype == QEvent.ToolTip:
            row = self._button_row_at(event.pos())
            if row >= 0:
                jid = self.job_id_at(self._proxy.index(row, 0))
                job = self._source.job(jid)
                key = self.row_action(row)
                text = ACTIONS[key][0]
                tip = f"{text}\n{action_tip(key, job)}" if job is not None else text
                QToolTip.showText(event.globalPos(), plain_tooltip(tip), self.viewport(),
                                  self.button_rect(row))
                return True
        return super().viewportEvent(event)

    def scrollContentsBy(self, dx: int, dy: int) -> None:  # noqa: N802
        super().scrollContentsBy(dx, dy)
        pos = self.viewport().mapFromGlobal(QCursor.pos())
        if self.viewport().rect().contains(pos):
            self._hover_from(pos)

    def _press_button(self, event) -> bool:
        """A left press on a row's action button: hold it (it acts on release)."""
        if event.button() != Qt.LeftButton:
            return False
        pos = event.position().toPoint()
        self._hover_from(pos)
        row = self._button_row_at(pos)
        if row < 0:
            return False
        self._button_down = row
        self._update_row(row)
        event.accept()
        return True

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if self._ring:
            self._ring = False
            self._update_row(self.currentIndex().row())
        self._end_drag()
        if self._press_button(event):
            return
        if event.button() == Qt.LeftButton \
                and not event.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier):
            pos = event.position().toPoint()
            jid = self.job_id_at(self.indexAt(pos))
            if jid:
                self._drag = _Drag(pos, jid)    # a drag once it travels far enough
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        drag = self._drag
        if drag is not None and event.button() == Qt.LeftButton:
            if drag.active:
                self._drag_to(event.position().toPoint())
                ids, gap, target = drag.ids, drag.gap, drag.target
                self._end_drag()
                if gap >= 0:
                    self.drop_requested.emit(ids, target)
                event.accept()
                return
            self._drag = None
            if drag.ignored:                    # refused or cancelled: nothing changes
                event.accept()
                return
        if self._button_down >= 0 and event.button() == Qt.LeftButton:
            row, self._button_down = self._button_down, -1
            self._update_row(row)
            if self._button_row_at(event.position().toPoint()) == row:
                jid = self.job_id_at(self._proxy.index(row, 0))
                if jid:
                    self.action_requested.emit(jid)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        self._end_drag()
        if self._press_button(event):    # a quick second click on the button is a click
            return
        if event.button() == Qt.LeftButton:
            jid = self.job_id_at(self.indexAt(event.position().toPoint()))
            if jid:
                self.details_requested.emit(jid)
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802
        self._ring = event.reason() in _KEYBOARD_REASONS
        super().focusInEvent(event)
        self._update_row(self.currentIndex().row())

    def focusOutEvent(self, event) -> None:  # noqa: N802
        if event.reason() != Qt.PopupFocusReason:
            self.cancel_drag()
        super().focusOutEvent(event)
        self._update_row(self.currentIndex().row())

    def keyPressEvent(self, event) -> None:  # noqa: N802
        key = event.key()
        if self._drag is not None and self._drag.active:
            if key == Qt.Key_Escape:
                self.cancel_drag()
            event.accept()                      # nothing else while dragging
            return
        if not self._ring:
            self._ring = True
            self._update_row(self.currentIndex().row())
        plain = not event.modifiers() & ~Qt.KeypadModifier
        where = _MOVE_KEYS.get(key)
        if where and (event.modifiers() & ~Qt.KeypadModifier) == Qt.ControlModifier:
            sel = self.selectionModel()
            if not sel.hasSelection() and self.currentIndex().isValid():
                sel.select(self.currentIndex(), _SEL.ClearAndSelect | _SEL.Rows)
            if sel.hasSelection():
                self.move_requested.emit(where)
            event.accept()
            return
        if key in (Qt.Key_Return, Qt.Key_Enter) and plain:
            jid = self.job_id_at(self.currentIndex())
            if jid:
                self.details_requested.emit(jid)
            event.accept()
            return
        if key == Qt.Key_Space and plain:
            sel = self.selectionModel()
            if not sel.hasSelection() and self.currentIndex().isValid():
                sel.select(self.currentIndex(), _SEL.ClearAndSelect | _SEL.Rows)
            if sel.hasSelection():
                self.toggle_requested.emit()
            event.accept()
            return
        if (event.matches(QKeySequence.Delete) or key == Qt.Key_Delete
                or extra_delete_key(event) == "trash"):     # and ⌘⌫ on the Mac
            if self.selectionModel().hasSelection():
                self.remove_requested.emit()
            event.accept()
            return
        if event.matches(QKeySequence.Copy):
            if self.selectionModel().hasSelection():
                self.copy_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        if self.is_dragging():
            self.cancel_drag()                  # a right-click while dragging: never mind
            return
        if event.reason() == event.Reason.Mouse:
            if self._top_row(self.indexAt(event.pos())) < 0:
                return                            # empty space or a file: nothing to act on
            self.menu_requested.emit(event.globalPos())
            return
        if not self.selectionModel().hasSelection():
            current = self.currentIndex()
            if not current.isValid():
                return
            self.selectionModel().select(current, _SEL.ClearAndSelect | _SEL.Rows)
        self.menu_requested.emit(self.menu_anchor())

    def menu_anchor(self) -> QPoint:
        """Where the keyboard's menu opens: under the current row's name."""
        rect = self.visualRect(self.currentIndex())
        if not rect.isValid():
            return self.viewport().mapToGlobal(QPoint(XS, XS))
        x = min(max(rect.left(), 0) + 3 * L, self.viewport().width() - 1)
        return self.viewport().mapToGlobal(QPoint(x, rect.bottom()))


# ---- the panel -------------------------------------------------------------------
class DownloadsPanel(QWidget):
    """Header (title "Transfers", live summary, the Undo notice, Pause all /
    Resume all / Try all again / Clear finished) over the list of transfers."""

    details_requested = Signal(str)            # job id → the window opens DetailsDialog
    # Show on the server (a row's button or menu): the JOB ID.  The window
    # checks the job is for the server it is connected to, then shows
    # job.remote_path in the server pane.
    show_on_server_requested = Signal(str)

    def __init__(self, manager: JobManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._manager = manager
        self._places: dict[str, places.Place] = {}
        self._positions: dict[str, int] = {}
        # Taken off the list but not removed yet (Undo can still put them back):
        # job id -> PendingRemoval.  Their rows are out of the model.
        self._pending: dict[str, PendingRemoval] = {}
        self._undo_left = UNDO_MS
        # Replaceable, so tests and previews never launch a real file manager
        # or look at real folders.
        self.opener = open_in_file_manager
        self.folder_exists = fsinfo.is_folder
        self.setAccessibleName("Transfers")

        # header
        self.title = label("Transfers", "strong")
        self.summary = SummaryLine()
        self.summary.setAccessibleDescription("Transfers summary")
        self.undo_notice = UndoNotice()
        self.undo_notice.undo_clicked.connect(self.undo_removal)
        self.undo_notice.hovered.connect(self._notice_hovered)
        self.pause_button = self._header_button(
            ("media-playback-pause",), "Pause all",
            "Pause every transfer that is running or waiting. You can carry on later.")
        self.pause_button.clicked.connect(lambda: self._call_all("pause_all"))
        self.resume_button = self._header_button(
            ("media-playback-start",), "Resume all", "Carry on with every paused transfer.")
        self.resume_button.clicked.connect(lambda: self._call_all("resume_all"))
        self.retry_button = self._header_button(
            ("view-refresh",), "Try all again", "Try every transfer that couldn't finish again.")
        self.retry_button.clicked.connect(lambda: self._call_all("retry_all"))
        self.clear_button = self._header_button(
            ("edit-clear-history", "edit-clear-all"), "Clear finished",
            "Take finished transfers off this list. The files stay where they are.")
        self.clear_button.clicked.connect(self._clear_finished)
        # Start at a set time: "Start later…" whenever no time is set; once
        # one is, the notice says when, with Start now and Change….
        self.later_button = self._header_button(
            CLOCK_ICON, "Start later…",
            "Pick a time for transfers to start, for example tonight. What is waiting, "
            "and anything you download or upload before then, waits until that time.")
        self.later_button.clicked.connect(self._choose_time)
        self.schedule_notice = ScheduleNotice()
        self.schedule_notice.start_now_clicked.connect(self._start_now)
        self.schedule_notice.change_clicked.connect(self._choose_time)
        # Replaceable, so tests never open the dialog: returns the moment
        # picked (seconds since the epoch), or None for Cancel.
        self.ask_time = self._ask_time
        self.header = header_w = QWidget()
        header = QHBoxLayout(header_w)
        header.setContentsMargins(M, 0, S, 0)
        header.setSpacing(2)
        header.addWidget(self.title, 0, Qt.AlignVCenter)
        header.addSpacing(M - XS)
        header.addWidget(self.summary, 1, Qt.AlignVCenter)
        header.addSpacing(M - XS)
        header.addWidget(self.undo_notice, 0, Qt.AlignVCenter)
        header.addWidget(self.schedule_notice, 0, Qt.AlignVCenter)
        for button in (self.later_button, self.pause_button, self.resume_button,
                       self.retry_button, self.clear_button):
            header.addWidget(button, 0, Qt.AlignVCenter)
        # The header never changes height as its buttons and the notices come and go.
        header_w.setFixedHeight(max(self.title.sizeHint().height(),
                                    self.clear_button.sizeHint().height(),
                                    self.undo_notice.height(), self.schedule_notice.height()))

        # list
        self.model = DownloadsModel(self)
        self.proxy = _SortProxy(self)
        self.proxy.setSourceModel(self.model)
        self.view = QueueView(self.model, self.proxy)
        self.view.details_requested.connect(self.details_requested)
        self.view.remove_requested.connect(lambda: self._remove(self.selected_ids()))
        self.view.copy_requested.connect(lambda: self._copy_paths(self.selected_ids()))
        self.view.menu_requested.connect(self._show_menu)
        self.view.action_requested.connect(self._do_action)
        self.view.toggle_requested.connect(lambda: self._pause_or_resume(self.selected_ids()))
        self.view.move_requested.connect(self.move_selected)
        self.view.drop_requested.connect(lambda ids, target: self.drop_transfers(ids, target or None))
        self.view.drag_refused.connect(self._drag_refused)
        self.view.header().customContextMenuRequested.connect(self._show_columns_menu)
        self.view.expanded.connect(lambda idx: self._folder_shown(idx, True))
        self.view.collapsed.connect(lambda idx: self._folder_shown(idx, False))
        self._empty = EmptyLine()
        empty_page = QWidget()
        ep = QVBoxLayout(empty_page)
        ep.setContentsMargins(0, 0, 0, 0)
        ep.addWidget(self._empty)
        ep.addStretch(1)
        self._empty_page = empty_page
        self._stack = QStackedWidget()
        self._stack.addWidget(self.view)
        self._stack.addWidget(empty_page)
        # Small (about one line), so the panes above get the room at small
        # window sizes; the splitter decides how much more the list gets.
        self._stack.setMinimumHeight(self._empty.sizeHint().height())
        self.view.setMinimumHeight(self._empty.sizeHint().height())
        self.card = Card(padding=0, spacing=0)
        set_role(self.card, "pane")
        self.card.body.addWidget(self._stack)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(2)
        root.addWidget(header_w)
        root.addWidget(self.card, 1)
        QWidget.setTabOrder(self.undo_notice.undo_button, self.schedule_notice.start_button)
        QWidget.setTabOrder(self.schedule_notice.start_button, self.schedule_notice.change_button)
        QWidget.setTabOrder(self.schedule_notice.change_button, self.later_button)
        QWidget.setTabOrder(self.later_button, self.pause_button)
        QWidget.setTabOrder(self.pause_button, self.resume_button)
        QWidget.setTabOrder(self.resume_button, self.retry_button)
        QWidget.setTabOrder(self.retry_button, self.clear_button)
        QWidget.setTabOrder(self.clear_button, self.view)

        # Ctrl+Z anywhere in the panel puts back what was just removed.
        self._undo_shortcut = QShortcut(QKeySequence(QKeySequence.Undo), self)
        self._undo_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        self._undo_shortcut.activated.connect(self.undo_removal)
        self._undo_timer = QTimer(self)
        self._undo_timer.setSingleShot(True)
        self._undo_timer.timeout.connect(self._undo_expired)

        self._header_timer = QTimer(self)
        self._header_timer.setSingleShot(True)
        self._header_timer.setInterval(0)
        self._header_timer.timeout.connect(self._refresh_header)
        self._positions_timer = QTimer(self)
        self._positions_timer.setSingleShot(True)
        self._positions_timer.setInterval(0)
        self._positions_timer.timeout.connect(self._apply_positions)
        # "Show the new transfer" is done once per burst (a 100-item download
        # adds 100 rows in one go), not once per row.
        self._reveal_id = ""
        self._reveal_timer = QTimer(self)
        self._reveal_timer.setSingleShot(True)
        self._reveal_timer.setInterval(0)
        self._reveal_timer.timeout.connect(lambda: self._reveal(self._reveal_id))
        # "(in 4 h)" follows the clock while a time is set.
        self._schedule_timer = QTimer(self)
        self._schedule_timer.setInterval(SCHEDULE_TICK_MS)
        self._schedule_timer.timeout.connect(self._refresh_schedule)
        # Short of room, header buttons show just their icons (_fit_header),
        # worked out once the header has its new layout.
        self._fit_key: tuple = ()
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.setInterval(0)
        self._fit_timer.timeout.connect(lambda: self._fit_header(force=True))
        self.summary.resized.connect(self._fit_timer.start)

        for sig in (self.model.rowsInserted, self.model.rowsRemoved, self.model.modelReset):
            sig.connect(self._sync_empty)
        manager.job_added.connect(self._on_added)
        manager.job_changed.connect(self._on_changed)
        manager.job_removed.connect(self._on_removed)
        manager.jobs_reset.connect(self._rebuild)
        manager.order_changed.connect(self._on_order_changed)
        manager.schedule_changed.connect(self._schedule_header)
        self._rebuild()

    # ---- contract ----------------------------------------------------
    def summary_text(self) -> str:
        return summary_for(self._shown_jobs(), self._place)

    def header_state(self) -> str:
        """The list's column widths, hidden columns and sort, as text to keep
        in the settings (base64 of QHeaderView.saveState()).  Columns that only
        stepped aside for a narrow window are saved as shown."""
        return bytes(self.view.person_state().toBase64()).decode("ascii")

    def restore_header_state(self, state: str) -> None:
        """Put back what header_state() returned: the sort, hidden columns
        and the widths the person chose (default widths saved from another
        window size are fitted to this one).  Anything that isn't a state
        saved by this list (empty, damaged, another version) is ignored and
        the list keeps its own layout.  States saved before the "Save to"
        column was renamed "To" restore as they are: same columns, same order."""
        if not state or not isinstance(state, str):
            return
        try:
            raw = base64.b64decode(state.strip(), validate=True)
        except (ValueError, TypeError):           # binascii.Error is a ValueError
            return
        if not header_state_is_valid(raw, len(COLUMNS)):
            return
        header = self.view.header()
        self.view.put_theirs_back()
        before = header.saveState()
        if not header.restoreState(QByteArray(raw)) or not self._header_is_sane():
            header.restoreState(before)
            return
        # Widths the person chose stay as they are; default widths saved from
        # another window size follow this one instead.
        header.user_sized = not self.view.widths_are_fitted()
        self.view.fit_theirs()
        if not header.user_sized:
            self.view.fit_columns(force=True)
        self.view.sortByColumn(header.sortIndicatorSection(), header.sortIndicatorOrder())

    def reset_columns(self) -> None:
        """Every column back, at the default widths, in the queue order."""
        header = self.view.header()
        self.view.put_theirs_back()
        for col in range(len(COLUMNS)):
            header.setSectionHidden(col, False)
        header.user_sized = False
        self.view.sortByColumn(-1, Qt.AscendingOrder)
        self.view.fit_columns(force=True)

    # ---- the queue order -------------------------------------------------
    def is_queue_order(self) -> bool:
        """Are the rows shown in the queue order (not sorted by a column)?"""
        return self.view.is_queue_order()

    def show_queue_order(self) -> None:
        """Show the rows in the queue order again (no column's sort)."""
        if not self.is_queue_order():
            self.view.sortByColumn(-1, Qt.AscendingOrder)

    def can_move(self, job_ids: Iterable[str] | str, where: str) -> bool:
        """Would moving these transfers ("top", "up", "down", "bottom")
        change the order of the list?"""
        ids = [job_ids] if isinstance(job_ids, str) else list(job_ids)
        order = self.model.ids()
        return moved_order(order, ids, where) != order

    def move_selected(self, where: str) -> bool:
        """Move the selected transfers (Ctrl + a key, or the menu)."""
        return self.move_transfers(self.selected_ids(), where)

    def move_transfers(self, job_ids: Iterable[str] | str, where: str) -> bool:
        """Move these transfers as one block, keeping their order: to the
        "top", one place "up", one place "down" or to the "bottom" of the
        queue (manager.move).  Sorted by a column, the list shows the queue
        order again first, so the result is in view.  The moved rows end up
        selected and in view.  True if anything moved."""
        ids = [job_ids] if isinstance(job_ids, str) else list(job_ids)
        ids = [i for i in ids if self.model.has(i)]
        if not ids or where not in MOVE_ACTIONS:
            return False
        self.show_queue_order()
        order = self.model.ids()
        new = moved_order(order, ids, where)
        if new == order:
            self._after_move(ids, where)        # already there: still show them
            return False
        if self._pending and where in ("up", "down"):
            # Rows behind "Undo" are hidden: "one place" means one row shown,
            # so name the row the block now goes before.
            end = max(new.index(i) for i in ids) + 1
            moved = self._manager.move_before(ids, new[end] if end < len(new) else None)
        else:
            moved = self._manager.move(ids, where)
        self._after_move(ids, where)
        return moved

    def drop_transfers(self, job_ids: Iterable[str], target_id: str | None) -> bool:
        """Dragged rows dropped just before the row `target_id` (None: after
        the last row): manager.move_before.  True if anything moved."""
        ids = [i for i in job_ids if self.model.has(i)]
        if not ids or (target_id is not None and not self.model.has(target_id)):
            return False
        self.show_queue_order()
        moved = self._manager.move_before(ids, target_id)
        self._after_move(ids, "up")
        return moved

    def _after_move(self, ids: list[str], where: str) -> None:
        """The moved rows stay selected, and in view."""
        self.select(ids)
        if where in ("down", "bottom"):
            self._reveal(ids[-1])
        self._reveal(ids[0])

    def _on_order_changed(self) -> None:
        """The queue has a new order: the rows follow it (one layout change,
        the selection kept), and the places in line are said at once."""
        ids = [j.id for j in self._shown_jobs() if self.model.has(j.id)]
        if len(ids) != self.model.rowCount():
            self._rebuild()                     # out of step: start afresh
            return
        self.model.reorder(ids)
        self._update_positions()
        self._apply_positions()

    def _drag_refused(self, job_id: str) -> None:
        """Rows dragged while the list is sorted by a column: say how to
        put them in a new order instead."""
        self._hint(job_id, sorted_hint(self.view.header().sortIndicatorSection()))

    def commit_pending_removals(self) -> None:
        """Remove for real (``manager.remove``) whatever is still waiting
        behind "Undo", at once.  The window calls this when quitting, before
        ``manager.shutdown()``, so a removal is never lost (and the item
        never comes back, paused, next time).  Safe to call any time."""
        self._undo_timer.stop()
        if not self._pending:
            self._hide_notice()
            return
        batch, self._pending = self._pending, {}
        self._hide_notice()
        for job_id in batch:
            self._call("remove", job_id)        # a job the manager no longer has is ignored

    def undo_removal(self) -> None:
        """Put back what was just taken off the list (the notice's Undo, or
        Ctrl+Z), untouched: those that were going were only paused meanwhile
        and carry on; the others come back as they were."""
        if not self._pending:
            return
        batch, self._pending = self._pending, {}
        focus_back = self.undo_notice.undo_button.hasFocus()
        self._hide_notice()
        restored: list[tuple[Job, PendingRemoval]] = []
        self._update_positions()
        for job in list(self._manager.jobs):      # queue order
            pending = batch.get(job.id)
            if pending is not None and not self.model.has(job.id):
                self._insert_row(job)
                restored.append((job, pending))
        for job, pending in restored:
            if pending.resume and job.phase in PAUSED_LOOK:
                self._call("enqueue_again", job.id)
        self._schedule_header()
        if restored:
            ids = [job.id for job, _ in restored]
            self.select(ids)
            self._reveal(ids[0])
            if focus_back and self.view.isVisible():
                self.view.setFocus(Qt.OtherFocusReason)

    # ---- extras (handy for the window and for tests) -----------------
    def job_ids(self) -> list[str]:
        """Every transfer's id, in the order the list shows them."""
        self._settle()
        proxy, view = self.proxy, self.view
        return [view.job_id_at(proxy.index(row, 0)) for row in range(proxy.rowCount())]

    def row_for(self, job_id: str) -> int:
        """The transfer's row as shown (after sorting), or -1."""
        self._settle()
        idx = self.view.index_of(job_id)
        return idx.row() if idx.isValid() else -1

    def state_for(self, job_id: str) -> RowState | None:
        self._settle()
        return self.model.state(job_id)

    def status_text(self, job_id: str) -> str:
        """The Status column: 'Downloading', 'Uploading', 'Waiting · next in line' …"""
        st = self.state_for(job_id)
        return st.status if st else ""

    def status_line(self, job_id: str) -> str:
        """The whole status line, as Details and the row's tooltip say it."""
        st = self.state_for(job_id)
        return st.card.line if st else ""

    def action_for(self, job_id: str) -> str:
        """The row's main action: pause | resume | retry | open | show | ''."""
        st = self.state_for(job_id)
        return st.card.action if st else ""

    def cell_text(self, job_id: str, column: int | str) -> str:
        """What a column shows for a transfer (by index or title; the old
        title "Save to" still means the To column)."""
        if isinstance(column, str):
            col = COL_PLACE if column == "Save to" else COLUMNS.index(column)
        else:
            col = column
        self._settle()
        return self.model.text(job_id, col)

    def row_texts(self, job_id: str) -> dict[str, str]:
        """Every column's text for a transfer, by column title."""
        self._settle()
        return {title: self.model.text(job_id, col) for col, title in enumerate(COLUMNS)}

    def file_rows(self, job_id: str) -> list[dict[str, str]]:
        """The rows of the files in a folder download, in the order shown,
        each by column title (the columns a file fills: Name, Status,
        Progress, Size, Speed)."""
        parent = self.view.index_of(job_id)
        out = []
        for row in range(self.proxy.rowCount(parent)):
            idx = self.proxy.index(row, 0, parent)
            out.append({COLUMNS[col]: self.proxy.data(idx.siblingAtColumn(col)) or ""
                        for col in (COL_NAME, COL_STATUS, COL_PROGRESS, COL_SIZE, COL_SPEED)})
        return out

    def show_files(self, job_id: str, shown: bool = True) -> bool:
        """Open (or close) a folder download's row, as its arrow does.  False
        if it has no files to show."""
        idx = self.view.index_of(job_id)
        if not idx.isValid() or not self.proxy.rowCount(idx):
            return False
        self.view.setExpanded(idx, shown)
        return True

    def files_shown(self, job_id: str) -> bool:
        return self.view.isExpanded(self.view.index_of(job_id))

    def _folder_shown(self, index: QModelIndex, shown: bool) -> None:
        jid = self.view.job_id_at(index)
        if not jid:
            return
        if not shown:
            self.model.expanded.discard(jid)
            return
        self.model.expanded.add(jid)
        # A folder that isn't running is measured now, file by file (a
        # running one is at every check), then its rows show it.
        self._manager.measure_files(jid)
        self.model.sync_files(jid)

    def selected_ids(self) -> list[str]:
        return self.view.selected_ids()

    def select(self, job_ids: Iterable[str]) -> None:
        """Select these transfers (and only these); the first becomes current."""
        sel = self.view.selectionModel()
        sel.clearSelection()
        first = None
        for jid in job_ids:
            idx = self.view.index_of(jid)
            if idx.isValid():
                sel.select(idx, _SEL.Select | _SEL.Rows)
                if first is None:
                    first = idx
        if first is not None:
            sel.setCurrentIndex(first, _SEL.NoUpdate)

    def is_empty_state(self) -> bool:
        return self._stack.currentWidget() is self._empty_page

    def empty_text(self) -> str:
        return self._empty.text()

    def undo_notice_text(self) -> str:
        """'Removed “holiday.mkv” · Undo' while a removal can be undone, else ''."""
        return self.undo_notice.text() if not self.undo_notice.isHidden() else ""

    def pending_removals(self) -> list[str]:
        """Ids taken off the list that Undo can still put back."""
        return list(self._pending)

    def menu_for(self, job_ids: Iterable[str] | str) -> QMenu | None:
        """The right-click menu for these transfers (the selection), offering
        only what applies to them; the row's main action comes first."""
        ids = [job_ids] if isinstance(job_ids, str) else list(job_ids)
        jobs = [j for j in (self.model.job(i) for i in ids) if j is not None]
        if not jobs:
            return None
        ids = [j.id for j in jobs]
        many = len(jobs) > 1
        by_id = {j.id: j for j in jobs}

        def having(action: str) -> list[str]:
            return [j.id for j in jobs if self.model.state(j.id).card.action == action]

        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        pause, resume, retry = having("pause"), having("resume"), having("retry")
        for key, chosen, method in (("pause", pause, "pause"),
                                    ("resume", resume, "enqueue_again"),
                                    ("retry", retry, "enqueue_again")):
            if chosen:
                text, names, _tip = ACTIONS[key]
                act = menu.addAction(icon(*names), text,
                                     lambda m=method, c=tuple(chosen): self._call_each(m, c))
                act.setToolTip(action_tip(key, [by_id[i] for i in chosen]))
        if pause or resume or retry:
            menu.addSeparator()
        if not any(j.is_upload for j in jobs) and len({j.destination for j in jobs}) == 1:
            text, names, tip = ACTIONS["open"]
            act = menu.addAction(icon(*names), text, lambda: self._open_folder(ids[0]))
            act.setToolTip(tip)
        if not many:
            job = jobs[0]
            text, names, _tip = ACTIONS["show"]
            act = menu.addAction(icon(*names), text,
                                 lambda: self.show_on_server_requested.emit(job.id))
            act.setToolTip(action_tip("show", job))
            details = menu.addAction(icon("documentinfo", "document-properties", "help-about"),
                                     "Details", lambda: self.details_requested.emit(ids[0]))
            menu.setDefaultAction(details)            # what double-click does
        copy = menu.addAction(icon("edit-copy"),
                              "Copy server paths" if many else "Copy server path",
                              lambda: self._copy_paths(ids))
        # The list's own keys, shown as a hint; they act only inside the menu.
        copy.setShortcut(QKeySequence.Copy)
        copy.setShortcutContext(Qt.WidgetShortcut)
        copy.setShortcutVisibleInContextMenu(True)
        # Their place in the queue: offered whenever moving changes it (in
        # the queue order, even while the list is sorted by a column).
        menu.addSeparator()
        for where, (text, names, keys) in MOVE_ACTIONS.items():
            can = self.can_move(ids, where)
            act = menu.addAction(icon(*names), text,
                                 lambda w=where: self.move_transfers(ids, w))
            act.setShortcut(QKeySequence(keys))
            act.setShortcutContext(Qt.WidgetShortcut)
            act.setShortcutVisibleInContextMenu(True)
            act.setEnabled(can)
            act.setToolTip(move_tip(where, jobs, can))
        menu.addSeparator()
        remove = menu.addAction(icon("list-remove", "edit-delete-remove"), "Remove from list",
                                lambda: self._remove(ids))
        set_delete_shortcut(remove, QKeySequence.Delete)
        remove.setShortcutContext(Qt.WidgetShortcut)
        remove.setShortcutVisibleInContextMenu(True)
        remove.setToolTip(remove_tip(jobs))
        return menu

    def columns_menu(self) -> QMenu:
        """The column titles' right-click menu: the queue order (ticked
        when no column sorts the list), show or hide columns, reset."""
        header = self.view.header()
        menu = QMenu(self)
        order = menu.addAction("Queue order", self.show_queue_order)
        order.setCheckable(True)
        order.setChecked(self.is_queue_order())
        order.setToolTip("Show the transfers in the order they start in. Drag them, or "
                         "right-click them and choose Move up or Move down, to change it.")
        menu.addSeparator()
        for col in _HIDEABLE:
            act = menu.addAction(COLUMNS[col])
            act.setCheckable(True)
            act.setChecked(not header.isSectionHidden(col) or col in self.view.auto_hidden)
            act.toggled.connect(lambda on, c=col: self._show_column(c, on))
        menu.addSeparator()
        menu.addAction("Reset columns", self.reset_columns).setToolTip(
            "Every column back at its usual width, with the transfers in queue order.")
        menu.setToolTipsVisible(True)
        return menu

    # ---- building ----------------------------------------------------
    def _header_button(self, names: tuple[str, ...], text: str, tip: str) -> IconButton:
        button = RingButton(icon(*names), tip, text)
        button.setFocusPolicy(Qt.StrongFocus)
        button.hide()
        return button

    def _header_is_sane(self) -> bool:
        header = self.view.header()
        return (header.count() == len(COLUMNS) and not header.isSectionHidden(COL_NAME)
                and -1 <= header.sortIndicatorSection() < len(COLUMNS)
                and all(header.sectionSize(c) > 0 for c in range(len(COLUMNS))
                        if not header.isSectionHidden(c)))

    def _show_column(self, col: int, on: bool) -> None:
        header = self.view.header()
        self.view.put_theirs_back()
        header.setSectionHidden(col, not on)
        self.view.fit_theirs()
        if not header.user_sized:
            self.view.fit_columns(force=True)

    def _place(self, destination: str) -> places.Place:
        # describe() asks the system about mounts; once per destination is plenty.
        place = self._places.get(destination)
        if place is None:
            place = self._places[destination] = describe_place(destination)
        return place

    def _job_place(self, job: Job) -> places.Place | None:
        """Where a download goes on this computer; None for an upload (its
        destination is a folder on the server, never looked up here)."""
        return None if job.is_upload else self._place(job.destination)

    def _state(self, job: Job) -> RowState:
        eta = move_eta(job)
        meter = _MOVE_METERS.get(job.id)
        rate = meter.rate if meter is not None and eta is not None else 0.0
        return row_state(job, self._positions.get(job.id, 0), self._job_place(job), eta, rate)

    def _target(self, job: Job) -> Target:
        return target_for(job, self._job_place(job))

    def _shown_jobs(self) -> list[Job]:
        """manager.jobs without the ones waiting behind "Undo"."""
        jobs = self._manager.jobs
        if not self._pending:
            return jobs
        return [j for j in jobs if j.id not in self._pending]

    def _rebuild(self) -> None:
        jobs = self._manager.jobs
        if self._pending:                       # a reload: keep only what is still there
            known = {j.id for j in jobs}
            for jid in [jid for jid in self._pending if jid not in known]:
                del self._pending[jid]
            self._show_notice()
        self._places.clear()
        self._positions_timer.stop()
        self._positions = queue_positions(jobs)
        self.model.reset([(job, self._state(job), self._target(job))
                          for job in self._shown_jobs()])
        self._sync_empty()
        self._refresh_header()

    def _sync_empty(self, *_args) -> None:
        want = self._empty_page if self.model.rowCount() == 0 else self.view
        if self._stack.currentWidget() is not want:
            self._stack.setCurrentWidget(want)

    # ---- manager signals ---------------------------------------------
    def _source_row_for(self, job: Job) -> int:
        """Where a new row goes in the queue order: after every transfer
        that comes before it in manager.jobs."""
        jobs = self._manager.jobs
        if jobs and jobs[-1] is job:              # the usual case: joins the end
            return self.model.rowCount()
        row = 0
        for other in jobs:
            if other is job:
                break
            if self.model.has(other.id):
                row += 1
        return row

    def _insert_row(self, job: Job) -> None:
        self.model.insert(self._source_row_for(job), job, self._state(job), self._target(job))

    def _on_added(self, job_id: str) -> None:
        if job_id in self._pending:
            return
        if self.model.has(job_id):
            self._on_changed(job_id)
            return
        # The manager normally signals immediately after appending. Avoid
        # searching and renumbering the entire list for each file in a drop.
        jobs = self._manager.jobs
        if jobs and jobs[-1].id == job_id:
            job = jobs[-1]
            if job.phase is Phase.QUEUED and not job.waiting_reason:
                self._positions[job_id] = len(self._positions) + 1
        else:
            job = self._manager.find(job_id)
            if job is None:
                return
            self._update_positions()
        self._insert_row(job)
        self._schedule_header()
        self._reveal_id = job_id              # the last one added wins
        if not self._reveal_timer.isActive():
            self._reveal_timer.start()

    def _reveal(self, job_id: str) -> None:
        idx = self.view.index_of(job_id)
        if idx.isValid():
            self.view.scrollTo(idx, QAbstractItemView.EnsureVisible)

    def _on_changed(self, job_id: str) -> None:
        if job_id in self._pending:
            job = self._manager.find(job_id)
            if job is not None and job.phase in GOING:
                # Set going again from elsewhere (Resume in its details, say):
                # it is wanted after all, so it comes back into view.
                del self._pending[job_id]
                self._update_positions()
                self._insert_row(job)
                self._show_notice()
                self._schedule_header()
            return
        job = self.model.job(job_id)
        if job is None:
            if self._manager.find(job_id) is not None:
                self._on_added(job_id)
            return
        old = self.model.state(job_id)
        # Places in line change only when a waiting transfer starts, stops
        # waiting or joins; never on a progress tick.
        if old is None or old.card.phase is not job.phase or job.phase is Phase.QUEUED:
            self._update_positions()
        self.model.update(job_id, self._state(job))
        self._schedule_header()

    def _on_removed(self, job_id: str) -> None:
        forget_move(job_id)
        if self._pending.pop(job_id, None) is not None:
            self._show_notice()               # one fewer behind "Undo" (or none: it goes)
        self.model.remove(job_id)
        self._update_positions()
        self._schedule_header()

    def _update_positions(self) -> None:
        """Coalesce a burst (Pause all, Resume all, etc.) into one recount."""
        if not self._positions_timer.isActive():
            self._positions_timer.start()

    def _apply_positions(self) -> None:
        self._positions_timer.stop()
        old = self._positions
        self._positions = queue_positions(self._manager.jobs)
        for jid in old.keys() | self._positions.keys():
            if old.get(jid) != self._positions.get(jid):
                job = self.model.job(jid)
                if job is not None and job.phase is Phase.QUEUED:
                    self.model.update(jid, self._state(job))

    def _settle(self) -> None:
        """Make synchronous reads see the same positions as the next paint."""
        if self._positions_timer.isActive():
            self._apply_positions()

    def _schedule_header(self) -> None:
        if not self._header_timer.isActive():
            self._header_timer.start()

    def _refresh_header(self) -> None:
        jobs = self._shown_jobs()
        self.summary.set_summary(summary_parts(jobs, self._place))
        going = sum(1 for j in jobs if j.phase in GOING)
        paused = sum(1 for j in jobs if j.phase in PAUSED_LOOK)
        failed = sum(1 for j in jobs if j.phase is Phase.FAILED)
        done = any(j.phase is Phase.DONE for j in jobs)
        # "Start later…" whenever no time is set, an empty list too: the time
        # can be picked before anything is added ("download this tonight").
        later = not self._refresh_schedule()
        for button, show in ((self.later_button, later),
                             (self.pause_button, going >= 2),
                             (self.resume_button, paused >= 2),
                             (self.retry_button, failed >= 2),
                             (self.clear_button, done)):
            if button.isHidden() == show:
                if not show and button.hasFocus():
                    self.view.setFocus(Qt.OtherFocusReason)   # don't lose the keyboard
                button.setVisible(show)
        self._fit_header()

    def _header_buttons(self) -> tuple[RingButton, ...]:
        """The header's buttons, in the order they give up their words when
        short of room: the newest first, Pause all last."""
        return (self.later_button, self.clear_button, self.retry_button, self.resume_button,
                self.pause_button)

    def _fit_header(self, force: bool = False) -> None:
        """Short of room, the notice of a set time leaves out "(in 4 h)",
        then header buttons show just their icons (their words lead the
        tooltip), Start later… first, so the summary keeps what matters:
        what is under way and what couldn't finish.  Wide enough, they show
        it all again.  Nothing is done when neither the room, the summary
        nor what is shown changed (a progress tick)."""
        parts = (self.schedule_notice, *self._header_buttons())
        need = self.summary.essential_width()
        key = (need, tuple(p.isHidden() for p in parts), self.undo_notice.isHidden())
        if key == self._fit_key and not force:
            return
        self._fit_key = key
        layout = self.header.layout()
        if layout is not None:
            layout.activate()                     # the room as the header has it now
        # The summary's room if everything shown were whole.
        room = self.summary.width() - sum(p.saved_width() for p in parts
                                          if p.is_compact() and not p.isHidden())
        for part in parts:
            compact = not part.isHidden() and room < need
            if compact:
                room += part.saved_width()
            part.set_compact(compact)

    # ---- start at a set time -----------------------------------------
    def _schedule_words(self) -> tuple[str, str]:
        """('Starts at 23:00', ' (in 4 h)') while a time is set, else ('', '')."""
        when = self._manager.start_at
        if when is None:
            return "", ""
        now = self._manager.now()
        return (f"Starts {start_words(when, now) or 'later'}",
                f" ({in_words(when - now, short=True)})")

    def schedule_text(self) -> str:
        """'Starts at 23:00 (in 4 h)' while a time is set, else ''."""
        return "".join(self._schedule_words())

    def _refresh_schedule(self) -> bool:
        """Show (or hide) the notice saying when the waiting transfers start;
        True while a time is set."""
        words, until = self._schedule_words()
        text = words + until
        notice = self.schedule_notice
        if text:
            notice.set_text(words, until)
            if not self._schedule_timer.isActive():
                self._schedule_timer.start()
        else:
            self._schedule_timer.stop()
        if notice.isHidden() == bool(text):
            if not text and (notice.start_button.hasFocus() or notice.change_button.hasFocus()):
                self.view.setFocus(Qt.OtherFocusReason)       # don't lose the keyboard
            notice.setVisible(bool(text))
        return bool(text)

    def _ask_time(self) -> float | None:
        """The Start later dialog: the moment picked, or None (Cancel)."""
        jobs = self._shown_jobs()
        waiting = [j for j in jobs if j.phase in WAITING]
        running = sum(1 for j in jobs if j.phase.is_active)
        dialog = ScheduleDialog(self.window(), current=self._manager.start_at,
                                waiting=len(waiting), running=running,
                                what=noun(waiting) if waiting else "transfer",
                                clock=self._manager.now)
        when = dialog.chosen() if dialog.exec() == QDialog.Accepted else None
        let_go(dialog)
        return when

    def _choose_time(self) -> None:
        """Start later… / Change…: ask for a time and set it."""
        when = self.ask_time()
        if when is None:
            return
        self._manager.schedule_start(when)
        keyboard = self.later_button.hasFocus() or self.schedule_notice.change_button.hasFocus()
        self._refresh_header()
        if keyboard and self.schedule_notice.isVisible():
            # The keyboard stays with what now says when.
            self.schedule_notice.change_button.setFocus(Qt.OtherFocusReason)

    def _start_now(self) -> None:
        """Start now: forget the set time; what waits starts straight away."""
        self._manager.schedule_start(None)
        self._refresh_header()

    # ---- the Undo notice ---------------------------------------------
    def _show_notice(self) -> None:
        """Say what is waiting behind Undo (or take the notice away)."""
        batch = list(self._pending.values())
        if not batch:
            self._hide_notice()
            return
        self.undo_notice.set_removed([p.name for p in batch], undo_tip(batch))
        if self.undo_notice.isHidden():
            self.undo_notice.show()
            if QAccessible.isActive():          # screen readers: say it once, politely
                QAccessible.updateAccessibility(
                    QAccessibleEvent(self.undo_notice, QAccessible.Event.Alert))

    def _hide_notice(self) -> None:
        self._undo_timer.stop()
        if self.undo_notice.isHidden():
            return
        if self.undo_notice.undo_button.hasFocus() and self.view.isVisible():
            self.view.setFocus(Qt.OtherFocusReason)
        self.undo_notice.hide()

    def _notice_hovered(self, inside: bool) -> None:
        """The notice waits while the pointer is on it."""
        if not self._pending:
            return
        if inside:
            if self._undo_timer.isActive():
                self._undo_left = self._undo_timer.remainingTime()
                self._undo_timer.stop()
        elif not self._undo_timer.isActive():
            self._undo_timer.start(max(self._undo_left, 3000))

    def _undo_expired(self) -> None:
        notice = self.undo_notice
        if notice.underMouse() or notice.undo_button.hasFocus():
            self._undo_timer.start(2000)          # still being looked at
            return
        self.commit_pending_removals()

    # ---- actions -----------------------------------------------------
    def _call(self, method: str, job_id: str) -> None:
        # Looked up at call time, so a wrapped manager method is honoured.
        getattr(self._manager, method)(job_id)

    def _call_each(self, method: str, job_ids: Iterable[str]) -> None:
        for job_id in list(job_ids):
            self._call(method, job_id)

    def _call_all(self, method: str) -> None:
        if method in ("resume_all", "retry_all"):
            # Never set going again something that was just taken off the list.
            self.commit_pending_removals()
        getattr(self._manager, method)()

    def _do_action(self, job_id: str) -> None:
        """A row's main action (its button at the row's end)."""
        job, st = self.model.job(job_id), self.model.state(job_id)
        if job is None or st is None:
            return
        key = st.card.action
        if key == "pause":
            self._call("pause", job_id)
        elif key in ("resume", "retry"):
            self._call("enqueue_again", job_id)
        elif key == "open":
            self._open_folder(job_id)
        elif key == "show":
            self.show_on_server_requested.emit(job.id)

    def _pause_or_resume(self, job_ids: Iterable[str]) -> None:
        """Space: pause the selected transfers that are running or waiting;
        if none of them is, resume the paused ones."""
        ids = [i for i in job_ids if self.model.state(i) is not None]
        going = [i for i in ids if self.model.state(i).card.action == "pause"]
        if going:
            self._call_each("pause", going)
            return
        self._call_each("enqueue_again",
                        [i for i in ids if self.model.state(i).card.action == "resume"])

    def _remove(self, job_ids: Iterable[str]) -> None:
        """Remove from list.  Finished and failed ones go at once.  If any is
        still running, waiting or paused, the lot is only hidden for now
        (running and waiting ones are paused, so nothing goes on unseen) and
        "Removed … · Undo" shows; they are removed for real when it goes.
        Whatever was transferred stays where it is."""
        jobs = [j for j in (self.model.job(i) for i in job_ids) if j is not None]
        if not jobs:
            return
        if all(j.phase in FINISHED for j in jobs):
            self._call_each("remove", [j.id for j in jobs])
            return
        self.commit_pending_removals()          # Undo puts back the last removal only
        batch = [PendingRemoval(j.id, list_name(j), j.phase in GOING) for j in jobs]
        for pending in batch:
            self._pending[pending.job_id] = pending
            forget_move(pending.job_id)
            self.model.remove(pending.job_id)
        for pending in batch:
            if pending.resume:
                self._call("pause", pending.job_id)
        self._update_positions()
        self._schedule_header()
        self._show_notice()
        self._undo_left = UNDO_MS
        self._undo_timer.start(UNDO_MS)

    def _clear_finished(self) -> None:
        self._manager.clear_finished()

    def _show_menu(self, pos: QPoint) -> None:
        menu = self.menu_for(self.selected_ids())
        if menu is not None:
            menu.exec(pos)
            let_go(menu)

    def _show_columns_menu(self, pos: QPoint) -> None:
        menu = self.columns_menu()
        menu.exec(self.view.header().mapToGlobal(pos))
        let_go(menu)

    def _hint(self, job_id: str, text: str) -> None:
        idx = self.view.index_of(job_id)
        rect = self.view.visualRect(idx) if idx.isValid() else QRect()
        if rect.isValid():
            pos = self.view.viewport().mapToGlobal(QPoint(rect.left() + 3 * L, rect.bottom()))
        else:
            pos = self.view.mapToGlobal(QPoint(L, 0))
        QToolTip.showText(pos, text, self.view.viewport())

    def _open_folder(self, job_id: str) -> None:
        job = self.model.job(job_id) or self._manager.find(job_id)
        if job is None or job.is_upload:
            return
        if not self.opener(folder_for(job, self.folder_exists)):
            self._hint(job_id, "Couldn't open the folder.")

    def _copy_paths(self, job_ids: Iterable[str]) -> None:
        jobs = [j for j in (self.model.job(i) for i in job_ids) if j is not None]
        if not jobs:
            return
        QGuiApplication.clipboard().setText("\n".join(j.remote_path for j in jobs))
        self._hint(jobs[0].id, "Copied where it is on the server." if len(jobs) == 1
                   else f"Copied where these {len(jobs)} are on the server.")


def sorted_hint(column: int) -> str:
    """What a drag says while the list is sorted by `column`."""
    title = COLUMNS[column] if 0 <= column < len(COLUMNS) else ""
    by = f"sorted by {title}" if title else "sorted by a column"
    return (f"The list is {by}. To drag transfers into a new order, first right-click "
            "a column title and choose “Queue order”.")


def remove_tip(jobs: list[Job]) -> str:
    """'Remove from list''s tooltip for these transfers."""
    many = len(jobs) > 1
    if all(j.is_upload for j in jobs):
        stays = "Anything already uploaded stays on the server."
    elif not any(j.is_upload for j in jobs):
        stays = "Anything already downloaded stays where it is."
    else:
        stays = "Anything already transferred stays where it is."
    if all(j.phase in FINISHED for j in jobs):
        return ("Takes them off this list. " if many else "Takes it off this list. ") + stays
    if many:
        return ("Takes them off this list; the ones still going are paused first. "
                "You can undo it for a few seconds. " + stays)
    if jobs[0].phase in GOING:
        return "Pauses it and takes it off this list. You can undo it for a few seconds. " + stays
    return "Takes it off this list. You can undo it for a few seconds. " + stays


def undo_tip(batch: list[PendingRemoval]) -> str:
    """The Undo notice's tooltip: what happened, and what Undo does."""
    going = any(p.resume for p in batch)
    stays = "Files already transferred stay where they are."
    undo = f"Undo ({shown('Ctrl+Z')})"
    if len(batch) == 1:
        name = batch[0].name
        if going:
            return (f"“{name}” is paused and off the list. {undo} puts it back and "
                    f"carries on with it. {stays}")
        return f"“{name}” is off the list. {undo} puts it back. {stays}"
    if going:
        return (f"{len(batch)} transfers are off the list; the ones that were going are "
                f"paused. {undo} puts them back and carries on with those. {stays}")
    return f"{len(batch)} transfers are off the list. {undo} puts them back. {stays}"


class RingButton(IconButton):
    """A header button (IconButton) that shows the 2 px focus ring when the
    keyboard reaches it, like every other control in the app.  Short of room
    it can show only its icon (set_compact); its words then lead the tooltip."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._kb_focus = False
        self._tip = self.toolTip()
        self._widths: tuple[int, int] | None = None     # (with words, icon only)

    def is_compact(self) -> bool:
        return self.toolButtonStyle() == Qt.ToolButtonIconOnly

    def set_compact(self, on: bool) -> None:
        if not self.text() or on == self.is_compact():
            return
        self.setToolButtonStyle(Qt.ToolButtonIconOnly if on else Qt.ToolButtonTextBesideIcon)
        self.setToolTip(f"{self.text()}\n{self._tip}" if on else self._tip)

    def saved_width(self) -> int:
        """How many pixels showing only the icon saves."""
        if self._widths is None:
            compact = self.is_compact()
            self.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            full = self.sizeHint().width()
            self.setToolButtonStyle(Qt.ToolButtonIconOnly)
            small = self.sizeHint().width()
            self.setToolButtonStyle(Qt.ToolButtonIconOnly if compact
                                    else Qt.ToolButtonTextBesideIcon)
            self._widths = (full, small)
        return max(0, self._widths[0] - self._widths[1])

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._widths = None
        super().changeEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802
        self._kb_focus = event.reason() in _KEYBOARD_REASONS
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._kb_focus = False
        super().focusOutEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self._kb_focus and self.hasFocus():
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(colors(self.palette()).focus, 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), RADIUS_SM, RADIUS_SM)
            p.end()


__all__ = [
    "ACTIONS", "COLUMNS", "CardState", "DownloadsModel", "DownloadsPanel", "LinkButton",
    "MOVE_ACTIONS", "MoveMeter", "PendingRemoval", "QueueView", "RowState", "Target",
    "UndoNotice", "action_tip", "amount", "card_state", "folder_for", "header_state_is_valid",
    "ink", "job_icon", "job_state", "lower_first", "move_eta", "move_tip", "natural_key", "noun",
    "open_in_file_manager", "ordinal", "percent_text", "place_in_line", "queue_positions",
    "readable", "remove_tip", "row_state", "shown_name", "sorted_hint", "status_text",
    "summary_for", "summary_parts", "target_for", "tone_colour", "undo_tip", "ScheduleNotice",
]
