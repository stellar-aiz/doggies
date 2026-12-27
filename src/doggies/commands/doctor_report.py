"""端末内の案件別ログから、本人が確認した技術情報だけを ZIP にする。"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from datetime import datetime
from importlib.util import find_spec
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

import click

from doggies import __version__
from doggies.commands.jsonl_wire import write_utf8_line
from doggies.commands.models.list import stages
from doggies.paths import is_link
from doggies.services.confinement import is_confined
from doggies.services.jsonl_envelope import envelope
from doggies.services.llm.backend import BACKEND_REASONS
from doggies.services.project_registry import is_registered
from doggies.services.report_trace import verified_trace
from doggies.services.runlog_reader import project_runs, read_run_file

_DOGS = ("shepherd", "husky", "doberman", "yorkie")
_KINDS = (
    "doctor",
    "listen",
    "listen-worker",
    "chat",
    "chat-interactive",
    "correct",
    "lead",
    "patrol",
    "sniff",
    "post-meeting-minutes",
    "regenerate-minutes",
    "markdown-to-pdf",
    "consulting-slides",
)
_ERRORS = (
    "ValueError",
    "TypeError",
    "RuntimeError",
    "TimeoutError",
    "ConnectionError",
    "OSError",
    "PermissionError",
    "FileNotFoundError",
    "SystemExit",
    "BackendFailure",
    "CancelledError",
)
_STATUSES = ("completed", "failed", "running", "interrupted")


def _duration(summary: dict) -> int | None:
    try:
        start, end = (datetime.fromisoformat(summary[key]) for key in ("started_at", "ended_at"))
        seconds = int((end - start).total_seconds())
        return seconds if 0 <= seconds <= 31 * 86400 else None
    except (KeyError, ValueError, TypeError, OverflowError):
        return None


def _events(run: Path) -> list[dict]:
    """長い録音でも全件を展開せず、末尾の 1 MiB だけから処理段階を探す。"""
    path = run / "events.jsonl"
    if is_link(path) or not path.is_file():
        return []
    rows = []
    with path.open("rb") as stream:
        offset = max(0, stream.seek(0, 2) - 1024 * 1024)
        stream.seek(offset)
        if offset:
            stream.readline()
        for line in stream:
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(row, dict) or not isinstance(row.get("payload"), dict):
                continue
            if row.get("event") in (
                "llm_backend_resolved",
                "model_resolved",
                "backend_failure",
                "run_failed",
                "turn_metrics",
            ):
                rows.append(row)
    return rows


def _run_info(project: Path, dog: str, run: Path, allowed_stages: set[str], models: set[str]) -> dict[str, Any]:
    try:
        raw = read_run_file(project, dog, run / "summary.json")
        summary = json.loads(raw)
    except (ValueError, OSError, RecursionError):
        summary = {}
    if not isinstance(summary, dict):
        summary = {}
    result: dict[str, Any] = {"dog": dog}
    for key, choices in (("run_kind", _KINDS), ("status", _STATUSES), ("error_type", _ERRORS)):
        if summary.get(key) in choices:
            result[key] = summary[key]
    if (seconds := _duration(summary)) is not None:
        result["duration_seconds"] = seconds
    if frames := verified_trace(summary.get("trace_frames")):
        result["trace_frames"] = frames
    _include_events(result, run, allowed_stages, models)
    return result if len(result) > 1 else {}


def _include_events(result: dict, run: Path, allowed_stages: set[str], models: set[str]) -> None:
    try:
        rows = _events(run)
    except OSError:
        return
    for row in rows:
        stage = row.get("stage")
        if isinstance(stage, str) and stage in allowed_stages:
            result["stage"] = stage
        model = row["payload"].get("model")
        if (
            row.get("event") in ("llm_backend_resolved", "model_resolved")
            and isinstance(model, str)
            and model in models
        ):
            result["model"] = model
        error = row["payload"].get("error_type")
        if row.get("event") in ("backend_failure", "run_failed") and error in _ERRORS:
            result["error_type"] = error
        reason = row["payload"].get("reason")
        if row["event"] == "backend_failure" and isinstance(reason, str) and reason in BACKEND_REASONS:
            result["reason"] = reason


def diagnostics(project: Path) -> dict[str, Any]:
    """固定項目と各犬の直近 3 回だけ。利用者の設定名やモデルの自由入力値は許可しない。"""
    catalog = stages()
    models = {v for spec in catalog.values() for v in (spec.models.claude, spec.models.codex) if v}
    allowed_stages = set(catalog) | {name.partition("-")[2] for name in catalog} | set(_KINDS)
    runs = []
    for dog in _DOGS:
        for run in sorted(project_runs(project, dog), reverse=True)[:3]:
            if info := _run_info(project, dog, run, allowed_stages, models):
                runs.append(info)
    return {
        "version": __version__,
        "os": sys.platform,
        "python": ".".join(map(str, sys.version_info[:3])),
        "dependencies": {
            name: find_spec(name) is not None
            for name in ("sounddevice", "onnxruntime", "claude_agent_sdk", "openai_codex")
        },
        "runs": runs,
    }


def report(project: Path, confirm: str | None) -> None:
    """表示した内容が変わっていない場合だけ ZIP を作成する。"""
    if is_confined() or not is_registered(project):
        raise click.ClickException("登録済みの案件を選び、端末から実行してください。")
    data = diagnostics(project)
    content = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2).encode()
    digest = hashlib.sha256(content).hexdigest()
    path = None
    if confirm == digest:
        try:
            path = Path(tempfile.mkdtemp(prefix="doggies-report-")) / "diagnostics.zip"
            with ZipFile(path, "x", compression=ZIP_DEFLATED) as archive:
                archive.writestr("diagnostics.json", content)
        except OSError as exc:
            raise click.ClickException(f"診断情報の ZIP を作成できませんでした（{type(exc).__name__}）。") from exc
    payload = {"diagnostics": data, "digest": digest, "path": str(path) if path else None}
    write_utf8_line(sys.stdout, json.dumps(envelope("report_preview" if not path else "report_created", payload)))
