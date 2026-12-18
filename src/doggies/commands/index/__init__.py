"""現在の案件の個人索引。標準入力・出力は UTF-8 JSON。SQL と資料の本文はログに出さない。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import click

from doggies.commands.doberman.records import JournalError
from doggies.commands.index import database, files, freshness
from doggies.commands.index.database import Refused
from doggies.commands.session_lock import SessionBusy, SessionLockError
from doggies.domain.common import index_evidence
from doggies.services import confinement
from doggies.services.runlog import RunLog


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(pairs) != len(result):
        raise Refused("invalid_input")
    return result


def _input() -> dict:
    data = click.get_binary_stream("stdin").read(database.MAX_BYTES + 1)
    if len(data) > database.MAX_BYTES:
        raise Refused("size_limit")
    return json.loads(data.decode("utf-8"), object_pairs_hook=_unique)


def _run(project: Path, operation: str, argument: str | None, **options: str) -> dict:
    if operation == "apply" and confinement.is_confined():
        raise Refused("host_only")
    owner = files.owner_name()
    if operation == "cite":
        return files.cite(project, owner, **options)
    if operation == "apply":
        return {"owner": owner, "version": files.apply(project, owner, _input())}
    image = files.published(project, owner)
    result = database.read(image, owner, operation, argument)
    if image and operation in ("catalog", "query", "schema"):
        result["tables"] = freshness.describe(project, database.tracking(image, owner))
    return result


def _reason(exc: Exception) -> str:
    if isinstance(exc, (Refused, index_evidence.Invalid)):
        return str(exc)
    if isinstance(exc, SessionBusy):
        return "busy"
    if isinstance(exc, (SessionLockError, JournalError)):
        return "unsafe_path"
    if isinstance(exc, OSError):
        return "io_error"
    if isinstance(exc, sqlite3.Error):
        return getattr(exc, "sqlite_errorname", "sql_error")
    return "invalid_input"


def run(operation: str, argument: str | None = None, **options: str) -> None:
    project = Path.cwd()
    with RunLog(cwd=project, dog="index", run_kind=operation) as log:
        try:
            result = _run(project, operation, argument, **options)
            data = database.encode({"ok": True, **result}).encode()
            if len(data) > database.MAX_BYTES:
                raise Refused("result_limit")
        except (
            Refused,
            JournalError,
            SessionLockError,
            OSError,
            sqlite3.Error,
            ValueError,
            TypeError,
            RecursionError,
        ) as exc:
            reason = _reason(exc)
            log.event_sync(
                "index_refused",
                stage="index",
                operation=operation,
                reason=reason,
                error_type=type(exc).__name__,
                errno=getattr(exc, "errno", None),
            )
            log.mark_failed(reason)
            data = database.encode({"ok": False, "reason": reason}).encode()
            failed = True
        else:
            failed = False
            log.event_sync(
                "index_completed", stage="index", operation=operation, bytes=len(data), rows=len(result.get("rows", []))
            )
    click.echo(data)
    if failed:
        raise click.exceptions.Exit(1)
