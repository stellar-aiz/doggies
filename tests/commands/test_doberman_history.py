"""``0_KeyContext/history.md``（#3731）: もう有効でない経緯の置き場。``history`` の道具は read と追記だけ。"""

from __future__ import annotations

from pathlib import Path

import pytest

from doggies.commands.doberman import context_files, context_mcp
from doggies.commands.doberman.context_files import operate
from doggies.commands.doberman.context_mcp import DobermanTools
from doggies.commands.doberman.doctor import inspect_run
from doggies.commands.doberman.turn_context import _build_turn_prompt
from doggies.commands.husky.chat import _read_charter_context as husky_context
from doggies.commands.shepherd.prompt_context import read_charter_context as shepherd_context
from doggies.services import confinement
from doggies.services.runlog import RunLog

_HISTORY = Path("0_KeyContext/history.md")


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    (tmp_path / "0_KeyContext").mkdir()
    (tmp_path / "0_KeyContext/charter.md").write_text("# 目的\n- B を目指す\n", encoding="utf-8")
    return tmp_path


def _today(monkeypatch: pytest.MonkeyPatch, date: str) -> None:
    monkeypatch.setattr(context_files, "_today", lambda: date)


def _append(project: Path, text: str) -> dict:
    return DobermanTools(project).call("history", {"command": "append", "text": text})


def _read(project: Path) -> dict:
    return DobermanTools(project).call("history", {"command": "read"})


def test_ac1_append_puts_the_new_entry_first_with_a_date_and_keeps_the_old_bytes(project, monkeypatch):
    _today(monkeypatch, "2026-12-03")
    assert _append(project, "目的を A から B へ変更（20261203_1000_定例）") == {
        "ok": True,
        "path": "history.md",
        "changed": True,
    }
    first = (project / _HISTORY).read_bytes()
    _today(monkeypatch, "2026-12-04")
    assert _append(project, "フェーズ 1 を完了")["changed"] is True
    data = (project / _HISTORY).read_bytes()
    assert data.endswith(first)
    assert data.decode() == (
        "## 2026-12-04\n\nフェーズ 1 を完了\n\n## 2026-12-03\n\n目的を A から B へ変更（20261203_1000_定例）\n\n"
    )


def test_ac2_crlf_history_keeps_its_bytes_and_line_endings(project, monkeypatch):
    _today(monkeypatch, "2026-12-04")
    original = "## 2026-11-01\r\n\r\n手で書いた経緯\r\n".encode()
    (project / _HISTORY).write_bytes(original)
    assert _append(project, "1 行目\n2 行目")["ok"]
    data = (project / _HISTORY).read_bytes()
    assert data.endswith(original)
    assert data[: -len(original)] == "## 2026-12-04\r\n\r\n1 行目\r\n2 行目\r\n\r\n".encode()


def test_ac3_the_same_entry_twice_is_written_once(project, monkeypatch):
    _today(monkeypatch, "2026-12-04")
    assert _append(project, "スコープから C を外した")["changed"] is True
    assert _append(project, "別の経緯")["changed"] is True
    once = (project / _HISTORY).read_bytes()
    # 先頭の日付の範囲にあれば、2 件目の後ろでもやり直しとみなす
    assert _append(project, "スコープから C を外した") == {"ok": True, "path": "history.md", "changed": False}
    assert (project / _HISTORY).read_bytes() == once
    # 日付が変わってからのやり直しも、先頭の日付の項目と比べる
    _today(monkeypatch, "2026-12-05")
    assert _append(project, "別の経緯")["changed"] is False
    assert (project / _HISTORY).read_bytes() == once


def test_ac3_an_older_date_with_the_same_text_does_not_block_a_new_entry(project, monkeypatch):
    _today(monkeypatch, "2026-12-01")
    _append(project, "同じ文")
    _today(monkeypatch, "2026-12-04")
    _append(project, "間の経緯")
    assert _append(project, "同じ文")["changed"] is True  # 先頭の日付（12-04）の範囲には無い
    text = (project / _HISTORY).read_text(encoding="utf-8")
    assert text.count("同じ文") == 2


def test_ac4_context_file_does_not_take_history_and_history_has_no_write(project):
    (project / _HISTORY).write_text("## 2026-11-01\n\n経緯\n\n", encoding="utf-8")
    before = {name: (project / "0_KeyContext" / name).read_bytes() for name in ("charter.md", "history.md")}
    tools = DobermanTools(project)
    for command in ("read", "write"):
        args = {"command": command, "path": "history.md", "expected": "missing", "text": "x"}
        assert tools.call("context_file", args)["reason"] == "path_outside_context"
    assert "history.md" not in context_mcp.CONTEXT_SCHEMA["properties"]["path"]["enum"]
    assert "append" not in context_mcp.CONTEXT_SCHEMA["properties"]["command"]["enum"]
    for args in ({"command": "write", "text": "x"}, {"command": "append", "path": "charter.md", "text": "x"}):
        assert tools.call("history", args)["reason"] == "invalid_params"
    assert _read(project)["ok"] and tools.call("context_file", {"command": "read", "path": "charter.md"})["ok"]
    after = {name: (project / "0_KeyContext" / name).read_bytes() for name in before}
    assert after == before
    assert not (project / "0_KeyContext/stakeholders.md").exists()


@pytest.mark.parametrize("path", ["team.md", "../x.md", "0_KeyContext/history.md", "History.md", "/tmp/history.md"])
@pytest.mark.parametrize("command", ["read", "write"])
def test_ac5_other_paths_are_rejected_as_before(project, path, command):
    result = operate(project, command=command, path=path, expected="missing", text="x")
    assert result == {"ok": False, "reason": "path_outside_context"}


def test_ac5_history_does_not_take_a_path(project):
    result = DobermanTools(project).call("history", {"command": "append", "path": "../x.md", "text": "x"})
    assert result == {"ok": False, "reason": "invalid_params"}
    assert "path" not in context_mcp.HISTORY_SCHEMA["properties"]
    assert not (project / _HISTORY).exists()


def test_ac6_no_dog_prepends_history(project):
    (project / "0_KeyContext/stakeholders.md").write_text("- 山田: 決裁者\n", encoding="utf-8")
    (project / _HISTORY).write_text("## 2026-11-01\n\n経緯の本文XYZ\n\n", encoding="utf-8")
    prompts = {
        "doberman": _build_turn_prompt("依頼", project, None),
        "husky": husky_context(project),
        "shepherd": shepherd_context(project),
    }
    for dog, prompt in prompts.items():
        assert "B を目指す" in prompt, dog
        assert "経緯の本文XYZ" not in prompt and "history.md" not in prompt, dog
    # 字数の合計にも含めない
    assert "history.md" not in context_files.key_context_size(project)["files"]


def test_ac7_a_long_entry_is_rejected_without_change(project, monkeypatch):
    _today(monkeypatch, "2026-12-04")
    _append(project, "最初の経緯")
    before = (project / _HISTORY).read_bytes()
    for text in ("あ" * (context_files.ENTRY_LIMIT + 1), "a" * (4 * context_files.ENTRY_LIMIT + 1), " \n "):
        result = _append(project, text)
        assert not result["ok"] and result["reason"] in ("entry_too_long", "empty_entry")
    assert (project / _HISTORY).read_bytes() == before
    assert _append(project, "あ" * context_files.ENTRY_LIMIT)["ok"]


def test_ac7_reading_a_large_history_returns_the_head_and_says_there_is_more(project, monkeypatch):
    head = "## 2026-12-04\n\n新しい経緯\n\n"
    # 128KiB の境界が多バイト文字の途中に来るようにする
    (project / _HISTORY).write_bytes((head + "古" * 50_000).encode())
    result = _read(project)
    assert result["ok"] and result["truncated"] is True and result["note"]
    assert result["text"].startswith(head)
    assert len(result["text"].encode()) <= 128 * 1024
    small = operate(project, command="read", path="charter.md")
    assert "truncated" not in small
    # 大きい history.md にも追記はできる（既存は変えない）
    _today(monkeypatch, "2026-12-05")
    original = (project / _HISTORY).read_bytes()
    assert _append(project, "さらに新しい経緯")["ok"]
    assert (project / _HISTORY).read_bytes().endswith(original)


def test_missing_history_reads_as_empty(tmp_path):
    assert _read(tmp_path) == {
        "ok": True,
        "path": "history.md",
        "text": "",
        "truncated": False,
    }


def test_ac8_memory_cleanup_leaves_history_and_memory_cannot_target_it(project, monkeypatch):
    _today(monkeypatch, "2026-12-04")
    _append(project, "目的を A から B へ変更")
    before = (project / _HISTORY).read_bytes()
    tools = DobermanTools(project)
    written = tools.call(
        "memory", {"command": "write", "path": "goal.md", "expected": "missing", "text": "A の評価は売上で見る"}
    )
    assert written["ok"], written
    version = tools.call("memory", {"command": "read", "path": "goal.md"})["version"]
    deleted = tools.call("memory", {"command": "delete", "path": "goal.md", "expected": version, "intent": "expired"})
    assert deleted["ok"], deleted
    assert (project / _HISTORY).read_bytes() == before
    for path in ("../../0_KeyContext/history.md", "/0_KeyContext/history.md", "../history.md"):
        result = tools.call("memory", {"command": "write", "path": path, "expected": "missing", "text": "x"})
        assert not result["ok"], path
    assert (project / _HISTORY).read_bytes() == before


def test_ac9_runlog_keeps_append_and_rejection_and_doctor_reads_them(project, monkeypatch):
    _today(monkeypatch, "2026-12-04")
    with RunLog(cwd=project, dog="doberman", run_kind="chat") as log:
        tools = DobermanTools(project)
        assert tools.call("history", {"command": "append", "text": "経緯の本文QQQ"})["ok"]
        assert not tools.call("history", {"command": "append", "text": "あ" * 2001})["ok"]
    report = inspect_run(project, log.dir)
    operations = [e for e in report["events"] if e["event"] == "history_operation"]
    assert operations == [
        {"event": "history_operation", "ok": True, "changed": True, "command": "append"},
        {"event": "history_operation", "ok": False, "command": "append", "reason": "entry_too_long"},
    ]
    assert "history_operation_failed:entry_too_long" in report["failures"]
    assert "経緯の本文QQQ" not in (log.dir / "events.jsonl").read_text(encoding="utf-8")


def test_proposal_chat_does_not_write_history(project, monkeypatch):
    """自動の更新案の会話では、append は書かずに案に預かる（#3732。test_doberman_proposal_history）。"""
    from doggies.commands.doberman import context_proposals

    monkeypatch.setattr(context_proposals, "restriction", lambda project, chat_key: "proposal")
    monkeypatch.setattr(
        context_proposals, "stage_history", lambda project, chat_key, text: {"ok": True, "staged": True}
    )
    tools = DobermanTools(project, chat_key="k")
    assert tools.call("history", {"command": "append", "text": "x"})["staged"]
    assert tools.call("history", {"command": "read"})["ok"]
    assert not (project / _HISTORY).exists()
