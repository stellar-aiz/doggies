"""Doberman の指示文の字数の上限（#3713）。数え方は Husky と同じ（``tests/prompt_length.py``）。

文脈メンテのめったに使わない手順は、道具の最初の結果に添える（#3714）ので、ほかの指示文と同じ上限で見張る。
文脈メンテは道具の説明も毎ターン渡すので、その合計も数える。指示文から道具の説明へ移すだけでは減らない。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from doggies.commands.doberman.context_mcp import build_tools
from doggies.commands.doberman.stages import ALL_STAGES
from doggies.services.llm.ports import StageSpec

from tests.prompt_length import LIMIT, count

# 文脈メンテに渡す道具の説明の合計（#3713 の時点で 1,076 字、#3714 で 840 字）
TOOL_LIMIT = 1200


@pytest.mark.parametrize("spec", ALL_STAGES, ids=[spec.name for spec in ALL_STAGES])
def test_doberman_prompt_is_within_the_limit(spec: StageSpec):
    """#3713 AC-1・AC-2、#3714 AC-1: どの指示文も 3,000 字以下。"""
    assert count(spec.system_prompt) <= LIMIT, f"{spec.name} が {count(spec.system_prompt)} 字（上限 {LIMIT} 字）"


def test_reframe_tool_descriptions_are_within_the_limit(tmp_path: Path):
    """AC-1: 文脈メンテに渡す道具の説明の合計は 1,200 字以下。Claude と Codex は同じ説明を受け取る。"""
    total = sum(count(tool.description) for tool in build_tools(tmp_path))
    assert total <= TOOL_LIMIT, f"道具の説明が {total} 字（上限 {TOOL_LIMIT} 字）"
