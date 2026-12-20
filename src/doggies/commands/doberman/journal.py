"""Doberman display journal: one immutable Markdown file per turn.

Records use turn_key filenames and session_key grouping (shown as chat_key on the wire, #3461), including partial
stopped/failed replies. Legacy records without session_key are neither listed nor resumed (#180); their files stay
untouched and the count of skipped turns is logged. Provider continuation is read exclusively from records.py.

The list and the turns of one conversation are separate reads (#183). ``index.json`` maps each turn file name to its
conversation key, recorded time and author only (no prompt or reply). It is rebuilt from the turn files whenever it is
missing or invalid and is otherwise updated by the difference of file names; turn files are never rewritten (O_EXCL),
so a known name keeps its entry. Unreadable turns are not indexed and are retried on every read. Deletion does not
trust the index and reads every turn file (``turns_of``).
"""

from __future__ import annotations

import getpass
import json
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from doggies.commands import conversation_history
from doggies.commands.conversation_history import HISTORY_UNREADABLE, HistoryError, SourceTurn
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


def _order(at: str, run_id: str) -> tuple[float, str]:
    """ターンと会話の時系列の並び（記録日時、同時刻は run_id）。"""
    return datetime.fromisoformat(at).timestamp(), run_id


_READ_ERRORS = {
    "outside_project",
    "missing_frontmatter",
    "missing_separator",
    "invalid_field",
    "run_id_mismatch",
    "invalid_timestamp",
}
_FAILURES = (OSError, ValueError, SessionLockError)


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


def turns_of(project: Path, key: str) -> list[dict]:
    """1 会話のターンを、索引に頼らず全ターンの原本から集める（古い順）。削除の対象を決めるのに使う（#183）。"""
    turns = [
        turn for path in _turn_paths(project) if (turn := _try_read(path, project, [])) and turn["chat_key"] == key
    ]
    return sorted(turns, key=lambda turn: _order(turn["at"], turn["run_id"]))


def history_turns(project: Path, key: str) -> tuple[SourceTurn, ...]:
    """その会話の確定したターン（古い順）。読めないターンが 1 件でもあれば止める（Issue #371）。

    どの会話のものか分からない読めないターンはこの会話の欠落かもしれないので、一部だけで渡さない。
    失敗したターンは除き、停止したターンは途中の応答として渡す。
    """
    invalid: list[dict] = []
    try:
        turns = [turn for path in _turn_paths(project) if (turn := _try_read(path, project, invalid))]
    except (OSError, ValueError) as exc:
        raise HistoryError(HISTORY_UNREADABLE) from exc
    if invalid:
        raise HistoryError(HISTORY_UNREADABLE)
    mine = sorted((t for t in turns if t["chat_key"] == key), key=lambda t: _order(t["at"], t["run_id"]))
    return tuple(
        SourceTurn(key=t["run_id"], prompt=t["prompt"], reply=t["reply"], stopped=t["outcome"] == "stopped", at=t["at"])
        for t in mine
        # 結果の項目が無い古いターンは、応答が残っているものだけ渡す
        if t["outcome"] in ("completed", "stopped") or (t["outcome"] is None and t["reply"])
    )


def copy_turns(project: Path, key: str, turns: tuple[SourceTurn, ...], written: list[Path]) -> None:
    """分岐（Issue #383）: 別の会話の確定したターンを、新しい鍵で会話 ``key`` のターンとして書く。

    元の時刻を保って並びを変えない。並びは（時刻, run_id）で決まるので、同じ秒のターンも元の順に読めるよう、
    新しい鍵を昇順にして渡された順に割り当てる。Provider の識別子は持ち込まない。書いたファイルを ``written`` に
    足す（途中で失敗したら呼び手が消す）。
    """
    for turn, run_id in zip(turns, sorted(f"tk1-{uuid4().hex}" for _ in turns), strict=True):
        fields = {
            "at": turn.at,
            "prompt": turn.prompt,
            "session_key": key,  # 保存されるターンの項目名は変えない（#3461）
            "session_id": None,
            "resume_session_id": None,
            "outcome": "stopped" if turn.stopped else "completed",
        }
        written.append(write_turn(project, run_id, fields, turn.reply))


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


def _load_index(project: Path) -> tuple[dict[str, dict] | None, str, str | None]:
    """保存済みの索引と、今回の更新の種類（``initial`` / ``rebuild`` / ``incremental``）と、作り直す理由。"""
    try:
        data = records.read_document(project, CHAT_RELDIR, INDEX_NAME)
    except (OSError, UnicodeError, ValueError, records.JournalError, SessionLockError) as exc:
        return None, "rebuild", type(exc).__name__
    if data is None:
        return None, "initial", None
    entries = data.get("turns")
    if (
        data.get("version") != INDEX_VERSION
        or not isinstance(entries, dict)
        or not all(_valid_entry(name, entry) for name, entry in entries.items())
    ):
        return None, "rebuild", "invalid_index"
    return entries, "incremental", None


# stellar:debt(scope) Husky の索引と同じ差分更新を犬ごとに持つ。upgrade: 犬名を持たない共有 service へ移す
def _update_index(project: Path) -> tuple[dict[str, dict], dict[str, dict], list[dict], dict]:
    """索引（ファイル名 → ``{chat_key, at, author}``）、今回読んだターン、読めなかった記録、更新の状態を返す。

    ``turns/`` の名前一覧との差分だけを読む。読めなかったターンは索引に入れない（書き込み途中を壊れたまま覚えない）。
    索引を書けなくても結果は返す（索引は作り直せる補助で、失敗は状態の ``write_failed`` に残す）。
    """
    paths = {path.name: path for path in _turn_paths(project)}
    cached, mode, rebuild_reason = _load_index(project)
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
    state = {
        "index_mode": mode,
        "rebuild_reason": rebuild_reason,
        "indexed": len(entries),
        "read": len(fresh),
        "dropped": dropped,
        "write_failed": write_failed,
    }
    return entries, fresh, invalid, state


def list_chats(project: Path, *, client: str | None = None) -> dict:
    """会話の一覧（本文を含まない、#183）。会話はターン記録（の索引）から作り、題名・再開可否は会話の記録で確かめる。

    ``started_at`` は先頭ターンの記録日時（応答の保存時刻）、``at`` は最終ターンの記録日時。並びは ``at`` の新しい順。
    再開情報が欠けた・読めない会話も理由つきで残す。旧形式（chat_key 無し）は数えて外す（#180）。
    """
    entries, _fresh, invalid, state = _update_index(project)
    grouped: dict[str, list[tuple[float, str, dict]]] = {}
    legacy = 0
    for name, entry in entries.items():
        if entry["chat_key"] is None:
            legacy += 1
        else:
            grouped.setdefault(entry["chat_key"], []).append((*_order(entry["at"], Path(name).stem), entry))
    conversations = []
    # stellar:debt(perf) 題名・再開可否のため一覧のたびに会話の記録を 1 件ずつ読む。upgrade: 記録の更新時刻で索引に持つ
    for key, members in grouped.items():
        members.sort(key=lambda member: member[:2])
        first, last = members[0][2], members[-1]
        conversation = {
            "id": key,
            "chat_key": key,
            "resumable": False,
            "resume_reason": None,
            # この端末で元のまま続けられないなら理由（Issue #383。判定は conversation_history が持つ）。
            "fork_reason": None,
            "backend": None,
            "started_at": first["at"],
            "at": last[2]["at"],
            "author": first["author"],
            "title": UNTITLED_CHAT,
            "turn_count": len(members),
            "last_run_id": last[1],
        }
        try:
            metadata = records.read(project, key)
            conversation["resumable"] = metadata is not None
            conversation["resume_reason"] = None if metadata else "chat_record_missing"
            conversation["backend"] = metadata["backend"] if metadata else None
            if metadata:
                conversation["fork_reason"] = conversation_history.continuation_reason(metadata, client=client)
            if metadata and metadata.get("title"):
                conversation["title"] = metadata["title"]
        except (OSError, ValueError, records.JournalError, SessionLockError) as exc:
            conversation["resume_reason"] = type(exc).__name__
        conversations.append((last[:2], conversation))
    conversations.sort(key=lambda item: item[0], reverse=True)
    return {
        "conversations": [conversation for _, conversation in conversations],
        "invalid": invalid,
        "legacy_skipped": legacy,
        "index": state,
    }


def chat_turns(project: Path, key: str) -> dict:
    """1 会話の保存済みターン（古い順、#183）。索引で対象を絞り、他の会話の本文は読まない。

    所属は原本の ``session_key`` で確かめ、合わないものは返さない。会話の記録（再開情報）の有無は見ない。
    ``complete`` は、索引でこの会話に属するターンを欠けなく返せたか。対象のターンが読めない・所属が合わないときは
    偽にし、読めた本文は返す。``invalid`` には他の会話の読めない記録も入るので、対象の欠けはそれと分けて数える。
    """
    validate_chat_key(key)
    entries, fresh, invalid, state = _update_index(project)
    turns = []
    mismatched = 0
    unreadable = 0
    read = 0
    for name, entry in entries.items():
        if entry["chat_key"] != key:
            continue
        turn = fresh.get(name)
        if turn is None:
            read += 1
            turn = _try_read(project / TURNS_RELDIR / name, project, invalid)
        if turn is None:
            unreadable += 1
            continue
        if turn["chat_key"] != key:
            mismatched += 1
            continue
        turns.append(turn)
    turns.sort(key=lambda turn: _order(turn["at"], turn["run_id"]))
    state |= {"target_read": read, "target_unreadable": unreadable, "mismatched": mismatched}
    complete = unreadable == 0 and mismatched == 0
    return {"chat_key": key, "turns": turns, "complete": complete, "invalid": invalid, "index": state}


def _run_read(
    dir: str, run_kind: str, read: Callable[[Path], dict], summary: Callable[[dict], tuple[str, dict]]
) -> dict:
    """一覧・本文の読み取りを 1 つの RunLog に残す。読めない記録と索引の状態は共通の語彙で出す（#183）。"""
    project = Path(dir).resolve()
    if not project.is_dir():
        raise ValueError("project_directory_missing")
    with RunLog(cwd=project, dog="doberman", run_kind=run_kind) as log:
        try:
            result = read(project)
        except _FAILURES as exc:
            log.event_sync("journal_read_failed", stage="journal", reason=type(exc).__name__)
            log.mark_failed(type(exc).__name__)
            raise
        for item in result["invalid"]:
            log.event_sync("journal_unreadable", stage="journal", file=item["file"], reason=item["reason"])
        state = result["index"]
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
        event, fields = summary(result)
        log.event_sync(event, stage="journal", **fields)
    return result


def run_list_chats(dir: str, *, json_output: bool = False) -> None:
    result = _run_read(
        dir,
        "list-chats",
        lambda project: list_chats(project, client=conversation_history.host_client_id(_warn)),
        lambda result: (
            "journal_listed",
            {
                "turns": sum(c["turn_count"] for c in result["conversations"]),
                "conversations": len(result["conversations"]),
                "invalid": len(result["invalid"]),
                "legacy_skipped": result["legacy_skipped"],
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
                "target_read": result["index"]["target_read"],
                "target_unreadable": result["index"]["target_unreadable"],
                "mismatched": result["index"]["mismatched"],
                "complete": result["complete"],
            },
        ),
    )
    if json_output:
        event_handlers.write_jsonl_line(sys.stdout, event_handlers.envelope("saved_turns_listed", result))
    else:
        for turn in result["turns"]:
            print(f"{turn['at']} {turn['run_id']}")


def _warn(message: str) -> None:
    print(message, file=sys.stderr)
