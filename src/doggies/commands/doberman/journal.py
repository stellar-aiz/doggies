"""Doberman display journal: one immutable Markdown file per turn.

Records use turn_key filenames and session_key grouping (shown as chat_key on the wire, #3461), including partial
stopped/failed replies. Legacy records without session_key are neither listed nor resumed (#180); their files stay
untouched and the count of skipped turns is logged. Provider continuation is read exclusively from records.py.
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


# 会話の題名の上限と、題名の無い会話の表示名。Husky と同じ規則（#174）を Doberman に持つ（#180。犬間 import はしない）。
CHAT_TITLE_MAX = 120
UNTITLED_CHAT = "無題の会話"
_ATTACHMENT_MARKER = "\n\n対象パス:\n"
_ATTACHMENT_INSTRUCTION = "\n\n添付ファイルを読んでから回答してください。"


def chat_title_from_prompt(prompt: str) -> str:
    """依頼の表示文（添付用の内部指示を除いた部分）から会話の題名を決める（#180）。

    添付欄の判定は desktop の ``splitAttachmentPrompt`` と同じにし、画面の依頼文と題名をずらさない。
    添付だけの依頼は desktop が定型の依頼文を補うので、それがそのまま題名になる。
    """
    head, marker, tail = prompt.rpartition(_ATTACHMENT_MARKER)
    if marker:
        lines = tail.split(_ATTACHMENT_INSTRUCTION, 1)[0].split("\n")
        if all(line.startswith("- ") for line in lines):
            prompt = head
    text = " ".join(prompt.split())
    return text[:CHAT_TITLE_MAX] + "…" if len(text) > CHAT_TITLE_MAX else text


def _group_turns(turns: list[dict]) -> list[dict]:
    """会話の鍵（chat_key）だけで集約する。旧形式の結合（作者・provider ID の鎖）は持たない（#180）。"""
    grouped: dict[str, list[dict]] = {}
    for turn in turns:
        grouped.setdefault(turn["chat_key"], []).append(turn)
    conversations = []
    for key, members in grouped.items():
        members.sort(key=lambda item: (datetime.fromisoformat(item["at"]).timestamp(), item["run_id"]))
        conversations.append(
            {
                "id": key,
                "chat_key": key,
                "resumable": False,
                "at": members[-1]["at"],
                "author": members[0]["author"],
                "title": UNTITLED_CHAT,
                "turns": members,
            }
        )
    conversations.sort(
        key=lambda item: (datetime.fromisoformat(item["at"]).timestamp(), item["turns"][-1]["run_id"]),
        reverse=True,
    )
    return conversations


def list_turns(project: Path) -> dict:
    """保存済みターンを読み、破損記録は有効な会話から分離する。旧形式（chat_key 無し）は数えて外す（#180）。"""
    root = project / TURNS_RELDIR
    turns: list[dict] = []
    invalid: list[dict] = []
    legacy = 0
    if root.exists() and not root.is_dir():
        raise ValueError("journal_directory_invalid")
    for path in sorted(root.glob("*.md")):
        try:
            turn = _read_turn(path, project)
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
            continue
        if turn["chat_key"]:
            turns.append(turn)
        else:
            legacy += 1
    conversations = _group_turns(turns)
    for conversation in conversations:
        try:
            metadata = records.read(project, conversation["chat_key"])
            conversation["resumable"] = metadata is not None
            conversation["resume_reason"] = None if metadata else "chat_record_missing"
            conversation["backend"] = metadata["backend"] if metadata else None
            if metadata and metadata.get("title"):
                conversation["title"] = metadata["title"]
        except (OSError, ValueError, records.JournalError, SessionLockError) as exc:
            conversation["resume_reason"] = type(exc).__name__
    return {"conversations": conversations, "invalid": invalid, "legacy_skipped": legacy}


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
            legacy_skipped=result["legacy_skipped"],
        )
    if json_output:
        event_handlers.write_jsonl_line(sys.stdout, event_handlers.envelope("turns_listed", result))
    else:
        for conversation in result["conversations"]:
            print(f"{conversation['at']} {conversation['title']}")
