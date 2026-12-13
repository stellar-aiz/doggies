"""Minimal ``ClaudeBackend`` shape tests.

These tests assert:

1. ``CLAUDE_SUPPORTED_POLICIES`` lists the exact 3 concrete policy classes
   the factory checks against. Adding a fourth requires deliberate work
   (a new policy class + updating this tuple + updating the
   ``test_factory.test_unsupported_policy_class`` opt-in semantics).
2. ``ClaudeBackend`` keeps ``spec`` / ``ctx`` references intact.
3. ``turn()`` outside an ``async with`` context raises ``RuntimeError``.

End-to-end turn behaviour is exercised by integration tests that drive
the backend against a fake SDK client.
"""

from __future__ import annotations

from dataclasses import replace

from pathlib import Path
from collections.abc import Awaitable, Callable
from typing import Any, cast

import pytest

from claude_agent_sdk import (
    AssistantMessage,
    HookContext,
    HookInput,
    ProcessError,
    ResultError,
    ResultMessage,
    SystemMessage,
    TaskNotificationMessage,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from claude_agent_sdk.types import PreToolUseHookSpecificOutput, SyncHookJSONOutput

from doggies.domain.common.permissions import DefaultBashDenyPolicy, NoBashPolicy, ReadOnlyBashPolicy
from doggies.domain.common.ports import EffortLevel
from doggies.services.llm.backend import (
    BackendFailure,
    ProviderSpendLimit,
    ResumeStateMissing,
    TurnBudgetExhausted,
    TurnErrorResult,
    TurnResponseInterrupted,
    TurnSleepInterrupted,
    TurnTransportError,
)
from doggies.services.llm import auth_relay
from doggies.services.llm.backend import claude as claude_module
from doggies.services.llm.backend.claude import (
    CLAUDE_SUPPORTED_POLICIES,
    _DENY_GUIDANCE,
    _IMPLICITLY_ALLOWED_TOOLS,
    _PERMISSION_HOOK_MATCHER,
    _SubagentExecutionState,
    ClaudeBackend,
    _build_permission_hook,
    _build_structured_output,
    _bundled_git_bash_path,
    _message_session_id,
)
from doggies.services.llm.hints import recorded_hint
from doggies.services.llm.ports import ExecutionLimits, InProcessTool, StageModelConfig, StageSpec, SubagentLimits
from tests.services.llm.backend.claude_events import (
    _INIT,
    _interrupted_result,
    _partial,
    _result,
    _text_done,
    _text_stream,
)


def _spec(
    policy=None,
    *,
    skill_names: tuple[str, ...] = (),
    execution_limits: ExecutionLimits | None = None,
) -> StageSpec:
    return StageSpec(
        name="test.stage",
        models=StageModelConfig(claude="opus"),
        allowed_tools=("Read",),
        permission_policy=policy or NoBashPolicy(),
        agent_id="agent-x",
        skill_names=skill_names,
        execution_limits=execution_limits,
    )


_SCHEMA = {"type": "object", "properties": {"verdict": {"type": "string"}}}


class _CtxStub:
    def __init__(
        self,
        *,
        schema: dict | None = None,
        env: dict[str, str] | None = None,
        tools: tuple[str, ...] = ("Read",),
        model: str | None = "opus",
        effort: EffortLevel | None = None,
    ) -> None:
        self._schema = schema
        self._env = env or {}
        self._tools = tools
        self._model = model
        self._effort: EffortLevel | None = effort

    def cwd(self) -> str:
        return "/tmp"

    def model_hint(self) -> str | None:
        return self._model

    def effort_hint(self) -> EffortLevel | None:
        return self._effort

    def system_prompt(self) -> str:
        return "You are a test agent."

    def allowed_tools(self) -> tuple[str, ...]:
        return self._tools

    def permission_policy(self):
        return NoBashPolicy()

    def extra_args(self) -> dict[str, str | None]:
        return {}

    def output_schema(self) -> dict | None:
        return self._schema

    def env(self) -> dict[str, str]:
        return dict(self._env)


class TestSupportedPolicies:
    def test_exact_membership(self):
        # NOTE: order doesn't matter, but the *set* is part of the public
        # capability contract — adding/removing requires a deliberate change.
        assert set(CLAUDE_SUPPORTED_POLICIES) == {
            NoBashPolicy,
            DefaultBashDenyPolicy,
            ReadOnlyBashPolicy,
        }


class TestClaudeBackendShape:
    def test_keeps_spec_and_ctx(self):
        spec = _spec()
        ctx = _CtxStub()
        backend = ClaudeBackend(spec=spec, ctx=ctx)
        assert backend.spec is spec
        assert backend.ctx is ctx

    @pytest.mark.asyncio
    async def test_turn_outside_context_raises(self):
        """turn() must only be called between ``__aenter__`` and ``__aexit__``."""
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        with pytest.raises(RuntimeError) as excinfo:
            await backend.turn("hello")
        assert "async with" in str(excinfo.value)


class TestModelResolution:
    def test_frontmatter_is_used_when_context_has_no_hint(self):
        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub(model=None))._build_options()
        assert options.model == "opus"

    def test_explicit_context_hint_still_wins(self):
        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub(model="sonnet"))._build_options()
        assert options.model == "sonnet"

    @pytest.mark.parametrize("effort", ["low", "medium", "high", None])
    def test_effort_reaches_sdk_options(self, effort):
        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub(effort=effort))._build_options()
        assert options.effort == effort


class TestExecutionLimits:
    @staticmethod
    def _limits() -> ExecutionLimits:
        return ExecutionLimits(
            max_turns=64,
            max_cost_usd=20.0,
            task_tokens=200_000,
            subagents=SubagentLimits(max_depth=1, max_concurrent=4, max_total=4),
        )

    def test_husky_limits_reach_sdk_options_and_cli_env(self):
        limits = self._limits()
        options = ClaudeBackend(
            spec=_spec(execution_limits=limits),
            ctx=_CtxStub(env={"CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": "99"}, tools=("Agent",)),
        )._build_options()

        assert options.max_turns == 64
        assert options.max_budget_usd == 20.0
        assert options.task_budget == {"total": 200_000}
        assert options.env["CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"] == "1"
        assert options.env["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"] == "4"
        assert options.env["CLAUDE_CODE_MAX_SUBAGENTS_PER_SESSION"] == "4"
        assert options.hooks is not None
        assert {"PreToolUse", "SubagentStart", "SubagentStop"} <= set(options.hooks)

    def test_unspecified_stage_does_not_set_limits(self):
        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub())._build_options()

        assert options.max_turns is None
        assert options.max_budget_usd is None
        assert options.task_budget is None
        assert "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH" not in options.env

    def test_effective_limits_are_recorded_without_prompt_data(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = ClaudeBackend(spec=_spec(execution_limits=self._limits()), ctx=_CtxStub())

        backend._record_execution_limits()

        assert len(fake.events) == 1
        event = fake.events[0]
        assert event["name"] == "execution_limits"
        assert event["stage"] == ""
        assert event["dog"] == "test.stage"
        assert event["max_turns"] == 64
        assert event["max_cost_usd"] == 20.0
        assert event["task_tokens_mode"] == "advisory"
        assert event["limits"]["subagents.max_concurrent"] == {
            "configured": 4,
            "enforced_by": "provider",
            "reason": "cli_delegated_enforcement_unmeasured",
        }

    @pytest.mark.asyncio
    async def test_fifth_root_agent_is_denied_but_root_turn_continues(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        state = _SubagentExecutionState(self._limits(), dog="husky", stage="chat")
        hook = _build_permission_hook(
            NoBashPolicy(),
            dog="husky",
            stage="chat",
            declared_tools=("Agent",),
            execution_state=state,
        )
        hook_any = cast(Any, hook)

        for index in range(4):
            out = await hook_any(
                {"tool_name": "Agent", "tool_input": {"prompt": f"secret-{index}"}, "tool_use_id": f"a{index}"},
                f"a{index}",
                None,
            )
            assert "hookSpecificOutput" not in out
        rejected = await hook_any(
            {"tool_name": "Agent", "tool_input": {"prompt": "must-not-log"}, "tool_use_id": "a4"},
            "a4",
            None,
        )

        assert rejected["continue_"] is True
        response = cast(SyncHookJSONOutput, rejected)
        specific = cast(PreToolUseHookSpecificOutput, response["hookSpecificOutput"])
        assert "permissionDecision" in specific
        assert specific["permissionDecision"] == "deny"
        event = next(e for e in fake.events if e["name"] == "execution_limit_rejected")
        assert event["limit_name"] == "subagents.max_total"
        assert event["limit_value"] == 4
        assert event["current_value"] == 5
        assert "prompt" not in event
        assert "must-not-log" not in repr(fake.events)

    @pytest.mark.asyncio
    async def test_child_agent_spawn_is_denied_and_lifecycle_is_observed(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        state = _SubagentExecutionState(self._limits(), dog="husky", stage="chat")
        hook = _build_permission_hook(
            NoBashPolicy(),
            dog="husky",
            stage="chat",
            declared_tools=("Agent",),
            execution_state=state,
        )
        hook_any = cast(Any, hook)
        state_any = cast(Any, state)
        await hook_any(
            {"tool_name": "Agent", "tool_input": {"prompt": "root task"}, "tool_use_id": "root-call"},
            "root-call",
            None,
        )
        await state_any.on_start(
            {"hook_event_name": "SubagentStart", "agent_id": "child-1", "agent_type": "general-purpose"},
            None,
            None,
        )

        rejected = await hook_any(
            {
                "tool_name": "Agent",
                "tool_input": {"prompt": "grandchild task"},
                "tool_use_id": "child-call",
                "agent_id": "child-1",
            },
            "child-call",
            None,
        )
        await state_any.on_stop(
            {"hook_event_name": "SubagentStop", "agent_id": "child-1", "agent_type": "general-purpose"},
            None,
            None,
        )

        response = cast(SyncHookJSONOutput, rejected)
        specific = cast(PreToolUseHookSpecificOutput, response["hookSpecificOutput"])
        assert "permissionDecision" in specific
        assert specific["permissionDecision"] == "deny"
        rejection = next(e for e in fake.events if e["name"] == "execution_limit_rejected")
        assert rejection["parent_id"] == "child-1"
        assert rejection["depth"] == 2
        assert rejection["limit_name"] == "subagents.max_depth"
        started = next(e for e in fake.events if e["name"] == "subagent_started")
        stopped = next(e for e in fake.events if e["name"] == "subagent_stopped")
        assert (started["agent_id"], started["parent_id"], started["depth"], started["active"], started["total"]) == (
            "child-1",
            "root",
            1,
            1,
            1,
        )
        assert stopped["active"] == 0


class TestHuskyChatLimitsAfter2466:
    """#2466: ターン上限は広い安全網で、#2351 の暴走は費用上限・subagent 上限が止める。"""

    # 実測（#2466）: 通常の単独作業が 65 ターン・約 5.5 USD で旧上限 64 に当たった。
    # 1 ターンの費用の中央値は約 0.11 USD。
    _NORMAL_WORK_TURNS = 65
    _NORMAL_WORK_COST_USD = 5.5
    _MEDIAN_TURN_COST_USD = 0.11
    # #2351: 1 run で Agent を 38 回呼んだ再帰 fan-out。
    _RUNAWAY_AGENT_CALLS = 38

    @staticmethod
    def _limits() -> ExecutionLimits:
        from doggies.services.llm.manifest import load_stage_manifest

        limits = load_stage_manifest("husky-chat").execution_limits
        assert limits is not None
        return limits

    def test_cost_and_subagent_caps_reach_sdk_with_wide_turn_cap(self):
        options = ClaudeBackend(
            spec=_spec(execution_limits=self._limits()), ctx=_CtxStub(tools=("Agent",))
        )._build_options()

        assert options.max_turns == 200
        assert options.max_budget_usd == 20.0
        assert options.env["CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"] == "1"
        assert options.env["CLAUDE_CODE_MAX_SUBAGENTS_PER_SESSION"] == "4"

    def test_normal_work_fits_and_cost_cap_binds_before_turn_cap(self):
        limits = self._limits()
        assert limits.max_turns is not None and limits.max_cost_usd is not None

        assert self._NORMAL_WORK_TURNS < limits.max_turns
        assert self._NORMAL_WORK_COST_USD < limits.max_cost_usd
        # 典型的なターン費用では、ターン上限より先に費用上限に届く（ターン上限が主防御に戻らない）。
        assert limits.max_turns * self._MEDIAN_TURN_COST_USD >= limits.max_cost_usd

    @pytest.mark.asyncio
    async def test_2351_runaway_fan_out_is_stopped_by_subagent_caps(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        state = _SubagentExecutionState(self._limits(), dog="husky", stage="chat")
        hook = cast(
            Any,
            _build_permission_hook(
                NoBashPolicy(), dog="husky", stage="chat", declared_tools=("Agent",), execution_state=state
            ),
        )

        decisions = []
        for index in range(self._RUNAWAY_AGENT_CALLS):
            out = await hook(
                {"tool_name": "Agent", "tool_input": {"prompt": f"fan-out-{index}"}, "tool_use_id": f"a{index}"},
                f"a{index}",
                None,
            )
            decisions.append(out.get("hookSpecificOutput", {}).get("permissionDecision", "allow"))
        await cast(Any, state).on_start(
            {"hook_event_name": "SubagentStart", "agent_id": "child-1", "agent_type": "general-purpose"}, None, None
        )
        grandchild = await hook(
            {"tool_name": "Agent", "tool_input": {"prompt": "nested"}, "tool_use_id": "g", "agent_id": "child-1"},
            "g",
            None,
        )

        assert decisions.count("allow") == 4
        assert decisions[4:] == ["deny"] * (self._RUNAWAY_AGENT_CALLS - 4)
        assert grandchild["hookSpecificOutput"]["permissionDecision"] == "deny"
        rejected = {e["limit_name"] for e in fake.events if e["name"] == "execution_limit_rejected"}
        assert rejected == {"subagents.max_total", "subagents.max_depth"}


class TestBuildStructuredOutput:
    """Helper は output_format を組むだけ。GA 化で structured-output beta は不要になり、
    tier ゲートは撤去した (Issue #587 → #1340)。"""

    def test_wraps_schema_as_output_format(self):
        assert _build_structured_output(_SCHEMA) == {"type": "json_schema", "schema": _SCHEMA}

    def test_no_schema_returns_none(self):
        assert _build_structured_output(None) is None

    def test_strips_dollar_schema_meta_key(self):
        # Issue #1333: the claude CLI's --json-schema validator eagerly resolves
        # the ``$schema`` draft-2020-12 meta-reference and exits 1 with "no schema
        # with key or ref …". Our own jsonschema.validate reads the schema file
        # directly, so the CLI copy must drop ``$schema`` — otherwise every dog's
        # structured-output run crashes at connect time.
        schema = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "properties": {"verdict": {"type": "string"}},
        }
        of = _build_structured_output(schema)
        assert of is not None
        assert "$schema" not in of["schema"]
        # Everything else the schema declared is preserved verbatim.
        assert of["schema"] == {"type": "object", "properties": {"verdict": {"type": "string"}}}

    def test_does_not_mutate_source_schema(self):
        # Strip works on a shallow copy: the source dict (e.g. the ``lru_cache``d
        # shepherd_lead schema shared with ``jsonschema.validate``) is untouched.
        schema = {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object"}
        _build_structured_output(schema)
        assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"


class TestStructuredOutputNoBetaGating:
    """GA 化で structured-output beta は不要になり tier ゲートを撤去した (Issue #587 → #1340)。
    ``betas`` はもうどの tier でも渡さず、SDK 既定の空リストに委ねる。``output_format`` は
    tier 非依存で常に組む。"""

    def test_no_betas_regardless_of_api_key(self, monkeypatch):
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        subscription = ClaudeBackend(spec=_spec(), ctx=_CtxStub(schema=_SCHEMA))._build_options()
        api_key = ClaudeBackend(
            spec=_spec(), ctx=_CtxStub(schema=_SCHEMA, env={"ANTHROPIC_API_KEY": "sk-test"})
        )._build_options()
        assert subscription.betas == api_key.betas == []
        assert subscription.output_format == {"type": "json_schema", "schema": _SCHEMA}
        assert api_key.output_format == {"type": "json_schema", "schema": _SCHEMA}

    def test_no_schema_has_no_output_or_betas(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub(schema=None))._build_options()
        assert options.betas == []
        assert options.output_format is None


class TestBundledGitBashPath:
    """#1275: Windows sidecar が同梱する git-bash（PortableGit の usr/）の解決ロジック。"""

    def _make_bundled_bash(self, repo_root):
        bash_dir = repo_root / "vendor" / "portable-git" / "usr" / "bin"
        bash_dir.mkdir(parents=True)
        bash_exe = bash_dir / "bash.exe"
        bash_exe.write_text("")
        return bash_exe

    def test_windows_returns_path_when_bundled(self, tmp_path, monkeypatch):
        monkeypatch.setattr(claude_module, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(claude_module.sys, "platform", "win32")
        bash_exe = self._make_bundled_bash(tmp_path)
        assert _bundled_git_bash_path() == bash_exe

    def test_windows_returns_none_when_vendor_missing(self, tmp_path, monkeypatch):
        monkeypatch.setattr(claude_module, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(claude_module.sys, "platform", "win32")
        assert _bundled_git_bash_path() is None

    def test_non_windows_returns_none_even_if_bundled(self, tmp_path, monkeypatch):
        monkeypatch.setattr(claude_module, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(claude_module.sys, "platform", "darwin")
        self._make_bundled_bash(tmp_path)
        assert _bundled_git_bash_path() is None


class TestMergeEnvGitBashOverride:
    """#1275: Windows では常に同梱 bash.exe を ``CLAUDE_CODE_GIT_BASH_PATH`` として設定する。

    grill 決定#4: ホスト側の git-bash を検出・優先するロジックは持たない（Bash tool は
    シェル実行にのみ使われ、ユーザーの git 設定・認証情報とは無関係なため上書きの実害が無い）。
    """

    def test_sets_env_var_on_windows_when_bundled(self, tmp_path, monkeypatch):
        monkeypatch.setattr(claude_module, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(claude_module.sys, "platform", "win32")
        bash_dir = tmp_path / "vendor" / "portable-git" / "usr" / "bin"
        bash_dir.mkdir(parents=True)
        bash_exe = bash_dir / "bash.exe"
        bash_exe.write_text("")

        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub())._build_options()

        assert options.env["CLAUDE_CODE_GIT_BASH_PATH"] == str(bash_exe)

    def test_no_override_on_windows_when_vendor_missing(self, tmp_path, monkeypatch):
        monkeypatch.setattr(claude_module, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(claude_module.sys, "platform", "win32")

        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub())._build_options()

        assert "CLAUDE_CODE_GIT_BASH_PATH" not in options.env

    def test_no_override_on_non_windows(self, monkeypatch):
        monkeypatch.setattr(claude_module.sys, "platform", "darwin")

        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub())._build_options()

        assert "CLAUDE_CODE_GIT_BASH_PATH" not in options.env


class _FakeRunLog:
    def __init__(self, *, stderr_path=None) -> None:
        self.events: list[dict] = []
        self.claude_stderr_path = stderr_path
        self.ensure_dir_called = False
        self.skill_unresolved: list[dict] = []
        self.summary: dict[str, int | float] = {}

    def event_sync(self, name: str, **fields) -> None:
        self.events.append({"name": name, **fields})

    def mark_failed(self, reason: str, **fields) -> None:
        self.skill_unresolved.append({"reason": reason, **fields})

    def ensure_dir(self) -> None:
        self.ensure_dir_called = True

    def increment_summary(self, **increments: int | float) -> None:
        for key, value in increments.items():
            self.summary[key] = self.summary.get(key, 0) + value


class TestPermissionHookBash:
    """The PreToolUse hook gates Bash via ``PermissionPolicy`` (project_dir/file-tool
    confinement removed in S5a/#980 — OS-native enforcement, epic #935, now confines
    the whole process, making the LLM-level guard redundant regardless of backend).
    """

    def _hook(self, *, policy=None):
        return _build_permission_hook(policy or NoBashPolicy(), dog="shepherd", stage="listen")

    @pytest.mark.asyncio
    async def test_bash_denied_under_no_bash_policy(self):
        hook = self._hook()
        out = await hook(
            {"tool_name": "Bash", "tool_input": {"command": "ls /etc"}, "tool_use_id": "t3"},
            "t3",
            None,
        )
        response = cast(SyncHookJSONOutput, out)
        specific = cast(PreToolUseHookSpecificOutput, response["hookSpecificOutput"])
        assert "permissionDecision" in specific
        assert specific["permissionDecision"] == "deny"

    @pytest.mark.asyncio
    async def test_bash_allowed_under_default_policy(self):
        hook = self._hook(policy=DefaultBashDenyPolicy())
        out = await hook(
            {"tool_name": "Bash", "tool_input": {"command": "cat 0_KeyContext/Charter.md"}, "tool_use_id": "tc"},
            "tc",
            None,
        )
        response = cast(SyncHookJSONOutput, out)
        specific = cast(PreToolUseHookSpecificOutput, response["hookSpecificOutput"])
        assert "permissionDecision" in specific
        assert specific["permissionDecision"] == "allow"

    @pytest.mark.asyncio
    async def test_non_bash_tool_passes_through(self):
        hook = self._hook()
        out = await hook(
            {"tool_name": "Read", "tool_input": {"file_path": "0_KeyContext/Charter.md"}, "tool_use_id": "t2"},
            "t2",
            None,
        )
        # Pass-through carries no permissionDecision (the SDK applies its default).
        assert "hookSpecificOutput" not in out

    @pytest.mark.asyncio
    async def test_records_permission_decision_event(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        hook = self._hook()
        await hook(
            {"tool_name": "Bash", "tool_input": {"command": "ls /etc"}, "tool_use_id": "t4"},
            "t4",
            None,
        )
        assert len(fake.events) == 1
        ev = fake.events[0]
        assert ev["name"] == "permission_decision"
        assert ev["tool"] == "Bash"
        assert ev["decision"] == "deny"
        # RunLog keeps the bare machine label (jq recipes key on it); the prose
        # that goes to the model must not leak into the event vocabulary.
        assert ev["reason"] == "no_bash_policy"

    @pytest.mark.asyncio
    async def test_deny_tells_the_model_no_approval_exists(self):
        # A bare ``no_bash_policy`` label read to the model as "ask the human to
        # approve", producing turns that begged for a dialog doggies has no way
        # to show (#1484).
        hook = self._hook()
        out = await hook(
            {"tool_name": "Bash", "tool_input": {"command": "mv a.md b.md"}, "tool_use_id": "t5"},
            "t5",
            None,
        )
        response = cast(SyncHookJSONOutput, out)
        specific = cast(PreToolUseHookSpecificOutput, response["hookSpecificOutput"])
        assert "permissionDecisionReason" in specific
        message = specific["permissionDecisionReason"]
        assert message.startswith("no_bash_policy")
        assert _DENY_GUIDANCE in message

    @pytest.mark.asyncio
    async def test_allow_carries_the_bare_label(self):
        hook = self._hook(policy=DefaultBashDenyPolicy())
        out = await hook(
            {"tool_name": "Bash", "tool_input": {"command": "cat x.md"}, "tool_use_id": "t6"},
            "t6",
            None,
        )
        response = cast(SyncHookJSONOutput, out)
        specific = cast(PreToolUseHookSpecificOutput, response["hookSpecificOutput"])
        assert "permissionDecisionReason" in specific
        assert specific["permissionDecisionReason"] == "mutating_bash_allowed"


class TestToolSetEnforcement:
    """``tools:`` frontmatter is the stage's tool set, not just an auto-approve list.

    Passing only ``allowed_tools`` left every built-in the CLI ships (30+,
    including ``ToolSearch``) live, which is how a stage declaring
    ``[Read, Glob, Grep, Edit, Write]`` reached account-level MCP connectors
    (#1484). ``tools`` and ``allowed_tools`` must carry the same set.
    """

    def test_tools_mirrors_allowed_tools(self):
        ctx = _CtxStub(tools=("Read", "Glob", "Grep", "Edit", "Write"))

        options = ClaudeBackend(spec=_spec(), ctx=ctx)._build_options()

        assert options.tools == ["Read", "Glob", "Grep", "Edit", "Write"]
        assert options.tools == options.allowed_tools

    def test_tools_is_never_left_unset(self):
        # ``None`` is the SDK default and means "every built-in tool" — the
        # exact state #1484 was about. Guard the type, not just the value.
        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub())._build_options()

        assert isinstance(options.tools, list)

    def test_empty_declaration_yields_empty_tool_set(self):
        # ``tools: []`` stages intend zero tools; the SDK
        # sends ``--tools ""`` for an empty list, which is distinct from None.
        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub(tools=()))._build_options()

        assert options.tools == []

    def test_in_process_mcp_tool_names_are_carried_through(self):
        # Dogs merge ``mcp__{server}__{tool}`` names into ``allowed_tools``
        # (e.g. shepherd correct's rename_minutes, #1463). ``--tools`` only
        # governs built-ins, so the synthetic names ride along harmlessly and
        # must not be filtered out here.
        ctx = _CtxStub(tools=("Read", "Edit", "mcp__minutes__rename_minutes"))

        options = ClaudeBackend(spec=_spec(), ctx=ctx)._build_options()

        assert "mcp__minutes__rename_minutes" in options.tools


class TestManagedPluginsDelivery:
    """その犬の plugin 置き場を ``--plugin-dir``（``ClaudeAgentOptions.plugins``）で渡す（#1764、#2502）。"""

    def test_leftover_official_skill_is_not_passed(self, tmp_path, monkeypatch):
        """[LOGIC] #2946: 旧版の setup が置き場に残した ``document-skills`` は渡さない（公式経路の撤去）。"""
        from doggies.services import plugin_skills

        monkeypatch.setattr(plugin_skills.Path, "home", staticmethod(lambda: tmp_path))
        place = plugin_skills.managed_plugins_dir("husky")
        (place / "document-skills" / "skills" / "pptx").mkdir(parents=True)

        options = ClaudeBackend(spec=replace(_spec(), name="husky-chat"), ctx=_CtxStub())._build_options()

        assert options.plugins == []

    def test_other_dogs_do_not_receive_huskys_injections(self, tmp_path, monkeypatch):
        """[LOGIC] #2502 AC-8: husky の置き場の部品は shepherd の ``--plugin-dir`` に渡らない。"""
        from doggies.services import plugin_skills

        monkeypatch.setattr(plugin_skills.Path, "home", staticmethod(lambda: tmp_path))
        (plugin_skills.managed_plugins_dir("husky") / "document-skills" / "skills" / "pptx").mkdir(parents=True)

        options = ClaudeBackend(spec=replace(_spec(), name="shepherd-in-meeting"), ctx=_CtxStub())._build_options()

        assert options.plugins == []

    def test_v2_plugins_come_from_ctx_roots_and_stale_copies_are_not_passed(self, tmp_path, monkeypatch):
        """[LOGIC] #2768: v2 plugin は ctx の roots（Codex と同じ値）だけから渡す。"""
        from doggies.services import plugin_skills

        monkeypatch.setattr(plugin_skills.Path, "home", staticmethod(lambda: tmp_path))
        place = plugin_skills.managed_plugins_dir("husky")
        for name in ("document-skills", "acme", "stale"):
            (place / name / "skills" / "x").mkdir(parents=True)

        class _Ctx(_CtxStub):
            def injected_skill_roots(self):
                return (place / "acme",)

        options = ClaudeBackend(spec=replace(_spec(), name="husky-chat"), ctx=_Ctx())._build_options()

        assert options.plugins == [{"type": "local", "path": str(place / "acme")}]

    def test_passes_nothing_when_the_place_is_empty(self, tmp_path, monkeypatch):
        from doggies.services import plugin_skills

        monkeypatch.setattr(plugin_skills.Path, "home", staticmethod(lambda: tmp_path))

        options = ClaudeBackend(spec=replace(_spec(), name="husky-chat"), ctx=_CtxStub())._build_options()

        assert options.plugins == []


class TestPluginDirsFollowToolGateRoots:
    """windows-tool-gate では、檻の読み取り範囲の外にある置き場を ``--plugin-dir`` に渡さない（#2507）。

    OS で隔離しない方式なので子は置き場を読めてしまう。read roots は husky chat の ``tool_roots`` の申告から
    計算されているので、申告していない犬・stage の置き場はそこに入らない。
    """

    @pytest.fixture
    def places(self, tmp_path, monkeypatch):
        from doggies.services import plugin_skills

        monkeypatch.setattr(plugin_skills.Path, "home", staticmethod(lambda: tmp_path))
        for dog in ("husky", "shepherd"):
            (plugin_skills.managed_plugins_dir(dog) / "acme" / "skills" / "x").mkdir(parents=True)
        return plugin_skills.managed_plugins_dir

    @pytest.fixture
    def runlog(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        return fake

    def _gate(self, monkeypatch, *read_roots: Path, raw: str | None = None) -> None:
        from doggies.services import confinement

        monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
        monkeypatch.setattr(confinement, "active_isolation_class", lambda: "tool-layer")
        roots = raw if raw is not None else confinement.serialize_tool_gate_roots(read_roots, ())
        monkeypatch.setenv(confinement.TOOL_GATE_ROOTS_ENV, roots)

    def _plugins(self, name: str, place: Path) -> list:
        """``place`` の v2 plugin ``acme`` を ctx の roots（配送報告から来る値）として渡したときの ``--plugin-dir``。"""

        class _Ctx(_CtxStub):
            def injected_skill_roots(self):
                return (place / "acme",)

        return ClaudeBackend(spec=replace(_spec(), name=name), ctx=_Ctx())._build_options().plugins

    @staticmethod
    def _entry(place: Path) -> dict:
        return {"type": "local", "path": str(place / "acme")}

    @staticmethod
    def _withheld(runlog) -> list[dict]:
        return [e for e in runlog.events if e["name"] == "plugin_dirs_withheld"]

    def test_declared_place_is_still_passed(self, places, runlog, monkeypatch, tmp_path):
        """[LOGIC] AC-1: husky chat が申告した置き場は read roots に入り、従来どおり渡る。"""
        self._gate(monkeypatch, tmp_path / "project", places("husky"))

        assert self._plugins("husky-chat", places("husky")) == [self._entry(places("husky"))]
        assert self._withheld(runlog) == []

    def test_undeclared_place_is_withheld_and_recorded(self, places, runlog, monkeypatch, tmp_path):
        """[LOGIC] AC-2 / AC-3: 申告していない shepherd の置き場は渡さず、名前と理由を RunLog に残す。"""
        self._gate(monkeypatch, tmp_path / "project", places("husky"))

        assert self._plugins("shepherd-in-meeting", places("shepherd")) == []
        (event,) = self._withheld(runlog)
        assert event["dog"] == "shepherd"
        assert event["stage"] == "in-meeting"
        assert event["level"] == "warning"
        assert event["withheld"] == ["acme"]
        assert event["reason"] == "outside_tool_gate_read_roots"

    def test_missing_roots_under_the_tool_gate_withholds_everything(self, places, runlog, monkeypatch):
        """[LOGIC] AC-2: roots が届かない（env が壊れている）windows-tool-gate の子には 1 つも渡さない。"""
        self._gate(monkeypatch, raw="{broken")

        assert self._plugins("husky-chat", places("husky")) == []
        (event,) = self._withheld(runlog)
        assert event["reason"] == "tool_gate_roots_unavailable"

    def test_unconfined_run_keeps_the_previous_behavior(self, places, runlog, monkeypatch):
        """隔離していない実行は従来どおり、ctx の roots をそのまま渡す（記録もしない）。"""
        from doggies.services import confinement

        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        monkeypatch.delenv(confinement.TOOL_GATE_ROOTS_ENV, raising=False)

        assert self._plugins("shepherd-in-meeting", places("shepherd")) == [self._entry(places("shepherd"))]
        assert self._withheld(runlog) == []


class TestJsonBufferSize:
    """SDK 既定の 1MB stdout buffer には画像 tool_result が収まらない（#1611）。

    Claude Code は 2000px 超の画像を縮小のうえ再エンコードするため、330KB の
    JPEG 1 枚が base64 で 1.1MB の NDJSON 1 行になり、SDK が
    ``SDKJSONDecodeError`` を投げてターンが全損する。上限は「1 行が長すぎたら
    落とす」防御閾値でしかないので、上流の案内どおり呼び出し側で潤沢に取る
    （anthropics/claude-agent-sdk-python#98）。
    """

    def test_buffer_is_raised_past_the_sdk_default(self):
        # ``None`` は SDK 既定（1MB）を意味する = #1611 の状態そのもの。
        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub())._build_options()

        assert options.max_buffer_size == 10 * 1024 * 1024

    def test_every_options_construction_site_sets_it(self):
        # 2 箇所目の構築点が 1MB 既定のまま生えるのを防ぐ。全犬が 1 箇所を共有して
        # いる今は自明だが、自明さ自体が壊れたときに気付ける先が要る。
        src_root = Path(claude_module.__file__).parents[4]  # …/src
        sites, missing = [], []
        for path in src_root.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if "ClaudeAgentOptions(" not in text:
                continue
            sites.append(path)
            if "max_buffer_size=" not in text:
                missing.append(path)

        assert sites, f"no ClaudeAgentOptions construction site under {src_root}"
        assert not missing, f"options built without max_buffer_size: {missing}"


class TestToolScopeEvent:
    """``__aenter__`` records the effective tool set so ``events.jsonl`` alone
    answers "what could this stage reach" (#1484)."""

    def test_records_tool_scope(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub(tools=("Read", "Glob")))

        backend._record_tool_scope(backend._build_options())

        assert len(fake.events) == 1
        ev = fake.events[0]
        assert ev["name"] == "tool_scope"
        assert ev["tools"] == ["Read", "Glob"]
        assert ev["policy_scope"] == "NoBashPolicy"

    @pytest.mark.parametrize(("env_value", "expected"), [("1", True), (None, False)])
    def test_records_whether_the_turn_is_confined(self, monkeypatch, env_value, expected):
        """``confined`` tells an auditor from ``events.jsonl`` alone whether this
        turn ran inside an OS sandbox — only 3 of 25 stages do today (#1492/#1494)."""
        import doggies.services.runlog as runlog_mod
        from doggies.services.confinement import IN_CONTAINER_ENV

        if env_value is None:
            monkeypatch.delenv(IN_CONTAINER_ENV, raising=False)
        else:
            monkeypatch.setenv(IN_CONTAINER_ENV, env_value)
        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())

        backend._record_tool_scope(backend._build_options())

        assert fake.events[0]["confined"] is expected

    def test_no_runlog_is_not_an_error(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())

        backend._record_tool_scope(backend._build_options())


class TestUndeclaredToolGate:
    """Non-Bash tools are gated against the stage's declared set (#1484).

    ``ClaudeAgentOptions.tools`` cannot do this alone: ``--tools`` restricts
    built-ins only, so MCP tools — including whatever connectors the host
    account has attached — remain in the session regardless.
    """

    def _hook(self, declared=("Read", "Glob"), implicitly_allowed_tools=frozenset()):
        return _build_permission_hook(
            NoBashPolicy(),
            dog="shepherd",
            stage="correct",
            declared_tools=declared,
            implicitly_allowed_tools=implicitly_allowed_tools,
        )

    @pytest.mark.asyncio
    async def test_account_mcp_connector_is_denied(self):
        hook = self._hook()
        out = await hook(
            {
                "tool_name": "mcp__claude_ai_Microsoft_365__sharepoint_search",
                "tool_input": {"query": "20260801_Sales_Director"},
                "tool_use_id": "m1",
            },
            "m1",
            None,
        )
        response = cast(SyncHookJSONOutput, out)
        specific = cast(PreToolUseHookSpecificOutput, response["hookSpecificOutput"])
        assert "permissionDecision" in specific
        assert specific["permissionDecision"] == "deny"
        assert "permissionDecisionReason" in specific
        assert _DENY_GUIDANCE in specific["permissionDecisionReason"]

    @pytest.mark.asyncio
    async def test_declared_in_process_mcp_tool_passes(self):
        hook = self._hook(declared=("Read", "mcp__minutes__rename_minutes"))
        out = await hook(
            {
                "tool_name": "mcp__minutes__rename_minutes",
                "tool_input": {"new_name": "x.md"},
                "tool_use_id": "m2",
            },
            "m2",
            None,
        )
        assert "hookSpecificOutput" not in out

    @pytest.mark.asyncio
    async def test_declared_builtin_passes(self):
        hook = self._hook()
        out = await hook(
            {"tool_name": "Read", "tool_input": {"file_path": "a.md"}, "tool_use_id": "m3"},
            "m3",
            None,
        )
        assert "hookSpecificOutput" not in out

    @pytest.mark.asyncio
    async def test_structured_output_allowed_when_structured_output_enabled(self):
        # The CLI injects it whenever output_format is set and no stage declares
        # it — denying it would break every structured-output stage.
        hook = self._hook(implicitly_allowed_tools=_IMPLICITLY_ALLOWED_TOOLS)
        out = await hook(
            {"tool_name": "StructuredOutput", "tool_input": {}, "tool_use_id": "m4"},
            "m4",
            None,
        )
        assert "hookSpecificOutput" not in out

    @pytest.mark.asyncio
    async def test_structured_output_denied_without_structured_output(self, monkeypatch):
        # A stage that never sets output_format never sees the CLI inject
        # StructuredOutput either — the exemption must not leak into it (#2252).
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        hook = self._hook()
        out = await hook(
            cast(HookInput, {"tool_name": "StructuredOutput", "tool_input": {}, "tool_use_id": "m4b"}),
            "m4b",
            cast(HookContext, None),
        )
        assert "hookSpecificOutput" in out
        ev = fake.events[0]
        assert ev["tool"] == "StructuredOutput"
        assert ev["decision"] == "deny"
        assert ev["reason"] == "tool_not_in_stage_scope"

    @pytest.mark.asyncio
    async def test_denial_is_recorded(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        hook = self._hook()
        await hook(
            {"tool_name": "ToolSearch", "tool_input": {}, "tool_use_id": "m5"},
            "m5",
            None,
        )
        ev = fake.events[0]
        assert ev["name"] == "permission_decision"
        assert ev["tool"] == "ToolSearch"
        assert ev["decision"] == "deny"
        assert ev["reason"] == "tool_not_in_stage_scope"

    @pytest.mark.asyncio
    async def test_empty_declaration_gates_bash_only(self):
        # Callers that pass no declared set (older call sites, Bash-only tests)
        # must not have every tool denied out from under them.
        hook = _build_permission_hook(NoBashPolicy(), dog="d", stage="s")
        out = await hook(
            {"tool_name": "Read", "tool_input": {}, "tool_use_id": "m6"},
            "m6",
            None,
        )
        assert "hookSpecificOutput" not in out


class TestPermissionHookMatcher:
    def test_matcher_covers_every_tool(self):
        # ``None`` is the Claude Code hook convention for "match all". Scoping
        # this back to "Bash" would silently reopen the MCP connector path.
        assert _PERMISSION_HOOK_MATCHER is None

    def test_build_options_registers_matcher(self):
        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub())._build_options()
        matchers = options.hooks["PreToolUse"]
        assert matchers[0].matcher == _PERMISSION_HOOK_MATCHER

    def test_build_options_registers_ask_hook_for_every_tool(self):
        """CLI の ask に答える口（#3141）。檻の種類によらず常に登録する。"""
        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub())._build_options()
        assert options.hooks is not None
        (matcher,) = options.hooks["PermissionRequest"]
        assert matcher.matcher is None
        assert len(matcher.hooks) == 1

    @pytest.mark.asyncio
    async def test_ask_hook_answers_from_the_stage_declaration(self, monkeypatch):
        """ask hook へ渡る宣言は PreToolUse と同じ stage の tools。"""
        monkeypatch.setenv("DOGGIES_IN_CONTAINER", "1")
        monkeypatch.setenv("DOGGIES_CONFINEMENT", "seatbelt")
        ctx = _CtxStub(tools=("Write",))
        options = ClaudeBackend(spec=_spec(), ctx=ctx)._build_options()
        assert options.hooks is not None
        ask = options.hooks["PermissionRequest"][0].hooks[0]

        async def behavior(tool_name: str) -> str:
            hook_input = cast(HookInput, {"tool_name": tool_name, "tool_input": {"file_path": "3_Work/a.md"}})
            out = await ask(hook_input, None, cast(HookContext, {"signal": None}))
            return cast(dict, out)["hookSpecificOutput"]["decision"]["behavior"]

        assert await behavior("Write") == "allow"
        assert await behavior("Edit") == "deny"  # 宣言していない道具
        assert await behavior("mcp__claude_ai_M365__search") == "deny"


class TestPermissionHookStructuredOutputWiring:
    """``_build_options`` は ``output_format`` を渡す stage にだけ ``_IMPLICITLY_ALLOWED_TOOLS`` を
    渡す（#2252 AC-4）。渡された集合で hook がどう判定するかは ``TestUndeclaredToolGate`` が見る。
    """

    def _passed_set(self, monkeypatch, schema):
        seen: dict[str, Any] = {}

        def spy(*args, **kwargs):
            seen.update(kwargs)
            return real(*args, **kwargs)

        real = claude_module._build_permission_hook
        monkeypatch.setattr(claude_module, "_build_permission_hook", spy)
        ClaudeBackend(spec=_spec(), ctx=_CtxStub(schema=schema, tools=("Read",)))._build_options()
        return seen["implicitly_allowed_tools"]

    def test_schema_stage_passes_implicit_tools(self, monkeypatch):
        assert self._passed_set(monkeypatch, _SCHEMA) == _IMPLICITLY_ALLOWED_TOOLS

    def test_schemaless_stage_passes_nothing(self, monkeypatch):
        assert self._passed_set(monkeypatch, None) == frozenset()


class TestScopedSkills:
    """``skills`` は自犬の道具箱だけを SDK へ渡す（#1483）。

    SDK は各名前を ``Skill(<name>)`` として ``--allowedTools`` に足し、CLI は
    skill listing をその集合へ絞る（実測: 指定外は候補から消える）。
    """

    def test_skill_declaring_stage_passes_its_own_leaves(self):
        options = ClaudeBackend(
            spec=_spec(skill_names=("data-list", "storyline")),
            ctx=_CtxStub(tools=("Read", "Skill")),
        )._build_options()
        assert options.skills == ["data-list", "storyline"]

    def test_stage_without_skill_tool_gets_no_filter(self):
        options = ClaudeBackend(
            spec=_spec(skill_names=("data-list",)),
            ctx=_CtxStub(tools=("Read",)),
        )._build_options()
        assert options.skills is None

    def test_empty_toolbox_gets_no_filter(self):
        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub(tools=("Read", "Skill")))._build_options()
        assert options.skills is None

    def test_husky_chat_end_to_end_excludes_other_dogs(self):
        from doggies.services.llm.manifest import load_stage_manifest

        spec = load_stage_manifest("husky-chat")
        options = ClaudeBackend(spec=spec, ctx=_CtxStub(tools=spec.allowed_tools))._build_options()
        assert options.skills is not None
        assert "consulting-slides" in options.skills
        assert {"make-3points-pptx", "manage-pptx", "meeting-minutes", "sniff"}.isdisjoint(options.skills)


class TestStderrCapture:
    """The SDK's ``ProcessError`` hardcodes a useless placeholder message
    regardless of whether stderr was piped, so real diagnostics for a
    crashed ``claude`` CLI (e.g. the Windows desktop failures this guards
    against) only survive if we capture the raw stream ourselves.
    """

    def test_build_options_wires_a_stderr_callback(self):
        # Any callback (even a no-op) is what flips the SDK's internal
        # `should_pipe_stderr` on — its mere presence is the behaviour under
        # test, not just its side effects.
        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub())._build_options()
        assert callable(options.stderr)

    def test_sink_writes_lines_to_runlog_path_when_active(self, tmp_path, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog(stderr_path=tmp_path / "claude-stderr.log")
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())

        sink = backend._stderr_sink()
        assert fake.ensure_dir_called
        sink("first line")
        sink("second line\n")

        assert fake.claude_stderr_path.read_text(encoding="utf-8") == "first line\nsecond line\n"

    def test_sink_keeps_bounded_tail_without_runlog(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())

        sink = backend._stderr_sink()
        for i in range(50):
            sink(f"line {i}")

        assert len(backend._stderr_tail) == 40
        assert backend._stderr_tail[0] == "line 10"
        assert backend._stderr_tail[-1] == "line 49"

    def test_sink_write_failure_does_not_raise(self, tmp_path, monkeypatch):
        import doggies.services.runlog as runlog_mod

        # A directory at the target path makes ``open(..., "a")`` fail with
        # OSError — the sink must swallow it (RunLog's own "never abort the
        # run" convention), not let a logging failure crash the turn.
        broken_path = tmp_path / "claude-stderr.log"
        broken_path.mkdir()
        fake = _FakeRunLog(stderr_path=broken_path)
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())

        sink = backend._stderr_sink()
        with pytest.warns(UserWarning, match="claude-stderr.log write failed"):
            sink("boom")
        assert backend._stderr_tail == ["boom"]


class TestAugmentProcessError:
    def test_includes_captured_tail_and_log_path(self, tmp_path):
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._stderr_tail = ["Error: something broke", "at frame 2"]
        fake = _FakeRunLog(stderr_path=tmp_path / "claude-stderr.log")

        error = ProcessError("Command failed with exit code 1", exit_code=1, stderr="Check stderr output for details")
        augmented = backend._augment_process_error(error, runlog=fake)

        message = str(augmented)
        assert "Error: something broke" in message
        assert "at frame 2" in message
        assert str(fake.claude_stderr_path) in message

    def test_empty_tail_still_produces_a_message(self):
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        error = ProcessError("Command failed with exit code 1", exit_code=1, stderr="Check stderr output for details")

        augmented = backend._augment_process_error(error, runlog=None)

        assert "Command failed with exit code 1" in str(augmented)


class _FakeCrashingClient:
    """Simulates the SDK raising ``ProcessError`` mid-stream (e.g. the
    ``claude`` CLI exiting non-zero partway through a turn)."""

    async def receive_response(self):
        if False:  # pragma: no cover - makes this an async generator
            yield
        raise ProcessError("Command failed with exit code 1", exit_code=1, stderr="Check stderr output for details")


class TestCollectResultProcessErrorHandling:
    @pytest.mark.asyncio
    async def test_process_error_is_augmented_with_captured_stderr(self):
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._client = _FakeCrashingClient()
        backend._stderr_tail = ["real crash reason from the CLI"]

        with pytest.raises(RuntimeError) as excinfo:
            await backend._collect_result()

        # The bare SDK ``ProcessError`` only ever says "Check stderr output
        # for details" — the captured tail is what makes this actionable.
        assert "real crash reason from the CLI" in str(excinfo.value)


class _FakeResultClient:
    """Yields a single terminal ``ResultMessage`` with the given flags.

    Mirrors the real SDK stream for an ``is_error`` turn (2026-08-27 実測, CLI 2.1.246):
    未ログインでも ``subtype="success"`` のまま ``is_error=True`` と失敗文言だけが返り、
    例外は一切上がらない。
    """

    def __init__(
        self,
        *,
        is_error: bool,
        result: str | None,
        subtype: str = "success",
        total_cost_usd: float | None = None,
        usage: dict | None = None,
        num_turns: int = 1,
        duration_api_ms: int = 0,
    ) -> None:
        self._is_error = is_error
        self._result = result
        self._subtype = subtype
        self._total_cost_usd = total_cost_usd
        self._usage = usage
        self._num_turns = num_turns
        self._duration_api_ms = duration_api_ms

    async def receive_response(self):
        yield ResultMessage(
            subtype=self._subtype,
            duration_ms=49,
            duration_api_ms=self._duration_api_ms,
            is_error=self._is_error,
            num_turns=self._num_turns,
            session_id="s-err",
            stop_reason="stop_sequence",
            result=self._result,
            total_cost_usd=self._total_cost_usd,
            usage=self._usage,
        )


def _result_client(**kwargs) -> Any:
    """``ClaudeBackend._client`` へ差し込む fake（型は SDK client と別物なので Any で渡す）。"""
    return _FakeResultClient(**kwargs)


class TestCollectResultErrorResult:
    """#1883: an ``is_error=True`` ``ResultMessage`` is a failure, not the model's answer.

    素通しすると ``Not logged in · Please run /login`` が「応答本文」として犬側へ渡り、
    shepherd では「応答に議事録が含まれていません」に化けて真因（認証切れ）が消える。
    """

    _NOT_LOGGED_IN = "Not logged in · Please run /login"

    @pytest.mark.asyncio
    async def test_sleep_interruption_is_recovery_candidate(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        raw = "API Error: Your computer went to sleep mid-response. The response above may be incomplete."
        backend._client = _result_client(is_error=True, result=raw)

        with pytest.raises(TurnSleepInterrupted) as excinfo:
            await backend._collect_result()

        assert excinfo.value.raw_message == raw
        assert not isinstance(excinfo.value, TurnErrorResult)
        recorded = [e for e in fake.events if e["name"] == "turn_sleep_interrupted"]
        assert len(recorded) == 1
        assert recorded[0]["result"] == raw

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cause", ["Connection lost mid-response", "The response stopped arriving"])
    async def test_connection_loss_is_recovery_candidate(self, monkeypatch, cause):
        """確認済みのECONNRESETと受信タイムアウトを通信中断へ分類する。"""
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        raw = f"API Error: {cause}. The response above may be incomplete."
        backend._client = _result_client(is_error=True, result=raw)

        with pytest.raises(TurnResponseInterrupted) as excinfo:
            await backend._collect_result()

        assert excinfo.value.reason == "connection_interrupted"
        assert excinfo.value.raw_message == raw
        assert not isinstance(excinfo.value, TurnErrorResult)
        recorded = [e for e in fake.events if e["name"] == "turn_connection_interrupted"]
        assert len(recorded) == 1
        assert recorded[0]["result"] == raw

    @pytest.mark.asyncio
    async def test_not_logged_in_raises_with_login_guidance(self, monkeypatch):
        """[LOGIC] AC-1: 未ログイン応答は TurnResult にならず、`claude login` 誘導付きの型付き例外になる。"""
        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._client = _result_client(is_error=True, result=self._NOT_LOGGED_IN)

        with pytest.raises(TurnErrorResult) as excinfo:
            await backend._collect_result()

        message = str(excinfo.value)
        assert "claude login" in message  # 対処が読める
        assert self._NOT_LOGGED_IN in message  # CLI の生の文言も残す
        assert excinfo.value.reason == "auth_required"
        assert not isinstance(excinfo.value, TurnTransportError)  # retry 対象（#1700）と混同しない

    @pytest.mark.asyncio
    async def test_oauth_rotation_race_carries_the_same_remedy(self, monkeypatch):
        """[LOGIC] #1976 AC-2: OAuth 回転レースの文言にも対処が付く（以前は総称文言のまま届いた）。

        実機（2026-09-06、husky chat）で 8 分走った turn を落とした本文。``Not logged in`` の
        部分一致 1 語しか見ていなかったため一致せず、利用者には「何をすれば直るのか」が
        1 行も届かなかった。判定と対処は ``services/llm/auth`` の 1 箇所から来る。
        """
        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        raw = "Failed to authenticate: OAuth session expired and could not be refreshed"
        backend._client = _result_client(is_error=True, result=raw)

        with pytest.raises(TurnErrorResult) as excinfo:
            await backend._collect_result()

        message = str(excinfo.value)
        assert "claude setup-token" in message
        assert "設定 → Claude 長命トークン" in message
        assert raw in message  # CLI の生の文言も残す

    @pytest.mark.asyncio
    async def test_error_result_is_recorded_in_runlog(self, monkeypatch):
        """[LOGIC] AC-2: RunLog に level=error のイベントが 1 件、subtype と result 本文つきで残る。"""
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._client = _result_client(is_error=True, result=self._NOT_LOGGED_IN)

        with pytest.raises(TurnErrorResult):
            await backend._collect_result()

        recorded = [e for e in fake.events if e["name"] == "turn_error_result"]
        assert len(recorded) == 1
        assert recorded[0]["level"] == "error"
        assert recorded[0]["subtype"] == "success"
        assert recorded[0]["result"] == self._NOT_LOGGED_IN

    @pytest.mark.asyncio
    async def test_error_result_records_spent_metrics_before_raising(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._client = _result_client(
            is_error=True,
            result="structured output retries exhausted",
            subtype="error_max_structured_output_retries",
            total_cost_usd=0.9598,
            usage={"input_tokens": 10_064, "output_tokens": 17_642},
            num_turns=9,
            duration_api_ms=270_498,
        )

        with pytest.raises(TurnErrorResult):
            await backend._collect_result()

        metrics = [e for e in fake.events if e["name"] == "turn_metrics"]
        assert len(metrics) == 1
        assert metrics[0]["cost_usd"] == 0.9598
        assert metrics[0]["input_tokens"] == 10_064
        assert metrics[0]["output_tokens"] == 17_642
        assert metrics[0]["duration_api_ms"] == 270_498
        assert fake.summary["turn_count"] == 1
        assert fake.summary["total_cost_usd"] == 0.9598

    @pytest.mark.asyncio
    async def test_failed_result_metrics_survive_failed_runlog_summary(self, tmp_path):
        import json

        from doggies.services.runlog import RunLog

        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._client = _result_client(
            is_error=True,
            result="Maximum budget reached",
            subtype="error_max_budget_usd",
            total_cost_usd=20.0,
            usage={"input_tokens": 12_345, "output_tokens": 6_789},
            num_turns=64,
            duration_api_ms=270_498,
        )

        with pytest.raises(TurnBudgetExhausted):
            with RunLog(cwd=tmp_path, dog="husky", run_kind="chat") as runlog:
                await backend._collect_result()

        summary = json.loads(runlog.summary_path.read_text(encoding="utf-8"))
        assert summary["status"] == "failed"
        assert summary["turn_count"] == 1
        assert summary["total_cost_usd"] == 20.0
        assert summary["total_input_tokens"] == 12_345
        assert summary["total_output_tokens"] == 6_789
        assert summary["total_duration_api_ms"] == 270_498

    @pytest.mark.asyncio
    async def test_local_budget_and_provider_spend_limit_are_distinct(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)

        local = ClaudeBackend(spec=_spec(execution_limits=ExecutionLimits(max_cost_usd=20.0)), ctx=_CtxStub())
        local._client = _result_client(
            is_error=True,
            result="Maximum budget reached",
            subtype="error_max_budget_usd",
            total_cost_usd=20.0,
        )
        with pytest.raises(TurnBudgetExhausted) as local_exc:
            await local._collect_result()
        assert local_exc.value.reason == "budget_exhausted"
        assert local_exc.value.limit_name == "max_cost_usd"

        provider = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        provider._client = _result_client(
            is_error=True,
            result="You've hit your org's monthly spend limit · run /usage-credits",
            subtype="error_during_execution",
        )
        with pytest.raises(ProviderSpendLimit) as provider_exc:
            await provider._collect_result()
        assert provider_exc.value.reason == "provider_spend_limit"

        stopped = [e for e in fake.events if e["name"] == "turn_execution_stopped"]
        assert [event["reason"] for event in stopped] == ["budget_exhausted", "provider_spend_limit"]
        assert stopped[0]["configured"] == 20.0 and stopped[0]["observed"] == 20.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("raw", ["Rate limit exceeded", "API Error: The response stopped arriving."])
    async def test_unknown_error_result_is_not_classified(self, monkeypatch, raw):
        """[LOGIC] AC-3: 未ログイン以外のエラー応答は分類せず、汎用文言 + CLI 本文で同じ型を送出する。"""
        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._client = _result_client(is_error=True, result=raw, subtype="error_during_execution")

        with pytest.raises(TurnErrorResult) as excinfo:
            await backend._collect_result()

        message = str(excinfo.value)
        assert raw in message
        assert "subtype=error_during_execution" in message
        assert "claude login" not in message  # 勝手に認証切れ扱いしない

    @pytest.mark.asyncio
    async def test_untyped_sdk_failure_keeps_origin_and_phase(self, monkeypatch):
        import doggies.services.runlog as runlog_mod
        from doggies.services.llm.backend import BackendFailure

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())

        class Client:
            async def receive_response(self):
                raise RuntimeError("SDK fault")
                yield  # pragma: no cover - make this an async iterator

        backend._client = cast(Any, Client())
        with pytest.raises(BackendFailure) as excinfo:
            await backend._collect_result()
        assert excinfo.value.reason == "provider_error"
        assert excinfo.value.phase == "turn"
        assert isinstance(excinfo.value.__cause__, RuntimeError)
        assert fake.events[-1]["name"] == "backend_failure"
        assert fake.events[-1]["error_type"] == "RuntimeError"

    @pytest.mark.asyncio
    async def test_success_result_is_returned_unchanged(self, monkeypatch):
        """[LOGIC] AC-4: is_error=False は従来どおり本文が TurnResult.text に入る（回帰）。"""
        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._client = _result_client(is_error=False, result="# 議事録\n\n本文")

        result = await backend._collect_result()

        assert result.text == "# 議事録\n\n本文"
        assert result.session_id == "s-err"


class _FakeConnectCrashClient:
    """Simulates ``ClaudeSDKClient`` whose ``__aenter__`` (SDK connect /
    initialize — spawning the ``claude`` CLI) raises ``ProcessError``. This is
    the connect-time crash path (#1332): the ``#1245`` rescue used to live only
    on the ``turn()`` path, so this failure surfaced as a raw traceback ending
    in the SDK's useless placeholder."""

    def __init__(self, options=None, transport=None) -> None:
        # 実 ``ClaudeSDKClient(options, transport=None)`` に合わせる。``__aenter__`` は
        # Windows の confined 実行以外では transport=None を明示的に渡す（#1788）。
        self._options = options
        self._transport = transport

    async def __aenter__(self):
        raise ProcessError("Command failed with exit code 1", exit_code=1, stderr="Check stderr output for details")

    async def __aexit__(self, *exc) -> None:
        return None


class TestConnectTimeProcessErrorHandling:
    """#1332: a ``ProcessError`` raised while opening the backend
    (``ClaudeBackend.__aenter__`` → SDK connect) must be augmented with the real
    captured stderr and a pointer to the full log — the same rescue the turn path
    already has — instead of propagating the SDK's bare placeholder traceback."""

    @pytest.mark.asyncio
    async def test_aenter_augments_process_error_with_captured_stderr(self, tmp_path, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog(stderr_path=tmp_path / "claude-stderr.log")
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        monkeypatch.setattr(claude_module, "ClaudeSDKClient", _FakeConnectCrashClient)

        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        # The stderr sink (wired by ``_build_options`` inside ``__aenter__``) would
        # normally fill this while the CLI runs; pre-seed it to stand in for the
        # real ``--json-schema`` rejection the CLI emitted before exiting.
        backend._stderr_tail = ['--json-schema is not a valid JSON Schema: no schema with key or ref "…"']

        with pytest.raises(RuntimeError) as excinfo:
            await backend.__aenter__()

        message = str(excinfo.value)
        # AC-1: the real stderr reason is present — not only the SDK placeholder.
        assert "no schema with key or ref" in message
        # AC-2: a pointer to the full stderr log (doctor's source of truth).
        assert str(fake.claude_stderr_path) in message

    @pytest.mark.asyncio
    async def test_aenter_augments_even_without_runlog(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        monkeypatch.setattr(claude_module, "ClaudeSDKClient", _FakeConnectCrashClient)

        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        with pytest.raises(RuntimeError) as excinfo:
            await backend.__aenter__()
        # No RunLog to point at, but still a real (non-crashing) message.
        assert "Command failed with exit code 1" in str(excinfo.value)


class _FakeInitThenResultClient:
    """Yields an init ``SystemMessage`` (carrying session_id) then a terminal
    ``ResultMessage`` — mirroring the real SDK stream where the session id is
    known well before the turn ends (#1302)."""

    def __init__(self, *, init_session_id: str, result_session_id: str, cli_version: str | None = None) -> None:
        self._init_session_id = init_session_id
        self._result_session_id = result_session_id
        self._cli_version = cli_version

    async def receive_response(self):
        data = {"session_id": self._init_session_id, "tools": []}
        if self._cli_version is not None:
            data["claude_code_version"] = self._cli_version
        yield SystemMessage(subtype="init", data=data)
        yield ResultMessage(
            subtype="success",
            duration_ms=1,
            duration_api_ms=1,
            is_error=False,
            num_turns=1,
            session_id=self._result_session_id,
            result="done",
        )


class TestMessageSessionId:
    """#1302: extract the Claude session id from whichever SDK message exposes it."""

    def test_extracts_from_system_message_data(self):
        assert _message_session_id(SystemMessage(subtype="init", data={"session_id": "s-1"})) == "s-1"

    def test_extracts_from_session_id_attribute(self):
        class _M:
            session_id = "s-2"
            data = None

        assert _message_session_id(_M()) == "s-2"

    def test_returns_empty_when_absent(self):
        assert _message_session_id(SystemMessage(subtype="init", data={})) == ""

        class _M:
            data = {"foo": "bar"}
            session_id = None

        assert _message_session_id(_M()) == ""


class TestEarlySessionIdAnnounce:
    """#1302 (AC-1): the session id is announced to the RunLog when the init
    message arrives — before the terminal ResultMessage — so a turn killed
    mid-flight (PC sleep / app close / crash) still has it persisted."""

    @pytest.mark.asyncio
    async def test_announces_session_id_before_result(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._client = _FakeInitThenResultClient(init_session_id="s-early", result_session_id="s-early")

        result = await backend._collect_result()

        session_events = [e for e in fake.events if e["name"] == "session_id"]
        assert len(session_events) == 1  # announced once, not per-message
        assert session_events[0]["session_id"] == "s-early"
        assert result.session_id == "s-early"

    @pytest.mark.asyncio
    async def test_cli_version_from_init_is_recorded_once(self, monkeypatch):
        """#2466: 費用の集計範囲は CLI の版で変わるので、init の版を RunLog に残す。"""
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        cast(Any, backend)._client = _FakeInitThenResultClient(
            init_session_id="s", result_session_id="s", cli_version="2.1.299"
        )

        await backend._collect_result()

        assert [(e["claude_code_version"], e["cost_scope"]) for e in fake.events if e["name"] == "cli_version"] == [
            ("2.1.299", "session_cumulative")
        ]

    @pytest.mark.parametrize(
        ("version", "scope"), [("2.1.233", "call"), ("2.1.277", "session_cumulative"), ("dev", "call")]
    )
    def test_cost_scope_follows_cli_version(self, version, scope):
        fake = _FakeRunLog()
        assert claude_module._record_cli_version(fake, "chat", {"claude_code_version": version}) is True
        assert fake.events[0]["cost_scope"] == scope
        assert claude_module._record_cli_version(fake, "chat", {}) is False

    @pytest.mark.asyncio
    async def test_no_runlog_is_noop(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._client = _FakeInitThenResultClient(init_session_id="s-x", result_session_id="s-x")

        # No active RunLog to announce into — must still complete cleanly.
        result = await backend._collect_result()
        assert result.session_id == "s-x"


class _ScriptedClient:
    """渡した message をそのまま流し、どこまで読まれたかを残す。"""

    def __init__(self, *messages: Any) -> None:
        self._messages = messages
        self.read: list[str] = []

    async def receive_response(self):
        for message in self._messages:
            self.read.append(type(message).__name__)
            yield message


class TestExactTools:
    """#177: ``requires_exact_tools`` の stage は、CLI が見せた道具が渡した物と違えば、応答を受け取る前に止める。"""

    @staticmethod
    def _run(monkeypatch, *messages, exact=True):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)

        async def handler(_args: dict) -> dict:
            return {}

        ctx = _CtxStub(tools=())
        cast(Any, ctx).custom_tools = lambda: [InProcessTool("project", "search", "探す", {}, handler)]
        backend = ClaudeBackend(spec=replace(_spec(), requires_exact_tools=exact), ctx=ctx)
        backend._build_options()
        client = _ScriptedClient(*messages)
        cast(Any, backend)._client = client
        return backend, client, fake

    @staticmethod
    def _init(*tools: str) -> SystemMessage:
        return SystemMessage(subtype="init", data={"session_id": "s", "tools": list(tools)})

    @staticmethod
    def _answer() -> AssistantMessage:
        return AssistantMessage(content=[TextBlock(text="答え")], model="m")

    @staticmethod
    def _result(**fields: Any) -> ResultMessage:
        base: dict[str, Any] = {"subtype": "success", "is_error": False, "result": "答え"}
        return ResultMessage(duration_ms=1, duration_api_ms=1, num_turns=1, session_id="s", **(base | fields))

    @pytest.mark.asyncio
    async def test_the_given_tools_pass(self, monkeypatch):
        backend, _, fake = self._run(monkeypatch, self._init("mcp__project__search"), self._answer(), self._result())
        assert (await backend._collect_result()).text == "答え"
        assert [e for e in fake.events if e["name"] == "backend_failure"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tools", "unexpected", "missing"),
        [
            (("mcp__project__search", "Read"), ["Read"], []),
            (("mcp__project__search", "mcp__slack__post"), ["mcp__slack__post"], []),
            ((), [], ["mcp__project__search"]),
        ],
    )
    async def test_any_difference_stops_before_the_answer(self, monkeypatch, tools, unexpected, missing):
        backend, client, fake = self._run(monkeypatch, self._init(*tools), self._answer(), self._result())
        with pytest.raises(BackendFailure) as caught:
            await backend._collect_result()
        assert caught.value.reason == "unexpected_tools"
        assert client.read == ["SystemMessage"]
        (failure,) = [e for e in fake.events if e["name"] == "backend_failure"]
        assert (failure["reason"], failure["unexpected"], failure["missing"]) == (
            "unexpected_tools",
            unexpected,
            missing,
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("data", [None, {"session_id": "s"}, {"session_id": "s", "tools": "Read"}])
    async def test_no_readable_list_stops(self, monkeypatch, data):
        first = [] if data is None else [SystemMessage(subtype="init", data=data)]
        backend, _, fake = self._run(monkeypatch, *first, self._answer(), self._result())
        with pytest.raises(BackendFailure) as caught:
            await backend._collect_result()
        assert caught.value.reason == "unexpected_tools"
        (failure,) = [e for e in fake.events if e["name"] == "backend_failure"]
        assert failure["tools_reported"] is False

    @pytest.mark.asyncio
    async def test_a_cli_error_before_the_list_keeps_its_own_reason(self, monkeypatch):
        failed = self._result(subtype="error_during_execution", is_error=True, result="API Error: 529 overloaded")
        backend, _, _ = self._run(monkeypatch, failed)
        with pytest.raises(Exception) as caught:
            await backend._collect_result()
        assert getattr(caught.value, "reason", None) != "unexpected_tools"

    @pytest.mark.asyncio
    async def test_other_stages_are_not_checked(self, monkeypatch):
        messages = (self._init("Read", "mcp__slack__post"), self._answer(), self._result())
        backend, _, _ = self._run(monkeypatch, *messages, exact=False)
        assert (await backend._collect_result()).text == "答え"


class _FakeAssistantThenResultClient:
    """Yields an ``AssistantMessage`` (carrying the resolved model) then the
    terminal ``ResultMessage`` — the shape used to surface which model actually
    handled the turn when ``model_hint()`` returned ``None`` (#409)."""

    def __init__(self, *, model: str | None) -> None:
        self._model = model

    async def receive_response(self):
        if self._model is not None:
            yield AssistantMessage(content=[], model=self._model)
        yield ResultMessage(
            subtype="success",
            duration_ms=1,
            duration_api_ms=1,
            is_error=False,
            num_turns=1,
            session_id="s-1",
            result="done",
        )


def _notification(task_id: str = "bn1", status: str = "stopped") -> TaskNotificationMessage:
    return TaskNotificationMessage(
        subtype="task_notification",
        data={"subtype": "task_notification", "task_id": task_id, "status": status},
        task_id=task_id,
        status=cast(Any, status),
        output_file="/tmp/bn1.output",
        summary="No completion record was found for this background shell command from the previous session.",
        uuid="u-1",
        session_id="s-resume",
    )


_PROMPT_UUID = "p-uuid"
_REPLAY = UserMessage(content="前回の中断した作業を続けてください。", uuid=_PROMPT_UUID)


class _FakeTurnsClient:
    """``receive_response`` の呼び出しごとに 1 turn 分の message 列を返す。尽きたら stream 終了（空）。"""

    def __init__(self, *turns: list) -> None:
        self._turns = list(turns)
        self.calls = 0

    async def receive_response(self):
        self.calls += 1
        if not self._turns:
            return
        for message in self._turns.pop(0):
            yield message


class TestAnswerTurnCorrelation:
    """#2463: 自分の prompt の replay より後の ``ResultMessage`` だけを答えとして返す。

    message 列は 2026-10-14 の実測（CLI 2.1.233、背景 shell を残して max_turns 停止→resume、
    ``replay-user-messages``）を写す。通知ターンの空 result が実依頼より先に来る。
    """

    @pytest.fixture
    def runlog(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        return fake

    @staticmethod
    def _backend(*turns: list) -> tuple[ClaudeBackend, _FakeTurnsClient]:
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._prompt_uuid = _PROMPT_UUID
        client = _FakeTurnsClient(*turns)
        backend._client = cast(Any, client)
        return backend, client

    def test_options_request_prompt_replay(self):
        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub())._build_options()
        assert "replay-user-messages" in options.extra_args

    @pytest.mark.asyncio
    async def test_skips_notification_turn_and_returns_real_answer(self, runlog):
        backend, _ = self._backend(
            [_notification(), _INIT, _result(num_turns=0, result="", cost=0.0)],
            [_INIT, _REPLAY, AssistantMessage(content=[], model="m"), _result(num_turns=1, result="PONG", cost=0.0113)],
        )

        result = await backend._collect_result()

        assert result.text == "PONG"
        assert result.metrics.num_turns == 1
        assert result.metrics.total_cost_usd == pytest.approx(0.0113)
        # replay は tool block ではないので記録されない。
        assert result.tool_results == ()
        skipped = [e for e in runlog.events if e["name"] == "notification_turn_skipped"]
        assert skipped == [
            {
                "name": "notification_turn_skipped",
                "stage": "",
                "tasks": [{"task_id": "bn1", "status": "stopped"}],
                "num_turns": 0,
                "cost_usd": 0.0,
            }
        ]
        assert not [e for e in runlog.events if e["name"] == "prompt_replay_missing"]

    @pytest.mark.asyncio
    async def test_notification_turn_with_model_output_is_also_skipped(self, runlog):
        """通知ターンが API を呼んで何か答えても、prompt の replay 前なら答えではない。"""
        backend, _ = self._backend(
            [
                _notification(),
                _INIT,
                AssistantMessage(content=[], model="m"),
                _result(num_turns=1, result="ok", cost=0.01),
            ],
            [_INIT, _REPLAY, _result(num_turns=1, result="PONG", cost=0.01)],
        )

        result = await backend._collect_result()

        assert result.text == "PONG"

    @pytest.mark.asyncio
    async def test_stream_ending_after_skip_is_interruption_not_success(self, runlog):
        backend, _ = self._backend([_notification(), _INIT, _result(num_turns=0, result="", cost=0.0)])

        with pytest.raises(TurnResponseInterrupted) as excinfo:
            await backend._collect_result()

        assert excinfo.value.reason == "connection_interrupted"
        stopped = [e for e in runlog.events if e["name"] == "turn_connection_interrupted"]
        assert stopped and stopped[0]["cause"] == "stream_ended_after_notification_turn"
        assert stopped[0]["skipped_turns"] == 1

    @pytest.mark.asyncio
    async def test_notification_inside_answering_turn_is_not_skipped(self, runlog):
        """背景 task が依頼の turn の途中で終わった場合、その turn は答えそのもの。"""
        backend, client = self._backend(
            [_INIT, _REPLAY, _notification(status="completed"), _result(num_turns=3, result="done", cost=0.2)]
        )

        result = await backend._collect_result()

        assert result.text == "done"
        assert client.calls == 1

    @pytest.mark.asyncio
    async def test_missing_replay_without_notification_keeps_answer_and_records_it(self, runlog):
        """replay が来なくても通知の無い turn は従来どおり答えとして返す（待ち続けない）。"""
        backend, client = self._backend([_INIT, _result(num_turns=2, result="done", cost=0.1)])

        result = await backend._collect_result()

        assert result.text == "done"
        assert client.calls == 1
        missing = [e for e in runlog.events if e["name"] == "prompt_replay_missing"]
        assert missing and missing[0]["num_turns"] == 2


class TestResolvedModelCapture:
    """#409: ``TurnResult.model`` carries the model that actually ran the turn."""

    @pytest.mark.asyncio
    async def test_captures_model_from_first_assistant_message(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._client = _FakeAssistantThenResultClient(model="claude-sonnet-5")

        result = await backend._collect_result()
        assert result.model == "claude-sonnet-5"

    @pytest.mark.asyncio
    async def test_empty_when_no_assistant_message(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._client = _FakeAssistantThenResultClient(model=None)

        result = await backend._collect_result()
        assert result.model == ""


class _ToolUseBlockStub:
    """``_record_tool_use_block`` が読む属性だけ持つ SDK block の代役。"""

    def __init__(self, name: str, tool_input: dict, block_id: str = "tu_1") -> None:
        self.name = name
        self.input = tool_input
        self.id = block_id


class TestToolUseHintTruncation:
    """#1445 / #1998: RunLog / ``ToolUse`` は 80 字上限、観測 callback だけ切り詰め前の生値を受ける。

    #1998 で切り詰めの向きを変えた: 上限を超えたら**先頭ではなく末尾を残す**。この test の
    fixture がまさにその実例で、先頭 80 字を残す実装では ``20260101_kickoff.md`` が丸ごと
    落ちて「どのファイルを触ったか events.jsonl から特定できない」状態になっていた。
    切り詰め方の詳細は ``tests/services/llm/test_hints.py`` が持つ。
    """

    _LONG_PATH = (
        "/Users/tester/OneDrive - Example Holdings Co/Projects/dev_alpha/1_Communication/Minutes/20260101_kickoff.md"
    )

    def _record(self, tool_input: dict):
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        runlog = _FakeRunLog()
        seen: list[tuple[str, str]] = []
        backend.on_tool_use = lambda tool, hint: seen.append((tool, hint))
        tool_uses: list = []
        backend._record_tool_use_block(
            _ToolUseBlockStub("Read", tool_input),
            runlog=runlog,
            stage="listen",
            tool_uses=tool_uses,
            skill_tool_use_ids=set(),
        )
        return runlog, seen, tool_uses

    def test_callback_receives_untruncated_hint(self):
        assert len(self._LONG_PATH) > 80
        _runlog, seen, _tool_uses = self._record({"file_path": self._LONG_PATH})
        assert seen == [("Read", self._LONG_PATH)]

    def test_runlog_and_tool_use_keep_the_tail(self):
        runlog, _seen, tool_uses = self._record({"file_path": self._LONG_PATH})
        expected = recorded_hint(self._LONG_PATH)
        assert len(expected) == 80
        assert expected.endswith("/Minutes/20260101_kickoff.md"), "ファイル名が残っていない"
        assert runlog.events[0]["input_hint"] == expected
        assert tool_uses[0].input_hint == expected

    def test_empty_input_yields_empty_hint(self):
        runlog, seen, tool_uses = self._record({})
        assert seen == [("Read", "")]
        assert runlog.events[0]["input_hint"] == ""
        assert tool_uses[0].input_hint == ""


class TestActivitySuppressedToolHiddenFromCallback:
    """``StructuredOutput`` は答えの受け渡しなので観測 callback に流さない。RunLog には残す。"""

    def test_structured_output_is_recorded_but_not_surfaced(self):
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        runlog = _FakeRunLog()
        seen: list[tuple[str, str]] = []
        backend.on_tool_use = lambda tool, hint: seen.append((tool, hint))
        tool_uses: list = []
        backend._record_tool_use_block(
            _ToolUseBlockStub("StructuredOutput", {"advice": {}}),
            runlog=runlog,
            stage="listen",
            tool_uses=tool_uses,
            skill_tool_use_ids=set(),
        )
        assert seen == []
        assert runlog.events[0]["tool"] == "StructuredOutput"
        assert [t.name for t in tool_uses] == ["StructuredOutput"]


class TestToolResultCallback:
    """#2320: tool の結果も観測 callback（``on_tool_result``）に ``(本文の先頭, is_error)`` で届く。"""

    def _run(self, tool: str):
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        runlog = _FakeRunLog()
        seen: list[tuple[str, bool]] = []
        backend.on_tool_result = lambda preview, is_error: seen.append((preview, is_error))
        backend._record_tool_use_block(
            _ToolUseBlockStub(tool, {"command": "ls"}),
            runlog=runlog,
            stage="listen",
            tool_uses=[],
            skill_tool_use_ids=set(),
        )
        backend._record_tool_result_block(
            _ToolResultBlockStub("No such file", is_error=True),
            runlog=runlog,
            stage="listen",
            tool_results=[],
            skill_tool_use_ids=set(),
        )
        return seen

    def test_result_reaches_the_callback(self):
        assert self._run("Bash") == [("No such file", True)]

    def test_result_of_a_suppressed_tool_is_hidden(self):
        assert self._run("StructuredOutput") == []


class _ToolResultBlockStub:
    """``_record_tool_result_block`` が読む属性だけ持つ SDK block の代役。"""

    def __init__(self, content: object, *, tool_use_id: str = "tu_1", is_error: bool = False) -> None:
        self.tool_use_id = tool_use_id
        self.content = content
        self.is_error = is_error


class TestSkillUnresolvedDetection:
    """#1568: core skill を解決できなかった turn を completed のまま通さない。

    ``Unknown skill`` は例外でも ``is_error`` でもないので、tool_result の content を
    見る以外に観測手段が無い（``runlog_bridge`` のコメント参照）。
    """

    def _record(self, content: object, *, tool: str = "Skill", skill_names=("meeting-minutes",)):
        backend = ClaudeBackend(spec=_spec(skill_names=skill_names), ctx=_CtxStub())
        runlog = _FakeRunLog()
        tool_uses: list = []
        skill_ids: set[str] = set()
        backend._record_tool_use_block(
            _ToolUseBlockStub(tool, {}, block_id="tu_skill"),
            runlog=runlog,
            stage="post-meeting",
            tool_uses=tool_uses,
            skill_tool_use_ids=skill_ids,
        )
        backend._record_tool_result_block(
            _ToolResultBlockStub(content, tool_use_id="tu_skill"),
            runlog=runlog,
            stage="post-meeting",
            tool_results=[],
            skill_tool_use_ids=skill_ids,
        )
        return runlog

    def _skill_events(self, runlog) -> list[dict]:
        return [e for e in runlog.events if e["name"] == "skill_unresolved"]

    def test_emits_one_error_event_naming_the_skill(self):
        runlog = self._record("Unknown skill: meeting-minutes")
        events = self._skill_events(runlog)
        assert len(events) == 1
        assert events[0]["level"] == "error"
        assert events[0]["stage"] == "post-meeting"
        assert events[0]["skill"] == "meeting-minutes"

    def test_core_skill_is_distinguished_from_hand_placed(self):
        core = self._record("Unknown skill: meeting-minutes", skill_names=("meeting-minutes",))
        assert self._skill_events(core)[0]["core"] is True
        assert core.skill_unresolved == [
            {"reason": "skill_unresolved", "skill": "meeting-minutes", "stage": "post-meeting"}
        ]

        hand_placed = self._record("Unknown skill: my-own-skill", skill_names=("meeting-minutes",))
        assert self._skill_events(hand_placed)[0]["core"] is False
        # 手置き skill はイベントだけ残し run を failed にしない（#1483 の設計どおりの挙動）。
        assert hand_placed.skill_unresolved == []

    def test_detection_reads_the_untruncated_content(self):
        """``content_preview`` は 120 字で切れるが、skill 名は完全なまま拾う（AC-8）."""
        long_name = "a" * 130
        runlog = self._record(f"Unknown skill: {long_name}", skill_names=(long_name,))
        assert self._skill_events(runlog)[0]["skill"] == long_name

    def test_existing_tool_result_event_is_unchanged(self):
        """既存の tool_result 行の形（is_error / level / content_preview）を壊さない（AC-9）."""
        runlog = self._record("Unknown skill: meeting-minutes")
        tool_results = [e for e in runlog.events if e["name"] == "tool_result"]
        assert len(tool_results) == 1
        assert tool_results[0]["is_error"] is False
        assert tool_results[0]["level"] == "info"
        assert tool_results[0]["content_preview"] == "Unknown skill: meeting-minutes"

    def test_successful_skill_launch_is_silent(self):
        runlog = self._record("Launching skill: meeting-minutes")
        assert self._skill_events(runlog) == []
        assert runlog.skill_unresolved == []

    def test_other_tools_carrying_the_signature_are_ignored(self):
        """本 Issue の本文や events.jsonl を読ませる turn は、この文字列を運ぶ（偽陽性、AC-6）."""
        runlog = self._record("Unknown skill: meeting-minutes", tool="Read")
        assert self._skill_events(runlog) == []
        assert runlog.skill_unresolved == []

    def test_turn_without_any_skill_call_is_silent(self):
        runlog = self._record("total 24\ndrwxr-xr-x  5 tester staff", tool="Bash")
        assert self._skill_events(runlog) == []

    def test_run_does_not_claim_completed_alone(self, tmp_path):
        """観測点から summary.json まで通しで（本物の RunLog を使う）。LLM は 0 ターン。"""
        import json

        from doggies.services.runlog import RunLog

        backend = ClaudeBackend(spec=_spec(skill_names=("meeting-minutes",)), ctx=_CtxStub())
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting-minutes") as runlog:
            tool_uses: list = []
            skill_ids: set[str] = set()
            backend._record_tool_use_block(
                _ToolUseBlockStub("Skill", {}, block_id="tu_skill"),
                runlog=runlog,
                stage="post-meeting",
                tool_uses=tool_uses,
                skill_tool_use_ids=skill_ids,
            )
            backend._record_tool_result_block(
                _ToolResultBlockStub("Unknown skill: meeting-minutes", tool_use_id="tu_skill"),
                runlog=runlog,
                stage="post-meeting",
                tool_results=[],
                skill_tool_use_ids=skill_ids,
            )

        summary = json.loads(runlog.summary_path.read_text(encoding="utf-8"))
        assert summary["status"] == "failed"
        assert summary["failed_reasons"] == [
            {"reason": "skill_unresolved", "skill": "meeting-minutes", "stage": "post-meeting"}
        ]
        events = [
            json.loads(line) for line in runlog.events_path.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
        assert [e["event"] for e in events if e["event"] == "skill_unresolved"] == ["skill_unresolved"]


class TestMergeEnvCarriesTheDoggiesOwnedToken:
    """host 上で動く doctor の診断ターンでも doggies 所有の OAuth が届く。"""

    @pytest.fixture(autouse=True)
    def _keychain(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from doggies.services.llm import auth

        monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
        monkeypatch.setattr(auth.sys, "platform", "darwin")
        monkeypatch.setattr(auth.confinement, "is_confined", lambda: False)
        monkeypatch.setattr(auth, "_read_keychain_token", lambda: "sk-ant-oat01-from-keychain")

    def test_token_is_injected_when_the_shell_has_none(self):
        env = ClaudeBackend._merge_env({})

        assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat01-from-keychain"

    def test_ctx_overrides_still_win(self):
        """呼び出し側の明示指定は従来どおり最優先（``overrides`` の意味を変えない）。"""
        env = ClaudeBackend._merge_env({"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-explicit"})

        assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat01-explicit"


class TestResultErrorHandling:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["connect", "receive"])
    @pytest.mark.parametrize("has_runlog", [True, False])
    @pytest.mark.parametrize(
        "data",
        [
            {
                "subtype": "error_during_execution",
                "terminal_reason": "api_error",
                "api_error_status": 529,
                "errors": [" overloaded ", ""],
            },
            {},
        ],
    )
    async def test_terminal_diagnostics(self, path, has_runlog, data, tmp_path, monkeypatch):
        import doggies.services.runlog as runlog_mod

        error = ResultError("CLI failed", data=data, exit_code=1)
        fake = _FakeRunLog(stderr_path=tmp_path / "claude-stderr.log") if has_runlog else None
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)

        class Client(_FakeConnectCrashClient):
            async def __aenter__(self):
                raise error

            async def receive_response(self):
                if False:
                    yield
                raise error

        monkeypatch.setattr(claude_module, "ClaudeSDKClient", Client)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._stderr_tail = ["captured crash reason"]
        backend._client = Client()
        with pytest.raises(RuntimeError) as caught:
            if path == "connect":
                await backend.__aenter__()
            else:
                await backend._collect_result()
        assert caught.value.__cause__ is error
        message = str(caught.value)
        assert "captured crash reason" in message
        for key in ("subtype", "terminal_reason", "api_error_status", "errors", "exit_code"):
            value = getattr(error, key)
            assert f"{key}: {value if value is not None else '未提供'}" in message
        if fake is not None:
            assert str(fake.claude_stderr_path) in message
            events = [event for event in fake.events if event["name"] == "turn_process_error"]
            assert len(events) == 1
            assert events[0] == {
                "name": "turn_process_error",
                "stage": "",
                "level": "error",
                "subtype": error.subtype,
                "terminal_reason": error.terminal_reason,
                "api_error_status": error.api_error_status,
                "errors": error.errors,
                "exit_code": 1,
            }
        else:
            assert "full log:" not in message

    def test_options_keep_slash_command_interpretation(self, monkeypatch):
        original = claude_module.ClaudeAgentOptions
        captured = {}

        def capture(**kwargs):
            captured.update(kwargs)
            return original(**kwargs)

        monkeypatch.setattr(claude_module, "ClaudeAgentOptions", capture)
        options = ClaudeBackend(spec=_spec(), ctx=_CtxStub())._build_options()
        assert "verbatim_prompts" not in captured
        assert options.verbatim_prompts is False


class TestRecordsFullInputAndAssistantText:
    """#2479: ``tool_use.input`` に入力の全文、``assistant_text`` に LLM 自身の文を残す。

    本物の ``RunLog`` に書かせ、``events.jsonl`` を読み直して確かめる（行が JSON として読めること自体が
    契約の一部 — ``event_sync`` は ``OSError`` しか捕まえない）。
    """

    _CONTENT = "".join(f"slide_{i:04d} = add_textbox(left=1, top=2, text='見出し {i}')\n" for i in range(200))

    @staticmethod
    def _events(tmp_path: Path, *messages: object) -> list[dict]:
        import json

        from doggies.services.runlog import RunLog

        runlog = RunLog(cwd=tmp_path, dog="husky", run_kind="chat")
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        for message in messages:
            backend._record_message_blocks(
                message,
                runlog=runlog,
                stage="chat",
                tool_uses=[],
                skill_tool_use_ids=set(),
                tool_results=[],
            )
        lines = runlog.events_path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    @staticmethod
    def _assistant(*blocks: TextBlock | ThinkingBlock | ToolUseBlock) -> AssistantMessage:
        return AssistantMessage(content=list(blocks), model="claude-test")

    def test_write_keeps_the_whole_content(self, tmp_path: Path):
        """AC-1: 10 KB の本文が ``input.content`` に完全一致で残り、``input_hint`` は従来どおり。"""
        assert len(self._CONTENT.encode("utf-8")) > 10_000
        path = "/Users/tester/projects/20260101_synthetic/3_Work/deck/build_deck_with_a_long_file_name.py"
        events = self._events(
            tmp_path,
            self._assistant(ToolUseBlock(id="tu_1", name="Write", input={"file_path": path, "content": self._CONTENT})),
        )
        (tool_use,) = [e for e in events if e["event"] == "tool_use"]
        assert tool_use["payload"]["input"] == {"file_path": path, "content": self._CONTENT}
        assert tool_use["payload"]["input_hint"] == recorded_hint(path)
        assert "input_truncated" not in tool_use["payload"]

    def test_edit_keeps_old_and_new_strings(self, tmp_path: Path):
        """AC-2"""
        edit = {"file_path": "/tmp/deck.py", "old_string": "font_size=40\n" * 50, "new_string": "font_size=28\n" * 50}
        events = self._events(tmp_path, self._assistant(ToolUseBlock(id="tu_1", name="Edit", input=edit)))
        (tool_use,) = [e for e in events if e["event"] == "tool_use"]
        assert tool_use["payload"]["input"] == edit

    def test_oversized_input_is_capped_and_the_line_stays_json(self, tmp_path: Path):
        """AC-3: 実際の ``events.jsonl`` の行で、``input`` が上限以内・``file_path`` は全文・目印付き。"""
        import json

        old = "x" * (300 * 1024)
        events = self._events(
            tmp_path,
            self._assistant(
                ToolUseBlock(
                    id="tu_1", name="Edit", input={"file_path": "/tmp/a.py", "old_string": old, "new_string": "y"}
                )
            ),
        )
        (tool_use,) = [e for e in events if e["event"] == "tool_use"]
        payload = tool_use["payload"]
        assert len(json.dumps(payload["input"], ensure_ascii=False).encode("utf-8")) <= 256 * 1024
        assert payload["input"]["file_path"] == "/tmp/a.py"
        assert payload["input"]["old_string"].startswith("x" * 1000)
        assert "…[truncated " in payload["input"]["old_string"]
        assert payload["input_truncated"] is True
        assert payload["input_bytes"] > 300 * 1024

    def test_assistant_text_is_recorded_in_order_and_user_text_is_not(self, tmp_path: Path):
        """AC-6: 文 → tool_use → 文 の順で残る。``UserMessage`` の文は残らない。"""
        long_text = "タイトルが 2 行に折り返している。" * 300
        events = self._events(
            tmp_path,
            self._assistant(
                TextBlock(text="描画を確認します。"),
                ToolUseBlock(id="tu_1", name="Read", input={"file_path": "/tmp/slide-1.png"}),
            ),
            UserMessage(content=[TextBlock(text="利用者側の文"), ToolResultBlock(tool_use_id="tu_1", content="ok")]),
            self._assistant(TextBlock(text=long_text)),
        )
        recorded = [
            (e["event"], e["payload"].get("text")) for e in events if e["event"] in ("assistant_text", "tool_use")
        ]
        assert recorded == [("assistant_text", "描画を確認します。"), ("tool_use", None), ("assistant_text", long_text)]
        assert all("利用者側の文" not in json_line for json_line in map(str, events))

    def test_thinking_is_not_recorded(self, tmp_path: Path):
        """AC-7: 思考は残らず、他のブロックの記録は変わらない。"""
        events = self._events(
            tmp_path,
            self._assistant(
                ThinkingBlock(thinking="内部の思考", signature="sig"),
                TextBlock(text="直します。"),
                ToolUseBlock(id="tu_1", name="Bash", input={"command": "python build.py"}),
            ),
        )
        assert [e["event"] for e in events] == ["assistant_text", "tool_use"]
        assert "内部の思考" not in str(events)

    def test_image_read_keeps_path_and_result_stays_a_preview(self, tmp_path: Path):
        """AC-10: 画像の Read は ``input.file_path`` を持ち、``tool_result`` は 120 文字のプレビューだけ。"""
        image_block = [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 50_000}}]
        events = self._events(
            tmp_path,
            self._assistant(ToolUseBlock(id="tu_1", name="Read", input={"file_path": "/tmp/slide-1.png"})),
            UserMessage(content=[ToolResultBlock(tool_use_id="tu_1", content=image_block)]),
        )
        tool_use = next(e for e in events if e["event"] == "tool_use")
        tool_result = next(e for e in events if e["event"] == "tool_result")
        assert tool_use["payload"]["input"] == {"file_path": "/tmp/slide-1.png"}
        assert len(tool_result["payload"]["content_preview"]) <= 120
        assert "A" * 200 not in str(tool_result)


class _ResumeCtx(_CtxStub):
    def __init__(self, session_id: str) -> None:
        super().__init__()
        self._session_id = session_id

    def extra_args(self) -> dict[str, str | None]:
        return {"resume": self._session_id}


class TestResumeStateMissing:
    """#2610: CLI が ``No conversation found`` を返したら理由付きで止め、``resume_state_missing`` を残す。"""

    _SID = "e49098eb-10a7-4619-85cb-475949ae4bea"

    @pytest.mark.asyncio
    async def test_resume_starts_the_cli_without_checking_its_files(self, monkeypatch):
        """CLI の記録の置き方に依存した事前確認はしない（正常な会話を止めない）。"""
        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        started: list[object] = []

        class Client(_FakeConnectCrashClient):
            async def __aenter__(self):
                started.append(self._options)
                return self

        monkeypatch.setattr(claude_module, "ClaudeSDKClient", Client)
        backend = ClaudeBackend(spec=_spec(), ctx=_ResumeCtx(self._SID))

        await backend.__aenter__()

        assert len(started) == 1
        assert backend._resume_session_id == self._SID

    @pytest.mark.asyncio
    async def test_cli_error_is_classified_the_same(self, tmp_path, monkeypatch):
        """[LOGIC] AC-6: 実行中の ``No conversation found``（``ResultError.errors``）も同じ分類になる。"""
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog(stderr_path=tmp_path / "claude-stderr.log")
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        raw = f"No conversation found with session ID: {self._SID}"
        error = ResultError("CLI failed", data={"subtype": "error_during_execution", "errors": [raw]}, exit_code=1)

        class Client(_FakeConnectCrashClient):
            async def receive_response(self):
                if False:
                    yield
                raise error

        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._resume_session_id = self._SID
        backend._client = cast(Any, Client())

        with pytest.raises(ResumeStateMissing) as caught:
            await backend._collect_result()

        assert caught.value.__cause__ is error
        assert "新しい会話を始めてください" in str(caught.value)
        assert self._SID not in str(caught.value)  # 内部 ID だけのエラーにしない
        names = [e["name"] for e in fake.events]
        assert "turn_process_error" in names  # 生の記録も残す
        [event] = [e for e in fake.events if e["name"] == "resume_state_missing"]
        assert event["backend"] == "claude"
        assert event["cli_message"] == raw
        assert event["session_id"] == self._SID
        assert event["next_action"] == "new_conversation"

    @pytest.mark.asyncio
    async def test_error_result_text_is_classified_the_same(self, monkeypatch):
        """[LOGIC] AC-6: ``is_error`` の結果本文に出た場合も同じ分類になる。"""
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        raw = f"No conversation found with session ID: {self._SID}"
        backend._client = _result_client(is_error=True, result=raw)

        with pytest.raises(ResumeStateMissing):
            await backend._collect_result()

        [event] = [e for e in fake.events if e["name"] == "resume_state_missing"]
        assert event["cli_message"] == raw


class _FakeContextClient:
    """``compact_boundary`` を 1 件流してから答えを返し、``get_context_usage`` の挙動を差し替えられる fake（#2667）。"""

    def __init__(self, *, usage: dict | None = None, error: Exception | None = None, hang: bool = False) -> None:
        self._usage = usage
        self._error = error
        self._hang = hang
        self.context_calls = 0

    async def receive_response(self):
        from claude_agent_sdk import SystemMessage

        yield SystemMessage(
            subtype="compact_boundary",
            data={
                "type": "system",
                "subtype": "compact_boundary",
                "session_id": "s-ctx",
                "compact_metadata": {
                    "trigger": "auto",
                    "pre_tokens": 180000,
                    "post_tokens": 12000,
                    "user_context": "秘密の要約",
                },
            },
        )
        yield ResultMessage(
            subtype="success",
            duration_ms=49,
            duration_api_ms=10,
            is_error=False,
            num_turns=1,
            session_id="s-ctx",
            stop_reason="stop_sequence",
            result="答え",
            total_cost_usd=0.1,
            usage={"input_tokens": 1, "output_tokens": 1},
        )

    async def get_context_usage(self):
        import asyncio

        self.context_calls += 1
        if self._hang:
            await asyncio.sleep(1)
        if self._error is not None:
            raise self._error
        return self._usage


_CONTEXT_RESPONSE = {
    "categories": [{"name": "messages", "tokens": 70000}],
    "totalTokens": 72000,
    "maxTokens": 967000,
    "rawMaxTokens": 1000000,
    "percentage": 7.4,
    "model": "claude-opus-5-5",
    "isAutoCompactEnabled": True,
    "autoCompactThreshold": 967000,
    "memoryFiles": [{"path": "/secret/CLAUDE.md"}],
    "mcpTools": [],
    "agents": [],
    "gridRows": [],
}


class TestContextUsageObservation:
    """#2667: turn 末の文脈量と圧縮境界を RunLog に残す。取れなくても turn は失敗しない。"""

    def _backend(self, monkeypatch, client) -> tuple[ClaudeBackend, _FakeRunLog]:
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._client = client
        return backend, fake

    @pytest.mark.asyncio
    async def test_context_usage_keeps_numbers_and_names_dropped_fields(self, monkeypatch):
        """[LOGIC] AC-1: 数値と model だけを残し、categories 等は名前だけ残す。"""
        client = _FakeContextClient(usage=_CONTEXT_RESPONSE)
        backend, fake = self._backend(monkeypatch, client)

        result = await backend._collect_result()

        assert result.text == "答え"
        assert client.context_calls == 1
        usage = next(e for e in fake.events if e["name"] == "context_usage")
        assert usage == {
            "name": "context_usage",
            "stage": "",
            "available": True,
            "total_tokens": 72000,
            "max_tokens": 967000,
            "raw_max_tokens": 1000000,
            "percentage": 7.4,
            "model": "claude-opus-5-5",
            "auto_compact_enabled": True,
            "auto_compact_threshold": 967000,
            "dropped_fields": ["agents", "categories", "gridRows", "mcpTools", "memoryFiles"],
        }
        assert "/secret/CLAUDE.md" not in str(fake.events)

    @pytest.mark.asyncio
    async def test_context_usage_without_threshold_is_still_available(self, monkeypatch):
        """[LOGIC] AC-1: ``autoCompactThreshold`` は SDK 型で optional。無くても取得成功。"""
        response = {k: v for k, v in _CONTEXT_RESPONSE.items() if k != "autoCompactThreshold"}
        backend, fake = self._backend(monkeypatch, _FakeContextClient(usage=response))

        await backend._collect_result()

        usage = next(e for e in fake.events if e["name"] == "context_usage")
        assert usage["available"] is True
        assert "auto_compact_threshold" not in usage

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", ["error", "hang", "not_a_dict"])
    async def test_context_usage_failure_is_named_and_turn_succeeds(self, monkeypatch, failure):
        """[LOGIC] AC-1: 取得失敗（例外・timeout・型違い）は ``available: false`` と名前で残り、答えはそのまま返る。"""
        import doggies.services.llm.backend.claude as claude_mod
        from claude_agent_sdk import CLIConnectionError

        monkeypatch.setattr(claude_mod, "_CONTEXT_USAGE_TIMEOUT_S", 0.01)
        client = {
            "error": lambda: _FakeContextClient(error=CLIConnectionError("closed")),
            "hang": lambda: _FakeContextClient(hang=True),
            "not_a_dict": lambda: _FakeContextClient(usage=cast(Any, "oops")),
        }[failure]()
        backend, fake = self._backend(monkeypatch, client)

        result = await backend._collect_result()

        assert result.text == "答え"
        usage = next(e for e in fake.events if e["name"] == "context_usage")
        assert usage == {
            "name": "context_usage",
            "stage": "",
            "level": "warning",
            "available": False,
            "cause": {"error": "CLIConnectionError", "hang": "TimeoutError", "not_a_dict": "TypeError"}[failure],
        }

    @pytest.mark.asyncio
    async def test_compact_boundary_is_recorded_without_user_context(self, monkeypatch):
        """[LOGIC] AC-2: 圧縮境界は trigger と token 数だけ残り、``user_context`` は名前だけ残る。"""
        backend, fake = self._backend(monkeypatch, _FakeContextClient(usage=_CONTEXT_RESPONSE))

        await backend._collect_result()

        compacted = [e for e in fake.events if e["name"] == "context_compacted"]
        assert compacted == [
            {
                "name": "context_compacted",
                "stage": "",
                "trigger": "auto",
                "pre_tokens": 180000,
                "post_tokens": 12000,
                "dropped_fields": ["user_context"],
                "missing_fields": [],
            }
        ]
        assert "秘密の要約" not in str(fake.events)

    @pytest.mark.asyncio
    async def test_no_runlog_skips_context_usage(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        client = _FakeContextClient(usage=_CONTEXT_RESPONSE)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._client = cast(Any, client)

        result = await backend._collect_result()

        assert result.text == "答え"
        assert client.context_calls == 0


class _FakeInterruptClient(_FakeTurnsClient):
    def __init__(self, *turns: list) -> None:
        super().__init__(*turns)
        self.events: list[str] = []
        # ``query()`` の最中（prompt を CLI へ書いている間）に停止要求が来る窓を再現する（#2673 / #2684）。
        self.on_query: "Callable[[], Awaitable[None]] | None" = None

    async def query(self, prompt: object) -> None:
        if self.on_query is not None:
            await self.on_query()
        self.events.append("query")

    async def interrupt(self) -> None:
        self.events.append("interrupt")


class TestLimitStopPartialText:
    """#2707 AC-1: 上限停止の例外は、止まるまでに書いた本人の発言を ``partial_text`` に持つ。"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("subtype", "limit_name"), [("error_max_budget_usd", "max_cost_usd"), ("error_max_turns", "max_turns")]
    )
    async def test_limit_stop_carries_only_root_text(self, monkeypatch, subtype, limit_name):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._client = cast(
            Any,
            _FakeTurnsClient(
                [
                    _INIT,
                    AssistantMessage(content=[TextBlock(text="一段目")], model="m"),
                    AssistantMessage(content=[TextBlock(text="子の発言")], model="m", parent_tool_use_id="toolu_1"),
                    AssistantMessage(content=[TextBlock(text="二段目")], model="m"),
                    ResultMessage(
                        subtype=subtype,
                        duration_ms=1,
                        duration_api_ms=1,
                        is_error=True,
                        num_turns=3,
                        session_id="s-resume",
                        result=None,
                    ),
                ]
            ),
        )

        with pytest.raises(TurnBudgetExhausted) as excinfo:
            await backend._collect_result()

        assert excinfo.value.limit_name == limit_name
        assert excinfo.value.partial_text == "一段目\n\n二段目"


class TestInterrupt:
    """#2673: 停止要求の後の実行中エラーは失敗ではなく、途中の応答を持つ「止めた」結果として返す。"""

    @pytest.fixture
    def runlog(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        return fake

    @staticmethod
    def _backend(*turns: list) -> tuple[ClaudeBackend, _FakeInterruptClient]:
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        client = _FakeInterruptClient(*turns)
        backend._client = cast(Any, client)
        return backend, client

    @pytest.mark.asyncio
    async def test_interrupted_turn_returns_partial_text(self, runlog):
        backend, client = self._backend([])
        backend._prompt_sent = True
        backend._prompt_uuid = _PROMPT_UUID
        await backend.interrupt()
        client._turns = [
            [
                _INIT,
                _REPLAY,
                AssistantMessage(content=[TextBlock(text="途中まで")], model="m"),
                _interrupted_result(terminal_reason="aborted_tools"),
            ]
        ]

        result = await backend._collect_result()

        assert client.events == ["interrupt"]
        assert result.stopped is True
        assert result.text == "途中まで"
        assert result.session_id == "s-resume"
        event = next(e for e in runlog.events if e["name"] == "turn_interrupted")
        assert event["terminal_reason"] == "aborted_tools"

    @pytest.mark.asyncio
    async def test_interrupted_partial_text_excludes_child_agent_text(self, runlog):
        """#2707 AC-2: 子 agent（``parent_tool_use_id`` あり）の発言は途中の答えに入れず、RunLog にだけ残す。"""
        backend, _client = self._backend([])
        backend._prompt_sent = True
        backend._prompt_uuid = _PROMPT_UUID
        await backend.interrupt()
        _client._turns = [
            [
                _INIT,
                _REPLAY,
                AssistantMessage(content=[TextBlock(text="本人")], model="m"),
                AssistantMessage(content=[TextBlock(text="子の独り言")], model="m", parent_tool_use_id="toolu_1"),
                _interrupted_result(),
            ]
        ]

        result = await backend._collect_result()

        assert result.stopped is True and result.text == "本人"
        assert [e["text"] for e in runlog.events if e["name"] == "assistant_text"] == ["本人", "子の独り言"]

    @pytest.mark.asyncio
    async def test_interrupt_while_prompt_is_being_sent_stops_right_after_query(self, runlog):
        backend, client = self._backend([_INIT, _interrupted_result()])
        client.on_query = backend.interrupt  # まだ ``_prompt_sent`` が立っていない窓
        result = await backend.turn("依頼")

        assert client.events == ["query", "interrupt"]
        assert result.stopped is True and result.text == ""
        assert [e["name"] for e in runlog.events if e["name"] == "prompt_sent"] == ["prompt_sent"]

    @pytest.mark.asyncio
    async def test_stop_flags_do_not_carry_into_the_next_turn(self, runlog):
        """#2684 D4: 止めたターンの要求は、同じ接続の次のターンを ``query()`` 直後に止めない。"""
        backend, client = self._backend(
            [_INIT, _interrupted_result()],
            [
                _INIT,
                AssistantMessage(content=[TextBlock(text="続き")], model="m"),
                _result(num_turns=1, result="続き", cost=0.0),
            ],
        )
        client.on_query = backend.interrupt
        first = await backend.turn("止める")
        assert first.stopped is True and client.events == ["query", "interrupt"]

        client.on_query = None
        second = await backend.turn("続き")

        assert second.stopped is False and second.text == "続き"
        assert client.events == ["query", "interrupt", "query"]

    @pytest.mark.asyncio
    async def test_execution_error_without_stop_request_stays_a_failure(self, runlog):
        backend, _ = self._backend([_INIT, _interrupted_result()])
        with pytest.raises(TurnErrorResult):
            await backend._collect_result()


class TestResponseStream:
    @pytest.fixture
    def runlog(self, monkeypatch):
        import doggies.services.runlog as mod

        log = _FakeRunLog()
        monkeypatch.setattr(mod, "current_runlog", lambda: log)
        return log

    @staticmethod
    def backend(*turns, enabled=True):
        backend = ClaudeBackend(spec=replace(_spec(), requires_response_stream=enabled), ctx=_CtxStub())
        backend._prompt_uuid = _PROMPT_UUID
        backend._client = cast(Any, _FakeTurnsClient(*turns))
        return backend

    @staticmethod
    def events(log):
        return [e for e in log.events if e["name"].startswith("response_")]

    @pytest.mark.asyncio
    async def test_live_deltas_complete_once_with_identity(self, runlog):
        backend = self.backend()

        class Client:
            async def receive_response(self):
                for message in [_REPLAY, *_text_stream("hel")]:
                    yield message
                assert TestResponseStream.events(runlog)[-1]["text"] == "hel"  # before completion
                yield _partial("content_block_delta", index=0, delta={"type": "text_delta", "text": "lo"})
                yield _text_done()
                yield _partial("message_stop")
                yield _result(num_turns=1, result="hello", cost=0)

        backend._client = cast(Any, Client())
        result = await backend._collect_result()
        events = self.events(runlog)
        assert [e["seq"] for e in events] == list(range(len(events)))
        assert {e["response_id"] for e in events} == {_PROMPT_UUID}
        assert "".join(e["text"] for e in events if e["name"] == "response_text_delta") == result.text == "hello"
        assert [e["name"] for e in events] == [
            "response_started",
            "response_text_delta",
            "response_text_delta",
            "response_text_done",
            "response_finished",
        ]
        assert events[-1]["outcome"] == "completed"
        assert events[-1]["final_message_id"] == "msg-main"

    @pytest.mark.asyncio
    async def test_notification_replay_children_thinking_and_auxiliary_excluded(self, runlog):
        backend = self.backend(
            [_notification(), *_text_stream("background"), _result(num_turns=1, result="background", cost=0)],
            [
                UserMessage(content="wrong prompt", uuid="wrong"),
                *_text_stream("unrelated"),
                _REPLAY,
                *_text_stream("child", message_id="child", parent="tool-1"),
                _text_done("child", message_id="child", parent="tool-1"),
                _partial("content_block_delta", index=1, delta={"type": "thinking_delta", "thinking": "secret"}),
                *_text_stream(),
                _text_done(),
                _result(num_turns=1, result="hello", cost=0),
            ],
        )
        await backend._collect_result()
        before = self.events(runlog)
        aux = self.backend(
            [_REPLAY, *_text_stream("digest"), _text_done("digest"), _result(num_turns=1, result="digest", cost=0)],
            enabled=False,
        )
        await aux._collect_result()
        assert self.events(runlog) == before
        assert [e["text"] for e in before if e["name"] == "response_text_delta"] == ["hello"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ending", ["stop", "eof", "process", "cancel", "error"])
    async def test_partial_text_survives_every_termination(self, runlog, ending):
        import asyncio

        backend = self.backend()
        backend._interrupt_requested = ending == "stop"

        class Client:
            async def receive_response(self):
                for message in [_REPLAY, *_text_stream("partial")]:
                    yield message
                if ending == "stop":
                    yield _interrupted_result()
                elif ending == "process":
                    raise ProcessError("broken", exit_code=1)
                elif ending == "cancel":
                    raise asyncio.CancelledError()
                elif ending == "error":
                    yield replace(_result(num_turns=1, result="failure", cost=0), is_error=True)

        backend._client = cast(Any, Client())
        if ending == "stop":
            result = await backend._collect_result()
            assert result.stopped and result.text == "partial"
        else:
            with pytest.raises((RuntimeError, asyncio.CancelledError)):
                await backend._collect_result()
        terminal = [e for e in self.events(runlog) if e["name"] == "response_finished"]
        assert len(terminal) == 1
        assert terminal[0]["text"] == "partial"
        assert terminal[0]["outcome"] == ("stopped" if ending == "stop" else "failed")

    @pytest.mark.asyncio
    async def test_missing_deltas_are_filled_and_completed_snapshot_not_appended_twice(self, runlog):
        backend = self.backend(
            [_REPLAY, *_text_stream("hel"), _text_done(), _text_done(), _result(num_turns=1, result="hello", cost=0)]
        )
        await backend._collect_result()
        events = self.events(runlog)
        assert [e["text"] for e in events if e["name"] == "response_text_delta"] == ["hel", "lo"]
        assert len([e for e in events if e["name"] == "response_text_done"]) == 1

    @pytest.mark.asyncio
    async def test_snapshot_conflict_fails_without_erasing_partial(self, runlog):
        backend = self.backend([_REPLAY, *_text_stream("hello"), _text_done("different")])
        with pytest.raises(RuntimeError, match="response_snapshot_conflict"):
            await backend._collect_result()
        assert self.events(runlog)[-1]["text"] == "hello"
        assert self.events(runlog)[-1]["outcome"] == "failed"

    @pytest.mark.asyncio
    async def test_missing_replay_fails_closed(self, runlog):
        backend = self.backend([*_text_stream(), _text_done(), _result(num_turns=1, result="hello", cost=0)])
        with pytest.raises(TurnResponseInterrupted, match="missing_prompt_replay"):
            await backend._collect_result()
        assert [e["name"] for e in self.events(runlog)] == ["response_started", "response_finished"]

    def test_partial_output_is_explicit_opt_in(self):
        assert self.backend(enabled=False)._build_options().include_partial_messages is False
        assert self.backend()._build_options().include_partial_messages is True

    @pytest.mark.asyncio
    async def test_without_runlog_rejected_before_query(self, monkeypatch):
        import doggies.services.runlog as mod

        monkeypatch.setattr(mod, "current_runlog", lambda: None)
        with pytest.raises(RuntimeError, match="response_stream_requires_runlog"):
            await self.backend().turn("never sent")


@pytest.mark.asyncio
async def test_response_stream_preserves_message_and_block_boundaries(monkeypatch):
    import doggies.services.runlog as mod

    log = _FakeRunLog()
    monkeypatch.setattr(mod, "current_runlog", lambda: log)
    backend = TestResponseStream.backend(
        [
            _REPLAY,
            *_text_stream("checking", message_id="preamble"),
            _text_done("checking", message_id="preamble"),
            *_text_stream("answer", message_id="answer"),
            _partial("content_block_start", index=1, content_block={"type": "thinking", "thinking": "private"}),
            _partial("content_block_start", index=2, content_block={"type": "text", "text": ""}),
            _partial("content_block_delta", index=2, delta={"type": "text_delta", "text": "more"}),
            AssistantMessage(
                content=[
                    TextBlock(text="answer"),
                    ThinkingBlock(thinking="private", signature="s"),
                    TextBlock(text="more"),
                ],
                model="test",
                message_id="answer",
            ),
            _result(num_turns=2, result="answer\n\nmore", cost=0),
        ]
    )
    result = await backend._collect_result()
    events = TestResponseStream.events(log)
    completed = [e for e in events if e["name"] == "response_text_done"]
    assert [(e["message_id"], e["block_index"], e["text"]) for e in completed] == [
        ("preamble", 0, "checking"),
        ("answer", 0, "answer"),
        ("answer", 1, "more"),
    ]
    assert events[-1]["text"] == result.text == "answer\n\nmore"
    assert events[-1]["final_message_id"] == "answer"


@pytest.mark.asyncio
async def test_response_stream_turns_have_independent_correlation(monkeypatch):
    import doggies.services.runlog as mod

    log = _FakeRunLog()
    monkeypatch.setattr(mod, "current_runlog", lambda: log)
    backend = TestResponseStream.backend()

    class Client:
        async def query(self, messages):
            self.prompt = [message async for message in messages][0]

        async def receive_response(self):
            yield UserMessage(content=self.prompt["message"]["content"], uuid=self.prompt["uuid"])
            yield _text_done("ok")
            yield _result(num_turns=1, result="ok", cost=0)

    backend._client = cast(Any, Client())
    await backend.turn("first")
    await backend.turn("second")
    events = TestResponseStream.events(log)
    ids = [e["response_id"] for e in events if e["name"] == "response_started"]
    assert len(set(ids)) == 2
    for response_id in ids:
        response = [e for e in events if e["response_id"] == response_id]
        assert [e["seq"] for e in response] == list(range(len(response)))
        assert response[-1]["outcome"] == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize("snapshot", [True, False])
async def test_response_stream_inconsistent_final_result_is_not_success(monkeypatch, snapshot):
    import doggies.services.runlog as mod

    log = _FakeRunLog()
    monkeypatch.setattr(mod, "current_runlog", lambda: log)
    messages = [_REPLAY, *_text_stream()]
    if snapshot:
        messages.append(_text_done())
    messages.append(_result(num_turns=1, result="different" if snapshot else "hello", cost=0))
    with pytest.raises(RuntimeError, match="response_final_"):
        await TestResponseStream.backend(messages)._collect_result()
    terminal = TestResponseStream.events(log)[-1]
    assert terminal["outcome"] == "failed"
    assert terminal["text"] == "hello"
    assert terminal["reason"] == ("response_final_text_conflict" if snapshot else "response_final_snapshot_missing")


@pytest.mark.asyncio
async def test_interrupted_snapshot_omitting_thinking_does_not_duplicate_text(monkeypatch):
    """Real SDK 0.2.166: delta index=1, interrupted snapshot text index=0."""
    import doggies.services.runlog as mod

    log = _FakeRunLog()
    monkeypatch.setattr(mod, "current_runlog", lambda: log)
    backend = TestResponseStream.backend(
        [
            _REPLAY,
            _partial("message_start", message={"id": "msg-main"}),
            _partial("content_block_start", index=0, content_block={"type": "thinking", "thinking": ""}),
            _partial("content_block_start", index=1, content_block={"type": "text", "text": ""}),
            _partial("content_block_delta", index=1, delta={"type": "text_delta", "text": "1"}),
            _text_done("1"),
            _interrupted_result(),
        ]
    )
    backend._interrupt_requested = True
    result = await backend._collect_result()
    events = TestResponseStream.events(log)
    assert result.stopped and result.text == "1"
    assert [e["text"] for e in events if e["name"] == "response_text_delta"] == ["1"]
    assert events[-1]["text"] == "1"


# ---------------------------------------------------------------------------
# 認証の配り直しを待つ再試行（#2876。#2877 の検証を骨格の上へ移した）
# ---------------------------------------------------------------------------


def _fast_auth_retry(monkeypatch):
    """待機を縮め、子の設定ホームに写しがある経路とみなす（#2876）。"""
    monkeypatch.setattr(auth_relay, "RETRY_WAIT_SECONDS", 0.001)
    monkeypatch.setattr(auth_relay, "retry_enabled", lambda provider: True)


class _AuthRetryClient:
    """CLI の合成エラーと、同じ接続への空入力を再現する。"""

    def __init__(self, failures=1, error_text="OAuth token has expired", with_tool=False):
        self.failures = failures
        self.error_text = error_text
        self.with_tool = with_tool
        self.queries = []
        self.uuid = None
        self.interrupts = 0

    async def query(self, prompt):
        if isinstance(prompt, str):
            self.queries.append(prompt)
        else:
            async for message in prompt:
                self.uuid = message["uuid"]
                self.queries.append(message["message"]["content"])

    async def receive_response(self):
        first = len(self.queries) == 1
        yield UserMessage(content=self.queries[-1], uuid=self.uuid)
        if first:
            if self.with_tool:
                yield AssistantMessage(content=[ToolUseBlock(id="once", name="Write", input={})], model="test")
                yield UserMessage(content=[ToolResultBlock(tool_use_id="once", content="done")])
        error = len(self.queries) <= self.failures
        if error:
            yield AssistantMessage(
                content=[TextBlock(text=self.error_text)], model="test", error="authentication_failed"
            )
        if not error:
            yield AssistantMessage(content=[TextBlock(text="OK")], model="test", message_id="retry-answer")
        yield ResultMessage(
            subtype="success",
            duration_ms=1,
            duration_api_ms=1,
            is_error=error,
            num_turns=1,
            session_id="same-session",
            result=self.error_text if error else "OK",
        )

    async def interrupt(self):
        self.interrupts += 1

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


@pytest.mark.asyncio
async def test_auth_retry_preserves_tool_results_and_never_resends_prompt(monkeypatch):
    _fast_auth_retry(monkeypatch)
    backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
    client = _AuthRetryClient(with_tool=True)
    backend._client = cast(Any, client)
    backend._auth_retry_enabled = True  # 子の設定ホームに写しがある経路
    result = await backend.turn("一度だけ実行")
    assert client.queries == ["一度だけ実行", ""]
    assert result.text == "OK"
    assert len(result.tool_uses) == len(result.tool_results) == 1
    assert result.session_id == "same-session"


@pytest.mark.asyncio
async def test_auth_retry_has_three_additional_attempts_and_logs(monkeypatch):
    from doggies.services.llm.backend import TurnAuthenticationRequired
    import doggies.services.runlog as runlog_mod

    _fast_auth_retry(monkeypatch)
    fake = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
    backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
    client = _AuthRetryClient(failures=10)
    backend._client = cast(Any, client)
    backend._auth_retry_enabled = True  # 子の設定ホームに写しがある経路
    with pytest.raises(TurnAuthenticationRequired):
        await backend.turn("依頼")
    assert client.queries == ["依頼", "", "", ""]
    # 試行番号・待機・終了は同じ RunLog の語彙で観測可能。
    assert "exhausted" in str(fake.events)
    assert "waiting" in str(fake.events)


@pytest.mark.asyncio
async def test_auth_retry_interrupt_wakes_wait_without_query(monkeypatch):
    import asyncio

    monkeypatch.setattr(auth_relay, "retry_enabled", lambda provider: True)
    backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
    client = _AuthRetryClient(failures=10)
    backend._client = cast(Any, client)
    backend._auth_retry_enabled = True  # 子の設定ホームに写しがある経路
    task = asyncio.create_task(backend.turn("依頼"))
    for _ in range(100):
        if backend._auth_gate.waiting:
            break
        await asyncio.sleep(0.001)
    assert backend._auth_gate.waiting
    await backend.interrupt()
    result = await asyncio.wait_for(task, 1)
    assert result.stopped
    assert result.session_id == "same-session"
    assert client.queries == ["依頼"]
    assert client.interrupts == 0


@pytest.mark.asyncio
async def test_auth_retry_cancel_does_not_send_again(monkeypatch):
    import asyncio

    monkeypatch.setattr(auth_relay, "retry_enabled", lambda provider: True)
    backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
    client = _AuthRetryClient(failures=10)
    backend._client = cast(Any, client)
    backend._auth_retry_enabled = True  # 子の設定ホームに写しがある経路
    task = asyncio.create_task(backend.turn("依頼"))
    for _ in range(100):
        if backend._auth_gate.waiting:
            break
        await asyncio.sleep(0.001)
    assert backend._auth_gate.waiting
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not backend._auth_gate.waiting
    assert client.queries == ["依頼"]


@pytest.mark.asyncio
async def test_auth_retry_does_not_retry_other_errors():
    backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
    client = _AuthRetryClient(error_text="arbitrary provider failure")
    backend._client = cast(Any, client)
    backend._auth_retry_enabled = True  # 子の設定ホームに写しがある経路
    with pytest.raises(TurnErrorResult):
        await backend.turn("依頼")
    assert client.queries == ["依頼"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("confined", "home_file", "expected"),
    [
        (True, "copy", True),
        (False, "copy", False),  # 非隔離
        (True, "original", False),  # refresh token を持つ正本（利用者自身のログイン）
        (True, None, False),  # API キー・長命トークンの経路は写しを置かない
    ],
)
async def test_auth_retry_is_decided_by_the_child_credentials_file(
    monkeypatch, tmp_path, confined, home_file, expected
):
    """#2876 意思決定 #7 / AC-6: env の印ではなく、子が自分の設定ホームの写しを見て決める。"""
    import json

    from doggies.services import confinement
    from doggies.services.llm import claude_credentials

    raw = json.dumps({"claudeAiOauth": {"accessToken": "a", "refreshToken": "r", "expiresAt": 9_999_999_999_000}})
    if home_file == "copy":
        (tmp_path / claude_credentials.FILENAME).write_text(claude_credentials.access_projection(raw)[0])
    elif home_file == "original":
        (tmp_path / claude_credentials.FILENAME).write_text(raw)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(confinement, "is_confined", lambda: confined)
    backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
    monkeypatch.setattr(backend, "_record_tool_scope", lambda _: None)
    monkeypatch.setattr(backend, "_record_execution_limits", lambda: None)
    monkeypatch.setattr(claude_module, "ClaudeSDKClient", lambda *a, **kw: _AuthRetryClient())
    async with backend:
        assert backend._auth_retry_enabled is expected


@pytest.mark.asyncio
async def test_auth_retry_keeps_one_response_stream_and_hides_synthetic_error(monkeypatch):
    import doggies.services.runlog as runlog_mod

    _fast_auth_retry(monkeypatch)
    fake = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
    backend = ClaudeBackend(spec=replace(_spec(), requires_response_stream=True), ctx=_CtxStub())
    backend._client = cast(Any, _AuthRetryClient(with_tool=True))
    backend._auth_retry_enabled = True  # 子の設定ホームに写しがある経路
    result = await backend.turn("依頼")
    events = [e for e in fake.events if e["name"].startswith("response_")]
    assert sum(e["name"] == "response_started" for e in events) == 1
    assert sum(e["name"] == "response_finished" for e in events) == 1
    assert events[-1]["outcome"] == "completed"
    assert "OAuth token" not in str(events)
    assert result.text == "OK"


@pytest.mark.asyncio
async def test_auth_retry_stops_when_next_result_is_not_auth(monkeypatch):
    from doggies.services.llm.backend import TurnAuthenticationRequired

    _fast_auth_retry(monkeypatch)
    backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
    client = _AuthRetryClient(failures=10)
    original_query = client.query

    async def query(prompt):
        await original_query(prompt)
        if len(client.queries) > 1:
            client.error_text = "arbitrary provider failure"

    client.query = query
    backend._client = cast(Any, client)
    backend._auth_retry_enabled = True  # 子の設定ホームに写しがある経路
    with pytest.raises(TurnErrorResult) as caught:
        await backend.turn("依頼")
    assert not isinstance(caught.value, TurnAuthenticationRequired)
    assert client.queries == ["依頼", ""]


@pytest.mark.asyncio
async def test_auth_retry_correlates_new_prompt_before_accepting_background_result(monkeypatch):
    _fast_auth_retry(monkeypatch)

    class Client(_AuthRetryClient):
        notified = False
        request_ids = []

        async def query(self, prompt):
            await super().query(prompt)
            self.request_ids.append(self.uuid)

        async def receive_response(self):
            if len(self.queries) == 2 and not self.notified:
                self.notified = True
                yield _notification()
                yield _result(num_turns=0, result="背景タスクの結果", cost=0)
                return
            async for message in super().receive_response():
                yield message

    backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
    client = Client()
    backend._client = cast(Any, client)
    backend._auth_retry_enabled = True  # 子の設定ホームに写しがある経路
    result = await backend.turn("依頼")
    assert result.text == "OK"
    assert client.notified
    assert len(set(client.request_ids)) == 2


class _FakeRetryClient(_FakeContextClient):
    """CLI の ``api_retry`` を流してから答えを返す fake（#3103）。"""

    def __init__(self, retries: list[dict]) -> None:
        super().__init__(usage=_CONTEXT_RESPONSE)
        self._retries = retries

    async def receive_response(self):
        from claude_agent_sdk import SystemMessage

        for data in self._retries:
            yield SystemMessage(subtype="api_retry", data={"type": "system", "subtype": "api_retry", **data})
        async for message in super().receive_response():
            if not isinstance(message, SystemMessage):
                yield message


class TestApiRetryObservation:
    """#3103: CLI の再試行の知らせを ``turn_retrying`` に直して残す。ターンは失敗にしない。"""

    def _run(self, monkeypatch, retries: list[dict]):
        import asyncio

        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._client = cast(Any, _FakeRetryClient(retries))
        result = asyncio.run(backend._collect_result())
        return result, [e for e in fake.events if e["name"] == "turn_retrying"]

    def test_api_retry_becomes_the_common_retry_event(self, monkeypatch):
        """[LOGIC] AC-9: 回数・上限・待ち時間と共通の原因が残り、答えはそのまま返る。"""
        result, retries = self._run(
            monkeypatch,
            [
                {
                    "attempt": 2,
                    "max_retries": 10,
                    "retry_delay_ms": 1200,
                    "error_status": 500,
                    "error": "server_error",
                    "session_id": "s-ctx",
                }
            ],
        )

        assert result.text == "答え"
        assert retries == [
            {
                "name": "turn_retrying",
                "stage": "",
                "level": "warning",
                "cause": "server_error",
                "provider_cause": "server_error",
                "attempt": 2,
                "max_attempts": 10,
                "retry_delay_ms": 1200,
                "http_status": 500,
            }
        ]

    @pytest.mark.parametrize(
        ("data", "cause"),
        [
            ({"error_status": None, "error": "unknown", "no_response": {"waited_ms": 180000}}, "no_response"),
            ({"error_status": None, "error": "unknown"}, "connection"),
            ({"error_status": 429, "error": "rate_limit"}, "rate_limit"),
            ({"error_status": 529, "error": "overloaded"}, "server_error"),
            ({"error_status": 418, "error": "teapot"}, "other"),
        ],
    )
    def test_cause_is_mapped_to_the_common_vocabulary(self, monkeypatch, data, cause):
        """[LOGIC] AC-9: 回線を疑うのは応答なしと HTTP 応答の無い失敗だけ。知らない分類名は残さない。"""
        _, retries = self._run(monkeypatch, [{"attempt": 1, "max_retries": 10, **data}])

        assert retries[0]["cause"] == cause
        assert retries[0].get("provider_cause") == (data["error"] if data["error"] != "teapot" else None)
        if "no_response" in data:
            assert retries[0]["waited_ms"] == 180000

    def test_non_numeric_counts_are_dropped_by_name(self, monkeypatch):
        """[LOGIC] 憲章 5: 数でない値は値を残さず、落とした名前を残す。"""
        _, retries = self._run(monkeypatch, [{"attempt": "2", "max_retries": True, "error": "rate_limit"}])

        assert "attempt" not in retries[0] and "max_attempts" not in retries[0]
        assert retries[0]["dropped_fields"] == ["attempt", "max_attempts"]


def test_maintenance_tool_observation_omits_project_rules():
    backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
    runlog = _FakeRunLog()
    backend._record_tool_use_block(
        _ToolUseBlockStub("mcp__doberman_context__maintenance", {"criteria": "private-rule"}),
        runlog=runlog,
        stage="reframe",
        tool_uses=[],
        skill_tool_use_ids=set(),
    )
    backend._record_tool_result_block(
        _ToolResultBlockStub("private-rule", tool_use_id="tu_1"),
        runlog=runlog,
        stage="reframe",
        tool_results=[],
        skill_tool_use_ids=set(),
    )
    assert [event["name"] for event in runlog.events] == ["tool_use", "tool_result"]
    assert "private-rule" not in repr(runlog.events)
