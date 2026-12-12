"""``doggies shepherd chat-minutes``: 取り込んだチャットの会話から、1 日 1 つの議事録を作る（#161）。

会話を取ってくるのは ``doggies connector fetch``。ここは取り込んであるものだけを読み、外へは何も送らない。日の分け方・
作り直しの判定・本文の組み立ては ``domain/shepherd/chat_minutes.py`` が持ち、ここは檻の中での実行・日ごとの LLM の
呼び出し・保存・状態・記録を持つ。

1 日ずつ「LLM → 議事録 → 状態」の順に終わらせる。途中で失敗した日は前の議事録と状態をそのまま残すので、次の実行で
もう一度試す。ほかの日は続ける。
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.markup import escape

from doggies.commands.console_encoding import MARK_NG, MARK_OK, MARK_WARN
from doggies.commands.shepherd.adapters import _CliAgentGateway
from doggies.domain.shepherd import chat_minutes as rules
from doggies.domain.shepherd.telemetry import ShepherdTelemetry
from doggies.services import confinement
from doggies.services.connector_conversations import read_fetched
from doggies.services.json_store import write_json_atomic
from doggies.services.runlog import RunLog

console = Console(highlight=False)
_STAGE = "chat-minutes"


def run_chat_minutes(dir: str, *, backend_name: str) -> int:
    """まだ議事録になっていない日と、発言が変わった日の議事録を作る。1 日でも失敗すれば 1 を返す。"""
    project = Path(dir).resolve()
    if not project.is_dir():
        console.print(f"[red]フォルダがありません: {escape(dir)}[/]")
        return 1
    rc = confinement.reexec_confined(
        ["shepherd", "chat-minutes", confinement.PROJECT_PLACEHOLDER, "--backend", backend_name],
        project_dir=project,
        backend_name=backend_name,
        hydrate_globs=(
            "0_KeyContext/**/*.md",
            "1_Communication/Minutes/**/*.md",
            ".doggies/connector/*/fetched/*/threads.jsonl",
        ),
    )
    if rc is not None:
        return rc
    # stellar:debt(scope) 同じ案件で 2 つ同時に動かすと、同じ日を二重に作る（後に書いた方が残る）。
    # upgrade: Desktop や Husky から自動で動かすときに commands/session_lock で排他する
    with RunLog(cwd=project, dog="shepherd", run_kind=_STAGE) as runlog:
        return _run(project, backend_name=backend_name, runlog=runlog)


def _run(project: Path, *, backend_name: str, runlog: RunLog) -> int:
    fetched = read_fetched(project)
    days = rules.split_days(fetched.threads)
    state = rules.read_state(project)
    pending = [day for day in days if state.days.get(day.date, {}).get("digest") != day.digest]
    runlog.event_sync(
        "chat_minutes_input",
        stage=_STAGE,
        level="warn" if fetched.skipped or state.status == "unreadable" else "info",
        connectors=sorted({source for source, _row in fetched.threads}),
        runs=fetched.runs,
        skipped_runs=fetched.skipped,
        threads=len(fetched.threads),
        state=state.status,
        pending=[day.date for day in pending],
        unchanged=len(days) - len(pending),
    )
    for run in fetched.skipped:
        where = escape(f"{run['connector']}/fetched/{run['run']}")
        console.print(f"[yellow]{MARK_WARN} 取り込んだ会話を読めないので飛ばします: {where}（{run['reason']}）[/]")
    if not pending:
        told = (
            "増えた発言はありません"
            if days
            else "取り込んだ会話がありません。先に `doggies connector fetch` を実行します"
        )
        console.print(f"{told}。議事録は変えていません")
        return 0

    telemetry = ShepherdTelemetry(runlog=runlog)
    gateway = _CliAgentGateway(project, verbose=False, telemetry=telemetry, backend_name=backend_name)
    failed = [day.date for day in pending if not _make(project, day, state, gateway, runlog)]
    if failed:
        runlog.mark_failed("chat_minutes_failed", dates=failed)
        console.print("[yellow]失敗した日は、次の実行でもう一度試します。前の議事録は残っています。[/]")
    telemetry.flush(agent="shepherd", backend=backend_name, status="failed" if failed else "completed")
    return 1 if failed else 0


def _make(project: Path, day: rules.Day, state: rules.State, gateway: _CliAgentGateway, runlog: RunLog) -> bool:
    """1 日分を作って状態に残す。失敗なら何も変えずに ``False``。"""
    record: dict[str, Any] = {"date": day.date, "messages": day.message_count, "earlier": day.earlier_count}
    known_id = state.days.get(day.date, {}).get("minutes_id")
    try:
        result = asyncio.run(gateway.chat_minutes(day.date, rules.render_conversation(day)))
        draft = rules.parse_draft(result.text)
        if draft.body is None:
            # 前に作った議事録があれば、そのまま残す（利用者のファイルを消さない）。
            outcome, minutes_id = "skipped", known_id
            record |= {"reason": "nothing_decided", "kept_minutes": known_id is not None}
        else:
            path, existing = _target(project, day.date, known_id)
            content, tag = rules.compose(day, draft.body, draft.fields.values, existing)
            _replace(path, content)
            outcome, minutes_id = "created" if existing is None else "rebuilt", str(tag["minutes_id"])
            record |= {"path": path.relative_to(project).as_posix(), **tag}
            record |= {"fields_block": draft.fields.block, "field_errors": draft.fields.errors}
        state.days[day.date] = {"digest": day.digest, "minutes_id": minutes_id, "outcome": outcome}
        write_json_atomic(project / rules.STATE_RELPATH, {"days": state.days}, sort_keys=True)
    except Exception as exc:  # noqa: BLE001 — 1 日の失敗でほかの日を止めない
        reason = exc.reason if isinstance(exc, (rules.InvalidDraft, _MinutesUnreadable)) else type(exc).__name__
        runlog.event_sync(
            "chat_minutes_day", stage=_STAGE, level="error", outcome="failed", reason=reason, error=str(exc), **record
        )
        console.print(f"[red]{MARK_NG} {day.date}: 議事録を作れませんでした（{escape(reason)}）[/]")
        return False
    runlog.event_sync("chat_minutes_day", stage=_STAGE, outcome=outcome, **record)
    if outcome == "skipped":
        console.print(f"[dim]{day.date}: 決定も依頼も無いので、議事録は作りません[/]")
    else:
        told = "作りました" if outcome == "created" else "作り直しました"
        console.print(f"{MARK_OK} {day.date}: 議事録を{told}（{escape(str(record['path']))}）", soft_wrap=True)
    return True


class _MinutesUnreadable(Exception):
    """前に作った議事録が見つからず、読めない議事録がある。新しく作ると 2 つになりうるので、その日は止める。"""

    reason = "minutes_unreadable"


def _target(project: Path, date: str, known_id: str | None) -> tuple[Path, bytes | None]:
    """保存先と、そこに今ある議事録。改名・移動の後も同じファイルを直す。見つからなければ新しく作る。"""
    if known_id is not None:
        found, unreadable = rules.minutes_paths(project, {known_id})
        if path := found.get(known_id):
            return path, path.read_bytes()
        if unreadable:
            raise _MinutesUnreadable(f"読めない議事録が {len(unreadable)} 件あります")
    path = rules.new_path(project, date)
    return path, path.read_bytes() if path.exists() else None


def _replace(path: Path, content: bytes) -> None:
    """隣の一時ファイルに書いて置き換える（途中で落ちても前の議事録が残る）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".chat-minutes-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
