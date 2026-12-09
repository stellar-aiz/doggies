"""データの目次 ``.doggies/index/data/ALL_INDEX.md`` の置き場と頭（LLM 不使用、#3501・Issue #90）。

行の形と並び・最新の印は 3 つの目次で共通で、``index_page`` にある。ここはデータに固有の置き場・頭の文だけを持つ。
札はフォルダに 1 つ（``2_Data/<フォルダ>/TAG.md``）で、1 行が 1 フォルダ。
"""

from __future__ import annotations

from doggies.domain.doberman.index_page import NAME as NAME  # 目次の名前は共通（#3493）

TYPE = "data"
RELDIR = ".doggies/index/data"
TITLE = "2_Data の札の一覧"
INTRO = (
    "doggies が 2_Data/ の各フォルダの TAG.md から機械で作った一覧です。1 行が 1 フォルダで、新しい順に並びます。"
    "探す言葉で検索し、当たったフォルダを開いてください。"
)
#: ユースケースの目次が言葉を当てる範囲（#3572）。
TEXTS_SCOPE = "言葉は、各フォルダの場所と、TAG.md の名前・話題に当てている（全角と半角、大文字と小文字は区別しない）。"
