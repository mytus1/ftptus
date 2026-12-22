"""Live: uploads with the real lftp against servers on 127.0.0.1.

Plain FTP, explicit FTPS and implicit FTPS against pyftpdlib (a self-signed
certificate generated here and pinned the way the app pins one), and SFTP
against OpenSSH's sshd run as this user on 127.0.0.1 with its own host key,
client key and configuration in a temporary folder.  Checked:

  - a 48 MiB file and a folder tree with awkward names (quotes, $, a
    backslash, spaces, a leading dash, wildcards, Unicode, an empty folder)
    arrive with identical MD5s; links in the folder are not followed or sent;
  - "new" never replaces a file or folder that appeared meanwhile (exit 7,
    contents untouched); "replace" replaces a file, and uploads into an
    existing folder replacing same-named files (even a newer one, even one
    with the same size and time) and leaving the rest alone;
  - stopping lftp mid-way (Pause) leaves a correct beginning on the server,
    and continuing completes it with identical MD5s, for a file and a folder;
  - progress.UploadMeter rises monotonically to about the total and stays
    close to what the server has actually received;
  - the password never appears on any command line or in any environment;
  - lftp's real words for failures get the right plain words;
  - JobManager itself: add_upload, pause, a restart of the app, resume,
    cancel and a taken name, end to end.

lftp runs as JobManager runs it (lftp.launch_argv(), the script on stdin, its
own session) with HOME pointed at an empty folder, so no ~/.lftprc is read.
The SFTP tests give ssh its own configuration (-F /dev/null), known_hosts and
key, so nothing in ~/.ssh is read (checked with strace when this was written:
ssh opens nothing in the home folder; sshd only changes into it, as every
sshd session does).  Nothing leaves the machine.

Skipped (cleanly) without lftp; the FTP kinds without pyftpdlib or pyOpenSSL
(python-pyftpdlib, python-pyopenssl); SFTP without sshd and ssh-keygen
(openssh), or if this account can't sign in to its own sshd.
"""
from __future__ import annotations

import getpass
import hashlib
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from ftptus import jobs, lftp, messages, progress
from ftptus.config import Settings
from ftptus.validation import is_valid_user

from .test_lftp_ftp_live import OpenSSL, PASSWORD, USER, _make_cert, _md5, _need_ftp, _need_tls, _Server

MiB = 1024 * 1024
LFTP_TIMEOUT = 90
WRITE = "elradfmwMT"                    # pyftpdlib: the account may write
SSHD = "/usr/bin/sshd" if os.access("/usr/bin/sshd", os.X_OK) else shutil.which("sshd")
SSH_KEYGEN = shutil.which("ssh-keygen")

# Names that have to arrive exactly as they are.
AWKWARD = (
    "it's \"quoted\" $HOME `id` \\ back.txt",
    "-rf --leading dash.bin",
    "ünïcödé 日本語 ✓.txt",
    "[2024] *?.txt",
    ".hidden",
    "sub folder/nested [x]/deep.bin",
    "sub folder/plain.txt",
)


# ---- the files sent ------------------------------------------------------------------
_SOURCE: Path | None = None


def setUpModule() -> None:
    global _SOURCE
    _SOURCE = Path(tempfile.mkdtemp(prefix="ftptus-upload-src-"))
    (_SOURCE / "big file.bin").write_bytes(os.urandom(48 * MiB))
    (_SOURCE / "slow file.bin").write_bytes(os.urandom(12 * MiB))
    (_SOURCE / "-dash first.bin").write_bytes(os.urandom(70_000))
    outside = _SOURCE / "outside"
    (outside / "dir").mkdir(parents=True)
    (outside / "secret.txt").write_text("not for the server\n", encoding="utf-8")
    (outside / "dir" / "inner.txt").write_text("not for the server either\n", encoding="utf-8")

    tree = _SOURCE / "My Show [2024]"
    for i, rel in enumerate(AWKWARD):
        path = tree / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(os.urandom(1000 + 37_123 * i))
    (tree / "empty folder").mkdir()
    (tree / "link to secret").symlink_to(outside / "secret.txt")
    (tree / "sub folder" / "link to dir").symlink_to(outside / "dir", target_is_directory=True)

    slow = _SOURCE / "Slow Folder"
    (slow / "inner").mkdir(parents=True)
    (slow / "a big one.bin").write_bytes(os.urandom(10 * MiB))
    for i in range(6):
        (slow / "inner" / f"small {i}.bin").write_bytes(os.urandom(150_000))


def tearDownModule() -> None:
    if _SOURCE is not None:
        shutil.rmtree(_SOURCE, ignore_errors=True)


def tree_of(root: Path) -> dict[str, str | None]:
    """relative path -> MD5 (None for a folder), links left out."""
    out: dict[str, str | None] = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            continue
        rel = str(path.relative_to(root))
        out[rel] = None if path.is_dir() else _md5(path)
    return out


def lftp_env(home: Path) -> dict[str, str]:
    """The environment lftp runs in here: none of the person's own lftp
    settings, no proxy, no ssh agent."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("LFTP_HOME", "SSH_AUTH_SOCK") and not k.lower().endswith("_proxy")}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
               XDG_DATA_HOME=str(home / ".local/share"),
               XDG_STATE_HOME=str(home / ".local/state"), XDG_CACHE_HOME=str(home / ".cache"))
    return env


def upload_env(home: Path, protocol: str) -> dict[str, str]:
    """lftp_env, plus what JobManager adds for an upload (lftp.launch_env: a
    UTF-8 character set, and on macOS TLS 1.2 for FTPS through OPENSSL_CONF)."""
    env = lftp_env(home)
    return lftp.launch_env(protocol, upload=True, environ=env) or env


def descendants(pid: int) -> list[int]:
    if sys.platform == "darwin":
        return _mac_descendants(pid)
    out, stack = [], [pid]
    while stack:
        current = stack.pop()
        try:
            for tid in os.listdir(f"/proc/{current}/task"):
                with open(f"/proc/{current}/task/{tid}/children", "rb") as fh:
                    for child in fh.read().split():
                        out.append(int(child))
                        stack.append(int(child))
        except OSError:
            continue
    return out


def _mac_descendants(pid: int) -> list[int]:
    try:
        import psutil
        return [p.pid for p in psutil.Process(pid).children(recursive=True)]
    except Exception:                    # psutil missing, or the process has gone
        return []


def process_texts(pid: int) -> list[tuple[str, bytes]]:
    """A process's command line and environment, as raw bytes: /proc on
    Linux, psutil on macOS (your own processes only)."""
    out = []
    if sys.platform == "darwin":
        import psutil
        try:
            proc = psutil.Process(pid)
            out.append(("cmdline", "\0".join(proc.cmdline()).encode("utf-8", "surrogateescape")))
            out.append(("environ", "\0".join(f"{k}={v}" for k, v in proc.environ().items())
                        .encode("utf-8", "surrogateescape")))
        except psutil.Error:
            pass
        return out
    for what in ("cmdline", "environ"):
        try:
            with open(f"/proc/{pid}/{what}", "rb") as fh:
                out.append((what, fh.read()))
        except OSError:
            continue
    return out


def is_running(pid: int) -> bool:
    """Whether `pid` still exists (a zombie counts as gone)."""
    if sys.platform != "darwin":
        return Path(f"/proc/{pid}").exists()
    import psutil
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


# Measured everywhere now: rchar on Linux, the folder's open files on macOS
# (ftptus/macos/fdinfo.FolderReads, docs/macos-port.md item 25).
FOLDER_PROGRESS = True


class _Run:
    def __init__(self) -> None:
        self.code: int | None = None
        self.out = ""
        self.samples: list[tuple[int, int]] = []   # (meter, bytes on the server)
        self.read: list[int] = []                   # how far lftp had read the file
        self.secret_seen: list[str] = []            # where the password showed up
        self.killed = False


# ---- what every protocol must do ------------------------------------------------------
class _UploadCases:
    """Shared by every protocol (a mixin, so it isn't run on its own).  A
    concrete class provides protocol, password, user, cert_der, port and
    new_target() / remote() / throttle()."""

    protocol = "ftp"
    tls: str | None = None
    password: str | None = PASSWORD
    user = USER
    cert_der: bytes | None = None

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.tmp = Path(tempfile.mkdtemp(prefix="ftptus-upload-live-"))
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        cls.home = cls.tmp / "home"
        cls.home.mkdir()

    # -- helpers ----------------------------------------------------------------
    def script(self, *, local: Path, remote: str, is_dir: bool, mode: str,
               overwrite: bool = False, parallel: int = 2, password: str | None = None,
               slow: bool = False) -> str:
        text = lftp.build_upload_script(
            host="127.0.0.1", user=self.user, port=self.port,
            password=self.password if password is None else password,
            local_path=str(local), remote_path=remote, is_dir=is_dir, parallel=parallel,
            mode=mode, overwrite=overwrite, protocol=self.protocol, cert_der=self.cert_der)
        if slow:
            text = self.throttle(text)
        return text

    RATE = 3 * MiB                     # "slow": lftp's own upload limit, bytes a second

    def throttle(self, script: str) -> str:
        """lftp's own upload limit (steady, unlike pyftpdlib's throttle,
        which takes megabytes at once and then pauses)."""
        lines = script.splitlines()
        at = next(i for i, ln in enumerate(lines) if ln.startswith("open "))
        lines.insert(at, f"set net:limit-rate 0:{self.RATE}")
        return "\n".join(lines) + "\n"

    def run_lftp(self, script: str, *, meter_for: tuple[Path, bool] | None = None,
                 server_file: Path | None = None, stop_when=None) -> _Run:
        """Run lftp the way JobManager does and watch it: the password on any
        command line or in any environment of lftp and its children, and,
        with `meter_for` (source, is_dir), an UploadMeter sampled with how
        many bytes `server_file` (or folder) has.  `stop_when(run)` True
        stops lftp the way Pause does (SIGTERM to its process group)."""
        run = _Run()
        fd, log_name = tempfile.mkstemp(prefix="lftp-", suffix=".log", dir=self.tmp)
        secret = (self.password or "").encode()
        with os.fdopen(fd, "wb") as out:
            proc = subprocess.Popen(lftp.launch_argv(), stdin=subprocess.PIPE, stdout=out,
                                    stderr=out, env=upload_env(self.home, self.protocol),
                                    start_new_session=True)
            proc.stdin.write(script.encode("utf-8", "surrogateescape"))
            proc.stdin.close()
            meter = ident = None
            if meter_for is not None:
                meter = progress.UploadMeter(meter_for[0], meter_for[1], pid=proc.pid)
                if not meter_for[1]:
                    st = os.stat(meter_for[0])
                    ident = (st.st_dev, st.st_ino)
            deadline = time.monotonic() + LFTP_TIMEOUT
            while proc.poll() is None:
                for pid in [proc.pid, *descendants(proc.pid)]:
                    for what, data in process_texts(pid):
                        if secret and secret in data:
                            run.secret_seen.append(f"{pid}/{what}")
                if meter is not None:
                    on_server = 0
                    if server_file is not None and server_file.exists():
                        on_server = (server_file.stat().st_size if server_file.is_file()
                                     else sum(p.stat().st_size for p in server_file.rglob("*")
                                              if p.is_file()))
                    run.samples.append((meter.sample(proc.pid), on_server))
                    if ident is not None:
                        run.read.append(progress.source_offset(proc.pid, *ident) or 0)
                if stop_when is not None and stop_when(run):
                    os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(10)
                    run.killed = True
                    break
                if time.monotonic() > deadline:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                    self.fail(f"lftp took longer than {LFTP_TIMEOUT}s:\n"
                              + Path(log_name).read_text(errors="replace"))
                time.sleep(0.1)
        run.code = proc.returncode
        run.out = Path(log_name).read_text(errors="replace")
        return run

    def assert_ok(self, run: _Run) -> None:
        self.assertEqual(run.code, 0, run.out)
        self.assertEqual(run.secret_seen, [])

    # -- a file ----------------------------------------------------------------
    def test_a_big_file_arrives_intact_and_the_password_stays_off_command_lines(self):
        root = self.new_target()
        run = self.run_lftp(self.script(local=_SOURCE / "big file.bin",
                                        remote=self.remote(root, "big file.bin"),
                                        is_dir=False, mode="new"))
        self.assert_ok(run)
        self.assertEqual(_md5(root / "big file.bin"), _md5(_SOURCE / "big file.bin"))
        self.assertIn(lftp.UPLOAD_STARTED_MARK, run.out.splitlines())

    def test_a_name_with_a_leading_dash_is_a_name_not_an_option(self):
        root = self.new_target()
        run = self.run_lftp(self.script(local=_SOURCE / "-dash first.bin",
                                        remote=self.remote(root, "-dash first.bin"),
                                        is_dir=False, mode="new"))
        self.assert_ok(run)
        self.assertEqual(_md5(root / "-dash first.bin"), _md5(_SOURCE / "-dash first.bin"))

    def test_new_never_replaces_a_file_that_appeared_meanwhile(self):
        root = self.new_target()
        (root / "taken.bin").write_bytes(b"somebody else's file")
        run = self.run_lftp(self.script(local=_SOURCE / "-dash first.bin",
                                        remote=self.remote(root, "taken.bin"),
                                        is_dir=False, mode="new"))
        self.assertEqual(run.code, lftp.UPLOAD_TAKEN_EXIT, run.out)
        self.assertEqual((root / "taken.bin").read_bytes(), b"somebody else's file")
        self.assertNotIn(lftp.UPLOAD_STARTED_MARK, run.out.splitlines())

    def test_new_never_replaces_a_folder_that_appeared_meanwhile(self):
        root = self.new_target()
        (root / "Taken").mkdir()
        (root / "Taken" / "theirs.txt").write_bytes(b"theirs")
        run = self.run_lftp(self.script(local=_SOURCE / "My Show [2024]",
                                        remote=self.remote(root, "Taken"),
                                        is_dir=True, mode="new"))
        self.assertEqual(run.code, lftp.UPLOAD_TAKEN_EXIT, run.out)
        self.assertEqual(sorted(p.name for p in (root / "Taken").iterdir()), ["theirs.txt"])

    def test_replace_replaces_a_newer_bigger_file(self):
        root = self.new_target()
        (root / "r.bin").write_bytes(os.urandom(200_000))          # newer than ours, bigger
        run = self.run_lftp(self.script(local=_SOURCE / "-dash first.bin",
                                        remote=self.remote(root, "r.bin"),
                                        is_dir=False, mode="replace", overwrite=True))
        self.assert_ok(run)
        self.assertEqual(_md5(root / "r.bin"), _md5(_SOURCE / "-dash first.bin"))
        self.assertIn(lftp.UPLOAD_STARTED_MARK, run.out.splitlines())

    def test_pause_then_continue_completes_a_file_intact(self):
        root = self.new_target(slow=True)
        source, target = _SOURCE / "slow file.bin", root / "slow file.bin"
        args = dict(local=source, remote=self.remote(root, "slow file.bin"), is_dir=False)
        first = self.run_lftp(self.script(mode="new", slow=True, **args),
                              meter_for=(source, False), server_file=target,
                              stop_when=lambda r: r.samples and r.samples[-1][0] > 3 * MiB)
        self.assertTrue(first.killed, first.out)
        self.assertIn(lftp.UPLOAD_STARTED_MARK, first.out.splitlines())
        time.sleep(0.5)                 # what was already on its way lands
        partial = target.read_bytes()
        self.assertLess(len(partial), source.stat().st_size)
        self.assertEqual(partial, source.read_bytes()[:len(partial)])   # a true beginning
        second = self.run_lftp(self.script(mode="continue", **args))
        self.assert_ok(second)
        self.assertEqual(_md5(target), _md5(source))

    def test_continuing_a_file_the_server_already_has_in_full(self):
        # lftp 4.9.3's `put -c` refuses with "file size increased during
        # transfer" when there's nothing left to send (JobManager then sends
        # it again from the start, "restart").
        root = self.new_target()
        args = dict(local=_SOURCE / "-dash first.bin", remote=self.remote(root, "x.bin"),
                    is_dir=False)
        self.assert_ok(self.run_lftp(self.script(mode="new", **args)))
        again = self.run_lftp(self.script(mode="continue", **args))
        if again.code != 0:
            self.assertIn(jobs._LFTP_GREW, again.out)
        restart = self.run_lftp(self.script(mode="restart", **args))
        self.assert_ok(restart)
        self.assertEqual(_md5(root / "x.bin"), _md5(_SOURCE / "-dash first.bin"))

    MODES = ((False, "new"), (False, "replace"), (False, "restart"), (True, "new"),
             (True, "replace"), (True, "restart"))

    def assert_unmarked(self, run: _Run, mode: str) -> None:
        """No mark, or (a restart: it was the job's before) the one that says
        never to continue what is there."""
        self.assertNotEqual(run.code, 0, run.out)
        self.assertIn(lftp.started_mark(run.out.encode().splitlines()),
                      (None, "0") if mode == "restart" else (None,), run.out)

    def test_a_server_that_never_answered_leaves_the_target_unowned(self):
        # "find failed" isn't "the name is free": the mark, which lets the
        # next attempt continue the file there, only comes with an answer.
        self.new_target()
        with socket.socket() as sock:                   # bound, but never listening
            sock.bind(("127.0.0.1", 0))
            for is_dir, mode in self.MODES:
                with self.subTest(is_dir=is_dir, mode=mode):
                    script = self.script(local=_SOURCE / ("Slow Folder" if is_dir else
                                                          "-dash first.bin"),
                                         remote="/x/y", is_dir=is_dir, mode=mode)
                    script = script.replace(f"-p {self.port} ", f"-p {sock.getsockname()[1]} ")
                    script = re.sub(r"(?m)^set net:max-retries .*$", "set net:max-retries 1",
                                    script)
                    self.assert_unmarked(self.run_lftp(script), mode)

    def test_a_folder_that_cant_be_read_leaves_the_target_unowned(self):
        for is_dir, mode in self.MODES:
            if is_dir and mode == "restart":
                continue                    # makes its folders again
            with self.subTest(is_dir=is_dir, mode=mode):
                root = self.new_target()
                run = self.run_lftp(self.script(
                    local=_SOURCE / ("Slow Folder" if is_dir else "-dash first.bin"),
                    remote=self.remote(root, "gone/x"), is_dir=is_dir, mode=mode))
                self.assert_unmarked(run, mode)

    def test_a_file_download_says_what_the_file_was(self):
        # Compared at the next attempt: an unchanged file is listed the same.
        root = self.new_target()
        there = root / "f [1].bin"
        there.write_bytes(b"x" * 5000)
        os.utime(there, (1_700_000_000, 1_700_000_000))
        seen = []
        for attempt in range(3):
            if attempt == 2:
                os.utime(there, (1_700_003_600, 1_700_003_600))
            contents = self.tmp / f"{root.name}.contents"
            run = self.run_lftp(lftp.build_script(
                host="127.0.0.1", user=self.user, port=self.port, password=self.password,
                remote_path=self.remote(root, there.name), is_dir=False,
                local_dir=str(self.tmp), local_name=f"{root.name}-{attempt}", segments=2,
                parallel=1, protocol=self.protocol, cert_der=self.cert_der,
                contents_path=str(contents)))
            self.assert_ok(run)
            self.assertEqual((self.tmp / f"{root.name}-{attempt}").read_bytes(), b"x" * 5000)
            seen.append(lftp.parse_states(contents.read_text().splitlines(),
                                          self.remote(root, there.name)))
        self.assertEqual(seen[0][""][0], 5000)
        self.assertTrue(seen[0][""][1])
        self.assertEqual(seen[0], seen[1])
        self.assertNotEqual(seen[0], seen[2])

    def test_names_with_wildcards_are_only_themselves(self):
        root = self.new_target()
        folder, name = root / "[a]* b", "f [1]*?.bin"
        folder.mkdir()
        (folder / "f 1xx.bin").write_bytes(b"theirs")            # what the name would match
        args = dict(local=_SOURCE / "-dash first.bin", is_dir=False,
                    remote=self.remote(root, f"[a]* b/{name}"))
        for mode in ("new", "replace", "restart"):
            with self.subTest(mode=mode):
                run = self.run_lftp(self.script(mode=mode, **args))
                self.assert_ok(run)
                self.assertEqual(lftp.started_mark(run.out.encode().splitlines()), "")
                self.assertEqual(_md5(folder / name), _md5(_SOURCE / "-dash first.bin"))
        taken = self.run_lftp(self.script(mode="new", **args))
        self.assertEqual(taken.code, lftp.UPLOAD_TAKEN_EXIT, taken.out)
        self.assertEqual((folder / "f 1xx.bin").read_bytes(), b"theirs")

    def test_restarting_a_folder_replaces_what_changed_whole(self):
        root = self.new_target()
        source, there = _SOURCE / "My Show [2024]", root / "Show"
        (there / "sub folder").mkdir(parents=True)
        (there / "sub folder" / "plain.txt").write_bytes(b"an older one's beginning")
        run = self.run_lftp(self.script(local=source, remote=self.remote(root, "Show"),
                                        is_dir=True, mode="restart"))
        self.assert_ok(run)
        self.assertEqual(tree_of(there), tree_of(source))

    def test_progress_rises_steadily_to_the_total(self):
        root = self.new_target(slow=True)
        source, target = _SOURCE / "slow file.bin", root / "slow file.bin"
        run = self.run_lftp(self.script(local=source, remote=self.remote(root, "slow file.bin"),
                                        is_dir=False, mode="new", slow=True),
                            meter_for=(source, False), server_file=target)
        self.assert_ok(run)
        done = [d for d, _ in run.samples]
        total = source.stat().st_size
        self.assertGreater(len(done), 5)
        self.assertEqual(done, sorted(done))                       # never goes back
        self.assertLessEqual(max(done), total)
        self.assertGreaterEqual(max(done), total * 0.75)           # gets near the end
        # Never far ahead of what the server has received: what is still
        # queued on the connection is not counted as sent.
        for meter, on_server in run.samples:
            self.assertLessEqual(meter, on_server + 4 * MiB, run.samples)

    # -- a folder ----------------------------------------------------------------
    def test_a_folder_with_awkward_names_arrives_intact_and_links_stay_behind(self):
        root = self.new_target()
        source = _SOURCE / "My Show [2024]"
        run = self.run_lftp(self.script(local=source, remote=self.remote(root, "My Show [2024]"),
                                        is_dir=True, mode="new"))
        self.assert_ok(run)
        self.assertEqual(tree_of(root / "My Show [2024]"), tree_of(source))
        for path in root.rglob("*"):
            self.assertFalse(path.is_symlink(), path)
            self.assertNotIn(path.name, ("secret.txt", "inner.txt", "link to secret", "link to dir"))
        self.assertTrue((root / "My Show [2024]" / "empty folder").is_dir())

    def test_replace_uploads_into_an_existing_folder(self):
        root = self.new_target()
        source = _SOURCE / "My Show [2024]"
        there = root / "Show"
        (there / "sub folder").mkdir(parents=True)
        # Same name, same size and same time as ours, other bytes.
        same = there / "sub folder" / "plain.txt"
        mine = source / "sub folder" / "plain.txt"
        same.write_bytes(bytes(b ^ 0xFF for b in mine.read_bytes()))
        st = mine.stat()
        os.utime(same, ns=(st.st_atime_ns, st.st_mtime_ns))
        # Same name, newer than ours.
        (there / ".hidden").write_bytes(b"newer and different")
        # Only on the server.
        (there / "keep me.txt").write_bytes(b"left alone")
        run = self.run_lftp(self.script(local=source, remote=self.remote(root, "Show"),
                                        is_dir=True, mode="replace", overwrite=True))
        self.assert_ok(run)
        got = tree_of(there)
        self.assertEqual(got.pop("keep me.txt"), hashlib.md5(b"left alone").hexdigest())
        self.assertEqual(got, tree_of(source))

    def test_pause_then_continue_completes_a_folder_intact(self):
        root = self.new_target(slow=True)
        source, target = _SOURCE / "Slow Folder", root / "Slow Folder"
        args = dict(local=source, remote=self.remote(root, "Slow Folder"), is_dir=True)
        at = 0 if FOLDER_PROGRESS else 1     # the meter, or (macOS) what the server has
        first = self.run_lftp(self.script(mode="new", slow=True, **args),
                              meter_for=(source, True), server_file=target,
                              stop_when=lambda r: r.samples and r.samples[-1][at] > 3 * MiB)
        self.assertTrue(first.killed, first.out)
        self.assertIn(lftp.UPLOAD_STARTED_MARK, first.out.splitlines())
        time.sleep(0.5)
        partial = target / "a big one.bin"
        if partial.exists():
            data = partial.read_bytes()
            self.assertEqual(data, (source / "a big one.bin").read_bytes()[:len(data)])
        second = self.run_lftp(self.script(mode="continue", **args))
        self.assert_ok(second)
        self.assertEqual(tree_of(target), tree_of(source))

    @unittest.skipUnless(FOLDER_PROGRESS, "a folder's upload progress isn't measured on macOS")
    def test_folder_progress_rises_steadily_to_about_the_total(self):
        root = self.new_target(slow=True)
        source, target = _SOURCE / "Slow Folder", root / "Slow Folder"
        run = self.run_lftp(self.script(local=source, remote=self.remote(root, "Slow Folder"),
                                        is_dir=True, mode="new", slow=True),
                            meter_for=(source, True), server_file=target)
        self.assert_ok(run)
        done = [d for d, _ in run.samples]
        total = jobs.measure_upload(str(source), True).total
        self.assertEqual(done, sorted(done))
        self.assertGreaterEqual(max(done), total * 0.6)
        # rchar also counts the server's replies: a little over, never much.
        self.assertLessEqual(max(done), total + 256 * 1024)
        for meter, on_server in run.samples:
            self.assertLessEqual(meter, on_server + 4 * MiB, run.samples)


# ---- FTP, explicit FTPS, implicit FTPS -----------------------------------------------
class _FtpKinds(_UploadCases):
    """pyftpdlib offers TLS 1.2 at most here.  With TLS 1.3 its server sends
    session tickets on each data connection after the handshake; lftp 4.9.3
    can close an upload's data connection with one of them unread (or still
    on its way), and the TCP reset that follows makes the server's kernel
    discard the end of the upload the server hadn't read yet.  pyftpdlib
    still answers "226 Transfer complete" (measured: most 150 KB uploads cut
    at a 16 KiB record boundary; none with TLS 1.2; none with Python's
    ftplib, which waits for the server's close_notify).  The transfer tests
    measure lftp and the app, not that; TlsThirteenLiveTest below checks
    that the app catches it (lftp.uploaded_size, the folder's second pass)."""

    SERVER_RATE = 3 * MiB              # bytes a second the server reads, when bursty

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.cert = None
        if cls.tls and OpenSSL is not None:
            cls.cert, cls.cert_der = _make_cert(cls.tmp, "server")

    def setUp(self) -> None:
        if self.tls:
            _need_tls(self)
        else:
            _need_ftp(self)
        self._server = None

    def new_target(self, *, slow: bool = False, bursty: bool = False, perm: str = WRITE,
                   tls_max: str | None = "1.2") -> Path:
        root = Path(tempfile.mkdtemp(prefix="srv-", dir=self.tmp))
        self._server = _Server(root, self.tmp, tls=self.tls, certfile=self.cert,
                               upload_rate=self.SERVER_RATE if bursty else 0, perm=perm,
                               tls_max=tls_max)
        self.addCleanup(self._server.stop)
        self.port = self._server.port
        return root

    def remote(self, root: Path, rel: str) -> str:
        return "/" + rel


class FtpUploadLiveTest(_FtpKinds, unittest.TestCase):
    protocol = "ftp"

    def failure(self, *, local: Path, remote: str, perm: str = WRITE) -> tuple[_Run, str]:
        root = self.new_target(perm=perm)
        run = self.run_lftp(self.script(local=local, remote=remote, is_dir=False, mode="new"))
        self.assertNotEqual(run.code, 0)
        return run, root

    def headline(self, run: _Run) -> str:
        # As JobManager words it: the last three lines lftp wrote, without
        # the script's own checks.
        tail = " | ".join([ln.strip() for ln in run.out.splitlines()
                           if ln.strip() and not ln.startswith(("find: ", "rm: "))
                           and ln.strip() != lftp.UPLOAD_STARTED_MARK][-3:])
        return messages.friendly_upload_error(f"lftp exited with status {run.code}. {tail}")[0]

    @unittest.skipIf(sys.platform == "darwin",
                     "macOS's loopback acknowledges at once: what waits sits in the "
                     "server's receive buffer, not lftp's send queue")
    def test_what_waits_in_the_kernel_is_not_counted_as_sent(self):
        # The server reads slowly: lftp's socket fills (megabytes on
        # loopback) long before the server has the data.
        root = self.new_target(bursty=True)
        source, target = _SOURCE / "slow file.bin", root / "slow file.bin"
        run = self.run_lftp(self.script(local=source, remote="/slow file.bin", is_dir=False,
                                        mode="new"),
                            meter_for=(source, False), server_file=target)
        self.assert_ok(run)
        ahead = [r - s for r, (_m, s) in zip(run.read, run.samples)]
        self.assertGreater(max(ahead), 2 * MiB, "lftp never read far ahead; nothing was tested")
        for meter, on_server in run.samples:
            self.assertLessEqual(meter, on_server + 1 * MiB, run.samples)

    def test_a_folder_the_account_may_not_list_leaves_the_target_unowned(self):
        for mode in ("new", "replace"):
            with self.subTest(mode=mode):
                root = self.new_target(perm=WRITE.replace("l", ""))
                (root / "x.bin").write_bytes(b"theirs")
                run = self.run_lftp(self.script(local=_SOURCE / "-dash first.bin", is_dir=False,
                                                remote=self.remote(root, "x.bin"), mode=mode))
                self.assert_unmarked(run, mode)
                self.assertEqual((root / "x.bin").read_bytes(), b"theirs")

    def test_a_server_that_wont_let_you_write_says_so(self):
        run, _root = self.failure(local=_SOURCE / "-dash first.bin", remote="/x.bin", perm="elr")
        self.assertEqual(self.headline(run), "The server didn't let you save here")

    def test_a_server_folder_that_has_gone_says_so(self):
        run, _root = self.failure(local=_SOURCE / "-dash first.bin", remote="/gone/x.bin")
        self.assertEqual(self.headline(run), "The server folder isn't there any more")

    def test_a_file_gone_from_this_computer_says_so(self):
        run, _root = self.failure(local=_SOURCE / "not here.bin", remote="/x.bin")
        self.assertEqual(self.headline(run), "It's no longer on this computer")

    def test_a_wrong_password_says_so(self):
        root = self.new_target()
        run = self.run_lftp(self.script(local=_SOURCE / "-dash first.bin", remote="/x.bin",
                                        is_dir=False, mode="new", password="wrong"))
        self.assertNotEqual(run.code, 0)
        self.assertFalse((root / "x.bin").exists())
        self.assertEqual(self.headline(run), "The server didn't accept the login")


class ExplicitFtpsUploadLiveTest(_FtpKinds, unittest.TestCase):
    protocol = "ftps"
    tls = "explicit"


class ImplicitFtpsUploadLiveTest(_FtpKinds, unittest.TestCase):
    protocol = "ftps-implicit"
    tls = "implicit"


# ---- SFTP ----------------------------------------------------------------------------
class SftpUploadLiveTest(_UploadCases, unittest.TestCase):
    """sshd as this user on 127.0.0.1: its own host key, an authorized key
    and settings in a temporary folder, sign-in with that key only."""

    protocol = "sftp"
    password = None                        # key sign-in, as most SFTP use
    _skip = ""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.user = getpass.getuser()
        if lftp.LFTP is None:
            cls._skip = "lftp is not installed"
        elif not (SSHD and SSH_KEYGEN and shutil.which("ssh")):
            cls._skip = "sshd, ssh or ssh-keygen is not installed (openssh)"
        elif not is_valid_user(cls.user):
            cls._skip = "this account's name can't be used for the test"
        else:
            try:
                cls._skip = cls._start_sshd()
            except (OSError, subprocess.SubprocessError) as exc:
                cls._skip = f"couldn't start a test sshd: {exc}"

    @classmethod
    def _start_sshd(cls) -> str:
        keys = cls.tmp / "ssh"
        keys.mkdir(mode=0o700)
        for name in ("host", "client"):
            subprocess.run([SSH_KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", name,
                            "-f", str(keys / name)], check=True, env=lftp_env(cls.home))
        (keys / "authorized_keys").write_bytes((keys / "client.pub").read_bytes())
        os.chmod(keys / "authorized_keys", 0o600)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            cls.port = sock.getsockname()[1]
        config = keys / "sshd_config"
        config.write_text("\n".join([
            "ListenAddress 127.0.0.1", f"Port {cls.port}", f"HostKey {keys / 'host'}",
            "PidFile none", f"AuthorizedKeysFile {keys / 'authorized_keys'}",
            "AuthorizedPrincipalsFile none", "StrictModes no", "UsePAM no",
            "PasswordAuthentication no", "KbdInteractiveAuthentication no",
            "PubkeyAuthentication yes", "PermitUserRC no", "PermitUserEnvironment no",
            "PermitTTY no", "AllowTcpForwarding no", "X11Forwarding no",
            "AllowAgentForwarding no", "Subsystem sftp internal-sftp",
            "ForceCommand internal-sftp", "LogLevel ERROR", ""]), encoding="utf-8")
        known = keys / "known_hosts"
        host_key = " ".join((keys / "host.pub").read_text().split()[:2])
        known.write_text(f"[127.0.0.1]:{cls.port} {host_key}\n", encoding="utf-8")
        cls._sshd = subprocess.Popen([SSHD, "-D", "-e", "-f", str(config)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True, env=lftp_env(cls.home))
        cls.addClassCleanup(cls._stop_sshd)
        # The ssh lftp runs, as the app's (lftp.SSH_COMMAND) but with its own
        # configuration, known_hosts and key: nothing in ~/.ssh is read.
        q = shlex.quote
        cls.ssh_command = (
            "ssh -F /dev/null -a -x -o Compression=no -c aes128-gcm@openssh.com"
            " -o StrictHostKeyChecking=yes -o UpdateHostKeys=no"
            f" -o UserKnownHostsFile={q(str(known))} -o GlobalKnownHostsFile=/dev/null"
            " -o PermitLocalCommand=no -o ClearAllForwardings=yes"
            f" -o IdentitiesOnly=yes -o IdentityAgent=none -i {q(str(keys / 'client'))}"
            " -o PasswordAuthentication=no")
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            probe = subprocess.run(
                [*shlex.split(cls.ssh_command), "-o", "BatchMode=yes", "-p", str(cls.port),
                 "-l", cls.user, "-s", "127.0.0.1", "sftp"],
                input=b"", capture_output=True, timeout=20, env=lftp_env(cls.home))
            if probe.returncode == 0:
                return ""
            if cls._sshd.poll() is not None:
                return "sshd didn't start"
            time.sleep(0.3)
        return "couldn't sign in to the test sshd: " + probe.stderr.decode(errors="replace")[-200:]

    @classmethod
    def _stop_sshd(cls) -> None:
        try:
            os.killpg(cls._sshd.pid, signal.SIGKILL)
        except OSError:
            pass
        cls._sshd.wait(10)

    def setUp(self) -> None:
        if self._skip:
            self.skipTest(self._skip)
        self.enterContext(mock.patch.object(lftp, "SSH_COMMAND", self.ssh_command))

    def new_target(self, *, slow: bool = False) -> Path:
        return Path(tempfile.mkdtemp(prefix="srv-", dir=self.tmp))

    def remote(self, root: Path, rel: str) -> str:
        return str(root / rel)

    def test_a_folder_download_is_listed_with_sizes_first(self):
        # Not an upload: the listing a folder download writes for the
        # Transfers list, in SFTP's own `find -l` output (needs this sshd).
        root = self.new_target()
        show = root / "My Show"
        (show / "Season 1").mkdir(parents=True)
        (show / "notes.txt").write_bytes(b"hello\n")
        (show / "Season 1" / "ep 1.bin").write_bytes(os.urandom(70_000))
        os.symlink("/etc", show / "away")
        dest = Path(tempfile.mkdtemp(prefix="dl-", dir=self.tmp))
        listing = dest.parent / f"{dest.name}.contents"
        script = lftp.build_script(
            host="127.0.0.1", user=self.user, port=self.port, password=self.password,
            remote_path=str(show), local_dir=str(dest), local_name="Show", is_dir=True,
            segments=2, parallel=2, protocol="sftp", contents_path=str(listing))
        self.assert_ok(self.run_lftp(script))
        lines = listing.read_text(encoding="utf-8", errors="surrogateescape").splitlines()
        self.assertEqual(sorted(lftp.parse_contents(lines, str(show))),
                         [("Season 1/ep 1.bin", 70_000), ("notes.txt", 6)])
        self.assertEqual((dest / "Show" / "Season 1" / "ep 1.bin").read_bytes(),
                         (show / "Season 1" / "ep 1.bin").read_bytes())

    def test_the_test_uses_its_own_ssh_settings(self):
        script = self.script(local=_SOURCE / "-dash first.bin", remote="/x", is_dir=False,
                             mode="new")
        line = next(ln for ln in script.splitlines() if ln.startswith("set sftp:connect-program"))
        self.assertIn("-F /dev/null", line)
        self.assertIn("BatchMode=yes", line)
        self.assertNotIn("~/.ssh", line)


# ---- TLS 1.3: a server that confirms what it didn't keep -------------------------------
class TlsThirteenLiveTest(unittest.TestCase):
    """Explicit FTPS against pyftpdlib offering TLS 1.3 (see _FtpKinds).
    With TLS 1.3, lftp often loses the end of a small upload and the server
    still confirms it; uploads therefore use TLS 1.2 (lftp.FTPS_UPLOAD_LINES),
    and the size check stays as the safety net."""

    def setUp(self) -> None:
        _need_tls(self)
        from PySide6.QtCore import QCoreApplication
        self.app = QCoreApplication.instance() or QCoreApplication([])
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ftptus-tls13-")))
        self.home = self.tmp / "home"
        self.home.mkdir()
        cert, self.der = _make_cert(self.tmp, "server")
        self.root = self.tmp / "srv"
        self.root.mkdir()
        self.server = _Server(self.root, self.tmp, tls="explicit", certfile=cert, perm=WRITE)
        self.addCleanup(self.server.stop)
        # 150 KB: lftp sends it at once, the case that lost its end (measured).
        self.source = self.tmp / "small.bin"
        self.source.write_bytes(os.urandom(150_000))

    def upload(self, remote: str, *, tls13: bool) -> tuple[int, str]:
        script = lftp.build_upload_script(
            host="127.0.0.1", user=USER, port=self.server.port, password=PASSWORD,
            local_path=str(self.source), remote_path=remote, is_dir=False,
            parallel=2, mode="new", protocol="ftps", cert_der=self.der)
        if tls13:
            script = "\n".join(ln for ln in script.splitlines()
                               if ln not in lftp.FTPS_UPLOAD_LINES) + "\n"
        env = lftp_env(self.home) if tls13 else upload_env(self.home, "ftps")
        proc = subprocess.run(lftp.launch_argv(), input=script.encode(), capture_output=True,
                              env=env, timeout=LFTP_TIMEOUT)
        return proc.returncode, (proc.stdout + proc.stderr).decode(errors="replace")

    def test_uploads_with_tls_1_3_lose_their_end_and_du_says_so(self):
        # Why FTPS uploads use TLS 1.2: the problem itself, and that the size
        # check sees it whenever it happens.
        size = self.source.stat().st_size
        short = 0
        for i in range(10):
            code, out = self.upload(f"/old{i}.bin", tls13=True)
            if code != 0:
                continue
            kept = (self.root / f"old{i}.bin").stat().st_size
            self.assertEqual(lftp.uploaded_size(out, f"/old{i}.bin"), kept, out)
            short += kept != size
        if short == 0:
            self.skipTest("TLS 1.3 lost nothing this time (it's a race), so nothing was shown")

    def test_uploads_use_tls_1_2_and_arrive_whole(self):
        source = self.source
        for i in range(10):
            with self.subTest(i=i):
                code, out = self.upload(f"/new{i}.bin", tls13=False)
                self.assertEqual(code, 0, out)
                self.assertEqual(_md5(self.root / f"new{i}.bin"), _md5(source))
                self.assertEqual(lftp.uploaded_size(out, f"/new{i}.bin"), source.stat().st_size)

    def test_the_manager_finishes_every_upload_whole(self):
        for name, value in (("QUEUE_FILE", self.tmp / "queue.json"), ("LOG_DIR", self.tmp / "logs"),
                            ("RESUME_DIR", self.tmp / "resume")):
            self.enterContext(mock.patch.object(jobs, name, value))
        self.enterContext(mock.patch.dict(os.environ, lftp_env(self.home), clear=True))
        self.enterContext(mock.patch.object(jobs.certs, "pinned", return_value=self.der))
        settings = Settings(protocol="ftps", host="127.0.0.1", user=USER, port=self.server.port,
                            concurrent_jobs=2)
        manager = jobs.JobManager(settings)
        manager._timer.stop()
        manager.set_password(PASSWORD)
        self.addCleanup(manager.shutdown)
        source = self.source
        uploads = [manager.add_upload(str(source), f"/m{i}.bin", False) for i in range(6)]
        from PySide6.QtCore import QCoreApplication
        deadline = time.monotonic() + 3 * LFTP_TIMEOUT
        while not all(j.phase.is_terminal for j in uploads):
            QCoreApplication.processEvents()
            manager._tick()
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.2)
        for job in uploads:
            with self.subTest(job=job.remote_path):
                self.assertIs(job.phase, jobs.Phase.DONE, job.error)
                self.assertEqual(_md5(self.root / job.remote_path[1:]), _md5(source))


# ---- JobManager, end to end -----------------------------------------------------------
class ManagerUploadLiveTest(unittest.TestCase):
    """The real JobManager against pyftpdlib (plain FTP): what the window
    will do.  The manager's poll timer isn't relied on; its tick is run here."""

    def setUp(self) -> None:
        _need_ftp(self)
        from PySide6.QtCore import QCoreApplication
        self.app = QCoreApplication.instance() or QCoreApplication([])
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ftptus-mgr-")))
        home = self.tmp / "home"
        home.mkdir()
        self.enterContext(mock.patch.dict(os.environ, lftp_env(home), clear=True))
        for name, value in (("QUEUE_FILE", self.tmp / "queue.json"), ("LOG_DIR", self.tmp / "logs"),
                            ("RESUME_DIR", self.tmp / "resume")):
            self.enterContext(mock.patch.object(jobs, name, value))
        self.root = self.tmp / "srv"
        self.root.mkdir()
        self.server = _Server(self.root, self.tmp, perm=WRITE)
        self.addCleanup(self.server.stop)
        # Slowed by lftp itself (steady), in every job the manager starts.
        self.enterContext(mock.patch.object(
            lftp, "LFTP_SET_LINES", (*lftp.LFTP_SET_LINES, f"set net:limit-rate 0:{3 * MiB}")))
        self.settings = Settings(protocol="ftp", host="127.0.0.1", user=USER,
                                 port=self.server.port, concurrent_jobs=2)
        self.manager = self.new_manager()

    def new_manager(self) -> jobs.JobManager:
        manager = jobs.JobManager(self.settings)
        manager._timer.stop()               # ticked by hand
        manager.set_password(PASSWORD)
        self.addCleanup(manager.shutdown)
        return manager

    def tick_until(self, manager, cond, timeout: float = LFTP_TIMEOUT, every=None) -> None:
        from PySide6.QtCore import QCoreApplication
        deadline = time.monotonic() + timeout
        while not cond():
            QCoreApplication.processEvents()
            manager._tick()
            if every is not None:
                every()
            if time.monotonic() > deadline:
                self.fail("gave up waiting")
            time.sleep(0.2)

    def test_upload_pause_restart_the_app_resume_and_finish(self):
        source = _SOURCE / "slow file.bin"
        job = self.manager.add_upload(str(source), "/slow file.bin", False)
        self.assertIs(job.phase, jobs.Phase.SIZING)
        self.assertEqual((job.direction, job.local_source, job.destination),
                         ("upload", str(source), "/"))
        self.tick_until(self.manager, lambda: job.phase is jobs.Phase.TRANSFERRING)
        self.assertEqual(job.total_bytes, source.stat().st_size)
        seen: list[int] = []
        # lftp's limit lets a first burst through, so wait for a speed too.
        self.tick_until(self.manager, lambda: job.done_bytes > 3 * MiB and job.speed > 0,
                        every=lambda: seen.append(job.done_bytes))
        self.assertEqual(seen, sorted(seen))
        self.assertIsNotNone(job.eta)
        self.assertLess(job.done_bytes, job.total_bytes)
        self.manager.pause(job.id)
        self.assertIs(job.phase, jobs.Phase.PAUSED)
        self.assertEqual(self.manager._procs, {})
        paused_at = job.done_bytes

        # Quit and start the app again.
        self.manager.shutdown()
        revived = self.new_manager()
        revived.load()
        again = revived.find(job.id)
        self.assertIs(again.phase, jobs.Phase.PAUSED)
        self.assertEqual((again.direction, again.done_bytes), ("upload", paused_at))
        self.assertEqual(revived.upload_mode(again), "continue")

        revived.enqueue_again(again.id)
        self.assertIs(again.phase, jobs.Phase.SIZING)
        seen.clear()
        self.tick_until(revived, lambda: again.phase.is_terminal,
                        every=lambda: seen.append(again.done_bytes))
        self.assertIs(again.phase, jobs.Phase.DONE, again.error)
        self.assertEqual(seen, sorted(seen))
        self.assertEqual(again.done_bytes, again.total_bytes)
        self.assertEqual(_md5(self.root / "slow file.bin"), _md5(source))
        log_text = Path(again.log_path).read_text(encoding="utf-8")
        self.assertIn("put -c ", log_text)
        self.assertNotIn(PASSWORD, log_text)

    def test_a_folder_uploads_and_a_taken_name_is_refused(self):
        source = _SOURCE / "My Show [2024]"
        folder = self.manager.add_upload(str(source), "/My Show [2024]", True)
        (self.root / "taken.bin").write_bytes(b"theirs")
        taken = self.manager.add_upload(str(_SOURCE / "-dash first.bin"), "/taken.bin", False)
        finished: list[tuple[str, bool]] = []
        self.manager.job_finished.connect(lambda i, ok, _m: finished.append((i, ok)))
        with self.assertLogs(jobs.log, "WARNING"):          # the refusal is logged
            self.tick_until(self.manager,
                            lambda: folder.phase.is_terminal and taken.phase.is_terminal)
        self.assertIs(folder.phase, jobs.Phase.DONE, folder.error)
        self.assertEqual(tree_of(self.root / "My Show [2024]"), tree_of(source))
        self.assertIs(taken.phase, jobs.Phase.FAILED)
        self.assertEqual(taken.error, jobs.UPLOAD_TAKEN)
        self.assertEqual((self.root / "taken.bin").read_bytes(), b"theirs")
        self.assertEqual(messages.friendly_job_error(taken)[0],
                         "Something with this name is already on the server")
        self.assertCountEqual(finished, [(folder.id, True), (taken.id, False)])

    def test_replace_and_cancel(self):
        (self.root / "r.bin").write_bytes(b"old")
        replaced = self.manager.add_upload(str(_SOURCE / "-dash first.bin"), "/r.bin", False,
                                           overwrite=True)
        self.tick_until(self.manager, lambda: replaced.phase.is_terminal)
        self.assertIs(replaced.phase, jobs.Phase.DONE, replaced.error)
        self.assertEqual(_md5(self.root / "r.bin"), _md5(_SOURCE / "-dash first.bin"))

        slow = self.manager.add_upload(str(_SOURCE / "slow file.bin"), "/c.bin", False)
        self.tick_until(self.manager, lambda: slow.done_bytes > MiB)
        pid = self.manager._procs[slow.id].pid
        self.manager.cancel(slow.id)
        self.assertIs(slow.phase, jobs.Phase.CANCELLED)
        self.assertFalse(is_running(pid))                     # stopped and reaped


if __name__ == "__main__":
    unittest.main()
