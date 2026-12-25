"""#518 で受け取る集計を、固定標本の分母と照合する。"""

import argparse
import json
import math
import statistics
from pathlib import Path

from bilingual import hashes
from english_compare import TRIALS

REFERENCE = {
    "sample": dict(clips=100, words=969, names=1, numbers=1),
    "names": dict(clips=15, words=225, names=15, numbers=0),
    "numbers": dict(clips=15, words=201, names=0, numbers=23),
    "ja-en": dict(clips=10, words=122, jp=442),
    "en-ja": dict(clips=10, words=122, jp=442),
}


def check_group(name, group):
    ref = REFERENCE[name]
    if not all(type(v) is int and v >= 0 for v in group.values()) or not ref.items() <= group.items():
        raise ValueError("公開標本の件数または分母が異なります")
    if not group["failed"] <= group["empty"] <= ref["clips"] or group["matched"] > ref["words"]:
        raise ValueError("失敗・空出力・単語一致の集計が不正です")
    if "jp" in ref:
        if group["jp_matched"] > ref["jp"] or max(group["no_ja"], group["no_en"]) > ref["clips"]:
            raise ValueError("日英切替の集計が不正です")
    else:
        if group.get("replace", 0) + group.get("delete", 0) > ref["words"]:
            raise ValueError("置換と削除の合計が正解語数を超えています")
        if group["names_hit"] > ref["names"] or group["numbers_hit"] > ref["numbers"]:
            raise ValueError("名称または数詞の一致数が多すぎます")


def verify(report):
    if set(report) != {"english", "switch"}:
        raise ValueError("評価対象が異なります")
    for folder, names, count in TRIALS:
        data = report[folder]
        if data["input_sha256"] != hashes()[folder]:
            raise ValueError("入力が固定標本と異なります")
        expected = sorted((name, n) for name in names for n in range(1, count + 1))
        if sorted((row["engine"], row["trial"]) for row in data["trials"]) != expected:
            raise ValueError("試行の重複・欠落があります")
        for row in data["trials"]:
            check_row(folder, row)


def check_row(folder, row):
    if set(row["groups"]) != ({"sample", "names", "numbers"} if folder == "english" else {"ja-en", "en-ja"}):
        raise ValueError("標本の分類が異なります")
    for name, group in row["groups"].items():
        check_group(name, group)
    if not all(math.isfinite(row[k]) and row[k] > 0 for k in ("load_s", "total_s", "peak_rss")):
        raise ValueError("時間またはメモリが不正です")


def summarize(report):
    verify(report)
    for name in TRIALS[0][1]:
        rows = [r for r in report["english"]["trials"] if r["engine"] == name]
        groups = [r["groups"]["sample"] for r in rows]
        rates = [
            round(100 * sum(g.get(op, 0) for op in ("delete", "insert", "replace")) / g["words"], 2) for g in groups
        ]
        seconds = statistics.median(r["total_s"] for r in rows)
        mib = max(r["peak_rss"] for r in rows) / 2**20
        print(f"{name} 単語誤り率（%）{rates}、中央値 {seconds:.2f} 秒、最大常駐 {mib:.1f} MiB")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("summary", type=Path)
    summarize(json.loads(parser.parse_args().summary.read_text(encoding="utf-8-sig")))
