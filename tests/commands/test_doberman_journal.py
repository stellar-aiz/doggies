"""ドーベルマンの会話記録（#2591）。"""

from __future__ import annotations

import json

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


def test_list_chats_groups_by_chat_key_and_skips_legacy_records(tmp_path):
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
    # 一覧は本文を含まない（#183）。開始は先頭ターン、at は最終ターンの記録日時。
    assert "turns" not in alice and alice["turn_count"] == 2
    assert (alice["started_at"], alice["at"]) == ("2026-10-20T10:00:00+09:00", "2026-10-20T11:00:00+09:00")
    # 再開情報（会話記録）の欠損は旧形式扱いせず、現行の会話として理由つきで出す。
    assert alice["resumable"] is False and alice["resume_reason"] == "chat_record_missing"
    turns = CliRunner().invoke(cli, ["doberman", "chat-turns", "--chat-key", key, "--json", "--", str(tmp_path)])
    assert turns.exit_code == 0, turns.output
    body = json.loads(turns.output)
    assert body["event"] == "saved_turns_listed"
    listed_turns = body["payload"]["turns"]
    assert [turn["run_id"] for turn in listed_turns] == ["a1", "a2"]
    assert listed_turns[0]["reply"] == "---\n応答"
    assert [turn["key_context_changed"] for turn in listed_turns] == [True, False]
    assert [path.read_bytes() for path in legacy] == before
    doctor = CliRunner().invoke(cli, ["doctor", "doberman", str(tmp_path), "--json"])
    listed = next(run for run in json.loads(doctor.output)["runs"] if run["run_kind"] == "list-chats")
    assert next(e for e in listed["events"] if e["event"] == "journal_listed")["legacy_skipped"] == 2


def test_list_chats_keeps_valid_records_when_one_is_broken(tmp_path):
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


def _write(project, run_id, key, at="2026-10-20T10:00:00+09:00", reply="応答"):
    fields = {"at": at, "author": "me", "session_id": "s1", "session_key": key, "prompt": "依頼"}
    return journal.write_turn(project, run_id, fields, reply)


def _count_reads(monkeypatch):
    reads = []
    original = journal._read_turn
    monkeypatch.setattr(journal, "_read_turn", lambda path, project: reads.append(path.name) or original(path, project))
    return reads


def test_list_reads_no_turn_after_index_is_built(tmp_path, monkeypatch):
    """#183 AC-1: 初回で索引を作り、変更が無ければ本文を読まない。追加分だけ読み、消えた分は落とす。"""
    a, b = "sk1-" + "a" * 32, "sk1-" + "b" * 32
    for index in range(3):
        _write(tmp_path, f"a{index}", a, at=f"2026-10-2{index}T10:00:00+09:00")
    _write(tmp_path, "b0", b)
    reads = _count_reads(monkeypatch)
    first = journal.list_chats(tmp_path)
    assert first["index"]["index_mode"] == "initial" and len(reads) == 4
    reads.clear()
    second = journal.list_chats(tmp_path)
    assert reads == [] and second["index"] == {**second["index"], "index_mode": "incremental", "read": 0}
    assert [c["conversations"] for c in (first, second)][0] == second["conversations"]
    assert "prompt" not in (tmp_path / journal.CHAT_RELDIR / journal.INDEX_NAME).read_text(encoding="utf-8")
    _write(tmp_path, "a9", a, at="2026-11-01T10:00:00+09:00")
    (tmp_path / journal.TURNS_RELDIR / "b0.md").unlink()
    third = journal.list_chats(tmp_path)
    assert reads == ["a9.md"] and third["index"]["dropped"] == 1
    [conversation] = third["conversations"]
    assert (conversation["turn_count"], conversation["started_at"], conversation["at"]) == (
        4,
        "2026-10-20T10:00:00+09:00",
        "2026-11-01T10:00:00+09:00",
    )


def test_broken_index_is_rebuilt_from_turns(tmp_path):
    """#183 AC-5: 索引の欠損・破損は原本から作り直し、結果は原本と一致する。"""
    key = "sk1-" + "a" * 32
    _write(tmp_path, "a0", key)
    expected = journal.list_chats(tmp_path)["conversations"]
    index = tmp_path / journal.CHAT_RELDIR / journal.INDEX_NAME
    for broken in ("{", '{"version": 1, "turns": {"a0.md": {"chat_key": "x", "at": "now", "author": null}}}'):
        index.write_text(broken, encoding="utf-8")
        result = journal.list_chats(tmp_path)
        assert result["index"]["index_mode"] == "rebuild" and result["conversations"] == expected
    index.unlink()
    assert journal.list_chats(tmp_path)["conversations"] == expected


def test_chat_turns_reads_only_the_target(tmp_path, monkeypatch):
    """#183 AC-4: 選んだ会話の本文だけを読み、所属は原本で確かめる。"""
    a, b = "sk1-" + "a" * 32, "sk1-" + "b" * 32
    _write(tmp_path, "a0", a, reply="A")
    _write(tmp_path, "b0", b, reply="B")
    _write(tmp_path, "b1", b, at="2026-10-21T10:00:00+09:00", reply="B2")
    journal.list_chats(tmp_path)
    reads = _count_reads(monkeypatch)
    result = journal.chat_turns(tmp_path, b)
    assert sorted(reads) == ["b0.md", "b1.md"]
    assert [turn["reply"] for turn in result["turns"]] == ["B", "B2"]
    # 索引が別会話に誤って割り当てても、原本の所属と合わないターンは返さない。
    index = tmp_path / journal.CHAT_RELDIR / journal.INDEX_NAME
    data = json.loads(index.read_text(encoding="utf-8"))
    data["turns"]["a0.md"]["chat_key"] = b
    index.write_text(json.dumps(data), encoding="utf-8")
    result = journal.chat_turns(tmp_path, b)
    assert [turn["run_id"] for turn in result["turns"]] == ["b0", "b1"] and result["index"]["mismatched"] == 1


def test_chat_turns_doctor_reports_index_state(tmp_path):
    key = "sk1-" + "a" * 32
    _write(tmp_path, "a0", key)
    result = CliRunner().invoke(cli, ["doberman", "chat-turns", "--chat-key", key, "--json", "--", str(tmp_path)])
    assert result.exit_code == 0, result.output
    doctor = CliRunner().invoke(cli, ["doctor", "doberman", str(tmp_path), "--json"])
    run = next(run for run in json.loads(doctor.output)["runs"] if run["run_kind"] == "chat-turns")
    ready = next(e for e in run["events"] if e["event"] == "journal_index_ready")
    assert (ready["mode"], ready["read"]) == ("initial", 1)
    read = next(e for e in run["events"] if e["event"] == "chat_turns_read")
    assert (read["turns"], read["target_unreadable"], read["complete"]) == (1, 0, True)


def _corrupt(project, name):
    (project / journal.TURNS_RELDIR / f"{name}.md").write_text("壊れた記録", encoding="utf-8")


def test_chat_turns_is_incomplete_when_a_target_turn_becomes_unreadable(tmp_path):
    """#183 レビュー: 一覧の後で対象の最新ターンが読めなくなったら、読めた本文は返しつつ欠けを知らせる。"""
    a = "sk1-" + "a" * 32
    _write(tmp_path, "a0", a, reply="A")
    _write(tmp_path, "a1", a, at="2026-10-21T10:00:00+09:00", reply="A2")
    journal.list_chats(tmp_path)
    original = (tmp_path / journal.TURNS_RELDIR / "a1.md").read_text(encoding="utf-8")
    _corrupt(tmp_path, "a1")
    result = journal.chat_turns(tmp_path, a)
    assert [turn["reply"] for turn in result["turns"]] == ["A"]
    assert result["complete"] is False and result["index"]["target_unreadable"] == 1
    # 直れば再試行で欠けなく返る。
    (tmp_path / journal.TURNS_RELDIR / "a1.md").write_text(original, encoding="utf-8")
    result = journal.chat_turns(tmp_path, a)
    assert [turn["reply"] for turn in result["turns"]] == ["A", "A2"] and result["complete"] is True


def test_chat_turns_is_incomplete_when_a_target_turn_belongs_elsewhere(tmp_path):
    a, b = "sk1-" + "a" * 32, "sk1-" + "b" * 32
    _write(tmp_path, "a0", a)
    _write(tmp_path, "b0", b)
    journal.list_chats(tmp_path)
    index = tmp_path / journal.CHAT_RELDIR / journal.INDEX_NAME
    data = json.loads(index.read_text(encoding="utf-8"))
    data["turns"]["b0.md"]["chat_key"] = a
    index.write_text(json.dumps(data), encoding="utf-8")
    result = journal.chat_turns(tmp_path, a)
    assert [turn["run_id"] for turn in result["turns"]] == ["a0"]
    assert result["complete"] is False and result["index"]["mismatched"] == 1


def test_chat_turns_stays_complete_when_only_another_conversation_is_damaged(tmp_path):
    """別の会話の破損（索引の更新で見つかったものを含む）は、対象の取得を欠けにしない。"""
    a, b = "sk1-" + "a" * 32, "sk1-" + "b" * 32
    _write(tmp_path, "a0", a)
    _write(tmp_path, "b0", b)
    journal.list_chats(tmp_path)
    _corrupt(tmp_path, "b0")
    _write(tmp_path, "b1", b, at="2026-10-21T10:00:00+09:00")
    _corrupt(tmp_path, "b1")
    result = journal.chat_turns(tmp_path, a)
    assert [turn["run_id"] for turn in result["turns"]] == ["a0"] and result["complete"] is True
    assert [item["file"] for item in result["invalid"]] == ["b1.md"]
