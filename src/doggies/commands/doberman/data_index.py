"""データの目次 ``.doggies/index/data/ALL_INDEX*.md`` を書く（#3501）。

各フォルダの ``TAG.md``（``data_scan.scan``）から ``domain/doberman/data_index.py`` が組み立てたページを書き、要らなく
なった続きのページ（生成の印のあるものだけ）を消す。印の無い同じ名前のファイルは置き換えも削除もしない
（``refused_unmarked``）。目次を書けたら、生成の印のある以前の目次 ``2_Data/INDEX.md`` を消し、印の無いものは残す。
中身は読まず、LLM も使わない。ユースケースの目次は、この段の後に ``patrol.patrol_target`` が書く（#3572）。
"""

from __future__ import annotations

from pathlib import Path

from doggies.commands.doberman import patrol_sources, records
from doggies.commands.doberman.data_scan import DATA_RELDIR, LEGACY_INDEX, Scan, scan
from doggies.domain.doberman import data_index as paging
from doggies.domain.doberman import index_page
from doggies.domain.doberman.definition import Field
from doggies.services.runlog import RunLog

INDEX_RELDIR = Path(paging.RELDIR)
INDEX_PATH = (INDEX_RELDIR / paging.NAME).as_posix()
#: 以前の目次（生成の印がある物だけ消す）。
LEGACY = DATA_RELDIR / LEGACY_INDEX
_FAILED = {"write_failed": "index_write_failed"}


def folder_entries(found: Scan) -> list[paging.FolderEntry]:
    entries = []
    for folder in found.folders:
        if folder.problem:
            continue
        values = folder.tag.values if folder.tag is not None and not folder.tag.problem else {}
        unread = values.get("unread", 0)  # format 1 のタグには無い（#3502）
        entries.append(
            paging.FolderEntry(folder.path, len(folder.files), values.get("summary"), values.get("topic"), unread)
        )
    return entries


def index_pages(found: Scan) -> list[bytes]:
    """走査の結果から作る目次の各ページ（中身は読まない。``doberman sniff`` も今の目次と比べるのに使う）。"""
    return paging.render_pages(folder_entries(found))


def index_state(project: Path, found: Scan) -> str:
    """今の目次が ``current`` か ``stale``（作り直せば変わる・以前の目次が残っている）か。

    判定は ``records.index_state``。タグが 1 つも無くても目次が無ければ ``stale``。人が書いたページも ``stale``
    （データの目次は ``unmarked`` を返さない）。
    """
    state = records.index_state(project, INDEX_RELDIR, index_pages(found), LEGACY, empty_ok=False)
    return "stale" if state == "unmarked" else state


def regenerate_index(project: Path, log: RunLog, fields: tuple[Field, ...] = ()) -> dict:
    patrol_sources.observe(project, "data")
    found = scan(project, fields=fields)
    entries = folder_entries(found)
    pages = paging.render_pages(entries)
    log.event_sync(
        "data_index_scanned",
        stage="patrol",
        listed=len(entries),
        with_summary=sum(entry.summary is not None for entry in entries),
        topics=len({entry.topic for entry in entries if entry.topic}),
    )
    result: dict = {"outcome": None, "reason": None, "legacy": None, "legacy_reason": None}

    def removed(name: str) -> None:
        log.event_sync("data_index_page_removed", stage="patrol", file=(INDEX_RELDIR / name).as_posix())

    written = records.write_pages(project, INDEX_RELDIR, pages, paging.page_name, index_page.PAGE, removed)
    result |= {"outcome": written.outcome, "reason": written.reason}
    failed = result["outcome"] in _FAILED or result["outcome"] == "refused_unmarked"
    log.event_sync(
        "data_index_written",
        stage="patrol",
        level="error" if failed else "info",
        outcome=result["outcome"],
        reason=result["reason"],
        listed=len(entries),
        pages=len(pages),
        bytes=sum(len(page) for page in pages),
        **written.failure,
    )
    if result["outcome"] in _FAILED:
        log.mark_failed(_FAILED[result["outcome"]])
    elif result["outcome"] != "refused_unmarked":
        # 以前の目次は、書けた後に消す。消さなかった・消せなかったことは失敗に数えない（#3569）
        result["legacy"], result["legacy_reason"] = records.remove_legacy(project, LEGACY, log, "data_index")
    return result | {"listed": len(entries), "pages": len(pages)}
