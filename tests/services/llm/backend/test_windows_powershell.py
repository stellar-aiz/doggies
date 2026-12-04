"""Windows のシェル選択と、宣言・権限・書き込み関門を迂回しないこと（#3143）。"""

from dataclasses import replace
from typing import cast

import pytest
from claude_agent_sdk import HookContext, HookInput
from claude_agent_sdk.types import PreToolUseHookSpecificOutput, SyncHookJSONOutput

from doggies.domain.common.permissions import DefaultBashDenyPolicy, NoBashPolicy, ReadOnlyBashPolicy
from doggies.services import runlog as runlog_mod
from doggies.services.llm.backend import claude
from tests.services.llm.backend.test_claude import _CtxStub, _FakeRunLog, _spec


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_shell_selection(platform, monkeypatch):
    monkeypatch.setattr(claude.sys, "platform", platform)
    spec = replace(_spec(DefaultBashDenyPolicy()), allowed_tools=("Read", "Bash"))
    backend = claude.ClaudeBackend(
        spec=spec,
        ctx=_CtxStub(tools=spec.allowed_tools, env={"CLAUDE_CODE_USE_POWERSHELL_TOOL": "0"}),
    )
    options = backend._build_options()
    if platform == "win32":
        assert options.tools == ["Read", "PowerShell"]
        assert options.allowed_tools == ["Read", "PowerShell"]
        assert options.env["CLAUDE_CODE_USE_POWERSHELL_TOOL"] == "1"
        assert isinstance(options.system_prompt, str)
        assert options.system_prompt.startswith("You are a test agent.")
        assert "Bash の代わりに PowerShell" in options.system_prompt
    else:
        assert options.tools == ["Read", "Bash"]
        assert options.system_prompt == "You are a test agent."
        assert options.env["CLAUDE_CODE_USE_POWERSHELL_TOOL"] == "0"


@pytest.mark.parametrize("policy", [ReadOnlyBashPolicy(), NoBashPolicy()])
def test_windows_does_not_expand_restricted_stage(policy, monkeypatch):
    monkeypatch.setattr(claude.sys, "platform", "win32")
    spec = replace(_spec(policy), allowed_tools=("Read", "Glob", "Grep", "Bash"))
    options = claude.ClaudeBackend(spec=spec, ctx=_CtxStub(tools=spec.allowed_tools))._build_options()
    assert options.tools == ["Read", "Glob", "Grep"]
    assert options.env["CLAUDE_CODE_USE_POWERSHELL_TOOL"] == "0"
    assert isinstance(options.system_prompt, str)
    assert "シェルを使わず" in options.system_prompt


def test_no_shell_declaration_stays_without_shell(monkeypatch):
    monkeypatch.setattr(claude.sys, "platform", "win32")
    options = claude.ClaudeBackend(spec=_spec(DefaultBashDenyPolicy()), ctx=_CtxStub())._build_options()
    assert options.tools == ["Read"]
    assert options.env["CLAUDE_CODE_USE_POWERSHELL_TOOL"] == "0"
    assert options.system_prompt == "You are a test agent."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("policy", "declared", "command", "expected", "reason"),
    [
        (DefaultBashDenyPolicy(), ("PowerShell",), "Write-Output ok", "allow", "mutating_bash_allowed"),
        (DefaultBashDenyPolicy(), ("Read",), "Write-Output ok", "deny", "tool_not_in_stage_scope"),
        (DefaultBashDenyPolicy(), (), "Write-Output ok", "deny", "tool_not_in_stage_scope"),
        (NoBashPolicy(), ("PowerShell",), "Write-Output ok", "deny", "no_bash_policy"),
        # POSIX の echo 判定なら通るが、PowerShell の式は副作用を持てる。
        (ReadOnlyBashPolicy(), ("PowerShell",), "echo $(Remove-Item x)", "deny", "mutating_bash_denied"),
        (DefaultBashDenyPolicy(), ("PowerShell",), "", "deny", "missing_command"),
        (DefaultBashDenyPolicy(), ("PowerShell",), "sudo whoami", "deny", "sudo"),
    ],
)
async def test_powershell_permission_gate(policy, declared, command, expected, reason, monkeypatch):
    log = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: log)
    calls = []
    hook = claude._build_permission_hook(
        policy,
        dog="husky",
        stage="chat",
        declared_tools=declared,
        write_gate=lambda name, args: calls.append(name),
    )
    result = await hook(
        cast(HookInput, {"tool_name": "PowerShell", "tool_input": {"command": command}}),
        None,
        cast(HookContext, {}),
    )
    detail = cast(PreToolUseHookSpecificOutput, cast(SyncHookJSONOutput, result).get("hookSpecificOutput", {}))
    assert detail.get("permissionDecision") == expected
    assert log.events[0]["tool"] == "PowerShell"
    assert log.events[0]["reason"] == reason
    assert calls == (["PowerShell"] if expected == "allow" else [])


@pytest.mark.asyncio
async def test_powershell_respects_write_gate():
    hook = claude._build_permission_hook(
        DefaultBashDenyPolicy(),
        dog="husky",
        stage="chat",
        declared_tools=("PowerShell",),
        write_gate=lambda name, args: "書き込み対象外",
    )
    result = await hook(
        cast(HookInput, {"tool_name": "PowerShell", "tool_input": {"command": "Write-Output ok"}}),
        None,
        cast(HookContext, {}),
    )
    detail = cast(PreToolUseHookSpecificOutput, cast(SyncHookJSONOutput, result).get("hookSpecificOutput", {}))
    assert detail.get("permissionDecision") == "deny"
    assert "書き込み対象外" in detail.get("permissionDecisionReason", "")


def test_effective_shell_is_recorded(monkeypatch):
    monkeypatch.setattr(claude.sys, "platform", "win32")
    log = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: log)
    spec = replace(_spec(DefaultBashDenyPolicy()), allowed_tools=("Read", "Bash"))
    backend = claude.ClaudeBackend(spec=spec, ctx=_CtxStub(tools=spec.allowed_tools))
    backend._record_tool_scope(backend._build_options())
    assert log.events[0]["tools"] == ["Read", "PowerShell"]
