"""Doberman の会話の削除の入口（Issue #412）。対象の会話だけを消し、ほかの会話・業務のファイルには触れない。"""

from pathlib import Path

from doggies.commands import conversation_history, saved_conversations
from doggies.commands.doberman import conversations
from doggies.services.runlog import RunLog

from tests.commands.conversation_folder_fixtures import save_turn
from tests.link_fixtures import make_symlink


def seed(project: Path, key: str) -> None:
    conversation_history.write_record(
        project, "doberman", key, {"title": None, "backend": "claude", "session_id": "sid", "client_id": None}
    )
    save_turn(project, "doberman", key, prompt="request", reply="answer")


def delete(project: Path, key: str) -> None:
    conversations.run_delete(str(project), key, json_output=False)


def test_delete_only_target_and_is_retryable(tmp_path):
    a, b = "sk1-" + "a" * 32, "sk1-" + "b" * 32
    seed(tmp_path, a)
    seed(tmp_path, b)
    business = tmp_path / "0_KeyContext/charter.md"
    business.parent.mkdir()
    business.write_text("business")
    delete(tmp_path, a)
    delete(tmp_path, a)
    assert conversation_history.read_record(tmp_path, "doberman", a) is None
    assert conversation_history.read_record(tmp_path, "doberman", b) is not None
    assert business.read_text() == "business"
    assert conversation_history.read_turns(tmp_path, "doberman", a) == ([], False)
    assert len(conversation_history.read_turns(tmp_path, "doberman", b)[0]) == 1
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="list-chats") as log:
        assert [c["chat_key"] for c in saved_conversations.list_chats(log, tmp_path, "doberman")] == [b]


def test_a_broken_history_can_still_be_deleted(tmp_path):
    """Issue #384: 壊れた・途中で切れた履歴でも、中身を読まずにその会話のファイルだけを消せる。"""
    a = "sk1-" + "a" * 32
    seed(tmp_path, a)
    path = tmp_path / conversation_history.history_reldir("doberman") / f"{a}.jsonl"
    path.write_bytes(b"broken\n{")
    delete(tmp_path, a)
    assert not path.exists() and conversation_history.read_record(tmp_path, "doberman", a) is None


def test_symlink_metadata_cannot_delete_outside_target(tmp_path):
    """記録の場所に置かれたリンクは、リンクだけを外し、リンク先のファイルは消さない。"""
    key = "sk1-" + "a" * 32
    seed(tmp_path, key)
    outside = tmp_path / "business.json"
    outside.write_text("do not delete")
    target = tmp_path / conversation_history.record_reldir("doberman") / f"{key}.json"
    target.unlink()
    make_symlink(target, outside)
    delete(tmp_path, key)
    assert not target.is_symlink() and not target.exists()
    assert outside.read_text() == "do not delete"
