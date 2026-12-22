#!/usr/bin/env bash
# Build the pacman package from the current git commit.
#   ./build.sh            leave ftptus-1:<version>-1-any.pkg.tar.zst here
#   ./build.sh --install  …and install it with pacman (asks for your password)
#   ./build.sh --version  print the package version and stop, building nothing
#
# The build runs in a temporary folder, so the PKGBUILD in the repository is
# never modified (its checksum is filled in on the temporary copy) and makepkg's
# src/ and pkg/ folders never appear in the source tree.
set -euo pipefail

case "${1:-}" in
  ""|--install|--version) ;;
  *) echo "usage: $0 [--install | --version]" >&2; exit 2 ;;
esac

here=$(cd "$(dirname "$0")" && pwd)
name=ftptus
version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$here/../../ftptus/__init__.py")
[ -n "$version" ] || { echo "error: couldn't read __version__" >&2; exit 1; }
# pacman versions can't contain "-". A candidate shown as 1.2.0-rc.1 is
# packaged as 1.2.0rc1, the wheel's own spelling, which pacman sorts after
# 1.1.1 and before 1.2.0. The source archive and its folder use it too.
# The same pattern as bundle_version() in packaging/macos/build.py. In some
# locales bash's 0-9 also matches other scripts' digits, so they are listed.
n='(0|[123456789][0123456789]*)'
if ! [[ $version =~ ^$n(\.$n)*(-(a|b|rc)\.$n)?$ ]]; then
  echo "error: can't make a package version from __version__ = \"$version\"" >&2
  exit 1
fi
pkgver=$(printf '%s\n' "$version" | sed -E 's/-(a|b|rc)\./\1/')
if [ "${1:-}" = "--version" ]; then
  echo "$pkgver"
  exit 0
fi
repo=$(git -C "$here" rev-parse --show-toplevel)

missing=()
for pkg in base-devel python-build python-installer python-setuptools python-wheel \
           python-pyftpdlib python-pyopenssl; do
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
git -C "$repo" archive --format=tar.gz --prefix="$name-$pkgver/" \
  -o "$work/$name-$pkgver.tar.gz" HEAD

cd "$work"
sed -i "s/^pkgver=.*/pkgver=$pkgver/" PKGBUILD
updpkgsums >/dev/null
makepkg --force --cleanbuild

# With makepkg's debug option on, the list also names a ftptus-debug package,
# which makepkg doesn't make for an "any" package.
built=
while IFS= read -r file; do
  case "${file##*/}" in
    "$name"-[0-9]*) built=$file ;;
  esac
done < <(makepkg --packagelist)
[ -f "$built" ] || { echo "error: makepkg didn't leave the $name package" >&2; exit 1; }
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
