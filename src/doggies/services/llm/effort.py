"""Host-side helpers for forwarding an execution-scoped LLM effort override."""

from __future__ import annotations

from doggies.domain.common.ports import current_effort_hint


def effort_cli_args() -> list[str]:
    """Render the current override for an explicit child-process handoff."""
    effort = current_effort_hint()
    return ["--effort", effort] if effort is not None else []
