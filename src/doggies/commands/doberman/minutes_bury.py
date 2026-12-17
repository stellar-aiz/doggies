"""``patrol --target minutes`` の bury の段: 先月までの議事録を月・年のフォルダへ移す（LLM 不使用、#3205）。

bury は、犬が骨を埋めてしまっておく動作。先月までの議事録を、目次から掘り出せる月別・年別のフォルダへしまう。
利用者向けの言葉（README・CLI のヘルプ・表示）は「移動」のまま。

host で、走査と目次の再生成より前に走る。移動先はファイル名の日付だけで決まり、更新日時は使わない。
承認は求めない。使う操作は rename とフォルダの作成だけで、名前を変えない・上書きしない・削除しない・
``Minutes/`` の外へ出さない。``dry_run`` では何も変えず、予定の一覧だけを返す。

## 規則

基準は実行時の現地の日付（段の始めに 1 回だけ取る）。当月を Y 年 M 月とする。

- ``Minutes/`` 直下の議事録（名前が正しい日付の ``YYYYMMDD_`` で始まる ``.md``）
  - 当月 → 動かさない
  - 今年の先月以前 → ``Minutes/YYYYMM/``
  - 去年以前 → ``Minutes/YYYY/YYYYMM/``
  - 同じ stem の ``.pdf`` は同じ移動先へ一緒に移す。それ以外の拡張子は動かさない
- ``Minutes/`` 直下の月フォルダ（名前が正しい ``YYYYMM``）
  - 去年以前 → ``Minutes/YYYY/YYYYMM`` へフォルダごと移す
  - 移動先に同じ月フォルダがあれば、中の議事録（その月の日付のもの）と PDF を 1 件ずつ移し、
    空になっても元のフォルダは残す
  - 今年の月フォルダは動かさない。中の日付の合わない議事録も並べ替えない
- 年フォルダ（4 桁）は触らない

## 動かさなかった理由（RunLog の ``minutes_bury_kept`` の ``reason``）

| 理由 | 意味 |
|---|---|
| ``undated`` | 名前が日付で始まらない（日付として正しくないものを含む） |
| ``not_minutes`` | ``.md`` ではない（議事録の隣にない PDF を含む） |
| ``hidden`` | ドットで始まる |
| ``user_folder`` | 月・年の名前ではないフォルダ |
| ``linked_entry`` | リンク・junction（その議事録の PDF がリンクのときも） |
| ``future_date`` | 日付が当月より後 |
| ``date_mismatch`` | 月フォルダの中にある、その月ではない日付の議事録 |
| ``duplicate_name`` | 移動の前の時点で、``Minutes/`` 以下に同じ名前の議事録が他にもある |
| ``correction_in_flight`` | Shepherd の議事録の修正の印（``target``）がこの議事録を指す |
| ``session_busy`` | frontmatter の ``session_id`` の会議を Shepherd が処理中 |
| ``session_lock_unavailable`` | その会議を処理中かどうかを確かめられない |
| ``still_changing`` | 1 秒おいた 2 回の計測でサイズが変わった（同期・書き込みの途中） |
| ``destination_exists`` | 移動先に同じ名前（``.md`` か ``.pdf``、フォルダ）がある |
| ``linked_destination`` | 移動先のフォルダがリンク・junction |
| ``folder_left_after_merge`` | 中を 1 件ずつ移した後の、元の月フォルダ（消さない） |

rename が OS のエラーで失敗したもの（同期フォルダでの WinError 5、#3019 など）は ``minutes_bury_failed`` に
残し、元の場所に残る。PDF の移動に失敗したら ``.md`` を元へ戻す（``rollback``）。次の実行が同じ規則で
やり直す（冪等）。

Shepherd の記録（``.post-meeting-result.json``）と Doberman の確認台帳は書き換えない。読み手は同じ名前で
探し直し（#3223）、台帳は内容のハッシュで照合する。Shepherd のコードは import せず、置き場のファイルだけを読む。

人向けの表示は、理由を日本語の説明にする（対応の無い理由は名前のまま）。``index`` と ``hidden``、当月分は
動かさないのが当たり前なので 1 件ずつは出さず、最後に件数をまとめる。``--json`` と RunLog は理由の名前のまま。

移動は host で 1 回だけ行う（``MAINTENANCE.md`` のフォルダへしまう ``bury.py``（#3393）は例外で、LLM の判断の後に、
判断をした confined の子の中で移す。この段の部品（rename・関門・報告）を使う）。``patrol`` が LLM のために confined の
子を起こすときは、host が ``hand_off`` で結果を ``.doggies/doberman/patrol/bury.json`` に置き、子は ``carried`` で
host の run_id と照合して読む（子は移動しない）。子は読み終えたらこのファイルを消し、消せたか（``handoff``）を
``minutes_bury_carried`` に残す（#3257）。
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from rich.console import Console

from doggies.commands import session_lock
from doggies.commands.doberman import records
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR, _minutes_files, minutes_exclusion
from doggies.commands.doberman.chat_lock import SessionLockError, pinned_directory
from doggies.domain.common.object_types import bundled_object_types
from doggies.domain.common.tags import read_tag
from doggies.paths import CORRECTION_INFLIGHT_DIR, is_reparse_point
from doggies.services import shepherd_session_manifest as session_manifest
from doggies.services.runlog import RunLog

SETTLE_INTERVAL_S = 1.0
# host で移動した結果を confined の子へ渡す置き場（1 つを上書き。子は host の run_id で照合する）。
HANDOFF_RELDIR = Path(".doggies/doberman/patrol")
HANDOFF_NAME = "bury.json"

_STAGE = "patrol"
_DATED = re.compile(r"(\d{8})_")
_YEAR = re.compile(r"\d{4}\Z")
_SESSION = re.compile(r"\d{8}-\d{6}\Z")


def _today() -> date:
    return datetime.now().date()


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


@dataclass(frozen=True)
class _Move:
    kind: str  # "file" | "folder"
    source: Path  # Minutes/ からの相対
    destination: Path  # Minutes/ からの相対（移動後のパス）
    pdf: bool = False

    def record(self) -> dict:
        item = {"kind": self.kind, "from": self.source.as_posix(), "to": self.destination.as_posix()}
        return item | ({"with": [self.source.with_suffix(".pdf").name]} if self.pdf else {})


def _file_month(name: str) -> str | None:
    """``YYYYMMDD_`` で始まる正しい日付なら ``YYYYMM``。"""
    match = _DATED.match(name)
    try:
        return datetime.strptime(match[1], "%Y%m%d").strftime("%Y%m") if match else None
    except ValueError:
        return None


def _folder_month(name: str) -> str | None:
    if len(name) != 6 or not name.isdigit():
        return None
    try:
        datetime.strptime(name, "%Y%m")
    except ValueError:
        return None
    return name


def _month_dir(month: str, today: date) -> Path:
    return Path(month[:4], month) if int(month[:4]) < today.year else Path(month)


def empty_report(*, dry_run: bool, today: date | None = None) -> dict:
    """移動の段を走らせなかったときの ``--json`` の ``bury``。数えていない当月分は 0 ではなく ``None``（#3257）。"""
    today = today or _today()
    return {
        "today": today.isoformat(),
        "dry_run": dry_run,
        "moved": [],
        "planned": [],
        "kept": [],
        "failed": [],
        "stayed_current_month": None,
    }


#: RunLog のイベント名。作業の移動（``work_bury.py``、#3308）は自分の名前の表を渡す。
EVENTS = {
    "kept": "minutes_bury_kept",
    "planned": "minutes_bury_planned",
    "moved": "minutes_buried",
    "failed": "minutes_bury_failed",
}


class _Report:
    def __init__(self, log: RunLog, today: date, dry_run: bool, events: dict[str, str] = EVENTS) -> None:
        self.log = log
        self.events = events
        self.data: dict = empty_report(dry_run=dry_run, today=today) | {"stayed_current_month": 0}
        #: すべてのイベントに足すフィールド。日付の移動は空（``layout`` が無ければ日付の整理）。
        #: ``MAINTENANCE.md`` による移動（``bury.py``、#3393）は ``{"layout": "maintenance"}``。
        self.fields: dict = {}

    def kept(self, path: Path, reason: str) -> None:
        item = {"path": path.as_posix(), "reason": reason}
        self.data["kept"].append(item)
        self.log.event_sync(self.events["kept"], stage=_STAGE, **item, **self.fields)

    def moved(self, move: _Move) -> None:
        planned = self.data["dry_run"]
        self.data["planned" if planned else "moved"].append(move.record())
        # 月・年のフォルダごとの移動（``folder``）は移動先そのもの、1 件の移動は移動先の親が年月。
        parts = move.destination.parts if move.kind == "folder" else move.destination.parent.parts
        self.log.event_sync(
            self.events["planned" if planned else "moved"],
            stage=_STAGE,
            **move.record(),
            to_year=parts[-1][:4],
            to_month=parts[-1],
        )

    def failed(self, move: _Move, exc: BaseException, rollback: str | None) -> None:
        item = move.record() | {"reason": _reason(exc), "rollback": rollback}
        item |= {"errno": getattr(exc, "errno", None), "winerror": getattr(exc, "winerror", None)}
        self.data["failed"].append(item)
        self.log.event_sync(self.events["failed"], stage=_STAGE, level="error", **item, **self.fields)


def _reason(exc: BaseException) -> str:
    text = str(exc)
    named = isinstance(exc, SessionLockError) and re.fullmatch(r"[a-z]+(?:_[a-z]+)*(?::[A-Za-z]+)?", text)
    return text if named else type(exc).__name__


# ---------------------------------------------------------------------------
# 計画（何も変えない）
# ---------------------------------------------------------------------------


def _folder_entries(root: Path, folder: str, month: str):
    """月フォルダの直下を ``(名前, 動かさない理由 or None)`` で返す。``None`` はその月の議事録。"""
    for entry in sorted((root / folder).iterdir(), key=lambda p: p.name):
        name = entry.name
        if name.startswith("."):
            continue
        if is_reparse_point(entry):
            yield name, "linked_entry"
        elif entry.is_dir():
            yield name, "user_folder"
        elif name.endswith(".pdf") and entry.with_suffix(".md").is_file():
            continue  # 議事録と一緒に扱う
        elif reason := minutes_exclusion(name, top=False):
            yield name, reason
        elif (found := _file_month(name)) is None:
            yield name, "undated"
        else:
            yield name, None if found == month else "date_mismatch"


def _file_move(root: Path, source: Path, destination_dir: Path) -> _Move | str:
    """議事録 1 件の移動。PDF がリンクなら理由名。"""
    pdf = root / source.with_suffix(".pdf")
    if os.path.lexists(pdf) and is_reparse_point(pdf):
        return "linked_entry"
    return _Move("file", source, destination_dir / source.name, pdf=pdf.is_file())


def _plan_folder(root: Path, name: str, today: date, report: _Report) -> tuple[_Move | None, list[_Move], bool]:
    """直下のフォルダ 1 つ。``(フォルダの移動, 1 件ずつ移すファイル, 1 件ずつ移すか)``。"""
    month = _folder_month(name)
    if month is None:
        if not _YEAR.fullmatch(name):
            report.kept(Path(name), "user_folder")
        return None, [], False
    destination = _month_dir(month, today)
    merging = int(month[:4]) < today.year
    if merging and not os.path.lexists(root / destination):
        return _Move("folder", Path(name), destination), [], False
    files: list[_Move] = []
    for inner, reason in _folder_entries(root, name, month):
        move = _file_move(root, Path(name, inner), destination) if merging and reason is None else reason
        if isinstance(move, _Move):
            files.append(move)
        elif move is not None and (merging or move == "date_mismatch"):
            report.kept(Path(name, inner), move)
    return None, files, merging


def _plan_file(root: Path, entry: Path, today: date, report: _Report) -> _Move | None:
    """直下のファイル 1 つ。動かすなら移動、動かさないなら理由を報告に残して ``None``。"""
    name = entry.name
    current = f"{today:%Y%m}"
    if name.endswith(".pdf") and entry.with_suffix(".md").is_file():
        return None  # 議事録と一緒に扱う
    # maintenance_file は一覧の無い organize: month の MAINTENANCE.md（#3613）
    elif found := minutes_exclusion(name, top=True):
        reason = found
    elif (month := _file_month(name)) is None:
        reason = "undated"
    elif month == current:
        report.data["stayed_current_month"] += 1
        return None
    elif month > current:
        reason = "future_date"
    else:
        move = _file_move(root, Path(name), _month_dir(month, today))
        if isinstance(move, _Move):
            return move
        reason = move
    report.kept(Path(name), reason)
    return None


def _plan(root: Path, today: date, report: _Report) -> tuple[list[_Move], list[_Move], list[str]]:
    """``(フォルダの移動, ファイルの移動, 1 件ずつ移す月フォルダ)`` を返す。動かさないものは報告に残す。"""
    folders: list[_Move] = []
    files: list[_Move] = []
    merged: list[str] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if entry.name.startswith("."):
            report.kept(Path(entry.name), "hidden")
        elif is_reparse_point(entry):
            report.kept(Path(entry.name), "linked_entry")
        elif entry.is_dir():
            folder, inner, merging = _plan_folder(root, entry.name, today, report)
            folders += [folder] if folder else []
            files += inner
            merged += [entry.name] if merging else []
        elif move := _plan_file(root, entry, today, report):
            files.append(move)
    return folders, files, merged


# ---------------------------------------------------------------------------
# 関門
# ---------------------------------------------------------------------------


def _correction_targets(project: Path, log: RunLog) -> set[str]:
    """修正中の議事録（project 相対）。``target`` の無い古い印は無視し、件数を残す。"""
    targets: set[str] = set()
    without = unreadable = 0
    directory = project / CORRECTION_INFLIGHT_DIR
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else ():
        try:
            marker = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            unreadable += 1
            continue
        target = marker.get("target") if isinstance(marker, dict) else None
        if isinstance(target, str) and target:
            targets.add(target.replace("\\", "/"))
        else:
            without += 1
    log.event_sync(
        "minutes_bury_markers", stage=_STAGE, with_target=len(targets), without_target=without, unreadable=unreadable
    )
    return targets


def _in_correction(move: _Move, targets: set[str]) -> bool:
    path = f"{MINUTES_RELDIR.as_posix()}/{move.source.as_posix()}"
    return any(target == path or target.startswith(path + "/") for target in targets)


#: 会議の記録の置き場。各会議の manifest の ``minutes_id``（その会議で最後に作った議事録の ID）を共有の読み口で読む。
SESSIONS_RELDIR = Path(".doggies") / "sessions"


def _sessions_by_minutes(project: Path) -> dict[str, str]:
    """議事録の ID → 会議の番号（``.doggies/sessions/{番号}/manifest.json`` の ``minutes_id``）。読めない物は飛ばす。"""
    found: dict[str, str] = {}
    root = project / SESSIONS_RELDIR
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return found
    for name in names:
        if not _SESSION.fullmatch(name) or os.path.islink(root / name):
            continue
        minutes_id = session_manifest.read(root / name).get("minutes_id")  # 無い・読めない manifest は空
        if isinstance(minutes_id, str) and minutes_id:
            found.setdefault(minutes_id, name)
    return found


def _session_id(path: Path, sessions: dict[str, str]) -> str | None:
    """議事録の会議の番号。タグの ``id`` を manifest の ``minutes_id`` で引き、無ければ旧い議事録の ``session_id``。"""
    try:
        tag = read_tag(path.read_bytes(), bundled_object_types(), "minutes")
    except OSError:
        return None
    if tag.id is not None and (sid := sessions.get(tag.id)):
        return sid
    value = tag.values.get("session_id")
    return value if isinstance(value, str) and _SESSION.fullmatch(value) else None


def _hold_sessions(stack: contextlib.ExitStack, project: Path, paths) -> str | None:
    """議事録の会議を Shepherd が処理中でないことを確かめ、ロックを移動の間持つ。

    project に置くロックのファイルが無い会議は誰も持っていないので確かめない（確かめるとロックファイルが増えるため）。
    端末内の領域に置く Windows では必ず取って確かめる（Issue #203。``session_lock.meeting_may_be_held``）。
    """
    sessions = _sessions_by_minutes(project)
    held: set[str] = set()
    for path in paths:
        sid = _session_id(path, sessions)
        # 同じ会議の議事録が 2 つあっても鍵は 1 回だけ取る（2 回目は自分の鍵に断られる。Issue #203）
        if sid is None or sid in held or not session_lock.meeting_may_be_held(project, sid):
            continue
        held.add(sid)
        try:
            stack.enter_context(session_lock.acquire_meeting_lock(project, sid))
        except session_lock.SessionBusy:
            return "session_busy"
        except SessionLockError:
            return "session_lock_unavailable"
    return None


def _settled(root: Path, moves: list[_Move]) -> set[_Move]:
    """1 回だけ待って測り直し、サイズが変わらなかった議事録（``recordings._settled_files`` と同じ方式）。"""

    def size(move: _Move) -> int | None:
        try:
            return (root / move.source).stat().st_size
        except OSError:
            return None

    first = {move: size(move) for move in moves}
    if moves:
        _sleep(SETTLE_INTERVAL_S)
    return {move for move in moves if first[move] is not None and size(move) == first[move]}


def _linked_destination(root: Path, directory: Path) -> bool:
    current = root
    for part in directory.parts:
        current /= part
        if is_reparse_point(current):
            return True
    return False


# ---------------------------------------------------------------------------
# rename
# ---------------------------------------------------------------------------


def _rename(project: Path, source: Path, destination: Path, *, base: Path = MINUTES_RELDIR) -> None:
    """``base``（既定は ``Minutes/``）の中で 1 つ rename する。親のフォルダを固定し、移動先は作り、上書きしない。

    作業の移動（``work_bury.py``、#3308）も ``base=3_Work`` で使う。
    """
    with (
        pinned_directory(project, base / source.parent) as (source_dir, source_fd),
        pinned_directory(project, base / destination.parent, create=True) as (target_dir, target_fd),
    ):
        if os.name == "nt":
            os.rename(source_dir / source.name, target_dir / destination.name)  # 移動先があれば必ず失敗する
            return
        # stellar:debt(scope) POSIX は確かめてから rename する（間に同名が作られる窓が残る）。
        # upgrade: renameat2(RENAME_NOREPLACE) / renamex_np(RENAME_EXCL)
        if os.path.lexists(target_dir / destination.name):
            raise FileExistsError(errno.EEXIST, "destination_exists")
        os.rename(source.name, destination.name, src_dir_fd=source_fd, dst_dir_fd=target_fd)


def _apply(project: Path, move: _Move, report: _Report) -> None:
    pdf = (move.source.with_suffix(".pdf"), move.destination.with_suffix(".pdf"))
    try:
        _rename(project, move.source, move.destination)
    except FileExistsError:
        report.kept(move.source, "destination_exists")
        return
    except (OSError, SessionLockError) as exc:
        report.failed(move, exc, None)
        return
    if move.pdf:
        try:
            _rename(project, *pdf)
        except (OSError, SessionLockError) as exc:
            try:
                _rename(project, move.destination, move.source)
                rollback = "ok"
            except (OSError, SessionLockError):
                rollback = "failed"
            report.failed(move, exc, rollback)
            return
    report.moved(move)


def _apply_all(project: Path, root: Path, ready: list[_Move], report: _Report) -> None:
    """関門を通った移動を行う。書きかけ・会議の処理中はその 1 件を見送る。"""
    settled = _settled(root, [move for move in ready if move.kind == "file"])
    for move in ready:
        if move.kind == "file" and move not in settled:
            report.kept(move.source, "still_changing")
            continue
        source = root / move.source
        paths = list(_minutes_files(source, project)) if move.kind == "folder" else [source]
        with contextlib.ExitStack() as stack:
            if reason := _hold_sessions(stack, project, paths):
                report.kept(move.source, reason)
            else:
                _apply(project, move, report)


def _blocked(root: Path, move: _Move, *, names: Counter, targets: set[str]) -> str | None:
    if _linked_destination(root, move.destination.parent):
        return "linked_destination"
    if os.path.lexists(root / move.destination) or (
        move.pdf and os.path.lexists(root / move.destination.with_suffix(".pdf"))
    ):
        return "destination_exists"
    if move.kind == "file" and names[move.source.name] > 1:
        return "duplicate_name"
    if _in_correction(move, targets):
        return "correction_in_flight"
    return None


def bury_minutes(project: Path, log: RunLog, *, dry_run: bool) -> dict:
    """bury の段。``dry_run`` なら何も変えない。結果は ``--json`` の ``bury`` になる。"""
    today = _today()
    report = _Report(log, today, dry_run)
    root = project / MINUTES_RELDIR
    if is_reparse_point(root) or not root.resolve().is_relative_to(project.resolve()):
        report.kept(Path("."), "linked_entry")
    else:
        # 同じ名前の数え上げは、フォルダの繰り上げより前の状態で 1 回だけ作る。
        names = Counter(path.name for path in _minutes_files(root, project))
        targets = _correction_targets(project, log)
        folders, files, merged = _plan(root, today, report)
        ready: list[_Move] = []
        for move in folders + files:
            if reason := _blocked(root, move, names=names, targets=targets):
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
        "minutes_bury_completed",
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
        log.mark_failed("minutes_bury_failed", count=len(data["failed"]))
    return data


# ---------------------------------------------------------------------------
# host から confined の子への受け渡し
# ---------------------------------------------------------------------------


def hand_off(project: Path, log: RunLog, data: dict, *, name: str = HANDOFF_NAME) -> None:
    """host で移動した結果を、子が ``--json`` に載せられるよう ``.doggies/doberman/patrol/`` に置く（上書き）。

    ``name`` は置き場のファイル名。作業の移動（#3308）は議事録と別の名前を使う。
    """
    records.publish_document(project, HANDOFF_RELDIR, name, {"version": 1, "run_id": log.run_id, "bury": data})


def _remove_handoff(project: Path, name: str) -> str:
    """受け渡しのファイルを消す。``removed`` か、消せなかった理由の名前（例外の型）。"""
    try:
        with pinned_directory(project, HANDOFF_RELDIR) as (directory, dir_fd):
            if os.name == "nt":
                (directory / name).unlink()
            else:
                os.unlink(name, dir_fd=dir_fd)
    except (OSError, SessionLockError) as exc:
        return type(exc).__name__
    return "removed"


def carried(
    project: Path, log: RunLog, host_run_id: str, *, name: str = HANDOFF_NAME, event: str = "minutes_bury_carried"
) -> dict:
    """子の側: host が渡した移動の結果。読めない・別の実行のものなら、空の結果に ``unavailable`` を付ける。"""
    try:
        document = records.read_document(project, HANDOFF_RELDIR, name)
    except (OSError, ValueError, RuntimeError):
        document = None
    valid = isinstance(document, dict) and document.get("run_id") == host_run_id
    data = document.get("bury") if valid and isinstance(document, dict) else None
    outcome = "read" if isinstance(data, dict) else "unavailable"
    # 読み終えたら消す（#3257）。別の実行のものは、その実行が読むかもしれないので消さない。
    removed = _remove_handoff(project, name) if valid else None
    log.event_sync(
        event,
        stage=_STAGE,
        level="info" if outcome == "read" and removed in (None, "removed") else "warning",
        host_run_id=host_run_id,
        outcome=outcome,
        handoff=removed,
    )
    if isinstance(data, dict):
        return data | {"host_run_id": host_run_id}
    return empty_report(dry_run=False) | {"host_run_id": host_run_id, "unavailable": "bury_handoff_unreadable"}


# ---------------------------------------------------------------------------
# 人向けの表示（言葉は「移動」。--json と RunLog は理由の名前のまま）
# ---------------------------------------------------------------------------

_REASON_TEXT = {
    "undated": "ファイル名に日付がありません",
    "not_minutes": "議事録ではありません",
    "future_date": "日付が今月より後です",
    "user_folder": "月別フォルダではありません",
    "linked_entry": "リンクです（たどりません）",
    "linked_destination": "移動先がリンクのフォルダです",
    "date_mismatch": "フォルダの月と日付が合いません",
    "duplicate_name": "同じ名前の議事録が他にもあります",
    "correction_in_flight": "修正の途中です",
    "session_busy": "会議の後処理の途中です",
    "session_lock_unavailable": "会議の後処理の途中かどうかを確かめられません",
    "still_changing": "書き込みの途中です",
    "destination_exists": "移動先に同じ名前のファイルがあります",
    "folder_left_after_merge": "中身を移したので、空のフォルダが残っています",
}
# 動かさないのが当たり前のもの。人向けの表示には 1 件ずつ出さない（--json と RunLog には残る）。
# routine_definitions は作業の移動だけ（#3380）。listed_folder・chat_attachments は MAINTENANCE.md のフォルダへ
# しまうとき（``bury.py``、#3393）だけ。maintenance_file は対象フォルダの直下の MAINTENANCE.md
# （日付の整理でも出会う、#3613）。
_QUIET = frozenset({"hidden", "routine_definitions", "maintenance_file", "listed_folder", "chat_attachments"})


def _line(verb: str, item: dict) -> str:
    """フォルダごとの移動はそうと分かるように、PDF が一緒に動くときはそれを添える。"""
    prefix = "フォルダごと" if item["kind"] == "folder" else ""
    pdf = "（PDF も一緒に）" if item.get("with") else ""
    return f"{prefix}{verb}: {item['from']} → {item['to']}{pdf}"


def print_report(bury: dict, console: Console, errors: Console, *, reasons: dict[str, str] = _REASON_TEXT) -> None:
    """移動の結果を人向けに出す。理由は日本語の説明（``reasons``）にし、対応の無い理由は名前のまま出す。"""
    for item in bury["moved"]:
        console.print(_line("移動しました", item))
    for item in bury["planned"]:
        console.print(_line("移動する予定です", item))
    shown = [item for item in bury["kept"] if item["reason"] not in _QUIET]
    for item in shown:
        console.print(f"動かしませんでした: {item['path']}（{reasons.get(item['reason'], item['reason'])}）")
    for item in bury["failed"]:
        errors.print(_line("移動できませんでした", item) + f"（{item['reason']}）。元の場所にあります。")
    if bury.get("unavailable"):
        errors.print("移動の結果を読めませんでした（RunLog を確かめてください）。")
    moved = f"移動の予定 {len(bury['planned'])} 件" if bury["dry_run"] else f"移動 {len(bury['moved'])} 件"
    summary = f"{moved}、動かさなかったもの {len(shown)} 件"
    if bury["failed"]:
        summary += f"、移動できなかったもの {len(bury['failed'])} 件"
    if bury["stayed_current_month"]:
        summary += f"（今月分 {bury['stayed_current_month']} 件はそのまま）"
    console.print(summary + "。")
