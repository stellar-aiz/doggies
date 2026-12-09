"""ユースケースの目次の定義・集め方・組み立て（#3351、Issue #93）。"""

from __future__ import annotations

import pytest

from doggies.domain.doberman import usecase_index as usecase


def _definition(head: str, guide: str = "") -> bytes:
    return f"---\n{head}---\n{guide}".encode()


_PRICING = _definition(
    "description: 価格と取引条件の論点を追う\ntype: 論点\nthings:\n"
    "  - {name: 価格改定, match: [値上げ, 価格の見直し]}\n  - {name: 支払条件}\n",
    "価格の経緯は前の作業をさかのぼる。\n決定は議事録を正とする。\n",
)


def _parse(data: bytes, name: str = "pricing") -> usecase.Usecase:
    parsed = usecase.parse(name, data)
    assert isinstance(parsed, usecase.Usecase), parsed
    return parsed


def _reason(data: bytes) -> tuple[str, str | None, str | None]:
    parsed = usecase.parse("x", data)
    assert isinstance(parsed, usecase.Rejection), parsed
    return parsed.reason, parsed.keyword, parsed.location


def _row(target: str, path: str, *topics: str) -> usecase.Candidate:
    return usecase.Candidate(target, path, f'- {{"id": "{target}", "path": "{path}"}}', topics)


def _paths(found: list[usecase.Candidate]) -> list[str]:
    return [item.path for item in found]


def test_parse_reads_type_things_and_guide():
    parsed = _parse(_PRICING)
    assert parsed.description == "価格と取引条件の論点を追う" and parsed.type == "論点"
    assert parsed.things == (usecase.Thing("価格改定", ("値上げ", "価格の見直し")), usecase.Thing("支払条件"))
    assert parsed.guide.startswith("価格の経緯")


def test_ac1_rows_whose_topic_is_the_name_or_a_match_word_are_collected_per_thing():
    rows = [
        _row("minutes", "m1.md", "価格改定"),
        _row("work", "3_Work/w", "値上げ", "別"),
        _row("data", "2_Data/d", "支払条件"),
        _row("data", "2_Data/e", "関係ない"),
        _row("minutes", "m2.md"),
    ]
    found = usecase.hits(_parse(_PRICING), rows)
    assert [_paths(rows) for rows in found] == [["m1.md", "3_Work/w"], ["2_Data/d"]]


def test_ac2_exact_match_only_but_width_case_and_spaces_do_not_matter():
    rows = [
        _row("minutes", "a.md", "価格改定の周知"),
        _row("minutes", "b.md", "価格の見直しについて"),
        _row("minutes", "c.md", "ＰＲＩＣＥ  Review"),
        _row("minutes", "d.md", " 値上げ "),
    ]
    data = _definition("description: d\ntype: 論点\nthings:\n  - {name: price review, match: [値上げ]}\n")
    assert _paths(usecase.hits(_parse(data), rows)[0]) == ["c.md", "d.md"]


def test_one_row_can_be_in_two_things_and_counts_once_in_hits():
    rows = [_row("minutes", "m.md", "価格改定", "支払条件")]
    found = usecase.hits(_parse(_PRICING), rows)
    assert [_paths(f) for f in found] == [["m.md"], ["m.md"]]
    page = usecase.render(_parse(_PRICING), found).decode()
    assert "\nhits: 1\n" in page and page.count('"path": "m.md"') == 2


def test_ac3_rows_keep_the_all_index_order_and_have_no_latest_mark():
    rows = [_row("minutes", f"2026120{day}.md", "価格改定") for day in (3, 2, 1)]
    page = usecase.render(_parse(_PRICING), usecase.hits(_parse(_PRICING), rows)).decode()
    assert page.index("20261203.md") < page.index("20261202.md") < page.index("20261201.md")
    assert "latest" not in page and "最新" not in page


def test_page_shape():
    rows = [
        _row("data", "2_Data/d", "値上げ"),
        _row("minutes", "m.md", "価格改定"),
        _row("work", "3_Work/w", "価格改定"),
    ]
    page = usecase.render(_parse(_PRICING), usecase.hits(_parse(_PRICING), rows)).decode()
    assert page.startswith("---\ngenerated_by: doggies doberman\nusecase: pricing\nhits: 3\n---\n\n")
    assert "# 価格と取引条件の論点を追う\n" in page
    assert "論点ごとに、話題（topics）がその論点の名前か当てる言葉に一致する" in page
    assert "前の作業（previous_work）の ID でさかのぼる" in page
    assert (
        ".doggies/index/minutes/ALL_INDEX.md・.doggies/index/work/ALL_INDEX.md・.doggies/index/data/ALL_INDEX.md"
        in page
    )
    assert "論点の一覧：\n- 価格改定（当てる言葉：値上げ・価格の見直し）：議事録 1 件・作業 1 件・データ 1 件\n" in page
    assert "- 支払条件：議事録 0 件・作業 0 件・データ 0 件\n" in page
    section = page[page.index("## 価格改定") : page.index("## 支払条件")]
    assert section.index("### 議事録（1 件）") < section.index("### 作業（1 件）") < section.index("### データ（1 件）")
    assert "## 支払条件\n\n当たりは 0 件。\n" in page
    assert page.endswith("## 案内\n\n> 価格の経緯は前の作業をさかのぼる。\n> 決定は議事録を正とする。\n")


def test_guide_lines_cannot_pose_as_rows_or_headings():
    data = _definition("description: d\ntype: 論点\nthings:\n  - {name: 甲}\n", '# 見出し\n\n- {"id": "偽"}\n')
    page = usecase.render(_parse(data), [[]]).decode()
    assert '> # 見出し\n>\n> - {"id": "偽"}\n' in page and '\n- {"id": "偽"}' not in page


def test_many_hits_go_into_one_file():
    """32,000 バイトを超えても分けない（#11）。"""
    rows = [_row("data", f"2_Data/{n:05d}" + "あ" * 100, "価格改定") for n in range(400)]
    page = usecase.render(_parse(_PRICING), usecase.hits(_parse(_PRICING), rows))
    assert len(page) > 32_000 and b"\nhits: 400\n" in page and page.count(b'\n- {"id": "data"') == 400


def test_ac6_same_input_same_bytes():
    rows = [_row("minutes", "m.md", "価格改定")]
    first = usecase.render(_parse(_PRICING), usecase.hits(_parse(_PRICING), rows))
    assert first == usecase.render(_parse(_PRICING), usecase.hits(_parse(_PRICING), rows))


_THING = "type: 論点\nthings:\n  - {name: 甲}\n"


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (_definition(f"description: d\n{_THING}extra: x\n"), ("schema", "additionalProperties", "extra")),
        (_definition(f"description: d\n{_THING}model: opus\n"), ("schema", "additionalProperties", "model")),
        (_definition(f"description: d\n{_THING}write_to: 3_Work\n"), ("schema", "additionalProperties", "write_to")),
        (_definition(f"description: d\n{_THING}tools: [Bash]\n"), ("schema", "additionalProperties", "tools")),
        (
            _definition("description: d\ntype: 論点\nthings:\n  - {name: 甲, target: data}\n"),
            ("schema", "additionalProperties", "things.0.target"),
        ),
        (_definition("description: d\nfind:\n  - target: data\n    any: [甲]\n"), ("legacy_find", None, "find")),
        (_definition(f"description: d\n{_THING}find: []\n"), ("legacy_find", None, "find")),
        (_definition("description: d\nthings:\n  - {name: 甲}\n"), ("schema", "required", None)),
        (_definition("description: d\ntype: 論点\nthings: []\n"), ("schema", "minItems", "things")),
        (
            _definition("description: d\ntype: 論点\nthings:\n  - {name: 甲, match: [ｶ, カ]}\n"),
            ("duplicate_term", None, "things.0"),
        ),
        (
            _definition("description: d\ntype: 論点\nthings:\n  - {name: 甲, match: [甲]}\n"),
            ("duplicate_term", None, "things.0"),
        ),
        (
            _definition("description: d\ntype: 論点\nthings:\n  - {name: Ａ}\n  - {name: a}\n"),
            ("duplicate_thing", None, "things.1.name"),
        ),
        (_definition("description: d\ntype: '  '\nthings:\n  - {name: 甲}\n"), ("blank", None, "type")),
        (_definition("description: d\ntype: 論点\nthings:\n  - {name: '  '}\n"), ("blank", None, "things.0.name")),
        (_definition('description: "a\\tb"\n' + _THING), ("not_one_line", None, "description")),
        (_definition("description: d\n" + _THING, "あ" * 2001), ("guide_too_large", None, None)),
        (_definition("description: d\n" + _THING, "a\x07b"), ("guide_control", None, None)),
        (b"no frontmatter", ("no_frontmatter", None, None)),
    ],
)
def test_ac4_ac7_rejections(data, expected):
    assert _reason(data) == expected


def test_words_may_overlap_across_things():
    data = _definition(
        "description: d\ntype: 論点\nthings:\n  - {name: 甲, match: [丙]}\n  - {name: 乙, match: [丙]}\n"
    )
    assert [_paths(f) for f in usecase.hits(_parse(data), [_row("data", "x", "丙")])] == [["x"], ["x"]]


def test_ac4_twenty_one_things_or_words_are_rejected():
    things = "".join(f"  - {{name: 物{n}}}\n" for n in range(21))
    assert _reason(_definition(f"description: d\ntype: 論点\nthings:\n{things}")) == ("schema", "maxItems", "things")
    words = ", ".join(f"語{n}" for n in range(21))
    data = _definition(f"description: d\ntype: 論点\nthings:\n  - {{name: 甲, match: [{words}]}}\n")
    assert _reason(data) == ("schema", "maxItems", "things.0.match")


def test_fifty_characters_is_the_limit_for_names_words_and_type():
    ok = _definition(f"description: d\ntype: {'型' * 50}\nthings:\n  - {{name: {'名' * 50}, match: [{'語' * 50}]}}\n")
    _parse(ok)
    long = _definition(f"description: d\ntype: 論点\nthings:\n  - {{name: {'名' * 51}}}\n")
    assert _reason(long) == ("schema", "maxLength", "things.0.name")


def test_head_too_large_is_rejected():
    things = "".join(
        f"  - {{name: 物{n}, match: [{', '.join(f'{n}語{m}' + 'あ' * 40 for m in range(8))}]}}\n" for n in range(20)
    )
    assert _reason(_definition(f"description: d\ntype: 論点\nthings:\n{things}"))[0] == "head_too_large"


def test_ac11_screen_names():
    names = ["契約", "-x", "ALL", "Dup", "dup", *(f"u{n:02d}" for n in range(21))]
    reasons = {name: (rejection.reason if rejection else None) for name, rejection in usecase.screen(names)}
    assert reasons["契約"] == "invalid_name" and reasons["-x"] == "invalid_name"
    assert reasons["ALL"] == "reserved_name"
    assert reasons["Dup"] == reasons["dup"] == "duplicate_name"
    assert [name for name, reason in reasons.items() if reason is None] == [f"u{n:02d}" for n in range(20)]
    assert reasons["u20"] == "too_many"


def test_is_index_of_needs_the_mark_and_the_name():
    page = usecase.render(_parse(_PRICING), [[], []]).decode()
    assert usecase.is_index_of(page, "pricing")
    assert not usecase.is_index_of(page, "other")
    assert not usecase.is_index_of(page.replace("generated_by: doggies doberman", "generated_by: me"), "pricing")


def test_describe_explains_new_reasons():
    assert "古い形" in usecase.describe(usecase.Rejection("legacy_find", location="find"))
    assert "同じ名前の物" in usecase.describe(usecase.Rejection("duplicate_thing", location="things.1.name"))
    assert "type・things" in usecase.describe(usecase.Rejection("schema", "additionalProperties", "model"))


_TRICKY = ["yes", "no", "null", "~", "#見出し", "a: b", "- 先頭", "*星", "&amp", "'引用'", '"二重"', "１２３", "100"]


def test_render_definition_round_trips_through_parse():
    """会話の道具（#3537）が値から作った定義は、parse で同じ値に戻る（YAML に化ける語も文字列のまま）。"""
    things = [{"match": _TRICKY[1:], "name": _TRICKY[0]}, {"name": "支払条件"}]
    data = usecase.render_definition("題: #契約 の条件", "論点", things, "案内の 1 行目\n\n> 3 行目\n")
    assert isinstance(data, bytes)
    parsed = _parse(data)
    assert parsed.description == "題: #契約 の条件" and parsed.type == "論点"
    assert parsed.things == (usecase.Thing(_TRICKY[0], tuple(_TRICKY[1:])), usecase.Thing("支払条件"))
    assert parsed.guide == "案内の 1 行目\n\n> 3 行目"
    assert data.decode().index("description") < data.decode().index("type") < data.decode().index("things")
    assert usecase.values_of(parsed) == {
        "description": "題: #契約 の条件",
        "type": "論点",
        "things": [{"name": _TRICKY[0], "match": _TRICKY[1:]}, {"name": "支払条件"}],
        "guide": "案内の 1 行目\n\n> 3 行目",
    }
    plain = usecase.render_definition("題", "論点", things, "")
    assert (
        isinstance(plain, bytes)
        and plain.endswith(b"---\n")
        and plain == usecase.render_definition("題", "論点", things, "")
    )


@pytest.mark.parametrize(
    ("description", "type_name", "things", "expected"),
    [
        ("題", "論点", [{"name": "甲", "models": ["x"]}], ("schema", "additionalProperties", "things.0.models")),
        ("題", "論点", [], ("schema", "minItems", "things")),
        ("題", "論点", [{"name": 1}], ("schema", "type", "things.0.name")),
        ("題", None, [{"name": "甲"}], ("schema", "type", "type")),
        ("題", "論点", [{"name": "甲"}] * 21, ("schema", "maxItems", "things")),
        (None, "論点", [{"name": "甲"}], ("schema", "type", "description")),
    ],
)
def test_render_definition_rejects_values_of_the_wrong_shape(description, type_name, things, expected):
    rejection = usecase.render_definition(description, type_name, things, "")
    assert isinstance(rejection, usecase.Rejection)
    assert (rejection.reason, rejection.keyword, rejection.location) == expected


def test_index_name_and_pattern():
    assert usecase.index_name("contract") == "contract_INDEX.md"
    index = usecase.INDEX.fullmatch("contract_INDEX.md")
    assert index is not None and index[1] == "contract" and usecase.INDEX.fullmatch("contract_INDEX_2.md") is None
