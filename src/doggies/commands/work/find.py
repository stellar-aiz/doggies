"""案件内の実在する作業候補を探す。目次は検索語の手掛かりにだけ使い、そこからパスを開かない。"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

from doggies.commands import pinned_files
from doggies.commands.doberman import records
from doggies.commands.work.folders import is_work_folder, read_tag, seed
from doggies.commands.session_lock import SessionLockError, pinned_directory
from doggies.commands.work.tag import TAG_NAME, read, routine_id
from doggies.domain.common.index import INDEX_NAME, index_path, index_rows
from doggies.domain.common.object_types import bundled_object_types
from doggies.paths import is_link

KINDS = ("name", "routine", "text")
_DATE_PREFIX = re.compile(r"^\d{8}_(?:\d{4}_)?")


def _index_rows(project: Path) -> dict[str, dict]:
    """作業の目次 ``.doggies/index/work/ALL_INDEX.md`` の行（場所 → タグの値）。読み方は共有の ``index_rows``。

    目次は手掛かり（下の階層へ降りる・言葉とルーチンの照合）にだけ使い、場所はタグの値の正本ではない。
    """
    types = bundled_object_types()
    work = types.get("work")
    assert work is not None
    try:
        with pinned_directory(project, Path(index_path(work)).parent) as (parent, fd):
            raw = pinned_files.read_optional(parent, fd, INDEX_NAME)
    except (OSError, records.JournalError, SessionLockError):
        return {}
    rows, _skipped = index_rows((raw or b"").decode("utf-8", errors="replace"), types, "work")
    return {place: values for place, values in rows if place.startswith("3_Work/")}


def find_work_candidates(project: Path, kind: str, query: str) -> list[dict[str, str | None]]:
    """直下から3段までを照合し、同名でも場所が違えば別の候補として返す。"""
    if kind not in KINDS or not query.strip():
        raise ValueError("invalid_query")
    root = project / "3_Work"
    if is_link(root) or not root.is_dir():
        return []
    rows = _index_rows(project)
    indexed_parents = {str(parent) for place in rows for parent in PurePosixPath(place).parents}
    # ルーチンの名前から、定義の ID（新しい形のタグはルーチンを ID で指す。名前を変えても同じ ID）
    routine = routine_id(project, query.strip(), issue=False)[0] if kind == "routine" else None
    found = []
    works: dict[str, list[tuple[str, str | None]]] = {}  # タグの ID → (場所, 前の作業の ID)。候補でない作業も含む

    def visit(parent: Path, depth: int) -> None:
        for folder in parent.iterdir():
            if (depth == 1 and folder.name == "Routine") or is_link(folder) or not folder.is_dir():
                continue
            place = folder.relative_to(project).as_posix()
            indexed = rows.get(place)
            tag_path = folder / TAG_NAME
            has_tag = not is_link(tag_path) and tag_path.is_file()
            title = _DATE_PREFIX.sub("", folder.name, count=1)
            is_work = indexed is not None or title != folder.name or is_work_folder(folder)
            if place in indexed_parents or (not is_work and depth < 3):
                visit(folder, depth + 1)
            if not is_work:
                continue
            # 名前の合わない作業のタグも読む。前の作業の ID は、名前を変えて候補から外れた作業を通ってたどる
            try:
                raw = read_tag(project, folder.relative_to(root).as_posix()) if has_tag else None
            except (records.JournalError, SessionLockError):
                continue
            item, words = _candidate(place, raw, works)
            by_tag = item["routine"] is not None and item["routine"] in (query, routine)
            by_index = routine is not None and indexed is not None and indexed.get("routine") == routine
            index_words = " ".join(filter(None, (_text(value) for value in (indexed or {}).values())))
            matches = {
                "name": query in (title, folder.name),
                "routine": by_tag or by_index,
                "text": query.casefold() in f"{place} {index_words} {words}".casefold(),
            }
            if matches[kind]:
                found.append(item)

    visit(root, 1)
    _resolve_previous(found, works)
    return sorted(found, key=lambda item: item["path"] or "")


def _candidate(
    place: str, raw: bytes | None, works: dict[str, list[tuple[str, str | None]]]
) -> tuple[dict[str, str | None], str]:
    """タグから候補の行と、言葉で探すときのタグの文字（報告対象・話題。古い形は概要）を作る。

    ID・前の作業・使ったルーチンは型の定義に合うタグ（``ok``）からだけ取り、ID のあるタグは ``works`` に足す。
    型に無いキーがあって合わない古い形のタグ（``rejected`` でも値は読める）からは、前の作業フォルダ名
    ``continues`` と概要だけを取る。読めないタグは値の無いタグとして扱う（候補には載る）。
    """
    tag = read(raw, "work") if raw is not None else None
    values = tag.values if tag is not None else {}
    trusted = values if tag is not None and tag.state == "ok" else {}
    item = {
        "path": place,
        "id": _text(trusted.get("id")),
        "previous_work": _text(trusted.get("previous_work")),
        # 古い形のタグの前の作業フォルダ名。新しい形のタグは ``_resolve_previous`` が ``previous_work`` の ID から入れる
        "continues": _text(values.get("continues")),
        "routine": _text(trusted.get("routine")) or _text(values.get("routine")),
    }
    if item["id"]:
        works.setdefault(item["id"], []).append((place, item["previous_work"]))
    return item, " ".join(filter(None, (_text(values.get(k)) for k in ("summary", "report_to", "topics"))))


def _text(value: object) -> str | None:
    """タグの値を 1 つの文字列にする（一覧は空白でつなぐ）。空・文字列でない値は ``None``。"""
    if isinstance(value, list):
        value = " ".join(item for item in value if isinstance(item, str))
    return value if isinstance(value, str) and value else None


def _resolve_previous(found: list[dict[str, str | None]], works: dict[str, list[tuple[str, str | None]]]) -> None:
    """新しい形のタグの ``previous_work``（前の作業の ID）から、候補の中の前の作業フォルダ名を ``continues`` に入れる。

    ID からフォルダを得るのは目次ではなく ``3_Work/`` の下のタグ（目次が古くても、フォルダを動かし名前を変えても同じ
    作業を指す）。前の作業が候補でなければ（名前を変えた）、そのタグの ``previous_work`` をさらにたどり、最初に当たる
    候補にする。同じ ID のタグが 2 つ以上ある（タグごと複製した）・たどれないときは決めない（``continues`` は空で、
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
    タグなら、新しい形のタグの候補だけが載ればよい。Issue #91）。同じ名前が別の場所に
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
    # 最も新しいものが新しい形のタグ（ID あり）なら、道に載るべきは新しい形のタグの候補だけ。古い形のタグは ID で
    # 指せず、読み替えもしない（Issue #87 決定 7）ので、古い作業から続けた直後に毎回確かめに回らないようにする
    if by_name[-1].get("id"):
        names = [PurePosixPath(item["path"] or "").name for item in by_name if item.get("id")]
    chain, current = set(), names[-1]
    while current in continues and current not in chain:
        chain.add(current)
        current = continues[current] or ""
    return (newest, False) if chain == set(names) else (None, True)


def seed_of(project: Path, folder: str | None, candidates: list[dict[str, str | None]]) -> str | None:
    """続きの土台の版（#81）。``folder`` から ``continues`` の道を候補の中で辿り、最初に見つかる納品済みの版。

    日をまたいだ続きを同じ日にもう一度始めても（今日のフォルダは未納品）、土台は前のフォルダの版のまま。
    ``work find`` と ``work start`` が同じこの選び方を使う。
    """
    by_name = {PurePosixPath(c["path"] or "").name: c for c in candidates}
    seen: set[str] = set()
    while folder is not None and folder not in seen:
        if (found := seed(project, folder)) is not None:
            return found
        seen.add(folder)
        continues = next((c["continues"] for c in candidates if c["path"] == folder), None)
        folder = by_name[continues]["path"] if continues in by_name else None
    return None
