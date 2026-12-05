#!/bin/sh
# Install the .desktop entry and a launcher on PATH, pointing at this checkout.
set -eu

repo=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
launcher="$repo/bin/ftptus"
apps="$HOME/.local/share/applications"
bindir="$HOME/.local/bin"

if [ ! -x "$launcher" ]; then
    echo "error: $launcher is missing or not executable" >&2
    exit 1
fi

missing=''
python3 -c 'import PySide6' 2>/dev/null || missing="$missing pyside6"
python3 -c 'import asyncssh' 2>/dev/null || missing="$missing python-asyncssh"
command -v lftp >/dev/null 2>&1 || missing="$missing lftp"
if [ -n "$missing" ]; then
    echo "Missing dependencies. Install them first:" >&2
    echo "  sudo pacman -S$missing" >&2
    exit 1
fi

mkdir -p "$apps" "$bindir"

sed "s|@EXEC@|$launcher|" "$repo/share/ftptus.desktop.in" \
    > "$apps/ftptus.desktop"
chmod 644 "$apps/ftptus.desktop"

ln -sf "$launcher" "$bindir/ftptus"

icondir="$HOME/.local/share/icons/hicolor/scalable/apps"
mkdir -p "$icondir"
install -m644 "$repo/data/icons/hicolor/scalable/apps/ftptus.svg" "$icondir/"

if pacman -Q ftptus >/dev/null 2>&1; then
    echo "Note: the ftptus package is also installed. This developer"
    echo "copy now takes precedence in the launcher; run ./uninstall.sh to go back"
    echo "to the packaged version."
fi

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$apps" >/dev/null 2>&1 || true
fi

echo "Installed:"
echo "  $apps/ftptus.desktop"
echo "  $bindir/ftptus -> $launcher"
echo
echo "It should now show up in the KDE launcher as 'FTPtus'."
case ":$PATH:" in
    *":$bindir:"*) ;;
    *) echo "Note: $bindir is not on your PATH." ;;
esac
