"""``patrol --target work``: 各作業フォルダの ``TAG.md`` にタグを書き、作業とルーチンの目次を作る。

#3210・#3569・Issue #90。タグ（ドッグタグ）は作業フォルダ 1 つごとの ID と値で、型と Property は型の定義
（``core/object_types.yaml`` の ``work``）が決める。手順は 4 つの対象で共通（``tags.py``）で、
ここは作業に固有のことだけを持つ:

- 単位は作業フォルダ 1 つ。``3_Work/`` の直下と、日付で移した先（``YYYYMM/``・``YYYY/YYYYMM/`` の下。
  ``work_bury.py``、#3308）のフォルダを作業にする。直下の ``Routine/``（ルーチンの定義、#3380）は作業にしない。
  ドット・``_`` で始まるものは、どの深さでも単位にしない。リンク・ジャンクションは辿らない。``TAG.md`` も他の
  ファイルも無い空のフォルダには書かない
- 新しいタグの機械の値は日時だけ（フォルダ名の先頭の ``YYYYMMDD[_HHMM]``、無ければ更新時刻）。報告対象は利用者、
  前の作業・使ったルーチンは作った犬（Husky）が書く Property で、Doberman は書かず、LLM にも聞かない。話題だけを LLM
  （stage ``doberman-tag-work``）に聞く。資料はファイルの名前の一覧と、文字のファイル数件の先頭
- 古い形の ``TAG.md``（``summary``・``continues`` など）は形の合わないタグ（``unknown_key``）として報告し、書き換えも
  退避もしない
- 目次を作るときに、ルーチンの目次（``routine_tags``。``3_Work/Routine/`` のタグを集めるだけ）も作り、前の作業は作業の
  目次、使ったルーチンはルーチンの目次の ID と照らして切れた参照を報告する

段の順は、フォルダ構成 → 移動（``work_bury``。host で 1 回だけ。confined の子は host の結果を受け取る）→ 走査 →
タグ → 目次。``3_Work/MAINTENANCE.md``（#3574）が読めたら、移動は振り分けになり、走査は一覧のフォルダの中の 1 段も
作業として読む。拒否されたら移動・タグ・目次のどれもしない。``scan`` は LLM を使わない（``sniff`` からも呼べる）。
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from itertools import islice
from pathlib import Path

from doggies.commands.doberman import minutes_bury, patrol_sources, routine_tags, stages, tags, work_bury
from doggies.commands.doberman import maintenance as layouts
from doggies.commands.doberman.work_bury import WORK_RELDIR, period_like
from doggies.commands.work.folders import is_work_folder
from doggies.domain.doberman import maintenance as rules
from doggies.domain.doberman import tag as tag_rules
from doggies.domain.doberman.maintenance import Maintenance
from doggies.domain.doberman.tag import TAG_NAME
from doggies.paths import is_link
from doggies.services.llm.factory import resolve
from doggies.services.runlog import RunLog

HYDRATE_GLOBS = tuple(f"{WORK_RELDIR.as_posix()}/**/*{suffix}" for suffix in (".md", ".txt", ".csv"))
#: 資料に載せるファイルの数の上限（走査はここで止める）。
MAX_LISTED_FILES = 500
KIND = tags.Kind(
    kind="work",
    label="作業フォルダ",
    spec=stages.DOBERMAN_TAG_WORK,
    log_root=f"{WORK_RELDIR.as_posix()}/",
    resolve=lambda: resolve,  # 呼ぶときに引く（テストが差し替える）
)
INDEX_PATH = tags.index_path(KIND)


def _places(root: Path, unsupported: list[dict], layout: Maintenance | None = None) -> list[str]:
    """作業の場所（``3_Work/`` からの相対）。リンクと読めない月・年のフォルダは ``unsupported`` に残す。

    ``YYYYMM/`` と ``YYYY/YYYYMM/`` は月・年のフォルダとして降り、その中のフォルダを作業とする（移動の規則、
    ``work_bury.py``）。月・年の形の名前でも、``is_work_folder`` に当たるものは作業として扱い、中へ降りない。
    月・年のフォルダ自体は作業にしない。ドット・``_`` で始まるものは、どの深さでも除く。``3_Work/`` 直下の
    ``Routine/``（ルーチンの定義の置き場、#3380）は中へ降りずに除く（除いたことは移動の段が ``work_bury_kept`` の
    理由 ``routine_definitions`` で残す）。

    ``layout``（``3_Work/MAINTENANCE.md``、#3574）があれば、``3_Work/`` 直下の一覧の名前のフォルダは作業にせず、
    その中の 1 段のフォルダを作業とする（月・年のフォルダは探さない）。
    """
    found: list[str] = []

    def visit(directory: Path, prefix: str, *, months: bool, years: bool, top: bool = False) -> None:
        for child in sorted(directory.iterdir(), key=lambda p: p.name):
            place = f"{prefix}{child.name}"
            if child.name.startswith((".", "_")) or place == work_bury.ROUTINE_DIRNAME:
                continue
            if is_link(child):
                unsupported.append({"path": place, "reason": "link"})
                continue
            if not child.is_dir():
                continue
            if top and layout is not None and rules.listed(layout, child.name):
                try:
                    visit(child, f"{place}/", months=False, years=False)
                except OSError:
                    unsupported.append({"path": place, "reason": "unreadable"})
                continue
            period = (months or years) and period_like(child.name) and not is_work_folder(child)
            month = period and months and minutes_bury._folder_month(child.name) is not None
            year = period and years and bool(minutes_bury._YEAR.fullmatch(child.name))
            if not (month or year):
                found.append(place)
                continue
            try:
                # 月のフォルダの中は作業だけ、年のフォルダの中は月のフォルダだけを降りる。
                visit(child, f"{place}/", months=year, years=False)
            except OSError:
                unsupported.append({"path": place, "reason": "unreadable"})

    visit(root, "", months=True, years=True, top=True)
    return found


_FIRST = re.compile(r"v\d+|outputs")  # 作業の中で先に降りるフォルダ（版と成果物）


def _listing(folder: Path) -> list[str]:
    """作業フォルダの中のファイル（作業からの相対。ドットで始まるもの・``TAG.md``・リンクは除く）。

    版（``v{n}``）と ``outputs`` のフォルダを先に降り、件数の上限で成果物を落とさない。列挙できないフォルダが
    あれば ``OSError`` を上げ、作業ごと読めないものにする（黙って飛ばさない、#3667）。

    リンクかどうかは列挙で得たエントリの情報で判定し、1 件ずつ問い合わせ直さない（Box Drive などの同期フォルダでは
    1 件あたりの問い合わせが遅く、件数に比例して待たされる。Issue #208。``work_sources._names`` と同じエントリの判定）。
    """

    def visit(directory: Path, prefix: str) -> Iterator[str]:
        folders: list[str] = []
        names: list[str] = []
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name.startswith(".") or (not prefix and entry.name == TAG_NAME) or _entry_is_link(entry):
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    is_dir = False  # ``Path.walk`` と同じく、フォルダと分からなければファイルとして扱う
                (folders if is_dir else names).append(entry.name)
        for name in sorted(names):
            yield f"{prefix}{name}"
        for name in sorted(folders, key=lambda name: (not _FIRST.fullmatch(name), name)):
            yield from visit(directory / name, f"{prefix}{name}/")

    return list(islice(visit(folder, ""), MAX_LISTED_FILES))


def _entry_is_link(entry: os.DirEntry) -> bool:
    """エントリがリンク（symlink かジャンクション）か。

    エントリで判定できなければ ``is_link`` で問い合わせ直す（調べられなければリンクとして扱い、RunLog に残す。#3302）。
    ``work_sources._names`` はこの問い合わせ直しを持たない。
    """
    try:
        return entry.is_symlink() or entry.is_junction()
    except OSError:
        return is_link(Path(entry.path))


def scan(project: Path, log: RunLog | None = None, layout: Maintenance | None = None) -> tags.Found:
    """作業のタグの状態（LLM 不使用）。``layout`` は ``3_Work/MAINTENANCE.md``（#3574、``_places``）。"""
    root = project / WORK_RELDIR
    units: list[tags.Unit] = []
    unreadable: list[dict] = []
    skipped: list[dict] = []
    for place in _places(root, skipped, layout) if root.is_dir() else []:
        folder = root / place
        location = f"{WORK_RELDIR.as_posix()}/{place}/"
        data, reason = tags.read_file(folder / TAG_NAME)
        try:
            names = _listing(folder)
        except OSError:
            reason = reason or "unreadable"
            names = []
        if reason is not None:
            unreadable.append({"path": location, "reason": reason})
            continue
        if data is None and not names:
            continue  # 空のフォルダには書かない
        name = place.rsplit("/", 1)[-1]
        machine = {}
        if data is None:
            try:
                machine["date"] = tag_rules.date_from_name(name) or tag_rules.date_from_mtime(
                    os.stat(folder).st_mtime_ns
                )
            except OSError:
                unreadable.append({"path": location, "reason": "unreadable"})
                continue

        def material(folder: Path = folder, names: list[str] = names, name: str = name) -> str:
            return f"作業フォルダ: {name}\n\n" + tags.folder_material(folder, names)

        unit = tags.read_unit(KIND, location, location.rstrip("/"), TAG_NAME, data, machine, material)
        units.append(unit)
    units.sort(key=lambda unit: unit.location)
    units.sort(key=lambda unit: str(unit.tag.values.get("date") or unit.machine.get("date") or ""), reverse=True)
    skipped = [item | {"path": f"{WORK_RELDIR.as_posix()}/{item['path']}/"} for item in skipped]
    found = tags.Found(units, skipped + unreadable)
    if log is not None:
        tags.log_found(KIND, found, log)
    return found


def needs_llm(project: Path, limit: int, layout: Maintenance | None = None) -> bool:
    """LLM を呼ぶ（= confined で再実行する）か。"""
    if limit <= 0 or not (project / WORK_RELDIR).is_dir():
        return False
    return bool(scan(project, layout=layout).pending)


def run_tags(project: Path, log: RunLog, *, limit: int, backend_name: str, layout: Maintenance | None = None) -> dict:
    """タグの無い・欠けた作業を新しい順に ``limit`` 件まで書き、``--json`` の ``tag`` を返す。"""
    found = scan(project, log, layout)
    return tags.tag_units(project, KIND, found, log, limit=limit, backend_name=backend_name)


def regenerate_index(
    project: Path,
    log: RunLog,
    layout: Maintenance | None = None,
    *,
    reissue: bool = False,
    routine_ids: set[str] | None = None,
) -> dict:
    """ルーチンの ID と照らして作業の目次を作り直す。``reissue`` なら、先に同じ ID の複製に新しい ID を付け直す。

    ``routine_ids`` が無ければルーチンの目次もここで作り直し、その結果を ``index.routines`` に載せる。呼ぶ側が
    ルーチンの目次を作り直して ID を渡したとき（``patrol --index``）は、作業の目次だけを作る。
    """
    patrol_sources.observe(project, "work")
    routines = None
    if routine_ids is None:
        routines, routine_ids = routine_tags.regenerate_index(project, log)
    index = tags.regenerate_index(
        project,
        KIND,
        lambda: scan(project, layout=layout),
        log,
        reissue=reissue,
        known={routine_tags.KIND.kind: routine_ids},
    )
    return index if routines is None else index | {"routines": routines}


def patrol_work(
    project: Path,
    log: RunLog,
    *,
    limit: int,
    backend_name: str,
    dry_run: bool = False,
    bury_run: str | None = None,
    steps: frozenset[str] = frozenset({"bury", "tag"}),
    judge_limit: int | None = None,
    routine_ids: set[str] | None = None,
) -> dict:
    """``patrol --target work`` の段: フォルダ構成 → 移動 → タグ → 目次。``dry_run`` なら何も変えない。

    ``bury_run`` は host が移動を済ませた実行の run_id（confined の子だけ）。``steps`` は行う段（#3399）。
    フォルダ構成 ``3_Work/MAINTENANCE.md``（#3574）が拒否されたら移動・タグ・目次のどれもしない
    （``maintenance_rejected``）。読めたら日付の移動の代わりに振り分け（判断は ``judge_limit`` 件まで。``None`` なら
    ``limit``）、走査は一覧のフォルダの中も読む。同じ ID のタグは目次の段が付け直す（``bury`` だけの実行は
    付け直さない、``tags.reissues``）。``routine_ids`` は ``regenerate_index`` へ渡す。
    """
    index: dict = {"path": INDEX_PATH}
    summary: dict = {}
    found_layout = layouts.load(project, "work", log)
    if found_layout.outcome != "absent":
        summary["maintenance"] = found_layout.summary()
    if found_layout.rejection is not None:
        moved = work_bury.carried(project, log, bury_run) if bury_run else minutes_bury.empty_report(dry_run=dry_run)
        skipped = {"outcome": "skipped", "reason": "maintenance_rejected", "listed": 0}
        tag = tags.idle("maintenance_rejected", limit, None)
        return summary | {"bury": moved, "tag": tag, "index": index | skipped}
    layout = found_layout.classifier  # 一覧の無い organize: month は日付の整理（#3613）
    judge = limit if judge_limit is None else judge_limit
    moved = (
        work_bury.run(
            project, log, layout, judge_limit=judge, backend_name=backend_name, dry_run=dry_run, bury_run=bury_run
        )
        if "bury" in steps
        else None
    )
    result = summary | ({"bury": moved} if moved is not None else {})
    if dry_run:
        found = scan(project, log if "tag" in steps else None, layout)
        if "tag" in steps:
            result["tag"] = tags.idle("dry_run", limit, found)
        dry = {"outcome": "dry_run", "reason": None, "listed": len(tags.rows_of(found))}
        return result | {"index": index | dry}
    if not (project / WORK_RELDIR).is_dir():
        missing = {"outcome": "work_dir_missing", "reason": None, "listed": 0}
        if (project / INDEX_PATH).is_file():
            missing = regenerate_index(project, log, layout, routine_ids=routine_ids)
        else:
            log.event_sync("work_index_written", stage="patrol", outcome="work_dir_missing", listed=0)
        return result | {"tag": tags.idle("work_dir_missing", limit, None), "index": index | missing}
    if "tag" in steps:
        result["tag"] = run_tags(project, log, limit=limit, backend_name=backend_name, layout=layout)
    made = regenerate_index(project, log, layout, reissue=tags.reissues(steps), routine_ids=routine_ids)
    return result | {"index": index | made}
