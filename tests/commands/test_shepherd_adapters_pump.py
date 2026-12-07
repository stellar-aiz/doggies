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


async def test_stopping_the_join_capture_leaves_once_and_closes_the_wav(tmp_path, monkeypatch):
    """#50 AC-14: 参加の経路（``WebRTCBrowserCapture.stream``）を途中で止めると、退出が 1 回だけ走り、
    退出が終わってから ``stream`` が返り、退出の前に送り切った末尾まで録音の WAV に書かれて閉じられている
    （止められても退出と末尾の保存を打ち切らない）。 # [LOGIC]

    ブラウザ（playwright）と会議のページは偽物に差し替える。参加と退出の対（``_joined_session``）と
    録音の部品（``AudioPipeline``）は本物を通す。
    """
    import base64
    import contextlib
    import wave

    from doggies.commands.shepherd import browser
    from doggies.services.runlog import RunLog

    exposed: dict = {}
    chunk = base64.b64encode(struct.pack("<4800f", *([0.25] * 4800))).decode()
    joined = asyncio.Event()
    leaves: list[str] = []
    order: list[str] = []

    class _Context:
        async def expose_function(self, name, fn):
            exposed[name] = fn

        async def add_init_script(self, _script):
            return None

    @contextlib.asynccontextmanager
    async def fake_browser_context(**_kwargs):
        yield _Context(), object()

    class _Joiner:
        _page = None

        async def _join_page(self, page, on_joined=None):
            await exposed["__shepherdAudioChunk"](chunk)
            await exposed["__shepherdAudioChunk"](chunk)
            if on_joined is not None:
                on_joined()
            joined.set()

        async def _leave_meeting(self, page):
            for _ in range(5):  # 退出操作（ボタンクリック等）の途中で何度か制御を手放す
                await asyncio.sleep(0)
            leaves.append("left")
            order.append("left")

    async def fake_flush(_page):
        await exposed["__shepherdAudioChunk"](chunk)  # 退出の前に送り切った末尾
        return True

    monkeypatch.setattr(browser, "_browser_context", fake_browser_context)
    monkeypatch.setattr(browser, "resolve_meeting_joiner", lambda _url, **_kw: _Joiner())
    monkeypatch.setattr(browser, "_flush_webrtc_audio", fake_flush)

    record = tmp_path / "audio.wav"
    pipeline = adapters.AudioPipeline(browser.WebRTCBrowserCapture("https://teams.microsoft.com/meet/1"), record)
    # 書き出し済みのフレーム数を公開させ、会議中の 2 チャンクを書き終えたことを実時間に頼らず観測する。
    # 録音の部品は、数を更新したあと制御を手放さずに次の音声を待つので、この数が見えた時点で受け取り待ちにいる。
    pipeline.readable_recording = True
    ready = asyncio.Event()
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        task = asyncio.create_task(pipeline.stream(asyncio.Queue(), ready_event=ready))
        async with asyncio.timeout(2):
            await joined.wait()
            while pipeline.committed_frames < 2 * 4800 // 3:
                await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        order.append("returned")

    assert ready.is_set()
    assert leaves == ["left"]
    assert order == ["left", "returned"]
    with wave.open(str(record)) as recording:
        assert recording.getnframes() == 3 * 4800 // 3
