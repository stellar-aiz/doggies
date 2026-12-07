"""``_pump_audio`` はチャンクを中継しながら、そのチャンクの最大振幅を pulse に添える（#651 / #3104）。"""

import asyncio
import struct

import pytest

from doggies.commands.shepherd import adapters


def test_pump_audio_pulses_peak_per_chunk_and_forwards_eos():
    src: asyncio.Queue[bytes] = asyncio.Queue()
    dst: asyncio.Queue[bytes] = asyncio.Queue()
    peaks: list[float] = []
    silent = struct.pack("<4800f", *([0.0] * 4800))
    loud = struct.pack("<4800f", *([0.0] * 4799 + [-0.4]))

    async def run() -> None:
        for chunk in (silent, loud, adapters._AUDIO_EOS):
            await src.put(chunk)
        await adapters._pump_audio(src, dst, peaks.append)

    asyncio.run(run())
    assert [round(p, 3) for p in peaks] == [0.0, 0.4]
    assert [dst.get_nowait() for _ in range(3)] == [silent, loud, adapters._AUDIO_EOS]


async def test_audiopipeline_cancel_awaits_joiner_leave():
    """AudioPipeline.stream のキャンセルが joiner の退出(finally)完了まで待つ (#556)。

    退出が gather キャンセルで打ち切られる回帰を防ぐ。joiner の finally が完了する前に
    stream() が返ってしまうと、プロセスの終了で退出が途中で殺される。
    """
    left = asyncio.Event()

    class FakeJoiner:
        async def join(self, stop, on_joined=None):  # on_joined は #651 で追加
            if on_joined is not None:
                on_joined()
            try:
                await stop.wait()
            finally:
                await asyncio.sleep(0.2)  # 退出操作（ボタンクリック等）を模す
                left.set()

        async def post_chat(self, *a, **k):
            pass

    class FakeCapture:
        async def stream(self, queue, stop, ready_event=None):
            if ready_event:
                ready_event.set()
            await stop.wait()

    class FakeEngine:
        async def transcribe(self, audio, text, stop):
            await stop.wait()

    ap = adapters.AudioPipeline(FakeCapture(), FakeEngine(), joiner=FakeJoiner())
    task = asyncio.create_task(ap.stream(asyncio.Queue()))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # stream() が返った時点で退出は完了していること（途中で打ち切られていない）
    assert left.is_set()
