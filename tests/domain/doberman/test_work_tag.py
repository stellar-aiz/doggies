"""作業の ``TAG.md`` の形式・補完の規則と、目次の組み立て（#3210、#3242）。

規則は純関数として確かめる。作業の目次は Issue #90 から型の定義に合うタグで作る（``test_doberman_tags.py``）。
形式の正本は ``work_tag.py`` で、作業を始めるときの ``TAG.md`` は Husky が呼ぶ
``doggies work start`` がこの形式で書く（犬同士は import しない）。その照合は
``tests/commands/test_work_start.py`` にある（#3679）。``chat.md`` に字数の上限を書くなら、正本と同じことを
ここで確かめる。
言い回しは照合しない。Husky の指示文のほかの決まりは ``test_husky_chat_prompt_rules.py`` が確かめる（#3681）。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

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
    # outputs/ の無い版は、版の直下のファイルを成果物にする（business-structuring の形）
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
