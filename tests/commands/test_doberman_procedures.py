"""文脈メンテのめったに使わない手順を、道具の最初の結果にだけ添える（#3714）。"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from doggies.services.runlog_paths import project_logs
from doggies.commands.doberman import context_mcp, procedures
from doggies.commands.doberman.context_mcp import DobermanTools
from doggies.commands.doberman.doctor import inspect_run
from doggies.services import confinement
from doggies.services.runlog import RunLog


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    for folder in ("0_KeyContext", "2_Data"):
        (tmp_path / folder).mkdir()
    return tmp_path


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


def test_ac4_the_procedure_is_sent_once_per_tool_set(project):
    tools = DobermanTools(project)
    assert "procedure" in tools.call("maintenance", {"command": "read", "target": "data"})
    assert "procedure" not in tools.call("maintenance", {"command": "read", "target": "work"})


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
    sent = [e for e in inspect_run(project, log.dir)["events"] if e["event"] == "context_procedure_sent"]
    assert [e["procedure"] for e in sent] == ["maintenance"]
    raw = (log.dir / "events.jsonl").read_text(encoding="utf-8")
    assert procedures.MAINTENANCE[:20] not in raw  # 手順の本文は残さない


def test_ac6_codex_stdio_keeps_one_tool_set_and_logs_per_call(project, monkeypatch):
    requests = [
        {"jsonrpc": "2.0", "id": n, "method": "tools/call",
         "params": {"name": "maintenance", "arguments": {"command": "read", "target": "data"}}}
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
    assert first["procedure"] == procedures.MAINTENANCE and "procedure" not in second
    runs = sorted((project_logs(project) / "doberman").glob("*-context-operation*"))
    sent = [
        e["procedure"]
        for run in runs
        for e in inspect_run(project, run).get("events", [])
        if e["event"] == "context_procedure_sent"
    ]
    assert len(runs) == 2 and sent == ["maintenance"]


def test_automatic_reflection_refuses_the_maintenance_tool(project):
    from doggies.commands.doberman import context_proposals
    from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR

    minutes = project / MINUTES_RELDIR
    minutes.mkdir(parents=True)
    (minutes / "20261202_new.md").write_text("new discussion\n")
    begun = context_proposals.begin(project, "run")
    assert isinstance(begun, tuple)
    key = begun[0]
    tools = DobermanTools(project, key)
    # 渡していない道具は、読むだけの命令でも通さない
    assert tools.call("maintenance", {"command": "read", "target": "data"})["reason"] == "proposal_read_only"
    denied = tools.call("maintenance", {"command": "save", "target": "data", "expected": "missing"})
    assert denied["reason"] == "proposal_read_only" and "procedure" not in denied
