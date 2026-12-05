<div align="center">

<img src="data/icons/hicolor/scalable/apps/ftptus.svg" width="104" alt="">

# FTPtus

### One file, sixteen lanes.

A friendly file transfer client for **SFTP, FTPS and FTP**.<br>
Your computer and the server side by side: tick what you want, and big files
come down over many connections at once.

![Linux: KDE · Qt 6](https://img.shields.io/badge/Linux-KDE%20·%20Qt%206-1f78ad?style=flat-square)
![macOS: preview](https://img.shields.io/badge/macOS-preview-59636e?style=flat-square)
![SFTP · FTPS · FTP](https://img.shields.io/badge/SFTP%20·%20FTPS%20·%20FTP-4cb8ee?style=flat-square)
![Licence: MIT](https://img.shields.io/badge/licence-MIT-59636e?style=flat-square)

[Install](#install) · [Guide](docs/guide.md) · [How it's measured](#the-numbers) · [What's new](CHANGELOG.md)

</div>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/hero-dark.svg">
  <img src="docs/images/hero-light.svg" width="100%" alt="Pieces of one file travel from the server to this computer over sixteen connections at once">
</picture>

## Why it exists

Your internet can be fast and one download can still crawl. A distant
server, or one that rations each connection, can hold a **single
connection** back, however much room your line has.

Download managers solved this long ago: fetch parts of the file side by side.
FTPtus brings that to an everyday two-pane file client. Every download is
split into up to 16 parts, fetched at once by
[lftp](https://lftp.yar.ru/), and written straight into one file. You don't
need a terminal or any settings.

<a id="the-numbers"></a>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/race-dark.svg">
  <img src="docs/images/race-light.svg" width="100%" alt="Measured: the same 64 MiB file over 1 connection and over 4, 8 and 16 segments, when the server allows each connection 2 MiB/s">
</picture>

> [!NOTE]
> **When it won't help.** If one connection already fills your line,
> splitting gains nothing. In the same test with no limit per connection,
> one connection took 2.11 s and 16 segments took 2.12 s. FTPtus can't
> make your internet faster. It stops one slow connection from holding you
> back. To run the test yourself from a checkout:
> `python3 tools/readme_benchmark.py` (it needs pyftpdlib).

## Take a look

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/screenshot-dark.png">
  <img src="docs/images/screenshot-light.png" alt="FTPtus: this computer on the left, the server on the right, transfers below">
</picture>
<p align="center"><sub>The real window, with made-up files and numbers.</sub></p>

## What you get

<table>
<tr>
<td width="50%" valign="top">

### ⚡ Many lanes per file
16 segments per file, and two files at once inside a folder. Both can be
changed in Settings (1–64 and 1–16).

</td>
<td width="50%" valign="top">

### ↔️ Two panes, both ways
This computer on the left, the server on the right. Tick and press
Download or Upload, or drag either way.

</td>
</tr>
<tr>
<td valign="top">

### 🛟 Nothing replaced by surprise
A download that meets a file of the same name is saved as "Name (2)".
An upload asks: **Replace**, **Keep both** or **Skip**.

</td>
<td valign="top">

### ⏯️ Stop now, carry on later
Pause, reorder, try again, or undo a removal. Interrupted transfers carry
on from where they stopped, even after a restart.

</td>
</tr>
<tr>
<td valign="top">

### 🌙 Start later
Pick a time, such as tonight at 23:00, and the waiting transfers start
then. FTPtus has to be open at that time.

</td>
<td valign="top">

### 💾 External drives
NTFS, exFAT and FAT drives work too. If a drive is unplugged, its
transfers wait for it. A read-only drive is refused before anything starts.

</td>
</tr>
<tr>
<td valign="top">

### 🔐 Careful with your keys
Your SSH key is tried first. A password is kept in your keyring only if
you tick **Remember**, and it never goes on a command line.

</td>
<td valign="top">

### 🗂️ Manage both sides
New folder, rename and delete, here and on the server. On this computer,
deleting goes to the trash.

</td>
</tr>
<tr>
<td valign="top">

### 📏 Sizes before you start
Folder sizes are measured as you tick, and free space is checked before
a download begins.

</td>
<td valign="top">

### 💬 Plain words
Errors say what happened and what to do next. The technical log is one
click away when you want it.

</td>
</tr>
</table>

## The questions it asks

<table>
<tr>
<td width="50%" valign="top" align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/gallery-setup-dark.png">
  <img src="docs/images/gallery-setup-light.png" alt="The setup screen">
</picture>
<br><sub><b>Setup.</b> A short welcome, then the connection details. Pasting an address such as <code>sftp://user@sftp.example.com</code> fills them in.</sub>
</td>
<td width="50%" valign="top" align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/gallery-trust-dark.png">
  <img src="docs/images/gallery-trust-light.png" alt="Confirming a server's fingerprint the first time">
</picture>
<br><sub><b>First connection.</b> You confirm it's really your server. From then on, a changed key is caught.</sub>
</td>
</tr>
<tr>
<td valign="top" align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/gallery-clash-dark.png">
  <img src="docs/images/gallery-clash-light.png" alt="The name-clash question: Skip, Keep both or Replace">
</picture>
<br><sub><b>Same name on the server.</b> Sizes and dates side by side, then your call.</sub>
</td>
<td valign="top" align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/gallery-later-dark.png">
  <img src="docs/images/gallery-later-light.png" alt="Start later: pick a time">
</picture>
<br><sub><b>Start later.</b> Queue things up now, and they start at the time you pick.</sub>
</td>
</tr>
</table>

## How a download runs

```mermaid
flowchart LR
    A["Tick files"] --> B{"Room on the drive?<br>Safe names?"}
    B -- no --> X["Stops and<br>says why"]
    B -- yes --> C["lftp fetches up to<br>16 parts at once"]
    C --> F["✅ In your folder"]
    C -. "NTFS, exFAT or FAT drive<br>(or a Mac network share)" .-> E["Prepared on this computer's<br>own disk, then moved"]
    E -.-> F
```

FTPtus browses the server itself. Each transfer is run by lftp, with every
setting chosen for you. The [guide](docs/guide.md#how-a-transfer-is-run)
shows the exact script it runs.

## Is it safe?

- **Server identity is checked.** SSH host keys are checked strictly, for
  browsing and for transfers alike. An FTPS certificate that no authority
  vouches for is shown to you before it's used.
- **Passwords stay off command lines** and out of FTPtus's own files.
- **Names on the server are treated as untrusted.** Names that could escape
  the folder, or hide what they are, are refused.
- **Plain FTP is clearly marked** as not encrypted, in setup and beside the
  server's name.

More in the guide's [Security](docs/guide.md#security) section. To report a
problem, see [SECURITY.md](SECURITY.md).

## Install

On **Arch Linux** or **CachyOS**, build the package from this repository:

```bash
sudo pacman -S --needed base-devel git pacman-contrib python-build python-installer python-setuptools python-wheel
```

```bash
git clone https://github.com/mytus1/ftptus && cd ftptus/packaging/arch && ./build.sh --install
```

Then open **FTPtus** from your app launcher. Everything it needs comes from
the official repositories. See the [guide](docs/guide.md#install) for the
optional extras (keyring, notifications).

**macOS:** a draft app runs on Apple Silicon Macs. It isn't signed by Apple
and isn't ready to download yet. See [macOS (preview)](docs/guide.md#macos-preview).
**Windows:** not planned.

## What it doesn't do (yet)

No speed limit, no checksum check of downloads (uploads are checked by
size), and no proxy support. The [guide](docs/guide.md) has the details.

## More

**[Guide](docs/guide.md)** · [Security](SECURITY.md) · [Design](DESIGN.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [MIT licence](LICENSE)
