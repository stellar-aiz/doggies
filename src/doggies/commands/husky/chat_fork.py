"""分岐（Issue #383）の入口 :func:`run_fork_chat`。会話を開く経路の外の操作。

手順と記録・履歴の読み書きは両犬で共通の ``conversation_history.fork`` が持つ。会話の削除は両犬で共通の
``saved_conversations`` が持つ（Issue #412）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import click

from doggies.commands import conversation_history
from doggies.commands.husky import journal as files
from doggies.commands.husky.event_handlers import envelope, write_jsonl_line
from doggies.services.runlog import RunLog


def run_fork_chat(
    project_dir: str, *, source: str, chat_key: str | None, backend_name: str, json_output: bool = False
) -> None:
    """``husky fork-chat`` のエントリ。分岐した会話の鍵を返す。開くのは ``husky chat --chat-key``。"""
    project = Path(os.path.abspath(project_dir))
    key = chat_key or files.new_chat_key()
    with RunLog(cwd=project, dog="husky", run_kind="fork-chat") as log:
        client = conversation_history.host_client_id(lambda m: print(m, file=sys.stderr))
        try:
            conversation_history.fork(
                log,
                project,
                dog="husky",
                key=key,
                source=source,
                backend=backend_name,
                client=client,
            )
        except (click.ClickException, OSError, ValueError, RuntimeError) as exc:
            message = exc.message if isinstance(exc, click.ClickException) else str(exc)
            if not isinstance(exc, click.ClickException):  # 分岐の手順の中の失敗は ``chat_fork_refused`` が残す
                log.event_sync("error", stage="fork-chat", kind=type(exc).__name__, reason=str(exc))
            if json_output:
                write_jsonl_line(sys.stdout, envelope("error", {"message": message}, level="error"))
            else:
                print(message, file=sys.stderr)
            raise SystemExit(1) from exc
        if json_output:
            write_jsonl_line(
                sys.stdout, envelope("chat_forked", {"chat_key": key, "source_key": source, "backend": backend_name})
            )
        else:
            print(f"会話を分岐しました。続けるには: doggies husky chat --chat-key {key} --backend {backend_name}")
