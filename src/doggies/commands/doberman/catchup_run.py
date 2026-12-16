"""``doberman catchup``: 過去の議事録から案件を理解し、提案と確認事項を表示する（Issue #274）。

``onboard`` は同じ調査に初回判定を加える。正常に表示した事実だけを onboard.json に保存する。
基本文脈への反映や patrol への引き継ぎの完了を意味しない。

``catchup_minutes.select`` で議事録を選び、読めた基本文脈と一緒に ``catchup.generate`` へ 1 回だけ渡して、結果を端末に
出す。案件の資料・基本文脈・共有メモリ・提案台帳は書かず、確認台帳も読まない。
単独の catchup が書くのは RunLog だけ。LLM を呼ぶので confined の子で動く。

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
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from rich.console import Console

from doggies.commands.doberman import catchup, catchup_minutes, context_files, minutes_files, records, tagging
from doggies.commands.doberman.minutes_ledger import _project
from doggies.commands.session_lock import SessionBusy, SessionLockError, acquire_patrol_lock
from doggies.domain.doberman.catchup import Catchup, Item, Source
from doggies.paths import KEY_CONTEXT_DIR
from doggies.services import confinement
from doggies.services.llm.runlog_bridge import omit_response_text
from doggies.services.runlog import RunLog

#: 最初と最後の期間の日数と、それぞれから選ぶ件数の上限。
DAYS = 30
LIMIT = 10
_STAGE = "catchup"
_CONTEXT = KEY_CONTEXT_DIR.as_posix()

_FIELD_TEXT = {
    "background": "背景",
    "purpose": "目的",
    "scope": "範囲",
    "period": "期間",
    "stakeholders": "主要関係者",
}
_KIND_TEXT = {"missing_information": "情報不足", "conflict": "食い違い"}
_EXCLUDED_TEXT = {"out_of_range": "期間外", "over_limit": "件数の上限", "undated": "名前に日付なし"}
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


def _recheck(
    project: Path, sources: Sequence[Source], context: Mapping[str, str], unreadable: Sequence[str]
) -> list[tuple[str, str]]:
    """LLM に渡した後で変わったか読めなくなったものの、パスと理由の名前（変わったものは ``changed``）。"""
    found = []
    for source in sources:
        try:
            _, version = minutes_files.read_checked(project, source.path)
        except minutes_files.SourceUnreadable as exc:
            found.append((source.path, exc.reason))
            continue
        if version != source.sha256:
            found.append((source.path, "changed"))
    if _CONTEXT in unreadable:
        return found
    now, lost = _read_context(project)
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
    groups: dict[tuple[str, str | None], list[str]] = defaultdict(list)
    for item in selection.not_selected:
        groups[item.reason, item.detail].append(item.path)
    for (reason, detail), excluded in groups.items():
        log.event_sync(
            "catchup_not_selected", stage=_STAGE, reason=reason, detail=detail, count=len(excluded), paths=excluded
        )


def _finish(log: RunLog, outcome: str, **fields: Any) -> None:
    log.event_sync("catchup_finished", stage=_STAGE, outcome=outcome, **fields)


def run_catchup(dir: str, *, backend_name: str) -> int:
    """議事録を選び、提案と確認事項を表示する。終了コードを返す。"""
    return _run(dir, backend_name, "catchup")


def run_onboard(dir: str, *, backend_name: str) -> int:
    """初回調査だけを記録する。反映・通常の提案台帳への引き継ぎは行わない。"""
    return _run(dir, backend_name, "onboard")


def _run(dir: str, backend_name: str, command: str) -> int:
    project = _project(dir, False)
    rc = confinement.reexec_confined(
        ["doberman", command, confinement.PROJECT_PLACEHOLDER, "--backend", backend_name],
        project_dir=project,
        backend_name=backend_name,
    )
    if rc is not None:
        return rc
    # 資料の ``[...]`` を rich の書式として解釈させない。長い行やパスは折り返さない。
    console = Console(highlight=False, markup=False, soft_wrap=True)
    errors = Console(stderr=True, highlight=False, markup=False, soft_wrap=True)
    with RunLog(cwd=project, dog="doberman", run_kind=command) as log:
        log.disk_event_filter = omit_response_text
        if command == "onboard":
            return _onboard(project, backend_name, log, console, errors)
        outcome = _review(project, backend_name, log, console, errors)
        return int(outcome in ("generation_failed", "all_unreadable"))


_LEDGER = Path(".doggies/doberman")
_RECORD = "onboard.json"
_SHOWN = {"format": 1, "initial_review": "shown"}


def _onboard(project: Path, backend: str, log: RunLog, console: Console, errors: Console) -> int:
    # 初回の調査中に patrol が議事録を移動しないよう、既存の巡回と同じ排他を使う。
    try:
        lock = acquire_patrol_lock(project)
    except SessionLockError as exc:
        reason = "busy" if isinstance(exc, SessionBusy) else "lock_failed"
        log.event_sync("onboard_finished", stage="onboard", outcome=reason, detail=type(exc).__name__)
        log.mark_failed(reason)
        errors.print("初回調査を開始できません。整備や調査の実行状況とロックを確認してください。")
        return 1

    with lock:
        try:
            state = records.read_document(project, _LEDGER, _RECORD)
            if state is not None:
                if type(state.get("format")) is not int or state != _SHOWN:
                    raise records.JournalError("invalid_onboard_record")
                log.event_sync("onboard_finished", stage="onboard", outcome="already_shown")
                console.print("初回調査の結果は表示済みです。再調査には doberman catchup を使ってください。")
                return 0
        except (OSError, ValueError, records.JournalError, SessionLockError) as exc:
            return _record_error(log, errors, "read_failed", exc)

        outcome = _review(project, backend, log, console, errors)
        if outcome in ("proposed", "needs_review", "no_change"):
            try:
                records.publish_document(project, _LEDGER, _RECORD, _SHOWN)
            except (OSError, ValueError, records.JournalError, SessionLockError) as exc:
                return _record_error(log, errors, "write_failed", exc)
            console.print("初回調査の結果を表示しました。基本文脈には反映していません。")
        else:
            console.print("初回調査は未完了です。資料を確認後、doberman onboard で再試行できます。")
        log.event_sync("onboard_finished", stage="onboard", outcome=outcome)
        if outcome == "incomplete":
            log.mark_failed("incomplete")
        return int(outcome in ("generation_failed", "all_unreadable", "incomplete"))


def _record_error(log: RunLog, errors: Console, reason: str, exc: Exception) -> int:
    log.event_sync("onboard_finished", stage="onboard", outcome=reason, detail=type(exc).__name__)
    log.mark_failed(reason)
    errors.print(f"初回調査の記録を確認・保存できません（{reason}）。")
    return 1


def _review(project: Path, backend_name: str, log: RunLog, console: Console, errors: Console) -> str:
    log.event_sync("catchup_started", stage=_STAGE, backend=backend_name, days=DAYS, limit=LIMIT)
    selection = catchup_minutes.select(project, days=DAYS, limit=LIMIT)
    _log_selection(log, selection)
    _print_selection(console, selection)
    if not selection.selected:
        _without_minutes(log, selection.status, console, errors)
        return selection.status
    context, unreadable = _read_context(project)
    context_files.log_size(log, _STAGE, context_files.size(context, unreadable))
    _print_unverified(console, unreadable)
    console.print("AI が読んでいます。数分かかることがあります。")
    try:
        result = asyncio.run(catchup.generate(project, selection.selected, context, backend_name=backend_name, log=log))
    except tagging.Failed as exc:
        _finish(log, "generation_failed", reason=exc.reason, **exc.fields)
        log.mark_failed("generation_failed")
        default = _REJECTED_TEXT if "place" in exc.fields else "AI の結果を得られませんでした"
        text = _FAILURE_TEXT.get(exc.reason, default)
        errors.print(f"\n生成失敗: {text}（{exc.reason}）。提案はありません。")
        return "generation_failed"
    stale = _recheck(project, selection.selected, context, unreadable)
    for path, reason in stale:
        log.event_sync("catchup_input_changed", stage=_STAGE, level="warning", path=path, reason=reason)
    _finish(log, result.status, proposals=len(result.proposals), questions=len(result.questions), stale=len(stale))
    _print_stale(console, stale)
    _print_result(console, result)
    return "incomplete" if stale or unreadable or selection.status != "ok" else result.status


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
    for item in selection.not_selected:
        if text := _UNREADABLE_TEXT.get(item.reason):
            console.print(f"警告: 未検討（{text}）: {item.path}（{item.detail}）")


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
        _print_item(console, f"提案 {number}［{_FIELD_TEXT[item.field]}］{kind}", "案", item)
    for number, item in enumerate(result.questions, 1):
        kind = _KIND_TEXT[item.kind or ""]
        _print_item(console, f"要確認 {number}［{_FIELD_TEXT[item.field]}］{kind}", "問い", item)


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
