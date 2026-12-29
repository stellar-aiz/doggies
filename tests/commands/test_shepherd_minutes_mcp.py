"""Codex's Shepherd writer is pinned to one existing minutes file."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from doggies.commands.shepherd.minutes_mcp import MinutesOperations, launch_tool
from doggies.services.llm.backend.codex import _external_tool_config
from doggies.services.runlog import RunLog


@pytest.fixture
def project(tmp_path: Path) -> tuple[Path, Path, Path, MinutesOperations]:
    minutes = tmp_path / "1_Communication" / "Minutes"
    minutes.mkdir(parents=True)
    target = minutes / "20261026_1000_meeting.md"
    target.write_text("# Meeting\nold text\n", encoding="utf-8")
    state = tmp_path / "target-state"
    state.write_text("", encoding="utf-8")
    return tmp_path, target, state, MinutesOperations(tmp_path, target.relative_to(tmp_path), state)


def test_edit_is_exact_and_rename_moves_the_target(project):
    root, target, state, operations = project
    other = target.with_name("20261026_1100_other.md")
    other.write_text("old text\n", encoding="utf-8")
    original_mode = stat.S_IMODE(target.stat().st_mode)
    assert operations.call("edit_minutes", {"old_text": "old text", "new_text": "new text"})["ok"]
    assert target.read_text(encoding="utf-8") == "# Meeting\nnew text\n"
    if os.name != "nt":
        assert stat.S_IMODE(target.stat().st_mode) == original_mode
    assert other.read_text(encoding="utf-8") == "old text\n"
    assert operations.call("edit_minutes", {"old_text": "not here", "new_text": "x"})["reason"] == "old_text_not_unique"
    off_target = operations.call("edit_minutes", {"path": str(other), "old_text": "x", "new_text": "y"})
    assert off_target["reason"] == "invalid_params"
    renamed = operations.call("rename_minutes", {"new_name": "20261026_1000_renamed.md"})
    assert renamed["ok"]
    assert state.read_text(encoding="utf-8") == renamed["minutes_path"]
    assert not target.exists()
    target.write_text("new text\n", encoding="utf-8")
    assert operations.call("edit_minutes", {"old_text": "new text", "new_text": "final"})["ok"]
    assert (root / renamed["minutes_path"]).read_text(encoding="utf-8") == "# Meeting\nfinal\n"
    assert target.read_text(encoding="utf-8") == "new text\n"
    assert other.read_text(encoding="utf-8") == "old text\n"


@pytest.mark.skipif(os.name == "nt", reason="Windows file handles use different no-follow semantics")
def test_symlink_and_hardlink_targets_are_rejected(project):
    root, target, _state, operations = project
    outside = root / "outside.md"
    outside.write_text("secret\n", encoding="utf-8")
    target.unlink()
    target.symlink_to(outside)
    result = operations.call("edit_minutes", {"old_text": "secret", "new_text": "leak"})
    assert not result["ok"]
    assert outside.read_text(encoding="utf-8") == "secret\n"
    target.unlink()
    os.link(outside, target)
    result = operations.call("edit_minutes", {"old_text": "secret", "new_text": "leak"})
    assert result["reason"] == "unsafe_minutes_entry"
    assert outside.read_text(encoding="utf-8") == "secret\n"


def test_memory_is_not_a_minutes_tool(project):
    """#3682: 共有メモリは宣言（memory_access）で共有の道具から受け取る。議事録の道具には無い。"""
    _root, _target, _state, operations = project
    assert operations.call("memory", {"command": "read", "path": "meeting.md"})["reason"] == "invalid_params"


def test_rejection_is_visible_to_doctor_without_recording_minutes_body(project):
    root, _target, _state, operations = project
    with RunLog(cwd=root, dog="shepherd", run_kind="correct-operation") as runlog:
        assert (
            operations.call("edit_minutes", {"old_text": "not present", "new_text": "x"})["reason"]
            == "old_text_not_unique"
        )
    events = [json.loads(line) for line in runlog.events_path.read_text(encoding="utf-8").splitlines()]
    rejection = next(event for event in events if event["event"] == "minutes_tool_rejected")
    assert rejection["payload"] == {"tool": "edit_minutes", "reason": "old_text_not_unique"}
    assert "# Meeting" not in runlog.events_path.read_text(encoding="utf-8")


def test_stdio_and_config(project):
    root, target, state, _operations = project
    tool = launch_tool(root, target, state)
    assert tool.cwd == str(root)
    assert "edit_minutes" in tool.enabled_tools
    config = _external_tool_config(tool)["mcp_servers"]["shepherd_minutes"]
    assert config == {
        "command": sys.executable,
        "args": list(tool.args),
        "cwd": str(root),
        "enabled_tools": ["edit_minutes", "rename_minutes"],
    }
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "edit_minutes", "arguments": {"old_text": "old text", "new_text": "updated"}},
        },
    ]
    process = subprocess.run(
        [sys.executable, *tool.args],
        cwd=root,
        input="\n".join(json.dumps(message) for message in messages) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    responses = [json.loads(line) for line in process.stdout.splitlines()]
    assert [response["id"] for response in responses] == [1, 2, 3]
    assert responses[2]["result"]["isError"] is False
    assert target.read_text(encoding="utf-8") == "# Meeting\nupdated\n"


def test_japanese_old_text_matches_even_when_the_windows_code_page_is_cp932(project):
    """#22 AC-2: cp932 の既定でも、日本語の置換元が議事録と一致して置換される。"""
    root, target, state, _operations = project
    target.write_text("# 会議\n売上の定義を確認\n", encoding="utf-8")
    tool = launch_tool(root, target, state)
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "edit_minutes", "arguments": {"old_text": "売上の定義", "new_text": "粗利の定義"}},
    }
    process = subprocess.run(
        [sys.executable, *tool.args],
        cwd=root,
        env={**os.environ, "PYTHONIOENCODING": "cp932", "PYTHONUTF8": "0"},
        input=json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n",
        capture_output=True,
        timeout=30,
        check=True,
    )
    response = json.loads(process.stdout.decode("utf-8"))
    assert response["result"]["isError"] is False
    assert target.read_text(encoding="utf-8") == "# 会議\n粗利の定義を確認\n"
