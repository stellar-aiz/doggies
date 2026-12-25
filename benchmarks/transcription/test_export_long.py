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


class SummaryTest(unittest.TestCase):
    def setUp(self):
        import json
        from pathlib import Path

        path = Path(__file__).resolve().parents[2] / "docs/history/asr-466/mac.json"
        self.report = json.loads(path.read_text(encoding="utf-8"))

    def test_os(self):
        from verify_summary import verify

        verify(self.report, "macOS")
        with self.assertRaises(ValueError):
            verify(self.report, "Windows")

    def test_median(self):
        from verify_summary import verify

        self.report["current"]["median_s"] += 1
        with self.assertRaises(ValueError):
            verify(self.report, "macOS")

    def test_mixed(self):
        from verify_summary import verify

        self.report["kanaria"]["trials"][1]["routes"] = {"haas": 181}
        with self.assertRaises(ValueError):
            verify(self.report, "macOS")
