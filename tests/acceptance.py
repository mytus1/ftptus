#!/usr/bin/env python3
"""Live acceptance tests against the server.  THESE DOWNLOAD REAL DATA.

  launch    test 1: the real launcher starts on Wayland, no env workarounds
  baseline  manual `lftp pget -n 16` of one file with the spec's settings
  gui       tests 2-3 through the real main window: root listing, one file
  resume    tests 4-5: a folder to an NTFS drive (staging + move), with
            Cancel -> restart -> Resume -> quit -> restart -> Resume,
            each "restart" a new process

Only the app's own files are sandboxed (FTPTUS_HOME); the desktop
theme and ~/.ssh are the real ones.  Results go to --out as JSON and PNG.
"""
from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import hashlib
import json
import os
import posixpath
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
T0 = time.monotonic()

# Which rclone SFTP remote to read the connection from (--remote; default:
# the first SFTP remote rclone has).
REMOTE: str | None = None


# ---------------------------------------------------------------- helpers
def log(msg: str) -> None:
    print(f"[{time.monotonic() - T0:7.1f}s] {msg}", flush=True)


def gib(n: float) -> str:
    return f"{n / 1024 ** 3:.2f} GiB"


def mib_s(n: float) -> str:
    return f"{n / 1024 ** 2:.1f} MiB/s"


def connection_info() -> dict:
    from ftptus.rclone_import import read_remote
    info = read_remote(REMOTE)
    if not info.get("host"):
        sys.exit("no rclone SFTP remote found (pass --remote NAME)")
    return {"host": info["host"], "user": info["user"], "port": int(info.get("port", 22))}


def _ssh(info: dict) -> dict:
    return dict(host=info["host"], port=info["port"], username=info["user"],
                known_hosts=str(Path.home() / ".ssh" / "known_hosts"))


def remote_run(info: dict, cmd: str, timeout: int = 900) -> str:
    import asyncssh

    async def go() -> str:
        async with asyncssh.connect(**_ssh(info)) as conn:
            result = await asyncio.wait_for(conn.run(cmd, check=True), timeout)
            return result.stdout
    return asyncio.run(go())


def remote_files(info: dict, path: str) -> dict[str, int]:
    """{relative path: size} for a remote file or folder."""
    q = shlex.quote(path)
    out = remote_run(info, f"if [ -d {q} ]; then cd {q} && find . -type f -printf '%P\\t%s\\n'; "
                           f"else stat -c '%s' {q} | sed 's/^/\\t/'; fi")
    files = {}
    for line in out.splitlines():
        rel, _, size = line.rpartition("\t")
        files[rel] = int(size)
    return files


def remote_md5s(info: dict, path: str) -> dict[str, str]:
    q = shlex.quote(path)
    out = remote_run(info, f"if [ -d {q} ]; then cd {q} && find . -type f -print0 | xargs -0 md5sum; "
                           f"else md5sum -- {q}; fi")
    sums = {}
    for line in out.splitlines():
        digest, _, name = line.partition("  ")
        sums[name[2:] if name.startswith("./") else ""] = digest
    return sums


def local_md5(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def local_files(path: Path) -> dict[str, int]:
    if path.is_file():
        return {"": path.stat().st_size}
    return {str(p.relative_to(path)): p.stat().st_size
            for p in sorted(path.rglob("*")) if p.is_file()}


def verify_integrity(info: dict, remote_path: str, local: Path) -> dict:
    """Same files, same sizes, same MD5s.  Remote and local hashing overlap."""
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        remote_sums_f = pool.submit(remote_md5s, info, remote_path)
        rfiles = remote_files(info, remote_path)
        lfiles = local_files(local)
        local_sums = {rel: local_md5(local / rel if rel else local) for rel in lfiles}
        remote_sums = remote_sums_f.result()
    return {
        "files_remote": len(rfiles), "files_local": len(lfiles),
        "same_names": set(rfiles) == set(lfiles),
        "same_sizes": rfiles == lfiles,
        "same_md5": remote_sums == local_sums,
        "bytes": sum(lfiles.values()),
    }


def proc_io(pid: int) -> tuple[int, int] | None:
    """(rchar, wchar) of one process: what *it* moved, whatever else is running."""
    try:
        with open(f"/proc/{pid}/io") as fh:
            vals = dict(line.split(": ") for line in fh.read().splitlines())
        return int(vals["rchar"]), int(vals["wchar"])
    except (OSError, KeyError, ValueError):
        return None


def group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def rate_window(samples: list[dict], start: float = 3.0, end: float = float("inf")) -> float | None:
    """Average rate between two moments after the first byte, from samples."""
    pts = [(s["t"], s["done"]) for s in samples if s["phase"] == "Downloading"]
    if not pts:
        return None
    t_first = next((t for t, d in pts if d > 0), pts[0][0])
    inside = [(t - t_first, d) for t, d in pts if start <= t - t_first <= end]
    if len(inside) < 2:
        return None
    (t1, d1), (t2, d2) = inside[0], inside[-1]
    return (d2 - d1) / (t2 - t1) if t2 > t1 else None


def done_of(job) -> int:
    from ftptus.progress import file_done_bytes, tree_done_bytes
    target = job.staged_payload
    return tree_done_bytes(target) if job.is_dir else file_done_bytes(target)


def progress_stats(samples: list[dict], base: int) -> dict:
    """Time to first growth past `base`, and the longest gap without growth."""
    dl = [s for s in samples if s["phase"] == "Downloading"]
    if not dl:
        return {"first_progress_after_s": None, "longest_stall_s": None}
    t0, last_t, last_d, gaps = dl[0]["t"], dl[0]["t"], base, []
    first = None
    for s in dl:
        if s["done"] > last_d:
            if first is None:
                first = round(s["t"] - t0, 1)
            gaps.append(s["t"] - last_t)
            last_t, last_d = s["t"], s["done"]
    return {"first_progress_after_s": first,
            "longest_stall_s": round(max(gaps), 1) if gaps else None}


# ------------------------------------------------------------ Qt plumbing
def pump(app, seconds: float) -> None:
    from PySide6.QtCore import QEventLoop
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents(QEventLoop.AllEvents, 50)
        time.sleep(0.01)


def wait_for(app, pred, timeout: float) -> bool:
    from PySide6.QtCore import QEventLoop
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents(QEventLoop.AllEvents, 50)
        if pred():
            return True
        time.sleep(0.02)
    return bool(pred())


def boot(info: dict, staging: Path):
    """Start the real main window against the server (autoconnect included)."""
    from ftptus import notify
    from ftptus.__main__ import make_application
    from ftptus.config import Settings
    from ftptus.paths import ensure_dirs
    from ftptus.ui.main_window import MainWindow

    ensure_dirs()
    app = make_application(sys.argv)     # exactly as the real app starts

    settings = Settings.load()
    if not settings.is_configured:
        settings.host, settings.user, settings.port = info["host"], info["user"], info["port"]
        settings.auth_mode = "key"
    settings.staging_dir = str(staging)
    settings.notifications = True
    settings.save()

    sent: list[tuple[str, str]] = []
    real_notify = notify.notify

    def spy(summary, body="", **kw):
        sent.append((summary, body))
        real_notify(summary, body, **kw)
    notify.notify = spy

    window = MainWindow(settings)
    marks: dict = {}
    window.backend.connected.connect(lambda m: marks.setdefault("connected", (time.monotonic(), m)))
    window.backend.connect_failed.connect(lambda k, m: marks.setdefault("failed", (k, m)))
    window.resize(1360, 860)
    window.show()
    return app, window, settings, marks, sent


def wait_root(app, window, marks, timeout: float = 45) -> float | None:
    ok = wait_for(app, lambda: "failed" in marks or (
        bool(window.backend.root_path)
        and window.browser.current_path() == window.backend.root_path
        and bool(window.browser.visible_entries())),
        timeout)
    if "failed" in marks:
        raise RuntimeError(f"connection failed: {marks['failed']}")
    return time.monotonic() if ok else None


def queue(app, window, remote_path: str, dest: str):
    """Tick an item in the browser, pick the destination, press Download."""
    parent = posixpath.dirname(remote_path.rstrip("/")) or "/"
    name = posixpath.basename(remote_path.rstrip("/"))
    window.browser.open_folder(parent)

    def present() -> bool:
        return window.browser.current_path() == parent and any(
            e.name == name for e in window.browser.visible_entries())
    if not wait_for(app, present, 45):
        raise RuntimeError(f"{name} not found in {parent}")
    window.browser.clear_selection()
    if not window.browser.check_entry(name, True):
        raise RuntimeError(f"could not tick {name}")
    window.download_bar.picker.set_destination(dest)
    before = len(window.manager.jobs)
    window._download_selected()          # what the Download button does
    if len(window.manager.jobs) != before + 1:
        raise RuntimeError("Download did not add a download")
    return window.manager.jobs[-1]


def watch(app, window, job, until, timeout: float, on_sample=None) -> list[dict]:
    samples: list[dict] = []
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        pump(app, 1.0)                   # the manager polls once a second
        proc = window.manager._procs.get(job.id)
        io = proc_io(proc.pid) if proc else None
        s = {
            "t": round(time.monotonic() - start, 2), "phase": str(job.phase),
            "done": job.done_bytes, "total": job.total_bytes, "speed": round(job.speed),
            "conns": job.connections, "move_done": job.move_done,
            "move_total": job.move_total, "pid": proc.pid if proc else None,
            "wchar": io[1] if io else None,
        }
        samples.append(s)
        if on_sample:
            on_sample(s)
        if until(job):
            break
    return samples


def close(app, window) -> None:
    window.confirm_quit = False          # a test quits without the "still running?" question
    window.close()                       # real closeEvent: shutdown + save
    pump(app, 0.5)
    window.deleteLater()
    pump(app, 0.2)


def shot(window, out: Path, name: str) -> str:
    path = out / f"{name}.png"
    window.grab().save(str(path))
    return str(path)


# ------------------------------------------------------------ test 1
def cmd_launch(args) -> dict:
    """Start the real launcher exactly as a user would, and inspect it."""
    env = dict(os.environ)
    env["FTPTUS_HOME"] = str(args.sandbox / "launch")
    for var in ("QT_QPA_PLATFORM", "QT_QPA_PLATFORMTHEME", "QT_WAYLAND_DISABLE_WINDOWDECORATION"):
        env.pop(var, None)            # prove no workaround is needed
    errlog = args.out / "launch-stderr.log"
    with open(errlog, "w") as err:
        proc = subprocess.Popen([str(REPO / "bin" / "ftptus")], env=env,
                                stdout=err, stderr=err, start_new_session=True)
        time.sleep(args.seconds)
        alive = proc.poll() is None
        maps = Path(f"/proc/{proc.pid}/maps").read_text() if alive else ""
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
    stderr = errlog.read_text()
    result = {
        "alive_after_s": args.seconds if alive else None,
        "env_QT_QPA_PLATFORM": os.environ.get("QT_QPA_PLATFORM"),
        "session": os.environ.get("XDG_SESSION_TYPE"),
        "wayland_plugin_loaded": "libqwayland" in maps,
        "wayland_client_loaded": "libQt6WaylandClient" in maps,
        "xcb_plugin_loaded": "libqxcb" in maps,
        "traceback_in_stderr": "Traceback" in stderr,
    }
    result["pass"] = bool(alive and result["wayland_plugin_loaded"]
                          and not result["xcb_plugin_loaded"]
                          and not result["traceback_in_stderr"]
                          and not result["env_QT_QPA_PLATFORM"])
    return result


# ------------------------------------------------------------ baseline
def cmd_baseline(args) -> dict:
    """Manual pget -n 16 with the spec's ~/.lftprc settings, not the app's code.

    Runs to completion and is timed the way the app's job is: from starting
    lftp to noticing it has finished, polling once a second.  Downloads into
    the test sandbox and deletes the copy afterwards.
    """
    from ftptus.progress import file_done_bytes
    info = connection_info()
    size = remote_files(info, args.file)[""]
    scratch = args.sandbox / "baseline" / "dl"
    scratch.mkdir(parents=True, exist_ok=True)
    target = scratch / posixpath.basename(args.file)
    status = Path(str(target) + ".lftp-pget-status")
    target.unlink(missing_ok=True)
    status.unlink(missing_ok=True)
    script = scratch / "baseline.lftp"
    fd = os.open(script, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(
            "set sftp:max-packets-in-flight 64\n"
            'set sftp:connect-program "ssh -a -x -o Compression=no -c aes128-gcm@openssh.com"\n'
            "set net:connection-limit 0\n"
            "set pget:default-n 16\n"
            "set mirror:use-pget-n 16\n"
            "set file:use-fallocate false\n"
            # Empty password: what pressing Enter at lftp's prompt does in a
            # terminal.  Without it an unattended lftp can't sign in at all.
            f'open -u "{info["user"]}," -p {info["port"]} sftp://{info["host"]}\n'
            f'pget -n 16 "{args.file}" -o "{scratch}/"\n'
            "quit\n")
    samples: list[dict] = []
    t_start = time.monotonic()
    proc = subprocess.Popen(["lftp", "-f", str(script)], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        while time.monotonic() - t_start < args.seconds:
            time.sleep(1.0)
            samples.append({"t": round(time.monotonic() - t_start, 2),
                            "phase": "Downloading", "done": file_done_bytes(target)})
            if proc.poll() is not None:
                break
        t_end = time.monotonic()
        code = proc.poll()
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(10)
        target.unlink(missing_ok=True)
        status.unlink(missing_ok=True)
        script.unlink(missing_ok=True)
    complete = code == 0 and samples and samples[-1]["done"] >= size
    wall = t_end - t_start
    return {"file": args.file, "bytes": size, "exit": code, "complete": bool(complete),
            "wall_s": round(wall, 2),
            "throughput": size / wall if complete else None,
            "throughput_human": mib_s(size / wall) if complete else None,
            "rate_after_first_3s": rate_window(samples), "samples": samples}


# ------------------------------------------------------------ tests 2-4
def cmd_gui(args) -> dict:
    from ftptus.jobs import Phase
    info = connection_info()
    out = args.out
    staging = args.sandbox / "gui" / "cache" / "staging"
    app, window, settings, marks, sent = boot(info, staging)
    t_shown = time.monotonic()
    res: dict = {"test1_in_process": {
        "platform": app.platformName(),
        "QT_QPA_PLATFORM": os.environ.get("QT_QPA_PLATFORM"),
        "exposed": None,
    }}

    # ---- test 2: default root listed ----
    t_root = wait_root(app, window, marks)
    res["test1_in_process"]["exposed"] = bool(window.windowHandle() and window.windowHandle().isExposed())
    t_conn = marks["connected"][0] if "connected" in marks else None
    res["test2"] = {
        "auth": marks.get("connected", (None, None))[1],
        "process_start_to_root_s": round(t_root - T0, 2) if t_root else None,
        "window_shown_to_connected_s": round(t_conn - t_shown, 2) if t_conn else None,
        "window_shown_to_root_s": round(t_root - t_shown, 2) if t_root else None,
        "entries": len(window.browser.visible_entries()),
    }
    res["test2"]["pass"] = bool(t_root and (t_root - t_shown) <= 3.5)
    log(f"test 2: root listed {res['test2']['window_shown_to_root_s']}s after the window "
        f"appeared ({res['test2']['entries']} entries, {res['test2']['auth']})")
    res["screens"] = [shot(window, out, "t2-root-listed")]

    # ---- test 3: one large file to ~/Downloads ----
    job = queue(app, window, args.file, str(args.file_dest))
    log(f"test 3: queued {job.name} ({gib(job.total_bytes)}) -> {args.file_dest}")
    stamps: dict[str, float] = {}

    def on_changed(job_id: str) -> None:
        if job_id != job.id:
            return
        if job.phase is Phase.DOWNLOADING:
            stamps.setdefault("start", time.monotonic())   # right after lftp spawns
        if job.phase.is_terminal:
            stamps.setdefault("end", time.monotonic())     # first poll after it exits
    window.manager.job_changed.connect(on_changed)
    took = {"mid": False}

    def on3(s):
        if not took["mid"] and s["total"] and s["done"] >= 0.4 * s["total"]:
            took["mid"] = True
            res["screens"].append(shot(window, out, "t3-downloading"))
            log(f"test 3: {s['done'] / s['total'] * 100:.0f}% at {mib_s(s['speed'])}, "
                f"{s['conns']} connections")
    s3 = watch(app, window, job, lambda j: j.phase.is_terminal, args.timeout, on3)
    wall = stamps["end"] - stamps["start"] if {"start", "end"} <= stamps.keys() else None
    final = Path(args.file_dest) / job.name
    res["test3"] = {
        "phase": str(job.phase), "error": job.error, "bytes": job.total_bytes,
        "wall_s": round(wall, 2) if wall else None,
        "throughput": job.total_bytes / wall if wall and job.phase is Phase.DONE else None,
        "rate_after_first_3s": rate_window(s3),
        "max_connections": max((s["conns"] for s in s3), default=0),
        "staging_used": job.use_staging, "local_path": str(final),
        **progress_stats(s3, 0),
    }
    if job.phase is Phase.DONE:
        log("test 3: verifying MD5 against the server…")
        res["test3"]["integrity"] = verify_integrity(info, args.file, final)
    res["test3"]["samples"] = s3
    t = res["test3"]
    log(f"test 3: {job.phase} in {t['wall_s']}s = {mib_s(t['throughput'] or 0)}, "
        f"max {t['max_connections']} connections")
    res["screens"].append(shot(window, out, "t3-done"))
    res["notifications"] = sent
    close(app, window)
    res["lftp_left_running"] = bool(window.manager._procs)
    return res


# ------------------------------------------------------------ test 5
def _resume_phase(args) -> dict:
    from ftptus.jobs import Phase
    info = connection_info()
    staging = args.sandbox / "resume" / "cache" / "staging"
    app, window, settings, marks, sent = boot(info, staging)
    wait_root(app, window, marks)
    r: dict = {"phase_no": args.phase}
    phases: dict[str, float] = {}
    shots: list[str] = []

    def on_sample(s) -> None:
        phases.setdefault(s["phase"], s["t"])
        if s["phase"] == "Moving" and "moving_shot" not in r:
            r["moving_shot"] = shot(window, args.out, "t4-moving-to-drive")
            log(f"  moving to the destination: {gib(s['move_done'])} / {gib(s['move_total'])}")

    if args.phase == 1:
        job = queue(app, window, args.path, str(args.dest))
        evidence: dict = {}

        def on1(s) -> None:
            on_sample(s)
            if s["phase"] == "Downloading" and s["done"] > 0 and not evidence:
                evidence.update(
                    work_dir=str(job.work_dir),
                    work_dir_under_staging=str(job.work_dir).startswith(str(staging)),
                    staged_payload_exists=job.staged_payload.exists(),
                    final_payload_exists_yet=job.final_payload.exists(),
                )
                shots.append(shot(window, args.out, "t4-downloading-staged"))
        samples = watch(app, window, job,
                        lambda j: j.phase.is_terminal or (
                            j.phase is Phase.DOWNLOADING and j.total_bytes
                            and j.done_bytes >= args.stop1 * j.total_bytes),
                        args.timeout, on1)
        if job.phase.is_terminal:            # failed before reaching the stop point
            r.update(failed=str(job.phase), error=job.error)
            close(app, window)
            return r
        r.update(progress_stats(samples, 0))
        r["use_staging"] = job.use_staging
        r["staging_evidence"] = evidence
        proc = window.manager._procs.get(job.id)
        pgid = os.getpgid(proc.pid) if proc else None
        r["connections_before_cancel"] = job.connections
        r["bytes_at_cancel"] = done_of(job)
        window.manager.cancel(job.id)             # right-click -> Cancel
        r["phase_after_cancel"] = str(job.phase)
        r["lftp_group_gone"] = pgid is not None and not group_alive(pgid)
        r["bytes_after_cancel"] = done_of(job)
        r["total"] = job.total_bytes
        r["screens"] = shots
        close(app, window)
        return r

    job = window.manager.jobs[0]
    r["phase_on_relaunch"] = str(job.phase)
    r["done_shown_on_relaunch"] = job.done_bytes
    pump(app, 3.0)                                # must not start by itself
    r["auto_started"] = bool(window.manager._procs) or job.phase.is_active
    on_disk = done_of(job)
    r["bytes_on_disk_before_resume"] = on_disk
    r["remaining_before_resume"] = job.total_bytes - on_disk
    window.manager.enqueue_again(job.id)          # right-click -> Resume
    stop = (lambda j: j.phase.is_terminal or j.done_bytes >= args.stop2 * j.total_bytes) \
        if args.phase == 2 else (lambda j: j.phase.is_terminal)
    samples = watch(app, window, job, stop, args.timeout, on_sample)
    downloading = [s for s in samples if s["phase"] == "Downloading"]
    r["lowest_done_after_resume"] = min((s["done"] for s in downloading), default=None)
    r["lftp_wrote"] = max((s["wchar"] or 0 for s in downloading), default=0)
    r["total"] = job.total_bytes
    r.update(progress_stats(samples, on_disk))

    if args.phase == 2 and job.phase.is_terminal:
        r.update(failed=str(job.phase), error=job.error)
        close(app, window)
        return r
    if args.phase == 2:
        proc = window.manager._procs.get(job.id)
        pgid = os.getpgid(proc.pid) if proc else None
        r["bytes_at_quit"] = done_of(job)
        close(app, window)                        # quit the app mid-download
        r["lftp_group_gone_after_quit"] = pgid is None or not group_alive(pgid)
        r["bytes_after_quit"] = done_of(job)
        return r

    r["phases_seen_at_s"] = phases
    r["final_phase"] = str(job.phase)
    r["error"] = job.error
    r["staging_dir_cleaned"] = not (staging / job.id).exists()
    r["final_path"] = str(job.final_payload)
    r["notifications"] = sent
    if job.phase is Phase.DONE:
        log("  verifying every file's MD5 against the server…")
        r["integrity"] = verify_integrity(info, args.path, job.final_payload)
    shots.append(shot(window, args.out, "t4-done"))
    r["screens"] = shots
    close(app, window)
    return r


def cmd_resume(args) -> dict:
    results = {}
    for phase in (1, 2, 3):
        log(f"test 5: phase {phase} (separate process)")
        cmd = [sys.executable, __file__, "resume-phase", "--phase", str(phase),
               "--path", args.path, "--dest", str(args.dest), "--sandbox", str(args.sandbox),
               "--out", str(args.out), "--stop1", str(args.stop1), "--stop2", str(args.stop2),
               "--timeout", str(args.timeout)]
        if args.remote:
            cmd += ["--remote", args.remote]
        done = subprocess.run(cmd, capture_output=True, text=True)
        tail = [ln for ln in done.stdout.splitlines() if ln.startswith("{")]
        if done.returncode != 0 or not tail:
            results[f"phase{phase}"] = {"crashed": done.returncode, "stderr": done.stderr[-2000:]}
            break
        results[f"phase{phase}"] = json.loads(tail[-1])
        if results[f"phase{phase}"].get("failed"):
            log(f"test 5: phase {phase} ended early: {results[f'phase{phase}'].get('error')}")
            break
        log(f"test 5: phase {phase}: " + json.dumps(
            {k: v for k, v in results[f"phase{phase}"].items() if k != "integrity"}))
    return results


# ------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--out", type=Path, required=True)
    common.add_argument("--remote", default=None,
                        help="rclone SFTP remote to connect with (default: the first one)")
    common.add_argument("--sandbox", type=Path,
                        default=Path.home() / ".cache" / "ftptus-acceptance")
    common.add_argument("--timeout", type=float, default=1800)
    common.add_argument("--tag", default="", help="suffix for the results file name")

    p = sub.add_parser("launch", parents=[common])
    p.add_argument("--seconds", type=float, default=8)
    p = sub.add_parser("baseline", parents=[common])
    p.add_argument("--file", required=True)
    p.add_argument("--seconds", type=float, default=300)
    p = sub.add_parser("gui", parents=[common])
    p.add_argument("--file", required=True)
    p.add_argument("--file-dest", type=Path, required=True)
    for name in ("resume", "resume-phase"):
        p = sub.add_parser(name, parents=[common])
        p.add_argument("--path", required=True, help="remote file or folder")
        p.add_argument("--dest", type=Path, required=True)
        p.add_argument("--stop1", type=float, default=0.15)
        p.add_argument("--stop2", type=float, default=0.45)
        if name == "resume-phase":
            p.add_argument("--phase", type=int, required=True)
    args = ap.parse_args()
    global REMOTE
    REMOTE = args.remote

    args.out.mkdir(parents=True, exist_ok=True)
    # Sandbox only the app's own files, before anything imports paths.py.
    sandbox_for = {"gui": "gui", "resume": "resume", "resume-phase": "resume",
                   "baseline": "baseline", "launch": "launch"}[args.cmd]
    os.environ["FTPTUS_HOME"] = str(args.sandbox / sandbox_for)

    handler = {"launch": cmd_launch, "baseline": cmd_baseline, "gui": cmd_gui,
               "resume": cmd_resume, "resume-phase": _resume_phase}[args.cmd]
    result = handler(args)
    if args.cmd == "resume-phase":
        print(json.dumps(result, default=str))
        return 0
    path = args.out / f"{args.cmd}{'-' + args.tag if args.tag else ''}.json"
    path.write_text(json.dumps(result, indent=2, default=str))
    log(f"results: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
