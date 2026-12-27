"""保存済みの会話の一覧・本文・削除（両犬共通、Issue #412）。両犬で同じ CLI と同じ形を返すことを固定する。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from click.testing import CliRunner

from doggies.services.runlog_paths import project_logs
from doggies.cli import cli
from doggies.commands import conversation_folders, conversation_history
from doggies.commands.doberman import context_proposals
from doggies.commands.session_lock import acquire_session_lock
from doggies.services.runlog import RunLog
from tests.commands.conversation_folder_fixtures import RECORD, exists, isolate_temp, make_folder, save_turn

DOGS = ("husky", "doberman")
NOW = datetime(2026, 12, 1, 9, 0)


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    return project.resolve()


def _conversation(project: Path, dog: str, *ats: datetime, title: str | None = None, **fields: Any) -> str:
    key = f"sk1-{uuid4().hex}"
    conversation_history.write_record(project, dog, key, {**RECORD, "title": title})
    for at in ats:
        save_turn(project, dog, key, at=at, **fields)
    return key


def _invoke(dog: str, verb: str, project: Path, *args: str) -> tuple[int, dict]:
    result = CliRunner().invoke(cli, [dog, verb, *args, "--json", "--", str(project)])
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return result.exit_code, lines[-1] if lines else {}


def _events(project: Path, dog: str, run_kind: str) -> list[dict]:
    (run,) = sorted((project_logs(project) / dog).glob(f"*-{run_kind}*"))
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("dog", DOGS)
def test_lists_only_conversations_with_turns_newest_update_first(tmp_path, dog):
    """発言の無い会話は出さず、最後の発言の新しい順。項目は両犬で同じで、本文と再開可否は持たない。"""
    project = _project(tmp_path)
    old = _conversation(project, dog, NOW - timedelta(days=9), NOW - timedelta(days=1), title="古く始めた")
    new = _conversation(project, dog, NOW - timedelta(days=2), title=None)
    _conversation(project, dog)  # 発言なし（記録だけ）
    code, event = _invoke(dog, "list-chats", project)
    assert code == 0 and event["event"] == "chats_listed"
    chats = event["payload"]["chats"]
    assert [c["chat_key"] for c in chats] == [old, new]  # 古く始めても、後で発言した会話が先
    assert set(chats[0]) == {"chat_key", "title", "backend", "updated_at", "last_run_id", "error"}
    first = conversation_history.read_turns(project, dog, old)[0][-1]
    assert chats[0] == {
        "chat_key": old,
        "title": "古く始めた",
        "backend": "claude",
        "updated_at": first["at"],
        "last_run_id": first["run_id"],
        "error": None,
    }
    assert chats[1]["title"] is None  # 題名の無い会話の表示名は画面が決める


@pytest.mark.parametrize("dog", DOGS)
def test_an_unreadable_conversation_is_listed_alone_with_its_reason(tmp_path, dog):
    """1 つの会話の履歴・記録が読めなくても、その会話だけを理由つきで出し、ほかの会話は一覧・本文とも使える。"""
    project = _project(tmp_path)
    good = _conversation(project, dog, NOW)
    broken_history = _conversation(project, dog, NOW)
    path = project / conversation_history.history_reldir(dog) / f"{broken_history}.jsonl"
    path.write_bytes(b"not json\n" + path.read_bytes())
    broken_record = _conversation(project, dog, NOW - timedelta(days=1))
    (project / conversation_history.record_reldir(dog) / f"{broken_record}.json").write_text("{")
    code, event = _invoke(dog, "list-chats", project)
    assert code == 0
    rows = {c["chat_key"]: c for c in event["payload"]["chats"]}
    assert rows[good]["error"] is None
    assert rows[broken_history]["error"] == "history_unreadable" and rows[broken_history]["updated_at"] is None
    assert rows[broken_record]["error"] == "chat_record_unreadable" and rows[broken_record]["updated_at"] is not None
    assert event["payload"]["chats"][-1]["chat_key"] == broken_history  # 日時の無い会話は最後
    assert _invoke(dog, "chat-turns", project, "--chat-key", good)[0] == 0
    code, error = _invoke(dog, "chat-turns", project, "--chat-key", broken_history)
    assert code == 1 and error["event"] == "error"
    events = {e["event"]: e["payload"] for e in _events(project, dog, "list-chats")}
    assert events["chats_listed"] == {"conversations": 3, "unreadable": 2}


@pytest.mark.parametrize("dog", DOGS)
def test_turns_return_only_the_fields_the_screen_uses(tmp_path, dog):
    """本文は共通の項目とその犬が書く項目だけを返す。以前の版が書いた記録者などは返さない。"""
    project = _project(tmp_path)
    extras = {"husky": {"stop_reason": "max_turns"}, "doberman": {"key_context_changed": True, "memory_changed": None}}
    key = _conversation(project, dog, NOW, outcome="stopped", author="someone", session_id="old", **extras[dog])
    code, event = _invoke(dog, "chat-turns", project, "--chat-key", key)
    assert code == 0 and event["event"] == "chat_turns_listed"
    (turn,) = event["payload"]["turns"]
    assert set(turn) == {"run_id", "at", "outcome", "prompt", "reply", *extras[dog]}
    assert event["payload"]["chat_key"] == key and event["payload"]["complete"] is True


@pytest.mark.parametrize("dog", DOGS)
def test_a_torn_tail_returns_the_readable_turns_as_incomplete(tmp_path, dog):
    project = _project(tmp_path)
    key = _conversation(project, dog, NOW)
    with (project / conversation_history.history_reldir(dog) / f"{key}.jsonl").open("ab") as stream:
        stream.write(b'{"run_id": "tk1-')
    code, event = _invoke(dog, "chat-turns", project, "--chat-key", key)
    assert code == 0 and len(event["payload"]["turns"]) == 1 and event["payload"]["complete"] is False
    read = next(e for e in _events(project, dog, "chat-turns") if e["event"] == "chat_turns_read")
    assert read["payload"] == {"chat_key": key, "turns": 1, "complete": False}


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.mark.parametrize("dog", DOGS)
def test_delete_removes_only_that_conversation_and_its_folder(tmp_path, monkeypatch, dog):
    """会話用フォルダ・履歴・記録だけを消す。成果物・他の会話（分岐元・先）・他の会話用フォルダ・RunLog・ロックは残す。"""
    isolate_temp(monkeypatch, tmp_path)
    project = _project(tmp_path)
    source = _conversation(project, dog, NOW)
    target = f"sk1-{uuid4().hex}"
    with acquire_session_lock(project, target, dog=dog):
        pass  # 消す会話のロックのファイルを作っておく
    with acquire_session_lock(project, source, dog=dog):
        pass
    with RunLog(cwd=project, dog=dog, run_kind="fork-chat") as log:
        conversation_history.fork(log, project, dog=dog, key=target, source=source, backend="claude", client=None)
    save_turn(project, dog, target, at=NOW)
    gone = make_folder(dog, project, target)
    kept = make_folder(dog, project, source)
    (project / "3_Work").mkdir()
    (project / "3_Work/成果物.md").write_text("成果物", encoding="utf-8")
    before = _tree(project)

    code, event = _invoke(dog, "delete-chat", project, "--chat-key", target)
    assert code == 0 and event == {**event, "event": "chat_deleted", "payload": {"chat_key": target}}
    assert not exists(gone) and exists(kept)
    after = _tree(project)
    removed = {name for name in before if name not in after}
    assert removed == {
        (conversation_history.history_reldir(dog) / f"{target}.jsonl").as_posix(),
        (conversation_history.record_reldir(dog) / f"{target}.json").as_posix(),
    }
    assert all(after[name] == data for name, data in before.items() if name in after)  # 残したものは変えない
    assert [c["chat_key"] for c in _invoke(dog, "list-chats", project)[1]["payload"]["chats"]] == [source]
    deleted = next(e for e in _events(project, dog, "delete-chat") if e["event"] == "chat_deleted")
    assert deleted["payload"]["chat_key"] == target and deleted["payload"]["folders"] == list(
        conversation_folders.project_forms(project)
    )
    # 消し終えた会話をもう一度消しても失敗しない（途中で止まった削除のやり直しと同じ操作）
    assert _invoke(dog, "delete-chat", project, "--chat-key", target)[0] == 0


@pytest.mark.parametrize("dog", DOGS)
def test_a_running_conversation_is_not_deleted(tmp_path, monkeypatch, dog):
    isolate_temp(monkeypatch, tmp_path)
    project = _project(tmp_path)
    key = _conversation(project, dog, NOW)
    folder = make_folder(dog, project, key)
    with acquire_session_lock(project, key, dog=dog):
        code, event = _invoke(dog, "delete-chat", project, "--chat-key", key)
    assert code == 1 and event["event"] == "error"
    assert exists(folder) and conversation_history.read_turns(project, dog, key)[0]
    failure = next(e for e in _events(project, dog, "delete-chat") if e["event"] == "error")
    assert failure["payload"]["kind"] == "SessionBusy"


def test_doberman_delete_also_forgets_the_tidy_conversation(tmp_path, monkeypatch):
    """Doberman は消した会話を基本文脈の整理の台帳から外す（Doberman の業務の記録）。"""
    isolate_temp(monkeypatch, tmp_path)
    project = _project(tmp_path)
    key = _conversation(project, "doberman", NOW)
    forgotten: list[str] = []
    monkeypatch.setattr(context_proposals, "forget_chat", lambda _project, chat_key: forgotten.append(chat_key))
    assert _invoke("doberman", "delete-chat", project, "--chat-key", key)[0] == 0
    assert forgotten == [key]


def test_husky_turns_add_whether_each_attachment_is_still_there(tmp_path):
    """Husky は依頼文の対象パスの欄から、取り込んだ添付と、いま案件内に無いかを足す（添付は保存しない）。"""
    project = _project(tmp_path)
    rel = "2_Data/ChatAttachments/11111111-2222-3333-4444-555555555555/図.png"
    (project / rel).parent.mkdir(parents=True)
    (project / rel).write_bytes(b"png")
    prompt = f"図の色を教えて\n\n対象パス:\n- {rel}\n- 3_Work/tree.md\n\n添付ファイルを読んでから回答してください。"
    key = _conversation(project, "husky", NOW, prompt=prompt)
    turn = _invoke("husky", "chat-turns", project, "--chat-key", key)[1]["payload"]["turns"][0]
    assert turn["prompt"] == prompt and turn["attachments"] == [{"rel_path": rel, "missing": False}]
    (project / rel).unlink()
    turn = _invoke("husky", "chat-turns", project, "--chat-key", key)[1]["payload"]["turns"][0]
    assert turn["attachments"] == [{"rel_path": rel, "missing": True}]
