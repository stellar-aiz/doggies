"""Husky の 1 会話の本文（#173）の入口と、一覧・本文・削除の診断。索引は持たず、会話ごとの履歴を読む（Issue #384）。"""

import json
from datetime import datetime

from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands import conversation_history
from doggies.commands.husky import journal

from tests.commands.conversation_folder_fixtures import save_turn


def _chat(project, *, title=None, prompts=("question",), at=datetime(2026, 12, 1, 9, 0)):
    key = journal.new_chat_key()
    conversation_history.write_record(
        project, "husky", key, {"title": title, "backend": "claude", "session_id": None, "client_id": None}
    )
    for minute, prompt in enumerate(prompts):
        save_turn(project, "husky", key, prompt=prompt, reply=f"answer to {prompt}", at=at.replace(minute=minute))
    return key


def test_cli_chat_turns_uses_single_envelope(tmp_path):
    key = _chat(tmp_path, prompts=("a",))
    runner = CliRunner()
    result = runner.invoke(cli, ["husky", "chat-turns", "--chat-key", key, "--json", "--", str(tmp_path)])
    assert result.exit_code == 0, result.output
    event = json.loads(result.output)
    assert event["event"] == "chat_turns_listed"
    assert set(event["payload"]) == {"chat_key", "turns", "complete"}
    assert event["payload"]["chat_key"] == key and event["payload"]["complete"] is True
    assert [turn["prompt"] for turn in event["payload"]["turns"]] == ["a"]
    # 記録の有無は見ない。履歴の無い会話（消した会話など）は空の本文を返す（Issue #412）
    missing = journal.new_chat_key()
    result = runner.invoke(cli, ["husky", "chat-turns", "--chat-key", missing, "--json", "--", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["payload"] == {"chat_key": missing, "turns": [], "complete": True}


def test_doctor_reads_list_body_and_delete_diagnostics():
    """一覧・本文・削除（共有の ``saved_conversations``、Issue #412）の語彙を名前と数だけで読む。"""
    from doggies.commands.husky.doctor import _RECORD_RUN, _inspect_records

    assert _RECORD_RUN.match("20261213-101010-chat-turns")
    key = "sk1-" + "a" * 32
    steps = _inspect_records(
        [
            {
                "event": "chat_unreadable",
                "payload": {"chat_key": key, "reason": "history_unreadable", "kind": "HistoryError"},
            },
            {"event": "chats_listed", "payload": {"conversations": 2, "unreadable": 1}},
            {"event": "chat_turns_read", "payload": {"chat_key": key, "turns": 3, "complete": False}},
            {"event": "chat_deleted", "payload": {"chat_key": key, "folders": ["plain"], "private": "not-public"}},
            {"event": "error", "stage": "delete-chat", "payload": {"kind": "SessionBusy", "reason": "SessionBusy"}},
        ]
    )
    assert steps == [
        {"event": "chat_unreadable", "chat_key": key, "reason": "history_unreadable", "kind": "HistoryError"},
        {"event": "chats_listed", "conversations": 2, "unreadable": 1},
        {"event": "chat_turns_read", "chat_key": key, "turns": 3, "complete": False},
        {"event": "chat_deleted", "chat_key": key, "folders": ["plain"]},
        {"kind": "SessionBusy", "reason": "SessionBusy"},
    ]
