"""会議の後の段の依頼に、案件ですでに使われている話題を入れる（Issue #92）。

話題は議事録・作業・データの目次（``.doggies/index/{型}/ALL_INDEX.md``、作るのは Doberman）から、Doberman を
import せずに共有の ``domain/common/index.py`` で集める。目次の 1 行は Object 1 件の JSON
（``- {"id": …, "path": …, "topics": [...]}``）。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from doggies.commands.shepherd.prompt_context import existing_topics
from doggies.domain.common.index import index_line
from doggies.domain.shepherd.minutes import object_types
from doggies.domain.shepherd.prompts import post_meeting_minutes_prompt
from doggies.utils.object_id import new_id

_HEAD = "---\ngenerated_by: doggies doberman\n---\n\n# 一覧\n\n案内\n\n"


def _line(type_name: str, path: str, **values: object) -> str:
    object_type = object_types().get(type_name)
    assert object_type is not None
    return index_line(object_type, path, {"id": new_id(type_name), **values})


def _index(project: Path, type_name: str, *lines: str) -> Path:
    path = project / ".doggies" / "index" / type_name / "ALL_INDEX.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_HEAD + "".join(line + "\n" for line in lines), encoding="utf-8")
    return path


def test_ac2_topic_in_an_existing_tag_reaches_the_prompt(tmp_path):
    """AC-2: 話題「価格改定」を持つタグがあるプロジェクト → 依頼に既存の話題として「価格改定」が入る。"""
    _index(
        tmp_path,
        "minutes",
        _line(
            "minutes",
            "1_Communication/Minutes/20261209_1030_定例.md",
            title="定例",
            date="2026-12-09T10:30:00",
            participants=["山田", "佐藤"],
            topics=["価格改定", "物流"],
        ),
    )
    _index(tmp_path, "work", _line("work", "3_Work/20261201_0900_価格調査", topics=["価格改定", "競合"]))
    _index(tmp_path, "data", _line("data", "2_Data/20261101_社内資料", name="社内資料", topics=["月次売上"]))
    topics, report = existing_topics(tmp_path)
    assert topics == ["価格改定", "物流", "競合", "月次売上"]
    assert report == {
        "count": 4,
        "truncated": False,
        "sources": {"minutes": "read", "work": "read", "data": "read"},
        "skipped_rows": {"minutes": 0, "work": 0, "data": 0},
    }
    prompt = post_meeting_minutes_prompt("DUMMY", existing_topics=topics)
    section = prompt.split("【案件ですでに使われている話題（議事録・作業・データの目次から）】\n", 1)[1]
    assert section.startswith("- 価格改定\n- 物流\n- 競合\n- 月次売上\n")


def test_topics_with_separators_are_kept_whole(tmp_path):
    """話題の名前に ``、``・``|``・``:`` が入っても 1 つの名前のまま（行は JSON なので割らない）。"""
    _index(tmp_path, "work", _line("work", "3_Work/a", topics=["価格、物流", "A | B", "話題: x"]))
    topics, _report = existing_topics(tmp_path)
    assert topics == ["価格、物流", "A | B", "話題: x"]


def test_rows_not_in_the_shape_are_skipped_and_counted(tmp_path):
    """``- {`` で始まるのに形か値が合わない行は使わず数える。頭・案内・古い形の行（``- 場所 | …``）は数えない。"""
    _index(
        tmp_path,
        "minutes",
        "話題: 案内の文",
        "- 1_Communication/Minutes/old.md | 話題: 古い形",
        "- {壊れた JSON",
        _line("minutes", "1_Communication/Minutes/a.md", topics=["良い話題"]),
        # 上限（51 字）を超える話題を持つ行は、型の定義に合わないので使わない
        f'- {{"id": "{new_id("minutes")}", "path": "1_Communication/Minutes/b.md", "topics": ["{"長" * 51}"]}}',
        # 別の型の ID
        '- {"id": "' + new_id("work") + '", "path": "1_Communication/Minutes/c.md", "topics": ["別の型"]}',
    )
    topics, report = existing_topics(tmp_path)
    assert topics == ["良い話題"]
    assert report["skipped_rows"] == {"minutes": 3}
    assert report["sources"]["minutes"] == "read" and report["sources"]["work"] == "absent"


def test_topics_cap_the_count(tmp_path):
    """件数は上限まで（目次の並びの先頭から）。上限に達したら残りの目次は読まない。"""
    _index(
        tmp_path,
        "minutes",
        *(_line("minutes", f"1_Communication/Minutes/{i}.md", topics=[f"t{i}", "共通"]) for i in range(150)),
    )
    _index(tmp_path, "work", _line("work", "3_Work/a", topics=["作業の話題"]))
    topics, report = existing_topics(tmp_path)
    assert topics == ["t0", "共通", *(f"t{i}" for i in range(1, 99))]
    assert report["count"] == 100 and report["truncated"] is True
    assert report["sources"] == {"minutes": "read"}


def test_no_index_gives_no_topics(tmp_path):
    topics, report = existing_topics(tmp_path)
    assert topics == [] and report["count"] == 0
    assert report["sources"] == {"minutes": "absent", "work": "absent", "data": "absent"}
    assert report["skipped_rows"] == {}
    assert "(既存の話題なし — 新しい名前を付ける)" in post_meeting_minutes_prompt("DUMMY")


@pytest.mark.skipif(os.name == "nt", reason="symlink の作成に権限が要る")
def test_linked_index_is_not_followed(tmp_path):
    """目次がリンクなら読まない（プロジェクトの外へ出ない）。"""
    outside = tmp_path / "outside.md"
    outside.write_text(_HEAD + _line("work", "3_Work/x", topics=["外の話題"]) + "\n", encoding="utf-8")
    project = tmp_path / "project"
    link = project / ".doggies" / "index" / "work" / "ALL_INDEX.md"
    link.parent.mkdir(parents=True)
    link.symlink_to(outside)
    topics, report = existing_topics(project)
    assert topics == [] and report["sources"]["work"] == "linked"
