"""Delete one new-format conversation under its OS lock, with its conversation tmp.

The record itself is the deletion barrier. Partial deletion can be retried without
another receipt store; no process may resume a record marked deleting. Paths come
from the validated key and the fixed journal roots, never from a request manifest.

分岐（Issue #383、:func:`fork_chat`）も、削除と同じく会話を開く経路の外で会話を作る操作としてここに置く。
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import click

from doggies.commands import conversation_history
from doggies.commands.husky import journal as files
from doggies.commands.husky.event_handlers import envelope, write_jsonl_line
from doggies.commands.husky.journal import SESSIONS_RELDIR, TURNS_RELDIR, read_chat_record, turn_names
from doggies.commands.husky.chat_lock import (
    acquire_chat_lock,
    pinned_directory,
    validate_chat_key,
)
from doggies.commands.session_lock import PinnedTreeLinked, PinnedTreeRemoveFailed, remove_pinned_tree
from doggies.paths import long_path
from doggies.services import confinement
from doggies.services.runlog import RunLog


def _unlink(project: Path, relative: Path, name: str) -> None:
    with pinned_directory(project, relative) as (directory, fd):
        if os.name == "nt":
            # 再開の記録は 260 文字を超えうるので、拡張長の綴りで消す（#3296。指すファイルは同じ）。
            Path(long_path(directory / name)).unlink(missing_ok=True)
        else:
            try:
                os.unlink(name, dir_fd=fd)
            except FileNotFoundError:
                pass


def conversation_id(project: Path, key: str) -> str:
    """会話用フォルダを引く識別子。``chat.run_chat`` が檻へ渡すものと、消すときに引くものを 1 つにする。

    接頭辞 ``husky-session`` は変えると既存の会話の再開状態を見失うので残す（#3461）。
    """
    return f"husky-session::{project.resolve()}::{key}"


def _conversation_tmp(project: Path, key: str) -> Path | None:
    return confinement.conversation_session_tmp(conversation_id(project, key))


def _remove_tree(temporary: Path) -> None:
    # The provider derives this path from the conversation identity. Pin
    # its parent and let rmtree's fd-based walk refuse a replaced root.
    # Windows では拡張長の綴りの親から固定する。会話用フォルダには skills のコピーなどで 260 文字を超える
    # パスがよくあり、通常の綴りでは深いフォルダを固定できず（winerror 3）途中で止まる（#3364）。
    parent_root = Path(long_path(temporary.parent)) if os.name == "nt" else temporary.parent
    with pinned_directory(parent_root, Path()) as (parent, fd):
        if os.name == "nt":
            if temporary.exists():
                # Pin every descendant directory against rename and reject
                # reparse points before removal; do not traverse junctions.
                try:
                    remove_pinned_tree(parent, Path(temporary.name))
                except PinnedTreeLinked as exc:
                    raise ValueError("linked_conversation_directory") from exc
                except PinnedTreeRemoveFailed as exc:
                    raise exc.cause from exc
        else:
            try:
                shutil.rmtree(temporary.name, dir_fd=fd)
            except FileNotFoundError:
                pass


def delete_chat(project: Path, key: str) -> None:
    validate_chat_key(key)
    with acquire_chat_lock(project, key):
        record = read_chat_record(project, key)
        if record is None:
            raise ValueError("chat_record_missing")
        files.publish_document(project, SESSIONS_RELDIR, f"{key}.json", {**record, "deleting": True})
        files.diagnostic("chat_delete_started", chat_key=key)
        removed = 0
        for name in turn_names(project):
            files.validate_turn_key(Path(name).stem)
            turn = files.read_document(project, TURNS_RELDIR, name)
            if turn is not None and turn.get("session_key") == key:
                if turn.get("run_id") != Path(name).stem:
                    raise ValueError("turn_identity_mismatch")
                _unlink(project, TURNS_RELDIR, name)
                removed += 1
                files.diagnostic("chat_delete_turn", chat_key=key, turn_key=Path(name).stem)
        temporary = _conversation_tmp(project, key)
        if temporary is not None:
            _remove_tree(temporary)
            files.diagnostic("chat_delete_provider", chat_key=key)
        _unlink(project, SESSIONS_RELDIR, f"{key}.json")
        files.diagnostic("chat_delete_completed", chat_key=key, turn_count=removed)


def run_delete_chat(project_dir: str, *, chat_key: str, json_output: bool = False) -> None:
    project = Path(os.path.abspath(project_dir))
    with RunLog(cwd=project, dog="husky", run_kind="delete-chat") as log:
        try:
            delete_chat(project, chat_key)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            log.event_sync("error", stage="delete-chat", kind=type(exc).__name__, reason=str(exc))
            if json_output:
                write_jsonl_line(sys.stdout, envelope("error", {"message": str(exc)}, level="error"))
            raise SystemExit(1) from exc
        if json_output:
            write_jsonl_line(sys.stdout, envelope("chat_deleted", {"chat_key": chat_key}))
        else:
            print("会話を削除しました")


def fork_chat(log: RunLog, project: Path, source: str, key: str, *, backend: str, client_id: str | None) -> None:
    """会話 ``source`` の確定した発言をコピーして、新しい会話 ``key`` を作る（Issue #383）。

    削除と同じく会話を開く経路の外の操作。``key`` の鍵を持って記録が無いことを確かめ、コピーの間は ``source`` の
    鍵も持つ（削除・その会話の実行と重ねない）。題名は元から引き継ぎ、Provider は ``backend``、作成元はこの端末。
    """
    validate_chat_key(key)
    validate_chat_key(source)
    if source == key:
        raise ValueError("fork_into_source")
    with acquire_chat_lock(project, key):
        if read_chat_record(project, key) is not None:
            raise ValueError("chat_record_exists")
        # 記録が無くても同じ鍵のターンが残っていれば（中断した分岐の再試行など）、混ぜずに止める。消さない
        if files.turn_keys(project, key):
            raise ValueError("fork_target_has_turns")
        with acquire_chat_lock(project, source):
            conversation_history.fork(
                log,
                key=key,
                source=source,
                read_source=lambda: read_chat_record(project, source),
                load=lambda: files.history_turns(project, source),
                copy=lambda turns, written: files.copy_turns(project, key, turns, written),
                create=lambda record: files.write_chat_record(
                    project,
                    chat_key=key,
                    session_id=None,
                    title=record.get("title"),
                    backend=backend,
                    client_id=client_id,
                ),
            )


def run_fork_chat(
    project_dir: str, *, source: str, chat_key: str | None, backend_name: str, json_output: bool = False
) -> None:
    """``husky fork-chat`` のエントリ。分岐した会話の鍵を返す。開くのは ``husky chat --chat-key``。"""
    project = Path(os.path.abspath(project_dir))
    key = chat_key or files.new_chat_key()
    with RunLog(cwd=project, dog="husky", run_kind="fork-chat") as log:
        client = conversation_history.host_client_id(lambda m: print(m, file=sys.stderr))
        try:
            fork_chat(log, project, source, key, backend=backend_name, client_id=client)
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
