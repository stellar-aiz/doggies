"""会話で合意した整理ルールを次の巡回用に保存する。対象の資料そのものは移動しない。"""

from __future__ import annotations

import errno
from contextlib import ExitStack, nullcontext
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from doggies.commands.doberman import maintenance, records
from doggies.commands.doberman.chat_lock import SessionBusy, SessionLockError, acquire_context_lock, pinned_directory
from doggies.commands.project_maintenance import config_dir
from doggies.domain.doberman import maintenance as rules
from doggies.domain.doberman.definition import Rejection
from doggies.services.runlog import RunLog, current_runlog

_MESSAGES = {
    "invalid_target": "対象には minutes・data・work のどれかを指定してください。",
    "invalid_command": "read または save を指定してください。",
    "invalid_params": "read は対象だけを、save は読取時の版と合意した整理ルール全体を指定してください。",
    "missing_target": "対象のフォルダが存在しないため、設定を作成できません。",
    "conflict": "読取後に設定が変わりました。最新のルールを読み直し、変更案を改めて確認してください。",
    "lock_busy": "別の書き込みが進行中です。少し待ってやり直してください。",
    "io_error": "設定のフォルダかファイルを読み書きできませんでした。",
}


class _Refused(Exception):
    def __init__(self, rejection: Rejection, path: str, *, version: str | None = None):
        super().__init__(rejection.reason)
        self.rejection, self.path, self.version = rejection, path, version


def _version(path: str, digest: str) -> str:
    # 同じ内容でも、保存先が変わったら改めて合意を取る。
    return sha256((path + "\0" + digest).encode()).hexdigest()


def _snapshot(
    project: Path, target: str, *, expected: str | None = None
) -> tuple[Path, str, rules.Maintenance | rules.MaintenanceDraft | None]:
    loaded = maintenance.read(project, target)
    # 名前や置き場を確定できない場合は conflict より具体的な拒否理由を返す。
    if loaded.rejection and loaded.sha256 is None:
        raise _Refused(loaded.rejection, loaded.path)
    path = Path(loaded.path) if loaded.sha256 else config_dir(target) / rules.FILE_NAME
    version = _version(path.as_posix(), loaded.sha256) if loaded.sha256 else "missing"
    if expected is not None and expected != version:
        raise _Refused(Rejection("conflict"), path.as_posix(), version=version)
    if isinstance(loaded.rejection, rules.ReservedFolder) and loaded.rejection.draft is not None:
        return path, version, loaded.rejection.draft
    if loaded.rejection:
        raise _Refused(loaded.rejection, loaded.path)
    return path, version, loaded.maintenance


def _read(project: Path, target: str) -> dict:
    rel, version, rule = _snapshot(project, target)
    values = {
        "organize": rule.organize if rule else None,
        "folders": [asdict(folder) for folder in rule.folders] if rule else [],
        "criteria": rule.criteria if rule else "",
    }
    result = {"ok": True, "target": target, "path": rel.as_posix(), "version": version, "values": values}
    if isinstance(rule, rules.MaintenanceDraft):
        result["reserved_folder_names"] = list(rule.reserved_names)
    return result


def operate(
    project: Path,
    *,
    command: str,
    target: str,
    expected: str | None = None,
    organize: object = None,
    folders: object = None,
    criteria: str | None = None,
) -> dict:
    """read は場所・版・値を返し、save はその版の設定だけを置き換える。"""
    current = current_runlog()
    with nullcontext(current) if current else RunLog(cwd=project, dog="doberman", run_kind="context-operation") as log:
        path = ""
        try:
            if not isinstance(target, str) or target not in maintenance.TARGET_DIRS:
                raise _Refused(Rejection("invalid_target"), "")
            path = (config_dir(target) / rules.FILE_NAME).as_posix()
            if command == "read":
                if any(value is not None for value in (expected, organize, folders, criteria)):
                    raise _Refused(Rejection("invalid_params"), path)
                return _read(project, target)
            if command != "save":
                raise _Refused(Rejection("invalid_command"), path)
            if not isinstance(expected, str) or not expected or not isinstance(criteria, str):
                raise _Refused(Rejection("invalid_params"), path)
            with acquire_context_lock(project):
                return _save(project, log, target, expected, organize, folders, criteria)
        except _Refused as exc:
            rejection, path, version = exc.rejection, exc.path, exc.version
        except SessionBusy:
            rejection, version = Rejection("lock_busy"), None
        except (SessionLockError, records.JournalError):
            rejection, version = Rejection("unsafe_entry"), None
        except OSError as exc:
            unsafe = exc.errno in (errno.ELOOP, errno.ENOTDIR)
            rejection, version = Rejection("unsafe_entry" if unsafe else "io_error"), None

        target_label = target if isinstance(target, str) and target in maintenance.TARGET_DIRS else None
        log.event_sync(
            "maintenance_rule_rejected",
            stage="reframe",
            target=target_label,
            reason=rejection.reason,
            path=path,
            location=rejection.location if rejection.reason == "duplicate_location" else None,
        )
        return {
            "ok": False,
            "target": target_label,
            "path": path,
            "reason": rejection.reason,
            "location": rejection.location or ("criteria" if rejection.reason == "criteria_too_large" else path),
            "message": _MESSAGES.get(rejection.reason) or rules.describe(rejection),
            **({"version": version} if version else {}),
        }


def _save(
    project: Path, log: RunLog, target: str, expected: str, organize: object, folders: object, criteria: str
) -> dict:
    base = maintenance.TARGET_DIRS[target]
    with ExitStack() as stack:
        try:
            stack.enter_context(pinned_directory(project, base))
        except FileNotFoundError as exc:
            raise _Refused(Rejection("missing_target"), base.as_posix()) from exc
        except NotADirectoryError as exc:
            raise _Refused(Rejection("unsafe_entry"), base.as_posix()) from exc
        return _save_at_target(project, log, target, expected, organize, folders, criteria)


def _save_at_target(
    project: Path, log: RunLog, target: str, expected: str, organize: object, folders: object, criteria: str
) -> dict:
    rel, current_version, _ = _snapshot(project, target, expected=expected)
    path = rel.as_posix()
    data = rules.render(organize, folders, criteria)
    if isinstance(data, Rejection):
        raise _Refused(data, path)
    parsed = rules.parse(data)
    if isinstance(parsed, Rejection):
        raise _Refused(parsed, path)
    version = _version(path, parsed.sha256)
    changed = version != current_version
    if changed:
        with pinned_directory(project, rel.parent, create=current_version == "missing") as (directory, fd):
            # 本文の生成・検証中に外部のエディタが保存した可能性も確認する。
            _snapshot(project, target, expected=expected)
            try:
                records.replace_file(directory, fd, rel.name, data, check=maintenance.check_filename)
            except OSError as exc:
                raise _Refused(Rejection("io_error"), path) from exc
    log.event_sync(
        "maintenance_rule_saved",
        stage="reframe",
        target=target,
        path=path,
        outcome="written" if changed else "unchanged",
    )
    return {"ok": True, "target": target, "path": path, "version": version, "changed": changed}
