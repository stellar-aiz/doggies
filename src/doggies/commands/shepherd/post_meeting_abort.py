"""会議後処理の中断（#2892）。利用者が終わらせたとき、どこで止まっていたかを残して終わる。

止まったかどうかは利用者が判断する（desktop の「強制終了」・``doggies shepherd abort``）。
時間で自動的に止めることはしない（#1728: どの区間にも所要時間の上限は無く、時間を根拠にすると
生きている処理を追い越して止めてしまう）。

中断要求は session の ``post-meeting.abort``。会議後処理の間だけ、event loop とは別の thread がこれを
見る。loop は同期の書き込み等で固まっていることがあるので、記録・子の停止・summary の確定・終了まで
loop の協力なしに行う。

- host: 自分のスタックを書く → 子が自分で終わるのを待つ → 残っていれば止める → 中断を記録して終わる
- 子（議事録・図解）: 自分のスタックを書いて終わる。止まっていて応答できなければ host が止める

ライフサイクルを持つ部品なので domain ではなく commands に置く。
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import sys
import threading
import time
import traceback
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Self, TypeVar

from doggies.commands.shepherd.listen_ipc import POST_MEETING_ABORT_FILENAME
from doggies.services.confinement.child_stderr import ChildSlot
from doggies.services.runlog import RunLog

T = TypeVar("T")

ABORTED_EVENT = "post_meeting_aborted"
STACK_DUMPED_EVENT = "stack_dumped"
CHILD_STACK_UNAVAILABLE_EVENT = "child_stack_unavailable"
CHILD_STOPPED_EVENT = "confined_child_stopped"

POLL_S = 0.5
#: 子が自分でスタックを書いて終わるのを待つ上限。
CHILD_EXIT_WAIT_S = 5.0
#: 子を terminate してから kill するまでの猶予。
CHILD_STOP_GRACE_S = 5.0
#: 中断で終わるときの exit code（失敗）。
EXIT_CODE = 1


def _stacks(loop: asyncio.AbstractEventLoop | None) -> dict[str, list[dict[str, str]]]:
    """全 thread と、（渡されれば）loop の全 task の待ち箇所。task は別 thread から読むので best effort。"""
    names = {t.ident: t.name for t in threading.enumerate()}
    threads = [
        {"thread": names.get(ident, str(ident)), "stack": "".join(traceback.format_stack(frame))}
        for ident, frame in sys._current_frames().items()  # noqa: SLF001 — 停止箇所の診断にはこれしかない
    ]
    tasks: list[dict[str, str]] = []
    if loop is not None and not loop.is_closed():
        with contextlib.suppress(RuntimeError):
            for task in list(asyncio.all_tasks(loop)):
                buf = io.StringIO()
                with contextlib.suppress(Exception):
                    task.print_stack(file=buf)
                tasks.append({"task": task.get_name(), "stack": buf.getvalue()})
    return {"threads": threads, "tasks": tasks}


class _AbortWatch:
    """中断要求を別 thread で見る共通部分。``with`` で囲んだ範囲だけ有効。役ごとの処理は ``_on_abort``。"""

    role = ""

    def __init__(
        self,
        runlog: RunLog,
        session_dir: Path,
        *,
        poll_s: float = POLL_S,
        exit_process: Callable[[int], None] = os._exit,  # noqa: SLF001 — 固まった loop を待たずに終わるため
    ) -> None:
        self._runlog = runlog
        self._path = session_dir / POST_MEETING_ABORT_FILENAME
        self._poll_s = poll_s
        self._exit_process = exit_process
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"post-meeting-abort-{self.role}", daemon=True)

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """task ごとの待ち箇所もスタックに含めるため、見ている処理の loop を渡す。"""
        self._loop = loop

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._closed.set()
        self._thread.join(timeout=self._poll_s * 2)

    def _run(self) -> None:
        while not self._closed.wait(self._poll_s):
            if os.path.lexists(self._path):
                self._abort()
                return

    def _abort(self) -> None:
        """スタックを書き → 役ごとの後始末 → 中断と失敗を記録して終わる。loop の協力は要らない。"""
        started = time.monotonic()
        self._runlog.event_sync(
            STACK_DUMPED_EVENT,
            stage="post_meeting",
            level="warn",
            reason="abort",
            role=self.role,
            pid=os.getpid(),
            **_stacks(self._loop),
        )
        detail = self._on_abort()
        elapsed_ms = int((time.monotonic() - started) * 1000)
        self._runlog.event_sync(
            ABORTED_EVENT, stage="post_meeting", level="error", role=self.role, elapsed_ms=elapsed_ms, **detail
        )
        # 例外で RunLog を抜けられない（loop が固まっているかもしれない）ので、終了処理と同じ書き手で閉じる。
        self._runlog.record_failure(
            "PostMeetingAborted",
            "会議後処理の中断が要求されたため終了しました。止まっていた箇所は stack_dumped に記録しています。",
        )
        self._runlog.publish_events()
        self._exit_process(EXIT_CODE)

    def _on_abort(self) -> dict[str, object]:
        return {}


class HostAbortWatch(_AbortWatch):
    """host（会議直後・Windows の降格・regenerate）の見張り。前回の要求を消してから見始め、子を止めてから終わる。"""

    role = "host"

    def __init__(
        self,
        runlog: RunLog,
        session_dir: Path,
        *,
        slot: ChildSlot | None = None,
        child_exit_wait_s: float = CHILD_EXIT_WAIT_S,
        child_stop_grace_s: float = CHILD_STOP_GRACE_S,
        **kwargs: Any,
    ) -> None:
        super().__init__(runlog, session_dir, **kwargs)
        self._slot = slot
        self._child_exit_wait_s = child_exit_wait_s
        self._child_stop_grace_s = child_stop_grace_s
        # 子が書ける場所だが unlink は symlink を辿らない（リンク自体を消す）。
        with contextlib.suppress(OSError):
            self._path.unlink(missing_ok=True)

    def _on_abort(self) -> dict[str, object]:
        """子が自分で書いて終わるのを待ち、残っていれば止める（子を孤児にしない）。"""
        slot = self._slot
        if slot is None or not slot.attached:
            return {"child": "none"}
        deadline = time.monotonic() + self._child_exit_wait_s
        while slot.alive() and time.monotonic() < deadline:
            time.sleep(0.1)
        if not slot.alive():
            return {"child": "exited", "child_pid": slot.pid}
        self._runlog.event_sync(
            CHILD_STACK_UNAVAILABLE_EVENT,
            stage="post_meeting",
            level="warn",
            child_pid=slot.pid,
            waited_s=self._child_exit_wait_s,
        )
        outcome = slot.stop(grace_s=self._child_stop_grace_s)
        self._runlog.event_sync(CHILD_STOPPED_EVENT, stage="post_meeting", level="error", pid=slot.pid, outcome=outcome)
        return {"child": outcome, "child_pid": slot.pid}


class ChildAbortWatch(_AbortWatch):
    """議事録・図解の子の見張り。自分のスタックを書いて終わるだけ（host が spawn 前に要求を消している）。"""

    def __init__(self, runlog: RunLog, session_dir: Path, *, role: str, **kwargs: Any) -> None:
        self.role = role
        super().__init__(runlog, session_dir, **kwargs)


async def watching(watch: _AbortWatch, work: Awaitable[T]) -> T:
    """``asyncio.run`` の中で loop を渡してから ``work`` を待つ（task のスタックも取るため）。"""
    watch.bind_loop(asyncio.get_running_loop())
    return await work
