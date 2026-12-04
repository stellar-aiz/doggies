"""Delete only one closed conversation's display and continuation records.

The same OS lock as the chat process prevents deleting a running conversation. Remove
metadata last, so partial failures can be retried. Business files, minutes ledger,
RunLog and persistent lock entries are never deletion targets.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from doggies.commands.doberman import context_proposals, event_handlers, journal, records
from doggies.commands.doberman.chat_lock import acquire_chat_lock, pinned_directory, validate_chat_key
from doggies.services.runlog import RunLog


def _unlink(project: Path, relative: Path, name: str) -> None:
    try:
        with pinned_directory(project, relative) as (directory, fd):
            opened = records._open_file(directory, fd, name, os.O_RDONLY)
            os.close(opened)
            if os.name == "nt":
                os.unlink(directory / name)
            else:
                os.unlink(name, dir_fd=fd)
    except FileNotFoundError:
        pass


def delete(project: Path, key: str) -> int:
    validate_chat_key(key)
    with acquire_chat_lock(project, key):
        # Read all candidates safely before changing anything. Invalid unrelated
        # records remain untouched, rather than broad directory deletion.
        history = journal.list_turns(project)
        turns = [
            turn
            for conversation in history["conversations"]
            if conversation.get("chat_key") == key
            for turn in conversation["turns"]
        ]
        for turn in turns:
            _unlink(project, journal.TURNS_RELDIR, f"{turn['run_id']}.md")
        _unlink(project, records.SESSIONS_RELDIR, f"{key}.json")
        context_proposals.forget_chat(project, key)
        return len(turns)


def run_delete(dir: str, chat_key: str, *, json_output: bool) -> None:
    project = Path(dir).resolve()
    if not project.is_dir():
        raise ValueError("project_directory_missing")
    with RunLog(cwd=project, dog="doberman", run_kind="delete-chat") as log:
        try:
            count = delete(project, chat_key)
        except Exception as exc:
            log.event_sync("conversation_delete_failed", stage="journal", reason=type(exc).__name__)
            log.mark_failed(type(exc).__name__)
            raise
        log.event_sync("conversation_deleted", stage="journal", turns=count)
    if json_output:
        event_handlers.write_jsonl_line(
            sys.stdout, event_handlers.envelope("conversation_deleted", {"chat_key": chat_key})
        )
