"""Shepherd の stage → backend 変換（``StageContext`` 実装と backend builder）。

``commands/shepherd/adapters.py`` から切り出した。stage 宣言（``core/dogs/shepherd/*.md``）と
``services/llm`` の backend の間に立つのがここの仕事で、adapters.py に残る音声パイプラインや
port 実装とは関心が違う（adapters.py は pylint の ``max-module-lines`` にも届いていた）。
"""

from __future__ import annotations

from pathlib import Path

from doggies.commands.shepherd.stages import (
    SHEPHERD_BACKYARD_CHAT,
    SHEPHERD_CHAT_MINUTES,
    SHEPHERD_MEETING_DIAGRAM,
    SHEPHERD_POST_MEETING,
    SHEPHERD_PRE_MEETING,
)
from doggies.domain.common.ports import EffortLevel, PermissionPolicy, StageBackend, current_effort_hint
from doggies.domain.shepherd.parsers import pre_meeting_schema
from doggies.services.llm.factory import resolve as resolve_backend
from doggies.services.llm.ports import StageSpec

_MEMORY_STAGES = {
    SHEPHERD_PRE_MEETING.name,
    SHEPHERD_BACKYARD_CHAT.name,
    SHEPHERD_POST_MEETING.name,
}


class _ShepherdStageContext:
    """Per-call ``StageContext`` for the resolved backend.

    Every shepherd stage (pre-meeting, backyard chat, post-meeting, meeting diagram)
    uses the same context class; only the ``spec`` and the requested
    ``output_schema`` change.
    """

    def __init__(
        self,
        *,
        cwd: Path,
        spec: StageSpec,
        output_schema: dict | None = None,
        backend_name: str = "claude",
    ) -> None:
        self._cwd = cwd
        self._spec = spec
        self._output_schema = output_schema
        self._backend_name = backend_name
        self._memory_enabled = spec.name in _MEMORY_STAGES

    def cwd(self) -> str:
        return str(self._cwd)

    def model_hint(self) -> str | None:
        return None

    def effort_hint(self) -> EffortLevel | None:
        return current_effort_hint()

    def system_prompt(self) -> str:
        return self._spec.system_prompt

    def allowed_tools(self) -> tuple[str, ...]:
        return self._spec.allowed_tools

    def memory_access(self) -> str:
        return "read" if self._memory_enabled else "none"

    def permission_policy(self) -> PermissionPolicy:
        return self._spec.permission_policy

    def extra_args(self) -> dict[str, str | None]:
        return {}

    def output_schema(self) -> dict | None:
        # どの schema を要求するかは backend を建てる側（``build_*_backend``）が渡す。
        # stage 名で分岐すると stage が増えるたびここに if が育ち、「stage 宣言が正本」から
        # 離れるため注入で受ける。``None`` を渡した stage（post-meeting / backyard chat）は
        # 構造化出力を要求しない（#1347）。post-meeting は、数千字の議事録を JSON の文字列欄に
        # 入れると CLI の事後検証で崩れて議事録ごと失われるため、schema を渡さない（#2307）。
        return self._output_schema

    def env(self) -> dict[str, str]:
        return {}


def build_pre_meeting_backend(cwd: Path, *, backend_name: str = "claude") -> StageBackend:
    """Create the one-shot shepherd pre-meeting backend."""
    ctx = _ShepherdStageContext(
        cwd=cwd, spec=SHEPHERD_PRE_MEETING, output_schema=pre_meeting_schema(), backend_name=backend_name
    )
    return resolve_backend(SHEPHERD_PRE_MEETING, ctx=ctx, backend_name=backend_name)


def build_post_meeting_backend(cwd: Path, *, backend_name: str = "claude") -> StageBackend:
    """Create the one-shot shepherd post-meeting backend（schema なし。議事録は応答本文で受ける。#2307）。"""
    ctx = _ShepherdStageContext(cwd=cwd, spec=SHEPHERD_POST_MEETING, backend_name=backend_name)
    return resolve_backend(SHEPHERD_POST_MEETING, ctx=ctx, backend_name=backend_name)


def build_meeting_diagram_backend(cwd: Path, *, backend_name: str = "claude") -> StageBackend:
    """Create the one-shot shepherd meeting-diagram backend（schema なし。HTML は応答本文で受ける。#2540）。"""
    ctx = _ShepherdStageContext(cwd=cwd, spec=SHEPHERD_MEETING_DIAGRAM, backend_name=backend_name)
    return resolve_backend(SHEPHERD_MEETING_DIAGRAM, ctx=ctx, backend_name=backend_name)


def build_chat_minutes_backend(cwd: Path, *, backend_name: str = "claude") -> StageBackend:
    """Create the one-shot shepherd chat-minutes backend（schema なし。本文は応答本文で受ける。#161）。"""
    ctx = _ShepherdStageContext(cwd=cwd, spec=SHEPHERD_CHAT_MINUTES, backend_name=backend_name)
    return resolve_backend(SHEPHERD_CHAT_MINUTES, ctx=ctx, backend_name=backend_name)


def build_chat_backend(cwd: Path, *, backend_name: str = "claude") -> StageBackend:
    """Create the backyard chat backend（#1347）。

    schema を渡さない専用 session で、自由文で答える（#1353）。会議文脈は ``chat_prompt`` の直近
    transcript 注入で渡す（#1357）。
    """
    ctx = _ShepherdStageContext(cwd=cwd, spec=SHEPHERD_BACKYARD_CHAT, backend_name=backend_name)
    return resolve_backend(SHEPHERD_BACKYARD_CHAT, ctx=ctx, backend_name=backend_name)
