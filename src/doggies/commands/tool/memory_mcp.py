"""Stdio MCP transport of the shared project memory tool for Codex stages.

The process lives only as long as its Codex thread. It accepts no project path
or write capability from the model; the host binds cwd to the selected project
and passes ``--write`` only to stages that declare writes (#3682).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from doggies.commands.console_encoding import pin_utf8_streams
from doggies.services.project_memory import ProjectMemory, tool_schema, usage
from doggies.services.runlog import RunLog


def _dispatch(message: dict, memory: ProjectMemory) -> dict | None:
    schema = tool_schema(writable=memory.writable)
    request_id = message.get("id")
    method = message.get("method")
    if request_id is None:
        return None
    if method == "initialize":
        result = {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "doggies-project-memory", "version": "1.0"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": "memory",
                    "description": usage(writable=memory.writable),
                    "inputSchema": schema,
                }
            ]
        }
    elif method == "tools/call":
        params = message.get("params")
        args = params.get("arguments") if isinstance(params, dict) else None
        if not isinstance(params, dict) or params.get("name") != "memory" or not isinstance(args, dict):
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32602, "message": "invalid_params"}}
        if set(args) - set(schema["properties"]) or args.get("command") not in schema["properties"]["command"]["enum"]:
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32602, "message": "invalid_params"}}
        if any(type(value) is not int if key == "limit" else not isinstance(value, str) for key, value in args.items()):
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32602, "message": "invalid_params"}}
        response = memory.operate(**args)
        result = {
            "content": [{"type": "text", "text": json.dumps(response, ensure_ascii=False)}],
            "isError": not response["ok"],
        }
    else:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "method_not_found"}}
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def main(*, writable: bool = False) -> None:
    # MCP stdio is UTF-8 regardless of the host's Windows code page.
    pin_utf8_streams(sys.stdin, sys.stdout)
    project = Path.cwd()
    with RunLog(cwd=project, dog="memory", run_kind="operation") as log:
        log.event_sync("memory_mcp_started", writable=writable)
        memory = ProjectMemory(project, writable=writable)
        for line in sys.stdin:
            try:
                message = json.loads(line)
                if not isinstance(message, dict):
                    continue
                result = _dispatch(message, memory)
                if result is not None:
                    print(json.dumps(result, ensure_ascii=False), flush=True)
            except (ValueError, TypeError):
                # Malformed notifications have no request id. Keep stdout valid MCP.
                continue


if __name__ == "__main__":
    main(writable="--write" in sys.argv[1:])
