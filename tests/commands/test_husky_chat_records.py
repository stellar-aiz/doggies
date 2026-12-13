"""Desktop's new record listing/deletion contract; no provider or legacy authority."""

import json
import os
import stat
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.husky import journal as files
from doggies.commands.husky import journal, chat_delete
from doggies.commands.husky.chat_lock import SessionBusy, acquire_chat_lock

from tests.link_fixtures import make_symlink


def record(project, *, title=None, turn=True):
    key = files.new_chat_key()
    journal.write_chat_record(project, chat_key=key, session_id="provider-token", title=title)
    if turn:
        journal.write_turn(
            project,
            chat_key=key,
            run_id=files.new_turn_key(),
            prompt="question",
            reply="answer",
            session_id="provider-token",
            resume_session_id=None,
        )
    return key


def test_list_uses_records_including_zero_turns_and_ignores_legacy(tmp_path):
    first = record(tmp_path, title="title")
    empty = record(tmp_path, turn=False)
    (tmp_path / journal.TURNS_RELDIR / "20260101-000000-chat.json").write_text('{"prompt":"old"}')

    index = tmp_path / journal.CHAT_RELDIR / journal.INDEX_NAME
    before = {p: p.read_bytes() for p in tmp_path.rglob("*.json")}
    rows = {r["chat_key"]: r for r in journal.list_chats(tmp_path)}
    assert set(rows) == {first, empty}
    assert rows[first]["title"] == "title"
    assert rows[first]["turn_count"] == 1 and rows[first]["preview"] == "question"
    assert "turns" not in rows[first]
    assert journal.chat_turns_for(tmp_path, first)[0]["reply"] == "answer"
    assert rows[empty]["turn_count"] == 0 and rows[empty]["preview"] is None
    assert journal.chat_turns_for(tmp_path, empty) == []
    assert "session_id" not in rows[first]
    # 正本は変えない。書くのは再構築できる索引だけ（#173）。
    assert {p: p.read_bytes() for p in tmp_path.rglob("*.json") if p != index} == before
    assert index.exists()


def test_broken_and_deleting_records_stay_visible(tmp_path):
    broken, deleting = record(tmp_path), record(tmp_path)
    (tmp_path / journal.SESSIONS_RELDIR / f"{broken}.json").write_text("{")
    value = journal.read_chat_record(tmp_path, deleting)
    assert value is not None
    files.publish_document(tmp_path, journal.SESSIONS_RELDIR, f"{deleting}.json", {**value, "deleting": True})
    rows = {r["chat_key"]: r for r in journal.list_chats(tmp_path)}
    assert rows[broken]["error"] == "chat_record_unreadable"
    assert rows[deleting]["error"] == "chat_deleting"


@pytest.mark.parametrize("after", [1, 2])
def test_delete_retries_using_record_barrier_and_preserves_other_conversations(tmp_path, monkeypatch, after):
    key, other = record(tmp_path), record(tmp_path)
    journal.write_turn(
        tmp_path,
        chat_key=key,
        run_id=files.new_turn_key(),
        prompt="second",
        reply="answer",
        session_id="provider-token",
        resume_session_id=None,
    )
    real = chat_delete._unlink
    count = 0

    def crash(project, relative, name):
        nonlocal count
        real(project, relative, name)
        count += 1
        if count == after:
            raise OSError("crash")

    monkeypatch.setattr(chat_delete, "_unlink", crash)
    with pytest.raises(OSError, match="crash"):
        chat_delete.delete_chat(tmp_path, key)
    partial = journal.read_chat_record(tmp_path, key)
    assert partial is not None and partial["deleting"] is True
    monkeypatch.setattr(chat_delete, "_unlink", real)
    chat_delete.delete_chat(tmp_path, key)
    assert [r["chat_key"] for r in journal.list_chats(tmp_path)] == [other]
    assert not (tmp_path / ".doggies/chat/husky/delete-receipts").exists()


def test_delete_refuses_active_process_and_unknown_record(tmp_path):
    key = record(tmp_path)
    with acquire_chat_lock(tmp_path, key), pytest.raises(SessionBusy):
        chat_delete.delete_chat(tmp_path, key)
    intact = journal.read_chat_record(tmp_path, key)
    assert intact is not None and not intact.get("deleting")
    with pytest.raises(ValueError, match="chat_record_missing"):
        chat_delete.delete_chat(tmp_path, files.new_chat_key())


def test_symlinked_record_and_turn_never_read_or_delete_outside_project(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text('{"private":"secret"}')
    key = record(project, turn=False)
    path = project / journal.SESSIONS_RELDIR / f"{key}.json"
    path.unlink()
    make_symlink(path, outside)
    assert journal.list_chats(project)[0]["error"] == "chat_record_unreadable"
    with pytest.raises((OSError, ValueError, RuntimeError)):
        chat_delete.delete_chat(project, key)
    assert outside.read_text() == '{"private":"secret"}'


def test_cli_list_and_delete_use_single_envelope(tmp_path):
    key = record(tmp_path)
    runner = CliRunner()
    result = runner.invoke(cli, ["husky", "list-chats", "--json", "--", str(tmp_path)])
    assert result.exit_code == 0, result.output
    event = json.loads(result.output)
    assert event["event"] == "chats_listed"
    result = runner.invoke(cli, ["husky", "delete-chat", "--chat-key", key, "--json", "--", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["event"] == "chat_deleted"
    assert journal.list_chats(tmp_path) == []


def test_doctor_explains_delete_and_filters_desktop_content(tmp_path):
    from doggies.commands.husky.doctor import _desktop_chat_diagnostics, _inspect_records

    assert (
        _inspect_records(
            [
                {
                    "event": "resource",
                    "payload": {
                        "reason": "chat_delete_completed",
                        "turn_count": 2,
                        "chat_key": "sk1-" + "a" * 32,
                        "private": "not-public",
                    },
                }
            ]
        )[0]["turn_count"]
        == 2
    )
    # desktop は project を OS のパスの形で書く（Windows では C:\project）。
    project = Path("/project").absolute()
    runlog = project / ".doggies" / "logs" / "husky" / "20261023-224119-chat"
    (tmp_path / "doggies-desktop.log").write_text(
        f'conversation stdin dog=husky job_id={project}:row command="stop" ok=true\n'
        f"conversation state dog=husky job_id={project}:row connection=ready turn_status=ready chat_key=secret\n"
        f"conversation stderr dog=husky job_id={project}:row customer-content\n"
        f"conversation spawned dog=husky job_id={Path('/other').absolute()}:row pid=1\n"
        f"conversation capacity_refused dog=husky job_id={project}:row limit=4\n"
        f"conversation exited dog=husky job_id={project}:row status=signal: 9 (SIGKILL)\n"
        f"conversation state dog=husky job_id={project}:row runlog={runlog}\n",
        encoding="utf-8",
    )
    assert _desktop_chat_diagnostics(project, tmp_path) == [
        {"event": "stdin", "command": "stop", "ok": "true"},
        {"event": "state", "connection": "ready", "turn_status": "ready"},
        {"event": "capacity_refused", "limit": 4},
        {"event": "exited", "status": "signal: 9 (SIGKILL)"},
        {"event": "state", "runlog": "20261023-224119-chat"},
    ]


def _conversation_with_read_only_folders(tmp_path, monkeypatch):
    """会話用フォルダ自身と中のフォルダに、読み取り専用の属性を付ける（#42）。"""
    conversation = tmp_path / "conversation"
    sub = conversation / "sub"
    sub.mkdir(parents=True)
    (sub / "a.txt").write_text("x", encoding="utf-8")
    for folder in (sub, conversation):
        os.chmod(folder, stat.S_IREAD)
    monkeypatch.setattr(chat_delete.confinement, "conversation_session_tmp", lambda _cid: conversation)
    return conversation


@pytest.mark.skipif(os.name != "nt", reason="フォルダの読み取り専用属性は Windows のもの（#42）")
def test_delete_removes_read_only_conversation_folders(tmp_path, monkeypatch):
    """#42 AC-1: 読み取り専用のフォルダを含んでいても、会話の削除で会話用フォルダが無くなる。"""
    project = tmp_path / "project"
    project.mkdir()
    conversation = _conversation_with_read_only_folders(tmp_path, monkeypatch)
    key = record(project)

    chat_delete.delete_chat(project, key)

    assert not conversation.exists()
    assert journal.list_chats(project) == []


@pytest.mark.skipif(os.name != "nt", reason="フォルダの読み取り専用属性は Windows のもの（#42）")
def test_release_removes_read_only_conversation_folders(tmp_path, monkeypatch):
    """#42 AC-2: 会話の後の片付けでも消え、RunLog ``chat-cleanup`` に消したことが残る。"""
    project = tmp_path / "project"
    project.mkdir()
    conversation = _conversation_with_read_only_folders(tmp_path, monkeypatch)

    chat_delete.release_conversation_tmp(project, files.new_chat_key(), "claude")  # 依頼を送っていない会話

    assert not conversation.exists()
    (run,) = (project / ".doggies" / "logs" / "husky").glob("*-chat-cleanup")
    events = (run / "events.jsonl").read_text(encoding="utf-8")
    assert "conversation_tmp_removed" in events and "conversation_tmp_remove_failed" not in events
