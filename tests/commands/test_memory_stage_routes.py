"""Dog contexts declare project-memory intent without provider tool names."""

from __future__ import annotations

import pytest

from doggies.commands.shepherd.backends import _ShepherdStageContext
from doggies.commands.shepherd.lead import _LeadStageContext
from doggies.commands.shepherd.stages import (
    SHEPHERD_BACKYARD_CHAT,
    SHEPHERD_MEETING_DIAGRAM,
    SHEPHERD_POST_MEETING,
    SHEPHERD_PRE_MEETING,
    SHEPHERD_LEAD,
)
from doggies.domain.shepherd.lead import LeadOptions
from doggies.services.llm.backend.claude import ClaudeBackend


@pytest.mark.parametrize(
    "spec",
    [SHEPHERD_PRE_MEETING, SHEPHERD_BACKYARD_CHAT, SHEPHERD_POST_MEETING],
)
@pytest.mark.parametrize("backend", ["claude", "codex"])
def test_shepherd_discovery_stages_request_read_only_memory(tmp_path, spec, backend):
    context = _ShepherdStageContext(cwd=tmp_path, spec=spec, backend_name=backend)
    assert context.memory_access() == "read"
    assert not any(name.startswith("mcp__project_memory") for name in context.allowed_tools())


def test_unrelated_shepherd_stage_does_not_gain_memory_tool(tmp_path):
    context = _ShepherdStageContext(cwd=tmp_path, spec=SHEPHERD_MEETING_DIAGRAM)
    assert context.memory_access() == "none"


@pytest.mark.parametrize("backend", ["claude", "codex"])
def test_lead_read_only_route(tmp_path, backend):
    lead = _LeadStageContext(cwd=tmp_path, opts=LeadOptions(), spec=SHEPHERD_LEAD, backend_name=backend)
    assert lead.memory_access() == "read"
    assert "Bash" not in lead.allowed_tools()


def test_claude_adapter_grants_memory_only_to_requested_stage(tmp_path):
    read = _LeadStageContext(cwd=tmp_path, opts=LeadOptions(), spec=SHEPHERD_LEAD)
    none = _ShepherdStageContext(cwd=tmp_path, spec=SHEPHERD_MEETING_DIAGRAM)
    read_options = ClaudeBackend(spec=SHEPHERD_LEAD, ctx=read)._build_options()
    none_options = ClaudeBackend(spec=SHEPHERD_MEETING_DIAGRAM, ctx=none)._build_options()
    assert "mcp__project_memory__memory" in read_options.allowed_tools
    assert isinstance(read_options.mcp_servers, dict)
    assert isinstance(none_options.mcp_servers, dict)
    assert "project_memory" in read_options.mcp_servers
    assert "mcp__project_memory__memory" not in none_options.allowed_tools
    assert "project_memory" not in none_options.mcp_servers


def test_a_stage_gets_shared_memory_from_one_place_only(tmp_path):
    """#3682: 宣言（memory_access）で共有の道具を受け取る stage は、自分の道具に memory を持たない。

    自分の道具に memory を持つのは、書き込みに犬独自の決まりがある stage（Doberman）だけで、宣言はしない。
    """
    from doggies.commands.doberman import context_mcp
    from doggies.commands.doberman.stage_context import StageContext
    from doggies.commands.doberman.stages import DOBERMAN_REFRAME
    from doggies.commands.shepherd.correct import _CorrectStageContext
    from doggies.commands.shepherd.minutes_tools import MinutesTarget

    correct = _CorrectStageContext(
        cwd=tmp_path, backend_name="codex", resume_session_id=None, target=MinutesTarget(tmp_path / "m.md")
    )
    assert correct.memory_access() == "write"
    assert "memory" not in correct.external_tool().enabled_tools
    assert all(tool.name != "memory" for tool in correct.custom_tools())

    doberman = StageContext(cwd=tmp_path, spec=DOBERMAN_REFRAME, backend_name="codex", resume_session_id=None)
    assert doberman.memory_access() == "none"
    assert "memory" in context_mcp.TOOL_NAMES
