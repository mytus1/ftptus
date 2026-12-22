"""Verbose logging through the real JobManager: lftp's protocol lines reach
the job's log, and the password never does (FTP, explicit and implicit FTPS,
SFTP with a password).

At its debug level lftp writes "---> PASS <password>" for FTP in clear, so
a verbose job's output goes through logfilter.RedactingPipe.  Servers run on
127.0.0.1 only: pyftpdlib (as in test_lftp_ftp_live) and asyncssh's server
side with password sign-in (ssh gets its own settings and known_hosts).
Each class skips itself when what it needs isn't installed.
"""
from __future__ import annotations

import asyncio
import os
import shlex
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from ftptus import jobs, lftp
from ftptus.config import Settings

from .test_lftp_ftp_live import (LFTP_TIMEOUT, PASSWORD, USER, _make_cert, _md5, _need_ftp,
                                 _need_tls, _Server)
from .test_lftp_upload_live import lftp_env

MiB = 1024 * 1024
WRITE = "elradfmwMT"


class _VerboseCases:
    """Download a file and upload one with Verbose logging on; read the logs."""

    protocol = "ftp"
    sent_password_line = "---> PASS XXXX"

    def setUp(self) -> None:
        from PySide6.QtCore import QCoreApplication
        self.app = QCoreApplication.instance() or QCoreApplication([])
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ftptus-verbose-")))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.enterContext(mock.patch.dict(os.environ, lftp_env(self.home), clear=True))
        for name, value in (("QUEUE_FILE", self.tmp / "queue.json"),
                            ("LOG_DIR", self.tmp / "logs"), ("RESUME_DIR", self.tmp / "resume")):
            self.enterContext(mock.patch.object(jobs, name, value))
        self.root = self.tmp / "srv"
        self.root.mkdir()
        (self.root / "data.bin").write_bytes(os.urandom(3 * MiB + 5))
        self.source = self.tmp / "up.bin"
        self.source.write_bytes(os.urandom(MiB + 3))
        self.dest = self.tmp / "dl"
        self.dest.mkdir()
        port = self.start_server()
        settings = Settings(protocol=self.protocol, host="127.0.0.1", user=USER, port=port,
                            verbose_logging=True, auth_mode="password")
        self.manager = jobs.JobManager(settings)
        self.manager._timer.stop()           # ticked by hand
        self.manager.set_password(self.password)
        self.addCleanup(self.manager.shutdown)

    password = PASSWORD

    def start_server(self) -> int:
        server = _Server(self.root, self.tmp, perm=WRITE)
        self.addCleanup(server.stop)
        return server.port

    def run_job(self, job) -> str:
        from PySide6.QtCore import QCoreApplication
        deadline = time.monotonic() + LFTP_TIMEOUT
        while not job.phase.is_terminal:
            QCoreApplication.processEvents()
            self.manager._tick()
            self.assertLess(time.monotonic(), deadline, "gave up waiting")
            time.sleep(0.1)
        text = Path(job.log_path).read_text(encoding="utf-8", errors="replace")
        self.assertIs(job.phase, jobs.Phase.DONE, f"{job.error}\n{text}")
        return text

    def assert_safe_and_detailed(self, text: str) -> None:
        self.assertNotIn(self.password, text)
        for part in self.password.split():          # no piece of it either
            if len(part) > 3:
                self.assertNotIn(part, text)
        self.assertIn(f"debug {lftp.DEBUG_LEVEL}", text)
        self.assertIn(self.sent_password_line, text)
        self.assertIn("<--- ", text)
        if self.protocol != "sftp":     # lftp logs SFTP requests only at debug 9
            self.assertIn("---> ", text)

    def test_download_log_has_the_protocol_and_no_password(self):
        job = self.manager.add("data.bin", "/data.bin", False, str(self.dest))
        text = self.run_job(job)
        self.assertEqual(_md5(self.dest / "data.bin"), _md5(self.root / "data.bin"))
        self.assert_safe_and_detailed(text)

    def test_upload_log_has_the_protocol_and_no_password(self):
        job = self.manager.add_upload(str(self.source), self.remote("up.bin"), False)
        text = self.run_job(job)
        self.assertEqual(_md5(self.root / "up.bin"), _md5(self.source))
        self.assert_safe_and_detailed(text)

    def remote(self, name: str) -> str:
        return f"/{name}"


class FtpVerboseLiveTest(_VerboseCases, unittest.TestCase):
    def setUp(self) -> None:
        _need_ftp(self)
        super().setUp()

    def test_ftp_commands_are_in_the_log(self):
        job = self.manager.add("data.bin", "/data.bin", False, str(self.dest))
        text = self.run_job(job)
        for line in (f"---> USER {USER}", "---> PASV", "---> RETR data.bin"):
            with self.subTest(line=line):
                self.assertIn(line, text)


class _FtpsVerbose(_VerboseCases):
    tls = "explicit"

    def setUp(self) -> None:
        _need_tls(self)
        super().setUp()

    def start_server(self) -> int:
        pem, der = _make_cert(self.tmp, "server")
        self.enterContext(mock.patch.object(jobs.certs, "pinned", return_value=der))
        server = _Server(self.root, self.tmp, perm=WRITE, tls=self.tls, certfile=pem)
        self.addCleanup(server.stop)
        return server.port


class ExplicitFtpsVerboseLiveTest(_FtpsVerbose, unittest.TestCase):
    protocol = "ftps"


class ImplicitFtpsVerboseLiveTest(_FtpsVerbose, unittest.TestCase):
    protocol = "ftps-implicit"
    tls = "implicit"


try:
    import asyncssh
    asyncssh.generate_private_key("ssh-ed25519")
except Exception:  # noqa: BLE001 - no server side here: skip, don't fail
    asyncssh = None


class SftpPasswordVerboseLiveTest(_VerboseCases, unittest.TestCase):
    """asyncssh's server with password sign-in; lftp answers ssh's prompt."""

    protocol = "sftp"
    password = "Sftp-pa,ss w0rd!"
    sent_password_line = "Password:XXXX"      # lftp hides it itself

    def setUp(self) -> None:
        if lftp.LFTP is None:
            self.skipTest("lftp is not installed")
        if asyncssh is None:
            self.skipTest("asyncssh's server side isn't available")
        if not shutil.which("ssh"):
            self.skipTest("ssh is not installed (openssh)")
        super().setUp()

    def start_server(self) -> int:
        root, password = str(self.root), self.password
        host_key = asyncssh.generate_private_key("ssh-ed25519")

        class Server(asyncssh.SSHServer):
            def begin_auth(self, username):
                return True

            def password_auth_supported(self):
                return True

            def validate_password(self, username, given):
                return username == USER and given == password

        class Files(asyncssh.SFTPServer):
            def __init__(self, chan):
                super().__init__(chan, chroot=root)

        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        server = loop.run_until_complete(asyncssh.create_server(
            Server, "127.0.0.1", 0, server_host_keys=[host_key], sftp_factory=Files))
        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()

        def stop():
            async def close_server():
                server.close()
                await server.wait_closed()
            try:
                asyncio.run_coroutine_threadsafe(close_server(), loop).result(timeout=5)
            finally:
                loop.call_soon_threadsafe(loop.stop)
                thread.join(5)
        self.addCleanup(stop)
        port = server.sockets[0].getsockname()[1]
        known = self.tmp / "known_hosts"
        known.write_text(f"[127.0.0.1]:{port} {host_key.export_public_key().decode().strip()}\n")
        # The app's ssh command, with its own settings and known_hosts and no
        # key or agent: nothing in ~/.ssh is read, the password is the way in.
        self.enterContext(mock.patch.object(lftp, "SSH_COMMAND", (
            "ssh -F /dev/null -a -x -o Compression=no -o StrictHostKeyChecking=yes"
            f" -o UpdateHostKeys=no -o UserKnownHostsFile={shlex.quote(str(known))}"
            " -o GlobalKnownHostsFile=/dev/null -o PermitLocalCommand=no"
            " -o IdentitiesOnly=yes -o IdentityAgent=none -o PubkeyAuthentication=no")))
        return port

    def remote(self, name: str) -> str:
        return f"/{name}"


if __name__ == "__main__":
    unittest.main()
