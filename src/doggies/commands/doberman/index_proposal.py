"""個人索引の資料を上限内で読み、ツールなしの子に1回だけ根拠の位置を聞く。"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from dataclasses import asdict
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

from doggies.commands.doberman import stages, tagging
from doggies.commands.index import database, files
from doggies.domain.common.ports import TurnMetrics, TurnResult
from doggies.domain.common.telemetry import record_turn_metrics
from doggies.domain.doberman.personal_index import Invalid, SCHEMA, text
from doggies.services import confinement
from doggies.services.llm.factory import resolve
from doggies.services.runlog import RunLog

MAX_SOURCE = 8 * 1024 * 1024
MAX_INPUT = 180_000
MAX_TOKENS = 100_000
_STAGE = stages.DOBERMAN_INDEX


def _cells(data: bytes) -> dict[str, str]:
    from openpyxl import load_workbook

    with ZipFile(BytesIO(data)) as archive:
        if sum(info.file_size for info in archive.infolist()) > 4 * MAX_SOURCE:
            raise Invalid("input_limit")
    book = load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
    cells = {}
    remaining = MAX_INPUT
    try:
        for sheet in book.worksheets:
            if (sheet.max_row or 0) > 10000 or (sheet.max_column or 0) > 256:
                raise Invalid("input_limit")
            # 作成アプリの自己申告より実際のセルが多い場合も切り捨てない。
            sheet.reset_dimensions()
            for row in sheet.iter_rows():
                remaining -= max(1, len(row))
                if remaining < 0:
                    raise Invalid("input_limit")
                for cell in row:
                    if cell.value is not None:
                        value = str(cell.value)
                        remaining -= len(value.encode())
                        cells[f"{sheet.title}!{cell.coordinate}"] = value
    finally:
        book.close()
    return cells


def _positions(path: str, data: bytes) -> dict[str, str]:
    try:
        if path.lower().endswith(".xlsx"):
            return _cells(data)
        if path.lower().endswith((".md", ".txt", ".csv")):
            if len(data) > MAX_INPUT:
                raise Invalid("input_limit")
            return {f"L{i}": line for i, line in enumerate(data.decode("utf-8-sig").splitlines(), 1) if line.strip()}
    except Invalid:
        raise
    except Exception as exc:
        raise Invalid("invalid_source") from exc
    raise Invalid("unsupported_source")


def collect(project: Path, paths: tuple[str, ...]) -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    if not paths or len(paths) > 32 or len(set(paths)) != len(paths):
        raise Invalid("invalid_sources")
    remaining = MAX_SOURCE
    budget = MAX_INPUT
    sources, digests = {}, {}
    for path in paths:
        data = files.read_source(project, text(path), remaining)
        remaining -= len(data)
        positions = _positions(path, data)
        budget -= len(database.encode(positions).encode())
        if budget < 0:
            raise Invalid("input_limit")
        sources[path] = positions
        digests[path] = sha256(data).hexdigest()
    return sources, digests


async def _ask(project: Path, backend: str, prompt: str) -> TurnResult:
    ctx = tagging.TagContext(
        schema=SCHEMA,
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
