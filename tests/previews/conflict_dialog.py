"""Preview + checks: the "already on the server" question with its facts line
(ui/conflict_dialog.py), in both themes.

    python tests/previews/conflict_dialog.py [--checks-only]

The question names the item and the folder; under it, one muted line says
what each copy is: "On the server: 1.1 GB, Monday · On this computer:
1.2 GB, today at 14:32" (a folder is just "a folder"), so the person can
choose Replace or Keep both knowing which is which.  The local side is read
from a real file in the sandbox (lstat); the server side is a listing entry,
as the window has it.  Offscreen, no network.
"""
import os
import sys
import time
from pathlib import Path

import _harness  # noqa: E402  (sets up the offscreen sandbox)
from _harness import make_app, pump, set_theme, snap  # noqa: E402

app = make_app("dark")

from PySide6.QtCore import Qt, QtMsgType, qInstallMessageHandler  # noqa: E402

from ftptus.sftp import RemoteEntry  # noqa: E402
from ftptus.ui.conflict_dialog import ConflictDialog, Copy, facts_line, when  # noqa: E402

QT_PROBLEMS: list[str] = []
OFFSCREEN_NOISE = ("does not support propagateSizeHints",)


def _qt_messages(kind, _context, message) -> None:
    if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
        if not any(noise in message for noise in OFFSCREEN_NOISE):
            QT_PROBLEMS.append(message)


qInstallMessageHandler(_qt_messages)
failures: list[str] = []
SERVER = "/srv/files/2026"


def check(cond: bool, what: str) -> None:
    print(("  ok  " if cond else "  FAIL ") + what)
    if not cond:
        failures.append(what)


def local_file(name: str, size: int, age_days: float) -> str:
    """A real file in the sandbox, `size` bytes (sparse), changed `age_days` ago."""
    folder = Path(os.environ["FTPTUS_HOME"]) / "conflict-local"
    folder.mkdir(exist_ok=True)
    path = folder / name
    with open(path, "wb") as fh:
        fh.truncate(size)
    stamp = time.time() - age_days * 86400
    os.utime(path, (stamp, stamp))
    return str(path)


def days_ago_noon(days: int) -> float:
    """Noon, `days` days ago (3 days ago reads as a weekday: 'Monday')."""
    now = time.localtime()
    return time.mktime((now.tm_year, now.tm_mon, now.tm_mday - days, 12, 0, 0, 0, 0, -1))


def dialogs():
    here = local_file("holiday.mkv", 1_234_000_000, 0)
    there = RemoteEntry("holiday.mkv", f"{SERVER}/holiday.mkv", False, 1_100_000_000,
                        days_ago_noon(3))
    folder_here = Path(os.environ["FTPTUS_HOME"]) / "conflict-local" / "Harbour Lights (2024)"
    folder_here.mkdir(parents=True, exist_ok=True)
    folder_there = RemoteEntry("Harbour Lights (2024)", f"{SERVER}/Harbour Lights (2024)", True,
                               0, days_ago_noon(3))
    return {
        "file": lambda: ConflictDialog("holiday.mkv", SERVER, False, "holiday (2).mkv",
                                       others=2, on_server=there, on_this_computer=here),
        "folder": lambda: ConflictDialog("Harbour Lights (2024)", SERVER, True,
                                         "Harbour Lights (2024) (2)", on_server=folder_there,
                                         on_this_computer=str(folder_here)),
        "kinds": lambda: ConflictDialog("notes.txt", SERVER, False, "notes (2).txt",
                                        can_replace=False, on_server=Copy(True),
                                        on_this_computer=Copy(False, 48_200, time.time())),
        "no-facts": lambda: ConflictDialog("holiday.mkv", SERVER, False, "holiday (2).mkv"),
    }, here, there


def render() -> None:
    makers, _here, _there = dialogs()
    for theme_name in ("dark", "light"):
        set_theme(theme_name)
        for tag, make in makers.items():
            d = make()
            print(snap(d, f"conflict-facts-{tag}-{theme_name}", settle=0.3))
            d.close()
            d.deleteLater()
            pump(0.05)
    set_theme("dark")


def checks() -> None:
    print("checks:")
    makers, here, there = dialogs()
    d = makers["file"]()
    today, weekday = when(os.lstat(here).st_mtime), when(there.mtime)
    check(d.facts_text() == f"On the server: 1.1 GB, {weekday} · On this computer: 1.2 GB, {today}",
          f"a file: both sizes and dates ({d.facts_text()!r})")
    check(today.startswith("today at ") and weekday.endswith("day") and " " not in weekday,
          f"dates read as in a sentence: {today!r}, {weekday!r}")
    check(d.facts.textFormat() == Qt.PlainText and d.facts.isVisibleTo(d)
          and d.facts.text().replace("\u00a0", " ") == d.facts_text()
          and d.facts.accessibleName() == d.facts_text(),
          "the facts line is shown, as plain text (each copy's words kept together)")
    check(d.sentence() == f"“holiday.mkv” is already in {SERVER} on the server.",
          "the question is unchanged")
    d.deleteLater()

    d = makers["folder"]()
    check(d.facts_text() == "On the server: a folder · On this computer: a folder",
          f"folders: just 'a folder' ({d.facts_text()!r})")
    d.deleteLater()
    d = makers["kinds"]()
    check(d.facts_text().startswith("On the server: a folder · On this computer: 48.2 kB, today at "),
          f"a file meeting a folder says which is which ({d.facts_text()!r})")
    d.deleteLater()
    d = makers["no-facts"]()
    check(d.facts_text() == "" and not d.facts.isVisibleTo(d),
          "without facts (the old call) the dialog is as before")
    d.deleteLater()

    # Only what's known is said; a link on this computer gives no facts.
    link = Path(here).with_name("link.mkv")
    if not link.is_symlink():
        link.symlink_to(here)
    check(facts_line(there, str(link)) == f"On the server: 1.1 GB, {weekday}",
          f"a link is never followed for facts ({facts_line(there, str(link))!r})")
    check(facts_line(None, "/nowhere/at/all") == "", "nothing known: no line")
    check(facts_line(RemoteEntry("a", "/a", False, 5, 0.0)) == "On the server: 5 bytes",
          "no date known: just the size")
    check(not QT_PROBLEMS, "no Qt warnings" + (f": {QT_PROBLEMS}" if QT_PROBLEMS else ""))


if __name__ == "__main__":
    if "--checks-only" not in sys.argv:
        render()
    checks()
    if failures:
        print(f"\n{len(failures)} check(s) failed:\n  " + "\n  ".join(failures), file=sys.stderr)
        sys.exit(1)
    print("\nall checks passed")
