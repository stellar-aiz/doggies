"""Minimal ``CodexBackend`` shape tests + factory capability checks.

These tests cover the static contract:

1. ``CODEX_SUPPORTED_POLICIES`` lists the exact concrete policy classes
   the factory checks against.
2. ``CodexBackend`` keeps ``spec`` / ``ctx`` references intact.
3. ``turn()`` outside an ``async with`` context raises ``RuntimeError``.
4. ``set_model()`` outside context raises ``RuntimeError``.
5. ``factory.resolve(..., backend_name="codex")`` rejects:
   - stages with ``StageModelConfig.codex is None``
   - stages with ``requires_claude_code_settings_hooks=True``
   - stages whose policy isn't in ``CODEX_SUPPORTED_POLICIES``
6. ``factory.resolve`` accepts a fully-compatible stage (including stages
   that declare ``requires_skill_discovery=True`` — Codex auto-discovers
   ``.agents/skills/`` so this flag is no longer a hard gate).

End-to-end turn behaviour against the live Codex SDK is exercised by the
manual smoke script under the PR description's "Verification" section
(running it against the real SDK costs API credits and requires
``codex login``, so it's intentionally not part of pytest).
"""

from __future__ import annotations

import asyncio
import importlib.util
from collections.abc import Callable
from dataclasses import dataclass, field
from dataclasses import replace

import json

import pytest

from doggies.domain.common.permissions import (
    DefaultBashDenyPolicy,
    NoBashPolicy,
    ReadOnlyBashPolicy,
)
from doggies.domain.common.ports import EffortLevel, PermissionPolicy
from doggies.services.llm.backend import TurnBudgetExhausted, TurnTransportError
from doggies.services.llm.backend.codex import CODEX_SUPPORTED_POLICIES, CodexBackend
from doggies.services.llm.factory import IncompatibleBackendError, resolve
from doggies.services.llm.hints import recorded_hint
from doggies.services.llm.ports import ExecutionLimits, StageModelConfig, StageSpec, SubagentLimits

_HAS_OPENAI_CODEX = importlib.util.find_spec("openai_codex") is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("resume", [False, True])
async def test_thread_settings_observe_actual_sdk_response_without_changing_request(monkeypatch, resume):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from openai_codex import ApprovalMode, AsyncCodex, Sandbox
    from openai_codex.generated.v2_all import AskForApproval, SandboxPolicy

    import doggies.services.runlog as runlog_mod

    log = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: log)
    response = SimpleNamespace(
        thread=SimpleNamespace(id="thread-probe"),
        approval_policy=AskForApproval.model_validate("never"),
        sandbox=SandboxPolicy.model_validate({"type": "readOnly"}),
    )
    original = AsyncMock(return_value=response)
    method = "thread_resume" if resume else "thread_start"
    transport = SimpleNamespace(**{method: original})
    sdk = object.__new__(AsyncCodex)
    sdk._ensure_initialized = AsyncMock()
    monkeypatch.setattr(sdk, "_client", transport, raising=False)
    backend = CodexBackend(spec=_spec(policy=DefaultBashDenyPolicy()), ctx=_StubContext())
    thread = await backend._open_thread(
        sdk,
        "old-thread" if resume else None,
        {"sandbox": Sandbox.workspace_write, "approval_mode": ApprovalMode.deny_all},
    )
    assert thread.id == "thread-probe"
    assert getattr(transport, method) is original
    assert original.call_args is not None
    params = original.call_args.args[-1]
    assert params.sandbox.value == "workspace-write"
    assert params.approval_policy.root.value == "never"
    events = [row for row in log.events if row["name"] == "codex_thread_settings"]
    assert [event["state"] for event in events] == ["requested", "received"]
    assert events[-1]["requested_sandbox"] == "workspace-write"
    assert events[-1]["effective_sandbox"] == "readOnly"
    assert events[-1]["effective_approval"] == "never"


@pytest.mark.asyncio
async def test_stderr_execution_diagnostic_keeps_buffer_and_scrubs_secrets(monkeypatch):
    from collections import deque
    from types import SimpleNamespace

    from doggies.services.llm.backend.codex import _AppServerProbe
    import doggies.services.runlog as runlog_mod

    log = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: log)
    sync = SimpleNamespace(_stderr_lines=deque(maxlen=2))
    _AppServerProbe._watch_execution_errors(sync, "chat")
    sync._stderr_lines.append("unrelated stderr")
    sync._stderr_lines.append("INFO user prompt mentions exec_command failed: blocked by policy")
    sync._stderr_lines.append(
        "ERROR codex_core::tools::router: error=exec_command failed: "
        "CreateProcessAsUserW failed: 5 (Access is denied.) pwsh.exe Bearer private-token"
    )
    await asyncio.sleep(0)
    assert len(sync._stderr_lines) == 2
    event = next(row for row in log.events if row["name"] == "codex_execution_diagnostic")
    assert len(log.events) == 1
    assert event["reason"] == "create_process_as_user_failed"
    assert event["shell"] == "pwsh.exe"
    assert event["os_error_code"] == 5
    assert "private-token" not in event["stderr_tail"]


@pytest.mark.asyncio
async def test_thread_diagnostic_restores_sdk_method_and_preserves_failure(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import doggies.services.runlog as runlog_mod

    log = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: log)
    error = ValueError("private provider error")
    original = AsyncMock(side_effect=error)
    client = SimpleNamespace(thread_start=original)

    async def start(**kwargs):
        return await client.thread_start(kwargs)

    sdk = SimpleNamespace(_client=client, thread_start=start)
    backend = CodexBackend(spec=_spec(), ctx=_StubContext())
    with pytest.raises(ValueError) as caught:
        await backend._open_thread(sdk, None, {})
    assert caught.value is error
    assert client.thread_start is original
    assert log.events[-1]["state"] == "failed"
    assert log.events[-1]["error_type"] == "ValueError"
    assert "private" not in json.dumps(log.events)


@pytest.mark.asyncio
async def test_stderr_diagnostic_reports_unsupported_buffer_without_replacing_it(monkeypatch):
    from types import SimpleNamespace

    from doggies.services.llm.backend.codex import _AppServerProbe
    import doggies.services.runlog as runlog_mod

    log = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: log)
    sync = SimpleNamespace(_stderr_lines=None)
    _AppServerProbe._watch_execution_errors(sync, "chat")
    assert sync._stderr_lines is None
    assert log.events[-1]["reason"] == "sdk_stderr_observer_unavailable"


@pytest.mark.asyncio
async def test_stream_reports_root_text_and_tool_activity_before_turn_result(monkeypatch):
    from types import SimpleNamespace

    from openai_codex.generated.v2_all import ThreadItem, TurnStatus

    import doggies.services.runlog as runlog_mod

    log = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: log)
    tool = ThreadItem.model_validate(
        {
            "type": "commandExecution",
            "id": "tool-1",
            "command": "cat note.txt",
            "cwd": "/tmp",
            "commandActions": [],
            "status": "completed",
            "aggregatedOutput": "note",
            "exitCode": 0,
        }
    )
    answer = ThreadItem.model_validate(
        {"type": "agentMessage", "id": "answer", "text": "hello", "phase": "final_answer"}
    )
    child = ThreadItem.model_validate({"type": "agentMessage", "id": "child", "text": "secret"})

    def event(method, **fields):
        return SimpleNamespace(method=method, payload=SimpleNamespace(**fields))

    class Handle:
        id = "turn-1"
        thread_id = "root"

        async def interrupt(self):
            pass

        async def stream(self):
            yield event("item/started", thread_id="root", turn_id=self.id, item=tool)
            yield event("item/completed", thread_id="root", turn_id=self.id, item=tool)
            yield event("item/agentMessage/delta", thread_id="child", turn_id=self.id, item_id="child", delta="secret")
            yield event("item/completed", thread_id="child", turn_id=self.id, item=child)
            yield event("item/agentMessage/delta", thread_id="root", turn_id=self.id, item_id="answer", delta="hel")
            assert [row["name"] for row in log.events if row["name"] in ("tool_use", "tool_result")] == [
                "tool_use",
                "tool_result",
            ]
            yield event("item/agentMessage/delta", thread_id="root", turn_id=self.id, item_id="answer", delta="lo")
            yield event("item/completed", thread_id="root", turn_id=self.id, item=answer)
            yield event("model/rerouted", thread_id="root", turn_id=self.id, to_model="observed-model")
            yield event(
                "turn/completed",
                thread_id="root",
                turn=SimpleNamespace(
                    id=self.id,
                    status=TurnStatus.completed,
                    error=None,
                    started_at=None,
                    completed_at=None,
                    duration_ms=1,
                ),
            )

    class Thread:
        id = "root"

        async def turn(self, _prompt, **_kwargs):
            return Handle()

    backend = CodexBackend(spec=replace(_spec(), requires_response_stream=True), ctx=_StubContext())
    backend._thread = Thread()
    calls = []
    backend.on_tool_use = lambda name, hint: calls.append(("use", name, hint))
    backend.on_tool_result = lambda preview, error: calls.append(("result", preview, error))
    result = await backend.turn("read note")
    assert result.text == "hello" and result.model == "observed-model"
    assert [row["name"] for row in log.events if row["name"].startswith("response_")] == [
        "response_started",
        "response_text_delta",
        "response_text_delta",
        "response_text_done",
        "response_finished",
    ]
    assert calls == [("use", "Bash", "cat note.txt"), ("result", "note", False)]
    assert [row for row in log.events if row["name"] == "turn_model"][0]["source"] == "sdk_notification"


@pytest.mark.asyncio
async def test_stream_missing_completion_is_a_classified_failure():
    from types import SimpleNamespace

    from doggies.services.llm.backend import BackendFailure, REASON_PROVIDER_ERROR

    class Handle:
        id = "turn-1"
        thread_id = "root"

        async def stream(self):
            if False:
                yield SimpleNamespace()

    backend = CodexBackend(spec=_spec(), ctx=_StubContext())
    backend._thread = SimpleNamespace(id="root")
    with pytest.raises(BackendFailure) as caught:
        await backend._collect_turn_stream(Handle())
    assert caught.value.reason == REASON_PROVIDER_ERROR


@pytest.mark.asyncio
async def test_stream_selects_final_answer_and_latest_usage():
    from types import SimpleNamespace

    from openai_codex.generated.v2_all import ThreadItem

    commentary = ThreadItem.model_validate(
        {
            "type": "agentMessage",
            "id": "thinking",
            "text": "working",
            "phase": "commentary",
        }
    )
    answer = ThreadItem.model_validate(
        {
            "type": "agentMessage",
            "id": "answer",
            "text": "done",
            "phase": "final_answer",
        }
    )
    usage = SimpleNamespace(last=SimpleNamespace(input_tokens=12, output_tokens=3, cached_input_tokens=2))
    result = SimpleNamespace(items=[commentary, answer], usage=usage)
    backend = CodexBackend(spec=_spec(), ctx=_StubContext())
    backend._thread = SimpleNamespace(id="thread-fake")
    collected = await backend._collect_turn_stream(_DoneTurn(result))
    assert collected.final_response == "done"
    assert collected.usage is usage


@pytest.mark.asyncio
async def test_stream_completion_snapshot_fills_missing_delta(monkeypatch):
    from types import SimpleNamespace

    from openai_codex.generated.v2_all import ThreadItem

    import doggies.services.runlog as runlog_mod

    log = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: log)
    answer = ThreadItem.model_validate({"type": "agentMessage", "id": "answer", "text": "hello"})

    class Thread:
        id = "thread-fake"

        async def turn(self, _prompt, **_kwargs):
            return _DoneTurn(SimpleNamespace(items=[answer], usage=None))

    backend = CodexBackend(spec=replace(_spec(), requires_response_stream=True), ctx=_StubContext())
    backend._thread = Thread()
    result = await backend.turn("hello")
    assert result.text == "hello"
    assert [row["text"] for row in log.events if row["name"] == "response_text_delta"] == ["hello"]


def _failed_turn_handle(info):
    """``codexErrorInfo`` が ``info`` の、失敗した turn を 1 つだけ流す handle。SDK の実物の型を使う。"""
    from types import SimpleNamespace

    from openai_codex.generated.v2_all import TurnError, TurnStatus

    error = TurnError.model_validate({"message": "provider rejected", "codexErrorInfo": info})

    class Handle:
        id = "turn-1"
        thread_id = "root"

        async def stream(self):
            yield SimpleNamespace(
                method="turn/completed",
                payload=SimpleNamespace(
                    thread_id="root", turn=SimpleNamespace(id=self.id, status=TurnStatus.failed, error=error)
                ),
            )

    return Handle()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "info",
    [None, "internalServerError", "rateLimitExceeded", {"responseTooManyFailedAttempts": {"httpStatusCode": 503}}],
)
async def test_stream_failed_turn_keeps_provider_reason(monkeypatch, info):
    """利用上限でない失敗は ``provider_error`` のまま（#3496 AC-3）。"""
    from types import SimpleNamespace

    import doggies.services.runlog as runlog_mod

    from doggies.services.llm.backend import BackendFailure, REASON_PROVIDER_ERROR

    log = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: log)
    backend = CodexBackend(spec=_spec(), ctx=_StubContext())
    backend._thread = SimpleNamespace(id="root")
    with pytest.raises(BackendFailure, match="provider rejected") as caught:
        await backend._collect_turn_stream(_failed_turn_handle(info))
    assert caught.value.reason == REASON_PROVIDER_ERROR
    assert not [row for row in log.events if row["name"] == "turn_execution_stopped"]


_TOO_MANY = "responseTooManyFailedAttempts"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "info,reason,cause,status",
    [
        ({_TOO_MANY: {"httpStatusCode": 429}}, "provider_rate_limited", _TOO_MANY, 429),
        ({_TOO_MANY: {"httpStatusCode": 503}}, "provider_error", _TOO_MANY, 503),
        ("internalServerError", "provider_error", "internalServerError", None),
        (None, "provider_error", None, None),
    ],
)
async def test_failed_turn_records_provider_cause(monkeypatch, info, reason, cause, status):
    """ターンの失敗は provider の分類名・HTTP ステータス・メッセージを ``backend_failure`` に残し、再試行が 429 で
    尽きたものだけ ``provider_rate_limited`` にする（#32 AC-1）。``turn()`` の実経路で確かめる。"""
    from types import SimpleNamespace

    import doggies.services.runlog as runlog_mod

    from doggies.services.llm.backend import BackendFailure

    log = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: log)
    backend = CodexBackend(spec=_spec(), ctx=_StubContext())
    backend._thread = SimpleNamespace(id="root")

    async def run_once(prompt, run_kwargs, *, on_prompt_sent):
        return await backend._collect_turn_stream(_failed_turn_handle(info))

    monkeypatch.setattr(backend, "_run_turn_once", run_once)
    with pytest.raises(BackendFailure, match="provider rejected") as caught:
        await backend.turn("ok")
    assert caught.value.reason == reason
    failures = [row for row in log.events if row["name"] == "backend_failure"]
    assert len(failures) == 1
    assert failures[0]["reason"] == reason
    assert failures[0].get("provider_cause") == cause
    assert failures[0].get("http_status") == status
    assert failures[0]["message"] == "provider rejected"


def test_failure_message_is_capped():
    """provider のメッセージは上限の字数で切って残す（#32）。"""
    from doggies.services.llm.backend.codex import _FAILURE_MESSAGE_LIMIT, _turn_failure

    failure = _turn_failure("x" * (_FAILURE_MESSAGE_LIMIT + 10), None, None)
    assert failure.facts["message"] == "x" * _FAILURE_MESSAGE_LIMIT
    assert str(failure) == "x" * (_FAILURE_MESSAGE_LIMIT + 10)


@pytest.mark.asyncio
async def test_stream_usage_limit_is_provider_spend_limit(monkeypatch):
    """利用上限（``usageLimitExceeded``）は ``provider_spend_limit`` で止め、RunLog に理由を残す（#3496 AC-2）。"""
    from types import SimpleNamespace

    import doggies.services.runlog as runlog_mod

    from doggies.services.llm.backend import ProviderSpendLimit

    log = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: log)
    backend = CodexBackend(spec=_spec(), ctx=_StubContext())
    backend._thread = SimpleNamespace(id="root")
    with pytest.raises(ProviderSpendLimit, match="Codex の利用上限") as caught:
        await backend._collect_turn_stream(_failed_turn_handle("usageLimitExceeded"))
    assert caught.value.reason == "provider_spend_limit"
    assert caught.value.raw_message == "provider rejected"
    stopped = [row for row in log.events if row["name"] == "turn_execution_stopped"]
    assert [(row["provider"], row["reason"], row["provider_cause"], row["result"]) for row in stopped] == [
        ("codex", "provider_spend_limit", "usageLimitExceeded", "provider rejected")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("delta,completed_item", [("wrong", True), ("hel", False)])
async def test_stream_invalid_final_snapshot_is_classified(monkeypatch, delta, completed_item):
    from types import SimpleNamespace

    from openai_codex.generated.v2_all import ThreadItem, TurnStatus

    import doggies.services.runlog as runlog_mod

    from doggies.services.llm.backend import BackendFailure, REASON_STREAM_INVALID

    log = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: log)
    item = ThreadItem.model_validate({"type": "agentMessage", "id": "answer", "text": "hello"})

    class Handle:
        id = "turn-1"
        thread_id = "root"

        async def interrupt(self):
            pass

        async def stream(self):
            yield SimpleNamespace(
                method="item/agentMessage/delta",
                payload=SimpleNamespace(
                    thread_id="root",
                    turn_id=self.id,
                    item_id="answer",
                    delta=delta,
                ),
            )
            if completed_item:
                yield SimpleNamespace(
                    method="item/completed",
                    payload=SimpleNamespace(
                        thread_id="root",
                        turn_id=self.id,
                        item=item,
                    ),
                )
            yield SimpleNamespace(
                method="turn/completed",
                payload=SimpleNamespace(
                    thread_id="root",
                    turn=SimpleNamespace(
                        id=self.id,
                        status=TurnStatus.completed,
                        error=None,
                        started_at=None,
                        completed_at=None,
                        duration_ms=None,
                    ),
                ),
            )

    class Thread:
        id = "root"

        async def turn(self, _prompt, **_kwargs):
            return Handle()

    backend = CodexBackend(spec=replace(_spec(), requires_response_stream=True), ctx=_StubContext())
    backend._thread = Thread()
    with pytest.raises(BackendFailure) as caught:
        await backend.turn("hello")
    assert caught.value.reason == REASON_STREAM_INVALID
    assert [row for row in log.events if row["name"] == "response_finished"][0]["outcome"] == "failed"


@pytest.mark.asyncio
async def test_model_override_is_recorded_as_requested_when_sdk_does_not_confirm(monkeypatch):
    import doggies.services.runlog as runlog_mod

    log = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: log)

    class Thread:
        id = "thread-fake"

        async def turn(self, _prompt, **kwargs):
            assert kwargs["model"] == "override-model"
            return _DoneTurn(type("Result", (), {"items": [], "usage": None, "final_response": "ok"})())

    backend = CodexBackend(spec=_spec(), ctx=_StubContext())
    backend._thread = Thread()
    await backend.set_model("override-model")
    result = await backend.turn("hello")
    assert result.model == "override-model"
    assert [row for row in log.events if row["name"] == "turn_model"][0]["source"] == "requested"


# --- minimal StageContext stub ---------------------------------------------


class _DoneTurn:
    """``thread.turn`` が返す ``AsyncTurnHandle`` の代役。``run()`` で結果を返すか ``error`` を投げる（#2727）。"""

    id = "turn-1"
    thread_id = "thread-fake"

    def __init__(self, result: object = None, *, error: Exception | None = None) -> None:
        self._result = result
        self._error = error
        self.interrupts = 0

    async def interrupt(self) -> None:
        self.interrupts += 1

    async def run(self) -> object:
        if self._error is not None:
            raise self._error
        return self._result

    async def stream(self):
        from types import SimpleNamespace
        from openai_codex.generated.v2_all import TurnStatus

        if self._error is not None:
            raise self._error
        result = self._result
        for item in getattr(result, "items", None) or []:
            yield SimpleNamespace(
                method="item/completed",
                payload=SimpleNamespace(turn_id=self.id, item=item),
            )
        usage = getattr(result, "usage", None)
        if usage is not None:
            yield SimpleNamespace(
                method="thread/tokenUsage/updated",
                payload=SimpleNamespace(turn_id=self.id, token_usage=usage),
            )
        status = getattr(result, "status", TurnStatus.completed)
        yield SimpleNamespace(
            method="turn/completed",
            payload=SimpleNamespace(
                turn=SimpleNamespace(
                    id=self.id,
                    status=status,
                    error=getattr(result, "error", None),
                    started_at=None,
                    completed_at=None,
                    duration_ms=getattr(result, "duration_ms", None),
                )
            ),
        )


@dataclass
class _StubContext:
    """Minimal ``StageContext`` implementation for factory + shape tests."""

    _cwd: str = "/tmp"
    _model: str = "gpt-5.4-mini"
    _system_prompt: str = "You are a test agent."
    _allowed_tools: tuple[str, ...] = ("Read",)
    _policy: PermissionPolicy = field(default_factory=NoBashPolicy)
    _extra: dict = field(default_factory=dict)
    _output_schema: dict | None = None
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

    def env(self) -> dict[str, str]:
        return {}

    def output_schema(self) -> dict | None:
        return self._output_schema


def _spec(
    *,
    name: str = "test.stage",
    codex_model: str | None = "gpt-5.4-mini",
    policy: PermissionPolicy | None = None,
    requires_skill_discovery: bool = False,
    requires_claude_code_settings_hooks: bool = False,
    requires_persistent_conversation: bool = False,
    skill_names: tuple[str, ...] = (),
    execution_limits: ExecutionLimits | None = None,
) -> StageSpec:
    return StageSpec(
        name=name,
        models=StageModelConfig(claude="opus", codex=codex_model),
        allowed_tools=("Read",),
        permission_policy=policy or NoBashPolicy(),
        agent_id="test-agent",
        skill_names=skill_names,
        requires_skill_discovery=requires_skill_discovery,
        requires_claude_code_settings_hooks=requires_claude_code_settings_hooks,
        requires_persistent_conversation=requires_persistent_conversation,
        execution_limits=execution_limits,
    )


class TestSupportedPolicies:
    def test_exact_membership(self):
        # Codex で動かしてよい stage の宣言。Codex はどれも shell には適用しない（codex.py の docstring）。
        assert set(CODEX_SUPPORTED_POLICIES) == {
            NoBashPolicy,
            DefaultBashDenyPolicy,
            ReadOnlyBashPolicy,
        }


class TestCodexBackendShape:
    def test_keeps_spec_and_ctx(self):
        spec = _spec()
        ctx = _StubContext()
        backend = CodexBackend(spec=spec, ctx=ctx)
        assert backend.spec is spec
        assert backend.ctx is ctx

    @pytest.mark.asyncio
    async def test_turn_outside_context_raises(self):
        """turn() must only be called between ``__aenter__`` and ``__aexit__``."""
        backend = CodexBackend(spec=_spec(), ctx=_StubContext())
        with pytest.raises(RuntimeError) as excinfo:
            await backend.turn("hello")
        assert "async with" in str(excinfo.value)

    @pytest.mark.asyncio
    async def test_set_model_outside_context_raises(self):
        backend = CodexBackend(spec=_spec(), ctx=_StubContext())
        with pytest.raises(RuntimeError) as excinfo:
            await backend.set_model("gpt-5.4")
        assert "async with" in str(excinfo.value)


class TestFactoryRejects:
    """factory.resolve(..., backend_name="codex") rejects incompatible specs."""

    def test_codex_model_is_none(self):
        spec = _spec(codex_model=None)
        with pytest.raises(IncompatibleBackendError) as excinfo:
            resolve(spec, ctx=_StubContext(), backend_name="codex")
        assert "StageModelConfig.codex is None" in str(excinfo.value)
        assert excinfo.value.backend == "codex"

    def test_requires_claude_code_settings_hooks(self):
        spec = _spec(requires_claude_code_settings_hooks=True)
        with pytest.raises(IncompatibleBackendError) as excinfo:
            resolve(spec, ctx=_StubContext(), backend_name="codex")
        assert "requires_claude_code_settings_hooks" in str(excinfo.value)

    def test_requires_skill_discovery_does_not_reject(self):
        """``requires_skill_discovery=True`` is no longer a Codex hard gate.

        Codex auto-discovers ``.agents/skills/`` natively; the command
        injects skills there via ``assets.skills_root_subdir``. The factory
        therefore accepts such stages on Codex without any escape hatch.
        """
        spec = _spec(requires_skill_discovery=True)
        backend = resolve(spec, ctx=_StubContext(), backend_name="codex")
        assert backend.spec is spec

    def test_unsupported_policy_class(self):
        """A custom policy class that ``CodexBackend`` hasn't been validated
        against must be rejected — opt-in only."""

        class CustomPolicy:
            def is_tool_allowed(self, tool: str) -> bool:
                return True

            def evaluate_bash(self, command: str):
                return "allow"

        spec = _spec(policy=CustomPolicy())
        with pytest.raises(IncompatibleBackendError) as excinfo:
            resolve(spec, ctx=_StubContext(), backend_name="codex")
        assert "CustomPolicy" in str(excinfo.value)
        assert "supports_policies" in str(excinfo.value)


class TestFactoryAccepts:
    @pytest.mark.parametrize(
        "policy",
        [NoBashPolicy(), DefaultBashDenyPolicy(), ReadOnlyBashPolicy()],
    )
    def test_returns_codex_backend_for_supported_policy(self, policy):
        spec = _spec(policy=policy)
        backend = resolve(spec, ctx=_StubContext(), backend_name="codex")
        assert isinstance(backend, CodexBackend)
        assert backend.spec is spec


# #857 dropped openai-codex's ``sys_platform != 'linux'`` marker, so these
# import-time tests run on every runner including Ubuntu. The guard is a
# defensive fallback for environments where the git dependency can't be built;
# a trip shows up in pytest's ``-rs`` skip summary, which is what stands in for
# the macOS ``codex-test`` job removed in #1491. The capability checks above
# don't import openai_codex at all.
@pytest.mark.skipif(not _HAS_OPENAI_CODEX, reason="openai-codex not installed in this environment")
class TestNoCodexSandboxOrApproval:
    """届く範囲は doggies の confinement だけが決める。Codex には sandbox も承認も持たせない（#2943 / #3334）。"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", [NoBashPolicy(), ReadOnlyBashPolicy(), DefaultBashDenyPolicy()])
    async def test_every_stage_starts_with_full_access_and_never_asks(self, monkeypatch, policy):
        # ``thread_start`` は ``Sandbox`` / ``ApprovalMode`` の member 以外を実行時に拒否する（#857 の続き）。
        # ここは double なので、member そのものと比べて SDK の改名で落ちるようにする。
        from openai_codex import ApprovalMode, Sandbox

        captured: dict = {}
        monkeypatch.setattr("openai_codex.AsyncCodex", _fake_codex_class((), captured))
        backend = CodexBackend(spec=_spec(policy=policy), ctx=_StubContext())

        async with backend:
            pass

        assert captured["thread_start"]["sandbox"] is Sandbox.full_access
        assert captured["thread_start"]["approval_mode"] is ApprovalMode.deny_all


class TestOutputSchemaIntegration:
    """CodexBackend が ``ctx.output_schema()`` を ``thread.turn(output_schema=...)`` に
    渡すことを検証する (Issue #452)。

    旧 ``_parse_output_schema`` (extra_args 文字列キー経由) は撤廃された。
    schema は ``StageContext.output_schema() -> dict | None`` の typed accessor 経由で
    backend に届く。
    """

    def test_module_no_longer_exposes_parse_output_schema(self):
        """リファクタで廃止された ``_parse_output_schema`` が module から消えている。"""
        import doggies.services.llm.backend.codex as codex_module

        assert not hasattr(codex_module, "_parse_output_schema")


class TestEffortIntegration:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("effort", ["low", "medium", "high"])
    async def test_every_turn_receives_effort(self, effort):
        from openai_codex.types import ReasoningEffort

        captured: list[dict] = []

        class _FakeResult:
            items: list = []
            usage = None
            final_response = "ok"

        class _FakeThread:
            id = "thread-effort"

            async def turn(self, _prompt, **kwargs):
                captured.append(kwargs)
                return _DoneTurn(_FakeResult())

        backend = CodexBackend(spec=_spec(), ctx=_StubContext(_effort=effort))
        backend._thread = _FakeThread()
        await backend.turn("one")
        await backend.turn("two")

        assert [row["effort"] for row in captured] == [ReasoningEffort(effort), ReasoningEffort(effort)]

    @pytest.mark.asyncio
    async def test_unspecified_effort_omits_argument(self):
        captured: dict = {}

        class _FakeResult:
            items: list = []
            usage = None
            final_response = "ok"

        class _FakeThread:
            id = "thread-default-effort"

            async def turn(self, _prompt, **kwargs):
                captured.update(kwargs)
                return _DoneTurn(_FakeResult())

        backend = CodexBackend(spec=_spec(), ctx=_StubContext())
        backend._thread = _FakeThread()
        await backend.turn("one")

        assert "effort" not in captured


class TestOutputSchemaStripsMetaSchema:
    """#1341: CodexBackend は ``$schema`` メタキーを ``thread.turn`` へ渡さない。

    draft-2020-12 の ``$schema`` を宣言したまま渡すと structured-output
    バリデータが meta-schema 参照を解決できず弾く（claude CLI が #1333 で
    踏んだのと同型）。claude 側の strip は ``_build_structured_output`` にあり
    Codex 経路は通らないため、``turn()`` で ``thread.turn`` へ渡す直前に落とす。
    """

    @pytest.mark.asyncio
    async def test_turn_strips_dollar_schema_but_keeps_rest(self):
        schema = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "required": ["client"],
            "properties": {"client": {"type": "string"}},
        }
        backend = CodexBackend(spec=_spec(), ctx=_StubContext(_output_schema=schema))

        captured: dict = {}

        class _FakeResult:
            items: list = []
            usage = None
            final_response = '{"client": "x"}'

        class _FakeThread:
            id = "thread-abc"

            async def turn(self, prompt, **kwargs):
                captured.update(kwargs)
                return _DoneTurn(_FakeResult())

        backend._thread = _FakeThread()
        await backend.turn("hi")

        assert "output_schema" in captured
        passed = captured["output_schema"]
        assert "$schema" not in passed  # meta key stripped for the provider
        assert passed["type"] == "object"  # rest of the schema preserved
        assert passed["required"] == ["client"]
        # ctx が返す dict（＝schema ファイルの内容）は不変（shallow copy で渡す）
        assert "$schema" in schema


class TestShepherdPreMeetingSchemaReachesCodex:
    """#1347: shepherd の pre-meeting schema が codex にも同じ形で届く（会議中の助言の schema は #3185 で無くなった）。

    claude は session 単位（``output_format``）、codex は turn 単位
    （``thread.turn(output_schema=...)``）で schema を渡すが、**正本は 1 本**である。
    provider 別の wire 変換層を作らない方針の回帰ガード。文字数を強制しない前提は
    codex 側も同じ（公式仕様は未確認）。
    """

    @pytest.mark.asyncio
    async def test_pre_meeting_schema_is_passed_verbatim_minus_meta_key(self):
        from doggies.domain.shepherd.parsers import pre_meeting_schema

        schema = pre_meeting_schema()
        backend = CodexBackend(spec=_spec(), ctx=_StubContext(_output_schema=schema))

        captured: dict = {}

        class _FakeResult:
            items: list = []
            usage = None
            final_response = "{}"

        class _FakeThread:
            id = "thread-advice"

            async def turn(self, prompt, **kwargs):
                captured.update(kwargs)
                return _DoneTurn(_FakeResult())

        backend._thread = _FakeThread()
        await backend.turn("hi")

        passed = captured["output_schema"]
        assert passed == {k: v for k, v in schema.items() if k != "$schema"}
        # 文字数 / 件数の制約は載せない（provider 非対応キーワード）。
        assert "maxLength" not in json.dumps(passed)
        assert "maxItems" not in json.dumps(passed)


class TestConnectErrorSurfacing:
    """#1341: ``__aenter__`` の接続時クラッシュを意味あるエラーへ変換する。

    ClaudeBackend #1332 と同型（接続経路）。生の SDK 例外を backend/phase の文脈＋診断導線付きで
    再送出する（元例外は ``__cause__`` に保持し、握りつぶさない）。子の stderr の記録は
    ``TestConnectFailureEvidence``（#3259）。
    """

    @pytest.mark.asyncio
    async def test_aenter_wraps_connect_failure_with_context(self, monkeypatch):
        import sys
        import types

        fake_mod = types.ModuleType("openai_codex")

        class _BoomCodex:
            def __init__(self, config=None):
                del config

            async def __aenter__(self):
                raise ConnectionError("codex daemon unreachable")

            async def __aexit__(self, *a):
                return False

        fake_mod.AsyncCodex = _BoomCodex
        vars(fake_mod)["CodexConfig"] = dict
        monkeypatch.setitem(sys.modules, "openai_codex", fake_mod)

        backend = CodexBackend(spec=_spec(name="shepherd-in-meeting"), ctx=_StubContext())
        with pytest.raises(RuntimeError) as excinfo:
            async with backend:
                pass

        msg = str(excinfo.value)
        assert "Codex backend" in msg  # backend named, not a bare SDK trace
        assert "shepherd" in msg  # dog/phase context
        assert "codex daemon unreachable" in msg  # original reason surfaced
        assert isinstance(excinfo.value.__cause__, ConnectionError)  # chained, not swallowed


# 接続の段階で終わる偽の ``codex app-server``（#3259）。stdout には何も書かず、秘密に当たる行を stderr に出して終わる。
_DYING_APP_SERVER = r"""
import sys, pathlib
home = str(pathlib.Path.home())
sys.stderr.write("\x1b[31mERROR\x1b[0m codex_core: failed to open state db at " + home + "\\.codex\\state.sqlite\n")
sys.stderr.write('codex_home: AbsolutePathBuf("' + home.replace(chr(92), chr(92) * 2) + chr(92) * 2 + 'x")\n')
sys.stderr.write("Authorization: Bearer abc.def.ghi\n")
sys.stderr.write('auth {"access_token": "tok-123", "OPENAI_API_KEY=sk-proj-abcdefghijkl"}\n')
sys.stderr.write("account user.name@example.com C:\\Users\\someone\\AppData\\x /home/someone/.codex\n")
sys.stderr.write("refresh " + "A" * 48 + "\n")
sys.stderr.write("database is locked\n")
sys.stderr.flush()
sys.exit(3)
"""

# 1 回目は state の SQLite を作れずに終わり、2 回目は initialize に答える偽の ``codex app-server``。
_FLAKY_APP_SERVER = r"""
import json, pathlib, sys
launches = pathlib.Path(LAUNCHES)
count = len(launches.read_text()) if launches.exists() else 0
launches.write_text("x" * (count + 1))
if count == 0:
    sys.stderr.write("Error: failed to initialize sqlite state runtime under somewhere\n")
    sys.stderr.flush()
    sys.exit(1)
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "initialize":
        result = {"userAgent": "codex_fake/0.0.1", "serverInfo": {"name": "codex_fake", "version": "0.0.1"}}
        print(json.dumps({"id": msg["id"], "result": result}), flush=True)
"""

# 接続（``initialize``）に答えずに待ち続ける偽の ``codex app-server``。取り消しの後に残らないことを確かめる。
_HANGING_APP_SERVER = "import sys, time\nsys.stdin.readline()\ntime.sleep(60)\n"


def _patch_fake_app_server(monkeypatch, script: str, spawned: list | None = None) -> None:
    """同梱の SDK はそのまま使い、起動する子だけを ``script`` の Python に差し替える。"""
    import sys

    import openai_codex

    real = openai_codex.AsyncCodex

    def factory(config=None):
        client = real(config=openai_codex.CodexConfig(launch_args_override=(sys.executable, "-c", script)))
        if spawned is not None:
            spawned.append(client)
        return client

    monkeypatch.setattr(openai_codex, "AsyncCodex", factory)


class TestConnectFailureEvidence:
    """#3259: 接続の段階で子が終わったら、原因の手がかりを ``backend_failure`` に残す（伏せるものは伏せる）。"""

    @pytest.mark.asyncio
    async def test_child_exit_during_connect_records_stderr_exit_code_and_timing(self, monkeypatch):
        from pathlib import Path

        import doggies.services.runlog as runlog_mod
        from doggies.services.llm.backend import BackendFailure

        runlog = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)
        _patch_fake_app_server(monkeypatch, _DYING_APP_SERVER)
        backend = CodexBackend(spec=_spec(name="doberman-minutes-tag"), ctx=_StubContext())

        with pytest.raises(BackendFailure) as excinfo:
            async with backend:
                pass

        assert excinfo.value.reason == "connect_failed"
        assert excinfo.value.phase == "connect"
        failure = next(event for event in runlog.events if event["name"] == "backend_failure")
        assert failure["error_type"] == "TransportClosedError"
        assert failure["exit_code"] == 3
        assert failure["concurrent_connects"] == 1
        assert isinstance(failure["elapsed_ms"], int) and failure["elapsed_ms"] >= 0
        tail = failure["stderr_tail"]
        # 原因の手がかりは残る
        assert "failed to open state db" in tail
        assert "database is locked" in tail
        assert "\x1b[" not in tail
        # 伏せるものは、記録にも例外の文にも残らない
        for text in (tail, str(excinfo.value)):
            for secret in (
                "abc.def.ghi",
                "tok-123",
                "sk-proj-abcdefghijkl",
                "user.name@example.com",
                "someone",
                "A" * 48,
                str(Path.home()),
                str(Path.home()).replace("\\", "\\\\"),
                Path.home().name,
            ):
                assert secret not in text, secret
        assert "~" in tail

    @pytest.mark.asyncio
    async def test_records_nothing_extra_when_sdk_shape_is_unknown(self, monkeypatch):
        """SDK の非公開の形が無い（代役）ときは、従来どおりの項目と時間だけを書く。"""
        import sys
        import types

        import doggies.services.runlog as runlog_mod

        runlog = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)
        fake_mod = types.ModuleType("openai_codex")

        class _BoomCodex:
            def __init__(self, config=None):
                del config

            async def __aenter__(self):
                raise ConnectionError("codex daemon unreachable")

            async def __aexit__(self, *a):
                return False

        vars(fake_mod)["AsyncCodex"] = _BoomCodex
        vars(fake_mod)["CodexConfig"] = dict
        monkeypatch.setitem(sys.modules, "openai_codex", fake_mod)
        backend = CodexBackend(spec=_spec(name="shepherd-in-meeting"), ctx=_StubContext())

        with pytest.raises(RuntimeError):
            async with backend:
                pass

        failure = next(event for event in runlog.events if event["name"] == "backend_failure")
        assert {"stderr_tail", "exit_code"}.isdisjoint(failure)
        assert failure["concurrent_connects"] == 1
        assert failure["elapsed_ms"] >= 0

    @pytest.mark.asyncio
    async def test_concurrent_connects_start_one_at_a_time_and_then_run_in_parallel(self, monkeypatch):
        """同じプロセスの中の起動と initialize は 1 件ずつ。その後（thread とターン）は並行のまま。"""
        import openai_codex

        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        state = {"connecting": 0, "max_connecting": 0, "open": 0, "max_open": 0}

        class _Thread:
            id = "thread-1"

        class _Codex:
            def __init__(self, config=None):
                del config

            async def __aenter__(self):
                state["connecting"] += 1
                state["max_connecting"] = max(state["max_connecting"], state["connecting"])
                await asyncio.sleep(0.01)
                state["connecting"] -= 1
                return self

            async def __aexit__(self, *_args):
                return False

            async def thread_start(self, **_kwargs):
                return _Thread()

        monkeypatch.setattr(openai_codex, "AsyncCodex", _Codex)

        async def connect_and_hold():
            async with CodexBackend(spec=_spec(name="doberman-minutes-tag"), ctx=_StubContext()):
                state["open"] += 1
                state["max_open"] = max(state["max_open"], state["open"])
                await asyncio.sleep(0.05)
                state["open"] -= 1

        await asyncio.gather(*(connect_and_hold() for _ in range(6)))

        assert state["max_connecting"] == 1
        assert state["max_open"] > 1

    @pytest.mark.asyncio
    async def test_close_does_not_overlap_a_connect(self, monkeypatch):
        """子の終了も起動と重ねない（UAT: 会話の本体を閉じる最中に、題名の子の起動が失敗した）。"""
        import openai_codex

        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        state = {"busy": 0, "overlap": False}

        class _Thread:
            id = "thread-1"

        class _Codex:
            def __init__(self, config=None):
                del config

            async def _work(self):
                state["busy"] += 1
                state["overlap"] |= state["busy"] > 1
                await asyncio.sleep(0.02)
                state["busy"] -= 1

            async def __aenter__(self):
                await self._work()
                return self

            async def __aexit__(self, *_args):
                await self._work()
                return False

            async def thread_start(self, **_kwargs):
                return _Thread()

        monkeypatch.setattr(openai_codex, "AsyncCodex", _Codex)
        chat = CodexBackend(spec=_spec(name="husky-chat"), ctx=_StubContext())
        await chat.__aenter__()

        async def title():
            async with CodexBackend(spec=_spec(name="chat-title"), ctx=_StubContext()):
                pass

        await asyncio.gather(chat.__aexit__(None, None, None), title())

        assert state["overlap"] is False

    @pytest.mark.asyncio
    async def test_state_init_failure_is_retried_once_and_recorded(self, monkeypatch, tmp_path):
        """子が state の SQLite を作れずに終わったら、1 回だけやり直し、やり直したことを残す。"""
        import doggies.services.runlog as runlog_mod

        runlog = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)
        launches = tmp_path / "launches"
        _patch_fake_app_server(monkeypatch, _FLAKY_APP_SERVER.replace("LAUNCHES", repr(str(launches))))
        import openai_codex

        backend = CodexBackend(spec=_spec(name="chat-title"), ctx=_StubContext())
        codex_cm = openai_codex.AsyncCodex()
        try:
            await backend._open_app_server(codex_cm)
        finally:
            await codex_cm.close()

        assert launches.read_text() == "xx"  # 2 回起動した
        assert not [event for event in runlog.events if event["name"] == "backend_failure"]
        retry = next(event for event in runlog.events if event["name"] == "turn_retrying")
        assert retry["provider_cause"] == "codex_state_init_failed"
        assert retry["attempt"] == 1 and retry["max_attempts"] == 1
        assert retry["exit_code"] == 1

    @pytest.mark.asyncio
    async def test_other_connect_failures_are_not_retried(self, monkeypatch, tmp_path):
        import doggies.services.runlog as runlog_mod
        from doggies.services.llm.backend import BackendFailure

        runlog = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)
        _patch_fake_app_server(monkeypatch, _DYING_APP_SERVER)
        backend = CodexBackend(spec=_spec(name="doberman-minutes-tag"), ctx=_StubContext())

        with pytest.raises(BackendFailure):
            async with backend:
                pass

        assert not [event for event in runlog.events if event["name"] == "turn_retrying"]
        assert len([event for event in runlog.events if event["name"] == "backend_failure"]) == 1

    @pytest.mark.asyncio
    async def test_cancel_during_connect_closes_the_child(self, monkeypatch):
        """起動の途中で取り消されても（時間切れ・Ctrl+C・停止）、``codex app-server`` を残さない。"""
        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        spawned: list = []
        _patch_fake_app_server(monkeypatch, _HANGING_APP_SERVER, spawned)
        backend = CodexBackend(spec=_spec(name="doberman-minutes-tag"), ctx=_StubContext())

        async def connect():
            async with backend:
                pass

        task = asyncio.create_task(connect())
        for _ in range(200):
            await asyncio.sleep(0.01)
            proc = (
                getattr(getattr(getattr(spawned[0], "_client", None), "_sync", None), "_proc", None)
                if spawned
                else None
            )
            if proc is not None:
                break
        assert proc is not None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert proc.poll() is not None  # 子は閉じられている
        assert backend._codex_cm is None


def _patch_lifecycle_codex(
    monkeypatch,
    captured: dict,
    *,
    start_error: Exception | None = None,
    resume_error: Exception | None = None,
    resumed_thread_id: str = "thread-resumed",
):
    """Replace ``AsyncCodex`` while keeping the installed SDK enums intact."""
    import openai_codex

    class _Result:
        items: list = []
        usage = None
        final_response = "ok"

    class _Thread:
        def __init__(self, thread_id: str) -> None:
            self.id = thread_id

        async def turn(self, _prompt, **_kwargs):
            return _DoneTurn(_Result())

    class _Codex:
        def __init__(self, config=None):
            del config

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def thread_start(self, **kwargs):
            captured.setdefault("thread_start", []).append(kwargs)
            if start_error is not None:
                raise start_error
            return _Thread("thread-started")

        async def thread_resume(self, thread_id, **kwargs):
            captured.setdefault("thread_resume", []).append((thread_id, kwargs))
            if resume_error is not None:
                raise resume_error
            return _Thread(resumed_thread_id)

    monkeypatch.setattr(openai_codex, "AsyncCodex", _Codex)


class TestThreadLifecycle:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("resume", [False, True])
    async def test_stage_persona_preserves_codex_base_instructions(self, monkeypatch, resume):
        import doggies.services.runlog as runlog_mod

        captured: dict = {}
        runlog = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)
        _patch_lifecycle_codex(monkeypatch, captured)
        backend = CodexBackend(
            spec=_spec(name="husky-chat", requires_persistent_conversation=resume),
            ctx=_StubContext(_system_prompt="Stage persona", _extra={"resume": "thread-123"} if resume else {}),
        )

        async with backend:
            pass

        kwargs = captured["thread_resume"][0][1] if resume else captured["thread_start"][0]
        assert kwargs["developer_instructions"] == "Stage persona"
        assert "base_instructions" not in kwargs
        routing = [event for event in runlog.events if event["name"] == "codex_instruction_routing"]
        assert routing == [
            {
                "name": "codex_instruction_routing",
                "stage": "chat",
                "base_instructions_arg": "omitted",
                "persona_arg": "developer_instructions",
                "persona_present": True,
            }
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("access", ["none", "read", "write"])
    async def test_memory_intent_maps_to_scoped_mcp(self, monkeypatch, tmp_path, access):
        """#3682 AC-1〜3: 書く stage は書ける MCP、読むだけは今と同じ、宣言なしは入れない。"""
        from types import SimpleNamespace

        import doggies.services.llm.backend.codex as codex_mod
        import doggies.services.runlog as runlog_mod

        captured: dict = {}
        runlog = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)
        _patch_lifecycle_codex(monkeypatch, captured)
        checked: list = []

        async def status(_codex, thread_id, name):
            checked.append((thread_id, name))
            return SimpleNamespace(
                runtime_status=SimpleNamespace(value="connected"), tools_error=None, tools={"memory": {}}
            )

        monkeypatch.setattr(codex_mod, "_mcp_server_status", status)

        class Context(_StubContext):
            def memory_access(self):
                return access

        backend = CodexBackend(spec=_spec(), ctx=Context(_cwd=str(tmp_path)))
        async with backend:
            pass
        config = captured["thread_start"][0]["config"] or {}
        memory = config.get("mcp_servers", {}).get("doggies_memory")
        statuses = [event for event in runlog.events if event["name"] == "codex_memory_mcp_status"]
        if access == "none":
            assert memory is None
            assert checked == [] and statuses == []
            return
        assert memory["cwd"] == str(tmp_path.resolve())
        assert memory["enabled_tools"] == ["memory"]
        if access == "read":
            assert "--write" not in memory["args"]
            assert checked == [] and statuses == []
        else:
            assert memory["args"][-1] == "--write"
            assert checked == [("thread-started", "doggies_memory")]
            assert [(event["state"], event["reason"]) for event in statuses] == [("connected", "ready")]

    @pytest.mark.asyncio
    async def test_memory_writer_unavailable_refuses_to_start(self, monkeypatch, tmp_path):
        """#3682 AC-8: 書ける MCP が使えなければシェルに戻さず起動しない。理由は RunLog に残る。"""
        from types import SimpleNamespace

        from doggies.services.llm.backend import BackendFailure

        import doggies.services.llm.backend.codex as codex_mod
        import doggies.services.runlog as runlog_mod

        captured: dict = {}
        runlog = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)
        _patch_lifecycle_codex(monkeypatch, captured)

        async def status(*_args):
            return SimpleNamespace(
                runtime_status=SimpleNamespace(value="failed"), tools_error="MCP startup failed: timed out", tools={}
            )

        monkeypatch.setattr(codex_mod, "_mcp_server_status", status)

        class Context(_StubContext):
            def memory_access(self):
                return "write"

        with pytest.raises(BackendFailure, match="tools_list_timeout"):
            async with CodexBackend(spec=_spec(), ctx=Context(_cwd=str(tmp_path))):
                pass
        (event,) = [event for event in runlog.events if event["name"] == "codex_memory_mcp_status"]
        assert (event["state"], event["reason"]) == ("failed", "tools_list_timeout")

    @pytest.mark.asyncio
    async def test_persistent_stage_without_resume_starts_non_ephemeral_thread(self, monkeypatch):
        captured: dict = {}
        _patch_lifecycle_codex(monkeypatch, captured)
        backend = CodexBackend(
            spec=_spec(name="husky-chat", requires_persistent_conversation=True),
            ctx=_StubContext(),
        )

        async with backend:
            pass

        assert len(captured["thread_start"]) == 1
        assert captured["thread_start"][0]["ephemeral"] is False
        assert "thread_resume" not in captured

    @pytest.mark.asyncio
    async def test_resume_uses_only_thread_resume_without_ephemeral(self, monkeypatch):
        captured: dict = {}
        _patch_lifecycle_codex(monkeypatch, captured)
        backend = CodexBackend(
            spec=_spec(name="husky-chat", requires_persistent_conversation=True),
            ctx=_StubContext(_extra={"resume": "thread-123"}),
        )

        async with backend:
            pass

        assert "thread_start" not in captured
        assert len(captured["thread_resume"]) == 1
        thread_id, kwargs = captured["thread_resume"][0]
        assert thread_id == "thread-123"
        assert "ephemeral" not in kwargs

    @pytest.mark.asyncio
    async def test_resumed_thread_id_populates_turn_result(self, monkeypatch):
        captured: dict = {}
        _patch_lifecycle_codex(monkeypatch, captured, resumed_thread_id="thread-actual")
        backend = CodexBackend(
            spec=_spec(name="husky-chat", requires_persistent_conversation=True),
            ctx=_StubContext(_extra={"resume": "thread-requested"}),
        )

        async with backend as active:
            result = await active.turn("continue")

        assert result.session_id == "thread-actual"
        assert result.resume_command == "codex resume thread-actual"

    @pytest.mark.asyncio
    async def test_resume_failure_does_not_fallback_and_names_phase(self, monkeypatch):
        captured: dict = {}
        original = ConnectionError("resume unavailable")
        _patch_lifecycle_codex(monkeypatch, captured, resume_error=original)
        backend = CodexBackend(
            spec=_spec(name="husky-chat", requires_persistent_conversation=True),
            ctx=_StubContext(_extra={"resume": "secret-thread-token"}),
        )

        with pytest.raises(RuntimeError) as excinfo:
            async with backend:
                pass

        assert "thread_start" not in captured
        assert "Codex backend" in str(excinfo.value)
        assert "husky/chat" in str(excinfo.value)
        assert "thread_resume" in str(excinfo.value)
        assert "secret-thread-token" not in str(excinfo.value)
        assert excinfo.value.__cause__ is original

    @pytest.mark.asyncio
    async def test_start_failure_names_phase(self, monkeypatch):
        captured: dict = {}
        original = ConnectionError("start unavailable")
        _patch_lifecycle_codex(monkeypatch, captured, start_error=original)
        backend = CodexBackend(spec=_spec(name="husky-chat"), ctx=_StubContext())

        with pytest.raises(RuntimeError) as excinfo:
            async with backend:
                pass

        assert "thread_resume" not in captured
        assert "thread_start" in str(excinfo.value)
        assert excinfo.value.__cause__ is original

    @pytest.mark.asyncio
    async def test_unknown_extra_args_are_not_forwarded(self, monkeypatch):
        captured: dict = {}
        _patch_lifecycle_codex(monkeypatch, captured)
        backend = CodexBackend(
            spec=_spec(name="husky-chat"),
            ctx=_StubContext(_extra={"debug-file": "/tmp/debug.log", "unknown": "value"}),
        )

        async with backend:
            pass

        kwargs = captured["thread_start"][0]
        assert "debug-file" not in kwargs
        assert "unknown" not in kwargs
        assert "thread_resume" not in captured


class TestSkillsDenyConfig:
    """``config={"skills": {...}}`` は自犬の道具箱だけを候補に残す（#1490）。

    Codex config の ``skills.config`` は per-skill トグルしか持たない（実測で
    ``[skills] enabled = false`` は無視される）ため、allow-list ではなく
    「discover 済み全件 − 自犬 leaf」の deny-list として組み立てる。
    """

    def test_denies_everything_outside_the_toolbox(self):
        from doggies.services.llm.backend.codex import _skills_deny_config

        config = _skills_deny_config(
            ("data-list", "storyline"),
            ("data-list", "imagegen", "manage-pptx", "storyline"),
        )
        assert config == {
            "skills": {
                "config": [
                    {"name": "imagegen", "enabled": False},
                    {"name": "manage-pptx", "enabled": False},
                ]
            }
        }

    def test_nothing_to_deny_falls_back_to_sdk_default(self):
        from doggies.services.llm.backend.codex import _skills_deny_config

        assert _skills_deny_config(("data-list",), ("data-list",)) is None


def _fake_codex_class(discovered: tuple[str, ...], captured: dict):  # noqa: C901 - protocol test double
    """``skills/list`` に ``discovered`` を返し ``thread_start`` の kwargs を捕まえる double。

    生成モデルをそのまま組むことで、``_discovered_skill_names`` の読み取りが SDK の
    ``SkillsListResponse`` schema から外れたら落ちる（SimpleNamespace では拾えない）。
    """
    from openai_codex.generated.v2_all import (
        SkillMetadata,
        SkillScope,
        SkillsListEntry,
        SkillsListResponse,
    )

    response = SkillsListResponse(
        data=[
            SkillsListEntry(
                cwd="/tmp",
                errors=[],
                skills=[
                    SkillMetadata(
                        description="stub",
                        enabled=True,
                        name=name,
                        path=f"/tmp/skills/{name}",
                        scope=SkillScope.user,
                    )
                    for name in discovered
                ],
            )
        ]
    )

    from types import SimpleNamespace

    class _FakeRouter:
        def route_notification(self, _notification):
            pass

    class _FakeClient:
        def __init__(self):
            self._sync = SimpleNamespace(_router=_FakeRouter())

        async def request(self, method, params, *, response_model):
            captured.setdefault("request_methods", []).append(method)
            if method == "thread/loaded/list":
                return response_model.model_validate({"data": [], "nextCursor": None})
            if method == "thread/turns/list":
                return response_model.model_validate({"data": []})
            assert method == "skills/list"
            captured["skills_list_params"] = params
            return response

        async def turn_interrupt(self, _thread_id, _turn_id):
            return SimpleNamespace()

        async def thread_read(self, thread_id, include_turns=False):
            del include_turns
            return SimpleNamespace(thread=SimpleNamespace(session_id=thread_id))

    class _FakeThread:
        id = "thread-test"

    class _FakeCodex:
        def __init__(self, config=None):
            self._client = _FakeClient()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def thread_start(self, **kwargs):
            captured["thread_start"] = kwargs
            return _FakeThread()

    return _FakeCodex


@pytest.mark.skipif(
    not _HAS_OPENAI_CODEX,
    reason="openai-codex not installed on this platform (no manylinux wheel)",
)
class TestSkillScopingWiring:
    """``__aenter__`` が deny-list を ``thread_start(config=...)`` へ渡す（#1490）。"""

    async def _enter(self, monkeypatch, spec, tools, discovered) -> dict:
        captured: dict = {}
        monkeypatch.setattr("openai_codex.AsyncCodex", _fake_codex_class(discovered, captured))
        backend = CodexBackend(spec=spec, ctx=_StubContext(_allowed_tools=tools))
        async with backend:
            pass
        return captured

    @pytest.mark.asyncio
    async def test_passes_deny_list_for_skill_declaring_stage(self, monkeypatch):
        captured = await self._enter(
            monkeypatch,
            _spec(skill_names=("data-list", "storyline")),
            ("Read", "Skill"),
            ("data-list", "manage-pptx", "sniff", "storyline"),
        )
        assert captured["thread_start"]["config"] == {
            "skills": {
                "config": [
                    {"name": "manage-pptx", "enabled": False},
                    {"name": "sniff", "enabled": False},
                ]
            }
        }
        # discovery は thread の cwd に対して問い合わせる（cwd ごとに repo scope が変わる）。
        assert captured["skills_list_params"]["cwds"] == ["/tmp"]

    @pytest.mark.asyncio
    async def test_stage_without_skill_tool_keeps_native_discovery(self, monkeypatch):
        captured = await self._enter(
            monkeypatch,
            _spec(skill_names=("data-list",)),
            ("Read",),
            ("data-list", "manage-pptx"),
        )
        assert captured["thread_start"]["config"] is None
        # 絞らない stage では余計な round-trip も打たない。
        assert "skills_list_params" not in captured

    @pytest.mark.asyncio
    async def test_empty_toolbox_keeps_native_discovery(self, monkeypatch):
        captured = await self._enter(monkeypatch, _spec(), ("Read", "Skill"), ("data-list", "manage-pptx"))
        assert captured["thread_start"]["config"] is None
        assert "skills_list_params" not in captured

    @pytest.mark.asyncio
    async def test_husky_chat_end_to_end_excludes_other_dogs(self, monkeypatch):
        from doggies.services.llm.manifest import load_stage_manifest

        spec = load_stage_manifest("husky-chat")
        others = ("make-3points-pptx", "manage-pptx", "meeting-minutes", "sniff")
        captured = await self._enter(monkeypatch, spec, spec.allowed_tools, spec.skill_names + others)
        config = captured["thread_start"]["config"]
        denied = {e["name"] for e in config["skills"]["config"]}
        assert denied == set(others)
        assert denied.isdisjoint(spec.skill_names)
        assert config["features"]["multi_agent_v2"] == {
            "enabled": True,
            "max_concurrent_threads_per_session": 5,
        }
        assert "agents" not in config
        # A fresh thread is not materialized until its first user message;
        # thread/turns/list here is rejected by the real app-server.
        assert "thread/turns/list" not in captured["request_methods"]


async def _until(predicate: Callable[[], bool], timeout: float = 2) -> None:
    """``predicate`` が真になるまで待つ。規則を破った実装では待ち続けずに落とす。"""

    async def poll() -> None:
        while not predicate():
            await asyncio.sleep(0)

    await asyncio.wait_for(poll(), timeout=timeout)


class TestCodexExecutionSafety:
    @staticmethod
    def _limits(responses: int = 200) -> ExecutionLimits:
        return ExecutionLimits(
            max_turns=64,
            max_model_responses=responses,
            max_duration_seconds=1800,
            max_cost_usd=20,
            subagents=SubagentLimits(max_depth=1, max_concurrent=4, max_total=4),
        )

    def test_native_config_keeps_multi_agent_and_counts_root_explicitly(self):
        from doggies.services.llm.backend.codex import _codex_execution_config

        config = _codex_execution_config(_spec(execution_limits=self._limits()))
        assert config == {
            "features": {
                "multi_agent_v2": {
                    "enabled": True,
                    "max_concurrent_threads_per_session": 5,
                }
            }
        }

    def test_effective_limits_log_distinguishes_common_and_native_controls(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        runlog = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)
        import asyncio

        from doggies.services.llm.backend.codex import _CodexTreeSupervisor

        spec = _spec(name="husky-chat", execution_limits=self._limits())
        backend = CodexBackend(spec=spec, ctx=_StubContext())
        backend._execution_supervisor = _CodexTreeSupervisor(spec=spec, loop=asyncio.new_event_loop())
        backend._record_execution_limits()
        event = next(row for row in runlog.events if row["name"] == "execution_limits")
        assert event["aggregate_usage_limit"] == 200
        assert event["aggregate_usage_unit"] == "model_responses"
        assert event["aggregate_usage_scope"] == "root_and_all_descendants"
        assert event["subagent_max_concurrent"] == 4
        assert event["subagent_count_excludes_root"] is True
        assert event["provider_native_not_applicable"] == ["max_turns", "max_cost_usd"]
        for name in event["provider_native_not_applicable"]:
            assert event["limits"][name]["enforced_by"] == "none"
            assert event["limits"][name]["reason"]
        assert event["limits"]["max_model_responses"]["enforced_by"] == "doggies"
        assert event["limits"]["subagents.max_concurrent"]["enforced_by"] == "provider"
        # #3680 AC-4: 見張り役が付く stage では、子の階層と合計数を doggies が止める
        for name in ("subagents.max_depth", "subagents.max_total"):
            assert event["limits"][name] == {
                "configured": event["limits"][name]["configured"],
                "enforced_by": "doggies",
                "reason": "subagent_spawn_notifications",
            }

    def test_unsupervised_stage_keeps_subagent_limits_unenforced(self, monkeypatch):
        """#3680 AC-4: 見張り役が付かない stage では、止めていない上限を ``none`` のまま記録する。"""
        import doggies.services.runlog as runlog_mod

        runlog = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)
        limits = ExecutionLimits(max_turns=64, subagents=SubagentLimits(max_depth=1, max_total=4))
        backend = CodexBackend(spec=_spec(name="husky-chat", execution_limits=limits), ctx=_StubContext())
        backend._record_execution_limits()
        event = next(row for row in runlog.events if row["name"] == "execution_limits")
        for name, reason in (
            ("subagents.max_depth", "child_depth_not_monitored"),
            ("subagents.max_total", "total_children_not_counted"),
        ):
            assert event["limits"][name]["enforced_by"] == "none"
            assert event["limits"][name]["reason"] == reason
        assert "subagents.max_depth" in event["provider_native_not_applicable"]

    @staticmethod
    def _spawn(parent: str, child: str, path: str = "/root/a"):
        """親スレッドに届く子の起動の通知（実測の形、#3680）。"""
        from types import SimpleNamespace

        from openai_codex.generated.v2_all import ItemStartedNotification

        payload = ItemStartedNotification.model_validate(
            {
                "item": {
                    "type": "subAgentActivity",
                    "id": f"call-{child}",
                    "kind": "started",
                    "agentPath": path,
                    "agentThreadId": child,
                },
                "startedAtMs": 0,
                "threadId": parent,
                "turnId": f"{parent}-turn",
            }
        )
        return SimpleNamespace(method="item/started", payload=payload)

    def _spawn_supervisor(self, monkeypatch, limits: ExecutionLimits):
        import doggies.services.runlog as runlog_mod
        from doggies.services.llm.backend.codex import _CodexTreeSupervisor

        runlog = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)
        supervisor = _CodexTreeSupervisor(spec=_spec(execution_limits=limits), loop=asyncio.get_running_loop())
        supervisor._reset_turn()  # noqa: SLF001 - isolated notification contract
        supervisor._root_thread_id = "root"  # noqa: SLF001
        supervisor._active.add(("root", "turn"))  # noqa: SLF001
        stopped: list[dict] = []

        async def stop_tree(_root, fields, *, on_unverified):
            del on_unverified
            stopped.append(fields)

        monkeypatch.setattr(supervisor, "_stop_tree", stop_tree)
        return supervisor, runlog, stopped

    @staticmethod
    async def _assert_still_running(supervisor, monitor, stopped) -> None:
        await _until(lambda: supervisor._events.empty())  # noqa: SLF001
        await asyncio.sleep(0)
        assert not monitor.done()
        assert stopped == []

    @pytest.mark.asyncio
    async def test_fifth_child_stops_the_tree_on_total_limit(self, monkeypatch):
        """#3680 AC-1: 合計 4 の stage で 5 つ目の子の起動を観測したら止める。4 つ目までは止めない。"""
        supervisor, runlog, stopped = self._spawn_supervisor(monkeypatch, self._limits())
        monitor = asyncio.create_task(supervisor._monitor(("root", "turn")))  # noqa: SLF001
        for index in range(4):
            await supervisor._events.put(self._spawn("root", f"child-{index}"))  # noqa: SLF001
        await self._assert_still_running(supervisor, monitor, stopped)
        await supervisor._events.put(self._spawn("root", "child-4"))  # noqa: SLF001
        with pytest.raises(TurnBudgetExhausted) as excinfo:
            await asyncio.wait_for(monitor, timeout=2)
        assert excinfo.value.limit_name == "subagents.max_total"
        assert "合計数の上限（4）" in str(excinfo.value)
        assert stopped == [
            {"reason": "subagents.max_total", "limit_name": "subagents.max_total", "configured": 4, "observed": 5}
        ]
        started = [row for row in runlog.events if row["name"] == "subagent_started"]
        assert [row["total"] for row in started] == [1, 2, 3, 4, 5]
        assert {row["depth"] for row in started} == {1}
        assert all(row["parent_id"] == "root" for row in started)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("parent_known", [True, False])
    async def test_grandchild_stops_the_tree_on_depth_limit(self, monkeypatch, parent_known):
        """#3680 AC-2: 階層 1 の stage で、子が子を起動した通知を観測したら止める。

        深さの分からない親（root 以外）からの起動も深さ 2 以上として止め、下限であることを残す。
        """
        supervisor, runlog, stopped = self._spawn_supervisor(monkeypatch, self._limits())
        if parent_known:
            await supervisor._events.put(self._spawn("root", "child"))  # noqa: SLF001
        await supervisor._events.put(self._spawn("child", "grandchild", "/root/a/b"))  # noqa: SLF001
        with pytest.raises(TurnBudgetExhausted) as excinfo:
            await asyncio.wait_for(supervisor._monitor(("root", "turn")), timeout=2)  # noqa: SLF001
        assert excinfo.value.limit_name == "subagents.max_depth"
        assert "階層の上限（1）" in str(excinfo.value)
        assert stopped == [
            {"reason": "subagents.max_depth", "limit_name": "subagents.max_depth", "configured": 1, "observed": 2}
        ]
        grandchild = [row for row in runlog.events if row["name"] == "subagent_started"][-1]
        assert grandchild["parent_id"] == "child"
        assert grandchild["depth"] == 2
        assert grandchild["parent_depth_known"] is parent_known

    @pytest.mark.asyncio
    async def test_undeclared_subagent_limits_do_not_stop(self, monkeypatch):
        """#3680 AC-3: 階層と合計数を宣言していない stage では、同じ通知で止めない。"""
        limits = ExecutionLimits(max_model_responses=200, subagents=SubagentLimits(max_concurrent=4))
        supervisor, runlog, stopped = self._spawn_supervisor(monkeypatch, limits)
        monitor = asyncio.create_task(supervisor._monitor(("root", "turn")))  # noqa: SLF001
        for index in range(6):
            await supervisor._events.put(self._spawn("root", f"child-{index}"))  # noqa: SLF001
        await supervisor._events.put(self._spawn("child-0", "grandchild", "/root/a/b"))  # noqa: SLF001
        await self._assert_still_running(supervisor, monitor, stopped)
        assert len([row for row in runlog.events if row["name"] == "subagent_started"]) == 7
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_spawn_counting_dedupes_and_resets_total_per_turn(self, monkeypatch):
        """#3680 AC-8: 重なった通知は二重に数えず、合計はターンごと、深さはターンをまたいで持つ。"""
        supervisor, runlog, stopped = self._spawn_supervisor(monkeypatch, self._limits())
        monitor = asyncio.create_task(supervisor._monitor(("root", "turn")))  # noqa: SLF001
        for index in range(4):
            await supervisor._events.put(self._spawn("root", f"child-{index}"))  # noqa: SLF001
            await supervisor._events.put(self._spawn("root", f"child-{index}"))  # noqa: SLF001
        await self._assert_still_running(supervisor, monitor, stopped)
        assert len([row for row in runlog.events if row["name"] == "subagent_started"]) == 4
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)

        supervisor._reset_turn()  # noqa: SLF001 - next request
        supervisor._active.add(("root", "turn-2"))  # noqa: SLF001
        monitor = asyncio.create_task(supervisor._monitor(("root", "turn-2")))  # noqa: SLF001
        for index in range(4):
            await supervisor._events.put(self._spawn("root", f"next-{index}"))  # noqa: SLF001
        await self._assert_still_running(supervisor, monitor, stopped)
        # 前のターンの子が孫を起動したら、引き継いだ深さで止める
        await supervisor._events.put(self._spawn("child-0", "grandchild", "/root/a/b"))  # noqa: SLF001
        with pytest.raises(TurnBudgetExhausted) as excinfo:
            await asyncio.wait_for(monitor, timeout=2)
        assert excinfo.value.limit_name == "subagents.max_depth"

    @pytest.mark.asyncio
    async def test_spawn_limit_stop_records_the_limit_name(self, monkeypatch):
        """#3680 AC-1: 実際の木の停止を通して、停止の記録に上限の名前が残る。"""
        from types import SimpleNamespace

        import doggies.services.runlog as runlog_mod
        from doggies.services.llm.backend.codex import _CodexTreeSupervisor

        runlog = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)

        class _Client:
            def __init__(self):
                self.interrupted: list[tuple[str, str]] = []

            async def thread_read(self, thread_id, include_turns=False):
                del thread_id, include_turns
                return SimpleNamespace(thread=SimpleNamespace(session_id="tree"))

            async def turn_interrupt(self, thread_id, turn_id):
                self.interrupted.append((thread_id, turn_id))

            async def request(self, method, params, *, response_model):
                del params
                if method == "thread/loaded/list":
                    return response_model.model_validate({"data": ["root"], "nextCursor": None})
                return response_model.model_validate({"data": []})

        client = _Client()
        supervisor = _CodexTreeSupervisor(
            spec=_spec(name="husky-chat", execution_limits=self._limits()), loop=asyncio.get_running_loop()
        )
        await supervisor.bind(SimpleNamespace(_client=client), "root")
        supervisor._reset_turn()  # noqa: SLF001
        supervisor._active.add(("root", "turn"))  # noqa: SLF001
        await supervisor._events.put(self._spawn("root", "child"))  # noqa: SLF001
        await supervisor._events.put(self._spawn("child", "grandchild", "/root/a/b"))  # noqa: SLF001
        with pytest.raises(TurnBudgetExhausted):
            await asyncio.wait_for(supervisor._monitor(("root", "turn")), timeout=2)  # noqa: SLF001
        assert client.interrupted[0] == ("root", "turn")
        stopped = [row for row in runlog.events if row["name"] == "turn_execution_stopped"]
        assert len(stopped) == 1
        assert stopped[0]["reason"] == "budget_exhausted"
        assert stopped[0]["limit_name"] == "subagents.max_depth"
        assert stopped[0]["configured"] == 1
        assert stopped[0]["observed"] == 2

    @pytest.mark.asyncio
    async def test_cached_reuse_above_old_token_limit_does_not_stop_short_research(self, monkeypatch):
        from types import SimpleNamespace

        import doggies.services.runlog as runlog_mod
        from doggies.services.llm.backend.codex import _CodexTreeSupervisor

        runlog = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)
        supervisor = _CodexTreeSupervisor(
            spec=_spec(execution_limits=self._limits(responses=200)), loop=asyncio.get_running_loop()
        )
        supervisor._reset_turn()  # noqa: SLF001 - isolated notification contract
        root = ("root", "turn")
        supervisor._root_thread_id = "root"  # noqa: SLF001
        supervisor._active.add(root)  # noqa: SLF001
        monitor = asyncio.create_task(supervisor._monitor(root))  # noqa: SLF001
        for response in range(1, 8):
            totals = SimpleNamespace(
                total_tokens=response * 40_000,
                input_tokens=response * 39_000,
                cached_input_tokens=response * 35_000,
                output_tokens=response * 1_000,
            )
            await supervisor._events.put(  # noqa: SLF001
                SimpleNamespace(
                    method="thread/tokenUsage/updated",
                    payload=SimpleNamespace(
                        thread_id="root",
                        turn_id="turn",
                        token_usage=SimpleNamespace(total=totals, last=SimpleNamespace(total_tokens=40_000)),
                    ),
                )
            )
        await asyncio.sleep(0)
        assert not monitor.done()
        assert supervisor._response_count == 7  # noqa: SLF001
        observations = [row for row in runlog.events if row["name"] == "turn_usage_updated"]
        assert observations[-1]["tree_tokens"] == 280_000
        assert observations[-1]["cached_input_tokens"] == 245_000
        assert observations[-1]["cached_input_is_part_of_input"] is True
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
        supervisor._reset_turn()  # noqa: SLF001 - next explicit request has fresh counters
        assert supervisor._response_count == 0  # noqa: SLF001

    @pytest.mark.asyncio
    async def test_missing_model_response_notification_fails_closed(self, monkeypatch):
        from types import SimpleNamespace

        from doggies.services.llm.backend import BackendFailure
        from doggies.services.llm.backend.codex import _CodexTreeSupervisor

        supervisor = _CodexTreeSupervisor(spec=_spec(execution_limits=self._limits()), loop=asyncio.get_running_loop())
        root = ("root", "turn")
        supervisor._root_thread_id = "root"  # noqa: SLF001
        supervisor._active.add(root)  # noqa: SLF001
        stopped = []

        async def stop_tree(_root, fields, *, on_unverified):
            del on_unverified
            stopped.append(fields)

        monkeypatch.setattr(supervisor, "_stop_tree", stop_tree)
        await supervisor._events.put(  # noqa: SLF001
            SimpleNamespace(
                method="turn/completed",
                payload=SimpleNamespace(
                    thread_id="root", turn=SimpleNamespace(id="turn", status=SimpleNamespace(value="completed"))
                ),
            )
        )
        with pytest.raises(BackendFailure, match="observations are unavailable"):
            await supervisor._monitor(root)  # noqa: SLF001
        assert stopped == [{"reason": "response_observation_missing"}]

    @pytest.mark.asyncio
    async def test_usage_gap_does_not_undercount_responses(self, monkeypatch):
        from types import SimpleNamespace

        from doggies.services.llm.backend import BackendFailure
        from doggies.services.llm.backend.codex import _CodexTreeSupervisor

        supervisor = _CodexTreeSupervisor(spec=_spec(execution_limits=self._limits()), loop=asyncio.get_running_loop())
        root = ("root", "turn")
        supervisor._root_thread_id = "root"  # noqa: SLF001
        supervisor._active.add(root)  # noqa: SLF001
        supervisor._usage_totals[root] = 100  # noqa: SLF001
        stopped = []

        async def stop_tree(_root, fields, *, on_unverified):
            del on_unverified
            stopped.append(fields)

        monkeypatch.setattr(supervisor, "_stop_tree", stop_tree)
        await supervisor._events.put(  # noqa: SLF001
            SimpleNamespace(
                method="thread/tokenUsage/updated",
                payload=SimpleNamespace(
                    thread_id="root",
                    turn_id="turn",
                    token_usage=SimpleNamespace(
                        total=SimpleNamespace(total_tokens=300), last=SimpleNamespace(total_tokens=100)
                    ),
                ),
            )
        )
        with pytest.raises(BackendFailure, match="observations are unavailable"):
            await supervisor._monitor(root)  # noqa: SLF001
        assert stopped == [{"reason": "response_observation_invalid"}]

    @pytest.mark.asyncio
    async def test_preflight_lists_missing_private_capabilities(self):
        from types import SimpleNamespace

        from doggies.services.llm.backend.codex import _CodexTreeSupervisor

        supervisor = _CodexTreeSupervisor(
            spec=_spec(execution_limits=self._limits()),
            loop=asyncio.get_running_loop(),
        )
        with pytest.raises(RuntimeError) as excinfo:
            supervisor.install(SimpleNamespace(_client=SimpleNamespace()))
        message = str(excinfo.value)
        assert "usage_tap" in message
        assert "interrupt" in message
        assert "child_terminal_tracking" in message

    @pytest.mark.asyncio
    async def test_backend_preflight_fails_before_thread_start(self, monkeypatch):
        import openai_codex

        called = {"entered": False, "thread_start": False}

        class _MissingCapabilities:
            def __init__(self, config=None):
                self._client = object()

            async def __aenter__(self):
                called["entered"] = True
                return self

            async def __aexit__(self, *_args):
                return False

            async def thread_start(self, **_kwargs):
                called["thread_start"] = True

        monkeypatch.setattr(openai_codex, "AsyncCodex", _MissingCapabilities)
        backend = CodexBackend(spec=_spec(execution_limits=self._limits()), ctx=_StubContext())
        with pytest.raises(RuntimeError) as excinfo:
            async with backend:
                pass
        assert "usage_tap" in str(excinfo.value)
        assert called == {"entered": False, "thread_start": False}

    @pytest.mark.asyncio
    async def test_notification_tap_copies_and_preserves_sdk_delivery(self):
        from types import SimpleNamespace

        from doggies.services.llm.backend.codex import _CodexTreeSupervisor

        delivered: list[object] = []
        router = SimpleNamespace(route_notification=delivered.append)
        client = SimpleNamespace(
            _sync=SimpleNamespace(_router=router),
            request=lambda: None,
            thread_read=lambda: None,
            turn_interrupt=lambda: None,
        )
        supervisor = _CodexTreeSupervisor(
            spec=_spec(execution_limits=self._limits()),
            loop=asyncio.get_running_loop(),
        )
        supervisor.install(SimpleNamespace(_client=client))
        notification = SimpleNamespace(method="test", payload=None)
        router.route_notification(notification)
        await asyncio.sleep(0)
        assert delivered == [notification]
        assert supervisor._events.get_nowait() is notification  # noqa: SLF001
        supervisor.restore()
        assert router.route_notification == delivered.append

    @pytest.mark.asyncio
    async def test_tree_usage_interrupts_root_children_and_late_spawn(self, monkeypatch):  # noqa: C901
        from types import SimpleNamespace

        import doggies.services.runlog as runlog_mod

        from doggies.services.llm.backend.codex import _CodexTreeSupervisor

        runlog = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)
        root_done = asyncio.Event()

        class _Client:
            def __init__(self):
                self.active = {"root": "root-turn", "child": "child-turn"}
                self.sessions = {"root": "tree", "child": "tree", "late": "tree", "other": "other-tree"}
                self.interrupted: list[tuple[str, str]] = []
                self.spawned_late = False

            async def thread_read(self, thread_id, include_turns=False):
                del include_turns
                return SimpleNamespace(thread=SimpleNamespace(session_id=self.sessions[thread_id]))

            async def turn_interrupt(self, thread_id, turn_id):
                self.interrupted.append((thread_id, turn_id))
                self.active.pop(thread_id, None)
                if thread_id == "root" and not self.spawned_late:
                    self.spawned_late = True
                    self.active["late"] = "late-turn"
                    root_done.set()
                return SimpleNamespace()

            async def request(self, method, params, *, response_model):
                if method == "thread/loaded/list":
                    ids = list(self.sessions)
                    return response_model.model_validate({"data": ids, "nextCursor": None})
                assert method == "thread/turns/list"
                thread_id = params["threadId"]
                turn_id = self.active.get(thread_id)
                data = [] if turn_id is None else [{"id": turn_id, "status": "inProgress", "items": []}]
                return response_model.model_validate({"data": data})

        client = _Client()
        codex = SimpleNamespace(_client=client)
        spec = _spec(execution_limits=self._limits(responses=3))
        supervisor = _CodexTreeSupervisor(spec=spec, loop=asyncio.get_running_loop())
        await supervisor.bind(codex, "root")

        class _Handle:
            id = "root-turn"
            thread_id = "root"

            async def stream(self):
                from openai_codex.generated.v2_all import ThreadItem

                await root_done.wait()
                # 中断された root turn の結果。collector は root turn の item だけを集める（#2707）
                items = [
                    ThreadItem.model_validate({"type": "agentMessage", "id": "m1", "text": "調べ始めます"}),
                    ThreadItem.model_validate({"type": "reasoning", "id": "r1", "summary": [], "content": []}),
                    ThreadItem.model_validate({"type": "agentMessage", "id": "m2", "text": "途中の結論"}),
                ]
                for item in items:
                    yield SimpleNamespace(
                        method="item/completed",
                        payload=SimpleNamespace(
                            thread_id=self.thread_id,
                            turn_id=self.id,
                            item=item,
                        ),
                    )
                yield SimpleNamespace(
                    method="turn/completed",
                    payload=SimpleNamespace(
                        thread_id=self.thread_id,
                        turn=SimpleNamespace(
                            id=self.id,
                            status=SimpleNamespace(value="interrupted"),
                            error=None,
                            started_at=None,
                            completed_at=None,
                            duration_ms=None,
                        ),
                    ),
                )

        class _Thread:
            async def turn(self, _prompt, **_kwargs):
                return _Handle()

        backend = CodexBackend(spec=spec, ctx=_StubContext())
        backend._thread = _Thread()
        backend._execution_supervisor = supervisor
        task = asyncio.create_task(backend.turn("go"))
        await asyncio.sleep(0)

        def notification(method, **payload):
            return SimpleNamespace(method=method, payload=SimpleNamespace(**payload))

        in_progress = SimpleNamespace(value="inProgress")
        await supervisor._events.put(  # noqa: SLF001 - contract-level state machine fixture
            notification(
                "turn/started",
                thread_id="child",
                turn=SimpleNamespace(id="child-turn", status=in_progress),
            )
        )
        usage = lambda total, last=None: SimpleNamespace(  # noqa: E731 - compact protocol fixture
            total=SimpleNamespace(total_tokens=total),
            last=SimpleNamespace(total_tokens=total if last is None else last),
        )
        await supervisor._events.put(  # noqa: SLF001
            notification("thread/tokenUsage/updated", thread_id="root", turn_id="root-turn", token_usage=usage(100))
        )
        await supervisor._events.put(  # noqa: SLF001
            notification("thread/tokenUsage/updated", thread_id="root", turn_id="root-turn", token_usage=usage(150, 50))
        )
        await asyncio.sleep(0)
        assert not task.done()  # two root responses are below the three-response ceiling
        await supervisor._events.put(  # noqa: SLF001
            notification(
                "thread/tokenUsage/updated",
                thread_id="child",
                turn_id="child-turn",
                token_usage=usage(120),
            )
        )

        with pytest.raises(TurnBudgetExhausted) as excinfo:
            await task
        assert excinfo.value.limit_name == "max_model_responses"
        assert excinfo.value.partial_text == "調べ始めます\n\n途中の結論"
        assert client.interrupted[0] == ("root", "root-turn")
        assert set(client.interrupted[1:]) == {("child", "child-turn"), ("late", "late-turn")}
        assert all(thread_id != "other" for thread_id, _turn_id in client.interrupted)
        stopped = [row for row in runlog.events if row["name"] == "turn_execution_stopped"]
        assert len(stopped) == 1
        assert stopped[0]["reason"] == "budget_exhausted"
        assert stopped[0]["limit_name"] == "max_model_responses"
        assert stopped[0]["configured"] == 3
        assert stopped[0]["observed"] == 3

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stop_reason", ["user_stop", "max_duration_seconds"])
    async def test_user_stop_interrupts_root_and_children_and_returns_stopped(self, monkeypatch, stop_reason):
        """#2727 AC-12: 見張り役の下で子 agent が動いている最中の停止は、全体を止めて ``stopped=True`` で返す。"""
        from types import SimpleNamespace

        import doggies.services.runlog as runlog_mod
        from doggies.services.llm.backend.codex import _CodexTreeSupervisor

        runlog = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)
        root_done = asyncio.Event()

        class _Client:
            def __init__(self):
                self.active = {"root": "root-turn", "child": "child-turn"}
                self.interrupted: list[tuple[str, str]] = []

            async def thread_read(self, thread_id, include_turns=False):
                del include_turns
                return SimpleNamespace(thread=SimpleNamespace(session_id="tree"))

            async def turn_interrupt(self, thread_id, turn_id):
                self.interrupted.append((thread_id, turn_id))
                self.active.pop(thread_id, None)
                if thread_id == "root":
                    root_done.set()
                return SimpleNamespace()

            async def request(self, method, params, *, response_model):
                if method == "thread/loaded/list":
                    return response_model.model_validate({"data": ["root", "child"], "nextCursor": None})
                turn_id = self.active.get(params["threadId"])
                data = [] if turn_id is None else [{"id": turn_id, "status": "inProgress", "items": []}]
                return response_model.model_validate({"data": data})

        client = _Client()
        spec = _spec(name="husky-chat", execution_limits=self._limits(responses=10_000))
        supervisor = _CodexTreeSupervisor(spec=spec, loop=asyncio.get_running_loop())
        await supervisor.bind(SimpleNamespace(_client=client), "root")

        class _Handle:
            id = "root-turn"
            thread_id = "root"

            async def stream(self):
                from openai_codex.generated.v2_all import ThreadItem, TurnStatus

                await root_done.wait()
                items = [ThreadItem.model_validate({"type": "agentMessage", "id": "m1", "text": "途中まで"})]
                for item in items:
                    yield SimpleNamespace(
                        method="item/completed",
                        payload=SimpleNamespace(
                            thread_id=self.thread_id,
                            turn_id=self.id,
                            item=item,
                        ),
                    )
                yield SimpleNamespace(
                    method="turn/completed",
                    payload=SimpleNamespace(
                        thread_id=self.thread_id,
                        turn=SimpleNamespace(
                            id=self.id,
                            status=TurnStatus.interrupted,
                            error=None,
                            started_at=None,
                            completed_at=None,
                            duration_ms=None,
                        ),
                    ),
                )

        class _Thread:
            id = "root"

            async def turn(self, _prompt, **_kwargs):
                return _Handle()

        backend = CodexBackend(spec=spec, ctx=_StubContext())
        backend._thread = _Thread()
        backend._execution_supervisor = supervisor
        task = asyncio.create_task(backend.turn("go"))
        await _until(lambda: any(row["name"] == "prompt_sent" for row in runlog.events))
        await supervisor._events.put(  # noqa: SLF001 - contract-level state machine fixture
            SimpleNamespace(
                method="turn/started",
                payload=SimpleNamespace(
                    thread_id="child", turn=SimpleNamespace(id="child-turn", status=SimpleNamespace(value="inProgress"))
                ),
            )
        )
        await asyncio.sleep(0)
        await backend.interrupt(reason=stop_reason)
        result = await asyncio.wait_for(task, timeout=5)

        assert result.stopped is True and result.text == "途中まで"
        assert result.session_id == "root"
        assert client.interrupted[0] == ("root", "root-turn")
        assert ("child", "child-turn") in client.interrupted
        requested = next(row for row in runlog.events if row["name"] == "turn_execution_stop_requested")
        assert requested["reason"] == stop_reason and "limit_name" not in requested
        quiescent = next(row for row in runlog.events if row["name"] == "turn_execution_tree_quiescent")
        assert quiescent["reason"] == stop_reason
        assert len([row for row in runlog.events if row["name"] == "turn_interrupted"]) == (stop_reason == "user_stop")
        assert not [row for row in runlog.events if row["name"] == "turn_execution_stopped"]

    @pytest.mark.asyncio
    async def test_supervised_thread_announces_the_root_id_not_the_tree_id(self, monkeypatch):
        """#2727: 名乗る ID は再開に渡す root の ``thread.id``。全体の ID は見張り役の中だけで使う。"""
        from types import SimpleNamespace

        import doggies.services.runlog as runlog_mod

        runlog = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)
        base = _fake_codex_class((), {})

        class _TreeCodex(base):
            def __init__(self, config=None):
                super().__init__()

                async def thread_read(thread_id, include_turns=False):
                    del thread_id, include_turns
                    return SimpleNamespace(thread=SimpleNamespace(session_id="tree-id"))

                self._client.thread_read = thread_read

        monkeypatch.setattr("openai_codex.AsyncCodex", _TreeCodex)
        backend = CodexBackend(spec=_spec(execution_limits=self._limits()), ctx=_StubContext())
        async with backend:
            assert backend._execution_supervisor is not None
            assert backend._execution_supervisor._session_id == "tree-id"  # noqa: SLF001

        announced = [row["session_id"] for row in runlog.events if row["name"] == "session_id"]
        assert announced == ["thread-test"]


class TestStageCatalogCodexFields:
    """Sanity-check the husky stage catalog values exposed to Codex.

    husky は継続対話の order 1 stage のみ（#1003 で 7 phase pipeline を廃止）。
    """

    def test_husky_stages_have_codex_value(self):
        from doggies.commands.husky.stages import HUSKY_CHAT
        from doggies.services.llm.manifest import load_stage_manifest

        # catalog から消えた slug へ戻すと初回 title/chat が 400 になる（#2379）。
        assert HUSKY_CHAT.models.codex == "gpt-6.1-sol"
        assert load_stage_manifest("chat-title").models.codex == "gpt-6-luna"

    def test_shepherd_stages_are_codex_eligible(self):
        """Both shepherd stages declare a codex model and have no remaining
        hard Codex gate.

        ``requires_skill_discovery=True`` is satisfied at runtime via
        ``.agents/skills/`` injection (no longer a factory gate), and
        ``requires_claude_code_settings_hooks`` is not set on either stage
        (post_meeting does not prompt for ``git commit``). So
        ``factory.resolve(backend_name='codex')`` accepts both stages
        without ``--ignore-capabilities``.
        """
        from doggies.commands.shepherd.stages import (
            SHEPHERD_BACKYARD_CHAT,
            SHEPHERD_POST_MEETING,
            SHEPHERD_PRE_MEETING,
        )

        assert SHEPHERD_PRE_MEETING.models.codex == "gpt-6.1-sol"
        assert SHEPHERD_BACKYARD_CHAT.models.codex == "gpt-6.1-sol"
        assert SHEPHERD_POST_MEETING.models.codex == "gpt-6.1-sol"
        assert SHEPHERD_BACKYARD_CHAT.requires_claude_code_settings_hooks is False
        assert SHEPHERD_POST_MEETING.requires_claude_code_settings_hooks is False

    def test_shepherd_listen_codex_accepted_by_default(self):
        """``factory.resolve(backend_name='codex')`` builds a Codex backend
        for the persistent backyard-chat stage of ``shepherd listen`` without any
        escape hatch — the skill-discovery flag is no longer a hard gate.
        """
        from doggies.commands.shepherd.stages import SHEPHERD_BACKYARD_CHAT

        backend = resolve(SHEPHERD_BACKYARD_CHAT, ctx=_StubContext(), backend_name="codex")
        assert backend.spec is SHEPHERD_BACKYARD_CHAT

    def test_shepherd_post_meeting_codex_accepted_by_default(self):
        from doggies.commands.shepherd.stages import SHEPHERD_POST_MEETING

        backend = resolve(SHEPHERD_POST_MEETING, ctx=_StubContext(), backend_name="codex")
        assert backend.spec is SHEPHERD_POST_MEETING


class _CommandItemStub:
    """``_record_item`` が Bash として扱う ``command`` 系 ThreadItem の代役（型名で判別される）。"""

    def __init__(self, command: str, aggregated_output: str = "") -> None:
        self.command = command
        self.aggregated_output = aggregated_output
        self.exit_code = 0
        self.id = "item_1"


class _FakeRunLog:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self.skill_unresolved: list[dict] = []
        # ``ClaudeBackend._stderr_sink`` が触る 2 つ（tool_scope の形を claude と突き合わせる
        # 対称性テストが ClaudeBackend._build_options を通すため）。
        self.claude_stderr_path = None

    def event_sync(self, name: str, **fields) -> None:
        self.events.append({"name": name, **fields})

    def mark_failed(self, reason: str, **fields) -> None:
        self.skill_unresolved.append({"reason": reason, **fields})

    def ensure_dir(self) -> None:
        pass


class TestToolUseHintTruncation:
    """#1445: RunLog / ``ToolUse`` は従来どおり 80 字、観測 callback だけ切り詰め前の生値を受ける。"""

    _LONG_COMMAND = (
        "rg --files '/Users/tester/OneDrive - Example Holdings Co/Projects/dev_alpha/1_Communication/Minutes'"
    )

    def _record(self, command: str):
        backend = CodexBackend(spec=_spec(), ctx=_StubContext())
        runlog = _FakeRunLog()
        seen: list[tuple[str, str]] = []
        backend.on_tool_use = lambda tool, hint: seen.append((tool, hint))
        tool_uses: list = []
        tool_results: list = []
        backend._record_item(
            _CommandItemStub(command),
            runlog=runlog,
            stage="listen",
            tool_uses=tool_uses,
            tool_results=tool_results,
        )
        return runlog, seen, tool_uses

    def test_callback_receives_untruncated_hint(self):
        assert len(self._LONG_COMMAND) > 80
        _runlog, seen, _tool_uses = self._record(self._LONG_COMMAND)
        assert seen == [("Bash", self._LONG_COMMAND)]

    def test_runlog_and_tool_use_keep_the_tail(self):
        """#1998: 上限を超えたら先頭ではなく末尾を残す（切り詰め方は両 backend で共有）。"""
        runlog, _seen, tool_uses = self._record(self._LONG_COMMAND)
        expected = recorded_hint(self._LONG_COMMAND)
        assert len(expected) == 80
        tool_use_event = next(e for e in runlog.events if e["name"] == "tool_use")
        assert tool_use_event["input_hint"] == expected
        assert tool_uses[0].input_hint == expected


class TestSkillUnresolvedDetection:
    """#1568: 判定は claude backend と共有し、Codex 側にも配線する。

    ⚠️ 実機未検証。Codex には ``Skill`` に相当する ThreadItem 種別が無く（``_record_item``
    が写像するのは command / file_change のみ）、Codex ランタイムが ``Unknown skill:`` と
    いう文言を出すのかは確認できていない。ここで固定しているのは「共有判定が Codex の
    観測点からも呼ばれている」ことまでである。
    """

    def _record(self, output: str, skill_names=("meeting-minutes",)) -> _FakeRunLog:
        backend = CodexBackend(spec=_spec(skill_names=skill_names), ctx=_StubContext())
        runlog = _FakeRunLog()
        backend._record_item(
            _CommandItemStub("run-a-skill", aggregated_output=output),
            runlog=runlog,
            stage="listen",
            tool_uses=[],
            tool_results=[],
        )
        return runlog

    def _skill_events(self, runlog: _FakeRunLog) -> list[dict]:
        return [e for e in runlog.events if e["name"] == "skill_unresolved"]

    def test_emits_the_shared_event(self):
        runlog = self._record("Unknown skill: meeting-minutes")
        events = self._skill_events(runlog)
        assert len(events) == 1
        assert events[0]["level"] == "error"
        assert events[0]["skill"] == "meeting-minutes"
        assert events[0]["core"] is True
        assert runlog.skill_unresolved == [
            {"reason": "skill_unresolved", "skill": "meeting-minutes", "stage": "listen"}
        ]

    def test_hand_placed_skill_is_not_core(self):
        runlog = self._record("Unknown skill: my-own-skill")
        assert self._skill_events(runlog)[0]["core"] is False

    def test_signature_quoted_inside_captured_output_is_ignored(self):
        """``doggies doctor shepherd --backend codex`` は events.jsonl を読ませる ＝
        この文字列を Bash 出力として運ぶ。先頭一致 gate がそれを弾く。"""
        runlog = self._record('{"event": "tool_result", "content_preview": "Unknown skill: meeting-minutes"}')
        assert self._skill_events(runlog) == []
        assert runlog.skill_unresolved == []

    def test_ordinary_output_is_silent(self):
        runlog = self._record("total 24\ndrwxr-xr-x  5 tester staff")
        assert self._skill_events(runlog) == []


class TestToolScopeEvent:
    """``__aenter__`` が ``tool_scope`` を出す（#1661）。

    claude backend は #1484 以来これを出しており（``confined`` は #1494 で追加）、codex だけが
    無言だった。結果 **codex で回した run は「confined だったか」を RunLog から判別できず**、
    監査のたびに call graph から再導出する必要があった。
    """

    def _record(self, monkeypatch, *, spec=None, ctx=None) -> dict:
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = CodexBackend(spec=spec or _spec(name="husky-chat"), ctx=ctx or _StubContext())
        backend._record_tool_scope()
        assert len(fake.events) == 1
        return fake.events[0]

    def test_records_stage_and_policy(self, monkeypatch):
        ev = self._record(monkeypatch)
        assert ev["name"] == "tool_scope"
        assert (ev["dog"], ev["stage"]) == ("husky", "chat")
        assert ev["policy_scope"] == "NoBashPolicy"
        assert ev["permission_mode"] == "default"

    def test_tools_is_null_because_codex_has_no_tool_ceiling(self, monkeypatch):
        """codex には per-thread の tool allow-list が無い。宣言値を入れると嘘の記録になる。

        「無い（``[]``）」ではなく「取れない（``None``）」で残すのが本 Issue の判断
        （#1661 の「埋めないのではなく明示的に null / 空を入れる」）。``_StubContext`` は
        ``Read`` を宣言しているので、宣言値の転記なら ``["Read"]`` が出るはず — 出ないことを見る。
        """
        ev = self._record(monkeypatch)
        assert ev["tools"] is None

    @pytest.mark.parametrize(("env_value", "expected"), [("1", True), (None, False)])
    def test_records_whether_the_turn_is_confined(self, monkeypatch, env_value, expected):
        """AC-7: confined / 非 confined で値が変わること。"""
        from doggies.services.confinement import IN_CONTAINER_ENV

        if env_value is None:
            monkeypatch.delenv(IN_CONTAINER_ENV, raising=False)
        else:
            monkeypatch.setenv(IN_CONTAINER_ENV, env_value)

        assert self._record(monkeypatch)["confined"] is expected

    def test_no_runlog_is_not_an_error(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        CodexBackend(spec=_spec(), ctx=_StubContext())._record_tool_scope()

    def test_payload_shape_matches_claude(self, monkeypatch):
        """AC-6: 2 つの backend が**同じキー集合**で出すこと。

        片方だけにキーが増えると、RunLog の消費側（監査 jq / 将来の集計）が backend ごとの
        分岐を抱える。#1490 で skill 境界を揃えたのと同じ理由でここも対称に保つ。
        """
        import doggies.services.runlog as runlog_mod
        from doggies.services.llm.backend.claude import ClaudeBackend

        spec, ctx = _spec(name="husky-chat"), _StubContext()

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        CodexBackend(spec=spec, ctx=ctx)._record_tool_scope()
        codex_ev = fake.events[0]

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        claude = ClaudeBackend(spec=spec, ctx=ctx)
        claude._record_tool_scope(claude._build_options())
        claude_ev = fake.events[0]

        assert set(codex_ev) == set(claude_ev)
        # 同じ spec/ctx なら backend 非依存な項目は同値になる（``tools`` だけが意図的に非対称）。
        for key in ("name", "dog", "stage", "permission_mode", "policy_scope", "confined"):
            assert codex_ev[key] == claude_ev[key], key


# ---------------------------------------------------------------------------
# turn 中の失敗の分類（#1746 AC-2 / #1700）
# ---------------------------------------------------------------------------


class _FakeThread:
    """turn の結果を集める途中で必ず ``error`` を投げる ``AsyncThread`` の代役。"""

    def __init__(self, error: Exception) -> None:
        self._error = error

    async def turn(self, _prompt, **_kwargs):
        return _DoneTurn(error=self._error)


class TestTurnErrorClassification:
    """性質の違う失敗を「SDK の例外」に丸めない（doctor が対処を指せるようにする）。"""

    _VERSION_400 = (
        '{"type":"error","status":400,"error":{"type":"invalid_request_error","message":'
        "\"The 'gpt-5.6-sol' model requires a newer version of Codex. "
        'Please upgrade to the latest app or CLI and try again."}}'
    )

    def _augment(self, error: Exception, monkeypatch, *, model: str | None = None):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = CodexBackend(spec=_spec(name="shepherd-in-meeting"), ctx=_StubContext())
        return backend._augment_turn_error(error, model=model), fake

    def test_version_mismatch_is_not_a_transport_error(self, monkeypatch):
        """#1746 AC-2: 同梱 codex-cli のバージョン不足を transport エラーへ丸めない。

        丸めると (a) 再試行して同じ 400 を買い直す (b) doctor が「codex 再ログイン / VPN 確認」
        へ誤誘導する、の 2 つが起きる。永久に直らない失敗なので retry 対象から外す。
        """
        translated, runlog = self._augment(RuntimeError(self._VERSION_400), monkeypatch, model="gpt-5.6-sol")

        assert not isinstance(translated, TurnTransportError)
        assert "openai-codex" in str(translated)  # 対処（SDK bump）が読み手に届く
        assert "gpt-5.6-sol" in str(translated)
        # RunLog だけで真因を追える（#1746 AC-2 の「RunLog イベント」側）。
        assert runlog.events[0]["name"] == "codex_cli_version_unsupported"
        assert runlog.events[0]["model"] == "gpt-5.6-sol"
        assert runlog.events[0]["level"] == "error"

    @pytest.mark.parametrize(
        "message",
        [
            "stream disconnected before completion: error sending request for url (https://chatgpt.com/...)",
            "error sending request for url (https://chatgpt.com/backend-api/codex/responses)",
        ],
    )
    def test_transport_disconnect_is_marked_retryable(self, message, monkeypatch):
        translated, runlog = self._augment(RuntimeError(message), monkeypatch)

        assert isinstance(translated, TurnTransportError)
        assert "shepherd/in-meeting" in str(translated)  # どの stage が切れたか
        assert runlog.events == []  # retry の記録は呼び出し側（adapter）の責務

    def test_auth_failure_is_not_retryable_transport(self, monkeypatch):
        from doggies.services.llm.backend import TurnAuthenticationRequired

        translated, _runlog = self._augment(RuntimeError("Not logged in · Please run /login"), monkeypatch)
        assert isinstance(translated, TurnAuthenticationRequired)
        assert translated.reason == "auth_required"
        assert not isinstance(translated, TurnTransportError)

    def test_unknown_failure_is_passed_through_untouched(self, monkeypatch):
        """知らない失敗を勝手に分類しない（誤った retry も誤った診断も生まない）。"""
        original = ValueError("something else entirely")
        translated, _runlog = self._augment(original, monkeypatch)

        assert translated is original

    @pytest.mark.asyncio
    async def test_turn_raises_the_translated_error(self, monkeypatch):
        """翻訳が ``turn()`` の実経路で効く（分類ヘルパーが呼ばれずに素通りしない）。"""
        import doggies.services.runlog as runlog_mod

        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        backend = CodexBackend(spec=_spec(), ctx=_StubContext())
        backend._thread = _FakeThread(RuntimeError("stream disconnected before completion"))

        with pytest.raises(TurnTransportError):
            await backend.turn("hello")

    @pytest.mark.asyncio
    async def test_unknown_sdk_failure_is_classified_with_origin(self, monkeypatch):
        import doggies.services.runlog as runlog_mod
        from doggies.services.llm.backend import BackendFailure

        runlog = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)
        backend = CodexBackend(spec=_spec(), ctx=_StubContext())
        backend._thread = _FakeThread(RuntimeError("unexpected SDK fault"))

        with pytest.raises(BackendFailure) as excinfo:
            await backend.turn("hello")
        assert excinfo.value.reason == "provider_error"
        assert excinfo.value.phase == "turn"
        assert isinstance(excinfo.value.__cause__, RuntimeError)
        assert {
            key: value for key, value in runlog.events[-1].items() if key in {"name", "reason", "phase", "error_type"}
        } == {
            "name": "backend_failure",
            "reason": "provider_error",
            "phase": "turn",
            "error_type": "RuntimeError",
        }


class TestRecordsFullInputAndAssistantText:
    """#2479 AC-8: Codex の item も入力の全文・画像を見たこと・LLM 自身の文を残す。

    item は SDK の本物のモデルで組む（``kind`` が pydantic のモデルで、そのままでは JSON に
    できないこと自体を確かめたいので、代役では足りない）。
    """

    @staticmethod
    def _items():
        from openai_codex.generated.v2_all import (
            AgentMessageThreadItem,
            CommandExecutionThreadItem,
            FileChangeThreadItem,
            ImageViewThreadItem,
            ReasoningThreadItem,
        )

        command = "cd 3_Work/deck && python build_deck.py --render slides/ && " + "x" * 200
        return command, [
            AgentMessageThreadItem.model_validate(
                {"id": "m1", "type": "agentMessage", "text": "タイトルがはみ出している。", "phase": "commentary"}
            ),
            FileChangeThreadItem.model_validate(
                {
                    "id": "f1",
                    "type": "fileChange",
                    "status": "completed",
                    "changes": [
                        {"path": "deck/build_deck.py", "kind": {"type": "update"}, "diff": "-size=40\n+size=28\n"},
                        {"path": "deck/notes.md", "kind": {"type": "add"}, "diff": "+memo\n"},
                    ],
                }
            ),
            CommandExecutionThreadItem.model_validate(
                {
                    "id": "c1",
                    "type": "commandExecution",
                    "command": command,
                    "commandActions": [],
                    "cwd": "/tmp",
                    "status": "completed",
                    "exitCode": 0,
                }
            ),
            ImageViewThreadItem.model_validate({"id": "i1", "type": "imageView", "path": "deck/slides/slide-1.png"}),
            ReasoningThreadItem.model_validate(
                {"id": "r1", "type": "reasoning", "summary": ["内部の思考"], "content": []}
            ),
            AgentMessageThreadItem.model_validate({"id": "m2", "type": "agentMessage", "text": "直しました。"}),
        ]

    def test_response_text_can_be_kept_out_of_the_log(self, tmp_path):
        """応答を残さない run では、この backend が書くどの欄にも応答の文が残らない（Issue #274）。"""
        from openai_codex.generated.v2_all import AgentMessageThreadItem, CommandExecutionThreadItem

        from doggies.services.llm.runlog_bridge import omit_response_text
        from doggies.services.runlog import RunLog

        secret = "対象は関東の店舗に絞る"
        runlog = RunLog(cwd=tmp_path, dog="doberman", run_kind="catchup")
        runlog.disk_event_filter = omit_response_text
        command = {"id": "c1", "type": "commandExecution", "command": secret, "aggregatedOutput": secret}
        items = [
            AgentMessageThreadItem.model_validate({"id": "m1", "type": "agentMessage", "text": secret}),
            CommandExecutionThreadItem.model_validate(
                command | {"commandActions": [], "cwd": "/tmp", "status": "completed", "exitCode": 0}
            ),
        ]
        backend = CodexBackend(spec=_spec(), ctx=_StubContext())
        for item in items:
            backend._record_item(item, runlog=runlog, stage="catchup", tool_uses=[], tool_results=[])

        recorded = runlog.events_path.read_text(encoding="utf-8")
        assert len(recorded.splitlines()) == 3
        assert secret not in recorded

    def test_items_are_recorded_with_full_input(self, tmp_path):
        import json

        from doggies.services.runlog import RunLog

        command, items = self._items()
        runlog = RunLog(cwd=tmp_path, dog="husky", run_kind="chat")
        backend = CodexBackend(spec=_spec(), ctx=_StubContext())
        for item in items:
            backend._record_item(item, runlog=runlog, stage="chat", tool_uses=[], tool_results=[])
        events = [json.loads(line) for line in runlog.events_path.read_text(encoding="utf-8").splitlines()]
        recorded = [(e["event"], e["payload"]) for e in events if e["event"] in ("assistant_text", "tool_use")]

        assert [name for name, _ in recorded] == [
            "assistant_text",
            "tool_use",
            "tool_use",
            "tool_use",
            "assistant_text",
        ]
        assert recorded[0][1] == {"text": "タイトルがはみ出している。", "phase": "commentary"}
        assert recorded[1][1]["tool"] == "Edit"
        assert recorded[1][1]["input"] == {
            "changes": [
                {
                    "path": "deck/build_deck.py",
                    "kind": {"type": "update", "move_path": None},
                    "diff": "-size=40\n+size=28\n",
                },
                {"path": "deck/notes.md", "kind": {"type": "add"}, "diff": "+memo\n"},
            ]
        }
        assert recorded[1][1]["input_hint"] == "deck/build_deck.py"
        assert recorded[2][1]["tool"] == "Bash"
        assert recorded[2][1]["input"] == {"command": command}
        assert recorded[3][1]["tool"] == "Read"
        assert recorded[3][1]["input"] == {"file_path": "deck/slides/slide-1.png"}
        assert recorded[4][1] == {"text": "直しました。"}  # phase は届いたときだけ
        assert "内部の思考" not in json.dumps(events, ensure_ascii=False)


@pytest.mark.parametrize(
    "status,exit_code,output,expected_error",
    [
        ("declined", None, None, True),
        ("failed", None, None, True),
        ("completed", 1, "failure detail", True),
        ("completed", 0, None, False),
    ],
)
def test_command_status_without_exit_code_is_not_success(tmp_path, status, exit_code, output, expected_error):
    import json
    from openai_codex.generated.v2_all import CommandExecutionThreadItem
    from doggies.services.runlog import RunLog

    item = CommandExecutionThreadItem.model_validate(
        {
            "id": "reviewed-command",
            "type": "commandExecution",
            "command": "doggies tool memory",
            "commandActions": [],
            "cwd": str(tmp_path),
            "status": status,
            "exitCode": exit_code,
            "aggregatedOutput": output,
        }
    )
    results = []
    with RunLog(cwd=tmp_path, dog="husky", run_kind="test") as log:
        CodexBackend(spec=_spec(), ctx=_StubContext())._record_item(
            item,
            runlog=log,
            stage="chat",
            tool_uses=[],
            tool_results=results,
        )
    event = next(
        json.loads(line)
        for line in log.events_path.read_text().splitlines()
        if json.loads(line)["event"] == "tool_result"
    )
    assert event["payload"]["is_error"] == expected_error
    assert event["payload"]["status"] == status
    assert event["payload"]["exit_code"] == exit_code
    assert event["level"] == ("error" if expected_error else "info")
    assert results[0].is_error == expected_error
    assert results[0].content_preview != "None"
    if output:
        assert results[0].content_preview == output
    elif expected_error:
        assert status in results[0].content_preview


class TestContextUsageObservation:
    """#2667 AC-4: Codex でも turn 末の文脈量を ``context_usage`` として残す。"""

    class _FakeRunLog:
        def __init__(self) -> None:
            self.events: list[dict] = []

        def event_sync(self, name: str, **fields) -> None:
            self.events.append({"name": name, **fields})

    def _result(self, usage):
        from types import SimpleNamespace

        return SimpleNamespace(items=[], final_response="ok", usage=usage)

    def _build(self, monkeypatch, usage) -> list[dict]:
        import doggies.services.runlog as runlog_mod

        fake = self._FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        backend = CodexBackend(spec=_spec(), ctx=_StubContext())
        backend._build_turn_result(self._result(usage), False)
        return [e for e in fake.events if e["name"] == "context_usage"]

    def test_usage_with_context_window_is_recorded(self, monkeypatch):
        from types import SimpleNamespace

        usage = SimpleNamespace(
            last=SimpleNamespace(input_tokens=81831, cached_input_tokens=79744, output_tokens=341, total_tokens=82172),
            total=SimpleNamespace(input_tokens=500000, cached_input_tokens=0, output_tokens=50, total_tokens=500050),
            model_context_window=475000,
        )

        # cached は input の内数。Codex の last.total_tokens をそのまま文脈量にする
        assert self._build(monkeypatch, usage) == [
            {
                "name": "context_usage",
                "stage": "",
                "available": True,
                "total_tokens": 82172,
                "max_tokens": 475000,
                "percentage": 17.3,
                "auto_compact": "not_reported_by_provider",
            }
        ]

    @pytest.mark.parametrize("usage", [None, "no_window"])
    def test_missing_usage_or_window_is_named(self, monkeypatch, usage):
        from types import SimpleNamespace

        if usage == "no_window":
            usage = SimpleNamespace(last=SimpleNamespace(input_tokens=1), total=None, model_context_window=None)

        assert self._build(monkeypatch, usage) == [
            {"name": "context_usage", "stage": "", "level": "warning", "available": False, "cause": "usage_missing"}
        ]


@pytest.mark.parametrize("usage", ["reported", None])
@pytest.mark.parametrize("duration_ms", [4321, None])
def test_turn_metrics_omit_values_codex_does_not_report(usage, duration_ms):
    """#2710 AC-3: Codex が返さない費用・反復回数・API 時間は 0 と書かず、処理時間は SDK の値を使う。"""
    from types import SimpleNamespace

    from doggies.domain.common.telemetry import metrics_payload

    if usage == "reported":
        usage = SimpleNamespace(last=SimpleNamespace(input_tokens=10, cached_input_tokens=3, output_tokens=5))
    result = SimpleNamespace(items=[], final_response="ok", usage=usage, duration_ms=duration_ms)
    backend = CodexBackend(spec=_spec(), ctx=_StubContext())

    payload = metrics_payload(backend._build_turn_result(result, False).metrics)

    assert not {"cost_usd", "num_turns", "duration_api_ms"} & payload.keys()
    assert payload.get("duration_ms") == duration_ms
    assert payload["input_tokens"] == (10 if usage else 0)


def _codex_error(message: str, info: object, *, will_retry: bool):
    from types import SimpleNamespace

    from openai_codex.generated.v2_all import ErrorNotification

    payload = ErrorNotification.model_validate(
        {
            "error": {"message": message, "codexErrorInfo": info},
            "threadId": "root",
            "turnId": "turn-1",
            "willRetry": will_retry,
        }
    )
    return SimpleNamespace(method="error", payload=payload)


async def _collect_with(monkeypatch, notifications: list, status: str):
    from types import SimpleNamespace

    from openai_codex.generated.v2_all import TurnStatus

    import doggies.services.runlog as runlog_mod

    log = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: log)
    completed = SimpleNamespace(
        method="turn/completed",
        payload=SimpleNamespace(
            thread_id="root",
            turn=SimpleNamespace(
                id="turn-1",
                status=TurnStatus(status),
                error=SimpleNamespace(message="stream disconnected before completion", codex_error_info=None)
                if status == "failed"
                else None,
                started_at=None,
                completed_at=None,
                duration_ms=1,
            ),
        ),
    )

    class Handle:
        id = "turn-1"
        thread_id = "root"

        async def stream(self):
            for notification in [*notifications, completed]:
                yield notification

    backend = CodexBackend(spec=_spec(), ctx=_StubContext())
    backend._thread = SimpleNamespace(id="root")
    try:
        return await backend._collect_turn_stream(Handle()), log
    except Exception as exc:  # noqa: BLE001 - the failure path is part of what the caller asserts
        return exc, log


@pytest.mark.asyncio
async def test_will_retry_error_becomes_the_common_retry_event_and_the_turn_continues(monkeypatch):
    """[LOGIC] AC-10: ``willRetry: true`` は ``turn_retrying`` になり、ターンは完了まで続く。文は残さない。"""
    result, log = await _collect_with(
        monkeypatch,
        [
            _codex_error(
                "Reconnecting... 2/5 (stream disconnected before completion: secret detail)",
                {"responseStreamDisconnected": {"httpStatusCode": 502}},
                will_retry=True,
            ),
            _codex_error("Reconnecting... waiting for network", "serverOverloaded", will_retry=True),
        ],
        "completed",
    )

    assert not isinstance(result, Exception)
    retries = [row for row in log.events if row["name"] == "turn_retrying"]
    assert retries == [
        {
            "name": "turn_retrying",
            "stage": "",
            "level": "warning",
            "cause": "connection",
            "provider_cause": "responseStreamDisconnected",
            "attempt": 2,
            "max_attempts": 5,
            "http_status": 502,
        },
        {
            "name": "turn_retrying",
            "stage": "",
            "level": "warning",
            "cause": "server_error",
            "provider_cause": "serverOverloaded",
        },
    ]
    assert "secret detail" not in str(log.events)


@pytest.mark.asyncio
async def test_final_error_without_retry_keeps_the_failure_path(monkeypatch):
    """[LOGIC] AC-10: ``willRetry: false`` は再試行として扱わず、従来どおり ``turn/completed`` の失敗になる。"""
    from doggies.services.llm.backend import BackendFailure

    result, log = await _collect_with(
        monkeypatch,
        [_codex_error("stream disconnected before completion", "other", will_retry=False)],
        "failed",
    )

    assert isinstance(result, BackendFailure)
    assert not [row for row in log.events if row["name"] == "turn_retrying"]


def test_maintenance_tool_observation_omits_project_rules():
    class McpToolCall:
        tool = "maintenance"
        server = "doberman_context"
        arguments = {"criteria": "private-rule"}
        result = "private-rule"
        status = "completed"

    runlog = _FakeRunLog()
    CodexBackend(spec=_spec(), ctx=_StubContext())._record_item(
        McpToolCall(),
        runlog=runlog,
        stage="reframe",
        tool_uses=[],
        tool_results=[],
    )
    assert [event["name"] for event in runlog.events] == ["tool_use", "tool_result"]
    assert "private-rule" not in repr(runlog.events)


def test_external_tool_callback_receives_only_successful_structured_results(tmp_path):
    from types import SimpleNamespace

    from doggies.services.llm.ports import ExternalTool

    completed = []

    class Context(_StubContext):
        def external_tool(self):
            return ExternalTool(
                name="declared_server",
                command="unused",
                args=(),
                cwd=str(tmp_path),
                enabled_tools=("read_document",),
                on_success=lambda name, result: completed.append((name, result)),
            )

    backend = CodexBackend(spec=_spec(), ctx=Context())

    class McpToolCall:
        id = "tool-1"
        tool = "read_document"
        server = "declared_server"
        status = "completed"
        result = SimpleNamespace(structured_content={"id": "document", "body": "text"}, is_error=False)

    def record(item, phase="both"):
        backend._record_item(item, runlog=None, stage="read", tool_uses=[], tool_results=[], phase=phase)

    item = McpToolCall()
    record(item, phase="started")
    record(item, phase="completed")
    item.status = "failed"
    record(item)
    item.status = "completed"
    item.result = SimpleNamespace(structured_content={"id": "rejected"}, is_error=True)
    record(item)
    item.result = McpToolCall.result
    item.server = "other_server"
    record(item)

    assert completed == [("read_document", {"id": "document", "body": "text"})]


def _compaction(method: str, at_ms: int | None = None):
    """``item/started`` / ``item/completed`` の contextCompaction 通知（#168）。"""
    from types import SimpleNamespace

    from openai_codex.generated.v2_all import ContextCompactionThreadItem

    item = ContextCompactionThreadItem(id="compact-1", type="contextCompaction")
    stamp = {} if at_ms is None else {"started_at_ms" if method == "item/started" else "completed_at_ms": at_ms}
    return SimpleNamespace(
        method=method, payload=SimpleNamespace(thread_id="root", turn_id="turn-1", item=item, **stamp)
    )


def _token_usage(total: int):
    from types import SimpleNamespace

    usage = SimpleNamespace(last=SimpleNamespace(total_tokens=total), model_context_window=475000)
    return SimpleNamespace(
        method="thread/tokenUsage/updated",
        payload=SimpleNamespace(thread_id="root", turn_id="turn-1", token_usage=usage),
    )


def _compacted(log) -> list[dict]:
    return [row for row in log.events if row["name"] == "context_compacted"]


@pytest.mark.asyncio
async def test_codex_compaction_is_recorded_once_with_tokens_before_and_after(monkeypatch):
    """[LOGIC] #168 AC-1/AC-2/AC-5: 圧縮 1 回で ``context_compacted`` が 1 行。数値と trigger と名前だけ。"""
    result, log = await _collect_with(
        monkeypatch,
        [
            _token_usage(355000),
            _compaction("item/started", 1_000),
            _token_usage(36500),
            _compaction("item/completed", 119_000),
        ],
        "completed",
    )

    assert not isinstance(result, Exception)
    assert _compacted(log) == [
        {
            "name": "context_compacted",
            "stage": "",
            "trigger": "auto",
            "pre_tokens": 355000,
            "post_tokens": 36500,
            "duration_ms": 118_000,
            "dropped_fields": [],
            "missing_fields": [],
        }
    ]


@pytest.mark.asyncio
async def test_codex_compaction_without_both_timestamps_omits_duration(monkeypatch):
    """[LOGIC] #168 AC-2: 開始・完了の時刻の片方が無ければ ``duration_ms`` を書かない。"""
    _, log = await _collect_with(
        monkeypatch,
        [_token_usage(355000), _compaction("item/started", 1_000), _token_usage(36500), _compaction("item/completed")],
        "completed",
    )

    [row] = _compacted(log)
    assert "duration_ms" not in row
    assert row["missing_fields"] == ["duration_ms"]


@pytest.mark.asyncio
async def test_codex_compaction_waits_for_the_first_usage_after_completion(monkeypatch):
    """[LOGIC] #168 AC-3: 完了の後に届いた最初の文脈量を圧縮後の値にし、1 行だけ残す。"""
    _, log = await _collect_with(
        monkeypatch,
        [
            _token_usage(355000),
            _compaction("item/started"),
            _compaction("item/completed"),
            _token_usage(36500),
            _token_usage(40000),
        ],
        "completed",
    )

    [row] = _compacted(log)
    assert (row["pre_tokens"], row["post_tokens"]) == (355000, 36500)


@pytest.mark.asyncio
async def test_codex_compaction_without_usage_afterwards_names_the_missing_post_tokens(monkeypatch):
    """[LOGIC] #168 AC-3: 圧縮後の文脈量がターン末まで来なければ、省いたことを名前で残す。"""
    _, log = await _collect_with(
        monkeypatch,
        [_token_usage(355000), _compaction("item/started"), _compaction("item/completed")],
        "completed",
    )

    [row] = _compacted(log)
    assert "post_tokens" not in row
    assert row["pre_tokens"] == 355000
    assert row["missing_fields"] == ["duration_ms", "post_tokens"]


@pytest.mark.asyncio
async def test_codex_turn_without_compaction_records_no_compaction(monkeypatch):
    """[LOGIC] #168 AC-4: 圧縮を含まないターンでは ``context_compacted`` を出さない。"""
    _, log = await _collect_with(monkeypatch, [_token_usage(1000), _token_usage(2000)], "completed")

    assert _compacted(log) == []


@pytest.mark.asyncio
async def test_codex_compaction_without_start_omits_pre_tokens(monkeypatch):
    """[LOGIC] #168: 開始が届かない圧縮は、完了直前の値が圧縮後でありうるので圧縮前を省く。"""
    _, log = await _collect_with(
        monkeypatch,
        [_token_usage(355000), _token_usage(36500), _compaction("item/completed"), _token_usage(37000)],
        "completed",
    )

    [row] = _compacted(log)
    assert "pre_tokens" not in row
    assert row["post_tokens"] == 37000
    assert row["missing_fields"] == ["duration_ms", "pre_tokens"]


@pytest.mark.asyncio
async def test_codex_compaction_completion_repeated_for_one_id_is_recorded_once(monkeypatch):
    """[LOGIC] #168: 同じ id の完了が重ねて届いても 1 行だけ残す。"""
    _, log = await _collect_with(
        monkeypatch,
        [
            _token_usage(355000),
            _compaction("item/started"),
            _token_usage(36500),
            _compaction("item/completed"),
            _compaction("item/completed"),
        ],
        "completed",
    )

    assert len(_compacted(log)) == 1


@pytest.mark.asyncio
async def test_codex_compaction_is_kept_when_the_turn_fails(monkeypatch):
    """[LOGIC] #168: ターンが失敗しても、完了を受けた圧縮は圧縮後の値を省いて残す。"""
    from doggies.services.llm.backend import BackendFailure

    result, log = await _collect_with(
        monkeypatch,
        [_token_usage(355000), _compaction("item/started"), _compaction("item/completed")],
        "failed",
    )

    assert isinstance(result, BackendFailure)
    [row] = _compacted(log)
    assert row["pre_tokens"] == 355000
    assert row["missing_fields"] == ["duration_ms", "post_tokens"]


@pytest.mark.asyncio
async def test_codex_compaction_is_kept_when_the_stream_is_interrupted(monkeypatch):
    """[LOGIC] #168: 通知の途中で中断されても、完了を受けた圧縮は 1 行残す。"""
    from types import SimpleNamespace

    import doggies.services.runlog as runlog_mod

    log = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: log)

    class Handle:
        id = "turn-1"
        thread_id = "root"

        async def stream(self):
            for notification in [_token_usage(355000), _compaction("item/started"), _compaction("item/completed")]:
                yield notification
            raise asyncio.CancelledError

    backend = CodexBackend(spec=_spec(), ctx=_StubContext())
    backend._thread = SimpleNamespace(id="root")
    with pytest.raises(asyncio.CancelledError):
        await backend._collect_turn_stream(Handle())

    [row] = _compacted(log)
    assert row["pre_tokens"] == 355000
    assert row["missing_fields"] == ["duration_ms", "post_tokens"]
