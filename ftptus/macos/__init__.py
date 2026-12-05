"""macOS implementations, picked once at import by the module they stand in
for (see docs/macos-port.md, "Approach").  Each module here has the same
public functions as the Linux code it replaces; nothing here is imported on
Linux, and macOS-only dependencies (keyring, psutil) are imported only here.
"""
from __future__ import annotations

import sys
from pathlib import Path

IS_MACOS = sys.platform == "darwin"


def bundle_contents() -> Path | None:
    """FTPtus.app/Contents when running from the app bundle, else None.

    The bundle's start-up script runs the bundled Python as
    Contents/MacOS/FTPtus-python (see packaging/macos/build.sh)."""
    exe = Path(sys.executable).resolve()
    contents = exe.parent.parent
    if exe.parent.name == "MacOS" and contents.name == "Contents" \
            and (contents / "Info.plist").is_file():
        return contents
    return None


def _version(text: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in text.strip().split("."))
    except ValueError:
        return ()


def bundled_program(name: str, contents: Path | None = None,
                    system: str | None = None) -> str | None:
    """A program shipped inside the bundle (Contents/Resources/<name>/bin/<name>),
    or None from a source checkout, when it isn't there, or when this macOS
    is older than the one it was built for (Resources/<name>/minos, written
    by packaging/macos/build.py): Homebrew's lftp builds need macOS 15, so
    on macOS 14 the app falls back to one on PATH."""
    contents = contents if contents is not None else bundle_contents()
    if contents is None:
        return None
    home = contents / "Resources" / name
    path = home / "bin" / name
    if not path.is_file():
        return None
    try:
        needed = _version((home / "minos").read_text(encoding="ascii"))
    except (OSError, UnicodeDecodeError):
        needed = ()
    if system is None:
        import platform
        system = platform.mac_ver()[0]
    running = _version(system or "")
    if needed and running and running < needed:
        return None
    return str(path)
