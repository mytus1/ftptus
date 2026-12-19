# FTPtus: notes for Claude

FTPtus is a native PySide6 (Qt 6) desktop client for SFTP, FTPS and FTP that
downloads at full line speed by running lftp with many parallel segments, and
uploads. Two panes like FileZilla: "This computer" beside the server.
Linux (CachyOS/Arch, KDE Plasma, Wayland) is the primary platform; the
macOS version (Apple Silicon, ad-hoc signed) is released alongside it. docs/guide.md explains every feature and how transfers are run
(README.md is only the short landing page);
DESIGN.md is the UI spec.

## Current work
Where things stand (2026-12-19), for picking up on another machine or
another Claude account. This file is the whole handover: Claude's memory
files stay on the machine that wrote them, so anything learned belongs here.
- **1.1.1 is released** (2026-12-19), the same day as 1.1.0, after a
  download to an `smb://` share filled the user's system drive to 0 bytes
  (it is put together in the preparation folder on `/` first):
  - A download never fills a drive: it must fit beside the other running
    downloads' needs plus a floor (`fsinfo.space_floor`), and the poll
    stops it before the drive it writes to falls under that floor
    (`JobManager._low_space`; network shares excluded, statvfs can hang).
  - Found while testing that: a download stopped before lftp first saved
    its pget status (1 s) was later finished with zeros in its holes
    (`lftp -c` trusts the length). `jobs.discard_unresumable` (SEEK_HOLE)
    removes such files before a restart. 1.0.0 and 1.1.0 had this bug.
  - Each file in an open folder download shows its own speed.
  A preview had a real show's title in it (now made up); it is still in
  the published history.
- **1.1.0** (2026-12-19), both asked for by the user that day:
  - Shares opened in Dolphin (`smb://`) can be chosen and downloaded into:
    `ftptus/kiofuse.py` asks KDE's kio-fuse for the share's folder;
    `tests/smb_e2e.py` proves it against a throwaway Samba share.
    kio-fuse's folder changes at every login (kept paths are opened again).
  - A folder download's row in Transfers opens to a row per file, each
    with its own status and bar: lftp writes `find -l` of the folder to
    `<log dir>/<job id>.contents` before the mirror (`jobs.job_files`
    reads it), and the folder's scan measures each file.
  Released before the user had tried either in their own session (their
  call); the macOS zip was again built on Linux. Published without
  `.privacy-words` on this machine: the opsec review was a manual scan of
  everything since 1.0.0 for host names, paths, names and addresses.
- **1.0.0** (2026-12-06, tag `v1.0.0` at 245e6d4; first
  tagged at 49b2534, moved the same hour so the packages carry docs that
  call macOS released, not a preview):
  <https://github.com/mytus1/ftptus/releases/tag/v1.0.0> carries the Arch
  package (GitHub names it `ftptus-1.1.0.0-1-any.pkg.tar.zst`; `:` isn't
  allowed) and `FTPtus-1.0.0-macOS-arm64.zip`. The zip was **built on
  Linux**, so the bundle as a whole isn't signed (each Mach-O is, ad hoc);
  a downloaded copy hasn't been opened on a Mac yet. If macOS calls it
  damaged, the guide's `xattr` step applies; a zip built on the Mac (which
  signs the bundle) can replace it with `gh release upload v1.0.0 <zip>
  --clobber`. The release was published without the `.privacy-words` list
  on this machine (the user chose to), so only e-mail addresses were checked.
- Same day, before the release: the four code issues from the docs review
  (lftp `debug 8` logs with the password filtered out, transfers start and
  finish without the poll, `--norc` and no speed limits, the tests' own
  sandbox), a plain click no longer ticks a row, and the 30 s wait at the
  end of some fast FTP downloads explained in `ftptus/lftp.py` and left as
  is. Details in the progress log of `docs/macos-port.md`.
- **Waiting on the user** (both still true on 2026-12-13): turn on
  "Private vulnerability reporting" for the repository (`gh api -X PUT repos/mytus1/ftptus/private-vulnerability-reporting`),
  or SECURITY.md's report link doesn't work. On Linux, re-run
  `python3 tools/readme_screenshots.py` for the README's KDE look (the
  current images were drawn on the Mac) and commit them.
- **New repository history.** GitHub was recreated on 2026-12-05 with one
  fresh first commit. A clone made before that shares no history with it:
  on every other machine, move the old clone aside and clone again
  (`git clone https://github.com/mytus1/ftptus`), then do the new-machine
  steps below. Never push from an old clone; the pre-push hook would refuse
  its old commits anyway.
- **The macOS version** runs on a real Mac (an M1), ad-hoc signed:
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
  python-build python-installer namcap samba kio-fuse`; the user runs pacman; on a Mac,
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
- **When the user says some work doesn't belong here**, that is already the
  go-ahead to remove it: keep what's useful somewhere else, then take the
  rest out of this checkout at once (edits, new files, branches) and say in
  one line what went. Don't leave it waiting on a cleanup question. Never
  touch files you didn't create, such as an untracked file of the user's.
- **Release docs treat every platform as released.** "For macOS and Linux"
  means equal footing everywhere (README badge and Install, guide headings,
  changelog), with no "preview" or "draft" wording; the facts stay (not
  signed by Apple, what hasn't been tried). Before any tag, grep the docs
  for preview/draft/unreleased and check the README's Install names against
  the real assets: the package ships README.md and docs/guide.md inside it.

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
Development versions went up to 1.4.3; the first release was **1.0.0**
(2026-12-06). The Arch package has `epoch=1` so pacman counts
`1:1.0.0` as newer than 1.4.3: never remove or lower it. To make one:
1. Bump the version in `ftptus/__init__.py` and `packaging/arch/PKGBUILD`
   (`pkgver`; build.sh also sets it), add a `<release>` entry to
   `data/ftptus.metainfo.xml` and a CHANGELOG.md section. The macOS
   bundle and zip take the version from `ftptus/__init__.py`.
2. Run every check below, commit, then build: `cd packaging/arch && ./build.sh`.
3. `python3 tools/privacy_check.py --history`, push, then
   `git tag -a vX.Y.Z -m "FTPtus X.Y.Z" && git push origin vX.Y.Z` and
   `gh release create vX.Y.Z packaging/arch/ftptus-1:X.Y.Z-1-any.pkg.tar.zst
   packaging/macos/dist/FTPtus-X.Y.Z-macOS-arm64.zip --title "FTPtus X.Y.Z"
   --notes-file <notes>` (with the `mytus1` gh account active). Build the
   zip with `python3 packaging/macos/build.py` (better on the Mac, which
   signs the whole bundle). The notes: install lines for both, then that
   CHANGELOG section. Update the file names in README.md's and the guide's
   Install sections (GitHub writes the package's `1:` as `1.`).

## Checks
```bash
python -m unittest discover -s tests/unit -t .     # ~1,100 tests on Linux; offline, sandboxed
for f in tests/previews/*.py; do python3 "$f"; done   # every UI state, light and dark, with self-checks
python3 tests/smoke_gui.py                          # the real window on the desktop, offline
python3 tests/ftp_e2e.py                            # real window vs local FTP/FTPS servers (needs pyftpdlib, pyopenssl)
python3 tests/smb_e2e.py                            # real window into a throwaway Samba share via kio-fuse (Linux; skips without samba, kio-fuse)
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
- `ftptus/lftp.py`: lftp scripts and how lftp is started; `ftptus/jobs.py`: the download queue;
  `ftptus/logfilter.py`: a verbose job's lftp output, password removed, on its way to the log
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
- `packaging/macos/build.py`: builds FTPtus.app and its zip (arm64), on the Mac or on Linux; see the port plan
