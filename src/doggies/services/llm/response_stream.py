"""Provider-neutral assembly and validation of one streamed root response."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from doggies.domain.common.ports import (
    EVENT_RESPONSE_FINISHED,
    EVENT_RESPONSE_STARTED,
    EVENT_RESPONSE_TEXT_DELTA,
    EVENT_RESPONSE_TEXT_DONE,
)


class ResponseStreamError(RuntimeError):
    """A classified violation of the response stream contract."""


@dataclass
class ResponseStream:
    """Record text blocks in order; providers translate their own notifications."""

    runlog: Any
    stage: str
    response_id: str
    seq: int = 0
    blocks: dict[tuple[str, int], str] = field(default_factory=dict)
    done: set[tuple[str, int]] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.emit(EVENT_RESPONSE_STARTED)

    def emit(self, event: str, **payload: Any) -> None:
        self.runlog.event_sync(event, stage=self.stage, response_id=self.response_id, seq=self.seq, **payload)
        self.seq += 1

    @property
    def partial_text(self) -> str:
        return "\n\n".join(self.blocks.values())

    def append(self, key: tuple[str, int], text: str) -> None:
        if key in self.done:
            raise ResponseStreamError("response_delta_after_done")
        self.blocks[key] = self.blocks.get(key, "") + text
        if text:
            self.emit(EVENT_RESPONSE_TEXT_DELTA, message_id=key[0], block_index=key[1], text=text)

    def snapshot(self, key: tuple[str, int], text: str) -> None:
        previous = self.blocks.get(key, "")
        if key in self.done:
            if previous != text:
                raise ResponseStreamError("response_snapshot_conflict")
            return
        if not text.startswith(previous):
            raise ResponseStreamError("response_snapshot_conflict")
        self.append(key, text[len(previous) :])
        self.done.add(key)
        self.emit(EVENT_RESPONSE_TEXT_DONE, message_id=key[0], block_index=key[1], text=text, chars=len(text))

    def validate_result(self, text: str) -> None:
        if not self.blocks:
            if text:
                raise ResponseStreamError("response_final_message_missing")
            return
        final_id = next(reversed(self.blocks))[0]
        keys = [key for key in self.blocks if key[0] == final_id]
        if any(key not in self.done for key in keys):
            raise ResponseStreamError("response_final_snapshot_missing")
        if text != "\n\n".join(self.blocks[key] for key in keys):
            raise ResponseStreamError("response_final_text_conflict")

    def finish(self, outcome: str, *, text: str | None = None, reason: str = "") -> None:
        self.emit(
            EVENT_RESPONSE_FINISHED,
            outcome=outcome,
            reason=reason,
            text=self.partial_text if text is None else text,
            final_message_id=next(reversed(self.blocks))[0] if self.blocks else "",
        )
