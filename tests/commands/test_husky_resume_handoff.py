import uuid

import pytest

from doggies.commands.husky import journal, resume_journal
from doggies.commands.husky.chat_delete import delete_chat
from doggies.services.llm.backend import claude_resume, codex_resume


@pytest.mark.parametrize(
    ("backend", "variable", "location"),
    [
        ("claude", "CLAUDE_CONFIG_DIR", "projects/project/{id}.jsonl"),
        ("codex", "CODEX_HOME", "sessions/2026/01/01/rollout-{id}.jsonl"),
    ],
)
def test_handoff_preserves_context_and_does_not_copy_credentials(tmp_path, monkeypatch, backend, variable, location):
    project = tmp_path / "project"
    project.mkdir()
    source, destination = tmp_path / "source", tmp_path / "destination"
    sid, key, turn = str(uuid.uuid4()), journal.new_chat_key(), journal.new_turn_key()
    transcript = source / location.format(id=sid)
    transcript.parent.mkdir(parents=True)
    transcript.write_text("first turn\n", encoding="utf-8")
    (source / "auth.json").write_text("secret", encoding="utf-8")
    monkeypatch.setenv(variable, str(source))
    node = resume_journal.capture(project, key, turn, backend, sid, None)
    assert node is not None
    monkeypatch.setenv(variable, str(destination))
    assert resume_journal.restore(project, key, backend, sid) == node
    assert (destination / transcript.relative_to(source)).read_text(encoding="utf-8") == "first turn\n"
    assert not (destination / "auth.json").exists()
    assert "secret" not in next((project / resume_journal.RELDIR).glob("*.json")).read_text(encoding="utf-8")


def test_offline_concurrent_updates_remain_and_block_resume(tmp_path, monkeypatch):
    source = tmp_path / "provider"
    source.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(source))
    project = tmp_path / "project"
    project.mkdir()
    sid, key = str(uuid.uuid4()), journal.new_chat_key()
    transcript = source / "projects" / "p" / f"{sid}.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("root\n", encoding="utf-8")
    parent = resume_journal.capture(project, key, journal.new_turn_key(), "claude", sid, None)
    transcript.write_text("root\nbranch a\n", encoding="utf-8")
    resume_journal.capture(project, key, journal.new_turn_key(), "claude", sid, parent)
    transcript.write_text("root\nbranch b\n", encoding="utf-8")
    resume_journal.capture(project, key, journal.new_turn_key(), "claude", sid, parent)
    assert len(list((project / resume_journal.RELDIR).glob("*.json"))) == 3
    with pytest.raises(ValueError, match="resume_snapshot_conflict"):
        resume_journal.restore(project, key, "claude", sid)


def test_local_divergence_is_not_overwritten(tmp_path, monkeypatch):
    root = tmp_path / "provider"
    monkeypatch.setenv("CODEX_HOME", str(root))
    sid = str(uuid.uuid4())
    file = root / "sessions" / "rollout-123-" / f"rollout-{sid}.jsonl"
    file.parent.mkdir(parents=True)
    file.write_text("local branch", encoding="utf-8")
    payload = {"path": f"sessions/rollout-{sid}.jsonl", "content": "b3RoZXIgYnJhbmNo"}
    with pytest.raises(ValueError, match="provider_transcript_conflict"):
        codex_resume.restore(sid, payload)
    assert file.read_text(encoding="utf-8") == "local branch"


def test_untrusted_path_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    sid = str(uuid.uuid4())
    with pytest.raises(ValueError, match="unsafe_provider_transcript_path"):
        claude_resume.restore(sid, {"path": f"projects/../../{sid}.jsonl", "content": "eA=="})


def test_deleting_conversation_deletes_only_its_resume_history(tmp_path, monkeypatch):
    from doggies.commands.husky import chat_delete

    monkeypatch.setattr(chat_delete.confinement, "conversation_session_tmp", lambda _id: None)
    home = tmp_path / "provider"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    sid, key, other = str(uuid.uuid4()), journal.new_chat_key(), journal.new_chat_key()
    file = home / "projects" / "p" / f"{sid}.jsonl"
    file.parent.mkdir(parents=True)
    file.write_text("turn\n", encoding="utf-8")
    journal.write_chat_record(tmp_path, chat_key=key, session_id=sid, title=None, backend="claude")
    resume_journal.capture(tmp_path, key, journal.new_turn_key(), "claude", sid, None)
    resume_journal.capture(tmp_path, other, journal.new_turn_key(), "claude", sid, None)
    delete_chat(tmp_path, key)
    assert not list((tmp_path / resume_journal.RELDIR).glob(f"{key}-*.json"))
    assert len(list((tmp_path / resume_journal.RELDIR).glob(f"{other}-*.json"))) == 1


def test_doctor_reports_snapshot_failure_without_contents():
    from doggies.commands.husky.doctor import _inspect_records

    events = [
        {
            "event": "resource",
            "payload": {
                "reason": "resume_snapshot_restore_failed",
                "session_key": journal.new_chat_key(),
                "error_type": "ValueError",
                "content": "secret",
            },
        }
    ]
    result = _inspect_records(events)
    assert result[0]["reason"] == "resume_snapshot_restore_failed"
    assert "secret" not in str(result)


def test_missing_parent_blocks_partially_synced_history(tmp_path):
    key, sid, turn = journal.new_chat_key(), str(uuid.uuid4()), journal.new_turn_key()
    journal.publish_document(
        tmp_path,
        resume_journal.RELDIR,
        f"{key}-{turn}.json",
        {
            "key": key,
            "turn": turn,
            "backend": "claude",
            "session_id": sid,
            "parent": "a" * 64,
            "payload": {"path": "projects/p/a", "content": ""},
        },
        exclusive=True,
    )
    with pytest.raises(ValueError, match="resume_snapshot_incomplete"):
        resume_journal.head(tmp_path, key, "claude", sid)
