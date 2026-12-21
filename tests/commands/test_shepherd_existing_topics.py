"""本人の全件目録から取得した話題の範囲と上限を確認する。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from doggies.commands.shepherd.prompt_context import existing_topics
from doggies.commands.index import database, files
from doggies.domain.shepherd.prompts import post_meeting_minutes_prompt
from doggies.utils.object_id import new_id


def _line(type_name: str, path: str, **values: object):
    return type_name, path, {"id": new_id(type_name), **values}


def _index(project: Path, type_name: str, *lines):
    owner = files.owner_name()
    version, ready = database.object_state(files.published(project, owner), owner)
    files.refresh_objects(project, version, lines, kinds=(type_name,) if ready else ())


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
    import sqlite3

    _index(tmp_path, "minutes", _line("minutes", "a.md", topics=["良い話題"]), _line("minutes", "b.md", topics=["仮"]))
    with sqlite3.connect(tmp_path / files.ROOT / files.owner_name() / files.DB_NAME) as db:
        db.execute("UPDATE _objects SET properties=json_object('topics',json_array(?)) WHERE path='b.md'", ("長" * 51,))
    topics, report = existing_topics(tmp_path)
    assert topics == ["良い話題"]
    assert report["skipped_rows"]["minutes"] == 1
    assert report["sources"]["work"] == "empty"


def test_topics_cap_the_count(tmp_path):
    """件数は上限まで（目次の並びの先頭から）。上限に達したら残りの目次は読まない。"""
    _index(
        tmp_path,
        "minutes",
        *(_line("minutes", f"1_Communication/Minutes/{i:03d}.md", topics=[f"t{i}", "共通"]) for i in range(150)),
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
    assert "(既存の話題を取得できず — 必要に応じて名前を付ける)" in post_meeting_minutes_prompt("DUMMY")


@pytest.mark.skipif(os.name == "nt", reason="symlink の作成に権限が要る")
def test_linked_index_is_not_followed(tmp_path):
    """目次がリンクなら読まない（プロジェクトの外へ出ない）。"""
    outside = tmp_path / "outside.sqlite3"
    outside.write_bytes(b"outside")
    project = tmp_path / "project"
    link = project / files.ROOT / files.owner_name() / files.DB_NAME
    link.parent.mkdir(parents=True)
    link.symlink_to(outside)
    topics, report = existing_topics(project)
    assert topics == [] and report["sources"]["work"] not in ("read", "empty", "absent")
