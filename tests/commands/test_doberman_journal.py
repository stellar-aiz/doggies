"""ドーベルマンの会話記録（#2591）。1 会話 1 JSONL、確定したターン 1 つにつき 1 行（Issue #384）。"""

from __future__ import annotations

import json

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.conversation_history import HistoryError, append_turn, history_reldir, read_turns

HISTORY_RELDIR = history_reldir("doberman")


def tk(name: str) -> str:
    return "tk1-" + name.ljust(32, "0")


def _write(
    project, run_id, key, at="2026-10-20T10:00:00+09:00", reply="応答", prompt="依頼", outcome="completed", **extra
):
    row = {"run_id": tk(run_id), "at": at, "outcome": outcome, "prompt": prompt, "reply": reply, **extra}
    append_turn(project, "doberman", key, row)
    return project / HISTORY_RELDIR / f"{key}.jsonl"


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

    assert sorted(p.name for p in (tmp_path / HISTORY_RELDIR).iterdir()) == [f"{A}.jsonl", f"{B}.jsonl"]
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


def test_doctor_reads_the_list_body_and_delete_of_saved_chats(tmp_path):
    """Doberman の診断は共有の一覧・本文・削除（Issue #412）の語彙を読み、読めない会話を失敗として出す。"""
    _write(tmp_path, "a0", A, key_context_changed=True, memory_changed=False)
    path = _write(tmp_path, "b0", B)
    path.write_bytes(b"broken\n" + path.read_bytes())
    for args in (["list-chats"], ["chat-turns", "--chat-key", A], ["delete-chat", "--chat-key", A]):
        result = CliRunner().invoke(cli, ["doberman", *args, "--json", "--", str(tmp_path)])
        assert result.exit_code == 0, result.output
    doctor = CliRunner().invoke(cli, ["doctor", "doberman", str(tmp_path), "--json"])
    runs = {run["run_kind"]: run for run in json.loads(doctor.output)["runs"]}
    listed = runs["list-chats"]
    assert listed["failures"] == ["chat_unreadable"]
    assert {
        "event": "chat_unreadable",
        "dog": "doberman",
        "chat_key": B,
        "reason": "history_unreadable",
        "kind": "HistoryError",
    } in (listed["events"])
    assert {"event": "chats_listed", "conversations": 2, "unreadable": 1} in listed["events"]
    (read,) = runs["chat-turns"]["events"]
    assert (read["event"], read["chat_key"], read["turns"], read["complete"]) == ("chat_turns_read", A, 1, True)
    (deleted,) = runs["delete-chat"]["events"]
    assert (deleted["event"], deleted["chat_key"]) == ("chat_deleted", A) and deleted["folders"]


def test_a_torn_tail_is_left_out_marked_incomplete_and_blocks_appending(tmp_path):
    """Issue #384 AC-3: 末尾の断片は除いて読み（complete は偽）、追記は断片に連結せず止める。"""
    path = _write(tmp_path, "a0", A, reply="A")
    with path.open("ab") as stream:
        stream.write(b'{"run_id": "a1", "rep')
    torn = path.read_bytes()
    turns, incomplete = read_turns(tmp_path, "doberman", A)
    assert [turn["reply"] for turn in turns] == ["A"] and incomplete
    with pytest.raises(HistoryError) as raised:
        _write(tmp_path, "a2", A)
    assert raised.value.reason == "history_tail_incomplete" and path.read_bytes() == torn
