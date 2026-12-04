"""作業の目次 ``.doggies/index/work/ALL_INDEX*.md`` を書く（#3210・#3569）。

``work_tags.scan`` の結果から ``domain/doberman/work_index.py`` が組み立てたページを書き、要らなくなった続きのページ
（生成の印のあるものだけ）を消す。印の無い同じ名前のファイルは置き換えも削除もしない（``refused_unmarked``）。
目次を書けたら、生成の印のある以前の目次 ``3_Work/INDEX.md`` を消し、印の無いもの・リンクは残す
（``records.remove_legacy``。残した・消せなかったことは失敗に数えない）。中身は読み直さず、LLM も使わない。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from doggies.commands.doberman import records
from doggies.commands.doberman.work_bury import INDEX_NAME as LEGACY_INDEX
from doggies.commands.doberman.work_bury import WORK_RELDIR
from doggies.domain.doberman import index_page
from doggies.domain.doberman import work_index as paging
from doggies.domain.doberman.definition import Field
from doggies.domain.doberman.work_index import WorkEntry
from doggies.services.runlog import RunLog

if TYPE_CHECKING:  # work_tags がこのモジュールを使う（循環 import を避ける）
    from doggies.commands.doberman.work_tags import Scan

INDEX_RELDIR = Path(paging.RELDIR)
INDEX_PATH = (INDEX_RELDIR / index_page.NAME).as_posix()
#: 以前の目次（生成の印がある物だけ消す）。
LEGACY = WORK_RELDIR / LEGACY_INDEX
#: 失敗に数える outcome → summary の失敗理由（#3210 から変えていない）。
FAILED = {"refused_unmarked": "index_unmarked", "write_failed": "index_write_failed"}


def _extra(fields: tuple[Field, ...]) -> tuple[tuple[str, str], ...]:
    return tuple((item.name, item.label) for item in fields)


def work_entries(found: Scan) -> list[WorkEntry]:
    return [WorkEntry(work.name, work.place, work.shape, work.tag, work.state == "empty") for work in found.works]


def index_pages(found: Scan, fields: tuple[Field, ...] = ()) -> list[bytes]:
    """走査の結果から作る目次の各ページ（``patrol`` が書く物。``sniff`` が今の目次と比べる）。

    ``fields`` は案件の整備定義の項目で、定義の順に目次へ載せる（#3255）。
    """
    return paging.render_pages(work_entries(found), _extra(fields))


def index_state(project: Path, found: Scan, fields: tuple[Field, ...] = ()) -> str:
    """今の目次が ``current``・``stale``（作り直せば変わる・以前の目次が残っている）・``unmarked``（人が書いた物）か。

    作業が 1 件も無く目次も無いときは ``current``（#3210 からの規則）。判定は ``records.index_state``。
    """
    pages = index_pages(found, fields)
    return records.index_state(project, INDEX_RELDIR, pages, LEGACY, empty_ok=not found.works)


def regenerate_index(project: Path, found: Scan, log: RunLog, fields: tuple[Field, ...] = ()) -> dict:
    """目次を書き、以前の目次を消す。``--json`` の ``index`` に足す値（outcome・reason・works・pages・legacy）。

    切った行は場所・切った列の名前・行の大きさだけを残す（値は残さない）。
    """
    listed = work_entries(found)
    extra = _extra(fields)
    for entry, line, columns in paging.index_lines(listed, extra):
        if columns:
            log.event_sync(
                "work_index_line_truncated",
                stage="patrol",
                level="warning",
                file=entry.place,
                columns=list(columns),
                bytes=len(line.encode()),
            )
    pages = paging.render_pages(listed, extra)
    result: dict = {"outcome": None, "reason": None}
    legacy: tuple[str | None, str | None] = (None, None)

    def removed(name: str) -> None:
        log.event_sync("work_index_page_removed", stage="patrol", file=(INDEX_RELDIR / name).as_posix())

    written = records.write_pages(project, INDEX_RELDIR, pages, index_page.page_name, index_page.PAGE, removed)
    result |= {"outcome": written.outcome, "reason": written.reason}
    if result["outcome"] == "refused_unmarked":
        result["reason"] = "index_not_generated_by_doggies"
    log.event_sync(
        "work_index_written",
        stage="patrol",
        level="error" if result["outcome"] in FAILED else "info",
        outcome=result["outcome"],
        reason=result["reason"],
        listed=len(listed),
        pages=len(pages),
        bytes=sum(len(page) for page in pages),
        **written.failure,
    )
    if result["outcome"] in FAILED:
        log.mark_failed(FAILED[result["outcome"]])
    else:
        legacy = records.remove_legacy(project, LEGACY, log, "work_index")
    return result | {"works": len(listed), "pages": len(pages), "legacy": legacy[0], "legacy_reason": legacy[1]}
