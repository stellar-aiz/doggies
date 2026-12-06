"""Shepherd correct's project-bound stdio MCP for a read-only Codex thread.

Shared memory is not here: the stage declares ``memory_access="write"`` and gets the shared memory tool (#3682).
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO, Iterator
from uuid import uuid4

from doggies.commands.console_encoding import pin_utf8_streams
from doggies.commands.shepherd.minutes_rename import MINUTES_RELDIR, MinutesRenameError, rename_minutes
from doggies.commands.session_lock import SessionLockError, pinned_directory
from doggies.services.runlog import RunLog, current_runlog
from doggies.services.llm.ports import ExternalTool

SERVER = "shepherd_minutes"
EDIT_SCHEMA = {
    "type": "object",
    "properties": {"old_text": {"type": "string"}, "new_text": {"type": "string"}},
    "required": ["old_text", "new_text"],
    "additionalProperties": False,
}
RENAME_SCHEMA = {
    "type": "object",
    "properties": {"new_name": {"type": "string"}},
    "required": ["new_name"],
    "additionalProperties": False,
}
_MAX_MINUTES_BYTES = 4 * 1024 * 1024


def launch_tool(project: Path, target: Path, state_path: Path) -> ExternalTool:
    relative = target.relative_to(project).as_posix()
    args = (
        ["tool", "shepherd-minutes-mcp", relative, str(state_path)]
        if getattr(sys, "frozen", False)
        else ["-m", "doggies.commands.shepherd.minutes_mcp", relative, str(state_path)]
    )
    return ExternalTool(
        name=SERVER,
        command=sys.executable,
        args=tuple(args),
        cwd=str(project.resolve()),
        enabled_tools=("edit_minutes", "rename_minutes"),
    )


def _reject(tool: str, reason: str) -> dict:
    if (log := current_runlog()) is not None:
        log.event_sync("minutes_tool_rejected", stage="correct", tool=tool, reason=reason, level="warn")
    return {"ok": False, "reason": reason}


@contextmanager
def _safe_minutes(project: Path, relative: Path) -> Iterator[tuple[Path, int, BinaryIO]]:
    """Pin each directory and reject symlink/hardlink targets before a write."""
    if (
        relative.parts[:2] != MINUTES_RELDIR.parts
        or len(relative.parts) < 3
        or relative.is_absolute()
        or ".." in relative.parts
    ):
        raise ValueError("path_outside_minutes_target")
    with pinned_directory(project, relative.parent) as (directory_path, directory):
        path = directory_path / relative.name
        if os.name == "nt":
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise ValueError("unsafe_minutes_entry")
            stream = path.open("rb")
        else:
            fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
            stream = os.fdopen(fd, "rb")
        with stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("unsafe_minutes_entry")
            yield path, directory, stream


class MinutesOperations:
    def __init__(self, project: Path, relative: Path, state_path: Path) -> None:
        self.project = project.resolve()
        self.relative = relative
        self.state_path = state_path

    def call(self, name: str, args: dict[str, Any]) -> dict:
        schema = {"edit_minutes": EDIT_SCHEMA, "rename_minutes": RENAME_SCHEMA}.get(name)
        if schema is None or set(args) - set(schema["properties"]) or set(schema["required"]) - set(args):
            return _reject(name, "invalid_params")
        if any(not isinstance(value, str) for value in args.values()):
            return _reject(name, "invalid_params")
        try:
            if name == "edit_minutes":
                result = self._edit(args["old_text"], args["new_text"])
            else:
                result = self._rename(args["new_name"])
        except (OSError, UnicodeError, ValueError, MinutesRenameError, SessionLockError) as exc:
            reason = (
                str(exc) if isinstance(exc, (ValueError, MinutesRenameError, SessionLockError)) else type(exc).__name__
            )
            return _reject(name, reason)
        if (log := current_runlog()) is not None:
            log.event_sync(
                "minutes_tool_operation",
                stage="correct",
                tool=name,
                ok=result["ok"],
                reason=result.get("reason"),
                changed=result.get("changed"),
            )
        return result

    def _edit(self, old_text: str, new_text: str) -> dict:  # noqa: C901 — OS-specific atomic replace stays local
        if not old_text:
            raise ValueError("empty_old_text")
        with _safe_minutes(self.project, self.relative) as (path, directory, stream):
            original_mode = stat.S_IMODE(os.fstat(stream.fileno()).st_mode)
            data = stream.read(_MAX_MINUTES_BYTES + 1)
            stream.close()
            if len(data) > _MAX_MINUTES_BYTES:
                raise ValueError("minutes_too_large")
            body = data.decode("utf-8")
            if body.count(old_text) != 1:
                raise ValueError("old_text_not_unique")
            updated = body.replace(old_text, new_text, 1).encode("utf-8")
            if len(updated) > _MAX_MINUTES_BYTES:
                raise ValueError("minutes_too_large")
            if updated == data:
                return {"ok": True, "changed": False, "minutes_path": self.relative.as_posix()}
            temporary = f".{path.name}.{uuid4().hex}.tmp"
            try:
                if os.name == "nt":
                    temp_stream = path.with_name(temporary).open("xb")
                else:
                    temp_fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
                    temp_stream = os.fdopen(temp_fd, "wb")
                with temp_stream:
                    temp_stream.write(updated)
                    temp_stream.flush()
                    if os.name != "nt":
                        os.fchmod(temp_stream.fileno(), original_mode)
                    os.fsync(temp_stream.fileno())
                # The pinned directory and the read-only Codex thread prevent model-chosen destinations.
                if os.name == "nt":
                    os.replace(path.with_name(temporary), path)
                else:
                    os.replace(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory)
            finally:
                try:
                    if os.name == "nt":
                        path.with_name(temporary).unlink()
                    else:
                        os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass
            return {
                "ok": True,
                "changed": True,
                "minutes_path": self.relative.as_posix(),
                "version": hashlib.sha256(updated).hexdigest(),
            }

    def _rename(self, new_name: str) -> dict:
        with _safe_minutes(self.project, self.relative) as (path, _directory, _stream):
            pass
        result = rename_minutes(self.project, current=path, new_name=new_name)
        self.relative = Path(result.new_rel)
        # The parent turn reads only this scoped, session-temp file. Codex itself is read-only.
        temporary = self.state_path.with_name(f"{self.state_path.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_text(self.relative.as_posix(), encoding="utf-8")
            os.replace(temporary, self.state_path)
        finally:
            temporary.unlink(missing_ok=True)
        return {"ok": True, "minutes_path": result.new_rel, "followups": result.followups, "warnings": result.warnings}


def _dispatch(message: dict, operations: MinutesOperations) -> dict | None:
    request_id = message.get("id")
    if request_id is None:
        return None
    method = message.get("method")
    if method == "initialize":
        result = {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "doggies-shepherd-minutes", "version": "1.0"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": "edit_minutes",
                    "description": "現在の議事録の一致箇所を1か所だけ置換する。パスは指定できない。",
                    "inputSchema": EDIT_SCHEMA,
                },
                {
                    "name": "rename_minutes",
                    "description": "現在の議事録を指定したファイル名へ変更する。",
                    "inputSchema": RENAME_SCHEMA,
                },
            ]
        }
    elif method == "tools/call":
        params = message.get("params")
        args = params.get("arguments") if isinstance(params, dict) else None
        name = params.get("name") if isinstance(params, dict) else "unknown"
        if not isinstance(name, str) or not isinstance(args, dict):
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32602, "message": "invalid_params"}}
        answer = operations.call(name, args)
        result = {
            "content": [{"type": "text", "text": json.dumps(answer, ensure_ascii=False)}],
            "isError": not answer["ok"],
        }
    else:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "method_not_found"}}
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def main(target_rel: str | None = None, state_file: str | None = None) -> None:
    if not target_rel or not state_file:
        raise SystemExit("target and state file are required")
    project = Path.cwd().resolve()
    relative = Path(target_rel)
    if (
        relative.is_absolute()
        or relative.parts[:2] != MINUTES_RELDIR.parts
        or len(relative.parts) < 3
        or ".." in relative.parts
    ):
        raise SystemExit("invalid target")
    operations = MinutesOperations(project, relative, Path(state_file))
    pin_utf8_streams(sys.stdin, sys.stdout)
    for line in sys.stdin:
        try:
            message = json.loads(line)
            if not isinstance(message, dict):
                continue
            if message.get("method") == "tools/call":
                with RunLog(cwd=project, dog="shepherd", run_kind="correct-operation"):
                    response = _dispatch(message, operations)
            else:
                response = _dispatch(message, operations)
            if response is not None:
                print(json.dumps(response, ensure_ascii=False), flush=True)
        except (ValueError, TypeError):
            continue


if __name__ == "__main__":
    main(*sys.argv[1:])
