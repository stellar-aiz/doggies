"""Husky 会話一覧の索引（#173）: 初回構築・差分更新・欠損と破損からの復元・削除。"""

import json
from datetime import datetime

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.husky import chat_delete, journal


def _chat(project, *, title=None, prompts=("question",), at=datetime(2026, 12, 1, 9, 0)):
    key = journal.new_chat_key()
    journal.write_chat_record(project, chat_key=key, session_id=None, title=title)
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


def _count_turn_reads(monkeypatch):
    reads = []
    real = journal.read_document

    def counting(project, relative, name):
        if relative == journal.TURNS_RELDIR:
            reads.append(name)
        return real(project, relative, name)

    monkeypatch.setattr(journal, "read_document", counting)
    return reads


def _count_attachment_checks(monkeypatch):
    checks = []
    real = journal.Path.is_file

    def counting(self):
        checks.append(self)
        return real(self)

    monkeypatch.setattr(journal.Path, "is_file", counting)
    return checks


def _index(project):
    return json.loads((project / journal.CHAT_RELDIR / journal.INDEX_NAME).read_text())


def test_listing_reads_turn_bodies_only_for_new_turns(tmp_path, monkeypatch):
    """AC-1: 構築後の一覧はターン本文を読まず、添付も確かめない。"""
    first = _chat(tmp_path, prompts=("a", "b", "c"))
    second = _chat(tmp_path, prompts=("d",), at=datetime(2025, 3, 4, 10, 0))
    reads = _count_turn_reads(monkeypatch)
    initial = journal.list_chats(tmp_path)
    assert len(reads) == 4
    assert {row["chat_key"]: row["turn_count"] for row in initial} == {first: 3, second: 1}
    assert [row["chat_key"] for row in initial] == [second, first]
    assert initial[0]["started_at"] == "2025-03-04T10:00:00" and initial[0]["preview"] == "d"

    reads.clear()
    checks = _count_attachment_checks(monkeypatch)
    assert journal.list_chats(tmp_path) == initial
    assert reads == [] and checks == []

    journal.write_turn(
        tmp_path, chat_key=first, run_id=journal.new_turn_key(), prompt="e", reply="r",
        session_id=None, resume_session_id=None, now=datetime(2026, 12, 2),
    )  # fmt: skip
    rows = {row["chat_key"]: row for row in journal.list_chats(tmp_path)}
    assert len(reads) == 1 and rows[first]["turn_count"] == 4


def test_turns_for_one_chat_read_only_that_chat(tmp_path, monkeypatch):
    """AC-3: 選んだ会話の本文だけを古い順に返す。"""
    first = _chat(tmp_path, prompts=("a", "b"))
    _chat(tmp_path, prompts=("x", "y", "z"))
    journal.list_chats(tmp_path)
    reads = _count_turn_reads(monkeypatch)
    turns = journal.chat_turns_for(tmp_path, first)
    assert [turn["prompt"] for turn in turns] == ["a", "b"]
    assert len(reads) == 2


@pytest.mark.parametrize("damage", ["missing", "broken", "wrong_version", "foreign_entry"])
def test_missing_or_broken_index_is_rebuilt_from_records(tmp_path, damage):
    """AC-4: 索引が無い・壊れていても既存記録から同じ一覧と本文を作り直す。"""
    key = _chat(tmp_path, title="kept", prompts=("a", "b"))
    expected = journal.list_chats(tmp_path)
    path = tmp_path / journal.CHAT_RELDIR / journal.INDEX_NAME
    if damage == "missing":
        path.unlink()
    elif damage == "broken":
        path.write_text("{broken")
    elif damage == "wrong_version":
        path.write_text(json.dumps({**_index(tmp_path), "version": 0}))
    else:
        value = _index(tmp_path)
        value["turns"]["tk1-" + "f" * 32] = {"chat_key": "../escape", "at": "x", "preview": "x"}
        path.write_text(json.dumps(value))
    assert journal.list_chats(tmp_path) == expected
    assert [turn["prompt"] for turn in journal.chat_turns_for(tmp_path, key)] == ["a", "b"]
    assert _index(tmp_path)["version"] == journal.INDEX_VERSION


def test_unreadable_turn_is_not_remembered_and_is_picked_up_later(tmp_path):
    """AC-4: 書き込み途中で読めなかったターンは索引に残さず、次の一覧で拾う。"""
    key = _chat(tmp_path, prompts=("a",))
    pending = journal.new_turn_key()
    path = tmp_path / journal.TURNS_RELDIR / f"{pending}.json"
    path.write_text('{"run_id": "')
    assert journal.list_chats(tmp_path)[0]["turn_count"] == 1
    assert pending not in _index(tmp_path)["turns"]
    path.unlink()
    journal.write_turn(
        tmp_path, chat_key=key, run_id=pending, prompt="b", reply="r",
        session_id=None, resume_session_id=None, now=datetime(2026, 12, 1, 9, 30),
    )  # fmt: skip
    assert journal.list_chats(tmp_path)[0]["turn_count"] == 2


def test_deleted_chat_does_not_come_back(tmp_path):
    """AC-4: 削除した会話は索引に残った古い行からも、本文取得からも復活しない。"""
    keep, gone = _chat(tmp_path, prompts=("a",)), _chat(tmp_path, prompts=("b", "c"))
    journal.list_chats(tmp_path)
    stale = _index(tmp_path)
    chat_delete.delete_chat(tmp_path, gone)
    (tmp_path / journal.CHAT_RELDIR / journal.INDEX_NAME).write_text(json.dumps(stale))
    assert [row["chat_key"] for row in journal.list_chats(tmp_path)] == [keep]
    assert {entry["chat_key"] for entry in _index(tmp_path)["turns"].values()} == {keep}
    with pytest.raises(journal.JournalError, match="chat_record_missing"):
        journal.chat_turns_for(tmp_path, gone)


def test_preview_is_trimmed_and_bounded(tmp_path):
    long = "あ" * (journal.PREVIEW_MAX + 50)
    _chat(tmp_path, prompts=(f"  {long}  ",))
    assert journal.list_chats(tmp_path)[0]["preview"] == "あ" * journal.PREVIEW_MAX


def test_index_write_failure_still_lists(tmp_path, monkeypatch):
    _chat(tmp_path, prompts=("a",))

    def refuse(*_args, **_kwargs):
        raise OSError("read-only")

    monkeypatch.setattr(journal, "publish_document", refuse)
    assert journal.list_chats(tmp_path)[0]["turn_count"] == 1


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


def test_doctor_reads_index_diagnostics():
    from doggies.commands.husky.doctor import _RECORD_RUN, _inspect_records

    assert _RECORD_RUN.match("20261213-101010-chat-turns")
    (step,) = _inspect_records(
        [{"event": "resource", "payload": {"reason": "chat_index_ready", "mode": "incremental",
          "turn_count": 4, "read_count": 1, "dropped_count": 0, "unreadable_count": 0}}]
    )  # fmt: skip
    assert step == {"reason": "chat_index_ready", "mode": "incremental", "turn_count": 4,
                    "read_count": 1, "dropped_count": 0, "unreadable_count": 0}  # fmt: skip


def test_send_time_skill_selection_reads_only_the_same_chat(tmp_path, monkeypatch):
    """AC-5: 送信時のスキル判定は、同じ会話のターン本文だけを読む。"""
    from doggies.commands.husky import chat

    name = chat.CONSULTING_SKILL_NAME
    mine = _chat(tmp_path, prompts=(f"/{name} 資料", "続けて"))
    others = [_chat(tmp_path, prompts=("x", "y", "z")) for _ in range(3)]
    journal.list_chats(tmp_path)
    own_turns = {t for t, e in _index(tmp_path)["turns"].items() if e["chat_key"] == mine}
    reads = _count_turn_reads(monkeypatch)
    assert chat._consulting_selected("次", (name,), tmp_path, mine)
    assert {name_.removesuffix(".json") for name_ in reads} == own_turns
    reads.clear()
    assert not chat._consulting_selected("次", (name,), tmp_path, others[0])
    assert len(reads) == 3
