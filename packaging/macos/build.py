#!/usr/bin/env python3
"""Build FTPtus.app for Apple Silicon Macs, on Linux or on a Mac.

PyInstaller only builds for the system it runs on, so the bundle is put
together by hand from parts made for macOS:

  Python      python-build-standalone's CPython for aarch64-apple-darwin
              (checked against the release's SHA256SUMS)
  packages    macOS arm64 wheels from PyPI (pip download checks each
              against the hash PyPI publishes), unpacked into its
              site-packages; PySide6 thinned from universal2 to arm64
  the app     this checkout's ftptus/ package, the Breeze icons included
  lftp        Homebrew's lftp bottle and its libraries (checked against
              the sha256 in Homebrew's formula data), with their library
              paths rewritten to point inside the bundle

Downloads are kept in packaging/macos/cache/ (git-ignored) and reused.  The
result is packaging/macos/dist/FTPtus-<version>-macOS-arm64.zip.

On Linux nothing here can run the app: try it on a Mac (docs/macos-port.md).
On a Mac the build uses Apple's own tools, signs the whole bundle ad hoc
(codesign) and zips it with ditto, which keeps the signature.

    python3 packaging/macos/build.py            # build (downloads what's missing)
    python3 packaging/macos/build.py --offline  # only what is in the cache

Needs, on Linux: python-pip, llvm (llvm-lipo, llvm-install-name-tool,
llvm-otool), PySide6 (to draw the icon).  On a Mac: pip and PySide6 in the
Python that runs this, and Apple's command line tools (otool, lipo,
install_name_tool, codesign, ditto).  Nothing is installed by this script.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
CACHE = HERE / "cache"
DIST = HERE / "dist"
BUILD = HERE / "build"

sys.path.insert(0, str(REPO))
from ftptus import APP_TITLE, __version__  # noqa: E402

# ---- what goes in -------------------------------------------------------------
PY_RELEASE = "20261124"
PY_VERSION = "3.14.10"
PY_SHORT = "3.14"
PY_ASSET = f"cpython-{PY_VERSION}+{PY_RELEASE}-aarch64-apple-darwin-install_only_stripped.tar.gz"
PY_BASE = f"https://github.com/astral-sh/python-build-standalone/releases/download/{PY_RELEASE}"

# The app's packages and the macOS-only ones (docs/macos-port.md, "Approach").
WHEELS = [
    "PySide6-Essentials==6.12.0", "shiboken6==6.12.0",
    "asyncssh==2.24.2", "cryptography==50.0.2",
    "keyring==25.7.0", "psutil==7.2.2",
]
MACOS_TARGET = "14.0"            # PySide6 6.12's wheels need macOS 14 or newer
PLATFORMS = ("macosx_14_0_arm64", "macosx_11_0_arm64", "macosx_14_0_universal2")

# Homebrew bottles: lftp and everything it links, for arm64.  Homebrew has
# no Sonoma (macOS 14) build of lftp any more; the oldest is Sequoia (15).
BOTTLE_TAG = "arm64_sequoia"
BOTTLE_ROOT = "lftp"
BREW_API = "https://formulae.brew.sh/api/formula"

# Parts of Python and Qt the app never uses, left out to save space.
PY_DROP = ("test", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3",
           "__phello__", "pydoc_data")
QT_DROP_DIRS = ("Qt/qml", "Qt/translations", "Qt/metatypes", "Qt/libexec",
                "Qt/plugins/qmltooling", "Qt/plugins/designer", "Qt/plugins/sqldrivers",
                "Qt/plugins/multimedia", "Qt/plugins/position", "include", "typesystems",
                "glue", "scripts", "support")
QT_DROP_GLOBS = ("Designer.app", "Assistant.app", "Linguist.app", "lupdate", "lrelease",
                 "uic", "rcc", "qmllint", "qmlformat", "qmlls", "balsam", "balsamui",
                 "qsb", "svgtoqml", "pyside6-*", "*.pyi")


def log(msg: str) -> None:
    print(f"==> {msg}", flush=True)


ON_MAC = sys.platform == "darwin"


def need(tool: str, package: str) -> str:
    found = shutil.which(tool)
    if not found:
        how = ("xcode-select --install" if ON_MAC else f"sudo pacman -S {package}")
        sys.exit(f"{tool} is missing; install it with:  {how}")
    return found


# ---- downloads ---------------------------------------------------------------
def _fetch(url: str, dest: Path, headers: dict[str, str] | None = None) -> Path:
    tmp = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "ftptus-build", **(headers or {})})
    with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as out:
        shutil.copyfileobj(resp, out, 1 << 20)
    tmp.replace(dest)
    return dest


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _checked(path: Path, expected: str) -> Path:
    got = _sha256(path)
    if got != expected:
        path.unlink()
        sys.exit(f"{path.name}: sha256 {got} doesn't match the published {expected}; deleted")
    return path


def get_python(offline: bool) -> Path:
    dest = CACHE / PY_ASSET
    sums = CACHE / f"SHA256SUMS-{PY_RELEASE}"
    if not offline:
        if not sums.exists():
            log(f"downloading {sums.name}")
            _fetch(f"{PY_BASE}/SHA256SUMS", sums)
        if not dest.exists():
            log(f"downloading {PY_ASSET}")
            _fetch(f"{PY_BASE}/{PY_ASSET}", dest)
    if not dest.exists() or not sums.exists():
        sys.exit(f"{PY_ASSET} is not in the cache (run without --offline)")
    table = dict(reversed(line.split(None, 1)) for line in sums.read_text().splitlines() if line)
    expected = table.get(PY_ASSET)
    if not expected:
        sys.exit(f"{PY_ASSET} is not listed in SHA256SUMS")
    return _checked(dest, expected.strip())


def get_wheels(offline: bool) -> Path:
    dest = CACHE / "wheels"
    dest.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "pip", "download", "--quiet", "--disable-pip-version-check",
           "--only-binary=:all:", "--implementation", "cp",
           "--python-version", PY_SHORT, "-d", str(dest), *WHEELS]
    for plat in PLATFORMS:
        cmd += ["--platform", plat]
    if offline:
        cmd += ["--no-index", "--find-links", str(dest)]
    log("fetching wheels" + (" (offline)" if offline else ""))
    subprocess.run(cmd, check=True)
    return dest


def _formula(name: str, offline: bool) -> dict:
    path = CACHE / "formulae" / f"{name}.json"
    if not path.exists():
        if offline:
            sys.exit(f"Homebrew data for {name} is not in the cache")
        path.parent.mkdir(parents=True, exist_ok=True)
        _fetch(f"{BREW_API}/{name}.json", path)
    return json.loads(path.read_text())


def get_bottles(offline: bool) -> dict[str, tuple[dict, Path]]:
    """{formula: (formula data, bottle file)} for lftp and every dependency."""
    out: dict[str, tuple[dict, Path]] = {}
    todo = [BOTTLE_ROOT]
    while todo:
        name = todo.pop()
        if name in out:
            continue
        data = _formula(name, offline)
        files = data["bottle"]["stable"]["files"]
        entry = files.get(BOTTLE_TAG) or files.get("all")
        if entry is None:
            sys.exit(f"{name} has no {BOTTLE_TAG} bottle (has: {', '.join(files)})")
        dest = CACHE / "bottles" / f"{name}-{data['versions']['stable']}.{BOTTLE_TAG}.tar.gz"
        if not dest.exists():
            if offline:
                sys.exit(f"the {name} bottle is not in the cache")
            dest.parent.mkdir(parents=True, exist_ok=True)
            log(f"downloading the {name} bottle")
            # ghcr.io serves Homebrew's public bottles to an anonymous token.
            _fetch(entry["url"], dest, {"Authorization": "Bearer QQ=="})
        out[name] = (data, _checked(dest, entry["sha256"]))
        todo.extend(data.get("dependencies", []))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--offline", action="store_true", help="use only the cache")
    parser.add_argument("--fetch-only", action="store_true", help="download, then stop")
    args = parser.parse_args()
    CACHE.mkdir(parents=True, exist_ok=True)
    python = get_python(args.offline)
    wheels = get_wheels(args.offline)
    bottles = get_bottles(args.offline)
    if args.fetch_only:
        log(f"fetched: {python.name}, {len(list(wheels.glob('*.whl')))} wheels, "
            f"bottles {', '.join(sorted(bottles))}")
        return 0
    return build(python, wheels, bottles)


# ---- Mach-O helpers --------------------------------------------------------------
_FAT = (b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca")
_THIN = (b"\xcf\xfa\xed\xfe",)          # 64-bit little-endian (arm64)


def macho_kind(path: Path) -> str:
    """"fat", "thin" or "" (not Mach-O)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(4)
    except OSError:
        return ""
    return "fat" if head in _FAT else "thin" if head in _THIN else ""


def links(path: Path) -> list[str]:
    """The libraries a Mach-O file loads (llvm-otool -L), without its own id."""
    out = subprocess.run([OTOOL, "-L", str(path)], capture_output=True, text=True,
                         check=True).stdout.splitlines()[1:]
    names = [line.strip().split(" (compatibility")[0] for line in out if line.strip()]
    if path.suffix == ".dylib" and names:
        ident = subprocess.run([OTOOL, "-D", str(path)], capture_output=True, text=True,
                               check=True).stdout.splitlines()[1:]
        if ident and names[0] == ident[0].strip():
            names = names[1:]
    return names


def signature_problems(path: Path) -> str:
    """"" when the embedded code signature's page hashes match the file, else
    what is wrong.  Apple Silicon refuses to run code whose hashes don't match."""
    import struct
    data = path.read_bytes()
    if data[:4] not in _THIN:
        return "not a thin arm64 Mach-O"
    ncmds = struct.unpack_from("<I", data, 16)[0]
    off, sig = 32, None
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", data, off)
        if cmd == 0x1D:                                     # LC_CODE_SIGNATURE
            sig = struct.unpack_from("<II", data, off + 8)
        off += size
    if sig is None:
        return "unsigned"
    blob = data[sig[0]:sig[0] + sig[1]]
    magic, _length, count = struct.unpack_from(">III", blob, 0)
    if magic != 0xFADE0CC0:
        return "no code signature blob"
    checked = 0
    for i in range(count):
        _type, boff = struct.unpack_from(">II", blob, 12 + 8 * i)
        if struct.unpack_from(">I", blob, boff)[0] != 0xFADE0C02:   # a CodeDirectory
            continue
        (_ver, _flags, hashoff, _ident, _nspecial, ncode, limit, hsize, htype,
         _platform, pageshift) = struct.unpack_from(">IIIIIIIBBBB", blob, boff + 8)
        algo = {1: "sha1", 2: "sha256", 3: "sha256"}.get(htype)
        if algo is None:
            return f"unknown hash type {htype}"
        page = 1 << pageshift
        for n in range(ncode):
            start = n * page
            digest = hashlib.new(algo, data[start:min(start + page, limit)]).digest()[:hsize]
            want = blob[boff + hashoff + n * hsize:boff + hashoff + (n + 1) * hsize]
            if digest != want:
                return f"page {n} of {ncode} doesn't match its signature"
        checked += 1
    return "" if checked else "no CodeDirectory"


# ---- the bundle ------------------------------------------------------------------
OTOOL = LIPO = NAME_TOOL = CODESIGN = ""

# The Python modules of Qt the app imports, and the plugins Qt loads on macOS.
QT_MODULES = ("QtCore", "QtGui", "QtWidgets", "QtNetwork")
QT_PLUGINS = ("platforms", "styles", "imageformats", "iconengines", "tls",
              "networkinformation", "permissions")
# Plugins and helpers for parts of Qt the app doesn't use (PDF, QML).
QT_DROP_FILES = ("Qt/plugins/imageformats/libqpdf.dylib", "libpyside6qml.*")
# keyring's Linux-only helpers (pip resolves dependencies for this computer).
SKIP_WHEELS = ("jeepney", "secretstorage")


def unpack_python(tarball: Path, contents: Path) -> Path:
    resources = contents / "Resources"
    resources.mkdir(parents=True)
    with tarfile.open(tarball) as tar:
        tar.extractall(resources, filter="tar")
    home = resources / "python"
    lib = home / "lib" / f"python{PY_SHORT}"
    for name in PY_DROP:
        shutil.rmtree(lib / name, ignore_errors=True)
    for pattern in ("tcl*", "tk*", "itcl*", "thread*", "libtcl*", "libtk*", "pkgconfig"):
        for path in (home / "lib").glob(pattern):
            shutil.rmtree(path) if path.is_dir() else path.unlink()
    for path in (lib / "lib-dynload").glob("_tkinter*"):
        path.unlink()
    for path in (lib / "site-packages").glob("pip*"):
        shutil.rmtree(path)
    for path in lib.glob("config-*"):
        shutil.rmtree(path)
    shutil.rmtree(home / "include", ignore_errors=True)
    shutil.rmtree(home / "share", ignore_errors=True)
    # The interpreter itself goes in Contents/MacOS, so macOS sees the app
    # (its name and icon in the Dock) rather than a "python3.14".  It has
    # libpython built in; the start-up script points PYTHONHOME here.
    macos = contents / "MacOS"
    macos.mkdir()
    shutil.copy2(home / "bin" / f"python{PY_SHORT}", macos / f"{APP_TITLE}-python")
    shutil.rmtree(home / "bin")
    return lib / "site-packages"


def unpack_wheels(wheels: Path, site: Path) -> None:
    for wheel in sorted(wheels.glob("*.whl")):
        if wheel.name.split("-")[0].lower() in SKIP_WHEELS:
            continue
        with zipfile.ZipFile(wheel) as zf:
            for info in zf.infolist():
                name = info.filename
                parts = name.split("/")
                if ".." in parts or name.startswith("/"):
                    sys.exit(f"{wheel.name}: refusing the path {name!r}")
                # name-version.data/{purelib,platlib}/x -> x; scripts etc. are not needed
                if parts[0].endswith(".data"):
                    if len(parts) < 3 or parts[1] not in ("purelib", "platlib"):
                        continue
                    name = "/".join(parts[2:])
                target = site / name
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                mode = (info.external_attr >> 16) & 0o777
                os.chmod(target, mode or 0o644)


def trim_qt(site: Path) -> None:
    """Keep the Qt modules the app imports, the plugins it needs, and the
    frameworks those load; leave out the rest (QML, Designer, tools...)."""
    pyside = site / "PySide6"
    qt = pyside / "Qt"
    for name in QT_DROP_GLOBS:
        for path in pyside.glob(name):
            shutil.rmtree(path) if path.is_dir() else path.unlink()
    for path in pyside.glob("Qt*.abi3.so"):
        if path.name.split(".")[0] not in QT_MODULES:
            path.unlink()
    for path in (qt / "plugins").iterdir():
        if path.name not in QT_PLUGINS:
            shutil.rmtree(path)
    for name in QT_DROP_DIRS:
        target = pyside / name
        shutil.rmtree(target, ignore_errors=True)
    for pattern in QT_DROP_FILES:
        for path in pyside.glob(pattern):
            path.unlink()
    # The frameworks needed: what the kept modules and plugins load, followed
    # through every library each of those loads.
    roots = [p for p in pyside.rglob("*")
             if p.is_file() and "Qt/lib" not in p.as_posix() and macho_kind(p)]
    wanted: set[str] = set()
    todo = list(roots)
    frameworks = qt / "lib"
    while todo:
        path = todo.pop()
        for lib in links(path):
            if ".framework/" not in lib:
                continue
            name = lib.split("/")[-1]
            if name in wanted or not (frameworks / f"{name}.framework").is_dir():
                continue
            wanted.add(name)
            binary = frameworks / f"{name}.framework" / "Versions" / "A" / name
            if binary.is_file():
                todo.append(binary)
    for fw in frameworks.glob("*.framework"):
        if fw.name[:-len(".framework")] not in wanted:
            shutil.rmtree(fw)
    log(f"Qt frameworks kept: {', '.join(sorted(wanted))}")


def thin(root: Path) -> int:
    """universal2 -> arm64, in place.  Each slice carries its own signature,
    so taking one out leaves it valid."""
    count = 0
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink() and macho_kind(path) == "fat":
            mode = path.stat().st_mode
            tmp = path.with_name(path.name + ".arm64")
            subprocess.run([LIPO, str(path), "-thin", "arm64", "-output", str(tmp)], check=True)
            tmp.replace(path)
            os.chmod(path, stat.S_IMODE(mode))
            count += 1
    return count


def copy_app(site: Path) -> None:
    src = REPO / "ftptus"
    shutil.copytree(src, site / "ftptus",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def _rename_lib(args: list[str], path: Path) -> None:
    """install_name_tool on one file.  Apple's warns each time that the
    signature no longer matches; bundle_lftp signs those files again."""
    done = subprocess.run([NAME_TOOL, *args, str(path)], capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"{NAME_TOOL} failed on {path.name}: {done.stderr.strip()}")
    noise = [ln for ln in done.stderr.splitlines()
             if ln.strip() and "will invalidate the code signature" not in ln]
    if noise:
        log("\n".join(noise))


def bundle_lftp(bottles: dict, contents: Path) -> None:
    """lftp and the libraries it loads, with their paths rewritten to
    Contents/Resources/lftp/lib.  llvm-install-name-tool writes a fresh
    ad-hoc signature for each file it changes (checked in verify())."""
    unpacked = BUILD / "bottles"
    shutil.rmtree(unpacked, ignore_errors=True)
    unpacked.mkdir(parents=True)
    libs: dict[str, Path] = {}           # leaf name -> file in a bottle
    for name, (data, tarball) in bottles.items():
        with tarfile.open(tarball) as tar:
            tar.extractall(unpacked, filter="tar")
    for dylib in unpacked.glob("*/*/lib/*.dylib"):
        if not dylib.is_symlink():
            libs.setdefault(dylib.name, dylib)
        else:
            libs.setdefault(dylib.name, dylib.resolve())
    home = contents / "Resources" / "lftp"
    (home / "bin").mkdir(parents=True)
    (home / "lib").mkdir()
    lftp = next(unpacked.glob("lftp/*/bin/lftp"))
    shutil.copy2(lftp, home / "bin" / "lftp")

    def homebrew(lib: str) -> bool:
        return lib.startswith(("@@HOMEBREW_PREFIX@@", "@@HOMEBREW_CELLAR@@"))

    todo, done = [home / "bin" / "lftp"], set()
    while todo:
        path = todo.pop()
        if path in done:
            continue
        done.add(path)
        for lib in links(path):
            if not homebrew(lib):
                continue
            leaf = lib.rsplit("/", 1)[-1]
            if leaf not in libs:
                sys.exit(f"{path.name} needs {lib}, which no bottle has")
            dest = home / "lib" / leaf
            if not dest.exists():
                shutil.copyfile(libs[leaf], dest)
                os.chmod(dest, 0o755)
                todo.append(dest)
            where = "@executable_path/../lib" if path.parent.name == "bin" else "@loader_path"
            _rename_lib(["-change", lib, f"{where}/{leaf}"], path)
        if path.suffix == ".dylib":
            _rename_lib(["-id", f"@loader_path/{path.name}"], path)
    left = [f"{p.name}: {lib}" for p in done for lib in links(p) if homebrew(lib)]
    if left:
        sys.exit("Homebrew paths left after rewriting: " + "; ".join(left))
    # The oldest macOS these run on; ftptus.macos.bundled_program() reads it.
    minos = subprocess.run([OTOOL, "-l", str(home / "bin" / "lftp")], capture_output=True,
                           text=True, check=True).stdout
    version = minos.split("minos", 1)[1].split()[0] if "minos" in minos else "0"
    (home / "minos").write_text(version + "\n")
    # Licences (lftp is GPL-3.0-or-later) and where the sources are.
    lic = home / "licenses"
    sources = []
    for name, (data, _tarball) in sorted(bottles.items()):
        keg = next(unpacked.glob(f"{name}/*"))
        for f in keg.iterdir():
            if f.is_file() and f.name.upper().startswith(("COPYING", "LICENSE", "LICENCE", "NOTICE")):
                (lic / name).mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f, lic / name / f.name)
        url = (data.get("urls", {}).get("stable", {}) or {}).get("url", "")
        sources.append(f"{name} {data['versions']['stable']} ({data.get('license')}): {url}")
    (lic / "SOURCES").write_text(
        "Built by Homebrew (https://brew.sh); each program's source code:\n"
        + "\n".join(sources) + "\n")
    if ON_MAC:
        # Apple's install_name_tool leaves the old signature, which no longer
        # matches; llvm's writes a new one.  Sign what was changed, ad hoc.
        for path in sorted(done):
            subprocess.run([CODESIGN, "--force", "--sign", "-", str(path)], check=True,
                           capture_output=True)
    log(f"lftp bundled with {len(done) - 1} libraries (needs macOS {version} or newer)")


def bundle_version(version: str) -> str:
    """The version Finder and Launch Services read: 1.2.0-rc.1 becomes
    1.2.0rc1, as in the wheel and the Arch package. A dash makes macOS
    misread the number, and dropping the candidate part would make it look
    like the stable release. Apple's all-number form only matters on the
    App Store. About, --version and the zip keep the displayed version."""
    match = re.fullmatch(r"(\d+(?:\.\d+)*)(?:-(a|b|rc)\.?(\d+))?", version)
    if not match:
        raise ValueError(f"can't make a bundle version from {version!r}")
    number, stage, count = match.groups()
    return number + (f"{stage}{count}" if stage else "")


INFO_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>{title}</string>
  <key>CFBundleDisplayName</key><string>{title}</string>
  <key>CFBundleExecutable</key><string>{title}</string>
  <key>CFBundleIdentifier</key><string>{identifier}</string>
  <key>CFBundleIconFile</key><string>{title}.icns</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>{bundle_version}</string>
  <key>CFBundleVersion</key><string>{bundle_version}</string>
  <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
  <key>LSMinimumSystemVersion</key><string>{minimum}</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.utilities</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSSupportsAutomaticGraphicsSwitching</key><true/>
  <key>NSAppSleepDisabled</key><true/>
  <key>NSLocalNetworkUsageDescription</key>
  <string>{title} connects to file servers on your network when you ask it to.</string>
  <key>NSHumanReadableCopyright</key><string>MIT licence</string>
</dict>
</plist>
"""
# Chosen with the user (2026-12-04), after the GitHub address.  Never change
# it: macOS keeps Keychain items and folder permissions per identifier.
IDENTIFIER = "io.github.mytus1.ftptus"

LAUNCHER = """#!/bin/sh
# FTPtus.app start-up: the bundled Python runs the app from the bundle.
contents="$(cd "$(dirname "$0")/.." && pwd -P)"
export PYTHONHOME="$contents/Resources/python"
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1
unset PYTHONPATH PYTHONSTARTUP PYTHONSAFEPATH
# Apps opened from the Finder get a bare PATH; Homebrew's lftp (the fallback
# when the bundled one can't run) and rclone live in these.
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
exec "$contents/MacOS/{title}-python" -s -P -m ftptus "$@"
"""


def make_icns(dest: Path) -> None:
    """The app icon, drawn from the SVG at each size macOS asks for, as PNGs
    in an .icns container."""
    import struct
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    _app = QGuiApplication.instance() or QGuiApplication([])
    svg = QSvgRenderer(str(REPO / "data" / "icons" / "hicolor" / "scalable" / "apps" / "ftptus.svg"))
    entries = (("icp4", 16), ("icp5", 32), ("icp6", 64), ("ic07", 128), ("ic08", 256),
               ("ic09", 512), ("ic10", 1024), ("ic11", 32), ("ic12", 64), ("ic13", 256),
               ("ic14", 512))
    chunks = []
    for kind, size in entries:
        image = QImage(size, size, QImage.Format_ARGB32)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        svg.render(painter)
        painter.end()
        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QIODevice.WriteOnly)
        image.save(buf, "PNG")
        png = bytes(data)
        chunks.append(kind.encode() + struct.pack(">I", len(png) + 8) + png)
    body = b"".join(chunks)
    dest.write_bytes(b"icns" + struct.pack(">I", len(body) + 8) + body)


def precompile(site: Path, stdlib: Path) -> None:
    """Bytecode made here (the same Python version), since the app can't
    write it inside its own bundle."""
    if sys.version_info[:2] != tuple(int(x) for x in PY_SHORT.split(".")):
        log(f"skipping precompile: this is Python {sys.version_info[0]}.{sys.version_info[1]}")
        return
    import compileall
    if not compileall.compile_dir(
        str(stdlib), quiet=1, workers=4, stripdir=str(stdlib),
        invalidation_mode=__import__("py_compile").PycInvalidationMode.UNCHECKED_HASH,
    ):
        sys.exit("bytecode compilation failed")


def verify(app: Path) -> None:
    """Every Mach-O file in the bundle is thin arm64 with a signature that
    matches it; nothing is left pointing at Homebrew or at this computer."""
    problems = []
    contents = app / "Contents"
    site = contents / "Resources" / "python" / "lib" / f"python{PY_SHORT}" / "site-packages"
    for path in (site / "ftptus/ui/main_window.py", site / "ftptus/macos/keychain.py",
                 site / "keyring/backends/macOS/api.py", site / "psutil/__init__.py",
                 site / "PySide6/Qt/plugins/platforms/libqcocoa.dylib"):
        if not path.is_file():
            problems.append(f"missing {path.relative_to(app)}")
    for path in (contents / "MacOS" / APP_TITLE, contents / "MacOS" / f"{APP_TITLE}-python",
                 contents / "Resources/lftp/bin/lftp"):
        if not path.is_file() or not os.access(path, os.X_OK):
            problems.append(f"missing or not executable: {path.relative_to(app)}")
    count = 0
    for path in app.rglob("*"):
        if path.is_symlink() or not path.is_file() or not macho_kind(path):
            continue
        count += 1
        why = signature_problems(path)
        if why:
            problems.append(f"{path.relative_to(app)}: {why}")
            continue
        for lib in links(path):
            if lib.startswith(("@@", "/opt/", "/usr/local/", "/home/")):
                problems.append(f"{path.relative_to(app)} loads {lib}")
    if problems:
        sys.exit("bundle check failed:\n  " + "\n  ".join(problems[:40]))
    log(f"checked {count} Mach-O files: all arm64, all signatures match")


def zip_app(app: Path, dest: Path) -> None:
    """A zip that keeps file modes and symbolic links (as `ditto -c -k` does)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in sorted([app, *app.rglob("*")]):
            arc = str(path.relative_to(app.parent))
            st = path.lstat()
            if path.is_symlink():
                info = zipfile.ZipInfo(arc)
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o755) << 16
                zf.writestr(info, os.readlink(path))
            elif path.is_dir():
                info = zipfile.ZipInfo(arc + "/")
                info.create_system = 3
                info.external_attr = (stat.S_IFDIR | 0o755) << 16 | 0x10
                zf.writestr(info, b"")
            else:
                info = zipfile.ZipInfo.from_file(path, arc)
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | stat.S_IMODE(st.st_mode)) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                with open(path, "rb") as fh:
                    zf.writestr(info, fh.read())
    tmp.replace(dest)


def sign_bundle(app: Path) -> None:
    """On a Mac: one ad-hoc signature for the whole bundle (the start-up
    script, Info.plist and resources sealed with it), then codesign's own
    strict check.  On Linux each binary carries its own and the bundle has
    none."""
    if not ON_MAC:
        return
    subprocess.run([CODESIGN, "--force", "--deep", "--sign", "-", str(app)], check=True,
                   capture_output=True)
    check = subprocess.run([CODESIGN, "--verify", "--deep", "--strict", "--verbose=2", str(app)],
                           capture_output=True, text=True)
    if check.returncode:
        sys.exit("codesign --verify failed:\n" + check.stderr)
    log("bundle signed ad hoc; codesign --verify --deep --strict passes")


def build(python: Path, wheels: Path, bottles: dict) -> int:
    global OTOOL, LIPO, NAME_TOOL, CODESIGN
    if ON_MAC:
        OTOOL = need("otool", "")
        LIPO = need("lipo", "")
        NAME_TOOL = need("install_name_tool", "")
        CODESIGN = need("codesign", "")
    else:
        OTOOL = need("llvm-otool", "llvm")
        LIPO = need("llvm-lipo", "llvm")
        NAME_TOOL = need("llvm-install-name-tool", "llvm")
    app = BUILD / f"{APP_TITLE}.app"
    shutil.rmtree(app, ignore_errors=True)
    contents = app / "Contents"
    log("Python")
    site = unpack_python(python, contents)
    log("packages")
    unpack_wheels(wheels, site)
    trim_qt(site)
    log(f"thinned {thin(site)} universal files to arm64")
    copy_app(site)
    log("lftp")
    bundle_lftp(bottles, contents)
    log("Info.plist, start-up script, icon")
    (contents / "Info.plist").write_text(INFO_PLIST.format(
        title=APP_TITLE, identifier=IDENTIFIER, bundle_version=bundle_version(__version__),
        minimum=MACOS_TARGET))
    (contents / "PkgInfo").write_text("APPL????")
    launcher = contents / "MacOS" / APP_TITLE
    launcher.write_text(LAUNCHER.format(title=APP_TITLE))
    os.chmod(launcher, 0o755)
    make_icns(contents / "Resources" / f"{APP_TITLE}.icns")
    shutil.copyfile(REPO / "LICENSE", contents / "Resources" / "LICENSE")
    log("bytecode")
    precompile(site, site.parent)
    verify(app)
    sign_bundle(app)
    out = DIST / f"{APP_TITLE}-{__version__}-macOS-arm64.zip"
    log("zip")
    if ON_MAC:
        # ditto keeps what zipfile can't: the start-up script's signature
        # lives in extended attributes.
        out.parent.mkdir(parents=True, exist_ok=True)
        out.unlink(missing_ok=True)
        subprocess.run(["ditto", "-c", "-k", "--keepParent", str(app), str(out)], check=True)
    else:
        zip_app(app, out)
    size = sum(p.stat().st_size for p in app.rglob("*") if p.is_file() and not p.is_symlink())
    log(f"{out.relative_to(REPO)}: {out.stat().st_size / 1e6:.0f} MB "
        f"({size / 1e6:.0f} MB unpacked)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
