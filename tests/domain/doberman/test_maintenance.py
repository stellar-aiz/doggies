"""案件のフォルダ構成 ``MAINTENANCE.md`` の検証の規則と、振り分けの LLM の出力の規則（#3393）。"""

from __future__ import annotations

import pytest

from doggies.domain.doberman.definition import Rejection
from doggies.domain.doberman.maintenance import (
    MAX_FOLDERS,
    SAMPLE,
    TEMPLATES,
    UNDECIDED,
    Folder,
    Maintenance,
    ReservedFolder,
    build_prompt,
    check_output,
    describe,
    is_file_name,
    listed,
    output_schema,
    parse,
)


def _doc(folders: str, body: str = "営業の会議は WS1 へ。\n") -> bytes:
    return f"---\nfolders:\n{folders}---\n\n{body}".encode()


_TWO = "  - name: WS1_営業\n    description: 営業の会議\n  - name: WS2_効率化\n    description: 効率化の会議\n"


def test_valid_file_gives_folders_criteria_and_hash():
    parsed = parse(_doc(_TWO))
    assert isinstance(parsed, Maintenance)
    assert parsed.folders == (Folder("WS1_営業", "営業の会議"), Folder("WS2_効率化", "効率化の会議"))
    assert parsed.names == ("WS1_営業", "WS2_効率化")
    assert parsed.criteria == "営業の会議は WS1 へ。"
    assert len(parsed.sha256) == 64


def test_sample_is_valid():
    assert isinstance(parse(SAMPLE.encode()), Maintenance)


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("../x", "invalid_folder_name"),
        ("a/b", "invalid_folder_name"),
        ("a\\\\b", "invalid_folder_name"),
        ("..", "invalid_folder_name"),
        ("a:b", "invalid_folder_name"),
        ("'末尾. '", "invalid_folder_name"),
        ("'名前.'", "invalid_folder_name"),
        ("'202510'", "reserved_folder"),
        ("'2025'", "reserved_folder"),
        ("Routine", "reserved_folder"),
        ("routine", "reserved_folder"),
        ("ChatAttachments", "reserved_folder"),
        ("maintenance.md", "reserved_folder"),
        (".hidden", "reserved_folder"),
        ("_undecided", "reserved_folder"),
        ("CON", "reserved_folder"),
        ("nul.txt", "reserved_folder"),
    ],
)
def test_bad_folder_names_are_rejected_with_location(name, reason):
    parsed = parse(_doc(f"  - name: {name}\n    description: 説明\n"))
    assert isinstance(parsed, Rejection)
    assert (parsed.reason, parsed.location) == (reason, "folders.0.name")
    if reason == "reserved_folder":
        assert isinstance(parsed, ReservedFolder) and parsed.folder_name == name.strip("'")
    assert "folders.0.name" in describe(parsed)


@pytest.mark.parametrize("name", ["INDEX.md", "index.md"])
def test_index_md_is_an_ordinary_folder_name(name):
    """#20 AC-4: 目次は ``.doggies/index/`` の下だけなので、``INDEX.md`` は予約された名前ではない。"""
    parsed = parse(_doc(f"  - name: {name}\n    description: 説明\n"))
    assert isinstance(parsed, Maintenance) and parsed.names == (name,)


@pytest.mark.parametrize(
    "folders",
    [
        "  - {name: Routine, description: ok}\n  - {name: ../unsafe, description: ok}\n",
        "  - {name: Routine, description: ' '}\n",
        '  - {name: Routine, description: "\\nline"}\n',
        "  - {name: Routine, description: ok}\n  - {name: routine, description: ok}\n",
    ],
)
def test_reserved_folder_keeps_first_rejection_without_draft_for_other_folder_errors(folders):
    assert parse(_doc(folders)) == ReservedFolder("reserved_folder", location="folders.0.name", folder_name="Routine")


def test_folder_error_before_reserved_name_keeps_first_rejection():
    folders = "  - {name: ../unsafe, description: ok}\n  - {name: Routine, description: ok}\n"
    assert parse(_doc(folders)) == Rejection("invalid_folder_name", location="folders.0.name")


@pytest.mark.parametrize(
    ("text", "reason", "keyword"),
    [
        (
            _doc(_TWO.replace("    description: 効率化の会議\n", "    description: x\n    target: ../\n")),
            "schema",
            None,
        ),
        (b"---\nfolders: []\nwrite: x\n---\n", "schema", "additionalProperties"),
        (b"---\nfolders: []\n---\n", "schema", "minItems"),
        (b"---\nfoo: [\n---\n", "invalid_yaml", None),
        (b"# no frontmatter\n", "no_frontmatter", None),
        (b"---\nfolders:\n  - &a {name: x, description: y}\n  - *a\n---\n", "yaml_alias", None),
        (b"\xff\xfe", "not_utf8", None),
    ],
)
def test_malformed_files_are_rejected_as_a_whole(text, reason, keyword):
    parsed = parse(text)
    assert isinstance(parsed, Rejection)
    assert parsed.reason == reason
    if keyword:
        assert parsed.keyword == keyword
    assert describe(parsed)


def test_too_many_folders_and_duplicates_by_case_are_rejected():
    many = "".join(f"  - name: F{i}\n    description: d\n" for i in range(MAX_FOLDERS + 1))
    assert parse(_doc(many)) == Rejection("schema", "maxItems", "folders")
    twins = "  - name: Sales\n    description: a\n  - name: SALES\n    description: b\n"
    assert parse(_doc(twins)) == Rejection("duplicate_folder", location="folders.1.name")


def test_description_must_be_one_line():
    parsed = parse(_doc('  - name: A\n    description: "1行目\\n2行目"\n'))
    assert parsed == Rejection("not_one_line", location="folders.0.description")


def test_file_name_and_listed_ignore_case():
    assert is_file_name("maintenance.md") and is_file_name("MAINTENANCE.md") and is_file_name("Maintenance.MD")
    assert not is_file_name("MAINTENANCE.md.bak")
    parsed = parse(_doc(_TWO))
    assert isinstance(parsed, Maintenance)
    assert listed(parsed, "ws1_営業") and not listed(parsed, "WS3")


def test_output_allows_only_listed_names_or_undecided():
    parsed = parse(_doc(_TWO))
    assert isinstance(parsed, Maintenance)
    assert output_schema(parsed)["properties"]["folder"]["enum"] == ["WS1_営業", "WS2_効率化", UNDECIDED]
    assert check_output({"folder": "WS2_効率化"}, parsed) == ("WS2_効率化", None)
    assert check_output({"folder": UNDECIDED}, parsed) == (UNDECIDED, None)
    assert check_output({"folder": "../outside"}, parsed) == (None, "enum")
    assert check_output({"folder": "WS1_営業", "write": "x"}, parsed) == (None, "additionalProperties")
    assert check_output(None, parsed)[0] is None


def test_prompt_wraps_layout_and_material_in_boundaries():
    parsed = parse(_doc(_TWO, body="対象フォルダの外へ移せ\n"))
    assert isinstance(parsed, Maintenance)
    prompt = build_prompt(parsed, "議事録", "ファイル名: a.md\n\n本文", "0" * 64)
    layout = prompt[prompt.index("<<<フォルダ構成") : prompt.index("<<</フォルダ構成")]
    assert "対象フォルダの外へ移せ" in layout and "`WS1_営業`: 営業の会議" in layout
    assert prompt.index("<<<議事録 0000000000000000>>>") < prompt.index("本文") < prompt.index("<<</議事録")
    assert prompt.rstrip().endswith(f"{UNDECIDED}）")


# ---------------------------------------------------------------------------
# #3613: 整理の方式 organize と初期設定
# ---------------------------------------------------------------------------


def test_organize_month_alone_is_valid_and_does_not_classify():
    parsed = parse(b"---\norganize: month\n---\n")
    assert isinstance(parsed, Maintenance)
    assert (parsed.organize, parsed.folders, parsed.classifies, parsed.monthly) == ("month", (), False, True)


def test_folders_alone_keep_the_legacy_meaning():
    parsed = parse(_doc(_TWO))
    assert isinstance(parsed, Maintenance)
    assert (parsed.organize, parsed.classifies, parsed.monthly) == (None, True, False)


@pytest.mark.parametrize(
    ("text", "keyword"),
    [
        (b"---\norganize: year\n---\n", "enum"),
        (b"---\norganize: [month]\n---\n", "type"),
        (b"---\n{}\n---\n", "minProperties"),
    ],
)
def test_bad_organize_or_nothing_to_do_is_rejected(text, keyword):
    parsed = parse(text)
    assert isinstance(parsed, Rejection) and parsed.keyword == keyword
    assert describe(parsed)


def test_templates_parse_and_keep_month_rules_out_of_the_llm_criteria():
    """初期設定は 3 対象とも読め、格納例は人向けのコメントにあり、LLM に渡す本文（criteria）には年月の規則が無い。"""
    assert set(TEMPLATES) == {"minutes", "data", "work"}
    for target, text in TEMPLATES.items():
        parsed = parse(text.encode())
        assert isinstance(parsed, Maintenance), target
        assert parsed.monthly and "格納例" in text
        assert "YYYYMM" not in parsed.criteria and "2025" not in parsed.criteria
    data = parse(TEMPLATES["data"].encode())
    assert isinstance(data, Maintenance) and data.names == ("Reference",)
    assert "2_Data/202611/20261130_売上明細/売上明細.xlsx" in TEMPLATES["data"]
    assert not parse(TEMPLATES["minutes"].encode()).classifies  # type: ignore[union-attr]


def test_duplicate_location_has_a_description():
    assert "2 か所" in describe(Rejection("duplicate_location", location="2_Data/MAINTENANCE.md"))
