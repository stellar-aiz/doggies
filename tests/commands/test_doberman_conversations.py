"""Conversation deletion never affects another chat or business artifacts."""

from pathlib import Path
import pytest
from doggies.commands.doberman import conversations, journal, records
from doggies.commands.doberman.chat_lock import acquire_chat_lock, SessionLockError

from tests.link_fixtures import make_symlink


def seed(project: Path, key: str, turn: str) -> None:
    records.write(project, dict(version=1, session_key=key, backend="claude", session_id="sid", sent=True))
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
    assert conversations.delete(tmp_path, a) == 1
    assert conversations.delete(tmp_path, a) == 0
    assert records.read(tmp_path, a) is None
    assert records.read(tmp_path, b) is not None
    assert business.read_text() == "business"
    assert len(journal.list_turns(tmp_path)["conversations"]) == 1


def test_running_conversation_cannot_be_deleted(tmp_path):
    key = "sk1-" + "a" * 32
    seed(tmp_path, key, "tk1-" + "a" * 32)
    with acquire_chat_lock(tmp_path, key):
        with pytest.raises(SessionLockError):
            conversations.delete(tmp_path, key)
    assert records.read(tmp_path, key) is not None


def test_symlink_metadata_cannot_delete_outside_target(tmp_path):
    key = "sk1-" + "a" * 32
    seed(tmp_path, key, "tk1-" + "a" * 32)
    outside = tmp_path / "business.json"
    outside.write_text("do not delete")
    target = tmp_path / records.SESSIONS_RELDIR / f"{key}.json"
    target.unlink()
    make_symlink(target, outside)
    with pytest.raises(OSError):
        conversations.delete(tmp_path, key)
    assert outside.read_text() == "do not delete"
