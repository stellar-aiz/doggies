"""``doberman maintenance-init`` — 前からあるプロジェクトに標準の ``MAINTENANCE.md`` を置く（#9）。

新しい空のプロジェクトには ``commands/project_maintenance.seed`` が 3 対象の初期設定を置くが、``.doggies`` が既にある
プロジェクトには置けない。ここは利用者が起動したときに、ファイルの無い対象にだけ同じ標準（``TEMPLATES``）を置く。
LLM は使わない。

- 対象ごとに ``maintenance.read`` で有無を確かめ、``absent`` の対象にだけ ``TEMPLATES[target]`` の全文を
  ``.doggies/maintenance/{target}/MAINTENANCE.md`` へ置く。既にある（``loaded``）・拒否されている（``rejected``）
  対象には触らず、上書きしない
- 対象フォルダ（``1_Communication/Minutes/``・``2_Data/``・``3_Work/``）が無ければ置かない（``missing_target``）。
  チャットの保存（``maintenance_files._save``）と同じ扱い
- 書き方もチャットの保存と同じ。文脈のロックの下で、置き場を ``pinned_directory(create=True)`` で掴んで ``absent``
  を確かめ直し、``records.replace_file``（一時ファイルから置き換える）で書く。途中で落ちても中身の欠けたファイルを残さない
- ``--dry-run`` は何も書かず、ロックも取らない（RunLog は残す）。置く予定の対象と標準の要約、飛ばす理由を返す
- 結果の行は終了コードによらず必ず出す。``lock_busy``・``io_error``・``unsafe_entry`` が 1 つでもあれば終了コード 1

RunLog（実行の種類 ``maintenance-init``）には対象・理由の名前・相対パス・内容のハッシュだけを残す。
"""

from __future__ import annotations

import errno
import sys
from hashlib import sha256
from pathlib import Path

from rich.console import Console

from doggies.commands.doberman import event_handlers, maintenance, records
from doggies.commands.doberman.chat_lock import SessionBusy, SessionLockError, acquire_context_lock, pinned_directory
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


def _os_reason(exc: OSError) -> str:
    """フォルダを掴めなかった・書けなかった理由の名前（リンクなどは ``unsafe_entry``）。"""
    if isinstance(exc, NotADirectoryError) or exc.errno in (errno.ELOOP, errno.ENOTDIR):
        return "unsafe_entry"
    return "io_error"


def _skip_reason(project: Path, target: str) -> str | None:
    """置けない理由の名前。置けるなら ``None``。書き込みはしない。"""
    loaded = maintenance.read(project, target)
    if loaded.outcome == "loaded":
        return "exists"
    if loaded.outcome == "rejected":
        return "unsafe_entry" if loaded.rejection and loaded.rejection.reason == "unsafe_entry" else "rejected"
    try:
        with pinned_directory(project, maintenance.TARGET_DIRS[target]):
            pass
    except FileNotFoundError:
        return "missing_target"
    except SessionLockError:
        return "unsafe_entry"
    except OSError as exc:
        return _os_reason(exc)
    return None


def _place(project: Path, target: str) -> str:
    """ロックを持った呼び出し側で 1 対象を置く。結果の名前（``placed`` か置けなかった理由）を返す。"""
    if (reason := _skip_reason(project, target)) is not None:
        return reason
    try:
        with pinned_directory(project, config_dir(target), create=True) as (directory, dir_fd):
            # 置き場を掴んだ後に、外部のエディタやチャットの保存が先に置いていないか確かめ直す。
            if (reason := _skip_reason(project, target)) is not None:
                return reason
            records.replace_file(
                directory, dir_fd, rules.FILE_NAME, _template(target), check=maintenance.check_filename
            )
    except SessionLockError:
        return "unsafe_entry"
    except OSError as exc:
        return _os_reason(exc)
    return "placed"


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
    """``--dry-run``。置く予定の対象と標準の要約、飛ばす対象と理由。何も書かない。"""
    planned, skipped = [], []
    for target in targets:
        reason = _skip_reason(project, target)
        path = _relative(target)
        log.event_sync("maintenance_seed_planned", stage=_STAGE, target=target, outcome=reason or "planned", path=path)
        if reason is None:
            planned.append({"target": target, "path": path, **template_summary(target)})
        else:
            skipped.append({"target": target, "reason": reason, "path": path})
    return _report(dry_run=True, planned=planned, skipped=skipped)


def apply(project: Path, targets: tuple[str, ...], log: RunLog) -> dict:
    """ファイルの無い対象にだけ標準を置く。ロックが取れなければ、どの対象も書かずに ``lock_busy``。"""
    placed, skipped = [], []
    try:
        with acquire_context_lock(project):
            for target in targets:
                outcome = _place(project, target)
                if outcome != "placed":
                    skipped.append(_skipped(log, target, outcome))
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
