# Maintaining FTPtus on macOS

FTPtus supports Apple Silicon on macOS 14 and later. The bundled lftp
requires macOS 15. On 14, install a compatible local lftp. See the
[installation guide](guide.md#macos) for users and
[development setup](../CONTRIBUTING.md#development-environment) for source runs.
The [review handoff](review.md#resume-here) tracks the current revision.

## Build the archive

Run from a clean checkout. The builder assembles a standalone CPython,
arm64 wheels, the app and its Breeze icons from the current commit, and
Homebrew lftp with its libraries. [build.py](../packaging/macos/build.py)
sets the targets and the main versions.
[pins.json](../packaging/macos/pins.json) lists every download with its
version and sha256.

| Build host | Tools | Result |
| --- | --- | --- |
| Apple Silicon | Python 3.14 with pip and PySide6, git, Xcode Command Line Tools, codesign and ditto | Ad-hoc signature on the complete bundle, verified with codesign |
| Linux | Python 3.14 with pip and PySide6, git, LLVM tools including llvm-lipo, llvm-otool and llvm-install-name-tool | Individual Mach-O signatures only. Native execution still needs a Mac. |

```bash
python3 packaging/macos/build.py
python3 tests/check_package.py "packaging/macos/dist/FTPtus-$(python3 -c 'import ftptus; print(ftptus.__version__)')-macOS-arm64.zip"
```

The first build downloads dependencies. Use `--fetch-only` to populate
`packaging/macos/cache/` or `--offline` to reuse a complete cache. Every
build checks each file against its pin, cached files included, and bundles
only the pinned ones. The builder replaces `packaging/macos/build/FTPtus.app` and the matching zip in
`packaging/macos/dist/`. Quit any old instance with ⌘Q before launching.
Use the zip unpacked into a fresh folder to check the delivered app.
Neither build is notarized or signed by Apple.

**Changing a dependency.** Edit `PY_RELEASE`, `PY_VERSION` or `WHEELS` in
`build.py` if needed, then run the command below. It asks PyPI, GitHub and
Homebrew for the current files and rewrites `pins.json`, which can also move
lftp and the packages the wheels need. A pin records what the publisher
offered that day. It doesn't show that the file is trustworthy, so review the
difference before committing it.

```bash
python3 packaging/macos/build.py --update-pins
git diff packaging/macos/pins.json
```

## Native checks

Run the [shared checks](../CONTRIBUTING.md#running-the-checks) and the
package checker above on Apple Silicon. Record macOS version, chip,
source commit, build host, skips and failures. The package test runs
the bundled interpreter. It cannot establish Finder launch behavior.

- Open the unpacked app in Finder. Check the first-launch prompt, About
  version, light and dark icons, menu bar, shortcuts and Finder drops.
  Use VoiceOver to navigate both panes and listen for connection errors.
- Use disposable accounts and files. Exercise Keychain opt-in, lookup
  after relaunch, denial and desktop notifications. Check folder and
  local network permission prompts on an approved test setup.
- Transfer on APFS and a mounted share. Compare bytes after stopping a
  segmented download in its first second, restarting and resuming. Check
  case and Unicode collisions, expanded folder rows and per-file speeds.
- On approved test devices check exFAT preparation and reconnection,
  plus read-only NTFS refusal. Previous tests used FAT and exFAT disk
  images. Physical devices need separate checks.
- Check minimized activity, idle sleep, normal quit and cancellation.
  Arrange a real logout test separately with permission. Confirm transfers
  come back paused and no transfer helper survives shutdown.

## Approach

Keep platform-specific implementations under `ftptus/macos/`. Shared
modules select adapters at import where practical. Keep keyring and
psutil dependencies on the Mac side. Run Linux checks including the Arch
package before release. The numbers below preserve references in source
comments and tests.

| Item | Area | Implementation |
| --- | --- | --- |
| 1–2 | Startup and storage | `__main__.py` checks dependencies. `paths.py` uses Application Support, Caches and the `FTPTUS_HOME` override. |
| 3 | Child processes | `lifeline.py` watches a pipe and terminates registered lftp process groups on EOF. Linux uses setpriv. |
| 4 | Connection counts | `procinfo.py` uses psutil for SSH children and established FTP connections. |
| 5–6 | Passwords and notifications | `keychain.py` selects the macOS backend directly. `notify.py` passes text as arguments to osascript via the shared worker. |
| 7–8 | Icons and style | `icons.py` and `style.py` use bundled Breeze assets and a Fusion proxy. Regenerate assets with `tools/macos_icons.py` and retain the licences. |
| 9 | Single instance | `__main__.py` handles the lock and local socket. |
| 10–11 | Session and menus | `session.py` distinguishes logout from ordinary quit. `menubar.py` owns the app-wide Qt menu. |
| 12–14 | Drives and moves | `mounts.py` reads the mount table and identifies drives under `/Volumes`. `durable.py` handles full flushes before removing prepared data. |
| 15–16 | Names and permissions | `naming.py` handles collisions. `localfs.py` explains Files and Folders permissions. |
| 17–19 | Connections | `lftp.py` handles OpenSSL options and SSH. The bundle declares local network usage. |
| 20–21 | Activity and opening files | `activity.py` holds an activity while transfers run and allows system sleep. Qt opens folders and logs. |
| 22–24 | Distribution | The bundle builder, platform tests and installation guide are linked above. |
| 25 | Upload progress | `fdinfo.py` uses libproc for file offsets and folder reads. |
| 26–29 | Desktop behavior | Shared appearance, places, drag and drop and loopback upload tests use platform-specific paths and fixtures. |

## Risks

- A new ad-hoc signature can trigger another Keychain prompt after an
  update. Preserve the bundle signature by packaging with ditto on macOS.
- On SMB, a stat of the file lftp is writing can block the UI. Keep
  network measurements off the GUI thread. Prepare downloads to SMB,
  NFS, AFP and WebDAV locally, then copy in one pass. Resume at the
  existing partial data even when the preparation setting changes.
- During a pending quit prompt, a second AppKit termination can exit
  before transfers pause. Complete the in-progress close when handling
  logout. See `MainWindow.quit_without_asking`.

## Progress log

Earlier M1 testing confirmed that native menu shortcuts require real
NSEvents. Synthetic QTest keys can miss them. A real ⇧⌘. arrives as
Ctrl+Shift+Period in Qt. Registering Ctrl+> too causes ambiguity.
See [macOS differences](../DESIGN.md#macos-differences) for focus rules.

The [review results](review.md#verification-and-limits) distinguish
previous Mac observations from the latest Linux-built archive. The
original port diary is available with
`git show 4833e5f:docs/macos-port.md`.
