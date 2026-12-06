"""データの目次 ``.doggies/index/data/ALL_INDEX.md`` を書く（#3501）。

各フォルダの ``TAG.md``（``data_scan.scan``）から ``domain/doberman/data_index.py`` が組み立てた目次を 1 ファイルで
書く（#11）。印の無い同じ名前のファイルは置き換えない（``refused_unmarked``）。目次は ``.doggies/index/`` の下の
ものだけで、以前の形の目次が残っていても消さず、目次とも扱わない（#20）。中身は読まず、LLM も使わない。
ユースケースの目次は、この段の後に ``patrol.patrol_target`` が書く（#3572）。
"""

from __future__ import annotations

from pathlib import Path

from doggies.commands.doberman import patrol_sources, records
from doggies.commands.doberman.data_scan import Scan, scan
from doggies.domain.doberman import data_index as paging
from doggies.domain.doberman.definition import Field
from doggies.services.runlog import RunLog

INDEX_RELDIR = Path(paging.RELDIR)
INDEX_PATH = (INDEX_RELDIR / paging.NAME).as_posix()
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


def index_bytes(found: Scan) -> bytes:
    """走査の結果から作る目次（中身は読まない。``doberman sniff`` も今の目次と比べるのに使う）。"""
    return paging.render(folder_entries(found))


def index_state(project: Path, found: Scan) -> str:
    """今の目次が ``current`` か ``stale``（作り直せば変わる）か。

    判定は ``records.index_state``。タグが 1 つも無くても目次が無ければ ``stale``。人が書いた目次も ``stale``
    （データの目次は ``unmarked`` を返さない）。
    """
    state = records.index_state(project, INDEX_RELDIR, index_bytes(found), empty_ok=False)
    return "stale" if state == "unmarked" else state


def regenerate_index(project: Path, log: RunLog, fields: tuple[Field, ...] = ()) -> dict:
    patrol_sources.observe(project, "data")
    found = scan(project, fields=fields)
    entries = folder_entries(found)
    data = paging.render(entries)
    log.event_sync(
        "data_index_scanned",
        stage="patrol",
        listed=len(entries),
        with_summary=sum(entry.summary is not None for entry in entries),
        topics=len({entry.topic for entry in entries if entry.topic}),
    )
    written = records.write_index(project, INDEX_RELDIR, data, paging.NAME)
    result: dict = {"outcome": written.outcome, "reason": written.reason}
    failed = result["outcome"] in _FAILED or result["outcome"] == "refused_unmarked"
    log.event_sync(
        "data_index_written",
        stage="patrol",
        level="error" if failed else "info",
        outcome=result["outcome"],
        reason=result["reason"],
        listed=len(entries),
        bytes=len(data),
        **written.failure,
    )
    if result["outcome"] in _FAILED:
        log.mark_failed(_FAILED[result["outcome"]])
    return result | {"listed": len(entries)}
