"""Start at a set time: the "Start later" dialog's words and arithmetic
(ui/schedule_dialog.py) — which moment a picked time means, and how "when"
and "in how long" are said.  No window is built.  Times are on this
computer's clock; one test runs under a made-up time zone with summer time
(a POSIX TZ string, so no time zone files are needed) and puts the clock
back afterwards."""
from __future__ import annotations

import datetime
import os
import time
import unittest

from ftptus.ui import schedule_dialog as sd


def local(hour: int, minute: int = 0, days: int = 0, day=datetime.date(2026, 11, 28)) -> float:
    when = day + datetime.timedelta(days=days)
    return datetime.datetime.combine(when, datetime.time(hour, minute)).timestamp()


class NextAtTest(unittest.TestCase):
    def test_later_today_or_tomorrow(self):
        now = local(18, 48)
        self.assertEqual(sd.next_at(23, 0, now), local(23, 0))
        self.assertEqual(sd.next_at(7, 30, now), local(7, 30, days=1))
        self.assertEqual(sd.next_at(18, 49, now), local(18, 49))

    def test_the_minute_it_is_now_means_tomorrow(self):
        now = local(18, 48) + 20                       # 18:48:20
        self.assertEqual(sd.next_at(18, 48, now), local(18, 48, days=1))

    def test_out_of_range_values_wrap(self):
        self.assertEqual(sd.next_at(24, 60, local(18, 48)), local(0, 0, days=1))

    def test_summer_time_changes_keep_the_time_on_the_clock(self):
        old = os.environ.get("TZ")
        os.environ["TZ"] = "XST-1XDT,M3.5.0,M10.5.0/3"  # made up: +1 h, summer time like CET
        time.tzset()
        try:
            autumn = datetime.date(2026, 10, 24)        # the clocks go back that night
            now = local(23, 30, day=autumn)
            when = sd.next_at(23, 0, now)
            self.assertEqual(datetime.datetime.fromtimestamp(when).timetuple()[:5],
                             (2026, 10, 25, 23, 0))
            self.assertEqual(sd.in_words(when - now), "in 24 h 30 min")
            spring = datetime.date(2026, 3, 28)         # the clocks go forward that night
            now = local(22, 0, day=spring)
            when = sd.next_at(2, 30, now)               # 02:30 doesn't exist that night
            self.assertGreater(when, now)
            self.assertLess(when - now, 6 * 3600)
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()


class InWordsTest(unittest.TestCase):
    def test_as_a_person_says_it(self):
        cases = {
            0: "in less than a minute", 59: "in less than a minute", -30: "in less than a minute",
            60: "in 1 min", 25 * 60: "in 25 min", 59 * 60 + 20: "in 59 min",
            3600: "in 1 h", 4 * 3600 + 12 * 60: "in 4 h 12 min", 9 * 3600: "in 9 h",
            50 * 3600: "in 2 days",
        }
        for seconds, words in cases.items():
            with self.subTest(seconds=seconds):
                self.assertEqual(sd.in_words(seconds), words)

    def test_the_short_form_has_whole_hours(self):
        self.assertEqual(sd.in_words(4 * 3600 + 12 * 60, short=True), "in 4 h")
        self.assertEqual(sd.in_words(35 * 60, short=True), "in 35 min")

    def test_not_a_number(self):
        self.assertEqual(sd.in_words(float("nan")), "in less than a minute")
        self.assertEqual(sd.in_words(float("inf")), "later")


class DayAndTimeTest(unittest.TestCase):
    def test_today_tonight_tomorrow_and_further_off(self):
        self.assertEqual(sd.day_and_time(local(14, 0), local(9, 0)), "Today at 14:00")
        self.assertEqual(sd.day_and_time(local(23, 0), local(18, 48)), "Tonight at 23:00")
        self.assertEqual(sd.day_and_time(local(18, 0), local(9, 0)), "Tonight at 18:00")
        self.assertEqual(sd.day_and_time(local(7, 30, 1), local(22, 30)), "Tomorrow at 07:30")
        self.assertEqual(sd.day_and_time(local(9, 0, 3), local(18, 48)), "On 1 Dec at 09:00")

    def test_the_line_under_the_picker(self):
        self.assertEqual(sd.when_line(local(23, 0), local(18, 48)),
                         "Tonight at 23:00 · in 4 h 12 min")
        self.assertEqual(sd.when_line(local(7, 30, 1), local(22, 30)),
                         "Tomorrow at 07:30 · in 9 h")

    def test_a_time_that_cant_be_one(self):
        self.assertEqual(sd.day_and_time(1e300, local(18, 0)), "Later")


class DefaultTimeTest(unittest.TestCase):
    def test_what_the_picker_starts_at(self):
        self.assertEqual(sd.default_time(local(9, 0)), (23, 0))
        self.assertEqual(sd.default_time(local(22, 30)), (23, 0))
        self.assertEqual(sd.default_time(local(22, 31)), (0, 0))
        self.assertEqual(sd.default_time(local(23, 50)), (1, 0))
        self.assertEqual(sd.default_time(local(9, 0), current=local(6, 15, 1)), (6, 15))
        self.assertEqual(sd.default_time(local(9, 0), current=1e300), (23, 0))


if __name__ == "__main__":
    unittest.main()
