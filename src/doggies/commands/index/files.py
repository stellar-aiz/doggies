"""個人索引の書き手、原資料の版と公開処理。パスの起点は CLI の現在の案件に固定する。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import sqlite3
import uuid
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PureWindowsPath

from doggies.commands import pinned_files
from doggies.commands import session_lock
from doggies.commands.index import database
from doggies.commands.index.database import Refused
from doggies.commands.session_lock import acquire_index_lock, pinned_directory
from doggies.domain.common import index_evidence
from doggies.domain.common.object_types import bundled_object_types, check_object, is_empty
from doggies.domain.common.tags import read_tag

DB_NAME = "main.sqlite3"
GUIDE = "MAINTENANCE.md"
_RECOVERY = "index-recovery.json"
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


def validate_owner(owner: str) -> None:
    if owner.count("@") != 1:
        raise Refused("invalid_owner")
    for part in owner.split("@"):
        _component(part)


def owners(project: Path) -> list[str]:
    """既存の共通目次を除き、公開候補の直下だけを列挙する。個々の読み取りで再度固定する。"""
    try:
        with pinned_directory(project, ROOT) as (directory, fd):
            return sorted(n for n in os.listdir(directory if os.name == "nt" else fd) if "@" in n)
    except FileNotFoundError:
        return []


def device_id() -> str:
    """端末内の識別子。同期先には公開版の照合用の値だけを残す。本人認証には使わない。"""
    base = session_lock._local_area_root() if os.name == "nt" else Path.home()
    folder = Path(".doggies/config")
    name = "index-device.json"
    data = pinned_files.read_document(base, folder, name)
    if data is None:
        try:
            pinned_files.publish_document(base, folder, name, {"id": uuid.uuid4().hex}, exclusive=True)
        except FileExistsError:
            pass
        data = pinned_files.read_document(base, folder, name)
    value = (data or {}).get("id")
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{32}", value):
        raise Refused("invalid_writer")
    return value


def _open(directory: Path, fd: int, name: str):
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    return os.fdopen(pinned_files.open_file(directory, fd, name, flags, check=_component), "rb")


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


def _parts(path: str) -> list[str]:
    parts = path.split("/")
    for part in parts:
        _component(part)
    if parts[0].casefold() == ".doggies":
        raise Refused("unsafe_path")
    return parts


def _folder_id(directory: Path, fd: int, kind: str) -> str | None:
    tag = _read(directory, fd, "TAG.md", database.MAX_BYTES)
    return read_tag(tag, bundled_object_types(), kind).id


def read_source(project: Path, path: str, limit: int, *, expected_id: str | None = None) -> bytes:
    """索引に登録できる案件内の原本だけを上限つきで読む。"""
    parts = _parts(path)
    try:
        with pinned_directory(project, Path(*parts[:-1])) as (directory, fd):
            if parts[0] == "2_Data":
                current_id = _folder_id(directory, fd, "data")
                if expected_id is not None and current_id != expected_id:
                    raise Refused("source_changed")
            data = _read(directory, fd, parts[-1], limit)
    except FileNotFoundError:
        data = None
    if data is None:
        raise Refused("source_missing")
    return data


def source_version(project: Path, path: str, stamps: dict | None = None) -> tuple[str, str, str, str | None]:
    parts = _parts(path)
    try:
        with pinned_directory(project, Path(*parts[:-1])) as (directory, fd):
            with _open(directory, fd, parts[-1]) as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
                if stamps is not None:
                    info = os.fstat(stream.fileno())
                    stamps[path] = [info.st_mode, info.st_size, info.st_mtime_ns]
                object_id = None
                if parts[:2] == ["1_Communication", "Minutes"] and path.endswith(".md"):
                    stream.seek(0)
                    object_id = read_tag(stream.read(database.MAX_BYTES), bundled_object_types(), "minutes").id
            if parts[0] in ("2_Data", "3_Work"):
                kind = "data" if parts[0] == "2_Data" else "work"
                if parts[:2] == ["3_Work", "Routine"]:
                    kind = "routine"
                object_id = _folder_id(directory, fd, kind)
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
    validate_owner(owner)
    try:
        with pinned_directory(project, ROOT / owner) as (directory, fd):
            return _snapshot(directory, fd)
    except FileNotFoundError:
        return None


def _verified_positions(project: Path, path: str, sources: dict[str, tuple[str, str | None]]) -> dict[str, str]:
    if path not in sources:
        raise Refused("undeclared_source")
    digest, object_id = sources[path]
    data = read_source(project, path, index_evidence.MAX_SOURCE, expected_id=object_id)
    if _digest(data) != digest:
        raise Refused("source_changed")
    return index_evidence.positions(path, data)


def cite(
    project: Path,
    owner: str,
    *,
    table: str,
    version: str,
    source: str,
    position: str,
    book: str,
    cell: str,
    image: bytes | None = None,
) -> dict:
    """表の出典と指定位置を原本で照合する。業務列や索引の値から採用額を推定しない。"""
    if cell and not book:
        raise Refused("invalid_input")
    sources = database.source_versions(image if image is not None else published(project, owner), owner, table, version)

    value = _verified_positions(project, source, sources).get(position)
    if value is None:
        raise Refused("invalid_location")
    result = dict(owner=owner, version=version, table=table, source=source, position=position, value=value)
    if book:
        if source.lower().endswith(".xlsx") or not book.lower().endswith(".xlsx"):
            raise Refused("invalid_location")
        if not index_evidence.explicit_use(value, book, cell, sources):
            raise Refused("unconfirmed_link")
        cells = _verified_positions(project, book, sources)
        result["book"] = book
        if cell:
            if cell not in cells:
                raise Refused("invalid_location")
            result.update(cell=cell, amount=cells[cell])
    return result


def read_guide(project: Path, owner: str) -> bytes | None:
    try:
        with pinned_directory(project, ROOT / owner) as (directory, fd):
            return _read(directory, fd, GUIDE, database.MAX_BYTES)
    except FileNotFoundError:
        return None


@dataclass(frozen=True)
class Publication:
    """利用者が確認した手順と、抽出時の原本の版。手順だけ先に反映された場合は DB のハッシュと異なる。"""

    previous: bytes | None
    guide: bytes
    digests: dict[str, str]
    scope: tuple[str, ...] = ()
    expected_stamps: dict | None = None
    rows_hash: str | None = None
    expected_image: bytes | None = None
    versions: dict | None = None

    def verify(self, project: Path, stamps: dict, source) -> None:
        if self.expected_stamps is not None and stamps != self.expected_stamps:
            raise Refused("source_changed")
        for path, digest in self.digests.items():
            if (
                self.versions
                and path in self.versions
                and self.versions[path][1]
                and self.versions[path][1] != source(path)[3]
            ):
                raise Refused("source_changed")
            if source(path)[2] != digest or source_version(project, path) != source(path):
                raise Refused("source_changed")


def recover_guide(project: Path, owner: str, image: bytes, approved: str) -> bytes | None:
    """自動更新中断時だけ旧手順に戻す。手書きの変更や別の公開版には触れない。"""
    database.check_writer(image, owner, device_id())
    with acquire_index_lock(project, owner), pinned_directory(project, ROOT / owner) as (directory, fd):
        guide = _read(directory, fd, GUIDE, database.MAX_BYTES)
        journal = _read(directory, fd, _RECOVERY, 2 * database.MAX_BYTES)
        if not journal or not guide:
            return guide
        entry = json.loads(journal)
        if not isinstance(entry, dict) or not isinstance(entry.get("previous"), str):
            raise Refused("version_conflict")
        if entry.get("image") != _digest(image):
            return guide
        previous = entry["previous"].encode()
        if entry.get("next") != _digest(guide) or _digest(previous) != approved:
            return guide
        if _snapshot(directory, fd) != image or _read(directory, fd, GUIDE, database.MAX_BYTES) != guide:
            raise Refused("version_conflict")
        pinned_files.replace_file(directory, fd, GUIDE, previous)
        pinned_files.unlink(directory, fd, _RECOVERY)
        return previous


def _publish(
    directory: Path, fd: int, before: bytes | None, guide: bytes | None, publication: Publication | None, image: bytes
) -> None:
    # 自動更新では DB が確定するまで旧手順を残す。手動提案では従来どおり新手順から再構築できる。
    automatic = publication is not None and publication.expected_image is not None
    if not publication or publication.guide == guide:
        pinned_files.replace_file(directory, fd, DB_NAME, image, check=_component)
        return
    if automatic and guide is not None and before is not None:
        journal = database.encode(
            {"image": _digest(before), "previous": guide.decode(), "next": _digest(publication.guide)}
        ).encode()
        pinned_files.replace_file(directory, fd, _RECOVERY, journal)
    pinned_files.replace_file(directory, fd, GUIDE, publication.guide)
    try:
        pinned_files.replace_file(directory, fd, DB_NAME, image, check=_component)
    except Exception:
        if (
            automatic
            and guide is not None
            and _snapshot(directory, fd) == before
            and _read(directory, fd, GUIDE, database.MAX_BYTES) == publication.guide
        ):
            pinned_files.replace_file(directory, fd, GUIDE, guide)
            pinned_files.unlink(directory, fd, _RECOVERY)
        raise
    if automatic and guide is not None:
        # すでに公開済み。掃除の失敗で公開失敗とはしない。
        try:
            pinned_files.unlink(directory, fd, _RECOVERY)
        except OSError:
            pass


def _object_rows(objects: Iterable[tuple[str, str, dict]]) -> Iterator[tuple[str, str, str, str]]:
    types = bundled_object_types()
    for kind, path, values in objects:
        _parts(path)
        if check_object(types, kind, values):
            raise Refused("invalid_object")
        properties = {k: values[k] for k in sorted(values) if k != "id" and not is_empty(values[k])}
        yield values["id"], kind, path, database.encode(properties)


def matches_objects(db: sqlite3.Connection, kind: str, objects: Iterable[tuple[str, str, dict]]) -> bool:
    """指定種別の全行がタグと一致するかを公開時と同じ形式で判定する。"""
    return database.matches_objects(db, (kind,), list(_object_rows(objects)))


def refresh_objects(
    project: Path,
    expected: str,
    objects: Iterable[tuple[str, str, dict]],
    *,
    kinds: tuple[str, ...] = (),
    observed: str | None = None,
) -> str:
    """本人の全件目録を（種別、案件相対パス、タグの値）の全件で置き換える。kinds 指定時は当該種別だけ。"""
    owner = owner_name()

    def prepare(before: bytes | None, guide: bytes | None) -> tuple[bytes, str]:
        return database.prepare_objects(before, owner, expected, device_id(), _object_rows(objects), kinds, observed)

    return _apply(project, owner, prepare)


def claim(project: Path, owner: str, expected: str) -> str:
    return _apply(project, owner, lambda before, guide: database.prepare_claim(before, owner, expected, device_id()))


def apply(project: Path, owner: str, request: dict, *, publication: Publication | None = None) -> str:
    if not isinstance(request, dict) or set(request) != {"expected", "sql", "catalog"}:
        raise Refused("invalid_input")

    def prepare(before: bytes | None, guide: bytes | None) -> tuple[bytes, str]:
        stamps: dict = {}

        @cache
        def source(path: str) -> tuple:
            return source_version(project, path, stamps)

        if publication and publication.expected_image is not None and publication.expected_image != before:
            raise Refused("version_conflict")
        if publication and publication.previous != guide:
            raise Refused("version_conflict")
        applied = publication.guide if publication else guide
        if applied is not None and len(applied) > database.MAX_BYTES:
            raise Refused("size_limit")
        maintenance = _digest(applied) if applied is not None else None

        def tracking_state(name: str) -> dict:
            state: dict = {"stamps": {p: stamps[p] for p in request["catalog"][name]["sources"]}}
            if publication and publication.scope:
                state.update(scope=publication.scope, approved=maintenance, rows_hash=publication.rows_hash)
            return state

        result = database.prepare_sql(before, owner, request, device_id(), source, maintenance, tracking_state)
        if publication:
            publication.verify(project, stamps, source)
        return result

    return _apply(project, owner, prepare, publication)


def _apply(
    project: Path,
    owner: str,
    prepare: Callable[[bytes | None, bytes | None], tuple[bytes, str]],
    publication: Publication | None = None,
) -> str:
    """ロック中に新しい版を作り、DB と手順書が変わっていない場合だけ公開する。"""
    validate_owner(owner)
    with acquire_index_lock(project, owner), pinned_directory(project, ROOT / owner, create=True) as (directory, fd):
        before = _snapshot(directory, fd)
        guide = _read(directory, fd, GUIDE, database.MAX_BYTES)
        image, version = prepare(before, guide)
        if _read(directory, fd, GUIDE, database.MAX_BYTES) != guide or _snapshot(directory, fd) != before:
            raise Refused("version_conflict")
        if image is not before:
            _publish(directory, fd, before, guide, publication, image)
        return version
