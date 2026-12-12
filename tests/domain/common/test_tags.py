"""タグ（Object の値の正本）の読み書き（Issue #89 AC-9・AC-10・AC-18）。"""

import pytest
import yaml

from doggies.domain.common.object_types import ObjectType, Rejection, bundled_object_types
from doggies.domain.common.tags import (
    MAX_TAG_BYTES,
    read_tag,
    replace_id,
    tag_line,
    write_tag,
)
from doggies.utils.object_id import new_id

T = bundled_object_types()
WORK_ID = new_id("work")
BODY = b"\n# \xe8\xad\xb0\xe4\xba\x8b\xe9\x8c\xb2\n\n---\n\nbody | with: colon\n"


def _type(name: str) -> ObjectType:
    object_type = T.get(name)
    assert object_type is not None
    return object_type


# --- タグを読む ----------------------------------------------------------------


def test_missing_and_no_head_are_distinguished():
    assert read_tag(None, T, "work").state == "missing"
    no_head = read_tag(b"# title\n", T, "minutes")
    assert no_head.state == "no_head"
    assert no_head.empty == ("id", "title", "date", "participants", "topics")


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"---\ntitle: x\n", "invalid_frontmatter"),  # 閉じが無い
        (b"---\nplain words\n---\n", "invalid_frontmatter"),  # mapping の形でない
        (b"---\nid: &a x\n---\n", "yaml_alias"),
        (b"---\nid: a\nid: b\n---\n", "duplicate_key"),
        (b"---\nsummary: old\n---\n", "unknown_key"),  # 古い形のタグ
        (b"---\ntopics: [a, b, c, d, e, f]\n---\n", "too_many"),
        (b"---\nroutine: some routine\n---\n", "bad_id"),  # 古い形（ルーチンの名前）
        (b"\xff", "not_utf8"),
    ],
)
def test_rejected_tags(data, reason):
    tag = read_tag(data, T, "work")
    assert tag.state == "rejected"
    assert tag.problems[0].reason == reason
    assert tag.empty == ()


def test_ok_tag_reports_empty_keys_and_head_end():
    data = f"---\nid: {WORK_ID}\ntopics:\nreport_to: ''\ndate: '2026-12-09'\n---\nbody\n".encode()
    tag = read_tag(data, T, "work")
    assert tag.state == "ok"
    assert tag.id == WORK_ID
    assert tag.empty == ("report_to", "previous_work", "routine", "topics")
    assert data[tag.head_end :] == b"body\n"


def test_missing_id_is_a_key_to_fill_not_a_mismatch():
    tag = read_tag(b"---\ntopics: [a]\n---\n", T, "work")
    assert tag.state == "ok"
    assert "id" in tag.empty


# --- タグを書く ----------------------------------------------------------------


def test_new_tag_on_minutes_keeps_body_bytes():
    minutes_id = new_id("minutes")
    values = {"id": minutes_id, "title": "定例: #3", "date": "2026-12-09T10:00", "topics": ["価格改定", "- 物流"]}
    new = write_tag(BODY, T, "minutes", values)
    assert isinstance(new, bytes)
    assert new.endswith(BODY)
    head = new[: -len(BODY)].decode()
    assert head == (
        f'---\nid: "{minutes_id}"\ntitle: "定例: #3"\ndate: "2026-12-09T10:00"\ntopics: ["価格改定", "- 物流"]\n---\n'
    )
    tag = read_tag(new, T, "minutes")
    assert tag.state == "ok"
    assert tag.values == values
    # BaseLoader でも safe_load でも同じ値（JSON は YAML の部分集合）
    assert yaml.safe_load(head.split("---\n")[1]) == values


def test_new_tag_in_missing_tag_file():
    new = write_tag(None, T, "data", {"id": new_id("data"), "name": "売上", "topics": []})
    assert isinstance(new, bytes)
    assert read_tag(new, T, "data").values["name"] == "売上"
    assert b"topics" not in new  # 空の値は書かない


def test_fill_rewrites_the_head_in_definition_order_and_keeps_values():
    data = f"\ufeff---\r\ntopics:\r\n# 人が書いた注釈\r\nreport_to: 部長\r\nid: {WORK_ID}\r\n---\r\n本文\r\n".encode()
    routine_id = new_id("routine")
    new = write_tag(
        data, T, "work", {"id": new_id("work"), "report_to": "社長", "topics": ["価格改定"], "routine": routine_id}
    )
    assert isinstance(new, bytes)
    # 既存の値（ID を含む）は保ち、空のキーにだけ入れる。順は id → Property。改行・BOM・本文は保つ。注釈の行は残らない。
    assert (
        new
        == (
            f'\ufeff---\r\nid: "{WORK_ID}"\r\nreport_to: "部長"\r\nroutine: "{routine_id}"\r\ntopics: ["価格改定"]\r\n'
            "---\r\n本文\r\n"
        ).encode()
    )


def test_fill_adds_a_missing_id():
    work_id = new_id("work")
    new = write_tag(b"---\ntopics: [a]\n---\nbody", T, "work", {"id": work_id, "date": "2026-12-09"})
    assert new == f'---\nid: "{work_id}"\ndate: "2026-12-09"\ntopics: ["a"]\n---\nbody'.encode()


def test_nothing_to_fill_returns_the_same_bytes():
    data = f"---\nid: {WORK_ID}\ntopics: [a]\n---\n".encode()
    assert write_tag(data, T, "work", {"topics": ["b"], "id": new_id("work")}) == data


def test_written_tag_reads_back_the_same_values():
    for type_name in ("minutes", "work", "data", "routine"):
        values = _sample(type_name)
        new = write_tag(None, T, type_name, values)
        assert isinstance(new, bytes)
        assert read_tag(new, T, type_name).values == values
        assert write_tag(new, T, type_name, values) == new  # 2 回目は何も変えない


@pytest.mark.parametrize(
    ("data", "values", "reason"),
    [
        (b"---\nsummary: x\n---\n", {"id": WORK_ID}, "unknown_key"),  # 合わないタグは書かない
        (None, {"topics": ["a"]}, "missing_id"),  # ID の無いタグは作らない
        (None, {"id": WORK_ID, "summary": "x"}, "unknown_key"),
        (None, {"id": WORK_ID, "topics": ["a\nb"]}, "not_one_line"),
        (None, {"id": new_id("data")}, "id_type_mismatch"),
        (None, {"id": WORK_ID, "previous_work": new_id("routine")}, "target_type_mismatch"),
    ],
)
def test_write_refusals(data, values, reason):
    result = write_tag(data, T, "work", values)
    assert isinstance(result, Rejection)
    assert result.reason == reason


# --- ID を置き換える ------------------------------------------------------------


def test_replace_id_changes_only_the_id():
    new = new_id("work")
    data = f"\ufeff---\r\ntopics: [価格改定]\r\nid: {WORK_ID}\r\nreport_to: 部長\r\n---\r\n本文\r\n".encode()
    replaced = replace_id(data, T, "work", new)
    assert replaced == (
        f'\ufeff---\r\nid: "{new}"\r\nreport_to: "部長"\r\ntopics: ["価格改定"]\r\n---\r\n本文\r\n'.encode()
    )
    assert isinstance(replaced, bytes)
    assert replace_id(replaced, T, "work", new) == replaced  # もう同じ ID なら何も変えない


@pytest.mark.parametrize(
    "head",
    ["id: not an id\ntopics: [a]\n", f"id: {new_id('data')}\ntopics: [a]\n", "topics: [a]\n", "id:\ntopics: [a]\n"],
    ids=["broken", "other-type", "no-key", "empty"],
)
def test_replace_id_restores_an_id_that_was_broken_or_removed(head):
    replaced = replace_id(f"---\n{head}---\nbody".encode(), T, "work", WORK_ID)
    assert replaced == f'---\nid: "{WORK_ID}"\ntopics: ["a"]\n---\nbody'.encode()


@pytest.mark.parametrize(
    ("data", "object_id", "reason"),
    [
        (b"# title\n", WORK_ID, "no_tag"),  # 先頭の塊が無い
        (b"---\nsummary: x\n---\n", WORK_ID, "unknown_key"),  # ID のほかが合わないタグは書かない
        (f"---\nid: {WORK_ID}\ntopics: a\n---\n".encode(), new_id("work"), "not_list"),
        (b"---\nid: &a x\n---\n", WORK_ID, "yaml_alias"),
        (f"---\nid: {WORK_ID}\n---\n".encode(), "nope", "bad_id"),
        (f"---\nid: {WORK_ID}\n---\n".encode(), new_id("data"), "id_type_mismatch"),
    ],
    ids=["no-head", "old-tag", "bad-value", "alias", "not-an-id", "other-type"],
)
def test_replace_id_refusals(data, object_id, reason):
    result = replace_id(data, T, "work", object_id)
    assert isinstance(result, Rejection)
    assert result.reason == reason


def test_tag_line_reads_back_with_base_loader():
    for value in ["a: b # c", "- x", "'q'", '"dq"', "null", "true", "123", "日本語", ["a, b", "[x]"], "a\u2028b\x85c"]:
        loaded = yaml.load(tag_line("k", value), Loader=yaml.BaseLoader)
        assert loaded == {"k": value}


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


def test_a_tag_md_over_the_limit_is_not_parsed_and_minutes_are_not_limited():
    """Issue #106 AC-5: タグを ``TAG.md`` に置く型だけ、上限を超えた入力を解析せず ``too_large``。"""
    head = f'---\nid: "{WORK_ID}"\n---\n'.encode()
    at_limit = head + b"a" * (MAX_TAG_BYTES - len(head))
    over = at_limit + b"a"
    assert read_tag(at_limit, T, "work").state == "ok"
    tag = read_tag(over, T, "work")
    assert (tag.state, tag.problems, tag.values) == ("rejected", (Rejection("too_large"),), {})
    minutes = f'---\nid: "{new_id("minutes")}"\n---\n'.encode() + b"a" * MAX_TAG_BYTES
    assert read_tag(minutes, T, "minutes").state == "ok"  # 議事録（ファイルの先頭に置く型）は大きさで分けない
