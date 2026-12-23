# Changelog

## 1.2.1 (not released yet)

- **Mac: a download paused in its first second could arrive damaged.** When
  it was resumed, it could end as Downloaded with the right size and parts of
  it empty. A Mac's drive fills the gaps between the parts of a file, so the
  check for missing parts, there since 1.1.1, found none. Such a file now
  starts again from the beginning. If you paused and resumed a single-file
  download on a Mac right after it started, download that file again.
  Folders and Linux aren't affected.
- **Mac: progress and speed are right for smaller downloads.** They could
  show 95% after a second and then hardly move.
- A download over one connection carries on after a pause on Macs and network
  shares, instead of starting again.
- In a very narrow window, a connection problem shows its whole text, with
  the buttons below it.
- Mac: Settings no longer clips a name or underlines letters.

## 1.2.0

- **A denser window.** At 1440×860 each pane shows about twice as many
  files. The app name and pane title rows, the frames and the wide margins
  are gone, rows and buttons are slimmer, and scroll bars take half the room.
  Transfers is only as tall as what's in it.
- **Any window shape, down to 340×300.** Tall and narrow windows put the panes
  one above the other, low and wide ones put everything side by side, and
  small ones show one part at a time with tabs. Transfers hides its least
  needed columns instead of scrolling sideways.
- **Settings is one short form** with every option in view, including
  Advanced. Explanations are in the tooltips. The other dialogs are smaller too.
- Switch servers with the keyboard. The connection type stays beside the
  status, even when a long server name has to be shortened.
- See the destination beside Upload or Download when there's room. Pause,
  Resume and Try again stay visible on unfinished transfers.
- Paste a server URL to fill an empty start folder. **Remember on this
  computer** now starts unchecked. Previously saved passwords still work.
- Switching servers cancels pending sign-in prompts and reconnect timers.
  Downloads from different servers keep separate names in the same folder.
- Large selections and batches of transfers take less work to display.
  An idle transfer queue checks less often. Verbose logs omit individual
  lines over 64 KiB.
- The window opens while unfinished downloads are measured. Resuming
  checks the original preparation folder if the setting has changed.
- Large text gets more space for file names. Screen readers can distinguish
  the two search boxes and receive connection errors without a focus change.
- Desktop notifications are sent one at a time, with a summary for bursts.
  On Mac the app uses the system Keychain directly and tracks active
  transfers without scanning the whole queue for each progress update.

Fixes from a review of the whole project:

- **Uploads:** after an upload failed without reaching the server, **Try
  again** could join the new file onto an older one there, or replace it
  without asking. Now the server has to confirm the name is free first. Two
  uploads with the same name no longer overwrite each other; the second goes
  up as "Name (2)".
- **Downloads finished with wrong data:** a download could end as Downloaded
  with holes in it, or with parts of two versions, if its partial copy was
  deleted or the file changed on the server while it was paused, or if the
  drive can't report holes. Such a file now starts again from zero. A changed
  upload is also sent again from the start.
- **Your own files are left alone:** trying a download again no longer
  overwrites a file you put there in the meantime, and moving one to a drive
  no longer deletes your "Name.part" file.
- **Trusting a server:** a hostile server could add a hidden key to
  `~/.ssh/known_hosts` during the first connection, and keys that weren't
  shown were saved too. Now only the key you're shown is saved, and **Show
  all** is gone. To look for a wildcard key saved by an earlier version, run
  `ssh-keygen -F never-seen.invalid`. Normally it prints nothing.
- A key known only by IP address no longer counts for a server's name. SSH
  agent and X11 forwarding are always off while browsing. A pasted address
  can't put part of a password in the start folder.
- **Adding a server** could crash the app a little later.
- **Enter password** in Details could send one server's password to another.
  For another saved server it now offers **Switch server**. Late news from
  the previous server no longer affects the new one.
- A finished item can be downloaded again.
- Names that differ only in capitals or accents no longer download into one
  file on drives that treat them as the same name. Characters a drive can't
  store become `_`.
- Folders whose names start or end with a space open correctly. Before,
  deleting in one could trash a file from another folder.
- Folders mounted under `/mnt` and `/media` are recognised. A drive or share
  that stops answering no longer freezes the window; its transfers wait.
- More than 100 saved servers are kept. Damaged settings are kept and
  reported, and unreadable ones are never saved over. Two copies of the app
  can't use the same transfers list.
- Switching away from a server that doesn't answer takes a third of a second
  instead of five. A hostile FTP listing can't freeze the window.
- Linux notifications show names with backslashes exactly, and a file name
  can't add a link to one.

**What works differently:** resuming lists the item on the server first. An
empty file or folder can appear at the destination while a download starts.
Uploading to a server folder that can't be listed fails. Uploads interrupted
in an earlier version start again if you chose Replace; others stop with
"already on the server". SFTP browsing needs `ssh-keygen`, which comes with
OpenSSH.

## 1.1.1
- **A download never fills a drive any more.** One filled a system drive
  to the last byte: a download to a share opened in Dolphin is put
  together on this computer first, and nothing stopped it there. Now a
  download must fit beside what the other downloads running on the same
  drive still need, and leave half a gigabyte free (5% of a small drive);
  while it runs it stops before the drive gets any fuller, whatever is
  filling it, keeps what it has, and says so ("Couldn't download · stopped
  before the drive filled up"). Try again carries on once there is room.
- **A download paused in its first second no longer finishes with holes
  in it.** Stopped before lftp first saved where each of its parts had got
  to, a file was later taken as done up to its length, with zeros where
  parts were still to come. Such a file now downloads again from the start.
- The download bar says where a download to a share or a Windows drive is
  put together and how much room is there ("via this computer, 59 GB
  free"), and a paused one says how much it keeps on this computer
  ("Paused · 31 GB kept on this computer") until it carries on or is
  removed.
- **Each file's own speed**: in an open folder download, a file that is
  downloading shows its speed in the Speed column, and sorting by Speed
  puts the fastest files first.

## 1.1.0
- **Shares opened in Dolphin**: paste a share's `smb://` address into the
  path bar of "This computer", or pick the share in **Choose another
  folder…**, and FTPtus opens it through KDE's kio-fuse and downloads into
  it (prepared on this computer, then moved onto the share). Before, such
  a share couldn't be chosen at all. A transfer waiting for one after you
  sign in again opens it by itself.
- A drive that doesn't report its size no longer shows "0 B free" or
  refuses downloads as too big.
- **See what's inside a folder download**: its row in Transfers opens
  (the arrow, or `→`) to a row for every file in the folder, each with its
  own status, progress bar and size, like FileZilla's queue.

## 1.0.0
The first release, for Linux and macOS. Changes
since the last development version (1.4.3):

- **A click no longer ticks**: in both file lists a plain click only moves
  to the row (outlined). Tick with the row's box, Space, Ctrl+click, or
  Shift+click for a range; a double-click still opens a folder.
- **Transfers start and finish without waiting**: a transfer starts the
  moment it is added, and shows as done the moment lftp ends, instead of at
  the next once-a-second check. That took about 1.8 s off every transfer
  (a 64 MiB test download: 2.2 s instead of 3.9 s).
- **Detailed logs show the conversation with the server**: with **Detailed
  logs for troubleshooting** on, a transfer's log now holds every FTP and
  FTPS command and reply (lftp's `debug 8`; `debug 3` showed almost
  nothing). The password is replaced with `XXXX` before anything is written.
- **Your own lftp settings no longer apply**: lftp is started with
  `--norc`, so a speed limit or anything else in `~/.lftprc` can't slow
  FTPtus down, and every transfer turns off lftp's speed limits, so
  `/etc/lftp.conf` can't either.
- The tests always use a temporary folder of their own, even when
  `FTPTUS_HOME` is set (`tests/smoke_gui.py` used to delete that folder).
- **A new README and guide**: the speed chart is now measured with FTPtus's
  own transfer engine (`tools/readme_benchmark.py`), including the case where
  splitting doesn't help, and the guide is reorganised and brought up to date.
- **FTP servers with no sign-in**: leave the user name empty and FTPtus signs
  in as a guest (anonymous), with no password asked for or kept. For devices
  on your own network that don't ask you to sign in.
- More room for the file lists: the header is one slim row, and the
  Transfers title and the gaps around it are smaller.
- The dividers between the panes and above Transfers always show a thin
  line, so you can see where to drag.
- **Names with accents over FTP**: lftp now always gets a UTF-8 character
  set. Started without a UTF-8 locale (`LANG=C`, say), FTP and FTPS
  transfers turned names like "Café.txt" into "Caf'e.txt" and then couldn't
  find the file. A UTF-8 desktop is unchanged.
- A folder download that meets a name the drive can't store still
  downloads everything else, ends as Downloaded, and Details names the files left
  out so you can rename them on the server.
- **Names that differ only in capitals**: on a drive that treats "notes.txt"
  and "Notes.txt" as the same name (a Mac's, a case-insensitive network share),
  a folder holding both used to end up as one damaged file. FTPtus now
  notices, saves the second as "notes (2).txt", and Details says so. Ordinary
  Linux drives, which keep both names apart, download exactly as before.
- **Moving a download onto an exFAT, FAT or NTFS drive** no longer takes a
  file whose name differs only in capitals ("notes.txt" beside "Notes.txt") for
  one already moved, which could delete it when both had the same size and
  date; and a folder is no longer merged into one whose name differs only in
  capitals. Such items get a "Name (2)" name, and Details lists them.
- **Downloads to a network share no longer freeze the window**: the progress
  of a download into a share is measured in the background (a slow share
  made the whole window stop responding).
- A download that has already started carries on where its partial data
  is, even if a newer version or a changed preparation folder would put it
  elsewhere: it no longer starts again from nothing, leaving the half-written
  file behind under the real name.
- A download to a drive that can only be read (mounted read-only) now
  stops at once with "This drive can only be read", instead of downloading
  everything first and then failing to move it.
- A folder your account on this computer can't write to now says
  "Couldn't save to that folder" and suggests choosing another one.
- Logging out (or `kill`) while "Quit anyway?" is on screen now answers it
  with Quit, so running transfers are paused before the app closes.

**macOS**: the first Mac version, for Apple Silicon (macOS 14 or newer).
It isn't signed by Apple; the guide's macOS section says how to open it.
- Passwords in the macOS Keychain, and macOS notifications.
- Drives: exFAT and FAT drives work as on Linux (prepared on the Mac's own
  disk, then moved; waiting while unplugged). A drive formatted for Windows
  (NTFS), which a Mac can only read, is refused with a note saying why.
- Downloads to a network share (SMB and others) are prepared on the Mac's
  own disk and then copied across: writing them straight to the share was
  very slow.
- The Mac menu bar: About FTPtus, Settings… (⌘,) and Quit (⌘Q) in the
  FTPtus menu; Go › Back (⌘[) and Up one folder (⌘↑); Window › Minimize and
  Zoom.
- Mac keys: ⇧⌘. shows hidden files (⌘H hides the app), ⌘⌫ moves to the
  trash or deletes, ⌥⌘⌫ deletes for good, and tooltips name the Mac's keys.
- ⌘Q, Dock › Quit and closing the window ask "Quit anyway?" while transfers
  run; logging out, restarting or shutting down pauses them without asking.
- When macOS refuses FTPtus a folder, the message points to System Settings
  › Privacy & Security › Files and Folders.
- Upload progress, durable moves to drives, and FTPS uploads (TLS 1.2) work
  as on Linux. The app carries its own copy of lftp.
- Transfers keep full speed with the window hidden (no App Nap while they
  run); the Mac can still sleep when idle.

## Earlier development versions
Before the first release, FTPtus went through these versions (1.0.0 to
1.4.3). The first release was numbered 1.0.0 again; on Arch it is
`1:1.0.0` (an epoch), so it still counts as newer than these.

### 1.4.3 (development)
- One click on a folder ticks it, just like a file; a double-click opens it
  (and doesn't leave it ticked).

### 1.4.2 (development)
- **Choose what goes next**: Move to top / up / down / to bottom in the
  Transfers menu (Ctrl+Home, Ctrl+Up, Ctrl+Down, Ctrl+End), or drag rows
  into a new order. Waiting transfers start in that order.
- **Folders open on a double-click** (or Enter) in both file lists; one click
  only highlights them, so a stray click never changes the folder.
- An upload the server takes away as soon as it arrives (a folder another
  program watches, say) now counts as done instead of failing with "The server
  folder isn't there any more" and being sent twice.

### 1.4.1 (development)
- When a download to an NTFS, exFAT or FAT drive can't be prepared because
  the preparation folder is short of space, the message now says so, names
  the drive that folder is on, and points to Settings › Advanced (it used to
  blame "This computer").
- Wording cleaned up throughout; the code that moved files from the app's
  pre-1.1.0 name is gone.

### 1.4.0 (development)
- **File management in both panes**: New folder (Ctrl+Shift+N), Rename (F2)
  and Delete (Delete), from the keyboard or the right-click menu. On this
  computer, deleting moves items to the trash; on the server it always asks
  first, lists what will go, and never follows a link out of a folder.
  Nothing is ever overwritten, and items in an unfinished transfer are left
  alone.
- **Start later…**: pick a time for waiting transfers to begin (also before
  adding anything); a desktop notification says when they start.
- Dialog subtitles no longer flash up as a separate window.

### 1.3.1 (development)
- **Saved servers.** Every server you set up is kept: switch from the server
  name under the title or ☰ › Servers, add more, and rename, change or
  forget them in Edit servers. The server you used before is saved for you.
  Passwords stay in the keyring, one per account; forgetting a server forgets
  its password unless another saved server uses the same account.

### 1.3.0 (development)

**Two panes and uploads**
- "This computer" now sits beside the server. Downloads go
  into the folder open on the left; tick files or folders there and press
  **Upload** (Ctrl+U), or drag them onto the server (from the left pane or
  from your file manager). Drag server items onto "This computer" to
  download them.
- When an upload's name is already on the server, the app asks: Replace,
  Keep both or Skip, with "Do the same for the other N". Nothing on the
  server is replaced without that question.
- The list below is now **Transfers**: downloads and uploads, each row's
  main action as a button at its end, Pause all, and Undo after removing.

**Browsing**
- The folder tree always starts at "/", opened down to the start folder,
  and is never re-rooted. Long names are shortened in the middle instead of
  scrolling sideways.
- Hidden files are hidden until you press Ctrl+H.
- Reconnecting keeps the folder you were in.
- Big SFTP folders list 2–7× faster, folder sizes are measured in about a
  second instead of many, and a big listing no longer holds up others.

**Appearance**
- Follow the desktop, Light or Dark, in Settings and the ☰ menu.
- Keyboard focus is always visible; colours meet contrast guidelines in
  both themes.

**Security and reliability**
- A crafted server address could make lftp run a command; addresses are now
  checked strictly.
- Transfers belong to the server they were queued for: after switching
  servers they wait, and are never sent to another server or with another
  server's password.
- Unsafe names inside a downloaded folder are renamed; downloads into
  folders other users can write to go through the private preparation
  folder; "never overwrite" is checked again when a download starts and when
  it's moved.
- lftp no longer trusts the address in an FTP server's passive reply.
- FTPS uploads use TLS 1.2, which avoids lftp losing the end of small files.
- SFTP transfers recover from a stalled connection in about a minute.
- Damaged settings or transfer lists no longer stop the app from starting.
- Switching servers clears the previous server's files from the browser.

### 1.2.1 (development)
- Fixed the start folder staying on "Opening folder…" after connecting.

### 1.2.0 (development)
- FTP and FTPS (explicit and implicit TLS), with certificate trust on first
  use.
- Real paths in the browser instead of invented folder labels.

### 1.1.0 (development)
- Renamed to FTPtus. Compact, sortable downloads list; slimmer download bar;
  resizable columns; going above the start folder.

### 1.0.0 (development)
- First version: SFTP browsing and segmented downloads with lftp.
