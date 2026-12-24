"""公開英語会議と日英切替の区間を照合し、原文を含まない提出用集計を作る。"""

import hashlib
import json
import re
from collections import Counter, defaultdict

from rapidfuzz.distance import Levenshtein, LCSseq
from bilingual import hashes, NAMES, NUMBERS, ROOT, words


def japanese(text):
    return re.findall(r"[ぁ-んァ-ヶ一-龥々ー]", text)


def score(ref, hyp, error):
    counts = Counter(clips=1, failed=int(bool(error)), empty=int(not hyp.strip()))
    en = words(ref["en"])
    actual = words(hyp)
    counts["words"] = len(en)
    counts["matched"] = LCSseq.similarity(en, actual)
    if ref["ja"]:
        jp = japanese(ref["ja"])
        counts["jp"] = len(jp)
        counts["jp_matched"] = LCSseq.similarity(jp, japanese(hyp))
        counts["no_en"] = int(not counts["matched"])
        counts["no_ja"] = int(not counts["jp_matched"])
    else:
        for op in Levenshtein.editops(en, actual):
            counts[op.tag] += 1
        for label, terms in [("names", NAMES), ("numbers", set(NUMBERS[2:]))]:
            wanted = Counter(t for t in en if t in terms)
            counts[label] = wanted.total()
            counts[label + "_hit"] = (wanted & Counter(actual)).total()
    return counts


def trial(folder, name, n):
    path = ROOT / folder
    rows = json.loads((path / "samples.json").read_text(encoding="utf-8"))
    header, load, *records, end = map(json.loads, (path / f"{name}-{n}.jsonl").read_text(encoding="utf-8").splitlines())
    if (header["engine"], header["trial"], header["count"], header["threads"]) != (name, n, len(rows), 4):
        raise ValueError("測定条件が違います")
    groups = defaultdict(Counter)
    for row, item in zip(rows, records, strict=True):
        if row["id"] != item["id"]:
            raise ValueError("区間が一致しません")
        groups[row["group"]].update(score(row, item["text"], item["error"]))
    if not end["total_s"] > 0 or not end["peak_rss"] > 0:
        raise ValueError("計測値がありません")
    return dict(
        engine=name,
        trial=n,
        load_s=float(load["load_s"]),
        total_s=float(end["total_s"]),
        peak_rss=int(end["peak_rss"]),
        groups=groups,
    )


def fingerprint(path):
    h = hashlib.sha256()
    manifest = path / "samples.json"
    h.update(manifest.read_bytes().replace(b"\r\n", b"\n"))
    for row in json.loads(manifest.read_text(encoding="utf-8")):
        h.update((path / row["file"]).read_bytes())
    return h.hexdigest()


def export():
    report = {}
    for folder, names, count in [
        ("english", ["moon", "qwen-en"], 3),
        ("switch", ["moon", "haas", "qwen", "qwen-en"], 1),
    ]:
        stamp = fingerprint(ROOT / folder)
        expected = hashes()[folder]
        if stamp != expected:
            raise ValueError("公開標本が異なります")
        report[folder] = dict(
            input_sha256=stamp, trials=[trial(folder, name, n) for name in names for n in range(1, count + 1)]
        )
    with (ROOT / "bilingual-summary.json").open("x", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    export()
