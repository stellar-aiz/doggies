"""``doberman onboard``: 初回の案件調査を一度だけ行い、結果を表示した事実を記録する（Issue #287）。

調査は ``catchup_run.review`` に任せ、確認事項の答えを未読の議事録から探すことを ``FOLLOWUP_LIMIT`` 件まで許す
（Issue #289）。ここが決めるのは初回の扱いだけで、ファイル整備（sniff・bury・tag）も、基本文脈
への反映も、patrol への引き継ぎも行わない。

- 記録は ``.doggies/doberman/onboard.json``。表示した事実だけを持ち、反映や引き継ぎの完了を意味しない。形が違う・
  読めない記録は上書きせずに止まる
- 表示済みとするのは、結果を表示でき、調査できなかった入力（``Review.gaps``）が無いときだけ。それ以外は記録せず、
  もう一度実行できる
- 調査の間に patrol が議事録を動かさないよう、同じ案件の巡回と排他する
- 終わり方（``onboard_finished`` の ``outcome``）の読み方は ``doctor_catchup``
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rich.console import Console

from doggies.commands.doberman import catchup_run, records
from doggies.commands.doberman.minutes_ledger import _project
from doggies.commands.session_lock import SessionBusy, SessionLockError, acquire_patrol_lock
from doggies.services import confinement
from doggies.services.llm.runlog_bridge import omit_response_text
from doggies.services.runlog import RunLog

#: 確認事項の答えを探して加える、未読の議事録の件数の上限。初期値で、実案件で効果と負担を見て決め直す（Issue #289）。
FOLLOWUP_LIMIT = 3
_STAGE = "onboard"
_RELDIR = Path(".doggies") / "doberman"
_NAME = "onboard.json"
_SHOWN = {"format": 1, "initial_review": "shown"}
_RECORD_ERRORS = (OSError, ValueError, records.JournalError, SessionLockError)


def run_onboard(dir: str, *, backend_name: str) -> int:
    """初回なら調査して結果を表示し、表示した事実を記録する。終了コードを返す。"""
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
            return _stop(log, reason, exc, text)
        with lock:
            return _review_once(project, backend_name, log)


def _review_once(project: Path, backend_name: str, log: RunLog) -> int:
    """巡回のロックの中で呼ぶ。"""
    console = Console(highlight=False, markup=False, soft_wrap=True)
    try:
        shown = _already_shown(project)
    except _RECORD_ERRORS as exc:
        return _stop(log, "read_failed", exc, "初回調査の記録を確認・保存できません（read_failed）。")
    if shown:
        _finish(log, "already_shown")
        console.print("初回調査の結果は表示済みです。再調査には doberman catchup を使ってください。")
        return 0

    review = catchup_run.review(project, backend_name, log, followup_limit=FOLLOWUP_LIMIT)
    if review.shown and not review.gaps:
        try:
            records.publish_document(project, _RELDIR, _NAME, _SHOWN)
        except _RECORD_ERRORS as exc:
            return _stop(log, "write_failed", exc, "初回調査の記録を確認・保存できません（write_failed）。")
        _finish(log, review.outcome)
        console.print("初回調査の結果を表示しました。基本文脈には反映していません。")
        return 0

    console.print("初回調査は未完了です。資料を確認後、doberman onboard で再試行できます。")
    if review.shown:
        _finish(log, "incomplete", gaps=list(review.gaps))
        log.mark_failed("incomplete")
        return 1
    _finish(log, review.outcome)
    return int(review.failed)


def _already_shown(project: Path) -> bool:
    state = records.read_document(project, _RELDIR, _NAME)
    if state is None:
        return False
    if type(state.get("format")) is not int or state != _SHOWN:  # True == 1 なので型も見る
        raise records.JournalError("invalid_onboard_record")
    return True


def _finish(log: RunLog, outcome: str, **fields: Any) -> None:
    log.event_sync("onboard_finished", stage=_STAGE, outcome=outcome, **fields)


def _stop(log: RunLog, reason: str, exc: Exception, text: str) -> int:
    _finish(log, reason, detail=type(exc).__name__)
    log.mark_failed(reason)
    Console(stderr=True, highlight=False, markup=False, soft_wrap=True).print(text)
    return 1
