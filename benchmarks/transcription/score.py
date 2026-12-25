"""手元の認識結果を集計する。共有用の出力に原文や認識文を含めない。"""

import argparse
import json
import re
import unicodedata
from collections import Counter
from functools import lru_cache
from math import isfinite
from pathlib import Path

import pykakasi
from rapidfuzz.distance import Levenshtein

converter = pykakasi.kakasi()


def normalized(text):
    return "".join(
        c
        for c in unicodedata.normalize("NFKC", text).casefold()
        if not c.isspace() and not unicodedata.category(c).startswith("P")
    )


@lru_cache(maxsize=4096)
def reading(text):
    return "".join(item["hira"] for item in converter.convert(text))


def measure(ref, text, error):
    ref_norm, hyp = normalized(ref), normalized(text)
    c = Counter(
        n=1,
        failed=int(bool(error)),
        empty=int(not text.strip()),
        repetition=int(error == "OutputRepetition" or bool(re.search(r"(.{2,24}?)\1{3,}", hyp))),
    )
    if not ref_norm:
        c.update(silence=1, false_speech=int(bool(hyp)))
        return c
    c["missing"] = int(not hyp)
    for key, expected, actual in [
        ("raw", ref, text),
        ("norm", ref_norm, hyp),
        ("kana", reading(ref_norm), reading(hyp)),
    ]:
        c[key + "_n"] = len(expected)
        c[key + "_errors"] = Levenshtein.distance(expected, actual)
    c["deleted"] = sum(op.tag == "delete" for op in Levenshtein.editops(ref_norm, hyp))
    return c


def summarize(path):
    rows = json.loads((path.parent / "samples.json").read_text(encoding="utf-8"))
    info, load, *attempts, end = [json.loads(s) for s in path.read_text(encoding="utf-8").splitlines()]
    if "total_s" not in end or len(rows) != info["count"]:
        raise ValueError("未完了の試行です")
    if info["engine"] not in ("apple", "qwen", "qwen17", "kanaria", "haas") or type(info["trial"]) is not int:
        raise ValueError("認識方式または試行番号が不明です")
    metrics = {"load_s": load["load_s"], "total_s": end["total_s"], "peak_rss": end["peak_rss"]}
    for key, value in metrics.items():
        if key == "load_s" and value is None:
            continue
        if type(value) not in (float, int) or not isfinite(value) or value < 0:
            raise ValueError("計測値が不正です")
    c = Counter()
    for row, attempt in zip(rows, attempts, strict=True):
        if row["id"] != attempt["id"]:
            raise ValueError("標本IDが一致しません")
        c.update(measure(row["ref"], attempt["text"], attempt["error"]))
        c.update(audio_s=attempt["seconds"], inference_s=attempt["elapsed"])
    for key in ("raw", "norm", "kana"):
        if c[key + "_n"]:
            c[key + "_cer"] = round(100 * c[key + "_errors"] / c[key + "_n"], 3)
    return dict(
        engine=info["engine"], trial=info["trial"], **metrics, **c, rtf=round(c["inference_s"] / c["audio_s"], 5)
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("runs", nargs="+", type=Path)
    for path in parser.parse_args().runs:
        print(json.dumps(summarize(path)))
