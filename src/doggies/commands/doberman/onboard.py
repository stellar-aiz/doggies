"""``doberman onboard``: 足りない基本文脈を、議事録の確証のある事実だけから初めて作る（Issue #287・#292）。

対象は固定名の ``0_KeyContext/charter.md`` と ``stakeholders.md``。どちらかが無ければ調査し、両方あれば何もしない。
完了の記録は持たず、ファイルの有無だけで決めるので、消せばまた作る。調査は ``catchup_run.review`` に任せ、確認事項の
答えを未読の議事録から探すことを ``FOLLOWUP_LIMIT`` 件まで許す（Issue #289）。ファイル整備（sniff・bury・tag）も、
patrol への引き継ぎも行わない。

- 既にあるファイルは空でも変えない。読めないファイルは「無い」とみなさず、調査の前に止まる
- 別名のファイル（``Stakeholder_list.md`` など）は照合に使わない。使うと「記載済み」になり固定名がいつまでも
  作られない。あることを名前で示し、字数の合計には含める
- 自動で書くのは ``catchup.hold_reason`` が ``None`` の提案だけ。1 件も無いファイルは作らない（空のファイルも見出しも
  作らない）ので、資料が増えた後の実行で作れる
- 調査できなかった入力（``Review.gaps``）があれば、何も作らない
- 保留した提案は、今回作れたファイルの分だけを端末で 1 件ずつ聞き、承認されたものを足す。端末でない・中断・
  聞いている間に議事録かファイルが変わったときは足さない
- 字数の上限を超えても切らずに作る。整理の提案は、次の ``patrol --due`` が ``context_proposals`` で出す
- 調査の間に patrol が議事録を動かさないよう、同じ案件の巡回と排他する
- 終わり方（``onboard_finished``・``onboard_file``・``onboard_approval``）の読み方は ``doctor_catchup``
"""

from __future__ import annotations

import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import click
from rich.console import Console

from doggies.commands.doberman import catchup_run, context_files
from doggies.commands.doberman.minutes_ledger import _project
from doggies.commands.session_lock import SessionBusy, SessionLockError, acquire_patrol_lock
from doggies.domain.doberman.catchup import FIELDS, Catchup, Creation, Item, hold_reason
from doggies.paths import KEY_CONTEXT_DIR
from doggies.services import confinement
from doggies.services.llm.runlog_bridge import omit_response_text
from doggies.services.runlog import RunLog

#: 確認事項の答えを探して加える、未読の議事録の件数の上限。初期値で、実案件で効果と負担を見て決め直す（Issue #289）。
FOLLOWUP_LIMIT = 3
_STAGE = "onboard"
#: 作るファイルと、その項目が ``FIELDS`` で持つ名前の先頭・見出し。
_FILES = {"charter.md": ("charter", "案件の概要"), "stakeholders.md": ("stakeholder", "主要関係者")}
_HOLD_TEXT = {
    "inferred": "議事録に明記がない推定",
    "undecided": "まだ決まっていない内容",
    "conflict": "食い違いのある記述に基づく内容",
}


def run_onboard(dir: str, *, backend_name: str) -> int:
    """足りない基本文脈があれば調査し、確証のある事実から作る。終了コードを返す。"""
    project = _project(dir, False)
    rc = confinement.reexec_confined(
        ["doberman", "onboard", confinement.PROJECT_PLACEHOLDER, "--backend", backend_name],
        project_dir=project,
        backend_name=backend_name,
    )
    if rc is not None:
        return rc
    with RunLog(cwd=project, dog="doberman", run_kind="onboard") as log:
        log.disk_event_filter = omit_response_text
        try:
            lock = acquire_patrol_lock(project)
        except SessionLockError as exc:
            reason = "busy" if isinstance(exc, SessionBusy) else "lock_failed"
            text = "初回調査を開始できません。整備や調査の実行状況とロックを確認してください。"
            return _stop(log, reason, text, detail=type(exc).__name__)
        with lock:
            return _onboard(project, backend_name, log)


def _onboard(project: Path, backend_name: str, log: RunLog) -> int:
    """巡回のロックの中で呼ぶ。"""
    console = Console(highlight=False, markup=False, soft_wrap=True)
    existing, unreadable = catchup_run.read_fixed(project)
    if unreadable:
        text = f"基本文脈を読めないため、調査していません（read_failed）: {'、'.join(unreadable)}"
        return _stop(log, "read_failed", text)
    missing = [name for name in _FILES if name not in existing]
    if not missing:
        _finish(log, "already_exists")
        console.print("charter.md と stakeholders.md は作成済みです。再調査には doberman catchup を使ってください。")
        return 0
    _print_aliases(console, project, missing)

    used = context_files.key_context_size(project)["total"]
    review = catchup_run.review(
        project, backend_name, log,
        followup_limit=FOLLOWUP_LIMIT, creation=Creation(used, context_files.SIZE_LIMIT),
    )  # fmt: skip
    if review.result is None:
        console.print("初回調査は未完了です。資料を確認後、doberman onboard で再試行できます。")
        _finish(log, review.outcome)
        return int(review.failed)
    if review.gaps:
        console.print(
            "\n初回調査は未完了です。調べられなかった資料か変わった資料があるため、ファイルは作っていません。"
        )
        console.print("資料を確認後、doberman onboard で再試行できます。")
        _finish(log, "incomplete", gaps=list(review.gaps))
        log.mark_failed("incomplete")
        return 1

    created, failed = _create(project, missing, review.result, console, log)
    _print_kept(console, existing, review.result)
    approved = _approve(project, created, review, console, log)
    if failed:
        _finish(log, "write_failed")
        log.mark_failed("write_failed")
        return 1
    if not created:
        _finish(log, "no_confirmed")
        return 0
    _finish(log, "created" if len(created) == len(missing) else "partially_created")
    if not approved:
        log.mark_failed("approval_failed")
    return int(not approved)


def _create(
    project: Path, missing: Sequence[str], result: Catchup, console: Console, log: RunLog
) -> tuple[dict[str, str], bool]:
    """確証のある提案だけでファイルを作る。作れたファイルの版と、書けなかったものがあるかを返す。"""
    created: dict[str, str] = {}
    failed = False
    for name in missing:
        items = _items(result, name)
        reasons = {number: hold_reason(item, result.questions) for number, item in items.items()}
        confirmed = [item for number, item in items.items() if reasons[number] is None]
        outcome, reason, path = "no_confirmed", None, (KEY_CONTEXT_DIR / name).as_posix()
        if confirmed:
            text = _render(name, confirmed)
            written = context_files.operate(project, command="write", path=name, expected="missing", text=text)
            if written["ok"]:
                outcome, created[name] = "created", written["version"]
                console.print(f"\n作成しました: {path}（確証のある提案 {len(confirmed)} 件。根拠は上の各提案）")
                console.print("\n".join(f"  {line}".rstrip() for line in text.splitlines()))
            else:
                outcome, reason, failed = "failed", written["reason"], True
                why = "調査の間に作られたファイルを残しました" if reason == "conflict" else "書き込めませんでした"
                console.print(f"\n作成できません: {path}。{why}（{reason}）。")
        else:
            console.print(f"\n作成していません: {path}。確証のある情報がありません。資料が増えたら、また調査します。")
        if any(reasons.values()):
            console.print()
        for number, held in reasons.items():
            if held:
                console.print(f"保留: 提案 {number}（{_HOLD_TEXT[held]}）")
        held_counts = Counter(held for held in reasons.values() if held)
        log.event_sync(
            "onboard_file", stage=_STAGE, path=path, outcome=outcome, reason=reason, confirmed=len(confirmed),
            inferred=held_counts["inferred"], undecided=held_counts["undecided"], conflict=held_counts["conflict"],
        )  # fmt: skip
    return created, failed


def _approve(project: Path, created: dict[str, str], review: catchup_run.Review, console: Console, log: RunLog) -> bool:
    """作れたファイルについて保留した提案を端末で聞き、承認されたものを足す。書き込みに失敗したら ``False``。"""
    result = review.result
    assert result is not None
    held = [
        (name, number, item)
        for name in created
        for number, item in _items(result, name).items()
        if hold_reason(item, result.questions)
    ]
    if not held:
        return True
    if not _interactive():
        _log_approval(log, "not_terminal", len(held))
        console.print("\n保留した提案は反映していません。反映するには、Doberman との会話で内容を伝えてください。")
        return True
    console.print("\n保留した提案を、作成したファイルに足すかを選んでください。")
    approved: dict[str, set[int]] = {}
    try:
        for name, number, item in held:
            console.print(f"\n提案 {number}［{catchup_run.FIELD_TEXT[item.field]}］→ {name}\n  {item.text}")
            if click.confirm("この内容を反映しますか", default=False):
                approved.setdefault(name, set()).add(number)
    except click.Abort:
        _log_approval(log, "interrupted", len(held))
        console.print("\n中断しました。保留した提案は反映していません。")
        return True
    count = sum(map(len, approved.values()))
    if approved and catchup_run.recheck_minutes(project, review.sources):
        _log_approval(log, "input_changed", len(held), count)
        console.print("\n選んでいる間に議事録が変わったため、保留した提案は反映していません。")
        return False
    ok = True
    for name, numbers in approved.items():
        items = [
            item
            for number, item in _items(result, name).items()
            if number in numbers or hold_reason(item, result.questions) is None
        ]
        written = context_files.operate(
            project, command="write", path=name, expected=created[name], text=_render(name, items)
        )
        if written["ok"]:
            console.print(f"\n反映しました: {name}（承認した提案 {len(numbers)} 件）")
        else:
            ok = False
            console.print(f"\n反映できません: {name}。今の内容を残しました（{written['reason']}）。")
    _log_approval(log, "answered" if ok else "write_failed", len(held), count)
    return ok


def _interactive() -> bool:
    """案を読めて、答えられる端末か。"""
    return sys.stdin.isatty() and sys.stdout.isatty()


def _items(result: Catchup, name: str) -> dict[int, Item]:
    """``name`` に書く提案を、表示した番号で引く。"""
    prefix = _FILES[name][0]
    return {number: item for number, item in enumerate(result.proposals, 1) if FIELDS[item.field] == prefix}


def _render(name: str, items: Sequence[Item]) -> str:
    """ファイルの全文。見出しと箇条書きは機械が付け、項目は ``FIELDS`` の順に並べる。"""
    prefix, title = _FILES[name]
    fields = [field for field, owner in FIELDS.items() if owner == prefix]
    blocks = [f"# {title}"]
    for field in fields:
        lines = [line for item in items if item.field == field for line in item.text.splitlines() if line.strip()]
        if not lines:
            continue
        if len(fields) > 1:
            blocks.append(f"## {catchup_run.FIELD_TEXT[field]}")
        blocks.append("\n".join(line if line.lstrip().startswith("- ") else f"- {line.strip()}" for line in lines))
    return "\n\n".join(blocks) + "\n"


def _print_aliases(console: Console, project: Path, missing: Sequence[str]) -> None:
    files, unreadable = context_files.read_own(project)
    for name in missing:
        if found := [other for other in (*files, *unreadable) if other.lower().startswith(_FILES[name][0])]:
            console.print(
                f"注意: {name} は無く、別の名前のファイルがあります（照合には使いません）: {'、'.join(found)}"
            )


def _print_kept(console: Console, existing: dict[str, str], result: Catchup) -> None:
    for name in _FILES:
        if name in existing and (items := _items(result, name)):
            numbers = "、".join(map(str, items))
            console.print(f"\n既にある {name} は変更していません（提案 {numbers} は表示だけ）。")


def _log_approval(log: RunLog, outcome: str, held: int, approved: int = 0) -> None:
    log.event_sync("onboard_approval", stage=_STAGE, outcome=outcome, held=held, approved=approved)


def _finish(log: RunLog, outcome: str, **fields: Any) -> None:
    log.event_sync("onboard_finished", stage=_STAGE, outcome=outcome, **fields)


def _stop(log: RunLog, reason: str, text: str, **fields: Any) -> int:
    _finish(log, reason, **fields)
    log.mark_failed(reason)
    Console(stderr=True, highlight=False, markup=False, soft_wrap=True).print(text)
    return 1
