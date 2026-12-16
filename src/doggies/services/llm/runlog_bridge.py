"""Translate a backend's structured turn events into RunLog rows.

The Claude backend wires ``tool_use`` / ``tool_result`` events into
``RunLog.event_sync`` from inside its own message walker. This module is
the shared bridge any future backend uses to keep the RunLog vocabulary
uniform:

- Different SDKs emit different ``tool_call_id`` shapes (Anthropic's
  ``tool_use_id`` UUID, sequence-style ``item_0`` ids, etc.). The bridge
  is the single place that synthesises a stable ``{backend}:{turn}:{seq}``
  id when the native id is missing or ambiguous, so downstream jq filters
  keep working unchanged.

- Permission gate decisions also flow through here so the
  ``permission_decision`` event has the same shape across backends
  (e.g. Claude's ``HookMatcher`` callback vs. a post-hoc sandbox warning
  from a subprocess-based backend).

- ``StageBackend`` の約束の合図（``prompt_sent`` / ``resume_state_missing``。#2727）も、
  provider を問わず doctor が同じキーで読めるようここで書く。

- Skill 未解決の検知（``skill_unresolved``）も同じ理由でここに置く。判定を
  片方の backend に書くと、もう片方が別の payload キーで似た行を書き始める
  （#1568 の AC-7 が禁じている「片方だけの実装」の再発形）。判定・イベント発行・
  summary への記録を 1 関数に閉じ、backend は観測点から呼ぶだけにする。

- LLM の応答を持つ欄の一覧（``RESPONSE_TEXT_FIELDS``）もここが正本。応答をログに残せない run は
  ``omit_response_text`` を ``RunLog.disk_event_filter`` に置く。残すかどうかは run の持ち主が決める。

The bridge records only stable RunLog fields; SDK notification interpretation
stays in each backend. ``synth_tool_call_id`` remains a stable symbol for the
factory and registry.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from doggies.domain.common.ports import (
    EVENT_PROMPT_SENT,
    EVENT_RESUME_STATE_MISSING,
    EVENT_SKILL_INVOKED,
    EVENT_TURN_EXECUTION_STOPPED,
    EVENT_TURN_INTERRUPTED,
    EVENT_TURN_RETRYING,
)
from doggies.services.llm.ports import ExecutionLimits

if TYPE_CHECKING:
    from doggies.services.runlog import RunLog


def split_spec_name(name: str) -> tuple[str, str]:
    """Return the dog and stage parts of a declared stage name."""
    head, _, tail = name.partition("-")
    return head or name, tail or ""


#: backend が書くイベントのうち、LLM の応答か、その一部を持ちうる欄。応答を新しい欄に書くときは、ここにも足す。
#: ``result`` と ``errors`` は CLI の説明も持つが、応答やツールの結果が混ざりうる。
RESPONSE_TEXT_FIELDS = frozenset({"text", "input", "input_hint", "content_preview", "result", "errors"})


def omit_response_text(record: dict[str, Any]) -> dict[str, Any]:
    """LLM の応答を持つ欄を落とした record を返す。落とした欄の名前だけを ``omitted`` に残す。"""
    payload = record["payload"]
    omitted = sorted(RESPONSE_TEXT_FIELDS & payload.keys())
    if not omitted:
        return record
    kept = {key: value for key, value in payload.items() if key not in RESPONSE_TEXT_FIELDS}
    return {**record, "payload": kept | {"omitted": omitted}}


def record_turn_interrupted(runlog: RunLog | None, *, stage: str, provider: str, **fields: Any) -> None:
    if runlog is not None:
        runlog.event_sync(EVENT_TURN_INTERRUPTED, stage=stage, provider=provider, **fields)


def record_backend_failure(
    runlog: RunLog | None,
    *,
    stage: str,
    provider: str,
    reason: str,
    phase: str,
    original_type: str,
    **facts: Any,
) -> None:
    """Keep classification and origin without duplicating prompt or provider output.

    ``facts`` は backend が観測できた分だけの原因の手がかり（#3259。Codex の接続の失敗では起動から失敗までの
    ``elapsed_ms``・子の ``exit_code``・同時の接続数 ``concurrent_connects``・伏せた後の子の ``stderr_tail``）。
    ``None`` の項目は書かない。
    """
    if runlog is not None:
        runlog.event_sync(
            "backend_failure",
            stage=stage,
            provider=provider,
            level="error",
            reason=reason,
            phase=phase,
            error_type=original_type,
            **{key: value for key, value in facts.items() if value is not None},
        )


def record_turn_execution_stopped(
    runlog: RunLog | None,
    *,
    stage: str,
    provider: str,
    reason: str,
    limit_name: str | None = None,
    configured: int | float | None = None,
    observed: int | float | None = None,
    **fields: Any,
) -> None:
    if runlog is not None:
        runlog.event_sync(
            EVENT_TURN_EXECUTION_STOPPED,
            stage=stage,
            provider=provider,
            reason=reason,
            limit_name=limit_name,
            configured=configured,
            observed=observed,
            **fields,
        )


def record_execution_limits(
    runlog: RunLog | None,
    *,
    stage_name: str,
    provider: str,
    limits: ExecutionLimits,
    enforcement: dict[str, tuple[str, str | None]],
    **details: Any,
) -> None:
    """Record every declared limit with the same shape for both adapters.

    Flat numeric fields remain for existing doctor reports. The per-limit map
    states who enforces each value, including a stable reason when unsupported.
    """
    if runlog is None:
        return
    dog, stage = split_spec_name(stage_name)
    subagents = limits.subagents
    values = {
        "max_turns": limits.max_turns,
        "max_model_responses": limits.max_model_responses,
        "max_duration_seconds": limits.max_duration_seconds,
        "max_cost_usd": limits.max_cost_usd,
        "task_tokens": limits.task_tokens,
        "subagents.max_depth": subagents.max_depth if subagents else None,
        "subagents.max_concurrent": subagents.max_concurrent if subagents else None,
        "subagents.max_total": subagents.max_total if subagents else None,
    }
    effective = {}
    for name, value in values.items():
        if value is None:
            continue
        enforced_by, reason = enforcement[name]
        if enforced_by not in {"provider", "doggies", "none"} or (enforced_by == "none" and not reason):
            raise ValueError(f"invalid enforcement declaration: {name}")
        effective[name] = {"configured": value, "enforced_by": enforced_by, "reason": reason}
    runlog.event_sync(
        "execution_limits",
        stage=stage,
        dog=dog,
        provider=provider,
        max_turns=limits.max_turns,
        max_model_responses=limits.max_model_responses,
        max_duration_seconds=limits.max_duration_seconds,
        max_cost_usd=limits.max_cost_usd,
        task_tokens=limits.task_tokens,
        subagent_max_depth=values["subagents.max_depth"],
        subagent_max_concurrent=values["subagents.max_concurrent"],
        subagent_max_total=values["subagents.max_total"],
        limits=effective,
        **details,
    )


# ---------------------------------------------------------------------------
# Skill 未解決の検知 (#1568)
#
# 犬が自分の core skill を解決できないと、``meeting-minutes`` のような
# 「成果物のフォーマット契約そのもの」を読まないまま議事録が生成され、課金だけ
# 発生して ``status: "completed"`` で終わる。#1518 の実測では 63 run すべてが
# この形で、同一 run 内で復帰できたものは 0 件だった。
#
# **文字列マッチ以外の手段が無い**理由（将来ここを「雑だ」と思って直しに来る人へ）:
# claude CLI の Skill tool は解決失敗を ``validateInput`` で弾き、内部では
# ``errorCode: 2`` と ``skill_invoke_not_found`` というラベルを持っている。しかし
# どちらも wire に出てこない — SDK の ``ToolResultBlock`` が運ぶのは
# ``tool_use_id`` / ``content`` / ``is_error`` だけで、機械可読な失敗コードは
# 観測不能である。``is_error`` にも頼れない（後述）。したがって CLI が返す文言が
# 唯一のシグナルになる。
#
# 前提にしている実文言は、claude CLI 2.1.220 のバイナリから抽出した以下の 3 形
# （いずれも errorCode 2 / skill_invoke_not_found）:
#
#   `Unknown skill: ${name}`
#   `Unknown skill: ${name}. Did you mean ${suggestion}?`
#   `Unknown skill: ${name}. Directory-scoped variants exist: ${a, b} — invoke …`
#
# 成功時は `Launching skill: ${name}`。CLI 側の文言が変われば検知は落ちるので、
# 3 形すべてを ``tests/services/llm/test_runlog_bridge.py`` で固定してある。
#
# ``is_error`` に依存しない設計にしている点に注意。Issue #1568 本文は「成功・失敗
# どちらも ``is_error`` は false」と断定しているが、その根拠（63 run すべてが
# ``status: "completed"``）は ``status`` が例外の有無だけで決まる以上 ``is_error``
# について何も証明していない。true でも false でも同じく検知する。
# ---------------------------------------------------------------------------


_SKILL_UNRESOLVED_SIGNATURE = "Unknown skill:"

# 名前は空白で終わるか、`.` + 空白（`. Did you mean …` / `. Directory-scoped …`）で
# 終わる。skill 名は kebab-case（`core/skills/` の規約）で、
# plugin 由来は `<plugin>:<skill>`（#1528）なので `\S` で足りる。
_UNKNOWN_SKILL_RE = re.compile(rf"{re.escape(_SKILL_UNRESOLVED_SIGNATURE)}\s+(\S+?)\.?(?=\s|$)")

# 先頭一致の gate 用。``lstrip()`` だと先頭が空白の巨大出力（build ログ等）で残り全体を
# コピーしてしまうため、アンカー付き正規表現で必要な分だけ走査する。
_SKILL_FAILURE_PREFIX_RE = re.compile(rf"\s*{re.escape(_SKILL_UNRESOLVED_SIGNATURE)}")


def tool_result_text(content: object) -> str:
    """tool_result の content を **切り詰めずに** 1 本の文字列へ正規化する。

    SDK は content を素の文字列でも block のリストでも渡してくる。「SDK の content 形状を
    1 本の文字列にする」規則はここが単一の実装で、backend 側のプレビュー生成
    （``claude.py`` の ``_tool_error_summary``）もこれを通す — 規則が 2 箇所にあると、
    SDK の block 形状が変わったとき片方だけ直して他方が古いまま残る。

    切り詰めはしない。判定を 120 文字プレビューに対して行うと skill 名が境界で切れて
    取れなくなる（#1568 AC-8）。
    """
    if isinstance(content, list):
        return " ".join(str(getattr(c, "text", c)) for c in content)
    return str(content or "")


def unresolved_skill_name(content: object) -> str | None:
    """tool_result の content から「解決できなかった skill 名」を取り出す。

    該当しなければ ``None``。名前が取れない degenerate な形（``"Unknown skill: "``）
    でも ``None`` を返す — 名前の無いイベントは #1568 AC-2 を満たさず消費側で
    使えないため、出さない方を選ぶ。
    """
    match = _UNKNOWN_SKILL_RE.search(tool_result_text(content))
    return match.group(1) if match else None


def starts_with_skill_failure(content: object) -> bool:
    """content 全体が Skill 失敗メッセージ **そのもの** か（先頭一致）。

    「捕捉した他人の出力にシグネチャが混じっているだけ」を弾くための gate。
    シグネチャ文字列を backend 側に複製させないためここで公開する。

    この gate は全 command 系 tool_result を通る（Codex 側は Skill 相当の item 種別が
    無く、tool anchor を張れないため）。``aggregated_output`` は build ログや cat 出力で
    数 MB になりうるので、先頭だけを見る判定にコピーを持ち込まない。
    """
    return _SKILL_FAILURE_PREFIX_RE.match(tool_result_text(content)) is not None


def record_skill_unresolved(
    runlog: "RunLog",
    *,
    stage: str,
    content: object,
    skill_names: tuple[str, ...],
    tool_use_id: str | None,
) -> None:
    """skill 未解決を検知したら RunLog へ 1 行残し、run に警告を立てる (#1568)。

    ``core`` は「解決できなかった名前がその犬の宣言済み skill
    （``StageSpec.skill_names`` = ``assets.declared_skill_names``）だったか」。
    core が落ちるのは doggies 側の配送欠陥（#1518）だが、ユーザーが
    ``~/.claude/skills/`` へ手で置いた skill を LLM が呼び損ねたのは #1483 の
    設計どおりの挙動で、契約違反ではない。両者を混ぜないのが本イベントの要点。

    比較は完全一致で行う。``skill_names`` には leaf 名（``meeting-minutes``）に
    加えて plugin 由来の ``<plugin>:<skill>``（v2 plugin の配送。#2373）
    も入るため、正規化・prefix 剥がしを一切しない。

    既知の縮退: ``core/skills/{dog}/`` の配送自体が壊れて ``skill_names`` が空に
    なると、全件が ``core=false`` = 警告のみに落ちる（最重の障害が最弱のシグナルに
    なる）。判定の分母が壊れている場合を判定側からは区別できないためで、分母の
    健全性は #1518 側の関心事として切り分けてある。

    core のときだけ ``RunLog.mark_failed`` を呼んで run を失敗にする。**「core なら失敗」
    という判断はここ（ドメインを知っている層）が持ち**、RunLog 側は理由を積まれたか
    どうかしか見ない。手置き skill の呼び損ねは #1483 の設計どおりの挙動なので、
    ``skill_unresolved`` イベントだけを残して ``status`` は触らない。
    """
    skill = unresolved_skill_name(content)
    if skill is None:
        return
    core = skill in skill_names
    runlog.event_sync(
        "skill_unresolved",
        stage=stage,
        level="error",
        skill=skill,
        core=core,
        tool_use_id=tool_use_id,
    )
    if core:
        runlog.mark_failed("skill_unresolved", skill=skill, stage=stage)


def record_skill_invoked(runlog: "RunLog | None", *, stage: str, skill: str, notation: str) -> None:
    """stage の ``entry_skill`` を provider の起動記法で最初の依頼に添えて渡したことを残す（#2770）。

    ``notation`` は依頼の先頭に書いた記法そのもの。「渡した」記録であって、provider が本文を会話に入れた
    証明ではない（今の SDK はそれを通知しない）。``prompt_sent`` の直後に出る。
    """
    if runlog is not None:
        runlog.event_sync(EVENT_SKILL_INVOKED, stage=stage, skill=skill, notation=notation)


def record_prompt_sent(runlog: "RunLog | None", *, stage: str) -> None:
    """依頼が provider に渡った時刻を残す（#2684 / #2727）。``husky chat`` が wire の ``prompt_sent`` にする。"""
    if runlog is not None:
        runlog.event_sync(EVENT_PROMPT_SENT, stage=stage)


def record_resume_state_missing(
    runlog: "RunLog | None", *, stage: str, backend: str, session_id: str, provider_message: str
) -> None:
    """再開先の会話記録が provider 側に無かったことを残す（#2610 / #2727）。"""
    if runlog is not None:
        runlog.event_sync(
            EVENT_RESUME_STATE_MISSING,
            stage=stage,
            level="error",
            backend=backend,
            session_id=session_id,
            cli_message=provider_message,
            next_action="new_conversation",
        )


# 再試行の原因の共通分類（#3103）。回線を疑ってよいのは no_response と connection だけ。
RETRY_CAUSES = frozenset(("no_response", "connection", "rate_limit", "server_error", "auth", "other"))


def record_turn_retrying(
    runlog: "RunLog | None", *, stage: str, cause: str, provider_cause: str | None, **counts: object
) -> None:
    """provider が再試行に入ったことを、provider を問わない形で残す（#3103）。

    ``counts`` は ``attempt``（今回が何回目の再試行か、1 始まり）/ ``max_attempts``（provider が再試行する
    上限回数）/ ``retry_delay_ms`` / ``waited_ms`` / ``http_status`` のうち分かったものだけ。
    非負の整数でない値は値を残さず、名前を ``dropped_fields`` に残す（憲章 5）。
    """
    if runlog is None:
        return
    fields: dict[str, Any] = {}
    dropped = []
    for name, value in counts.items():
        if value is None:
            continue
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            fields[name] = value
        else:
            dropped.append(name)
    if provider_cause:
        fields["provider_cause"] = provider_cause
    if dropped:
        fields["dropped_fields"] = sorted(dropped)
    runlog.event_sync(
        EVENT_TURN_RETRYING, stage=stage, level="warning", cause=cause if cause in RETRY_CAUSES else "other", **fields
    )


# ``context_compacted`` に残す数値（#2667、#168）。doctor もこの一覧で読む。
COMPACTION_NUMBERS = ("pre_tokens", "post_tokens", "cumulative_dropped_tokens", "duration_ms")


def record_context_compacted(runlog: "RunLog | None", *, stage: str, fields: Mapping[str, object]) -> None:
    """文脈の圧縮 1 回を ``context_compacted`` として、provider を問わない形で残す（#2667、#168）。

    ``fields`` は provider から得た ``trigger``（文字列）と ``COMPACTION_NUMBERS`` の数値。値が ``None`` の名前は
    取れなかったものとして ``missing_fields`` に、型が合わない値と知らない名前（要約の本文など）は値を残さず
    ``dropped_fields`` に、名前だけ残す（憲章 5）。
    """
    if runlog is None:
        return
    payload: dict[str, Any] = {}
    missing: list[str] = []
    dropped: list[str] = []
    for name, value in fields.items():
        if value is None:
            missing.append(name)
        elif (name == "trigger" and isinstance(value, str)) or (
            name in COMPACTION_NUMBERS and isinstance(value, (int, float)) and not isinstance(value, bool)
        ):
            payload[name] = value
        else:
            dropped.append(str(name))
    runlog.event_sync(
        "context_compacted", stage=stage, **payload, dropped_fields=sorted(dropped), missing_fields=sorted(missing)
    )


def synth_tool_call_id(*, backend: str, turn_seq: int, tool_seq: int) -> str:
    """Stable synthetic id when the backend has no native ``tool_call_id``.

    Format: ``"{backend}:{turn_seq:04d}:{tool_seq:04d}"``. Zero-padded so a
    lexicographic sort matches chronological order, which keeps the
    ``events.jsonl`` jq recipes from the RunLog ADR working without extra
    parsing.
    """
    return f"{backend}:{turn_seq:04d}:{tool_seq:04d}"
