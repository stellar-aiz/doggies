"""Doberman が書くタグのファイルの置き方（読み直しての確認・パスの長さ）。

会話の記録の読み書きは Husky と共有する（``conversation_history.read_record`` / ``write_record``、Issue #412）。
ファイルを開く・記録を読む・置き換える処理は Husky と共有する（``commands/pinned_files.py``、Issue #388）。
利用者が別のアプリで開くファイルのパスが上限に収まるかは ``fits`` で、LLM を呼ぶ前に確かめる（#3255）。
"""

from __future__ import annotations
import re
import os
from collections.abc import Callable
from pathlib import Path
from doggies.commands.session_lock import pinned_directory
from doggies.commands import pinned_files
from doggies.commands.pinned_files import JournalError, check_name


class Mismatch(JournalError):
    """書いた・退避したファイルを読み直したら、書いたつもりの中身と違った。

    メッセージは理由の名前（``backup_mismatch``・``verify_mismatch``）で、タグの ``_safe`` がそのまま失敗の理由にする。
    """


#: Windows の通常のパス（``\\?\`` を付けない）で、ファイルを開けるフルパスの長さの上限（MAX_PATH の 260 から終端の 1）。
WINDOWS_MAX_PATH = 259
#: 書き込み先のパスが長すぎて書けないときの理由の名前（#3255）。
PATH_TOO_LONG = "path_too_long"
#: 以前の形の一時ファイル（``<名前>.<32 桁>.tmp``）。もう作らないが、中断で残ったものを走査で拾わない（#3255）。
_LEGACY_TEMPORARY = re.compile(r".+\.(?:md|json)\.[0-9a-f]{32}\.tmp")


def is_temporary(name: str) -> bool:
    """置き換えの一時ファイルの名前か（今の短い形と、以前の形）。フォルダを走査する側が対象から除く。"""
    return bool(pinned_files.TEMPORARY.fullmatch(name) or _LEGACY_TEMPORARY.fullmatch(name))


def fits(directory: Path, name: str) -> bool:
    """``directory`` の中で ``name`` を作る・置き換える（一時ファイルを含む）ときのフルパスが、上限に収まるか。

    Windows 以外では常に真。Windows では、書き込み先と一時ファイルの長いほうが ``WINDOWS_MAX_PATH`` 以下か。
    """
    if os.name != "nt":
        return True
    folder = os.path.abspath(directory)
    return len(folder) + 1 + max(len(name), pinned_files.TEMPORARY_CHARS) <= WINDOWS_MAX_PATH


def _keep(project: Path, relative: Path, name: str, data: bytes, *, check: Callable[[str], None] = check_name) -> None:
    """``data`` を新しいファイルとして書き、読み直して確かめる（タグの退避）。同じ内容が既にあれば何もしない。

    同じ名前で中身の違うファイルがある・書いた後に読み直して違えば ``Mismatch("backup_mismatch")``。
    """
    with pinned_directory(project, relative, create=True) as (directory, dir_fd):
        try:
            fd = pinned_files.open_file(directory, dir_fd, name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, check=check)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        if pinned_files.read_optional(directory, dir_fd, name, check=check) != data:
            raise Mismatch("backup_mismatch")


def replace_if_unchanged(
    directory: Path,
    dir_fd: int,
    name: str,
    before: bytes | None,
    data: bytes,
    *,
    check: Callable[[str], None] = check_name,
) -> str | None:
    """今の中身が読んだときのまま（``before``。無かったなら ``None``）のときだけ ``data`` に置き換える。

    タグの書き込みに使う。書いたら ``None``、書かなかったら理由の名前: ``unchanged``（もう ``data`` と同じ）・
    ``tag_changed``（読んだ後に誰かが書き換えた。利用者が直した中身を上書きしない）。置き換えた後に読み直して
    違えば ``Mismatch("verify_mismatch")``。
    """
    current = pinned_files.read_optional(directory, dir_fd, name, check=check)
    if current == data:
        return "unchanged"
    if current != before:
        return "tag_changed"
    pinned_files.replace_file(directory, dir_fd, name, data, check=check)
    if pinned_files.read_optional(directory, dir_fd, name, check=check) != data:
        raise Mismatch("verify_mismatch")
    return None
