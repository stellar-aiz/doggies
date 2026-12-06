"""作業の目次 ``.doggies/index/work/ALL_INDEX.md`` を書く（#3210・#3569）。

``work_tags.scan`` の結果から ``domain/doberman/work_index.py`` が組み立てた目次を 1 ファイルで書く（#11）。印の
無い同じ名前のファイルは置き換えない（``refused_unmarked``）。目次は ``.doggies/index/`` の下のものだけで、以前の
形の目次が残っていても消さず、目次とも扱わない（#20）。中身は読み直さず、LLM も使わない。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from doggies.commands.doberman import records
from doggies.domain.doberman import index_page
from doggies.domain.doberman import work_index as paging
from doggies.domain.doberman.definition import Field
from doggies.domain.doberman.work_index import WorkEntry
from doggies.services.runlog import RunLog

if TYPE_CHECKING:  # work_tags がこのモジュールを使う（循環 import を避ける）
    from doggies.commands.doberman.work_tags import Scan

INDEX_RELDIR = Path(paging.RELDIR)
INDEX_PATH = (INDEX_RELDIR / index_page.NAME).as_posix()
#: 失敗に数える outcome → summary の失敗理由（#3210 から変えていない）。
FAILED = {"refused_unmarked": "index_unmarked", "write_failed": "index_write_failed"}


def _extra(fields: tuple[Field, ...]) -> tuple[tuple[str, str], ...]:
    return tuple((item.name, item.label) for item in fields)


def work_entries(found: Scan) -> list[WorkEntry]:
    return [WorkEntry(work.name, work.place, work.shape, work.tag, work.state == "empty") for work in found.works]


def index_bytes(found: Scan, fields: tuple[Field, ...] = ()) -> bytes:
    """走査の結果から作る目次（``patrol`` が書く物。``sniff`` が今の目次と比べる）。

    ``fields`` は案件の整備定義の項目で、定義の順に目次へ載せる（#3255）。
    """
    return paging.render(work_entries(found), _extra(fields))


def index_state(project: Path, found: Scan, fields: tuple[Field, ...] = ()) -> str:
    """今の目次が ``current``・``stale``（作り直せば変わる）・``unmarked``（人が書いた物）か。

    作業が 1 件も無く目次も無いときは ``current``（#3210 からの規則）。判定は ``records.index_state``。
    """
    return records.index_state(project, INDEX_RELDIR, index_bytes(found, fields), empty_ok=not found.works)


def regenerate_index(project: Path, found: Scan, log: RunLog, fields: tuple[Field, ...] = ()) -> dict:
    """目次を書く。``--json`` の ``index`` に足す値（outcome・reason・works）。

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
    data = paging.render(listed, extra)
    written = records.write_index(project, INDEX_RELDIR, data, index_page.NAME)
    result: dict = {"outcome": written.outcome, "reason": written.reason}
    if result["outcome"] == "refused_unmarked":
        result["reason"] = "index_not_generated_by_doggies"
    log.event_sync(
        "work_index_written",
        stage="patrol",
        level="error" if result["outcome"] in FAILED else "info",
        outcome=result["outcome"],
        reason=result["reason"],
        listed=len(listed),
        bytes=len(data),
        **written.failure,
    )
    if result["outcome"] in FAILED:
        log.mark_failed(FAILED[result["outcome"]])
    return result | {"works": len(listed)}
