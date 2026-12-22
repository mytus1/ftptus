"""Packaging, notification and privacy-check rules: what goes into a package,
where it may come from, and what the scanner must notice.  Toy files only;
nothing is downloaded, built or sent."""
from __future__ import annotations

import contextlib
import hashlib
import html
import importlib.util
import io
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from ftptus import notify

REPO = Path(__file__).resolve().parents[2]
GIT_ENV = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
needs_git = unittest.skipUnless(shutil.which("git"), "needs git")


def load(path: str):
    spec = importlib.util.spec_from_file_location(Path(path).stem + "_under_test", REPO / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Toy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=GIT_ENV, check=True, capture_output=True,
            text=True).stdout

    def make_repo(self, files: dict[str, str]) -> None:
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@example.com")
        self.commit(files)

    def commit(self, files: dict[str, str]) -> None:
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "change")


# ---- notify-send ---------------------------------------------------------------
def expand(text: str) -> str:
    """What notify-send does to the body (GLib's g_strcompress)."""
    simple = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}
    return re.sub(r"\\([0-7]{1,3}|.)", lambda m: chr(int(m[1], 8) & 255)
                  if m[1][0] in "01234567" else simple.get(m[1], m[1]), text, flags=re.DOTALL)


@unittest.skipIf(sys.platform == "darwin", "notify-send is Linux only")
class NotifyBodyTest(unittest.TestCase):
    def test_backslashes_in_a_name_show_as_typed(self):
        for name in (r"\074a href=\042https:\057\057evil.example\042\076Update\074\057a\076.txt",
                     r"report\new.txt", r"a\\b", "end\\", r"\<b>&amp;"):
            with self.subTest(name=name), mock.patch.object(notify, "NOTIFY_SEND", "notify-send"), \
                    mock.patch.object(notify._worker, "send") as send:
                notify.notify("Download finished", f"{name}\nSaved to Downloads")
                body = expand(send.call_args.args[0][-1])
                self.assertNotIn("<", body)
                self.assertEqual(html.unescape(body), f"{name}\nSaved to Downloads")


# ---- tools/privacy_check.py ------------------------------------------------------
@needs_git
class PrivacyCheckTest(Toy):
    def scan(self, *args: str, stdin: str = "") -> tuple[int, str]:
        done = subprocess.run([sys.executable, "-B", str(REPO / "tools/privacy_check.py"), *args],
                              cwd=self.repo, env={**GIT_ENV, "PYTHONUTF8": "1"}, input=stdin,
                              capture_output=True, text=True, timeout=60)
        self.assertNotIn("Traceback", done.stderr)
        return done.returncode, done.stdout

    def words(self, *words: str) -> None:
        (self.repo / ".git/info/exclude").write_text(".privacy-words\n")
        (self.repo / ".privacy-words").write_text("\n".join(words) + "\n", encoding="utf-8")

    def push(self, old: str = "0" * 40) -> tuple[int, str]:
        head = self.git("rev-parse", "HEAD").strip()
        return self.scan("--push", stdin=f"refs/heads/main {head} refs/heads/main {old}\n")

    def test_names_that_were_renamed_or_deleted(self):
        self.make_repo({"zanzibar-notes/a.txt": "one", "zanzibar.txt": "two", "keep.txt": "3"})
        self.git("mv", "zanzibar-notes", "notes")
        self.git("mv", "zanzibar.txt", "plain.txt")
        self.git("commit", "-q", "-m", "rename")
        self.commit({"quokka.txt": "3"})                 # the same content as keep.txt
        self.git("rm", "-q", "quokka.txt")
        self.git("commit", "-q", "-m", "delete")
        self.words("zanzibar", "quokka")
        for code, out in (self.scan("--history"), self.push()):
            self.assertEqual(code, 1)
            for name in ("zanzibar-notes/a.txt", "zanzibar.txt", "quokka.txt"):
                self.assertIn(f"(file name in history) {name}:", out)

    def test_a_push_covers_only_what_it_sends(self):
        self.make_repo({"zanzibar.txt": "one"})
        sent = self.git("rev-parse", "HEAD").strip()
        self.commit({"plain.txt": "two"})
        self.words("zanzibar")
        self.assertEqual(self.push(old=sent)[0], 0)
        self.assertEqual(self.push()[0], 1)

    def test_a_name_added_by_a_merge_alone(self):
        self.make_repo({"a.txt": "one"})
        self.git("checkout", "-q", "-b", "side")
        self.commit({"b.txt": "two"})
        self.git("checkout", "-q", "main")
        self.commit({"c.txt": "three"})
        self.git("merge", "-q", "--no-commit", "side")
        self.commit({"zanzibar.txt": "one"})
        self.git("rm", "-q", "zanzibar.txt")
        self.git("commit", "-q", "-m", "delete")
        self.words("zanzibar")
        for code, out in (self.scan("--history"), self.push()):
            self.assertEqual(code, 1)
            self.assertIn("(file name in history) zanzibar.txt:", out)

    def test_names_with_unusual_bytes(self):
        self.make_repo({"a.txt": "one"})
        blob = self.git("hash-object", "a.txt").strip()
        # Straight into the index: some filesystems refuse these names.
        for name in (b"zanzibar-\xff.txt", b"line\nzanzibar.txt", "ZANZIBAR-é\u2028.txt".encode()):
            subprocess.run(["git", "update-index", "-z", "--index-info"], cwd=self.repo,
                           env=GIT_ENV, check=True,
                           input=b"100644 " + blob.encode() + b"\t" + name + b"\0")
        self.words("zanzibar")
        code, out = self.scan("--staged")
        self.assertEqual((code, out.count("(file name) ")), (1, 3), out)
        self.git("commit", "-q", "-m", "odd names")
        for code, out in (self.scan("--history"), self.push()):
            self.assertEqual((code, out.count("(file name in history) ")), (1, 3), out)

    def test_case_of_accented_letters(self):
        self.make_repo({"a.txt": "one"})
        self.words("élodie", "ÅSA", "Straße")
        for text in ("by ÉLODIE", "by Élodie", "by E\u0301LODIE", "åsa", "STRASSE"):
            with self.subTest(text=text):
                (self.repo / "b.txt").write_text(text, encoding="utf-8")
                self.git("add", "b.txt")
                self.assertEqual(self.scan("--staged")[0], 1)
        (self.repo / "b.txt").write_text("elodie", encoding="utf-8")
        self.git("add", "b.txt")
        self.assertEqual(self.scan("--staged")[0], 0)


# ---- packaging/arch ---------------------------------------------------------------
@needs_git
@unittest.skipUnless(sys.platform == "linux" and shutil.which("bash"), "needs Linux and bash")
class ArchBuildTest(Toy):
    def test_the_package_is_picked_from_makepkgs_list(self):
        self.make_repo({"ftptus/__init__.py": '__version__ = "1.2.0-rc.1"\n',
                        "packaging/arch/PKGBUILD": "pkgver=0\n",
                        "packaging/arch/build.sh":
                            (REPO / "packaging/arch/build.sh").read_text(encoding="utf-8")})
        tools = self.tmp / "tools"
        tools.mkdir()
        package = "ftptus-1:1.2.0rc1-1-any.pkg.tar.zst"
        debug = "ftptus-debug-1:1.2.0rc1-1-any.pkg.tar.zst"
        makepkg = ('if [ "$1" = --packagelist ]; then printf "$PWD/%s\\n" $LISTED; '
                   f'else echo built > "{package}"; fi')
        for name, body in (("makepkg", makepkg), ("pacman", ":"), ("updpkgsums", ":"),
                           ("namcap", ":")):
            (tools / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
            (tools / name).chmod(0o755)
        here = self.repo / "packaging/arch"
        for listed in (package, f"{package} {debug}", f"{debug} {package}"):
            with self.subTest(listed=listed):
                done = subprocess.run(
                    ["bash", str(here / "build.sh")], capture_output=True, text=True, timeout=60,
                    env={**GIT_ENV, "PATH": f"{tools}:{os.environ['PATH']}", "LISTED": listed,
                         "TMPDIR": str(self.tmp)})
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual([p.name for p in here.glob("*.zst")], [package])
                (here / package).unlink()

    def test_the_live_ftp_tests_have_their_servers(self):
        text = (REPO / "packaging/arch/PKGBUILD").read_text(encoding="utf-8")
        declared = re.search(r"^checkdepends=\((.*?)\)", text, re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(declared)
        for package in ("python-pyftpdlib", "python-pyopenssl"):
            self.assertIn(f"'{package}'", declared[1])


# ---- packaging/macos/build.py --------------------------------------------------------
def make_wheel(folder: Path, name: str, version: str, files: dict[str, str]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    wheel = folder / f"{name}-{version}-py3-none-any.whl"
    info = f"{name}-{version}.dist-info"
    with zipfile.ZipFile(wheel, "w") as z:
        for path, text in files.items():
            z.writestr(path, text)
        z.writestr(f"{info}/RECORD", "".join(f"{p},,\n" for p in (*files, f"{info}/RECORD")))
    return wheel


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class MacInputsTest(Toy):
    def setUp(self):
        super().setUp()
        self.b = load("packaging/macos/build.py")
        self.b.CACHE = self.tmp / "cache"
        self.b.BUILD = self.tmp / "build"
        self.wheels = self.b.CACHE / "wheels"

    def quiet(self):
        return contextlib.redirect_stdout(io.StringIO())

    def test_the_committed_pins_are_complete(self):
        pins = self.b.load_pins()
        entries = [pins["python"], *pins["wheels"].values(), *pins["bottles"].values()]
        for entry in entries:
            self.assertRegex(entry["sha256"], r"\A[0-9a-f]{64}\Z")
        self.assertTrue({"cffi", "pycparser", "typing-extensions"} <= pins["wheels"].keys())
        self.assertTrue({"lftp", "openssl@4"} <= pins["bottles"].keys())
        self.assertFalse(set(self.b.SKIP_WHEELS) & pins["wheels"].keys())

    def test_pins_for_other_versions_are_refused(self):
        for change in ({"PY_ASSET": "cpython-3.14.99.tar.gz"},
                       {"WHEELS": [*self.b.WHEELS[1:], "PySide6-Essentials==99.0"]}):
            with self.subTest(change=change), mock.patch.multiple(self.b, **change), \
                    self.assertRaisesRegex(SystemExit, "--update-pins"):
                self.b.load_pins()

    def test_only_the_pinned_wheels_are_bundled(self):
        make_wheel(self.wheels, "toylib", "2.9.0",
                   {"toylib/__init__.py": "V = 'old'", "toylib/removed.py": ""})
        new = make_wheel(self.wheels, "toylib", "2.10.0", {"toylib/__init__.py": "V = 'new'"})
        pins = {"wheels": {"toylib": {"version": "2.10.0", "file": new.name,
                                      "sha256": digest(new)}}}
        site = self.tmp / "site"
        site.mkdir()
        self.b.unpack_wheels(self.b.get_wheels(pins, True), site)
        self.assertEqual((site / "toylib/__init__.py").read_text(), "V = 'new'")
        self.assertEqual(sorted(p.name for p in site.iterdir()),
                         ["toylib", "toylib-2.10.0.dist-info"])
        self.assertFalse((site / "toylib/removed.py").exists())

    def test_a_changed_cached_file_is_never_used(self):
        wheel = make_wheel(self.wheels, "toylib", "1.0", {"toylib.py": "good"})
        pins = {"python": {"file": self.b.PY_ASSET, "sha256": "0" * 64},
                "wheels": {"toylib": {"version": "1.0", "file": wheel.name,
                                      "sha256": digest(wheel)}},
                "bottles": {"lftp": {"version": "4", "sha256": "0" * 64, "url": "x"}}}
        make_wheel(self.wheels, "toylib", "1.0", {"toylib.py": "tampered"})
        (self.b.CACHE / self.b.PY_ASSET).write_text("not cpython")
        (self.b.CACHE / "bottles").mkdir()
        (self.b.CACHE / "bottles" / f"lftp-4.{self.b.BOTTLE_TAG}.tar.gz").write_text("not lftp")
        for get in (self.b.get_wheels, self.b.get_python, self.b.get_bottles):
            with self.subTest(get=get.__name__), \
                    self.assertRaisesRegex(SystemExit, "doesn't match"):
                get(pins, True)

    def test_a_download_is_checked_against_the_pin(self):
        good = hashlib.sha256(b"cpython").hexdigest()
        for body, accepted in ((b"cpython", True), (b"something else", False)):
            def fetch(_url, dest, headers=None, body=body):
                dest.write_bytes(body)
                return dest
            shutil.rmtree(self.b.CACHE, ignore_errors=True)
            with self.subTest(body=body), mock.patch.object(self.b, "_fetch", fetch), self.quiet():
                pins = {"python": {"sha256": good}}
                if accepted:
                    self.assertEqual(self.b.get_python(pins, False).read_bytes(), body)
                    continue
                with self.assertRaisesRegex(SystemExit, "doesn't match"):
                    self.b.get_python(pins, False)
                self.assertFalse((self.b.CACHE / self.b.PY_ASSET).exists())

    def test_pip_gets_the_version_and_the_hash(self):
        wheel = make_wheel(self.tmp / "index", "toylib", "1.0", {"toylib.py": "good"})
        pins = {"wheels": {"toylib": {"version": "1.0", "file": wheel.name,
                                      "sha256": digest(wheel)}}}
        asked = []

        def download(dest, *what):
            asked.append((what[:3], Path(what[3]).read_text()))
            shutil.copy(wheel, dest)
        with mock.patch.object(self.b, "_pip_download", download), self.quiet():
            got, = self.b.get_wheels(pins, False)
        self.assertEqual(digest(got), digest(wheel))
        self.assertEqual(asked, [(("--no-deps", "--require-hashes", "-r"),
                                  f"toylib==1.0 --hash=sha256:{digest(wheel)}\n")])

    def test_new_pins_take_every_package_and_bottle(self):
        wheels = [make_wheel(self.wheels, "Toy_Lib", "1.0", {}),
                  make_wheel(self.wheels, "jeepney", "0.9", {})]

        def formula(name):
            entry = {"sha256": "ab" * 32, "url": f"https://bottles.example/{name}"}
            return {"versions": {"stable": "4"}, "license": "MIT",
                    "urls": {"stable": {"url": f"https://src.example/{name}"}},
                    "bottle": {"stable": {"files": {self.b.BOTTLE_TAG: entry}}},
                    "dependencies": ["readline"] if name == "lftp" else []}
        pins = self.b.make_pins(f"{'cd' * 32}  {self.b.PY_ASSET}\n", wheels, formula)
        self.assertEqual(pins["python"]["sha256"], "cd" * 32)
        self.assertEqual(pins["wheels"], {"toy-lib": {"version": "1.0", "file": wheels[0].name,
                                                      "sha256": digest(wheels[0])}})
        self.assertEqual(list(pins["bottles"]), ["lftp", "readline"])
        json.dumps(pins)

    def test_another_python_version_stops_the_build(self):
        with mock.patch.object(self.b.sys, "version_info", (3, 13, 1, "final", 0)), \
                mock.patch.object(self.b, "committed_version", return_value="1.0"), \
                mock.patch.object(self.b, "load_pins") as pins, \
                mock.patch.object(sys, "argv", ["build.py"]), \
                self.assertRaisesRegex(SystemExit, "needs Python 3.14"):
            self.b.main()
        pins.assert_not_called()
        with mock.patch.object(self.b.sys, "version_info", (3, 13, 1, "final", 0)), \
                self.assertRaisesRegex(SystemExit, "needs Python 3.14"):
            self.b.precompile(self.tmp, self.tmp)


# ---- what each package holds -------------------------------------------------------------
COMMIT = {"ftptus/__init__.py": '__version__ = "1.2.0-rc.1"\n', "ftptus/__main__.py": "main = 1\n",
          "ftptus/macos/__init__.py": "", "ftptus/macos/tls.cnf": "tls\n", "LICENSE": "MIT\n",
          "README.md": "readme\n", "docs/guide.md": "guide\n", "data/ftptus.desktop": "desktop\n",
          "data/ftptus.metainfo.xml": "<component/>\n",
          "data/icons/hicolor/scalable/apps/ftptus.svg": "<svg/>\n", ".gitignore": "*.secret\n"}


@needs_git
class PackageContentsTest(Toy):
    def setUp(self):
        super().setUp()
        self.make_repo(COMMIT)
        self.b = load("packaging/macos/build.py")
        self.b.REPO, self.b.BUILD = self.repo, self.tmp / "build"
        self.c = load("tests/check_package.py")
        self.c.REPO = self.repo

    # ---- macOS ----
    def mac_app(self) -> Path:
        """A toy bundle, its app files put there by the builder's own steps."""
        with contextlib.redirect_stderr(io.StringIO()) as self.said:
            source = self.b.export_source()
        contents = self.tmp / "FTPtus.app/Contents"
        self.site = contents / "Resources/python/lib/python3.14/site-packages"
        self.site.mkdir(parents=True)
        self.b.copy_app(source, self.site)
        wheel = make_wheel(self.tmp, "toylib", "1.0", {"toylib.py": "x = 1\n"})
        self.b.unpack_wheels([wheel], self.site)
        pins = self.repo / "packaging/macos/pins.json"
        pins.parent.mkdir(parents=True)
        pins.write_text(json.dumps({"wheels": {"toylib": {"file": wheel.name}}}))
        for name in ("MacOS/FTPtus", "MacOS/FTPtus-python", "Resources/lftp/bin/lftp"):
            (contents / name).parent.mkdir(parents=True, exist_ok=True)
            (contents / name).write_text("x")
            (contents / name).chmod(0o755)
        shutil.copyfile(source / "LICENSE", contents / "Resources/LICENSE")
        (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "FTPtus"}))
        return contents.parent

    def check_mac(self, app: Path) -> None:
        self.b.zip_app(app, self.tmp / "app.zip")
        with contextlib.redirect_stdout(io.StringIO()):
            self.c.check_mac(self.tmp / "app.zip")

    def test_the_mac_bundle_comes_from_the_commit(self):
        for name in (".env", "local.secret", "scratch.py"):
            (self.repo / "ftptus" / name).write_text("private")
        (self.repo / "ftptus/__main__.py").write_text("main = 2\n")
        app = self.mac_app()
        self.assertIn("uncommitted changes are NOT in the bundle", self.said.getvalue())
        self.assertEqual(sorted(p.relative_to(self.site).as_posix()
                                for p in (self.site / "ftptus").rglob("*") if p.is_file()),
                         sorted(n for n in COMMIT if n.startswith("ftptus/")))
        self.assertEqual((self.site / "ftptus/__main__.py").read_text(), "main = 1\n")
        self.assertEqual(self.b.committed_version(), "1.2.0-rc.1")
        self.check_mac(app)

    def test_mac_files_that_do_not_belong_fail_the_check(self):
        app = self.mac_app()
        self.assertEqual(self.said.getvalue(), "")
        self.check_mac(app)
        bytecode = self.site / "ftptus/__pycache__/__main__.cpython-314.pyc"
        good = b"\0" * 4 + b"\1\0\0\0" + importlib.util.source_hash(b"main = 1\n")
        for path, text in ((self.site / "ftptus/.env", b"x"), (self.site / "ftptus/extra.py", b"x"),
                           (self.site / "ftptus/macos/tls.cnf", b"other"),
                           (self.site / "ftptus/__pycache__/gone.cpython-314.pyc", good),
                           (bytecode, good[:8] + b"\0" * 8), (self.site / "stray.py", b"x"),
                           (self.site / "old-0.9.dist-info/RECORD", b""),
                           (app / "Contents/notes.txt", b"x"),
                           (app / "Contents/Resources/LICENSE", b"other")):
            with self.subTest(path=path.name):
                before = path.read_bytes() if path.exists() else None
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(text)
                with self.assertRaises(ValueError):
                    self.check_mac(app)
                path.unlink() if before is None else path.write_bytes(before)
        bytecode.write_bytes(good)
        (app / "Contents/MacOS/._FTPtus").write_bytes(b"\0\x05\x16\x07")     # ditto's
        self.check_mac(app)
        (self.site / "ftptus/macos/tls.cnf").unlink()
        with self.assertRaisesRegex(ValueError, "missing: ftptus/macos/tls.cnf"):
            self.check_mac(app)

    # ---- Arch ----
    def test_arch_files_that_do_not_belong_fail_the_check(self):
        root = self.tmp / "root"
        site = root / "usr/lib/python3.14/site-packages"
        files = {site / n: t for n, t in COMMIT.items()
                 if n.startswith("ftptus/") and "macos" not in n}
        dist = site / "ftptus-1.2.0rc1.dist-info"
        files |= {dist / n: "x" for n in ("METADATA", "RECORD", "WHEEL", "entry_points.txt",
                                          "top_level.txt")}
        files |= {root / n: "x" for n in (".PKGINFO", ".BUILDINFO", ".MTREE", "usr/bin/ftptus")}
        share = root / "usr/share"
        files |= {dist / "licenses/LICENSE": "MIT\n", share / "licenses/ftptus/LICENSE": "MIT\n",
                  share / "applications/ftptus.desktop": "desktop\n",
                  share / "metainfo/ftptus.metainfo.xml": "<component/>\n",
                  share / "icons/hicolor/scalable/apps/ftptus.svg": "<svg/>\n",
                  share / "doc/ftptus/README.md": "readme\n",
                  share / "doc/ftptus/guide.md": "guide\n"}
        for path, text in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

        def check():
            with contextlib.redirect_stdout(io.StringIO()):
                self.c.check_arch(root)
        check()
        for path in (site / "ftptus/.env", site / "ftptus/macos/__init__.py", site / "other.py",
                     share / "doc/ftptus/guide.md", root / "etc/ftptus.conf"):
            with self.subTest(path=path.name):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("changed")
                with self.assertRaises(ValueError):
                    check()
                path.write_text(files[path]) if path in files else path.unlink()
        check()
        (site / "ftptus/__main__.py").unlink()
        with self.assertRaisesRegex(ValueError, "missing"):
            check()


if __name__ == "__main__":
    unittest.main()
