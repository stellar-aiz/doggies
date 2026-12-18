"""自動巡回の中で、議事録で確定した事実・決定をキーコンテクストへ反映する 1 回の実行（Issue #312）。

``patrol --auto`` の host が、フォルダの整備の後に檻の子としてこれを起こす。利用者は居ない。流れは次のとおり。

1. 入力を選ぶ（:func:`context_proposals.begin`。何を使うかの決まりと台帳はそちらが持つ）
2. 選んだ議事録の要点を書く（``doberman-digest``。会話の議事録確認と同じ前段）
3. ``doberman-reflect`` stage を 1 回だけ呼ぶ。AI に渡す道具は基本文脈・経緯・議事録の 3 つで、変更後の全文を預ける
   ことしかできない。判断が要ること（曖昧・矛盾・根拠不足）は AI が見送る
4. 預かった案を機械が確かめて書く（:func:`context_proposals.settle`）

失敗・競合・議事録の変化では議事録を判断済みにしないので、次の確認が調べ直す。結果は RunLog の
``context_reflect_*`` に残る（語彙は ``context_proposals.PROPOSAL_DIAGNOSTICS``）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from doggies.commands.doberman import context_files, context_mcp, context_proposals, digest, stages
from doggies.commands.doberman.stage_context import StageContext
from doggies.commands.doberman.turn_context import _join, _review_section, _snapshot
from doggies.commands.doberman.turn_control import TurnControl
from doggies.paths import KEY_CONTEXT_DIR
from doggies.services.llm.factory import resolve
from doggies.domain.common.telemetry import record_turn_metrics
from doggies.services.project_memory import MEMORY_DIR
from doggies.services.runlog import RunLog

#: 自動反映の AI の 1 回の呼び出しの時間切れ（backend の起動から応答まで）。要点の 1 束（``digest``）より長くする。
REFLECT_TIMEOUT_SECONDS = 1800
_STAGE = "reflect"
#: 判断済みにせず、次の確認で調べ直す終わり方。子の終了コードを 1 にする。
_FAILED = "failed"


def _request(selection: context_proposals.Selection) -> str:
    """AI への依頼。文書ごとに、どの議事録を根拠にしてよいかを機械が決めて書く。"""
    lines = ["自動反映。次の範囲で、議事録で確定した事実・決定だけをプロジェクト文脈へ反映する。", ""]
    lines.append(f"## 新たに判断する議事録（{len(selection.new)} 件）")
    lines += [f"- {item.path}（{item.kind_label}）" for item in selection.new] or ["- なし"]
    lines += ["", "## 文書ごとの扱い"]
    for name in sorted({*selection.empty, *selection.filled}):
        if name in selection.empty:
            lines.append(f"- {name}: 空。上の要点にある議事録すべてから、根拠のある内容だけで作成する")
        elif selection.new:
            lines.append(
                f"- {name}: 本文あり。「新たに判断する議事録」に基づく変更だけを行う（ほかの議事録は根拠にしない）"
            )
        else:
            lines.append(f"- {name}: 本文あり。変更しない")
    return "\n".join(lines)


def _prompt(project: Path, selection: context_proposals.Selection, digests: digest.Digests) -> str:
    own, _ = context_files.read_own(project)
    sections = [f"# プロジェクト文脈（{KEY_CONTEXT_DIR.as_posix()}/）\n{_join(own)}"] if own else []
    sections += [_review_section(digests), f"# 依頼\n{_request(selection)}"]
    return "\n\n".join(sections)


async def _ask(project: Path, backend_name: str, chat_key: str, prompt: str, log: RunLog) -> None:
    names = context_mcp.REFLECT_TOOL_NAMES
    ctx = StageContext(
        cwd=project,
        spec=stages.DOBERMAN_REFLECT,
        backend_name=backend_name,
        resume_session_id=None,
        custom_tools=context_mcp.build_tools(project, chat_key, names),
        codex_mcp_config=context_mcp.codex_config(project, chat_key, names),
        without_execution_environment=True,
    )
    async with resolve(stages.DOBERMAN_REFLECT, ctx=ctx, backend_name=backend_name) as backend:
        result = await backend.turn(prompt)
    record_turn_metrics(log, stage=_STAGE, metrics=result.metrics)
    if result.stopped:
        raise RuntimeError("turn_stopped")


async def _reflect(project: Path, backend_name: str, log: RunLog) -> dict:
    begun = context_proposals.begin(project, log.run_id)
    if begun is None:
        return {"outcome": "none"}
    if isinstance(begun, dict):  # 前の実行の続きを書いただけで、新しい入力は無い
        return begun
    chat_key, selection = begun
    try:
        digests = await digest.write_digests(
            project, selection.minutes, backend_name=backend_name, control=TurnControl()
        )
        if digests.failed or len(digests.reviewed) != len(selection.minutes):
            return context_proposals.abandon(project, chat_key, "digest_incomplete")
        prompt = _prompt(project, selection, digests)
        digest.check_input(prompt + stages.DOBERMAN_REFLECT.system_prompt, reason="review_prompt_too_large")
        # AI が道具を通さずに書いていないかを、呼び出しの前後の指紋で確かめる（書けるのは機械だけ）
        before = {rel: _snapshot(project, rel) for rel in (KEY_CONTEXT_DIR, MEMORY_DIR)}
        await digest.bounded(_ask(project, backend_name, chat_key, prompt, log), REFLECT_TIMEOUT_SECONDS)
    except digest.DigestError as exc:
        return context_proposals.abandon(project, chat_key, exc.reason)
    except digest.CallTimeout:
        return context_proposals.abandon(project, chat_key, "timeout")
    except Exception as exc:  # AI の呼び出しの失敗。理由は型の名前で残し、判断済みにしない
        return context_proposals.abandon(project, chat_key, "turn_failed", detail=type(exc).__name__)
    if any(before[rel] is None or before[rel] != _snapshot(project, rel) for rel in before):
        return context_proposals.abandon(project, chat_key, "protected_content_changed")
    return context_proposals.settle(project, chat_key, selection)


def run_child(dir: str, *, backend_name: str) -> int:
    """檻の子: 自動反映を 1 回行う。判断済みにできなかった終わり方（失敗）なら 1 を返す。"""
    project = Path(dir).resolve()
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all") as log:
        log.event_sync("patrol_all_started", stage="patrol", role="child", target="context", backend=backend_name)
        try:
            result = asyncio.run(_reflect(project, backend_name, log))
        except BaseException as exc:
            log.mark_failed(type(exc).__name__)
            raise
        if result["outcome"] == _FAILED:
            log.mark_failed("context_reflect_failed", cause=result["reason"])
    return int(result["outcome"] == _FAILED)
