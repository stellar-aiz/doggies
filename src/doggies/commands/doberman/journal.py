"""Doberman の会話の一覧と 1 会話の本文（#183）。

会話の履歴（``history/{chat_key}.jsonl``、1 会話 1 JSONL）と会話の記録の読み書き・検証は Husky と共有する
（``conversation_history``、Issue #384・#412）。一覧は会話ごとに履歴を読んで件数と時刻を出し、本文は返さない。
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from doggies.commands.conversation_history import (
    HISTORY_NAME,
    HistoryError,
    history_reldir,
    read_record,
    read_turns,
)
from doggies.commands.doberman import event_handlers, records
from doggies.commands.session_lock import pinned_directory, SessionLockError
from doggies.services.runlog import RunLog

HISTORY_RELDIR = history_reldir("doberman")


# 題名の無い会話の一覧での表示名（Husky と同じ語。#180）。
UNTITLED_CHAT = "無題の会話"


def _history_names(project: Path) -> list[str]:
    try:
        with pinned_directory(project, HISTORY_RELDIR) as (directory, _fd):
            return sorted(path.name for path in directory.glob("sk1-*.jsonl") if HISTORY_NAME.fullmatch(path.name))
    except FileNotFoundError:
        return []


def list_chats(project: Path) -> dict:
    """会話の一覧（本文を含まない、#183）。会話は履歴から作り、題名・再開可否は会話の記録で確かめる。

    ``started_at`` は先頭ターンの記録日時（応答の保存時刻）、``at`` は最終ターンの記録日時。並びは ``at`` の新しい順。
    再開情報が欠けた・読めない会話も理由つきで残す。履歴が読めない会話は ``invalid`` に名前で出して外す。
    """
    conversations = []
    invalid = []
    # stellar:debt(perf) 一覧のたびに全会話の履歴を全文読む（索引なし、#384）。upgrade: 行数と先頭・末尾だけ読む
    for name in _history_names(project):
        key = name.removesuffix(".jsonl")
        try:
            turns = read_turns(project, "doberman", key)[0]
        except (OSError, ValueError, records.JournalError, SessionLockError) as exc:
            reason = exc.reason if isinstance(exc, HistoryError) else type(exc).__name__
            invalid.append({"file": name, "reason": reason})
            continue
        if not turns:
            continue
        first, last = turns[0], turns[-1]
        conversation = {
            "id": key,
            "chat_key": key,
            "resumable": False,
            "resume_reason": None,
            "backend": None,
            "started_at": first["at"],
            "at": last["at"],
            "title": UNTITLED_CHAT,
            "turn_count": len(turns),
            "last_run_id": last["run_id"],
        }
        # stellar:debt(perf) 題名・再開可否のため一覧のたびに会話の記録を 1 件ずつ読む。upgrade: 記録の更新時刻で持つ
        try:
            metadata = read_record(project, "doberman", key)
            conversation["resumable"] = metadata is not None
            conversation["resume_reason"] = None if metadata else "chat_record_missing"
            conversation["backend"] = metadata["backend"] if metadata else None
            if metadata and metadata.get("title"):
                conversation["title"] = metadata["title"]
        except (OSError, ValueError, records.JournalError, SessionLockError) as exc:
            conversation["resume_reason"] = type(exc).__name__
        conversations.append(conversation)
    conversations.sort(key=lambda c: (datetime.fromisoformat(c["at"]).timestamp(), c["last_run_id"]), reverse=True)
    return {"conversations": conversations, "invalid": invalid}


def chat_turns(project: Path, key: str) -> dict:
    """1 会話の保存済みターン（保存した順、#183）。他の会話の本文は読まない。

    ``complete`` は、末尾の断片が無く、この会話のターンを欠けなく返せたか。断片があれば偽にし、読めた本文は返す
    （Desktop は続きを送らせない）。改行済みの行が読めなければ例外（その会話だけ読めない）。
    """
    turns, torn = read_turns(project, "doberman", key)
    return {"chat_key": key, "turns": turns, "complete": not torn}


_FAILURES = (OSError, ValueError, SessionLockError, records.JournalError)


def _run_read(
    dir: str, run_kind: str, read: Callable[[Path], dict], summary: Callable[[dict], tuple[str, dict]]
) -> dict:
    """一覧・本文の読み取りを 1 つの RunLog に残す。読めない会話の履歴は共通の語彙で出す（#183）。"""
    project = Path(dir).resolve()
    if not project.is_dir():
        raise ValueError("project_directory_missing")
    with RunLog(cwd=project, dog="doberman", run_kind=run_kind) as log:
        try:
            result = read(project)
        except _FAILURES as exc:
            reason = exc.reason if isinstance(exc, HistoryError) else type(exc).__name__
            log.event_sync("journal_read_failed", stage="journal", reason=reason)
            log.mark_failed(type(exc).__name__)
            raise
        for item in result.get("invalid", ()):
            log.event_sync("journal_unreadable", stage="journal", file=item["file"], reason=item["reason"])
        event, fields = summary(result)
        log.event_sync(event, stage="journal", **fields)
    return result


def run_list_chats(dir: str, *, json_output: bool = False) -> None:
    result = _run_read(
        dir,
        "list-chats",
        list_chats,
        lambda result: (
            "journal_listed",
            {
                "turns": sum(c["turn_count"] for c in result["conversations"]),
                "conversations": len(result["conversations"]),
                "invalid": len(result["invalid"]),
            },
        ),
    )
    if json_output:
        event_handlers.write_jsonl_line(sys.stdout, event_handlers.envelope("turns_listed", result))
    else:
        for conversation in result["conversations"]:
            print(f"{conversation['at']} {conversation['title']}")


def run_chat_turns(dir: str, *, chat_key: str, json_output: bool = False) -> None:
    result = _run_read(
        dir,
        "chat-turns",
        lambda project: chat_turns(project, chat_key),
        lambda result: (
            "chat_turns_read",
            {
                "turns": len(result["turns"]),
                "complete": result["complete"],
            },
        ),
    )
    if json_output:
        event_handlers.write_jsonl_line(sys.stdout, event_handlers.envelope("saved_turns_listed", result))
    else:
        for turn in result["turns"]:
            print(f"{turn['at']} {turn['run_id']}")
