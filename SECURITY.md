# Security

FTPtus handles server passwords, SSH keys and files from servers you may not
control, so security reports are very welcome.

## Reporting a problem

Please report security problems privately, not in a public issue: use
**Report a vulnerability** on the project's GitHub page
(<https://github.com/mytus1/ftptus/security/advisories/new>).
Say what you found, how to reproduce it, and which version you used
("About FTPtus" in the menu shows it). You should get an answer within a week.

Bugs that aren't security problems go in the
[issue tracker](https://github.com/mytus1/ftptus/issues).

## What FTPtus protects against

The guide's [Security section](docs/guide.md#security) describes the design in detail.
In short:

- **Passwords never appear on a command line**, where other users could read
  them with `ps`. lftp gets its commands, password included, on its standard
  input; saved passwords live in the desktop's password store (KWallet or the
  Secret Service; the Keychain in the macOS preview), never in the settings
  file.
- **Servers are not trusted.** File and folder names from a server can be
  anything a filesystem allows, so names with control characters, Unicode direction
  overrides, `..` or `/` are refused before they reach a file name or an lftp
  script, and names are always shown as plain text. Downloads never overwrite
  a file that is already there.
- **Server identity is checked.** SFTP uses your `~/.ssh/known_hosts`; FTPS
  asks once about a certificate it can't verify, then pins exactly that
  certificate and refuses a changed one. Plain FTP is clearly marked as not
  encrypted.
- **Local files are private.** Settings, logs, scripts and the staging folder
  are readable by your user only.

## Supported versions

Only the latest release gets security fixes.
