"""``doberman catchup``: 過去の議事録から案件を理解し、提案と確認事項を表示する（Issue #274）。

``catchup_minutes.select`` で議事録を選び、読めた基本文脈と一緒に ``catchup.generate`` へ 1 回だけ渡して、結果を端末に
出す。案件の資料・基本文脈・共有メモリ・提案台帳は書かず、確認台帳も読まない。書くのは RunLog だけ。LLM を呼ぶので
confined の子で動く。調査の本体 ``review`` は ``onboard`` も使い、事実（``Review``）だけを返す。基本文脈を作る
``onboard``（``creation``）には、固定名のファイルだけを照合させ、提案ごとの確かさも返させる（Issue #292）。

呼び出し側が ``followup_limit`` で許したときだけ、確認事項の答えを未読の議事録から一度だけ探す（Issue #289）。
検索語は 1 回目の生成で一緒に返させ、``catchup_minutes.search`` が選んだ議事録を元の議事録に加えて、もう 1 回だけ
生成する。未読の議事録・確認事項・一致のどれかが無ければ生成は 1 回で終わる。2 回目に失敗したら、1 回目の結果を
警告付きで出す。

- 一部が読めなくても、議事録が 1 件でも読めれば続ける。読めない議事録・フォルダは未検討、読めない基本文脈は未照合と、
  結果より前に示す
- 生成の後に、渡した議事録の本文の版と基本文脈を読み直す。変わったか読めなくなったものを結果より前に示し、結果は
  読み込み時点のものとして出す。作り直さない。はじめから読めなかったものは渡していないので見ない
- 終わり方（``catchup_finished`` の ``outcome``）は ``proposed``・``needs_review``・``no_change``
  （``Catchup.status``）、``no_minutes``・``all_unreadable``（``Selection.status``。LLM を呼ばない）、
  ``generation_failed``（理由は ``tagging.Failed``）。``all_unreadable`` と ``generation_failed`` は終了コード 1

RunLog には件数・選定と除外の理由・警告・終了理由を、名前とパスと数で残す。backend が残すイベントは LLM の応答
（原文の引用を含む）を持つので、その欄だけを書く前に落とす（``runlog_bridge.omit_response_text``）。
"""

from __future__ import annotations

import asyncio
import os
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rich.console import Console

from doggies.commands.doberman import (
    catchup,
    catchup_minutes,
    context_files,
    minutes_files,
    tagging,
)
from doggies.commands.doberman.minutes_ledger import _project
from doggies.domain.doberman.catchup import Catchup, Creation, Item, Source
from doggies.paths import KEY_CONTEXT_DIR
from doggies.services import confinement
from doggies.services.llm.runlog_bridge import omit_response_text
from doggies.services.runlog import RunLog

#: 最初と最後の期間の日数と、それぞれから選ぶ件数の上限。
DAYS = 30
LIMIT = 10
_STAGE = "catchup"
_CONTEXT = KEY_CONTEXT_DIR.as_posix()

FIELD_TEXT = {
    "background": "背景",
    "purpose": "目的",
    "scope": "範囲",
    "period": "期間",
    "stakeholders": "主要関係者",
}
_KIND_TEXT = {"missing_information": "情報不足", "conflict": "食い違い"}
_EXCLUDED_TEXT = {"out_of_range": "期間外", "over_limit": "件数の上限", "undated": "名前に日付なし"}
_LEFT_TEXT = {"over_limit": "件数の上限", "too_large": "AI が 1 回に読める量の上限"}
_UNREADABLE_TEXT = {"unreadable": "読めない議事録", "unreadable_folder": "中を一覧できないフォルダ"}
#: 生成の失敗の説明。応答が検証を通らなかったもの（破れた場所 ``place`` を持つ）は ``_REJECTED_TEXT``。
_FAILURE_TEXT = tagging.REASON_TEXT | {
    "input_too_large": "選んだ議事録と基本文脈が、AI が 1 回に読める量を超えました",
    "call_failed": "AI の呼び出しに失敗しました",
    "timeout": "AI の応答が決まった時間内にありませんでした",
}
_REJECTED_TEXT = "AI の答えが検証を通りませんでした（指定した行が資料に無いなど）"


def _read_context(project: Path) -> tuple[dict[str, str], list[str]]:
    """基本文脈の名前と本文、読めなかったものの project 相対パス。フォルダごと読めなければ、そのフォルダ。"""
    try:
        os.listdir(project / KEY_CONTEXT_DIR)  # read_own の glob は、一覧できないフォルダを空として返す
        files, unreadable = context_files.read_own(project)
    except FileNotFoundError:
        return {}, []
    except OSError:
        return {}, [_CONTEXT]
    return files, [f"{_CONTEXT}/{name}" for name in unreadable]


def read_fixed(project: Path) -> tuple[dict[str, str], list[str]]:
    """``_read_context`` と同じ形で、固定名の 2 つだけを読む。無いファイルは、どちらにも入れない。"""
    files: dict[str, str] = {}
    unreadable = []
    for name in sorted(context_files.WRITABLE):
        result = context_files.operate(project, command="read", path=name)
        if not result["ok"]:
            unreadable.append(f"{_CONTEXT}/{name}")
        elif result["version"] != "missing":
            files[name] = result["text"]
    return files, unreadable


def recheck_minutes(project: Path, sources: Sequence[Source]) -> list[tuple[str, str]]:
    """LLM に渡した後で変わったか読めなくなった議事録の、パスと理由の名前（変わったものは ``changed``）。"""
    found = []
    for source in sources:
        try:
            _, version = minutes_files.read_checked(project, source.path)
        except minutes_files.SourceUnreadable as exc:
            found.append((source.path, exc.reason))
            continue
        if version != source.sha256:
            found.append((source.path, "changed"))
    return found


def _recheck(
    project: Path,
    sources: Sequence[Source],
    context: Mapping[str, str],
    unreadable: Sequence[str],
    read: Callable[[Path], tuple[dict[str, str], list[str]]],
) -> list[tuple[str, str]]:
    """``recheck_minutes`` に、同じ ``read`` で読み直した基本文脈を加えたもの。"""
    found = recheck_minutes(project, sources)
    if _CONTEXT in unreadable:
        return found
    now, lost = read(project)
    if _CONTEXT in lost:
        return [*found, (_CONTEXT, "unreadable")]
    before = {f"{_CONTEXT}/{name}": text for name, text in context.items()}
    after = {f"{_CONTEXT}/{name}": text for name, text in now.items()}
    for path in sorted({*before, *after, *lost} - {*unreadable}):
        if path in lost:
            found.append((path, "unreadable"))
        elif before.get(path) != after.get(path):
            found.append((path, "changed"))
    return found


def _log_selection(log: RunLog, selection: catchup_minutes.Selection) -> None:
    paths = [source.path for source in selection.selected]
    log.event_sync("catchup_selected", stage=_STAGE, status=selection.status, count=len(paths), paths=paths)
    _log_excluded(log, "catchup_not_selected", selection.not_selected)


def _log_excluded(log: RunLog, event: str, items: Sequence[catchup_minutes.NotSelected]) -> None:
    """理由ごとに 1 行。"""
    groups: dict[tuple[str, str | None], list[str]] = defaultdict(list)
    for item in items:
        groups[item.reason, item.detail].append(item.path)
    for (reason, detail), excluded in groups.items():
        log.event_sync(event, stage=_STAGE, reason=reason, detail=detail, count=len(excluded), paths=excluded)


def _finish(log: RunLog, outcome: str, **fields: Any) -> None:
    log.event_sync("catchup_finished", stage=_STAGE, outcome=outcome, **fields)


@dataclass(frozen=True)
class Review:
    """調査 1 回の事実。これで足りるか（初回の調査を終えたとみなすかなど）は、呼び出し側が決める。"""

    outcome: str  # ``catchup_finished`` の ``outcome``
    #: 結果に含められなかった入力の種類: unread_minutes（未検討）・unverified_context（未照合）・
    #: input_changed（入力変更）・followup_failed（追加調査の生成の失敗）
    gaps: tuple[str, ...] = ()
    result: Catchup | None = None  # 表示した結果。表示まで進まなければ無い
    sources: tuple[Source, ...] = ()  # 結果の元になった議事録

    @property
    def failed(self) -> bool:
        return self.outcome in ("all_unreadable", "generation_failed")


def run_catchup(dir: str, *, backend_name: str) -> int:
    """議事録を選び、提案と確認事項を表示する。終了コードを返す。"""
    project = _project(dir, False)
    rc = confinement.reexec_confined(
        ["doberman", "catchup", confinement.PROJECT_PLACEHOLDER, "--backend", backend_name],
        project_dir=project,
        backend_name=backend_name,
    )
    if rc is not None:
        return rc
    with RunLog(cwd=project, dog="doberman", run_kind="catchup") as log:
        log.disk_event_filter = omit_response_text
        return int(review(project, backend_name, log).failed)


def review(
    project: Path, backend_name: str, log: RunLog, *, followup_limit: int = 0, creation: Creation | None = None
) -> Review:
    """議事録の選定から結果の表示までを 1 回行う。confined の子の中で呼ぶ。

    ``followup_limit`` は、確認事項の答えを探して加える未読の議事録の件数の上限（0 なら探さない）。
    ``creation`` なら、固定名の基本文脈だけを照合し、提案に確かさを付けさせる。
    ``log`` の持ち主が、先に ``disk_event_filter`` へ ``omit_response_text`` を置く。
    """
    # 資料の ``[...]`` を rich の書式として解釈させない。長い行やパスは折り返さない。
    console = Console(highlight=False, markup=False, soft_wrap=True)
    errors = Console(stderr=True, highlight=False, markup=False, soft_wrap=True)
    log.event_sync("catchup_started", stage=_STAGE, backend=backend_name, days=DAYS, limit=LIMIT)
    selection = catchup_minutes.select(project, days=DAYS, limit=LIMIT)
    _log_selection(log, selection)
    _print_selection(console, selection)
    if not selection.selected:
        _without_minutes(log, selection.status, console, errors)
        return Review(selection.status)
    read = read_fixed if creation else _read_context
    context, unreadable = read(project)
    context_files.log_size(log, _STAGE, context_files.size(context, unreadable))
    _print_unverified(console, unreadable)
    console.print("AI が読んでいます。数分かかることがあります。")

    def generate(sources: Sequence[Source], *, search: bool = False) -> Catchup:
        return asyncio.run(
            catchup.generate(
                project, sources, context, backend_name=backend_name, log=log, search=search, creation=creation
            )
        )

    sources = selection.selected
    try:
        result = generate(sources, search=bool(followup_limit and selection.unread))
    except tagging.Failed as exc:
        _finish(log, "generation_failed", reason=exc.reason, **exc.fields)
        log.mark_failed("generation_failed")
        errors.print(f"\n生成失敗: {_failure_text(exc)}。提案はありません。")
        return Review("generation_failed")
    failure = None
    if followup_limit:
        followup = _follow_up(project, selection, result, context, limit=followup_limit, creation=creation, log=log)
        _print_followup(console, followup)
        selection = followup.selection
        if followup.added:
            try:
                # 失敗したら sources は 1 回目のまま。表示する結果の元になった議事録を再確認するため。
                result, sources = generate(selection.selected), selection.selected
            except tagging.Failed as exc:
                failure = exc
                log.event_sync(
                    "catchup_followup_failed", stage=_STAGE, level="warning", reason=exc.reason, **exc.fields
                )
    stale = _recheck(project, sources, context, unreadable, read)
    for path, reason in stale:
        log.event_sync("catchup_input_changed", stage=_STAGE, level="warning", path=path, reason=reason)
    _finish(log, result.status, proposals=len(result.proposals), questions=len(result.questions), stale=len(stale))
    if failure:
        console.print(f"\n警告: 追加調査は未完了です。{_failure_text(failure)}。議事録を加える前の結果を示します。")
    _print_stale(console, stale)
    _print_result(console, result)
    gaps = {
        "unread_minutes": selection.status == "partially_unreadable",
        "unverified_context": bool(unreadable),
        "input_changed": bool(stale),
        "followup_failed": failure is not None,
    }
    return Review(result.status, tuple(name for name, found in gaps.items() if found), result, tuple(sources))


def _follow_up(
    project: Path,
    selection: catchup_minutes.Selection,
    result: Catchup,
    context: Mapping[str, str],
    *,
    limit: int,
    creation: Creation | None,
    log: RunLog,
) -> catchup_minutes.Followup:
    """確認事項の答えを探す議事録を選び、選び方を件数・理由・パスで残す。検索語と問いは残さない。"""
    found = catchup_minutes.search(
        project,
        selection,
        result.questions,
        limit=limit,
        fits=lambda sources: catchup.fits(sources, context, creation=creation),
    )
    paths = [source.path for source in found.added]
    log.event_sync(
        "catchup_followup", stage=_STAGE, outcome=found.outcome, limit=limit, candidates=len(selection.unread),
        proposals=len(result.proposals), questions=len(result.questions), count=len(paths), paths=paths,
    )  # fmt: skip
    _log_excluded(log, "catchup_followup_skipped", found.skipped)
    return found


def _failure_text(exc: tagging.Failed) -> str:
    default = _REJECTED_TEXT if "place" in exc.fields else "AI の結果を得られませんでした"
    return f"{_FAILURE_TEXT.get(exc.reason, default)}（{exc.reason}）"


def _without_minutes(log: RunLog, status: str, console: Console, errors: Console) -> None:
    _finish(log, status)
    if status == "no_minutes":
        console.print("\n資料なし: 名前に日付のある議事録がありません。提案は作っていません。")
        return
    log.mark_failed(status)
    errors.print("\n読取失敗: 読める議事録がありません。提案は作っていません。")


def _print_selection(console: Console, selection: catchup_minutes.Selection) -> None:
    sources = selection.selected
    span = f"（{_date(sources[0].date)} 〜 {_date(sources[-1].date)}）" if sources else ""
    console.print(f"検討する議事録: {len(sources)} 件{span}")
    console.print(f"選び方: 最初と最後の各 {DAYS} 日間から、それぞれ最大 {LIMIT} 件")
    reasons = [item.reason for item in selection.not_selected]
    if excluded := [f"{text} {reasons.count(key)} 件" for key, text in _EXCLUDED_TEXT.items() if key in reasons]:
        console.print(f"検討しない議事録: {'、'.join(excluded)}")
    _print_unreadable(console, selection.not_selected)


def _print_unreadable(console: Console, items: Sequence[catchup_minutes.NotSelected]) -> None:
    for item in items:
        if text := _UNREADABLE_TEXT.get(item.reason):
            console.print(f"警告: 未検討（{text}）: {item.path}（{item.detail}）")


def _print_followup(console: Console, followup: catchup_minutes.Followup) -> None:
    """未読の議事録か確認事項が無く、探さなかったときは何も出さない。"""
    if followup.outcome in ("no_candidates", "no_questions"):
        return
    _print_unreadable(console, followup.skipped)
    reasons = [item.reason for item in followup.skipped]
    if left := [f"{text} {reasons.count(key)} 件" for key, text in _LEFT_TEXT.items() if key in reasons]:
        console.print(f"追加調査: 確認事項に関係しそうでも加えない議事録: {'、'.join(left)}")
    if not followup.added:
        console.print("追加調査: 加える議事録はありません。")
        return
    console.print(f"追加調査: 確認事項に関係しそうな議事録を {len(followup.added)} 件加えて、もう一度読みます。")
    for source in followup.added:
        console.print(f"  - {source.path}")


def _print_unverified(console: Console, unreadable: Sequence[str]) -> None:
    for path in unreadable:
        console.print(f"警告: 未照合（読めない基本文脈）: {path}。すでに書かれている内容を提案することがあります。")


def _print_stale(console: Console, stale: Sequence[tuple[str, str]]) -> None:
    if not stale:
        return
    console.print("\n警告: 次の資料は、読み込んだ後に変わったか、読めなくなりました。結果は読み込み時点のものです。")
    for path, reason in stale:
        console.print(f"  - {path}（{'変更あり' if reason == 'changed' else f'再読できない: {reason}'}）")


def _print_result(console: Console, result: Catchup) -> None:
    if result.status == "no_change":
        console.print("\n結果: 変更不要。検討した議事録の範囲では、提案も確認事項もありません。")
        return
    label = "提案あり" if result.proposals else "要確認"
    console.print(f"\n結果: {label}（提案 {len(result.proposals)} 件、要確認 {len(result.questions)} 件）")
    for number, item in enumerate(result.proposals, 1):
        kind = "作成案" if item.current is None else "修正案"
        _print_item(console, f"提案 {number}［{FIELD_TEXT[item.field]}］{kind}", "案", item)
    for number, item in enumerate(result.questions, 1):
        kind = _KIND_TEXT[item.kind or ""]
        _print_item(console, f"要確認 {number}［{FIELD_TEXT[item.field]}］{kind}", "問い", item)


def _print_item(console: Console, heading: str, label: str, item: Item) -> None:
    console.print(f"\n{heading}")
    if item.current is not None:
        console.print(_block("今の記述", item.current))
    console.print(_block(label, item.text))
    for evidence in item.evidence:
        console.print(_block(f"根拠 {_date(evidence.date)} {evidence.path}", evidence.quote))


def _block(label: str, text: str) -> str:
    """見出しの下に、複数行の本文を行ごとに字下げして置く。"""
    return "\n".join([f"  {label}:", *(f"    {line}" for line in text.splitlines())])


def _date(value: str) -> str:
    return value.replace("T", " ")
