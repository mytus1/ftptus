#!/usr/bin/env bash
# Build the pacman package from the current git commit.
#   ./build.sh            leave ftptus-1:<version>-1-any.pkg.tar.zst here
#   ./build.sh --install  …and install it with pacman (asks for your password)
#
# The build runs in a temporary folder, so the PKGBUILD in the repository is
# never modified (its checksum is filled in on the temporary copy) and makepkg's
# src/ and pkg/ folders never appear in the source tree.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel)
name=ftptus
version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$repo/ftptus/__init__.py")
[ -n "$version" ] || { echo "error: couldn't read __version__" >&2; exit 1; }

missing=()
for pkg in base-devel python-build python-installer python-setuptools python-wheel; do
  pacman -Q "$pkg" >/dev/null 2>&1 || missing+=("$pkg")
done
if [ ${#missing[@]} -gt 0 ]; then
  echo "Install the build tools first:" >&2
  echo "  sudo pacman -S --needed ${missing[*]}" >&2
  exit 1
fi

if ! git -C "$repo" diff --quiet HEAD -- || [ -n "$(git -C "$repo" ls-files --others --exclude-standard)" ]; then
  echo "warning: uncommitted changes are NOT in the package (it builds from HEAD)." >&2
fi

work=$(mktemp -d "${TMPDIR:-/tmp}/$name-build.XXXXXX")
trap 'rm -rf "$work"' EXIT

cp "$here/PKGBUILD" "$work/"
git -C "$repo" archive --format=tar.gz --prefix="$name-$version/" \
  -o "$work/$name-$version.tar.gz" HEAD

cd "$work"
sed -i "s/^pkgver=.*/pkgver=$version/" PKGBUILD
updpkgsums >/dev/null
makepkg --force --cleanbuild

built=$(makepkg --packagelist)
cp "$built" "$here/"
pkgfile="$here/$(basename "$built")"

if command -v namcap >/dev/null 2>&1; then
  echo "--- namcap ---"
  namcap PKGBUILD "$pkgfile" || true
else
  echo "(namcap isn't installed; skipping the package lint: sudo pacman -S namcap)"
fi
echo
echo "Built: $pkgfile"

if [ "${1:-}" = "--install" ]; then
  sudo pacman -U "$pkgfile"
fi
