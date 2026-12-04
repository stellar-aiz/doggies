"""Stage .md frontmatter → ``StageSpec`` ローダ (案 Y / 2026-05-18 設計)。

``core/dogs/{dog}/{stage}.md`` の YAML frontmatter に Stage 設定を宣言し、
本モジュールが ``StageSpec`` インスタンスに変換する。設計の詳細・他案
との比較・選択理由は ``docs/history/20260518_stage-recipe-and-agent-md.md``
を参照。

設計の核心：

- **agent .md = 「coherent な LLM セッション 1 単位」の宣言的レシピ**
- **1 file = 1 Stage** (atomicity)。1:N の stage は物理分割
  で 1:1 に整える (pre-meeting.md / backyard-chat.md / post-meeting.md)
- ``StageSpec`` dataclass はそのまま runtime contract として残し、construction
  だけが本モジュールに移る
- ``commands/{dog}/stages.py`` は ``load_stage_manifest(...)`` を呼ぶ薄い
  declaration になる

Frontmatter スキーマ (確定形):

```yaml
---
name: shepherd-pre-meeting           # kebab-case、filename と一致
description: <人間向け 1 行>
models:
  claude: opus                       # backend ごと模型名 (null は未対応)
  codex: gpt-6.1-sol
effort: low                          # optional: low / medium / high
tools: [Read, Glob, Grep, Skill, Write, Edit]
permission_policy: no_bash           # 文字列 → PermissionPolicy インスタンス
permission_mode: default             # Claude SDK の knob
requires:
  skill_discovery: true
  persistent_conversation: true
  file_write: true
---
<persona 本文 = system_prompt の内容>
```

未指定フィールドはセーフ default で埋める。typo (例: `permission_policy:
no_bsh`) は ``ManifestError`` で startup 時に fail。
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import cast

from doggies.assets import declared_skill_names, parse_agent_frontmatter
from doggies.domain.common.permissions import (
    DefaultBashDenyPolicy,
    NoBashPolicy,
    ReadOnlyBashPolicy,
)
from doggies.domain.common.ports import EffortLevel, PermissionPolicy
from doggies.services.llm.ports import ExecutionLimits, StageModelConfig, StageSpec, SubagentLimits


class ManifestError(Exception):
    """Agent .md frontmatter が不正な場合に raise する。

    `factory.resolve` の ``IncompatibleBackendError`` (capability mismatch)
    とは別系統。こちらは **catalog そのものが書き間違っている** 場合の
    startup-time エラー。``ALL_STAGES`` 集約時 (module import 時) に発火
    して fail-fast する。
    """

    def __init__(self, *, agent_id: str, reason: str) -> None:
        self.agent_id = agent_id
        self.reason = reason
        super().__init__(f"agent manifest {agent_id!r}: {reason}")


# permission_policy 文字列 → クラス変換 (型安全を犠牲にした case Y の唯一の
# 譲歩点)。新しい PermissionPolicy を追加する時はここに登録する。
_PERMISSION_POLICY_REGISTRY: dict[str, type[PermissionPolicy]] = {
    "no_bash": NoBashPolicy,
    "default_bash_deny": DefaultBashDenyPolicy,
    "read_only": ReadOnlyBashPolicy,
}


def load_stage_manifest(agent_id: str) -> StageSpec:
    """``core/dogs/{dog}/{stage}.md`` の frontmatter を ``StageSpec`` に変換する。

    呼び出し側は ``commands/{dog}/stages.py`` の module-level 定数として：

    ```python
    SHEPHERD_PRE_MEETING = load_stage_manifest("shepherd-pre-meeting")
    ```

    と書く。registry.collect が ``ALL_STAGES`` を集めるタイミング (import 時)
    で frontmatter parse が走るので、不正は startup-time に出る。
    """
    path = agent_file_source_path(agent_id)
    meta, body = parse_agent_frontmatter(path)
    if not meta:
        raise ManifestError(
            agent_id=agent_id,
            reason=f"frontmatter not found or invalid at {path}",
        )

    # schema は body に埋め込まず ``StageContext.output_schema()`` で backend へ渡す
    # (#1346 / #1347)。埋め込みの展開機構は撤去済みなので、書き戻された
    # プレースホルダは文字列のまま LLM に届く。読み込み時に止める (#2260)。
    if "{{schema:" in body:
        raise ManifestError(
            agent_id=agent_id,
            reason=(
                f"body of {path} contains a {{{{schema:...}}}} placeholder; "
                "stage bodies no longer embed schemas — pass them via StageContext.output_schema()"
            ),
        )

    # ``name`` は agent .md の filename と一致させる規約 (case Y / A=1)。
    declared_name = meta.get("name")
    if declared_name != agent_id:
        raise ManifestError(
            agent_id=agent_id,
            reason=(f"frontmatter ``name: {declared_name!r}`` does not match filename ``{agent_id}.md``"),
        )

    allowed_tools = _resolve_tools(agent_id, meta.get("tools", []))
    skill_names = declared_skill_names(agent_id)
    return StageSpec(
        name=agent_id,
        models=_resolve_models(agent_id, meta.get("models", {})),
        allowed_tools=allowed_tools,
        permission_policy=_resolve_permission_policy(agent_id, meta.get("permission_policy", "no_bash")),
        agent_id=agent_id,
        effort=_resolve_effort(agent_id, meta.get("effort")),
        execution_limits=_resolve_execution_limits(agent_id, meta.get("execution_limits")),
        skill_names=skill_names,
        entry_skill=_resolve_entry_skill(agent_id, meta.get("entry_skill"), allowed_tools, skill_names),
        permission_mode=_resolve_permission_mode(meta),
        requires_skill_discovery=_get_requires(meta, "skill_discovery"),
        requires_persistent_conversation=_get_requires(meta, "persistent_conversation"),
        requires_file_write=_get_requires(meta, "file_write"),
        requires_response_stream=_get_requires(meta, "response_stream"),
        requires_claude_code_settings_hooks=_get_requires(meta, "claude_code_settings_hooks"),
        requires_claude_code_env_vars=_get_requires(meta, "claude_code_env_vars"),
        requires_custom_tools=_get_requires(meta, "custom_tools"),
        system_prompt=body,
    )


def _resolve_permission_mode(meta: dict) -> str:
    """Claude SDK の ``permission_mode``。明示されていればその値、無ければ ``requires.file_write`` から導く（#2320）。

    ``permission_mode`` は provider（Claude SDK）固有の設定。ファイルを書く stage（``requires.file_write: true``）は、
    書き込みの
    承認を自動にしないと非対話の turn が止まるので、本体が ``acceptEdits`` を導く。明示している内蔵の犬の stage の
    値は変えない（全 stage の解決結果を test が固定する）。
    """
    explicit = meta.get("permission_mode")
    if explicit is not None:
        return str(explicit)
    return "acceptEdits" if _get_requires(meta, "file_write") else "default"


def agent_file_source_path(agent_id: str) -> Path:
    """``agent_id`` に対応する ``core/dogs/{dog}/{stage}.md`` のソースパス。

    識別子 ⇔ パスは ``assets.dog_md_paths()`` (``core/dogs/`` への rglob) を
    唯一の正典として解決する。未知の ``agent_id`` の場合は ``core/dogs/`` 直下の
    非実在パスを返し、``load_stage_manifest`` 側で frontmatter 不在として
    ``ManifestError`` に倒す (KeyError を呼び出し側へ漏らさない)。
    """
    from doggies.assets import DOGS_DIR, dog_md_paths

    builtin = dog_md_paths().get(agent_id)
    if builtin is not None:
        return builtin
    return DOGS_DIR / f"{agent_id}.md"


# ---------------------------------------------------------------------------
# Field resolvers
# ---------------------------------------------------------------------------


def _resolve_models(agent_id: str, raw: object) -> StageModelConfig:
    if not isinstance(raw, dict):
        raise ManifestError(
            agent_id=agent_id,
            reason=f"``models`` must be a mapping, got {type(raw).__name__}",
        )
    claude = raw.get("claude")
    codex = raw.get("codex")
    if claude is not None and not isinstance(claude, str):
        raise ManifestError(
            agent_id=agent_id,
            reason=f"``models.claude`` must be a string or null, got {type(claude).__name__}",
        )
    if codex is not None and not isinstance(codex, str):
        raise ManifestError(
            agent_id=agent_id,
            reason=f"``models.codex`` must be a string or null, got {type(codex).__name__}",
        )
    return StageModelConfig(claude=claude, codex=codex)


def _resolve_effort(agent_id: str, raw: object) -> EffortLevel | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or raw not in {"low", "medium", "high"}:
        raise ManifestError(
            agent_id=agent_id,
            reason=f"``effort`` must be one of low, medium, high, got {raw!r}",
        )
    return cast(EffortLevel, raw)


def _resolve_execution_limits(agent_id: str, raw: object) -> ExecutionLimits | None:
    """Parse the strict ``execution_limits`` subtree.

    Other historical frontmatter keys remain permissive for compatibility,
    but a misspelled safety limit must never be ignored.  ``bool`` is rejected
    explicitly because it is an ``int`` subclass in Python/YAML.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ManifestError(
            agent_id=agent_id,
            reason=f"``execution_limits`` must be a mapping, got {type(raw).__name__}",
        )
    allowed = {"max_turns", "max_model_responses", "max_duration_seconds", "max_cost_usd", "task_tokens", "subagents"}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise ManifestError(agent_id=agent_id, reason=f"unknown ``execution_limits`` key(s): {unknown}")

    subagents = _resolve_subagent_limits(agent_id, raw.get("subagents"))
    return ExecutionLimits(
        max_turns=_positive_int(agent_id, "execution_limits.max_turns", raw.get("max_turns")),
        max_model_responses=_positive_int(
            agent_id, "execution_limits.max_model_responses", raw.get("max_model_responses")
        ),
        max_duration_seconds=_positive_int(
            agent_id, "execution_limits.max_duration_seconds", raw.get("max_duration_seconds")
        ),
        max_cost_usd=_positive_number(agent_id, "execution_limits.max_cost_usd", raw.get("max_cost_usd")),
        task_tokens=_positive_int(agent_id, "execution_limits.task_tokens", raw.get("task_tokens")),
        subagents=subagents,
    )


def _resolve_subagent_limits(agent_id: str, raw: object) -> SubagentLimits | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ManifestError(
            agent_id=agent_id,
            reason=f"``execution_limits.subagents`` must be a mapping, got {type(raw).__name__}",
        )
    allowed = {"max_depth", "max_concurrent", "max_total"}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise ManifestError(
            agent_id=agent_id,
            reason=f"unknown ``execution_limits.subagents`` key(s): {unknown}",
        )
    max_depth = _non_negative_int(agent_id, "execution_limits.subagents.max_depth", raw.get("max_depth"))
    max_concurrent = _positive_int(agent_id, "execution_limits.subagents.max_concurrent", raw.get("max_concurrent"))
    max_total = _positive_int(agent_id, "execution_limits.subagents.max_total", raw.get("max_total"))
    if max_concurrent is not None and max_total is not None and max_concurrent > max_total:
        raise ManifestError(
            agent_id=agent_id,
            reason="``execution_limits.subagents.max_concurrent`` must be <= ``max_total``",
        )
    return SubagentLimits(max_depth=max_depth, max_concurrent=max_concurrent, max_total=max_total)


def _positive_int(agent_id: str, field: str, raw: object) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise ManifestError(agent_id=agent_id, reason=f"``{field}`` must be a positive integer, got {raw!r}")
    return raw


def _non_negative_int(agent_id: str, field: str, raw: object) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ManifestError(agent_id=agent_id, reason=f"``{field}`` must be a non-negative integer, got {raw!r}")
    return raw


def _positive_number(agent_id: str, field: str, raw: object) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw <= 0 or not math.isfinite(raw):
        raise ManifestError(agent_id=agent_id, reason=f"``{field}`` must be a finite positive number, got {raw!r}")
    return float(raw)


def _resolve_tools(agent_id: str, raw: object) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ManifestError(
            agent_id=agent_id,
            reason=f"``tools`` must be a list, got {type(raw).__name__}",
        )
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ManifestError(
                agent_id=agent_id,
                reason=f"each ``tools`` entry must be a string, got {type(item).__name__}: {item!r}",
            )
        out.append(item)
    return tuple(out)


def _resolve_permission_policy(agent_id: str, raw: object) -> PermissionPolicy:
    if not isinstance(raw, str):
        raise ManifestError(
            agent_id=agent_id,
            reason=f"``permission_policy`` must be a string, got {type(raw).__name__}",
        )
    cls = _PERMISSION_POLICY_REGISTRY.get(raw)
    if cls is None:
        known = sorted(_PERMISSION_POLICY_REGISTRY)
        raise ManifestError(
            agent_id=agent_id,
            reason=f"unknown ``permission_policy``: {raw!r} (known: {known})",
        )
    return cls()


def _resolve_entry_skill(
    agent_id: str, raw: object, allowed_tools: tuple[str, ...], skill_names: tuple[str, ...]
) -> str | None:
    """frontmatter ``entry_skill``（新しい会話の最初の turn で名指しする skill。#2770）。

    値は自犬の skill の leaf 名 1 つ。``Skill`` を許可していない stage では skill が候補に並ばず、
    名指ししても provider が解決できないので宣言を拒む。自犬の skill に無い名前も同じ理由で拒む。
    どちらも import 時の ``ManifestError``（起動前に止める。憲章 4）。
    """
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw:
        raise ManifestError(agent_id=agent_id, reason=f"``entry_skill`` must be one skill name, got {raw!r}")
    if "Skill" not in allowed_tools:
        raise ManifestError(agent_id=agent_id, reason=f"``entry_skill: {raw}`` requires ``Skill`` in ``tools``")
    if raw not in skill_names:
        raise ManifestError(
            agent_id=agent_id,
            reason=f"``entry_skill: {raw}`` is not a skill of this dog (known: {list(skill_names)})",
        )
    return raw


def _get_requires(meta: dict, key: str) -> bool:
    requires = meta.get("requires", {})
    if not isinstance(requires, dict):
        return False
    value = requires.get(key, False)
    return bool(value)
