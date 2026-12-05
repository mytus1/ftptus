"""lftp's output on its way into a job's log, with the password taken out.

With Verbose logging on, lftp runs at `debug 8` (lftp.DEBUG_LEVEL), which
logs the commands it sends.  For FTP and FTPS that includes the password
in clear ("---> PASS <password>"): lftp only hides it when it believes the
password was never visible, and it counts the `open -u user,password` line
of the script, read from stdin, as visible.  (SFTP is shown as
"Password:XXXX" by lftp itself.)  So a verbose job's output goes through a
pipe to a thread here, which writes it to the log line by line with the
password replaced, before anything reaches the disk.
"""
from __future__ import annotations

import logging
import os
import re
import threading

log = logging.getLogger(__name__)

HIDDEN = "XXXX"

# lftp's own line for the FTP password, whatever follows PASS.
_PASS_LINE = re.compile(rb"^(.*?---> PASS ).*$", re.IGNORECASE)


def redact(line: bytes, secrets: tuple[bytes, ...]) -> bytes:
    """`line` (with its line break, if any) with each of `secrets` and the
    argument of any "---> PASS" replaced by HIDDEN."""
    end = b"\n" if line.endswith(b"\n") else b""
    body = line[:-1] if end else line
    match = _PASS_LINE.match(body)
    if match:
        body = match.group(1) + HIDDEN.encode()
    for secret in secrets:
        if secret:
            body = body.replace(secret, HIDDEN.encode())
    return body + end


def _forms(password: str) -> tuple[bytes, ...]:
    """The ways the password could be written out: as it is, and as UTF-8
    and Latin-1 bytes (lftp writes bytes; the log reads them as UTF-8)."""
    forms = {password.encode("utf-8", "surrogateescape")}
    try:
        forms.add(password.encode("latin-1"))
    except UnicodeEncodeError:
        pass
    # Longest first, so a password that contains another form is taken out
    # whole.
    return tuple(sorted(forms, key=len, reverse=True))


class RedactingPipe:
    """A pipe whose write end lftp gets as its stdout/stderr; a thread
    copies what arrives to `log_fd` (opened O_APPEND) with the password
    taken out.  close_write() after starting lftp; finish() once lftp has
    ended, before the log is closed."""

    def __init__(self, log_fd: int, password: str | None) -> None:
        # Its own copy of the log's descriptor (same open file, so O_APPEND
        # and the log's trimming still apply): closing the log can't leave
        # the thread writing to a number some other file has been given.
        self._log_fd = os.dup(log_fd)
        self._secrets = _forms(password) if password else ()
        read_fd, self.write_fd = os.pipe()
        self._reader = os.fdopen(read_fd, "rb", buffering=0)
        self._thread = threading.Thread(target=self._copy, name="lftp-log", daemon=True)
        self._thread.start()

    def close_write(self) -> None:
        """Close this process's copy of the write end (lftp keeps its own)."""
        if self.write_fd >= 0:
            try:
                os.close(self.write_fd)
            except OSError:
                pass
            self.write_fd = -1

    def _copy(self) -> None:
        pending = b""
        try:
            while True:
                chunk = self._reader.read(65536)
                if not chunk:
                    break
                pending += chunk
                *lines, pending = pending.split(b"\n")
                if lines:
                    self._write(b"".join(redact(ln + b"\n", self._secrets) for ln in lines))
            if pending:
                self._write(redact(pending, self._secrets))
        except (OSError, ValueError) as exc:
            log.debug("lftp log copy stopped: %s", exc)
        finally:
            for close in (self._reader.close, lambda: os.close(self._log_fd)):
                try:
                    close()
                except OSError:
                    pass

    def _write(self, data: bytes) -> None:
        while data:
            written = os.write(self._log_fd, data)
            data = data[written:]

    def finish(self, timeout: float = 1.0) -> None:
        """Wait for everything lftp wrote to reach the log.  lftp has ended,
        so the pipe is at its end unless a child (ssh) still holds it; then
        it is left behind after `timeout` (a daemon thread, which stops when
        that child does)."""
        self.close_write()
        self._thread.join(timeout)
        if self._thread.is_alive():
            log.debug("lftp log copy still running after lftp ended")
