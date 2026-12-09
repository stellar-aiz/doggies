"""タグのファイルの読み書きと目次の 1 行（Issue #89 AC-9〜AC-11）。"""

import yaml
import pytest

from doggies.domain.common.ontology import (
    LIST_JOIN,
    TRUNCATED,
    Rejection,
    ObjectType,
    bundled_ontology,
    index_row,
    index_value,
    is_empty,
    parse_index_row,
    read_tag,
    tag_line,
    write_tag,
)
from doggies.utils.object_id import new_id

D = bundled_ontology()
WORK_ID = new_id("work")
BODY = b"\n# \xe8\xad\xb0\xe4\xba\x8b\xe9\x8c\xb2\n\n---\n\nbody | with: colon\n"


def _type(name: str) -> ObjectType:
    object_type = D.object_type(name)
    assert object_type is not None
    return object_type


# --- 読む ------------------------------------------------------------------


def test_missing_and_no_head_are_distinguished():
    assert read_tag(None, D, "work").state == "missing"
    no_head = read_tag(b"# title\n", D, "minutes")
    assert no_head.state == "no_head"
    assert no_head.empty == ("id", "title", "date", "participants", "topics")


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"---\ntitle: x\n", "invalid_frontmatter"),  # 閉じが無い
        (b"---\nplain words\n---\n", "invalid_frontmatter"),  # mapping の形でない
        (b"---\nid: &a x\n---\n", "yaml_alias"),
        (b"---\nid: a\nid: b\n---\n", "duplicate_key"),
        (b"---\nsummary: old\n---\n", "unknown_key"),  # 古い形の札
        (b"---\ntopics: [a, b, c, d, e, f]\n---\n", "too_many"),
        (b"\xff", "not_utf8"),
    ],
)
def test_rejected_tags(data, reason):
    tag = read_tag(data, D, "work")
    assert tag.state == "rejected"
    assert tag.problems[0].reason == reason
    assert tag.empty == ()


def test_ok_tag_reports_empty_fields_and_line_positions():
    data = f"---\nid: {WORK_ID}\ntopics:\nreport_to: ''\ndate: '2026-12-09'\n---\nbody\n".encode()
    tag = read_tag(data, D, "work")
    assert tag.state == "ok"
    assert tag.id == WORK_ID
    assert tag.empty == ("report_to", "topics", "previous_work", "routine")
    start, end = tag.spans["topics"]
    assert data[start:end] == b"topics:\n"
    assert data[tag.close_start : tag.head_end] == b"---\n"
    assert data[tag.head_end :] == b"body\n"


def test_missing_id_is_a_field_to_fill_not_a_mismatch():
    tag = read_tag(b"---\ntopics: [a]\n---\n", D, "work")
    assert tag.state == "ok"
    assert "id" in tag.empty


def test_is_empty():
    assert all(is_empty(value) for value in (None, "", []))
    assert not any(is_empty(value) for value in ("null", "x", ["a"]))


# --- 書く ------------------------------------------------------------------


def test_new_tag_on_minutes_keeps_body_bytes():
    minutes_id = new_id("minutes")
    values = {"id": minutes_id, "title": "定例: #3", "date": "2026-12-09T10:00", "topics": ["価格改定", "- 物流"]}
    new = write_tag(BODY, D, "minutes", values)
    assert isinstance(new, bytes)
    assert new.endswith(BODY)
    head = new[: -len(BODY)].decode()
    assert head == (
        f'---\nid: "{minutes_id}"\ntitle: "定例: #3"\ndate: "2026-12-09T10:00"\ntopics: ["価格改定", "- 物流"]\n---\n'
    )
    tag = read_tag(new, D, "minutes")
    assert tag.state == "ok"
    assert tag.values == values
    # BaseLoader でも safe_load でも同じ値（JSON は YAML の部分集合）
    assert yaml.safe_load(head.split("---\n")[1]) == values


def test_new_tag_in_missing_tag_file():
    new = write_tag(None, D, "data", {"id": new_id("data"), "name": "売上", "topics": []})
    assert isinstance(new, bytes)
    assert read_tag(new, D, "data").values["name"] == "売上"
    assert b"topics" not in new  # 空の値は書かない


def test_fill_only_empty_fields_and_keep_everything_else():
    data = (f"﻿---\r\nid: {WORK_ID}\r\ntopics:\r\n# 人が書いた注釈\r\nreport_to: 部長\r\n---\r\n本文\r\n").encode()
    new = write_tag(data, D, "work", {"id": new_id("work"), "report_to": "社長", "topics": ["価格改定"]})
    assert isinstance(new, bytes)
    assert (
        new
        == (
            f'﻿---\r\nid: {WORK_ID}\r\ntopics: ["価格改定"]\r\n# 人が書いた注釈\r\nreport_to: 部長\r\n---\r\n本文\r\n'
        ).encode()
    )


def test_fill_adds_missing_keys_before_the_closing_line():
    data = b"---\ntopics: [a]\n---\nbody"
    work_id = new_id("work")
    new = write_tag(data, D, "work", {"id": work_id, "date": "2026-12-09", "topics": ["b"]})
    assert new == f'---\ntopics: [a]\nid: "{work_id}"\ndate: "2026-12-09"\n---\nbody'.encode()


def test_block_list_value_is_replaced_whole():
    data = f"---\nid: {WORK_ID}\ntopics: []\nreport_to:\n---\n".encode()
    new = write_tag(data, D, "work", {"report_to": "a", "topics": ["x"]})
    assert new == f'---\nid: {WORK_ID}\ntopics: ["x"]\nreport_to: "a"\n---\n'.encode()


def test_nothing_to_fill_returns_the_same_bytes():
    data = f"---\nid: {WORK_ID}\ntopics: [a]\n---\n".encode()
    assert write_tag(data, D, "work", {"topics": ["b"], "id": new_id("work")}) == data


@pytest.mark.parametrize(
    ("data", "values", "reason"),
    [
        (b"---\nsummary: x\n---\n", {"id": WORK_ID}, "unknown_key"),  # 合わない札は書かない
        (None, {"topics": ["a"]}, "missing_id"),  # ID の無い札は作らない
        (None, {"id": WORK_ID, "summary": "x"}, "unknown_key"),
        (None, {"id": WORK_ID, "topics": ["a\nb"]}, "not_one_line"),
        (None, {"id": new_id("data")}, "id_type_mismatch"),
    ],
)
def test_write_refusals(data, values, reason):
    result = write_tag(data, D, "work", values)
    assert isinstance(result, Rejection)
    assert result.reason == reason


def test_tag_line_reads_back_with_base_loader():
    for value in ["a: b # c", "- x", "'q'", '"dq"', "null", "true", "123", "日本語", ["a, b", "[x]"]]:
        loaded = yaml.load(tag_line("k", value), Loader=yaml.BaseLoader)
        assert loaded == {"k": value}


# --- 目次の 1 行 -------------------------------------------------------------


WORK_VALUES = {
    "id": WORK_ID,
    "date": "2026-12-09T10:30",
    "report_to": "営業 | 本部長",
    "previous_work": new_id("work"),
    "routine": new_id("routine"),
    "topics": ["価格改定", "A / B", "x/y"],
}


def _shaped(values: dict) -> dict:
    return {key: index_value(value) for key, value in values.items() if not is_empty(index_value(value))}


def test_index_row_shape():
    line, cut = index_row(_type("work"), "3_Work/20261209_価格|調査/", WORK_VALUES, [("latest", ["価格改定"])])
    assert cut == ()
    assert line == (
        f"- 3_Work/20261209_価格�調査/ | id: {WORK_ID} | date: 2026-12-09T10:30 | report_to: 営業 ｜ 本部長"
        " | topics: 価格改定 / A ／ B / x/y"
        f" | previous_work: {WORK_VALUES['previous_work']} | routine: {WORK_VALUES['routine']} | latest: 価格改定"
    )


@pytest.mark.parametrize("type_name", ["minutes", "work", "data"])
def test_index_row_round_trips(type_name):
    object_type = _type(type_name)
    values = {
        "id": new_id(type_name),
        "title": "定例\n会議: 第 3 回",
        "name": "売上 / 月次",
        "date": "2026-12-09",
        "participants": ["山田", "佐藤 /", "/ 鈴木", ""],
        "topics": ["価格改定", "物流 / 倉庫"],
        "report_to": "",
    }
    values = {key: value for key, value in values.items() if key in object_type.keys}
    line, _ = index_row(object_type, "1_Communication/Minutes/a.md", values, [("latest", "価格改定")])
    row = parse_index_row(object_type, line)
    assert row is not None
    assert row.location == "1_Communication/Minutes/a.md"
    assert row.id == values["id"]
    assert row.values == _shaped(values)
    assert row.extra == {"latest": "価格改定"}
    assert row.truncated == ()


def test_truncated_row_keeps_other_values():
    values = {"id": WORK_ID, "report_to": "長" * 200, "topics": ["価格改定"]}
    line, cut = index_row(_type("work"), "3_Work/x/", values, [("latest", ["価格改定"])], limit=300)
    assert cut == ("report_to",)
    assert len(line.encode()) <= 300
    row = parse_index_row(_type("work"), line)
    assert row is not None
    assert row.truncated == ("report_to",)
    assert row.values["topics"] == ["価格改定"]
    assert row.extra == {"latest": "価格改定"}
    assert TRUNCATED not in str(row.values["report_to"])
    assert "長" * 10 in str(row.values["report_to"])


def test_index_row_needs_an_id_and_free_extra_names():
    with pytest.raises(ValueError):
        index_row(_type("work"), "x", {"topics": ["a"]})
    with pytest.raises(ValueError):
        index_row(_type("work"), "x", {"id": WORK_ID}, [("topics", "a")])


def test_parse_rejects_other_lines():
    assert parse_index_row(_type("work"), "- 3_Work/x/ | 話題: a、b") is None
    assert parse_index_row(_type("work"), "# 見出し") is None


def test_list_join_is_the_separator():
    line, _ = index_row(_type("work"), "x", {"id": WORK_ID, "topics": ["a", "b"]})
    assert line.endswith(f"topics: a{LIST_JOIN}b")
