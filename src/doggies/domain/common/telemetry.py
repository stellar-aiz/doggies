"""Cross-dog cost/token telemetry helpers.

Promoted from ``domain/shepherd/telemetry.py`` per the RunLog ADR
(``docs/history/20260422_runlog-unified-logging.md``), which designates
cost as a **all-dog common primitive**, not a shepherd-local concern. shepherd's
``ShepherdTelemetry`` keeps its in-memory aggregation + ``summary.json`` flush;
this module owns the canonical ``TurnMetrics`` → event-payload shaping and the
single-turn ``turn_metrics`` emission so that any command can
record the same shape without reaching into shepherd's module (CLAUDE.md per-dog
scoping forbids that).

The shepherd telemetry docstring previously noted "if a third dog ever needs the
same shape, the sharing decision belongs in a separate refactor." The shared module is
that second consumer; this is that refactor.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from doggies.domain.common.ports import TurnMetrics
    from doggies.services.runlog import RunLog


# Event payload keys used to aggregate token/cost totals (shepherd's _summary()
# reads this to build ``total_*`` fields). Public (no leading underscore) on
# purpose — it is a cross-module shared contract consumed by shepherd, so the
# name must not claim module-privacy. Single source of truth so shepherd and
# consumers never drift on the wire shape.
COST_SUM_KEYS = (
    "cost_usd",
    "input_tokens",
    "output_tokens",
    "cache_creation_tokens",
    "cache_read_tokens",
    "duration_api_ms",
)


def metrics_payload(metrics: "TurnMetrics | None") -> dict[str, Any]:
    """Return the metrics dict to merge into a telemetry event payload.

    Returns empty dict when metrics is None, and skips any field that isn't
    a real number. The skip rule lets tests hand back ``MagicMock()`` as a
    placeholder without polluting the telemetry summary with non-numeric
    values that would blow up formatting downstream.
    """
    if metrics is None:
        return {}
    mapping = {
        "cost_usd": getattr(metrics, "total_cost_usd", 0),
        "input_tokens": getattr(metrics, "input_tokens", 0),
        "output_tokens": getattr(metrics, "output_tokens", 0),
        "cache_creation_tokens": getattr(metrics, "cache_creation_tokens", 0),
        "cache_read_tokens": getattr(metrics, "cache_read_tokens", 0),
        "duration_api_ms": getattr(metrics, "duration_api_ms", 0),
        "duration_ms": getattr(metrics, "duration_ms", 0),
        "num_turns": getattr(metrics, "num_turns", 0),
    }
    return {k: v for k, v in mapping.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}


def record_turn_metrics(runlog: "RunLog | None", *, stage: str, metrics: "TurnMetrics | None") -> None:
    """Emit one ``turn_metrics`` event for one LLM turn into ``runlog``.

    No-op when ``runlog`` is None — callers pass ``current_runlog()`` and want
    a graceful skip outside any ``with RunLog(...)`` block. This is the minimal
    recording primitive: dogs that need per-turn cost in ``events.jsonl`` (but
    not shepherd's in-memory aggregation) wire this at their gateway choke point.
    """
    if runlog is None:
        return
    payload = metrics_payload(metrics)
    runlog.event_sync("turn_metrics", stage=stage, **payload)
    increments: dict[str, int | float] = {"turn_count": 1}
    for key in COST_SUM_KEYS:
        value = payload.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            increments[f"total_{key}"] = value
    runlog.increment_summary(**increments)
