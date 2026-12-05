#!/bin/sh
# Remove the launcher and .desktop entry.  Leaves settings and the queue alone.
set -eu
rm -f "$HOME/.local/share/applications/ftptus.desktop"
rm -f "$HOME/.local/bin/ftptus"
rm -f "$HOME/.local/share/icons/hicolor/scalable/apps/ftptus.svg"
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
fi
echo "Removed the desktop entry and launcher symlink."
echo "Your settings are still in ~/.config/ftptus/,"
echo "the download list and logs in ~/.local/state/ftptus/,"
echo "and the preparation folder in ~/.cache/ftptus/."
