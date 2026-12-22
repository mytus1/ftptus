# FTPtus — UI design spec

The person using this is **not technical**. They want to pick something on
the server and have it end up on their computer or an external drive (or
send files from their computer to the server), and to see at a glance how
it's going. Every screen should be obvious without
instructions, calm to look at, and never show jargon.

## Current layout

Keep this computer on the left and the server on the right, including in
the setup illustration. The header pairs the account with a keyboard-accessible
switcher. Keep the connection type and status together. Shorten the account
before sacrificing the plain FTP warning.

The transfer button belongs to the source pane. Show the destination beside
it when space permits. Give selection counts and space warnings priority on
small windows. If both panes have ticks, accent the side most recently added
to. Keep the action visible on unfinished transfers so people can pause a
transfer without having to discover a hover control.

## Principles

1. **One obvious next step.** Each screen has one primary (accent) button.
2. **Plain words.** Say what is happening in everyday language (glossary below).
3. **Show, don't make them ask.** Progress, time left, free space and problems
   are visible without opening anything.
4. **Forgiving.** Nothing destructive happens without being clear; everything
   can be resumed or retried; errors say what to do next.
5. **Native and calm.** Follow the desktop theme (Breeze Dark/Light; on
   macOS, the system's light or dark appearance) unless the person picks
   Light or Dark. Generous
   spacing, soft cards, no clutter. Technical detail lives behind "Details" or
   "Advanced", never in the main view.

## Glossary — words to use and to avoid

| Avoid in the main UI | Say instead |
|---|---|
| remote, host, "your server" | the server |
| job, queue, task | download(s) / upload(s); the list is "Transfers" |
| phase, state | (just the status words below) |
| destination, local path, target | To (the Transfers column), or the folder's real path |
| staging, filesystem, NTFS, mount | "goes to this computer first, then moves to Backup" |
| lftp, pget, mirror, segments, connections | (Advanced settings / Details only) |
| host key, fingerprint | only in the "first time connecting" check, explained |
| error, exception, exit status | "Couldn't …" + what to do |
| GiB / MiB | GB / MB (decimal: `humanize.friendly_size`) |

Status words: **Waiting to start · Getting ready… · Downloading · Uploading ·
Moving to {drive} · Downloaded / Uploaded · Paused · Couldn't download /
Couldn't upload**. In the Transfers list a paused row says "Paused ·
downloading" or "Paused · uploading"; the Details line keeps its "… of 9.0 GB
downloaded/uploaded" ending.
Connection words: **Connected · Connecting… · Not connected · Couldn't connect**.

## Layout

The two-pane layout in **Round 3** (end of this file) replaces this one; the
drawing below is the original single-pane window.

```
┌ header ────────────────────────────────────────────────────────────────┐
│ [icon] FTPtus        (● Connected)   [Reconnect] [⚙] [☰]  │
├ browser (BrowserPanel) ────────────────────────────────────────────────┤
│ Folders        │ [‹] [↑]  / › home › user › Projects  [Filter…] [⟳] │
│ /home/user     │ ☐  Name                              Size   Modified  │
│   ▸ Projects   │ ☐  📁 Project.Files                 6.2 GB  Today   │
│   ▸ Notes      │ ☐  📄 Snapshots.2025…zip               4.1 GB  Yesterday│
├ download bar (DownloadBar) ────────────────────────────────────────────┤
│ 2 items · 10.3 GB  Clear  ⓘ Save to [▣ Backup › Projects ⌄] [Download] │
├ downloads (DownloadsPanel) ────────────────────────────────────────────┤
│ Transfers  1 downloading · 41.5 MB/s · 1 waiting      [Clear finished] │
│ ┌────────────────────────────────────────────────────────────────────┐ │
│ │ Name ▴           Status                 Progress  Size    To       │ │
│ │ 📁 Project.Files Downloading            ███░ 39%  2.4 GB  Backup    │ │
│ │ 📄 Snapshots…zip Waiting · next in line ░░░░      4.1 GB  Backup    │ │
│ │ 📁 Plans         Downloaded             ████ 100% 9.0 GB  Downloads │ │
│ └────────────────────────────────────────────────────────────────────┘ │
└────────────────────────────────────────────────────────────────────────┘
```

Browser and downloads sit in a vertical splitter; the folder sidebar and the
file list sit in a horizontal one. The main window (owned by the lead) builds
the header and wires everything; components never talk to the engine
directly except where their contract says so.

## Visual language — use these, don't invent new ones

* `ftptus/ui/theme.py` — spacing (`XS S M L XL XXL` = 4..32 px),
  `RADIUS`, `RADIUS_SM`, `ROW_HEIGHT`, `font("title"|"heading"|"strong"|"body"|"caption")`,
  `colors()` (palette-derived roles: surface, sunken, border, text, muted,
  accent, accent_soft, success, warning, danger, track), `set_role(widget, role)`.
  Roles: `card`, `panel`, `note`, `note-warning`, `note-danger`, `divider`,
  `muted`/`danger`/`success`/`warning` labels, `primary`/`secondary` push
  buttons, `subtle`/`chip` tool buttons.
* `ftptus/ui/widgets.py` — `Card`, `Note`, `Divider`,
  `PrimaryButton`, `SecondaryButton`, `IconButton`, `StatusPill`,
  `ProgressBar` (value 0..1 or None; tone accent/success/warning/danger/muted),
  `Spinner`, `EmptyState`, `ElidedLabel` (middle-elides long names),
  `label(text, kind, role)`, `hbox(...)`, `icon(*theme_names)`.
* `ftptus/humanize.py` — `friendly_size`, `friendly_speed`,
  `friendly_eta` ("about 9 min left"), `friendly_date` ("Yesterday, 14:32").
* `ftptus/places.py` — `describe(path) -> Place` with `.title`
  ("Downloads", "Backup", "Backup › Projects"), `.drive` ("This computer",
  "Backup"), `.free`, `.needs_staging`; `known_places(recent)`.
* `ftptus/messages.py` — `friendly_error(raw, destination)` and
  `friendly_connect_error(kind, raw)` → `(headline, advice)`.

Never hard-code colours: take them from `colors()` so both themes work.
Icons come from the Breeze theme by name via `icon(...)` (on macOS, from the
app's own copy of the Breeze icons it uses, `ftptus/macos/icons`).

## Download status wording (exact — the panel and Details must agree)

The table shows the current words (`downloads_panel.card_state`); the
Round 2 and Round 3 notes below record when they changed.  Uploads use the
same lines with "Uploading", "Uploaded", "Couldn't upload" and "uploaded".

| State (`jobs.Phase`) | Status line | Bar | Primary button |
|---|---|---|---|
| QUEUED | `Waiting · next in line`, `Waiting · 2nd in line`…; a reason instead when there is one: `Waiting for Backup to be plugged in`, `Waiting for a connection to sftp.example.com`, `Waiting · starts at 23:00` (Round 4); `Waiting to start` only when no place in line is known | empty, muted | Pause |
| SIZING | `Getting ready…` | sweeping (None) | Pause |
| DOWNLOADING | `Downloading · 2.4 of 6.2 GB · 41.5 MB/s · about 2 min left` (drop unknown parts; no total → `2.4 GB so far`) | accent | Pause |
| MOVING | `Moving to Backup · 43% · about 3 min left` | accent | — |
| DONE | `Downloaded · 6.2 GB` / `Uploaded · 6.2 GB` | full, success | Open folder (download) / Show on the server (upload) |
| PAUSED | `Paused · 2.0 of 5.6 GB downloaded`; the list's Status column says `Paused · downloading` / `Paused · uploading`, or for a download put together on this computer first `Paused · 31 GB kept on this computer` | muted | Resume |
| CANCELLED | shown exactly like PAUSED ("Stopped" is retired, Round 2) | muted | Resume |
| FAILED | `Couldn't download · {headline}` / `Couldn't upload · {headline}` + advice line | danger | Try again |

The list splits this line into columns (see DownloadsPanel); the whole line
is the row's tooltip and what Details says.  The primary button is the row
menu's first item, a small button at the row's end and the Details footer.
Every row's right-click menu: Pause / Resume / Try again (whichever apply),
Open folder, Show on the server, Details, Copy server path, Move to top /
up / down / to bottom, Remove from list.  Connections count shows in
Details only.

## Component contracts

Each component lives in its own file(s), owned by one person. Keep these
names and signatures exactly; add more if useful.

### DownloadsPanel — `ui/downloads_panel.py`
```python
class DownloadsPanel(QWidget):
    details_requested = Signal(str)            # job id → lead opens DetailsDialog
    def __init__(self, manager: JobManager, parent=None): ...
    def summary_text(self) -> str: ...         # e.g. "1 downloading · 41.5 MB/s"
    def header_state(self) -> str: ...         # base64 of QHeaderView.saveState()
    def restore_header_state(self, state: str) -> None: ...   # bad/empty input: ignored
    opener; folder_exists                      # replaceable: tests never open or stat
    # for tests and the lead
    view: QueueView; model: DownloadsModel; proxy: QSortFilterProxyModel
    def job_ids(self) -> list[str]             # rows in the order shown
    def row_for(self, job_id) -> int           # row as shown, -1 if not listed
    def status_text(self, job_id) -> str       # the Status column
    def status_line(self, job_id) -> str       # the whole line (= Details, tooltip)
    def cell_text(self, job_id, column) -> str # column by index or title
    def row_texts(self, job_id) -> dict[str, str]
    def file_rows(self, job_id) -> list[dict[str, str]]   # a folder's files: Name, Status, Progress, Size
    def show_files(self, job_id, shown=True) -> bool;  def files_shown(self, job_id) -> bool
    def state_for(self, job_id) -> RowState | None
    def selected_ids(self) -> list[str];  def select(self, job_ids) -> None
    def menu_for(self, job_ids) -> QMenu | None;  def columns_menu(self) -> QMenu
    def is_empty_state(self) -> bool;  def empty_text(self) -> str
    def reset_columns(self) -> None
```
A compact transfer list in the FileZilla / SmartFTP manner, not cards.
Binds to `manager.job_added/job_changed/job_removed/jobs_reset`.

* **Header row** (one button tall): "Transfers", the live summary (short of
  room it leaves out the least important parts first), and `Pause all` (two
  or more running or waiting), `Resume all` (two or more paused,
  `manager.resume_all()`), `Try all again` (two or more failed,
  `manager.retry_all()`), `Clear finished` (anything done,
  `manager.clear_finished()`) — each shown only when it applies — and
  `Start later…` (Round 4).
* **The list**, in a card like the file list: a `QTreeView` over
  `DownloadsModel` (`QAbstractItemModel`) through a `QSortFilterProxyModel`.
  One single-line row per download, every download (no "finished earlier"
  fold); uniform rows of font height + 8 px, 16 px icons.
* **A folder download's files**, as FileZilla's queue shows them: its row
  has a chevron (› shut, ⌄ open; Right and Left on the keyboard) and, open,
  a row under it for each file in the folder (its path inside the folder:
  `Season 1/Episode 01.mkv`), with its own Status (`Downloading`,
  `Waiting`, `Paused`, `Done`, `Downloaded` while the folder moves, `Not
  finished` / `Not downloaded` when the folder couldn't), bar, `43%`,
  Size and, while it is being written, its own Speed (`Job.file_speed`,
  measured from one check of the folder to the next); Time left and To
  stay with the folder. Shut at first. The
  files come from the folder's listing (`jobs.job_files`, lftp `find -l`
  written by the download itself, at most 20,000) and each file's bytes
  on disk from the same measurement as the folder's. A file's row is
  plain: no hover fill, no button, never selected, skipped by the
  keyboard; every action stays with the transfer. Sorting by a column
  sorts the files among themselves, under their folder. Uploads have no
  file rows.

  | Column | Shows | Sorts by |
  |---|---|---|
  | Name | file/folder icon + name, middle-elided | name, numbers in order |
  | Status | the wording table's words without the numbers: `Downloading` / `Uploading`, `Moving to Backup`, `Getting ready…`, `Waiting · next in line` / `Waiting for Backup to be plugged in`, `Downloaded` / `Uploaded`, `Paused · downloading` / `Paused · uploading`, `Couldn't download · {reason}` / `Couldn't upload · {reason}`; the words in their tone (finished green, couldn't red, waiting for a drive orange, waiting muted) | phase: under way, getting ready, waiting (by place in line), paused, couldn't finish, finished |
  | Progress | slim painted bar in the wording table's tone (sweeps while unknown) + `43%` (never 100% before it is) | fraction shown |
  | Size | `2.4 of 6.2 GB` while partly there, else the total; moving: moved of total | bytes |
  | Speed | `41.5 MB/s` while downloading; moving: once known | bytes per second |
  | Time left | `about 2 min` (friendly_eta without "left") | seconds, unknown last |
  | To | place icon + `Backup › Projects`, or a server icon + the server path for an upload (Round 3; was "Save to") | place name |

  Default order is the queue order (the order added = the order they start;
  a new download joins the end and is scrolled into view; Round 4 lets the
  person reorder it).  Clicking a
  column title sorts by it, again reverses, a third time goes back to the
  queue order; the sort indicator shows.  Every column is resizable by
  dragging (`QHeaderView.Interactive`); until the person resizes one, widths
  come from the font: each column at a comfortable width, Name gets the
  rest, Status widens for a short failure reason when there's room; short of
  room To, Size, Time left, Progress and Status give way, then the list
  scrolls sideways.  The last column stretches.  Right-click on the titles:
  show/hide columns (not Name) and "Reset columns".  The window keeps
  `header_state()` in its settings and hands it to `restore_header_state()`
  (validated field by field first: Qt's restoreState can crash on a damaged
  state).
* **Rows**: several can be selected (Shift/Ctrl).  Right-click or the Menu
  key: the menu for the selection — Pause / Resume / Try again (only those
  that apply to some of them), Open folder (when they share one), Details
  (one selected; the bold default), Copy server path(s) (Ctrl+C), Remove
  from list (Delete; the files stay).  Finished and failed ones go at once
  (`manager.remove`); running, waiting or paused ones are paused and taken
  off the list, with "Removed … · Undo" in the header for 8 s (Ctrl+Z also
  undoes), and only then removed.  Double-click or Enter → Details.  Hover
  and selection are the file list's soft rounded fills; the keyboard's row
  gets a ring.  Tooltips: the name; the whole status line + advice; the
  folder — all through `plain_tooltip`.  Names are only ever plain text;
  control characters show as `�`.
* **Empty state**: one muted line in the card, "No transfers yet — tick files
  above, then press Download or Upload."  The panel's minimum height stays about one
  line; the splitter decides the rest.
* **Speed**: a `job_changed` works out that one row's state again and emits
  `dataChanged` for that row only if something changed — no resets, no
  layout, selection and scroll stay put.  Places in line of the other
  waiting rows and the summary are re-done once per event-loop pass (Resume
  all on hundreds stays quick).  Smooth with 1,000 downloads.
* Pause (`manager.pause`), Resume/Try again (`manager.enqueue_again`), Remove
  (`manager.remove`), Open folder (the desktop's file manager via a file URL,
  on `job.final_payload.parent` if it exists, else `job.destination`), Copy
  server path (clipboard ← `job.remote_path`, one per line).

### BrowserPanel — `ui/browser.py`
```python
class BrowserPanel(QWidget):
    listing_requested = Signal(str, bool)      # (path, refresh)
    size_requested = Signal(list)              # [folder paths] to measure
    selection_changed = Signal(list)           # [RemoteEntry] ticked items
    download_requested = Signal(list)          # [RemoteEntry] from the right-click menu
    connect_requested = Signal()               # "Connect" in the not-connected state
    tree: QWidget; table: QWidget              # sidebar and list, for tests
    def set_root(self, path: str) -> None      # the start folder, shown by its path
    def open_folder(self, path: str) -> None   # navigate; emits listing_requested
    def show_listing(self, listing: Listing) -> None
    def show_error(self, path: str, message: str) -> None
    def set_folder_size(self, path: str, total: int) -> None
    def set_connected(self, connected: bool) -> None
    def current_path(self) -> str
    def selected_entries(self) -> list[RemoteEntry]
    def clear_selection(self) -> None
    def check_entry(self, name: str, on: bool = True) -> bool   # tick by name (tests)
    def visible_entries(self) -> list[RemoteEntry]
```
Folder sidebar ("Folders", lazy-loading tree; its top item is labelled with
its real path, e.g. "/home/user/downloads", never a made-up name like
"Home"). Names are shown in full; a deep or long one scrolls the sidebar
sideways rather than being cut short. Going above the start folder grows the
tree upward: the top becomes the nearest folder holding both (labelled with its
path, or "/"), with the start folder inside it under its own name; folders reached that way stay even
when their parent can't be listed, and a mistyped one is dropped again.
Path bar: Back, Up (all the way to `/`, not just to the start folder),
breadcrumb chips (click to jump; always the real path, "/ › home › user ›
…", folding the middle into "…" when long), editable on click/Ctrl+L to paste a path (Enter
jumps, Esc cancels), Filter box, Refresh (F5). List: tick box per row + "tick
all" in the header, Name (icon + elided), Size (folders "—" until measured),
Modified (friendly date); sortable by column; Name, Size and Modified resize by
dragging their edges (double-click fits one to its contents). Until the user
does, Name fills what the others leave; after that the widths stay and the `›`
column takes up the slack, scrolling sideways if they're wider than the list.
Right-click on the titles: *Fit columns to the window*. Widths and sort order
are saved in settings (`file_columns`, via `FileList.column_state()` /
`restore_column_state()`). Click a row to tick it, double-click/Enter or the
row's `›` to open a folder (superseded by Round 4: one click ticks a folder too, and
the `›` is only a marker). Ticking a folder whose size is unknown emits `size_requested`.
Right-click: Download, Open, Measure size (folders), Copy server path.
States: loading (spinner "Opening folder…"), empty ("This folder is empty"),
error ("Couldn't open this folder" + friendly reason + Try again → refresh),
not connected ("Not connected to the server" + Connect). Fast with 4,096
rows. Keep the old `RemoteTree`/`RemoteTable` classes only if you reuse them.

### DownloadBar + DestinationPicker — `ui/download_bar.py`
```python
class DestinationPicker(QWidget):
    destination_changed = Signal(str)
    def __init__(self, parent=None, places_provider=None): ...   # default places.known_places
    def destination(self) -> str
    def set_destination(self, path: str) -> None
    def set_recent(self, paths: list[str]) -> None
    def set_required_bytes(self, n: int | None) -> None          # warn if it won't fit
    def set_staging_dir(self, path: str) -> None                 # must also fit there

class DownloadBar(QWidget):
    download_clicked = Signal()
    picker: DestinationPicker
    def set_selection(self, entries: list[RemoteEntry], sizes: dict[str, int] | None = None) -> None
    def set_connected(self, connected: bool) -> None
```
One slim row, a button's height plus `XS` above and below (40 px at the
default font), no frame of its own: it lines up with the browser's edges like
the action row under a file list.

    2 items · 20.5 GB  Clear   [⚠ problem, if any]   ⓘ Save to [▣ Backup › Projects  726 GB free ⌄] [Download]

Left: the summary ("Nothing selected — tick files or folders above" muted,
"3 items · 4.2 GB", "2 items · 731 MB + 1 folder (measuring…)") and the
"Clear" link. Right, all `control_height()` tall (a Breeze combo box, 32 px):
a muted "Save to", the picker (place icon, the place title middle-elided, its
free space muted, ⌄; the menu lists `known_places(recent)` plus "Choose
another folder…" and, for a preparation-folder problem, "Change preparation
folder…") and Download. When the destination needs staging, "Goes to this
computer first, then moves to Backup automatically" is the tooltip of the
picker and of a small ⓘ beside "Save to" — never a second line. A problem (won't
fit, drive not plugged in, not connected with items ticked) is a soft warning
chip just before "Save to": ⚠ and the sentence, shortened to whole sentences
or words, the full text in its tooltip; Download is disabled with the reason
in its tooltip. When the window narrows, parts give way in a fixed order
(`DownloadBar._squeezed`): the picker's free space if a problem shows, the
sentence's advice, the ⓘ, "Save to", the place name, the summary — never
Download.

### Setup & sign-in — `ui/onboarding.py`
```python
class SetupWizard(QDialog):        # replaces ConnectDialog
    def __init__(self, settings, parent=None, first_run=False, rclone_reader=None): ...
    def apply_to(self, settings) -> None
class TrustServerDialog(QDialog):  # replaces HostKeyDialog (same args)
    def __init__(self, host: str, port: int, fingerprints: str, parent=None): ...
class PasswordPrompt(QDialog):     # replaces PasswordDialog
    def __init__(self, user: str, host: str, can_save: bool, parent=None): ...
    value: str                     # property
    should_save: bool              # property
class KeyTipDialog(QDialog):       # replaces PasswordTipDialog
    def __init__(self, user: str, host: str, port: int, parent=None): ...
    dont_show: QCheckBox
```
First run: Welcome ("Let's connect to the server", one sentence on what the
app does) → The server (found settings shown as a friendly summary card
"user on sftp.example.com" with "Change details" to reveal
fields; sign-in choice "SSH key (recommended)" / "Password"; "Start in this
folder" under a small Advanced expander) → primary button "Connect".
Not first run: one page, "Save". `rclone_reader` defaults to
`rclone_import.read_remote` (inject a fake in previews).

### Settings & details — `ui/settings_dialog.py`, `ui/details_dialog.py`
```python
class SettingsDialog(QDialog):
    def __init__(self, settings, parent=None): ...
    def apply_to(self, settings) -> None
class DetailsDialog(QDialog):      # "Download details"
    def __init__(self, job, parent=None): ...
class AboutDialog(QDialog):
    def __init__(self, parent=None): ...
```
Settings: plain options first (how many transfers at once; notify when
finished; Appearance, Round 3), then a collapsed **Advanced** section (connections per file =
segments, files at once inside a folder = parallel, preparation folder for
Windows-formatted drives = staging with a picker of disks and free space,
detailed logs = verbose) and "Restore defaults". Details: name, friendly
status, a facts list (From, To, How — only if staged, Size, Connections),
the friendly error if failed, and a collapsed "Technical log" (monospace,
last ~500 lines of `job.log_path`) with Copy and Open log file.

## Working rules for everyone building a component

* **Own only your files.** Don't edit another component's file, the engine
  (`jobs.py`, `sftp.py`, `lftp.py`, `progress.py`, `fsinfo.py`, `config.py`,
  `paths.py`) or the shared foundation (`theme.py`, `widgets.py`,
  `humanize.py`, `places.py`, `messages.py`). Need a shared change? Put a
  local helper in your file and list the suggestion in your report.
* **No network, ever.** No server connections, no `lftp`/`ssh`/`rclone`, no
  `SftpBackend.connect`. Live tests against a real server download real data
  and need the user's permission.
* **Don't look at the user's files.** Never list or read anything outside this
  repository (drives, `~/Downloads`, `~/.ssh`, `~/.config`, `/run/media`,
  `/mnt`). In previews call `install_fakes()` first so nothing queries real
  drives, mounts or rclone.
* **Preview everything.** Write `tests/previews/<component>.py` using
  `tests/previews/_harness.py` (`make_app`, `set_theme`, `install_fakes`,
  `snap`, `fake_listing`, `fake_settings`, `fake_jobs`). It renders offscreen
  (no windows). Render **dark and light**, every state, at realistic sizes
  (1100–1400 px wide) and a narrow one (~900 px). Look at the PNGs with the
  Read tool and iterate until it's genuinely polished. Name screenshots
  `<component>-<state>-<theme>.png`.
* **Quality bar:** plain words; keyboard works (Tab order, Enter/Space,
  natural shortcuts); tooltips and accessible names on icon-only buttons;
  nothing clipped at 900 px wide; readable in both themes; spacing from
  theme tokens; long names elide; no Python warnings or tracebacks; fast.
* Python 3.14, PySide6 6.12, no new dependencies.
* Finish with a short report: files, public API (confirm the contract),
  screenshot paths, known limitations, suggested shared changes.

## Round 2 — changes after the design review (these override anything above)

**Downloads wording and actions** (`downloads_panel.py`, `details_dialog.py`)
* QUEUED: `Waiting · next in line`, `Waiting · 2nd in line`, `Waiting · 3rd in line`…
  (position among waiting downloads). If `job.waiting_reason` is set, show it
  instead (e.g. `Waiting for Backup to be plugged in`).
* CANCELLED is shown exactly like PAUSED (`Paused · 1.1 of 9.0 GB downloaded`,
  Resume). The word "Stopped" and the Stop action are retired. Pause is
  offered for downloading, waiting and getting-ready downloads.
* FAILED: `Couldn't finish · the server didn't accept the login` (headline
  joined with " · ", first letter lowercased), advice line below as before.
  Round 3 replaced "Couldn't finish" with `Couldn't download` / `Couldn't
  upload`, and "Done" with `Downloaded` / `Uploaded`.
* MOVING: `Moving to Backup · 43% · about 3 min left` (time left from the move
  speed, once known).
* No connection count in the list (Details only).
* ~~Downloads that were already Done when the app started collapse into one
  quiet row~~ — replaced by the sortable list (see DownloadsPanel): every
  download is a row, finished ones too, until Clear finished.
* Header actions: `Resume all` when two or more are paused
  (`manager.resume_all()`), `Try all again` when two or more failed
  (`manager.retry_all()`), `Clear finished`.
* The empty state is one compact line, not a tall illustration.
* `DetailsDialog(job, parent=None, *, manager=None, on_sign_in=None)`:
  refreshes itself every second while open (no Refresh button); its footer
  carries the card's main action (Pause / Resume / Try again / Open folder;
  for a login failure "Enter password", which calls `on_sign_in`); facts use
  "How: On this computer first, then moved to Backup"; "On the server" is
  the real path on the server (also in the tooltip). Status wording comes from the same helper as the cards.

**Browser** (`browser.py`)
* The selection spans folders: ticks stay when you change folder and come
  back when you return. `selected_entries()` returns everything ticked
  anywhere; `selection_changed` emits that full list; `clear_selection()`
  clears it all.
* ~~Clicking a folder row's name or icon opens it. Ticking a folder needs its
  tick box or Space; file rows keep click-to-tick.~~ — replaced in Round 4:
  one click ticks a folder as it ticks a file, a double-click opens it. Draw
  `›` at full muted tone. ~~Folder tooltip: "Click to open · tick the box to
  download the whole folder".~~ (now "Click to tick it for download ·
  double-click to open").
* `show_connecting()`: spinner + "Connecting to the server…", no button.
* `show_offline(headline, message)`: icon + headline + sentence, no button
  (the window's banner carries the actions). `set_connected(False)` still
  means idle: "Not connected to the server" + Connect.
* `show_error(path, message, kind="other")`: `kind="missing"` (the folder no
  longer exists) offers "Go to start folder" instead of Try again.
* Filter placeholder: "Search this folder".
* State pages drop their illustration when the panel is too short for it.

**Download bar** (`download_bar.py`)
* Selection can span folders: `5 items in 2 folders · 31 GB`, with a small
  "Clear" link → `clear_requested = Signal()`.
* `set_concurrent_jobs(n)`: the preparation-folder (staging) check uses the
  sum of the n largest items (downloads are prepared and moved one at a time);
  the destination check still uses the full total.
* When only the preparation folder is short of space, the warning offers a
  "Change preparation folder…" link → `settings_requested = Signal()`.
* Use `places.missing_drive(path)` for "isn't plugged in".
* Warning-coloured text must reach readable contrast in the light theme.
* Compact: one slim row, at most 44 px at the default font, in every state
  (problems sit in the row, not under it).

**Setup, sign-in and settings** (`onboarding.py`, `settings_dialog.py`)
* First-run "The server" page: no sign-in choice. The app tries the SSH key
  first and asks for a password only if needed. The choice moves under
  Advanced: "Automatic — use my SSH key, or ask for my password (recommended)"
  (`auth_mode="key"`) / "Always use my password" (`auth_mode="password"`).
* Copy: "Found in your rclone settings" → "Found on this computer".
* `PasswordPrompt(user, host, can_save, parent=None, reason="", error="")`:
  `reason` = subtitle ("The server didn't accept the key on this computer.
  Enter your password instead."); `error` = inline message under the field
  ("That password didn't work. Check it and try again.").
* `TrustServerDialog`: one fingerprint (ED25519 if present) with "Show all".
* `SettingsDialog(settings, parent=None, on_change_connection=None,
  open_advanced=False)`: a top card "user on sftp.example.com ·
  signs in automatically | with a password  [Change…]" that calls
  `on_change_connection`; `open_advanced=True` opens with Advanced expanded
  and in view.

**Shared, already done by the lead:** `places.missing_drive(path)` and
`places.drive_root(path)`; `Job.waiting_reason`; `JobManager.resume_all()` /
`retry_all()`; space messages in GB; advice that names an action on the card
or in Settings.

## Round 3 — two panes, uploads, theme (these override anything above)

**Layout** (`main_window.py`)
```
┌ header ─────────────────────────────────────────────────────────────────┐
│ [icon] FTPtus  user on sftp.example.com     (● Connected)  [⚙] [☰]      │
├ This computer (LocalPane) ─────────┬ Server (BrowserPanel) ─────────────┤
│ [▣ Downloads ⌄] / › home › user ›… │ Folders │ [‹][↑] / › srv › files [⟳]│
│ ☐ Name              Size  Modified │ ▾ /     │ ☐ Name        Size Modified│
│ ☐ 📁 Photos            —  Today    │  ▾ srv  │ ☐ 📁 Projects  —   Today   │
│ ☐ 📄 report.pdf    1.2 GB  Monday  │   ▸ files│ ☐ 📄 Big.File 4 GB Monday │
│ 1 item · 1.2 GB  726 GB free [Upload]│ 2 items · 10 GB         [Download] │
├ transfers (DownloadsPanel, titled "Transfers") ─────────────────────────┤
│ Transfers  1 downloading · 1 uploading · 41.5 MB/s    [Clear finished]  │
│ ↓ Projects     Downloading  ███░ 39%  2.4 of 6 GB   To: Downloads       │
│ ↑ report.pdf   Uploading    ██░░ 20%  0.2 of 1.2 GB To: /srv/files      │
└─────────────────────────────────────────────────────────────────────────┘
```
* "This computer" on the left, the server on the right (FileZilla's order);
  the two panes in a horizontal splitter (`Settings.pane_split`), the panes
  and the transfers list in a vertical one (`Settings.splitter_state`).
  The header is one slim row (`HeaderBar`: a 22 px logo, the app name, the
  server name, the status pill, ⚙ and ☰). Every splitter handle
  (`widgets.Splitter`) always draws a 1 px hairline in the border colour, so
  it can be found, and a 3 px accent bar under the pointer. "Transfers" is
  a strong body-size title, not a heading: the room goes to the lists.
* **Downloads go into the folder open in "This computer"**: there is one
  answer to "where do downloads go". The old "Save to" picker becomes that
  pane's places menu (Downloads, recent folders, drives with free space);
  staging for NTFS/exFAT/FAT and "isn't plugged in" work as before.
* **A share opened in Dolphin** (Linux, `kiofuse.py`): an `smb://` address
  pasted into This computer's path field, or picked in either "Choose
  another folder…" dialog (KDE's, which browses Network), is opened through
  kio-fuse (D-Bus `org.kde.KIOFuse`, on a thread) and shown as its folder;
  "Opening smb://…" meanwhile, and plain words if it can't (kio-fuse
  missing: the pacman line). The share is named by its share name, is
  prepared first (as NTFS), has Windows names, and no free space is shown
  or checked (it reports none). Its folder changes at every login: a saved
  one is opened again by itself, and a transfer waits "for media to open".
* Each pane has its own action row under its list: the selection summary,
  Clear, and its action — **Upload** (left) / **Download** (right). Only the
  pane with ticks shows its action as the accent button, so there is still
  one primary action on screen.
* Drag and drop: drop files from "This computer" or the file manager onto
  the server list (current folder), a folder row, a tree folder or a
  breadcrumb chip to upload there ("Upload to <path>" hint while dragging);
  drag server items onto "This computer" to download into its open folder.

**Name already on the server** (asked once, when queuing an upload)
* "“report.pdf” is already in /srv/files on the server." Buttons:
  **Replace** · **Keep both** (the new one becomes "report (2).pdf") ·
  **Skip**, plus a "Do the same for the other N" checkbox when more clash.
  For a folder, Replace means "upload into it, replacing files with the same
  names". Nothing is replaced without this question.

**Transfers list** (`downloads_panel.py`, `details_dialog.py`)
* Title "Transfers"; a small ↓ / ↑ on each row's icon; status "Uploading",
  and the finished/failed/paused words say the direction (see the status words);
  the "Save to" column becomes "To" (a place on this computer, or the server
  path with a server icon); summary "1 downloading · 1 uploading · 41.5 MB/s".
* Keep Pause, Resume and Try again at the end of unfinished rows. On
  finished rows show Open folder or Show on the server on hover or
  selection. All actions are also in the right-click menu. Space pauses
  or resumes. "Pause all" joins "Resume all" and "Try all again".
* Details: "From" and "To". When an upload finishes, that server folder is
  refreshed; when a download finishes, "This computer" shows it.
* Status colours are checked for contrast against the actual row fill
  (selected rows too), using the same `readable()` helper as the download bar.

**Server browser** (`browser.py`)
* The folder tree always starts at "/" (one top item, "The top of the
  server"), opened down to the start folder, which keeps its real name with
  a small marker and the tooltip "Start folder: <path>". It is never
  re-rooted. Folders that can't be listed (common above the home folder)
  keep the one child we know, with no error.
* No horizontal scrolling in the tree: names are shortened in the middle
  with "…" and shown in full in the tooltip.
* The tree can be hidden (a remembered toggle in the server path row) and
  folds away by itself when the file list would get too narrow for names.
* A download whose name is already taken on this computer is saved as
  "Name (2)": a notice says so, and the Transfers list and Details show the
  saved name ("Saved as …").
* Hidden (dot) files are hidden by default; "Show hidden files" (Ctrl+H;
  ⇧⌘. on the Mac).
* Reconnecting keeps the open folder and the Back history.

**Appearance**
* Settings › Appearance and ☰ › Appearance: **Follow the desktop** (default)
  · **Light** · **Dark**, applied at once. A forced choice stays when the
  desktop theme changes. Every list uses one compact row height.
* Keyboard focus is always visible (2 px ring), on primary buttons too.

**Wording**
* "the server", never "your server"; "Transfers" for the
  list; "Clear finished" everywhere; platform words only where they're true
  (KWallet on KDE, the Keychain on macOS, the password store elsewhere).

## Round 4 — managing files and starting later (these override anything above)

* Both panes: **New folder…** (Ctrl+Shift+N), **Rename…** (F2), and delete
  (Delete), in the right-click menus in this order: Open (default) ·
  Download/Upload · ─ · New folder… · Rename… · Delete…/Move to trash · ─ ·
  the rest. Delete acts on the ticked items in the folder shown, else the
  current row.
* One name dialog style: one field, the name pre-selected (without its
  extension for files), checked as you type in plain words, OK disabled
  while invalid. Never overwrite; a taken name is refused.
* This computer: delete = **Move to trash**, no question (it can be undone);
  "can't go to the trash" and Shift+Delete ask, Cancel by default, "This
  can't be undone."
* The server: **Delete…** always asks — the names (first five, then "and N
  more"), "Folders are deleted with everything in them.", "This can't be
  undone.", a red Delete button, Cancel by default. Links inside folders are
  removed, never followed.
* Items in an unfinished transfer can't be renamed or deleted: say why before
  any dialog.
* Transfers header: **Start later…** (also on an empty list) opens a time
  picker ("Tonight at 23:00 · in 4 h 12 min"); while set: "Starts at 23:00
  (in 4 h) · Start now · Change…"; waiting rows "Waiting · starts at 23:00".
* ~~In either file list, one click ticks a folder exactly as it ticks a
  file~~ — replaced on 2026-12-06 at the user's request (stray clicks
  ticked things): in either file list a **plain click only makes the row
  current** (outlined with the focus ring, so Space acts there) and never
  changes ticks. Ticking: the row's tick box, Space, Ctrl+click (one row),
  Shift+click (a range from the last row clicked or ticked; from a row a
  plain click made current, the range is ticked). A **double-click** (or
  Enter) opens a folder and ticks a file. The › is only a marker. Folder
  tooltip: "Tick the box to download it · double-click to open" ("…to
  upload it…" on This computer). The server pane's folder tree still opens
  on one click.
* Transfers: the list's own order is the **queue order** (what starts next).
  Right-click Move to top / up / down / to bottom (Ctrl+Home / Up / Down /
  End) and drag and drop reorder it; reordering while sorted by a column
  switches back to queue order (dragging while sorted is refused with a
  hint). The column titles' menu has "Queue order".

## macOS differences (these add to everything above)

The Mac version (`docs/macos-port.md`) keeps this spec: same layout, words,
states and contracts. These are the only places it looks or behaves
differently, and each is chosen at start-up or import on macOS only, so
Linux is unchanged.

**Style** (`ftptus/macos/style.py`, set in `__main__.make_application`)
* **Fusion, not the native macOS style.** The app's stylesheet draws nearly
  everything, and Qt's stylesheets are built against Fusion-like styles;
  the native style draws some parts itself and changes with each macOS and
  Qt release. Fusion also keeps the file lists' keyboard as on Linux: the
  arrow keys move the keyboard's row and Space ticks it (the native style
  moves the selection, which in FTPtus is the ticks).
* **A proxy for self-drawn rows.** `MacStyle` is a `QProxyStyle` over
  Fusion. Views that draw their own rows (the file lists, the server's
  folder tree, Transfers) set the `widgets.OWN_HIGHLIGHT` property; for
  them the proxy skips `PE_PanelItemViewRow` (Fusion's row tint and the
  block behind a tree's arrows) and `PE_FrameFocusRect` (a tinted box over
  the keyboard's row). `QTreeView::drawRow` asks for the focus frame
  without naming the widget, so the proxy goes by the painter's device,
  the view's viewport. Breeze paints neither in these views.
* Menus, dialogs, notifications and the Keychain stay native. Colours still
  come from `colors()`; light and dark follow the system appearance or the
  person's choice, and the bundled icons switch with them.
* The font is the system font (SF), a little wider than Noto Sans 10. The
  previews' layout checks measure text against Noto Sans 10
  (`_harness.text_scale`), so they hold on both. Accepted: at 1280–1440 px a
  few of the longest names show with "…" on the Mac.

**Menu bar** (`ftptus/macos/menubar.py`, installed by
`MainWindow._actions`)
* A parentless `QMenuBar`: the bar of the whole app, never drawn inside a
  window. The ☰ menu stays as it is.
* **FTPtus** (the application menu): the ☰ menu's own About FTPtus,
  Settings… (`AboutRole`, `PreferencesRole`) and Quit (`QuitRole`), so
  they do exactly what the ☰ entries do; Quit is still `close()` and asks
  "Quit anyway?". Qt's "Preferences..." is renamed Settings… (the
  `AppMenuWords` translator). Every other action, the ☰ menu's and the
  rebuilt Servers submenu's included, is `NoRole`, so a server called
  "Setup box" can't move into the application menu.
* **Go**: Back (⌘[) and Up one folder (⌘↑), as in the Finder, acting on
  the pane with the keyboard focus or the one used last; the same as the
  panes' own Alt+Left / Alt+Up. While the focus is in Transfers or in
  another window they are off and drop their keys, because ⌘↑ moves a
  transfer up the queue there.
* **Window**: Minimize (⌘M) and Zoom, for the window in front.

**Keys**
* Qt maps Ctrl to ⌘, so every Ctrl shortcut in this spec is ⌘ on the Mac
  (⌘D, ⌘U, ⌘,, ⌘L, ⌘F, ⇧⌘N, ⌘↑ in Transfers …), and Alt is ⌥. F2 and
  Delete are unchanged. The few that differ are chosen in one place,
  `ftptus/ui/keys.py` (Linux keeps every key and word as above):
  * **Show hidden files** is ⇧⌘. ("Ctrl+Shift+." to Qt), as in the
    Finder: ⌘H is the system's "Hide FTPtus". A real ⇧⌘. arrives as
    Key_Period with Ctrl+Shift, and only that one shortcut is set (one for
    "Ctrl+>" as well matches the same key, and Qt then runs neither).
  * **Delete:** ⌘⌫ beside Delete (Fn+⌫ on most Mac keyboards): to the
    trash on This computer, Delete… on the server (list or folder tree),
    Remove from list in Transfers. ⌥⌘⌫ beside Shift+Delete deletes for
    good on This computer (the Finder's "Delete Immediately"). They act
    only with the focus in a list (the views handle them, never a
    pane-wide shortcut), so ⌘⌫ in the search or location field deletes
    text. Menus show ⌘⌫ (the action's first key). Backspace alone is
    still Up one folder; it doesn't clash.
  * **Tooltips and messages** name keys the Mac way: "Back (⌘[)", "Up one
    folder (⌘↑)" (the Go menu's keys; the panes' own Alt+Left / Alt+Up
    still work), "(⌘L)", "(⌘F)", "(⌘A)", "Show hidden files (⇧⌘.) to see
    it.", "(⌥⌘⌫ deletes for good)".
* Return in the server's folder tree opens the folder, as on Linux
  (`FolderTree.keyPressEvent`; Qt on macOS would start renaming).

**Wording**
* "the Keychain" where Linux says KWallet or the password store, and "Open
  Terminal (in Applications › Utilities)" in the SSH key tip, where Linux
  says Konsole or "a terminal".
* When macOS's privacy settings refuse a folder (EPERM when listing,
  changing, saving into or uploading from it): "macOS didn't let FTPtus …"
  with `localfs.FOLDER_ACCESS_ADVICE`: "Allow FTPtus in System Settings ›
  Privacy & Security › Files and Folders, then try again."
* A missing program names Homebrew and pip instead of pacman.
