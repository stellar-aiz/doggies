"""Doberman の会話の削除と分岐の入口。

削除は両犬で共通の ``saved_conversations.delete_chat`` が会話用フォルダ・履歴・記録を消す（Issue #412）。ここは
続けて、消した会話を基本文脈の整理の台帳から外す（Doberman の業務の記録。``context_proposals.forget_chat``）。

分岐（Issue #383）の入口 :func:`run_fork` も、削除と同じく会話を開く経路の外の操作としてここに置く。
手順と記録・履歴の読み書きは両犬で共通の ``conversation_history.fork`` が持つ。
"""

from __future__ import annotations

import sys
from pathlib import Path
from uuid import uuid4

import click

from doggies.commands import conversation_history, saved_conversations
from doggies.commands.doberman import context_proposals, event_handlers
from doggies.services.runlog import RunLog


def run_delete(dir: str, chat_key: str, *, json_output: bool) -> None:
    with saved_conversations.command(dir, "doberman", "delete-chat") as (project, log):
        saved_conversations.delete_chat(log, project, "doberman", chat_key)
        context_proposals.forget_chat(project, chat_key)
    saved_conversations.print_deleted(chat_key, json_output=json_output)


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
