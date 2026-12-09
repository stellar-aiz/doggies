"""議事録の目次 ``.doggies/index/minutes/ALL_INDEX.md`` の頭の文（LLM 不使用、#3204・#3493・Issue #90）。

置き場と行の形は共有の ``domain/common/index.py``、頭・並び・照合は 4 つの目次で共通の ``index_page`` にある。ここは
議事録に固有の場所の前置き・頭の文と、ユースケースの目次が言葉を当てる範囲の文だけを持つ。
"""

from __future__ import annotations

from doggies.domain.doberman.index_page import index_reldir

TYPE = "minutes"
RELDIR = index_reldir(TYPE)
#: 場所の前置き（RunLog には ``Minutes/`` からの相対で残す）。
MINUTES_PREFIX = "1_Communication/Minutes/"
TITLE = "議事録のタグの一覧"
INTRO = (
    "doggies が各議事録の先頭のタグから機械で作った一覧です。1 行が 1 件で、新しい順に並びます。"
    "探す言葉で検索し、当たった行の場所の議事録を開いてください。"
)
#: ユースケースの目次が言葉を当てる範囲（#3572）。
TEXTS_SCOPE = (
    "言葉は、各議事録の場所と、先頭のタグの値（題名・参加者・話題など）に当てている"
    "（全角と半角、大文字と小文字は区別しない）。"
)
