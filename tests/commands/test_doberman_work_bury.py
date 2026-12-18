"""``patrol --target work`` の移動の段: 先月以前の作業を月・年のフォルダへ移す（#3308、``work_bury.py``）。"""

from __future__ import annotations

import json
from datetime import date
from hashlib import sha256
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import minutes_bury, records, work_bury
from doggies.services.runlog import RunLog

from tests.link_fixtures import make_dir_link

_WORK = Path("3_Work")
TODAY = date(2026, 11, 16)


@pytest.fixture(autouse=True)
def _fixed(monkeypatch):
    monkeypatch.setattr(minutes_bury, "_sleep", lambda _seconds: None)
    monkeypatch.setattr(minutes_bury, "_today", lambda: TODAY)


def _work(project: Path, place: str) -> Path:
    folder = project / _WORK / place
    (folder / "v1" / "outputs").mkdir(parents=True, exist_ok=True)
    (folder / "v1" / "outputs" / "findings.md").write_text(f"# {place}\n", encoding="utf-8")
    (folder / "TAG.md").write_text("---\nsummary: 調査\n---\n", encoding="utf-8")
    return folder


def _routine_definition(project: Path, name: str = "sample-routine") -> Path:
    """ルーチンの定義（``3_Work/Routine/<名前>/SKILL.md``、#3380）。"""
    skill = project / _WORK / "Routine" / name / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("---\nname: sample-routine\n---\n# 手順\n", encoding="utf-8")
    return skill


def _move(project: Path, *, dry_run: bool = False) -> tuple[dict, list[dict]]:
    with RunLog(cwd=project, dog="doberman", run_kind="patrol") as log:
        data = work_bury.bury_works(project, log, dry_run=dry_run)
        run = log.dir
    events = [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    return data, events


def _hashes(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): sha256(path.read_bytes()).hexdigest()
        for path in folder.rglob("*")
        if path.is_file()
    }


def _tree(project: Path) -> set[str]:
    root = project / _WORK
    return {path.relative_to(root).as_posix() for path in root.rglob("*")}


def _kept(events: list[dict]) -> dict[str, str]:
    return {e["payload"]["path"]: e["payload"]["reason"] for e in events if e["event"] == "work_bury_kept"}


def test_ac5_works_move_by_the_date_in_the_name_and_contents_stay_the_same(tmp_path):
    names = {
        "20261103_0900_今月の調査": "20261103_0900_今月の調査",
        "20261020_0900_先月の調査": "202610/20261020_0900_先月の調査",
        "20260105_0900_年初の調査": "202601/20260105_0900_年初の調査",
        "20251203_1000_昨年の分析": "2025/202512/20251203_1000_昨年の分析",
        "20251201_旧形式のメモ": "2025/202512/20251201_旧形式のメモ",
    }
    before = {name: _hashes(_work(tmp_path, name)) for name in names}
    # 直下に残っていた去年の月のフォルダは、年のフォルダの下へフォルダごと移る
    before["202511/20251110_0900_昨年秋"] = _hashes(_work(tmp_path, "202511/20251110_0900_昨年秋"))
    names["202511/20251110_0900_昨年秋"] = "2025/202511/20251110_0900_昨年秋"

    data, events = _move(tmp_path)

    for name, place in names.items():
        assert _hashes(tmp_path / _WORK / place) == before[name], name
    assert not (tmp_path / _WORK / "202511").exists()
    assert data["stayed_current_month"] == 1
    assert {(item["kind"], item["from"], item["to"]) for item in data["moved"]} == {
        ("folder", "202511", "2025/202511"),
        ("work", "20261020_0900_先月の調査", "202610/20261020_0900_先月の調査"),
        ("work", "20260105_0900_年初の調査", "202601/20260105_0900_年初の調査"),
        ("work", "20251203_1000_昨年の分析", "2025/202512/20251203_1000_昨年の分析"),
        ("work", "20251201_旧形式のメモ", "2025/202512/20251201_旧形式のメモ"),
    }
    moved = {e["payload"]["from"]: e["payload"] for e in events if e["event"] == "work_buried"}
    last_year = moved["20251203_1000_昨年の分析"]
    assert (last_year["kind"], last_year["to_year"], last_year["to_month"]) == ("work", "2025", "202512")
    (completed,) = [e["payload"] for e in events if e["event"] == "work_bury_completed"]
    assert completed | {"mode": "apply", "moved": 5, "failed": 0, "stayed": 1} == completed


def test_ac6_folders_that_must_not_move_stay_with_a_named_reason(tmp_path, monkeypatch):
    _routine_definition(tmp_path)
    _work(tmp_path, "雑多な資料")
    _work(tmp_path, "_archive/202609/20260901_0900_以前の退避")
    _work(tmp_path, ".hidden")
    _work(tmp_path, "202609")  # 月の形の名前の作業（月のフォルダではない）
    _work(tmp_path, "20261202_0900_未来")
    make_dir_link(tmp_path / _WORK / "20261003_0900_リンク", _work(tmp_path.parent / "elsewhere", "x"))
    _work(tmp_path, "20261004_0900_同名")
    _work(tmp_path, "202610/20261004_0900_同名")
    _work(tmp_path, "20261005_0900_長いパス")
    _work(tmp_path, "20261006_0900_書き込み中")
    (tmp_path / _WORK / "INDEX.md").write_text("# 目次\n", encoding="utf-8")
    (tmp_path / _WORK / "メモ.txt").write_text("x", encoding="utf-8")
    fits = records.fits
    monkeypatch.setattr(records, "fits", lambda folder, name: "長いパス" not in str(folder) and fits(folder, name))

    def sleep(_seconds):
        (tmp_path / _WORK / "20261006_0900_書き込み中" / "v1" / "draft.md").write_text("途中", encoding="utf-8")

    monkeypatch.setattr(minutes_bury, "_sleep", sleep)
    before = _tree(tmp_path)

    data, events = _move(tmp_path)

    assert _kept(events) == {
        "Routine": "routine_definitions",
        "雑多な資料": "undated",
        "_archive": "reserved_name",
        ".hidden": "hidden",
        "202609": "undated",
        "20261202_0900_未来": "future_date",
        "20261003_0900_リンク": "linked_entry",
        "20261004_0900_同名": "destination_exists",
        "20261005_0900_長いパス": "path_too_long",
        "20261006_0900_書き込み中": "still_changing",
        "INDEX.md": "not_work",
        "メモ.txt": "not_work",
    }
    assert data["moved"] == [] and data["failed"] == []
    assert _tree(tmp_path) == before | {"20261006_0900_書き込み中/v1/draft.md"}


def test_3380_ac1_routine_definitions_are_never_entered_or_moved(tmp_path):
    """#3380 AC-1・AC-4: 直下の Routine/ は中へ降りず、何も動かさず、理由 routine_definitions で残る。
    中に日付つきのフォルダや TAG.md があっても同じ。"""
    _routine_definition(tmp_path)
    _work(tmp_path, "Routine/20261001_0800_日付つき")
    before = _hashes(tmp_path / _WORK / "Routine")

    for dry_run in (True, False):
        data, events = _move(tmp_path, dry_run=dry_run)
        assert _hashes(tmp_path / _WORK / "Routine") == before
        assert data["moved"] == data["planned"] == []
        assert _kept(events) == {"Routine": "routine_definitions"}


def test_3380_ac5_dated_folder_with_an_instruction_moves_like_any_work(tmp_path):
    """#3380 AC-5: 直下に INSTRUCTION.md を持つ先月以前のフォルダは、ほかの作業と同じに移り、理由 routine は無い。
    月のフォルダの中の Routine という名前の作業も、ほかの作業と同じに扱う。"""
    folder = _work(tmp_path, "20261001_0800_週次レポート")
    (folder / "INSTRUCTION.md").write_text("# 手順\n", encoding="utf-8")
    (folder / "runs" / "20261001-0900").mkdir(parents=True)
    (folder / "runs" / "20261001-0900" / "report.md").write_text("# 報告\n", encoding="utf-8")
    month = tmp_path / _WORK / "202411" / "Routine"
    month.mkdir(parents=True)
    (month / "memo.md").write_text("x", encoding="utf-8")
    instruction_only = tmp_path / _WORK / "202609"
    instruction_only.mkdir()
    (instruction_only / "INSTRUCTION.md").write_text("# 手順\n", encoding="utf-8")
    before = _hashes(folder)

    data, events = _move(tmp_path)

    assert _hashes(tmp_path / _WORK / "202610" / "20261001_0800_週次レポート") == before
    assert {(item["from"], item["to"]) for item in data["moved"]} == {
        ("20261001_0800_週次レポート", "202610/20261001_0800_週次レポート"),
        ("202411", "2024/202411"),
    }
    assert (tmp_path / _WORK / "2024" / "202411" / "Routine" / "memo.md").is_file()
    # INSTRUCTION.md だけを持つ月の形のフォルダは、作業ではなく今年の月のフォルダ（動かさない・理由も無い）
    assert instruction_only.is_dir() and "202609" not in _kept(events)
    assert "routine" not in {e["payload"].get("reason") for e in events}


def test_ac7_second_run_moves_nothing_and_dry_run_changes_nothing(tmp_path):
    _work(tmp_path, "20261020_0900_先月の調査")
    _work(tmp_path, "20251203_1000_昨年の分析")
    before = _tree(tmp_path)

    planned, _ = _move(tmp_path, dry_run=True)
    assert _tree(tmp_path) == before
    assert planned["moved"] == [] and [item["to"] for item in planned["planned"]] == [
        "2025/202512/20251203_1000_昨年の分析",
        "202610/20261020_0900_先月の調査",
    ]

    first, _ = _move(tmp_path)
    assert len(first["moved"]) == 2
    after = _tree(tmp_path)
    second, events = _move(tmp_path)
    assert second["moved"] == [] and second["planned"] == [] and second["failed"] == []
    assert _tree(tmp_path) == after
    assert _kept(events) == {}


def test_existing_year_month_folder_is_merged_work_by_work_and_left(tmp_path):
    _work(tmp_path, "202512/20251201_0900_残っていた月")
    _work(tmp_path, "2025/202512/20251215_0900_先に移ったもの")

    data, events = _move(tmp_path)

    assert (tmp_path / _WORK / "2025/202512/20251201_0900_残っていた月/TAG.md").is_file()
    assert (tmp_path / _WORK / "202512").is_dir()
    assert _kept(events) == {"202512": "folder_left_after_merge"}
    assert [item["to"] for item in data["moved"]] == ["2025/202512/20251201_0900_残っていた月"]


def test_rename_failure_keeps_the_work_and_is_logged_as_failed(tmp_path, monkeypatch):
    _work(tmp_path, "20261020_0900_同期中")
    _work(tmp_path, "20261021_0900_移せる")
    rename = minutes_bury._rename

    def flaky(project, source, destination, *, base):
        if "同期中" in source.name:
            raise PermissionError(13, "denied")
        return rename(project, source, destination, base=base)

    monkeypatch.setattr(minutes_bury, "_rename", flaky)

    data, events = _move(tmp_path)

    assert (tmp_path / _WORK / "20261020_0900_同期中").is_dir()
    assert (tmp_path / _WORK / "202610/20261021_0900_移せる").is_dir()
    (failed,) = [e["payload"] for e in events if e["event"] == "work_bury_failed"]
    assert failed | {"kind": "work", "from": "20261020_0900_同期中", "reason": "PermissionError", "errno": 13} == failed
    assert len(data["failed"]) == 1


def test_doctor_reads_work_buries_and_reasons(tmp_path):
    _work(tmp_path, "20261020_0900_先月の調査")
    _work(tmp_path, "雑多な資料")
    _move(tmp_path)

    result = CliRunner().invoke(cli, ["doctor", "doberman", str(tmp_path), "--json"])

    (run,) = json.loads(result.output)["runs"]
    events = run["events"]
    assert {
        "event": "work_buried",
        "kind": "work",
        "to_year": "2026",
        "to_month": "202610",
        "from": "3_Work/20261020_0900_先月の調査",
        "to": "3_Work/202610/20261020_0900_先月の調査",
    } in events
    assert {"event": "work_bury_kept", "reason": "undated", "path": "3_Work/雑多な資料"} in events
    completed = next(e for e in events if e["event"] == "work_bury_completed")
    assert completed | {"mode": "apply", "moved": 1, "failed": 0} == completed


def test_ac8_the_approved_bury_command_is_gone(tmp_path):
    """承認つきの退避（``doberman bury``、#3211）は #3308 で取り除いた。

    #3399 で戻った「しまう」段だけの動詞 ``bury`` も Issue #336 で無くした（``patrol --bury --target <対象>``）。
    改名前の承認つきの退避の呼び方は、使い方の誤りで止まり、何も作らない。
    """
    result = CliRunner().invoke(cli, ["doberman", "bury", str(tmp_path)])
    assert result.exit_code == 2 and "No such command" in result.output
    assert not (tmp_path / ".doggies").exists()
