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
from doggies.commands.doberman.context_mcp import DobermanTools, _dispatch, build_tools, codex_config, main
from doggies.commands.doberman.doctor import inspect_run
from doggies.services.llm.backend.codex import _scoped_mcp_client_config
from doggies.services.llm.backend.codex import _check_doberman_context_mcp
from doggies.services.llm.backend import BackendFailure
from doggies.services.project_memory import usage
from doggies.services.runlog import RunLog

from tests.link_fixtures import make_symlink
from tests.commands.doberman_helpers import waiting_key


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
        "work_find",
        "usecase",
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
        "work_find",
        "usecase",
        "maintenance",
    ]
    assert [tool.name for tool in build_tools(tmp_path)] == [
        "context_file",
        "history",
        "minutes_read",
        "memory",
        "work_find",
        "usecase",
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
async def test_codex_refuses_a_server_missing_maintenance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from doggies.services.llm.backend import codex

    config = codex_config(tmp_path)
    expected = config["mcp_servers"]["doberman_context"]["enabled_tools"]

    async def status(*_args):
        return SimpleNamespace(
            runtime_status=SimpleNamespace(value="connected"),
            tools_error=None,
            tools={name: {} for name in expected if name != "maintenance"},
        )

    monkeypatch.setattr(codex, "_mcp_server_status", status)
    with pytest.raises(BackendFailure, match="tools_missing"):
        await _check_doberman_context_mcp(None, "thread", "reframe", config)
    # 許可リストを渡さない既存の呼び出しは、以前からの必須の道具だけで接続できる。
    del config["mcp_servers"]["doberman_context"]["enabled_tools"]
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
    config = codex_config(project)
    async with AsyncCodex(config=CodexConfig(env=env)) as client:
        thread = await client.thread_start(cwd=str(project), sandbox=Sandbox.read_only, config=config, ephemeral=True)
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


def test_proposal_writes_exact_reviewed_text_only_after_consent(tmp_path: Path) -> None:
    from doggies.commands.doberman import context_proposals
    from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR

    minutes = tmp_path / MINUTES_RELDIR
    minutes.mkdir(parents=True)
    original = minutes / "20261201_original.md"
    original.write_text("original\n")
    assert context_proposals.start(tmp_path)["status"] == "baseline"
    original.write_text("---\ntitle: Original\n---\noriginal\n")
    assert context_proposals.start(tmp_path)["status"] == "no_proposal"
    (minutes / "20261202_new.md").write_text("new discussion\n")
    key = context_proposals.start(tmp_path)["chat_key"]
    targets, new_targets = context_proposals.begin_generation(tmp_path, key)
    assert targets == new_targets
    assert [item.name for item in targets] == ["20261202_new.md"]

    context = tmp_path / "0_KeyContext"
    context.mkdir()
    charter = context / "charter.md"
    charter.write_text("before")
    tools = DobermanTools(tmp_path, key)
    expected = tools.call("context_file", {"command": "read", "path": "charter.md"})["version"]
    change = {"path": "charter.md", "expected": expected, "text": "after"}
    assert tools.call("context_file", {"command": "write", **change})["reason"] == "proposal_read_only"
    assert tools.call("context_file", {"command": "propose", **change})["ok"]
    assert tools.call("minutes_read", {"path": targets[0].path})["text"] == "new discussion\n"
    assert not tools.call("minutes_read", {"path": "1_Communication/Minutes/../../0_KeyContext/charter.md"})["ok"]
    version = context_proposals.revision(tmp_path, key, "preview-turn")
    assert "-before\n+after" in version.preview
    # Publishing always uses the previewed bytes even if staging changed.
    assert tools.call("context_file", {"command": "propose", **(change | {"text": "different"})})["ok"]
    context_proposals.publish(tmp_path, key, targets, version)
    assert context_proposals.start(tmp_path)["status"] == "no_proposal"
    assert waiting_key(context_proposals.sniff_status(tmp_path), "proposal") == key
    assert context_proposals.answer(tmp_path, key, "なぜですか？") is None
    assert charter.read_text() == "before"
    assert context_proposals.unconsidered(tmp_path) == targets

    assert context_proposals.answer(tmp_path, key, "この内容で反映して") == "合意した変更を反映しました。"
    assert charter.read_text() == "after"
    assert context_proposals.unconsidered(tmp_path) == []


@pytest.mark.parametrize(("before", "after"), [(None, ""), ("same line", "same line\n")])
def test_key_context_retains_real_changes_and_preserves_pending_on_no_change(tmp_path, before, after):
    from doggies.commands.doberman import context_proposals
    from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR

    context_proposals.start(tmp_path)
    folder = tmp_path / MINUTES_RELDIR
    folder.mkdir(parents=True)
    (folder / "20261201_first.md").write_text("first")
    charter = tmp_path / "0_KeyContext/charter.md"
    if before is not None:
        charter.parent.mkdir()
        charter.write_text(before)
    key = context_proposals.start(tmp_path)["chat_key"]
    targets, _ = context_proposals.begin_generation(tmp_path, key)
    tools = DobermanTools(tmp_path, key)
    expected = tools.call("context_file", {"command": "read", "path": "charter.md"})["version"]
    assert tools.call(
        "context_file",
        {
            "command": "propose",
            "path": "charter.md",
            "expected": expected,
            "text": after,
        },
    )["ok"]
    revision = context_proposals.revision(tmp_path, key, "real-change")
    assert "charter.md" in revision.preview
    assert "反映して" in revision.preview
    assert context_proposals.publish(tmp_path, key, targets, revision) == "published"

    (folder / "20261202_second.md").write_text("second")
    failed_key = context_proposals.start(tmp_path)["chat_key"]
    context_proposals.begin_generation(tmp_path, failed_key)
    status = context_proposals.sniff_status(tmp_path)
    assert waiting_key(status, "proposal") == key and status["proposal_check_failed"]
    assert waiting_key(status, "tidy") is None

    new_key = context_proposals.start(tmp_path)["chat_key"]
    targets, new_targets = context_proposals.begin_generation(tmp_path, new_key)
    assert [item.name for item in new_targets] == ["20261202_second.md"]
    assert DobermanTools(tmp_path, new_key).call("context_file", {"command": "no_change"})["ok"]
    no_change = context_proposals.revision(tmp_path, new_key, "no-change")
    assert context_proposals.publish(tmp_path, new_key, targets, no_change) == "no_change"
    started = context_proposals.start(tmp_path)
    assert started["status"] == "no_proposal" and "tidy_start" not in started
    assert [(row["kind"], row["chat_key"], row["consent"]) for row in started["waiting"]] == [
        ("proposal", key, "apply")
    ]
    assert [item.name for item in context_proposals.unconsidered(tmp_path)] == ["20261201_first.md"]
    assert context_proposals.answer(tmp_path, key, "反映して") == "合意した変更を反映しました。"
    assert charter.read_bytes() == after.encode()


def test_legacy_empty_proposal_rechecks_instead_of_marking_the_minutes_considered(tmp_path):
    from dataclasses import asdict

    from doggies.commands.doberman import context_proposals, records
    from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR

    context_proposals.start(tmp_path)
    folder = tmp_path / MINUTES_RELDIR
    folder.mkdir(parents=True)
    (folder / "20261201_first.md").write_text("new body")
    key = context_proposals.start(tmp_path)["chat_key"]
    targets, _ = context_proposals.begin_generation(tmp_path, key)
    records.publish_document(
        tmp_path,
        context_proposals.DIRECTORY,
        context_proposals.NAME,
        {
            "considered": {},
            "pending": {"chat_key": key, "minutes": [asdict(item) for item in targets], "changes": {}},
            "chats": {key: {}},
        },
    )

    assert waiting_key(context_proposals.sniff_status(tmp_path), "proposal") is None
    assert context_proposals.start(tmp_path)["status"] == "checking"
    assert context_proposals.unconsidered(tmp_path) == targets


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
