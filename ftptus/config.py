"""Persistent settings, stored as JSON in the app's config folder
(paths.SETTINGS_FILE)."""
from __future__ import annotations

import json
import logging
import os
import re
import typing
import uuid
from dataclasses import MISSING, asdict, dataclass, field, fields

from .paths import DEFAULT_STAGING, SETTINGS_FILE, default_downloads_dir, ensure_dirs, write_private_file

log = logging.getLogger(__name__)

# How the app talks to the server.  The browser uses asyncssh for SFTP and
# ftplib for the FTP kinds; transfers always go through lftp.
#   sftp           SSH File Transfer Protocol (port 22): key or password
#   ftps           FTP secured with explicit TLS ("AUTH TLS", port 21)
#   ftps-implicit  FTP over implicit TLS (port 990), for older servers
#   ftp            plain FTP (port 21): nothing is encrypted, not even the password
PROTOCOLS = ("sftp", "ftps", "ftps-implicit", "ftp")
DEFAULT_PORTS = {"sftp": 22, "ftps": 21, "ftps-implicit": 990, "ftp": 21}
PROTOCOL_LABELS = {
    "sftp": "SFTP",
    "ftps": "FTPS",
    "ftps-implicit": "FTPS (implicit TLS)",
    "ftp": "FTP",
}

# The app's colours: follow the desktop's theme, or always light, or always dark.
THEMES = ("system", "light", "dark")
AUTH_MODES = ("key", "password")

# Sane ranges for the numbers in the settings file (the Settings dialog
# offers less; a hand-edited or damaged file can say anything).
LIMITS = {
    "concurrent_jobs": (1, 16),
    "parallel_files": (1, 16),
    "segments": (1, 64),
}
# The most recent download folders kept (and offered) at once.
MAX_RECENT = 12

# A saved server: the connection fields copied in and out of Settings when
# switching (Settings.use_server), plus an id and an optional name.
SERVER_FIELDS = ("protocol", "host", "port", "user", "auth_mode", "remote_root")
MAX_SERVERS = 100
MAX_SERVER_NAME = 60
_SERVER_ID = re.compile(r"^[a-f0-9]{8,32}$")

# The folder on the server the browser opens in.  Empty means "your home
# folder on the server", which the connection resolves when it signs in.
DEFAULT_REMOTE_ROOT = ""

# Filesystems that cannot take lftp's segmented writes at large offsets without
# stalling (they zero-fill the gap first).  Destinations on these are staged on
# a Linux filesystem and moved afterwards.  Compared in lower case.  "msdos"
# is FAT on a Mac, and "ufsd_ntfs" / "tuxera_ntfs" are the Mac's paid NTFS
# drivers that can write (Paragon, Tuxera: the names their documentation
# gives; not seen here).  The Mac's own "ntfs" can only read.
STAGING_FSTYPES = frozenset({"ntfs3", "ntfs", "ntfs-3g", "fuseblk", "exfat", "vfat", "msdos",
                             "ufsd_ntfs", "tuxera_ntfs"})

# lftp tuning applied per job, so the app does not depend on any rc file
# (lftp is started with --norc, but still reads /etc/lftp.conf).  The
# ssh command lftp runs (sftp:connect-program) is set per job by
# lftp.build_script, because it depends on how the session signed in.
LFTP_SET_LINES = (
    "set sftp:max-packets-in-flight 64",
    "set net:connection-limit 0",
    # No speed limit, per connection or in total, whatever /etc/lftp.conf says.
    "set net:limit-rate 0",
    "set net:limit-total-rate 0",
    "set file:use-fallocate false",
    # Save segmented-download progress every second (lftp's default is 10 s),
    # so Pause, Quit or a crash loses at most a second of transfer on resume.
    "set pget:save-status 1s",
    "set xfer:clobber on",
    "set cmd:interactive false",
    # lftp would otherwise keep its own record of every transfer and folder
    # visited (names included) under ~/.local/share/lftp.
    "set log:enabled/xfer no",
    "set cmd:save-cwd-history no",
    "set cmd:save-rl-history no",
)


@dataclass
class Settings:
    # connection
    protocol: str = "sftp"  # one of PROTOCOLS
    host: str = ""
    user: str = ""
    port: int = 22
    auth_mode: str = "key"  # "key" or "password" (SFTP only; FTP always uses a password)
    remote_root: str = DEFAULT_REMOTE_ROOT
    # Saved servers ({"id", "name", *SERVER_FIELDS}); the fields above are
    # the one in use, a copy of the entry whose id is current_server.
    servers: list[dict] = field(default_factory=list)
    current_server: str = ""

    # transfer tuning
    concurrent_jobs: int = 1
    parallel_files: int = 2
    segments: int = 16

    # destinations
    staging_dir: str = str(DEFAULT_STAGING)
    recent_destinations: list[str] = field(default_factory=list)
    last_destination: str = field(default_factory=lambda: str(default_downloads_dir()))

    # behaviour
    verbose_logging: bool = False
    notifications: bool = True
    password_tip_shown: bool = False

    # ui
    window_geometry: str = ""
    splitter_state: str = ""
    file_columns: str = ""          # the server file list's column widths and sort
    download_columns: str = ""      # the same for the transfers list (downloads and uploads)
    theme: str = "system"           # one of THEMES
    local_folder: str = ""          # the folder open in the "This computer" pane ("" = Downloads)
    local_columns: str = ""         # that pane's column widths and sort
    pane_split: str = ""            # how the window is shared between the two panes
    browser_split: str = ""         # the server pane's folder tree width (BrowserPanel.split_state)
    show_hidden: bool = False       # the server list shows hidden (dot) files
    local_show_hidden: bool = False # the "This computer" list shows hidden files
    show_server_tree: bool = True   # the server pane's folder tree (Show / Hide folders)
    # Whether the person has moved the two splitters themselves: until they
    # do, the window shares itself by need (the server pane wider, an empty
    # Transfers list small), whatever an older version saved above.
    pane_split_moved: bool = False
    splitter_moved: bool = False
    # Start at a set time: waiting transfers don't start before this moment
    # (seconds since the epoch; 0 = no scheduled start).  One-off: cleared
    # once it has passed and the transfers have started.
    scheduled_start: float = 0.0

    # ---- saved servers -------------------------------------------------
    def connection_fields(self) -> dict:
        return {name: getattr(self, name) for name in SERVER_FIELDS}

    def server(self, server_id: str) -> dict | None:
        return next((e for e in self.servers if e.get("id") == server_id), None)

    def find_server(self, fields_: dict) -> dict | None:
        """The saved server with exactly these connection fields, if any."""
        want = {k: fields_.get(k) for k in SERVER_FIELDS}
        return next((e for e in self.servers
                     if {k: e.get(k) for k in SERVER_FIELDS} == want), None)

    def add_server(self, fields_: dict, name: str = "") -> str:
        """Save a server and return its id; an identical one already saved is
        reused (and its id returned) instead of being added twice."""
        existing = self.find_server(fields_)
        if existing is not None:
            return existing["id"]
        entry = {"id": uuid.uuid4().hex[:12], "name": _clean_name(name)}
        entry.update({k: fields_[k] for k in SERVER_FIELDS})
        self.servers.append(entry)
        return entry["id"]

    def use_server(self, server_id: str) -> bool:
        """Make a saved server the one in use (copies its fields in)."""
        entry = self.server(server_id)
        if entry is None:
            return False
        for name in SERVER_FIELDS:
            setattr(self, name, entry[name])
        self.current_server = server_id
        return True

    def sync_current_server(self) -> None:
        """Keep the saved list in step with the connection fields, after the
        connection was set up or changed: update the current entry, or save
        it as a new one (or adopt an identical saved one)."""
        if not self.is_configured:
            return
        entry = self.server(self.current_server)
        if entry is None:
            self.current_server = self.add_server(self.connection_fields())
            return
        twin = self.find_server(self.connection_fields())
        if twin is not None and twin is not entry:
            self.servers.remove(entry)           # changed into one already saved
            self.current_server = twin["id"]
            return
        entry.update(self.connection_fields())

    def update_server(self, server_id: str, fields_: dict) -> None:
        entry = self.server(server_id)
        if entry is not None:
            entry.update({k: fields_[k] for k in SERVER_FIELDS})
            if server_id == self.current_server:
                self.use_server(server_id)

    def rename_server(self, server_id: str, name: str) -> None:
        entry = self.server(server_id)
        if entry is not None:
            entry["name"] = _clean_name(name)

    def remove_server(self, server_id: str) -> dict | None:
        """Forget a saved server; returns its entry.  Removing the one in use
        leaves no server in use (the window then picks another or asks)."""
        entry = self.server(server_id)
        if entry is None:
            return None
        self.servers.remove(entry)
        if server_id == self.current_server:
            self.current_server = ""
            self.host = self.user = self.remote_root = ""
        return entry

    def account_in_use(self, host: str, user: str, port: int) -> bool:
        """Whether a saved server still signs in as this account (so its saved
        password must stay)."""
        return any((e["host"], e["user"], int(e["port"])) == (host, user, int(port))
                   for e in self.servers)

    def _check_servers(self) -> None:
        """Keep only usable saved servers; adopt the old single connection."""
        from .validation import has_control_chars, is_valid_host, is_valid_user
        kept, seen = [], set()
        for entry in self.servers[:MAX_SERVERS]:
            try:
                ok = (isinstance(entry.get("id"), str) and _SERVER_ID.match(entry["id"])
                      and entry["id"] not in seen
                      and entry.get("protocol") in PROTOCOLS
                      and isinstance(entry.get("host"), str) and is_valid_host(entry["host"])
                      and isinstance(entry.get("user"), str) and is_valid_user(entry["user"])
                      and isinstance(entry.get("port"), int) and not isinstance(entry["port"], bool)
                      and 1 <= entry["port"] <= 65535
                      and entry.get("auth_mode") in AUTH_MODES
                      and isinstance(entry.get("remote_root"), str)
                      and not has_control_chars(entry["remote_root"])
                      and isinstance(entry.get("name", ""), str))
            except (AttributeError, TypeError):
                ok = False
            if not ok:
                log.warning("left out an unusable saved server in %s", SETTINGS_FILE)
                continue
            seen.add(entry["id"])
            clean = {"id": entry["id"], "name": _clean_name(entry.get("name", ""))}
            clean.update({k: entry[k] for k in SERVER_FIELDS})
            kept.append(clean)
        self.servers = kept
        if self.server(self.current_server) is None:
            self.current_server = ""
        # Settings from before saved servers (or a current entry that went
        # missing): the connection in use becomes a saved server.
        self.sync_current_server()

    def remember_destination(self, path: str) -> None:
        path = str(path)
        self.last_destination = path
        recents = [p for p in self.recent_destinations if p != path]
        recents.insert(0, path)
        self.recent_destinations = recents[:MAX_RECENT]

    # ---- persistence -------------------------------------------------
    @classmethod
    def load(cls) -> "Settings":
        """The saved settings, or the defaults.

        The file may have been edited by hand, damaged, or written by another
        version, so nothing in it is trusted: a value of the wrong type is
        replaced by the default (with a warning), numbers are kept within
        sane ranges, and a file that can't be read at all is kept as
        settings.json.bad, so the next save doesn't silently replace it.
        """
        try:
            ensure_dirs()
        except OSError as exc:
            log.warning("could not create the app's folders: %s", exc)
        if not SETTINGS_FILE.exists():
            return cls()
        try:
            raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:
            log.warning("could not read %s: %s", SETTINGS_FILE, exc)
            _keep_bad_file()
            return cls()
        if not isinstance(raw, dict):
            log.warning("ignoring %s: not a settings object", SETTINGS_FILE)
            _keep_bad_file()
            return cls()
        settings = cls()
        hints = typing.get_type_hints(cls)
        for f in fields(cls):
            if f.name not in raw:
                continue
            value = _checked_value(f.name, hints[f.name], raw[f.name], getattr(settings, f.name))
            if value is not MISSING:
                setattr(settings, f.name, value)
        settings._check_choices()
        return settings

    def _check_choices(self) -> None:
        """Values that must be one of a few, and numbers within their ranges."""
        if self.protocol not in PROTOCOLS:
            log.warning("unknown protocol %r in %s; using SFTP", self.protocol, SETTINGS_FILE)
            self.protocol = "sftp"
        if self.theme not in THEMES:
            log.warning("unknown theme %r in %s; following the desktop", self.theme, SETTINGS_FILE)
            self.theme = "system"
        if self.auth_mode not in AUTH_MODES:
            log.warning("unknown sign-in method %r in %s; using a key", self.auth_mode, SETTINGS_FILE)
            self.auth_mode = "key"
        for name, (lo, hi) in LIMITS.items():
            value = getattr(self, name)
            if not lo <= value <= hi:
                clamped = min(max(value, lo), hi)
                log.warning("%s %r in %s is out of range; using %d", name, value, SETTINGS_FILE,
                            clamped)
                setattr(self, name, clamped)
        if not 1 <= self.port <= 65535:
            port = DEFAULT_PORTS[self.protocol]
            log.warning("port %r in %s is out of range; using %d", self.port, SETTINGS_FILE, port)
            self.port = port
        if self.scheduled_start < 0:
            self.scheduled_start = 0.0
        if len(self.recent_destinations) > MAX_RECENT:
            self.recent_destinations = self.recent_destinations[:MAX_RECENT]
        self._check_servers()

    def save(self) -> None:
        """Write the settings atomically (owner-only file).  A failure, e.g. a
        full or read-only disk, is logged rather than raised: the settings
        stay in effect for this session."""
        try:
            ensure_dirs()
            write_private_file(SETTINGS_FILE, json.dumps(asdict(self), indent=2))
        except OSError as exc:
            log.warning("could not save settings to %s: %s", SETTINGS_FILE, exc)

    @property
    def is_ftp(self) -> bool:
        """True for the FTP kinds (ftps, ftps-implicit, ftp), False for SFTP."""
        return self.protocol in ("ftps", "ftps-implicit", "ftp")

    @property
    def uses_tls(self) -> bool:
        return self.protocol in ("ftps", "ftps-implicit")

    @property
    def signs_in_anonymously(self) -> bool:
        """An FTP or FTPS server with no sign-in: a guest (anonymous) login,
        never a password prompt."""
        from .validation import is_anonymous
        return self.is_ftp and is_anonymous(self.user)

    @property
    def is_configured(self) -> bool:
        return bool(self.host and self.user)


def _checked_value(name: str, hint, value, default):
    """`value` from the settings file if it has the field's type (a whole
    number may come as a float or a string of digits, e.g. a port), else
    MISSING, after a warning, so the default stays."""
    if hint is bool:
        ok = isinstance(value, bool)
    elif hint is int:
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        elif isinstance(value, str) and value.strip().isdecimal():
            try:
                value = int(value.strip())
            except ValueError:  # more digits than Python permits
                pass
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif hint is float:
        ok = isinstance(value, (int, float)) and not isinstance(value, bool) \
            and value == value and value not in (float("inf"), float("-inf"))
        if ok:
            try:
                value = float(value)
            except OverflowError:
                ok = False
    elif hint is str:
        ok = isinstance(value, str)
    elif typing.get_origin(hint) is list:
        ok = isinstance(value, list)
        if ok:
            item_type = (typing.get_args(hint) or (str,))[0]
            item_type = typing.get_origin(item_type) or item_type
            kept = [item for item in value
                    if isinstance(item, item_type) and (item_type is not str or item)]
            if len(kept) != len(value):
                log.warning("left out %d unusable item(s) of %s in %s",
                            len(value) - len(kept), name, SETTINGS_FILE)
            value = kept
    else:                               # a type this check doesn't know: as before
        ok = True
    if not ok:
        log.warning("%s in %s should be %s, not %r; using the default %r", name, SETTINGS_FILE,
                    getattr(hint, "__name__", hint), value, default)
        return MISSING
    return value


def _keep_bad_file() -> None:
    """Keep a settings file that couldn't be read as settings.json.bad, so
    the next save doesn't silently replace what may still be recoverable."""
    bad = SETTINGS_FILE.with_name(SETTINGS_FILE.name + ".bad")
    try:
        os.replace(SETTINGS_FILE, bad)
    except OSError as exc:
        log.warning("could not keep the unreadable settings as %s: %s", bad, exc)
    else:
        log.warning("kept the unreadable settings as %s; starting with the defaults", bad)


def _clean_name(name) -> str:
    """A saved server's name as the person typed it, minus control
    characters and direction overrides, trimmed and kept short."""
    # Control characters and invisible format characters (direction
    # overrides included) aren't printable: each becomes a space.
    text = "".join(ch if ch.isprintable() else " " for ch in str(name or ""))
    return " ".join(text.split())[:MAX_SERVER_NAME]


def server_label(entry: dict) -> str:
    """How a saved server is named in menus: its own name, else "user on host"."""
    return entry.get("name") or f"{entry.get('user')} on {entry.get('host')}"
