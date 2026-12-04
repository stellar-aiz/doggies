"""ユースケースの目次の定義・当て方・組み立て（#3351）。"""

from __future__ import annotations

import pytest

from doggies.domain.doberman import data_tag, index_page, minutes_index, work_index, work_tag
from doggies.domain.doberman import usecase_index as usecase
from doggies.domain.doberman.data_tag import Row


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


def _tag(summary: str, rows: list[Row], **values: object) -> data_tag.Tag:
    data = data_tag.compose(
        {"summary": summary, "topic": "話題", "received_from": "不明", **values},
        values.get("project_fields"),  # type: ignore[arg-type]
        len(rows),
        "lines",
        "0" * 16,
        {},
        "run",
        [row.render() for row in rows],
        {"read": len(rows)},
    )
    tag = data_tag.read_tag(data)
    assert tag.problem is None
    return tag


def _found(definition: usecase.Usecase, tags: dict[str, data_tag.Tag]) -> list[str]:
    candidates = [
        usecase.candidate("data", path, f"- 2_Data/{path}", [path, *tag.texts()]) for path, tag in tags.items()
    ]
    return [item.path for item in usecase.hits(definition, candidates)]


def test_parse_reads_the_definition():
    parsed = _parse(_CONTRACT)
    assert parsed.description == "契約の条件を確かめるときに見る物"
    assert parsed.conditions == (usecase.Condition("data", ("契約", "覚書", "約款"), (), ("雛形",)),)
    assert parsed.guide.startswith("契約書の本体")


def test_ac2_terms_only_in_a_file_row_still_hit():
    plain = Row("a.pdf", "文書・報告書", "取引先との覚書の写し", "a" * 16)
    tags = {"x/": _tag("フォルダの概要", [plain]), "y/": _tag("フォルダの概要", [Row("b.pdf", None, "別物", "b" * 16)])}
    assert _found(_parse(_CONTRACT), tags) == ["x/"]


def test_folder_name_only_hits():
    tags = {"20250101_契約/": _tag("概要", [Row("a.pdf", None, "別物", "a" * 16)])}
    assert _found(_parse(_CONTRACT), tags) == ["20250101_契約/"]


def test_machine_fields_and_basis_are_not_matched():
    words = _definition("description: d\nfind:\n  - target: data\n    any: [本文を読んだ, 文書・報告書の, lines]\n")
    tags = {"x/": _tag("概要", [Row("a.pdf", "文書・報告書", "別物", "a" * 16)])}
    assert _found(_parse(words), tags) == []


def test_project_fields_and_received_from_are_matched():
    words = _definition("description: d\nfind:\n  - target: data\n    all: [東雲, 監査]\n")
    tags = {"x/": _tag("概要", [], received_from="東雲電力", project_fields={"phase": ["監査"]})}
    assert _found(_parse(words), tags) == ["x/"]


def test_ac3_all_none_width_and_case():
    rows = [Row("Ｐｌａｎ.xlsx", None, "ﾃｽﾄ の計画", "a" * 16)]
    tags = {"x/": _tag("年度 計画", rows), "y/": _tag("年度 計画 雛形", rows), "z/": _tag("年度", [])}
    found = _parse(
        _definition("description: d\nfind:\n  - target: data\n    all: [plan, テスト, 年度]\n    none: [雛形]\n")
    )
    assert _found(found, tags) == ["x/"]


def test_all_needs_every_term_and_terms_do_not_cross_values():
    tags = {"x/": _tag("契約", [Row("書.pdf", None, "", "a" * 16)])}
    assert _found(_parse(_definition("description: d\nfind:\n  - target: data\n    all: [契約書]\n")), tags) == []
    assert _found(_parse(_definition("description: d\nfind:\n  - target: data\n    all: [契約, 書.pdf]\n")), tags) == [
        "x/"
    ]


def test_any_condition_of_several_is_enough():
    data = _definition("description: d\nfind:\n  - target: data\n    any: [甲]\n  - target: data\n    any: [乙]\n")
    tags = {"a/": _tag("甲", []), "b/": _tag("乙", []), "c/": _tag("丙", [])}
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


def _minutes(path: str, frontmatter: str, extra: tuple[tuple[str, str], ...] = ()) -> minutes_index.MinutesEntry:
    return minutes_index.parse_minutes(path, path.rsplit("/", 1)[-1], f"---\n{frontmatter}---\n本文\n", extra)


def _work(place: str, tag: str, files: list[str]) -> work_index.WorkEntry:
    name = place.rsplit("/", 1)[-1]
    shape = work_tag.shape(name, [(path, 1) for path in files])
    return work_index.WorkEntry(name, place, shape, work_tag.read_tag(tag.encode()), not files)


def _minutes_candidates(entries: list[minutes_index.MinutesEntry]) -> list[usecase.Candidate]:
    return [
        usecase.candidate("minutes", entry.path, line, minutes_index.texts(entry))
        for entry, line, _ in minutes_index.index_lines(entries)
    ]


def _work_candidates(entries: list[work_index.WorkEntry], extra=()) -> list[usecase.Candidate]:
    return [
        usecase.candidate("work", entry.place, line, work_index.texts(entry, extra))
        for entry, line, _ in work_index.index_lines(entries, extra)
    ]


def _hit_paths(text: str, candidates: list[usecase.Candidate]) -> list[str]:
    return [item.path for item in usecase.hits(_parse(_definition(text)), candidates)]


def test_minutes_words_hit_place_title_fields_and_agenda_but_not_dates_or_the_unknown_mark():
    extra = (("phase", "フェーズ"),)
    entries = [
        _minutes("2026/202611/20261101_1000_a.md", "title: 定例\nparticipants: [甲]\nagenda: 予算\n", extra),
        _minutes(
            "20261102_1000_週次.md", "title: 別\nsource_type: live_meeting\nproject_fields:\n  phase: 要件\n", extra
        ),
        _minutes("20261103_1000_c.md", "title: 別\nproject_fields:\n  phase:\n", extra),
    ]
    found = _minutes_candidates(entries)
    assert _hit_paths("description: d\nfind:\n  - target: minutes\n    any: [定例]\n", found) == [entries[0].path]
    for word, expected in (("甲", [0]), ("予算", [0]), ("週次", [1]), ("会議", [1]), ("要件", [1]), ("2026/", [0])):
        hit = _hit_paths(f"description: d\nfind:\n  - target: minutes\n    any: ['{word}']\n", found)
        assert hit == [entries[i].path for i in expected], word
    for word in ("2026-11-01", "分かりませんでした", "1_Communication", "本文"):
        assert _hit_paths(f"description: d\nfind:\n  - target: minutes\n    any: ['{word}']\n", found) == [], word


def test_work_words_hit_name_summary_routine_fields_and_outputs_but_not_versions_or_neighbours():
    extra = (("client", "顧客"),)
    entries = [
        _work("20261101_0900_調査", "---\nsummary: 市場の整理\nroutine: weekly\n---\n", ["v2/outputs/結果.xlsx"]),
        _work(
            "202610/20261005_0900_提案",
            "---\nsummary: 別\ncontinues: 20261101_0900_調査\nproject_fields:\n  client: 甲社\n---\n",
            ["v1/x.pptx"],
        ),
    ]
    found = _work_candidates(entries, extra)
    research, proposal = "20261101_0900_調査", "202610/20261005_0900_提案"
    for word, expected in (("調査", research), ("市場", research), ("weekly", research), ("結果.xlsx", research),
                           ("甲社", proposal), ("202610/", proposal)):  # fmt: skip
        assert _hit_paths(f"description: d\nfind:\n  - target: work\n    any: ['{word}']\n", found) == [expected], word
    for word in ("v2", "最新版", "後継", "前の作業", "3_Work", "2026-11-01"):
        assert _hit_paths(f"description: d\nfind:\n  - target: work\n    any: ['{word}']\n", found) == [], word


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
            f"{data_tag.TEXTS_SCOPE}\n{minutes_index.TEXTS_SCOPE}\n{work_index.TEXTS_SCOPE}\n\n"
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


def test_index_name_and_the_old_continued_pages():
    assert usecase.index_name("contract") == "contract_INDEX.md"
    pattern = usecase.old_page_pattern("contract")
    old = pattern.fullmatch("Contract_INDEX_2.md")
    assert pattern.fullmatch("contract_INDEX.md") is None and old is not None and old[1] == "2"
    index = usecase.INDEX.fullmatch("contract_INDEX.md")
    assert index is not None and index[1] == "contract" and usecase.INDEX.fullmatch("contract_INDEX_2.md") is None
    old = usecase.OLD_PAGE.fullmatch("contract_INDEX_2.md")
    assert old is not None and (old[1], old[2]) == ("contract", "2")
    assert usecase.OLD_PAGE.fullmatch("ALL_INDEX.md") is None


def test_minutes_lines_at_the_limit_stay_as_in_all_index():
    """上限ぎりぎりの議事録の行も ALL_INDEX と同じ行で、1 行の上限のまま載る（#3572）。"""
    entries = [
        _minutes(f"202611{day:02d}_1000_定例.md", f"title: 定例\nagenda: {'議題' * (6000 if day % 2 else 10)}\n")
        for day in range(1, 9)
    ]
    rows = minutes_index.render(entries).decode().splitlines()
    all_rows = [line for line in rows if line.startswith("- ")]
    guide = "案内。" * 600
    long_head = _definition(f"description: {'題' * 100}\nfind:\n  - target: minutes\n    any: [定例]\n", guide)
    parsed = _parse(long_head, "a" * 64)
    text = usecase.render(parsed, usecase.hits(parsed, _minutes_candidates(entries))).decode()
    assert all(len(line.encode()) <= index_page.MAX_LINE_BYTES for line in all_rows)
    assert [line for line in text.splitlines() if line.startswith("- ")] == all_rows
