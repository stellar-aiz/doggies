"""公開2セットの集計表を保存する。各試行の原文は出力しない。"""

import argparse
import csv
import json
from pathlib import Path

import numpy as np
from rapidfuzz.distance import Levenshtein
from score import normalized, summarize


def errors(path, refs):
    rows = [json.loads(s) for s in path.read_text(encoding="utf-8").splitlines()][2:-1]
    return np.array([Levenshtein.distance(ref, normalized(row["text"])) for ref, row in zip(refs, rows, strict=True)])


def table(folder, group, engines):
    samples = json.loads((folder / "samples.json").read_text(encoding="utf-8"))
    if len(samples) != 100 or any(s["group"] != group for s in samples):
        raise ValueError("対象の公開標本を確認してください")
    refs = [normalized(s["ref"]) for s in samples]
    indices = np.random.default_rng(466).integers(0, len(samples), size=(10000, len(samples)))
    sizes = np.array(list(map(len, refs)))[indices].sum(axis=1)
    base = errors(folder / "apple-1.jsonl", refs)
    for engine in engines:
        path = folder / f"{engine}-1.jsonl"
        results = summarize(path)
        if results["engine"] != engine or results["n"] != len(samples):
            raise ValueError("想定した試行がありません")
        diff = errors(path, refs) - base
        pct = diff[indices].sum(axis=1) * 100 / sizes
        low, high = np.quantile(pct, [0.025, 0.975])
        yield dict(
            group=group,
            **results,
            delta_apple_pp=round(diff.sum() * 100 / sum(map(len, refs)), 3),
            lower_pp=round(low, 3),
            upper_pp=round(high, 3),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--large", action="store_true")
    args = parser.parse_args()
    engines = ["apple", "qwen", "kanaria", "haas"]
    if args.large:
        engines.append("qwen17")
    rows = [
        r
        for directory, name in [("public", "fleurs"), ("emotions", "jvnv")]
        for r in table(Path(directory), name, engines)
    ]
    with args.output.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
