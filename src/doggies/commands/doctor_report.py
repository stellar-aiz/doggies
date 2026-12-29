"""端末内の案件別ログから、本人が確認した技術情報だけを ZIP にする。"""

from __future__ import annotations

import hashlib
import json
import re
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
from doggies.services.project_registry import is_registered
from doggies.services.report_trace import verified_reason, verified_trace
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
        reason = verified_reason(row["payload"].get("reason"))
        if row["event"] == "backend_failure" and reason is not None:
            result["reason"] = reason


def _choices(project: Path) -> dict[str, Path]:
    """選択値は列挙済みの案件内の実行にだけ対応させ、入力をパスに使わない。"""
    return {
        hashlib.sha256(str(run).encode("utf-8", "surrogatepass")).hexdigest(): run
        for dog in _DOGS
        for run in sorted(project_runs(project, dog), reverse=True)
    }


def _options(choices: dict[str, Path]) -> list[dict[str, str]]:
    """端末での選択専用。全実行のログ本文を開かず、RunLog の命名規則から表示する。"""
    options = []
    for key, run in choices.items():
        match = re.fullmatch(
            r"([0-9]{4})([0-9]{2})([0-9]{2})-([0-9]{2})([0-9]{2})([0-9]{2})-([A-Za-z0-9._-]+)", run.name
        )
        if match:
            year, month, day, hour, minute, second, operation = match.groups()
            label = f"{run.parent.name} · {year}-{month}-{day} {hour}:{minute}:{second} · {operation}"
            options.append({"key": key, "label": label})
    return options


def _diagnostics(project: Path, choices: dict[str, Path], selected: Path | None) -> dict[str, Any]:
    """指定した実行を先頭にして各犬3件まで。提供項目は許可した値に限る。"""
    catalog = stages()
    models = {v for spec in catalog.values() for v in (spec.models.claude, spec.models.codex) if v}
    allowed_stages = set(catalog) | {name.partition("-")[2] for name in catalog} | set(_KINDS)
    runs = []
    for dog in _DOGS:
        candidates = [run for run in choices.values() if run.parent.name == dog]
        candidates.sort(key=lambda run: run != selected)
        for run in candidates[:3]:
            if info := _run_info(project, dog, run, allowed_stages, models):
                runs.append(info)
            elif run == selected:
                raise click.ClickException("選択した実行に提供できる情報がありません。選び直してください。")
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


def report(project: Path, confirm: str | None, run: str | None = None) -> None:
    """表示した内容が変わっていない場合だけ ZIP を作成する。"""
    if is_confined() or not is_registered(project):
        raise click.ClickException("登録済みの案件を選び、端末から実行してください。")
    choices = _choices(project)
    if run is not None and run not in choices:
        raise click.ClickException("選択した実行が見つかりません。選び直してください。")
    data = _diagnostics(project, choices, choices[run] if run else None)
    content = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2).encode()
    digest = hashlib.sha256((run or "").encode() + content).hexdigest()
    path = None
    if confirm == digest:
        try:
            path = Path(tempfile.mkdtemp(prefix="doggies-report-")) / "diagnostics.zip"
            with ZipFile(path, "x", compression=ZIP_DEFLATED) as archive:
                archive.writestr("diagnostics.json", content)
        except OSError as exc:
            raise click.ClickException(f"診断情報の ZIP を作成できませんでした（{type(exc).__name__}）。") from exc
    payload = {"diagnostics": data, "digest": digest, "path": str(path) if path else None}
    if not path:
        payload["options"] = _options(choices)
    write_utf8_line(sys.stdout, json.dumps(envelope("report_preview" if not path else "report_created", payload)))
