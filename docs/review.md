# FTPtus desktop review

## Resume here

**Work on `main`.** It is the only branch. **1.2.0** was released on
2026-12-23 from the `v1.2.0` tag. It has both desktop review passes
(`fa141b2`), the fixes from the [whole-project review](#whole-project-review)
(`1aa570c`) and the [compact interface](#compact-interface).

On another machine, start with a fresh checkout.

```bash
git clone https://github.com/mytus1/ftptus.git
cd ftptus
git status -sb
git log -3 --oneline --decorate
```

In an existing checkout, inspect `git status -sb` first. With a clean
tree and no divergent commits, run `git switch main` and
`git pull --ff-only`. Preserve any local work before switching. Use a fresh checkout for clones that predate the
repository history restart on 2026-12-05.

Read [AGENTS.md](../AGENTS.md) and follow the
[maintainer setup](../CONTRIBUTING.md#maintainer-setup). Generated
installers, dependency caches, test output and local privacy settings
stay on the build machine. Rebuild from source in a clean checkout.

### Next work

1. **Release 1.2.1.** 1.2.0 can damage a download on a Mac. The
   [fixes](#mac-test-of-120) are on `main` and have not been run on a Mac.
   Build the Mac app, run the check described there on a Mac, then release.
2. **Collect what people think of the compact window** in everyday use with
   a real server.
3. **Watch for the Linux crash** reported once after adding a server and
   connecting. A matching fault was found and fixed: Python could destroy the
   setup window on the connection's thread. There was no traceback, so it
   can't be confirmed as the same crash. Request a redacted one if it recurs.
4. **Repository settings** — GitHub private vulnerability reporting was
   disabled at handoff. If the maintainer enables it, update
   [SECURITY.md](../SECURITY.md).

[Light theme](images/screenshot-light.png) · [Dark theme](images/screenshot-dark.png) · [Large text](images/large-type.png)

## Compact interface

An audit on 2026-12-23 rendered the window in nine shapes and measured where
the room went. The old window put 168 px above the first file, used 21 px
scroll bars and refused to go below 900×640. [DESIGN.md](../DESIGN.md#density)
has the rules that replaced it.

| Rows in view | Before: files per pane | After | Before: transfers | After |
| --- | --- | --- | --- | --- |
| 900×640 | 7 | 14 | 4 | 5 |
| 1280×720 | 9 | 18 | 5 | 6 |
| 1440×860 | 12 | 24 | 7 | 6, with 5 in the list |
| 960×1040 | 16 | 32 | 9 | 6, with 5 in the list |

Settings went from 620×752 with Advanced open to 520×435 with everything
in view.

Checked on Linux with the 1.2.0 source: 1,622 unit tests, 17 skipped; all
previews, with accessibility at 100%, 150% and 200%; the desktop smoke test;
142 of 142 FTP and FTPS checks; 12 of 12 Samba checks; and 2,000 loopback
transfers. The [Mac test](#mac-test-of-120) covered the layout there.
`tests/previews/main_window.py` takes `--part sizes`, `--part shapes` or
`--part work`, so its parts can run at the same time.

## Mac test of 1.2.0

The released app was tested on 2026-12-23 on an Apple M1 with macOS 26.6.2.
The package check, desktop smoke test, 2,000 loopback transfers, menus,
shortcuts and 11 window sizes passed. It found:

| Finding | Change |
| --- | --- |
| A single file paused in its first second and resumed ended as Downloaded with zeros in it: 3 of 3 with the released app. APFS allocates gaps under 16 MiB when a file is flushed, so neither the block count nor `SEEK_HOLE` shows the missing parts. | On a Mac (`progress.FILLS_GAPS`) a partial file without lftp's status is carried on only if it came over one connection (`Job.one_part`) or carries the server's time from before the download was added (`_finished_time`). |
| Progress and speed were wrong below about 256 MiB, for the same reason. | On a Mac they come from lftp's status file, which it saves about once a second. |
| A connection problem was cut off at 340×300. | Its buttons go under the text when narrow. |
| Settings clipped a letter and underlined access keys. | A little more room, and no underlines on a Mac. |
| 103 of the 106 unit failures were the tests' own: `/home` belongs to the automounter on a Mac. | The tests leave automounts out of the table. |

The damage was reproduced on Linux with real lftp by filling the gaps after
the pause: 15 of 15 files damaged without the fix, 15 of 15 intact with it
(`tests/unit/test_gap_filling.py`). For a folder, lftp saves its status before
the first byte, so folders were not affected.

**Still to check on a Mac:** pause a single file of 48 to 200 MiB 0.1 to 0.5
seconds after it starts, resume it and compare the bytes; watch its progress;
run the unit tests and previews. Not covered by the test: first launch from
Finder, Keychain, notifications, VoiceOver, Finder drops, shares, external
drives, sleep and logout. ⌘⌫ in a search box needs a real key press. Six Qt
frameworks fail `codesign --verify`, although the app runs.

## Build history

The [stable 1.1.1 release](https://github.com/mytus1/ftptus/releases/tag/v1.1.1)
was built from `16651cd`. The local Linux and macOS review builds contain
the [desktop changes in `fa141b2`](https://github.com/mytus1/ftptus/commit/fa141b29e38102d84b823ff3892fdbd912d79d88)
but reused the stable version number. The version display alone cannot
distinguish the review builds from the stable release. On Arch, pacman
treats the review package as a reinstall of `1:1.1.1-1`. In the review
build, the header shows the connection type beside the connection status.

The original review machine keeps those two installers under
`dist/review/`. Treat them as historical test builds. The package check
compares every app file with the current commit and rejects extra files, so
check these from a checkout of `fa141b2`: run
`python3 tests/check_package.py` with one trusted archive path at a time. If the folder is absent, follow the
[build instructions](../CONTRIBUTING.md#building-and-checking-packages)
in a fresh checkout. The source and tests are all tracked in Git.

The source called itself `1.2.0-rc.1` from `329c583` until the release. No
candidate was published. The existing
installers retain their original labels. On the original review machine,
`packaging/arch/ftptus-1:1.1.1-1-any.pkg.tar.zst` was accidentally rebuilt
from `972f486` on 2026-12-22. It was renamed to
`ftptus-1:1.1.1-1-any.REVIEW-972f486-not-stable.pkg.tar.zst`. Use the
GitHub release asset as the stable 1.1.1 package. `build.sh` now rejects
unknown options.

## Findings and decisions

| Priority | What needed attention | Change and trade-off |
| --- | --- | --- |
| High | Switching servers while signing in could leave an earlier identity check or a retry outstanding. | Tie identity checks to their connection attempt. Cancel delayed reconnects on switch and shutdown. Discard old password lookups and the previous choice to save a password. |
| High | Two servers can supply the same name to the same folder. | Reserve local download names across the queue. Resume a matching job only for the same account and server. This can keep a name reserved while a transfer is paused. |
| High | A long account name competed with the FTP warning. Saving passwords was preselected when available. | Keep the protocol next to connection status. Saving a new password requires a tick. Existing saved passwords remain available. Pasted addresses ignore embedded passwords and can fill a blank start folder. |
| High | At 900 pixels the search prompt and upload hint were clipped. The server menu relied on a mouse click. | Adapt the search prompt to the available width, shorten hints and give the server switcher keyboard focus and an accessible name. Keep the arrow visible when the account is shortened. |
| Medium | Setup reversed the panes. With both sides ticked, the accent could stay on the wrong action. | Match the illustration to the window. Highlight the side whose selection grew most recently. Show the destination beside the action when space permits. Selection totals and space warnings take priority. |
| Medium | People had to discover the row controls by hovering or selecting. | Keep Pause, Resume and Try again visible. Finished rows show their shortcuts on hover or selection to reduce visual clutter. Text accompanies progress and connection colours. |
| Medium | Queue insertion repeatedly numbered the entire queue. Large selections repeatedly derived folders from paths. | Assign the next position on append, combine bursts of position changes and reuse the folder grouping. Index existing jobs once when preparing a batch. |
| Medium | Idle polling, frequent animation updates and an unfinished verbose log line could consume resources without useful screen updates. | Check an idle queue every 30 seconds. Add and resume trigger immediate checks. Keep one-second polling for waiting, scheduled or active work. Stop hidden status animation and animate at roughly 30 fps. Omit log lines over 64 KiB as a whole. |
| Medium | A damaged saved file or failed log write could interrupt startup or transfer preparation. | Recover usable entries, fall back to defaults for invalid numbers, preserve unreadable JSON for inspection and explain log write failures. |

## Whole-project review

A second review on 2026-12-22 tried to break the app at `329c583`. It
confirmed 45 separate problems, all but one by reproducing them. Each one
was fixed, apart from the limits below. Regression tests are in
`tests/unit/test_review_*.py`. The most serious were:

| Area | Problem | Fix |
| --- | --- | --- |
| Uploads | A failed first attempt marked the server's file as the app's own, so a retry could splice or overwrite it. | The server must list the folder and show the name is free. The mark also records the state of the source. |
| Downloads | Old progress files, changed sources and drives without hole reporting led to damaged files shown as Downloaded. | Progress files must fit their data. The item is compared with its first listing before it carries on. |
| Local files | A retry could overwrite a person's own file. | The app creates its target exclusively and remembers it, or takes a free name. |
| Host keys | Text from the server could add an unseen key to `known_hosts`, and unproven keys were saved. | Only one exact, whole key is saved: the one shown. |
| Passwords | Details could send one server's password to another. | Signing in is only offered for the server in use. |
| Stability | The setup window could be destroyed on the network thread. A dead share froze the window. | Python keeps dialogs until Qt deletes them. Risky drives are asked on a separate thread with a short limit. |

The [changelog](../CHANGELOG.md) lists the rest.

Results on Linux with all fixes together: 1,622 unit tests, 17 skipped, none
failing; all previews, with accessibility at 100%, 150% and 200%; the desktop
smoke test; 142 of 142 FTP and FTPS checks; 12 of 12 Samba checks; and 2,000
soak transfers with steady threads and descriptors.

A trial Arch package built from a clean clone of `1aa570c` with `build.sh`.
The package check passed: every app file matched, and the unpacked app
opened on the desktop. It wasn't installed. Its unit run passed: 1,592 tests, 26 skipped. That run uses one process, so
some widget classes skip themselves and run in a process of their own.
Build with the default temporary folder. Under a long `TMPDIR`, two live SFTP
tests fail because the messages they compare shorten long paths.

**Known limits:**

- Files inside a partly downloaded folder aren't tracked one by one. If
  someone edits one while the download is paused, resuming can replace it.
- FTP can't create a file only if it is new, so a small gap remains between
  the name check and the upload.
- A share that stops responding just as a download starts can still block the
  window.
- A drive mounted by hand two levels down (`/mnt/nas/media`), not in
  `/etc/fstab`, isn't noticed as missing if its parent folder has other files.
- After a crash before the first progress file, a direct download starts again
  as "Name (2)" and leaves the old partial file.

**Not verified:** the Mac changes on a Mac, real NFS and exFAT drives, SSH
jump hosts, and a full Mac package build. The hashes in `pins.json`
come from the existing download cache and were not checked against a second
source.

## Measurements

Three alternating runs per revision on the same Linux desktop, using
synthetic data and offscreen Qt. The baseline was commit `16651cd`.
Times below are medians. Other tests were running, so the elapsed times
will vary with system load.

| Operation | Before | After |
| --- | ---: | ---: |
| Append 2,000 waiting transfers to an empty panel | 2.75 s | 0.24 s |
| Full position recalculations during that batch | 2,000 | 0 |
| Tick 98,000 files in a 100,000-entry local listing | 528 ms | 382 ms |

The panel measurement starts with prebuilt jobs and a stopped scheduler.
It includes appending each job, emitting its addition, settling positions
and processing Qt events. The local timing comes from `run_timing()` in
`tests/previews/local_pane.py`. These measure interface work. They cannot
predict network throughput, peak memory or battery life.

## Opening a saved queue

A scan of a partially downloaded directory used to run on the interface
thread for every unfinished download. The window now shows the saved
rows and starts up to two background workers. A resumed download waits
for its own measurement before calculating required space. Other ready
jobs can start. Reloading or closing cancels the old batch, and a removed
job ignores a late result. A resume keeps the old preparation path until
the app checks whether it contains partial data.

In a synthetic experiment, 24 unfinished folders held 100 files each. A
40 ms delay per folder simulated slow storage. Across three paired runs,
median time to return from queue loading was 971 ms synchronously and
0.88 ms with background measurement. All 24 counts were correct after
about 494 ms. This measures queue loading on a local disk with injected
latency. The window still reads the queue file and performs routine cleanup
synchronously. A share stuck on an operating system call can occupy a worker
until it responds.

## Larger text and assistive technology

At 900 pixels wide with 16-point text, the title and free-space label
collided, and the transfer action covered part of the speed figure. The
revised layout keeps the title legible, lets the place name shorten and
reserves space at the right edge of the scrolling transfers table. In
automatic mode the Size column can step aside when only a few letters
would fit. The size remains available in tooltips and the file's accessible
description. Widening the pane restores the column.

The two search controls have distinct accessible names. Connection errors
and temporary messages expose their full text to Qt accessibility and
send alerts without moving focus. The preview checks these names, keyboard
navigation, destination descriptions and resizing at 100%, 150% and 200%
scaling. Hearing actual speech still requires a screen reader.

## Resource use

The loopback test transferred 2,000 files of 512 KiB in 250 batches.
Each batch uploaded four files and downloaded four, compared all the bytes
and cleared the finished jobs. Detailed logging alternated between on and
off. The test checked for retained process, pipe and log entries after each
batch. The controller used seven file descriptors and one Python thread
at every sample between batches. Sampled resident memory ranged from
64.4 to 66.0 MiB. These figures exclude the server, lftp child processes
and any peaks between batches. They cover repeated transfers over a short
interval. They cannot establish long-term memory use over days.

Separately, an offscreen test opened and closed 30 windows with generated
listings and a stopped scheduler. It rebuilt the server menu 20 times per
cycle. After cycles 1, 5, 10, 20 and 30, Qt retained zero windows or widgets.
Python reported one thread and 16 open descriptors each time. The SFTP
test server now closes its event loop. The shared progress bar uses a
value animation, removing a Qt property that Python previously reported as
uncollectable on exit.

## Platform behavior

- Both systems send desktop notifications through a single worker. A
  backlog of more than eight pending messages becomes one reminder to
  review Transfers. The list preserves the individual results.
- On macOS, saved passwords go through the system Keychain backend. The
  app releases the global menu bar with its window and updates App Nap
  activity from changed transfers. It also normalizes filesystem names
  and checks volume paths. Linux tests use stand-ins for native APIs.
- The Linux wheel excludes the Apple-specific adapters. The Mac build
  checks for the Cocoa plugin, Keychain support, executable files and
  application code. It builds from the commit, with every download pinned in
  `packaging/macos/pins.json`. Bytecode compilation uses four workers and
  stops on errors or on another Python version. The archive check compares
  all app files with the commit and rejects extra files.

## Verification and limits

These results cover the desktop changes in `fa141b2` on Linux.

| Check | Result |
| --- | --- |
| Arch package unit run | 1,432 tests, 23 skipped, zero failures |
| UI previews | 12 suites with checks, plus `foundation.py`, which only renders two images to look at |
| FTP and both FTPS modes on loopback | 142 of 142 checks passed |
| Local Samba share | 12 of 12 checks passed |
| Unpacked Arch package on Wayland | 42 of 42 checks passed |
| Apple Silicon archive built on Linux | 46 arm64 binaries passed individual signature and linkage checks. Archive integrity and source checks passed. |

The first pass incorrectly reported the onboarding suite as passing.
Its test still expected the old welcome copy, and its error handler hid
the assertion. The test now checks the pane directions, the explanation
of ticking items and both arrowheads, and prints unexpected exceptions.

The Linux package checker reports five dependency warnings for runtime
tools and libraries used by the app. No dependency errors remain. The
repository privacy check had no custom word list and checked only email
addresses. The review included defensive data and credential handling.
It was not a formal security assessment. No production server or personal
account was used.

## What remains platform-dependent

- **Apple Silicon** — Run the [native checklist](macos-port.md#native-checks)
  against the 1.2.0 app. Its archive was built on Linux
  with individual binary signatures. Whole-bundle signing and native
  behavior remain unverified for this revision.
- **Linux** — Listen to connection alerts and navigate both file lists
  with Orca. Test loss and recovery of a removable drive during a transfer
  with disposable data and permission to use the device.

See [the test instructions](../CONTRIBUTING.md#running-the-checks) for the
package smoke test, large-text preview and repeatable local transfer test.
