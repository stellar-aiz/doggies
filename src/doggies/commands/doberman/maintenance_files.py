"""会話で合意した整理ルールを次の巡回用に保存する。対象の資料そのものは移動しない。

整理ルールを書く手順（対象フォルダを掴む・版を確かめる・置き場を掴んで確かめ直す・一時ファイルから置き換える）は
``target_folder`` と ``write_rule`` の 1 か所だけが持つ。標準のルールを置く ``maintenance_init``（#9）も同じ関数で書き、
拒否の理由の名前は ``refusal`` で揃える。呼び出し側が文脈のロックを持つ。
"""

from __future__ import annotations

import errno
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, nullcontext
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


class Refused(Exception):
    """整理ルールを読めない・書けない。``rejection`` が理由、``path`` が場所（project からの相対）。"""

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
        raise Refused(loaded.rejection, loaded.path)
    path = Path(loaded.path) if loaded.sha256 else config_dir(target) / rules.FILE_NAME
    version = _version(path.as_posix(), loaded.sha256) if loaded.sha256 else "missing"
    if expected is not None and expected != version:
        raise Refused(Rejection("conflict"), path.as_posix(), version=version)
    if isinstance(loaded.rejection, rules.ReservedFolder) and loaded.rejection.draft is not None:
        return path, version, loaded.rejection.draft
    if loaded.rejection:
        raise Refused(loaded.rejection, loaded.path)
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
                raise Refused(Rejection("invalid_target"), "")
            path = (config_dir(target) / rules.FILE_NAME).as_posix()
            if command == "read":
                if any(value is not None for value in (expected, organize, folders, criteria)):
                    raise Refused(Rejection("invalid_params"), path)
                return _read(project, target)
            if command != "save":
                raise Refused(Rejection("invalid_command"), path)
            if not isinstance(expected, str) or not expected or not isinstance(criteria, str):
                raise Refused(Rejection("invalid_params"), path)
            with acquire_context_lock(project):
                return _save(project, log, target, expected, organize, folders, criteria)
        except Refused as exc:
            rejection, path, version = exc.rejection, exc.path, exc.version
        except (SessionLockError, records.JournalError, OSError) as exc:
            rejection, version = refusal(exc), None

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


def refusal(exc: SessionLockError | records.JournalError | OSError) -> Rejection:
    """ロック・フォルダの固定・入出力の失敗を理由の名前にする（``lock_busy``・``unsafe_entry``・``io_error``）。"""
    if isinstance(exc, SessionBusy):
        return Rejection("lock_busy")
    if isinstance(exc, (SessionLockError, records.JournalError)):
        return Rejection("unsafe_entry")
    return Rejection("unsafe_entry" if exc.errno in (errno.ELOOP, errno.ENOTDIR) else "io_error")


@contextmanager
def target_folder(project: Path, target: str) -> Iterator[None]:
    """対象フォルダを掴んだまま書かせる。無ければ ``missing_target``、フォルダでなければ ``unsafe_entry``。"""
    base = maintenance.TARGET_DIRS[target]
    with ExitStack() as stack:
        try:
            stack.enter_context(pinned_directory(project, base))
        except FileNotFoundError as exc:
            raise Refused(Rejection("missing_target"), base.as_posix()) from exc
        except NotADirectoryError as exc:
            raise Refused(Rejection("unsafe_entry"), base.as_posix()) from exc
        yield


def write_rule(project: Path, target: str, expected: str, data: bytes) -> tuple[str, str, bool]:
    """``expected`` の版のときだけ ``data`` を書く。``target_folder`` と文脈のロックの中で呼ぶ。

    版が ``"missing"`` なら新しい置き場に作る。決まりに合わない本文・版の違い（``conflict``）・書けないときは
    ``Refused``。同じ内容なら書かない。（場所, 新しい版, 書いたか）を返す。
    """
    rel, current_version, _ = _snapshot(project, target, expected=expected)
    path = rel.as_posix()
    parsed = rules.parse(data)
    if isinstance(parsed, Rejection):
        raise Refused(parsed, path)
    version = _version(path, parsed.sha256)
    if version == current_version:
        return path, version, False
    with pinned_directory(project, rel.parent, create=current_version == "missing") as (directory, fd):
        # 本文の生成・検証中に外部のエディタが保存した可能性も確認する。
        _snapshot(project, target, expected=expected)
        try:
            records.replace_file(directory, fd, rel.name, data, check=maintenance.check_filename)
        except OSError as exc:
            raise Refused(Rejection("io_error"), path) from exc
    return path, version, True


def check_rule(project: Path, target: str, expected: str) -> str:
    """``write_rule`` が書く前に確かめることだけを確かめる（書かない・ロックも取らない）。場所を返す。"""
    with target_folder(project, target):
        rel, _, _ = _snapshot(project, target, expected=expected)
    return rel.as_posix()


def _save(
    project: Path, log: RunLog, target: str, expected: str, organize: object, folders: object, criteria: str
) -> dict:
    with target_folder(project, target):
        rel, _, _ = _snapshot(project, target, expected=expected)
        data = rules.render(organize, folders, criteria)
        if isinstance(data, Rejection):
            raise Refused(data, rel.as_posix())
        path, version, changed = write_rule(project, target, expected, data)
    log.event_sync(
        "maintenance_rule_saved",
        stage="reframe",
        target=target,
        path=path,
        outcome="written" if changed else "unchanged",
    )
    return {"ok": True, "target": target, "path": path, "version": version, "changed": changed}
