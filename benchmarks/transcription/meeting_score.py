"""既存字幕との一致を確認する。字幕を人手校正済みの正解とはみなさない。"""

import argparse
import itertools
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path

from rapidfuzz.distance import Levenshtein
from score import normalized, summarize

PATTERNS = {
    "name_like": r"[一-龥ァ-ヴー]{2,6}(?=さん|氏|様|君)",
    "number": r"[0-9]+(?:[.][0-9]+)?(?:億円|万円|円|%|歳|時|分|日|月|年|人|件|倍)?",
    "latin": r"[a-z]{2,}",
}
ENGINES = ("apple", "qwen", "kanaria", "haas")


def match_tokens(pattern, ref, hyp):
    """同一区間内の一致のみ。重複する語は出現回数まで数える。"""

    def tokens(value):
        return Counter(re.findall(pattern, unicodedata.normalize("NFKC", value).casefold()))

    expected = tokens(ref)
    return sum((expected & tokens(hyp)).values()), sum(expected.values())


def digit_variant(text):
    """表記差の感度分析用。数字の列と二桁までの十進表記だけを変換する。"""

    def replace(match):
        token = match.group().translate(str.maketrans("〇一二三四五六七八九零", "01234567890"))
        if "十" not in token:
            return token
        if re.fullmatch(r"[1-9]?十[1-9]?", token):
            left, right = token.split("十")
            return (left or "1") + (right or "0")
        return match.group()

    return re.sub("[〇一二三四五六七八九零十]+", replace, text)


def compare(folder):
    rows = json.loads((folder / "samples.json").read_text(encoding="utf-8"))
    if any(row["group"] != "meeting" for row in rows):
        raise ValueError("会議用の標本を指定してください")
    ref = normalized("".join(row["ref"] for row in rows))
    if not ref:
        raise ValueError("字幕がありません")
    texts = {}
    comparison = {}
    durations = None
    for engine in ENGINES:
        path = folder / f"{engine}-1.jsonl"
        summary = summarize(path)
        if summary["engine"] != engine or summary["trial"] != 1:
            raise ValueError("指定した試行が見つかりません")
        attempts = [json.loads(s) for s in path.read_text(encoding="utf-8").splitlines()[2:-1]]
        lengths = [r["seconds"] for r in attempts]
        if durations is not None and durations != lengths:
            raise ValueError("方式間で区間の長さが一致しません")
        durations = lengths
        texts[engine] = normalized("".join(a["text"] for a in attempts))
        result = {key: summary[key] for key in ("n", "failed", "empty", "repetition", "total_s", "audio_s", "peak_rss")}
        result["distance_pct"] = round(100 * Levenshtein.distance(ref, texts[engine]) / len(ref), 2)
        for label, pattern in PATTERNS.items():
            pairs = [match_tokens(pattern, r["ref"], a["text"]) for r, a in zip(rows, attempts, strict=True)]
            result[label] = dict(matched=sum(a for a, _ in pairs), reference=sum(b for _, b in pairs))
        result["number_variant_matches"] = sum(
            match_tokens(PATTERNS["number"], r["ref"], digit_variant(a["text"]))[0]
            for r, a in zip(rows, attempts, strict=True)
        )
        comparison[engine] = result
    distances = {}
    for a, b in itertools.combinations(ENGINES, 2):
        distances[a + "_" + b] = round(100 * Levenshtein.normalized_distance(texts[a], texts[b]), 2)
    return dict(reference_characters=len(ref), comparison=comparison, pairwise_pct=distances)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    print(json.dumps(compare(parser.parse_args().folder), indent=2))
