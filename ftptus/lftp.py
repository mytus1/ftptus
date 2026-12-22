"""lftp script construction and how lftp is started.

Remote file and folder names are chosen by whoever put the files on the
server (not you), so they are untrusted.  lftp ends a command at a line
break even inside quotes, and a line starting with `!` runs /bin/sh, so a name
with a line break in it could run anything.
Every value that goes into a script is therefore checked first, and anything
with a control character is refused (ScriptError), never escaped.

The script carries the password, so it never touches the disk and never
appears on a command line (where `ps` would show it): JobManager writes it to
lftp's stdin and closes it.  lftp reads and runs it line by line, as it would
a script file.

The same script shape serves SFTP and the FTP kinds (config.PROTOCOLS); only
the settings before `open` and the URL scheme differ.  See build_script, and
build_upload_script for uploads (which connect the same way).
"""
from __future__ import annotations

import hashlib
import os
import posixpath
import re
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass

from .config import LFTP_SET_LINES, PROTOCOLS
from .naming import Clash
from .validation import (
    ANONYMOUS_PASSWORD,
    has_control_chars,
    has_direction_override,
    is_anonymous,
    is_safe_remote_name,
    is_safe_remote_path,
    is_valid_host,
    is_valid_password,
    is_valid_user,
)

LFTP = shutil.which("lftp")
if sys.platform == "darwin":
    # The app bundle carries its own lftp; from a source checkout, or when
    # that one is missing, Homebrew's on PATH.
    from .macos import bundled_program
    LFTP = bundled_program("lftp") or LFTP
# util-linux's setpriv sets a parent-death signal and then execs lftp, so lftp
# is told to stop if the app is killed instead of downloading on, orphaned.
SETPRIV = "/usr/bin/setpriv" if os.access("/usr/bin/setpriv", os.X_OK) else shutil.which("setpriv")

# What the job log shows in place of a password.
REDACTED = "<password redacted>"

# The ssh that lftp runs for each connection.  lftp runs this string through
# /bin/sh, so it must stay a constant: nothing from the user or the server
# goes in it (lftp appends user, port and host itself, quoted).  `~` is
# expanded by ssh, not the shell.  The -o options pin the host-key policy, so
# a relaxed ~/.ssh/config (`StrictHostKeyChecking no` is common) can't make
# the transfer engine trust a host the browser was never allowed to trust.
#
# ServerAlive* notices a connection that died silently (a sleeping laptop, a
# router that dropped it) within 45 s instead of waiting on TCP for many
# minutes; ConnectTimeout bounds how long a server that doesn't answer is
# waited for.  lftp then reconnects (SFTP_CONNECTION_LINES).
SSH_COMMAND = (
    "ssh -a -x -o Compression=no -c aes128-gcm@openssh.com"
    " -o StrictHostKeyChecking=yes -o UpdateHostKeys=no"
    " -o UserKnownHostsFile=~/.ssh/known_hosts -o GlobalKnownHostsFile=/dev/null"
    " -o PermitLocalCommand=no -o ClearAllForwardings=yes"
    " -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o ConnectTimeout=20"
)

# How long lftp waits on a silent SFTP server and how it reconnects.  lftp's
# defaults (net:timeout 5 min, reconnecting after 15 s growing to 5 min, 1000
# tries) left a transfer whose connection dropped idle for minutes and
# retrying for days.  As FTP_CONNECTION_LINES, with a little more patience:
# an ssh connection costs more to set up.
SFTP_CONNECTION_LINES = (
    "set net:timeout 45",
    "set net:max-retries 8",
    "set net:reconnect-interval-base 3",
    "set net:reconnect-interval-multiplier 1.5",
    "set net:reconnect-interval-max 30",
)


class ScriptError(ValueError):
    """A value that can't be put into an lftp script safely.  str() is a plain
    sentence that can be shown to the person as the job's error."""


UNSAFE_NAME = "This item's name can't be downloaded safely."


def quote(value: str) -> str:
    """Quote a string for lftp's command parser.  Raises ScriptError for a
    value with a control character: lftp would end the command at a line
    break even inside the quotes."""
    if has_control_chars(value):
        raise ScriptError("A value contains a control character and can't be used.")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


# macOS: lftp there is built with OpenSSL, whose emulated ssl:priority has no
# word for TLS 1.3, so FTPS uploads get TLS 1.2 from an OpenSSL settings file
# instead (same reason as FTPS_UPLOAD_LINES).
MACOS_TLS12_CONF = os.path.join(os.path.dirname(__file__), "macos", "openssl-tls12.cnf")


# lftp converts every remote name to the local character set.  In a locale
# that isn't UTF-8 (LANG=C or LC_ALL=C, a Latin-1 locale, or no locale at all
# on Linux) it rewrites FTP names such as "Café.txt" as "Caf'e.txt" and asks
# the server for a file that isn't there.  (macOS with no locale set at all,
# as a Finder launch has it, happens to be UTF-8 already.)  So lftp always
# gets a UTF-8 character set, and only that: LANG and LC_MESSAGES stay the
# person's own.
UTF8_LOCALE = "C.UTF-8"


def utf8_locale_fix(environ) -> dict[str, str]:
    """What to add to `environ` so lftp's character set is UTF-8: {} when it
    already is, else LC_CTYPE (or LC_ALL, when that is set, as it wins)."""
    current = environ.get("LC_ALL") or environ.get("LC_CTYPE") or environ.get("LANG") or ""
    if re.search(r"utf-?8", current, re.IGNORECASE):
        return {}
    return {"LC_ALL" if environ.get("LC_ALL") else "LC_CTYPE": UTF8_LOCALE}


def launch_env(protocol: str = "", upload: bool = False,
               environ=None) -> dict[str, str] | None:
    """The environment lftp is started with: None (the app's own, `environ`)
    unless something must be added: a UTF-8 character set when the app's
    locale has none (utf8_locale_fix), and OPENSSL_CONF for FTPS uploads on
    macOS (see MACOS_TLS12_CONF)."""
    environ = os.environ if environ is None else environ
    extra = utf8_locale_fix(environ)
    if sys.platform == "darwin" and upload and protocol in ("ftps", "ftps-implicit") \
            and os.path.isfile(MACOS_TLS12_CONF):
        extra["OPENSSL_CONF"] = MACOS_TLS12_CONF
    return {**environ, **extra} if extra else None


def launch_argv() -> list[str]:
    """argv that starts lftp reading its script from stdin.

    Under setpriv, lftp gets SIGTERM when the thread that started it ends
    (Python's main thread, so: when the app exits or is killed).  Without
    setpriv, plain lftp.

    --norc: lftp skips the person's own rc files (~/.lftprc, ~/.lftp/rc,
    $XDG_CONFIG_HOME/lftp/rc, $LFTP_HOME/rc), so a speed limit or anything
    else there can't change a job.  lftp still reads the system file,
    /etc/lftp.conf, whatever it is told (4.9.3 has no switch for it), so
    the settings that matter are set in every script as well
    (config.LFTP_SET_LINES).  --norc must be lftp's first argument.
    """
    if LFTP is None:
        raise FileNotFoundError("lftp is not installed")
    prefix = [SETPRIV, "--pdeathsig", "TERM"] if SETPRIV else []
    return [*prefix, LFTP, "--norc"]


# lftp never outliving the app on macOS, where there is no setpriv: each lftp
# process group is handed to a small reaper process (ftptus/macos/lifeline.py)
# that stops whatever is left when the app goes.  No-ops on Linux.
_LIFELINE = None
if sys.platform == "darwin":
    from .macos.lifeline import Lifeline
    _LIFELINE = Lifeline()


def process_started(pid: int) -> None:
    """lftp `pid` started, in its own process group (start_new_session)."""
    if _LIFELINE is not None:
        _LIFELINE.add(pid)


def process_ended(pid: int) -> None:
    """lftp `pid` has ended or was stopped: its group is no longer ours."""
    if _LIFELINE is not None:
        _LIFELINE.remove(pid)


def connect_program(batch: bool) -> str:
    """SSH_COMMAND, plus BatchMode when no password is in use: ssh then fails
    instead of waiting at a prompt nobody will answer.  Password sign-in needs
    the prompt (lftp answers it), so it can't have BatchMode."""
    return SSH_COMMAND + (" -o BatchMode=yes" if batch else "")


# ---- FTP and FTPS ------------------------------------------------------------
# lftp's URL scheme per protocol.  Explicit FTPS is an ftp:// URL that is
# made to upgrade with AUTH TLS (ftp:ssl-force); ftps:// is implicit TLS, a
# TLS handshake from the first byte.
_SCHEMES = {"sftp": "sftp", "ftps": "ftp", "ftps-implicit": "ftps", "ftp": "ftp"}

# The per-job lines in config.LFTP_SET_LINES that an FTP job leaves out: the
# sftp: ones (packets in flight, and the ssh command build_script adds) mean
# nothing to an FTP connection.  Everything else there applies as it is.
_NOT_FOR_FTP = ("set sftp:",)

# Settings every FTP-kind job carries, whether or not it is encrypted.  Each
# one is set explicitly so /etc/lftp.conf can't change it (lftp is started
# with --norc, so the person's own rc files aren't read at all).
FTP_COMMON_LINES = (
    # Passive mode: the client opens every data connection, which is what
    # works through NAT and home routers.  lftp otherwise switches to active
    # mode by itself after some aborted transfers (it does so after pget
    # stops a segment with ABOR on some servers), which never works from
    # behind NAT and can't work at all with FTPS.
    "set ftp:passive-mode on",
    "set ftp:auto-passive-mode no",
    # The browser (ftplib) connects directly, so the transfer does too: an
    # ftp_proxy in the environment would otherwise route ftp:// through an
    # HTTP proxy ("hftp"), without TLS.
    'set ftp:proxy ""',
    # Data connections go to the address the control connection uses, never
    # to the one in the server's PASV reply: a hostile server could name
    # another machine there (on this network, say) and have lftp connect to
    # it.  The browser (ftp.py) does the same.  It also mends servers behind
    # NAT that announce their private address.
    "set ftp:ignore-pasv-address yes",
)

# (pget:min-chunk-size stays lftp's 1 MiB.  A larger one saves FTP logins
# (a folder of 20 files of 3 MiB: 39 logins with 1 MiB, 2 with 32 MiB) but
# costs exactly what segments are for: from a server giving each connection
# 1 MiB/s, a 48 MiB file took 2.0 s with 1 MiB, 8.0 s with 8 MiB and 48 s
# with 32 MiB, and the folder 3.1 s against 20 s.)

# FTPS uploads speak TLS 1.2 at most.  With TLS 1.3 the server sends session
# tickets on each data connection after the handshake; lftp 4.9.3 can close an
# upload's data connection with one unread, and the TCP reset that follows
# makes the server drop the end of the upload it hasn't read yet (measured
# against pyftpdlib, which then still answered "226": 27 of 30 150 KB uploads
# cut short; none with TLS 1.2).  Downloads are unaffected and unchanged.
# GnuTLS's priority syntax (lftp on Linux is built with GnuTLS).
FTPS_UPLOAD_LINES = (
    'set ssl:priority "NORMAL:-VERS-TLS1.3"',
)

# Explicit and implicit FTPS: TLS on the control connection, on listings and
# on file data, and never a silent fall back to plain FTP.
FTPS_LINES = (
    "set ftp:ssl-allow yes",
    "set ftp:ssl-force yes",
    "set ftp:ssl-auth TLS",
    "set ftp:ssl-protect-data yes",
    "set ftp:ssl-protect-list yes",
    # CCC would drop TLS from the control connection after sign-in.
    "set ftp:ssl-use-ccc no",
    "set ssl:verify-certificate yes",
    "set ssl:check-hostname yes",
)
# macOS: the bundled lftp's OpenSSL would look for the certificate
# authorities under Homebrew's folder, which may not be there; macOS keeps its
# own up-to-date bundle here.
MACOS_CA_FILE = "/etc/ssl/cert.pem"
if sys.platform == "darwin" and os.path.isfile(MACOS_CA_FILE):
    FTPS_LINES += (f'set ssl:ca-file "{MACOS_CA_FILE}"',)

# Plain FTP: the person chose an unencrypted connection, so lftp must not try
# AUTH TLS first and quietly carry on in the clear when it fails (its
# default), which would make an FTPS server look like it was in use.
FTP_PLAIN_LINES = (
    "set ftp:ssl-allow no",
)

# Servers that cap connections per address (often 2-10) refuse the rest of
# the 16 segments with "421 Too many connections".  Measured with lftp 4.9.3
# and pyftpdlib (max_cons_per_ip): the refused segments wait and reconnect,
# and every segment that finishes closes its control connection (the ABOR
# that ends it), so the next one has to connect again.  With lftp's defaults
# (15 s between tries, growing 1.5x to 5 min, 1000 tries) a 2-connection
# server left the download idle most of the time: 32 MiB took 122 s against
# 32 s of transfer.  Short, capped waits and a few tries make a refused
# segment give up and hand its part to the connections that work: 43 s.
# A connection that can't be made at all (server down, port closed, server
# full) then fails the job after about a minute instead of retrying for days.
#
# net:connection-limit stays 0 (config.LFTP_SET_LINES): a positive limit
# switches on lftp's "dynamic" limit, which drops by one on every 421 and
# only climbs back one step per net:connection-limit-timer (5 min), so it
# sinks to a single connection; it measured 94-102 s instead of 43 s.
#
# net:timeout is how long lftp waits on a silent server.  A server that
# never sends the final reply for a segment pget stopped early (pyftpdlib
# does this when the stop lands before the segment's first byte, often with
# FTPS) leaves the finished download sitting at 100% until the timeout: 5
# minutes by default, per file.  30 s bounds that (measured: the wait ends
# exactly at net:timeout, with exit status 0); FileZilla's default is 20 s.
#
# Known and left as it is: at the very end of a fast pget, lftp sends PASV
# and RETR for one more part and drops it before opening the data
# connection; pyftpdlib then answers nothing on that connection, QUIT
# included, until its passive listener gives up after 30 s, so the finished
# download waits net:timeout.  Measured with a 512 MiB file over 16
# connections from pyftpdlib on this computer: about one in eight took
# 30.3 s instead of 0.3 s (64 MiB: 2 in 12); a 20-file folder, about half.
# ftp:abor-max-wait 1s (6 of 24 still slow) and ftp:use-abor no (3 of 24)
# don't help.  ftp:use-quit no avoids it for single files (0 of 62), but
# lftp 4.9.3 then crashes (SIGSEGV) when ftp:ssl-force refuses a server
# without TLS, so "The server doesn't offer FTPS" is lost; and a folder
# still waits, since the connection is used again.  No server but pyftpdlib
# has been seen to do this.
FTP_CONNECTION_LINES = (
    "set net:timeout 30",
    "set net:max-retries 6",
    "set net:reconnect-interval-base 3",
    "set net:reconnect-interval-multiplier 1.5",
    "set net:reconnect-interval-max 30",
)

# lftp (GnuTLS build, 4.9.3) names a certificate in its per-certificate
# closure by the SHA-1 of its DER, as upper-case hex pairs joined by colons.
_FINGERPRINT = re.compile(r"^[0-9A-F]{2}(?::[0-9A-F]{2}){19}$")


def cert_fingerprint(der: bytes) -> str:
    """The fingerprint lftp uses for a certificate in
    `set ssl:verify-certificate/<FINGERPRINT> no`: SHA-1 of the DER as
    upper-case hex pairs joined by colons ("AB:CD:...", 59 characters).

    Measured against lftp 4.9.3 built with GnuTLS: it matches only this form
    (not SHA-256, not lower case, not without the colons), on the server's
    own certificate (the first in the chain it sends).  Raises ScriptError for
    anything that isn't non-empty bytes.
    """
    if not isinstance(der, (bytes, bytearray, memoryview)) or not bytes(der):
        raise ScriptError("The saved certificate for this server can't be used.")
    digest = hashlib.sha1(bytes(der), usedforsecurity=False).hexdigest().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def _pin_line(fingerprint: str) -> str:
    """lftp's per-certificate closure that accepts this one certificate even
    though nothing vouches for it.  It covers every verification failure for
    exactly that certificate, the host name check and expiry included
    (measured), and nothing else: another certificate is still refused."""
    if not _FINGERPRINT.fullmatch(fingerprint):
        raise ScriptError("The saved certificate for this server can't be used.")
    return f"set {quote('ssl:verify-certificate/' + fingerprint)} no"


def _protocol_lines(protocol: str, cert_der: bytes | None) -> list[str]:
    """The settings an FTP-kind job needs before `open`."""
    lines = list(FTP_COMMON_LINES)
    if protocol == "ftp":
        lines.extend(FTP_PLAIN_LINES)
    else:
        lines.extend(FTPS_LINES)
        if cert_der:
            lines.append(_pin_line(cert_fingerprint(cert_der)))
    lines.extend(FTP_CONNECTION_LINES)
    return lines


def _positive_int(value, what: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ScriptError(f"The {what} setting isn't a number.") from None
    if number < 1:
        raise ScriptError(f"The {what} setting must be at least 1.")
    return number


def _check_connection(protocol: str, host: str, user: str, port, password: str | None) -> int:
    """Refuse connection settings that can't go into a script safely; the
    port as a number."""
    if protocol not in PROTOCOLS:
        raise ScriptError("The connection type in Settings isn't valid.")
    if not is_valid_host(host):
        raise ScriptError("The server address in Settings isn't valid.")
    if not is_valid_user(user):
        raise ScriptError("The user name in Settings isn't valid.")
    port = _positive_int(port, "port")
    if port > 65535:
        raise ScriptError("The port setting isn't valid.")
    if password and not is_valid_password(password):
        raise ScriptError("The password contains characters that can't be used.")
    return port


_URL_HOST = re.compile(r"[A-Za-z0-9.:%_\[\]-]+")

# Verbose logging's lftp debug level.  8 shows every FTP command sent
# ("--->") and reply ("<---") and lftp's notes on connections and errors;
# 3 showed only a few replies.  9 adds a line for every SFTP data packet
# (two for each 32 KiB), far too much for a large download.  At 5 and above
# lftp writes the FTP password in clear, so a verbose job's output reaches
# its log through logfilter.RedactingPipe.
DEBUG_LEVEL = 8


def _preamble(*, protocol: str, host: str, user: str, port: int, password: str | None,
              cert_der: bytes | None, verbose: bool, tuning: tuple[str, ...] = ()) -> list[str]:
    """Everything a job's script says before its transfer command: the
    per-job settings, the protocol's settings (the ssh command for SFTP; TLS,
    passive mode and retries for the FTP kinds), `tuning` (lines only this
    kind of job needs), `debug DEBUG_LEVEL` when asked for, and the `open` line.

    Downloads and uploads share it, so both connect in exactly the same way.
    The values must already have passed _check_connection.
    """
    if protocol == "sftp":
        lines = list(LFTP_SET_LINES)
        lines.append(f"set sftp:connect-program {quote(connect_program(batch=not password))}")
        lines.extend(SFTP_CONNECTION_LINES)
    else:
        lines = [ln for ln in LFTP_SET_LINES if not ln.startswith(_NOT_FOR_FTP)]
        lines.extend(_protocol_lines(protocol, cert_der))
    lines.extend(tuning)
    if verbose:
        lines.append(f"debug {DEBUG_LEVEL}")

    # lftp splits -u at the first comma; the username has none.  With key
    # auth the password is deliberately *empty*: given a user but no password,
    # lftp stops to ask for one, which fails when nobody is at a terminal
    # ("GetPass() failed -- assume anonymous login").  An empty password
    # tells it not to ask, and ssh then signs in with the key as usual.
    # FTP signs in with -u as well, so the password is never part of a URL.
    # A guest sign-in sends the customary password, as the browsing
    # connection does (ftplib), never nothing.
    if not password and protocol != "sftp" and is_anonymous(user):
        password = ANONYMOUS_PASSWORD
    url_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    # The URL isn't quoted, so a second line of defence after
    # validation.is_valid_host: nothing but the characters a host can have.
    if not _URL_HOST.fullmatch(url_host):
        raise ScriptError("The server address in Settings isn't valid.")
    scheme = _SCHEMES[protocol]
    lines.append(f"open -u {quote(f'{user},{password or ''}')} -p {port} {scheme}://{url_host}")
    return lines


def build_script(
    *,
    host: str,
    user: str,
    port: int,
    password: str | None,
    remote_path: str,
    local_dir: str,
    local_name: str,
    is_dir: bool,
    segments: int,
    parallel: int,
    verbose: bool = False,
    protocol: str = "sftp",
    cert_der: bytes | None = None,
    clashes: Sequence[Clash] = (),
    contents_path: str = "",
) -> str:
    """The lftp script for one job: download `remote_path` to exactly
    `local_dir/local_name`.

    lftp is always given the full local target, so it never derives a local
    name from what the server reports.  Raises ScriptError when any value is
    unsafe or invalid.

    `protocol` is one of config.PROTOCOLS.  For SFTP the script is what it
    has always been.  For the FTP kinds the ssh settings are left out, and the
    script pins passive mode, TLS on everything with certificate and host
    name checks for "ftps" / "ftps-implicit", and no TLS attempt at all for
    "ftp".  `cert_der` is the DER of a certificate the person chose to trust
    for this server (FTPS only, ignored otherwise): lftp then accepts that
    exact certificate even though no authority vouches for it.

    `clashes` (folders only: naming.find_clashes on a listing from
    build_list_script) are names inside that the drive can't tell apart from
    one beside them.  The folder's mirror leaves them out (`-x`), and each is
    fetched to its new name first (clash_plan).  Without clashes the script
    is exactly what it always was.

    `contents_path`: a file of the app's own that the item's `find -l`
    listing is written to before the download starts, on the same connection:
    the Transfers list shows each file of a folder from it, and a later
    attempt sees whether what is on the server has changed since
    (parse_states).  A listing that fails doesn't stop the download.
    """
    port = _check_connection(protocol, host, user, port, password)
    if not is_safe_remote_path(remote_path) or not is_safe_remote_name(local_name):
        raise ScriptError(UNSAFE_NAME)
    if not os.path.isabs(local_dir) or has_control_chars(local_dir):
        raise ScriptError("The destination folder's name can't be used safely.")
    segments = _positive_int(segments, "segments")
    parallel = _positive_int(parallel, "parallel files")

    tuning = (f"set pget:default-n {segments}", f"set mirror:use-pget-n {segments}")
    lines = _preamble(
        protocol=protocol, host=host, user=user, port=port, password=password,
        cert_der=cert_der, verbose=verbose, tuning=tuning)

    # No trailing slash: the target *is* the payload, not a folder to put it in.
    target = posixpath.join(local_dir, local_name)
    if contents_path:
        if not os.path.isabs(contents_path):
            raise ScriptError("The folder listing's file name can't be used safely.")
        listing = f"find -l {quote(remote_path)} > {quote(contents_path)} || echo -n"
        if is_dir:
            lines.append(listing)
        else:
            # A server that doesn't answer is waited for by the download
            # itself, not twice over.
            retries = [ln for ln in lines if ln.startswith("set net:max-retries ")]
            lines += ["set net:max-retries 2", listing, *retries[-1:]]
    if is_dir:
        # Links on the server are not recreated here (they could point
        # anywhere on this computer), and remote permission bits are ignored.
        options = f"-c --parallel={parallel} --use-pget-n={segments} --no-symlinks --no-perms"
        plan = clash_plan(clashes)
        for clash in plan.fetched:
            remote = posixpath.join(remote_path, *clash.remote)
            local = posixpath.join(target, *clash.local)
            if clash.is_dir:
                fetch = (f"mirror {options}{plan.excludes(clash.remote)} "
                         f"{quote(remote)} {quote(local)}")
            else:
                fetch = f"pget -c -n {segments} {quote(remote)} -o {quote(local)}"
            lines.append(f"{fetch} || exit {CLASH_EXIT}")
        lines.append(f"mirror {options}{plan.excludes(())} {quote(remote_path)} {quote(target)}")
    else:
        lines.append(f"pget -c -n {segments} {quote(remote_path)} -o {quote(target)}")
    lines.append("quit")
    return "\n".join(lines) + "\n"


# ---- names the drive can't tell apart -------------------------------------------
# On a drive that ignores case or Unicode normalisation (macOS's, by default)
# a folder holding "ep.mkv" and "EP.mkv" can't be mirrored as it is: lftp
# writes both to one file (measured with lftp 4.9.3 and this app's own
# script, segments 4, parallel 2: one 7 MiB file matching neither; with small
# files fetched one after the other, xfer:make-backup renamed the first to
# "A.txt~<date>~" instead).  JobManager lists such a folder first
# (build_list_script), naming.find_clashes picks new names, and build_script
# fetches those to their new names before mirroring the rest without them
# (`mirror -x`).  Measured against pyftpdlib:
#   - `-x` takes a POSIX extended regular expression, matched against the
#     path below the mirrored folder, a folder's with a trailing "/"; a
#     folder left out isn't gone into.  It matches case-sensitively and tells
#     "Café" written two ways apart.
#   - the extra commands come first, each `|| exit CLASH_EXIT`: lftp carries
#     on after a failed command, and `quit` exits with the last one's status.
#     So the folder's own mirror comes last (its status 1 still means what
#     JobManager takes it to mean), and a failed extra stops the script at
#     once with a status of its own.
#   - pget doesn't create the folders above its -o file: JobManager does.
#   - continued (the same script again), `pget -c` of a finished file does
#     nothing and `mirror -c` leaves "EP (2).mkv" alone (no --delete): a
#     resume keeps the same names and fetches nothing twice.
CLASH_EXIT = 8

# What POSIX ERE gives a meaning to outside brackets.  "]" and "}" are
# ordinary characters there (and "\]" is undefined), so they stay as they are.
_ERE_SPECIAL = re.compile(r"([\\^.\[$()|*+?{])")


def exclude_pattern(rel: Sequence[str], is_dir: bool) -> str:
    """The `mirror -x` pattern for exactly the path `rel` (names) below the
    mirrored folder.  A run of characters that never go into a script
    (control characters, direction overrides: rule 8) is matched by `[^/]+`,
    which may match other names too: JobManager checks the pattern against
    the listing before using it.  Not for names that aren't UTF-8."""
    parts = []
    for name in rel:
        out: list[str] = []
        run = False
        for ch in name:
            if has_control_chars(ch) or has_direction_override(ch):
                if not run:
                    out.append("[^/]+")
                run = True
            else:
                out.append(_ERE_SPECIAL.sub(r"\\\1", ch))
                run = False
        parts.append("".join(out))
    return "^" + "/".join(parts) + ("/" if is_dir else "") + "$"


def _utf8(name: str) -> bool:
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


@dataclass
class ClashPlan:
    """What build_script does about naming.find_clashes's clashes.

    `fetched`: fetched to their new names by commands of their own (every
    name in their paths can go into a script), parents first.  `left_out`:
    left out of the download (the job says so), because a name in their path
    can't go into a script (a control character, a direction override), so
    they can't be asked for.  A clash with a name that isn't UTF-8 in its
    path is in neither: a drive that ignores case (APFS) can't store such a
    name at all, and the download says so already (jobs.unsaveable_names).
    Nothing below a folder left out is planned: the folder isn't fetched."""
    fetched: list[Clash]
    left_out: list[Clash]

    def owner(self, clash: Clash) -> tuple[str, ...]:
        """The folder whose mirror would otherwise fetch `clash`: the nearest
        fetched folder above it, else () (the download's own mirror)."""
        best: tuple[str, ...] = ()
        for other in self.fetched:
            if other.is_dir and len(best) < len(other.remote) < len(clash.remote) \
                    and clash.remote[:len(other.remote)] == other.remote:
                best = other.remote
        return best

    def patterns(self, owner: tuple[str, ...]) -> list[str]:
        """The -x patterns for the mirror of `owner` (a fetched folder's
        remote path, or () for the download's own mirror)."""
        return [exclude_pattern(clash.remote[len(owner):], clash.is_dir)
                for clash in (*self.fetched, *self.left_out) if self.owner(clash) == owner]

    def excludes(self, owner: tuple[str, ...]) -> str:
        """' -x "PATTERN"' for each of `owner`'s patterns ('' if none)."""
        return "".join(f" -x {quote(rx)}" for rx in self.patterns(owner))


def clash_plan(clashes: Sequence[Clash]) -> ClashPlan:
    """`clashes` (parents first, as naming.find_clashes gives them) sorted
    into what is fetched and what is left out: see ClashPlan."""
    plan = ClashPlan([], [])
    skipped: list[tuple[str, ...]] = []        # folders nothing is planned below
    for clash in clashes:
        if any(clash.remote[:len(folder)] == folder for folder in skipped):
            continue
        if not all(_utf8(name) for name in clash.remote):
            if clash.is_dir:
                skipped.append(clash.remote)
            continue
        if all(is_safe_remote_name(name) for name in (*clash.remote, *clash.local)):
            plan.fetched.append(clash)
        else:
            plan.left_out.append(clash)
            if clash.is_dir:
                skipped.append(clash.remote)
    return plan


def build_list_script(
    *,
    host: str,
    user: str,
    port: int,
    password: str | None,
    remote_path: str,
    verbose: bool = False,
    protocol: str = "sftp",
    cert_der: bytes | None = None,
) -> str:
    """The lftp script that lists the folder `remote_path` and everything in
    it (`find -l`), connected exactly as a download is.  lftp prints one item
    a line, the folder's own first: its kind and permissions, owner, size,
    date and path, a folder's with a trailing "/" (parse_listing and
    parse_contents read them).  Raises ScriptError as build_script does."""
    port = _check_connection(protocol, host, user, port, password)
    if not is_safe_remote_path(remote_path):
        raise ScriptError(UNSAFE_NAME)
    lines = _preamble(protocol=protocol, host=host, user=user, port=port, password=password,
                      cert_der=cert_der, verbose=verbose)
    lines.append(f"find -l {quote(remote_path)}")
    lines.append("quit")
    return "\n".join(lines) + "\n"


def list_script_for_log(**kwargs) -> str:
    """build_list_script's output for the job log, as script_for_log."""
    if kwargs.get("password"):
        kwargs["password"] = REDACTED
    return redact(build_list_script(**kwargs))


_LISTED_TIME = re.compile(r"\d{4}-\d\d-\d\d(?: \d\d:\d\d(?::\d\d)?)?")


def _size_and_time(fields: str) -> tuple[int, str]:
    """The size (-1) and time ("") in a `find -l` line's text before its path."""
    size = next((int(f) for f in fields.split()[1:] if f.isdigit()), -1)
    times = _LISTED_TIME.findall(fields)
    return size, times[-1] if times else ""


def _long_entries(lines, remote_path: str):
    """`find -l` lines (build_list_script's, or a download's own listing) as
    (path below `remote_path` as a tuple of names, kind "d" "l" or "-",
    size or -1 when the server didn't say, time or "").

    A line that isn't below `remote_path` is skipped: the folder's own, and
    the pieces of a name with a line break in it (SFTP allows one), of which
    only the first can look like a path.  The path starts at the first
    " /remote/path/" on the line: the fields before it (permissions,
    owner/group, size, date) never start with a "/".  A line of plain `find`
    (the path alone) is read too, with no size."""
    prefix = remote_path.rstrip("/") + "/"
    for line in lines:
        line = line.rstrip("\n")
        if line.startswith(prefix):             # plain `find`: the path alone
            before, fields, rel = "-", ["-"], line[len(prefix):]
        else:
            at = line.find(" " + prefix)
            before = line[:at] if at > 0 else ""
            fields = before.split()
            if not fields:
                continue
            rel = line[at + 1 + len(prefix):]
        kind = fields[0][:1]
        if rel.endswith("/"):
            rel, kind = rel[:-1], "d"
        if kind not in ("d", "l"):
            kind = "-"
        parts = tuple(rel.split("/"))
        if not rel or any(part in ("", ".", "..") for part in parts):
            continue
        yield parts, kind, *_size_and_time(before)


def parse_listing(lines, remote_path: str) -> list[tuple[tuple[str, ...], bool]]:
    """build_list_script's output (its lines, decoded with surrogateescape)
    as (path below `remote_path` as a tuple of names, is it a folder) pairs.
    Links are left out: a download never makes them (mirror --no-symlinks)."""
    return [(parts, kind == "d") for parts, kind, _size, _time in _long_entries(lines, remote_path)
            if kind != "l"]


def parse_contents(lines, remote_path: str, limit: int | None = None) -> list[tuple[str, int]]:
    """The files a folder download fetches, from a `find -l` listing of it:
    (path inside the folder, "Extras/notes.txt"; size, or -1 when the server
    didn't say), in the order listed.  Folders and links are left out.  At
    most `limit` of them."""
    found = []
    for parts, kind, size, _time in _long_entries(lines, remote_path):
        if kind == "-":
            found.append(("/".join(parts), size))
            if limit is not None and len(found) >= limit:
                break
    return found


def parse_states(lines, remote_path: str) -> dict[str, tuple[int, str]]:
    """What a `find -l` listing says about each file: its path below
    `remote_path` ("" for `remote_path` itself, when that is a file) -> (size
    or -1, time as listed or "").  Two listings of an unchanged file agree."""
    lines = list(lines)
    states = {"/".join(parts): (size, when)
              for parts, kind, size, when in _long_entries(lines, remote_path) if kind == "-"}
    for line in lines:
        line = line.rstrip("\n")
        if line.endswith(" " + remote_path) and line[:1] == "-":
            states[""] = _size_and_time(line[:-len(remote_path) - 1])
    return states


# ---- uploads -------------------------------------------------------------------
# An upload sends a file or folder from this computer to exactly `remote_path`
# on the server.  What the script does depends on the job's mode, which
# JobManager picks from the job (jobs.upload_mode):
#
#   "new"       The person didn't ask to replace anything: the name was free
#               when the window chose it.  The script checks again (a file or
#               folder may have appeared meanwhile) and gives up with
#               UPLOAD_TAKEN_EXIT rather than overwrite it.  A folder is then
#               created with `mkdir`, which fails if the name exists, so for
#               folders the check can't be raced.  FTP has no "create only if
#               new" for a file, so for files a race in the moment between the
#               check and the upload is the one gap left.
#   "replace"   The person chose Replace.  A file: the old one is deleted, then
#               the new one uploaded.  (Deleting first means a resume can never
#               continue *onto the old file*, which would silently corrupt it.)
#               A folder: uploaded into the existing folder; every file in it
#               with a name from this computer is replaced, even a newer one,
#               and anything else on the server is left alone.
#   "continue"  A later attempt (Resume, Try again, the app restarted) at a
#               target that is already this job's own, because an earlier
#               attempt printed UPLOAD_STARTED_MARK, for a source that hasn't
#               changed since.  A file carries on from the size it has on the
#               server (`put -c`).  A new folder carries on file by file and
#               inside the file it was sending (`mirror -c`).  A replaced
#               folder carries on file by file only: a half-sent file starts
#               again, so that a file there from before is never continued as
#               if it were ours.
#   "restart"   This job's own target, but it can't be continued.  A file (it
#               changed on this computer, or the server already has as much, so
#               that lftp's `put -c` refuses): deleted and sent again.  A
#               folder (something in it changed): file by file, never inside one.
#
# "find says it isn't there" is no proof: find fails the same way when the
# server refuses the connection, the link drops or the folder can't be read.
# So a file's script first makes the server list the folder the file goes in,
# or stops; lftp keeps that listing for the session, so the `glob` looking
# for the name in it can't fail for want of a connection.
#
# lftp can't split one file's upload into segments, so a single file is sent
# on one connection; a folder sends `parallel` files at once.
UPLOAD_MODES = ("new", "replace", "continue", "restart")

# The exit status of an upload script that found its target name taken
# (lftp's own failures exit with 1).
UPLOAD_TAKEN_EXIT = 7

# What an upload script prints once its target on the server is its own (a
# folder it created, or a file it is about to create where the server says
# there is none), followed by build_upload_script's `source_mark`, on a line of
# its own.  (Versions before 1.2 printed "sending", also when the server had
# never answered: that is no proof, and isn't looked for.)
UPLOAD_STARTED_MARK = "ftptus-upload: started"
_STARTED_LINE = re.compile(rb"^ftptus-upload: started(?: ([0-9a-f]{1,64}))?\r?$")
_ECHO_UNSETTLED = 'echo "ftptus-upload:" "started" "0"'     # a mark no source has
_SOURCE_MARK = re.compile(r"[0-9a-f]{0,64}")
# Printed once `put` has succeeded, before the size check: if the file is
# gone by the time `du` looks (a folder another program watches and empties,
# such as a program's watch folder), the upload still went through.
UPLOAD_SENT_MARK = "ftptus-upload: sent"
_ECHO_SENT = 'echo "ftptus-upload:" "sent"'

UNSAFE_UPLOAD_NAME = "This item's name can't be uploaded safely."


def started_mark(lines) -> str | None:
    """The `source_mark` of the last UPLOAD_STARTED_MARK among `lines` (a job
    log's, as bytes), or None when lftp never printed one.  Only a whole line
    counts: the copy of the script and the names in the log never are one."""
    found = None
    for line in lines:
        match = _STARTED_LINE.match(line.rstrip(b"\n"))
        if match:
            found = (match.group(1) or b"").decode("ascii")
    return found


def _exact_glob(name: str) -> str:
    """A pattern for lftp's `glob` that matches exactly `name`: everything
    escaped, the last character in brackets (without a wildcard lftp would
    not look at all)."""
    special = "\\*?[]{}~!^-"
    chars = ["\\" + ch if ch in special else ch for ch in name]
    return "".join(chars[:-1]) + f"[{chars[-1]}]"


def _clean_remote_path(path: str) -> str:
    """`path` without trailing slashes (lftp would read a trailing slash on a
    mirror target as "inside this folder")."""
    stripped = path.rstrip("/")
    return stripped or path


def build_upload_script(
    *,
    host: str,
    user: str,
    port: int,
    password: str | None,
    local_path: str,
    remote_path: str,
    is_dir: bool,
    parallel: int,
    mode: str,
    overwrite: bool = False,
    verbose: bool = False,
    protocol: str = "sftp",
    cert_der: bytes | None = None,
    source_mark: str = "",
) -> str:
    """The lftp script for one upload: send the file or folder `local_path`
    on this computer to exactly `remote_path` on the server, in `mode` (one of
    UPLOAD_MODES, described above).  `overwrite` is the job's Replace choice;
    it only changes how a folder continues.  `source_mark` (hex digits)
    stands for the source as it is now, and is printed with
    UPLOAD_STARTED_MARK: a later attempt continues only the same source.

    The connection settings are the same as a download's (_preamble).  Both
    paths must be absolute, so no name can be read as an option; every one is
    quoted, and anything with a control character or a Unicode direction
    override is refused (ScriptError), as are names that aren't valid UTF-8
    and the names "." and "..".  The local folders above the item may be
    named anything apart from control characters (they are this computer's
    own, passed to lftp as they are).

    Symbolic links inside an uploaded folder are skipped (`--no-symlinks`;
    nothing they point to is sent), and permission bits stay the server's
    choice (`--no-perms`).
    """
    port = _check_connection(protocol, host, user, port, password)
    if mode not in UPLOAD_MODES or not _SOURCE_MARK.fullmatch(source_mark):
        raise ScriptError("This upload can't be started that way.")
    remote_path = _clean_remote_path(remote_path)
    if not is_safe_remote_path(remote_path) or remote_path == "/":
        raise ScriptError(UNSAFE_UPLOAD_NAME)
    if not os.path.isabs(local_path) or has_control_chars(local_path) \
            or has_direction_override(local_path) \
            or any(part in (".", "..") for part in local_path.split("/")):
        raise ScriptError(UNSAFE_UPLOAD_NAME)
    local_path = os.path.normpath(local_path)
    if local_path == "/" or not is_safe_remote_name(os.path.basename(local_path)):
        raise ScriptError(UNSAFE_UPLOAD_NAME)
    parallel = _positive_int(parallel, "parallel files")

    lines = _preamble(protocol=protocol, host=host, user=user, port=port, password=password,
                      cert_der=cert_der, verbose=verbose,
                      tuning=FTPS_UPLOAD_LINES if protocol in ("ftps", "ftps-implicit") else ())
    local, remote = quote(local_path), quote(remote_path)
    parent, name = posixpath.split(remote_path)
    exactly = quote(_exact_glob(name))
    started = 'echo "ftptus-upload:" "started"' + (f' "{source_mark}"' if source_mark else "")
    taken = f"find -d 0 {remote} && exit {UPLOAD_TAKEN_EXIT}"
    # `find -d 0` looks the exact path up, without wildcards (unlike cls,
    # which would read "[2024]" as a pattern), and fails when it isn't there.
    mirror = f"mirror -R --parallel={parallel} --no-symlinks --no-perms"
    if not is_dir:
        # Then `du -b` prints the size the server ended up with ("<bytes>\t
        # <path>"), which JobManager checks against the file here
        # (uploaded_size): a server that confirms an upload it didn't fully
        # receive is caught instead of reported Done.
        send = f"put {local} -o {remote} && {_ECHO_SENT} && du -b {remote}"
        # (Listings are kept, whatever /etc/lftp.conf says: see "no proof".)
        listed = ("set cache:enable yes", "set cache:expire 1h",
                  f"cd {quote(parent)} && cls -a > /dev/null || exit 1")
        if mode == "new":
            lines += [*listed, taken,
                      f"glob -a --exist {exactly} && exit {UPLOAD_TAKEN_EXIT}",
                      f"glob -a --not-exist {exactly} || exit 1",
                      started, send]
        elif mode == "continue":
            lines += [send.replace("put ", "put -c ", 1)]
        else:                                   # replace, or restart (ours)
            # From here on what is there is a mix, whatever an earlier mark
            # said, until the next one.
            # rm -f is quiet when there is nothing to delete.  If the old file
            # couldn't be deleted (no permission), `put` still replaces its
            # contents, but the job isn't marked as its own: a later attempt
            # sends it again from the start rather than continue onto
            # whatever is there.
            lines += [*listed, _ECHO_UNSETTLED, f"rm -f {remote}",
                      f"find -d 0 {remote} || (recls -a > /dev/null && "
                      f"glob -a --not-exist {exactly} && {started})",
                      send]
    else:
        # Every folder upload ends with a second pass that compares sizes
        # and sends whatever didn't fully arrive (the same check as `du` for
        # a file; it costs one listing of the folder).  Everything with a
        # name from here is this job's own by then, so -c is safe.
        again = f"{mirror} -c {local} {remote}"
        if mode == "new":
            lines += [taken,
                      f"mkdir {remote} && {started} && {mirror} -c {local} {remote}"
                      f" && {again}"]
        elif mode == "replace":
            # --transfer-all: even files that look the same (same size and
            # time) are sent again; --upload-older: a newer file on the server
            # is replaced too.  Neither deletes anything that is only there.
            lines += [f"cd {quote(parent)} || exit 1", started,
                      f"{mirror} --transfer-all --upload-older {local} {remote} && {again}"]
        elif overwrite or mode == "restart":
            # Continuing a replaced folder, or one that changed here: what was
            # already sent (same size and time) is skipped; no -c, see above.
            # Only once all of it is there does the mark say so.
            unsettled = [_ECHO_UNSETTLED] if mode == "restart" else []
            lines += [*unsettled,
                      f"{mirror} --upload-older {local} {remote} && {started} && {again}"]
        else:
            lines += [f"{mirror} -c {local} {remote} && {again}"]
    lines.append("quit")
    return "\n".join(lines) + "\n"


_DU_LINE = re.compile(r"^(\d+)\t(.*)$")


def uploaded_size(output: str, remote_path: str) -> int | None:
    """The size `du -b` reported for `remote_path` in an upload script's
    output, or None if it didn't report one.  Only a line naming exactly
    that path counts (the last one, if there are several)."""
    remote_path = _clean_remote_path(remote_path)
    found = None
    for line in output.splitlines():
        m = _DU_LINE.match(line.rstrip("\r"))
        if m and m.group(2) == remote_path:
            found = int(m.group(1))
    return found


def upload_script_for_log(**kwargs) -> str:
    """build_upload_script's output for the job log, built with the password
    replaced by REDACTED.  Takes the same arguments as build_upload_script."""
    if kwargs.get("password"):
        kwargs["password"] = REDACTED
    return redact(build_upload_script(**kwargs))


def script_for_log(**kwargs) -> str:
    """build_script's output for the job log: the same script, built with the
    password replaced by REDACTED (so nothing has to be scrubbed afterwards).
    Takes the same arguments as build_script."""
    if kwargs.get("password"):
        kwargs["password"] = REDACTED
    return redact(build_script(**kwargs))


_OPEN_U = re.compile(r'^(open -u )"((?:[^"\\,]|\\.)*),((?:[^"\\]|\\.)*)"')


def _redact_line(match: re.Match) -> str:
    user, password = match.group(2), match.group(3)
    shown = REDACTED if password else ""   # empty = key auth
    return f'{match.group(1)}"{user},{shown}"'


def redact(content: str) -> str:
    """Script or log text safe to show in a log viewer: never the password.
    A last-line guard; the app never writes a real password to a log."""
    return "\n".join(_OPEN_U.sub(_redact_line, line) for line in content.splitlines())
