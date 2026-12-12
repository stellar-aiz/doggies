"""``.doggies/index/`` の 4 つの目次の頭・並び・照合（Issue #90）。行の形は共有の ``domain/common/index.py``。"""

from __future__ import annotations

import json

from doggies.domain.common.index import index_path, index_rows
from doggies.domain.common.object_types import bundled_object_types
from doggies.domain.doberman import index_page
from doggies.domain.doberman.index_page import (
    READ_BY_SEARCH,
    Row,
    broken_links,
    duplicates,
    is_generated,
    lines,
    previous_places,
    render,
)
from doggies.utils.object_id import new_id

_TYPES = bundled_object_types()
_FOUND = _TYPES.get("work")
assert _FOUND is not None
_WORK = _FOUND
_IDS = [new_id("work") for _ in range(4)]


def test_rows_are_json_lines_newest_first_with_undated_last_and_no_latest_mark():
    rows = [
        Row("3_Work/20261201_a/", {"id": _IDS[0], "date": "2026-12-01", "topics": ["価格", "需要"]}),
        Row("3_Work/z/", {"id": _IDS[2], "date": "", "topics": []}),
        Row("3_Work/20261202_b/", {"id": _IDS[1], "date": "2026-12-02", "previous_work": _IDS[0], "topics": ["価格"]}),
        Row("3_Work/y/", {"id": _IDS[3]}),
    ]
    found = [line for _, line in lines(_WORK, rows)]
    assert found == [
        f'- {{"id": "{_IDS[1]}", "path": "3_Work/20261202_b", "date": "2026-12-02", "previous_work": "{_IDS[0]}", '
        '"topics": ["価格"]}',
        f'- {{"id": "{_IDS[0]}", "path": "3_Work/20261201_a", "date": "2026-12-01", "topics": ["価格", "需要"]}}',
        f'- {{"id": "{_IDS[3]}", "path": "3_Work/y"}}',
        f'- {{"id": "{_IDS[2]}", "path": "3_Work/z"}}',
    ]
    assert all("latest" not in line for line in found)


def test_a_rendered_index_reads_back_with_the_shared_reader_and_only_generated_ones_count():
    rows = [Row("3_Work/a/", {"id": _IDS[0], "date": "2026-12-01", "topics": ["x", "y"]})]
    text = render(_WORK, rows, index_page.PAGES["work"].title, index_page.PAGES["work"].intro).decode()
    assert is_generated(text)
    assert index_rows(text, _TYPES, "work") == ([("3_Work/a", rows[0].values)], 0)
    assert previous_places(text, _TYPES, "work") == {_IDS[0]: ["3_Work/a"]}
    assert previous_places(text.replace("generated_by: doggies doberman", "generated_by: me"), _TYPES, "work") == {}


def test_an_old_generated_index_has_no_previous_places():
    """縦棒で区切る以前の行は共有の読み方で行と見なされない（作り直すと新しい行の形になる）。"""
    old = f"---\ngenerated_by: doggies doberman\n---\n\n- 3_Work/a/ | id: {_IDS[0]} | topics: x\n"
    assert previous_places(old, _TYPES, "work") == {}


def test_a_copy_gets_a_new_id_only_when_the_last_index_had_one_place():
    rows = [Row("3_Work/a/", {"id": _IDS[0]}), Row("3_Work/b/", {"id": _IDS[0]})]
    assert duplicates(rows, {_IDS[0]: ["3_Work/a"]}) == ({"3_Work/b/": _IDS[0]}, [])
    assert duplicates(rows, {}) == ({}, [(_IDS[0], ["3_Work/a/", "3_Work/b/"])])
    assert duplicates(rows, {_IDS[0]: ["3_Work/a", "3_Work/c"]}) == ({}, [(_IDS[0], ["3_Work/a/", "3_Work/b/"])])
    assert duplicates(rows, {_IDS[0]: ["3_Work/c"]}) == ({}, [(_IDS[0], ["3_Work/a/", "3_Work/b/"])])


def test_links_are_checked_against_the_index_of_the_type_they_point_to():
    routine = new_id("routine")
    rows = [
        Row("a/", {"id": _IDS[0], "previous_work": _IDS[3]}),
        Row("b/", {"id": _IDS[1], "previous_work": _IDS[0], "routine": routine}),
    ]
    assert broken_links(_WORK, rows, {"work": {_IDS[0], _IDS[1]}}) == [("a/", "previous_work", _IDS[3])]
    both = {"work": {_IDS[0], _IDS[1]}, "routine": set()}
    assert broken_links(_WORK, rows, both) == [("a/", "previous_work", _IDS[3]), ("b/", "routine", routine)]


def test_every_index_is_one_file_in_the_shared_place_and_says_to_search_first():
    """目次は型ごとに 1 ファイル（#11）で、置き場は共有の ``index_path``。

    頭で検索を先に指示し、キーを型の定義から書く。
    """
    assert set(index_page.PAGES) == {"minutes", "work", "data", "routine"}
    for name, head in index_page.PAGES.items():
        object_type = _TYPES.get(name)
        assert object_type is not None
        assert index_page.page_path(name) == index_path(object_type) == f".doggies/index/{name}/{index_page.NAME}"
        page = render(object_type, [], head.title, head.intro).decode()
        assert "page:" not in page and READ_BY_SEARCH in page and "全文を読まない" in page
        assert "id（ID）・path（場所）" in page and "latest" not in page
        assert all(f"{item.name}（{item.label}）" in page for item in object_type.properties)


def test_a_row_reads_back_as_json():
    row = Row("2_Data/x/", {"id": new_id("data"), "name": "a | b", "topics": ["改 行"]})
    data_type = _TYPES.get("data")
    assert data_type is not None
    [(_, line)] = lines(data_type, [row])
    assert " " not in line and json.loads(line.removeprefix("- "))["name"] == "a | b"
