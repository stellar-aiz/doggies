"""作業フォルダのファイルの一覧から機械で決まる構成（``shape``、#3210・Issue #106）。

作業のタグの読み書きは共有の ``domain/common/tags.py``（``tests/domain/common/test_tags.py``）、整備から見た状態は
``domain/doberman/tag.py`` が確かめる。古い形の ``TAG.md`` の読み書きは Issue #106 で消した。
"""

from __future__ import annotations

from doggies.domain.doberman.work_tag import shape


def test_versions_are_ordered_by_number_and_outputs_fall_back_to_the_version_root():
    entries = [("v9/a.md", 1), ("v10/業務構造.xlsx", 2), ("v10/業務フロー.html", 3), ("v10/src/flow.toml", 4)]
    machine = shape("20261103_1030_業務構造", entries)
    assert machine.versions == ("v9", "v10") and machine.latest == "v10"
    # outputs/ の無い版は、版の直下のファイルを成果物にする（business-structuring の形）
    assert machine.outputs == ("業務フロー.html", "業務構造.xlsx")
    assert machine.created_at == "2026-11-03T10:30:00" and machine.files == 4


def test_old_routine_files_are_ordinary_files_and_files_named_like_versions_are_not_versions():
    """#3380: 直下の指示書と runs/ は特別扱いしない（種類・最新の実行は無い）。"""
    entries = [("INSTRUCTION.md", 1), ("runs/20261110-0900/report.md", 1), ("runs/20261111-0900/log.txt", 1)]
    machine = shape("20250901_週次", entries + [("v2", 1)])
    assert not hasattr(machine, "kind") and not hasattr(machine, "latest_run")
    assert machine.versions == () and machine.created_at == "2025-09-01" and machine.files == 4
    assert shape("名前だけ", []).created_at is None
