# Contributing to FTPtus

Work happens on `main`. The [handoff](docs/review.md#resume-here) says what
comes next. Read [Design](DESIGN.md) for interaction rules and the
[guide](docs/guide.md) for expected behavior. The app uses Python 3.12+
and PySide6. Both Linux and Apple Silicon macOS use lftp for transfers.

## Maintainer setup

For the project owner's checkout, set the repository-local publishing
identity and install the hooks after reviewing them. External contributors
should use their own public identity.

```bash
git config --local user.name mytus1
git config --local user.email 21057392+mytus1@users.noreply.github.com
./tools/install-hooks.sh
```

The installer leaves unrelated hooks alone. Check its output. The hooks
scan staged changes, commit messages and outgoing commits, including every
file name those commits add, change or remove. Restore the
private word list locally in `.privacy-words` (one entry per line, ignored
by Git). Without it the scanner checks only email addresses. Keep the list
off GitHub. Use fictional servers, accounts and files everywhere, including
screenshots. Review the diff and images manually before publishing.

## Development environment

Run commands from the repository root. Check installed dependencies first.

**Arch Linux / CachyOS** uses the packages in
[PKGBUILD](packaging/arch/PKGBUILD). The following covers the app, local
servers, KDE share test and package build.

```bash
sudo pacman -S --needed python pyside6 shiboken6 python-asyncssh python-cryptography lftp openssh util-linux qt6-svg hicolor-icon-theme
sudo pacman -S --needed python-pyftpdlib python-pyopenssl samba kio-fuse
sudo pacman -S --needed base-devel git pacman-contrib python-build python-installer python-setuptools python-wheel namcap
```

**Apple Silicon** needs Xcode Command Line Tools and Homebrew for the
commands below. The Mac package needs Python 3.14, the version it bundles.
Activate the virtual environment again in each new shell.

```bash
brew install lftp python@3.14
python3.14 -m venv .venv
source .venv/bin/activate
python3 -m pip install PySide6 asyncssh cryptography keyring psutil pyftpdlib pyopenssl
```

Check the source version with `python3 -m ftptus --version`. To try the UI
with generated data, start with `python3 tests/previews/main_window.py`.
Launching `python3 -m ftptus` normally uses the person's settings. Fully
quit a previous instance first (Ctrl+Q or ⌘Q).

## Running the checks

Run the following for code changes on both platforms. The tests use
temporary app state. Allow loopback sockets for the FTP, FTPS and SSH
servers. Use a Wayland or Cocoa session for the desktop checks.

```bash
python3 -m unittest discover -s tests/unit -t .
(
  set -e
  export QT_SCALE_FACTOR=1
  for f in tests/previews/[a-z]*.py; do python3 "$f"; done
  for scale in 1.5 2; do
    QT_SCALE_FACTOR="$scale" python3 tests/previews/accessibility.py
  done
)
python3 tests/smoke_gui.py
python3 tests/ftp_e2e.py
python3 tests/transfer_soak.py 250
```

- Review skips and failures. The upload tests may skip a temporary
  unprivileged `sshd`. Filesystem behavior, Linux interfaces and Apple
  framework tests depend on the platform.
- Inspect both themes in `$PREVIEW_OUT` or the system temporary directory's
  `ftptus-previews`. Check 16-point text at 100%, 150% and 200%. Verify
  speech separately with Orca and VoiceOver.
- On Linux, run `python3 tests/smb_e2e.py` in a KDE session. It uses a
  throwaway Samba share and the session's kio-fuse service. Read the
  output because a missing dependency can cause a successful skip.
- The soak test compares 2,000 local uploads and downloads. Resource
  samples describe the controller between batches.
- **Keep `tests/acceptance.py` separate.** It downloads real data. Only
  run it with explicit permission for the server and files involved.

For documentation changes check local links, cited commands and version
labels. Before committing review `git diff --cached --check` and
`git diff --cached`. Before pushing run `python3 tools/privacy_check.py --history`.

## Building and checking packages

Use a clean checkout of the exact commit to test. Both builders can
overwrite a previous output with the same version. Both package the app
files of `HEAD` and warn about uncommitted changes. The build scripts, the
PKGBUILD, the Mac pins and the Arch version still come from disk. Keep older
installers separately.

```bash
git rev-parse HEAD
(cd packaging/arch && ./build.sh)   # Arch only, includes unit tests
python3 packaging/macos/build.py   # see macOS notes for host tools
```

Run `python3 tests/check_package.py PATH_TO_PACKAGE` once per trusted
local artifact from that checkout. It fails if an app file is missing,
different from `HEAD` or not expected, then smoke-tests the unpacked app on
its native desktop without installing it. On Linux the Mac zip receives archive checks only. See the
[Mac build and native checks](docs/macos-port.md) for signing, output
paths and manual tests. Review namcap output on Arch. The PKGBUILD
explains the runtime dependencies that can generate warnings.

## Versioning review builds

Give each candidate a distinct identity, starting with `1.2.0-rc.1` then
`1.2.0-rc.2` if revised. Reserve `1.2.0` for the verified stable build.
Set the displayed version in `ftptus/__init__.py` only. About,
`ftptus --version` and the Mac zip name show it as written.

| Where | `1.2.0-rc.1` becomes |
| --- | --- |
| Wheel | `1.2.0rc1` (setuptools normalizes it) |
| Arch package, source archive and folder | `1:1.2.0rc1-1` (`build.sh`) |
| Mac `CFBundleShortVersionString` and `CFBundleVersion` | `1.2.0rc1` (`bundle_version()` in `build.py`) |
| Mac zip | `FTPtus-1.2.0-rc.1-macOS-arm64.zip` |
| AppStream release | `1.2.0~rc1`, `type="development"` |

Only plain numbers (`1.2.0`), optionally followed by an `a`, `b` or `rc`
suffix in the form `-rc.N`, are accepted, with no leading zeros. Both
builders refuse anything else before doing any work.
`tests/unit/test_release_version.py` runs the same versions through both and
checks that they agree with the wheel. Keep `epoch=1` for upgrades from
early builds. Before building a candidate:

1. Update the [changelog](CHANGELOG.md) and the
   [AppStream release](data/ftptus.metainfo.xml). Its date must be the day
   the candidate is tagged. Run `appstreamcli validate --no-net` on it.
2. Run `./packaging/arch/build.sh --version` and the two comparisons
   below. Both must return `-1`.
3. Commit, then build both packages from a clean checkout of that commit.
   Record the source commit, filenames and test results. Build and check
   both packages again after any change to the release commit.

```bash
vercmp 1:1.1.1-1 1:1.2.0rc1-1
vercmp 1:1.2.0rc1-1 1:1.2.0-1
```

## Publishing

Keep stable download links in the README and guide during candidate testing.
For an approved stable release, check the final asset names in both docs
before building. Remove the next-version notices from both documents.
GitHub has replaced the Arch filename's `1:` with `1.`.
Publish both platforms from the same verified commit. Use an annotated
`vX.Y.Z` tag, attach both installers and include install instructions and
the matching changelog entry. Verify the links after publication.

Use `tools/readme_screenshots.py` on KDE with fictional data. Regenerate
measured charts with `tools/readme_benchmark.py` followed by
`tools/readme_graphic.py`. Keep the measurement conditions visible.

Contributions use the [MIT licence](LICENSE).
