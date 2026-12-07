"""worker の停止処理の観測（#2784）。

会議終了後の「worker の終了待ち」が長いとき、どの段階で待ったかを ``doctor`` が RunLog だけで特定できるようにする。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable
from typing import Any

from doggies.services.runlog import current_runlog

# 補助 task と IPC tail の終了を待つ猶予秒数。超えたら cancel する。
_LEAVE_GRACE = 12


class WorkerStopLog:
    """worker の停止処理の各段階を、停止受信からの経過 ms 付きで RunLog に残す（#2784）。

    終了待ちが長いとき、どの段階で待ったかを ``doctor`` がログだけで特定できるようにする。
    起点は SIGTERM 受信（センチネル経由なら最初の ``mark``）。
    """

    def __init__(self, stop_received_at: list[float]) -> None:
        self._stop_received_at = stop_received_at

    def _since_stop_ms(self, now: float) -> int:
        origin = self._stop_received_at[0] if self._stop_received_at else now
        return int((now - origin) * 1000)

    def _emit(self, event: str, **payload: Any) -> None:
        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync(event, stage="listen", **payload)

    def mark(self, phase: str) -> None:
        self._emit("worker_stop_phase", phase=phase, since_stop_ms=self._since_stop_ms(time.monotonic()))

    async def wait_aux(self, name: str, task: "asyncio.Task") -> None:
        """補助 task の終了を ``_LEAVE_GRACE`` まで待つ。結果を ok / timeout / cancelled / error に分けて残す。"""
        started = time.monotonic()
        outcome = "ok"
        error_kind: str | None = None
        try:
            await asyncio.wait_for(task, timeout=_LEAVE_GRACE)
        except asyncio.TimeoutError:
            outcome = "timeout"
        except asyncio.CancelledError:
            outcome = "cancelled"
        except Exception as exc:
            outcome = "error"
            error_kind = type(exc).__name__
        now = time.monotonic()
        self._emit(
            "worker_aux_task_done",
            task=name,
            outcome=outcome,
            elapsed_ms=int((now - started) * 1000),
            since_stop_ms=self._since_stop_ms(now),
            **({"error_kind": error_kind} if error_kind else {}),
        )


async def timed_close(which: str, closing: Awaitable[None]) -> None:
    """1 つの backend の閉じを計り、``worker_backend_close`` として RunLog に残す。"""
    started = time.monotonic()
    try:
        await closing
    finally:
        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync(
                "worker_backend_close", stage="listen", which=which, elapsed_ms=int((time.monotonic() - started) * 1000)
            )
