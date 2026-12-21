"""ハスキーの会話の置き場と、1 会話の本文に添付の有無を足す処理。

``sessions/{chat_key}.json`` が会話の記録、``history/{chat_key}.jsonl`` がその会話のターン。一覧・本文・削除は
Doberman と共有する（``saved_conversations``、Issue #412）。ここは Husky の本文の各ターンに、依頼文の対象パスの欄から
読んだ添付の有無（``attachments``）を足す処理だけを持つ。添付は保存せず、読むときに導く。
"""

from __future__ import annotations

import re
from pathlib import Path
from uuid import uuid4

from doggies.commands import saved_conversations
from doggies.commands.conversation_history import history_reldir, record_reldir

SESSIONS_RELDIR = record_reldir("husky")
HISTORY_RELDIR = history_reldir("husky")

_ATTACHMENT_RE = re.compile(r"^2_Data/ChatAttachments/([0-9a-fA-F-]{36})/([^/\\]+)$")


def new_chat_key() -> str:
    return f"sk1-{uuid4().hex}"


def _attachment_lines(prompt: str) -> list[str]:
    """依頼文の対象パスの欄の行（``- <path>``）。欄が無い・形が違えば空。"""
    head, sep, tail = prompt.rpartition("\n\n対象パス:\n")
    if not sep:
        return []
    lines = tail.split("\n\n添付ファイルを読んでから回答してください。", 1)[0].splitlines()
    if not lines or any(not line.startswith("- ") for line in lines):
        return []
    return lines


def _with_attachments(project_dir: Path, turn: dict) -> dict:
    """ターンに、Desktop が取り込んだ添付（``2_Data/ChatAttachments/{id}/{name}``）と、いま案件内に無いかを足す。"""
    root = project_dir.resolve()
    attachments = []
    for line in _attachment_lines(turn["prompt"]):
        rel_path = line[2:]
        if _ATTACHMENT_RE.fullmatch(rel_path):
            target = (project_dir / rel_path).resolve()
            attachments.append(
                {"rel_path": rel_path, "missing": not (target.is_relative_to(root) and target.is_file())}
            )
    return {**turn, "attachments": attachments} if attachments else turn


def run_chat_turns(project_dir: str, *, chat_key: str, json_output: bool = False) -> None:
    """1 会話の本文（共有の ``chat-turns``）に添付の有無を足して返す。"""
    with saved_conversations.command(project_dir, "husky", "chat-turns") as (project, log):
        result = saved_conversations.chat_turns(log, project, "husky", chat_key)
        result["turns"] = [_with_attachments(project, turn) for turn in result["turns"]]
    saved_conversations.print_turns(result, json_output=json_output)
