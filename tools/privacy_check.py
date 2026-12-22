#!/usr/bin/env python3
"""Keep personal details out of the repository.

The words to look for are themselves personal, so they are never committed:
list them, one per line, in a file called .privacy-words at the top of the
repository (git ignores it).  Put in anything that would identify you: your
real name, e-mail addresses, user names, server host names, the computer's
name, your home folder's path, private IP addresses, names of your own files.
Lines starting with # are comments.  Matching ignores case, accented letters
included.

    python3 tools/privacy_check.py             # the files as they are now
    python3 tools/privacy_check.py --history   # every commit: files, messages, authors
    python3 tools/privacy_check.py --staged    # what the next commit adds (pre-commit hook)
    python3 tools/privacy_check.py --message F # a commit message file (commit-msg hook)
    python3 tools/privacy_check.py --push      # what a push sends (pre-push hook, refs on stdin)

Without .privacy-words it still flags e-mail addresses other than GitHub
no-reply and example ones.  A line that is not personal but trips a check can
be let through by putting "privacy: ok" on it.  Exits with status 1 when
something is found.  tools/install-hooks.sh runs it before every commit and
before every push (the push check reads every commit about to leave this
computer: files, file names, messages, authors, and tags pushed).
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

WORDS_FILE = ".privacy-words"
ALLOW_MARK = b"privacy: ok"

# Addresses that are fine in public: GitHub's no-reply form, the reserved
# example domains, OpenSSH algorithm names (aes128-gcm@openssh.com) and the
# assistant's co-author trailer.
_EMAIL = re.compile(rb"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_FINE_EMAIL = re.compile(
    rb"@(users\.noreply\.github\.com|([a-z0-9-]+\.)*example\.(com|org|net)"
    rb"|[a-z0-9.-]*\.example|openssh\.com|anthropic\.com|localhost)$", re.IGNORECASE)


def git(*args: str | bytes, data: bytes | None = None) -> bytes:
    return subprocess.run(("git", *args), input=data, capture_output=True, check=True).stdout


def repo_roots() -> list[Path]:
    """This worktree's top, then the main checkout's (worktrees share it)."""
    top = Path(git("rev-parse", "--show-toplevel").decode().strip())
    common = Path(git("rev-parse", "--git-common-dir").decode().strip())
    if not common.is_absolute():
        common = (top / common).resolve()
    roots = [top]
    if common.name == ".git" and common.parent != top:
        roots.append(common.parent)
    return roots


def fold(text: str) -> str:
    """For comparing without case, and with an accent written either way (a
    Mac may store "é" as "e" and an accent)."""
    if text.isascii():
        return text.lower()
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())


def shown(path: bytes) -> str:
    """A path as text any terminal can print; odd bytes become \\xNN."""
    return path.decode("utf-8", "backslashreplace")


def load_words() -> list[str]:
    for root in repo_roots():
        path = root / WORDS_FILE
        if path.is_file():
            words = []
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    words.append(fold(line))
            return words
    return []


class Scanner:
    def __init__(self, words: list[str]) -> None:
        self.words = words
        self.found = 0

    def text(self, where: str, data: bytes) -> None:
        """Report each line of `data` holding a listed word or an e-mail address."""
        for number, line in enumerate(data.splitlines(), 1):
            if ALLOW_MARK in line:
                continue
            low = fold(line.decode("utf-8", "replace"))
            hits = [w for w in self.words if w in low]
            hits += [m.group().decode(errors="replace") for m in _EMAIL.finditer(line)
                     if not _FINE_EMAIL.search(m.group())]
            if hits:
                self.found += 1
                print(f"{where}:{number}: {', '.join(sorted(set(hits)))}", flush=True)

    def name(self, where: str, path: bytes) -> None:
        # One line whatever is in it: a name may hold a line break.
        self.text(f"({where}) {shown(path)}", b" ".join(path.splitlines()))


def scan_tree(s: Scanner) -> None:
    for path in git("ls-files", "-z").split(b"\0"):
        if not path:
            continue
        s.name("file name", path)
        p = Path(os.fsdecode(path))
        if p.is_file() and not p.is_symlink():
            s.text(shown(path), p.read_bytes())


def scan_staged(s: Scanner) -> None:
    for path in git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").split(b"\0"):
        if path:
            s.name("file name", path)
            s.text(f"{shown(path)} (staged)", git("show", b":" + path))
    ident = git("var", "GIT_AUTHOR_IDENT")
    s.text("(commit author)", ident.rsplit(b">", 1)[0] + b">")


def names_in(revs: tuple[str, ...]) -> set[bytes]:
    """Every path any of these commits adds, changes or removes.  Compared with
    each parent and without following renames, so a name is found whichever
    commit it came, went or was merged in."""
    commits = git("rev-list", *revs)
    return set(git("diff-tree", "--stdin", "--root", "-r", "-m", "--no-renames", "--name-only",
                   "--no-commit-id", "-z", data=commits).split(b"\0")) - {b""}


def scan_history(s: Scanner, revs: tuple[str, ...] = ("--all",), tags: bool = True) -> None:
    """Every commit reachable from `revs` (default: all of them): files,
    file names, authors, committers, messages; and the tags, unless `tags`
    is False."""
    for path in sorted(names_in(revs)):
        s.name("file name in history", path)
    # Git lists each content once, under one of the names it has had.
    blobs = []
    for line in git("rev-list", "--objects", *revs).split(b"\n"):
        sha, _, path = line.partition(b" ")
        if path:
            blobs.append((sha.decode(), path))
    kinds = git("cat-file", "--batch-check=%(objectname) %(objecttype)",
                data="\n".join(sha for sha, _ in blobs).encode()).decode().split("\n")
    is_blob = {line.split()[0] for line in kinds if line.endswith(" blob")}
    for sha, path in blobs:
        if sha in is_blob:
            s.text(f"{shown(path)} @ blob {sha[:10]}", git("cat-file", "blob", sha))
    log = git("log", *revs, "--format=%H%x00%an <%ae>%x00%cn <%ce>%x00%B%x01")
    for record in log.split(b"\x01"):
        parts = record.strip(b"\n").split(b"\x00")
        if len(parts) == 4:
            sha = parts[0].decode()[:10]
            s.text(f"(author of {sha})", parts[1])
            s.text(f"(committer of {sha})", parts[2])
            s.text(f"(message of {sha})", parts[3])
    if tags:
        for tag in git("tag", "-l").decode().split():
            s.text(f"(tag {tag})", git("cat-file", "-p", tag))


ZERO = "0" * 40


def scan_push(s: Scanner, refs: str) -> None:
    """What a push sends, from the lines git gives the pre-push hook
    ("<local ref> <local sha> <remote ref> <remote sha>"): every commit
    reachable from what is pushed that the remote doesn't have yet (all of
    them for a new branch or a new repository), and any tag pushed."""
    revs: list[str] = []
    for line in refs.splitlines():
        parts = line.split()
        if len(parts) != 4 or parts[1].strip("0") == "":
            continue                                    # a deletion sends nothing
        local_ref, local_sha, _remote_ref, remote_sha = parts
        revs.append(local_sha)
        if remote_sha.strip("0") and git("cat-file", "-t", remote_sha).strip() == b"commit":
            revs.append(f"^{remote_sha}")
        if local_ref.startswith("refs/tags/"):
            s.text(f"(tag {local_ref[10:]})", git("cat-file", "-p", local_sha))
    if any(not r.startswith("^") for r in revs):
        scan_history(s, tuple(revs), tags=False)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--history", action="store_true", help="also scan every commit")
    mode.add_argument("--staged", action="store_true", help="scan what the next commit adds")
    mode.add_argument("--message", metavar="FILE", help="scan a commit message file")
    mode.add_argument("--push", action="store_true",
                      help="scan what a push sends (pre-push hook: refs on stdin)")
    args = ap.parse_args(argv)

    words = load_words()
    if not words:
        print(f"note: no {WORDS_FILE} found, so only e-mail addresses are checked. "
              f"List your personal words in {WORDS_FILE} (one per line).", file=sys.stderr)
    s = Scanner(words)
    if args.message:
        s.text("(commit message)", Path(args.message).read_bytes())
    elif args.push:
        scan_push(s, sys.stdin.read())
    elif args.staged:
        scan_staged(s)
    else:
        scan_tree(s)
        if args.history:
            scan_history(s)
    if s.found:
        print(f"\nprivacy check: {s.found} line(s) above may identify you. Remove them, or put "
              f"'privacy: ok' on a line that isn't personal.", file=sys.stderr)
        return 1
    if args.push:
        print("privacy check: nothing personal in this push")
    elif not args.staged and not args.message:
        print("privacy check: nothing personal found"
              + (" (files and every commit)" if args.history else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
