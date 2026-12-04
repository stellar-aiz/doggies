"""Tests for the cross-dog cost/token telemetry helpers (#855).

``metrics_payload`` + ``record_turn_metrics`` were promoted from shepherd to
``domain/common`` so commands emit the same ``turn_metrics`` shape.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from doggies.domain.common.ports import TurnMetrics
from doggies.domain.common.telemetry import metrics_payload, record_turn_metrics
from doggies.services.runlog import RunLog


def _events(runlog: RunLog) -> list[dict]:
    return [json.loads(ln) for ln in runlog.events_path.read_text().splitlines() if ln.strip()]


def test_metrics_payload_none_returns_empty() -> None:
    assert metrics_payload(None) == {}


def test_metrics_payload_maps_fields() -> None:
    m = TurnMetrics(
        total_cost_usd=1.5,
        input_tokens=10,
        output_tokens=20,
        cache_creation_tokens=30,
        cache_read_tokens=40,
        duration_api_ms=50,
        duration_ms=60,
        num_turns=6,
    )
    payload = metrics_payload(m)
    assert payload == {
        "cost_usd": 1.5,
        "input_tokens": 10,
        "output_tokens": 20,
        "cache_creation_tokens": 30,
        "cache_read_tokens": 40,
        "duration_api_ms": 50,
        "duration_ms": 60,
        "num_turns": 6,
    }


def test_metrics_payload_omits_unreported_values() -> None:
    """provider が返さない値（None）は 0 と書かず項目ごと出さない（#2710）。"""
    m = TurnMetrics(total_cost_usd=None, num_turns=None, duration_api_ms=None, duration_ms=1200, input_tokens=10)
    payload = metrics_payload(m)
    assert "cost_usd" not in payload
    assert "num_turns" not in payload
    assert "duration_api_ms" not in payload
    assert payload["duration_ms"] == 1200
    assert payload["input_tokens"] == 10


def test_metrics_payload_skips_non_numeric() -> None:
    # MagicMock placeholder fields must be dropped, not serialised.
    m = MagicMock()
    m.total_cost_usd = 2.0
    m.input_tokens = MagicMock()  # non-numeric → skipped
    payload = metrics_payload(m)
    assert payload["cost_usd"] == 2.0
    assert "input_tokens" not in payload


def test_record_turn_metrics_writes_event(tmp_path: Path) -> None:
    runlog = RunLog(cwd=tmp_path, dog="husky", run_kind="chat")
    runlog.__enter__()
    try:
        record_turn_metrics(
            runlog,
            stage="sniff",
            metrics=TurnMetrics(total_cost_usd=0.42, input_tokens=5, output_tokens=7, num_turns=3),
        )
    finally:
        runlog.__exit__(None, None, None)

    events = [e for e in _events(runlog) if e.get("event") == "turn_metrics"]
    assert len(events) == 1
    ev = events[0]
    assert ev["stage"] == "sniff"
    assert ev["payload"]["cost_usd"] == 0.42
    assert ev["payload"]["input_tokens"] == 5
    assert ev["payload"]["output_tokens"] == 7
    assert ev["payload"]["num_turns"] == 3
    summary = json.loads(runlog.summary_path.read_text(encoding="utf-8"))
    assert summary["turn_count"] == 1
    assert summary["total_cost_usd"] == 0.42
    assert summary["total_input_tokens"] == 5
    assert summary["total_output_tokens"] == 7


def test_record_turn_metrics_none_runlog_is_noop() -> None:
    # Must not raise when called outside any ``with RunLog(...)`` block.
    record_turn_metrics(None, stage="sniff", metrics=TurnMetrics(total_cost_usd=1.0))


def test_record_turn_metrics_does_not_sum_unreported_cost(tmp_path: Path) -> None:
    """Codex のターン（費用なし）が混ざっても集計は落ちず、費用 0 を足さない（#2710 AC-4）。"""
    runlog = RunLog(cwd=tmp_path, dog="husky", run_kind="chat")
    runlog.__enter__()
    try:
        record_turn_metrics(runlog, stage="chat", metrics=TurnMetrics(total_cost_usd=0.42, input_tokens=5))
        record_turn_metrics(
            runlog,
            stage="chat",
            metrics=TurnMetrics(total_cost_usd=None, num_turns=None, duration_api_ms=None, input_tokens=7),
        )
    finally:
        runlog.__exit__(None, None, None)

    summary = json.loads(runlog.summary_path.read_text(encoding="utf-8"))
    assert summary["turn_count"] == 2
    assert summary["total_cost_usd"] == 0.42
    assert summary["total_input_tokens"] == 12
    codex_event = [e for e in _events(runlog) if e.get("event") == "turn_metrics"][1]
    assert "cost_usd" not in codex_event["payload"]
