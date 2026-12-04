"""Factory capability-validation tests.

These tests exercise the capability checks ``factory.resolve`` performs
before constructing a backend:

1. ``StageModelConfig.claude is None`` → ``IncompatibleBackendError``
2. ``type(permission_policy)`` not in ``CLAUDE_SUPPORTED_POLICIES`` →
   ``IncompatibleBackendError``
3. Unknown ``backend_name`` → ``IncompatibleBackendError``
4. Happy path → returns a ``ClaudeBackend`` with ``spec`` and ``ctx``
   accessible for introspection.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from doggies.domain.common.permissions import DefaultBashDenyPolicy, NoBashPolicy, ReadOnlyBashPolicy
from doggies.domain.common.ports import EffortLevel, PermissionPolicy
from doggies.services.llm.backend.claude import ClaudeBackend
from doggies.services.llm.factory import IncompatibleBackendError, resolve, resolve_effort
from doggies.services.llm.ports import ExecutionLimits, ExternalTool, StageModelConfig, StageSpec


# --- minimal StageContext stub ---------------------------------------------


@dataclass
class _StubContext:
    """Minimal ``StageContext`` implementation for factory tests.

    Only the fields the factory itself reads need to be filled; tests that
    drive ``ClaudeBackend.turn`` end-to-end use a richer stub.
    """

    _cwd: str = "/tmp"
    _model: str = "opus"
    _system_prompt: str = "You are a test agent."
    _allowed_tools: tuple[str, ...] = ("Read",)
    _policy: PermissionPolicy = field(default_factory=NoBashPolicy)
    _extra: dict = field(default_factory=dict)
    _effort: EffortLevel | None = None

    def cwd(self) -> str:
        return self._cwd

    def model_hint(self) -> str:
        return self._model

    def effort_hint(self) -> EffortLevel | None:
        return self._effort

    def system_prompt(self) -> str:
        return self._system_prompt

    def allowed_tools(self) -> tuple[str, ...]:
        return self._allowed_tools

    def permission_policy(self) -> PermissionPolicy:
        return self._policy

    def extra_args(self) -> dict:
        return self._extra

    def output_schema(self) -> dict | None:
        return None

    def env(self) -> dict[str, str]:
        return {}


def _spec(
    *,
    name: str = "test.stage",
    claude_model: str | None = "opus",
    policy: PermissionPolicy | None = None,
) -> StageSpec:
    return StageSpec(
        name=name,
        models=StageModelConfig(claude=claude_model),
        allowed_tools=("Read",),
        permission_policy=policy or NoBashPolicy(),
        agent_id="test-agent",
    )


class TestResolveHappyPath:
    @pytest.mark.parametrize("policy", [NoBashPolicy(), DefaultBashDenyPolicy(), ReadOnlyBashPolicy()])
    def test_returns_claude_backend_for_supported_policy(self, policy):
        spec = _spec(policy=policy)
        backend = resolve(spec, ctx=_StubContext(), backend_name="claude")
        assert isinstance(backend, ClaudeBackend)
        assert backend.spec is spec

    @pytest.mark.parametrize(
        ("override", "declared", "expected"),
        [
            ("low", "high", ("low", "flag")),
            (None, "medium", ("medium", "frontmatter")),
            (None, None, (None, "provider_default")),
        ],
    )
    def test_effort_precedence_and_source(self, override, declared, expected):
        spec = _spec()
        spec = StageSpec(**{**spec.__dict__, "effort": declared})
        assert resolve_effort(spec, _StubContext(_effort=override)) == expected

    def test_backend_name_is_required(self):
        """``resolve`` は ``backend_name`` を**必須**で取る（#2037）。

        既定値を持たせると、渡し忘れた経路が黙って claude で走り、CLI 境界が解決した
        backend と食い違っても誰も気づけない（confined 子は設定カスケードを読めないので、
        この食い違いは実際に起こりうる）。必須にしておけば渡し忘れは ``TypeError`` で即死する。
        """
        with pytest.raises(TypeError):
            resolve(_spec(), ctx=_StubContext())  # type: ignore[call-arg]


class TestResolveFailures:
    def test_missing_claude_model(self):
        spec = _spec(claude_model=None)
        with pytest.raises(IncompatibleBackendError) as excinfo:
            resolve(spec, ctx=_StubContext(), backend_name="claude")
        assert excinfo.value.stage == "test.stage"
        assert excinfo.value.backend == "claude"
        assert "StageModelConfig.claude is None" in str(excinfo.value)

    def test_unknown_backend_name(self):
        with pytest.raises(IncompatibleBackendError) as excinfo:
            resolve(_spec(), ctx=_StubContext(), backend_name="snowflake")
        assert "snowflake" in str(excinfo.value)
        assert excinfo.value.backend == "snowflake"

    def test_unsupported_policy_class(self):
        """A future custom policy class that ``ClaudeBackend`` hasn't been
        validated against must be rejected — opt-in only."""

        class CustomPolicy:
            def is_tool_allowed(self, tool: str) -> bool:
                return True

            def evaluate_bash(self, command: str):
                return "allow"

        spec = _spec(policy=CustomPolicy())
        with pytest.raises(IncompatibleBackendError) as excinfo:
            resolve(spec, ctx=_StubContext(), backend_name="claude")
        assert "CustomPolicy" in str(excinfo.value)
        assert "supports_policies" in str(excinfo.value)

    def test_codex_rejects_custom_tools(self):
        """``requires_custom_tools``（in-process SDK MCP tools、#1048）は Claude 専用。

        codex 用モデルが設定されていても、custom tools を要求する stage は codex 選択時に
        startup で fail-loud する（黙って tools 無しで走ると実行時に壊れて見えるため）。
        """
        spec = StageSpec(
            name="test.stage",
            models=StageModelConfig(claude="opus", codex="gpt-5.4"),
            allowed_tools=("Read",),
            permission_policy=NoBashPolicy(),
            agent_id="test-agent",
            requires_custom_tools=True,
        )
        with pytest.raises(IncompatibleBackendError) as excinfo:
            resolve(spec, ctx=_StubContext(), backend_name="codex")
        assert excinfo.value.backend == "codex"
        assert "requires_custom_tools" in str(excinfo.value)

    def test_codex_accepts_external_tool_without_provider_config_in_context(self):
        class ToolContext(_StubContext):
            def external_tool(self) -> ExternalTool:
                return ExternalTool("minutes", "python", ("-m", "minutes"), "/tmp", ("edit_minutes",))

        spec = StageSpec(
            name="test.stage",
            models=StageModelConfig(claude="opus", codex="gpt-6.1-sol"),
            allowed_tools=("Read",),
            permission_policy=NoBashPolicy(),
            agent_id="test-agent",
            requires_custom_tools=True,
        )
        from doggies.services.llm.backend.codex import CodexBackend

        assert isinstance(resolve(spec, ctx=ToolContext(), backend_name="codex"), CodexBackend)

    def test_codex_rejects_missing_common_execution_guarantees(self):
        spec = StageSpec(
            name="test.stage",
            models=StageModelConfig(claude="opus", codex="gpt-5.4"),
            allowed_tools=("Read",),
            permission_policy=NoBashPolicy(),
            agent_id="test-agent",
            execution_limits=ExecutionLimits(max_cost_usd=20),
        )

        with pytest.raises(IncompatibleBackendError) as excinfo:
            resolve(spec, ctx=_StubContext(), backend_name="codex")

        message = str(excinfo.value)
        assert "max_model_responses" in message
        assert "max_duration_seconds" in message
        assert "subagents.max_concurrent" in message

    def test_claude_rejects_missing_request_deadline_and_turn_ceiling(self):
        spec = StageSpec(
            name="test.stage",
            models=StageModelConfig(claude="opus", codex="gpt-5.4"),
            allowed_tools=("Read",),
            permission_policy=NoBashPolicy(),
            agent_id="test-agent",
            execution_limits=ExecutionLimits(max_cost_usd=20),
        )

        with pytest.raises(IncompatibleBackendError) as excinfo:
            resolve(spec, ctx=_StubContext(), backend_name="claude")

        message = str(excinfo.value)
        assert "max_duration_seconds" in message
        assert "max_turns" in message
        assert "subagents.max_concurrent" in message


def test_response_stream_is_supported_by_codex():
    from dataclasses import replace

    spec = replace(_spec(), models=StageModelConfig(claude="opus", codex="gpt-6.1-sol"), requires_response_stream=True)
    from doggies.services.llm.backend.codex import CodexBackend

    assert isinstance(resolve(spec, backend_name="codex", ctx=_StubContext()), CodexBackend)
