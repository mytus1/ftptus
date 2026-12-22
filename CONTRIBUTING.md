# Contributing to FTPtus

Thanks for helping. FTPtus is a desktop file transfer client for people who
aren't technical, so the bar is: it works reliably, it says what's happening
in plain words, and it never loses or overwrites anyone's files.

## Before you start

- **Linux is the main platform** (developed on Arch/CachyOS with KDE Plasma
  on Wayland). There is a Mac version too: an
  ad-hoc-signed app for Apple Silicon, not from the App Store. Read
  `docs/macos-port.md` before changing anything for it. Windows is out of
  scope.
- **Linux must not get worse.** Code for another platform goes beside the
  Linux code, never in place of it.
- `DESIGN.md` is the UI specification; `docs/guide.md` explains every
  feature and how transfers are run.

## Versioning review builds

Give each candidate a distinct version before building installers. For
example, use `1.2.0-rc.1` for the first candidate and `1.2.0-rc.2` for a
revised candidate. Reserve `1.2.0` for the verified stable release.
Record the source commit with each build so a bug report can identify
the exact code tested.

Check that the app and both installers identify the same candidate and
that pacman orders it after the previous stable release and before the
next one. Keep the Arch epoch at `1:`. Leave the stable download links
in the README and guide unchanged until the release is published.

## Running the checks

Every change must pass all of these:

```bash
python -m unittest discover -s tests/unit -t .        # unit tests
for f in tests/previews/*.py; do python3 "$f"; done      # every screen, light and dark
python3 tests/smoke_gui.py                             # the real window on your desktop
python3 tests/ftp_e2e.py                               # real window vs local FTP/FTPS servers
python3 tests/transfer_soak.py 250                     # 2,000 local transfers with byte checks
QT_SCALE_FACTOR=1.5 python3 tests/previews/accessibility.py
(cd packaging/arch && ./build.sh)                      # the Linux package (runs the unit tests, and namcap if installed)
python3 tools/privacy_check.py --history               # no personal details in any commit
```

Run the accessibility preview in separate processes with scale factors
1, 1.5 and 2. It exercises Qt's accessible labels and keyboard focus at
16-point text. Listen with a screen reader on each target desktop too.

For a trusted package built from the same checkout, run
`python3 tests/check_package.py PATH_TO_PACKAGE`. It checks the packaged
source against the working tree. It runs the smoke test from an unpacked
Arch package on Linux or a Mac zip on macOS without installing either.
On Linux, checking a Mac zip verifies the archive and reports the native
test as skipped.

None of them connects to a server outside your computer or touches your own
settings or files: the app's own files go to a temporary folder of their
own, even when `FTPTUS_HOME` is set, and only that folder is deleted at the
end. Some checks do more than run quietly:

- `tests/smoke_gui.py` opens a real window on your desktop for a moment; on
  Linux it needs a Wayland session.
- `tests/ftp_e2e.py` and some unit tests start local FTP and FTPS servers on
  127.0.0.1. They need `python-pyftpdlib` and `python-pyopenssl`: the unit
  tests skip without them, and `ftp_e2e.py` stops with an error naming them.
- Some unit tests run an SSH server (asyncssh) inside the test on 127.0.0.1.
- One live unit test (`test_lftp_upload_live.py`) starts `sshd` as you on
  127.0.0.1, with throwaway keys and settings, to test SFTP uploads; it skips
  itself if `sshd` isn't there or you can't sign in to it.
- `build.sh` builds from the committed HEAD, so commit first. It needs
  `base-devel`, `git`, `pacman-contrib` and the Python build tools (see the
  guide's [Install](docs/guide.md#install) section).

The previews write screenshots to `ftptus-previews` in the system's
temporary folder (`/tmp/ftptus-previews/` on Linux, or `$PREVIEW_OUT`): look
at them when you change the UI.

`tests/acceptance.py` is different: it talks to a real server and downloads
real data. Run it only against a server and files you may use.

The same checks, except `build.sh`, run on macOS (from a virtual environment with the packages
from pip, and lftp from Homebrew; see `docs/macos-port.md`). There:

- tests of Linux's own interfaces (`/proc`, the mount table, `secret-tool`,
  `notify-send`, the desktop trash, Linux wording) skip with "tests Linux's
  own interfaces"; `tests/unit/test_macos*.py` test what stands in for them;
- tests that need file names that aren't UTF-8, or two names that differ
  only in capitals, skip on a disk that can't store them (APFS by default);
- `tests/smoke_gui.py` checks for the native `cocoa` platform instead of
  Wayland.

On Linux, the tests that need macOS itself (the Objective-C runtime) skip.
Any change must still pass every check on Linux.

## Rules for code

- **Never put a password on a command line.** lftp gets its script on stdin.
- **Remote and local file names are untrusted.** Validate them with
  `ftptus/validation.py` before they reach a path or an lftp script, and show
  them as plain text, never rich text.
- **Don't touch the user's own configuration** (`~/.lftprc`, `~/.ssh/config`,
  keys): the app sets everything per job. Its only write to `~/.ssh` adds a
  server's keys to `known_hosts` after the person confirms them.
- Write UI text for non-technical people: "the server", real paths and
  names, no jargon. Follow the familiar conventions for file lists and the
  transfer queue.

## Keeping personal details out

Use made-up names in tests, examples and screenshots (`sftp.example.com`,
`user`, invented file and folder names), never your own servers, user names
or files. To have git refuse commits that contain your personal details:

```bash
./tools/install-hooks.sh
```

Then list the words to refuse (your name, e-mail addresses, host names…) in
`.privacy-words` at the top of the repository; git ignores that file. The
hooks check every commit, its message and every push;
`python3 tools/privacy_check.py --history` checks every commit so far.

## Licence

By contributing you agree that your contribution is released under the MIT
licence (see `LICENSE`).
