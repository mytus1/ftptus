# macOS port plan

The plan for making FTPtus run on macOS, written on Linux before any Mac work
started, so that a session on the Mac can pick it up cold. **Read the whole
file before changing code.** Update the [progress log](#progress-log) at the
end of every session.

## Decisions already made (don't reopen them)

- **macOS: yes, unofficial.** No App Store, no notarization, no paid Apple
  Developer account. The app is ad-hoc signed (free; Apple Silicon refuses to
  run unsigned native code at all) and people open it the first time through
  **System Settings › Privacy & Security › Open Anyway**.
- **Windows: never.** Out of scope permanently. Don't add Windows workarounds
  or design for it.
- **lftp stays the transfer engine on macOS too.** Replacing it with a
  cross-platform engine was proposed and rejected.
- **Linux must not get worse.** Linux behaviour stays exactly as built. macOS
  code goes *beside* the Linux code, never instead of it. The Linux gate
  ([Phase 7](#phase-7-the-linux-gate-back-on-linux)) must pass before the port
  is merged and released.
- **Same features, macOS ways.** "Feature parity" means the same features and
  quality with native macOS equivalents (Keychain for KWallet, `/Volumes` for
  `/run/media`, …), not the same technology.

## How to resume on the Mac

1. **Get the repository** from GitHub (it's public):
   `git clone https://github.com/mytus1/ftptus && cd ftptus`.
   Then, **before the first commit**, set this clone's identity (the project
   is published as `mytus1`, and no other account may appear in it):
   ```bash
   git config user.name mytus1
   git config user.email 21057392+mytus1@users.noreply.github.com
   ```
   and turn the privacy guard back on: run `./tools/install-hooks.sh`, then
   ask the user for the words to put in `.privacy-words` (their personal
   details; the file is git-ignored and never leaves the machine, so it
   doesn't come with the clone). To push, `gh` must be signed in with
   `mytus1` as the active account (`gh auth status`).
2. **Tools** (tell the user each command; never install silently):
   - Xcode Command Line Tools: `xcode-select --install`
   - Homebrew (<https://brew.sh>), then `brew install lftp python@3.13`
     (check which Python versions the current PySide6 wheels support first;
     the code needs Python 3.12 or newer). `brew install rclone` is optional
     (setup can read rclone remotes).
3. **A virtual environment for the app and its tests** (from the repo root):
   ```bash
   python3.13 -m venv .venv && source .venv/bin/activate
   pip install PySide6 asyncssh cryptography keyring psutil pyinstaller pyftpdlib pyopenssl
   ```
   `keyring` and `psutil` are macOS-only dependencies (see the inventory);
   `pyinstaller` builds the app; `pyftpdlib` + `pyopenssl` run the local FTP
   test servers.
4. **Start Claude Code in the repo** and say: *"Resume the macOS port: read
   docs/macos-port.md and continue from the progress log."*

## Where things stand on Linux (the baseline)

FTPtus 1.3.1: PySide6 GUI with two panes ("This computer", `ftptus/ui/local_pane.py`,
beside the server, `ftptus/ui/browser.py`); browsing over SFTP
(`ftptus/sftp.py`, asyncssh) and FTP/FTPS (`ftptus/ftp.py`, ftplib); every
download and upload is one lftp process (`ftptus/jobs.py`, scripts from
`ftptus/lftp.py` fed on stdin); saved servers in `ftptus/config.py`. About
30,000 lines of app code. Tests: about 950 unit tests (`tests/unit`, some
against real servers on 127.0.0.1), interface previews with self-checks
(`tests/previews/*.py`), a real-desktop smoke test (`tests/smoke_gui.py`), the
FTP end-to-end test (`tests/ftp_e2e.py`, downloads and uploads through the
window), and the live acceptance script (`tests/acceptance.py`, real server,
only with the user's permission). `docs/guide.md` explains every feature and
how transfers are run; README.md is the short landing page; DESIGN.md is the
UI spec.

## Approach

- **Dispatch at import, Linux branch untouched.** Each module that touches the
  operating system keeps its Linux code exactly as it is. Where macOS needs
  something else, the module picks an implementation once, at import:
  ```python
  if sys.platform == "darwin":
      from .macos.keychain import available, store, lookup, clear  # noqa: F401
  else:
      ...  # today's code, unchanged
  ```
  macOS implementations live in a new package, `ftptus/macos/`, one module per
  area, each with the same public functions as the Linux code it stands in for.
  Avoid scattering `if darwin` checks through the middle of Linux functions; if
  a function needs one, prefer splitting it so the Linux path stays readable.
- **macOS-only dependencies stay macOS-only.** `keyring` and `psutil` are
  imported only on macOS; the Linux package doesn't gain dependencies.
- **Every macOS module gets unit tests with fakes** (like the Linux ones), so
  most of the logic is tested hermetically on both systems.

## Inventory: everything that is Linux-specific today

| # | Area | Linux today | macOS plan | Phase |
|---|---|---|---|---|
| 1 | Start-up dependency check | `__main__._check_dependencies`, `_MISSING_TEMPLATE` (pacman names, `sudo pacman -S`) | Same check; message names Homebrew (`brew install lftp`) when not bundled. No util-linux, no openssh package (ssh ships with macOS) | 1 |
| 2 | App folders | `paths.py`: XDG config / state / cache | `~/Library/Application Support/FTPtus` (settings, `state/` for queue and logs), `~/Library/Caches/FTPtus` (staging, resume backups). Keep `FTPTUS_HOME`. Old-name migration not needed on macOS | 1 |
| 3 | lftp never outliving the app | `lftp.launch_argv`: `setpriv --pdeathsig TERM` (util-linux, Linux only) | No parent-death signal on macOS. **Lifeline process**: one small reaper per app run holds the read end of a pipe; the app tells it each lftp process group (`add <pgid>` / `del <pgid>` lines); on EOF (app quit or crashed) it sends SIGTERM to every group, waits, then SIGKILL. In the bundle, the reaper is the app binary started with a hidden `--lifeline` switch (handled in `__main__` before Qt is imported); from source, `python -m ftptus.macos.lifeline`. Process groups (`start_new_session`, `os.killpg` in `jobs.py`) work as on Linux | 1 |
| 4 | Connection count (Details) | `progress.count_ssh_children` and `count_ftp_connections`: `/proc` | `psutil`: `Process(pid).children(recursive=True)` named `ssh`; `Process(pid).net_connections("tcp")` established to the server port. Check it works for your own processes without admin rights | 1 |
| 5 | Password storage | `credentials.py`: `secret-tool` (libsecret), password on stdin | `keyring` (macOS Keychain through the Security framework; no command line, so no password in `ps`). Same `available/store/lookup/clear` and the same validation. Keychain may ask again after each update (the ad-hoc signature changes) | 1 |
| 6 | Notifications | `notify.py`: `notify-send -- summary body` | `osascript` with the text passed **as arguments**, never pasted into the script (file names are untrusted): `osascript -e 'on run argv' -e 'display notification (item 2 of argv) with title (item 1 of argv)' -e 'end run' -- TITLE BODY`. Native notification APIs need a properly signed app, so they're not an option | 1 |
| 7 | Icons | 68 freedesktop icon names via `QIcon.fromTheme` (`ui/widgets.icon`, `browser._themed`, dialog headers, …): Breeze on KDE | macOS has no icon themes, so they'd all be blank. **Bundle the Breeze icons the app uses** (LGPL-3.0-or-later; ship its licence; take them from the breeze-icons release matching the Linux install, light and dark variants) as a Qt icon theme folder with an `index.theme`, selected only on macOS (`QIcon.setThemeSearchPaths` / `setThemeName`, switching between light and dark with the colour scheme). The names, as of 1.2.0: `application-exit` `application-menu` `application-pgp-keys` `arrow-down` `arrow-left` `arrow-right` `checkmark` `computer` `computer-laptop` `configure` `dialog-close` `dialog-error` `dialog-information` `dialog-ok-apply` `dialog-password` `dialog-warning` `documentinfo` `document-open` `document-open-folder` `document-properties` `download` `drive-harddisk` `drive-removable-media` `drive-removable-media-usb` `edit-clear` `edit-clear-all` `edit-clear-history` `edit-copy` `edit-delete-remove` `edit-find` `fingerprint` `folder` `folder-cloud` `folder-download` `folder-downloads` `folder-open` `folder-root` `go-down` `go-next` `go-previous` `go-up` `help-about` `list-remove` `measure` `media-flash` `media-playback-pause` `media-playback-start` `network-connect` `network-disconnect` `network-offline` `network-server` `object-locked` `open-menu-symbolic` `password-show-off` `password-show-on` `preferences-security` `preferences-system` `search` `security-high` `security-medium` `settings-configure` `text-x-generic` `user-home` `view-hidden` `view-refresh` `view-statistics` `view-visible` `window-close`. To be sure none is missed, record every name the previews ask for (wrap `QIcon.fromTheme` in the preview harness) and check each resolves to a non-null icon on the Mac | 1 |
| 8 | Look and feel | `ui/theme.py` reads the palette; tuned and screenshot-checked against Breeze | macOS style plus the app's stylesheet roles may clash. Render every preview on the Mac in light and dark; decide between the native macOS style and Fusion with the system palette **by screenshots, shown to the user**. Fonts: SF Pro at 13 pt instead of Noto Sans 10; the layout checks in the previews use font metrics and should adapt; fix what they flag. **Done:** Fusion (`ftptus/macos/style.py`); the checks measure text against Noto Sans 10 (`_harness.text_scale`) | 1 |
| 9 | Single instance | `__main__`: `flock` on `instance.lock`; QLocalServer socket in `$XDG_RUNTIME_DIR` | `flock` works on macOS. No `XDG_RUNTIME_DIR`: the socket falls back to the config folder; check the path stays under the 104-byte AF_UNIX limit | 1 |
| 10 | Quitting and logout | SIGTERM/SIGINT/SIGHUP handlers (`_install_signal_handlers`) pause downloads; closing asks "Quit anyway?" | Cmd+Q, Dock › Quit and logout arrive as a quit request, not a signal. Verify Qt routes them through `MainWindow.closeEvent` (pause, save, stop lftp) and that ignoring the close cancels the quit. Logout must not hang on the "Quit anyway?" question: pause and quit without asking, as SIGTERM does on Linux **Done:** every quit path ends in `closeEvent`; logout, restart and shutdown are told apart by the quit Apple event's reason (`ftptus/macos/session.py`) and pause without asking. Not yet tried with a real logout | 4 |
| 11 | Menus and shortcuts | ☰ menu inside the window; Ctrl+L / Ctrl+F / Ctrl+R / Ctrl+, / Alt+Up / Alt+Left | Qt maps Ctrl to Cmd automatically. Add a menu bar on macOS with the standard roles (About FTPtus, Settings… as Cmd+, in the app menu, Quit) via `QAction.MenuRole`. Check Alt+Up / Alt+Left against macOS conventions (Cmd+Up / Cmd+[ in Finder) and add those as alternatives **Done:** `ftptus/macos/menubar.py` (app menu with the ☰ menu's own About, Settings… and Quit; Go: Back Cmd+[ and Up Cmd+Up; Window: Minimize, Zoom) | 4 |
| 12 | Drives, filesystem types, staging | `fsinfo.py`: `/proc/self/mountinfo`; `LINUX_FSTYPES`; `config.STAGING_FSTYPES` (ntfs3, exfat, vfat, …) | Mount table from `psutil.disk_partitions(all=True)` (mount point and type). Good filesystems: `apfs`, `hfs`. Staging candidates: `exfat`, `msdos` and NTFS through third-party drivers (`ntfs`, `ufsd_NTFS`, `tuxera_ntfs`, `macfuse`/`osxfuse`/`fuse-t`). **Measure** whether lftp's segmented writes stall on a macOS exFAT drive as they do on Linux before deciding staging is needed there. Native NTFS is **read-only** on macOS: the destination picker must say the drive can't be written to rather than fail later. **Measured on disk images (2026-12-04):** psutil reports `exfat` and `msdos`; lftp with 16 segments wrote as fast as with 1 (no stall) on an image, so staging stays on for them as the safe choice until a real USB stick is measured. A read-only drive is refused before the download (`fsinfo.read_only`, `jobs.READ_ONLY_DRIVE`); native NTFS not yet seen | 2 |
| 13 | Drive list and "waiting for the drive" | `places.py`: `/run/media/<user>/*`, `/mnt/*`; `drive_root`, `missing_drive` | `/Volumes/*` except the boot volume (a link to `/`) and read-only volumes; drive name = volume name; an unplugged drive is a `/Volumes/<name>` path that isn't a mount point. `/Volumes` is root-owned, so a missing drive can't silently become a folder on the main disk. **Done on disk images:** unplugged before the start, the job waits and runs when it's back; pulled out during the move, it waits ("Waiting for FTPTX to be plugged in") and finishes with the right bytes | 2 |
| 14 | Durable moves to external drives | `jobs.MoveWorker`: `os.fsync` then rename, then delete the staged copy | On macOS `fsync` doesn't flush the drive's own cache: use `fcntl(fd, F_FULLFSYNC)` before deleting the staged copy. **Done** (`ftptus/macos/durable.py`) | 2 |
| 15 | File names on Mac disks | Linux filesystems are case-sensitive | APFS is case-insensitive by default (and normalisation-insensitive; older HFS+ drives store NFD). A folder holding both `a.txt` and `A.txt` would download as one file, the second overwriting the first: detect such clashes before starting and refuse or rename. `free_local_name` already asks the filesystem, so "Name (2)" works; add a test on a case-insensitive volume **Names that aren't UTF-8: decided with the user, done:** a folder download leaves them out, ends Done and names them in a note (`jobs.unsaveable_names`). **Case clashes done:** where a probe file shows the drive ignores case or accents, the folder is listed first (lftp `find`) and alike names after the first are saved as "Name (2)" (`naming.find_clashes`, `lftp.clash_plan`) | 2 |
| 16 | Folder permissions (TCC) | none | macOS asks before an app reads Downloads, Desktop, Documents or a removable volume. Turn "Operation not permitted" (EPERM) into plain advice: allow FTPtus in **System Settings › Privacy & Security › Files and Folders**, then try again. lftp started by the app counts as the app **Done:** the wording (`localfs.FOLDER_ACCESS_ADVICE`); not yet seen with a real TCC refusal | 2 |
| 17 | FTPS certificate pinning in lftp | `lftp.cert_fingerprint`: SHA-1, upper case with colons, **verified with lftp built on GnuTLS** | Homebrew's lftp may be built with OpenSSL. Run `tests/unit/test_lftp_ftp_live.py` (it pins a self-signed certificate) and `tests/ftp_e2e.py`; if the pin isn't accepted, find the format lftp's OpenSSL build uses and choose by the TLS library in `lftp --version`. **Done:** the pin works as is; FTPS uploads get TLS 1.2 through `OPENSSL_CONF` (`lftp.launch_env`) | 3 |
| 18 | SSH | `hostkey.py` (`ssh-keygen`, `ssh-keyscan`), `lftp.SSH_COMMAND` options, `~/.ssh/known_hosts` | Same: macOS ships OpenSSH. Check every option in `SSH_COMMAND` is accepted by the system ssh, that key sign-in works through macOS's ssh-agent (keys with a passphrase stored with `UseKeychain`), and that password sign-in still works through lftp | 3 |
| 19 | Local network | none | Connecting to a server on the home network (a NAS) triggers macOS's "local network" permission. Needs `NSLocalNetworkUsageDescription` in Info.plist; check the browser (Python) and lftp (child process) both get through after allowing it once | 4 |
| 20 | Background throttling and sleep | none | App Nap slows a hidden app's timers (progress polling, the asyncio thread): set `NSAppSleepDisabled` in Info.plist or hold a `ProcessInfo` activity while downloads run. Optional: keep the Mac awake during downloads (`caffeinate -w <pid>` alongside lftp, or a power assertion); the Linux version doesn't do this, so ask the user before adding it **Done:** `ftptus/macos/activity.py` holds an NSProcessInfo activity (user-initiated, idle sleep allowed) while a transfer runs; Info.plist keeps `NSAppSleepDisabled`. App Nap never kicked in during tests from source, so the benefit is unmeasured; check with the built app | 4 |
| 21 | Open folder / open log | `QDesktopServices.openUrl` | Works on macOS (Finder / Console). Check it, and that it isn't blocked by TCC **Done:** `QDesktopServices.openUrl` returns True for a folder named `My Show #1 [Café]` and for a `.log` file (Finder, the default log viewer); no TCC prompt | 4 |
| 22 | Packaging | `packaging/arch/` (PKGBUILD, `build.sh`), desktop entry, AppStream, hicolor SVG icon | **FTPtus.app** built with PyInstaller (see Phase 5): `.icns` from the SVG icon, Info.plist, lftp and its libraries bundled, ad-hoc signed, zipped with `ditto` (or a DMG with `hdiutil`) | 5 |
| 23 | Tests that assume Linux | `tests/unit`: `test_fsinfo`, `test_progress`, `test_lftp`, `test_jobs`, `test_sftp`, `test_rename` touch `/proc`, mountinfo, setpriv, `/run/media`; previews read Breeze colour schemes from `/usr/share/color-schemes`; `smoke_gui.py` checks Wayland; `acceptance.py` reads `/proc/<pid>/io` | Mark tests that exercise real Linux interfaces `skipUnless(sys.platform == "linux")` (parsers of fixture text run everywhere). Previews: fall back to the system palette when the Breeze files are missing. Smoke test: platform-aware checks. Add macOS equivalents for each skipped behaviour | 0, 6 |
| 24 | Docs | README and `docs/guide.md` are Linux-only | A macOS section: install (unsigned app, Open Anyway), permissions (files, local network, Keychain re-prompts after updates), building from source with Homebrew | 6 |
| 25 | Upload progress | `progress.py` (uploads): lftp's read position in the file from `/proc/<pid>/fdinfo`, bytes read from `/proc/<pid>/io` (`rchar`) for folders, minus the socket send queues (`/proc/net/tcp*`) of lftp or its ssh children | No `/proc`: `proc_pidfdinfo` (file offset), `proc_pid_rusage` (bytes read) and `proc_listchildpids` via ctypes on libproc, or the simpler fallback: the size the server reports so far. **Done:** `ftptus/macos/fdinfo.py` (files: offset; folders: `FolderReads`, the folder's files lftp has open) | 3 |
| 26 | Appearance switch | `ui/theme.set_mode`: Breeze Light/Dark palettes plus `QIcon.setThemeName("breeze"/"breeze-dark")` when installed, plus `styleHints().setColorScheme` | `setColorScheme` alone switches the native macOS look; don't force the Breeze palettes there; the bundled icon theme (item 7) needs light and dark variants | 4 |
| 27 | "This computer" pane: places and drives | `localfs.build_places`: Downloads, the home folder, Desktop, Documents, recent folders, drives from mountinfo (`/run/media`, `/media`, `/mnt`, network mounts); `QFileSystemWatcher` on the open folder, polling for network shares | Drives from `/Volumes` (same source as item 13); the `UF_HIDDEN` flag is already honoured for hidden files; check `QFileSystemWatcher` on APFS and on SMB shares; TCC prompts (item 16) appear when the pane first opens Downloads/Desktop/Documents | 2 |
| 28 | Drag and drop | `text/uri-list` from Dolphin onto the server list (uploads); `application/x-ftptus-remote-entries` between the panes | Finder provides `text/uri-list` too; check that a drop from Finder arrives with the real path bytes (`unquote_to_bytes` + `os.fsdecode`) | 4 |
| 29 | SFTP upload/live tests | `tests/unit/test_lftp_upload_live.py` runs `sshd` as the user on 127.0.0.1 with temporary keys; `test_sftp_live.py` runs an asyncssh server in-process | macOS ships `sshd` (`/usr/sbin/sshd`); check it runs unprivileged with a temporary config, or let the test skip itself; the asyncssh server is portable | 6 |

What needs no work: the UI code (Qt), SFTP browsing (asyncssh), FTP/FTPS
browsing (ftplib) and certificate trust (`certs.py`), settings, the job queue
logic, lftp scripts (fed on stdin as on Linux), progress from allocated blocks
(`st_blocks` behaves the same on APFS, which stores segmented downloads
sparsely), rclone import (same `rclone` command), `QDesktopServices`.

## Phases

Each phase ends with its checks passing and a commit. Ask the user before
anything outside the repository (their drives, their server, system settings).

### Phase 0: baseline on the Mac
- Set up as in [How to resume](#how-to-resume-on-the-mac); `lftp --version`
  (note the TLS library), `ssh -V`, Python and PySide6 versions, macOS version
  and chip. Record them in the progress log.
- Run the unit tests (`python -m unittest discover -s tests/unit -t .`) and
  every preview; record what fails and why. Expect `/proc`, mountinfo,
  setpriv and Breeze-file failures and nothing else; anything else is a finding.
- Run the app from source: `python -m ftptus`. Note everything that's broken.
- **Done when:** the progress log lists every failure with its inventory number.

### Phase 1: runs from source, feature by feature
Items 1–9 of the inventory, in that order. For each: macOS module in
`ftptus/macos/`, dispatch in the Linux module, hermetic unit tests, and the
Linux tests still passing on the Mac. Then make the unit suite green on macOS
(item 23).
- **Done when:** the app runs from source on the Mac against the local FTP
  test servers: setup, browse, download, pause, resume, quit while
  downloading, restart and resume; notifications appear; a password is kept
  in Keychain; every icon shows; light and dark screenshots shown to the user.

### Phase 2: drives
Items 12–16. Needs a USB stick or drive formatted exFAT (ask the user; never
format or write to a drive without being told which one).
- **Done when:** downloads to the internal disk and to an exFAT drive finish
  with identical checksums; an NTFS drive is shown as read-only; pulling a
  drive mid-download makes the download wait and resume; a case clash is
  caught before download.

### Phase 3: transfers and security
Items 17–18. Run `tests/unit/test_lftp_ftp_live.py`, `tests/unit/test_ftp_live.py`
and `tests/ftp_e2e.py` (all three FTP kinds, certificate pinning, MD5 checks).
SFTP with a key and with a password against a server the user chooses.
- **Done when:** the FTP end-to-end test passes 35/35 on the Mac, and SFTP
  key and password sign-in both work.

### Phase 4: behaving like a Mac app
Items 10, 11, 19, 20, 21.
- **Done when:** Cmd+Q, Dock › Quit, closing the window and logging out all
  pause downloads safely (and the next start offers to resume them); the menu
  bar has About / Settings / Quit; a server on the local network connects
  after the permission prompt; progress keeps updating with the window hidden.

### Phase 5: the app bundle
- **PyInstaller spec** in `packaging/macos/` (`ftptus.spec`, `build.sh`):
  windowed app named FTPtus; bundle identifier in reverse-DNS form (ask the
  user which domain to use; until then a placeholder that is clearly one);
  exclude unused Qt modules (WebEngine, 3D, Multimedia…) to keep the size down.
- **lftp inside the app:** copy Homebrew's `lftp` and the libraries it links
  (`otool -L`, recursively) into `Contents/Frameworks`, rewrite their paths
  with `install_name_tool` (or `dylibbundler`) to `@executable_path/…`, and
  make `lftp.py` / `__main__` prefer the bundled binary (`sys._MEIPASS` or the
  bundle path) over `PATH`. lftp is GPL-3.0: ship its licence and where to
  get its source.
- **Info.plist:** `CFBundleName` FTPtus, `CFBundleShortVersionString` from
  `ftptus.__version__`, `LSMinimumSystemVersion` (the oldest macOS the bundled
  Qt supports), `NSLocalNetworkUsageDescription`, `NSAppSleepDisabled`,
  `LSApplicationCategoryType` `public.app-category.utilities`,
  `NSHighResolutionCapable`.
- **Icon:** `.icns` built from `data/icons/hicolor/scalable/apps/ftptus.svg`
  (`iconutil`).
- **Signing:** ad-hoc, after every change to the bundle (rewriting library
  paths breaks signatures, and Apple Silicon kills a binary whose signature
  doesn't match): `codesign --force --deep --sign - FTPtus.app`, then
  `codesign --verify --deep --strict FTPtus.app`.
- **Shipping file:** `ditto -c -k --keepParent FTPtus.app FTPtus-<version>-macOS-<arch>.zip`.
  Build for the Mac's own chip; a universal build (Intel + Apple Silicon) only
  if the user asks.
- **Done when:** the zip, copied to a fresh account (or downloaded through a
  browser so it gets the quarantine flag), opens via Open Anyway and passes
  the Phase 1–4 checks with Homebrew's lftp removed from `PATH`.

### Phase 6: tests and docs
- Every preview renders on macOS in light and dark; the smoke test runs on the
  Mac desktop; macOS-specific unit tests cover the `ftptus/macos/` modules.
- `docs/guide.md`: a "macOS" section, and one install line in README.md (item 24). DESIGN.md: note macOS differences
  (menu bar, shortcuts).
- **Done when:** the full test list in [Checks](#checks) passes on the Mac.

### Phase 7: the Linux gate (back on Linux)
On the Linux machine, from the merged code:
```bash
python -m unittest discover -s tests/unit -t .
for f in tests/previews/*.py; do python3 "$f"; done
python3 tests/smoke_gui.py
python3 tests/ftp_e2e.py
cd packaging/arch && ./build.sh
```
Everything passes with **no change to a Linux test's expectations**, the
package builds, namcap shows only the known false positives (python-asyncssh,
lftp, openssh, util-linux, qt6-svg "may not be needed"; keyring and
python-psutil wanted by `ftptus/macos/`, never imported on Linux), and the
installed package behaves
as before. Only then release (version bump, both packages).

## Checks
On the Mac, before calling the port done:
- `python -m unittest discover -s tests/unit -t .` (Linux-only tests skipped, macOS tests run)
- every `tests/previews/*.py`, screenshots in light and dark looked at
- `python3 tests/smoke_gui.py` on the desktop
- `python3 tests/ftp_e2e.py` (35/35)
- the bundled app: install from the zip, Open Anyway, setup, SFTP and FTPS
  downloads with checksums, pause/resume across a restart, quit while
  downloading, drive unplugged mid-download
- `tests/acceptance.py` against the user's real server **only with their
  permission**, using only the item they name

## Risks and unknowns
- **lftp's TLS library on macOS** (item 17) could change the certificate pin
  format. Covered by the live tests.
- **Look and feel** (item 8): the stylesheet was tuned against Breeze; the
  macOS style may need its own tuning. Decide with the user by screenshots.
- **App Nap / sleep** (item 20) can make progress lag or stop downloads on a
  sleeping Mac.
- **Keychain and folder-permission prompts repeat after updates** because each
  ad-hoc build has a new signature. Documented, not fixable without a paid
  certificate (out of scope).
- **exFAT behaviour** (item 12) is unmeasured on macOS.
- **PySide6 wheels** decide the Python version; the code needs 3.12+.

## The draft app built on Linux (or on the Mac)

On a Mac, the same script builds with Apple's own tools (`otool`, `lipo`,
`install_name_tool`), re-signs what it changed, signs the whole bundle ad
hoc and zips it with `ditto`. A first `FTPtus.app` can also be built on
Linux, without a Mac or PyInstaller:
`python3 packaging/macos/build.py` (needs `python-pip` and `llvm`; downloads
go to `packaging/macos/cache/`, the zip to `packaging/macos/dist/`). It puts
together, for Apple Silicon only:

- python-build-standalone's CPython 3.14 (`Contents/MacOS/FTPtus-python` is
  its interpreter, so the Dock shows FTPtus; `Contents/MacOS/FTPtus` is a
  start-up script that sets `PYTHONHOME` and a PATH with Homebrew's folders);
- macOS arm64 wheels unpacked into its site-packages (PySide6 thinned to
  arm64, only QtCore/Gui/Widgets/Network/Svg/DBus kept), plus `keyring` and
  `psutil`;
- Homebrew's lftp 4.9.3 bottle and its libraries in `Contents/Resources/lftp`,
  library paths rewritten with `llvm-install-name-tool` (which writes a fresh
  ad-hoc signature; the build checks every Mach-O file's page hashes);
- `Info.plist` (identifier `io.github.mytus1.ftptus`, chosen with the user), the icon
  drawn from the SVG.

Known limits of the draft: Homebrew's lftp bottles need **macOS 15**; on
macOS 14 the app ignores the bundled lftp and uses `brew install lftp`'s
(`ftptus.macos.bundled_program` reads `Resources/lftp/minos`). The bundle
itself is not signed (only each binary, ad-hoc), so Gatekeeper treats it as
an unsigned app. Upload progress stays at 0 until an upload finishes (no
`/proc`, item 25). Icons follow the colour scheme at start-up only (item 26).
No menu bar yet (item 11).

### Trying the draft on the Mac
1. Copy `FTPtus-<version>-macOS-arm64.zip` to the Mac and double-click it
   (Archive Utility keeps the file modes and links). Move `FTPtus.app` to
   Applications.
2. Open it. macOS refuses the first time; then **System Settings › Privacy &
   Security › Open Anyway**, and Open again.
3. If it doesn't open at all, run it from Terminal to see why:
   `/Applications/FTPtus.app/Contents/MacOS/FTPtus --verbose`. If macOS says
   it is damaged, the download's quarantine flag is the usual cause:
   `xattr -dr com.apple.quarantine /Applications/FTPtus.app` (only for this
   build you made yourself), then open it again.
4. Check, and note the results in the progress log: the window opens with
   icons; setup against a test server; browse; download and upload over SFTP
   and FTPS; a password saved in Keychain (Keychain Access shows "FTPtus");
   a notification when a download finishes; pause, quit while downloading,
   reopen and resume; the Details view's connection count;
   `ps -ax | grep lftp` shows no lftp left after quitting or after
   `kill -9` of the app (the reaper's job).

## Progress log
Newest first. Each entry: date, what was done, what's next, anything learned.

- **2026-12-19, 1.1.1 released (Linux):** downloads never fill a drive
  (start check counts other downloads and a floor; the poll stops one
  before its drive falls under the floor), files stopped before lftp's
  first status save are downloaded again (SEEK_HOLE, which APFS supports
  too: untried on the Mac), per-file speeds. Zip built on Linux again.
- **2026-12-19, 1.1.0 released (Linux):** the two changes below, tag
  `v1.1.0`; the Arch package and `FTPtus-1.1.0-macOS-arm64.zip`, both
  built on Linux from the tagged commit. The zip hasn't been opened on the
  Mac (nor has 1.0.0's): check the folder rows and the smb:// advice there.
- **2026-12-19 (Linux, not port work):** shares opened in Dolphin
  (`ftptus/kiofuse.py`, KDE's kio-fuse over D-Bus) and a row per file
  under a folder download in Transfers. On macOS an `smb://` address only
  says to connect in Finder and use /Volumes (`kiofuse.MAC_ADVICE`), and
  QtDBus is imported only on Linux; the folder rows are the same on both
  (lftp's `find -l` there too: check its output parses on the Mac's
  Homebrew lftp). Learned: `smbd -F` quits when its stdin closes, and
  needs `--no-process-group` when started from a script.
- **2026-12-13, handover (Linux, no code changes):** CLAUDE.md now carries
  what Claude had kept in this machine's memory (removing out-of-scope work
  at once; release docs treating both platforms as released), so another
  machine or account can resume from the repository alone. Still open: the
  Mac's own run of the 1.0.0 zip, the Linux crash, vulnerability reporting
  and the KDE screenshots (see CLAUDE.md).
- **2026-12-06, 1.0.0 released (Linux):** tag `v1.0.0` at 245e6d4 (moved
  from 49b2534 the same hour: the user wanted macOS presented as released,
  not a preview, in the README, guide and metainfo, and both files rebuilt), with
  the Arch package and `FTPtus-1.0.0-macOS-arm64.zip`, both built from that
  commit on Linux (Linux package: 1,362 tests pass, namcap only the known
  warnings; zip: 46 Mach-O files arm64, signatures match, 57 MB). The user
  installed the Linux package and found it good. The guide's macOS section
  now has install steps instead of "not released". Not yet known: whether
  the Linux-built zip, downloaded through a browser, opens with Open Anyway
  or is called damaged (no bundle signature). Next: try it on the Mac; if
  needed, build the zip there and replace the asset.

- **2026-12-06, the Phase 7 gate for 1.0.0 (Linux):** previews (all),
  `tests/smoke_gui.py` and the unit suite passed, except two tests, both
  fixed in the tests only: `tests/ftp_e2e.py` counted the uploads straight
  after the file-manager drop, but since transfers finish without waiting
  for the poll, the server folder's cached listing is already refreshed by
  then, so the drop is queued a moment later, after a fresh listing (the
  app's normal path); the test now waits for it (125/125). And
  `test_macos.DispatchTest` on Python 3.14 loads `ctypes.util` before it
  sets `sys.platform = "darwin"` (3.14's ctypes.util looks up a macOS-only
  symbol at import when it believes it is on a Mac); `build.sh` refused to
  build while it failed. Also: a plain click no longer ticks a row (both
  file lists). Next: the package build, then the release with the user's
  OK (push, tag, GitHub release).

- **2026-12-06, the 30 s stall at the end of fast FTP downloads (Linux,
  not port work): found, not fixed.** Cause: at the very end of a fast
  pget, lftp sends PASV and RETR for one more part and drops it before
  opening the data connection; pyftpdlib then answers nothing on that
  connection (QUIT included) until its passive listener gives up after
  30 s, so lftp waits `net:timeout` (30 s). About one in eight 512 MiB
  16-connection downloads from pyftpdlib on this computer took 30.3 s
  instead of 0.3 s (64 MiB: 2 of 12); a 20 x 3 MiB folder (mirror with
  pget), about half (5 of 10). Tried: `ftp:abor-max-wait 1s` (6 of 24 still
  slow), `ftp:use-abor no` (3 of 24). `ftp:use-quit no` does avoid it for
  single files (0 of 30 FTP, 0 of 32 FTPS of both kinds, every byte the
  same, capped and resumed downloads unchanged), but not in folders (6 of
  10, since the connection is used again for the next file), and lftp 4.9.3
  then crashes with SIGSEGV, printing nothing, when `ftp:ssl-force` refuses
  a server without TLS: `test_a_server_without_tls_is_not_used_in_the_clear`
  failed 5 of 5, "The server doesn't offer FTPS" became "The download
  stopped unexpectedly". So it isn't used; the reasons are in the comment
  above `FTP_CONNECTION_LINES` in `ftptus/lftp.py`. Left for later, if a
  real server shows it: a shorter `net:timeout` or fewer parts per file.
  No server other than pyftpdlib has been seen to do this.

- **2026-12-06, the four code issues (Linux, not port work):** all four
  fixed, each with tests. (1) Verbose logging: lftp's debug output did reach
  the log (stderr), but `debug 3` shows almost nothing; it is `debug 8` now
  (every FTP command and reply; SFTP requests appear only at 9, two lines
  per 32 KiB). From level 5 lftp writes the FTP password in clear (it hides
  it only for `--env-password`), so a verbose job's output goes through
  `logfilter.RedactingPipe`; SFTP's prompt is "Password:XXXX" from lftp
  itself. `test_verbose_log_live` proves no password in the log for FTP,
  both FTPS kinds and SFTP with a password. (2) The 1.8 s: a job waited for
  the next 1 s tick to start, and its end was seen at the tick after lftp
  exited. Now `JobManager._soon` ticks at once when a job is queued, and
  `jobs.watch_exit` (a thread in `os.waitid(..., WNOWAIT)`, which leaves the
  reaping to Popen) ticks when lftp ends; both only while the poll timer runs.
  64 MiB at 2 MiB/s per connection over 16: 2.2 s, as plain lftp. On the Mac,
  check `os.waitid` with WNOWAIT works there (if not, the poll still
  notices, as before). (3) lftp runs with `--norc` (the user agreed): no
  `~/.lftprc`, `~/.lftp/rc` or `$XDG_CONFIG_HOME/lftp/rc`; lftp 4.9.3 always
  reads `/etc/lftp.conf`, so every script also sets `net:limit-rate 0` and
  `net:limit-total-rate 0`. (4) The preview harness always makes its own
  sandbox and `smoke_gui.py` no longer deletes `FTPTUS_HOME`.
  Benchmark re-run on Linux (README and guide updated): capped 32.2 / 8.2 /
  4.1 / 2.1 s for 1 / 4 / 8 / 16 connections; uncapped 512 MiB 0.35 s
  (tmpfs). Found, not fixed: uncapped against pyftpdlib, about one run in
  eight stalls 30 s at the very end (a connection's QUIT meets a late "150"
  after ABOR, and lftp waits for its timeout). It happens on the code
  before these changes too; the benchmark keeps the middle run, so the
  numbers aren't affected.
  Also flaky before these changes: `test_sftp_live` `test_sizes` (deny
  mode) and `test_a_big_folder` time out after 15 s with no events, about
  one run in three on this machine, alone or in the suite.
  The user then chose to number the first release **1.0.0** (Linux and the
  macOS preview), not 1.5.0: set in `ftptus/__init__.py`, PKGBUILD
  (`epoch=1`, so pacman counts `1:1.0.0` above 1.4.3), metainfo (one
  1.0.0 entry) and CHANGELOG (old versions kept under "Earlier development
  versions"). Not tagged or published. Next: the Phase 7 gate on Linux,
  then build and publish 1.0.0.

- **2026-12-06, new repository history; docs rewritten (Mac):** GitHub was
  recreated with one fresh commit, and a clone of it passes every unit test.
  The README, guide, SECURITY.md and CONTRIBUTING.md were rewritten and
  checked claim by claim against the code by independent reviewers. The
  README's speed chart now comes from `tools/readme_benchmark.py` (FTPtus's
  JobManager + lftp vs a local pyftpdlib server, 5 runs each): with each
  connection capped at 2 MiB/s, 64 MiB took 33.9 s over 1 connection and
  3.9 s over 16; uncapped, 512 MiB took 2.11 s and 2.12 s. The README
  screenshots were drawn on the Mac: re-run `tools/readme_screenshots.py`
  on KDE for the Linux look. Found on the way, not fixed (code, not docs):
  (1) with Verbose logging on, an FTP download's log held no lftp protocol
  lines at all, so `debug 3` may not reach the log; (2) FTPtus adds about
  1.8 s to every transfer before and after lftp (plain lftp: 2.1 s for what
  FTPtus does in 3.9 s); (3) lftp still reads `~/.lftprc` (no `--norc`), so
  a speed limit there applies; (4) `tests/smoke_gui.py` deletes
  `FTPTUS_HOME` when that is set. Next: the user decides on these, then the
  Phase 7 gate on Linux and 1.5.0.

- **2026-12-05, the user's first run of the built app (SFTP to an SMB share):**
  - Gatekeeper: "Not Opened" then System Settings › Privacy & Security ›
    Open Anyway works as documented (the zip was marked as downloaded).
  - **Window froze** while downloading into the share. A `sample` showed
    the GUI thread in `lstat` for 5 s, from the poll: macOS's SMB client
    makes a stat of the file lftp is writing wait. Fixed for both
    platforms: downloads to a network filesystem are measured by a
    `BackgroundScan` thread (status files read there too).
  - **Slow** writing lftp's 16 segments into the share; full speed to the
    local disk. On the Mac, smbfs/nfs/afpfs/webdav destinations are now
    staged (`MAC_NETWORK_STAGED`); the user confirmed full speed. Linux
    unchanged (not measured; the user may say whether CIFS is slow there).
  - **Restarted from zero** when that staging change met a download already
    10 GB in on the share, leaving the partial under the real name (the
    move then saved "Name (2)"). Fixed: `_choose_work_dir` keeps a started
    job where its partial data is (never writing into a folder others can
    change).
  - Learned: `open dist/FTPtus.app` ran the user's old unzipped copy
    (translocated); the fresh build is `build/FTPtus.app`. FTPtus is
    single-instance, so an old copy must be quit (or `pkill -f
    FTPtus-python`) before a new one shows.

- **2026-12-04, small Mac follow-ups:** `keys.shown()` names the last
  Linux-worded keys the Mac way ("Settings (⌘,)", ⌘U and ⌘D hints, "Undo
  (⌘Z)"); its output matches Qt's NativeText on macOS, Linux text is
  unchanged. `STAGING_FSTYPES` gains `ufsd_ntfs` and `tuxera_ntfs` (the
  Mac's paid NTFS drivers that write; names from their documentation, not
  seen here). Of the 62 unit tests skipped on the Mac, all but the
  Linux-interface ones are behaviours APFS can't show (names differing in
  capitals, names that aren't UTF-8) or races; Linux runs them.
- **What still needs the user (as of 2026-12-04):** a real exFAT stick
  (speed, stall) and an NTFS drive (fstype name, refusal); SFTP against
  their server (item 18); their LAN server for the local-network prompt
  (item 19); a real logout (item 10); App Nap with the built app in the
  Finder (item 20); the Gatekeeper "Open Anyway" flow for the zip; and the
  Phase 7 Linux gate plus `packaging/arch/build.sh` on the Linux machine
  before 1.5.0.

- **2026-12-04, Phase 2 on disk images (no real drive needed):**
  `hdiutil create -fs ExFAT` / `-fs MS-DOS` images in the scratchpad,
  attached with `-nobrowse`, stand in for USB sticks. A headless script ran
  the real JobManager and lftp against the local FTP server onto each:
  - psutil types: `exfat`, `msdos`; both staged.
  - Timing (400 MB, image on the SSD): 1 segment 2.9 s, 16 segments 3.2 s
    on exFAT; FAT 3.4 s both. No stall on an image. A real stick, slower
    to zero-fill, is still unmeasured; staging stays on.
  - Names differing only in capitals: renamed, right bytes, the note
    lists them (exFAT and FAT).
  - Unplugged before start: waits, then finishes. Pulled out during the
    move (`hdiutil detach -force`): "Waiting for FTPTX to be plugged in",
    then finishes after re-attaching, checksums match.
  - **Fixed (Linux too):** a read-only drive (`attach -readonly`) used to
    download everything into staging and then fail at the move with
    "Couldn't move the files… still connected and has space". Now
    `_start` checks `statvfs` `ST_RDONLY` first and fails with "This
    drive can only be read"; on a Mac with NTFS the advice says why.
  - Learned: a first timing run looked like a stall but the image was
    full (an earlier run's file was left on it). Always check `df`.
  - Still needs the user's hardware: a real exFAT stick (speed and stall),
    a real NTFS drive (fstype name, read-only refusal).

- **2026-12-04, Mac keys (worktree agent, merged):** `ftptus/ui/keys.py`
  picks the few keys that differ; Linux keeps every key and word (tests
  compare them exactly). Show hidden files is ⇧⌘. on the Mac, because ⌘H is
  the system's Hide. A real ⇧⌘. arrives as Key_Period with Ctrl+Shift
  (checked with real NSEvents). Only that one shortcut is set: adding
  "Ctrl+>" matches the same key, and Qt then runs neither. ⌘⌫ (trash,
  server delete, remove from Transfers) and ⌥⌘⌫ (delete for good) are
  handled by the list views, never pane-wide, so in a text field ⌘⌫ still
  deletes text. Tooltips say "Back (⌘[)", "Up one folder (⌘↑)". Guide and
  DESIGN.md updated, plus the guide's text on capitals and the move fix.
  Not yet seen on screen: how the menus look with ⌘⌫ beside Delete.

- **2026-12-04, item 15 case clashes, a Linux move fix, release choices:**
  - **Case clashes (worktree agent, merged):** a folder download first
    tests the destination with a probe file (`jobs.name_folding`: does
    the name in other capitals, or in NFD, find it?). Only where it does,
    lftp lists the folder (`find`, password on stdin), `naming.find_clashes`
    picks "Name (2)" names (full case folding plus NFD, code-point order,
    the first keeps its name), and the script fetches those first
    (`pget`/`mirror … || exit 8`), then mirrors the rest with `-x` (escaped
    POSIX ERE). ext4/btrfs get no listing and byte-for-byte the old script.
    Same listing, same names on every resume. Measured before the fix: 5
    runs, all exit 0, one file left; in 2 it matched neither server file.
    Not run live: SFTP clashes.
  - **Linux data-loss fix (moves to exFAT/FAT/NTFS through staging):**
    `_existing_name` reported the name asked for, so a staged "EP.mkv"
    meeting "ep.mkv" of the same size and time counted as an earlier
    attempt's copy and was deleted; "season 1" merged into "Season 1".
    Now only an exact name can be "ours" or a folder to carry on in;
    others get "Name (2)" and the job's note lists them
    (`jobs.moved_names_note`). The sibling test runs only where the temp
    folder keeps case apart (Linux); here the same path runs against an
    existing file at the destination.
  - **Chosen with the user:** release **1.5.0** (changed by the user on
    2026-12-06: the first release is **1.0.0**, epoch 1 on Arch); bundle identifier
    **`io.github.mytus1.ftptus`** (permanent); README tagline about a
    lean, open-source, friendly client that maxes out your line.
  - The release itself needs the Linux machine: `packaging/arch/build.sh`
    (makepkg, namcap) and the Phase 7 gate run there.

- **2026-12-03, Phase 5 started on the Mac; items 20 and 21 (Mac):**
  - **The bundle builds on the Mac:** `python packaging/macos/build.py`
    uses Apple's tools when run on macOS, re-signs (ad hoc) each file
    `install_name_tool` changed, signs the whole bundle ad hoc and zips it
    with `ditto` (zipfile would drop the start-up script's signature,
    which lives in extended attributes). 36 s with a filled cache; the zip
    is 56 MB (150 MB unpacked); `codesign --verify --deep --strict` passes;
    all 46 Mach-O files are arm64 with matching signatures.
  - **The bundled lftp works on its own:** `lftp --version` runs with
    `env -i PATH=/usr/bin:/bin`, and `tests/ftp_e2e.py` with `lftp.LFTP` set
    to the bundled binary and no lftp on PATH passes 125/125.
  - **The bundled app starts:** `Contents/MacOS/FTPtus --verbose` with a
    scratch `FTPTUS_HOME`, offscreen, ran 10 s and paused and quit on
    SIGTERM. Its single-instance socket failed only because the scratch
    path passed macOS's 104-byte socket path limit; a normal launch uses
    `~/Library/Application Support/FTPtus/ftptus.sock`.
  - **Item 20:** an NSProcessInfo activity while transfers run (agent;
    retained token, own autorelease pool, 0 leaks over 20,000 cycles).
    App Nap never slowed a source run's 1 s timer in 150 s minimised or
    300 s hidden, with or without it: check with the built app from the
    Finder (Activity Monitor's App Nap column).
  - **Item 21:** Open folder and Open log work (see the inventory).
  - **Measured, item 15:** a folder holding `ep.mkv` and `EP.mkv`,
    downloaded to APFS with the app's script (2 files at a time, 4
    segments), ended with exit 0 and ONE file matching neither (data
    corruption). One after the other, lftp's `xfer:make-backup` keeps the
    first as `A.txt~<timestamp>~` instead. Fix in progress (worktree
    agent): save the second as "EP (2).mkv" with a note.
  - Still for the user: opening the zip the way a download arrives
    (quarantine, Open Anyway), the local-network prompt (item 19) against
    a server on their network, and a real logout.

- **2026-12-03, item 15 decided (Mac; Linux unchanged):** the user chose
  to **skip** names a Mac drive can't store, with a message naming them.
  - When a folder download's lftp exits 1 and every `mirror:`/`pget:`/
    `get:` line in this attempt's output is `<target>/<name>: Illegal byte
    sequence`, the job ends **Done** with a note: "1 file wasn't saved,
    because this drive can't store its name: “�.txt”. Rename it on the
    server, then download it again." (up to three names, then "and N
    more"; names shown safely). Anything else in the output, a single
    file, or a log trimmed while it ran still fails as before.
  - The log's start offset is now taken for every job, not only uploads,
    so only this attempt's lines are read.
  - Live test (`test_lftp_ftp_live`): the stand-in server serves
    `\xe9.txt` (from `a.txt`, `_ftp_live_server.py`'s `odd_name`) beside
    a 3 MiB file. On macOS lftp exits 1 and the name is read back; on
    Linux lftp saves it and `make_names_safe` renames it, as before.
  - Still open in item 15: two names that differ only in case.

- **2026-12-03, items 10 and 11 (Mac; two worktree agents, merged):**
  - **Quitting (item 10).** In Qt 6.12, `applicationShouldTerminate:`
    emits `commitDataRequest`, then sends `QEvent::Quit`, which closes
    every window. A close that is refused cancels the quit. So Cmd+Q, the
    app menu's Quit, Dock › Quit and `[NSApp terminate:]` all end in
    `MainWindow.closeEvent`, and "Keep going" cancels them. Tried on the
    real cocoa platform with four running transfers.
  - `commitDataRequest` fires on every quit with `allowsInteraction`
    False, so it can't tell a logout from Cmd+Q. Logout, restart and
    shutdown come as the quit Apple event with a 'why?' attribute
    (`rlgo`, `rest`, `shut`, `quia`), still current inside `closeEvent`.
    `ftptus/macos/session.py` reads it through ctypes (no PyObjC), and
    then the app pauses without asking. Not tried with a real logout: only
    events sent to the app's own process.
  - **Bug fixed (macOS):** SIGTERM while "Quit anyway?" was up from Cmd+Q
    called `app.quit()`, a second terminate inside AppKit's terminate,
    which exits at once: transfers weren't paused, and once it crashed.
    Now `MainWindow.quit_without_asking()` answers the open question and
    lets the close under way finish. Linux still calls `app.quit()`.
  - **Menu bar (item 11).** A parentless `QMenuBar` is the app-wide bar.
    The app menu holds the ☰ menu's own About, Settings… and Quit actions
    with explicit roles: one shortcut each, and Quit stays `close()`.
    Every other action is NoRole, so a server named "Setup box" can't move
    into the app menu. Go has Back (Cmd+[) and Up one folder (Cmd+Up) for
    the pane with the focus or the one used last. With the focus in
    Transfers they are off and lose their keys, because a disabled native
    item still takes its key (Cmd+Up moves a transfer up). Window has
    Minimize (Cmd+M) and Zoom. Qt's "Preferences..." is renamed Settings…
    with a QTranslator, whose `translate()` must return None, not "", for
    "not mine".
  - Learned: synthetic QTest keys don't reach native menu items, but
    NSEvents posted with `[NSApp postEvent:atStart:]` do (no Accessibility
    permission needed). Run from source, the app menu says "Quit
    __main__.py"; inside FTPtus.app it uses CFBundleName.
  - Not checked yet: how the bar looks on screen; a real logout; the
    panes' tooltips still say Alt+Left / Alt+Up on the Mac.
  - Next: items 19-21 (local network permission, App Nap, Open folder)
    to finish Phase 4; then Phase 2 (drives, needs the user's exFAT
    drive), Phase 5.

- **2026-12-03, items 15 and 16 wording, and a locale fix (Mac and Linux):**
  - **lftp always gets a UTF-8 character set** (`lftp.utf8_locale_fix`,
    applied by `launch_env`). Under `LANG=C`, `LC_ALL=C`, a Latin-1 locale
    or (on Linux) no locale at all, lftp turns FTP names like `Café.txt`
    into `Caf'e.txt` and asks for a file that isn't there. SFTP isn't
    affected. macOS with no locale at all (a Finder launch) was already
    fine. Only `LC_CTYPE` is added (or `LC_ALL` changed when it is set and
    not UTF-8), so a UTF-8 Linux desktop is unchanged. A live test
    (`test_lftp_ftp_live`) downloads `Café.txt` and `日本語 ep1.txt` with
    no locale, `LC_ALL=C` and `en_US.UTF-8`; it fails without the fix.
  - **Wording (both platforms):** a name the drive can't store ("Illegal
    byte sequence") now says so and that everything else was downloaded;
    a folder the account can't write to says "Couldn't save to that
    folder". On macOS, EPERM when listing, changing, saving into or
    uploading from a folder points to System Settings › Privacy &
    Security › Files and Folders (item 16). Linux keeps its wording for
    EPERM.
  - Item 15's question (skip or escape such names) is still the user's.

- **2026-12-03, item 15 measured (Mac; scratch servers only):** what lftp
  4.9.3 does today when a folder being downloaded holds a name that isn't
  UTF-8 (`\xff.txt` beside `plain.txt`), with the app's `mirror -c
  --no-symlinks --no-perms`, in the C locale and in `en_US.UTF-8` (same
  result in both):
  - **SFTP** (asyncssh server mapping the name): lftp keeps the raw bytes,
    downloads `plain.txt`, then stops with `<target>/\xff.txt: Illegal
    byte sequence` (APFS refuses the name) and exit 1. Nothing wrong is
    written. On Linux the same download succeeds with the raw name.
  - **FTP** (corrected the same day, see the entry above): the same as
    SFTP in a UTF-8 locale: `plain.txt` arrives, then `Illegal byte
    sequence` and exit 1. The `RETR txt` first seen was only lftp's debug
    display. With `\xff` the stand-in server failed instead: lftp doubles
    0xFF (Telnet IAC escaping, RFC 959) and pyftpdlib doesn't undo it, so
    that is the test server's fault. Under an explicit C locale lftp did
    mangle names (`?.txt`, and `Caf'e.txt` for `Café.txt`): fixed for
    both platforms, see the entry above.
  - The app's wording: the SFTP case read "Something went wrong"; the
    FTP case read "It's no longer on the server", which is wrong (fixed,
    see the entry above).
  - Still to decide with the user: skip such files with a clear message
    naming them, or save them under an escaped name (`%FF.txt`), fetched
    one by one outside `mirror`.

- **2026-12-03, later (Mac, item 8 decided):**
  - **Fusion on macOS, chosen with the user** for long-term upkeep. The
    app's stylesheet draws nearly everything, and Qt's stylesheets are
    built against styles like Fusion. The native macOS style draws some
    parts itself (the black boxes of Phase 0) and changes with each macOS
    and Qt release. The native style gave only the checkbox shape and the
    overlay scrollbars. Fusion already keeps the lists' Linux keyboard
    (arrows move the row, Space ticks). `ftptus/macos/style.py` is now a
    small proxy over Fusion. The views that draw their own rows (the file
    lists, the folder tree and Transfers) set `widgets.OWN_HIGHLIGHT`, and
    for them the proxy leaves out Fusion's row panel and focus frame. The
    row panel tinted the row Qt thinks is under the pointer and put a block
    of accent colour behind the tree's arrows. The focus frame put a tinted
    box over the keyboard's row, which the Transfers contrast check caught
    (the fill painted wasn't the fill checked). `QTreeView::drawRow` asks
    for the focus frame without naming the widget, so the proxy goes by
    the painter's device, the view's viewport. Breeze paints neither in
    these views, so Linux is unchanged.
    Menus, dialogs, notifications and the Keychain stay native.
  - **Layout checks are font-relative.** The previews' pixel figures were
    measured with Noto Sans 10. `_harness.text_scale` compares how wide
    the current font draws the sample names with Noto Sans 10's 2013 px
    (NotoSans-Regular, notofonts 2022, offscreen at 96 dpi; downloaded
    once to measure, not kept). Within 3% it counts as 1.0, so KDE's
    checks are exactly as before. SF at 13 px is 1.048. `main_window`
    checks the room the layout gives in Noto Sans terms: Name loses only
    what the wider Size and Modified columns take, and a name counts as
    whole if it would fit in Noto Sans. The browser preview's
    breadcrumb check lost its macOS branch: only the chip's own cap may
    shorten the name, whatever the font. With Fusion a click on a button
    takes the keyboard's focus as on Linux (the macOS style left it to
    Tab), so `theme_switch` lost its macOS branch too. **Accepted:** with SF, at
    1280–1440 px a few of the longest sample names show with "…" on the
    Mac.

- **2026-12-03 (Mac, Phase 1: the local servers, the smoke test, the look):**
  - **Item 17 fixed:** with lftp's OpenSSL build, an FTPS upload over TLS
    1.3 ended with "file size increased during transfer". OpenSSL has no
    `ssl:priority` word for 1.3, so `lftp.launch_env` gives FTPS uploads on
    macOS `OPENSSL_CONF=ftptus/macos/openssl-tls12.cnf` (`MaxProtocol =
    TLSv1.2`), and `jobs._launch` passes it to Popen. Checked: TLSv1.3
    without it, TLSv1.2 with it. Downloads, FTP, SFTP and every Linux
    launch keep lftp's own environment (`launch_env` says None). The
    certificate pin works unchanged with the OpenSSL build.
  - **`tests/ftp_e2e.py`: 125/125** against the local FTP and FTPS servers
    (it was 109/113 before the fix). It reads command lines through psutil
    on macOS. **`tests/smoke_gui.py`: all checks pass.** On macOS it checks
    for the `cocoa` platform instead of Wayland.
  - **Item 8, the style:** `ftptus/macos/style.py` wraps the native macOS
    style in a proxy, and `make_application` uses it on macOS. The native
    style moves the selection with the arrow keys, and in FTPtus the
    selection is the ticks. The proxy puts the Linux list behaviour back:
    the arrow keys move the keyboard's row and Space ticks it. It also
    leaves out the highlight the style paints behind a tree's arrows for
    views that draw their own (the folder tree sets the `ownHighlight`
    property). Before, a solid accent block showed left of the open
    folder. Breeze never paints it, so Linux is unchanged.
  - **The folder tree:** on macOS, Return in an item view starts editing
    instead of activating, so `FolderTree.keyPressEvent` activates the
    current folder itself there.
  - **"This computer" pane:** on macOS, `QFileSystemWatcher` doesn't report
    the open folder being deleted or moved. The pane also watches its
    parent, and acts on the parent's events only when the open folder has
    gone. FSEvents notices arrive 1 to 2 seconds late.
  - **Previews:** the harness uses `.AppleSystemUIFont` at 13 px (offscreen
    Qt counts 96 dpi, and macOS draws 13 pt as 13 px), the proxy style, the
    bundled icons, and `/Volumes/Media` as the drive. It looks up the fixed
    font once quietly: offscreen Qt asks for "Monospace", which macOS
    lacks. Platform-aware checks: no `\xff` fixture where APFS refuses it,
    late FSEvents re-lists, empty message-box titles, a mouse click that
    doesn't take focus, the Keychain wording, and a breadcrumb chip that
    may be shortened. **All 12 pass except `main_window`:** SF is wider
    than Noto Sans, so at 1440 px the server's Name column is 499 px
    (minimum 500). The two longest sample names are cut there, and at
    1280 px the reviewer's example name is cut as well. To decide with
    the user: give names more room on macOS, or accept the
    wider font and move these checks one width step up.
  - **Screenshots** of the real window (cocoa, 1440×900, made-up data)
    with the native style and with Fusion, light and dark. They differ
    only in the checkbox shape, the scrollbars (native overlay vs Fusion's
    arrows) and Fusion's tinted focus fill in Transfers. The app's
    stylesheet draws everything else. The black boxes in the path bar seen
    in Phase 0 are gone. Still visible: the tree cuts short names
    ("Bra…UB]"), and the path crumbs are smaller than the lists.
  - **Item 25, folders done:** `fdinfo.FolderReads`. The vnode structure
    also gives each open file's open flags (the kernel's FREAD/FWRITE at
    0), size (24+88) and resolved path (24+152); all were checked against
    a file this process held open. A folder's figure counts two things:
    the files below it that lftp has closed, whole, and the ones it has
    open for reading only, up to their offset. On a resumed run each file
    counts from where it was first seen, because lftp seeks past what the
    server has, and the earlier attempts already count that. A small file
    opened and closed between two polls is missed until the end, so the
    figure is low, never high. When lftp has gone, nothing is said.
    `progress.UploadMeter` uses it where `FolderReads` is set (macOS only;
    on Linux it is None and rchar is read as before). The folder live
    tests now run on macOS: progress rises steadily to about the total
    over FTP, both FTPS kinds and SFTP, and the pause test stops on the
    meter again.
  - **Unit tests:** 1176 run, 53 skipped, all pass (about 2 minutes). New:
    `test_macos.MacStyleTest`, `Tls12ForFtpsUploadsTest`,
    `FolderReadsTest`, and a twin in `test_progress` for the folder path
    without rchar. Unit tests run under a QCoreApplication, so a test that
    needs a widget makes do without one, or skips.

  Next: the user picks native or Fusion (native is in place), and how the
  `main_window` widths should go on macOS. Then item 15 (non-UTF-8 names),
  Phase 2 (drives: needs the user's exFAT drive), Phase 4, and the Linux
  check of everything since 1.4.3.

- **2026-12-02 (Mac, Phase 1: the unit suite on macOS):**
  - **Item 14 fixed:** `ftptus/macos/durable.py`. On macOS the final sync
    of a moved file is fsync, then `fcntl(F_FULLFSYNC)`. A filesystem that
    can't do that (ENOTSUP, EINVAL) gets the plain fsync. The periodic sync
    every 64 MiB is a plain fsync (Python has no `os.fdatasync` on macOS),
    and the folder sync after the rename is a full one. `jobs.py` picks
    `sync_data` / `sync_file` / `fsync_dir` at import. On Linux they are
    still `os.fdatasync` / `os.fsync` / `paths.fsync_dir`.
  - **Item 25, files done:** `ftptus/macos/fdinfo.py` reads libproc
    through ctypes. It gives how far lftp has read the file
    (`PROC_PIDFDVNODEPATHINFO`, matched by device and inode) and each TCP
    socket's unsent bytes (`PROC_PIDFDSOCKETINFO`, `soi_snd.sbi_cc`).
    The ssh children come from psutil. The structure offsets were checked
    against the kernel's own numbers on this Mac (a test does it again).
    **Folders still to do:** macOS has no `rchar`, so a folder upload stays
    at what earlier attempts sent until lftp finishes. One idea: sum the
    sizes of files lftp has opened and closed, plus the offsets of the
    files it has open now. But a file opened and closed between two polls
    would be missed.
  - **Item 18:** with nothing listening on the port, macOS's `ssh-keyscan`
    says only `write (host): Broken pipe`. `hostkey.scan` now handles that
    the way Linux's silence is handled: one TCP connection tells "refused"
    apart from "unreachable".
  - **Item 1:** the "isn't installed" text on macOS now says `brew install
    lftp` and `python3 -m pip install PySide6 asyncssh …`. Before, it said
    `brew install python-asyncssh`, which is wrong.
  - **Item 23:** `tests/unit/__init__.py` has `linux_only` and two
    filesystem probes, `takes_undecodable_names` and
    `tells_capitals_apart`. Marked Linux-only: the fake `/proc`, mountinfo,
    secret-tool and notify-send tests, the KWallet wording test, and
    `RealQtTrashTest`. Each has a macOS test in `test_macos`, or a macOS
    twin beside it (the Keychain wording, the Homebrew/pip text).
    `/run/media` wording tests use `/Volumes/Media` on macOS. Tests that
    need non-UTF-8 names or case-sensitive names skip on filesystems that
    refuse them. The SFTP live tests use `/tmp` on macOS:
    `/var/folders/…` is long enough that the messages shorten it. The
    upload live tests read command lines, environments and child processes
    through psutil on macOS. Before, the password check found nothing to
    read there and passed without checking.
  - **Found:** `RealQtTrashTest` puts files in the **user's real
    `~/.Trash`** on macOS: NSFileManager ignores `$HOME`. The Phase 0 run
    and this session left `holiday.mkv` and `Shortcut` in the Trash (the
    user can empty them). Now Linux-only.
  - **Item 15 product question still open:** APFS refuses names that
    aren't UTF-8. The browsers already leave such names out at the top
    level, but inside a downloaded folder lftp would hit EILSEQ. Decide
    with the user: escape them (`%FF`) or use U+FFFD, chosen before lftp
    writes. That needs a live lftp check of what it does today.
  - The "pause then continue" 550 from Phase 0 was not a bug: the
    test's stop trigger waited for upload progress, which was 0. The folder
    case now triggers on the server's byte count on macOS.

  Next: Linux check of these changes (Phase 7 list, at least the unit
  tests); then item 8, the look, decided with the user from light and dark
  screenshots; then the Phase 1 "done when" run against the local FTP
  servers.

- **2026-12-02 (Mac, Phase 0 baseline):** Apple M1, macOS 26.6.2, Xcode
  installed, Homebrew 7.0.13. Homebrew lftp 4.9.3 is linked against
  **OpenSSL 4** (`libssl.4.dylib`, not GnuTLS): item 17 is real. OpenSSH
  10.3p1 (LibreSSL 3.3.6). `.venv` on Homebrew Python 3.14.8 with PySide6
  6.12.1 (abi3 wheels, Python 3.10 to 3.15), asyncssh 2.24.2, psutil 7.2.2,
  keyring 25.7.0 (`keyring.backends.macOS.Keyring`). rclone not installed.
  **Unit tests:** 1142 run, 54 failures and 38 errors, 1 skipped, about 7
  minutes. By inventory item:
  - **14, a real bug:** `os.fdatasync` doesn't exist on macOS.
    `jobs.py:660` (MoveWorker) raises AttributeError, so every move out of
    staging would crash. Use `fcntl(F_FULLFSYNC)` on macOS (2 errors in
    `test_jobs`).
  - **15, new and real:** APFS refuses file names that aren't valid UTF-8
    (`OSError: [Errno 92] Illegal byte sequence`). The fixtures that make
    `\xff` names fail: all 25 `test_sftp_live` errors (in setUp), 2 in
    `test_jobs.UnsafeNamesInsideDownloadsTest`, 2 in `test_localfs`, and
    the `local_pane` preview. In the product, a server name that isn't
    UTF-8 can't be saved as-is on a Mac disk. It needs a safe local name
    (percent-escape or a replacement character), decided before the
    download starts. `RenameTest.test_two_names_for_one_file_are_still_two_names`
    fails on the case-insensitive disk (FileExistsError), as item 15
    expects.
  - **25 (upload progress):** the four `*UploadLiveTest` classes (FTP,
    explicit and implicit FTPS, SFTP) show 0 progress, as expected.
    "pause then continue" also fails, with `550 No such file` from the
    server: the test (or the pause) seems to rely on progress being above
    0 before pausing, so check this before blaming lftp.
    `ManagerUploadLiveTest` has a KeyError and "gave up waiting".
    `test_progress.Upload*` reads `/proc`.
  - **4:** `test_progress.CountFtpConnectionsTest` and `CountSshChildrenTest`
    feed fake `/proc` trees, which the macOS dispatch ignores. Those are
    Linux-only tests (item 23); psutil equivalents are needed.
  - **12/13:** `test_fsinfo` (Fstype, MountTableCache, StagingCandidates,
    ExtraDrives) feed fake mountinfo. On the Mac, the psutil code reads
    the real mount table and real `/Volumes` instead. Mark them
    Linux-only and add fixture-driven macOS tests (the psutil table should
    be injectable).
  - **5 / 6:** `test_sftp.CredentialsTest` and `NotifyTest` fake
    `secret-tool` / `notify-send`, so the macOS dispatch bypasses the
    fakes. Mark them Linux-only (`test_macos` already covers Keychain and
    osascript).
  - **1, 13, 23 (wording that depends on the platform):**
    `test_main` (pacman command), `test_window_helpers.Words`
    ("the Keychain"), `test_messages` and `test_transfers_wording`
    (an unplugged `/run/media` drive is named on Linux only), and
    `test_macos.DispatchTest.test_linux_keeps_its_own` (it assumes it
    runs on Linux).
  - **18:** `test_connect_errors.HostKeyScanTest.test_a_port_nobody_listens_on`
    shows the generic "Couldn't connect" instead of "didn't accept the
    connection". macOS's `ssh-keyscan` words a refused connection
    differently. Find its text.
  - **23 (trash):** `RealQtTrashTest` looks for the XDG trash folder. On
    macOS, `QFile.moveToTrash` uses the Finder trash. The link's target was
    kept.

  **Previews:** 12 scripts. Only `foundation` passes. Most failures come from
  item 8: Noto Sans is missing, so Qt warns (the "no Qt warnings" check
  fails) and the fallback font's metrics make long names and columns miss
  their widths (`main_window` Name column is 499 px, against a minimum of
  500; `browser` breadcrumb; `schedule` 900 px summary). The contrast
  check ("the fill each colour was checked against is the one painted")
  fails in `downloads_panel`. The KDE wording checks fail in
  `main_window`. `local_pane` stops on the UTF-8 problem (item 15).
  Screenshots aren't reviewed yet.
  **From source on the desktop:** `python -m ftptus --verbose` starts with
  no errors. It uses the `cocoa` platform. The app folders (item 2), the
  lock and the socket (item 9) land in `~/Library/Application Support/FTPtus`
  and `~/Library/Caches/FTPtus`. The bundled icons show, and the dark
  scheme follows macOS. `tests/smoke_gui.py` passes 41 of 42 checks; the
  one failure is the Wayland check (item 23). Visual differences, all item
  8: the path bar and the "Search this folder" fields have a black inner
  box (the stylesheet against the macOS style); the path crumbs use a
  smaller font than the lists; a folder's emblem (a cloud folder, for
  example) is drawn left of its icon; the server's folder tree is narrow
  enough to cut short names ("Bra…UB]"). Computer use wasn't available to
  click through the real window, so the screenshots came from Qt's
  `grab()`.
  Next: Phase 1, starting with the item-14 `fdatasync` crash and the
  test split (item 23), so that the suite is green on macOS. Then item 8,
  decided with the user from screenshots.

- **2026-12-02 (Linux, not port work; the Mac draft is parked):** from
  the user's first real use of the Linux build. FTP and FTPS servers may
  have no user name: saved as `anonymous`, signed in as a guest with no
  password prompt or keyring entry (`validation.is_anonymous`,
  `Settings.signs_in_anonymously`; lftp gets `-u "anonymous,anonymous@"`).
  The header is one slim row, the Transfers title is body-size, the gaps
  around the divider are smaller, and every splitter handle is the shared
  `widgets.Splitter` (an always-visible hairline). All of it is
  platform-neutral, so the Mac build picks it up. Not found yet: a crash
  the user saw once after adding a server and connecting; it didn't
  reproduce offscreen, and the real traceback is still needed.

- **2026-11-29 (Linux, first draft of the app):** Phase 1 code written on
  Linux, ahead of Phase 0, at the user's request: `ftptus/macos/` with
  `lifeline` (item 3: the reaper, also run in the Linux tests), `keychain`
  (5), `notify` (6), `procinfo` (4), `mounts` (12/13 first cut: psutil mount
  table, `/Volumes` drives) and `icons` (7: `tools/macos_icons.py` copies 112
  Breeze icons, light and dark, into `ftptus/macos/icons/`). Dispatch at
  import in `credentials`, `notify`, `progress`, `paths` (item 2),
  `fsinfo`, `places`, `localfs`, `lftp` (bundled lftp first,
  `ssl:ca-file /etc/ssl/cert.pem`, reaper hooks) and `__main__` (item 1:
  Homebrew wording; icons at start). "the Keychain" and "Open Terminal" in
  the wording. `tests/unit/test_macos.py` (hermetic; includes a dispatch
  test that imports the modules believing it is on macOS). Linux checks
  unchanged. `packaging/macos/build.py` builds the draft (see "The draft app
  built on Linux"). Not run on a Mac yet. Next: the user tries the draft on
  their Apple Silicon Mac (macOS 14 or newer); then Phase 0's baseline on
  the Mac, item 17 (lftp here is built with **OpenSSL 4**, so the
  certificate-pin format and the GnuTLS `ssl:priority` line for FTPS uploads
  need checking) and the rest of Phase 1.

- **2026-11-29 (Linux, end of session):** released 1.4.3 on GitHub (tag
  `v1.4.3`). Since 1.4.0: queue reordering (Transfers menu, Ctrl+Home/Up/Down/
  End, drag and drop), one click ticks a folder and a double-click opens it,
  uploads into folders that move files away on arrival count as done, a clearer "preparation folder
  is short of space" message, and plainer wording. The port starts
  from this version. Next: Phase 0 on the Mac.

- **2026-11-29 (Linux, not port work):** 1.4.0 adds file management and
  Start later. Linux-bound bits: renaming on this computer uses
  `renameat2(RENAME_NOREPLACE)` through ctypes (macOS: `renamex_np` with
  `RENAME_EXCL`, or the existing check-then-rename fallback); deleting uses
  `QFile.moveToTrash` (works on macOS too — check it lands in the Finder
  trash); the keys are F2 / Delete / Ctrl+Shift+N (macOS conventions are
  Return to rename and Cmd+Backspace to delete).

- **2026-11-28 (Linux, not port work):** the app gained two panes ("This
  computer" beside the server), uploads, a Light/Dark switch and a folder tree
  that starts at "/", plus security and speed fixes. New Linux-specific parts
  are items 25-29 in the inventory. The port starts from this version, not
  1.2.0; re-read the baseline section before Phase 0. Also new and Linux-bound:
  KDE is detected from `XDG_CURRENT_DESKTOP`/`KDE_FULL_SESSION` to decide
  whether to say "KWallet" and "Konsole"; the Download/Upload shortcuts are
  Ctrl+D / Ctrl+U (use `QKeySequence` standard keys or Cmd on macOS); the
  password store is still `secret-tool`, now called from a worker thread
  (item 5); FTPS uploads set `ssl:priority "NORMAL:-VERS-TLS1.3"`, which is
  GnuTLS syntax — a Homebrew lftp built with OpenSSL needs the OpenSSL
  equivalent (item 17).
- **2026-11-27 (Linux, planning only):** plan written; no macOS code yet.
  Next: Phase 0 on the Mac.
