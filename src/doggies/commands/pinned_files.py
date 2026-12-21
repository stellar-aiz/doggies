"""固定したフォルダの中のファイルを、リンクを辿らずに開く・読む・書く・消す（Issue #388）。

フォルダは呼ぶ側が ``session_lock.pinned_directory`` で固定する。ここでは、その中の 1 ファイルを開いたハンドルで
通常ファイル・リンク数 1（Windows では再解析点でない）を確かめる（:func:`open_file`）。JSON の記録は厳密に読み
（:func:`read_document`。無いときだけ ``None``）、書くときは新規の排他作成か、一時ファイルからの原子的な置き換え
（:func:`publish_document`・:func:`replace_file`）にする。バイト列のまま読む :func:`read_optional` と、消す
:func:`unlink` も持つ。Husky と Doberman の記録、犬名を持たない ``index``・``work`` が同じ処理を使う。

Windows では拡張長の綴り（``paths.long_path``、#3296）で開き・置き換え・消すので、260 文字を超える記録も扱える。
置き換えの一時ファイルは、同じフォルダの中の短い名前（``.<16 進 8 桁>.tmp``、13 文字）にする。元の名前に接尾辞を
足す形だと、通常の綴りで扱う呼び出し側でフルパスが上限を超えた（#3255）。ドットで始まるので、フォルダを走査する
側は拾わない。置き換えに失敗したら、一時ファイルを消す。
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from doggies.commands.session_lock import pinned_directory
from doggies.paths import long_path

TEMPORARY = re.compile(r"\.[0-9a-f]{8}\.tmp")
TEMPORARY_CHARS = 13


class JournalError(RuntimeError):
    """記録を安全に読めない・書けない（名前・ファイルの種類・中身の形が不正）。"""


def check_name(name: str) -> None:
    """記録の名前の既定の検査（ASCII の名前に ``.json``・``.jsonl``・``.md``）。"""
    if not re.fullmatch(r"[a-zA-Z0-9_-]+\.(?:json|jsonl|md)", name):
        raise JournalError("invalid_filename")


def temporary_name() -> str:
    """同じフォルダの中で置き換えるための一時ファイルの名前（``TEMPORARY``）。"""
    return f".{uuid4().hex[:8]}.tmp"


def check_temporary(name: str) -> None:
    if not TEMPORARY.fullmatch(name):
        raise JournalError("invalid_filename")


def open_file(directory: Path, dir_fd: int, name: str, flags: int, *, check: Callable[[str], None] = check_name) -> int:
    """固定済みの ``directory`` の中の ``name`` を、リンクを辿らずに開く。``check`` は名前の検査。"""
    check(name)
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
            # 拡張長の綴りで開く（#3296）。指すファイルは通常の綴りと同じで、OPEN_REPARSE_POINT と属性の検査も効く。
            long_path(directory / name),
            0xC0000000 if writing else 0x80000000,
            3,
            None,
            # CREATE_NEW / OPEN_ALWAYS（履歴への追記は無ければ作る） / OPEN_EXISTING
            1 if flags & os.O_EXCL else 4 if flags & os.O_CREAT else 3,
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


def read_optional(
    directory: Path, dir_fd: int, name: str, *, check: Callable[[str], None] = check_name
) -> bytes | None:
    """固定済みのフォルダ内でリンクを辿らずに読む。ファイルが無ければ ``None``。"""
    try:
        with os.fdopen(open_file(directory, dir_fd, name, os.O_RDONLY, check=check), "rb") as stream:
            return stream.read()
    except FileNotFoundError:
        return None


def unlink(directory: Path, dir_fd: int, name: str) -> None:
    """固定済みのフォルダ内の ``name`` を消す（リンクなら、リンクそのものを消す）。無ければ ``FileNotFoundError``。"""
    if os.name == "nt":
        os.unlink(long_path(directory / name))
    else:
        os.unlink(name, dir_fd=dir_fd)


def read_document(project: Path, relative: Path, name: str) -> dict | None:
    """Strict JSON read; only actual absence is None, all other failures raise."""
    try:
        with pinned_directory(project, relative) as (directory, dir_fd):
            with os.fdopen(open_file(directory, dir_fd, name, os.O_RDONLY), "rb") as stream:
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
    refuse it rather than treating it as fresh. An existing destination is validated
    through its actual handle before :func:`replace_file` replaces it.
    """
    encoded = (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    with pinned_directory(project, relative, create=True) as (directory, dir_fd):
        if exclusive:
            with os.fdopen(open_file(directory, dir_fd, name, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "wb") as stream:
                stream.write(encoded)
            return
        try:
            os.close(open_file(directory, dir_fd, name, os.O_RDONLY))
        except FileNotFoundError:
            pass
        replace_file(directory, dir_fd, name, encoded)


def replace_file(
    directory: Path, dir_fd: int, name: str, data: bytes, *, check: Callable[[str], None] = check_name
) -> None:
    """固定済みのフォルダの 1 ファイルを、一時ファイルから原子的に置き換える。

    失敗したら元の中身が残り（#3019）、自分の一時ファイルを消す。``check`` は置き換える先の名前の検査。
    """
    check(name)
    temporary = temporary_name()
    fd = open_file(directory, dir_fd, temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, check=check_temporary)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == "nt":
            os.replace(long_path(directory / temporary), long_path(directory / name))
        else:
            os.replace(temporary, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        _discard_temporary(directory, dir_fd, temporary)
        raise


def _discard_temporary(directory: Path, dir_fd: int, temporary: str) -> None:
    """失敗した置き換えの一時ファイルを消す。消せなくても元の例外を隠さない（残っても走査は拾わない）。"""
    try:
        if os.name == "nt":
            os.unlink(long_path(directory / temporary))
        else:
            os.unlink(temporary, dir_fd=dir_fd)
    except OSError:
        pass
