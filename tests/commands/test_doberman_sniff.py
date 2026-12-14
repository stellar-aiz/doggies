"""``doberman sniff``: 調べるだけ（何も書き換えず、LLM も呼ばない。#3399 5/6）。

未整備のものと先月以前の議事録があるプロジェクトで、対象ごと・対象なしで、未整備の件数としまう予定を返す（AC-2）。
実行の前後で RunLog を除く全ファイルの一覧とハッシュが一致し、LLM を呼ばない。しまう予定は、同じプロジェクトでの
``patrol --dry-run`` の予定と一致する。``MAINTENANCE.md`` と判断の記録があるプロジェクト、Shepherd の会議 id を
持つ議事録（ロックファイルもある）を含める。
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import date
from hashlib import sha256
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import (
    bury,
    data_bury,
    data_scan,
    data_tags,
    minutes_bury,
    minutes_tags,
    records,
    work_tags,
)
from tests.commands.test_doberman_patrol_maintenance import (
    _DATA,
    _MINUTES,
    _Forbidden,
    _layout,
    _minutes_text,
    _patrol,
    _write_store,
)

_WORK = Path("3_Work")
_LOGS = ".doggies/logs/"
_SESSION = "20251020-090000"


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    """先月以前の議事録（メタデータの欠けたものを含む）と、直下のデータがあるプロジェクト。今日は 2025-11-15。"""
    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2025, 11, 15))
    minutes = tmp_path / _MINUTES
    for rel, text in {
        "20251010_0900_営業会議.md": _minutes_text("営業の定例"),
        "20251011_0900_効率化会議.md": _minutes_text("効率化の検討"),
        "20251012_0900_メタデータなし.md": "# メタデータの無い会議\n本文\n",
        "20251114_0900_今月の会議.md": _minutes_text("今月"),
    }.items():
        (minutes / rel).parent.mkdir(parents=True, exist_ok=True)
        (minutes / rel).write_text(text, encoding="utf-8")
    for rel, text in {"営業_売上.csv": "月,売上\n10,100\n", "雑多.txt": "その他\n"}.items():
        (tmp_path / _DATA / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / _DATA / rel).write_text(text, encoding="utf-8")
    return tmp_path


def _forbid_llm(monkeypatch) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("sniff must not call an LLM")

    for module in (bury, data_tags, minutes_tags, work_tags):
        monkeypatch.setattr(module, "resolve", forbidden)


def _snapshot(root: Path) -> dict[str, str]:
    """RunLog（``.doggies/logs/``）を除く、全ファイルとフォルダの一覧と中身のハッシュ。"""
    found = {}
    for path in root.rglob("*"):
        rel = path.relative_to(root).as_posix()
        if rel.startswith(_LOGS) or rel in (".doggies/logs", ".doggies"):
            continue
        found[rel] = "dir" if path.is_dir() else sha256(path.read_bytes()).hexdigest()
    return found


def _sniff(project: Path, *args: str) -> dict:
    result = CliRunner().invoke(cli, ["doberman", "sniff", str(project), "--json", *args])
    assert result.exit_code == 0, result.output
    (envelope,) = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    assert envelope["event"] == "sniff_completed"
    return envelope["payload"]


def _dry_run(project: Path, target: str) -> dict:
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", target, "--dry-run", "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.output.splitlines()[-1])["payload"]


def _sniff_runs(project: Path) -> list[Path]:
    return sorted((project / ".doggies/logs/doberman").glob("*-sniff*"))


def _with_works_and_meeting(project: Path) -> None:
    """先月以前の作業と、Shepherd の会議 id を持つ議事録（会議のロックファイルつき）を足す。"""
    for name in ("20251001_0900_調査", "20251110_0900_今月の作業"):
        (project / _WORK / name / "v1").mkdir(parents=True)
    meeting = project / _MINUTES / "20251020_0900_定例.md"
    meeting.write_text(f"---\nsession_id: {_SESSION}\n---\n# 定例\n本文\n", encoding="utf-8")
    lock = project / ".doggies/shepherd/session-locks" / f"{_SESSION}.lock"
    lock.parent.mkdir(parents=True)
    lock.write_bytes(b"")


@pytest.mark.parametrize("layout", [False, True], ids=["by_date", "maintenance"])
def test_ac2_sniff_reports_counts_and_plans_and_writes_nothing_but_the_runlog(project, monkeypatch, layout):
    """AC-2: 対象ごと・対象なしで件数としまう予定を返し、RunLog のほかは何も変えず、LLM を呼ばない。"""
    _with_works_and_meeting(project)
    if layout:
        _layout(project, _MINUTES)
        _layout(project, _DATA)
        _write_store(project, "minutes")  # 記録済みの判断（営業会議 → WS1_営業）
    _forbid_llm(monkeypatch)
    before = _snapshot(project)

    everything = _sniff(project)
    assert set(everything["sniff"]) == {"minutes", "work", "data"}
    assert everything["unreviewed"]
    minutes, work = everything["sniff"]["minutes"], everything["sniff"]["work"]
    assert minutes["movable"] == len(minutes["bury"]["planned"]) > 0
    assert minutes["bury"]["dry_run"] is True and minutes["incomplete"] >= 1  # メタデータの無い議事録
    assert work["movable"] == 1
    assert [move["from"] for move in work["bury"]["planned"]] == ["20251001_0900_調査"]
    if layout:
        assert minutes["maintenance"]["outcome"] == "loaded"
        assert [move["to"] for move in minutes["bury"]["planned"]] == ["WS1_営業/20251010_0900_営業会議.md"]
        assert "bury" in everything["sniff"]["data"]
    else:
        assert "20251020_0900_定例.md" in {move["from"] for move in minutes["bury"]["planned"]}
        assert everything["sniff"]["data"]["bury"]["layout"] == "folder"  # 直置きは 1 件ずつのフォルダへ（#3501）

    for target in ("minutes", "work", "data"):
        only = _sniff(project, "--target", target)
        assert set(only["sniff"]) == {target}
        assert only["unreviewed"] == everything["unreviewed"]  # 未反映の議事録は対象によらず返す
        assert only["sniff"][target] == everything["sniff"][target]

    assert _snapshot(project) == before
    for run in _sniff_runs(project):
        events = [json.loads(line)["event"] for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        assert not any(name.endswith(("_tag_started", "_judge_started")) or name.startswith("turn_") for name in events)
        assert "sniff_started" not in events and "patrol_started" not in events
        assert "minutes_status" in events


@pytest.mark.parametrize("layout", [False, True], ids=["by_date", "maintenance"])
def test_sniff_plans_match_patrol_dry_run(project, monkeypatch, layout):
    """sniff が返すしまう予定は、同じプロジェクトでの ``patrol --dry-run`` の予定と一致する。"""
    _with_works_and_meeting(project)
    if layout:
        _layout(project, _MINUTES)
        _layout(project, _DATA)
        _write_store(project, "minutes")
    _forbid_llm(monkeypatch)
    found = _sniff(project)["sniff"]
    for target in ("minutes", "work", "data"):
        dry = _dry_run(project, target)
        if "bury" not in dry:
            assert "bury" not in found[target]
            continue
        assert found[target]["bury"]["planned"] == dry["bury"]["planned"]
        assert found[target]["bury"]["kept"] == dry["bury"]["kept"]


def test_sniff_events_name_each_target(project):
    """RunLog: 対象ごとに ``{対象}_sniffed``、数えられなければ ``{対象}_sniff_failed``（stage は sniff）。"""
    _sniff(project)
    (run,) = _sniff_runs(project)
    records = [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    sniffed = [record for record in records if record["event"].endswith("_sniffed")]
    assert [record["event"] for record in sniffed] == ["minutes_sniffed", "work_sniffed", "data_sniffed"]
    assert all(record["stage"] == "sniff" and "bury" not in record["payload"] for record in sniffed)


def test_human_output_shows_the_planned_moves_briefly(project):
    """人向けの表示: 今までの件数の行に、しまう予定の件数と最初の数件の行き先を足す。"""
    _with_works_and_meeting(project)
    output = CliRunner().invoke(cli, ["doberman", "sniff", str(project)]).output
    assert "未反映の議事録:" in output
    assert "月別フォルダへ移す予定の議事録: 4 件" in output
    assert "- 20251020_0900_定例.md → 202510/20251020_0900_定例.md" in output
    assert "しまう予定の作業: 1 件" in output
    only = CliRunner().invoke(cli, ["doberman", "sniff", str(project), "--target", "work"]).output
    assert "しまう予定の作業: 1 件" in only and "議事録:" not in only.replace("未反映の議事録:", "")


def _sniff_progress(project: Path, *args: str) -> list[dict]:
    result = CliRunner().invoke(cli, ["doberman", "sniff", str(project), "--json", "--progress", *args])
    assert result.exit_code == 0, result.output
    return [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]


def _accumulate(envelopes: list[dict]) -> dict:
    """途中経過の行だけから組み立てた結果（desktop の段階表示と同じ組み立て）。"""
    (listed,) = [e["payload"] for e in envelopes if e["event"] == "sniff_unreviewed"]
    counted = {e["payload"]["target"]: e["payload"]["counts"] for e in envelopes if e["event"] == "sniff_counted"}
    return {
        "unreviewed": listed["unreviewed"],
        "key_context": listed["key_context"],
        "sniff": counted,
        "indexes": listed["indexes"],
    }


def test_ac2_progress_lines_add_up_to_the_completed_json(project):
    """#3434 AC-2: ``--progress`` は未反映の議事録、対象ごとの件数、完了の順に出す。

    途中経過の最終値は完了 JSON と一致する。
    """
    _with_works_and_meeting(project)
    envelopes = _sniff_progress(project)
    assert [e["event"] for e in envelopes] == [
        "sniff_unreviewed",
        "sniff_counted",
        "sniff_counted",
        "sniff_counted",
        "sniff_completed",
    ]
    assert envelopes[0]["payload"]["targets"] == ["minutes", "work", "data"]
    assert [e["payload"]["target"] for e in envelopes[1:4]] == ["minutes", "work", "data"]
    completed = envelopes[-1]["payload"]
    assert _accumulate(envelopes) == completed
    # 途中経過を付けなくても、完了の内容は同じ（既存の利用者の出力は 1 行のまま。_sniff が 1 行を確かめる）。
    assert _sniff(project) == completed

    only = _sniff_progress(project, "--target", "work")
    assert only[0]["payload"]["targets"] == ["work"]
    assert _accumulate(only) == only[-1]["payload"]


def test_ac2_progress_keeps_counted_targets_when_one_target_fails(project, monkeypatch):
    """#3434 AC-2: ある対象を数えられなくても、途中経過にその失敗が出て、ほかの対象の結果は残る。"""
    from doggies.commands.doberman import sniff

    def broken(*_args):
        raise PermissionError("denied")

    _write_pages(project, _INDEX / "work", "ALL_INDEX.md")
    monkeypatch.setitem(sniff._TARGETS, "work", broken)
    envelopes = _sniff_progress(project)
    assert envelopes[0]["payload"]["indexes"] == [{"target": "work", "pages": [".doggies/index/work/ALL_INDEX.md"]}]
    counted = _accumulate(envelopes)["sniff"]
    assert counted["work"] == {"error": "PermissionError"}
    assert "error" not in counted["minutes"] and "error" not in counted["data"]
    assert _accumulate(envelopes) == envelopes[-1]["payload"]


def test_progress_requires_json(project):
    """``--progress`` は機械向けの行なので、人向けの表示と一緒には使えない。"""
    result = CliRunner().invoke(cli, ["doberman", "sniff", str(project), "--progress"])
    assert result.exit_code != 0
    assert "--json" in result.output


def test_doctor_knows_every_sniff_target():
    """doctor は sniff を import しないので、対象の名前を持ち直している。ずれると見分けと語彙から漏れる。"""
    from doggies.commands.doberman import doctor, sniff

    assert tuple(sniff._TARGETS) == doctor._SNIFF_TARGETS
    for target in sniff._TARGETS:
        assert {f"{target}_sniffed", f"{target}_sniff_failed"} <= doctor._SNIFF_MARKERS & set(doctor._VOCABULARY)


_INDEX = Path(".doggies/index")
_GENERATED = "<!-- generated by doggies -->\n# 目次\n"


def _write_pages(project: Path, reldir: Path, *names: str) -> None:
    (project / reldir).mkdir(parents=True, exist_ok=True)
    for name in names:
        (project / reldir / name).write_text(_GENERATED, encoding="utf-8")


def _events(project: Path, target: str | None = None) -> dict[str, dict]:
    (run,) = _sniff_runs(project)
    lines = (run / "events.jsonl").read_text(encoding="utf-8").splitlines()
    return {
        record["event"]: record["payload"]
        for record in map(json.loads, lines)
        if target is None or record["payload"].get("target") == target
    }


def test_3608_sniff_returns_the_index_of_each_target_but_not_old_pages(project):
    """#3608 AC-1・AC-3: 対象ごとに実在する目次を返す。目次の無い対象は空。目次は 1 ファイルなので、以前の続きの
    ページ（人が書いた物も含む）は開ける目次として返さない（#11）。"""
    _write_pages(project, _INDEX / "minutes", "ALL_INDEX_10.md", "ALL_INDEX_2.md", "ALL_INDEX.md", "README.md")
    _write_pages(project, _INDEX / "data", "ALL_INDEX.md")
    indexes = _sniff(project)["indexes"]
    minutes = {
        "target": "minutes",
        "pages": [".doggies/index/minutes/ALL_INDEX.md"],
    }
    assert indexes == [minutes, {"target": "data", "pages": [".doggies/index/data/ALL_INDEX.md"]}]
    from doggies.commands.doberman import doctor

    logged = _events(project, "minutes")["target_index_listed"]
    assert doctor._vocabulary_entry("target_index_listed", logged)["pages"] == minutes["pages"]
    assert _sniff(project, "--target", "minutes")["indexes"] == [minutes]


def test_3608_sniff_lists_pages_even_when_the_target_is_not_counted(project):
    """#3608 AC-1: 整備の対象フォルダが無くても、残っている目次は開ける。"""
    _write_pages(project, _INDEX / "work", "ALL_INDEX.md")
    found = _sniff(project, "--target", "work")
    assert found["sniff"]["work"]["index"] == "work_dir_missing"
    assert found["indexes"] == [{"target": "work", "pages": [".doggies/index/work/ALL_INDEX.md"]}]


@pytest.mark.skipif(os.name == "nt", reason="POSIX のリンク")
def test_3608_sniff_does_not_return_links_and_says_so(project, tmp_path_factory):
    """#3608: リンクのページは返さず、除外した名前と列挙失敗の理由をログに残す。"""
    outside = tmp_path_factory.mktemp("outside")
    (outside / "secret.md").write_text("外の物\n", encoding="utf-8")
    (project / _INDEX / "minutes").mkdir(parents=True)
    (project / _INDEX / "minutes" / "ALL_INDEX.md").symlink_to(outside / "secret.md")
    (project / _INDEX / "data").symlink_to(outside, target_is_directory=True)
    assert _sniff(project)["indexes"] == []
    from doggies.commands.doberman import doctor

    listed = _events(project, "minutes")["target_index_listed"]
    assert doctor._vocabulary_entry("target_index_listed", listed)["refused"] == ["ALL_INDEX.md"]
    failed = _events(project, "data")["target_index_list_failed"]
    assert doctor._vocabulary_entry("target_index_list_failed", failed)["reason"] in ("OSError", "NotADirectoryError")


#: Issue #113 で消した探し方の機能が案件に残したファイル。
_REMOVED_USECASE_FILES = {
    ".doggies/doberman/definitions/usecases/sales.md": "---\ndescription: 売上\nfind: []\n---\n",
    ".doggies/index/sales_INDEX.md": "# 売上\n",
    ".doggies/doberman/track.json": '{"format": 1, "candidates": [], "reviews": []}\n',
}


def test_113_sniff_neither_lists_nor_touches_the_removed_usecase_files(project):
    """Issue #113 AC-4: 残った探し方の定義・目次・候補を読まず、書き換えず、出力に ``track`` も名前つきの目次も無い。"""
    for rel, text in _REMOVED_USECASE_FILES.items():
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_bytes(text.encode("utf-8"))
    _write_pages(project, _INDEX / "minutes", "ALL_INDEX.md")
    payload = _sniff(project)
    progress = _sniff_progress(project)
    assert payload["indexes"] == [{"target": "minutes", "pages": [".doggies/index/minutes/ALL_INDEX.md"]}]
    for envelope in (payload, *(line["payload"] for line in progress)):
        assert "track" not in envelope
    assert progress[0]["payload"]["indexes"] == payload["indexes"]
    for rel, text in _REMOVED_USECASE_FILES.items():
        assert (project / rel).read_bytes() == text.encode("utf-8")


def test_3608_sniff_reports_an_unreadable_index_folder(project, monkeypatch):
    """#3608: 目次のフォルダを読めなければ一覧から外し、ログに理由を残す。"""
    from doggies.commands.doberman import records

    def broken(*_args):
        raise PermissionError("denied")

    monkeypatch.setattr(records, "list_pages", broken)
    payload = _sniff(project)
    assert payload["indexes"] == []
    assert all(
        _events(project, target)["target_index_list_failed"]["reason"] == "PermissionError"
        for target in ("minutes", "work", "data")
    )


# ---------------------------------------------------------------------------
# Issue #94: 整備では直らない物（形の合わないタグ・決められない重複・切れた参照）とルーチンの目次
# ---------------------------------------------------------------------------

_ROUTINE = _WORK / "Routine"


def _work_tag(project: Path, name: str, text: str) -> Path:
    folder = project / _WORK / name
    (folder / "v1").mkdir(parents=True)
    (folder / "TAG.md").write_text(text, encoding="utf-8")
    return folder


def _tag_problems(project: Path) -> dict[str, str]:
    """古い形の TAG.md 1 件、同じ ID の作業 2 件（目次が無いので元を決められない）、消したルーチンを指す作業 1 件、
    ルーチン 1 件とその目次。"""
    from doggies.commands.doberman import routine_tags
    from doggies.services.runlog import RunLog
    from doggies.utils.object_id import new_id

    ids = {"dup": new_id("work"), "gone": new_id("routine"), "routine": new_id("routine")}
    _work_tag(project, "20251101_0900_古い形", "---\nsummary: 古い要約\n---\n")
    for name in ("20251102_0900_元", "20251102_0900_写し"):
        _work_tag(project, name, f'---\nid: "{ids["dup"]}"\ntopics: ["価格"]\n---\n')
    _work_tag(project, "20251103_0900_切れた", f'---\nid: "{new_id("work")}"\nroutine: "{ids["gone"]}"\n---\n')
    (project / _ROUTINE / "weekly").mkdir(parents=True)
    (project / _ROUTINE / "weekly" / "SKILL.md").write_text("# 週次\n", encoding="utf-8")
    (project / _ROUTINE / "weekly" / "TAG.md").write_text(
        f'---\nid: "{ids["routine"]}"\nname: "weekly"\n---\n', encoding="utf-8"
    )
    with RunLog(cwd=project, dog="doberman", run_kind="fixture") as log:
        routine_tags.regenerate_index(project, log)
    return ids


def test_94_sniff_lists_what_patrol_cannot_fix_and_writes_nothing(project, monkeypatch):
    """AC-1: 形の合わないタグの場所と理由、決められない重複、切れた参照、ルーチンの目次が出て、何も書き換えない。"""
    ids = _tag_problems(project)
    _forbid_llm(monkeypatch)
    before = _snapshot(project)
    payload = _sniff(project)
    work = payload["sniff"]["work"]
    assert work["mismatched"] == 1
    assert work["mismatched_items"] == [{"path": "3_Work/20251101_0900_古い形/", "reasons": ["unknown_key"]}]
    assert work["duplicates"] == [
        {"id": ids["dup"], "paths": ["3_Work/20251102_0900_元/", "3_Work/20251102_0900_写し/"]}
    ]
    assert work["broken_links"] == [{"path": "3_Work/20251103_0900_切れた/", "field": "routine", "target": ids["gone"]}]
    assert work["duplicates_total"] == 1 and work["broken_links_total"] == 1
    assert {"target": "routine", "pages": [".doggies/index/routine/ALL_INDEX.md"]} in payload["indexes"]
    assert _snapshot(project) == before
    # 総数だけを RunLog の件数に写し、1 件ずつは個別のイベントに残す。どれも doctor の語彙にある。
    from doggies.commands.doberman import doctor

    events = _events(project)
    counted = doctor._vocabulary_entry("work_sniffed", events["work_sniffed"])
    assert counted["duplicates_total"] == 1 and counted["broken_links_total"] == 1
    assert "duplicates" not in events["work_sniffed"] and "mismatched_items" not in events["work_sniffed"]
    for name in ("work_tag_mismatched", "work_tag_id_duplicate", "work_index_link_broken"):
        assert name in events and name in doctor._VOCABULARY, name


def test_94_the_routine_index_is_listed_only_with_work(project):
    """AC-6: ルーチンの目次は作業を調べるときに並ぶ。目次のファイルが無ければ並ばない。"""
    assert not any(index.get("target") == "routine" for index in _sniff(project)["indexes"])
    _tag_problems(project)
    assert not any(index.get("target") == "routine" for index in _sniff(project, "--target", "minutes")["indexes"])
    assert any(index.get("target") == "routine" for index in _sniff(project, "--target", "work")["indexes"])


def test_94_lists_are_capped_and_the_totals_are_kept(project, monkeypatch):
    monkeypatch.setattr("doggies.commands.doberman.sniff._SHOWN_ITEMS", 2)
    for n in range(3):
        _work_tag(project, f"2025110{n}_0900_古い{n}", "---\nsummary: x\n---\n")
    work = _sniff(project, "--target", "work")["sniff"]["work"]
    assert work["mismatched"] == 3 and len(work["mismatched_items"]) == 2


# Issue #212: データの段の全体の走査は 1 回だけにし、しまう予定づくりにも同じ結果を使う。

#: patrol --target data の全体の走査の回数（{dry_run: 回数}）。Issue #212 の変更前に数えた値で、変えない。
_PATROL_WALKS = {False: 4, True: 2}


def _count_walks(monkeypatch) -> list[Path]:
    """データのフォルダ全体を辿る走査（``data_scan._walk``）の呼び出し。``data_bury`` などが ``scan`` を直接 import
    していても、``scan`` はこのモジュールの ``_walk`` を引くので合算される。"""
    walked: list[Path] = []
    original = data_scan._walk

    def counting(root: Path):
        walked.append(root)
        return original(root)

    monkeypatch.setattr(data_scan, "_walk", counting)
    return walked


def _data_with_everything(project: Path) -> None:
    """移す予定の直置き、動かさないフォルダ、扱えないもの（直下と中のリンク）、記録後に消えたファイルを足す。"""
    data = project / _DATA
    (data / "既存フォルダ").mkdir()
    (data / "既存フォルダ" / "中身.txt").write_text("中身\n", encoding="utf-8")
    outside = project / "outside.txt"
    outside.write_text("外\n", encoding="utf-8")
    (data / "直下のリンク.txt").symlink_to(outside)
    (data / "既存フォルダ" / "中のリンク.txt").symlink_to(outside)
    gone = {"stamp": "1:1", "sha256": "0" * 64}
    records.publish_document(
        project, data_scan.DOBERMAN_RELDIR, data_scan.CACHE_NAME, {"format": 1, "units": {"消えた.csv": gone}}
    )


def _data_events(project: Path) -> list[tuple[str, dict]]:
    (run,) = _sniff_runs(project)
    lines = (run / "events.jsonl").read_text(encoding="utf-8").splitlines()
    wanted = ("data_tag_unsupported", "data_tag_gone")
    return [(e["event"], e["payload"]) for e in map(json.loads, lines) if e["event"] in wanted]


@pytest.mark.parametrize("layout", [False, True], ids=["folder", "maintenance"])
def test_212_ac1_sniff_walks_the_data_once(project, monkeypatch, layout):
    """AC-1: ``2_Data`` があり設定が拒否されていなければ、全体の走査は 1 回（変更前は 2 回）。"""
    _data_with_everything(project)
    if layout:
        _layout(project, _DATA)
    walked = _count_walks(monkeypatch)
    _sniff(project, "--target", "data")
    assert walked == [project / _DATA]


def test_212_ac1_no_walk_without_data_or_with_a_rejected_definition(project, monkeypatch):
    """AC-1: フォルダがないとき・設定が拒否されたときは 0 回。"""
    walked = _count_walks(monkeypatch)
    _layout(project, _DATA, "---\nfolders: [\n---\n")  # 読めない YAML（拒否される）
    assert _sniff(project, "--target", "data")["sniff"]["data"]["index"] == "skipped"
    assert walked == []
    shutil.rmtree(project / _DATA)
    assert _sniff(project, "--target", "data")["sniff"]["data"]["index"] == "data_dir_missing"
    assert walked == []


@pytest.mark.parametrize("layout", [False, True], ids=["folder", "maintenance"])
def test_212_ac2_ac4_shared_scan_gives_the_same_plan_and_events(project, monkeypatch, layout):
    """AC-2/AC-4: 走査を渡しても渡さなくても、件数・しまう予定・RunLog の扱えないもの／消えたものは同じ。"""
    _data_with_everything(project)
    if layout:
        _layout(project, _DATA)
    shared = _sniff(project, "--target", "data")["sniff"]["data"]
    shared_events = _data_events(project)

    original = data_bury.bury_data

    def rescanning(*args, found=None, **kwargs):  # 変更前の動き: 自分で走査し直す
        return original(*args, **kwargs)

    monkeypatch.setattr(data_bury, "bury_data", rescanning)
    for run in _sniff_runs(project):
        shutil.rmtree(run)
    assert _sniff(project, "--target", "data")["sniff"]["data"] == shared
    assert _data_events(project) == shared_events
    assert {item["reason"] for item in shared["bury"]["kept"]} >= {"linked_entry", "awaiting_metadata"}
    # 扱えないものは直下・中のリンクが 1 件ずつ（重複なし）
    unsupported = sorted(payload["file"] for event, payload in shared_events if event == "data_tag_unsupported")
    assert unsupported == ["既存フォルダ/中のリンク.txt", "直下のリンク.txt"]
    assert [payload["files"] for event, payload in shared_events if event == "data_tag_gone"] == [["消えた.csv"]]


@pytest.mark.parametrize("dry_run", [False, True], ids=["normal", "dry_run"])
def test_212_ac3_patrol_still_rescans_after_rewriting(project, monkeypatch, dry_run):
    """AC-3: ``patrol --target data`` は ``bury_data`` に走査を渡さず、自分の走査を続ける（回数は変更前と同じ）。"""
    walked = _count_walks(monkeypatch)
    flags = ("--limit", "0", *(["--dry-run"] if dry_run else []))
    code, payload = _patrol(project, _Forbidden(), monkeypatch, "data", *flags)
    assert code == 0
    assert len(walked) == _PATROL_WALKS[dry_run]
    assert "bury" in payload


def test_212_ac7_a_file_added_after_the_walk_waits_for_the_next_sniff(project, monkeypatch, tmp_path_factory):
    """AC-7: 全体の走査後に直下へ増えたファイルは、その回は走査し直さず ``unreadable`` で見送り、次の sniff で拾う
    （sniff は中身を読まないので、直置きの未調査のファイルとして ``awaiting_metadata`` になる）。"""
    walked = _count_walks(monkeypatch)
    original = data_bury._keep_others

    def adding(root, found, maintenance, kept):
        (root / "後から.csv").write_text("a,b\n", encoding="utf-8")
        return original(root, found, maintenance, kept)

    monkeypatch.setattr(data_bury, "_keep_others", adding)
    first = _sniff(project, "--target", "data")["sniff"]["data"]
    assert len(walked) == 1
    assert {"path": "後から.csv", "reason": "unreadable"} in first["bury"]["kept"]

    monkeypatch.setattr(data_bury, "_keep_others", original)
    copy = tmp_path_factory.mktemp("copy") / "project"
    shutil.copytree(project, copy, ignore=shutil.ignore_patterns("logs"))
    second = _sniff(project, "--target", "data")["sniff"]["data"]
    assert second == _sniff(copy, "--target", "data")["sniff"]["data"]
    assert {"path": "後から.csv", "reason": "awaiting_metadata"} in second["bury"]["kept"]  # 直置きとして拾った
