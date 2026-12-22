"""Download / Upload details (a live view of one transfer) and About.

The status line, bar and main action come from the same helper as the
transfers list (``downloads_panel.job_state``), so the two always agree.
The dialog refreshes itself every second while it is open.  Technical
detail (the raw error and lftp's log) lives in a collapsed "Technical log"
section.  Names and paths are shown as plain text, control characters
replaced (they often come from the server).
"""
from __future__ import annotations

import html
import math
import os
import posixpath
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QMetaMethod, QPoint, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor, QDesktopServices, QFontDatabase, QGuiApplication, QKeySequence, QPalette,
    QShortcut, QTextOption,
)
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QPlainTextEdit, QSizePolicy, QStyle, QTextEdit, QToolTip, QVBoxLayout, QWidget,
)

from .. import APP_TITLE, __version__, fsinfo, lftp, messages, places
from ..humanize import friendly_date, friendly_size
from ..jobs import Job, Phase
from .downloads_panel import (
    ACTIONS, CardState, action_tip, describe_place, drive_word, folder_for, job_icon,
    job_state, list_name, open_in_file_manager, readable, saved_name, server_name, shown_name,
    tone_colour,
)
from .settings_dialog import Expander, fit_to_contents
from .theme import L, M, S, XL, XS, colors, font
from .widgets import (
    Card, Note, PrimaryButton, ProgressBar, SecondaryButton, icon, label, plain_tooltip,
)

LOG_LINES = 500                 # how much of the technical log to show
_LOG_READ_LIMIT = 2_000_000     # bytes read from the end of a (possibly huge) log
REFRESH_MS = 1000               # live refresh while the dialog is open

# Details' own footer action, for a failed sign-in (cards say "Try again").
SIGN_IN = ("Enter password", ("dialog-password", "lock", "object-locked"),
           "Sign in to the server again with your password.")
SIGN_IN_ADVICE = "Press Enter password to sign in again, or check your sign-in in Settings."
# The same failure for a transfer of another server than the one in use: that
# server's password is only ever asked for once the app is on it.
SWITCH = ("Switch server", ("network-connect", "network-server"),
          "Go to this transfer's server, to sign in there.")


def switch_advice(job: Job) -> str:
    return (f"This transfer is for {_account(job)}. Press Switch server and sign in "
            "there, then try it again.")


def not_saved_advice(job: Job) -> str:
    return (f"This transfer is for {_account(job)}, which is no longer one of your servers. "
            "Add it again under ☰ › Servers, sign in, then try again.")


def _account(job: Job) -> str:
    return shown_name(f"{job.user} on {job.host}" if job.user else job.host)


# ---- small helpers -------------------------------------------------------------
def server_path(remote_path: str) -> str:
    """Where a transfer is on the server: its real path, as the browser's
    breadcrumbs show it."""
    return posixpath.normpath(remote_path) if remote_path else remote_path


def saved_path(job: Job) -> str:
    """Where a download is (or will be) on this computer, in full: its folder
    and the name it is saved under ("/home/user/Downloads/Movie (2).mkv")."""
    return os.path.join(job.destination, job.local_name or server_name(job))


def saved_as_note(job: Job) -> str:
    """For a download saved under another name, a sentence saying so, unless
    its own note already does: the window chose the name when it was queued."""
    saved = saved_name(job)
    if not saved or "Saved as" in (job.note or ""):
        return ""
    return (f"Saved as \u201c{shown_name(saved)}\u201d: the name "
            f"\u201c{shown_name(server_name(job))}\u201d was already taken in that folder.")


def is_sign_in_problem(job: Job) -> bool:
    """True when the transfer failed because the server refused the login."""
    if job.phase is not Phase.FAILED:
        return False
    headline, _advice = messages.friendly_job_error(job)
    low = headline.lower()
    return "login" in low or "sign in" in low


def details_title(job: Job) -> str:
    """'Download details' or 'Upload details'."""
    return "Upload details" if job.is_upload else "Download details"


def read_log_tail(path: str, lines: int = LOG_LINES) -> str | None:
    """The last `lines` lines of a log, passwords redacted; None if unreadable."""
    if not path:
        return None
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            start = max(0, size - _LOG_READ_LIMIT)
            fh.seek(start)
            data = fh.read()
    except OSError:
        return None
    rows = data.decode("utf-8", errors="replace").splitlines()
    if start > 0 and rows:
        rows = rows[1:]          # the first line was cut in half
    while rows and not rows[-1].strip():
        rows.pop()
    rows = rows[-lines:]
    while rows and not rows[0].strip():
        rows.pop(0)
    return lftp.redact("\n".join(rows))


def _log_signature(path: str):
    """Changes whenever the log does (cheap: one stat)."""
    if not path:
        return None
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (path, st.st_size, st.st_mtime_ns)


# ---- read-only text that wraps anywhere ------------------------------------
class SelectableText(QTextEdit):
    """Read-only text that can be selected and copied exactly as written.

    File names and paths often have no spaces ("Quiet.Harbor…x264-NoGrp"), so
    a QLabel can't wrap them; this wraps at word boundaries where it can and
    anywhere when it must, and always reports the height it needs.
    """

    def __init__(self, text: str = "", kind: str = "body", muted: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._muted = muted
        self._hfw: dict[int, int] = {}
        self.setReadOnly(True)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setLineWrapMode(QTextEdit.WidgetWidth)
        self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.setTabChangesFocus(True)
        self.setFocusPolicy(Qt.ClickFocus)
        self.document().setDocumentMargin(0)
        self.viewport().setAutoFillBackground(False)
        self.setAutoFillBackground(False)
        self.setFont(font(kind))
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self._apply_colours()
        self.set_text(text)

    def set_text(self, text: str) -> bool:
        """Show `text`; True if it changed."""
        if text == self.toPlainText():
            return False
        self.setPlainText(text)
        self.setAccessibleName(text)
        self._hfw.clear()
        self.updateGeometry()
        return True

    def set_tip(self, tip: str) -> None:
        """A tooltip anywhere over the text (the viewport gets the hover).
        Shown as plain text: it is usually a name or a path."""
        tip = plain_tooltip(tip)
        if tip != self.toolTip():
            self.setToolTip(tip)
            self.viewport().setToolTip(tip)

    def text(self) -> str:
        return self.toPlainText()

    def _apply_colours(self) -> None:
        c = colors(QApplication.palette())
        pal = self.palette()
        pal.setColor(QPalette.Base, Qt.transparent)
        pal.setColor(QPalette.Text, c.muted if self._muted else c.text)
        self.setPalette(pal)

    def event(self, event) -> bool:
        if event.type() == QEvent.ApplicationPaletteChange:
            self._apply_colours()       # follow a desktop theme switch
        return super().event(event)

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.type() == QEvent.FontChange:
            self._hfw.clear()
            self.updateGeometry()
        super().changeEvent(event)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        if width not in self._hfw:
            frame = 2 * self.frameWidth()
            doc = self.document().clone(self)
            doc.setDefaultFont(self.font())
            doc.setTextWidth(max(1, width - frame))
            self._hfw[width] = math.ceil(doc.size().height()) + frame
            doc.deleteLater()
            if len(self._hfw) > 64:
                self._hfw.pop(next(iter(self._hfw)))
        return self._hfw[width]

    def sizeHint(self) -> QSize:  # noqa: N802
        ideal = self.fontMetrics().horizontalAdvance(self.toPlainText()) + 4
        w = max(80, min(ideal, 460))
        return QSize(w, self.heightForWidth(w))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(60, self.fontMetrics().lineSpacing())

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.verticalScrollBar().setValue(0)

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()       # let the dialog scroll, never nudge the text


@dataclass(frozen=True)
class Fact:
    """One row of the facts list."""
    title: str
    value: str
    caption: str = ""
    tip: str = ""
    wraps_anywhere: bool = False     # names and paths with no spaces
    caption_is_path: bool = False

    @property
    def shape(self) -> tuple:
        """Rows with the same shape can be updated in place."""
        return (self.title, self.wraps_anywhere, bool(self.caption), self.caption_is_path)


# ---- Download / Upload details ----------------------------------------------------
class DetailsDialog(QDialog):
    """'Download details' / 'Upload details': name, status, facts (From, To,
    sizes), the problem if it failed, and the technical log.

    Live: re-reads the transfer every second while open (and on F5).

    manager     lets the footer act (Pause / Resume / Try again), words a
                waiting transfer by its place in line, and follows a replaced
                job object.  Without it the footer offers only Open folder
                (or Show on the server).
    on_sign_in  called (no arguments) by "Enter password", offered instead of
                Try again when the server refused the login.  If it returns
                False the button stays; otherwise it becomes Try again.

    on_show_on_server
                called with the JOB ID by "Show on the server", the footer
                action of a finished upload (connected to
                ``show_on_server_requested`` before the first look, so the
                button is there at once).  The same as the Transfers list's
                ``show_on_server_requested``: the window checks the job is
                for the server it is connected to, then shows its path.

    server_of   called with the job: "here" when its server is the one in use
                (also without this), "saved" when it is another saved one,
                "gone" when it is no longer saved.  "Enter password" is only
                for a transfer of the server in use.
    on_switch_server
                called with the JOB ID by "Switch server", offered instead
                for a "saved" one; the dialog then closes, unless it returns
                False.  For a "gone" one the advice says what to do.

    The footer carries the list row's main action.  For a finished upload
    that is "Show on the server": it emits ``show_on_server_requested`` with
    the job's id and closes the dialog (offered only when something is
    connected to that signal).

    Facts: From and To are full paths both ways (a download's To is the
    folder plus the name it is saved under, which differs from its name on
    the server when that one was taken), then the job's note, if any.
    """

    show_on_server_requested = Signal(str)     # the JOB ID: show it in the server pane

    def __init__(self, job: Job, parent: QWidget | None = None, *,
                 manager=None, on_sign_in=None, on_show_on_server=None,
                 server_of=None, on_switch_server=None) -> None:
        super().__init__(parent)
        if on_show_on_server is not None:
            self.show_on_server_requested.connect(on_show_on_server)
        self._job = job
        self._manager = manager
        self._on_sign_in = on_sign_in
        self._server_of = server_of
        self._on_switch_server = on_switch_server
        self._state: CardState | None = None
        self._action = ""
        self._signed_in = False          # "Enter password" was used for this failure
        self._gone = False               # removed from the list while open
        self._places: dict[str, places.Place] = {}
        self._facts: list[Fact] = []
        self._fact_widgets: list[tuple[QWidget, QWidget | None]] = []
        self._status_html = ""
        self._log_sig = None
        self._log_read = False            # the first refresh always reads the log
        self._log_text = ""
        # Replaceable, so previews never launch a real file manager.
        self.opener = open_in_file_manager
        self.folder_exists = fsinfo.is_folder
        self.setWindowTitle(details_title(job))
        self.setMinimumWidth(560)
        what = "upload" if job.is_upload else "download"

        root = QVBoxLayout(self)
        root.setContentsMargins(XL, XL, XL, L + 4)
        root.setSpacing(L)

        # -- header: icon, name, status, bar ---------------------------------
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(56, 56)
        self.icon_label.setAlignment(Qt.AlignCenter)
        self.name = SelectableText(kind="heading")
        self.status = label("", "body", wrap=True)
        self.status.setTextFormat(Qt.RichText)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.bar = ProgressBar()
        texts = QVBoxLayout()
        texts.setContentsMargins(0, 2, 0, 0)
        texts.setSpacing(XS)
        texts.addWidget(self.name)
        texts.addWidget(self.status)
        texts.addSpacing(S)
        texts.addWidget(self.bar)
        head = QHBoxLayout()
        head.setSpacing(L)
        head.addWidget(self.icon_label, 0, Qt.AlignTop)
        head.addLayout(texts, 1)
        root.addLayout(head)

        # -- what to do about it (failed only) ---------------------------------
        self.problem = Note("", "danger")
        self.problem.text.setTextFormat(Qt.PlainText)
        root.addWidget(self.problem)

        # -- facts -------------------------------------------------------------------
        self.facts = Card(padding=L, spacing=0)
        self._grid = QGridLayout()
        self._grid.setContentsMargins(0, 2, 0, 2)
        self._grid.setHorizontalSpacing(XL)
        self._grid.setVerticalSpacing(M)
        self._grid.setColumnStretch(1, 1)
        self.facts.body.addLayout(self._grid)
        root.addWidget(self.facts)

        # -- technical log -----------------------------------------------------------
        tech = QWidget()
        tl = QVBoxLayout(tech)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(S)
        self.reason = QLabel()
        self.reason.setWordWrap(True)
        self.reason.setTextFormat(Qt.PlainText)
        self.reason.setTextInteractionFlags(Qt.TextSelectableByMouse)
        mono = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        mono.setPointSizeF(max(8.0, font("caption").pointSizeF()))
        self.reason.setFont(mono)
        self.reason_title = label(f"What the {what}er reported", "caption", "muted")
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFont(mono)
        self.log_view.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.log_view.setTabChangesFocus(True)
        self.log_view.setAccessibleName("Technical log")
        self.no_log = label(f"No log yet. One appears here once the {what} starts.",
                            "body", "muted", wrap=True)
        self.log_caption = label("", "caption", "muted", wrap=True)
        self.copy_button = SecondaryButton("&Copy log", icon("edit-copy"))
        self.copy_button.setToolTip("Copy the log text, to paste into a message")
        self.copy_button.clicked.connect(self.copy_log)
        self.open_button = SecondaryButton("&Open log file", icon("document-open", "text-x-generic"))
        self.open_button.setToolTip("Open the full log in your text editor")
        self.open_button.clicked.connect(self.open_log)
        tl.addWidget(self.reason_title)
        tl.addWidget(self.reason)
        tl.addSpacing(XS)
        tl.addWidget(self.log_view)
        tl.addWidget(self.no_log)
        self.log_actions = QWidget()
        buttons = QHBoxLayout(self.log_actions)
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(S)
        buttons.addWidget(self.log_caption, 1)
        buttons.addWidget(self.copy_button)
        buttons.addWidget(self.open_button)
        tl.addWidget(self.log_actions)
        self.technical = Expander("&Technical log", tech)
        self.technical.toggled.connect(self._on_technical_toggled)
        root.addWidget(self.technical)
        root.addStretch(1)

        # -- bottom row: the card's main action, then Close ----------------------------
        self.action_button = SecondaryButton("")
        self.action_button.setIconSize(QSize(16, 16))
        self.action_button.hide()
        self.action_button.clicked.connect(self._on_action)
        self.close_button = PrimaryButton("Close")
        self.close_button.setDefault(True)
        self.close_button.clicked.connect(self.accept)
        bottom = QHBoxLayout()
        bottom.setSpacing(S)
        bottom.addStretch(1)
        bottom.addWidget(self.action_button)
        bottom.addWidget(self.close_button)
        root.addSpacing(XS)
        root.addLayout(bottom)

        QShortcut(QKeySequence.Refresh, self, self.refresh)   # harmless: it's live anyway
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.refresh)

        self._set_icon()
        self.refresh()
        fit_to_contents(self, 640)
        self.close_button.setFocus()

    # ---- public ---------------------------------------------------------------
    @property
    def job(self) -> Job:
        return self._job

    def status_text(self) -> str:
        """The status line as plain text (the same words as the list)."""
        return self._state.line if self._state else ""

    def action_key(self) -> str:
        """The footer action: pause | resume | retry | open | show | sign_in | switch | ''."""
        return self._action

    def is_live(self) -> bool:
        return self._timer.isActive()

    def refresh(self) -> None:
        """Re-read the transfer (and its log, when that changed)."""
        if self._manager is not None:
            fresh = self._manager.find(self._job.id)
            self._gone = fresh is None
            if fresh is not None:
                self._job = fresh
        job = self._job
        # An upload's destination is a folder on the server: never looked up here.
        place = None if job.is_upload else self._place(job.destination)
        state = job_state(job, self._manager, place)
        if job.phase is not Phase.FAILED:
            self._signed_in = False
        key = self._action_key(job, state)

        self.name.set_text(list_name(job))
        self._show_status(state)
        old = self._state
        self.bar.set_tone(state.bar_tone)
        if old is None or state.bar != old.bar:
            self.bar.set_value(state.bar, animate=self.isVisible() and old is not None
                               and old.phase is state.phase)
        self._state = state

        changed = False
        failed = job.phase is Phase.FAILED
        advice = {"sign_in": SIGN_IN_ADVICE, "switch": switch_advice(job)}.get(key, state.advice)
        if failed and self._on_sign_in is not None and is_sign_in_problem(job) \
                and self._where(job) == "gone":
            advice = not_saved_advice(job)
        if failed and self.problem.text.text() != advice:
            self.problem.set_text(advice)
            changed = True
        if self.problem.isHidden() == failed:
            self.problem.setVisible(failed)
            changed = True
        changed |= self._fill_facts(job, place)
        changed |= self._fill_log(job)
        changed |= self._show_action(key)
        if changed and self.isVisible():
            QTimer.singleShot(0, self, self._grow_to_fit)

    def copy_log(self) -> None:
        if not self._log_text:
            return
        QGuiApplication.clipboard().setText(self._log_text)
        self.copy_button.setText("Copied")
        QTimer.singleShot(1600, self, lambda: self.copy_button.setText("&Copy log"))

    def open_log(self) -> None:
        if self._job.log_path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._job.log_path))

    # ---- live while open ----------------------------------------------------------
    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().showEvent(event)
        self.refresh()                       # e.g. a Show on the server connected since
        self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.PaletteChange and hasattr(self, "_timer"):
            self._set_icon()                 # light and dark icon sets
            self._status_html = ""
            if self._state is not None:
                self._show_status(self._state)
        super().changeEvent(event)

    # ---- header -------------------------------------------------------------------
    def _place(self, destination: str) -> places.Place:
        place = self._places.get(destination)
        if place is None:
            place = self._places[destination] = describe_place(destination)
        return place

    def _set_icon(self) -> None:
        self.icon_label.setPixmap(job_icon(self._job).pixmap(48, 48))

    def status_colour(self, tone: str) -> QColor:
        """A status tone made readable (4.5:1) on the dialog's own background."""
        c = colors(self.palette())
        return readable(tone_colour(c, tone), c.window, c.text)

    def _show_status(self, state: CardState) -> None:
        parts = [(state.lead, state.lead_tone), (state.rest, state.rest_tone)]
        markup = "".join(f'<span style="color:{self.status_colour(tone).name()}">'
                         f'{html.escape(text)}</span>' for text, tone in parts if text)
        if markup != self._status_html:
            self._status_html = markup
            self.status.setText(markup)
            self.status.setAccessibleName(state.line)

    # ---- footer action ------------------------------------------------------------
    def _where(self, job: Job) -> str:
        return self._server_of(job) if self._server_of is not None else "here"

    def _action_key(self, job: Job, state: CardState) -> str:
        key = state.action
        if self._gone:
            return ""
        if key == "retry" and self._on_sign_in is not None and is_sign_in_problem(job):
            where = self._where(job)
            if where == "here" and not self._signed_in:
                return "sign_in"
            if where == "saved" and self._on_switch_server is not None:
                return "switch"
        if key in ("pause", "resume", "retry") and self._manager is None:
            return ""
        if key == "show" and not self.isSignalConnected(
                QMetaMethod.fromSignal(self.show_on_server_requested)):
            return ""                    # nobody to show it: no button that does nothing
        if key == "open" and job.is_upload:
            return ""
        return key

    def _show_action(self, key: str) -> bool:
        if key == self._action and (key or self.action_button.isHidden()):
            return False
        self._action = key
        if not key:
            self.action_button.hide()
            return True
        text, names, tip = {"sign_in": SIGN_IN, "switch": SWITCH}.get(key) or ACTIONS[key]
        if key in ("pause", "resume", "retry", "show"):
            tip = action_tip(key, self._job)
        self.action_button.setText(text)
        self.action_button.setIcon(icon(*names))
        self.action_button.setToolTip(tip)
        self.action_button.setAccessibleName(text)
        self.action_button.show()
        return True

    def _on_action(self) -> None:
        key, job = self._action, self._job
        if key == "pause" and self._manager is not None:
            self._manager.pause(job.id)
        elif key in ("resume", "retry") and self._manager is not None:
            self._manager.enqueue_again(job.id)
        elif key == "open":
            if not self.opener(folder_for(job, self.folder_exists)):
                button = self.action_button
                QToolTip.showText(button.mapToGlobal(QPoint(0, button.height())),
                                  "Couldn't open the folder.", button)
        elif key == "show":
            self.show_on_server_requested.emit(job.id)
            self.accept()                 # the server pane shows it now
            return
        elif key == "sign_in" and self._on_sign_in is not None:
            if self._where(job) == "here" and self._on_sign_in() is not False:
                self._signed_in = True
        elif key == "switch" and self._on_switch_server is not None:
            if self._on_switch_server(job.id) is not False:
                self.accept()             # the window signs in there now
                return
        self.refresh()

    # ---- facts ------------------------------------------------------------------
    def _fact_list(self, job: Job, place: places.Place | None) -> list[Fact]:
        on_server = shown_name(server_path(job.remote_path))
        if job.is_upload:
            # From this computer to the full path it gets on the server.
            source = shown_name(job.local_source)
            rows = [
                Fact("From", source, caption="On this computer", tip=source,
                     wraps_anywhere=True),
                Fact("To", on_server, caption="On the server", tip=on_server,
                     wraps_anywhere=True),
            ]
        else:
            place = place or describe_place(job.destination)
            # The full path it is saved as: folder and name (a renamed one's too).
            target = shown_name(saved_path(job))
            where = ("On this computer" if place.drive == "This computer"
                     else f"On {shown_name(place.drive)}")
            rows = [
                Fact("From", on_server, caption="On the server", tip=on_server,
                     wraps_anywhere=True),
                Fact("To", target, caption=where, tip=target, wraps_anywhere=True),
            ]
            if job.use_staging:
                rows.append(Fact("How",
                                 f"On this computer first, then moved to {drive_word(place)}",
                                 tip=(f"Prepared in {shown_name(str(job.work_dir))}"
                                      if job.staging_root else "")))

        note = getattr(job, "note", "") or ""
        renamed = saved_as_note(job)            # the name was taken when it was queued
        note = f"{renamed} {note}".strip() if renamed else note
        if note:
            # Plain words from the engine ("Saved as …", names it had to
            # change inside a folder); they can quote names: plain text.
            rows.append(Fact("Note", shown_name(note), tip=shown_name(note)))

        total, done = max(0, job.total_bytes), max(0, job.done_bytes)
        if total:
            size = friendly_size(total)
        elif job.phase is Phase.SIZING:
            size = "Working it out…"
        elif job.phase is Phase.DONE and done:
            size = friendly_size(done)
        else:
            size = "Not known yet"
        rows.append(Fact("Size", size))

        if job.phase is Phase.DONE:
            got = f"{friendly_size(total or done)} · all of it" if (total or done) else "All of it"
        elif done and total:
            pct = 100 if done >= total else min(99, round(done * 100 / total))
            got = f"{friendly_size(done)} · {pct}%"
        elif done:
            got = friendly_size(done)
        else:
            got = "Nothing yet"
        rows.append(Fact("Uploaded" if job.is_upload else "Downloaded", got))

        if job.phase is Phase.DOWNLOADING:
            conns = str(job.connections) if job.connections > 0 else "Starting up…"
            what = "upload" if job.is_upload else "download"
            rows.append(Fact("Connections", conns,
                             caption=f"Separate links to the server sharing this {what}"))

        added = friendly_date(job.created_at)
        if added:
            rows.append(Fact("Added", added))
        return rows

    def _fill_facts(self, job: Job, place: places.Place) -> bool:
        """Update the facts; True if rows came or went (the dialog may need to grow)."""
        facts = self._fact_list(job, place)
        if [f.shape for f in facts] == [f.shape for f in self._facts]:
            for fact, (main, caption) in zip(facts, self._fact_widgets):
                self._set_value(main, fact.value, fact.tip)
                if caption is not None:
                    self._set_value(caption, fact.caption)
            self._facts = facts
            return False

        while self._grid.count():
            item = self._grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        self._fact_widgets = []
        for r, fact in enumerate(facts):
            key = label(fact.title, "body", "muted")
            key.setAlignment(Qt.AlignLeft | Qt.AlignTop)
            self._grid.addWidget(key, r, 0, Qt.AlignTop)
            cell = QWidget()
            cl = QVBoxLayout(cell)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.setSpacing(2)
            main = SelectableText(fact.value) if fact.wraps_anywhere else self._value(fact.value)
            self._set_value(main, fact.value, fact.tip)
            cl.addWidget(main)
            caption = None
            if fact.caption:
                caption = (SelectableText(fact.caption, kind="caption", muted=True)
                           if fact.caption_is_path else label(fact.caption, "caption", "muted", wrap=True))
                cl.addWidget(caption)
            self._grid.addWidget(cell, r, 1)
            self._fact_widgets.append((main, caption))
        self._facts = facts
        return True

    @staticmethod
    def _set_value(widget: QWidget, text: str, tip: str = "") -> None:
        if isinstance(widget, SelectableText):
            widget.set_text(text)
            widget.set_tip(tip)
            return
        if widget.text() != text:
            widget.setText(text)
        tip = plain_tooltip(tip)              # a path, shown exactly as written
        if widget.toolTip() != tip:
            widget.setToolTip(tip)

    @staticmethod
    def _value(text: str) -> QLabel:
        lab = label(text, "body", wrap=True)
        lab.setTextFormat(Qt.PlainText)
        lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
        return lab

    # ---- log ----------------------------------------------------------------------
    def _fill_log(self, job: Job, force: bool = False) -> bool:
        """Re-read the log when it changed (only while Technical log is open,
        apart from the first look).  True if the section changed shape."""
        changed = False
        raw = (job.error or "").strip()
        if raw != self.reason.text():
            self.reason.setText(raw)
            changed = True
        if self.reason.isHidden() == bool(raw):
            self.reason.setVisible(bool(raw))
            self.reason_title.setVisible(bool(raw))
            changed = True

        sig = _log_signature(job.log_path)
        first = not self._log_read
        if not first and (sig == self._log_sig or not (force or self.technical.is_expanded())):
            return changed
        self._log_read, self._log_sig = True, sig
        text = read_log_tail(job.log_path) if sig else None
        self._log_text = text or ""
        has_log = bool(self._log_text.strip())
        shown = (not self.log_view.isHidden(), not self.no_log.isHidden(),
                 not self.log_actions.isHidden())
        if shown != (has_log, not has_log, has_log):
            self.log_view.setVisible(has_log)
            self.no_log.setVisible(not has_log)
            self.log_actions.setVisible(has_log)
            changed = True
        if not has_log:
            self.log_view.clear()
            self.log_caption.setText("")
            return changed
        view, vbar, hbar = self.log_view, self.log_view.verticalScrollBar(), self.log_view.horizontalScrollBar()
        follow = first or vbar.value() >= vbar.maximum() - 1      # reading the end: keep up
        old_v, old_h = vbar.value(), hbar.value()
        view.setPlainText(self._log_text)
        shown = self._log_text.count("\n") + 1
        changed |= self._fit_log_height(shown)
        self.log_caption.setText(f"Last {LOG_LINES} lines" if shown >= LOG_LINES else
                                 f"{shown} line{'s' if shown != 1 else ''}")
        if follow:
            self._scroll_log_to_end()
        else:                                                     # scrolled up: stay put
            vbar.setValue(old_v)
            hbar.setValue(old_h)
        return changed

    def _fit_log_height(self, lines: int) -> bool:
        """Tall enough for a short log, capped so a long one scrolls."""
        view = self.log_view
        bar = view.style().pixelMetric(QStyle.PM_ScrollBarExtent, None, view)
        chrome = 2 * view.frameWidth() + 2 * int(view.document().documentMargin()) + bar + 2
        rows = max(4, min(lines, 13))
        height = rows * view.fontMetrics().lineSpacing() + chrome
        if view.height() == height and view.minimumHeight() == height:
            return False
        view.setFixedHeight(height)
        return True

    def _scroll_log_to_end(self) -> None:
        bar = self.log_view.verticalScrollBar()
        bar.setValue(bar.maximum())
        self.log_view.horizontalScrollBar().setValue(0)

    def _on_technical_toggled(self, on: bool) -> None:
        if on:
            self._fill_log(self._job, force=True)
            QTimer.singleShot(0, self, self._scroll_log_to_end)
        QTimer.singleShot(0, self, self._fit_now)

    def _fit_now(self) -> None:
        fit_to_contents(self)

    def _grow_to_fit(self) -> None:
        """Make room for new rows, but keep a size the person chose."""
        before = self.size()
        fit_to_contents(self)
        if self.height() < before.height():
            self.resize(self.width(), before.height())


# ---- About ---------------------------------------------------------------------------
class AboutDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"About {APP_TITLE}")
        self.setMinimumWidth(420)

        app_icon = QApplication.windowIcon()
        if app_icon.isNull():
            app_icon = icon("folder-download", "download")
        logo = QLabel()
        logo.setPixmap(app_icon.pixmap(72, 72))
        logo.setAlignment(Qt.AlignCenter)

        name = label(APP_TITLE, "title")
        name.setAlignment(Qt.AlignCenter)
        version = label(f"Version {__version__}", "body", "muted")
        version.setAlignment(Qt.AlignCenter)
        version.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.license_label = label("MIT License", "caption", "muted")
        self.license_label.setAlignment(Qt.AlignCenter)
        blurb = label("Moves the files you pick between the server and this computer "
                      "or your drives, safely and as fast as your connection allows.",
                      "body", wrap=True)
        blurb.setAlignment(Qt.AlignCenter)
        credit = label("Made with lftp, asyncssh and Qt — thank you to their authors.",
                       "caption", "muted", wrap=True)
        credit.setAlignment(Qt.AlignCenter)

        self.close_button = PrimaryButton("Close")
        self.close_button.setDefault(True)
        self.close_button.clicked.connect(self.accept)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(XL + 8, XL + 4, XL + 8, L + 4)
        lay.setSpacing(S)
        lay.addWidget(logo)
        lay.addSpacing(XS)
        lay.addWidget(name)
        lay.addWidget(version)
        lay.addWidget(self.license_label)
        lay.addSpacing(M)
        lay.addWidget(blurb)
        lay.addSpacing(XS)
        lay.addWidget(credit)
        lay.addSpacing(L)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.close_button)
        lay.addLayout(row)
        fit_to_contents(self, 440)


__all__ = ["AboutDialog", "DetailsDialog", "Fact", "LOG_LINES", "SelectableText",
           "details_title", "is_sign_in_problem", "read_log_tail", "saved_as_note",
           "saved_path", "server_path"]
