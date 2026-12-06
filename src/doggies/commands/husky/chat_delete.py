"""Delete one new-format conversation under its OS lock, and release its conversation tmp.

The record itself is the deletion barrier. Partial deletion can be retried without
another receipt store; no process may resume a record marked deleting. Paths come
from the validated key and the fixed journal roots, never from a request manifest.

``release_conversation_tmp`` は会話のプロセスが終わるたびに host が呼ぶ（#3364）。会話用フォルダ
（``confinement.conversation_session_tmp``）は、最新のターンまでプロジェクト側（``resume_journal``）へ
保存できているときだけ消す。次に開くと ``resume_journal.restore`` が書き戻す。消した・消さなかった
（理由の名前）は host 側の RunLog（``chat-cleanup``）に残す。子の RunLog は子が閉じた後なので書けない。
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
from pathlib import Path

from doggies.commands.husky import journal as files
from doggies.commands.husky import resume_journal
from doggies.commands.husky.resume_journal import RELDIR as RESUME_RELDIR
from doggies.commands.husky.event_handlers import envelope, write_jsonl_line
from doggies.commands.husky.journal import SESSIONS_RELDIR, TURNS_RELDIR, read_chat_record
from doggies.commands.husky.chat_lock import (
    SessionBusy,
    SessionLockError,
    acquire_chat_lock,
    pinned_directory,
    validate_chat_key,
)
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


def _clear_read_only(path: Path, info: os.stat_result) -> None:
    # Codex の plugin 取得（git の object、#3325）のファイルや、読み取り専用のフォルダ（#42）は、
    # 属性を外さないと消せない。呼ぶ前に lstat でリンクではないことを確かめておく。
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY:
        os.chmod(path, stat.S_IWRITE)


def _remove_windows_tree(root: Path, relative: Path) -> None:
    with pinned_directory(root, relative) as (directory, _fd):
        for entry in directory.iterdir():
            info = entry.lstat()
            if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("linked_conversation_directory")
            if entry.is_dir():
                _remove_windows_tree(root, relative / entry.name)
            else:
                _clear_read_only(entry, info)
                entry.unlink()
    # Parent remains pinned by the caller; remove only the now-empty directory.
    target = root / relative
    _clear_read_only(target, target.lstat())
    target.rmdir()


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
                _remove_windows_tree(parent, Path(temporary.name))
        else:
            try:
                shutil.rmtree(temporary.name, dir_fd=fd)
            except FileNotFoundError:
                pass


def _delete_resume_snapshots(project: Path, key: str) -> None:
    try:
        with pinned_directory(project, RESUME_RELDIR) as (directory, _fd):
            snapshots = sorted(path.name for path in directory.glob(f"{key}-tk1-*.json"))
    except FileNotFoundError:
        snapshots = []
    for name in snapshots:
        files.validate_turn_key(name[len(key) + 1 : -5])
        _unlink(project, RESUME_RELDIR, name)


def delete_chat(project: Path, key: str) -> None:
    validate_chat_key(key)
    with acquire_chat_lock(project, key):
        record = read_chat_record(project, key)
        if record is None:
            raise ValueError("chat_record_missing")
        files.publish_document(project, SESSIONS_RELDIR, f"{key}.json", {**record, "deleting": True})
        files.diagnostic("chat_delete_started", chat_key=key)
        try:
            with pinned_directory(project, TURNS_RELDIR) as (directory, _fd):
                names = sorted(path.name for path in directory.glob("tk1-*.json"))
        except FileNotFoundError:
            names = []
        removed = 0
        for name in names:
            files.validate_turn_key(Path(name).stem)
            turn = files.read_document(project, TURNS_RELDIR, name)
            if turn is not None and turn.get("session_key") == key:
                if turn.get("run_id") != Path(name).stem:
                    raise ValueError("turn_identity_mismatch")
                _unlink(project, TURNS_RELDIR, name)
                removed += 1
                files.diagnostic("chat_delete_turn", chat_key=key, turn_key=Path(name).stem)
        _delete_resume_snapshots(project, key)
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


def _release(project: Path, key: str, backend: str) -> str | None:
    """会話用フォルダを消したら ``None``、消さなかったら理由の名前。消している途中の例外はそのまま上げる。"""
    try:
        lock = acquire_chat_lock(project, key)
    except SessionBusy:
        return "chat_busy"  # 同じ会話を別の処理が使っている（会話用フォルダも使っている）
    except (SessionLockError, OSError):
        return "chat_lock_unavailable"
    with lock:
        temporary = _conversation_tmp(project, key)
        if temporary is None:
            return "conversation_tmp_unavailable"
        try:
            record = read_chat_record(project, key) or {}
        except (OSError, ValueError, files.JournalError):
            return "chat_record_unreadable"
        # 記録が無い・依頼をまだ送っていない・削除中の会話は、続けるべき中身を持たない。
        if record.get("session_id") and not record.get("deleting"):
            root = Path(long_path(temporary)) if os.name == "nt" else temporary
            backend = record.get("backend") or backend
            if reason := resume_journal.unsaved_reason(project, key, backend, record["session_id"], root):
                return reason
        _remove_tree(temporary)
    return None


def release_conversation_tmp(project: Path, key: str, backend: str) -> None:
    """子が終わった後に host が呼ぶ。会話用フォルダは保存済みのときだけ消す（#3364）。"""
    try:
        with RunLog(cwd=project, dog="husky", run_kind="chat-cleanup") as log:
            try:
                reason = _release(project, key, backend)
            except (OSError, ValueError, SessionLockError) as exc:
                files.diagnostic("conversation_tmp_remove_failed", chat_key=key, error_type=type(exc).__name__)
                log.mark_failed("conversation_tmp_remove_failed")
                return
            if reason is None:
                files.diagnostic("conversation_tmp_removed", chat_key=key)
            else:
                files.diagnostic("conversation_tmp_kept", chat_key=key, failure_reason=reason)
    except OSError as exc:
        # RunLog を開けないときも会話の終了コードは変えない。理由は stderr（desktop なら applog）に残す。
        print(f"doggies: 会話用フォルダの片付けを記録できません（{type(exc).__name__}）", file=sys.stderr)
