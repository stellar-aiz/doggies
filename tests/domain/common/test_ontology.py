"""案件の Ontology のファイル（``.doggies/ontology.yaml``）の形と読み書き（Issue #89 AC-15）。"""

import re
import subprocess

import pytest
import yaml

from doggies.domain.common.object_types import ObjectType, Rejection, bundled_object_types
from doggies.domain.common.ontology import (
    ONTOLOGY_FILE,
    ontology_file,
    ontology_line,
    parse_ontology_file,
    parse_ontology_line,
)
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


def test_tags_and_ontology_depend_only_on_object_types():
    import ast
    from pathlib import Path

    import doggies.domain.common.ontology as ontology
    import doggies.domain.common.tags as tags

    for module, other in ((ontology, "doggies.domain.common.tags"), (tags, "doggies.domain.common.ontology")):
        tree = ast.parse(Path(str(module.__file__)).read_text(encoding="utf-8"))
        imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        assert other not in imported
        assert {name for name in imported if name and name.startswith("doggies.domain")} == {
            "doggies.domain.common.object_types"
        }
