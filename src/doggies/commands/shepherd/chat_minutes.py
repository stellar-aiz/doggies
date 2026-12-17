"""``doggies shepherd chat-minutes``: 取り込んだチャットの会話から、1 日 1 つの議事録を作る（#161）。

会話を取ってくるのは ``doggies connector fetch`` と同じ処理で、``--fetch`` のときだけ、檻に入る前に host で
呼ぶ（#164）。議事録を作る側は、取り込んであるものだけを檻の中で読み、外へは何も送らない。日の分け方・
作り直しの判定・本文の組み立ては ``domain/shepherd/chat_minutes.py`` が持ち、ここは檻の中での実行・日ごとの LLM の
呼び出し・保存・状態・記録を持つ。

1 日ずつ「LLM → 議事録 → 状態」の順に終わらせる。議事録を書く前に失敗した日は、前の議事録と状態をそのまま残す。議事録を
書いた後に状態を残せなかった日（``state_write_failed``）は、議事録だけが新しい。どちらも次の実行でもう一度試し、ほかの日は
続ける。

取り込んだ回が読めなくなった・消されたために、前に作ったときより古い会話しか無い日は、作り直さない（``conversation_lost``。
作り直すと、前の議事録にあった決定が消えるため）。

``--json`` は、desktop が進み具合と結果を出すための行を stdout に出す（本文と発言者の名前は入れない）。``--fetch`` なら
connector ごとに ``chat_minutes_fetched``、続けて ``chat_minutes_started``（作る日）、日ごとに ``chat_minutes_day``、
最後に ``chat_minutes_finished``。取り込みの行は host の親が、残りは檻の中の子が出す。
``chat_minutes_finished`` は議事録を作る側だけの結果で、取り込みの失敗は終了コードと ``chat_minutes_fetched`` に出る。
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
from pathlib import Path
from typing import Any, TextIO

from rich.console import Console
from rich.markup import escape

from doggies.commands.console_encoding import MARK_NG, MARK_OK, MARK_WARN
from doggies.commands.connector import RESTARTED, fetch_with_log
from doggies.commands.jsonl_wire import write_utf8_line
from doggies.commands.shepherd.adapters import _CliAgentGateway
from doggies.commands.shepherd.event_handlers import claim_jsonl_stdout, envelope, write_jsonl_line
from doggies.domain.shepherd import chat_minutes as rules
from doggies.domain.shepherd.minutes import read_minutes_id
from doggies.domain.shepherd.telemetry import ShepherdTelemetry
from doggies.services import confinement
from doggies.services.connector_conversations import FetchedThreads, read_fetched, run_order
from doggies.services.connector_store import ConnectorEntry, ConnectorError, providers
from doggies.services.json_store import write_json_atomic
from doggies.services.runlog import RunLog

console = Console(highlight=False)
_STAGE = "chat-minutes"


def run_chat_minutes(dir: str, *, backend_name: str, fetch: bool = False, json_output: bool = False) -> int:
    """まだ議事録になっていない日と、発言が変わった日の議事録を作る。1 日か 1 つの取り込みでも失敗すれば 1 を返す。"""
    project = Path(dir).resolve()
    if not project.is_dir():
        console.print(f"[red]フォルダがありません: {escape(dir)}[/]")
        return 1
    # 取り込みに失敗しても、取り込んであるものから議事録を作る。失敗は終了コードに残す。
    fetched_ok = _fetch_all(project, json_output=json_output) if fetch else True
    argv = ["shepherd", "chat-minutes", confinement.PROJECT_PLACEHOLDER, "--backend", backend_name]
    rc = confinement.reexec_confined(
        [*argv, "--json"] if json_output else argv,
        project_dir=project,
        backend_name=backend_name,
        hydrate_globs=(
            "0_KeyContext/**/*.md",
            "1_Communication/Minutes/**/*.md",
            ".doggies/connector/*/fetched/*/threads.jsonl",
            rules.STATE_RELPATH.as_posix(),
        ),
    )
    if rc is None:
        rc = _run_confined(project, backend_name=backend_name, json_output=json_output)
    return rc or (0 if fetched_ok else 1)


def _fetch_all(project: Path, *, json_output: bool) -> bool:
    """会話を取り込める全部の connector から、増えた会話を取り込む。全部成功なら ``True``。"""
    entries = providers("conversations")
    if not entries:
        error = "会話を取り込める connector が入っていません"
        results = [{"connector": None, "ok": False, "detail_code": "no_connector", "message": error}]
    else:
        results = [_fetch_one(entry, project) for entry in entries]
    for result in results:
        if json_output:
            line = envelope("chat_minutes_fetched", result, level="info" if result["ok"] else "error")
            write_utf8_line(sys.stdout, json.dumps(line, ensure_ascii=False))
        elif result["ok"]:
            count = f"{result['threads']} スレッド（{result['messages']} 件）を取り込みました"
            told = count if result["threads"] else "増えた会話はありません"
            console.print(f"{MARK_OK} {escape(result['connector'])}: {told}")
            if result["restarted"]:
                console.print(
                    f"[yellow]{MARK_WARN} {result['restarted']}。これより前の会話は抜けていることがあります[/]"
                )
        else:
            name = f"{result['connector']}: " if result["connector"] else ""
            console.print(f"[red]{MARK_NG} {escape(name + result['message'])}（{result['detail_code']}）[/]")
    return all(result["ok"] for result in results)


def _fetch_one(entry: ConnectorEntry, project: Path) -> dict[str, Any]:
    try:
        fetched = fetch_with_log(entry, project)
    except ConnectorError as exc:
        return {"connector": entry.name, "ok": False, "detail_code": exc.detail_code, "message": exc.message}
    return {
        "connector": entry.name,
        "ok": True,
        "threads": fetched.threads,
        "messages": fetched.messages,
        "restarted": RESTARTED.get(fetched.start),
    }


class _Wire:
    """``--json`` の行の書き先。``out`` が無ければ何も出さない。"""

    def __init__(self, out: TextIO | None) -> None:
        self._out = out

    def emit(self, event: str, **payload: Any) -> None:
        if self._out is not None:
            write_jsonl_line(self._out, envelope(event, payload))

    def finish(self, status: str, reason: str | None = None) -> None:
        self.emit("chat_minutes_finished", status=status, reason=reason)


def _run_confined(project: Path, *, backend_name: str, json_output: bool) -> int:
    wire = _Wire(claim_jsonl_stdout() if json_output else None)
    # stellar:debt(scope) 同じ案件で 2 つ同時に動かすと、同じ日を二重に作る（後に書いた方が残る）。
    # upgrade: Desktop や Husky から自動で動かすときに commands/session_lock で排他する
    with RunLog(cwd=project, dog="shepherd", run_kind=_STAGE) as runlog:
        return _run(project, backend_name=backend_name, runlog=runlog, wire=wire)


def _run(project: Path, *, backend_name: str, runlog: RunLog, wire: _Wire) -> int:
    fetched = read_fetched(project)
    days = rules.split_days(fetched.threads)
    try:
        state = rules.read_state(project)
    except OSError as exc:
        # 空とみなして続けると、議事録の ID を失って二重に作る。
        runlog.event_sync("chat_minutes_state_blocked", stage=_STAGE, level="error", error_type=type(exc).__name__)
        runlog.mark_failed("chat_minutes_state_blocked", error_type=type(exc).__name__)
        console.print(
            f"[red]{MARK_NG} {rules.STATE_RELPATH.as_posix()} を開けないので止めました"
            f"（{type(exc).__name__}）。議事録は変えていません[/]"
        )
        wire.finish("failed", "state_blocked")
        return 1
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
    wire.emit("chat_minutes_started", pending=[day.date for day in pending], skipped_runs=len(fetched.skipped))
    for run in fetched.skipped:
        inner = f"fetched/{run['run']}" if run["run"] else ""
        where = escape("/".join(part for part in (".doggies/connector", run["connector"], inner) if part))
        console.print(f"[yellow]{MARK_WARN} 取り込んだ会話を読めないので飛ばします: {where}（{run['reason']}）[/]")
    if not days and fetched.skipped:
        runlog.mark_failed("chat_minutes_no_readable_conversation")
        console.print(f"[red]{MARK_NG} 読める会話がありません。議事録は変えていません[/]")
        wire.finish("failed", "no_readable_conversation")
        return 1
    if not pending:
        told = (
            "増えた発言はありません"
            if days
            else "取り込んだ会話がありません。先に `doggies connector fetch` を実行します"
        )
        console.print(f"{told}。議事録は変えていません")
        wire.finish("nothing_new")
        return 0

    telemetry = ShepherdTelemetry(runlog=runlog)
    gateway = _CliAgentGateway(project, verbose=False, telemetry=telemetry, backend_name=backend_name)
    failed = [day.date for day in pending if not _make(project, day, state, fetched, gateway, runlog, wire)]
    if failed:
        runlog.mark_failed("chat_minutes_failed", dates=failed)
        console.print("[yellow]失敗した日は、次の実行でもう一度試します。[/]")
    telemetry.flush(agent="shepherd", backend=backend_name, status="failed" if failed else "completed")
    wire.finish("failed" if failed else "completed", "days_failed" if failed else None)
    return 1 if failed else 0


def _make(
    project: Path,
    day: rules.Day,
    state: rules.State,
    fetched: FetchedThreads,
    gateway: _CliAgentGateway,
    runlog: RunLog,
    wire: _Wire,
) -> bool:
    """1 日分を作って状態に残す。失敗なら ``False``（議事録を書く前の失敗なら、何も変えていない）。"""
    record: dict[str, Any] = {"date": day.date, "messages": day.message_count, "earlier": day.earlier_count}
    entry = state.days.get(day.date, {})
    known_id = entry.get("minutes_id")
    try:
        _check_not_lost(entry, fetched)
        _target(project, day.date, entry)  # 保存先を決められない日は、LLM を呼ぶ前に止める
        result = asyncio.run(gateway.chat_minutes(day.date, rules.render_conversation(day)))
        draft = rules.parse_draft(result.text)
        path, existing = _target(project, day.date, entry)
        if draft.body is None:
            # 前に作った議事録があれば、そのまま残す（利用者のファイルを消さない）。状態を失っていたら ID を引き継ぐ。
            outcome, minutes_id = "skipped", known_id or read_minutes_id(existing)
            record |= {"reason": "nothing_decided", "kept_minutes": existing is not None}
        else:
            content, tag = rules.compose(day, draft.body, draft.fields.values, existing)
            _replace(path, content)
            outcome, minutes_id = "created" if existing is None else "rebuilt", str(tag["minutes_id"])
            record |= {"path": path.relative_to(project).as_posix(), **tag}
            record |= {"fields_block": draft.fields.block, "field_errors": draft.fields.errors}
        state.days[day.date] = {
            "digest": day.digest,
            "minutes_id": minutes_id,
            "outcome": outcome,
            "path": path.relative_to(project).as_posix() if minutes_id else None,
            "threads": {key: fetched.newest[key] for key in (f"{t.source}/{t.thread}" for t in day.threads)},
        }
        try:
            write_json_atomic(project / rules.STATE_RELPATH, {"days": state.days}, sort_keys=True)
        except OSError as exc:
            raise _Stopped("state_write_failed", type(exc).__name__) from exc
    except Exception as exc:  # noqa: BLE001 — 1 日の失敗でほかの日を止めない
        reason = exc.reason if isinstance(exc, (rules.InvalidDraft, _Stopped)) else type(exc).__name__
        failed = {**record, "outcome": "failed", "reason": reason, "error": str(exc)}
        runlog.event_sync("chat_minutes_day", stage=_STAGE, level="error", **failed)
        told = _TOLD.get(reason, "議事録を作れませんでした")
        console.print(f"[red]{MARK_NG} {day.date}: {told}（{escape(reason)}）[/]")
        wire.emit("chat_minutes_day", date=day.date, outcome="failed", reason=reason, message=told, path=None)
        return False
    runlog.event_sync("chat_minutes_day", stage=_STAGE, outcome=outcome, **record)
    wire.emit("chat_minutes_day", date=day.date, outcome=outcome, reason=record.get("reason"), path=record.get("path"))
    if outcome == "skipped":
        console.print(f"[dim]{day.date}: 決定も依頼も無いので、議事録は作りません[/]")
    else:
        told = "作りました" if outcome == "created" else "作り直しました"
        console.print(f"{MARK_OK} {day.date}: 議事録を{told}（{escape(str(record['path']))}）", soft_wrap=True)
    return True


#: 失敗の理由ごとの画面の文。無いものは「議事録を作れませんでした」。
_TOLD = {
    "conversation_lost": "前に使った会話が読めないか無くなっているので、作り直しませんでした",
    "minutes_unreadable": "読めない議事録があるので、二重に作らないよう止めました",
    "minutes_ambiguous": "同じ ID の議事録が複数あり、どれを直すか決められないので止めました",
    "state_write_failed": "結果を記録できませんでした。次の実行で作り直すことがあります",
}


class _Stopped(Exception):
    """その日を止めた理由。``reason`` は :data:`_TOLD` のキー。"""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


def _check_not_lost(entry: dict[str, Any], fetched: FetchedThreads) -> None:
    """前に作ったときより古い会話しか無ければ止める。発言の削除は、新しい回に入るので止まらない。"""
    used: dict[str, str] = entry.get("threads", {}) if entry.get("minutes_id") else {}
    lost = [key for key, run in used.items() if run_order(fetched.newest.get(key, "")) < run_order(run)]
    if lost:
        raise _Stopped("conversation_lost", f"{len(lost)} スレッドが前に作ったときより古いか、ありません")


def _target(project: Path, date: str, entry: dict[str, Any]) -> tuple[Path, bytes | None]:
    """保存先と、そこに今ある議事録。改名・移動の後も同じファイルを直す。見つからなければ新しく作る。

    利用者が複製して同じ ID が複数あれば、最後に書いた場所にある方を直す。
    """
    if known_id := entry.get("minutes_id"):
        found, unreadable = rules.minutes_paths(project, {known_id})
        copies = {path.relative_to(project).as_posix(): path for path in found.get(known_id, ())}
        if last := copies.get(entry.get("path") or ""):
            return last, last.read_bytes()
        if unreadable:
            raise _Stopped("minutes_unreadable", f"読めない議事録: {'、'.join(unreadable)}")
        if len(copies) > 1:
            raise _Stopped("minutes_ambiguous", f"同じ ID の議事録: {'、'.join(copies)}")
        for path in copies.values():
            return path, path.read_bytes()
    path = rules.new_path(project, date)
    return path, path.read_bytes() if path.exists() else None


def _replace(path: Path, content: bytes) -> None:
    """隣の一時ファイルに書いて置き換える（途中で落ちても前の議事録が残る）。権限は前のファイルから引き継ぐ。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".chat-minutes-{secrets.token_hex(8)}")
    try:
        with temporary.open("xb") as stream:
            stream.write(content)
        if path.exists():
            temporary.chmod(path.stat().st_mode & 0o777)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
