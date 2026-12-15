# pylint: disable=too-many-lines
"""``StageBackend`` implementation backed by ``claude-agent-sdk``.

How a turn flows:

1. The dog adapter builds a ``_StageContext`` from the resolved profile
   (cwd / model / system_prompt path / extra_args / env) and calls
   ``factory.resolve(spec, ctx=ctx)`` to get a ``ClaudeBackend``.
2. ``async with backend as be:`` opens a single ``ClaudeSDKClient`` whose
   ``ClaudeAgentOptions`` are built from ``ctx.allowed_tools``,
   ``spec.permission_mode``, and a ``HookMatcher`` synthesised from
   ``spec.permission_policy``.
3. ``await be.turn(prompt)`` calls ``client.query(prompt)`` and walks the
   ``receive_response`` stream, recording every ``tool_use`` /
   ``tool_result`` block into the current RunLog. The terminal
   ``ResultMessage`` becomes a ``TurnResult`` (``text`` + ``session_id`` +
   ``TurnMetrics`` + tool activity).
4. ``__aexit__`` closes the SDK client.

The class is intentionally self-contained — it owns all the SDK-level
helpers (message walking, hook construction, metrics extraction) so the
rest of the codebase only sees the ``StageBackend`` Protocol.

Persistent-conversation behaviour (``shepherd.listen``): adapters call
``be.turn(prompt)`` 1..N times across the same ``async with`` block; the
SDK client survives across turns. For one-shot stages (husky decomposer
etc.) ``N=1`` and the lifecycle is identical.
"""

from __future__ import annotations

from doggies.services.llm.model_settings import ModelSelection, resolve_model

import asyncio
import base64
import os
import re
import sys
import tempfile
import uuid
import warnings
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace as dataclass_replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable, Literal, cast

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    CLIConnectionError,
    CLINotFoundError,
    ClaudeSDKClient,
    HookContext,
    HookInput,
    HookJSONOutput,
    HookMatcher,
    ProcessError,
    ResultError,
    ResultMessage,
    SystemMessage,
    TaskNotificationMessage,
    TextBlock,
    ThinkingBlock,
    UserMessage,
    create_sdk_mcp_server,
    tool,
)
from claude_agent_sdk.types import (
    HookEvent,
    McpServerConfig,
    PermissionMode,
    StreamEvent,
    SyncHookJSONOutput,
    SystemPromptFile,
)

from doggies.assets import REPO_ROOT
from doggies.services.claude import debug_log_path
from doggies.domain.common.permissions import (
    DefaultBashDenyPolicy,
    NoBashPolicy,
    ReadOnlyBashPolicy,
)
from doggies.domain.common.ports import (
    EVENT_SESSION_ID,
    PermissionDecision,
    PermissionPolicy,
    StageBackend,
    StageContext,
    ToolResult,
    ToolUse,
    TurnImage,
    TurnMetrics,
    TurnResult,
    WriteDenial,
)
from doggies.services.llm.backend.claude_memory import MEMORY_SERVER, MEMORY_TOOLS, build_memory_server
from doggies.services.llm import auth_relay, claude_credentials
from doggies.services.llm import claude_endpoint
from doggies.services.llm.auth import AUTH_REMEDY, looks_like_auth_error
from doggies.services.llm.hints import capped_fields
from doggies.services.llm.hints import recorded_hint as record_hint
from doggies.services.llm.backend import (
    BackendFailure,
    EntrySkillGate,
    ProviderSpendLimit,
    REASON_CONNECT_FAILED,
    REASON_INVALID_LIFECYCLE,
    REASON_PROVIDER_ERROR,
    REASON_STREAM_INVALID,
    REASON_UNEXPECTED_TOOLS,
    ResumeStateMissing,
    TurnAuthenticationRequired,
    TurnBudgetExhausted,
    TurnErrorResult,
    TurnResponseInterrupted,
    TurnSleepInterrupted,
)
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
    tool_result_text,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from claude_agent_sdk import Transport

    from doggies.services.llm.ports import ExecutionLimits, StageSpec
    from doggies.services.runlog import RunLog


# resume 先の transcript が CLI 側に無いときの文言（2026-10-20 実測、``errors`` に載る。#2610）。
_RESUME_MISSING_TEXT = "no conversation found with session id"


# Concrete policy classes the Claude backend has been validated to honour.
# The factory imports this tuple to capability-check ``StageSpec.permission_policy``
# at startup. Adding a new policy class to ``domain/common/permissions.py``
# requires adding it here (otherwise the factory will reject specs that use
# it, which is the intended fail-loud behaviour).
CLAUDE_SUPPORTED_POLICIES: tuple[type, ...] = (
    NoBashPolicy,
    DefaultBashDenyPolicy,
    ReadOnlyBashPolicy,
)


# ---------------------------------------------------------------------------
# Tool activity recording — feeds RunLog ``tool_use`` / ``tool_result`` rows.
# ---------------------------------------------------------------------------


_INTERESTING_TOOLS = {"WebFetch", "WebSearch", "Write", "Bash", "PowerShell"}


def _tool_use_hint(tool_input: dict) -> str:
    """tool 入力の代表値を 1 つ取り出す（切り詰めない生値）。"""
    for key in ("url", "query", "file_path", "command"):
        value = tool_input.get(key)
        if value:
            return str(value)
    return ""


def _tool_error_summary(tool_content: object) -> str:
    # 正規化規則（SDK の block リスト → 1 本の文字列）は runlog_bridge が単一の実装を持つ。
    # ここは「120 文字のプレビューにする」ぶんだけを足す。
    return tool_result_text(tool_content)[:120].replace("\n", " ")


# この turn で ``Skill`` tool として起動された tool_use の native id 集合 (#1568)。
#
# skill 未解決の判定を「Skill tool の呼び出しが解決に失敗した」ケースだけに絞る gate に使う。
# 偽陽性対策であると同時に意味的にも正しい — 他の tool の出力に ``Unknown skill: …`` という
# 文字列が混じっていても、それはこのターンの skill 解決の失敗ではない（本 Issue #1568 の
# 本文を読ませた turn や、``events.jsonl`` を読ませる turn が実際にその文字列を運ぶ）。
#
# tool_use を記録する時点で ``Skill`` かどうかは分かっているので、そこで id を集めておく。
# tool_result ごとに ``tool_uses`` 配列を線形に舐めると 1 turn で O(n²) になる（長い調査の
# turn は 1 turn に数十〜数百の tool 呼び出しを積む）。


# ---------------------------------------------------------------------------
# Permission hook — translates ``PermissionPolicy`` (Bash) into a
# ``HookMatcher`` callback the Claude SDK fires on every ``PreToolUse``.
#
# File-tool / Bash path confinement to ``project_dir`` (Issue #869/#874, PR
# #873) was removed in S5a/#980: OS-native enforcement (bwrap/seatbelt/windows,
# epic #935) now physically confines the whole process to project_dir, making
# the LLM-level PreToolUse guard redundant regardless of backend.
# ---------------------------------------------------------------------------


# ``None`` matches every tool. Bash still gets the ``PermissionPolicy``
# classification; everything else is checked against the stage's declared set
# (#1484). Scoping the matcher to ``"Bash"`` left MCP tools ungated, and
# ``ClaudeAgentOptions.tools`` cannot cover them — ``--tools`` only restricts
# built-ins, so account-level connectors (claude.ai Microsoft 365 etc.) stay
# present in the session no matter what a stage declares.
_PERMISSION_HOOK_MATCHER = None

# ``windows-tool-gate``（#1790 S3）が gate する直接ファイルツールと、そのパス引数を持つ
# ``tool_input`` フィールド名。write 系（``_FILE_WRITE_TOOLS``）は ``write_roots`` を、それ以外
# （読み取り専用）は ``read_roots`` を基準に判定する。この tool → field の対応表は Claude Agent SDK
# 固有の語彙なので、confinement 側ではなくここ（claude_agent_sdk を import する backend）が持つ
# （``tool_gate.py`` のモジュール docstring / ``_tool_use_hint`` と同じ置き場の判断）。
_FILE_TOOL_PATH_FIELDS = {
    "Read": "file_path",
    "Edit": "file_path",
    "Write": "file_path",
    "NotebookEdit": "notebook_path",
    "Glob": "path",
    "Grep": "path",
}
_FILE_WRITE_TOOLS = frozenset({"Write", "Edit", "NotebookEdit"})

# Tools the CLI injects on its own, which no stage declares and none may lose.
# ``StructuredOutput`` appears whenever ``output_format`` is set (measured: a
# session with ``tools=[Read, Glob, Grep]`` reports exactly those three plus
# ``StructuredOutput``). Only exempts the ``tool_not_in_stage_scope`` check
# below — Bash policy, the path gate, and each dog's write gate still apply.
_IMPLICITLY_ALLOWED_TOOLS = frozenset({"StructuredOutput"})

# Tools kept out of ``on_tool_use`` (the tool-activity feed). ``StructuredOutput`` is how the
# answer itself is handed back, not agent activity, so reporting it is noise on every turn.
# RunLog still records it. Deliberately separate from ``_IMPLICITLY_ALLOWED_TOOLS``: passing
# the stage gate and being left out of the activity feed are different decisions.
_ACTIVITY_SUPPRESSED_TOOLS = frozenset({"StructuredOutput"})


def _scoped_skills(allowed_tools: list[str], skill_names: tuple[str, ...]) -> list[str] | None:
    """``ClaudeAgentOptions.skills`` に渡す値を決める (#1483)。

    ``Skill`` を宣言している stage には自犬の leaf 名だけを渡し、user scope に
    同居する他犬 / ユーザー手置きの skill を候補から外す。``Skill`` を宣言しない
    stage、および ``core/skills/{dog}/`` を持たない stage では ``None`` (SDK の
    auto-configuration なし = 従来の挙動) に倒す。後者を空リストにしないのは、
    「1 つも指定子が付かない状態で listing が絞られるか」が未実測で、その未検証
    挙動に既存 stage を乗せないため。
    """
    if "Skill" not in allowed_tools or not skill_names:
        return None
    return list(skill_names)


def _hook_pass_through() -> HookJSONOutput:
    return {"continue_": True, "suppressOutput": True}


class _SubagentExecutionState:
    """Turn-local subagent circuit breaker and lifecycle observer.

    Claude's public start/stop hook payload does not expose ``parent_id`` or
    ``depth``. We reserve that metadata at the preceding ``Agent`` PreToolUse
    hook and bind it to the next start event. Husky's depth-one contract makes
    every permitted parent the root, so this is deterministic for that stage.
    """

    def __init__(self, limits: "ExecutionLimits", *, dog: str, stage: str) -> None:
        self._limits = limits
        self._dog = dog
        self._stage = stage
        self.reset()

    def reset(self) -> None:
        self._reserved_total = 0
        self._pending: list[tuple[str, int]] = []
        self._active: dict[str, tuple[str, int]] = {}

    def _event(self, event: str, *, level: str = "info", **payload: object) -> None:
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync(event, stage=self._stage, level=level, dog=self._dog, **payload)

    def reserve(self, hook_input: HookInput) -> tuple[str, str] | None:
        subagents = self._limits.subagents
        if subagents is None:
            return None
        raw_parent = hook_input.get("agent_id")
        parent_id = str(raw_parent) if raw_parent else "root"
        parent_depth = self._active.get(parent_id, ("root", 0))[1] if parent_id != "root" else 0
        requested_depth = parent_depth + 1

        if subagents.max_depth is not None and requested_depth > subagents.max_depth:
            return self._reject(
                hook_input,
                parent_id=parent_id,
                depth=requested_depth,
                limit_name="subagents.max_depth",
                limit_value=subagents.max_depth,
                current_value=requested_depth,
            )
        if subagents.max_total is not None and self._reserved_total >= subagents.max_total:
            return self._reject(
                hook_input,
                parent_id=parent_id,
                depth=requested_depth,
                limit_name="subagents.max_total",
                limit_value=subagents.max_total,
                current_value=self._reserved_total + 1,
            )

        self._reserved_total += 1
        self._pending.append((parent_id, requested_depth))
        return None

    def _reject(
        self,
        hook_input: HookInput,
        *,
        parent_id: str,
        depth: int,
        limit_name: str,
        limit_value: int,
        current_value: int,
    ) -> tuple[str, str]:
        reason = limit_name.replace(".", "_") + "_reached"
        self._event(
            "execution_limit_rejected",
            level="warning",
            agent_id=None,
            parent_id=parent_id,
            depth=depth,
            active=len(self._active),
            total=self._reserved_total,
            limit_name=limit_name,
            limit_value=limit_value,
            current_value=current_value,
            tool_use_id=hook_input.get("tool_use_id"),
        )
        detail = (
            f"{limit_name}={limit_value} に達したため、新しい Agent は起動できない。"
            "別の Agent を再生成せず、完了済み結果を回収して作業をまとめること。"
        )
        return reason, detail

    async def on_start(
        self,
        hook_input: HookInput,
        _tool_use_id: str | None,
        _context: HookContext,
    ) -> HookJSONOutput:
        agent_id = str(hook_input.get("agent_id") or "")
        parent_id, depth = self._pending.pop(0) if self._pending else ("root", 1)
        if agent_id:
            self._active[agent_id] = (parent_id, depth)
        self._event(
            "subagent_started",
            agent_id=agent_id or None,
            parent_id=parent_id,
            depth=depth,
            active=len(self._active),
            total=self._reserved_total,
            agent_type=hook_input.get("agent_type"),
        )
        return _hook_pass_through()

    async def on_stop(
        self,
        hook_input: HookInput,
        _tool_use_id: str | None,
        _context: HookContext,
    ) -> HookJSONOutput:
        agent_id = str(hook_input.get("agent_id") or "")
        parent_id, depth = self._active.pop(agent_id, ("root", 1))
        self._event(
            "subagent_stopped",
            agent_id=agent_id or None,
            parent_id=parent_id,
            depth=depth,
            active=len(self._active),
            total=self._reserved_total,
            agent_type=hook_input.get("agent_type"),
        )
        return _hook_pass_through()


# 拒否されたときにモデルへ返す説明。``reason`` の機械ラベル（``no_bash_policy`` 等）だけを
# 返していた頃は、モデルがそれを「人間が承認すれば通る」と解釈し、**存在しない承認ダイアログ**
# の承認をユーザーへ求めてターンが空転していた（#1484）。doggies は headless で SDK を駆動し、
# ``can_use_tool`` も ``--permission-prompt-tool`` も持たないため、承認 UI はどの host にも無い。
_NO_APPROVAL_NEXT_STEP = (
    "ユーザーに権限の承認を求めてはならない。この手段は使えないと述べ、"
    "手持ちのツールでの代替案か、ユーザー自身が手で行う手順を返すこと。"
)
_DENY_GUIDANCE = (
    "この拒否は stage の権限設計による確定的なもので、あとから承認して覆せるものではない。"
    "doggies は headless で動いており、ユーザーが操作できる権限承認ダイアログはどこにも存在しない。"
    + _NO_APPROVAL_NEXT_STEP
)


def _hook_decision_output(decision: PermissionDecision, reason: str) -> SyncHookJSONOutput:
    """Build the ``PreToolUse`` hook output.

    ``reason`` stays the RunLog ADR's machine label; the model-facing
    ``permissionDecisionReason`` gets the label plus ``_DENY_GUIDANCE`` on a
    deny so the model doesn't invent an approval flow that cannot exist
    (#1484). The two strings are deliberately separate — RunLog consumers
    (jq recipes keyed on ``reason``) must not see the prose.
    """
    message = f"{reason}: {_DENY_GUIDANCE}" if decision == "deny" else reason
    return {
        "continue_": True,
        "suppressOutput": True,
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": message,
        },
    }


def _record_permission_decision(
    hook_input: HookInput,
    *,
    dog: str,
    stage: str,
    decision: str,
    reason: str,
    hint: str,
    policy_class_name: str,
    tool: str = "Bash",
) -> None:
    """Emit a ``permission_decision`` event to the current RunLog (if any).

    The event vocabulary (``decision`` / ``reason`` / ``policy_scope`` /
    ``command_hint``) matches the RunLog vocabulary so existing
    jq recipes and summary aggregation keep working. ``tool`` is the actual
    intercepted tool (``"Bash"`` or a file tool); ``hint`` is the command or
    path that drove the decision (truncated for the ``command_hint`` field).
    """
    from doggies.services.runlog import current_runlog

    runlog = current_runlog()
    if runlog is None:
        return
    runlog.event_sync(
        "permission_decision",
        stage=stage,
        level="warn" if decision == "deny" else "info",
        dog=dog,
        tool=tool,
        tool_use_id=hook_input.get("tool_use_id"),
        agent_id=hook_input.get("agent_id"),
        agent_type=hook_input.get("agent_type"),
        decision=decision,
        reason=reason,
        command_hint=hint[:120].replace("\n", " "),
        policy_scope=policy_class_name,
    )


def _policy_decision_reason(policy: PermissionPolicy, command: str, decision: str) -> str:
    """Pick the ``reason`` string for the ``permission_decision`` event.

    Labels (``"sudo"`` / ``"read_only_bash"`` / ``"mutating_bash_allowed"``
    etc.) are the RunLog ADR's documented vocabulary; existing jq filters
    keyed on these strings continue to work.
    """
    if not command.strip():
        return "missing_command"
    from doggies.domain.common.permissions import _dangerous_reason

    dangerous = _dangerous_reason(command)
    if dangerous is not None:
        return dangerous
    if decision == "allow":
        if isinstance(policy, ReadOnlyBashPolicy):
            return "read_only_bash"
        return "mutating_bash_allowed"
    if isinstance(policy, NoBashPolicy):
        return "no_bash_policy"
    if isinstance(policy, ReadOnlyBashPolicy):
        return "mutating_bash_denied"
    return "denied"


def _shell_decision(
    policy: PermissionPolicy, tool_name: str, command: str, declared: set[str]
) -> tuple[PermissionDecision, str]:
    """PowerShell を POSIX の読み取り専用判定へ流さない（#3143）。"""
    if tool_name == "PowerShell" and tool_name not in declared:
        return "deny", "tool_not_in_stage_scope"
    decision = policy.evaluate_bash(command)
    if tool_name == "PowerShell" and not isinstance(policy, DefaultBashDenyPolicy):
        decision = "deny"
    return decision, _policy_decision_reason(policy, command, decision)


def _build_permission_hook(  # noqa: C901  (Bash / パス / 宣言 / 書き込みの 4 ゲートを直列に並べるだけ。各分岐は単純)
    policy: PermissionPolicy,
    *,
    dog: str,
    stage: str,
    declared_tools: tuple[str, ...] = (),
    implicitly_allowed_tools: frozenset[str] = frozenset(),
    tool_gate_roots: tuple[tuple[Path, ...], tuple[Path, ...]] | None = None,
    cwd: str | None = None,
    write_gate: "Callable[[str, dict], str | WriteDenial | None] | None" = None,
    execution_state: _SubagentExecutionState | None = None,
):
    """Return an async ``PreToolUse`` hook gating every tool call.

    Four gates, in order:

    - **Bash** is classified by ``policy`` (the policy class IS the capability
      declaration — the factory uses ``type(policy) in supports_policies`` — and
      all three concrete policies deny the dangerous-pattern set, so the RunLog
      ``reason`` keeps its forensic value regardless of which policy a stage
      picks). Bash is never path-gated (see ``windows_tool_gate`` module
      docstring: tool-layer confinement cannot see inside a shell command).
    - **Direct file tools** (``_FILE_TOOL_PATH_FIELDS``) are checked against
      ``tool_gate_roots`` when set (``windows-tool-gate``, #1790 S1+S2+S3). A
      path outside the applicable roots is denied with reason
      ``"path_outside_project"``. ``tool_gate_roots is None`` (not under
      tool-gate — the common case, e.g. macOS/seatbelt) skips this gate
      entirely; OS-native enforcement already confines the whole process
      there (#980).
    - **Everything else** must appear in ``declared_tools`` (the stage's
      ``tools:`` frontmatter plus any in-process MCP tool names the dog merged
      in). ``ClaudeAgentOptions.tools`` already enforces this for built-ins, but
      MCP tools sit outside ``--tools``' reach, so a stage would otherwise still
      see whatever connectors the host account has attached (#1484).
      ``implicitly_allowed_tools`` is exempted from this one check; the caller
      passes ``_IMPLICITLY_ALLOWED_TOOLS`` only when ``output_format`` is set,
      since that is the only time the CLI injects them (#2252).
    - **The dog's own write gate** (``write_gate``, #1955) runs last, on calls the
      three gates above would have allowed — a tool the stage may not use must
      never reserve anything. It returns a deny reason or ``None``. A bare ``str``
      is recorded under the default machine label ``"scope_locked"``; a
      ``WriteDenial`` names its own label (#1998) so distinct dog-level denials
      stay countable apart in the RunLog. Either way the prose reaches the model
      verbatim. Optional (``None`` = no dog-specific exclusion). Note ``Bash``
      consults it inside its own branch, since that branch returns before reaching
      the tail.
    - **Subagent execution limits** reserve an allowed ``Agent`` call only after
      every permission gate above has passed. A rejected spawn denies that tool
      call while leaving the root turn alive to collect completed results.

    ``declared_tools`` defaults to empty for callers that only exercise the Bash
    path; an empty set means "gate Bash only", not "deny everything". A file
    tool that passes the path gate still falls through to this scope check.
    """
    policy_name = type(policy).__name__
    declared = set(declared_tools)
    # hook 構築時に 1 度だけ解決する（tool 呼び出しごとに import しない）。tool_gate は
    # stdlib のみに依存する leaf module なので循環の心配はない。
    from doggies.services.confinement.tool_gate import path_within_roots

    def scope_denial(hook_input: HookInput, tool_name: str) -> SyncHookJSONOutput | None:
        """Ask the dog's write gate, turning a returned reason into a deny output.

        A bare ``str`` keeps the #1955 default label; a ``WriteDenial`` carries its
        own (#1998). The label goes to the RunLog, the prose to the model.
        """
        if write_gate is None:
            return None
        denial = write_gate(tool_name, dict(hook_input.get("tool_input") or {}))
        if denial is None:
            return None
        reason, detail = (denial.reason, denial.detail) if isinstance(denial, WriteDenial) else ("scope_locked", denial)
        _record_permission_decision(
            hook_input,
            dog=dog,
            stage=stage,
            decision="deny",
            reason=reason,
            hint=detail,
            tool=tool_name,
            policy_class_name=policy_name,
        )
        return _hook_decision_output("deny", f"{reason}: {detail}")

    def execution_denial(hook_input: HookInput, tool_name: str) -> SyncHookJSONOutput | None:
        if tool_name != "Agent" or execution_state is None:
            return None
        rejected = execution_state.reserve(hook_input)
        if rejected is None:
            return None
        reason, detail = rejected
        _record_permission_decision(
            hook_input,
            dog=dog,
            stage=stage,
            decision="deny",
            reason=reason,
            hint=reason,
            tool="Agent",
            policy_class_name=policy_name,
        )
        return _hook_decision_output("deny", f"{reason}: {detail}")

    async def hook(
        hook_input: HookInput,
        _tool_use_id: str | None,
        _context: HookContext,
    ) -> HookJSONOutput:
        tool_name = str(hook_input.get("tool_name") or "")
        if tool_name in {"Bash", "PowerShell"}:
            command = str(hook_input.get("tool_input", {}).get("command", ""))
            decision, reason = _shell_decision(policy, tool_name, command, declared)
            if decision == "allow":
                # 許可される Bash だけが予約を取りに行く。拒否される命令に作業フォルダを
                # 押さえさせない。
                denial = scope_denial(hook_input, tool_name)
                if denial is not None:
                    return denial
            _record_permission_decision(
                hook_input,
                dog=dog,
                stage=stage,
                decision=decision,
                reason=reason,
                hint=command,
                tool=tool_name,
                policy_class_name=policy_name,
            )
            return _hook_decision_output(decision, reason)
        if tool_gate_roots is not None and tool_name in _FILE_TOOL_PATH_FIELDS:
            field = _FILE_TOOL_PATH_FIELDS[tool_name]
            raw = hook_input.get("tool_input", {}).get(field)
            if raw:
                read_roots, write_roots = tool_gate_roots
                roots = write_roots if tool_name in _FILE_WRITE_TOOLS else read_roots
                try:
                    allowed = path_within_roots(str(raw), cwd or ".", roots)
                except Exception:
                    # Fail-closed: a security gate must not fail open on an
                    # unexpected/malformed path.
                    allowed = False
                if not allowed:
                    _record_permission_decision(
                        hook_input,
                        dog=dog,
                        stage=stage,
                        decision="deny",
                        reason="path_outside_project",
                        hint=str(raw),
                        tool=tool_name,
                        policy_class_name=policy_name,
                    )
                    return _hook_decision_output("deny", "path_outside_project")
        if declared and tool_name and tool_name not in declared and tool_name not in implicitly_allowed_tools:
            _record_permission_decision(
                hook_input,
                dog=dog,
                stage=stage,
                decision="deny",
                reason="tool_not_in_stage_scope",
                hint=tool_name,
                tool=tool_name,
                policy_class_name=policy_name,
            )
            return _hook_decision_output("deny", "tool_not_in_stage_scope")
        denial = scope_denial(hook_input, tool_name) or execution_denial(hook_input, tool_name)
        if denial is not None:
            return denial
        return _hook_pass_through()

    return hook


# ---------------------------------------------------------------------------
# CLI の ask を畳む — doggies に ask は無い（#3141）。
#
# Claude Code は allow ルール・``acceptEdits``・``PreToolUse`` の allow より前に安全確認を
# 評価し、確かめられないと「許可しますか」（ask）を返す。headless の doggies には答える人が
# いないので、答えは「檻」と「stage の宣言」と「書き込み先」だけから決める。届く範囲は
# 檻が決め（#980）、使える道具は stage の宣言が決めるので、人の確認という第三の問いは残らない。
#
# ---------------------------------------------------------------------------


# ask を拒否したときにモデルへ返す説明。趣旨は ``_DENY_GUIDANCE`` と同じ（承認 UI は無い）だが、
# 理由は檻の種類か宣言で、stage の権限設計とは限らないので文面を分ける。
_ASK_DENY_GUIDANCE = (
    "この操作は実行前の確認が必要と判定されたが、doggies は headless で動いており、"
    "確認に答える人も権限承認ダイアログも存在しないため、確定的に拒否された。" + _NO_APPROVAL_NEXT_STEP
)


# Windows の 8.3 短縮名（``GIT~1`` が ``.git`` を指す）。名前からは元が隠しかを判定できないので通さない。
# 短縮名は拡張子を除いて 8 文字以内なので、それより長い名前（``report~2026.md``）は当たらない。
_SHORT_NAME = re.compile(r"(?=[^.]{1,8}(?:\.|\Z))[^.]*~\d+(?:\.[^.]{0,3})?\Z")
# 環境変数の綴り（``$VAR`` / ``${VAR}`` / ``%VAR%``）。同梱 CLI は macOS で ``file_path`` の ``$USER`` を
# 展開しなかった（2026-11-12 実測）が、Windows は未実測なので通さない。``売上120%.md`` は当たらない。
_ENV_SPELLING = re.compile(r"\$\{?[A-Za-z_]|%[A-Za-z_][A-Za-z0-9_]*%")


# stellar:debt(scope) 「犬が書いてよい場所」の線を、檻とは別にここ（Claude の接続部）へ仮置きしている。
# この線は ask が来た書き込みにしか効かず（ask なしで通る書き込み・Bash の shell 経由・Codex には
# 効かない）、CLI と OS のパス解決を文字列で真似ている。upgrade: 檻が project の中の host 実行領域
# （``.git`` など）への書き込みを止めるようになったら、この関数と ``_SHORT_NAME`` / ``_ENV_SPELLING``
# を消し、``_resolve_cli_ask`` を「檻の中 × os-kernel × 宣言済み」に戻す（#3151）。
def _ask_path_denial(path: str, cwd: str) -> str | None:
    """``path`` が project の中の、隠しでない場所を指さないとき、その理由の機械ラベルを返す（#3141）。

    檻が守るのは犬のプロセスの届く範囲だけである。犬が ``.git/hooks`` や ``.vscode/tasks.json``、
    ``.envrc`` に書いた中身は、利用者や doggies の host 側が後で git・エディタ・シェルを使った
    ときに**檻の外で**動く。そうした設定は慣習として ``.`` で始まる名前に置かれるので、名前の
    一覧を持たず「``.`` で始まる要素を 1 つも通らない」ことを条件にする（一覧は必ず漏れる）。

    symlink 越しの迂回を塞ぐため実体のパスで判定し、ここでの解決と CLI・OS の解決が食い違う
    綴り（``~`` のホーム、Windows の末尾の ``.`` と空白・``:`` の代替ストリーム・8.3 短縮名）は
    通さない。パスを持たない呼び出し（``Glob`` / ``Grep`` の既定）は cwd を指す。
    """
    if not path:
        return None
    raw_parts = re.split(r"[\\/]+", path)
    # ``~`` は CLI がホームへ解く。環境変数の綴りは展開されうる。末尾の ``.`` と空白は Windows の正規化が黙って落とす
    # （``.git.`` → ``.git``）ので、正規化の前の綴りで見る。
    if (
        path.startswith("~")
        or _ENV_SPELLING.search(path)
        or any(part not in (os.curdir, os.pardir) and part != part.rstrip(". ") for part in raw_parts)
    ):
        return "path_alias_spelling"
    try:
        root = os.path.realpath(cwd)
        relative = os.path.relpath(os.path.realpath(os.path.join(root, path)), root)
    except (OSError, ValueError):
        return "path_unresolved"
    if relative == os.curdir:
        return None
    parts = re.split(r"[\\/]+", relative)
    if parts[0] == os.pardir:
        return "path_outside_project"
    if any(part.startswith(".") for part in parts):
        return "hidden_path"
    if any(":" in part or _SHORT_NAME.match(part) for part in parts):
        return "path_alias_spelling"
    return None


def _resolve_cli_ask(
    tool_name: str,
    *,
    path_denial: str | None,
    declared: frozenset[str],
    confined: bool,
    isolation_class: str,
) -> tuple[Literal["allow", "deny"], str]:
    """CLI の ask への答えと、その理由の機械ラベルを決める（#3141）。

    allow は次の 5 つがすべて成り立つときだけ:

    - 檻の中で動いている（``confined``）。``isolation_class`` は檻の名前から引くだけで、
      檻が適用済みかは示さないので、両方を見る。
    - その檻が OS レベルでプロセスを閉じ込めている（``os-kernel``）。``tool-layer`` は
      shell の中を見られず、``unknown`` は何も保証しない。
    - 道具が stage の宣言に入っている。``PreToolUse`` の宣言チェックは宣言が空の stage
      （``tools: []``）では働かないので、アカウントの MCP コネクタの ask がここまで届く。
      空の宣言は「何も許さない」と読む（宣言の判定が ``PreToolUse`` とここの 2 か所にあるのは、
      その穴をここで受けているため。穴は ``PreToolUse`` の側にある。#3152）。
    - 道具が、対象のパスを引数に持つファイルツールである（``_FILE_TOOL_PATH_FIELDS``）。
      Bash などは、どこへ書くかをこの hook から確かめられないので通さない。
    - そのパスが project の中の、隠しでない場所である（``_ask_path_denial`` が ``None``）。
    """
    if not confined:
        return "deny", "not_confined"
    if isolation_class != "os-kernel":
        return "deny", "tool_layer_cage" if isolation_class == "tool-layer" else "isolation_unknown"
    if tool_name not in declared:
        return "deny", "tool_not_in_stage_scope"
    if tool_name not in _FILE_TOOL_PATH_FIELDS:
        return "deny", "not_a_file_tool"
    if path_denial is not None:
        return "deny", path_denial
    return "allow", "os_kernel_cage"


def _build_ask_hook(*, dog: str, stage: str, declared: frozenset[str], cwd: str):
    """Return an async ``PermissionRequest`` hook answering every CLI ask (#3141).

    檻の種類によらず常に登録する。deny でも「ask が来た」ことが ``cli_ask_resolved`` として
    RunLog に残る（憲章 5）。``PreToolUse`` が deny した呼び出しはここへ届かないので、Bash の
    分類・path gate・犬の write gate はこの hook の手前で効いたままである。``declared`` は stage の
    宣言に、CLI が自分で足す道具（``_IMPLICITLY_ALLOWED_TOOLS``）を合わせた集合。
    """

    async def hook(
        hook_input: HookInput,
        tool_use_id: str | None,
        _context: HookContext,
    ) -> HookJSONOutput:
        from doggies.services.confinement import active_isolation_class, is_confined
        from doggies.services.runlog import current_runlog

        tool_name = str(hook_input.get("tool_name") or "")
        path = str((hook_input.get("tool_input") or {}).get(_FILE_TOOL_PATH_FIELDS.get(tool_name, ""), "") or "")
        confined, isolation_class = is_confined(), active_isolation_class()
        behavior, reason = _resolve_cli_ask(
            tool_name,
            path_denial=_ask_path_denial(path, cwd),
            declared=declared,
            confined=confined,
            isolation_class=isolation_class,
        )
        if (runlog := current_runlog()) is not None:
            runlog.event_sync(
                "cli_ask_resolved",
                stage=stage,
                level="info" if behavior == "allow" else "warn",
                dog=dog,
                tool=tool_name,
                # ``PermissionRequest`` の入力は ``tool_use_id`` を持たないことがある（実測）。callback の引数で補う。
                tool_use_id=hook_input.get("tool_use_id") or tool_use_id,
                agent_id=hook_input.get("agent_id"),
                agent_type=hook_input.get("agent_type"),
                decision=behavior,
                reason=reason,
                isolation_class=isolation_class,
                confined=confined,
            )
        decision: dict[str, Any] = {"behavior": behavior}
        if behavior == "deny":
            decision["message"] = f"{reason}: {_ASK_DENY_GUIDANCE}"
        return {
            "continue_": True,
            "suppressOutput": True,
            "hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision},
        }

    return hook


# ---------------------------------------------------------------------------
# Metrics extraction.
# ---------------------------------------------------------------------------


def _message_session_id(message: object) -> str:
    """Extract the Claude session id from any SDK message that exposes one.

    The init ``SystemMessage`` (subtype ``"init"``) carries it inside its
    ``data`` dict; ``AssistantMessage`` and the task/session messages expose a
    ``session_id`` attribute directly. Returns ``""`` when the message carries
    none (so the caller keeps looking on the next message). Used to announce the
    session id early enough that a mid-flight kill still has it (Issue #1302).
    """
    data = getattr(message, "data", None)
    if isinstance(data, dict):
        sid = data.get("session_id")
        if isinstance(sid, str) and sid:
            return sid
    sid = getattr(message, "session_id", None)
    return sid if isinstance(sid, str) and sid else ""


# CLI 2.1.277 以降、resume した呼び出しの ``total_cost_usd`` は session の過去分を含む（#2466 で実測）。
_SESSION_CUMULATIVE_COST_FROM = (2, 1, 277)


def _record_cli_version(runlog: Any, stage: str, data: dict) -> bool:
    """init の CLI 版と、その版での費用の集計範囲を RunLog に残す。消費側は版の表を持たない。"""
    version = data.get("claude_code_version")
    if not isinstance(version, str) or not version:
        return False
    parts = re.match(r"(\d+)\.(\d+)\.(\d+)", version)
    cumulative = parts is not None and tuple(map(int, parts.groups())) >= _SESSION_CUMULATIVE_COST_FROM
    scope = "session_cumulative" if cumulative else "call"
    runlog.event_sync("cli_version", stage=stage, claude_code_version=version, cost_scope=scope)
    return True


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_bool(value: object) -> bool:
    return isinstance(value, bool)


def _is_str(value: object) -> bool:
    return isinstance(value, str)


# ``get_context_usage()`` の応答のうち RunLog に残す key（SDK 名 → RunLog 名と型）。それ以外
# （``categories`` / ``memoryFiles`` / ``mcpTools`` / ``agents`` / ``gridRows``）は値を残さず名前だけ残す（#2667）。
_CONTEXT_USAGE_FIELDS: dict[str, tuple[str, Callable[[object], bool]]] = {
    "totalTokens": ("total_tokens", _is_number),
    "maxTokens": ("max_tokens", _is_number),
    "rawMaxTokens": ("raw_max_tokens", _is_number),
    "percentage": ("percentage", _is_number),
    "isAutoCompactEnabled": ("auto_compact_enabled", _is_bool),
    "autoCompactThreshold": ("auto_compact_threshold", _is_number),
    "model": ("model", _is_str),
}
# turn 末の文脈量取得に許す秒数。CLI が control request に答えないとき turn を止めないため。
_CONTEXT_USAGE_TIMEOUT_S = 10.0


def _project(source: Mapping[str, object], fields: dict[str, tuple[str, Callable[[object], bool]]]) -> dict:
    """許可した key を型を確かめて写し、落とした key は ``dropped_fields`` に名前だけ残す（憲章 5）。"""
    payload: dict[str, Any] = {}
    dropped: list[str] = []
    for key, value in source.items():
        spec = fields.get(key)
        if spec is not None and spec[1](value):
            payload[spec[0]] = value
        else:
            dropped.append(str(key))
    payload["dropped_fields"] = sorted(dropped)
    return payload


def _record_system_message(acc: "_TurnAccumulator", message: SystemMessage, *, runlog: Any, stage: str) -> None:
    """CLI の ``system`` message のうち RunLog に残す subtype。

    ``init`` の CLI 版、``compact_boundary``、``api_retry``（#3103）。
    """
    if message.subtype == "init" and not acc.cli_version_recorded:
        acc.cli_version_recorded = _record_cli_version(runlog, stage, message.data or {})
    elif message.subtype == "compact_boundary":
        _record_compact_boundary(runlog, stage, message.data)
    elif message.subtype == "api_retry":
        _record_api_retry(runlog, stage, message.data if isinstance(message.data, dict) else {})


# CLI の ``api_retry`` の ``error`` の分類 → 共通の再試行原因（#3103）。HTTP 応答の無い ``unknown`` は回線側。
_API_RETRY_CAUSES = {
    "rate_limit": "rate_limit",
    "overloaded": "server_error",
    "server_error": "server_error",
    "authentication_failed": "auth",
    "cloud_credential_error": "auth",
}


def _record_api_retry(runlog: Any, stage: str, data: dict) -> None:
    """CLI が API 呼び出しを再試行する前の知らせを ``turn_retrying`` にする（#3103）。ターンは続く。"""
    error = data.get("error") if isinstance(data.get("error"), str) else None
    status = data.get("error_status")
    no_response = data.get("no_response")
    if isinstance(no_response, dict):
        cause = "no_response"
    elif error in _API_RETRY_CAUSES:
        cause = _API_RETRY_CAUSES[error]
    else:
        cause = "connection" if status is None else "other"
    record_turn_retrying(
        runlog,
        stage=stage,
        cause=cause,
        provider_cause=error if error in (*_API_RETRY_CAUSES, "unknown") else None,
        attempt=data.get("attempt"),
        max_attempts=data.get("max_retries"),
        retry_delay_ms=data.get("retry_delay_ms"),
        waited_ms=no_response.get("waited_ms") if isinstance(no_response, dict) else None,
        http_status=status,
    )


def _record_compact_boundary(runlog: Any, stage: str, data: object) -> None:
    """CLI の自動／手動圧縮の境界を ``context_compacted`` として残す（#2667）。``user_context`` 等の文は名前だけ。"""
    metadata = data.get("compact_metadata") if isinstance(data, dict) else None
    record_context_compacted(runlog, stage=stage, fields=metadata if isinstance(metadata, dict) else {})


@dataclass
class _ResponseStream(ResponseStream):
    """Translate Claude SDK text events into provider-neutral block operations."""

    message_id: str = ""
    text_indexes: dict[int, int] = field(default_factory=dict)

    def accept(self, message: object) -> None:
        if isinstance(message, (StreamEvent, AssistantMessage)) and message.parent_tool_use_id is not None:
            return
        if isinstance(message, StreamEvent):
            self.accept_partial(message.event)
        elif isinstance(message, AssistantMessage):
            # Interrupted snapshots can omit thinking blocks, so both paths use text-only ordinals.
            for index, block in enumerate(b for b in message.content if isinstance(b, TextBlock)):
                if not message.message_id:
                    raise ResponseStreamError("response_message_id_missing")
                self.snapshot((message.message_id, index), block.text)

    def accept_partial(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "message_start":
            self.text_indexes.clear()
            self.message_id = event.get("message", {}).get("id", "")
            if not self.message_id:
                raise ResponseStreamError("response_message_id_missing")
        elif kind in ("content_block_start", "content_block_delta"):
            content = event.get("content_block" if kind == "content_block_start" else "delta", {})
            if content.get("type") not in ("text", "text_delta"):
                return
            index = event.get("index")
            if not self.message_id or type(index) is not int:
                raise ResponseStreamError("response_block_identity_missing")
            text = content.get("text", "")
            if not isinstance(text, str):
                raise ResponseStreamError("response_text_invalid")
            if kind == "content_block_start":
                self.text_indexes.setdefault(index, len(self.text_indexes))
            if index not in self.text_indexes:
                raise ResponseStreamError("response_text_start_missing")
            self.append((self.message_id, self.text_indexes[index]), text)
        elif kind == "message_stop":
            self.message_id = ""


@dataclass
class _TurnAccumulator:
    """``_collect_result`` が turn をまたいで積む観測値。"""

    tool_uses: list[ToolUse] = field(default_factory=list)
    skill_tool_use_ids: set[str] = field(default_factory=set)
    tool_results: list[ToolResult] = field(default_factory=list)
    model: str = ""
    session_id_announced: bool = False
    cli_version_recorded: bool = False
    # CLI が自分の prompt を replay したか（#2463）。これより後の ``ResultMessage`` だけが答え。
    prompt_seen: bool = False
    # LLM の文（停止した turn の途中の応答に使う。#2673）。
    texts: list[str] = field(default_factory=list)
    # 最後に読んだ ``ResultMessage``（認証の再試行を待機中に止めたときの結果に使う。#2876）。
    last_result: ResultMessage | None = None


async def _prompt_message(
    prompt: str, prompt_uuid: str, images: Sequence[TurnImage] = ()
) -> AsyncIterator[dict[str, Any]]:
    """``uuid`` 付きの user message 1 件。CLI の replay と突き合わせて答えの turn を特定する（#2463）。

    画像があるときだけ ``content`` を文字と画像（base64）の block の list にする（規則 11、#3560）。"""
    content: str | list[dict[str, Any]] = prompt
    if images:
        content = [{"type": "text", "text": prompt}] + [
            {"type": "image", "source": {"type": "base64", "media_type": image.media_type,
                                         "data": base64.b64encode(image.data).decode("ascii")}}
            for image in images
        ]  # fmt: skip
    yield {
        "type": "user",
        "message": {"role": "user", "content": content},
        "parent_tool_use_id": None,
        "uuid": prompt_uuid,
    }


def _metrics_from_result_message(message: ResultMessage) -> TurnMetrics:
    """Build a ``TurnMetrics`` from an SDK ``ResultMessage``.

    Token field names mirror the Anthropic ``usage`` payload directly so
    upstream telemetry (``ShepherdTelemetry``) reads the same attributes.
    ``cache_creation_input_tokens`` and ``cache_read_input_tokens`` may be
    absent on older SDKs, hence the ``get(..., 0) or 0`` defaults.
    """
    usage = message.usage or {}
    return TurnMetrics(
        duration_ms=message.duration_ms,
        duration_api_ms=message.duration_api_ms,
        num_turns=message.num_turns,
        total_cost_usd=message.total_cost_usd or 0.0,
        input_tokens=int(usage.get("input_tokens", 0) or 0),
        output_tokens=int(usage.get("output_tokens", 0) or 0),
        cache_creation_tokens=int(usage.get("cache_creation_input_tokens", 0) or 0),
        cache_read_tokens=int(usage.get("cache_read_input_tokens", 0) or 0),
    )


# JSON Schema meta-schema pointer. Our ``core/schema/*.json`` files declare
# draft 2020-12 for our own ``jsonschema.validate``, but the ``claude`` CLI's
# ``--json-schema`` validator eagerly tries to *resolve* this reference and
# exits 1 at connect time with ``no schema with key or ref "…/draft/2020-12/
# schema"`` when it can't, so it is stripped before the schema is handed to the
# CLI (Issue #1333).
_JSON_SCHEMA_META_KEY = "$schema"


def _build_structured_output(schema: dict | None) -> dict | None:
    """``ctx.output_schema()`` を SDK の Structured Outputs 経路 (output_format) に詰める。

    ``ClaudeAgentOptions.output_format={"type": "json_schema", "schema": <dict>}`` を渡すと、
    CLI は schema を ``StructuredOutput`` ツールの入力 schema にし、モデルにそのツールを呼ばせる。
    かつては ``betas=["structured-outputs-2025-11-13"]`` の併用が要り、subscription tier では
    CLI がそれを弾いて効かなかった (Issue #587) が、beta ゲートは不要になったため撤去した
    (Issue #1340)。structured_output が None のとき下流の text-fallback parser が救出する構えは
    維持している。

    これは API の Structured Outputs（``output_config.format`` / ``tools[].strict`` による制約付き
    デコーディング）**ではない**。CLI は ``strict`` を付けずに送り（リモートフラグ
    ``tengu_structured_output_strict`` の裏にあり既定 off、上書き手段なし。
    anthropics/claude-code#87234）、モデルが書いたツール引数を事後に ``JSON.parse`` と ajv で
    検証し、合わなければ再試行する（上限を超えると ``error_max_structured_output_retries``）。
    短い欄だけの schema なら崩れないが、数千字の自由文を 1 つの文字列欄に入れると JSON 崩れで
    成果物ごと失われうる（post-meeting の議事録で約 4 割が失敗した。Issue #2307）。長文は schema の
    外（応答本文）で受けること。

    ``$schema`` の除去:
        CLI の ``--json-schema`` バリデータは payload 内の ``$schema`` メタ参照
        (draft 2020-12) を eager 解決しようとし、解決できないと initialize 時に
        ``no schema with key or ref`` で exit 1 する (Issue #1333)。このメタキーは
        doggies 自身の ``jsonschema.validate`` (schema ファイルを直接読む) にのみ必要で
        CLI の structured-output には不要なため、CLI へ渡す前に shallow copy から落とす。
        元 dict (``lru_cache`` された schema 等) は無改変のまま保つ。

    schema が ``None`` なら ``None``。dict なら ``$schema`` を除いた output_format dict を返す。
    """
    if schema is None:
        return None
    schema_for_cli = {k: v for k, v in schema.items() if k != _JSON_SCHEMA_META_KEY}
    return {"type": "json_schema", "schema": schema_for_cli}


# ---------------------------------------------------------------------------
# ClaudeBackend.
# ---------------------------------------------------------------------------


# The SDK's own ``ProcessError`` hardcodes ``stderr="Check stderr output for
# details"`` regardless of whether stderr was piped (subprocess_cli.py raises
# it unconditionally on non-zero exit), so it never carries the real crash
# reason. Keeping a bounded in-memory tail lets ``turn()`` rebuild a useful
# message; the full stream also lands in ``RunLog.claude_stderr_path`` for
# offline sharing (Issue: Windows desktop turns failing with only that
# placeholder to go on).
_STDERR_TAIL_LINES = 40


# SDK stdout（NDJSON）1 行あたりの上限。既定の 1MB は画像 tool_result（base64）に
# 対して小さすぎ、2000px 超の画像を Read しただけでターンが即死する（#1611）。
# 上限は「1 行が長すぎたら落とす」防御閾値でしかないので潤沢に取る。
_MAX_JSON_BUFFER_BYTES = 10 * 1024 * 1024


# Windows で指示文を引数ではなく一時ファイルで渡す境目（文字数。#3358）。CreateProcess はコマンドライン全体で
# 32,766 文字まで起動する（実測。ASCII でも日本語でも同じ文字数）。指示文以外の引数は実測 0.4〜0.9K 字に、
# json-schema（最大 2.4K 字）とプロジェクトのパスが加わる。診断以外で最大の指示文は約 8K 字で、引数のまま渡る。
_SYSTEM_PROMPT_ARG_LIMIT_CHARS = 16_000


def _bundled_git_bash_path() -> Path | None:
    """Locate the bundled git-bash (PortableGit) ``bash.exe`` on Windows, if present.

    Windows sidecar builds bundle ``vendor/portable-git/usr`` (#1275, PyInstaller
    ``scripts/doggies-desktop.spec``) so the Bash tool works without a separate
    git-bash install. Returns ``None`` on non-Windows platforms, or when the vendor
    directory isn't present (e.g. a non-Windows checkout, or a local build that
    skipped the CI fetch step) — callers degrade to the host's own git-bash lookup.
    """
    if sys.platform != "win32":
        return None
    bash_path = REPO_ROOT / "vendor" / "portable-git" / "usr" / "bin" / "bash.exe"
    return bash_path if bash_path.is_file() else None


def _cause_facts(error: BaseException) -> dict[str, object]:
    """SDK の例外の元になった例外の型と OS のエラー番号（#3358。``None`` は ``record_backend_failure`` が書かない）。

    SDK は起動時の ``FileNotFoundError`` をすべて ``CLINotFoundError`` に包むので、コマンドラインが長すぎた
    （``winerror=206``）ことは元の例外にしか残らない。
    """
    cause = error.__cause__
    if cause is None:
        return {}
    return {
        "cause_type": type(cause).__name__,
        "cause_errno": getattr(cause, "errno", None),
        "cause_winerror": getattr(cause, "winerror", None),
    }


class ClaudeBackend:
    """``StageBackend`` implementation that wraps ``claude-agent-sdk``.

    One instance per stage session. Lifecycle: ``async with backend as be:
    await be.turn(prompt)``. The instance keeps the open ``ClaudeSDKClient``
    on ``self._client`` between turns so ``shepherd.listen``'s persistent
    conversation (pre + listen + post) can flow through one connection.
    """

    accepts_images = True  # 規則 11（#3560）

    def __init__(self, *, spec: "StageSpec", ctx: StageContext, selection: ModelSelection | None = None) -> None:
        self._spec = spec
        self._selection = selection or resolve_model(spec, "claude", runtime=ctx.model_hint())
        self._ctx = ctx
        self._client: ClaudeSDKClient | None = None
        # 直近の ``turn()`` で送った prompt の uuid（#2463。replay と突き合わせる）。
        self._prompt_uuid: str | None = None
        self._cm: ClaudeSDKClient | None = None
        self._stderr_tail: list[str] = []
        # Claude Code のコマンド起動の記法は user prompt の先頭行 ``/<skill>``（規則 8。#2770）
        self._entry_gate = EntrySkillGate(getattr(spec, "entry_skill", None), "/")
        limits = getattr(spec, "execution_limits", None)
        dog, stage = self._split_spec_name(spec.name) if limits is not None else ("", "")
        self._execution_state = (
            _SubagentExecutionState(limits, dog=dog, stage=stage)
            if limits is not None and limits.subagents is not None
            else None
        )
        # tool_use_id → tool 名（``on_tool_result`` で除く tool を見分ける）
        self._activity_tools: dict[str, str] = {}
        # tool_use 観測 callback（#1352）。RunLog ``tool_use`` 記録と同じ観測点から
        # ``(tool 名, input hint)`` で stream 中に呼ばれる。host（TUI 等）が任意に設定する。
        self.on_tool_use: "Callable[[str, str], None] | None" = None
        # tool_result 観測 callback（#2320）。RunLog ``tool_result`` 記録と同じ観測点から
        # ``(content preview, is_error)`` で呼ばれる。``on_tool_use`` で除いた tool の結果は呼ばない。
        self.on_tool_result: "Callable[[str, bool], None] | None" = None
        # ``--resume`` 先（#2610）。``__aenter__`` で決まり、失敗の記録に使う。
        self._resume_session_id: str | None = None
        self._interrupt_requested = False
        self._prompt_sent = False
        # 渡した道具の名前（``_build_options`` で決まる）と、CLI が見せた一覧と同じだと確かめたか（#177）。
        self._given_tools: frozenset[str] = frozenset()
        self._tools_verified = False
        # 認証の配り直しを待つ再試行（#2876）。対象かは子の設定ホームの写しで決める。
        self._auth_retry_enabled = False
        self._auth_gate = auth_relay.RetryGate()
        # 長い指示文を渡した一時ファイル（#3358）。``__aenter__`` で作り、``__aexit__`` で消す。
        self._system_prompt_file: Path | None = None

    async def __aenter__(self) -> StageBackend:
        options = self._build_options()
        self._auth_retry_enabled = auth_relay.retry_enabled(claude_credentials.PROVIDER)
        self._record_tool_scope(options)
        self._record_execution_limits()
        self._resume_session_id = (options.extra_args or {}).get("resume")
        if self._resume_session_id:
            self._entry_gate.mark_resumed()
        options = self._spill_long_system_prompt(options)
        try:
            # transport は Windows の confined 実行でのみ非 None。SDK は transport=None を
            # 既定（自前の SubprocessCLITransport 構築）として扱うので分岐は要らない。
            self._cm = ClaudeSDKClient(options, transport=self._maybe_windows_transport(options))
            await self._connect()
        except BaseException:
            # ``__aenter__`` が失敗すると ``__aexit__`` は呼ばれないので、ここで消す（#3358）。
            self._remove_system_prompt_file()
            raise
        return self

    async def _connect(self) -> None:
        """SDK の接続（CLI の起動）。失敗は理由を RunLog に残して ``BackendFailure`` にする。"""
        assert self._cm is not None
        try:
            self._client = await self._cm.__aenter__()
        except (ProcessError, CLINotFoundError, CLIConnectionError) as e:
            # Connect-time crash: the SDK's connect/initialize (spawning the
            # ``claude`` CLI, negotiating the session) exited non-zero or the
            # CLI was missing/unreachable. The ``#1245`` rescue previously lived
            # only on the ``turn()`` path (``_collect_result``), so an
            # ``__aenter__`` failure surfaced as a raw traceback ending in the
            # SDK's useless "Check stderr output for details" placeholder
            # (Issue #1332). The stderr sink is already wired by
            # ``_build_options`` above, so ``_stderr_tail`` / ``claude-stderr.log``
            # already hold the real reason — reuse the same augmentation the
            # turn path uses so the caller gets an actionable message.
            from doggies.services.runlog import current_runlog

            runlog = current_runlog()
            translated = self._augment_process_error(e, runlog=runlog)
            self._selection.explain_failure(self._spec.name, "claude", translated)
            if isinstance(translated, BackendFailure):
                _dog, stage = split_spec_name(self._spec.name)
                record_backend_failure(
                    runlog,
                    stage=stage,
                    provider="claude",
                    reason=translated.reason,
                    phase="connect",
                    original_type=type(e).__name__,
                    **_cause_facts(e),
                )
            raise translated from e
        except Exception as exc:
            from doggies.services.runlog import current_runlog

            _dog, stage = split_spec_name(self._spec.name)
            record_backend_failure(
                current_runlog(),
                stage=stage,
                provider="claude",
                reason=REASON_CONNECT_FAILED,
                phase="connect",
                original_type=type(exc).__name__,
            )
            raise BackendFailure(
                str(exc),
                reason=REASON_CONNECT_FAILED,
                phase="connect",
                original_type=type(exc).__name__,
            ) from exc

    async def __aexit__(self, exc_type, exc, tb) -> None:
        cm = self._cm
        self._cm = None
        self._client = None
        try:
            if cm is not None:
                await cm.__aexit__(exc_type, exc, tb)
        finally:
            self._remove_system_prompt_file()

    async def turn(self, prompt: str, images: Sequence[TurnImage] = ()) -> TurnResult:
        if self._client is None:
            raise BackendFailure(
                "ClaudeBackend.turn called outside async with context — "
                "open the backend via `async with backend as be:` first.",
                reason=REASON_INVALID_LIFECYCLE,
                phase="turn",
            )
        if self._execution_state is not None:
            self._execution_state.reset()
        # 停止フラグの寿命は 1 ターン（#2684 D4）。1 本の接続で複数ターン回すとき、止めたターンの
        # 要求が次のターンを ``query()`` 直後に止めてしまわないよう、入口で戻す。
        self._interrupt_requested = False
        self._prompt_sent = False
        self._auth_gate.reset()
        if self._spec.requires_response_stream:
            from doggies.services.runlog import current_runlog

            if current_runlog() is None:
                raise BackendFailure("response_stream_requires_runlog", reason=REASON_STREAM_INVALID, phase="turn")
        self._prompt_uuid = str(uuid.uuid4())
        prompt, entry_invocation = self._entry_gate.apply(prompt)
        try:
            await self._client.query(_prompt_message(prompt, self._prompt_uuid, images))
        except Exception as exc:
            from doggies.services.runlog import current_runlog

            _dog, stage = split_spec_name(self._spec.name)
            record_backend_failure(
                current_runlog(),
                stage=stage,
                provider="claude",
                reason=REASON_PROVIDER_ERROR,
                phase="query",
                original_type=type(exc).__name__,
            )
            raise BackendFailure(
                str(exc),
                reason=REASON_PROVIDER_ERROR,
                phase="query",
                original_type=type(exc).__name__,
            ) from exc
        self._prompt_sent = True
        self._record_prompt_sent(entry_invocation)
        if self._interrupt_requested:
            # prompt を送る前に来た停止要求（#2673）。送った直後に止める。
            await self._client.interrupt()
        return await self._collect_result()

    def _record_prompt_sent(self, entry_invocation: tuple[str, str] | None = None) -> None:
        """prompt が CLI に渡った時刻を RunLog に残す（#2684）。

        ``entry_skill`` を添えた依頼なら続けて ``skill_invoked`` を残す（#2770）。

        ``stream_started`` は ``turn()`` より前に出るので「送信までの時間」はこれでしか測れない。
        ``husky chat`` は observer でこれを拾って wire の ``prompt_sent`` にする。
        """
        from doggies.services.runlog import current_runlog

        _dog, stage = self._split_spec_name(self._spec.name)
        record_prompt_sent(current_runlog(), stage=stage)
        if entry_invocation is not None:
            record_skill_invoked(current_runlog(), stage=stage, skill=entry_invocation[0], notation=entry_invocation[1])

    async def interrupt(self, reason: str = "user_stop") -> None:
        """SDK の interrupt で turn を止める（#2673）。prompt 送信前なら送った直後に止める。"""
        self._interrupt_requested = True
        if self._auth_gate.request_stop():
            return  # 認証の再試行を待っている。CLI へ送る要求は無い
        if self._client is not None and self._prompt_sent:
            await self._client.interrupt()

    # ---- internal helpers --------------------------------------------------

    def _resume_state_missing(self, cli_message: str) -> ResumeStateMissing:
        """CLI が ``No conversation found`` を返した resume を RunLog に残し、利用者向けの例外を返す（#2610）。"""
        from doggies.services.runlog import current_runlog

        session_id = self._resume_session_id or ""
        _dog, stage = self._split_spec_name(self._spec.name)
        record_resume_state_missing(
            current_runlog(), stage=stage, backend="claude", session_id=session_id, provider_message=cli_message
        )
        return ResumeStateMissing(session_id=session_id)

    def _record_tool_scope(self, options: ClaudeAgentOptions) -> None:
        """Emit a ``tool_scope`` event naming the stage's effective tool set (#1484).

        Makes "what could this stage reach" answerable from ``events.jsonl``
        alone. Before ``tools`` was enforced the answer was "everything the
        CLI ships", and diagnosing a stage that wandered off its declared set
        meant digging through ``claude-debug.log``.

        ``confined`` answers the sibling question — *was this turn inside an OS
        sandbox?* (#1494). Only 3 of the 25 LLM-running stages are confined
        today (#1492) and nothing in the logs said which, so an audit had to
        re-derive it from the call graph. The tool ceiling and the filesystem
        ceiling belong on the same record.

        ``isolation_class`` (#1790 S3) names *how* a confined turn is
        confined — the active ``Enforcement.isolation_class`` (``"os-kernel"``
        for seatbelt/bwrap, ``"tool-layer"`` for
        ``windows-tool-gate``). ``confined`` alone can't distinguish an
        OS-kernel-sandboxed turn from a tool-layer one where only the direct
        file tools are gated and Bash/code execution are wide open — an
        auditor reading ``events.jsonl`` needs that honesty. Best-effort:
        ``active_enforcement_name()`` raises ``click.ClickException`` on an
        unsupported platform, and the name might not be registered; either
        falls back to ``"unknown"`` rather than crashing a record-only path.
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
            tools=list(options.tools) if isinstance(options.tools, list) else [],
            permission_mode=options.permission_mode,
            policy_scope=type(self._spec.permission_policy).__name__,
            confined=is_confined(),
            isolation_class=active_isolation_class(),
        )

    def _record_execution_limits(self) -> None:
        limits = self._spec.execution_limits
        if limits is None:
            return
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        if runlog is None:
            return
        record_execution_limits(
            runlog,
            stage_name=self._spec.name,
            provider="claude",
            limits=limits,
            enforcement={
                "max_turns": ("provider", "cli_option"),
                "max_cost_usd": ("provider", "client_estimate"),
                "max_model_responses": ("none", "codex_tree_notifications_only"),
                "max_duration_seconds": ("doggies", "request_deadline"),
                "task_tokens": ("none", "advisory_only"),
                "subagents.max_depth": ("provider", "cli_environment_and_hook"),
                "subagents.max_concurrent": (
                    "provider",
                    "cli_delegated_enforcement_unmeasured",
                ),
                "subagents.max_total": ("provider", "cli_environment_and_hook"),
            },
            task_tokens_mode="advisory" if limits.task_tokens is not None else None,
        )

    def _maybe_windows_transport(self, options: ClaudeAgentOptions) -> "Transport | None":
        """win32 の confined 実行で匿名パイプ Popen ベースの custom transport を注入する（#1788 / #1939）。

        SDK 既定の Proactor subprocess transport が閉じられずに worker が終了すると、
        interpreter shutdown 時に「unclosed transport」「Event loop is closed」が出る（#1939）。
        subprocess.Popen とスレッドで I/O を処理する custom transport で後始末する。
        非 win32・非 confined は None（SDK 既定）。
        """
        import sys as _sys

        from doggies.services.confinement import is_confined

        if _sys.platform != "win32" or not is_confined():
            return None
        from doggies.services.llm.backend.windows_transport import DoggiesWindowsSubprocessTransport

        return DoggiesWindowsSubprocessTransport(prompt=None, options=options)

    def _spill_long_system_prompt(self, options: ClaudeAgentOptions) -> ClaudeAgentOptions:
        """Windows で指示文が長すぎて引数に載らないとき、OS の一時フォルダのファイルで渡す（#3358）。

        引数のままだと ``CreateProcess`` が ``WinError 206`` で起動を拒む。置き場は ``tempfile`` の既定で、
        檻の子では ``TEMP`` が session tmp を指す。CLI はファイルの BOM を剥がさないので BOM なし、改行は
        そのまま書く（実測で引数と同じ本文が送られる）。短い指示文と Windows 以外は何もしない。
        """
        prompt = options.system_prompt
        if sys.platform != "win32" or not isinstance(prompt, str) or len(prompt) <= _SYSTEM_PROMPT_ARG_LIMIT_CHARS:
            return options
        fd, name = tempfile.mkstemp(prefix="doggies-system-prompt-", suffix=".txt")
        self._system_prompt_file = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(prompt)
        except BaseException:
            self._remove_system_prompt_file()
            raise
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        if runlog is not None:
            _dog, stage = self._split_spec_name(self._spec.name)
            runlog.event_sync(
                "system_prompt_file",
                stage=stage,
                chars=len(prompt),
                limit_chars=_SYSTEM_PROMPT_ARG_LIMIT_CHARS,
                file=self._system_prompt_file.name,
            )
        return dataclass_replace(options, system_prompt=SystemPromptFile(type="file", path=name))

    def _remove_system_prompt_file(self) -> None:
        """``_spill_long_system_prompt`` のファイルを消す。消せなくても続行し、名前と理由を RunLog に残す。"""
        path, self._system_prompt_file = self._system_prompt_file, None
        if path is None:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            from doggies.services.runlog import current_runlog

            runlog = current_runlog()
            if runlog is not None:
                _dog, stage = self._split_spec_name(self._spec.name)
                runlog.event_sync(
                    "system_prompt_file_cleanup_failed",
                    stage=stage,
                    level="warning",
                    file=path.name,
                    error_type=type(exc).__name__,
                    errno=exc.errno,
                    winerror=getattr(exc, "winerror", None),
                )

    def _build_options(self) -> ClaudeAgentOptions:  # noqa: C901 — SDK option mapping remains one contract
        from doggies.services.llm.factory import resolve_effort

        ctx = self._ctx
        spec = self._spec
        dog, stage = self._split_spec_name(spec.name)
        extra_args = dict(ctx.extra_args() or {})
        if "debug-file" not in extra_args:
            extra_args["debug-file"] = str(debug_log_path(Path(ctx.cwd())))
        resume_id = getattr(ctx, "resume_session_id", lambda: extra_args.get("resume"))()
        requested_id = getattr(ctx, "requested_session_id", lambda: None)()
        if resume_id:
            extra_args["resume"] = resume_id
        elif requested_id:
            extra_args["session-id"] = requested_id
        # 自分の prompt を uuid 付きで stream に返させ、答えの turn を特定する（#2463）。
        extra_args["replay-user-messages"] = None
        cwd = ctx.cwd()
        stage_tools = list(ctx.allowed_tools())
        system_prompt = ctx.system_prompt()
        if sys.platform == "win32" and "Bash" in stage_tools:
            # stage の実行意図はそのまま、Windows の provider 道具へ翻訳する。
            # 読み取り専用 stage は Read / Glob / Grep を使い、権限を拡張しない。
            stage_tools.remove("Bash")
            if isinstance(spec.permission_policy, DefaultBashDenyPolicy):
                stage_tools.append("PowerShell")
                system_prompt = (system_prompt or "") + (
                    "\nWindows 環境です。Bash の代わりに PowerShell を使い、"
                    "スキルの Bash コマンド例も PowerShell の構文に読み替えて実行してください。"
                )
            else:
                system_prompt = (system_prompt or "") + (
                    "\nWindows 環境です。この stage ではシェルを使わず、"
                    "Read・Glob・Grep など宣言済みの道具を使ってください。"
                )
        memory_access = getattr(ctx, "memory_access", lambda: "none")()
        if memory_access != "none":
            stage_tools.extend(MEMORY_TOOLS)
        custom_tools = getattr(ctx, "custom_tools", lambda: [])()
        stage_tools.extend(f"mcp__{item.server}__{item.name}" for item in custom_tools)
        from doggies.services.confinement import active_tool_gate_roots, gate_injected_dirs

        tool_gate_roots = active_tool_gate_roots()
        # 見せる置き場は ctx の ``injected_skill_roots``（v2 plugin。Codex と同じ値。#2768）。
        plugin_roots = tuple(getattr(ctx, "injected_skill_roots", lambda: ())())
        # 犬固有の書き込み関門 (#1955)。optional delegate なので ``mcp_servers`` と同じく
        # getattr + None default で読む (既存 context は未実装でよい)。
        write_gate = getattr(ctx, "write_gate", None)
        # hook 組み立てより前に解決する (#2252)。CLI が ``StructuredOutput`` を足すのは
        # output_format を渡すときだけなので、宣言外でも通す集合もそのときだけ渡す。
        output_format = _build_structured_output(ctx.output_schema())
        implicitly_allowed = _IMPLICITLY_ALLOWED_TOOLS if output_format is not None else frozenset()
        self._given_tools = frozenset(stage_tools) | implicitly_allowed
        hook = _build_permission_hook(
            spec.permission_policy,
            dog=dog,
            stage=stage,
            declared_tools=tuple(stage_tools),
            implicitly_allowed_tools=implicitly_allowed,
            tool_gate_roots=tool_gate_roots,
            cwd=cwd,
            write_gate=write_gate,
            execution_state=self._execution_state,
        )
        ask_hook = _build_ask_hook(
            dog=dog, stage=stage, declared=frozenset(stage_tools) | implicitly_allowed, cwd=cwd or "."
        )
        hooks: dict[HookEvent, list[HookMatcher]] = {
            "PreToolUse": [HookMatcher(matcher=_PERMISSION_HOOK_MATCHER, hooks=[hook])],
            "PermissionRequest": [HookMatcher(matcher=_PERMISSION_HOOK_MATCHER, hooks=[ask_hook])],
        }
        if self._execution_state is not None:
            hooks["SubagentStart"] = [HookMatcher(hooks=[self._execution_state.on_start])]
            hooks["SubagentStop"] = [HookMatcher(hooks=[self._execution_state.on_stop])]
        env = self._merge_env(ctx.env() or {})
        if sys.platform == "win32":
            # host env の allowlist を広げず、CLI の注入点で決定する。
            env["CLAUDE_CODE_USE_POWERSHELL_TOOL"] = "1" if "PowerShell" in stage_tools else "0"
        limits = spec.execution_limits
        subagents = limits.subagents if limits is not None else None
        if subagents is not None:
            if subagents.max_depth is not None:
                env["CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"] = str(subagents.max_depth)
            if subagents.max_concurrent is not None:
                env["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"] = str(subagents.max_concurrent)
            if subagents.max_total is not None:
                # Bundled CLI defence-in-depth. The PreToolUse reservation
                # above remains the observable, adapter-owned guard.
                env["CLAUDE_CODE_MAX_SUBAGENTS_PER_SESSION"] = str(subagents.max_total)
        # Legacy SDK server delegate remains optional. New dog-owned tool
        # definitions and memory intent are translated here, including the
        # provider-specific allow-list names.
        mcp_servers_fn = getattr(ctx, "mcp_servers", None)
        mcp_servers = dict(mcp_servers_fn() or {}) if mcp_servers_fn is not None else {}
        if memory_access != "none":
            mcp_servers[MEMORY_SERVER] = build_memory_server(Path(ctx.cwd()), writable=memory_access == "write")
        for server in {item.server for item in custom_tools}:
            sdk_tools = [
                tool(item.name, item.description, item.schema)(item.handler)
                for item in custom_tools
                if item.server == server
            ]
            mcp_servers[server] = create_sdk_mcp_server(server, tools=sdk_tools)
        # cwd の外で CLI が触ってよいフォルダ（#2442 の bind）。optional port（``extra_dirs``）を
        # ``getattr`` ＋ 空 default で読む（``mcp_servers`` と同じ流儀）。OS の檻が先に開けている
        # ので、ここは CLI 自身の「cwd の外は触らない」既定を揃えるだけ。
        extra_dirs_fn = getattr(ctx, "extra_dirs", None)
        add_dirs: list[str | Path] = [str(d) for d in (extra_dirs_fn() if extra_dirs_fn is not None else ())]
        skills = _scoped_skills(stage_tools, spec.skill_names)
        return ClaudeAgentOptions(
            # persona body は ``StageSpec.system_prompt`` から ``StageContext``
            # 経由で in-memory string として渡る (frontmatter は manifest loader
            # が除去済み)。stage .md を file 参照させず string で渡す (#467)。
            system_prompt=system_prompt,
            include_partial_messages=spec.requires_response_stream,
            cwd=cwd,
            # spec.permission_mode は shared domain 型では str だが、値域は SDK の
            # PermissionMode (default/acceptEdits/plan/bypassPermissions) に限定される
            # (ports.py docstring 参照)。SDK 引数型に合わせて cast する。
            permission_mode=cast(PermissionMode, spec.permission_mode),
            setting_sources=["user", "project"],
            # ``tools`` = 使えるツールセットそのもの / ``allowed_tools`` = 自動承認リスト。
            # 両方に同じ集合を渡して初めて stage .md の ``tools:`` 宣言が「上限」として効く
            # (#1484)。``allowed_tools`` だけを渡していた頃は宣言外のツール（``ToolSearch``・
            # ``Task``・``Workflow``・``CronCreate`` 等 30 種超）が丸ごと生きており、モデルが
            # ``ToolSearch`` からアカウント連携の MCP コネクタ（SharePoint 等）へ到達できた。
            # ``--tools`` が絞るのは built-in のみで、in-process MCP tool（``mcp__*``）は
            # 対象外のまま生き残るため、合成名が混じっていても害は無い。
            tools=stage_tools,
            allowed_tools=list(stage_tools),
            # 自犬の道具箱だけを候補に見せる (#1483)。SDK は各名前を
            # ``Skill(<name>)`` として ``--allowedTools`` に足し、CLI は listing を
            # その集合へ絞る (実測: 指定外は skill 一覧から消える)。``tools`` に ``Skill``
            # が無ければ ``_scoped_skills`` が ``None`` を返すので、#1484 の絞り込みと
            # 二重にはならない。
            skills=skills,
            model=self._selection.model,
            effort=resolve_effort(spec, ctx)[0],
            max_turns=limits.max_turns if limits is not None else None,
            max_budget_usd=limits.max_cost_usd if limits is not None else None,
            task_budget={"total": limits.task_tokens}
            if limits is not None and limits.task_tokens is not None
            else None,
            extra_args=extra_args,
            output_format=output_format,
            add_dirs=add_dirs,
            # ``McpServerConfig`` へは backend 境界で cast する (ctx 側は provider-neutral
            # に ``object`` で運ぶ契約。ports.py の ``mcp_servers`` docstring 参照)。
            mcp_servers=cast(dict[str, McpServerConfig], mcp_servers),
            # その犬の plugin 置き場（``~/.doggies/injections/{dog}/<plugin>``）を session-only plugin
            # として渡す（#1764。犬ごとの置き場は #2502 — 他の犬に注入した skill は渡さない）。
            # confined 子は ``CLAUDE_CONFIG_DIR`` を退避しており host の
            # ``~/.claude/plugins`` を読まないので、これが plugin 由来 skill の唯一の供給路になる。
            # 常に渡す — 同名 plugin が host に install 済みでも inline が置き換えるので（実測 2026-08-17）、犬に
            # 見える集合はどちらの経路でも「置き場に置いた leaf」に揃う。候補の絞り込みは上の ``skills`` が
            # 別途行う。v2 の plugin の skill も配送処理がここへ写し、``<plugin>:<leaf>`` で届く。
            # windows-tool-gate では檻の読み取り範囲の外にある置き場を渡さない（#2507。``gate_injected_dirs``）。
            plugins=[
                {"type": "local", "path": str(d)} for d in gate_injected_dirs(plugin_roots, dog, stage, tool_gate_roots)
            ],
            env=env,
            hooks=hooks,
            max_buffer_size=_MAX_JSON_BUFFER_BYTES,
            stderr=self._stderr_sink(),
        )

    def _stderr_sink(self) -> "Callable[[str], None]":
        """Build the ``ClaudeAgentOptions.stderr`` callback.

        Setting this (any callback, regardless of body) is what makes the
        SDK actually pipe the ``claude`` CLI's stderr instead of leaving it
        unpiped — see ``subprocess_cli.py``'s ``should_pipe_stderr``. Each
        line is kept in a bounded in-memory tail (for ``_collect_result``'s
        error message) and appended to ``RunLog.claude_stderr_path`` when a
        RunLog is active, so the full stream survives even for hosts (e.g.
        the desktop app) that discard the parent process's own stderr.
        """
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        path = runlog.claude_stderr_path if runlog is not None else None
        redact = getattr(runlog, "redact_value", None)
        if runlog is not None:
            runlog.ensure_dir()

        def sink(line: str) -> None:
            self._stderr_tail.append(line)
            del self._stderr_tail[:-_STDERR_TAIL_LINES]
            if path is None:
                return
            text = redact(line) if redact is not None else line  # 秘密を伏せる（#2313）
            try:
                with path.open("a", encoding="utf-8") as f:
                    f.write(text if text.endswith("\n") else text + "\n")
            except OSError as exc:
                warnings.warn(f"claude-stderr.log write failed: {exc}", stacklevel=2)

        return sink

    def _error_result_exception(self, message: ResultMessage, *, runlog) -> TurnErrorResult | TurnResponseInterrupted:
        """``is_error=True`` の結果のうち、resume 先の会話記録が無かったものを先に分ける（#2610）。"""
        result = (message.result or "").strip()
        if _RESUME_MISSING_TEXT in result.lower():
            return self._resume_state_missing(result)
        return self._classified_error_result(message, runlog=runlog)

    def _classified_error_result(self, message: ResultMessage, *, runlog) -> TurnErrorResult | TurnResponseInterrupted:
        """``is_error=True`` の ``ResultMessage`` を、原因が読める例外へ翻訳する（#1883）。

        実測（CLI 2.1.246）では未ログインでも ``subtype="success"`` なので、``is_error`` が唯一の
        機械可読シグナル。確認済みの応答中断と認証切れだけを分類し、未知の文言は分類しない。
        CLI 生文言は RunLog に残し、doctor が ``events.jsonl`` だけで真因へ届くようにする。
        認証の語彙と対処は ``services/llm/auth`` が正本で、犬ごとの wire 変換では足さない。
        """
        result = (message.result or "").strip()
        dog, stage = self._split_spec_name(self._spec.name)
        where = f"{dog}/{stage}"
        lowered = result.lower()
        slept = "your computer went to sleep mid-response" in lowered
        disconnected = "connection lost mid-response" in lowered or (
            "the response stopped arriving. the response above may be incomplete." in lowered
        )
        if slept or disconnected:
            reason = "sleep_interrupted" if slept else "connection_interrupted"
            if runlog is not None:
                runlog.event_sync(
                    f"turn_{reason}",
                    stage=stage,
                    level="warning",
                    subtype=message.subtype,
                    result=result,
                    provider="claude",
                )
            if slept:
                return TurnSleepInterrupted(
                    f"Claude の応答は端末スリープにより中断されました（{where}）: {result}", raw_message=result
                )
            return TurnResponseInterrupted(
                f"Claude の応答は通信切断により中断されました（{where}）: {result}",
                raw_message=result,
                reason="connection_interrupted",
            )
        local_limit = self._local_limit_name(message.subtype, lowered)
        if local_limit is not None:
            observed = (
                message.num_turns
                if local_limit == "max_turns"
                else message.total_cost_usd
                if local_limit == "max_cost_usd"
                else None
            )
            if runlog is not None:
                record_turn_execution_stopped(
                    runlog,
                    stage=stage,
                    provider="claude",
                    configured=getattr(self._spec.execution_limits, local_limit, None),
                    observed=observed,
                    level="warning",
                    reason="budget_exhausted",
                    limit_name=local_limit,
                    subtype=message.subtype,
                    result=result,
                )
            return TurnBudgetExhausted(
                f"このターンは local execution limit（{local_limit}）に達したため停止しました（{where}）。"
                "完了済み成果物を確認し、続行する場合は明示的に resume してください。",
                limit_name=local_limit,
                raw_message=result,
            )
        if self._looks_like_provider_spend_limit(lowered):
            if runlog is not None:
                record_turn_execution_stopped(
                    runlog,
                    stage=stage,
                    provider="claude",
                    level="error",
                    reason="provider_spend_limit",
                    subtype=message.subtype,
                    result=result,
                )
            return ProviderSpendLimit(
                f"Anthropic 側の利用上限に達したため停止しました（{where}）: {result or '(応答本文なし)'}",
                raw_message=result,
            )
        if runlog is not None:
            runlog.event_sync("turn_error_result", stage=stage, level="error", subtype=message.subtype, result=result)
        if looks_like_auth_error(result):
            # base URL を設定した利用者は API キーで動く。長命トークンの案内は当てはまらない（#242）。
            remedy = claude_endpoint.auth_remedy(AUTH_REMEDY)
            return TurnAuthenticationRequired(f"{remedy}（{where}, CLI 応答: {result}）")
        return TurnErrorResult(
            f"Claude CLI がエラー応答で turn を終了しました（{where}, subtype={message.subtype}）: "
            f"{result or '(応答本文なし)'}"
        )

    @staticmethod
    def _local_limit_name(subtype: str, lowered_result: str) -> str | None:
        combined = f"{subtype} {lowered_result}".lower()
        if "max_budget" in combined or "maximum budget" in combined:
            return "max_cost_usd"
        if "max_turn" in combined or "maximum number of turns" in combined:
            return "max_turns"
        if "task_budget" in combined or "task budget" in combined:
            return "task_tokens"
        return None

    @staticmethod
    def _looks_like_provider_spend_limit(lowered_result: str) -> bool:
        return any(
            marker in lowered_result
            for marker in (
                "spend limit",
                "credit balance",
                "insufficient credit",
                "usage-credits",
                "billing limit",
            )
        )

    @staticmethod
    def _split_spec_name(name: str) -> tuple[str, str]:
        """Split ``"shepherd-pre-meeting"`` into ``("shepherd", "pre-meeting")``.

        Used to populate the dog / stage fields of the RunLog
        ``permission_decision`` event so existing jq filters keyed on
        ``dog="shepherd"`` keep working. 案 Y で stage 名が kebab-case に
        統一されたので、partition は ``"-"`` を使う:

          "shepherd-pre-meeting"     → ("shepherd", "pre-meeting")
          "shepherd-post-meeting"    → ("shepherd", "post-meeting")
          "husky-issue-structuring" → ("husky", "issue-structuring")
          "shepherd-post-meeting"    → ("shepherd", "post-meeting")
        """
        return split_spec_name(name)

    @staticmethod
    def _merge_env(overrides: dict[str, str]) -> dict[str, str]:
        """Apply ctx-supplied overrides on top of ``os.environ``.

        The full OS environment passes through so the agent sandbox
        inherits PATH / HOME / project-specific tokens; ``overrides``
        (e.g. ``SLACK_BOT_USER_OAUTH_TOKEN`` from the caller) win on top.

        On Windows, the bundled git-bash (#1275) always wins over any host
        install: the Bash tool only needs a shell to execute commands in, not
        the host's git identity/credentials, so there's no reason to prefer a
        host git-bash over the one doggies ships and has tested against.

        confined 子は child_env で解決済み。host 上で動く doctor の診断ターンは
        この注入点で doggies 所有の OAuth を解決する。明示 overrides を優先する。
        """
        env = dict(os.environ)
        env.update(overrides)
        # 認証と送り先は 1 つの入口から受け取る（長命トークン #2006、個人設定の base URL とプロキシ #242）。
        # host の経路は os.environ を引き継ぐので、base URL へ送らない認証は空の値で上書きされて返る
        # （Windows の transport は起動直前に os.environ を引き継ぎ直す。外しただけでは戻ってくる）。
        env.update(claude_endpoint.claude_launch_env(env))
        bash_path = _bundled_git_bash_path()
        if bash_path is not None:
            env["CLAUDE_CODE_GIT_BASH_PATH"] = str(bash_path)
        return env

    def _augment_process_error(
        self,
        error: "ProcessError | CLINotFoundError | CLIConnectionError",
        *,
        runlog: "RunLog | None",
    ) -> Exception:
        """Rebuild the SDK error's message with the real stderr tail.

        For ``ProcessError`` the ``error.stderr`` field is always the SDK's
        hardcoded placeholder (see ``_STDERR_TAIL_LINES`` docstring above), so
        it adds nothing on its own — the useful content is whatever
        ``_stderr_sink`` captured on this instance while the CLI was running.
        Accepts the connect-time SDK errors too (``CLINotFoundError`` /
        ``CLIConnectionError``, Issue #1332); the body only reads ``str(error)``
        so the same message-building applies to any of them.
        ResultError の終端理由は message と RunLog の両方に残す。
        """
        tail = "\n".join(self._stderr_tail) if self._stderr_tail else "(stderr は空でした)"
        hint = f"\nfull log: {runlog.claude_stderr_path}" if runlog is not None else ""
        details = ""
        if isinstance(error, ResultError):
            fields = {
                "subtype": error.subtype,
                "terminal_reason": error.terminal_reason,
                "api_error_status": error.api_error_status,
                "errors": error.errors,
                "exit_code": error.exit_code,
            }
            details = "\n" + "\n".join(
                f"{key}: {value if value is not None else '未提供'}" for key, value in fields.items()
            )
            if runlog is not None:
                _dog, stage = self._split_spec_name(self._spec.name)
                runlog.event_sync("turn_process_error", stage=stage, level="error", **fields)
            missing = next((str(e) for e in error.errors or () if _RESUME_MISSING_TEXT in str(e).lower()), None)
            if missing is not None:
                return self._resume_state_missing(missing)
        # 起動を OS が拒んだ理由（``WinError 206`` 等）は SDK の文に出ないので、元の例外を 1 行添える（#3358）。
        cause = error.__cause__
        if isinstance(cause, OSError):
            details += f"\ncause: {type(cause).__name__}: {cause}"
        return BackendFailure(
            f"{error}{details}\n--- captured stderr (tail) ---\n{tail}{hint}",
            reason=REASON_CONNECT_FAILED if self._client is None else REASON_PROVIDER_ERROR,
            phase="connect" if self._client is None else "turn",
            original_type=type(error).__name__,
        )

    async def _collect_result(self) -> TurnResult:
        """Own one response lifetime, including exceptional/cancelled exits."""
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        _dog, stage = self._split_spec_name(self._spec.name)
        stream = None
        if self._spec.requires_response_stream:
            assert self._prompt_uuid is not None
            stream = _ResponseStream(runlog, stage, self._prompt_uuid)
        try:
            result = await self._collect_with_auth_retry(runlog=runlog, stage=stage, stream=stream)
            if stream is not None and not result.stopped:
                stream.validate_result(result.text)
        except BaseException as exc:
            if stream is not None:
                stream.finish(
                    "failed",
                    reason=str(exc)
                    if isinstance(exc, ResponseStreamError)
                    else getattr(exc, "reason", type(exc).__name__),
                )
            if isinstance(exc, Exception):
                translated = self._translate_response_error(exc, runlog=runlog, stage=stage)
                if translated is not exc:
                    raise translated from exc
            raise
        if stream is not None:
            if result.stopped:
                result = dataclass_replace(result, text=stream.partial_text)
            stream.finish("stopped" if result.stopped else "completed", text=result.text)
        return result

    async def _collect_with_auth_retry(self, *, runlog, stage: str, stream: _ResponseStream | None) -> TurnResult:
        """認証エラーなら host の配り直しを待ち、同じ CLI の会話・実行済みツール結果から再開する（#2876）。

        再開は同じ接続へ空の入力を送る（同梱 CLI 2.1.299 で実測。CLI は ``(no content)`` に正規化する）。
        元の依頼や entry skill は送らず、stage の状態・ツール結果を初期化しない。
        """
        acc = _TurnAccumulator()

        async def first() -> TurnResult:
            return await self._collect_answer(runlog=runlog, stage=stage, stream=stream, acc=acc)

        if not self._auth_retry_enabled:
            return await first()

        async def resume() -> TurnResult:
            assert self._client is not None
            # 背景タスクの result と再開の答えを取り違えない（#2463）。
            self._prompt_uuid = str(uuid.uuid4())
            acc.prompt_seen = False
            await self._client.query(_prompt_message("", self._prompt_uuid))
            return await self._collect_answer(runlog=runlog, stage=stage, stream=stream, acc=acc)

        def stopped() -> TurnResult:
            assert acc.last_result is not None
            message = dataclass_replace(acc.last_result, is_error=False)
            result = self._turn_result(message, acc, runlog=runlog, stage=stage)
            return dataclass_replace(result, stopped=True, text="\n\n".join(acc.texts))

        return await auth_relay.with_auth_retry(
            claude_credentials.PROVIDER,
            stage=stage,
            first=first,
            resume=resume,
            auth_error=TurnAuthenticationRequired,
            gate=self._auth_gate,
            stopped=stopped,
        )

    def _is_retry_auth_message(self, message: object) -> bool:
        """再試行の対象経路で、認証エラーを告げる assistant の発言（答えにも途中の応答にも入れない）。"""
        return (
            self._auth_retry_enabled
            and isinstance(message, AssistantMessage)
            and message.error == "authentication_failed"
        )

    def _translate_response_error(self, exc: Exception, *, runlog: RunLog | None, stage: str) -> Exception:
        if isinstance(exc, ProcessError):
            translated = self._augment_process_error(exc, runlog=runlog)
        elif isinstance(exc, ResponseStreamError):
            translated = BackendFailure(
                str(exc), reason=REASON_STREAM_INVALID, phase="turn", original_type=type(exc).__name__
            )
        elif isinstance(exc, (BackendFailure, TurnErrorResult, TurnResponseInterrupted)):
            return exc
        else:
            translated = BackendFailure(
                str(exc), reason=REASON_PROVIDER_ERROR, phase="turn", original_type=type(exc).__name__
            )
        if isinstance(translated, BackendFailure):
            record_backend_failure(
                runlog,
                stage=stage,
                provider="claude",
                reason=translated.reason,
                phase=translated.phase,
                original_type=type(exc).__name__,
            )
        return translated

    async def _collect_answer(
        self, *, runlog, stage: str, stream: _ResponseStream | None, acc: _TurnAccumulator
    ) -> TurnResult:
        """Read until our answer, skipping resume-time background turns (#2463).

        The prompt UUID replay establishes ownership before any text can escape.
        Non-streaming stages retain their existing missing-replay behavior.
        """
        skipped_turns = 0
        while True:
            text_offset = len(acc.texts)
            message, notifications = await self._read_turn(acc, runlog=runlog, stage=stage, stream=stream)
            if message is None and skipped_turns:
                # 通知ターンを読み飛ばした後、答えの turn が来ないまま stream が終わった。
                # 空の成功にせず応答中断として返す。
                if runlog is not None:
                    runlog.event_sync(
                        "turn_connection_interrupted",
                        stage=stage,
                        level="warning",
                        cause="stream_ended_after_notification_turn",
                        skipped_turns=skipped_turns,
                        provider="claude",
                    )
                raise TurnResponseInterrupted(
                    f"Claude の応答を受け取る前に CLI の出力が終わりました（{stage}）",
                    raw_message="",
                    reason="connection_interrupted",
                )
            if message is None or acc.prompt_seen or not notifications:
                break
            skipped_turns += 1
            del acc.texts[text_offset:]  # 通知ターンの文は答えではない（認証待ちより前の本文は残す）
            if runlog is not None:
                runlog.event_sync(
                    "notification_turn_skipped",
                    stage=stage,
                    tasks=[{"task_id": n.task_id, "status": n.status} for n in notifications],
                    num_turns=message.num_turns,
                    cost_usd=message.total_cost_usd,
                )

        if message is not None and not acc.prompt_seen and runlog is not None:
            runlog.event_sync("prompt_replay_missing", stage=stage, level="warning", num_turns=message.num_turns)
        if stream is not None and (message is None or not acc.prompt_seen):
            raise TurnResponseInterrupted(
                "response_stream_missing_result" if message is None else "response_stream_missing_prompt_replay",
                raw_message="",
                reason="connection_interrupted",
            )
        if message is not None and runlog is not None:
            await self._record_context_usage(runlog, stage)
        return self._turn_result(message, acc, runlog=runlog, stage=stage)

    async def _record_context_usage(self, runlog: Any, stage: str) -> None:
        """turn 末の文脈量を ``context_usage`` として残す（#2667）。取れなくても turn は失敗させない。

        答えの ``ResultMessage`` が確定した後に 1 回だけ呼ぶ。``ResultMessage`` に届かず中断した
        turn では呼ばれないので、イベントが無いことが「未取得」、``available: false`` が「取得失敗」。
        """
        assert self._client is not None
        try:
            response = await asyncio.wait_for(self._client.get_context_usage(), timeout=_CONTEXT_USAGE_TIMEOUT_S)
            if not isinstance(response, dict):
                raise TypeError(type(response).__name__)
        except Exception as exc:  # noqa: BLE001 - 観測の失敗は名前で残し、turn には波及させない
            runlog.event_sync("context_usage", stage=stage, level="warning", available=False, cause=type(exc).__name__)
            return
        runlog.event_sync("context_usage", stage=stage, available=True, **_project(response, _CONTEXT_USAGE_FIELDS))

    def _verify_tools(self, message: object, *, runlog: Any, stage: str) -> None:
        """CLI が依頼のたびに最初に送る ``init`` の道具の一覧を、渡した物と比べる（``requires_exact_tools``。#177）。

        接続した直後の一覧には MCP の道具がまだ載らない（2026-12-13 実測）ので、``init`` で比べる。一覧を確かめない
        うちに答えが届いたときも止める。CLI 自身のエラーは答えではないので、元の理由のまま扱う。
        """
        if not self._spec.requires_exact_tools:
            return
        facts: dict[str, object]
        if isinstance(message, SystemMessage) and message.subtype == "init":
            tools = (message.data or {}).get("tools")
            if isinstance(tools, list):
                shown = {str(name) for name in tools}
                if shown == self._given_tools:
                    self._tools_verified = True
                    return
                facts = {
                    "unexpected": sorted(shown - self._given_tools),
                    "missing": sorted(self._given_tools - shown),
                }
            else:
                facts = {"tools_reported": False}
        elif self._tools_verified or not isinstance(message, (AssistantMessage, StreamEvent, ResultMessage)):
            return
        elif getattr(message, "is_error", False) or getattr(message, "error", None):
            return
        else:
            facts = {"tools_reported": False}
        record_backend_failure(
            runlog,
            stage=stage,
            provider="claude",
            reason=REASON_UNEXPECTED_TOOLS,
            phase="turn",
            original_type="BackendFailure",
            **facts,
        )
        raise BackendFailure(
            f"見えている道具が渡した物と違うので止めました（{stage}）",
            reason=REASON_UNEXPECTED_TOOLS,
            phase="turn",
            facts=facts,
        )

    async def _read_turn(
        self, acc: _TurnAccumulator, *, runlog, stage: str, stream: _ResponseStream | None
    ) -> tuple[ResultMessage | None, list[TaskNotificationMessage]]:
        """1 turn 分を ``ResultMessage`` まで読み、途中の message を ``acc`` に積む。

        返り値は ``(ResultMessage, この turn で見た背景 task 通知)``。stream が
        ``ResultMessage`` 無しで終わったら ``ResultMessage`` は ``None``。
        """
        assert self._client is not None
        notifications: list[TaskNotificationMessage] = []
        async for message in self._client.receive_response():
            # 実際に走ったモデル名を最初の assistant 応答から拾う（#409）。``model_hint()`` が
            # ``None`` の stage は CLI の既定モデルに落ちるため、設定値からは実名が分からない。
            # ``AssistantMessage.model`` は SDK 必須フィールドなので getattr で十分。
            if not acc.model:
                acc.model = getattr(message, "model", "") or ""
            self._verify_tools(message, runlog=runlog, stage=stage)
            if isinstance(message, ResultMessage):
                acc.last_result = message
                return message, notifications
            if isinstance(message, TaskNotificationMessage):
                notifications.append(message)
            if isinstance(message, UserMessage) and message.uuid is not None and message.uuid == self._prompt_uuid:
                # 自分の prompt の replay。tool block ではないので記録に回さない。
                acc.prompt_seen = True
                continue
            if stream is not None and acc.prompt_seen and not self._is_retry_auth_message(message):
                stream.accept(message)
            # Announce the session id as soon as it appears in the stream
            # (the init ``SystemMessage`` carries it) rather than waiting for
            # the terminal ``ResultMessage`` — a turn killed mid-flight (PC
            # sleep / app close / crash) never reaches that terminal message,
            # so consumers that persist a resume marker need the id early
            # (Issue #1302). Recorded once into the RunLog so the existing
            # observer channel forwards it; no-op for hosts without a RunLog.
            if not acc.session_id_announced and runlog is not None:
                early_session_id = _message_session_id(message)
                if early_session_id:
                    runlog.event_sync(EVENT_SESSION_ID, stage=stage, session_id=early_session_id)
                    acc.session_id_announced = True
            if runlog is not None and isinstance(message, SystemMessage):
                _record_system_message(acc, message, runlog=runlog, stage=stage)
            self._record_message_blocks(
                message,
                runlog=runlog,
                stage=stage,
                tool_uses=acc.tool_uses,
                skill_tool_use_ids=acc.skill_tool_use_ids,
                tool_results=acc.tool_results,
                texts=acc.texts,
            )
        return None, notifications

    def _turn_result(self, message: ResultMessage | None, acc: _TurnAccumulator, *, runlog, stage: str) -> TurnResult:
        metrics = TurnMetrics()
        session_id = ""
        # 停止を頼んだ後の実行中エラー（実測: ``terminal_reason=aborted_*``）は止めた結果。#2673
        stopped = (
            message is not None
            and message.is_error
            and self._interrupt_requested
            and message.subtype == "error_during_execution"
        )
        if message is not None:
            metrics = _metrics_from_result_message(message)
            if stopped:
                if runlog is not None:
                    reason = getattr(message, "terminal_reason", None)
                    record_turn_interrupted(
                        runlog, stage=stage, provider="claude", subtype=message.subtype, terminal_reason=reason
                    )
            elif message.is_error:
                # CLI がエラーで turn を終えた（未ログイン等）。``result`` は失敗文言であって
                # モデルの応答ではないので、``TurnResult`` にして返さない（#1883）。
                from doggies.domain.common.telemetry import record_turn_metrics

                record_turn_metrics(runlog, stage=stage, metrics=metrics)
                error = self._error_result_exception(message, runlog=runlog)
                self._selection.explain_failure(self._spec.name, "claude", error)
                if isinstance(error, TurnBudgetExhausted):
                    error.partial_text = "\n\n".join(acc.texts)  # 上限停止でも途中の答えを残す（#2707）
                raise error
            session_id = message.session_id or ""
        return TurnResult(
            text="\n\n".join(acc.texts) if stopped else (message.result if message is not None else None) or "",
            session_id=session_id,
            resume_command=f"claude --resume {session_id}" if session_id else "",
            metrics=metrics,
            tool_uses=tuple(acc.tool_uses),
            tool_results=tuple(acc.tool_results),
            # Surfaced by stages whose ``StageContext.output_schema()``
            # returns a dict (Issue #452). Absent for stages that don't
            # request a schema → ``None``.
            structured_output=getattr(message, "structured_output", None),
            model=acc.model,
            stopped=stopped,
        )

    def _record_message_blocks(
        self,
        message: object,
        *,
        runlog,
        stage: str,
        tool_uses: list[ToolUse],
        skill_tool_use_ids: set[str],
        tool_results: list[ToolResult],
        texts: list[str] | None = None,
    ) -> None:
        """Record one SDK message's ``content`` blocks into RunLog + return arrays.

        LLM 自身の文（``AssistantMessage`` の ``TextBlock``）は ``assistant_text`` として届いた順に
        残す（#2479）。``UserMessage`` も文のブロックを持てるので、ブロックの型だけでは発言者を
        区別できない — 利用者側の文は残さない。思考（``ThinkingBlock``）は残さない。
        """
        if self._is_retry_auth_message(message):
            return  # 配り直しを待つ認証エラーの文は、答えにも記録にも残さない（再試行の記録が残る）
        from_assistant = isinstance(message, AssistantMessage)
        for block in getattr(message, "content", None) or []:
            if isinstance(block, ThinkingBlock):
                continue
            if isinstance(block, TextBlock):
                if from_assistant and runlog is not None:
                    runlog.event_sync("assistant_text", stage=stage, **capped_fields("text", block.text))
                if from_assistant and texts is not None and getattr(message, "parent_tool_use_id", None) is None:
                    texts.append(block.text)  # 答えは本人の発言だけ。子 agent の発言は RunLog にだけ残す（#2707）
                continue
            if getattr(block, "name", None) is not None:
                self._record_tool_use_block(
                    block, runlog=runlog, stage=stage, tool_uses=tool_uses, skill_tool_use_ids=skill_tool_use_ids
                )
            else:
                self._record_tool_result_block(
                    block,
                    runlog=runlog,
                    stage=stage,
                    tool_results=tool_results,
                    skill_tool_use_ids=skill_tool_use_ids,
                )

    def _record_tool_use_block(
        self,
        block: object,
        *,
        runlog,
        stage: str,
        tool_uses: list[ToolUse],
        skill_tool_use_ids: set[str],
    ) -> None:
        tool_name = getattr(block, "name", None)
        tool_input = getattr(block, "input", {}) or {}
        if tool_name == "mcp__doberman_context__maintenance":
            # The maintenance operation logs its own metadata without the project rules.
            tool_input = {}
        hint = _tool_use_hint(tool_input)
        recorded_hint = record_hint(hint)
        native_id = getattr(block, "id", None)
        if runlog is not None:
            runlog.event_sync(
                "tool_use",
                stage=stage,
                tool=str(tool_name),
                tool_use_id=native_id,
                input_hint=recorded_hint,
                **capped_fields("input", tool_input),
            )
        if str(tool_name) == "Skill" and native_id is not None:
            skill_tool_use_ids.add(str(native_id))
        if native_id is not None:
            self._activity_tools[str(native_id)] = str(tool_name)
        if self.on_tool_use is not None and tool_name not in _ACTIVITY_SUPPRESSED_TOOLS:
            self.on_tool_use(str(tool_name), hint)
        tool_uses.append(
            ToolUse(
                tool_call_id=str(native_id) if native_id is not None else f"claude:{len(tool_uses):04d}",
                native_tool_call_id=str(native_id) if native_id is not None else None,
                name=str(tool_name),
                input_hint=recorded_hint,
            )
        )

    def _activity_tool(self, tool_use_id: str) -> str | None:
        """``tool_use_id`` の tool 名（この turn で見た ``tool_use`` から。見ていなければ ``None``）。"""
        return self._activity_tools.get(tool_use_id)

    def _record_tool_result_block(
        self,
        block: object,
        *,
        runlog,
        stage: str,
        tool_results: list[ToolResult],
        skill_tool_use_ids: set[str],
    ) -> None:
        tool_use_id = getattr(block, "tool_use_id", None)
        if tool_use_id is None:
            # Non-tool block (text / thinking / ...) — ignore.
            return
        is_error = bool(getattr(block, "is_error", False))
        content = getattr(block, "content", "")
        summary = (
            ""
            if self._activity_tool(str(tool_use_id)) == "mcp__doberman_context__maintenance"
            else _tool_error_summary(content)
        )
        if self.on_tool_result is not None and self._activity_tool(str(tool_use_id)) not in _ACTIVITY_SUPPRESSED_TOOLS:
            self.on_tool_result(summary, is_error)
        if runlog is not None:
            runlog.event_sync(
                "tool_result",
                stage=stage,
                level="error" if is_error else "info",
                tool_use_id=tool_use_id,
                is_error=is_error,
                content_preview=summary,
            )
            # skill 未解決の検知 (#1568)。判定は共有 (runlog_bridge) で、切り詰め前の
            # 生 content に対して行う（``summary`` は 120 字で切れており skill 名を失う）。
            if str(tool_use_id) in skill_tool_use_ids:
                record_skill_unresolved(
                    runlog,
                    stage=stage,
                    content=content,
                    skill_names=self._spec.skill_names,
                    tool_use_id=str(tool_use_id),
                )
        tool_results.append(
            ToolResult(
                tool_call_id=str(tool_use_id),
                is_error=is_error,
                content_preview=summary,
            )
        )

    # ---- introspection helpers --------------------------------------------

    @property
    def spec(self) -> "StageSpec":
        return self._spec

    @property
    def ctx(self) -> StageContext:
        return self._ctx

    @property
    def client(self) -> ClaudeSDKClient | None:
        """Underlying SDK client (only available between aenter / aexit)."""
        return self._client

    @staticmethod
    def empty_metrics() -> TurnMetrics:
        """Convenience for tests / fallback metrics objects."""
        return TurnMetrics()


async def available_models() -> list[str]:
    """初期化だけで選択候補を取得する。"""
    import tempfile

    # 推論と同じ送り先にそろえる（#242）。base URL があってキーが無いときは、起動せずに例外で止まる。
    env = claude_endpoint.claude_launch_env(os.environ)
    with tempfile.TemporaryDirectory() as cwd:
        options = ClaudeAgentOptions(
            cwd=cwd,
            tools=[],
            max_buffer_size=_MAX_JSON_BUFFER_BYTES,
            strict_mcp_config=True,
            env=env,
            extra_args={"no-session-persistence": None},
        )
        async with ClaudeSDKClient(options) as client:
            info = await client.get_server_info()
            return list(
                dict.fromkeys(
                    m["value"] for m in (info or {}).get("models", []) if m.get("value") not in (None, "", "default")
                )
            )
    return []
