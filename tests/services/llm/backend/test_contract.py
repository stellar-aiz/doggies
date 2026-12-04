"""``StageBackend`` の約束を Claude と Codex の両接続部に同じ試験で課す（#2727）。

規則の正本は ``doggies.domain.common.ports.StageBackend`` の docstring。各接続部は SDK だけを fake に
差し替え、``__aenter__`` から ``turn()`` / ``interrupt()`` まで本物の経路を通す。片方が規則を破れば
その provider の試験が落ちる。provider 固有の細部（見張り役の下の子 agent の停止など）は各接続部の試験が持つ。
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, AsyncIterator, cast

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolResultBlock, ToolUseBlock, UserMessage

import doggies.services.llm.backend.claude as claude_module
import doggies.services.runlog as runlog_mod
from doggies.domain.common.permissions import NoBashPolicy
from doggies.domain.common.ports import (
    EVENT_PROMPT_SENT,
    EVENT_RESUME_STATE_MISSING,
    EVENT_SESSION_ID,
    EVENT_SKILL_INVOKED,
    EVENT_TURN_INTERRUPTED,
    ImageStageBackend,
    StageBackend,
    TurnImage,
)
from doggies.services.llm.backend import ResumeStateMissing
from doggies.services.llm.backend.claude import ClaudeBackend
from doggies.services.llm.backend.codex import CodexBackend
from doggies.services.llm.manifest import load_stage_manifest
from doggies.services.llm.ports import StageModelConfig, StageSpec
from tests.services.llm.backend.claude_events import (
    _INIT,
    _interrupted_result,
    _partial,
    _result,
    _text_done,
    _text_stream,
)

_PARTIAL = "途中まで"
_ANSWER = "答え"


class _Provider:
    """SDK の代役。``hold`` の間は答えを返さず、``interrupt`` が届いたターンは「止めた」で終わる。"""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.hold = False
        self.on_query: Any = None  # 依頼を渡している最中に呼ぶ（渡す前の停止の窓を作る）
        self.resume_missing = False
        self.streaming = False
        self.prompt_uuid = ""
        self.prompts: list[Any] = []  # provider に渡った依頼（規則 8 の文字列、規則 11 の画像つきの list）
        self.messages: list[dict] = []  # Claude の CLI に渡った user message の全体（規則 11 の検査用）
        self.child_env: dict[str, str] | None = None  # 子プロセスが受け取る env（規則 9 の検査用）
        self._interrupted = False
        self._released = asyncio.Event()

    async def query(self) -> None:
        if self.on_query is not None:
            await self.on_query()
        self.calls.append("query")
        self._interrupted = False
        self._released.clear()

    def interrupt(self) -> None:
        self.calls.append("interrupt")
        self._interrupted = True
        self._released.set()

    async def finish(self) -> bool:
        """答え終わるまで待ち、止められたかを返す。"""
        if self.hold and not self._interrupted:
            await self._released.wait()
        return self._interrupted

    def calls_since_last_query(self) -> list[str]:
        last = len(self.calls) - 1 - self.calls[::-1].index("query")
        return self.calls[last + 1 :]


def _claude_sdk(provider: _Provider) -> type:  # noqa: C901 - fake covers regular and streamed turns
    class Client:
        def __init__(self, options, transport=None) -> None:
            del transport
            provider.child_env = dict(options.env)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc) -> None:
            return None

        async def query(self, _message: AsyncIterator[dict[str, Any]]) -> None:
            async for message in _message:
                provider.prompt_uuid = message["uuid"]
                provider.messages.append(message)
                provider.prompts.append(message["message"]["content"])
            await provider.query()

        async def interrupt(self) -> None:
            provider.interrupt()

        async def receive_response(self):
            yield _INIT
            if provider.resume_missing:
                yield ResultMessage(
                    subtype="error_during_execution",
                    duration_ms=1,
                    duration_api_ms=1,
                    is_error=True,
                    num_turns=0,
                    session_id="s-resume",
                    result="No conversation found with session ID: gone",
                )
                return
            if provider.streaming:
                yield UserMessage(content="依頼", uuid=provider.prompt_uuid)
                yield AssistantMessage(
                    content=[ToolUseBlock(id="tool-1", name="Read", input={"file_path": "note.txt"})],
                    model="m",
                    message_id="tool-message",
                )
                yield UserMessage(content=[ToolResultBlock(tool_use_id="tool-1", content="note")])
                for message in _text_stream(_ANSWER[:1]):
                    yield message
                if await provider.finish():
                    yield _interrupted_result()
                    return
                yield _partial("content_block_delta", index=0, delta={"type": "text_delta", "text": _ANSWER[1:]})
                yield _text_done(_ANSWER)
                yield _result(num_turns=1, result=_ANSWER, cost=0.0)
                return
            yield AssistantMessage(content=[TextBlock(text=_PARTIAL)], model="m")
            if await provider.finish():
                yield _interrupted_result()
            else:
                yield _result(num_turns=1, result=_ANSWER, cost=0.0)

    return Client


def _codex_sdk(provider: _Provider) -> type:  # noqa: C901 - fake covers regular and streamed turns
    from openai_codex.generated.v2_all import ThreadItem, TurnStatus

    class Handle:
        id = "turn-1"
        thread_id = "thread-1"

        async def interrupt(self) -> None:
            provider.interrupt()

        async def run(self):
            stopped = await provider.finish()
            items = [ThreadItem.model_validate({"type": "agentMessage", "id": "m1", "text": _PARTIAL})]
            if not stopped:
                items.append(ThreadItem.model_validate({"type": "agentMessage", "id": "m2", "text": _ANSWER}))
            return SimpleNamespace(
                items=items,
                usage=None,
                final_response=None if stopped else _ANSWER,
                status=TurnStatus.interrupted if stopped else TurnStatus.completed,
            )

        async def stream(self):
            if provider.streaming:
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
                yield SimpleNamespace(
                    method="item/started",
                    payload=SimpleNamespace(
                        thread_id=self.thread_id,
                        turn_id=self.id,
                        item=tool,
                    ),
                )
                yield SimpleNamespace(
                    method="item/completed",
                    payload=SimpleNamespace(
                        thread_id=self.thread_id,
                        turn_id=self.id,
                        item=tool,
                    ),
                )
                yield SimpleNamespace(
                    method="item/agentMessage/delta",
                    payload=SimpleNamespace(thread_id=self.thread_id, turn_id=self.id, item_id="m2", delta=_ANSWER[:1]),
                )
                stopped = await provider.finish()
                if stopped:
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
                    return
                yield SimpleNamespace(
                    method="item/agentMessage/delta",
                    payload=SimpleNamespace(thread_id=self.thread_id, turn_id=self.id, item_id="m2", delta=_ANSWER[1:]),
                )
                item = ThreadItem.model_validate({"type": "agentMessage", "id": "m2", "text": _ANSWER})
                yield SimpleNamespace(
                    method="item/completed",
                    payload=SimpleNamespace(thread_id=self.thread_id, turn_id=self.id, item=item),
                )
                yield SimpleNamespace(
                    method="turn/completed",
                    payload=SimpleNamespace(
                        thread_id=self.thread_id,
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
                return
            result = await self.run()
            for item in result.items:
                yield SimpleNamespace(
                    method="item/completed",
                    payload=SimpleNamespace(thread_id=self.thread_id, turn_id=self.id, item=item),
                )
            yield SimpleNamespace(
                method="turn/completed",
                payload=SimpleNamespace(
                    thread_id=self.thread_id,
                    turn=SimpleNamespace(
                        id=self.id,
                        status=result.status,
                        error=None,
                        started_at=None,
                        completed_at=None,
                        duration_ms=None,
                    ),
                ),
            )

    class Thread:
        id = "thread-1"

        async def turn(self, prompt, **_kwargs):
            provider.prompts.append(prompt)
            await provider.query()
            return Handle()

    class Codex:
        def __init__(self, config=None) -> None:
            # SDK は os.environ に config.env を重ねて app-server を起動する（openai_codex.client.CodexClient.start）
            provider.child_env = {**os.environ, **((config.env if config is not None else None) or {})}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def thread_start(self, **_kwargs):
            return Thread()

        async def thread_resume(self, thread_id, **_kwargs):
            if provider.resume_missing:
                raise RuntimeError(f"JSON-RPC error -32600: no rollout found for thread id {thread_id}")
            return Thread()

    return Codex


class _Context:
    """Only the stage inputs used by these shared contract cases."""

    def __init__(self, *, model: str, resume: str | None = None, env: dict[str, str] | None = None) -> None:
        self._model = model
        self._resume = resume
        self._env = env or {}

    def cwd(self) -> str:
        return "/tmp"

    def model_hint(self) -> str:
        return self._model

    def effort_hint(self) -> None:
        return None

    def system_prompt(self) -> str:
        return "You are a test agent."

    def allowed_tools(self) -> tuple[str, ...]:
        return ("Read",)

    def permission_policy(self) -> NoBashPolicy:
        return NoBashPolicy()

    def extra_args(self) -> dict[str, str | None]:
        return {"resume": self._resume} if self._resume else {}

    def output_schema(self) -> None:
        return None

    def env(self) -> dict[str, str]:
        return dict(self._env)


def _spec(name: str) -> StageSpec:
    return StageSpec(
        name="test.stage",
        models=StageModelConfig(claude="opus", codex="gpt-5.4-mini" if name == "codex" else None),
        allowed_tools=("Read",),
        permission_policy=NoBashPolicy(),
        agent_id="agent-x" if name == "claude" else "test-agent",
    )


async def _open(
    name: str,
    provider: _Provider,
    monkeypatch,
    *,
    resume: str | None = None,
    entry_skill: str | None = None,
    env: dict[str, str] | None = None,
) -> StageBackend:
    if name == "claude":
        monkeypatch.setattr(claude_module, "ClaudeSDKClient", _claude_sdk(provider))
        ctx = _Context(model="opus", resume=resume, env=env)
        backend: StageBackend = ClaudeBackend(
            spec=replace(_spec(name), requires_response_stream=provider.streaming, entry_skill=entry_skill),
            ctx=ctx,
        )
    else:
        monkeypatch.setattr("openai_codex.AsyncCodex", _codex_sdk(provider))
        ctx = _Context(model="gpt-5.4-mini", resume=resume, env=env)
        backend = CodexBackend(
            spec=replace(_spec(name), requires_response_stream=provider.streaming, entry_skill=entry_skill),
            ctx=ctx,
        )
    return await backend.__aenter__()


#: 規則 8 の記法。provider ごとに違うのはこの 1 文字だけ
_ENTRY_NOTATION = {"claude": "/meeting-minutes", "codex": "$meeting-minutes"}


class _RunLog:
    """合図が出るたびに ``changed`` を立てる（試験が合図を待てるように）。"""

    def __init__(self, *, stderr_path=None) -> None:
        self.events: list[dict] = []
        self.claude_stderr_path = stderr_path
        self.ensure_dir_called = False
        self.skill_unresolved: list[dict] = []
        self.summary: dict[str, int | float] = {}
        self.changed = asyncio.Event()

    def event_sync(self, name: str, **fields) -> None:
        self.events.append({"name": name, **fields})
        self.changed.set()

    def mark_failed(self, reason: str, **fields) -> None:
        self.skill_unresolved.append({"reason": reason, **fields})

    def ensure_dir(self) -> None:
        self.ensure_dir_called = True

    def increment_summary(self, **increments: int | float) -> None:
        for key, value in increments.items():
            self.summary[key] = self.summary.get(key, 0) + value


@pytest.fixture
def runlog(monkeypatch, tmp_path):
    fake = _RunLog(stderr_path=tmp_path / "claude-stderr.log")
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
    return fake


def _named(runlog, name: str) -> list[dict]:
    return [e for e in runlog.events if e["name"] == name]


@pytest.mark.parametrize("name", ["claude", "codex"])
def test_husky_chat_limits_have_one_shape_and_explicit_enforcement(name, runlog):
    spec = load_stage_manifest("husky-chat")
    backend = (
        ClaudeBackend(spec=spec, ctx=_Context(model="opus"))
        if name == "claude"
        else CodexBackend(spec=spec, ctx=_Context(model="gpt-5.4-mini"))
    )
    if isinstance(backend, CodexBackend):
        # 実行時と同じく、見張り役が付いてから記録する（#3680）
        from doggies.services.llm.backend.codex import _CodexTreeSupervisor

        backend._execution_supervisor = _CodexTreeSupervisor(spec=spec, loop=asyncio.new_event_loop())
    backend._record_execution_limits()
    event = _named(runlog, "execution_limits")[0]
    assert event["max_turns"] == 200 and event["max_cost_usd"] == 20.0
    assert set(event["limits"]) == {
        "max_turns",
        "max_model_responses",
        "max_duration_seconds",
        "max_cost_usd",
        "subagents.max_depth",
        "subagents.max_concurrent",
        "subagents.max_total",
    }
    assert all(set(entry) == {"configured", "enforced_by", "reason"} for entry in event["limits"].values())
    if name == "claude":
        assert event["limits"]["max_cost_usd"]["reason"] == "client_estimate"
        assert event["limits"]["max_model_responses"]["enforced_by"] == "none"
        assert event["limits"]["subagents.max_concurrent"]["reason"] == "cli_delegated_enforcement_unmeasured"
    else:
        assert event["limits"]["max_cost_usd"]["enforced_by"] == "none"
        # #3680: 子の階層と合計数は、子の起動の通知を数えて doggies が止める
        for limit in ("subagents.max_depth", "subagents.max_total"):
            assert event["limits"][limit]["enforced_by"] == "doggies"
            assert event["limits"][limit]["reason"] == "subagent_spawn_notifications"


async def _seen(runlog, name: str) -> None:
    """合図が出るまで待つ。規則を破った接続部では待ち続けずに落とす。"""

    async def wait() -> None:
        while not _named(runlog, name):
            runlog.changed.clear()
            await runlog.changed.wait()

    try:
        await asyncio.wait_for(wait(), timeout=2)
    except TimeoutError:
        pytest.fail(f"{name} が出ない")


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["claude", "codex"])
class TestStageBackendContract:
    async def test_streamed_root_answer_uses_the_same_event_contract(self, name, runlog, monkeypatch):
        provider = _Provider()
        provider.streaming = True
        backend = await _open(name, provider, monkeypatch)
        callbacks = []
        backend.on_tool_use = lambda *_: callbacks.append("use")
        backend.on_tool_result = lambda *_: callbacks.append("result")
        result = await backend.turn("依頼")
        events = [row for row in runlog.events if row["name"].startswith("response_")]

        assert result.text == _ANSWER
        assert [row["name"] for row in events] == [
            "response_started",
            "response_text_delta",
            "response_text_delta",
            "response_text_done",
            "response_finished",
        ]
        assert events[-1]["outcome"] == "completed" and events[-1]["text"] == _ANSWER
        assert "".join(row["text"] for row in events if row["name"] == "response_text_delta") == _ANSWER
        activity = [row["name"] for row in runlog.events if row["name"] in {"tool_use", "tool_result"}]
        assert activity == ["tool_use", "tool_result"]
        assert callbacks == ["use", "result"]
        first_delta = next(i for i, row in enumerate(runlog.events) if row["name"] == "response_text_delta")
        assert all(i < first_delta for i, row in enumerate(runlog.events) if row["name"] in {"tool_use", "tool_result"})

    async def test_streamed_stop_keeps_partial_text(self, name, runlog, monkeypatch):
        provider = _Provider()
        provider.streaming = True
        provider.hold = True
        backend = await _open(name, provider, monkeypatch)
        task = asyncio.create_task(backend.turn("依頼"))
        await _seen(runlog, "response_text_delta")
        await backend.interrupt()
        result = await asyncio.wait_for(task, timeout=2)

        assert result.stopped and result.text == _ANSWER[:1]
        [finished] = _named(runlog, "response_finished")
        assert finished["outcome"] == "stopped" and finished["text"] == result.text

    async def test_stop_during_a_turn_returns_a_stopped_result(self, name, runlog, monkeypatch):
        """規則 1: 実行中の停止で止まり、``stopped=True`` と途中までの答えが返る。"""
        provider = _Provider()
        backend = await _open(name, provider, monkeypatch)
        provider.hold = True
        task = asyncio.create_task(backend.turn("依頼"))
        await _seen(runlog, EVENT_PROMPT_SENT)
        await backend.interrupt()
        result = await asyncio.wait_for(task, timeout=2)

        assert result.stopped is True and result.text == _PARTIAL
        assert provider.calls == ["query", "interrupt"]
        assert len(_named(runlog, EVENT_TURN_INTERRUPTED)) == 1

    async def test_stop_before_the_prompt_is_handed_over_stops_right_after(self, name, runlog, monkeypatch):
        """規則 1: 依頼を渡す前に来た停止は、渡した直後に止める。"""
        provider = _Provider()
        backend = await _open(name, provider, monkeypatch)
        provider.hold = True
        provider.on_query = backend.interrupt
        result = await asyncio.wait_for(backend.turn("依頼"), timeout=2)

        assert result.stopped is True
        assert provider.calls == ["query", "interrupt"]

    async def test_stop_outside_a_turn_does_not_stop_the_next_one(self, name, runlog, monkeypatch):
        """規則 1: ``turn()`` の外で来た停止は次のターンに持ち越さない。"""
        provider = _Provider()
        backend = await _open(name, provider, monkeypatch)
        first = await backend.turn("一つ目")
        await backend.interrupt()
        second = await backend.turn("二つ目")

        assert first.stopped is False and second.stopped is False
        assert second.text == _ANSWER
        assert provider.calls_since_last_query() == []

    async def test_turn_env_reaches_the_child_on_top_of_the_parent_env(self, name, runlog, monkeypatch):
        monkeypatch.setenv("DOGGIES_CONTRACT_PARENT", "parent")
        monkeypatch.setenv("DOGGIES_CONTRACT_OVERRIDE", "parent")
        provider = _Provider()
        env = {"DOGGIES_CONTRACT_TURN": "turn", "DOGGIES_CONTRACT_OVERRIDE": "turn"}
        backend = await _open(name, provider, monkeypatch, env=env)
        try:
            await backend.turn("依頼")
        finally:
            await backend.__aexit__(None, None, None)
        assert provider.child_env is not None
        assert provider.child_env["DOGGIES_CONTRACT_TURN"] == "turn"
        assert provider.child_env["DOGGIES_CONTRACT_OVERRIDE"] == "turn"
        assert provider.child_env["DOGGIES_CONTRACT_PARENT"] == "parent"

    async def test_entry_skill_is_named_once_at_the_head_of_the_first_prompt(self, name, runlog, monkeypatch):
        """規則 8: 新しい会話の最初の turn だけ先頭で名指しし、渡した直後に ``skill_invoked`` を残す。"""
        provider = _Provider()
        backend = await _open(name, provider, monkeypatch, entry_skill="meeting-minutes")
        await backend.turn("一つ目")
        await backend.turn("二つ目")

        notation = _ENTRY_NOTATION[name]
        assert provider.prompts == [f"{notation}\n\n一つ目", "二つ目"]
        [invoked] = _named(runlog, EVENT_SKILL_INVOKED)
        assert invoked["skill"] == "meeting-minutes" and invoked["notation"] == notation
        order = [row["name"] for row in runlog.events if row["name"] in {EVENT_PROMPT_SENT, EVENT_SKILL_INVOKED}]
        assert order == [EVENT_PROMPT_SENT, EVENT_SKILL_INVOKED, EVENT_PROMPT_SENT]

    async def test_entry_skill_is_not_named_when_resuming_a_conversation(self, name, runlog, monkeypatch):
        """規則 8: 再開した会話には足さない（本文は最初の会話で入っている）。"""
        provider = _Provider()
        backend = await _open(name, provider, monkeypatch, resume="s-1", entry_skill="meeting-minutes")
        await backend.turn("続き")

        assert provider.prompts == ["続き"]
        assert _named(runlog, EVENT_SKILL_INVOKED) == []

    async def test_without_entry_skill_the_prompt_is_handed_over_as_is(self, name, runlog, monkeypatch):
        """規則 8: 宣言の無い stage では依頼に触らず、合図も出ない。"""
        provider = _Provider()
        backend = await _open(name, provider, monkeypatch)
        await backend.turn("依頼")

        assert provider.prompts == ["依頼"]
        assert _named(runlog, EVENT_SKILL_INVOKED) == []

    async def test_completed_before_the_stop_is_a_normal_completion(self, name, runlog, monkeypatch):
        """規則 1: 止める前に答え終わっていれば普通の完了。"""
        provider = _Provider()
        backend = await _open(name, provider, monkeypatch)
        result = await backend.turn("依頼")

        assert result.stopped is False and result.text == _ANSWER

    async def test_prompt_sent_once_per_turn(self, name, runlog, monkeypatch):
        """規則 3: 依頼を渡した時点で ``prompt_sent`` を 1 ターンに 1 回出す。"""
        provider = _Provider()
        backend = await _open(name, provider, monkeypatch)
        provider.hold = True
        task = asyncio.create_task(backend.turn("一つ目"))
        await _seen(runlog, EVENT_PROMPT_SENT)
        assert not task.done()  # 答えより前に出ている
        await backend.interrupt()
        await asyncio.wait_for(task, timeout=2)
        provider.hold = False
        await backend.turn("二つ目")

        assert len(_named(runlog, EVENT_PROMPT_SENT)) == 2

    async def test_session_id_is_announced_before_the_result_and_matches_it(self, name, runlog, monkeypatch):
        """規則 2: 最初の結果より前に会話 ID を名乗り、名乗った ID は ``TurnResult.session_id`` と同じ。"""
        provider = _Provider()
        backend = await _open(name, provider, monkeypatch)
        provider.hold = True
        task = asyncio.create_task(backend.turn("依頼"))
        await _seen(runlog, EVENT_SESSION_ID)
        assert not task.done()
        provider.hold = False
        await backend.interrupt()
        result = await asyncio.wait_for(task, timeout=2)

        announced = {e["session_id"] for e in _named(runlog, EVENT_SESSION_ID)}
        assert announced == {result.session_id}

    async def test_missing_resume_state_is_classified(self, name, runlog, monkeypatch):
        """規則 4: 再開先の会話記録が無ければ、開く時点か最初のターンで ``ResumeStateMissing`` になる。"""
        provider = _Provider()
        provider.resume_missing = True
        with pytest.raises(ResumeStateMissing) as caught:
            backend = await _open(name, provider, monkeypatch, resume="gone")
            await backend.turn("依頼")

        assert "新しい会話を始めてください" in str(caught.value)
        [event] = _named(runlog, EVENT_RESUME_STATE_MISSING)
        assert event["backend"] == name and event["session_id"] == "gone"
        assert event["next_action"] == "new_conversation"


def _image_backend(backend: StageBackend) -> ImageStageBackend:
    """画像を渡せる backend として使う（両接続部が ``ImageStageBackend`` を満たすことは下の代入で pyright が見る）。"""
    assert getattr(backend, "accepts_images", False) is True
    return cast(ImageStageBackend, backend)


def _satisfies(claude: ClaudeBackend, codex: CodexBackend) -> tuple[ImageStageBackend, ImageStageBackend]:
    return claude, codex


_IMAGES = (TurnImage("image/jpeg", b"\xff\xd8jpeg-1"), TurnImage("image/png", b"\x89PNG-2"))


def _handed(prompt: Any) -> tuple[str, list[tuple[str, bytes]]]:
    """provider に渡った依頼を (文字, [(形, バイト列)]) に直す（Claude の block の list・Codex の入力の list）。"""
    text, images = "", []
    for item in prompt:
        if isinstance(item, dict) and item["type"] == "text":
            text = item["text"]
        elif isinstance(item, dict):
            source = item["source"]
            assert source["type"] == "base64"
            images.append((source["media_type"], base64.b64decode(source["data"])))
        elif hasattr(item, "text"):
            text = item.text
        else:
            head, data = item.url.split(",", 1)
            assert head.startswith("data:") and head.endswith(";base64")
            images.append((head[len("data:") : -len(";base64")], base64.b64decode(data)))
    return text, images


@pytest.mark.parametrize("name", ["claude", "codex"])
class TestTurnImages:
    """規則 11（#3560）: 画像は依頼の文に続けて同じ依頼で渡し、空なら依頼は今までと同じ。"""

    async def test_images_follow_the_prompt_in_the_same_request(self, name, runlog, monkeypatch):
        provider = _Provider()
        backend = _image_backend(await _open(name, provider, monkeypatch))
        await backend.turn("依頼", _IMAGES)

        [prompt] = provider.prompts
        assert _handed(prompt) == ("依頼", [(image.media_type, image.data) for image in _IMAGES])
        assert len(_named(runlog, EVENT_PROMPT_SENT)) == 1

    async def test_without_images_the_request_is_unchanged(self, name, runlog, monkeypatch):
        """画像の口を使わない呼び出し元の依頼は、文字のまま（Claude は user message の全体も同じ）。"""
        provider = _Provider()
        backend = _image_backend(await _open(name, provider, monkeypatch))
        await backend.turn("依頼")
        await backend.turn("依頼", ())

        assert provider.prompts == ["依頼", "依頼"] and all(type(p) is str for p in provider.prompts)
        if name == "claude":
            for message in provider.messages:
                expected = {"type": "user", "message": {"role": "user", "content": "依頼"},
                            "parent_tool_use_id": None, "uuid": message["uuid"]}  # fmt: skip
                assert json.dumps(message, ensure_ascii=False) == json.dumps(expected, ensure_ascii=False)

    async def test_images_are_not_written_to_the_runlog(self, name, runlog, monkeypatch):
        provider = _Provider()
        backend = _image_backend(await _open(name, provider, monkeypatch))
        await backend.turn("依頼", _IMAGES)

        written = json.dumps(runlog.events, ensure_ascii=False, default=str)
        for image in _IMAGES:
            assert base64.b64encode(image.data).decode("ascii") not in written
            assert repr(image.data) not in written
