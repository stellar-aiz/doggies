"""プロジェクトの会話と会話用フォルダ（#3364）。識別子が会話を始める側と同じであることを契約として固定する。"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from doggies.commands import conversation_folders
from doggies.commands.doberman import chat as doberman_chat
from doggies.commands.husky import chat_delete as husky_chat_delete
from doggies.services import confinement

from tests.commands.conversation_folder_fixtures import (
    doberman_conversation,
    husky_conversation,
    isolate_temp,
    make_folder,
)


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    return project.resolve()


def test_husky_identifier_matches_what_husky_uses(tmp_path, monkeypatch):
    """Husky が会話を消すときに会話用フォルダを引く識別子と同じ文字列を組む。"""
    project = _project(tmp_path)
    key = husky_conversation(project, datetime.now(), 1)
    seen: list[str] = []
    monkeypatch.setattr(confinement, "conversation_session_tmp", lambda ident, **_: seen.append(ident))
    husky_chat_delete.delete_chat(project, key)
    assert seen == [conversation_folders.conversation_id("husky", project, key)]


def test_doberman_identifier_matches_what_doberman_chats_use(tmp_path, monkeypatch):
    """Doberman の会話が檻へ渡す識別子と同じ文字列を組む。"""
    project = _project(tmp_path)
    key = f"sk1-{'a' * 32}"
    seen: list[str] = []

    def reexec(argv, **kwargs):
        seen.append(kwargs["conversation_id"])
        return 0

    monkeypatch.setattr(doberman_chat.confinement, "reexec_confined", reexec)
    monkeypatch.setattr(doberman_chat.shutdown, "isolate_process", lambda owner_pid=None: 1)
    with pytest.raises(SystemExit):
        doberman_chat.run_chat(str(project), chat_key=key, backend_name="claude", json_output=True)
    assert seen == [conversation_folders.conversation_id("doberman", project, key)]


def test_lists_conversations_with_last_use_and_continuation(tmp_path):
    now = datetime.now().replace(microsecond=0)
    project = _project(tmp_path)
    saved = husky_conversation(project, now, 40)
    unsaved = husky_conversation(project, now, 40, resume=False)
    doberman = doberman_conversation(project, now, 31)
    found = {(c.kind, c.key): c for c in conversation_folders.list_conversations(project)}
    assert found[("husky", saved)].continuation == conversation_folders.RESTORED
    assert found[("husky", unsaved)].continuation == conversation_folders.LOST
    assert found[("doberman", doberman)].continuation == conversation_folders.LOST
    # 最後に使った日時はターンの日時（記録の日時より新しい）。Doberman のタイムゾーンつきの日時は現地時刻に直す。
    assert found[("husky", saved)].last_used == now - timedelta(days=40)
    assert found[("doberman", doberman)].last_used == now - timedelta(days=31)
    assert all(c.state is None for c in found.values())


def test_deleting_and_broken_records_carry_a_state(tmp_path):
    project = _project(tmp_path)
    key = husky_conversation(project, datetime.now(), 40)
    record = project / ".doggies/chat/husky/sessions" / f"{key}.json"
    record.write_text(
        json.dumps({**json.loads(record.read_text(encoding="utf-8")), "deleting": True}), encoding="utf-8"
    )
    broken = project / ".doggies/chat/husky/sessions" / f"sk1-{'b' * 32}.json"
    broken.write_text("{", encoding="utf-8")
    states = {c.key: c.state for c in conversation_folders.list_conversations(project)}
    assert states == {key: "conversation_deleting", broken.stem: "conversation_record_unreadable"}


def test_folders_parent_leaves_no_probe_behind(tmp_path, monkeypatch):
    root = isolate_temp(monkeypatch, tmp_path)
    parent = conversation_folders.folders_parent()
    assert parent is not None and Path(os.path.realpath(parent)) == Path(os.path.realpath(root))
    assert list(parent.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="パスの形が 2 つあるのは Windows だけ")
def test_extended_and_plain_forms_find_different_folders(tmp_path, monkeypatch):
    """desktop は ``\\\\?\\`` つきのパスで会話を始める。どちらの形から渡されても両方の形を引く。"""
    isolate_temp(monkeypatch, tmp_path)
    project = _project(tmp_path)
    key = f"sk1-{'c' * 32}"
    plain = make_folder("husky", project, key, conversation_folders.PLAIN)
    extended = make_folder("husky", project, key, conversation_folders.EXTENDED)
    assert plain.name != extended.name
    started = confinement.conversation_session_tmp(f"husky-session::\\\\?\\{project}::{key}")
    assert started == extended
    forms = conversation_folders.project_forms(Path("\\\\?\\" + str(project)))
    assert forms == conversation_folders.project_forms(project)
