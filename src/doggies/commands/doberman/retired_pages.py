"""旧4目次だけを対象に、調査と選択削除で同じ安全条件を評価する。"""

import hashlib
import os
import re
from pathlib import Path

from doggies.commands import pinned_files
from doggies.commands.doberman import object_catalog
from doggies.commands.index import database, files, shared
from doggies.commands.session_lock import pinned_directory
from rich.console import Console
from doggies.domain.doberman import index_page

RULE = 6
ID = re.compile(r"r6:(minutes|work|data|routine):([0-9a-f]{64})")
KINDS = ("minutes", "work", "data", "routine")


def _verified(project: Path, kind: str, data: bytes) -> None:
    """原本から旧形式を再現し、全書き手の公開版も原本と照合する。"""
    if not index_page.is_generated(data.decode("utf-8")):
        raise database.Refused("not_generated")
    tags = object_catalog.collect(project, (kind,))
    rows = [index_page.Row(path, values) for _, path, values in tags]
    if index_page.legacy_bytes(kind, rows) != data:
        raise database.Refused("edited_or_stale")
    with shared.object_reader(project):
        pass
    owners = files.owners(project)
    if files.owner_name() not in owners:
        raise database.Refused("migration_unconfirmed")
    for owner in owners:
        image = files.published(project, owner)
        if image is None:
            raise database.Refused("migration_unconfirmed")
        database.read(image, owner, "check")
        with database.object_reader(image, owner, None) as db:
            if not files.matches_objects(db, kind, tags):
                raise database.Refused("migration_unconfirmed")
    if owners != files.owners(project):
        raise database.Refused("owners_changed")


def _read(directory: Path, fd: int, confirmed: bool = True) -> tuple[bytes, str]:
    names = os.listdir(directory if os.name == "nt" else fd)
    if index_page.NAME not in names:
        raise FileNotFoundError
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(pinned_files.open_file(directory, fd, index_page.NAME, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not confirmed:
            raise database.Refused("legacy_clients_unconfirmed")
        if info.st_size > database.MAX_DB:
            raise database.Refused("too_large")
        data = stream.read(database.MAX_DB + 1)
        if len(data) != info.st_size:
            raise database.Refused("changed")
    digest = hashlib.sha256(data)
    digest.update(str((info.st_dev, info.st_ino, info.st_mtime_ns)).encode())
    return data, digest.hexdigest()


def inspect_page(project: Path, kind: str, confirmed: bool, selected: str | None = None) -> tuple[str, dict]:
    """selected を伴うときだけ削除する。確認を永続化せず適用時にも必須にする。"""
    if kind not in KINDS:
        return "kept", {"id": selected, "rule": RULE, "reason": "path_not_allowed"}
    path = Path(index_page.page_path(kind))
    entry: dict = {"id": selected or f"r6:{kind}", "rule": RULE, "path": path.as_posix()}
    try:
        with pinned_directory(project, path.parent.parent) as (root, root_fd):
            if kind not in os.listdir(root if os.name == "nt" else root_fd):
                raise FileNotFoundError
        with pinned_directory(project, path.parent) as (parent, fd):
            data, token = _read(parent, fd, confirmed)
            entry["size_bytes"] = len(data)
            ident = f"r6:{kind}:{token}"
            if selected is not None and selected != ident:
                raise database.Refused("changed")
            _verified(project, kind, data)
            if selected is None:
                return "candidate", dict(entry, id=ident, kind="file", reason="retired_index")
            if _read(parent, fd)[1] != token:
                raise database.Refused("changed")
            pinned_files.unlink(parent, fd, index_page.NAME)
            return "deleted", entry
    except FileNotFoundError:
        return "kept", dict(entry, reason="missing" if "size_bytes" not in entry else "migration_unconfirmed")
    except shared.READ_ERRORS as exc:
        return "kept", dict(entry, reason=shared.failure_reason(exc))


def scan(project: Path, confirmed: bool) -> tuple[list[dict], list[dict]]:
    offered = []
    held = []
    for kind in KINDS:
        status, item = inspect_page(project, kind, confirmed)
        if status == "candidate":
            offered.append(item)
        elif item["reason"] != "missing":
            held.append(item)
    return offered, held


def print_held(excluded: list[dict]) -> None:
    console = Console(highlight=False, markup=False)
    for item in excluded:
        if item.get("rule") == RULE:
            size = item.get("size_bytes", "不明")
            console.print(f"旧目次を保留 {item['path']}（{size} バイト、{item['reason']}）")
            if item["reason"] == "legacy_clients_unconfirmed":
                console.print(
                    "全員の移行・同期完了と旧版の利用終了を確認後、調査と削除で --confirm-migrated を指定してください。"
                )
