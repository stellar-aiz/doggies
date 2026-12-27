"""案件別 RunLog の保存先。登録の正準パスと実フォルダの世代を区別する。"""

from __future__ import annotations

import hashlib
import re
import shutil
from pathlib import Path

from doggies.paths import doggies_home, is_link
from doggies.services.project_registry import canonical_path


def _prefix(project: Path) -> str:
    canonical = canonical_path(project)
    name = re.sub(r"[^\w.-]", "_", Path(canonical).name)[:32] or "root"
    return f"{name}-{hashlib.sha256(canonical.encode()).hexdigest()[:32]}-"


def _generation(project: Path) -> str:
    """同じパスに別の案件が置かれても以前のログを開かない。更新日時では区別しない。"""
    try:
        info = project.stat()
    except OSError:
        return "absent"
    key = (info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None))
    return hashlib.sha256(str(key).encode()).hexdigest()[:16]


def _check(path: Path) -> None:
    if is_link(path):
        raise OSError(f"実行ログの保存先にリンクがあります: {path}")


def _root(home: Path | None) -> Path:
    root = doggies_home(home)
    for directory in (root, root / "logs", root / "logs/projects"):
        _check(directory)
    return root / "logs/projects"


def project_storage_key(project: Path) -> str:
    """同一端末の同じ案件・同じ世代を指す。保存目的ごとにルートを分ける。"""
    return _prefix(project) + _generation(project)


def project_log_location(project: Path, *, home: Path | None = None) -> Path:
    """作成前にも表示する名前。読み書きの前には project_logs で検査する。"""
    return doggies_home(home) / "logs/projects" / project_storage_key(project)


def project_logs(project: Path, *, home: Path | None = None) -> Path:
    """読み手と書き手が共有するパス。隔離された子には案件分だけを開く。"""
    _root(home)
    target = project_log_location(project, home=home)
    _check(target)
    return target


def ensure_project_logs(project: Path, *, home: Path | None = None) -> Path:
    from doggies.services.confinement import is_confined

    target = project_logs(project, home=home)
    if not is_confined() or not target.is_dir():
        for directory in (target.parents[2], target.parents[1], target.parent, target):
            directory.mkdir(mode=0o700, exist_ok=True)
            _check(directory)
    return target


def remove_project_logs(project: Path) -> None:
    """登録解除では消失・差し替え前の同一パス分も含めて消す。"""
    root = _root(None)
    prefix = _prefix(project)
    try:
        entries = list(root.iterdir())
    except FileNotFoundError:
        return
    for entry in entries:
        if entry.name.startswith(prefix) and re.fullmatch(r"[a-f0-9]{16}|absent", entry.name[len(prefix) :]):
            _check(entry)
            shutil.rmtree(entry)
