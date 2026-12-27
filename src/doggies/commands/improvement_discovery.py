"""案件内での探索。モデルは根拠番号と仮説だけを返し、提供文の作成権限を持たない。"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Iterator
from datetime import date
from itertools import groupby
from pathlib import Path
from uuid import uuid4

import click
import jsonschema

from doggies.commands import chat_stages, conversation_history, pinned_files
from doggies.commands.structured_chat import StructuredChatContext
from doggies.domain.common.telemetry import record_turn_metrics
from doggies.services import confinement
from doggies.services.llm.factory import resolve
from doggies.services.runlog import RunLog

ROOT = Path(".doggies/improvements")
LABELS = {
    "target": "対象機能",
    "observation": "観測事実",
    "hypothesis": "原因の仮説",
    "expectation": "期待動作",
    "proposal": "改善案",
}
ITEM = {
    "type": "object",
    "properties": {
        **{name: {"type": "string", "minLength": 1, "maxLength": 300} for name in LABELS},
        "turns": {"type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 1},
    },
    "required": [*LABELS, "turns"],
    "additionalProperties": False,
}
SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": ITEM, "maxItems": 12}},
    "required": ["items"],
    "additionalProperties": False,
}
_LIMIT = 24000


class DiscoveryError(ValueError):
    """会話を記録せず、診断可能な拒否理由だけを残す。"""


def batches(project: Path, start: date, end: date) -> Iterator[tuple[str, str, list[dict]]]:
    turns = conversation_history.period_turns(project, start, end)
    for (dog, key), group in groupby(turns, key=lambda t: t[:2]):
        rows = []
        length = 0
        for _, _, row in group:
            if row["outcome"] != "completed":
                continue
            size = len(row["prompt"]) + len(row["reply"])
            if size > _LIMIT:
                raise DiscoveryError("turn_too_long")
            if rows and (length + size > _LIMIT or len(rows) >= 60):
                yield dog, key, rows
                rows = []
                length = 0
            rows.append(row)
            length += size
        if rows:
            yield dog, key, rows


def digest(rows: list[dict]) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def validate(item: dict, rows: list[dict]) -> None:
    jsonschema.validate(item, ITEM)
    ids = item["turns"]
    if len(ids) != len(set(ids)) or any(type(i) is not int or i > len(rows) for i in ids):
        raise DiscoveryError("invalid_reference")
    if any(not item[k].strip() for k in LABELS):
        raise DiscoveryError("empty_field")


async def analyze(project: Path, backend: str, rows: list[dict], log: RunLog) -> list[dict]:
    spec = chat_stages.CHAT_DISCOVER
    ctx = StructuredChatContext(cwd=project, spec=spec, schema=SCHEMA)
    data = [{"turn": i, "prompt": r["prompt"], "reply": r["reply"]} for i, r in enumerate(rows, 1)]
    async with asyncio.timeout(180):
        async with resolve(spec, ctx=ctx, backend_name=backend) as be:
            result = await be.turn("分析する会話の記録です。\n" + json.dumps(data, ensure_ascii=False))
    record_turn_metrics(log, stage="discover", metrics=result.metrics)
    response = result.structured_output
    jsonschema.validate(response, SCHEMA)
    assert isinstance(response, dict)
    return response["items"]


async def collect(project: Path, start: date, end: date, backend: str, log: RunLog) -> dict:
    candidates = []
    total = 0
    for index, (dog, key, rows) in enumerate(batches(project, start, end)):
        total += len(rows)
        log.event_sync("discovery_batch", stage="discover", batch=index, turns=len(rows))
        for item in await analyze(project, backend, rows, log):
            validate(item, rows)
            candidates.append(
                {
                    "dog": dog,
                    "chat": key,
                    "batch": index,
                    "digest": digest(rows),
                    "references": [rows[i - 1]["run_id"] for i in item["turns"]],
                    "item": item,
                }
            )
    return {"from": str(start), "to": str(end), "turns": total, "candidates": candidates}


def discover(project: Path, start: date, end: date, backend: str) -> None:
    if start > end:
        raise click.UsageError("終了日は開始日以降を指定してください。")
    argv = [
        "improvements",
        "--discover",
        "--dir",
        confinement.PROJECT_PLACEHOLDER,
        "--from",
        str(start),
        "--to",
        str(end),
        "--backend",
        backend,
    ]
    rc = confinement.reexec_confined(argv, project_dir=project, backend_name=backend)
    if rc is not None:
        raise click.exceptions.Exit(rc)
    with RunLog(project, dog="improvements", run_kind="discover") as log:
        try:
            data = asyncio.run(collect(project, start, end, backend, log))
            run = uuid4().hex
            pinned_files.publish_document(project, ROOT / run, "discovery.json", data, exclusive=True)
        except Exception as exc:  # noqa: BLE001 — 接続先や構造検査の例外本文に会話が含まれ得る
            reason = str(exc) if isinstance(exc, DiscoveryError) else type(exc).__name__
            log.event_sync("discovery_failed", level="error", reason=reason, errno=getattr(exc, "errno", None))
            raise click.ClickException(
                f"改善要件の探索に失敗しました（{reason}）。履歴、接続先と診断記録を確認してください。"
            ) from None
        count = len(data["candidates"])
        log.event_sync("discovery_completed", turns=data["turns"], candidates=count, run=run)
        click.echo(f"完了発言 {data['turns']} 件、案件内の候補 {count} 件。外部提供用のファイルは作成していません。")
        click.echo(f"案件内の記録　{ROOT / run / 'discovery.json'}")
        if count:
            click.echo(
                f"確認するには doggies improvements-review --dir 案件 --run {run} --candidate 1 （候補番号は1から）"
            )
