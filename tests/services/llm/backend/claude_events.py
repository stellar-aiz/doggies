"""Claude SDK event builders shared by the backend's existing tests."""

from typing import Any, cast

from claude_agent_sdk import AssistantMessage, ResultMessage, SystemMessage, TextBlock
from claude_agent_sdk.types import StreamEvent


_INIT = SystemMessage(subtype="init", data={"session_id": "s-resume", "tools": []})


def _result(*, num_turns: int, result: str, cost: float) -> ResultMessage:
    return ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=False,
        num_turns=num_turns,
        session_id="s-resume",
        result=result,
        total_cost_usd=cost,
    )


def _interrupted_result(*, terminal_reason: str = "aborted_streaming") -> ResultMessage:
    """2026-10-22 実測（SDK 0.2.166 / CLI 2.1.299）の interrupt 後の結果の形（#2673）。"""
    return ResultMessage(
        subtype="error_during_execution",
        duration_ms=1,
        duration_api_ms=1,
        is_error=True,
        num_turns=1,
        session_id="s-resume",
        result=None,
        terminal_reason=cast(Any, terminal_reason),
    )


# #2700: provider output is normalized before the dog observes it.
def _partial(kind, *, parent=None, **data):
    return StreamEvent(uuid="event", session_id="session", parent_tool_use_id=parent, event={"type": kind, **data})


def _text_stream(text="hello", *, message_id="msg-main", parent=None):
    return [
        _partial("message_start", parent=parent, message={"id": message_id}),
        _partial("content_block_start", parent=parent, index=0, content_block={"type": "text", "text": ""}),
        _partial("content_block_delta", parent=parent, index=0, delta={"type": "text_delta", "text": text}),
    ]


def _text_done(text="hello", *, message_id="msg-main", parent=None):
    return AssistantMessage(
        content=[TextBlock(text=text)], model="test", message_id=message_id, parent_tool_use_id=parent
    )
