"""評価用の仮の候補行を使い、製品の言語選択と代替動作を確認する。"""

import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from bilingual_report import score

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2] / "src"), *sys.path]):
    from doggies.models import transcription as t
    from doggies.services import file_transcription as ft


class Routing(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # 評価当時の候補を固定し、製品側での標準方式の変更や並び順に依存させない。
        post = frozenset({t.Purpose.POST_MEETING})
        self.apple = t.Recognizer("doggies-speech", None, None, post, t.FIXED_20)
        self.qwen = t.Recognizer("transcribe-cpp", "qwen3-asr-0.6b", frozenset({"ja", "en"}), post, t.SNAP_25)
        self.haas = replace(self.qwen, runtime="haas", model="haas", languages=frozenset({"ja"}))
        self.moon = replace(self.qwen, runtime="moon", model="moon", languages=frozenset({"en"}))
        self.rows = (self.apple, self.haas, self.moon)

    def test_languages(self):
        for lang, expected, other in [("en", self.moon, self.haas), ("ja", self.haas, self.moon)]:
            for missing in [(), (self.apple,), (self.apple, expected)]:
                with patch.object(t, "RECOGNIZERS", self.rows):
                    plan = t.resolve(
                        t.Purpose.POST_MEETING,
                        lang,
                        lambda r, missing=missing: t.Unready("未準備", True) if r in missing else None,
                    )
                self.assertEqual(plan.candidates, (self.apple, expected))
                self.assertEqual(plan.chosen, next((r for r in plan.candidates if r not in missing), None))
                self.assertEqual([(d.recognizer, d.reason) for d in plan.dropped], [(other, "language")])

    async def test_empty_and_wrong_text(self):
        for rec, lang in [(self.haas, "ja"), (self.moon, "en")]:
            for keep in [False, True]:
                for output in [None, "", "誤認識"]:
                    calls = []

                    async def fake(path, language, row, held, calls=calls, rec=rec, output=output):
                        calls.append(row)
                        text = {self.apple: None, rec: output, self.qwen: "代替"}[row]
                        return t.FileRun(text, row.runtime, returncode=1 if text is None else 0)

                    rows = (self.apple, rec, self.qwen) if keep else (self.apple, rec)
                    runtimes = {r.runtime: replace(ft._RUNTIMES[self.apple.runtime], run=fake) for r in rows}
                    with patch.dict(ft._RUNTIMES, runtimes):
                        result = await ft.run_file(Path(__file__), language=lang, recognizers=rows)
                    self.assertEqual(result.text, output or ("代替" if keep else output))
                    self.assertEqual(calls, list(rows[:2] if output else rows))


class Scoring(unittest.TestCase):
    def test_failure(self):
        c = score({"en": "two items", "ja": ""}, "", "RuntimeError")
        self.assertEqual((c["delete"], c["failed"], c["empty"]), (2, 1, 1))

    def test_normalization(self):
        c = score({"en": "Two Java", "ja": ""}, "2, JAVA!", None)
        self.assertEqual((c["matched"], c["numbers_hit"], c["names_hit"]), (2, 1, 1))

    def test_order(self):
        c = score({"en": "red blue", "ja": "文字"}, "blue red", None)
        self.assertEqual((c["matched"], c["no_ja"]), (1, 1))
