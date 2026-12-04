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
    husky_requests,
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


# ---------------------------------------------------------------------------
# 題と利用者の発言を読む（#3551）
# ---------------------------------------------------------------------------


def test_read_requests_returns_titles_and_user_requests_in_order(tmp_path):
    project = _project(tmp_path)
    now = datetime.now().replace(microsecond=0)
    key = husky_requests(
        project, [(now - timedelta(hours=2), "一つ目"), (now - timedelta(hours=1), "二つ目")], title="題", reply="応答"
    )
    doberman = doberman_conversation(project, now, 1, prompt="自分の発言")
    found = conversation_folders.read_requests(project)
    by_key = {t.key: t for t in found.transcripts}
    assert by_key[key].kind == "husky" and by_key[key].title == "題"
    assert [r.text for r in by_key[key].requests] == ["一つ目", "二つ目"]
    assert by_key[key].requests[0].at == now - timedelta(hours=2)
    assert [r.text for r in by_key[doberman].requests] == ["自分の発言"]
    assert all("応答" not in r.text for t in found.transcripts for r in t.requests)
    excluded = conversation_folders.read_requests(project, exclude=("doberman",))
    assert [t.key for t in excluded.transcripts] == [key]


def test_read_requests_prefers_the_displayed_prompt(tmp_path):
    """添付のパスの塊を除いた ``display_prompt`` があれば、それを発言にする。"""
    project = _project(tmp_path)
    key = husky_requests(project, [(datetime.now(), "元の発言")])
    (turn,) = (project / ".doggies/chat/husky/turns").iterdir()
    value = json.loads(turn.read_text(encoding="utf-8"))
    turn.write_text(
        json.dumps(value | {"prompt": "パスの塊\n元の発言", "display_prompt": "元の発言"}), encoding="utf-8"
    )
    (transcript,) = conversation_folders.read_requests(project).transcripts
    assert transcript.key == key and [r.text for r in transcript.requests] == ["元の発言"]


def test_read_requests_skips_broken_turns_and_records_and_counts_them(tmp_path):
    project = _project(tmp_path)
    now = datetime.now()
    kept = husky_requests(project, [(now - timedelta(hours=2), "残る"), (now - timedelta(hours=1), "壊す")])
    deleting = husky_requests(project, [(now, "消している途中")])
    broken = husky_requests(project, [(now, "記録が壊れた")])
    for turn in (project / ".doggies/chat/husky/turns").iterdir():
        if "壊す" in turn.read_text(encoding="utf-8"):
            turn.write_text("{", encoding="utf-8")
    records = project / ".doggies/chat/husky/sessions"
    record = records / f"{deleting}.json"
    record.write_text(json.dumps(json.loads(record.read_text(encoding="utf-8")) | {"deleting": True}), encoding="utf-8")
    (records / f"{broken}.json").write_text("{", encoding="utf-8")
    found = conversation_folders.read_requests(project)
    assert [(t.key, [r.text for r in t.requests]) for t in found.transcripts] == [(kept, ["残る"])]
    assert (found.skipped_records, found.skipped_turns) == (2, 1)


def test_record_globs_name_only_the_kinds_asked_for():
    globs = conversation_folders.record_globs(exclude=("doberman",))
    assert globs == (".doggies/chat/husky/sessions/*", ".doggies/chat/husky/turns/*")
    assert len(conversation_folders.record_globs()) == 2 * len(conversation_folders.kinds())
