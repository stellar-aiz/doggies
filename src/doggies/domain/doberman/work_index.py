"""作業の目次 ``.doggies/index/work/ALL_INDEX.md`` の頭の文（LLM 不使用、#3210・#3569・Issue #90）。

置き場と行の形は共有の ``domain/common/index.py``、頭・並び・照合は 4 つの目次で共通の ``index_page`` にある。ここは
作業に固有の場所の前置き・頭の文だけを持つ。前の作業・使ったルーチンは ID で載るので、後継は前の作業の ID で、
ルーチンから作った作業はルーチンの ID で検索すれば当たる（列は作らない）。
"""

from __future__ import annotations

from doggies.domain.doberman.index_page import index_reldir

TYPE = "work"
RELDIR = index_reldir(TYPE)
#: 場所の前置き（RunLog には ``3_Work/`` からの相対で残す）。
WORK_PREFIX = "3_Work/"
TITLE = "作業のタグの一覧"
INTRO = (
    "doggies が 3_Work/ の各作業フォルダの TAG.md から機械で作った一覧です。1 行が 1 作業で、新しい順に並びます。"
    "探す言葉で検索し、当たった行の作業フォルダの TAG.md と成果物を開いてください。"
)
#: ユースケースの目次が言葉を当てる範囲（#3572）。
TEXTS_SCOPE = (
    "言葉は、各作業フォルダの場所と、TAG.md の値（報告対象・話題など）に当てている"
    "（全角と半角、大文字と小文字は区別しない）。"
)
