"""One request deadline spans preparation and provider work."""

from __future__ import annotations

import asyncio
from pathlib import Path
from collections.abc import Callable

import pytest

from doggies.commands.conversation_history import Opening
from doggies.commands.conversation_host import ConversationHost, Turn
from doggies.domain.common.ports import TurnResult
from doggies.services.llm.backend import TurnBudgetExhausted


class _Log:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def event_sync(self, name, **fields) -> None:
        self.events.append({"name": name, **fields})

    def write_summary(self, **_fields) -> None:
        pass

    def increment_summary(self, **_fields) -> None:
        pass


class _Host(ConversationHost):
    def __init__(self, log, preparation=None):
        super().__init__(
            dog="husky",
            project=Path("."),
            key="session",
            record={"title": "t", "backend": "claude", "session_id": "sid", "client_id": None},
            opening=Opening(),
            log=log,
            json_output=False,
            backend_stage="chat",
            envelope=lambda *_a, **_k: {},
            write_wire=lambda *_a: None,
            max_duration_seconds=1800,
        )
        self.preparation = preparation
        self.settled = []

    async def prepare_turn(self, turn, resume):
        if self.preparation is not None:
            await self.preparation.wait()
        return turn.text

    def settle_turn(self, turn, resume, outcome, text, reason):
        self.settled.append((outcome, text, reason))
        return True, {}


class _Backend:
    on_tool_use: Callable[[str, str], None] | None = None
    on_tool_result: Callable[[str, bool], None] | None = None

    def __init__(self):
        self.started = asyncio.Event()
        self.stopped = asyncio.Event()
        self.reasons = []

    async def __aenter__(self) -> _Backend:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        pass

    async def turn(self, prompt):
        self.started.set()
        await self.stopped.wait()
        return TurnResult(text="途中の回答", session_id="sid", stopped=True)

    async def interrupt(self, reason="user_stop"):
        self.reasons.append(reason)
        self.stopped.set()


@pytest.mark.asyncio
async def test_deadline_during_preparation_never_sends_prompt():
    log = _Log()
    preparation = asyncio.Event()
    host = _Host(log, preparation)
    backend = _Backend()
    turn = Turn("tk1-" + "1" * 32, "依頼")
    task = asyncio.create_task(host.run_turn(backend, turn))
    await asyncio.sleep(0)
    host._expire_turn(turn, host.loop.time() - 1800)  # noqa: SLF001 - monotonic deadline injection
    preparation.set()
    await task
    assert not backend.started.is_set()
    assert host.settled == [("not_sent", "", "max_duration_seconds")]
    assert turn.control.reason == "max_duration_seconds"
    assert isinstance(host.last_error, TurnBudgetExhausted)


@pytest.mark.asyncio
async def test_deadline_stops_active_turn_and_preserves_first_reason():
    log = _Log()
    host = _Host(log)
    backend = _Backend()
    turn = Turn("tk1-" + "2" * 32, "依頼")
    task = asyncio.create_task(host.run_turn(backend, turn))
    await backend.started.wait()
    host._expire_turn(turn, host.loop.time() - 1800)  # noqa: SLF001
    host.stop(turn.key)
    await task
    assert backend.reasons == ["max_duration_seconds"]
    assert isinstance(host.last_error, TurnBudgetExhausted)
    assert host.settled == [("stopped", "途中の回答", "max_duration_seconds")]
    requested = [e for e in log.events if e["name"] == "turn_execution_stop_requested"]
    assert len(requested) == 1
    assert requested[0]["configured"] == 1800
    assert requested[0]["observed"] >= 1800
    terminal = [e for e in log.events if e["name"] == "turn_completed"][0]
    assert terminal["stop_result"] == "limit"


@pytest.mark.asyncio
async def test_reading_stops_the_reader_when_cancelled_before_the_body_starts():
    """読み始めた直後（本体に入る前）に会話が止められても、標準入力の読み取りは残らない（Issue #412）。"""
    closed = asyncio.Event()

    async def commands():
        try:
            await asyncio.Event().wait()
            yield {}
        finally:
            closed.set()

    host = _Host(_Log())
    entered = False

    async def conversation():
        nonlocal entered
        async with host.reading(commands()):
            entered = True

    task = asyncio.create_task(conversation())
    await asyncio.sleep(0)  # 会話が読み取りを作り、先に読ませるために譲ったところで止める
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not entered and closed.is_set()
