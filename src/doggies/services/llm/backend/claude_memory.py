"""Claude SDK transport for the provider-neutral project memory service.

Codex gets the same tool from a scoped stdio MCP server (``commands/tool/memory_mcp``).
Description, input schema, storage and version checks remain shared.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool

from doggies.services.project_memory import ProjectMemory, tool_schema, usage

MEMORY_SERVER = "project_memory"
MEMORY_TOOLS = ("mcp__project_memory__memory",)


def build_memory_server(project: Path, *, writable: bool = False) -> Any:
    """Bind project and write capability outside model-controlled arguments."""
    memory = ProjectMemory(project, writable=writable)

    @tool("memory", usage(writable=writable), tool_schema(writable=writable))
    async def memory_tool(args: dict[str, Any]) -> dict[str, Any]:
        result = memory.operate(**args)
        return {
            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
            "is_error": not result["ok"],
        }

    return create_sdk_mcp_server(MEMORY_SERVER, tools=[memory_tool])
