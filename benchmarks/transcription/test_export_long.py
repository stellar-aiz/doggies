"""公開用集計時の検証。"""

import unittest

from export_long import check_intervals


def interval(start, end):
    return dict(
        start_frame=start, end_frame=end, event="file_transcription_interval_done", ok=True, silent=False, engine="haas"
    )


class IntervalTest(unittest.TestCase):
    def test_complete(self):
        self.assertEqual(check_intervals([interval(0, 4), interval(4, 10)], 10), {"haas": 2})

    def test_missing_or_duplicate(self):
        for start in (3, 5):
            with self.assertRaises(ValueError):
                check_intervals([interval(0, 4), interval(start, 10)], 10)

    def test_incomplete(self):
        with self.assertRaises(ValueError):
            check_intervals([interval(0, 4)], 10)
        with self.assertRaises(ValueError):
            check_intervals([{**interval(0, 10), "ok": False}], 10)
