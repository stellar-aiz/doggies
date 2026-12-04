"""Smoke tests for the cross-dog Protocols and value objects in ``domain/common/ports``.

The Protocols themselves don't run code, but the dataclasses do (frozen +
default factories). These tests ensure:

1. ``TurnMetrics`` / ``TurnResult`` defaults match what ``ShepherdTelemetry``
   consumers expect, so backend adapters don't accidentally change the
   observable summary output.
2. The protocol classes are ``runtime_checkable`` so the factory can do
   ``isinstance(x, PermissionPolicy)`` if a future Codex backend wants to
   accept arbitrary policy duck-types.
"""

from __future__ import annotations

from doggies.domain.common.permissions import NoBashPolicy
from doggies.domain.common.ports import (
    PermissionPolicy,
    StageBackend,
    StageContext,
    ToolResult,
    ToolUse,
    TurnMetrics,
    TurnResult,
)


class TestTurnMetricsDefaults:
    def test_zero_initialised(self):
        m = TurnMetrics()
        assert m.duration_ms == 0
        assert m.input_tokens == 0
        assert m.output_tokens == 0
        # Field name matches legacy ``services.claude.PostMeetingMetrics`` so
        # display / telemetry callers keep working unchanged.
        assert m.total_cost_usd == 0.0

    def test_post_meeting_metrics_alias_resolves_to_turn_metrics(self):
        """Backward-compat alias for code still importing the legacy name."""
        from doggies.domain.common.ports import PostMeetingMetrics

        assert PostMeetingMetrics is TurnMetrics


class TestTurnResultDefaults:
    def test_empty_result(self):
        r = TurnResult(text="", session_id="")
        assert r.text == ""
        assert r.session_id == ""
        assert isinstance(r.metrics, TurnMetrics)
        assert r.tool_uses == ()
        assert r.tool_results == ()

    def test_with_tool_activity(self):
        uses = (ToolUse(tool_call_id="t1", native_tool_call_id="tu_x", name="Bash", input_hint="ls"),)
        results = (ToolResult(tool_call_id="t1", is_error=False, content_preview="..."),)
        r = TurnResult(text="done", session_id="s1", tool_uses=uses, tool_results=results)
        assert r.tool_uses == uses
        assert r.tool_results == results


class TestProtocolsAreRuntimeCheckable:
    def test_permission_policy_isinstance(self):
        assert isinstance(NoBashPolicy(), PermissionPolicy)

    def test_stage_context_isinstance_negative(self):
        """Plain object is not a StageContext; runtime_checkable enforces
        attribute presence."""
        assert not isinstance(object(), StageContext)

    def test_stage_backend_isinstance_negative(self):
        assert not isinstance(object(), StageBackend)
