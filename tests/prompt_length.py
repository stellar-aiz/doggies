"""指示文の字数の数え方（#3678 で Husky に、#3713 で Doberman にも使う）。

指示文は会話のたびに丸ごと読み込まれるので、犬ごとの字数のテストがこの数え方で上限を見張る。
"""

from __future__ import annotations

import re

#: 各犬の指示文の上限（#3679、#3713）。
LIMIT = 3000

_UNIT = re.compile(r"[A-Za-z0-9_]+|\S")


def count(text: str) -> int:
    """英数字と ``_`` の連なりは 1 つで 1 字、ほかの文字は 1 字ずつ。空白と改行は数えない。"""
    return len(_UNIT.findall(text))
