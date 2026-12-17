"""Doberman conversation process: one backend, one RunLog, serial turns.

stdin JSONL: prompt {turn_key?, text, review_minutes?}, stop {turn_key?}, close.
A prompt without turn_key gets one from the conversation; a driver that supplies its
own key gets duplicate sends and stale stops rejected (#3424).
EOF drains accepted input; close stops it. A conversation that closed without error
exits 0 even with stdin still open (#3298). Each accepted turn has exactly one
terminal event. A killed process has no fabricated terminal or automatic replay.
Provider state owns context; metadata owns continuation; journal is display only.
On a terminal without --json, ``run_interactive`` opens the shared conversation screen,
which drives this process as its ``--json`` child (#3424).
"""

from __future__ import annotations
import asyncio
import contextlib
import json
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import click
from doggies.commands import conversation_folders, chat_shutdown, chat_title
from doggies.commands.conversation_host import ConversationHost, LocalReply, Turn
from doggies.commands.turn_control import BeforeSendStopped
from doggies.commands.doberman import (
    context_mcp,
    context_proposals,
    digest,
    event_handlers as wire,
    journal,
    minutes_ledger,
    records,
    shutdown,
    stages,
)
from doggies.commands.doberman.chat_lock import SessionBusy, SessionLockError, acquire_chat_lock, validate_chat_key
from doggies.commands.doberman.stage_context import StageContext
from doggies.commands.doberman.turn_context import _build_turn_prompt, _select_review_targets, _snapshot
from doggies.paths import KEY_CONTEXT_DIR
from doggies.services import confinement
from doggies.services.llm.auth import (
    LONG_LIVED_TOKEN_KEY,
    LONG_LIVED_TOKEN_SKILL,
    LONG_LIVED_TOKEN_TITLE,
    long_lived_token_warning,
)
from doggies.services.llm.effort import effort_cli_args
from doggies.services.llm.factory import preallocates_session_id, resolve
from doggies.services.project_memory import MEMORY_DIR, require_current_layout
from doggies.services.runlog import RunLog

if TYPE_CHECKING:
    from doggies.commands.conversation_screen import ScreenDog


async def stdin_commands(*, close_on_eof: bool = False) -> AsyncIterator[dict]:
    """Read UTF-8 lines on all hosts without holding up the async SDK loop."""
    # A daemon reader also supports Windows pipes (connect_read_pipe does not).
    import threading

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    def read() -> None:
        try:
            while line := sys.stdin.buffer.readline(64 * 1024 * 1024 + 1):
                loop.call_soon_threadsafe(queue.put_nowait, line)
        finally:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(queue.put_nowait, None)

    threading.Thread(target=read, daemon=True, name="doberman-stdin").start()
    while (line := await queue.get()) is not None:
        try:
            if len(line) > 64 * 1024 * 1024:
                raise ValueError("line_too_large")
            value = json.loads(line)
            yield value if isinstance(value, dict) else {"type": "invalid", "reason": "not_an_object"}
        except (ValueError, UnicodeError):
            yield {"type": "invalid", "reason": "invalid_json"}

    if close_on_eof:
        yield {"type": "close"}


def _omit_maintenance_text(record: dict) -> dict:
    """整理ルールを引用しうる応答・会話タイトルは画面と会話履歴にだけ渡す。"""
    if record["stage"] in ("reframe", "title", "chat-host"):
        payload = record["payload"]
        if "text" in payload or "title" in payload:
            return {**record, "payload": {k: v for k, v in payload.items() if k not in ("text", "title")}}
    return record


class Chat(ConversationHost):
    """Doberman business turn: minutes, context changes, journal and title."""

    def __init__(self, project: Path, record: dict, log: RunLog, *, json_output: bool, force=shutdown.unmanaged_force):
        super().__init__(
            dog="doberman",
            key=record["session_key"],
            log=log,
            json_output=json_output,
            session_id=record.get("session_id"),
            backend_stage="reframe",
            envelope=wire.envelope,
            write_wire=wire.write_jsonl_line,
            force=force,
        )
        self.project, self.record = project, record
        if record.get("maintenance_consulted"):
            log.disk_event_filter = _omit_maintenance_text
        # 題名は、まだ一度も送っていない会話の最初の依頼から一度だけ決める（#180）。再開した会話では決めない。
        self._titles_first_prompt = not record.get("sent") and record.get("title") is None
        self.title_task: asyncio.Task | None = None
        self._before: dict = {}
        self._reviewed: list[minutes_ledger.Minutes] = []
        self._proposal_targets: list[minutes_ledger.Minutes] = []
        self._proposal_turn = False
        self._proposal_answer: str | None = None
        self._proposal_lock = None
        # このターンは提案のロックを取れず始まらなかった（#259）
        self._proposal_busy = False
        # 整理の会話のこのターンの役割（opening・first_answer・answer、#258）
        self._tidy_role: str | None = None

    def observe(self, record: dict) -> None:
        if record.get("stage") == "reframe" and record.get("event") == "tool_use":
            tool = record["payload"]
            if tool.get("tool") == "mcp__doberman_context__maintenance" or (
                tool.get("tool") == "maintenance" and tool.get("input_hint") == "doberman_context/maintenance"
            ):
                if not self.record.get("maintenance_consulted"):
                    self.log.disk_event_filter = _omit_maintenance_text
                    self.record["maintenance_consulted"] = True
                    self.save()  # 再開した会話も、前のターンで読んだルールを引用しうる。
        super().observe(record)

    def save(self) -> bool:
        try:
            records.write(self.project, self.record)
            return True
        except (OSError, ValueError, records.JournalError, SessionLockError) as exc:
            self.metadata_failed = True
            self.event("metadata_write_failed", reason=type(exc).__name__, can_send=False, level="error")
            return False

    def has_turn(self, key: str) -> bool:
        return key == self.record.get("last_turn_key") or (self.project / journal.TURNS_RELDIR / f"{key}.md").exists()

    def validate_business(self, command: dict) -> str | None:
        if command.get("proposal_revision") is not None and not isinstance(command["proposal_revision"], str):
            return "invalid_proposal_revision"
        if type(command.get("context_proposal", False)) is not bool:
            return "invalid_context_proposal"
        return "invalid_review_minutes" if type(command.get("review_minutes", False)) is not bool else None

    async def prepare_turn(self, turn: Turn, resume: str | None) -> str | LocalReply:
        self._before = {rel: _snapshot(self.project, rel) for rel in (KEY_CONTEXT_DIR, MEMORY_DIR)}
        self._reviewed = []
        self._proposal_targets = []
        self._proposal_answer = None
        self._proposal_busy = False
        self._proposal_turn = turn.context_proposal or context_proposals.managed(self.project, self.key)
        if self._proposal_turn:
            try:
                self._proposal_lock = acquire_chat_lock(self.project, context_proposals.PROPOSAL_LOCK_KEY)
            except SessionBusy:
                # 別の生成・修正・見送りが提案を扱っている。返信も整備からの生成もここで「未開始」と決め（#259）、
                # LLM も台帳も触らずに未送信で返す。会話は閉じない。再送・再実行は予約しない。
                self._proposal_busy = True
                context_proposals.event(
                    "context_proposal_busy",
                    chat_key=self.key,
                    turn_key=turn.key,
                    trigger="generation" if turn.context_proposal else "reply",
                )
                raise BeforeSendStopped() from None
            return await self.prepare_proposal(turn, resume)
        self._tidy_role = context_proposals.tidy_turn(self.project, self.key)
        if self._tidy_role == "opening" and self.record.get("title") is None:
            self.record["title"] = context_proposals.TIDY_TITLE
        digests = None
        if turn.review_minutes:
            targets = _select_review_targets(self.project)
            digests = await digest.write_digests(
                self.project, targets, backend_name=self.record["backend"], control=turn.control
            )
            self._reviewed = digests.reviewed
        prompt = _build_turn_prompt(turn.text, self.project, resume, digests)
        if digests is not None:
            size = digest.check_input(prompt, reason="review_prompt_too_large")
            self.event(
                "minutes_review_prompt", input_bytes=size, reviewed=len(digests.reviewed), failed=len(digests.failed)
            )
        return prompt

    async def prepare_proposal(self, turn: Turn, resume: str | None) -> str | LocalReply:
        if not turn.context_proposal:
            status = context_proposals.answer(
                self.project, self.key, turn.text, expected_revision=turn.proposal_revision
            )
            if status is not None:
                self._proposal_answer = status
                return LocalReply(status)
        digests = None
        if turn.context_proposal:
            targets = context_proposals.begin_generation(self.project, self.key)
            digests = await digest.write_digests(
                self.project, targets, backend_name=self.record["backend"], control=turn.control
            )
            if digests.failed or len(digests.reviewed) != len(targets):
                raise digest.DigestError("proposal_digest_incomplete", "議事録の確認が完了しませんでした。")
            self._proposal_targets = digests.reviewed
            names = "\n".join(f"- {item.path}" for item in targets)
            request = f"{context_proposals.PROMPT}。今回新たに判断する議事録は次のとおりです。\n{names}"
        else:
            context_proposals.begin_revision(self.project, self.key)
            request = turn.text
        prompt = _build_turn_prompt(
            request + "\n\n" + context_proposals.INSTRUCTIONS, self.project, resume, digests, with_procedures=False
        )
        digest.check_input(prompt, reason="review_prompt_too_large")
        return prompt

    def persist_send_intent(self, turn: Turn, session_id: str) -> bool:
        self.record.update(session_id=session_id, sent=True, last_turn_key=turn.key)
        return self.save()

    def after_result(self, turn: Turn, outcome: str) -> None:
        if outcome == "completed" and self._tidy_role == "opening":
            context_proposals.tidy_proposed(self.project, self.key)
        if outcome == "completed" and self._reviewed:
            minutes_ledger.record_reviewed(self.project, self._reviewed, self.log)

    def settle_turn(
        self, turn: Turn, resume: str | None, outcome: str, text: str, reason: str | None
    ) -> tuple[bool, dict]:
        changes = {}
        for rel, key in ((KEY_CONTEXT_DIR, "key_context_changed"), (MEMORY_DIR, "memory_changed")):
            after = _snapshot(self.project, rel)
            changes[key] = None if self._before.get(rel) is None or after is None else self._before[rel] != after
        self.event("changes_observed", turn_key=turn.key, exclusive_attribution=False, **changes)
        for change, value in changes.items():
            self.log.event_sync(change, stage="chat-host", turn_key=turn.key, changed=value)
        settled_text, revision = self._prepare_proposal_reply(turn, outcome, self._proposal_answer or text, changes)
        if revision is not None and revision.changes:
            changes["proposal_revision"] = turn.key
        persisted, proposal_outcome = self._save_turn_result(turn, resume, outcome, settled_text, changes, revision)
        if outcome != "not_sent":
            self._title_from_first_prompt(turn, persisted)
        if proposal_outcome == "no_change":
            settled_text = "議事録を確認しました。更新提案はありません。"
        if self._proposal_lock is not None:
            self._proposal_lock.release()
            self._proposal_lock = None
        changes |= self._arrival_outcome(turn, outcome, proposal_outcome)
        if settled_text != text:
            changes["text"] = settled_text
        return persisted, changes

    def _arrival_outcome(self, turn: Turn, outcome: str, proposal_outcome: str | None) -> dict:
        """開いたときの会話（更新案・整理）のターンの結果。desktop はこれで公開・回答を知る。"""
        if self._proposal_busy:
            # 提案のロックを取れず始まらなかった（#259）。返信は案内と下書きの復元、生成は整備の未実施に使う
            return {"proposal_outcome": "busy"}
        if turn.context_proposal:
            return {"proposal_outcome": proposal_outcome or "failed"}
        if resolved := context_proposals.RESOLVED.get(self._proposal_answer or ""):
            # 返事で更新案が終わった。desktop はすぐ提案の要否を判定し直す（#258）
            return {"proposal_outcome": resolved}
        if outcome == "completed" and self._tidy_role == "first_answer":
            # 返事待ちの整理案への最初の返事が終わった。desktop は同じく 1 回判定し直す（#258）
            return {"proposal_outcome": "tidy_answered"}
        return {}

    def _save_turn_result(
        self,
        turn: Turn,
        resume: str | None,
        outcome: str,
        text: str,
        changes: dict,
        revision: context_proposals.ProposalRevision | None,
    ) -> tuple[bool, str | None]:
        if turn.context_proposal and revision is not None and revision.no_change:
            # No proposal chat needs to be displayed or reopened for this result.
            return False, self._publish_proposal(revision)
        if outcome == "not_sent":
            return False, None
        try:
            journal.write_turn(
                self.project,
                turn.key,
                {
                    "at": journal.now(),
                    "author": journal.current_author(),
                    "prompt": turn.text,
                    "session_key": self.key,  # 保存されるターンの項目名は変えない（#3461）
                    "session_id": self.session_id,
                    "resume_session_id": resume,
                    "outcome": outcome,
                    **changes,
                },
                text,
            )
            self.event("journal_written", turn_key=turn.key)
        except (OSError, ValueError, records.JournalError, SessionLockError) as exc:
            self.event("journal_write_failed", turn_key=turn.key, reason=type(exc).__name__, level="warning")
            return False, None
        return True, self._publish_proposal(revision) if revision is not None else None

    def _prepare_proposal_reply(
        self, turn: Turn, outcome: str, text: str, changes: dict
    ) -> tuple[str, context_proposals.ProposalRevision | None]:
        if not self._proposal_turn or self._proposal_answer is not None or outcome != "completed":
            return text, None
        if any(value is not False for value in changes.values()):
            context_proposals.event("context_proposal_unexpected_write", reason="protected_content_changed")
            return "提案中にファイルが変更されたため、提案を保存できませんでした。", None
        try:
            revision = context_proposals.revision(self.project, self.key, turn.key)
            if turn.context_proposal and (not text.strip() or revision.no_change == bool(revision.changes)):
                raise ValueError("context_proposal_no_valid_result")
            return text + revision.preview, revision
        except (ValueError, OSError, records.JournalError, SessionLockError) as exc:
            context_proposals.event(
                "context_proposal_publish_failed",
                reason=str(exc) if isinstance(exc, ValueError) else type(exc).__name__,
            )
            return "提案の差分を確認できなかったため、提案を保存できませんでした。", None

    def _publish_proposal(self, revision: context_proposals.ProposalRevision) -> str | None:
        try:
            result = context_proposals.publish(self.project, self.key, self._proposal_targets, revision)
        except (ValueError, OSError, records.JournalError, SessionLockError) as exc:
            context_proposals.event(
                "context_proposal_publish_failed",
                reason=str(exc) if isinstance(exc, ValueError) else type(exc).__name__,
            )
            return None
        if result == "published" and self.record.get("title") is None:
            self.record["title"] = context_proposals.TITLE
            if self.save():
                self.event("chat_titled", turn_key=revision.turn_key, title=self.record["title"])
        return result

    def _title_from_first_prompt(self, turn: Turn, persisted: bool) -> None:
        """最初の依頼から題名を一度だけ決める処理を裏で始める（#180）。回答の表示も次の入力も待たせない。

        停止・失敗でも、そのターンが履歴に残れば決める。提案・整理の会話は専用の題名を持つので決めない。
        """
        if not self._titles_first_prompt:
            return
        self._titles_first_prompt = False
        if not persisted or self._proposal_turn or self.record.get("title") is not None:
            return
        self.title_task = chat_title.generate_in_background(
            turn.text,
            cwd=self.project,
            backend_name=self.record["backend"],
            on_decided=lambda title, source: self._save_title(turn.key, title, source),
        )
        self.background.add(self.title_task)

    def _save_title(self, turn_key: str, title: str, source: str) -> None:
        """決まった題名を保存してから ``chat_titled`` を出す。保存できなければ無題のまま残す。

        画面と記録を食い違わせない。要約の間に提案の題名が先に付いていたら上書きしない。
        """
        if self.record.get("title") is None:
            self.record["title"] = title
            if self.save():
                self.event("chat_titled", turn_key=turn_key, title=title, source=source)
            else:
                self.record["title"] = None


def _warn_missing_long_lived_token(chat: Chat, backend_name: str) -> None:
    """長命トークン未設定を、費用の出るターンより前に 1 回だけ予告する（#3107）。**ターンは止めない**。

    会話のたびに LLM を回すので、回転する資格情報が途中で失効するとターンごと落ちる事情は husky と同じ
    （#1976）。判定と文言は ``services/llm/auth`` が正本で、ここは wire と RunLog へ流すだけ。
    """
    warning = long_lived_token_warning(backend_name=backend_name)
    if warning is None:
        return
    impact, remedy = warning
    chat.event(
        "preflight_warning",
        level="warning",
        key=LONG_LIVED_TOKEN_KEY,
        skill=LONG_LIVED_TOKEN_SKILL,
        title=LONG_LIVED_TOKEN_TITLE,
        impact=impact,
        remedy=remedy,
    )


async def _serve_chat(chat: Chat, ctx: StageContext, backend_name: str, *, managed: bool) -> None:
    started = time.monotonic()
    async with contextlib.AsyncExitStack() as stack:
        active_backend = None

        async def open_backend():
            nonlocal active_backend
            if active_backend is None:
                active_backend = await stack.enter_async_context(
                    resolve(stages.DOBERMAN_REFRAME, ctx=ctx, backend_name=backend_name)
                )
            return active_backend

        backend = open_backend if managed else await open_backend()
        chat.event("ready", elapsed_ms=int((time.monotonic() - started) * 1000))
        await chat.serve(backend)


async def run(
    project: Path,
    key: str,
    *,
    backend_name: str,
    commands: AsyncIterator[dict],
    json_output: bool = True,
    require_existing: bool = False,
    force=shutdown.unmanaged_force,
) -> None:
    """Testable confined core. The CLI alone owns OS process-group setup."""
    validate_chat_key(key)
    with RunLog(cwd=project, dog="doberman", run_kind="chat") as log:
        with acquire_chat_lock(project, key):
            require_current_layout(project)
            record: dict | None = records.read(project, key)
            if record is None:
                if require_existing:
                    raise ValueError("chat_record_missing")
                # 保存される記録の項目名 ``session_key`` は変えない（#3461。過去の会話をそのまま開く）。
                record = {
                    "version": 1,
                    "session_key": key,
                    "backend": backend_name,
                    "session_id": None,
                    "title": None,
                    "sent": False,
                }
                records.write(project, record, exclusive=True)
            if backend_name != record["backend"]:
                raise ValueError("chat_backend_mismatch")
            record["run_id"] = log.run_id
            records.write(project, record)
            chat = Chat(project, record, log, json_output=json_output, force=force)
            new_session_id = (
                str(uuid4()) if not record.get("session_id") and preallocates_session_id(backend_name) else None
            )
            chat.announced_session_id = new_session_id
            chat.owner = asyncio.current_task()
            log.observer = chat.observe
            if json_output:
                wire.write_jsonl_line(sys.stdout, wire.stream_started_envelope(runlog_dir=str(log.dir)))
            chat.event("chat_started", project_dir=str(project), resume_session_id=record.get("session_id"))
            _warn_missing_long_lived_token(chat, backend_name)
            # 更新案の会話と、利用者が返事をする前の整理の会話（#3735）には実行環境を渡さない
            managed = context_proposals.restriction(project, key) is not None
            ctx = StageContext(
                cwd=project,
                spec=stages.DOBERMAN_REFRAME,
                backend_name=backend_name,
                resume_session_id=record.get("session_id"),
                requested_session_id=new_session_id,
                custom_tools=context_mcp.build_tools(project, key),
                codex_mcp_config=context_mcp.codex_config(project, key),
                without_execution_environment=managed,
            )
            reader = asyncio.create_task(chat.read(commands))
            reader.add_done_callback(chat.reader_done)
            try:
                await _serve_chat(chat, ctx, backend_name, managed=managed)
                if chat.closing in ("turn_failed", "stdin_failed", "stop_timeout"):
                    log.mark_failed(chat.closing)
                    raise click.ClickException(chat.closing)
            except BaseException as exc:
                log.mark_failed(type(exc).__name__)
                chat.event("chat_error", reason=type(exc).__name__)
                raise
            finally:
                while chat.queue:
                    rejected = chat.queue.popleft()
                    chat.event("turn_rejected", turn_key=rejected.key, reason="chat_ended", stop_result="not_sent")
                reader.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await reader
                # 会話の終了を題名の要約で待たせない（#187）。打ち切っても代替の題名は
                # 会話のロックを持つ間に保存される（#180）。
                if chat.title_task is not None and not chat.title_task.done():
                    # 一度も動いていないタスクは、中断しても代替の題名を残す処理に入らない。一度だけ譲って動かす
                    # （根は chat_title.generate_in_background の中断処理。共通側の修正は別 Issue）。
                    await asyncio.sleep(0)
                    chat.title_task.cancel()
                await chat.finish_background()
                chat.finish(chat.closing or "error")
                log.observer = None


def _project_dir(dir: str) -> Path:
    project = Path(dir).resolve()
    if not project.is_dir():
        raise click.ClickException("project_directory_missing")
    return project


def screen_dog() -> ScreenDog:
    """端末の会話の画面（#3424）に渡す Doberman の違い。画面は Husky と同じ共通の部品。

    依頼の ``turn_key`` は会話の側が作る（Husky と同じ）。子には desktop と同じく
    ``--close-on-eof`` を付け、画面のプロセスが急に死んでも実行中の依頼を止める。Doberman は外のフォルダを
    開かないので、フォルダの承認は無い。
    """
    from doggies.commands.conversation_screen import ScreenDog

    return ScreenDog(
        name="doberman",
        assistant_name="ドーベルマン",
        title="Doberman Chat",
        child_args=("--close-on-eof",),
    )


def run_interactive(
    dir: str,
    *,
    backend_name: str,
    chat_key: str | None = None,
    require_existing: bool = False,
) -> None:
    """端末で会話の画面を開く（#3424）。画面の部品は ``--json`` の経路で読み込まないよう、ここで読む。"""
    from doggies.commands.conversation_screen import run_screen

    run_screen(
        _project_dir(dir),
        screen_dog(),
        backend_name=backend_name,
        chat_key=chat_key,
        require_existing=require_existing,
    )


def run_chat(
    dir: str,
    *,
    chat_key: str | None,
    backend_name: str,
    json_output: bool,
    require_existing: bool = False,
    owner_pid: int | None = None,
    close_on_eof: bool = False,
) -> None:
    project = _project_dir(dir)
    key = validate_chat_key(chat_key) if chat_key else f"sk1-{uuid4().hex}"
    owner_pid = shutdown.isolate_process(owner_pid if confinement.is_confined() else None)
    argv = [
        "doberman",
        "chat",
        confinement.PROJECT_PLACEHOLDER,
        "--chat-key",
        key,
        "--backend",
        backend_name,
        *effort_cli_args(),
        "--owner-pid",
        str(owner_pid),
    ]
    if close_on_eof:
        argv.append("--close-on-eof")
    if json_output:
        argv.append("--json")
    if require_existing:
        argv.append("--require-existing")
    rc = confinement.reexec_confined(
        argv,
        project_dir=project,
        backend_name=backend_name,
        conversation_id=conversation_folders.conversation_id("doberman", project, key),
    )
    if rc is not None:
        raise SystemExit(rc)
    asyncio.run(
        run(
            project,
            key,
            backend_name=backend_name,
            commands=stdin_commands(close_on_eof=close_on_eof),
            json_output=json_output,
            require_existing=require_existing,
            force=lambda: shutdown.kill_tree(owner_pid),
        )
    )
    # 会話は例外なく閉じ、後始末も済んだ。標準入力が開いたままでも 0 で終える（#3298）。
    chat_shutdown.exit_after_close()
