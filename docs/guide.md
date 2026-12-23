# The FTPtus guide

This guide describes the coming 1.2.0. For the current release,
see the [1.1.1 guide](https://github.com/mytus1/ftptus/blob/v1.1.1/docs/guide.md).
The [README](../README.md) gives a short overview.

FTPtus is a file transfer program for Linux and Apple Silicon Macs that
works with **SFTP, FTPS and FTP** servers. The window shows your computer on
the left and the server on the right, with the list of transfers below. Tick
files and folders on one side and press **Download** or **Upload**. Each
transfer is run by **lftp**, a long-standing transfer program. It fetches
each download in several parts at once (16 by default), so a download from
a distant server isn't held to the speed of one connection.

**Contents:** [Install](#install) ·
[First run](#first-run) ·
[Everyday use](#everyday-use) ·
[Transfers](#transfers) ·
[External drives and network shares](#external-drives-and-network-shares) ·
[Settings](#settings) ·
[Keyboard shortcuts](#keyboard-shortcuts) ·
[Speed: what to expect](#speed-what-to-expect) ·
[How a transfer is run](#how-a-transfer-is-run) ·
[Security](#security) ·
[Where things live](#where-things-live) ·
[Command line](#command-line) ·
[Tests](#tests) ·
[macOS](#macos) ·
[Not in this version](#not-in-this-version) ·
[Licence](#licence)

## Install

**Arch Linux or CachyOS:** download the package from the
[Releases page](https://github.com/mytus1/ftptus/releases/latest)
(`ftptus-1.1.1.1-1-any.pkg.tar.zst` for 1.1.1; GitHub writes the `1:` of
`ftptus-1:1.1.1-1` as `1.`) and install it:

```bash
sudo pacman -U ~/Downloads/ftptus-1.1.1.1-1-any.pkg.tar.zst
```

**macOS:** see [macOS](#macos).

**Building it yourself.** On Arch or CachyOS, build the package from a copy
of this repository and install it. This builds the latest code, currently
the 1.2.0 release candidate. For the released version, run
`git checkout v1.1.1` in the copy before building.

```bash
sudo pacman -S --needed base-devel git pacman-contrib python-build python-installer python-setuptools python-wheel python-pyftpdlib python-pyopenssl namcap
```

```bash
git clone https://github.com/mytus1/ftptus
cd ftptus/packaging/arch && ./build.sh --install
```

`build.sh` packages the git commit you're on, and warns you that
uncommitted changes are left out. It runs the unit tests, checks the
package with namcap if that is installed, and installs it with `pacman -U`.
Without `--install` it only leaves
`ftptus-1:<version>-1-any.pkg.tar.zst` in `packaging/arch/`, which installs on
any up-to-date Arch or CachyOS machine. It uses `git` to pack the commit and
`updpkgsums` (from `pacman-contrib`) to fill in the checksum.

The package puts **FTPtus** in the app launcher and `ftptus` on the `PATH`.
Everything it needs comes from the official repositories: `pyside6`,
`shiboken6`, `python-asyncssh`, `python-cryptography`, `lftp`, `openssh`,
`util-linux`, `qt6-svg`, `hicolor-icon-theme`. Optional extras:

| Package | What it adds |
| --- | --- |
| `libsecret` | **Remember on this computer**: keeps the password in KWallet or another Secret Service keyring |
| `libnotify` | Desktop notifications when a transfer finishes or fails |
| `kio-fuse` | Open an `smb://` share from Dolphin in This computer |
| `rclone` | Setup fills in the details of an SFTP or FTP remote you already have in rclone |

**Updating.** Install the new release's package the same way. If you built
it yourself, run `git pull` in the repository, then `./build.sh --install`
again.

**After a Python update** that changes the minor version (3.14 to 3.15, say),
build and install the package again. Its files are installed for one Python
version, and the new Python won't find them until you do.

After installing a new build, quit the running app fully (`Ctrl+Q`) before
trying it: only one copy runs at a time, so starting it again only brings
the old window forward.

### Running from the source tree

For development, without building a package:

```bash
./bin/ftptus
```

`./install.sh` adds a launcher entry and a `~/.local/bin` link pointing at the
checkout; `./uninstall.sh` removes them again. Run `./uninstall.sh` before
installing the package, or the launcher keeps starting the checkout.

## First run

1. **A short setup opens.** Press **Get started**, then pick the
   **Connection type**:

   | Choice | Port | Notes |
   | --- | --- | --- |
   | SFTP | 22 | Over SSH. Recommended. |
   | FTPS | 21 | FTP with encryption ("explicit" TLS, `AUTH TLS`). |
   | FTPS with implicit encryption | 990 | For older servers. |
   | FTP | 21 | Not encrypted: setup shows a warning saying so. |

   Changing the type changes the port too, unless you typed another port
   yourself. Then fill in the **Server address**, **User name** and
   **Port**.

   Pasting an address fills in what it can.
   `sftp://user@sftp.example.com:2222` picks SFTP, `ftpes://…` picks FTPS
   and `ftps://…` picks FTPS with implicit encryption. `ftp://…` keeps FTP
   only if FTP is already chosen. Otherwise it picks FTPS. Pasting never
   turns encryption off by itself. If the start folder is blank, a path
   such as `/reports/April` in the URL fills it in under **Advanced**.
   Enter your password separately when prompted. Setup ignores passwords
   embedded in the address.

   If rclone has an SFTP or FTP remote, setup shows what it found ("user on
   sftp.example.com", "Found on this computer"); press **Change details** to
   edit it. Then press **Connect**.

2. **Signing in.** With SFTP the app tries your SSH key first and asks for a
   password only if the key isn't accepted. To always use a password, open
   **Advanced › Sign in** and pick **Always use my password**. FTP and FTPS
   sign in with a password. Leave the **User name** empty for a server that
   doesn't ask you to sign in (often a device on your own network): the app
   then signs in as a guest (`anonymous`), and no password is asked for or
   kept.

   A user name can use letters, digits and `. _ @ + -`, and must start with
   a letter, a digit, `.` or `_`.

3. **Checking it's the right server.**
   - **SFTP:** the first time, you're asked to confirm it's really the
     server, with its fingerprint shown. Confirming adds that one key to
     `~/.ssh/known_hosts`, which every later connection is checked against.
     A name whose key was only known by its IP address is asked about too.
   - **FTPS:** a certificate is accepted without a question only when a
     certificate authority vouches for it and it is issued for the server's
     name. Any other (self-signed, expired, or issued for another name) is
     shown with what's wrong and its SHA-256 fingerprint, and used only if
     you choose to trust it. From then on that
     exact certificate is accepted. If the server later sends a different
     one, you're asked again ("This server's certificate has changed") and
     can trust the new one or not.

4. **Remembering the password.** When a password is asked for, **Remember
   on this computer** starts unchecked in 1.2.0. Published
   1.1.1 selects it when a password store is available. Leave it ticked
   only if you want to save the password. Previously saved passwords
   still work.
   On Linux this needs `libsecret` (the `secret-tool` program) and a running
   keyring such as KWallet. On a Mac the app uses Keychain.
   A password is only saved once it has worked, and
   a saved password that stops working is forgotten and asked for again.

By default the server side opens in your home folder on the server. To open
somewhere else, set **Advanced › Start in this folder on the server**.

**An SSH key is worth setting up.** When several transfers open many
connections at once, a server sometimes turns the password away and
transfers stall; a key avoids that. If you sign in to an SFTP server with a
password, a tip appears after you connect. **Show me how** gives these two
commands. **Not now** hides the tip for good:

```bash
ssh-keygen -t ed25519
```

```bash
ssh-copy-id -p 22 user@sftp.example.com
```

## Everyday use

### The window

- **Header** shows the current server, connection type and status,
  **Settings** and the **☰** menu. Click the server name or focus it with
  `Tab` and press `Space` to switch servers. Plain FTP shows
  "FTP, not encrypted" beside the connection status.
- **Left: This computer.** The folder open here is where downloads go.
- **Right: the server.** A folder tree and the current folder's files.
- **Bottom: Transfers.** Every download and upload, one row each.

The thin lines between the two panes, above Transfers and between the
folder tree and the file list can be dragged to share the room
differently; each one turns into a thicker bar under the pointer. Until you
move the line above Transfers, that list is as tall as what's in it.

The window can be any shape. Tall and narrow, the two panes and Transfers
sit one above the other. Low and very wide, all three are side by side. In
a small window you see one at a time and pick it with the tabs **This
computer**, **Server** and **Transfers**.

The **☰** menu has: **Servers** (switch, **Add a server…**, **Edit
servers…**), **Connection settings…** (the details of the server in use),
**Settings…**, **Appearance** (Follow the desktop, Light, Dark),
**Reconnect**, **Clear finished**, **About FTPtus** and **Quit**.

### Moving around

Both panes work the same way:

- **Back** and **Up** sit beside the path. Click a part of the path to jump
  there. To type or paste a path, press `Ctrl+L` or click the empty space
  after it.
- **Search this folder** (`Ctrl+F`) shows only the names that contain what
  you type.
- **Hidden files** (names starting with a dot) stay hidden until you press
  `Ctrl+H`.
- `F5` lists the folder again.
- Click a column title to sort by it; drag the edge between two titles to
  resize. Right-click the titles for **Fit columns to the window**. Widths
  and sort order are remembered. With automatic sizing, a narrow pane
  can hide **Modified** and then **Size** to keep names readable. Widen
  the pane to bring them back, or point at a file to check its size.

**This computer.** The **This computer** button at the start of the path
row (just its icon in a narrow pane) lists your Downloads folder, your home
folder, Desktop and Documents, recent folders, your drives with their free
space, and **Choose another folder…**. The free space on the open folder's
drive is at the bottom left while nothing is ticked. Finished downloads appear in the list by
themselves. If an external drive is unplugged, the pane says so and offers
a way back.

**The server.** The folder tree starts at `/` and is opened down to the
folder you start in, which is marked. One click in the tree opens a folder.
The button beside **Server** hides or shows the tree; it also
steps aside by itself when the window is too narrow for the names.

### Ticking

- **Tick the box** in front of a file or folder to choose it, or press
  `Space` on the current row. A plain click on a row only moves to it
  (it's outlined), so a stray click never changes what's ticked.
- `Ctrl`-click ticks or unticks a row without aiming for its box;
  `Shift`-click ticks every row from the last one you clicked or ticked.
  The box in the column header, or `Ctrl+A`, ticks everything shown.
- A **double-click** (or `Enter`) opens a folder, and ticks a file.
- **Ticks stay when you change folder**, so you can collect things from
  several places and transfer them together.
- The bar under each list sums up what's ticked ("5 items in 2 folders ·
  31 GB"). Folders on the server are measured as you tick them. When
  there's room, the destination appears beside **Upload** or **Download**.
  With both sides ticked, the side you last added to gets the highlighted
  button.

### Downloading

Tick files or folders on the server and press **Download** (`Ctrl+D`), or
drag them onto "This computer". They go into the folder open on the left.

- If something won't fit, the bar says so in plain words before you start.
- **Nothing on your computer is ever overwritten.** If the name is taken,
  the download is saved as "Name (2)", and Transfers and Details show the
  name it was saved as. This is checked again when a download starts or is
  tried again. On a drive that ignores capitals or accents, "movie.mkv" is
  saved as "movie (2).mkv" beside "Movie.mkv".
- **A finished item can be downloaded again.** If its copy is still in the
  folder, the new one is saved as "Name (2)".

### Uploading

Tick files or folders on the left and press **Upload** (`Ctrl+U`). They go
into the server folder open on the right. You can also drag them onto the
server: onto the list (the open folder), onto a folder, a folder in the
tree or a part of the path. Files dragged from your file manager work too.

If a name is already on the server, the app asks once per name:
**Replace**, **Keep both** (the upload becomes "Name (2)") or **Skip**, with
**Do the same for the other N** when several clash. For a folder, Replace
means "upload into it, replacing files with the same names"; nothing else
in it is touched. Nothing on the server is replaced without this question.
If two uploads into the same folder have the same name, the second goes up
as "Name (2)" and the app says so.

### Managing files

Both panes can make a folder (`Ctrl+Shift+N`), rename an item (`F2`) and
delete (`Delete`), from the keyboard or by right-clicking. Delete acts on
what's ticked in the folder you're looking at, or else on the highlighted
row. Names are checked as you type, and an existing name is refused, so
nothing is overwritten.

- **On this computer**, deleted items go to the trash, so they can be
  brought back. Anything that can't go to the trash, and `Shift+Delete`
  (delete for good), asks first.
- **On the server**, deleting can't be undone, so it always asks first and
  lists what will go. Folders are deleted with everything in them. A link
  inside a folder is removed without touching what it points to.
- Anything a running or waiting transfer is using (or one being moved to a
  drive) can't be renamed or deleted until you pause or remove that
  transfer.

Right-click on the server for: Open, Download, New folder…, Rename…,
Delete…, Measure size (folders), Copy server path and Show hidden files.

### Saved servers

Every server you set up is saved. Click the server's name in the header (or
open **☰ › Servers**) to switch to another, or choose **Add a server…**.
**Edit servers…** lets you rename one, change its details or forget it.
Forgetting a server also forgets its saved password, unless another saved
server signs in with the same account.

Switching carries nothing over: the server pane starts fresh, and transfers
queued for the other server wait ("Waiting for a connection to …") until you
switch back. A transfer only ever runs against the server it was queued for.

## Transfers

One row per download or upload, in queue order (a new one joins the end).
The columns are **Name** (with ↓ for a download, ↑ for an upload),
**Status**, a progress bar, **Size** ("2.4 of 6.2 GB"), **Speed**, **Time
left** and **To** (a folder on this computer, or a folder on the server).
Right-click the column titles to show or hide columns, go back to **Queue
order** or reset them. When the list is too narrow for all of them, **To**,
**Size**, **Time left**, **Speed** and **Progress** step aside in that order
and come back when there's room. Without **Progress**, **Status** shows the
percentage. Details and the row's tooltip always have everything.

A folder you download has an arrow (›) at the start of its row: click it,
or press `→`, to see every file in the folder, each on its own row with
its status (**Downloading**, **Waiting**, **Paused**, **Done**), its
progress bar, how much of it is here and, while it downloads, its own
speed, like FileZilla's queue. Sort by **Speed** to see the fastest files
first. `←` hides them again. The files appear as soon as the folder has been listed on the
server, just before the download starts; a folder with more than 20,000
files shows the first 20,000. A folder you upload has no file rows.

### Statuses

| Status | What it means |
| --- | --- |
| Waiting · next in line, Waiting · 2nd in line… | Starts when one before it finishes |
| Waiting to start | Waiting, before its place in line is known |
| Waiting · starts at 23:00, Waiting · starts tomorrow at 07:30 | Waits for the time set with **Start later…** |
| Waiting for Backup to be plugged in | The drive it goes to (or an upload comes from) isn't plugged in (here, a drive named "Backup") |
| Waiting for Backup to answer | The drive or network share is mounted but isn't responding |
| Waiting for a connection to sftp.example.com | It belongs to another saved server |
| Waiting for you to sign in to sftp.example.com | It needs the password for this server |
| Waiting for the stopped move to finish | Its move to a drive was stopped and is still finishing the piece it was copying |
| Getting ready… | Being measured before it starts |
| Downloading, or Uploading | Under way |
| Moving to Backup | Prepared on this computer, now being moved to the drive (see [External drives](#external-drives-and-network-shares)) |
| Paused · downloading, or Paused · uploading | Paused; **Resume** carries on where it stopped |
| Paused · 31 GB kept on this computer | Paused, its partial copy in the preparation folder; **Resume** carries on, removing it deletes the copy |
| Downloaded, or Uploaded | Finished |
| Couldn't download · …, or Couldn't upload · … | Stopped, with the reason; Details says what to do |

### Pausing, resuming and trying again

Use the button at the end of a row to **Pause**, **Resume** or **Try again**.
Point at a finished row or select it to see **Open folder** or **Show on
the server**. `Space` pauses or resumes the selected rows.
Select one or several and right-click for more: **Details**, **Copy server
path**, the Move items and **Remove from list**. Double-click or `Enter`
opens **Details**.

When the app opens, it shows the saved list while it checks how much of
each unfinished download is on disk. If you resume one during this check,
it says **Checking saved progress…** and starts when the check finishes
and a transfer slot is available. Changing the preparation folder leaves
existing partial downloads in their original location.

The header shows **Pause all** (two or more running or waiting), **Resume
all** (two or more paused), **Try all again** (two or more couldn't finish)
and **Clear finished** (anything finished) when they apply.

**Details** updates while it's open. It shows where the transfer comes from
and goes to, its size, how many connections it's using, what to do if it
couldn't finish, and a **Technical log** with **Copy log** and **Open log
file**.

### Changing the order

Waiting transfers start from the top of the list. To change what goes
next, right-click and pick **Move to top**, **Move up**, **Move down** or
**Move to bottom** (`Ctrl+Home`, `Ctrl+Up`, `Ctrl+Down`, `Ctrl+End`), or
drag rows into a new order. Moving a running transfer only matters if it's
paused and resumed later. While the list is sorted by a column, moving a row
switches back to the queue order; dragging is refused with a hint.

### Removing, and Undo

`Delete` (or **Remove from list**) takes the selected rows off the list.
Files already saved at their destination stay there. Removing a transfer
also deletes its resume records and any partial copy in the preparation
folder. **Pause** instead if you intend to resume later.

- If all selected transfers are finished or failed, removal is immediate.
- If any are running, waiting or paused, FTPtus pauses active transfers
  in the selection and offers **Undo** for 8 seconds (or press `Ctrl+Z`).
  After that the removal is permanent.

**Clear finished** takes every finished transfer off the list; ones that
couldn't finish stay.

### Start later

**Start later…** in the Transfers header picks a time, say 23:00, for
what's waiting to begin. Anything you add or resume before then waits too
("Waiting · starts at 23:00"). The header then shows the time with **Start
now** and **Change…**. Transfers already running carry on.

FTPtus needs to be open at that time. If it was closed, transfers that were
waiting for that time start as soon as you open it again.

### When something goes wrong

The row says what happened in plain words, and Details says what to do. For
example, if your account on this computer can't write into the folder
you're downloading to, the transfer says *Couldn't save to that folder* and
suggests choosing another one.

- **The connection drops:** the app reconnects once by itself and stays in
  the folder you were in. lftp also retries a stalled transfer by itself
  within about a minute.
- **The drive is unplugged:** transfers that use it wait ("Waiting for
  Backup to be plugged in") instead of failing.
- **A drive or network share stops responding:** its transfers wait ("Waiting
  for Backup to answer") and the window keeps working. A share that takes
  more than half a second to wake up can briefly show as not answering.
- **The sign-in fails for a transfer of another saved server:** Details
  offers **Switch server**. **Enter password** is only shown for the server
  in use.
- **A name the drive can't store:** a Mac's drive refuses names that aren't
  valid UTF-8. Inside a downloaded folder, such a file is left out, the rest
  of the folder still arrives, and the transfer ends as Downloaded. Details
  names the files left out (the first three, then "and N more") so you can
  rename them on the server and download them again.
- **Characters a drive can't store**, such as `:` on exFAT: they become `_`
  when the download is moved to the drive, and Details lists the new names.
- **Names that differ only in capitals** ("report.pdf" and "Report.pdf"):
  some drives store those as one name. See [Capitals in
  names](#capitals-in-names).

### Quitting and logging out

Closing the app while transfers are running asks first ("Quit anyway?").
Logging out, or ending the app with `kill`, pauses them the same way without
asking, even if that question is already on screen. They come back as
Paused next time, ready to **Resume**. lftp never keeps running after the app
has gone.

Only one copy of the app runs at a time: starting it again brings the
existing window forward.

If the saved settings are damaged, the app keeps the file as it was
(`settings.json.bad`, then `.bad-2` and so on) and tells you when it starts.
If the file can't be read at all, the app leaves it alone and doesn't save
changes until it can. If the app can't write to its own folders, it says
which one and doesn't start.

## External drives and network shares

### Free space during downloads

FTPtus checks free space on local drives, including the drive that holds
the preparation folder. A network share reports its own space errors.

- Before it starts, it has to fit beside what the other downloads running
  on the same drive still need, and leave the drive's **safety floor** free:
  half a gigabyte, or 5% of a drive smaller than 10 GiB. Otherwise it
  doesn't start: *Not enough free space*.
- While it runs, the free space where lftp writes is checked at every
  measurement (every second; every few seconds for a big folder). If it
  falls under the floor, whatever is filling the drive, the download stops
  and keeps what it has: *Couldn't download · stopped before the drive
  filled up*. **Try again** carries on once there is room. A network share
  is left to report a full drive itself (asking it every second could hang).
- A file stopped before lftp first saved how far each of its parts had got
  (lftp saves that every second) has holes and nothing to say where they
  are. lftp would take it as done up to its length, so it downloads again
  from the start instead. The holes are found by asking the drive for them
  (`SEEK_HOLE`), never guessed from its size on disk.

### Drives formatted for Windows (NTFS, exFAT, FAT)

lftp writes a download in many parts at many places in the file at once.
On NTFS, exFAT and FAT the drive has to fill the gap with zeros before each
write lands, so a download straight onto such a drive can stall for a long
time, especially on a slow drive.

So for these drives the app first downloads into a private **preparation
folder** on this computer. Then it moves the result to the drive ("Moving to
Backup"). It removes the prepared copy only once the drive's copy is safely
written. Free space is checked in both places before anything starts.
The download bar says where it is put together and how much room is there
(for a share that doesn't report its free space: "via this computer, 59 GB
free"). A paused one says how much it keeps there ("Paused · 31 GB kept on
this computer"); removing it from Transfers deletes that copy.

- On Linux the drive's type is read from `/proc/self/mountinfo`. The types
  prepared this way are `ntfs3`, `ntfs`, `ntfs-3g`, `fuseblk`, `exfat`,
  `vfat`, `msdos`, `ufsd_ntfs` and `tuxera_ntfs` (the last three are what a
  Mac calls FAT and its paid NTFS drivers).
- The preparation folder is `~/.cache/ftptus/staging` unless you choose
  another in **Settings › Advanced**. It needs room for the biggest download
  you send to such a drive.
- A folder that other users can write to (a shared folder, or a drive
  mounted for everyone) also goes through the preparation folder. That way
  nobody else can swap the files while lftp writes them.
- The move never replaces anything. If a file with the same name turned up
  meanwhile (on FAT, exFAT and NTFS, also one that differs only in capitals),
  both are kept: the newcomer gets a "Name (2)" name, and Details lists every
  item that was renamed. A folder is only ever merged into one with exactly
  the same name.
- A drive that can only be read (mounted read-only; on a Mac, any NTFS drive)
  is refused before anything is downloaded: *This drive can only be read*.
- A download that has already started carries on where its partial data is,
  even if the preparation folder changes meanwhile.

### Network shares

- **On Linux**, a download to a network share (CIFS/SMB, NFS, SSHFS and
  similar) is written straight to the share. Its progress is checked in the
  background every few seconds, so a share that is slow to answer doesn't
  freeze the window.
- **A share you open in Dolphin** (Network › Shared folders, or an address
  such as `smb://nas.example.com/media`) isn't a folder other programs can
  write to by itself. Paste its address into the path bar of "This
  computer" (`Ctrl+L`), or pick it in **Choose another folder…**, and
  FTPtus opens it through KDE's kio-fuse, the way Dolphin hands a share to
  other programs; if the share needs a password, KDE asks for it. Downloads
  to it are prepared on this computer and then moved onto the share, as
  for a drive formatted for Windows, and names are kept to what Windows
  allows. The share doesn't report its free space, so none is shown and
  none is checked. After you sign in again, a transfer waiting for the
  share says "Waiting for media to open" and opens it by itself. This
  needs the `kio-fuse` package (`sudo pacman -S kio-fuse`; KDE Plasma
  installs it). A share mounted the usual way (`mount -t cifs`, or a line
  in `/etc/fstab`) works without it, and its free space is shown.
- **On a Mac**, a download to a share (SMB, NFS, AFP, WebDAV) goes through
  the preparation folder, because lftp's many parallel writes are very slow
  over macOS's SMB client. See [macOS](#macos).

### Capitals in names

Some drives treat names that differ only in capitals ("report.pdf" and
"Report.pdf") as one name. Before a folder download starts, FTPtus tests the
folder it writes into with a small probe file. The file is created, looked
up in other capitals and with its accents written another way, then
removed. If no probe file can be made there, a Mac's drive is taken to treat
such names as one, and any other drive to keep them apart.

- Where the two names are kept apart (ext4, btrfs and most Linux drives),
  both arrive exactly as on the server.
- Where they are one name (a Mac's drive, some network shares), the app
  lists the folder first, saves the second as "report (2).pdf", and Details
  lists what was renamed. The same names are used if the download is
  resumed.
- NTFS, exFAT and FAT drives always use the preparation folder, and the move
  to the drive treats names that differ only in capitals as one (see
  above).

## Settings

Open Settings with the **Settings** button in the header, **☰ › Settings…** or
`Ctrl+,`. The first row shows the server in use, with **Change…** to edit
its details. Point at an option to read what it does. Changes apply to transfers started, resumed or tried again
after you save them.

| Setting | Default | Choices | What it does |
| --- | --- | --- | --- |
| Transfers at the same time | One at a time | 1 to 4 | How many downloads and uploads run at once; the rest wait their turn |
| Notify me when a transfer finishes | On | on, off | A desktop notification when a transfer finishes or couldn't finish (needs `libnotify`) |
| Appearance | Follow the desktop | Follow the desktop, Light, Dark | Also under **☰ › Appearance** |
| **Advanced:** Connections per file | 16 | 1 to 64 | Downloads only: how many parts of each file are fetched at once |
| **Advanced:** Files at once inside a folder | 2 | 1 to 16 | How many of a folder's files go side by side, downloading or uploading |
| **Advanced:** Preparation folder | `~/.cache/ftptus/staging` | a disk, or **Browse…** | Where downloads for NTFS, exFAT and FAT drives are prepared; warns if you pick a Windows-formatted disk or one held in memory |
| **Advanced:** Detailed logs for troubleshooting | Off | on, off | Writes much more into each transfer's technical log (lftp's `debug 8`): every FTP command and reply, and ssh's messages for SFTP; the password is always hidden |

If many desktop notifications are waiting, the app combines them into
one reminder. **Transfers** still shows each result.

**Restore defaults** puts these options back to how they started. Press
**Save** to keep them. The server details stay as they are.

The server's own details (connection type, address, user name, port, sign-in
and start folder) are under **☰ › Connection settings…** or **Change…** in
Settings.

## Keyboard shortcuts

The Mac column gives the Mac's keys; an empty cell means the same key.
(Qt turns `Ctrl` into `⌘` and `Alt` into `⌥` on a Mac.)

**Anywhere in the window**

| Key | Mac | What it does |
| --- | --- | --- |
| `Ctrl+D` | `⌘D` | Download what's ticked on the server |
| `Ctrl+U` | `⌘U` | Upload what's ticked on this computer |
| `Ctrl+,` | `⌘,` | Settings |
| `Ctrl+Q` | `⌘Q` | Quit (asks first while transfers run) |

**In either file pane**

| Key | Mac | What it does |
| --- | --- | --- |
| `Space` | | Tick or untick the current row |
| `Enter` | `Return` | Open a folder; on a file, tick or untick it |
| `Ctrl+A` | `⌘A` | Tick everything shown (on the server, again to untick all) |
| `Alt+Left` | `⌘[` (also `⌥←`) | Back |
| `Alt+Up`, `Backspace` | `⌘↑` (also `⌥↑`, `⌫`) | Up one folder |
| `Ctrl+L` | `⌘L` | Type or paste a location (on the server side, also `F6` and `Alt+D`, or `⌥D` on a Mac) |
| `Ctrl+F` | `⌘F` | Search this folder |
| `Ctrl+H` | `⇧⌘.` | Show or hide hidden files |
| `F5`, `Ctrl+R` | `F5`, `⌘R` | List the folder again |
| `Ctrl+Shift+N` | `⇧⌘N` | New folder |
| `F2` | | Rename |
| `Delete` | `⌘⌫` (also `⌦`) | This computer: move to the trash. The server: delete (asks first) |
| `Shift+Delete` | `⌥⌘⌫` (also `⇧⌦`) | This computer only: delete for good (asks first) |
| `Menu` key | None (no Menu key); `⇧F10` on the server side | The right-click menu (also `Shift+F10` on the server side) |

**In Transfers**

| Key | Mac | What it does |
| --- | --- | --- |
| `Space` | | Pause or resume the selected transfers |
| `Enter` | `Return` | Details |
| `Delete` | `⌘⌫` (also `⌦`) | Remove from list |
| `Ctrl+Z` | `⌘Z` | Undo the last removal (for 8 seconds) |
| `Ctrl+C` | `⌘C` | Copy the server path |
| `Ctrl+Home`, `Ctrl+End` | `⌘↖`, `⌘↘` | Move to the top or the bottom of the queue |
| `Ctrl+Up`, `Ctrl+Down` | `⌘↑`, `⌘↓` | Move up or down the queue |
| `Esc` | | Cancel dragging a row |

## Speed: what to expect

**Why parts help.** One connection to a distant server is often limited by
the distance (the time each reply takes to come back) or by the server
itself, not by your line. FTPtus has lftp fetch each file in up to 16 parts
over 16 connections at once (`pget -n 16`; for a folder, `mirror
--use-pget-n=16`), so those limits apply to each part, not to the whole
file.

- **When one connection is the limit**, 16 parts finish about 15 times
  sooner (a 64 MiB file, each connection held to 2 MiB/s: 2.1 s instead of
  32 s). This was measured with FTPtus's own transfer code and lftp against
  a local test server; the [README's chart](../README.md#how-fast-is-it)
  shows every step from 1 to 16 parts.
- **When one connection already fills your line** (a server close by, or
  both ends on the same computer), parts gain nothing: without the cap, a
  512 MiB file took about 0.35 s with 1 part and with 16. You can lower
  **Connections per file** in Settings (it applies to every server).
- **Small files get fewer parts.** lftp's smallest part is 1 MiB, so a file
  under 16 MiB is fetched in fewer than 16 parts, and a very small one on a
  single connection.
- **Folders** run 2 files at once by default, each in 16 parts: up to 32
  connections (**Files at once inside a folder** changes the first number).
  **Transfers at the same time** above 1 adds more.
- **Uploads use one connection per file**: lftp can't split an upload into
  parts. A folder sends several files at once.
- **Servers that limit connections** refuse the extra ones (FTP servers often
  answer "421 Too many connections"). The app keeps lftp's retries short, so
  a refused part gives up after a few quick tries and its share is handed to
  the connections that work. In testing against a server allowing 2
  connections, a 32 MiB download took 43 s with these settings instead of
  122 s with lftp's own.
- **Passwords and many connections:** with many connections opening at once,
  a server sometimes turns the password away. On SFTP, signing in with an
  SSH key avoids this (see [First run](#first-run)); on FTP, lower
  **Connections per file**.
- **FTP and small files:** each part of an FTP download opens a connection
  and signs in, so a folder of many small files spends time signing in.

### Browsing a distant server

This part is about SFTP. FTP and FTPS list a folder with one `MLSD` (or
`LIST`) on the connection that's already open, and measure folder sizes on a
second connection so browsing carries on meanwhile (or on the same one, if
the server won't allow a second).

Every SFTP request to a distant server costs a round trip (about 265 ms in
testing). The usual way of listing a folder waits for each step in turn.
The app keeps several reads in flight at once, doubling them each round up
to 64, and doesn't wait for the folder to be closed. Measured, a folder of
1,958 files listed in 2.9 s instead of 8.8 s; in a simulation at 280 ms a
round trip, 50,000 entries take about 5 s instead of about 39. Up to four
folders list at once, so a small folder you click isn't held up behind a
big one.

**The first folder after connecting.** Signing in and starting SFTP take
many round trips. Listed over SFTP, the start folder appears about 3 s
after connecting (4–5 s the usual way). Instead, the app lists it by running
`find` on the server (over an SSH command channel) *while* SFTP is still
starting, which gets it on screen in about 2.5 s (all measured). If
`find` isn't available or isn't GNU find, it lists over SFTP as usual. The
folders above the start folder in the tree are listed afterwards, one at a
time and only while you're not doing anything.

**Folder sizes** (measured as you tick) come from one `find` on the server
for all the folders ticked together, which takes about three round trips
whatever their shape; over SFTP alone it would be two round trips per level
of folders. If that can't run, the app measures over SFTP.

## How a transfer is run

Each download and each upload is one lftp process. Its commands are written
to lftp's standard input, never to a file and never on a command line, so a
password can't be read from `ps` or left on disk. lftp is started with
`--norc`, so your own lftp settings (`~/.lftprc`, `~/.config/lftp/rc`) are
not read, and the app sets everything it relies on itself, speed limits
included, so the system-wide `/etc/lftp.conf` (which lftp always reads)
can't change those either. For a
folder download over SFTP the commands look like this (with a password, `-u`
carries it, and `BatchMode` is left off so ssh can be given it):

```
set sftp:max-packets-in-flight 64
set net:connection-limit 0
set net:limit-rate 0
set net:limit-total-rate 0
set file:use-fallocate false
set pget:save-status 1s
set xfer:clobber on
set cmd:interactive false
set log:enabled/xfer no
set cmd:save-cwd-history no
set cmd:save-rl-history no
set sftp:connect-program "ssh -a -x -o Compression=no -c aes128-gcm@openssh.com -o StrictHostKeyChecking=yes -o UpdateHostKeys=no -o UserKnownHostsFile=~/.ssh/known_hosts -o GlobalKnownHostsFile=/dev/null -o PermitLocalCommand=no -o ClearAllForwardings=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o ConnectTimeout=20 -o BatchMode=yes"
set net:timeout 45
set net:max-retries 8
set net:reconnect-interval-base 3
set net:reconnect-interval-multiplier 1.5
set net:reconnect-interval-max 30
set pget:default-n 16
set mirror:use-pget-n 16
open -u "user," -p 22 sftp://sftp.example.com
mirror -c --parallel=2 --use-pget-n=16 --no-symlinks --no-perms "/srv/files/Project" "/home/user/Downloads/Project"
quit
```

A single file uses `pget -c -n 16 "<file>" -o "<local folder>/<name>"`. With
**Detailed logs** on, `debug 8` comes before `open`. At that level lftp
writes every FTP and FTPS command it sends (`--->`) and every reply
(`<---`), plus its notes on connections. For SFTP it adds ssh's messages and
lftp's errors; lftp logs single SFTP requests only at level 9, which writes
two lines for every 32 KiB and would swamp the log. lftp writes the FTP
password in clear at this level, so a detailed log's lines pass through the
app on their way to the file, and the password is replaced with `XXXX`
(`---> PASS XXXX`) before anything is written.

Notes on the choices:

* **`-u "user,"` (an empty password) for key sign-in.** Given a user name and
  no password, lftp stops to ask for one, which fails with nobody at the
  keyboard ("GetPass() failed -- assume anonymous login"). The empty password
  tells lftp not to ask; ssh then signs in with the key.
* **`-u "anonymous,anonymous@"` for a guest FTP sign-in** (an FTP or FTPS
  server saved with no user name). This is the customary reply, the same one
  the server pane's connection (Python's `ftplib`) sends, so both sign in
  alike. Nothing is read from `~/.netrc`, and no password is asked for or
  kept.
* **A UTF-8 character set, always.** If the app was started without a UTF-8
  locale (`LANG=C`, `LC_ALL=C`, a Latin-1 locale or none at all), lftp is
  given one (`LC_CTYPE`, or `LC_ALL` when that is set): otherwise it turns
  FTP names like `Café.txt` into `Caf'e.txt` and asks the server for a file
  that isn't there. A UTF-8 desktop is left as it is.
* **Strict host keys.** The ssh options make lftp check the same
  `~/.ssh/known_hosts` as the server pane, whatever `~/.ssh/config` says.
* **Short timeouts.** lftp's defaults wait 5 minutes on a dead connection and
  15 s to 5 min between retries; with these settings (and ssh's keepalive) a
  stalled or refused part is retried within about a minute.
* **`pget:save-status 1s`.** lftp saves a download's progress every 10 s by
  default; every second means Pause or Quit loses almost nothing. The app
  also keeps a copy of the last good progress file (in
  `~/.cache/ftptus/resume/`), because lftp briefly replaces it with a
  placeholder whenever a download resumes.
* **Only the same file is continued.** Before a download carries on, the item
  is listed on the server. If its size or time has changed, or the partial
  copy may have holes the drive can't report, it starts again from zero. If
  you put a file or folder of your own where the partial download was, the
  download takes a "Name (2)" name. Files *inside* a partly downloaded folder
  aren't tracked one by one: if you edit one there, resuming can replace it.
* **lftp never outlives the app.** It runs in its own process group (Pause and
  Quit stop lftp and every `ssh` it opened in one go) under
  `setpriv --pdeathsig TERM`, so it stops even if the app is killed.
* **Each transfer belongs to its server.** A transfer remembers the server it
  was queued for. If you switch to another server, it waits ("Waiting for a
  connection to …") until you connect to its own server again; it is never
  started against a different one, and never with another server's password.
* **Names inside a downloaded folder that the drive can't tell apart** (see
  [Capitals in names](#capitals-in-names)): the folder is listed first with
  lftp's `find`, those items are fetched to their new names first, and the
  folder's `mirror` leaves them out with `-x`. On other drives the script is
  exactly the one above.
* **Unsafe names inside a downloaded folder** (line breaks, direction
  overrides, invalid UTF-8; see [Security](#security)) are renamed once lftp
  finishes: control characters and direction overrides become `_`, bytes
  that aren't UTF-8 become `�`. Details says what was renamed.

### Uploads

An upload sends a file or folder from this computer into the server folder
that's open (or the one you drop it on). The connection lines are the same as
a download's; then:

```
set cache:enable yes
set cache:expire 1h
cd "/srv/files" && cls -a > /dev/null || exit 1
find -d 0 "/srv/files/report.pdf" && exit 7
glob -a --exist "report.pd[f]" && exit 7
glob -a --not-exist "report.pd[f]" || exit 1
echo "ftptus-upload:" "started" "<code for this version of the file>"
put "/home/user/report.pdf" -o "/srv/files/report.pdf" && echo "ftptus-upload:" "sent" && du -b "/srv/files/report.pdf"
```

* **Nothing on the server is replaced unless you choose Replace.** When a name
  is already there, the app asks: *Replace*, *Keep both* (the upload becomes
  "report (2).pdf") or *Skip*. A new upload checks again just before it
  starts and gives up rather than overwrite something that appeared
  meanwhile; a new folder is created with `mkdir`, which fails if the name is
  taken. Replace deletes the old file first; for a folder it uploads into the
  existing one (`mirror -R`), replacing files with the same names and leaving
  everything else there alone.
* **Resuming** continues a file with `put -c` and a folder with `mirror -R -c`,
  but only on a target the upload created itself, and only if the file or
  folder on this computer hasn't changed since (its sizes and times are
  compared). Otherwise a file is sent again from the start.
* **The server has to say the name is free.** A file upload first lists the
  folder it goes into, and stops if that fails. No answer is never taken as
  "nothing is there". FTP has no way to create a file only if it is new, so
  something that appears between that check and the upload can still be
  replaced.
* **Checked on arrival.** After a file is sent, its size on the server is
  checked (`du -b`), and the rest is sent again if it came up short; a folder
  gets a second `mirror -R -c` pass. The two `echo` lines mark when the
  target became the upload's own and when `put` succeeded, so an upload that
  another program on the server moves away as soon as it arrives still
  counts as done. (Each is written as two words, so the copy of the script
  in the log never matches.)
* **FTPS uploads use TLS 1.2.** With TLS 1.3, lftp sometimes closes the data
  connection before reading the server's session tickets, and the reset that
  follows can make the server lose the end of a small file while still
  reporting success. Downloads are unaffected.
* **One connection per file.** lftp can't split one file's upload into
  parts; a folder sends several files at once (**Files at once inside a
  folder**).
* Links and special files are never uploaded, and a name with a control
  character or a direction override refuses the whole upload.

### FTP and FTPS transfers

The script is the same shape, but the `sftp:` lines and SFTP's five `net:`
lines are left out. These take their place, before the `set pget:` /
`set mirror:` lines and `open` (`ftps://` for implicit TLS, `ftp://` for
explicit FTPS and plain FTP):

```
set ftp:passive-mode on
set ftp:auto-passive-mode no
set ftp:proxy ""
set ftp:ignore-pasv-address yes
set ftp:ssl-allow yes
set ftp:ssl-force yes
set ftp:ssl-auth TLS
set ftp:ssl-protect-data yes
set ftp:ssl-protect-list yes
set ftp:ssl-use-ccc no
set ssl:verify-certificate yes
set ssl:check-hostname yes
set "ssl:verify-certificate/AB:CD:…:EF" no
set net:timeout 30
set net:max-retries 6
set net:reconnect-interval-base 3
set net:reconnect-interval-multiplier 1.5
set net:reconnect-interval-max 30
set pget:default-n 16
set mirror:use-pget-n 16
open -u "user,<password>" -p 21 ftp://ftp.example.com
```

On a Mac, `set ssl:ca-file "/etc/ssl/cert.pem"` follows
`ssl:check-hostname`, so the Mac's lftp finds the certificate authorities.

* **FTPS is TLS everywhere or nothing.** Sign-in, listings and file data are
  encrypted, and a server without TLS is refused rather than used in the
  clear. Plain FTP (`ftp:ssl-allow no` instead of the `ssl` lines) never tries
  TLS, so it can't look secure when it isn't.
* **A certificate you chose to trust** (a self-signed one, say) is pinned by
  its SHA-1 fingerprint in lftp's per-certificate setting (the
  `verify-certificate/…` line, only present then). That accepts exactly that
  certificate, even if its name or dates are wrong, and nothing else; lftp
  4.9.3 only matches the upper-case, colon-separated SHA-1 form.
* **Servers that limit connections.** Many FTP servers allow only a few
  connections per address and refuse the rest with "421 Too many
  connections". With lftp's own retry settings (15 s growing to 5 min, 1000
  tries) such downloads sat idle most of the time; with the settings above,
  refused parts give up after a few short tries and the connections the
  server allows finish the job (see [Speed](#speed-what-to-expect)). A server
  that refuses even the first connection fails the transfer after about a
  minute with a plain message.
* **Passive mode stays on.** lftp would otherwise switch to active mode on its
  own after some stopped parts, which can't work from behind a router.
* **The server's passive address is ignored.** Data connections always go to
  the server you connected to, never to an address the server names, so a
  hostile server can't use your computer to reach other machines.
* **No proxy.** An `ftp_proxy` setting in the environment is ignored, so
  lftp connects directly, as the server pane does.

### How progress is measured

The size of a download is measured before it starts (over the server pane's
connection). Then the bytes on disk are read every second, partly written
files included; for a download of more than 2,000 files, or one onto a
network share (measured on a separate thread, so a slow share never
freezes the window), every few seconds.
Because lftp writes parts at many places in a file at once, the file's
*length* reaches its final value almost at once, so the app reads the
*blocks actually written* (`st_blocks * 512`, at most the length) instead.
Speed is a smoothed rate, and the time left comes from it. A folder's
files are measured one by one in the same pass, which is where each file's
row in Transfers gets its progress; a file being written (lftp's status
file beside it, or it grew since the last pass) gets its own smoothed
speed from one pass to the next. The list of files itself is lftp's
`find -l` listing of the folder, which the download writes to a file of
the app's own (beside the job's log) on its own connection just before it
starts.

For an upload, the app reads how far lftp has read the file (or, for a
folder, how much it has read in total) from `/proc`, minus what is still
waiting unsent in the connection, so the bar follows what the server has
actually received.

The connection count in Details is, for SFTP, the number of `ssh` processes
lftp has running and, for FTP and FTPS, lftp's open connections to the
server's port; both are read from `/proc`.

## Security

See [SECURITY.md](../SECURITY.md) to report a problem.

**Names from the server are untrusted.** File and folder names are chosen by
whoever put the files on the server (not you), so:

* Names that could break out of an lftp command (line breaks and other control
  characters), path tricks (`..`, `/`), names that aren't valid UTF-8, and
  names with Unicode direction overrides are never listed, downloaded or
  uploaded. (A direction override can make a file named `invoice`, U+202E,
  `gpj.exe` display as `invoiceexe.jpg`.) Inside a downloaded folder, where
  lftp writes what the server sends, such names are renamed (control
  characters and direction overrides become `_`, bytes that aren't UTF-8
  become `�`) before the folder is handed over.
* Links inside downloaded folders are not created on your computer, and the
  app never follows one when it measures, protects or moves files. Links are
  never uploaded either.
* Names are always shown as plain text, never as formatted text.

**Nothing is overwritten without your say.** Downloads pick a free name if
one is taken (checked again when the download starts and when it's moved),
and uploads ask before replacing anything on the server.

**Passwords.**

* A password never appears on a command line, where other users could read
  it with `ps`. lftp receives it on standard input. Linux uses the standard
  input of `secret-tool` and macOS uses the Keychain API.
* A password is saved only when you select **Remember on this computer** and
  a password store is available (KWallet or another Secret Service keyring
  on Linux, Keychain on macOS). Otherwise nothing is saved and you're
  asked each time. The settings file never holds a password.
* lftp's scripts are never written to disk. lftp's transfer log and command
  history are switched off, and the app's own logs never contain the
  password, not even with **Detailed logs** on (lftp's own output is
  filtered before it is written).

**The connection.**

* The server address may contain only the characters a host name or IP
  address can, and a user name only letters, digits and `. _ @ + -`, so a
  crafted value can't smuggle commands into lftp.
* SFTP host keys are checked strictly against `~/.ssh/known_hosts`, by the
  server pane and by every lftp transfer. Confirming a new server adds the
  one key you were shown. A key saved only for an IP address doesn't count
  for a name, as with `ssh`. The server pane never forwards your SSH agent
  or X11 display, whatever `~/.ssh/config` says.
* FTPS checks the certificate before the user name and password are sent, and
  never falls back to plain FTP if the server doesn't offer TLS. File data is
  encrypted too (`PROT P`), reusing the control connection's TLS session as
  strict servers require. A changed certificate is questioned, never accepted
  silently.
* Plain FTP is only used when you choose it, and the app says it isn't
  encrypted (in setup, in Settings and in the header).
* A transfer only ever runs against the server it was queued for, with that
  server's password.

**Commands run on the server (SFTP).** Besides SFTP itself, the app asks the
server to run `find` over an SSH command channel, for the first folder after
connecting and to measure folder sizes (see [Browsing a distant
server](#browsing-a-distant-server)). The start folder's path is quoted (one
with characters some shells treat specially is listed over SFTP instead),
and the paths of folders to measure are sent on the command's input, never
through the server's shell. If the server doesn't
allow commands (an SFTP-only account) or has no GNU find, the app uses SFTP
instead. FTP and FTPS never run commands.

**Files on this computer.**

* The preparation folder and the app's settings, state and log folders are
  private to you (`0700`, files `0600`). Settings and the transfer list are
  written atomically, and a damaged one is kept as `*.bad` instead of being
  overwritten.
* Each transfer's log is trimmed to its last 4 MiB once it passes 16 MiB, and
  logs older than 30 days are deleted when the app starts (except those of
  transfers still in the list).

## Where things live

| Path | What |
| --- | --- |
| `~/.config/ftptus/settings.json` | Settings, saved servers (no passwords) and recent folders |
| `~/.config/ftptus/trusted_certificates.json` | FTPS certificates you chose to trust |
| `~/.config/ftptus/instance.lock` | Keeps to one running copy (with `ftptus.sock` in `$XDG_RUNTIME_DIR`) |
| `~/.local/state/ftptus/queue.json` | The transfers list, so it survives a restart |
| `~/.local/state/ftptus/logs/<transfer>.log` | Each transfer's lftp output (Details › Technical log) |
| `~/.local/state/ftptus/instance.lock` | Keeps two copies from using the same transfers list |
| `*.bad` next to either file | A damaged settings or list file, kept for you to look at (settings also `*.bad-2` and so on) |
| `~/.cache/ftptus/staging/` | The default preparation folder |
| `~/.cache/ftptus/resume/` | Copies of lftp's progress files, so a download resumes where it stopped |
| `~/.ssh/known_hosts` | Not the app's own: SFTP server keys you confirmed are added here |

These follow `XDG_CONFIG_HOME`, `XDG_STATE_HOME` and `XDG_CACHE_HOME`.

Set `FTPTUS_HOME` to move all of the app's own files somewhere else, for a
portable copy or a test run: settings go to `$FTPTUS_HOME/config`, the
transfers list and logs to `$FTPTUS_HOME/state`, the preparation folder and
progress copies to `$FTPTUS_HOME/cache`, and the instance socket to
`$FTPTUS_HOME` itself. Unlike changing `XDG_CONFIG_HOME`, it leaves KDE's
theme settings visible, so the app still looks the way it normally does.

On a Mac the places differ; see [macOS](#macos).

## Command line

| Command | What it does |
| --- | --- |
| `ftptus` | Start the app, or bring the running one forward |
| `ftptus --verbose` (or `-v`) | Write detailed (debug) messages to the terminal, to find out why something fails |
| `ftptus --version` | Print the version and stop |

Qt's own options (`-platform`, `-style` and so on) pass through. If the app
crashes, starting it with `ftptus --verbose` from a terminal shows what it
was doing up to the crash, and a Python error in full; for a crash inside
Qt, `coredumpctl info ftptus` shows where.

## Tests

See [Running the checks](../CONTRIBUTING.md#running-the-checks) for setup,
unit tests, interface previews, local transfer tests and package checks.
These use temporary app data. The separate `tests/acceptance.py` script
connects to a real server and downloads real files.

## macOS

FTPtus runs on **Apple Silicon** Macs with **macOS 14** or newer. It isn't
from the App Store, and it isn't signed or checked by Apple. Apart from
what this section says, it works as the rest of this guide describes.

**Install.**

1. Download `FTPtus-<version>-macOS-arm64.zip` from the
   [Releases page](https://github.com/mytus1/ftptus/releases/latest) and
   double-click it. Move **FTPtus** to **Applications**.
2. Open it. The first time, macOS refuses; go to **System Settings ›
   Privacy & Security**, click **Open Anyway**, and open it again.
3. If macOS says instead that FTPtus "is damaged and can't be opened", it
   is the download's quarantine mark on an app Apple hasn't checked. Run
   `xattr -dr com.apple.quarantine /Applications/FTPtus.app` in Terminal,
   then open it again.

The app carries **its own lftp**, which needs **macOS 15** or newer. On
macOS 14 it uses Homebrew's lftp instead (`brew install lftp`). Run from the
source, FTPtus always needs Homebrew's lftp; if it's missing, the app says
which command to run. `ssh` comes with macOS. Developers can build the app
themselves with `packaging/macos/build.py` (see
[macos-port.md](macos-port.md)).

What works the Mac way:

* **Passwords in the Keychain.** *Remember on this computer* keeps the
  password in the macOS Keychain (one item per account, named "FTPtus"),
  with the same checks as on Linux. Because the app isn't signed by Apple,
  the Keychain may ask again whether FTPtus may use the password after each
  update.
* **Notifications** appear as ordinary macOS notifications.
* **The menu bar.** The **FTPtus** menu has About FTPtus, **Settings…**
  (`⌘,`) and **Quit FTPtus** (`⌘Q`): the same entries as the ☰ menu, which
  stays in the window. **Go** has **Back** (`⌘[`) and **Up one folder**
  (`⌘↑`), as in the Finder, for the pane you're in or the one you used
  last; while you're in Transfers they're off, because there `⌘↑` moves a
  transfer up the list. **Window** has Minimize (`⌘M`) and Zoom.
* **Keys.** `⌘` replaces `Ctrl` (see [Keyboard
  shortcuts](#keyboard-shortcuts)). A few follow the Finder instead:
  **Show hidden files** is `⇧⌘.` (`⌘H` hides the app on a Mac); **Move to
  trash** is `⌘⌫` as well as `Delete` (on most Mac keyboards that's
  `Fn+⌫`); **delete for good** is `⌥⌘⌫` as well as `Shift+Delete`. `⌘⌫`
  also deletes on the server and removes a transfer from the list. They act
  in the lists only: in a text box `⌘⌫` deletes text.
* **Quitting and logging out.** `⌘Q`, Quit in the Dock and closing the
  window all ask "Quit anyway?" while transfers are running, as on Linux,
  and *Keep going* cancels the quit. Logging out, restarting or shutting
  down is meant to pause them without asking; that is built but hasn't
  been tried on a real logout yet.
* **Folder permissions.** macOS asks before an app may use Downloads, the
  Desktop, Documents or an external drive. If it said no, FTPtus says so
  and how to fix it: allow FTPtus in **System Settings › Privacy & Security
  › Files and Folders**, then try again.
* **Names a Mac drive can't store.** Mac drives refuse file names that
  aren't valid UTF-8. Such a name inside a downloaded folder is left out and
  named in Details (see [When something goes
  wrong](#when-something-goes-wrong)); everything else arrives.
* **External drives.** exFAT and FAT drives work as on Linux: downloads
  are prepared on the Mac's own disk, then moved across (see [External
  drives and network shares](#external-drives-and-network-shares)). A Mac
  can read drives formatted for Windows (NTFS) but can't save to them, so a
  download there stops at once and says so.
* **Network shares.** A download to a share (SMB, NFS, AFP, WebDAV) is
  prepared in the preparation folder on the Mac's own disk at full speed,
  then copied to the share in one pass ("Moving to …"): lftp's many
  parallel writes are very slow over the Mac's SMB client. The preparation
  folder needs room for the download while it's prepared. Progress into a
  share is measured on a separate thread, so a slow share never freezes the
  window.
* **Capitals.** A Mac's drive normally treats "report.pdf" and
  "Report.pdf" (and "é" written two ways) as one name. The app finds this
  out with its probe file, and a folder holding both gets "report (2).pdf"
  for the second, and Details says so (see [Capitals in
  names](#capitals-in-names)).
* **The look.** FTPtus follows the Mac's light or dark appearance (or the
  one you choose), with KDE's Breeze icons, which come with the app. Menus,
  dialogs and notifications are the Mac's own.
* **Behind the scenes.** macOS has no `setpriv`, so a small helper process
  stops lftp if the app quits or is killed. A file moved from the
  preparation folder to a drive is flushed with `F_FULLFSYNC` before the
  prepared copy is removed. Upload progress is read through macOS's own
  process information instead of `/proc`. FTPS uploads keep to TLS 1.2
  there too, through an OpenSSL setting, because the Mac's lftp is built
  with OpenSSL.

The app's own files live in `~/Library/Application Support/FTPtus`
(`settings.json`, `trusted_certificates.json`, and `state/` for the
transfers list and logs) and `~/Library/Caches/FTPtus` (the preparation
folder and progress copies). `FTPTUS_HOME` works as on Linux. To see why the
app doesn't start, run
`/Applications/FTPtus.app/Contents/MacOS/FTPtus --verbose` in Terminal.

Not tried on a Mac yet: real external drives (exFAT and FAT work on disk
images; a USB stick and an NTFS drive haven't been tried yet), a real
logout, and macOS's question whether FTPtus may reach devices on your
local network (answer Allow, or a server on your own network can't be
reached; change it in **System Settings › Privacy & Security › Local
Network**). See the [native checklist](macos-port.md#native-checks)
for checks still needed before 1.2.0.

## Not in this version

- Folder sync, and recurring schedules (**Start later** is one set time).
- A tray icon.
- A speed limit setting.
- Checksums for downloads: nothing compares a downloaded file's contents with
  the server's. (Uploads are checked by size on arrival.)
- Proxy support: FTPtus has no proxy setting, and FTP transfers ignore an
  `ftp_proxy` in the environment.

There will be no Windows version.

## Licence

MIT. See [LICENSE](../LICENSE).
