"""議事録ファイルの置き場所・列挙・並び順・原文の読み取り・本文の版（LLM 不使用、読み取り専用）。

確認済みかどうかは扱わない（``minutes_ledger.py``。ここから import しない）。

目次は ``.doggies/index/minutes/`` にだけ置くので、``Minutes/`` の中の ``.md`` はどの名前でも議事録として数える
（#3493・#20）。ただし直下の ``MAINTENANCE.md``（大文字と小文字を区別しない）はフォルダ構成で、これも数えない（#3393）。
先頭の frontmatter（``generated_by`` を含む）でも外さない。消し忘れた以前の目次 ``Minutes/INDEX.md`` も議事録として
数える（#35）。議事録にしない理由は ``minutes_exclusion`` が 1 か所で決め、移動の側（``minutes_bury``・``bury``）も
同じ理由を使う。
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path

from doggies.commands.doberman import records
from doggies.commands.doberman.chat_lock import SessionLockError, pinned_directory
from doggies.domain.common.object_types import bundled_object_types
from doggies.domain.common.tags import read_tag
from doggies.domain.doberman.maintenance import is_file_name as is_maintenance_file
from doggies.paths import is_link

MINUTES_RELDIR = Path("1_Communication") / "Minutes"

_DATED = re.compile(r"(\d{8})_(?:(\d{4})_)?")


def order_key(name: str) -> tuple:
    """古い順の並び。日付・時刻で並べ、時刻の無い旧形式は同日の前、日付の無い名前は最も新しい扱い。"""
    match = _DATED.match(name)
    if match is None:
        return (1, "", "", name)
    return (0, match[1], match[2] or "", name)


def minutes_exclusion(name: str, *, top: bool) -> str | None:
    """議事録の候補にしないファイルの理由の名前（``Minutes/`` を歩く側と移動の側が共有する、#29）。候補なら ``None``。

    ``maintenance_file``（直下の ``MAINTENANCE.md``、#3393）・``not_minutes``（``.md`` でない）。名前と中身では
    外さない（#35）。ドットで始まるもの・リンク・フォルダと、議事録の隣の PDF は、扱いが呼び出し側で違うので
    先に扱ってから呼ぶ。
    """
    if top and is_maintenance_file(name):
        return "maintenance_file"
    return None if name.endswith(".md") else "not_minutes"


def find_minutes(root: Path, project: Path, on_error: Callable[[OSError], None] | None = None):
    """Discover archived minutes, pruning hidden directories, directory links and MAINTENANCE.md.

    中を一覧できないフォルダは飛ばし、``on_error`` があれば渡す（``Path.walk`` と同じ。``root`` が無い場合も渡す）。
    """
    if not root.resolve().is_relative_to(project.resolve()):
        return
    for directory, folders, names in root.walk(on_error=on_error):
        folders[:] = [name for name in folders if not name.startswith(".") and not is_link(directory / name)]
        for name in names:
            path = directory / name
            if name.startswith(".") or not path.resolve().is_relative_to(root.resolve()):
                continue
            if minutes_exclusion(name, top=directory == root) is None:
                yield path


class SourceUnreadable(Exception):
    """議事録の原文を読めない。``reason`` は理由の名前（パスや内容は含めない）。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def read_checked(project: Path, relative: str) -> tuple[str, str]:
    """議事録の原文と本文の版を、同じ 1 回の読み取りから返す。

    場所・リンク・大きさ（128 KiB まで）・文字コードを確かめ、読めなければ ``SourceUnreadable``。
    """
    path = Path(relative)
    if not path.is_relative_to(MINUTES_RELDIR) or ".." in path.parts:
        raise SourceUnreadable("path_outside_minutes")
    if path.suffix != ".md" or is_maintenance_file(path.name):
        raise SourceUnreadable("not_minutes")
    try:
        with pinned_directory(project, path.parent) as (directory, fd):
            # Existing minutes names may be Japanese. The filename is a single
            # component and the opened file must be regular with no links.
            with os.fdopen(
                records._open_file(directory, fd, path.name, os.O_RDONLY, check=lambda _: None), "rb"
            ) as stream:
                data = stream.read(128 * 1024 + 1)
        if len(data) > 128 * 1024:
            raise SourceUnreadable("minutes_too_large")
        return data.decode("utf-8-sig"), body_version(data)
    except (OSError, ValueError, records.JournalError, SessionLockError) as exc:
        raise SourceUnreadable(type(exc).__name__) from exc


def read_source(project: Path, relative: str) -> dict:
    try:
        text, _ = read_checked(project, relative)
    except SourceUnreadable as exc:
        return {"ok": False, "reason": exc.reason}
    return {"ok": True, "path": relative, "text": text}


def body_version(data: bytes) -> str:
    """議事録の本文（先頭のタグの塊を除く。塊の境は共有の ``read_tag``）のハッシュ。タグを書いても変わらない。"""
    head_end = read_tag(data, bundled_object_types(), "minutes").head_end
    body = data[head_end:].decode("utf-8").removeprefix("\ufeff")
    return sha256(body.encode("utf-8")).hexdigest()
