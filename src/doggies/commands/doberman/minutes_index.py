"""議事録の目次 ``.doggies/index/minutes/ALL_INDEX.md`` を書く（#3493）。

``patrol`` が走査した議事録から ``domain/doberman/minutes_index.py`` が組み立てた目次を 1 ファイルで書く（#11）。
印の無い同じ名前のファイルは置き換えない（``refused_unmarked``）。開くときはリンク・ハードリンクを辿らない
（``records`` の検査）。目次は ``.doggies/index/`` の下のものだけで、以前の形の目次が残っていても消さず、
目次とも扱わない（#20）。中身は読み直さず、LLM も使わない。

議事録の走査（``scan_entries``）は、目次を書く段と、ユースケースの目次（#3572）が同じ関数で行う。
"""

from __future__ import annotations

from pathlib import Path

from doggies.commands.doberman import records
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR, _minutes_files
from doggies.domain.doberman import index_page
from doggies.domain.doberman import minutes_index as paging
from doggies.domain.doberman.definition import Field
from doggies.domain.doberman.minutes_index import MinutesEntry, parse_minutes
from doggies.services.runlog import RunLog

INDEX_RELDIR = Path(paging.RELDIR)
INDEX_PATH = (INDEX_RELDIR / index_page.NAME).as_posix()
#: 失敗に数える outcome → summary の失敗理由（#3204 から変えていない）。
FAILED = {"refused_unmarked": "index_unmarked", "write_failed": "index_write_failed"}


def scan_entries(
    project: Path, fields: tuple[Field, ...] = (), log: RunLog | None = None
) -> tuple[list[MinutesEntry], list[str]]:
    """議事録を読んで目次の項目にする。読めないファイルもファイル名で載せる。``fields`` は整備定義の項目。

    ``log`` があれば、読めなかった物と走査の数を残す（目次を書く段。ユースケースの目次は数だけを自分で残す）。
    """
    extra = tuple((field.name, field.label) for field in fields)
    root = project / MINUTES_RELDIR
    entries: list[MinutesEntry] = []
    unreadable: list[str] = []
    for path in _minutes_files(root, project):
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        try:
            text = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            unreadable.append(relative)
            text = ""
        entry = parse_minutes(relative, path.name, text, extra)
        if entry.problem is not None and log is not None:
            reason, field = entry.problem
            log.event_sync(
                "minutes_frontmatter_unreadable",
                stage="patrol",
                level="warning",
                file=relative,
                reason=reason,
                field=field,
            )
        entries.append(entry)
    if log is None:
        return entries, unreadable
    if unreadable:
        log.event_sync("minutes_unreadable", stage="patrol", level="warning", files=unreadable)
    log.event_sync(
        "minutes_index_scanned",
        stage="patrol",
        scanned=len(entries),
        listed=len(entries),
        with_frontmatter=sum(entry.has_frontmatter for entry in entries),
    )
    return entries, unreadable


def index_state(project: Path, entries: list[MinutesEntry]) -> str:
    """今の目次が ``current``・``stale``（作り直せば変わる）・``unmarked``（人が書いた物）か。

    議事録が 1 件も無く目次も無いときは ``current``（#3208 からの規則）。判定は ``records.index_state``。
    """
    return records.index_state(project, INDEX_RELDIR, paging.render(entries), empty_ok=not entries)


def regenerate_index(project: Path, entries: list[MinutesEntry], log: RunLog) -> dict:
    """目次を書く。``--json`` の ``index`` に足す値（outcome・reason）。

    切った行は場所・切った列の名前・行の大きさだけを残す（値は残さない）。
    """
    for entry, line, columns in paging.index_lines(entries):
        if columns:
            log.event_sync(
                "minutes_index_line_truncated",
                stage="patrol",
                level="warning",
                file=entry.path,
                columns=list(columns),
                bytes=len(line.encode()),
            )
    data = paging.render(entries)
    written = records.write_index(project, INDEX_RELDIR, data, index_page.NAME)
    result: dict = {"outcome": written.outcome, "reason": written.reason}
    if result["outcome"] == "refused_unmarked":
        result["reason"] = "index_not_generated_by_doggies"
    log.event_sync(
        "minutes_index_written",
        stage="patrol",
        level="error" if result["outcome"] in FAILED else "info",
        outcome=result["outcome"],
        reason=result["reason"],
        listed=len(entries),
        bytes=len(data),
        **written.failure,
    )
    if result["outcome"] in FAILED:
        log.mark_failed(FAILED[result["outcome"]])
    return result
