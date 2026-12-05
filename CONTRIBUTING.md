# Contributing to FTPtus

Thanks for helping. FTPtus is a desktop file transfer client for people who
aren't technical, so the bar is: it works reliably, it says what's happening
in plain words, and it never loses or overwrites anyone's files.

## Before you start

- **Linux is the main platform** (developed on Arch/CachyOS with KDE Plasma
  on Wayland). A macOS version is in preview: read `docs/macos-port.md`
  before changing anything for it. Windows is out of scope.
- **Linux must not get worse.** Code for another platform goes beside the
  Linux code, never in place of it.
- `DESIGN.md` is the UI specification; `docs/guide.md` explains how transfers
  are run.

## Running the checks

Every change must pass all of these (they are offline and sandboxed: nothing
touches your own settings, files or servers):

```bash
python -m unittest discover -s tests/unit -t .        # unit tests
for f in tests/previews/*.py; do python3 "$f"; done      # every screen, light and dark
python3 tests/smoke_gui.py                             # the real window on your desktop
python3 tests/ftp_e2e.py                               # real window vs local FTP/FTPS servers
```

`tests/ftp_e2e.py` and the live unit tests need `python-pyftpdlib` and
`python-pyopenssl`; they skip themselves without them. The previews write
screenshots to `ftptus-previews` in the system's temporary folder
(`/tmp/ftptus-previews/` on Linux, or `$PREVIEW_OUT`): look at them when you
change the UI.

The same checks run on macOS (from a virtual environment with the packages
from pip, and lftp from Homebrew; see `docs/macos-port.md`). There:

- tests of Linux's own interfaces (`/proc`, the mount table, `secret-tool`,
  `notify-send`, the desktop trash, Linux wording) skip with "tests Linux's
  own interfaces"; `tests/unit/test_macos*.py` test what stands in for them;
- tests that need file names that aren't UTF-8, or two names that differ
  only in case, skip on a disk that can't store them (APFS by default);
- `tests/smoke_gui.py` checks for the native `cocoa` platform instead of
  Wayland.

On Linux, the tests that need macOS itself (the Objective-C runtime) skip.
Any change must still pass every check on Linux.

## Rules for code

- **Never put a password on a command line.** lftp gets its script on stdin.
- **Remote and local file names are untrusted.** Validate them with
  `ftptus/validation.py` before they reach a path or an lftp script, and show
  them as plain text, never rich text.
- **Don't touch the user's own configuration** (`~/.lftprc`, `~/.ssh`): the
  app sets everything per job.
- Write UI text for non-technical people: "the server", real paths and
  names, no jargon. Follow the familiar conventions for file lists and the
  transfer queue.

## Keeping personal details out

Use made-up names in tests, examples and screenshots (`sftp.example.com`,
`user`, invented film and folder titles), never your own servers, user names
or files. To have git refuse commits that contain your personal details:

```bash
./tools/install-hooks.sh
```

Then list the words to refuse (your name, e-mail addresses, host names…) in
`.privacy-words` at the top of the repository; git ignores that file.
`python3 tools/privacy_check.py --history` checks every commit.

## Licence

By contributing you agree that your contribution is released under the MIT
licence (see `LICENSE`).
