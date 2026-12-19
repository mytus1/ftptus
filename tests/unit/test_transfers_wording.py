"""The Transfers list's pure helpers: wording for downloads and uploads, the
header summary, tooltips, names shown as plain text, the To column, and
text colours that stay readable on every row fill.  No window is built."""
from __future__ import annotations

import base64
import sys
import unittest
from unittest import mock

from ftptus import places
from ftptus.jobs import UPLOAD_TAKEN, Job, Phase
from ftptus.ui import downloads_panel as dp
from ftptus.ui import theme

# Where a removable drive is mounted (the path alone names the drive).
MEDIA = "/Volumes/Media" if sys.platform == "darwin" else "/run/media/user/Media"

SERVER = "/srv/files"
DL = "/home/user/Downloads"
HERE = places.Place(path=DL, label="Downloads", drive="This computer", kind="downloads",
                    free=10**12, needs_staging=False)

# Saved by the list before "Save to" became "To" (Name 420 px, Speed hidden,
# sorted by Size): a window's settings from before must still restore.
OLD_HEADER_STATE = (
    "AAAA/wAAAAAAAAABAAAAAQAAAAMBAAAAAAAAAAAAAAAHEAAAAAEAAAAEAAAAZAAAA5gAAAAHAAEAAQAAAAAAAAAAAAAAAGQA"
    "AAAxAAAAgQAAAAAAAAAHAAABpAAAAAEAAAAAAAAAZAAAAAEAAAAAAAAAZAAAAAEAAAAAAAAAZAAAAAEAAAAAAAAAAAAAAAEA"
    "AAAAAAAAZAAAAAEAAAAAAAAAZAAAAAEAAAAAAAAD6AAAAABkAAAAAQAAAAAAAAAAAAAAAQ==")


def upload(name="holiday.mkv", phase=Phase.QUEUED, folder=SERVER, source="/home/user/Videos",
           **attrs) -> Job:
    job = Job(name=name, remote_path=f"{folder}/{name}", is_dir=False, destination=folder,
              direction="upload", local_source=f"{source}/{name}")
    job.phase = phase
    for key, value in attrs.items():
        setattr(job, key, value)
    return job


def download(name="Big.File.mkv", phase=Phase.QUEUED, **attrs) -> Job:
    job = Job(name=name, remote_path=f"/data/{name}", is_dir=False, destination=DL)
    job.phase = phase
    for key, value in attrs.items():
        setattr(job, key, value)
    return job


class UploadWordingTest(unittest.TestCase):
    def setUp(self):
        # Nothing here is "unplugged", and no place is ever looked up on disk.
        self.enterContext(mock.patch("ftptus.places._is_mounted", return_value=True))
        self.describe = self.enterContext(mock.patch("ftptus.places.describe",
                                                     side_effect=AssertionError("looked up")))

    def test_running_upload_says_uploading_with_the_same_details(self):
        job = upload(phase=Phase.DOWNLOADING, total_bytes=6_200_000_000,
                     done_bytes=2_400_000_000, speed=41_500_000, eta=92)
        card = dp.card_state(job)
        self.assertEqual(card.line, "Uploading · 2.4 of 6.2 GB · 41.5 MB/s · about 2 min left")
        self.assertEqual((card.action, card.bar_tone), ("pause", "accent"))
        self.assertIs(Phase.TRANSFERRING, Phase.DOWNLOADING)

    def test_paused_and_stopped_uploads_say_uploaded(self):
        for phase in (Phase.PAUSED, Phase.CANCELLED):
            with self.subTest(phase=phase):
                job = upload(phase=phase, total_bytes=6_200_000_000, done_bytes=2_400_000_000)
                card = dp.card_state(job)
                self.assertEqual(card.line, "Paused · 2.4 of 6.2 GB uploaded")
                self.assertEqual(card.action, "resume")

    def test_done_upload_offers_show_on_the_server(self):
        card = dp.card_state(upload(phase=Phase.DONE, total_bytes=1_200_000_000,
                                    done_bytes=1_200_000_000))
        self.assertEqual((card.line, card.action, card.lead_tone),
                         ("Uploaded · 1.2 GB", "show", "success"))
        self.assertEqual(dp.ACTIONS["show"][0], "Show on the server")

    def test_failed_upload_uses_the_upload_wording(self):
        card = dp.card_state(upload(phase=Phase.FAILED, error=UPLOAD_TAKEN))
        self.assertEqual(card.line, "Couldn't upload · something with this name is already on the server")
        self.assertTrue(card.advice.startswith("It appeared there after you started"))
        self.assertEqual(card.action, "retry")

    def test_unplugged_source_drive_keeps_its_name(self):
        job = upload(phase=Phase.FAILED, source=f"{MEDIA}/Clips",
                     error="The item to upload is no longer on this computer.")
        with mock.patch("ftptus.places._is_mounted", return_value=False):
            self.assertEqual(dp.card_state(job).line, "Couldn't upload · Media isn't plugged in")

    def test_waiting_and_getting_ready_read_as_for_downloads(self):
        self.assertEqual(dp.card_state(upload(), position=2).line, "Waiting · 2nd in line")
        self.assertEqual(dp.card_state(upload(phase=Phase.SIZING)).line, "Getting ready…")
        self.assertEqual(dp.card_state(upload(phase=Phase.SIZING)).action, "pause")

    def test_row_columns_for_an_upload(self):
        job = upload(phase=Phase.DOWNLOADING, total_bytes=1_200_000_000, done_bytes=480_000_000,
                     speed=11_500_000, eta=92)
        row = dp.row_state(job)
        self.assertEqual((row.status, row.percent, row.size, row.speed, row.eta),
                         ("Uploading", "40%", "480 MB of 1.2 GB", "11.5 MB/s", "about 2 min"))

    def test_upload_target_is_the_server_folder_never_looked_up(self):
        target = dp.target_for(upload(folder="/srv/files/Photos"))
        self.assertTrue(target.on_server)
        self.assertIsNone(target.place)
        self.assertEqual((target.title, target.tip),
                         ("/srv/files/Photos", "On the server: /srv/files/Photos"))
        self.describe.assert_not_called()

    def test_download_target_is_the_place(self):
        target = dp.target_for(download(), HERE)
        self.assertFalse(target.on_server)
        self.assertEqual((target.title, target.tip), ("Downloads", f"Saves to {DL}"))

    def test_download_wording_unchanged(self):
        job = download(phase=Phase.DOWNLOADING, total_bytes=6_200_000_000,
                       done_bytes=2_400_000_000, speed=41_500_000, eta=92)
        self.assertEqual(dp.card_state(job, place=HERE).line,
                         "Downloading · 2.4 of 6.2 GB · 41.5 MB/s · about 2 min left")
        done = download(phase=Phase.DONE, total_bytes=64_000_000, done_bytes=64_000_000)
        self.assertEqual(dp.card_state(done, place=HERE).action, "open")
        paused = download(phase=Phase.PAUSED, total_bytes=5_600_000_000, done_bytes=2_000_000_000)
        self.assertEqual(dp.card_state(paused, place=HERE).line, "Paused · 2.0 of 5.6 GB downloaded")


class DirectionTest(unittest.TestCase):
    """Finished, paused and failed rows say which way they went: the two
    directions never read the same (beyond the small ↓ / ↑ on the icon)."""

    def setUp(self):
        self.enterContext(mock.patch("ftptus.places._is_mounted", return_value=True))

    def both(self, phase, **attrs):
        return (dp.row_state(download(phase=phase, **attrs), place=HERE),
                dp.row_state(upload(phase=phase, **attrs)))

    def test_done(self):
        down, up = self.both(Phase.DONE, total_bytes=64_000_000, done_bytes=64_000_000)
        self.assertEqual((down.status, up.status), ("Downloaded", "Uploaded"))
        self.assertEqual((down.card.line, up.card.line), ("Downloaded · 64.0 MB", "Uploaded · 64.0 MB"))
        self.assertEqual({down.card.lead_tone, up.card.lead_tone}, {"success"})

    def test_paused_and_stopped(self):
        for phase in (Phase.PAUSED, Phase.CANCELLED):
            with self.subTest(phase=phase):
                down, up = self.both(phase, total_bytes=5_600_000_000, done_bytes=2_000_000_000)
                self.assertEqual((down.status, up.status),
                                 ("Paused · downloading", "Paused · uploading"))
                self.assertEqual(down.card.line, "Paused · 2.0 of 5.6 GB downloaded")
                self.assertEqual((down.card.action, up.card.action), ("resume", "resume"))

    def test_couldnt_finish(self):
        down, up = self.both(Phase.FAILED, error="lftp exited with status 1. Login failed: 530")
        self.assertEqual(down.status, "Couldn't download · the server didn't accept the login")
        self.assertEqual(up.status, "Couldn't upload · the server didn't accept the login")

    def test_going_and_waiting_already_differ_or_need_not(self):
        down, up = self.both(Phase.DOWNLOADING, total_bytes=10, done_bytes=1)
        self.assertEqual((down.status, up.status), ("Downloading", "Uploading"))
        down, up = self.both(Phase.QUEUED)
        self.assertEqual(down.status, up.status)       # "Waiting to start", the arrow tells


class SavedNameTest(unittest.TestCase):
    """A download saved under another name ("Movie (2).mkv", because a
    "Movie.mkv" was already in the folder) shows the saved name."""

    def test_renamed_download(self):
        job = download("Movie.mkv", local_name="Movie (2).mkv")
        self.assertEqual(dp.saved_name(job), "Movie (2).mkv")
        self.assertEqual(dp.list_name(job), "Movie (2).mkv")
        self.assertEqual(dp.name_tip(job),
                         "Saved as “Movie (2).mkv” (on the server: “Movie.mkv”)")

    def test_same_name_and_uploads(self):
        self.assertEqual(dp.saved_name(download("Movie.mkv")), "")
        self.assertEqual(dp.list_name(download("Movie.mkv")), "Movie.mkv")
        self.assertEqual(dp.name_tip(download("Movie.mkv")), "Movie.mkv")
        up = upload("holiday (2).mkv")              # local_name is the source's own name
        up.local_name = "holiday.mkv"
        self.assertEqual((dp.saved_name(up), dp.list_name(up)), ("", "holiday (2).mkv"))

    def test_saved_names_are_plain_text(self):
        job = download("Movie.mkv", local_name="evil‮gpj.mkv")
        self.assertEqual(dp.list_name(job), "evil�gpj.mkv")
        self.assertNotIn("‮", dp.name_tip(job))


class SummaryTest(unittest.TestCase):
    def jobs(self):
        return [
            download(phase=Phase.DOWNLOADING, speed=30_000_000, total_bytes=10, done_bytes=1),
            upload(phase=Phase.DOWNLOADING, speed=11_500_000, total_bytes=10, done_bytes=1),
            download("w.mkv"), upload("u.mkv", phase=Phase.SIZING),
            upload("bad.mkv", phase=Phase.FAILED, error=UPLOAD_TAKEN),
        ]

    def test_both_directions_and_one_speed_for_all(self):
        self.assertEqual(dp.summary_for(self.jobs(), place_for=lambda _p: HERE),
                         "1 downloading · 1 uploading · 41.5 MB/s · 2 waiting · 1 couldn't finish")

    def test_zero_parts_are_dropped(self):
        jobs = [upload(phase=Phase.DOWNLOADING, speed=1_000_000, total_bytes=10, done_bytes=1)]
        self.assertEqual(dp.summary_for(jobs), "1 uploading · 1.0 MB/s")
        self.assertEqual(dp.summary_for([upload(phase=Phase.DONE)]), "All done")
        self.assertEqual(dp.summary_for([]), "")

    def test_short_of_room_counts_and_failures_stay(self):
        parts = dp.summary_parts(self.jobs(), place_for=lambda _p: HERE)
        short = dp.fit_parts(parts, lambda text: len(text) <= 50)
        self.assertEqual(short, "1 downloading · 1 uploading · 1 couldn't finish")


class ScheduledWordingTest(unittest.TestCase):
    """Waiting for a set time: 'Waiting · starts at 23:00', calm, not a warning."""

    def setUp(self):
        self.enterContext(mock.patch("ftptus.places._is_mounted", return_value=True))
        self.enterContext(mock.patch("ftptus.places.describe", return_value=HERE))

    def test_a_download_waiting_for_the_set_time(self):
        job = download(waiting_reason="Starts at 23:00", total_bytes=16_400_000_000)
        card = dp.card_state(job, place=HERE)
        self.assertEqual(card.line, "Waiting · starts at 23:00")
        self.assertEqual((card.lead_tone, card.rest_tone, card.action), ("muted", "muted", "pause"))
        row = dp.row_state(job, place=HERE)
        self.assertEqual(row.status, "Waiting · starts at 23:00")
        self.assertEqual(row.size, "16.4 GB")

    def test_tomorrow_and_uploads_read_the_same_way(self):
        job = upload(waiting_reason="Starts tomorrow at 07:30")
        self.assertEqual(dp.card_state(job).line, "Waiting · starts tomorrow at 07:30")
        self.assertEqual(dp.row_state(job).status, "Waiting · starts tomorrow at 07:30")

    def test_other_reasons_keep_their_own_words_and_tone(self):
        card = dp.card_state(download(waiting_reason="Waiting for Media to be plugged in"),
                             place=HERE)
        self.assertEqual((card.line, card.lead_tone),
                         ("Waiting for Media to be plugged in", "warning"))

    def test_no_place_in_line_while_waiting_for_the_time(self):
        jobs = [download("a.mkv", waiting_reason="Starts at 23:00"),
                download("b.mkv", waiting_reason="Starts at 23:00")]
        self.assertEqual(dp.queue_positions(jobs), {})
        jobs[1].waiting_reason = ""
        self.assertEqual(dp.queue_positions(jobs), {jobs[1].id: 1})


class TooltipWordingTest(unittest.TestCase):
    def test_action_tips_name_the_direction(self):
        self.assertEqual(dp.action_tip("pause", upload()), "Pause this upload. You can carry on later.")
        self.assertEqual(dp.action_tip("pause", download()), "Pause this download. You can carry on later.")
        self.assertEqual(dp.action_tip("retry", [upload(), download()]), "Try these transfers again.")
        self.assertEqual(dp.action_tip("retry", [upload(), upload("b.mkv")]), "Try these uploads again.")
        self.assertEqual(dp.action_tip("resume", [download(), download()]),
                         "Carry on from where they left off.")
        self.assertIn("where it went", dp.action_tip("show", upload()))
        self.assertIn("where it is", dp.action_tip("show", download()))

    def test_remove_tips(self):
        running = upload(phase=Phase.DOWNLOADING)
        self.assertEqual(dp.remove_tip([running]),
                         "Pauses it and takes it off this list. You can undo it for a few seconds. "
                         "Anything already uploaded stays on the server.")
        self.assertEqual(dp.remove_tip([download(phase=Phase.DONE)]),
                         "Takes it off this list. Anything already downloaded stays where it is.")
        self.assertIn("transferred", dp.remove_tip([running, download()]))

    def test_undo_tips(self):
        one = dp.PendingRemoval("a", "holiday.mkv", resume=True)
        with mock.patch("sys.platform", "darwin"):        # the Mac names its own key
            self.assertIn("Undo (⌘Z) puts it back", dp.undo_tip([one]))
        self.enterContext(mock.patch("sys.platform", "linux"))
        self.assertEqual(dp.undo_tip([one]),
                         "“holiday.mkv” is paused and off the list. Undo (Ctrl+Z) puts it back and "
                         "carries on with it. Files already transferred stay where they are.")
        two = [dp.PendingRemoval("a", "a", False), dp.PendingRemoval("b", "b", False)]
        self.assertTrue(dp.undo_tip(two).startswith("2 transfers are off the list. Undo (Ctrl+Z)"))


class QueueOrderWordingTest(unittest.TestCase):
    """The Move items, their keys and tooltips, and the hint for a drag
    while the list is sorted."""

    def test_menu_items_and_their_keys(self):
        self.assertEqual([(text, keys) for text, _icons, keys in dp.MOVE_ACTIONS.values()],
                         [("Move to top", "Ctrl+Home"), ("Move up", "Ctrl+Up"),
                          ("Move down", "Ctrl+Down"), ("Move to bottom", "Ctrl+End")])
        self.assertEqual(list(dp.MOVE_ACTIONS), ["top", "up", "down", "bottom"])

    def test_move_tips(self):
        self.assertEqual(dp.move_tip("top", download()),
                         "Put this download first in line. Waiting transfers start from the "
                         "top of the list.")
        self.assertEqual(dp.move_tip("bottom", [upload(), upload("b.mkv")]),
                         "Put these uploads last in line, after everything else on the list.")
        self.assertEqual(dp.move_tip("up", download()),
                         "Move it one place up the list. Waiting transfers start from the top.")
        self.assertEqual(dp.move_tip("down", [upload(), download()]),
                         "Move them one place down the list. Waiting transfers start from the top.")

    def test_why_a_move_is_not_offered(self):
        self.assertEqual(dp.move_tip("up", download(), can=False),
                         "It is already at the top of the list.")
        self.assertEqual(dp.move_tip("bottom", [download(), upload()], can=False),
                         "They are already at the bottom of the list.")

    def test_the_hint_for_a_drag_while_sorted(self):
        self.assertEqual(dp.sorted_hint(dp.COLUMNS.index("Size")),
                         "The list is sorted by Size. To drag transfers into a new order, first "
                         "right-click a column title and choose “Queue order”.")
        self.assertIn("sorted by a column", dp.sorted_hint(-1))

    def test_no_more_order_they_were_added(self):
        model = dp.DownloadsModel()
        tip = model.headerData(0, dp.Qt.Horizontal, dp.Qt.ToolTipRole)
        self.assertEqual(tip, "Sort by name. Click again to reverse, and once more for the "
                              "queue order.")


class ShownNameTest(unittest.TestCase):
    def test_untrusted_names_are_plain_text(self):
        self.assertEqual(dp.shown_name("two\nlines.mkv"), "two�lines.mkv")
        self.assertEqual(dp.shown_name("invoice‮gpj.exe"), "invoice�gpj.exe")
        self.assertEqual(dp.shown_name("a⁦b⁩c"), "a�b�c")
        self.assertEqual(dp.shown_name("bad\udcff.mkv"), "bad�.mkv")
        self.assertEqual(dp.shown_name("Ünïcødé ✓.mkv"), "Ünïcødé ✓.mkv")
        self.assertEqual(dp.shown_name("<b>bold</b>"), "<b>bold</b>")    # shown as written
        self.assertEqual(dp.shown_name(""), "")


class ReadableColoursTest(unittest.TestCase):
    TONES = ("text", "muted", "success", "warning", "danger", "accent")

    def test_every_tone_reads_on_every_row_fill(self):
        for mode in ("dark", "light"):
            c = theme.colors(theme.breeze_palette(mode))
            fills = {"plain": c.surface, "hover": c.surface_hover, "selected": c.accent_soft,
                     "selected+hover": theme.mix(c.accent_soft, c.accent, 0.10)}
            for name, fill in fills.items():
                for tone in self.TONES:
                    with self.subTest(mode=mode, fill=name, tone=tone):
                        self.assertGreaterEqual(theme.contrast(dp.ink(c, tone, fill), fill), 4.5)

    def test_the_red_that_used_to_fail_is_fixed(self):
        c = theme.colors(theme.breeze_palette("dark"))
        self.assertLess(theme.contrast(dp.tone_colour(c, "danger"), c.accent_soft), 4.5)
        self.assertGreaterEqual(theme.contrast(dp.ink(c, "danger", c.accent_soft), c.accent_soft), 4.5)

    def test_readable_keeps_colours_that_already_read(self):
        c = theme.colors(theme.breeze_palette("light"))
        self.assertEqual(dp.readable(c.text, c.surface, c.text), c.text)


class HeaderStateTest(unittest.TestCase):
    def test_a_state_saved_before_the_rename_is_still_valid(self):
        raw = base64.b64decode(OLD_HEADER_STATE)
        self.assertEqual(len(dp.COLUMNS), 7)
        self.assertEqual(dp.COLUMNS[-1], "To")
        self.assertTrue(dp.header_state_is_valid(raw, len(dp.COLUMNS)))


if __name__ == "__main__":
    unittest.main()


class FileRowSpeedTest(unittest.TestCase):
    """A file inside a folder download shows its own speed while it is
    being written, and none otherwise."""

    def folder(self, phase=Phase.DOWNLOADING) -> Job:
        job = Job(name="My Show", remote_path="/srv/files/My Show", is_dir=True, destination=DL)
        job.phase = phase
        job.file_done = {"a.mkv": 1000, "b.mkv": 2000}
        job.file_busy = {"a.mkv"}
        job.file_speed = {"a.mkv": 2_500_000.0}
        return job

    def test_the_file_being_written(self):
        row = dp.file_row(self.folder(), "a.mkv", 10_000)
        self.assertEqual(row.status, "Downloading")
        self.assertEqual(row.speed, "2.5 MB/s")
        self.assertEqual(row.speed_key, 2_500_000.0)

    def test_no_speed_when_done_waiting_or_paused(self):
        job = self.folder()
        self.assertEqual(dp.file_row(job, "b.mkv", 2000).speed, "")      # complete
        self.assertEqual(dp.file_row(job, "c.mkv", 500).speed, "")       # not started
        self.assertEqual(dp.file_row(self.folder(Phase.PAUSED), "a.mkv", 10_000).speed, "")
