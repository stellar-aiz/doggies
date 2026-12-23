"""受け取った集計ファイルの試行条件を照合する。原文や音声は不要。"""

import argparse
import json
import math
import statistics
from pathlib import Path


def positive(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def verify_row(row, engine, system, machine, intervals):
    windows = system == "Windows"
    split, limit = ("snap_to_silence", 25) if windows else ("fixed", 20)
    if row["engine"] != engine or not row["os"].startswith(system + "-"):
        raise ValueError("認識方式か OS が異なります")
    machine.add((row["os"], row["logical_processors"], row["ram"]))
    if (row["split"], row["limit_s"]) != (split, limit) or row["audio_s"] != 3605.58 or row["norm_n"] != 13319:
        raise ValueError("音声長、正解文字数、分割条件が固定標本と異なります")
    if row["complete"] is not True or row["failed"] or row["reused"]:
        raise ValueError("未完了または途中結果の再利用があります")
    if not positive(row["total_s"]) or not positive(row["peak_rss"]) or row["norm_errors"] < 0:
        raise ValueError("計測値が不正です")
    routes = row["routes"]
    allowed = {"transcribe-cpp"} if windows else {"doggies-speech", "transcribe-cpp"}
    if engine != "current":
        allowed = {engine}
    if (
        not (set(routes) & allowed)
        or set(routes) - allowed - {"silent"}
        or not all(positive(n) for n in routes.values())
    ):
        raise ValueError("区間の認識方式または件数が不正です")
    intervals.add(sum(routes.values()))
    if engine != "current" and row["threads"] != [4]:
        raise ValueError("候補のスレッド数が異なります")


def verify(report, system):
    expected = {"current", "haas", "kanaria"}
    if set(report) != expected:
        raise ValueError("比較対象が3方式揃っていません")
    machine = set()
    intervals = set()
    for engine, data in report.items():
        rows = data["trials"]
        if len(rows) != 3 or sorted(r["trial"] for r in rows) != [1, 2, 3]:
            raise ValueError(f"{engine} の試行番号が不正です")
        for row in rows:
            verify_row(row, engine, system, machine, intervals)
        if data["median_s"] != statistics.median(r["total_s"] for r in rows) or data["maximum_rss"] != max(
            r["peak_rss"] for r in rows
        ):
            raise ValueError("中央値または最大常駐メモリの集計に誤りがあります")
    if len(machine) != 1 or len(intervals) != 1:
        raise ValueError("試行間で端末条件または区間数が一致しません")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("summary", type=Path)
    parser.add_argument("--os", choices=["Windows", "macOS"], required=True)
    args = parser.parse_args()
    verify(json.loads(args.summary.read_text(encoding="utf-8-sig")), args.os)
    print("3方式9試行の条件と集計値が一致しました")
