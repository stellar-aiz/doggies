"""Husky の指示文の字数の上限（#3678、#3679 で 3,000 字）。

指示文は会話のたびに丸ごと読み込まれるので、決まりを足すたびに伸びないよう上限で止める。
"""

from __future__ import annotations

from doggies.services.llm.manifest import load_stage_manifest

from tests.prompt_length import LIMIT, count


def test_count_treats_a_word_as_one_and_ignores_spaces():
    assert count("`work find` を 3 回") == 7
    assert count("work find") == 2
    assert count("summary_text\n 日本語") == 4


def test_husky_chat_prompt_is_within_the_limit():
    prompt = load_stage_manifest("husky-chat").system_prompt
    assert count(prompt) <= LIMIT, f"Husky の指示文が {count(prompt)} 字（上限 {LIMIT} 字）"


def test_the_limit_catches_a_longer_prompt():
    prompt = load_stage_manifest("husky-chat").system_prompt
    assert count(prompt + "あ" * (LIMIT - count(prompt) + 1)) > LIMIT
