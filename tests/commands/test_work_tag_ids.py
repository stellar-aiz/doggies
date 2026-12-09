"""Issue #91: ``work start`` が型の定義どおりの作業のタグを書き、ルーチンのタグに ID を付ける。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.domain.common.index import index_line, index_path
from doggies.domain.common.object_types import bundled_object_types, check_object
from doggies.domain.common.tags import read_tag

_GUIDE = Path(__file__).resolve().parents[2] / "core/doctor/shared/work-start.md"


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "3_Work").mkdir()
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _start(kind: str, name: str, *options: str, now: str = "20261203_1030") -> tuple[int, Any]:
    run = CliRunner().invoke(cli, ["work", "start", kind, "--now", now, *options, "--", name])
    return run.exit_code, (json.loads(run.output) if run.exit_code == 0 else run.output)


def _routine_id(name: str) -> tuple[int, Any]:
    run = CliRunner().invoke(cli, ["work", "routine-id", "--", name])
    return run.exit_code, (json.loads(run.output) if run.exit_code == 0 else run.output)


def _tag(folder: Path, type_name: str = "work") -> dict:
    tag = read_tag((folder / "TAG.md").read_bytes(), bundled_object_types(), type_name)
    assert tag.state == "ok", tag
    return tag.values


def _events(project: Path, kind: str = "start") -> list[dict]:
    rows = []
    for path in sorted((project / ".doggies/logs/work").glob(f"*-{kind}*/events.jsonl")):
        rows += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return rows


def _definition(project: Path, name: str = "weekly") -> Path:
    path = project / "3_Work" / "Routine" / name / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        f"---\nname: {name}\ndescription: 週次の集計\n---\n# 週次\n\n## 目的\n本文は変えない。\n", encoding="utf-8"
    )
    return path


def test_ac1_new_tag_has_an_issued_id_and_date_and_passes_the_declaration(project):
    code, out = _start("name", "売上分析")
    values = _tag(project / out["folder"])
    assert code == 0 and values["id"].startswith("work_") and values["id"] == out["tag_id"]
    assert values["date"].startswith("2026-12-03T10:30")
    assert set(values) == {"id", "date"}  # 値の無いキーは書かない（空は「キーが無い」）
    assert check_object(bundled_object_types(), "work", values) == ()


def test_ac2_report_to_and_topics_are_written_and_stay_empty_when_not_given(project):
    code, out = _start("name", "売上分析", "--report-to", "経営企画部長", "--topic", "売上", "--topic", "地域別")
    values = _tag(project / out["folder"])
    assert code == 0 and (values["report_to"], values["topics"]) == ("経営企画部長", ["売上", "地域別"])
    code, out = _start("name", "別の分析")
    values = _tag(project / out["folder"])
    assert code == 0 and "report_to" not in values and "topics" not in values


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ([arg for n in range(6) for arg in ("--topic", f"話題{n}")], "invalid_topics"),
        (["--report-to", "経営企画\n部長"], "invalid_report_to"),
        (["--topic", "あ" * 51], "invalid_topics"),
    ],
)
def test_ac3_bad_values_write_nothing_and_return_the_reason(project, options, reason):
    code, out = _start("name", "売上分析", *options)
    assert code != 0 and reason in out
    assert list((project / "3_Work").iterdir()) == []
    refused = [e for e in _events(project) if e["event"] == "work_start_refused"]
    assert refused[0]["payload"]["reason"] == reason


def test_ac4_previous_work_is_the_id_and_survives_renaming_the_folder(project):
    _, first = _start("name", "売上分析", now="20261201_0900")
    _, second = _start("name", "売上分析", now="20261202_0900")
    first_id = _tag(project / first["folder"])["id"]
    assert second["rule"] == "new_day" and _tag(project / second["folder"])["previous_work"] == first_id
    # 前の作業の名前を変える（日付の後ろの時刻を落とす。名前ではまだ候補に載る）
    renamed = project / "3_Work" / "20261201_売上分析"
    (project / first["folder"]).rename(renamed)
    code, third = _start("name", "売上分析", now="20261203_0900")
    assert code == 0 and third["rule"] == "new_day" and third["previous"] == second["folder"]
    assert _tag(project / third["folder"])["previous_work"] == _tag(project / second["folder"])["id"]
    # 名前を大きく変えて候補から外れても、続きは選べる
    (project / second["folder"]).rename(project / "3_Work" / "20261202_0900_売上分析_初回")
    code, fourth = _start("name", "売上分析", now="20261204_0900")
    assert code == 0 and fourth["previous"] == third["folder"]
    decided = [e["payload"] for e in _events(project) if e["event"] == "work_start_decided"]
    assert [row["previous_work"] for row in decided] == ["none", "linked", "linked", "linked"]


def test_ac5_existing_new_tag_gets_only_the_empty_report_to(project):
    _, out = _start("name", "売上分析", "--topic", "既存の話題")
    folder = project / out["folder"]
    before = (folder / "TAG.md").read_bytes()
    code, again = _start("name", "売上分析", "--report-to", "社長", "--topic", "新しい話題")
    after = (folder / "TAG.md").read_bytes()
    assert code == 0 and again["tag"] == "added" and again["tag_id"] == out["tag_id"]
    # 先頭の塊は型の定義の順に書き直され、ID と既存の話題は変わらない
    lines = before.decode().splitlines(keepends=True)
    assert after.decode() == "".join([*lines[:3], 'report_to: "社長"\n', *lines[3:]])
    code, third = _start("name", "売上分析", "--report-to", "別の人")
    assert code == 0 and third["tag"] == "kept" and (folder / "TAG.md").read_bytes() == after


def test_ac6_old_tag_is_left_byte_for_byte_and_the_version_is_still_made(project):
    folder = project / "3_Work" / "20261203_0900_売上分析"
    folder.mkdir()
    original = b"---\nsummary: \xe5\x8f\xa4\xe3\x81\x84\nstatus: x\n---\n"
    (folder / "TAG.md").write_bytes(original)
    code, out = _start("name", "売上分析", "--place", "3_Work/20261203_0900_売上分析", "--report-to", "部長")
    assert code == 0 and (out["tag"], out["tag_problem"], out["tag_id"]) == ("mismatched", "unknown_key", None)
    assert (folder / "TAG.md").read_bytes() == original and (folder / "v1" / "outputs").is_dir()


def test_ac7_routine_id_is_written_once_and_the_definition_is_unchanged(project):
    path = _definition(project)
    before = path.read_bytes()
    code, out = _routine_id("weekly")
    tag_path = path.parent / "TAG.md"
    after = tag_path.read_bytes()
    assert code == 0 and out["result"] == "created" and out["id"].startswith("routine_")
    assert after == f'---\nid: "{out["id"]}"\nname: "weekly"\n---\n'.encode()
    assert path.read_bytes() == before  # 定義 SKILL.md には触らない
    code, again = _routine_id("weekly")
    assert code == 0 and (again["result"], again["id"]) == ("kept", out["id"]) and tag_path.read_bytes() == after
    assert [e["payload"]["result"] for e in _events(project, "routine-id")] == ["created", "kept"]


@pytest.mark.parametrize(
    ("tag", "reason"),
    [
        (None, "missing"),
        ("# 先頭の塊が無い\n", "no_head"),
        ('---\nid: "routine_bad"\nname: "weekly"\n---\n', "bad_id"),
        ('---\nname: "weekly"\ndescription: "x"\n---\n', "unknown_key"),
    ],
)
def test_ac7_routine_id_refuses_without_changing_the_file(project, tag, reason):
    folder = project / "3_Work" / "Routine" / "weekly"
    if tag is not None:
        _definition(project)
        (folder / "TAG.md").write_text(tag, encoding="utf-8")
    code, out = _routine_id("weekly")
    assert code != 0 and reason in out
    assert tag is None or (folder / "TAG.md").read_text(encoding="utf-8") == tag


def test_ac8_routine_is_written_by_id_and_still_points_after_renaming(project):
    path = _definition(project)
    code, out = _start("routine", "weekly", now="20261202_0900")
    routine = _tag(project / out["folder"])["routine"]
    assert code == 0 and routine == _tag(path.parent, "routine")["id"] and routine.startswith("routine_")
    # ルーチンのフォルダの名前を変えても、タグの ID は同じルーチンを指し、前回の実行として選ばれる
    path.parent.rename(project / "3_Work" / "Routine" / "weekly-report")
    assert _tag(project / "3_Work" / "Routine" / "weekly-report", "routine")["id"] == routine
    code, again = _start("routine", "weekly-report", now="20261203_0900")
    assert code == 0 and again["previous"] == out["folder"]
    assert _tag(project / again["folder"])["routine"] == routine
    decided = [e["payload"] for e in _events(project) if e["event"] == "work_start_decided"]
    assert [row["routine_id"] for row in decided] == ["created", "kept"]


def test_find_reads_the_work_index_rows_by_the_shared_reader(project):
    """目次の行（JSON の 1 行）の使ったルーチンの ID で、タグの読めない作業もルーチンの候補になる。"""
    _definition(project)
    _routine_id("weekly")
    routine = _tag(project / "3_Work" / "Routine" / "weekly", "routine")["id"]
    folder = project / "3_Work" / "2026-11" / "定例集計"  # 刻印の無い名前で、月のフォルダの下
    (folder / "v1").mkdir(parents=True)
    types = bundled_object_types()
    work = types.get("work")
    assert work is not None
    index = project / index_path(work)
    index.parent.mkdir(parents=True)
    row = index_line(work, "3_Work/2026-11/定例集計", {"id": "work_01m9cgx2a5ewv9ms7rcc2p2p6g", "routine": routine})
    index.write_text(f"# 作業の目次\n\n{row}\n", encoding="utf-8")
    run = CliRunner().invoke(cli, ["work", "find", "routine", "--", "weekly"])
    assert [c["path"] for c in json.loads(run.output)["candidates"]] == ["3_Work/2026-11/定例集計"]


def test_old_tag_then_new_tag_does_not_ask_every_time(project):
    """古い形のタグの作業から続けた後、同じ日にもう一度始めても確かめに回らない。"""
    old = project / "3_Work" / "20261202_1500_売上分析"
    (old / "v1" / "outputs").mkdir(parents=True)
    (old / "TAG.md").write_text("---\nsummary: 前日\n---\n", encoding="utf-8")
    _, first = _start("name", "売上分析")
    code, second = _start("name", "売上分析")
    assert code == 0 and (first["rule"], second["rule"]) == ("new_day", "same_day")
    decided = [e["payload"] for e in _events(project) if e["event"] == "work_start_decided"]
    assert decided[0]["previous_work"] == "no_id"


def test_impossible_now_is_refused_before_anything_is_made(project):
    code, out = _start("name", "売上分析", now="20260230_1030")
    assert code != 0 and "invalid_now" in out and list((project / "3_Work").iterdir()) == []


def test_summary_is_accepted_but_not_written_and_that_is_logged(project):
    run = CliRunner().invoke(cli, ["work", "start", "name", "--summary", "概要", "--now", "20261203_1030", "--", "a"])
    out = json.loads(run.output)
    assert "summary" not in _tag(project / out["folder"])
    decided = [e["payload"] for e in _events(project) if e["event"] == "work_start_decided"]
    assert decided[0] | {"summary_given": True, "report_to_given": False, "topic_count": 0} == decided[0]


def test_find_text_searches_report_to_and_topics(project):
    _start("name", "売上分析", "--report-to", "経営企画部長", "--topic", "地域別")
    for query in ("経営企画部長", "地域別"):
        run = CliRunner().invoke(cli, ["work", "find", "text", "--", query])
        assert [c["path"] for c in json.loads(run.output)["candidates"]] == ["3_Work/20261203_1030_売上分析"]


def test_ac11_new_vocabulary_is_in_the_shared_doctor_guide():
    guide = _GUIDE.read_text(encoding="utf-8")
    for word in (
        "report_to_given",
        "topic_count",
        "summary_given",
        "previous_work",
        "linked",
        "no_id",
        "routine_id",
        "tag_id",
        "tag_problem",
        "mismatched",
        "tag_changed",
        "invalid_report_to",
        "invalid_topics",
        "work_routine_id",
        "routine-id",
        "bad_id",
    ):
        assert word in guide, word


def test_husky_asks_report_to_once_and_routines_get_ids_by_the_command():
    """AC-9・AC-10 の指示の側: 報告対象を 1 つ聞き、渡す。ルーチンの ID は LLM が書かずコマンドが書く。"""
    core = Path(__file__).resolve().parents[2] / "core"
    chat = (core / "dogs/husky/chat.md").read_text(encoding="utf-8")
    assert "誰向けか（報告対象）を 1 回だけ聞き" in chat and "重ねて聞かない" in chat
    assert '--report-to "<報告対象>" --topic "<話題>"' in chat and "summary` が実態" not in chat
    make = (core / "skills/husky/basic/make-routine/SKILL.md").read_text(encoding="utf-8")
    assert "work routine-id -- {routine_name}" in make and "`TAG.md` は自分で書かない" in make
