"""ユースケースの目次の定義・当て方・組み立て（#3351）。"""

from __future__ import annotations

import pytest

from doggies.domain.common.object_types import bundled_object_types
from doggies.domain.doberman import index_page
from doggies.domain.doberman import usecase_index as usecase
from doggies.domain.doberman.index_page import Row
from doggies.utils.object_id import new_id


def _definition(head: str, guide: str = "") -> bytes:
    return f"---\n{head}---\n{guide}".encode()


_CONTRACT = _definition(
    "description: 契約の条件を確かめるときに見る物\nfind:\n  - target: data\n    any: [契約, 覚書, 約款]\n"
    "    none: [雛形]\n",
    "契約書の本体は PDF が多い。\n金額は別紙の Excel にあることがある。\n",
)


def _parse(data: bytes, name: str = "contract-terms") -> usecase.Usecase:
    parsed = usecase.parse(name, data)
    assert isinstance(parsed, usecase.Usecase), parsed
    return parsed


def _reason(data: bytes) -> tuple[str, str | None, str | None]:
    parsed = usecase.parse("x", data)
    assert isinstance(parsed, usecase.Rejection), parsed
    return parsed.reason, parsed.keyword, parsed.location


def _found(definition: usecase.Usecase, tags: dict[str, dict], target: str = "data") -> list[str]:
    """``{場所: タグの値}`` を目次の行にしてから当てる（Issue #90 からタグの値だけで当てる）。"""
    rows = [Row(place, {"id": f"data_{n:026d}"} | values) for n, (place, values) in enumerate(tags.items())]
    candidates = [usecase.candidate(target, row.location, f"- {row.location}", usecase.texts(row)) for row in rows]
    return [item.path for item in usecase.hits(definition, candidates)]


def test_parse_reads_the_definition():
    parsed = _parse(_CONTRACT)
    assert parsed.description == "契約の条件を確かめるときに見る物"
    assert parsed.conditions == (usecase.Condition("data", ("契約", "覚書", "約款"), (), ("雛形",)),)
    assert parsed.guide.startswith("契約書の本体")


def test_location_name_and_topics_hit():
    tags = {
        "2_Data/20250101_契約/": {"name": "a"},
        "2_Data/x/": {"name": "取引先との覚書の写し"},
        "2_Data/y/": {"name": "別物", "topics": ["約款"]},
        "2_Data/z/": {"name": "別物"},
    }
    assert _found(_parse(_CONTRACT), tags) == ["2_Data/20250101_契約/", "2_Data/x/", "2_Data/y/"]


def test_column_names_and_the_latest_mark_are_not_matched():
    words = _definition("description: d\nfind:\n  - target: data\n    any: [topics, latest, name]\n")
    assert _found(_parse(words), {"2_Data/x/": {"name": "a", "topics": ["b"]}}) == []


def test_ac3_all_none_width_and_case():
    tags = {
        "2_Data/x/": {"name": "Ｐｌａｎ ﾃｽﾄ", "topics": ["年度"]},
        "2_Data/y/": {"name": "Ｐｌａｎ ﾃｽﾄ", "topics": ["年度", "雛形"]},
        "2_Data/z/": {"name": "年度"},
    }
    found = _parse(
        _definition("description: d\nfind:\n  - target: data\n    all: [plan, テスト, 年度]\n    none: [雛形]\n")
    )
    assert _found(found, tags) == ["2_Data/x/"]


def test_all_needs_every_term_and_terms_do_not_cross_values():
    tags = {"2_Data/x/": {"name": "契約", "topics": ["書"]}}
    assert _found(_parse(_definition("description: d\nfind:\n  - target: data\n    all: [契約書]\n")), tags) == []
    assert _found(_parse(_definition("description: d\nfind:\n  - target: data\n    all: [契約, 書]\n")), tags) == [
        "2_Data/x/"
    ]


def test_any_condition_of_several_is_enough():
    data = _definition("description: d\nfind:\n  - target: data\n    any: [甲]\n  - target: data\n    any: [乙]\n")
    tags = {"a/": {"name": "甲"}, "b/": {"name": "乙"}, "c/": {"name": "丙"}}
    assert _found(_parse(data), tags) == ["a/", "b/"]


def test_ac4_index_has_title_how_guide_hits_and_all_index():
    text = usecase.render(_parse(_CONTRACT), [usecase.candidate("data", "x/", "- 2_Data/x/ | 行", [])]).decode()
    assert text.startswith("---\ngenerated_by: doggies doberman\nusecase: contract-terms\nhits: 1\n---\n")
    assert "# 契約の条件を確かめるときに見る物\n" in text
    assert "探し方（データ）：「契約」「覚書」「約款」のどれかを含み、「雛形」を含まないタグ。\n" in text
    assert "> 契約書の本体は PDF が多い。\n> 金額は別紙の Excel にあることがある。\n" in text
    assert "当たったデータ：1 件" in text
    assert "この一覧に無い物は、.doggies/index/data/ALL_INDEX.md を検索する。" in text
    assert text.endswith("\n- 2_Data/x/ | 行\n")


def test_sentences_for_several_conditions():
    data = _definition(
        "description: d\nfind:\n  - target: data\n    all: [甲, 乙]\n    none: [丙, 丁]\n"
        "  - target: data\n    any: [戊]\n    all: [己]\n"
    )
    text = usecase.render(_parse(data), []).decode()
    assert "探し方：次のどれかに当たるタグ。\n" in text
    assert "1. データ：「甲」「乙」を全部含み、「丙」「丁」のどれも含まないタグ。\n" in text
    assert "2. データ：「戊」を含み、「己」を含むタグ。\n" in text


def test_guide_lines_cannot_pose_as_rows_or_headings():
    data = _definition("description: d\nfind:\n  - target: data\n    any: [甲]\n", "# 見出し\n\n- 2_Data/偽/ | 行\n")
    text = usecase.render(_parse(data), []).decode()
    assert "> # 見出し\n>\n> - 2_Data/偽/ | 行\n" in text
    assert "\n- 2_Data/偽/" not in text


def test_ac7_many_hits_go_into_one_file_with_the_total():
    """32,000 バイトを超えても分けない（#11）。"""
    lines = [f"- 2_Data/{n:05d}/ | " + "あ" * 100 for n in range(400)]
    found = [usecase.candidate("data", f"{n:05d}/", line, []) for n, line in enumerate(lines)]
    text = usecase.render(_parse(_CONTRACT), found)
    assert len(text) > 32_000 and text.count(b"\nhits: 400\n") == 1
    assert text.count(b"\n- 2_Data/") == 400


def test_ac8_no_hits_still_has_an_index():
    page = usecase.render(_parse(_CONTRACT), [])
    assert b"\nhits: 0\n" in page and "探し方（データ）".encode() in page


def test_ac6_same_input_same_bytes():
    found = [usecase.candidate("data", "x/", "- 2_Data/x/ | 行", [])]
    assert usecase.render(_parse(_CONTRACT), found) == usecase.render(_parse(_CONTRACT), found)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (_definition("description: d\nfind:\n  - target: data\n    any: [甲]\nextra: x\n"), "schema"),
        (_definition("description: d\nfind:\n  - target: knowledge\n    any: [甲]\n"), "schema"),
        (_definition("description: d\nfind:\n  - target: data\n    none: [甲]\n"), "terms_missing"),
        (_definition("description: d\nfind:\n  - target: data\n    any: [甲, ｶ, カ]\n"), "duplicate_term"),
        (_definition("description: d\nfind:\n  - target: data\n    any: ['  ']\n"), "blank"),
        (_definition('description: "a\\tb"\nfind:\n  - target: data\n    any: [甲]\n'), "not_one_line"),
        (_definition("description: d\nfind:\n  - target: data\n    any: [甲]\n", "あ" * 2001), "guide_too_large"),
        (_definition("description: d\nfind:\n  - target: data\n    any: [甲]\n", "a\x07b"), "guide_control"),
        (_definition("description: d\nfind: []\n"), "schema"),
        (b"no frontmatter", "no_frontmatter"),
    ],
)
def test_rejections(data, expected):
    assert _reason(data)[0] == expected


def test_ac11_eleventh_condition_is_rejected():
    head = "description: d\nfind:\n" + "".join(f"  - target: data\n    any: [語{n}]\n" for n in range(11))
    assert _reason(_definition(head)) == ("schema", "maxItems", "find")


def test_head_too_large_is_rejected():
    find = "".join(
        f"  - target: data\n    any: [{', '.join(f'{n}{m}' + 'あ' * 36 for m in range(20))}]\n" for n in range(10)
    )
    assert _reason(_definition(f"description: d\nfind:\n{find}"))[0] == "head_too_large"


def test_ac11_screen_names():
    names = ["契約", "-x", "ALL", "Dup", "dup", *(f"u{n:02d}" for n in range(21))]
    reasons = {name: (rejection.reason if rejection else None) for name, rejection in usecase.screen(names)}
    assert reasons["契約"] == "invalid_name" and reasons["-x"] == "invalid_name"
    assert reasons["ALL"] == "reserved_name"
    assert reasons["Dup"] == reasons["dup"] == "duplicate_name"
    assert [name for name, reason in reasons.items() if reason is None] == [f"u{n:02d}" for n in range(20)]
    assert reasons["u20"] == "too_many"


def test_is_index_of_needs_the_mark_and_the_name():
    page = usecase.render(_parse(_CONTRACT), []).decode()
    assert usecase.is_index_of(page, "contract-terms")
    assert not usecase.is_index_of(page, "other")
    assert not usecase.is_index_of(page.replace("generated_by: doggies doberman", "generated_by: me"), "contract-terms")


_TRICKY = [
    "yes",
    "no",
    "null",
    "~",
    "#見出し",
    "a: b",
    "- 先頭",
    "*星",
    "&amp",
    "'引用'",
    '"二重"',
    "１２３",
    "100",
    "!tag",
]


def test_render_definition_round_trips_through_parse():
    """会話の道具（#3537）が値から作った定義は、parse で同じ値に戻る（YAML に化ける語も文字列のまま）。"""
    find = [{"none": ["雛形"], "any": _TRICKY[:10], "target": "data"}, {"target": "data", "all": _TRICKY[10:]}]
    data = usecase.render_definition("題: #契約 の条件", find, "案内の 1 行目\n\n> 3 行目\n")
    assert isinstance(data, bytes)
    parsed = _parse(data)
    assert parsed.description == "題: #契約 の条件"
    assert parsed.conditions == (
        usecase.Condition("data", any=tuple(_TRICKY[:10]), none=("雛形",)),
        usecase.Condition("data", all=tuple(_TRICKY[10:])),
    )
    assert parsed.guide == "案内の 1 行目\n\n> 3 行目"
    assert data.decode().index("target") < data.decode().index("any") < data.decode().index("none")
    assert usecase.render_definition("題", find, "") == usecase.render_definition("題", find, "")
    plain = usecase.render_definition("題", find, "")
    assert isinstance(plain, bytes) and plain.endswith(b"---\n")


@pytest.mark.parametrize(
    ("description", "find", "expected"),
    [
        (
            "題",
            [{"target": "data", "any": ["甲"], "models": ["x"]}],
            ("schema", "additionalProperties", "find.0.models"),
        ),
        ("題", [{"target": "data", "any": []}], ("schema", "minItems", "find.0.any")),
        ("題", [{"target": "data", "any": [1]}], ("schema", "type", "find.0.any.0")),
        ("題", [{"target": "knowledge", "any": ["甲"]}], ("schema", "enum", "find.0.target")),
        ("題", [{"target": "data", "any": ["甲"]}] * 11, ("schema", "maxItems", "find")),
        (None, [{"target": "data", "any": ["甲"]}], ("schema", "type", "description")),
    ],
)
def test_render_definition_rejects_values_of_the_wrong_shape(description, find, expected):
    rejection = usecase.render_definition(description, find, "")
    assert isinstance(rejection, usecase.Rejection)
    assert (rejection.reason, rejection.keyword, rejection.location) == expected


# 議事録・作業の対象（#3572）


def _hit_paths(text: str, candidates: list[usecase.Candidate]) -> list[str]:
    return [item.path for item in usecase.hits(_parse(_definition(text)), candidates)]


def _candidates(target: str, rows: list[Row]) -> list[usecase.Candidate]:
    tag_type = bundled_object_types().get(target)
    assert tag_type is not None
    return [
        usecase.candidate(target, row.location, line, usecase.texts(row))
        for row, line in index_page.lines(tag_type, rows)
    ]


def test_minutes_words_hit_place_title_participants_and_topics():
    rows = [
        Row(
            "1_Communication/Minutes/2026/20261101_a.md",
            {"id": new_id("minutes"), "title": "定例", "participants": ["甲"], "topics": ["予算"]},
        ),  # fmt: skip
        Row("1_Communication/Minutes/20261102_週次.md", {"id": new_id("minutes"), "title": "別"}),
    ]
    found = _candidates("minutes", rows)
    for word, expected in (("定例", [0]), ("甲", [0]), ("予算", [0]), ("週次", [1]), ("2026/", [0])):
        hit = _hit_paths(f"description: d\nfind:\n  - target: minutes\n    any: ['{word}']\n", found)
        assert hit == [rows[i].location for i in expected], word
    for word in ("participants", "latest", "本文"):
        assert _hit_paths(f"description: d\nfind:\n  - target: minutes\n    any: ['{word}']\n", found) == [], word


def test_ac7_none_applies_only_to_the_things_of_its_own_target():
    data = [usecase.candidate("data", "x/", "- 2_Data/x/", ["契約 草案"])]
    minutes = [usecase.candidate("minutes", "m.md", "- 1_Communication/Minutes/m.md", ["契約 草案"])]
    text = (
        "description: d\nfind:\n  - target: data\n    any: [契約]\n"
        "  - target: minutes\n    any: [契約]\n    none: [草案]\n"
    )
    assert [item.path for item in usecase.hits(_parse(_definition(text)), data + minutes)] == ["x/"]


_MIXED = _definition(
    "description: 契約を確かめる\nfind:\n  - target: data\n    any: [契約]\n  - target: minutes\n    any: [契約]\n"
    "  - target: work\n    any: [契約]\n"
)


def test_ac3_mixed_targets_are_grouped_in_order_with_a_head_for_each_target():
    found = [
        usecase.candidate("data", "a/", "- 2_Data/a/ | 行", ["契約"]),
        usecase.candidate("minutes", "m.md", "- 1_Communication/Minutes/m.md | 行", ["契約"]),
        usecase.candidate("minutes", "n.md", "- 1_Communication/Minutes/n.md | 行", ["契約"]),
        usecase.candidate("work", "w", "- 3_Work/w/ | 行", ["契約"]),
    ]
    page = usecase.render(_parse(_MIXED, "contract"), usecase.hits(_parse(_MIXED, "contract"), found))
    assert page == (
        (
            "---\ngenerated_by: doggies doberman\nusecase: contract\nhits: 4\n---\n\n# 契約を確かめる\n\n"
            "探し方：次のどれかに当たるタグ。\n1. データ：「契約」を含むタグ。\n2. 議事録：「契約」を含むタグ。\n"
            "3. 作業：「契約」を含むタグ。\n"
            "言葉は、各フォルダの場所と、TAG.md の値（名前・話題など）に当てている"
            "（全角と半角、大文字と小文字は区別しない）。\n"
            "言葉は、各議事録の場所と、先頭のタグの値（題名・参加者・話題など）に当てている"
            "（全角と半角、大文字と小文字は区別しない）。\n"
            "言葉は、各作業フォルダの場所と、TAG.md の値（報告対象・話題など）に当てている"
            "（全角と半角、大文字と小文字は区別しない）。\n\n"
            "当たったデータ：1 件（1 行が 1 フォルダ）。"
            "当たったフォルダの TAG.md を読んでから、目的のファイルを開く。\n"
            "当たった議事録：2 件（1 行が 1 件）。当たった行の場所の議事録を開く。\n"
            "当たった作業：1 件（1 行が 1 作業）。当たった行の作業フォルダの TAG.md と成果物を開く。\n"
            "この一覧に無い物は、.doggies/index/data/ALL_INDEX.md を検索する。\n"
            "この一覧に無い物は、.doggies/index/minutes/ALL_INDEX.md を検索する。\n"
            "この一覧に無い物は、.doggies/index/work/ALL_INDEX.md を検索する。\n\n"
            "- 2_Data/a/ | 行\n- 1_Communication/Minutes/m.md | 行\n"
            "- 1_Communication/Minutes/n.md | 行\n- 3_Work/w/ | 行\n"
        ).encode()
    )


def test_index_name_and_pattern():
    assert usecase.index_name("contract") == "contract_INDEX.md"
    index = usecase.INDEX.fullmatch("contract_INDEX.md")
    assert index is not None and index[1] == "contract" and usecase.INDEX.fullmatch("contract_INDEX_2.md") is None


def test_long_minutes_lines_stay_as_in_all_index():
    """長い議事録の行も ALL_INDEX と同じ行のまま載る（#3572。Issue #90 から目次は行を切り詰めない）。"""
    tag_type = bundled_object_types().get("minutes")
    assert tag_type is not None
    rows = [
        Row(f"1_Communication/Minutes/202611{day:02d}_定例.md",
            {"id": new_id("minutes"), "title": "定例", "topics": ["議題" * (6000 if day % 2 else 10)]})
        for day in range(1, 9)
    ]  # fmt: skip
    page = index_page.render(
        tag_type, rows, index_page.PAGES["minutes"].title, index_page.PAGES["minutes"].intro
    ).decode()
    all_rows = [line for line in page.splitlines() if line.startswith("- ")]
    guide = "案内。" * 600
    long_head = _definition(f"description: {'題' * 100}\nfind:\n  - target: minutes\n    any: [定例]\n", guide)
    parsed = _parse(long_head, "a" * 64)
    text = usecase.render(parsed, usecase.hits(parsed, _candidates("minutes", rows))).decode()
    assert sorted(line for line in text.splitlines() if line.startswith("- ")) == sorted(all_rows)
