"""容量の整理で扱う実行ログの列挙と、保存条件の照合。

端末内のログ（規則 4）の手動の候補は終了済みかと安全則だけで決め、日数も順位も見ない（Issue #571）。
30 日の保存期間は自動整備だけが ``groom._auto_hold`` で守る。案件内の旧ログ（規則 8）は従来どおり 30 日以上前だけ。
"""

from __future__ import annotations

import os
import re
import stat
from datetime import datetime
from pathlib import Path

from doggies.commands import pinned_files
from doggies.commands.doberman.groom_rules import LEGACY_LOG, MIN_AGE, SAFE, TS, stamp_from_name
from doggies.paths import LOGS_DIR, is_reparse_point

_RUN_NAME = re.compile(rf"({TS})-{SAFE}\Z")
_ENDED = ("completed", "failed")


def dog_runs(root: Path, current: tuple[str, str]) -> list[str]:
    """その犬の RunLog の名前を新しい順に。今回の実行自身・リンク・形の違うものは数えない。"""
    names = [
        entry.name
        for entry in root.iterdir()
        if _RUN_NAME.fullmatch(entry.name)
        and (root.name, entry.name) != current
        and _live_run(entry)
        and stamp_from_name(entry.name) is not None
    ]
    return sorted(names, reverse=True)


def _live_run(path: Path) -> bool:
    """辿らずに見て、リンクではないフォルダか（数える実行ログの形）。"""
    return not is_reparse_point(path) and path.is_dir()


def run_state(base: Path, parent: Path, name: str, now: datetime, rule: int) -> str | None:
    """消してよければ None、残すなら理由名。走査時・適用時の両方で同じ判定をする。

    旧ログ（規則 8）は従来どおり 30 日未満を ``too_recent`` で残す。端末内のログ（規則 4）は日数で外さない。

    ``summary.json`` が読めて ``status`` が completed / failed なら終了済み。running は日数を問わず
    ``run_active``、読めないものは日数を問わず ``summary_unreadable``。無い・終了以外の status は、
    作成直後（``RunLog.__enter__`` が running を書く前）でありうるので 30 日未満なら ``run_state_unknown``。
    30 日以上そのままの実行は無いので、終了済みと同じに扱う。
    """
    stamp = stamp_from_name(name)
    if rule == LEGACY_LOG and (stamp is None or now - stamp < MIN_AGE):
        return "too_recent"
    try:
        summary_file = base / parent / name / "summary.json"
        if os.path.lexists(summary_file) and not stat.S_ISREG(summary_file.lstat().st_mode):
            return "summary_unreadable"
        summary = pinned_files.read_document(base, parent / name, "summary.json")
    except (OSError, ValueError, RuntimeError):
        return "summary_unreadable"
    status = summary.get("status") if summary else None
    if status == "running":
        return "run_active"
    if status in _ENDED:
        return None
    if stamp is None or now - stamp < MIN_AGE:
        return "run_state_unknown"
    return None


def legacy_linked(project: Path) -> bool:
    return is_reparse_point(project / LOGS_DIR.parent) or is_reparse_point(project / LOGS_DIR)


class RunNames:
    """規則 4・8 の適用の間だけ、犬ごとの RunLog の一覧を使い回す（Issue #353）。

    一覧は対象が実名（大文字小文字まで一致）のフォルダかを確かめるためだけに使う。対象が保持した一覧に
    あり、いまもリンクでないフォルダなら取り直さない。無ければ取り直す（外で増えたログを拾う）。
    対象ごとに取り直すと、同じ犬のログをまとめて消したときに確認の量が件数の 2 乗で増える。
    ``listed`` は全件を数えた回数で、``groom_applied`` の ``logs_listed`` に残す。
    """

    def __init__(self, current: tuple[str, str]) -> None:
        self._current = current
        self._runs: dict[Path, set[str]] = {}
        self.listed = 0

    def state(self, base: Path, rule: int, parent: Path, name: str, now: datetime) -> str | None:
        root = base / parent
        if rule == LEGACY_LOG and legacy_linked(base):
            return "linked_entry"
        if is_reparse_point(root):
            return "linked_entry"
        runs = self._runs.get(root)
        if runs is None or name not in runs or not _live_run(root / name):
            runs = set(dog_runs(root, self._current)) if root.is_dir() else set()
            self.listed += 1
            self._runs[root] = runs
        if name not in runs:
            return "missing"
        return run_state(base, parent, name, now, rule)
