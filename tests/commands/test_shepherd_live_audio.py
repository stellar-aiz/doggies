"""遅い消費者へ最新音声を渡し、録音の producer を待たせない。"""

import asyncio

import pytest

from doggies.commands.shepherd.live_audio import LatestAudioQueue


@pytest.mark.asyncio
async def test_stalled_consumer_keeps_latest_and_eos():
    queue = LatestAudioQueue(seconds=10, bytes_per_second=4)
    for i in range(100):
        await asyncio.wait_for(queue.put(bytes([i]) * 4), timeout=1)
    assert queue.buffered_bytes == 40
    assert queue.skipped_bytes == 360
    await queue.put(b"")
    assert b"".join([await queue.get() for _ in range(5)]) == b"".join(bytes([i]) * 4 for i in range(95, 100))
    assert await queue.get() == b""
    assert queue.buffered_bytes == 0


def test_oversized_chunk_retains_tail():
    queue = LatestAudioQueue(seconds=1, bytes_per_second=4)
    queue.put_nowait(b"12345678")
    assert queue.get_nowait() == b"78"
    assert queue.skipped_bytes == 6
