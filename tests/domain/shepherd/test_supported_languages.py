"""``SUPPORTED_LANGUAGES`` と言語テーブルの drift ガード（#1943）。

会議中の助言の言語テーブル（文字数の目安・出力言語の名前）は #3185 で無くなった。残るのは
SpeechAnalyzer へ渡す BCP-47 の対応表だけで、言語追加時の定義漏れをここで検出する。
"""

from __future__ import annotations

import pytest

from doggies.domain.shepherd.types import SUPPORTED_LANGUAGES, _ISO_TO_BCP47, to_bcp47


@pytest.mark.parametrize("lang", SUPPORTED_LANGUAGES)
def test_bcp47_defined(lang: str):
    assert lang in _ISO_TO_BCP47


def test_unknown_language_passes_through():
    assert to_bcp47("fr") == "fr"
