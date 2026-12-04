"""``.doggies/index/`` の一覧のページの名前（#3493）と、1 行を 1 枚に収める列の切り方（``fit``、#3569）・ページ分け。"""

from __future__ import annotations

from doggies.domain.doberman import data_index, minutes_index, work_index
from doggies.domain.doberman.index_page import HEAD_ROOM, MAX_PAGE_BYTES, PAGE, fit, line_limit, page_name, paginate

_MARK = "…（略）"


def test_page_matches_exactly_the_names_page_name_makes():
    for number in (1, 2, 10):
        match = PAGE.fullmatch(page_name(number))
        assert match is not None and int(match[1] or 1) == number
    for name in ("ALL_INDEX_.md", "ALL_INDEX_x.md", "all_index.md", "ALL_INDEX.md.bak", "data_INDEX.md", "INDEX.md"):
        assert PAGE.fullmatch(name) is None


def test_fit_keeps_a_short_line_as_it_is():
    line, cut = fit(["- a", "2026-11-29"], [("題", "", "x"), ("概要", "概要: ", "y")], 100, _MARK)
    assert line == "- a | 2026-11-29 | x | 概要: y" and cut == ()


def test_fit_cuts_the_longest_column_first_and_never_the_fixed_ones():
    columns = [("題", "", "短い"), ("長", "長: ", "あ" * 100), ("中", "中: ", "い" * 40)]
    line, cut = fit(["- 場所", "日時"], columns, 200, _MARK)
    assert cut == ("長",) and len(line.encode()) <= 200
    assert line.startswith("- 場所 | 日時 | 短い | 長: あ") and _MARK + " | 中: " + "い" * 40 in line


def test_fit_cuts_the_first_named_column_before_longer_ones_and_skips_values_shorter_than_the_mark():
    columns = [("題", "", "う" * 300), ("議題", "議題: ", "え" * 60), ("小", "小: ", "お")]
    line, cut = fit(["- p"], columns, 400, _MARK, first=("議題",))
    assert cut[0] == "議題" and len(line.encode()) <= 400 and line.endswith(" | 小: お")
    line, cut = fit(["- p"], [("小", "", "お")], 3, _MARK)
    assert cut == () and line == "- p | お"  # 切れない物は切らない（ページの側で 1 行だけのページになる）


def test_every_index_uses_one_line_limit_that_leaves_room_for_the_longest_continued_head():
    """1 行の上限は続きのページの頭の上限を引いた大きさで、どの目次も同じ（#3572）。"""
    assert line_limit() == MAX_PAGE_BYTES - HEAD_ROOM - 1
    for module in (data_index, minutes_index, work_index):
        assert len(module._head(99_999).encode()) <= HEAD_ROOM


def test_a_line_that_does_not_fit_under_a_long_first_head_moves_to_the_next_page():
    def head(number: int) -> bytes:
        return b"H" * (60 if number == 1 else 10)

    assert paginate(head, ["a" * 49], limit=100) == [b"H" * 60, b"H" * 10 + b"a" * 49 + b"\n"]
    # 続きのページにも入らない行は送らず、その行だけのページにする（頭だけのページを作らない）
    assert paginate(head, ["a" * 120], limit=100) == [b"H" * 60 + b"a" * 120 + b"\n"]
    assert paginate(lambda _n: b"H" * 10, ["a" * 120], limit=100) == [b"H" * 10 + b"a" * 120 + b"\n"]
