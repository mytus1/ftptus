"""Plain-language versions of technical errors, for the main window.

The raw text still goes to the log and the Details view; people see a short
headline and one sentence of advice.
"""
from __future__ import annotations

import os
import re
import shutil
import sys

from .localfs import FOLDER_ACCESS_ADVICE
from .places import drive_name


def install_lftp_advice() -> str:
    """How to install lftp here, in one sentence: pacman on Arch (and
    CachyOS), Homebrew on macOS, otherwise the system's package manager."""
    if sys.platform == "darwin":
        return "Install it with:  brew install lftp"
    if os.path.exists("/etc/arch-release") or shutil.which("pacman"):
        return "Install it with:  sudo pacman -S lftp"
    return "Install lftp with your system's package manager."

# Replies from servers that limit how many connections one address may open
# (pyftpdlib, vsftpd, ProFTPD, Pure-FTPd, FileZilla Server...), and lftp's own
# words for them.
_TOO_MANY = (r"too many (connections|connected users|users|clients|sessions|logins)|"
             r"no more connections|maximum number of (clients|connections|users|sessions)|"
             r"connection limit (reached|exceeded)")

# A server that refuses plain FTP (pyftpdlib/ProFTPD, vsftpd, Pure-FTPd).
_TLS_REQUIRED = (r"(ssl|tls)(/(ssl|tls))? (is )?required|must use encryption|"
                 r"cleartext sessions are not accepted|encryption (is )?required|"
                 r"policy requires (ssl|tls)")

# TLS that couldn't be set up at all: usually the wrong connection type or
# port (implicit TLS against a plain FTP port, or the other way round).
_SECURE_SETUP = (
    r"\b(gnutls\w*|ssl|tls)\b.*(error|alert|fail|unexpected|terminated|packet|eof)|"
    r"handshake|wrong version number",
    "Couldn't set up a secure connection",
    "Check that the connection type and port in Settings match what your "
    "provider gave you.")

# (pattern, headline, advice) - first match wins, so order matters.
_JOB_RULES: list[tuple[str, str, str]] = [
    # Refusals from the safety checks come first: some of their wording would
    # otherwise match the general rules below (e.g. "password", "cannot create").
    (r"name can't be downloaded safely|control character",
     "This item's name isn't safe to download",
     "Its name contains characters that could be misused. Rename it on the server, "
     "then refresh and try again."),
    (r"password contains characters",
     "Your password can't be used",
     "It contains characters that can't be sent safely. Sign in again from Settings."),
    (r"(server address|user name|port setting) in settings isn't valid|port setting isn't valid",
     "The server details aren't valid",
     "Check the address, user name and port in Settings."),
    (r"connection type in settings isn't valid",
     "The server details aren't valid",
     "Choose the connection type again in Settings."),
    (r"saved certificate for this server can't be used",
     "The server's saved certificate can't be used",
     "Connect to the server again from Settings to review its certificate, "
     "then press Try again."),
    (r"staging folder",
     "The preparation folder can't be used",
     "Choose a different preparation folder in Settings › Advanced, then press Try again."),
    (r"there's a link called",
     "Something with that name is already there",
     "A link with the same name is in the folder you're saving to. Move or rename it, "
     "then press Try again."),
    (r"destination folder's name can't be used",
     "The folder you're saving to can't be used",
     "Choose another place to save, then press Try again."),
    (r"setting isn't a number",
     "A setting isn't valid",
     "Check Settings › Advanced, then press Try again."),
    (r"isn't a plain file or folder",
     "This download couldn't be moved",
     "It isn't a plain file or folder, so it was left where it was prepared."),
    # FTP and FTPS (lftp's words; GnuTLS and OpenSSL builds word certificate
    # problems differently).  Before the general rules: "Login failed: 530
    # Too many connections" is a busy server, not a wrong password.
    (_TOO_MANY,
     "The server has too many connections open",
     "Lower Connections per file in Settings › Advanced, or wait a few minutes, "
     "then press Try again."),
    (r"certificate verification:.*(expired|not yet valid|not activated)",
     "The server's certificate has expired",
     "Ask the server's provider to renew it. Connecting again from Settings shows "
     "the certificate so you can decide whether to trust it."),
    (r"certificate verification:.*(host ?name|common name|doesn't match|does not match)",
     "The server's certificate is for a different address",
     "Check the server address in Settings: it has to match the name on the "
     "certificate."),
    (r"certificate verification:|not trusted|certificate (is )?not trusted|"
     r"issuer is unknown|self[- ]signed certificate",
     "The server's identity couldn't be confirmed",
     "Its certificate isn't one you chose to trust. If you didn't change anything, "
     "check with your provider; connecting again from Settings shows the certificate."),
    (r"ssl-force is set|does not support or allow ssl|auth tls.*(not understood|"
     r"not implemented|unknown)",
     "The server doesn't offer FTPS",
     "Check the connection type in Settings, and ask your provider which one to use."),
    (_TLS_REQUIRED,
     "The server only accepts secure connections",
     "Choose FTPS as the connection type in Settings, then press Try again."),
    (r"login incorrect|(^|: )530[ -]",
     "The server didn't accept the login",
     "Check your sign-in in Settings, then press Try again."),
    (r"access failed: (55[0-3]\b[^|]*)?(permission denied|not permitted|access denied)",
     "Your account can't download this",
     "The server doesn't allow your account to read it. Ask the server's owner, "
     "or choose something else."),
    (r"data (socket|connection)[^|]*(operation not permitted|refused|timed out)|"
     r"\b425\b|can't open data connection",
     "The server's file connections were blocked",
     "A firewall on this computer or network may be blocking FTP's data "
     "connections. Check it, then press Try again."),
    # "<password redacted>" is the job log's copy of the open line, not an error.
    (r"login failed|authenticat|permission denied \(publickey|password(?! redacted)",
     "The server didn't accept the login",
     "Check your sign-in in Settings, then press Try again."),
    (r"is nearly full: .* free",
     "Stopped before the drive filled up",
     "Free up some space on the drive, then press Try again. What was downloaded is kept."),
    (r"no space left|has .* free but .* is needed",
     "Not enough free space",
     "Free up some space on the drive, then press Try again."),
    (r"no such file|not found|access failed",
     "It's no longer on the server",
     "It may have been moved, renamed or deleted. Refresh the folder and try again."),
    # The server was reached and said no: it's restarting, or its service is
    # down; the internet connection is fine.
    (r"connection refused",
     "The server didn't accept the connection",
     "It may be restarting. Wait a moment, then press Try again."),
    (r"timed out|timeout|network is unreachable|"
     r"name or service not known|could not resolve|connection reset|host unreachable",
     "Couldn't reach the server",
     "Check your internet connection, then try again."),
    # After the rules above: lftp also logs TLS noise (e.g. a server that
    # doesn't close TLS politely) next to the real reason for a failure.
    _SECURE_SETUP,
    (r"cancelled during move",
     "Moving the files was interrupted",
     "Press Try again to finish moving them."),
    (r"move failed",
     "Couldn't move the files",
     "Make sure the drive is still connected and has space, then try again."),
    (r"cannot create|cannot use|read-only file system|cannot open log",
     "Couldn't save to that folder",
     "Choose a different folder, or check the drive is still connected."),
    (r"lftp is not installed",
     "A required program is missing",
     "{install_lftp}"),
    (r"no server connection is configured",
     "The server isn't set up yet",
     "Open Settings and enter the server details."),
    (r"lftp exited with status|lftp reported success but",
     "The download stopped unexpectedly",
     "Try again. If it keeps happening, open Details to see what went wrong."),
]


# lftp words a problem on this computer as "<cmd>: /local/path: <error>"
# (see _LOCAL_SAID for uploads); a server's reply reads "Access failed: ...".
_LOCAL_DOWNLOAD = r"(mirror|pget|get1?): /(?:(?!failed|error:)[^|])*: "


def _local_download_problem(low: str) -> tuple[str, str] | None:
    """A download stopped by this computer, not the server: a name the
    drive can't store, or a folder it may not write in."""
    if re.search(_LOCAL_DOWNLOAD + r"illegal byte sequence", low):
        # APFS (macOS) refuses names that aren't UTF-8; lftp carries on with
        # the rest of the folder and stops at the end.
        return ("A name in this folder can't be saved on this drive",
                "The server has a file whose name this drive can't store. Rename that "
                "file on the server, then press Try again.")
    if sys.platform == "darwin" and re.search(_LOCAL_DOWNLOAD + r"operation not permitted",
                                              low):
        return "macOS didn't let FTPtus save there", FOLDER_ACCESS_ADVICE
    if re.search(_LOCAL_DOWNLOAD + r"(permission denied|operation not permitted)", low):
        return ("Couldn't save to that folder",
                "Your account on this computer isn't allowed to write there. Choose a "
                "different folder, then press Try again.")
    return None


def _read_only_advice(destination: str | None) -> str:
    """What to do about a download to a drive that can only be read."""
    advice = "Choose a folder on another drive, then press Try again."
    if sys.platform == "darwin" and destination:
        from .fsinfo import fstype
        if "ntfs" in fstype(destination).lower():
            return ("A Mac can open drives formatted for Windows (NTFS) but can't save "
                    "to them. " + advice)
    return advice


def _drive_words(mount: str) -> str:
    """How a message names the drive at `mount`: "your system drive" for the
    one the system is on (never "This computer", the left pane's name), else
    the drive's own name."""
    if not mount.startswith("/"):
        return mount
    name = drive_name(mount)
    return "your system drive" if name == "This computer" else name


def _not_answering(path: str | None) -> tuple[str, str] | None:
    """What to say when the drive or share `path` is on isn't answering."""
    from .places import not_answering
    silent = not_answering(path) if path else ""
    if not silent:
        return None
    return (f"{silent} isn't answering",
            "Check that it is connected, then press Try again. It carries on where it stopped.")


def friendly_error(raw: str | None, destination: str | None = None) -> tuple[str, str]:
    """(headline, advice) for a failed download.  Advice names something the
    person can do from the download's card (Try again) or in Settings."""
    from .places import missing_drive
    text = (raw or "").strip()
    low = text.lower()
    silent = _not_answering(destination)
    if silent is not None:
        return silent
    drive = missing_drive(destination) if destination else ""
    if drive:
        return (f"{drive} isn't plugged in",
                "Plug it back in, then press Try again. It carries on where it stopped.")
    if "input/output error" in low or "errno 5" in low:
        where = drive_name(destination) if destination else "the drive"
        return ("The drive had a problem",
                f"Make sure {where} is plugged in properly, then press Try again.")
    # This computer's drive (EROFS), not a server's "550 Read-only file system".
    if re.search(r"drive is read-only", low) or (
            "read-only file system" in low and "access failed" not in low):
        return ("This drive can only be read", _read_only_advice(destination))
    local = _local_download_problem(low)
    if local is not None:
        return local
    for pattern, headline, advice in _JOB_RULES:
        if re.search(pattern, low):
            if advice == "{install_lftp}":
                advice = install_lftp_advice()
            if headline == "Stopped before the drive filled up":
                m = re.search(r"([^:(]*?) ?\(([^)]+)\) is nearly full: ([^ ]+ \S+) free", text)
                if m:
                    which, mount, free = m.groups()
                    where = _drive_words(mount)
                    if which.strip().endswith("Staging area"):
                        target = drive_name(destination) if destination else "that drive"
                        advice = (f"Downloads to {target} are first put together in the "
                                  f"preparation folder on {where}, which has only {free} "
                                  "left. Free up space there, or choose a preparation "
                                  "folder on a bigger drive in Settings › Advanced, then "
                                  "press Try again. What was downloaded is kept.")
                    else:
                        advice = (f"{where[0].upper() + where[1:]} has only {free} left. "
                                  "Free up some space there, then press Try again. What "
                                  "was downloaded is kept.")
            elif headline == "Not enough free space":
                m = re.search(r"([^:(]*?) ?\(([^)]+)\) has ([^ ]+ \S+) free "
                              r"but ([^ ]+ \S+) is needed", text)
                if m:
                    which, mount, free, need = m.groups()
                    where = _drive_words(mount)
                    if "other downloads going there" in text:
                        need = f"{need} with the other downloads going there"
                    if which.strip().endswith("Staging area"):
                        # The download is prepared on a Linux drive first (NTFS,
                        # exFAT and FAT can't take its segmented writes), and that
                        # drive is the one short of room, not the destination.
                        target = drive_name(destination) if destination else "that drive"
                        headline = "Not enough room to prepare this download"
                        advice = (f"Downloads to {target} are first put together in the "
                                  f"preparation folder on {where}, which has {free} free; "
                                  f"this needs {need}. Free up space there, or choose a "
                                  "preparation folder on a bigger Linux drive in "
                                  "Settings › Advanced, then press Try again.")
                    else:
                        advice = (f"{where[0].upper() + where[1:]} has {free} free, but this "
                                  f"needs {need}. Free up some space there, then press Try again.")
            elif headline == "Couldn't move the files" and destination:
                headline = f"Couldn't move the files to {drive_name(destination)}"
            return headline, advice
    return ("Something went wrong",
            "Try again, or open Details to see more." if text else "Try again.")


# ---- uploads -----------------------------------------------------------------
# An upload's job error is one of the engine's own sentences (jobs.UPLOAD_*,
# lftp.UNSAFE_UPLOAD_NAME), or "lftp exited with status N. " plus the last
# lines lftp wrote (never the script itself).  lftp words a problem on this
# computer as "put: /local/path: <error>" and one on the server as
# "<cmd>: Access failed: <reply>" (or "Fatal error", "Login failed").
_SERVER_SAID = r"(access failed|fatal error)"
# "put: /local/path: <error>" with nothing from the server in between (that
# would read "put: /local/path: Access failed: ..." or "...: Fatal error: ...").
_LOCAL_SAID = r"(put|mirror): /(?:(?!failed|error:)[^|])*: "

# (pattern, headline, advice) - first match wins, then _JOB_RULES, then _UPLOAD_LAST.
_UPLOAD_RULES: list[tuple[str, str, str]] = [
    # The engine's own refusals.
    (r"name can't be uploaded safely|control character",
     "This item's name isn't safe to upload",
     "Its name contains characters that could be misused. Rename it on this computer, "
     "then upload it again."),
    (r"something inside this folder has a name",
     "Something in this folder has a name that isn't safe to upload",
     "Rename it on this computer (Details shows which one), then upload the folder again."),
    (r"already on the server, so nothing was replaced",
     "Something with this name is already on the server",
     "It appeared there after you started. Upload it again and choose Keep both or Replace."),
    (r"is a link to something else",
     "This is a link, not a file",
     "Links aren't uploaded. Upload the file or folder it points to instead."),
    (r"isn't a plain file or folder",
     "This item can't be uploaded",
     "Only files and folders can be uploaded."),
    (r"no longer on this computer",
     "It's no longer on this computer",
     "It may have been moved, renamed or deleted. Find it again and upload it from there."),
    (r"isn't the same size as the one sent",
     "The server didn't keep all of it",
     "It said the upload was complete, but its copy is a different size. Press Try again; "
     "if it keeps happening, ask the server's owner."),
    # A busy server.  Uploads send each file on one connection, so the
    # download advice (fewer connections per file) doesn't apply.
    (_TOO_MANY,
     "The server has too many connections open",
     "Lower Transfers at the same time in Settings (or Files at once inside a folder, "
     "under Advanced), or wait a few minutes, then press Try again."),
    (r"file size increased during transfer",
     "The file changed while it was being uploaded",
     "Wait until nothing is writing to it any more (a download still running?), "
     "then press Try again."),
    # The server.  Out of space first: some servers say so with a 550 or 553.
    (r"\b552\b|\b452\b|quota|disk full|no space|not enough (disk )?space|"
     r"insufficient (storage|disk|space)|storage (allocation|space)|exceeded storage",
     "The server is out of space",
     "There's no room left for it on the server or in your account there. Make some "
     "room, then press Try again."),
    (r"\b450\b|file (is )?(busy|in use|locked)|in use by another|being used by another|"
     r"text file busy|sharing violation",
     "The file on the server is in use",
     "Something on the server is using it. Wait a moment, then press Try again."),
    (r"(file ?name|name) (is )?(not allowed|invalid|illegal|prohibited|refused|too long)|"
     r"(invalid|illegal|prohibited|bad) (file ?name|name|character)|"
     r"\b553\b(?![^|]*(denied|permission|create))",
     "The server didn't accept the name",
     "Rename it on this computer, then upload it again."),
    # "Permission denied (publickey,...)" is ssh refusing the sign-in: _JOB_RULES.
    (_SERVER_SAID + r"[^|]*(permission denied(?! \((publickey|password|keyboard|gssapi|hostbased))|"
                    r"not permitted|access denied|not allowed|"
                    r"(not enough|insufficient|no) privileges?|read-only|could not create|"
                    r"can't create|cannot create|forbidden)|"
     r"\b553\b|\b532\b",
     "The server didn't let you save here",
     "Your account can't write in this folder on the server. Choose another folder, "
     "or ask the server's owner."),
    (_SERVER_SAID + r"[^|]*(no such file|not found|doesn't exist|does not exist)",
     "The server folder isn't there any more",
     "It may have been moved or deleted. Refresh the server's folder and upload it again."),
    # Problems on this computer: lftp names the local file, with no server reply
    # (after the server's rules: a server's reply may quote a path too).
    (_LOCAL_SAID + r"(no such file|not a directory)",
     "It's no longer on this computer",
     "It may have been moved, renamed or deleted. Find it again and upload it from there."),
    (_LOCAL_SAID + r"(permission denied|operation not permitted)|"
     r"opendir[^|]*(permission denied|operation not permitted)",
     "This computer won't let the app read it",
     "Check that your account can open it, then press Try again."),
    # SFTP's catch-all for a write the server couldn't do (OpenSSH replies
    # just "Failure" when its disk is full, among other things).
    (_SERVER_SAID + r":? failure\b",
     "The server couldn't save it",
     "It may be out of space, or the file may be in use there. Press Try again; if it "
     "keeps happening, ask the server's owner."),
    # A connection that dropped part-way.  (One that never got going, "max-retries
    # exceeded (...)", is left to _JOB_RULES: couldn't reach, too many connections.)
    (r"^(?!.*max-retries)(?=.*(connection (reset|closed|lost)|broken pipe|lost connection|"
     r"peer closed|end of file|unexpected eof|timed out|timeout))",
     "The connection to the server was lost",
     "Check your internet connection, then press Try again. It carries on where it stopped."),
    (r"cannot open log",
     "The upload couldn't be started",
     "The app couldn't write its log. Check there's space on this computer, then try again."),
]

# After _JOB_RULES (sign-in, certificates, TLS, busy servers, unreachable):
# lftp stopped and none of the rules knew why.
_UPLOAD_LAST: list[tuple[str, str, str]] = [
    (r"lftp exited with status|lftp reported success but",
     "The upload stopped unexpectedly",
     "Try again. If it keeps happening, open Details to see what went wrong."),
]

# _JOB_RULES headlines that only make sense for a download; an upload stops
# looking at them (its own rules above cover those cases).
_DOWNLOAD_ONLY = {
    "This item's name isn't safe to download", "The preparation folder can't be used",
    "Something with that name is already there", "The folder you're saving to can't be used",
    "This download couldn't be moved", "Your account can't download this",
    "Not enough free space", "It's no longer on the server", "Moving the files was interrupted",
    "Couldn't move the files", "Couldn't save to that folder", "The download stopped unexpectedly",
}


def friendly_upload_error(raw: str | None, local_source: str | None = None) -> tuple[str, str]:
    """(headline, advice) for a failed upload.  `local_source` is the file or
    folder it sends: an unplugged drive it was on is named."""
    from .places import missing_drive
    text = (raw or "").strip()
    low = text.lower()
    silent = _not_answering(local_source)
    if silent is not None:
        return silent
    drive = missing_drive(local_source) if local_source else ""
    if drive:
        return (f"{drive} isn't plugged in",
                "Plug it back in, then press Try again. It carries on where it stopped.")
    if "input/output error" in low or "errno 5" in low:
        where = drive_name(local_source) if local_source else "the drive"
        return ("The drive had a problem",
                f"Make sure {where} is plugged in properly, then press Try again.")
    if sys.platform == "darwin" and re.search(
            _LOCAL_SAID + r"operation not permitted|opendir[^|]*operation not permitted", low):
        return "macOS didn't let FTPtus read it", FOLDER_ACCESS_ADVICE
    for pattern, headline, advice in _UPLOAD_RULES:
        if re.search(pattern, low):
            return headline, advice
    for pattern, headline, advice in _JOB_RULES:
        if headline not in _DOWNLOAD_ONLY and re.search(pattern, low):
            return headline, install_lftp_advice() if advice == "{install_lftp}" else advice
    for pattern, headline, advice in _UPLOAD_LAST:
        if re.search(pattern, low):
            return headline, advice
    return ("Something went wrong",
            "Try again, or open Details to see more." if text else "Try again.")


def friendly_job_error(job) -> tuple[str, str]:
    """(headline, advice) for a failed job of either direction (anything with
    .error, .direction, .destination and .local_source, e.g. jobs.Job)."""
    if getattr(job, "direction", "download") == "upload":
        return friendly_upload_error(job.error, getattr(job, "local_source", None))
    return friendly_error(job.error, job.destination)


# What ftplib and the ssl module say (the FTP browser's errors): an FTP reply
# starts with its three-digit code, e.g. "530 Login incorrect.".
_CERT_EXPIRED = r"expired|not yet valid"
_CERT_NAME = r"hostname mismatch|host ?name|common name|doesn't match|does not match|not valid for"
_CERT_UNTRUSTED = (r"certificate_verify_failed|certificate verify failed|self[- ]signed|"
                   r"unable to get (local )?issuer|not trusted|issuer is unknown|"
                   r"certificate verification")
_NO_FTPS = (r"^\s*(500|502|504|534|431)\b.*(auth|tls|ssl|not understood|not implemented|"
            r"unknown|denied|policy)|ssl-force|does not support or allow ssl")
_DATA_BLOCKED = (r"^\s*425\b|can't open data connection|data connection|"
                 r"operation not permitted")


def _cert_problem(low: str) -> tuple[str, str]:
    """(headline, advice) for a certificate that wasn't accepted."""
    if re.search(_CERT_EXPIRED, low):
        return ("The server's certificate has expired",
                "Ask the server's provider to renew it before you connect.")
    if re.search(_CERT_NAME, low):
        return ("The server's certificate is for a different address",
                "Check the server address in Settings: it has to match the name on "
                "the certificate.")
    return ("The server's identity couldn't be confirmed",
            "If you didn't change anything, don't connect, and check with your "
            "provider. Open Settings to review the details.")


# A server address that doesn't exist (a typo): getaddrinfo's words on Linux
# (glibc) and macOS, ssh-keyscan's and curl-style ones.  Not "Temporary failure
# in name resolution": that one is a computer that is offline.
_UNKNOWN_HOST = (r"name or service not known|nodename nor servname|"
                 r"no address associated with hostname|could not resolve host|"
                 r"unknown host|host not found")
# Something at that address answered "nothing listens on that port": the port
# is wrong, or the server program isn't running.  (asyncio words it "Connect
# call failed", so the error number counts too: 111 on Linux, 61 on macOS.)
_REFUSED = r"connection refused|connectionrefusederror|\[errno (111|61)\]"
# Where the backends and the host key check say they tried to connect:
# "Couldn't connect to sftp.example.com on port 2222: …" (sftp.py, ftp.py,
# hostkey.py) or "no host keys returned for sftp.example.com:2222." (hostkey.py).
_WHERE = (re.compile(r"couldn't connect to (\S+) on port (\d+)", re.I),
          re.compile(r"returned for (\S+):(\d+)\.", re.I))


def _where(raw: str) -> tuple[str, str]:
    """(host, port) a connect error says it tried, or ("", "")."""
    for pattern in _WHERE:
        m = pattern.search(raw)
        if m:
            return m.group(1), m.group(2)
    return "", ""


def _shown_host(host: str) -> str:
    """A host name for a headline: plain characters only, never too long."""
    host = "".join(ch for ch in str(host or "") if ch.isprintable() and not ch.isspace())
    return host if len(host) <= 80 else host[:52] + "…" + host[-27:]


def friendly_connect_error(kind: str, raw: str | None, *, host: str = "",
                           port: int | str | None = None) -> tuple[str, str]:
    """(headline, advice) for a failed connection.  kind: auth / hostkey /
    cert / other.  "cert" is an FTPS certificate that wasn't accepted; FTP
    replies ("530 ...", "421 ...") and ssl errors arrive as "other".

    host / port: the server address tried (Settings), named in the headline
    when the address can't be found or the port refused the connection.
    Without them, the ones the message itself names are used."""
    low = (raw or "").lower()
    if kind == "auth":
        return ("Couldn't sign in to the server",
                "Enter your password again, or check your sign-in details in Settings.")
    if kind == "hostkey":
        return ("The server's identity couldn't be confirmed",
                "If you didn't change anything, don't connect, and check with your "
                "provider. Open Settings to review the details.")
    if kind == "cert":
        return _cert_problem(low)
    if re.search(_TOO_MANY, low):
        return ("The server has too many connections open",
                "Close other FTP programs connected to it, or wait a few minutes, "
                "then try again.")
    if re.search(_TLS_REQUIRED, low):
        return ("The server only accepts secure connections",
                "Choose FTPS as the connection type in Settings.")
    if re.match(r"\s*530\b", low) or "login incorrect" in low:
        return ("Couldn't sign in to the server",
                "Enter your password again, or check your sign-in details in Settings.")
    if re.match(r"\s*421\b", low):
        return ("The server is busy",
                "It closed the connection. Wait a moment, then try again.")
    if re.search(r"\bssl\b|\btls\b|certificate", low) and re.search(
            _CERT_UNTRUSTED + "|" + _CERT_EXPIRED + "|hostname mismatch", low):
        return _cert_problem(low)
    if re.search(_NO_FTPS, low):
        return ("The server doesn't offer FTPS",
                "Check the connection type in Settings, and ask your provider which "
                "one to use.")
    if re.search(r"wrong version number|unexpected eof|eof occurred|"
                 r"record layer failure|packet length too long|handshake", low):
        return ("Couldn't set up a secure connection",
                "Check that the connection type and port in Settings match what your "
                "provider gave you.")
    if re.search(_UNKNOWN_HOST + "|" + _REFUSED, low):
        said_host, said_port = _where(raw or "")
        name = _shown_host(host or said_host)
        number = str(port if port not in (None, "") else said_port).strip()
        if re.search(_UNKNOWN_HOST, low):
            return (f"Couldn't find {name}" if name else "Couldn't find the server",
                    "Check the server address in Settings.")
        who = name or "The server"
        on_port = f" on port {number}" if number.isdigit() else ""
        return (f"{who} didn't accept the connection{on_port}",
                "Check the port in Settings, or whether the server is running.")
    if re.search(r"timed out|timeout|unreachable|resolve|name resolution|reset|no route", low):
        return ("Couldn't reach the server",
                "Check your internet connection, then try again.")
    # (The browser's "The home folder ... Choose a start folder in Settings."
    # is about the home folder, so that is left to the next case.)
    if "start folder" in low and "home folder" not in low:
        return ("Couldn't open the start folder",
                "Open Settings and choose the folder to start in.")
    if "home folder" in low:
        return ("Couldn't open the server's home folder",
                "Open Settings and choose the folder to start in.")
    if "sftp subsystem" in low:
        return ("The server didn't respond properly",
                "It may be busy. Wait a moment, then try again.")
    return ("Couldn't connect to the server", "Try again in a moment.")


def friendly_listing_error(raw: str | None) -> str:
    """One plain sentence for a folder that couldn't be opened."""
    low = (raw or "").lower()
    if "no such" in low:
        return "This folder isn't on the server any more. It may have been moved or deleted."
    if "permission denied" in low:
        return "Your account on the server isn't allowed to open this folder."
    if "not connected" in low:
        return "You're not connected to the server right now."
    # FTP replies (ftplib puts the code first).
    if re.search(_TOO_MANY, low):
        return ("The server has too many connections open. Wait a moment, "
                "then try again.")
    if re.match(r"\s*421\b", low):
        return "The server closed the connection. Wait a moment, then try again."
    if re.match(r"\s*550\b", low):
        if re.search(r"not a directory|not a folder", low):
            return "This isn't a folder on the server."
        if re.search(r"denied|not allowed|not permitted|access", low):
            return "Your account on the server isn't allowed to open this folder."
        return ("The server wouldn't open this folder. It may have been moved, "
                "or your account may not be allowed in.")
    if re.match(r"\s*522\b", low) or "session reuse" in low:
        return ("The server refused the secure connection for this folder's list. "
                "Try again; if it keeps happening, ask your provider.")
    if re.search(_DATA_BLOCKED, low):
        return ("The server couldn't send this folder's list. A firewall may be "
                "blocking FTP's data connections.")
    if re.search(_CERT_UNTRUSTED + "|" + _CERT_EXPIRED + "|hostname mismatch", low):
        return ("The server's certificate wasn't accepted. Connect again from "
                "Settings to review it.")
    if re.search(r"timed out|timeout|reset|unreachable|refused|closed", low):
        return "The connection to the server dropped. Check your internet, then try again."
    if re.search(r"\bssl\b|\btls\b|eof occurred|unexpected eof", low):
        return ("The secure connection to the server dropped. Wait a moment, "
                "then try again.")
    headline, advice = friendly_error(raw)
    return f"{headline}. {advice}"
