"""'Start later': pick a time for the waiting transfers to begin.

A one-off set time (JobManager.schedule_start), not a daily window: pick a
time of day, and the next time the clock shows it is when what is waiting in
Transfers starts.  A time already past today means tomorrow.

    (clock)  Start later
             8 downloads are waiting. Pick when they should start.

    Start at  [ 23:00 ]   Tonight at 23:00 · in 4 h 12 min

    FTPtus needs to be open then. Transfers that are already running carry on.

                                               [Cancel]  [Start at 23:00]

Times are 24-hour, as everywhere else in the app (humanize.friendly_date).
The line under the picker follows the clock while the dialog is open.
Enter is "Start at …"; Esc is Cancel.
"""
from __future__ import annotations

import datetime
import math
import time

from PySide6.QtCore import QTime, QTimer, Qt
from PySide6.QtWidgets import QHBoxLayout, QTimeEdit, QWidget

from .. import APP_TITLE
from ..jobs import start_words
from .onboarding import _FriendlyDialog, _paragraph
from .theme import S, XS, font
from .widgets import PrimaryButton, SecondaryButton, label

__all__ = ["ScheduleDialog", "day_and_time", "default_time", "in_words", "next_at", "when_line"]

TONIGHT_FROM = 18          # a time today from 18:00 on is "tonight"
REFRESH_MS = 15_000        # the "in …" line follows the clock while the dialog is open


# ---- the words ---------------------------------------------------------------
def next_at(hour: int, minute: int, now: float) -> float:
    """The next moment the clock shows hour:minute after `now` (seconds since
    the epoch, on this computer's clock): today, or tomorrow if that time
    has already gone by today."""
    base = datetime.datetime.fromtimestamp(now)
    at = datetime.time(int(hour) % 24, int(minute) % 60)
    target = datetime.datetime.combine(base.date(), at).timestamp()
    if target <= now:
        target = datetime.datetime.combine(base.date() + datetime.timedelta(days=1), at).timestamp()
    return target


def in_words(seconds: float, short: bool = False) -> str:
    """How long until then, as a person says it: 'in 4 h 12 min', 'in 9 h',
    'in 25 min', 'in less than a minute'.  short: whole hours only once it
    is an hour or more away ('in 4 h'), for the Transfers header."""
    if seconds != seconds or seconds < 60:            # NaN, past, or about now
        return "in less than a minute"
    if math.isinf(seconds):
        return "later"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"in {minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours >= 48:
        return f"in {hours // 24} days"
    if short or not minutes:
        return f"in {hours} h"
    return f"in {hours} h {minutes} min"


def day_and_time(when: float, now: float) -> str:
    """'Tonight at 23:00', 'Today at 14:00', 'Tomorrow at 07:30',
    'On 30 Nov at 07:30'."""
    words = start_words(when, now)
    if not words:
        return "Later"
    if words.startswith("at "):
        evening = datetime.datetime.fromtimestamp(when).hour >= TONIGHT_FROM
        return ("Tonight " if evening else "Today ") + words
    return words[0].upper() + words[1:]


def when_line(when: float, now: float) -> str:
    """The line under the picker: 'Tonight at 23:00 · in 4 h 12 min'."""
    return f"{day_and_time(when, now)} · {in_words(when - now)}"


def default_time(now: float, current: float | None = None) -> tuple[int, int]:
    """What the picker starts at: the time already set; else 23:00, unless
    that is less than half an hour away or gone today, then the whole hour
    after next (22:40 → 00:00)."""
    if current:
        try:
            moment = datetime.datetime.fromtimestamp(current)
            return moment.hour, moment.minute
        except (OverflowError, OSError, ValueError):
            pass
    base = datetime.datetime.fromtimestamp(now)
    if base.hour * 60 + base.minute <= 22 * 60 + 30:
        return 23, 0
    return (base.hour + 2) % 24, 0


# ---- the dialog --------------------------------------------------------------
class ScheduleDialog(_FriendlyDialog):
    """Pick when the waiting transfers start.

    current:  the time already set (seconds since the epoch), to change it;
              None to set one
    waiting:  how many transfers are waiting (for the sentence under the title)
    running:  how many are under way now (they carry on: the note says so)
    what:     'download', 'upload' or 'transfer' (downloads_panel.noun)
    clock:    the wall clock (seconds since the epoch); replaceable in tests

    After exec() == Accepted, chosen() is the moment picked.
    """

    def __init__(self, parent: QWidget | None = None, *, current: float | None = None,
                 waiting: int = 0, running: int = 0, what: str = "transfer",
                 clock=time.time) -> None:
        super().__init__(parent, natural_width=520)
        self.setWindowTitle("Start later")
        self._clock = clock
        what = what if what in ("download", "upload", "transfer") else "transfer"
        n = max(0, int(waiting))
        if n == 1:
            sub = f"1 {what} is waiting. Pick when it should start."
        elif n > 1:
            sub = f"{n} {what}s are waiting. Pick when they should start."
        else:
            sub = ("Pick when transfers should start. Anything you download or upload "
                   "before then waits until that time.")
        header, self.heading, self.subtitle = self._header(
            ("chronometer", "appointment-new", "clock"), "Start later", sub)
        self.heading.setFont(font("heading"))
        self._outer.addLayout(header)

        self.time_edit = QTimeEdit()
        self.time_edit.setDisplayFormat("HH:mm")        # 24-hour, like the rest of the app
        self.time_edit.setWrapping(True)                # 23:59 → 00:00 with the arrows
        self.time_edit.setAccessibleName("Start at")
        self.time_edit.setToolTip("The time of day to start. A time already gone today "
                                  "means tomorrow.")
        hour, minute = default_time(self._clock(), current)
        self.time_edit.setTime(QTime(hour, minute))
        field_label = label("Start at", "body")
        field_label.setBuddy(self.time_edit)
        # "Tonight at 23:00" stands out; "· in 4 h 12 min" is the quiet part.
        self.when_label = label("", "strong")
        self.in_label = label("", "body", role="muted")
        words = QHBoxLayout()
        words.setSpacing(XS)                            # about a space between them
        words.addWidget(self.when_label, 0, Qt.AlignVCenter)
        words.addWidget(self.in_label, 1, Qt.AlignVCenter)
        row = QHBoxLayout()
        row.setSpacing(S)
        row.addWidget(field_label, 0, Qt.AlignVCenter)
        row.addWidget(self.time_edit, 0, Qt.AlignVCenter)
        row.addSpacing(S)
        row.addLayout(words, 1)
        self._outer.addLayout(row)

        note = f"{APP_TITLE} needs to be open then."
        if running > 0:
            note += " Transfers that are already running carry on."
        self.note = _paragraph(note, role="muted")
        self._outer.addWidget(self.note)

        self.cancel_button = SecondaryButton("Cancel")
        self.cancel_button.setToolTip("Leave things as they are")
        self.start_button = PrimaryButton("Start at 23:00")
        self.cancel_button.clicked.connect(self.reject)
        self.start_button.clicked.connect(self.accept)
        self._outer.addLayout(self._footer(None, self.cancel_button, self.start_button))
        QWidget.setTabOrder(self.time_edit, self.cancel_button)
        QWidget.setTabOrder(self.cancel_button, self.start_button)

        self.time_edit.timeChanged.connect(self._update)
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self._update)
        self._timer.start()
        self._update()
        self.time_edit.setFocus(Qt.OtherFocusReason)
        # Typing a time replaces it: the hours are selected to begin with.
        self.time_edit.setCurrentSection(QTimeEdit.HourSection)
        self.time_edit.setSelectedSection(QTimeEdit.HourSection)

    # ---- answers -----------------------------------------------------------
    def chosen(self) -> float:
        """The moment picked (seconds since the epoch): the next time the
        clock shows the time in the picker."""
        t = self.time_edit.time()
        return next_at(t.hour(), t.minute(), self._clock())

    def time_text(self) -> str:
        """The time in the picker: '23:00'."""
        return self.time_edit.time().toString("HH:mm")

    def when_text(self) -> str:
        """'Tonight at 23:00 · in 4 h 12 min'."""
        return f"{self.when_label.text()} {self.in_label.text()}"

    def note_text(self) -> str:
        return self.note.text()

    def set_time(self, hour: int, minute: int) -> None:
        self.time_edit.setTime(QTime(int(hour) % 24, int(minute) % 60))

    def _update(self, *_args) -> None:
        now, chosen = self._clock(), self.chosen()
        day, _sep, until = when_line(chosen, now).partition(" · ")
        self.when_label.setText(day)
        self.in_label.setText(f"· {until}")
        self.time_edit.setAccessibleDescription(f"{day}, {until}")
        self.start_button.setText(f"Start at {self.time_text()}")
        self.start_button.setToolTip(f"The waiting transfers start {day[:1].lower()}{day[1:]}")

    def done(self, result: int) -> None:  # noqa: D102 - stop following the clock
        self._timer.stop()
        super().done(result)
