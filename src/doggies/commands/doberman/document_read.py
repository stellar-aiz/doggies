"""文脈メンテの会話で、利用者が指定したプロジェクトの中のファイル 1 件を読む（Issue #304、全階層は Issue #341）。

Word・Excel・PowerPoint・PDF は Read では読めないので、巡回のタグと同じ抜粋処理（``excerpt.excerpt``）を、画像なし・
切れたら全体から取る形で使う。返すのは抜粋で、全文ではない。Excel（``.xlsx``・``.xlsm``）は、シートの一覧
（``command`` が ``sheets``）と、シート名と範囲を指定したセルの保存値・数式（``range``）も読める（``excel_cells``）。

場所の検査: 起動したプロジェクト（cwd）からの相対パスで、フォルダの名前も深さも問わない（直下・隠しフォルダ・入れ子の
``8_SubProject/`` も読める。子のプロジェクトで起動していれば、その子の下だけ）。絶対パス・ドライブの指定・空の成分・
``.``・``..`` は拒む。親のフォルダは ``pinned_directory`` で固定し（途中のリンクを拒む）、ファイルはリンクを辿らずに
開いて通常ファイル・リンク数 1 を確かめる（``records._open_file``）。読む処理は同じファイルを何度も開き直すので、開いた
実体を一時フォルダへ写してその写しを読む（検査の後に差し替えられても、檻の外や別のファイルを読まない）。入力の
ファイルは変えない。

記録: 場所か指定の誤りで拒んだら ``context_tool_rejected``（tool は ``document_read``、reason は理由の名前）。読んだら
``context_document_read`` に読み方（``operation``）・形式・結果と、抜粋なら字数・切り詰め・全体からの取り方、Excel の
範囲なら頼まれたセル数・読んだセル数・式の数などの件数と最後まで読めたかを出す。本文・セルの値・式・シート名は記録しない。語彙の意味は
``doctor_data`` の docstring。
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from collections.abc import Callable
from pathlib import Path, PureWindowsPath
from typing import TypeVar

from doggies.commands.doberman import excel_cells, excerpt, records
from doggies.commands.doberman.chat_lock import SessionLockError, pinned_directory
from doggies.commands.doberman.maintenance_files import refusal
from doggies.domain.doberman import data_tag
from doggies.services.runlog import current_runlog

#: 写す前に断る大きさ。形式ごとの上限で最も大きい PDF に合わせる（それより小さい形式は抜粋処理が自分で断る）。
MAX_BYTES = excerpt.PDF_MAX_BYTES
COMMANDS = ("excerpt", "sheets", "range")
_EXCEL_ONLY = (
    "sheets・range と sheet・range・start・offset は Excel（.xlsx・.xlsm）だけで使えます。"
    "path だけで呼ぶと抜粋を読めます。"
)
_T = TypeVar("_T")


class _Unread(Exception):
    """ファイルを読めなかった理由（資料の状態）。"""

    def __init__(self, problem: str, **details: str) -> None:
        super().__init__(problem)
        self.problem, self.details = problem, details


def read(
    project: Path,
    path: str,
    command: str | None = None,
    sheet: str | None = None,
    range: str | None = None,  # noqa: A002 -- 道具の引数の名前
    start: str | None = None,
    offset: int | None = None,
) -> dict:
    """``path``（プロジェクト相対）を読む。読めなければ ``ok`` が false で ``reason`` に理由の名前。"""
    # Path は ``./`` や重なった区切りを黙って畳むので、書かれたままの成分で確かめる。先頭の区切り（絶対パス・UNC）は
    # 先頭の成分が空になる。ドライブの指定は Windows の読み方で見る（POSIX でも同じ指定を拒む）
    parts = path.replace("\\", "/").split("/")
    if {"", ".", ".."} & set(parts) or PureWindowsPath(path).drive:
        return _rejected("path_outside_project")
    target = Path(*parts)
    # sheet・range があれば範囲の読み取りとみなす（command の書き忘れを、欠けた指定の案内につなげる）
    operation = command or ("range" if sheet is not None or range is not None else "excerpt")
    try:
        reader = _reader(target, operation, sheet, range, start, offset)
    except excel_cells.Refused as exc:
        return _rejected(exc.reason, exc.message)
    started = time.monotonic()
    try:
        return reader(project, target, path, started)
    except IsADirectoryError:
        return _rejected("not_a_file")
    except (SessionLockError, records.JournalError, OSError):
        # 読めた・読めなかったは reader が記録する。ここへ来るのは場所の検査で拒んだものだけ
        return _rejected("unsafe_entry")


def _reader(
    target: Path, operation: str, sheet: str | None, area: str | None, start: str | None, offset: int | None
) -> Callable[[Path, Path, str, float], dict]:
    """指定を確かめて、読む処理を返す。ファイルには触れない（誤った指定は開く前に断る）。"""
    if operation not in COMMANDS:
        raise excel_cells.Refused("invalid_params", f"command は {'・'.join(COMMANDS)} のどれかです。")
    excel_arguments = sheet is not None or area is not None or start is not None or offset is not None
    if operation == "excerpt":
        if excel_arguments:
            raise excel_cells.Refused("invalid_params", "抜粋（excerpt）は path だけで呼びます。")
        return _excerpt
    if target.suffix.lower() not in excerpt.EXCEL_SUFFIXES:
        raise excel_cells.Refused("excel_only", _EXCEL_ONLY)
    if operation == "sheets":
        if sheet is not None or area is not None or start is not None or (offset or 0) < 0:
            raise excel_cells.Refused(
                "invalid_params", "sheets は path と、続きを読むときの offset（0 以上）だけで呼びます。"
            )
        return lambda *call: _sheets(*call, offset=offset or 0)
    if offset is not None:
        raise excel_cells.Refused("invalid_params", "offset は sheets だけで使います。")
    if not sheet:
        raise excel_cells.Refused(
            "sheet_required", "sheet にシート名を指定します。シート名は command を sheets にして確かめられます。"
        )
    if not area:
        raise excel_cells.Refused("range_required", excel_cells.RANGE_HELP)
    found, first = excel_cells.parse_range(area, start)
    return lambda *call: _range(*call, sheet=sheet, area=found, first=first)


def _excerpt(project: Path, target: Path, relative: str, started: float) -> dict:
    try:
        found = _on_copy(project, target, MAX_BYTES, lambda copy: excerpt.excerpt(copy, images=False, whole=True))
    except _Unread as exc:
        found = excerpt.Excerpt(excerpt.format_of(target.name), "", False, details=exc.details, problem=exc.problem)
    problem = found.problem or (None if found.text.strip() else "no_text")
    _log(
        relative,
        started,
        "excerpt",
        found.format,
        problem,
        chars=len(found.text),
        truncated=found.truncated,
        basis=data_tag.basis_of(problem, found.truncated),
        **{key: found.details[key] for key in excerpt.LOGGED_DETAILS if key in found.details},
    )
    result = {"ok": not problem, "path": relative, "format": excerpt.FORMAT_LABELS[found.format]}
    if problem:
        return result | {"reason": problem}
    return result | {"truncated": found.truncated, "details": found.details, "text": found.text}


def _sheets(project: Path, target: Path, relative: str, started: float, *, offset: int) -> dict:
    found, details = _excel(project, target, lambda copy: excel_cells.sheets(copy, offset))
    if isinstance(found, str):
        _log(relative, started, "sheets", "excel", found, **details)
        return _unread(relative, found)
    _log(relative, started, "sheets", "excel", None, offset=offset, sheets=len(found["sheets"]), total=found["total"])
    return {"ok": True, "path": relative, "format": excerpt.FORMAT_LABELS["excel"]} | found


def _range(
    project: Path, target: Path, relative: str, started: float, *, sheet: str, area: excel_cells.Range, first: tuple
) -> dict:
    found, details = _excel(project, target, lambda copy: excel_cells.cells(copy, sheet, area, first))
    if isinstance(found, str):
        _log(relative, started, "range", "excel", found, cells_requested=area.cells, **details)
        return _unread(relative, found)
    counts = found.pop("counts")
    _log(relative, started, "range", "excel", None, basis="read" if found["complete"] else "partial", **counts)
    return {"ok": True, "path": relative, "format": excerpt.FORMAT_LABELS["excel"]} | found


def _excel(project: Path, target: Path, read_copy: Callable[[Path], dict | str]) -> tuple[dict | str, dict]:
    """Excel の写しを検査してから読む。読めなければ理由の名前と、記録に足す細目。"""

    def checked(copy: Path) -> dict | str:
        try:
            return excel_cells.problem(copy) or read_copy(copy)
        except OSError:
            raise
        except Exception as exc:  # noqa: BLE001 -- 壊れたブックは openpyxl・zipfile・XML で例外の型が違う（抜粋と同じ扱い）
            raise _Unread("broken", error=type(exc).__name__) from exc

    try:
        return _on_copy(project, target, excerpt.XLSX_MAX_BYTES, checked), {}
    except _Unread as exc:
        return exc.problem, exc.details


def _unread(relative: str, problem: str) -> dict:
    return {"ok": False, "path": relative, "format": excerpt.FORMAT_LABELS["excel"], "reason": problem}


def _on_copy(project: Path, target: Path, max_bytes: int, read_copy: Callable[[Path], _T]) -> _T:
    """場所を確かめて開いた実体を一時フォルダへ写し、その写しを ``read_copy`` に読ませる。

    場所の検査で拒むものは例外のまま返す（``SessionLockError``・``JournalError``・``OSError``）。ファイルが無い・
    大きすぎる・写せないは資料の状態として ``_Unread``、フォルダを指していれば ``IsADirectoryError``。
    """
    try:
        with pinned_directory(project, target.parent) as (directory, fd):
            try:
                source = os.fdopen(
                    records._open_file(directory, fd, target.name, os.O_RDONLY, check=lambda _: None), "rb"
                )
            except (records.JournalError, OSError):
                # フォルダを指した指定は、リンクなどの危ない入口と分けて伝える（理由の名前を選ぶだけで、開かない）
                if os.path.isdir(directory / target.name) and not os.path.islink(directory / target.name):
                    raise IsADirectoryError(target.name) from None
                raise
    except IsADirectoryError:
        raise
    except FileNotFoundError as exc:
        raise _Unread("not_found") from exc
    except OSError as exc:
        if refusal(exc).reason == "unsafe_entry":
            raise
        raise _Unread("unreadable", error=type(exc).__name__) from exc
    with source:
        try:
            if os.fstat(source.fileno()).st_size > max_bytes:
                raise _Unread("too_large_to_excerpt")
            with tempfile.TemporaryDirectory(prefix="doberman-document-read-") as scratch:
                # 名前は拡張子だけを残す（形式は拡張子で決まる。日本語や長い名前を一時フォルダに持ち込まない）
                copy = Path(scratch) / f"source{target.suffix.lower()}"
                with copy.open("wb") as out:
                    shutil.copyfileobj(source, out)
                return read_copy(copy)
        except OSError as exc:
            raise _Unread("unreadable", error=type(exc).__name__) from exc


def _log(relative: str, started: float, operation: str, kind: str, problem: str | None, **fields: object) -> None:
    if (log := current_runlog()) is not None:
        log.event_sync(
            "context_document_read",
            stage="reframe",
            level="warning" if problem else "info",
            file=relative,
            operation=operation,
            format=kind,
            outcome=problem or "ok",
            **fields,
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )


def _rejected(reason: str, message: str | None = None) -> dict:
    if (log := current_runlog()) is not None:
        log.event_sync("context_tool_rejected", stage="reframe", tool="document_read", reason=reason)
    return {"ok": False, "reason": reason} | ({"message": message} if message else {})
