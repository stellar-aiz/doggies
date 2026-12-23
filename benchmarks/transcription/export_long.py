"""固定の公開音声で実施した長時間試験を検査し、共有用の集計値だけを書く。"""

import argparse
import hashlib
import json
import statistics
import wave
from collections import Counter
from pathlib import Path

from rapidfuzz.distance import Levenshtein
from score import normalized

AUDIO_SHA256 = "e2a87a0abab404437c4dab24ed7abbc6add4d3b3d7ab72f0245db67f5c9a5307"


def check_audio(audio):
    with audio.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != AUDIO_SHA256:
            raise ValueError("固定の公開音声と一致しません")
    with wave.open(str(audio)) as source:
        return source.getnframes()


def check_intervals(rows, frames):
    start = 0
    routes = Counter()
    for r in rows:
        if r["start_frame"] != start or r["end_frame"] <= start:
            raise ValueError("区間に欠落または重複があります")
        if r["event"] != "file_transcription_interval_done" or r["ok"] is not True:
            raise ValueError("区間の処理が完了していません")
        routes["silent" if r["silent"] else r["engine"]] += 1
        start = r["end_frame"]
    if start != frames:
        raise ValueError("音声末尾まで到達していません")
    return dict(routes)


def read_trial(folder, engine, trial, ref):
    directory = folder / f"hour-{engine}-{trial}"
    record = json.loads((directory / "local.json").read_text())
    frames = check_audio(directory / "audio.wav")
    routes = check_intervals(json.loads((directory / "intervals.json").read_text()), frames)
    if (
        record["audio_sha256"] != AUDIO_SHA256
        or record["engine"] != engine
        or record["trial"] != trial
        or not record["complete"]
        or record["failed"]
        or record["reused"]
        or record["routes"] != routes
    ):
        raise ValueError(f"試行条件が不一致です {engine} {trial}")
    allowed = {"doggies-speech", "transcribe-cpp"} if engine == "current" else {engine}
    if set(routes) - allowed - {"silent"} or not set(routes) & allowed:
        raise ValueError("予定外の認識器が使われました")
    hyp = normalized((directory / "transcript.txt").read_text(encoding="utf-8"))
    keys = (
        "engine",
        "trial",
        "os",
        "logical_processors",
        "ram",
        "split",
        "limit_s",
        "threads",
        "audio_s",
        "load_s",
        "total_s",
        "peak_rss",
        "system_cpu_pct",
        "routes",
        "failed",
        "empty",
        "reused",
        "complete",
    )
    return {**{k: record[k] for k in keys}, "norm_n": len(ref), "norm_errors": Levenshtein.distance(ref, hyp)}


def export(folder):
    check_audio(folder / "hour.wav")
    ref = normalized((folder / "hour.ref").read_text(encoding="utf-8"))
    if not ref:
        raise ValueError("正解文がありません")
    report = {}
    for engine in ("current", "kanaria", "haas"):
        rows = [read_trial(folder, engine, n, ref) for n in (1, 2, 3)]
        report[engine] = dict(
            trials=rows,
            median_s=statistics.median(r["total_s"] for r in rows),
            maximum_rss=max(r["peak_rss"] for r in rows),
        )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = export(Path.cwd())
    with args.output.open("x", encoding="utf-8") as dest:
        json.dump(result, dest, indent=2)
        dest.write("\n")
