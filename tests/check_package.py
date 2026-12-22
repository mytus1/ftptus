"""Check the local build's contents and smoke-test its installed code in isolation.

Use a trusted, locally built .pkg.tar.zst or macOS .zip from this checkout.
On Linux the Mac check stops after checking archive integrity and contents.
"""
from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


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
        source, = [item for item in z.namelist() if item.startswith(contents)
                   and item.endswith("/site-packages/ftptus/__main__.py")]
        prefix = source.removesuffix("__main__.py")
        for path in (REPO / "ftptus").rglob("*.py"):
            if z.read(prefix + path.relative_to(REPO / "ftptus").as_posix()) != path.read_bytes():
                raise ValueError(f"Code differs from checkout: {path}")
        print("Mac archive intact, executable modes and Python source verified.")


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
            site, = root.glob("usr/lib/python*/site-packages")
            if (site / "ftptus/macos").exists():
                raise ValueError("Arch package contains the macOS adapters")
            for path in (REPO / "ftptus").rglob("*.py"):
                rel = path.relative_to(REPO)
                if rel.parts[1] != "macos" and (site / rel).read_bytes() != path.read_bytes():
                    raise ValueError(f"Code differs from checkout: {rel}")
            env["PYTHONPATH"] = str(site)
            smoke(root, sys.executable, env)
        else:
            raise ValueError("Expected a macOS zip or an Arch package on Linux")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    check(parser.parse_args().package.resolve())
