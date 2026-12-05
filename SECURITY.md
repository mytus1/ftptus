# Security

FTPtus handles server passwords, SSH keys and files from servers you may not
control, so security reports are very welcome.

## Reporting a problem

Please report security problems privately, not in a public issue: use
**Report a vulnerability** on the project's GitHub page
(<https://github.com/mytus1/ftptus/security/advisories/new>).
Say what you found, how to reproduce it, and which version you used
("About FTPtus" in the ☰ menu shows it, as does `ftptus --version`). You
should get an answer within a week.

Bugs that aren't security problems go in the
[issue tracker](https://github.com/mytus1/ftptus/issues).

## What FTPtus protects against

The guide's [Security section](docs/guide.md#security) describes the design
in detail. In short:

- **Passwords never appear on a command line**, where other users could
  read them with `ps`. lftp gets its commands, password included, on its
  standard input, and those commands are never written to disk.
- **Passwords are saved only when you ask.** A password is kept only when
  you tick **Remember on this computer**, and only in the desktop's
  password store: KWallet or another Secret Service keyring, through
  `secret-tool` (from `libsecret`), with the password on its standard input.
  Without `libsecret` and a running keyring, nothing is saved and you're
  asked each time you connect. The macOS preview uses the Keychain. The
  settings file never holds a password.
- **Servers are not trusted.** File and folder names from a server can be
  anything a filesystem allows, so names with control characters, Unicode
  direction overrides, `..` or `/` are refused before they reach a file
  name or an lftp script, and names are always shown as plain text.
  Downloads never overwrite a file that is already there, and uploads ask
  before replacing anything on the server.
- **Server identity is checked.** SFTP uses your `~/.ssh/known_hosts`, both
  when browsing and in every transfer; confirming a new server the first
  time adds a line there. FTPS asks once about a certificate that no
  certificate authority vouches for, then accepts exactly that certificate.
  If the server later sends a different one, you're asked again ("This
  server's certificate has changed"), and it is used only if you trust it.
  Plain FTP is clearly marked as not encrypted.
- **Commands on the server are limited.** Over SFTP the app runs `find` on
  the server to list the first folder quickly and to measure folder sizes.
  The paths it sends are quoted, or passed on the command's input, so a
  name can't become a command. FTP and FTPS never run commands.
- **Local files are private.** Settings, logs and the preparation folder
  are readable by your user only, and the logs never contain the password.

## Supported versions

Only the latest release gets security fixes.
