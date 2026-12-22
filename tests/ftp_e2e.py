#!/usr/bin/env python3
"""End-to-end FTP and FTPS through the real main window, against local servers.

For each of plain FTP, FTPS (explicit TLS) and FTPS (implicit TLS), a
pyftpdlib server on 127.0.0.1 (tests/unit/_ftp_live_server.py, in its own
process, each download data connection limited to 1 MiB/s) with a fresh
self-signed certificate serves a small tree; the window connects (answering
the certificate dialog the way a person would), lists the start folder,
measures a folder, and downloads a 48 MiB file and a folder through lftp
into the folder open in "This computer", checking every byte with MD5.

Then uploads, the way a person would: "This computer" is pointed at a
temporary folder, a file and a folder are ticked and Upload is clicked; names
already on the server are answered in the "already on the server" question
with Replace, Keep both and Skip; a file is dropped on the server list.  The
server must end up with identical bytes (MD5), the replaced file replaced,
the kept one beside the original and the skipped one untouched.  Also checks
that lftp never has the password on its command line.

Last, changing things on the server through the server pane's menus and
the real dialogs: New folder… makes a folder, Rename… renames it (a name
already there is refused in the dialog), and Delete (asked first; Cancel
deletes nothing) removes it and a tree holding a name the list hides and a
link pointing out of it, whose target must survive.

Offline and sandboxed: nothing leaves 127.0.0.1, and the app's own files go to
a temporary FTPTUS_HOME.  Needs python-pyftpdlib and python-pyopenssl.

    python3 tests/ftp_e2e.py            # all three
    python3 tests/ftp_e2e.py ftps       # just one
"""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

# The unit-test package sets up the sandbox (FTPTUS_HOME, offscreen Qt) and
# has the local FTP server the transfer tests use.
import tests.unit  # noqa: E402, F401
from tests.unit import test_lftp_ftp_live as live  # noqa: E402

from PySide6.QtCore import QEventLoop, QMimeData, QPointF, Qt, QTimer, QUrl  # noqa: E402
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ftptus import localfs  # noqa: E402
from ftptus.config import Settings  # noqa: E402
from ftptus.jobs import Phase  # noqa: E402

WRITE = "elradfmwMT"        # pyftpdlib: the account may upload, rename and make folders

T0 = time.monotonic()
RESULTS: list[tuple[bool, str, str]] = []


def log(msg: str) -> None:
    print(f"[{time.monotonic() - T0:6.1f}s] {msg}", flush=True)


def check(ok: bool, what: str, detail: str = "") -> None:
    RESULTS.append((bool(ok), what, detail))
    print(f"  [{'ok  ' if ok else 'FAIL'}] {what}" + (f" — {detail}" if detail else ""), flush=True)


def pump(app, seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents(QEventLoop.AllEvents, 50)
        time.sleep(0.01)


def wait_for(app, pred, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents(QEventLoop.AllEvents, 50)
        if pred():
            return True
        time.sleep(0.02)
    return bool(pred())


def md5(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_md5s(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): md5(p) for p in sorted(root.rglob("*")) if p.is_file()}


def build_tree(home: Path) -> None:
    pub = home / "pub"
    (pub / "Season 1" / "Extras").mkdir(parents=True)
    with open(pub / "Big File.bin", "wb") as fh:
        for _ in range(48):
            fh.write(os.urandom(1 << 20))
    # At 16 connections, 6 MiB can finish between two 1 s progress
    # samples. Give the live per-file percentage check one longer transfer
    # without allocating a second large test input.
    os.link(pub / "Big File.bin", pub / "Season 1" / "Episode 01.mkv")
    for i in (2, 3):
        (pub / "Season 1" / f"Episode {i:02d}.mkv").write_bytes(os.urandom(6 << 20))
    (pub / "Season 1" / "Extras" / "notes.txt").write_text("behind the scenes\n")


def cmdline_has(pid: int, secret: str) -> bool:
    if sys.platform == "darwin":            # no /proc: psutil reads it (own processes)
        import psutil
        try:
            return any(secret in arg for arg in psutil.Process(pid).cmdline())
        except psutil.Error:
            return False
    try:
        return secret.encode() in Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False


RATE = 1024 * 1024     # bytes per second per data connection


class _TempFolders(localfs.LocalBackend):
    """"This computer" for the test: real listings of the temporary folders,
    but never the real computer's drives or places."""

    def places(self, recent):
        return []

    def is_network(self, path: str) -> bool:
        return False

    def missing_drive(self, path: str) -> str:
        return ""

    def free_space(self, path: str):
        st = os.statvfs(path)
        return st.f_bavail * st.f_frsize, "This computer"


def build_uploads(local: Path, target: Path) -> None:
    """Things to upload (local) and what the server folder already has (target)."""
    (local / "Up Folder" / "Inside").mkdir(parents=True)
    with open(local / "Up File.bin", "wb") as fh:
        fh.write(os.urandom(8 << 20))
    (local / "Up Folder" / "a.bin").write_bytes(os.urandom(3 << 20))
    (local / "Up Folder" / "Inside" / "b.txt").write_text("a small file inside\n")
    (local / "Dropped.bin").write_bytes(os.urandom(1 << 20))
    target.mkdir()
    for name in ("Clash.txt", "Keep.txt", "Skip.txt"):
        (local / name).write_text(f"{name}: the new copy, from this computer\n")
        (target / name).write_text(f"{name}: the old copy, already on the server\n")


def build_manage(home: Path, protocol: str) -> None:
    """A folder to change things in: something to delete with a hostile name
    and a link pointing outside it, at what must survive."""
    base = home / f"manage-{protocol}"
    (base / "doomed" / "sub").mkdir(parents=True)
    (base / "doomed" / "sub" / "a.bin").write_bytes(os.urandom(1 << 16))
    (base / "doomed" / "tab\tname.txt").write_text("hidden from the list, deleted all the same\n")
    (base / "doomed" / "notes.txt").write_text("notes\n")
    keep = home / f"keep-{protocol}"
    keep.mkdir()
    (keep / "precious.txt").write_text("must survive\n")
    os.symlink(f"../../keep-{protocol}", base / "doomed" / "link")


def run(app, protocol: str, home: Path, certfile: Path, work: Path) -> None:
    from ftptus.ui.conflict_dialog import ConflictDialog
    from ftptus.ui.item_dialogs import DeleteDialog, NameDialog
    from ftptus.ui.main_window import MainWindow
    from ftptus.ui.onboarding import TrustCertificateDialog

    log(f"=== {protocol}")
    tls = {"ftp": None, "ftps": "explicit", "ftps-implicit": "implicit"}[protocol]
    server = live._Server(home, work, tls=tls, certfile=certfile if tls else None, rate=RATE,
                          perm=WRITE)
    dest = work / f"dest-{protocol}"
    dest.mkdir()
    local = work / f"local-{protocol}"
    target_name = f"up-{protocol}"
    build_uploads(local, home / target_name)
    build_manage(home, protocol)
    settings = Settings()
    settings.protocol = protocol
    settings.host, settings.port, settings.user = "127.0.0.1", server.port, live.USER
    settings.notifications = False
    settings.staging_dir = str(work / "staging")
    settings.local_folder = str(dest)            # downloads go into the folder open there
    settings.save()

    asked: list[str] = []
    conflicts: list[str] = []
    answers: list[str] = []
    person = Person()

    def answer_dialogs() -> None:
        box = QApplication.activeModalWidget()
        if isinstance(box, TrustCertificateDialog):
            asked.append(box.fingerprint)
            box.trust_button.click()
        elif isinstance(box, ConflictDialog) and box.isVisible():
            conflicts.append(box.sentence())
            choice = answers.pop(0) if answers else "skip"
            {"replace": box.replace_button, "keep": box.keep_button,
             "skip": box.skip_button}[choice].click()
        elif isinstance(box, NameDialog) and box.isVisible():
            box.edit.setText(person.names.pop(0) if person.names else "")
            person.said.append(box.problem())
            if box.ok_button.isEnabled():
                box.ok_button.click()
            else:
                box.cancel_button.click()
        elif isinstance(box, DeleteDialog) and box.isVisible():
            person.questions.append(box.question())
            yes = person.deletes.pop(0) if person.deletes else False
            (box.delete_button if yes else box.cancel_button).click()

    timer = QTimer()
    timer.setInterval(100)
    timer.timeout.connect(answer_dialogs)
    timer.start()

    window = MainWindow(settings, local_backend=_TempFolders())
    window.confirm_quit = False
    window._password = live.PASSWORD       # as if typed into the password prompt
    failures: list = []
    window.backend.connect_failed.connect(lambda k, m: failures.append((k, m)))
    window.resize(1300, 860)
    window.show()
    try:
        ok = wait_for(app, lambda: bool(window.backend.root_path)
                      and window.browser.current_path() == window.backend.root_path
                      and bool(window.browser.visible_entries()), 30)
        check(ok, f"{protocol}: connects and lists the start folder",
              f"{window.backend.auth_mode} · {[e.name for e in window.browser.visible_entries()]}")
        if protocol == "ftp":
            check(not asked, f"{protocol}: no certificate question")
        else:
            check(len(asked) == 1 and asked[0] == window.backend.certificate.sha256
                  if window.backend.certificate else len(asked) == 1,
                  f"{protocol}: the self-signed certificate is asked about once, then trusted",
                  f"{len(asked)} question(s)")
            check(all(k != "cert" for k, _ in failures[1:]), f"{protocol}: no second refusal")
        if not ok:
            return

        def open_and_tick(folder: str, name: str) -> bool:
            window.browser.open_folder(folder)
            if not wait_for(app, lambda: window.browser.current_path() == folder and any(
                    e.name == name for e in window.browser.visible_entries()), 20):
                return False
            window.browser.clear_selection()
            return window.browser.check_entry(name, True)

        # a folder: measured when ticked, then downloaded with mirror
        check(open_and_tick("/pub", "Season 1"), f"{protocol}: ticks a folder")
        expected = sum(p.stat().st_size for p in (home / "pub" / "Season 1").rglob("*") if p.is_file())
        measured = wait_for(app, lambda: window._sizes.get("/pub/Season 1") == expected, 30)
        check(measured, f"{protocol}: measures the folder",
              f"{window._sizes.get('/pub/Season 1')} of {expected} bytes")
        check(window.local_pane.current_folder() == str(dest)
              and window.download_bar.picker.destination() == str(dest),
              f"{protocol}: downloads go into the folder open in This computer")
        window.download_bar.download_button.click()
        folder_job = window.manager.jobs[-1]

        check(open_and_tick("/pub", "Big File.bin"), f"{protocol}: ticks a file")
        window.download_bar.download_button.click()
        file_job = window.manager.jobs[-1]

        leaked = False
        most_conns = 0
        live_rows: set[str] = set()          # what the folder's file rows said meanwhile
        seen_downloading: dict[str, int] = {}  # a file's row: checks it said Downloading
        speeds: set[str] = set()             # the speeds file rows showed
        start = time.monotonic()
        while time.monotonic() - start < 180:
            pump(app, 0.5)
            if folder_job.phase is Phase.DOWNLOADING:
                window.downloads.show_files(folder_job.id)
                rows = window.downloads.file_rows(folder_job.id)
                live_rows.update(r["Status"] + (" %" if r["Progress"] not in ("", "100%") else "")
                                 for r in rows)
                for r in rows:
                    if r["Status"] == "Downloading":
                        seen_downloading[r["Name"]] = seen_downloading.get(r["Name"], 0) + 1
                    if r["Speed"]:
                        speeds.add(r["Speed"])
            for proc in list(window.manager._procs.values()):
                leaked = leaked or cmdline_has(proc.pid, live.PASSWORD)
            most_conns = max(most_conns, file_job.connections or 0, folder_job.connections or 0)
            if all(j.phase in (Phase.DONE, Phase.FAILED) for j in (file_job, folder_job)):
                break
        took = time.monotonic() - start
        for job in (folder_job, file_job):
            check(job.phase is Phase.DONE, f"{protocol}: {job.name} finishes",
                  f"{job.phase} {job.error or ''}".strip())
        check({"Downloading %", "Waiting"} <= live_rows or {"Downloading %", "Done"} <= live_rows,
              f"{protocol}: while the folder downloads, its files' rows follow it",
              str(sorted(live_rows)))
        if max(seen_downloading.values(), default=0) >= 3:    # long enough to be timed
            check(bool(speeds), f"{protocol}: a file being downloaded shows its own speed",
                  f"{sorted(speeds)} · {seen_downloading}")
        check(not leaked, f"{protocol}: the password never appears on lftp's command line")
        if took >= 4:           # the manager samples connections once a second
            check(most_conns > 1, f"{protocol}: several connections at once", f"up to {most_conns}")
        if took >= 20 or "--logs" in sys.argv:
            for job in (folder_job, file_job):
                lines = Path(job.log_path).read_text(errors="replace").splitlines() if job.log_path else []
                print(f"    --- {job.name} log (last 25 lines)")
                for line in lines[-25:]:
                    print("    " + line)
        if file_job.phase is Phase.DONE:
            check(md5(dest / "Big File.bin") == md5(home / "pub" / "Big File.bin"),
                  f"{protocol}: the 48 MiB file is identical (MD5)", f"{took:.1f} s for both")
        if folder_job.phase is Phase.DONE:
            check(tree_md5s(dest / "Season 1") == tree_md5s(home / "pub" / "Season 1"),
                  f"{protocol}: every file in the folder is identical (MD5)")
            panel = window.downloads
            pump(app, 0.2)
            panel.show_files(folder_job.id)
            rows = panel.file_rows(folder_job.id)
            want = sorted(str(p.relative_to(home / "pub" / "Season 1"))
                          for p in (home / "pub" / "Season 1").rglob("*") if p.is_file())
            check(sorted(r["Name"] for r in rows) == want
                  and all(r["Status"] == "Done" for r in rows),
                  f"{protocol}: the folder's row lists each of its files, done",
                  str([(r["Name"], r["Status"]) for r in rows]))

        if protocol == "ftp":
            full_drive_checks(app, window, home, work, open_and_tick)
        upload_checks(app, window, protocol, home, local, target_name, answers, conflicts)
        manage_checks(app, window, protocol, home, person)
    finally:
        timer.stop()
        window.close()
        pump(app, 0.5)
        window.deleteLater()
        pump(app, 0.2)
        server.stop()


def full_drive_checks(app, window, home: Path, work: Path, open_and_tick) -> None:
    """A drive that fills up while lftp writes to it: the download stops
    before it gets below the drive's safety floor, keeps what it has, says
    so, and carries on intact after Try again.  The drive is real; only how
    full it is comes from the test: roomy at the start, then something else
    fills it once a few megabytes are in."""
    from unittest import mock

    from ftptus import fsinfo, jobs
    full = work / "dest-full"
    full.mkdir()
    floor = fsinfo.space_floor(full)
    real = jobs.free_bytes
    filled = {"on": True}

    def written() -> int:
        return sum(p.lstat().st_blocks * 512 for p in full.rglob("*") if p.is_file())

    def free(path) -> int:
        if not str(path).startswith(str(full)):
            return real(path)
        if filled["on"] and written() >= 6 << 20:
            return floor - (1 << 20)           # something else filled the drive
        return 4 << 30

    with mock.patch.object(jobs, "free_bytes", side_effect=free):
        window.local_pane.set_folder(str(full))
        ok = wait_for(app, lambda: window.download_bar.picker.destination() == str(full), 10)
        check(ok and open_and_tick("/pub", "Big File.bin"), "full drive: a file to download")
        window.download_bar.download_button.click()
        job = window.manager.jobs[-1]
        wait_for(app, lambda: job.phase is Phase.FAILED or job.phase is Phase.DONE, 60)
        part = full / "Big File.bin"
        kept = part.lstat().st_blocks * 512 if part.exists() else 0
        check(job.phase is Phase.FAILED and "is nearly full" in job.error,
              "full drive: the download stops before the drive fills",
              f"{job.phase} {job.error}")
        check(not window.manager._procs.get(job.id), "full drive: lftp is stopped")
        check(0 < kept < 48 << 20, "full drive: what it had is kept", f"{kept} bytes")
        status = window.downloads.status_text(job.id)
        check(status.startswith("Couldn't download · stopped before the drive filled up"),
              "full drive: it says so in plain words", status)
        filled["on"] = False                    # room again
        window.manager.enqueue_again(job.id)
        wait_for(app, lambda: job.phase in (Phase.DONE, Phase.FAILED), 60)
        same = job.phase is Phase.DONE and md5(part) == md5(home / "pub" / "Big File.bin")
        detail = f"{job.phase} {job.error}"
        if not same and part.exists():
            got, want = part.read_bytes(), (home / "pub" / "Big File.bin").read_bytes()
            bad = [i for i in range(0, max(len(got), len(want)), 1 << 20)
                   if got[i:i + (1 << 20)] != want[i:i + (1 << 20)]]
            zero = all(got[i:i + (1 << 20)] == bytes(1 << 20) for i in bad)
            detail += (f" · {len(got)} of {len(want)} bytes; MiB that differ: {bad}; all zeros: {zero}"
                       f" · in the folder: {sorted(x.name for x in full.iterdir())}")
        check(same, "full drive: Try again carries on and the file is intact", detail)

    # Paused in its first second, before lftp first saved its progress, and
    # carried on: the file must still arrive intact.
    early = work / "dest-early"
    early.mkdir()
    window.local_pane.set_folder(str(early))
    ok = wait_for(app, lambda: window.download_bar.picker.destination() == str(early), 10)
    check(ok and open_and_tick("/pub", "Big File.bin"), "early pause: a file to download")
    window.download_bar.download_button.click()
    job = window.manager.jobs[-1]
    part = early / "Big File.bin"
    wait_for(app, lambda: part.exists() and part.lstat().st_blocks > 0, 20)
    window.manager.pause(job.id)
    holes = part.exists() and part.lstat().st_blocks * 512 < part.lstat().st_size
    window.manager.enqueue_again(job.id)
    wait_for(app, lambda: job.phase in (Phase.DONE, Phase.FAILED), 60)
    check(job.phase is Phase.DONE and md5(part) == md5(home / "pub" / "Big File.bin"),
          "early pause: carried on, the file is intact",
          f"{job.phase} {job.error} · paused with holes: {holes}")


def guest_checks(app, home: Path, work: Path) -> None:
    """A server with no sign-in (a device on the home network): added through
    the real Add a server dialog with the user name left empty, it connects
    as a guest without asking for a password, and downloads."""
    from ftptus.ui.main_window import MainWindow
    from ftptus.ui.onboarding import PasswordPrompt, SetupWizard

    log("=== ftp, no sign-in")
    server = live._Server(home, work, anonymous=True)
    dest = work / "dest-guest"
    dest.mkdir()
    settings = Settings()
    settings.protocol, settings.host, settings.port = "ftp", "127.0.0.1", server.port
    settings.user = live.USER                    # another account first, then the guest one
    settings.notifications = False
    settings.staging_dir = str(work / "staging")
    settings.local_folder = str(dest)
    settings.save()
    prompts: list[str] = []
    wizard_said: list[str] = []

    def answer_dialogs() -> None:
        for box in QApplication.topLevelWidgets():
            if not box.isVisible():
                continue
            if isinstance(box, SetupWizard):
                if box._on_welcome():
                    box.show_details()
                    continue
                box.set_protocol("ftp")
                box.address.setText("127.0.0.1")
                box.user.setText("")
                box.port.setText(str(server.port))
                wizard_said.append(box.sign_in_note.text.text()
                                   if hasattr(box.sign_in_note, "text") else "")
                box.accept()
            elif isinstance(box, PasswordPrompt):
                prompts.append("asked")
                box.reject()

    timer = QTimer()
    timer.setInterval(100)
    timer.timeout.connect(answer_dialogs)
    timer.start()
    window = MainWindow(settings, local_backend=_TempFolders())
    window.confirm_quit = False
    window._password = live.PASSWORD
    window.resize(1300, 860)
    window.show()
    try:
        wait_for(app, lambda: bool(window.backend.root_path), 20)
        window._add_server()
        ok = wait_for(app, lambda: window.settings.user == "anonymous" and window.backend.is_connected
                      and bool(window.browser.visible_entries()), 20)
        check(ok, "guest: an empty user name saves and connects as anonymous",
              f"{window.settings.user!r} · {[e.name for e in window.browser.visible_entries()]}")
        check(not prompts, "guest: no password is asked for", f"{prompts}")
        check(any("guest" in s for s in wizard_said), "guest: the dialog says it signs in as a guest",
              f"{wizard_said}")
        check(("USER", "anonymous") in server.commands, "guest: the server is sent USER anonymous")
        window.browser.open_folder("/pub/Season 1/Extras")
        ok = wait_for(app, lambda: any(e.name == "notes.txt" for e in window.browser.visible_entries()), 20)
        window.browser.clear_selection()
        ok = ok and window.browser.check_entry("notes.txt", True)
        check(ok, "guest: ticks a file")
        window.download_bar.download_button.click()
        job = window.manager.jobs[-1]
        wait_for(app, lambda: job.phase in (Phase.DONE, Phase.FAILED), 60)
        check(job.phase is Phase.DONE and (dest / "notes.txt").read_text() == "behind the scenes\n",
              "guest: the download signs in as a guest too and finishes",
              f"{job.phase} {job.error or ''} {job.waiting_reason}".strip())
    finally:
        timer.stop()
        window.close()
        pump(app, 0.5)
        window.deleteLater()
        pump(app, 0.2)
        server.stop()


def upload_checks(app, window, protocol: str, home: Path, local: Path, target_name: str,
                  answers: list, conflicts: list) -> None:
    """Upload through "This computer" and by dropping on the server list."""
    folder = f"/{target_name}"
    target = home / target_name
    lp, br = window.local_pane, window.browser
    lp.set_folder(str(local))
    ok = wait_for(app, lambda: lp.state() == "list" and lp.current_folder() == str(local)
                  and len(lp.visible_entries()) >= 6, 15)
    check(ok, f"{protocol}: This computer opens the folder to upload from")
    br.open_folder(folder)
    ok = wait_for(app, lambda: br.current_path() == folder and any(
        e.name == "Clash.txt" for e in br.visible_entries()), 20)
    check(ok and lp._target == folder, f"{protocol}: the server folder open is the upload target")
    if not ok:
        return
    before = len(window.manager.jobs)

    # a file and a folder, no names taken: straight into the queue
    lp.tick("Up File.bin")
    lp.tick("Up Folder")
    lp.action_bar.upload_button.click()
    # names already there: Replace, Keep both, Skip (asked in name order)
    answers[:] = ["replace", "keep", "skip"]
    for name in ("Clash.txt", "Keep.txt", "Skip.txt"):
        lp.tick(name)
    lp.action_bar.upload_button.click()
    wait_for(app, lambda: not answers, 10)
    check(len(conflicts) == 3
          and conflicts[0] == f"\u201cClash.txt\u201d is already in {folder} on the server.",
          f"{protocol}: names already on the server are asked about, one by one", f"{conflicts}")
    # a file dropped from the file manager onto the server list
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(local / "Dropped.bin"))])
    vp = br.table.viewport()
    pos = QPointF(vp.width() / 2, vp.height() - 6)
    for ev in (QDragEnterEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier),
               QDragMoveEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier),
               QDropEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)):
        QApplication.sendEvent(vp, ev)
    # The drop is queued once the folder's listing is known: at once from the
    # cache, or after a fresh listing when the uploads above have already
    # finished and refreshed it.
    wait_for(app, lambda: any(j.remote_path == f"{folder}/Dropped.bin"
                              for j in window.manager.jobs[before:]), 15)
    jobs = window.manager.jobs[before:]
    by_path = {j.remote_path: j for j in jobs}
    expected = {f"{folder}/Up File.bin", f"{folder}/Up Folder", f"{folder}/Clash.txt",
                f"{folder}/Keep (2).txt", f"{folder}/Dropped.bin"}
    check(set(by_path) == expected and all(j.is_upload for j in jobs),
          f"{protocol}: five uploads queued (Skip left one out)", f"{sorted(by_path)}")
    clash, kept = by_path.get(f"{folder}/Clash.txt"), by_path.get(f"{folder}/Keep (2).txt")
    check(clash is not None and clash.overwrite and kept is not None and not kept.overwrite,
          f"{protocol}: only the one answered Replace may replace")

    leaked = False
    start = time.monotonic()
    while time.monotonic() - start < 180:
        pump(app, 0.3)
        for proc in list(window.manager._procs.values()):
            leaked = leaked or cmdline_has(proc.pid, live.PASSWORD)
        if all(j.phase in (Phase.DONE, Phase.FAILED, Phase.PAUSED, Phase.CANCELLED) for j in jobs):
            break
    for job in jobs:
        check(job.phase is Phase.DONE, f"{protocol}: upload {job.name} finishes",
              f"{job.phase} {job.error or ''}".strip())
    check(not leaked, f"{protocol}: the password never appears on lftp's command line (uploads)")
    if jobs and all(j.phase is Phase.DONE for j in jobs):
        check(md5(target / "Up File.bin") == md5(local / "Up File.bin")
              and md5(target / "Dropped.bin") == md5(local / "Dropped.bin"),
              f"{protocol}: the server has identical bytes (MD5)")
        check(tree_md5s(target / "Up Folder") == tree_md5s(local / "Up Folder"),
              f"{protocol}: every file of the uploaded folder is identical (MD5)")
        check((target / "Clash.txt").read_text() == (local / "Clash.txt").read_text(),
              f"{protocol}: Replace replaced the copy on the server")
        check((target / "Keep (2).txt").read_text() == (local / "Keep.txt").read_text()
              and "old copy" in (target / "Keep.txt").read_text(),
              f"{protocol}: Keep both put the new one beside the old one")
        check("old copy" in (target / "Skip.txt").read_text(),
              f"{protocol}: Skip left the server's copy alone")
        shown = wait_for(app, lambda: {"Keep (2).txt", "Dropped.bin", "Up Folder"} <= {
            e.name for e in br.visible_entries()}, 10)
        check(shown, f"{protocol}: the server folder on screen shows the uploads",
              f"{sorted(e.name for e in br.visible_entries())}")


class Person:
    """What the person types and answers in the new folder / rename /
    delete dialogs, and what those said."""

    def __init__(self) -> None:
        self.names: list[str] = []          # typed into the next name dialogs
        self.deletes: list[bool] = []       # the next delete questions: Delete (True) or Cancel
        self.said: list[str] = []           # each name dialog's problem with what was typed
        self.questions: list[str] = []


def manage_checks(app, window, protocol: str, home: Path, person: Person) -> None:
    """New folder → rename → delete, through the server pane's menus and the
    real dialogs, against the server's real folder."""
    folder = f"/manage-{protocol}"
    base = home / f"manage-{protocol}"
    br = window.browser

    def listed() -> set[str]:
        return {e.name for e in br.visible_entries()}

    def action(menu, text: str):
        return next(a for a in menu.actions() if a.text() == text)

    def row(name: str) -> int:
        m = br.table.entry_model()
        return next(r for r in range(m.rowCount()) if m.entry(r).name == name)

    br.open_folder(folder)
    ok = wait_for(app, lambda: br.current_path() == folder and "doomed" in listed(), 20)
    check(ok, f"{protocol}: opens the folder to change things in", f"{sorted(listed())}")
    if not ok:
        return

    # New folder…
    person.names[:] = ["Made by test"]
    action(br.menu_for_folder(), "New folder…").trigger()
    ok = wait_for(app, lambda: (base / "Made by test").is_dir() and "Made by test" in listed(), 20)
    check(ok, f"{protocol}: New folder… makes it on the server, and it is listed",
          f"{sorted(listed())}")
    cur = br.table.currentIndex()
    check(cur.isValid() and br.table.entry_model().entry(cur.row()).name == "Made by test",
          f"{protocol}: …and picked in the list")

    # Rename…: a name already there is refused in the dialog; then a free one
    person.names[:] = ["doomed"]
    person.said.clear()
    action(br.menu_for_row(row("Made by test")), "Rename…").trigger()
    wait_for(app, lambda: bool(person.said), 5)
    check(person.said == ["There's already something called “doomed” here."]
          and (base / "Made by test").is_dir(),
          f"{protocol}: renaming to a name already there is refused before anything is sent",
          f"{person.said}")
    person.names[:] = ["Renamed folder"]
    action(br.menu_for_row(row("Made by test")), "Rename…").trigger()
    ok = wait_for(app, lambda: (base / "Renamed folder").is_dir()
                  and not (base / "Made by test").exists() and "Renamed folder" in listed()
                  and "Made by test" not in listed(), 20)
    check(ok, f"{protocol}: Rename… renames it on the server and in the list", f"{sorted(listed())}")

    # Delete: two ticked items, one a tree with a hidden name and a link out of it
    br.clear_selection()
    br.check_entry("Renamed folder")
    br.check_entry("doomed")
    person.deletes[:] = [False, True]
    br.table.setFocus()
    br.request_delete()                     # the Delete key: Cancel first
    pump(app, 0.5)
    check(person.questions == ["Delete 2 items from the server?"] and (base / "doomed").is_dir(),
          f"{protocol}: Delete asks first, and Cancel deletes nothing", f"{person.questions}")
    br.request_delete()
    ok = wait_for(app, lambda: not os.path.lexists(base / "doomed")
                  and not (base / "Renamed folder").exists()
                  and not ({"doomed", "Renamed folder"} & listed()), 30)
    check(ok, f"{protocol}: Delete removes both from the server, hidden names and all",
          f"{sorted(p.name for p in base.iterdir())} · {sorted(listed())}")
    check((home / f"keep-{protocol}" / "precious.txt").read_text() == "must survive\n",
          f"{protocol}: the folder the link pointed at is untouched")
    ok = wait_for(app, lambda: window.notice.text.text() == "Deleted 2 items from the server", 5)
    check(ok, f"{protocol}: …and the notice says so", window.notice.text.text())
    check(not br.selected_entries(), f"{protocol}: …and their ticks are gone")


def main() -> int:
    from ftptus.__main__ import make_application

    wanted = [a for a in sys.argv[1:] if a in ("ftp", "ftps", "ftps-implicit")] \
        or ["ftp", "ftps", "ftps-implicit"]
    app = make_application(sys.argv[:1])
    if live.pyftpdlib is None or live.OpenSSL is None:
        sys.exit("needs python-pyftpdlib and python-pyopenssl:\n"
                 "  sudo pacman -S --needed python-pyftpdlib python-pyopenssl")
    with tempfile.TemporaryDirectory(prefix="ftptus-e2e-") as tmp:
        work = Path(tmp)
        home = work / "server"
        home.mkdir()
        build_tree(home)
        certfile, _der = live._make_cert(work, "server")
        for protocol in wanted:
            run(app, protocol, home, certfile, work)
        if "ftp" in wanted:
            guest_checks(app, home, work)
    failed = [r for r in RESULTS if not r[0]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
