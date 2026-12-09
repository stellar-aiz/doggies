"""作業を始める場所（作業フォルダ・版・納品先）を決めて作る（#3679）。

``doggies work start`` の本体。犬の名前を持たない ``work`` の道具で、Husky は CLI として呼ぶ（import しない）。
前の作業の候補と選び方は ``work find`` と同じ ``find_work_candidates``・``previous_work``、
タグの形式は ``domain/doberman/work_tag`` を使う。

決まり（同じ入力・同じ時刻なら必ず同じ答え）:

- 置き場所の明示（``place``）があれば、日付によらずそのフォルダ
- 前の作業が無ければ ``3_Work/{時刻}_{作業名}/`` の ``v1``
- 前の作業が今日の日付ならそのフォルダ。最新の版の ``outputs/`` に物があれば（納品済み）次の版、無ければ
  （``outputs/`` 自体が無い版も）その版
- 前の作業が今日でなければ新しい作業フォルダの ``v1`` で、``TAG.md`` の ``continues`` に前のフォルダ名
- 続きの土台（``seed``）は、同じフォルダの続きならそのフォルダの、日をまたいだ続きなら前のフォルダの、
  ``outputs/`` にファイルがある最も新しい版。同じフォルダに納品済みの版が無ければ、その ``TAG.md`` の
  ``continues`` が指す前のフォルダの版（日をまたいだ続きを同じ日にもう一度始めても土台が変わらない）。
  新しい作業では無い（#81）
- 作業名の候補が複数あり、最も新しいものからの ``continues`` の道に全部が載らなければ、決めずに候補を返す
  （ルーチンは名前の順で最も新しいものを前回にし、道は確かめない）

フォルダ・版・``outputs/`` を作り、``TAG.md`` が無ければ書く。あれば無い項目（``summary``・``routine``）だけを
足し、既存の値・``status``・``project_fields`` と本文は変えない。読めない ``TAG.md`` は触らない。既存の
ファイルは上書きしない。

RunLog は ``.doggies/logs/work/<時刻>-start/``。語彙は ``core/doctor/common.md``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path, PurePosixPath

from doggies.commands.doberman import records
from doggies.commands.work.find import find_work_candidates, previous_work
from doggies.commands.work.folders import delivered, seed, versions
from doggies.commands.session_lock import SessionLockError, pinned_directory
from doggies.domain.doberman import work_tag
from doggies.domain.doberman.maintenance import name_problem
from doggies.paths import WORK_DIR, is_link
from doggies.services.runlog import RunLog

_WORK = WORK_DIR.as_posix()
_STAMP = re.compile(r"\d{8}_\d{4}")
_DATED = re.compile(r"(\d{8})_")
_ROUTINE_KEY = re.compile(rb"(?m)^routine\s*:")


class WorkStartError(ValueError):
    """始められない。``reason`` は理由の名前（値やパスは含めない）。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class Decision:
    rule: str  # explicit_place / new / same_day / new_day / needs_confirmation
    folder: str | None = None
    version: str | None = None
    version_rule: str | None = None  # first / in_progress / next_after_delivered
    previous: str | None = None
    candidates: list[dict[str, str | None]] = field(default_factory=list)
    created: list[str] = field(default_factory=list)
    tag: str | None = None  # created / added / kept / unreadable
    seed: str | None = None  # 続きの土台の版（project 相対）。無ければ None

    @property
    def continues(self) -> str | None:
        """新しい日の作業フォルダの ``TAG.md`` に書く、前の作業フォルダ名。"""
        return PurePosixPath(self.previous).name if self.rule == "new_day" and self.previous else None

    def payload(self) -> dict:
        outputs = f"{self.folder}/{self.version}/outputs" if self.folder and self.version else None
        return {
            "rule": self.rule,
            "folder": self.folder,
            "version": self.version,
            "outputs": outputs,
            "version_rule": self.version_rule,
            "previous": self.previous,
            "continues": self.continues,
            "seed": self.seed,
            "candidates": self.candidates,
            "created": self.created,
            "tag": self.tag,
        }


def _check_name(kind: str, name: str) -> str:
    name = name.strip()
    if kind == "routine":
        if not work_tag.ROUTINE_NAME.fullmatch(name):
            raise WorkStartError("invalid_routine_name")
        return name
    # フォルダ名の決まりは整備の設定と同じ（区切り・予約名・改行を弾く）。刻印を足しても長さの上限に収める
    if not name or name_problem(name) or len(name) + 14 > work_tag.MAX_NAME_CHARS:
        raise WorkStartError("invalid_work_name")
    return name


def _check_summary(summary: str) -> str:
    summary = summary.strip()
    if not summary or work_tag.breaks_line(summary) or len(summary) > work_tag.MAX_CHARS:
        raise WorkStartError("invalid_summary")
    return summary


def _check_place(project: Path, place: str) -> str:
    """``3_Work`` の下の既存の作業フォルダ（project 相対の POSIX 表記）。リンクを辿らない。"""
    relative = PurePosixPath(place.replace("\\", "/").strip("/"))
    parts = relative.parts
    if len(parts) < 2 or parts[0] != _WORK or any(part in (".", "..") for part in parts) or parts[1] == "Routine":
        raise WorkStartError("invalid_place")
    current = project
    for part in parts:
        current = current / part
        if is_link(current):
            raise WorkStartError("place_is_link")
    if not current.is_dir():
        raise WorkStartError("place_missing")
    return relative.as_posix()


def _date(path: str) -> str | None:
    match = _DATED.match(PurePosixPath(path).name)
    return match[1] if match else None


def _version(project: Path, folder: str) -> tuple[str, str]:
    """使う版。``outputs/`` にファイルがある最新の版は納品済みとみなし、数値で最大の次にする。

    ``outputs/`` の無い最新の版（旧来の置き場など）は作業中とみなし、その版を返す（#81）。
    """
    root = project / folder
    found = versions(root, None)
    if not found:
        return "v1", "first"
    latest = found[-1]
    if delivered(root, latest):
        return f"v{int(latest[1:]) + 1}", "next_after_delivered"
    return latest, "in_progress"


def _same_folder_seed(project: Path, folder: str, candidates: list[dict[str, str | None]]) -> str | None:
    """同じフォルダの続きの土台。納品済みの版が無ければ、``continues`` が指す候補のフォルダの版（1 段だけ）。"""
    if (found := seed(project, folder)) is not None:
        return found
    continues = next((c["continues"] for c in candidates if c["path"] == folder), None)
    names = {PurePosixPath(c["path"] or "").name: c["path"] for c in candidates}
    parent = names.get(continues) if continues else None
    return seed(project, parent)


def decide(project: Path, kind: str, name: str, now: str, place: str | None = None) -> Decision:
    """作業を始める場所を決める（ファイルには触らない）。``name`` は検査済み。"""
    if is_link(project / _WORK):
        raise WorkStartError("work_root_is_link")
    if place is not None:
        folder = _check_place(project, place)
        version, version_rule = _version(project, folder)
        return Decision("explicit_place", folder, version, version_rule, seed=seed(project, folder))
    candidates = find_work_candidates(project, kind, name)
    previous, ambiguous = previous_work(kind, candidates)
    if ambiguous:
        return Decision("needs_confirmation", candidates=candidates)
    if previous and _date(previous) == now[:8]:
        version, version_rule = _version(project, previous)
        found = _same_folder_seed(project, previous, candidates)
        return Decision("same_day", previous, version, version_rule, previous, candidates, seed=found)
    folder = f"{_WORK}/{now}_{name}"
    if (project / folder).exists():  # 同じ時刻・同じ名前の物が候補に載らない形で既にある（読めないタグなど）
        raise WorkStartError("folder_exists")
    rule = "new_day" if previous else "new"
    return Decision(rule, folder, "v1", "first", previous, candidates, seed=seed(project, previous))


def _write_tag(project: Path, decision: Decision, kind: str, name: str, summary: str) -> str:
    """``TAG.md`` を書く・無い項目を足す。返り値は ``created`` / ``added`` / ``kept`` / ``unreadable``。"""
    with pinned_directory(project, Path(decision.folder or "")) as (directory, dir_fd):
        data = records.read_optional(directory, dir_fd, work_tag.TAG_NAME)
        tag = work_tag.read_tag(data)
        if tag.state in ("broken", "unsupported"):
            return "unreadable"
        values = {
            "summary": summary,
            "continues": decision.continues if data is None else None,
            # 空の ``routine:`` の行があれば足さない（行を重ねない）
            "routine": name if kind == "routine" and not _ROUTINE_KEY.search((data or b"")[: tag.end]) else None,
        }
        missing = tuple(key for key, value in values.items() if value and key not in tag.values)
        new = work_tag.compose(data, replace(tag, missing=missing), values)
        if new == data:
            return "kept"
        if work_tag.check_composed(data, tag, new) is not None:
            return "unreadable"
        records.replace_file(directory, dir_fd, work_tag.TAG_NAME, new)
        return "created" if data is None else "added"


def _create(project: Path, decision: Decision) -> list[str]:
    """作業フォルダ・版・``outputs/`` を作る。作った物（project 相対）を返す。"""
    target = PurePosixPath(decision.folder or "") / (decision.version or "") / "outputs"
    created = []
    current = PurePosixPath()
    for part in target.parts:
        current = current / part
        if not (project / current).exists():
            created.append(current.as_posix())
    with pinned_directory(project, Path(target), create=True):
        pass
    return created


def start(project: Path, kind: str, name: str, summary: str, now: str, place: str | None = None) -> Decision:
    """決めて作る。``needs_confirmation`` なら何も作らない。"""
    if not _STAMP.fullmatch(now):
        raise WorkStartError("invalid_now")
    name, summary = _check_name(kind, name), _check_summary(summary)
    decision = decide(project, kind, name, now, place)
    if decision.rule == "needs_confirmation":
        return decision
    decision.created = _create(project, decision)
    decision.tag = _write_tag(project, decision, kind, name, summary)
    return decision


def run_work_start(kind: str, name: str, summary: str, *, now: str | None = None, place: str | None = None) -> dict:
    """``doggies work start`` の 1 回。決定は RunLog の ``work_start_decided`` に残す。"""
    project = Path.cwd()
    stamp = now or datetime.now().strftime("%Y%m%d_%H%M")
    with RunLog(cwd=project, dog="work", run_kind="start") as log:
        try:
            decision = start(project, kind, name, summary, stamp, place)
        except (WorkStartError, SessionLockError, OSError) as exc:
            reason = exc.reason if isinstance(exc, WorkStartError) else type(exc).__name__
            log.event_sync("work_start_refused", stage="work", kind=kind, reason=reason, explicit_place=bool(place))
            log.mark_failed(reason)
            raise WorkStartError(reason) from exc
        log.event_sync(
            "work_start_decided",
            stage="work",
            kind=kind,
            now=stamp,
            explicit_place=place is not None,
            candidate_count=len(decision.candidates),
            rule=decision.rule,
            folder=decision.folder,
            version=decision.version,
            version_rule=decision.version_rule,
            previous=decision.previous,
            seed=decision.seed,
            tag=decision.tag,
            created_count=len(decision.created),
        )
    return decision.payload()
