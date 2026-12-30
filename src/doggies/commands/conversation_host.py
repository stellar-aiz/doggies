"""One confined conversation lifetime for Husky and Doberman (#2743).

Dog chats implement only turn preparation, persistence and business side effects.
The send boundary, identity, stop, close and terminal state live here.

One request at a time per conversation (Issue #386): a prompt that arrives while another is
accepted or running is rejected (``turn_in_progress``), never held for later. ``pending`` holds
only the request accepted before ``serve`` picks it up (e.g. sent before ``ready``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import sys
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, TypeVar
from uuid import uuid4

from doggies.commands.turn_control import BeforeSendStopped, TurnControl
from doggies.commands import chat_title, conversation_history
from doggies.commands import chat_shutdown as shutdown
from doggies.domain.common.ports import EVENT_PROMPT_SENT, EVENT_SESSION_ID, StageBackend
from doggies.domain.common.telemetry import record_turn_metrics
from doggies.services.llm import TurnBudgetExhausted
from doggies.services.runlog import RunLog, record_scope

_E = TypeVar("_E", bound=BaseException)
TURN_KEY = re.compile(r"tk1-[0-9a-f]{32}\Z")


@dataclass(frozen=True)
class LocalReply:
    text: str


@dataclass
class Turn:
    key: str
    text: str
    review_minutes: bool = False
    control: TurnControl = field(default_factory=TurnControl)
    sent: bool = False
    partial: str = ""
    failure_reason: str | None = None
    limit_name: str | None = None
    context_proposal: bool = False
    proposal_revision: str | None = None


class ConversationHost:
    """Shared state machine. Subclasses supply only dog-owned business operations."""

    def __init__(
        self,
        *,
        dog: str,
        project: Path,
        key: str,
        record: dict,
        opening: conversation_history.Opening,
        log: RunLog,
        json_output: bool,
        backend_stage: str,
        envelope: Callable[..., dict],
        write_wire: Callable,
        force: Callable = shutdown.unmanaged_force,
        max_duration_seconds: int | None = None,
    ) -> None:
        self.usage_alias: str | None = None
        self.dog = dog
        self.project = project
        self.key = key
        # 会話の記録（題名・Provider・セッション・作成元と犬の印。Issue #412）。書くのは :meth:`save_record` だけ
        self.record = record
        self.log = log
        self.json_output = json_output
        # 開いたときの決定（Issue #371・#412。``conversation_history.open_conversation`` の結果）
        self.opening = opening
        # 最初の送信で記録するセッション。Provider が ID を先に受け取るなら開いたときに用意済み、ほかは応答で知る
        self.announced_session_id: str | None = opening.new_session_id
        self.backend_stage = backend_stage
        self.envelope = envelope
        self.write_wire = write_wire
        self.pending: Turn | None = None
        self.seen: set[str] = set()
        self.active: Turn | None = None
        self.closing: str | None = None
        self.wake = asyncio.Event()
        self.metadata_failed = False
        self.wire_closed = False
        self.ended = False
        self.turns_completed = 0
        self.failed_turn_key: str | None = None
        self.last_error: BaseException | None = None
        self.owner: asyncio.Task | None = None
        self.title_task: asyncio.Task | None = None
        self.loop = asyncio.get_running_loop()
        self.max_duration_seconds = max_duration_seconds

        def force_with_log() -> None:
            self.log.event_sync("shutdown_forced", stage="chat-host", reason="cleanup_deadline")
            force()

        self.deadline = shutdown.Deadline(self.schedule_expiry, force_with_log)

    @property
    def session_id(self) -> str | None:
        """記録にあるセッション。最初の送信で :meth:`save_record` が 1 度だけ書く。"""
        return self.record.get("session_id")

    def save_record(self, **changes: object) -> bool:
        """記録の項目を変えて書き、書けたかを返す。書けなければ元に戻し、この実行では以後の依頼を受けない。"""
        before = dict(self.record)
        self.record.update(changes)
        try:
            conversation_history.write_record(self.project, self.dog, self.key, self.record)
            return True
        except (OSError, ValueError, conversation_history.JournalError) as exc:
            self.record.clear()
            self.record.update(before)
            self.metadata_failed = True
            self.event(
                "metadata_write_failed",
                reason="chat_record_write_failed",
                kind=type(exc).__name__,
                can_send=False,
                level="error",
            )
            return False

    def event(self, name: str, *, level: str = "info", **payload: object) -> None:
        payload = {"chat_key": self.key, **payload}
        self.log.event_sync(name, stage="chat-host", level=level, **payload)
        self.emit(name, payload, level=level)

    def emit(self, name: str, payload: dict, *, level: str = "info") -> None:
        if not self.json_output or self.wire_closed:
            return
        try:
            self.write_wire(sys.stdout, self.envelope(name, payload, level=level))
        except OSError as exc:
            # 読み手（driver）が消えた。POSIX では BrokenPipeError（EPIPE）、Windows では素の OSError
            # （errno 22、winerror なし）になる（#3464）。どちらも wire を捨てて会話を閉じる。
            self.wire_closed = True
            self.log.event_sync(
                "wire_closed",
                stage="chat-host",
                level="warning",
                last_event=name,
                kind=type(exc).__name__,
                errno=exc.errno,
            )
            if self.closing == "stdin_closed":
                self.stop()
            else:
                self.close("wire_closed")

    def observe(self, record: dict) -> None:  # noqa: C901 — one standard provider event transition
        if record.get("stage") != self.backend_stage:
            return
        event = record.get("event")
        payload = record.get("payload") or {}
        turn = self.active
        if event == EVENT_SESSION_ID:
            sid = payload.get("session_id")
            if isinstance(sid, str) and sid:
                self.announced_session_id = sid
                self.event("provider_session_identified", session_id=sid, persisted=False)
        if turn is None:
            return
        if event == EVENT_PROMPT_SENT:
            turn.sent = True
            self.emit("prompt_sent", {"chat_key": self.key, "turn_key": turn.key, "sent": True})
        elif event == "tool_use":
            self.event(
                "tool_activity", turn_key=turn.key, tool=payload.get("tool"), input_hint=payload.get("input_hint")
            )
        elif isinstance(event, str) and event.startswith("response_"):
            if event == "response_text_delta":
                turn.partial += payload.get("text", "")
            elif event == "response_finished":
                turn.partial = payload.get("text", turn.partial)
                if payload.get("outcome") == "failed":
                    turn.failure_reason = payload.get("reason")
            self.emit(event, {**payload, "chat_key": self.key, "turn_key": turn.key})
        elif isinstance(event, str):
            self.observe_business(event, payload, turn)

    def observe_business(self, event: str, payload: dict, turn: Turn) -> None:
        if event in ("context_compacted", "context_usage"):
            self.emit(event, {**payload, "chat_key": self.key, "turn_key": turn.key})

    def new_turn_key(self) -> str:
        """A key for a prompt sent without one (#3424). A caller-supplied key is used as is."""
        return f"tk1-{uuid4().hex}"

    def validate_business(self, command: dict) -> str | None:
        return None

    def accept(self, command: dict) -> None:
        key, text = command.get("turn_key") or self.new_turn_key(), command.get("text")
        reason = None
        if self.closing:
            reason = "chat_closing"
        elif not isinstance(key, str) or not TURN_KEY.fullmatch(key):
            reason = "invalid_turn_key"
        # この実行で受けた依頼か、開いた時点で履歴に保存済みの依頼（Issue #384）。送ったが保存する前に止まった依頼は
        # 再起動後に拒めない（Issue #412。そのための記録は書かない）
        elif key in self.seen or key in self.opening.turn_keys:
            reason = "duplicate_turn"
        elif self.pending is not None or self.active is not None:
            reason = "turn_in_progress"
        elif not isinstance(text, str) or not text.strip():
            reason = "empty_prompt"
        elif self.metadata_failed:
            reason = "metadata_unavailable"
        else:
            reason = self.validate_business(command)
        if reason:
            self.log.event_sync("stdin_rejected", stage="chat-host", level="warning", reason=reason)
            self.event("command_rejected", turn_key=key, reason=reason, level="warning")
            return
        assert isinstance(key, str) and isinstance(text, str)
        self.seen.add(key)
        turn = Turn(
            key,
            text,
            command.get("review_minutes", False),
            context_proposal=command.get("context_proposal", False),
            proposal_revision=command.get("proposal_revision"),
        )
        self.pending = turn
        self.event("turn_queued", turn_key=key, prompt_chars=len(text))
        self.wake.set()

    async def read(self, commands: AsyncIterator[dict]) -> None:
        try:
            async for command in commands:
                kind = command.get("type")
                if kind == "prompt":
                    self.accept(command)
                elif kind == "stop":
                    self.stop(command.get("turn_key"))
                elif kind == "close":
                    self.close("closed")
                    return
                else:
                    reason = command.get("reason", "unknown_type")
                    self.log.event_sync("stdin_rejected", stage="chat-host", level="warning", reason=reason)
                    self.event("command_rejected", reason=reason, level="warning")
            self.close("stdin_closed", drain=True)
        except Exception as exc:
            self.event("error", reason="stdin_reader_failed", kind=type(exc).__name__, level="error")
            self.close("stdin_failed")
            raise

    def reader_done(self, task: asyncio.Task) -> None:
        if task.cancelled() or task.exception() is None:
            return
        if not self.closing:
            self.close("stdin_failed")

    @contextlib.asynccontextmanager
    async def reading(self, commands: AsyncIterator[dict]) -> AsyncIterator[None]:
        """会話の間、標準入力を読む（backend を開いている間も読む）。抜けるときは読むのをやめ、題名の要約を打ち切る。"""
        reader = asyncio.create_task(self.read(commands), name="stdin")
        reader.add_done_callback(self.reader_done)
        try:
            # 先に読み始める（開く前に届いた依頼と停止を受ける）。ここで止められても読み取りは下で止める
            await asyncio.sleep(0)
            yield
        finally:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reader
            await self.finish_title()

    def schedule_expiry(self) -> None:
        self.loop.call_soon_threadsafe(self.expire)

    def expire(self) -> None:
        self.event("shutdown_escalated", reason="stop_deadline", changes_observed=False, level="warning")
        self.closing = "stop_timeout"
        if self.owner is not None:
            self.owner.cancel()

    def stop(self, key: str | None = None) -> None:
        matched = False
        turn = self.pending
        if turn is not None and (key is None or turn.key == key):
            matched = True
            self.pending = None
            self.event("turn_stop_requested", turn_key=turn.key, phase="before_dispatch")
            self.event(
                "turn_stopped",
                turn_key=turn.key,
                outcome="not_sent",
                stop_result="not_sent",
                text="",
                sent=False,
                history_persisted=False,
            )
        if self.active is not None and (key is None or self.active.key == key):
            matched = True
            self.active.control.stop()
            self.event("turn_stop_requested", turn_key=self.active.key, sent=self.active.sent, phase="after_dispatch")
            self.deadline.arm()
        if not matched:
            self.event("stop_ignored", reason="no_matching_turn", turn_key=key)
            if key is None:
                self.log.event_sync("turn_stop_requested", stage="chat-host", phase="idle")
        self.wake.set()

    def close(self, reason: str, *, drain: bool = False) -> None:
        if self.closing and self.closing != "stdin_closed":
            return
        if not drain and (self.pending is not None or self.active is not None):
            self.stop()
        self.closing = reason
        try:
            self.event("close_requested", reason=reason, queued=int(self.pending is not None))
        finally:
            # 記録に失敗しても ``serve`` を起こす。起こさないと会話は鍵を持ったまま待ち続ける（#3464）。
            self.wake.set()

    async def serve(self, backend: StageBackend | Callable[[], Awaitable[StageBackend]]) -> None:
        while True:
            if (turn := self.pending) is not None:
                self.pending = None
                with record_scope({"turn_key": turn.key}):
                    await self.run_turn(backend, turn)
            if self.closing:
                return
            self.wake.clear()
            await self.wake.wait()

    async def prepare_turn(self, turn: Turn, resume: str | None) -> str | LocalReply:
        raise NotImplementedError

    def settle_turn(
        self, turn: Turn, resume: str | None, outcome: str, text: str, reason: str | None
    ) -> tuple[bool, dict]:
        raise NotImplementedError

    def save_turn(self, turn: Turn, outcome: str, text: str, **fields: object) -> bool:
        """送ったターンを履歴の末尾に 1 行で足し、書けたかを返す（Issue #384・#412）。

        失敗・停止でも途中までの応答 ``text`` を残す。``fields`` は犬が足す項目。書けなければ理由の名前で
        ``journal_write_failed`` を出す（末尾の断片で追記しなかったときは ``history_tail_incomplete``）。
        """
        row = {
            "run_id": turn.key,
            "at": conversation_history.now(),
            "outcome": outcome,
            "prompt": turn.text,
            "reply": text,
            **fields,
        }
        try:
            conversation_history.append_turn(self.project, self.dog, self.key, row)
            return True
        except (OSError, ValueError, RuntimeError) as exc:  # JournalError・HistoryError・SessionLockError を含む
            reason = getattr(exc, "reason", None) or type(exc).__name__
            self.event(
                "journal_write_failed", turn_key=turn.key, reason=reason, kind=type(exc).__name__, level="warning"
            )
            return False

    def save_title(self, title: str) -> bool:
        """決まった題名を記録へ保存する（#182）。保存できなければ無題のまま。待つ間に題名が付いていたら上書きしない。"""
        return self.record.get("title") is None and self.save_record(title=title)

    def start_title(self, turn: Turn) -> None:
        """最初の依頼から題名を一度だけ決める処理を裏で始める（#180・#182）。回答の表示も次の入力も待たせない。

        いつ始めるかは犬が決める。決まった題名は :meth:`save_title` で保存できたときだけ ``chat_titled`` を出す
        （画面と記録を食い違わせない）。RunLog には決め方 ``source`` だけを残し、題名は写さない。
        """

        def decided(title: str, source: str) -> None:
            if self.save_title(title):
                self.log.event_sync("chat_titled", stage="chat-host", turn_key=turn.key, source=source)
                self.emit("chat_titled", {"chat_key": self.key, "turn_key": turn.key, "title": title, "source": source})

        self.title_task = chat_title.generate_in_background(
            turn.text, cwd=self.project, backend_name=self.record["backend"], on_decided=decided
        )

    def after_result(self, turn: Turn, outcome: str) -> None:
        pass

    def fork_if_lost(self, exc: _E, *, backend: str) -> _E | conversation_history.ForkRequired:
        """Provider が再開先のセッションを見つけられなかったら分岐の案内、違えば ``exc`` をそのまま返す（Issue #387）。

        開くときの ``exc`` か、ターンの失敗（犬が別の例外に包んでも ``last_error`` に残る）で判断する。犬は返った
        例外で止める（wire の ``error`` に ``fork_reason``）。自動では作り直さないので、開き直しても同じ Provider の
        応答で同じ案内になる。
        """
        if not (conversation_history.session_lost(exc) or conversation_history.session_lost(self.last_error)):
            return exc
        missing = conversation_history.RESUME_STATE_MISSING
        self.log.event_sync(
            "chat_fork_required",
            stage="chat-host",
            chat_key=self.key,
            turn_key=self.failed_turn_key,
            fork_reason=missing,
        )
        return conversation_history.fork_required(missing, dog=self.dog, key=self.key, backend=backend)

    def mismatch_error(self, response_id: str) -> BaseException:
        return ValueError(f"session_id_mismatch:{self.session_id}:{response_id}")

    async def run_turn(self, backend: StageBackend | Callable[[], Awaitable[StageBackend]], turn: Turn) -> None:  # noqa: C901 — one send/settle transition
        self.active = turn
        resume = self.session_id
        self.event("turn_started", turn_key=turn.key, resumed=resume is not None)
        started = self.loop.time()
        expiry = None
        if self.max_duration_seconds is not None:
            expiry = self.loop.call_later(self.max_duration_seconds, self._expire_turn, turn, started)
        outcome, text, reason = "failed", "", None
        dispatched = False
        shutdown_unverified = False
        try:
            turn.control.check()
            prompt = await self.prepare_turn(turn, resume)
            if isinstance(prompt, LocalReply):
                outcome, text = "completed", prompt.text
                return
            if resume is None and self.opening.history:
                prompt = conversation_history.prepend(self.opening.history, prompt)
                self.log.event_sync(
                    "history_prepared",
                    stage="chat-host",
                    chat_key=self.key,
                    turn_key=turn.key,
                    turn_count=len(self.opening.history),
                    input_bytes=len(prompt.encode("utf-8")),
                    limit_bytes=conversation_history.LIMIT_BYTES,
                )
            turn.control.check()
            if callable(backend):
                backend = await backend()
                turn.control.check()
            sid = self.session_id or self.announced_session_id
            if not sid:
                raise ValueError("provider_identity_missing")
            # 記録に無いセッションだけを保存する。ターンごとには書かない（Issue #412）
            if sid != self.session_id and not self.save_record(session_id=sid):
                raise ValueError("chat_record_write_failed")
            dispatched = True
            turn.control.backends.add(backend)
            try:
                result = await backend.turn(prompt)
            finally:
                turn.control.backends.discard(backend)
            record_turn_metrics(self.log, stage=self.backend_stage, metrics=result.metrics)
            text = result.text
            outcome = "stopped" if result.stopped else "completed"
            if turn.control.reason == "max_duration_seconds":
                outcome, reason = "stopped", "max_duration_seconds"
                turn.limit_name = "max_duration_seconds"
            if result.session_id and result.session_id != self.session_id:
                reason = "session_id_mismatch"
                self.closing = "turn_failed"
                self.failed_turn_key = turn.key
                self.last_error = self.mismatch_error(result.session_id)
                self.event(
                    "provider_session_mismatch",
                    turn_key=turn.key,
                    persisted_session_id=self.session_id,
                    response_session_id=result.session_id,
                    level="error",
                )
                self.log.event_sync(
                    "error",
                    stage="chat-host",
                    level="error",
                    kind=type(self.last_error).__name__,
                    reason="session_id_mismatch",
                    turn_key=turn.key,
                )
            if not self.closing or self.closing == "stdin_closed":
                self.after_result(turn, outcome)
        except BeforeSendStopped:
            outcome = "not_sent"
            reason = turn.control.reason if turn.control.reason == "max_duration_seconds" else None
            turn.limit_name = reason
        except TurnBudgetExhausted as exc:
            outcome, text, reason = "stopped", exc.partial_text, "budget_exhausted"
            shutdown_unverified = exc.raw_message.startswith("shutdown_unverified:")
            if shutdown_unverified:
                self.deadline.arm()
            turn.limit_name = exc.limit_name
            self.closing = "turn_failed"
            self.failed_turn_key = turn.key
            self.last_error = exc
            self.log.event_sync(
                "turn_failed",
                stage="chat-host",
                level="error",
                turn_key=turn.key,
                kind=type(exc).__name__,
                reason=reason,
            )
        except asyncio.CancelledError:
            outcome, text, reason = "failed", turn.partial, turn.control.reason or "shutdown_cancelled"
            raise
        except Exception as exc:
            shutdown_unverified = getattr(exc, "reason", None) == "shutdown_unverified"
            if shutdown_unverified:
                self.deadline.arm()
            # Provider が再開先を見つけられなかった依頼は処理されていない。元の会話に残さない（Issue #387）
            outcome = "failed" if dispatched and not conversation_history.session_lost(exc) else "not_sent"
            text = turn.partial
            reason = (
                turn.control.reason
                if turn.control.reason == "max_duration_seconds"
                else turn.failure_reason
                or getattr(exc, "reason", None)
                or (str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
            )
            self.closing = "turn_failed"
            self.failed_turn_key = turn.key
            self.last_error = exc
            if not dispatched:
                self.log.event_sync(
                    "turn_failed",
                    stage="chat-host",
                    level="error",
                    turn_key=turn.key,
                    kind=type(exc).__name__,
                    reason=reason,
                )
            self.event("turn_failed_cause", turn_key=turn.key, reason=reason, kind=type(exc).__name__, level="error")
        finally:
            if expiry is not None:
                expiry.cancel()
            await turn.control.settled()
            persisted, extra = self.settle_turn(turn, resume, outcome, text, reason)
            terminal = (
                "turn_stopped" if outcome == "not_sent" else "turn_failed" if outcome == "failed" else "turn_completed"
            )
            self.event(
                terminal,
                turn_key=turn.key,
                outcome=outcome,
                text=extra.pop("text", text),
                reason=reason,
                limit_name=turn.limit_name,
                kind=type(self.last_error).__name__ if outcome == "failed" and self.last_error else None,
                sent=turn.sent,
                history_persisted=persisted,
                session_id=self.session_id,
                stop_result="limit"
                if reason in {"budget_exhausted", "max_duration_seconds"}
                else outcome
                if turn.control.stopped
                else None,
                **extra,
            )
            if turn.control.stopped and outcome in ("completed", "stopped"):
                self.log.event_sync(
                    "turn_stopped",
                    stage="chat-host",
                    turn_key=turn.key,
                    stop_result="stopped" if outcome == "stopped" else "completed",
                )
            if reason == "max_duration_seconds" and outcome == "stopped":
                self.event(
                    "turn_execution_stopped",
                    turn_key=turn.key,
                    reason=reason,
                    limit_name=reason,
                    configured=self.max_duration_seconds,
                    observed=self.loop.time() - started,
                    verification="backend_turn_terminal",
                )
            self.active = None
            self.turns_completed += outcome in ("completed", "stopped") and reason not in {
                "budget_exhausted",
                "max_duration_seconds",
            }
            if not shutdown_unverified:
                self.deadline.disarm()

    def _expire_turn(self, turn: Turn, started: float) -> None:
        if self.active is not turn or turn.control.stopped:
            return
        assert self.max_duration_seconds is not None
        observed = self.loop.time() - started
        turn.limit_name = "max_duration_seconds"
        turn.control.stop("max_duration_seconds")
        self.closing = "turn_failed"
        self.failed_turn_key = turn.key
        self.last_error = TurnBudgetExhausted(
            "この依頼は実行時間の上限に達しました。途中成果を確認し、続行する場合は新しい依頼を送ってください。",
            limit_name="max_duration_seconds",
            raw_message=f"max_duration_seconds={self.max_duration_seconds}, observed_seconds={observed:.3f}",
        )
        self.event(
            "turn_execution_stop_requested",
            turn_key=turn.key,
            reason="max_duration_seconds",
            limit_name="max_duration_seconds",
            configured=self.max_duration_seconds,
            observed=observed,
            scope="request_including_preparation_and_descendants",
            level="warning",
        )
        self.deadline.arm()

    async def finish_title(self) -> None:
        """会話の終了を題名の要約で待たせない（#182・#187）。打ち切っても代替の題名は会話の鍵を持つ間に保存される。"""
        task = self.title_task
        if task is None or task.done():
            return
        # 一度も動いていないタスクは、中断しても代替の題名を残す処理に入らない。一度だけ譲って動かす
        await asyncio.sleep(0)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task

    def finish(self, reason: str, *, error: BaseException | None = None, error_message: str | None = None) -> None:
        if self.ended:
            return
        self.ended = True
        # 受け付けたが始まらなかった依頼にも終わりを 1 つ出す（Issue #386）。
        if (rejected := self.pending) is not None:
            self.pending = None
            self.event("turn_rejected", turn_key=rejected.key, reason="chat_ended", stop_result="not_sent")
        level = (
            "error"
            if error is not None or reason in ("turn_failed", "stdin_failed", "stop_timeout", "error")
            else "info"
        )
        if error is not None:
            self.emit(
                "error",
                {
                    "chat_key": self.key,
                    "turn_key": self.failed_turn_key,
                    "message": str(error) if error_message is None else error_message,
                    "kind": type(error).__name__,
                    # 分岐の案内（``fork_reason``）。Desktop が入力欄の代わりに分岐の操作を出す（Issue #383・#387）
                    **getattr(error, "wire_payload", {}),
                },
                level=level,
            )
        self.event("chat_ended", reason=reason, turns=self.turns_completed, level=level)
        self.log.write_summary(ended_reason=reason, turns=self.turns_completed)
        self.deadline.disarm()


# 1 行の JSONL（prompt 本文）は asyncio の既定上限（64KiB）を超えうる。
_STDIN_LINE_LIMIT = 64 * 1024 * 1024


def _read_stdin_lines(
    stream: BinaryIO, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue[bytes | Exception | None]
) -> None:
    """Blocking pipe reader. Keep it daemonized so close cannot hold the process open."""
    try:
        while line := stream.readline(_STDIN_LINE_LIMIT + 1):
            loop.call_soon_threadsafe(queue.put_nowait, line)
            if len(line) > _STDIN_LINE_LIMIT and not line.endswith(b"\n"):
                while tail := stream.readline(_STDIN_LINE_LIMIT + 1):
                    if tail.endswith(b"\n"):
                        break
    except Exception as exc:
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(queue.put_nowait, exc)
    finally:
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(queue.put_nowait, None)


def _open_stdin() -> BinaryIO:
    """標準入力を ``sys.stdin`` とは別の読み口で開く（Issue #511）。

    待機中の daemon thread は読み口の lock を握り続ける。``sys.stdin.buffer`` を読ませると、
    Python が終了時に ``sys.stdin`` を閉じるところで lock を取れず
    ``Fatal Python error: _enter_buffered_busy`` で abort する。別の読み口なら Python は終了時に触らない。
    fd は閉じない（``sys.stdin`` のもの）。
    """
    return open(sys.stdin.fileno(), "rb", closefd=False)


async def stdin_commands() -> AsyncIterator[dict]:
    """stdin を daemon thread で読み、Windows の継承 pipe でも event loop を塞がない。

    解釈できない行は ``{"type": "invalid", "reason": ...}`` として渡し、読み手が RunLog に残す。
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes | Exception | None] = asyncio.Queue()
    stream = _open_stdin()
    threading.Thread(target=_read_stdin_lines, args=(stream, loop, queue), daemon=True, name="chat-stdin").start()
    while True:
        line = await queue.get()
        if line is None:
            return
        if isinstance(line, Exception):
            raise line
        if len(line) > _STDIN_LINE_LIMIT:
            yield {"type": "invalid", "reason": "line_too_large"}
            continue
        if not line.strip():
            continue
        try:
            # 不正な UTF-8 は置き換えずに断る（依頼の文面を変えない）。
            command = json.loads(line.decode("utf-8"))
        except ValueError:  # UnicodeDecodeError・JSONDecodeError・桁数の上限を超えた整数。読み手は止めずに次の行へ
            yield {"type": "invalid", "reason": "invalid_json"}
            continue
        yield command if isinstance(command, dict) else {"type": "invalid", "reason": "not_an_object"}
