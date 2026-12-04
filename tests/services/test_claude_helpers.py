"""Characterization tests for claude.py helper functions.

Tests pure functions:
- _render_note: meeting note → prompt text (moved to pre_check.py)
- _extract_json_block: markdown fence removal
- _record_tool_activity: tool_use / tool_result → events.jsonl
"""

from __future__ import annotations


from doggies.services.claude import (
    ListenResult,
    PostMeetingMetrics,
    _extract_json_block,
)


# ============================================================================
# _extract_json_block — markdown fence removal
# ============================================================================


class TestExtractJsonBlockHelpers:
    """JSON extraction for LLM output parsing."""

    def test_strips_json_fences(self):
        text = '```json\n{"key": "value"}\n```'
        assert _extract_json_block(text) == '{"key": "value"}'

    def test_strips_plain_fences(self):
        text = '```\n{"key": "value"}\n```'
        assert _extract_json_block(text) == '{"key": "value"}'

    def test_no_fences_passes_through(self):
        text = '{"key": "value"}'
        assert _extract_json_block(text) == '{"key": "value"}'

    def test_handles_surrounding_whitespace(self):
        text = '  ```json\n{"key": "value"}\n```  '
        assert _extract_json_block(text) == '{"key": "value"}'


class TestPostMeetingMetrics:
    """PostMeetingMetrics dataclass defaults and construction."""

    def test_defaults_are_zero(self):
        m = PostMeetingMetrics()
        assert m.duration_ms == 0
        assert m.duration_api_ms == 0
        assert m.num_turns == 0
        assert m.total_cost_usd == 0.0

    def test_construction_with_values(self):
        m = PostMeetingMetrics(
            duration_ms=5000,
            duration_api_ms=3000,
            num_turns=12,
            total_cost_usd=0.15,
        )
        assert m.duration_ms == 5000
        assert m.num_turns == 12


# ============================================================================
# ListenResult (shared SDK 型) — metrics の任意性
# ============================================================================


class TestListenResultMetrics:
    """``ListenResult`` (alias for ``TurnResult``) metrics behaviour.

    ``TurnResult`` is frozen and always populates ``metrics`` via
    ``default_factory=TurnMetrics``, so the metrics field is never ``None``.
    Callers that need to check for the zero-metrics default can compare
    against ``TurnMetrics()``.
    """

    def test_metrics_default_is_zero_metrics(self):
        r = ListenResult(session_id="s", text="ok")
        assert r.metrics == PostMeetingMetrics()
        assert r.metrics.total_cost_usd == 0.0

    def test_metrics_can_be_set(self):
        m = PostMeetingMetrics(duration_ms=1000)
        r = ListenResult(session_id="s", text="ok", metrics=m)
        assert r.metrics is not None
        assert r.metrics.duration_ms == 1000

    def test_result_property_mirrors_text(self):
        """``.result`` is a backward-compat alias for ``.text``."""
        r = ListenResult(session_id="s", text="hello")
        assert r.result == "hello"


# ``_record_tool_activity`` now lives inside
# ``services/llm/backend/claude.ClaudeBackend._record_message_blocks``.
# The tool_use / tool_result → events.jsonl contract is exercised by
# integration tests that drive ClaudeBackend end-to-end against a fake
# SDK client.
