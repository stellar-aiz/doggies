"""自動の更新案（#3732）: 反映した後の字数を案に載せ、``history.md`` への 1 件の追記を案に含める。"""

from __future__ import annotations

from pathlib import Path

import pytest

from doggies.commands.doberman import context_files, context_proposals
from doggies.commands.doberman.context_mcp import DobermanTools
from doggies.commands.doberman.doctor import inspect_run
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR
from doggies.services.runlog import RunLog
from tests.commands.doberman_helpers import waiting_key

_CHARTER = Path("0_KeyContext/charter.md")
_HISTORY = Path("0_KeyContext/history.md")
_OLD = "目的: A を目指す\n"
_NEW = "目的: B を目指す\n"
_ENTRY = "### 目的\n- A → B（20261202_new.md で変更）。元は charter.md の目的"


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str, list, DobermanTools]:
    """未確認の議事録が 1 件ある、更新案の会話を始めた状態。"""
    monkeypatch.setattr(context_files, "_today", lambda: "2026-12-04")
    (tmp_path / "0_KeyContext").mkdir()
    (tmp_path / _CHARTER).write_text(_OLD, encoding="utf-8")
    (tmp_path / _HISTORY).write_text("## 2026-11-01\n\n既存の経緯\n\n", encoding="utf-8")
    assert context_proposals.start(tmp_path)["status"] == "baseline"
    (tmp_path / MINUTES_RELDIR).mkdir(parents=True)
    (tmp_path / MINUTES_RELDIR / "20261202_new.md").write_text("目的を B に変える", encoding="utf-8")
    key = context_proposals.start(tmp_path)["chat_key"]
    targets, _ = context_proposals.begin_generation(tmp_path, key)
    return tmp_path, key, targets, DobermanTools(tmp_path, key)


def _propose(tools: DobermanTools, text: str, path: str = "charter.md") -> dict:
    expected = tools.call("context_file", {"command": "read", "path": path})["version"]
    return tools.call("context_file", {"command": "propose", "path": path, "expected": expected, "text": text})


def _publish(project: Path, key: str, targets: list) -> context_proposals.ProposalRevision:
    revision = context_proposals.revision(project, key, "turn-1")
    assert context_proposals.publish(project, key, targets, revision) == "published"
    return revision


def _chars(n: int) -> str:
    return "あ" * n


def test_preview_and_propose_result_carry_the_size_after_applying(chat) -> None:
    """AC-1: 文字数上限（5,000 字）を超えるかを、反映した後の合計で判定し、案の表示と propose の結果に載せる。"""
    project, key, _, tools = chat
    (project / "0_KeyContext/stakeholders.md").write_text(_chars(4800 - context_files.count_chars(_OLD)))
    assert context_files.key_context_size(project)["total"] == 4800

    over = _propose(tools, _chars(5001 - 4800 + context_files.count_chars(_OLD)))
    assert over["size_after"] == {"total": 5001, "limit": 5000, "over": True}
    preview = context_proposals.revision(project, key, "over").preview
    assert "合計 5,001 字" in preview
    assert "文字数上限を超えます" in preview

    within = _propose(tools, _chars(5000 - 4800 + context_files.count_chars(_OLD)))
    assert within["size_after"] == {"total": 5000, "limit": 5000, "over": False}
    preview = context_proposals.revision(project, key, "within").preview
    assert "合計 5,000 字" in preview
    assert "文字数上限を超え" not in preview


def test_approval_appends_history_first_then_rewrites_charter(chat) -> None:
    """AC-2: history の append は案に預かり、承認で history.md の先頭に足してから charter.md を書き換える。"""
    project, key, targets, tools = chat
    before = (project / _HISTORY).read_bytes()
    assert _propose(tools, _NEW)["ok"]
    staged = tools.call("history", {"command": "append", "text": _ENTRY})
    assert staged["ok"] and staged["staged"] and not staged["replaced"]
    assert (project / _HISTORY).read_bytes() == before  # 預かるだけで書かない

    revision = _publish(project, key, targets)
    assert _ENTRY in revision.preview  # AC-11: 承認するのは表示した本文
    assert context_proposals.answer(project, key, "反映して") == "合意した変更を反映しました。"
    assert (project / _HISTORY).read_bytes() == f"## 2026-12-04\n\n{_ENTRY}\n\n".encode() + before
    assert (project / _CHARTER).read_text() == _NEW


def test_retry_after_charter_write_failure_appends_history_once(chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-3: 追記の後に charter.md の保存が失敗しても、やり直すと追記は 1 つで charter.md は案の全文になる。"""
    project, key, targets, tools = chat
    _propose(tools, _NEW)
    tools.call("history", {"command": "append", "text": _ENTRY})
    _publish(project, key, targets)

    real = context_files.write_with_lock_held

    def fail(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(context_files, "write_with_lock_held", fail)
    assert context_proposals.answer(project, key, "反映して") == "ファイルへの反映に失敗しました。提案は回答待ちです。"
    assert (project / _HISTORY).read_text().count(_ENTRY) == 1
    assert (project / _CHARTER).read_text() == _OLD

    monkeypatch.setattr(context_files, "write_with_lock_held", real)
    with RunLog(cwd=project, dog="doberman", run_kind="chat"):
        assert context_proposals.answer(project, key, "反映して") == "合意した変更を反映しました。"
    assert (project / _HISTORY).read_text().count(_ENTRY) == 1
    assert (project / _CHARTER).read_text() == _NEW

    report = inspect_run(project, next((project / ".doggies/logs/doberman").glob("*-chat")))
    history = [e for e in report["events"] if e["event"] == "history_operation"]
    assert history == [{"event": "history_operation", "command": "append", "ok": True, "changed": False}]


def test_retry_after_both_files_written_skips_and_logs(chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-8: 中断後のやり直しで、書かずに飛ばしたファイルを RunLog に残す。"""
    project, key, targets, tools = chat
    _propose(tools, _NEW)
    tools.call("history", {"command": "append", "text": _ENTRY})
    _publish(project, key, targets)
    # 2 つのファイルが書けた後、状態を保存する前に止まった
    real_save = context_proposals._save
    monkeypatch.setattr(context_proposals, "_save", lambda *_: (_ for _ in ()).throw(OSError("stopped")))
    with pytest.raises(OSError):
        context_proposals.answer(project, key, "反映して")
    monkeypatch.setattr(context_proposals, "_save", real_save)

    with RunLog(cwd=project, dog="doberman", run_kind="chat"):
        assert context_proposals.answer(project, key, "反映して") == "合意した変更を反映しました。"
    assert (project / _HISTORY).read_text().count(_ENTRY) == 1
    report = inspect_run(project, next((project / ".doggies/logs/doberman").glob("*-chat")))
    skipped = [e for e in report["events"] if e["event"] == "context_proposal_write_skipped"]
    assert skipped == [{"event": "context_proposal_write_skipped", "reason": "already_applied", "path": "charter.md"}]


def test_failed_history_append_leaves_charter_untouched(chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-4: history.md への追記が失敗したら、charter.md は変わらず案は回答待ちのまま。"""
    project, key, targets, tools = chat
    _propose(tools, _NEW)
    tools.call("history", {"command": "append", "text": _ENTRY})
    _publish(project, key, targets)

    def fail(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(context_files, "_append", fail)
    assert (
        context_proposals.answer(project, key, "反映して")
        == "経緯（history.md）への追記に失敗しました。提案は回答待ちです。"
    )
    assert (project / _CHARTER).read_text() == _OLD
    assert waiting_key(context_proposals.sniff_status(project), "proposal") == key


def test_second_append_replaces_the_first_and_says_so(chat) -> None:
    """AC-5: 1 つの案の中で append を 2 回 → 後の 1 件だけが案に残り、置き換えたことが結果に書かれる。"""
    project, key, targets, tools = chat
    _propose(tools, _NEW)
    assert not tools.call("history", {"command": "append", "text": "前の 1 件"})["replaced"]
    second = tools.call("history", {"command": "append", "text": _ENTRY})
    assert second["replaced"] and "置き換えました" in second["note"]
    revision = _publish(project, key, targets)
    assert revision.history == _ENTRY
    assert "前の 1 件" not in revision.preview
    context_proposals.answer(project, key, "反映して")
    assert "前の 1 件" not in (project / _HISTORY).read_text()


def test_invalid_entry_is_rejected_without_failing_the_proposal(chat) -> None:
    """預かる時点で append と同じ検証をし、拒否しても案全体は失敗にしない（送り直せる）。"""
    project, key, targets, tools = chat
    _propose(tools, _NEW)
    assert tools.call("history", {"command": "append", "text": "x" * 8001})["reason"] == "entry_too_long"
    assert tools.call("history", {"command": "append", "text": " "})["reason"] == "empty_entry"
    assert tools.call("history", {"command": "append", "text": _ENTRY})["ok"]
    assert _publish(project, key, targets).history == _ENTRY


@pytest.mark.parametrize("no_change", [False, True])
def test_history_without_a_file_change_is_not_a_proposal(chat, no_change: bool) -> None:
    """AC-11: 追記だけ・no_change と追記の併存は案にしない（追記を捨てて議事録を確認済みにしない）。"""
    project, key, targets, tools = chat
    tools.call("history", {"command": "append", "text": _ENTRY})
    if no_change:
        assert tools.call("context_file", {"command": "no_change"})["ok"]
    with pytest.raises(ValueError, match="context_proposal_history_without_change"):
        context_proposals.revision(project, key, "turn-1")
    assert context_proposals.unconsidered(project) == targets


def test_memory_writes_are_still_refused_in_the_proposal_chat(chat) -> None:
    """AC-6: この経路の memory の変更は従来どおり拒否する。"""
    _, _, _, tools = chat
    result = tools.call("memory", {"command": "create", "path": "x.md", "file_text": "x"})
    assert result["reason"] == "proposal_read_only"


def test_no_proposal_without_new_minutes_even_when_over_the_line(tmp_path: Path) -> None:
    """AC-7: 未確認の議事録がなければ、合計が文字数上限を超えていても更新案は起動しない。"""
    (tmp_path / "0_KeyContext").mkdir()
    (tmp_path / _CHARTER).write_text(_chars(6000), encoding="utf-8")
    assert context_files.key_context_size(tmp_path)["over"]
    assert context_proposals.start(tmp_path)["status"] == "baseline"
    assert context_proposals.start(tmp_path)["status"] == "no_proposal"


def test_doctor_reads_size_and_staging_from_the_runlog(chat) -> None:
    """AC-8: 反映後の字数・超過の判定・追記を預かったことを RunLog に残し、doctor が名前と数で写す。"""
    project, key, targets, tools = chat
    with RunLog(cwd=project, dog="doberman", run_kind="chat"):
        tools.call("history", {"command": "append", "text": "x" * 8001})
        _propose(tools, _chars(6000))
        tools.call("history", {"command": "append", "text": _ENTRY})
        _publish(project, key, targets)
    report = inspect_run(project, next((project / ".doggies/logs/doberman").glob("*-chat")))
    events = [e for e in report["events"] if e["event"].startswith("context_proposal_")]
    size = next(e for e in events if e["event"] == "context_proposal_size")
    assert size["state"] == "over" and size["total"] == 6000 and size["limit"] == 5000
    assert size["files"] == ["charter.md"]
    staged = [e for e in events if e["event"] == "context_proposal_history_staged"]
    assert [e["outcome"] for e in staged] == ["rejected", "staged"]
    assert staged[0]["reason"] == "entry_too_long"
    assert "context_proposal_size" not in report.get("failures", [])


def test_legacy_draft_is_discarded_by_name_and_the_chat_can_propose_again(chat) -> None:
    """以前の形（直下にファイル名と印）の作業中の案は捨て、RunLog に名前で残す。同じ会話で案を作り直せる。"""
    project, key, targets, tools = chat
    state = context_proposals._load(project)
    assert state is not None
    state["chats"][key] = {"charter.md": {"expected": "x", "text": "secret body"}, "no_change": True}
    context_proposals._save(project, state)

    with RunLog(cwd=project, dog="doberman", run_kind="chat"):
        assert context_proposals.revision(project, key, "legacy").changes == {}
        assert _propose(tools, _NEW)["ok"]
        assert context_proposals.revision(project, key, "fresh").changes["charter.md"]["text"] == _NEW
    run = next((project / ".doggies/logs/doberman").glob("*-chat"))
    report = inspect_run(project, run)
    discarded = [e for e in report["events"] if e["event"] == "context_proposal_draft_discarded"]
    assert discarded[0] | {"chat_key": key} == {
        "event": "context_proposal_draft_discarded",
        "reason": "legacy_shape",
        "chat_key": key,
        "fields": ["charter.md", "no_change"],
    }
    assert "secret body" not in (run / "events.jsonl").read_text(encoding="utf-8")
    saved = context_proposals._load(project)
    assert saved is not None
    assert set(saved["chats"][key]) == {"changes", "history", "no_change", "stage_failed"}
