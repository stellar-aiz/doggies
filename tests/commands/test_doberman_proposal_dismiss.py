"""整備カードの「提案を見送る」（Issue #120）: 会話の再開も LLM も使わず、台帳の見送りだけを行う。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import context_files, context_proposals
from doggies.commands.doberman.chat_lock import acquire_chat_lock
from doggies.commands.doberman.context_mcp import DobermanTools
from doggies.commands.doberman.doctor import inspect_run
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR

_CHARTER = Path("0_KeyContext/charter.md")
_HISTORY = Path("0_KeyContext/history.md")
_MEMORY = Path(".doggies/memory/doberman/notes.md")
_OLD = "目的: A を目指す\n"
_ENTRY = "### 目的\n- A → B（20261202_new.md で変更）"


@pytest.fixture
def pending(tmp_path: Path) -> tuple[Path, str, list, DobermanTools]:
    """返事待ちの更新案が 1 件ある状態（案の版は ``turn-1``）。"""
    (tmp_path / "0_KeyContext").mkdir()
    (tmp_path / _CHARTER).write_text(_OLD, encoding="utf-8")
    (tmp_path / _HISTORY).write_text("## 2026-11-01\n\n既存の経緯\n\n", encoding="utf-8")
    (tmp_path / _MEMORY).parent.mkdir(parents=True)
    (tmp_path / _MEMORY).write_text("覚えていること\n", encoding="utf-8")
    assert context_proposals.start(tmp_path)["status"] == "baseline"
    (tmp_path / MINUTES_RELDIR).mkdir(parents=True)
    (tmp_path / MINUTES_RELDIR / "20261202_new.md").write_text("目的を B に変える", encoding="utf-8")
    key = context_proposals.start(tmp_path)["chat_key"]
    targets, _ = context_proposals.begin_generation(tmp_path, key)
    tools = DobermanTools(tmp_path, key)
    _propose(tools, "目的: B を目指す\n")
    assert tools.call("history", {"command": "append", "text": _ENTRY})["ok"]
    _publish(tmp_path, key, targets, "turn-1")
    return tmp_path, key, targets, tools


def _propose(tools: DobermanTools, text: str) -> None:
    expected = tools.call("context_file", {"command": "read", "path": "charter.md"})["version"]
    assert tools.call("context_file", {"command": "propose", "path": "charter.md", "expected": expected, "text": text})[
        "ok"
    ]


def _publish(project: Path, key: str, targets: list, turn_key: str) -> None:
    revision = context_proposals.revision(project, key, turn_key)
    assert context_proposals.publish(project, key, targets, revision) == "published"


def _ledger(project: Path) -> dict:
    return json.loads((project / ".doggies/doberman/context-proposals.json").read_text(encoding="utf-8"))


def _snapshot(project: Path) -> dict[Path, bytes]:
    return {rel: (project / rel).read_bytes() for rel in (_CHARTER, _HISTORY, _MEMORY)}


def _dismiss_cli(project: Path, key: str, revision: str) -> dict:
    args = [
        "doberman",
        "context-proposal",
        "--dismiss",
        key,
        "--revision",
        revision,
        str(project),
    ]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
    envelope = json.loads(result.output.strip().splitlines()[-1])
    assert envelope["event"] == "context_proposal_dismissed"
    return envelope["payload"]


def _runs(project: Path) -> list[dict]:
    return [
        inspect_run(project, run)
        for run in sorted((project / ".doggies/logs/doberman").glob("*-context-proposal-dismiss*"))
    ]


def test_waiting_row_carries_the_proposal_revision(pending) -> None:
    """カードは表示した案の版を持つ。sniff の返事待ちの行に、案を出したターンの鍵が載る。"""
    project, key, _, _ = pending
    assert context_proposals.sniff_status(project)["waiting"] == [
        {"kind": "proposal", "chat_key": key, "consent": "apply", "revision": "turn-1"}
    ]


def test_dismiss_from_card_records_the_minutes_without_touching_files(pending, monkeypatch) -> None:
    """AC-1・AC-2: 会話記録も LLM 認証も無くても見送れる。議事録の版は dismissed になり、同じ版では出し直さない。"""
    project, key, _, _ = pending
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    before = _snapshot(project)

    payload = _dismiss_cli(project, key, "turn-1")

    assert payload == {"outcome": "dismissed", "chat_key": key, "message": context_proposals.DISMISSED}
    state = _ledger(project)
    assert state["pending"] is None
    assert [record["outcome"] for record in state["considered"].values()].count("dismissed") == 1
    assert _snapshot(project) == before
    assert context_proposals.sniff_status(project)["waiting"] == []
    assert context_proposals.start(project)["status"] == "no_proposal"


def test_dismiss_after_minutes_edit_keeps_the_new_version_eligible(pending) -> None:
    """提案の後に議事録が更新されていれば、新しい版は以後の判定の対象になる。"""
    project, key, _, _ = pending
    (project / MINUTES_RELDIR / "20261202_new.md").write_text("目的を C に変える", encoding="utf-8")
    assert _dismiss_cli(project, key, "turn-1")["outcome"] == "dismissed"
    assert context_proposals.start(project)["status"] == "checking"


def test_stale_revision_is_refused_and_keeps_the_newer_proposal(pending) -> None:
    """AC-3: 同じ会話で案が修正された後に旧版の見送りを送ると、新しい案は返事待ちのまま版の不一致を返す。"""
    project, key, _, tools = pending
    context_proposals.begin_revision(project, key)
    _propose(tools, "目的: C を目指す\n")
    _publish(project, key, [], "turn-2")

    payload = _dismiss_cli(project, key, "turn-1")

    assert payload["outcome"] == "revision_mismatch"
    assert _ledger(project)["pending"]["turn_key"] == "turn-2"
    assert context_proposals.sniff_status(project)["waiting"][0]["revision"] == "turn-2"


def test_dismiss_while_generating_is_busy(pending) -> None:
    """AC-3: 生成・修正中（提案のロックを持つ）には見送らず、台帳に触らない。"""
    project, key, _, _ = pending
    with acquire_chat_lock(project, context_proposals.PROPOSAL_LOCK_KEY):
        result = context_proposals.dismiss(project, key, "turn-1")
    assert result["outcome"] == "busy"
    assert _ledger(project)["pending"]["chat_key"] == key


def test_resent_or_foreign_dismissal_leaves_other_pending_alone(pending) -> None:
    """AC-3: 見送り済みの要求の再送や別の会話の鍵では、ほかの保留案を解除しない。"""
    project, key, _, _ = pending
    other = "sk1-" + "f" * 32
    assert context_proposals.dismiss(project, other, "turn-1")["outcome"] == "not_pending"
    assert _ledger(project)["pending"]["chat_key"] == key

    assert context_proposals.dismiss(project, key, "turn-1")["outcome"] == "dismissed"
    assert context_proposals.dismiss(project, key, "turn-1")["outcome"] == "not_pending"


def test_legacy_proposal_without_revision_can_be_dismissed(pending) -> None:
    """旧形式（版の無い）案は、空文字の版で見送れる（会話の返事と同じ取り決め）。"""
    project, key, _, _ = pending
    state = _ledger(project)
    del state["pending"]["turn_key"]
    context_proposals._save(project, state)
    assert context_proposals.sniff_status(project)["waiting"][0]["revision"] is None

    assert _dismiss_cli(project, key, "")["outcome"] == "dismissed"


def test_empty_revision_is_refused_when_the_proposal_has_one(pending) -> None:
    """版の無い案を表示していたカードは、版の付いた案を見送れない。"""
    project, key, _, _ = pending
    assert context_proposals.dismiss(project, key, "")["outcome"] == "revision_mismatch"
    assert context_proposals.sniff_status(project)["waiting"][0]["revision"] == "turn-1"


def test_doctor_reads_dismiss_outcomes(pending) -> None:
    """AC-4: 見送り成功と版不一致の RunLog を doctor で読み、結果と理由を判別できる。"""
    project, key, _, _ = pending
    assert _dismiss_cli(project, key, "older")["outcome"] == "revision_mismatch"
    assert _dismiss_cli(project, key, "turn-1")["outcome"] == "dismissed"

    reports = _runs(project)
    assert [report["run_kind"] for report in reports] == ["context-proposal-dismiss"] * 2
    results = [[e for e in report["events"] if e["event"] == "context_proposal_dismiss"] for report in reports]
    assert results[0] == [
        {
            "event": "context_proposal_dismiss",
            "outcome": "revision_mismatch",
            "chat_key": key,
            "revision": "older",
            "current_revision": "turn-1",
        }
    ]
    assert results[1][0]["outcome"] == "dismissed"
    finished = [e for e in reports[1]["events"] if e["event"] == "context_proposal_finished"]
    assert [(e["outcome"], e["chat_key"]) for e in finished] == [("dismissed", key)]
    assert not any(report["failures"] for report in reports)


def test_dismiss_requires_revision() -> None:
    result = CliRunner().invoke(cli, ["doberman", "context-proposal", "--dismiss", "sk1-" + "0" * 32, "."])
    assert result.exit_code != 0
    assert "--revision" in result.output


def test_revision_requires_dismiss() -> None:
    result = CliRunner().invoke(cli, ["doberman", "context-proposal", "--revision", "turn-1", "."])
    assert result.exit_code != 0
    assert "--dismiss" in result.output


def test_key_context_untouched_by_dismiss_even_when_over_limit(pending) -> None:
    """見送りは基本文脈を読み書きしない（字数の判定もしない）。"""
    project, key, _, _ = pending
    assert context_files.key_context_size(project)["over"] is False
    assert context_proposals.dismiss(project, key, "turn-1")["outcome"] == "dismissed"
