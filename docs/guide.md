# The FTPtus guide

Everything about FTPtus in one place: installing it, using it, how transfers
are run, and how it keeps you safe. The [README](../README.md) is the short
version.

FTPtus is a native KDE/Qt file transfer client for Linux that speaks **SFTP,
FTPS and FTP**: your computer and the server side by side; tick files and
folders, and download them at full line speed or upload them, using **lftp**
as the transfer engine. A Mac version is being tested as a preview (see
[macOS (preview)](#macos-preview)).

When a server is far away, a single connection is slow because of the
round-trip time, not the bandwidth. Throughput comes from running many
parallel lftp segments at once, which is exactly what `pget -n 16` and
`mirror --use-pget-n=16` do ("multipart" or "segmented" downloads). It works with any SFTP, FTPS or FTP server: a VPS, a
NAS, an FTP server on your home network or a web host.

## Install (CachyOS / Arch Linux)

Build and install the pacman package from a clone of this repository:

```bash
sudo pacman -S --needed base-devel python-build python-installer python-setuptools python-wheel namcap
```

```bash
cd packaging/arch && ./build.sh --install
```

`build.sh` packages the git commit you're on, runs the unit tests as part of the
build, lints the result with namcap, and installs it with `pacman -U`. Without
`--install` it just leaves `ftptus-<version>-1-any.pkg.tar.zst` in
`packaging/arch/`, which installs on any up-to-date CachyOS or Arch machine.

The package puts the app in the launcher as **FTPtus** and on the
`PATH` as `ftptus`. Everything it needs comes from the official
repositories: `pyside6`, `shiboken6`, `python-asyncssh`, `python-cryptography`,
`lftp`, `openssh`, `util-linux`, `qt6-svg`, `hicolor-icon-theme`. Optional
extras: `libsecret` (remember the password in your keyring), `libnotify`
(desktop notifications), `rclone` (fill in the connection details from an
existing rclone SFTP or FTP remote).

### Running from the source tree

For development, without building a package:

```bash
./bin/ftptus
```

`./install.sh` adds a launcher entry and a `~/.local/bin` link pointing at the
checkout; `./uninstall.sh` removes them again. Remove that developer entry
before installing the package, or it will keep launching the checkout.

## First run

1. A short setup opens. Pick the **Connection type**: SFTP (over SSH,
   recommended), FTPS (FTP with encryption), FTPS with implicit encryption
   (older servers, port 990) or FTP (not encrypted, with a warning saying so).
   The port follows the type. Pasting an address such as `ftps://…` or
   `sftp://user@host:2222` fills everything in. If rclone has an SFTP or FTP
   remote, setup shows what it found (e.g. "user on sftp.example.com"); press
   **Change details** to edit, then **Connect**. With SFTP, signing in is
   automatic: the app tries your SSH key first and only asks for a password if
   the key isn't accepted (to always use a password, open **Advanced › Sign
   in**). FTP and FTPS sign in with a password, or, with the **User name**
   left empty, as a guest (`anonymous`, no password asked for or kept): for
   devices on your own network that don't ask you to sign in.
2. SFTP: the first time, you're asked to confirm it's really the server, with
   its fingerprint shown. This saves it to `~/.ssh/known_hosts`, which the
   transfer engine checks strictly on every connection. FTPS: a certificate
   that a certificate authority vouches for is accepted without a question.
   One that isn't (self-signed, issued for another name, expired) is shown
   with what's wrong and its SHA-256 fingerprint, and used only if you trust
   it; from then on that exact certificate is accepted and any other one is
   questioned again ("This server's certificate has changed").
3. If a password is needed, you can tick **Remember on this computer** to keep
   it in your keyring. It's only saved once it has actually worked, and a wrong
   saved password is forgotten and asked for again.

By default the app opens in your home folder on the server; set **Advanced ›
Start in this folder** to open somewhere else, such as the folder
your files arrive in.

An SSH key is worth setting up, because many servers (shared hosts
especially) start refusing password logins once 16–32 connections open
at once. If you sign in with a
password, a small tip offers the commands once:

```bash
ssh-keygen -t ed25519
```

```bash
ssh-copy-id -p 22 user@sftp.example.com
```

## Using it

The window has your computer on the left, the server on the right, and the
transfers list underneath.

**This computer.** The folder that's open here is where downloads go. The
button at the top lists your Downloads folder, your home folder, Desktop
and Documents, recent folders and your drives with their free space; the
breadcrumbs, Back, Up and **Search this folder** work as on the server side. Tick files or folders and
press **Upload** (`Ctrl+U`) to send them to the server folder that's open on
the right, or drag them onto the server: onto the list (the open folder), a
folder, a folder in the tree or a breadcrumb. You can drop files from your
file manager there too. Finished downloads appear here by themselves. If an
external drive is unplugged, the pane says so and offers a way back.

**The server.** The folder tree starts at "/" and is opened down to the
folder you start in (marked in the tree), and the current folder is listed
beside it. One click ticks a folder, just as it ticks a file; double-click a
folder (or press Enter) to open it. A single click in the folder tree opens a
folder too. Tick the box next to anything you want
(clicking a file's row ticks it too; Shift-click for a range; the header box
or `Ctrl+A` ticks everything) and press **Download** (`Ctrl+D`), or drag it
onto "This computer". Ticks stay when you move between folders, so you can
collect things from several places and download them together; the bar under
the list sums them up ("5 items in 2 folders · 31 GB"; folders are measured as
you tick them). If something won't fit on the destination, it says so in
plain words. Nothing already on your computer is ever overwritten: a clashing
name is saved as "Name (2)". Back and Up sit beside the breadcrumbs; click the
breadcrumbs to jump, or press `Ctrl+L` (or Tab into them) to type a path.
The button at the start of the path row hides or shows the folder tree (it
also steps aside by itself when the window is too narrow for the names).
Hidden files stay hidden until you press `Ctrl+H`. Right-click for Open,
Download, New folder…, Rename…, Delete…, Measure size and Copy server path;
`F5` refreshes.

In both lists, click a column title to sort by it and drag the edge between
two titles to resize (right-click the titles for *Fit columns to the
window*); widths and sort order are remembered.
The thin lines between the two panes, above Transfers, and between the
folder tree and the list can be dragged to share the room differently;
each one turns into a thicker bar under the pointer.

**Managing files.** Both panes can make a folder (`Ctrl+Shift+N`), rename an
item (`F2`) and delete (`Delete`), from the keyboard or by right-clicking.
Delete acts on what's ticked in the folder you're looking at, or on the
highlighted row. Names are checked as you type, and nothing is ever
overwritten. On **this computer**, deleted items go to the trash, so they can
be brought back; anything that can't go to the trash (and `Shift+Delete`)
asks first. On **the server**, deleting can't be undone, so it always asks
first and lists what will go; folders are deleted with everything in them,
and a link inside a folder is removed without touching what it points to.
Anything that's part of an unfinished transfer can't be renamed or deleted
until that transfer is paused or removed.

**Starting later.** **Start later…** in the Transfers header picks a time,
say 23:00, for what's waiting to begin; anything you add before then waits
too ("Waiting · starts at 23:00"), and the header shows the time with
**Start now** and **Change…**. Transfers already running carry on. FTPtus
needs to be open at that time; if it was closed, the waiting transfers start
when you open it again.

**Uploading a name that's already there.** The app asks once per name:
*Replace*, *Keep both* (the upload becomes "Name (2)") or *Skip*, with *Do the
same for the other N* when several clash. For a folder, Replace means "upload
into it, replacing files with the same names".

**Transfers.** One row per download or upload, like a transfer queue: Name
(with ↓ or ↑), Status (*Downloading*, *Uploading*, *Waiting · next in line*,
*Moving to Media*, *Done*, *Paused*, *Couldn't finish · …*), a progress bar,
Size (*2.4 of 6.2 GB*), Speed, Time left and To. Each row's main action
(Pause, Resume, Try again, Open folder) appears as a small button at its end;
`Space` pauses or resumes. Select one or several and right-click for more,
including Details and Show on the server; Delete removes (an unfinished one
can be brought back with Undo for a few seconds). To choose what goes next, right-click a transfer and pick Move to top, Move up,
Move down or Move to bottom (`Ctrl+Home`, `Ctrl+Up`, `Ctrl+Down`, `Ctrl+End`),
or drag rows into a new order; waiting transfers start in that order.
**Pause all**, **Resume all**, **Try all again** and **Clear
finished** appear when they apply. **Details** updates live and shows where
it's coming from and going to, what to do if it couldn't finish, and the
technical log.

When something goes wrong, the row says what happened in plain words, and
Details says what to do next. For example, if your account on this computer
isn't allowed to write into the folder you're downloading to, the transfer
says *Couldn't save to that folder* and suggests choosing another one. If a
downloaded folder holds a file whose name the drive can't store (a Mac's
drive refuses names that aren't valid UTF-8), the rest of the folder is still
downloaded and the transfer ends as Done; Details names the files that were
left out (the first three, then "and N more") so you can rename them on the
server and download them again.

Some drives treat names that differ only in capitals ("ep.mkv" and "EP.mkv")
as one name: a Mac's drive, a share from a Windows computer, an exFAT, FAT or
NTFS drive. When a downloaded folder holds two such names, FTPtus notices
before it starts, saves the second as "ep (2).mkv", and Details lists what was
renamed. Drives that keep the names apart (ext4, btrfs and other Linux
filesystems) get both names exactly as on the server.

If an external drive is unplugged, downloads for it wait ("Waiting for Media
to be plugged in") instead of failing. Transfers for a server you're not
connected to wait until you connect to it. Closing the app while transfers are
running asks first ("Quit anyway?"). Logging out or `kill` pause them the same
way without waiting for an answer, even if that question is already on
screen. They come back as Paused next time, ready to Resume. If the connection
drops, the app reconnects once by itself and stays in the folder you were in.
Only one copy of the app runs at a time: starting it again brings the existing
window forward.

**Several servers.** Every server you set up is saved. Click the server's name
beside *FTPtus* in the header (or open ☰ › Servers) to switch to another, or
choose **Add a server…**. **Edit servers…** lets you rename one ("Home NAS"), change its
details or forget it (its saved password is forgotten too, unless another
saved server signs in as the same account). Switching never carries anything
over: the browser starts fresh, and transfers queued for the other server
wait until you switch back.

Settings live behind the sliders icon in the header (`Ctrl+,`), including
the details of the server in use (**Change…**) and **Appearance** (Follow the
desktop, Light or Dark, also under ☰ › Appearance).

## Why browsing is fast on a slow link

(This section is about SFTP. FTP and FTPS list a folder with one `MLSD` (or
`LIST`) on the connection that's already open, and measure folder sizes on a
second connection so browsing carries on meanwhile.)

Every SFTP round trip to a distant server is felt (~265 ms each in testing).
asyncssh's stock `readdir` waits a full round trip for each step (open, read,
read again to find the end, close), which is over a second per folder and
many seconds for a big one. The app keeps several reads in flight at once,
doubling them each round up to 64, and doesn't wait for the close: a
1,958-file folder went from 8.8 s to about 1.2 s, and a 50,000-entry one lists
in about 6 s. Up to four folders list at once, so a small folder you click
isn't held up behind a big one.

Folder sizes (measured as you tick) come from one remote `find` for all the
folders ticked together, which takes about a second whatever their shape;
over SFTP alone it would be two round trips per folder level.

The first listing after connecting is the other half. SSH needs ~7 round trips
to log in and SFTP needs 4 more just to start, so the start folder would take
4–5 s. Instead, the app lists it with a remote `find` over an SSH exec channel
*while* SFTP is starting up, which gets it on screen in about 2.5 s. If `find`
isn't available (or isn't GNU find) it lists over SFTP as normal. The folders
above the start folder in the tree are listed afterwards, one at a time and
only while you're not doing anything, so they never hold anything up.

## NTFS, exFAT and FAT destinations

lftp writes a segmented download at many offsets at once. On NTFS, exFAT and
FAT that forces the filesystem to zero-fill the gap before the write lands,
which makes a transfer sit at 0% indefinitely.

So when the destination's filesystem is `ntfs3`, `ntfs`, `fuseblk`, `exfat` or
`vfat` (read from `/proc/self/mountinfo`), the app downloads
into a private preparation folder on a Linux filesystem and moves the result
across when the job finishes, syncing it to the drive before removing the
prepared copy. The move is a separate, visible phase ("Moving to Media"), and
free space is checked on both sides before anything starts.

The preparation folder defaults to `~/.cache/ftptus/staging` and is
configurable in **Settings › Advanced**. Linux filesystems (ext4, btrfs, xfs…)
are written to directly, except folders that other users can write to (a
shared folder, or a drive mounted for everyone): those also go through the
preparation folder, so nobody else can redirect the files while lftp writes
them. The move itself never replaces anything: if a file with the same name
appeared meanwhile (on FAT, exFAT and NTFS, also one that differs only in
upper and lower case), both are kept: the newcomer gets a "Name (2)" name,
and the transfer's Details lists every item that was renamed. A folder is
only ever merged into one with exactly the same name.

A destination on a drive that is mounted read-only (on a Mac, any NTFS
drive) is refused before anything is downloaded: *This drive can only be
read*.

## Settings

| Setting | Default | What it does |
| --- | --- | --- |
| Transfers at the same time | 1 | How many downloads and uploads run at once |
| Notifications | on | A desktop notification when a transfer finishes or fails |
| Appearance | Follow the desktop | Light or dark colours, or the desktop's (also under ☰) |
| Connections per file (Advanced) | 16 | Downloads only: `pget -n N` / `mirror --use-pget-n=N` |
| Files at once inside a folder (Advanced) | 2 | `mirror --parallel=N`, downloading or uploading |
| Preparation folder (Advanced) | `~/.cache/ftptus/staging` | Must be on a Linux filesystem |
| Detailed logs (Advanced) | off | Adds `debug 3` to lftp's log |

Settings apply to transfers started, resumed or tried again after you change
them.

## How a transfer is run

Each download and each upload is one lftp process. Its commands are written to
lftp's standard input, never to a file and never on a command line, so a
password can't be read from `ps` or left on disk. The app sets everything it
relies on itself, so your `~/.lftprc` doesn't change its behaviour. For a
folder download over SFTP the commands look like this (with a password, `-u`
carries it, and `BatchMode` is left off so ssh can be given it):

```
set sftp:max-packets-in-flight 64
set net:connection-limit 0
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
mirror -c --parallel=2 --use-pget-n=16 --no-symlinks --no-perms "/srv/files/Season 1" "/home/user/Downloads/Season 1"
quit
```

A single file uses `pget -c -n 16 "<file>" -o "<local folder>/<name>"`.

Notes on the choices:

* **`-u "user,"` (an empty password) for key sign-in.** Given a user name and
  no password, lftp stops to ask for one, which fails with nobody at the
  keyboard ("GetPass() failed -- assume anonymous login"). The empty password
  tells lftp not to ask; ssh then signs in with the key.
* **`-u "anonymous,anonymous@"` for a guest FTP sign-in** (an FTP or FTPS
  server saved with no user name). The customary reply, the same one the
  browsing connection (Python's `ftplib`) sends, so both sign in alike; nothing is read from `~/.netrc`, and no password is
  asked for or kept.
* **A UTF-8 character set, always.** If the app was started without a UTF-8
  locale (`LANG=C`, `LC_ALL=C`, a Latin-1 locale or none at all), lftp is
  given one (`LC_CTYPE`, or `LC_ALL` when that is set): otherwise it turns
  FTP names like `Café.txt` into `Caf'e.txt` and asks the server for a file
  that isn't there. A UTF-8 desktop is left as it is.
* **Strict host keys.** The ssh options make the transfer engine check the
  same `~/.ssh/known_hosts` the browser uses, whatever `~/.ssh/config` says.
* **Short timeouts.** lftp's defaults wait 5 minutes on a dead connection and
  15 s to 5 min between retries; with these settings (and ssh's keepalive) a
  stalled or refused segment is retried within about a minute.
* **`pget:save-status 1s`.** lftp saves a segmented download's progress every
  10 s by default; every second means Pause or Quit loses almost nothing. The
  app also keeps a copy of the last good progress file, because lftp briefly
  replaces it with a placeholder whenever a download resumes.
* **lftp never outlives the app.** It runs in its own process group (Pause and
  Quit stop lftp and every `ssh` it opened in one go) under
  `setpriv --pdeathsig TERM`, so it stops even if the app is killed.
* **Each transfer belongs to its server.** A transfer remembers the server it
  was queued for. If you switch to another server, it waits ("Waiting for a
  connection to …") until you connect to its own server again; it is never
  started against a different one, and never with another server's password.
* **Unsafe names inside a downloaded folder** (line breaks, direction
  overrides, invalid UTF-8; see Security) are renamed once lftp finishes, and
  Details says what was renamed.

### Uploads

An upload sends a file or folder from this computer into the server folder
that's open (or the one you drop it on). The connection lines are the same as
a download's; then:

```
find -d 0 "/srv/files/holiday.mkv" && exit 7
echo "ftptus-upload:" "sending"
put "/home/user/holiday.mkv" -o "/srv/files/holiday.mkv" && echo "ftptus-upload:" "sent" && du -b "/srv/files/holiday.mkv"
```

* **Nothing on the server is replaced unless you choose Replace.** When a name
  is already there, the app asks: *Replace*, *Keep both* (the upload becomes
  "holiday (2).mkv") or *Skip*. A new upload checks again just before it
  starts and gives up rather than overwrite something that appeared
  meanwhile; a new folder is created with `mkdir`, which fails if the name is
  taken. Replace deletes the old file first; for a folder it uploads into the
  existing one (`mirror -R`), replacing files with the same names and leaving
  everything else there alone.
* **Resuming** continues a file with `put -c` and a folder with `mirror -R -c`,
  but only on a target the job created itself.
* **Checked on arrival.** After a file is sent its size on the server is
  checked (`du -b`), and the rest is sent again if it came up short; a folder
  gets a second `mirror -R -c` pass. The two `echo` lines mark when the
  target became the job's own and when `put` succeeded, so an upload that a
  watch folder takes away as soon as it arrives still counts as done. (Each
  is written as two words, so the copy of the script in the log never
  matches.)
* **FTPS uploads use TLS 1.2.** With TLS 1.3, lftp sometimes closes the data
  connection before reading the server's session tickets, and the reset that
  follows can make the server lose the end of a small file while still
  reporting success. Downloads are unaffected.
* **Speed.** lftp can't split one file's upload into segments, so a single
  file uploads on one connection; a folder sends several files at once
  (**Files at once inside a folder**).
* Links and special files are never uploaded, and a name with a control
  character or a direction override refuses the whole upload.

### FTP and FTPS transfers

The script is the same shape; the `sftp:` lines are left out and these come
before `open` instead (`ftps://` for implicit TLS, `ftp://` otherwise):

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
open -u "user,<password>" -p 21 ftp://ftp.example.com
```

* **FTPS is TLS everywhere or nothing.** Sign-in, listings and file data are
  encrypted, and a server without TLS is refused rather than used in the
  clear. Plain FTP (`ftp:ssl-allow no` instead of the `ssl` lines) never tries
  TLS, so it can't look secure when it isn't.
* **A certificate you chose to trust** (a self-signed one, say) is pinned by
  its SHA-1 fingerprint in lftp's per-certificate setting. That accepts exactly
  that certificate, even if its name or dates are wrong, and nothing else;
  lftp 4.9.3 only matches the upper-case, colon-separated SHA-1 form.
* **Servers that limit connections.** Many FTP servers allow only a few
  connections per address and refuse the rest with "421 Too many
  connections". lftp's own retry settings (15 s growing to 5 min, 1000 tries)
  left such downloads idle most of the time; with the settings above, refused
  segments give up after a few short tries and the connections the server
  allows finish the job. Against a server allowing 2 connections, 32 MiB at
  512 KiB/s per connection took 43–63 s instead of 122 s (4 connections:
  31–41 s; unlimited: unchanged). A server that refuses even the first
  connection fails the job after about a minute with a plain message.
* **Passive mode stays on.** lftp would otherwise switch to active mode on its
  own after some aborted segments, which can't work from behind a router.
* **The server's passive address is ignored.** Data connections always go to
  the server you connected to, never to an address the server names, so a
  hostile server can't use your computer to reach other machines.

## Security

File and folder names are chosen by whoever put the files on the server
(not you), so they are treated as untrusted:

* Names that could break out of an lftp command (line breaks and other control
  characters), path tricks (`..`, `/`), names that aren't valid UTF-8, and
  names with Unicode direction overrides (which make `invoice‮gpj.exe` display
  as `invoiceexe.jpg`) are never listed, downloaded or uploaded. Inside a
  downloaded folder, where lftp writes what the server sends, such names are
  renamed (the bad characters become `_`) before the folder is handed over.
* Symbolic links inside downloaded folders are not created on your computer,
  and the app never follows one when it measures, protects or moves files.
  Links are never uploaded either.
* Names are always shown as plain text, never as formatted text.
* Nothing is overwritten without your say: downloads pick a free name if one is
  taken (checked again when the download starts and when it's moved), and
  uploads ask before replacing anything on the server.
* lftp's transfer log and command history are switched off; the app's own logs
  never contain the password. Logs are capped in size.
* The preparation folder and the app's settings, state and log folders are
  private to you (`0700`), settings and the transfer list are written
  atomically, and a damaged file is kept as `*.bad` instead of being
  overwritten.

And for the connection itself:

* The server address may contain only the characters a host name or IP address
  can, so a crafted address can't smuggle commands into lftp.
* SFTP host keys are checked strictly against `~/.ssh/known_hosts`, by the
  browser and by every lftp transfer.
* FTPS checks the certificate before the user name and password are sent, and
  never falls back to plain FTP if the server doesn't offer TLS. File data is
  encrypted too (`PROT P`), reusing the control connection's TLS session as
  strict servers require.
* Plain FTP is only used when chosen, and the app says it isn't encrypted (in
  setup, in Settings and under the window title).
* A transfer only ever runs against the server it was queued for, with that
  server's password.

See [SECURITY.md](../SECURITY.md) to report a problem.

## Progress reporting

The remote size is measured up front (an SFTP stat for a file, a walk for a
folder), then bytes on disk are polled every second, partially written files
included. Because lftp writes segments at many offsets at once, a file's
*length* reaches its final value almost immediately, so the app reads
*allocated blocks* (`st_blocks * 512`, clamped to the length) instead, which is
what actually grows with real data. Speed is a smoothed rate and the time left
comes from that. For an upload, the app reads how far lftp has read the file
(or, for a folder, how much it has read in total) from `/proc`, minus what is
still waiting unsent in the connection, so the bar follows what the server has
actually received. The connection count in Details is, for SFTP, the number of
`ssh` processes lftp has running and, for FTP and FTPS, lftp's established
connections to the server's port; both are read from `/proc`.

## Where things live

| Path | What |
| --- | --- |
| `~/.config/ftptus/settings.json` | Settings, saved servers (no passwords) and recent folders |
| `~/.config/ftptus/trusted_certificates.json` | FTPS certificates you chose to trust |
| `~/.local/state/ftptus/queue.json` | The transfers list, so it survives a restart |
| `~/.local/state/ftptus/logs/<job>.log` | Each transfer's lftp output (Details) |
| `*.bad` next to either file | A damaged settings or list file, kept for you to look at |
| `~/.cache/ftptus/staging/` | Default preparation folder |

These follow `XDG_CONFIG_HOME`, `XDG_STATE_HOME` and `XDG_CACHE_HOME`. Set
`FTPTUS_HOME` to move all of the app's own files somewhere else, for
a portable copy or a test run; unlike changing `XDG_CONFIG_HOME`, it leaves
KDE's theme settings visible, so the app still looks the way it normally does.

## Tests

Unit tests (offline, hermetic, standard library only; they also run during the
package build):

```bash
python -m unittest discover -s tests/unit -t .
```

Some of them talk to real servers that the tests start on 127.0.0.1:

* `test_ftp_live.py` (the browsing connection and certificate trust) and
  `test_lftp_ftp_live.py` / `test_lftp_upload_live.py` (the real lftp,
  downloading and uploading) use local FTP, FTPS and implicit-FTPS servers
  when `python-pyftpdlib` and `python-pyopenssl` are installed;
* `test_sftp_live.py` runs an SSH server inside the test (asyncssh) to check
  the real SFTP browsing code: sign-in, host keys, listings, hostile names,
  lost connections;
* `test_lftp_upload_live.py` also starts `sshd` as you on 127.0.0.1, with
  throwaway keys and settings, for SFTP uploads.

Each skips itself if what it needs isn't there. `tests/ftp_e2e.py` drives the
real window against the FTP servers: it trusts a self-signed certificate,
browses, and downloads and uploads files and folders over each kind, checking
every byte.

Interface previews render every component in every state, in Breeze Dark and
Light, offscreen and with made-up drives and data:

```bash
for f in tests/previews/*.py; do python3 "$f"; done
```

`tests/smoke_gui.py` checks the main journeys on your real Wayland session
(offline, one window opens briefly).

The same tests run on a Mac too, for the port. Tests of Linux's own
interfaces (`/proc`, the mount table, `secret-tool`, `notify-send`, the
desktop trash, Linux wording) skip themselves there, and `test_macos*.py`
tests what stands in for them; tests that need names that aren't UTF-8, or
two names that differ only in case, skip on a disk that can't store them.

`tests/acceptance.py` runs the live acceptance tests against the server and
**downloads real data**; see `python3 tests/acceptance.py --help`.

Before publishing, `python3 tools/privacy_check.py --history` checks every
commit for personal details (see [CONTRIBUTING.md](../CONTRIBUTING.md)).

## macOS (preview)

A Mac version is being tested. It isn't released yet: there is nothing to
download, and how to install it will be written here once it is ready. It
will be an unofficial app, not from the App Store. Apart from what this
section says, it works as the rest of this guide describes. What already works the Mac way:

* **Passwords in the Keychain.** *Remember on this computer* keeps the
  password in the macOS Keychain (one item per account, named "FTPtus"),
  with the same checks as on Linux. As the app isn't signed by Apple, the
  Keychain may ask again whether FTPtus may use the password after each
  update.
* **Notifications** appear as ordinary macOS notifications.
* **The menu bar.** The **FTPtus** menu has About FTPtus, **Settings…**
  (`⌘,`) and **Quit FTPtus** (`⌘Q`): the same entries as the ☰ menu, which
  stays in the window. **Go** has **Back** (`⌘[`) and **Up one folder**
  (`⌘↑`), as in the Finder, for the pane you're in or the one you used
  last; while you're in Transfers they're off, because there `⌘↑` moves a
  transfer up the list. **Window** has Minimize (`⌘M`) and Zoom.
* **Shortcuts.** Where this guide says `Ctrl`, the Mac uses `⌘`: `⌘D`
  downloads, `⌘U` uploads, `⌘L` types a path, and so on. A few keys are
  the Finder's instead:
  * **Show hidden files** is `⇧⌘.` (`⌘H` hides the app on a Mac).
  * **Move to trash** is `⌘⌫` as well as `Delete` (on most Mac keyboards
    that's `Fn+⌫`), and **delete for good** is `⌥⌘⌫` as well as
    `Shift+Delete`. `⌘⌫` also deletes on the server and removes a
    transfer from the list. They act in the lists only: in a text box
    `⌘⌫` deletes text.
  * **Back** and **Up one folder** are `⌘[` and `⌘↑` (the Go menu); the
    tooltips name those.
* **Quitting and logging out.** `⌘Q`, Quit in the Dock and closing the
  window all ask "Quit anyway?" while transfers are running, as on Linux,
  and *Keep going* cancels the quit. Logging out, restarting or shutting
  down pauses them without asking, as logging out does on Linux.
* **Folder permissions.** macOS asks before an app may use Downloads, the
  Desktop, Documents or an external drive. If it said no, FTPtus says so
  and how to fix it: allow FTPtus in **System Settings › Privacy & Security
  › Files and Folders**, then try again.
* **Names a Mac drive can't store.** Mac drives refuse file names that
  aren't valid UTF-8. Such a name inside a downloaded folder is left out and
  named in Details (see [Using it](#using-it)); everything else arrives.
* **External drives.** exFAT and FAT drives work as on Linux: downloads
  are put together on the Mac's own disk, then moved across (see
  [NTFS, exFAT and FAT destinations](#ntfs-exfat-and-fat-destinations)).
  A Mac can open drives formatted for Windows (NTFS) but can't save to
  them, so a download there stops at once and says so.
* **Network shares.** A download to a share (SMB, NFS, AFP, WebDAV) is
  put together in the preparation folder on the Mac's own disk at full
  speed, then copied to the share in one pass ("Moving to …"): lftp's many
  parallel writes are very slow over the Mac's SMB client. The
  preparation folder needs room for the download while it's prepared. The
  window measures a download into a share on a separate thread, so a slow
  share never freezes it.
* **Capitals.** A Mac's drive treats "ep.mkv" and "EP.mkv" (and "é" written
  two ways) as one name. A folder holding both gets "ep (2).mkv" for the
  second, and Details says so (see [Using it](#using-it)).
* **lftp.** The app will carry its own copy of lftp. Run from the source,
  FTPtus needs lftp from [Homebrew](https://brew.sh) (`brew install lftp`);
  if it's missing, the app says which command to run. `ssh` comes with
  macOS.
* **The look.** FTPtus follows the Mac's light or dark appearance (or the
  one you choose), with KDE's Breeze icons, which come with the app. Menus,
  dialogs and notifications are the Mac's own.
* **Behind the scenes.** macOS has no `setpriv`, so a small helper process
  stops lftp if the app quits or is killed. A file moved from the preparation
  folder to a drive is flushed with `F_FULLFSYNC` before the prepared copy
  is removed. Upload progress is read through macOS's own process
  information instead of `/proc`. FTPS uploads keep to TLS 1.2 there too, through an OpenSSL
  setting, because Homebrew's lftp is built with OpenSSL.

The app's own files live in `~/Library/Application Support/FTPtus`
(`settings.json`, `trusted_certificates.json`, and `state/` for the
transfers list and logs) and `~/Library/Caches/FTPtus` (the preparation
folder). `FTPTUS_HOME` works as on Linux.

Still being tested: real external drives (exFAT and FAT work on disk
images; a USB stick and an NTFS drive haven't been tried yet) and the app
itself. The developers' plan and progress log are in [macos-port.md](macos-port.md).

## Not in this version

Folder sync, recurring schedules, a tray icon.

There will be no Windows version.

## Licence

MIT. See [LICENSE](../LICENSE).
