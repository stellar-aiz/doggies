"""自動整備で案件の依頼を照合し、個人索引の既存の確認に用途だけを引き渡す。

#312 以降の整理の会話は別の返事待ち。そちらの台帳は変更しない。
待ち・見送りは個人ごと。会話・表の番号は今回の入力だけに有効で、AI に件数を決めさせない。
"""

from __future__ import annotations

import os
import re
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

import click
from jsonschema import Draft202012Validator

from doggies.commands import approval
from doggies.commands.conversation_folders import RESEARCH_HISTORY as HISTORY
from doggies.commands.conversation_history import parse_lines
from doggies.commands.doberman import context_proposals, index_proposal, records
from doggies.commands.index import database, files
from doggies.commands.session_lock import SessionLockError, acquire_index_lock, pinned_directory
from doggies.domain.doberman.personal_index import CANDIDATE_SCHEMA, Invalid, text
from doggies.services.runlog import RunLog

ROOT = Path(".doggies/doberman/index-candidates")
DAYS, MIN_CHATS, LIMIT = 90, 3, 3
_TEMPLATE = re.compile(
    r"^(?:よろしくお願いします|ありがとう(?:ございます)?|続けて|はい|いいえ|了解|ok|こんにちは)[。！!]*$", re.I
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _event(log: RunLog, outcome: str, reason: str, count: int = 0, excluded: int = 0) -> None:
    log.event_sync(
        "index_candidates",
        stage="index",
        outcome=outcome,
        reason=reason,
        conversations=count,
        excluded=excluded,
        days=DAYS,
    )


def _name(owner: str) -> str:
    return sha256(owner.encode()).hexdigest() + ".json"


def _partition(items: list[dict]) -> dict:
    return {"existing": [item for item in items if not item["gap"]], "pending": [item for item in items if item["gap"]]}


def _load(project: Path, owner: str) -> dict:
    state = records.read_document(project, ROOT, _name(owner))
    if state is None:
        return {"pending": [], "existing": [], "declined": {}}
    # 旧履歴は採用・案内・見送りを区別できないので、明示された見送りだけを使う。
    state.setdefault("declined", {})
    state.setdefault("existing", [])
    if not all(isinstance(state.get(k), list) for k in ("pending", "existing")) or not isinstance(
        state["declined"], dict
    ):
        raise Invalid("invalid_proposal")
    try:
        items = state["existing"] + state["pending"]
        for item in items:
            for key in ("purpose", "start", "end", "example"):
                text(item[key])
            if item["gap"] != "":
                text(item["gap"])
            if not isinstance(item["tables"], list) or not isinstance(item["chats"], list):
                raise Invalid("invalid_proposal")
        if items and (not isinstance(state.get("owners"), list) or type(state.get("unavailable")) is not int):
            raise Invalid("invalid_proposal")
    except (TypeError, KeyError) as exc:
        raise Invalid("invalid_proposal") from exc
    state.update(_partition(items))
    return state


_HISTORY_NAME = re.compile(r"sk1-[0-9a-f]{32}\.jsonl")


def _check_name(name: str) -> None:
    if not _HISTORY_NAME.fullmatch(name):
        raise records.JournalError("invalid_filename")


def _turn(entry: dict, key: str, now: datetime) -> dict | None:
    try:
        if entry.get("stopped") or entry.get("role", "user") != "user":
            return None
        prompt = entry.get("prompt")
        if isinstance(prompt, str):
            prompt = prompt.split("\n\n対象パス:\n", 1)[0]
        at = datetime.fromisoformat(entry["at"]).astimezone(timezone.utc)
        if not now - timedelta(days=DAYS) <= at <= now:
            return None
        if not isinstance(prompt, str) or not prompt.strip() or _TEMPLATE.fullmatch(prompt.strip()):
            return None
        return {"chat": key, "at": at.isoformat(), "prompt": prompt.strip()[:500]}
    except (ValueError, TypeError, KeyError, OverflowError):
        return None


def _history(project: Path, now: datetime) -> tuple[list[dict], int]:
    """Husky の会話の履歴（1 会話 1 JSONL、Issue #384）から、最近の依頼を集める。読めない履歴は飛ばす。"""
    turns, total = [], 0
    try:
        with pinned_directory(project, HISTORY) as (folder, fd):
            for name in sorted(n for n in os.listdir(folder if os.name == "nt" else fd) if _HISTORY_NAME.fullmatch(n)):
                try:
                    rows = parse_lines(records.read_optional(folder, fd, name, check=_check_name) or b"")[0]
                except (OSError, ValueError, records.JournalError):
                    continue
                total += len(rows)
                turns += [row for entry in rows if (row := _turn(entry, name.removesuffix(".jsonl"), now))]
    except FileNotFoundError:
        return [], 0
    turns.sort(key=lambda row: row["at"], reverse=True)
    # 1件の長い会話で他の用途が埋もれないよう、各会話の最新の依頼を優先する。
    first, rest = {}, []
    for row in turns:
        if row["chat"] in first:
            rest.append(row)
        else:
            first[row["chat"]] = row
    selected = [*first.values(), *rest][:80]
    return selected, total - len(selected)


def _catalog(project: Path) -> tuple[list[dict], int]:
    tables = []
    unavailable = 0
    for owner in files.owners(project):
        try:
            image = files.published(project, owner)
            database.read(image, owner, "check")
            data = database.read(image, owner, "catalog")
            for name, description, documentation, _ in data["rows"]:
                tables.append(dict(owner=owner, name=name, description=description, documentation=documentation))
        except (
            OSError,
            records.JournalError,
            SessionLockError,
            sqlite3.Error,
            database.Refused,
            ValueError,
            TypeError,
        ):
            unavailable += 1
    return tables, unavailable


def _numbers(values: list, size: int) -> set[int]:
    return {v for v in values if type(v) is int and 0 <= v < size}


def _check(raw: dict, turns: list[dict], tables: list[dict], history: dict) -> dict | None:
    purpose = text(raw["purpose"]).strip()
    previous = history.get(purpose, {}) if raw["gap"] else {}
    numbers = _numbers(raw["turns"], len(turns))
    dates = {
        turns[i]["chat"]: turns[i]["at"]
        for i in sorted(numbers, reverse=True)
        if turns[i]["at"] > previous.get("at", "") and turns[i]["chat"] not in previous.get("chats", [])
    }
    if len(dates) < MIN_CHATS:
        return None
    refs = sorted(_numbers(raw["tables"], len(tables)))
    gap = text(raw["gap"]) if raw["gap"] else ""
    if not gap and (not refs or len(refs) != len(set(raw["tables"]))):
        return None
    return dict(
        purpose=purpose,
        chats=sorted(dates),
        start=min(dates.values())[:10],
        end=max(dates.values())[:10],
        tables=[f"{text(tables[i]['owner'])} / {text(tables[i]['name'])}" for i in refs],
        gap=gap,
        example=text(raw["example"]),
    )


def _select(reply: dict, turns: list[dict], tables: list[dict], history: dict) -> list[dict]:
    if not Draft202012Validator(CANDIDATE_SCHEMA).is_valid(reply):
        raise Invalid("invalid_proposal")
    found: dict[str, dict] = {}
    for raw in reply["candidates"]:
        item = _check(raw, turns, tables, history)
        if item:
            found.setdefault(item["purpose"], item)
    return sorted(found.values(), key=lambda item: (-len(item["chats"]), item["purpose"]))[:LIMIT]


def _discover(project: Path, owner: str, backend: str, log: RunLog) -> None:
    state = _load(project, owner)
    if state["pending"] or context_proposals.sniff_status(project).get("waiting"):
        _event(log, "skipped", "waiting")
        return
    now = _now()
    turns, excluded = _history(project, now)
    count = len({row["chat"] for row in turns})
    if excluded:
        _event(log, "excluded", "filtered_or_limit", count, excluded)
    if count < MIN_CHATS:
        if state["existing"]:
            state["existing"] = []
            state.pop("input", None)
            records.publish_document(project, ROOT, _name(owner), state)
        _event(log, "skipped", "insufficient", count, excluded)
        return
    tables, unavailable = _catalog(project)
    fingerprint = sha256(database.encode([turns, tables, unavailable]).encode()).hexdigest()
    if state.get("input") == fingerprint:
        _event(log, "skipped", "unchanged", count, excluded)
        return
    history = {k: v for k, v in state["declined"].items() if v["at"] >= (now - timedelta(days=DAYS)).isoformat()}
    payload = {
        "候補探索": [{"番号": i, "会話": row["chat"], "依頼": row["prompt"]} for i, row in enumerate(turns)],
        "表": [{"番号": i, **row} for i, row in enumerate(tables)],
        "過去の用途": list(history),
    }
    reply = index_proposal.propose(project, backend, database.encode(payload).encode(), log)
    items = _select(reply, turns, tables, history)
    if context_proposals.sniff_status(project).get("waiting"):
        _event(log, "skipped", "waiting")
        return
    state = dict(
        declined=history,
        **_partition(items),
        input=fingerprint,
        unavailable=unavailable,
        owners=sorted({t["owner"] for t in tables}),
    )
    records.publish_document(project, ROOT, _name(owner), state)
    if not items:
        _event(log, "skipped", "no_match", count, excluded)
    for item in items:
        _event(
            log,
            "suggested" if item["gap"] else "existing",
            "partial" if unavailable else "checked",
            len(item["chats"]),
            excluded,
        )


def automatic(project: Path, backend: str, log: RunLog) -> None:
    try:
        owner = files.owner_name()
        with acquire_index_lock(project, "candidates:" + owner):
            _discover(project, owner, backend, log)
    except Exception as exc:  # 候補の失敗で自動整備の結果を変えない。本文は出さない。
        _event(log, "refused", str(exc) if isinstance(exc, Invalid) else type(exc).__name__)


def available(project: Path) -> bool:
    """通常会話では候補がある事実だけを伝え、採否はホストが本人に確認する。"""
    try:
        return bool(_load(project, files.owner_name())["pending"]) and not context_proposals.sniff_status(project).get(
            "waiting"
        )
    except (OSError, ValueError, TypeError, KeyError, SessionLockError, database.Refused, records.JournalError):
        return False


def _display(state: dict) -> None:
    click.echo("案件内の調査（本人の発言とは限りません）。カタログ照合のみ、未同期の表は未確認です。")
    click.echo("照合先 " + database.encode(state["owners"]) + f"　読めなかった索引 {int(state['unavailable'])} 件")

    def show(item: dict, prefix: str) -> None:
        click.echo(
            f"{prefix}{text(item['purpose'])}　{len(item['chats'])}会話　{text(item['start'])}〜{text(item['end'])}"
        )
        click.echo("参照候補 " + database.encode(item["tables"]))
        click.echo("不足・未確認 " + text(item["gap"]) if item["gap"] else "既存の表で回答できそうです。")
        click.echo("回答例 " + text(item["example"]))

    for item in state["existing"]:
        show(item, "案内　")
    for number, item in enumerate(state["pending"], 1):
        show(item, f"{number}. ")


def _decide(item: dict, build: Callable[[str], str] | None) -> str:
    if click.confirm("この用途を見送りますか？", default=False):
        result = "declined"
    elif not build:
        return "catalog"
    else:
        edited = text(click.prompt("用途（修正可）", default=item["purpose"]))
        try:
            result = build(edited)
        except approval.ApprovalRefused as exc:
            if exc.reason != "declined":
                raise
            result = "declined"
    return result


def review(project: Path, owner: str, log: RunLog, build: Callable[[str], str] | None) -> str | None:
    """番号の選択だけでは採用しない。公開の確定は手動と同じ確認を通す。"""
    with acquire_index_lock(project, "candidates:" + owner):
        state = _load(project, owner)
        pending = state["pending"]
        if not (pending or state["existing"]) or context_proposals.sniff_status(project).get("waiting"):
            return None
        _display(state)
        if not pending or not approval.stdin_is_tty():
            return "catalog"
        if not build:
            click.echo("構築には doggies doberman index --source 原本 を使います。")
        number = click.prompt("確認する番号（0で保留）", default=0, type=click.IntRange(0, len(pending)))
        if not number:
            return "catalog"
        item = pending[number - 1]
        purpose = text(item["purpose"])
        result = _decide(item, build)
        if result == "catalog":
            return result
        if result == "declined":
            click.echo("この用途を見送りました。")
            state["declined"][purpose] = {"at": _now().isoformat(), "chats": item["chats"]}
        pending.pop(number - 1)
        records.publish_document(project, ROOT, _name(owner), state)
        _event(log, result, "decision", len(item["chats"]))
        return result
