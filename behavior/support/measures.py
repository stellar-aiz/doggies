"""計測のうち OS に依らないもの（#3449。PR #3311 の ``win_probe.py`` から移した）。

製品の成果物を読み、Then が比べる値と、合否に使わない記録値を作る。標準ライブラリだけで書く。
"""

from __future__ import annotations

import difflib
import re
import unicodedata
import wave
from collections.abc import Sequence
from pathlib import Path
from typing import Any


def keyword_hit_ratio(text: str, keywords: Sequence[str]) -> float:
    """台本のキーワードのうち、``text`` に含まれるものの割合（0.0〜1.0）。"""
    if not text or not keywords:
        return 0.0
    return sum(1 for k in keywords if k in text) / len(keywords)


def wav_format(path: Path) -> dict[str, Any]:
    """WAV の形式（チャンネル数・サンプリング周波数・ビット数・長さ）。"""
    with wave.open(str(path), "rb") as w:
        frames, rate = w.getnframes(), w.getframerate()
        return {
            "channels": w.getnchannels(),
            "sample_rate": rate,
            "bits": w.getsampwidth() * 8,
            "seconds": round(frames / rate, 2) if rate else 0.0,
        }


_KANJI_DIGITS = {"〇": 0, "零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_KANJI_UNITS = {"十": 10, "百": 100, "千": 1000}
_KANJI_NUMBER_RE = re.compile("[〇零一二三四五六七八九十百千]+")
_DROP_CHARS = set("、。，．,.・「」『』（）()［］[]！？!?…‥ー－-—～~：:；; 　\t\r\n")


def _kanji_number(text: str) -> str:
    """「十二」「三百」「二〇二六」のような漢数字をアラビア数字にする（万以上の位は扱わない）。"""
    total, current = 0, 0
    for ch in text:
        if ch in _KANJI_DIGITS:
            current = current * 10 + _KANJI_DIGITS[ch]
        else:
            total += (current or 1) * _KANJI_UNITS[ch]
            current = 0
    return str(total + current)


def normalize_for_cer(text: str) -> str:
    """誤り率を測る前に表記をそろえる。

    製品の注記の行（``【`` で始まる）を外し、NFKC（全角→半角）、話者や時刻の ``[...]`` を外し、
    句読点・空白を外し、漢数字をアラビア数字にする（「十二月三日」と「12月3日」を同じとみなす）。
    """
    text = "\n".join(line for line in (text or "").splitlines() if not line.lstrip().startswith("【"))
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"\[[^\]]*\]", "", text)
    text = _KANJI_NUMBER_RE.sub(lambda m: _kanji_number(m.group(0)), text)
    return "".join(ch for ch in text if ch not in _DROP_CHARS)


def _levenshtein(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def char_error_rate(reference: str, hypothesis: str, *, max_diffs: int = 20) -> dict[str, Any]:
    """台本（``reference``）に対する文字起こし（``hypothesis``）の文字の誤り率と、違った箇所。

    誤り率 = 置き換え・抜け・余計な文字の数（編集距離）÷ 台本の文字数（そろえた後）。
    違った箇所は ``difflib`` の並びで最大 ``max_diffs`` 個（台本 → 文字起こし）。記録だけに使い、合否にはしない。
    """
    ref, hyp = normalize_for_cer(reference), normalize_for_cer(hypothesis)
    distance = _levenshtein(ref, hyp)
    diffs = [
        {"op": op, "script": ref[i1:i2], "recognized": hyp[j1:j2]}
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ref, hyp, autojunk=False).get_opcodes()
        if op != "equal"
    ]
    return {
        "cer": round(distance / len(ref), 4) if ref else None,
        "edits": distance,
        "script_chars": len(ref),
        "recognized_chars": len(hyp),
        "diffs": diffs[:max_diffs],
        "diffs_total": len(diffs),
    }
