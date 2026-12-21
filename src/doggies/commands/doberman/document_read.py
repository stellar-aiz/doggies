"""文脈メンテの会話で、利用者が指定したプロジェクトの中のファイル 1 件を読む（Issue #304、全階層は Issue #341）。

Word・Excel・PowerPoint・PDF は Read では読めないので、巡回のタグと同じ抜粋処理（``excerpt.excerpt``）を、画像なし・
切れたら全体から取る形で使う。返すのは抜粋で、全文ではない。Excel（``.xlsx``・``.xlsm``）は、シートの一覧
（``command`` が ``sheets``）と、シート名と範囲を指定したセルの保存値・数式（``range``）も読める（``excel_cells``）。

場所の検査: 起動したプロジェクト（cwd）からの相対パスで、フォルダの名前も深さも問わない（直下・隠しフォルダ・入れ子の
``8_SubProject/`` も読める。子のプロジェクトで起動していれば、その子の下だけ）。絶対パス・ドライブの指定・空の成分・
``.``・``..`` は拒む。親のフォルダは ``pinned_directory`` で固定し（途中のリンクを拒む）、ファイルはリンクを辿らずに
開いて通常ファイル・リンク数 1 を確かめる（``pinned_files.open_file``）。読む処理は同じファイルを何度も開き直す
ので、開いた実体を一時フォルダへ写してその写しを読む（検査の後に差し替えられても、檻の外や別のファイルを読まない）。入力の
ファイルは変えない。

読み方（抜粋・シートの一覧・範囲）はどれも、写しを受け取って同じ形（``Outcome``）を返す。ここは読み方を選び、
写しを渡し、結果を 1 回記録するだけで、Excel の指定の検査と件数は ``excel_cells`` が持つ。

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

from doggies.commands import pinned_files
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
#: 読み方が返す形: 会話に返す中身・記録する項目（中身は入れない）・読めなかった理由（読めたら ``None``）。
Outcome = excel_cells.Outcome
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
        max_bytes, read_copy, unread = _reading(target, operation, sheet, range, start, offset)
    except excel_cells.Refused as exc:
        return _rejected(exc.reason, exc.message)
    started = time.monotonic()
    try:
        payload, fields, problem = _on_copy(project, target, max_bytes, read_copy)
    except _Unread as exc:
        payload, fields, problem = unread(exc)
    except IsADirectoryError:
        return _rejected("not_a_file")
    except (SessionLockError, records.JournalError, OSError):
        # ここへ来るのは場所の検査で拒んだものだけ（読めなかった資料は ``_Unread``）
        return _rejected("unsafe_entry")
    fields = {"format": "excel"} | fields
    _log(relative=path, started=started, operation=operation, problem=problem, **fields)
    result = {"ok": not problem, "path": path, "format": excerpt.FORMAT_LABELS[fields["format"]]}
    return result | ({"reason": problem} if problem else payload)


def _reading(
    target: Path, operation: str, sheet: str | None, area: str | None, start: str | None, offset: int | None
) -> tuple[int, Callable[[Path], Outcome], Callable[[_Unread], Outcome]]:
    """読み方を選ぶ: 写す前に断る大きさ・写しを読む処理・写しを作れなかったときの結果。ファイルには触れない。"""
    if operation not in COMMANDS:
        raise excel_cells.Refused("invalid_params", f"command は {'・'.join(COMMANDS)} のどれかです。")
    if operation == "excerpt":
        if sheet is not None or area is not None or start is not None or offset is not None:
            raise excel_cells.Refused("invalid_params", "抜粋（excerpt）は path だけで呼びます。")
        kind = excerpt.format_of(target.name)
        return (
            MAX_BYTES,
            _excerpt,
            lambda exc: _outcome(excerpt.Excerpt(kind, "", False, details=exc.details, problem=exc.problem)),
        )
    if target.suffix.lower() not in excerpt.EXCEL_SUFFIXES:
        raise excel_cells.Refused("excel_only", _EXCEL_ONLY)
    read_copy, requested = excel_cells.reader(operation, sheet, area, start, offset)
    return excerpt.XLSX_MAX_BYTES, read_copy, lambda exc: ({}, requested | exc.details, exc.problem)


def _excerpt(copy: Path) -> Outcome:
    return _outcome(excerpt.excerpt(copy, images=False, whole=True))


def _outcome(found: excerpt.Excerpt) -> Outcome:
    """抜粋を、ほかの読み方と同じ形（会話に返す中身・記録する項目・読めなかった理由）にする。"""
    problem = found.problem or (None if found.text.strip() else "no_text")
    fields = {
        "format": found.format,
        "chars": len(found.text),
        "truncated": found.truncated,
        "basis": data_tag.basis_of(problem, found.truncated),
        **{key: found.details[key] for key in excerpt.LOGGED_DETAILS if key in found.details},
    }
    return {"truncated": found.truncated, "details": found.details, "text": found.text}, fields, problem


def _on_copy(project: Path, target: Path, max_bytes: int, read_copy: Callable[[Path], _T]) -> _T:
    """場所を確かめて開いた実体を一時フォルダへ写し、その写しを ``read_copy`` に読ませる。

    場所の検査で拒むものは例外のまま返す（``SessionLockError``・``JournalError``・``OSError``）。ファイルが無い・
    大きすぎる・写せないは資料の状態として ``_Unread``、フォルダを指していれば ``IsADirectoryError``。
    """
    try:
        with pinned_directory(project, target.parent) as (directory, fd):
            try:
                source = os.fdopen(
                    pinned_files.open_file(directory, fd, target.name, os.O_RDONLY, check=lambda _: None), "rb"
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


def _log(*, relative: str, started: float, operation: str, problem: str | None, format: str, **fields: object) -> None:  # noqa: A002
    if (log := current_runlog()) is not None:
        log.event_sync(
            "context_document_read",
            stage="reframe",
            level="warning" if problem else "info",
            file=relative,
            operation=operation,
            format=format,
            outcome=problem or "ok",
            **fields,
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )


def _rejected(reason: str, message: str | None = None) -> dict:
    if (log := current_runlog()) is not None:
        log.event_sync("context_tool_rejected", stage="reframe", tool="document_read", reason=reason)
    return {"ok": False, "reason": reason} | ({"message": message} if message else {})
