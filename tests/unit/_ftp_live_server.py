"""A pyftpdlib server for test_lftp_ftp_live.py and test_lftp_upload_live.py,
run in its own process.

Not a test module (the name doesn't start with "test").  The test starts it
with `python -I`, writes its settings as one JSON object to stdin, and reads
{"port": N} from the first line of stdout.  Every command the server receives
and every connection it refuses for being over max_cons_per_ip is appended
to the `events` file as a JSON line.  The test kills it when done.

In its own process so that a crash in pyOpenSSL (seen with pyOpenSSL 26.4 /
pyftpdlib 2.2 when a client drops a TLS handshake: pyftpdlib handles the EOF
twice and frees the connection twice) can't take the test runner with it.
The handshake guard below avoids that crash in the first place.

Settings: root, user, password, tls (null, "explicit" or "implicit"),
certfile, tls_required (bool), max_cons_per_ip (int), rate (bytes per second
per data connection the server sends, 0 = unthrottled), upload_rate (the same
for what it receives), perm (pyftpdlib permissions, default "elr": read only;
"elradfmwMT" lets the account write), tls_max (null, or "1.2" to offer
nothing newer than TLS 1.2), odd_name (null, or [stored, shown]: the file
`stored` is listed and served as `shown`, a name that may hold bytes that
aren't UTF-8 as surrogateescape characters; this computer may not be able
to store such a name itself), odd_names (a list of such pairs: each file or
folder `stored` anywhere in the tree is shown as its `shown`, so a server on
a disk that ignores case can still offer "ep.mkv" beside "EP.mkv"), events
(path).
"""
from __future__ import annotations

import json
import logging
import sys
import time

from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import DTPHandler, FTPHandler, ThrottledDTPHandler
from pyftpdlib.servers import FTPServer


def main() -> None:
    conf = json.loads(sys.stdin.readline())
    logging.getLogger("pyftpdlib").setLevel(logging.CRITICAL)
    events = open(conf["events"], "a", buffering=1, encoding="utf-8")

    def record(**event) -> None:
        events.write(json.dumps(event) + "\n")

    tls = conf.get("tls")
    if tls:
        from pyftpdlib.handlers import TLS_DTPHandler, TLS_FTPHandler
        control_base, data_base = TLS_FTPHandler, TLS_DTPHandler
    else:
        control_base, data_base = FTPHandler, DTPHandler

    class Guarded:
        """Ignore TLS handshake events once the channel is closed."""

        def _do_ssl_handshake(self):
            if self._closed:
                return
            super()._do_ssl_handshake()

    class Compliant:
        """pyftpdlib 2.2 sends no final reply for a RETR that is stopped (ABOR,
        or the client closing the data connection, e.g. mid TLS handshake)
        before its first byte, although the RETR already had its 1xx reply.
        lftp then waits for that reply until net:timeout (lftp.py has the
        measurements).  Answer 426 the way RFC 959 servers do, so the tests
        measure lftp, not that bug."""

        def close(self):
            if (not self._closed and getattr(self, "file_obj", None) is not None
                    and not self.transfer_finished and not self._resp
                    and self.get_transmitted_bytes() == 0):
                self._resp = ("426 Transfer aborted; 0 bytes transmitted.",
                              logging.getLogger("pyftpdlib").debug)
            super().close()

    data_bases = (Compliant, data_base)
    attrs: dict = {}
    if conf.get("rate") or conf.get("upload_rate"):
        # Throttled under TLS_DTPHandler's encryption, or on its own.
        data_bases = ((Compliant, data_base, ThrottledDTPHandler) if tls
                      else (Compliant, ThrottledDTPHandler))
        attrs["write_limit"] = int(conf.get("rate") or 0)
        attrs["read_limit"] = int(conf.get("upload_rate") or 0)
    if tls:
        data_bases = (Guarded, *data_bases)
    data_handler = type("Data", data_bases, attrs)

    class Control(*((Guarded,) if tls else ()), control_base):
        dtp_handler = data_handler
        banner = "test server"
        unicode_errors = "surrogateescape"

        def pre_process_command(self, line, cmd, arg):
            record(cmd=cmd, arg=arg)
            return super().pre_process_command(line, cmd, arg)

        def handle_max_cons_per_ip(self):
            record(refused=time.monotonic())
            return super().handle_max_cons_per_ip()

    pairs = [tuple(pair) for pair in conf.get("odd_names") or ()]
    if conf.get("odd_name"):
        pairs.append(tuple(conf["odd_name"]))
    if pairs:
        Control.abstracted_fs = _odd_name_fs(pairs)
    if tls:
        Control.certfile = conf["certfile"]
        Control.keyfile = None
        Control.ssl_context = None
        if conf.get("tls_max") == "1.2":
            from OpenSSL import SSL
            Control.get_ssl_context().set_max_proto_version(SSL.TLS1_2_VERSION)
        Control.tls_control_required = Control.tls_data_required = bool(conf.get("tls_required"))
        if tls == "implicit":
            # TLS from the first byte: the handshake, then the 220 banner.
            def handle(self):
                self.secure_connection(self.ssl_context)

            def handle_ssl_established(self):
                control_base.handle(self)
            Control.handle = handle
            Control.handle_ssl_established = handle_ssl_established

    authorizer = DummyAuthorizer()
    authorizer.add_user(conf["user"], conf["password"], conf["root"],
                        perm=conf.get("perm") or "elr")
    if conf.get("anonymous"):
        authorizer.add_anonymous(conf["root"])      # guests: read only
    Control.authorizer = authorizer
    server = FTPServer(("127.0.0.1", 0), Control)
    server.max_cons_per_ip = int(conf.get("max_cons_per_ip") or 0)
    print(json.dumps({"port": server.address[1]}), flush=True)
    server.serve_forever(timeout=0.1, handle_exit=True)


def _odd_name_fs(pairs: list[tuple[str, str]]):
    """A filesystem that lists and serves each file or folder named
    `stored` as its `shown` (whole path components only)."""
    from pyftpdlib.filesystems import AbstractedFS
    to_real = {shown: stored for stored, shown in pairs}
    to_shown = {stored: shown for stored, shown in pairs}
    raw = [(stored.encode(), shown.encode("utf-8", "surrogateescape"))
           for stored, shown in pairs]

    def mapped(path: str, table: dict[str, str]) -> str:
        return "/".join(table.get(part, part) for part in path.split("/"))

    def real(path: str) -> str:
        return mapped(path, to_real)

    class OddNameFS(AbstractedFS):
        def listdir(self, path):
            return [to_shown.get(n, n) for n in super().listdir(real(path))]

        def ftp2fs(self, ftppath):
            # Relative names are joined to the current folder (a shown name).
            return super().ftp2fs(real(self.ftpnorm(ftppath)))

        def fs2ftp(self, fspath):
            return mapped(super().fs2ftp(fspath), to_shown)

        def lstat(self, path):
            return super().lstat(real(path))

        def stat(self, path):
            return super().stat(real(path))

        def _shown_line(self, line: bytes) -> bytes:
            # The name is the end of the line, before its line break.
            body = line.rstrip(b"\r\n")
            for stored, shown in raw:
                if body.endswith((b" " + stored, b";" + stored, b"=" + stored)):
                    return body[:-len(stored)] + shown + line[len(body):]
            return line

        def format_list(self, basedir, listing, ignore_err=True):
            for line in super().format_list(basedir, [real(n) for n in listing], ignore_err):
                yield self._shown_line(line)

        def format_mlsx(self, basedir, listing, perms, facts, ignore_err=True):
            for line in super().format_mlsx(basedir, [real(n) for n in listing], perms, facts,
                                            ignore_err):
                yield self._shown_line(line)

    return OddNameFS


if __name__ == "__main__":
    main()
