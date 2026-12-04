"""``_pump_audio`` はチャンクを中継しながら、そのチャンクの最大振幅を pulse に添える（#651 / #3104）。"""

import asyncio
import struct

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
