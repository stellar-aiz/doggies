"""``doberman maintenance-init`` — 前からあるプロジェクトに標準の ``MAINTENANCE.md`` を置く（#9）。

新しい空のプロジェクトには ``commands/project_maintenance.seed`` が 3 対象の初期設定を置くが、``.doggies`` が既にある
プロジェクトには置けない。ここは利用者が起動したときに、ファイルの無い対象にだけ同じ標準（``TEMPLATES``）を置く。
LLM は使わない。

- 書くのはチャットの保存と同じ ``maintenance_files.write_rule``。版 ``"missing"``（ファイルが無い）のときだけ
  ``TEMPLATES[target]`` の全文を ``.doggies/maintenance/{target}/MAINTENANCE.md`` へ置く。既にある（``exists``）・
  決まりに合わない（``rejected``）対象には触らず、上書きしない。途中で落ちても中身の欠けたファイルを残さない
- 対象フォルダ（``1_Communication/Minutes/``・``2_Data/``・``3_Work/``）が無ければ置かない（``missing_target``）
- ``--dry-run`` は何も書かず、ロックも取らない（RunLog は残す）。設置対象と標準の要約、飛ばす理由と拒否の詳細を返す
- ``--target`` を省くと全対象を扱う。整備定義の状態は見ないので、整備定義が拒否されている対象にも置く。画面
  （整備欄の「整理ルール」の行）は、行に出した対象だけを ``--target`` で渡し、下見と置く対象を行とそろえる
- 結果の行は終了コードによらず必ず出す。``lock_busy``・``io_error``・``unsafe_entry`` が 1 つでもあれば終了コード 1

RunLog（実行の種類 ``maintenance-init``）には対象・理由の名前・相対パス・内容のハッシュだけを残す。
"""

from __future__ import annotations

import sys
from hashlib import sha256
from pathlib import Path

from rich.console import Console

from doggies.commands.doberman import event_handlers, maintenance, maintenance_files, records
from doggies.commands.doberman.chat_lock import SessionBusy, SessionLockError, acquire_context_lock
from doggies.commands.project_maintenance import config_dir
from doggies.domain.doberman import maintenance as rules
from doggies.services.runlog import RunLog

#: 対象（``maintenance.TARGET_DIRS`` の順。CLI の ``--target`` の選択肢と同じ）。
TARGETS: tuple[str, ...] = tuple(maintenance.TARGET_DIRS)
#: 終了コードを 1 にする理由（置けなかったのが利用者の状態ではなく失敗であるもの）。
FAILURES = frozenset(("lock_busy", "io_error", "unsafe_entry"))
_STAGE = "maintenance-init"


def _relative(target: str) -> str:
    return (config_dir(target) / rules.FILE_NAME).as_posix()


def _template(target: str) -> bytes:
    return rules.TEMPLATES[target].encode("utf-8")


def template_summary(target: str) -> dict:
    """``TEMPLATES[target]`` の要約（整理の方式・フォルダの名前と説明）。画面の確認に使う。基準の本文は含めない。"""
    parsed = rules.parse(_template(target))
    assert isinstance(parsed, rules.Maintenance), target  # 同梱の標準は検証を通る（テストで固定）
    return {
        "organize": parsed.organize,
        "folders": [{"name": folder.name, "description": folder.description} for folder in parsed.folders],
    }


#: ``maintenance_files`` の拒否のうち、そのまま理由の名前にするもの。
_PASSED = frozenset(("missing_target", "unsafe_entry", "io_error"))


def _reason(project: Path, target: str, exc: maintenance_files.Refused) -> str:
    """書けなかった理由を、置かなかった理由の名前にする。"""
    if exc.rejection.reason in _PASSED:
        return exc.rejection.reason
    if exc.rejection.reason == "conflict" and maintenance.read(project, target).outcome == "loaded":
        return "exists"
    return "rejected"


def _plan_target(project: Path, target: str) -> tuple[str | None, dict]:
    """設置可否と拒否の詳細は同じ読み取りから返す。実行時は write_rule が再照合する。"""
    try:
        with maintenance_files.target_folder(project, target):
            loaded = maintenance.read(project, target)
    except maintenance_files.Refused as exc:
        return exc.rejection.reason, {}
    except (SessionLockError, records.JournalError, OSError) as exc:
        return maintenance_files.refusal(exc).reason, {}
    if loaded.rejection:
        reason = loaded.rejection.reason
        return (reason if reason in _PASSED else "rejected"), {"maintenance": loaded.summary()}
    return ("exists" if loaded.outcome == "loaded" else None), {}


def _place(project: Path, target: str) -> str | None:
    """置けなければ理由を返す。呼び出し側が文脈のロックを持つ。"""
    try:
        with maintenance_files.target_folder(project, target):
            maintenance_files.write_rule(project, target, "missing", _template(target))
    except maintenance_files.Refused as exc:
        return _reason(project, target, exc)
    except (SessionLockError, records.JournalError, OSError) as exc:
        return maintenance_files.refusal(exc).reason
    return None


def _report(*, dry_run: bool, planned=(), placed=(), skipped=(), reason: str | None = None) -> dict:
    """``--dry-run`` と実行で同じ形の結果。"""
    return {
        "dry_run": dry_run,
        "planned": list(planned),
        "placed": list(placed),
        "skipped": list(skipped),
        "reason": reason,
    }


def _skipped(log: RunLog, target: str, reason: str) -> dict:
    level = "error" if reason in FAILURES else "info"
    log.event_sync(
        "maintenance_seed_skipped", stage=_STAGE, level=level, target=target, reason=reason, path=_relative(target)
    )
    return {"target": target, "reason": reason, "path": _relative(target)}


def plan(project: Path, targets: tuple[str, ...], log: RunLog) -> dict:
    """``--dry-run``。設置対象と標準の要約、飛ばす対象と理由。何も書かない。"""
    planned, skipped = [], []
    for target in targets:
        reason, detail = _plan_target(project, target)
        path = _relative(target)
        log.event_sync("maintenance_seed_planned", stage=_STAGE, target=target, outcome=reason or "planned", path=path)
        if reason is None:
            planned.append({"target": target, "path": path, **template_summary(target)})
        else:
            skipped.append({"target": target, "reason": reason, "path": path, **detail})
    return _report(dry_run=True, planned=planned, skipped=skipped)


def apply(project: Path, targets: tuple[str, ...], log: RunLog) -> dict:
    """ファイルの無い対象にだけ標準を置く。ロックが取れなければ、どの対象も書かずに ``lock_busy``。"""
    placed, skipped = [], []
    try:
        with acquire_context_lock(project):
            for target in targets:
                if (reason := _place(project, target)) is not None:
                    skipped.append(_skipped(log, target, reason))
                    continue
                path = _relative(target)
                digest = sha256(_template(target)).hexdigest()
                log.event_sync("maintenance_seeded", stage=_STAGE, target=target, path=path, sha256=digest)
                placed.append({"target": target, "path": path})
    except SessionBusy:
        for target in targets:
            _skipped(log, target, "lock_busy")
        return _report(dry_run=False, reason="lock_busy")
    return _report(dry_run=False, placed=placed, skipped=skipped)


def failure(report: dict) -> str | None:
    """終了コードを 1 にする理由。無ければ ``None``。"""
    if report["reason"] in FAILURES:
        return report["reason"]
    return next((item["reason"] for item in report["skipped"] if item["reason"] in FAILURES), None)


_REASON_TEXT = {
    "exists": "既にあります",
    "rejected": "今の整理ルールが決まりに合っていません",
    "missing_target": "対象のフォルダがありません",
    "unsafe_entry": "リンクなど、普通のファイルやフォルダではありません",
    "io_error": "読み書きできませんでした",
    "lock_busy": "別の書き込みが進行中です。少し待ってやり直してください。",
}


def _print(report: dict) -> None:
    console = Console(highlight=False)
    if report["reason"]:
        console.print(_REASON_TEXT.get(report["reason"], report["reason"]))
    for item in report["planned"]:
        console.print(f"置く予定: {item['path']}")
    for item in report["placed"]:
        console.print(f"置きました: {item['path']}")
    for item in report["skipped"]:
        console.print(f"置きません: {item['target']}（{_REASON_TEXT.get(item['reason'], item['reason'])}）")


def run_maintenance_init(dir: str, *, targets: tuple[str, ...], dry_run: bool, json_output: bool) -> int:
    project = Path(dir).resolve()
    if not project.is_dir():
        raise ValueError("project_directory_missing")
    chosen = tuple(target for target in TARGETS if not targets or target in targets)
    with RunLog(cwd=project, dog="doberman", run_kind=_STAGE) as log:
        report = plan(project, chosen, log) if dry_run else apply(project, chosen, log)
        reason = failure(report)
        log.write_summary(
            check_type=_STAGE,
            mode="dry_run" if dry_run else "apply",
            placed=len(report["placed"]),
            skipped=len(report["skipped"]),
        )
        if reason is not None:
            log.mark_failed(reason)
        if json_output:
            envelope = event_handlers.envelope("maintenance_initialized", report, level="error" if reason else "info")
            event_handlers.write_jsonl_line(sys.stdout, envelope)
        else:
            _print(report)
    return 1 if reason else 0
