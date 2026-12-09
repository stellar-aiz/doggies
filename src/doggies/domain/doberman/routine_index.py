"""ルーチンの目次 ``.doggies/index/routine/ALL_INDEX.md`` の頭の文（LLM 不使用、Issue #90）。

置き場と行の形は共有の ``domain/common/index.py``、頭・並び・照合は 4 つの目次で共通の ``index_page`` にある。ここは
ルーチンに固有の置き場の前置き・頭の文だけを持つ。タグはルーチンのフォルダに 1 つ（``3_Work/Routine/<名前>/TAG.md``）
で、書くのは ``work routine-id``。Doberman は書かず、集めて目次にし、作業の「使ったルーチン」の指す先と照らす。
"""

from __future__ import annotations

from doggies.domain.doberman.index_page import index_reldir

TYPE = "routine"
RELDIR = index_reldir(TYPE)
#: ルーチンのフォルダの置き場（案件からの相対）。中のフォルダ 1 つが 1 ルーチン。
ROUTINES_PREFIX = "3_Work/Routine/"
TITLE = "ルーチンのタグの一覧"
INTRO = (
    "doggies が 3_Work/Routine/ の各ルーチンのフォルダの TAG.md から機械で作った一覧です。1 行が 1 ルーチンです。"
    "探す言葉や ID で検索し、当たった行のフォルダの SKILL.md を開いてください。"
)
