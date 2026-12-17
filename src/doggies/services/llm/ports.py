"""``StageSpec`` and ``StageModelConfig`` — adapter-layer stage descriptors.

These dataclasses live in the adapter layer (``services/llm/``) rather than
``domain/common/`` because they intentionally carry provider-specific
information (per-backend model names, Claude Code settings-hook capability
flags). The dogs' domain code never sees a ``StageSpec`` directly — it
receives the resolved ``StageBackend`` via dependency injection.

One ``StageSpec`` constant lives per stage in ``commands/{dog}/stages.py``.
The catalog is exported as ``ALL_STAGES: tuple[StageSpec, ...]`` from each
dog's ``stages`` module, and ``services/llm/registry.collect(*modules)``
merges them at startup.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from doggies.domain.common.ports import EffortLevel, PermissionPolicy


@dataclass(frozen=True)
class InProcessTool:
    """A dog-owned tool definition; provider adapters build the transport."""

    server: str
    name: str
    description: str
    schema: dict
    handler: Callable[[dict], Coroutine[Any, Any, dict]]


@dataclass(frozen=True)
class ExternalTool:
    """Dog-owned stdio tool launch request, without a provider config format."""

    name: str
    command: str
    args: tuple[str, ...]
    cwd: str
    enabled_tools: tuple[str, ...]
    read_only: bool = False
    env_vars: tuple[str, ...] = ()
    # Opt in to a declared tool's structured reply after successful provider completion.
    on_success: Callable[[str, dict], None] | None = None


@dataclass(frozen=True)
class StageModelConfig:
    """Per-backend concrete model identifier for one stage.

    Why no provider-neutral alias (e.g. ``"strong"`` / ``"fast"``):

    - Different vendor models have different strengths (long context,
      structured output, reasoning depth). Mapping them to a generic
      ``"strong"`` alias discards the stage author's intent and forces
      ``doggies`` to maintain an ever-shifting alias table per backend
      release.
    - ``None`` for a backend means "this stage is not configured for that
      backend" — a type-level statement that ``factory.resolve()`` enforces
      with ``IncompatibleBackendError``.

    Add a field per new backend as it lands. The registry is small enough
    that explicit per-backend fields beat a generic ``dict[str, str | None]``
    for grep-ability and IDE completion.
    """

    claude: str | None = None
    codex: str | None = None


@dataclass(frozen=True)
class SubagentLimits:
    """Provider-neutral limits for the subagent tree of one stage turn."""

    max_depth: int | None = None
    max_concurrent: int | None = None
    max_total: int | None = None


@dataclass(frozen=True)
class ExecutionLimits:
    """Execution controls declared by a stage manifest.

    ``max_duration_seconds`` bounds one user request, including preparation.
    ``max_turns`` is Claude's native limit; ``max_model_responses`` counts
    Codex notifications across the root and descendants. These have distinct
    scopes and must not be presented as equivalent. ``max_cost_usd`` is a
    Claude client estimate, never a billing guarantee. Tokens are diagnostic.
    """

    max_turns: int | None = None
    max_model_responses: int | None = None
    max_duration_seconds: int | None = None
    max_cost_usd: float | None = None
    task_tokens: int | None = None
    subagents: SubagentLimits | None = None


@dataclass(frozen=True)
class StageSpec:
    """All knowledge about one stage that the adapter / factory needs.

    Composes three concerns into one constant:

    1. **Identity** — ``name`` is the dot-separated fully-qualified id used
       as ``settings.json`` override key and CLI argument (e.g. ``doggies llm
       show husky-issue``).
    2. **Capabilities the stage requires** — ``permission_policy`` plus the
       ``requires_*`` booleans. The factory matches these against the
       chosen backend's advertised support and rejects mismatches before
       any LLM call happens.
    3. **Provider hookup data** — ``allowed_tools`` and ``models`` carry
       what each backend needs to build its options object.

    The ``permission_policy`` field is a Protocol instance, not a string —
    backends do ``type(spec.permission_policy) in self.supports_policies``
    to decide compatibility. This keeps the policy implementations free to
    add new methods later without breaking the capability contract.
    """

    name: str
    models: StageModelConfig
    allowed_tools: tuple[str, ...]
    permission_policy: PermissionPolicy
    agent_id: str
    """Stage identifier (e.g. ``"husky-issue"``) corresponding to
    ``core/dogs/{dog}/{stage}.md``. Used as the ``load_stage_manifest`` lookup
    key and the RunLog dog/stage key — it is an identifier, not a filesystem
    path."""

    effort: EffortLevel | None = None
    """Provider-neutral reasoning effort declared by the stage.

    ``None`` delegates to the provider default and preserves the behaviour of
    manifests written before the effort contract existed.
    """

    execution_limits: ExecutionLimits | None = None
    """Per-turn resource limits from the stage manifest.

    ``None`` preserves the pre-limit behaviour for existing stages. A backend
    that cannot honour a declared control (including advisory ``task_tokens``)
    must be rejected before the session opens.
    """

    skill_names: tuple[str, ...] = ()
    """この犬が候補として見てよい skill 名（``core/skills/{dog}/`` の leaf 名）。

    user scope は全犬 + ユーザー手置きが flat に同居する共有空間なので、``Skill``
    を許可しただけでは他犬の道具まで候補に並ぶ。``assets.declared_skill_names``
    が ``core/`` から導出したこのリストを Claude backend が
    ``ClaudeAgentOptions.skills`` へ渡し、可視範囲を自犬ぶんへ絞る（#1483）。
    manifest 外（ユーザーが手で置いた skill）は含めない。v2 plugin の skill（``<plugin>:<leaf>``）は
    配送の報告から足す（#2373）。
    ``Skill`` を宣言しない stage では参照されない。"""

    entry_skill: str | None = None
    """新しい会話の最初の turn で名指しして起動する skill（``skill_names`` の 1 つ。#2770）。

    provider が本文を決定論で会話に入れる口は user input の起動記法だけなので、backend がこの名前を
    自分の記法に訳して依頼の先頭に置く。stage は leaf 名だけを書く（1 stage 1 skill）。
    ``Skill`` を許可した stage の ``skill_names`` にある名前だけ宣言できる（manifest が import 時に検査）。"""

    permission_mode: str = "default"
    """Claude SDK's ``permission_mode`` knob (``"default"`` / ``"acceptEdits"``
    / ``"plan"`` / ``"bypassPermissions"``). Per-stage value carried verbatim
    from the legacy ``_options`` builders. Non-Claude backends derive their
    own sandbox flag from this string."""

    # Capability requirements (each one gates a backend out at startup).
    requires_skill_discovery: bool = False
    """Stage spawns the Claude Code ``Skill`` tool dynamically. Backends
    without Skill discovery must either inline portable SKILL.md frontmatter
    at build time or fail loudly when this flag is set."""

    requires_persistent_conversation: bool = False
    """Stage needs the backend to keep a single session across many turns
    (currently only ``shepherd.listen``). Backends that re-open per turn
    (process-spawn-style) take a latency hit — factory treats this as a
    capability hint, not a hard gate."""

    requires_response_stream: bool = False
    """Opt in to root-answer text events through the current RunLog observer.

    Enable only on the user-facing stage, never on auxiliary stages. This is
    independent of persistent_conversation and defaults off. Unsupported
    backends fail at resolution. A RunLog must exist when the turn starts.

    Contract (all payloads are JSON primitives, no SDK objects):
    - response_started: response_id (= prompt correlation id), seq=0.
    - response_text_delta: response_id, seq, message_id, block_index, text.
      block_index is the text-only ordinal within the message (not the raw
      provider content index). Append ONLY to that block in seq order.
      seq increases per response.
    - response_text_done: same identity, text, chars. This is the authoritative
      complete block, NOT another append. Missing deltas are filled before it;
      conflicting snapshots fail the response instead of guessing a splice.
    - response_finished: response_id, seq, outcome (completed/stopped/failed),
      reason, text, final_message_id. text is the final TurnResult text on
      success, accumulated partial text otherwise. Intermediate tool preambles
      belong to separate message ids; they are not part of the final answer.
      final_message_id identifies the last root text message (empty if absent).
      Successful text must match that message's completed blocks joined by two
      newlines; missing/conflicting final snapshots fail explicitly.

    Only root messages after our prompt replay are published. A missing replay
    is a correlation failure, never permission to publish unclassified text.
    Thinking, child-agent messages and background turns are excluded. A stopped
    block may have deltas without text_done. Finished is emitted once, including
    exceptions/cancellation; process death can leave it absent. Consumers retain
    received blocks and treat missing terminal/seq gaps as incomplete, not
    successful, and never automatically replay a write. RunLog observer delivery
    remains best effort; session snapshot/reconnection belongs to the caller.
    """

    requires_file_write: bool = False
    """Stage performs file mutations (Write / Edit). Drives sandbox-style
    permission choices in non-Claude backends."""

    requires_claude_code_settings_hooks: bool = False
    """Stage relies on conditional ``PreToolUse`` hooks declared in
    ``{cwd}/.claude/settings.json`` (e.g. ``Bash(git commit *) ->
    ./scripts/pre-commit.sh``). Backends that don't read Claude Code
    settings cannot reproduce this — such stages are Claude-only."""

    requires_claude_code_env_vars: bool = False
    """Stage relies on ``CLAUDE_*`` environment variables surfaced by
    Claude Code (e.g. ``CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR``).
    Non-Claude backends do not honour these."""

    requires_custom_tools: bool = False
    """Stage exposes in-process (SDK) MCP tools via ``StageContext.mcp_servers()``
    (e.g. command-local tools). Only the Claude backend
    can host in-process MCP servers; backends without this capability are
    rejected by the factory at startup (silent tool loss would otherwise
    surface as broken behaviour at runtime)."""

    requires_exact_tools: bool = False
    """見えている道具が渡した物と違えば、応答を受け取る前に止める（#177）。宣言外の道具の呼び出しは、この指定が
    無くても実行前に断る。これは、道具の名前や説明が見えること自体も許さない stage のための二重の確認。

    利用者のコネクタが見えるだけでも止まるので、利用者の設定を切る stage だけが指定する。確かめられるのは道具の一覧を
    知らせる Claude だけ。Codex は知らせないので、確かめずに動く（渡す設定の側で絞る）。"""

    system_prompt: str = ""
    """Persona body of the stage's ``core/dogs/{dog}/{stage}.md`` (YAML
    frontmatter stripped). ``load_stage_manifest`` reads the .md once and
    stores the body here; backends hand it straight to the SDK (Claude
    ``system_prompt=`` / Codex ``base_instructions=``). The stage .md is never
    injected to disk — the persona travels purely in-memory (#467)."""
