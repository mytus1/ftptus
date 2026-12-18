"""Live: the real lftp against local pyftpdlib servers on 127.0.0.1.

Plain FTP, explicit FTPS (AUTH TLS) and implicit FTPS, each with a
self-signed certificate generated here and pinned through
lftp.cert_fingerprint: a multi-MB file with pget -n 4 and a small folder with
mirror, checked by MD5.  Also: an unpinned or wrongly pinned certificate is
refused, plain FTP never tries TLS, a server that allows two connections per
address still finishes, a wrong password and a missing file fail with the
right plain words, and count_ftp_connections sees lftp's connections.  On a
drive that ignores case (macOS), a folder whose names differ only in capitals
or accents is saved whole, under new names (NamesTheDriveCantTellApart...).

lftp runs as JobManager runs it: lftp.launch_argv(), the script on stdin
(never a file, never the command line), its own session.  HOME points at an
empty folder, so no ~/.lftprc is involved.  Nothing leaves the machine.

Skipped (cleanly) without lftp, pyftpdlib or pyOpenSSL (python-pyftpdlib,
python-pyopenssl), so the package build passes without them.
"""
from __future__ import annotations

import datetime
import hashlib
import ipaddress
import json
import os
import select
import socket
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from pathlib import Path

from ftptus import jobs, lftp, messages, naming, progress

try:
    import pyftpdlib  # noqa: F401  (the server runs in its own process)
except ImportError:                     # not installed: every test skips
    pyftpdlib = None
try:
    import OpenSSL  # noqa: F401  (pyftpdlib's TLS needs it)
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
except ImportError:
    OpenSSL = None

MiB = 1024 * 1024
USER, PASSWORD = "tester", 'pa,ss "w\\rd'    # a comma, a quote and a backslash
LFTP_TIMEOUT = 90
SERVER_SCRIPT = Path(__file__).with_name("_ftp_live_server.py")


def _need_ftp(test: unittest.TestCase) -> None:
    if lftp.LFTP is None:
        test.skipTest("lftp is not installed")
    if pyftpdlib is None:
        test.skipTest("pyftpdlib is not installed (python-pyftpdlib)")


def _need_tls(test: unittest.TestCase) -> None:
    _need_ftp(test)
    if OpenSSL is None:
        test.skipTest("pyOpenSSL is not installed (python-pyopenssl)")


def _md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def _make_cert(folder: Path, name: str) -> tuple[Path, bytes]:
    """A self-signed certificate for 127.0.0.1 and localhost: (PEM file with
    certificate and key, DER of the certificate)."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder()
            .subject_name(subject).issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([
                x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                critical=False)
            .sign(key, hashes.SHA256()))
    pem = folder / f"{name}.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    return pem, cert.public_bytes(serialization.Encoding.DER)


class _Server:
    """A pyftpdlib server (tests/unit/_ftp_live_server.py) in its own
    process on 127.0.0.1, which records the commands it is sent and the
    connections it refuses."""

    def __init__(self, root: Path, work: Path, *, tls: str | None = None,
                 certfile: Path | None = None, tls_required: bool = True,
                 max_cons_per_ip: int = 0, rate: int = 0, upload_rate: int = 0,
                 perm: str = "elr", tls_max: str | None = None, anonymous: bool = False,
                 odd_name: tuple[str, str] | None = None,
                 odd_names: list[tuple[str, str]] | None = None) -> None:
        fd, events = tempfile.mkstemp(prefix="events-", suffix=".jsonl", dir=work)
        os.close(fd)
        self._events = Path(events)
        conf = dict(root=str(root), user=USER, password=PASSWORD, tls=tls,
                    certfile=str(certfile) if certfile else None, tls_required=tls_required,
                    max_cons_per_ip=max_cons_per_ip, rate=rate, upload_rate=upload_rate,
                    perm=perm, tls_max=tls_max, anonymous=anonymous, odd_name=odd_name,
                    odd_names=odd_names, events=events)
        self._proc = subprocess.Popen(
            [sys.executable, "-I", str(SERVER_SCRIPT)], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self._proc.stdin.write(json.dumps(conf) + "\n")
        self._proc.stdin.close()
        ready, _, _ = select.select([self._proc.stdout], [], [], 15)
        line = self._proc.stdout.readline() if ready else ""
        if not line:
            self.stop()
            raise RuntimeError("the test FTP server didn't start")
        self.port = json.loads(line)["port"]

    def _read(self) -> list[dict]:
        return [json.loads(ln) for ln in self._events.read_text().splitlines() if ln]

    @property
    def commands(self) -> list[tuple[str, str]]:
        return [(e["cmd"], e["arg"]) for e in self._read() if "cmd" in e]

    @property
    def refused(self) -> int:
        return sum(1 for e in self._read() if "refused" in e)

    def stop(self) -> None:
        if self._proc.poll() is None:
            self._proc.kill()
        self._proc.wait(10)
        self._proc.stdout.close()


class _LiveBase(unittest.TestCase):
    """A server tree (one 6 MiB file, a folder with nested files) and helpers
    to run lftp on it."""

    tls: str | None = None             # None, "explicit" or "implicit"
    protocol = "ftp"
    BIG = 6 * MiB

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="ftptus-ftp-live-"))
        cls.addClassCleanup(lambda: __import__("shutil").rmtree(cls.tmp, ignore_errors=True))
        cls.root = cls.tmp / "srv"
        show = cls.root / "My Show [2024]"
        (show / "Season 1").mkdir(parents=True)
        (cls.root / "big file.bin").write_bytes(os.urandom(cls.BIG))
        (show / "notes.txt").write_bytes(b"hello\n")
        (show / "Season 1" / "ep1.bin").write_bytes(os.urandom(1 * MiB + 17))
        (show / "Season 1" / "ep2.bin").write_bytes(os.urandom(300_000))
        cls.home = cls.tmp / "home"          # no ~/.lftprc here
        cls.home.mkdir()

    def setUp(self) -> None:
        if self.tls:
            _need_tls(self)
        else:
            _need_ftp(self)
        self.dest = Path(tempfile.mkdtemp(prefix="dl-", dir=self.tmp))

    def start_server(self, **kwargs) -> _Server:
        kwargs.setdefault("tls", self.tls)
        server = _Server(self.root, self.tmp, **kwargs)
        self.addCleanup(server.stop)
        return server

    def script(self, server: _Server, *, remote: str, name: str, is_dir: bool,
               segments: int = 4, password: str = PASSWORD, protocol: str | None = None,
               cert_der: bytes | None = None) -> str:
        return lftp.build_script(
            host="127.0.0.1", user=USER, port=server.port, password=password,
            remote_path=remote, local_dir=str(self.dest), local_name=name, is_dir=is_dir,
            segments=segments, parallel=2, protocol=protocol or self.protocol,
            cert_der=cert_der)

    def run_lftp(self, script: str, watch_port: int | None = None,
                 locale: dict[str, str] | None = None) -> tuple[int, str, int]:
        """(exit status, output, most connections seen).  As JobManager does
        it: the script goes in on stdin and stdin is closed, and the
        environment is lftp.launch_env's.  `locale` replaces the app's LANG
        and LC_* settings."""
        out_path = self.dest.parent / f"{self.dest.name}.log"
        # lftp reads ~/.lftprc, $XDG_CONFIG_HOME/lftp/rc and $LFTP_HOME: none
        # of the person's own, so the script alone decides what happens.
        env = {k: v for k, v in os.environ.items()
               if k != "LFTP_HOME" and not k.lower().endswith("_proxy")}
        env.update(HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / ".config"),
                   XDG_DATA_HOME=str(self.home / ".local/share"),
                   XDG_STATE_HOME=str(self.home / ".local/state"),
                   XDG_CACHE_HOME=str(self.home / ".cache"))
        if locale is not None:
            env = {k: v for k, v in env.items() if k != "LANG" and not k.startswith("LC_")}
            env.update(locale)
        env = lftp.launch_env(self.protocol, environ=env) or env
        with open(out_path, "wb") as out:
            proc = subprocess.Popen(
                lftp.launch_argv(), stdin=subprocess.PIPE, stdout=out, stderr=out,
                env=env, start_new_session=True)
            proc.stdin.write(script.encode())
            proc.stdin.close()
            peak = 0
            deadline = time.monotonic() + LFTP_TIMEOUT
            while proc.poll() is None:
                if watch_port is not None:
                    peak = max(peak, progress.count_ftp_connections(proc.pid, watch_port))
                if time.monotonic() > deadline:
                    proc.kill()
                    proc.wait()
                    self.fail(f"lftp took longer than {LFTP_TIMEOUT}s:\n"
                              + out_path.read_text(errors="replace"))
                time.sleep(0.05)
        return proc.returncode, out_path.read_text(errors="replace"), peak

    def assert_same_tree(self, remote: Path, local: Path) -> None:
        remote_files = sorted(p.relative_to(remote) for p in remote.rglob("*") if p.is_file())
        local_files = sorted(p.relative_to(local) for p in local.rglob("*") if p.is_file())
        self.assertEqual(local_files, remote_files)
        for rel in remote_files:
            with self.subTest(file=str(rel)):
                self.assertEqual(_md5(local / rel), _md5(remote / rel))

    def download_file_and_folder(self, server: _Server, cert_der: bytes | None = None) -> None:
        code, out, _ = self.run_lftp(self.script(
            server, remote="/big file.bin", name="big file.bin", is_dir=False,
            cert_der=cert_der))
        self.assertEqual(code, 0, out)
        self.assertEqual(_md5(self.dest / "big file.bin"), _md5(self.root / "big file.bin"))
        self.assertFalse((self.dest / "big file.bin.lftp-pget-status").exists())

        code, out, _ = self.run_lftp(self.script(
            server, remote="/My Show [2024]", name="Show", is_dir=True, cert_der=cert_der))
        self.assertEqual(code, 0, out)
        self.assert_same_tree(self.root / "My Show [2024]", self.dest / "Show")


class PlainFtpLiveTest(_LiveBase):
    def test_pget_and_mirror_download_everything_intact(self):
        server = self.start_server()
        self.download_file_and_folder(server)
        self.assertIn(("USER", USER), server.commands)

    def test_a_folder_is_listed_with_sizes_before_it_downloads(self):
        # The listing the Transfers list shows inside a folder's row: written
        # by the download's own lftp, then the folder downloads as always.
        server = self.start_server()
        listing = self.dest.parent / f"{self.dest.name}.contents"
        script = lftp.build_script(
            host="127.0.0.1", user=USER, port=server.port, password=PASSWORD,
            remote_path="/My Show [2024]", local_dir=str(self.dest), local_name="Show",
            is_dir=True, segments=4, parallel=2, protocol=self.protocol,
            contents_path=str(listing))
        code, out, _ = self.run_lftp(script)
        self.assertEqual(code, 0, out)
        self.assert_same_tree(self.root / "My Show [2024]", self.dest / "Show")
        lines = listing.read_text(encoding="utf-8", errors="surrogateescape").splitlines()
        self.assertEqual(sorted(lftp.parse_contents(lines, "/My Show [2024]")), [
            ("Season 1/ep1.bin", 1 * MiB + 17), ("Season 1/ep2.bin", 300_000),
            ("notes.txt", 6)])

    def test_a_folder_that_cant_be_listed_still_downloads(self):
        # The listing fails (a file of that name can't be written): the
        # download goes on regardless.
        server = self.start_server()
        listing = self.dest / "no such folder" / "x.contents"
        script = lftp.build_script(
            host="127.0.0.1", user=USER, port=server.port, password=PASSWORD,
            remote_path="/My Show [2024]", local_dir=str(self.dest), local_name="Show",
            is_dir=True, segments=4, parallel=2, protocol=self.protocol,
            contents_path=str(listing))
        code, out, _ = self.run_lftp(script)
        self.assertEqual(code, 0, out)
        self.assert_same_tree(self.root / "My Show [2024]", self.dest / "Show")

    def test_the_persons_lftprc_is_not_read(self):
        # lftp is started with --norc: neither a speed limit nor anything
        # else in ~/.lftprc reaches a job.  (1 kB/s would take far longer
        # than LFTP_TIMEOUT for this file.)
        rc = self.home / ".lftprc"
        rc.write_text("echo FROM-LFTPRC\nset net:limit-rate 1000\n"
                      "set net:limit-total-rate 1000\n")
        self.addCleanup(rc.unlink)
        server = self.start_server()
        code, out, _ = self.run_lftp(self.script(
            server, remote="/big file.bin", name="big file.bin", is_dir=False))
        self.assertEqual(code, 0, out)
        self.assertNotIn("FROM-LFTPRC", out)
        self.assertEqual(_md5(self.dest / "big file.bin"), _md5(self.root / "big file.bin"))

    def test_names_that_are_not_ascii_download_whatever_the_apps_locale(self):
        # Under LC_ALL=C (or no locale at all on Linux) lftp asked the server
        # for "Caf'e.txt" instead of "Café.txt" (lftp.utf8_locale_fix).
        folder = self.root / "Noms ünïcode"
        folder.mkdir(exist_ok=True)
        for name in ("Café.txt", "日本語 ep1.txt", "plain.txt"):
            (folder / name).write_bytes(name.encode() * 3)
        server = self.start_server()
        for locale in ({}, {"LC_ALL": "C"}, {"LANG": "en_US.UTF-8"}):
            with self.subTest(locale=locale):
                self.dest = Path(tempfile.mkdtemp(prefix="dl-", dir=self.tmp))
                code, out, _ = self.run_lftp(self.script(
                    server, remote="/Noms ünïcode", name="Noms", is_dir=True), locale=locale)
                self.assertEqual(code, 0, out)
                self.assert_same_tree(folder, self.dest / "Noms")

    def test_a_name_that_isnt_utf8_inside_a_folder(self):
        # The server has "\xe9.txt" (made here from a.txt: this computer may
        # not store such a name).  macOS (APFS) refuses it: lftp saves the
        # rest and names it in a line jobs.unsaveable_names reads, and the
        # job ends Done with a note.  Linux saves it as it is, and
        # jobs.make_names_safe renames it.
        folder = self.root / "Odd names"
        folder.mkdir(exist_ok=True)
        (folder / "a.txt").write_bytes(b"odd\n")
        (folder / "plain.txt").write_bytes(b"plain\n")
        (folder / "big.bin").write_bytes(os.urandom(3 * MiB))
        odd = "\udce9.txt"
        server = self.start_server(odd_name=("a.txt", odd))
        code, out, _ = self.run_lftp(self.script(
            server, remote="/Odd names", name="Odd", is_dir=True))
        target = self.dest / "Odd"
        self.assertEqual(_md5(target / "big.bin"), _md5(folder / "big.bin"))
        self.assertEqual((target / "plain.txt").read_bytes(), b"plain\n")
        if sys.platform == "darwin":
            self.assertEqual(code, 1, out)
            log = (self.dest.parent / f"{self.dest.name}.log").read_bytes()
            lines = log.decode("utf-8", "surrogateescape").splitlines()
            self.assertEqual(jobs.unsaveable_names(lines, str(target)), [odd], out)
        else:
            self.assertEqual(code, 0, out)
            self.assertEqual((target / os.fsdecode(b"\xe9.txt")).read_bytes(), b"odd\n")

    def test_plain_ftp_never_asks_for_tls(self):
        # A server that offers AUTH TLS (but doesn't insist): lftp's default
        # would try it and quietly fall back; ftp:ssl-allow no must not try.
        _need_tls(self)
        cert, _ = _make_cert(self.tmp, "offer")
        server = self.start_server(tls="explicit", certfile=cert, tls_required=False)
        code, out, _ = self.run_lftp(self.script(
            server, remote="/My Show [2024]/notes.txt", name="notes.txt", is_dir=False))
        self.assertEqual(code, 0, out)
        sent = [cmd for cmd, _arg in server.commands]
        self.assertIn("RETR", sent)
        self.assertNotIn("AUTH", sent)

    def test_a_server_that_insists_on_tls_says_so(self):
        _need_tls(self)
        cert, _ = _make_cert(self.tmp, "insist")
        server = self.start_server(tls="explicit", certfile=cert, tls_required=True)
        code, out, _ = self.run_lftp(self.script(
            server, remote="/big file.bin", name="big file.bin", is_dir=False))
        self.assertNotEqual(code, 0)
        self.assertNotIn("AUTH", [cmd for cmd, _arg in server.commands])
        self.assertEqual(messages.friendly_error(f"lftp exited with status {code}. {out}")[0],
                         "The server only accepts secure connections")

    def test_wrong_password_fails_with_plain_words(self):
        server = self.start_server()
        code, out, _ = self.run_lftp(self.script(
            server, remote="/big file.bin", name="big file.bin", is_dir=False,
            password="wrong"))
        self.assertNotEqual(code, 0)
        self.assertIn("530", out)
        self.assertEqual(messages.friendly_error(f"lftp exited with status {code}. {out}")[0],
                         "The server didn't accept the login")

    def test_missing_file_fails_with_plain_words(self):
        server = self.start_server()
        code, out, _ = self.run_lftp(self.script(
            server, remote="/not here.bin", name="not here.bin", is_dir=False))
        self.assertNotEqual(code, 0)
        self.assertIn("550", out)
        self.assertEqual(messages.friendly_error(f"lftp exited with status {code}. {out}")[0],
                         "It's no longer on the server")

    def test_connections_are_counted_while_downloading(self):
        # Slowed to 512 KiB/s per connection so there is time to look.
        server = self.start_server(rate=MiB // 2)
        code, out, peak = self.run_lftp(self.script(
            server, remote="/big file.bin", name="big file.bin", is_dir=False),
            watch_port=server.port)
        self.assertEqual(code, 0, out)
        self.assertEqual(peak, 4)


class NamesTheDriveCantTellApartLiveTest(_LiveBase):
    """A folder whose names differ only in capitals (or in how an accent is
    written), downloaded to a drive that ignores both: macOS's (APFS).

    The server stores each such name under another one (this computer can't
    hold both) and shows it as the clashing name (_ftp_live_server's
    odd_names).  Without the listing and the new names, lftp wrote "ep.mkv"
    and "EP.mkv" to one file matching neither, and exited 0.  Skipped where
    the temporary folder tells every name apart (Linux), which needs no
    new names."""

    MAPPED = [("zz-EP.mkv", "EP.mkv"), ("zz-x", "X.txt"), ("zz-season", "season 1"),
              ("zz-A", "A.TXT"), ("zz-cafe", "Cafe\u0301.txt"), ("zz-plus", "A+B (X).txt"),
              ("zz-n1", "NOTES.txt"), ("zz-n2", "Notes.txt")]
    # Where each file must end up (on this computer, below the folder) and
    # what it is on the server (its stored name).
    EXPECTED = {
        "EP.mkv": "zz-EP.mkv",
        "ep (3).mkv": "ep.mkv",                 # "ep (2).mkv" is the server's own
        "ep (2).mkv": "ep (2).mkv",
        "Season 1/X.txt": "Season 1/zz-x",
        "Season 1/x (2).txt": "Season 1/x.txt",
        "season 1 (2)/A.TXT": "zz-season/zz-A",
        "season 1 (2)/a (2).txt": "zz-season/a.txt",
        "Cafe\u0301.txt": "zz-cafe",
        "Caf\u00e9 (2).txt": "Caf\u00e9.txt",
        "A+B (X).txt": "zz-plus",
        "a+b (x) (2).txt": "a+b (x).txt",
        "NOTES.txt": "zz-n1",
        "Notes (2).txt": "zz-n2",
        "notes (3).txt": "notes.txt",
    }

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.folder = cls.root / "Clash"
        (cls.folder / "Season 1").mkdir(parents=True)
        (cls.folder / "zz-season").mkdir()
        (cls.folder / "ep.mkv").write_bytes(os.urandom(5 * MiB))
        (cls.folder / "zz-EP.mkv").write_bytes(os.urandom(7 * MiB))
        for index, stored in enumerate(sorted(set(cls.EXPECTED.values()) - {"ep.mkv",
                                                                            "zz-EP.mkv"})):
            (cls.folder / stored).write_bytes(f"{index} {stored}\n".encode() * (index + 1))

    def setUp(self) -> None:
        super().setUp()
        self.key = jobs.name_folding(self.dest)
        if self.key is None:
            self.skipTest("this temporary folder tells every name apart (no new names needed)")

    def plan(self, server: _Server) -> list:
        """As JobManager does it: list the folder, find the clashes."""
        code, out, _ = self.run_lftp(lftp.build_list_script(
            host="127.0.0.1", user=USER, port=server.port, password=PASSWORD,
            remote_path="/Clash", protocol=self.protocol))
        self.assertEqual(code, 0, out)
        entries = lftp.parse_listing(out.splitlines(), "/Clash")
        self.assertIn((("Season 1", "X.txt"), False), entries)
        return naming.find_clashes(entries, self.key)

    def download(self, server: _Server, clashes) -> tuple[int, str, str]:
        script = lftp.build_script(
            host="127.0.0.1", user=USER, port=server.port, password=PASSWORD,
            remote_path="/Clash", local_dir=str(self.dest), local_name="Clash", is_dir=True,
            segments=4, parallel=2, protocol=self.protocol, clashes=clashes)
        for clash in lftp.clash_plan(clashes).fetched:     # as JobManager does
            (self.dest / "Clash").joinpath(*clash.local[:-1]).mkdir(parents=True, exist_ok=True)
        code, out, _ = self.run_lftp(script)
        return code, out, script

    def assert_every_file_saved(self) -> None:
        target = self.dest / "Clash"
        got = {unicodedata.normalize("NFC", str(p.relative_to(target))): p
               for p in target.rglob("*") if p.is_file()}
        want = {unicodedata.normalize("NFC", local): stored
                for local, stored in self.EXPECTED.items()}
        self.assertEqual(sorted(got), sorted(want))
        for local, stored in want.items():
            with self.subTest(file=local):
                self.assertEqual(_md5(got[local]), _md5(self.folder / stored))

    def test_every_file_is_saved_under_its_own_name(self):
        server = self.start_server(odd_names=self.MAPPED)
        clashes = self.plan(server)
        code, out, script = self.download(server, clashes)
        self.assertEqual(code, 0, out)
        self.assert_every_file_saved()
        note = jobs.clash_note(lftp.clash_plan(clashes).fetched)
        self.assertTrue(note.startswith("8 items inside were saved under new names"), note)

        # Continued (Pause, then Continue; or after a restart): listed again,
        # the same names, the same script; nothing is fetched again.  (`pget
        # -c` of a finished file still asks for it, from its end: a RETR
        # after a REST at its full size, which sends nothing.)
        self.assertEqual(self.plan(server), clashes)
        before = len(server.commands)
        code, out, again = self.download(server, clashes)
        self.assertEqual(code, 0, out)
        self.assertEqual(again, script)
        sizes = {(self.folder / stored).stat().st_size for stored in self.EXPECTED.values()}
        rest = None
        for cmd, arg in server.commands[before:]:
            if cmd == "REST":
                rest = int(arg)
            elif cmd == "RETR":
                self.assertIn(rest, sizes, f"{arg} was fetched again")
                rest = None
        self.assert_every_file_saved()

    def test_a_partly_downloaded_folder_continues_into_the_same_names(self):
        # The first attempt was stopped after the renamed file had started:
        # its first megabyte is there, with lftp's resume state.
        server = self.start_server(odd_names=self.MAPPED)
        clashes = self.plan(server)
        part = self.dest / "Clash" / "ep (3).mkv"
        part.parent.mkdir(parents=True)
        part.write_bytes((self.folder / "ep.mkv").read_bytes()[:MiB])
        code, out, _ = self.download(server, clashes)
        self.assertEqual(code, 0, out)
        self.assert_every_file_saved()


class ConnectionLimitLiveTest(_LiveBase):
    """A server that allows two connections per address, asked for 16.  The
    refused segments retry a few times (lftp.FTP_CONNECTION_LINES), then give
    their part to the connections that work: the download finishes, intact,
    with exit status 0."""

    def test_pget_finishes_with_the_connections_it_gets(self):
        server = self.start_server(max_cons_per_ip=2)
        started = time.monotonic()
        code, out, peak = self.run_lftp(self.script(
            server, remote="/big file.bin", name="big file.bin", is_dir=False, segments=16),
            watch_port=server.port)
        took = time.monotonic() - started
        self.assertEqual(code, 0, out)
        self.assertEqual(_md5(self.dest / "big file.bin"), _md5(self.root / "big file.bin"))
        self.assertLessEqual(peak, 2)
        self.assertGreater(server.refused, 0, "the server never had to refuse")
        # With lftp's own retry settings this took minutes.
        self.assertLess(took, 75, f"took {took:.1f}s")

    def test_mirror_finishes_with_the_connections_it_gets(self):
        server = self.start_server(max_cons_per_ip=2)
        started = time.monotonic()
        code, out, peak = self.run_lftp(self.script(
            server, remote="/My Show [2024]", name="Show", is_dir=True, segments=16),
            watch_port=server.port)
        took = time.monotonic() - started
        self.assertEqual(code, 0, out)
        self.assert_same_tree(self.root / "My Show [2024]", self.dest / "Show")
        self.assertLessEqual(peak, 2)
        self.assertLess(took, 75, f"took {took:.1f}s")

    def test_a_full_server_fails_the_job_with_plain_words_instead_of_waiting(self):
        # Something else already holds the only connection allowed, so even
        # lftp's first connection is refused.  It gives up after
        # net:max-retries; the waits are shortened here to keep the test quick.
        server = self.start_server(max_cons_per_ip=1)
        hog = socket.create_connection(("127.0.0.1", server.port), timeout=5)
        self.addCleanup(hog.close)
        self.assertTrue(hog.recv(100).startswith(b"220"))
        script = self.script(server, remote="/big file.bin", name="big file.bin", is_dir=False)
        self.assertIn("set net:max-retries 6", script.splitlines())
        script = script.replace("set net:reconnect-interval-base 3",
                                "set net:reconnect-interval-base 1").replace(
                                "set net:reconnect-interval-multiplier 1.5",
                                "set net:reconnect-interval-multiplier 1")
        code, out, _ = self.run_lftp(script)
        self.assertNotEqual(code, 0)
        self.assertIn("max-retries exceeded", out)
        self.assertGreaterEqual(server.refused, 6)
        self.assertEqual(messages.friendly_error(f"lftp exited with status {code}. {out}")[0],
                         "The server has too many connections open")


class _TlsCases:
    """Tests shared by explicit and implicit FTPS (a mixin, so it isn't run
    on its own)."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        if OpenSSL is None:
            return
        cls.cert, cls.cert_der = _make_cert(cls.tmp, "server")
        _other, cls.other_der = _make_cert(cls.tmp, "other")

    def test_pinned_certificate_downloads_everything_intact(self):
        server = self.start_server(certfile=self.cert)
        self.download_file_and_folder(server, cert_der=self.cert_der)
        sent = dict(server.commands)
        self.assertEqual(sent.get("PROT"), "P")      # file data encrypted too

    def test_unpinned_self_signed_certificate_is_refused(self):
        server = self.start_server(certfile=self.cert)
        code, out, _ = self.run_lftp(self.script(
            server, remote="/big file.bin", name="big file.bin", is_dir=False))
        self.assertNotEqual(code, 0)
        self.assertIn("Certificate verification", out)
        self.assertNotIn(("USER", USER), server.commands)     # nothing sent in the clear
        self.assertFalse((self.dest / "big file.bin").exists())
        self.assertEqual(messages.friendly_error(f"lftp exited with status {code}. {out}")[0],
                         "The server's identity couldn't be confirmed")

    def test_a_different_pinned_certificate_is_refused(self):
        server = self.start_server(certfile=self.cert)
        code, out, _ = self.run_lftp(self.script(
            server, remote="/big file.bin", name="big file.bin", is_dir=False,
            cert_der=self.other_der))
        self.assertNotEqual(code, 0)
        self.assertIn("Certificate verification", out)
        self.assertIn(lftp.cert_fingerprint(self.cert_der), out)   # lftp names the real one

    def test_connections_are_counted_while_downloading(self):
        server = self.start_server(certfile=self.cert, rate=MiB // 2)
        code, out, peak = self.run_lftp(self.script(
            server, remote="/big file.bin", name="big file.bin", is_dir=False,
            cert_der=self.cert_der), watch_port=server.port)
        self.assertEqual(code, 0, out)
        self.assertEqual(peak, 4)


class ExplicitFtpsLiveTest(_TlsCases, _LiveBase):
    tls = "explicit"
    protocol = "ftps"

    def test_tls_is_negotiated_with_auth_tls(self):
        server = self.start_server(certfile=self.cert)
        code, out, _ = self.run_lftp(self.script(
            server, remote="/My Show [2024]/notes.txt", name="notes.txt", is_dir=False,
            cert_der=self.cert_der))
        self.assertEqual(code, 0, out)
        sent = [cmd for cmd, _arg in server.commands]
        # FEAT may come first; nothing about the account before AUTH TLS.
        self.assertIn(("AUTH", "TLS"), server.commands)
        self.assertLess(sent.index("AUTH"), sent.index("USER"))

    def test_a_server_without_tls_is_not_used_in_the_clear(self):
        # The same script against a plain FTP server: ftp:ssl-force refuses.
        plain = self.start_server(tls=None)
        code, out, _ = self.run_lftp(self.script(
            plain, remote="/big file.bin", name="big file.bin", is_dir=False,
            cert_der=self.cert_der))
        self.assertNotEqual(code, 0)
        self.assertNotIn("USER", [cmd for cmd, _arg in plain.commands])
        self.assertEqual(messages.friendly_error(f"lftp exited with status {code}. {out}")[0],
                         "The server doesn't offer FTPS")


class ImplicitFtpsLiveTest(_TlsCases, _LiveBase):
    tls = "implicit"
    protocol = "ftps-implicit"

    def test_no_auth_command_tls_from_the_first_byte(self):
        server = self.start_server(certfile=self.cert)
        code, out, _ = self.run_lftp(self.script(
            server, remote="/My Show [2024]/notes.txt", name="notes.txt", is_dir=False,
            cert_der=self.cert_der))
        self.assertEqual(code, 0, out)
        self.assertNotIn("AUTH", [cmd for cmd, _arg in server.commands])


if __name__ == "__main__":
    unittest.main()
