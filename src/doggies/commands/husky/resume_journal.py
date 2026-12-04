"""Immutable provider snapshots for Husky handoff.

Snapshots form a chain. Concurrent offline edits create distinct children,
which are refused after synchronisation instead of overwriting either history.
"""

from __future__ import annotations

import base64
import glob
import hashlib
import json
from pathlib import Path, PurePosixPath

from doggies.commands.husky import journal
from doggies.commands.husky.chat_lock import pinned_directory, validate_chat_key
from doggies.paths import is_link
from doggies.services.llm import resume

RELDIR = Path(".doggies/chat/husky/resume")

_FAILURES = frozenset(
    {
        "resume_snapshot_invalid",
        "resume_snapshot_duplicate",
        "resume_snapshot_incomplete",
        "resume_snapshot_conflict",
        "resume_snapshot_identity_mismatch",
        "provider_transcript_conflict",
        "multiple_provider_transcripts",
        "provider_home_unavailable",
        "provider_transcript_identity_mismatch",
        "unsafe_provider_transcript",
        "unsafe_provider_transcript_path",
        "invalid_provider_session_id",
    }
)


def failure_reason(exc: Exception) -> str:
    """Report bounded reason labels, never transcript content or arbitrary paths."""
    value = str(exc)
    return value if value in _FAILURES else "resume_snapshot_io_or_format_error"


def _digest(value: dict) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(data).hexdigest()


def _read_nodes(project: Path, key: str, backend: str, session_id: str) -> dict[str, dict]:
    validate_chat_key(key)
    try:
        with pinned_directory(project, RELDIR) as (directory, _fd):
            names = sorted(p.name for p in directory.glob(f"{key}-tk1-*.json"))
    except FileNotFoundError:
        return {}
    nodes: dict[str, dict] = {}
    for name in names:
        turn_key = name[len(key) + 1 : -5]
        journal.validate_turn_key(turn_key)
        node = journal.read_document(project, RELDIR, name)
        if not node or node.get("key") != key or node.get("turn") != turn_key or node.get("backend") != backend:
            raise ValueError("resume_snapshot_invalid")
        if node.get("session_id") != session_id or not isinstance(node.get("payload"), dict):
            raise ValueError("resume_snapshot_identity_mismatch")
        digest = _digest(node)
        if digest in nodes:
            raise ValueError("resume_snapshot_duplicate")
        nodes[digest] = node
    return nodes


def head(project: Path, key: str, backend: str, session_id: str) -> tuple[str | None, dict | None]:
    nodes = _read_nodes(project, key, backend, session_id)
    if not nodes:
        return None, None
    parents = [n.get("parent") for n in nodes.values()]
    if any(p is not None and p not in nodes for p in parents):
        raise ValueError("resume_snapshot_incomplete")
    heads = set(nodes) - set(parents)
    if len(heads) != 1 or parents.count(None) != 1:
        raise ValueError("resume_snapshot_conflict")
    digest = heads.pop()
    cursor, visited = digest, set()
    while cursor is not None:
        if cursor in visited:
            raise ValueError("resume_snapshot_invalid")
        visited.add(cursor)
        cursor = nodes[cursor].get("parent")
    if len(visited) != len(nodes):
        raise ValueError("resume_snapshot_invalid")
    return digest, nodes[digest]["payload"]


def restore(project: Path, key: str, backend: str, session_id: str) -> str | None:
    digest, payload = head(project, key, backend, session_id)
    if payload is not None:
        resume.restore(backend, session_id, payload)
    return digest


def unsaved_reason(project: Path, key: str, backend: str, session_id: str, root: Path) -> str | None:
    """``root`` の中の provider の記録が最新の保存と同じなら ``None``、違えば理由の名前（#3364）。

    記録は保存の ``path`` で終わるファイルをちょうど 1 本だけ探す（provider と置き場の作りを知らずに済む）。
    中身がバイト単位で同じときだけ「保存済み」とし、``root`` を消しても次の ``restore`` で戻せる。
    """
    try:
        _, payload = head(project, key, backend, session_id)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return failure_reason(exc)
    if payload is None:
        return "resume_snapshot_missing"
    try:
        relative = PurePosixPath(payload["path"]).parts
        saved = base64.b64decode(payload["content"], validate=True)
        found = [
            path
            for path in root.rglob(glob.escape(relative[-1]))
            if path.relative_to(root).parts[-len(relative) :] == relative and path.is_file() and not is_link(path)
        ]
        if len(found) != 1:
            return "provider_transcript_missing" if not found else "multiple_provider_transcripts"
        return None if found[0].read_bytes() == saved else "resume_snapshot_stale"
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        return failure_reason(exc)


def capture(project: Path, key: str, turn: str, backend: str, session_id: str, parent: str | None) -> str | None:
    payload = resume.capture(backend, session_id)
    if payload is None:
        return parent
    # stellar:debt(perf) 各版は transcript 全体を保持する。upgrade: 完全性を検証した差分保存。
    value = {
        "key": key,
        "turn": journal.validate_turn_key(turn),
        "backend": backend,
        "session_id": session_id,
        "parent": parent,
        "payload": payload,
    }
    journal.publish_document(project, RELDIR, f"{key}-{turn}.json", value, exclusive=True)
    return _digest(value)
