"""Shell transport for shared memory (same operations as the Claude MCP tool)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from doggies.commands.console_encoding import pin_utf8_streams
from doggies.services.jsonl_envelope import envelope
from doggies.services.project_memory import MAX_BYTES, ProjectMemory
from doggies.services.runlog import RunLog

_FIELDS = {"command", "path", "expected", "text", "intent", "query", "cursor", "limit", "detail"}


def _valid(key: str, value: object) -> bool:
    if key == "limit":
        return type(value) is int
    if key == "detail":
        return type(value) is bool
    return isinstance(value, str)


def run_memory(origin: str | None = None) -> int:
    """Read one bounded JSON request from stdin, return one JSON response.

    cwd is the project already selected/confined by the calling dog. This CLI
    intentionally cannot select another project via its request payload.
    Dogs reach memory through the memory tool (Claude MCP / Codex ``memory-mcp``);
    this CLI stays for host callers such as desktop.

    ``origin="desktop"`` is the user's management view (#3079): host only, one
    request line in, one ``memory_result`` envelope out, and RunLog records the
    origin so doctor can tell user edits from dog edits.
    """
    from doggies.services.confinement import is_confined

    pin_utf8_streams(sys.stdin)
    project = Path.cwd()
    caller = {"origin": origin} if origin else {}
    with RunLog(cwd=project, dog="memory", run_kind="operation") as log:
        try:
            if origin is not None and is_confined():
                result = {"ok": False, "reason": "host_only", "changed": False}
                log.event_sync("memory_operation", **caller, **result)
            else:
                # desktop writes one line and keeps stdin open, so it cannot wait for EOF.
                raw = (
                    sys.stdin.buffer.readline(MAX_BYTES * 8 + 1).decode("utf-8")
                    if origin
                    else sys.stdin.read(MAX_BYTES * 8 + 1)
                )
                if len(raw) > MAX_BYTES * 8:
                    raise ValueError("request_too_large")
                request = json.loads(raw)
                if not isinstance(request, dict) or set(request) - _FIELDS:
                    raise ValueError("invalid_request")
                if "command" not in request or not all(_valid(k, v) for k, v in request.items()):
                    raise ValueError("invalid_request")
                result = ProjectMemory(project, writable=True, origin=origin).operate(**request)
        except UnicodeDecodeError:
            result = {"ok": False, "reason": "invalid_encoding"}
            log.event_sync("memory_operation", ok=False, reason="invalid_encoding", **caller)
        except (ValueError, TypeError):
            result = {"ok": False, "reason": "invalid_request"}
            log.event_sync("memory_operation", ok=False, reason="invalid_request", **caller)
    print(json.dumps(envelope("memory_result", result) if origin else result, ensure_ascii=bool(origin)))
    return 0 if result["ok"] else 1


def run_migrate_memory(project: Path) -> int:
    """Explicit host-only upgrade; does not expose migration to model tools."""
    from doggies.services.confinement import is_confined
    from doggies.services.project_memory import migrate

    with RunLog(cwd=project.resolve(), dog="memory", run_kind="migrate") as log:
        if is_confined():
            result = {"ok": False, "reason": "host_only", "changed": False}
            log.event_sync("memory_operation", command="migrate", **result)
        else:
            result = migrate(project)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1
