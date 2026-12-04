"""Shepherd-specific decision-data aggregation layer on top of ``RunLog``.

Accumulates per-LLM-turn metrics for one shepherd run and flushes them into
the RunLog's ``summary.json``.

- Each ``record_turn(stage, metrics)`` appends one ``turn_metrics`` event to
  the RunLog's ``events.jsonl`` and keeps an in-memory copy so ``_summary()``
  can compute aggregates without re-reading the file.
- ``flush()`` writes ``turn_count`` + ``total_*`` (cost / tokens / api_ms)
  into the RunLog's ``summary.json``.

``COST_SUM_KEYS`` and ``metrics_payload`` now live in
``domain/common/telemetry.py`` — multiple commands consume the
same shape (#855), so per the original "sharing belongs in a separate refactor"
note they were promoted to the cross-dog common layer. This module keeps the
shepherd-specific aggregation (``_summary`` / ``flush`` into ``summary.json``).

## cost_usd の per-turn delta 変換 (#865)

Claude SDK の ``message.total_cost_usd`` は ClaudeBackend セッション内の**累計値**。
``pre_meeting`` と ``listen`` は同一の persistent backend を共有するため、listen ターン N
の cumulative には pre_meeting コストも含まれる。``post_meeting_minutes`` は
独立した one-shot backend で動く。

``record_turn()`` は ``_prev_cumulative`` を使ってターンごとのデルタに変換し、
``cost_usd`` として events.jsonl に書く（cumulative ではなく per-turn コストを記録）。
``new_session=True`` を渡すと ``_prev_cumulative`` をリセットし、新セッション開始を明示できる
（post_meeting_* の one-shot backend 呼び出し元が指定する）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from doggies.domain.common.telemetry import COST_SUM_KEYS, metrics_payload
from doggies.services.runlog import RunLog

if TYPE_CHECKING:
    from doggies.domain.common.ports import TurnMetrics


@dataclass
class ShepherdTelemetry:
    """Collect per-turn LLM metrics for one shepherd run and flush totals to RunLog.

    Wired into ``_CliAgentGateway`` so every ``pre_meeting`` / ``listen`` /
    ``post_meeting`` call records its ``PostMeetingMetrics`` here. At end of
    run (in ``commands/shepherd/{listen,once}.py``) ``flush()`` merges the
    totals into ``summary.json``.
    """

    runlog: RunLog
    events: list[dict] = field(default_factory=list)
    started_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    _prev_cumulative: float = field(default=0.0, init=False, repr=False)

    def record_turn(self, stage: str, metrics: "TurnMetrics | None", *, new_session: bool = False) -> None:
        """Record one LLM turn's metrics as a per-turn delta. Safe to call with ``metrics=None``.

        ``new_session=True`` signals that the underlying ClaudeBackend session was reset
        (e.g. post_meeting_minutes opens a fresh one-shot backend), so ``_prev_cumulative``
        is cleared before computing the delta.
        """
        if new_session:
            self._prev_cumulative = 0.0
        raw = metrics_payload(metrics)
        payload = raw
        if "cost_usd" in raw:
            cumulative = raw["cost_usd"]
            payload = {**raw, "cost_usd": cumulative - self._prev_cumulative}
            self._prev_cumulative = cumulative
        event = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "stage": stage,
            **payload,
        }
        self.events.append(event)
        self.runlog.event_sync("turn_metrics", stage=stage, **payload)

    def _summary(self) -> dict[str, Any]:
        totals = {f"total_{k}": 0 for k in COST_SUM_KEYS}
        stage_cost: dict[str, float] = {}
        unreported_turns = 0
        for e in self.events:
            if "cost_usd" not in e:
                unreported_turns += 1
            for k in COST_SUM_KEYS:
                v = e.get(k)
                if v:
                    totals[f"total_{k}"] += v
            cost = e.get("cost_usd") or 0.0
            if cost:
                s = e["stage"]
                stage_cost[s] = stage_cost.get(s, 0.0) + cost
        if self.events and unreported_turns == len(self.events):
            totals.pop("total_cost_usd")
        return {
            "turn_count": len(self.events),
            "shepherd_started_at": self.started_at,
            **totals,
            **({"stage_cost_usd": stage_cost} if stage_cost else {}),
            **({"cost_unreported_turns": unreported_turns} if unreported_turns else {}),
        }

    def cost_summary_line(self) -> str:
        """One-line human-readable cost/token summary for console output."""
        s = self._summary()
        cost = s.get("total_cost_usd", 0.0)
        in_tok = s.get("total_input_tokens", 0)
        out_tok = s.get("total_output_tokens", 0)
        api_s = s.get("total_duration_api_ms", 0) / 1000
        return f"cost: ${cost:.3f} / in: {in_tok:,} / out: {out_tok:,} / turns: {s['turn_count']} / api: {api_s:.1f}s"

    def flush(self, **extra: Any) -> None:
        """Merge shepherd aggregates + ``extra`` into the RunLog ``summary.json``."""
        self.runlog.write_summary(**self._summary(), **extra)
