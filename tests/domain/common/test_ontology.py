"""Ontology（Object Type・Property・Link Type の宣言）の読み方と検査（Issue #89 AC-4〜AC-7・AC-12〜AC-14）。"""

import jsonschema
import pytest

from doggies.domain.common.ontology import (
    ObjectType,
    Rejection,
    bundled_ontology,
    check_properties,
    index_properties,
    llm_output_schema,
    llm_properties,
    parse_ontology,
)
from doggies.utils.object_id import new_id

# Object Type → (主キーの接頭辞, Property（名前, 値の形, 書き手, 件数の上限, 字数の上限）, Link（名前, 指す先, 書き手）)
TOPICS = ("topics", "names", "maker_or_maintenance", 5, 50)
EXPECTED = {
    "minutes": (
        "minutes",
        [
            ("title", "name", "machine", None, 200),
            ("date", "datetime", "machine", None, None),
            ("participants", "names", "maker_or_maintenance", 100, 100),
            TOPICS,
        ],
        [],
    ),
    "work": (
        "work",
        [("date", "datetime", "machine", None, None), ("report_to", "name", "user", None, 200), TOPICS],
        [("previous_work", "work", "machine"), ("routine", "routine", "machine")],
    ),
    "data": (
        "data",
        [("name", "name", "machine", None, 200), ("date", "datetime", "machine", None, None), TOPICS],
        [],
    ),
    "routine": ("routine", [("name", "name", "maker", None, 200)], []),
}


def _type(name: str) -> ObjectType:
    object_type = bundled_ontology().object_type(name)
    assert object_type is not None
    return object_type


def _doc(body: str) -> bytes:
    return f"---\n{body}---\n".encode()


_ONE_TYPE = """\
object_types:
  - name: memo
    label: メモ
    prefix: memo
    properties:
      - {name: title, label: 題名, type: name, writer: maker, max_chars: 80}
"""


def test_bundled_ontology_has_the_four_object_types():
    ontology = bundled_ontology()
    assert [t.name for t in ontology.object_types] == list(EXPECTED)
    for object_type in ontology.object_types:
        prefix, properties, links = EXPECTED[object_type.name]
        assert object_type.prefix == prefix
        got = [(p.name, p.type, p.writer, p.max_items, p.max_chars) for p in object_type.properties]
        assert got == properties
        assert [(link.name, link.target, link.writer) for link in object_type.links] == links
        assert all(p.label for p in object_type.properties)
        assert all(link.label for link in object_type.links)


def test_id_is_the_primary_key_not_a_property():
    for object_type in bundled_ontology().object_types:
        assert object_type.property("id") is None
        assert object_type.keys[0] == "id"
    assert _type("work").keys == ("id", "date", "report_to", "topics", "previous_work", "routine")


def test_topics_is_one_definition_shared_by_three_types():
    ontology = bundled_ontology()
    assert [p.name for p in ontology.shared_properties] == ["topics"]
    shared = ontology.shared_properties[0]
    for name in ("minutes", "work", "data"):
        assert _type(name).property("topics") is shared
    assert _type("routine").property("topics") is None


def test_good_values_pass():
    ontology = bundled_ontology()
    values = {
        "id": new_id("work"),
        "date": "2026-12-09T10:30:00+09:00",
        "report_to": "営業本部長",
        "previous_work": new_id("work"),
        "routine": new_id("routine"),
        "topics": ["価格改定", "新規事業"],
    }
    assert check_properties(ontology, "work", values) == ()
    # 空は「不明」。ID のほかは欠けても空でもよい。
    assert check_properties(ontology, "work", {"id": new_id("work"), "report_to": "", "topics": None}) == ()
    for date in ("2026-12-09", "2026-12-09T10:30", "2026-12-09T10:30:00Z", "2026-12-09T10:30:00+09:00"):
        assert check_properties(ontology, "minutes", {"id": new_id("minutes"), "date": date}) == ()


@pytest.mark.parametrize(
    ("values", "reason", "location"),
    [
        ({"summary": "x"}, "unknown_key", "summary"),
        ({"topics": ["a", "b", "c", "d", "e", "f"]}, "too_many", "topics"),
        ({"id": new_id("data")}, "id_type_mismatch", "id"),
        ({"previous_work": new_id("routine")}, "link_type_mismatch", "previous_work"),
        ({"topics": ["x" * 51]}, "too_long", "topics.0"),
        ({"topics": ["a\nb"]}, "not_one_line", "topics.0"),
        ({"topics": [" "]}, "blank", "topics.0"),
        ({"topics": "a"}, "not_list", "topics"),
        ({"report_to": ["a"]}, "not_text", "report_to"),
        ({"date": "12/09"}, "not_datetime", "date"),
        ({"date": "20261209"}, "not_datetime", "date"),
        ({"date": "2026-13-01"}, "not_datetime", "date"),
        ({"date": ["2026-12-09"]}, "not_datetime", "date"),
        ({"routine": "routine_x"}, "bad_id", "routine"),
        ({"routine": ["a"]}, "bad_id", "routine"),
    ],
)
def test_bad_values_are_rejected_by_name(values, reason, location):
    merged = {"id": new_id("work"), **values}
    problems = check_properties(bundled_ontology(), "work", merged)
    assert Rejection(reason, location=location) in problems
    for problem in problems:
        assert "x" * 51 not in repr(problem)


def test_missing_id_and_unknown_type():
    ontology = bundled_ontology()
    assert check_properties(ontology, "work", {}) == (Rejection("missing_id", location="id"),)
    assert check_properties(ontology, "memo", {}) == (Rejection("unknown_type"),)


def test_all_problems_are_reported():
    problems = check_properties(bundled_ontology(), "work", {"id": "", "summary": "x", "topics": ["a"] * 6})
    assert {p.reason for p in problems} == {"unknown_key", "missing_id", "too_many"}


def test_unsafe_unknown_key_is_not_echoed():
    problems = check_properties(bundled_ontology(), "work", {"id": new_id("work"), "秘密の値": "x"})
    assert problems == (Rejection("unknown_key"),)


def test_llm_properties_for_work_are_topics_only():
    work = _type("work")
    assert [p.name for p in llm_properties(work)] == ["topics"]
    schema = llm_output_schema(work)
    assert schema["required"] == ["topics"]
    assert set(schema["properties"]) == {"topics"}
    jsonschema.validate({"topics": ["価格改定"]}, schema)
    jsonschema.validate({"topics": []}, schema)  # 分からなければ空（不明）
    for bad in ({"topics": ["a"] * 6}, {"topics": [""]}, {}, {"topics": ["a"], "date": "2026-12-09"}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(bad, schema)


def test_llm_properties_for_minutes_and_routine():
    assert [p.name for p in llm_properties(_type("minutes"))] == ["participants", "topics"]
    assert llm_properties(_type("routine")) == ()


def test_index_properties_follow_the_ontology_and_exclude_links():
    assert [p.name for p in index_properties(_type("work"))] == ["date", "report_to", "topics"]


@pytest.mark.parametrize(
    ("body", "reason", "location"),
    [
        (_ONE_TYPE + "extra: 1\n", "schema", "extra"),
        (_ONE_TYPE.replace("label: メモ", "label: メモ\n    color: red"), "schema", "object_types.0.color"),
        (
            _ONE_TYPE.replace("max_chars: 80}", "max_chars: 80, size: 3}"),
            "schema",
            "object_types.0.properties.0.size",
        ),
        ("base: &a {name: x}\nobject_types:\n  - *a\n", "yaml_alias", None),
        (_ONE_TYPE.replace("properties:", "properties: &f"), "yaml_alias", None),
        (_ONE_TYPE.replace("label: メモ", "label: メモ\n    label: 別"), "duplicate_key", None),
        (_ONE_TYPE.replace("type: name", "type: id"), "schema", "object_types.0.properties.0.type"),
        (_ONE_TYPE.replace("type: name", "type: link"), "schema", "object_types.0.properties.0.type"),
        (_ONE_TYPE.replace("writer: maker", "writer: llm"), "schema", "object_types.0.properties.0.writer"),
        (_ONE_TYPE + "      - {name: tags, label: 話題, type: names, writer: maker}\n", "limit_missing", None),
        (_ONE_TYPE + "      - {name: at, label: x, type: datetime, writer: maker}\n", "machine_only", None),
        (_ONE_TYPE + "      - {name: no, label: x, type: datetime, writer: machine}\n", "reserved_name", None),
        (_ONE_TYPE + "      - {name: id, label: x, type: datetime, writer: machine}\n", "reserved_name", None),
        (_ONE_TYPE + "      - {name: title, label: x, type: datetime, writer: machine}\n", "duplicate_name", None),
        (_ONE_TYPE + "    shared: [topics]\n", "unknown_shared", "object_types.0.shared.0"),
        (
            _ONE_TYPE + "    links:\n      - {name: up, label: x, target: nope, writer: machine}\n",
            "unknown_target",
            "object_types.0.links.0.target",
        ),
        (
            _ONE_TYPE + "    links:\n      - {name: up, label: x, target: memo, writer: maker}\n",
            "machine_only",
            "object_types.0.links.0.writer",
        ),
        (
            _ONE_TYPE + "    links:\n      - {name: title, label: x, target: memo, writer: machine}\n",
            "duplicate_name",
            "object_types.0.links.0.name",
        ),
        (
            _ONE_TYPE + "    links:\n      - {name: up, label: x, target: memo, writer: machine, type: name}\n",
            "schema",
            "object_types.0.links.0.type",
        ),
        ("object_types:\n  - name: memo\n    label: メモ\n", "no_property", "object_types.0"),
    ],
)
def test_bad_ontologies_are_rejected_whole(body, reason, location):
    result = parse_ontology(_doc(body))
    assert isinstance(result, Rejection)
    assert result.reason == reason
    if location is not None:
        assert result.location == location


def test_shared_property_name_clash():
    body = (
        "shared_properties:\n  - {name: title, label: 題名, type: name, writer: maker, max_chars: 80}\n"
        + _ONE_TYPE
        + "    shared: [title]\n"
    )
    assert parse_ontology(_doc(body)) == Rejection("duplicate_name", location="object_types.0.shared.0")


def test_ontology_framing_errors():
    assert parse_ontology(b"object_types: []\n") == Rejection("no_frontmatter")
    assert parse_ontology(b"---\nobject_types: []\n") == Rejection("unterminated")
    assert parse_ontology(b"\xff---\n---\n") == Rejection("not_utf8")
    assert parse_ontology(b"---\n- a\n---\n") == Rejection("not_mapping")
    assert parse_ontology(b"---\n" + b"#" * 40_000 + b"\n---\n") == Rejection("too_large")


def test_type_without_prefix_has_no_id():
    # ユースケースの抽象の物（Issue #93）は ID を持たない。
    body = (
        "object_types:\n  - name: issue\n    label: 論点\n    properties:\n"
        "      - {name: name, label: 名前, type: name, writer: maker, max_chars: 80}\n"
    )
    result = parse_ontology(_doc(body))
    assert not isinstance(result, Rejection)
    assert result.object_types[0].prefix is None
    assert result.object_types[0].keys == ("name",)
    assert check_properties(result, "issue", {"name": "価格"}) == ()
    assert check_properties(result, "issue", {"id": new_id("work")}) == (Rejection("unknown_key", location="id"),)


def test_link_target_must_be_a_type_with_id():
    body = (
        "object_types:\n"
        "  - name: memo\n    label: メモ\n    prefix: memo\n"
        "    links:\n      - {name: about, label: 論点, target: issue, writer: machine}\n"
        "  - name: issue\n    label: 論点\n    properties:\n"
        "      - {name: name, label: 名前, type: name, writer: maker, max_chars: 80}\n"
    )
    assert parse_ontology(_doc(body)) == Rejection("unknown_target", location="object_types.0.links.0.target")
    # 後ろに書いた ID を持つ型は指せる。
    with_id = body.replace(
        "  - name: issue\n    label: 論点\n", "  - name: issue\n    label: 論点\n    prefix: issue\n"
    )
    result = parse_ontology(_doc(with_id))
    assert not isinstance(result, Rejection)
    memo = result.object_type("memo")
    assert memo is not None
    assert memo.keys == ("id", "about")


def test_link_name_must_not_clash_with_a_shared_property():
    body = (
        "shared_properties:\n  - {name: topics, label: 話題, type: names, writer: maker, max_items: 5, max_chars: 50}\n"
        + _ONE_TYPE
        + "    shared: [topics]\n    links:\n      - {name: topics, label: x, target: memo, writer: machine}\n"
    )
    assert parse_ontology(_doc(body)) == Rejection("duplicate_name", location="object_types.0.links.0.name")
