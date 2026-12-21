"""保存済みの会話の一覧・本文・削除（両犬共通、Issue #412）。

会話は「発言の履歴がある会話」で、一覧は履歴（``conversation_history.history_keys``）から作る。発言の無い会話は
出さず、最後の発言の日時（``updated_at``）の新しい順に並べる。題名と Provider は会話の記録から読む。続けられるかは
一覧では判定しない（会話を開いたときに chat が判定する）。1 つの会話の履歴や記録が読めなければ、その会話だけを
``error`` に理由の名前を入れて出し、ほかの会話の一覧は止めない。新しい索引やキャッシュは持たない。

本文は 1 会話の履歴の行を保存した順に返す。返すのは共通の項目と、その犬が書く項目（``TURN_EXTRAS``）だけ。
末尾に改行の無い断片（書き込みの中断）があれば ``complete`` を偽にし、読めた行は返す（続きは chat が止める）。

削除は利用者が会話を明示的に消す操作。会話の鍵のロックを持って行い、実行中の会話は消さない（ロックを取れない）。
消すのは、その会話用フォルダ（Provider の再開データを含む、全パスの形）、履歴、記録の順で、途中で止まっても
同じ操作でやり直せる。成果物・共有ファイル・他の会話（分岐元・分岐先を含む）・RunLog・ロックのファイルは消さない。
犬が自分の業務の記録から会話を外す処理（Doberman の整理の会話）は、各犬の削除の入口が続けて行う。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import click

from doggies.commands import conversation_folders, pinned_files
from doggies.commands.conversation_history import (
    HISTORY_UNREADABLE,
    TURN_FIELDS,
    check_history_name,
    history_keys,
    history_name,
    history_reldir,
    read_record,
    read_turns,
    record_reldir,
)
from doggies.commands.jsonl_wire import write_utf8_line
from doggies.commands.session_lock import (
    PinnedTreeLinked,
    PinnedTreeRemoveFailed,
    acquire_session_lock,
    pinned_directory,
    remove_pinned_tree,
    validate_session_key,
)
from doggies.paths import long_path
from doggies.services.jsonl_envelope import envelope
from doggies.services.runlog import RunLog, current_runlog

# 犬が履歴の行に足し、本文で返す項目。ほかの項目（以前の版が書いた記録者など）は返さない。
TURN_EXTRAS = {"husky": ("stop_reason",), "doberman": ("key_context_changed", "memory_changed")}

# wire のイベント（Desktop が読む）。RunLog にも同じ名前で残す。
CHATS_LISTED = "chats_listed"
CHAT_TURNS_LISTED = "chat_turns_listed"
CHAT_DELETED = "chat_deleted"

_FAILURES = (OSError, ValueError, RuntimeError)


def _reason(exc: BaseException) -> str:
    return getattr(exc, "reason", None) or type(exc).__name__


def summary(project: Path, dog: str, key: str) -> dict | None:
    """1 会話の一覧の 1 行。発言が無ければ ``None``。読めなければ ``error`` に理由の名前を入れる。

    一覧と、Doberman の容量の整理（会話用フォルダの規則）が同じこの行を読む。読めない理由は、いま動いている
    RunLog に ``chat_unreadable`` で残す。
    """
    chat: dict = dict.fromkeys(("title", "backend", "updated_at", "last_run_id", "error"), None) | {"chat_key": key}
    try:
        turns = read_turns(project, dog, key)[0]
        if not turns:
            return None
        chat["updated_at"], chat["last_run_id"] = turns[-1]["at"], turns[-1]["run_id"]
        record = read_record(project, dog, key) or {}
        chat["title"], chat["backend"] = record.get("title"), record.get("backend")
    except _FAILURES as exc:
        # 日時が取れていれば履歴は読めていて、読めなかったのは記録
        chat["error"] = HISTORY_UNREADABLE if chat["updated_at"] is None else "chat_record_unreadable"
        log = current_runlog()
        if log is not None:
            log.event_sync(
                "chat_unreadable",
                stage=log.run_kind,
                level="warning",
                dog=dog,
                chat_key=key,
                reason=chat["error"],
                kind=type(exc).__name__,
            )
    return chat


def list_chats(log: RunLog, project: Path, dog: str) -> list[dict]:
    """発言のある会話（最後の発言の新しい順。読めない会話は最後）。本文は含めない。"""
    # stellar:debt(perf) 一覧のたびに全会話の履歴を全文読む（索引なし、#384）。upgrade: 末尾だけ読む
    chats = [chat for key in history_keys(project, dog) if (chat := summary(project, dog, key)) is not None]
    # 読めない会話（日時なし）は最後。日時はタイムゾーンの有無が混ざっても比べられるよう時刻の数値で比べる
    chats.sort(
        key=lambda c: datetime.fromisoformat(c["updated_at"]).timestamp() if c["updated_at"] else -1.0, reverse=True
    )
    log.event_sync(
        CHATS_LISTED,
        stage="list-chats",
        conversations=len(chats),
        unreadable=sum(1 for c in chats if c["error"]),
    )
    return chats


def chat_turns(log: RunLog, project: Path, dog: str, key: str) -> dict:
    """1 会話の保存済みターン（保存した順）と、末尾の断片が無く欠けなく返せたか。"""
    rows, torn = read_turns(project, dog, key)
    shown = TURN_FIELDS + TURN_EXTRAS[dog]
    turns = [{field: row[field] for field in shown if field in row} for row in rows]
    log.event_sync("chat_turns_read", stage="chat-turns", chat_key=key, turns=len(turns), complete=not torn)
    return {"chat_key": key, "turns": turns, "complete": not torn}


def _remove_tree(folder: Path) -> None:
    # 会話用フォルダは会話の識別子から引いたもの。親を固定し、置き換えられた中身をたどらずに消す。
    # Windows では拡張長の綴りの親から固定する（skills のコピーなどで 260 文字を超えるパスがある、#3364）。
    parent_root = Path(long_path(folder.parent)) if os.name == "nt" else folder.parent
    with pinned_directory(parent_root, Path()) as (parent, fd):
        if os.name == "nt":
            if folder.exists():
                try:
                    remove_pinned_tree(parent, Path(folder.name))
                except PinnedTreeLinked as exc:
                    raise ValueError("linked_conversation_directory") from exc
                except PinnedTreeRemoveFailed as exc:
                    raise exc.cause from exc
        else:
            try:
                shutil.rmtree(folder.name, dir_fd=fd)
            except FileNotFoundError:
                pass


def _unlink(project: Path, relative: Path, name: str, check) -> None:
    try:
        with pinned_directory(project, relative) as (directory, fd):
            check(name)
            pinned_files.unlink(directory, fd, name)
    except FileNotFoundError:
        pass


def delete_chat(log: RunLog, project: Path, dog: str, key: str) -> None:
    """会話を消す。実行中なら ``SessionBusy``。消し終えた会話をもう一度消しても失敗しない。"""
    validate_session_key(key)
    with acquire_session_lock(project, key, dog=dog):
        forms = []
        for form in conversation_folders.project_forms(project):
            # 引くと無ければ作られるので、そのまま消す
            folder = conversation_folders.conversation_folder(dog, project, key, form)
            if folder is not None:
                _remove_tree(folder)
                forms.append(form)
        _unlink(project, history_reldir(dog), history_name(key), check_history_name)
        _unlink(project, record_reldir(dog), f"{key}.json", pinned_files.check_name)
    log.event_sync(CHAT_DELETED, stage="delete-chat", chat_key=key, folders=forms)


@contextmanager
def command(dir: str, dog: str, run_kind: str) -> Iterator[tuple[Path, RunLog]]:
    """一覧・本文・削除の 1 回の実行（1 RunLog）。失敗は理由の名前を残し、wire の ``error`` で返す。"""
    project = Path(dir).resolve()
    if not project.is_dir():
        raise click.ClickException(f"案件のフォルダがありません: {dir}")
    with RunLog(cwd=project, dog=dog, run_kind=run_kind) as log:
        try:
            yield project, log
        except _FAILURES as exc:
            log.event_sync("error", stage=run_kind, level="error", kind=type(exc).__name__, reason=_reason(exc))
            log.mark_failed(_reason(exc))
            raise click.ClickException(str(exc)) from exc


def emit(event: str, payload: dict) -> None:
    write_utf8_line(sys.stdout, json.dumps(envelope(event, payload), ensure_ascii=False))


def run_list_chats(dir: str, dog: str, *, json_output: bool) -> None:
    with command(dir, dog, "list-chats") as (project, log):
        chats = list_chats(log, project, dog)
    if json_output:
        emit(CHATS_LISTED, {"chats": chats})
        return
    if not chats:
        print("会話の記録はありません")
    for chat in chats:
        print(f"{chat['updated_at'] or '-'}  {chat['title'] or chat['error'] or '無題の会話'}  {chat['chat_key']}")


def print_turns(result: dict, *, json_output: bool) -> None:
    if json_output:
        emit(CHAT_TURNS_LISTED, result)
        return
    for turn in result["turns"]:
        print(f"{turn['at']}  {turn['prompt']}")
    if not result["complete"]:
        print("履歴の末尾が途中で切れています。")


def run_chat_turns(dir: str, dog: str, *, chat_key: str, json_output: bool) -> None:
    with command(dir, dog, "chat-turns") as (project, log):
        result = chat_turns(log, project, dog, chat_key)
    print_turns(result, json_output=json_output)


def print_deleted(chat_key: str, *, json_output: bool) -> None:
    if json_output:
        emit(CHAT_DELETED, {"chat_key": chat_key})
    else:
        print("会話を削除しました")


def run_delete_chat(dir: str, dog: str, *, chat_key: str, json_output: bool) -> None:
    with command(dir, dog, "delete-chat") as (project, log):
        delete_chat(log, project, dog, chat_key)
    print_deleted(chat_key, json_output=json_output)
