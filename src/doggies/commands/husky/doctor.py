"""Huskyの会話・driver・資料生成を既存ログから診断する。

本文・provider応答・継続tokenは複製せず、名前・数・真偽値で経過と失敗を追う。
Codex の利用上限は stops 内にターン、停止理由、既存の認証イベントから得た認証方式を揃える。
cli_login は Codex CLI のローカルログインが確認されたことを示す。
Codex のサブエージェントの階層・合計数の上限（#3680）は、stops の ``limit_name`` に
``subagents.max_depth`` / ``subagents.max_total`` として出る。子の起動は turn_observations の
``subagent_started``（深さ・ターン内の合計・親の深さが分かったか）で追う。
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

from rich.console import Console

from doggies.commands.husky.event_handlers import codex_auth_method
from doggies.commands.husky.stages import HUSKY_CHAT
from doggies.domain.common.ports import EVENT_PROMPT_SENT, EVENT_RESUME_STATE_MISSING
from doggies.services.llm.runlog_bridge import COMPACTION_NUMBERS
from doggies.services.runlog import RunLog, events_file

_PDF_RUN = re.compile(r"(\d{8}-\d{6})-markdown-to-pdf(?:-(\d+))?\Z")
_CONSULTING_RUN = re.compile(r"(\d{8}-\d{6})-consulting-slides(?:-(\d+))?\Z")
# 現役の端末対話driverの寿命ログ。
_INTERACTIVE_RUN = re.compile(r"(\d{8}-\d{6})-chat-interactive(?:-(\d+))?\Z")
# 会話ごとに 1 本の会話プロセス（#2684。run の種類は ``chat``、#3461）。1 プロセス = 1 run で、ターンは
# ``turn_key`` で区切る。``-chat-interactive`` には一致しない（末尾は通し番号だけを許す）。
# 改名前の ``-session`` の run は読まない（#3461 で受け入れ済み）。
_CHAT_RUN = re.compile(r"(\d{8}-\d{6})-chat(?:-(\d+))?\Z")
_STOP_EVENTS = frozenset(
    (
        "budget_exhausted",
        "provider_spend_limit",
        "sleep_interrupted",
        "connection_interrupted",
        "response_interrupted",
        "run_failed",
        "error",
        "backend_failure",
        "turn_execution_stopped",
        # resume 先の会話記録が CLI 側に無かった（#2610）。
        EVENT_RESUME_STATE_MISSING,
        # Codex の親子実行監視による停止（#2370 の語彙、#2710）。
        "turn_execution_stop_requested",
        "agent_interrupt_requested",
        "agent_interrupt_acknowledged",
        "turn_execution_tree_quiescent",
        "turn_execution_shutdown_unverified",
        "runtime_closed_after_unverified_stop",
        "turn_response_observation_failed",
    )
)
_STOP_NUMBERS = (
    "max_cost_usd",
    "max_turns",
    "max_duration_seconds",
    "max_model_responses",
    "estimated_cost_usd",
    "configured",
    "observed",
)
_DIAGNOSTIC_NAME = re.compile(r"[A-Za-z0-9_.:-]{1,100}\Z")
_FAILURE_REASON = re.compile(r"[a-z]+(?:_[a-z]+)+\Z")


def read_log(project: Path, path: Path, source: Path | None = None) -> str:
    if not path.resolve().is_relative_to(project.resolve()):
        raise ValueError("log_outside_project")
    return (source or path).read_text(encoding="utf-8")


def read_events(project: Path, run: Path) -> list[dict]:
    text = read_log(project, run / "events.jsonl", events_file(run))  # 配置前なら端末内の作業分（Issue #540）
    records = [json.loads(line) for line in text.splitlines() if line.strip()]
    if any(not isinstance(record, dict) or not isinstance(record.get("payload", {}), dict) for record in records):
        raise ValueError("husky_log_invalid_record")
    return records


def amount(value: object) -> float | None:
    """有限で負でない数（bool を除く）だけを通す。"""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
        return value
    return None


def _limit_declarations(raw: object) -> dict:
    """Copy only bounded diagnostic names and non-negative configured values."""
    if not isinstance(raw, dict):
        return {}
    result = {}
    for name, entry in raw.items():
        if not isinstance(name, str) or not _DIAGNOSTIC_NAME.fullmatch(name) or not isinstance(entry, dict):
            continue
        configured = amount(entry.get("configured"))
        enforced_by = entry.get("enforced_by")
        if configured is None or enforced_by not in {"provider", "doggies", "none"}:
            continue
        reason = entry.get("reason")
        result[name] = {"configured": configured, "enforced_by": enforced_by}
        if isinstance(reason, str) and _DIAGNOSTIC_NAME.fullmatch(reason):
            result[name]["reason"] = reason
    return result


def _inspect_turn_observations(records: list[dict]) -> list[dict]:
    """Keep provider measurements per turn without treating cumulative cost as a delta."""
    observations = []
    key = None
    scope = {}
    for record in records:
        event, payload = record.get("event"), record.get("payload", {})
        if record.get("stage") == "chat-host" and event == "turn_started":
            key = _names(payload, ("turn_key",)).get("turn_key")
        if record.get("stage") == "chat":
            if event == "cli_version":
                scope = _names(payload, ("claude_code_version", "cost_scope"))
            if event in {
                "turn_metrics",
                "execution_limits",
                "turn_execution_stopped",
                "turn_usage_updated",
                "context_usage",
                "context_compacted",
                "turn_model",
                "subagent_started",
            }:
                observation = {"event": event, **scope}
                if key is not None:
                    observation["turn_key"] = key
                observation |= _numbers(
                    payload,
                    (
                        "cost_usd",
                        "num_turns",
                        "duration_ms",
                        "input_tokens",
                        "output_tokens",
                        "max_turns",
                        "max_model_responses",
                        "max_duration_seconds",
                        "max_cost_usd",
                        "estimated_cost_usd",
                        "cached_input_tokens",
                        "cache_write_input_tokens",
                        "reasoning_output_tokens",
                        "tree_tokens",
                        "tree_model_responses",
                        *_CONTEXT_NUMBERS,
                        *COMPACTION_NUMBERS,
                        "depth",
                        "total",
                        "configured",
                        "observed",
                    ),
                )
                observation |= _names(payload, ("limit_name", "reason", "model", "source", "trigger", "cause"))
                observation |= _flags(payload, ("available", "cached_input_is_part_of_input", "parent_depth_known"))
                if event == "execution_limits" and (declarations := _limit_declarations(payload.get("limits"))):
                    observation["limits"] = declarations
                observations.append(observation)
        if record.get("stage") == "chat-host" and event in {"turn_completed", "turn_failed"}:
            key = None
    return observations


def _inspect_stops(records: list[dict]) -> list[dict]:
    stops = []
    user_stop_active = False
    codex_auth = "unknown"
    chat_turn: dict = {}
    for record in records:
        event = record.get("event")
        payload = record.get("payload", {})
        if record.get("stage") == "chat-host" and event == "turn_started":
            chat_turn = _names(payload, ("turn_key",))
        if record.get("stage") == HUSKY_CHAT.name and event == "codex_auth_preflight":
            codex_auth = codex_auth_method(payload.get("reason"))
        if event == "turn_execution_stop_requested" and payload.get("reason") == "user_stop":
            user_stop_active = True
        if user_stop_active and event in {
            "turn_execution_stop_requested",
            "agent_interrupt_requested",
            "agent_interrupt_acknowledged",
            "turn_execution_tree_quiescent",
        }:
            if event == "turn_execution_tree_quiescent":
                user_stop_active = False
            continue
        if event == "turn_execution_shutdown_unverified":
            user_stop_active = False
        if event not in _STOP_EVENTS:
            continue
        stop = {"event": record["event"]}
        stop.update(
            _names(
                payload,
                (
                    "reason",
                    "limit_name",
                    "kind",
                    "backend",
                    "stopped_stage",
                    "cost_scope",
                    "provider",
                    "error_type",
                    "phase",
                    "verification",
                ),
            )
        )
        stop.update(_numbers(payload, _STOP_NUMBERS))
        if (
            event == "turn_execution_stopped"
            and record.get("stage") == "chat"
            and stop.get("provider") == "codex"
            and stop.get("reason") == "provider_spend_limit"
        ):
            stop.update(chat_turn | {"codex_auth_method": codex_auth} | _names(payload, ("provider_cause",)))
        stops.append(stop)
    return stops


# 停止と再開の語彙（#2673）。名前・真偽・数だけを写す。
# ``turn_key`` はセッションプロセス（#2684）の run でターンを区切る鍵。chat の run には無い。
_USER_STOP_EVENTS = {
    "turn_stop_requested": ("phase", "result", "error_type", "turn_key"),
    "turn_interrupt_requested": (),
    "turn_interrupted": ("subtype", "terminal_reason"),
    "turn_stopped": ("stop_result", "turn_key"),
    "turn_stop_failed": ("turn_key", "error_type"),
}


def _inspect_user_stop(records: list[dict]) -> list[dict]:
    """停止の経過（要求 → interrupt → 結果）を順に返す。"""
    steps = []
    for record in records:
        if record.get("stage") == "chat-interactive":
            continue
        event, payload = record.get("event"), record.get("payload", {})
        if event in _USER_STOP_EVENTS:
            step = {"event": event} | _names(payload, _USER_STOP_EVENTS[event])
            step |= _flags(payload, ("prompt_sent", "spawned", "session_id_present"))
            step |= _numbers(payload, ("grace_s", "partial_text_chars"))
        else:
            continue
        steps.append(step)
    return steps


# セッションプロセス（#2684）の寿命の語彙。停止は ``_inspect_user_stop`` が chat と同じ語彙（＋ ``turn_key``）で
# 並べるので、ここは起動 → ready → 各ターンの送信・完了 → 終了理由だけを、起きた順に名前・真偽・数で返す。
_CHAT_STAGE = "chat-host"
_CHAT_EVENTS = {
    "chat_opened": ("chat_key",),
    # 会話の作成元（Issue #383）。``client_id``: この端末の ID を受け取れたか（available / unavailable）、
    # ``origin_client``: 記録に作成元があるか（recorded / absent。旧会話と ID を用意できなかった新しい会話は absent）、
    # ``continuation``: 元のまま続けてよいか（resume / fork）。fork の理由 ``fork_reason`` は origin_absent /
    # client_unavailable / other_client / other_provider。fork なら会話を始めずに止める（wire の error に名前）。
    "chat_origin": ("chat_key", "client_id", "origin_client", "continuation", "fork_reason"),
    # Provider が再開先のセッションを見つけられず（``resume_state_missing``）、元の会話には送らずに分岐を案内して
    # 止めた（Issue #387）。消失が判明した依頼は履歴に書かない（not_sent）。開き直しても自動では作り直さない。
    "chat_fork_required": ("chat_key", "turn_key", "fork_reason"),
    # 会話 ``source_key`` から分岐し、確定した発言をコピーした（``fork-chat``）。
    # 開くと history_rebuild（no_session）。
    "chat_forked": ("chat_key", "source_key"),
    # 分岐しなかった。``reason``: fork_source_missing（元が無い・読めない）/ fork_source_empty（確定した発言が無い）/
    # history_unreadable /
    # fork_write_failed。書きかけの履歴は消し、新しい会話の記録は作っていない。
    "chat_fork_refused": ("chat_key", "source_key", "reason", "kind"),
    # 分岐した直後の会話（記録にセッションが無く発言がある）で、最初の依頼に履歴を添える（Issue #371・#387）。
    # ``reason`` は no_session だけ。セッションのある会話は Provider の再開に任せ、履歴を添えない。
    "history_rebuild": ("chat_key", "reason"),
    # 履歴を読めず、会話を始めなかった（Provider は呼んでいない）。``reason`` は history_unreadable（改行済みの行が
    # 壊れている）/ history_tail_incomplete（末尾に書き込みの中断の断片があり、続きを保存できない。Issue #384）。
    "history_rebuild_refused": ("chat_key", "reason"),
    # 新しいセッションの最初の依頼に履歴を添えた。上限超過は ``turn_failed`` の ``history_too_long``。
    "history_prepared": ("turn_key",),
    "preflight_checked": ("check",),
    "preflight_completed": (),
    "backend_opened": (),
    # 題名を保存できた（#182）。決め方 ``source``: generated / fallback / attachment_only / cancelled。題名は写さない。
    "chat_titled": ("turn_key", "source"),
    "turn_queued": ("turn_key",),
    "turn_started": ("turn_key",),
    EVENT_PROMPT_SENT: ("turn_key",),
    "turn_completed": ("turn_key", "stop_result", "reason", "limit_name"),
    "turn_failed": ("turn_key", "kind", "reason"),
    "turn_failed_cause": ("turn_key", "kind", "reason"),
    "provider_session_mismatch": ("turn_key",),
    "turn_rejected": ("turn_key", "reason", "stop_result"),
    "command_rejected": ("reason",),
    "metadata_write_failed": ("turn_key", "reason", "kind"),
    # ターンを履歴に保存できなかった（Issue #412）。``reason`` が history_tail_incomplete なら、末尾の断片
    # （書き込みの中断）のため追記しなかった。
    "journal_write_failed": ("turn_key", "reason", "kind"),
    "provider_session_identified": (),
    "shutdown_escalated": ("reason",),
    "shutdown_forced": ("reason",),
    "stdin_rejected": ("reason",),
    "close_requested": ("reason",),
    "background_awaited": ("task",),
    "backend_closed": (),
    # wire に書けなくなった。``kind`` / ``errno`` で POSIX の EPIPE と Windows の errno 22 を見分ける（#3464）。
    "wire_closed": ("last_event", "kind"),
    "chat_ended": ("reason",),
    # ``target`` はパスが長すぎて会話を始められなかった場所の名前（#3296）。パスそのものは写さない。
    "error": ("kind", "reason", "target"),
    # CLI の「許可しますか」を檻と stage の宣言だけで allow / deny に畳んだ記録（#3141）。
    "cli_ask_resolved": ("tool", "decision", "reason", "isolation_class"),
    # 檻の子をどの実行ファイルで起動したか（#3244）。パスは写さない。host が子へ渡す（#3144）。
    "confined_entrypoint": ("enforcement", "source"),
    # Codex を起動するときに切った機能の名前（#3325）。``features`` は下で名前の一覧として写す。
    "codex_features_disabled": (),
}
# backend が本体ターン（stage ``chat``）で残す事実のうち、セッションの経過として読むもの。title stage の送信は数えない。
_BACKEND_FACTS = frozenset((EVENT_PROMPT_SENT,))
# どの stage で残っても（stage 無しでも）経過として読む事実（#3141 / #3144 / #3244 / #3325）。
_ANY_STAGE_FACTS = frozenset(("cli_ask_resolved", "confined_entrypoint", "codex_features_disabled"))
# ``confined_entrypoint`` の ``source`` が ``path``: 子が親と別の実行環境の doggies で動いた（版が違いうる。#3244）。
CHILD_RUNTIME_DIFFERS = "child_runtime_differs"

_CHAT_FLAGS = ("resumed", "rebuilt", "titled", "stopped", "history_persisted", "session_id_present", "confined")
_CHAT_NUMBERS = (
    "seconds",
    "journal_seconds",
    "turns",
    "prompt_chars",
    "queued",
    "path_chars",
    "path_limit",
    "errno",
    "turn_count",
    "input_bytes",
    "limit_bytes",
)


def _inspect_chat(records: list[dict]) -> list[dict]:
    """セッションの経過（起動 → ready → 各ターンの送信・完了 → 終了理由）を順に返す。"""
    steps = []
    for record in records:
        event, payload, stage = record.get("event"), record.get("payload", {}), record.get("stage")
        if event not in _CHAT_EVENTS:
            continue
        if not (stage == _CHAT_STAGE or event in _ANY_STAGE_FACTS or (stage == "chat" and event in _BACKEND_FACTS)):
            continue
        step = {"event": event} | _names(payload, _CHAT_EVENTS[event])
        step |= _flags(payload, _CHAT_FLAGS) | _numbers(payload, _CHAT_NUMBERS)
        if event == "preflight_checked":
            # 出した警告は key（機械ラベル）だけを写す。文言は wire の ``preflight_warning`` にある（#2915）。
            step["warnings"] = _name_list(payload.get("warnings"))
        if event == "codex_features_disabled":
            step["features"] = _name_list(payload.get("features"))
        if event == "confined_entrypoint" and payload.get("source") == "path":
            step["warning"] = CHILD_RUNTIME_DIFFERS
        steps.append(step)
    return steps


def _inspect_response_stream(records: list[dict]) -> list[dict]:
    """One summary per streamed response; never copy text or provider identifiers."""
    streams: list[dict] = []
    turn_key = None
    current = None
    for record in records:
        event, payload, stage = record.get("event"), record.get("payload", {}), record.get("stage")
        if stage == "chat-host" and event == "turn_started":
            turn_key = _names(payload, ("turn_key",)).get("turn_key")
        elif stage == "chat" and event == "response_started":
            current = {"started": True, "delta_count": 0, "finished": False}
            if turn_key:
                current["turn_key"] = turn_key
            streams.append(current)
        elif stage == "chat" and current is not None and event == "response_text_delta":
            current["delta_count"] += 1
        elif stage == "chat" and current is not None and event == "response_finished":
            current["finished"] = True
            if payload.get("outcome") in {"completed", "stopped", "failed"}:
                current["outcome"] = payload["outcome"]
            reason = payload.get("reason")
            if isinstance(reason, str) and _FAILURE_REASON.fullmatch(reason):
                current["reason"] = reason
            current = None
        elif stage == "chat-host" and event in {"turn_completed", "turn_failed"}:
            turn_key = None
    return streams


# 一覧・本文・削除・分岐（両犬で共通の ``saved_conversations``・``conversation_history.fork``、Issue #412）。
# ``chats_listed`` は一覧に出した会話の数と読めなかった数。``chat_unreadable`` は履歴か記録を読めず
# ``error`` つきで出した会話（``reason`` は ``history_unreadable`` か ``chat_record_unreadable``、
# ``kind`` は例外の型）。``chat_turns_read`` は返した本文のターン数と、末尾の断片が無く欠けなく返せたか
# （``complete``）。``chat_deleted`` は消した会話と、会話用フォルダを消したパスの形（``folders``）。
# 失敗は ``error``（``kind`` は例外の型、``reason`` は理由の名前。実行中の会話の削除は ``SessionBusy``）。
_RECORD_EVENTS = {
    "chats_listed": ((), ("conversations", "unreadable")),
    "chat_unreadable": (("dog", "chat_key", "reason", "kind"), ()),
    "chat_turns_read": (("chat_key",), ("turns",)),
    "chat_deleted": (("chat_key",), ()),
}
_RECORD_RUN = re.compile(r"^(\d{8}-\d{6})-(?:list-chats|chat-turns|delete-chat|fork-chat)(?:-(\d+))?$")


def _inspect_records(records: list[dict]) -> list[dict]:
    steps = []
    for record in records:
        payload = record.get("payload", {})
        event = record.get("event")
        if event in _RECORD_EVENTS:
            names, numbers = _RECORD_EVENTS[event]
            step = {"event": event} | _names(payload, names) | _numbers(payload, numbers)
            if type(payload.get("complete")) is bool:
                step["complete"] = payload["complete"]
            if event == "chat_deleted":
                step["folders"] = _name_list(payload.get("folders"))
            steps.append(step)
        elif event == "error" and record.get("stage") in {"list-chats", "delete-chat", "chat-turns", "fork-chat"}:
            steps.append(_names(payload, ("reason", "kind")))
    return steps


_INTERACTIVE_EVENTS = {
    "chat_spawned",
    "chat_spawn_failed",
    "chat_ready",
    "chat_exited",
    "stdin_write_failed",
    "stdin_written",
    "close_requested",
    "close_waited",
    "chat_killed",
    "interactive_exit",
    "wire_line_unparsed",
    "wire_line_too_long",
}


def _inspect_interactive(records: list[dict]) -> list[dict]:
    """TUI の子の寿命を読む。本文・argv・stderr は原ログに留める。"""
    steps = []
    for record in records:
        event, payload = record.get("event"), record.get("payload", {})
        if record.get("stage") != "chat-interactive" or event not in _INTERACTIVE_EVENTS:
            continue
        step = {"event": event} | _names(
            payload, ("ended_reason", "reason", "method", "result", "error_type", "message_type", "via")
        )
        step |= _numbers(payload, ("pid", "seconds", "unparsed_lines", "prompt_chars", "length"))
        if type(payload.get("exit_code")) is int:
            step["exit_code"] = payload["exit_code"]
        step |= _flags(payload, ("resumed", "chat_key_present"))
        # ログの関連先は名前だけを公開する。任意の path を読みに行かない。
        child = payload.get("child_runlog_dir")
        if isinstance(child, str) and _CHAT_RUN.fullmatch(Path(child).name):
            step["child_runlog_dir"] = Path(child).name
        steps.append(step)
    return steps


def _inspect_codex_diagnostics(records: list[dict]) -> list[dict]:
    """実効設定と起動失敗を読む。stderr の本文・コマンド・パスは診断へ複写しない。"""
    found = []
    fields = (
        "operation",
        "state",
        "requested_sandbox",
        "requested_approval",
        "effective_sandbox",
        "effective_approval",
        "reason",
        "error_type",
        "source",
        "shell",
    )
    for record in records:
        event = record.get("event")
        if event not in ("codex_thread_settings", "codex_execution_diagnostic"):
            continue
        payload = record.get("payload", {})
        found.append(
            {"event": event}
            | _names(payload, fields)
            | _flags(payload, ("network_access",))
            | _numbers(payload, ("os_error_code",))
        )
    return found


def _inspect_answer_correlation(records: list[dict]) -> dict:
    """答えの turn の特定（#2463）: 読み飛ばした通知ターンと、prompt の replay が来なかった turn の数。"""
    counts = {}
    for event, field in (
        ("notification_turn_skipped", "notification_turns_skipped"),
        ("prompt_replay_missing", "prompt_replays_missing"),
    ):
        count = sum(record.get("event") == event for record in records)
        if count:
            counts[field] = count
    return counts


def _numbers(payload: dict, fields: tuple[str, ...]) -> dict:
    return {field: payload[field] for field in fields if amount(payload.get(field)) is not None}


def _names(payload: dict, fields: tuple[str, ...]) -> dict:
    return {
        field: payload[field]
        for field in fields
        if isinstance(payload.get(field), str) and _DIAGNOSTIC_NAME.fullmatch(payload[field])
    }


def _name_list(value: object) -> list[str]:
    """名前の一覧のうち、名前の形をしたものだけ（警告の key・切った機能の名前など）。"""
    return [
        item
        for item in (value if isinstance(value, list) else [])
        if isinstance(item, str) and _DIAGNOSTIC_NAME.fullmatch(item)
    ]


_CONTEXT_NUMBERS = ("total_tokens", "max_tokens", "raw_max_tokens", "percentage", "auto_compact_threshold")


def _flags(payload: dict, fields: tuple[str, ...]) -> dict:
    return {field: payload[field] for field in fields if isinstance(payload.get(field), bool)}


def _inspect_context(records: list[dict]) -> dict:
    """chat stage の文脈量（最後の ``context_usage``）と圧縮の発生を、数値と名前だけで返す（#2667）。"""
    report: dict = {}
    compactions = []
    for record in records:
        if record.get("stage") != "chat":
            continue
        payload, event = record.get("payload", {}), record.get("event")
        if event == "context_usage":
            usage: dict = {"available": payload.get("available") is True}
            usage |= _numbers(payload, _CONTEXT_NUMBERS)
            usage |= _names(payload, ("model", "cause", "auto_compact")) | _flags(payload, ("auto_compact_enabled",))
            dropped = payload.get("dropped_fields")
            if isinstance(dropped, list) and dropped:
                usage["dropped_fields"] = [name for name in dropped if isinstance(name, str)][:20]
            report["context_usage"] = usage
        elif event == "context_compacted":
            compactions.append(_names(payload, ("trigger",)) | _numbers(payload, COMPACTION_NUMBERS))
    if compactions:
        report["context_compactions"] = compactions
    return report


_RETRY_NUMBERS = ("attempt", "max_attempts", "retry_delay_ms", "waited_ms", "http_status")


def _inspect_retries(records: list[dict]) -> list[dict]:
    """provider の再試行の知らせ（#3103）を、時刻・回数・原因の分類だけで返す。"""
    retries = []
    for record in records:
        if record.get("event") != "turn_retrying":
            continue
        payload = record.get("payload", {})
        retry = {"ts": record["ts"]} if isinstance(record.get("ts"), str) and len(record["ts"]) <= 40 else {}
        retries.append(retry | _names(payload, ("cause", "provider_cause")) | _numbers(payload, _RETRY_NUMBERS))
    return retries


def _inspect_summary(summary: dict) -> dict:
    if not isinstance(summary, dict):
        raise ValueError("husky_log_invalid_summary")
    report = {}
    status = summary.get("status")
    if status not in ("running", "completed", "failed"):
        raise ValueError("husky_log_invalid_status")
    report["status"] = status
    # A dog-level named error takes precedence over the enclosing SystemExit.
    kind = summary.get("error_type")
    if isinstance(kind, str) and _DIAGNOSTIC_NAME.fullmatch(kind):
        report["error_type"] = kind
    for field in ("error", "error_message"):
        value = summary.get(field)
        if isinstance(value, str) and _FAILURE_REASON.fullmatch(value):
            report["error"] = value
            break
    return report


def _inspect_chat_title(records: list[dict]) -> list[dict]:
    """タイトルの採否と拒否規則だけを表示する（#2497）。生成値は表示しない。

    Husky は新規会話の最初の依頼が履歴に残った後に 1 回だけ要約する（#182）。#174〜#182 の間の RunLog には現れない。
    """
    return [
        _names(record.get("payload", {}), ("reason", "validation_keyword", "error_type"))
        for record in records
        if record.get("event") == "resource" and record.get("payload", {}).get("component") == "chat_title"
    ]


def _pdf_phase_times(payload: dict) -> dict:
    phases: dict = {}
    values = payload.get("phases", {})
    if isinstance(values, dict):
        for phase in ("prepare", "preflight", "render", "validate", "publish"):
            value = values.get(phase)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
                phases[phase] = value
    return phases


def _pdf_font_diagnostics(payload: dict) -> dict:
    from doggies.services.husky_markdown_pdf import safe_font_checks

    if "font_checks" not in payload:
        return {}
    try:
        return {"font_checks": safe_font_checks(payload["font_checks"])}
    except ValueError:
        return {"font_diagnostics_error": "pdf_font_diagnostics_invalid"}


def _pdf_lines_and_degraded(payload: dict) -> dict:
    from doggies.services.husky_markdown_pdf import safe_lines_and_degraded

    try:
        return safe_lines_and_degraded(payload)
    except ValueError:
        return {"degraded_error": "pdf_degraded_invalid"}


def _inspect_pdf(records: list[dict]) -> dict:
    """Read only safe metadata from the fixed PDF command protocol."""
    result: dict = {}
    phases: dict = {}
    for record in records:
        if record.get("event") not in ("pdf_start", "pdf_phase", "pdf_worker", "pdf_result"):
            continue
        payload = record.get("payload", {})
        result.update(_pdf_font_diagnostics(payload))
        result.update(_pdf_lines_and_degraded(payload))
        for field in ("method", "reason", "failed_phase", "font", "error_type"):
            value = payload.get(field)
            if isinstance(value, str) and _DIAGNOSTIC_NAME.fullmatch(value):
                result[field] = value
        for field in ("worker_seconds", "total_seconds", "timeout_seconds", "pages", "images", "exit_code"):
            value = payload.get(field)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                result[field] = value
        phases.update(_pdf_phase_times(payload))
        phase, seconds = payload.get("phase"), payload.get("seconds")
        if (
            phase in ("prepare", "publish")
            and isinstance(seconds, (int, float))
            and not isinstance(seconds, bool)
            and math.isfinite(seconds)
            and seconds >= 0
        ):
            phases[phase] = seconds
    if phases:
        result["phases"] = phases
    return result


def _consulting_env_drops(value: object) -> dict:
    if not isinstance(value, list):
        return {}
    return {
        "dropped_env": [
            name for name in value if isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name)
        ]
    }


#: run の要約に上げる項目（最後の値が勝つ）。``skill_version`` は内蔵版（#2890）、
#: ``plugin_version`` 以下は plugin 時代の記録。``rhodopsin_lookup`` は子の中で rhodopsin を探した結果
#: （found / not_on_path / launch_failed / version_failed。#2933）。
_CONSULTING_IDENTITY = (
    "skill",
    "skill_version",
    "plugin_version",
    "revision",
    "revision_source",
    "renderer",
    "reason",
    "rhodopsin_lookup",
)


def _inspect_memory_mcp(records: list[dict]) -> dict:
    """Codex の共有メモリの道具（書ける MCP）に接続できたか（#3682）。最後の turn の値を返す。

    ``reason`` が ``ready`` 以外なら会話は始まらない（シェルに戻さない）。``tools_error`` は返さない。
    """
    found: dict = {}
    for record in records:
        if record.get("event") == "codex_memory_mcp_status":
            payload = record.get("payload", {})
            found = {key: payload[key] for key in ("state", "reason") if isinstance(payload.get(key), str)}
    return found


def _inspect_consulting(records: list[dict]) -> dict:
    """Only bounded identity/phase metadata, never slide text or values."""
    result: dict = {}
    phases = []
    for record in records:
        payload = record.get("payload", {})
        if record.get("event") != "resource" or payload.get("component") != "consulting_slides":
            continue
        phase = {}
        for field in (*_CONSULTING_IDENTITY, "kind", "pattern", "decision", "exception"):
            value = payload.get(field)
            if isinstance(value, str) and _DIAGNOSTIC_NAME.fullmatch(value):
                phase[field] = value
                if field in _CONSULTING_IDENTITY:
                    result[field] = value
        stage = record.get("stage")
        if stage in ("prepare", "draw", "render", "validate", "publish", "stop", "chat"):
            phase["stage"] = stage
        for field in ("slides", "images", "warnings", "errors", "duration_ms"):
            value = payload.get(field)
            if type(value) is int and value >= 0:
                phase[field] = value
        phase.update(_consulting_env_drops(payload.get("dropped_env")))
        phases.append(phase)
    if phases:
        result["phases"] = phases
    return _with_rhodopsin_reason(result)


def _with_rhodopsin_reason(result: dict) -> dict:
    """檻の中のスキルは「PATH に無い／動かない」までしか分からない。原因の区別（not_built 等）は host の
    **doctor を実行した今の**状態から ``rhodopsin_now`` として添える（記録の値ではない。#2890 の意思決定 7・10。
    語は doctor env と同じ）。直っていれば ``ready``。直っていなければ直し方（``rhodopsin_hint``。preflight の
    remedy と同じ綴り）も添える。スキルは利用者にこれを見るよう伝える。"""
    from doggies.commands.husky.preflight import RHODOPSIN_UNAVAILABLE

    if result.get("reason") == RHODOPSIN_UNAVAILABLE:
        from doggies.services.husky_office import rhodopsin_setup_hint
        from doggies.services.husky_rhodopsin import rhodopsin_unavailable_reason

        reason = rhodopsin_unavailable_reason()
        result["rhodopsin_now"] = reason or "ready"
        if reason is not None:
            result["rhodopsin_hint"] = rhodopsin_setup_hint()
    return result


def inspect_run(project: Path, run: Path) -> dict:
    """Return lifecycle, named failures and recovery hints without reading customer content."""
    report: dict = {"run": run.name}
    try:
        # Read summary first, so missing/corrupt events cannot erase a recorded failure.
        report.update(_inspect_summary(json.loads(read_log(project, run / "summary.json"))))
        records = read_events(project, run)
        sections = (
            ("stops", _inspect_stops),
            ("user_stop", _inspect_user_stop),
            ("chat", _inspect_chat),
            ("response_stream", _inspect_response_stream),
            ("turn_observations", _inspect_turn_observations),
            ("retries", _inspect_retries),
            ("codex_diagnostics", _inspect_codex_diagnostics),
            ("chat_records", _inspect_records),
            ("interactive", _inspect_interactive),
            ("chat_title", _inspect_chat_title),
            ("pdf", _inspect_pdf),
            ("consulting_slides", _inspect_consulting),
            ("memory_mcp", _inspect_memory_mcp),
        )
        for field, inspect in sections:
            found = inspect(records)
            if found:
                report[field] = found
        report.update(_inspect_answer_correlation(records))
        report.update(_inspect_context(records))
        if report["status"] == "running":
            if _PDF_RUN.fullmatch(run.name):
                incomplete = "pdf_run_incomplete"
            elif _CHAT_RUN.fullmatch(run.name):
                incomplete = "chat_run_incomplete"  # 子が close を経ずに死んだ（kill / クラッシュ）
            else:
                incomplete = "run_incomplete"
            report.setdefault("error", incomplete)
        return report
    except json.JSONDecodeError:
        report["log_error"] = "husky_log_invalid_json"
    except (OSError, ValueError) as exc:
        report["log_error"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    return report


def _has_failure(result: dict) -> bool:
    return bool(
        result.get("status") != "completed"
        or "error" in result
        or "log_error" in result
        or result.get("stops")
        or any(step.get("warning") == CHILD_RUNTIME_DIFFERS for step in result.get("chat", []))
        or any(
            step.get("reason") in {"blocked_by_policy", "create_process_as_user_failed", "exec_command_failed"}
            for step in result.get("codex_diagnostics", [])
        )
    )


def _desktop_chat_diagnostics(project: Path, directory: Path | None = None) -> list[dict]:
    """Read only this project's host lifecycle; never copy prompts, stderr or tokens."""
    from doggies.services.desktop_applog import app_log_dir

    root = directory or app_log_dir()
    pattern = re.compile(r"conversation ([a-z_]+) dog=husky job_id=" + re.escape(str(project)) + r":[^ ]+ (.*)")
    steps = []
    for path in sorted(root.glob("doggies-desktop*.log"), key=lambda p: p.stat().st_mtime_ns):
        try:
            with path.open("rb") as stream:
                stream.seek(max(0, path.stat().st_size - 512 * 1024))
                text = stream.read().decode("utf-8", errors="replace")
        except OSError:
            steps.append({"event": "desktop_log_unreadable"})
            continue
        for line in text.splitlines():
            match = pattern.search(line)
            if match is None or match[1] not in {
                "spawned",
                "spawn_failed",
                "capacity_refused",
                "backend_changed",
                "stdin_queued",
                "stdin",
                "state",
                "exited",
                "wait_failed",
                "close_requested",
                "killed",
                "stdout_failed",
                "invalid_stdout",
                "mismatched_turn",
            }:
                continue
            steps.append(_desktop_chat_step(project, match))
    return steps[-100:]


def _desktop_chat_step(project: Path, match: re.Match[str]) -> dict:
    """Keep bounded lifecycle metadata and omit free-form messages."""
    event, body = match[1], match[2]
    step: dict = {"event": event}
    for field, allowed in {
        "connection": {"starting", "ready", "closing", "closed"},
        "turn_status": {"none", "submitted", "streaming", "ready", "error"},
        "reason": {
            "idle",
            "capacity",
            "user",
            "app_exit",
            "app_exit_timeout",
            "close_timeout",
            "stop_timeout",
            "stdin_failed",
            "wait_failed",
            "backend_changed",
        },
        "command": {"prompt", "stop", "close"},
        # 会話のジョブが別の接続先で残っていたときの Desktop の判断（Issue #435）
        "from": {"claude", "codex"},
        "to": {"claude", "codex"},
        "action": {"replace", "close", "refused_busy"},
        "ok": {"true", "false"},
    }.items():
        value = re.search(r"(?:^| )" + field + r'="?([a-z_]+)', body)
        if value and value[1] in allowed:
            step[field] = value[1]
    for field in ("pid", "generation", "limit"):
        number = re.search(r"(?:^| )" + field + r"=(\d+)(?: |$)", body)
        if number:
            step[field] = int(number[1])
    status = re.search(r"status=(exit status: -?\d+|signal: \d+(?: \([A-Z0-9]+\))?)", body)
    if status:
        step["status"] = status[1]
    runlog = re.search(r"(?:^| )runlog=([^ ]+)", body)
    if runlog:
        path = Path(runlog[1])
        if path.parent == project / ".doggies/logs/husky" and re.fullmatch(
            r"[0-9]{8}-[0-9]{6}-chat(?:-[0-9]+)?", path.name
        ):
            step["runlog"] = path.name
    return step


def run_doctor(dir: str, *, limit: int = 5, json_output: bool = False) -> int:
    """Inspect recent chat runs; preserve diagnostics in one ordinary RunLog."""
    project = Path(dir).resolve()
    if not project.is_dir():
        raise ValueError("project_directory_missing")
    candidates = []
    for run in (project / ".doggies/logs/husky").glob("*"):
        match = (
            _PDF_RUN.fullmatch(run.name)
            or _CONSULTING_RUN.fullmatch(run.name)
            or _INTERACTIVE_RUN.fullmatch(run.name)
            or _CHAT_RUN.fullmatch(run.name)
            or _RECORD_RUN.fullmatch(run.name)
        )
        if match is not None and run.is_dir():
            candidates.append(((match[1], int(match[2] or 1)), run))
    ordered = [run for _, run in sorted(candidates, reverse=True)]
    runs = ordered[:limit]
    report = [inspect_run(project, run) for run in runs]
    desktop = _desktop_chat_diagnostics(project)
    with RunLog(cwd=project, dog="husky", run_kind="doctor") as log:
        log.write_summary(
            check_type="husky_run"
            if any(_PDF_RUN.fullmatch(run.name) or _CONSULTING_RUN.fullmatch(run.name) for run in runs)
            else "chat_run",
            run_count=len(report),
            error_count=sum(_has_failure(result) for result in report),
        )
    console = Console(highlight=False)
    if json_output:
        console.print_json(data={"runs": report} | ({"desktop_chats": desktop} if desktop else {}))
    else:
        for result in report:
            console.print(json.dumps(result, ensure_ascii=False))
        if desktop:
            console.print(json.dumps({"desktop_chats": desktop}, ensure_ascii=False))
        if not report:
            console.print("Huskyの実行記録がありません。")
    return int(not report or any(_has_failure(result) for result in report))
