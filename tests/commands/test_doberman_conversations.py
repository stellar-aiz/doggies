"""Conversation deletion never affects another chat or business artifacts."""

from pathlib import Path
import pytest
from doggies.commands import conversation_history
from doggies.commands.doberman import conversations, journal
from doggies.commands.session_lock import acquire_session_lock, SessionLockError

from tests.link_fixtures import make_symlink


def seed(project: Path, key: str, turn: str) -> None:
    conversation_history.write_record(
        project, "doberman", key, {"title": None, "backend": "claude", "session_id": "sid", "client_id": None}
    )
    journal.write_turn(
        project, turn, dict(at=journal.now(), author="tester", prompt="request", session_key=key), "answer"
    )


def test_delete_only_target_and_is_retryable(tmp_path):
    a, b = "sk1-" + "a" * 32, "sk1-" + "b" * 32
    seed(tmp_path, a, "tk1-" + "a" * 32)
    seed(tmp_path, b, "tk1-" + "b" * 32)
    business = tmp_path / "0_KeyContext/charter.md"
    business.parent.mkdir()
    business.write_text("business")
    conversations.delete(tmp_path, a)
    conversations.delete(tmp_path, a)
    assert conversation_history.read_record(tmp_path, "doberman", a) is None
    assert conversation_history.read_record(tmp_path, "doberman", b) is not None
    assert business.read_text() == "business"
    assert not journal.has_history(tmp_path, a) and len(journal.turns_of(tmp_path, b)) == 1
    assert [c["chat_key"] for c in journal.list_chats(tmp_path)["conversations"]] == [b]


def test_a_broken_history_can_still_be_deleted(tmp_path):
    """Issue #384: 壊れた・途中で切れた履歴でも、中身を読まずにその会話のファイルだけを消せる。"""
    a = "sk1-" + "a" * 32
    seed(tmp_path, a, "tk1-" + "a" * 32)
    path = tmp_path / journal.HISTORY_RELDIR / f"{a}.jsonl"
    path.write_bytes(b"broken\n{")
    conversations.delete(tmp_path, a)
    assert not path.exists() and conversation_history.read_record(tmp_path, "doberman", a) is None


def test_running_conversation_cannot_be_deleted(tmp_path):
    key = "sk1-" + "a" * 32
    seed(tmp_path, key, "tk1-" + "a" * 32)
    with acquire_session_lock(tmp_path, key, dog="doberman"):
        with pytest.raises(SessionLockError):
            conversations.delete(tmp_path, key)
    assert conversation_history.read_record(tmp_path, "doberman", key) is not None


def test_symlink_metadata_cannot_delete_outside_target(tmp_path):
    key = "sk1-" + "a" * 32
    seed(tmp_path, key, "tk1-" + "a" * 32)
    outside = tmp_path / "business.json"
    outside.write_text("do not delete")
    target = tmp_path / conversation_history.record_reldir("doberman") / f"{key}.json"
    target.unlink()
    make_symlink(target, outside)
    with pytest.raises(OSError):
        conversations.delete(tmp_path, key)
    assert outside.read_text() == "do not delete"
