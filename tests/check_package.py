"""Check the local build's contents and smoke-test its installed code in isolation.

Use a trusted, locally built .pkg.tar.zst or macOS .zip built from this
checkout's current commit.  A file that is missing, different or not expected
fails the check.
On Linux the Mac check stops after checking archive integrity and contents.
"""
from __future__ import annotations

import _imp
import argparse
import csv
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def committed(*paths: str) -> dict[str, bytes]:
    """{path: content} of the files under `paths` in the current commit, which
    is what both builders package."""
    archive = subprocess.run(["git", "-C", str(REPO), "archive", "HEAD", *paths],
                             stdout=subprocess.PIPE, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        return {item.name: tar.extractfile(item).read() for item in tar if item.isfile()}


def bytecode_matches(code: bytes, source: bytes) -> bool:
    """Does the .pyc header name this source (by hash, or by its size)?"""
    if len(code) < 16:
        return False
    if int.from_bytes(code[4:8], "little") & 1:
        # The hash depends on the Python that compiled it, not on this one.
        return code[8:16] == _imp.source_hash(int.from_bytes(code[:4], "little"), source)
    return int.from_bytes(code[12:16], "little") == len(source) & 0xFFFFFFFF


def compare(found: dict[str, bytes], wanted: dict[str, bytes]) -> None:
    """Exactly the wanted files, and bytecode only for the .py files there."""
    problems = [f"missing: {name}" for name in wanted.keys() - found.keys()]
    for name, data in found.items():
        path = Path(name)
        if path.suffix == ".pyc" and path.parent.name == "__pycache__":
            source = wanted.get((path.parents[1] / (path.name.split(".")[0] + ".py")).as_posix())
            if source is None:
                problems.append(f"not in the commit: {name}")
            elif not bytecode_matches(data, source):
                problems.append(f"bytecode for other source: {name}")
        elif name not in wanted:
            problems.append(f"not in the commit: {name}")
        elif data != wanted[name]:
            problems.append(f"differs from the commit: {name}")
    if problems:
        raise ValueError("Package differs from the commit:\n  " + "\n  ".join(sorted(problems)))


def unexpected(names: list[str]) -> None:
    if names:
        raise ValueError("Unexpected files:\n  " + "\n  ".join(sorted(names)[:40]))


def check_mac(archive: Path) -> None:
    contents = "FTPtus.app/Contents/"
    with zipfile.ZipFile(archive) as z:
        bad = z.testzip()
        if bad is not None:
            raise ValueError(f"Damaged zip entry: {bad}")
        info = plistlib.loads(z.read(contents + "Info.plist"))
        for binary in ("MacOS/" + info["CFBundleExecutable"], "MacOS/FTPtus-python",
                       "Resources/lftp/bin/lftp"):
            if not (z.getinfo(contents + binary).external_attr >> 16) & 0o111:
                raise ValueError(f"Missing executable mode: {binary}")
        every = set(z.namelist())

        def attributes(name: str) -> bool:
            """ditto's copy of an entry's extended attributes: "._name" beside
            it, or under __MACOSX."""
            of = name.removeprefix("__MACOSX/").replace("/._", "/")
            return "/._" in name and (of in every or of + "/" in every) \
                and z.read(name).startswith(b"\0\x05\x16\x07")
        names = [n for n in every if not n.endswith("/") and not attributes(n)]
        source, = [n for n in names if n.endswith("/site-packages/ftptus/__main__.py")]
        site = source.removesuffix("ftptus/__main__.py")
        compare({n.removeprefix(site): z.read(n) for n in names if n.startswith(site + "ftptus/")},
                committed("ftptus"))
        if z.read(contents + "Resources/LICENSE") != committed("LICENSE")["LICENSE"]:
            raise ValueError("The licence differs from the commit")
        # Around the app: what the builder writes, and the pinned wheels' own files.
        own = {contents + n for n in (
            "Info.plist", "PkgInfo", "MacOS/FTPtus", "MacOS/FTPtus-python",
            "Resources/LICENSE", "Resources/FTPtus.icns")}
        unexpected([n for n in names if n not in own and not n.startswith(tuple(
            contents + folder for folder in ("Resources/python/", "Resources/lftp/",
                                             "_CodeSignature/")))])
        records = [n for n in names if n.startswith(site) and n.endswith(".dist-info/RECORD")]
        pins = json.loads((REPO / "packaging/macos/pins.json").read_text(encoding="utf-8"))
        wheels = {"-".join(pin["file"].split("-")[:2]) for pin in pins["wheels"].values()}
        bundled = {n.removeprefix(site).split(".dist-info/")[0] for n in records}
        if bundled != wheels:
            raise ValueError(f"Not the pinned wheels: {', '.join(sorted(bundled ^ wheels))}")
        listed = {row[0] for n in records for row in csv.reader(io.StringIO(z.read(n).decode()))}
        unexpected([n for n in names if n.startswith(site) and not n.startswith(site + "ftptus/")
                    and not n.endswith(".pyc") and n.removeprefix(site) not in listed
                    and n != site + "README.txt"])       # Python's own note
        print("Mac archive intact, executable modes and app files verified.")


def check_arch(root: Path) -> None:
    site, = root.glob("usr/lib/python*/site-packages")
    links = [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_symlink()]
    unexpected(links)
    found = {p.relative_to(root).as_posix(): p.read_bytes()
             for p in root.rglob("*") if p.is_file()}
    lib = site.relative_to(root).as_posix() + "/"
    commit = committed("ftptus", "data", "docs/guide.md", "LICENSE", "README.md")
    # The Linux wheel leaves the macOS adapters out (PKGBUILD).
    wanted = {lib + name: data for name, data in commit.items()
              if name.startswith("ftptus/") and not name.startswith("ftptus/macos/")}
    dist, = (p.name for p in site.glob("ftptus-*.dist-info"))
    for target, name in {
        "usr/share/applications/ftptus.desktop": "data/ftptus.desktop",
        "usr/share/metainfo/ftptus.metainfo.xml": "data/ftptus.metainfo.xml",
        "usr/share/icons/hicolor/scalable/apps/ftptus.svg":
            "data/icons/hicolor/scalable/apps/ftptus.svg",
        "usr/share/licenses/ftptus/LICENSE": "LICENSE",
        "usr/share/doc/ftptus/README.md": "README.md",
        "usr/share/doc/ftptus/guide.md": "docs/guide.md",
        f"{lib}{dist}/licenses/LICENSE": "LICENSE",
    }.items():
        wanted[target] = commit[name]
    made = {".BUILDINFO", ".MTREE", ".PKGINFO", "usr/bin/ftptus"} | {
        f"{lib}{dist}/{name}" for name in ("METADATA", "RECORD", "WHEEL", "entry_points.txt",
                                           "top_level.txt")}
    compare({name: data for name, data in found.items() if name not in made}, wanted)
    print("Arch package files verified.")


def smoke(root: Path, interpreter: str, env: dict[str, str]) -> None:
    # The preview harness adds the parent of tests to the module search path.
    # Copy just the test files, so it can only import FTPtus from the package.
    (root / "tests/previews").mkdir(parents=True)
    for path in ("tests/smoke_gui.py", "tests/previews/_harness.py"):
        shutil.copyfile(REPO / path, root / path)
    probe = ("import ftptus, pathlib, sys; "
             "sys.exit(0 if pathlib.Path(ftptus.__file__).resolve().is_relative_to("
             "pathlib.Path.cwd()) else 1)")
    for args in (["-c", probe], ["tests/smoke_gui.py", str(root / "shots")]):
        subprocess.run([interpreter, "-s", "-P", *args], cwd=root, env=env, check=True,
                       timeout=120)


def check(archive: Path) -> None:
    env = dict(os.environ)
    for key in ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP"):
        env.pop(key, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        if archive.name.endswith(".zip"):
            check_mac(archive)
            if sys.platform != "darwin":
                print("Native Cocoa test skipped on this platform.")
                return
            subprocess.run(["ditto", "-x", "-k", str(archive), str(root)], check=True)
            contents = root / "FTPtus.app/Contents"
            env["PYTHONHOME"] = str(contents / "Resources/python")
            smoke(root, str(contents / "MacOS/FTPtus-python"), env)
        elif archive.name.endswith(".pkg.tar.zst") and sys.platform == "linux":
            subprocess.run(["bsdtar", "-xf", str(archive), "-C", str(root)], check=True)
            check_arch(root)
            site, = root.glob("usr/lib/python*/site-packages")
            env["PYTHONPATH"] = str(site)
            smoke(root, sys.executable, env)
        else:
            raise ValueError("Expected a macOS zip or an Arch package on Linux")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    check(parser.parse_args().package.resolve())
