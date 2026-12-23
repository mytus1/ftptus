# FTPtus interface design

Before a transfer starts, someone should be able to identify the server,
the selected files and the destination. While it runs they should see
progress and know what they can do next.

[Light theme](docs/images/screenshot-light.png) · [Dark theme](docs/images/screenshot-dark.png) · [Large text](docs/images/large-type.png) · [Review findings](docs/review.md#findings-and-decisions)

## Window and hierarchy

Keep the setup illustration and the window in the same orientation.

| Area | Purpose | When space is tight |
| --- | --- | --- |
| Header | Account and server switcher, connection status beside it, settings and menu. The title bar already names the app. | Shorten the account in the middle. "Connected" becomes its dot; anything else keeps its words. Keep the plain FTP warning visible. |
| Left pane | **This computer** is the source for uploads and the destination for downloads. | Its name shortens to its icon, the search box to its magnifier. The current folder stays whole. |
| Right pane | Browse the server, choose downloads and see where uploads will go. | As the left pane. Collapse the folder tree before the file list becomes unusable. |
| Action rows | Keep **Upload** on the left and **Download** on the right. Show selection totals, Clear and the destination. With nothing ticked, the left row starts with this computer's free space. | Prioritize actions, warnings and selection totals over hints. Keep the full destination available to assistive technology. |
| Transfers | Compact rows with progress, direction and controls. | To, Size, Time left, Speed and Progress step aside in that order. Status then shows the percentage. Never scroll sideways. |

### Density

The room belongs to files. Before adding a row, a frame or a margin, ask
what it tells the reader that nothing else does.

- Each pane has one row above its list: whose files, where, search.
- Areas meet at a hairline. Keep cards for grouped facts in dialogs.
- Heights come from the font: `theme.list_row_height()` for rows and
  `theme.control_height()` for buttons and fields. Larger text gets more room.
- Scroll bars are 10 px, without arrows or a track. They darken and widen
  under the pointer.
- Transfers is as tall as its rows, up to 30% of the window. It grows as
  transfers are added and shrinks only when it is empty.

### Window shapes

`main_window.arrangement_for` picks one from the window's size. The smallest
window is 340×300.

| Arrangement | When | Layout |
| --- | --- | --- |
| wide | 680 px or wider | The panes side by side, Transfers below |
| low | Under 520 px tall and at least 1150 px wide | All three side by side |
| stacked | Narrower than 680 px and at least 580 px tall | One above the other |
| single | Smaller than that | One at a time, chosen with tabs |

Use horizontal and vertical splitters with visible handles. Preserve
the user's pane sizes. Each arrangement keeps its own, and only the wide
ones are saved. Notices and connection problems must show in every
arrangement. Highlight the action on the side with ticks. If
both sides have ticks, the side most recently added to gets the accent.

## Words and visual language

- Use “the server”, “This computer”, “Transfers” and real paths. Keep
  technical terms such as segments and staging in Advanced or Details.
  Explain when a file goes to this computer first, how much room it needs
  and where it will go next.
- Use `ftptus/humanize.py` for decimal sizes, speeds, dates and time left.
  Omit unknown values. Pair a short problem description with a practical
  next step from `ftptus/messages.py`.
- Use spacing, font and palette roles from `ftptus/ui/theme.py` and
  controls from `ftptus/ui/widgets.py`. Follow the desktop by default.
  Apply Light or Dark immediately and retain an explicit choice.
- Use theme icons, with bundled Breeze assets on the Mac. Give icon
  buttons accessible names and tooltips. Show keyboard focus on buttons,
  rows and the server switcher. Pair status colors with words and check
  contrast on the actual row fill, including selection.
- Use plain text for file names, paths and tooltips. Shorten long names
  in the middle and expose the full text on demand. Announce errors and
  transient messages without moving focus.

## Settings

One form, everything in view, controls lined up. A control gets at most a
short hint beside or below it. The full explanation is its tooltip and accessible
description. Technical options come last, under **Advanced**. When narrow,
each name goes above its control.

## Setup and switching servers

The first visit introduces the two panes, then requests connection
details. Later edits open the connection form directly. Allow imported
rclone details to be reviewed. A pasted URL may fill an empty start
folder. Ignore embedded passwords and preserve encryption choices.

Prefer SSH keys for SFTP. Explain first-use identity checks and allow a
password fallback. **Remember on this computer** starts unchecked.
A switch must invalidate old prompts, password lookups,
save choices and reconnect timers. Keep a visible connection state while
the new attempt runs. Offer recovery actions in one place.

## Files and folders

- A plain click moves focus. A checkbox, Space or Ctrl-click toggles a
  tick. Shift-click selects a range. Enter or double-click opens a folder
  or toggles a file. Preserve ticks across folders and summarize the
  whole selection. The server tree opens a folder with one click.
- Anchor the server tree at `/`. Mark the real start folder and retain
  known children if a parent cannot be listed. Remember the tree toggle.
  Keep the open folder and Back history on reconnect.
- Use real breadcrumb paths, a location editor and a search field for
  each pane. Give the search fields distinct accessible names. Keep the
  query usable when the placeholder shortens.
- Make Name, Size and Modified sortable and resizable. Preserve manual
  widths and offer **Fit columns to the window**. In automatic mode, hide
  Size when names would become unreadable. Keep sizes accessible in
  tooltips and descriptions and restore the column when space returns.
- Show loading, empty, disconnected and failed states separately. A
  missing server folder offers a way back to the start folder.
- Dragging onto the server uses the target folder, tree item or path
  segment. Dragging onto This computer uses the open folder. Indicate
  the target while dragging. See the [guide](docs/guide.md#everyday-use)
  for selection and drag behavior.

## Protecting files

Reserve download names across the queue. Show the actual saved name when
a collision produces “Name (2)”. Only resume a matching transfer for the
same account and server. For an upload collision show names, dates and
sizes together and offer **Replace**, **Keep both** and **Skip**. Make any
choice to apply the answer to other collisions explicit.

Validate new names while typing. Select the base name when renaming a
file. Explain a conflict with an unfinished transfer before opening a
rename or delete dialog. Delete acts on ticks in the open folder, falling
back to the current row. Local deletion normally uses the trash. For
permanent deletion and server deletion show what will be removed, explain
the consequences and default to **Cancel**.

Show destination and preparation space separately when needed. Offer a
way to change the preparation folder. Preserve partial data on pause and
check its original location before resuming. Explain if removing a
transfer will discard its prepared copy.

## Transfers and Details

Use `downloads_panel.card_state` for shared wording, progress and actions.
The table divides the full status across columns. Details and tooltips
give the complete message. Keep the applicable Pause, Resume and Try again
buttons visible. Show completed shortcuts on hover or selection.

| State | Status | Row action |
| --- | --- | --- |
| Queued | Waiting with position, start time or reason | Pause |
| Sizing | Getting ready… | Pause |
| Transferring | Downloading or Uploading, amount, speed and time left when known | Pause |
| Moving | Moving to the drive, percentage and estimated time left when known | None |
| Paused or cancelled | Paused with direction or amount kept on this computer | Resume |
| Failed | Couldn't download or Couldn't upload, with reason and advice | Try again |
| Finished | Downloaded or Uploaded with size | Open folder or Show on the server |

- Use one row per transfer with Name, Status, Progress, Size, Speed,
  Time left and To. Show direction on the icon. Keep connection counts
  in Details. Indicate unknown progress without inventing a percentage.
- Expand folder downloads with the chevron or arrow keys. Up to 20,000
  file rows show relative path, status, progress, size and speed. Keep
  actions and keyboard selection on the parent. Sort children within
  their folder.
- Default to queue order. Column sorting changes the view. Explicit
  move commands return to queue order. Explain why dragging is unavailable
  while sorted. Validate saved column state before restoring it in Qt.
- Offer **Start later…**, show the scheduled time and make it easy to
  start now. Show bulk actions only when applicable. For removals
  involving active, waiting or paused work, offer Undo for eight seconds.
- Enter or double-click opens Details. Update it while open. Show From,
  To, preparation, size, connection count and recovery advice. Keep the
  technical log collapsed with copy and open actions.
- Update changed rows in place, preserving selection and scroll position.
  Combine position and summary updates across a batch. Avoid scanning
  unfinished folders on the UI thread. Stop animation when hidden.

## macOS differences

Use the Fusion proxy in `ftptus/macos/style.py`. The file lists own their
highlights so moving focus with arrow keys leaves ticks alone. Keep
native menus and the app-wide menu bar. Share About, Settings and Quit
actions with the window menu. Assign explicit roles so a server name
cannot move an action into the application menu.

Go acts on the current or last active pane. Release its shortcuts when
Transfers or another window has focus. A disabled native menu item can
still intercept ⌘↑. Scope delete shortcuts to the lists so ⌘⌫ edits
text normally in input fields. Centralize exceptions in `ftptus/ui/keys.py`.
See the [shortcut table](docs/guide.md#keyboard-shortcuts) and
[native checks](docs/macos-port.md#native-checks).

## Reviewing changes

Use `tests/previews/_harness.py` with fake listings, drives and accounts.
Inspect light and dark views around 900 px and 1100–1400 px, each
[window shape](#window-shapes), long names,
large text, keyboard navigation, errors and empty states. Check both
short and long transfer lists. Follow the
[test instructions](CONTRIBUTING.md#running-the-checks) for scale factors,
assistive technology and desktop checks.
