# pylint: disable=too-many-lines
"""``StageBackend`` implementation backed by ``openai-codex`` Python SDK.

How a turn flows (mirrors ``ClaudeBackend`` deliberately):

1. The dog adapter builds a ``_StageContext`` from the resolved profile
   (cwd / model / system_prompt path / extra_args / env) and calls
   ``factory.resolve(spec, ctx=ctx, backend_name="codex")`` to get a
   ``CodexBackend``. The factory rejects stages that declare
   ``requires_claude_code_settings_hooks=True`` (Codex cannot reproduce
   Claude Code's ``PreToolUse`` Bash-hook interceptor); the
   ``--ignore-capabilities`` escape hatch downgrades that to a warning.
   ``requires_skill_discovery`` is **not** gated — Codex auto-discovers
   ``.agents/skills/`` natively (see the ``requires_skill_discovery``
   row in the configuration mapping below).
2. ``async with backend as be:`` opens an ``AsyncCodex`` connection and
   starts a thread with ``thread_start`` or resumes one with ``thread_resume``
   (carrying the resolved ``developer_instructions`` / ``sandbox`` /
   ``approval_mode``; ``ephemeral`` applies to new threads only).
3. ``await be.turn(prompt)`` calls ``thread.turn`` and keeps the turn handle
   so ``interrupt()`` can reach it (#2727).  A stage with the Codex
   execution-safety contract adds a per-client notification tee so root and
   descendant usage can be aggregated, and a stop interrupts the whole tree,
   while the root result stream is collected.
4. ``__aexit__`` closes the ``AsyncCodex`` connection.

Behavioural differences from ``ClaudeBackend`` worth knowing:

- **Codex 自身の sandbox と承認は使わない**: 届く範囲を決めるのは doggies の confinement だけで、Codex は
  その中で尋ねずに実行する（``Sandbox.full_access`` ＋ ``ApprovalMode.deny_all``。詳細は下の対応表）。
  hook が無いので ``PermissionPolicy.evaluate_bash`` は適用されず、RunLog の ``permission_decision`` は
  Claude だけの語彙。CodexBackend は ``tool_use`` / ``tool_result``（``is_error`` は ``exit_code`` から）を残し、
  confinement が止めた操作はそのエラー文で読む。
- **``set_model`` is per-turn override**: ``AsyncThread`` has no
  ``set_model`` equivalent — instead ``thread.turn`` accepts a per-call
  ``model=`` override. ``CodexBackend.set_model`` stores the override and
  applies it on the next ``turn()`` so a mid-session model switch keeps
  working.
- **One-shot vs persistent**: ``ephemeral`` flag on ``thread_start``
  controls disk persistence. The backend wires it from
  ``StageSpec.requires_persistent_conversation`` so stages such as Husky
  chat can resume the same thread in a later process.

Configuration mapping (PoC-confirmed, refinement tracked under #447):

- ``PermissionPolicy`` / ``StageSpec.permission_mode`` → 全 stage で ``Sandbox.full_access`` ＋
  ``ApprovalMode.deny_all``（承認を尋ねない ``never``）。Codex の sandbox は doggies の檻の中では起動できず
  （macOS の seatbelt。#2943）、Windows では管理者権限なしだと project 内の読み書きも通さない（#3334）。
  sandbox を残すと、起動できないコマンドや MCP の呼び出しが「承認が要る操作」になり、``never`` では拒否、
  審査 AI ではその判断が実行の可否を決める。``full_access`` では承認が要る操作が生じない。
  「shell を使わない」「読むだけ」という stage の宣言は、Codex では shell の書き込みを止めない。
- ``ctx.output_schema()`` → ``thread.turn(output_schema=...)``: the provider-
  neutral schema accessor on ``StageContext`` (Issue #452) returns a dict
  or None. Codex ``thread.turn`` consumes it directly.
- ``requires_skill_discovery``: Codex auto-discovers project skills from
  ``.agents/skills/`` (same ``SKILL.md`` format as Claude Code's
  ``.claude/skills/``). The command injects skills to the backend-resolved
  root via ``assets.skills_root_subdir`` so Codex picks them up natively —
  no in-prompt hint or factory gate is needed.
- ``StageSpec.skill_names`` → ``thread_start(config={"skills": {"config": [...]}})``:
  犬の可視範囲を自犬の ``core/skills/{dog}/`` へ絞る (#1483 の Codex 側 = #1490)。
  ``thread_start`` に allow-list 引数は無いが ``config`` が per-thread の config
  override で、Codex config の ``skills.config`` が per-skill の enable/disable を
  持つ。よって ``skills/list`` で discover 済みの全 skill から自犬 leaf を引いた
  差集合を ``enabled: false`` で列挙する = allow-list と等価。詳細は
  ``_skills_deny_config``。
- ``execution_limits.max_model_responses`` + ``subagents.max_concurrent`` →
  adapter-owned all-tree response observation and Codex multi-agent v2's native
  active-thread ceiling. Provider-private SDK seams are probed before
  ``thread_start`` and fail loudly if the pinned contract drifts.
- ``subagents.max_depth`` / ``subagents.max_total`` → the same observer counts
  spawn notifications (``subAgentActivity`` started on the parent's thread) and
  stops the whole tree once a spawn beyond the limit is observed.  The spawn is
  observed after it happened, not refused; v2 ignores ``agents.max_depth`` (#3680).
"""

from __future__ import annotations

from doggies.services.llm.model_settings import ModelSelection, resolve_model

import asyncio
import base64
import json
import os
import re
import shutil
import stat
import time
import weakref
from collections import deque
from collections.abc import Sequence
from contextlib import aclosing
from dataclasses import replace as dataclass_replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, NoReturn, cast

from doggies.paths import is_link
from doggies.services.llm.ports import ExternalTool

from doggies.domain.common.permissions import (
    DefaultBashDenyPolicy,
    NoBashPolicy,
    ReadOnlyBashPolicy,
)
from doggies.domain.common.ports import (
    EVENT_SESSION_ID,
    StageBackend,
    StageContext,
    ToolResult,
    ToolUse,
    TurnImage,
    TurnMetrics,
    TurnResult,
)
from doggies.services.llm.backend import (
    BackendFailure,
    EntrySkillGate,
    REASON_CLI_VERSION_UNSUPPORTED,
    REASON_CONNECT_FAILED,
    REASON_INVALID_LIFECYCLE,
    REASON_PROVIDER_ERROR,
    REASON_PROVIDER_RATE_LIMITED,
    REASON_PROVIDER_SPEND_LIMIT,
    REASON_STREAM_INVALID,
    REASON_RUNTIME_UNSUPPORTED,
    REASON_SHUTDOWN_UNVERIFIED,
    REASON_UNEXPECTED_INTERRUPT,
    ProviderSpendLimit,
    ResumeStateMissing,
    TurnAuthenticationRequired,
    TurnBudgetExhausted,
    TurnErrorResult,
    TurnTransportError,
)
from doggies.services.llm import auth_relay, codex_credentials
from doggies.services.llm.backend.codex_memory import SERVER as MEMORY_SERVER, memory_mcp_config
from doggies.services.llm.auth import looks_like_auth_error
from doggies.services.llm.hints import capped_fields
from doggies.services.llm.hints import recorded_hint as record_hint
from doggies.services.llm.response_stream import ResponseStream, ResponseStreamError
from doggies.services.llm.runlog_bridge import (
    record_backend_failure,
    record_execution_limits,
    record_prompt_sent,
    record_resume_state_missing,
    record_skill_invoked,
    record_skill_unresolved,
    record_turn_execution_stopped,
    record_turn_interrupted,
    record_context_compacted,
    record_turn_retrying,
    split_spec_name,
    starts_with_skill_failure,
)

if TYPE_CHECKING:
    from doggies.services.llm.ports import StageSpec


# Policy classes a stage may declare when it runs on the Codex backend. The
# factory imports this tuple to capability-check ``StageSpec.permission_policy``
# at startup. Codex applies none of them to its shell (see the module docstring).
CODEX_SUPPORTED_POLICIES: tuple[type, ...] = (
    NoBashPolicy,
    DefaultBashDenyPolicy,
    ReadOnlyBashPolicy,
)


# 「線が切れた」ことを示す表層メッセージ（``_augment_turn_error`` が ``TurnTransportError`` へ翻訳する）。
# 2026-08-10 / 08-13 の実事故で観測した綴り。SDK は websocket / SSE いずれの断も前者に丸める。
_TRANSPORT_ERROR_MARKERS: tuple[str, ...] = (
    "stream disconnected before completion",
    "error sending request for url",
)

# ``willRetry`` の ``error`` 通知の ``codexErrorInfo`` → 共通の再試行原因（#3103）。
_RETRY_CAUSES: dict[str, str] = {
    "responseStreamDisconnected": "connection",
    "responseStreamConnectionFailed": "connection",
    "httpConnectionFailed": "connection",
    "rateLimitExceeded": "rate_limit",
    "usageLimitExceeded": "rate_limit",
    "serverOverloaded": "server_error",
    "internalServerError": "server_error",
    "unauthorized": "auth",
}
# 回数は構造化されておらず、文（"Reconnecting... 2/5 ..."）にだけある。この形のときだけ数を取り出し、文は残さない。
_RETRY_COUNT = re.compile(r"Reconnecting\.\.\. (\d+)/(\d+)\b")


def _http_status(detail: Any) -> Any:
    """``codex_error_info`` の詳細にある provider の HTTP ステータス。無ければ ``None``。"""
    return detail.get("httpStatusCode") if isinstance(detail, dict) else None


def _error_info(error: Any) -> tuple[str | None, Any]:
    """``TurnError.codex_error_info`` の名前と詳細。RootModel なので ``.value`` では読めない（#3496）。"""
    dump = getattr(getattr(error, "codex_error_info", None), "model_dump", None)
    # 値だけの分類（"serverOverloaded"）か、名前 1 つに詳細が付いた形（{"responseStreamDisconnected": {...}}）。
    dumped = dump(mode="json", by_alias=True) if callable(dump) else None
    if isinstance(dumped, str):
        return dumped, None
    if isinstance(dumped, dict) and dumped:
        return next(iter(dumped.items()))
    return None, None


#: ``backend_failure`` に残す provider のメッセージの上限（字）。原因の手がかりで、本文は渡らない（#32）。
_FAILURE_MESSAGE_LIMIT = 500


def _turn_failure(message: str, info: str | None, detail: Any) -> BackendFailure:
    """失敗で終わったターンを分類し、provider の分類名・HTTP ステータス・メッセージを ``facts`` に載せる（#32）。

    provider 自身の再試行が HTTP 429 で尽きた（``responseTooManyFailedAttempts``）ものだけを
    ``provider_rate_limited`` にする。待てば通りうるので、利用者と自動整備が ``provider_error`` と分けて扱う。
    """
    status = _http_status(detail)
    limited = info == "responseTooManyFailedAttempts" and status == 429
    return BackendFailure(
        message,
        reason=REASON_PROVIDER_RATE_LIMITED if limited else REASON_PROVIDER_ERROR,
        phase="turn",
        facts={"provider_cause": info, "http_status": status, "message": message[:_FAILURE_MESSAGE_LIMIT]},
    )


def _record_codex_retry(runlog: Any, stage: str, error: Any) -> None:
    """``willRetry: true`` の ``error`` 通知を ``turn_retrying`` にする（#3103）。ターンは失敗にしない。"""
    name, detail = _error_info(error)
    count = _RETRY_COUNT.match(str(getattr(error, "message", "") or ""))
    record_turn_retrying(
        runlog,
        stage=stage,
        cause=_RETRY_CAUSES.get(name or "", "other"),
        provider_cause=name if name in _RETRY_CAUSES or name == "other" else None,
        attempt=int(count[1]) if count else None,
        max_attempts=int(count[2]) if count else None,
        http_status=_http_status(detail),
    )


# ---------------------------------------------------------------------------
# Helpers: 犬の可視 skill を自犬の core/skills/{dog}/ へ絞る (#1490)
# ---------------------------------------------------------------------------


async def _discovered_skill_names(codex: Any, cwd: str | None) -> tuple[str, ...]:
    """この thread が見ることになる skill 名を ``skills/list`` で列挙する。

    母集合は ``~/.agents/skills/`` に留まらず ``$CODEX_HOME/skills/``・plugin 由来
    （``<plugin>:<skill>`` 名）・Codex bundled も含むため、on-disk 走査では取りこぼす。
    ``AsyncCodex`` は ``skills/list`` を公開していないので低レベル client の生 request
    （SDK の escape hatch）を通す。
    """
    from openai_codex.generated.v2_all import SkillsListResponse

    params: dict[str, Any] = {"cwds": [cwd]} if cwd else {}
    response = await codex._client.request("skills/list", params, response_model=SkillsListResponse)
    return tuple(sorted({skill.name for entry in response.data for skill in entry.skills}))


async def _set_injected_skill_roots(
    codex: Any, cwd: str | None, roots: tuple[Path, ...], *, dog: str, stage: str
) -> tuple[tuple[str, ...], dict[str, Any]]:
    """この app-server に注入物の置き場を足し、足した後の skill 名と記録を返す（#2768）。

    ``skills/extraRoots/set`` は SDK の公開 API に無く、``skills/list`` と同じ低レベル client の生 request で呼ぶ。
    root の設定は app-server のプロセスごとで、呼ぶたびに集合が置き換わる（実測 2026-10-26）ので、thread を開く前に
    毎回、全 root をまとめて渡す。置き場は ``confinement.gate_injected_dirs`` で檻が読ませる範囲に絞る
    （#2507。外した名前は gate が記録する）。
    Codex が元から持つ skill の名前（自前の plugin の ``pdf:pdf`` など）と同じ名前になる plugin は、同名が両方並んで
    名前単位の deny-list で片方だけ消せなくなるので、その plugin の root を渡さず ``name_conflict`` として残す。
    """
    from doggies.services import plugin_skills
    from doggies.services.confinement import active_tool_gate_roots, gate_injected_dirs

    baseline = await _discovered_skill_names(codex, cwd)
    gated = gate_injected_dirs(roots, dog, stage, active_tool_gate_roots())
    kept: list[Path] = []
    refused: list[dict[str, str]] = []
    for root in gated:
        clash = [name for name in plugin_skills.root_skill_names(root) if name in baseline]
        refused.extend({"name": name, "reason": "name_conflict"} for name in clash)
        if not clash:
            kept.append(root)
    record: dict[str, Any] = {
        "offered": [r.name for r in roots],
        "set": [r.name for r in kept],
        "refused": refused,
    }
    if not kept:
        return baseline, record
    from openai_codex.generated.v2_all import SkillsExtraRootsSetResponse

    await codex._client.request(
        "skills/extraRoots/set",
        {"extraRoots": [str(r) for r in kept]},
        response_model=SkillsExtraRootsSetResponse,
    )
    return await _discovered_skill_names(codex, cwd), record


def _skills_deny_config(skill_names: tuple[str, ...], discovered: tuple[str, ...]) -> dict[str, Any] | None:
    """``thread_start(config=...)`` に渡す per-thread の skill 絞り込み（#1490）。

    根拠は module docstring 参照。絞るものが無ければ ``None``（SDK 既定）。
    """
    allowed = set(skill_names)
    denied = [name for name in discovered if name not in allowed]
    if not denied:
        return None
    return {"skills": {"config": [{"name": name, "enabled": False} for name in denied]}}


def _metrics_from_usage(usage: Any, duration_ms: int | None = None) -> TurnMetrics:
    """Build a ``TurnMetrics`` from ``RunResult.usage`` (``ThreadTokenUsage``).

    ``ThreadTokenUsage`` carries two ``TokenUsageBreakdown`` (``last`` for
    the most-recent turn and ``total`` for the whole thread). We surface the
    per-turn numbers so summary aggregation in shepherd / husky telemetry
    keeps accumulating "this run's spend" without double-counting prior
    turns of a long-lived thread.

    Codex returns no cost / turn count / API time, so those stay ``None``
    rather than a fake zero; ``duration_ms`` is the SDK's ``TurnResult.duration_ms`` (#2710).
    """
    last = getattr(usage, "last", None)
    return TurnMetrics(
        duration_ms=duration_ms,
        duration_api_ms=None,
        num_turns=None,
        total_cost_usd=None,
        input_tokens=int(getattr(last, "input_tokens", 0) or 0),
        output_tokens=int(getattr(last, "output_tokens", 0) or 0),
        # ``cached_input_tokens`` is reported as a separate count by Codex.
        # We surface it as ``cache_read_tokens`` to mirror Anthropic's field
        # name so the existing telemetry aggregators sum the right buckets.
        cache_read_tokens=int(getattr(last, "cached_input_tokens", 0) or 0),
    )


def _record_context_usage(runlog: Any, stage: str, usage: Any) -> None:
    """turn 末の文脈量を ``context_usage`` として残す（#2667）。claude backend と同じ語彙。

    ``ThreadTokenUsage.last``（直近の model 応答の使用量）の合計トークン ``total_tokens`` を
    現在の文脈量と見なし、``model_context_window`` を窓の大きさとする。自動圧縮の有無・閾値は app-server が
    返さないので field を出さず、その事実を ``auto_compact`` に残す。
    """
    if runlog is None:
        return
    last = getattr(usage, "last", None)
    window = getattr(usage, "model_context_window", None)
    if last is None or not isinstance(window, int) or isinstance(window, bool) or window <= 0:
        runlog.event_sync("context_usage", stage=stage, level="warning", available=False, cause="usage_missing")
        return
    # ``cached_input_tokens`` は ``input_tokens`` の内数なので足さない。
    total = int(getattr(last, "total_tokens", 0) or 0)
    runlog.event_sync(
        "context_usage",
        stage=stage,
        available=True,
        total_tokens=total,
        max_tokens=window,
        percentage=round(total / window * 100, 1),
        auto_compact="not_reported_by_provider",
    )


class _CompactionLog:
    """ターン中の圧縮を ``context_compacted`` として 1 回 1 行残す（#168）。claude backend と同じ語彙。

    app-server の ``ContextCompactionThreadItem`` は id しか持たないので、前後の文脈量は
    ``thread/tokenUsage/updated`` の ``last.total_tokens`` から取る。圧縮前は item の開始より前に見た
    最後の値、圧縮後は開始より後（開始が無ければ完了より後）に初めて届いた値。開始が届かなかった圧縮は、
    完了の直前の値が圧縮後のものでありうるので圧縮前を省く。完了の時点で圧縮後の値が無ければ届くまで
    待ち、ターン末（失敗・中断を含む）まで来なければ省く。書き出しは ``record_context_compacted`` に任せ、
    省いた項目は ``missing_fields`` に名前で残る。
    同じ id の完了は 1 回だけ数える。Doggies は手動圧縮（``thread/compact/start``）を呼ばないので、
    ターン中の圧縮は ``trigger="auto"``。要約の本文は残さない。
    """

    def __init__(self, runlog: Any, stage: str) -> None:
        self._runlog = runlog
        self._stage = stage
        self._last_tokens: int | None = None
        self._running: dict[str, dict[str, Any]] = {}
        self._waiting: list[dict[str, Any]] = []
        self._seen: set[str] = set()

    def usage(self, token_usage: Any) -> None:
        total = getattr(getattr(token_usage, "last", None), "total_tokens", None)
        if not isinstance(total, int) or isinstance(total, bool):
            return
        for entry in self._running.values():
            entry.setdefault("post_tokens", total)
        for entry in self._waiting:
            self._write(entry | {"post_tokens": total})
        self._waiting.clear()
        self._last_tokens = total

    def started(self, item_id: str, started_at_ms: Any) -> None:
        self._running[item_id] = {"pre_tokens": self._last_tokens, "started_at_ms": started_at_ms}

    def completed(self, item_id: str, completed_at_ms: Any) -> None:
        if item_id in self._seen:
            return
        self._seen.add(item_id)
        entry = self._running.pop(item_id, {}) | {"completed_at_ms": completed_at_ms}
        if "post_tokens" in entry:
            self._write(entry)
        else:
            self._waiting.append(entry)

    def finish(self) -> None:
        """ターン末（失敗・中断を含む）。圧縮後の文脈量が届かなかった圧縮を、その項目を省いて残す。"""
        for entry in self._waiting:
            self._write(entry)
        self._waiting.clear()

    def _write(self, entry: dict[str, Any]) -> None:
        started_at_ms, completed_at_ms = entry.get("started_at_ms"), entry.get("completed_at_ms")
        duration_ms = None
        if isinstance(started_at_ms, int) and isinstance(completed_at_ms, int):
            duration_ms = completed_at_ms - started_at_ms
        fields = {
            "trigger": "auto",
            "pre_tokens": entry.get("pre_tokens"),
            "post_tokens": entry.get("post_tokens"),
            "duration_ms": duration_ms,
        }
        record_context_compacted(self._runlog, stage=self._stage, fields=fields)


def _merge_thread_config(*configs: dict[str, Any] | None) -> dict[str, Any] | None:
    """Deep-merge the two small per-thread config trees owned by this adapter."""

    merged: dict[str, Any] = {}
    for config in configs:
        if config is None:
            continue
        for key, value in config.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = _merge_thread_config(merged[key], value)
            else:
                merged[key] = value
    return merged or None


def _scoped_mcp_client_config(turn_env: dict[str, str] | None = None) -> Any:
    """Start an MCP writer stage without inherited user MCP servers.

    Codex stdio MCP processes run with the user's own access. The host's outer
    project confinement still applies, but inherited user MCP servers could
    otherwise write unrelated project files.
    Keep auth and the SDK runtime while omitting user config.toml entirely.

    ``turn_env``（``ctx.env()``）は本体の env の上、専用 ``CODEX_HOME`` の下に重ねる。``dict(os.environ)``
    を返す犬でも元の ``CODEX_HOME`` を戻させない（#2933 の意思決定 6）。
    """
    from openai_codex import CodexConfig

    source_home = os.environ.get("CODEX_HOME")
    if not source_home:
        raise BackendFailure("scoped MCP requires CODEX_HOME", reason=REASON_CONNECT_FAILED, phase="mcp_scope")
    source = Path(source_home)
    # The outer confinement keeps CODEX_HOME stable for a conversation, so
    # this subdirectory must also be stable for thread_resume in a later run.
    target = source / "doggies-scoped-mcp"
    target.mkdir(mode=0o700, exist_ok=True)
    info = target.lstat()
    if not stat.S_ISDIR(info.st_mode) or target.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
        raise BackendFailure("unsafe scoped MCP home", reason=REASON_CONNECT_FAILED, phase="mcp_scope")
    target.chmod(0o700)
    auth = source / "auth.json"
    if auth.is_file() and not is_link(auth):
        if is_link(target / "auth.json"):
            raise BackendFailure("unsafe scoped MCP auth", reason=REASON_CONNECT_FAILED, phase="mcp_scope")
        shutil.copyfile(auth, target / "auth.json")
        (target / "auth.json").chmod(0o600)
    return CodexConfig(env={**os.environ, **(turn_env or {}), "CODEX_HOME": str(target)})


def _external_tool_config(tool: ExternalTool) -> dict:
    """Translate a dog-owned stdio launch request into Codex's MCP shape."""
    return {
        "mcp_servers": {
            tool.name: {
                "command": tool.command,
                "args": list(tool.args),
                "cwd": tool.cwd,
                "enabled_tools": list(tool.enabled_tools),
                **({"env_vars": list(tool.env_vars)} if tool.env_vars else {}),
            }
        }
    }


async def _mcp_server_status(codex: Any, thread_id: str, name: str) -> Any:
    from openai_codex.generated.v2_all import ListMcpServerStatusResponse

    response = await codex._client.request(
        "mcpServerStatus/list",
        {"threadId": thread_id, "serverName": name},
        response_model=ListMcpServerStatusResponse,
    )
    return next((item for item in response.data if item.name == name), None)


async def _scoped_mcp_state(
    codex: Any, thread_id: str, name: str, settings: dict, required_tools: set[str]
) -> tuple[str, str, str | None]:
    """``(state, reason, tools_error)`` of a scoped MCP server; ``reason == "ready"`` when usable.

    The missing-program check is ours (``shutil.which``) because Codex words it per OS
    (Windows: "program not found"; Linux: an OS spawn error).
    """
    command = settings.get("command")
    state, reason, tools_error = "failed", "status_unavailable", None
    try:
        server = await _mcp_server_status(codex, thread_id, name)
        if server is None:
            reason = "server_missing"
        else:
            state = server.runtime_status.value if server.runtime_status else "unavailable"
            tools_error = server.tools_error
            if state == "connected" and required_tools.issubset(server.tools):
                reason = "ready"
            elif command and shutil.which(command) is None:
                reason = "program_not_found"
            elif tools_error and "timed out" in tools_error.lower():
                reason = "tools_list_timeout"
            elif state == "connected":
                reason = "tools_missing"
            else:
                reason = "connection_failed"
    except Exception:
        reason = "status_request_failed"
    return state, reason, tools_error


async def _check_scoped_mcp(
    codex: Any,
    thread_id: str,
    stage: str,
    settings: dict,
    *,
    name: str,
    required_tools: set[str],
    event: str,
    label: str,
) -> None:
    """Fail closed when a scoped MCP server the stage depends on is unavailable.

    ``tools_error`` goes to the RunLog as-is (capped); doctor copies only ``state`` / ``reason``.
    """
    from doggies.services.runlog import current_runlog

    state, reason, tools_error = await _scoped_mcp_state(codex, thread_id, name, settings, required_tools)
    if (runlog := current_runlog()) is not None:
        runlog.event_sync(event, stage=stage, state=state, reason=reason, **capped_fields("tools_error", tools_error))
    if reason != "ready":
        raise BackendFailure(
            f"{label}に接続できません ({reason})。doctor で実行ログを確認してください。",
            reason=REASON_CONNECT_FAILED,
            phase="mcp_status",
        )


async def _check_doberman_context_mcp(codex: Any, thread_id: str, stage: str, config: dict | None) -> None:
    if not config or "doberman_context" not in config.get("mcp_servers", {}):
        return
    settings = config["mcp_servers"]["doberman_context"]
    await _check_scoped_mcp(
        codex,
        thread_id,
        stage,
        settings,
        name="doberman_context",
        # 渡した許可リストがその処理の必須の道具。自動反映は共有メモリを持たない（Issue #507）
        required_tools=set(settings.get("enabled_tools", ("context_file", "memory"))),
        event="codex_context_mcp_status",
        label="Doberman の文脈ツール",
    )


async def _check_memory_mcp(codex: Any, thread_id: str, stage: str, config: dict | None) -> None:
    """Fail closed when the shared memory writer is unavailable; never fall back to a shell (#3682)."""
    if not config:
        return
    await _check_scoped_mcp(
        codex,
        thread_id,
        stage,
        config["mcp_servers"][MEMORY_SERVER],
        name=MEMORY_SERVER,
        required_tools={"memory"},
        event="codex_memory_mcp_status",
        label="共有メモリの道具",
    )


async def _observe_research_mcp(codex: Any, thread_id: str, stage: str, config: dict | None) -> None:
    from doggies.services.runlog import current_runlog

    runlog = current_runlog()
    if runlog is None or not config or "doggies_research" not in config.get("mcp_servers", {}):
        return
    state, available, detail = "missing", False, None
    try:
        server = await _mcp_server_status(codex, thread_id, "doggies_research")
        if server is not None:
            state = server.runtime_status.value if server.runtime_status else "unavailable"
            available = "fetch_page" in server.tools
            detail = server.tools_error
    except Exception as exc:
        state, detail = "status_request_failed", type(exc).__name__
    runlog.event_sync(
        "codex_research_mcp_status",
        stage=stage,
        state=state,
        available=available,
        **capped_fields("tools_error", detail),
    )


async def _login_api_key(codex: Any, stage: str) -> None:
    """登録は有効性検証ではない。方式を確認し、秘密を含む例外は外へ出さない。"""
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        return
    try:
        await codex.login_api_key(api_key)
        account = await codex.account()
        if account.account is None or account.account.root.type != "apiKey":
            raise RuntimeError("API key 認証が選択されませんでした")
    except Exception:
        raise BackendFailure(
            "Codex API key の登録に失敗しました。Desktop の設定を確認してください。",
            reason=REASON_CONNECT_FAILED,
            phase="api_key_login",
        ) from None
    from doggies.services.runlog import current_runlog

    if (runlog := current_runlog()) is not None:
        runlog.event_sync("codex_auth_preflight", stage=stage, state="unknown", reason="api_key_registered")


#: 子の起動時に切る Codex の機能（#3325）。新しい ``CODEX_HOME`` で起動すると、OpenAI のプラグインとカタログを
#: 取得し、そのスキルが会話の途中から犬に見える（開始時の ``skills/list`` に間に合わず、絞り込みから漏れる）。
#: ``apps`` は切らない（Issue の範囲外）。
_DISABLED_FEATURES = ("plugins", "remote_plugin")


def _launch_overrides() -> tuple[str, ...]:
    """``codex app-server`` の起動時の ``--config``。切る機能と、API key のときの資格情報の置き場（メモリ内）。"""
    overrides = tuple(f"features.{name}=false" for name in _DISABLED_FEATURES)
    if os.environ.get("OPENAI_API_KEY"):
        overrides += ('cli_auth_credentials_store="ephemeral"',)
    return overrides


def _disable_turn_environments(codex: Any) -> None:
    """Send the pinned app-server's experimental environments field before any model call.

    An empty environment list suppresses shell and apply_patch in the runtime
    tool registry. SDK 0.160 preserves raw request fields, but its high-level
    turn interface does not expose environments. Preserve its normal stream
    subscription, stop, retry and session handling by setting the wire field
    at the per-client request boundary.
    """
    sync = getattr(getattr(codex, "_client", None), "_sync", None)
    request = getattr(sync, "request", None)
    raw_version = getattr(sync, "_runtime_version", "")
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)$", raw_version or "")
    if sync is None or not callable(request) or not match or tuple(map(int, match.groups())) < (0, 160, 0):
        raise BackendFailure(
            "Codex runtime does not support environment-free turns",
            reason=REASON_CONNECT_FAILED,
            phase="environment_policy",
        )

    def restricted(method: str, params: dict | None = None, **kwargs: Any) -> Any:
        if method in ("thread/start", "turn/start"):
            params = {**(params or {}), "environments": []}
        return request(method, params, **kwargs)

    sync.request = restricted


def _environment_free_config(codex: Any, ctx: Any) -> dict | None:
    if not getattr(ctx, "without_execution_environment", lambda: False)():
        return None
    _disable_turn_environments(codex)
    return {
        "features": {
            "apps": False,
            "shell_tool": False,
            "multi_agent": False,
            "multi_agent_v2": False,
            "code_mode": False,
            "goals": False,
        },
        "web_search": "disabled",
    }


def _new_codex_client(ctx: Any, stage: str) -> tuple[Any, dict | None]:
    """``ctx.env()`` と ``_launch_overrides()`` は全分岐で子に入れる（SDK が ``os.environ`` の上に重ねる。#2933）。

    切った機能は ``codex_features_disabled`` に名前で残す。示すのは「切る設定を渡した」ことまで（#3325）。
    """
    from openai_codex import AsyncCodex, CodexConfig

    from doggies.services.runlog import current_runlog

    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync("codex_features_disabled", stage=stage, features=list(_DISABLED_FEATURES))
    turn_env = ctx.env() or {}
    tool = getattr(ctx, "external_tool", lambda: None)()
    custom_config = (
        _external_tool_config(tool) if tool is not None else getattr(ctx, "codex_mcp_config", lambda: None)()
    )
    # Read-only tools augment the original thread, including existing Husky conversations.
    without_environment = getattr(ctx, "without_execution_environment", lambda: False)()
    if not without_environment and (not custom_config or (tool is not None and tool.read_only)):
        return AsyncCodex(config=CodexConfig(env=turn_env or None, config_overrides=_launch_overrides())), custom_config
    config = _scoped_mcp_client_config(turn_env)
    config.config_overrides = _launch_overrides()
    client = AsyncCodex(config=config)
    if runlog is not None:
        runlog.event_sync("codex_mcp_scope", stage=stage, inherited_user_mcp=False)
    return client, custom_config


# 接続の失敗のとき RunLog に残す、子の stderr の末尾の上限（#3259）。SDK の例外の message と同じ 2000 字。
_STDERR_TAIL_LINES = 20
_STDERR_TAIL_CHARS = 2000
# 伏せる文字列（#3259）。RunLog の ``redact``（#2313）はこの後にも掛かる。
_STDERR_SECRETS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\x1b\[[0-9;]*[A-Za-z]"), ""),  # 色の制御文字（読みやすさのため）
    (re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/@\s]+@"), r"\1***@"),  # URL に埋めた資格情報
    (re.compile(r"(?i)\b(bearer|basic)\s+\S+"), r"\1 ***"),
    (
        re.compile(
            r"(?i)([\w.-]*(?:token|secret|password|passwd|api[_-]?key|authorization|cookie|credential)[\w.-]*"
            r"[\"']?\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|\S+)"
        ),
        r"\1***",
    ),
    (re.compile(r"\beyJ[\w-]+\.[\w-]+(?:\.[\w-]+)?"), "***"),  # JWT
    (re.compile(r"\bsk-[\w-]{8,}"), "***"),  # API key
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "<email>"),
    (re.compile(r"[A-Za-z0-9+/_=-]{40,}"), "***"),  # 長い不透明な文字列（token の形）
)
# 区切りは重なりうる（Rust の Debug 表示は ``\`` を ``\\`` と重ねる）
_HOME_PATHS = re.compile(r"(?i)(?:[A-Z]:)?[\\/]+(?:Users|home)[\\/]+[^\\/\s\"']+")


def _scrub_stderr(lines: list[str]) -> str:
    """子の stderr の末尾から、資格情報・token・メールアドレス・ホームのパスを伏せる（#3259）。"""
    home = str(Path.home())
    text = "\n".join(lines[-_STDERR_TAIL_LINES:])
    for variant in {home, home.replace("\\", "/"), home.replace("\\", "\\\\")}:
        if len(variant) > 3:
            text = re.sub(re.escape(variant), "~", text, flags=re.IGNORECASE)
    text = _HOME_PATHS.sub("~", text)
    for pattern, replacement in _STDERR_SECRETS:
        text = pattern.sub(replacement, text)
    return text[-_STDERR_TAIL_CHARS:]


#: 子が state の SQLite を作れずに終わったときの綴り（codex 0.160.0 の実測。#3259）。
_STATE_INIT_FAILED = "failed to initialize sqlite state runtime"
#: その失敗を 1 回だけやり直す前に置く間（秒）。
_CONNECT_RETRY_DELAY_SECONDS = 0.5


class _ExecutionDiagnosticLines(deque):
    """SDK の既存 stderr バッファを保ち、起動失敗だけをイベントループへ渡す。"""

    def __init__(self, lines: Any, emit: Callable[..., None]) -> None:
        super().__init__(lines, maxlen=getattr(lines, "maxlen", None))
        self._emit = emit

    def append(self, line: str) -> None:
        super().append(line)
        line = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line)
        if not re.search(r"\bERROR\s+codex_core::tools::router:\s+error=exec_command failed:", line):
            return
        reason = "exec_command_failed"
        if "blocked by policy" in line:
            reason = "blocked_by_policy"
        elif "CreateProcessAsUserW failed:" in line:
            reason = "create_process_as_user_failed"
        shell = re.search(r"\b(pwsh|powershell|cmd|bash)\.exe\b", line, re.IGNORECASE)
        code = re.search(r"CreateProcessAsUserW failed: (\d+)", line)
        self._emit(
            reason=reason,
            shell=shell.group(0).lower() if shell else None,
            os_error_code=int(code.group(1)) if code else None,
            stderr_tail=_scrub_stderr([line]),
        )


class _AppServerProbe:
    """接続の失敗の原因を残すために、SDK が起動した ``codex app-server`` を覗く（#3259）。

    SDK の非公開の形（``AsyncCodex._client._sync`` の ``start``・``close``・``_proc``・``_reader_thread``・
    ``_stderr_lines``）に依存する。形が違えば何も覗かず、SDK に起動を任せる（記録が減るだけで、接続の挙動は
    変えない）。
    """

    _EXIT_WAIT_SECONDS = 2.0

    def __init__(self, codex_cm: Any, *, stage: str | None = None) -> None:
        sync = getattr(getattr(codex_cm, "_client", None), "_sync", None)
        shape = ("start", "close", "_proc", "_reader_thread", "_stderr_lines")
        self._sync = sync if all(hasattr(sync, name) for name in shape) else None
        self._codex_cm = codex_cm
        #: 子が自分で終わったときの終了コード。SDK が閉じる（terminate）前に取る
        self.exit_code: int | None = None
        if self._sync is not None:
            self._watch_exit(self._sync)
            self._watch_execution_errors(self._sync, stage)

    @staticmethod
    def _watch_execution_errors(sync: Any, stage: str | None) -> None:
        """code-mode 内の拒否は item 通知に出ないため、既存 stderr の ERROR を補う（#3334）。"""
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        if runlog is None:
            return
        if not isinstance(sync._stderr_lines, deque):
            runlog.event_sync(
                "codex_execution_diagnostic",
                stage=stage,
                level="warning",
                source="app_server_stderr",
                reason="sdk_stderr_observer_unavailable",
            )
            return
        loop = asyncio.get_running_loop()

        def emit(**fields: Any) -> None:
            def record() -> None:
                runlog.event_sync(
                    "codex_execution_diagnostic", stage=stage, level="warning", source="app_server_stderr", **fields
                )

            try:
                loop.call_soon_threadsafe(record)
            except RuntimeError:
                pass  # 終了済みのイベントループへは投稿できない。SDK の drain は継続する。

        sync._stderr_lines = _ExecutionDiagnosticLines(sync._stderr_lines, emit)

    def _watch_exit(self, sync: Any) -> None:
        """SDK の ``close`` の前に、子の出力が閉じていれば（子が終わりかけ）、自分で終わるのを少し待つ。

        接続に失敗すると SDK は自分で ``close`` し、terminate の値（Windows では 1）で終了コードを上書きする。
        出力を読む thread が生きている（子が生きている）通常の ``close`` では待たない。
        """
        original = sync.close

        def close() -> None:
            proc, reader = getattr(sync, "_proc", None), getattr(sync, "_reader_thread", None)
            if proc is not None and reader is not None:
                if not getattr(self._codex_cm, "_initialized", True):
                    reader.join(timeout=0.1)  # 出力の終わりを読んだ thread が抜けきるのを待つ
                if not reader.is_alive():
                    try:
                        self.exit_code = proc.wait(timeout=self._EXIT_WAIT_SECONDS)
                    except Exception:  # noqa: BLE001 - 終わらない（TimeoutExpired）なら終了コードは無い
                        pass
            original()

        sync.close = close

    async def start(self) -> None:
        """子を起動する（SDK の ``__aenter__`` の起動は、済んでいれば何もしない）。

        取り消されても起動しかけの子を見失わないよう、起動を待ちきってから取り消しを伝える。
        """
        if self._sync is None:
            return
        started = asyncio.ensure_future(asyncio.to_thread(self._sync.start))
        try:
            await asyncio.shield(started)
        finally:
            if not started.done():
                await asyncio.wait({started})

    def state_init_failed(self, error: Exception) -> bool:
        """子が state の SQLite を作れずに終わった（``failed to initialize sqlite state runtime``）か。

        起動しかけの子どうし、または起動と別の子の終了が重なると起きる（#3259）。覗けなければ ``False``。
        """
        if self._sync is None or type(error).__name__ != "TransportClosedError":
            return False
        try:
            return any(_STATE_INIT_FAILED in str(line) for line in list(self._sync._stderr_lines))
        except Exception:  # noqa: BLE001 - 判定できなければ再試行しない
            return False

    def reset(self) -> None:
        """1 回目の子の手がかりを捨て、やり直しの子の分だけを持つ。"""
        self.exit_code = None
        lines = getattr(self._sync, "_stderr_lines", None)
        if lines is not None:
            lines.clear()

    def stderr_tail(self) -> str | None:
        """子の stderr の末尾（伏せた後）。覗けなければ ``None``。閉じた後に呼ぶ（読み残しを減らす）。"""
        if self._sync is None:
            return None
        try:
            return _scrub_stderr([str(line) for line in list(self._sync._stderr_lines)])
        except Exception:  # noqa: BLE001 - 記録の失敗で接続の失敗を隠さない
            return None


#: このプロセスで、子の起動と ``initialize`` を行っている・待っている数（#3259）。記録だけに使う。
_connects_in_flight = 0
#: 子の起動と ``initialize`` を 1 件ずつにする鍵（event loop ごと。#3259）。
_CONNECT_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()


def _connect_lock() -> asyncio.Lock:
    """子の起動と ``initialize``、子の終了を 1 件ずつにする（#3259）。応答を待つ間（turn）は並行のまま。

    同じ ``CODEX_HOME`` で、起動しかけの ``codex app-server`` が別の子の起動か終了と重なると、state の SQLite を
    作る段階で一部が ``failed to initialize sqlite state runtime`` で終わる（Windows の実測。新しいフォルダに
    同時 6 件で約半数、起動と別の子の終了が重なると 15/40。1 件ずつなら、生きている子が応答を待っていても
    0 件）。同じプロセスの中の起動と終了だけを並べる。別のプロセスとは ``CODEX_HOME`` を共有しない（隔離の
    一時フォルダは実行ごと・会話ごと）ので並べない。
    """
    loop = asyncio.get_running_loop()
    lock = _CONNECT_LOCKS.get(loop)
    if lock is None:
        lock = _CONNECT_LOCKS[loop] = asyncio.Lock()
    return lock


async def _close_app_server(codex_cm: Any, exc_type: Any, exc: Any, tb: Any) -> None:
    """子を閉じる。起動と重ならないよう ``_connect_lock`` の中で閉じる（#3259）。

    鍵を待つ間や閉じている間に取り消されても、閉じるのは最後まで続けてから取り消しを伝える（子を残さない）。
    """

    async def close() -> None:
        async with _connect_lock():
            await codex_cm.__aexit__(exc_type, exc, tb)

    closing = asyncio.ensure_future(close())
    try:
        await asyncio.shield(closing)
    except asyncio.CancelledError:
        await asyncio.wait({closing})
        raise


def _codex_execution_config(spec: "StageSpec") -> dict[str, Any] | None:
    """Return the pinned Codex runtime controls for the common safety guarantee.

    Multi-agent v2 counts the root thread, while the manifest's
    ``max_concurrent`` counts descendants (the same convention as Claude's
    subagent limit).  Enabling v2 explicitly avoids the incompatible legacy
    ``agents.max_threads`` knob and makes that counting rule deterministic.
    The other Claude-native declarations are deliberately not translated:
    the Codex guarantee uses this ceiling and all-tree response observations.
    """

    limits = spec.execution_limits
    subagents = limits.subagents if limits is not None else None
    if limits is None or limits.max_model_responses is None or subagents is None or subagents.max_concurrent is None:
        return None
    return {
        "features": {
            "multi_agent_v2": {
                "enabled": True,
                "max_concurrent_threads_per_session": subagents.max_concurrent + 1,
            }
        }
    }


#: ``thread_resume`` が会話の中身（rollout）を見つけられなかったときの文言（#2719、実測は小文字）。
_RESUME_MISSING_TEXT = "no rollout found"
#: 利用者の停止を監視ループへ渡す合図（#2727）。SDK の通知と同じ queue に入れる。
_USER_STOP = object()


def _limit_stop_unverified(limit_name: str) -> Callable[[Exception], Exception]:
    def build(error: Exception) -> Exception:
        return TurnBudgetExhausted(
            "Codex の実行上限に達し、全子 agent の正常停止を確認できなかったため、専用 runtime を強制終了します。",
            limit_name=limit_name,
            raw_message=f"shutdown_unverified: {type(error).__name__}: {error}",
        )

    return build


def _user_stop_unverified(_error: Exception) -> Exception:
    return BackendFailure(
        "停止を受けましたが、Codex の全子 agent の正常停止を確認できなかったため、専用 runtime を強制終了します。",
        reason=REASON_SHUTDOWN_UNVERIFIED,
        phase="interrupt",
        original_type=type(_error).__name__,
    )


class _CodexTreeSupervisor:
    """Pinned-SDK adapter for all-tree response accounting and structured stop.

    The public Python SDK only streams the root turn.  Its single reader does,
    however, route every typed app-server notification through one per-client
    ``MessageRouter``.  We tee that method *before* the reader starts and keep
    the original routing untouched.  This private seam is deliberately local
    to the Codex adapter and guarded by ``install``'s fail-loud shape probe.
    """

    _STOP_TIMEOUT_SECONDS = 15.0
    #: この見張り役が確かめて止める上限と、その仕組み。付いた stage の記録はこれに従う（#3680）
    ENFORCED: dict[str, tuple[str, str | None]] = {
        "max_model_responses": ("doggies", "root_and_descendant_notifications"),
        "subagents.max_depth": ("doggies", "subagent_spawn_notifications"),
        "subagents.max_total": ("doggies", "subagent_spawn_notifications"),
    }

    def __init__(self, *, spec: "StageSpec", loop: asyncio.AbstractEventLoop) -> None:
        limits = spec.execution_limits
        assert limits is not None and limits.max_model_responses is not None
        self._spec = spec
        self._limit = limits.max_model_responses
        self._loop = loop
        self._events: asyncio.Queue[Any] = asyncio.Queue()
        self._codex: Any | None = None
        self._root_thread_id = ""
        self._session_id = ""
        self._active: set[tuple[str, str]] = set()
        self._terminal: set[tuple[str, str]] = set()
        self._baselines: dict[tuple[str, str], int] = {}
        self._consumed: dict[tuple[str, str], int] = {}
        self._response_count = 0
        self._usage_totals: dict[tuple[str, str], int] = {}
        self._original_route: Any | None = None
        self._router: Any | None = None
        self._stopping = False
        self.shutdown_unverified = False
        self._root_turn_key: tuple[str, str] | None = None
        self._root_terminal_event = asyncio.Event()
        # サブエージェントの数え方（#3680）。合計はターンごと、深さはターンをまたいで持つ
        self._spawned: set[str] = set()
        self._depths: dict[str, int] = {}

    def install(self, codex_cm: Any) -> None:
        """Install a per-instance notification tee before app-server startup."""

        missing: list[str] = []
        async_client = getattr(codex_cm, "_client", None)
        sync_client = getattr(async_client, "_sync", None)
        router = getattr(sync_client, "_router", None)
        route = getattr(router, "route_notification", None)
        if not callable(route):
            missing.append("usage_tap")
        for name, capability in (
            ("interrupt", getattr(async_client, "turn_interrupt", None)),
            ("live_usage", getattr(async_client, "request", None)),
            ("child_terminal_tracking", getattr(async_client, "thread_read", None)),
        ):
            if not callable(capability):
                missing.append(name)
        try:
            from openai_codex.generated.notification_registry import NOTIFICATION_MODELS

            from openai_codex.generated.v2_all import (  # noqa: F401 - spawn shape probe
                SubAgentActivityKind,
                SubAgentActivityThreadItem,
            )

            required = {
                "thread/tokenUsage/updated",
                "turn/started",
                "turn/completed",
                "item/started",
            }
            if not required.issubset(NOTIFICATION_MODELS):
                missing.append("typed_notifications")
        except (ImportError, AttributeError):
            missing.append("typed_notifications")
        if missing:
            names = ", ".join(sorted(set(missing)))
            raise BackendFailure(
                f"Codex execution safety capabilities are unavailable: {names}",
                reason=REASON_RUNTIME_UNSUPPORTED,
                phase="connect",
            )

        assert router is not None
        assert callable(route)
        self._router = router
        self._original_route = route

        def tapped(notification: Any) -> None:
            try:
                self._loop.call_soon_threadsafe(self._events.put_nowait, notification)
            except RuntimeError:
                # The loop may already be closing; SDK delivery must still run.
                pass
            route(notification)

        router.route_notification = tapped

    def restore(self) -> None:
        if self._router is not None and self._original_route is not None:
            self._router.route_notification = self._original_route
        self._router = None
        self._original_route = None

    async def probe_runtime(self, codex: Any) -> None:
        """Verify the experimental inspection RPC before creating a thread."""

        from openai_codex.generated.v2_all import ThreadLoadedListResponse

        await codex._client.request(
            "thread/loaded/list",
            {"limit": 1},
            response_model=ThreadLoadedListResponse,
        )

    async def bind(self, codex: Any, root_thread_id: str) -> str:
        """Bind the started/resumed root and obtain its shared tree id."""

        self._codex = codex
        self._root_thread_id = root_thread_id
        response = await codex._client.thread_read(root_thread_id, include_turns=False)
        self._session_id = str(response.thread.session_id)
        return self._session_id

    def _reset_turn(self) -> None:
        self._active.clear()
        self._terminal.clear()
        self._baselines.clear()
        self._consumed.clear()
        self._response_count = 0
        self._usage_totals.clear()
        self._stopping = False
        self.shutdown_unverified = False
        self._root_turn_key = None
        self._root_terminal_event = asyncio.Event()
        self._spawned.clear()
        while True:
            try:
                self._events.get_nowait()
            except asyncio.QueueEmpty:
                break

    def request_stop(self, reason: str = "user_stop") -> None:
        """利用者の停止を受ける（#2727）。

        合図は監視ループが拾って全体を止める。依頼を渡す前に来た合図は、渡した後に始まる監視ループが拾う。
        ``turn()`` の外で来た合図は、次のターンの ``_reset_turn`` が捨てる。
        """

        self._events.put_nowait((_USER_STOP, reason))

    async def run_turn(
        self,
        thread: Any,
        prompt: str | list,
        run_kwargs: dict[str, Any],
        *,
        on_prompt_sent: Callable[[], None],
        collect: Callable[[Any], Any],
    ) -> Any:
        """Run the root turn while monitoring every descendant notification.

        利用者の停止で止めたとき（監視ループが例外なしで終わったとき）は、中断した root turn の結果を返す
        （集め終わらなければ ``None``）。
        """

        self._reset_turn()
        handle = await thread.turn(prompt, **run_kwargs)
        root_key = (self._root_thread_id, str(handle.id))
        self._root_turn_key = root_key
        self._active.add(root_key)
        on_prompt_sent()
        collector = asyncio.create_task(collect(handle))
        monitor = asyncio.create_task(self._monitor(root_key))
        done, _pending = await asyncio.wait({collector, monitor}, return_when=asyncio.FIRST_COMPLETED)
        if collector in done and not self._stopping:
            terminal_waiter = asyncio.create_task(self._root_terminal_event.wait())
            await asyncio.wait({monitor, terminal_waiter}, return_when=asyncio.FIRST_COMPLETED)
            terminal_waiter.cancel()
            await asyncio.gather(terminal_waiter, return_exceptions=True)
        if collector in done and not self._stopping and not monitor.done():
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
            return collector.result()

        if not monitor.done():
            await asyncio.gather(monitor, return_exceptions=True)

        error = monitor.exception()
        interrupted: Any = None
        try:
            interrupted = await asyncio.wait_for(asyncio.shield(collector), timeout=2.0)
        except Exception:  # noqa: BLE001 - interrupted SDK result is intentionally discarded
            collector.cancel()
            await asyncio.gather(collector, return_exceptions=True)
        else:
            if isinstance(error, TurnBudgetExhausted):
                # 中断した root turn の発言を途中の答えとして残す（#2707）。collector は root turn の item だけを集める
                error.partial_text = _agent_message_text(interrupted)
        if error is not None:
            raise error
        return interrupted

    async def _monitor(self, root_key: tuple[str, str]) -> None:  # noqa: C901 - notification and stop state machine
        while True:
            notification = await self._events.get()
            if isinstance(notification, tuple) and notification[0] is _USER_STOP:
                self._stopping = True
                reason = notification[1]
                await self._stop_tree(root_key, {"reason": reason}, on_unverified=_user_stop_unverified)
                return
            method = getattr(notification, "method", "")
            payload: Any = getattr(notification, "payload", None)
            if self._consume_lifecycle(method, payload):
                if method == "turn/completed":
                    key = (str(payload.thread_id), str(payload.turn.id))
                    status = getattr(payload.turn.status, "value", str(payload.turn.status))
                    if status == "completed" and key not in self._usage_totals:
                        await self._fail_observation(root_key, "response_observation_missing", key)
                continue
            if method == "item/started":
                await self._observe_spawn(root_key, payload)
                continue
            if method == "thread/tokenUsage/updated":
                key = (str(payload.thread_id), str(payload.turn_id))
                # Ignore replay from a prior turn on resume.  Live events are
                # preceded by turn/started; the root handle is registered
                # immediately after turn/start returns to cover that tiny race.
                if key not in self._active and key != root_key:
                    continue
                try:
                    total = int(payload.token_usage.total.total_tokens)
                    last = int(payload.token_usage.last.total_tokens)
                except (AttributeError, TypeError, ValueError):
                    await self._fail_observation(root_key, "response_observation_invalid", key)
                previous = self._usage_totals.get(key, 0)
                if (
                    total < previous
                    or last < 0
                    or (total > previous and last == 0)
                    or (key in self._usage_totals and total > previous and total - previous != last)
                ):
                    await self._fail_observation(root_key, "response_observation_invalid", key)
                if total > previous and last > 0:
                    self._response_count += 1
                self._usage_totals[key] = total
                baseline = self._baselines.setdefault(key, max(0, total - last))
                self._consumed[key] = max(self._consumed.get(key, 0), max(0, total - baseline))
                aggregate = sum(self._consumed.values())
                self._record_usage(key, self._consumed[key], aggregate, payload.token_usage)
                if self._response_count >= self._limit:
                    await self._stop_for_limit(
                        root_key,
                        "max_model_responses",
                        self._limit,
                        self._response_count,
                        message="この依頼は Codex の全 agent 合計応答回数の上限に達したため停止しました。",
                        raw=f"max_model_responses={self._limit}, observed_tree_responses={self._response_count}",
                    )

    async def _observe_spawn(self, root_key: tuple[str, str], payload: Any) -> None:
        """子の起動の通知を数え、宣言された階層・合計数を超えたら木全体を止める（#3680）。

        起動は親スレッドの ``subAgentActivity``（``kind=started``）として、起動した後に届く。拒否ではなく、
        超えた起動を観測して止める。深さの分からない親（別プロセスで起動した子など）は root 以外なので
        深さ 1 以上とみなし、起動された子の深さは下限として記録する。
        """

        from openai_codex.generated.v2_all import SubAgentActivityKind, SubAgentActivityThreadItem

        item = getattr(getattr(payload, "item", None), "root", None)
        if not isinstance(item, SubAgentActivityThreadItem) or item.kind != SubAgentActivityKind.started:
            return
        child, parent = item.agent_thread_id, str(getattr(payload, "thread_id", "") or "")
        if not (child and parent):
            await self._fail_observation(root_key, "subagent_observation_invalid", (parent, child))
        if child in self._spawned:
            return
        self._spawned.add(child)
        parent_depth = 0 if parent == self._root_thread_id else self._depths.get(parent)
        depth = (1 if parent_depth is None else parent_depth) + 1
        self._depths[child] = depth
        self._record(
            "subagent_started",
            agent_id=child,
            parent_id=parent,
            depth=depth,
            parent_depth_known=parent_depth is not None,
            total=len(self._spawned),
        )
        limits = self._spec.execution_limits
        subagents = limits.subagents if limits is not None else None
        if subagents is None:
            return
        for limit_name, label, configured, observed in (
            ("subagents.max_depth", "階層", subagents.max_depth, depth),
            ("subagents.max_total", "合計数", subagents.max_total, len(self._spawned)),
        ):
            if configured is not None and observed > configured:
                await self._stop_for_limit(
                    root_key,
                    limit_name,
                    configured,
                    observed,
                    message=(
                        f"この依頼は Codex のサブエージェントの{label}の上限（{configured}）を"
                        "超える起動を検知したため停止しました。"
                    ),
                    raw=f"{limit_name}={configured}, observed={observed}, agent_id={child}, parent_id={parent}",
                )

    async def _stop_for_limit(
        self, root_key: tuple[str, str], limit_name: str, configured: int, observed: int, *, message: str, raw: str
    ) -> NoReturn:
        """宣言された上限で木全体を止め、``TurnBudgetExhausted`` を投げる。"""

        self._stopping = True
        fields = {"reason": limit_name, "limit_name": limit_name, "configured": configured, "observed": observed}
        await self._stop_tree(root_key, fields, on_unverified=_limit_stop_unverified(limit_name))
        raise TurnBudgetExhausted(
            message + "途中成果を確認し、続行する場合は新しい依頼を送ってください。",
            limit_name=limit_name,
            raw_message=raw,
        )

    async def _fail_observation(self, root_key: tuple[str, str], reason: str, key: tuple[str, str]) -> NoReturn:
        self._stopping = True
        self._record("turn_response_observation_failed", level="error", reason=reason, thread_id=key[0], turn_id=key[1])
        await self._stop_tree(root_key, {"reason": reason}, on_unverified=_user_stop_unverified)
        raise BackendFailure(
            "Codex model response observations are unavailable", reason=REASON_RUNTIME_UNSUPPORTED, phase="turn"
        )

    async def _stop_tree(
        self,
        root_key: tuple[str, str],
        fields: dict[str, Any],
        *,
        on_unverified: Callable[[Exception], Exception],
    ) -> None:
        """Interrupt root then descendants until the same-session tree is quiescent.

        ``fields`` は止めた理由を記録に残す欄（#2727）。全体が静まったと確かめられなければ
        ``on_unverified`` が返す例外を投げる。
        """

        self._record(
            "turn_execution_stop_requested",
            level="warning",
            **fields,
            root_thread_id=root_key[0],
            root_turn_id=root_key[1],
        )
        deadline = time.monotonic() + self._STOP_TIMEOUT_SECONDS
        try:
            await self._interrupt(root_key, deadline)
            while True:
                self._drain_lifecycle_events()
                active, tree_threads = await self._tree_snapshot(deadline)
                active |= self._active - self._terminal
                if not active:
                    known_threads = tree_threads | {thread_id for thread_id, _turn_id in self._terminal}
                    self._record(
                        "turn_execution_tree_quiescent",
                        **fields,
                        known_threads=len(known_threads),
                        thread_ids=sorted(known_threads),
                        terminal_turns=len(self._terminal),
                    )
                    from doggies.services.runlog import current_runlog

                    _dog, stage = split_spec_name(self._spec.name)
                    if fields.get("reason") == "user_stop":
                        record_turn_interrupted(
                            current_runlog(), stage=stage, provider="codex", terminal_reason="user_stop"
                        )
                    elif "limit_name" in fields:
                        record_turn_execution_stopped(
                            current_runlog(),
                            stage=stage,
                            provider="codex",
                            reason="budget_exhausted",
                            limit_name=fields["limit_name"],
                            configured=fields.get("configured"),
                            observed=fields.get("observed"),
                        )
                    return
                for key in sorted(active, key=lambda item: item == root_key):
                    await self._interrupt(key, deadline)
        except Exception as exc:
            self.shutdown_unverified = True
            self._record(
                "turn_execution_shutdown_unverified",
                level="error",
                **fields,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            # __aexit__ closes the dedicated app-server process before the
            # exception reaches Husky.  Do not claim graceful terminal ACK.
            raise on_unverified(exc) from exc

    async def _interrupt(self, key: tuple[str, str], deadline: float) -> None:
        if key in self._terminal:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Codex tree interrupt deadline exceeded")
        assert self._codex is not None
        self._record("agent_interrupt_requested", thread_id=key[0], turn_id=key[1])
        try:
            await asyncio.wait_for(self._codex._client.turn_interrupt(key[0], key[1]), timeout=remaining)
        except Exception as exc:
            # A completion can win the interrupt race.  The authoritative
            # snapshot below decides whether the turn is still active.
            self._drain_lifecycle_events()
            active, _tree_threads = await self._tree_snapshot(deadline)
            if key not in self._terminal:
                if key not in active:
                    raise BackendFailure(
                        f"Codex turn disappeared without terminal acknowledgement: {key[0]}/{key[1]}",
                        reason=REASON_SHUTDOWN_UNVERIFIED,
                        phase="interrupt",
                        original_type=type(exc).__name__,
                    ) from exc
                raise
        self._active.discard(key)
        self._terminal.add(key)
        self._record("agent_interrupt_acknowledged", thread_id=key[0], turn_id=key[1])

    async def _tree_snapshot(self, deadline: float) -> tuple[set[tuple[str, str]], set[str]]:
        from openai_codex.generated.v2_all import ThreadLoadedListResponse, TurnStatus, TurnsPage

        assert self._codex is not None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Codex tree inspection deadline exceeded")
        loaded = await asyncio.wait_for(
            self._codex._client.request(
                "thread/loaded/list",
                {"limit": 1000},
                response_model=ThreadLoadedListResponse,
            ),
            timeout=remaining,
        )
        active: set[tuple[str, str]] = set()
        tree_threads: set[str] = set()
        for thread_id in loaded.data:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Codex tree inspection deadline exceeded")
            read = await asyncio.wait_for(
                self._codex._client.thread_read(thread_id, include_turns=False), timeout=remaining
            )
            if str(read.thread.session_id) != self._session_id:
                continue
            tree_threads.add(str(thread_id))
            page = await asyncio.wait_for(
                self._codex._client.request(
                    "thread/turns/list",
                    {
                        "threadId": thread_id,
                        "limit": 10,
                        "sortDirection": "desc",
                        "itemsView": "summary",
                    },
                    response_model=TurnsPage,
                ),
                timeout=max(0.001, deadline - time.monotonic()),
            )
            for turn in page.data:
                if turn.status == TurnStatus.in_progress:
                    active.add((str(thread_id), str(turn.id)))
        return active, tree_threads

    def _consume_lifecycle(self, method: str, payload: Any) -> bool:
        if method == "turn/started":
            key = (str(payload.thread_id), str(payload.turn.id))
            self._active.add(key)
            self._record_lifecycle("started", key, getattr(payload.turn.status, "value", str(payload.turn.status)))
            return True
        if method == "turn/completed":
            key = (str(payload.thread_id), str(payload.turn.id))
            self._active.discard(key)
            self._terminal.add(key)
            if key == self._root_turn_key:
                self._root_terminal_event.set()
            self._record_lifecycle("terminal", key, getattr(payload.turn.status, "value", str(payload.turn.status)))
            return True
        return False

    def _drain_lifecycle_events(self) -> None:
        """Consume terminal/spawn events queued while interrupt RPCs were awaited."""

        deferred: list[Any] = []
        while True:
            try:
                notification = self._events.get_nowait()
            except asyncio.QueueEmpty:
                break
            method = getattr(notification, "method", "")
            payload: Any = getattr(notification, "payload", None)
            if not self._consume_lifecycle(method, payload):
                deferred.append(notification)
        for notification in deferred:
            self._events.put_nowait(notification)

    def _record_lifecycle(self, state: str, key: tuple[str, str], status: str) -> None:
        active_descendants = sum(1 for thread_id, _turn_id in self._active if thread_id != self._root_thread_id)
        self._record(
            "agent_lifecycle",
            state=state,
            status=status,
            thread_id=key[0],
            turn_id=key[1],
            is_root=key[0] == self._root_thread_id,
            active_subagents=active_descendants,
            count_excludes_root=True,
        )

    def _record_usage(self, key: tuple[str, str], turn_tokens: int, aggregate: int, usage: Any) -> None:
        totals = usage.total
        self._record(
            "turn_usage_updated",
            thread_id=key[0],
            turn_id=key[1],
            turn_tokens=turn_tokens,
            tree_tokens=aggregate,
            input_tokens=getattr(totals, "input_tokens", None),
            cached_input_tokens=getattr(totals, "cached_input_tokens", None),
            cache_write_input_tokens=getattr(totals, "cache_write_input_tokens", None),
            output_tokens=getattr(totals, "output_tokens", None),
            reasoning_output_tokens=getattr(totals, "reasoning_output_tokens", None),
            cached_input_is_part_of_input=True,
            tree_model_responses=self._response_count,
            configured_model_responses=self._limit,
            observation_granularity="model_response",
            response_overshoot_bound=len(self._active),
        )

    def _record(self, event: str, **fields: Any) -> None:
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        if runlog is None:
            return
        dog, stage = CodexBackend._split_spec_name(self._spec.name)
        runlog.event_sync(event, dog=dog, stage=stage, provider="codex", **fields)


# ---------------------------------------------------------------------------
# CodexBackend
# ---------------------------------------------------------------------------


def _turn_input(prompt: str, images: Sequence[TurnImage]) -> str | list:
    """依頼の入力。画像があるときだけ文字と画像（data URL）の list にし、無ければ文字のまま（規則 11、#3560）。"""
    if not images:
        return prompt
    from openai_codex import ImageInput, TextInput

    urls = [f"data:{image.media_type};base64,{base64.b64encode(image.data).decode('ascii')}" for image in images]
    return [TextInput(prompt), *(ImageInput(url) for url in urls)]


class CodexBackend:
    """``StageBackend`` implementation that wraps ``openai-codex``.

    One instance per stage session. Lifecycle: ``async with backend as be:
    await be.turn(prompt)``. The instance keeps the open ``AsyncCodex``
    connection and the underlying ``AsyncThread`` on ``self._codex`` /
    ``self._thread`` between turns so shepherd.listen-style persistent
    conversations can flow through a single thread id.
    """

    accepts_images = True  # 規則 11（#3560）

    def __init__(self, *, spec: "StageSpec", ctx: StageContext, selection: ModelSelection | None = None) -> None:
        self._spec = spec
        self._selection = selection or resolve_model(spec, "codex", runtime=ctx.model_hint())
        self._ctx = ctx
        # Populated by __aenter__:
        self._codex_cm: Any | None = None  # AsyncCodex context manager
        self._codex: Any | None = None  # AsyncCodex instance
        self._thread: Any | None = None  # AsyncThread instance
        self._execution_supervisor: _CodexTreeSupervisor | None = None
        # 実行中の root turn（見張り役が無いとき）と停止要求。寿命は 1 ターン（#2727）
        self._handle: Any | None = None
        self._interrupt_requested = False
        # 認証の配り直しを待つ再試行（#2876）。対象かは子の設定ホームの写しで決める
        self._auth_gate = auth_relay.RetryGate()
        self._response_stream: ResponseStream | None = None
        self._live_tool_uses: list[ToolUse] | None = None
        self._live_tool_results: list[ToolResult] | None = None
        self._observed_model: str | None = None
        # set_model stores the next per-turn override until consumed:
        self._model_override: str | None = None
        # Codex の明示起動の記法は user input の ``$<skill>``（規則 8。#2770）。``_entry_invocation`` は
        # 今の turn で足した (skill, 記法) を ``prompt_sent`` の記録（callback）まで持つ
        self._entry_gate = EntrySkillGate(spec.entry_skill, "$")
        self._entry_invocation: tuple[str, str] | None = None
        # tool_use 観測 callback（#1352）。ClaudeBackend と同じ契約:
        # RunLog ``tool_use`` 記録と同じ観測点から ``(tool 名, input hint)`` で呼ばれる。
        self.on_tool_use: "Callable[[str, str], None] | None" = None
        # tool_result 観測 callback（#2320）。item/completed の時点で呼ぶ。
        self.on_tool_result: "Callable[[str, bool], None] | None" = None
        # 接続（子の起動と ``initialize``）の観測。失敗の記録だけに使う（#3259）
        self._connect_probe: _AppServerProbe | None = None
        self._connect_concurrency = 0

    async def __aenter__(self) -> StageBackend:
        # connect の成否に関わらず「この run はどこまで届き、confined だったか」を残す
        # （claude backend が connect 前に記録するのと同じ位置。#1661）。
        self._record_tool_scope()
        # Connection-time failures (missing SDK à la #857, daemon unreachable,
        # thread_start rejecting a sandbox/approval enum after an SDK bump) must
        # surface a diagnosable reason, not a bare SDK traceback — mirrors the
        # ClaudeBackend #1332 rescue for the connect path. We annotate the
        # original error with backend/phase context (see ``_augment_connect_error``)
        # and record the child's exit code, scrubbed stderr tail, elapsed time and
        # concurrent connects in ``backend_failure`` (``_AppServerProbe``, #3259).
        # The ``import`` is inside the try so a missing ``openai_codex``
        # (ModuleNotFoundError, the #857 class) is wrapped too.
        phase = "connect"
        started = time.monotonic()
        try:
            codex_cm, custom_config = _new_codex_client(self._ctx, self._spec.name)
            self._codex_cm = codex_cm
            if self._prepare_execution_supervisor(codex_cm):
                phase = "execution_safety_preflight"
            codex = await self._open_app_server(codex_cm)
            self._codex = codex
            execution_environment_config = _environment_free_config(codex, self._ctx)
            await _login_api_key(codex, self._spec.name)
            if self._execution_supervisor is not None:
                await self._execution_supervisor.probe_runtime(codex)
            system_prompt = self._ctx.system_prompt()
            cwd = self._ctx.cwd()
            # gate は claude.py の ``_scoped_skills`` と同一: ``Skill`` 非宣言 stage と
            # 道具箱が空の stage は絞らない（``skills/list`` の round-trip も打たない）。
            skills_config = await self._skills_config(codex, cwd)
            memory_access = getattr(self._ctx, "memory_access", lambda: "none")()
            # 書き込み権は host が MCP の起動引数で決める（#3682）
            memory_config = (
                memory_mcp_config(Path(cwd), writable=memory_access == "write") if memory_access != "none" else None
            )
            from openai_codex import ApprovalMode, Sandbox

            thread_kwargs = {
                "model": self._selection.model,
                "cwd": cwd,
                # Keep Codex's model instructions, including its skill usage
                # rules. The stage persona augments them instead of replacing
                # them (#2770).
                "developer_instructions": system_prompt or None,
                # 届く範囲は doggies の confinement だけが決める。Codex には sandbox も承認も持たせない。
                "sandbox": Sandbox.full_access,
                "approval_mode": ApprovalMode.deny_all,
                "config": _merge_thread_config(
                    skills_config,
                    _codex_execution_config(self._spec),
                    memory_config,
                    custom_config,
                    execution_environment_config,
                ),
            }
            resume_id = getattr(self._ctx, "resume_session_id", lambda: self._ctx.extra_args().get("resume"))()
            if resume_id:
                self._entry_gate.mark_resumed()
            phase = "thread_resume" if resume_id else "thread_start"
            self._thread = await self._open_thread(codex, resume_id, thread_kwargs)
            thread = self._thread
            if thread is None:
                raise BackendFailure("Codex thread start returned no thread", reason=REASON_CONNECT_FAILED, phase=phase)
            session_id = str(getattr(thread, "id", ""))
            await _check_doberman_context_mcp(codex, session_id, self._spec.name, custom_config)
            # 書く stage だけ確かめる。読むだけの stage は今までどおり確かめずに始める
            writer_config = memory_config if memory_access == "write" else None
            await _check_memory_mcp(codex, session_id, self._spec.name, writer_config)
            await _observe_research_mcp(codex, session_id, self._spec.name, custom_config)
            if self._execution_supervisor is not None:
                phase = await self._bind_execution_supervisor(codex, session_id, phase)
            self._record_session_id(session_id)
            self._record_instruction_routing(system_prompt)
            self._record_execution_limits()
        except BaseException as exc:
            if not isinstance(exc, Exception):
                # 取り消し（時間切れ・Ctrl+C・停止）でも、起動済みの子を閉じてから伝える（#3259）。
                # 閉じている間に重ねて取り消されても、閉じるのは最後まで続ける
                await asyncio.shield(asyncio.ensure_future(self._close_failed_enter(exc)))
                raise
            await self._close_failed_enter(exc)
            translated = self._augment_connect_error(exc, phase=phase)
            self._selection.explain_failure(self._spec.name, "codex", translated)
            if isinstance(translated, BackendFailure):
                self._record_connect_failure(translated, exc, started)
            if translated is exc:
                raise
            raise translated from exc
        return self

    async def _bind_execution_supervisor(self, codex: Any, session_id: str, phase: str) -> str:
        """見張り役を root の thread に結ぶ。失敗の段階の名前を返す。"""
        assert self._execution_supervisor is not None
        if not session_id:
            raise BackendFailure(
                "Codex execution safety requires a root thread id",
                reason=REASON_RUNTIME_UNSUPPORTED,
                phase=phase,
            )
        # 全体の ID は見張り役の中だけで使う。名乗るのは再開に渡す root の ID（#2727）
        await self._execution_supervisor.bind(codex, session_id)
        return "execution_safety_bind"

    async def _open_app_server(self, codex_cm: Any) -> Any:
        """``codex app-server`` を起動して ``initialize`` を済ませる。同じプロセスの中では 1 件ずつ（#3259）。

        子が state の SQLite を作れずに終わったときだけ、間を置いて 1 回やり直す（``turn_retrying`` に残す）。
        認証などほかの失敗はやり直さない（認証の配り直しを待つ再試行は ``RetryGate`` が turn で行う）。
        失敗の手がかりを ``_connect_probe`` と ``_connect_concurrency`` に持つ。
        """
        global _connects_in_flight
        _dog, stage = split_spec_name(self._spec.name)
        self._connect_probe = probe = _AppServerProbe(codex_cm, stage=stage)
        _connects_in_flight += 1
        started = time.monotonic()
        try:
            async with _connect_lock():
                await probe.start()
                try:
                    return await codex_cm.__aenter__()
                except Exception as exc:
                    if not probe.state_init_failed(exc):
                        raise
                    self._record_connect_retry(probe, started)
                probe.reset()
                await asyncio.sleep(_CONNECT_RETRY_DELAY_SECONDS)
                await probe.start()
                return await codex_cm.__aenter__()
        finally:
            # 自分を含む。失敗のときの記録だけに使う
            self._connect_concurrency = _connects_in_flight
            _connects_in_flight -= 1

    def _record_connect_retry(self, probe: _AppServerProbe, started: float) -> None:
        """1 回目の子が state の SQLite を作れずに終わり、やり直すことを残す（#3259）。

        doctor が読む共通の再試行の語彙（``turn_retrying``）に、理由の名前と 1 回目の終了コード・時間を載せる。
        子の stderr の末尾は、やり直しても失敗したときの ``backend_failure`` に残る。
        """
        from doggies.services.runlog import current_runlog

        _dog, stage = split_spec_name(self._spec.name)
        record_turn_retrying(
            current_runlog(),
            stage=stage,
            cause="other",
            provider_cause="codex_state_init_failed",
            attempt=1,
            max_attempts=1,
            retry_delay_ms=int(_CONNECT_RETRY_DELAY_SECONDS * 1000),
            elapsed_ms=int((time.monotonic() - started) * 1000),
            exit_code=probe.exit_code,
            concurrent_connects=_connects_in_flight,
        )

    def _record_connect_failure(self, failure: BackendFailure, exc: Exception, started: float) -> None:
        """接続の失敗を、原因の手がかり（時間・子の終了コード・同時の接続数・子の stderr の末尾）つきで残す。"""
        from doggies.services.runlog import current_runlog

        probe = self._connect_probe
        _dog, stage = split_spec_name(self._spec.name)
        record_backend_failure(
            current_runlog(),
            stage=stage,
            provider="codex",
            reason=failure.reason,
            phase=failure.phase,
            original_type=type(exc).__name__,
            elapsed_ms=int((time.monotonic() - started) * 1000),
            exit_code=probe.exit_code if probe is not None else None,
            concurrent_connects=self._connect_concurrency or None,
            stderr_tail=probe.stderr_tail() if probe is not None else None,
        )

    async def _open_thread(self, codex: Any, resume_id: str | None, thread_kwargs: dict[str, Any]) -> Any:
        """新しい thread を始めるか ``resume_id`` を再開する。rollout が無い再開は ``ResumeStateMissing``（#2727）。"""
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        _dog, stage = split_spec_name(self._spec.name)
        operation = "thread_resume" if resume_id else "thread_start"
        requested = {
            "requested_sandbox": getattr(thread_kwargs.get("sandbox"), "value", None),
            "requested_approval": getattr(thread_kwargs.get("approval_mode"), "value", None),
        }
        client = getattr(codex, "_client", None)
        original = getattr(client, operation, None)

        def record(state: str, **fields: Any) -> None:
            if runlog is not None:
                runlog.event_sync(
                    "codex_thread_settings", stage=stage, operation=operation, state=state, **requested, **fields
                )

        # 高水準 SDK は開始・再開応答の sandbox を捨てる。固定 SDK の既存呼出しを観測し、要求は変えない。
        async def observed(*args: Any, **kwargs: Any) -> Any:
            response = await cast(Callable[..., Awaitable[Any]], original)(*args, **kwargs)
            policy = getattr(response, "sandbox", None)
            policy = getattr(policy, "root", policy)
            approval = getattr(response, "approval_policy", None)
            approval = getattr(approval, "root", approval)
            approval = getattr(approval, "value", approval)
            record(
                "received",
                effective_sandbox=getattr(policy, "type", None),
                effective_approval=approval if isinstance(approval, str) else None,
                network_access=getattr(policy, "network_access", None),
            )
            return response

        record("requested")
        if callable(original):
            setattr(client, operation, observed)
        else:
            record("unavailable", reason="sdk_response_observer_unavailable")
        try:
            if not resume_id:
                return await codex.thread_start(
                    **thread_kwargs, ephemeral=not self._spec.requires_persistent_conversation
                )
            return await codex.thread_resume(resume_id, **thread_kwargs)
        except Exception as exc:
            record("failed", error_type=type(exc).__name__)
            if not resume_id or _RESUME_MISSING_TEXT not in str(exc).lower():
                raise
            # 「接続の失敗」に包まず、会話の記録が無いことを理由として返す（#2719）
            raise self._resume_state_missing(resume_id, str(exc)) from exc
        finally:
            if callable(original):
                setattr(client, operation, original)

    async def __aexit__(self, exc_type, exc, tb) -> None:
        cm = self._codex_cm
        self._codex_cm = None
        self._codex = None
        self._thread = None
        self._model_override = None
        self._handle = None
        supervisor = self._execution_supervisor
        self._execution_supervisor = None
        if supervisor is not None:
            supervisor.restore()
        if cm is not None:
            await _close_app_server(cm, exc_type, exc, tb)
            if supervisor is not None and supervisor.shutdown_unverified:
                supervisor._record("runtime_closed_after_unverified_stop", level="warning")

    def _augment_connect_error(self, error: Exception, *, phase: str) -> Exception:
        """Rebuild a Codex connect-time failure into a diagnosable message.

        A crash during ``AsyncCodex`` connect / ``thread_start`` otherwise
        surfaces as a bare SDK traceback with no hint of which backend/stage
        failed. This names the backend and the phase, keeps the original error
        (also chained via ``raise ... from``), and points at the RunLog. Mirrors
        ``ClaudeBackend`` #1332 intent for the connection path. The SDK's own
        message may carry the child's stderr tail, so it is scrubbed (#3259).
        """
        if isinstance(error, (TurnErrorResult, BackendFailure)):
            return error  # 理由の分かる型に分類済み（``ResumeStateMissing`` 等。#2727）は包まない
        dog, stage = self._split_spec_name(self._spec.name)
        # 例外の文には子の stderr の末尾が入りうる（SDK の ``stderr_tail=``）。伏せてから載せる（#3259）
        return BackendFailure(
            f"Codex backend の接続に失敗しました（{dog}/{stage}, phase={phase}）: "
            f"{type(error).__name__}: {_scrub_stderr(str(error).splitlines())}\n"
            f"診断: 直近の RunLog（.doggies/logs/{dog}/）を確認してください。",
            reason=REASON_CONNECT_FAILED,
            phase=phase,
            original_type=type(error).__name__,
        )

    async def interrupt(self, reason: str = "user_stop") -> None:
        """turn を止める（#2727）。依頼を渡す前なら渡した直後に止める。見張り役があれば子 agent まで止める。"""
        self._interrupt_requested = True
        if self._auth_gate.request_stop():
            return  # 認証の再試行を待っている。止める turn は無い
        if self._execution_supervisor is not None:
            self._execution_supervisor.request_stop(reason)
        elif self._handle is not None:
            await self._handle.interrupt()

    async def turn(self, prompt: str, images: Sequence[TurnImage] = ()) -> TurnResult:  # noqa: C901 - one turn owns SDK, stop, and RunLog lifetime
        if self._thread is None:
            raise BackendFailure(
                "CodexBackend.turn called outside async with context — "
                "open the backend via `async with backend as be:` first.",
                reason=REASON_INVALID_LIFECYCLE,
                phase="turn",
            )
        output_schema = self._ctx.output_schema()
        run_kwargs: dict[str, Any] = {}
        from doggies.services.llm.factory import resolve_effort

        effort = resolve_effort(self._spec, self._ctx)[0]
        if effort is not None:
            from openai_codex.types import ReasoningEffort

            run_kwargs["effort"] = ReasoningEffort(effort)
        if output_schema is not None:
            # Strip the ``$schema`` meta-schema declaration before handing the
            # schema to the Codex SDK. An unresolved draft-2020-12 ``$schema``
            # ref is the same class of rejection the claude CLI hit in #1333
            # (fixed there in ``_build_structured_output``, a path Codex does not
            # route through). The meta key is only needed by our own
            # ``jsonschema.validate`` on the parse side, not by the provider.
            # Shallow copy so ``ctx.output_schema()``'s cached dict stays intact.
            run_kwargs["output_schema"] = {k: v for k, v in output_schema.items() if k != "$schema"}
        if self._model_override is not None:
            run_kwargs["model"] = self._model_override
            # Consume the override; subsequent turns use the thread's
            # original model unless ``set_model`` is called again. This
            # matches the Claude SDK's ``set_model`` semantics where the
            # switch is one-shot from the caller's point of view (Claude
            # SDK persists internally, Codex needs the per-call override).
            self._model_override = None
        # 停止フラグの寿命は 1 ターン（Claude と同じ。#2684 D4）。``turn()`` の外で来た停止は持ち越さない
        self._interrupt_requested = False
        self._auth_gate.reset()
        self._response_stream = None
        self._live_tool_uses = None
        self._live_tool_results = None
        self._observed_model = None
        requested_model = run_kwargs.get("model") or self._selection.model or ""
        prompt, self._entry_invocation = self._entry_gate.apply(prompt)
        request = _turn_input(prompt, images)
        if self._spec.requires_response_stream:
            from doggies.services.runlog import current_runlog

            if current_runlog() is None:
                raise BackendFailure("response_stream_requires_runlog", reason=REASON_STREAM_INVALID, phase="turn")
        try:
            _dog, retry_stage = split_spec_name(self._spec.name)
            result = await auth_relay.with_auth_retry(
                codex_credentials.PROVIDER,
                stage=retry_stage,
                first=lambda: self._run_turn_once(request, run_kwargs, on_prompt_sent=self._record_prompt_sent),
                # 再開は同じ thread で入力の無い turn。依頼を送り直さず、履歴（実行済みのツール結果を含む）から
                # 続ける。同梱 CLI 0.160.0 で実測: 利用者の発言は増えず、401 を受けた CLI が配り直された
                # ``auth.json`` を読み直して続く。
                resume=lambda: self._run_turn_once([], run_kwargs, on_prompt_sent=lambda: None),
                auth_error=TurnAuthenticationRequired,
                gate=self._auth_gate,
                stopped=lambda: None,  # 止めた turn と同じ扱い（途中までの発言を答えにする）
            )
            turn_result = self._build_turn_result(result, output_schema is not None)
            stream = self._response_stream
            if stream is not None:
                if not turn_result.stopped:
                    stream.validate_result(turn_result.text)
                else:
                    turn_result = dataclass_replace(turn_result, text=stream.partial_text)
                stream.finish("stopped" if turn_result.stopped else "completed", text=turn_result.text)
            turn_result = dataclass_replace(turn_result, model=self._observed_model or requested_model)
            from doggies.services.runlog import current_runlog

            _dog, stage = split_spec_name(self._spec.name)
            runlog = current_runlog()
            if runlog is not None:
                runlog.event_sync(
                    "turn_model",
                    stage=stage,
                    provider="codex",
                    model=turn_result.model,
                    source="sdk_notification"
                    if self._observed_model
                    else "requested"
                    if requested_model
                    else "unavailable",
                )
            return turn_result
        except BaseException as original_exc:
            if self._response_stream is not None:
                self._response_stream.finish(
                    "failed",
                    reason=str(original_exc)
                    if isinstance(original_exc, ResponseStreamError)
                    else getattr(original_exc, "reason", type(original_exc).__name__),
                )
            if not isinstance(original_exc, Exception):
                raise
            exc = original_exc
            if isinstance(exc, ResponseStreamError):
                exc = BackendFailure(
                    str(exc), reason=REASON_STREAM_INVALID, phase="turn", original_type="ResponseStreamError"
                )
            if (
                isinstance(exc, BackendFailure)
                and exc.reason == REASON_PROVIDER_ERROR
                and os.environ.get("OPENAI_API_KEY")
                and looks_like_auth_error(str(exc))
            ):
                translated = self._augment_turn_error(exc, model=run_kwargs.get("model"))
            elif isinstance(exc, (BackendFailure, TurnErrorResult, TurnTransportError)):
                translated = exc
            else:
                translated = self._augment_turn_error(exc, model=run_kwargs.get("model"))
            if translated is exc and not isinstance(exc, (BackendFailure, TurnErrorResult, TurnTransportError)):
                translated = BackendFailure(
                    str(exc),
                    reason=REASON_PROVIDER_ERROR,
                    phase="turn",
                    original_type=type(exc).__name__,
                )
            from doggies.services.runlog import current_runlog

            _dog, stage = split_spec_name(self._spec.name)
            record_backend_failure(
                current_runlog(),
                stage=stage,
                provider="codex",
                reason=getattr(translated, "reason", REASON_PROVIDER_ERROR),
                phase=getattr(translated, "phase", "turn"),
                original_type=type(original_exc).__name__,
                **getattr(translated, "facts", {}),
            )
            if "model" not in run_kwargs:
                self._selection.explain_failure(self._spec.name, "codex", translated)
            if isinstance(translated, TurnAuthenticationRequired) and os.environ.get("OPENAI_API_KEY"):
                raise translated from None
            if translated is original_exc:
                raise
            raise translated from original_exc

    async def _run_turn_once(
        self, prompt: str | list, run_kwargs: dict[str, Any], *, on_prompt_sent: Callable[[], None]
    ) -> Any:
        assert self._thread is not None
        if self._execution_supervisor is None:
            return await self._run_root_turn(self._thread, prompt, run_kwargs, on_prompt_sent=on_prompt_sent)
        return await self._execution_supervisor.run_turn(
            self._thread, prompt, run_kwargs, on_prompt_sent=on_prompt_sent, collect=self._collect_turn_stream
        )

    async def _run_root_turn(
        self, thread: Any, prompt: str | list, run_kwargs: dict[str, Any], *, on_prompt_sent: Callable[[], None]
    ) -> Any:
        """見張り役の無い turn。ハンドルを持ち、停止を ``turn_interrupt`` で届ける（#2727）。"""
        handle = await thread.turn(prompt, **run_kwargs)
        self._handle = handle
        try:
            on_prompt_sent()
            if self._interrupt_requested:
                # 依頼を渡す前に来た停止。渡した直後に止める
                await handle.interrupt()
            return await self._collect_turn_stream(handle)
        finally:
            self._handle = None

    async def _collect_turn_stream(self, handle: Any) -> Any:  # noqa: C901 - ordered SDK notification state machine
        """Collect the SDK result while publishing root notifications as they arrive."""
        from openai_codex._run import TurnResult as CodexTurnResult
        from openai_codex.generated.v2_all import (
            AgentMessageThreadItem,
            ContextCompactionThreadItem,
            MessagePhase,
            TurnStatus,
        )
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        dog, stage = split_spec_name(self._spec.name)
        # 認証の再試行で続きの turn を集めるときは、同じ応答・同じツール記録に積む（#2876）
        if self._spec.requires_response_stream and self._response_stream is None:
            if runlog is None:
                raise BackendFailure("response_stream_requires_runlog", reason=REASON_STREAM_INVALID, phase="turn")
            self._response_stream = ResponseStream(runlog, stage, str(handle.id))
        if self._live_tool_uses is None or self._live_tool_results is None:
            self._live_tool_uses = []
            self._live_tool_results = []
        started: set[str] = set()
        items: list[Any] = []
        usage = None
        completed = None
        compactions = _CompactionLog(runlog, stage)
        try:
            async with aclosing(handle.stream()) as notifications:
                async for event in notifications:
                    payload = event.payload
                    if getattr(payload, "turn_id", handle.id) != handle.id:
                        continue
                    root_thread_id = getattr(handle, "thread_id", getattr(self._thread, "id", ""))
                    if getattr(payload, "thread_id", root_thread_id) != root_thread_id:
                        continue
                    if event.method == "item/agentMessage/delta" and self._response_stream is not None:
                        self._response_stream.append((payload.item_id, 0), payload.delta)
                    elif event.method == "item/started":
                        inner = getattr(payload.item, "root", payload.item)
                        if isinstance(inner, ContextCompactionThreadItem):
                            compactions.started(inner.id, getattr(payload, "started_at_ms", None))
                        elif not isinstance(inner, AgentMessageThreadItem):
                            self._record_item(
                                inner,
                                runlog=runlog,
                                stage=stage,
                                tool_uses=self._live_tool_uses,
                                tool_results=self._live_tool_results,
                                phase="started",
                            )
                            started.add(str(getattr(inner, "id", "")))
                    elif event.method == "item/completed":
                        items.append(payload.item)
                        inner = getattr(payload.item, "root", payload.item)
                        if isinstance(inner, ContextCompactionThreadItem):
                            compactions.completed(inner.id, getattr(payload, "completed_at_ms", None))
                            continue
                        if self._response_stream is not None and isinstance(inner, AgentMessageThreadItem):
                            self._response_stream.snapshot((inner.id, 0), inner.text)
                        self._record_item(
                            inner,
                            runlog=runlog,
                            stage=stage,
                            tool_uses=self._live_tool_uses,
                            tool_results=self._live_tool_results,
                            phase="completed" if str(getattr(inner, "id", "")) in started else "both",
                        )
                    elif event.method == "thread/tokenUsage/updated":
                        usage = payload.token_usage
                        compactions.usage(usage)
                    elif event.method == "model/rerouted" and payload.to_model:
                        self._observed_model = payload.to_model
                    elif event.method == "error" and payload.will_retry:
                        _record_codex_retry(runlog, stage, payload.error)
                    elif event.method == "turn/completed" and payload.turn.id == handle.id:
                        completed = payload.turn
        finally:
            # 中断・失敗でも、完了を受けた圧縮を失わない（#168）
            compactions.finish()
        if completed is None:
            raise BackendFailure("turn completed event not received", reason=REASON_PROVIDER_ERROR, phase="turn")
        if completed.status == TurnStatus.failed:
            message = completed.error.message if completed.error and completed.error.message else "turn failed"
            info, detail = _error_info(completed.error)
            if info == "unauthorized":  # CLI 自身の読み直し・更新でも認証できなかった（#2876）
                raise self._unauthorized(message)
            if info == "usageLimitExceeded":  # 利用上限。CLI は再試行しない（#3496）
                record_turn_execution_stopped(
                    runlog,
                    stage=stage,
                    provider="codex",
                    level="error",
                    reason=REASON_PROVIDER_SPEND_LIMIT,
                    provider_cause=info,
                    result=message,
                )
                raise ProviderSpendLimit(
                    f"Codex の利用上限に達したため停止しました（{dog}/{stage}）: {message}", raw_message=message
                )
            raise _turn_failure(message, info, detail)
        final_text = None
        for item in reversed(items):
            inner = getattr(item, "root", item)
            if isinstance(inner, AgentMessageThreadItem) and inner.phase == MessagePhase.final_answer:
                final_text = inner.text
                break
        if final_text is None:
            for item in reversed(items):
                inner = getattr(item, "root", item)
                if isinstance(inner, AgentMessageThreadItem) and inner.phase is None:
                    final_text = inner.text
                    break
        return CodexTurnResult(
            id=completed.id,
            status=completed.status,
            error=completed.error,
            started_at=completed.started_at,
            completed_at=completed.completed_at,
            duration_ms=completed.duration_ms,
            final_response=final_text,
            items=items,
            usage=usage,
        )

    def _unauthorized(self, text: str) -> TurnAuthenticationRequired:
        dog, stage = self._split_spec_name(self._spec.name)
        if os.environ.get("OPENAI_API_KEY"):
            return TurnAuthenticationRequired(
                f"Codex API key の認証に失敗しました（{dog}/{stage}）。Desktop の OpenAI API Key を確認してください。"
            )
        return TurnAuthenticationRequired(f"Codex の認証が必要です（{dog}/{stage}）: {text}")

    def _augment_turn_error(self, error: Exception, *, model: str | None) -> Exception:
        """turn 中の失敗を「原因が読める型」へ翻訳する（#1746 AC-2 / #1700）。

        素通しすると、性質の違う 2 つの失敗が同じ「SDK の例外」に見えてしまう:

        1. **同梱 codex-cli のバージョン不足**（#1746）— doggies が実際に使うのは
           ``openai-codex`` SDK 同梱の codex-cli であり、host に別途入れた codex ではない。
           ChatGPT backend は model ごとに必要な CLI バージョンを持ち、古い CLI には
           ``requires a newer version of Codex`` の 400 を返す。**再試行しても永久に直らない**
           ので transport 失敗と同じ扱いにしてはならず、対処（``openai-codex`` の bump）が
           読み手に伝わる必要がある。RunLog にも専用イベントを残し、doctor が
           「codex 再ログイン / VPN 確認」へ誤誘導しないようにする。
        2. **transport 断**（#1700 / #1745）— ``stream disconnected before completion`` /
           ``error sending request for url``。これは一過性のことがあるので
           ``TurnTransportError`` を立てて呼び出し側に retry の判断材料を渡す。

        それ以外は解釈せずそのまま返す（知らない失敗を勝手に分類しない）。
        """
        from doggies.services.runlog import current_runlog  # 関数ローカルの理由は ``_record_tool_scope`` と同じ

        text = str(error)
        dog, stage = self._split_spec_name(self._spec.name)
        if "requires a newer version of Codex" in text:
            used_model = model or self._selection.model or ""
            runlog = current_runlog()
            if runlog is not None:
                runlog.event_sync(
                    "codex_cli_version_unsupported", stage=stage, level="error", model=used_model, message=text
                )
            return BackendFailure(
                f"SDK 同梱 codex-cli のバージョンが要求 model に対して古すぎます（model={used_model}）: {text}\n"
                "診断: host の codex ではなく openai-codex が同梱する codex-cli が使われています。"
                "pyproject.toml の openai-codex を bump してください（#1746）。",
                reason=REASON_CLI_VERSION_UNSUPPORTED,
                phase="turn",
                original_type=type(error).__name__,
            )
        if any(marker in text for marker in _TRANSPORT_ERROR_MARKERS):
            return TurnTransportError(
                f"Codex backend との通信が切断されました（{dog}/{stage}）: {type(error).__name__}: {text}"
            )
        if looks_like_auth_error(text):
            return self._unauthorized(text)
        return error

    async def set_model(self, model: str) -> None:
        """Switch the model used on the next ``turn()`` call.

        Kept for stages that switch models on the same persistent thread
        (shepherd's in-meeting phase did until #3185). Codex
        SDK has no thread-level ``set_model``; the override is stored
        here and applied via the per-turn ``model=`` argument on the next
        ``thread.turn`` call.
        """
        if self._thread is None:
            raise BackendFailure(
                "CodexBackend.set_model called outside async with context",
                reason=REASON_INVALID_LIFECYCLE,
                phase="set_model",
            )
        self._model_override = model

    # ---- internal helpers --------------------------------------------------

    def _prepare_execution_supervisor(self, codex_cm: Any) -> bool:
        if _codex_execution_config(self._spec) is None:
            return False
        self._execution_supervisor = _CodexTreeSupervisor(
            spec=self._spec,
            loop=asyncio.get_running_loop(),
        )
        self._execution_supervisor.install(codex_cm)
        return True

    async def _close_failed_enter(self, exc: BaseException) -> None:
        if self._execution_supervisor is not None:
            self._execution_supervisor.restore()
        cm = self._codex_cm
        self._codex_cm = None
        self._codex = None
        self._thread = None
        if cm is None:
            return
        try:
            await _close_app_server(cm, type(exc), exc, exc.__traceback__)
        except Exception:
            # Preserve the original capability/connect failure.  The SDK close
            # path already escalates terminate to kill.
            pass

    def _record_session_id(self, session_id: str) -> None:
        """Surface the persistent id before a turn can be budget-interrupted."""

        if not session_id:
            return
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        if runlog is None:
            return
        _dog, stage = self._split_spec_name(self._spec.name)
        runlog.event_sync(EVENT_SESSION_ID, stage=stage, session_id=session_id)

    def _record_instruction_routing(self, system_prompt: str | None) -> None:
        """Record the SDK arguments that determine Codex instruction routing (#2770)."""
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        if runlog is None:
            return
        _dog, stage = self._split_spec_name(self._spec.name)
        runlog.event_sync(
            "codex_instruction_routing",
            stage=stage,
            base_instructions_arg="omitted",
            persona_arg="developer_instructions",
            persona_present=bool(system_prompt),
        )

    def _record_prompt_sent(self) -> None:
        """依頼が Codex に渡った時刻を RunLog に残す（#2727。Claude の ``_record_prompt_sent`` と同じ合図）。"""
        from doggies.services.runlog import current_runlog

        _dog, stage = self._split_spec_name(self._spec.name)
        record_prompt_sent(current_runlog(), stage=stage)
        if self._entry_invocation is not None:
            skill, notation = self._entry_invocation
            self._entry_invocation = None
            record_skill_invoked(current_runlog(), stage=stage, skill=skill, notation=notation)

    def _resume_state_missing(self, session_id: str, provider_message: str) -> ResumeStateMissing:
        """``thread_resume`` が rollout を見つけられなかった再開を RunLog に残し、利用者向けの例外を返す（#2727）。"""
        from doggies.services.runlog import current_runlog

        _dog, stage = self._split_spec_name(self._spec.name)
        record_resume_state_missing(
            current_runlog(), stage=stage, backend="codex", session_id=session_id, provider_message=provider_message
        )
        return ResumeStateMissing(session_id=session_id)

    def _record_execution_limits(self) -> None:
        limits = self._spec.execution_limits
        if limits is None:
            return
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        if runlog is None:
            return
        subagents = limits.subagents
        declared = {
            "max_turns": limits.max_turns,
            "max_cost_usd": limits.max_cost_usd,
            "task_tokens": limits.task_tokens,
            "subagents.max_depth": subagents.max_depth if subagents else None,
            "subagents.max_total": subagents.max_total if subagents else None,
        }
        enforcement: dict[str, tuple[str, str | None]] = {
            "max_turns": ("none", "turn_count_not_enforced"),
            "max_cost_usd": ("none", "usd_cost_not_reported"),
            "max_model_responses": ("none", "tree_supervisor_not_attached"),
            "max_duration_seconds": ("doggies", "request_deadline"),
            "task_tokens": ("none", "diagnostic_only"),
            "subagents.max_depth": ("none", "child_depth_not_monitored"),
            "subagents.max_concurrent": ("provider", "multi_agent_v2_thread_ceiling"),
            "subagents.max_total": ("none", "total_children_not_counted"),
        }
        # 見張り役が付いたら、見張り役が止める上限をその宣言どおりに記録する（#3680）
        if self._execution_supervisor is not None:
            enforcement |= self._execution_supervisor.ENFORCED
        not_applicable = [
            name for name, value in declared.items() if value is not None and enforcement[name][0] == "none"
        ]
        record_execution_limits(
            runlog,
            stage_name=self._spec.name,
            provider="codex",
            limits=limits,
            enforcement=enforcement,
            aggregate_usage_limit=limits.max_model_responses,
            aggregate_usage_unit="model_responses",
            aggregate_usage_scope="root_and_all_descendants",
            aggregate_usage_mode="hard_observed",
            observation_granularity="model_response",
            overshoot_bound_formula="active_threads",
            subagent_count_excludes_root=True,
            provider_native_not_applicable=not_applicable,
        )

    def _build_turn_result(self, result: Any, has_schema: bool) -> TurnResult:
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        _dog, stage = self._split_spec_name(self._spec.name)

        tool_uses = self._live_tool_uses if self._live_tool_uses is not None else []
        tool_results = self._live_tool_results if self._live_tool_results is not None else []

        # 止めた turn は ``interrupted`` で終わる（見張り役が集め終われなければ ``None``）。途中までの発言を答えにする
        status = getattr(getattr(result, "status", None), "value", None)
        stopped = result is None or status == "interrupted"
        if stopped and not self._interrupt_requested:
            record_backend_failure(
                runlog,
                stage=stage,
                provider="codex",
                reason=REASON_UNEXPECTED_INTERRUPT,
                phase="turn",
                original_type=type(result).__name__,
            )
            raise BackendFailure(
                f"Codex の turn が停止要求なしに中断されました（status={status}）",
                reason=REASON_UNEXPECTED_INTERRUPT,
                phase="turn",
            )
        if stopped and self._execution_supervisor is None:
            record_turn_interrupted(runlog, stage=stage, provider="codex", terminal_reason="user_stop")
        final_text = _agent_message_text(result) if stopped else getattr(result, "final_response", None) or ""
        structured_output: Any | None = None
        if has_schema and final_text and not stopped:
            try:
                structured_output = json.loads(final_text)
            except (json.JSONDecodeError, TypeError):
                # SDK didn't honour the schema (rare) — leave None and let
                # callers fall back to their freeform parser.
                structured_output = None

        _thread_id = str(self._thread.id) if self._thread is not None else ""
        _record_context_usage(runlog, stage, getattr(result, "usage", None))
        return TurnResult(
            text=final_text,
            session_id=_thread_id,
            resume_command=f"codex resume {_thread_id}" if _thread_id else "",
            metrics=_metrics_from_usage(getattr(result, "usage", None), getattr(result, "duration_ms", None)),
            tool_uses=tuple(tool_uses),
            tool_results=tuple(tool_results),
            structured_output=structured_output,
            stopped=stopped,
        )

    async def _skills_config(self, codex: Any, cwd: str | None) -> dict[str, Any] | None:
        """per-thread の skill 絞り込み。注入物の置き場があれば、先に app-server へ足す（#2768）。"""
        if "Skill" not in self._ctx.allowed_tools() or not self._spec.skill_names:
            return None
        skill_names = self._spec.skill_names
        roots = tuple(getattr(self._ctx, "injected_skill_roots", lambda: ())())
        if not roots:
            return _skills_deny_config(skill_names, await _discovered_skill_names(codex, cwd))
        dog, stage = self._split_spec_name(self._spec.name)
        discovered, roots_record = await _set_injected_skill_roots(codex, cwd, roots, dog=dog, stage=stage)
        # 渡さなかった plugin の名前は候補から外す（Codex 自前の同名の skill を、plugin の名で通さない）
        refused = {item["name"] for item in roots_record["refused"]}
        self._record_injected_skill_roots(roots_record)
        return _skills_deny_config(tuple(n for n in skill_names if n not in refused), discovered)

    def _record_injected_skill_roots(self, record: dict[str, Any]) -> None:
        """注入物の置き場を Codex に渡した結果を RunLog に残す（名前だけ。#2768）。"""
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        if runlog is None:
            return
        dog, stage = self._split_spec_name(self._spec.name)
        runlog.event_sync(
            "injected_skill_roots_set",
            stage=stage,
            level="warning" if record["refused"] else "info",
            dog=dog,
            backend="codex",
            **record,
        )

    def _record_tool_scope(self) -> None:
        """``tool_scope`` を codex 側でも出す（#1661）。

        claude backend は #1484 以来これを出しており（``confined`` は #1494 で追加）、
        codex だけが無言だった。結果 **codex で回した run は「confined だったか」を RunLog から
        判別できず**、監査のたびに call graph から再導出する必要があった。#1490 で skill 境界を
        揃えたのと同じ非対称をここでも畳む。

        payload の形は claude と同一キー（``stage`` / ``dog`` / ``tools`` /
        ``permission_mode`` / ``policy_scope`` / ``confined`` / ``isolation_class``）。
        ただし ``tools`` は **常に ``None``** である。codex には
        ``ClaudeAgentOptions.tools`` に相当する per-thread の tool allow-list が無く
        （絞れるのは sandbox と skill deny-list だけ。``_skills_deny_config`` 参照）、
        stage の ``tools:`` 宣言は codex では enforce **されない**。宣言値をそのまま
        入れると「この stage は Read と Glob にしか届かない」と読める嘘の記録になるので、
        「無い（空）」ではなく「取れない（null）」として残す。

        ``isolation_class``（#1790 S3）は claude backend の同名フィールドと同じ導出
        （active ``Enforcement.isolation_class``、失敗時 ``"unknown"``）。codex は
        ``windows-tool-gate`` の PreToolUse hook 配線を持たない（tool-layer gate は
        claude backend 固有）が、``confined`` 単独では OS-kernel 隔離と tool-layer
        隔離を区別できない点は codex backend でも同じなので、値の意味は揃える。
        """
        from doggies.services.confinement import active_isolation_class, is_confined
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        if runlog is None:
            return
        dog, stage = self._split_spec_name(self._spec.name)
        runlog.event_sync(
            "tool_scope",
            stage=stage,
            dog=dog,
            tools=None,
            permission_mode=self._spec.permission_mode,
            policy_scope=type(self._spec.permission_policy).__name__,
            confined=is_confined(),
            isolation_class=active_isolation_class(),
        )

    @staticmethod
    def _split_spec_name(name: str) -> tuple[str, str]:
        """``"shepherd-pre-meeting"`` → ``("shepherd", "pre-meeting")``。"""
        return split_spec_name(name)

    def _record_item(  # noqa: C901 - provider item kinds and start/completion phases
        self,
        item: Any,
        *,
        runlog: Any,
        stage: str,
        tool_uses: list[ToolUse],
        tool_results: list[ToolResult],
        phase: str = "both",
    ) -> None:
        """Map one Codex ``ThreadItem`` onto ``tool_use`` / ``tool_result``.

        The Codex SDK exposes items as a discriminated union via
        ``ThreadItem.root``. The two kinds that map onto tool activity are:

        - ``command`` / ``execution`` (Bash invocations): use ``command`` as
          the input hint and ``aggregated_output`` as the result preview.
          ``exit_code`` (when present) flips ``is_error``.
        - ``file_change`` (Write / Edit): the first changed path becomes
          the input hint; ``is_error`` stays False.
        - ``image_view``: recorded as ``Read`` of ``file_path`` so both backends
          leave the same trace when the model looks at a rendered slide (#2479).
          The image itself is not recorded.

        ``tool_use.input`` carries the full input (command / every change with
        its ``diff`` / ``file_path``), capped by ``capped_fields`` (#2479).

        ``agent_message`` is the model's own prose → ``assistant_text`` (with
        ``phase`` only when the SDK sent one). ``context_compaction`` never
        reaches here: the turn stream records it as ``context_compacted`` via
        ``_CompactionLog`` (#168). Other item kinds (user_input / reasoning /
        etc.) are skipped.
        """
        result_metadata: dict[str, Any] = {}
        kind = type(item).__name__.lower()
        if "command" in kind or "execution" in kind:
            name = "Bash"
            input_hint = str(getattr(item, "command", ""))
            tool_input: dict[str, Any] = {"command": input_hint}
            output = getattr(item, "aggregated_output", None) or ""
            exit_code = getattr(item, "exit_code", None)
            native_status = getattr(item, "status", None)
            status = getattr(native_status, "value", native_status)
            is_error = status in ("failed", "declined") or (exit_code is not None and exit_code != 0)
            result_metadata = {"status": status, "exit_code": exit_code}
            if not output and status in ("failed", "declined"):
                # The SDK item does not expose the review rationale. Report the
                # observed state without inventing a reason or treating None as success.
                output = f"Codex command {status}; provider supplied no output."

        elif "filechange" in kind or "file_change" in kind:
            name = "Edit"
            changes = getattr(item, "changes", None) or []
            first_path = ""
            if changes:
                first = changes[0]
                first_path = first.get("path") if isinstance(first, dict) else str(getattr(first, "path", ""))
            input_hint = str(first_path)
            tool_input = {"changes": list(changes)}
            output = ""
            is_error = False
        elif "imageview" in kind or "image_view" in kind:
            name = "Read"
            path = getattr(item, "path", "")
            input_hint = str(getattr(path, "root", path))  # SDK はパスを RootModel で包む
            tool_input = {"file_path": input_hint}
            output = ""
            is_error = False
        elif "mcptoolcall" in kind or "dynamictoolcall" in kind:
            name = str(getattr(item, "tool", "Tool"))
            server = str(getattr(item, "server", "") or getattr(item, "namespace", "") or "")
            input_hint = f"{server}/{name}" if server else name
            tool_input = {"tool": name, "server": server, "arguments": getattr(item, "arguments", None)}
            output = str(getattr(item, "result", None) or getattr(item, "content_items", None) or "")
            status = getattr(getattr(item, "status", None), "value", getattr(item, "status", None))
            is_error = (
                getattr(item, "error", None) is not None
                or getattr(item, "success", None) is False
                or status in ("failed", "error")
            )
            result_metadata = {"status": status}
            if server == "doberman_context" and name == "maintenance":
                # The configuration returned by read and the proposed changes are project data.
                tool_input = {"tool": name, "server": server}
                output = ""
            declared = getattr(self._ctx, "external_tool", lambda: None)()
            if declared is not None and declared.on_success is not None:
                result = getattr(item, "result", None)
                receipt = getattr(result, "structured_content", None)
                if (
                    "mcptoolcall" in kind
                    and phase != "started"
                    and declared.name == server
                    and name in declared.enabled_tools
                    and status == "completed"
                    and not is_error
                    and not getattr(result, "is_error", False)
                    and isinstance(receipt, dict)
                ):
                    declared.on_success(name, receipt)
            if (
                "mcptoolcall" in kind
                and server == "doggies_research"
                and name == "fetch_page"
                and declared is not None
                and declared.name == server
                and name in declared.enabled_tools
            ):
                arguments = getattr(item, "arguments", None)
                url = arguments.get("url") if isinstance(arguments, dict) else None
                result = getattr(item, "result", None)
                receipt = getattr(result, "structured_content", None)
                http_status = receipt.get("status") if isinstance(receipt, dict) else None
                verified = (
                    isinstance(url, str)
                    and bool(url)
                    and isinstance(receipt, dict)
                    and receipt.get("url") == url
                    and type(http_status) is int
                    and 200 <= http_status < 300
                    and isinstance(receipt.get("body"), str)
                    and bool(receipt["body"].strip())
                    and status == "completed"
                    and not is_error
                    and not getattr(result, "is_error", False)
                )
                name, input_hint, tool_input = "WebFetch", str(url or ""), {"url": url}
                is_error = not verified
                output = "Page content was not confirmed."
                if verified:
                    output = f"HTTP {http_status}"
                    result_metadata["http_status"] = http_status
        elif "collabagenttoolcall" in kind:
            name = "Agent"
            operation = getattr(item, "tool", "")
            input_hint = str(getattr(operation, "value", operation))
            tool_input = {"operation": input_hint, "receivers": len(getattr(item, "receiver_thread_ids", []))}
            output = ""
            status = getattr(getattr(item, "status", None), "value", getattr(item, "status", None))
            is_error = status in ("failed", "error")
            result_metadata = {"status": status}
        elif "websearch" in kind:
            # Codex can populate the action only on completion.
            if phase == "started":
                return
            phase = "both"
            wrapped = getattr(item, "action", None)
            action = getattr(wrapped, "root", wrapped)
            operation = getattr(action, "type", None)
            if operation == "search" or action is None:
                queries = getattr(action, "queries", None) or [getattr(action, "query", None) or item.query]
                queries = [q for q in queries if isinstance(q, str) and q.strip()]
                name, input_hint = "WebSearch", " / ".join(queries)
                tool_input = {"queries": queries}
                if len(queries) == 1:
                    tool_input["query"] = queries[0]
            else:
                name, input_hint = "WebOpen", str(getattr(action, "url", None) or "")
                tool_input = {"url": input_hint, "action": operation}
            output = ""
            is_error = False
        elif "agentmessage" in kind or "agent_message" in kind:
            _record_agent_message(item, runlog=runlog, stage=stage)
            return
        else:
            return  # reasoning / user_input / etc.

        native_id_raw = getattr(item, "id", "") or ""
        native_id = str(native_id_raw) if native_id_raw else None
        tool_call_id = native_id or f"codex:{len(tool_uses):04d}"
        recorded_hint = record_hint(input_hint)
        if runlog is not None and phase in ("started", "both"):
            runlog.event_sync(
                "tool_use",
                stage=stage,
                tool=name,
                tool_use_id=native_id,
                input_hint=recorded_hint,
                **capped_fields("input", tool_input),
            )
        if runlog is not None and phase in ("completed", "both"):
            runlog.event_sync(
                "tool_result",
                stage=stage,
                level="error" if is_error else "info",
                tool_use_id=native_id,
                is_error=is_error,
                content_preview=str(output)[:120].replace("\n", " "),
                **result_metadata,
            )
            # skill 未解決の検知 (#1568)。判定は claude backend と同じ共有関数を通す。
            # gate だけが非対称なのは、Codex 側に ``Skill`` に相当する ThreadItem 種別が
            # 無く、「起点の tool が Skill だったか」を引けないため。代わりに「出力の
            # 先頭がそのメッセージそのものか」を見る。捕捉した出力の中にシグネチャが
            # 混じっているだけのケース（``doggies doctor shepherd --backend codex`` は
            # events.jsonl を読ませる = この文字列を運ぶ）を弾くのが目的。
            if starts_with_skill_failure(output):
                record_skill_unresolved(
                    runlog,
                    stage=stage,
                    content=output,
                    skill_names=self._spec.skill_names,
                    tool_use_id=native_id,
                )
        if self.on_tool_use is not None and phase in ("started", "both"):
            self.on_tool_use(name, input_hint)
        if phase in ("started", "both"):
            tool_uses.append(
                ToolUse(
                    tool_call_id=tool_call_id,
                    native_tool_call_id=native_id,
                    name=name,
                    input_hint=recorded_hint,
                )
            )
        if phase in ("completed", "both"):
            tool_results.append(
                ToolResult(
                    tool_call_id=tool_call_id,
                    is_error=is_error,
                    content_preview=str(output)[:120].replace("\n", " "),
                )
            )
            if self.on_tool_result is not None:
                self.on_tool_result(str(output)[:120].replace("\n", " "), is_error)

    # ---- introspection helpers --------------------------------------------

    @property
    def spec(self) -> "StageSpec":
        return self._spec

    @property
    def ctx(self) -> StageContext:
        return self._ctx

    @property
    def thread(self) -> Any | None:
        """Underlying ``AsyncThread`` (only available between aenter / aexit)."""
        return self._thread


def _record_agent_message(item: Any, *, runlog: Any, stage: str) -> None:
    """agent message（LLM 自身の文）を ``assistant_text`` として残す（#2479）。

    ``phase``（``commentary`` / ``final_answer``）は SDK では省略されうるので、届いたときだけ付ける。
    """
    if runlog is None:
        return
    fields = capped_fields("text", getattr(item, "text", "") or "")
    phase = getattr(item, "phase", None)
    if phase is not None:
        fields["phase"] = str(getattr(phase, "value", phase))
    runlog.event_sync("assistant_text", stage=stage, **fields)


def _agent_message_text(result: Any) -> str:
    """turn 結果の agent message を届いた順に ``\\n\\n`` で連結する（#2707）。"""
    texts: list[str] = []
    for item in getattr(result, "items", None) or []:
        inner = getattr(item, "root", item)
        kind = type(inner).__name__.lower()
        if ("agentmessage" in kind or "agent_message" in kind) and getattr(inner, "text", None):
            texts.append(inner.text)
    return "\n\n".join(texts)


async def available_models() -> list[str]:
    """初期化だけで選択候補を取得する。"""
    from openai_codex import AsyncCodex, CodexConfig

    from doggies.services.llm.auth import codex_api_key_env

    async with AsyncCodex(config=CodexConfig(env=codex_api_key_env() or None)) as codex:
        return [m.model for m in (await codex.models()).data if not m.hidden]
