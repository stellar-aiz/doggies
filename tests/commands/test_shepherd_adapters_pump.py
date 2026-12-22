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


# ---------------------------------------------------------------------------
# #86: 停止の後始末で収音がエラーで終わっても、書き出しが止まって WAV を閉じる
# ---------------------------------------------------------------------------

_CHUNK = struct.pack("<480f", *([0.25] * 480))  # 48kHz の 480 サンプル → WAV（16kHz）の 160 フレーム


class _CaptureFailed(RuntimeError):
    """偽の収音の失敗。テスト自身の時間切れ（TimeoutError）と取り違えないための型。"""


class _BackloggedCapture:
    """止めるまで送り続ける収音。``fail_on_stop`` なら停止で末尾を送らずにエラーで終わる
    （systap が送り待ちを読み切れずに時間切れになった場合）。そうでなければ短い末尾を送って普通に終わる。"""

    def __init__(self, *, fail_on_stop: bool) -> None:
        self.fail_on_stop = fail_on_stop
        self.put_count = 0

    async def stream(self, queue, stop, ready_event=None):
        if ready_event is not None:
            ready_event.set()
        while not stop.is_set():
            await queue.put(_CHUNK)
            self.put_count += 1
        if self.fail_on_stop:
            raise _CaptureFailed("送り待ちを読み切れませんでした")
        await queue.put(struct.pack("<3f", 0.1, 0.2, 0.3))
        self.put_count += 1


def _slow_writer(monkeypatch, seconds: float) -> None:
    import time

    original = adapters._WavWriter.write

    def slow(self, chunk):
        time.sleep(seconds)
        return original(self, chunk)

    monkeypatch.setattr(adapters._WavWriter, "write", slow)


async def _finishes_within(task: asyncio.Task, seconds: float) -> None:
    """``task`` が ``seconds`` 秒以内に終わることを確かめる。待つ側から cancel はしない
    （cancel すると止まった書き出しがその合図を捨て、テストごと止まりうる）。終わらなければ失敗にする。"""
    await asyncio.wait({task}, timeout=seconds)
    if not task.done():
        pytest.fail(f"stream did not return within {seconds}s")


async def _until_backlogged(capture: _BackloggedCapture, count: int) -> None:
    async with asyncio.timeout(5):
        while capture.put_count < count:
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("pump", [True, False], ids=["pump", "direct"])
async def test_pipeline_returns_and_closes_wav_when_capture_fails_on_stop(tmp_path, monkeypatch, pump):
    """#86 AC-1 / AC-2: 収音がエラーで終わり、書き出しが書き込みの途中で cancel されても、``stream`` は
    書きかけの 1 個を書き終えて戻り、WAV を閉じる。書けずに捨てた数（受け取った数 − 書けた数）が
    ``audio_queue_dropped`` に残る。 # [LOGIC]"""
    import wave

    from doggies.services.runlog import RunLog

    from .conftest import read_runlog_events

    _slow_writer(monkeypatch, 0.02)
    capture = _BackloggedCapture(fail_on_stop=True)
    path = tmp_path / "remote.wav"
    on_audio = (lambda _peak: None) if pump else None
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        runlog.events_path.touch()
        task = asyncio.create_task(adapters.AudioPipeline(capture, path).stream(asyncio.Queue(), on_audio=on_audio))
        await _until_backlogged(capture, 300)
        task.cancel()
        await _finishes_within(task, 5)
        with pytest.raises(_CaptureFailed):
            await task
    with wave.open(str(path)) as recording:
        written = recording.getnframes() // 160
    events = read_runlog_events(runlog.dir)
    assert [e["event"] for e in events].count("audio_wav_saved") == 1
    (dropped,) = [e["payload"] for e in events if e["event"] == "audio_queue_dropped"]
    assert dropped["received"] == capture.put_count
    assert dropped["written"] == written
    assert dropped["dropped"] == capture.put_count - written > 0


async def test_normal_stop_with_queued_chunks_and_slow_writer_loses_nothing(tmp_path, monkeypatch):
    """#86 AC-3: 収音が停止ですぐ末尾を送って終わる通常の停止では、キューに残ったかたまりも
    書き出しが遅くても欠けなく WAV に書かれ、捨てた記録は出ない。 # [LOGIC]"""
    import wave

    from doggies.services.runlog import RunLog

    from .conftest import read_runlog_events

    _slow_writer(monkeypatch, 0.002)
    capture = _BackloggedCapture(fail_on_stop=False)
    path = tmp_path / "remote.wav"
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        runlog.events_path.touch()
        task = asyncio.create_task(
            adapters.AudioPipeline(capture, path).stream(asyncio.Queue(), on_audio=lambda _peak: None)
        )
        await _until_backlogged(capture, 300)
        task.cancel()
        await _finishes_within(task, 10)
        with pytest.raises(asyncio.CancelledError):
            await task
    with wave.open(str(path)) as recording:
        assert recording.getnframes() == (capture.put_count - 1) * 160 + 1
    names = [e["event"] for e in read_runlog_events(runlog.dir)]
    assert "audio_wav_saved" in names
    assert "audio_queue_dropped" not in names


async def test_stop_pending_join_through_pipeline(tmp_path, monkeypatch):
    from doggies.commands.shepherd.browser import WebRTCBrowserCapture

    entered, closed, ready = asyncio.Event(), asyncio.Event(), asyncio.Event()
    capture = WebRTCBrowserCapture("https://teams.microsoft.com/meet/1")

    async def pending(*args):
        try:
            entered.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    monkeypatch.setattr(capture, "_capture", pending)
    pipeline = adapters.AudioPipeline(capture, tmp_path / "audio.wav")
    task = asyncio.create_task(pipeline.stream(asyncio.Queue(), ready))
    await asyncio.wait_for(entered.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert closed.is_set() and not ready.is_set()
