"""Test driver for the new Doberman stdin session (no legacy production wrapper)."""

from __future__ import annotations
import asyncio
from pathlib import Path
from uuid import uuid4
from doggies.commands import chat_title, conversation_history
from doggies.commands.doberman import chat
from doggies.domain.common.ports import TurnResult


class _FakeBackend:
    """受け取った prompt を記録し、任意でファイルを書いてから完走する fake backend。

    ``writes`` に ``{相対パス: 本文}`` を渡すと、ターン中にモデルが Edit / Write した状況を
    再現する（``turn`` の中で書くことで、before/after スナップショットが正しく前後を挟んで
    いるかも同時に検証できる）。
    """

    def __init__(
        self,
        *,
        project_dir: Path | None = None,
        writes: dict[str, str] | None = None,
        text: str = "更新しました",
    ) -> None:
        self.received_prompt: str | None = None
        self.ctx: object | None = None
        self._project_dir = project_dir
        self._writes = writes or {}
        self._text = text

    async def __aenter__(self) -> "_FakeBackend":
        from doggies.services.runlog import current_runlog

        log = current_runlog()
        assert log is not None
        log.event_sync("session_id", stage="reframe", session_id="sess-out")
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        from doggies.services.runlog import current_runlog

        log = current_runlog()
        assert log is not None
        log.event_sync("prompt_sent", stage="reframe")
        log.event_sync("session_id", stage="reframe", session_id="sess-out")
        self.received_prompt = prompt
        for rel, body in self._writes.items():
            assert self._project_dir is not None
            target = self._project_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
        # 応答本文は既定で常に「更新しました」と主張する。key_context_changed が本文ではなく FS を
        # 見ていることを、この嘘つき backend で担保する（#1382）。
        return TurnResult(text=self._text, session_id="sess-out")


def _install_fakes(monkeypatch, *, backend=None):
    be = backend or _FakeBackend()

    def resolve(spec, *, ctx, backend_name):
        be.ctx = ctx
        return be

    monkeypatch.setattr(chat, "resolve", resolve)
    monkeypatch.setattr(conversation_history, "preallocates_session_id", lambda _: False)
    # 開発機の長命トークンの有無で wire が変わらないようにする（#3107。予告そのものは専用のテストが見る）。
    monkeypatch.setattr(chat, "long_lived_token_warning", lambda *, backend_name: None)

    async def title(*args, **kwargs):
        return "検証会話"

    monkeypatch.setattr(chat_title, "generate", title)
    return be


def run_one(project, prompt, *, json_output=True, review_minutes=False):
    async def commands():
        yield {"type": "prompt", "turn_key": "tk1-" + uuid4().hex, "text": prompt, "review_minutes": review_minutes}

    asyncio.run(
        chat.run(
            Path(project), "sk1-" + uuid4().hex, backend_name="claude", commands=commands(), json_output=json_output
        )
    )


def waiting_key(status: dict, kind: str) -> str | None:
    """起動の結果や sniff の ``waiting`` から、``kind``（proposal・tidy）の返事待ちの会話の鍵を取る（#3735）。"""
    return next((row["chat_key"] for row in status.get("waiting", []) if row["kind"] == kind), None)
