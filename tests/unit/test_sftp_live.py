"""SftpBackend against a real SSH server on 127.0.0.1: asyncssh's own server
side, in this process, serving a temporary folder.

The backend runs as it does in the app: its own event loop thread, real Qt
signals, real asyncssh client.  The server answers exec requests by running
the command with /bin/sh in the temporary home folder (so the backend's
`find` commands run for real), or refuses them like a server that only
allows SFTP.  Hermetic: HOME points at a temporary folder for the whole
test (asyncssh looks for keys and its config there), SSH_AUTH_SOCK is
removed, known_hosts is a temporary file (hostkey.KNOWN_HOSTS), and only
127.0.0.1 is used.  Skips itself when asyncssh's server side can't run.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication

from ftptus import hostkey
from ftptus import sftp as sftp_mod
from ftptus.config import Settings
from ftptus.messages import friendly_connect_error
from ftptus.sftp import SftpBackend
from tests.unit import takes_undecodable_names

try:
    import asyncssh
    asyncssh.generate_private_key("ssh-ed25519")
except Exception as exc:  # noqa: BLE001 - no server side here: skip, don't fail
    asyncssh = None
    SKIP_REASON = f"asyncssh's server side can't run here: {exc}"
else:
    SKIP_REASON = ""

APP = QCoreApplication.instance() or QCoreApplication([])
USER, PASSWORD = "user", "correct horse"
HOST = "127.0.0.1"


def gnu_find() -> bool:
    path = shutil.which("find", path="/usr/bin:/bin")
    if not path:
        return False
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return "GNU" in out.stdout


GNU_FIND = gnu_find()

# Names a hostile tree holds on disk (none may reach the browser) and the
# ones a hostile server adds to a listing that no filesystem would allow.
HOSTILE_ON_DISK = ["esc\x1b[31m.txt", "bell\x07", "nl\nname", "tab\tname", "rtl‮gpj.exe"]
HOSTILE_FROM_SERVER = [b"..", b"a/b", b"/etc", b"x\nevil", b"esc\x1b[2J"]
LONG_NAME = "L" * 255


class LiveServer:
    """An SSH server on 127.0.0.1 in its own thread.

    exec_mode: "shell" runs exec requests with /bin/sh in the home folder;
    "silent" answers with nothing and exit status 0 (a forced sftp-server);
    "deny" prints a refusal and exits 1 (a restricted account).
    """

    def __init__(self, home: Path, client_public_key: str) -> None:
        self.home = home
        self.base = os.fsencode(os.path.realpath(home.parent))
        self.home_b = os.fsencode(os.path.realpath(home))
        self.exec_mode = "shell"
        self.commands: list[str] = []
        self.auth_delays: list[float] = []
        self.conns: set = set()
        self.host_key = asyncssh.generate_private_key("ssh-ed25519")
        self.authorized = asyncssh.import_authorized_keys(client_public_key)
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, name="ssh-server",
                                        daemon=True)
        self._thread.start()
        self.acceptor = self.call(self._listen())
        self.port = self.acceptor.sockets[0].getsockname()[1]

    def call(self, coro, timeout=10):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    async def _listen(self):
        live = self

        class Server(asyncssh.SSHServer):
            def connection_made(self, conn):
                self.conn = conn
                live.conns.add(conn)

            def connection_lost(self, exc):
                live.conns.discard(self.conn)

            def begin_auth(self, username):
                return True

            def password_auth_supported(self):
                return True

            async def validate_password(self, username, password):
                if live.auth_delays:
                    await asyncio.sleep(live.auth_delays.pop(0))
                return username == USER and password == PASSWORD

        class Files(asyncssh.SFTPServer):
            """The real filesystem, relative paths in the home folder, and
            nothing outside the test's own temporary folder."""

            def map_path(self, path: bytes) -> bytes:
                full = os.path.normpath(path if path.startswith(b"/")
                                        else os.path.join(live.home_b, path))
                if full != live.base and not full.startswith(live.base + b"/"):
                    raise asyncssh.SFTPPermissionDenied("outside the test folder")
                return full

            async def scandir(self, path):
                async for name in super().scandir(path):
                    yield name
                if os.path.basename(path) == b"hostile-server":
                    for raw in HOSTILE_FROM_SERVER:
                        yield asyncssh.SFTPName(raw, attrs=asyncssh.SFTPAttrs(
                            permissions=0o100644, size=1, mtime=1_700_000_000))

        return await asyncssh.listen(
            HOST, 0, server_host_keys=[self.host_key], server_factory=Server,
            authorized_client_keys=self.authorized, sftp_factory=Files,
            process_factory=self._process, encoding=None, allow_scp=False)

    async def _process(self, process):
        command = process.command
        self.commands.append(command or "")
        if command is None or self.exec_mode == "silent":
            process.exit(0)
            return
        if self.exec_mode == "deny":
            process.stderr.write(b"This service allows sftp connections only.\n")
            process.exit(1)
            return
        env = {"HOME": os.fsdecode(self.home_b), "PATH": "/usr/bin:/bin"}
        proc = await asyncio.create_subprocess_exec(
            "/bin/sh", "-c", command, cwd=self.home_b, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)

        async def into():
            try:
                while data := await process.stdin.read(65536):
                    proc.stdin.write(data)
                    await proc.stdin.drain()
            except Exception:  # noqa: BLE001 - the client went away
                pass
            finally:
                proc.stdin.close()

        async def out():
            while data := await proc.stdout.read(65536):
                process.stdout.write(data)
                await process.stdout.drain()
        try:
            await asyncio.gather(into(), out())
            process.exit(await proc.wait())
        except Exception:  # noqa: BLE001 - the client closed the channel early
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            process.close()

    def drop_connections(self) -> None:
        async def drop():
            for conn in list(self.conns):
                conn.abort()
        self.call(drop())

    def stop(self) -> None:
        async def close():
            self.acceptor.close()
            for conn in list(self.conns):
                conn.abort()
            await asyncio.sleep(0.05)
        try:
            self.call(close())
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self._thread.join(5)
            self.loop.close()


def wait_for(events: list, predicate, timeout: float = 15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        for event in list(events):
            if predicate(event):
                return event
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting; events so far: {events!r}")


def settle(seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        time.sleep(0.01)


def first(*kinds):
    return lambda event: event[0] in kinds


@unittest.skipIf(asyncssh is None, SKIP_REASON)
class LiveSftpTest(unittest.TestCase):
    def setUp(self):
        # The hostile names are logged as left out on every listing; keep
        # that off the test output (assertLogs still sees it).
        quiet = logging.NullHandler()
        logging.getLogger("ftptus.sftp").addHandler(quiet)
        self.addCleanup(logging.getLogger("ftptus.sftp").removeHandler, quiet)
        # macOS's own temporary folder (/var/folders/…) is long enough that the
        # messages shorten it; /tmp keeps the server's paths short there too.
        tmp = tempfile.TemporaryDirectory(dir="/tmp" if sys.platform == "darwin" else None)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        # Everything asyncssh or the app might read from "home" is in here.
        self.user_home = self.tmp / "client-home"
        (self.user_home / ".ssh").mkdir(parents=True, mode=0o700)
        env = mock.patch.dict(os.environ, {"HOME": str(self.user_home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("SSH_AUTH_SOCK", None)
        self.known_hosts = self.user_home / ".ssh" / "known_hosts"
        patcher = mock.patch.object(hostkey, "KNOWN_HOSTS", self.known_hosts)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.client_key = asyncssh.generate_private_key("ssh-ed25519")
        self.home = self.tmp / "server" / "home" / "user"
        self.make_tree()
        self.server = LiveServer(self.home, self.client_key.export_public_key().decode())
        self.addCleanup(self.server.stop)
        self.trust_server()

        self.events: list[tuple] = []
        self.backend = self.new_backend(self.events)

    # ---- helpers -------------------------------------------------------
    def make_tree(self):
        home = self.home
        (home / "data" / "sub").mkdir(parents=True)
        (home / "data" / "a.bin").write_bytes(b"x" * 1000)
        (home / "data" / "sub" / "b.bin").write_bytes(b"y" * 2345)
        (home / "readme.txt").write_bytes(b"hello")
        (home / LONG_NAME).write_bytes(b"long")
        for name in HOSTILE_ON_DISK:
            (home / name).write_bytes(b"!")
        (home / "data" / "bad\x1bdir").mkdir()
        (home / "data" / "bad\x1bdir" / "hidden.bin").write_bytes(b"h" * 999)
        (home / "data" / "evil‮gpj.exe").write_bytes(b"e" * 77)
        if takes_undecodable_names(home):                     # APFS refuses them
            os.mkdir(os.fsencode(home) + b"/\xff\xfe.bin")   # not UTF-8
        os.symlink("data", home / "link_to_data")
        os.symlink("readme.txt", home / "link_to_readme")
        os.symlink("nowhere", home / "broken")
        (home / "hostile-server").mkdir()
        (home / "hostile-server" / "fine.txt").write_bytes(b"ok")
        big = home / "big"
        big.mkdir()
        for i in range(5000):
            (big / f"file{i:05d}.bin").touch()

    def trust_server(self, key=None):
        key = key or self.server.host_key
        line = f"[{HOST}]:{self.server.port} {key.export_public_key().decode().strip()}\n"
        self.known_hosts.write_text(line)

    def use_client_key(self):
        path = self.user_home / ".ssh" / "id_ed25519"
        self.client_key.write_private_key(str(path))
        path.chmod(0o600)

    def new_backend(self, events):
        b = SftpBackend()
        self.addCleanup(b.shutdown)
        b.connected.connect(lambda mode: events.append(("connected", mode, b.root_path)))
        b.connect_failed.connect(lambda kind, msg: events.append(("failed", kind, msg)))
        b.disconnected.connect(lambda: events.append(("disconnected",)))
        b.listing_ready.connect(lambda listing: events.append(("listing", listing)))
        b.listing_failed.connect(lambda path, msg: events.append(("listing_failed", path, msg)))
        b.size_ready.connect(lambda path, n: events.append(("size", path, n)))
        b.size_failed.connect(lambda path, msg: events.append(("size_failed", path, msg)))
        b.connection_lost.connect(lambda msg: events.append(("lost", msg)))
        b.file_op_done.connect(lambda op, paths, msg: events.append(("op", op, paths, msg)))
        return b

    def settings(self, **kw) -> Settings:
        return Settings(protocol="sftp", host=HOST, port=self.server.port, user=USER, **kw)

    def connect(self, password=PASSWORD, **kw):
        del self.events[:]
        self.backend.connect(self.settings(**kw), password)
        return wait_for(self.events, first("connected", "failed"))

    def listing(self, path, refresh=True):
        del self.events[:]
        self.backend.list_dir(path, refresh)
        event = wait_for(self.events, first("listing", "listing_failed"))
        self.assertEqual(event[0], "listing", event)
        return event[1]

    def entries(self, listing):
        return [(e.name, e.path, e.is_dir, e.is_link, e.size, e.mtime) for e in listing.entries]

    @property
    def home_path(self) -> str:
        return os.path.realpath(self.home)

    def check_home(self, listing):
        names = {e.name: e for e in listing.entries}
        self.assertEqual(set(names), {"data", "readme.txt", LONG_NAME, "link_to_data",
                                      "link_to_readme", "broken", "hostile-server", "big"})
        self.assertTrue(names["data"].is_dir and not names["data"].is_link)
        self.assertTrue(names["link_to_data"].is_dir and names["link_to_data"].is_link)
        self.assertEqual((names["link_to_readme"].is_dir, names["link_to_readme"].is_link,
                          names["link_to_readme"].size), (False, True, 5))
        self.assertEqual((names["broken"].is_dir, names["broken"].is_link), (False, True))
        self.assertEqual(names["readme.txt"].size, 5)
        self.assertGreater(names["readme.txt"].mtime, 1e9)
        for e in listing.entries:
            self.assertEqual(e.path, f"{listing.path}/{e.name}")

    # ---- signing in --------------------------------------------------------
    def test_password_sign_in_and_the_fast_first_listing(self):
        event = self.connect()
        self.assertEqual(event, ("connected", "Connected via password", self.home_path))
        listing = self.backend.cached(self.home_path)
        self.assertIsNotNone(listing)                     # listed while connecting
        self.check_home(listing)
        if GNU_FIND:
            self.assertTrue(any("find -L" in c for c in self.server.commands))

    def test_key_sign_in(self):
        self.use_client_key()
        self.assertEqual(self.connect(password=None)[:2], ("connected", "Connected via key"))

    def test_refused_sign_ins_are_auth_failures(self):
        self.assertEqual(self.connect(password="wrong")[:2], ("failed", "auth"))
        self.assertEqual(self.connect(password=None)[:2], ("failed", "auth"))   # no key at all
        self.assertFalse(self.backend.is_connected)

    # ---- was a key offered? (the window says "didn't accept the key" only then)
    def use_stranger_key(self, path=None):
        """A key on this computer that the server doesn't know."""
        path = path or self.user_home / ".ssh" / "id_ed25519"
        asyncssh.generate_private_key("ssh-ed25519").write_private_key(str(path))
        path.chmod(0o600)
        return path

    def test_no_key_on_this_computer_offers_none(self):
        self.backend.offered_keys = True            # a plain bool; each connect starts afresh
        self.assertEqual(self.connect(password=None)[:2], ("failed", "auth"))
        self.assertFalse(self.backend.offered_keys)

    def test_a_key_the_server_turns_down_was_offered(self):
        self.use_stranger_key()
        self.assertEqual(self.connect(password=None)[:2], ("failed", "auth"))
        self.assertTrue(self.backend.offered_keys)
        # A password sign-in tries no key at all, even with one on this computer.
        self.assertEqual(self.connect(password="wrong")[:2], ("failed", "auth"))
        self.assertFalse(self.backend.offered_keys)

    def test_an_accepted_key_was_offered_and_each_connect_starts_afresh(self):
        self.use_client_key()
        self.assertEqual(self.connect(password=None)[:2], ("connected", "Connected via key"))
        self.assertTrue(self.backend.offered_keys)
        self.assertEqual(self.connect()[:2], ("connected", "Connected via password"))
        self.assertFalse(self.backend.offered_keys)

    @unittest.skipUnless(shutil.which("ssh-agent") and shutil.which("ssh-add"),
                         "ssh-agent isn't installed")
    def test_an_agent_identity_counts_as_a_key(self):
        sock = self.tmp / "agent.sock"
        agent = subprocess.Popen(["ssh-agent", "-D", "-a", str(sock)],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(agent.wait, 5)
        self.addCleanup(agent.terminate)
        end = time.monotonic() + 10
        while not sock.exists() and time.monotonic() < end:
            time.sleep(0.02)
        os.environ["SSH_AUTH_SOCK"] = str(sock)          # undone with HOME at cleanup
        key = self.use_stranger_key(self.tmp / "agent-key")
        subprocess.run(["ssh-add", "-q", str(key)], check=True, timeout=10,
                       env={"SSH_AUTH_SOCK": str(sock), "PATH": os.environ.get("PATH", "")},
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        key.unlink()                                       # only the agent has it now
        self.assertEqual(self.connect(password=None)[:2], ("failed", "auth"))
        self.assertTrue(self.backend.offered_keys)

    def test_host_keys_are_checked_against_known_hosts(self):
        self.trust_server(asyncssh.generate_private_key("ssh-ed25519"))     # someone else's key
        event = self.connect()
        self.assertEqual(event[:2], ("failed", "hostkey"))
        self.assertEqual(friendly_connect_error(*event[1:])[0],
                         "The server's identity couldn't be confirmed")
        self.known_hosts.unlink()
        event = self.connect()
        self.assertEqual(event[:2], ("failed", "hostkey"))
        self.assertIn("does not exist", event[2])
        self.trust_server()
        self.assertEqual(self.connect()[0], "connected")

    # ---- listings --------------------------------------------------------
    def test_exec_and_sftp_listings_are_the_same(self):
        self.connect()
        by_command = self.backend.cached(self.home_path)
        with self.assertLogs("ftptus.sftp", "WARNING"):        # the unsafe names
            by_sftp = self.listing(self.home_path)
        self.assertEqual(self.entries(by_command), self.entries(by_sftp))
        self.check_home(by_sftp)

    def test_without_exec_the_start_folder_comes_from_sftp(self):
        for mode in ("silent", "deny"):
            self.server.exec_mode = mode
            with self.subTest(mode=mode):
                self.assertEqual(self.connect()[0], "connected")
                self.check_home(self.backend.cached(self.home_path))
                self.assertEqual(self.connect(remote_root="data")[2], f"{self.home_path}/data")
                self.assertEqual(
                    {e.name for e in self.backend.cached(f"{self.home_path}/data").entries},
                    {"a.bin", "sub"})

    def test_relative_and_absolute_start_folders(self):
        for mode in ("shell", "deny"):
            self.server.exec_mode = mode
            with self.subTest(mode=mode):
                event = self.connect(remote_root="data/")
                self.assertEqual(event[2], f"{self.home_path}/data")
                listing = self.backend.cached(f"{self.home_path}/data")
                self.assertEqual({e.path for e in listing.entries},
                                 {f"{self.home_path}/data/a.bin", f"{self.home_path}/data/sub"})
                self.assertEqual(self.connect(remote_root="~/data")[2], f"{self.home_path}/data")
                absolute = f"{self.home_path}/data/sub"
                self.assertEqual(self.connect(remote_root=absolute)[2], absolute)
                event = self.connect(remote_root="missing")
                self.assertEqual(event[:2], ("failed", "other"))
                self.assertIn("isn't there", event[2])
                event = self.connect(remote_root="../../etc")
                self.assertEqual(event[:2], ("failed", "other"))
                self.assertIn("can't use", event[2])

    def test_hostile_names_are_left_out(self):
        self.connect()
        with self.assertLogs("ftptus.sftp", "WARNING"):
            listing = self.listing(f"{self.home_path}/hostile-server")
        self.assertEqual([e.name for e in listing.entries], ["fine.txt"])
        self.assertIn(LONG_NAME, [e.name for e in self.listing(self.home_path).entries])

    def test_a_big_folder(self):
        self.connect()
        listing = self.listing(f"{self.home_path}/big")
        self.assertEqual(len(listing.entries), 5000)
        self.assertFalse(listing.truncated)
        self.assertEqual(listing.entries[0].name, "file00000.bin")
        if GNU_FIND:
            event = self.connect(remote_root="big")
            first_listing = self.backend.cached(event[2])
            self.assertEqual(self.entries(first_listing), self.entries(listing))

    def test_symlinks(self):
        self.connect()
        with self.assertLogs("ftptus.sftp", "WARNING"):
            listing = self.listing(self.home_path)
        names = {e.name: e for e in listing.entries}
        inside = self.listing(names["link_to_data"].path)
        self.assertEqual({e.name for e in inside.entries}, {"a.bin", "sub"})

    # ---- folder sizes ------------------------------------------------------
    def test_sizes(self):
        expected = {f"{self.home_path}/data": 1000 + 2345,          # not the unsafe names
                    f"{self.home_path}/link_to_data": 1000 + 2345,  # a ticked link is followed
                    f"{self.home_path}/readme.txt": 5,
                    f"{self.home_path}/big": 0}
        for mode in ("shell", "deny"):
            self.server.exec_mode = mode
            self.connect()
            del self.events[:]
            self.server.commands.clear()
            with self.subTest(mode=mode), self.assertLogs("ftptus.sftp", "WARNING"):
                for path in expected:
                    self.backend.recursive_size(path)
                for _ in expected:
                    wait_for(self.events, first("size", "size_failed"))
                settle(0.2)
                got = {e[1]: e[2] for e in self.events if e[0] in ("size", "size_failed")}
                self.assertEqual(got, expected)
                if mode == "shell" and GNU_FIND:
                    self.assertEqual(len([c for c in self.server.commands if "xargs" in c]), 1)

    def test_size_of_a_missing_path(self):
        self.connect()
        del self.events[:]
        self.backend.recursive_size(f"{self.home_path}/gone")
        event = wait_for(self.events, first("size", "size_failed"))
        self.assertEqual(event[0], "size_failed")
        self.assertIn("SFTPNoSuchFile", event[2])

    # ---- new folder, rename, delete -------------------------------------------
    def op(self, call, *args):
        """Run one change and return (op, paths, message)."""
        del self.events[:]
        getattr(self.backend, call)(*args)
        return wait_for(self.events, first("op"))[1:]

    def make_doomed(self):
        """A tree to delete: hostile names, a name that isn't UTF-8, nested
        folders, and links pointing outside it (whose targets must survive)."""
        outside = self.tmp / "server" / "outside"
        (outside / "precious-dir").mkdir(parents=True)
        (outside / "precious.txt").write_bytes(b"keep me")
        (outside / "precious-dir" / "inner.txt").write_bytes(b"keep me too")
        doomed = self.home / "doomed"
        (doomed / "sub" / "deeper").mkdir(parents=True)
        (doomed / "sub" / "deeper" / "c.bin").write_bytes(b"c" * 10)
        (doomed / "a.bin").write_bytes(b"a")
        for name in HOSTILE_ON_DISK:
            (doomed / name).write_bytes(b"!")
            (doomed / "sub" / name).mkdir()
            (doomed / "sub" / name / "x").write_bytes(b"x")
        if takes_undecodable_names(doomed):                   # APFS refuses them
            with open(os.fsencode(doomed) + b"/\xff\xfe-not-utf8.bin", "wb") as fh:
                fh.write(b"?")
        os.symlink(outside / "precious.txt", doomed / "link-to-file")
        os.symlink(outside / "precious-dir", doomed / "sub" / "link-to-dir")
        os.symlink("nowhere", doomed / "broken")
        return doomed, outside

    def test_make_folder(self):
        self.connect()
        home = self.home_path
        self.listing(home)
        self.assertIsNotNone(self.backend.cached(home))
        self.assertEqual(self.op("make_folder", f"{home}/New folder"),
                         ("mkdir", [f"{home}/New folder"], ""))
        self.assertTrue((self.home / "New folder").is_dir())
        self.assertIsNone(self.backend.cached(home))        # the folder changed: listed again
        self.assertIn("New folder", {e.name for e in self.listing(home).entries})
        op, _, message = self.op("make_folder", f"{home}/New folder")
        self.assertEqual(message, f"There's already something called “New folder” in {home}.")
        op, _, message = self.op("make_folder", f"{home}/readme.txt")
        self.assertIn("already something called “readme.txt”", message)
        self.assertEqual((self.home / "readme.txt").read_bytes(), b"hello")
        _, _, message = self.op("make_folder", f"{home}/broken")      # a dangling link
        self.assertIn("already something called “broken”", message)
        _, _, message = self.op("make_folder", f"{home}/missing/inside")
        self.assertIn("isn't on the server any more", message)
        _, _, message = self.op("make_folder", "/")
        self.assertIn("can't be changed", message)
        _, _, message = self.op("make_folder", f"{home}/bad\nname")
        self.assertIn("can't use", message)
        self.assertFalse(any("bad" in p.name for p in self.home.iterdir()))

    def test_rename_a_file_and_a_folder(self):
        self.connect()
        home = self.home_path
        self.assertEqual(self.op("rename", f"{home}/readme.txt", "read me.md"),
                         ("rename", [f"{home}/readme.txt", f"{home}/read me.md"], ""))
        self.assertEqual((self.home / "read me.md").read_bytes(), b"hello")
        self.assertFalse((self.home / "readme.txt").exists())
        self.listing(f"{home}/data")
        self.assertEqual(self.op("rename", f"{home}/data", "Data 2")[2], "")
        self.assertTrue((self.home / "Data 2" / "sub" / "b.bin").is_file())
        self.assertIsNone(self.backend.cached(f"{home}/data"))      # gone: forgotten
        # nothing is ever replaced, a dangling link's name included
        (self.home / "other.txt").write_bytes(b"other")
        message = self.op("rename", f"{home}/other.txt", "read me.md")[2]
        self.assertEqual(message, f"There's already something called “read me.md” in {home}.")
        message = self.op("rename", f"{home}/other.txt", "broken")[2]
        self.assertIn("already something called “broken”", message)
        message = self.op("rename", f"{home}/other.txt", "Data 2")[2]
        self.assertIn("already something called “Data 2”", message)
        self.assertEqual((self.home / "other.txt").read_bytes(), b"other")
        self.assertEqual((self.home / "read me.md").read_bytes(), b"hello")
        self.assertTrue(os.path.islink(self.home / "broken"))
        # only the case changes: allowed where the server tells names apart by case
        self.assertEqual(self.op("rename", f"{home}/other.txt", "Other.txt")[2], "")
        self.assertTrue((self.home / "Other.txt").is_file())
        # things that can't be done
        self.assertIn("isn't on the server any more",
                      self.op("rename", f"{home}/gone.txt", "x.txt")[2])
        self.assertIn("can't contain “/”", self.op("rename", f"{home}/Other.txt", "a/b")[2])
        self.assertIn("“.” or “..”", self.op("rename", f"{home}/Other.txt", "..")[2])
        self.assertIn("hidden characters", self.op("rename", f"{home}/Other.txt", "a\tb")[2])
        self.assertIn("can't be changed", self.op("rename", "/", "x")[2])
        self.assertEqual(self.op("rename", f"{home}/Other.txt", "Other.txt")[2], "")  # unchanged
        self.assertTrue((self.home / "Other.txt").is_file())

    def test_delete_a_tree_with_hostile_names_and_links_outside_it(self):
        doomed, outside = self.make_doomed()
        self.connect()
        home = self.home_path
        self.listing(home)
        self.listing(f"{home}/doomed")
        self.assertEqual(self.op("delete", [f"{home}/doomed"]),
                         ("delete", [f"{home}/doomed"], ""))
        self.assertFalse(os.path.lexists(doomed))
        self.assertEqual((outside / "precious.txt").read_bytes(), b"keep me")      # not followed
        self.assertEqual((outside / "precious-dir" / "inner.txt").read_bytes(), b"keep me too")
        self.assertIsNone(self.backend.cached(home))
        self.assertIsNone(self.backend.cached(f"{home}/doomed"))

    def test_delete_files_links_and_several_at_once(self):
        doomed, outside = self.make_doomed()
        self.connect()
        home = self.home_path
        # a link to a folder outside: the link goes, never what is in its target
        self.assertEqual(self.op("delete", [f"{home}/doomed/sub/link-to-dir"])[2], "")
        self.assertFalse(os.path.lexists(doomed / "sub" / "link-to-dir"))
        self.assertTrue((outside / "precious-dir" / "inner.txt").is_file())
        # a folder and something inside it, and a file: the folder covers what's in it
        paths = [f"{home}/doomed/sub", f"{home}/doomed/sub/deeper/c.bin", f"{home}/readme.txt"]
        self.assertEqual(self.op("delete", paths), ("delete", paths, ""))
        self.assertFalse(os.path.lexists(doomed / "sub"))
        self.assertFalse((self.home / "readme.txt").exists())
        self.assertTrue((doomed / "a.bin").exists())
        self.assertEqual(self.op("delete", [f"{home}/link_to_data"])[2], "")
        self.assertTrue((self.home / "data" / "a.bin").is_file())      # the link's target stays

    def test_delete_refuses_what_it_must_not_touch(self):
        self.connect()
        home = self.home_path
        for paths, words in ((["/"], "can't be changed"), (["relative/path"], "can't use"),
                             ([f"{home}/bad\x1bname"], "can't use"),
                             ([f"{home}/gone"], "isn't on the server any more")):
            with self.subTest(paths=paths):
                op, got, message = self.op("delete", paths)
                self.assertEqual((op, got), ("delete", paths))
                self.assertIn(words, message)
        self.assertTrue((self.home / "data" / "a.bin").is_file())

    def test_delete_caps_stop_before_anything_goes(self):
        doomed, _ = self.make_doomed()
        self.connect()
        home = self.home_path
        with mock.patch.object(sftp_mod.ops, "DELETE_MAX_ITEMS", 5):
            message = self.op("delete", [f"{home}/doomed"])[2]
        self.assertEqual(message, "“doomed” holds more than 5 items: too many to delete from "
                                  "here. Nothing was deleted.")
        with mock.patch.object(sftp_mod.ops, "DELETE_MAX_ITEMS", 4000):
            message = self.op("delete", [f"{home}/big"])[2]
        self.assertIn("more than 4,000 items", message)
        with mock.patch.object(sftp_mod.ops, "DELETE_LOOK_TIME", 0):
            message = self.op("delete", [f"{home}/doomed"])[2]
        self.assertEqual(message, "Looking through “doomed” took longer than 1 minute, so "
                                  "nothing was deleted.")
        with mock.patch.object(sftp_mod.ops, "DELETE_TIME_LIMIT", 0):
            message = self.op("delete", [f"{home}/doomed"])[2]
        self.assertIn("Deleting took longer than 1 minute, so it stopped. Nothing was deleted.",
                      message)
        self.assertTrue((doomed / "a.bin").exists())
        self.assertTrue((doomed / "sub" / "deeper" / "c.bin").exists())
        self.assertEqual(len(list((self.home / "big").iterdir())), 5000)

    @unittest.skipIf(os.geteuid() == 0, "root may delete anything")
    def test_delete_stops_at_the_first_error_and_says_what_went(self):
        doomed, _ = self.make_doomed()
        doomed.chmod(0o555)                 # what is in sub can go, sub itself can't
        self.addCleanup(doomed.chmod, 0o755)
        self.connect()
        home = self.home_path
        paths = [f"{home}/readme.txt", f"{home}/doomed", f"{home}/data"]
        op, got, message = self.op("delete", paths)
        self.assertEqual((op, got), ("delete", paths))
        self.assertEqual(message, "Couldn't delete “doomed/sub”: the server didn't allow it. "
                                  "1 of the 3 items and part of “doomed” were deleted; the rest "
                                  "is still on the server.")
        self.assertFalse((self.home / "readme.txt").exists())
        self.assertEqual(list((doomed / "sub").iterdir()), [])
        self.assertTrue((doomed / "a.bin").exists())
        self.assertTrue((self.home / "data" / "a.bin").exists())      # after the error: untouched
        # nothing at all deleted: said so
        message = self.op("delete", [f"{home}/doomed/a.bin"])[2]
        self.assertEqual(message, "Couldn't delete “a.bin”: the server didn't allow it. "
                                  "Nothing was deleted.")

    # ---- connections ---------------------------------------------------------
    def test_overlapping_connects_keep_one_connection(self):
        self.server.auth_delays = [0.6, 0.0]        # the first is slow to sign in
        self.backend.connect(self.settings(), PASSWORD)
        time.sleep(0.2)
        self.backend.connect(self.settings(), PASSWORD)
        wait_for(self.events, first("connected", "failed"))
        settle(1.0)
        self.assertEqual([e[0] for e in self.events], ["connected"])
        self.assertEqual(len(self.server.conns), 1)       # the slower one was closed
        self.assertEqual(len(self.listing(self.home_path).entries), 8)

    def test_connection_lost_and_disconnect(self):
        self.connect()
        del self.events[:]
        self.server.drop_connections()
        event = wait_for(self.events, first("lost"))
        self.assertEqual(event[0], "lost")
        self.assertFalse(self.backend.is_connected)
        self.assertEqual(self.connect()[0], "connected")
        del self.events[:]
        self.backend.disconnect()
        self.assertFalse(self.backend.is_connected)
        wait_for(self.events, first("disconnected"))
        settle(0.3)
        self.assertEqual(self.events, [("disconnected",)])   # not reported as lost
        self.assertEqual(len(self.server.conns), 0)


if __name__ == "__main__":
    unittest.main()
