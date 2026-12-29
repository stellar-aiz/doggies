"""信用しない入力の Markdown を読む規則（#3207）。値や本文を理由に含めず、1 つでも規則に落ちたら全体を拒否する。

案件ごとの整備定義の解析は Issue #90 で撤去した。ここでは ``MAINTENANCE.md`` とユースケースの定義が使う
``read_document`` と、拒否の理由の説明を確かめる。
"""

from __future__ import annotations

import pytest

from doggies.domain.doberman import definition as definition_module
from doggies.domain.doberman.definition import MAX_CRITERIA_CHARS, MAX_FILE_BYTES, Rejection, describe, read_document

_SCHEMA = {"type": "object", "properties": {"name": {"type": "string"}}, "additionalProperties": False}


def test_a_document_is_split_into_the_checked_head_and_the_body():
    assert read_document("\ufeff---\r\nname: a\r\n---\r\n\n本文\r\n".encode(), _SCHEMA) == ({"name": "a"}, "本文")


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"x" * (MAX_FILE_BYTES + 1), Rejection("too_large")),
        (b"\xff", Rejection("not_utf8")),
        (b"name: a\n", Rejection("no_frontmatter")),
        (b"---\nname: a\n", Rejection("unterminated")),
        (b"---\nname: [a\n---\n", Rejection("invalid_yaml")),
        (b"---\nname: &x a\nother: *x\n---\n", Rejection("yaml_alias")),
        (b"---\n- a\n---\n", Rejection("not_mapping")),
        (b"---\nsecret: a\n---\n", Rejection("schema", "additionalProperties", "secret")),
        ("---\nname: a\n---\n".encode() + b"x" * (MAX_CRITERIA_CHARS + 1), Rejection("criteria_too_large")),
    ],
    ids=lambda value: value.reason if isinstance(value, Rejection) else "data",  # 大きな中身をテスト名に入れない
)
def test_rejections_are_named(data, expected):
    assert read_document(data, _SCHEMA) == expected


def test_describe_names_the_place_and_reason():
    assert describe(Rejection("schema", "enum", "fields.2.type")) == (
        "fields.2.type（type が text・list・choice のどれでもありません）"
    )
    assert describe(Rejection("invalid_yaml")) == "frontmatter を YAML として読めません"


def test_descriptions_have_no_parentheses_so_the_place_does_not_nest_them():
    """場所を添えると外側を括弧で囲むので、説明の中に括弧を書かない（#3257）。"""
    texts = [*definition_module._DESCRIPTIONS.values(), *definition_module._KEYWORDS.values()]
    assert [text for text in texts if "（" in text or "(" in text] == []
    message = describe(Rejection("schema", "additionalProperties", "fields.0.secret"))
    assert message == (
        "fields.0.secret（書けないキーがあります。書けるのは fields と、項目の name・label・type・description・"
        "choices だけです）"
    )
