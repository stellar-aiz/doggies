"""英語比較で試行の取り違えや集計誤りを見逃さない。"""

import unittest

from bilingual import hashes
from english_compare import TRIALS
from verify_english import REFERENCE, verify


def example():
    report = {}
    for folder, names, n in TRIALS:
        trials = []
        for name in names:
            for i in range(1, n + 1):
                groups = {}
                for k, ref in REFERENCE.items():
                    if ("jp" in ref) != (folder == "switch"):
                        continue
                    counts = dict(**ref, empty=0, failed=0, matched=ref["words"])
                    if folder == "switch":
                        counts.update(jp_matched=0, no_en=0, no_ja=10)
                    else:
                        counts.update(names_hit=0, numbers_hit=0)
                    groups[k] = counts
                trials.append(dict(engine=name, trial=i, groups=groups, total_s=2, load_s=1, peak_rss=100))
        report[folder] = dict(input_sha256=hashes()[folder], trials=trials)
    return report


class Comparison(unittest.TestCase):
    def test_complete(self):
        verify(example())

    def test_duplicate(self):
        report = example()
        report["english"]["trials"][1]["trial"] = 1
        with self.assertRaises(ValueError):
            verify(report)

    def test_wrong_audio(self):
        report = example()
        report["switch"]["input_sha256"] = report["english"]["input_sha256"]
        with self.assertRaises(ValueError):
            verify(report)

    def test_bad_numbers(self):
        for key, value in [("words", 968), ("delete", 970), ("empty", 101), ("names_hit", 2)]:
            report = example()
            report["english"]["trials"][0]["groups"]["sample"][key] = value
            with self.assertRaises(ValueError):
                verify(report)

    def test_bad_time(self):
        report = example()
        report["english"]["trials"][0]["total_s"] = float("nan")
        with self.assertRaises(ValueError):
            verify(report)
