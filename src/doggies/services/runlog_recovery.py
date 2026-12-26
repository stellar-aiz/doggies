"""落ちた run や配置に失敗した run の ``events.jsonl`` を、案件へ配置し直す（Issue #540）。host だけが行う。

きっかけは 3 つ: RunLog を開いたとき、檻の子を起動するとき（:func:`open_session`）、子が終わったとき
（:func:`close_session`）。作業分の置き場とロックは ``runlog_spool``、案件への配置は ``RunLog`` が持つ。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from doggies.services import runlog_spool
from doggies.services.runlog import RunLog, _display_path, current_runlog, record_or_handoff

log = logging.getLogger(__name__)

#: ``runlog_events_recovered`` に並べる run の数の上限（件数は ``*_count`` に全数を載せる）。
_RECOVERY_ROWS = 20


def recover_events(project: Path) -> dict[str, Any]:
    """落ちた run や配置に失敗した run の作業分を、案件へ配置し直す（Issue #540）。host だけが行う。

    実行中の run（ロックを取れない）には触らない。案件に別の内容があれば変えず、作業分も残す。
    したことがあれば ``runlog_events_recovered`` の payload を、無ければ空を返す。
    """
    from doggies.services.confinement import is_confined  # confinement が runlog を import するので遅延する

    if is_confined():
        return {}
    recovered: list[str] = []
    failed: list[tuple[runlog_spool.Entry, OSError]] = []
    for session_tmp in runlog_spool.sessions(project):
        failed += runlog_spool.collect(project, session_tmp)
    for entry in runlog_spool.entries(runlog_spool.host_dir(project)):
        try:
            _recover_entry(project, entry)
        except OSError as exc:
            failed.append((entry, exc))
        else:
            recovered.append(f"{entry.dog}/{entry.run_id}")
    kept = [row for entry, exc in failed if (row := _kept_row(project, entry, exc)) is not None]
    if not recovered and not kept:
        return {}
    return {
        "recovered": recovered[:_RECOVERY_ROWS],
        "recovered_count": len(recovered),
        "kept": kept[:_RECOVERY_ROWS],
        "kept_count": len(kept),
        "kept_bytes": sum(row["bytes"] for row in kept),
    }


def _kept_row(project: Path, entry: runlog_spool.Entry, exc: OSError) -> dict[str, Any] | None:
    """残した作業分と理由。実行中か、別のプロセスが先に片付けたなら ``None``。"""
    if isinstance(exc, runlog_spool.SpoolBusy):
        return None
    try:
        size = entry.path.lstat().st_size
    except OSError:
        return None
    return {
        "run": f"{entry.dog}/{entry.run_id}",
        "reason": runlog_spool.unplaced_reason(exc),
        "errno": exc.errno,
        "bytes": size,
        "path": _display_path(project, entry.path),
    }


def _recover_entry(project: Path, entry: runlog_spool.Entry) -> None:
    run = RunLog.existing(project, entry.dog, entry.run_id)
    fd = runlog_spool.open_locked(entry.path)
    try:
        run._place_events(fd)
    finally:
        os.close(fd)
    runlog_spool.discard(entry.path)


def open_session(project: Path, session_tmp: Path) -> dict[str, str]:
    """檻の子を起動する直前に host が呼ぶ。前に残った作業分を回収し、子に重ねる env を返す（Issue #540）。

    RunLog を子だけが開く経路（husky / doberman の会話）では host の RunLog が無いので、回収の記録は子へ渡す。
    """
    # host の RunLog は開いたときに回収済み。
    recovery = {} if current_runlog() else recover_events(project)
    env = record_or_handoff("runlog_events_recovered", **recovery) if recovery else {}
    try:
        return env | runlog_spool.remember_session(project, session_tmp)
    except OSError as exc:  # 置き場を渡さなければ、子は案件へ直接書いて理由を残す
        log.warning("RunLog の作業分の置き場を控えられません: %s", exc)
        return env


def close_session(project: Path, session_tmp: Path) -> None:
    """子が終わった後、session tmp を消す前に host が呼ぶ。子が配置せずに終わった作業分を引き取って配置する。

    呼び手はこの後で資格情報を含む session tmp を消すので、何が起きても例外を上げない。
    """
    try:
        recovery = recover_events(project)
        runlog = current_runlog()
        if runlog is not None:
            runlog.record_recovery(recovery)
        elif recovery.get("kept"):
            log.warning("RunLog の作業分を配置できません: %s", recovery["kept"])
        remaining = runlog_spool.session_entries(project, session_tmp)
        if remaining:
            log.warning("RunLog の作業分を引き取れません: %s", [entry.path.name for entry in remaining])
        else:
            runlog_spool.forget_session(project, session_tmp)
    except Exception:  # noqa: BLE001 — 上の理由で握り、原因だけ残す
        log.exception("RunLog の作業分の引き取りに失敗しました")
