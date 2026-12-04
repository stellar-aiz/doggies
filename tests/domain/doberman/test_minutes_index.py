"""議事録の目次の組み立て（#3204、#3493）。ファイルを読まない純関数だけを確かめる。"""

from __future__ import annotations

import random

import pytest

from doggies.domain.doberman import index_page
from doggies.domain.doberman.minutes_index import (
    MARK,
    TRUNCATED,
    index_line,
    index_lines,
    is_generated,
    parse_minutes,
    render_pages,
)

_FRONTMATTER = """---
title: 定例会議（第3回）
started_at: '2026-10-14T10:30:00'
duration_minutes: 60
source_type: live_meeting
participants:
  - 山田
  - 佐藤
agenda: [予算, スケジュール]
language: ja
session_id: 20261014_1030
---

# 本文の題名
"""


def _entry(name: str, text: str, path: str | None = None):
    return parse_minutes(path or name, name, text)


def test_frontmatter_fields_are_listed_in_fixed_order():
    entry = _entry("20261014_1030_teirei.md", _FRONTMATTER)
    assert (entry.date, entry.time, entry.title) == ("20261014", "1030", "定例会議（第3回）")
    assert entry.fields == (("種別", "会議"), ("参加者", "山田、佐藤"))
    assert entry.agenda == "予算、スケジュール"
    assert entry.has_frontmatter and entry.problem is None


def test_null_and_empty_values_produce_no_lines():
    text = "---\ntitle: ''\nduration_minutes: null\nsource_type: ~\nparticipants: []\nagenda:\n---\n# H1 の題名\n"
    entry = _entry("20261014_1030_x.md", text)
    assert entry.fields == () and entry.agenda is None
    assert entry.title == "H1 の題名"
    assert entry.problem is None


def test_source_type_labels_and_unknown_value_passthrough():
    assert _entry("a.md", "---\nsource_type: audio_import\n---\n").fields == (("種別", "録音の取り込み"),)
    assert _entry("a.md", "---\nsource_type: transcript_import\n---\n").fields == (("種別", "文字起こしの取り込み"),)
    assert _entry("a.md", "---\nsource_type: phone\n---\n").fields == (("種別", "phone"),)


def test_title_falls_back_to_h1_then_file_name():
    assert _entry("20261001_memo.md", "前書き\n\n# 見出し #\n\n# 二つ目\n").title == "見出し"
    assert _entry("20261001_memo.md", "本文だけ\n").title == "20261001_memo"


def test_broken_frontmatter_is_reported_and_h1_after_it_is_used():
    entry = _entry("20261001_x.md", "---\ntitle: [unterminated\n# yaml comment\n---\n# 本当の題名\n")
    assert entry.problem == ("invalid_yaml", None)
    assert entry.title == "本当の題名"
    assert entry.fields == ()
    assert _entry("x.md", "---\ntitle: x\n# 題名\n").problem == ("unterminated", None)
    assert _entry("x.md", "---\n- a\n---\n").problem == ("not_mapping", None)
    assert _entry("x.md", "---\nparticipants: {a: b}\n---\n").problem == ("invalid_field", "participants")


def test_file_name_dates_are_validated():
    assert (_entry("20261399_x.md", "").date, _entry("20261014_2599_x.md", "").time) == ("", "")
    assert _entry("20261014_2024年度.md", "").time == ""
    assert _entry("memo.md", "").date == ""


def _line(entry) -> str:
    return index_line(entry)[0]


def _page_text(entries) -> str:
    return b"".join(render_pages(entries)).decode()


def test_index_is_one_line_per_minutes_newest_first_and_deterministic():
    entries = [
        _entry("memo.md", "# メモ\n"),
        _entry("20260930_0900_a.md", "# 九月\n", "2026/202609/20260930_0900_a.md"),
        _entry("20261002_kickoff.md", "# キックオフ\n", "202610/20261002_kickoff.md"),
        _entry("20261014_1030_teirei.md", _FRONTMATTER, "202610/20261014_1030_teirei.md"),
    ]
    pages = render_pages(entries)
    assert pages == render_pages(list(reversed(entries)))
    assert pages == [
        (
            "---\n"
            f"generated_by: {MARK}\n"
            "page: 1\n"
            "---\n"
            "\n"
            "# 議事録のタグの一覧（1）\n"
            "\n"
            "doggies が各議事録の先頭の項目から機械で作った一覧です。1 行が 1 件で、新しい順に並びます。"
            "探す言葉で検索し、当たった行の場所の議事録を開いてください。\n"
            "\n"
            "- 1_Communication/Minutes/202610/20261014_1030_teirei.md | 2026-10-14 10:30 | 定例会議（第3回）"
            " | 種別: 会議 | 参加者: 山田、佐藤 | 議題: 予算、スケジュール\n"
            "- 1_Communication/Minutes/202610/20261002_kickoff.md | 2026-10-02 | キックオフ\n"
            "- 1_Communication/Minutes/2026/202609/20260930_0900_a.md | 2026-09-30 09:00 | 九月\n"
            "- 1_Communication/Minutes/memo.md | 日付なし | メモ\n"
        ).encode()
    ]
    assert is_generated(pages[0].decode())


def test_no_minutes_still_makes_the_first_page():
    assert render_pages([]) == render_pages([]) and len(render_pages([])) == 1
    assert b"\n- " not in render_pages([])[0]


def test_symbols_and_newlines_keep_one_line_and_the_columns():
    """AC-5: ``|``・改行・Markdown の記号があっても 1 件 1 行で、`` | `` で切った列の数が変わらない。"""
    hostile = (
        '---\ntitle: "1. [速報]\\n# 見出し *A* <b>|x|"\n'
        "participants: [\"- 山田\\n## 偽\", '`佐藤` | 課長']\n"
        'agenda: "予算 | 体制\\r\\n- 次回"\n'
        'project_fields:\n  phase: "要件 | 定義\\n"\n---\n'
    )
    entry = parse_minutes("202610/20261014_1030_a|b.md", "20261014_1030_a|b.md", hostile, (("phase", "段 | 階"),))
    line = _line(entry)
    assert "\n" not in line and "\r" not in line
    columns = line.split(" | ")
    assert columns == [
        "- 1_Communication/Minutes/202610/20261014_1030_a\ufffdb.md",
        "2026-10-14 10:30",
        "1. [速報] # 見出し *A* <b>｜x｜",
        "参加者: - 山田 ## 偽、`佐藤` ｜ 課長",
        "段 ｜ 階: 要件 ｜ 定義",
        "議題: 予算 ｜ 体制 - 次回",
    ]
    text = _page_text([entry])
    assert text.count("\n- ") == 1  # 行は 1 つ
    assert "\\" not in text  # Markdown の記号をエスケープしない（検索で当たるように）


@pytest.mark.parametrize("count", [1_000, 3_000])
def test_ac2_many_minutes_fit_every_page_once_each_and_are_deterministic(count):
    rng = random.Random(count)
    entries = [
        _entry(
            name := f"{20200101 + day:08d}_0900_会議{day}.md",
            f"---\ntitle: 会議 {day}\nparticipants: [山田, 佐藤]\nagenda: [{'議題' * rng.randint(60, 150)}]\n---\n",
            f"{name[:4]}/{name}",
        )
        for day in range(count)
    ]
    pages = render_pages(entries)
    assert len(pages) > 1 and all(len(page) <= index_page.MAX_PAGE_BYTES for page in pages)
    rows = [line for page in pages for line in page.decode().splitlines() if line.startswith("- ")]
    assert sorted(rows) == sorted(_line(entry) for entry in entries) and len(set(rows)) == count
    shuffled = entries[:]
    rng.shuffle(shuffled)
    assert render_pages(shuffled) == pages
    assert [page.decode().split("\n", 3)[2] for page in pages] == [f"page: {n}" for n in range(1, len(pages) + 1)]


def test_a_line_longer_than_a_page_cuts_only_the_agenda_and_marks_it():
    agenda = "議題" * 6_000  # 36 KB
    entry = parse_minutes("20261014_1030_x.md", "20261014_1030_x.md", f"---\ntitle: 長い\nagenda: {agenda}\n---\n")
    line, cut = index_line(entry)
    assert cut == ("agenda",) and line.endswith(TRUNCATED)
    assert line.startswith("- 1_Communication/Minutes/20261014_1030_x.md | 2026-10-14 10:30 | 長い | 議題: 議題議題")
    pages = render_pages([entry, _entry("20261015_1000_y.md", "# 次の日\n")])
    assert all(len(page) <= index_page.MAX_PAGE_BYTES for page in pages)
    assert [cut for _, _, cut in index_lines([entry])] == [("agenda",)]
    short = parse_minutes("x.md", "20261014_1030_x.md", "---\nagenda: 短い\n---\n")
    assert index_line(short) == (
        "- 1_Communication/Minutes/x.md | 2026-10-14 10:30 | 20261014_1030_x | 議題: 短い",
        (),
    )


def test_columns_before_the_agenda_are_cut_too_so_every_page_stays_under_the_limit():
    """題名 6,000 字・参加者 6,000 字でも 1 行は 1 枚に収まる。議題の次に長い列から、列ごとに印を付けて切る。"""
    text = (
        f"---\ntitle: {'題' * 6_000}\nparticipants: [{'参' * 6_000}]\nagenda: {'議' * 6_000}\n"
        f"project_fields:\n  phase: {'段' * 3_000}\n  owner: 山田\n---\n"
    )
    entry = parse_minutes("20261014_1030_x.md", "20261014_1030_x.md", text, (("phase", "段階"), ("owner", "担当")))
    line, cut = index_line(entry)
    assert entry.keys == ("participants", "project_fields.phase", "project_fields.owner")
    assert cut == (
        "agenda",
        "title",
    )  # 議題を先に、次に長い順（題名と参加者は同じ長さで、前の列が先）。参加者は切らずに収まった
    columns = line.split(" | ")
    assert columns[:2] == ["- 1_Communication/Minutes/20261014_1030_x.md", "2026-10-14 10:30"]  # 場所と日時は切らない
    assert columns[2].startswith("題") and columns[2].endswith(TRUNCATED)
    assert columns[3] == "参加者: " + "参" * 6_000
    assert columns[4] == "段階: " + "段" * 3_000 and columns[5] == "担当: 山田" and columns[6] == f"議題: {TRUNCATED}"
    short = parse_minutes("x.md", "x.md", f"---\ntitle: {'題' * 12_000}\nagenda: 短い\n---\n")
    assert index_line(short)[1] == ("title",)  # 印より短い議題は切らない
    pages = render_pages([entry, _entry("20261015_1000_y.md", "# 次の日\n")])
    assert all(len(page) <= index_page.MAX_PAGE_BYTES for page in pages)
    assert render_pages([entry]) == render_pages([entry])


def test_generated_mark_requires_matching_frontmatter():
    assert not is_generated("")
    assert not is_generated("# 人が書いた目次\n")
    assert not is_generated("---\ngenerated_by: someone\n---\n")
    assert not is_generated("---\ngenerated_by: [broken\n---\n")
    assert is_generated(f"---\ngenerated_by: {MARK}\nminutes_count: 0\n---\n")


def test_mark_names_no_command_and_the_old_mark_is_still_generated():
    """#3407: 書く印にコマンド名を含めない。改名前の印の目次も機械が作ったものとして扱う。"""
    assert MARK == "doggies doberman"
    assert is_generated("---\ngenerated_by: doggies doberman sniff\nminutes_count: 0\n---\n")
    assert not is_generated("---\ngenerated_by: doggies doberman patrol\n---\n")
    assert not is_generated("---\ngenerated_by: [doggies doberman, doggies doberman sniff]\n---\n")


_EXTRA = (("meeting_kind", "会議の種類"), ("spoken_to", "発言の相手"))


def test_project_fields_are_listed_after_common_fields_in_definition_order():
    text = _FRONTMATTER.replace(
        "---\n\n#", "project_fields:\n  spoken_to: [課長, '*部長*']\n  meeting_kind: 定例\n  old: 消した項目\n---\n\n#"
    )
    entry = _entry("20261014_1030_teirei.md", text)
    assert entry.fields[-1] == ("参加者", "山田、佐藤")  # 定義が無ければ載せない
    entry = parse_minutes("x.md", "20261014_1030_teirei.md", text, _EXTRA)
    assert entry.fields[2:] == (("会議の種類", "定例"), ("発言の相手", "課長、*部長*"))
    assert entry.problem is None
    assert " | 会議の種類: 定例 | 発言の相手: 課長、*部長* | 議題: 予算、スケジュール" in _line(entry)


def test_unknown_project_fields_are_listed_with_the_fixed_text_and_absent_keys_are_not():
    """#3295: キーはあるが値が空（null・~・空文字・空の一覧）の項目は決まった文で載せ、キーの無い項目は載せない。"""
    extra = (*_EXTRA, ("place", "場所の種類"), ("absent", "未整備"))
    text = "---\ntitle: t\nproject_fields:\n  meeting_kind: null\n  spoken_to: []\n  place: ''\n---\n"
    entry = parse_minutes("x.md", "x.md", text, extra)
    unknown = "（分かりませんでした）"
    assert entry.fields == (("会議の種類", unknown), ("発言の相手", unknown), ("場所の種類", unknown))
    assert entry.problem is None
    assert _line(entry).endswith(f" | 会議の種類: {unknown} | 発言の相手: {unknown} | 場所の種類: {unknown}")
    tilde = parse_minutes("x.md", "x.md", "---\ntitle: t\nproject_fields:\n  meeting_kind: ~\n---\n", _EXTRA)
    assert tilde.fields == (("会議の種類", unknown),)


def test_broken_project_fields_are_reported_by_name():
    text = "---\ntitle: t\nproject_fields: x\n---\n"
    assert parse_minutes("x.md", "x.md", text, _EXTRA).problem == ("invalid_field", "project_fields")
    text = "---\ntitle: t\nproject_fields:\n  spoken_to: {a: b}\n  meeting_kind: 定例\n---\n"
    entry = parse_minutes("x.md", "x.md", text, _EXTRA)
    assert entry.problem == ("invalid_field", "project_fields.spoken_to")
    assert entry.fields == (("会議の種類", "定例"),)
