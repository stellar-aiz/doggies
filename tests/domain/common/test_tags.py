"""タグの読み書きと、案件の Ontology のファイルの形（Issue #89 AC-9〜AC-11・AC-13）。"""

import re
import subprocess

import pytest
import yaml

from doggies.domain.common.ontology import ObjectType, Rejection, bundled_object_types
from doggies.domain.common.tags import (
    ONTOLOGY_FILE,
    ontology_file,
    ontology_line,
    parse_ontology_file,
    parse_ontology_line,
    read_tag,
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


def test_tag_line_reads_back_with_base_loader():
    for value in ["a: b # c", "- x", "'q'", '"dq"', "null", "true", "123", "日本語", ["a, b", "[x]"], "a\u2028b\x85c"]:
        loaded = yaml.load(tag_line("k", value), Loader=yaml.BaseLoader)
        assert loaded == {"k": value}


# --- 案件の Ontology のファイル ---------------------------------------------------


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


@pytest.mark.parametrize("type_name", ["minutes", "work", "data", "routine"])
def test_ontology_line_round_trips(type_name):
    object_type = _type(type_name)
    values = _sample(type_name)
    path = f"3_Work/20261209_1030_{type_name} | 場所"
    line = ontology_line(object_type, path, values)
    assert "\n" not in line
    assert line.startswith(f'  - {{"id": "{values["id"]}", "path": "{path}"')
    parsed = parse_ontology_line(line)
    assert parsed == (path, values)
    assert parsed is not None
    assert ontology_line(object_type, *parsed) == line  # 行 → 値 → 行


def test_ontology_line_keeps_definition_order_and_skips_empty_values():
    work = _type("work")
    values = {"topics": ["a"], "report_to": "", "id": WORK_ID, "date": "2026-12-09"}
    line = ontology_line(work, "3_Work/x", values)
    assert line == f'  - {{"id": "{WORK_ID}", "path": "3_Work/x", "date": "2026-12-09", "topics": ["a"]}}'


def test_ontology_line_escapes_characters_that_break_a_yaml_line():
    data = _type("data")
    values = {"id": new_id("data"), "name": "a\u2028b\x85c\x7fd"}
    line = ontology_line(data, "4_Data/x", values)
    assert not any(char in line for char in "\u2028\x85\x7f")
    assert parse_ontology_line(line) == ("4_Data/x", values)
    assert yaml.safe_load(line.strip())[0]["name"] == values["name"]


@pytest.mark.parametrize(
    "values",
    [{"name": "x"}, {"id": new_id("work")}, {"id": new_id("data"), "summary": "x"}],
)
def test_ontology_line_refuses_bad_values(values):
    with pytest.raises(ValueError):
        ontology_line(_type("data"), "4_Data/x", values)
    with pytest.raises(ValueError):
        ontology_line(_type("data"), "", {"id": new_id("data")})


@pytest.mark.parametrize(
    "line",
    [
        '- {"id": "x", "path": "p"}',
        '  - {"path": "p", "id": "x"}',
        "  - [1]",
        "  - {broken",
        '  - {"id": 1, "path": "p"}',
    ],
)
def test_parse_ontology_line_refuses_other_shapes(line):
    assert parse_ontology_line(line) is None


def test_ontology_file_round_trips_and_reads_as_yaml(tmp_path):
    objects = {
        "work": [
            ("3_Work/20261209_1030_価格調査", _sample("work")),
            ("3_Work/20261208_0900_前の作業", _sample("work")),
        ],
        "minutes": [("1_Communication/Minutes/20261209_1000_定例.md", _sample("minutes"))],
    }
    data = ontology_file(T, objects)
    text = data.decode()
    assert re.findall(r"^(\w+):", text, re.M) == ["minutes", "work", "data", "routine"]
    assert "data: []\nroutine: []\n" in text
    parsed = parse_ontology_file(data, T)
    assert parsed == {"minutes": objects["minutes"], "work": objects["work"], "data": [], "routine": []}
    assert not isinstance(parsed, Rejection)
    assert ontology_file(T, {k: v for k, v in parsed.items() if v}) == data
    # 全体は YAML として読める（値は JSON の行と同じ）
    loaded = yaml.safe_load(text)
    assert loaded["work"][0] == {"path": objects["work"][0][0], **objects["work"][0][1]}
    assert loaded["data"] == []
    # grep で 1 行に ID・場所・値がそろう
    target = objects["work"][1][1]["id"]
    (tmp_path / "ontology.yaml").write_bytes(data)
    hit = subprocess.run(["grep", target, str(tmp_path / "ontology.yaml")], capture_output=True, text=True, check=True)
    assert hit.stdout.count("\n") == 1
    assert "3_Work/20261208_0900_前の作業" in hit.stdout
    assert "価格改定" in hit.stdout
    assert ONTOLOGY_FILE == ".doggies/ontology.yaml"


@pytest.mark.parametrize(
    ("text", "reason", "location"),
    [
        ("memo: []\n", "unknown_type", "1"),
        ("work: []\nwork: []\n", "duplicate_key", "2"),
        (f'  - {{"id": "{WORK_ID}", "path": "p"}}\n', "bad_line", "1"),
        ("work:\n  - nope\n", "bad_line", "2"),
        (f'data:\n  - {{"id": "{WORK_ID}", "path": "p"}}\n', "id_type_mismatch", "2.id"),
        (f'work:\n  - {{"id": "{WORK_ID}", "path": "p", "topics": "a"}}\n', "not_list", "2.topics"),
    ],
    ids=["unknown-type", "twice", "outside", "not-json", "other-type", "bad-value"],
)
def test_parse_ontology_file_refusals(text, reason, location):
    assert parse_ontology_file(text.encode(), T) == Rejection(reason, location=location)


def test_ontology_file_refuses_unknown_types():
    with pytest.raises(ValueError):
        ontology_file(T, {"memo": []})
