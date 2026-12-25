"""試験専用の架空の文字列で、字幕との照合方法を確かめる。"""

import unittest
from meeting_score import PATTERNS, match_tokens


class MeetingScoreTest(unittest.TestCase):
    def test_amount(self):
        self.assertEqual(match_tokens(PATTERNS["number"], "１５万円と15万円", "15万円"), (1, 2))
        self.assertEqual(match_tokens(PATTERNS["number"], "1.5万円", "15万円"), (0, 1))

    def test_surface(self):
        self.assertEqual(match_tokens(PATTERNS["name_like"], "田中さん", "田中氏"), (1, 1))
        self.assertEqual(match_tokens(PATTERNS["latin"], "ＡＢＣ", "abc"), (1, 1))

    def test_kanji(self):
        from meeting_score import digit_variant

        self.assertEqual(digit_variant("二〇二六年十月二十三日"), "2026年10月23日")
        self.assertEqual(digit_variant("十五万円"), "15万円")
        self.assertEqual(digit_variant("三十人"), "30人")

    def test_boundaries(self):
        from meeting_prepare import RATE, intervals, parse_vtt

        cues = parse_vtt("WEBVTT\n\n00:00:01.000 --> 00:00:16.000\n甲\n\n00:00:18.000 --> 00:00:21.000\n乙\n")
        self.assertEqual(list(intervals(cues, 22 * RATE)), [(0, 17 * RATE, "甲"), (17 * RATE, 22 * RATE, "乙")])
