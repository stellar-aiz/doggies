"""ドーベルマンの会話記録（#2591）。"""

from __future__ import annotations

import json

import pytest
from click.testing import CliRunner

from doggies.commands.doberman import journal
from doggies.cli import cli


def _turn(project, run_id, *, prompt="依頼", reply="応答"):
    fields = {"at": "2026-10-20T10:00:00+09:00", "author": "me", "session_id": "s1", "session_key": "sk1-" + "c" * 32}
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


def test_list_turns_groups_by_chat_key_and_skips_legacy_records(tmp_path):
    """#180 AC-3: 旧形式（session_key 無し）は一覧に出さず結合もしない。元ファイルは変えず、外した件数を残す。"""

    def save(run_id, at, author, key, prompt, reply, changed, session="s1", resume=None):
        fields = {"at": at, "author": author, "session_id": session, "resume_session_id": resume, "prompt": prompt}
        fields |= {"key_context_changed": changed, "memory_changed": False}
        if key:
            fields["session_key"] = key
        return journal.write_turn(tmp_path, run_id, fields, reply)

    key, other = "sk1-" + "a" * 32, "sk1-" + "b" * 32
    save("a1", "2026-10-20T10:00:00+09:00", "alice", key, "最初\nの依頼", "---\n応答", True)
    save("a2", "2026-10-20T11:00:00+09:00", "alice", key, "続き", "二回目", False, session="s2", resume="s1")
    save("a3", "2026-10-20T12:00:00+09:00", "bob", other, "別の会話", "別応答", None)
    # 旧形式は provider ID が現行の会話と同じでも結合しない。
    legacy = [
        save("l1", "2026-10-20T09:00:00+09:00", "alice", None, "旧", "旧応答", None),
        save("l2", "2026-10-20T13:00:00+09:00", "alice", None, "旧続き", "旧応答2", None, session="s3", resume="s1"),
    ]
    before = [path.read_bytes() for path in legacy]
    result = CliRunner().invoke(cli, ["doberman", "list-chats", "--json", "--", str(tmp_path)])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)["payload"]
    assert payload["legacy_skipped"] == 2 and payload["invalid"] == []
    assert [c["id"] for c in payload["conversations"]] == [other, key]
    alice = payload["conversations"][1]
    assert alice["chat_key"] == key and alice["title"] == journal.UNTITLED_CHAT
    assert [turn["run_id"] for turn in alice["turns"]] == ["a1", "a2"]
    assert alice["turns"][0]["reply"] == "---\n応答"
    assert [turn["key_context_changed"] for turn in alice["turns"]] == [True, False]
    # 再開情報（会話記録）の欠損は旧形式扱いせず、現行の会話として理由つきで出す。
    assert alice["resumable"] is False and alice["resume_reason"] == "chat_record_missing"
    assert [path.read_bytes() for path in legacy] == before
    doctor = CliRunner().invoke(cli, ["doctor", "doberman", str(tmp_path), "--json"])
    listed = next(run for run in json.loads(doctor.output)["runs"] if run["run_kind"] == "list-chats")
    assert next(e for e in listed["events"] if e["event"] == "journal_listed")["legacy_skipped"] == 2


@pytest.mark.parametrize(
    ("prompt", "title"),
    [
        ("  最初の\n依頼  ", "最初の\n依頼"),
        ("あ" * 121, "あ" * 120 + "…"),
        ("あ" * 120, "あ" * 120),
        ("依頼\n\n対象パス:\n- 2_Data/a.md", "依頼"),
        (
            "添付資料の内容を確認してください。\n\n対象パス:\n- 2_Data/ChatAttachments/x/a.pdf\n\n"
            "添付ファイルを読んでから回答してください。読めない場合は理由を示してください。",
            "添付資料の内容を確認してください。",
        ),
        # desktop の splitAttachmentPrompt と同じく、形の違う添付欄は依頼文として扱う。
        ("依頼\n\n対象パス:\n- a.md\n", "依頼\n\n対象パス:\n- a.md"),
    ],
)
def test_chat_title_from_prompt(prompt, title):
    """#180 AC-4: 題名は依頼の表示文の先頭 120 文字。添付用の内部指示は含めない。Husky と同じ規則（#174）。"""
    from doggies.commands.husky.journal import chat_title_from_prompt as husky_title

    assert journal.chat_title_from_prompt(prompt) == title
    # 犬どうしは import しないので規則を複製している。ずれたらここで気付く。
    # 添付欄の末尾改行の扱いだけは desktop に合わせる。
    if not prompt.endswith("- a.md\n"):
        assert husky_title(prompt) == title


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
