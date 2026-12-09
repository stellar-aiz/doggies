"""作業を始める場所（作業フォルダ・版・納品先）を決めて作る（#3679）。

``doggies work start`` の本体。犬の名前を持たない ``work`` の道具で、Husky は CLI として呼ぶ（import しない）。
前の作業の候補と選び方は ``work find`` と同じ ``find_work_candidates``・``previous_work``、
札の書き方は ``commands/work/tag.py``（共有の宣言どおり）を使う。

決まり（同じ入力・同じ時刻なら必ず同じ答え）:

- 置き場所の明示（``place``）があれば、日付によらずそのフォルダ
- 前の作業が無ければ ``3_Work/{時刻}_{作業名}/`` の ``v1``
- 前の作業が今日の日付ならそのフォルダ。最新の版の ``outputs/`` に物があれば（納品済み）次の版、無ければその版
- 前の作業が今日でなければ新しい作業フォルダの ``v1`` で、``TAG.md`` の ``continues`` に前のフォルダ名
- 作業名の候補が複数あり、最も新しいものからの ``continues`` の道に全部が載らなければ、決めずに候補を返す
  （ルーチンは名前の順で最も新しいものを前回にし、道は確かめない）

フォルダ・版・``outputs/`` を作り、``TAG.md`` が無ければ共有の宣言の作業の形で書く（Issue #91。書き方は
``commands/work/tag.py``）。ID・日時・報告対象・話題・前の作業の ID・使ったルーチンの ID を書き、概要は書かない
（``--summary`` は呼び出し側の互換のため受けて検査するだけ）。上の ``continues`` は札の ``previous_work`` に、前の作業の
フォルダ名ではなくその札の ID として書く。新しい形の ``TAG.md`` があれば、空の報告対象・話題・使ったルーチンにだけ
渡された値を足し、ID と既存の値は変えない。宣言に合わない ``TAG.md``（古い形を含む）は触らず、理由の名前を返す。
ルーチンの定義に ID が無ければ発行して書く。既存のファイルは上書きしない。

RunLog は ``.doggies/logs/work/<時刻>-start/``。語彙は ``core/doctor/common.md``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath

from doggies.commands.doberman import records
from doggies.commands.work.find import find_work_candidates, previous_work
from doggies.commands.work.folders import first_file, versions
from doggies.commands.session_lock import SessionLockError, pinned_directory
from doggies.commands.work import tag as work_tag
from doggies.domain.doberman.maintenance import name_problem
from doggies.paths import WORK_DIR, is_link
from doggies.assets import SKILL_LEAF_RE
from doggies.domain.common.tags import Rejection, check_values, generic_declaration
from doggies.services.runlog import RunLog

_WORK = WORK_DIR.as_posix()
_STAMP = re.compile(r"\d{8}_\d{4}")
_DATED = re.compile(r"(\d{8})_")
_MAX_NAME_CHARS = 255  # 作業名の長さの上限
_MAX_SUMMARY_CHARS = 200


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
    tag_info: dict = field(default_factory=dict)  # 札の ID・合わない理由と、RunLog に残す札の判断（Issue #91）
    tag: str | None = None  # created / added / kept / unreadable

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
            "candidates": self.candidates,
            "created": self.created,
            "tag": self.tag,
            "tag_id": self.tag_info.get("tag_id"),
            "tag_problem": self.tag_info.get("tag_problem"),
        }


def _check_name(kind: str, name: str) -> str:
    name = name.strip()
    if kind == "routine":
        if not SKILL_LEAF_RE.fullmatch(name):
            raise WorkStartError("invalid_routine_name")
        return name
    # フォルダ名の決まりは整備の設定と同じ（区切り・予約名・改行を弾く）。刻印を足しても長さの上限に収める
    if not name or name_problem(name) or len(name) + 14 > _MAX_NAME_CHARS:
        raise WorkStartError("invalid_work_name")
    return name


def _check_summary(summary: str | None) -> None:
    """``--summary`` は札に書かない（Issue #91）。呼び出し側の互換のため受け、形だけ確かめる。"""
    if summary is None:
        return
    summary = summary.strip()
    if not summary or "\n" in summary or "\r" in summary or len(summary) > _MAX_SUMMARY_CHARS:
        raise WorkStartError("invalid_summary")


def _check_tag_values(report_to: str | None, topics: tuple[str, ...]) -> tuple[str, list[str]]:
    """報告対象と話題を宣言の作業の型で検査する。合わなければ何も作らず、項目ごとの理由の名前で止める。"""
    values = {"report_to": (report_to or "").strip(), "topics": [topic.strip() for topic in topics]}
    problems = [p for p in check_values(generic_declaration(), "work", values) if p.reason != "missing_id"]
    # 書いた札を読み直して同じ値になる物だけを受ける（YAML が読めない字など）。フォルダを作る前に確かめる
    head = work_tag.read_head(work_tag.compose_work(values))
    if not problems and not isinstance(head, str):
        problems = [Rejection("unreadable", location=key) for key in values if head.values[key] != values[key]]
    if problems or isinstance(head, str):
        field_name = (problems[0].location or "") if problems else "topics"
        raise WorkStartError("invalid_topics" if field_name.startswith("topics") else "invalid_report_to")
    return values["report_to"], values["topics"]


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
    """使う版。``outputs/`` にファイルがある最新の版は納品済みとみなし、数値で最大の次にする。"""
    root = project / folder
    found = versions(root, None)
    if not found:
        return "v1", "first"
    latest = found[-1]
    if first_file(root, f"{latest}/outputs", None) is not None:
        return f"v{int(latest[1:]) + 1}", "next_after_delivered"
    return latest, "in_progress"


def decide(project: Path, kind: str, name: str, now: str, place: str | None = None) -> Decision:
    """作業を始める場所を決める（ファイルには触らない）。``name`` は検査済み。"""
    if is_link(project / _WORK):
        raise WorkStartError("work_root_is_link")
    if place is not None:
        folder = _check_place(project, place)
        version, version_rule = _version(project, folder)
        return Decision("explicit_place", folder, version, version_rule)
    candidates = find_work_candidates(project, kind, name)
    previous, ambiguous = previous_work(kind, candidates)
    if ambiguous:
        return Decision("needs_confirmation", candidates=candidates)
    if previous and _date(previous) == now[:8]:
        version, version_rule = _version(project, previous)
        return Decision("same_day", previous, version, version_rule, previous, candidates)
    folder = f"{_WORK}/{now}_{name}"
    if (project / folder).exists():  # 同じ時刻・同じ名前の物が候補に載らない形で既にある（読めないタグなど）
        raise WorkStartError("folder_exists")
    return Decision("new_day" if previous else "new", folder, "v1", "first", previous, candidates)


def _write_tag(project: Path, decision: Decision, now: str, values: dict) -> str:
    """``TAG.md`` を書く・空の項目に足す。返り値は ``created`` / ``added`` / ``kept`` / ``mismatched``。

    ``decision.tag_info`` に札の ID（``tag_id``）と、合わないときの理由（``tag_problem``）を入れる。
    """
    info = decision.tag_info
    with pinned_directory(project, Path(decision.folder or "")) as (directory, dir_fd):
        data = records.read_optional(directory, dir_fd, work_tag.TAG_NAME)
        if data is None:
            issued = work_tag.issue_id("work")
            new = work_tag.compose_work({"id": issued, "date": work_tag.started_at(now), **values})
            result = _replace(directory, dir_fd, data, new, info, "created")
            if result == "created":
                info["tag_id"] = issued
            return result
        head = work_tag.read_head(data)
        if isinstance(head, str):
            info["tag_problem"] = head
            return "mismatched"
        if (problem := work_tag.problem("work", head)) is not None:
            info["tag_problem"] = problem
            return "mismatched"
        info["tag_id"] = head.values.get("id")
        # 前の作業は新しく書く札にだけ書く（既にある札の値は機械が決めたもの）
        new = work_tag.fill(head, {key: value for key, value in values.items() if key != "previous_work"})
        if new is None:
            info["tag_problem"] = "unsafe_fill"
            return "mismatched"
        if new == data:
            return "kept"
        return _replace(directory, dir_fd, data, new, info, "added")


def _replace(directory: Path, dir_fd: int, before: bytes | None, new: bytes, info: dict, done: str) -> str:
    """読んだときのままなら書く。読んだ後に誰かが書いていれば書かず、``mismatched``（``tag_changed``）にする。"""
    refused = records.replace_if_unchanged(directory, dir_fd, work_tag.TAG_NAME, before, new)
    if refused in (None, "unchanged"):
        return done
    info["tag_problem"] = refused
    return "mismatched"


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


def _previous_id(decision: Decision) -> tuple[str | None, str]:
    """新しい日の続きなら、前の作業の札の ID。結果は ``linked`` / ``no_id``（前の札が古い形など）/ ``none``。"""
    if decision.rule != "new_day":
        return None, "none"
    found = next((c.get("id") for c in decision.candidates if c["path"] == decision.previous), None)
    if found and not check_values(generic_declaration(), "work", {"id": found}):
        return found, "linked"
    return None, "no_id"


def start(
    project: Path,
    kind: str,
    name: str,
    summary: str | None,
    now: str,
    place: str | None = None,
    *,
    report_to: str | None = None,
    topics: tuple[str, ...] = (),
) -> Decision:
    """決めて作る。``needs_confirmation`` なら何も作らない。"""
    if not _STAMP.fullmatch(now):
        raise WorkStartError("invalid_now")
    try:
        work_tag.started_at(now)
    except ValueError as exc:  # 実在しない日時（2 月 30 日など）
        raise WorkStartError("invalid_now") from exc
    name = _check_name(kind, name)
    _check_summary(summary)
    report_to, topic_list = _check_tag_values(report_to, topics)
    decision = decide(project, kind, name, now, place)
    if decision.rule == "needs_confirmation":
        return decision
    decision.created = _create(project, decision)
    previous_id, previous_result = _previous_id(decision)
    routine, routine_result = work_tag.routine_id(project, name, issue=True) if kind == "routine" else (None, "none")
    decision.tag_info |= {"previous_work": previous_result, "routine_id": routine_result}
    values = {"report_to": report_to, "topics": topic_list, "previous_work": previous_id, "routine": routine}
    decision.tag = _write_tag(project, decision, now, values)
    return decision


def run_work_start(
    kind: str,
    name: str,
    summary: str | None = None,
    *,
    now: str | None = None,
    place: str | None = None,
    report_to: str | None = None,
    topics: tuple[str, ...] = (),
) -> dict:
    """``doggies work start`` の 1 回。決定は RunLog の ``work_start_decided`` に残す。"""
    project = Path.cwd()
    stamp = now or datetime.now().strftime("%Y%m%d_%H%M")
    given = {"summary_given": summary is not None, "report_to_given": bool(report_to), "topic_count": len(topics)}
    with RunLog(cwd=project, dog="work", run_kind="start") as log:
        try:
            decision = start(project, kind, name, summary, stamp, place, report_to=report_to, topics=topics)
        except (WorkStartError, SessionLockError, OSError) as exc:
            reason = exc.reason if isinstance(exc, WorkStartError) else type(exc).__name__
            log.event_sync(
                "work_start_refused", stage="work", kind=kind, reason=reason, explicit_place=bool(place), **given
            )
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
            tag=decision.tag,
            created_count=len(decision.created),
            **given,
            **decision.tag_info,
        )
    return decision.payload()
