"""Bounded abnormal shutdown for one confined conversation process tree.

Normal stop uses provider interrupt. After 5 seconds the event loop cancels its
owned work and closes SDK contexts; at 7 seconds a watchdog kills this isolated
process group. No other conversation shares the group. Windows uses taskkill /T.
The watchdog runs outside the event loop so a hung SDK cannot disable the deadline.
A conversation that closed normally ends through ``exit_after_close`` (#3298).
"""

from __future__ import annotations
import contextlib
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable

STOP_GRACE = 5.0
KILL_GRACE = 2.0


def isolate_process(owner_pid: int | None = None) -> int:
    """Host owns the whole tree; confined child verifies the inherited group.

    Keep the host, confined Python, SDK and tools in the same group so the
    Desktop supervisor can reap the entire conversation even after a crash.
    """
    if os.name == "posix":
        if owner_pid is None:
            if os.getpgrp() != os.getpid():
                os.setpgid(0, 0)
        elif os.getpgrp() != owner_pid:
            raise RuntimeError("chat_process_group_not_owned")
    return owner_pid or os.getpid()


def kill_tree(owner_pid: int) -> None:
    if os.name == "posix":
        if os.getpgrp() != owner_pid:
            raise RuntimeError("chat_process_group_not_owned")
        os.killpg(owner_pid, signal.SIGKILL)
    else:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(owner_pid)], check=False, timeout=KILL_GRACE)


def unmanaged_force() -> None:
    """Library callers must supply a supervisor; never kill a foreign process group."""
    raise RuntimeError("chat_supervisor_missing")


def exit_after_close() -> None:
    """Exit 0 at once after a conversation closed normally (#3298).

    Call only after the conversation ended normally and its cleanup is done:
    ``chat_ended`` sent, RunLog finalized, conversation lock released and the
    backend closed — that is, right after ``asyncio.run`` returned without error.

    Why skip interpreter shutdown: stdin is read by a daemon thread blocked in
    ``readline`` (that reader stays, #2805). When that thread read
    ``sys.stdin.buffer`` and the driver kept stdin open, it still held the stdin
    buffer lock when the interpreter finalized, and CPython aborted with
    ``Fatal Python error: _enter_buffered_busy`` (exit code 0xFFFFFFFF /
    0xC0000005 on Windows) although the conversation ended fine. The reader now
    uses its own handle (``conversation_host._open_stdin``, Issue #511), so the
    failed path also exits cleanly; this exit is kept so the normal path does
    not change.

    What ``os._exit`` skips besides finalization: atexit callbacks. Measured at
    this point (#3298) there were three, none with work left: ``logging.shutdown``
    (no handlers), multiprocessing's exit function (unused) and the Claude SDK's
    child reaper (its set is empty once the backend closed normally). Only the
    main thread and the stdin reader were alive. stdout/stderr are flushed here.
    """
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(OSError, ValueError, AttributeError):
            stream.flush()
    os._exit(0)


class Deadline:
    """One deadline per stop/close, disarmed only after affected work exits."""

    def __init__(self, expire: Callable[[], None], force: Callable[[], None]) -> None:
        self._expire = expire
        self._force = force
        self._timers: list[threading.Timer] = []

    def arm(self) -> None:
        if self._timers:
            return
        for delay, action in ((STOP_GRACE, self._expire), (STOP_GRACE + KILL_GRACE, self._force)):
            timer = threading.Timer(delay, action)
            timer.daemon = True
            self._timers.append(timer)
            timer.start()

    def disarm(self) -> None:
        for timer in self._timers:
            timer.cancel()
        self._timers.clear()
