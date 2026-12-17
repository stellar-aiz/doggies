"""個人索引の書き手、原資料の版と公開処理。パスの起点は CLI の現在の案件に固定する。"""

from __future__ import annotations

import hashlib
import os
import re
import socket
from functools import cache
from pathlib import Path, PureWindowsPath

from doggies.commands.doberman import records
from doggies.commands.index import database
from doggies.commands.index.database import Refused
from doggies.commands.session_lock import acquire_index_lock, pinned_directory
from doggies.domain.common.object_types import bundled_object_types
from doggies.domain.common.tags import read_tag

DB_NAME = "main.sqlite3"
GUIDE = "MAINTENANCE.md"
ROOT = Path(".doggies/index")


def _component(value: str) -> None:
    if (
        not value
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', value)
        or value.endswith((".", " "))
        or PureWindowsPath(value).is_reserved()
    ):
        raise Refused("unsafe_path")


def owner_name() -> str:
    # 環境変数から変更先を指定させない。本人認証には使用しない。
    try:
        if os.name == "nt":
            user = os.getlogin()
        else:
            import pwd

            user = pwd.getpwuid(os.geteuid()).pw_name
        host = socket.gethostname()
        for part in (user, host):
            _component(part)
    except (KeyError, OSError, Refused) as exc:
        raise Refused("invalid_owner") from exc
    if "@" in user or "@" in host:
        raise Refused("invalid_owner")
    return f"{user}@{host}"


def _open(directory: Path, fd: int, name: str):
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    return os.fdopen(records._open_file(directory, fd, name, flags, check=_component), "rb")


def _read(directory: Path, fd: int, name: str, limit: int) -> bytes | None:
    try:
        with _open(directory, fd, name) as stream:
            if os.fstat(stream.fileno()).st_size > limit:
                raise Refused("size_limit")
            data = stream.read(limit + 1)
            if len(data) > limit:
                raise Refused("size_limit")
            return data
    except FileNotFoundError:
        return None


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _source(project: Path, path: str) -> tuple[str, str, str, str | None]:
    parts = path.split("/")
    for part in parts:
        _component(part)
    if parts[0].casefold() == ".doggies":
        raise Refused("unsafe_path")
    try:
        with pinned_directory(project, Path(*parts[:-1])) as (directory, fd):
            with _open(directory, fd, parts[-1]) as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
                object_id = None
                if parts[:2] == ["1_Communication", "Minutes"] and path.endswith(".md"):
                    stream.seek(0)
                    object_id = read_tag(stream.read(database.MAX_BYTES), bundled_object_types(), "minutes").id
            if parts[0] in ("2_Data", "3_Work"):
                kind = "data" if parts[0] == "2_Data" else "work"
                if parts[:2] == ["3_Work", "Routine"]:
                    kind = "routine"
                tag = _read(directory, fd, "TAG.md", database.MAX_BYTES)
                object_id = read_tag(tag, bundled_object_types(), kind).id
    except FileNotFoundError as exc:
        raise Refused("source_missing") from exc
    # 同じフォルダの別ファイル、同じパスの別版は別の根拠。
    key = _digest(database.encode([object_id, path, digest]).encode())
    return key, path, digest, object_id


def _snapshot(directory: Path, fd: int) -> bytes | None:
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            with _open(directory, fd, DB_NAME + suffix):
                raise Refused("sidecar_present")
        except FileNotFoundError:
            pass
    return _read(directory, fd, DB_NAME, database.MAX_DB)


def published(project: Path, owner: str) -> bytes | None:
    try:
        with pinned_directory(project, ROOT / owner) as (directory, fd):
            return _snapshot(directory, fd)
    except FileNotFoundError:
        return None


def apply(project: Path, owner: str, request: dict) -> str:
    if not isinstance(request, dict) or set(request) != {"expected", "sql", "catalog"}:
        raise Refused("invalid_input")
    with acquire_index_lock(project, owner), pinned_directory(project, ROOT / owner, create=True) as (directory, fd):
        before = _snapshot(directory, fd)
        guide = _read(directory, fd, GUIDE, database.MAX_BYTES)

        @cache
        def source(path: str) -> tuple:
            return _source(project, path)

        with database.connection(before) as db:
            version = "missing" if before is None else database.validate(db, owner, check=True)
            if request["expected"] != version:
                raise Refused("version_conflict")
            image = database.update(db, owner, request, source, _digest(guide) if guide is not None else None)
        with database.connection(image) as reopened:
            version = database.validate(reopened, owner, check=True)
        if _read(directory, fd, GUIDE, database.MAX_BYTES) != guide or _snapshot(directory, fd) != before:
            raise Refused("version_conflict")
        records.replace_file(directory, fd, DB_NAME, image, check=_component)
        return version
