"""型の定義の読み方と、Object の値の組の検査（Issue #89 AC-4〜AC-7・AC-12・AC-16・AC-17）。"""

import jsonschema
import pytest

from doggies.domain.common.object_types import (
    ObjectType,
    Rejection,
    bundled_object_types,
    check_object,
    is_empty,
    llm_output_schema,
    parse_object_types,
)
from doggies.utils.object_id import new_id

# 型 → (表示名, Property（名前, 表示名, 値の形, 件数の上限, 字数の上限, 指す先）)
TOPICS = ("topics", "話題", "names", 5, 50, None)
EXPECTED = {
    "minutes": (
        "議事録",
        [
            ("title", "題名", "name", None, 200, None),
            ("date", "日時", "datetime", None, None, None),
            ("participants", "参加者", "names", 100, 100, None),
            TOPICS,
        ],
    ),
    "work": (
        "作業",
        [
            ("date", "日時", "datetime", None, None, None),
            ("report_to", "報告対象", "name", None, 200, None),
            ("previous_work", "前の作業", "id", None, None, "work"),
            ("routine", "使ったルーチン", "id", None, None, "routine"),
            TOPICS,
        ],
    ),
    "data": (
        "データ",
        [("name", "名前", "name", None, 200, None), ("date", "日時", "datetime", None, None, None), TOPICS],
    ),
    "routine": ("ルーチン", [("name", "名前", "name", None, 200, None)]),
}


def _type(name: str) -> ObjectType:
    object_type = bundled_object_types().get(name)
    assert object_type is not None
    return object_type


_ONE_TYPE = """\
memo:
  label: メモ
  tag: TAG.md
  properties:
    - {name: title, label: 題名, type: name, max_chars: 80}
"""


def test_bundled_object_types_are_the_four_types():
    types = bundled_object_types()
    assert [t.name for t in types.types] == list(EXPECTED)
    for object_type in types.types:
        label, properties = EXPECTED[object_type.name]
        assert object_type.label == label
        got = [(p.name, p.label, p.type, p.max_items, p.max_chars, p.target) for p in object_type.properties]
        assert got == properties


def test_every_object_has_an_id_that_is_not_a_property():
    for object_type in bundled_object_types().types:
        assert object_type.property("id") is None
        assert object_type.keys[0] == "id"
        assert bundled_object_types().type_for_id(new_id(object_type.name)) == object_type


def test_topics_is_the_same_definition_in_three_types():
    topics = {_type(name).property("topics") for name in ("minutes", "work", "data")}
    assert len(topics) == 1  # 同じ値の dataclass（名前・表示名・値の形・上限が同じ）
    assert _type("routine").property("topics") is None


def test_good_values_pass():
    types = bundled_object_types()
    values = {
        "id": new_id("work"),
        "date": "2026-12-09T10:30:00+09:00",
        "report_to": "営業本部長",
        "previous_work": new_id("work"),
        "routine": new_id("routine"),
        "topics": ["価格改定", "新規事業"],
    }
    assert check_object(types, "work", values) == ()
    # 空は「不明」。ID のほかは欠けても空でもよい。
    assert check_object(types, "work", {"id": new_id("work"), "report_to": "", "topics": None}) == ()
    for date in ("2026-12-09", "2026-12-09T10:30", "2026-12-09T10:30:00Z", "2026-12-09T10:30:00+09:00"):
        assert check_object(types, "minutes", {"id": new_id("minutes"), "date": date}) == ()


@pytest.mark.parametrize(
    ("values", "reason", "location"),
    [
        ({"summary": "x"}, "unknown_key", "summary"),
        ({"topics": ["a", "b", "c", "d", "e", "f"]}, "too_many", "topics"),
        ({"id": new_id("data")}, "id_type_mismatch", "id"),
        ({"previous_work": new_id("routine")}, "target_type_mismatch", "previous_work"),
        ({"routine": "routine_x"}, "bad_id", "routine"),
        ({"routine": ["a"]}, "bad_id", "routine"),
        ({"topics": ["x" * 51]}, "too_long", "topics.0"),
        ({"topics": ["a\nb"]}, "not_one_line", "topics.0"),
        ({"topics": [" "]}, "blank", "topics.0"),
        ({"topics": "a"}, "not_list", "topics"),
        ({"report_to": ["a"]}, "not_text", "report_to"),
        ({"date": "12/09"}, "not_datetime", "date"),
        ({"date": "20261209"}, "not_datetime", "date"),
        ({"date": "2026-13-01"}, "not_datetime", "date"),
        ({"date": ["2026-12-09"]}, "not_datetime", "date"),
    ],
)
def test_bad_values_are_rejected_by_name(values, reason, location):
    merged = {"id": new_id("work"), **values}
    problems = check_object(bundled_object_types(), "work", merged)
    assert Rejection(reason, location=location) in problems
    for problem in problems:
        assert "x" * 51 not in repr(problem)


def test_missing_id_and_unknown_type():
    types = bundled_object_types()
    assert check_object(types, "work", {}) == (Rejection("missing_id", location="id"),)
    assert check_object(types, "memo", {}) == (Rejection("unknown_type"),)


def test_all_problems_are_reported():
    problems = check_object(bundled_object_types(), "work", {"id": "", "summary": "x", "topics": ["a"] * 6})
    assert {p.reason for p in problems} == {"unknown_key", "missing_id", "too_many"}


def test_unsafe_unknown_key_is_not_echoed():
    problems = check_object(bundled_object_types(), "work", {"id": new_id("work"), "秘密の値": "x"})
    assert problems == (Rejection("unknown_key"),)


def test_is_empty():
    assert all(is_empty(value) for value in (None, "", []))
    assert not any(is_empty(value) for value in ("null", "x", ["a"]))


def test_llm_output_schema_asks_what_the_caller_names():
    work = _type("work")
    schema = llm_output_schema(work, ["topics"])
    assert schema["required"] == ["topics"]
    assert set(schema["properties"]) == {"topics"}
    assert schema["properties"]["topics"]["description"] == "話題"
    jsonschema.validate({"topics": ["価格改定"]}, schema)
    jsonschema.validate({"topics": []}, schema)  # 分からなければ空（不明）
    for bad in ({"topics": ["a"] * 6}, {"topics": [""]}, {}, {"topics": ["a"], "date": "2026-12-09"}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(bad, schema)
    minutes = llm_output_schema(_type("minutes"), ["participants", "topics", "title"])
    assert minutes["required"] == ["participants", "topics", "title"]
    jsonschema.validate({"participants": [], "topics": [], "title": ""}, minutes)


@pytest.mark.parametrize("name", ["date", "previous_work", "id", "nope"])
def test_llm_output_schema_refuses_machine_values_and_unknown_names(name):
    with pytest.raises(ValueError, match=name):
        llm_output_schema(_type("work"), [name])


@pytest.mark.parametrize(
    ("body", "reason", "location"),
    [
        (_ONE_TYPE.replace("label: メモ", "label: メモ\n  color: red"), "schema", "memo.color"),
        (_ONE_TYPE.replace("tag: TAG.md", "tag: folder"), "schema", "memo.tag"),
        (_ONE_TYPE.replace("  tag: TAG.md\n", ""), "schema", None),
        (
            _ONE_TYPE.replace("max_chars: 80}", "max_chars: 80, size: 3}"),
            "schema",
            "memo.properties.0.size",
        ),
        (_ONE_TYPE.replace("max_chars: 80}", "max_chars: 80, writer: machine}"), "schema", None),
        (_ONE_TYPE + "Memo:\n  label: x\n  properties: []\n", "schema", None),
        (_ONE_TYPE + "memo_two:\n  label: x\n  properties: []\n", "schema", None),
        ("base: &a {label: x}\nmemo: *a\n", "yaml_alias", None),
        (_ONE_TYPE.replace("properties:", "properties: &f"), "yaml_alias", None),
        (_ONE_TYPE.replace("label: メモ", "label: メモ\n  label: 別"), "duplicate_key", None),
        (_ONE_TYPE + "memo:\n  label: x\n  properties: []\n", "duplicate_key", None),
        (_ONE_TYPE.replace("type: name", "type: link"), "schema", "memo.properties.0.type"),
        (_ONE_TYPE + "    - {name: tags, label: 話題, type: names}\n", "limit_missing", "memo.properties.1.max_items"),
        (_ONE_TYPE + "    - {name: at, label: x, type: datetime, max_chars: 3}\n", "unexpected_key", None),
        (_ONE_TYPE + "    - {name: up, label: x, type: id}\n", "target_missing", "memo.properties.1.target"),
        (_ONE_TYPE + "    - {name: up, label: x, type: name, max_chars: 3, target: memo}\n", "unexpected_key", None),
        (_ONE_TYPE + "    - {name: up, label: x, type: id, target: nope}\n", "unknown_target", None),
        (_ONE_TYPE + "    - {name: no, label: x, type: datetime}\n", "reserved_name", None),
        (_ONE_TYPE + "    - {name: id, label: x, type: datetime}\n", "reserved_name", None),
        (_ONE_TYPE + "    - {name: path, label: x, type: datetime}\n", "reserved_name", None),
        (_ONE_TYPE + "    - {name: title, label: x, type: datetime}\n", "duplicate_name", None),
        ("memo:\n  label: メモ\n  tag: head\n  properties: []\n", "schema", "memo.properties"),
        ("[]\n", "not_mapping", None),
    ],
)
def test_bad_definitions_are_rejected_whole(body, reason, location):
    result = parse_object_types(body.encode())
    assert isinstance(result, Rejection)
    assert result.reason == reason
    if location is not None:
        assert result.location == location


def test_definition_framing_errors():
    assert parse_object_types(b"\xff") == Rejection("not_utf8")
    assert parse_object_types(b"#" * 40_000) == Rejection("too_large")
    assert parse_object_types(b"memo: [unclosed\n") == Rejection("invalid_yaml")


def test_id_property_may_point_to_a_type_written_later():
    body = (
        "memo:\n  label: メモ\n  tag: TAG.md\n  properties:\n"
        "    - {name: about, label: 論点, type: id, target: issue}\n"
        "issue:\n  label: 論点\n  tag: head\n  properties:\n"
        "    - {name: name, label: 名前, type: name, max_chars: 80}\n"
    )
    result = parse_object_types(body.encode())
    assert not isinstance(result, Rejection)
    memo = result.get("memo")
    assert memo is not None
    assert memo.keys == ("id", "about")
    assert check_object(result, "memo", {"id": new_id("memo"), "about": new_id("issue")}) == ()
    problems = check_object(result, "memo", {"id": new_id("memo"), "about": new_id("memo")})
    assert problems == (Rejection("target_type_mismatch", location="about"),)


def test_tags_and_index_depend_only_on_object_types():
    import ast
    from pathlib import Path

    import doggies.domain.common.index as index
    import doggies.domain.common.tags as tags

    for module, other in ((index, "doggies.domain.common.tags"), (tags, "doggies.domain.common.index")):
        tree = ast.parse(Path(str(module.__file__)).read_text(encoding="utf-8"))
        imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        assert other not in imported
        assert {name for name in imported if name and name.startswith("doggies.domain")} == {
            "doggies.domain.common.object_types"
        }


def test_the_tag_place_is_declared_per_type():
    """Issue #106: タグの置き場は型の定義の ``tag``。議事録はファイルの先頭、ほかは ``TAG.md``。"""
    places = {item.name: item.in_tag_file for item in bundled_object_types().types}
    assert places == {
        "minutes": False,
        "work": True,
        "data": True,
        "routine": True,
    }
