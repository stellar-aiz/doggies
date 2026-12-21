"""Doberman display journal: one JSONL file per conversation, one line per settled turn (Issue #384).

``history/{chat_key}.jsonl`` holds the conversation's turns in the order they were saved, including partial
stopped/failed replies. Saving only appends a line; the conversation lock means one process writes it. A trailing
fragment without a newline (an interrupted write) is left out when reading and blocks appending; a newline-terminated
invalid line makes only that conversation unreadable. The old per-turn files (``turns/``) and ``index.json`` are not
read. Provider continuation is read exclusively from the conversation record (``conversation_history.read_record``).

The list and the turns of one conversation are separate reads (#183). The list reads each conversation's history for
its count and times and does not return bodies.
"""

from __future__ import annotations

import getpass
import re
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from doggies.commands import pinned_files
from doggies.commands.conversation_history import (
    HISTORY_UNREADABLE,
    HistoryError,
    SourceTurn,
    append_line,
    encode_line,
    parse_lines,
    read_record,
)
from doggies.commands.doberman import event_handlers, records
from doggies.commands.pinned_files import open_file
from doggies.commands.session_lock import pinned_directory, SessionLockError, validate_session_key
import os
from doggies.services.runlog import RunLog

CHAT_RELDIR = Path(".doggies") / "chat" / "doberman"
HISTORY_RELDIR = CHAT_RELDIR / "history"
# 会話の履歴のファイル名（Doberman と、Husky の履歴を読む索引候補で同じ形）
HISTORY_NAME = re.compile(r"sk1-[0-9a-f]{32}\.jsonl")


def current_author() -> str | None:
    """記録に残す OS ユーザー名。取れなければ ``None``。"""
    try:
        return getpass.getuser() or None
    except Exception:  # noqa: BLE001 — 環境変数も passwd も無い環境。記録自体は続ける
        return None


def check_history_name(name: str) -> None:
    if not HISTORY_NAME.fullmatch(name):
        raise records.JournalError("invalid_filename")


def history_name(key: str) -> str:
    return f"{validate_session_key(key)}.jsonl"


def write_turn(project: Path, run_id: str, fields: dict[str, object], reply: str) -> Path:
    """1 ターンを会話 ``fields["session_key"]`` の履歴の末尾へ 1 行で足す（Issue #384）。

    前の行は読み書きしない（末尾が改行で終わっているかだけを確かめる）。会話の鍵は行に書かずファイル名で持つ。
    """
    name = history_name(str(fields["session_key"]))
    value = {"run_id": run_id, **{k: v for k, v in fields.items() if k != "session_key"}, "reply": reply}
    with pinned_directory(project, HISTORY_RELDIR, create=True) as (directory, dir_fd):
        fd = open_file(directory, dir_fd, name, os.O_RDWR | os.O_CREAT, check=check_history_name)
        try:
            append_line(fd, value)
        finally:
            os.close(fd)
    return project / HISTORY_RELDIR / name


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _validate(fields: dict) -> None:
    for key in ("run_id", "at", "prompt", "reply"):
        if not isinstance(fields.get(key), str):
            raise ValueError("invalid_field")
    try:
        datetime.fromisoformat(fields["at"])
    except ValueError as exc:
        raise ValueError("invalid_timestamp") from exc
    for key in ("author", "session_id", "resume_session_id", "proposal_revision", "outcome"):
        if fields.get(key) is not None and not isinstance(fields[key], str):
            raise ValueError("invalid_field")
    for key in ("key_context_changed", "memory_changed"):
        if fields.get(key) is not None and type(fields[key]) is not bool:
            raise ValueError("invalid_field")


_FIELDS = ("run_id", "outcome", "at", "author", "session_id", "resume_session_id", "prompt", "reply")


def read_history(project: Path, key: str) -> tuple[list[dict], bool]:
    """会話のターン（保存した順）と、末尾の断片を除いたか。履歴が無ければ空。

    改行済みの行が読めなければ ``history_unreadable`` の :class:`HistoryError`（この会話だけ）。
    """
    name = history_name(key)
    try:
        with pinned_directory(project, HISTORY_RELDIR) as (directory, fd):
            data = pinned_files.read_optional(directory, fd, name, check=check_history_name)
    except FileNotFoundError:
        data = None
    if data is None:
        return [], False
    try:
        rows, torn = parse_lines(data)
        for row in rows:
            _validate(row)
    except (UnicodeError, ValueError) as exc:
        raise HistoryError(HISTORY_UNREADABLE) from exc
    # wire と一覧の名前 ``chat_key`` は、ファイル名の会話の鍵（#3461）。
    turns = [
        {k: row.get(k) for k in _FIELDS}
        | {"key_context_changed": row.get("key_context_changed"), "memory_changed": row.get("memory_changed")}
        | {"chat_key": key}
        | ({"proposal_revision": row["proposal_revision"]} if row.get("proposal_revision") else {})
        for row in rows
    ]
    return turns, torn


# 題名の無い会話の一覧での表示名（Husky と同じ語。#180）。
UNTITLED_CHAT = "無題の会話"


def turns_of(project: Path, key: str) -> list[dict]:
    """1 会話のターン（保存した順）。末尾の断片は除く。"""
    return read_history(project, key)[0]


def has_history(project: Path, key: str) -> bool:
    return (project / HISTORY_RELDIR / history_name(key)).exists()


def history(project: Path, key: str) -> tuple[frozenset[str], tuple[SourceTurn, ...], bool]:
    """その会話の保存済みのターン（成否を問わない）、確定したターン（保存した順。Issue #371）、末尾の断片の有無。

    失敗したターンは除き、停止したターンは途中の応答として渡す。
    """
    turns, torn = read_history(project, key)
    settled = tuple(
        SourceTurn(key=t["run_id"], prompt=t["prompt"], reply=t["reply"], stopped=t["outcome"] == "stopped", at=t["at"])
        for t in turns
        if t["outcome"] in ("completed", "stopped")
    )
    return frozenset(t["run_id"] for t in turns), settled, torn


def copy_turns(project: Path, key: str, turns: tuple[SourceTurn, ...], written: list[Path]) -> None:
    """分岐（Issue #383）: 別の会話の確定したターンを、新しい鍵で会話 ``key`` の履歴として書く。

    元の時刻と並びを保つ。Provider の識別子は持ち込まない。履歴のファイルを排他作成したら ``written`` に足し、
    全行を 1 度に書く（途中で失敗したら呼び手が消す）。
    """
    name = history_name(key)
    data = b"".join(
        encode_line(
            {
                "run_id": f"tk1-{uuid4().hex}",
                "at": turn.at,
                "prompt": turn.prompt,
                "session_id": None,
                "resume_session_id": None,
                "outcome": "stopped" if turn.stopped else "completed",
                "reply": turn.reply,
            }
        )
        for turn in turns
    )
    with pinned_directory(project, HISTORY_RELDIR, create=True) as (directory, dir_fd):
        fd = open_file(directory, dir_fd, name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, check=check_history_name)
        written.append(project / HISTORY_RELDIR / name)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)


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
            turns = turns_of(project, key)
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
            "author": first["author"],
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
    turns, torn = read_history(project, key)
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
