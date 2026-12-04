"""バックヤードチャット（#1353）の domain 直列処理のテスト。

検証対象:
- ``_handle_chat``: ChatMessage → Thinking → ChatReply の emit 順、空質問の無視、失敗の soft-fail
- ``_run_chat_only_spine``（#1357 / #1441 / #3185）: 会議中の唯一の LLM spine（eager pre-meeting /
  準備結果の表示と質問への回答）
- ``chat_prompt``: 質問と実際に受け取った入力だけで回答する指示
"""

from __future__ import annotations

import asyncio

from doggies.domain.common.ports import TurnResult
from doggies.domain.shepherd.events import ChatMessage, ChatReply, PreMeetingLoaded, Thinking
from doggies.domain.shepherd.prompts import chat_prompt
from doggies.domain.shepherd.session import _handle_chat, _run_chat_only_spine
from doggies.domain.shepherd.types import DEFAULT_LANGUAGE


def _turn(text: str) -> TurnResult:
    return TurnResult(text=text, session_id="s")


class _ChatFakeRuntime:
    """chat だけを持つ最小 runtime。呼び出し順を ``calls`` に記録する。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    @property
    def backend_name(self) -> str:
        return "claude"

    @property
    def language(self) -> str:
        return DEFAULT_LANGUAGE

    async def chat(self, question: str) -> TurnResult:
        self.calls.append(f"chat:{question}")
        return _turn(f"回答: {question}")


async def _drain(events: asyncio.Queue) -> list:
    out = []
    while not events.empty():
        out.append(events.get_nowait())
    return out


async def test_handle_chat_emits_message_thinking_reply():
    runtime = _ChatFakeRuntime()
    events: asyncio.Queue = asyncio.Queue()
    await _handle_chat(runtime, "  今の論点は？  ", events)  # type: ignore[arg-type]
    emitted = await _drain(events)
    assert [type(e) for e in emitted] == [ChatMessage, Thinking, ChatReply]
    assert emitted[0].text == "今の論点は？"  # strip される
    assert "回答: 今の論点は？" in emitted[2].text


async def test_handle_chat_ignores_empty_question():
    runtime = _ChatFakeRuntime()
    events: asyncio.Queue = asyncio.Queue()
    await _handle_chat(runtime, "   ", events)  # type: ignore[arg-type]
    assert await _drain(events) == []
    assert runtime.calls == []


async def test_handle_chat_failure_is_soft():
    class _Boom(_ChatFakeRuntime):
        async def chat(self, question: str) -> TurnResult:
            raise RuntimeError("backend died")

    events: asyncio.Queue = asyncio.Queue()
    await _handle_chat(_Boom(), "q", events)  # type: ignore[arg-type]
    emitted = await _drain(events)
    assert isinstance(emitted[-1], ChatReply)
    assert "失敗" in emitted[-1].text


# ---------------------------------------------------------------------------
# #1357 / #1441: chat-only spine（eager pre-meeting / 質問への回答）
# ---------------------------------------------------------------------------


class _ChatOnlyFakeRuntime:
    """``_run_chat_only_spine`` を駆動する最小 runtime。pre_meeting / chat の呼び出しを記録する。"""

    _PRE_OK = (
        '{"root_question":"Q?","day_one_hypothesis":["H"],"recent_decisions":["d"],'
        '"suggested_agenda":["A?"],"position_to_agenda":[{"position":"P","reasons":["r"]}]}'
    )

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def pre_meeting(self) -> TurnResult:
        self.calls.append("pre_meeting")
        return _turn(self._PRE_OK)

    async def pre_meeting_repair(self, invalid_response: str) -> TurnResult:
        self.calls.append("pre_meeting_repair")
        return _turn("")

    async def chat(self, question: str) -> TurnResult:
        self.calls.append(f"chat:{question}")
        return _turn(f"回答: {question}")


async def test_chat_only_spine_runs_pre_meeting_without_question():
    """#1441: 質問ゼロでも spine 冒頭で pre_meeting が 1 回走り、Context ペインが埋まる（chat は走らない）。"""
    runtime = _ChatOnlyFakeRuntime()
    events: asyncio.Queue = asyncio.Queue()
    stop = asyncio.Event()
    inbound: asyncio.Queue[str] = asyncio.Queue()
    task = asyncio.create_task(_run_chat_only_spine(runtime, events, stop, chat_inbound=inbound))  # type: ignore[arg-type]
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=2.0)
    assert runtime.calls == ["pre_meeting"]  # 質問が無いので chat turn は走らない
    emitted = await _drain(events)
    assert any(isinstance(e, PreMeetingLoaded) for e in emitted)


async def test_chat_only_spine_none_inbound_is_noop():
    """#1441: chat_inbound=None（headless quiet = 表示先が無い）は即 return し LLM を触らない。"""
    runtime = _ChatOnlyFakeRuntime()
    events: asyncio.Queue = asyncio.Queue()
    stop = asyncio.Event()
    await _run_chat_only_spine(runtime, events, stop, chat_inbound=None)  # type: ignore[arg-type]
    assert runtime.calls == []


async def test_chat_only_spine_runs_pre_meeting_then_chat():
    """AC-2: pre_meeting → chat の順に走り、2 問目で pre_meeting を再実行しない。"""
    runtime = _ChatOnlyFakeRuntime()
    events: asyncio.Queue = asyncio.Queue()
    stop = asyncio.Event()
    inbound: asyncio.Queue[str] = asyncio.Queue()
    task = asyncio.create_task(
        _run_chat_only_spine(runtime, events, stop, chat_inbound=inbound)  # type: ignore[arg-type]
    )
    await inbound.put("いまの論点は？")
    await asyncio.sleep(0.08)
    await inbound.put("2 問目")
    await asyncio.sleep(0.08)
    stop.set()
    await asyncio.wait_for(task, timeout=2.0)
    assert runtime.calls == ["pre_meeting", "chat:いまの論点は？", "chat:2 問目"]


async def test_chat_only_spine_answers_with_message_and_reply():
    """chat-only spine は質問ごとに ChatMessage / ChatReply を出す（会議中の助言は #3185 で無くなった）。"""
    runtime = _ChatOnlyFakeRuntime()
    events: asyncio.Queue = asyncio.Queue()
    stop = asyncio.Event()
    inbound: asyncio.Queue[str] = asyncio.Queue()
    task = asyncio.create_task(_run_chat_only_spine(runtime, events, stop, chat_inbound=inbound))  # type: ignore[arg-type]
    await inbound.put("質問")
    await asyncio.sleep(0.08)
    stop.set()
    await asyncio.wait_for(task, timeout=2.0)
    emitted = await _drain(events)
    assert any(isinstance(e, ChatMessage) for e in emitted)
    assert any(isinstance(e, ChatReply) for e in emitted)


def test_chat_prompt_without_transcript_is_plain():
    """AC-3: None / 空では従来どおり chat.md のみ（非 quiet の既存挙動を変えない）。"""
    plain = chat_prompt("質問Y")
    assert "質問Y" in plain
    assert "直近の会議トランスクリプト" not in plain
