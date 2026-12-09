"""追いたい論点ごとに、関連する議事録・作業・データを 1 ページにまとめる（Issue #93）。

定義は型（``type``）と物（``things``。名前と当てる言葉）で書き、目次は 3 つの ``ALL_INDEX.md`` の行のうち、話題が物の
名前か当てる言葉に完全一致する物を、物ごとの欄に並べる。整備（patrol）を CLI から実際に走らせて確かめる。
"""

from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import context_mcp, data_tags, doctor, minutes_bury, stages, usecase_index
from doggies.domain.common.ports import TurnResult
from doggies.services import confinement
from doggies.services.runlog import RunLog
from doggies.utils.object_id import new_id

_INDEX = Path(".doggies/index")
_USECASES = Path(".doggies/doberman/definitions/usecases")
_MINUTES = Path("1_Communication/Minutes")
_WORK = Path("3_Work")
_PRICING = "type: 論点\nthings:\n  - {name: 価格改定, match: [値上げ]}\n  - {name: 支払条件}\n"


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
        values = {"kind": "文書・報告書", "summary": "資料の概要", "short_name": "資料", "topics": ["値上げ"]}
        return TurnResult(text="", session_id="s", structured_output={key: values[key] for key in keys})


def _minutes(project: Path, name: str, *topics: str) -> None:
    path = project / _MINUTES / name
    path.parent.mkdir(parents=True, exist_ok=True)
    day = f"{name[:4]}-{name[4:6]}-{name[6:8]}"
    head = f"id: {new_id('minutes')}\ntitle: 定例\ndate: {day}\ntopics: [{', '.join(topics)}]"
    path.write_text(f"---\n{head}\n---\n本文\n", encoding="utf-8")


def _work(project: Path, name: str, *topics: str) -> None:
    folder = project / _WORK / name
    (folder / "v1" / "outputs").mkdir(parents=True)
    (folder / "TAG.md").write_text(f"---\nid: {new_id('work')}\ntopics: [{', '.join(topics)}]\n---\n", encoding="utf-8")
    (folder / "v1" / "outputs" / "a.md").write_text("x", encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2026, 11, 30))  # 2026-11 の日付の置き場を動かさない
    monkeypatch.setattr(data_tags, "resolve", _Fake().resolve)
    _minutes(tmp_path, "20261101_1000_定例.md", "価格改定")
    _minutes(tmp_path, "20261103_1000_定例.md", "価格改定", "体制")
    _minutes(tmp_path, "20261102_1000_定例.md", "価格改定")
    _minutes(tmp_path, "20261104_1000_定例.md", "価格改定の周知")
    _minutes(tmp_path, "20261105_1000_定例.md", "体制")
    _work(tmp_path, "20261101_0900_値上げ案", "値上げ")
    _work(tmp_path, "20261102_0900_写真整理", "写真の整理")
    (tmp_path / "2_Data/20261101_価格表").mkdir(parents=True)
    (tmp_path / "2_Data/20261101_価格表/本体.md").write_text("# 価格表\n", encoding="utf-8")
    return tmp_path


def _define(project: Path, name: str, head: str, guide: str = "") -> None:
    (project / _USECASES).mkdir(parents=True, exist_ok=True)
    (project / _USECASES / f"{name}.md").write_text(f"---\ndescription: {name} の目次\n{head}---\n{guide}", "utf-8")


def _patrol(project: Path, target: str) -> tuple[int, dict]:
    args = ["doberman", "patrol", str(project), "--target", target, "--json"]
    result = CliRunner().invoke(cli, [*args, *([] if target == "data" else ["--limit", "0"])])
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return result.exit_code, lines[-1]["payload"]


def _patrol_all(project: Path) -> dict:
    for target in ("minutes", "work", "data"):
        code, payload = _patrol(project, target)
        assert code == 0, payload
    return payload


def _events(project: Path) -> list[dict]:
    run = sorted((project / ".doggies/logs/doberman").glob("*-patrol*"))[-1]
    lines = (run / "events.jsonl").read_text(encoding="utf-8").splitlines()
    return [{"event": entry["event"], **entry["payload"]} for entry in map(json.loads, lines)]


def _index(project: Path, name: str) -> str:
    return (project / _INDEX / f"{name}_INDEX.md").read_text(encoding="utf-8")


def _section(text: str, thing: str) -> list[str]:
    """物の欄の行の場所（欄の順）。"""
    part = text.split(f"\n## {thing}\n", 1)[1].split("\n## ", 1)[0]
    return [json.loads(line[2:])["path"] for line in part.splitlines() if line.startswith("- {")]


def _all_rows(project: Path, target: str) -> dict[str, str]:
    text = (project / _INDEX / target / "ALL_INDEX.md").read_text(encoding="utf-8")
    return {json.loads(line[2:])["path"]: line for line in text.splitlines() if line.startswith("- {")}


def test_ac1_ac3_rows_whose_topic_is_the_name_or_a_match_word_are_listed_per_thing(project):
    _define(project, "pricing", _PRICING)
    payload = _patrol_all(project)
    assert payload["index"]["usecases"]["definitions"][0] == {
        "usecase": "pricing", "outcome": "written", "reason": None, "hits": 5,
    }  # fmt: skip
    text = _index(project, "pricing")
    assert _section(text, "価格改定") == [
        "1_Communication/Minutes/20261103_1000_定例.md",
        "1_Communication/Minutes/20261102_1000_定例.md",
        "1_Communication/Minutes/20261101_1000_定例.md",
        "3_Work/20261101_0900_値上げ案",
        "2_Data/20261101_価格表",
    ]
    assert _section(text, "支払条件") == []
    assert "周知" not in text and "写真" not in text and "20261105" not in text
    assert "最新" not in text and "latest" not in text
    # 欄の行は ALL_INDEX.md の行と同じ
    rows = {**_all_rows(project, "minutes"), **_all_rows(project, "work"), **_all_rows(project, "data")}
    listed = [line for line in text.splitlines() if line.startswith("- {")]
    assert listed and all(rows[json.loads(line[2:])["path"]] == line for line in listed)
    written = next(e for e in _events(project) if e["event"] == "usecase_index_written")
    assert written["thing_hits"] == [5, 0] and written["empty_things"] == [1]
    settled = next(e for e in _events(project) if e["event"] == "usecase_index_settled")
    assert settled["sources"] == ["loaded", "loaded", "loaded"]  # 議事録・作業・データの順
    assert settled["rows"][:2] == [5, 2]


def test_ac2_exact_match_only_width_case_and_spaces_do_not_matter(project):
    _minutes(project, "20261106_1000_定例.md", "ＰＲＩＣＥ  Review")
    _define(project, "review", "type: 論点\nthings:\n  - {name: price review}\n  - {name: 価格}\n")
    _patrol(project, "minutes")
    text = _index(project, "review")
    assert [p.rsplit("/", 1)[1] for p in _section(text, "price review")] == ["20261106_1000_定例.md"]
    assert _section(text, "価格") == []


def test_ac4_bad_definitions_are_rejected_whole_and_others_are_written(project):
    _define(project, "a-legacy", "find:\n  - target: minutes\n    any: [価格]\n")
    _define(project, "b-unknown", _PRICING + "model: opus\n")
    _define(project, "c-things", "type: 論点\nthings:\n" + "".join(f"  - {{name: 物{n}}}\n" for n in range(21)))
    words = ", ".join(f"語{n}" for n in range(21))
    _define(project, "d-words", f"type: 論点\nthings:\n  - {{name: 甲, match: [{words}]}}\n")
    _define(project, "e-good", _PRICING)
    code, payload = _patrol(project, "minutes")
    entries = {e["usecase"]: e for e in payload["index"]["usecases"]["definitions"]}
    assert code == 0
    assert {name: e["reason"] for name, e in entries.items() if e["outcome"] == "rejected"} == {
        "a-legacy": "legacy_find", "b-unknown": "schema", "c-things": "schema", "d-words": "schema",
    }  # fmt: skip
    assert "古い形" in entries["a-legacy"]["message"]
    assert entries["e-good"]["outcome"] == "written"
    assert sorted(p.name for p in (project / _INDEX).glob("*_INDEX.md")) == ["e-good_INDEX.md"]
    rejected = [e for e in _events(project) if e["event"] == "usecase_definition_rejected"]
    assert [(e["usecase"], e["reason"], e["keyword"], e["location"]) for e in rejected] == [
        ("a-legacy", "legacy_find", None, "find"),
        ("b-unknown", "schema", "additionalProperties", "model"),
        ("c-things", "schema", "maxItems", "things"),
        ("d-words", "schema", "maxItems", "things.0.match"),
    ]


def test_ac4_a_rejected_definition_keeps_its_old_index(project):
    _define(project, "pricing", _PRICING)
    _patrol(project, "minutes")
    before = _index(project, "pricing")
    _define(project, "pricing", "find:\n  - target: minutes\n    any: [価格]\n")
    _patrol(project, "minutes")
    assert _index(project, "pricing") == before


def _tag_bytes(project: Path) -> dict[str, bytes]:
    files = [*(project / _MINUTES).rglob("*.md"), *(project / _WORK).rglob("TAG.md"), *(project / "2_Data").rglob("*")]
    return {str(p): p.read_bytes() for p in files if p.is_file()}


def test_ac5_ac6_ac8_making_the_index_changes_no_tag_calls_no_llm_and_is_repeatable(project, monkeypatch):
    _patrol_all(project)  # タグと型ごとの目次を先に作る
    _define(project, "pricing", _PRICING, "経緯は前の作業をさかのぼる。\n")
    before = _tag_bytes(project)

    def no_llm(*args: object, **kwargs: object):
        raise AssertionError("LLM was called")

    monkeypatch.setattr(data_tags, "resolve", no_llm)
    monkeypatch.setattr("doggies.services.llm.factory.resolve", no_llm)
    with RunLog(cwd=project, dog="doberman", run_kind="patrol") as log:
        first = usecase_index.regenerate(project, log)
        page = (project / _INDEX / "pricing_INDEX.md").read_bytes()
        second = usecase_index.regenerate(project, log)
    assert first["definitions"][0]["outcome"] == "written" and second["definitions"][0]["outcome"] == "unchanged"
    assert (project / _INDEX / "pricing_INDEX.md").read_bytes() == page
    assert _tag_bytes(project) == before


def test_missing_all_index_counts_as_zero_rows(project):
    _define(project, "pricing", _PRICING)
    _patrol(project, "minutes")
    settled = next(e for e in _events(project) if e["event"] == "usecase_index_settled")
    assert settled["sources"][2] == "absent" and settled["rows"][2] == 0


def test_an_unreadable_all_index_writes_and_removes_nothing(project, tmp_path_factory):
    _define(project, "pricing", _PRICING)
    _patrol_all(project)
    before = _index(project, "pricing")
    outside = tmp_path_factory.mktemp("outside") / "ALL_INDEX.md"
    outside.write_text("", encoding="utf-8")
    (project / _INDEX / "data" / "ALL_INDEX.md").unlink()
    os.symlink(outside, project / _INDEX / "data" / "ALL_INDEX.md")
    (project / _USECASES / "pricing.md").unlink()
    with RunLog(cwd=project, dog="doberman", run_kind="patrol") as log:
        _define(project, "other", _PRICING)
        result = usecase_index.regenerate(project, log)
    assert result["outcome"] == "source_unreadable" and result["reason"] == "data" and result["removed"] == []
    assert _index(project, "pricing") == before and not (project / _INDEX / "other_INDEX.md").exists()
    # 読む関数が欠けた一覧を返さない（行は渡さず、型ごとの状態は残す）
    with pytest.raises(usecase_index.SourcesUnreadable) as caught:
        usecase_index.sources(project)
    assert caught.value.targets == ["data"] and caught.value.sources.candidates == []
    assert caught.value.sources.states["minutes"] == "loaded" and caught.value.sources.states["data"] != "loaded"
    (settled,) = [e for e in _events(project) if e["event"] == "usecase_index_settled"][-1:]
    assert settled["sources"][:2] == ["loaded", "loaded"] and settled["sources"][2] not in ("loaded", "absent")
    # 会話の保存も、定義だけ保存して目次は書かない
    saved = _save(project, "third", "claude")
    assert saved["ok"] and saved["index"]["outcome"] == "source_unreadable"
    assert not (project / _INDEX / "third_INDEX.md").exists()


def test_ac12_new_events_and_fields_are_in_the_doctor_vocabulary(project):
    _define(project, "pricing", _PRICING)
    _define(project, "legacy", "find:\n  - target: minutes\n    any: [価格]\n")
    _patrol(project, "minutes")
    for entry in _events(project):
        if entry["event"].startswith("usecase_"):
            names, counts, files, _failure = doctor._VOCABULARY[entry["event"]]
            assert set(entry) - {"event", "stage", "level"} <= set(names) | set(counts) | set(files), entry
    # 語彙にあるだけでなく、doctor の出力に値が残る（一覧・数の形が doctor の読める形である）
    run = sorted((project / ".doggies/logs/doberman").glob("*-patrol*"))[-1]
    shown = {e["event"]: e for e in doctor.inspect_run(project, run)["events"]}
    assert shown["usecase_index_written"]["thing_hits"] == [3, 0] and shown["usecase_index_written"][
        "empty_things"
    ] == [1]
    assert shown["usecase_index_settled"]["sources"] == ["loaded", "absent", "absent"]
    assert shown["usecase_index_settled"]["rows"][1:] == [0, 0]
    text = doctor.__doc__ or ""
    assert "usecase_definitions_checked" in text and "no_topics" in text and "track_topics" in text


_THINGS = [{"name": "価格改定", "match": ["値上げ"]}, {"name": "支払条件"}]


def _save(project: Path, name: str, via: str, **values: object) -> dict:
    args = {"command": "save", "name": name, "expected": "missing", "description": "価格の論点", "type": "論点",
            "things": _THINGS, "guide": ""} | values  # fmt: skip
    tools = context_mcp.DobermanTools(project)
    if via == "claude":
        return tools.call("usecase", args)
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "usecase", "arguments": args}}
    response = context_mcp._dispatch(request, tools)
    assert response is not None
    return json.loads(response["result"]["content"][0]["text"])


def test_saving_writes_the_index_the_same_for_both_providers(project):
    _patrol_all(project)
    claude, codex = _save(project, "via_claude", "claude"), _save(project, "via_codex", "codex")
    assert claude["ok"] and claude["index"]["hits"] == 5 and claude["index"]["outcome"] == "written"
    assert claude["things"] == [{"name": "価格改定", "hits": 5}, {"name": "支払条件", "hits": 0}]
    assert len(claude["head"]) == 5

    def same(result: dict) -> dict:
        return {k: v for k, v in result.items() if k not in ("name", "definition")} | {
            "index": result["index"] | {"path": None}
        }

    assert same(claude) == same(codex)
    assert _index(project, "via_claude").replace("via_claude", "x") == _index(project, "via_codex").replace(
        "via_codex", "x"
    )
    read = context_mcp.DobermanTools(project).call("usecase", {"command": "read", "name": "via_claude"})
    assert read["values"] == {"description": "価格の論点", "type": "論点", "things": _THINGS, "guide": ""}


@pytest.mark.parametrize("key", ["find", "model", "write_to"])
def test_ac7_the_tool_refuses_keys_outside_the_definition(project, key):
    result = _save(project, "k", "claude", **{key: ["x"]})
    assert result["ok"] is False and not (project / _USECASES / "k.md").exists()


def test_reading_a_legacy_definition_returns_the_problem_to_rewrite_it(project):
    _define(project, "legacy", "find:\n  - target: minutes\n    any: [価格]\n")
    read = context_mcp.DobermanTools(project).call("usecase", {"command": "read", "name": "legacy"})
    assert "values" not in read and "古い形" in read["problem"] and "find:" in read["text"]
