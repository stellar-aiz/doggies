"""共有メモリの使い方は 1 つの文から、Claude と Codex の道具の説明として届く（#3678, #3682）。"""

from __future__ import annotations

from doggies.commands.husky.chat import _build_turn_prompt
from doggies.commands.tool import memory_mcp
from doggies.services.llm.backend import claude_memory
from doggies.services.project_memory import ProjectMemory, tool_schema, usage


def test_claude_tool_description_is_the_shared_usage(tmp_path, monkeypatch):
    captured = []
    monkeypatch.setattr(claude_memory, "create_sdk_mcp_server", lambda name, *, tools: captured.extend(tools) or {})
    for writable in (False, True):
        captured.clear()
        claude_memory.build_memory_server(tmp_path, writable=writable)
        assert captured[0].description == usage(writable=writable)
        assert captured[0].input_schema == tool_schema(writable=writable)


def test_codex_tool_description_is_the_shared_usage(tmp_path):
    for writable in (False, True):
        listed = memory_mcp._dispatch({"id": 1, "method": "tools/list"}, ProjectMemory(tmp_path, writable=writable))
        assert listed is not None
        (tool,) = listed["result"]["tools"]
        assert tool["description"] == usage(writable=writable)
        assert tool["inputSchema"] == tool_schema(writable=writable)


def test_writer_usage_tells_how_to_write():
    assert "write" not in usage(writable=False)
    assert "write" not in tool_schema(writable=False)["properties"]["command"]["enum"]
    text = usage(writable=True)
    for word in ("expected", "missing", "user_update", "conflict", "失敗を成功扱いしない"):
        assert word in text


def test_turn_prompt_does_not_teach_the_shell_command(tmp_path):
    """#3682: Codex も道具を持つので、毎ターンの案内にシェルのコマンドを載せない。"""
    prompt = _build_turn_prompt("覚えて", tmp_path, None, stamp="20261203_1200")
    assert "tool memory" not in prompt
    assert usage(writable=True) not in prompt
