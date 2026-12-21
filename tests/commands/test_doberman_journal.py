"""ドーベルマンの会話記録（#2591）。1 会話 1 JSONL、確定したターン 1 つにつき 1 行（Issue #384）。"""

from __future__ import annotations

import json

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.conversation_history import HistoryError, append_turn, read_turns
from doggies.commands.doberman import journal


def tk(name: str) -> str:
    return "tk1-" + name.ljust(32, "0")


def _write(
    project, run_id, key, at="2026-10-20T10:00:00+09:00", reply="応答", prompt="依頼", outcome="completed", **extra
):
    row = {"run_id": tk(run_id), "at": at, "outcome": outcome, "prompt": prompt, "reply": reply, **extra}
    append_turn(project, "doberman", key, row)
    return project / journal.HISTORY_RELDIR / f"{key}.jsonl"


A, B = "sk1-" + "a" * 32, "sk1-" + "b" * 32


def test_markdown_in_reply_and_prompt_round_trips(tmp_path):
    """AC-2: 応答の ``---`` や見出し、依頼の改行が書いたとおりに読み戻せる。"""
    reply = "---\n## 依頼\n本文\r\n---\n末尾"
    prompt = "1 行目\n---\n## 依頼"
    _write(tmp_path, "c0", A, prompt=prompt, reply=reply)
    (turn,) = read_turns(tmp_path, "doberman", A)[0]
    assert (turn["run_id"], turn["prompt"], turn["reply"]) == (tk("c0"), prompt, reply)


def test_each_conversation_appends_one_line_per_turn_to_its_own_file(tmp_path):
    """Issue #384 AC-1: 1 会話 1 ファイル、確定したターン数と行数が一致し、追記前の内容は変わらない。"""
    path = _write(tmp_path, "a0", A)
    before = path.read_bytes()
    _write(tmp_path, "b0", B)
    _write(tmp_path, "a1", A, outcome="stopped")
    _write(tmp_path, "a2", A, outcome="failed", reply="途中")

    assert sorted(p.name for p in (tmp_path / journal.HISTORY_RELDIR).iterdir()) == [f"{A}.jsonl", f"{B}.jsonl"]
    data = path.read_bytes()
    assert data.startswith(before) and data.count(b"\n") == 3 and data.endswith(b"\n")
    # 会話・セッション・記録者は行に書かない（ファイル名と会話の記録が持つ、Issue #412）
    assert set(json.loads(data.splitlines()[0])) == {"run_id", "at", "outcome", "prompt", "reply"}
    turns = read_turns(tmp_path, "doberman", A)[0]
    assert [(t["run_id"], t["outcome"], t["reply"]) for t in turns] == [
        (tk("a0"), "completed", "応答"),
        (tk("a1"), "stopped", "応答"),
        (tk("a2"), "failed", "途中"),
    ]


def test_list_chats_and_chat_turns(tmp_path):
    """一覧は本文を含まず（#183）、1 会話の本文は保存した順に返す。"""

    def save(run_id, at, key, prompt, reply, changed):
        _write(
            tmp_path, run_id, key, at=at, prompt=prompt, reply=reply, key_context_changed=changed, memory_changed=False
        )

    save("a1", "2026-10-20T10:00:00+09:00", A, "最初\nの依頼", "---\n応答", True)
    save("a2", "2026-10-20T11:00:00+09:00", A, "続き", "二回目", False)
    save("b1", "2026-10-20T12:00:00+09:00", B, "別の会話", "別応答", None)
    legacy = tmp_path / ".doggies/chat/doberman/turns/l1.md"
    legacy.parent.mkdir(parents=True)
    legacy.write_text('---\nrun_id: "l1"\n---\n旧', encoding="utf-8")
    result = CliRunner().invoke(cli, ["doberman", "list-chats", "--json", "--", str(tmp_path)])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)["payload"]
    assert payload == {"conversations": payload["conversations"], "invalid": []}
    assert [c["id"] for c in payload["conversations"]] == [B, A]
    alice = payload["conversations"][1]
    assert alice["chat_key"] == A and alice["title"] == journal.UNTITLED_CHAT
    # 一覧は本文を含まない（#183）。開始は先頭ターン、at は最終ターンの記録日時。
    assert "turns" not in alice and alice["turn_count"] == 2 and alice["last_run_id"] == tk("a2")
    assert "author" not in alice  # 記録者は持たない（Issue #412）
    assert (alice["started_at"], alice["at"]) == ("2026-10-20T10:00:00+09:00", "2026-10-20T11:00:00+09:00")
    # 再開情報（会話記録）の欠損は理由つきで出す。
    assert alice["resumable"] is False and alice["resume_reason"] == "chat_record_missing"
    turns = CliRunner().invoke(cli, ["doberman", "chat-turns", "--chat-key", A, "--json", "--", str(tmp_path)])
    assert turns.exit_code == 0, turns.output
    body = json.loads(turns.output)
    assert body["event"] == "saved_turns_listed" and body["payload"]["complete"] is True
    listed_turns = body["payload"]["turns"]
    assert [turn["run_id"] for turn in listed_turns] == [tk("a1"), tk("a2")]
    assert listed_turns[0]["reply"] == "---\n応答"
    assert [turn["key_context_changed"] for turn in listed_turns] == [True, False]
    doctor = CliRunner().invoke(cli, ["doctor", "doberman", str(tmp_path), "--json"])
    runs = json.loads(doctor.output)["runs"]
    read = next(e for run in runs if run["run_kind"] == "chat-turns" for e in run["events"])
    assert read["event"] == "chat_turns_read" and (read["turns"], read["complete"]) == (2, True)


def test_a_broken_line_makes_only_that_conversation_unreadable(tmp_path):
    """Issue #384 AC-3: 改行済みの不正な行はその会話だけエラーにし、他の会話は一覧・本文とも使える。"""
    _write(tmp_path, "a0", A)
    path = _write(tmp_path, "b0", B)
    path.write_bytes(b"broken\n" + path.read_bytes())
    result = CliRunner().invoke(cli, ["doberman", "list-chats", "--json", "--", str(tmp_path)])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)["payload"]
    assert [c["chat_key"] for c in payload["conversations"]] == [A]
    assert payload["invalid"] == [{"file": f"{B}.jsonl", "reason": "history_unreadable"}]
    with pytest.raises(HistoryError):
        journal.chat_turns(tmp_path, B)
    assert journal.chat_turns(tmp_path, A)["complete"] is True
    doctor = CliRunner().invoke(cli, ["doctor", "doberman", str(tmp_path), "--json"])
    listed = next(run for run in json.loads(doctor.output)["runs"] if run["run_kind"] == "list-chats")
    assert "journal_unreadable" in listed["failures"]
    assert next(event for event in listed["events"] if event["event"] == "journal_listed")["invalid"] == 1


def test_a_torn_tail_is_left_out_marked_incomplete_and_blocks_appending(tmp_path):
    """Issue #384 AC-3: 末尾の断片は除いて読み（complete は偽）、追記は断片に連結せず止める。"""
    path = _write(tmp_path, "a0", A, reply="A")
    with path.open("ab") as stream:
        stream.write(b'{"run_id": "a1", "rep')
    torn = path.read_bytes()
    result = journal.chat_turns(tmp_path, A)
    assert [turn["reply"] for turn in result["turns"]] == ["A"] and result["complete"] is False
    assert journal.list_chats(tmp_path)["conversations"][0]["turn_count"] == 1
    with pytest.raises(HistoryError) as raised:
        _write(tmp_path, "a2", A)
    assert raised.value.reason == "history_tail_incomplete" and path.read_bytes() == torn
