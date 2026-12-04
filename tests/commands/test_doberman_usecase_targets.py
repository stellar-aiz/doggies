"""探し方ごとの目次の対象を、データに加えて議事録・作業にも広げる（#3572）。"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import context_mcp, data_tags, doctor, minutes_bury, stages
from doggies.domain.common.ports import TurnResult
from doggies.services import confinement

_INDEX = Path(".doggies/index")
_USECASES = Path(".doggies/doberman/definitions/usecases")
_MINUTES = Path("1_Communication/Minutes")
_WORK = Path("3_Work")


class _Fake:
    def resolve(self, spec, *, ctx, backend_name):
        assert spec in (stages.DOBERMAN_TAG_DATA, stages.DOBERMAN_TAG_DATA_FOLDER)
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        keys = re.search(r"返す項目: (.+)\n", prompt)[1].split(", ")  # type: ignore[index]
        values = {"kind": "文書・報告書", "summary": "資料の概要", "short_name": "資料", "topic": "話題"}
        return TurnResult(text="", session_id="s", structured_output={key: values[key] for key in keys})


def _minutes(project: Path, name: str, title: str, agenda: str) -> None:
    path = project / _MINUTES / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\ntitle: {title}\nparticipants: [甲, 乙]\nagenda: {agenda}\n---\n本文\n", encoding="utf-8")


def _work(project: Path, name: str, summary: str, output: str) -> None:
    folder = project / _WORK / name
    (folder / "v1" / "outputs").mkdir(parents=True)
    (folder / "TAG.md").write_text(f"---\nsummary: {summary}\n---\n", encoding="utf-8")
    (folder / "v1" / "outputs" / output).write_text("x", encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2026, 11, 30))
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2026, 11, 30))  # 2026-11 の日付の置き場を動かさない
    _minutes(tmp_path, "20261103_1000_定例.md", "週次の定例", "予算の決定")
    _minutes(tmp_path, "20261101_1000_定例.md", "週次の定例", "体制")
    _minutes(tmp_path, "20261102_1000_面談.md", "顧客との面談", "要件")
    _work(tmp_path, "20261101_0900_市場調査", "市場の整理", "市場規模.xlsx")
    _work(tmp_path, "20261102_0900_契約確認", "契約の条件の確認", "論点.md")
    _work(tmp_path, "20261103_0900_写真整理", "写真の整理", "一覧.md")
    return tmp_path


def _define(project: Path, name: str, find: str, guide: str = "") -> None:
    (project / _USECASES).mkdir(parents=True, exist_ok=True)
    text = f"---\ndescription: {name} の目次\nfind:\n{find}---\n{guide}"
    (project / _USECASES / f"{name}.md").write_text(text, encoding="utf-8")


def _patrol(project: Path, monkeypatch, target: str) -> tuple[int, dict]:
    monkeypatch.setattr(data_tags, "resolve", _Fake().resolve)
    args = ["doberman", "patrol", str(project), "--target", target, "--json"]
    result = CliRunner().invoke(cli, [*args, *([] if target == "data" else ["--limit", "0"])])
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return result.exit_code, lines[-1]["payload"]


def _events(project: Path) -> list[dict]:
    run = sorted((project / ".doggies/logs/doberman").glob("*-patrol*"))[-1]
    lines = (run / "events.jsonl").read_text(encoding="utf-8").splitlines()
    return [{"event": entry["event"], **entry["payload"]} for entry in map(json.loads, lines)]


def _rows(paths: list[Path]) -> list[str]:
    return [line for p in paths for line in p.read_text(encoding="utf-8").splitlines() if line.startswith("- ")]


def _all_rows(project: Path, target: str) -> list[str]:
    return _rows(sorted((project / _INDEX / target).glob("ALL_INDEX*.md")))


def _index(project: Path, name: str) -> str:
    return (project / _INDEX / f"{name}_INDEX.md").read_text(encoding="utf-8")


def test_ac1_minutes_hits_are_listed_with_the_all_index_lines(project, monkeypatch):
    _define(project, "weekly", "  - target: minutes\n    any: [定例]\n    none: [体制]\n")
    code, payload = _patrol(project, monkeypatch, "minutes")
    assert code == 0 and payload["index"]["usecases"]["definitions"][0]["hits"] == 1
    rows = [row for row in _all_rows(project, "minutes") if "20261103_1000_定例" in row]
    assert _rows([project / _INDEX / "weekly_INDEX.md"]) == rows
    text = _index(project, "weekly")
    assert "当たった議事録：1 件（1 行が 1 件）。当たった行の場所の議事録を開く。\n" in text
    assert "この一覧に無い物は、.doggies/index/minutes/ALL_INDEX.md を検索する。\n" in text
    assert "面談" not in text and "体制" not in text.split("\n\n", 3)[-1]


def test_ac2_work_hits_are_listed_with_the_all_index_lines(project, monkeypatch):
    _define(project, "market", "  - target: work\n    any: [市場規模, 契約]\n")
    code, _payload = _patrol(project, monkeypatch, "work")
    assert code == 0
    rows = [row for row in _all_rows(project, "work") if "市場調査" in row or "契約確認" in row]
    assert len(rows) == 2 and _rows([project / _INDEX / "market_INDEX.md"]) == rows
    assert "当たった作業：2 件（1 行が 1 作業）。" in _index(project, "market")


def test_ac3_mixed_targets_are_grouped_data_minutes_work(project, monkeypatch):
    (project / "2_Data/20261101_契約").mkdir(parents=True)
    (project / "2_Data/20261101_契約/本体.md").write_text("# 契約\n", encoding="utf-8")
    _define(
        project,
        "contract",
        "  - target: work\n    any: [契約]\n  - target: minutes\n    any: [面談]\n  - target: data\n    any: [契約]\n",
    )
    code, payload = _patrol(project, monkeypatch, "data")
    assert code == 0 and payload["index"]["usecases"]["definitions"][0]["hits"] == 3
    rows = _rows([project / _INDEX / "contract_INDEX.md"])
    assert [row.split("/", 1)[0] for row in rows] == ["- 2_Data", "- 1_Communication", "- 3_Work"]
    text = _index(project, "contract")
    found = [line for line in text.splitlines() if line.startswith("当たった")]
    assert [line.split("：")[0] for line in found] == ["当たったデータ", "当たった議事録", "当たった作業"]
    searched = [line for line in text.splitlines() if line.startswith("この一覧に無い物は")]
    assert [line.split("index/")[1].split("/")[0] for line in searched] == ["data", "minutes", "work"]
    settled = next(e for e in _events(project) if e["event"] == "usecase_index_settled")
    assert settled["targets"] == ["data", "minutes", "work"] and (settled["minutes"], settled["work"]) == (3, 3)


def test_ac4_patrolling_only_minutes_or_only_work_updates_the_usecase_index(project, monkeypatch):
    _define(project, "weekly", "  - target: minutes\n    any: [定例]\n  - target: work\n    any: [調査]\n")
    _patrol(project, monkeypatch, "minutes")
    _minutes(project, "20261104_1000_定例.md", "週次の定例", "日程")
    _patrol(project, monkeypatch, "minutes")
    assert "20261104_1000_定例.md" in _index(project, "weekly")
    assert not any(e["event"] == "data_index_written" for e in _events(project))
    _work(project, "20261104_0900_追加調査", "追加", "a.md")
    _patrol(project, monkeypatch, "work")
    assert "20261104_0900_追加調査" in _index(project, "weekly")


def test_ac5_data_only_definitions_do_not_scan_minutes_or_work(project, monkeypatch):
    _define(project, "contract", "  - target: data\n    any: [契約]\n")
    _patrol(project, monkeypatch, "minutes")
    settled = next(e for e in _events(project) if e["event"] == "usecase_index_settled")
    assert settled["targets"] == ["data"] and settled["minutes"] is None and settled["work"] is None


def test_a_rejected_minutes_definition_keeps_the_usecase_index_and_says_so(project, monkeypatch):
    _define(project, "weekly", "  - target: minutes\n    any: [定例]\n")
    _define(project, "work-only", "  - target: work\n    any: [調査]\n")
    _patrol(project, monkeypatch, "minutes")
    before = _index(project, "weekly")
    (project / ".doggies/doberman/definitions/minutes.md").write_text("---\nunknown: 1\n---\n", encoding="utf-8")
    _minutes(project, "20261104_1000_定例.md", "週次の定例", "日程")
    code, payload = _patrol(project, monkeypatch, "work")
    entries = {entry["usecase"]: entry for entry in payload["index"]["usecases"]["definitions"]}
    assert (
        entries["weekly"] | {"outcome": "skipped", "reason": "target_unavailable", "target": "minutes"}
        == (entries["weekly"])
    )
    assert entries["work-only"]["outcome"] == "unchanged" and _index(project, "weekly") == before
    skipped = next(e for e in _events(project) if e["event"] == "usecase_index_written" and e["usecase"] == "weekly")
    assert (skipped["outcome"], skipped["target"], skipped["detail"]) == ("skipped", "minutes", "definition_rejected")
    settled = next(e for e in _events(project) if e["event"] == "usecase_index_settled")
    assert settled["unavailable"] == ["minutes"] and settled["skipped"] == 1
    # 人向けの表示も、変えなかったことと理由を出す
    monkeypatch.setattr(data_tags, "resolve", _Fake().resolve)
    shown = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", "work", "--limit", "0"])
    assert "議事録の整備定義 .doggies/doberman/definitions/minutes.md を使えないので、変えていません。" in shown.output


def test_new_events_and_fields_are_in_the_doctor_vocabulary(project, monkeypatch):
    _define(project, "weekly", "  - target: minutes\n    any: [定例]\n")
    (project / ".doggies/doberman/definitions").mkdir(parents=True, exist_ok=True)
    (project / ".doggies/doberman/definitions/work.md").write_text("---\nunknown: 1\n---\n", encoding="utf-8")
    _define(project, "work-only", "  - target: work\n    any: [調査]\n")
    _patrol(project, monkeypatch, "minutes")
    for entry in _events(project):
        if entry["event"].startswith("usecase_"):
            names, counts, files, _failure = doctor._VOCABULARY[entry["event"]]
            assert set(entry) - {"event", "stage", "level"} <= set(names) | set(counts) | set(files), entry


_TOOL_FIND = [{"target": "minutes", "any": ["定例"]}, {"target": "work", "any": ["契約"]}]


def _save(project: Path, name: str, via: str) -> dict:
    args = {"command": "save", "name": name, "expected": "missing", "description": "定例と契約",
            "find": _TOOL_FIND, "guide": ""}  # fmt: skip
    tools = context_mcp.DobermanTools(project)
    if via == "claude":
        return tools.call("usecase", args)
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "usecase", "arguments": args}}
    response = context_mcp._dispatch(request, tools)
    assert response is not None and not response["result"]["isError"]
    return json.loads(response["result"]["content"][0]["text"])


def test_ac6_saving_minutes_and_work_conditions_writes_the_index_the_same_for_both_providers(project):
    claude, codex = _save(project, "via_claude", "claude"), _save(project, "via_codex", "codex")
    assert claude["ok"] and claude["index"]["hits"] == 3 and claude["index"]["outcome"] == "written"
    assert [row.split(" | ")[0] for row in claude["head"]] == [
        "- 1_Communication/Minutes/20261103_1000_定例.md",
        "- 1_Communication/Minutes/20261101_1000_定例.md",
        "- 3_Work/20261102_0900_契約確認/",
    ]

    def same(result: dict) -> dict:
        drop = ("name", "definition")
        return {k: v for k, v in result.items() if k not in drop} | {"index": result["index"] | {"path": None}}

    assert same(claude) == same(codex)
    assert _index(project, "via_claude").replace("via_claude", "x") == _index(project, "via_codex").replace(
        "via_codex", "x"
    )


def test_ac6_unknown_targets_are_rejected_by_the_tool(project):
    result = context_mcp.DobermanTools(project).call(
        "usecase",
        {"command": "save", "name": "k", "expected": "missing", "description": "d",
         "find": [{"target": "knowledge", "any": ["甲"]}], "guide": ""},
    )  # fmt: skip
    assert (result["ok"], result["reason"], result["keyword"]) == (False, "schema", "enum")
    assert "data・minutes・work" in result["message"]
    assert not (project / _USECASES / "k.md").exists()


def test_saving_with_a_rejected_target_definition_saves_and_says_the_index_was_not_written(project):
    (project / ".doggies/doberman/definitions").mkdir(parents=True, exist_ok=True)
    (project / ".doggies/doberman/definitions/work.md").write_text("---\nunknown: 1\n---\n", encoding="utf-8")
    result = _save(project, "both", "claude")
    assert result["ok"] and result["index"]["outcome"] == "skipped" and result["head"] == []
    assert "作業の整備定義 .doggies/doberman/definitions/work.md を使えないので、" in result["message"]
    assert (project / _USECASES / "both.md").is_file() and not (project / _INDEX / "both_INDEX.md").exists()


def test_ac8_track_looks_for_minutes_and_work_requests_too():
    text = (Path(__file__).resolve().parents[2] / "core/dogs/doberman/track.md").read_text(encoding="utf-8")
    head, body = text.split("\n---\n", 1)
    assert "データ・議事録・作業の探し物・分析" in head
    assert "データ（資料・ファイル）・議事録・過去の作業を探す頼み" in body
    assert "データ・議事録・作業の探し物・分析でない頼み" in body
