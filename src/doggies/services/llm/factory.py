"""Resolve a ``StageSpec`` into a configured ``StageBackend``.

The factory is the single entry point each dog's adapter calls to acquire a
backend. It:

1. validates the caller-supplied backend name (``"claude"`` or ``"codex"``;
   the name itself is resolved at the CLI boundary by
   ``resolve_backend_name`` — see its docstring for why ``resolve`` must not
   read the settings cascade itself),
2. validates that the chosen backend can honour every requirement the
   ``StageSpec`` declares (``permission_policy`` type + ``requires_*``
   flags + ``StageModelConfig.{backend}`` not None),
3. constructs the backend with the resolved model and the ``StageContext``
   delegate supplied by the dog.

Failure semantics — every mismatch surfaces *before* an LLM session opens,
exit code 2 from the CLI:

- ``IncompatibleBackendError`` for capability mismatches (policy not in
  ``supports_policies``, missing model, unsupported settings hooks, ...).
- ``RegistryError`` (re-raised from ``registry.collect``) for duplicate
  stage names — surfaced via ``doggies models list`` (the only surface that
  calls ``registry.collect``).
"""

from __future__ import annotations

from collections.abc import Iterable
from contextvars import ContextVar
from pathlib import Path

from doggies.domain.common.ports import EffortLevel, StageBackend, StageContext, current_effort_hint
from doggies.services.llm.model_settings import ModelSelection, overrides, resolve_model
from doggies.services.llm.ports import StageSpec


#: カスケードが何も言わなかったときの最終既定。
DEFAULT_BACKEND = "claude"


def preallocates_session_id(backend_name: str) -> bool:
    """Whether the provider accepts a caller-chosen ID before the first prompt."""
    return backend_name == "claude"


#: 能力 ``injected_skill_roots``: 注入物の置き場（``~/.doggies/injections/{dog}/<plugin>``）を、その backend の口で
#: LLM に見せられる（Claude は ``--plugin-dir``、Codex は ``skills/extraRoots/set``。#2768）。
INJECTED_SKILL_ROOTS = "injected_skill_roots"
_INJECTED_SKILL_ROOTS_BACKENDS = frozenset({"claude", "codex"})


def supports_injected_skill_roots(backend_name: str) -> bool:
    """Whether the provider can expose injected skill roots to the model (capability ``injected_skill_roots``)."""
    return backend_name in _INJECTED_SKILL_ROOTS_BACKENDS


#: 解決された backend の**由来層**（``project`` / ``org`` / ``user`` / ``default`` / ``flag``）。
#:
#: CLI 境界が ``set_backend_source`` で置き、``resolve`` が RunLog へ書くときに読む。
#: ``runlog._current`` と同じ ContextVar 方式にしてあるのは、由来を関数引数として全 verb の
#: 奥まで引き回さずに観測点まで届けるため。
#:
#: 既定が ``"flag"`` なのは confined 子のためである。子は親が解決済みの名前を ``--backend`` で
#: 受け取り、``~/.doggies/config/`` を読めない（#1598/#1646）。子の中で「由来は flag」と記録
#: するのは嘘ではなく、子にとっての事実そのものである。
_backend_source: ContextVar[str] = ContextVar("doggies_llm_backend_source", default="flag")

#: すでに ``llm_backend_resolved`` を書いた ``(run_id, stage)``。
#: 1 run が複数 stage を回す場合も、それぞれの実効設定を 1 行ずつ残す。
#:
#: ``RunLog`` 自体を集合に入れられない（``@dataclass`` は ``eq=True`` で ``__hash__`` が
#: ``None`` になるため unhashable）ので、安定 ID の ``run_id`` で持つ。1 プロセスあたり
#: 数件なので増加は問題にならない。
_logged_stages: set[tuple[str, str]] = set()


def set_backend_source(source: str) -> None:
    """CLI 境界で解決した由来層を記録する（``resolve`` の観測点が読む）。"""
    _backend_source.set(source)


def backend_source() -> str:
    """現在の由来層。CLI 境界が置いていなければ ``"flag"``（confined 子の既定）。"""
    return _backend_source.get()


class IncompatibleBackendError(Exception):
    """The chosen backend cannot honour every requirement of the stage spec.

    Carries the spec name and the specific reason for the message; the CLI
    surface (``doggies models list``) formats this for the user with a
    hint about which backend would work instead.
    """

    def __init__(self, *, stage: str, backend: str, reason: str) -> None:
        self.stage = stage
        self.backend = backend
        self.reason = reason
        super().__init__(f"{stage}: {reason} (backend={backend})")


def unavailable_reason(spec: StageSpec, backend_name: str) -> str | None:
    """Explain a catalog-level exclusion using the stage's declared requirements."""
    if getattr(spec.models, backend_name, None) is not None:
        return None
    if backend_name == "codex" and spec.requires_custom_tools:
        return "プロセス内の専用道具と書き込み制限を Codex で同じ強度にできない"
    return f"{backend_name} 用モデルが設定されていない"


def resolve_backend_name(start_dir: Path) -> tuple[str, str]:
    """設定カスケードから backend 名と**由来層**を解決する（#2037）。

    戻り値は ``("codex", "user")`` / ``("claude", "project")`` / ``("claude", "default")``
    のような ``(名前, 由来)`` の組。由来は ``project`` / ``org`` / ``user`` / ``default``
    （``flag`` は呼び出し側が ``--backend`` 明示時に自分で付ける）。

    **この関数は CLI 境界でだけ呼ぶ。** ``resolve`` から呼んではいけない。
    ``services/config.py`` の層読み取りは confined 子で ``PermissionError`` を
    **意図的に握り潰す**（``~/.doggies/config/settings.json`` は egress 資格情報を持つので
    子に見せない、という設計。#1598/#1646）。したがって confined 子の中で解決すると、
    **親は codex なのに子は黙って claude** という食い違いが生まれる。解決は confined 化する
    前に 1 回だけ行い、子には解決済みの名前を ``--backend`` で明示的に渡す。
    """
    from doggies.services.config import collect_settings_layers

    for layer_name, settings in collect_settings_layers(start_dir):
        if settings.llm.backend:
            return settings.llm.backend, layer_name
    return DEFAULT_BACKEND, "default"


def _source_hint(backend: str, source: str) -> str:
    """``IncompatibleBackendError`` に載せる「なぜこの backend なのか / どう戻すか」の 1 行。"""
    if source == "flag":
        return f"backend={backend} は --backend フラグで明示されています（外すと設定カスケードに従います）"
    where = {
        "project": "project 層（<dir>/.doggies/settings.json）",
        "org": "org 層（~/.doggies/config/orgs/<id>/settings.json）",
        "user": "user 層（~/.doggies/config/settings.json）",
        "default": "最終既定（どの層にも llm.backend の宣言なし）",
    }.get(source, source)
    return (
        f"backend={backend} の由来: {where}。"
        f"`--backend claude` を付けるか、`doggies settings set llm.backend claude` で既定を戻せます"
    )


def ensure_backend_supports(
    specs: Iterable[StageSpec],
    *,
    backend_name: str,
    source: str,
) -> None:
    """verb が回す stage が ``backend_name`` で動くかを**開始前に**確かめる（#2037・決定 D-3）。

    以前は各 stage の ``resolve`` 時点まで判定を遅らせていた（「事前の特別な検査関数は設けない」）。
    それは「ユーザーが ``--backend codex`` と明示的に打った」前提の判断で、**既定値由来で
    codex になる世界では成り立たない**（打っていないのに途中で落ちる）。verb の入口で落とす。

    ``models.{backend}`` が ``None`` の stage を 1 つでも含んでいたら
    :class:`IncompatibleBackendError` を送出する。メッセージには由来層と回避手段を必ず載せる
    （これが無いと「なぜ codex なのか」が利用者に分からない）。
    """
    for spec in specs:
        if getattr(spec.models, backend_name, None) is None:
            raise IncompatibleBackendError(
                stage=spec.name,
                backend=backend_name,
                reason=(
                    f"StageModelConfig.{backend_name} is None — {unavailable_reason(spec, backend_name)}"
                    f"。この stage は起動できません。{_source_hint(backend_name, source)}"
                ),
            )
        unsupported_limits = _unsupported_execution_limits(spec, backend_name)
        if unsupported_limits:
            raise IncompatibleBackendError(
                stage=spec.name,
                backend=backend_name,
                reason=(
                    "declared execution limits cannot be enforced: "
                    f"{', '.join(unsupported_limits)}\n  {_source_hint(backend_name, source)}"
                ),
            )


def _unsupported_execution_limits(spec: StageSpec, backend_name: str) -> list[str]:
    """Return missing controls that prevent a backend meeting the safety contract."""
    limits = spec.execution_limits
    if limits is None:
        return []
    if backend_name == "claude":
        missing = []
        if limits.max_duration_seconds is None:
            missing.append("max_duration_seconds (required request deadline)")
        if limits.max_turns is None:
            missing.append("max_turns (required provider turn ceiling)")
        if limits.subagents is None or limits.subagents.max_concurrent is None:
            missing.append("subagents.max_concurrent (required active-agent ceiling)")
        return missing
    if backend_name != "codex":
        return ["execution_limits"]

    # Codex counts all-tree model responses; multi-agent v2 enforces the
    # concurrent child ceiling. Provider-specific extras are logged separately.
    missing: list[str] = []
    if limits.max_duration_seconds is None:
        missing.append("max_duration_seconds (required request deadline)")
    if limits.max_model_responses is None:
        missing.append("max_model_responses (required tree response ceiling)")
    if limits.subagents is None or limits.subagents.max_concurrent is None:
        missing.append("subagents.max_concurrent (required active-agent ceiling)")
    return missing


def resolve(
    spec: StageSpec,
    *,
    ctx: StageContext,
    backend_name: str,
) -> StageBackend:
    """Pick + validate + construct a backend for one stage.

    ``backend_name`` は**必須引数**である（#2037）。既定値を持たせると、渡し忘れた経路が
    黙って ``"claude"`` で走ってしまい、親が解決した backend と食い違っても誰も気づけない。
    必須にしておけば渡し忘れは ``TypeError`` で即死する。名前の解決は
    ``resolve_backend_name`` が CLI 境界で行う（そちらの docstring 参照）。

    The ``ctx`` parameter is forwarded to the backend constructor; the
    backend keeps it as ``self._ctx`` and calls into it during ``turn()``
    for ``allowed_tools`` / ``permission_policy`` / etc.

    Capability mismatches (``requires_*`` flags + ``permission_policy``
    type + missing ``StageModelConfig.{backend}``) raise
    ``IncompatibleBackendError`` *before* opening any LLM session.
    """
    selection = resolve_model(spec, backend_name, user=overrides(backend_name).get(spec.name), runtime=ctx.model_hint())
    _record_resolution(spec, ctx, backend_name, selection)
    if backend_name == "codex":
        from doggies.services import confinement

        # The CLI child has the same redirected HOME and bundled runtime as the
        # turn. Unit-level factory users have no confined child to preflight.
        if confinement.is_confined():
            from doggies.services.llm.auth import codex_auth_status
            from doggies.services.runlog import current_runlog

            status = codex_auth_status()
            if (runlog := current_runlog()) is not None:
                runlog.event_sync("codex_auth_preflight", stage=spec.name, state=status.state, reason=status.reason)
            pending_api_key = status.state == "unknown" and status.reason == "api_key_not_verified"
            if status.state != "authenticated" and not pending_api_key:
                remedy = (
                    "`codex login` で認証してください"
                    if status.state == "unauthenticated"
                    else "認証状態を確認できません。同梱 Codex CLI を点検して再試行してください"
                )
                raise IncompatibleBackendError(
                    stage=spec.name,
                    backend=backend_name,
                    reason=f"Codex 認証: {status.state} ({status.reason})。{remedy}",
                )
    if backend_name == "claude":
        return _build_claude(spec, ctx, selection)
    if backend_name == "codex":
        return _build_codex(spec, ctx, selection)
    raise IncompatibleBackendError(
        stage=spec.name,
        backend=backend_name,
        reason=f"unknown backend {backend_name!r}; supported: claude, codex",
    )


def resolve_effort(spec: StageSpec, ctx: StageContext) -> tuple[EffortLevel | None, str]:
    """Resolve effective effort and its observable source."""
    # ``getattr`` keeps third-party/older delegate implementations source-compatible
    # while the typed StageContext contract moves to the explicit accessor.
    hint = getattr(ctx, "effort_hint", current_effort_hint)
    override = hint()
    if override is not None:
        return override, "flag"
    if spec.effort is not None:
        return spec.effort, "frontmatter"
    return None, "provider_default"


def _record_resolution(spec: StageSpec, ctx: StageContext, backend_name: str, selection: ModelSelection) -> None:
    """``llm_backend_resolved`` を RunLog へ 1 行書く（#2037）。

    **正常時も必ず書く。** 「なぜ codex で走ったのか」だけでなく「なぜ claude だったのか」も
    同じ行で答えられるようにするためで、失敗時だけ記録すると成功したランとの比較ができない。
    """
    from doggies.services.runlog import current_runlog

    runlog = current_runlog()
    key = (runlog.run_id, spec.name) if runlog is not None else None
    if runlog is None or key in _logged_stages:
        return
    assert key is not None
    _logged_stages.add(key)
    effort, effort_source = resolve_effort(spec, ctx)
    runlog.event_sync(
        "llm_backend_resolved",
        stage=spec.name,
        backend=backend_name,
        model=selection.model,
        model_source=selection.source,
        source=backend_source(),
        backend_source=backend_source(),
        effort=effort,
        effort_source=effort_source,
    )


def _build_claude(spec: StageSpec, ctx: StageContext, selection: ModelSelection) -> StageBackend:
    # Imported lazily so the top-level ``services.llm`` namespace doesn't
    # pull in ``claude-agent-sdk`` on import for non-Claude code paths.
    from doggies.services.llm.backend.claude import CLAUDE_SUPPORTED_POLICIES, ClaudeBackend

    if spec.models.claude is None:
        raise IncompatibleBackendError(
            stage=spec.name,
            backend="claude",
            reason="StageModelConfig.claude is None — stage not configured for Claude",
        )

    unsupported_limits = _unsupported_execution_limits(spec, "claude")
    if unsupported_limits:
        raise IncompatibleBackendError(
            stage=spec.name,
            backend="claude",
            reason=f"declared execution limits cannot be enforced: {', '.join(unsupported_limits)}",
        )

    if type(spec.permission_policy) not in CLAUDE_SUPPORTED_POLICIES:
        raise IncompatibleBackendError(
            stage=spec.name,
            backend="claude",
            reason=(
                f"permission_policy={type(spec.permission_policy).__name__} "
                f"not in supports_policies={[c.__name__ for c in CLAUDE_SUPPORTED_POLICIES]}"
            ),
        )

    return ClaudeBackend(spec=spec, ctx=ctx, selection=selection)


def _build_codex(spec: StageSpec, ctx: StageContext, selection: ModelSelection) -> StageBackend:
    """Validate and construct a Codex backend for ``spec``.

    Capability checks run in deliberate order so the error message points
    at the most-specific incompatibility:

    1. ``StageModelConfig.codex`` is ``None`` — stage opted out at the
       catalog level.
    2. ``requires_claude_code_settings_hooks=True`` — depends on
       ``{cwd}/.claude/settings.json`` PreToolUse hooks (command-level
       interceptors that wrap Bash invocations) Codex cannot reproduce
       — its sandbox is OS-level (seatbelt) and has no equivalent hook
       point.
    3. ``requires_custom_tools=True`` — Claude hosts in-process MCP tools;
       Codex must receive an explicit stdio MCP config from the stage context.
    4. ``permission_policy`` type not in ``CODEX_SUPPORTED_POLICIES``.

    ``requires_skill_discovery`` is **not** gated here: both backends
    support skill discovery (Claude via ``.claude/skills/``, Codex via
    ``.agents/skills/``); the command injects skills to the backend-resolved
    root via ``assets.skills_root_subdir`` so each runtime picks them up
    natively.

    Lazy import keeps the top-level namespace free of the heavy
    ``openai_codex`` dependency for Claude-only code paths.
    """
    from doggies.services.llm.backend.codex import CODEX_SUPPORTED_POLICIES, CodexBackend

    if spec.models.codex is None:
        raise IncompatibleBackendError(
            stage=spec.name,
            backend="codex",
            reason=(
                f"StageModelConfig.codex is None — {unavailable_reason(spec, 'codex')}。"
                "この機能は Codex で起動できません。Claude backend を選んでください"
            ),
        )

    unsupported_limits = _unsupported_execution_limits(spec, "codex")
    if unsupported_limits:
        raise IncompatibleBackendError(
            stage=spec.name,
            backend="codex",
            reason=f"declared execution limits cannot be enforced: {', '.join(unsupported_limits)}",
        )

    if spec.requires_claude_code_settings_hooks:
        raise IncompatibleBackendError(
            stage=spec.name,
            backend="codex",
            reason=(
                "requires_claude_code_settings_hooks=True — depends on "
                "{cwd}/.claude/settings.json hooks that Codex cannot reproduce"
            ),
        )

    if spec.requires_custom_tools and not (
        getattr(ctx, "external_tool", lambda: None)() or getattr(ctx, "codex_mcp_config", lambda: None)()
    ):
        raise IncompatibleBackendError(
            stage=spec.name,
            backend="codex",
            reason=("requires_custom_tools=True — Codex requires an external tool or stdio MCP config"),
        )

    if type(spec.permission_policy) not in CODEX_SUPPORTED_POLICIES:
        raise IncompatibleBackendError(
            stage=spec.name,
            backend="codex",
            reason=(
                f"permission_policy={type(spec.permission_policy).__name__} "
                f"not in supports_policies={[c.__name__ for c in CODEX_SUPPORTED_POLICIES]}"
            ),
        )

    return CodexBackend(spec=spec, ctx=ctx, selection=selection)


async def candidates(backend: str) -> list[str]:
    if backend == "claude":
        from doggies.services.llm.backend.claude import available_models
    elif backend == "codex":
        from doggies.services.llm.backend.codex import available_models
    else:
        raise ValueError(backend)
    return await available_models()
