"""Plain unit tests for the scheduling rules. No Odoo needed:

    python3 -m unittest discover -s tests_pure -v
"""
import importlib.util
import pathlib
import unittest
from datetime import datetime, timedelta

_path = pathlib.Path(__file__).resolve().parents[1] / "room_booking" / "models" / "booking_utils.py"
_spec = importlib.util.spec_from_file_location("booking_utils", _path)
u = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(u)

BKK = "Asia/Bangkok"  # UTC+7, no daylight saving
WEEKDAYS_8_18 = [(d, 8.0, 18.0) for d in range(5)]  # Mon-Fri 08:00-18:00


def bkk(y, mo, d, h, mi=0):
    """Bangkok local time -> naive UTC, like Odoo stores it."""
    return u.to_utc(datetime(y, mo, d, h, mi), BKK)


class TestOverlap(unittest.TestCase):
    def test_overlap_cases(self):
        a, b = bkk(2026, 12, 14, 9), bkk(2026, 12, 14, 10)
        self.assertTrue(u.overlaps(a, b, bkk(2026, 12, 14, 9, 30), bkk(2026, 12, 14, 11)))   # partial
        self.assertTrue(u.overlaps(a, b, bkk(2026, 12, 14, 8), bkk(2026, 12, 14, 12)))       # covers
        self.assertTrue(u.overlaps(a, b, bkk(2026, 12, 14, 9, 15), bkk(2026, 12, 14, 9, 45)))  # inside
        self.assertFalse(u.overlaps(a, b, bkk(2026, 12, 14, 10), bkk(2026, 12, 14, 11)))     # back to back
        self.assertFalse(u.overlaps(a, b, bkk(2026, 12, 14, 7), bkk(2026, 12, 14, 9)))       # ends at start


class TestWindows(unittest.TestCase):
    # 14 Dec 2026 is a Monday
    def test_inside_hours(self):
        self.assertTrue(u.fits_windows(bkk(2026, 12, 14, 8), bkk(2026, 12, 14, 18), WEEKDAYS_8_18, BKK))
        self.assertTrue(u.fits_windows(bkk(2026, 12, 14, 13), bkk(2026, 12, 14, 14), WEEKDAYS_8_18, BKK))

    def test_outside_hours(self):
        self.assertFalse(u.fits_windows(bkk(2026, 12, 14, 7, 30), bkk(2026, 12, 14, 9), WEEKDAYS_8_18, BKK))
        self.assertFalse(u.fits_windows(bkk(2026, 12, 14, 17), bkk(2026, 12, 14, 19), WEEKDAYS_8_18, BKK))
        self.assertFalse(u.fits_windows(bkk(2026, 12, 19, 10), bkk(2026, 12, 19, 11), WEEKDAYS_8_18, BKK))  # Saturday

    def test_lunch_break_split(self):
        split = [(0, 8.0, 12.0), (0, 13.0, 17.0)]
        self.assertTrue(u.fits_windows(bkk(2026, 12, 14, 10), bkk(2026, 12, 14, 12), split, BKK))
        self.assertFalse(u.fits_windows(bkk(2026, 12, 14, 11), bkk(2026, 12, 14, 14), split, BKK))

    def test_timezone_is_respected(self):
        # 08:00 Bangkok is 01:00 UTC. A naive check in UTC would wrongly refuse it.
        self.assertTrue(u.fits_windows(datetime(2026, 12, 14, 1), datetime(2026, 12, 14, 2), WEEKDAYS_8_18, BKK))
        # 06:00 UTC-stored booking at 23:00 UTC = 06:00 next day Bangkok -> outside
        self.assertFalse(u.fits_windows(datetime(2026, 12, 14, 23), datetime(2026, 12, 15, 0), WEEKDAYS_8_18, BKK))

    def test_full_day_window_until_midnight(self):
        self.assertTrue(u.fits_windows(bkk(2026, 12, 14, 22), bkk(2026, 12, 15, 0), [(0, 0.0, 24.0)], BKK))

    def test_no_windows_or_bad_range(self):
        self.assertFalse(u.fits_windows(bkk(2026, 12, 14, 9), bkk(2026, 12, 14, 10), [], BKK))
        self.assertFalse(u.fits_windows(bkk(2026, 12, 14, 10), bkk(2026, 12, 14, 9), WEEKDAYS_8_18, BKK))


class TestNextFreeSlot(unittest.TestCase):
    def test_empty_day_gives_requested_time(self):
        got = u.next_free_slot(timedelta(hours=1), bkk(2026, 12, 14, 9), WEEKDAYS_8_18, [], BKK)
        self.assertEqual(got, bkk(2026, 12, 14, 9))

    def test_skips_busy_blocks(self):
        busy = [(bkk(2026, 12, 14, 9), bkk(2026, 12, 14, 10)), (bkk(2026, 12, 14, 10), bkk(2026, 12, 14, 11, 30))]
        got = u.next_free_slot(timedelta(hours=1), bkk(2026, 12, 14, 9), WEEKDAYS_8_18, busy, BKK)
        self.assertEqual(got, bkk(2026, 12, 14, 11, 30))

    def test_uses_gap_that_is_big_enough(self):
        busy = [(bkk(2026, 12, 14, 9), bkk(2026, 12, 14, 10)), (bkk(2026, 12, 14, 10, 30), bkk(2026, 12, 14, 12))]
        got = u.next_free_slot(timedelta(minutes=30), bkk(2026, 12, 14, 9), WEEKDAYS_8_18, busy, BKK)
        self.assertEqual(got, bkk(2026, 12, 14, 10))
        got = u.next_free_slot(timedelta(hours=1), bkk(2026, 12, 14, 9), WEEKDAYS_8_18, busy, BKK)
        self.assertEqual(got, bkk(2026, 12, 14, 12))

    def test_rolls_to_next_open_day(self):
        # Friday 17:30, 1 hour needed -> Monday 08:00
        got = u.next_free_slot(timedelta(hours=1), bkk(2026, 12, 18, 17, 30), WEEKDAYS_8_18, [], BKK)
        self.assertEqual(got, bkk(2026, 12, 21, 8))

    def test_rounds_to_quarter_hour(self):
        got = u.next_free_slot(timedelta(hours=1), bkk(2026, 12, 14, 9, 7), WEEKDAYS_8_18, [], BKK)
        self.assertEqual(got, bkk(2026, 12, 14, 9, 15))

    def test_nothing_fits(self):
        self.assertIsNone(u.next_free_slot(timedelta(hours=11), bkk(2026, 12, 14, 8), WEEKDAYS_8_18, [], BKK))
        self.assertIsNone(u.next_free_slot(timedelta(hours=1), bkk(2026, 12, 14, 8), [], [], BKK))


class TestLifecycle(unittest.TestCase):
    def test_moves(self):
        self.assertTrue(u.can_move("requested", "confirmed"))
        self.assertTrue(u.can_move("confirmed", "completed"))
        self.assertTrue(u.can_move("confirmed", "cancelled"))
        self.assertFalse(u.can_move("cancelled", "confirmed"))
        self.assertFalse(u.can_move("completed", "cancelled"))
        self.assertFalse(u.can_move("requested", "completed"))


class TestDescribe(unittest.TestCase):
    def test_text(self):
        self.assertEqual(u.describe_windows([(0, 8.0, 18.5)]), "Mon 08:00-18:30")
        self.assertEqual(u.describe_windows([]), "no opening hours")


if __name__ == "__main__":
    unittest.main()
