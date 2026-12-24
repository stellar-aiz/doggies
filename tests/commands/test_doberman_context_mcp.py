"""The two provider transports must use the same narrow, versioned operations."""

from __future__ import annotations

import json
import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

from doggies.commands.doberman import stages
from doggies.commands.doberman.context_files import operate
from doggies.commands.doberman.context_mcp import (
    REFLECT_TOOL_NAMES,
    TOOL_NAMES,
    DobermanTools,
    _dispatch,
    build_tools,
    codex_config,
    main,
)
from doggies.commands.doberman.doctor import inspect_run
from doggies.services.llm.backend.codex import _scoped_mcp_client_config
from doggies.services.llm.backend.codex import _check_doberman_context_mcp
from doggies.services.llm.backend import BackendFailure
from doggies.services.project_memory import usage
from doggies.services.runlog import RunLog

from tests.link_fixtures import make_symlink


def test_context_write_is_versioned_and_limited_to_two_files(tmp_path: Path) -> None:
    project = tmp_path
    (project / "0_KeyContext").mkdir()
    (project / "0_KeyContext/charter.md").write_text("old", encoding="utf-8")
    before = operate(project, command="read", path="charter.md")
    assert before == {"ok": True, "path": "charter.md", "version": before["version"], "text": "old"}
    assert operate(project, command="write", path="charter.md", expected=before["version"], text="new")["ok"]
    assert (
        operate(project, command="write", path="charter.md", expected=before["version"], text="stale")["reason"]
        == "conflict"
    )
    assert (project / "0_KeyContext/charter.md").read_text() == "new"
    for path in ("../2_Data/leak.md", "0_KeyContext/charter.md", "notes.md", "/tmp/leak.md"):
        assert (
            operate(project, command="write", path=path, expected="missing", text="bad")["reason"]
            == "path_outside_context"
        )


def test_context_rejects_symlink_and_hardlink(tmp_path: Path) -> None:
    charter = tmp_path / "0_KeyContext"
    charter.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("safe")
    make_symlink(charter / "charter.md", outside)
    assert not operate(tmp_path, command="read", path="charter.md")["ok"]
    assert not operate(tmp_path, command="write", path="charter.md", expected="missing", text="bad")["ok"]
    assert outside.read_text() == "safe"
    (charter / "charter.md").unlink()
    os.link(outside, charter / "charter.md")
    assert not operate(tmp_path, command="write", path="charter.md", expected="missing", text="bad")["ok"]
    assert outside.read_text() == "safe"


def test_stdio_mcp_and_inprocess_operations_share_scope(tmp_path: Path) -> None:
    (tmp_path / "0_KeyContext").mkdir()
    tools = DobermanTools(tmp_path)
    listed = _dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, tools)
    assert listed is not None
    assert {tool["name"] for tool in listed["result"]["tools"]} == {
        "context_file",
        "history",
        "minutes_read",
        "memory",
        "object_find",
        "work_find",
        "document_read",
        "maintenance",
    }
    denied = _dispatch(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "context_file",
                "arguments": {"command": "write", "path": "../outside.md", "expected": "missing", "text": "x"},
            },
        },
        tools,
    )
    assert denied is not None
    assert denied["result"]["isError"]
    assert json.loads(denied["result"]["content"][0]["text"])["reason"] == "path_outside_context"
    assert not (tmp_path / "outside.md").exists()
    assert {"Write", "Edit", "Skill"}.isdisjoint(stages.DOBERMAN_REFRAME.allowed_tools)
    config = codex_config(tmp_path)
    assert config["mcp_servers"]["doberman_context"]["enabled_tools"] == [
        "context_file",
        "history",
        "minutes_read",
        "memory",
        "object_find",
        "work_find",
        "document_read",
        "maintenance",
    ]
    assert [tool.name for tool in build_tools(tmp_path)] == [
        "context_file",
        "history",
        "minutes_read",
        "memory",
        "object_find",
        "work_find",
        "document_read",
        "maintenance",
    ]


@pytest.mark.asyncio
async def test_maintenance_read_save_and_conflict_across_providers(tmp_path: Path) -> None:
    (tmp_path / "2_Data").mkdir()
    (tool,) = [tool for tool in build_tools(tmp_path) if tool.name == "maintenance"]
    operations = DobermanTools(tmp_path)

    def codex_call(**args: object) -> dict:
        response = _dispatch(
            {"id": 1, "method": "tools/call", "params": {"name": tool.name, "arguments": args}}, operations
        )
        assert response is not None
        return json.loads(response["result"]["content"][0]["text"])

    before = codex_call(command="read", target="data")
    assert before["ok"] and before["version"] == "missing"
    save = {
        "command": "save",
        "target": "data",
        "expected": before["version"],
        "organize": "month",
        "folders": [{"name": "Reference", "description": "PRIVATE-DESCRIPTION"}],
        "criteria": "PRIVATE-CRITERIA",
    }
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="context-operation") as log:
        saved = json.loads((await tool.handler(save))["content"][0]["text"])
        assert saved["ok"]
        location = ".doggies/maintenance/data/MAINTENANCE.md"
        assert saved["path"] == location
        reread = codex_call(command="read", target="data")
        assert reread["version"] == saved["version"]
        assert reread["values"]["criteria"] == save["criteria"]
        refused = codex_call(**save)
        assert not refused["ok"] and refused["reason"] == "conflict"
    events = inspect_run(tmp_path, log.dir)["events"]
    saved_event = next(event for event in events if event["event"] == "maintenance_rule_saved")
    assert saved_event["outcome"] and saved_event["target"] == "data" and saved_event["path"] == location
    refused_event = next(event for event in events if event["event"] == "maintenance_rule_rejected")
    assert (
        refused_event["reason"] == "conflict"
        and refused_event["target"] == "data"
        and refused_event["path"] == location
    )
    raw = (log.dir / "events.jsonl").read_text(encoding="utf-8")
    assert "PRIVATE-DESCRIPTION" not in raw and "PRIVATE-CRITERIA" not in raw


@pytest.mark.parametrize(
    "bad",
    [
        {"command": "read", "target": "../outside"},
        {"command": "read", "target": "minutes", "path": "arbitrary.md"},
        {"command": "read", "target": "data", "expected": "missing"},
        {"command": "delete", "target": "data"},
        {"command": "save", "target": "work", "expected": "missing"},
        {
            "command": "save",
            "target": "work",
            "expected": "missing",
            "organize": None,
            "folders": [{"name": "Reference", "description": "docs", "extra": True}],
            "criteria": "",
        },
    ],
)
def test_maintenance_rejects_arguments_outside_the_contract(tmp_path: Path, bad: dict) -> None:
    assert DobermanTools(tmp_path).call("maintenance", bad)["reason"] == "invalid_params"
    assert not (tmp_path / ".doggies/maintenance").exists()


@pytest.mark.parametrize(
    "bad", [{"command": "write", "path": 1}, {"command": "read", "path": "charter.md", "other": "x"}]
)
def test_invalid_mcp_arguments_fail_closed(tmp_path: Path, bad: dict) -> None:
    assert DobermanTools(tmp_path).call("context_file", bad) == {"ok": False, "reason": "invalid_params"}


def test_codex_writer_client_omits_inherited_mcp_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "auth.json").write_text('{"token":"fixture"}')
    (tmp_path / "config.toml").write_text('[mcp_servers.other]\ncommand = "unsafe"\n')
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    config = _scoped_mcp_client_config()
    scoped = Path(config.env["CODEX_HOME"])
    assert scoped != tmp_path
    assert Path(_scoped_mcp_client_config().env["CODEX_HOME"]) == scoped
    assert (scoped / "auth.json").read_text() == '{"token":"fixture"}'
    assert not (scoped / "config.toml").exists()


def test_stdio_tool_call_finishes_its_runlog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "0_KeyContext").mkdir()
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "context_file",
            "arguments": {"command": "read", "path": "charter.md"},
        },
    }
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request) + "\n"))
    output = io.StringIO()
    monkeypatch.setattr(sys, "stdout", output)
    main()
    assert json.loads(output.getvalue())["result"]["isError"] is False
    runs = list((tmp_path / ".doggies/logs/doberman").glob("*-context-operation*"))
    assert len(runs) == 1
    assert inspect_run(tmp_path, runs[0])["result"] == "completed"


def test_stdio_mcp_uses_utf8_even_when_python_uses_another_encoding(tmp_path: Path) -> None:
    env = {**os.environ, "PYTHONIOENCODING": "cp932", "PYTHONUTF8": "0"}
    request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode("utf-8") + b"\n"
    result = subprocess.run(
        [sys.executable, "-m", "doggies.commands.doberman.context_mcp"],
        input=request,
        capture_output=True,
        cwd=tmp_path,
        env=env,
        check=True,
    )
    data = json.loads(result.stdout.decode("utf-8"))
    assert "基本文脈" in data["result"]["tools"][0]["description"]


@pytest.mark.asyncio
async def test_context_mcp_failure_is_logged_and_reported(tmp_path: Path) -> None:
    from types import SimpleNamespace

    class Client:
        async def request(self, *_args, **_kwargs):
            return SimpleNamespace(
                data=[
                    SimpleNamespace(
                        name="doberman_context",
                        runtime_status=SimpleNamespace(value="failed"),
                        tools_error="MCP startup failed: timed out awaiting tools/list after 30s",
                        tools={},
                    )
                ]
            )

    with RunLog(cwd=tmp_path, dog="doberman", run_kind="chat"):
        with pytest.raises(BackendFailure, match="tools_list_timeout"):
            await _check_doberman_context_mcp(
                SimpleNamespace(_client=Client()), "thread", "reframe", {"mcp_servers": {"doberman_context": {}}}
            )
    run = next((tmp_path / ".doggies/logs/doberman").glob("*-chat"))
    report = inspect_run(tmp_path, run)
    assert any(event.get("reason") == "tools_list_timeout" for event in report["events"])


@pytest.mark.asyncio
@pytest.mark.parametrize("names", [TOOL_NAMES, REFLECT_TOOL_NAMES], ids=["chat", "reflect"])
async def test_codex_requires_exactly_the_tools_given_to_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, names: tuple[str, ...]
) -> None:
    """会話は共有メモリを含む全部、自動反映は渡した 3 つだけが必須。どれか 1 つでも欠ければ始めない（Issue #507）。"""
    from types import SimpleNamespace
    from doggies.services.llm.backend import codex

    available = set(names)

    async def status(*_args):
        return SimpleNamespace(
            runtime_status=SimpleNamespace(value="connected"), tools_error=None, tools=dict.fromkeys(available, {})
        )

    monkeypatch.setattr(codex, "_mcp_server_status", status)
    config = codex_config(tmp_path, names=names)
    await _check_doberman_context_mcp(None, "thread", "reframe", config)
    for missing in names:
        available = set(names) - {missing}
        with pytest.raises(BackendFailure, match="tools_missing"):
            await _check_doberman_context_mcp(None, "thread", "reframe", config)
    # 許可リストを渡さない呼び出しは、以前からの必須の道具だけで接続できる。
    del config["mcp_servers"]["doberman_context"]["enabled_tools"]
    available = {"context_file", "memory"}
    await _check_doberman_context_mcp(None, "thread", "reframe", config)


@pytest.mark.asyncio
async def test_missing_program_is_detected_without_provider_wording(tmp_path: Path) -> None:
    """Linux の Codex は "program not found" と言わない。判定は doggies 側で行い、原文は RunLog に残す。"""
    from types import SimpleNamespace

    linux_error = "MCP startup failed: No such file or directory (os error 2)"

    class Client:
        async def request(self, *_args, **_kwargs):
            return SimpleNamespace(
                data=[
                    SimpleNamespace(
                        name="doberman_context",
                        runtime_status=SimpleNamespace(value="failed"),
                        tools_error=linux_error,
                        tools={},
                    )
                ]
            )

    config = {"mcp_servers": {"doberman_context": {"command": "missing-doggies-mcp-program"}}}
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="chat"):
        with pytest.raises(BackendFailure, match="program_not_found"):
            await _check_doberman_context_mcp(SimpleNamespace(_client=Client()), "thread", "reframe", config)
    run = next((tmp_path / ".doggies/logs/doberman").glob("*-chat"))
    events = [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    status = next(event for event in events if event.get("event") == "codex_context_mcp_status")
    assert status["payload"]["reason"] == "program_not_found"
    assert status["payload"]["tools_error"] == linux_error


@pytest.mark.asyncio
async def test_bundled_codex_connects_to_utf8_context_mcp(tmp_path: Path) -> None:
    from openai_codex import AsyncCodex, CodexConfig, Sandbox
    from doggies.services.llm import codex_credentials

    if codex_credentials.bundled_cli() is None:
        pytest.skip("同梱 Codex CLI が無い環境")
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "codex"
    home.mkdir()
    env = {"CODEX_HOME": str(home), "PYTHONUTF8": "0", "PYTHONIOENCODING": "cp932"}
    async with AsyncCodex(config=CodexConfig(env=env)) as client:
        for names in (TOOL_NAMES, REFLECT_TOOL_NAMES):  # 会話と自動反映（Issue #507）
            config = codex_config(project, names=names)
            thread = await client.thread_start(
                cwd=str(project), sandbox=Sandbox.read_only, config=config, ephemeral=True
            )
            await _check_doberman_context_mcp(client, thread.id, "reframe", config)
        config["mcp_servers"]["doberman_context"]["command"] = "missing-doggies-mcp-program"
        broken = await client.thread_start(cwd=str(project), sandbox=Sandbox.read_only, config=config, ephemeral=True)

        with RunLog(cwd=project, dog="doberman", run_kind="chat"):
            with pytest.raises(BackendFailure, match="program_not_found"):
                await _check_doberman_context_mcp(client, broken.id, "reframe", config)
        run = next((project / ".doggies/logs/doberman").glob("*-chat"))
        assert any(event.get("reason") == "program_not_found" for event in inspect_run(project, run)["events"])


class TestReframeToolScope:
    """文脈ツールの許可名は custom_tools から 1 回だけ導出される（#3592）。"""

    def _options(self, project: Path, monkeypatch: pytest.MonkeyPatch):
        from doggies.commands.doberman import context_mcp, stages
        from doggies.commands.doberman.stage_context import StageContext
        from doggies.services.llm.backend import claude
        from doggies.services.llm.backend.claude import ClaudeBackend

        declared: list[tuple[str, ...]] = []
        real_hook = claude._build_permission_hook

        def spy(*args, **kwargs):
            declared.append(tuple(kwargs["declared_tools"]))
            return real_hook(*args, **kwargs)

        monkeypatch.setattr(claude, "_build_permission_hook", spy)
        ctx = StageContext(
            cwd=project,
            spec=stages.DOBERMAN_REFRAME,
            backend_name="claude",
            resume_session_id=None,
            custom_tools=context_mcp.build_tools(project),
        )
        backend = ClaudeBackend(spec=stages.DOBERMAN_REFRAME, ctx=ctx)
        return backend, backend._build_options(), declared[0], stages.DOBERMAN_REFRAME

    def test_context_tools_are_listed_once_in_every_view(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import doggies.services.runlog as runlog_mod
        from doggies.commands.doberman.context_mcp import TOOL_NAMES

        class FakeRunLog:
            def __init__(self) -> None:
                self.events: list[dict] = []

            def event_sync(self, name: str, **fields) -> None:
                self.events.append({"name": name, **fields})

        fake = FakeRunLog()
        backend, options, declared, spec = self._options(tmp_path, monkeypatch)
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend._record_tool_scope(options)

        expected = [*spec.allowed_tools, *(f"mcp__doberman_context__{name}" for name in TOOL_NAMES)]
        scope = fake.events[0]["tools"]
        views = [list(options.tools or []), list(options.allowed_tools), list(declared), list(scope)]
        for view in views:
            assert view == expected
            assert len(view) == len(set(view))


def test_claude_and_codex_get_the_same_tool_descriptions(tmp_path: Path) -> None:
    """#3713 AC-5: どの道具も Claude と Codex（tools/list）に同じ説明が渡る。context_file は版と衝突を含む。"""
    claude = {tool.name: tool.description for tool in build_tools(tmp_path)}
    listed = _dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, DobermanTools(tmp_path))
    assert listed is not None
    codex = {tool["name"]: tool["description"] for tool in listed["result"]["tools"]}
    assert claude == codex
    for word in ("version", "expected", "conflict"):
        assert word in claude["context_file"], word


def test_memory_tool_description_is_the_shared_usage(tmp_path: Path) -> None:
    """#3683 AC-2: Doberman の memory は共有の説明を渡す（Codex にも同じ説明が渡ることは上のテスト）。"""
    (memory,) = [tool for tool in build_tools(tmp_path) if tool.name == "memory"]
    assert memory.description == usage(writable=True)
