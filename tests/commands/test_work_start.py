"""``doggies work start`` が作業フォルダ・版・納品先を決めて作る（#3679）。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from doggies.services.runlog_paths import project_logs
from doggies.cli import cli
from doggies.domain.common.object_types import bundled_object_types, check_object
from doggies.domain.common.tags import read_tag

_NOW = "20261203_1030"


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "3_Work").mkdir()
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _start(*args: str, summary: str = "売上の分析", now: str = _NOW) -> tuple[int, Any]:
    kind, name = args[0], args[-1]
    options = list(args[1:-1])
    run = CliRunner().invoke(cli, ["work", "start", kind, "--summary", summary, "--now", now, *options, "--", name])
    return run.exit_code, (json.loads(run.output) if run.exit_code == 0 else run.output)


def _work(project: Path, name: str, tag: str | None = None, delivered: tuple[int, ...] = ()) -> Path:
    folder = project / "3_Work" / name
    (folder / "v1" / "outputs").mkdir(parents=True)
    for number in delivered:
        outputs = folder / f"v{number}" / "outputs"
        outputs.mkdir(parents=True, exist_ok=True)
        (outputs / "成果物.md").write_text("納品", encoding="utf-8")
    if tag is not None:
        (folder / "TAG.md").write_text(tag, encoding="utf-8", newline="")
    return folder


_WORK_ID = "work_01m9cgx2a5ewv9ms7rcc2p2p6g"


_ROUTINE_ID = "routine_01m9cgx2a5ewv9ms7rcc2p2p6h"


def _new_tag(extra: str = "") -> str:
    """新しい形の作業のタグ（Issue #91）。値の無いキーは書かない。"""
    return f'---\nid: "{_WORK_ID}"\ndate: "2026-12-03T09:00+09:00"\n{extra}---\n'


def _tag(folder: Path) -> dict:
    tag = read_tag((folder / "TAG.md").read_bytes(), bundled_object_types(), "work")
    assert tag.state == "ok", tag
    return tag.values


def _routine(project: Path, name: str, text: str) -> Path:
    path = project / "3_Work" / "Routine" / name / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


def _snapshot(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def _events(project: Path) -> list[dict]:
    rows = []
    for path in sorted((project_logs(project) / "work").glob("*-start*/events.jsonl")):
        rows += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return rows


def test_ac1_new_work_in_an_empty_project(project):
    code, out = _start("name", "売上分析")
    assert code == 0 and out["rule"] == "new" and out["continues"] is None
    assert out["outputs"] == "3_Work/20261203_1030_売上分析/v1/outputs"
    assert (project / out["outputs"]).is_dir()
    values = _tag(project / out["folder"])
    assert values["id"] == out["tag_id"] and values["id"].startswith("work_")
    assert values["date"].startswith("2026-12-03T10:30") and "summary" not in values
    assert check_object(bundled_object_types(), "work", values) == ()


def test_ac2_same_day_undelivered_keeps_the_version(project):
    folder = _work(project, "20261203_0900_売上分析", "---\nsummary: s\n---\n")
    code, out = _start("name", "売上分析")
    assert code == 0 and out["rule"] == "same_day" and out["version"] == "v1"
    assert out["folder"] == "3_Work/20261203_0900_売上分析"
    assert out["created"] == [] and sorted(p.name for p in (project / "3_Work").iterdir()) == [folder.name]
    assert sorted(p.name for p in folder.iterdir()) == ["TAG.md", "v1"]


def test_ac3_same_day_delivered_moves_to_the_next_version_by_number(project):
    folder = _work(project, "20261203_0900_売上分析", "---\nsummary: s\n---\n", delivered=(1,))
    code, out = _start("name", "売上分析")
    assert code == 0 and out["version"] == "v2" and out["version_rule"] == "next_after_delivered"
    assert (folder / "v2" / "outputs").is_dir()
    for number in range(2, 10):
        (folder / f"v{number}" / "outputs").mkdir(parents=True, exist_ok=True)
        (folder / f"v{number}" / "outputs" / "a.md").write_text("x", encoding="utf-8")
    code, out = _start("name", "売上分析")
    assert out["version"] == "v10"


def test_ac4_previous_day_starts_a_new_folder_that_continues_it(project):
    old = _work(project, "20261202_1500_売上分析", "---\nsummary: 前日\nstatus: 進行中\n---\n", delivered=(1,))
    before = _snapshot(old)
    code, out = _start("name", "売上分析")
    assert code == 0 and out["rule"] == "new_day" and out["folder"] == "3_Work/20261203_1030_売上分析"
    # 前の作業のタグが古い形（ID が無い）なので、前の作業の ID は空のまま。前のタグは変えない（Issue #91）
    assert "previous_work" not in _tag(project / out["folder"])
    assert _snapshot(old) == before


def test_ac5_moved_previous_work_is_found_and_continued_by_name(project):
    _work(project, "2026-11/20261101_0930_売上分析", "---\nsummary: 11 月\n---\n")
    code, out = _start("name", "売上分析")
    assert code == 0 and out["previous"] == "3_Work/2026-11/20261101_0930_売上分析"
    assert out["continues"] == "20261101_0930_売上分析" and out["folder"] == "3_Work/20261203_1030_売上分析"


def test_ac6_unchained_works_need_confirmation_and_nothing_is_created(project):
    for name in ("20261101_0900_売上分析", "20261110_0900_売上分析", "20261120_0900_売上分析"):
        _work(project, name, "---\nsummary: s\n---\n")
    before = sorted(p.relative_to(project).as_posix() for p in (project / "3_Work").rglob("*"))
    code, out = _start("name", "売上分析")
    assert code == 0 and out["rule"] == "needs_confirmation" and out["folder"] is None
    assert len(out["candidates"]) == 3
    assert sorted(p.relative_to(project).as_posix() for p in (project / "3_Work").rglob("*")) == before


def test_chained_works_choose_the_newest(project):
    _work(project, "20261101_0900_売上分析", "---\nsummary: s\n---\n")
    _work(project, "20261110_0900_売上分析", "---\nsummary: s\ncontinues: 20261101_0900_売上分析\n---\n")
    code, out = _start("name", "売上分析")
    assert code == 0 and out["continues"] == "20261110_0900_売上分析"


def test_ac7_routine_without_a_run_today_gets_a_quoted_name(project):
    code, out = _start("routine", "123", summary="週次の集計")
    assert code == 0 and out["folder"] == "3_Work/20261203_1030_123"
    # 定義が無いルーチンは ID で指せないので、使ったルーチンは空（Issue #91）
    assert "routine" not in _tag(project / out["folder"])


def test_ac8_routine_run_today_and_delivered_moves_to_the_next_version(project):
    folder = _work(project, "20261203_0800_weekly", '---\nsummary: s\nroutine: "weekly"\n---\n', delivered=(1,))
    report = folder / "v1" / "outputs" / "report.md"
    report.write_text("前回", encoding="utf-8")
    code, out = _start("routine", "weekly")
    assert code == 0 and (out["folder"], out["version"]) == ("3_Work/20261203_0800_weekly", "v2")
    assert report.read_text(encoding="utf-8") == "前回"


def test_routine_run_yesterday_starts_a_new_folder_that_continues_it(project):
    _work(project, "20261202_0800_weekly", '---\nsummary: s\nroutine: "weekly"\n---\n')
    code, out = _start("routine", "weekly")
    assert code == 0 and out["rule"] == "new_day" and out["continues"] == "20261202_0800_weekly"


def test_ac9_explicit_place_wins_over_the_date(project):
    _work(project, "20261201_0900_別の作業", "---\nsummary: s\n---\n", delivered=(1,))
    code, out = _start("name", "--place", "3_Work/20261201_0900_別の作業", "売上分析")
    assert code == 0 and (out["rule"], out["folder"], out["version"]) == (
        "explicit_place",
        "3_Work/20261201_0900_別の作業",
        "v2",
    )


def test_ac10_existing_tag_keeps_status_project_fields_and_summary(project):
    original = "---\nsummary: 元の概要\nstatus: 完了\nproject_fields:\n  owner: 山田\n---\n本文\n"
    folder = _work(project, "20261203_0900_weekly", original)
    code, out = _start("routine", "weekly", summary="新しい概要")
    # ルーチンの候補ではない（routine が無い）ので新しい作業。既存の物は変えない
    assert code == 0 and (folder / "TAG.md").read_text(encoding="utf-8") == original
    code, out = _start("name", "--place", "3_Work/20261203_0900_weekly", "weekly", summary="新しい概要")
    assert code == 0 and (out["tag"], out["tag_problem"]) == ("mismatched", "unknown_key")
    assert (folder / "TAG.md").read_bytes() == original.encode("utf-8")


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        (_new_tag().encode("utf-8") + b"a" * (256 * 1024), "too_large"),
        ("# 先頭の塊の無いメモ\n".encode(), "no_head"),
    ],
    ids=["too_large", "no_head"],  # 大きな中身をテスト名に入れない（Windows の環境変数の上限を超える）
)
def test_issue106_large_or_headless_tag_is_reported_and_left_alone(project, data, problem):
    """Issue #106 AC-5・AC-6: 大きすぎる・先頭の塊の無い ``TAG.md`` は理由を返し、1 バイトも変えない。

    ``work find`` もそのまま候補を探せる（値は使わない）。
    """
    folder = _work(project, "20261203_0900_weekly")
    (folder / "TAG.md").write_bytes(data)
    code, out = _start("name", "--place", "3_Work/20261203_0900_weekly", "--report-to", "部長", "weekly")
    assert code == 0 and (out["tag"], out["tag_problem"]) == ("mismatched", problem)
    run = CliRunner().invoke(cli, ["work", "find", "name", "--", "weekly"])
    assert run.exit_code == 0
    assert (folder / "TAG.md").read_bytes() == data


def _routine_tag(project: Path, name: str) -> None:
    _routine(project, name, f"---\nname: {name}\ndescription: 週次\n---\n")
    (project / "3_Work" / "Routine" / name / "TAG.md").write_text(
        f'---\nid: "{_ROUTINE_ID}"\nname: "{name}"\n---\n', encoding="utf-8"
    )


def test_existing_tag_of_a_routine_work_gets_only_the_missing_routine(project):
    _routine_tag(project, "weekly")
    original = _new_tag(extra='topics: ["集計"]\n')
    folder = _work(project, "20261203_0900_weekly", original)
    code, out = _start("routine", "--place", "3_Work/20261203_0900_weekly", "weekly", summary="新しい概要")
    assert code == 0 and out["tag"] == "added"
    # 先頭の塊は型の定義の順（id・date・routine・topics）に書き直され、既存の値は変わらない
    expected = original.replace("topics:", f'routine: "{_ROUTINE_ID}"\ntopics:')
    assert (folder / "TAG.md").read_text(encoding="utf-8") == expected


def test_empty_routine_line_is_filled_once(project):
    _routine_tag(project, "weekly")
    folder = _work(project, "20261203_0900_weekly", _new_tag(extra="routine:\n"))
    code, out = _start("routine", "--place", "3_Work/20261203_0900_weekly", "weekly")
    assert code == 0 and out["tag"] == "added"
    text = (folder / "TAG.md").read_text(encoding="utf-8")
    assert text.count("routine:") == 1 and f'routine: "{_ROUTINE_ID}"\n' in text


def test_tag_with_a_key_outside_the_type_is_left_alone(project):
    original = _new_tag(extra="status: 完了\n")
    folder = _work(project, "20261203_0900_weekly", original)
    code, out = _start("name", "--place", "3_Work/20261203_0900_weekly", "--report-to", "部長", "weekly")
    assert code == 0 and (out["tag"], out["tag_problem"]) == ("mismatched", "unknown_key")
    assert (folder / "TAG.md").read_text(encoding="utf-8") == original


def test_hidden_files_in_outputs_are_not_a_delivery(project):
    folder = _work(project, "20261203_0900_売上分析", "---\nsummary: s\n---\n")
    (folder / "v1" / "outputs" / ".DS_Store").write_bytes(b"x")
    code, out = _start("name", "売上分析")
    assert code == 0 and out["version"] == "v1"


def test_broken_tag_is_left_alone(project):
    folder = _work(project, "20261203_0900_売上分析", "---\nsummary: [\n---\n")
    code, out = _start("name", "--place", "3_Work/20261203_0900_売上分析", "売上分析")
    assert code == 0 and (out["tag"], out["tag_problem"]) == ("mismatched", "invalid_yaml")
    assert (folder / "TAG.md").read_text(encoding="utf-8") == "---\nsummary: [\n---\n"


def test_ac11_the_second_call_returns_the_same_place_and_changes_nothing(project):
    _work(project, "20261202_1500_売上分析", "---\nsummary: 前日\n---\n")
    code, first = _start("name", "売上分析")
    files = _snapshot(project / "3_Work")
    code, second = _start("name", "売上分析")
    assert code == 0 and (second["folder"], second["outputs"]) == (first["folder"], first["outputs"])
    assert _snapshot(project / "3_Work") == files and second["created"] == [] and second["tag"] == "kept"


@pytest.mark.parametrize("name", ["..", "../外", "a/b", "a\\b", ".隠し", "", "CON", "改\n行"])
def test_ac12_names_that_leave_the_folder_are_refused(project, name):
    code, out = _start("name", name)
    assert code != 0 and "invalid_work_name" in out
    assert list((project / "3_Work").iterdir()) == []


@pytest.mark.parametrize("place", ["3_Work/../外", "外", "3_Work", "3_Work/Routine", "/tmp"])
def test_ac12_places_outside_the_work_folder_are_refused(project, place):
    code, out = _start("name", "--place", place, "売上分析")
    assert code != 0 and "invalid_place" in out


@pytest.mark.skipif(os.name == "nt", reason="symlink")
def test_ac12_linked_work_root_is_refused(tmp_path, monkeypatch):
    project, outside = tmp_path / "project", tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    (project / "3_Work").symlink_to(outside, target_is_directory=True)
    monkeypatch.chdir(project)
    code, out = _start("name", "売上分析")
    assert code != 0 and "work_root_is_link" in out
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="symlink")
def test_ac12_linked_place_is_refused(project, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (project / "3_Work" / "20261203_0900_外").symlink_to(outside, target_is_directory=True)
    code, out = _start("name", "--place", "3_Work/20261203_0900_外", "売上分析")
    assert code != 0 and "place_is_link" in out
    assert list(outside.iterdir()) == []


def test_ac13_the_decision_and_the_refusal_are_logged(project):
    _work(project, "20261202_1500_売上分析", "---\nsummary: 前日\n---\n")
    _start("name", "売上分析")
    _start("name", "../外")
    decided = [e for e in _events(project) if e["event"] == "work_start_decided"]
    refused = [e for e in _events(project) if e["event"] == "work_start_refused"]
    assert (
        len(decided) == 1
        and decided[0]["payload"]
        | {
            "rule": "new_day",
            "folder": "3_Work/20261203_1030_売上分析",
            "version": "v1",
            "candidate_count": 1,
            "tag": "created",
        }
        == decided[0]["payload"]
    )
    assert refused[0]["payload"]["reason"] == "invalid_work_name"


def test_vocabulary_is_in_the_shared_doctor_guide():
    """#3679 AC-13: 犬の名前を持たない道具の語彙は、共有の診断の手引きにある（憲章 5）。"""
    guide = (Path(__file__).resolve().parents[2] / "core/doctor/shared/work-start.md").read_text(encoding="utf-8")
    for word in (
        "<案件ログ>/work/",
        "work_start_decided",
        "work_start_refused",
        "needs_confirmation",
        "next_after_delivered",
        "invalid_work_name",
        "work_root_is_link",
        "place_is_link",
    ):
        assert word in guide, word


def test_summary_is_required_and_checked(project):
    code, out = _start("name", "売上分析", summary="一行目\n二行目")
    assert code != 0 and "invalid_summary" in out
    code, out = _start("name", "売上分析", summary="あ" * 201)
    assert code != 0 and "invalid_summary" in out


# ---- #81: 続きの土台の版（seed）と、outputs/ の無い版 -------------------------------------------


def test_81_ac1_new_work_has_no_seed(project):
    code, out = _start("name", "売上分析")
    assert code == 0 and out["rule"] == "new" and out["seed"] is None


def test_81_ac2_same_day_after_delivery_seeds_from_the_delivered_version(project):
    _work(project, "20261203_0900_売上分析", "---\nsummary: s\n---\n", delivered=(1,))
    code, out = _start("name", "売上分析")
    assert code == 0 and out["version"] == "v2" and out["seed"] == "3_Work/20261203_0900_売上分析/v1"


def test_81_ac3_same_day_in_progress_seeds_from_the_version_before_it(project):
    folder = _work(project, "20261203_0900_売上分析", "---\nsummary: s\n---\n", delivered=(1,))
    (folder / "v2" / "outputs").mkdir(parents=True)
    code, out = _start("name", "売上分析")
    assert code == 0 and (out["version"], out["version_rule"]) == ("v2", "in_progress")
    assert out["seed"] == "3_Work/20261203_0900_売上分析/v1"


def test_81_ac4_new_day_seeds_from_the_newest_delivered_version_of_the_previous_folder(project):
    folder = _work(project, "20261202_1500_売上分析", "---\nsummary: s\n---\n", delivered=(1, 2))
    (folder / "v3" / "outputs").mkdir(parents=True)
    code, out = _start("name", "売上分析")
    assert code == 0 and out["rule"] == "new_day" and out["version"] == "v1"
    assert out["folder"] == "3_Work/20261203_1030_売上分析"
    assert out["seed"] == "3_Work/20261202_1500_売上分析/v2"


def test_81_ac4_explicit_place_seeds_from_that_folder(project):
    _work(project, "20261101_0900_別件", "---\nsummary: s\n---\n", delivered=(1,))
    code, out = _start("name", "--place", "3_Work/20261101_0900_別件", "売上分析")
    assert code == 0 and out["version"] == "v2" and out["seed"] == "3_Work/20261101_0900_別件/v1"


def test_81_ac5_seed_is_logged(project):
    _work(project, "20261202_1500_売上分析", "---\nsummary: s\n---\n", delivered=(1,))
    _start("name", "売上分析")
    decided = [e for e in _events(project) if e["event"] == "work_start_decided"]
    assert decided[0]["payload"]["seed"] == "3_Work/20261202_1500_売上分析/v1"


def test_81_ac6_latest_version_without_outputs_is_in_progress(project):
    """旧来の置き場（版の直下に成果物、``outputs/`` なし）でも止まらず、その版を作業中で返す。土台にはしない。"""
    folder = project / "3_Work" / "20261203_0900_業務構造"
    (folder / "v1").mkdir(parents=True)
    (folder / "TAG.md").write_text("---\nsummary: s\n---\n", encoding="utf-8")
    (folder / "v1" / "業務構造.xlsx").write_bytes(b"x")
    code, out = _start("name", "業務構造")
    assert code == 0, out
    assert (out["version"], out["version_rule"], out["seed"]) == ("v1", "in_progress", None)
    assert (folder / "v1" / "outputs").is_dir() and (folder / "v1" / "業務構造.xlsx").read_bytes() == b"x"


def test_81_ac6_new_day_after_a_legacy_folder_has_no_seed(project):
    folder = project / "3_Work" / "20261202_0900_業務構造"
    (folder / "v1").mkdir(parents=True)
    (folder / "v1" / "業務構造.xlsx").write_bytes(b"x")
    code, out = _start("name", "業務構造")
    assert code == 0 and out["rule"] == "new_day" and out["seed"] is None


def test_81_ac5_seed_is_in_the_shared_doctor_guide():
    guide = (Path(__file__).resolve().parents[2] / "core/doctor/shared/work-start.md").read_text(encoding="utf-8")
    assert "`seed`" in guide and "outputs/` が無い" in guide


def test_81_new_day_started_twice_keeps_the_seed(project):
    """日をまたいだ続きを同じ日にもう一度始めても（今日のフォルダは未納品）、土台は前のフォルダの版のまま。"""
    _work(project, "20261202_1500_売上分析", _new_tag(), delivered=(1,))
    first = _start("name", "売上分析")[1]
    second = _start("name", "売上分析")[1]
    assert (first["rule"], second["rule"]) == ("new_day", "same_day")
    assert first["seed"] == second["seed"] == "3_Work/20261202_1500_売上分析/v1"


def test_81_outputs_that_is_a_file_is_not_a_delivery(project):
    folder = project / "3_Work" / "20261203_0900_売上分析"
    (folder / "v1").mkdir(parents=True)
    (folder / "v1" / "outputs").write_text("x", encoding="utf-8")
    (folder / "TAG.md").write_text("---\nsummary: s\n---\n", encoding="utf-8")
    run = CliRunner().invoke(cli, ["work", "find", "name", "--", "売上分析"])
    assert run.exit_code == 0 and json.loads(run.output)["seed"] is None


def test_81_seed_walks_back_the_continues_chain_past_an_undelivered_folder(project):
    """前のフォルダが未納品（途中でやめた）なら、前の作業の道を遡って納品済みの版を土台にする。work find も同じ。"""
    _work(project, "20261201_0900_売上分析", _new_tag(), delivered=(1,))
    second = _new_tag(f'previous_work: "{_WORK_ID}"\n').replace(_WORK_ID, _WORK_ID[:-1] + "h", 1)
    _work(project, "20261202_0900_売上分析", second)
    code, out = _start("name", "売上分析")
    assert code == 0 and out["previous"] == "3_Work/20261202_0900_売上分析"
    assert out["seed"] == "3_Work/20261201_0900_売上分析/v1"
    found = json.loads(CliRunner().invoke(cli, ["work", "find", "name", "--", "売上分析"]).output)
    assert found["seed"] == out["seed"]
