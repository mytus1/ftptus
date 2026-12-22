<div align="center">

<img src="data/icons/hicolor/scalable/apps/ftptus.svg" width="104" alt="">

# FTPtus

### One file, sixteen lanes.

A friendly file transfer client for **SFTP, FTPS and FTP**.<br>
Your computer and the server side by side: tick what you want, and big
downloads come over many connections at once.

![Linux: KDE · Qt 6](https://img.shields.io/badge/Linux-KDE%20·%20Qt%206-1f78ad?style=flat-square)
![macOS: Apple Silicon](https://img.shields.io/badge/macOS-Apple%20Silicon-1f78ad?style=flat-square)
![Latest release](https://img.shields.io/github/v/release/mytus1/ftptus?style=flat-square&label=release&color=4cb8ee)
![SFTP · FTPS · FTP](https://img.shields.io/badge/SFTP%20·%20FTPS%20·%20FTP-4cb8ee?style=flat-square)
![Licence: MIT](https://img.shields.io/badge/licence-MIT-59636e?style=flat-square)

[Download](https://github.com/mytus1/ftptus/releases/latest) · [Install](#install) · [Guide](docs/guide.md) · [How fast is it?](#how-fast-is-it) · [What's new](CHANGELOG.md)

</div>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/hero-dark.svg">
  <img src="docs/images/hero-light.svg" width="100%" alt="Pieces of one file travel from the server to this computer over sixteen connections at once">
</picture>

> **Development branch** · These screenshots and instructions cover the
> desktop review. [Resume development](docs/review.md#resume-here) or see
> the [published 1.1.1 guide](https://github.com/mytus1/ftptus/blob/v1.1.1/docs/guide.md).

## Why it exists

Your internet can be fast and one download can still crawl. A distant
server, or one that rations each connection, can hold a **single
connection** back, however much room your line has.

Download managers solved this long ago: fetch parts of the file side by side.
FTPtus brings that to an everyday two-pane file client. Every download is
split into up to 16 parts, fetched over 16 connections at once by
[lftp](https://lftp.yar.ru/), and put back together as one file. Once it's
installed, you don't type commands or tune settings.

## How fast is it?

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/race-dark.svg">
  <img src="docs/images/race-light.svg" width="100%" alt="Measured: the same 64 MiB file took 32.2 seconds over 1 connection, 8.2 over 4, 4.1 over 8 and 2.1 over 16, with a test server allowing each connection 2 MiB/s">
</picture>

Measured on one Linux PC over plain FTP, against a test server that lets each
connection send only 2 MiB/s. That limit is made up. It shows what splitting
does when each connection is held back, not the speed you'll get.

> [!NOTE]
> **When it won't help.** If one connection already fills your line,
> splitting gains nothing: with no limit per connection, a 512 MiB file took
> 0.35 s over one connection and 0.35 s over 16. Some servers allow only a
> few connections each; for those, lower **Connections per file** in
> Settings. FTPtus can't make your internet faster. It stops one slow
> connection from holding you back.
>
> To run the test yourself from a checkout: `python3 tools/readme_benchmark.py`
> (it needs pyftpdlib).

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

### ⚡ 16 connections per download
And two files at once inside a folder. Both can be changed in Settings
(1–64 and 1–16). Uploads send each file over one connection.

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
on from where they stopped. After a restart they come back paused: press
Resume. Open a folder's row to see how far each file in it has got.

</td>
</tr>
<tr>
<td valign="top">

### 🌙 Start later
Pick a time, such as tonight at 23:00, and the waiting transfers start
then. FTPtus has to be open at that time.

</td>
<td valign="top">

### 💾 External drives and shares
NTFS, exFAT and FAT drives work too. If a drive is unplugged, its
transfers wait for it. A read-only drive is refused before anything starts.
On Linux, a share you opened in Dolphin (`smb://`) works too. FTPtus checks local
free space during downloads and keeps partial files if space runs low.

</td>
</tr>
<tr>
<td valign="top">

### 🔐 Careful with your keys
With SFTP, your SSH key is tried first. A password is kept in your
keyring (the Keychain on a Mac) only if you tick **Remember on this computer**, and it never goes
on a command line.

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
Folder sizes are measured as you tick. When the size is known, free
space is checked before a download begins.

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
    A["Tick files"] --> B{"Room on<br>the drive?"}
    B -- no --> X["Says so before<br>anything starts"]
    B -- yes --> C["lftp fetches up to 16 parts<br>over 16 connections"]
    C --> F["✅ In your folder"]
    C -.->|"NTFS, exFAT or FAT drive<br>(or a Mac network share)"| E["Prepared on this computer's<br>own disk, then moved"]
    E -.-> F
```

FTPtus browses the server itself. Each transfer is run by lftp, with every
setting chosen for you. The [guide](docs/guide.md#how-a-transfer-is-run)
shows the exact script it runs.

## Is it safe?

- **Server identity is checked.** The first time, you confirm the server is
  the right one; after that, a change is caught, when browsing and when
  transferring. An FTPS certificate that no trusted authority vouches for is
  shown to you before it's used.
- **Passwords stay off command lines** and out of FTPtus's own files.
- **Names on the server are treated as untrusted.** Names that could escape
  the folder, or hide what they are, are never shown. Inside a downloaded
  folder, they are renamed.
- **Plain FTP is clearly marked** as unencrypted in setup and beside the
  connection status.

More in the guide's [Security](docs/guide.md#security) section. To report a
problem, see [SECURITY.md](SECURITY.md).

## Install

Download **FTPtus 1.1.1** for Linux or macOS from the
[Releases page](https://github.com/mytus1/ftptus/releases/latest).

**Arch Linux or CachyOS:** download `ftptus-1.1.1.1-1-any.pkg.tar.zst`, then
install it (here from your Downloads folder):

```bash
sudo pacman -U ~/Downloads/ftptus-1.1.1.1-1-any.pkg.tar.zst
```

Open **FTPtus** from your app launcher. Everything it needs comes from the
official repositories. The [guide](docs/guide.md#install) lists the
optional extras (keyring, notifications, Dolphin shares) and how to build
the package yourself from this repository.

**macOS** on Apple Silicon requires macOS 15 or newer for the bundled lftp.
On macOS 14, install a compatible local lftp. Download
`FTPtus-1.1.1-macOS-arm64.zip`, double-click it and move **FTPtus** to
Applications. It isn't from the App Store or signed by Apple, so macOS
refuses it the first time: go to **System Settings › Privacy & Security**
and click **Open Anyway**. The guide's [macOS section](docs/guide.md#macos)
has the details.

**Windows:** not planned.

## What it doesn't do (yet)

No speed limit, no checksum check of downloads (uploads are checked by
size), and no proxy support. The [guide](docs/guide.md) has the details.

## More

**[Guide](docs/guide.md)** · [Security](SECURITY.md) · [Design](DESIGN.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [MIT licence](LICENSE)
