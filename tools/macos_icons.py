#!/usr/bin/env python3
"""Copy the Breeze icons the app uses into ftptus/macos/icons (inventory item 7).

macOS has no icon themes, so every QIcon.fromTheme() there would be blank.
This copies the icons FTPtus asks for out of the Breeze and Breeze Dark themes
installed on this Linux computer (breeze-icons, LGPL-3.0-or-later) into two
small Qt icon themes, "breeze" and "breeze-dark", with their own index.theme.
On macOS, ftptus/macos/icons.py puts them on the icon search path.

NAMES is what the app asks for: the names in the code, plus the ones the
previews asked for when run with QIcon.fromTheme recorded (file type icons
included), plus the generic file type icons.  When the app gains an icon,
add its name here and run this again:

    python3 tools/macos_icons.py

Needs breeze-icons installed (sudo pacman -S breeze-icons).
"""
from __future__ import annotations

import configparser
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "ftptus" / "macos" / "icons"
SOURCE = Path("/usr/share/icons")
THEMES = {"breeze": "Breeze", "breeze-dark": "Breeze Dark"}
# breeze-icons ships no licence file; Arch keeps the SPDX texts here.
LICENCES = (Path("/usr/share/licenses/spdx/LGPL-3.0-or-later.txt"),
            Path("/usr/share/licenses/spdx/GPL-3.0-or-later.txt"))
MAX_SIZE = 64        # bigger sizes are never drawn by this app

NAMES = sorted(set("""
application-exit application-menu application-octet-stream application-pdf
application-pgp-keys application-vnd.oasis.opendocument.text application-x-executable
application-x-msdownload application-x-partial-download application-x-tar application-zip
appointment-new arrow-down arrow-left arrow-right audio-flac audio-x-generic bookmarks
checkmark chronometer clock cloud-upload color-management computer computer-laptop
configure dialog-close dialog-error dialog-information dialog-password dialog-warning
document-edit document-new document-open document-open-folder document-open-remote
document-properties document-replace documentinfo download drive-harddisk
drive-removable-media drive-removable-media-usb edit-clear edit-clear-history edit-copy
edit-delete edit-delete-remove edit-find edit-rename emblem-link emblem-symbolic-link
folder folder-cloud folder-desktop folder-documents folder-download folder-downloads
folder-favorites folder-locked folder-network folder-new folder-open folder-remote
folder-root folder-sync go-bottom go-down go-next go-previous go-top go-up help-about
image-jpeg image-x-generic list-add list-remove measure media-flash media-playback-pause
media-playback-start network-connect network-disconnect network-offline network-server
network-workgroup open-menu open-menu-symbolic package-x-generic password-show-off
password-show-on preferences-desktop-color preferences-desktop-theme preferences-system
search security-high security-medium settings-configure sidebar-show-symbolic
system-file-manager text-plain text-x-generic unknown upload user-desktop user-home
user-trash video-matroska video-mp4 video-x-generic view-hidden view-refresh
view-sidetree view-split-left-right view-statistics window-close
""".split()))


def _directories(index: Path) -> tuple[configparser.ConfigParser, list[str]]:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    parser.read(index, encoding="utf-8")
    dirs = [d for d in parser["Icon Theme"]["Directories"].split(",") if d]
    return parser, dirs


def build_theme(name: str, title: str) -> tuple[int, set[str]]:
    src = SOURCE / name
    parser, dirs = _directories(src / "index.theme")
    dst = OUT / name
    if dst.exists():
        shutil.rmtree(dst)
    used: list[str] = []
    found: set[str] = set()
    copied = 0
    for d in dirs:
        section = parser[d] if parser.has_section(d) else None
        if section is None or int(section.get("Size", "0")) > MAX_SIZE:
            continue
        for icon in NAMES:
            path = src / d / f"{icon}.svg"
            if not path.exists():
                continue
            target = dst / d / f"{icon}.svg"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path.resolve(), target)      # links resolved: plain files
            copied += 1
            found.add(icon)
            if d not in used:
                used.append(d)
    lines = ["[Icon Theme]", f"Name={title}",
             "Comment=The Breeze icons FTPtus uses (copied by tools/macos_icons.py)",
             "Inherits=breeze" if name != "breeze" else "Inherits=hicolor",
             f"Directories={','.join(used)}", ""]
    for d in used:
        lines.append(f"[{d}]")
        for key in ("Size", "Context", "Type", "MinSize", "MaxSize", "Threshold"):
            if parser.has_option(d, key):
                lines.append(f"{key}={parser.get(d, key)}")
        lines.append("")
    (dst / "index.theme").write_text("\n".join(lines), encoding="utf-8")
    return copied, found


def main() -> int:
    if not (SOURCE / "breeze" / "index.theme").exists():
        print("breeze-icons is not installed: sudo pacman -S breeze-icons", file=sys.stderr)
        return 1
    OUT.mkdir(parents=True, exist_ok=True)
    everywhere: set[str] = set()
    for name, title in THEMES.items():
        copied, found = build_theme(name, title)
        everywhere |= found
        print(f"{name}: {copied} files, {len(found)} of {len(NAMES)} names")
    missing = sorted(set(NAMES) - everywhere)
    if missing:
        print("not in Breeze (the code falls back to another name):", " ".join(missing))
    for licence in LICENCES:
        if not licence.exists():
            print(f"licence text missing: {licence}", file=sys.stderr)
            return 1
        shutil.copyfile(licence, OUT / licence.name)
    (OUT / "README").write_text(
        "Icons from KDE's Breeze icon theme (breeze-icons), LGPL-3.0-or-later.\n"
        "Source: https://invent.kde.org/frameworks/breeze-icons\n"
        "Copied by tools/macos_icons.py; used on macOS only.\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
