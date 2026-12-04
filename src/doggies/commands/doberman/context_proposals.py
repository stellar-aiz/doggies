"""Project-arrival proposals and the exact file versions presented for consent."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass
from difflib import unified_diff
from pathlib import Path
from typing import Any
from uuid import uuid4

from doggies.commands.doberman import context_files, minutes_ledger, records
from doggies.commands.doberman.chat_lock import acquire_context_lock, pinned_directory
from doggies.services.runlog import current_runlog

DIRECTORY = Path(".doggies/doberman")
NAME = "context-proposals.json"
PROPOSAL_DIAGNOSTICS = {
    "context_proposal_generation": (("chat_key",), ("count", "attempt"), (), False),
    "context_proposal_check": (("status",), (), (), False),
    "context_proposal_no_change": (("chat_key",), ("count",), (), False),
    "context_proposal_baseline": ((), ("count",), (), False),
    "context_proposal_published": (("chat_key",), ("count",), (), False),
    "context_proposal_finished": (("outcome", "chat_key"), (), (), False),
    "context_proposal_write_failed": (("reason", "path"), (), (), True),
    "context_proposal_publish_failed": (("reason",), (), (), True),
    "context_proposal_write_denied": (("tool",), (), (), False),
    "context_proposal_unexpected_write": (("reason",), (), (), True),
}
TITLE = "キーコンテクストの更新案"
PROMPT = "未考慮の議事録からキーコンテクストの更新案を作って"
APPROVALS = frozenset(("反映して", "それで反映して", "この内容で反映して", "反映する", "apply"))
DISMISSALS = frozenset(("見送る", "見送って", "今回は見送る", "skip", "dismiss"))
INSTRUCTIONS = """この会話ではファイルを直接書かない。更新案を出すときは、対象ファイルを
context_file の read で読み、提案するファイルの全文と読んだ版を propose に渡す。
propose が成功した変更だけを、議事録の根拠・変更先・変更前後の文面と一緒に示す。
議事録の原文を確認するには minutes_read を使う。
修正版では、含めたい変更すべてについて propose を実行する。質問には既存の案の説明だけを返す。
差分のある案を提示したら「反映して」または「見送る」とチャットで返信できることを案内する。
自動確認で、新たに判断する議事録に基づく変更が不要だと確認できた場合は、
context_file の no_change を呼び、その理由を説明する。以前の案が回答待ちならそのまま残す。
確認が不完全な場合や提案ツールが失敗した場合は no_change を呼ばない。"""


def _load(project: Path) -> dict | None:
    try:
        with pinned_directory(project, DIRECTORY) as (directory, fd):
            with os.fdopen(records._open_file(directory, fd, NAME, os.O_RDONLY), encoding="utf-8") as stream:
                return json.load(stream)
    except FileNotFoundError:
        return None


def _save(project: Path, state: dict) -> None:
    with pinned_directory(project, DIRECTORY, create=True) as (directory, fd):
        records.replace_file(directory, fd, NAME, (json.dumps(state, ensure_ascii=False) + "\n").encode("utf-8"))


def event(name: str, **fields: Any) -> None:
    if (log := current_runlog()) is not None:
        log.event_sync(name, stage="ledger", **fields)


def _unconsidered(project: Path, state: dict) -> list[minutes_ledger.Minutes]:
    considered = state["considered"]
    paths = {record["path"] for record in considered.values()}
    return [
        minutes_ledger.Minutes(item.path, item.sha256, "revised" if item.path in paths else "new")
        for item in minutes_ledger.current_bodies(project)
        if item.sha256 not in considered
    ]


def unconsidered(project: Path) -> list[minutes_ledger.Minutes]:
    state = _load(project)
    return _unconsidered(project, state) if state is not None else minutes_ledger.unreviewed(project)


def _proposed_version(change: dict[str, str]) -> str:
    return hashlib.sha256(change["text"].encode("utf-8")).hexdigest()


def _pending(state: dict) -> dict | None:
    pending = state["pending"]
    # Older releases could publish empty proposals without a successful check.
    if pending and any(_proposed_version(change) != change["expected"] for change in pending["changes"].values()):
        return pending
    return None


def sniff_status(project: Path, found: list[minutes_ledger.Minutes] | None = None) -> dict:
    state = _load(project)
    if state is None:
        return {}
    pending = _pending(state)
    signature = _new_input_signature(state, _unconsidered(project, state) if found is None else found)
    return {
        "proposal_chat_key": pending["chat_key"] if pending else None,
        "proposal_check_failed": bool(signature and _attempt_count(state, signature)),
    }


def _new_input(state: dict, minutes: list[minutes_ledger.Minutes]) -> list[minutes_ledger.Minutes]:
    pending = _pending(state)
    covered = {item["sha256"] for item in pending["minutes"]} if pending else set()
    return [item for item in minutes if item.sha256 not in covered]


def _new_input_signature(state: dict, minutes: list[minutes_ledger.Minutes]) -> str:
    return ",".join(sorted({item.sha256 for item in _new_input(state, minutes)}))


def _attempt_count(state: dict, signature: str) -> int:
    attempts = state.get("attempts", {})
    return attempts.get("count", 0) if attempts.get("signature") == signature else 0


def start(project: Path) -> dict:
    """Establish the baseline or assign a restricted chat to new input."""
    with acquire_context_lock(project):
        state = _load(project)
        if state is None:
            baseline = {
                item.sha256: {"path": item.path, "outcome": "baseline"}
                for item in minutes_ledger.current_bodies(project)
            }
            _save(project, {"considered": baseline, "pending": None, "chats": {}})
            event("context_proposal_baseline", count=len(baseline))
            return {"status": "baseline"}
        if state["pending"] and not _pending(state):
            state["pending"] = None
            _save(project, state)
        pending = _pending(state)
        status = {"proposal_chat_key": pending["chat_key"] if pending else None}
        signature = _new_input_signature(state, _unconsidered(project, state))
        if not signature:
            return {**status, "status": "no_proposal"}
        if _attempt_count(state, signature) >= 2:
            return {**status, "status": "failed"}
        chat_key = f"sk1-{uuid4().hex}"
        state["chats"][chat_key] = {}
        _save(project, state)
        return {**status, "status": "checking", "chat_key": chat_key, "title": TITLE}


def managed(project: Path, chat_key: str | None) -> bool:
    if chat_key is None:
        return False
    state = _load(project)
    return state is not None and chat_key in state["chats"]


def begin_revision(project: Path, chat_key: str) -> None:
    with acquire_context_lock(project):
        state = _load(project)
        if state is None or chat_key not in state["chats"]:
            raise ValueError("context_proposal_chat_not_reserved")
        state["chats"][chat_key] = {}
        _save(project, state)


def begin_generation(project: Path, chat_key: str) -> tuple[list[minutes_ledger.Minutes], list[minutes_ledger.Minutes]]:
    with acquire_context_lock(project):
        state = _load(project)
        if state is None or chat_key not in state["chats"]:
            raise ValueError("context_proposal_chat_not_reserved")
        selected = _unconsidered(project, state)
        signature = _new_input_signature(state, selected)
        attempts = _attempt_count(state, signature)
        if not signature or attempts >= 2:
            raise ValueError("context_proposal_not_due")
        state["attempts"] = {"signature": signature, "count": attempts + 1}
        state["chats"][chat_key] = {}
        _save(project, state)
        event("context_proposal_generation", count=len(selected), attempt=attempts + 1, chat_key=chat_key)
        return selected, _new_input(state, selected)


def stage(project: Path, chat_key: str, path: str, expected: str, text: str) -> dict:
    with acquire_context_lock(project):
        state = _load(project)
        if state is None or chat_key not in state["chats"]:
            return {"ok": False, "reason": "not_a_proposal_chat"}
        current = context_files.operate(project, command="read", path=path)
        if not current["ok"]:
            result = current
        elif len(text.encode("utf-8")) > 128 * 1024 or current["version"] != expected:
            result = {"ok": False, "reason": "invalid_size_or_version"}
        else:
            result = {"ok": True, "path": path, "previous": current["text"], "proposed": text}
        staged = state["chats"][chat_key]
        if result["ok"]:
            staged[path] = {"expected": expected, "text": text}
        else:
            staged["stage_failed"] = True
        _save(project, state)
        return result


def stage_no_change(project: Path, chat_key: str) -> dict:
    with acquire_context_lock(project):
        state = _load(project)
        if state is None or chat_key not in state["chats"]:
            return {"ok": False, "reason": "not_a_proposal_chat"}
        state["chats"][chat_key]["no_change"] = True
        _save(project, state)
        return {"ok": True}


@dataclass(frozen=True)
class ProposalRevision:
    turn_key: str
    changes: dict[str, dict[str, str]]
    preview: str
    no_change: bool


def revision(project: Path, chat_key: str, turn_key: str) -> ProposalRevision:
    state = _load(project)
    staged = dict(state["chats"].get(chat_key, {})) if state else {}
    if staged.pop("stage_failed", False):
        raise ValueError("context_proposal_stage_failed")
    no_change = staged.pop("no_change", False)
    changes = {}
    sections = []
    for name, change in staged.items():
        before = context_files.operate(project, command="read", path=name)
        if not before["ok"] or before["version"] != change["expected"]:
            raise ValueError("context_proposal_base_changed")
        if before["version"] == _proposed_version(change):
            continue
        patch = "\n".join(
            unified_diff(
                before["text"].splitlines(),
                change["text"].splitlines(),
                fromfile=f"0_KeyContext/{name}",
                tofile=f"0_KeyContext/{name}",
                lineterm="",
            )
        )
        changes[name] = change
        if patch:
            fence = "~~~"  # unified_diff prefixes all document lines with a space, +, or -
            # Use a fenced diff so document text renders as data.
            sections.append(f"{fence}diff\n{patch}\n{fence}")
        elif before["version"] == "missing":
            sections.append(f"`0_KeyContext/{name}` を新規作成します。")
        else:
            sections.append(f"`0_KeyContext/{name}` の改行形式を変更します。")
    if not sections:
        return ProposalRevision(turn_key, changes, "", no_change)
    preview = (
        "\n\n### 反映される差分\n\n"
        + "\n\n".join(sections)
        + ("\n\nこの内容を反映する場合は「反映して」、見送る場合は「見送る」と返信してください。")
    )

    return ProposalRevision(turn_key, changes, preview, no_change)


def publish(
    project: Path, chat_key: str, minutes: list[minutes_ledger.Minutes], revision: ProposalRevision
) -> str | None:
    with acquire_context_lock(project):
        state = _load(project)
        if state is None:
            raise ValueError("context_proposal_baseline_missing")
        previous = _pending(state)
        changes = revision.changes
        if minutes:
            current = {item.sha256 for item in minutes_ledger.current_bodies(project)}
            if any(item.sha256 not in current for item in minutes):
                raise ValueError("context_proposal_minutes_changed")
            if revision.no_change and not changes:
                checked = _new_input(state, minutes)
                for item in checked:
                    state["considered"][item.sha256] = {"path": item.path, "outcome": "no_change"}
                state.pop("attempts", None)
                state["chats"][chat_key] = {}
                _save(project, state)
                event("context_proposal_no_change", count=len(checked), chat_key=chat_key)
                return "no_change"
            if revision.no_change or not changes:
                raise ValueError("context_proposal_no_valid_result")
            required = {item["sha256"] for item in previous["minutes"]} & current if previous else set()
            if not required <= {item.sha256 for item in minutes}:
                raise ValueError("context_proposal_previous_targets_missing")
            state["pending"] = {
                "chat_key": chat_key,
                "minutes": [asdict(item) for item in minutes],
                "changes": changes,
                "turn_key": revision.turn_key,
            }
            state.pop("attempts", None)
        elif previous and previous["chat_key"] == chat_key and changes:
            previous.update(changes=changes, turn_key=revision.turn_key)
        else:
            return
        state["chats"][chat_key] = {}
        _save(project, state)
        event("context_proposal_published", count=len(state["pending"]["minutes"]), chat_key=chat_key)
        return "published"


def _apply_changes(project: Path, changes: dict) -> str | None:
    pending_writes = []
    for path, change in changes.items():
        current = context_files.operate(project, command="read", path=path)
        proposed = _proposed_version(change)
        if current.get("version") == proposed:
            continue  # A retry after an interrupted write.
        if current.get("version") != change["expected"]:
            return "提案時からファイルが変わりました。会話で最新の内容に合わせた修正版を依頼してください。"
        pending_writes.append((path, change))
    for path, change in pending_writes:
        try:
            result = context_files.write_with_lock_held(project, path, **change)
            if not result["ok"]:
                return "ファイルへの反映に失敗しました。提案は回答待ちです。"
        except (OSError, ValueError, records.JournalError) as exc:
            event("context_proposal_write_failed", path=path, reason=type(exc).__name__)
            return "ファイルへの反映に失敗しました。提案は回答待ちです。"
    return None


def _sources_are_current(project: Path, minutes: list[dict]) -> bool:
    current = {item.sha256 for item in minutes_ledger.current_bodies(project)}
    return all(item["sha256"] in current for item in minutes)


def answer(project: Path, chat_key: str, reply: str, *, expected_revision: str | None = None) -> str | None:
    reply = reply.partition("\n\n対象パス:\n")[0].strip().rstrip("。.!！").casefold()
    if reply not in APPROVALS | DISMISSALS:
        return None
    with acquire_context_lock(project):
        state = _load(project)
        pending = state and state["pending"]
        if state is None or pending is None or pending["chat_key"] != chat_key:
            return "この提案は回答待ちではありません。整備欄から最新の提案を開いてください。"
        current_revision = pending.get("turn_key")
        if expected_revision is not None and current_revision and expected_revision != current_revision:
            return "表示していた提案から内容が変わりました。会話を開き直し、最新の差分を確認してください。"
        apply = reply in APPROVALS
        if apply and not _sources_are_current(project, pending["minutes"]):
            return "提案後に議事録の本文が変わりました。プロジェクトを開き直して最新の提案を確認してください。"
        if apply and not pending["changes"]:
            return "反映する変更がありません。「見送る」と返信すると考慮が完了します。"
        if apply and (error := _apply_changes(project, pending["changes"])):
            return error
        outcome = "applied" if apply else "dismissed"
        for minutes in pending["minutes"]:
            state["considered"][minutes["sha256"]] = {"path": minutes["path"], "outcome": outcome}
        state["pending"] = None
        _save(project, state)
        event("context_proposal_finished", outcome=outcome, chat_key=chat_key, turn_key=pending.get("turn_key"))
        return "合意した変更を反映しました。" if apply else "更新案を見送りました。"


def forget_chat(project: Path, chat_key: str) -> None:
    if not managed(project, chat_key):
        return
    with acquire_context_lock(project):
        state = _load(project)
        if state is None:
            return
        pending = state["pending"]
        if pending and pending["chat_key"] == chat_key:
            state["pending"] = None
        state["chats"].pop(chat_key, None)
        _save(project, state)


def run_start(directory: str) -> None:
    from doggies.commands.doberman.minutes_ledger import _emit, _project
    from doggies.services.runlog import RunLog

    project = _project(directory, True)
    with RunLog(cwd=project, dog="doberman", run_kind="context-proposal-check"):
        result = start(project)
        event("context_proposal_check", status=result["status"])
        _emit("context_proposal_started", result, json_output=True)
