"""案件のフォルダ構成 ``MAINTENANCE.md`` を探して読む（#3393、置き場は #3613）。

検証の規則は ``domain/doberman/maintenance.py``。ここはファイルを探して読むことと、結果を RunLog と ``--json`` に残す
形だけを持つ（整備定義の ``definitions.py`` と同じ分け方）。置き場は 2 つある。

- ``.doggies/maintenance/{target}/MAINTENANCE.md``（#3613。新しいプロジェクトに初期設定を置く場所）
- 対象フォルダの直下（従来の置き場。引き続き読む）

それぞれの置き場で、フォルダを辿らずに掴んだ上で一覧を取り、名前が大文字と小文字を区別せずに ``MAINTENANCE.md`` の
ものを探す。

- どちらにも無い（フォルダも無い）→ ``absent``。今までどおり日付で整理する（議事録・作業）・1 件ずつのフォルダへ
  移す（データ）
- 片方に 1 つ → リンク・ハードリンクを辿らずに開いて検証する。通れば ``loaded``、落ちれば ``rejected``
- 両方にある → ``rejected``（``duplicate_location``）。どちらを使うかを決めない。``path`` が新しい置き場、
  拒否の ``location`` が対象フォルダの直下のもの
- 大文字と小文字だけが違う名前が 2 つ以上（大文字と小文字を区別するファイルシステム）→ ``rejected``
  （``ambiguous_name``）。どちらを使うかを決めない
- フォルダ・リンクなど普通のファイルではない、置き場のフォルダがリンク・ファイル → ``rejected``（``unsafe_entry``）

拒否したら、その対象の整備を止める（fail closed。日付の整理へ黙って切り替えない）。RunLog の
``maintenance_loaded`` / ``maintenance_rejected`` は対象・見つけたファイルの場所・内容のハッシュ・整理の方式・フォルダの
名前と件数・拒否の理由の名前と場所だけを残す。説明と基準の本文は残さない（信用しない入力で、案件の内容を含みうるため）。
対象は ``minutes``・``data``・``work``（``3_Work/MAINTENANCE.md``、#3574）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from doggies.commands import pinned_files
from doggies.commands.doberman import records
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR
from doggies.commands.doberman.chat_lock import SessionLockError, pinned_directory
from doggies.commands.project_maintenance import config_dir
from doggies.domain.doberman import definition
from doggies.domain.doberman import maintenance as rules
from doggies.domain.doberman.definition import Rejection
from doggies.domain.doberman.maintenance import Maintenance
from doggies.paths import WORK_DIR, is_link
from doggies.services.runlog import RunLog

#: 対象ごとの対象フォルダ（project からの相対）。従来の置き場。
TARGET_DIRS: dict[str, Path] = {"minutes": MINUTES_RELDIR, "data": Path("2_Data"), "work": WORK_DIR}


@dataclass(frozen=True)
class Loaded:
    target: str
    outcome: str  # absent / loaded / rejected
    maintenance: Maintenance | None = None
    rejection: Rejection | None = None
    name: str = rules.FILE_NAME  # 見つけたファイルの名前（大文字と小文字はファイルのまま）
    size: int = 0
    sha256: str | None = None
    directory: Path | None = None  # 見つけた置き場（project からの相対）。None なら対象フォルダの直下

    @property
    def path(self) -> str:
        return ((self.directory or TARGET_DIRS[self.target]) / self.name).as_posix()

    @property
    def folders(self) -> tuple[str, ...]:
        return self.maintenance.names if self.maintenance else ()

    @property
    def organize(self) -> str | None:
        return self.maintenance.organize if self.maintenance else None

    @property
    def classifier(self) -> Maintenance | None:
        """一覧のフォルダへ振り分けるフォルダ構成。無い・一覧の無い ``organize: month`` なら ``None``（日付の整理）。"""
        return self.maintenance if self.maintenance is not None and self.maintenance.classifies else None

    def summary(self) -> dict:
        """``--json`` の ``maintenance``。名前とハッシュだけで、説明と基準の本文は含めない。"""
        rejection = self.rejection
        return {
            "path": self.path,
            "outcome": self.outcome,
            "sha256": self.sha256,
            "organize": self.organize,
            "folders": list(self.folders),
            "reason": rejection.reason if rejection else None,
            "keyword": rejection.keyword if rejection else None,
            "location": rejection.location if rejection else None,
            **({"reserved_folder_name": rejection.folder_name} if isinstance(rejection, rules.ReservedFolder) else {}),
            "message": rules.describe(rejection) if rejection else None,
        }


def _rejected(target: str, reason: str, name: str = rules.FILE_NAME, directory: Path | None = None) -> Loaded:
    return Loaded(target, "rejected", rejection=Rejection(reason), name=name, directory=directory)


def _unsafe_chain(project: Path, relative: Path) -> bool | None:
    """置き場のフォルダの並びを確かめる。``None`` は無い、``True`` はリンク・フォルダでないものがある。"""
    current = project
    for part in relative.parts:
        current /= part
        if is_link(current):
            return True
        if not os.path.lexists(current):
            return None
        if not current.is_dir():
            return True
    return False


def _before_open(project: Path, target: str, relative: Path, directory: Path | None) -> Loaded | None:
    """置き場のフォルダを掴む前に決まる結果（無い・リンク）。掴んで読むなら ``None``。"""
    unsafe = _unsafe_chain(project, relative)
    if unsafe is None:
        return Loaded(target, "absent")
    return _rejected(target, "unsafe_entry", directory=directory) if unsafe else None


def check_filename(name: str) -> None:
    if not rules.is_file_name(name):
        raise records.JournalError("invalid_filename")


def _read_at(project: Path, target: str, relative: Path, directory: Path | None) -> Loaded:
    """``relative`` の直下の ``MAINTENANCE.md`` を読む。``directory`` は ``Loaded.directory`` に入れる値。"""
    if (before := _before_open(project, target, relative, directory)) is not None:
        return before
    try:
        with pinned_directory(project, relative) as (folder, dir_fd):
            entries = os.listdir(folder if os.name == "nt" else dir_fd)
            names = sorted(name for name in entries if rules.is_file_name(name))
            if not names:
                return Loaded(target, "absent")
            if len(names) > 1:
                return _rejected(target, "ambiguous_name", names[0], directory)
            name = names[0]
            entry = folder / name
            if entry.is_dir() or is_link(entry):
                return _rejected(target, "unsafe_entry", name, directory)
            flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
            fd = pinned_files.open_file(folder, dir_fd, name, flags, check=check_filename)
            with os.fdopen(fd, "rb") as stream:
                data = stream.read(definition.MAX_FILE_BYTES + 1)
    except (SessionLockError, records.JournalError):
        return _rejected(target, "unsafe_entry", directory=directory)
    except OSError:
        return _rejected(target, "unreadable", directory=directory)
    digest = sha256(data).hexdigest()
    found = {"name": name, "size": len(data), "sha256": digest, "directory": directory}
    parsed = rules.parse(data)
    if isinstance(parsed, Rejection):
        return Loaded(target, "rejected", rejection=parsed, **found)
    return Loaded(target, "loaded", maintenance=parsed, **found)


def read(project: Path, target: str) -> Loaded:
    """``target`` の ``MAINTENANCE.md`` を 2 つの置き場から探して検証する。

    RunLog には書かない（host の判定にも使う）。
    """
    current = _read_at(project, target, config_dir(target), config_dir(target))
    legacy = _read_at(project, target, TARGET_DIRS[target], None)
    if current.outcome == "absent":
        return legacy
    if legacy.outcome == "absent":
        return current
    # 両方にあれば、どちらも使わない（片方が読めなくても、読めた方へ黙って切り替えない）。
    duplicate = Rejection("duplicate_location", location=legacy.path)
    return Loaded(target, "rejected", rejection=duplicate, name=current.name, directory=config_dir(target))


def load(project: Path, target: str, log: RunLog) -> Loaded:
    """``read`` して結果を RunLog に残す。拒否したら run を失敗にする。"""
    loaded = read(project, target)
    if loaded.rejection is not None:
        log.event_sync(
            "maintenance_rejected",
            stage="patrol",
            level="error",
            target=target,
            file=loaded.path,
            reason=loaded.rejection.reason,
            keyword=loaded.rejection.keyword,
            location=loaded.rejection.location,
            sha256=loaded.sha256,
            bytes=loaded.size,
        )
        log.mark_failed("maintenance_rejected")
        return loaded
    log.event_sync(
        "maintenance_loaded",
        stage="patrol",
        target=target,
        outcome=loaded.outcome,
        file=loaded.path if loaded.maintenance else None,
        sha256=loaded.sha256,
        organize=loaded.organize,
        folders=list(loaded.folders),
        folder_count=len(loaded.folders),
        criteria_bytes=len(loaded.maintenance.criteria.encode("utf-8")) if loaded.maintenance else 0,
        bytes=loaded.size,
    )
    return loaded
