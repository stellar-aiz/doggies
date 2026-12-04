"""``.doggies/index/`` の目次の名前と以前の続きのページ（#11）、1 行を上限に収める列の切り方（``fit``、#3569）。"""

from __future__ import annotations

from doggies.domain.doberman import data_index, minutes_index, work_index
from doggies.domain.doberman.index_page import MAX_LINE_BYTES, NAME, OLD_PAGE, READ_BY_SEARCH, fit

_MARK = "…（略）"


def test_old_page_matches_only_the_old_continued_pages_not_the_index():
    """目次そのもの（``NAME``）と、消すための以前の続きのページ（``OLD_PAGE``）を分ける（#11）。"""
    assert OLD_PAGE.fullmatch(NAME) is None
    for number in (2, 10):
        match = OLD_PAGE.fullmatch(f"ALL_INDEX_{number}.md")
        assert match is not None and int(match[1]) == number
    for name in ("ALL_INDEX_.md", "ALL_INDEX_x.md", "all_index.md", "ALL_INDEX.md.bak", "data_INDEX.md", "INDEX.md"):
        assert OLD_PAGE.fullmatch(name) is None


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
    assert cut == () and line == "- p | お"  # 切れない物は切らない


def test_every_index_is_one_file_with_one_line_limit_and_says_to_search_first():
    """目次は分けず（#11）、1 行の上限は分けていたころの値のまま、どの目次も同じ（#3572）。頭で検索を先に指示する。"""
    assert MAX_LINE_BYTES == 32_000 - 1_024 - 1
    for module in (data_index, minutes_index, work_index):
        head = module._HEAD
        assert "page:" not in head and READ_BY_SEARCH in head and "全文を読まない" in head
        assert module.render([]) == head.encode()
