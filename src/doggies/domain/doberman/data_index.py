"""データの目次 ``.doggies/index/data/ALL_INDEX.md`` の頭の文（LLM 不使用、#3501・Issue #90）。

置き場と行の形は共有の ``domain/common/index.py``、頭・並び・照合は 4 つの目次で共通の ``index_page`` にある。ここは
データに固有の頭の文だけを持つ。タグはフォルダに 1 つ（``2_Data/<フォルダ>/TAG.md``）で、1 行が 1 フォルダ。
"""

from __future__ import annotations

from doggies.domain.doberman.index_page import NAME as NAME  # 目次の名前は共通（#3493）
from doggies.domain.doberman.index_page import index_reldir

TYPE = "data"
RELDIR = index_reldir(TYPE)
TITLE = "2_Data のタグの一覧"
INTRO = (
    "doggies が 2_Data/ の各フォルダの TAG.md から機械で作った一覧です。1 行が 1 フォルダで、新しい順に並びます。"
    "探す言葉で検索し、当たったフォルダを開いてください。"
)
#: ユースケースの目次が言葉を当てる範囲（#3572）。
TEXTS_SCOPE = (
    "言葉は、各フォルダの場所と、TAG.md の値（名前・話題など）に当てている（全角と半角、大文字と小文字は区別しない）。"
)
