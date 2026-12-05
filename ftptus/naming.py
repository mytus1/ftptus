"""Choosing a free name for "Keep both": 'Name (2).ext', 'Folder (2)'.

The same rules as the downloads' free_local_name in the main window, without
looking at any filesystem: the caller says which names are taken (on the
server, or on this computer, plus those other transfers will use).

Also: which names inside a folder download a drive that ignores case or
Unicode normalisation can't tell apart, and the names they get instead
(find_clashes).
"""
from __future__ import annotations

import itertools
import os
import unicodedata
from collections import deque
from collections.abc import Callable, Container, Iterable
from dataclasses import dataclass

NAME_MAX = 255          # bytes in one file name (Linux, and most servers)
_EXT_MAX = 16           # a longer "extension" is part of the name, not a type


def free_name(name: str, is_dir: bool,
              taken: Container[str] | Callable[[str], bool]) -> str:
    """`name` if it isn't taken, else the first of 'Name (2).ext',
    'Name (3).ext', ... that isn't.

    `taken` is a collection of names (anything `in` works on) or a function
    that says whether a name is taken.  A file keeps its extension at the end
    ('a (2).mkv'; only the last one: 'a.tar (2).gz'); a folder keeps its dots
    ('Show.S01 (2)'); a hidden name has no extension ('.hidden (2)'); an
    "extension" over 16 characters is treated as part of the name.  A long
    name is shortened (never in the middle of a character) so the result
    fits in NAME_MAX bytes of UTF-8.
    """
    is_taken = taken if callable(taken) else (lambda candidate: candidate in taken)
    if not is_taken(name):
        return name
    stem, ext = (name, "") if is_dir else os.path.splitext(name)
    if len(ext) > _EXT_MAX:
        stem, ext = name, ""
    for n in itertools.count(2):
        suffix = f" ({n}){ext}"
        room = max(1, NAME_MAX - len(suffix.encode()))
        short = stem.encode()[:room].decode("utf-8", "ignore") or stem[:1]
        candidate = short + suffix
        if not is_taken(candidate):
            return candidate
    raise AssertionError("unreachable")


# ---- names a drive can't tell apart ---------------------------------------------
# macOS drives (APFS, and HFS+) ignore case and Unicode normalisation by
# default: "ep.mkv" and "EP.mkv" are one file there, and so are "Café" written
# with a precomposed "é" and with "e" plus a combining accent.  A server folder
# may hold both.  lftp would write them to the same file: measured, one 7 MiB
# file matching neither original.  So the second and later of such names in a
# folder are saved under free names ("EP (2).mkv").
#
# APFS's case-insensitive comparison is Unicode's full case folding of the
# decomposed (NFD) name, which is what fold_key does: checked on APFS for
# "ß"/"ss", "ﬁ"/"fi", "ς"/"σ", "µ"/"μ", "ſ"/"s", the Kelvin sign/"k", and "İ",
# which is "i" with a combining dot above, not "i" (19 pairs, all as here).  A
# comparison looser than the drive's would only rename a name that didn't need it;
# a stricter one would let two files land on one.


def fold_key(name: str, *, case: bool = True, normalisation: bool = True) -> str:
    """`name` as a drive that ignores case (`case`) and/or Unicode
    normalisation (`normalisation`) compares it: two names with the same key
    are the same name there."""
    if normalisation:
        name = unicodedata.normalize("NFD", name)
    if case:
        name = name.casefold()
        if normalisation:
            name = unicodedata.normalize("NFD", name)
    return name


@dataclass(frozen=True)
class Clash:
    """A file or folder inside a folder download that must be saved under
    another name, because the drive would take its name for one beside it.

    Paths are tuples of names below the downloaded folder: `remote` as the
    server names it, `local` where it goes on this computer (its own new
    name last, and any renamed folder above it under that folder's new name).
    `kept` is the name beside it that keeps its own."""
    remote: tuple[str, ...]
    local: tuple[str, ...]
    is_dir: bool
    kept: str


def find_clashes(entries: Iterable[tuple[tuple[str, ...], bool]],
                 key: Callable[[str], str]) -> list[Clash]:
    """The entries of a folder listing (each: its path below the folder as a
    tuple of names, and whether it is a folder) that must be saved under
    another name on a drive that compares names by `key` (fold_key).

    In each folder, names with the same key are sorted (by code point, so
    the result never depends on the order the server listed them in) and
    the first keeps its name; each other one gets the first free "Name (2)"
    name (free_name) whose key is neither one of the folder's names on the
    server nor one given out before.  So the same listing always gives the
    same names: a download that is paused and continued, or started again
    after a restart, saves to the same names.

    Exception: a name that can't be used in a script or as a file name as
    it is (validation.is_safe_remote_name: control characters, direction
    overrides, bytes that aren't UTF-8) sorts first, so it keeps its own name
    whenever it can, and is made safe after the download as before.

    Returned parents first (a renamed folder before anything inside it), in
    the same stable order."""
    from .validation import is_safe_remote_name

    children: dict[tuple[str, ...], list[tuple[str, bool]]] = {}
    for parts, is_dir in entries:
        if not parts or any(not p or p in (".", "..") or "/" in p for p in parts):
            continue
        children.setdefault(parts[:-1], []).append((parts[-1], is_dir))
        if is_dir:
            children.setdefault(parts, [])

    clashes: list[Clash] = []
    local_of: dict[tuple[str, ...], tuple[str, ...]] = {(): ()}
    pending: deque[tuple[str, ...]] = deque([()])
    while pending:
        folder = pending.popleft()
        here = local_of[folder]
        listed = sorted(set(children.get(folder, ())),
                        key=lambda item: (is_safe_remote_name(item[0]), item[0], item[1]))
        taken = {key(name) for name, _ in listed}
        first: dict[str, str] = {}
        for name, is_dir in listed:
            k = key(name)
            if k not in first:
                first[k] = name
                local = here + (name,)
            else:
                try:
                    new = free_name(name, is_dir, lambda candidate: key(candidate) in taken)
                except UnicodeEncodeError:
                    # Bytes that aren't UTF-8: a drive that ignores case
                    # can't store the name at all (lftp.clash_plan leaves it).
                    new = name
                taken.add(key(new))
                local = here + (new,)
                clashes.append(Clash(folder + (name,), local, is_dir, first[k]))
            if is_dir:
                local_of[folder + (name,)] = local
                pending.append(folder + (name,))
    return clashes
