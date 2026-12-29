"""作業とルーチンのタグを、型の定義（``core/object_types.yaml``）どおりに読み書きする（Issue #91）。

タグの読み書きは共有の ``read_tag``・``write_tag``（``domain/common/tags.py``）、ID の発行は
``utils/object_id.new_id`` に任せ、ここはタグの置き場と、読んだ後に書き換えられていたら書かない
（``records.replace_if_unchanged``）ことだけを持つ。大きさの上限も共有の ``read_tag`` が持つ。

- 作業のタグ ``3_Work/<作業>/TAG.md``: ``work start`` が書く（``commands/work/start.py``）
- ルーチンのタグ ``3_Work/Routine/<名前>/TAG.md``: ``id`` と ``name``。定義 ``SKILL.md`` には ``description`` などの
  型に無いキーがあるので、タグは定義の隣の ``TAG.md`` に置く。``SKILL.md`` には触らない。無ければ ID を発行して書き、
  あれば変えない
"""

from __future__ import annotations

import os
import stat
from datetime import datetime
from pathlib import Path

from doggies.commands import pinned_files
from doggies.assets import SKILL_LEAF_RE
from doggies.commands.doberman import records
from doggies.commands.session_lock import SessionLockError, pinned_directory
from doggies.domain.common.object_types import Rejection, bundled_object_types
from doggies.domain.common.tags import TAG_NAME, TagFile, read_tag, write_tag
from doggies.paths import WORK_DIR
from doggies.utils.object_id import new_id

ROUTINE_FILE = "SKILL.md"
ROUTINE_DIR = WORK_DIR / "Routine"


def read(data: bytes | None, type_name: str) -> TagFile:
    """タグのファイル（無ければ ``None``）を同梱の型の定義で読む。大きすぎれば ``rejected``（``too_large``）。"""
    return read_tag(data, bundled_object_types(), type_name)


def started_at(stamp: str) -> str:
    """刻印 ``YYYYMMDD_HHMM`` を地方時として、時差つきの日時にする（型の定義の日時の書き方）。"""
    return datetime.strptime(stamp, "%Y%m%d_%H%M").astimezone().isoformat(timespec="minutes")


def _has_definition(directory: Path, dir_fd: int) -> bool:
    try:
        # Windows は dir_fd を使えない。pinned_directory がフォルダの鎖を差し替えから守っているので、パスで確かめる
        info = (
            (directory / ROUTINE_FILE).lstat()
            if os.name == "nt"
            else os.stat(ROUTINE_FILE, dir_fd=dir_fd, follow_symlinks=False)
        )
    except FileNotFoundError:
        return False
    return stat.S_ISREG(info.st_mode)


def routine_id(project: Path, name: str, *, issue: bool) -> tuple[str | None, str]:
    """ルーチンの ID と結果の名前。``issue`` のときだけ、タグが無いか ID が空なら発行して書く。

    結果は ``kept``（もう ID がある）/ ``created``（発行して書いた）/ ``absent``（ID が無く書かなかった）/
    ``invalid_routine_name`` / ``missing``（定義 ``SKILL.md`` が無い）/ タグが型の定義に合わない理由
    （``unknown_key``・``bad_id``・``invalid_yaml`` など。書き換えない）/ ``no_head``（``TAG.md`` に先頭の塊が無い。
    書き換えない）/ ``tag_changed``（読んだ後に書き換えられた。書かない）/ ``SessionLockError`` などの例外の型。
    """
    if not SKILL_LEAF_RE.fullmatch(name):
        return None, "invalid_routine_name"
    try:
        with pinned_directory(project, ROUTINE_DIR / name) as (directory, dir_fd):
            if not _has_definition(directory, dir_fd):
                return None, "missing"
            data = pinned_files.read_optional(directory, dir_fd, TAG_NAME)
            tag = read(data, "routine")
            if tag.state == "rejected":
                return None, tag.problems[0].reason
            if tag.state == "no_head":
                return None, "no_head"
            if tag.id:
                return tag.id, "kept"
            if not issue:
                return None, "absent"
            issued = new_id("routine")
            new = write_tag(data, bundled_object_types(), "routine", {"id": issued, "name": name})
            if isinstance(new, Rejection):
                return None, new.reason
            # 読んだ後に誰かが書き換えていたら書かない（同時に 2 つ発行して先の ID を消さない）
            refused = records.replace_if_unchanged(directory, dir_fd, TAG_NAME, data, new)
            return (issued, "created") if refused is None else (None, refused)
    except FileNotFoundError:
        return None, "missing"
    except (SessionLockError, records.JournalError, OSError) as exc:
        return None, type(exc).__name__


def run_routine_id(name: str) -> dict:
    """``doggies work routine-id`` の 1 回。結果は RunLog の ``work_routine_id`` に残す。"""
    from doggies.services.runlog import RunLog

    project = Path.cwd()
    with RunLog(cwd=project, dog="work", run_kind="routine-id") as log:
        issued, result = routine_id(project, name, issue=True)
        log.event_sync("work_routine_id", stage="work", result=result, id=issued)
        if issued is None:
            log.mark_failed(result)
    return {"routine": name, "id": issued, "result": result}
