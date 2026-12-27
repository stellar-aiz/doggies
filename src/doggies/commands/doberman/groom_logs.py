"""容量の整理で扱う実行ログの列挙、保存条件の照合と削除中の順位の再確認。"""

from __future__ import annotations

import os
import re
import stat
from datetime import datetime
from pathlib import Path

from doggies.commands import pinned_files
from doggies.commands.doberman.groom_rules import LEGACY_LOG, LOCAL_LOG, MIN_AGE, SAFE, TS, stamp_from_name
from doggies.paths import LOGS_DIR, is_reparse_point

KEEP_NEWEST_RUNS = 20
_RUN_NAME = re.compile(rf"({TS})-{SAFE}\Z")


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


def run_state(base: Path, parent: Path, name: str, now: datetime, index: int | None) -> str | None:
    """旧ログは順位を持たない。終了前の実行は走査時・適用時の両方で保護する。"""
    if index is not None and index < KEEP_NEWEST_RUNS:
        return "within_newest"
    stamp = stamp_from_name(name)
    if stamp is None or now - stamp < MIN_AGE:
        return "too_recent"
    try:
        summary_file = base / parent / name / "summary.json"
        if os.path.lexists(summary_file) and not stat.S_ISREG(summary_file.lstat().st_mode):
            return "summary_unreadable"
        summary = pinned_files.read_document(base, parent / name, "summary.json")
    except (OSError, ValueError, RuntimeError):
        return "summary_unreadable"
    if summary and summary.get("status") == "running":
        return "run_active"
    return None


def legacy_linked(project: Path) -> bool:
    return is_reparse_point(project / LOGS_DIR.parent) or is_reparse_point(project / LOGS_DIR)


class RunRanks:
    """規則 4・8 の適用の間だけ、犬ごとの RunLog の一覧を使い回す（Issue #353）。

    一覧を対象ごとに取り直すと、同じ犬の古いログをまとめて消したときに確認の量が件数の 2 乗で増える。
    保持した一覧は「消してよい」と言えるときだけ使う。保持した新しい 20 件が今も有効で、対象がその
    20 件より後ろの実名なら、外で新しいログが増えても対象の順位は下がるだけなので、取り直さずに消せる。
    言えなければ一覧を取り直して従来どおり判定する（残す理由は取り直した一覧で決める）。``listed`` は全件を
    数えた回数で、``groom_applied`` に残す（犬の数より多ければ、外で上位が変わったか残す判定が続いた）。
    """

    def __init__(self, current: tuple[str, str]) -> None:
        self._current = current
        self._runs: dict[Path, list[str]] = {}
        self.listed = 0

    def state(self, base: Path, rule: int, parent: Path, name: str, now: datetime) -> str | None:
        root = base / parent
        if rule == LEGACY_LOG and legacy_linked(base):
            return "linked_entry"
        if is_reparse_point(root):
            return "linked_entry"
        runs = self._runs.get(root)
        if runs is None or not self._still_valid(root, runs, name, rule):
            runs = dog_runs(root, self._current) if root.is_dir() else []
            self.listed += 1
            self._runs[root] = runs
        if name not in runs:
            return "missing"
        return run_state(base, parent, name, now, runs.index(name) if rule == LOCAL_LOG else None)

    @staticmethod
    def _still_valid(root: Path, runs: list[str], name: str, rule: int) -> bool:
        # 大文字小文字を区別しない FS でも実名の完全一致を求める。旧ログは順位の再確認が不要。
        if name not in runs or not _live_run(root / name):
            return False
        return rule == LEGACY_LOG or (
            name not in runs[:KEEP_NEWEST_RUNS] and all(_live_run(root / run) for run in runs[:KEEP_NEWEST_RUNS])
        )
