"""Doberman JSONL envelope v13.

chat input: prompt {turn_key?,text,review_minutes?}, stop {turn_key?}, close.
chat_started/ready describe the connection; turn_queued/turn_started/prompt_sent
and response_* carry turn_key. response_text_done is a snapshot, not an append.
turn_completed (completed/stopped), turn_stopped (not_sent), turn_failed terminate
one accepted turn. changes_observed is not exclusive attribution. Save failures
are separate events. chat_ended follows owned backend/context cleanup.
Existing sniff/list-chats envelopes remain independent of conversation.
groom emits one groom_planned or groom_applied envelope (#3203).
maintenance-init emits one maintenance_initialized envelope (#9).
patrol --due, --all and --stopped emit one patrol_due, patrol_all_completed or patrol_stopped envelope (#3489).
patrol --auto may add one context_tidy_assigned {chat_key,text} after the reflection of the minutes (Issue #506).
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import TextIO

from doggies import __version__
from doggies.commands.jsonl_wire import write_utf8_line

# v12: #3461 renamed the conversation from session to chat (session_* -> chat_*, session_key -> chat_key; breaking).
# v13: #3497 renamed the changes_observed item for the key-context folder diff to key_context_changed (breaking).
PROTOCOL_VERSION = 13


def envelope(event: str, payload: dict, *, level: str = "info") -> dict:
    """wire envelope ``{ts, level, stage, event, payload}`` を組み立てる。

    ``stage`` は husky の phase 系イベント専用フィールドだったため常に ``None``。受信側
    （desktop）の discriminated union を壊さないようフィールド自体は維持する。
    """
    return {
        "ts": datetime.now().isoformat(timespec="milliseconds"),
        "level": level,
        "stage": None,
        "event": event,
        "payload": payload,
    }


def write_jsonl_line(out: TextIO, record: dict) -> None:
    """1 レコードを JSON 1 行として書き、即 flush する（パイプ越しの逐次読取のため）。

    書き先の encoding が何であれ UTF-8 バイトで出す（#1934。正本は ``commands/jsonl_wire``）。
    ja-JP Windows（ACP=932）では ``reframe --json`` が ``·``（U+00B7）1 文字で
    ``UnicodeEncodeError`` を出してプロセスごと死に、desktop の「文脈のメンテ」が使えなかった。
    """
    write_utf8_line(out, json.dumps(record, ensure_ascii=False, default=str))


def stream_started_envelope(*, runlog_dir: str) -> dict:
    """JSONL ストリーム先頭のメタイベント。受信側のバージョン判定に使う。"""
    return envelope(
        "stream_started",
        {
            "doggies_version": __version__,
            "protocol_version": PROTOCOL_VERSION,
            "runlog_dir": runlog_dir,
        },
    )
