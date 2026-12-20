"""Delete only one closed conversation's display and continuation records.

The same OS lock as the chat process prevents deleting a running conversation. Remove
metadata last, so partial failures can be retried. Business files, minutes ledger,
RunLog and persistent lock entries are never deletion targets.

分岐（Issue #383、:func:`fork`）も、削除と同じく会話を開く経路の外で会話を作る操作としてここに置く。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from uuid import uuid4

import click

from doggies.commands import conversation_history
from doggies.commands.doberman import context_proposals, event_handlers, journal, records
from doggies.commands.doberman.chat_lock import acquire_chat_lock, pinned_directory, validate_chat_key
from doggies.services.runlog import RunLog


def _unlink(project: Path, relative: Path, name: str) -> None:
    try:
        with pinned_directory(project, relative) as (directory, fd):
            opened = records._open_file(directory, fd, name, os.O_RDONLY)
            os.close(opened)
            if os.name == "nt":
                os.unlink(directory / name)
            else:
                os.unlink(name, dir_fd=fd)
    except FileNotFoundError:
        pass


def delete(project: Path, key: str) -> int:
    validate_chat_key(key)
    with acquire_chat_lock(project, key):
        # Read all candidates safely before changing anything. Invalid unrelated
        # records remain untouched, rather than broad directory deletion.
        turns = journal.turns_of(project, key)
        for turn in turns:
            _unlink(project, journal.TURNS_RELDIR, f"{turn['run_id']}.md")
        _unlink(project, records.SESSIONS_RELDIR, f"{key}.json")
        context_proposals.forget_chat(project, key)
        return len(turns)


def run_delete(dir: str, chat_key: str, *, json_output: bool) -> None:
    project = Path(dir).resolve()
    if not project.is_dir():
        raise ValueError("project_directory_missing")
    with RunLog(cwd=project, dog="doberman", run_kind="delete-chat") as log:
        try:
            count = delete(project, chat_key)
        except Exception as exc:
            log.event_sync("conversation_delete_failed", stage="journal", reason=type(exc).__name__)
            log.mark_failed(type(exc).__name__)
            raise
        log.event_sync("conversation_deleted", stage="journal", turns=count)
    if json_output:
        event_handlers.write_jsonl_line(
            sys.stdout, event_handlers.envelope("conversation_deleted", {"chat_key": chat_key})
        )


def fork(log: RunLog, project: Path, source: str, key: str, *, backend: str, client_id: str | None) -> None:
    """会話 ``source`` の確定した発言をコピーして、新しい会話 ``key`` を作る（Issue #383）。

    削除と同じく会話を開く経路の外の操作。``key`` の鍵を持って記録が無いことを確かめ、コピーの間は ``source`` の
    鍵も持つ（削除・その会話の実行と重ねない）。題名は元から引き継ぎ、Provider は ``backend``、作成元はこの端末。
    """
    validate_chat_key(key)
    validate_chat_key(source)
    if source == key:
        raise ValueError("fork_into_source")
    with acquire_chat_lock(project, key):
        if records.read(project, key) is not None:
            raise ValueError("chat_record_exists")
        # 記録が無くても同じ鍵のターンが残っていれば（中断した分岐の再試行など）、混ぜずに止める。消さない
        if journal.turns_of(project, key):
            raise ValueError("fork_target_has_turns")
        with acquire_chat_lock(project, source):
            conversation_history.fork(
                log,
                key=key,
                source=source,
                read_source=lambda: records.read(project, source),
                load=lambda: journal.history_turns(project, source),
                copy=lambda turns, written: journal.copy_turns(project, key, turns, written),
                create=lambda record: records.write(
                    project,
                    {
                        "version": 1,
                        "session_key": key,
                        "backend": backend,
                        "session_id": None,
                        "title": record.get("title"),
                        "sent": False,
                        **({"client_id": client_id} if client_id is not None else {}),
                    },
                    exclusive=True,
                ),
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
            fork(log, project, source, key, backend=backend_name, client_id=client)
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
