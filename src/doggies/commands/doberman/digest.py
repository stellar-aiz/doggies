"""未確認の議事録を束に分け、束ごとに要点を書き出す（chat の review_minutes ターンの前段、#2669）。

議事録はファイル単位で古い順に束へ詰め、束ごとにツールを持たない ``doberman-digest`` stage が要点を
自由文で書く。束どうしは独立なので同じ event loop で並列に呼ぶ。要点の中身は検査しない。空か、
終わりの行が無い（途切れた）束、応答が ``DIGEST_TIMEOUT_SECONDS`` 内に来なかった束（#3260）だけを失敗とし、
書けた束だけで会話に進む。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable
from dataclasses import dataclass
from pathlib import Path

from doggies.commands.doberman import minutes_ledger, stages
from doggies.commands.doberman.stage_context import StageContext
from doggies.commands.doberman.turn_control import TurnControl
from doggies.domain.common.ports import TurnResult
from doggies.services.llm.factory import resolve
from doggies.services.runlog import current_runlog

# claude-sonnet-5-5 の文脈と出力の上限（2026-10-22、``claude -p --model sonnet --output-format json``
# の ``modelUsage`` の contextWindow / maxOutputTokens を実測）。会話のターンの Opus も同じ文脈を持つ。
CONTEXT_TOKENS = 1_000_000
OUTPUT_TOKENS = 128_000
# 日本語の議事録は実測で約 3.1 バイト/トークン。トークン数を多めに数えるよう 2 にする。
BYTES_PER_TOKEN = 2
# AI 1 回あたりの入力の上限。超えたら呼ばずに止める。
INPUT_LIMIT_BYTES = (CONTEXT_TOKENS - OUTPUT_TOKENS) * BYTES_PER_TOKEN
# 束の目標サイズ（約 6 万トークン）。文脈ではなく待ち時間で決める。束の要点の出力を短く保ち、
# 全束を並列で数分以内に終えるため。39 件・約 730KB で 5 束になる。
BUNDLE_BYTES = 180_000
CONCURRENCY = 6
END_LINE = "<!-- doberman-digest:end -->"
# 要点の書き出し 1 束あたりの時間切れ（backend の起動から応答まで、#3260）。束 1 つで最大約 6 万トークンを渡すので、
# 整備の 1 件（``tagging.CALL_TIMEOUT_SECONDS``）より長くし、正常な呼び出しを打ち切らない。
DIGEST_TIMEOUT_SECONDS = 900


class DigestError(ValueError):
    """要点の書き出しの失敗。``reason`` は RunLog と ``doctor`` に出す名前、本文は利用者向けの文言。"""

    def __init__(self, reason: str, message: str, **fields: object) -> None:
        super().__init__(message)
        self.reason = reason
        self.fields = fields


class CallTimeout(Exception):
    """1 件の呼び出しが上限の秒数を超えた。``waited_seconds`` は実際に待った秒数。"""

    def __init__(self, waited_seconds: float, limit_seconds: float) -> None:
        super().__init__(f"no response within {limit_seconds} seconds")
        self.waited_seconds = waited_seconds
        self.limit_seconds = limit_seconds


async def bounded[T](call: Awaitable[T], limit: float) -> T:
    """1 件の呼び出しを ``limit`` 秒で打ち切る（要点の書き出しと、整備の ``tagging.call`` が使う）。

    時間切れは ``call`` を取り消し、``async with`` の backend を閉じ終えてから ``CallTimeout`` にする。
    外からの取り消し（利用者の停止・Ctrl+C）と、``call`` の中で起きた ``TimeoutError`` はそのまま伝える。
    """
    started = time.monotonic()
    deadline = asyncio.timeout(limit)
    try:
        async with deadline:
            return await call
    except TimeoutError as exc:
        if not deadline.expired():
            raise
        raise CallTimeout(round(time.monotonic() - started, 1), limit) from exc


def bundles(sizes: list[tuple[minutes_ledger.Minutes, int]]) -> list[list[minutes_ledger.Minutes]]:
    """古い順のままファイル単位で ``BUNDLE_BYTES`` まで詰める。1 件で超えるものは単独の束にする。"""
    out: list[list[minutes_ledger.Minutes]] = []
    current: list[minutes_ledger.Minutes] = []
    used = 0
    for minutes, size in sizes:
        if current and used + size > BUNDLE_BYTES:
            out.append(current)
            current, used = [], 0
        current.append(minutes)
        used += size
    if current:
        out.append(current)
    return out


def _bundle_prompt(texts: dict[str, str], bundle: list[minutes_ledger.Minutes]) -> str:
    parts = [f"## {m.path}\n{texts[m.path]}" for m in bundle]
    return f"# 議事録（{len(bundle)} 件）\n\n" + "\n\n".join(parts)


def check_input(text: str, *, reason: str) -> int:
    """AI 1 回分の入力が ``INPUT_LIMIT_BYTES`` に収まるか。超えたら呼ばずに止める。バイト数を返す。"""
    size = len(text.encode("utf-8"))
    if size > INPUT_LIMIT_BYTES:
        raise DigestError(reason, "議事録が AI の読める量を超えました")
    return size


class _DigestContext(StageContext):
    """会話を続けない 1 回きりの呼び出し。認証は保ち、CLAUDE.md・自動メモリ・plugin・MCP を読ませない。"""

    def extra_args(self) -> dict[str, str | None]:
        return {"safe-mode": None, "strict-mcp-config": None, "setting-sources": ""}


async def _call(project: Path, backend_name: str, prompt: str, control: TurnControl) -> TurnResult:
    ctx = _DigestContext(
        cwd=project,
        spec=stages.DOBERMAN_DIGEST,
        backend_name=backend_name,
        resume_session_id=None,
        without_execution_environment=True,
    )
    async with resolve(stages.DOBERMAN_DIGEST, ctx=ctx, backend_name=backend_name) as be:
        control.check()
        control.backends.add(be)
        try:
            result = await be.turn(prompt)
            control.check()
            return result
        finally:
            control.backends.discard(be)


async def _write_one(
    project: Path, backend_name: str, index: int, prompt: str, gate: asyncio.Semaphore, control: TurnControl
) -> str:
    log = current_runlog()
    async with gate:
        control.check()
        started = time.monotonic()
        if log is not None:
            await log.event(
                "minutes_digest_started",
                stage="digest",
                bundle=index,
                input_bytes=len(prompt.encode()),
            )
        try:
            result = await bounded(_call(project, backend_name, prompt, control), DIGEST_TIMEOUT_SECONDS)
        except CallTimeout as exc:
            message = f"AI の応答が {exc.limit_seconds} 秒なかったので打ち切りました"
            raise DigestError(
                "digest_timeout", message, waited_seconds=exc.waited_seconds, limit_seconds=exc.limit_seconds
            ) from exc
        except Exception as exc:
            raise DigestError("digest_call_failed", f"要点を書き出せませんでした: {exc}") from exc
        text = result.text.strip()
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if log is not None:
            await log.event(
                "minutes_digest_completed",
                stage="digest",
                bundle=index,
                output_bytes=len(text.encode("utf-8")),
                elapsed_ms=elapsed_ms,
                complete=text.endswith(END_LINE),
            )
    if not text:
        raise DigestError("digest_empty", "要点が空でした")
    if not text.endswith(END_LINE):
        raise DigestError("digest_truncated", "要点が途中で切れていました")
    return text.removesuffix(END_LINE).rstrip()


@dataclass(frozen=True)
class Digests:
    """要点を書けた議事録とその要点、書けなかった議事録と理由（利用者向けの文言）。"""

    text: str
    reviewed: list[minutes_ledger.Minutes]
    failed: list[tuple[minutes_ledger.Minutes, str]]


async def _failed(error: DigestError, minutes: list[minutes_ledger.Minutes], bundle: int | None = None) -> None:
    if (log := current_runlog()) is not None:
        await log.event(
            "minutes_digest_failed",
            stage="digest",
            level="error",
            reason=error.reason,
            bundle=bundle,
            files=[m.name for m in minutes],
            **error.fields,
        )


async def write_digests(
    project: Path, targets: list[minutes_ledger.Minutes], *, backend_name: str, control: TurnControl
) -> Digests:
    """束ごとに要点を並列で書き、書けた束の要点を古い順に連結して返す。

    失敗した束（読めない・大きすぎる・呼び出し失敗・時間切れ・空・途切れ）の議事録は ``failed`` に回し、
    台帳に記録しない（未確認のまま次回に残る）。1 件も書けなければ ``DigestError`` で止める。
    """
    control.check()
    failed: list[tuple[minutes_ledger.Minutes, str]] = []
    texts: dict[str, str] = {}
    for m in targets:
        try:
            texts[m.path] = (project / m.path).read_text(encoding="utf-8")
        except OSError as exc:
            error = DigestError("minutes_unreadable", f"議事録を読めませんでした: {exc}")
            failed.append((m, str(error)))
            await _failed(error, [m])
    readable = [m for m in targets if m.path in texts]
    sizes = {path: len(text.encode("utf-8")) for path, text in texts.items()}
    groups = bundles([(m, sizes[m.path]) for m in readable])
    if (log := current_runlog()) is not None:
        await log.event(
            "minutes_digest_bundles",
            stage="digest",
            count=len(groups),
            files_per_bundle=[len(group) for group in groups],
            bytes_per_bundle=[sum(sizes[m.path] for m in group) for group in groups],
        )
    gate = asyncio.Semaphore(CONCURRENCY)
    calls: dict[int, asyncio.Task[str]] = {}
    for index, group in enumerate(groups):
        prompt = _bundle_prompt(texts, group)
        try:
            check_input(prompt + stages.DOBERMAN_DIGEST.system_prompt, reason="minutes_too_large")
        except DigestError as error:
            failed.extend((m, str(error)) for m in group)
            await _failed(error, group, index)
            continue
        calls[index] = asyncio.create_task(_write_one(project, backend_name, index, prompt, gate, control))
    results = await _collect_calls(calls, control)
    control.check()
    reviewed: list[minutes_ledger.Minutes] = []
    digests: list[str] = []
    for index, result in zip(calls, results, strict=True):
        if isinstance(result, DigestError):
            failed.extend((m, str(result)) for m in groups[index])
            await _failed(result, groups[index], index)
        elif isinstance(result, BaseException):
            raise result
        else:
            reviewed.extend(groups[index])
            digests.append(result)
    if not reviewed:
        error = DigestError("no_digest", "議事録の要点を 1 件も書き出せませんでした")
        await _failed(error, targets)
        raise error
    return Digests("\n\n".join(digests), reviewed, failed)


async def _collect_calls(calls: dict[int, asyncio.Task[str]], control: TurnControl) -> list[str | BaseException]:
    try:
        results = await asyncio.gather(*calls.values(), return_exceptions=True)
    finally:
        # Await every context exit before the chat can report stopped.
        for task in calls.values():
            if not task.done():
                task.cancel()
        await asyncio.gather(*calls.values(), return_exceptions=True)
    if (log := current_runlog()) is not None:
        await log.event("minutes_digest_settled", stage="digest", bundles=len(calls), stop_requested=control.stopped)
    return results
