"""The Codex stdio entrypoint exposes only project-scoped reads."""

from __future__ import annotations

import json
import os
import subprocess
import sys

from doggies.services.runlog_paths import project_logs
from doggies.services.project_memory import MEMORY_DIR


def test_memory_mcp_stdio_search_and_write_rejection(tmp_path):
    root = tmp_path / MEMORY_DIR
    root.mkdir(parents=True)
    (root / "sales.md").write_text("---\ndescription: 売上定義\n---\n返品控除後", encoding="utf-8")
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "memory", "arguments": {"command": "search", "query": "売上"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "memory", "arguments": {"command": "write", "path": "sales.md", "text": "changed"}},
        },
    ]
    result = subprocess.run(
        [sys.executable, "-m", "doggies.commands.tool.memory_mcp"],
        cwd=tmp_path,
        input="\n".join(json.dumps(request, ensure_ascii=False) for request in requests) + "\n",
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=20,
        check=True,
    )
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    assert [reply["id"] for reply in replies] == [1, 2, 3, 4]
    assert [tool["name"] for tool in replies[1]["result"]["tools"]] == ["memory"]
    found = json.loads(replies[2]["result"]["content"][0]["text"])
    assert found["results"][0]["path"] == "sales.md"
    assert replies[3]["error"]["message"] == "invalid_params"
    assert (root / "sales.md").read_text(encoding="utf-8").endswith("返品控除後")


def test_memory_mcp_writes_only_when_the_host_passes_write(tmp_path):
    """#3682: 書けるかは host の起動引数で決まり、版の照合は Claude と同じ保存の決まりを使う。"""
    from doggies.services.project_memory import MISSING

    def call(arguments, *extra):
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "memory", "arguments": arguments},
        }
        result = subprocess.run(
            [sys.executable, "-m", "doggies.commands.tool.memory_mcp", *extra],
            cwd=tmp_path,
            input=json.dumps(request, ensure_ascii=False) + "\n",
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=20,
            check=True,
        )
        return json.loads(result.stdout)

    new = {
        "command": "write",
        "path": "sales.md",
        "expected": MISSING,
        "text": "売上は返品控除後",
        "intent": "user_update",
    }
    assert call(new)["error"]["message"] == "invalid_params"
    written = json.loads(call(new, "--write")["result"]["content"][0]["text"])
    assert written["ok"] and written["changed"]
    stale = json.loads(call({**new, "text": "古い版からの上書き"}, "--write")["result"]["content"][0]["text"])
    assert stale["reason"] == "conflict"
    assert (tmp_path / MEMORY_DIR / "sales.md").read_text(encoding="utf-8").endswith("返品控除後")


async def test_bundled_codex_connects_to_the_memory_writer(tmp_path):
    """#3682 AC-1・AC-8: 同梱の Codex が書ける MCP に接続でき、起動できないときは理由付きで止まる。"""
    import pytest
    from openai_codex import AsyncCodex, CodexConfig, Sandbox

    from doggies.commands.husky.doctor import inspect_run
    from doggies.services.llm import codex_credentials
    from doggies.services.llm.backend import BackendFailure
    from doggies.services.llm.backend.codex import _check_memory_mcp, _mcp_server_status
    from doggies.services.llm.backend.codex_memory import memory_mcp_config
    from doggies.services.project_memory import usage
    from doggies.services.runlog import RunLog

    if codex_credentials.bundled_cli() is None:
        pytest.skip("同梱 Codex CLI が無い環境")
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "codex"
    home.mkdir()
    config = memory_mcp_config(project, writable=True)
    async with AsyncCodex(config=CodexConfig(env={"CODEX_HOME": str(home)})) as client:
        thread = await client.thread_start(cwd=str(project), sandbox=Sandbox.read_only, config=config, ephemeral=True)
        await _check_memory_mcp(client, thread.id, "husky-chat", config)
        server = await _mcp_server_status(client, thread.id, "doggies_memory")
        tool = server.tools["memory"]
        assert tool.description == usage(writable=True)
        assert "write" in tool.input_schema["properties"]["command"]["enum"]
        config["mcp_servers"]["doggies_memory"]["command"] = "missing-doggies-memory-program"
        broken = await client.thread_start(cwd=str(project), sandbox=Sandbox.read_only, config=config, ephemeral=True)
        with RunLog(cwd=project, dog="husky", run_kind="chat"):
            with pytest.raises(BackendFailure, match="program_not_found"):
                await _check_memory_mcp(client, broken.id, "husky-chat", config)
    run = next((project_logs(project) / "husky").glob("*-chat"))
    assert inspect_run(project, run)["memory_mcp"] == {"state": "failed", "reason": "program_not_found"}


def test_memory_mcp_speaks_utf8_even_when_the_windows_code_page_is_cp932(tmp_path):
    """#22 AC-1: cp932 の既定でも initialize・tools/list・日本語の write が UTF-8 のまま通る。"""
    from doggies.services.project_memory import MISSING

    env = {**os.environ, "PYTHONIOENCODING": "cp932", "PYTHONUTF8": "0"}
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "memory",
                "arguments": {
                    "command": "write",
                    "path": "売上.md",
                    "expected": MISSING,
                    "text": "売上は返品控除後",
                    "intent": "user_update",
                },
            },
        },
    ]
    result = subprocess.run(
        [sys.executable, "-m", "doggies.commands.tool.memory_mcp", "--write"],
        cwd=tmp_path,
        env=env,
        input="\n".join(json.dumps(r, ensure_ascii=False) for r in requests).encode("utf-8") + b"\n",
        capture_output=True,
        timeout=30,
        check=True,
    )
    replies = [json.loads(line) for line in result.stdout.decode("utf-8").splitlines()]
    assert [reply["id"] for reply in replies] == [1, 2, 3]
    assert json.loads(replies[2]["result"]["content"][0]["text"])["ok"]
    assert (tmp_path / MEMORY_DIR / "売上.md").read_text(encoding="utf-8").endswith("売上は返品控除後")
