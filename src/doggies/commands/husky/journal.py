"""ハスキーの会話の一覧と表示用の本文。

``sessions/{session_key}.json`` が会話の記録（Provider・セッション・題名）、``history/{session_key}.jsonl`` が
その会話のターンを 1 ターン 1 行で持つ。どちらも読み書き・検証は Doberman と共有する（``conversation_history``、
Issue #384・#412）。ここは Husky の一覧と、1 会話の表示ターンに添付の有無を足す処理（``chat_turns_for``）だけを持つ。
添付は保存せず、依頼文の対象パスの欄から読むときに導く。

表示記録から継続可否を判断しない。
"""

from __future__ import annotations

from uuid import uuid4
from doggies.services.runlog import current_runlog
import re
import sys
from pathlib import Path

from doggies.commands.conversation_history import (
    HistoryError,
    history_reldir,
    read_record,
    read_turns,
    record_reldir,
)
from doggies.commands.session_lock import pinned_directory, SessionLockError, validate_session_key
from doggies.commands.husky.event_handlers import envelope, write_jsonl_line
from doggies.commands.pinned_files import JournalError

SESSIONS_RELDIR = record_reldir("husky")
HISTORY_RELDIR = history_reldir("husky")

_ATTACHMENT_RE = re.compile(r"^2_Data/ChatAttachments/([0-9a-fA-F-]{36})/([^/\\]+)$")


def diagnostic(reason: str, *, chat_key: str | None = None, **fields: object) -> None:
    """Use the existing error/resource vocabulary; never log provider tokens."""
    log = current_runlog()
    if log is not None:
        log.event_sync(
            "resource",
            stage="chat",
            level="info",
            component="chat_journal",
            reason=reason,
            chat_key=chat_key,
            **fields,
        )


def new_chat_key() -> str:
    return f"sk1-{uuid4().hex}"


def _split_attachment_block(prompt: str) -> tuple[str, list[str]]:
    """依頼文を表示文と添付パスの行（``- <path>``）に分ける。添付欄が無い・形が違えば ``(prompt, [])``。"""
    head, sep, tail = prompt.rpartition("\n\n対象パス:\n")
    if not sep:
        return prompt, []
    lines = tail.split("\n\n添付ファイルを読んでから回答してください。", 1)[0].splitlines()
    if not lines or any(not line.startswith("- ") for line in lines):
        return prompt, []
    return head, lines


def _with_attachments(project_dir: Path, turn: dict) -> dict:
    """表示ターンに、依頼文の対象パスの欄から読んだ添付（``display_prompt``・``attachments``）を足す。

    添付は Desktop が取り込んだ ``2_Data/ChatAttachments/{id}/{name}`` だけ。``missing`` はいま案件内に無いか。
    """
    head, lines = _split_attachment_block(turn["prompt"])
    root = project_dir.resolve()
    attachments = []
    for line in lines:
        rel_path = line[2:]
        if _ATTACHMENT_RE.fullmatch(rel_path):
            target = (project_dir / rel_path).resolve()
            attachments.append(
                {"rel_path": rel_path, "missing": not (target.is_relative_to(root) and target.is_file())}
            )
    return {**turn, "display_prompt": head, "attachments": attachments} if attachments else turn


def list_chats(project_dir: Path) -> list[dict]:
    """New-format records own the list; each conversation's history supplies start time and turn count only.

    A broken record or history stays visible with an error, never becomes a new conversation.
    Turn bodies are not returned here; ``chat_turns_for`` returns them per conversation (#173).
    """
    try:
        with pinned_directory(project_dir, SESSIONS_RELDIR) as (directory, _fd):
            keys = sorted(path.stem for path in directory.glob("sk1-*.json"))
    except FileNotFoundError:
        return []
    rows = []
    for key in keys:
        try:
            validate_session_key(key)
        except SessionLockError:
            diagnostic("chat_record_invalid_name", filename=key)
            continue
        try:
            record = read_record(project_dir, "husky", key)
            if record is None:
                continue
            error = "chat_deleting" if record.get("deleting") else None
        except (OSError, ValueError, RuntimeError) as exc:
            record, error = {}, "chat_record_unreadable"
            diagnostic(error, chat_key=key, error_type=type(exc).__name__)
        # stellar:debt(perf) 一覧のたびに全会話の履歴を全文読む（索引なし、#384）。upgrade: 行数と先頭だけ読む
        try:
            turns, _torn = read_turns(project_dir, "husky", key)
        except HistoryError:
            turns, error = [], error or "chat_history_unreadable"
            diagnostic("history_unreadable", chat_key=key)
        rows.append(
            {
                "chat_key": key,
                "title": record.get("title"),
                "backend": record.get("backend"),
                # 読める記録なら続きを送れる。セッションが無くても発言履歴から再構築する（#375）。
                # この端末・接続先で元のまま続けられるかは、開いたときに chat が判定する（Issue #383）。
                "resumable": error is None,
                # 発言の無い会話は開始日時を持たない（記録に更新日時を書かない、Issue #412）
                "started_at": turns[0]["at"] if turns else "",
                "error": error,
                "turn_count": len(turns),
            }
        )
    return sorted(rows, key=lambda row: (row["started_at"], row["chat_key"]))


def chat_turns_for(project_dir: Path, chat_key: str) -> list[dict]:
    """1 会話の表示ターン（保存した順）と添付の有無。会話の記録が無ければ（削除済み）例外。

    記録が壊れていても表示ターンは返す（続けられないことは一覧の ``error`` が示す）。履歴が壊れていれば例外。
    """
    try:
        exists = read_record(project_dir, "husky", chat_key) is not None
    except SessionLockError:
        raise
    except (OSError, ValueError, RuntimeError):
        exists = True
    if not exists:
        raise JournalError("chat_record_missing")
    return [_with_attachments(project_dir, turn) for turn in read_turns(project_dir, "husky", chat_key)[0]]


# 題名の無い現行の会話の表示名。本文から題名を導かない（#174）。desktop の restoreChat と同じ語。
UNTITLED_CHAT = "無題の会話"


def run_list_chats(project_dir: str, *, json_output: bool = False) -> None:
    """このプロジェクトの会話を開始の古い順で列挙する（#1954）。本文は含めない（#173）。

    desktop がプロジェクトを開いた時に spawn し、過去のチャットをスレッド一覧へ復元する
    ための経路。``.doggies/chat/`` を read-only に保つ不変則（``chat-journal.ts``）のため、
    新形式の会話記録と索引の読み書きは CLI 側が担う。
    """
    abs_dir = Path(project_dir).resolve()
    from doggies.services.runlog import RunLog

    with RunLog(cwd=abs_dir, dog="husky", run_kind="list-chats"):
        chats = list_chats(abs_dir)

    if json_output:
        write_jsonl_line(sys.stdout, envelope("chats_listed", {"chats": chats}))
        return

    if not chats:
        print("会話の記録はありません")
        return
    for s in chats:
        # 題名の無い会話は本文から題名を作らない（#174）。読めない記録は会話キーで区別する。
        label = s.get("title") or (s["chat_key"] if s.get("error") else UNTITLED_CHAT)
        print(f"{s['started_at']}  {s['turn_count']} turns  {label}")


def run_chat_turns(project_dir: str, *, chat_key: str, json_output: bool = False) -> None:
    """1 会話の表示ターンを返す（#173）。desktop が会話を選んだときに spawn する。"""
    abs_dir = Path(project_dir).resolve()
    from doggies.services.runlog import RunLog

    with RunLog(cwd=abs_dir, dog="husky", run_kind="chat-turns") as log:
        try:
            turns = chat_turns_for(abs_dir, chat_key)
        except (OSError, ValueError, RuntimeError) as exc:
            log.event_sync("error", stage="chat-turns", kind=type(exc).__name__, reason=str(exc))
            if json_output:
                write_jsonl_line(sys.stdout, envelope("error", {"message": str(exc)}, level="error"))
            raise SystemExit(1) from exc

    if json_output:
        write_jsonl_line(sys.stdout, envelope("chat_turns_listed", {"chat_key": chat_key, "turns": turns}))
        return
    for turn in turns:
        print(f"{turn['at']}  {turn.get('display_prompt') or turn['prompt']}")
