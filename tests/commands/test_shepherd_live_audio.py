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


@pytest.mark.asyncio
async def test_lazy_inference_does_not_block_recording_loop(monkeypatch):
    import threading
    from types import SimpleNamespace

    import numpy as np

    from doggies.commands.shepherd.engines import FasterWhisperEngine

    loop_thread = threading.get_ident()
    inference_threads = []

    class Model:
        def transcribe(self, *args, **kwargs):
            def segments():
                inference_threads.append(threading.get_ident())
                yield SimpleNamespace(text="発言")

            return segments(), None

    engine = FasterWhisperEngine(chunk_seconds=0.1)
    monkeypatch.setattr(engine, "_model", Model())
    audio = LatestAudioQueue()
    await audio.put(np.ones(4800, dtype=np.float32).tobytes())
    await audio.put(b"")
    text = asyncio.Queue()
    await engine.transcribe(audio, text, asyncio.Event())
    assert text.get_nowait() == "発言"
    assert inference_threads and loop_thread not in inference_threads
