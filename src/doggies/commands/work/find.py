"""案件内の実在する作業候補を探す。目次は検索語の手掛かりにだけ使い、そこからパスを開かない。"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

from doggies.commands.doberman import records
from doggies.commands.work.folders import is_work_folder, read_tag, seed
from doggies.commands.session_lock import SessionLockError, pinned_directory
from doggies.domain.doberman import index_page, work_index, work_tag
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
    found = []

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
            if not is_work or (kind == "name" and query not in (title, folder.name)):
                continue
            try:
                raw = read_tag(project, folder.relative_to(root).as_posix()) if has_tag else None
            except (records.JournalError, SessionLockError):
                continue
            values = work_tag.read_tag(raw).values
            routine = values.get("routine")
            matches = {
                "name": query in (title, folder.name),
                "routine": routine == query or (columns is not None and f"ルーチン: {query}" in columns.split(" | ")),
                "text": query.casefold() in f"{place} {columns or ''} {values.get('summary', '')}".casefold(),
            }
            if matches[kind]:
                found.append({"path": place, "continues": values.get("continues"), "routine": routine})

    visit(root, 1)
    return sorted(found, key=lambda item: item["path"] or "")


def previous_work(kind: str, candidates: list[dict[str, str | None]]) -> tuple[str | None, bool]:
    """候補から前の作業を選ぶ。返り値は前の作業の場所と、1 本の道にまとまらず決められないか。

    名前の順で最も新しいものから ``continues`` をたどり、全部がその道に載ればそれを選ぶ。同じ名前が別の場所に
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
