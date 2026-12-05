# FTPtus: notes for Claude

FTPtus is a native PySide6 (Qt 6) desktop client for SFTP, FTPS and FTP that
downloads at full line speed by running lftp with many parallel segments, and
uploads. Two panes like FileZilla: "This computer" beside the server.
Linux (CachyOS/Arch, KDE Plasma, Wayland) is the primary platform; a macOS
port runs as an unreleased draft app on Apple Silicon. docs/guide.md explains every feature and how transfers are run
(README.md is only the short landing page);
DESIGN.md is the UI spec.

## Current work
Where things stand (2026-12-06), for picking up on another machine:
- **Next up: four code issues** found while the docs were fact-checked
  (2026-12-06; details in the newest entry of the progress log in
  `docs/macos-port.md`). For each: reproduce, fix with a unit test, and
  update `docs/guide.md` (and `CONTRIBUTING.md` for 4) where it describes
  the behaviour.
  1. **Verbose logging may miss lftp's debug output.** With
     `Settings.verbose_logging = True`, a headless FTP download through
     `JobManager` (against `tests/unit/test_lftp_ftp_live._Server`) logged
     36 lines and no `--->` protocol lines, though `ftptus/lftp.py` adds
     `debug 3`. Find where lftp sends it (stderr, a tty, `debug -o`), get it
     into the job log, and prove no password ever appears there (FTP, FTPS,
     SFTP).
  2. **About 1.8 s of overhead per transfer.** Plain `lftp pget -n 16` of
     64 MiB from pyftpdlib capped at 2 MiB/s per connection takes ~2.1 s;
     the same through `JobManager` takes ~3.9 s (`tools/readme_benchmark.py`
     measures it). Profile from `JobManager._start` to Done and remove
     avoidable waits without weakening any check; then re-run the benchmark
     and `tools/readme_graphic.py`.
  3. **lftp still reads `~/.lftprc` and `/etc/lftp.conf`** (started without
     `--norc`, `ftptus/lftp.py` ~146-156), so a `net:limit-rate` there slows
     FTPtus. Ask the user before changing it: `--norc` would make the app
     ignore them (check lftp 4.9.3 has it and nothing relies on rc files).
  4. **`tests/smoke_gui.py` deletes `FTPTUS_HOME`** when it ends (~line 338),
     and the previews use it as their sandbox (`tests/previews/_harness.py`
     ~40): a portable copy set there would be lost. Make the tests always
     use their own temporary folder, then drop the warning from
     `CONTRIBUTING.md` and the guide's Tests section.
- **Waiting on the user:** turn on "Private vulnerability reporting" for the
  repository (`gh api -X PUT repos/mytus1/ftptus/private-vulnerability-reporting`),
  or SECURITY.md's report link doesn't work. On Linux, re-run
  `python3 tools/readme_screenshots.py` for the README's KDE look (the
  current images were drawn on the Mac) and commit them.
- **New repository history.** GitHub was recreated on 2026-12-05 with one
  fresh first commit. A clone made before that shares no history with it:
  on every other machine, move the old clone aside and clone again
  (`git clone https://github.com/mytus1/ftptus`), then do the new-machine
  steps below. Never push from an old clone; the pre-push hook would refuse
  its old commits anyway.
- **Unreleased work** (see CHANGELOG "Unreleased"): Linux fixes from real
  use, plus the macOS port's fixes (network shares staged on the Mac,
  read-only drives refused, Mac key names). Next release: 1.5.0, built on
  Linux after the Phase 7 gate in `docs/macos-port.md`.
- **The macOS port** runs on a real Mac (an M1) as an unsigned draft app:
  `packaging/macos/build.py` builds it. Read `docs/macos-port.md` before
  changing anything for macOS, continue from its progress log, and add an
  entry at the end of every session.
- **Still open: a Linux crash** the user saw once, after adding a server
  and then connecting. It didn't reproduce offscreen. First step: with the
  user's permission, read `coredumpctl info ftptus`, or have them run
  `ftptus --verbose` from a terminal until it crashes and read the error.
- **On a new machine:** set the commit identity (see Publishing), run
  `./tools/install-hooks.sh`, ask the user for the `.privacy-words` list,
  and install the check tools (`python-pyftpdlib python-pyopenssl
  python-build python-installer namcap`; the user runs pacman; on a Mac,
  `pip install pyftpdlib pyopenssl` in `.venv` and `brew install lftp`).

## Hard rules
1. **Verify, don't assume.** Check a package or program is installed before
   using it. If it's missing, tell the user the exact command and let them run
   it: on Linux `sudo pacman -S <pkg>` (official repositories only, unless the
   user approves AUR), on macOS `brew install <formula>` or `pip install` in
   the project's virtual environment. Never install anything silently.
2. **Never put a password on a command line** (anyone can read it with `ps`).
   lftp gets its script, password included, on stdin; password stores are fed
   on stdin or through an API.
3. **Don't touch `~/.lftprc`** or the user's other configuration without
   asking. The app sets everything lftp needs per job.
4. **Ask before looking outside the project folder:** other drives, the home
   folder (Downloads, `~/.ssh`, `~/.config`), the contents of the user's
   servers, running processes or open files. A yes covers that one look.
5. **Live tests against the user's real server download real data:** only with
   their permission, and only the item they name.
6. **Linux must not get worse.** Code for another platform goes beside the
   Linux code, never in place of it, and the Linux gate in
   `docs/macos-port.md` (Phase 7) passes before any release.
7. **Windows is out of scope, permanently.** macOS is an unofficial,
   ad-hoc-signed app (no App Store, no notarization, no paid certificate).
8. **Remote names are untrusted** (anyone can name files on a server): control
   characters, Unicode direction overrides, `..` and `/` are refused before
   they reach a file name or an lftp script, and names are always shown as
   plain text, never rich text.

## Product and wording
- A general-purpose file transfer client. The UI says "the server", and
  nothing in the project names a particular kind of server.
- Show real paths and names. Don't invent friendly labels for folders (the
  user rejected invented labels such as "Home" for the start folder).
- Written for non-technical people: plain words, simple flows. FileZilla and
  SmartFTP are the user's reference for how file lists and transfer queues
  should behave (sortable, resizable columns; compact rows).
- Keep personal details out of the repository: no real host names, user
  names or file titles. Examples use `sftp.example.com`, `user` and made-up
  titles.

## Working with the user
- Long work: say how long it will take before starting, and give a one-line
  status at each milestone. Otherwise the user has to ask "eta?".
- Parallel sub-agents are welcome for big pieces: each in its own git
  worktree, with a list of the files it owns and the files it must not touch.
  Commit shared definitions (a settings field, an interface) before starting
  them, then merge, re-run every check and look at the results yourself.
- Commit to the local repository (branch `main`) when a piece is done and its
  checks pass. The Linux package is built from the committed HEAD.

## Publishing
- The project is public at <https://github.com/mytus1/ftptus>. Every commit
  is authored as `mytus1 <21057392+mytus1@users.noreply.github.com>`: set it
  in any new clone before the first commit (`git config user.name mytus1`,
  `git config user.email 21057392+mytus1@users.noreply.github.com`). No other
  account's name or address may appear anywhere in the repository.
- The privacy guard: `./tools/install-hooks.sh` (checks every commit, its
  message, and every push), plus the words in a git-ignored
  `.privacy-words` (on a new machine, ask the user for them; it differs
  per machine, so keep both machines' lists the same).
- **When the user asks to remove a word or topic from the project:** add it
  to `.privacy-words` first, before editing anything, so the hooks refuse
  it from then on; then remove it everywhere, and check the whole history
  (`python3 tools/privacy_check.py --history`). Never name the word in a
  commit message, a comment or a doc ("remove every mention of X" is itself
  a mention). If it is in commits already pushed, tell the user: only a new
  history removes it from GitHub.
- README.md is a short landing page; details go in `docs/guide.md`. Its
  screenshots come from `tools/readme_screenshots.py` (made-up data only;
  run it on KDE for the Linux look). Its speed chart is measured, never
  typed in: `tools/readme_benchmark.py` writes `docs/images/benchmark.json`,
  then `tools/readme_graphic.py` draws the charts from it. Every claim in the
  README must be backed by code or a measurement; say where it doesn't help.
- After installing a new build, the user must quit the running app fully
  (Ctrl+Q) before testing: it's single-instance, so starting it again only
  brings the old window forward.

## Releases
The history was restarted on 2026-12-05 (one fresh first commit; the old
repository and its 1.4.3 release were deleted from GitHub for privacy).
Last version released: **1.4.3**; the next is 1.5.0. To make one:
1. Bump the version in `ftptus/__init__.py`, `packaging/arch/PKGBUILD`
   (`pkgver`), the README badge and `data/ftptus.metainfo.xml` (a
   `<release>` entry); add a CHANGELOG.md section.
2. Run every check below, commit, then build: `cd packaging/arch && ./build.sh`.
3. `python3 tools/privacy_check.py --history`, push, then
   `git tag -a vX.Y.Z -m "FTPtus X.Y.Z" && git push origin vX.Y.Z` and
   `gh release create vX.Y.Z packaging/arch/ftptus-X.Y.Z-1-any.pkg.tar.zst
   --title "FTPtus X.Y.Z" --notes-file <that CHANGELOG section>` (with the
   `mytus1` gh account active).

## Checks
```bash
python -m unittest discover -s tests/unit -t .     # ~1,100 tests on Linux; offline, sandboxed
for f in tests/previews/*.py; do python3 "$f"; done   # every UI state, light and dark, with self-checks
python3 tests/smoke_gui.py                          # the real window on the desktop, offline
python3 tests/ftp_e2e.py                            # real window vs local FTP/FTPS servers (needs pyftpdlib, pyopenssl)
cd packaging/arch && ./build.sh                     # Linux package (runs the unit tests and namcap)
python3 tools/privacy_check.py --history            # no personal details in any commit
```
Some unit tests start real servers on 127.0.0.1 (pyftpdlib FTP/FTPS, an
asyncssh SSH server, `sshd` as the user with throwaway keys) and skip
themselves when those aren't available. The commit hooks
(`tools/install-hooks.sh`) run the privacy check; never bypass them.
`tests/acceptance.py` talks to the user's real server: see rule 5.

## Where things are
- `ftptus/sftp.py`, `ftptus/ftp.py`: browsing connections (same interface), `ftptus/certs.py`: FTPS certificate trust
- `ftptus/lftp.py`: lftp scripts and how lftp is started; `ftptus/jobs.py`: the download queue
- `ftptus/fsinfo.py`, `ftptus/places.py`: drives, filesystem types, staging for NTFS/exFAT/FAT
- `ftptus/progress.py`: bytes done, connection counts; `ftptus/paths.py`: the app's own folders
- `ftptus/credentials.py`, `ftptus/notify.py`, `ftptus/hostkey.py`: keyring, notifications, SSH host keys
- `ftptus/naming.py`: free names ("Name (2)"); `ftptus/localfs.py`: listing this computer's folders
- `ftptus/ui/`: the window (`main_window.py`), "This computer" (`local_pane.py`), the server
  (`browser.py`), Transfers (`downloads_panel.py`), the name-clash question (`conflict_dialog.py`)
- `tools/privacy_check.py`: personal-detail scan; the words live in the git-ignored `.privacy-words`
- `packaging/arch/`: PKGBUILD and `build.sh`; `docs/macos-port.md`: the port plan
- `ftptus/macos/`: the macOS stand-ins (Keychain, notifications, lftp reaper, mounts,
  bundled Breeze icons from `tools/macos_icons.py`), picked at import by the Linux modules
- `packaging/macos/build.py`: builds a draft FTPtus.app (arm64) on Linux; see the port plan
