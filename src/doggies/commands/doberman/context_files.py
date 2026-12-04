"""Doberman's two project-context files, with pinned paths and versioned writes.

The provider may propose content but cannot choose a destination outside this
fixed set. Both Claude and Codex call this operation through MCP.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from doggies.commands.doberman.records import JournalError, _open_file, replace_file
from doggies.commands.doberman.chat_lock import SessionLockError, acquire_context_lock, pinned_directory
from doggies.paths import KEY_CONTEXT_DIR
from doggies.services.runlog import RunLog, current_runlog

_ALLOWED = frozenset(("charter.md", "stakeholders.md"))
_MAX_BYTES = 128 * 1024
# 読んで前置し、字数を数える範囲。書き込み先（_ALLOWED）より広く、大文字小文字と別名の揺れを含む。
_OWN_GLOBS = ("[Cc]harter.md", "[Ss]takeholder*")
#: 2 ファイルの合計の字数で、超えたら整理を提案する線（#3677）。書き込みは拒まない。
SIZE_LINE = 5000
# 数え方は指示文の字数と同じ（tests/prompt_length.py）。
_UNIT = re.compile(r"[A-Za-z0-9_]+|\S")


def count_chars(text: str) -> int:
    """英数字と ``_`` の連なりは 1 つで 1 字、ほかの文字は 1 字ずつ。空白と改行は数えない。"""
    return len(_UNIT.findall(text))


def read_files(project: Path, globs: tuple[str, ...]) -> tuple[dict[str, str], list[str]]:
    """``0_KeyContext/`` で ``globs`` に当たるファイルの名前と本文（glob の順）、読めなかったファイルの名前。"""
    directory = project / KEY_CONTEXT_DIR
    files: dict[str, str] = {}
    unreadable: list[str] = []
    if not directory.is_dir():
        return files, unreadable
    for pattern in globs:
        for f in sorted(directory.glob(pattern)):
            if f.is_file():
                try:
                    files[f.name] = f.read_text(encoding="utf-8")
                except (OSError, UnicodeError):
                    unreadable.append(f.name)
    return files, unreadable


def read_own(project: Path) -> tuple[dict[str, str], list[str]]:
    """Doberman が持つ charter・stakeholder を、会話に前置する範囲（大文字小文字と別名の揺れを含む）で読む。"""
    return read_files(project, _OWN_GLOBS)


def size(files: dict[str, str], unreadable: list[str]) -> dict:
    """ファイル別の字数・合計・線・線を超えたか（#3677）。読めなかったファイルは合計に含めず、名前だけ残す。"""
    chars = {name: count_chars(text) for name, text in files.items()}
    total = sum(chars.values())
    return {"files": chars, "total": total, "line": SIZE_LINE, "over": total > SIZE_LINE, "unreadable": unreadable}


def key_context_size(project: Path) -> dict:
    """会話の前置と ``sniff`` が同じ数を出すための唯一の数え方。"""
    return size(*read_own(project))


def log_size(log: RunLog, stage: str, measured: dict, **names: str) -> None:
    """RunLog の ``key_context_size``。doctor が名前と数だけで写せる形にする（語彙は ``doctor_data``）。"""
    log.event_sync(
        "key_context_size",
        stage=stage,
        files=list(measured["files"]),
        chars=list(measured["files"].values()),
        total=measured["total"],
        line=measured["line"],
        state="over" if measured["over"] else "within",
        unreadable=measured["unreadable"],
        **names,
    )


def operate(project: Path, *, command: str, path: str, expected: str = "", text: str = "") -> dict:
    """Read or compare-and-replace one literal file in 0_KeyContext/."""
    label = path if path in _ALLOWED else None
    try:
        if path not in _ALLOWED:
            raise ValueError("path_outside_context")
        if command not in ("read", "write"):
            raise ValueError("invalid_command")
        if command == "write" and (not expected or len(text.encode("utf-8")) > _MAX_BYTES):
            raise ValueError("expected_or_size_invalid")
        if command == "write":
            with acquire_context_lock(project):
                result = write_with_lock_held(project, path, expected=expected, text=text)
        else:
            result = _read_file(project, path)
    except (OSError, UnicodeError, ValueError, SessionLockError, JournalError) as exc:
        result = {
            "ok": False,
            "reason": str(exc) if isinstance(exc, (ValueError, SessionLockError, JournalError)) else type(exc).__name__,
        }
    log = current_runlog()
    if log is not None:
        log.event_sync(
            "context_file_operation",
            stage="reframe",
            command=command,
            path=label,
            ok=result["ok"],
            reason=result.get("reason"),
            changed=result.get("changed"),
        )
    return result


def _read_file(project: Path, name: str) -> dict:
    try:
        return _operate_file(project, "read", name, "", "")
    except FileNotFoundError:
        return {"ok": True, "path": name, "version": "missing", "text": ""}


def write_with_lock_held(project: Path, name: str, *, expected: str, text: str) -> dict:
    if name not in _ALLOWED or not expected or len(text.encode("utf-8")) > _MAX_BYTES:
        raise ValueError("invalid_context_write")
    return _operate_file(project, "write", name, expected, text)


def _operate_file(project: Path, command: str, name: str, expected: str, text: str) -> dict:
    # The root and 0_KeyContext directory are pinned; the file handle rejects
    # symlinks, reparse points, hardlinks and nonregular entries.
    with pinned_directory(project, Path("0_KeyContext"), create=command == "write") as (directory, dir_fd):
        try:
            with os.fdopen(_open_file(directory, dir_fd, name, os.O_RDONLY), "rb") as stream:
                current = stream.read(_MAX_BYTES + 1)
        except FileNotFoundError:
            current = None
        if current is not None and len(current) > _MAX_BYTES:
            raise ValueError("file_too_large")
        version = "missing" if current is None else hashlib.sha256(current).hexdigest()
        if command == "read":
            return {
                "ok": True,
                "path": name,
                "version": version,
                "text": current.decode("utf-8") if current is not None else "",
            }
        if expected != version:
            return {"ok": False, "reason": "conflict", "path": name, "version": version}
        data = text.encode("utf-8")
        if data == current:
            return {"ok": True, "path": name, "version": version, "changed": False}
        replace_file(directory, dir_fd, name, data)
        return {"ok": True, "path": name, "version": hashlib.sha256(data).hexdigest(), "changed": True}
