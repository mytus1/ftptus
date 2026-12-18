#!/usr/bin/env python3
"""A download into a share opened the KDE way (smb://…), through the real
main window: kio-fuse, preparation on this computer, the move onto the share.

A throwaway Samba share runs as this user on 127.0.0.1 (a high port, a guest
share of a temporary folder; nothing else is shared and nothing leaves the
machine), and a local FTP server serves a file and a folder.  The address
smb://127.0.0.1:<port>/share is typed into "This computer" the way a person
would paste it; the window asks the desktop's kio-fuse to open it, then the
file and the folder are downloaded into it.  Every byte must arrive in the
shared folder (MD5), each prepared on this computer first.

kio-fuse is the desktop session's own service: the test asks it to open the
test share, and nothing else.  Skipped (exit 0, says why) without smbd,
kio-fuse or pyftpdlib.

    python3 tests/smb_e2e.py
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ftp_e2e as e2e  # noqa: E402  (the sandbox, the FTP server and the checks)

from ftptus import kiofuse  # noqa: E402
from ftptus.config import Settings  # noqa: E402
from ftptus.jobs import Phase  # noqa: E402

live, check, wait_for, pump, md5, tree_md5s = (e2e.live, e2e.check, e2e.wait_for, e2e.pump,
                                               e2e.md5, e2e.tree_md5s)
SMBD = shutil.which("smbd") or ("/usr/bin/smbd" if os.access("/usr/bin/smbd", os.X_OK) else None)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_samba(work: Path) -> tuple[subprocess.Popen, int, Path]:
    share = work / "share"
    var = work / "samba"
    for d in ("lock", "state", "cache", "private", "pid", "log", "ncalrpc"):
        (var / d).mkdir(parents=True)
    share.mkdir()
    port = free_port()
    conf = var / "smb.conf"
    conf.write_text("\n".join([
        "[global]", "server role = standalone server", f"smb ports = {port}",
        "bind interfaces only = yes", "interfaces = lo", "disable netbios = yes",
        *(f"{k} directory = {var / d}" for k, d in (("lock", "lock"), ("state", "state"),
                                                    ("cache", "cache"), ("pid", "pid"))),
        f"private dir = {var / 'private'}", f"ncalrpc dir = {var / 'ncalrpc'}",
        f"log file = {var / 'log' / 'smbd.log'}",
        f"passdb backend = tdbsam:{var / 'private' / 'passdb.tdb'}",
        "map to guest = Bad User", f"guest account = {os.environ.get('USER') or 'nobody'}",
        "load printers = no", "printing = bsd", "printcap name = /dev/null",
        "[share]", f"path = {share}", "guest ok = yes", "guest only = yes", "read only = no",
        ""]))
    out = open(var / "log" / "smbd.out", "wb")
    proc = subprocess.Popen([SMBD, "-F", "--no-process-group", "--debug-stdout", "-d", "1",
                             "-s", str(conf)],
                            stdin=subprocess.PIPE,    # held open: smbd -F quits at its end
                            stdout=out, stderr=subprocess.STDOUT)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return proc, port, share
        time.sleep(0.2)
    proc.kill()
    raise RuntimeError("smbd didn't start: "
                       + (var / "log" / "smbd.out").read_text(errors="replace")[-600:])


def main() -> int:
    from ftptus.__main__ import make_application
    from ftptus.ui.main_window import MainWindow

    missing = [what for what, ok in (("smbd (samba)", SMBD), ("pyftpdlib", live.pyftpdlib),
                                     ("kio-fuse", shutil.which("busctl") is not None))
               if not ok]
    if sys.platform == "darwin" or missing:
        print("skipped: " + (", ".join(missing) or "Linux only") + " not available")
        return 0
    app = make_application(sys.argv[:1])
    with tempfile.TemporaryDirectory(prefix="ftptus-smb-") as tmp:
        work = Path(tmp)
        home = work / "server"
        home.mkdir()
        e2e.build_tree(home)
        samba, port, share = start_samba(work)
        server = live._Server(home, work, tls=None, certfile=None, rate=e2e.RATE, perm=e2e.WRITE)
        settings = Settings()
        settings.protocol = "ftp"
        settings.host, settings.port, settings.user = "127.0.0.1", server.port, live.USER
        settings.notifications = False
        settings.staging_dir = str(work / "staging")
        settings.local_folder = str(work)
        settings.save()
        window = MainWindow(settings, local_backend=e2e._TempFolders())
        window.confirm_quit = False
        window._password = live.PASSWORD
        window.resize(1300, 860)
        window.show()
        try:
            address = f"smb://127.0.0.1:{port}/share"
            window.local_pane.set_folder(address)           # as typed into its path bar
            opened = wait_for(app, lambda: kiofuse.is_kiofuse(window.local_pane.current_folder()),
                              60)
            here = window.local_pane.current_folder()
            check(opened, "the smb:// address opens as a folder in This computer", here)
            if not opened:
                return 1
            check(kiofuse.address_of(here) == address, "…the share's own folder", here)
            check(window.download_bar.picker.destination() == here,
                  "…and downloads go there", window.download_bar.picker.destination())
            place = window.download_bar.picker.place()
            check(place is not None and place.drive == "share" and place.needs_staging,
                  "…called by the share's name, prepared on this computer first",
                  str(place))
            check("0 B" not in " ".join(window.download_bar.picker.button.shown_text()),
                  "…with no '0 B free' (the share doesn't report its size)",
                  str(window.download_bar.picker.button.shown_text()))

            ok = wait_for(app, lambda: bool(window.browser.visible_entries()), 30)
            check(ok, "connected to the FTP server")
            jobs = []
            for name in ("Season 1", "Big File.bin"):
                window.browser.open_folder("/pub")
                wait_for(app, lambda: window.browser.current_path() == "/pub" and any(
                    e.name == name for e in window.browser.visible_entries()), 20)
                window.browser.clear_selection()
                window.browser.check_entry(name, True)
                wait_for(app, lambda: window.download_bar.download_button.isEnabled(), 30)
                window.download_bar.download_button.click()
                jobs.append(window.manager.jobs[-1])
            check(all(j.use_staging for j in jobs), "both are prepared on this computer first")
            done = wait_for(app, lambda: all(j.phase in (Phase.DONE, Phase.FAILED) for j in jobs),
                            240)
            for job in jobs:
                check(job.phase is Phase.DONE, f"{job.name} finishes",
                      f"{job.phase} {job.error or ''}".strip())
            if done:
                check(md5(share / "Big File.bin") == md5(home / "pub" / "Big File.bin"),
                      "the 48 MiB file is on the share, identical (MD5)")
                check(tree_md5s(share / "Season 1") == tree_md5s(home / "pub" / "Season 1"),
                      "every file of the folder is on the share, identical (MD5)")
                leftovers = [p for p in (work / "staging").rglob("*") if p.is_file()] \
                    if (work / "staging").exists() else []
                check(not leftovers, "nothing is left in the preparation folder",
                      str(leftovers[:3]))
        finally:
            window.close()
            pump(app, 0.5)
            server.stop()
            samba.kill()
            samba.wait(10)
    failed = [r for r in e2e.RESULTS if not r[0]]
    print(f"\n{len(e2e.RESULTS) - len(failed)}/{len(e2e.RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
