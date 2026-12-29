"""自動反映の案（#3732、Issue #312）: 反映した後の字数を案の結果に載せ、``history.md`` への 1 件の追記を案に含める。"""

from __future__ import annotations

from pathlib import Path

import pytest

from doggies.services.runlog_paths import project_logs
from doggies.commands.doberman import context_files, context_proposals
from doggies.commands.doberman.context_mcp import DobermanTools
from doggies.commands.doberman.doctor import inspect_run
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR
from doggies.services.runlog import RunLog

_CHARTER = Path("0_KeyContext/charter.md")
_HISTORY = Path("0_KeyContext/history.md")
_OLD = "目的: A を目指す\n"
_NEW = "目的: B を目指す\n"
_ENTRY = "### 目的\n- A → B（20261202_new.md で変更）。元は charter.md の目的"
Reflect = tuple[Path, str, context_proposals.Selection, DobermanTools]


@pytest.fixture
def reflect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Reflect:
    """未確認の議事録が 1 件ある、自動反映を始めた状態。"""
    monkeypatch.setattr(context_files, "_today", lambda: "2026-12-04")
    (tmp_path / "0_KeyContext").mkdir()
    (tmp_path / _CHARTER).write_text(_OLD, encoding="utf-8")
    (tmp_path / "0_KeyContext/stakeholders.md").write_text("関係者\n", encoding="utf-8")
    (tmp_path / _HISTORY).write_text("## 2026-11-01\n\n既存の経緯\n\n", encoding="utf-8", newline="")
    assert context_proposals.plan(tmp_path)["status"] == "none"
    (tmp_path / MINUTES_RELDIR).mkdir(parents=True)
    (tmp_path / MINUTES_RELDIR / "20261202_new.md").write_text("目的を B に変える", encoding="utf-8")
    begun = context_proposals.begin(tmp_path, "run")
    assert isinstance(begun, tuple)
    key, selection = begun
    return tmp_path, key, selection, DobermanTools(tmp_path, key)


def _propose(tools: DobermanTools, text: str, path: str = "charter.md") -> dict:
    expected = tools.call("context_file", {"command": "read", "path": path})["version"]
    return tools.call("context_file", {"command": "propose", "path": path, "expected": expected, "text": text})


def _chars(n: int) -> str:
    return "あ" * n


def test_propose_result_carries_the_size_after_applying(reflect: Reflect) -> None:
    """文字数上限（5,000 字）を超えるかを、反映した後の合計で判定し、propose の結果に載せる。"""
    project, _, _, tools = reflect
    (project / "0_KeyContext/stakeholders.md").write_text(
        _chars(4800 - context_files.count_chars(_OLD)), encoding="utf-8"
    )
    assert context_files.key_context_size(project)["total"] == 4800

    over = _propose(tools, _chars(5001 - 4800 + context_files.count_chars(_OLD)))
    assert over["size_after"] == {"total": 5001, "limit": 5000, "over": True}
    within = _propose(tools, _chars(5000 - 4800 + context_files.count_chars(_OLD)))
    assert within["size_after"] == {"total": 5000, "limit": 5000, "over": False}


def test_history_is_appended_first_then_charter_is_rewritten(reflect: Reflect) -> None:
    """history の append は案に預かり、検査を通ってから history.md の先頭に足して charter.md を書き換える。"""
    project, key, selection, tools = reflect
    before = (project / _HISTORY).read_bytes()
    assert _propose(tools, _NEW)["ok"]
    staged = tools.call("history", {"command": "append", "text": _ENTRY})
    assert staged["ok"] and staged["staged"] and not staged["replaced"]
    assert (project / _HISTORY).read_bytes() == before  # 預かるだけで書かない
    assert (project / _CHARTER).read_text(encoding="utf-8") == _OLD

    assert context_proposals.settle(project, key, selection)["outcome"] == "reflected"
    assert (project / _HISTORY).read_bytes() == f"## 2026-12-04\n\n{_ENTRY}\n\n".encode() + before
    assert (project / _CHARTER).read_text(encoding="utf-8") == _NEW


def test_retry_after_both_files_written_skips_and_logs(reflect: Reflect, monkeypatch: pytest.MonkeyPatch) -> None:
    """2 つのファイルが書けた後、台帳を保存する前に止まっても、次の実行は書かずに飛ばして RunLog に残す。"""
    project, key, selection, tools = reflect
    _propose(tools, _NEW)
    tools.call("history", {"command": "append", "text": _ENTRY})
    real_save, saves = context_proposals._save, []

    def save(*args):
        saves.append(1)
        if len(saves) == 2:  # 1 回目は確かめた案の保存、2 回目は書いた後の記録
            raise OSError("stopped")
        real_save(*args)

    monkeypatch.setattr(context_proposals, "_save", save)
    with pytest.raises(OSError):
        context_proposals.settle(project, key, selection)
    monkeypatch.setattr(context_proposals, "_save", real_save)

    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all"):
        resumed = context_proposals.begin(project, "run-2")
        assert isinstance(resumed, dict) and resumed["outcome"] == "reflected"
    assert (project / _HISTORY).read_text(encoding="utf-8").count(_ENTRY) == 1
    report = inspect_run(project, next((project_logs(project) / "doberman").glob("*-patrol-all")))
    skipped = [e for e in report["events"] if e["event"] == "context_proposal_write_skipped"]
    assert skipped == [{"event": "context_proposal_write_skipped", "reason": "already_applied", "path": "charter.md"}]
    history = [e for e in report["events"] if e["event"] == "history_operation"]
    assert history == [{"event": "history_operation", "command": "append", "ok": True, "changed": False}]


def test_failed_history_append_leaves_charter_untouched(reflect: Reflect, monkeypatch: pytest.MonkeyPatch) -> None:
    """history.md への追記が失敗したら、charter.md は変わらず、議事録は判断済みにならない。"""
    project, key, selection, tools = reflect
    _propose(tools, _NEW)
    tools.call("history", {"command": "append", "text": _ENTRY})

    def fail(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(context_files, "_append", fail)
    result = context_proposals.settle(project, key, selection)
    assert (result["outcome"], result["reason"]) == ("failed", "history_failed")
    assert (project / _CHARTER).read_text(encoding="utf-8") == _OLD
    assert context_proposals.unconsidered(project) == selection.minutes


def test_second_append_replaces_the_first_and_says_so(reflect: Reflect) -> None:
    """1 つの案の中で append を 2 回 → 後の 1 件だけが案に残り、置き換えたことが結果に書かれる。"""
    project, key, selection, tools = reflect
    _propose(tools, _NEW)
    assert not tools.call("history", {"command": "append", "text": "前の 1 件"})["replaced"]
    second = tools.call("history", {"command": "append", "text": _ENTRY})
    assert second["replaced"] and "置き換えました" in second["note"]
    context_proposals.settle(project, key, selection)
    history = (project / _HISTORY).read_text(encoding="utf-8")
    assert _ENTRY in history and "前の 1 件" not in history


def test_invalid_entry_is_rejected_without_failing_the_run(reflect: Reflect) -> None:
    """預かる時点で append と同じ検証をし、拒否しても案全体は失敗にしない（送り直せる）。"""
    project, key, selection, tools = reflect
    _propose(tools, _NEW)
    assert tools.call("history", {"command": "append", "text": "x" * 8001})["reason"] == "entry_too_long"
    assert tools.call("history", {"command": "append", "text": " "})["reason"] == "empty_entry"
    assert tools.call("history", {"command": "append", "text": _ENTRY})["ok"]
    assert context_proposals.settle(project, key, selection)["outcome"] == "reflected"
    assert _ENTRY in (project / _HISTORY).read_text(encoding="utf-8")


def test_memory_writes_are_refused_during_the_reflection(reflect: Reflect) -> None:
    _, _, _, tools = reflect
    result = tools.call("memory", {"command": "create", "path": "x.md", "file_text": "x"})
    assert result["reason"] == "proposal_read_only"


def test_doctor_reads_staging_from_the_runlog(reflect: Reflect) -> None:
    """追記を預かったこと・断ったことを RunLog に残し、doctor が名前と数で写す（本文は残さない）。"""
    project, _, _, tools = reflect
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all"):
        tools.call("history", {"command": "append", "text": "x" * 8001})
        _propose(tools, _NEW)
        tools.call("history", {"command": "append", "text": _ENTRY})
    run = next((project_logs(project) / "doberman").glob("*-patrol-all"))
    report = inspect_run(project, run)
    staged = [e for e in report["events"] if e["event"] == "context_proposal_history_staged"]
    assert [e["outcome"] for e in staged] == ["rejected", "staged"]
    assert staged[0]["reason"] == "entry_too_long"
    assert "A → B" not in (run / "events.jsonl").read_text(encoding="utf-8")


def test_legacy_draft_is_discarded_by_name_and_can_be_staged_again(reflect: Reflect) -> None:
    """以前の形（直下にファイル名と印）の作業中の案は捨て、RunLog に名前で残す。同じ実行で案を預け直せる。"""
    project, key, selection, tools = reflect
    state = context_proposals._load(project)
    assert state is not None
    state["chats"][key] = {"charter.md": {"expected": "x", "text": "secret body"}, "no_change": True}
    context_proposals._save(project, state)

    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all"):
        assert _propose(tools, _NEW)["ok"]
        assert context_proposals.settle(project, key, selection)["outcome"] == "reflected"
    run = next((project_logs(project) / "doberman").glob("*-patrol-all"))
    discarded = [e for e in inspect_run(project, run)["events"] if e["event"] == "context_proposal_draft_discarded"]
    assert discarded[0] | {"chat_key": key} == {
        "event": "context_proposal_draft_discarded",
        "reason": "legacy_shape",
        "chat_key": key,
        "fields": ["charter.md", "no_change"],
    }
    assert "secret body" not in (run / "events.jsonl").read_text(encoding="utf-8")
    assert (project / _CHARTER).read_text(encoding="utf-8") == _NEW
