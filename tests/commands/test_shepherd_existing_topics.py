"""会議の後の段の依頼に、案件ですでに使われている話題を入れる（Issue #92）。

話題は議事録・作業・データの目次（``.doggies/index/{型}/ALL_INDEX.md``、作るのは Doberman）から、Doberman を
import せずにファイルだけで集める。読む行の形は ``- <場所> | … | 話題: a、b | …``（列の前置きは共有の宣言の表示名）。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from doggies.commands.shepherd.prompt_context import existing_topics
from doggies.domain.shepherd.prompts import post_meeting_minutes_prompt

_HEAD = "---\ngenerated_by: doggies doberman\n---\n\n# 一覧\n\n案内\n\n"


def _index(project: Path, type_name: str, *lines: str) -> Path:
    path = project / ".doggies" / "index" / type_name / "ALL_INDEX.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_HEAD + "".join(line + "\n" for line in lines), encoding="utf-8")
    return path


def test_ac2_topic_in_an_existing_tag_reaches_the_prompt(tmp_path):
    """AC-2: 話題「価格改定」を持つ札があるプロジェクト → 依頼に既存の話題として「価格改定」が入る。"""
    _index(
        tmp_path,
        "minutes",
        "- 1_Communication/Minutes/20261209_1030_定例.md | minutes_0000000000000000000000000a | 定例"
        " | 2026-12-09T10:30:00"
        " | 参加者: 山田、佐藤 | 話題: 価格改定、物流",
    )
    _index(tmp_path, "work", "- 3_Work/20261201_0900_価格調査/ | 2026-12-01 09:00 | 話題: 価格改定、競合")
    _index(tmp_path, "data", "- 2_Data/20261101_社内資料/ | 話題: 月次売上 | 概要 | 1 件")
    topics, report = existing_topics(tmp_path)
    assert topics == ["価格改定", "物流", "競合", "月次売上"]
    assert report == {"count": 4, "truncated": False, "sources": {"minutes": "read", "work": "read", "data": "read"}}
    prompt = post_meeting_minutes_prompt("DUMMY", existing_topics=topics)
    section = prompt.split("【案件ですでに使われている話題（議事録・作業・データの目次から）】\n", 1)[1]
    assert section.startswith("- 価格改定\n- 物流\n- 競合\n- 月次売上\n")


def test_topics_ignore_other_columns_and_long_names_and_cap_the_count(tmp_path):
    """場所や参加者の列・案内の文・上限の字数を超える名前は拾わない。件数は上限まで（目次の並びの先頭から）。"""
    _index(
        tmp_path,
        "minutes",
        "話題: 案内の文",
        *(f"- 1_Communication/Minutes/{i}.md | 参加者: 話題: x | 話題: t{i}" for i in range(150)),
        "- 1_Communication/Minutes/z.md | 話題: " + "長" * 51,
    )
    topics, report = existing_topics(tmp_path)
    assert topics == [f"t{i}" for i in range(100)]
    assert report["count"] == 100 and report["truncated"] is True
    # 上限に達したら残りの目次は読まない
    assert report["sources"] == {"minutes": "read"}


def test_no_index_gives_no_topics(tmp_path):
    topics, report = existing_topics(tmp_path)
    assert topics == [] and report["count"] == 0
    assert "(既存の話題なし — 新しい名前を付ける)" in post_meeting_minutes_prompt("DUMMY")


@pytest.mark.skipif(os.name == "nt", reason="symlink の作成に権限が要る")
def test_linked_index_is_not_followed(tmp_path):
    """目次がリンクなら読まない（プロジェクトの外へ出ない）。"""
    outside = tmp_path / "outside.md"
    outside.write_text(_HEAD + "- x | 話題: 外の話題\n", encoding="utf-8")
    project = tmp_path / "project"
    link = project / ".doggies" / "index" / "work" / "ALL_INDEX.md"
    link.parent.mkdir(parents=True)
    link.symlink_to(outside)
    topics, report = existing_topics(project)
    assert topics == [] and report["sources"]["work"] == "linked"
