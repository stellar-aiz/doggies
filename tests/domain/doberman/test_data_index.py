"""データの目次 ``ALL_INDEX*.md``（``domain/doberman/data_index.py``、#3501）。"""

from __future__ import annotations

import re

from doggies.domain.doberman import data_index
from doggies.domain.doberman.data_index import FolderEntry, render_pages


def _entries(count: int) -> list[FolderEntry]:
    return [
        FolderEntry(f"{20250101 + n % 28}_資料の束{n:03d}/", n % 50 + 1, "概要" * 50, f"話題{n % 7}")
        for n in range(count)
    ]


def test_ac8_300_tags_fit_in_pages_once_each_and_are_byte_stable():
    entries = _entries(300)
    pages = render_pages(entries)
    assert len(pages) > 1
    assert all(len(page) <= data_index.MAX_PAGE_BYTES for page in pages)
    lines = [line for page in pages for line in page.decode().splitlines() if line.startswith("- 2_Data/")]
    assert sorted(line.split(" | ")[0] for line in lines) == sorted(f"- 2_Data/{e.path}" for e in entries)
    assert len(lines) == len(set(lines)) == 300
    assert render_pages(list(reversed(entries))) == pages
    for number, page in enumerate(pages, 1):
        assert page.startswith(f"---\ngenerated_by: doggies doberman\npage: {number}\n---\n".encode())


def test_line_shows_place_topic_latest_summary_and_count():
    entries = [
        FolderEntry("20261101_売上/", 3, "10 月 | 売上", "売上"),
        FolderEntry("20261201_売上/", 1, None, "売上"),
        FolderEntry("その他/", 2, "雑多\nな資料", None, unread=2),
    ]
    lines = re.findall(r"^- 2_Data/.+$", render_pages(entries)[0].decode(), flags=re.MULTILINE)
    assert lines == [
        "- 2_Data/20261101_売上/ | 話題: 売上（最新は 2_Data/20261201_売上/） | 10 月 ｜ 売上 | 3 件",
        "- 2_Data/20261201_売上/ | 話題: 売上（最新） | 概要はまだありません | 1 件",
        "- 2_Data/その他/ | 話題: なし | 雑多 な資料 | 2 件 | 読めていない 2 件",
    ]


def test_no_tags_still_make_the_first_page():
    [page] = render_pages([])
    assert page.decode().count("- 2_Data/") == 0
    assert data_index.page_name(1) == "ALL_INDEX.md" and data_index.page_name(3) == "ALL_INDEX_3.md"
