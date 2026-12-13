"""Doberman display journal: one immutable Markdown file per turn.

Records use turn_key filenames and session_key grouping (shown as chat_key on the wire, #3461), including partial
stopped/failed replies. Legacy records without session_key are neither listed nor resumed (#180); their files stay
untouched and the count of skipped turns is logged. Provider continuation is read exclusively from records.py.

The list and the turns of one conversation are separate reads (#183). ``index.json`` maps each turn file name to its
conversation key, recorded time and author only (no prompt or reply). It is rebuilt from the turn files whenever it is
missing or invalid and is otherwise updated by the difference of file names; turn files are never rewritten (O_EXCL),
so a known name keeps its entry. Unreadable turns are not indexed and are retried on every read. Deletion does not
trust the index and reads every turn file (``list_turns``).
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

CHAT_RELDIR = Path(".doggies") / "chat" / "doberman"
TURNS_RELDIR = CHAT_RELDIR / "turns"
INDEX_NAME = "index.json"
INDEX_VERSION = 1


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


# 題名の無い会話の一覧での表示名（Husky と同じ語。#180）。
UNTITLED_CHAT = "無題の会話"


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


_READ_ERRORS = {
    "outside_project",
    "missing_frontmatter",
    "missing_separator",
    "invalid_field",
    "run_id_mismatch",
    "invalid_timestamp",
}


def _try_read(path: Path, project: Path, invalid: list[dict]) -> dict | None:
    try:
        return _read_turn(path, project)
    except (OSError, UnicodeError, ValueError, SessionLockError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) and str(exc) in _READ_ERRORS else type(exc).__name__
        invalid.append({"file": path.name, "reason": reason})
        return None


def _turn_paths(project: Path) -> list[Path]:
    root = project / TURNS_RELDIR
    if root.exists() and not root.is_dir():
        raise ValueError("journal_directory_invalid")
    return sorted(root.glob("*.md"))


def list_turns(project: Path) -> dict:
    """全ターンを原本から読む。削除の対象を索引に頼らず決めるために使う（#183）。旧形式は数えて外す（#180）。"""
    turns: list[dict] = []
    invalid: list[dict] = []
    legacy = 0
    for path in _turn_paths(project):
        turn = _try_read(path, project, invalid)
        if turn is None:
            continue
        if turn["chat_key"]:
            turns.append(turn)
        else:
            legacy += 1
    return {"conversations": _group_turns(turns), "invalid": invalid, "legacy_skipped": legacy}


def _valid_entry(name: str, entry: object) -> bool:
    if Path(name).name != name or not name.endswith(".md"):
        return False
    if not isinstance(entry, dict) or set(entry) != {"chat_key", "at", "author"}:
        return False
    if entry["author"] is not None and not isinstance(entry["author"], str):
        return False
    try:
        datetime.fromisoformat(entry["at"])
        if entry["chat_key"] is not None:
            validate_chat_key(entry["chat_key"])
    except (TypeError, ValueError, SessionLockError):
        return False
    return True


def _load_index(project: Path) -> tuple[dict[str, dict] | None, str]:
    """保存済みの索引と、今回の更新の種類（``initial`` / ``rebuild`` / ``incremental``）と、作り直す理由。"""
    try:
        data = records.read_document(project, CHAT_RELDIR, INDEX_NAME)
    except (OSError, UnicodeError, ValueError, records.JournalError, SessionLockError) as exc:
        return None, f"rebuild:{type(exc).__name__}"
    if data is None:
        return None, "initial"
    entries = data.get("turns")
    if (
        data.get("version") != INDEX_VERSION
        or not isinstance(entries, dict)
        or not all(_valid_entry(name, entry) for name, entry in entries.items())
    ):
        return None, "rebuild:invalid_index"
    return entries, "incremental"


def _update_index(project: Path) -> tuple[dict[str, dict], dict[str, dict], dict]:
    """ファイル名 → ``{chat_key, at, author}`` の索引と、今回読んだターン（ファイル名 → ターン）と、更新の状態。

    ``turns/`` の名前一覧との差分だけを読む。読めなかったターンは索引に入れない（書き込み途中を壊れたまま覚えない）。
    索引を書けなくても結果は返す（索引は作り直せる補助で、失敗は状態の ``write_failed`` に残す）。
    """
    paths = {path.name: path for path in _turn_paths(project)}
    cached, mode = _load_index(project)
    entries = {name: entry for name, entry in (cached or {}).items() if name in paths}
    dropped = len(cached or {}) - len(entries)
    fresh: dict[str, dict] = {}
    invalid: list[dict] = []
    for name in sorted(paths.keys() - entries.keys()):
        turn = _try_read(paths[name], project, invalid)
        if turn is None:
            continue
        entries[name] = {"chat_key": turn["chat_key"], "at": turn["at"], "author": turn["author"]}
        fresh[name] = turn
    write_failed = None
    if cached is None or fresh or dropped:
        try:
            records.publish_document(project, CHAT_RELDIR, INDEX_NAME, {"version": INDEX_VERSION, "turns": entries})
        except (OSError, ValueError, records.JournalError, SessionLockError) as exc:
            write_failed = type(exc).__name__
    mode, _, rebuild_reason = mode.partition(":")
    state = {
        "index_mode": mode,
        "rebuild_reason": rebuild_reason or None,
        "indexed": len(entries),
        "read": len(fresh),
        "dropped": dropped,
        "write_failed": write_failed,
    }
    return entries, fresh, state | {"invalid": invalid}


def _sort_key(entry: dict, name: str) -> tuple[float, str]:
    return datetime.fromisoformat(entry["at"]).timestamp(), Path(name).stem


def list_chats(project: Path) -> dict:
    """会話の一覧（本文を含まない、#183）。会話はターン記録（の索引）から作り、題名・再開可否は会話の記録で確かめる。

    ``started_at`` は先頭ターンの記録日時（応答の保存時刻）、``at`` は最終ターンの記録日時。並びは ``at`` の新しい順。
    再開情報が欠けた・読めない会話も理由つきで残す。
    """
    entries, _fresh, state = _update_index(project)
    grouped: dict[str, list[tuple[str, dict]]] = {}
    legacy = 0
    for name, entry in entries.items():
        if entry["chat_key"] is None:
            legacy += 1
        else:
            grouped.setdefault(entry["chat_key"], []).append((name, entry))
    conversations = []
    for key, members in grouped.items():
        members.sort(key=lambda item: _sort_key(item[1], item[0]))
        first, last = members[0][1], members[-1][1]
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
            "turn_count": len(members),
            "last_run_id": Path(members[-1][0]).stem,
        }
        try:
            metadata = records.read(project, key)
            conversation["resumable"] = metadata is not None
            conversation["resume_reason"] = None if metadata else "chat_record_missing"
            conversation["backend"] = metadata["backend"] if metadata else None
            if metadata and metadata.get("title"):
                conversation["title"] = metadata["title"]
        except (OSError, ValueError, records.JournalError, SessionLockError) as exc:
            conversation["resume_reason"] = type(exc).__name__
        conversations.append(conversation)
    conversations.sort(
        key=lambda item: (datetime.fromisoformat(item["at"]).timestamp(), item["last_run_id"]), reverse=True
    )
    invalid = state.pop("invalid")
    return {"conversations": conversations, "invalid": invalid, "legacy_skipped": legacy, "index": state}


def chat_turns(project: Path, key: str) -> dict:
    """1 会話の保存済みターン（古い順、#183）。索引で対象を絞り、他の会話の本文は読まない。

    所属は原本の ``session_key`` で確かめ、合わないものは返さない。会話の記録（再開情報）の有無は見ない。
    """
    validate_chat_key(key)
    entries, fresh, state = _update_index(project)
    invalid = state.pop("invalid")
    turns = []
    mismatched = 0
    read = 0
    for name, entry in entries.items():
        if entry["chat_key"] != key:
            continue
        turn = fresh.get(name)
        if turn is None:
            read += 1
            turn = _try_read(project / TURNS_RELDIR / name, project, invalid)
        if turn is None:
            continue
        if turn["chat_key"] != key:
            mismatched += 1
            continue
        turns.append(turn)
    turns.sort(key=lambda item: (datetime.fromisoformat(item["at"]).timestamp(), item["run_id"]))
    state |= {"target_read": read, "mismatched": mismatched}
    return {"chat_key": key, "turns": turns, "invalid": invalid, "index": state}


def _log_index(log: RunLog, state: dict) -> None:
    if state["write_failed"]:
        log.event_sync("journal_index_write_failed", stage="journal", reason=state["write_failed"])
    log.event_sync(
        "journal_index_ready",
        stage="journal",
        mode=state["index_mode"],
        rebuild_reason=state["rebuild_reason"],
        indexed=state["indexed"],
        read=state["read"],
        dropped=state["dropped"],
    )


def run_list_chats(dir: str, *, json_output: bool = False) -> None:
    project = Path(dir).resolve()
    if not project.is_dir():
        raise ValueError("project_directory_missing")
    with RunLog(cwd=project, dog="doberman", run_kind="list-chats") as log:
        try:
            result = list_chats(project)
        except (OSError, ValueError) as exc:
            log.event_sync("journal_read_failed", stage="journal", reason=type(exc).__name__)
            log.mark_failed(type(exc).__name__)
            raise
        for item in result["invalid"]:
            log.event_sync("journal_unreadable", stage="journal", file=item["file"], reason=item["reason"])
        _log_index(log, result["index"])
        log.event_sync(
            "journal_listed",
            stage="journal",
            turns=sum(c["turn_count"] for c in result["conversations"]),
            conversations=len(result["conversations"]),
            invalid=len(result["invalid"]),
            legacy_skipped=result["legacy_skipped"],
        )
    if json_output:
        event_handlers.write_jsonl_line(sys.stdout, event_handlers.envelope("turns_listed", result))
    else:
        for conversation in result["conversations"]:
            print(f"{conversation['at']} {conversation['title']}")


def run_chat_turns(dir: str, *, chat_key: str, json_output: bool = False) -> None:
    project = Path(dir).resolve()
    if not project.is_dir():
        raise ValueError("project_directory_missing")
    with RunLog(cwd=project, dog="doberman", run_kind="chat-turns") as log:
        try:
            result = chat_turns(project, chat_key)
        except (OSError, ValueError, SessionLockError) as exc:
            log.event_sync("journal_read_failed", stage="journal", reason=type(exc).__name__)
            log.mark_failed(type(exc).__name__)
            raise
        for item in result["invalid"]:
            log.event_sync("journal_unreadable", stage="journal", file=item["file"], reason=item["reason"])
        _log_index(log, result["index"])
        log.event_sync(
            "chat_turns_read",
            stage="journal",
            turns=len(result["turns"]),
            target_read=result["index"]["target_read"],
            mismatched=result["index"]["mismatched"],
        )
    if json_output:
        event_handlers.write_jsonl_line(sys.stdout, event_handlers.envelope("saved_turns_listed", result))
    else:
        for turn in result["turns"]:
            print(f"{turn['at']} {turn['run_id']}")
