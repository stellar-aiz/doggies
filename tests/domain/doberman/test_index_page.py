"""``.doggies/index/`` の目次の行の形（Issue #90）と、1 行を上限に収める列の切り方（``fit``、#3569）。"""

from __future__ import annotations

from doggies.domain.common.tags import generic_declaration
from doggies.domain.doberman import data_index, minutes_index, work_index
from doggies.domain.doberman.index_page import (
    MAX_LINE_BYTES,
    READ_BY_SEARCH,
    Row,
    broken_links,
    duplicates,
    fit,
    index_lines,
    is_generated,
    parse,
    render,
    split_list,
)

_MARK = "…（略）"
_FOUND = generic_declaration().type("work")
assert _FOUND is not None
_WORK = _FOUND
assert _WORK is not None


def _id(n: int, prefix: str = "work") -> str:
    return f"{prefix}_{n:026d}"


def test_fit_keeps_a_short_line_as_it_is():
    line, cut = fit(["- a", "id: x"], [("title", "t"), ("topics", "y")], 100, _MARK)
    assert line == "- a | id: x | title: t | topics: y" and cut == ()


def test_fit_cuts_the_longest_column_first_and_never_the_fixed_ones():
    columns = [("title", "短い"), ("long", "あ" * 100), ("mid", "い" * 40)]
    line, cut = fit(["- 場所", "id: x"], columns, 200, _MARK)
    assert cut == ("long",) and len(line.encode()) <= 200
    assert line.startswith("- 場所 | id: x | title: 短い | long: あ") and _MARK + " | mid: " + "い" * 40 in line
    line, cut = fit(["- p"], [("s", "お")], 3, _MARK)
    assert cut == () and line == "- p | s: お"  # 切れない物は切らない


def test_rows_follow_the_declaration_order_and_skip_empty_columns():
    rows = [
        Row("3_Work/20261201_a/", {"id": _id(1), "date": "2026-12-01", "topics": ["価格", "需要"]}),
        Row("3_Work/20261202_b/", {"id": _id(2), "date": "2026-12-02", "previous_work": _id(1), "topics": ["価格"]}),
        Row("3_Work/x/", {"id": _id(3), "date": "", "topics": []}),
    ]
    lines = [line for _, line, _ in index_lines(_WORK, rows)]
    assert lines == [
        f"- 3_Work/20261202_b/ | id: {_id(2)} | date: 2026-12-02 | previous_work: {_id(1)}"
        " | topics: 価格 | latest: 価格",
        f"- 3_Work/20261201_a/ | id: {_id(1)} | date: 2026-12-01 | topics: 価格 / 需要 | latest: 需要",
        f"- 3_Work/x/ | id: {_id(3)}",
    ]


def test_the_latest_tie_is_broken_by_id_then_location():
    rows = [
        Row("b/", {"id": _id(1), "date": "2026-12-01", "topics": ["t"]}),
        Row("a/", {"id": _id(2), "date": "2026-12-01", "topics": ["t"]}),
    ]
    marked = [row.location for row, line, _ in index_lines(_WORK, rows) if line.endswith("| latest: t")]
    assert marked == ["a/"]


def test_a_rendered_index_reads_back_and_only_generated_ones_are_read():
    rows = [Row("3_Work/a/", {"id": _id(1), "date": "2026-12-01", "topics": ["x", "y"]})]
    text = render(_WORK, rows, work_index.TITLE, work_index.INTRO).decode()
    assert is_generated(text)
    [(place, tag_id, columns)] = parse(text)
    assert (place, tag_id, split_list(columns["topics"])) == ("3_Work/a/", _id(1), ["x", "y"])
    assert parse(text.replace("generated_by: doggies doberman", "generated_by: me")) == []


def test_a_copy_gets_a_new_id_only_when_the_last_index_had_one_place():
    rows = [Row("a/", {"id": _id(1)}), Row("b/", {"id": _id(1)})]
    assert duplicates(rows, {_id(1): ["a/"]}) == ({"b/": _id(1)}, [])
    assert duplicates(rows, {}) == ({}, [(_id(1), ["a/", "b/"])])
    assert duplicates(rows, {_id(1): ["a/", "c/"]}) == ({}, [(_id(1), ["a/", "b/"])])
    assert duplicates(rows, {_id(1): ["c/"]}) == ({}, [(_id(1), ["a/", "b/"])])


def test_only_links_to_the_same_type_are_checked():
    rows = [
        Row("a/", {"id": _id(1), "previous_work": _id(9)}),
        Row("b/", {"id": _id(2), "previous_work": _id(1), "routine": _id(8, "routine")}),
    ]
    assert broken_links(_WORK, rows, {_id(1), _id(2)}) == [("a/", "previous_work", _id(9))]


def test_every_index_is_one_file_with_one_line_limit_and_says_to_search_first():
    """目次は分けず（#11）、1 行の上限はどの目次も同じ（#3572）。頭で検索を先に指示する。"""
    assert MAX_LINE_BYTES == 32_000 - 1_024 - 1
    for module in (data_index, minutes_index, work_index):
        tag_type = generic_declaration().type(module.TYPE)
        assert tag_type is not None
        page = render(tag_type, [], module.TITLE, module.INTRO).decode()
        assert "page:" not in page and READ_BY_SEARCH in page and "全文を読まない" in page
        assert "id（" in page and "latest（" in page
