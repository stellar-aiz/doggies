"""Both transports retain the storage contract and report rejected mutations."""

from __future__ import annotations

import json
from io import BytesIO, StringIO, TextIOWrapper
import os
import subprocess
import sys

import pytest

from doggies.services.runlog_paths import project_logs
from doggies.commands.tool.memory import run_memory
from doggies.services.llm.backend import claude_memory
from doggies.services.project_memory import MISSING, ProjectMemory


def test_read_only_mcp_rejects_write_and_uses_project_search(tmp_path):
    from doggies.commands.tool.memory_mcp import _dispatch

    writable = ProjectMemory(tmp_path, writable=True)
    assert writable.operate("write", path="sales.md", expected=MISSING, text="売上は返品控除後")["ok"]
    memory = ProjectMemory(tmp_path)
    found = _dispatch(
        {
            "id": 1,
            "method": "tools/call",
            "params": {"name": "memory", "arguments": {"command": "search", "query": "売上"}},
        },
        memory,
    )
    assert found is not None
    assert "sales.md" in found["result"]["content"][0]["text"]
    denied = _dispatch(
        {"id": 2, "method": "tools/call", "params": {"name": "memory", "arguments": {"command": "write"}}},
        memory,
    )
    assert denied is not None
    assert denied["error"]["message"] == "invalid_params"
    listed = _dispatch({"id": 3, "method": "tools/list"}, memory)
    assert listed is not None
    assert listed["result"]["tools"][0]["inputSchema"]["properties"]["command"]["enum"] == ["list", "search", "read"]


def test_cli_write_and_stale_write_share_store(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "sys.stdin",
        StringIO(json.dumps({"command": "write", "path": "x.md", "expected": MISSING, "text": "definition"})),
    )
    assert run_memory() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["changed"]
    assert ProjectMemory(tmp_path).operate("read", path="x.md")["version"] == result["version"]
    monkeypatch.setattr(
        "sys.stdin", StringIO(json.dumps({"command": "write", "path": "x.md", "expected": MISSING, "text": "stale"}))
    )
    assert run_memory() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "conflict"
    assert ProjectMemory(tmp_path).operate("read", path="x.md")["text"] == "definition"


@pytest.mark.parametrize("request_text", ['{"command":"list","project":"/another"}', "[]", '{"command":1}', "broken"])
def test_cli_cannot_select_project_or_accept_invalid_request(tmp_path, monkeypatch, capsys, request_text):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin", StringIO(request_text))
    assert run_memory() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "invalid_request"


@pytest.mark.asyncio
async def test_mcp_write_capability_is_host_bound(tmp_path, monkeypatch):
    captured = []

    def capture(name, *, tools):
        captured.extend(tools)
        return {}

    monkeypatch.setattr(claude_memory, "create_sdk_mcp_server", capture)
    claude_memory.build_memory_server(tmp_path, writable=False)
    rejected = await captured[0].handler({"command": "write", "path": "x.md", "expected": MISSING, "text": "wrong"})
    assert rejected["is_error"]
    assert json.loads(rejected["content"][0]["text"])["reason"] == "read_only"
    captured.clear()
    claude_memory.build_memory_server(tmp_path, writable=True)
    saved = await captured[0].handler({"command": "write", "path": "x.md", "expected": MISSING, "text": "correct"})
    assert not saved["is_error"]
    assert ProjectMemory(tmp_path).operate("read", path="x.md")["text"] == "correct"


@pytest.mark.parametrize("command", ["purge", "restore", "history", "show", "inspect"])
def test_model_cli_cannot_manage_history(tmp_path, monkeypatch, capsys, command):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin", StringIO(json.dumps({"command": command, "path": "x.md"})))
    assert run_memory() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "invalid_command"


def test_migration_cli_is_host_only(tmp_path, monkeypatch, capsys):
    from doggies.commands.tool.memory import run_migrate_memory
    from doggies.services.project_memory import LEGACY_MEMORY_DIR, MEMORY_DIR

    old = tmp_path / LEGACY_MEMORY_DIR
    old.mkdir(parents=True)
    (old / "x.md").write_text("original")
    monkeypatch.setattr("doggies.services.confinement.is_confined", lambda: True)
    assert run_migrate_memory(tmp_path) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "host_only"
    assert (old / "x.md").exists()
    monkeypatch.setattr("doggies.services.confinement.is_confined", lambda: False)
    assert run_migrate_memory(tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "migrated"
    assert (tmp_path / MEMORY_DIR / "x.md").read_text() == "original"


def test_desktop_origin_reads_one_line_and_returns_envelope(tmp_path, monkeypatch, capsys):
    """[LOGIC] #3079: desktop は 1 行を書いて stdin を開いたままにする。結果は envelope 1 行。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("doggies.services.confinement.is_confined", lambda: False)
    request = json.dumps({"command": "write", "path": "x.md", "expected": MISSING, "text": "a\nb"})
    monkeypatch.setattr("sys.stdin", TextIOWrapper(BytesIO((request + "\nnot read\n").encode()), encoding="cp932"))
    assert run_memory("desktop") == 0
    line = json.loads(capsys.readouterr().out)
    assert line["event"] == "memory_result" and line["payload"]["changed"]
    monkeypatch.setattr(
        "sys.stdin",
        TextIOWrapper(BytesIO((json.dumps({"command": "list", "detail": True}) + "\n").encode()), encoding="cp932"),
    )
    assert run_memory("desktop") == 0
    assert json.loads(capsys.readouterr().out)["payload"]["entries"][0]["description"] == "a"
    events = (next((project_logs(tmp_path) / "memory").glob("*")) / "events.jsonl").read_text(encoding="utf-8")
    assert '"origin": "desktop"' in events or '"origin":"desktop"' in events


def test_desktop_origin_is_host_only(tmp_path, monkeypatch, capsys):
    """[LOGIC] #3079 AC-10: sandbox の中からは利用者の操作を装えない。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("doggies.services.confinement.is_confined", lambda: True)
    request = {"command": "write", "path": "x.md", "expected": MISSING, "text": "forged"}
    monkeypatch.setattr("sys.stdin", StringIO(json.dumps(request) + "\n"))
    assert run_memory("desktop") == 1
    assert json.loads(capsys.readouterr().out)["payload"]["reason"] == "host_only"
    assert not (tmp_path / ".doggies/memories").exists()
    logs = list((project_logs(tmp_path) / "memory").glob("*/events.jsonl"))
    events = [json.loads(line) for log in logs for line in log.read_text(encoding="utf-8").splitlines()]
    rejected = [e["payload"] for e in events if e["event"] == "memory_operation"]
    assert rejected == [{"origin": "desktop", "ok": False, "reason": "host_only", "changed": False}]


def test_desktop_utf8_pipe_roundtrip_and_invalid_input(tmp_path):
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "cp932"
    env["PYTHONUTF8"] = "0"

    def request(data):
        result = subprocess.run(
            [sys.executable, "-c", "from doggies.cli import cli; cli()", "tool", "memory", "--origin", "desktop"],
            cwd=tmp_path,
            env=env,
            input=data + b"\n",
            capture_output=True,
            timeout=30,
            check=False,
        )
        return json.loads(result.stdout.decode("utf-8"))["payload"]

    def send(obj):
        return request(json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    path = "日本語の記憶.md"
    saved = send({"command": "write", "path": path, "expected": MISSING, "text": "日本語の本文"})
    assert saved["ok"]
    read = send({"command": "read", "path": path})
    assert read["text"] == "日本語の本文"
    assert send({"command": "delete", "path": path, "expected": read["version"]})["ok"]
    assert send({"command": "read", "path": path})["version"] == MISSING
    assert request(b"\xff")["reason"] == "invalid_encoding"
    assert request(b"broken")["reason"] == "invalid_request"
    logs = list((project_logs(tmp_path) / "memory").glob("*/events.jsonl"))
    events = [json.loads(line) for log in logs for line in log.read_text(encoding="utf-8").splitlines()]
    assert {"invalid_encoding", "invalid_request"} <= {e.get("payload", {}).get("reason") for e in events}
    assert all("日本語の本文" not in log.read_text(encoding="utf-8") for log in logs)


def test_cli_reads_japanese_from_a_cp932_stdin(tmp_path, monkeypatch, capsys):
    """[LOGIC] #22 AC-4: desktop 以外の経路でも、cp932 の既定の標準入力から日本語の依頼を受け取れる。"""
    monkeypatch.chdir(tmp_path)
    request = json.dumps(
        {"command": "write", "path": "x.md", "expected": MISSING, "text": "日本語の本文"}, ensure_ascii=False
    )
    monkeypatch.setattr("sys.stdin", TextIOWrapper(BytesIO(request.encode("utf-8")), encoding="cp932"))
    assert run_memory() == 0
    assert json.loads(capsys.readouterr().out).get("reason") != "invalid_encoding"
    assert (tmp_path / ".doggies/memories" / "x.md").read_text(encoding="utf-8").endswith("日本語の本文")
