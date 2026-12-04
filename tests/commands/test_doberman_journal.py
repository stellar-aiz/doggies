"""ドーベルマンの会話記録（#2591）。"""

from __future__ import annotations

import json
from click.testing import CliRunner

from doggies.commands.doberman import journal
from doggies.cli import cli


def _turn(project, run_id, *, prompt="依頼", reply="応答"):
    fields = {"at": "2026-10-20T10:00:00+09:00", "author": "me", "origin": "manual", "session_id": "s1"}
    return journal.write_turn(project, run_id, {**fields, "prompt": prompt}, reply)


def _read(path):
    """frontmatter（1 行 1 項目の JSON）と本文に分けて読む。"""
    head, reply = path.read_bytes().decode("utf-8").removeprefix("---\n").split("\n---\n", 1)
    record = {key: json.loads(value) for key, _, value in (line.partition(": ") for line in head.split("\n"))}
    return record, reply


def test_markdown_in_reply_and_prompt_round_trips(tmp_path):
    """AC-2: 応答の ``---`` や見出し、依頼の改行が書いたとおりに読み戻せる。"""
    reply = "---\n## 依頼\n本文\r\n---\n末尾"
    prompt = "1 行目\n---\n## 依頼"
    record, read_reply = _read(_turn(tmp_path, "20261020-100000-reframe", prompt=prompt, reply=reply))
    assert (record["run_id"], record["prompt"], read_reply) == ("20261020-100000-reframe", prompt, reply)


def test_existing_record_is_not_overwritten(tmp_path):
    """同じ run_id の記録は上書きしない（憲章 4）。"""
    path = _turn(tmp_path, "20261020-100000-reframe", reply="最初")
    try:
        _turn(tmp_path, "20261020-100000-reframe", reply="二度目")
    except FileExistsError:
        pass
    else:
        raise AssertionError("既存の記録を上書きした")
    assert _read(path)[1] == "最初"


def test_list_turns_groups_by_author_and_session_and_preserves_records(tmp_path):
    def save(run_id, at, author, session, resume, prompt, reply, changed):
        journal.write_turn(
            tmp_path,
            run_id,
            {
                "at": at,
                "author": author,
                "session_id": session,
                "resume_session_id": resume,
                "prompt": prompt,
                "key_context_changed": changed,
                "memory_changed": False,
            },
            reply,
        )

    save("a1", "2026-10-20T10:00:00+09:00", "alice", "s1", None, "最初\nの依頼", "---\n応答", True)
    save("a2", "2026-10-20T11:00:00+09:00", "alice", "s2", "s1", "続き", "二回目", False)
    save("a3", "2026-10-20T12:00:00+09:00", "alice", "s3", "s2", "確認", "三回目", None)
    save("b1", "2026-10-20T13:00:00+09:00", "bob", "s4", "s1", "別作者", "別応答", False)
    result = CliRunner().invoke(cli, ["doberman", "list-chats", "--json", "--", str(tmp_path)])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)["payload"]
    assert len(payload["conversations"]) == 2
    alice = payload["conversations"][1]
    assert alice["id"] == "a1"
    assert alice["title"] == "最初 の依頼"
    assert [turn["run_id"] for turn in alice["turns"]] == ["a1", "a2", "a3"]
    assert alice["turns"][0]["reply"] == "---\n応答"
    assert [turn["key_context_changed"] for turn in alice["turns"]] == [True, False, None]


def test_list_turns_keeps_valid_records_when_one_is_broken(tmp_path):
    _turn(tmp_path, "valid")
    (tmp_path / journal.TURNS_RELDIR / "broken.md").write_text("broken", encoding="utf-8")
    result = CliRunner().invoke(cli, ["doberman", "list-chats", "--json", "--", str(tmp_path)])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)["payload"]
    assert len(payload["conversations"]) == 1
    assert payload["invalid"] == [{"file": "broken.md", "reason": "missing_frontmatter"}]
    doctor = CliRunner().invoke(cli, ["doctor", "doberman", str(tmp_path), "--json"])
    report = json.loads(doctor.output)
    listed = next(run for run in report["runs"] if run["run_kind"] == "list-chats")
    assert "journal_unreadable" in listed["failures"]
    assert next(event for event in listed["events"] if event["event"] == "journal_listed")["invalid"] == 1
