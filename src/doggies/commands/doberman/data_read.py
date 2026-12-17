"""文脈メンテの会話で、利用者が指定した ``2_Data/`` のファイル 1 件の抜粋を読む（Issue #304）。

Word・Excel・PowerPoint・PDF は Read では読めないので、巡回のタグと同じ抜粋処理（``excerpt.excerpt``）を、画像なし・
切れたら全体から取る形で使う。返すのは抜粋で、全文ではない。

場所の検査: プロジェクト相対で ``2_Data/`` の下だけ。絶対パス・``.``・``..`` は拒む。親のフォルダは
``pinned_directory`` で固定し（途中のリンクを拒む）、ファイルはリンクを辿らずに開いて通常ファイル・リンク数 1 を
確かめる（``records._open_file``）。抜粋処理は同じファイルを何度も開き直すので、開いた実体を一時フォルダへ写して
その写しを読む（検査の後に差し替えられても、檻の外や別のファイルを読まない）。入力のファイルは変えない。

記録: 場所で拒んだら ``context_tool_rejected``（tool は ``data_read``、reason は理由の名前）。読んだら
``context_data_read`` に形式・結果・字数・切り詰め（``basis`` が ``partial`` なら一部だけ）・全体からの取り方を
出す。本文は記録しない。語彙の意味は ``doctor_data`` の docstring。
"""

from __future__ import annotations

import errno
import os
import shutil
import tempfile
import time
from pathlib import Path

from doggies.commands.doberman import excerpt, records
from doggies.commands.doberman.data_scan import DATA_RELDIR
from doggies.commands.session_lock import SessionLockError, pinned_directory
from doggies.domain.doberman import data_tag
from doggies.services.runlog import current_runlog

#: 写す前に断る大きさ。形式ごとの上限で最も大きい PDF に合わせる（それより小さい形式は抜粋処理が自分で断る）。
MAX_BYTES = excerpt.PDF_MAX_BYTES
#: 抜粋の ``details`` のうち、会話に返す件数（ページ数・シート数など）。
_RETURNED_DETAILS = (
    "pages",
    "sheets",
    "slides",
    "pages_read",
    "positions",
    "whole_chars",
    "slides_shown",
    "sheets_shown",
)


def read(project: Path, relative: str) -> dict:
    """``relative``（プロジェクト相対）の抜粋。読めなければ ``ok`` が false で ``reason`` に理由の名前。"""
    # Path は ``./`` や重なった区切りを黙って畳むので、書かれたままの成分で確かめる
    parts = relative.replace("\\", "/").split("/")
    if (
        Path(relative).is_absolute()
        or Path(relative).drive
        or parts[0] != DATA_RELDIR.name
        or {"", ".", ".."} & set(parts)
    ):
        return _rejected("path_outside_data")
    if len(parts) < 2:
        return _rejected("not_a_file")
    path = Path(*parts)
    started = time.monotonic()
    try:
        found = _excerpt_copy(project, path)
    except FileNotFoundError:
        found = excerpt.Excerpt(excerpt.format_of(path.name), "", False, problem="not_found")
    except (SessionLockError, records.JournalError, OSError) as exc:
        if isinstance(exc, (SessionLockError, records.JournalError)) or getattr(exc, "errno", None) in _LINK_ERRNOS:
            return _rejected("unsafe_entry")
        error = {"error": type(exc).__name__}
        found = excerpt.Excerpt(excerpt.format_of(path.name), "", False, details=error, problem="unreadable")
    problem = found.problem or (None if found.text.strip() else "no_text")
    if (log := current_runlog()) is not None:
        log.event_sync(
            "context_data_read",
            stage="reframe",
            level="warning" if problem else "info",
            file=relative,
            format=found.format,
            outcome=problem or "ok",
            chars=len(found.text),
            truncated=found.truncated,
            basis=data_tag.basis_of(problem, found.truncated),
            **{key: found.details[key] for key in ("sampling", "sampling_error", "error") if key in found.details},
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )
    base = {"path": relative, "format": excerpt.FORMAT_LABELS[found.format]}
    if problem:
        return {"ok": False, "reason": problem} | base
    details = {key: found.details[key] for key in _RETURNED_DETAILS if key in found.details}
    return {
        "ok": True,
        **base,
        "truncated": found.truncated,
        "sampling": found.details.get("sampling"),
        **({"sampling_error": found.details["sampling_error"]} if "sampling_error" in found.details else {}),
        **({"details": details} if details else {}),
        "text": found.text,
    }


#: リンクを辿らずに開いたときの errno。末尾のリンクは ELOOP（FreeBSD 系は EMLINK）、途中のフォルダのリンクは
#: ``O_DIRECTORY`` で ENOTDIR。
_LINK_ERRNOS = {errno.ELOOP, errno.EMLINK, errno.ENOTDIR}


def _excerpt_copy(project: Path, path: Path) -> excerpt.Excerpt:
    with pinned_directory(project, path.parent) as (directory, fd):
        source = os.fdopen(records._open_file(directory, fd, path.name, os.O_RDONLY, check=lambda _: None), "rb")
    with source, tempfile.TemporaryDirectory(prefix="doberman-data-read-") as scratch:
        if os.fstat(source.fileno()).st_size > MAX_BYTES:
            return excerpt.Excerpt(excerpt.format_of(path.name), "", False, problem="too_large_to_excerpt")
        # 名前は拡張子だけを残す（形式は拡張子で決まる。日本語や長い名前を一時フォルダに持ち込まない）
        copy = Path(scratch) / f"source{path.suffix.lower()}"
        with copy.open("wb") as target:
            shutil.copyfileobj(source, target)
        return excerpt.excerpt(copy, images=False, whole=True)


def _rejected(reason: str) -> dict:
    if (log := current_runlog()) is not None:
        log.event_sync("context_tool_rejected", stage="reframe", tool="data_read", reason=reason)
    return {"ok": False, "reason": reason}
