"""自動整備の入力の印。作業の区切りを決める振り分け設定だけを読み、入力資料の本文は開かない。

Windows では拡張長の綴り（``paths.long_path``）で調べ、260 文字を超える場所も印に入れる（#3667）。印のキーは
プロジェクト相対の posix パスで、拡張長の接頭辞を出さない。調べられなかったものは印 :data:`UNREADABLE` で記録して
走査を続け、印に入れなかったリンクと一緒に ``patrol_source_skipped`` としていまの RunLog に残す。
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from time import perf_counter

from doggies.commands.doberman import data_scan, definitions, maintenance, records, work_sources
from doggies.commands.project_maintenance import config_dir
from doggies.domain.doberman import maintenance as rules
from doggies.domain.doberman import work_tag
from doggies.paths import is_link, is_link_stat, long_path
from doggies.services.runlog import current_runlog

type Snapshot = dict[str, list[int]]
#: 調べられなかったフォルダ・ファイルの印（ディレクトリの ``[]``、ファイルの 3 要素と区別できる値。#3667）。
#: 読めるようになれば印が変わり、「変化あり」として整備される。
UNREADABLE = [-1]
_observed: ContextVar[dict[str, Snapshot] | None] = ContextVar("patrol_observed", default=None)


@contextmanager
def observing() -> Iterator[dict[str, Snapshot]]:
    """目次を作る段で確認した印を自動整備の台帳へ渡す。"""
    observations: dict[str, Snapshot] = {}
    token = _observed.set(observations)
    try:
        yield observations
    finally:
        _observed.reset(token)


def observe(project: Path, target: str) -> None:
    if (observations := _observed.get()) is not None:
        observations[target] = snapshot(project, target)


def _key(base: Path, path: Path) -> str:
    return path.relative_to(base).as_posix()


def _skipped(target: str, key: str, error: OSError | None = None) -> None:
    """印から外したもの（``error`` が無ければ辿らないリンク、あれば調べられなかったもの）を、いまの RunLog に
    名前で残す（値は残さない）。"""
    if (log := current_runlog()) is None:
        return
    log.event_sync(
        "patrol_source_skipped",
        stage="patrol",
        level="info" if error is None else "warning",
        target=target,
        path=key,
        reason="link" if error is None else "unreadable",
        error=None if error is None else type(error).__name__,
        errno=getattr(error, "errno", None),
        winerror=getattr(error, "winerror", None),
    )


def _unreadable(target: str, key: str, error: OSError, found: Snapshot) -> None:
    """読めた・変化なしとは扱わず、印 :data:`UNREADABLE` で記録して続ける（#3667）。"""
    found[key] = list(UNREADABLE)
    _skipped(target, key, error)


def _record(base: Path, target: str, path: Path, found: Snapshot) -> int:
    key = _key(base, path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return 0
    except OSError as error:
        _unreadable(target, key, error, found)
        return 1
    if is_link_stat(info):
        _skipped(target, key)
        return 1
    if stat.S_ISDIR(info.st_mode):
        found[key] = []  # 隠しファイル等で変わるディレクトリの更新日時は使わない
    else:
        found[key] = [info.st_mode, info.st_size, info.st_mtime_ns]
    return 0


def _input(target: str, name: str, top: bool, *, folder: bool) -> bool:
    if name.startswith("."):
        return False
    if folder:
        return not (target == "work" and top and (name.startswith("_") or name == "Routine"))
    if records.is_temporary(name):
        return False
    if top and rules.is_file_name(name):
        return True
    if target == "minutes":
        return name.endswith(".md") and not (top and name == "INDEX.md")
    if target == "work":
        return not top
    return (not top and name == data_scan.TAG_NAME) or not data_scan._skipped(name, top)


def _file_stamp(entry: os.DirEntry[str]) -> list[int]:
    return _stamp(entry.name, entry.stat(follow_symlinks=False))


def _stamp(name: str, info: os.stat_result) -> list[int]:
    mode = info.st_mode
    # CPython の Windows lstat は実行形式の拡張子に実行ビットを補う。列挙結果にも同じビットを付けて台帳と揃える。
    if os.name == "nt" and name.lower().endswith((".exe", ".bat", ".cmd", ".com")):
        mode |= 0o111
    return [mode, info.st_size, info.st_mtime_ns]


def _work_snapshot(base: Path, folder: Path, place: str, found: Snapshot) -> int:
    prefix = _key(base, folder)
    tag = folder / work_tag.TAG_NAME
    skipped = _record(base, "work", tag, found)
    tagged = _key(base, tag) in found

    def failed(path: str, error: OSError | None) -> None:
        nonlocal skipped
        skipped += 1
        key = f"{prefix}/{path}" if path else prefix
        if error is None:
            _skipped("work", key)
        else:
            _unreadable("work", key, error, found)

    def record(path: str, info: os.stat_result) -> None:
        key = f"{prefix}/{path}"
        if stat.S_ISDIR(info.st_mode) or tagged:
            found[key] = []
        else:
            found[key] = _stamp(path, info)

    result = work_sources.inventory(folder, record, shallow=tagged, skipped=failed)
    if result.limit_reached:
        work_sources.log_limit(place, result.files, current_runlog())
    return skipped


def _walk(base: Path, root: Path, target: str, found: Snapshot) -> int:
    """Windows では列挙時の情報で印を作る。リンクを辿らず、列挙できないフォルダに印を残す。"""
    root_key = _key(base, root)
    found[root_key] = []
    try:
        work_places = _places_for_snapshot(base, root) if target == "work" else set()
    except OSError as error:
        _unreadable(target, root_key, error, found)
        return 1
    return _walk_places(base, root, target, found, work_places)


def _places_for_snapshot(base: Path, root: Path) -> set[str]:
    from doggies.commands.doberman.work_tags import _places

    return set(_places(root, [], maintenance.read(base, "work").classifier))


def _walk_places(base: Path, root: Path, target: str, found: Snapshot, work_places: set[str]) -> int:
    root_key = _key(base, root)
    pending = [(str(root), root_key)]
    skipped = 0
    while pending:
        directory, parent_key = pending.pop()
        place = parent_key[len(root_key) + 1 :]
        if place in work_places:
            skipped += _work_snapshot(base, Path(directory), place, found)
            continue
        top = parent_key == root_key
        skipped += _walk_directory(directory, parent_key, top, target, found, pending)
    return skipped


def _walk_directory(directory, parent_key, top, target, found, pending) -> int:
    skipped = 0
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                name = entry.name
                key = f"{parent_key}/{name}"
                try:
                    folder = entry.is_dir(follow_symlinks=False)
                    if not _input(target, name, top, folder=folder):
                        continue
                    if entry.is_symlink() or entry.is_junction():
                        _skipped(target, key)
                        skipped += 1
                    elif folder:
                        if target == "work":
                            found[key] = []
                        pending.append((entry.path, key))
                    else:
                        found[key] = _file_stamp(entry)
                except FileNotFoundError:
                    continue
                except OSError as error:
                    _unreadable(target, key, error, found)
                    skipped += 1
    except OSError as error:
        _unreadable(target, parent_key, error, found)
        skipped += 1
    return skipped


def snapshot(project: Path, target: str) -> Snapshot:
    started = perf_counter()
    base = Path(long_path(project))
    root = base / maintenance.TARGET_DIRS[target]
    found: Snapshot = {}
    skipped = 0

    def safe(path: Path) -> bool:
        return all(not is_link(part) for part in path.parents if part.is_relative_to(base)) and not is_link(path)

    definition = base / definitions.DEFINITIONS_RELDIR / f"{target}.md"
    if safe(definition):
        skipped += _record(base, target, definition, found)
    config = base / config_dir(target)
    if safe(config) and config.is_dir():
        for path in config.iterdir():
            if rules.is_file_name(path.name):
                skipped += _record(base, target, path, found)
    if safe(root) and root.is_dir():
        skipped += _walk(base, root, target, found)
    if (log := current_runlog()) is not None:
        log.event_sync(
            "patrol_sources_scanned",
            stage="patrol",
            target=target,
            entries=len(found),
            skipped=skipped,
            elapsed_ms=round((perf_counter() - started) * 1000),
        )
    return found
