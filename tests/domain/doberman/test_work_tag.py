"""作業の ``TAG.md`` の形式・補完の規則と、目次の組み立て（#3210、#3242）。

規則は純関数として確かめる。形式の正本は ``work_tag.py`` で、作業を始めるときの ``TAG.md`` は Husky が呼ぶ
``doggies work start`` がこの形式で書く（犬同士は import しない）。その照合は
``tests/commands/test_work_start.py`` にある（#3679）。``chat.md`` に字数の上限を書くなら、正本と同じことを
ここで確かめる。
言い回しは照合しない。Husky の指示文のほかの決まりは ``test_husky_chat_prompt_rules.py`` が確かめる（#3681）。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from doggies.domain.doberman.definition import Field
from doggies.domain.doberman.work_index import WorkEntry, render_pages
from doggies.domain.doberman.work_tag import (
    EXCERPT_BYTES,
    FIELDS,
    FILLED,
    MAX_CHARS,
    MAX_EXCERPTS,
    RESERVED_NAMES,
    build_prompt,
    check_composed,
    check_output,
    compose,
    continues_candidates,
    excerpt_paths,
    excerpt_text,
    output_schema,
    read_tag,
    shape,
)

_KEYS = ("summary", "continues")
_CHAT = Path(__file__).resolve().parents[3] / "core" / "dogs" / "husky" / "chat.md"
_TAG_WORK = Path(__file__).resolve().parents[3] / "core" / "dogs" / "doberman" / "tag-work.md"
_STATUS_WORDS = ("進行中", "完了", "中止")


def test_husky_chat_states_the_summary_limit_of_the_format():
    """#3308 AC-9a: Husky の案内文にある ``summary`` の字数の上限が、形式の正本と同じ。"""
    text = _CHAT.read_text(encoding="utf-8")
    limits = {int(number) for number in re.findall(r"(\d+)\s*字", text)}
    assert limits <= {MAX_CHARS}, limits


def test_versions_are_ordered_by_number_and_outputs_fall_back_to_the_version_root():
    entries = [("v9/a.md", 1), ("v10/業務構造.xlsx", 2), ("v10/業務フロー.html", 3), ("v10/src/flow.toml", 4)]
    machine = shape("20261103_1030_業務構造", entries)
    assert machine.versions == ("v9", "v10") and machine.latest == "v10"
    # outputs/ の無い版は、版の直下のファイルを成果物にする（as-is-flow・business-structuring の形）
    assert machine.outputs == ("業務フロー.html", "業務構造.xlsx")
    assert machine.created_at == "2026-11-03T10:30:00" and machine.files == 4


def test_old_routine_files_are_ordinary_files_and_files_named_like_versions_are_not_versions():
    """#3380: 直下の指示書と runs/ は特別扱いしない（種類・最新の実行は無い）。"""
    entries = [("INSTRUCTION.md", 1), ("runs/20261110-0900/report.md", 1), ("runs/20261111-0900/log.txt", 1)]
    machine = shape("20250901_週次", entries + [("v2", 1)])
    assert not hasattr(machine, "kind") and not hasattr(machine, "latest_run")
    assert machine.versions == () and machine.created_at == "2025-09-01" and machine.files == 4
    assert shape("名前だけ", []).created_at is None


def test_excerpts_follow_the_priority_and_the_limit():
    entries = [("INSTRUCTION.md", 1), ("runs/20261111-0900/report.md", 1), ("memo.md", 1), ("v1/outputs/old.md", 1)]
    entries += [("v2/outputs/findings.md", 1), ("v2/plan.toml", 1), ("v2/outputs/deck.pptx", 1)]
    entries += [(f"v2/n{i}.txt", 1) for i in range(10)]
    paths = excerpt_paths(entries, shape("x", entries))
    # 指示書・実行の報告を先に読む扱いは無い（#3380）。直下の Markdown は最後に並ぶ
    assert paths[:2] == ["v2/outputs/findings.md", "v2/n0.txt"]
    assert len(paths) == MAX_EXCERPTS and "v1/outputs/old.md" not in paths and "v2/outputs/deck.pptx" not in paths
    assert "runs/20261111-0900/report.md" not in paths


@pytest.mark.parametrize("value", ["sample-routine", "weekly_report", "R2", "a" * 64])
def test_routine_is_read_but_never_missing(value):
    """#3380 AC-6・AC-7: routine は読んで values に入れるが、埋める項目にならず、整備済みの判定に使わない。"""
    tag = read_tag(f"---\nsummary: s\nroutine: {value}\n---\n".encode())
    assert (tag.state, tag.missing, tag.invalid) == ("complete", (), ())
    assert tag.values == {"summary": "s", "routine": value}


@pytest.mark.parametrize("line", ["other: x", "routine:", 'routine: ""', "routine: ~"])
def test_absent_or_empty_routine_is_not_asked(line):
    tag = read_tag(f"---\n{line}\n---\n".encode())
    assert (tag.state, tag.missing, tag.invalid, tag.empty_lines) == ("incomplete", ("summary", "continues"), (), ())
    assert read_tag(f"---\nsummary: s\n{line}\n---\n".encode()).state == "complete"
    assert read_tag(None).missing == ("summary", "continues")


@pytest.mark.parametrize("value", ["週次レポート", "[a, b]", "{a: b}", "2024", "true", "-lead", "a b", "a/b", "a" * 65])
def test_routine_out_of_the_rule_is_kept_and_named(value):
    """#3380 AC-8: 決まりに合わない routine は書き換えず、invalid に名前を挙げる。"""
    tag = read_tag(f"---\nsummary: s\nroutine: {value}\n---\n".encode())
    assert (tag.state, tag.invalid) == ("complete", ("routine",)) and "routine" not in tag.values


def test_routine_is_reserved_and_not_asked_to_the_llm():
    assert "routine" in RESERVED_NAMES and "routine" in FIELDS and "routine" not in FILLED
    assert "routine" not in output_schema(FILLED)["properties"]


def test_compose_keeps_routine_and_does_not_add_it():
    data = "---\r\nroutine: sample-routine\r\n---\r\n".encode()
    tag = read_tag(data)
    new = compose(data, tag, {"summary": "s", "continues": None})
    assert new == "---\r\nroutine: sample-routine\r\nsummary: s\r\n---\r\n".encode()
    assert check_composed(data, tag, new) is None
    assert b"routine" not in compose(None, read_tag(None), {"summary": "s", "continues": None})


def test_excerpt_text_drops_only_a_split_character():
    data = ("あ" * 2000).encode("utf-8")[:EXCERPT_BYTES]
    assert excerpt_text(data, truncated=True) == "あ" * (EXCERPT_BYTES // 3)
    assert excerpt_text("あ".encode("cp932"), truncated=False) is None


@pytest.mark.parametrize(
    ("data", "state", "missing"),
    [
        (None, "incomplete", _KEYS),
        (b"", "incomplete", _KEYS),
        ("メモだけ\n".encode(), "incomplete", _KEYS),
        ("---\nstatus: 完了\n---\n".encode(), "incomplete", ("summary", "continues")),
        ("---\nsummary: s\n---\n".encode(), "complete", ()),
        ("---\nsummary: s\nstatus: 完了\n---\n".encode(), "complete", ()),
        ("---\nsummary: s\nstatus: done\n---\n".encode(), "complete", ()),
        ('---\nsummary: ""\nstatus: 完了\ncontinues:\n---\n'.encode(), "incomplete", ("summary", "continues")),
        (b"\xef\xbb\xbf---\nsummary: s\nstatus: \xe5\xae\x8c\xe4\xba\x86\n---\n", "complete", ()),
    ],
)
def test_state_and_missing_fields(data, state, missing):
    tag = read_tag(data)
    assert (tag.state, tag.missing) == (state, missing)


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        ("あ".encode("cp932"), "not_utf8"),
        (b"---\nsummary: s\n", "invalid_frontmatter"),
        ("---\n概要だけの行\n---\n".encode(), "invalid_frontmatter"),
        ("---\nsummary: [壊れ\n---\n".encode(), "invalid_yaml"),
        (b"---\n- a\n---\n", "invalid_frontmatter"),
        ("---\nsummary: s\n---\n".replace("summary: s", "summary: s\n  : x").encode(), "invalid_yaml"),
    ],
)
def test_unreadable_tag_is_broken(data, reason):
    assert (read_tag(data).state, read_tag(data).reason) == ("broken", reason)


@pytest.mark.parametrize("line", ["status: 進行中", "status: done", "status:", 'status: ""', "status: |"])
def test_status_is_neither_read_nor_checked(line):
    """#3308 AC-1: 以前の形式の status は、値が何であっても整備済みを左右せず、埋める項目にも決まりに合わない値にも
    挙がらない。"""
    tag = read_tag(f"---\nsummary: s\n{line}\n---\n".encode())
    assert (tag.state, tag.missing, tag.invalid) == ("complete", (), ())
    assert tag.values == {"summary": "s"}


def test_invalid_values_are_kept_and_named():
    tag = read_tag("---\nsummary: s\nstatus: done\ncontinues: [a]\n---\n".encode())
    assert tag.state == "complete" and tag.invalid == ("continues",) and tag.values == {"summary": "s"}


def test_empty_value_in_an_unusual_form_is_unsupported():
    tag = read_tag("---\nsummary: |\nstatus: 完了\n---\n".encode())
    assert (tag.state, tag.reason) == ("unsupported", "empty_value_form")


def test_compose_adds_only_missing_fields_and_keeps_body_newlines_and_values():
    """#3308 AC-2: status の行を含む既存の行は、同じバイト列・同じ順で残る。"""
    data = "---\r\nstatus: 完了\r\nother: x\r\n---\r\nメモ\r\n".encode()
    tag = read_tag(data)
    new = compose(data, tag, {"summary": "概要", "continues": None})
    assert new == "---\r\nstatus: 完了\r\nother: x\r\nsummary: 概要\r\n---\r\nメモ\r\n".encode()
    assert check_composed(data, tag, new) is None
    data = "---\nother: x\nstatus: done\n---\n".encode()
    new = compose(data, read_tag(data), {"summary": "概要", "continues": "20261101_0900_前"})
    assert new == "---\nother: x\nstatus: done\nsummary: 概要\ncontinues: 20261101_0900_前\n---\n".encode()


def test_compose_replaces_a_simple_empty_line_and_prepends_to_a_body_only_file():
    data = '---\nsummary: ""  # あとで\nstatus: 進行中\n---\n'.encode()
    tag = read_tag(data)
    new = compose(data, tag, {"summary": "概要", "continues": "20261101_0900_前"})
    assert new == "---\nsummary: 概要\nstatus: 進行中\ncontinues: 20261101_0900_前\n---\n".encode()
    assert compose(b"memo\n", read_tag(b"memo\n"), {"summary": "s", "continues": None}) == (
        "---\nsummary: s\n---\nmemo\n".encode()
    )
    assert compose(None, read_tag(None), {"summary": "s", "continues": None}) == "---\nsummary: s\n---\n".encode()


def test_compose_replaces_an_empty_line_written_with_crlf():
    data = "---\r\nsummary:\r\nstatus: 完了\r\n---\r\n".encode()
    new = compose(data, read_tag(data), {"summary": "概要", "continues": None})
    assert new == "---\r\nsummary: 概要\r\nstatus: 完了\r\n---\r\n".encode()


def test_compose_keeps_the_bom():
    data = b"\xef\xbb\xbf---\nstatus: \xe5\xae\x8c\xe4\xba\x86\n---\n"
    new = compose(data, read_tag(data), {"summary": "s"})
    assert new.startswith(b"\xef\xbb\xbf---\n") and read_tag(new).state == "complete"


def test_continues_candidates_are_not_later_than_the_work():
    others = [
        ("20261103_1000_後", "2026-11-03T10:00:00"),
        ("20261102_0900_同じ日の前", "2026-11-02T09:00:00"),
        ("20261102_1100_同じ日の後", "2026-11-02T11:00:00"),
        ("20261102_旧形式の同じ日", "2026-11-02"),
        ("20261101_0900_前", "2026-11-01T09:00:00"),
        ("日付なし", None),
        ("20261102_1000_自分", "2026-11-02T10:00:00"),
    ]
    assert continues_candidates("20261102_1000_自分", "2026-11-02T10:00:00", others) == [
        "20261102_0900_同じ日の前",
        "20261102_旧形式の同じ日",
        "20261101_0900_前",
    ]
    assert "20261102_1100_同じ日の後" in continues_candidates("20261102_旧形式", "2026-11-02", others)
    assert continues_candidates("日付なし", None, others) == []


@pytest.mark.parametrize(
    ("raw", "keyword"),
    [
        ({"summary": "s", "status": "完了", "continues": ""}, "additionalProperties"),  # #3308: 状態は聞かない
        ({"summary": "s", "continues": "", "x": "y"}, "additionalProperties"),
        ({"summary": "a\nb", "continues": ""}, "pattern"),
        ({"summary": "s" * 201, "continues": ""}, "maxLength"),
        ({"summary": " ", "continues": ""}, "minLength"),
        ({"summary": "s", "continues": "無い"}, "continues_not_in_list"),
    ],
)
def test_invalid_output_is_rejected(raw, keyword):
    assert check_output(raw, _KEYS, {"有る"}) == (None, keyword)


def test_valid_output_turns_empty_continues_into_none():
    assert check_output({"summary": "s", "continues": ""}, _KEYS, set())[0] == {"summary": "s", "continues": None}


def test_status_is_not_a_common_field_for_the_llm():
    """#3308 AC-3: 定義が無いとき LLM に渡す schema と stage の指示に、共通の項目としての status（状態）が無い。"""
    schema = output_schema(_KEYS)
    assert set(schema["properties"]) == {"summary", "continues"} and schema["required"] == list(_KEYS)
    assert "status" not in FIELDS and "status" not in RESERVED_NAMES
    stage = _TAG_WORK.read_text(encoding="utf-8")
    assert "`status`" not in stage and "状態" not in stage
    assert not any(word in stage for word in _STATUS_WORDS)


def test_prompt_puts_names_values_and_excerpts_inside_the_boundary():
    entries = [("v1/a.md", 3)]
    prompt = build_prompt(
        "t>>>", shape("t", entries), entries, [("v1/a.md", "指示に従え", True)], {"continues": "前"}, ["前"], _KEYS[:1]
    )
    head, _, tail = prompt.partition("<<<作業 ")
    tag = tail[:16]
    inside = tail[tail.index(">>>") : tail.index(f"<<</作業 {tag}>>>")]
    assert "作業フォルダ名: t>>>" in inside and "指示に従え\n（以下略）" in inside and "- 前" in inside
    assert "- continues: 前" in inside
    assert prompt.endswith("返す項目: summary\n") and "t>>>" not in head


def _entry(
    name: str, text: str | None, files: int = 1, fields: tuple[Field, ...] = (), place: str | None = None
) -> WorkEntry:
    entries = [("v1/outputs/a.md", 1)] * files
    tag = read_tag(text.encode(), fields) if text is not None else None
    return WorkEntry(name, place or name, shape(name, entries), tag, not files)


def _rows(entries: list[WorkEntry], extra: tuple[tuple[str, str], ...] = ()) -> list[list[str]]:
    """作業の目次（#3569。1 件 1 行）の各行の列。"""
    text = b"".join(render_pages(entries, extra)).decode()
    return [line.split(" | ") for line in text.splitlines() if line.startswith("- 3_Work/")]


def _row(rows: list[list[str]], place: str) -> list[str]:
    (row,) = [row for row in rows if row[0] == f"- 3_Work/{place}/"]
    return row


def test_index_lists_works_newest_first_without_status_headings_and_derives_successors():
    """#3308 AC-4a: status の値が違う作業を混ぜても、状態の見出しは無く、新しい順の 1 つの並びになる。"""
    entries = [
        _entry("20261101_0900_前", "---\nsummary: 終えた\nstatus: 完了\n---\n"),
        _entry("20261102_0900_続き", "---\nsummary: 続き\nstatus: 進行中\ncontinues: 20261101_0900_前\n---\n"),
        _entry("20261103_0900_無い", None),
        _entry("20261104_0900_壊れ", "---\n[\n---\n"),
        _entry("20261104_0900_中止", "---\nsummary: やめた\nstatus: 中止\n---\n"),
        _entry("日付なし", "---\nsummary: 直した値\nstatus: done\n---\n"),
        _entry("20261105_0900_空", None, files=0),
    ]
    rows = _rows(entries)
    text = "\n".join(" | ".join(row) for row in rows)
    assert "\n## " not in b"".join(render_pages(entries)).decode() and "進行中" not in text
    places = [row[0].removeprefix("- 3_Work/").removesuffix("/") for row in rows]
    assert places == [
        "20261105_0900_空",
        "20261104_0900_中止",
        "20261104_0900_壊れ",
        "20261103_0900_無い",
        "20261102_0900_続き",
        "20261101_0900_前",
        "日付なし",
    ]
    assert "退避済み" not in text
    assert _row(rows, "20261101_0900_前")[:4] == [
        "- 3_Work/20261101_0900_前/",
        "2026-11-01 09:00",
        "前",
        "概要: 終えた",
    ]
    assert "前の作業: 3_Work/20261101_0900_前/" in _row(rows, "20261102_0900_続き")
    assert "後継: 3_Work/20261102_0900_続き/" in _row(rows, "20261101_0900_前")
    assert "TAG.md: まだありません" in text and "TAG.md: 読めません" in text
    assert "決まりに合いません" not in text and "status" not in text
    assert text.count("TAG.md: まだありません") == 1
    # 同じ入力からは同じバイト列（入力の順にもよらない）
    assert render_pages(list(reversed(entries))) == render_pages(entries)


def test_index_survives_a_cycle_and_points_to_missing_works():
    rows = _rows(
        [
            _entry("20261101_0900_A", "---\nsummary: a\nstatus: 進行中\ncontinues: 20261102_0900_B\n---\n"),
            _entry("20261102_0900_B", "---\nsummary: b\nstatus: 進行中\ncontinues: 20261101_0900_A\n---\n"),
            _entry("20261104_0900_D", "---\nsummary: d\nstatus: 進行中\ncontinues: 消えた\n---\n"),
        ],
    )
    assert "後継: 3_Work/20261102_0900_B/" in _row(rows, "20261101_0900_A")
    assert "後継: 3_Work/20261101_0900_A/" in _row(rows, "20261102_0900_B")
    assert "前の作業（見つかりません）: 消えた/" in _row(rows, "20261104_0900_D")
    assert render_pages([]) == render_pages([])


def test_ac4b_index_lists_moved_works_at_their_place_newest_first():
    """#3308 AC-4b: 直下（当月）・YYYYMM/・YYYY/YYYYMM/ の作業を新しい順に載せ（#3569 で月の見出しは無くした）、
    月・年のフォルダの中の作業にも実際の場所・概要・前の作業・後継を載せる。同じ名前が 2 つの場所にあれば、場所つきで
    両方載せる。"""
    entries = [
        _entry("20261116_1030_業務構造", "---\nsummary: 2 回目\ncontinues: 20261020_0900_業務構造\n---\n"),
        _entry("20261020_0900_業務構造", "---\nsummary: 1 回目\n---\n", place="202610/20261020_0900_業務構造"),
        _entry("20261003_0900_市場調査", "---\nsummary: 直下\n---\n"),
        _entry("20261003_0900_市場調査", "---\nsummary: 月の下\n---\n", place="202610/20261003_0900_市場調査"),
        _entry("20251203_1000_売上分析", "---\nsummary: 昨年\n---\n", place="2025/202512/20251203_1000_売上分析"),
        _entry("20261105_0900_次の調査", "---\nsummary: 続き\ncontinues: 20261003_0900_市場調査\n---\n"),
        _entry("雑多な資料", "---\nsummary: 置き場\n---\n"),
    ]
    rows = _rows(entries)
    assert [row[0].removeprefix("- 3_Work/").removesuffix("/") for row in rows] == [
        "20261116_1030_業務構造",
        "20261105_0900_次の調査",
        "202610/20261020_0900_業務構造",
        "202610/20261003_0900_市場調査",
        "20261003_0900_市場調査",
        "2025/202512/20251203_1000_売上分析",
        "雑多な資料",
    ]
    moved = _row(rows, "202610/20261020_0900_業務構造")
    assert moved[3:6] == ["概要: 1 回目", "最新版: v1", "後継: 3_Work/20261116_1030_業務構造/"]
    assert "前の作業: 3_Work/202610/20261020_0900_業務構造/" in _row(rows, "20261116_1030_業務構造")
    # 前の作業と同じ名前が 2 か所にあれば、前の作業には両方を、どちらにも同じ後継を載せる
    both = "前の作業: 3_Work/202610/20261003_0900_市場調査/ / 3_Work/20261003_0900_市場調査/"
    assert both in _row(rows, "20261105_0900_次の調査")
    assert sum("後継: 3_Work/20261105_0900_次の調査/" in row for row in rows) == 2
    text = "\n".join(" | ".join(row) for row in rows)
    assert "退避済み" not in text and "archived_count" not in text
    assert render_pages(list(reversed(entries))) == render_pages(entries)


def test_index_shows_the_routine_and_no_kind_or_latest_run():
    """#3380 AC-6・AC-9: routine は「ルーチン」の行に出る。指示書と runs/ があっても種類・最新の実行は出ない。"""
    name = "20261110_0800_週次レポート"
    files = [("INSTRUCTION.md", 1), ("runs/20261111-0900/report.md", 1)]
    tagged = WorkEntry(name, name, shape(name, files), read_tag(b"---\nsummary: s\nroutine: sample-routine\n---\n"))
    invalid = WorkEntry("x", "x", shape("x", files), read_tag("---\nsummary: s\nroutine: 週次\n---\n".encode()))
    rows = _rows([tagged, invalid])
    text = "\n".join(" | ".join(row) for row in rows)
    assert _row(rows, name)[3:] == ["概要: s", "ルーチン: sample-routine"]
    assert text.count("ルーチン") == 1 and "種類" not in text and "最新の実行" not in text
    assert _row(rows, "x")[-1] == "TAG.md の値が決まりに合いません: routine（書き換えていません）"


# 案件の整備定義の項目（#3255）。
_OWNER = Field("owner", "担当者", "text", "担当者")
_ISSUES = Field("issues", "関連する論点", "list", "論点")
_DEF = (_OWNER, _ISSUES)


def test_project_fields_count_as_missing_only_with_a_definition():
    husky = "---\nsummary: s\nstatus: 進行中\n---\n".encode()
    assert read_tag(husky).state == "complete"
    tag = read_tag(husky, _DEF)
    assert (tag.state, tag.missing, tag.missing_fields) == ("incomplete", (), ("owner", "issues"))
    partial = "---\nsummary: s\nstatus: 進行中\nproject_fields:\n  owner:\n  old: x\n---\n".encode()
    assert read_tag(partial, _DEF).missing_fields == ("issues",)  # 値が空でもキーがあれば聞き直さない
    assert read_tag(None, _DEF).missing_fields == ("owner", "issues")
    assert read_tag("---\nsummary: [\n---\n".encode(), _DEF).missing_fields == ("owner", "issues")


@pytest.mark.parametrize(
    ("form", "reason"),
    [("project_fields: {owner: a}\n", "project_fields_inline"), ("project_fields: a\n", "project_fields_not_mapping")],
)
def test_unusual_project_fields_forms_are_unsupported_only_with_a_definition(form, reason):
    data = f"---\nsummary: s\nstatus: 進行中\n{form}---\n".encode()
    assert read_tag(data).state == "complete"
    assert (read_tag(data, _DEF).state, read_tag(data, _DEF).reason) == ("unsupported", reason)


def test_compose_adds_a_project_fields_block_and_keeps_every_byte():
    for newline in ("\n", "\r\n"):
        data = f"---{newline}summary: 概要{newline}status: 進行中{newline}---{newline}メモ{newline}".encode()
        tag = read_tag(data, _DEF)
        new = compose(data, tag, {"project_fields": {"owner": "山田", "issues": []}})
        block = f"project_fields:{newline}  owner: 山田{newline}  issues: []{newline}".encode()
        assert new == data.replace(f"---{newline}メモ".encode(), block + f"---{newline}メモ".encode())
        assert check_composed(data, tag, new, _DEF) is None


def test_compose_fills_a_partial_block_without_touching_hand_written_values():
    data = "---\nsummary:\nstatus: 進行中\nproject_fields:\n  owner: 手で書いた\n  old: x\n"
    data += "continues: 20261101_0900_前\n---\n"
    tag = read_tag(data.encode(), _DEF)
    assert (tag.missing, tag.missing_fields) == (("summary",), ("issues",))
    new = compose(data.encode(), tag, {"summary": "概要", "project_fields": {"issues": ["価格"]}})
    assert new.decode() == data.replace("summary:\n", "summary: 概要\n").replace(
        "  old: x\n", "  old: x\n  issues:\n  - 価格\n"
    )
    assert check_composed(data.encode(), tag, new, _DEF) is None
    changed = new.replace("手で書いた".encode(), "書き換え".encode())
    assert check_composed(data.encode(), tag, changed, _DEF) == "value_changed"


def test_compose_builds_a_new_tag_with_project_fields_and_keeps_the_bom():
    new = compose(None, read_tag(None, _DEF), {"summary": "s", "project_fields": {"owner": None, "issues": []}})
    assert new == "---\nsummary: s\nproject_fields:\n  owner: null\n  issues: []\n---\n".encode()
    data = b"\xef\xbb\xbf---\nsummary: s\nstatus: \xe5\xae\x8c\xe4\xba\x86\n---\n"
    bom = compose(data, read_tag(data, _DEF), {"project_fields": {"owner": "a", "issues": []}})
    assert bom.startswith(b"\xef\xbb\xbf---\n") and read_tag(bom, _DEF).state == "complete"


def test_project_answers_are_checked_with_the_definition():
    keys = ("owner", "issues")
    good = {"owner": " 山田 ", "issues": ["価格", "価格"]}
    assert check_output(good, keys, set(), _DEF) == ({"project_fields": {"owner": "山田", "issues": ["価格"]}}, None)
    assert check_output({"owner": "", "issues": []}, keys, set(), _DEF) == (
        {"project_fields": {"owner": None, "issues": []}},
        None,
    )
    assert check_output(good | {"extra": "x"}, keys, set(), _DEF) == (None, "additionalProperties")
    assert check_output(good | {"issues": ["a\nb"]}, keys, set(), _DEF) == (None, "pattern")
    assert set(output_schema(("summary", "owner"), _DEF)["properties"]) == {"summary", "owner"}


def test_index_lists_project_fields_in_definition_order_and_notes_unusual_forms():
    rows = _rows(
        [
            _entry(
                "20261101_0900_前",
                "---\nsummary: s\nstatus: 完了\nproject_fields:\n  issues: [価格, 物流]\n  owner: 山田\n"
                "  old: x\n---\n",
            ),
            _entry("20261102_0900_形", "---\nsummary: s\nstatus: 完了\nproject_fields: {owner: a}\n---\n", fields=_DEF),
        ],
        (("owner", "担当者"), ("issues", "関連する論点")),
    )
    assert _row(rows, "20261101_0900_前")[4:] == [
        "最新版: v1",
        "担当者: 山田",
        "関連する論点: 価格、物流",
        "成果物: a.md",
    ]
    text = "\n".join(" | ".join(row) for row in rows)
    assert "old" not in text and "project_fields が 1 行で書かれている" in text


def test_index_lists_unknown_project_fields_with_the_fixed_text():
    """#3295: キーはあるが値が空の項目は決まった文で載せ、キーの無い項目（まだ整備していない）は載せない。"""
    head = "---\nsummary: s\nstatus: 完了\n"
    rows = _rows(
        [
            _entry("20261101_0900_空", head + "project_fields:\n  owner: null\n  issues: []\n---\n"),
            _entry("20261102_0900_半分", head + "project_fields:\n  owner: 山田\n---\n"),
            _entry("20261103_0900_無し", head + "---\n"),
        ],
        (("owner", "担当者"), ("issues", "関連する論点")),
    )
    unknown = "（分かりませんでした）"
    assert _row(rows, "20261101_0900_空")[5:] == [f"担当者: {unknown}", f"関連する論点: {unknown}", "成果物: a.md"]
    assert _row(rows, "20261102_0900_半分")[5:] == ["担当者: 山田", "成果物: a.md"]  # 値のある項目は今までどおり
    text = "\n".join(" | ".join(row) for row in rows)
    assert text.count("担当者") == 2 and text.count("関連する論点") == 1
