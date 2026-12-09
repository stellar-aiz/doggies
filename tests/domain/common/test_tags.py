"""札の型・項目の宣言（Issue #89 AC-4〜AC-7）。"""

import jsonschema
import pytest

from doggies.domain.common.tags import (
    Rejection,
    TagType,
    check_values,
    generic_declaration,
    index_columns,
    llm_fields,
    llm_output_schema,
    parse_declaration,
)
from doggies.utils.tag_id import new_id

# (名前, 値の形, 書き手, 件数の上限, 字数の上限, Link の先)
EXPECTED = {
    "minutes": [
        ("id", "id", "machine", None, None, None),
        ("title", "name", "machine", None, 200, None),
        ("date", "datetime", "machine", None, None, None),
        ("participants", "names", "maker_or_maintenance", 100, 100, None),
        ("topics", "names", "maker_or_maintenance", 5, 50, None),
    ],
    "work": [
        ("id", "id", "machine", None, None, None),
        ("date", "datetime", "machine", None, None, None),
        ("report_to", "name", "user", None, 200, None),
        ("previous_work", "link", "machine", None, None, "work"),
        ("routine", "link", "machine", None, None, "routine"),
        ("topics", "names", "maker_or_maintenance", 5, 50, None),
    ],
    "data": [
        ("id", "id", "machine", None, None, None),
        ("name", "name", "machine", None, 200, None),
        ("date", "datetime", "machine", None, None, None),
        ("topics", "names", "maker_or_maintenance", 5, 50, None),
    ],
    "routine": [
        ("id", "id", "machine", None, None, None),
        ("name", "name", "maker", None, 200, None),
    ],
}


def _type(name: str) -> TagType:
    tag_type = generic_declaration().type(name)
    assert tag_type is not None
    return tag_type


def _doc(body: str) -> bytes:
    return f"---\n{body}---\n".encode()


_ONE_TYPE = """\
types:
  - name: memo
    label: メモ
    prefix: memo
    fields:
      - {name: id, label: ID, type: id, writer: machine}
"""


def test_generic_declaration_has_the_four_types():
    declaration = generic_declaration()
    assert [t.name for t in declaration.types] == list(EXPECTED)
    assert [t.prefix for t in declaration.types] == list(EXPECTED)
    for tag_type in declaration.types:
        got = [(f.name, f.type, f.writer, f.max_items, f.max_chars, f.target) for f in tag_type.fields]
        assert got == EXPECTED[tag_type.name]
        assert all(f.label for f in tag_type.fields)


def test_good_values_pass():
    declaration = generic_declaration()
    values = {
        "id": new_id("work"),
        "date": "2026-12-09T10:30:00+09:00",
        "report_to": "営業本部長",
        "previous_work": new_id("work"),
        "routine": new_id("routine"),
        "topics": ["価格改定", "新規事業"],
    }
    assert check_values(declaration, "work", values) == ()
    # 空は「不明」。ID のほかは欠けても空でもよい。
    assert check_values(declaration, "work", {"id": new_id("work"), "report_to": "", "topics": None}) == ()
    for date in ("2026-12-09", "2026-12-09T10:30", "2026-12-09T10:30:00Z", "2026-12-09T10:30:00+09:00"):
        assert check_values(declaration, "minutes", {"id": new_id("minutes"), "date": date}) == ()


@pytest.mark.parametrize(
    ("values", "reason", "location"),
    [
        ({"summary": "x"}, "unknown_field", "summary"),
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
    ],
)
def test_bad_values_are_rejected_by_name(values, reason, location):
    merged = {"id": new_id("work"), **values}
    problems = check_values(generic_declaration(), "work", merged)
    assert Rejection(reason, location=location) in problems
    for problem in problems:
        assert "x" * 51 not in repr(problem)


def test_missing_id_and_unknown_type():
    declaration = generic_declaration()
    assert check_values(declaration, "work", {}) == (Rejection("missing_id", location="id"),)
    assert check_values(declaration, "memo", {}) == (Rejection("unknown_type"),)


def test_all_problems_are_reported():
    problems = check_values(generic_declaration(), "work", {"id": "", "summary": "x", "topics": ["a"] * 6})
    assert {p.reason for p in problems} == {"unknown_field", "missing_id", "too_many"}


def test_unsafe_unknown_key_is_not_echoed():
    problems = check_values(generic_declaration(), "work", {"id": new_id("work"), "秘密の値": "x"})
    assert problems == (Rejection("unknown_field"),)


def test_llm_fields_for_work_are_topics_only():
    work = _type("work")
    assert [f.name for f in llm_fields(work)] == ["topics"]
    schema = llm_output_schema(work)
    assert schema["required"] == ["topics"]
    assert set(schema["properties"]) == {"topics"}
    jsonschema.validate({"topics": ["価格改定"]}, schema)
    jsonschema.validate({"topics": []}, schema)  # 分からなければ空（不明）
    for bad in ({"topics": ["a"] * 6}, {"topics": [""]}, {}, {"topics": ["a"], "date": "2026-12-09"}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(bad, schema)


def test_llm_fields_for_minutes_and_routine():
    assert [f.name for f in llm_fields(_type("minutes"))] == ["participants", "topics"]
    assert llm_fields(_type("routine")) == ()


def test_index_columns_follow_the_declaration():
    work = _type("work")
    assert [f.name for f in index_columns(work)] == [
        "id",
        "date",
        "report_to",
        "previous_work",
        "routine",
        "topics",
    ]


@pytest.mark.parametrize(
    ("body", "reason", "location"),
    [
        (_ONE_TYPE + "extra: 1\n", "schema", "extra"),
        (_ONE_TYPE.replace("label: メモ", "label: メモ\n    color: red"), "schema", "types.0.color"),
        (_ONE_TYPE.replace("writer: machine}", "writer: machine, size: 3}"), "schema", "types.0.fields.0.size"),
        ("base: &a {name: x}\ntypes:\n  - *a\n", "yaml_alias", None),
        (_ONE_TYPE.replace("fields:", "fields: &f"), "yaml_alias", None),
        (_ONE_TYPE.replace("label: メモ", "label: メモ\n    label: 別"), "duplicate_key", None),
        (_ONE_TYPE.replace("type: id", "type: number"), "schema", "types.0.fields.0.type"),
        (_ONE_TYPE.replace("writer: machine", "writer: llm"), "schema", "types.0.fields.0.writer"),
        (_ONE_TYPE.replace("writer: machine", "writer: maker"), "machine_only", "types.0.fields.0.writer"),
        (_ONE_TYPE + "      - {name: tags, label: 話題, type: names, writer: maker}\n", "limit_missing", None),
        (_ONE_TYPE + "      - {name: no, label: x, type: datetime, writer: machine}\n", "reserved_name", None),
        (_ONE_TYPE + "      - {name: id, label: x, type: datetime, writer: machine}\n", "duplicate_name", None),
        (
            _ONE_TYPE + "      - {name: up, label: x, type: link, writer: machine, target: nope}\n",
            "unknown_target",
            "types.0.fields.1.target",
        ),
        (_ONE_TYPE.replace("    prefix: memo\n", ""), "id_field", "types.0"),
    ],
)
def test_bad_declarations_are_rejected_whole(body, reason, location):
    result = parse_declaration(_doc(body))
    assert isinstance(result, Rejection)
    assert result.reason == reason
    if location is not None:
        assert result.location == location


def test_declaration_framing_errors():
    assert parse_declaration(b"types: []\n") == Rejection("no_frontmatter")
    assert parse_declaration(b"---\ntypes: []\n") == Rejection("unterminated")
    assert parse_declaration(b"\xff---\n---\n") == Rejection("not_utf8")
    assert parse_declaration(b"---\n- a\n---\n") == Rejection("not_mapping")
    assert parse_declaration(b"---\n" + b"#" * 40_000 + b"\n---\n") == Rejection("too_large")


def test_type_without_prefix_is_allowed():
    # ユースケースの抽象の物（Issue #93）は ID を持たない。
    body = (
        "types:\n  - name: issue\n    label: 論点\n    fields:\n"
        "      - {name: name, label: 名前, type: name, writer: maker, max_chars: 80}\n"
    )
    result = parse_declaration(_doc(body))
    assert not isinstance(result, Rejection)
    assert result.types[0].prefix is None


def test_link_target_must_be_a_type_with_id():
    body = (
        "types:\n"
        "  - name: memo\n    label: メモ\n    prefix: memo\n    fields:\n"
        "      - {name: id, label: ID, type: id, writer: machine}\n"
        "      - {name: about, label: 論点, type: link, writer: machine, target: issue}\n"
        "  - name: issue\n    label: 論点\n    fields:\n"
        "      - {name: name, label: 名前, type: name, writer: maker, max_chars: 80}\n"
    )
    assert parse_declaration(_doc(body)) == Rejection("unknown_target", location="types.0.fields.1.target")
    # 後ろに書いた ID を持つ型は指せる。
    with_id = body.replace(
        "    fields:\n      - {name: name",
        "    prefix: issue\n    fields:\n"
        "      - {name: iid, label: ID, type: id, writer: machine}\n"
        "      - {name: name",
    )
    assert not isinstance(parse_declaration(_doc(with_id)), Rejection)
