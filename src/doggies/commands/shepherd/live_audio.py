"""速報専用の最新音声キュー。保存経路には使わない。

容量を bytes ではなく秒で宣言し、満杯でも producer を待たせず古い未処理音声を
捨てる。これは原音の損失ではなく速報のスキップであり、必ず統計を残す。
"""

from __future__ import annotations

import asyncio
from collections import deque


class LatestAudioQueue(asyncio.Queue[bytes]):
    """既存 STTEngine の get 契約を保つ、Float32 48kHz mono の最新10秒。"""

    _queue: deque[bytes]

    def __init__(self, *, seconds: float = 10, bytes_per_second: int = 48_000 * 4) -> None:
        if seconds <= 0 or bytes_per_second <= 0:
            raise ValueError("音声キューの容量は正である必要があります")
        super().__init__()
        self.capacity_bytes = int(seconds * bytes_per_second)
        self.buffered_bytes = 0
        self.skipped_bytes = 0

    async def put(self, item: bytes) -> None:
        self.put_nowait(item)

    def put_nowait(self, item: bytes) -> None:
        # b"" は EOS。最後の音声を捨てず、待たずに終了通知を渡す。
        if len(item) > self.capacity_bytes:
            excess = len(item) - self.capacity_bytes
            self.skipped_bytes += excess
            item = item[excess:]
        while self.buffered_bytes + len(item) > self.capacity_bytes:
            old = super().get_nowait()
            self.buffered_bytes -= len(old)
            self.skipped_bytes += len(old)
            self.task_done()
        super().put_nowait(item)
        self.buffered_bytes += len(item)

    def get_nowait(self) -> bytes:
        # 推論が終わって再び読み始める時は、滞留した10秒の先頭ではなく最新5秒へ追いつく。
        target = max(1, self.capacity_bytes // 2)
        while self.buffered_bytes > target:
            old = super().get_nowait()
            excess = min(len(old), self.buffered_bytes - target)
            self.buffered_bytes -= excess
            self.skipped_bytes += excess
            if excess < len(old):
                self._queue.appendleft(old[excess:])
            else:
                self.task_done()
        item = super().get_nowait()
        self.buffered_bytes -= len(item)
        return item
