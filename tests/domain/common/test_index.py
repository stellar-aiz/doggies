"""目次（型ごとの ``ALL_INDEX.md``）の置き場と 1 行の形（Issue #89 AC-15）。"""

import pytest

from doggies.domain.common.index import INDEX_NAME, index_line, index_path, index_rows, parse_index_line
from doggies.domain.common.object_types import ObjectType, bundled_object_types
from doggies.utils.object_id import new_id

T = bundled_object_types()
WORK_ID = new_id("work")


def _type(name: str) -> ObjectType:
    object_type = T.get(name)
    assert object_type is not None
    return object_type


def _sample(type_name: str) -> dict:
    values = {
        "id": new_id(type_name),
        "title": "定例: 第 3 回 | 臨時",
        "name": "売上 / 月次",
        "date": "2026-12-09T10:30",
        "report_to": "営業本部長",
        "participants": ["山田", "佐藤"],
        "topics": ["価格改定", "物流 / 倉庫", '"引用"'],
        "previous_work": new_id("work"),
        "routine": new_id("routine"),
    }
    return {key: value for key, value in values.items() if key in _type(type_name).keys}


def test_every_type_has_its_own_index():
    assert INDEX_NAME == "ALL_INDEX.md"
    assert [index_path(item) for item in T.types] == [
        ".doggies/index/minutes/ALL_INDEX.md",
        ".doggies/index/work/ALL_INDEX.md",
        ".doggies/index/data/ALL_INDEX.md",
        ".doggies/index/routine/ALL_INDEX.md",
    ]


@pytest.mark.parametrize("type_name", ["minutes", "work", "data", "routine"])
def test_index_line_round_trips(type_name):
    object_type = _type(type_name)
    values = _sample(type_name)
    path = f"3_Work/20261209_1030_{type_name} | 場所"
    line = index_line(object_type, path, values)
    assert "\n" not in line
    assert line.startswith(f'- {{"id": "{values["id"]}", "path": "{path}"')
    parsed = parse_index_line(line)
    assert parsed == (path, values)
    assert parsed is not None
    assert index_line(object_type, *parsed) == line  # 行 → 値 → 行


def test_index_line_keeps_definition_order_and_skips_empty_values():
    work = _type("work")
    values = {"topics": ["a"], "report_to": "", "id": WORK_ID, "date": "2026-12-09"}
    line = index_line(work, "3_Work/x", values)
    assert line == f'- {{"id": "{WORK_ID}", "path": "3_Work/x", "date": "2026-12-09", "topics": ["a"]}}'


def test_index_line_escapes_characters_that_break_a_line():
    data = _type("data")
    values = {"id": new_id("data"), "name": "a b\x85c\x7fd\ne"}
    line = index_line(data, "2_Data/x", values)
    assert not any(char in line for char in " \x85\x7f\n")
    assert len(line.splitlines()) == 1
    assert parse_index_line(line) == ("2_Data/x", values)


@pytest.mark.parametrize(
    "values",
    [{"name": "x"}, {"id": new_id("work")}, {"id": new_id("data"), "summary": "x"}],
)
def test_index_line_refuses_bad_values(values):
    with pytest.raises(ValueError):
        index_line(_type("data"), "2_Data/x", values)
    with pytest.raises(ValueError):
        index_line(_type("data"), "", {"id": new_id("data")})


@pytest.mark.parametrize(
    "line",
    [
        '  - {"id": "x", "path": "p"}',
        '- {"path": "p", "id": "x"}',
        "- [1]",
        "- {broken",
        '- {"id": 1, "path": "p"}',
        '- {"id": "x", "path": ""}',
        "- 3_Work/20261209_1030_x/ | 概要: 古い形の行",
    ],
)
def test_parse_index_line_refuses_other_shapes(line):
    assert parse_index_line(line) is None


def test_index_rows_reads_the_rows_of_one_type_and_counts_what_it_skipped():
    work = _type("work")
    first, second = _sample("work"), _sample("work")
    text = "\n".join(
        [
            "---",
            "generated_by: doggies doberman",
            "---",
            "# 作業の目次",
            "",
            index_line(work, "3_Work/20261209_1030_価格調査", first),
            "- 3_Work/20261101_0900_古い/ | 概要: 古い形の行",  # 行ではない（数えない）
            "- {broken",  # 行の形でない
            f'- {{"id": "{new_id("data")}", "path": "2_Data/x"}}',  # ほかの型の ID
            f'- {{"id": "{WORK_ID}", "path": "3_Work/y", "topics": "a"}}',  # 値が型の定義に合わない
            index_line(work, "3_Work/20261208_0900_前の作業", second),
            "",
        ]
    )
    rows, skipped = index_rows(text, T, "work")
    assert rows == [("3_Work/20261209_1030_価格調査", first), ("3_Work/20261208_0900_前の作業", second)]
    assert skipped == 3
    assert index_rows("", T, "work") == ([], 0)


def test_one_grep_finds_the_id_the_place_and_the_values():
    work = _type("work")
    values = _sample("work")
    lines = [index_line(work, "3_Work/20261208_0900_前の作業", values), index_line(work, "3_Work/z", _sample("work"))]
    hit = [line for line in lines if values["id"] in line]
    assert len(hit) == 1
    assert "3_Work/20261208_0900_前の作業" in hit[0] and "価格改定" in hit[0]
