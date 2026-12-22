"""logfilter: lftp's verbose output reaches the job log without the password."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from ftptus.logfilter import HIDDEN, MAX_LINE, RedactingPipe, redact

PW = 'pa,ss "w\\rd'


class RedactTest(unittest.TestCase):
    def test_ftp_pass_line_is_hidden_whatever_follows(self):
        for given in (PW, "other", "", "XXXX"):
            with self.subTest(given=given):
                line = f"---> PASS {given}\n".encode()
                self.assertEqual(redact(line, ()), b"---> PASS XXXX\n")

    def test_pass_line_with_a_prefix_keeps_the_prefix(self):
        self.assertEqual(redact(b"[123] ---> pass hunter2", ()), b"[123] ---> pass XXXX")

    def test_the_password_is_taken_out_anywhere(self):
        line = f"<--- 530 Login incorrect for {PW} (again {PW})\n".encode()
        self.assertEqual(redact(line, (PW.encode(),)),
                         f"<--- 530 Login incorrect for {HIDDEN} (again {HIDDEN})\n".encode())

    def test_other_lines_are_unchanged(self):
        for line in (b"---> USER tester\n", b"<--- 230 Login successful.\n", b"no newline"):
            with self.subTest(line=line):
                self.assertEqual(redact(line, (PW.encode(),)), line)


class RedactingPipeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = self.tmp / "job.log"
        self.fd = os.open(self.log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        self.addCleanup(self._close)

    def _close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass

    def feed(self, chunks: list[bytes], password: str | None = PW) -> bytes:
        pipe = RedactingPipe(self.fd, password)
        writer = os.dup(pipe.write_fd)       # stands in for lftp's copy
        pipe.close_write()
        for chunk in chunks:
            os.write(writer, chunk)
        os.close(writer)
        pipe.finish()
        return self.log.read_bytes()

    def test_lines_arrive_in_order_with_the_password_hidden(self):
        out = self.feed([b"---> USER tester\n", f"---> PASS {PW}\n".encode(),
                         b"<--- 230 ok\n", b"last line, no break"])
        self.assertEqual(out, b"---> USER tester\n---> PASS XXXX\n<--- 230 ok\n"
                              b"last line, no break")

    def test_a_password_split_across_writes_is_still_hidden(self):
        text = f"note {PW} end\n".encode()
        chunks = [text[i:i + 3] for i in range(0, len(text), 3)]
        out = self.feed(chunks)
        self.assertNotIn(PW.encode(), out)
        self.assertEqual(out, f"note {HIDDEN} end\n".encode())

    def test_oversize_record_is_discarded_whole_then_normal_redaction_resumes(self):
        out = self.feed([b"first\n" + b"a" * (MAX_LINE - 2), PW.encode(), b"x" * MAX_LINE,
                         b"\n---> PASS secret\nlast"])
        self.assertEqual(out, b"first\n[Long log line omitted]\n---> PASS XXXX\nlast")

    def test_a_password_that_is_not_ascii_is_hidden(self):
        pw = "pässwörd"
        out = self.feed([f"echo {pw}\n".encode()], password=pw)
        self.assertEqual(out, f"echo {HIDDEN}\n".encode())

    def test_without_a_password_only_pass_lines_change(self):
        out = self.feed([b"---> PASS anonymous@\n", b"<--- 230\n"], password=None)
        self.assertEqual(out, b"---> PASS XXXX\n<--- 230\n")

    def test_closing_the_log_never_lets_the_copy_write_elsewhere(self):
        pipe = RedactingPipe(self.fd, PW)
        writer = os.dup(pipe.write_fd)
        pipe.close_write()
        os.write(writer, b"first\n")
        os.close(self.fd)                    # the job's log is closed early
        other = self.tmp / "other"
        self.fd = os.open(other, os.O_WRONLY | os.O_CREAT, 0o600)   # may reuse the number
        os.write(writer, b"second\n")
        os.close(writer)
        pipe.finish()
        self.assertEqual(other.read_bytes(), b"")
        self.assertEqual(self.log.read_bytes(), b"first\nsecond\n")

    def test_finish_returns_while_a_child_still_holds_the_pipe(self):
        pipe = RedactingPipe(self.fd, PW)
        writer = os.dup(pipe.write_fd)       # never closed in time
        self.addCleanup(os.close, writer)
        pipe.close_write()
        pipe.finish(timeout=0.2)             # must not hang


if __name__ == "__main__":
    unittest.main()
