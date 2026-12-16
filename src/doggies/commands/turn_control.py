"""Turn-local cancellation. Completion wins a late stop; requests never leak turns."""

from __future__ import annotations
import asyncio
from dataclasses import dataclass, field
from doggies.domain.common.ports import StageBackend
from doggies.services.runlog import current_runlog


class BeforeSendStopped(asyncio.CancelledError):
    """The main conversation prompt has not been submitted.

    ``reason`` names why the host stopped before sending (e.g. a dog's lock was busy). The conversation host
    records it as the ``reason`` of ``turn_stopped``; a user stop carries none.
    """

    def __init__(self, reason: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class TurnControl:
    stopped: bool = False
    reason: str | None = None
    backends: set[StageBackend] = field(default_factory=set)
    requests: list[asyncio.Task] = field(default_factory=list)

    def check(self) -> None:
        if self.stopped:
            raise BeforeSendStopped()

    def stop(self, reason: str = "user_stop") -> None:
        if self.stopped:
            return
        self.stopped = True
        self.reason = reason
        for backend in tuple(self.backends):
            self.requests.append(asyncio.create_task(self._interrupt(backend)))

    async def _interrupt(self, backend: StageBackend) -> None:
        try:
            if self.reason == "user_stop":
                await backend.interrupt()
            else:
                await backend.interrupt(reason=self.reason or "user_stop")
        except Exception as exc:
            if (log := current_runlog()) is not None:
                log.event_sync("turn_stop_failed", stage="chat-host", reason=type(exc).__name__)

    async def settled(self) -> None:
        if self.requests:
            await asyncio.gather(*self.requests)
