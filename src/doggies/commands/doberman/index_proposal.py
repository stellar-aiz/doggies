"""個人索引の資料を上限内で読み、ツールなしの子に候補探索または構造と行の提案を依頼する。"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from doggies.commands.doberman import stages, tagging
from doggies.commands.index import database, files
from doggies.domain.common.index_evidence import MAX_INPUT, MAX_SOURCE, positions
from doggies.domain.common.ports import TurnMetrics, TurnResult
from doggies.domain.common.telemetry import record_turn_metrics
from doggies.domain.doberman.personal_index import CANDIDATE_SCHEMA, Invalid, SCHEMA, text
from doggies.services import confinement
from doggies.services.llm.factory import resolve
from doggies.services.runlog import RunLog

MAX_TOKENS = 100_000
_STAGE = stages.DOBERMAN_INDEX


def collect(project: Path, paths: tuple[str, ...]) -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    if not paths or len(paths) > 32 or len(set(paths)) != len(paths):
        raise Invalid("invalid_sources")
    remaining = MAX_SOURCE
    budget = MAX_INPUT
    sources, digests = {}, {}
    for path in paths:
        data = files.read_source(project, text(path), remaining)
        remaining -= len(data)
        values = positions(path, data)
        budget -= len(database.encode(values).encode())
        if budget < 0:
            raise Invalid("input_limit")
        sources[path] = values
        digests[path] = sha256(data).hexdigest()
    return sources, digests


async def _ask(project: Path, backend: str, prompt: str) -> TurnResult:
    ctx = tagging.TagContext(
        schema=CANDIDATE_SCHEMA if "候補探索" in json.loads(prompt) else SCHEMA,
        cwd=project,
        spec=_STAGE,
        backend_name=backend,
        resume_session_id=None,
        without_execution_environment=True,
    )
    async with resolve(_STAGE, ctx=ctx, backend_name=backend) as be:
        return await be.turn(prompt)


def child(project: Path, backend: str) -> None:
    """セッションの一時領域だけで受け渡す。原文や応答を引数・標準エラー・案件ログへ出さない。"""
    if not confinement.is_confined():
        raise Invalid("not_confined")
    folder = Path(os.environ["TMP"])
    try:
        with (folder / "index-input.json").open("rb") as stream:
            prompt = stream.read(MAX_INPUT + 1)
        if len(prompt) > MAX_INPUT:
            raise Invalid("input_limit")
        turn = asyncio.run(tagging.call(_ask(project, backend, prompt.decode())))
        result = {"metrics": asdict(turn.metrics), "proposal": tagging.structured(turn)}
        if len(database.encode(result).encode()) > database.MAX_BYTES:
            result = {"reason": "ai_limit"}
    except Invalid as exc:
        result = {"reason": str(exc)}
    except tagging.Failed as exc:
        result = {"reason": exc.reason}
    except Exception:
        result = {"reason": "call_failed"}
    with (folder / "index-output.json").open("xb") as out:
        out.write(database.encode(result).encode())


def propose(project: Path, backend: str, prompt: bytes, log: RunLog) -> dict:
    if len(prompt) + len(_STAGE.system_prompt.encode()) > MAX_INPUT:
        raise Invalid("input_limit")
    key = uuid4().hex
    folder = confinement.conversation_session_tmp(key)
    if folder is None or folder.is_symlink():
        raise Invalid("no_session_tmp")
    try:
        with (folder / "index-input.json").open("xb") as stream:
            stream.write(prompt)
        rc = confinement.reexec_confined(
            ["doberman", "index", "--worker", "--backend", backend],
            project_dir=project,
            backend_name=backend,
            conversation_id=key,
        )
        if rc != 0:
            raise Invalid("child_exit")
        raw = files.read_source(folder, "index-output.json", database.MAX_BYTES)
        response = json.loads(raw)
    finally:
        # 一回限りのランダムな識別子。会話再開には使わない。
        shutil.rmtree(folder)
    if not isinstance(response, dict):
        raise Invalid("invalid_proposal")
    if "reason" in response:
        reason = response["reason"]
        if reason in ("input_limit", "ai_limit", "timeout", "provider_limit", "provider_rate_limited"):
            raise Invalid(reason)
        raise Invalid("call_failed")
    if not isinstance(response.get("metrics"), dict) or "proposal" not in response:
        raise Invalid("invalid_proposal")
    metrics = TurnMetrics(**response["metrics"])
    record_turn_metrics(log, stage="index", metrics=metrics)
    used = metrics.input_tokens + metrics.output_tokens + metrics.cache_creation_tokens + metrics.cache_read_tokens
    if used > MAX_TOKENS:
        raise Invalid("ai_limit")
    return response["proposal"]
