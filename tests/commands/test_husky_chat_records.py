"""Husky の会話の記録の安全な読み書き・削除と、診断が Desktop の記録から内容を出さないこと。"""

import os
import stat
from pathlib import Path

import pytest

from doggies.services.runlog_paths import project_logs
from doggies.commands import conversation_history, saved_conversations
from doggies.commands.husky import journal
from doggies.services import confinement
from doggies.services.runlog import RunLog

from tests.commands.conversation_folder_fixtures import save_turn
from tests.link_fixtures import make_symlink


def _listed(project: Path) -> list[dict]:
    with RunLog(cwd=project, dog="husky", run_kind="list-chats") as log:
        return saved_conversations.list_chats(log, project, "husky")


def _delete(project: Path, key: str) -> None:
    with RunLog(cwd=project, dog="husky", run_kind="delete-chat") as log:
        saved_conversations.delete_chat(log, project, "husky", key)


def record(project, *, title=None, turn=True):
    key = journal.new_chat_key()
    conversation_history.write_record(
        project, "husky", key, {"title": title, "backend": "claude", "session_id": "provider-token", "client_id": None}
    )
    if turn:
        save_turn(project, "husky", key, prompt="question", reply="answer")
    return key


def test_symlinked_record_and_turn_never_read_or_delete_outside_project(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text('{"private":"secret"}')
    key = record(project)
    path = project / journal.SESSIONS_RELDIR / f"{key}.json"
    path.unlink()
    make_symlink(path, outside)
    assert _listed(project)[0]["error"] == "chat_record_unreadable"
    # 削除はリンクだけを外し、リンク先は読まず消さない
    _delete(project, key)
    assert not path.is_symlink() and outside.read_text() == '{"private":"secret"}'


def test_doctor_explains_delete_and_filters_desktop_content(tmp_path):
    from doggies.commands.husky.doctor import _desktop_chat_diagnostics, _inspect_records

    deleted = {"chat_key": "sk1-" + "a" * 32, "folders": ["plain", "extended"], "private": "not-public"}
    assert _inspect_records([{"event": "chat_deleted", "payload": deleted}]) == [
        {"event": "chat_deleted", "chat_key": deleted["chat_key"], "folders": ["plain", "extended"]}
    ]
    # desktop は project を OS のパスの形で書く（Windows では C:\project）。
    project = Path("/project").absolute()
    runlog = project_logs(project) / "husky" / "20261023-224119-chat"
    (tmp_path / "doggies-desktop.log").write_text(
        f'conversation stdin dog=husky job_id={project}:row command="stop" ok=true\n'
        f"conversation state dog=husky job_id={project}:row connection=ready turn_status=ready chat_key=secret\n"
        f"conversation stderr dog=husky job_id={project}:row customer-content\n"
        f"conversation spawned dog=husky job_id={Path('/other').absolute()}:row pid=1\n"
        f"conversation capacity_refused dog=husky job_id={project}:row limit=4\n"
        f"conversation backend_changed dog=husky job_id={project}:row"
        " from=claude to=codex connection=ready action=close\n"
        f"conversation close_requested dog=husky job_id={project}:row reason=backend_changed\n"
        f"conversation exited dog=husky job_id={project}:row status=signal: 9 (SIGKILL)\n"
        f"conversation state dog=husky job_id={project}:row runlog={runlog}\n",
        encoding="utf-8",
    )
    assert _desktop_chat_diagnostics(project, tmp_path) == [
        {"event": "stdin", "command": "stop", "ok": "true"},
        {"event": "state", "connection": "ready", "turn_status": "ready"},
        {"event": "capacity_refused", "limit": 4},
        {"event": "backend_changed", "connection": "ready", "from": "claude", "to": "codex", "action": "close"},
        {"event": "close_requested", "reason": "backend_changed"},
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
    monkeypatch.setattr(confinement, "conversation_session_tmp", lambda _cid, **_: conversation)
    return conversation


@pytest.mark.skipif(os.name != "nt", reason="フォルダの読み取り専用属性は Windows のもの（#42）")
def test_delete_removes_read_only_conversation_folders(tmp_path, monkeypatch):
    """#42 AC-1: 読み取り専用のフォルダを含んでいても、会話の削除で会話用フォルダが無くなる。"""
    project = tmp_path / "project"
    project.mkdir()
    conversation = _conversation_with_read_only_folders(tmp_path, monkeypatch)
    key = record(project)

    _delete(project, key)

    assert not conversation.exists()
    assert _listed(project) == []
