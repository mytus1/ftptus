"""Names inside a folder download that the drive can't tell apart.

A drive that ignores case and Unicode normalisation (macOS's APFS, by
default) takes "ep.mkv" and "EP.mkv" for one file, and lftp then wrote both
to it.  naming.find_clashes picks new names for all but the first of such
names, lftp.build_script fetches those to their new names and mirrors the
rest without them, and JobManager lists the folder first on such a drive.

Offline: lftp is never run (Popen is a mock); test_lftp_ftp_live has the
real thing.
"""
from __future__ import annotations

import os
import random
import re
import unittest
from pathlib import Path
from unittest import mock

from ftptus import jobs, lftp
from ftptus.jobs import Phase
from ftptus.naming import Clash, find_clashes, fold_key
from tests.unit.test_jobs import StartTestCase, temp_dir

NFC_CAFE = "Caf\u00e9.txt"
NFD_CAFE = "Cafe\u0301.txt"


def entries(*paths: str) -> list[tuple[tuple[str, ...], bool]]:
    """Listing entries from "a/b" (a file) and "a/" (a folder) strings."""
    found = []
    for path in paths:
        is_dir = path.endswith("/")
        found.append((tuple(path.rstrip("/").split("/")), is_dir))
    return found


def renames(clashes: list[Clash]) -> dict[str, str]:
    return {"/".join(c.remote): "/".join(c.local) for c in clashes}


class FoldKeyTest(unittest.TestCase):
    """APFS's comparison, as measured on a Mac (see naming.fold_key)."""

    def test_what_apfs_takes_for_the_same_name(self):
        for a, b in (("ep.mkv", "EP.MKV"), (NFC_CAFE, NFD_CAFE), ("Stra\u00dfe", "STRASSE"),
                     ("\ufb01le", "file"), ("\u03c2", "\u03c3"), ("\u212a", "k"),
                     ("\u00c5", "A\u030a"), ("CAF\u00c9", "cafe\u0301")):
            with self.subTest(a=a, b=b):
                self.assertEqual(fold_key(a), fold_key(b))

    def test_what_it_tells_apart(self):
        for a, b in (("\u0130", "i"), ("ep.mkv", "ep.mkv "), ("a", "\u00e0")):
            with self.subTest(a=a, b=b):
                self.assertNotEqual(fold_key(a), fold_key(b))

    def test_only_what_the_drive_ignores(self):
        # A case-sensitive APFS volume still ignores normalisation.
        self.assertEqual(fold_key(NFC_CAFE, case=False), fold_key(NFD_CAFE, case=False))
        self.assertNotEqual(fold_key("EP", case=False), fold_key("ep", case=False))
        self.assertEqual(fold_key("EP", normalisation=False), fold_key("ep", normalisation=False))
        self.assertNotEqual(fold_key(NFC_CAFE, normalisation=False),
                            fold_key(NFD_CAFE, normalisation=False))


class FindClashesTest(unittest.TestCase):
    def test_nothing_alike_means_nothing_to_do(self):
        self.assertEqual(find_clashes(entries("a.txt", "b.txt", "Sub/", "Sub/a.txt"), fold_key),
                         [])

    def test_case(self):
        clashes = find_clashes(entries("ep.mkv", "EP.mkv"), fold_key)
        self.assertEqual(clashes, [Clash(("ep.mkv",), ("ep (2).mkv",), False, "EP.mkv")])

    def test_normalisation(self):
        clashes = find_clashes(entries(NFC_CAFE, NFD_CAFE), fold_key)
        # The decomposed "e" + accent sorts before the precomposed "é".
        self.assertEqual(clashes, [Clash((NFC_CAFE,), ("Caf\u00e9 (2).txt",), False, NFD_CAFE)])

    def test_folders_and_what_is_inside_them(self):
        clashes = find_clashes(entries("Season 1/", "Season 1/a.txt", "season 1/",
                                       "season 1/a.txt", "season 1/A.TXT", "season 1/Deep/",
                                       "season 1/Deep/x", "season 1/Deep/X"), fold_key)
        self.assertEqual(renames(clashes), {
            "season 1": "season 1 (2)",
            "season 1/a.txt": "season 1 (2)/a (2).txt",
            "season 1/Deep/x": "season 1 (2)/Deep/x (2)",
        })
        self.assertEqual([c.is_dir for c in clashes], [True, False, False])
        # Parents first.
        self.assertEqual(clashes[0].remote, ("season 1",))

    def test_a_folder_and_a_file(self):
        clashes = find_clashes(entries("notes/", "notes/a", "NOTES"), fold_key)
        self.assertEqual(renames(clashes), {"notes": "notes (2)"})
        self.assertEqual(clashes[0].kept, "NOTES")

    def test_three_names_at_once(self):
        clashes = find_clashes(entries("notes.txt", "Notes.txt", "NOTES.txt"), fold_key)
        self.assertEqual(renames(clashes), {"Notes.txt": "Notes (2).txt",
                                            "notes.txt": "notes (3).txt"})
        self.assertEqual({c.kept for c in clashes}, {"NOTES.txt"})

    def test_a_name_already_called_name_2(self):
        clashes = find_clashes(entries("ep.mkv", "EP.mkv", "ep (2).mkv", "EP (3).MKV"), fold_key)
        self.assertEqual(renames(clashes), {"ep.mkv": "ep (4).mkv"})

    def test_a_new_name_is_never_one_given_out_already(self):
        clashes = find_clashes(entries("a", "A", "b (2)", "B", "b"), fold_key)
        self.assertEqual(renames(clashes), {"a": "a (2)", "b": "b (3)"})
        locals_ = [c.local[-1] for c in clashes]
        self.assertEqual(len({fold_key(n) for n in locals_}), len(locals_))

    def test_the_same_names_whatever_order_the_server_lists_them_in(self):
        listing = entries("ep.mkv", "EP.mkv", "Ep.mkv", "ep (2).mkv", "Season 1/", "season 1/",
                          "season 1/x", "season 1/X", NFC_CAFE, NFD_CAFE, "Season 1/x")
        expected = find_clashes(listing, fold_key)
        shuffler = random.Random(1)
        for _ in range(20):
            shuffled = listing[:]
            shuffler.shuffle(shuffled)
            self.assertEqual(find_clashes(shuffled, fold_key), expected)
        # A name listed twice changes nothing.
        self.assertEqual(find_clashes(listing + listing, fold_key), expected)

    def test_only_what_this_drive_ignores_counts(self):
        listing = entries("ep.mkv", "EP.mkv", NFC_CAFE, NFD_CAFE)
        self.assertEqual(renames(find_clashes(
            listing, lambda n: fold_key(n, case=False))), {NFC_CAFE: "Caf\u00e9 (2).txt"})
        self.assertEqual(renames(find_clashes(
            listing, lambda n: fold_key(n, normalisation=False))), {"ep.mkv": "ep (2).mkv"})
        self.assertEqual(find_clashes(listing, lambda n: n), [])

    def test_an_unsafe_name_keeps_its_own_when_it_can(self):
        # "a\x01" can't go into a script, so it is the one mirror fetches;
        # make_names_safe renames it afterwards, as before.
        clashes = find_clashes(entries("ep.mkv", "EP\x1b.mkv", "Ep\x1b.mkv"), fold_key)
        self.assertEqual(renames(clashes), {"Ep\x1b.mkv": "Ep\x1b (2).mkv"})
        clashes = find_clashes(entries("x.txt", "X\x01.txt", "x\x01.txt"), fold_key)
        self.assertEqual([c.kept for c in clashes], ["X\x01.txt"])

    def test_paths_that_are_not_names_are_ignored(self):
        self.assertEqual(find_clashes([((), True), (("a", ""), False), ((".", "A"), False),
                                       (("..",), True), (("A",), False)], fold_key), [])


class ExcludePatternTest(unittest.TestCase):
    """lftp's mirror -x takes a POSIX extended regular expression."""

    NAMES = ["EP.mkv", "a+b (x).txt", "b[1].txt", "c]d}e{f.txt", "x\\y", "^$|*?.",
             "Caf\u00e9.txt", "\u65e5\u672c (2)", "100% real", "-x dash", 'q"uote']

    def test_it_matches_exactly_the_name(self):
        for name in self.NAMES:
            with self.subTest(name=name):
                pattern = lftp.exclude_pattern((name,), False)
                self.assertTrue(pattern.startswith("^") and pattern.endswith("$"))
                rx = re.compile(pattern)
                self.assertTrue(rx.search(name))
                for other in self.NAMES:
                    if other != name:
                        self.assertFalse(rx.search(other), other)
                self.assertFalse(rx.search(name + "x"))
                self.assertFalse(rx.search("x" + name))
                self.assertFalse(rx.search(name + "/"))

    def test_folders_have_a_trailing_slash(self):
        self.assertEqual(lftp.exclude_pattern(("season 1",), True), "^season 1/$")
        self.assertEqual(lftp.exclude_pattern(("Season 1", "EP.mkv"), False),
                         r"^Season 1/EP\.mkv$")

    def test_only_what_ere_gives_a_meaning_to_is_escaped(self):
        self.assertEqual(lftp.exclude_pattern(("a+b (x)[1]{2}.^$|*?\\",), False),
                         r"^a\+b \(x\)\[1]\{2}\.\^\$\|\*\?\\$")

    def test_characters_that_never_go_into_a_script_are_matched_loosely(self):
        pattern = lftp.exclude_pattern(("a\x01\x02b\u202ec",), False)
        self.assertEqual(pattern, "^a[^/]+b[^/]+c$")
        self.assertFalse(lftp.has_control_chars(pattern))
        self.assertFalse(lftp.has_direction_override(pattern))

    def test_quoted_for_lftp(self):
        self.assertEqual(lftp.quote(lftp.exclude_pattern(("EP.mkv",), False)), '"^EP\\\\.mkv$"')


class ClashScriptTest(unittest.TestCase):
    ARGS = dict(host="sftp.example.com", user="user", port=22, password="pw",
                remote_path="/data/Show", local_dir="/home/user/Downloads", local_name="Show",
                is_dir=True, segments=4, parallel=2)
    T = "/home/user/Downloads/Show"

    def script(self, clashes, **kw) -> list[str]:
        return lftp.build_script(**{**self.ARGS, **kw}, clashes=clashes).splitlines()

    def test_without_clashes_the_script_is_what_it_always_was(self):
        lines = self.script([])
        self.assertEqual(lines[-2:], [
            'mirror -c --parallel=2 --use-pget-n=4 --no-symlinks --no-perms "/data/Show" '
            f'"{self.T}"', "quit"])
        self.assertEqual(lftp.build_script(**self.ARGS), "\n".join(lines) + "\n")
        self.assertEqual(lftp.build_script(**{**self.ARGS, "is_dir": False}, clashes=[]),
                         lftp.build_script(**{**self.ARGS, "is_dir": False}))

    def test_the_new_names_are_fetched_first_then_the_rest_without_them(self):
        clashes = find_clashes(entries("ep.mkv", "EP.mkv", "Season 1/", "season 1/",
                                       "season 1/a.txt", "season 1/A.TXT", "x.txt"), fold_key)
        lines = self.script(clashes)
        opts = "-c --parallel=2 --use-pget-n=4 --no-symlinks --no-perms"
        self.assertEqual(lines[-5:], [
            f'pget -c -n 4 "/data/Show/ep.mkv" -o "{self.T}/ep (2).mkv" || exit 8',
            f'mirror {opts} -x "^a\\\\.txt$" "/data/Show/season 1" "{self.T}/season 1 (2)" '
            "|| exit 8",
            f'pget -c -n 4 "/data/Show/season 1/a.txt" -o "{self.T}/season 1 (2)/a (2).txt" '
            "|| exit 8",
            f'mirror {opts} -x "^ep\\\\.mkv$" -x "^season 1/$" "/data/Show" "{self.T}"',
            "quit"])
        self.assertEqual(lftp.CLASH_EXIT, 8)

    def test_deep_clashes_are_left_out_of_the_mirror_they_belong_to(self):
        clashes = find_clashes(entries("A/", "A/B/", "A/B/c", "A/B/C", "A/B/D/", "A/B/d/"),
                               fold_key)
        lines = self.script(clashes)
        self.assertIn('-x "^A/B/c$" -x "^A/B/d/$" "/data/Show" ', lines[-2])
        self.assertEqual(sum(ln.endswith("|| exit 8") for ln in lines), 2)

    def test_names_that_cant_go_into_a_script_are_left_out(self):
        # Two such names alike: the second can't be asked for.
        clashes = find_clashes(entries("a\x01b", "A\x01B", "bad\x1b/", "bad\x1b/ep",
                                       "bad\x1b/EP", "ok"), fold_key)
        plan = lftp.clash_plan(clashes)
        self.assertEqual(plan.fetched, [])
        self.assertEqual(["/".join(c.remote) for c in plan.left_out],
                         ["a\x01b", "bad\x1b/ep"])
        lines = self.script(clashes)
        self.assertIn('-x "^a[^/]+b$" -x "^bad[^/]+/ep$"', lines[-2])
        self.assertNotIn("|| exit", "\n".join(lines))
        self.assertFalse(any(lftp.has_control_chars(ln) for ln in lines))

    def test_nothing_is_planned_below_a_folder_left_out(self):
        clashes = find_clashes(entries("d\x01/", "D\x01/", "d\x01/x", "d\x01/X"), fold_key)
        plan = lftp.clash_plan(clashes)
        self.assertEqual([c.remote for c in plan.left_out], [("d\x01",)])
        self.assertEqual(plan.fetched, [])

    def test_names_that_are_not_utf8_are_left_to_the_drive(self):
        # APFS can't store them at all: jobs.unsaveable_names reports them.
        clashes = find_clashes(entries("\udcff/", "\udcff/a", "\udcff/A", "x\udce9", "X\udce9"),
                               fold_key)
        plan = lftp.clash_plan(clashes)
        self.assertEqual((plan.fetched, plan.left_out), ([], []))

    def test_unsafe_values_are_still_refused(self):
        bad = [Clash(("a",), ("a\n!sh",), False, "A")]
        self.assertEqual(lftp.clash_plan(bad).left_out, bad)
        with self.assertRaises(lftp.ScriptError):
            self.script([], remote_path="/data/\x01")


class ListScriptTest(unittest.TestCase):
    ARGS = dict(host="ftp.example.com", user="user", port=21, password='s3cr,"t',
                remote_path="/data/My Show [2024]", protocol="ftp")

    def test_it_lists_the_folder_connected_as_a_download_is(self):
        script = lftp.build_list_script(**self.ARGS)
        lines = script.splitlines()
        self.assertEqual(lines[-2:], ['find -l "/data/My Show [2024]"', "quit"])
        download = lftp.build_script(**self.ARGS, local_dir="/tmp", local_name="x", is_dir=True,
                                     segments=4, parallel=2).splitlines()
        self.assertEqual([ln for ln in lines if ln.startswith("open ")],
                         [ln for ln in download if ln.startswith("open ")])
        self.assertIn("set ftp:ssl-allow no", lines)

    def test_the_log_never_sees_the_password(self):
        shown = lftp.list_script_for_log(**self.ARGS)
        self.assertNotIn("s3cr", shown)
        self.assertIn(lftp.REDACTED, shown)

    def test_unsafe_values_are_refused(self):
        for bad in ({"remote_path": "/data/a\nb"}, {"remote_path": "relative"},
                    {"remote_path": "/data/\u202egpj.exe"}, {"host": "a b"}):
            with self.subTest(bad=bad), self.assertRaises(lftp.ScriptError):
                lftp.build_list_script(**{**self.ARGS, **bad})


class ParseListingTest(unittest.TestCase):
    def test_lftp_find_output(self):
        out = ["/data/Show/", "/data/Show/.hidden", "/data/Show/Season 1/",
               "/data/Show/Season 1/ep1.mkv", "/data/Show/a -> b", "/data/Show/x\udcff"]
        self.assertEqual(lftp.parse_listing(out, "/data/Show"), [
            ((".hidden",), False), (("Season 1",), True), (("Season 1", "ep1.mkv"), False),
            (("a -> b",), False), (("x\udcff",), False)])
        self.assertEqual(lftp.parse_listing([ln + "\n" for ln in out], "/data/Show/"),
                         lftp.parse_listing(out, "/data/Show"))

    def test_lines_that_are_not_paths_below_the_folder(self):
        out = ["find: Access failed: 550 (x)", "/data/Showtime/a", "/data/Show//a", "b.txt",
               "/data/Show/../etc", "/data/Show/a/./b", ""]
        self.assertEqual(lftp.parse_listing(out, "/data/Show"), [])

    def test_the_root_folder(self):
        self.assertEqual(lftp.parse_listing(["/", "/a/", "/a/b"], "/"),
                         [(("a",), True), (("a", "b"), False)])


class NameFoldingTest(unittest.TestCase):
    def test_it_agrees_with_the_drive_and_leaves_nothing_behind(self):
        folder = temp_dir(self)
        (folder / "Probe").write_bytes(b"")
        ignores_case = (folder / "probe").exists()
        (folder / NFC_CAFE).write_bytes(b"")
        ignores_form = (folder / NFD_CAFE).exists()
        before = sorted(os.listdir(folder))
        key = jobs.name_folding(folder)
        self.assertEqual(sorted(os.listdir(folder)), before)
        if not (ignores_case or ignores_form):
            self.assertIsNone(key)
            return
        self.assertIsNotNone(key)
        self.assertEqual(key("EP") == key("ep"), ignores_case)
        self.assertEqual(key(NFC_CAFE) == key(NFD_CAFE), ignores_form)

    def test_what_a_probe_sees(self):
        folder = temp_dir(self)
        cases = {(True, True): (True, True), (True, False): (True, False),
                 (False, True): (False, True)}
        for (case, form), want in cases.items():
            with self.subTest(case=case, form=form):
                def fake_lstat(path, case=case, form=form):
                    # Only the name exactly as written: this drive may fold.
                    name = Path(path).name
                    if name in os.listdir(folder):
                        return os.lstat(path)
                    made = [p for p in folder.iterdir() if p.name.startswith(jobs._PROBE)]
                    if name.endswith("a\u00e9") and case or name.endswith("e\u0301") and form:
                        return os.lstat(made[0])
                    return None
                with mock.patch.object(jobs, "_lstat", side_effect=fake_lstat):
                    key = jobs.name_folding(folder)
                self.assertEqual((key("EP") == key("ep"), key(NFC_CAFE) == key(NFD_CAFE)), want)
        with mock.patch.object(jobs, "_lstat", return_value=None):
            self.assertIsNone(jobs.name_folding(folder))
        self.assertEqual(os.listdir(folder), [])

    def test_a_folder_it_cant_write_to(self):
        missing = temp_dir(self) / "gone"
        with mock.patch.object(jobs.sys, "platform", "linux"), self.assertLogs(jobs.log, "INFO"):
            self.assertIsNone(jobs.name_folding(missing))
        with mock.patch.object(jobs.sys, "platform", "darwin"), self.assertLogs(jobs.log, "INFO"):
            self.assertIs(jobs.name_folding(missing), fold_key)


class NotesTest(unittest.TestCase):
    def test_one_name(self):
        note = jobs.clash_note([Clash(("EP.mkv",), ("EP (2).mkv",), False, "ep.mkv")])
        self.assertEqual(note, "Saved as \u201cEP (2).mkv\u201d: its name differs from "
                               "\u201cep.mkv\u201d only in capitals, and this drive treats them "
                               "as the same.")
        note = jobs.clash_note([Clash(("S", NFC_CAFE), ("S", "Caf\u00e9 (2).txt"), False,
                                      NFD_CAFE)])
        self.assertEqual(note, "Saved as \u201cS/Caf\u00e9 (2).txt\u201d: its name looks the "
                               f"same as \u201c{NFD_CAFE}\u201d, and this drive treats them as "
                               "the same.")

    def test_several_names(self):
        clashes = [Clash((f"x{i}",), (f"x{i} (2)",), False, f"X{i}") for i in range(5)]
        self.assertEqual(jobs.clash_note(clashes),
                         "5 items inside were saved under new names, because this drive treats "
                         "them as the same as names beside them that differ only in capitals: "
                         "\u201cx0 (2)\u201d, \u201cx1 (2)\u201d, \u201cx2 (2)\u201d and 2 more.")
        mixed = clashes[:1] + [Clash((NFC_CAFE,), ("Caf\u00e9 (2).txt",), False, NFD_CAFE)]
        self.assertIn("that look the same or differ only in capitals: ", jobs.clash_note(mixed))
        self.assertEqual(jobs.clash_note([]), "")

    def test_names_are_shown_safely(self):
        note = jobs.left_out_note([Clash(("bad\x1b[2J", "a\u202eb"), ("bad\x1b[2J", "a\u202eb (2)"),
                                         False, "A\u202eB")])
        self.assertTrue(note.startswith("\u201cbad_[2J/a_b\u201d wasn't saved: its name "
                                        "differs from \u201cA_B\u201d only in capitals"), note)
        self.assertNotIn("\x1b", note)
        self.assertNotIn("\u202e", note)
        many = jobs.left_out_note([Clash((f"a\x01{i}",), (f"a\x01{i} (2)",), False, "A")
                                   for i in range(4)])
        self.assertTrue(many.startswith("4 items weren't saved, because this drive treats their "
                                        "names as the same as names beside them, and they can't "
                                        "be renamed safely: \u201ca_0\u201d"), many)
        self.assertIn("and 1 more. Rename them on the server", many)
        self.assertEqual(jobs.left_out_note([]), "")

    def test_left_out_exactly(self):
        listing = entries("a\x01b", "A\x01B", "axb", "Sub/", "Sub/q\x01", "Sub/Q\x01")
        plan = lftp.clash_plan(find_clashes(listing, fold_key))
        self.assertEqual(len(plan.left_out), 2)
        # "^a[^/]+b$" would leave out "axb" too.
        self.assertFalse(jobs.left_out_exactly(plan, listing))
        listing = [e for e in listing if e[0] != ("axb",)]
        self.assertTrue(jobs.left_out_exactly(plan, listing))


class MakeNamesSafeOnAFoldingDriveTest(unittest.TestCase):
    def test_a_rename_never_lands_on_a_name_already_there(self):
        root = temp_dir(self)
        (root / "A_").write_bytes(b"keep me")
        (root / "a\x01").write_bytes(b"renamed")
        renamed = jobs.make_names_safe(root, fold_key)
        self.assertEqual(renamed, [("a\ufffd", "a_ (2)")])
        self.assertEqual((root / "A_").read_bytes(), b"keep me")
        self.assertEqual((root / "a_ (2)").read_bytes(), b"renamed")


class ClashJobTest(StartTestCase):
    """JobManager on a drive that can't tell some names apart: the folder is
    listed first, then downloaded with the new names."""

    def setUp(self):
        super().setUp()
        self.folding.return_value = fold_key
        self.enterContext(mock.patch.object(jobs, "count_ssh_children", return_value=0))
        # The Mac's lftp reaper would be started with the same (mock) Popen.
        self.enterContext(mock.patch.object(lftp, "process_started"))
        self.enterContext(mock.patch.object(lftp, "process_ended"))
        self.job = self.start(name="Show", remote_path="/data/Show", is_dir=True)
        self.target = self.dest / "Show"

    def listed(self, *paths: str, code: int = 0) -> None:
        """lftp's listing ends, having printed `paths` (below /data/Show)."""
        listing = self.logs / f"{self.job.id}.list"
        self.assertTrue(listing.exists())
        with open(listing, "wb") as fh:
            fh.write(b"/data/Show/\n")
            for path in paths:
                fh.write(f"/data/Show/{path}\n".encode("utf-8", "surrogateescape"))
        self.popen.return_value.poll.return_value = code
        self.manager._poll_running()

    def lftp_ends(self, code: int = 0) -> None:
        self.popen.return_value.poll.return_value = None
        self.manager._poll_running()
        self.popen.return_value.poll.return_value = code
        self.manager._poll_running()

    def test_it_lists_the_folder_first(self):
        self.assertIs(self.job.phase, Phase.DOWNLOADING)
        self.assertEqual(self.popen.call_count, 1)
        text = self.stdin_text()
        self.assertTrue(text.endswith('find -l "/data/Show"\nquit\n'), text)
        self.assertIn('open -u "user,hunter2,\\"x" -p 2222 sftp://sftp.example.com', text)
        # The listing goes to its own private file, lftp's complaints to the log.
        kwargs = self.popen.call_args.kwargs
        self.assertNotEqual(kwargs["stdout"], kwargs["stderr"])
        listing = self.logs / f"{self.job.id}.list"
        self.assertEqual(os.stat(listing).st_mode & 0o777, 0o600)
        log_text = Path(self.job.log_path).read_text()
        self.assertIn('find -l "/data/Show"', log_text)
        self.assertNotIn("hunter2", log_text)

    def test_then_downloads_with_the_new_names_and_says_so(self):
        self.listed("ep.mkv", "EP.mkv", "Season 1/", "Season 1/a.txt", "Season 1/A.txt", "x")
        self.assertEqual(self.popen.call_count, 2)
        self.assertFalse((self.logs / f"{self.job.id}.list").exists())
        text = self.stdin_text()
        self.assertIn(f'pget -c -n 16 "/data/Show/ep.mkv" -o "{self.target}/ep (2).mkv" '
                      "|| exit 8", text)
        self.assertIn(f'pget -c -n 16 "/data/Show/Season 1/a.txt" -o '
                      f'"{self.target}/Season 1/a (2).txt" || exit 8', text)
        self.assertIn('-x "^ep\\\\.mkv$" -x "^Season 1/a\\\\.txt$" "/data/Show"', text)
        # pget's folders are made first.
        self.assertTrue((self.target / "Season 1").is_dir())
        self.assertIs(self.job.phase, Phase.DOWNLOADING)

        self.lftp_ends(0)
        self.assertIs(self.job.phase, Phase.DONE)
        self.assertEqual(self.job.note,
                         "2 items inside were saved under new names, because this drive treats "
                         "them as the same as names beside them that differ only in capitals: "
                         "\u201cep (2).mkv\u201d, \u201cSeason 1/a (2).txt\u201d.")
        self.assertEqual(self.manager._clashes, {})
        self.assertEqual(self.manager._folding, {})

    def test_nothing_alike_downloads_as_always(self):
        self.listed("a.txt", "Sub/", "Sub/b.txt")
        self.assertTrue(self.stdin_text().endswith(
            'mirror -c --parallel=2 --use-pget-n=16 --no-symlinks --no-perms "/data/Show" '
            f'"{self.target}"\nquit\n'))
        self.lftp_ends(0)
        self.assertIs(self.job.phase, Phase.DONE)
        self.assertEqual(self.job.note, "")

    def test_a_listing_that_fails_fails_the_job(self):
        with open(self.job.log_path, "a") as fh:
            fh.write("find: Login failed: 530 Login incorrect.\n")
        self.listed(code=1)
        self.assertIs(self.job.phase, Phase.FAILED)
        self.assertIn("530 Login incorrect", self.job.error)
        self.assertEqual(self.popen.call_count, 1)
        self.assertFalse((self.logs / f"{self.job.id}.list").exists())

    def test_a_new_name_that_fails_fails_the_job(self):
        self.listed("ep.mkv", "EP.mkv")
        with open(self.job.log_path, "a") as fh:
            fh.write("pget: Access failed: 550 No such file or directory.\n")
        self.lftp_ends(lftp.CLASH_EXIT)
        self.assertIs(self.job.phase, Phase.FAILED)

    def test_names_left_out_end_done_with_a_note(self):
        self.listed("ep\x01", "EP\x01", "x")
        self.assertIn('-x "^ep[^/]+$" "/data/Show"', self.stdin_text())
        self.lftp_ends(0)
        self.assertIs(self.job.phase, Phase.DONE)
        self.assertTrue(self.job.note.startswith("\u201cep_\u201d wasn't saved"), self.job.note)

    def test_a_name_that_cant_be_left_out_exactly_fails(self):
        with self.assertLogs(jobs.log, "WARNING"):
            self.listed("ep\x01", "EP\x01", "epx")
        self.assertIs(self.job.phase, Phase.FAILED)
        self.assertEqual(self.job.error, jobs.CLASH_UNSAFE)
        self.assertEqual(self.popen.call_count, 1)

    def test_pausing_while_listing_forgets_the_listing(self):
        listing = self.logs / f"{self.job.id}.list"
        self.assertTrue(listing.exists())
        with mock.patch.object(jobs.os, "getpgid", side_effect=OSError):
            self.manager.pause(self.job.id)
        self.assertIs(self.job.phase, Phase.PAUSED)
        self.assertFalse(listing.exists())
        self.assertEqual((self.manager._listings, self.manager._folding), ({}, {}))
        # Continue lists it again: the same names come out of the same listing.
        self.manager.enqueue_again(self.job.id)
        self.manager._start_due()
        self.assertTrue(self.stdin_text().endswith('find -l "/data/Show"\nquit\n'))
        self.listed("ep.mkv", "EP.mkv")
        first = self.stdin_text()
        with mock.patch.object(jobs.os, "getpgid", side_effect=OSError):
            self.manager.pause(self.job.id)
        self.manager.enqueue_again(self.job.id)
        self.manager._start_due()
        self.listed("EP.mkv", "ep.mkv")
        self.assertEqual(self.stdin_text(), first)

    def test_a_note_already_there_is_kept(self):
        self.job.note = "Saved as \u201cShow (2)\u201d: something called \u201cShow\u201d appeared."
        self.listed("ep.mkv", "EP.mkv")
        self.lftp_ends(0)
        self.assertTrue(self.job.note.startswith("Saved as \u201cShow (2)\u201d"), self.job.note)
        self.assertIn(" Saved as \u201cep (2).mkv\u201d: its name differs", self.job.note)

    def test_a_single_file_is_never_listed(self):
        self.manager.cancel(self.job.id)
        job = self.start(name="b.mkv", remote_path="/data/b.mkv", is_dir=False)
        self.assertIs(job.phase, Phase.DOWNLOADING)
        self.assertIn('pget -c -n 16 "/data/b.mkv"', self.stdin_text())

    def test_old_listings_are_removed_at_startup(self):
        stale = self.logs / "0123456789ab.list"
        stale.write_bytes(b"/data/Show/x\n")
        other = self.logs / "not.a.job.list"
        other.write_bytes(b"")
        self.manager._housekeeping()
        self.assertFalse(stale.exists())
        self.assertTrue(other.exists())


class NoClashJobTest(StartTestCase):
    """A drive that tells every name apart (Linux's ext4, btrfs): no listing,
    the script as it always was."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(lftp, "process_started"))

    def test_no_listing(self):
        job = self.start(name="Show", remote_path="/data/Show", is_dir=True)
        self.assertEqual(self.popen.call_count, 1)
        self.assertTrue(self.stdin_text().endswith(
            'mirror -c --parallel=2 --use-pget-n=16 --no-symlinks --no-perms "/data/Show" '
            f'"{self.dest}/Show"\nquit\n'))
        self.assertEqual(list(self.logs.glob("*.list")), [])
        self.assertIs(job.phase, Phase.DOWNLOADING)


if __name__ == "__main__":
    unittest.main()
