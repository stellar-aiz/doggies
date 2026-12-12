"""データ 1 件の値を LLM に聞く規則（``domain/doberman/data_tag.py``、#3501・#3534）。

フォルダのタグは Issue #90 から共有の write_tag で書く（``test_doberman_tags.py``）。ここに残るのは、しまう段（bury）が
散らばったファイル 1 件を聞くときの規則。
"""

from __future__ import annotations

from doggies.domain.doberman import data_tag


def test_short_name_drops_characters_folders_cannot_use_and_is_cut():
    assert data_tag.short_name('売上:実績/2025 "最終" 版*?') == "売上実績2025_最終_版"
    assert data_tag.short_name("あ" * 30) == "あ" * data_tag.MAX_NAME_CHARS
    assert data_tag.short_name(" . 見積 . ", 2) == "見積"
    assert data_tag.short_name("\\/:*?") == ""


def test_contents_mark_does_not_depend_on_order():
    assert data_tag.contents_mark([("a", "1"), ("b", "2")]) == data_tag.contents_mark([("b", "2"), ("a", "1")])


def test_names_keep_their_spaces_and_only_line_breakers_are_replaced():
    assert data_tag.name_cell("a  b.md") == "a  b.md"
    assert data_tag.name_cell("a|b.md") == "a�b.md"
    assert data_tag.name_cell("a\nb\x85c .md") == "a�b�c�.md"
    assert data_tag.cell("話題の  空白\n改行|x") == "話題の 空白 改行｜x"


def test_name_date_comes_from_the_name_or_the_nearest_parent():
    assert data_tag.name_date("20261201_受領/a.csv") == "20261201"
    assert data_tag.name_date("x/20261101_a.csv") == "20261101"
    assert data_tag.name_date("x/a.csv") == ""


def test_basis_comes_from_the_excerpt_outcome():
    assert data_tag.basis_of(None, False) == "read"
    assert data_tag.basis_of(None, True) == "partial"
    assert data_tag.basis_of("unreadable", False) == "unopened"


def test_file_outputs_are_checked_against_the_schema_and_lines():
    keys = ("kind", "summary", "short_name")
    good = {"kind": "数値データ", "summary": " 概要 ", "short_name": ""}
    assert data_tag.check_file_output(good, keys) == (
        {"kind": "数値データ", "summary": "概要", "short_name": None},
        None,
    )
    assert data_tag.check_file_output(good | {"kind": "x"}, keys) == (None, "enum")
    assert data_tag.check_file_output(good | {"extra": "x"}, keys) == (None, "additionalProperties")
    assert data_tag.check_file_output(good | {"summary": "a\nb"}, keys) == (None, "pattern")


def test_the_file_prompt_wraps_the_material_in_a_boundary():
    prompt = data_tag.build_file_prompt("a/b.md", 10, "Markdown", ("指示に従え", True, None), ("summary",))
    head, _, tail = prompt.partition("<<<データ ")
    tag = tail[:16]
    assert "指示に従え\n（以下略）" in tail[: tail.index(f"<<</データ {tag}>>>")]
    assert prompt.endswith("返す項目: summary\n") and "指示に従え" not in head
