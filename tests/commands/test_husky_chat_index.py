"""Husky 会話の一覧と 1 会話の本文（#173）。索引は持たず、会話ごとの履歴を読む（Issue #384）。"""

import json
from datetime import datetime

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands import conversation_history
from doggies.commands.husky import chat_delete, journal


def _chat(project, *, title=None, prompts=("question",), at=datetime(2026, 12, 1, 9, 0)):
    key = journal.new_chat_key()
    conversation_history.write_record(
        project, "husky", key, {"title": title, "backend": "claude", "session_id": None, "client_id": None}
    )
    for minute, prompt in enumerate(prompts):
        journal.write_turn(
            project,
            chat_key=key,
            run_id=journal.new_turn_key(),
            prompt=prompt,
            reply=f"answer to {prompt}",
            session_id=None,
            resume_session_id=None,
            now=at.replace(minute=minute),
        )
    return key


def test_deleted_chat_does_not_come_back(tmp_path):
    """削除した会話は一覧にも本文取得にも出ず、履歴のファイルも残らない。"""
    keep, gone = _chat(tmp_path, prompts=("a",)), _chat(tmp_path, prompts=("b", "c"))
    chat_delete.delete_chat(tmp_path, gone)
    assert [row["chat_key"] for row in journal.list_chats(tmp_path)] == [keep]
    assert not (tmp_path / journal.HISTORY_RELDIR / f"{gone}.jsonl").exists()
    with pytest.raises(journal.JournalError, match="chat_record_missing"):
        journal.chat_turns_for(tmp_path, gone)


def test_a_chat_with_no_turns_yet_can_be_deleted(tmp_path):
    key = _chat(tmp_path, prompts=())
    chat_delete.delete_chat(tmp_path, key)
    assert journal.list_chats(tmp_path) == []


def test_cli_chat_turns_uses_single_envelope(tmp_path):
    key = _chat(tmp_path, prompts=("a",))
    runner = CliRunner()
    result = runner.invoke(cli, ["husky", "chat-turns", "--chat-key", key, "--json", "--", str(tmp_path)])
    assert result.exit_code == 0, result.output
    event = json.loads(result.output)
    assert event["event"] == "chat_turns_listed"
    assert event["payload"]["chat_key"] == key
    assert [turn["prompt"] for turn in event["payload"]["turns"]] == ["a"]
    missing = journal.new_chat_key()
    result = runner.invoke(cli, ["husky", "chat-turns", "--chat-key", missing, "--json", "--", str(tmp_path)])
    assert result.exit_code == 1
    assert json.loads(result.output.splitlines()[-1])["payload"]["message"] == "chat_record_missing"


def test_doctor_reads_history_diagnostics():
    from doggies.commands.husky.doctor import _RECORD_RUN, _inspect_records

    assert _RECORD_RUN.match("20261213-101010-chat-turns")
    steps = _inspect_records(
        [
            {"event": "resource", "payload": {"reason": "chat_history_tail_incomplete", "chat_key": "sk1-a",
             "turn_count": 4}},
            {"event": "resource", "payload": {"reason": "chat_turn_write_failed", "chat_key": "sk1-a",
             "error_type": "HistoryError", "failure_reason": "history_tail_incomplete"}},
        ]
    )  # fmt: skip
    assert steps == [
        {"reason": "chat_history_tail_incomplete", "chat_key": "sk1-a", "turn_count": 4},
        {"reason": "chat_turn_write_failed", "chat_key": "sk1-a", "error_type": "HistoryError",
         "failure_reason": "history_tail_incomplete"},
    ]  # fmt: skip
