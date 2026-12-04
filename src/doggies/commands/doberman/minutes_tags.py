"""``patrol --target minutes`` のメタデータの補完: 既存の議事録に共通の frontmatter を 1 件ずつ足す（#3206）。

tag はドッグタグ（迷子札）。議事録 1 件ごとに、これは何かを決まった項目で書いて付ける。

frontmatter の共通 8 キーが欠けた議事録（未整備）を古い順に ``limit`` 件まで処理する。議事録 1 件につき
ツールを持たない ``doberman-tag-minutes`` stage を 1 回呼び（同時に ``CONCURRENCY`` 件まで）、参加者・議題の
値だけを受け取る。値の検証・frontmatter の組み立て・書き込みは機械（``domain/doberman/minutes_tag.py``）。
LLM に聞く項目がすでにある議事録は LLM を呼ばない。途中で止めても、次の実行は残りから続く。
案件の整備定義（#3207）があれば、その項目のキーが欠けた議事録も対象にし、欠けた項目だけを聞いて
``project_fields`` の下に書く。定義は呼び出し側（``patrol``）が読んで検証済みのものだけを受け取る。

書き込みは議事録のフォルダを掴んだ上で、リパースポイント・リンクを辿らずに開き、読んだときと内容のハッシュが
同じときだけ置き換える（その間に人や Shepherd が直したら書かない）。置き換えに失敗しても元の議事録は残る
（#3019）。確認台帳に記録済みの内容だったら、新しい内容へ確認を引き継ぐ。in-flight の印は見ない（印は対象の
議事録を指さず、残った印が議事録を永久に止めるため。ハッシュの照合で代える）。

1 件の失敗（呼び出し・応答の検証・書き込み）は理由を RunLog に残して次へ進む。値（人名など）は残さない。
confined の子の中でだけ呼ばれる（``patrol.run_patrol`` が再実行する）。
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Any

from doggies.commands.doberman import minutes_ledger, records, stages, tagging
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR, _minutes_files, order_key
from doggies.commands.doberman.chat_lock import SessionLockError, pinned_directory
from doggies.commands.doberman.tagging import Failed as _Failed
from doggies.commands.doberman.tagging import structured as _structured
from doggies.domain.doberman import minutes_tag
from doggies.domain.doberman.definition import Definition, Field
from doggies.domain.doberman.minutes_tag import Tag
from doggies.paths import is_link
from doggies.services.llm.factory import resolve
from doggies.services.runlog import RunLog

CONCURRENCY = 6  # digest にならう
_NAME = re.compile(r"[^\\/:*?\"<>|\x00-\x1f]+\.md")


@dataclass(frozen=True)
class Target:
    rel: str  # Minutes/ からの相対パス（posix）
    digest: str  # 読んだときの内容の sha256
    tag: Tag


def _minutes_name(name: str) -> None:
    """議事録のファイル名（日本語可）だけを通す。置き換えの一時ファイルは ``records`` の短い名前（#3255）。"""
    if not _NAME.fullmatch(name) or name.startswith(".") or name.removesuffix(".md").endswith((".", " ")):
        raise records.JournalError("invalid_filename")


def scan(project: Path, definition: Definition | None = None) -> tuple[list[Target], int, list[dict]]:
    """未整備の議事録（古い順）、整備済みの件数、書き足せない議事録（パスと理由）。

    ``definition`` は案件の整備定義（#3207）。その項目のキーが欠けた議事録も未整備に数える。
    """
    fields = definition.fields if definition else ()
    root = project / MINUTES_RELDIR
    targets: list[Target] = []
    complete = 0
    unsupported: list[dict] = []
    for path in sorted(_minutes_files(root, project), key=lambda p: (order_key(p.name), p.as_posix())):
        rel = path.relative_to(root).as_posix()
        reason, data = None, b""
        try:
            if is_link(path):
                reason = "link"
            elif not path.is_file():
                continue
            elif path.stat().st_nlink != 1:
                reason = "hardlink"
            elif not records.fits(path.parent, path.name):
                reason = records.PATH_TOO_LONG  # 置き換えの一時ファイルが上限を超える（#3255）
            else:
                data = path.read_bytes()
        except OSError:
            reason = "unreadable"
        if reason is None:
            tag = minutes_tag.read_tag(data, fields)
            if tag.state == "complete":
                complete += 1
                continue
            if tag.state == "incomplete":
                targets.append(Target(rel, sha256(data).hexdigest(), tag))
                continue
            reason = tag.reason
        unsupported.append({"path": rel, "reason": reason})
    return targets, complete, unsupported


def _write(project: Path, target: Target, values: dict[str, object], fields: tuple[Field, ...]) -> tuple[str, str]:
    """内容が読んだときのままなら書き足す。``(outcome, 書いた内容の sha256)``。outcome は written / changed。"""
    relative = PurePosixPath(target.rel)
    name = relative.name
    with pinned_directory(project, MINUTES_RELDIR / relative.parent) as (directory, dir_fd):
        with os.fdopen(records._open_file(directory, dir_fd, name, os.O_RDONLY, check=_minutes_name), "rb") as stream:
            current = stream.read()
        if sha256(current).hexdigest() != target.digest:
            return "changed", ""
        new = minutes_tag.compose(current, target.tag, values)
        if problem := minutes_tag.check_composed(current, target.tag, new, fields):
            raise _Failed("compose_failed", detail=problem)
        records.replace_file(directory, dir_fd, name, new, check=_minutes_name)
        with os.fdopen(records._open_file(directory, dir_fd, name, os.O_RDONLY, check=_minutes_name), "rb") as stream:
            if stream.read() != new:
                raise _Failed("verify_mismatch")
    return "written", sha256(new).hexdigest()


def _safe_write(project: Path, target: Target, values: dict[str, object], fields: tuple[Field, ...]) -> tuple[str, str]:
    try:
        return _write(project, target, values, fields)
    except OSError as exc:
        winerror = getattr(exc, "winerror", None)
        raise _Failed("write_failed", detail=type(exc).__name__, errno=exc.errno, winerror=winerror) from exc
    except (SessionLockError, records.JournalError) as exc:
        raise _Failed("write_failed", detail=str(exc)) from exc


async def _ask_values(
    project: Path,
    target: Target,
    keys: tuple[str, ...],
    backend_name: str,
    gate: asyncio.Semaphore,
    log: RunLog,
    definition: Definition | None,
) -> dict[str, object] | None:
    """LLM に聞いた値。大きすぎて LLM に渡さなかったら ``None``。"""
    name = PurePosixPath(target.rel).name
    prompt = minutes_tag.build_prompt(name, target.tag.body, target.digest, keys, definition)
    size = len(prompt.encode("utf-8"))
    if size > minutes_tag.MAX_INPUT_BYTES:
        return None
    fields = definition.fields if definition else ()
    async with gate:
        await log.event("minutes_tag_started", stage="patrol", file=target.rel, input_bytes=size)
        schema = minutes_tag.output_schema(keys, fields)
        turn = await tagging.call(
            tagging.ask(
                resolve, stages.DOBERMAN_TAG_MINUTES, schema, prompt,
                project=project, backend_name=backend_name, log=log, stage="patrol",
            )
        )  # fmt: skip
    answers, keyword = minutes_tag.check_output(_structured(turn), keys, fields)
    if answers is None:
        raise _Failed("invalid_output", detail=keyword)
    return answers


async def _fill_one(
    project: Path,
    target: Target,
    backend_name: str,
    gate: asyncio.Semaphore,
    log: RunLog,
    definition: Definition | None = None,
) -> dict:
    """1 件を処理して結果を返す。失敗は ``failed`` として返し、例外にしない（中断だけは伝える）。"""
    name = PurePosixPath(target.rel).name
    fields = definition.fields if definition else ()
    values = minutes_tag.machine_values(name, target.tag, fields)
    keys = tuple(key for key in minutes_tag.LLM_FIELDS if key in target.tag.missing) + target.tag.missing_fields
    result: dict = {"path": target.rel, "outcome": "written", "reason": None}
    started = time.monotonic()
    try:
        if keys:
            answers = await _ask_values(project, target, keys, backend_name, gate, log, definition)
            if answers is None:
                result["reason"] = "too_large"
            else:
                values = minutes_tag.merge_answers(values, answers)
        outcome, written = _safe_write(project, target, values, fields)
    except _Failed as failure:
        await log.event(
            "minutes_tag_failed",
            stage="patrol",
            level="error",
            file=target.rel,
            reason=failure.reason,
            **failure.fields,
        )
        return result | {"outcome": "failed", "reason": failure.reason, "detail": failure.fields.get("detail")}
    if outcome == "changed":
        await log.event("minutes_tag_changed", stage="patrol", level="warning", file=target.rel)
        return result | {"outcome": "changed"}
    ledger = None
    try:
        path = (MINUTES_RELDIR / target.rel).as_posix()
        if minutes_ledger.carry_over(project, path, target.digest, written, run_id=log.run_id):
            ledger = "carried_over"
    except OSError as exc:
        ledger = "write_failed"
        await log.event("ledger_write_failed", stage="ledger", level="error", file=name, reason=type(exc).__name__)
    children: dict = values[minutes_tag.PROJECT_FIELDS_KEY]  # type: ignore[assignment]
    added = list(target.tag.missing)
    empty = [key for key in added if values[key] in (None, [])]
    prefix = f"{minutes_tag.PROJECT_FIELDS_KEY}."
    added += [prefix + key for key in target.tag.missing_fields]
    empty += [prefix + key for key in target.tag.missing_fields if children[key] in (None, [])]
    await log.event(
        "minutes_tagged",
        stage="patrol",
        file=target.rel,
        reason=result["reason"],
        ledger=ledger,
        added=added,
        empty=empty,
        elapsed_ms=int((time.monotonic() - started) * 1000),
    )
    return result | {"added": added, "empty": empty, "ledger": ledger}


async def _fill(
    project: Path, targets: list[Target], backend_name: str, log: RunLog, definition: Definition | None
) -> list[dict]:
    gate = asyncio.Semaphore(CONCURRENCY)
    calls = [asyncio.create_task(_fill_one(project, target, backend_name, gate, log, definition)) for target in targets]
    return await tagging.settle(calls, [target.rel for target in targets], log, failed_event="minutes_tag_failed")


def run_tags(
    project: Path, log: RunLog, *, limit: int, backend_name: str, definition: Definition | None = None
) -> dict:
    """未整備の議事録を ``limit`` 件まで補完し、``--json`` の ``tag`` を返す。``definition`` は検証済みの整備定義。"""
    targets, complete, unsupported = scan(project, definition)
    for item in unsupported:
        log.event_sync(
            "minutes_tag_unsupported", stage="patrol", level="warning", file=item["path"], reason=item["reason"]
        )
    selected = tagging.untried(targets, "minutes_tag", lambda target: target.rel)[:limit]
    log.event_sync(
        "minutes_tag_scanned",
        stage="patrol",
        incomplete=len(targets),
        complete=complete,
        unsupported=len(unsupported),
        selected=len(selected),
        limit=limit,
    )
    results = asyncio.run(_fill(project, selected, backend_name, log, definition)) if selected else []
    outcomes = [item["outcome"] for item in results]
    counts: dict[str, Any] = {
        "processed": len(results),
        "written": outcomes.count("written"),
        "changed": outcomes.count("changed"),
        "failed": outcomes.count("failed"),
        "remaining": len(targets) - outcomes.count("written"),
        "carried_over": sum(item.get("ledger") == "carried_over" for item in results),
    }
    log.event_sync("minutes_tag_settled", stage="patrol", **counts)
    if failed := outcomes.count("failed"):
        log.mark_failed("minutes_tag_failed", count=failed)
    outcome = "processed" if selected else ("limit_zero" if targets else "nothing_to_do")
    return {
        "outcome": outcome,
        "limit": limit,
        "incomplete": len(targets),
        **counts,
        "unsupported": unsupported,
        "results": results,
    }
