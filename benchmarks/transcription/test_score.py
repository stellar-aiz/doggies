"""検証用の既知の正解と誤りを照合する。"""

import unittest

from score import measure


class ScoreTest(unittest.TestCase):
    def test_notation(self):
        result = measure("Ａ１。", "a1", None)
        self.assertEqual(result["raw_errors"], 3)
        self.assertEqual(result["norm_errors"], 0)

    def test_missing(self):
        result = measure("田中", "", "TimeoutExpired")
        for key in ["n", "missing", "failed", "empty"]:
            self.assertEqual(result[key], 1)
        self.assertEqual(result["deleted"], 2)
        self.assertEqual(result["norm_errors"], 2)

    def test_silence(self):
        result = measure("", "はい", None)
        self.assertEqual(result["false_speech"], 1)
        self.assertNotIn("norm_n", result)

    def test_repeat(self):
        self.assertEqual(measure("確認", "確認" * 4, None)["repetition"], 1)

    def test_incomplete(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from score import summarize

        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "samples.json").write_text('[{"id":"1","ref":"abc"}]')
            path = root / "apple-1.jsonl"
            records = [
                {"count": 1, "engine": "apple", "trial": 1},
                {"load_s": None, "private": "abc"},
                {"id": "1", "text": "", "error": "TimeoutExpired", "elapsed": 1, "seconds": 2},
            ]
            path.write_text("".join(json.dumps(r) + "\n" for r in records))
            with self.assertRaises(ValueError):
                summarize(path)
            with path.open("a") as stream:
                print(json.dumps({"total_s": 1, "peak_rss": 500, "text": "secret"}), file=stream)
            result = summarize(path)
            self.assertEqual(result["failed"], 1)
            self.assertEqual(result["norm_cer"], 100)
            self.assertNotIn("abc", json.dumps(result))
            self.assertNotIn("secret", json.dumps(result))


class PublicReportTest(unittest.TestCase):
    def test_report_links_comparison_chart(self):
        """公開標本の比較図とレポートからの参照を一緒に検査する。"""
        from pathlib import Path

        history = Path(__file__).resolve().parents[2] / "docs/history"
        report = (history / "20261223_asr.md").read_text(encoding="utf-8")
        chart = "asr-466/public.png"
        self.assertIn(f"]({chart})", report)
        with (history / chart).open("rb") as stream:
            self.assertEqual(stream.read(16), b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
