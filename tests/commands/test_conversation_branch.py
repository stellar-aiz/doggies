"""元の会話から分岐した新しい会話（Issue #371 段階 1）。

両犬で ``--branch-from`` を付けた新しい会話の最初の依頼にだけ、元の会話の確定した発言を話者・順序つきで前置し、
保存する依頼は入力本文だけにする。元の会話の記録・履歴は変えない。読めない履歴や長すぎる履歴では送らない。
実 LLM は fake backend に置き換える。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path

import click
import pytest

from doggies.commands import conversation_branch
from doggies.commands.doberman import chat as doberman_chat
from doggies.commands.doberman import doctor as doberman_doctor
from doggies.commands.doberman import journal as doberman_journal
from doggies.commands.doberman import records
from doggies.commands.husky import chat as husky_chat
from doggies.commands.husky import doctor as husky_doctor
from doggies.commands.husky import journal as husky_journal
from tests.commands.doberman_helpers import _install_fakes
from tests.commands.test_doberman_chat import Backend, commands, prompt, sk
from tests.commands.test_husky_chat import _commands, harness, title_model  # noqa: F401 — pytest fixtures


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


# --- 共通の組み立て ---------------------------------------------------------------------------------


def test_history_keeps_speakers_order_and_marks_stopped_replies():
    source = conversation_branch.branch(
        "sk1-a",
        "sk1-b",
        [
            conversation_branch.SourceTurn("tk1-1", "売上は？", "120 億円です"),
            conversation_branch.SourceTurn("tk1-2", "内訳を", "途中まで", stopped=True),
        ],
    )
    text = conversation_branch.prepend(source, "# 依頼\n続けて")
    first, second, request = text.index("120 億円"), text.index("途中まで"), text.index("# 依頼\n続けて")
    assert first < second < request
    assert "## 1. 利用者\n売上は？" in text and "## 2. アシスタント\n途中まで" in text
    assert "途中で停止した" in text and "繰り返さない" in text
    assert source.marker == {"chat_key": "sk1-a", "last_turn_key": "tk1-2"}


@pytest.mark.parametrize(
    ("source_key", "turns", "reason"),
    [
        ("sk1-b", [conversation_branch.SourceTurn("tk1-1", "q", "a")], conversation_branch.SOURCE_IS_TARGET),
        ("sk1-a", [], conversation_branch.SOURCE_EMPTY),
    ],
)
def test_branch_refuses_itself_and_an_empty_source(source_key, turns, reason):
    with pytest.raises(conversation_branch.BranchError) as caught:
        conversation_branch.branch(source_key, "sk1-b", turns)
    assert caught.value.reason == reason


def test_prepend_refuses_over_the_limit(monkeypatch):
    monkeypatch.setattr(conversation_branch, "LIMIT_BYTES", 50)
    source = conversation_branch.branch("sk1-a", "sk1-b", [conversation_branch.SourceTurn("tk1-1", "q", "a" * 60)])
    with pytest.raises(conversation_branch.BranchError) as caught:
        conversation_branch.prepend(source, "依頼")
    assert caught.value.reason == conversation_branch.HISTORY_TOO_LONG


# --- Husky ------------------------------------------------------------------------------------------


def _husky_source(project: Path) -> tuple[str, list[str]]:
    """完了・失敗（応答が空）・停止の 3 ターンを持つ元の会話。"""
    key = husky_journal.new_chat_key()
    husky_journal.write_chat_record(project, chat_key=key, session_id="sess-src", title="元", backend="claude")
    turns = []
    for minute, (text, reply, stopped) in enumerate(
        [("売上は？", "120 億円です", False), ("失敗した依頼", "", False), ("内訳を", "途中まで", True)]
    ):
        turn = husky_journal.new_turn_key()
        husky_journal.write_turn(
            project,
            run_id=turn,
            prompt=text,
            reply=reply,
            session_id="sess-src",
            resume_session_id="sess-src",
            chat_key=key,
            stopped=stopped,
            now=datetime(2026, 12, 1, 10, minute),
        )
        turns.append(turn)
    return key, turns


def _husky_run(project: Path, key: str, commands, *, branch_from: str | None) -> None:
    asyncio.run(
        husky_chat._chat(
            project,
            key,
            backend_name="claude",
            json_output=True,
            plugin_report=None,
            binds=None,
            commands=commands,
            branch_from=branch_from,
        )
    )


def test_husky_branch_sends_the_history_once_and_keeps_the_source(harness):  # noqa: F811
    project, script, wire = harness
    source, source_turns = _husky_source(project)
    before = _snapshot(project / ".doggies/chat/husky/sessions") | _snapshot(project / husky_journal.TURNS_RELDIR)
    key = husky_journal.new_chat_key()
    _husky_run(
        project,
        key,
        _commands(
            wire.seen("ready"),
            {"type": "prompt", "text": "続きを"},
            wire.seen("turn_completed", 1),
            {"type": "prompt", "text": "もう一つ"},
            wire.seen("turn_completed", 2),
            {"type": "close"},
        ),
        branch_from=source,
    )

    first, second = script.turns
    assert "# 元の会話の履歴" in first and "120 億円です" in first and "途中で停止した" in first
    assert "失敗した依頼" not in first
    assert first.index("途中まで") < first.index("# 依頼\n続きを")
    assert "# 元の会話の履歴" not in second and "120 億円です" not in second
    saved = {
        turn["prompt"]: turn
        for p in (project / husky_journal.TURNS_RELDIR).glob("*.json")
        if (turn := json.loads(p.read_text(encoding="utf-8")))["session_key"] == key
    }
    assert set(saved) == {"続きを", "もう一つ"}
    assert saved["続きを"]["branched_from"] == {"chat_key": source, "last_turn_key": source_turns[-1]}
    assert "branched_from" not in saved["もう一つ"]
    after = _snapshot(project / ".doggies/chat/husky/sessions") | _snapshot(project / husky_journal.TURNS_RELDIR)
    assert {k: v for k, v in after.items() if k in before} == before
    run = next((project / ".doggies/logs/husky").glob("*-chat"))
    report = husky_doctor.inspect_run(project, run)
    opened = next(step for step in report["chat"] if step["event"] == "chat_branch_opened")
    assert opened["source_chat_key"] == source and opened["source_last_turn_key"] == source_turns[-1]
    assert [step["event"] for step in report["chat"]].count("branch_history_prepared") == 1
    assert "120 億円" not in json.dumps(report, ensure_ascii=False)


@pytest.mark.parametrize("problem", ["missing", "unreadable", "not_new"])
def test_husky_branch_refuses_before_opening_the_backend(harness, problem):  # noqa: F811
    project, script, wire = harness
    source, _ = _husky_source(project)
    key = husky_journal.new_chat_key()
    if problem == "missing":
        source = husky_journal.new_chat_key()
    elif problem == "unreadable":
        (project / husky_journal.TURNS_RELDIR / f"{husky_journal.new_turn_key()}.json").write_text("{", "utf-8")
    else:
        husky_journal.write_chat_record(project, chat_key=key, session_id="sess-new", title=None, backend="claude")
    with pytest.raises(click.ClickException):
        _husky_run(project, key, _commands({"type": "close"}), branch_from=source)
    assert script.opened == 0 and script.turns == []


def test_husky_branch_over_the_limit_is_not_sent(harness, monkeypatch):  # noqa: F811
    project, script, wire = harness
    monkeypatch.setattr(conversation_branch, "LIMIT_BYTES", 100)
    source, _ = _husky_source(project)
    key = husky_journal.new_chat_key()
    with pytest.raises(SystemExit):
        _husky_run(
            project,
            key,
            _commands(wire.seen("ready"), {"type": "prompt", "text": "続きを"}, wire.seen("turn_stopped")),
            branch_from=source,
        )
    assert script.turns == []
    stopped = wire.events("turn_stopped")[0]
    assert stopped["outcome"] == "not_sent" and stopped["reason"] == conversation_branch.HISTORY_TOO_LONG
    record = husky_journal.read_chat_record(project, key)
    assert record is not None and record["session_id"] is None


def _last_run(project: Path) -> Path:
    """同じ秒に開いた会話の RunLog は ``-chat-2`` のように番号が付く。最後に開いた会話のものを返す。"""
    return max((project / ".doggies/logs/doberman").glob("*-chat*"), key=lambda p: (p.stat().st_mtime_ns, p.name))


# --- Doberman ---------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_doberman_branch_sends_the_history_once_and_keeps_the_source(tmp_path, monkeypatch, capsys):
    be = Backend()
    _install_fakes(monkeypatch, backend=be)
    source = sk()
    await doberman_chat.run(tmp_path, source, backend_name="claude", commands=commands(prompt("売上は？")))
    before = _snapshot(tmp_path / ".doggies/chat/doberman")
    source_turn = doberman_journal.turns_of(tmp_path, source)[-1]["run_id"]

    _install_fakes(monkeypatch, backend=be)
    key = sk()
    await doberman_chat.run(
        tmp_path,
        key,
        backend_name="codex",
        commands=commands(prompt("続きを"), prompt("もう一つ")),
        branch_from=source,
    )

    _, first, second = be.prompts
    assert "# 元の会話の履歴" in first and "## 1. 利用者\n売上は？" in first
    assert "# 元の会話の履歴" not in second
    raw = {
        t["prompt"]: (tmp_path / doberman_journal.TURNS_RELDIR / f"{t['run_id']}.md").read_text("utf-8")
        for t in doberman_journal.turns_of(tmp_path, key)
    }
    assert set(raw) == {"続きを", "もう一つ"}
    marker = json.dumps({"chat_key": source, "last_turn_key": source_turn}, ensure_ascii=False)
    assert f"branched_from: {marker}" in raw["続きを"] and "branched_from" not in raw["もう一つ"]
    after = _snapshot(tmp_path / ".doggies/chat/doberman")
    assert {k: v for k, v in after.items() if k in before and "index" not in k} == {
        k: v for k, v in before.items() if "index" not in k
    }
    source_record = records.read(tmp_path, source)
    assert source_record is not None and source_record["backend"] == "claude"
    run = _last_run(tmp_path)
    events = {e["event"]: e for e in doberman_doctor.inspect_run(tmp_path, run)["events"]}
    assert events["chat_branch_opened"]["source_chat_key"] == source
    assert events["chat_branch_opened"]["source_turn_count"] == 1
    assert "branch_history_prepared" in events


@pytest.mark.asyncio
async def test_doberman_branch_refuses_an_unreadable_history(tmp_path, monkeypatch):
    be = Backend()
    _install_fakes(monkeypatch, backend=be)
    source = sk()
    await doberman_chat.run(tmp_path, source, backend_name="claude", commands=commands(prompt("売上は？")))
    (tmp_path / doberman_journal.TURNS_RELDIR / "tk1-broken.md").write_text("broken", "utf-8")
    _install_fakes(monkeypatch, backend=be)
    with pytest.raises(click.ClickException, match="読めない"):
        await doberman_chat.run(tmp_path, sk(), backend_name="claude", commands=commands(), branch_from=source)
    assert len(be.prompts) == 1
    run = _last_run(tmp_path)
    refused = next(
        e for e in doberman_doctor.inspect_run(tmp_path, run)["events"] if e["event"] == "chat_branch_refused"
    )
    assert refused["reason"] == conversation_branch.SOURCE_UNREADABLE
