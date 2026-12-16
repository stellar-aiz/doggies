"""``patrol`` のタグの段（tag）で、対象によらず同じ部品（#3206 の議事録、#3210 の作業）。

tag はドッグタグ（迷子札）。1 件ごとに、これは何かを決まった項目で書いて付ける。

ここに置くのは、会話を続けない 1 回きりの呼び出しの文脈、1 回聞いて費用とトークンを ``turn_metrics`` に残すこと
（``ask``、#3596）、1 件あたりの時間切れ（#3260）、応答の取り出し、1 件の失敗の型、並行の呼び出しの後始末だけ。
走査・整備済みの判定・プロンプト・応答の検証・書き込み・件数・イベント名は対象ごとに意味が違うので各対象の
モジュール（``minutes_tags.py``・``work_tags.py``）に置く。backend を起こす ``resolve`` は各対象のモジュールが
``ask`` に渡す（テストが対象ごとに差し替えるため）。

``patrol --all``（#3489）は ``SWEEP`` に ``Sweep`` を置いて段を繰り返す。置いたときだけ、呼び出しの失敗
（``call_failed``・``timeout``）が ``STREAK_LIMIT`` 件続くか、利用上限（``provider_limit``）か提供元の混雑
（``provider_rate_limited``、#32）に当たると以後の呼び出しを
``halted`` で返し、同じ実行で LLM に聞いたものは結果によらず選び直さない（``untried``。繰り返しが必ず終わる）。
同じ実行で中身を読めた回数はパスごとに ``reads`` で数える（``read_count``・``mark_read``、#3609）。
送信の停止理由は実行ごとの ``CallGate`` が持つ。手動のデータ整備では提供元の混雑でだけ停止し、
接続を準備中だった依頼も送信直前に見送りを判定する（#57）。
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeVar

from doggies.commands.doberman.digest import CallTimeout, _DigestContext, bounded
from doggies.domain.common.json_text import extract_json_block
from doggies.domain.common.ports import TurnResult
from doggies.domain.common.telemetry import record_turn_metrics
from doggies.services.runlog import RunLog

# 整備の 1 件あたりの時間切れ（backend の起動から応答まで、#3260）。応答が無いまま止まった 1 件だけを失敗にし、
# 実行を終える。失敗した 1 件は書かないので、次の実行で対象に戻る。
CALL_TIMEOUT_SECONDS = 300
#: 時間切れ（理由 ``timeout``）の、人向けの表示の説明。
TIMEOUT_TEXT = "LLM の応答が決まった時間内に無かったので打ち切りました。次の実行でやり直します"
#: 呼び出しの失敗の理由のうち、名前だけでは分かりにくいものの、人向けの表示の説明（利用上限は #3489）。
REASON_TEXT = {
    "timeout": TIMEOUT_TEXT,
    "provider_limit": "LLM の利用上限に達しました。上限が戻ってから、もう一度実行してください",
    "provider_rate_limited": "LLM の提供元が混み合っています（HTTP 429）。少し待ってから、もう一度実行してください",
}
#: backend の失敗の分類（例外の ``reason``）から、1 件の失敗の理由へ。ほかは ``call_failed``（``failure_reason``）。
_PROVIDER_REASONS = {"provider_spend_limit": "provider_limit", "provider_rate_limited": "provider_rate_limited"}
#: 1 件でも当たったら ``Sweep`` をすぐ止める失敗の理由。続けても通らず、利用者の会話と枠を取り合う（#3489・#32）。
HALT_AT_ONCE = frozenset(_PROVIDER_REASONS.values())
#: 続けてこの件数の呼び出しが失敗したら、``Sweep`` を止める（#3489）。
STREAK_LIMIT = 10
_T = TypeVar("_T")


def failure_reason(exc: BaseException) -> str:
    """LLM の呼び出しの失敗の理由（``provider_limit``・``provider_rate_limited``・``call_failed``）。

    backend の分類（例外の ``reason``）を名前で読む。commands は backend を import しない（#32）。
    """
    return _PROVIDER_REASONS.get(str(getattr(exc, "reason", "")), "call_failed")


@dataclass
class CallGate:
    """実行中の新規呼び出しを止め、最初の停止理由を残す。"""

    stop_on: frozenset[str]
    defer_unsent: bool = False  # 送信直前にも判定し、見送りを失敗から分ける（#57）。
    halted: str | None = field(default=None, init=False)

    def stop(self, reason: str) -> None:
        self.halted = self.halted or reason

    def failed(self, reason: str) -> None:
        if reason in self.stop_on:
            self.stop(reason)

    def check(self, pending: Awaitable) -> None:
        if self.halted is None:
            return
        if close := getattr(pending, "close", None):
            close()
        if self.defer_unsent:
            raise Deferred(self.halted)
        raise Failed("halted", detail=self.halted)


CALL_GATE: ContextVar[CallGate | None] = ContextVar("doberman_call_gate", default=None)


def deferred_by() -> str | None:
    """未送信を見送りとして扱う実行の停止理由。"""
    gate = CALL_GATE.get()
    return gate.halted if gate is not None and gate.defer_unsent else None


@dataclass
class Sweep:
    """段を繰り返す実行の、呼び出しの失敗の連続と、聞き終えたもの（#3489）。"""

    gate: CallGate = field(default_factory=lambda: CallGate(HALT_AT_ONCE))
    streak: int = 0
    failures: int = 0  # 呼び出しの失敗（call_failed・timeout）の数。残れば patrol --all は完了にしない（#3531）
    tried: set[tuple[str, str]] = field(default_factory=set)
    reads: Counter[str] = field(default_factory=Counter)  # パスごとに中身を読めた回数（#3609）

    def failed(self, reason: str) -> None:
        if reason in HALT_AT_ONCE:
            return
        self.failures += 1
        self.streak += 1
        if self.streak >= STREAK_LIMIT:
            self.gate.stop("consecutive_failures")


SWEEP: ContextVar[Sweep | None] = ContextVar("doberman_sweep", default=None)


def untried(items: Iterable[_T], kind: str, key: Callable[[_T], str]) -> list[_T]:
    """``SWEEP`` があれば、同じ実行で聞き終えたものを除く。``kind`` は段の名前（``minutes_tag`` など）か、
    読めなかった物の ``data_examine``（#3609）。"""
    sweep = SWEEP.get()
    return [item for item in items if sweep is None or (kind, key(item)) not in sweep.tried]


def mark_tried(kind: str, path: str) -> None:
    """LLM に聞く前に終えたもの（中身を読めなかったデータなど）を、同じ実行で選び直さない。"""
    if (sweep := SWEEP.get()) is not None:
        sweep.tried.add((kind, path))


def read_count(path: str) -> int:
    """``SWEEP`` があれば、同じ実行で ``path`` の中身を読めた回数。無ければ 0（#3609）。"""
    sweep = SWEEP.get()
    return 0 if sweep is None else sweep.reads[path]


def mark_read(path: str) -> None:
    """``path`` の中身を読めたことを数える（``SWEEP`` が無ければ数えない、#3609）。"""
    if (sweep := SWEEP.get()) is not None:
        sweep.reads[path] += 1


class TagContext(_DigestContext):
    """会話を続けない 1 回きりの呼び出しに、聞く項目だけの出力 schema を足す。"""

    def __init__(self, *, schema: dict, **kwargs) -> None:
        super().__init__(**kwargs)
        self._schema = schema

    def output_schema(self) -> dict | None:
        return self._schema


async def ask(
    resolve, spec, schema: dict, prompt: str, *, project: Path, backend_name: str, log: RunLog, stage: str
) -> TurnResult:
    """1 回きりで聞き、応答の費用とトークンを ``turn_metrics`` に残す。応答が無ければ（失敗・時間切れ）残さない。"""
    ctx = TagContext(schema=schema, cwd=project, spec=spec, backend_name=backend_name, resume_session_id=None)
    async with resolve(spec, ctx=ctx, backend_name=backend_name) as be:
        turn = await dispatch(be.turn(prompt))
    record_turn_metrics(log, stage=stage, metrics=turn.metrics)
    return turn


def structured(result: TurnResult) -> object:
    if isinstance(result.structured_output, dict):
        return result.structured_output
    try:
        return json.loads(extract_json_block(result.text))
    except (TypeError, ValueError):
        return None


class Failed(Exception):
    def __init__(self, reason: str, **fields: object) -> None:
        super().__init__(reason)
        self.reason = reason
        self.fields = fields


class Deferred(Failed):
    """送信前に止めた依頼。送信済みの失敗とは別に集計する。"""

    def __init__(self, stop_reason: str) -> None:
        super().__init__("halted", detail=stop_reason)
        self.stop_reason = stop_reason


async def dispatch(turn: Awaitable[_T]) -> _T:
    """送信直前の見送りを判定し、その停止理由を接続を閉じる前に記録する。"""
    gate = CALL_GATE.get()
    # 繰り返す整備では従来どおり、call で受け付けた呼び出しを最後まで待つ。
    if gate is None or not gate.defer_unsent:
        return await turn
    gate.check(turn)
    try:
        return await turn
    except Exception as exc:
        gate.failed(failure_reason(exc))
        raise


async def call(ask: Awaitable[_T], *, limit_seconds: float | None = None) -> _T:
    """1 件の呼び出しを待つ。時間切れは ``timeout``（待った秒数と上限つき、#3260）、provider の利用上限は
    ``provider_limit``（#3489）、提供元の混雑は ``provider_rate_limited``（#32）、ほかの失敗は ``call_failed``。
    停止済みなら接続の準備を始めずに ``halted``。

    ``limit_seconds`` は既定（``CALL_TIMEOUT_SECONDS``）と違う上限にするときだけ渡す。
    """
    sweep = SWEEP.get()
    gate = CALL_GATE.get()
    if gate is not None:
        gate.check(ask)
    try:
        result = await bounded(ask, limit_seconds or CALL_TIMEOUT_SECONDS)
    except CallTimeout as exc:
        failure = Failed("timeout", waited_seconds=exc.waited_seconds, limit_seconds=exc.limit_seconds)
        if sweep is not None:
            sweep.failed(failure.reason)
        raise failure from exc
    except Failed:
        raise
    except Exception as exc:
        failure = Failed(failure_reason(exc), detail=type(exc).__name__)
        if gate is not None:
            gate.failed(failure.reason)
        if sweep is not None:
            sweep.failed(failure.reason)
        raise failure from exc
    if sweep is not None:
        sweep.streak = 0
    return result


async def settle(calls: list[asyncio.Task], paths: list[str], log: RunLog, *, failed_event: str) -> list[dict]:
    """1 件ずつの呼び出しを待ち、結果を並べる。想定外の例外は ``failed`` にし、中断だけは伝える。"""
    try:
        settled = await asyncio.gather(*calls, return_exceptions=True)
    finally:
        # 中断でも、開いた backend をすべて閉じてから戻る。
        for call in calls:
            call.cancel()
        await asyncio.gather(*calls, return_exceptions=True)
    results = []
    for path, item in zip(paths, settled, strict=True):
        if isinstance(item, Exception):
            detail = type(item).__name__
            await log.event(
                failed_event,
                stage="patrol",
                level="error",
                file=path,
                reason="unexpected_error",
                detail=detail,
            )
            item = {"path": path, "outcome": "failed", "reason": "unexpected_error", "detail": detail}
        elif isinstance(item, BaseException):
            raise item
        kind = failed_event.removesuffix("_failed")
        if item["outcome"] == "deferred":
            await log.event("data_llm_deferred", stage="patrol", file=path, kind=kind, reason=item["detail"])
        else:
            mark_tried(kind, path)
        results.append(item)
    return results
