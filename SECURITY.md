# Security

FTPtus handles server passwords, SSH keys and files from servers you may not
control, so security reports are very welcome.

## Reporting a problem

GitHub private vulnerability reporting is currently disabled for this
repository. To request a private contact, open a
[GitHub issue](https://github.com/mytus1/ftptus/issues/new) with only
the request for a private channel. Keep technical details, credentials,
logs and personal information out of public issues.

Once a private channel is agreed, include the version, platform and
steps to reproduce with fictional data. For a development build include
the source commit if known. The [first review builds](docs/review.md#build-history)
share the published version number.

Bugs that aren't security problems go in the
[issue tracker](https://github.com/mytus1/ftptus/issues).

## What FTPtus protects against

The guide's [Security section](docs/guide.md#security) describes the design
in detail. In short:

- **Passwords never appear on a command line**, where other users could
  read them with `ps`. lftp gets its commands, password included, on its
  standard input, and those commands are never written to disk.
- **Remember on this computer** starts unchecked on the review branch.
  Published 1.1.1 selects it by default when a password store is available.
  FTPtus saves a password only after successful sign-in with the option
  selected. Linux uses a Secret Service keyring through `secret-tool`.
  macOS uses the Keychain. Saved passwords remain available after updating.
  The settings file never holds a password.
- **Servers are not trusted.** File and folder names from a server can be
  anything a filesystem allows, so names with control characters, Unicode
  direction overrides, `..` or `/` are never listed, put in an lftp
  script, downloaded or uploaded. Inside a downloaded folder, where lftp
  writes what the server sends, such names are renamed (the bad characters
  become `_`) once the folder has downloaded. Names are always shown as
  plain text.
  Downloads never overwrite a file that is already there, and uploads ask
  before replacing anything on the server.
- **Server identity is checked.** SFTP uses your `~/.ssh/known_hosts`, both
  when browsing and in every transfer; confirming a new server the first
  time adds the one key you were shown there. FTPS accepts a certificate without
  asking only when a certificate authority vouches for it and it matches
  the server's name. Any other (self-signed, expired, issued for another
  name) is used only if you trust that exact certificate.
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
