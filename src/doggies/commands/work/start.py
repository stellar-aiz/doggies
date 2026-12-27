"""作業を始める場所（作業フォルダ・版・納品先）を決めて作る（#3679）。

``doggies work start`` の本体。犬の名前を持たない ``work`` の道具で、Husky は CLI として呼ぶ（import しない）。
前の作業の候補と選び方は ``work find`` と同じ ``find_work_candidates``・``previous_work``、
タグの読み書きは共有の ``read_tag``・``write_tag``（``commands/work/tag.py`` 経由）を使う。

決まり（同じ入力・同じ時刻なら必ず同じ答え）:

- 置き場所の明示（``place``）があれば、日付によらずそのフォルダ
- 前の作業が無ければ ``3_Work/{時刻}_{作業名}/`` の ``v1``
- 前の作業が今日の日付ならそのフォルダ。最新の版の ``outputs/`` に物があれば（納品済み）次の版、無ければ
  （``outputs/`` 自体が無い版も）その版
- 前の作業が今日でなければ新しい作業フォルダの ``v1`` で、``TAG.md`` の ``previous_work`` に前の作業の ID
- 続きの土台（``seed``）は、同じフォルダの続きならそのフォルダの、日をまたいだ続きなら前のフォルダの、
  ``outputs/`` にファイルがある最も新しい版。納品済みの版が無ければ前の作業の道を遡る
  （``find.seed_of``）。新しい作業では無い（#81）
- 作業名の候補が複数あり、最も新しいものからの ``continues`` の道に全部が載らなければ、決めずに候補を返す
  （ルーチンは名前の順で最も新しいものを前回にし、道は確かめない）

フォルダ・版・``outputs/`` を作り、``TAG.md`` が無ければ型の定義の作業のタグを書く（Issue #91）。ID・日時と、
値のある報告対象・話題・前の作業の ID・使ったルーチンの ID だけを書き（空は「キーが無い」）、概要は書かない
（``--summary`` は呼び出し側の互換のため受けて検査するだけ）。前の作業はフォルダ名ではなくそのタグの ID で書く。
型の定義に合う ``TAG.md`` があれば、無いか空の報告対象・話題・使ったルーチンにだけ渡された値を入れ（共有の
``write_tag`` が先頭の塊を型の定義の順に書き直す。ID・既存の値・本文は変えない）、合わない ``TAG.md``（型に無い
キーのある古い形を含む）は 1 バイトも変えず、理由の名前を返す。ルーチンのタグ（定義の隣の ``TAG.md``）が無ければ
ID を発行して書く。読んだ後に書き換えられていたら書かない（``tag_changed``）。

RunLog は ``~/.doggies/logs/projects/<案件キー>/work/<時刻>-start/``。語彙は ``core/doctor/common.md``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath

from doggies.commands import pinned_files
from doggies.commands.doberman import records
from doggies.commands.work.find import find_work_candidates, previous_work, seed_of
from doggies.commands.work.folders import delivered, seed, versions
from doggies.commands.session_lock import SessionLockError, pinned_directory
from doggies.commands.work import tag as work_tag
from doggies.paths import WORK_DIR, folder_name_problem, is_link
from doggies.assets import SKILL_LEAF_RE
from doggies.domain.common.object_types import Rejection, bundled_object_types, check_object
from doggies.domain.common.tags import write_tag
from doggies.utils.object_id import new_id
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
    tag_info: dict = field(default_factory=dict)  # タグの ID・合わない理由と、RunLog に残すタグの判断（Issue #91）
    tag: str | None = None  # created / added / kept / mismatched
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
    if not name or folder_name_problem(name) or len(name) + 14 > _MAX_NAME_CHARS:
        raise WorkStartError("invalid_work_name")
    return name


def _check_summary(summary: str | None) -> None:
    """``--summary`` はタグに書かない（Issue #91）。呼び出し側の互換のため受け、形だけ確かめる。"""
    if summary is None:
        return
    summary = summary.strip()
    if not summary or "\n" in summary or "\r" in summary or len(summary) > _MAX_SUMMARY_CHARS:
        raise WorkStartError("invalid_summary")


def _check_tag_values(report_to: str | None, topics: tuple[str, ...]) -> dict:
    """報告対象と話題を型の定義の作業で検査し、値のあるものだけを返す。合わなければ何も作らず理由の名前で止める。

    共有の ``write_tag`` は値を JSON で書くので、書いた値は必ず同じ値に読み戻せる（書いて読み直す検査は要らない）。
    """
    values: dict = {}
    if report_to is not None and report_to.strip():
        values["report_to"] = report_to.strip()
    if topics:
        values["topics"] = [topic.strip() for topic in topics]
    problems = [p for p in check_object(bundled_object_types(), "work", values) if p.reason != "missing_id"]
    if problems:
        location = problems[0].location or ""
        raise WorkStartError("invalid_topics" if location.startswith("topics") else "invalid_report_to")
    return values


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
        found = seed_of(project, previous, candidates)  # 未納品なら continues を遡る
        return Decision("same_day", previous, version, version_rule, previous, candidates, seed=found)
    folder = f"{_WORK}/{now}_{name}"
    if (project / folder).exists():  # 同じ時刻・同じ名前の物が候補に載らない形で既にある（読めないタグなど）
        raise WorkStartError("folder_exists")
    rule = "new_day" if previous else "new"
    return Decision(rule, folder, "v1", "first", previous, candidates, seed=seed_of(project, previous, candidates))


def _write_tag(project: Path, decision: Decision, now: str, values: dict) -> str:
    """``TAG.md`` を書く・無いか空のキーに足す。返り値は ``created`` / ``added`` / ``kept`` / ``mismatched``。

    ``decision.tag_info`` にタグの ID（``tag_id``）と、合わないときの理由（``tag_problem``）を入れる。
    """
    info = decision.tag_info
    types = bundled_object_types()
    with pinned_directory(project, Path(decision.folder or "")) as (directory, dir_fd):
        data = pinned_files.read_optional(directory, dir_fd, work_tag.TAG_NAME)
        tag = work_tag.read(data, "work")
        if tag.state == "rejected":
            info["tag_problem"] = tag.problems[0].reason
            return "mismatched"
        if tag.state == "no_head":  # 先頭の塊の無い ``TAG.md`` は作業のタグではない。前に足さない
            info["tag_problem"] = "no_head"
            return "mismatched"
        if tag.state == "missing":
            values = {"id": new_id("work"), "date": work_tag.started_at(now), **values}
            done = "created"
        else:
            # 前の作業は新しく書くタグにだけ書く（既にあるタグの値は機械が決めたもの）
            values = {key: value for key, value in values.items() if key != "previous_work"}
            if tag.id is None:  # 型の定義に合うが ID が空のタグには、ここで ID を発行する
                values["id"] = new_id("work")
            done = "added"
        new = write_tag(data, types, "work", values)
        if isinstance(new, Rejection):
            info["tag_problem"] = new.reason
            return "mismatched"
        if new == data:
            info["tag_id"] = tag.id
            return "kept"
        refused = records.replace_if_unchanged(directory, dir_fd, work_tag.TAG_NAME, data, new)
        if refused not in (None, "unchanged"):
            info["tag_problem"] = refused
            return "mismatched"
        info["tag_id"] = work_tag.read(new, "work").id
        return done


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
    """新しい日の続きなら、前の作業のタグの ID。結果は ``linked`` / ``no_id``（前のタグが古い形など）/ ``none``。"""
    if decision.rule != "new_day":
        return None, "none"
    found = next((c.get("id") for c in decision.candidates if c["path"] == decision.previous), None)
    if found and not check_object(bundled_object_types(), "work", {"id": found}):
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
    given = _check_tag_values(report_to, topics)
    decision = decide(project, kind, name, now, place)
    if decision.rule == "needs_confirmation":
        return decision
    decision.created = _create(project, decision)
    previous_id, previous_result = _previous_id(decision)
    routine, routine_result = work_tag.routine_id(project, name, issue=True) if kind == "routine" else (None, "none")
    decision.tag_info |= {"previous_work": previous_result, "routine_id": routine_result}
    values = {**given, "previous_work": previous_id, "routine": routine}
    decision.tag = _write_tag(project, decision, now, {key: value for key, value in values.items() if value})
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
            seed=decision.seed,
            tag=decision.tag,
            created_count=len(decision.created),
            **given,
            **decision.tag_info,
        )
    return decision.payload()
