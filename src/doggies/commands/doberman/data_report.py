"""``patrol --target data`` の人向けの表示（``--json`` なし、#3501・Issue #90）。値の決め方は ``data_tags.py``。"""

from __future__ import annotations

from rich.console import Console

from doggies.commands.doberman import bury, tags


def print_result(result: dict, console: Console, errors: Console) -> None:
    """人向けの表示（``--json`` なし）。行わなかった段（``tag``・``bury`` だけの実行で無いキー）は表示しない。"""
    if bury.print_rejected(result, "データ", errors):
        return
    bury.print_result(result, console, errors)
    tags.print_tag(result.get("tag"), result["index"], "データのフォルダ", console, errors)
