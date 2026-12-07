"""``patrol --target data`` の bury: ``2_Data/`` 直下のファイルをフォルダへしまう（#3393、#3501）。

判断の記録・LLM の呼び出し・報告は対象によらない ``bury.py``、走査は ``data_scan.py``、タグは ``data_tags.py`` に
ある。ここはデータに固有のことだけを持つ。直置きのファイルにはタグを付けられない（タグはフォルダ単位）ので、すべてフォルダへ移す。

- データの ``MAINTENANCE.md`` に ``folders`` があれば、LLM が選んだ一覧のフォルダへ移す。どこにも当てはまらない
  （``undecided``）ものと、一覧の無いときの全部は、1 件ずつ ``{YYYYMMDD}_{短い名前}/`` を作って移す
  （``layout: "folder"``）。日付は名前の日付、以前のメタデータの初めて見つけた日、実行の日の順
- ``organize: month``（#3613）なら、その資料フォルダを日付の年月 ``{YYYYMM}/`` の下に作る（年をまたいでも
  ``2_Data/{YYYYMM}/``）。年月は Python が決め、LLM には聞かない。``organize`` の無いときは今までどおり直下に作る
- 判断と短い名前の資料は、ファイル 1 件の値（種類・概要・短い名前）。以前のメタデータにあれば LLM に聞かず、
  短い名前はその話題から作る。値はどこにも書かず、同じ実行のタグの行に使う
- LLM に聞くのは ``tag`` も行う実行だけ（``limit``）。聞くのは、この実行で移せるもの（判断の上限の中か、判断済み）
- 移した後のフルパスが 260 文字以上になるものは移さない（``path_too_long``）。最短の名前でも収まらなければ LLM に
  聞く前に見送り、短い名前が長すぎるときは収まる長さで切る
- フォルダ（一覧にあるもの・利用者のもの・``ChatAttachments``）は、フォルダごとも中身も動かさない
- 移す前に 1 回だけ待って測り直し、走査のときとバイト数か更新日時が違えば見送る（``still_changing``）
- 移したデータは、バイト数と更新日時の印（``data-hashes.json``）を新しい場所へ移す
"""

from __future__ import annotations

import asyncio
import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

from doggies.commands.doberman import bury, minutes_bury, records, tagging
from doggies.commands.doberman.chat_lock import SessionLockError
from doggies.commands.doberman.data_scan import (
    DATA_RELDIR,
    Examiner,
    File,
    Scan,
    data_exclusion,
    read_cache,
    read_legacy,
    scan,
    write_cache,
)
from doggies.commands.doberman.data_tags import ask_files
from doggies.domain.doberman import data_tag
from doggies.domain.doberman import maintenance as rules
from doggies.domain.doberman.maintenance import UNDECIDED, Maintenance
from doggies.paths import is_link
from doggies.services import confinement
from doggies.services.runlog import RunLog

#: ``{YYYYMMDD}_`` の長さ。
_DATED = 9
#: ``{YYYYMM}/`` の長さ（``organize: month``、#3613）。
_MONTH = 7
#: 置き換えの一時ファイルの名前の長さ（``records._TEMPORARY_CHARS``）。
_TEMPORARY_CHARS = 13
_KEYS: tuple[str, ...] = ("kind", "summary", "short_name")
_PENDING_TAG = "pending_loose_tag"
#: 以前のメタデータの ``first_seen`` の先頭（ASCII の数字だけ）。
_ISO_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?![0-9])")


def _room(root: Path, name: str, monthly: bool = False) -> int:
    """``[{YYYYMM}/]{YYYYMMDD}_{短い名前}/`` の短い名前に使える字数。

    移したファイルと ``TAG.md`` のフルパスを 259 字以内にする。
    """
    longest = max(len(name), len(data_tag.TAG_NAME), _TEMPORARY_CHARS)
    parent = _MONTH if monthly else 0
    return records.WINDOWS_MAX_PATH - len(os.path.abspath(root)) - 1 - parent - _DATED - 1 - longest


def _keep_others(root: Path, found: Scan, maintenance: Maintenance | None, kept: bury.Kept) -> None:
    """直下のファイル以外（フォルダ・隠しファイル・リンク・扱えないもの）を、動かさない理由とともに残す。"""
    unsupported = {item["path"]: item["reason"] for item in found.unsupported}
    loose = {file.path for file in found.loose}
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        name, relative = entry.name, Path(entry.name)
        if reason := data_exclusion(name, top=True):
            kept(relative, reason)
        elif is_link(entry):
            kept(relative, "linked_entry")
        elif entry.is_dir():
            if name.casefold() == "chatattachments":
                kept(relative, "chat_attachments")
            elif maintenance is not None and rules.listed(maintenance, name):
                kept(relative, "listed_folder")
            else:
                kept(relative, "user_folder")
        elif name in unsupported:
            kept(relative, unsupported[name])
        elif name not in loose:
            kept(relative, "unreadable")


def _material(file: File, values: dict) -> str:
    """判断の資料: 場所・大きさと、ファイル 1 件の値（中身は読まない）。"""
    lines = [f"場所: {DATA_RELDIR.as_posix()}/{file.path}", f"大きさ: {file.size} バイト"]
    for key, label in (("kind", "種類"), ("summary", "概要")):
        if isinstance(value := values.get(key), str) and value:
            lines.append(f"{label}: {value}")
    return "\n".join(lines)


def needs_judgement(project: Path, maintenance: Maintenance) -> bool:
    """host の判定: まだ判断していない直置きのファイルがあるか（中身は読まない。RunLog には書かない）。"""
    if not (project / DATA_RELDIR).is_dir():
        return False
    store = bury.read_store(project, "data", maintenance, None)
    return any(file.digest is None or file.digest not in store for file in scan(project).loose)


def _stat(path: Path) -> tuple[int, int] | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return info.st_size, info.st_mtime_ns


def _blocked(root: Path, move: minutes_bury._Move) -> str | None:
    if minutes_bury._linked_destination(root, move.destination.parent):
        return "linked_destination"
    return "destination_exists" if os.path.lexists(root / move.destination) else None


def _rename_one(project: Path, move: minutes_bury._Move, report: bury.Report, layout: str) -> bool:
    try:
        minutes_bury._rename(project, move.source, move.destination, base=DATA_RELDIR)
    except FileExistsError:
        report.kept(move.source, "destination_exists")
    except (OSError, SessionLockError) as exc:
        report.failed(move, exc, None)
    else:
        report.moved(move, layout)
        return True
    return False


def _apply(
    project: Path, moves: list[tuple[minutes_bury._Move, str]], files: dict[str, File], report: bury.Report
) -> list[minutes_bury._Move]:
    """関門を通った移動を行い、移したものを返す。走査の後に変わった・書き込み中のものは見送る。"""
    root = project / DATA_RELDIR
    ready = []
    for move, layout in moves:
        if reason := _blocked(root, move):
            report.kept(move.source, reason)
        else:
            ready.append((move, layout))
    if report.data["dry_run"]:
        for move, layout in ready:
            report.moved(move, layout)
        return []
    first = {move: _stat(root / move.source) for move, _ in ready}
    if ready:
        minutes_bury._sleep(minutes_bury.SETTLE_INTERVAL_S)
    moved = []
    for move, layout in ready:
        file = files[move.source.as_posix()]
        # stellar:debt(scope) 聞いた後に移せなかったもの（still_changing・destination_exists）は次の実行で聞き直す。
        # upgrade: 値を残す置き場
        if first[move] != (file.size, file.mtime) or _stat(root / move.source) != first[move]:
            report.kept(move.source, "still_changing")
        elif _rename_one(project, move, report, layout):
            moved.append(move)
    return moved


def _carry_cache(project: Path, moved: list[minutes_bury._Move], log: RunLog) -> None:
    """移したデータの、バイト数と更新日時の印を新しい場所へ移す（中身を読み直さずにタグを付けられる）。"""
    cache = read_cache(project, log)
    before = dict(cache)
    for move in moved:
        if (entry := cache.pop(move.source.as_posix(), None)) is not None:
            entry.pop(_PENDING_TAG, None)
            cache[move.destination.as_posix()] = entry
    write_cache(project, cache, before, log)


def _own_folder(root: Path, file: File, values: dict, today: str, monthly: bool = False) -> Path:
    """``[{YYYYMM}/]{YYYYMMDD}_{短い名前}/<名前>``。短い名前はフルパスが 259 字に収まる長さで切る。

    ``monthly``（``organize: month``、#3613）なら、資料フォルダの日付の年月のフォルダの下に置く。
    """
    room = min(_room(root, file.name, monthly), data_tag.MAX_NAME_CHARS)
    name = data_tag.short_name(values.get("short_name") or "", room)
    name = name or data_tag.short_name(Path(file.name).stem, room) or data_tag.short_name("データ", room)
    day = data_tag.name_date(file.name) or values.get("date") or today
    folder = Path(f"{day}_{name}") / file.name
    return Path(day[:6]) / folder if monthly else folder


def _first_seen_day(value: object) -> str | None:
    """以前のメタデータの ``first_seen``（``YYYY-MM-DD`` で始まる文字列）を ``YYYYMMDD`` に。

    型しか確かめていない信用しない値なので、形と暦（月・日）を確かめてからパスに使う。合わなければ ``None``
    （実行の日へ回す）。
    """
    if not isinstance(value, str) or not _ISO_DAY.match(value):
        return None
    try:
        datetime.strptime(value[:10], "%Y-%m-%d")
    except ValueError:
        return None
    return value[:10].replace("-", "")


def _legacy_values(file: File, meta: data_tag.Meta) -> dict:
    values = meta.values
    short = values.get("topic") or Path(file.name).stem
    day = _first_seen_day(values.get("first_seen"))
    return {"kind": values.get("kind"), "summary": values.get("summary"), "short_name": short, "date": day}


def _pending_tags(files: list[File], cache: dict[str, dict], log: RunLog) -> dict[str, dict]:
    """停止前に取得した説明を、同じ版の直置きファイルに引き継ぐ。"""
    values = {}
    for file in files:
        entry = cache.get(file.path, {})
        saved = entry.get(_PENDING_TAG)
        if not isinstance(saved, dict) or entry["stamp"] != file.stamp or entry["sha256"] != file.digest:
            continue
        checked, _ = data_tag.check_file_output({key: saved.get(key) for key in _KEYS}, _KEYS)
        if checked is not None:
            values[file.path] = saved
            log.event_sync("data_tag_reused", stage="patrol", file=file.path, source=_PENDING_TAG)
    return values


def _save_pending_tags(project: Path, asked: list[dict], values: dict[str, dict], log: RunLog) -> int:
    """振り分け前に停止したファイルの説明を残し、保存を確認できた件数を返す。"""
    cache = read_cache(project, log)
    before = dict(cache)
    pending = {}
    for item in asked:
        path = item["path"]
        if item.get("values") and (entry := cache.get(path)) and entry["sha256"] == item["digest"]:
            pending[path] = entry | {_PENDING_TAG: values[path]}
    if not pending:
        return 0
    cache.update(pending)
    write_cache(project, cache, before, log)
    saved = read_cache(project, log)
    return sum(saved.get(path) == entry for path, entry in pending.items())


def bury_data(
    project: Path,
    log: RunLog,
    maintenance: Maintenance | None,
    *,
    limit: int,
    judge_limit: int,
    backend_name: str,
    dry_run: bool,
) -> tuple[dict, dict]:
    """直置きのファイルをフォルダへしまう。``(--json の bury, {"known": sha256 → 値, "asked": 呼び出しの結果})``。

    ``limit`` はファイル 1 件の値を聞く上限（``tag`` も行う実行だけ正）、``judge_limit`` は判断の上限。
    ``dry_run``・confined の子の外では LLM を呼ばない。
    """
    monthly = maintenance is not None and maintenance.monthly
    # 一覧の無い organize: month は振り分けず、1 件ずつのフォルダを年月の下に作るだけ（#3613）
    maintenance = maintenance if maintenance is not None and maintenance.classifies else None
    found = scan(project)
    root = project / DATA_RELDIR
    report = bury.Report(log, "data", dry_run, layout="maintenance" if maintenance else "folder")
    _keep_others(root, found, maintenance, report.kept)
    files = _examined(project, log, found, report, dry_run, monthly)
    legacy = read_legacy(project, {file.digest for file in files if file.digest})
    values = {file.path: _legacy_values(file, legacy[file.digest]) for file in files if file.digest in legacy}
    for path in values:
        log.event_sync("data_tag_reused", stage="patrol", file=path, source="legacy")
    if limit > 0:
        values.update(_pending_tags(files, found.cache, log))
    store = bury.read_store(project, "data", maintenance, log) if maintenance else {}
    unjudged = [file for file in files if file.digest not in store]
    undecided = [file for file in files if store.get(file.digest or "") == UNDECIDED]
    wanted = ([*unjudged[:judge_limit], *undecided] if maintenance else files) if limit > 0 else []
    ask = tagging.untried([f for f in wanted if f.path not in values], "data_tag", lambda f: f.path)[:limit]
    jobs = [(file, _KEYS) for file in ask] if not dry_run and confinement.is_confined() else []
    asked = asyncio.run(ask_files(project, jobs, backend_name, log)) if jobs else []
    # 根拠（#3502）も渡し、移した先のタグの行で抜粋を作り直さない
    values |= {
        item["path"]: item["values"] | {"basis": item["basis"], "excerpt": item["excerpt"]}
        for item in asked
        if item.get("values")
    }
    if maintenance is not None:
        moves, judged = _maintenance_moves(
            project, log, maintenance, files, values, store, report, judge_limit=judge_limit,
            backend_name=backend_name, dry_run=dry_run, monthly=monthly,
        )  # fmt: skip
    else:
        judged = {"judged": 0, "undecided": 0, "failed": 0, "remaining": 0, "limit": judge_limit, "results": []}
        moves = []
        for file in files:
            if file.path in values:
                moves.append(_folder_move(root, file, values[file.path], monthly))
            else:
                report.kept(Path(file.path), "awaiting_metadata")
    if moved := _apply(project, moves, {file.path: file for file in files}, report):
        _carry_cache(project, moved, log)
    if tagging.deferred_by() is not None:
        moved_paths = {move.source.as_posix() for move in moved}
        cached = _save_pending_tags(project, [item for item in asked if item["path"] not in moved_paths], values, log)
        judged["unprocessed"] = sum(item["outcome"] == "deferred" for item in judged["results"])
        report.data["cached_explanations"] = cached
        report.fields.update(cached_explanations=cached, judge_unprocessed=judged["unprocessed"])
    known = {file.digest: values[file.path] for file in files if file.digest and file.path in values}
    return bury.complete(log, "data", report, judged), {"known": known, "asked": asked}


def _examined(project: Path, log: RunLog, found: Scan, report: bury.Report, dry_run: bool, monthly: bool) -> list[File]:
    """sha256 の決まった直置きのファイル。移しても収まらないもの・読めないものは理由とともに残す。

    ``dry_run`` は中身を読まない（前に調べたものだけを返す）。
    """
    root = project / DATA_RELDIR
    examiner = Examiner(project, log, {p: e for p, e in found.cache.items() if p not in found.gone})
    files: list[File] = []
    for file in found.loose:
        if _room(root, file.name, monthly) < 1:
            report.kept(Path(file.path), records.PATH_TOO_LONG)
            continue
        examined = None if dry_run and file.digest is None else examiner.digest(file)
        if examined is None or examined.problem:
            reason = next((i["reason"] for i in examiner.unreadable if i["path"] == file.path), "awaiting_metadata")
            report.kept(Path(file.path), reason)
            continue
        files.append(examined)
    if not dry_run:
        write_cache(project, examiner.cache, found.cache, log)
    return files


def _maintenance_moves(
    project: Path,
    log: RunLog,
    maintenance: Maintenance,
    files: list[File],
    values: dict[str, dict],
    store: dict[str, str],
    report: bury.Report,
    *,
    monthly: bool,
    **judge: Any,
) -> tuple[list[tuple[minutes_bury._Move, str]], dict]:
    """``MAINTENANCE.md`` の判断から移動を決める。どこにも当てはまらないものは自分のフォルダへ。"""
    root = project / DATA_RELDIR
    candidates = []
    for file in files:
        if file.path in values or file.digest in store:
            material = _material(file, values.get(file.path, {}))
            candidates.append(bury.Candidate(Path(file.path), file.digest or "", material))
        else:
            report.kept(Path(file.path), "awaiting_metadata")
    store, judged = bury.judge(project, log, "data", maintenance, candidates, limit=judge.pop("judge_limit"), **judge)
    by_path = {file.path: file for file in files}
    moves = []
    for candidate in candidates:
        folder = store.get(candidate.digest)
        file = by_path[candidate.source.as_posix()]
        if folder is None:
            report.kept(candidate.source, "awaiting_judgement")
        elif folder != UNDECIDED:
            moves.append((minutes_bury._Move("file", candidate.source, Path(folder) / file.name), "maintenance"))
        elif file.path in values:
            moves.append(_folder_move(root, file, values[file.path], monthly))
        else:
            report.kept(candidate.source, "undecided")
    return moves, judged


def _folder_move(root: Path, file: File, values: dict, monthly: bool) -> tuple[minutes_bury._Move, str]:
    destination = _own_folder(root, file, values, date.today().strftime("%Y%m%d"), monthly)
    return minutes_bury._Move("file", Path(file.path), destination), "folder"
