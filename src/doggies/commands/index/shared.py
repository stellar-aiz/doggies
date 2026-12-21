"""案件の公開版を一度ずつ取得し、版の組と読めなかった範囲を返す。"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from doggies.commands.doberman.records import JournalError
from doggies.commands.index import database, files, freshness
from doggies.commands.index.database import Refused
from doggies.commands.session_lock import SessionLockError

MAX_ATTACH = 4
MAX_TOTAL = 2 * database.MAX_DB


class Incomplete(Refused):
    def __init__(self, reason: str, databases: list[dict]) -> None:
        super().__init__(reason)
        self.databases = databases


def failure_reason(exc: Exception) -> str:
    if isinstance(exc, Refused):
        return str(exc)
    if isinstance(exc, (SessionLockError, JournalError)):
        return "unsafe_path"
    if isinstance(exc, OSError):
        return "io_error"
    if isinstance(exc, sqlite3.Error):
        if str(exc).startswith("no such table:"):
            return "missing_table"
        return getattr(exc, "sqlite_errorname", "sql_error")
    return "invalid_database"


READ_ERRORS = (Refused, OSError, SessionLockError, JournalError, sqlite3.Error, ValueError, TypeError, RecursionError)


def read_status(project: Path, image: bytes, owner: str, *, remote: bool, observation: dict | None = None) -> dict:
    if observation is None:
        observation = freshness.load(project)
    result: dict = {
        "tables": freshness.describe(project, database.tracking(image, owner), remote=remote, observation=observation)
    }
    if not remote and observation:
        try:
            with _observed_reader(image, owner, observation):
                pass
        except Refused as exc:
            result["object_status"] = str(exc)
    return result


def _observed_reader(image: bytes | None, owner: str, observation: dict, *, check: bool = False):
    if observation and not observation.get("ready"):
        raise Refused("unconfirmed_source")
    return database.object_reader(image, owner, observation.get("object_digest"), check=check)


def object_reader(project: Path, *, owner: str | None = None, check: bool = False):
    """巡回記録は本人の版にだけ適用し、整合性検査も同じ公開版で行う。"""
    current = files.owner_name()
    if owner is None:
        owner = current
    observation = freshness.load(project) if owner == current else {}
    return _observed_reader(files.published(project, owner), owner, observation, check=check)


def listing(project: Path, owner: str) -> dict:
    available, unavailable = [], []
    for name in sorted(files.owners(project), key=lambda n: n != owner):
        try:
            image = files.published(project, name)
            available.append(database.read(image, name, "check"))
        except READ_ERRORS as exc:
            unavailable.append({"owner": name, "reason": failure_reason(exc)})
    if not available and unavailable and unavailable[0]["owner"] == owner:
        raise Refused(unavailable[0]["reason"])
    return {"owner": owner, "databases": available, "unavailable": unavailable}


def _targets(owner: str, attachments: tuple[str, ...]) -> dict[str, str]:
    if len(attachments) > MAX_ATTACH:
        raise Refused("attach_limit")
    targets = {"main": owner}
    for item in attachments:
        name, _, alias = item.rpartition("=")
        files.validate_owner(name)
        alias = alias.lower()
        if (
            not re.fullmatch("[a-z][a-z0-9_]{0,30}", alias)
            or alias == "temp"
            or alias in targets
            or name in targets.values()
        ):
            raise Refused("invalid_alias")
        targets[alias] = name
    return targets


def _query_input(statement: str | None, aggregate: database.Aggregate | None) -> str | database.Aggregate:
    if aggregate is not None:
        if statement is not None or not aggregate.keys or not aggregate.amount:
            raise Refused("invalid_input")
        return aggregate
    if not statement or not statement.strip():
        raise Refused("invalid_input")
    return statement


def query(
    project: Path, owner: str, statement: str | None, attachments: tuple[str, ...], aggregate: database.Aggregate | None
) -> dict:
    request = _query_input(statement, aggregate)
    images: dict[str, bytes] = {}
    databases = []
    remaining = MAX_TOTAL
    observation = freshness.load(project)
    for alias, name in _targets(owner, attachments).items():
        entry: dict = {"alias": alias, "owner": name}
        databases.append(entry)
        try:
            image = files.published(project, name)
            if alias == "main" and image is None:
                entry["empty"] = True
                continue
            if image is None:
                raise Refused("missing")
            remaining -= len(image)
            if remaining < 0:
                raise Refused("total_size_limit")
            entry.update(database.read(image, name, "check"))
            entry.update(read_status(project, image, name, remote=name != owner, observation=observation))
            images[alias] = image
        except READ_ERRORS as exc:
            entry["reason"] = failure_reason(exc)
    if any("reason" in item for item in databases):
        raise Incomplete("incomplete", databases)
    try:
        result = database.cross_query(images, owner, request)
    except READ_ERRORS as exc:
        raise Incomplete(failure_reason(exc), databases) from exc
    return {"databases": databases, **result}


def object_history(project: Path, ids: set[str]) -> tuple[bool, dict[str, list[str]]]:
    """本人の移行状況と各公開版に残る場所を返す。確認できない版を無視しない。"""
    places: dict[str, list[str]] = {}
    me = files.owner_name()
    migrated = False
    for owner in files.owners(project):
        image = files.published(project, owner)
        if image is None:
            raise Refused("missing")
        previous = database.object_places(image, owner, ids)
        if previous is not None:
            migrated |= owner == me
            for key, path in previous.items():
                places.setdefault(key, []).append(path)
    return migrated, places
