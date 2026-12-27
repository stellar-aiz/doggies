"""案件内に共有する利用実績（#551）。業務操作を受け付けた境界からだけ呼ぶ。

書き手は既存の会話の端末 ID。別名は集計用で、パスには使わない。書き手ごとに
日別の JSONL に 1 行ずつ追記し、同じ端末の並行操作と期限切れの整理は同じ鍵で排他する。
同期先の他端末とはロックを共有しない。整理は 30 日経った過去の日だけを対象にする。
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterator, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from doggies.commands import conversation_history, pinned_files, session_lock
from doggies.paths import user_config_dir
from doggies.services import activation, confinement
from doggies.services.runlog import current_runlog

ROOT = Path(".doggies/usage")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\.jsonl")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,100}")
_FIELDS = {"id", "at", "alias", "dog", "feature", "mode", "outcome", "artifact", "plugin", "skill"}
_DOGS = {"desktop", "husky", "doberman", "shepherd"}
_FEATURES = {"project_open", "chat", "record", "create", "maintenance", "result"}
_ERRORS = (OSError, ValueError, KeyError, RuntimeError)


def _event(event: str, *, level: str = "info", **fields: object) -> None:
    if (log := current_runlog()) is not None:
        log.event_sync(event, stage="usage", level=level, **fields)


def _valid(row: dict) -> bool:
    if row.keys() != _FIELDS or not all(isinstance(v, str) for v in row.values()):
        return False
    return bool(
        conversation_history.CLIENT_ID.fullmatch(row["id"])
        and row["dog"] in _DOGS
        and row["feature"] in _FEATURES
        and row["mode"] in {"manual", "automatic"}
        and row["outcome"] in {"started", "completed", "failed"}
        and row["artifact"] in {"", "minutes", "document", "task"}
        and all(not row[k] or _NAME.fullmatch(row[k]) for k in ("plugin", "skill"))
        and re.fullmatch(r"[^/\\:\x00-\x1f]{1,256}", row["alias"])
        and datetime.fromisoformat(row["at"]).tzinfo
    )


def host_alias() -> str:
    """個人設定を読めるホストで決める。取得に失敗しても本来の操作は続ける。"""
    if confinement.is_confined():
        return ""
    try:
        return activation.usage_name()
    except _ERRORS:
        return ""


def _writer_lock(project: Path, writer: str) -> session_lock.SessionLock:
    for _ in range(10):
        try:
            return session_lock.acquire_session_lock(project, writer, dog="usage")
        except session_lock.SessionBusy:
            time.sleep(0.01)
    return session_lock.acquire_session_lock(project, writer, dog="usage")


def record(
    project: Path,
    dog: str,
    feature: str,
    *,
    automatic: bool = False,
    outcome: str = "started",
    artifact: str = "",
    skill: str = "",
    alias: str | None = None,
    writer: str | None = None,
) -> None:
    """本文・引数・応答・失敗の詳細を受け取らない。記録の失敗は端末内だけに残す。"""
    try:
        if not confinement.is_confined():
            alias = host_alias()
            writer = conversation_history.client_id(user_config_dir())
        if not writer or not conversation_history.CLIENT_ID.fullmatch(writer) or not alias:
            raise ValueError("identity_unavailable")
        plugin, _, leaf = skill.rpartition(":")
        with _writer_lock(project, writer):
            now = datetime.now().astimezone()
            row = {
                "id": uuid4().hex,
                "at": now.isoformat(),
                "alias": alias,
                "dog": dog,
                "feature": feature,
                "mode": "automatic" if automatic else "manual",
                "outcome": outcome,
                "artifact": artifact,
                "plugin": plugin,
                "skill": leaf,
            }
            if not _valid(row):
                raise ValueError("invalid_event")
            data = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
            with session_lock.pinned_directory(project, ROOT / writer, create=True) as (directory, fd):
                flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NONBLOCK", 0)
                with os.fdopen(pinned_files.open_file(directory, fd, f"{now.date()}.jsonl", flags), "ab") as stream:
                    stream.write(data)
    except _ERRORS as exc:
        _event("usage_write_failed", level="warning", reason=type(exc).__name__)
        return
    _event("usage_recorded", feature=feature, mode=row["mode"], outcome=outcome)


def record_request(project: Path, text: str, skills: Sequence[str], alias: str | None, writer: str | None) -> None:
    """先頭の明示的なスキル指定だけ、配送済み名称との完全一致で拾う。任意の単語は残さない。"""
    first = text.lstrip().split(maxsplit=1)[0] if text.strip() else ""
    skill = first[1:] if first.startswith("/") and first[1:] in skills else ""
    record(project, "husky", "create" if skill else "chat", skill=skill, alias=alias, writer=writer)


def _names(project: Path, folder: Path) -> list[str]:
    try:
        with session_lock.pinned_directory(project, folder) as (directory, fd):
            return sorted(os.listdir(directory if os.name == "nt" else fd))
    except FileNotFoundError:
        return []


def _files(project: Path) -> Iterator[tuple[str, str]]:
    for writer in _names(project, ROOT):
        if not conversation_history.CLIENT_ID.fullmatch(writer):
            continue
        try:
            for name in _names(project, ROOT / writer):
                if _DAY.fullmatch(name):
                    yield writer, name
        except _ERRORS as exc:
            _event("usage_read_failed", level="warning", reason=type(exc).__name__)


def _rows(directory: Path, fd: int, name: str) -> Iterator[dict]:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(pinned_files.open_file(directory, fd, name, flags), "rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):
                raise ValueError("partial_line")
            row = json.loads(line)
            if not isinstance(row, dict) or not _valid(row):
                raise ValueError("invalid_event")
            yield row


def iter_events(project: Path) -> Iterator[dict]:
    """指定案件の共有実績だけを読む。壊れた行より後は観測できたことにしない。"""
    for writer, name in _files(project):
        try:
            with session_lock.pinned_directory(project, ROOT / writer) as (directory, fd):
                yield from _rows(directory, fd, name)
        except _ERRORS as exc:
            _event("usage_read_failed", level="warning", reason=type(exc).__name__)


def expired(project: Path, now: datetime, *, delete: bool = False) -> int:
    """旧端末分も含めて期限切れの日数を数える。適用時は排他下で全行の期限を確かめる。"""
    cutoff = now.astimezone() - timedelta(days=30)
    count = 0
    for writer, name in _files(project):
        try:
            if date.fromisoformat(name[:-6]) > cutoff.date():
                continue
            with session_lock.acquire_session_lock(project, writer, dog="usage"):
                with session_lock.pinned_directory(project, ROOT / writer) as (directory, fd):
                    if any(datetime.fromisoformat(row["at"]) > cutoff for row in _rows(directory, fd, name)):
                        continue
                    if delete:
                        pinned_files.unlink(directory, fd, name)
                    count += 1
        except _ERRORS as exc:
            _event("usage_cleanup_skipped", reason=type(exc).__name__)
    _event("usage_cleanup", delete=delete, files=count)
    return count
