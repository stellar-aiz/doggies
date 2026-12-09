"""ルーチンのタグ ``3_Work/Routine/<名前>/TAG.md`` を集め、ルーチンの目次を作る（LLM 不使用、Issue #90）。

ルーチンのタグ（``id``・``name``）を書くのは ``work routine-id``（Issue #91）で、Doberman は書かない・埋めない・ID を
付け直さない（``tags.tag_units``・``tags.reissue_ids`` を呼ばない）。ここは走査（``scan``）と、``tags.write_index`` で
``.doggies/index/routine/ALL_INDEX.md`` を作ることだけを持つ。作業の目次を作るときに一緒に作り（``work_tags``）、
ルーチンの目次に載る ID で、作業の「使ったルーチン」の切れた参照を検査する。

- 単位は ``3_Work/Routine/`` の直下のフォルダ 1 つ（定義 ``SKILL.md`` かタグ ``TAG.md`` を持つもの）。ドット・``_`` で
  始まるもの・リンクは単位にしない（リンクは読めない物として残す）
- ``TAG.md`` の無いルーチンはタグの無い物として数え、目次には載せない。形の合わないタグは書き換えず、理由の名前を
  ``routine_tag_mismatched`` に残す
"""

from __future__ import annotations

from pathlib import Path

from doggies.commands.doberman import tags
from doggies.commands.doberman.work_bury import ROUTINE_DIRNAME, WORK_RELDIR
from doggies.domain.doberman.tag import TAG_NAME
from doggies.paths import is_link
from doggies.services.runlog import RunLog

#: ルーチンの定義のファイル（``run-routine`` が読む）。
DEFINITION_NAME = "SKILL.md"
#: ルーチンのフォルダの置き場（案件からの相対）。中のフォルダ 1 つが 1 ルーチン。
ROUTINES_PREFIX = f"{WORK_RELDIR.as_posix()}/{ROUTINE_DIRNAME}/"
KIND = tags.Kind(
    kind="routine",
    label="ルーチン",
    spec=None,
    log_root=ROUTINES_PREFIX,
)
INDEX_PATH = tags.index_path(KIND)


def scan(project: Path) -> tags.Found:
    """ルーチンのタグの状態（名前の順）。何も書かない。"""
    root = project / ROUTINES_PREFIX
    units: list[tags.Unit] = []
    unreadable: list[dict] = []
    if is_link(root) or not root.is_dir():
        return tags.Found(units, unreadable)
    try:
        children = sorted(root.iterdir(), key=lambda path: path.name)
    except OSError:
        return tags.Found(units, [{"path": ROUTINES_PREFIX, "reason": "unreadable"}])
    for folder in children:
        location = f"{ROUTINES_PREFIX}{folder.name}/"
        if folder.name.startswith((".", "_")):
            continue
        if is_link(folder):
            unreadable.append({"path": location, "reason": "link"})
            continue
        if not folder.is_dir():
            continue
        data, reason = tags.read_file(folder / TAG_NAME)
        if reason is not None:
            unreadable.append({"path": location, "reason": reason})
            continue
        if data is None and not (folder / DEFINITION_NAME).is_file():
            continue  # 定義もタグも無いフォルダはルーチンではない
        units.append(tags.read_unit(KIND, location, location.rstrip("/"), TAG_NAME, data, {}))
    return tags.Found(units, unreadable)


def scan_known(project: Path, log: RunLog) -> tuple[tags.Found, set[str]]:
    """ルーチンを走査し、読めない物・形の合わないタグを残して、目次に載る ID を返す（何も書かない）。

    作業の「使ったルーチン」を照らす ID は、patrol（``regenerate_index``）と sniff でこの 1 つの関数から求める。
    """
    found = scan(project)
    tags.log_found(KIND, found, log)
    return found, {row.id for row in tags.rows_of(found)}


def regenerate_index(project: Path, log: RunLog) -> tuple[dict, set[str]]:
    """ルーチンの目次を作り直し、``--json`` の ``index.routines`` と、目次に載せた ID を返す。

    ルーチンが 1 つも無く、目次も無ければ作らない（``no_routines``）。
    """
    found, known = scan_known(project, log)
    if not found.units and not found.unreadable and not (project / INDEX_PATH).is_file():
        # ルーチンが 1 つも無い案件に空の目次を作らない（作業の使ったルーチンは、どれも切れた参照になる）。
        log.event_sync("routine_index_written", stage="patrol", outcome="no_routines", listed=0)
        return {"path": INDEX_PATH, "outcome": "no_routines", "reason": None, "listed": 0}, known
    return tags.write_index(project, KIND, found, log), known
