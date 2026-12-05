"""The app's own copy of the Breeze icons it uses (inventory item 7).

macOS has no icon themes, so QIcon.fromTheme() would find nothing.  The
icons in ./icons (copied by tools/macos_icons.py) are two small Qt icon
themes named like the Linux ones, "breeze" and "breeze-dark", so
ui/theme.py's light/dark switch picks the matching set as it does on Linux.
"""
from __future__ import annotations

from pathlib import Path

ICONS = Path(__file__).resolve().parent / "icons"


def install(dark: bool) -> bool:
    """Put the bundled themes on the icon search path and choose the one
    matching the colour scheme now.  False when they are missing."""
    from PySide6.QtGui import QIcon

    if not (ICONS / "breeze" / "index.theme").is_file():
        return False
    paths = list(QIcon.themeSearchPaths())
    if str(ICONS) not in paths:
        QIcon.setThemeSearchPaths([str(ICONS), *paths])
    QIcon.setThemeName("breeze-dark" if dark else "breeze")
    return True
