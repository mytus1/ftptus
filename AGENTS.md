# Working on FTPtus

Start with the [desktop review](docs/review.md#resume-here) for the
release status and next checks. [Contributing](CONTRIBUTING.md)
covers setup, tests and packaging. Keep the handoff current by replacing
stale instructions there. Git preserves the session history.

## Before editing

- Check `git status -sb` and `git log -3 --oneline --decorate`. Preserve
  unrelated files and local changes. Work on `main`, the only branch,
  unless the user asks for another.
- Use the [maintainer setup](CONTRIBUTING.md#maintainer-setup) in a new
  clone. Never bypass the privacy hooks. Use fictional data in code,
  screenshots, tests and commit messages. For a privacy removal, add the
  term to the local exclusion list first. Check history and flag any
  published copies to the maintainer without repeating the term.
- Use temporary test homes and loopback servers. Get explicit permission
  before accessing personal files, drives, processes, logs, configuration
  or live servers. Limit any live test to the agreed server and files.
  Confirm before installing tools or changing system settings.
- Keep passwords off command lines, out of logs and out of settings.
  Pass lftp scripts on standard input. Leave personal lftp and SSH
  configuration alone. Adding a server key requires user confirmation.
  Validate names with `ftptus/validation.py` and render them as plain text.
  Preserve existing files and partial transfers across retries and restarts.

## Where to work

| Area | Files under `ftptus/` |
| --- | --- |
| Startup, single instance, settings and paths | `__main__.py`, `config.py`, `paths.py` |
| Window, setup, server selection and sign-in | `ui/main_window.py`, `ui/onboarding.py`, `ui/servers_dialog.py` |
| Browsing and trust | `sftp.py`, `ftp.py`, `hostkey.py`, `certs.py`, `credentials.py` |
| Panes and transfer actions | `ui/local_pane.py`, `ui/browser.py`, `ui/download_bar.py`, `ui/conflict_dialog.py` |
| Queue, recovery and progress | `jobs.py`, `lftp.py`, `progress.py`, `logfilter.py`, `ui/downloads_panel.py`, `ui/details_dialog.py` |
| Files, drives and shares | `localfs.py`, `naming.py`, `fsinfo.py`, `places.py`, `kiofuse.py` |
| Desktop integration | `notify.py`, `notification_worker.py`, `macos/` |

Read [Design](DESIGN.md) for UI behavior and the [guide](docs/guide.md)
for user workflows. Keep Qt and lftp shared. Isolate platform differences
as described in the [macOS notes](docs/macos-port.md). Linux and Apple
Silicon macOS are the supported targets. Windows is out of scope.

## Before handing off

Run the [relevant checks](CONTRIBUTING.md#running-the-checks). Record the
tested revision, platform, skips and unresolved issues. Review the staged
diff and commit only the intended work. Verify a requested push against
the remote branch. A branch push and a release are separate operations.
