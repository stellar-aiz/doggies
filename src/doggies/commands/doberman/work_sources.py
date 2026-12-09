"""作業 1 件のファイル一覧・タグ原文・構成を、目次と振り分けへ渡す。"""

from __future__ import annotations

import os
import stat
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from doggies.commands.doberman import records
from doggies.commands.work import folders
from doggies.commands.work.folders import Entry, Skipped
from doggies.domain.common.object_types import bundled_object_types
from doggies.domain.doberman import tag as tag_rules
from doggies.domain.doberman import work_tag
from doggies.paths import WORK_DIR, long_path
from doggies.services.runlog import RunLog


@dataclass(frozen=True)
class WorkSource:
    entries: tuple[tuple[str, int], ...]
    raw: bytes | None
    tag: tag_rules.Tag  # Doberman の整備と同じ読み方で読んだタグ（``_read_tag``）
    shape: work_tag.Shape
    limit_reached: bool


def _output_folder(root: Path, versions: list[str], skipped: Skipped | None) -> str:
    if versions:
        for path, info in folders.children(root, versions[-1], skipped, names=lambda name: name == "outputs"):
            if stat.S_ISDIR(info.st_mode):
                return path
    return ""


def _walk(work_dir: Path, *, shallow: bool, skipped: Skipped | None = None) -> Iterator[Entry]:
    """最新版の成果物を先に返し、残りは幅優先。"""
    root = Path(long_path(work_dir))
    versions = folders.versions(root, skipped, discard_empty_latest=not shallow)
    shallow_folders = set(versions) | {f"{v}/outputs" for v in versions}
    priority = _output_folder(root, versions, skipped)
    queue = deque([""])
    output_dirs = []
    if priority:
        for path, info in folders.children(root, priority, skipped):
            if stat.S_ISDIR(info.st_mode):
                output_dirs.append((path, info))
            else:
                yield path, info
    while queue:
        parent = queue.popleft()
        children = output_dirs if priority and parent == priority else folders.children(root, parent, skipped)
        for path, info in children:
            if stat.S_ISDIR(info.st_mode):
                yield path, info
                if not shallow or path in shallow_folders:
                    queue.append(path)
            elif path != tag_rules.TAG_NAME and ("/" in path or not records.is_temporary(path)):
                yield path, info


@dataclass(frozen=True)
class InventoryResult:
    files: int
    limit_reached: bool


def inventory(
    work_dir: Path, visit: Callable[[str, os.stat_result], None], *, shallow: bool, skipped: Skipped | None = None
) -> InventoryResult:
    """選んだ項目を順に渡す。資料の上限に達したら、次のファイルを探さずに止める。"""
    files = 0
    for path, info in _walk(work_dir, shallow=shallow, skipped=skipped):
        visit(path, info)
        if not stat.S_ISDIR(info.st_mode):
            files += 1
            if not shallow and files == work_tag.MAX_LISTED_FILES:
                return InventoryResult(files, True)
    return InventoryResult(files, False)


def _index_outputs(root: Path, latest: str) -> Iterator[tuple[str, int]]:
    # 目次に必要なのは名前だけ。成果物が 200 件超でも全件のサイズや日時は調べない。
    for name, folder in _names(root / latest):
        path = f"{latest}/{name}"
        if not folder:
            yield path, 0
        elif name == "outputs":
            direct = False
            for filename, directory in _names(root / path):
                if not directory:
                    direct = True
                    yield f"{path}/{filename}", 0
            if not direct and (nested := folders.first_file(root, path, None)):
                yield nested[0], 0


def _names(directory: Path) -> Iterator[tuple[str, bool]]:
    with os.scandir(directory) as stream:
        for entry in stream:
            if entry.name.startswith(".") or entry.is_symlink() or entry.is_junction():
                continue
            yield entry.name, entry.is_dir(follow_symlinks=False)


def _index_shape(root: Path, name: str, entries: list[tuple[str, int]]) -> work_tag.Shape:
    """目次に使う版と成果物名を揃える。200 件の資料から漏れた版も残す。"""
    known = dict(entries)
    for version in folders.versions(root, None):
        if not any(path.startswith(f"{version}/") for path in known):
            witness = folders.first_file(root, version, None)
            if witness:
                path, info = witness
                known[path] = info.st_size
    machine = work_tag.shape(name, list(known.items()))
    if machine.latest:
        known.update(_index_outputs(root, machine.latest))
    return work_tag.shape(name, list(known.items()))


def _read_tag(raw: bytes | None) -> tag_rules.Tag:
    """作業の ``TAG.md`` を、Doberman の整備と同じ読み方（上限・型の定義・状態の分け方）で読む。"""
    return tag_rules.read(raw, bundled_object_types(), "work", bare_is_absent=False)


def log_limit(place: str, listed: int, log: RunLog | None) -> None:
    if log is not None:
        log.event_sync("work_scan_truncated", stage="patrol", file=place, listed=listed)


def read(project: Path, place: str) -> WorkSource:
    """``3_Work`` 相対の作業を読み、タグ原文と一覧から決まる構成を返す。

    整備済み（Doberman の整備から見て ``complete``。ID と話題がある）の作業は、資料のために深く走査しない。
    """
    folder = WORK_DIR / place
    raw = folders.read_tag(project, place)
    tag = _read_tag(raw)
    complete = tag.state == "complete"
    entries: list[tuple[str, int]] = []

    def collect(path: str, info: os.stat_result) -> None:
        if not stat.S_ISDIR(info.st_mode):
            entries.append((path, info.st_size))

    result = inventory(project / folder, collect, shallow=complete)
    if complete and not entries:
        for path, info in _walk(project / folder, shallow=False):
            if not stat.S_ISDIR(info.st_mode):
                entries.append((path, info.st_size))
                break
    machine = work_tag.shape(folder.name, entries)
    if complete or result.limit_reached:
        machine = _index_shape(Path(long_path(project / folder)), folder.name, entries)
    return WorkSource(tuple(entries), raw, tag, machine, result.limit_reached)
