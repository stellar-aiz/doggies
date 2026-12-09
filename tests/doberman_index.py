"""Doberman の目次（``.doggies/index/{型}/ALL_INDEX.md``）をテストで読む部品（Issue #90）。

行の形の正本は共有の ``domain/common/index.py``。テストは同じ ``index_rows`` で読み、
形の合わない行が無いことも確かめる。
"""

from __future__ import annotations

from pathlib import Path

from doggies.domain.common.index import index_rows
from doggies.domain.common.object_types import bundled_object_types


def rows(project: Path, type_name: str) -> list[tuple[str, dict]]:
    """目次の行を ``(path, values)`` の並びで。目次の形の合わない行があれば失敗にする。"""
    text = (project / ".doggies/index" / type_name / "ALL_INDEX.md").read_text(encoding="utf-8")
    found, skipped = index_rows(text, bundled_object_types(), type_name)
    assert skipped == 0, text
    return found


def paths(project: Path, type_name: str) -> list[str]:
    """目次の行の場所（並びの順）。"""
    return [path for path, _ in rows(project, type_name)]


def row(project: Path, type_name: str, path: str) -> dict:
    """場所 ``path`` の行の値（``id`` と Property）。"""
    (found,) = [values for place, values in rows(project, type_name) if place == path]
    return found
