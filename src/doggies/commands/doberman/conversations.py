"""Delete only one closed conversation's display and continuation records.

The same OS lock as the chat process prevents deleting a running conversation. Remove
metadata last, so partial failures can be retried. Business files, minutes ledger,
RunLog and persistent lock entries are never deletion targets.

分岐（Issue #383）の入口 :func:`run_fork` も、削除と同じく会話を開く経路の外の操作としてここに置く。
手順と記録の読み書きは両犬で共通の ``conversation_history.fork`` が持ち、ここは Doberman の履歴の読み書きを渡す。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from uuid import uuid4

import click

from doggies.commands import pinned_files
from doggies.commands import conversation_history
from doggies.commands.doberman import context_proposals, event_handlers, journal
from doggies.commands.session_lock import acquire_session_lock, pinned_directory, validate_session_key
from doggies.services.runlog import RunLog


def _unlink(project: Path, relative: Path, name: str, **check) -> None:
    try:
        with pinned_directory(project, relative) as (directory, fd):
            opened = pinned_files.open_file(directory, fd, name, os.O_RDONLY, **check)
            os.close(opened)
            pinned_files.unlink(directory, fd, name)
    except FileNotFoundError:
        pass


def delete(project: Path, key: str) -> None:
    validate_session_key(key)
    with acquire_session_lock(project, key, dog="doberman"):
        # 履歴は会話ごとの 1 ファイル（Issue #384）。読めない・途中で切れた履歴でも消せるよう、中身は読まない。
        _unlink(project, journal.HISTORY_RELDIR, journal.history_name(key), check=journal.check_history_name)
        _unlink(project, conversation_history.record_reldir("doberman"), f"{key}.json")
        context_proposals.forget_chat(project, key)


def run_delete(dir: str, chat_key: str, *, json_output: bool) -> None:
    project = Path(dir).resolve()
    if not project.is_dir():
        raise ValueError("project_directory_missing")
    with RunLog(cwd=project, dog="doberman", run_kind="delete-chat") as log:
        try:
            delete(project, chat_key)
        except Exception as exc:
            log.event_sync("conversation_delete_failed", stage="journal", reason=type(exc).__name__)
            log.mark_failed(type(exc).__name__)
            raise
        log.event_sync("conversation_deleted", stage="journal")
    if json_output:
        event_handlers.write_jsonl_line(
            sys.stdout, event_handlers.envelope("conversation_deleted", {"chat_key": chat_key})
        )


def run_fork(dir: str, source: str, chat_key: str | None, *, backend_name: str, json_output: bool) -> None:
    """``doberman fork-chat`` のエントリ。分岐した会話の鍵を返す。開くのは ``doberman chat --chat-key``。"""
    project = Path(dir).resolve()
    if not project.is_dir():
        raise ValueError("project_directory_missing")
    key = chat_key or f"sk1-{uuid4().hex}"
    with RunLog(cwd=project, dog="doberman", run_kind="fork-chat") as log:
        client = conversation_history.host_client_id(lambda m: print(m, file=sys.stderr))
        try:
            conversation_history.fork(
                log,
                project,
                dog="doberman",
                key=key,
                source=source,
                backend=backend_name,
                client=client,
                has_history=journal.has_history,
                history=journal.history,
                copy_turns=journal.copy_turns,
            )
        except (click.ClickException, OSError, ValueError, RuntimeError) as exc:
            if not isinstance(exc, click.ClickException):  # 分岐の手順の中の失敗は ``chat_fork_refused`` が残す
                log.event_sync("conversation_fork_failed", stage="journal", reason=str(exc), kind=type(exc).__name__)
            log.mark_failed(type(exc).__name__)
            raise
    if json_output:
        event_handlers.write_jsonl_line(
            sys.stdout,
            event_handlers.envelope("chat_forked", {"chat_key": key, "source_key": source, "backend": backend_name}),
        )
    else:
        print(f"会話を分岐しました。続けるには: doggies doberman chat --chat-key {key} --backend {backend_name}")
