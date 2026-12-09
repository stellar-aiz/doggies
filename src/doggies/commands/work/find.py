"""案件内の実在する作業候補を探す。目次は検索語の手掛かりにだけ使い、そこからパスを開かない。"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

from doggies.commands.doberman import records
from doggies.commands.work.folders import is_work_folder, read_tag
from doggies.commands.session_lock import SessionLockError, pinned_directory
from doggies.commands.work.tag import Head, read_head, routine_id
from doggies.domain.doberman import index_page, work_index
from doggies.domain.doberman.data_tag import name_cell
from doggies.paths import is_link

KINDS = ("name", "routine", "text")
_DATE_PREFIX = re.compile(r"^\d{8}_(?:\d{4}_)?")


def _index_rows(project: Path) -> dict[str, str]:
    """作業の目次 ``ALL_INDEX.md`` の行（機械が全部読む）。以前の続きのページは patrol が消すので読まない（#11）。"""
    try:
        with pinned_directory(project, Path(work_index.RELDIR)) as (parent, fd):
            raw = records.read_optional(parent, fd, index_page.NAME)
    except (OSError, records.JournalError, SessionLockError):
        return {}
    rows = {}
    for line in (raw or b"").decode("utf-8", errors="replace").splitlines():
        place, sep, columns = line.partition(" | ")
        if sep and place.startswith("- 3_Work/") and place.endswith("/"):
            rows[place[2:-1]] = columns
    return rows


def find_work_candidates(project: Path, kind: str, query: str) -> list[dict[str, str | None]]:
    """直下から3段までを照合し、同名でも場所が違えば別の候補として返す。"""
    if kind not in KINDS or not query.strip():
        raise ValueError("invalid_query")
    root = project / "3_Work"
    if is_link(root) or not root.is_dir():
        return []
    rows = _index_rows(project)
    indexed_parents = {str(parent) for place in rows for parent in PurePosixPath(place).parents}
    # ルーチンの名前から、定義の ID（新しい形の札はルーチンを ID で指す。名前を変えても同じ ID）
    routine = routine_id(project, query.strip(), issue=False)[0] if kind == "routine" else None
    found = []
    works: dict[str, list[tuple[str, str | None]]] = {}  # 札の ID → (場所, 前の作業の ID)。候補でない作業も含む

    def visit(parent: Path, depth: int) -> None:
        for folder in parent.iterdir():
            if (depth == 1 and folder.name == "Routine") or is_link(folder) or not folder.is_dir():
                continue
            place = folder.relative_to(project).as_posix()
            columns = rows.get(name_cell(place))
            tag_path = folder / "TAG.md"
            has_tag = not is_link(tag_path) and tag_path.is_file()
            title = _DATE_PREFIX.sub("", folder.name, count=1)
            is_work = columns is not None or title != folder.name or is_work_folder(folder)
            if name_cell(place) in indexed_parents or (not is_work and depth < 3):
                visit(folder, depth + 1)
            if not is_work:
                continue
            # 名前の合わない作業の札も読む。前の作業の ID は、名前を変えて候補から外れた作業を通ってたどる
            try:
                raw = read_tag(project, folder.relative_to(root).as_posix()) if has_tag else None
            except (records.JournalError, SessionLockError):
                continue
            item, words = _candidate(place, raw, works)
            by_tag = item["routine"] is not None and item["routine"] in (query, routine)
            matches = {
                "name": query in (title, folder.name),
                "routine": by_tag or (columns is not None and f"ルーチン: {query}" in columns.split(" | ")),
                "text": query.casefold() in f"{place} {columns or ''} {words}".casefold(),
            }
            if matches[kind]:
                found.append(item)

    visit(root, 1)
    _resolve_previous(found, works)
    return sorted(found, key=lambda item: item["path"] or "")


def _candidate(
    place: str, raw: bytes | None, works: dict[str, list[tuple[str, str | None]]]
) -> tuple[dict[str, str | None], str]:
    """札から候補の行と、言葉で探すときの札の文字（概要・報告対象・話題）を作る。ID のある札は ``works`` に足す。

    読めない札は値の無い札として扱う（候補には載る）。
    """
    head = read_head(raw) if raw is not None else None
    values = head.values if isinstance(head, Head) else {}
    item = {
        "path": place,
        "id": _text(values.get("id")),
        "previous_work": _text(values.get("previous_work")),
        # 古い形の札の前の作業フォルダ名。新しい形の札は ``_resolve_previous`` が ``previous_work`` の ID から入れる
        "continues": _text(values.get("continues")),
        "routine": _text(values.get("routine")),
    }
    if item["id"]:
        works.setdefault(item["id"], []).append((place, item["previous_work"]))
    return item, " ".join(filter(None, (_text(values.get(k)) for k in ("summary", "report_to", "topics"))))


def _text(value: object) -> str | None:
    """札の値を 1 つの文字列にする（一覧は空白でつなぐ）。空・文字列でない値は ``None``。"""
    if isinstance(value, list):
        value = " ".join(item for item in value if isinstance(item, str))
    return value if isinstance(value, str) and value else None


def _resolve_previous(found: list[dict[str, str | None]], works: dict[str, list[tuple[str, str | None]]]) -> None:
    """新しい形の札の ``previous_work``（前の作業の ID）から、候補の中の前の作業のフォルダ名を ``continues`` に入れる。

    ID からフォルダを得るのは目次ではなく ``3_Work/`` の下の札（目次が古くても、フォルダを動かし名前を変えても同じ
    作業を指す）。前の作業が候補でなければ（名前を変えた）、その札の ``previous_work`` をさらにたどり、最初に当たる
    候補にする。同じ ID の札が 2 つ以上ある（札ごと複製した）・たどれないときは決めない（``continues`` は空で、
    道に載らず確かめに回る）。
    """
    candidates = {item["path"] for item in found}
    for item in found:
        current, seen, item_continues = item["previous_work"], set(), None
        while current and current not in seen and len(works.get(current, ())) == 1:
            seen.add(current)
            place, current = works[current][0]
            if place in candidates:
                item_continues = PurePosixPath(place).name
                break
        if item["previous_work"]:
            item["continues"] = item_continues


def previous_work(kind: str, candidates: list[dict[str, str | None]]) -> tuple[str | None, bool]:
    """候補から前の作業を選ぶ。返り値は前の作業の場所と、1 本の道にまとまらず決められないか。

    名前の順で最も新しいものから ``continues`` をたどり、全部がその道に載ればそれを選ぶ（最も新しいものが新しい形の
    札なら、新しい形の札の候補だけが載ればよい。Issue #91）。同じ名前が別の場所に
    あるか、道に載らない候補があれば決めない。ルーチンは名前の順で最も新しいものにし、道は確かめない。
    ``work find`` と ``work start`` が同じこの選び方を使う（#3679）。候補が無ければ ``(None, False)``。
    """
    if not candidates:
        return None, False
    by_name = sorted(candidates, key=lambda item: (PurePosixPath(item["path"] or "").name, item["path"] or ""))
    newest = by_name[-1]["path"]
    if kind == "routine":
        return newest, False
    names = [PurePosixPath(item["path"] or "").name for item in by_name]
    if len(set(names)) != len(names):
        return None, True  # 同じ名前が別の場所にある。どちらの続きかは決められない
    continues = {PurePosixPath(item["path"] or "").name: item["continues"] for item in by_name}
    chain, current = set(), names[-1]
    while current in continues and current not in chain:
        chain.add(current)
        current = continues[current] or ""
    # 最も新しいものが新しい形の札（ID あり）なら、道に載るべきは新しい形の札の候補だけ。古い形の札は ID で
    # 指せず、読み替えもしない（Issue #87 決定 7）ので、古い作業から続けた直後に毎回確かめに回らないようにする
    if by_name[-1].get("id"):
        names = [PurePosixPath(item["path"] or "").name for item in by_name if item.get("id")]
    return (newest, False) if set(names) <= chain else (None, True)
