"""``patrol --target work`` の作業をしまう段（bury）: 先月以前の作業を月・年のフォルダへしまう（LLM 不使用、#3308）

議事録をしまう段（``minutes_bury.py``、#3205）と同じ規則と部品を使う。host で、走査・``TAG.md`` の補完・目次より前に
走る。移動先は作業フォルダ名の先頭の日付だけで決まり、更新日時は使わない。承認は求めない。使う操作は rename と
フォルダの作成だけで、名前を変えない・上書きしない・削除しない・``3_Work/`` の外へ出さない。``dry_run`` では何も
変えず、予定の一覧だけを返す（``doberman sniff`` の ``bury``・``movable`` もこれを使う）。

## 規則

基準は実行時の現地の日付（段の始めに 1 回だけ取る）。当月を Y 年 M 月とする。

- ``3_Work/`` 直下の作業フォルダ（名前が正しい日付の ``YYYYMMDD_`` で始まるもの）
  - 当月 → 動かさない
  - 今年の先月以前 → ``3_Work/YYYYMM/<名前>/``
  - 去年以前 → ``3_Work/YYYY/YYYYMM/<名前>/``
- ``3_Work/`` 直下の月のフォルダ（名前が正しい ``YYYYMM``）
  - 去年以前 → ``3_Work/YYYY/YYYYMM`` へフォルダごと移す。移動先に同じ月のフォルダがあれば、中の作業を 1 件ずつ
    移し、空になっても元のフォルダは残す（議事録と同じ）
  - 今年の月のフォルダは動かさない
- 年のフォルダ（4 桁）は触らない
- ``3_Work/`` 直下の ``Routine/``（``ROUTINE_DIRNAME``。ルーチンの定義の置き場、#3380）は作業ではない。中へ降りず、
  何も動かさない。月・年のフォルダの中の同じ名前のフォルダは、ほかの作業と同じに扱う
- 月・年の形の名前でも、直下に ``TAG.md``・``v{n}/`` のどちらかを持つものは作業（``is_work_folder``）として扱い、
  日付の無い作業として動かさない

作業の中身は見ない。``TAG.md`` を書き換えない。先月以前のフォルダには原則として書き込まれない（#3307）ことを
前提にし、同期や書き込みの途中のものを見送るため、移す直前に 1 秒おいて 2 回、フォルダの中のファイルの一覧と
サイズを測る（同じサイズの書き換えは見分けない。作業中でないことの保証ではない）。

## 動かさなかった理由（RunLog の ``work_bury_kept`` の ``reason``）

| 理由 | 意味 |
|---|---|
| ``routine_definitions`` | 直下の ``Routine/``。ルーチンの定義の置き場で作業ではない（走査・目次からも外す） |
| ``undated`` | 名前が日付で始まらない（日付として正しくないもの、月・年の形の名前の作業を含む） |
| ``future_date`` | 日付が当月より後 |
| ``hidden`` | ドットで始まる |
| ``reserved_name`` | ``_`` で始まる |
| ``not_work`` | フォルダではない（直下・月のフォルダの中のファイル） |
| ``linked_entry`` | リンク・junction |
| ``linked_destination`` | 移動先のフォルダがリンク・junction |
| ``destination_exists`` | 移動先に同じ名前がある |
| ``path_too_long`` | 移した先で ``TAG.md`` のパスが長さの上限を超える（``records.fits``、#3296） |
| ``still_changing`` | 1 秒おいた 2 回の計測で、ファイルの一覧かサイズが変わった（同期・書き込みの途中） |
| ``unreadable`` | フォルダの中を測れなかった |
| ``folder_left_after_merge`` | 中を 1 件ずつ移した後の、元の月のフォルダ（消さない） |

## ``MAINTENANCE.md`` による振り分け（#3574）

``3_Work/MAINTENANCE.md``（``maintenance.py``）が読めたときは、上の日付の規則を使わず、``bury_works_by_layout`` が
作業フォルダを一覧のフォルダへフォルダごと移す。どのフォルダへ入れるかは LLM が 1 件ずつ選び（判断・記録・報告は
``bury.py``）、移動は上と同じ関門（``_blocked``）と適用（``_apply_all``）で行う。

- 候補: 直下と、月・年のフォルダ（``YYYYMM/``・``YYYY/YYYYMM/``）の中の作業フォルダ。作業フォルダ（振り分けの単位、
  ``is_work_unit``）は、名前が正しい日付の ``YYYYMMDD_`` で始まるか、直下に ``v{n}/`` を持つフォルダ。``TAG.md`` だけを
  持つフォルダは単位にしない（Doberman が補完で ``TAG.md`` を書いた利用者のフォルダを動かさないため）
- 直下の作業のうち、名前の日付が今日（実行時の現地の日付）のものは動かさない（``current_day``。作業ごとの処理中の
  印は無く、Husky が書いている途中でありうる。日をまたいだ続きは新しいフォルダになる）
- 一覧のフォルダ（``listed_folder``）・単位でない利用者のフォルダ（``user_folder``）・``MAINTENANCE.md``
  （``maintenance_file``）は動かさない。移動先は ``3_Work/<一覧のフォルダ>/<同じ名前>/``。空になった月・年の
  フォルダは消さない
- 判断の資料（``_material``）は作業の名前・``TAG.md`` の概要・最新版の成果物のファイル名（目次の行と同じ範囲）だけで、
  ファイルの本文は読まない。判断の記録の鍵は資料の sha256

rename が OS のエラーで失敗したもの（同期フォルダでの WinError 5、#3019 など）は ``work_bury_failed`` に残し、
元の場所に残る。次の実行が同じ規則でやり直す（冪等）。

移動は host で 1 回だけ行う。``patrol`` が LLM のために confined の子を起こすときは、host が ``hand_off`` で結果を
``.doggies/doberman/patrol/work-bury.json`` に置き、子は ``carried`` で host の run_id と照合して読む（子は移動しない。
読み終えたら消し、``work_bury_carried`` に残す）。
"""

from __future__ import annotations

import os
from datetime import date
from hashlib import sha256
from pathlib import Path

from rich.console import Console

from doggies.commands.doberman import bury, minutes_bury, records, work_sources
from doggies.commands.work.folders import is_work_folder
from doggies.commands.doberman.minutes_bury import _Move, _Report
from doggies.commands.doberman.chat_lock import SessionLockError
from doggies.domain.doberman import maintenance as rules
from doggies.domain.doberman.maintenance import Maintenance
from doggies.domain.doberman.tag import TAG_NAME
from doggies.paths import WORK_DIR, WORK_VERSION, is_reparse_point
from doggies.services.runlog import RunLog

WORK_RELDIR = WORK_DIR
#: ``3_Work/`` 直下のルーチンの定義の置き場（``Routine/<名前>/SKILL.md``、#3380）。作業として扱わない。
ROUTINE_DIRNAME = "Routine"
HANDOFF_NAME = "work-bury.json"
EVENTS = {
    "kept": "work_bury_kept",
    "planned": "work_bury_planned",
    "moved": "work_buried",
    "failed": "work_bury_failed",
}

_STAGE = "patrol"

#: 振り分けの資料に載せる成果物の数。
MAX_OUTPUTS = 10


def period_like(name: str) -> bool:
    """名前が月（``YYYYMM``）・年（``YYYY``）のフォルダの形か。"""
    return minutes_bury._folder_month(name) is not None or bool(minutes_bury._YEAR.fullmatch(name))


# ---------------------------------------------------------------------------
# 計画（何も変えない）
# ---------------------------------------------------------------------------


def _plan_work(entry: Path, today: date, report: _Report) -> _Move | None:
    """直下の作業フォルダ 1 つ。動かすなら移動、動かさないなら理由を報告に残して ``None``。"""
    name = entry.name
    current = f"{today:%Y%m}"
    if (month := minutes_bury._file_month(name)) is None:
        reason = "undated"
    elif month == current:
        report.data["stayed_current_month"] += 1
        return None
    elif month > current:
        reason = "future_date"
    else:
        return _Move("work", Path(name), minutes_bury._month_dir(month, today) / name)
    report.kept(Path(name), reason)
    return None


def _not_candidate(entry: Path) -> str | None:
    """``3_Work/`` 直下のもののうち、作業にも月・年のフォルダにもしないものの理由（日付の整理と振り分けで共通）。

    ``Routine/`` はリンクでも名前で外し、中へ降りない。``maintenance_file`` は直下の ``MAINTENANCE.md``（振り分けと、
    一覧の無い ``organize: month`` の日付の整理で出会う、#3613）。
    """
    name = entry.name
    if name.startswith("."):
        return "hidden"
    if name == ROUTINE_DIRNAME:
        return "routine_definitions"
    if is_reparse_point(entry):
        return "linked_entry"
    if not entry.is_dir():
        return "maintenance_file" if rules.is_file_name(name) else "not_work"
    return "reserved_name" if name.startswith("_") else None


def _not_inner(child: Path) -> str | None:
    """月のフォルダの中のもののうち、作業にしないものの理由（日付の整理と振り分けで共通）。

    ドットで始まるものは、呼ぶ側が理由を残さずに除く。
    """
    if is_reparse_point(child):
        return "linked_entry"
    if not child.is_dir():
        return "not_work"
    return "reserved_name" if child.name.startswith("_") else None


def _plan_month(root: Path, name: str, today: date, report: _Report) -> tuple[list[_Move], bool]:
    """直下の去年以前の月のフォルダ。``(移動, 1 件ずつ移すか)``。今年の月のフォルダと年のフォルダは何もしない。"""
    month = minutes_bury._folder_month(name)
    if month is None or int(month[:4]) >= today.year:
        return [], False
    destination = minutes_bury._month_dir(month, today)
    if not os.path.lexists(root / destination):
        return [_Move("folder", Path(name), destination)], False
    moves: list[_Move] = []
    for child in sorted((root / name).iterdir(), key=lambda p: p.name):
        inner = Path(name, child.name)
        if child.name.startswith("."):
            continue
        if reason := _not_inner(child):
            report.kept(inner, reason)
        else:
            moves.append(_Move("work", inner, destination / child.name))
    return moves, True


def _plan(root: Path, today: date, report: _Report) -> tuple[list[_Move], list[_Move], list[str]]:
    """``(月のフォルダの移動, 作業の移動, 1 件ずつ移す月のフォルダ)`` を返す。動かさないものは報告に残す。"""
    folders: list[_Move] = []
    works: list[_Move] = []
    merged: list[str] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        name = entry.name
        if reason := _not_candidate(entry):
            report.kept(Path(name), reason)
        elif period_like(name) and not is_work_folder(entry):
            moves, merging = _plan_month(root, name, today, report)
            (works if merging else folders).extend(moves)
            merged += [name] if merging else []
        elif move := _plan_work(entry, today, report):
            works.append(move)
    return folders, works, merged


def _too_long(root: Path, move: _Move) -> bool:
    """移した先で ``TAG.md``（月のフォルダごとなら中の各作業の ``TAG.md``）のパスが上限を超えるか。

    stellar:debt(scope) 調べるのは TAG.md だけで、作業の中の深いファイルの長さは見ない（#3308 の決定）。
    upgrade: 移した先で長さを超えるファイルがあれば動かさない
    """
    destination = root / move.destination
    if move.kind == "work":
        return not records.fits(destination, TAG_NAME)
    works = (child.name for child in (root / move.source).iterdir() if child.is_dir() and not is_reparse_point(child))
    return not all(records.fits(destination / name, TAG_NAME) for name in works)


def _blocked(root: Path, move: _Move) -> str | None:
    if minutes_bury._linked_destination(root, move.destination.parent):
        return "linked_destination"
    if os.path.lexists(root / move.destination):
        return "destination_exists"
    if _too_long(root, move):
        return "path_too_long"
    return None


# ---------------------------------------------------------------------------
# 適用
# ---------------------------------------------------------------------------


def _listing(folder: Path) -> tuple[tuple[str, int], ...] | None:
    """フォルダの中のファイルの ``(相対パス, バイト数)``（リンクは辿らない）。測れなければ ``None``。"""
    found: list[tuple[str, int]] = []
    try:
        for directory, folders, names in folder.walk():
            folders[:] = [name for name in folders if not is_reparse_point(directory / name)]
            for name in names:
                path = directory / name
                found.append((path.relative_to(folder).as_posix(), path.lstat().st_size))
    except OSError:
        return None
    return tuple(sorted(found))


def _apply(project: Path, move: _Move, report: _Report) -> None:
    try:
        minutes_bury._rename(project, move.source, move.destination, base=WORK_RELDIR)
    except FileExistsError:
        report.kept(move.source, "destination_exists")
    except (OSError, SessionLockError) as exc:
        report.failed(move, exc, None)
    else:
        report.moved(move)


def _apply_all(project: Path, root: Path, ready: list[_Move], report: _Report) -> None:
    """関門を通った移動を行う。1 秒おいた 2 回の計測で一覧かサイズが変わったものは見送る。"""
    first = {move: _listing(root / move.source) for move in ready}
    if ready:
        minutes_bury._sleep(minutes_bury.SETTLE_INTERVAL_S)
    for move in ready:
        if first[move] is None:
            report.kept(move.source, "unreadable")
        elif _listing(root / move.source) != first[move]:
            report.kept(move.source, "still_changing")
        else:
            _apply(project, move, report)


def bury_works(project: Path, log: RunLog, *, dry_run: bool) -> dict:
    """作業をしまう段（bury）。``dry_run`` なら何も変えない。結果は ``patrol --json`` の ``bury``（議事録と同形）。"""
    today = minutes_bury._today()
    report = _Report(log, today, dry_run, EVENTS)
    root = project / WORK_RELDIR
    if root.is_dir() and (is_reparse_point(root) or not root.resolve().is_relative_to(project.resolve())):
        report.kept(Path("."), "linked_entry")
    elif root.is_dir():
        # 月のフォルダの繰り上げを先に、作業の移動を後にする（繰り上げた後の YYYY/YYYYMM/ の下へ移せるように）。
        folders, works, merged = _plan(root, today, report)
        ready: list[_Move] = []
        for move in folders + works:
            if reason := _blocked(root, move):
                report.kept(move.source, reason)
            else:
                ready.append(move)
        if dry_run:
            for move in ready:
                report.moved(move)
        else:
            _apply_all(project, root, ready, report)
        for name in merged:
            report.kept(Path(name), "folder_left_after_merge")
    data = report.data
    log.event_sync(
        "work_bury_completed",
        stage=_STAGE,
        today=data["today"],
        mode="dry_run" if dry_run else "apply",
        stayed=data["stayed_current_month"],
        moved=len(data["moved"]),
        planned=len(data["planned"]),
        kept=len(data["kept"]),
        failed=len(data["failed"]),
    )
    if data["failed"]:
        log.mark_failed("work_bury_failed", count=len(data["failed"]))
    return data


# ---------------------------------------------------------------------------
# MAINTENANCE.md による振り分け（#3574）
# ---------------------------------------------------------------------------


def is_work_unit(folder: Path) -> bool:
    """振り分けの単位か: 名前が正しい日付の ``YYYYMMDD_`` で始まるか、直下に ``v{n}/`` を持つ。

    ``TAG.md`` だけでは単位にしない（``is_work_folder`` と違う）。読めなければ ``OSError``。
    """
    if minutes_bury._file_month(folder.name) is not None:
        return True
    return any(
        WORK_VERSION.fullmatch(child.name) and child.is_dir() and not is_reparse_point(child)
        for child in folder.iterdir()
    )


def _unit(root: Path, relative: Path, kept: bury.Kept) -> bool:
    try:
        if is_work_unit(root / relative):
            return True
    except OSError:
        kept(relative, "unreadable")
        return False
    kept(relative, "user_folder")
    return False


def _period_works(root: Path, folder: Path, kept: bury.Kept, *, year: bool) -> list[Path]:
    """月のフォルダ（``year`` なら年のフォルダ）の中の作業。年のフォルダの中は月のフォルダへも降りる。"""
    found: list[Path] = []
    try:
        children = sorted((root / folder).iterdir(), key=lambda p: p.name)
    except OSError:
        kept(folder, "unreadable")
        return []
    for child in children:
        relative = folder / child.name
        if child.name.startswith("."):
            continue
        if reason := _not_inner(child):
            kept(relative, reason)
        elif year and minutes_bury._folder_month(child.name) and not is_work_folder(child):
            found += _period_works(root, relative, kept, year=False)
        elif _unit(root, relative, kept):
            found.append(relative)
    return found


def _layout_sources(root: Path, maintenance: Maintenance, today: date, kept: bury.Kept) -> list[Path]:
    """振り分けの候補の作業（``3_Work/`` からの相対）。候補でないものは理由を ``kept`` に残す。"""
    found: list[Path] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        name, relative = entry.name, Path(entry.name)
        if reason := _not_candidate(entry):
            kept(relative, reason)
        elif rules.listed(maintenance, name):
            kept(relative, "listed_folder")
        elif period_like(name) and not is_work_folder(entry):
            found += _period_works(root, relative, kept, year=bool(minutes_bury._YEAR.fullmatch(name)))
        elif not _unit(root, relative, kept):
            continue
        elif name.startswith(f"{today:%Y%m%d}_"):
            kept(relative, "current_day")
        else:
            found.append(relative)
    return found


def _material(project: Path, place: Path) -> str:
    """判断の資料: 作業の名前・タグの話題と報告対象・最新版の成果物のファイル名。ファイルの本文は読まない。

    タグは Doberman の整備と同じ読み方で読み、型の定義に合うタグ（``incomplete``・``complete``）からだけ値を取る。
    合わないタグ（古い形の ``summary`` を含む）からは何も読まない（Issue #87 決定 7、Issue #106）。
    """
    source = work_sources.read(project, place.as_posix())
    tag = work_sources.read_work_tag(source.raw)
    values = tag.values if tag.state in ("incomplete", "complete") else {}
    topics = values.get("topics")
    report_to = values.get("report_to")
    outputs = source.shape.outputs
    lines = [f"作業の名前: {place.name}"]
    if isinstance(topics, list) and topics:
        lines.append("話題: " + " / ".join(topics))
    if isinstance(report_to, str) and report_to:
        lines.append(f"報告対象: {report_to}")
    if outputs:
        more = f"（{len(outputs)} 件中 {MAX_OUTPUTS} 件）" if len(outputs) > MAX_OUTPUTS else ""
        lines.append(f"成果物{more}: " + " / ".join(outputs[:MAX_OUTPUTS]))
    return "\n".join(lines)


def layout_candidates(project: Path, maintenance: Maintenance, kept: bury.Kept) -> list[bury.Candidate]:
    """振り分けの候補と資料。判断の記録の鍵は資料の sha256（作業はフォルダなので内容のハッシュが無い）。"""
    root = project / WORK_RELDIR
    if not root.is_dir():
        return []
    if is_reparse_point(root) or not root.resolve().is_relative_to(project.resolve()):
        kept(Path("."), "linked_entry")
        return []
    candidates = []
    for place in _layout_sources(root, maintenance, minutes_bury._today(), kept):
        try:
            material = _material(project, place)
        except (OSError, SessionLockError, records.JournalError):
            kept(place, "unreadable")
            continue
        candidates.append(bury.Candidate(place, sha256(material.encode("utf-8")).hexdigest(), material))
    return candidates


def needs_judgement(project: Path, maintenance: Maintenance) -> bool:
    """host の判定: まだ判断していない作業があるか（RunLog には書かない）。"""
    candidates = layout_candidates(project, maintenance, lambda *_: None)
    return bury.needs_judgement(project, "work", maintenance, candidates)


def bury_works_by_layout(
    project: Path, log: RunLog, maintenance: Maintenance, *, limit: int, backend_name: str, dry_run: bool
) -> dict:
    """作業を ``MAINTENANCE.md`` のフォルダへフォルダごとしまう。``--json`` の ``bury``（判断の結果 ``judge`` つき）。

    ``dry_run``・``limit`` 0・confined の子の外では LLM を呼ばず、記録済みの判断だけで移す。
    """
    report = bury.Report(log, "work", dry_run)
    candidates = layout_candidates(project, maintenance, report.kept)
    store, judged = bury.judge(
        project, log, "work", maintenance, candidates, limit=limit, backend_name=backend_name, dry_run=dry_run
    )
    root = project / WORK_RELDIR
    ready: list[_Move] = []
    for candidate, folder in bury.decide(candidates, store, report):
        move = _Move("work", candidate.source, Path(folder) / candidate.source.name)
        if reason := _blocked(root, move):
            report.kept(candidate.source, reason)
        else:
            ready.append(move)
    if dry_run:
        for move in ready:
            report.moved(move)
    else:
        _apply_all(project, root, ready, report)
    return bury.complete(log, "work", report, judged)


# ---------------------------------------------------------------------------
# host から confined の子への受け渡しと、人向けの表示
# ---------------------------------------------------------------------------


def hand_off(project: Path, log: RunLog, data: dict) -> None:
    """host でしまった結果を子へ渡す（議事録の受け渡しと別のファイル）。"""
    minutes_bury.hand_off(project, log, data, name=HANDOFF_NAME)


def run(
    project: Path,
    log: RunLog,
    layout: Maintenance | None,
    *,
    judge_limit: int,
    backend_name: str,
    dry_run: bool,
    bury_run: str | None = None,
) -> dict:
    """移動の段。フォルダ構成があれば振り分け、無ければ日付の移動（host が済ませていれば、その結果）。"""
    if layout is not None:
        return bury_works_by_layout(project, log, layout, limit=judge_limit, backend_name=backend_name, dry_run=dry_run)
    if bury_run is None:
        return bury_works(project, log, dry_run=dry_run)
    return carried(project, log, bury_run)


def carried(project: Path, log: RunLog, host_run_id: str) -> dict:
    """子の側: host が渡した、しまった結果。"""
    return minutes_bury.carried(project, log, host_run_id, name=HANDOFF_NAME, event="work_bury_carried")


_REASON_TEXT = {
    "undated": "フォルダ名に日付がありません",
    "future_date": "日付が今月より後です",
    "reserved_name": "_ で始まる名前です",
    "not_work": "作業フォルダではありません",
    "linked_entry": "リンクです（たどりません）",
    "linked_destination": "移動先がリンクのフォルダです",
    "destination_exists": "移動先に同じ名前のフォルダがあります",
    records.PATH_TOO_LONG: "移した先で TAG.md のパスが長すぎます（Windows の 260 文字の上限）",
    "still_changing": "書き込みの途中です",
    "unreadable": "フォルダの中を読めません",
    "folder_left_after_merge": "中身を移したので、空のフォルダが残っています",
}


def print_report(bury: dict, console: Console, errors: Console) -> None:
    """移動の結果を人向けに出す（形は議事録と同じ）。"""
    minutes_bury.print_report(bury, console, errors, reasons=_REASON_TEXT)
