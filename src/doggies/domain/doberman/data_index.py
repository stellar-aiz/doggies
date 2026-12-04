"""データの目次 ``.doggies/index/data/ALL_INDEX.md`` を組み立てる（LLM 不使用、#3501）。

ファイルを読み書きしない純関数だけを持つ。同じタグの集合からは同じバイト列を返す（生成日時を書かない、改行は LF）。
生成の印は議事録の目次と同じ（``minutes_index.MARK``）。

タグ（``2_Data/<フォルダ>/TAG.md``）1 つを 1 行で、相対パスの順に載せる：
``- 2_Data/<フォルダ>/ | 話題: <話題>（最新） | <概要> | <件数> 件``。読めていないファイルがあれば、行末に
``| 読めていない <件数> 件`` を足す（タグの ``unread``、#3502）。
行数に上限は無く、1 ファイルに全部載せる（#11）。
"""

from __future__ import annotations

from dataclasses import dataclass

from doggies.domain.doberman import index_page
from doggies.domain.doberman.data_tag import cell, latest_of
from doggies.domain.doberman.index_page import NAME as NAME  # 目次の名前は共通（#3493）
from doggies.domain.doberman.minutes_index import MARK

RELDIR = ".doggies/index/data"
_INTRO = (
    "doggies が 2_Data/ の各フォルダの TAG.md から機械で作った一覧です。1 行が 1 フォルダです。"
    "探す言葉で検索し、当たったフォルダの TAG.md を読んでから、目的のファイルを開いてください。"
    + index_page.READ_BY_SEARCH
)


@dataclass(frozen=True)
class FolderEntry:
    path: str  # 2_Data/ からの相対パス（末尾が /）
    files: int
    summary: str | None
    topic: str | None
    unread: int = 0


def _line(entry: FolderEntry, latest: dict[str, str]) -> str:
    topic = "話題: なし"
    if entry.topic:
        newest = latest.get(entry.topic)
        suffix = "最新" if newest == entry.path else f"最新は 2_Data/{newest}"
        topic = f"話題: {cell(entry.topic)}（{suffix}）"
    summary = cell(entry.summary) if entry.summary else "概要はまだありません"
    unread = f" | 読めていない {entry.unread} 件" if entry.unread else ""
    return f"- 2_Data/{entry.path} | {topic} | {summary} | {entry.files} 件{unread}"


_HEAD = f"---\ngenerated_by: {MARK}\n---\n\n# 2_Data のタグの一覧\n\n{_INTRO}\n\n"


def index_lines(entries: list[FolderEntry]) -> list[tuple[str, str]]:
    """``(相対パス, 行)`` をパスの順に。「最新」は ``entries`` 全体で決める（ユースケースの目次も使う、#3351）。"""
    latest = latest_of([(entry.path, entry.topic) for entry in entries])
    return [(entry.path, _line(entry, latest)) for entry in sorted(entries, key=lambda e: e.path)]


def render(entries: list[FolderEntry]) -> bytes:
    """目次のバイト列。タグが 1 つも無くても作る。"""
    return index_page.assemble(_HEAD, (line for _, line in index_lines(entries)))
