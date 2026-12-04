"""案件の整備定義 ``.doggies/doberman/definitions/{target}.md`` を読む（#3207）。

検証の規則は ``domain/doberman/definition.py``。ここはファイルを読むことと、結果を RunLog と ``--json`` に残す形だけを
持つ。フォルダを掴んだ上で、リンク・ハードリンクを辿らずに開く（議事録の書き込みと同じ）。無ければ ``absent``、
読めない・検証に落ちたら ``rejected``（fail closed）。

RunLog の ``definition_loaded`` / ``definition_rejected`` は対象の名前・内容のハッシュ・項目の名前と件数・拒否の理由の
名前と場所だけを残す。本文・表示名・説明は残さない（信用しない入力で、案件の内容を含みうるため）。
作業・データの整備定義（#3210・#3212）も ``target`` を変えて同じものを使う。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from doggies.commands.doberman import records
from doggies.commands.doberman.chat_lock import SessionLockError, pinned_directory
from doggies.domain.doberman import definition
from doggies.domain.doberman.definition import Definition, Field, Rejection
from doggies.services.runlog import RunLog

DEFINITIONS_RELDIR = Path(".doggies") / "doberman" / "definitions"


@dataclass(frozen=True)
class Loaded:
    target: str
    outcome: str  # absent / loaded / rejected
    definition: Definition | None = None
    rejection: Rejection | None = None
    size: int = 0
    sha256: str | None = None

    @property
    def path(self) -> str:
        return (DEFINITIONS_RELDIR / f"{self.target}.md").as_posix()

    @property
    def fields(self) -> tuple[Field, ...]:
        return self.definition.fields if self.definition else ()

    def summary(self) -> dict:
        """``--json`` の ``definition``。名前とハッシュだけで、本文・表示名・説明は含めない。"""
        rejection = self.rejection
        return {
            "path": self.path,
            "outcome": self.outcome,
            "sha256": self.sha256,
            "fields": [field.name for field in self.fields],
            "reason": rejection.reason if rejection else None,
            "keyword": rejection.keyword if rejection else None,
            "location": rejection.location if rejection else None,
            "message": definition.describe(rejection) if rejection else None,
        }


def _read(project: Path, name: str) -> bytes | None:
    """ファイルの中身。無ければ ``None``。上限を 1 バイト超えるところまでしか読まない。"""
    try:
        with pinned_directory(project, DEFINITIONS_RELDIR) as (directory, dir_fd):
            with os.fdopen(records._open_file(directory, dir_fd, name, os.O_RDONLY), "rb") as stream:
                return stream.read(definition.MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        return None


def read(project: Path, target: str, *, reserved: frozenset[str]) -> Loaded:
    """``target`` の整備定義を読んで検証する。RunLog には書かない（host の判定にも使う）。"""
    try:
        data = _read(project, f"{target}.md")
    except (SessionLockError, records.JournalError):
        return Loaded(target, "rejected", rejection=Rejection("unsafe_entry"))
    except OSError:
        return Loaded(target, "rejected", rejection=Rejection("unreadable"))
    if data is None:
        return Loaded(target, "absent")
    parsed = definition.parse(data, reserved=reserved)
    if isinstance(parsed, Rejection):
        return Loaded(target, "rejected", rejection=parsed, size=len(data), sha256=sha256(data).hexdigest())
    return Loaded(target, "loaded", definition=parsed, size=len(data), sha256=parsed.sha256)


def load(project: Path, target: str, log: RunLog, *, reserved: frozenset[str]) -> Loaded:
    """``read`` して結果を RunLog に残す。拒否したら run を失敗にする。"""
    loaded = read(project, target, reserved=reserved)
    if loaded.rejection is not None:
        log.event_sync(
            "definition_rejected",
            stage="patrol",
            level="error",
            target=target,
            reason=loaded.rejection.reason,
            keyword=loaded.rejection.keyword,
            location=loaded.rejection.location,
            sha256=loaded.sha256,
            bytes=loaded.size,
        )
        log.mark_failed("definition_rejected")
        return loaded
    log.event_sync(
        "definition_loaded",
        stage="patrol",
        target=target,
        outcome=loaded.outcome,
        sha256=loaded.sha256,
        fields=[field.name for field in loaded.fields],
        field_count=len(loaded.fields),
        criteria_bytes=len(loaded.definition.criteria.encode("utf-8")) if loaded.definition else 0,
        bytes=loaded.size,
    )
    return loaded
