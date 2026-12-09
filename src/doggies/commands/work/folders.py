"""作業フォルダの規則: 版の列挙、最初のファイル（納品済みの判定）、続きの土台の版、作業フォルダの判定、
``TAG.md`` の読み取り（#3699）。

``work find``・``work start`` と、Doberman の整備（目次・振り分け・タグの補完）が同じこの規則を使う。
リンク（reparse point）は辿らない。
"""

from __future__ import annotations

import os
import stat
from collections import deque
from collections.abc import Callable, Iterator
from pathlib import Path

from doggies.commands.doberman import records
from doggies.commands.session_lock import pinned_directory
from doggies.domain.doberman import work_tag
from doggies.paths import WORK_DIR, is_link_stat, is_reparse_point, warn_link_check_failed
from doggies.services.runlog import current_runlog

type Entry = tuple[str, os.stat_result]
type Skipped = Callable[[str, OSError | None], None]


def _info(root: Path, entry: os.DirEntry[str], path: str, skipped: Skipped | None) -> os.stat_result | None:
    try:
        info = entry.stat(follow_symlinks=False)
    except FileNotFoundError:
        if skipped is None:
            raise
        return None
    except OSError as error:
        if skipped is not None:
            skipped(path, error)
        elif (log := current_runlog()) is not None:
            log.record_link_check_failed(root / path, error)
        else:
            warn_link_check_failed(root / path, error)
        return None
    if is_link_stat(info):
        if skipped is not None:
            skipped(path, None)
        return None
    return info


def children(
    root: Path, parent: str, skipped: Skipped | None, *, names: Callable[[str], object] | None = None
) -> Iterator[Entry]:
    try:
        with os.scandir(root / parent) as stream:
            for entry in sorted(stream, key=lambda e: e.name):
                if entry.name.startswith(".") or (names and not names(entry.name)):
                    continue
                path = f"{parent}/{entry.name}" if parent else entry.name
                if (info := _info(root, entry, path, skipped)) is not None:
                    yield path, info
    except OSError as error:
        if skipped is None:
            raise
        skipped(parent, error)


def versions(root: Path, skipped: Skipped | None, *, discard_empty_latest: bool = False) -> list[str]:
    versions = sorted(
        (p for p, info in children(root, "", skipped, names=work_tag._VERSION.fullmatch) if stat.S_ISDIR(info.st_mode)),
        key=lambda v: (int(v[1:]), v),
    )
    if discard_empty_latest:
        while len(versions) > 1 and first_file(root, versions[-1], skipped) is None:
            versions.pop()
    return versions


def first_file(root: Path, parent: str, skipped: Skipped | None) -> Entry | None:
    """空ディレクトリだけの版は従来どおり目次に載せない。最初のファイルで止める。"""
    pending = deque([parent])
    while pending:
        for path, info in children(root, pending.popleft(), skipped):
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            else:
                return path, info
    return None


def delivered(root: Path, version: str) -> bool:
    """版の ``outputs/`` にファイルがある（納品済み）。``outputs/`` が無い・フォルダでない版（旧来の置き場・作りかけ）は
    納品していない。"""
    try:
        return first_file(root, f"{version}/outputs", None) is not None
    except (FileNotFoundError, NotADirectoryError):
        return False


def seed(project: Path, folder: str | None) -> str | None:
    """続きの土台の版（project 相対）。作業フォルダの、``outputs/`` にファイルがある最も新しい版。無ければ ``None``。

    ``work start`` と ``work find`` が同じこの選び方を使う（#81）。旧来の置き場（``outputs/`` が無く版の直下に
    成果物がある版）は土台にしない。
    """
    if folder is None:
        return None
    root = project / folder
    return next((f"{folder}/{v}" for v in reversed(versions(root, None)) if delivered(root, v)), None)


def is_work_folder(folder: Path) -> bool:
    """直下に ``TAG.md``・``v{n}/`` のどちらかを持つ（= 作業の本体で、月・年のフォルダではない）。

    名前が月・年の形のフォルダを、月・年のフォルダとして扱うか、作業として扱うかの唯一の判定（移動と走査が使う）。
    """
    for child in folder.iterdir():
        if is_reparse_point(child):
            continue
        if child.name == work_tag.TAG_NAME and child.is_file():
            return True
        if work_tag._VERSION.fullmatch(child.name) and child.is_dir():
            return True
    return False


def read_tag(project: Path, place: str) -> bytes | None:
    """``TAG.md`` をリンクを辿らずに読む。無ければ ``None``。"""
    with pinned_directory(project, WORK_DIR / place) as (directory, dir_fd):
        return records.read_optional(directory, dir_fd, work_tag.TAG_NAME)
