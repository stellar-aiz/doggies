"""ハスキーの会話記録と表示用 journal。

``sessions/{session_key}.json`` が会話の識別子・provider 継続情報・タイトルを持ち、
``turns/{turn_key}.json`` が各ターンの表示・監査用記録を持つ。``list_chats`` は
新形式だけを読み、session_key で束ねる。旧形式の移行や混在表示は行わない。
1 ターン 1 ファイルで、並走する会話の read-modify-write による lost update を避ける。

表示記録から継続可否を判断しない。
journal はハスキー固有のため、犬スコープ分離に従い共有 services へは出さない。
"""

from __future__ import annotations

import json
import os
import stat
from uuid import uuid4
from doggies.paths import long_path
from doggies.services.runlog import current_runlog
import mimetypes
import re
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from doggies.commands.husky.chat_lock import SessionLockError, pinned_directory, validate_chat_key
from doggies.commands.husky.event_handlers import envelope, write_jsonl_line

TURNS_RELDIR = Path(".doggies/chat/husky/turns")
# 保存先の ``sessions/`` と記録の項目 ``session_key`` は、会話の名前を chat にした後も変えない（#3461。過去の会話を
# そのまま開くため）。wire と RunLog へ出す出口（``list_chats`` の行など）で ``chat_key`` に読み替える。
SESSIONS_RELDIR = Path(".doggies/chat/husky/sessions")
TURN_KEY_RE = re.compile(r"tk1-[0-9a-f]{32}\Z")

_ATTACHMENT_RE = re.compile(r"^2_Data/ChatAttachments/([0-9a-fA-F-]{36})/([^/\\]+)$")


class JournalError(RuntimeError):
    """A conversation record could not be read or written safely."""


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


def new_turn_key() -> str:
    """Return a unique turn identity, independent of wall-clock ordering."""
    return f"tk1-{uuid4().hex}"


def validate_turn_key(value: object) -> str:
    if not isinstance(value, str) or not TURN_KEY_RE.fullmatch(value):
        raise JournalError("invalid_turn_key")
    return value


def _filename(name: str) -> None:
    if not re.fullmatch(r"[a-zA-Z0-9_-]+\.json(?:\.[0-9a-f]{32}\.tmp)?", name):
        raise JournalError("invalid_filename")


def _open_file(directory: Path, dir_fd: int, name: str, flags: int) -> int:
    _filename(name)
    if os.name == "nt":
        # OPEN_REPARSE_POINT prevents following the *opened entry*, not merely
        # a path inspected before open. Ancestors are pinned by the caller.
        import ctypes
        import msvcrt
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        create.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        create.restype = wintypes.HANDLE
        writing = bool(flags & (os.O_WRONLY | os.O_RDWR))
        handle = create(
            # 拡張長の綴りで開く（#3296）。260 文字を超える記録（一時ファイル、再開の記録）も書ける。
            # 指すファイルは通常の綴りと同じで、下の OPEN_REPARSE_POINT と属性の検査もそのまま効く。
            long_path(directory / name),
            0xC0000000 if writing else 0x80000000,
            3,
            None,
            1 if flags & os.O_EXCL else 3,
            0x00200000,
            None,
        )
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            fd = msvcrt.open_osfhandle(handle, (os.O_RDWR if writing else os.O_RDONLY) | os.O_BINARY)
        except BaseException:
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel.CloseHandle(handle)
            raise
    else:
        fd = os.open(name, flags | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or getattr(info, "st_file_attributes", 0) & 0x400:
            raise JournalError("unsafe_file_entry")
    except BaseException:
        os.close(fd)
        raise
    return fd


def read_document(project: Path, relative: Path, name: str) -> dict | None:
    """Strict JSON read; only actual absence is None, all other failures raise."""
    try:
        with pinned_directory(project, relative) as (directory, dir_fd):
            with os.fdopen(_open_file(directory, dir_fd, name, os.O_RDONLY), "rb") as stream:
                data = json.loads(stream.read().decode("utf-8"), object_pairs_hook=_unique_fields)
    except FileNotFoundError:
        return None
    if not isinstance(data, dict):
        raise JournalError("invalid_document")
    return data


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    value = {}
    for key, item in pairs:
        if key in value:
            raise JournalError("duplicate_document_field")
        value[key] = item
    return value


def publish_document(project: Path, relative: Path, name: str, value: dict, *, exclusive: bool = False) -> None:
    """Strict O_EXCL reservation or atomic replacement under the caller's lock.

    A crash during initial O_EXCL publication can leave corrupt data. Readers
    refuse it rather than treating it as fresh. Replacement uses a distinct
    exclusive temporary file; orphan temporary files never grant authority.
    """
    encoded = (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    with pinned_directory(project, relative, create=True) as (directory, dir_fd):
        target = name if exclusive else f"{name}.{uuid4().hex}.tmp"
        with os.fdopen(_open_file(directory, dir_fd, target, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "wb") as stream:
            stream.write(encoded)
        if not exclusive:
            # Validate any existing destination, including its actual handle.
            try:
                fd = _open_file(directory, dir_fd, name, os.O_RDONLY)
            except FileNotFoundError:
                pass
            else:
                os.close(fd)
            if os.name == "nt":
                os.replace(long_path(directory / target), long_path(directory / name))
            else:
                os.replace(target, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)


def _chat_record_path(project_dir: Path, chat_key: str) -> Path:
    return project_dir / SESSIONS_RELDIR / f"{validate_chat_key(chat_key)}.json"


def read_chat_record(project_dir: Path, chat_key: str) -> dict | None:
    """``sessions/{session_key}.json`` を読む。無ければ ``None``。壊れていれば例外（黙って新規にしない）。"""
    validate_chat_key(chat_key)
    data = read_document(project_dir, SESSIONS_RELDIR, f"{chat_key}.json")
    if data is None:
        return None
    if (
        not {"session_key", "session_id", "title", "updated_at"}.issubset(data)
        or data.get("session_key") != chat_key
        or not isinstance(data.get("updated_at"), str)
        or data.get("session_id") is not None
        and not isinstance(data["session_id"], str)
        or data.get("title") is not None
        and not isinstance(data["title"], str)
        or "deleting" in data
        and data["deleting"] is not True
        or data.get("backend") is not None
        and data["backend"] not in ("claude", "codex")
    ):
        raise ValueError("invalid_chat_record")
    return data


def write_chat_record(
    project_dir: Path,
    *,
    chat_key: str,
    session_id: str | None,
    title: str | None,
    backend: str | None = None,
    now: datetime | None = None,
) -> Path:
    """会話 1 件の記録を丸ごと原子的に書き直す。

    書く主体は鍵（``acquire_session_lock``）を持つセッションプロセス 1 本だけなので、
    read-modify-write の競合は起きない。戻り値は書いたパス。
    """
    path = _chat_record_path(project_dir, chat_key)
    publish_document(
        project_dir,
        SESSIONS_RELDIR,
        path.name,
        {
            "session_key": chat_key,
            "session_id": session_id,
            "title": title,
            "updated_at": (now or datetime.now()).isoformat(timespec="seconds"),
            **({"backend": backend} if backend is not None else {}),
        },
    )
    return path


def _split_attachment_block(prompt: str) -> tuple[str, list[str]]:
    """依頼文を表示文と添付パスの行（``- <path>``）に分ける。添付欄が無い・形が違えば ``(prompt, [])``。"""
    head, sep, tail = prompt.rpartition("\n\n対象パス:\n")
    if not sep:
        return prompt, []
    lines = tail.split("\n\n添付ファイルを読んでから回答してください。", 1)[0].splitlines()
    if not lines or any(not line.startswith("- ") for line in lines):
        return prompt, []
    return head, lines


def _attachment_details(project_dir: Path, prompt: str) -> tuple[str, list[dict]]:
    """Recover host-imported attachment metadata from the prompt's path block.

    This is additive journal data. The complete prompt remains the authority for
    display. Provider continuation never depends on these fields.
    """
    head, lines = _split_attachment_block(prompt)
    if not lines:
        return prompt, []
    attachments: list[dict] = []
    for line in lines:
        rel_path = line[2:]
        match = _ATTACHMENT_RE.fullmatch(rel_path)
        if not match:
            continue
        target = (project_dir / rel_path).resolve()
        if not target.is_relative_to(project_dir.resolve()) or not target.is_file():
            continue
        attachments.append(
            {
                "id": match.group(1),
                "rel_path": rel_path,
                "name": match.group(2),
                "mime": mimetypes.guess_type(rel_path)[0] or "application/octet-stream",
                "bytes": target.stat().st_size,
            }
        )
    return head, attachments


# 会話の題名の上限。desktop の CHAT_TITLE_MAX（会話リスト行）と同じ値（#174）。
CHAT_TITLE_MAX = 120


def chat_title_from_prompt(prompt: str) -> str:
    """依頼の表示文（添付用の内部指示を除いた部分）から会話の題名を決める（#174）。ファイルは読まない。"""
    text = _split_attachment_block(prompt)[0].strip()
    return text[:CHAT_TITLE_MAX] + "…" if len(text) > CHAT_TITLE_MAX else text


def write_turn(
    project_dir: Path,
    *,
    run_id: str,
    prompt: str,
    reply: str,
    session_id: str | None,
    resume_session_id: str | None,
    now: datetime | None = None,
    chat_key: str,
    stopped: bool = False,
    stop_reason: str | None = None,
) -> Path:
    """完了した 1 ターンを ``turns/{run_id}.json`` へ 1 回書く（#1954）。

    このターンより前の記録は読まないし触らない（並走しても互いを上書きしない）。
    ``session_key`` が会話の識別子で、provider の識別子は監査用。
    戻り値は書いたパス（テスト・ログ用）。
    """
    display_prompt, attachments = _attachment_details(project_dir, prompt)
    extra: dict[str, object] = {"display_prompt": display_prompt, "attachments": attachments} if attachments else {}
    if stopped:
        extra["stopped"] = True  # 利用者の停止（#2673）か上限停止（#2707）で途中まで。reply は途中の応答
        if stop_reason is not None:
            # 上限の名前。``subagents.max_depth`` のように区切りの点を含む（#3680）
            if not re.fullmatch(r"[a-z][a-z_.]{0,63}", stop_reason):
                raise ValueError("invalid_stop_reason")
            extra["stop_reason"] = stop_reason
    validate_chat_key(chat_key)
    validate_turn_key(run_id)
    value = {
        "run_id": run_id,
        "at": (now or datetime.now()).isoformat(timespec="seconds"),
        "prompt": prompt,
        "reply": reply,
        "session_id": session_id,
        "resume_session_id": resume_session_id,
        "session_key": chat_key,
        **extra,
    }
    publish_document(project_dir, TURNS_RELDIR, f"{run_id}.json", value, exclusive=True)
    return project_dir / TURNS_RELDIR / f"{run_id}.json"


def write_turn_best_effort(
    project_dir: Path,
    *,
    warn: Callable[[str], None],
    run_id: str,
    prompt: str,
    reply: str,
    session_id: str | None,
    resume_session_id: str | None,
    chat_key: str,
    stopped: bool = False,
    stop_reason: str | None = None,
) -> bool:
    """journal は補助永続化。書き込み失敗を警告に落とし、turn を失敗させない。

    失敗理由は既存RunLogへ残す。呼び出し側は警告の表示だけを受け持つ。
    """
    try:
        write_turn(
            project_dir,
            run_id=run_id,
            prompt=prompt,
            reply=reply,
            session_id=session_id,
            resume_session_id=resume_session_id,
            chat_key=chat_key,
            stopped=stopped,
            stop_reason=stop_reason,
        )
        return True
    except Exception as e:  # noqa: BLE001 — 失敗種別を問わず turn の成功を優先する
        diagnostic("chat_turn_write_failed", chat_key=chat_key, turn_key=run_id, error_type=type(e).__name__)
        warn(f"journal write failed: {e}")
        return False


def chat_turns(project_dir: Path) -> dict[str, list[dict]]:
    turns_by_key: dict[str, list[dict]] = {}
    try:
        with pinned_directory(project_dir, TURNS_RELDIR) as (directory, _fd):
            names = sorted(path.name for path in directory.glob("tk1-*.json"))
    except FileNotFoundError:
        names = []
    for name in names:
        try:
            validate_turn_key(Path(name).stem)
            turn = read_document(project_dir, TURNS_RELDIR, name)
            if turn is None:
                continue
            validate_chat_key(turn.get("session_key", ""))
            if turn.get("run_id") != Path(name).stem or not all(
                isinstance(turn.get(k), str) for k in ("at", "prompt", "reply")
            ):
                raise ValueError("invalid_turn_record")
            display = {
                k: v
                for k, v in turn.items()
                if k in ("run_id", "at", "prompt", "reply", "display_prompt", "attachments", "stopped", "stop_reason")
            }
            turns_by_key.setdefault(turn["session_key"], []).append(display)
        except (OSError, ValueError, RuntimeError) as exc:
            diagnostic("chat_turn_unreadable", turn_key=Path(name).stem, error_type=type(exc).__name__)

    for turns in turns_by_key.values():
        turns.sort(key=lambda turn: (turn["at"], turn["run_id"]))
    return turns_by_key


def list_chats(project_dir: Path) -> list[dict]:
    """New-format records own the list; the journal supplies display turns only.

    A broken record stays visible with an error, never becomes a new conversation.
    Old authority, titles and interrupted markers are not consulted.
    """
    try:
        with pinned_directory(project_dir, SESSIONS_RELDIR) as (directory, _fd):
            keys = sorted(path.stem for path in directory.glob("sk1-*.json"))
    except FileNotFoundError:
        return []
    turns_by_key = chat_turns(project_dir)
    rows = []
    for key in keys:
        try:
            validate_chat_key(key)
        except SessionLockError:
            diagnostic("chat_record_invalid_name", filename=key)
            continue
        turns = sorted(turns_by_key.get(key, []), key=lambda t: (t["at"], t["run_id"]))
        row = {"chat_key": key, "turns": turns}
        try:
            record = read_chat_record(project_dir, key)
            if record is None:
                continue
            error = "chat_deleting" if record.get("deleting") else None
        except (OSError, ValueError, RuntimeError) as exc:
            record, error = {}, "chat_record_unreadable"
            diagnostic(error, chat_key=key, error_type=type(exc).__name__)
        row.update(
            title=record.get("title"),
            backend=record.get("backend"),
            # 閲覧は再開できなくてもよい。続きを送れるかは記録の再開 ID だけで分かる（#174）。
            resumable=bool(record.get("session_id")),
            started_at=turns[0]["at"] if turns else record.get("updated_at", ""),
            error=error,
        )
        for turn in row["turns"]:
            for attachment in turn.get("attachments", []):
                target = (project_dir / attachment["rel_path"]).resolve()
                attachment["missing"] = not (target.is_relative_to(project_dir.resolve()) and target.is_file())
        rows.append(row)
    return sorted(rows, key=lambda row: (row["started_at"], row["chat_key"]))


# 題名の無い現行の会話の表示名。本文から題名を導かない（#174）。desktop の restoreChat と同じ語。
UNTITLED_CHAT = "無題の会話"


def run_list_chats(project_dir: str, *, json_output: bool = False) -> None:
    """このプロジェクトの会話を開始の古い順で列挙する（#1954）。

    desktop がプロジェクトを開いた時に spawn し、過去のチャットをスレッド一覧へ復元する
    ための経路。``.doggies/chat/`` を read-only に保つ不変則（``chat-journal.ts``）のため、
    新形式の会話記録と表示ターンの読み取りは CLI 側が担う。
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
        label = s.get("title") or UNTITLED_CHAT
        print(f"{s['started_at']}  {len(s['turns'])} turns  {label}")
