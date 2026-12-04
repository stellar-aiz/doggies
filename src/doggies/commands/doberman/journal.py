"""Doberman display journal: one immutable Markdown file per turn.

New records use turn_key filenames and session_key grouping (shown as chat_key on the wire, #3461), including partial
stopped/failed replies. Legacy successful records remain view-only, grouped by
author/provider links. Provider continuation is read exclusively from records.py.
"""

from __future__ import annotations

import getpass
import json
import sys
from datetime import datetime
from pathlib import Path

from doggies.commands.doberman import event_handlers, records
from doggies.commands.doberman.records import _open_file
from doggies.commands.doberman.chat_lock import SessionLockError, pinned_directory, validate_chat_key
import os
from doggies.services.runlog import RunLog

TURNS_RELDIR = Path(".doggies") / "chat" / "doberman" / "turns"


def current_author() -> str | None:
    """記録に残す OS ユーザー名。取れなければ ``None``。"""
    try:
        return getpass.getuser() or None
    except Exception:  # noqa: BLE001 — 環境変数も passwd も無い環境。記録自体は続ける
        return None


def write_turn(project: Path, run_id: str, fields: dict[str, object], reply: str) -> Path:
    """1 ターンを書く。同じ ``run_id`` の記録が既にあれば ``FileExistsError`` で上書きしない。

    排他作成（O_EXCL）で直接書く。OneDrive の同期フォルダではハードリンクを当てにできないため
    （ハスキーの ``publish_document`` と同じ）。
    """
    target = project / TURNS_RELDIR / f"{run_id}.md"
    record = {"run_id": run_id, **fields}
    head = "\n".join(
        ["---", *(f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in record.items()), "---", ""]
    )
    # 応答をそのまま読み戻せるよう改行を変換しない（Windows の text mode は \n を \r\n にする）。
    with pinned_directory(project, TURNS_RELDIR, create=True) as (directory, fd):
        with os.fdopen(_open_file(directory, fd, target.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "wb") as stream:
            stream.write((head + reply).encode("utf-8"))
    return target


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _validate_fields(fields: dict, path: Path) -> None:
    for key in ("run_id", "at", "prompt"):
        if not isinstance(fields.get(key), str):
            raise ValueError("invalid_field")
    if fields["run_id"] != path.stem:
        raise ValueError("run_id_mismatch")
    try:
        datetime.fromisoformat(fields["at"])
    except ValueError as exc:
        raise ValueError("invalid_timestamp") from exc
    if fields.get("session_key") is not None:
        validate_chat_key(fields["session_key"])
    for key in ("author", "session_id", "resume_session_id", "proposal_revision"):
        if fields.get(key) is not None and not isinstance(fields[key], str):
            raise ValueError("invalid_field")
    for key in ("key_context_changed", "memory_changed"):
        if fields.get(key) is not None and type(fields[key]) is not bool:
            raise ValueError("invalid_field")


def _read_turn(path: Path, project: Path) -> dict:
    if not path.resolve().is_relative_to(project.resolve()):
        raise ValueError("outside_project")
    with pinned_directory(project, TURNS_RELDIR) as (directory, fd):
        with os.fdopen(_open_file(directory, fd, path.name, os.O_RDONLY), "rb") as stream:
            raw = stream.read().decode("utf-8")
    if not raw.startswith("---\n"):
        raise ValueError("missing_frontmatter")
    head, separator, reply = raw[4:].partition("\n---\n")
    if not separator:
        raise ValueError("missing_separator")
    fields = {}
    for line in head.splitlines():
        key, colon, value = line.partition(": ")
        if not colon or key in fields:
            raise ValueError("invalid_field")
        fields[key] = json.loads(value)
    _validate_fields(fields, path)
    # 保存されたターンの項目 ``session_key`` を、wire と一覧の名前 ``chat_key`` に読み替える（#3461）。
    return (
        {
            key: fields.get(key)
            for key in (
                "run_id",
                "outcome",
                "at",
                "author",
                "session_id",
                "resume_session_id",
                "prompt",
                "key_context_changed",
                "memory_changed",
            )
        }
        | {"chat_key": fields.get("session_key"), "reply": reply}
        | ({"proposal_revision": fields["proposal_revision"]} if fields.get("proposal_revision") else {})
    )


def _group_turns(turns: list[dict]) -> list[dict]:
    """作者とセッションの鎖で集約する。欠落 ID は別会話に保つ。"""
    parents = list(range(len(turns)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    # 同じ作者だけに限定する。別端末の session ID が偶然同じでも混ぜない。
    chats: dict[tuple[str | None, str], int] = {}
    for index, turn in enumerate(turns):
        chat = turn.get("chat_key") or turn["session_id"]
        if chat:
            key = (turn["author"], chat)
            if key in chats:
                parents[find(index)] = find(chats[key])
            else:
                chats[key] = index
    for index, turn in enumerate(turns):
        resume = turn["resume_session_id"]
        if not turn.get("chat_key") and resume and turn["session_id"] and (turn["author"], resume) in chats:
            parents[find(index)] = find(chats[(turn["author"], resume)])
    grouped: dict[int, list[dict]] = {}
    for index, turn in enumerate(turns):
        grouped.setdefault(find(index), []).append(turn)
    conversations = []
    for members in grouped.values():
        members.sort(key=lambda item: (datetime.fromisoformat(item["at"]).timestamp(), item["run_id"]))
        first = members[0]
        conversations.append(
            {
                "id": first.get("chat_key") or first["run_id"],
                "chat_key": first.get("chat_key"),
                "resumable": False,
                "at": members[-1]["at"],
                "author": first["author"],
                "title": " ".join(first["prompt"].split())[:60] or "(依頼文なし)",
                "turns": members,
            }
        )
    conversations.sort(
        key=lambda item: (datetime.fromisoformat(item["at"]).timestamp(), item["turns"][-1]["run_id"]),
        reverse=True,
    )
    return conversations


def list_turns(project: Path) -> dict:
    """保存済み成功ターンを読み、破損記録は有効な会話から分離する。"""
    root = project / TURNS_RELDIR
    turns: list[dict] = []
    invalid: list[dict] = []
    if root.exists() and not root.is_dir():
        raise ValueError("journal_directory_invalid")
    for path in sorted(root.glob("*.md")):
        try:
            turns.append(_read_turn(path, project))
        except (OSError, UnicodeError, ValueError, SessionLockError) as exc:
            names = {
                "outside_project",
                "missing_frontmatter",
                "missing_separator",
                "invalid_field",
                "run_id_mismatch",
                "invalid_timestamp",
            }
            reason = str(exc) if isinstance(exc, ValueError) and str(exc) in names else type(exc).__name__
            invalid.append({"file": path.name, "reason": reason})
    conversations = _group_turns(turns)
    for conversation in conversations:
        if key := conversation.get("chat_key"):
            try:
                metadata = records.read(project, key)
                conversation["resumable"] = metadata is not None
                conversation["resume_reason"] = None if metadata else "chat_record_missing"
                conversation["backend"] = metadata["backend"] if metadata else None
                if metadata and metadata.get("title"):
                    conversation["title"] = metadata["title"]
            except (OSError, ValueError, records.JournalError, SessionLockError) as exc:
                conversation["resume_reason"] = type(exc).__name__
    return {"conversations": conversations, "invalid": invalid}


def run_list_chats(dir: str, *, json_output: bool = False) -> None:
    project = Path(dir).resolve()
    if not project.is_dir():
        raise ValueError("project_directory_missing")
    with RunLog(cwd=project, dog="doberman", run_kind="list-chats") as log:
        try:
            result = list_turns(project)
        except (OSError, ValueError) as exc:
            log.event_sync("journal_read_failed", stage="journal", reason=type(exc).__name__)
            log.mark_failed(type(exc).__name__)
            raise
        for item in result["invalid"]:
            log.event_sync("journal_unreadable", stage="journal", file=item["file"], reason=item["reason"])
        log.event_sync(
            "journal_listed",
            stage="journal",
            turns=sum(len(c["turns"]) for c in result["conversations"]),
            conversations=len(result["conversations"]),
            invalid=len(result["invalid"]),
        )
    if json_output:
        event_handlers.write_jsonl_line(sys.stdout, event_handlers.envelope("turns_listed", result))
    else:
        for conversation in result["conversations"]:
            print(f"{conversation['at']} {conversation['title']}")
