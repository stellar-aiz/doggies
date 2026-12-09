"""文脈メンテのめったに使わない 2 つの手順を、道具の最初の結果にだけ添える（#3714）。"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from doggies.commands.doberman import context_mcp, procedures
from doggies.commands.doberman.context_mcp import DobermanTools
from doggies.commands.doberman.doctor import inspect_run
from doggies.services import confinement
from doggies.services.runlog import RunLog

_TRACK = Path(".doggies/doberman/track.json")
_CANDIDATE = {
    "id": "t" + "a" * 12,
    "title": "契約書を探す",
    "request": "取引先との契約書",
    "type": "論点",
    "things": [{"name": "契約", "match": ["覚書"]}],
    "evidence": {
        "conversations": [{"kind": "husky", "key": "k1"}],
        "count": 3,
        "first": "2026-11-01",
        "last": "2026-11-20",
    },
}
_BROKEN = {"id": "t" + "b" * 12, "request": "題が欠けた候補"}
_REVIEW = {
    "id": "r" + "c" * 12,
    "kind": "no_hits",
    "usecases": [{"name": "old", "title": "古い探し方", "sha256": "0" * 64}],
    "hits": 0,
}


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    for folder in ("0_KeyContext", "2_Data"):
        (tmp_path / folder).mkdir()
    return tmp_path


def _put_track(project: Path, candidates: list[dict], reviews: list[dict]) -> None:
    (project / _TRACK).parent.mkdir(parents=True, exist_ok=True)
    document = {"format": 2, "read": None, "candidates": candidates, "declined": [], "reviews": reviews}
    (project / _TRACK).write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")


def test_ac2_first_maintenance_call_carries_the_folder_procedure(project):
    result = DobermanTools(project).call("maintenance", {"command": "read", "target": "data"})
    assert result["ok"] and result["procedure"] == procedures.MAINTENANCE
    # 現行の提示 → 変わる例と従来どおりの例 → 合意 → 提案時の版で保存 → 保存後の案内
    text = result["procedure"]
    order = [
        "今の分け方を示す",
        "変わる例と従来どおりの例",
        "合意を待つ",
        "提案時の version を expected",
        "次の巡回から",
    ]
    assert [text.index(word) for word in order] == sorted(text.index(word) for word in order)


def test_ac3_start_returns_the_procedure_and_the_candidates_and_reviews(project):
    _put_track(project, [_CANDIDATE, _BROKEN], [_REVIEW])
    result = DobermanTools(project).call("usecase", {"command": "start"})
    assert result["ok"] and result["procedure"] == procedures.USECASE
    candidate, broken = result["candidates"]
    assert candidate == {
        "id": _CANDIDATE["id"],
        "kind": "candidate",
        "title": "契約書を探す",
        "request": "取引先との契約書",
        "count": 3,
        "first": "2026-11-01",
        "last": "2026-11-20",
        "type": "論点",
        "things": [{"name": "契約", "match": ["覚書"]}],
    }
    # 欠けた候補は「無い」に丸めない
    assert broken == {"id": _BROKEN["id"], "kind": "unavailable", "titles": []}
    assert result["reviews"] == [
        {"id": _REVIEW["id"], "kind": "no_hits", "titles": ["古い探し方"], "names": ["old"], "hits": 0}
    ]
    assert "track_error" not in result


def test_ac3_start_without_candidates_starts_from_asking(project):
    result = DobermanTools(project).call("usecase", {"command": "start"})
    assert result == {"ok": True, "candidates": [], "reviews": [], "procedure": procedures.USECASE}
    assert "無ければ手順 1 から" in result["procedure"]
    assert "1. 何を追いたいか" in result["procedure"]


def test_start_reports_an_unreadable_candidates_file(project):
    (project / _TRACK).parent.mkdir(parents=True)
    (project / _TRACK).write_text("{broken", encoding="utf-8")
    with RunLog(cwd=project, dog="doberman", run_kind="chat") as log:
        result = DobermanTools(project).call("usecase", {"command": "start"})
    assert result["ok"] and result["candidates"] == [] and result["reviews"] == [] and result["track_error"]
    started = [e for e in inspect_run(project, log.dir)["events"] if e["event"] == "usecase_started"]
    assert started and started[0]["track_error"] == result["track_error"]


@pytest.mark.parametrize("extra", [{"name": "contract"}, {"candidate": "t" + "a" * 12}, {"expected": "missing"}])
def test_start_takes_only_the_command(project, extra):
    result = DobermanTools(project).call("usecase", {"command": "start", **extra})
    assert result["ok"] is False and result["reason"] == "invalid_params" and "procedure" not in result
    assert "command だけ" in result["message"]


def test_ac4_the_procedure_is_sent_once_per_tool_set(project):
    tools = DobermanTools(project)
    assert "procedure" in tools.call("maintenance", {"command": "read", "target": "data"})
    assert "procedure" not in tools.call("maintenance", {"command": "read", "target": "data"})
    assert "procedure" in tools.call("usecase", {"command": "start"})
    assert "procedure" not in tools.call("usecase", {"command": "read", "name": "contract"})
    assert "procedure" not in tools.call("usecase", {"command": "start"})


def test_ac4_a_refused_call_does_not_use_up_the_procedure(project):
    tools = DobermanTools(project)
    refused = tools.call("maintenance", {"command": "read", "target": "../outside"})
    assert refused["reason"] == "invalid_params" and "procedure" not in refused
    assert tools.call("maintenance", {"command": "read", "target": "data"})["procedure"] == procedures.MAINTENANCE


def test_ac5_other_tools_do_not_carry_a_procedure(project):
    tools = DobermanTools(project)
    calls = [
        ("context_file", {"command": "read", "path": "charter.md"}),
        ("memory", {"command": "list"}),
        ("work_find", {"kind": "text", "query": "契約"}),
        ("minutes_read", {"path": "1_Communication/Minutes/20261201_0900_x.md"}),
    ]
    for name, args in calls:
        assert "procedure" not in tools.call(name, args), name
    assert not tools.procedures_sent


def test_ac6_claude_runlog_names_the_procedure_and_doctor_reads_it(project):
    with RunLog(cwd=project, dog="doberman", run_kind="chat") as log:
        tools = DobermanTools(project)
        tools.call("maintenance", {"command": "read", "target": "data"})
        tools.call("maintenance", {"command": "read", "target": "data"})
        tools.call("usecase", {"command": "start"})
    sent = [e for e in inspect_run(project, log.dir)["events"] if e["event"] == "context_procedure_sent"]
    assert [e["procedure"] for e in sent] == ["maintenance", "usecase"]
    raw = (log.dir / "events.jsonl").read_text(encoding="utf-8")
    assert procedures.USECASE[:20] not in raw  # 手順の本文は残さない


def test_ac6_codex_stdio_keeps_one_tool_set_and_logs_per_call(project, monkeypatch):
    requests = [
        {"jsonrpc": "2.0", "id": n, "method": "tools/call",
         "params": {"name": "usecase", "arguments": {"command": "start"}}}
        for n in (1, 2)
    ]  # fmt: skip
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(json.dumps(r) + "\n" for r in requests)))
    output = io.StringIO()
    monkeypatch.setattr(sys, "stdout", output)
    context_mcp.main()
    first, second = (
        json.loads(json.loads(line)["result"]["content"][0]["text"]) for line in output.getvalue().splitlines()
    )
    assert first["procedure"] == procedures.USECASE and "procedure" not in second
    runs = sorted((project / ".doggies/logs/doberman").glob("*-context-operation*"))
    sent = [
        e["procedure"]
        for run in runs
        for e in inspect_run(project, run).get("events", [])
        if e["event"] == "context_procedure_sent"
    ]
    assert len(runs) == 2 and sent == ["usecase"]


def test_proposal_conversation_allows_start_but_not_writes(project):
    from doggies.commands.doberman import context_proposals
    from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR

    minutes = project / MINUTES_RELDIR
    minutes.mkdir(parents=True)
    (minutes / "20261201_original.md").write_text("original\n")
    context_proposals.start(project)
    (minutes / "20261202_new.md").write_text("new discussion\n")
    key = context_proposals.start(project)["chat_key"]
    tools = DobermanTools(project, key)
    assert tools.call("usecase", {"command": "start"})["ok"]
    tools = DobermanTools(project, key)
    denied = tools.call("usecase", {"command": "decline", "candidate": "t" + "a" * 12})
    assert denied["reason"] == "proposal_read_only" and "procedure" not in denied
