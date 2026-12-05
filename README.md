<div align="center">

<img src="data/icons/hicolor/scalable/apps/ftptus.svg" width="96" alt="">

# FTPtus

**A lean, open-source file transfer client that maxes out your line.**<br>
SFTP, FTPS and FTP with a modern, friendly window: your computer and the server side by side. Tick, transfer, done.

![Linux](https://img.shields.io/badge/Linux-KDE%20·%20Qt%206-1f78ad?style=flat-square)
![Version](https://img.shields.io/badge/version-1.4.3-4cb8ee?style=flat-square)
![Licence](https://img.shields.io/badge/licence-MIT-59636e?style=flat-square)

[Install](#install) · [Guide](docs/guide.md) · [What's new](CHANGELOG.md)

</div>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/screenshot-dark.png">
  <img src="docs/images/screenshot-light.png" alt="FTPtus with this computer on the left, the server on the right and transfers below">
</picture>

## Why it exists

A server on the other side of the world can't fill your line over one
connection: the round trip is the limit, not the bandwidth. FTPtus splits
every download into 16 parts and fetches them all at once, so big files
arrive as fast as your connection allows, without a terminal.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/segments-dark.svg">
  <img src="docs/images/segments-light.svg" alt="In the same few seconds, one connection fetches 13% of a file while FTPtus's 16 parallel segments fetch 84%">
</picture>

## What you get

<table>
<tr>
<td width="50%" valign="top">

**Full line speed**<br>
16 connections per file, and two files at once inside a folder.

</td>
<td width="50%" valign="top">

**Two panes, drag and drop**<br>
This computer on the left, the server on the right. Drag either way.

</td>
</tr>
<tr>
<td valign="top">

**Uploads that ask first**<br>
Nothing on the server is replaced unless you choose Replace.

</td>
<td valign="top">

**Files managed on both sides**<br>
New folder, rename and delete. On this computer, deleting goes to the trash.

</td>
</tr>
<tr>
<td valign="top">

**A queue you control**<br>
Pause, resume, reorder, or pick a time to start, such as overnight.

</td>
<td valign="top">

**External drives just work**<br>
NTFS, exFAT and FAT drives too, and it waits if one is unplugged.

</td>
</tr>
<tr>
<td valign="top">

**Saved servers**<br>
Switch from the header. Passwords stay in your keyring, never in a file.

</td>
<td valign="top">

**Plain words, light or dark**<br>
No jargon on screen. Follows your desktop's theme, or choose.

</td>
</tr>
</table>

**How it works:** you browse the server inside FTPtus, and each transfer is
run by [lftp](https://lftp.yar.ru/), a proven transfer program, with every
setting chosen for you. The [guide](docs/guide.md#how-a-transfer-is-run) shows
exactly what it runs.

## Is it safe?

It's built to be careful. Passwords never go on a command line or into the
settings file. Names of files on the server are treated as untrusted.
SSH host keys and FTPS certificates are checked, and nothing on either side
is overwritten without asking. See the guide's
[Security section](docs/guide.md#security), and [SECURITY.md](SECURITY.md)
to report a problem.

## Install

On Arch Linux or CachyOS:

```bash
sudo pacman -S --needed base-devel python-build python-installer \
    python-setuptools python-wheel
git clone https://github.com/mytus1/ftptus
cd ftptus/packaging/arch && ./build.sh --install
```

Then open **FTPtus** from your app launcher. Everything it needs comes from
the official repositories.

**macOS: coming.** A Mac version is being tested as a preview. It isn't
ready to download yet.

## More

**[Guide](docs/guide.md)** · [Security](SECURITY.md) · [Design](DESIGN.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [MIT licence](LICENSE)
