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
from doggies.services.runlog import RunLog

_PDF_RUN = re.compile(r"(\d{8}-\d{6})-markdown-to-pdf(?:-(\d+))?\Z")
_CONSULTING_RUN = re.compile(r"(\d{8}-\d{6})-consulting-slides(?:-(\d+))?\Z")
# 現役の端末対話driverの寿命ログ。
_INTERACTIVE_RUN = re.compile(r"(\d{8}-\d{6})-chat-interactive(?:-(\d+))?\Z")
# 会話ごとに 1 本の会話プロセス（#2684。run の種類は ``chat``、#3461）。1 プロセス = 1 run で、ターンは
# ``turn_key`` で区切る。``-chat-interactive``・``-chat-cleanup`` には一致しない（末尾は通し番号だけを許す）。
# 改名前の ``-session`` の run は読まない（#3461 で受け入れ済み）。
_CHAT_RUN = re.compile(r"(\d{8}-\d{6})-chat(?:-(\d+))?\Z")
# メンションへの答え（#177）。``input`` は host が拾った記録、``answer`` は檻の中で答えた記録。
_MENTION_RUN = re.compile(r"(\d{8}-\d{6})-mention-(?:input|answer|reply)(?:-(\d+))?\Z")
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


def read_log(project: Path, path: Path) -> str:
    if not path.resolve().is_relative_to(project.resolve()):
        raise ValueError("log_outside_project")
    return path.read_text(encoding="utf-8")


def read_events(project: Path, run: Path) -> list[dict]:
    records = [json.loads(line) for line in read_log(project, run / "events.jsonl").splitlines() if line.strip()]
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

_CHAT_FLAGS = ("resumed", "titled", "stopped", "history_persisted", "session_id_present", "confined")
_CHAT_NUMBERS = (
    "seconds",
    "journal_seconds",
    "turns",
    "prompt_chars",
    "queued",
    "path_chars",
    "path_limit",
    "errno",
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


_RECORD_DIAGNOSTICS = frozenset(
    {
        "chat_record_unreadable",
        "chat_record_invalid_name",
        "chat_turn_unreadable",
        "chat_turn_write_failed",
        # 会話一覧の索引（#173）。``chat_index_ready`` は ``mode``（``initial`` / ``rebuild`` / ``incremental``）と
        # 読み足した・落とした・読めなかったターンの数を持つ。
        "chat_index_ready",
        "chat_index_unreadable",
        "chat_index_write_failed",
        "chat_delete_started",
        "chat_delete_turn",
        "chat_delete_provider",
        "chat_delete_completed",
        "resume_snapshot_saved",
        "resume_snapshot_unavailable",
        "resume_snapshot_write_failed",
        "resume_snapshot_restored",
        "resume_snapshot_restore_failed",
        # 会話のプロセスの終了後に host が会話用フォルダを片付けた結果（#3364、run は ``chat-cleanup``）。
        # ``conversation_tmp_kept`` は消さなかった理由を ``failure_reason`` に持つ（``chat_busy`` /
        # ``resume_snapshot_missing`` / ``resume_snapshot_stale`` / ``provider_transcript_missing`` など）。
        "conversation_tmp_removed",
        "conversation_tmp_kept",
        "conversation_tmp_remove_failed",
    }
)
_RECORD_RUN = re.compile(r"^(\d{8}-\d{6})-(?:list-chats|chat-turns|delete-chat|chat-cleanup)(?:-(\d+))?$")


def _inspect_records(records: list[dict]) -> list[dict]:
    steps = []
    for record in records:
        payload = record.get("payload", {})
        if record.get("event") == "resource" and payload.get("reason") in _RECORD_DIAGNOSTICS:
            steps.append(
                _names(payload, ("reason", "chat_key", "turn_key", "error_type", "failure_reason", "mode"))
                | _numbers(payload, ("turn_count", "read_count", "dropped_count", "unreadable_count"))
            )
        elif record.get("event") == "error" and record.get("stage") in {"delete-chat", "chat-turns"}:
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


_MENTION_FIELDS = {
    "mention_answer_input": ("connector", "status", "found", "taken", "skipped"),
    "mention_answer_rejected": ("step", "reason"),
    # 道具の照合で止めた記録だけ（ほかの理由は stops に出る）
    "backend_failure": ("reason", "unexpected", "missing", "tools_reported"),
    # 送る・捨てる（#177 第 3 段）。status が空なら行わなかった
    "mention_reply": ("connector", "mention", "action", "status", "reason", "error", "edited", "chars", "elapsed_ms"),
    "mention_answer": (
        *("mention", "backend", "outcome", "reason", "error", "attempts", "thread_messages", "question_chars"),
        *("tool_calls", "tool_refused", "tool_unreadable", "sources", "answer_chars", "elapsed_ms"),
    ),
}
#: 理由ごとの次の手。``question_`` / ``answer_`` で始まる理由は、検査に 2 回外れたもの（``mention_answer_rejected``）。
_MENTION_NEXT = {
    "no_connector": "能力 mentions を提供する connector を入れる（doggies connector add）",
    "no_user_id": "自分のチャットの ID を connector の設定 user_id に入れる",
    "connect_failed": "LLM につながっていない。回数には数えず、次の実行でもう一度答える。backend_failure を見る",
    "auth_required": "LLM にログインし直す。回数には数えず、次の実行でもう一度答える",
    "unexpected_tools": (
        "backend_failure の unexpected が余分に見えた道具、missing が見えなかった道具。tools_reported が false なら、"
        "CLI が一覧を知らせていない。Claude CLI の版と利用者の設定を確かめる"
    ),
    "mention_changed": "host が確かめた後に、メンションのファイルが変わったか読めなくなった。同期の状態を確かめる",
    "store_failed": "答えを案件に書けなかった。空き容量・権限・リンクを確かめる（error が例外の型）",
    "interrupted": "前の実行が途中で落ちた。1 回と数え、次の実行でもう一度答える",
    "unconfirmed": "送れたか分からない。自動では送り直さない。error を見て、チャットで届いたかを確かめる",
    "already_handled": "もう送ったか捨てた。二重の返事を防いだ（正しい動き）",
    "gave_up": "2 回失敗したので、もう答えない。前の run の mention_answer の reason を見る",
    "timeout": "LLM の応答が時間内に返らなかった。tool_calls が多ければ資料を探し続けている",
}


def _inspect_mentions(records: list[dict]) -> list[dict]:
    """メンションを拾ってから下書きを置くまで（#177）。本文・名前・ID は記録に無い。

    ``skipped`` は外した理由ごとの数: ``answered`` = 応えた、``gave_up`` = 2 回失敗、``expired`` = 24 時間より前、
    ``others`` = 本人でない、``wrong_name``・``invalid``・``link`` = 受け取った物ではない、``answer_unreadable`` =
    答えのファイルが読めない。``tool_unreadable`` は、開けずに飛ばしたファイルとフォルダの延べ数（同じ物も、
    道具を呼ぶたびに数える）。
    ``tool_refused`` は LLM が読もうとして断った理由ごとの数。``not_allowed`` が多ければ、
    見せない場所（関係者の評価・案件の外など）へ誘導された疑いがある。
    """
    found = []
    for record in records:
        fields = _MENTION_FIELDS.get(str(record.get("event")))
        if fields is None:
            continue
        payload = record.get("payload", {})
        if record["event"] == "backend_failure" and payload.get("reason") != "unexpected_tools":
            continue
        step = {"event": record["event"], **{key: payload[key] for key in fields if payload.get(key) is not None}}
        if record["event"] != "mention_answer_rejected":
            hint = _MENTION_NEXT.get(str(payload.get("reason") or payload.get("status")))
            step |= {"next": hint} if hint else {}
        found.append(step)
    return found


def _is_quiet_mention_check(project: Path, run: Path) -> bool:
    """拾う物が無かったか、答える側の run に続いた ``mention-input``。1 分ごとに増えうるので、最新の 1 回だけ並べる。"""
    if "-mention-input" not in run.name:
        return False
    try:
        return json.loads(read_log(project, run / "summary.json")).get("status") == "completed"
    except (OSError, ValueError, AttributeError):
        return False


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
            ("mentions", _inspect_mentions),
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


#: Desktop の見回り（#177）の 1 行。案件の名前は載らないので、ほかの案件の分も混ざる。
_MENTION_LINE = re.compile(r"^(.*?)desktop_lifecycle (\{.*\"event\":\"husky_mentions\".*\})\s*$")
_MENTION_DESKTOP_NEXT = {
    "not_configured": "その案件にはチャットの設定が無いので、見回りも画面の表示もしていない（正しい動き）",
    "blocked": "設定を直すまで見に行かない。理由は同じ時刻の RunLog の connector_mentions。直したら「もう一度試す」",
    "failed": "間隔を倍に延ばして（最長 15 分）続ける。理由は同じ時刻の RunLog の connector_mentions か mention_answer",
    "no_result": "終わりの行が来ないまま終わったか、起動できなかった。同じ時刻の [husky answer-mentions] の行を見る",
}


#: 使えないファイルだけが理由の回は RunLog を残さないので、理由の見方を示す。
_MENTION_UNUSABLE_NEXT = (
    "at の時点で、使えないメンションのファイルがあった。`doggies husky answer-mentions <案件>` を 1 回実行し、"
    "RunLog の mention_answer_input の skipped で理由ごとの数を見る"
)


def _desktop_mention_diagnostics(directory: Path | None = None) -> dict:
    """Desktop が 1 分ごとに見に行った記録。何も無い回は RunLog が無いので、数と最後の時刻だけを出す。"""
    from doggies.services.desktop_applog import app_log_dir

    quiet, last_quiet = 0, ""
    unusable: dict = {}
    steps: list[dict] = []
    for path in sorted((directory or app_log_dir()).glob("doggies-desktop*.log"), key=lambda p: p.stat().st_mtime_ns):
        try:
            with path.open("rb") as stream:
                stream.seek(max(0, path.stat().st_size - 512 * 1024))
                lines = stream.read().decode("utf-8", errors="replace").splitlines()
        except OSError:
            continue  # 読めないことは desktop_chats に出る
        for line in lines:
            if (match := _MENTION_LINE.match(line)) is None:
                continue
            try:
                fields = json.loads(match[2])
            except ValueError:
                continue
            stamp = match[1].strip()
            if fields.get("mention_action") == "checked":
                # 行に案件の名前は無いので、0 件の回（ほかの案件かもしれない）では消さず、最後にあった時刻を出す
                if count := fields.get("unusable_count"):
                    unusable = {"count": count, "at": stamp, "next": _MENTION_UNUSABLE_NEXT}
            if fields.get("mention_outcome") == "quiet":
                quiet, last_quiet = quiet + 1, stamp
                continue
            hint = _MENTION_DESKTOP_NEXT.get(str(fields.get("mention_outcome")))
            steps.append({"at": stamp, **fields, **({"next": hint} if hint else {})})
    if not quiet and not steps:
        return {}
    return {"quiet_checks": quiet, "last_quiet": last_quiet, "steps": steps[-20:]} | (
        {"unusable": unusable} if unusable else {}
    )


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
        },
        "command": {"prompt", "stop", "close"},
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
    candidates: list[tuple[tuple[str, int], Path]] = []
    quiet: list[tuple[tuple[str, int], Path]] = []
    for run in (project / ".doggies/logs/husky").glob("*"):
        match = (
            _PDF_RUN.fullmatch(run.name)
            or _CONSULTING_RUN.fullmatch(run.name)
            or _INTERACTIVE_RUN.fullmatch(run.name)
            or _CHAT_RUN.fullmatch(run.name)
            or _RECORD_RUN.fullmatch(run.name)
            or _MENTION_RUN.fullmatch(run.name)
        )
        if match is not None and run.is_dir():
            row = ((match[1], int(match[2] or 1)), run)
            (quiet if _is_quiet_mention_check(project, run) else candidates).append(row)
    candidates += sorted(quiet)[-1:]
    ordered = [run for _, run in sorted(candidates, reverse=True)]
    runs = ordered[:limit]
    report = [inspect_run(project, run) for run in runs]
    desktop = {"desktop_chats": _desktop_chat_diagnostics(project), "desktop_mentions": _desktop_mention_diagnostics()}
    desktop = {key: value for key, value in desktop.items() if value}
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
        console.print_json(data={"runs": report} | desktop)
    else:
        for result in report:
            console.print(json.dumps(result, ensure_ascii=False))
        if desktop:
            console.print(json.dumps(desktop, ensure_ascii=False))
        if not report:
            console.print("Huskyの実行記録がありません。")
    return int(not report or any(_has_failure(result) for result in report))
