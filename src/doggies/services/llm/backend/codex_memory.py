"""Per-thread Codex config for the scoped project memory server."""

from __future__ import annotations

import sys
from pathlib import Path

SERVER = "doggies_memory"


def memory_mcp_config(project: Path, *, writable: bool) -> dict:
    """``writable`` is bound here by the host, never by model-controlled arguments (#3682)."""
    args = ["tool", "memory-mcp"] if getattr(sys, "frozen", False) else ["-m", "doggies.commands.tool.memory_mcp"]
    return {
        "mcp_servers": {
            SERVER: {
                "command": sys.executable,
                "args": args + (["--write"] if writable else []),
                "cwd": str(project.resolve()),
                "enabled_tools": ["memory"],
            }
        }
    }
