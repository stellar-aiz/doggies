"""議事録の目次 ``.doggies/index/minutes/ALL_INDEX.md`` の置き場と頭（LLM 不使用、#3204・#3493・Issue #90）。

行の形と並び・最新の印は 3 つの目次で共通で、``index_page`` にある。ここは議事録に固有の置き場・場所の前置き・頭の
文と、議事録の frontmatter を読む ``split_frontmatter``（議事録の移動が会議の番号を読むのに使う）だけを持つ。
"""

from __future__ import annotations

import yaml


TYPE = "minutes"
RELDIR = ".doggies/index/minutes"
#: 場所の前置き（議事録の場所は ``Minutes/`` からの相対で持つ）。
MINUTES_PREFIX = "1_Communication/Minutes/"
TITLE = "議事録の札の一覧"
INTRO = (
    "doggies が各議事録の先頭の札から機械で作った一覧です。1 行が 1 件で、新しい順に並びます。"
    "探す言葉で検索し、当たった行の場所の議事録を開いてください。"
)
#: ユースケースの目次が言葉を当てる範囲（#3572）。
TEXTS_SCOPE = (
    "言葉は、各議事録の場所と、先頭の札の題名・参加者・話題に当てている（全角と半角、大文字と小文字は区別しない）。"
)


def split_frontmatter(text: str) -> tuple[dict | None, str | None, str]:
    """先頭の frontmatter・読めなかった理由・本文を返す。frontmatter が無ければ ``(None, None, text)``。"""
    lines = text.removeprefix("﻿").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines[0] != "---":
        return None, None, text
    end = next((i for i, line in enumerate(lines[1:], 1) if line in ("---", "...")), None)
    if end is None:
        return None, "unterminated", text
    body = "\n".join(lines[end + 1 :])
    try:
        data = yaml.load("\n".join(lines[1:end]), Loader=yaml.BaseLoader)
    except yaml.YAMLError:
        return None, "invalid_yaml", body
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return None, "not_mapping", body
    return data, None, body
