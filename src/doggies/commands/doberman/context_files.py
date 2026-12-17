"""Doberman's project-context files, with pinned paths and versioned writes.

The provider may propose content but cannot choose a destination outside this
fixed set. Both Claude and Codex call this operation through MCP.

3 つの置き場の使い分け（#3731）。振り分けの問いは「いまも有効か」の 1 つで、有効でない（経緯・完了・失効）なら
``history.md``、有効だが細かいなら共有メモリ、有効で最初に知るべきなら charter・stakeholders に置く。

| | charter・stakeholders | 共有メモリ | history.md |
|---|---|---|---|
| 入るもの | いま有効な要点 | いま有効な細部 | もう有効でないこと（charter・stakeholders の過去） |
| 時制 | 現在形 | 現在形 | 過去形 |
| 読まれ方 | 会話の最初に自動で前置 | 仕事に関わるとき犬が検索 | 経緯を聞かれたときだけ |
| 操作 | ``context_file`` で書き換え（合意後） | ``memory`` で書き換え・削除 | ``history`` で追記だけ |
| 有効でなくなったら | 外へ出す | 直すか消す | 起きない（過去の事実は失効しない） |
| 太ると | 費用になるので字数を数える（#3677） | 検索で引くので費用は小さい | 読み込まないので費用にならない |
| 書く犬 | Doberman | Husky・Doberman・Shepherd | Doberman だけ（利用者の手編集は妨げない） |

共有メモリから ``history.md`` への導線は作らない（入口を Doberman の整理の 1 つに保つ）。
"""

from __future__ import annotations

import codecs
import datetime
import fnmatch
import hashlib
import os
import re
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path

from doggies.commands.doberman.records import JournalError, _open_file, replace_file
from doggies.commands.doberman.chat_lock import SessionLockError, acquire_context_lock, pinned_directory
from doggies.paths import KEY_CONTEXT_DIR
from doggies.services.runlog import RunLog, current_runlog

#: 全文を書き換えられるファイル（版を照合して置き換える）。
WRITABLE = frozenset(("charter.md", "stakeholders.md"))
#: 追記だけを受け付ける経緯のファイル（#3731）。前置の glob には当たらない。
HISTORY = "history.md"
_MAX_BYTES = 128 * 1024
#: ``history.md`` の 1 件の追記の上限の字数（数え方は ``count_chars``）。超えたら拒否し、短くして送り直させる。
ENTRY_LIMIT = 2000
# 追記は全体を読んで先頭に足して置き換えるので、読む上限を別に持つ。
_HISTORY_MAX_BYTES = 8 * 1024 * 1024
_ERRORS = (OSError, UnicodeError, ValueError, SessionLockError, JournalError)
_HEADING = re.compile(rb"^## (\d{4}-\d{2}-\d{2})\r?$", re.MULTILINE)
# 読んで前置し、字数を数える範囲。書き込み先（WRITABLE）より広く、大文字小文字と別名の揺れを含む。
_OWN_GLOBS = ("[Cc]harter.md", "[Ss]takeholder*")
#: 2 ファイルの合計の字数の文字数上限（#3677）。超えたら整理を提案する。書き込みは拒まない。
SIZE_LIMIT = 5000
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


def missing_own(files: dict[str, str], unreadable: list[str]) -> bool:
    """charter・stakeholder のどちらかがまだ無いか（``read_own`` の結果で見る）。読めないファイルは「有る」と扱う。"""
    names = [*files, *unreadable]
    return any(not any(fnmatch.fnmatchcase(name, pattern) for name in names) for pattern in _OWN_GLOBS)


def size(files: dict[str, str], unreadable: list[str]) -> dict:
    """ファイル別の字数・合計・文字数上限・文字数上限を超えたか（#3677）。読めなかったファイルは合計に含めず、名前だけ残す。"""
    chars = {name: count_chars(text) for name, text in files.items()}
    total = sum(chars.values())
    return {"files": chars, "total": total, "limit": SIZE_LIMIT, "over": total > SIZE_LIMIT, "unreadable": unreadable}


def describe_size(measured: dict) -> str:
    """字数の 1 文（会話の前置と更新案の表示で同じ書き方にする）。"""
    files = "・".join(f"{name} {chars:,} 字" for name, chars in measured["files"].items())
    note = f"{files or 'なし'}、合計 {measured['total']:,} 字（文字数上限は {measured['limit']:,} 字）"
    if measured["unreadable"]:
        note += f"。読めなかったファイル: {'・'.join(measured['unreadable'])}"
    return note


def key_context_size(project: Path) -> dict:
    """会話の前置と ``sniff`` が同じ数を出すための唯一の数え方。"""
    return size(*read_own(project))


def log_size(log: RunLog, stage: str, measured: dict, event: str = "key_context_size", **names: str) -> None:
    """RunLog の ``key_context_size``（更新案の反映後は ``context_proposal_size``、#3732）。名前と数だけの形。"""
    log.event_sync(
        event,
        stage=stage,
        files=list(measured["files"]),
        chars=list(measured["files"].values()),
        total=measured["total"],
        limit=measured["limit"],
        state="over" if measured["over"] else "within",
        unreadable=measured["unreadable"],
        **names,
    )


def _failure(exc: Exception) -> dict:
    named = isinstance(exc, (ValueError, SessionLockError, JournalError))
    return {"ok": False, "reason": str(exc) if named else type(exc).__name__}


def operate(project: Path, *, command: str, path: str, expected: str = "", text: str = "") -> dict:
    """Read or compare-and-replace one literal file in 0_KeyContext/ (charter・stakeholders only)."""
    label = path if path in WRITABLE else None
    try:
        if path not in WRITABLE:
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
    except _ERRORS as exc:
        result = _failure(exc)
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


def read_history(project: Path) -> dict:
    """``history.md`` の先頭から 128KiB まで（#3731）。新しい順なので新しい側が読め、続きがあれば ``truncated``。"""

    def read() -> dict:
        try:
            with pinned_directory(project, Path("0_KeyContext"), create=False) as (directory, dir_fd):
                return _read_history(_read_current(directory, dir_fd, HISTORY, _MAX_BYTES))
        except FileNotFoundError:
            return _read_history(None)

    return _history_operation("read", read)


def append_history(project: Path, text: str, *, lock_held: bool = False) -> dict:
    """日付の見出しを付けた 1 件を ``history.md`` の先頭へ足す（#3731）。既存のバイト列は改行コードも含めて変えない。

    拒否の理由（RunLog の ``history_operation`` の ``reason``。``doctor doberman`` がそのまま写す）:
    ``empty_entry`` = 空の 1 件 / ``entry_too_long`` = 1 件が 2,000 字を超えた（短くして送り直す）/
    ``file_too_large`` = history.md が 8MiB を超えた。``changed`` が false なら、先頭の日付に同じ 1 件があったので
    足していない（やり直し）。read が 128KiB を超えると先頭だけを返し ``truncated`` が true になる（失敗ではない）。
    ``lock_held`` は、更新案の承認（#3732）のように呼び出し側がロックを持っているとき。
    """

    def append() -> dict:
        check_entry(text)
        with nullcontext() if lock_held else acquire_context_lock(project):
            return _append(project, text)

    return _history_operation("append", append)


def check_entry(text: str) -> None:
    """``history.md`` の 1 件として受け付けるか。拒否は ``empty_entry``・``entry_too_long`` の ValueError。"""
    if not text.strip():
        raise ValueError("empty_entry")
    # 英数字の連なりは長さによらず 1 字なので、文字の数そのものにも天井を置く
    if count_chars(text) > ENTRY_LIMIT or len(text) > 4 * ENTRY_LIMIT:
        raise ValueError("entry_too_long")


def _history_operation(command: str, run: Callable[[], dict]) -> dict:
    try:
        result = run()
    except _ERRORS as exc:
        result = _failure(exc)
    if (log := current_runlog()) is not None:
        log.event_sync(
            "history_operation",
            stage="reframe",
            command=command,
            ok=result["ok"],
            reason=result.get("reason"),
            changed=result.get("changed"),
            truncated=result.get("truncated"),
        )
    return result


def _read_file(project: Path, name: str) -> dict:
    try:
        return _operate_file(project, "read", name, "", "")
    except FileNotFoundError:
        return {"ok": True, "path": name, "version": "missing", "text": ""}


def write_with_lock_held(project: Path, name: str, *, expected: str, text: str) -> dict:
    if name not in WRITABLE or not expected or len(text.encode("utf-8")) > _MAX_BYTES:
        raise ValueError("invalid_context_write")
    return _operate_file(project, "write", name, expected, text)


def _read_current(directory: Path, dir_fd: int, name: str, limit: int) -> bytes | None:
    """先頭から ``limit`` + 1 バイトまで（超えたかを呼び出し側が見る）。無ければ None。"""
    # The root and 0_KeyContext directory are pinned by the caller; the file handle
    # rejects symlinks, reparse points, hardlinks and nonregular entries.
    try:
        with os.fdopen(_open_file(directory, dir_fd, name, os.O_RDONLY), "rb") as stream:
            return stream.read(limit + 1)
    except FileNotFoundError:
        return None


def _operate_file(project: Path, command: str, name: str, expected: str, text: str) -> dict:
    with pinned_directory(project, Path("0_KeyContext"), create=command == "write") as (directory, dir_fd):
        current = _read_current(directory, dir_fd, name, _MAX_BYTES)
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


def _read_history(current: bytes | None) -> dict:
    """先頭から 128KiB までを返す。新しい順なので新しい側が読め、続き（古い側）があれば ``truncated`` で知らせる。"""
    data = current or b""
    truncated = len(data) > _MAX_BYTES
    # 途中で切った最後の 1 文字は落とし、途中の壊れた UTF-8 は従来どおり UnicodeError にする。
    text = codecs.getincrementaldecoder("utf-8")().decode(data[:_MAX_BYTES], final=not truncated)
    result = {"ok": True, "path": HISTORY, "text": text, "truncated": truncated}
    if truncated:
        result["note"] = "先頭の 128KiB だけを返しました。続き（より古い経緯）はファイルに残っています"
    return result


def _today() -> str:
    return datetime.date.today().isoformat()


def _append(project: Path, text: str) -> dict:
    """日付の見出しを付けた 1 件を history.md の先頭へ足す。既存のバイト列は改行コードも含めて変えない。"""
    with pinned_directory(project, Path("0_KeyContext"), create=True) as (directory, dir_fd):
        existing = _read_current(directory, dir_fd, HISTORY, _HISTORY_MAX_BYTES) or b""
        if len(existing) > _HISTORY_MAX_BYTES:
            raise ValueError("file_too_large")
        newline = "\r\n" if b"\r\n" in existing else "\n"
        body = text.replace("\r\n", "\n").strip()

        def block(date: str) -> bytes:
            return f"## {date}\n\n{body}\n\n".replace("\n", newline).encode("utf-8")

        # 先頭の日付の項目（その日付の見出しが続く範囲）に同じ 1 件があれば、やり直しとみなして足さない。
        if top := _HEADING.search(existing):
            end = next((m.start() for m in _HEADING.finditer(existing) if m.group(1) != top.group(1)), len(existing))
            if existing.find(block(top.group(1).decode()), 0, end) >= 0:
                return {"ok": True, "path": HISTORY, "changed": False}
        replace_file(directory, dir_fd, HISTORY, block(_today()) + existing)
        return {"ok": True, "path": HISTORY, "changed": True}
