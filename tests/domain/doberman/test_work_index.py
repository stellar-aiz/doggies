"""作業の目次の組み立て（#3210・#3569）。ファイルを読まない純関数だけを確かめる。"""

from __future__ import annotations

import random

import pytest

from doggies.domain.doberman import index_page, work_tag
from doggies.domain.doberman.work_index import MAX_OUTPUTS, TRUNCATED, WorkEntry, index_lines, render_pages


def _entry(place: str, files: list[str], tag: str | bytes | None = None) -> WorkEntry:
    name = place.rsplit("/", 1)[-1]
    entries = [(path, 1) for path in files]
    data = tag.encode() if isinstance(tag, str) else tag
    parsed = work_tag.read_tag(data) if data is not None else None
    return WorkEntry(name, place, work_tag.shape(name, entries), parsed, not entries)


def _rows(pages: list[bytes]) -> list[str]:
    return [line for page in pages for line in page.decode().splitlines() if line.startswith("- 3_Work/")]


def test_one_line_per_work_newest_first_with_previous_and_successor():
    entries = [
        _entry("2025/202509/20250901_旧", ["memo.txt"], "---\nsummary: old\n---\n"),
        _entry("20261101_0900_調査", ["v1/outputs/a.md", "v2/outputs/b.md"], "---\nsummary: s\n---\n"),
        _entry("20261105_1000_提案", ["v1/x.pptx"], "---\nsummary: d\ncontinues: 20261101_0900_調査\n---\n"),
        _entry("20261106_日付だけ", ["a.md"], "---\nsummary: x\ncontinues: 無い作業\nroutine: weekly\n---\n"),
        _entry("名前に日付なし", ["a.md"]),
    ]
    rows = _rows(render_pages(entries))
    assert rows == [
        "- 3_Work/20261106_日付だけ/ | 2026-11-06 | 日付だけ | 概要: x | 前の作業（見つかりません）: 無い作業/"
        " | ルーチン: weekly",
        "- 3_Work/20261105_1000_提案/ | 2026-11-05 10:00 | 提案 | 概要: d | 最新版: v1"
        " | 前の作業: 3_Work/20261101_0900_調査/ | 成果物: x.pptx",
        "- 3_Work/20261101_0900_調査/ | 2026-11-01 09:00 | 調査 | 概要: s | 最新版: v2"
        " | 後継: 3_Work/20261105_1000_提案/ | 成果物: b.md",
        "- 3_Work/2025/202509/20250901_旧/ | 2025-09-01 | 旧 | 概要: old",  # 版が無ければ成果物も無い
        "- 3_Work/名前に日付なし/ | 日付なし | 名前に日付なし | TAG.md: まだありません（次の patrol で作ります）",
    ]


def test_same_name_in_two_places_lists_both_and_both_get_the_successor():
    tag = "---\nsummary: s\n---\n"
    entries = [
        _entry("20261001_0900_a", ["x.md"], tag),
        _entry("2025/202510/20261001_0900_a", ["x.md"], tag),
        _entry("20261101_0900_b", ["x.md"], "---\nsummary: t\ncontinues: 20261001_0900_a\n---\n"),
    ]
    rows = _rows(render_pages(entries))
    assert rows[0].endswith("前の作業: 3_Work/2025/202510/20261001_0900_a/ / 3_Work/20261001_0900_a/")
    assert all(row.endswith("後継: 3_Work/20261101_0900_b/") for row in rows[1:])


def test_tag_states_are_the_last_column():
    rows = _rows(
        render_pages(
            [
                _entry("20261101_0900_欠け", ["a.md"], "---\ncontinues: x\n---\n"),
                _entry("20261102_0900_壊れ", ["a.md"], "---\n[\n---\n"),
                _entry("20261103_0900_空", []),
                _entry("20261104_0900_値", ["a.md"], "---\nsummary: s\nroutine: Bad Name\n---\n"),
            ]
        )
    )
    assert [row.rsplit(" | ", 1)[1] for row in rows] == [
        "TAG.md の値が決まりに合いません: routine（書き換えていません）",
        "中身がありません（TAG.md は、ファイルが入ってから作ります）",
        "TAG.md: 読めません（次の patrol で元を退避して作り直します）",
        "TAG.md: 項目が欠けています（次の patrol で埋めます）",
    ]


def test_ac5_names_keep_spaces_and_symbols_and_columns_do_not_shift():
    """名前の空白は詰めず、`` / `` で割れば元の名前に戻る。改行・``|`` は 1 行・同じ列の数を崩さない。"""
    outputs = ["提案  書 (最終).pptx", "# 見出し*[a](b)`c`.md", "a、b.xlsx", " 先頭と末尾 .md"]
    files = [f"v1/outputs/{name}" for name in outputs]
    tag = '---\nsummary: "一行目 | 表 [リンク](x) `コード` - 箇条"\n---\n'.encode()
    (row,) = _rows(render_pages([_entry("20261101_0900_市場  調査 | 第2回", files, tag)]))
    columns = row.split(" | ")
    assert columns[0] == "- 3_Work/20261101_0900_市場  調査 � 第2回/"
    assert columns[3] == "概要: 一行目 ｜ 表 [リンク](x) `コード` - 箇条"
    listed = columns[5].removeprefix("成果物: ").split(" / ")
    assert sorted(listed) == sorted(outputs) and len(columns) == 6


def test_more_than_max_outputs_puts_the_count_before_the_names():
    files = [f"v1/outputs/{n:02d}.md" for n in range(MAX_OUTPUTS + 2)]
    (row,) = _rows(render_pages([_entry("20261101_0900_多い", files, "---\nsummary: s\n---\n")]))
    column = row.split(" | ")[-1]
    assert column.startswith(f"成果物（{MAX_OUTPUTS + 2} 件中 {MAX_OUTPUTS} 件）: 00.md / 01.md")
    assert column.count(" / ") == MAX_OUTPUTS - 1


def test_project_fields_follow_the_definition_order():
    tag = "---\nsummary: s\nproject_fields:\n  issues: [価格, 品質]\n  owner:\n---\n".encode()
    extra = (("owner", "担当者"), ("issues", "関連する論点"), ("client", "顧客"))
    entry = WorkEntry(
        "20261101_0900_a",
        "20261101_0900_a",
        work_tag.shape("20261101_0900_a", [("v1/outputs/a.md", 1)]),
        work_tag.read_tag(tag),
        False,
    )
    (row,) = _rows(render_pages([entry], extra))
    assert " | 担当者: （分かりませんでした） | 関連する論点: 価格、品質 | 成果物: a.md" in row


def test_ac6_a_line_longer_than_a_page_cuts_long_columns_but_not_the_place_or_date():
    many = [
        _entry(
            f"2026/2026{n % 12 + 1:02d}/2026{n % 12 + 1:02d}01_0900_後継{n:04d}",
            ["a.md"],
            "---\nsummary: s\ncontinues: 20250101_0900_元\n---\n",
        )
        for n in range(1_000)
    ]
    long_tag = ("---\nsummary: s\nproject_fields:\n  owner: " + "長" * 12_000 + "\n---\n").encode()
    origin = _entry("2025/202501/20250101_0900_元", ["v1/outputs/" + "名" * 80 + ".md"], long_tag)
    extra = (("owner", "担当者"),)
    found = {entry.place: (line, cut) for entry, line, cut in index_lines([*many, origin], extra)}
    line, cut = found[origin.place]
    assert len(line.encode()) <= index_page.MAX_PAGE_BYTES - 100
    assert (
        set(cut) <= {"successors", "project_fields.owner"} and "successors" in cut and line.count(TRUNCATED) == len(cut)
    )
    assert line.startswith("- 3_Work/2025/202501/20250101_0900_元/ | 2025-01-01 09:00 | 元 | 概要: s")
    assert all(len(page) <= index_page.MAX_PAGE_BYTES for page in render_pages([*many, origin], extra))


@pytest.mark.parametrize("count", [1_000, 3_000])
def test_ac2_many_works_fit_every_page_once_each_and_are_deterministic(count):
    rng = random.Random(count)
    entries = []
    for n in range(count):
        day = f"{2020 + n * 6 // count}{n % 12 + 1:02d}{n % 28 + 1:02d}"
        name = f"{day}_{n % 24:02d}{n % 60:02d}_作業{n:05d}"
        summary = "市場の動向を整理し、次の打ち手を" + "検討" * rng.randint(5, 40)
        continues = f"\ncontinues: {entries[rng.randrange(n)].name}" if n and rng.random() < 0.3 else ""
        tag = f"---\nsummary: {summary}{continues}\n---\n"
        files = [f"v1/outputs/報告 書_{k}.pptx" for k in range(rng.randint(1, 4))]
        entries.append(_entry(f"{day[:4]}/{day[:6]}/{name}", files, tag))
    pages = render_pages(entries)
    assert len(pages) > 1 and all(len(page) <= index_page.MAX_PAGE_BYTES for page in pages)
    rows = _rows(pages)
    assert len(rows) == count and len({row.split(" | ")[0] for row in rows}) == count
    shuffled = entries[:]
    rng.shuffle(shuffled)
    assert render_pages(shuffled) == pages
    assert [page.decode().split("\n", 3)[2] for page in pages] == [f"page: {n}" for n in range(1, len(pages) + 1)]


def test_no_work_still_makes_the_first_page():
    (page,) = render_pages([])
    assert page.decode().startswith("---\ngenerated_by: doggies doberman\npage: 1\n---\n\n# 作業のタグの一覧（1）\n")
    assert _rows([page]) == []
